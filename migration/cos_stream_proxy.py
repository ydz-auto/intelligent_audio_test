#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""云端音频只读流代理（浏览器 <- 云 Caddy <- COS 内网）。

背景：异地播放原来要「云 Caddy -> 隧道 -> 本机网关 -> COS」，往返两趟。
本代理部署在云服务器，直接经内网 endpoint 读 COS 并流式返回，播放链路变成
浏览器 <- 云 <- COS 内网，本机带宽与隧道压力归零。

对外入口（Caddy 反代到 127.0.0.1:18990）：
    GET /media?path=<oss://audios/...>&token=<sign_media_token 签发的 token>

约束：
  - 只读：仅支持 GET / HEAD，任何写方法一律 405；
  - 只允许 ALLOWED_PREFIXES（默认 audios）下的对象，拒绝目录穿越；
  - token 与网关 shared/infrastructure/media_token.py 完全同算法，绑定 path；
  - 支持 Range（206 / 416），透传 Content-Range / Content-Length / ETag。

运行环境变量（由 systemd EnvironmentFile 提供）：
    OSS_ACCESS_KEY / OSS_SECRET_KEY / OSS_BUCKET_NAME / OSS_ENDPOINT(内网)
    OSS_REGION / OSS_KEY_PREFIX / MEDIA_TOKEN_SECRET(可选) / PORT / ALLOWED_PREFIXES
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import sys
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import boto3
from botocore.config import Config as BotoConfig
from botocore.exceptions import ClientError

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s %(levelname)s %(message)s',
    stream=sys.stdout,
)
logger = logging.getLogger('cos-stream-proxy')

OSS_ACCESS_KEY = os.environ['OSS_ACCESS_KEY']
OSS_SECRET_KEY = os.environ['OSS_SECRET_KEY']
OSS_BUCKET = os.environ['OSS_BUCKET_NAME']
OSS_ENDPOINT = os.environ.get('OSS_ENDPOINT') or 'https://cos-internal.ap-shanghai.myqcloud.com'
OSS_REGION = os.environ.get('OSS_REGION') or 'ap-shanghai'
OSS_KEY_PREFIX = (os.environ.get('OSS_KEY_PREFIX') or '').strip('/')
PORT = int(os.environ.get('PORT') or 18990)
ALLOWED_PREFIXES = {
    p.strip().strip('/')
    for p in (os.environ.get('ALLOWED_PREFIXES') or 'audios').split(',')
    if p.strip()
}

_CONTENT_TYPES = {
    'wav': 'audio/wav', 'mp3': 'audio/mpeg', 'flac': 'audio/flac',
    'aac': 'audio/aac', 'ogg': 'audio/ogg', 'm4a': 'audio/mp4',
    'wma': 'audio/x-ms-wma', 'opus': 'audio/opus',
}


def _secret() -> bytes:
    explicit = (os.environ.get('MEDIA_TOKEN_SECRET') or '').strip()
    if explicit:
        return explicit.encode('utf-8')
    return hashlib.sha256(f'iat-media|{OSS_SECRET_KEY}'.encode('utf-8')).digest()


def _signature(path: str, exp: int) -> str:
    payload = f'{path}|{exp}'.encode('utf-8')
    return hmac.new(_secret(), payload, hashlib.sha256).hexdigest()


def verify_token(path: str, token: str) -> bool:
    """与网关 media_token.verify_media_token 同口径。"""
    if not path or not token:
        return False
    try:
        exp_s, sig = token.split('.', 1)
        exp = int(exp_s)
    except (ValueError, AttributeError):
        return False
    if exp < int(time.time()):
        return False
    return hmac.compare_digest(sig, _signature(path, exp))


def resolve_object_key(raw_path: str) -> str:
    """把媒体路径归一化为 COS 对象键，并做前缀/穿越校验。"""
    path = urllib.parse.unquote(raw_path or '').replace('\\', '/').strip()
    if path.startswith('oss://'):
        path = path[len('oss://'):]
    elif path.startswith('local://'):
        raise ValueError('local path not allowed')
    path = path.lstrip('/')
    parts = [p for p in path.split('/') if p]
    if not parts or '..' in parts:
        raise ValueError('invalid path')
    if parts[0] not in ALLOWED_PREFIXES:
        raise ValueError('prefix not allowed')
    key = '/'.join(parts)
    return f'{OSS_KEY_PREFIX}/{key}' if OSS_KEY_PREFIX else key


def parse_range(header: str, size: int):
    """解析单段 Range，返回 (start, end) 或 None（无 Range）；非法抛 ValueError。"""
    if not header:
        return None
    value = header.strip()
    if not value.startswith('bytes='):
        raise ValueError('unsupported range unit')
    spec = value[6:].strip()
    if ',' in spec:
        raise ValueError('multiple ranges not supported')
    start_s, _, end_s = spec.partition('-')
    try:
        if start_s == '':
            suffix = int(end_s)
            if suffix <= 0:
                raise ValueError('invalid suffix')
            start = max(size - suffix, 0)
            end = size - 1
        else:
            start = int(start_s)
            end = int(end_s) if end_s else size - 1
    except ValueError:
        raise ValueError('invalid range')
    if start > end or start >= size:
        raise ValueError('range not satisfiable')
    return start, min(end, size - 1)


def _client():
    return boto3.client(
        's3',
        endpoint_url=OSS_ENDPOINT,
        aws_access_key_id=OSS_ACCESS_KEY,
        aws_secret_access_key=OSS_SECRET_KEY,
        region_name=OSS_REGION,
        config=BotoConfig(
            signature_version='s3v4',
            s3={'addressing_style': 'virtual'},
            retries={'max_attempts': 2},
            connect_timeout=5,
            read_timeout=60,
        ),
    )


S3 = _client()


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'iat-cos-stream/1.0'

    def log_message(self, fmt, *args):  # 走 logging，避免 stderr 默认格式
        logger.info('%s %s', self.address_string(), fmt % args)

    def do_GET(self):
        self._serve(head_only=False)

    def do_HEAD(self):
        self._serve(head_only=True)

    def _method_not_allowed(self):
        self._send_text(405, 'Method Not Allowed')

    do_POST = do_PUT = do_DELETE = do_PATCH = _method_not_allowed

    def _send_text(self, code: int, text: str):
        body = text.encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'text/plain; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def _serve(self, head_only: bool):
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path != '/media':
            self._send_text(404, 'Not Found')
            return
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        media_path = (query.get('path') or [''])[0]
        token = (query.get('token') or [''])[0]

        if not verify_token(media_path, token):
            self._send_text(401, 'invalid or expired token')
            return
        try:
            key = resolve_object_key(media_path)
        except ValueError as e:
            self._send_text(403, f'path rejected: {e}')
            return

        try:
            meta = S3.head_object(Bucket=OSS_BUCKET, Key=key)
        except ClientError as e:
            code = e.response.get('Error', {}).get('Code', '')
            if code in ('404', 'NoSuchKey', 'NotFound'):
                self._send_text(404, 'object not found')
            else:
                logger.warning('head_object failed key=%s code=%s', key, code)
                self._send_text(502, 'storage error')
            return

        size = int(meta['ContentLength'])
        ext = key.rsplit('.', 1)[-1].lower() if '.' in key else ''
        content_type = meta.get('ContentType') or _CONTENT_TYPES.get(ext, 'application/octet-stream')

        try:
            rng = parse_range(self.headers.get('Range', ''), size)
        except ValueError:
            self.send_response(416)
            self.send_header('Content-Range', f'bytes */{size}')
            self.send_header('Content-Length', '0')
            self.end_headers()
            return

        headers = {
            'Content-Type': content_type,
            'Accept-Ranges': 'bytes',
            'Cache-Control': 'private, max-age=3600',
        }
        if meta.get('ETag'):
            headers['ETag'] = meta['ETag']

        if rng:
            start, end = rng
            try:
                obj = S3.get_object(Bucket=OSS_BUCKET, Key=key,
                                    Range=f'bytes={start}-{end}')
            except ClientError as e:
                logger.warning('get_object range failed key=%s err=%s', key, e)
                self._send_text(502, 'storage error')
                return
            length = end - start + 1
            self.send_response(206)
            headers['Content-Range'] = f'bytes {start}-{end}/{size}'
            headers['Content-Length'] = str(length)
        else:
            try:
                obj = S3.get_object(Bucket=OSS_BUCKET, Key=key)
            except ClientError as e:
                logger.warning('get_object failed key=%s err=%s', key, e)
                self._send_text(502, 'storage error')
                return
            self.send_response(200)
            headers['Content-Length'] = str(size)

        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        if head_only:
            return
        body = obj['Body']
        try:
            while True:
                chunk = body.read(64 * 1024)
                if not chunk:
                    break
                self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            logger.info('client disconnected key=%s', key)
        finally:
            body.close()


def main():
    server = ThreadingHTTPServer(('127.0.0.1', PORT), Handler)
    server.daemon_threads = True
    logger.info('listening on 127.0.0.1:%s bucket=%s prefixes=%s',
                PORT, OSS_BUCKET, sorted(ALLOWED_PREFIXES))
    server.serve_forever()


if __name__ == '__main__':
    main()
