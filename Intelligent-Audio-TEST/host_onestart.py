#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""宿主执行器三件套（e2e / audio_agent / device）一键启动入口。

部署口径（owner 裁定）：
- 方案甲（全云生产栈）与方案乙（本机 Docker 主栈 + 云端薄壳）都**优先直连**：
  ``logs/host_services/remote.env`` 配 ``IAT_CONNECT_MODE=direct`` + ``IAT_SERVER_HOST=<服务器>``，
  端口写服务器实际发布端口；直连探测通过就不起 SSH 隧道。
- 直连不通才回退隧道：``IAT_CONNECT_MODE=tunnel``，端点 ``127.0.0.1:530xx``，
  由对应方案的隧道脚本提供（只启动这一份，不混用）。
- 方案甲隧道 ``ssh_tunnels.ps1`` 与方案乙隧道 ``ssh_tunnels_local.ps1`` 严格隔离：
  ``IAT_DEPLOY_SCHEME=alpha|beta``（缺省按 remote.env 自动推断）决定选哪份脚本，
  并校验脚本转发端口不串台（甲：5433/6379/530xx/53000；乙：18888/18889）。
- 方案甲资产（``ssh_tunnels.ps1`` / ``ssh_tunnels_watchdog.ps1`` /
  ``scripts/host_services/ssh_tunnel.ps1`` / ``autostart.ps1``）只调用、不修改。
- 宿主三件套启停仍走 ``scripts/host_services/control.py`` 的现成函数；本脚本只负责
  解析连接方案、按需起隧道、拉起三件套并做健康检查，不触碰 compose / 线上服务。

用法（仓库根目录，``python host_onestart.py`` 缺省等价 ``start``）：

    python host_onestart.py                    # 一键启动（直连优先，失败回退隧道）
    python host_onestart.py start --audio-mode shim
    python host_onestart.py plan               # 只打印选择结果与端点，不启动
    python host_onestart.py status             # 宿主服务 + 数据面端点状态
    python host_onestart.py health             # 宿主三件套 + 数据面 gRPC/基础设施探测
    python host_onestart.py restart host
    python host_onestart.py restart tunnel
    python host_onestart.py stop               # 只停宿主三件套
    python host_onestart.py stop --tunnel      # 先停三件套，再停本方案隧道脚本
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO))


def _import_control():
    """导入 control.py；其 import 期配置校验（如非法 IAT_EXECUTOR_MODE）失败时
    与 stack.py/CLI 风格一致打印一行 [fail] 并退出非 0，不直接抛 traceback。"""
    try:
        from scripts.host_services import control as module
    except ValueError as exc:
        print(f'[fail] 加载 control.py 失败: {exc}', flush=True)
        raise SystemExit(1)
    return module


control = _import_control()

REMOTE_ENV = REPO / 'logs' / 'host_services' / 'remote.env'
TUNNEL_SCRIPTS = {
    'alpha': 'ssh_tunnels.ps1',
    'beta': 'ssh_tunnels_local.ps1',
}
# 隧道脚本的本地监听端口集合（用于隔离校验：甲/乙不得串台、不得互相占端口）。
ALPHA_TUNNEL_LOCAL_PORTS = frozenset({
    5433, 6379, 53061, 53067, 53068, 53069, 53091, 53052, 53000,
})
BETA_TUNNEL_LOCAL_PORTS = frozenset({18888, 18889})
BETA_TUNNEL_REQUIRED_PORTS = BETA_TUNNEL_LOCAL_PORTS
ALPHA_TUNNEL_REQUIRED_PORTS = ALPHA_TUNNEL_LOCAL_PORTS

_SCHEME_ALIASES = {
    'alpha': 'alpha', 'a': 'alpha', '甲': 'alpha', 'cloud': 'alpha',
    'prod': 'alpha', 'scheme-a': 'alpha', 'scheme_a': 'alpha',
    'beta': 'beta', 'b': 'beta', '乙': 'beta', 'local': 'beta',
    'local-docker': 'beta', 'local_docker': 'beta',
    'scheme-b': 'beta', 'scheme_b': 'beta',
}
_LOOPBACK_HOSTS = {'', '127.0.0.1', 'localhost', '::1', '0.0.0.0', 'host.docker.internal'}

# 数据面 URL 端点：(标签, 环境变量, URL 未写端口时的缺省端口)
_URL_ENDPOINTS = (
    ('postgres', 'DATABASE_URL', 5432),
    ('redis', 'REDIS_URL', 6379),
    ('gateway', 'STORAGE_SERVER_FETCH_URL', None),
)
# 数据面 gRPC 端点：(标签, HOST 变量, PORT 变量, 直连时是否把回环 HOST 换成 IAT_SERVER_HOST)
# 与 control.py 对齐：AUDIO_SERVICE_HOST 不参与直连改写（须在 remote.env 显式给出）。
_GRPC_ENDPOINTS = (
    ('task_service gRPC', 'TASK_SERVICE_HOST', 'TASK_SERVICE_GRPC_PORT', True),
    ('algorithm_service gRPC', 'ALGORITHM_SERVICE_HOST',
     'ALGORITHM_SERVICE_GRPC_PORT', True),
    ('report_service gRPC', 'REPORT_SERVICE_HOST',
     'REPORT_SERVICE_GRPC_PORT', True),
    ('auth_service gRPC', 'AUTH_SERVICE_HOST', 'AUTH_SERVICE_GRPC_PORT', True),
    ('evaluation_service gRPC', 'EVALUATION_SERVICE_HOST',
     'EVALUATION_SERVICE_GRPC_PORT', True),
    ('api_test_service gRPC', 'API_TEST_SERVICE_HOST',
     'API_TEST_SERVICE_GRPC_PORT', True),
    ('transfer_agent gRPC', 'TRANSFER_AGENT_SERVICE_HOST',
     'TRANSFER_AGENT_GRPC_PORT', False),
    ('audio_service(数据面) gRPC', 'AUDIO_SERVICE_HOST',
     'AUDIO_SERVICE_GRPC_PORT', False),
)

# 进程环境覆盖 remote.env 的配置键（与 control.py 对连接形态的取值优先级一致）。
# 数据面端点一律以 remote.env 为准：control.host_env() 末尾也是 remote.env 覆盖
# 进程环境，且 pytest/IDE 常驻 DATABASE_URL 等测试变量不能污染真实部署配置。
_OVERRIDE_KEYS = (
    'IAT_CONNECT_MODE', 'IAT_SERVER_HOST', 'IAT_DEPLOY_SCHEME',
)

_FORWARD_RE = re.compile(r"['\"]-L['\"]\s*,\s*['\"]([^'\"]+)['\"]")
_PROBE_PORTS_RE = re.compile(r'\$ProbePorts\s*=\s*@\(([^)]*)\)')


class OnestartError(ValueError):
    """配置/隧道/探测阶段的确定性错误（CLI 捕获后打印 [fail] 并退出 1）。"""


# ---------------------------------------------------------------- 基础解析

def parse_env_file(path) -> dict[str, str]:
    """读取 remote.env（与 control.py 同口径）：UTF-8，跳过空行/注释，保留等号后原文。"""
    file_path = Path(path)
    values: dict[str, str] = {}
    if not file_path.is_file():
        return values
    for line in file_path.read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, value = line.split('=', 1)
        values[key.strip()] = value.strip()
    return values


def load_values(remote_env=REMOTE_ENV, environ=None) -> dict[str, str]:
    """remote.env + 进程环境覆盖（进程环境优先，空串不覆盖）。"""
    env = os.environ if environ is None else environ
    values = parse_env_file(remote_env)
    for key in _OVERRIDE_KEYS:
        if key in env and str(env[key]).strip() != '':
            values[key] = str(env[key]).strip()
    return values


def normalize_scheme(raw) -> str:
    """把方案写法归一为 alpha / beta；非法值直接报错。"""
    if raw is None or str(raw).strip() == '':
        raise OnestartError('方案不能为空（仅支持 alpha/beta，别名 a/b/甲/乙/cloud/local）')
    key = str(raw).strip().lower()
    scheme = _SCHEME_ALIASES.get(key)
    if scheme is None:
        raise OnestartError(
            f'未知部署方案: {raw!r}（仅支持 alpha/beta，别名 a/b/甲/乙/cloud/local）')
    return scheme


def is_loopback_host(host: str) -> bool:
    return (host or '').strip().lower().strip('[]') in _LOOPBACK_HOSTS


def detect_scheme(values: dict[str, str], *, docker_available=None) -> str:
    """判定部署方案：显式 IAT_DEPLOY_SCHEME 优先，其次按配置/环境推断。

    推断口径：
    - ``IAT_SERVER_HOST`` 为非回环地址 → alpha（执行机直连云服务器）；
    - 本机有 Docker CLI，或 remote.env 指向回环地址（本机主栈）→ beta；
    - 其余（无 Docker 的隧道执行机）→ alpha（沿用历史 ``ssh_tunnels.ps1``）。
    """
    raw = (values.get('IAT_DEPLOY_SCHEME') or '').strip()
    if raw:
        return normalize_scheme(raw)
    host = (values.get('IAT_SERVER_HOST') or '').strip()
    if host and not is_loopback_host(host):
        return 'alpha'
    if docker_available is None:
        docker_available = shutil.which('docker') is not None
    if docker_available:
        return 'beta'
    if host and is_loopback_host(host):
        return 'beta'
    return 'alpha'


# ---------------------------------------------------------------- 隧道脚本解析

@dataclass(frozen=True)
class Forward:
    local_host: str
    local_port: int
    target_host: str
    target_port: int


@dataclass(frozen=True)
class TunnelProfile:
    scheme: str
    script: Path
    forwards: tuple[Forward, ...]
    probe_ports: tuple[int, ...]

    @property
    def local_ports(self) -> frozenset[int]:
        return frozenset(item.local_port for item in self.forwards)

    @property
    def reverse_port_map(self) -> dict[int, int]:
        """服务器目标口 → 本机隧道口（direct 端口 → tunnel 端口换算）。"""
        mapping: dict[int, int] = {}
        for item in self.forwards:
            mapping.setdefault(item.target_port, item.local_port)
        return mapping


def parse_tunnel_forwards(text: str) -> list[Forward]:
    """从 PowerShell 隧道脚本里解析 ``-L`` 转发（忽略注释行）。"""
    forwards: list[Forward] = []
    cleaned = '\n'.join(
        line for line in text.splitlines() if not line.lstrip().startswith('#'))
    for spec in _FORWARD_RE.findall(cleaned):
        parts = spec.split(':')
        try:
            if len(parts) == 3:
                local_host, local_port, target_host, target_port = (
                    '127.0.0.1', int(parts[0]), parts[1], int(parts[2]))
            elif len(parts) == 4:
                local_host, local_port, target_host, target_port = (
                    parts[0], int(parts[1]), parts[2], int(parts[3]))
            else:
                raise ValueError(f'无法解析转发规格 {spec!r}')
        except ValueError as exc:
            raise OnestartError(f'隧道脚本转发规格非法: {spec!r}: {exc}') from exc
        forwards.append(Forward(local_host, local_port, target_host, target_port))
    return forwards


def parse_probe_ports(text: str) -> list[int]:
    """解析脚本里的 ``$ProbePorts = @(...)``；缺失返回空列表。"""
    match = _PROBE_PORTS_RE.search(text)
    if not match:
        return []
    ports: list[int] = []
    for token in re.split(r'[,\s]+', match.group(1).strip()):
        if token:
            ports.append(int(token))
    return ports


def validate_tunnel_profile(scheme: str, forwards: list[Forward],
                            probe_ports=()) -> None:
    """校验隧道脚本与本方案匹配：必需端口齐全、不含另一方案端口、本地口不重映射。"""
    if scheme not in TUNNEL_SCRIPTS:
        raise OnestartError(f'未知部署方案: {scheme!r}')
    local_ports = {item.local_port for item in forwards}
    if scheme == 'alpha':
        required = ALPHA_TUNNEL_REQUIRED_PORTS
        forbidden = BETA_TUNNEL_LOCAL_PORTS
        forbidden_name = '方案乙专用端口（ssh_tunnels_local.ps1）'
    else:
        required = BETA_TUNNEL_REQUIRED_PORTS
        forbidden = ALPHA_TUNNEL_LOCAL_PORTS
        forbidden_name = '方案甲专用端口（ssh_tunnels.ps1）'
    missing = sorted(required - local_ports)
    if missing:
        raise OnestartError(
            f'方案 {scheme} 隧道脚本缺少必需转发端口 {missing}：'
            f'可能选错脚本（甲={TUNNEL_SCRIPTS["alpha"]}，乙={TUNNEL_SCRIPTS["beta"]}）')
    conflict = sorted(forbidden & local_ports)
    if conflict:
        raise OnestartError(
            f'方案 {scheme} 隧道脚本混入{forbidden_name} {conflict}：'
            '甲/乙隧道必须分开，不允许混用或互相占端口')
    probe_conflict = sorted(set(probe_ports) & forbidden)
    if probe_conflict:
        raise OnestartError(
            f'方案 {scheme} 隧道探测端口混入{forbidden_name} {probe_conflict}')
    seen: dict[int, int] = {}
    for item in forwards:
        previous = seen.get(item.local_port)
        if previous is not None and previous != item.target_port:
            raise OnestartError(
                f'方案 {scheme} 隧道本地端口 :{item.local_port} 被转发到多个目标')
        seen[item.local_port] = item.target_port


def load_tunnel_profile(scheme: str, repo=REPO) -> TunnelProfile:
    """按方案加载并校验隧道脚本（只读脚本内容，不执行）。"""
    scheme = normalize_scheme(scheme)
    script = Path(repo) / TUNNEL_SCRIPTS[scheme]
    if not script.is_file():
        raise OnestartError(f'未找到方案 {scheme} 隧道脚本: {script}')
    text = script.read_text(encoding='utf-8', errors='replace')
    forwards = parse_tunnel_forwards(text)
    probe_ports = parse_probe_ports(text)
    validate_tunnel_profile(scheme, forwards, probe_ports)
    return TunnelProfile(scheme, script, tuple(forwards), tuple(probe_ports))


# ---------------------------------------------------------------- 端点与探测

@dataclass(frozen=True)
class Endpoint:
    label: str
    host: str
    port: int

    @property
    def address(self) -> str:
        return f'{self.host}:{self.port}'


@dataclass
class ProbeResult:
    available: bool
    host: str
    endpoints: list[Endpoint] = field(default_factory=list)
    unreachable: list[Endpoint] = field(default_factory=list)
    invalid: list[str] = field(default_factory=list)
    reason: str = ''


def tcp_probe(host: str, port: int, timeout: float = 1.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _url_address(raw: str, default_port):
    parsed = urllib.parse.urlsplit(raw)
    if not parsed.hostname:
        raise ValueError('URL 缺少主机')
    port = parsed.port
    if port is None:
        if default_port is not None:
            port = default_port
        elif parsed.scheme == 'http':
            port = 80
        elif parsed.scheme == 'https':
            port = 443
        else:
            raise ValueError('URL 缺少端口')
    if not (0 < int(port) < 65536):
        raise ValueError(f'端口越界: {port}')
    return parsed, int(port)


def _replace_url_host_port(raw: str, host: str, port: int) -> str:
    parsed = urllib.parse.urlsplit(raw)
    userinfo = ''
    if '@' in parsed.netloc:
        userinfo = parsed.netloc.rsplit('@', 1)[0] + '@'
    host_part = f'[{host}]' if ':' in host and not host.startswith('[') else host
    netloc = f'{userinfo}{host_part}:{port}'
    return urllib.parse.urlunsplit(
        (parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))


def build_data_plane_endpoints(values: dict[str, str], *, mode: str,
                               server_host: str = ''):
    """按连接形态构造待探测的数据面端点，返回 (endpoints, invalid_reasons)。

    与 control.py 的 host_env/_apply_connect_mode 口径一致：
    - direct：URL/已改写主机变量中的回环地址换成 server_host；
      AUDIO_SERVICE_HOST 不参与改写（remote.env 显式给值）；
    - tunnel：数据面主机统一 127.0.0.1（端口取 remote.env 里隧道口径）。
    """
    endpoints: list[Endpoint] = []
    invalid: list[str] = []
    for label, key, default_port in _URL_ENDPOINTS:
        raw = (values.get(key) or '').strip()
        if not raw:
            continue
        try:
            parsed, port = _url_address(raw, default_port)
        except ValueError as exc:
            invalid.append(f'{key}: {exc}')
            continue
        if mode == 'direct':
            host = (server_host if is_loopback_host(parsed.hostname)
                    else parsed.hostname)
        else:
            host = '127.0.0.1'
        endpoints.append(Endpoint(label, host, port))
    for label, host_var, port_var, direct_rewrite in _GRPC_ENDPOINTS:
        raw_port = (values.get(port_var) or '').strip()
        if not raw_port:
            continue
        try:
            port = int(raw_port)
            if not (0 < port < 65536):
                raise ValueError(f'端口越界: {raw_port}')
        except ValueError as exc:
            invalid.append(f'{port_var}: {exc}')
            continue
        raw_host = (values.get(host_var) or '').strip()
        if mode == 'direct':
            host = raw_host or '127.0.0.1'
            if direct_rewrite and is_loopback_host(host):
                host = server_host or '127.0.0.1'
        else:
            host = raw_host or '127.0.0.1'
        endpoints.append(Endpoint(label, host, port))
    return endpoints, invalid


def probe_direct(values: dict[str, str], probe=None, timeout: float = 1.0) -> ProbeResult:
    """探测直连数据面是否可用（全部配置端点 TCP 可达才算可用）。"""
    host = (values.get('IAT_SERVER_HOST') or '').strip()
    if not host:
        return ProbeResult(False, '', reason='IAT_CONNECT_MODE=direct 缺少 IAT_SERVER_HOST')
    audio_host = (values.get('AUDIO_SERVICE_HOST') or '').strip()
    audio_port = (values.get('AUDIO_SERVICE_GRPC_PORT') or '').strip()
    if not audio_host or not audio_port:
        missing = [name for name, value in (
            ('AUDIO_SERVICE_HOST', audio_host),
            ('AUDIO_SERVICE_GRPC_PORT', audio_port)) if not value]
        return ProbeResult(
            False, host,
            reason='直连缺少 AUDIO_SERVICE_* 配置（' + ', '.join(missing) +
                   '）：需成对提供数据面主机与端口')
    if is_loopback_host(audio_host) and audio_port == '50052':
        return ProbeResult(
            False, host,
            reason='AUDIO_SERVICE_HOST 指向本机回环 50052（与本机 audio_agent 自环），'
                   '直连需在 remote.env 显式写服务器数据面地址/端口')
    endpoints, invalid = build_data_plane_endpoints(
        values, mode='direct', server_host=host)
    if invalid:
        return ProbeResult(False, host, endpoints=endpoints, invalid=invalid,
                           reason='数据面端点配置非法: ' + '; '.join(invalid))
    if not endpoints:
        return ProbeResult(False, host,
                           reason='remote.env 未配置可探测的数据面端点（PG/Redis/gRPC/网关）')
    probe_fn = probe or (lambda h, p: tcp_probe(h, p, timeout))
    cache: dict[tuple[str, int], bool] = {}
    unreachable: list[Endpoint] = []
    for endpoint in endpoints:
        key = (endpoint.host, endpoint.port)
        if key not in cache:
            try:
                cache[key] = bool(probe_fn(endpoint.host, endpoint.port))
            except Exception:
                cache[key] = False
        if not cache[key]:
            unreachable.append(endpoint)
    if unreachable:
        detail = ', '.join(f'{e.label}={e.address}' for e in unreachable)
        return ProbeResult(False, host, endpoints=endpoints,
                           unreachable=unreachable, reason=f'直连不可达: {detail}')
    return ProbeResult(True, host, endpoints=endpoints)


def build_tunnel_values(values: dict[str, str], profile: TunnelProfile):
    """把直连口径的 remote.env 换算成隧道口径（127.0.0.1 + 本方案隧道口）。

    方案甲：服务端发布口按隧道脚本 ``-L`` 反查成本机隧道口（如 5432→5433、
    50052→53052、15000→53000）；方案乙：数据面本就在本机主栈，端口保持不变，
    隧道脚本只负责云端薄壳的 18888/18889。返回 (新值字典, 告警列表)。
    """
    result = dict(values)
    reverse = profile.reverse_port_map
    local_ports = profile.local_ports
    warnings: list[str] = []

    def map_port(port: int, source: str) -> int:
        if port in reverse:
            return reverse[port]
        if port in local_ports:
            return port
        if profile.scheme == 'alpha':
            warnings.append(
                f'{source} 端口 {port} 未被 {profile.script.name} 转发，保持原端口')
        return port

    for _label, key, default_port in _URL_ENDPOINTS:
        raw = (result.get(key) or '').strip()
        if not raw:
            continue
        try:
            _parsed, port = _url_address(raw, default_port)
        except ValueError as exc:
            raise OnestartError(f'{key} 配置非法，无法换算隧道端点: {exc}') from exc
        new_port = map_port(port, key)
        result[key] = _replace_url_host_port(raw, '127.0.0.1', new_port)

    for _label, host_var, port_var, _rewrite in _GRPC_ENDPOINTS:
        raw_port = (result.get(port_var) or '').strip()
        if raw_port:
            try:
                port = int(raw_port)
                if not (0 < port < 65536):
                    raise ValueError(f'端口越界: {raw_port}')
            except ValueError as exc:
                raise OnestartError(
                    f'{port_var} 配置非法，无法换算隧道端点: {exc}') from exc
            result[port_var] = str(map_port(port, port_var))
        result[host_var] = '127.0.0.1'
    result['IAT_CONNECT_MODE'] = 'tunnel'
    return result, warnings


def probe_endpoints(endpoints: list[Endpoint], probe=None) -> ProbeResult:
    probe_fn = probe or (lambda h, p: tcp_probe(h, p))
    cache: dict[tuple[str, int], bool] = {}
    unreachable: list[Endpoint] = []
    for endpoint in endpoints:
        key = (endpoint.host, endpoint.port)
        if key not in cache:
            try:
                cache[key] = bool(probe_fn(endpoint.host, endpoint.port))
            except Exception:
                cache[key] = False
        if not cache[key]:
            unreachable.append(endpoint)
    host = endpoints[0].host if endpoints else ''
    if unreachable:
        detail = ', '.join(f'{e.label}={e.address}' for e in unreachable)
        return ProbeResult(False, host, endpoints=list(endpoints),
                           unreachable=unreachable, reason=f'不可达: {detail}')
    return ProbeResult(True, host, endpoints=list(endpoints))


# ---------------------------------------------------------------- 方案选择

@dataclass
class ConnectPlan:
    scheme: str
    mode: str                       # direct | tunnel
    reason: str
    server_host: str
    endpoints: list[Endpoint]
    runtime_values: dict[str, str]
    tunnel_profile: TunnelProfile | None = None
    direct_result: ProbeResult | None = None
    warnings: list[str] = field(default_factory=list)


def resolve_plan(values: dict[str, str], *, cli_mode: str = 'auto', probe=None,
                 scheme_override=None, repo=REPO, docker_available=None,
                 probe_timeout: float = 1.0) -> ConnectPlan:
    """解析连接方案：直连优先、直连不通才回退对应方案隧道。

    ``cli_mode``：auto（按配置自动选择）| direct（强制直连，失败报错）|
    tunnel（强制隧道）。auto 下显式 ``IAT_CONNECT_MODE=tunnel`` 视为用户指定隧道；
    未写模式但给了 ``IAT_SERVER_HOST`` 也先尝试直连；直连不可用回退隧道。
    """
    if cli_mode not in ('auto', 'direct', 'tunnel'):
        raise OnestartError(f'未知连接模式: {cli_mode!r}（auto|direct|tunnel）')
    scheme = (normalize_scheme(scheme_override) if scheme_override
              else detect_scheme(values, docker_available=docker_available))
    raw_cfg_mode = (values.get('IAT_CONNECT_MODE') or '').strip().lower()
    if raw_cfg_mode and raw_cfg_mode not in ('direct', 'tunnel'):
        raise OnestartError(
            f'IAT_CONNECT_MODE 取值非法: {raw_cfg_mode!r}（仅支持 direct|tunnel）')

    if cli_mode == 'tunnel':
        prefer_direct = False
        tunnel_reason = '按命令行 --mode tunnel 使用隧道'
    elif cli_mode == 'direct':
        prefer_direct = True
        tunnel_reason = ''
    else:
        if raw_cfg_mode == 'direct':
            prefer_direct = True
        elif raw_cfg_mode == 'tunnel':
            prefer_direct = False
        else:
            prefer_direct = bool((values.get('IAT_SERVER_HOST') or '').strip())
        tunnel_reason = '按 remote.env 指定使用隧道'

    direct_result = None
    if prefer_direct:
        direct_result = probe_direct(values, probe=probe, timeout=probe_timeout)
        host = (values.get('IAT_SERVER_HOST') or '').strip()
        if direct_result.available:
            runtime = dict(values)
            runtime['IAT_CONNECT_MODE'] = 'direct'
            return ConnectPlan(
                scheme=scheme, mode='direct',
                reason='直连探测通过，跳过 SSH 隧道',
                server_host=host, endpoints=direct_result.endpoints,
                runtime_values=runtime, direct_result=direct_result)
        if cli_mode == 'direct':
            raise OnestartError(f'直连不可用（--mode direct 不回退隧道）: {direct_result.reason}')
        tunnel_reason = f'直连不可用（{direct_result.reason}），回退隧道'

    try:
        profile = load_tunnel_profile(scheme, repo=repo)
    except OnestartError:
        raise
    tunnel_values, warnings = build_tunnel_values(values, profile)
    endpoints, invalid = build_data_plane_endpoints(
        tunnel_values, mode='tunnel')
    if invalid:
        raise OnestartError('隧道数据面端点配置非法: ' + '; '.join(invalid))
    return ConnectPlan(
        scheme=scheme, mode='tunnel',
        reason=f'{tunnel_reason}（{profile.script.name}）',
        server_host='', endpoints=endpoints,
        runtime_values=tunnel_values, tunnel_profile=profile,
        direct_result=direct_result, warnings=warnings)


# ---------------------------------------------------------------- 隧道执行

def _powershell() -> str:
    """优先 pwsh 7，回退 Windows PowerShell 5.1（与 stack.py 同口径）。"""
    return shutil.which('pwsh') or shutil.which('powershell') or 'powershell'


def run_tunnel_script(profile: TunnelProfile, action: str) -> int:
    """委托方案对应的隧道脚本（甲=ssh_tunnels.ps1 / 乙=ssh_tunnels_local.ps1）。"""
    if not profile.script.is_file():
        print(f'[fail] 未找到隧道脚本 {profile.script}', flush=True)
        return 1
    cmd = [_powershell(), '-NoProfile', '-ExecutionPolicy', 'Bypass',
           '-File', str(profile.script), action]
    return subprocess.run(cmd, cwd=str(REPO)).returncode


@dataclass
class TunnelWaitResult:
    ready: bool
    open_ports: list[int]
    missing_ports: list[int]


def wait_tunnel_ready(profile: TunnelProfile, probe=None, timeout: float = 30.0,
                      interval: float = 0.5, *, clock=None, sleep=None
                      ) -> TunnelWaitResult:
    """等待本方案隧道探测端口全部监听（甲探 5433/6379/53061/53052/53000，乙探 18888）。"""
    ports = list(profile.probe_ports) or sorted(profile.local_ports)
    if not ports:
        return TunnelWaitResult(True, [], [])
    probe_fn = probe or (lambda h, p: tcp_probe(h, p))
    clock = clock or time.monotonic
    sleep = sleep or time.sleep
    deadline = clock() + timeout
    while True:
        open_ports = [p for p in ports if probe_fn('127.0.0.1', p)]
        missing = [p for p in ports if p not in open_ports]
        if not missing:
            return TunnelWaitResult(True, open_ports, [])
        if clock() >= deadline:
            return TunnelWaitResult(False, open_ports, missing)
        sleep(interval)


def apply_plan_to_control(control_module, plan: ConnectPlan) -> None:
    """把解析好的方案注入 control 模块（端点/连接形态/服务器主机）。"""
    control_module.CONNECT_MODE = plan.mode
    control_module.SERVER_HOST = plan.server_host if plan.mode == 'direct' else ''
    control_module.REMOTE_VALUES = dict(plan.runtime_values)


# ---------------------------------------------------------------- 健康检查

@dataclass(frozen=True)
class HealthCheck:
    group: str
    name: str
    target: str
    ok: bool
    detail: str = ''


def collect_host_checks(control_module, probe) -> list[HealthCheck]:
    checks: list[HealthCheck] = []
    for name, port, pid in control_module.status():
        ok = bool(probe('127.0.0.1', port))
        detail = f'pid={pid}' if pid else ''
        checks.append(HealthCheck('宿主三件套', name, f'127.0.0.1:{port}', ok, detail))
    grpc_port = int(getattr(control_module, 'E2E_GRPC_PORT', 50051))
    checks.append(HealthCheck(
        '宿主三件套', 'e2e_test_service gRPC',
        f'127.0.0.1:{grpc_port}', bool(probe('127.0.0.1', grpc_port))))
    return checks


def collect_data_plane_checks(plan: ConnectPlan, probe) -> list[HealthCheck]:
    group = (f'数据面（直连 {plan.server_host}）' if plan.mode == 'direct'
             else '数据面（隧道 127.0.0.1）')
    checks: list[HealthCheck] = []
    for endpoint in plan.endpoints:
        ok = bool(probe(endpoint.host, endpoint.port))
        checks.append(HealthCheck(group, endpoint.label, endpoint.address, ok))
    return checks


def format_health(checks: list[HealthCheck], plan: ConnectPlan | None = None) -> str:
    lines: list[str] = []
    if plan is not None:
        header = f'[health] scheme={plan.scheme} mode={plan.mode}'
        if plan.mode == 'direct' and plan.server_host:
            header += f' host={plan.server_host}'
        lines.append(header)
    current_group = None
    for check in checks:
        if check.group != current_group:
            lines.append(f'[{check.group}]')
            current_group = check.group
        mark = 'PASS' if check.ok else 'FAIL'
        detail = f' ({check.detail})' if check.detail else ''
        lines.append(f'  [{mark}] {check.name:<24} {check.target}{detail}')
    passed = sum(1 for check in checks if check.ok)
    failed = [check.name for check in checks if not check.ok]
    summary = f'{passed}/{len(checks)} PASS'
    if failed:
        summary += f'，FAIL: {", ".join(failed)}'
    lines.append('')
    lines.append(summary)
    return '\n'.join(lines)


def format_plan(plan: ConnectPlan) -> str:
    lines = [f'[plan] scheme={plan.scheme} mode={plan.mode} :: {plan.reason}']
    if plan.mode == 'direct':
        lines.append(f'  数据面: 直连 {plan.server_host}（不启动 SSH 隧道）')
    elif plan.tunnel_profile is not None:
        ports = sorted(plan.tunnel_profile.local_ports)
        lines.append(
            f'  隧道: {plan.tunnel_profile.script.name}（本机端口 {ports}）')
    for warning in plan.warnings:
        lines.append(f'  [warn] {warning}')
    for endpoint in plan.endpoints:
        lines.append(f'  端点: {endpoint.label} -> {endpoint.address}')
    return '\n'.join(lines)


# ---------------------------------------------------------------- 宿主三件套

def start_host_services(plan: ConnectPlan, args, control_module, printer) -> int:
    apply_plan_to_control(control_module, plan)
    steps = (
        ('device_service', lambda: control_module.start_device()),
        ('audio_agent', lambda: control_module.start_audio(
            mode=args.audio_mode, check_timeout=args.check_timeout)),
        ('e2e_test_service', lambda: control_module.start_e2e()),
    )
    for name, start in steps:
        try:
            ok, msg = start()
        except RuntimeError as exc:
            # control.host_env() 的自环/端点校验等运行期错误：打一行 [fail] 返回非 0
            printer(f'[fail] {name} 启动失败: {exc}')
            return 1
        printer(msg)
        if not ok:
            return 1
    return 0


def stop_host_services(control_module, printer) -> int:
    """先停 e2e（经 gRPC 调 device/audio），再停 audio/device（与 stack.py 一致）。"""
    rc = 0
    for name, stop in (('e2e_test_service', control_module.stop_e2e),
                       ('audio_agent', control_module.stop_audio),
                       ('device_service', control_module.stop_device)):
        try:
            ok, msg = stop()
        except RuntimeError as exc:
            printer(f'[fail] {name} 停止失败: {exc}')
            rc |= 1
            continue
        printer(msg)
        rc |= 0 if ok else 1
    return rc


def _resolve_probe(probe, timeout: float):
    return probe or (lambda host, port: tcp_probe(host, port, timeout))


def _run_health(plan: ConnectPlan, probe, control_module, printer) -> int:
    checks = collect_host_checks(control_module, probe)
    checks += collect_data_plane_checks(plan, probe)
    printer(format_health(checks, plan))
    return 0 if all(check.ok for check in checks) else 1


def _execute_plan(plan: ConnectPlan, args, *, probe, tunnel_action,
                  wait_ready, control_module, printer) -> int:
    if plan.mode == 'tunnel':
        profile = plan.tunnel_profile
        rc = tunnel_action(profile, 'start')
        if rc != 0:
            printer(f'[fail] 隧道启动失败 rc={rc}: {profile.script.name}')
            return rc or 1
        result = wait_ready(profile)
        if not result.ready:
            printer(
                f'[fail] 隧道端口未就绪: {result.missing_ports}'
                f'（{profile.script.name}）')
            return 1
        printer(f'[tunnel] {profile.script.name} 已就绪，本机端口 {result.open_ports}')
    else:
        printer('[skip] 直连可用：不启动 SSH 隧道')
    rc = start_host_services(plan, args, control_module, printer)
    if rc != 0:
        return rc
    return _run_health(plan, probe, control_module, printer)


# ---------------------------------------------------------------- 命令实现

def _load_plan(args, *, probe, control_module=None, docker_available=None):
    values = load_values(args.remote_env)
    return resolve_plan(
        values, cli_mode=getattr(args, 'mode', 'auto'), probe=probe,
        scheme_override=getattr(args, 'scheme', None),
        docker_available=docker_available,
        probe_timeout=getattr(args, 'probe_timeout', 1.0))


def cmd_start(args, *, probe=None, tunnel_action=None, wait_ready=None,
              control_module=None, printer=print, docker_available=None) -> int:
    probe = _resolve_probe(probe, args.probe_timeout)
    tunnel_action = tunnel_action or run_tunnel_script
    control_module = control_module or control

    def _wait(profile):
        return wait_tunnel_ready(profile, probe, timeout=args.tunnel_timeout)
    wait_ready = wait_ready or _wait
    try:
        plan = _load_plan(args, probe=probe,
                          control_module=control_module,
                          docker_available=docker_available)
    except OnestartError as exc:
        printer(f'[fail] {exc}')
        return 1
    printer(format_plan(plan))
    return _execute_plan(plan, args, probe=probe, tunnel_action=tunnel_action,
                         wait_ready=wait_ready, control_module=control_module,
                         printer=printer)


def cmd_health(args, *, probe=None, control_module=None, printer=print,
               docker_available=None) -> int:
    probe = _resolve_probe(probe, args.probe_timeout)
    control_module = control_module or control
    try:
        plan = _load_plan(args, probe=probe,
                          control_module=control_module,
                          docker_available=docker_available)
    except OnestartError as exc:
        printer(f'[fail] {exc}')
        return 1
    if getattr(args, 'verbose', False):
        printer(format_plan(plan))
    return _run_health(plan, probe, control_module, printer)


def cmd_plan(args, *, probe=None, printer=print, docker_available=None) -> int:
    probe = _resolve_probe(probe, args.probe_timeout)
    try:
        plan = _load_plan(args, probe=probe, docker_available=docker_available)
    except OnestartError as exc:
        printer(f'[fail] {exc}')
        return 1
    printer(format_plan(plan))
    return 0


def cmd_status(args, *, probe=None, tunnel_action=None, control_module=None,
               printer=print, docker_available=None) -> int:
    probe = _resolve_probe(probe, args.probe_timeout)
    tunnel_action = tunnel_action or run_tunnel_script
    control_module = control_module or control
    try:
        plan = _load_plan(args, probe=probe,
                          control_module=control_module,
                          docker_available=docker_available)
    except OnestartError as exc:
        printer(f'[fail] {exc}')
        return 1
    printer(format_plan(plan))
    printer('\n宿主服务:')
    for name, port, pid in control_module.status():
        state = f'UP pid={pid}' if pid else 'DOWN'
        printer(f'  {name:<16} :{port}  {state}')
    rc = 0
    if plan.mode == 'tunnel' and plan.tunnel_profile is not None:
        rc = tunnel_action(plan.tunnel_profile, 'status')
    data_checks = collect_data_plane_checks(plan, probe)
    if data_checks:
        printer('\n数据面端点:')
        printer(format_health(data_checks, plan))
    return rc


def _selected_profile(args, *, docker_available=None) -> TunnelProfile:
    values = load_values(args.remote_env)
    if getattr(args, 'scheme', None):
        scheme = normalize_scheme(args.scheme)
    else:
        scheme = detect_scheme(values, docker_available=docker_available)
    return load_tunnel_profile(scheme)


def cmd_stop(args, *, probe=None, tunnel_action=None, control_module=None,
             printer=print, docker_available=None) -> int:
    tunnel_action = tunnel_action or run_tunnel_script
    control_module = control_module or control
    rc = stop_host_services(control_module, printer)
    if getattr(args, 'tunnel', False):
        try:
            profile = _selected_profile(args, docker_available=docker_available)
        except OnestartError as exc:
            printer(f'[fail] {exc}')
            return 1
        rc |= tunnel_action(profile, 'stop')
    return rc


def cmd_restart(args, *, probe=None, tunnel_action=None, wait_ready=None,
                control_module=None, printer=print, docker_available=None) -> int:
    probe = _resolve_probe(probe, args.probe_timeout)
    tunnel_action = tunnel_action or run_tunnel_script
    control_module = control_module or control

    def _wait(profile):
        return wait_tunnel_ready(profile, probe, timeout=args.tunnel_timeout)
    wait_ready = wait_ready or _wait
    target = args.target
    if target == 'tunnel':
        try:
            plan = _load_plan(args, probe=probe,
                              control_module=control_module,
                              docker_available=docker_available)
        except OnestartError as exc:
            printer(f'[fail] {exc}')
            return 1
        if plan.mode == 'direct':
            printer('[skip] 直连可用，无需重启 SSH 隧道')
            return 0
        profile = plan.tunnel_profile
        tunnel_action(profile, 'stop')
        rc = tunnel_action(profile, 'start')
        if rc != 0:
            printer(f'[fail] 隧道重启失败 rc={rc}: {profile.script.name}')
            return rc or 1
        result = wait_ready(profile)
        if not result.ready:
            printer(f'[fail] 隧道端口未就绪: {result.missing_ports}'
                    f'（{profile.script.name}）')
            return 1
        printer(f'[tunnel] {profile.script.name} 已重启，本机端口 {result.open_ports}')
        return 0

    rc = stop_host_services(control_module, printer)
    if rc != 0:
        return rc
    try:
        plan = _load_plan(args, probe=probe,
                          control_module=control_module,
                          docker_available=docker_available)
    except OnestartError as exc:
        printer(f'[fail] {exc}')
        return 1
    printer(format_plan(plan))
    if target == 'all' and plan.mode == 'tunnel':
        tunnel_action(plan.tunnel_profile, 'stop')
    return _execute_plan(plan, args, probe=probe, tunnel_action=tunnel_action,
                         wait_ready=wait_ready, control_module=control_module,
                         printer=printer)


# ---------------------------------------------------------------- CLI

def _add_plan_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument('--mode', choices=('auto', 'direct', 'tunnel'),
                        default='auto',
                        help='auto=直连优先失败回退隧道；direct=强制直连；tunnel=强制隧道')
    parser.add_argument('--scheme', default=None,
                        help='部署方案 alpha(甲)|beta(乙)；缺省读 IAT_DEPLOY_SCHEME 或自动推断')
    parser.add_argument('--remote-env', default=str(REMOTE_ENV),
                        help=f'remote.env 路径（默认 {REMOTE_ENV}）')
    parser.add_argument('--probe-timeout', type=float, default=1.0,
                        help='单端点 TCP 探测超时秒数')
    parser.add_argument('--tunnel-timeout', type=float, default=30.0,
                        help='隧道启动后等待探测端口就绪的秒数')


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description='宿主执行器三件套（e2e/audio_agent/device）一键启动：直连优先，不通回退方案专属 SSH 隧道')
    sub = parser.add_subparsers(dest='command')

    p_start = sub.add_parser('start', help='启动三件套（缺省命令）；按需起隧道并做健康检查')
    _add_plan_args(p_start)
    p_start.add_argument('--audio-mode', choices=('real', 'shim'), default='real')
    p_start.add_argument('--check-timeout', type=float, default=60.0)
    p_start.set_defaults(func=cmd_start)

    p_stop = sub.add_parser('stop', help='停止宿主三件套；--tunnel 同时停本方案隧道')
    p_stop.add_argument('--tunnel', action='store_true',
                        help='停完三件套后调用本方案隧道脚本 stop')
    p_stop.add_argument('--scheme', default=None)
    p_stop.add_argument('--remote-env', default=str(REMOTE_ENV))
    p_stop.set_defaults(func=cmd_stop)

    p_restart = sub.add_parser('restart', help='重启宿主三件套/隧道/全部')
    p_restart.add_argument('target', nargs='?', default='host',
                           choices=('host', 'tunnel', 'all'))
    _add_plan_args(p_restart)
    p_restart.add_argument('--audio-mode', choices=('real', 'shim'), default='real')
    p_restart.add_argument('--check-timeout', type=float, default=60.0)
    p_restart.set_defaults(func=cmd_restart)

    p_status = sub.add_parser('status', help='显示方案/宿主服务/隧道/数据面端点状态')
    _add_plan_args(p_status)
    p_status.set_defaults(func=cmd_status)

    p_health = sub.add_parser('health', help='探测宿主三件套 + 数据面端点')
    _add_plan_args(p_health)
    p_health.add_argument('-v', '--verbose', action='store_true',
                          help='先打印解析出的方案')
    p_health.set_defaults(func=cmd_health)

    p_plan = sub.add_parser('plan', help='只解析并打印方案（直连/隧道与端点），不启动')
    _add_plan_args(p_plan)
    p_plan.set_defaults(func=cmd_plan)
    return parser


_COMMANDS = {'start', 'stop', 'restart', 'status', 'health', 'plan'}
_COMMAND_ALIASES = {'up': 'start', 'down': 'stop'}


def main(argv=None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    if args_list and args_list[0] in _COMMAND_ALIASES:
        args_list[0] = _COMMAND_ALIASES[args_list[0]]
    if not args_list:
        args_list = ['start']
    elif args_list[0].startswith('-') and args_list[0] not in ('-h', '--help'):
        # 允许 `python host_onestart.py --mode tunnel` 省略 start
        args_list = ['start', *args_list]
    parser = build_parser()
    args = parser.parse_args(args_list)
    if not hasattr(args, 'func'):
        parser.print_help()
        return 2
    return args.func(args)


if __name__ == '__main__':
    sys.exit(main())
