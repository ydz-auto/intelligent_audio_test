# -*- coding: utf-8 -*-
"""本地主机地址判定（宿主服务自环校验与 audio_agent 启动告警共用口径）。"""
from __future__ import annotations

import ipaddress

_LOCAL_HOSTNAMES = {'', 'localhost'}


def is_local_host(host: str | None, *, include_docker_host: bool = True) -> bool:
    """host 是否指向本机回环/未指定地址（含 127.0.0.0/8、::1、::ffff:127.x）。

    - 空串按 localhost 处理；
    - ``host.docker.internal`` 是 Docker 宿主别名，默认视为本机（容器内访问宿主
      audio_agent 时自环）；
    - 远端 IP/域名返回 False（如直连执行机连服务器发布口 ``10.0.0.9:50052`` 合法）。
    """
    raw = (host or '').strip().lower()
    if raw in _LOCAL_HOSTNAMES:
        return True
    if include_docker_host and raw == 'host.docker.internal':
        return True
    try:
        ip = ipaddress.ip_address(raw.strip('[]'))
    except ValueError:
        return False
    if ip.is_loopback or ip.is_unspecified:
        return True
    mapped = getattr(ip, 'ipv4_mapped', None)
    return bool(mapped and (mapped.is_loopback or mapped.is_unspecified))
