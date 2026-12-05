#!/usr/bin/env python3
"""Minimal HTTP CONNECT proxy for COS downlink.

Listens on 127.0.0.1:18889 only and allows CONNECT to port 443 on
*.myqcloud.com. TLS stays end-to-end (the proxy only relays bytes), so COS
signatures and certificate checks are unchanged.

Why: after moving the business services to a local Docker host, their COS
downloads must still exit through the cloud server so that traffic uses the
COS internal address (169.254.0.47) instead of billed public downlink.
"""
import socket
import threading

LISTEN_HOST = '127.0.0.1'
LISTEN_PORT = 18889
ALLOWED_SUFFIXES = ('.myqcloud.com',)
ALLOWED_PORTS = (443,)
MAX_HEADER = 16 * 1024


def _allowed(host: str) -> bool:
    host = host.strip().lower().rstrip('.')
    return any(host == suffix.lstrip('.') or host.endswith(suffix)
               for suffix in ALLOWED_SUFFIXES)


def _pipe(src: socket.socket, dst: socket.socket) -> None:
    try:
        while True:
            chunk = src.recv(65536)
            if not chunk:
                break
            dst.sendall(chunk)
    except OSError:
        pass
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def _handle(conn: socket.socket, addr) -> None:
    try:
        conn.settimeout(15)
        data = b''
        while b'\r\n\r\n' not in data:
            chunk = conn.recv(4096)
            if not chunk:
                return
            data += chunk
            if len(data) > MAX_HEADER:
                conn.sendall(b'HTTP/1.1 431 Request Header Fields Too Large\r\n\r\n')
                return
        head, _, rest = data.partition(b'\r\n\r\n')
        try:
            method, target, _version = head.split(b'\r\n')[0].decode('latin-1').split(None, 2)
        except ValueError:
            conn.sendall(b'HTTP/1.1 400 Bad Request\r\n\r\n')
            return
        if method.upper() != 'CONNECT':
            conn.sendall(b'HTTP/1.1 405 Method Not Allowed\r\nAllow: CONNECT\r\n\r\n')
            return
        host, _, port_s = target.rpartition(':')
        port = int(port_s) if port_s.isdigit() else 443
        if not _allowed(host) or port not in ALLOWED_PORTS:
            print(f'deny {addr[0]} {target}', flush=True)
            conn.sendall(b'HTTP/1.1 403 Forbidden\r\n\r\n')
            return
        upstream = socket.create_connection((host, port), timeout=15)
        upstream.settimeout(None)
        conn.settimeout(None)
        conn.sendall(b'HTTP/1.1 200 Connection Established\r\n\r\n')
        if rest:
            upstream.sendall(rest)
        peer = threading.Thread(target=_pipe, args=(conn, upstream), daemon=True)
        peer.start()
        _pipe(upstream, conn)
        peer.join(timeout=5)
        upstream.close()
    except Exception as exc:  # noqa: BLE001 - log and drop this connection
        print(f'error {addr[0]}: {exc}', flush=True)
    finally:
        try:
            conn.close()
        except OSError:
            pass


def main() -> None:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((LISTEN_HOST, LISTEN_PORT))
    srv.listen(128)
    print(f'cos downlink proxy listening on {LISTEN_HOST}:{LISTEN_PORT}', flush=True)
    while True:
        conn, addr = srv.accept()
        threading.Thread(target=_handle, args=(conn, addr), daemon=True).start()


if __name__ == '__main__':
    main()
