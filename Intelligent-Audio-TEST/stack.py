#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""唯一启动入口：Docker 栈（含音频数据面 audio_service）+ 宿主 e2e/audio_agent/device 服务。

历史上有两套并存的启动链（stack_ctl.ps1 → run_all.py 宿主全栈；docker 时代又一套
run_stack.py + 三个 audio 启动 .cmd），端口/库地址多处手抄导致漂移（宿主
audio_service 曾连到测试库）。本入口统一为一条命令：

    python stack.py up --test-db          # 整栈切隔离测试库（实机回归/验收；INT-246）
    python stack.py up --allow-shared-db  # 显式放行连共享业务库（真实库栈/走查；默认拒绝）
    python stack.py up                    # compose 起栈 + 宿主 e2e/device/audio_agent
    python stack.py up --audio-mode shim  # Windows 音频栈楔死时用影子 pyaudio
    python stack.py up --no-docker --tunnel   # 日常形态：隧道 + 宿主三件套（数据面在服务器）
    python stack.py status                # 容器 + 宿主服务 + SSH 隧道状态
    python stack.py health                # HTTP /health + gRPC/基础设施 TCP 探测
    python stack.py down                  # 优雅停宿主服务 → compose down
    python stack.py down --no-docker --tunnel # 日常形态的逆操作：停三件套 → 停隧道
    python stack.py restart host|audio|device|e2e|all|tunnel
    python stack.py tunnel start|stop|status|restart  # 委托 ssh_tunnels.ps1（端口口径只在那边维护）
    python stack.py logs [服务名] [-f]    # 容器日志；audio_agent/device/e2e 看宿主日志
    python stack.py build [服务名...]     # 构建镜像（委托 docker/build_stack.py）

端口口径不在本文件硬编码：compose 发布端口由 docker compose config 解析，
宿主服务环境见 scripts/host_services/control.py。

INT-453 启动守卫：up / restart 启动服务前校验目标库，未显式 --test-db /
--allow-shared-db 时拒绝连共享业务库 intelligent_audio_test（零进程零写入，
返回非 0）；详见 README.md「INT-453 启动守卫」。
"""
from __future__ import annotations

import argparse
import os
import shutil
import socket
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO))

try:
    from scripts.host_services import control  # noqa: E402
except ValueError as exc:
    # control 导入期校验 IAT_EXECUTOR_MODE 等配置，非法值给一行友好提示而非 traceback
    print(f'[fail] 宿主服务配置错误: {exc}', file=sys.stderr)
    raise SystemExit(2)
from shared.constants.database import (  # noqa: E402
    ISOLATED_TEST_DB_NAME, SHARED_BUSINESS_DB_NAME,
)
from shared.utils import db_guard  # noqa: E402

RUN_STACK = REPO / 'docker' / 'run_stack.py'
BUILD_STACK = REPO / 'docker' / 'build_stack.py'
TUNNEL_SCRIPT = REPO / 'ssh_tunnels.ps1'

# compose 容器内端口 → (服务名, 探测方式)
HTTP_PROBES = {
    5000: 'api_gateway', 5001: 'task_service', 5002: 'e2e_test_service',
    5004: 'evaluation_service', 5006: 'report_service', 5007: 'algorithm_service',
    5009: 'auth_service', 5010: 'transfer_agent',
}
TCP_PROBES = {
    50051: 'e2e_test_service', 50052: 'audio_service(数据面)',
    51061: 'task_service', 51067: 'algorithm_service',
    51068: 'report_service', 51069: 'auth_service', 51091: 'evaluation_service',
    5432: 'postgres', 6379: 'redis', 9000: 'rustfs',
}
HOST_LOGS = {'e2e': 'e2e_test_service.log',
             'audio': 'audio_agent.log', 'audio_shim': 'audio_agent_shim.log',
             'device': 'device_service.log'}


def _docker(args: list[str]) -> int:
    return subprocess.run([sys.executable, str(RUN_STACK), *args], cwd=str(REPO)).returncode


def _print(msg: str) -> None:
    print(msg, flush=True)


# ---------------------------------------------------------------- INT-453 启动守卫

# 守卫核心实现已抽到共享模块 shared/utils/db_guard.py（stack.py / docker/run_stack.py /
# host_onestart.py 共用同一语义）；这里保留 stack.py 侧的上下文注入与兼容包装。
TEST_DB_ENV = db_guard.TEST_DB_ENV
ALLOW_SHARED_DB_ENV = db_guard.ALLOW_SHARED_DB_ENV
_env_flag = db_guard.env_flag
_read_dotenv_values = db_guard.read_dotenv_values


def _test_db_requested(cli_value: bool) -> bool:
    return db_guard.test_db_requested(cli_value)


def _remote_values() -> dict[str, str]:
    """remote.env 键值（由 control.py 启动时读取；宿主/执行机链的显式配置来源）。"""
    return dict(getattr(control, 'REMOTE_VALUES', {}) or {})


def _allow_shared_requested(cli_value: bool) -> bool:
    # CLI / 进程环境 / logs/host_services/remote.env 的 IAT_ALLOW_SHARED_DB 均可放行
    # （方案甲 autostart.ps1 红线资产保持原样，执行机经 remote.env 放行）。
    return db_guard.allow_shared_requested(
        cli_value, remote_values=_remote_values())


def _resolve_startup_db_names(*, test_db: bool = False, compose: bool = True,
                              host: bool = True, environ=None, root_env=None,
                              docker_env=None, remote_values=None) -> list[str]:
    """解析本次启动实际会连接的库名（stack.py 上下文：.env / docker/.env / remote.env）。"""
    root = control._dotenv() if root_env is None else root_env
    if docker_env is None:
        docker_env = _read_dotenv_values(REPO / 'docker' / '.env')
    if remote_values is None:
        remote_values = _remote_values()
    default_db = getattr(control, 'DEFAULT_DB_NAME', SHARED_BUSINESS_DB_NAME) \
        or SHARED_BUSINESS_DB_NAME
    return db_guard.resolve_startup_db_names(
        test_db=test_db, compose=compose, host=host, environ=environ,
        root_env=root, docker_env=docker_env, remote_values=remote_values,
        default_db=default_db, env_database_url=True)


def _assert_not_shared_db(database_names=None, allow_shared_db: bool = False) -> None:
    """INT-453：拒绝无 --test-db / --allow-shared-db 直连共享业务库（兼容入口）。"""
    if database_names is None:
        database_names = _resolve_startup_db_names()
    db_guard.assert_not_shared_db(
        database_names, allow_shared_db=allow_shared_db, printer=_print,
        remote_values=_remote_values())


def _guard_startup_db(*, test_db: bool, allow_shared_db: bool,
                      compose: bool, host: bool) -> int | None:
    """启动前守卫；命中共享库时打印一行友好拒绝并返回非 0 退出码。"""
    try:
        _assert_not_shared_db(
            _resolve_startup_db_names(
                test_db=test_db, compose=compose, host=host),
            allow_shared_db=allow_shared_db)
    except RuntimeError as exc:
        _print(f'[abort] {exc}')
        return 1
    return None


def _apply_test_db_env() -> None:
    """--test-db / IAT_TEST_DB：整栈切隔离测试库（compose 与宿主服务共用 POSTGRES_DB）。"""
    os.environ['POSTGRES_DB'] = ISOLATED_TEST_DB_NAME
    _print(f'[stack] 整栈数据源 = {ISOLATED_TEST_DB_NAME}（隔离测试库）')


def _sync_postgres_db_from_env() -> None:
    """进程环境显式 DATABASE_URL（Postgres）且未设 POSTGRES_DB 时，把库名同步给
    POSTGRES_DB，保证守卫判定的目标库与实际 compose/宿主服务连的库一致。

    仅取 DATABASE_URL 中的库名（不搬运主机/端口/凭据/query）：主机与端口仍由
    compose 内置服务名或 control.host_env 按发布口口径决定，避免仓库根 .env 里
    给测试用的 localhost:5432 等宿主口径泄漏进 compose 容器。
    """
    if str(os.environ.get('POSTGRES_DB') or '').strip():
        return
    url = str(os.environ.get('DATABASE_URL') or '').strip()
    name = db_guard.database_name_of(url) if url else None
    if name:
        os.environ['POSTGRES_DB'] = name


# ---------------------------------------------------------------- SSH 隧道

def _powershell() -> str:
    """优先 pwsh 7，回退 Windows PowerShell 5.1（ssh_tunnels.ps1 保持 ASCII，两者都能跑）。"""
    return shutil.which('pwsh') or shutil.which('powershell') or 'powershell'


def _tunnel(action: str) -> int:
    """委托 ssh_tunnels.ps1——转发端口只在那份脚本里维护，避免两处手抄漂移。"""
    if not TUNNEL_SCRIPT.is_file():
        _print(f'[fail] 未找到隧道脚本 {TUNNEL_SCRIPT}')
        return 1
    return subprocess.run(
        [_powershell(), '-NoProfile', '-ExecutionPolicy', 'Bypass',
         '-File', str(TUNNEL_SCRIPT), action],
        cwd=str(REPO)).returncode


def cmd_tunnel(args) -> int:
    if control.CONNECT_MODE == 'direct':
        _print('[skip] 直连形态：数据面直连服务器，无 SSH 隧道（'
               f'端点 {control.data_host()}，见 remote.env）')
        return 0
    if args.action == 'restart':
        _tunnel('stop')
        return _tunnel('start')
    return _tunnel(args.action)


# ---------------------------------------------------------------- up / down

def cmd_up(args) -> int:
    test_db = _test_db_requested(getattr(args, 'test_db', False))
    allow_shared_db = _allow_shared_requested(getattr(args, 'allow_shared_db', False))
    compose_enabled = (not getattr(args, 'no_docker', False)
                       and bool(getattr(control, 'HAS_DOCKER', False)))
    host_enabled = not getattr(args, 'no_host', False)
    if not compose_enabled and not host_enabled:
        # 两个“不启动”开关同时给时仍按默认双链口径守卫：up 是启动入口，
        # 不让空转命令静默放过共享库配置（也便于脚本无副作用自检）。
        compose_enabled = host_enabled = True
    # INT-453：守卫先于隧道/compose/宿主服务任何进程启动（零进程零写入）
    guard_rc = _guard_startup_db(
        test_db=test_db, allow_shared_db=allow_shared_db,
        compose=compose_enabled, host=host_enabled)
    if guard_rc is not None:
        return guard_rc
    if test_db:
        # 整栈切隔离测试库（实机链路回归/验收口径）：compose 用它拼各服务 DATABASE_URL，
        # 宿主服务 host_env 也读同一 POSTGRES_DB；数据库名以常量单源为准。
        _apply_test_db_env()
    else:
        _sync_postgres_db_from_env()
    if getattr(args, 'tunnel', False):
        # 数据面在服务器：先通隧道，宿主三件套起来才能连上 PG/Redis/gRPC
        if control.CONNECT_MODE == 'direct':
            _print('[skip] 直连形态：数据面直连服务器，无需 SSH 隧道')
        else:
            rc = _tunnel('start')
            if rc != 0:
                return rc
    if not getattr(args, 'no_docker', False):
        if not control.HAS_DOCKER:
            _print('[skip] 执行机形态（数据面在服务器），跳过 compose，仅起宿主服务')
        else:
            extra = ['--build'] if args.build else []
            rc = _docker(['up', *extra])
            if rc != 0:
                return rc
    if args.no_host:
        return 0
    ok, msg = control.start_device()
    _print(msg)
    if not ok:
        return 1
    ok, msg = control.start_audio(mode=args.audio_mode, check_timeout=args.check_timeout)
    _print(msg)
    if not ok:
        return 1
    ok, msg = control.start_e2e()
    _print(msg)
    return 0 if ok else 1


def cmd_down(args) -> int:
    rc = 0
    if not args.no_host:
        # 先停 e2e（会经 gRPC 调 device/audio），再停硬件服务
        ok, msg = control.stop_e2e()
        _print(msg)
        rc |= 0 if ok else 1
        ok, msg = control.stop_audio()
        _print(msg)
        rc |= 0 if ok else 1
        ok, msg = control.stop_device()
        _print(msg)
        rc |= 0 if ok else 1
    if not args.no_docker:
        if not control.HAS_DOCKER:
            _print('[skip] 执行机形态（数据面在服务器），跳过 compose，仅停宿主服务')
        else:
            if args.volumes and not args.yes:
                _print('[abort] down -v 会删除 postgres/redis/rustfs 数据卷（不可恢复），'
                       '确认请加 --yes')
                return 2
            extra = ['--volumes'] if args.volumes else []
            if args.volumes:
                extra.append('--yes')
            rc |= _docker(['down', *extra])
    if args.tunnel:
        # 最后停隧道：宿主服务已停，不会再有连库/连 gRPC 的请求
        if control.CONNECT_MODE == 'direct':
            _print('[skip] 直连形态：无隧道可停')
        else:
            rc |= _tunnel('stop')
    return rc


def cmd_restart(args) -> int:
    target = args.target
    if target == 'tunnel':
        return cmd_tunnel(argparse.Namespace(action='restart'))
    test_db = _test_db_requested(getattr(args, 'test_db', False))
    allow_shared_db = _allow_shared_requested(getattr(args, 'allow_shared_db', False))
    # INT-453：先守卫再停/起（拒绝时零进程零写入）；target=all 同时覆盖 compose 与宿主链
    guard_rc = _guard_startup_db(
        test_db=test_db, allow_shared_db=allow_shared_db,
        compose=(target == 'all' and bool(getattr(control, 'HAS_DOCKER', False))),
        host=target in ('host', 'all', 'e2e', 'audio', 'device'))
    if guard_rc is not None:
        return guard_rc
    if test_db and not (target == 'all' and bool(getattr(control, 'HAS_DOCKER', False))):
        # --test-db 对 host/e2e/audio/device 重启同样生效（此前仅 target=all 透传）；
        # target=all 由下方委托的 cmd_up 统一打印/施加，避免重复提示。
        _apply_test_db_env()
    elif not test_db:
        _sync_postgres_db_from_env()
    if target in ('host', 'all', 'e2e'):
        ok, msg = control.stop_e2e()
        _print(msg)
        if not ok:
            return 1
    if target in ('host', 'all', 'audio'):
        ok, msg = control.stop_audio()
        _print(msg)
        if not ok:
            return 1
    if target in ('host', 'all', 'device'):
        ok, msg = control.stop_device()
        _print(msg)
        if not ok:
            return 1
    if target == 'all':
        if not control.HAS_DOCKER:
            _print('[skip] 执行机形态（无 Docker），跳过 compose，仅重启宿主服务')
        else:
            rc = _docker(['down'])
            if rc != 0:
                return rc
            return cmd_up(argparse.Namespace(
                no_docker=False, no_host=False, build=False, test_db=test_db,
                allow_shared_db=allow_shared_db,
                audio_mode=args.audio_mode, check_timeout=args.check_timeout,
                tunnel=False))
    if target in ('host', 'all', 'device'):
        ok, msg = control.start_device()
        _print(msg)
        if not ok:
            return 1
    if target in ('host', 'all', 'audio'):
        ok, msg = control.start_audio(mode=args.audio_mode,
                                      check_timeout=args.check_timeout)
        _print(msg)
        if not ok:
            return 1
    if target in ('host', 'all', 'e2e'):
        ok, msg = control.start_e2e()
        _print(msg)
        if not ok:
            return 1
    return 0


# ---------------------------------------------------------------- status / health

def cmd_status(args) -> int:
    if control.HAS_DOCKER:
        rc = _docker(['ps'])
    else:
        rc = 0
        _print('[skip] 执行机形态（数据面在服务器），'
               '跳过容器状态，只显示宿主服务与隧道')
    _print('\n宿主服务:')
    for name, port, pid in control.status():
        state = f'UP pid={pid}' if pid else 'DOWN'
        _print(f'  {name:<16} :{port}  {state}')
    if control.CONNECT_MODE == 'direct':
        _print('\n数据面:')
        try:
            host = control.data_host()
        except RuntimeError as exc:
            _print(f'  [fail] {exc}')
            return 1
        _print(f'  直连 {host}（端口见 remote.env，不依赖 SSH 隧道）')
    else:
        _print('\nSSH 隧道:')
        rc |= _tunnel('status')
    return rc
    return rc


def _http_health(port: int) -> bool:
    try:
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=3) as resp:
            return 200 <= resp.status < 300
    except (urllib.error.URLError, OSError, ValueError):
        return False


def _tcp_health(port: int, host: str = '127.0.0.1') -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(2)
        try:
            sock.connect((host, port))
            return True
        except OSError:
            return False


def cmd_health(args) -> int:
    try:
        ports = control.published_ports()
    except RuntimeError as exc:
        _print(f'[fail] {exc}')
        return 1

    checks: list[tuple[str, int, bool]] = []
    if not ports:
        # 执行机形态：数据面在服务器，端点取 remote.env（隧道 127.0.0.1 / 直连服务器地址）
        try:
            env = control.host_env()
        except RuntimeError as exc:
            _print(f'[fail] {exc}')
            return 1
        try:
            host = control.data_host()
        except RuntimeError as exc:
            _print(f'[fail] {exc}')
            return 1
        mode = '直连' if control.CONNECT_MODE == 'direct' else '隧道'
        _print(f'[info] 执行机形态（{mode}）：探测 {host} 数据面')
        for label, key in (
            ('task_service gRPC', 'TASK_SERVICE_GRPC_PORT'),
            ('algorithm_service gRPC', 'ALGORITHM_SERVICE_GRPC_PORT'),
            ('report_service gRPC', 'REPORT_SERVICE_GRPC_PORT'),
            ('auth_service gRPC', 'AUTH_SERVICE_GRPC_PORT'),
            ('evaluation_service gRPC', 'EVALUATION_SERVICE_GRPC_PORT'),
            ('audio_service(数据面) gRPC', 'AUDIO_SERVICE_GRPC_PORT'),
        ):
            raw = env.get(key)
            if raw:
                checks.append((label, int(raw), _tcp_health(int(raw), host)))
    for container_port, name in HTTP_PROBES.items():
        if container_port in ports:
            checks.append((name, ports[container_port], _http_health(ports[container_port])))
    for container_port, name in TCP_PROBES.items():
        if container_port in ports:
            checks.append((name, ports[container_port], _tcp_health(ports[container_port])))
    for name, port, _pid in control.status():
        checks.append((name, port, _tcp_health(port)))
    # e2e 同进程的 gRPC 端口不在 status() 的单端口行里，单独补一条
    checks.append(('e2e_test_service gRPC', control.E2E_GRPC_PORT,
                   _tcp_health(control.E2E_GRPC_PORT)))

    failed = 0
    for name, port, ok in checks:
        _print(f'  [{"PASS" if ok else "FAIL"}] {name:<20} :{port}')
        failed += 0 if ok else 1
    _print(f'\n{len(checks) - failed}/{len(checks)} PASS')
    return 0 if failed == 0 else 1


# ---------------------------------------------------------------- logs / build

def _open_log_window(name: str, path, tail: int) -> None:
    """宿主服务日志用可见控制台窗口实时 tail（与 asr_control.logs 同款）。

    日志文件是 UTF-8，控制台默认代码页 936（GBK）会把中文读成乱码，
    因此先切 65001 并显式 -Encoding utf8。
    """
    script = (f"$Host.UI.RawUI.WindowTitle = 'IAT {name}';"
              "chcp 65001 > $null;"
              "$OutputEncoding = [Console]::OutputEncoding = [System.Text.Encoding]::UTF8;"
              f"Get-Content -Path '{path}' -Wait -Tail {tail} -Encoding utf8")
    subprocess.Popen(['powershell', '-NoProfile', '-NoExit', '-Command', script],
                     creationflags=0x00000010)  # CREATE_NEW_CONSOLE


def cmd_logs(args) -> int:
    if args.window:
        names = [s for s in (args.services or list(HOST_LOGS)) if s in HOST_LOGS]
        opened = 0
        for name in names:
            path = control.LOG_DIR / HOST_LOGS[name]
            if not path.is_file():
                _print(f'[skip] {name} 日志不存在: {path}')
                continue
            _open_log_window(name, path, args.tail)
            opened += 1
        _print(f'已打开 {opened} 个日志窗口: {control.LOG_DIR}')
        return 0 if opened else 1
    if args.services and args.services[0] in HOST_LOGS:
        path = control.LOG_DIR / HOST_LOGS[args.services[0]]
        _print(f'# {path}')
        if not path.is_file():
            return 1
        tail = f'-Tail {args.tail}'
        follow = '-Wait' if args.follow else ''
        return subprocess.run(
            ['powershell', '-NoProfile', '-Command',
             '$OutputEncoding = [Console]::OutputEncoding = [System.Text.Encoding]::UTF8;'
             f'Get-Content -Path "{path}" {tail} {follow} -Encoding utf8'],
            cwd=str(REPO)).returncode
    extra = ['--tail', str(args.tail)]
    if args.follow:
        extra.append('-f')
    if not control.HAS_DOCKER:
        _print('[fail] 执行机形态不跑容器，只能查看宿主日志（e2e/audio/device）')
        return 1
    return _docker(['logs', *extra, *args.services])


def cmd_build(args) -> int:
    if not control.HAS_DOCKER:
        _print('[fail] 执行机形态无 Docker，镜像构建请在开发站/服务器执行'
               '（python docker/build_stack.py <service>）')
        return 1
    return subprocess.run([sys.executable, str(BUILD_STACK), *args.services],
                          cwd=str(REPO)).returncode


# ---------------------------------------------------------------- CLI

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='唯一启动入口：Docker 栈（含音频数据面）+ 宿主 e2e/audio_agent/device')
    sub = parser.add_subparsers(dest='command', required=True)

    p_up = sub.add_parser('up', help='起 Docker 栈 + 宿主服务')
    p_up.add_argument('--build', action='store_true', help='up 前重建镜像')
    p_up.add_argument('--no-docker', action='store_true', help='只起宿主服务')
    p_up.add_argument('--no-host', action='store_true', help='只起 Docker 栈')
    p_up.add_argument('--audio-mode', choices=('real', 'shim'), default='real',
                      help='real=真实声卡；shim=Windows 音频栈异常时的影子模块')
    p_up.add_argument('--test-db', action='store_true',
                      help='整栈切隔离测试库 intelligent_audio_test_test（实机回归/验收；'
                           '不带时若目标为共享业务库会被 INT-453 守卫拒绝）')
    p_up.add_argument('--allow-shared-db', action='store_true',
                      help='显式放行直连共享业务库 intelligent_audio_test（INT-1190 '
                           '真实库栈专用，默认拒绝；等价环境变量 IAT_ALLOW_SHARED_DB=1）')
    p_up.add_argument('--tunnel', action='store_true',
                      help='先起 SSH 隧道（三件套连服务器数据面；与本地 Docker 同用会撞 5433）')
    p_up.add_argument('--check-timeout', type=float, default=60.0,
                      help='real 模式 pyaudio 自检超时秒数（超时即失败，不重试）')
    p_up.set_defaults(func=cmd_up)

    p_down = sub.add_parser('down', help='停宿主服务 + Docker 栈（保留数据卷）')
    p_down.add_argument('-v', '--volumes', action='store_true', help='同时删除数据卷（清库）')
    p_down.add_argument('--yes', action='store_true', help='确认 -v 危险操作')
    p_down.add_argument('--no-docker', action='store_true')
    p_down.add_argument('--no-host', action='store_true')
    p_down.add_argument('--tunnel', action='store_true', help='最后停 SSH 隧道')
    p_down.set_defaults(func=cmd_down)

    p_restart = sub.add_parser('restart', help='重启宿主服务、全栈或 SSH 隧道')
    p_restart.add_argument('target', choices=('e2e', 'audio', 'device', 'host', 'all', 'tunnel'))
    p_restart.add_argument('--audio-mode', choices=('real', 'shim'), default='real')
    p_restart.add_argument('--test-db', action='store_true',
                           help='重启的宿主服务切隔离测试库 intelligent_audio_test_test')
    p_restart.add_argument('--allow-shared-db', action='store_true',
                           help='显式放行直连共享业务库（INT-1190 真实库栈专用，默认拒绝）')
    p_restart.add_argument('--check-timeout', type=float, default=60.0)
    p_restart.set_defaults(func=cmd_restart)

    p_status = sub.add_parser('status', help='容器 + 宿主服务 + SSH 隧道状态')
    p_status.set_defaults(func=cmd_status)

    p_tunnel = sub.add_parser('tunnel', help='SSH 隧道 start/stop/status/restart（委托 ssh_tunnels.ps1）')
    p_tunnel.add_argument('action', choices=('start', 'stop', 'status', 'restart'))
    p_tunnel.set_defaults(func=cmd_tunnel)

    p_health = sub.add_parser('health', help='HTTP /health + gRPC/基础设施 TCP 探测')
    p_health.set_defaults(func=cmd_health)

    p_logs = sub.add_parser('logs', help='容器日志；e2e/audio_agent/device/audio_shim 看宿主日志')
    p_logs.add_argument('services', nargs='*', help='服务名（缺省全部容器）')
    p_logs.add_argument('-f', '--follow', action='store_true')
    p_logs.add_argument('-w', '--window', action='store_true',
                        help='宿主服务日志改用可见窗口实时 tail（不阻塞当前终端）')
    p_logs.add_argument('--tail', type=int, default=100)
    p_logs.set_defaults(func=cmd_logs)

    p_build = sub.add_parser('build', help='构建镜像（委托 docker/build_stack.py）')
    p_build.add_argument('services', nargs='*', help='服务名（缺省全部）')
    p_build.set_defaults(func=cmd_build)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == '__main__':
    sys.exit(main())
