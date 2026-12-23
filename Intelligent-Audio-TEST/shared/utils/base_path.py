# -*- coding: utf-8 -*-
"""上下文根 / 子路径部署（BASE_PATH）公共工具。

平台默认部署在站点根路径（``/``）。需要挂到某个 URL 前缀（例如 ``/agent``）
时，前后端统一读取环境变量 ``BASE_PATH``：

- 前端构建期通过 ``BASE_PATH`` 注入资源前缀、路由 basepath、API/WS/SSE 前缀；
- 外层 nginx 反向代理剥离该前缀后再转发给 api_gateway（后端路由不变）；
- 后端生成对外链接（OAuth 回调/前端跳转、分享链接、skill 包 base_url、
  音频取流地址等）时用本模块补上前缀，避免链路仍指向站点根。

``X-Forwarded-Prefix`` 仅在未显式配置 ``BASE_PATH`` 时作为兜底来源（反向代理
可注入），并做严格白名单校验，防止不可信请求头污染生成的链接。
"""
from __future__ import annotations

import os
import re
from typing import Optional
from urllib.parse import urlsplit, urlunsplit

_SAFE_SEGMENT_RE = re.compile(r'^[A-Za-z0-9._~-]+$')
_ABSOLUTE_URL_RE = re.compile(r'^[A-Za-z][A-Za-z0-9+.-]*://')


def normalize_base_path(value: Optional[str]) -> str:
    """规范化部署前缀：'' 或 ``/agent`` 形态（无尾斜杠、拒绝非法字符）。"""
    raw = (value or '').strip()
    if not raw or raw == '/' or raw.startswith('//'):
        return ''
    if not raw.startswith('/'):
        raw = '/' + raw
    raw = re.sub(r'/+', '/', raw).rstrip('/')
    if raw == '/':
        return ''
    parts = raw.strip('/').split('/')
    if any(
        not part or part in ('.', '..') or not _SAFE_SEGMENT_RE.match(part)
        for part in parts
    ):
        return ''
    return raw


def configured_base_path() -> str:
    """当前进程配置的部署前缀（环境变量 BASE_PATH）。"""
    return normalize_base_path(os.environ.get('BASE_PATH', ''))


def request_base_path(request=None, configured: Optional[str] = None) -> str:
    """解析本次请求的部署前缀：配置优先，其次受控的 X-Forwarded-Prefix。

    ``configured`` 允许调用方传入已加载的配置值（如 Config.BASE_PATH）；
    缺省/空值时回落当前环境变量 BASE_PATH，再回落请求头。
    """
    base = normalize_base_path(configured) if configured else ''
    if not base:
        base = configured_base_path()
    if base:
        return base
    if request is not None:
        headers = getattr(request, 'headers', None)
        if headers is not None:
            forwarded = ''
            try:
                forwarded = headers.get('x-forwarded-prefix', '')
                if not forwarded and hasattr(headers, 'items'):
                    for key, value in headers.items():
                        if str(key).lower() == 'x-forwarded-prefix':
                            forwarded = value
                            break
            except Exception:  # noqa: BLE001 — 非标准 headers 对象时忽略
                forwarded = ''
            return normalize_base_path(forwarded)
    return ''


def with_base_path(path: str, base_path: Optional[str] = None) -> str:
    """给站内路径补上部署前缀（幂等；绝对 URL / 协议相对 URL 原样返回）。"""
    base = (
        configured_base_path()
        if base_path is None
        else normalize_base_path(base_path)
    )
    if not base or not path:
        return path
    if _ABSOLUTE_URL_RE.match(path) or path.startswith('//'):
        return path
    if (
        path == base
        or path.startswith(base + '/')
        or path.startswith(base + '?')
        or path.startswith(base + '#')
    ):
        return path
    return base + (path if path.startswith('/') else '/' + path)


def with_base_path_url(url: str, base_path: Optional[str] = None) -> str:
    """给绝对 URL / origin 的 path 部分补上部署前缀（幂等）。"""
    base = (
        configured_base_path()
        if base_path is None
        else normalize_base_path(base_path)
    )
    if not base or not url:
        return url
    if not _ABSOLUTE_URL_RE.match(url):
        return with_base_path(url, base)
    parts = urlsplit(url)
    path = parts.path or ''
    if path == base or path.startswith(base + '/') or (
        path.rstrip('/') == base
    ):
        return url
    new_path = (path.rstrip('/') + base) if path not in ('', '/') else base
    return urlunsplit(
        (parts.scheme, parts.netloc, new_path, parts.query, parts.fragment)
    )


__all__ = [
    'configured_base_path',
    'normalize_base_path',
    'request_base_path',
    'with_base_path',
    'with_base_path_url',
]
