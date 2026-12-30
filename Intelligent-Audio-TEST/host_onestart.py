#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""宿主执行器三件套（e2e / audio_agent / device）一键启动入口。

部署口径（owner 裁定）：
- 方案甲（全云生产栈）与方案乙（本机 Docker 主栈 + 云端薄壳）都**优先直连**：
  ``logs/host_services/remote.env`` 配 ``IAT_CONNECT_MODE=direct`` + ``IAT_SERVER_HOST=<服务器>``，
  端口写服务器实际发布端口；直连探测通过就不起 SSH 隧道。
- 直连不通才回退隧道：``IAT_CONNECT_MODE=tunnel``，端点 ``127.0.0.1:530xx``，
  由对应方案的隧道分组提供（只启动本方案分组，不混用）。
- 方案甲隧道 ``ssh_tunnels.ps1`` 与方案乙隧道 ``ssh_tunnels_local.ps1`` 严格隔离：
  ``IAT_DEPLOY_SCHEME=alpha|beta``（缺省按 remote.env 自动推断）决定选哪份脚本，
  并校验脚本转发端口不串台（甲：5433/6379/530xx/53000；乙：18888/18889）。
- **隧道分组（owner 口径）**：两套脚本只读解析，其转发在各自方案内拆成独立 ssh 进程，
  各自启停、独立进程标识/日志/就绪判据；脚本本身保持原样（方案甲资产不改）：
    * 方案甲 4 组：infra（5433→PG、6379→Redis，探 5433）、
      grpc（53061/53067/53068/53069/53091，探 53061）、
      media（53000→网关 15000 + 53052→audio_service，探 53000/53052）、
      reverse（-R 10.0.0.9:50051/50052/50053/51071，进程存活判据）；
    * 方案乙 3 组：reverse（-R 172.18.0.1:5700、127.0.0.1:15000、172.18.0.1:6379，
      进程存活判据）、eval（18888→eval_server，探 18888）、
      download（18889→iat-cos-proxy，独占，探 18889）。
- 方案甲资产（``ssh_tunnels.ps1`` / ``ssh_tunnels_watchdog.ps1`` /
  ``scripts/host_services/ssh_tunnel.ps1`` / ``autostart.ps1``）只调用、不修改。
- 宿主三件套启停仍走 ``scripts/host_services/control.py`` 的现成函数；本脚本只负责
  解析连接方案、按需起隧道分组、拉起三件套并做健康检查，不触碰 compose / 线上服务。

用法（仓库根目录，``python host_onestart.py`` 缺省等价 ``start``）：

    python host_onestart.py                    # 一键启动（直连优先，失败回退分组隧道）
    python host_onestart.py start --test-db    # 宿主三件套切隔离测试库（INT-453）
    python host_onestart.py start --allow-shared-db  # 显式放行连共享业务库（默认拒绝）
    python host_onestart.py start --audio-mode shim
    python host_onestart.py plan               # 只打印选择结果与端点，不启动
    python host_onestart.py status             # 宿主服务 + 隧道分组 + 数据面端点状态
    python host_onestart.py health             # 宿主三件套 + 数据面 + 隧道分组探测
    python host_onestart.py restart host
    python host_onestart.py restart tunnel
    python host_onestart.py stop               # 只停宿主三件套
    python host_onestart.py stop --tunnel      # 先停三件套，再停本方案隧道分组
    python host_onestart.py tunnel status --tunnel-role media   # 单独看某分组
    python host_onestart.py tunnel restart --tunnel-role download
    python host_onestart.py tunnel watchdog --tunnel-role download --interval 20
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO))
from shared.utils import db_guard  # noqa: E402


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


@dataclass(frozen=True)
class TunnelGroupSpec:
    """单个隧道分组：独立 ssh 进程的端口集合、探测端口与是否承载反向转发。"""
    role: str
    local_ports: frozenset[int]
    probe_ports: tuple[int, ...] = ()
    include_reverses: bool = False


# 方案甲 4 组（顺序即 owner 口径 ①~④）。
ALPHA_TUNNEL_GROUPS = (
    TunnelGroupSpec('infra', frozenset({5433, 6379}), (5433,)),
    TunnelGroupSpec(
        'grpc', frozenset({53061, 53067, 53068, 53069, 53091}), (53061,)),
    TunnelGroupSpec('media', frozenset({53000, 53052}), (53000, 53052)),
    TunnelGroupSpec('reverse', frozenset(), (), include_reverses=True),
)
# 方案乙 3 组（顺序即 owner 口径 ①~③）。
BETA_TUNNEL_GROUPS = (
    TunnelGroupSpec('reverse', frozenset(), (), include_reverses=True),
    TunnelGroupSpec('eval', frozenset({18888}), (18888,)),
    TunnelGroupSpec('download', frozenset({18889}), (18889,)),
)
TUNNEL_GROUPS = {
    'alpha': ALPHA_TUNNEL_GROUPS,
    'beta': BETA_TUNNEL_GROUPS,
}
TUNNEL_GROUP_ROLES = {
    scheme: tuple(spec.role for spec in groups)
    for scheme, groups in TUNNEL_GROUPS.items()
}
# 宿主三件套启动前必需的分组：甲=数据面三组（反向组失败不阻塞三件套，只报告）；
# 乙=云端评估（下载/反向组独立失败不阻塞本机三件套）。
HOST_REQUIRED_ROLES = {
    'alpha': ('infra', 'grpc', 'media'),
    'beta': ('eval',),
}
# 媒体/大流量分组：健康检查里这些组对应的端点在独立分组报告，不混入数据面判据。
ISOLATED_MEDIA_ROLES = {
    'alpha': frozenset({'media'}),
    'beta': frozenset({'download'}),
}
# 进程命令行标识（-o SendEnv=IAT_TUNNEL_<SCHEME>_<ROLE>），用于独立停止/状态查询。
TUNNEL_MARKER_PREFIX = 'IAT_TUNNEL'
SSH_BASE_OPTIONS = (
    '-N', '-T',
    '-o', 'ServerAliveInterval=30',
    '-o', 'ServerAliveCountMax=3',
    '-o', 'ExitOnForwardFailure=yes',
    '-o', 'ConnectTimeout=15',
)
ROLE_LABELS = {
    ('alpha', 'infra'): '基础设施隧道',
    ('alpha', 'grpc'): '业务gRPC隧道',
    ('alpha', 'media'): '媒体/大流量隧道',
    ('alpha', 'reverse'): '硬件面反向隧道',
    ('beta', 'reverse'): '反向界面/网关/结果通道隧道',
    ('beta', 'eval'): '云端评估隧道',
    ('beta', 'download'): '音频/COS下载隧道',
}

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
_REVERSE_RE = re.compile(r"['\"]-R['\"]\s*,\s*['\"]([^'\"]+)['\"]")
_PROBE_PORTS_RE = re.compile(r'\$ProbePorts\s*=\s*@\(([^)]*)\)')
_VAR_ASSIGN_RE = re.compile(
    r"^\s*\$(?P<name>[A-Za-z_]\w*)\s*=\s*['\"](?P<value>[^'\"]*)['\"]",
    re.MULTILINE)
_VAR_REF_RE = re.compile(r'\$\{(?P<braced>\w+)\}|\$(?P<plain>\w+)')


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
class ReverseForward:
    bind_host: str
    bind_port: int
    target_host: str
    target_port: int


@dataclass(frozen=True)
class TunnelProfile:
    scheme: str
    script: Path
    forwards: tuple[Forward, ...]
    probe_ports: tuple[int, ...]
    reverses: tuple[ReverseForward, ...] = ()
    ssh_host: str = ''
    ssh_user: str = ''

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

    def role_names(self) -> tuple[str, ...]:
        return TUNNEL_GROUP_ROLES.get(self.scheme, ())

    def group_spec(self, role: str) -> TunnelGroupSpec:
        for spec in TUNNEL_GROUPS.get(self.scheme, ()):
            if spec.role == role:
                return spec
        raise OnestartError(
            f'方案 {self.scheme} 无隧道分组 {role!r}'
            f'（可选: {", ".join(self.role_names())}）')

    def forwards_for_role(self, role: str) -> tuple[Forward, ...]:
        spec = self.group_spec(role)
        return tuple(item for item in self.forwards
                     if item.local_port in spec.local_ports)

    def reverses_for_role(self, role: str) -> tuple[ReverseForward, ...]:
        spec = self.group_spec(role)
        return tuple(self.reverses) if spec.include_reverses else ()

    def probe_ports_for_role(self, role: str) -> tuple[int, ...]:
        return self.group_spec(role).probe_ports

    def local_ports_for_role(self, role: str) -> frozenset[int]:
        return frozenset(item.local_port for item in self.forwards_for_role(role))

    @property
    def isolated_ports(self) -> frozenset[int]:
        """媒体/大流量分组端口：独立失败判据，不混入数据面健康分组。"""
        ports: set[int] = set()
        for spec in TUNNEL_GROUPS.get(self.scheme, ()):
            if spec.role in ISOLATED_MEDIA_ROLES.get(self.scheme, frozenset()):
                ports |= set(spec.local_ports)
        return frozenset(ports)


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


def parse_script_variables(text: str) -> dict[str, str]:
    """解析脚本里的 ``$Name = 'value'`` 简单赋值（如 SshHost/SshUser/ReverseBind）。"""
    return {match.group('name'): match.group('value')
            for match in _VAR_ASSIGN_RE.finditer(text)}


def _expand_script_vars(spec: str, variables: dict[str, str]) -> str:
    def replace(match):
        name = match.group('braced') or match.group('plain')
        if name not in variables:
            raise OnestartError(f'隧道脚本转发引用了未定义变量 ${name}: {spec!r}')
        return variables[name]
    return _VAR_REF_RE.sub(replace, spec)


def parse_tunnel_reverses(text: str, variables=None) -> list[ReverseForward]:
    """从隧道脚本解析 ``-R`` 反向转发（支持 ``${ReverseBind}:...`` 变量展开）。"""
    if variables is None:
        variables = parse_script_variables(text)
    reverses: list[ReverseForward] = []
    cleaned = '\n'.join(
        line for line in text.splitlines() if not line.lstrip().startswith('#'))
    for raw_spec in _REVERSE_RE.findall(cleaned):
        spec = _expand_script_vars(raw_spec, variables)
        parts = spec.split(':')
        if len(parts) != 4:
            raise OnestartError(f'隧道脚本反向转发规格非法: {raw_spec!r}')
        try:
            bind_host, bind_port, target_host, target_port = (
                parts[0], int(parts[1]), parts[2], int(parts[3]))
        except ValueError as exc:
            raise OnestartError(
                f'隧道脚本反向转发规格非法: {raw_spec!r}: {exc}') from exc
        reverses.append(ReverseForward(
            bind_host, bind_port, target_host, target_port))
    return reverses


def parse_tunnel_connection(text: str, variables=None) -> tuple[str, str]:
    """解析脚本中的 ssh 目标，返回 (user, host)。"""
    if variables is None:
        variables = parse_script_variables(text)
    host = (variables.get('SshHost') or '').strip()
    user = (variables.get('SshUser') or '').strip()
    if not host or not user:
        raise OnestartError('隧道脚本缺少 $SshHost/$SshUser 配置')
    return user, host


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
                            probe_ports=(), reverses=()) -> None:
    """校验隧道脚本与本方案匹配：必需端口齐全、不含另一方案端口、本地口不重映射、
    每个转发端口落在本方案唯一分组内（分组端口不得交叉/遗漏）。"""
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
    # 分组划分校验：每个脚本端口必须恰好属于本方案某个分组，且分组声明的端口全部存在。
    groups = TUNNEL_GROUPS[scheme]
    grouped_ports: set[int] = set()
    for spec in groups:
        overlap = grouped_ports & set(spec.local_ports)
        if overlap:
            raise OnestartError(
                f'方案 {scheme} 分组端口定义重复: {sorted(overlap)}')
        missing_group = sorted(set(spec.local_ports) - local_ports)
        if missing_group:
            raise OnestartError(
                f'方案 {scheme} 分组 {spec.role} 缺少本组转发端口 {missing_group}')
        stray_probe = sorted(
            port for port in spec.probe_ports
            if port not in spec.local_ports)
        if stray_probe:
            raise OnestartError(
                f'方案 {scheme} 分组 {spec.role} 探测端口不属于本组: {stray_probe}')
        grouped_ports |= set(spec.local_ports)
    ungrouped = sorted(local_ports - grouped_ports)
    if ungrouped:
        raise OnestartError(
            f'方案 {scheme} 隧道脚本存在未分组转发端口 {ungrouped}')
    reverse_roles = [spec.role for spec in groups if spec.include_reverses]
    if reverses and len(reverse_roles) != 1:
        raise OnestartError(
            f'方案 {scheme} 反向转发缺少唯一独立分组')


def load_tunnel_profile(scheme: str, repo=REPO) -> TunnelProfile:
    """按方案加载并校验隧道脚本（只读脚本内容，不执行、不修改）。"""
    scheme = normalize_scheme(scheme)
    script = Path(repo) / TUNNEL_SCRIPTS[scheme]
    if not script.is_file():
        raise OnestartError(f'未找到方案 {scheme} 隧道脚本: {script}')
    text = script.read_text(encoding='utf-8', errors='replace')
    forwards = parse_tunnel_forwards(text)
    probe_ports = parse_probe_ports(text)
    variables = parse_script_variables(text)
    reverses = parse_tunnel_reverses(text, variables)
    ssh_user, ssh_host = parse_tunnel_connection(text, variables)
    validate_tunnel_profile(scheme, forwards, probe_ports, reverses)
    return TunnelProfile(
        scheme, script, tuple(forwards), tuple(probe_ports),
        tuple(reverses), ssh_host, ssh_user)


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
    """解析连接方案：直连优先、直连不通才回退对应方案隧道分组。

    ``cli_mode``：auto（按配置自动选择）| direct（强制直连，失败报错）|
    tunnel（强制隧道）。auto 下显式 ``IAT_CONNECT_MODE=direct`` 视为用户指定直连；
    显式 ``IAT_CONNECT_MODE=tunnel`` 视为用户指定隧道；未写模式但给了
    ``IAT_SERVER_HOST`` 也先尝试直连；直连不可用才回退隧道。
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


# ---------------------------------------------------------------- 隧道进程管理

def tunnel_marker(scheme: str, role: str) -> str:
    return f'{TUNNEL_MARKER_PREFIX}_{scheme.upper()}_{role.upper()}'


def role_label(profile: TunnelProfile, role: str) -> str:
    return ROLE_LABELS.get((profile.scheme, role), f'{profile.scheme}/{role} 隧道')


def _powershell() -> str:
    """优先 pwsh 7，回退 Windows PowerShell 5.1（与 stack.py 同口径）。"""
    return shutil.which('pwsh') or shutil.which('powershell') or 'powershell'


def format_forward_spec(forward: Forward) -> str:
    if forward.local_host == '127.0.0.1':
        return f'{forward.local_port}:{forward.target_host}:{forward.target_port}'
    return (f'{forward.local_host}:{forward.local_port}:'
            f'{forward.target_host}:{forward.target_port}')


def format_reverse_spec(reverse: ReverseForward) -> str:
    return (f'{reverse.bind_host}:{reverse.bind_port}:'
            f'{reverse.target_host}:{reverse.target_port}')


def tunnel_log_paths(scheme: str, role: str, repo=REPO) -> tuple[Path, Path]:
    prefix = 'ssh_tunnels' if scheme == 'alpha' else 'ssh_tunnels_local'
    base = f'{prefix}_{role}'
    logs = Path(repo) / 'logs'
    return logs / f'{base}.log', logs / f'{base}.err.log'


@dataclass(frozen=True)
class TunnelLaunchSpec:
    scheme: str
    role: str
    marker: str
    command: tuple[str, ...]
    log_path: Path
    err_log_path: Path
    probe_ports: tuple[int, ...]


def build_ssh_command(profile: TunnelProfile, role: str) -> tuple[str, ...]:
    """为本方案某个分组构造独立 ssh 命令行（数据/反向合一，其余分组互不携带）。"""
    spec = profile.group_spec(role)
    forwards = profile.forwards_for_role(role)
    reverses = profile.reverses_for_role(role)
    if not forwards and not reverses:
        raise OnestartError(
            f'方案 {profile.scheme} 分组 {role} 既无正向也无反向转发')
    if not profile.ssh_host or not profile.ssh_user:
        raise OnestartError(
            f'隧道脚本 {profile.script.name} 缺少 $SshHost/$SshUser')
    marker = tunnel_marker(profile.scheme, role)
    args = ['ssh', *SSH_BASE_OPTIONS, '-o', f'SendEnv={marker}']
    for item in forwards:
        args.extend(['-L', format_forward_spec(item)])
    for item in reverses:
        args.extend(['-R', format_reverse_spec(item)])
    args.append(f'{profile.ssh_user}@{profile.ssh_host}')
    return tuple(args)


def build_tunnel_launch_spec(profile: TunnelProfile, role: str,
                             repo=REPO) -> TunnelLaunchSpec:
    spec = profile.group_spec(role)
    log_path, err_log_path = tunnel_log_paths(profile.scheme, role, repo=repo)
    return TunnelLaunchSpec(
        scheme=profile.scheme,
        role=role,
        marker=tunnel_marker(profile.scheme, role),
        command=build_ssh_command(profile, role),
        log_path=log_path,
        err_log_path=err_log_path,
        probe_ports=spec.probe_ports,
    )


def build_remote_cleanup_script(reverses) -> str:
    """生成服务器端残留反向绑定清理脚本（只在独立反向分组启动前执行）。"""
    binds: list[str] = []
    for item in reverses:
        bind = f'{item.bind_host}:{item.bind_port}'
        if bind not in binds:
            binds.append(bind)
    if not binds:
        return ''
    joined = ' '.join(binds)
    return (
        f'for bind in {joined}; do\n'
        '  for pid in $( { sudo -n ss -ltnp 2>/dev/null || ss -ltnp 2>/dev/null; } '
        '| grep -F "$bind" | grep -o "pid=[0-9]*" | cut -d= -f2 | sort -u ); do\n'
        '    if [ -n "$(pgrep -P "$pid" 2>/dev/null)" ]; then\n'
        '      echo "skip pid=$pid ($bind, has child)"\n'
        '      continue\n'
        '    fi\n'
        '    sudo -n kill "$pid" 2>/dev/null && echo "killed stale pid=$pid ($bind)"\n'
        '  done\n'
        'done\n'
    )


def build_remote_cleanup_command(profile: TunnelProfile, script: str) -> list[str]:
    encoded = base64.b64encode(script.encode('utf-8')).decode('ascii')
    return [
        'ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
        f'{profile.ssh_user}@{profile.ssh_host}',
        f'echo {encoded} | base64 -d | bash',
    ]


def default_remote_cleanup_runner(profile: TunnelProfile, script: str) -> str:
    try:
        proc = subprocess.run(
            build_remote_cleanup_command(profile, script),
            capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return ''
    return proc.stdout or ''


def run_remote_cleanup(profile: TunnelProfile, *, reverses=None, runner=None,
                       printer=print) -> None:
    if reverses is None:
        reverses = profile.reverses
    script = build_remote_cleanup_script(reverses)
    if not script:
        return
    runner = runner or default_remote_cleanup_runner
    output = runner(profile, script) or ''
    for line in output.splitlines():
        printer(f'  [clean] {line}')


@dataclass(frozen=True)
class TunnelProcess:
    pid: int
    command_line: str


def list_ssh_processes() -> list[TunnelProcess]:
    """列出本机 ssh 进程（含命令行）；用于按分组标识做独立状态/停止。"""
    if os.name == 'nt':
        script = (
            "Get-CimInstance Win32_Process -Filter \"Name='ssh.exe'\" | "
            'Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress')
        try:
            proc = subprocess.run(
                [_powershell(), '-NoProfile', '-Command', script],
                capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.SubprocessError):
            return []
        text = (proc.stdout or '').strip()
        if not text:
            return []
        try:
            data = json.loads(text)
        except ValueError:
            return []
        if isinstance(data, dict):
            data = [data]
        processes: list[TunnelProcess] = []
        for item in data:
            command_line = str(item.get('CommandLine') or '')
            if 'ssh' not in command_line.lower():
                continue
            try:
                pid = int(item.get('ProcessId') or 0)
            except (TypeError, ValueError):
                continue
            processes.append(TunnelProcess(pid, command_line))
        return processes
    try:
        proc = subprocess.run(
            ['ps', '-eo', 'pid=,args='], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return []
    processes = []
    for line in (proc.stdout or '').splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) != 2 or 'ssh' not in parts[1].lower():
            continue
        try:
            processes.append(TunnelProcess(int(parts[0]), parts[1]))
        except ValueError:
            continue
    return processes


def find_role_processes(profile: TunnelProfile, role: str,
                        process_lister=None) -> list[TunnelProcess]:
    """按 ``IAT_TUNNEL_<SCHEME>_<ROLE>`` 标识精确查找本分组独立 ssh 进程。"""
    lister = process_lister or list_ssh_processes
    marker = tunnel_marker(profile.scheme, role)
    try:
        processes = lister()
    except Exception:
        return []
    matched: list[TunnelProcess] = []
    for item in processes or []:
        command_line = str(getattr(item, 'command_line', '') or '')
        if marker not in command_line:
            continue
        try:
            pid = int(getattr(item, 'pid', 0) or 0)
        except (TypeError, ValueError):
            pid = 0
        matched.append(TunnelProcess(pid, command_line))
    return matched


def launch_ssh_process(command, log_path, err_log_path) -> int:
    log_path = Path(log_path)
    err_log_path = Path(err_log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    out = open(log_path, 'ab')
    err = open(err_log_path, 'ab')
    try:
        kwargs = {}
        if os.name == 'nt':
            kwargs['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        proc = subprocess.Popen(
            list(command), cwd=str(REPO), stdin=subprocess.DEVNULL,
            stdout=out, stderr=err, **kwargs)
    finally:
        out.close()
        err.close()
    return int(proc.pid)


def kill_process_tree(pid: int) -> None:
    if os.name == 'nt':
        subprocess.run(
            ['taskkill', '/PID', str(pid), '/T', '/F'],
            capture_output=True, timeout=15)
        return
    os.kill(int(pid), signal.SIGTERM)


def role_is_ready(profile: TunnelProfile, role: str, *, probe=None,
                  process_lister=None) -> bool:
    """分组独立就绪判据：有探测端口看本组端口，仅反向分组看独立进程存活。"""
    spec = profile.group_spec(role)
    if spec.probe_ports:
        probe_fn = probe or (lambda h, p: tcp_probe(h, p))
        return all(bool(probe_fn('127.0.0.1', port))
                   for port in spec.probe_ports)
    return bool(find_role_processes(profile, role, process_lister))


def start_tunnel_role(profile: TunnelProfile, role: str, *, probe=None,
                      launcher=None, process_lister=None, cleanup_runner=None,
                      printer=print, repo=REPO) -> int:
    """启动单个隧道分组（幂等）：只操作本分组独立 ssh 进程。"""
    launch = build_tunnel_launch_spec(profile, role, repo=repo)
    spec = profile.group_spec(role)
    label = role_label(profile, role)
    probe_fn = probe or (lambda h, p: tcp_probe(h, p))
    if spec.probe_ports and all(
            probe_fn('127.0.0.1', port) for port in spec.probe_ports):
        printer(f'[tunnel] {label} 已运行（本组端口 {list(spec.probe_ports)} 均就绪）')
        return 0
    existing = find_role_processes(profile, role, process_lister)
    if existing:
        pids = ','.join(str(item.pid) for item in existing)
        printer(f'[tunnel] {label} 独立进程已存在 pid={pids}，等待本组就绪')
        return 0
    if spec.include_reverses and profile.reverses:
        printer(f'[tunnel] {label} 清理服务器端残留反向绑定')
        run_remote_cleanup(
            profile, reverses=profile.reverses_for_role(role),
            runner=cleanup_runner, printer=printer)
    try:
        pid = (launcher or launch_ssh_process)(
            launch.command, launch.log_path, launch.err_log_path)
    except OSError as exc:
        printer(f'[fail] {label} 启动失败: {exc}')
        return 1
    criterion = (f'本组端口 {list(spec.probe_ports)}'
                 if spec.probe_ports else '独立进程存活')
    printer(
        f'[tunnel] {label} started pid={pid} '
        f'log={launch.err_log_path.name} 就绪判据={criterion}')
    return 0


def stop_tunnel_role(profile: TunnelProfile, role: str, *, process_lister=None,
                     killer=None, printer=print) -> int:
    """停止单个隧道分组：只按本分组进程标识杀，不波及其他分组/方案。"""
    label = role_label(profile, role)
    processes = find_role_processes(profile, role, process_lister)
    if not processes:
        printer(f'[tunnel] {label} 未运行')
        return 0
    kill_fn = killer or kill_process_tree
    killed: list[int] = []
    failures: list[str] = []
    for item in processes:
        try:
            kill_fn(item.pid)
        except Exception as exc:  # noqa: BLE001 - 单个 pid 失败不拖累其余
            failures.append(f'pid={item.pid}: {exc}')
        else:
            killed.append(item.pid)
    if failures:
        printer(f'[fail] {label} 停止失败: ' + '; '.join(failures))
        return 1
    printer(f'[tunnel] {label} stopped pid={",".join(str(p) for p in killed)}')
    return 0


@dataclass(frozen=True)
class TunnelStatus:
    scheme: str
    role: str
    running: bool
    pids: tuple[int, ...]
    open_ports: tuple[int, ...]
    closed_ports: tuple[int, ...]

    @property
    def ready(self) -> bool:
        return self.running and not self.closed_ports


def inspect_tunnel_role(profile: TunnelProfile, role: str, *, probe=None,
                        process_lister=None) -> TunnelStatus:
    spec = profile.group_spec(role)
    processes = find_role_processes(profile, role, process_lister)
    probe_fn = probe or (lambda h, p: tcp_probe(h, p))
    open_ports: list[int] = []
    closed_ports: list[int] = []
    for port in spec.probe_ports:
        if probe_fn('127.0.0.1', port):
            open_ports.append(port)
        else:
            closed_ports.append(port)
    return TunnelStatus(
        scheme=profile.scheme,
        role=role,
        running=bool(processes),
        pids=tuple(item.pid for item in processes),
        open_ports=tuple(open_ports),
        closed_ports=tuple(closed_ports),
    )


def format_tunnel_status(profile: TunnelProfile, status: TunnelStatus) -> str:
    label = role_label(profile, status.role)
    pid_text = ','.join(str(pid) for pid in status.pids) or '-'
    state = 'UP' if status.running else 'DOWN'
    spec = profile.group_spec(status.role)
    if spec.probe_ports:
        port_parts = []
        for port in spec.probe_ports:
            mark = 'OPEN' if port in status.open_ports else 'closed'
            port_parts.append(f'127.0.0.1:{port} {mark}')
        port_text = '  '.join(port_parts)
    else:
        port_text = '进程存活判据（无本机探测端口）'
    return f'  {label:<22} {state} pid={pid_text}  {port_text}'


def status_tunnel_role(profile: TunnelProfile, role: str, *, probe=None,
                       process_lister=None, printer=print) -> int:
    status = inspect_tunnel_role(
        profile, role, probe=probe, process_lister=process_lister)
    printer(format_tunnel_status(profile, status))
    return 0 if status.ready else 1


def run_tunnel_action(profile: TunnelProfile, action: str, role: str = 'all',
                      *, probe=None, process_lister=None, launcher=None,
                      killer=None, cleanup_runner=None, printer=print,
                      repo=REPO) -> int:
    """按分组派发 start/stop/status；每组独立执行，互不短路。"""
    if action not in ('start', 'stop', 'status'):
        raise OnestartError(f'未知隧道动作: {action!r}')
    if role == 'all':
        roles = profile.role_names()
    else:
        profile.group_spec(role)
        roles = (role,)
    rc = 0
    for item in roles:
        if action == 'start':
            rc |= start_tunnel_role(
                profile, item, probe=probe, launcher=launcher,
                process_lister=process_lister, cleanup_runner=cleanup_runner,
                printer=printer, repo=repo)
        elif action == 'stop':
            rc |= stop_tunnel_role(
                profile, item, process_lister=process_lister,
                killer=killer, printer=printer)
        else:
            rc |= status_tunnel_role(
                profile, item, probe=probe,
                process_lister=process_lister, printer=printer)
    return rc


def run_tunnel_script(profile: TunnelProfile, action: str) -> int:
    """保留旧接口：委托方案对应隧道脚本（host_onestart 分组路径不再使用）。"""
    if not profile.script.is_file():
        print(f'[fail] 未找到隧道脚本 {profile.script}', flush=True)
        return 1
    cmd = [_powershell(), '-NoProfile', '-ExecutionPolicy', 'Bypass',
           '-File', str(profile.script), action]
    return subprocess.run(cmd, cwd=str(REPO)).returncode


def _default_tunnel_action(probe, printer, process_lister=None):
    def action(profile, action_name, role='all'):
        return run_tunnel_action(
            profile, action_name, role=role, probe=probe,
            process_lister=process_lister, printer=printer)
    return action


@dataclass
class TunnelWaitResult:
    ready: bool
    open_ports: list[int]
    missing_ports: list[int]
    missing_process: bool = False


def wait_tunnel_ready(profile: TunnelProfile, probe=None, timeout: float = 30.0,
                      interval: float = 0.5, *, clock=None, sleep=None,
                      role=None, process_lister=None) -> TunnelWaitResult:
    """等待本方案隧道就绪；指定 role 时只探本组端口（反向组看进程存活）。

    未指定 role 时沿用脚本 ``$ProbePorts`` 全量探测（兼容旧调用）。
    """
    process_criterion = False
    if role is None:
        ports = list(profile.probe_ports) or sorted(profile.local_ports)
    else:
        spec = profile.group_spec(role)
        ports = list(spec.probe_ports)
        process_criterion = not ports
    probe_fn = probe or (lambda h, p: tcp_probe(h, p))
    clock = clock or time.monotonic
    sleep = sleep or time.sleep
    deadline = clock() + timeout
    if process_criterion:
        while True:
            if find_role_processes(profile, role, process_lister):
                return TunnelWaitResult(True, [], [])
            if clock() >= deadline:
                return TunnelWaitResult(
                    False, [], [], missing_process=True)
            sleep(interval)
    if not ports:
        return TunnelWaitResult(True, [], [])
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


def _repo_dotenv() -> dict[str, str]:
    """仓库根 .env（与 control.host_env 同源；缺失/不可读返回空）。"""
    try:
        return dict(control._dotenv() or {})
    except Exception:
        return {}


def _isolated_base_url(plan: ConnectPlan, control_module=None) -> str:
    """为 --test-db 推导隔离库连接串的 Postgres 基准 URL（只换库名，不换主机/端口/凭据）。

    remote.env 显式给了 DATABASE_URL 时以它为准；未给时先把 plan 应用到 control
    再取 control.host_env() 生成的 DATABASE_URL（与宿主三件套实际连库同源：含
    compose 发布口、remote.env 端点覆盖与直连地址改写），避免直接拿仓库根 .env
    的整串 host/port 造成与实际数据面不一致。
    """
    runtime_url = str((plan.runtime_values or {}).get('DATABASE_URL') or '').strip()
    if runtime_url:
        if db_guard.database_name_of(runtime_url):
            return runtime_url
        raise OnestartError(
            f'--test-db 无法切换隔离测试库：remote.env DATABASE_URL 非 Postgres'
            f'（{runtime_url!r}）')

    host_env_fn = getattr(control_module, 'host_env', None) if control_module is not None else None
    if callable(host_env_fn):
        try:
            apply_plan_to_control(control_module, plan)
            host_url = str((host_env_fn() or {}).get('DATABASE_URL') or '').strip()
        except OnestartError:
            raise
        except Exception as exc:
            raise OnestartError(
                f'--test-db 无法推导隔离测试库连接串：control.host_env() 失败: {exc}'
            ) from exc
        if host_url:
            if db_guard.database_name_of(host_url):
                return host_url
            raise OnestartError(
                '--test-db 无法切换隔离测试库：control.host_env() 生成的 DATABASE_URL '
                f'非 Postgres（{host_url!r}）')

    # 兼容无 host_env 的测试桩/极端场景：仅取 Postgres URL；有真实 control 时不会走到这里
    for raw in (_repo_dotenv().get('DATABASE_URL'), os.environ.get('DATABASE_URL')):
        url = str(raw or '').strip()
        if url and db_guard.database_name_of(url):
            return url
    raise OnestartError(
        '--test-db 无法推导隔离测试库连接串：remote.env / control.host_env() 缺少 '
        'Postgres DATABASE_URL')


def guard_host_db(plan: ConnectPlan, args, printer=print,
                  control_module=None) -> int | None:
    """INT-453：启动三件套前校验 plan 目标库；--test-db 切隔离库，共享库默认拒绝。

    校验口径：宿主服务的实际 DATABASE_URL 取 plan.runtime_values（remote.env）
    覆盖值；未提供时与 control.host_env 一致，取进程环境/仓库根 .env 的 POSTGRES_DB
    或默认共享库。放行优先级：--allow-shared-db > 进程环境 IAT_ALLOW_SHARED_DB >
    plan.runtime_values（remote.env）IAT_ALLOW_SHARED_DB（INT-1190 显式例外）。
    """
    test_db = db_guard.test_db_requested(getattr(args, 'test_db', False))
    remote_values = plan.runtime_values or {}
    allow_shared = db_guard.allow_shared_requested(
        getattr(args, 'allow_shared_db', False), remote_values=remote_values)
    if test_db:
        base_url = _isolated_base_url(plan, control_module)
        if db_guard.database_name_of(base_url) != db_guard.ISOLATED_TEST_DB_NAME:
            plan.runtime_values['DATABASE_URL'] = db_guard.with_database_name(
                base_url, db_guard.ISOLATED_TEST_DB_NAME)
            printer(f'[TEST-DB] 宿主三件套已切隔离测试库：'
                    f'{db_guard.ISOLATED_TEST_DB_NAME}（共享业务库本栈不可见）')
    names = db_guard.resolve_startup_db_names(
        test_db=test_db, compose=False, host=True, environ=os.environ,
        root_env=_repo_dotenv(), remote_values=plan.runtime_values,
        default_db=db_guard.SHARED_BUSINESS_DB_NAME,
        env_database_url=False)
    try:
        db_guard.assert_not_shared_db(
            names, allow_shared_db=allow_shared, printer=printer,
            remote_values=remote_values)
    except RuntimeError as exc:
        printer(f'[abort] {exc}')
        return 1
    return None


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
    isolated_ports = frozenset()
    if plan.mode == 'tunnel' and plan.tunnel_profile is not None:
        isolated_ports = plan.tunnel_profile.isolated_ports
    checks: list[HealthCheck] = []
    for endpoint in plan.endpoints:
        # 媒体/大流量分组（甲 media / 乙 download）端点归独立分组判据，
        # 避免这些隧道失败拖累数据面/其他分组判定。
        if (isolated_ports and endpoint.host == '127.0.0.1'
                and endpoint.port in isolated_ports):
            continue
        ok = bool(probe(endpoint.host, endpoint.port))
        checks.append(HealthCheck(group, endpoint.label, endpoint.address, ok))
    return checks


def _collect_group_checks(plan: ConnectPlan, probe, role: str,
                          process_lister=None) -> list[HealthCheck]:
    profile = plan.tunnel_profile
    if profile is None:
        return []
    spec = profile.group_spec(role)
    label = role_label(profile, role)
    group_name = f'{label}（独立进程）'
    checks: list[HealthCheck] = []
    if spec.probe_ports:
        for port in spec.probe_ports:
            ok = bool(probe('127.0.0.1', port))
            checks.append(HealthCheck(
                group_name, f'本组端口 {port}', f'127.0.0.1:{port}', ok))
    else:
        processes = find_role_processes(profile, role, process_lister)
        detail = ('pid=' + ','.join(str(item.pid) for item in processes)
                  if processes else '未发现独立 ssh 进程')
        checks.append(HealthCheck(
            group_name, '独立 ssh 进程',
            tunnel_marker(profile.scheme, role), bool(processes), detail))
    return checks


def collect_tunnel_checks(plan: ConnectPlan, probe, role: str = 'all',
                          *, process_lister=None) -> list[HealthCheck]:
    """按隧道分组输出独立健康判据（每组单独 group，互不混判）。"""
    if plan.mode != 'tunnel' or plan.tunnel_profile is None:
        return []
    profile = plan.tunnel_profile
    roles = profile.role_names() if role == 'all' else (role,)
    checks: list[HealthCheck] = []
    for item in roles:
        checks.extend(_collect_group_checks(
            plan, probe, item, process_lister=process_lister))
    return checks


def collect_download_tunnel_checks(plan: ConnectPlan, probe,
                                   process_lister=None) -> list[HealthCheck]:
    """下载/媒体分组的独立判据（甲 media，乙 download）。"""
    if plan.mode != 'tunnel' or plan.tunnel_profile is None:
        return []
    profile = plan.tunnel_profile
    role = None
    for candidate in ('download', 'media'):
        if candidate in profile.role_names():
            role = candidate
            break
    if role is None:
        return []
    return _collect_group_checks(plan, probe, role,
                                 process_lister=process_lister)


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
        profile = plan.tunnel_profile
        ports = sorted(profile.local_ports)
        lines.append(
            f'  隧道: {profile.script.name}（本机端口 {ports}，按分组独立 ssh 进程）')
        for spec in TUNNEL_GROUPS[profile.scheme]:
            role_ports = sorted(profile.local_ports_for_role(spec.role))
            if spec.include_reverses:
                bind_text = ', '.join(
                    f'{item.bind_host}:{item.bind_port}'
                    for item in profile.reverses_for_role(spec.role))
                detail = f'反向 {bind_text or "无"}（进程存活判据）'
            else:
                detail = (f'本机端口 {role_ports}，探 '
                          f'{list(spec.probe_ports)}')
            lines.append(f'    分组 {spec.role}（{role_label(profile, spec.role)}）: {detail}')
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


def selected_tunnel_roles(args, profile: TunnelProfile) -> tuple[str, ...]:
    raw = (getattr(args, 'tunnel_role', 'all') or 'all').strip()
    if raw == 'all':
        return profile.role_names()
    if raw not in profile.role_names():
        raise OnestartError(
            f'方案 {profile.scheme} 无隧道分组 {raw!r}'
            f'（可选: all, {", ".join(profile.role_names())}）')
    return (raw,)


def _report_unready(profile: TunnelProfile, role: str, result, printer) -> None:
    label = role_label(profile, role)
    if getattr(result, 'missing_process', False):
        printer(
            f'[fail] {label}独立进程未就绪（{profile.script.name}）')
    else:
        printer(
            f'[fail] {label}端口未就绪: {result.missing_ports}'
            f'（{profile.script.name}）')


def _report_ready(profile: TunnelProfile, role: str, result, printer,
                  verb: str = '已就绪') -> None:
    label = role_label(profile, role)
    spec = profile.group_spec(role)
    if spec.probe_ports:
        printer(f'[tunnel] {label} {verb}，本机端口 {result.open_ports}')
    else:
        printer(f'[tunnel] {label} {verb}（独立进程存活判据）')


def _run_health(plan: ConnectPlan, probe, control_module, printer, *,
                tunnel_role: str = 'all', include_host: bool = True,
                include_data_plane: bool | None = None,
                process_lister=None) -> int:
    checks: list[HealthCheck] = []
    if include_host:
        checks += collect_host_checks(control_module, probe)
    if include_data_plane is None:
        if plan.mode == 'tunnel':
            include_data_plane = tunnel_role not in ('reverse', 'download')
        else:
            include_data_plane = True
    if include_data_plane:
        checks += collect_data_plane_checks(plan, probe)
    if plan.mode == 'tunnel' and plan.tunnel_profile is not None:
        checks += collect_tunnel_checks(
            plan, probe, tunnel_role, process_lister=process_lister)
    printer(format_health(checks, plan))
    return 0 if all(check.ok for check in checks) else 1


def _required_roles(profile: TunnelProfile) -> tuple[str, ...]:
    return HOST_REQUIRED_ROLES.get(profile.scheme, ())


def _print_direct_role_hint(plan: ConnectPlan, args, printer) -> None:
    """direct 模式下 --tunnel-role 仅给提示（不报错）：不适用方案或本次无需操作分组。"""
    raw = (getattr(args, 'tunnel_role', 'all') or 'all').strip()
    if raw == 'all':
        return
    roles = TUNNEL_GROUP_ROLES.get(plan.scheme, ())
    if raw not in roles:
        printer(
            f'[warn] --tunnel-role {raw} 不适用于方案 {plan.scheme}'
            f'（该方案分组: all, {", ".join(roles)}）；'
            '直连模式无需操作隧道，已忽略')
        return
    printer(f'[skip] 直连可用：无需操作隧道分组 {raw}')


def _execute_plan(plan: ConnectPlan, args, *, probe, tunnel_action,
                  wait_ready, control_module, printer,
                  process_lister=None) -> int:
    tunnel_rc = 0
    if plan.mode == 'tunnel':
        profile = plan.tunnel_profile
        try:
            roles = selected_tunnel_roles(args, profile)
        except OnestartError as exc:
            printer(f'[fail] {exc}')
            return 1
        results: dict[str, bool] = {}
        for role in roles:
            rc = tunnel_action(profile, 'start', role)
            if rc != 0:
                printer(
                    f'[fail] {role_label(profile, role)}启动失败 rc={rc}: '
                    f'{profile.script.name}')
                results[role] = False
                continue
            result = wait_ready(profile, role)
            if not result.ready:
                _report_unready(profile, role, result, printer)
                results[role] = False
                continue
            results[role] = True
            _report_ready(profile, role, result, printer)
        # 无论 --tunnel-role 选了哪个子集，启动三件套前都要校验本方案全部必需组就绪；
        # 未选中的必需组按本组就绪判据（端口/进程）复核，避免只起非必需组就拉起三件套。
        failed_required: list[str] = []
        for item in _required_roles(profile):
            if item in results:
                ready = results[item]
            else:
                ready = role_is_ready(
                    profile, item, probe=probe,
                    process_lister=process_lister)
                if not ready:
                    printer(
                        f'[warn] 必需隧道分组 {role_label(profile, item)}'
                        f'（{item}）不在 --tunnel-role 选中集合且本组判据未就绪')
            if not ready:
                failed_required.append(item)
        if failed_required:
            printer(
                '[fail] 必需隧道分组未就绪: '
                f'{", ".join(failed_required)}，跳过宿主三件套')
            return 1
        tunnel_rc = 0 if all(results.get(item) for item in roles) else 1
    else:
        _print_direct_role_hint(plan, args, printer)
        printer('[skip] 直连可用：不启动 SSH 隧道')
    rc = start_host_services(plan, args, control_module, printer)
    if rc != 0:
        return rc
    health_role = getattr(args, 'tunnel_role', 'all') or 'all'
    health_rc = _run_health(
        plan, probe, control_module, printer, tunnel_role=health_role,
        process_lister=process_lister)
    return tunnel_rc or health_rc


# ---------------------------------------------------------------- 命令实现

def _load_plan(args, *, probe, control_module=None, docker_available=None):
    values = load_values(args.remote_env)
    return resolve_plan(
        values, cli_mode=getattr(args, 'mode', 'auto'), probe=probe,
        scheme_override=getattr(args, 'scheme', None),
        docker_available=docker_available,
        probe_timeout=getattr(args, 'probe_timeout', 1.0))


def cmd_start(args, *, probe=None, tunnel_action=None, wait_ready=None,
              control_module=None, printer=print, docker_available=None,
              process_lister=None) -> int:
    probe = _resolve_probe(probe, args.probe_timeout)
    control_module = control_module or control
    tunnel_action = tunnel_action or _default_tunnel_action(
        probe, printer, process_lister)

    def _wait(profile, role='all'):
        return wait_tunnel_ready(
            profile, probe, timeout=args.tunnel_timeout, role=role,
            process_lister=process_lister)
    wait_ready = wait_ready or _wait
    try:
        plan = _load_plan(args, probe=probe,
                          control_module=control_module,
                          docker_available=docker_available)
        guard_rc = guard_host_db(plan, args, printer, control_module)
    except OnestartError as exc:
        printer(f'[fail] {exc}')
        return 1
    if guard_rc is not None:
        return guard_rc
    printer(format_plan(plan))
    return _execute_plan(
        plan, args, probe=probe, tunnel_action=tunnel_action,
        wait_ready=wait_ready, control_module=control_module,
        printer=printer, process_lister=process_lister)


def cmd_health(args, *, probe=None, control_module=None, printer=print,
               docker_available=None, process_lister=None) -> int:
    probe = _resolve_probe(probe, args.probe_timeout)
    control_module = control_module or control
    try:
        plan = _load_plan(args, probe=probe,
                          control_module=control_module,
                          docker_available=docker_available)
    except OnestartError as exc:
        printer(f'[fail] {exc}')
        return 1
    if plan.mode == 'tunnel' and plan.tunnel_profile is not None:
        try:
            selected_tunnel_roles(args, plan.tunnel_profile)
        except OnestartError as exc:
            printer(f'[fail] {exc}')
            return 1
    if getattr(args, 'verbose', False):
        printer(format_plan(plan))
    if plan.mode == 'direct':
        _print_direct_role_hint(plan, args, printer)
    return _run_health(
        plan, probe, control_module, printer,
        tunnel_role=getattr(args, 'tunnel_role', 'all') or 'all',
        process_lister=process_lister)


def cmd_plan(args, *, probe=None, printer=print, docker_available=None) -> int:
    probe = _resolve_probe(probe, args.probe_timeout)
    try:
        plan = _load_plan(args, probe=probe, docker_available=docker_available)
    except OnestartError as exc:
        printer(f'[fail] {exc}')
        return 1
    printer(format_plan(plan))
    if plan.mode == 'direct':
        _print_direct_role_hint(plan, args, printer)
    return 0


def cmd_status(args, *, probe=None, tunnel_action=None, control_module=None,
               printer=print, docker_available=None, process_lister=None) -> int:
    probe = _resolve_probe(probe, args.probe_timeout)
    control_module = control_module or control
    tunnel_action = tunnel_action or _default_tunnel_action(
        probe, printer, process_lister)
    try:
        plan = _load_plan(args, probe=probe,
                          control_module=control_module,
                          docker_available=docker_available)
    except OnestartError as exc:
        printer(f'[fail] {exc}')
        return 1
    printer(format_plan(plan))
    if plan.mode == 'direct':
        _print_direct_role_hint(plan, args, printer)
    printer('\n宿主服务:')
    for name, port, pid in control_module.status():
        state = f'UP pid={pid}' if pid else 'DOWN'
        printer(f'  {name:<16} :{port}  {state}')
    rc = 0
    if plan.mode == 'tunnel' and plan.tunnel_profile is not None:
        profile = plan.tunnel_profile
        try:
            roles = selected_tunnel_roles(args, profile)
        except OnestartError as exc:
            printer(f'[fail] {exc}')
            return 1
        printer('\n隧道分组（独立进程）:')
        for role in roles:
            rc |= tunnel_action(profile, 'status', role)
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
             printer=print, docker_available=None, process_lister=None) -> int:
    tunnel_action = tunnel_action or _default_tunnel_action(
        probe, printer, process_lister)
    control_module = control_module or control
    rc = stop_host_services(control_module, printer)
    if getattr(args, 'tunnel', False):
        try:
            profile = _selected_profile(args, docker_available=docker_available)
            roles = selected_tunnel_roles(args, profile)
        except OnestartError as exc:
            printer(f'[fail] {exc}')
            return 1
        for role in roles:
            rc |= tunnel_action(profile, 'stop', role)
    return rc


def _restart_tunnel_roles(profile: TunnelProfile, roles, *, tunnel_action,
                          wait_ready, printer) -> int:
    rc_all = 0
    for role in roles:
        tunnel_action(profile, 'stop', role)
        start_rc = tunnel_action(profile, 'start', role)
        if start_rc != 0:
            printer(
                f'[fail] {role_label(profile, role)}重启失败 rc={start_rc}: '
                f'{profile.script.name}')
            rc_all |= start_rc or 1
            continue
        result = wait_ready(profile, role)
        if not result.ready:
            _report_unready(profile, role, result, printer)
            rc_all |= 1
            continue
        _report_ready(profile, role, result, printer, verb='已重启')
    return rc_all


def cmd_restart(args, *, probe=None, tunnel_action=None, wait_ready=None,
                control_module=None, printer=print, docker_available=None,
                process_lister=None) -> int:
    probe = _resolve_probe(probe, args.probe_timeout)
    control_module = control_module or control
    tunnel_action = tunnel_action or _default_tunnel_action(
        probe, printer, process_lister)

    def _wait(profile, role='all'):
        return wait_tunnel_ready(
            profile, probe, timeout=args.tunnel_timeout, role=role,
            process_lister=process_lister)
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
            _print_direct_role_hint(plan, args, printer)
            printer('[skip] 直连可用，无需重启 SSH 隧道')
            return 0
        profile = plan.tunnel_profile
        try:
            roles = selected_tunnel_roles(args, profile)
        except OnestartError as exc:
            printer(f'[fail] {exc}')
            return 1
        return _restart_tunnel_roles(
            profile, roles, tunnel_action=tunnel_action,
            wait_ready=wait_ready, printer=printer)

    try:
        plan = _load_plan(args, probe=probe,
                          control_module=control_module,
                          docker_available=docker_available)
        guard_rc = guard_host_db(plan, args, printer, control_module)
    except OnestartError as exc:
        printer(f'[fail] {exc}')
        return 1
    if guard_rc is not None:
        return guard_rc
    rc = stop_host_services(control_module, printer)
    if rc != 0:
        return rc
    printer(format_plan(plan))
    if target == 'all' and plan.mode == 'tunnel':
        profile = plan.tunnel_profile
        try:
            roles = selected_tunnel_roles(args, profile)
        except OnestartError as exc:
            printer(f'[fail] {exc}')
            return 1
        for role in roles:
            tunnel_action(profile, 'stop', role)
    return _execute_plan(
        plan, args, probe=probe, tunnel_action=tunnel_action,
        wait_ready=wait_ready, control_module=control_module,
        printer=printer, process_lister=process_lister)


def watchdog_tick(profile: TunnelProfile, role: str, *, probe,
                  tunnel_action, wait_ready, process_lister=None,
                  printer=print) -> int:
    """watchdog 单组一轮：只探本组端口/进程，坏了只重启本组。"""
    spec = profile.group_spec(role)
    label = role_label(profile, role)
    if role_is_ready(profile, role, probe=probe,
                     process_lister=process_lister):
        return 0
    criterion = (f'本组端口 {list(spec.probe_ports)}' if spec.probe_ports
                 else '本组独立进程存活')
    printer(f'[watchdog] {label} 未就绪（判据: {criterion}），仅重启本组')
    tunnel_action(profile, 'stop', role)
    rc = tunnel_action(profile, 'start', role)
    if rc != 0:
        printer(f'[fail] [watchdog] {label} 重启失败 rc={rc}')
        return rc or 1
    result = wait_ready(profile, role)
    if not result.ready:
        _report_unready(profile, role, result, printer)
        return 1
    printer(f'[tunnel] {label} 已由 watchdog 拉起')
    return 0


def cmd_tunnel(args, *, probe=None, tunnel_action=None, wait_ready=None,
               control_module=None, printer=print, docker_available=None,
               process_lister=None) -> int:
    probe = _resolve_probe(probe, args.probe_timeout)
    control_module = control_module or control
    tunnel_action = tunnel_action or _default_tunnel_action(
        probe, printer, process_lister)

    def _wait(profile, role='all'):
        return wait_tunnel_ready(
            profile, probe, timeout=args.tunnel_timeout, role=role,
            process_lister=process_lister)
    wait_ready = wait_ready or _wait
    action = args.tunnel_action
    try:
        plan = _load_plan(args, probe=probe,
                          control_module=control_module,
                          docker_available=docker_available)
    except OnestartError as exc:
        printer(f'[fail] {exc}')
        return 1
    if plan.mode == 'direct':
        _print_direct_role_hint(plan, args, printer)
        if action in ('start', 'stop', 'restart'):
            printer('[skip] 直连可用，无需操作 SSH 隧道')
            return 0
        printer('[skip] 直连可用：当前无 SSH 隧道分组')
        return 0
    profile = plan.tunnel_profile
    try:
        roles = selected_tunnel_roles(args, profile)
    except OnestartError as exc:
        printer(f'[fail] {exc}')
        return 1
    if action == 'start':
        rc = 0
        for role in roles:
            start_rc = tunnel_action(profile, 'start', role)
            if start_rc != 0:
                printer(
                    f'[fail] {role_label(profile, role)}启动失败 rc={start_rc}: '
                    f'{profile.script.name}')
                rc |= start_rc or 1
                continue
            result = wait_ready(profile, role)
            if not result.ready:
                _report_unready(profile, role, result, printer)
                rc |= 1
                continue
            _report_ready(profile, role, result, printer)
        return rc
    if action == 'stop':
        rc = 0
        for role in roles:
            rc |= tunnel_action(profile, 'stop', role)
        return rc
    if action == 'restart':
        return _restart_tunnel_roles(
            profile, roles, tunnel_action=tunnel_action,
            wait_ready=wait_ready, printer=printer)
    if action == 'status':
        printer(format_plan(plan))
        printer('\n隧道分组（独立进程）:')
        rc = 0
        for role in roles:
            rc |= tunnel_action(profile, 'status', role)
        return rc
    if action == 'health':
        role = getattr(args, 'tunnel_role', 'all') or 'all'
        return _run_health(
            plan, probe, control_module, printer, tunnel_role=role,
            include_host=False,
            include_data_plane=role in ('all', 'infra', 'grpc', 'media', 'eval'),
            process_lister=process_lister)
    if action == 'watchdog':
        while True:
            rc_iter = 0
            for role in roles:
                rc_iter |= watchdog_tick(
                    profile, role, probe=probe, tunnel_action=tunnel_action,
                    wait_ready=wait_ready, process_lister=process_lister,
                    printer=printer)
            if getattr(args, 'once', False):
                return rc_iter
            time.sleep(getattr(args, 'interval', 20.0))
    raise OnestartError(f'未知 tunnel 动作: {action!r}')


# ---------------------------------------------------------------- CLI

_TUNNEL_ROLE_CHOICES = (
    'all', 'infra', 'grpc', 'media', 'reverse', 'eval', 'download')


def _add_tunnel_role_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        '--tunnel-role', choices=_TUNNEL_ROLE_CHOICES, default='all',
        help='隧道分组：all=本方案全部独立分组；其余按方案取 '
             'infra/grpc/media/reverse（甲）或 reverse/eval/download（乙）')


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
                        help='隧道分组启动后等待本组就绪的秒数')
    parser.add_argument('--test-db', action='store_true',
                        help='宿主三件套整栈切隔离测试库 intelligent_audio_test_test'
                             '（INT-453 守卫；等价环境变量 IAT_TEST_DB=1）')
    parser.add_argument('--allow-shared-db', action='store_true',
                        help='显式放行直连共享业务库 intelligent_audio_test（INT-1190 '
                             '真实库栈专用，默认拒绝；等价 IAT_ALLOW_SHARED_DB=1）')
    _add_tunnel_role_arg(parser)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description='宿主执行器三件套（e2e/audio_agent/device）一键启动：直连优先，不通回退方案专属分组 SSH 隧道')
    sub = parser.add_subparsers(dest='command')

    p_start = sub.add_parser('start', help='启动三件套（缺省命令）；按需起隧道分组并做健康检查')
    _add_plan_args(p_start)
    p_start.add_argument('--audio-mode', choices=('real', 'shim'), default='real')
    p_start.add_argument('--check-timeout', type=float, default=60.0)
    p_start.set_defaults(func=cmd_start)

    p_stop = sub.add_parser('stop', help='停止宿主三件套；--tunnel 同时停本方案隧道分组')
    p_stop.add_argument('--tunnel', action='store_true',
                        help='停完三件套后按分组独立停本方案隧道进程')
    p_stop.add_argument('--scheme', default=None)
    p_stop.add_argument('--remote-env', default=str(REMOTE_ENV))
    _add_tunnel_role_arg(p_stop)
    p_stop.set_defaults(func=cmd_stop)

    p_restart = sub.add_parser('restart', help='重启宿主三件套/隧道分组/全部')
    p_restart.add_argument('target', nargs='?', default='host',
                           choices=('host', 'tunnel', 'all'))
    _add_plan_args(p_restart)
    p_restart.add_argument('--audio-mode', choices=('real', 'shim'), default='real')
    p_restart.add_argument('--check-timeout', type=float, default=60.0)
    p_restart.set_defaults(func=cmd_restart)

    p_status = sub.add_parser('status', help='显示方案/宿主服务/隧道分组/数据面端点状态')
    _add_plan_args(p_status)
    p_status.set_defaults(func=cmd_status)

    p_health = sub.add_parser('health', help='探测宿主三件套 + 数据面 + 隧道分组（各自独立判据）')
    _add_plan_args(p_health)
    p_health.add_argument('-v', '--verbose', action='store_true',
                          help='先打印解析出的方案')
    p_health.set_defaults(func=cmd_health)

    p_plan = sub.add_parser('plan', help='只解析并打印方案（直连/隧道分组与端点），不启动')
    _add_plan_args(p_plan)
    p_plan.set_defaults(func=cmd_plan)

    p_tunnel = sub.add_parser(
        'tunnel', help='隧道分组独立控制：start/stop/restart/status/health/watchdog')
    p_tunnel.add_argument(
        'tunnel_action',
        choices=('start', 'stop', 'restart', 'status', 'health', 'watchdog'))
    _add_plan_args(p_tunnel)
    p_tunnel.add_argument('--interval', type=float, default=20.0,
                          help='watchdog 轮询间隔秒数')
    p_tunnel.add_argument('--once', action='store_true',
                          help='watchdog 只执行一轮检查')
    p_tunnel.set_defaults(func=cmd_tunnel)
    return parser


_COMMANDS = {'start', 'stop', 'restart', 'status', 'health', 'plan', 'tunnel'}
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
