# -*- coding: utf-8 -*-
"""SSRF 防护：外呼 URL 校验（SSRF-04 / SEC-07）。

约束：
- 仅允许 http/https；
- 拒绝无点单标签主机名（容器内服务名如 api_gateway）、已知元数据/回环主机名；
- 拒绝内网/回环/链路本地/多播/保留/未指定/非全局地址（含 IPv4 映射的 IPv6）；
- DNS 解析后逐个校验解析出的 IP；
- 重定向逐跳校验（默认最多 3 跳）。

调用方可显式传 allow_private=True（例如测试用本地桩、或经运维白名单的内部 IdP）
或 allowed_hosts 放行特定主机；生产默认一律拒绝。
"""
from __future__ import annotations

import ipaddress
import socket
from typing import Iterable, Optional, Set
from urllib.parse import urljoin, urlsplit


class UnsafeURLError(ValueError):
    """URL 不合法或指向受保护地址（可直接作为 400 语义）。"""


_BLOCKED_HOSTNAMES = frozenset({
    'localhost',
    'localhost.localdomain',
    'ip6-localhost',
    'ip6-loopback',
    'metadata',
    'metadata.google.internal',
    'instance-data',
    'instance-data.ec2.internal',
})


_FORBIDDEN_V4_NETWORKS = tuple(ipaddress.ip_network(n) for n in (
    '0.0.0.0/8',          # 本网络
    '10.0.0.0/8',         # RFC1918 内网
    '100.64.0.0/10',      # CGNAT / 共享地址空间
    '127.0.0.0/8',        # 回环
    '169.254.0.0/16',     # 链路本地（含云元数据 169.254.169.254）
    '172.16.0.0/12',      # RFC1918 内网
    '192.168.0.0/16',     # RFC1918 内网
    '224.0.0.0/4',        # 多播
    '240.0.0.0/4',        # 保留/广播
))

_FORBIDDEN_V6_NETWORKS = tuple(ipaddress.ip_network(n) for n in (
    '::/128',             # 未指定
    '::1/128',            # 回环
    'fc00::/7',           # 唯一本地地址（内网）
    'fe80::/10',          # 链路本地
    'ff00::/8',           # 多播
))


def _is_forbidden_ip(ip) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if isinstance(ip, ipaddress.IPv4Address):
        return any(ip in net for net in _FORBIDDEN_V4_NETWORKS)
    return any(ip in net for net in _FORBIDDEN_V6_NETWORKS)


def _resolve_host_ips(host: str, port: int) -> Optional[Set]:
    """解析主机名到 IP 集合；解析失败返回 None（交给真实请求失败）。"""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, OSError):
        return None
    ips = set()
    for info in infos:
        addr = info[4][0]
        if not addr:
            continue
        # 去掉 IPv6 zone id（fe80::1%eth0）
        addr = str(addr).split('%', 1)[0]
        try:
            ips.add(ipaddress.ip_address(addr))
        except ValueError:
            continue
    return ips


def validate_public_url(
    url: str,
    *,
    allow_private: bool = False,
    allowed_hosts: Optional[Iterable[str]] = None,
    resolve_dns: bool = True,
) -> str:
    """校验 URL 是否可安全外呼，返回规范化后的 URL；非法抛 UnsafeURLError。"""
    if not isinstance(url, str):
        raise UnsafeURLError('URL 必须为字符串')
    raw = url.strip()
    if not raw or len(raw) > 2048:
        raise UnsafeURLError('URL 不合法')
    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except ValueError as exc:
        raise UnsafeURLError('URL 不合法') from exc
    scheme = (parsed.scheme or '').lower()
    if scheme not in ('http', 'https'):
        raise UnsafeURLError('仅支持 http/https 协议')
    if parsed.username or parsed.password:
        raise UnsafeURLError('URL 不允许携带用户信息')
    host = (parsed.hostname or '').strip().rstrip('.').lower()
    if not host:
        raise UnsafeURLError('URL 缺少主机名')

    allow_set = {str(h).strip().rstrip('.').lower()
                 for h in (allowed_hosts or ()) if h}
    if host in allow_set:
        return raw
    if allow_private:
        return raw

    if host in _BLOCKED_HOSTNAMES or host.endswith('.localhost'):
        raise UnsafeURLError('不允许访问本地或保留主机名')
    # 容器内部服务名（无点单标签）一律视为内网主机
    if '.' not in host and ':' not in host:
        try:
            ipaddress.ip_address(host)
        except ValueError:
            raise UnsafeURLError('不允许访问内网主机名')

    # IP 字面量
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        if _is_forbidden_ip(ip):
            raise UnsafeURLError('不允许访问内网或保留地址')
        return raw

    if resolve_dns:
        ips = _resolve_host_ips(host, port or (443 if scheme == 'https' else 80))
        if ips:
            for resolved in ips:
                if _is_forbidden_ip(resolved):
                    raise UnsafeURLError('不允许访问内网或保留地址')
        # 解析失败不在这里判死：请求阶段自然失败，由调用方收敛为 400。
    return raw


_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


def safe_requests_get(
    url: str,
    *,
    max_redirects: int = 3,
    allow_private: bool = False,
    allowed_hosts: Optional[Iterable[str]] = None,
    timeout=15,
    stream: bool = True,
    headers: Optional[dict] = None,
):
    """带 SSRF 校验与逐跳重定向校验的 requests.get。

    默认 allow_redirects=False：每一跳都先校验目标 URL 再发起请求。
    """
    import requests

    current = url
    for _ in range(max_redirects + 1):
        current = validate_public_url(current, allow_private=allow_private,
                                      allowed_hosts=allowed_hosts)
        resp = requests.get(
            current, headers=headers, stream=stream,
            allow_redirects=False, timeout=timeout)
        status = getattr(resp, 'status_code', 0)
        if status not in _REDIRECT_STATUSES:
            return resp
        location = ''
        resp_headers = getattr(resp, 'headers', None)
        if resp_headers is not None:
            location = (resp_headers.get('Location')
                        or resp_headers.get('location') or '')
        if not location:
            raise UnsafeURLError('重定向缺少目标地址')
        close = getattr(resp, 'close', None)
        if callable(close):
            close()
        current = urljoin(current, location)
    raise UnsafeURLError('URL 重定向次数过多')


def safe_httpx_get(
    url: str,
    *,
    max_redirects: int = 3,
    allow_private: bool = False,
    allowed_hosts: Optional[Iterable[str]] = None,
    timeout=20,
    headers: Optional[dict] = None,
):
    """带 SSRF 校验与逐跳重定向校验的 httpx.get（discovery 专用）。"""
    import httpx

    current = url
    for _ in range(max_redirects + 1):
        current = validate_public_url(current, allow_private=allow_private,
                                      allowed_hosts=allowed_hosts)
        resp = httpx.get(current, headers=headers, timeout=timeout,
                         follow_redirects=False)
        if resp.status_code not in _REDIRECT_STATUSES:
            return resp
        location = resp.headers.get('location') or ''
        if not location:
            raise UnsafeURLError('重定向缺少目标地址')
        current = urljoin(current, location)
    raise UnsafeURLError('URL 重定向次数过多')
