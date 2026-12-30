# -*- coding: utf-8 -*-
"""INT-272：全栈 Docker Compose 薄封装 —— docker-only 启停/探测。

全栈唯一入口是仓库根 ``stack.py``（compose + 宿主机 e2e/audio/device 服务）；
本脚本只负责 compose 侧操作，被 ``stack.py`` 委托调用。

根治口径（成员裁定）：服务生命周期归 Docker daemon，与一切 run 树解耦。
agent 运行时只做 `docker compose up/down` 与健康探测；禁止宿主机直起进程；
禁止启动期整树清场（遇宿主端口被占用，compose 报错退出，交执行者处置）。

用法（仓库根目录）：
    python docker/run_stack.py up --test-db  # 整栈切隔离测试库（默认共享库被 INT-453 守卫拒绝）
    python docker/run_stack.py up --allow-shared-db  # 显式放行连共享业务库（真实库栈/走查专用）
    python docker/run_stack.py up        # 拉起全栈（infra + 引导 + 后端 + 前端；e2e/audio_agent 由宿主进程提供）
    python docker/run_stack.py down      # 停止全栈（保留数据卷）
    python docker/run_stack.py down -v   # 停止全栈并删除数据卷（危险：清库）
    python docker/run_stack.py ps        # 容器状态
    python docker/run_stack.py health    # 全端点健康探测（scripts/health_smoke.py 口径）
    python docker/run_stack.py logs [服务名] [-f]   # 跟踪日志

环境变量（读仓库根 .env，缺省值与宿主历史口径一致）：
    AUTH_MODE  必填（off|dev|prod），前后端同源；前端运行时经 GET /auth/mode 读取
    OSS_ACCESS_KEY / OSS_SECRET_KEY / JWT_SECRET / DEV_DEFAULT_*  可选
    POSTGRES_PORT / REDIS_PORT / RUSTFS_PORT / *_HTTP_PORT / *_GRPC_PORT  可选端口覆盖
    优先级：进程环境（shell / stack.py --test-db 注入）> docker/.env > 仓库根 .env

安全边界：
    - 本脚本不 kill 任何进程、不清理任何端口；端口冲突由 compose 自行报错。
    - 本脚本自身可被 agent run 拉起：up 以 -d 分离模式执行，compose 客户端
      退出后容器由 daemon 托管，run 树收割不带走任何服务。
"""
import argparse
import os
import subprocess
import sys
import time

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)
from shared.constants.database import ISOLATED_TEST_DB_NAME  # noqa: E402
from shared.utils import db_guard  # noqa: E402

# base 只放环境无关编排；本地端口/宿主地址/本地 eval_server 在 dev 叠加层
COMPOSE_FILES = [
    os.path.join(BASE_DIR, 'docker', 'docker-compose.yml'),
    os.path.join(BASE_DIR, 'docker', 'docker-compose.dev.yml'),
]

# INT-1820：compose 项目名必须显式钉住。不传 -p 时 compose 按 compose 文件父目录名推导
# （= "docker"），与现役栈项目 intelligent-audio-test 不一致——那样 build 会产出栈根本不用的
# 孤儿镜像 docker-<svc>:latest，up 则会另起一套同名服务的第二套栈。缺省与现役栈对齐，
# 可用 --project / COMPOSE_PROJECT_NAME 覆盖。
DEFAULT_PROJECT = 'intelligent-audio-test'


def _project():
    return os.environ.get('COMPOSE_PROJECT_NAME') or DEFAULT_PROJECT

# 健康探测口径（与 scripts/health_smoke.py 一致）：HTTP /health（宿主映射端口）
# + 前端 HTTP + gRPC TCP + 3 个 infra TCP。api_test_service 不发布宿主
# 端口（UC-1001）、agent_service 不发布宿主端口（INT-2456，只经网关访问），
# 两者探测都在容器网络内经 compose exec 完成。
GRPC_PROBES = [
    # (服务名, 容器内端口)。宿主映射端口经 *_GRPC_PORT 环境变量覆盖（cmd_health 读取）；
    # api_test_service 宿主不发布端口（UC-1001），探测走 compose exec 容器内 TCP。
    # audio_service 是数据面容器（AUDIO_ROLE=server）；宿主 audio_agent 占 50052，
    # 开发栈映射到 50054（AUDIO_SERVICE_PUBLISHED_PORT），见 docs/audio服务拆分方案.md §6。
    ('audio_service', 50052, 'AUDIO_SERVICE_PUBLISHED_PORT'),
    ('device_service', 50053, 'DEVICE_SERVICE_GRPC_PORT'),
    ('task_service', 51061, 'TASK_SERVICE_GRPC_PORT'),
    ('algorithm_service', 51067, 'ALGORITHM_SERVICE_GRPC_PORT'),
    ('report_service', 51068, 'REPORT_SERVICE_GRPC_PORT'),
    ('auth_service', 51069, 'AUTH_SERVICE_GRPC_PORT'),
    ('api_test_service', 51071, None),  # 容器网络内探测
    ('evaluation_service', 51091, 'EVALUATION_SERVICE_GRPC_PORT'),
    ('transfer_agent', 51101, 'TRANSFER_AGENT_GRPC_PORT'),
]
HTTP_PROBES = [
    # (服务名, 容器内端口, 宿主端口环境变量)；None = 宿主不发布端口，容器内探测
    ('api_gateway', 5000, 'API_GATEWAY_PORT'),
    ('task_service', 5001, 'TASK_SERVICE_HTTP_PORT'),
    ('evaluation_service', 5004, 'EVALUATION_SERVICE_HTTP_PORT'),
    ('report_service', 5006, 'REPORT_SERVICE_HTTP_PORT'),
    ('algorithm_service', 5007, 'ALGORITHM_SERVICE_HTTP_PORT'),
    ('auth_service', 5009, 'AUTH_SERVICE_HTTP_PORT'),
    ('transfer_agent', 5010, 'TRANSFER_AGENT_HTTP_PORT'),
    # INT-2456：agent_service 只经网关访问（不发布宿主端口，身份头不可伪造）。
    ('agent_service', 5011, None),
    # 本地评估编排（dev 叠加层）：宿主发布 8888，容器内同端口探测
    ('eval_server', 8888, None),
]
# e2e_test_service 默认跑宿主机（stack.py 拉起），固定原生端口；容器形态仅隔离栈使用
HOST_E2E_HTTP_PORT = 5002
HOST_E2E_GRPC_PORT = 50051
FRONTEND_PORT = int(os.environ.get('FRONTEND_PORT', '8080'))
POSTGRES_PORT = int(os.environ.get('POSTGRES_PORT', '5432'))
REDIS_PORT = int(os.environ.get('REDIS_PORT', '6379'))
RUSTFS_PORT = int(os.environ.get('RUSTFS_PORT', '9000'))


# 仓库根 .env 是宿主进程口径：E2E_TEST_SERVICE_HOST=localhost 供宿主服务 / pytest
# 直连宿主 e2e。同名变量在容器里必须指向宿主（compose 缺省 host.docker.internal），
# 根 .env 的值不得参与 compose 插值——否则容器内 localhost:50051 打到自己，
# 网关卡调 e2e gRPC 静默失败。docker/.env 或 shell 显式设置仍生效
# （隔离栈经 shell 传 e2e_test_service）。
_HOST_SCOPE_ONLY_KEYS = ('E2E_TEST_SERVICE_HOST', 'E2E_TEST_SERVICE_GRPC_PORT')


def _read_env_file(path):
    """读取 .env 文件为 dict；文件缺失返回空。"""
    if not os.path.isfile(path):
        return {}
    try:
        from dotenv import dotenv_values
    except ImportError:
        values = {}
        with open(path, encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith('#') or '=' not in line:
                    continue
                key, _, val = line.partition('=')
                values[key.strip()] = val.strip()
        return values
    return {k: v for k, v in dotenv_values(path).items() if v is not None}


def _load_env_file():
    """把仓库根 .env + docker/.env 读进当前进程环境（子进程 compose 继承）。

    compose 以 docker/ 为项目目录，实际读取的是 ``docker/.env``；只读根 .env 会让
    本脚本健康探测的端口口径与 compose 不一致（历史上 PG 5432/15435 就是这样漂移的）。
    两份都读，优先级与 compose 实际生效值对齐：shell 显式设置 > docker/.env > 仓库根 .env。
    宿主 DATABASE_URL 等指向 localhost 的键不参与容器形态（compose 内置服务名寻址）；
    ``_HOST_SCOPE_ONLY_KEYS`` 同理，根 .env 的值不得外泄给 compose 插值。
    """
    root_values = _read_env_file(os.path.join(BASE_DIR, '.env'))
    for key in _HOST_SCOPE_ONLY_KEYS:
        root_values.pop(key, None)
    compose_values = _read_env_file(os.path.join(BASE_DIR, 'docker', '.env'))
    # 文件间优先级 docker/.env > 仓库根 .env；但进程环境（shell / stack.py --test-db
    # 注入的 POSTGRES_DB 等）最高，绝不被文件覆盖——否则 --test-db 会被 docker/.env
    # 的 POSTGRES_DB 静默改回共享业务库（INT-453 守卫的前提）。
    merged = dict(root_values)
    merged.update(compose_values)
    for key, value in merged.items():
        os.environ.setdefault(key, value)


def _compose(*args):
    """执行 docker compose 子命令（继承当前环境；透传退出码）。"""
    cmd = ['docker', 'compose', '-p', _project(),
           *[flag for path in COMPOSE_FILES for flag in ('-f', path)], *args]
    print(f"[STACK] {' '.join(cmd)}", flush=True)
    result = subprocess.run(cmd, cwd=BASE_DIR)
    return result.returncode


def _require_auth_mode():
    """AUTH_MODE 必填校验（认证模式由前端运行时 GET /auth/mode 读取，失败立即退出）。"""
    auth_mode = os.environ.get('AUTH_MODE', '').strip()
    if not auth_mode:
        print(
            "[STACK] ERROR: AUTH_MODE 未设置。\n"
            "        认证模式必须显式注入（off|dev|prod），禁止静默默认 off（INT-181）。\n"
            "        示例：AUTH_MODE=dev python docker/run_stack.py up\n"
            "        取值含义见 docs/oauth.md。",
            flush=True)
        sys.exit(2)


def _guard_shared_db(args) -> int | None:
    """INT-453：run_stack.py up 前校验 compose 目标库（共享业务库默认拒绝）。"""
    test_db = db_guard.test_db_requested(getattr(args, 'test_db', False))
    allow_shared = db_guard.allow_shared_requested(
        getattr(args, 'allow_shared_db', False))
    if test_db:
        # 与 stack.py --test-db 同口径：整栈 POSTGRES_DB 切隔离测试库（compose 据此拼 URL）
        os.environ['POSTGRES_DB'] = ISOLATED_TEST_DB_NAME
        print(f'[STACK] 整栈数据源 = {ISOLATED_TEST_DB_NAME}（隔离测试库）', flush=True)
    names = db_guard.resolve_startup_db_names(
        test_db=test_db, compose=True, host=False, environ=os.environ,
        root_env=_read_env_file(os.path.join(BASE_DIR, '.env')),
        docker_env=_read_env_file(os.path.join(BASE_DIR, 'docker', '.env')),
        default_db=db_guard.SHARED_BUSINESS_DB_NAME,
        env_database_url=False)
    try:
        db_guard.assert_not_shared_db(
            names, allow_shared_db=allow_shared,
            printer=lambda msg: print(msg, flush=True))
    except RuntimeError as exc:
        print(f'[abort] {exc}', flush=True)
        return 1
    return None


def cmd_up(args):
    """拉起全栈（分离模式）：容器生命周期归 Docker daemon。"""
    guard_rc = _guard_shared_db(args)
    if guard_rc is not None:
        return guard_rc
    _require_auth_mode()
    rc = _compose('up', '-d', '--build') if args.build else _compose('up', '-d')
    if rc != 0:
        print("[STACK] compose up 失败。常见原因：宿主端口被占用"
              "（本工具不清理端口，请处置占用方后重试）。", flush=True)
        return rc
    print("[STACK] 全栈已交 Docker daemon 托管。健康探测：python stack.py health",
          flush=True)
    return 0


def cmd_down(args):
    """停止全栈。-v 时连同数据卷删除（清库，需显式确认）。"""
    if args.volumes and not args.yes:
        print("[STACK] down -v 将删除 postgres/redis/rustfs 数据卷（不可恢复）。"
              "确认请加 --yes。", flush=True)
        return 2
    extra = ['-v'] if args.volumes else []
    return _compose('down', *extra)


def cmd_ps(args):
    """容器状态一览。"""
    return _compose('ps', '--all' if args.all else '--all')


def cmd_logs(args):
    """跟踪服务日志。"""
    extra = ['--tail', str(args.tail)]
    if args.follow:
        extra.append('--follow')
    return _compose('logs', *extra, *args.services)


def _tcp_open(host, port, timeout=2.0):
    import socket
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def cmd_health(args):
    """13+ 端点健康探测（INT-272 验收口径）。

    HTTP /health 走宿主映射端口（含版本标记校验）；gRPC/infra TCP 探测；
    api_test_service 宿主不发布端口，经 compose exec 在容器网络内探测。
    """
    # compose 端口映射取实际值（端口覆盖时口径同步）
    def host_port(svc_port_env, default):
        return int(os.environ.get(svc_port_env, default))

    checks = []  # (名称, 探测函数)
    for name, container_port, host_env in HTTP_PROBES:
        if host_env is None:
            # 宿主不发布端口（agent_service）：容器网络内探测
            checks.append((f"{name} :{container_port}(容器内)",
                           lambda s=name, p=container_port: _compose_exec_tcp(s, p)))
            continue
        host_p = host_port(host_env, container_port)
        checks.append((f"{name} :{host_p}", lambda p=host_p: _http_health(p)))
    checks.append((f"e2e_test_service :{HOST_E2E_HTTP_PORT}(宿主)",
                   lambda: _http_health(HOST_E2E_HTTP_PORT)))
    checks.append((f"frontend :{host_port('FRONTEND_PORT', FRONTEND_PORT)}",
                   lambda: _http_ok(host_port('FRONTEND_PORT', FRONTEND_PORT), '/')))
    for name, container_port, host_env in GRPC_PROBES:
        if host_env is None:
            # api_test_service：宿主不发布端口，容器网络内 exec 探测
            checks.append((f"{name} gRPC :{container_port}(容器内)",
                           lambda s=name, p=container_port: _compose_exec_tcp(s, p)))
        else:
            # 数据面 audio_service 在开发栈映射到 50054（50052 留给宿主 audio_agent）
            default_p = 50054 if name == 'audio_service' else container_port
            host_p = host_port(host_env, default_p)
            checks.append((f"{name} gRPC :{host_p}",
                           lambda p=host_p: _tcp_open('127.0.0.1', p)))
    checks.append((f"e2e_test_service gRPC :{HOST_E2E_GRPC_PORT}(宿主)",
                   lambda: _tcp_open('127.0.0.1', HOST_E2E_GRPC_PORT)))
    checks.append((f"postgres :{host_port('POSTGRES_PORT', POSTGRES_PORT)}",
                   lambda: _tcp_open('127.0.0.1', host_port('POSTGRES_PORT', POSTGRES_PORT))))
    checks.append((f"redis :{host_port('REDIS_PORT', REDIS_PORT)}",
                   lambda: _tcp_open('127.0.0.1', host_port('REDIS_PORT', REDIS_PORT))))
    checks.append((f"rustfs :{host_port('RUSTFS_PORT', RUSTFS_PORT)}",
                   lambda: _tcp_open('127.0.0.1', host_port('RUSTFS_PORT', RUSTFS_PORT))))

    passed, failed = 0, []
    for name, probe in checks:
        ok = False
        try:
            ok = probe()
        except Exception:
            ok = False
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}", flush=True)
        if ok:
            passed += 1
        else:
            failed.append(name)

    total = len(checks)
    print(f"\n[HEALTH] {passed}/{total} PASS" + ("" if not failed else
          f"；FAIL: {', '.join(failed)}"), flush=True)
    return 0 if not failed else 1


def _http_ok(port, path='/', timeout=3.0):
    import urllib.request
    # trust_env 规避：urllib 读系统代理会劫持 localhost（INT-102 教训）
    proxy_handler = urllib.request.ProxyHandler({})
    opener = urllib.request.build_opener(proxy_handler)
    with opener.open(f'http://127.0.0.1:{port}{path}', timeout=timeout) as resp:
        return resp.status == 200


def _http_health(port, timeout=3.0):
    """HTTP /health 探测。

    api_gateway 的 /health 带 version 标记（区分同端口异版本，tests/api 同口径）；
    其余服务 /health 仅返回 status/service——任一服务 200 即视为健康。
    """
    import json
    import urllib.request
    proxy_handler = urllib.request.ProxyHandler({})
    opener = urllib.request.build_opener(proxy_handler)
    with opener.open(f'http://127.0.0.1:{port}/health', timeout=timeout) as resp:
        body = json.loads(resp.read().decode('utf-8'))
    if resp.status != 200:
        return False
    # version 字段存在时校验（仅 api_gateway 有），防误连同端口异版本进程
    if 'version' in body:
        return body.get('version') in ('V10.11.2', 'V9.7.31', 'V9.7.10')
    return body.get('status') in ('ok', 'healthy')


def _compose_exec_tcp(service, port, timeout=5.0):
    """在容器网络内探测服务 TCP 端口（api_test_service 宿主不发布端口）。

    compose 栈未运行 / 服务未起时探测失败返回 False（不算异常崩溃）。
    exec 不经 build 插值——用 --no-interpolate 规避宿主未设 AUTH_MODE 等
    构建期变量时的插值报错（exec 本身只需要运行中的容器）。
    """
    result = subprocess.run(
        ['docker', 'compose', '-p', _project(),
         *[flag for path in COMPOSE_FILES for flag in ('-f', path)],
         'exec', '-T', service,
         'python', '-c',
         f"import socket; s=socket.create_connection(('127.0.0.1',{port}),{timeout}); s.close()"],
        capture_output=True, timeout=timeout + 10,
        env={**os.environ, 'AUTH_MODE': os.environ.get('AUTH_MODE', 'off')})
    return result.returncode == 0


def cmd_wait(args):
    """等待全栈健康（up 后验收探测用；超时非零退出）。"""
    deadline = time.time() + args.timeout
    while time.time() < deadline:
        rc = _compose('ps', '--format', 'json')
        # 逐项探测，全绿即返回
        if cmd_health(argparse.Namespace()) == 0:
            print("[STACK] 全栈健康。", flush=True)
            return 0
        time.sleep(args.interval)
    print("[STACK] 等待健康超时。排查：python docker/run_stack.py logs", flush=True)
    return 1


def main():
    parser = argparse.ArgumentParser(description='全栈 Docker Compose 薄封装（INT-272）')
    parser.add_argument('--project', default=None,
                        help=f'compose 项目名（缺省 {DEFAULT_PROJECT}，或 $COMPOSE_PROJECT_NAME）;'
                             '隔离验证时用独立名字，避免碰到现役栈')
    sub = parser.add_subparsers(dest='command', required=True)

    p_up = sub.add_parser('up', help='拉起全栈（分离模式，容器归 daemon 托管）')
    p_up.add_argument('--build', action='store_true', help='up 前重新构建镜像')
    p_up.add_argument('--test-db', action='store_true',
                      help='整栈切隔离测试库 intelligent_audio_test_test（实机回归/验收；'
                           '等价环境变量 IAT_TEST_DB=1）')
    p_up.add_argument('--allow-shared-db', action='store_true',
                      help='显式放行直连共享业务库 intelligent_audio_test（INT-1190 '
                           '真实库栈专用，默认拒绝；等价环境变量 IAT_ALLOW_SHARED_DB=1）')
    p_up.set_defaults(func=cmd_up)

    p_down = sub.add_parser('down', help='停止全栈（保留数据卷）')
    p_down.add_argument('-v', '--volumes', action='store_true',
                        help='同时删除数据卷（清库）')
    p_down.add_argument('--yes', action='store_true', help='确认 -v 危险操作')
    p_down.set_defaults(func=cmd_down)

    p_ps = sub.add_parser('ps', help='容器状态')
    p_ps.add_argument('-a', '--all', action='store_true')
    p_ps.set_defaults(func=cmd_ps)

    p_logs = sub.add_parser('logs', help='服务日志')
    p_logs.add_argument('services', nargs='*', help='服务名（缺省全部）')
    p_logs.add_argument('-f', '--follow', action='store_true')
    p_logs.add_argument('--tail', type=int, default=100)
    p_logs.set_defaults(func=cmd_logs)

    p_health = sub.add_parser('health', help='13+ 端点健康探测')
    p_health.set_defaults(func=cmd_health)

    p_wait = sub.add_parser('wait', help='等待全栈健康')
    p_wait.add_argument('--timeout', type=int, default=300)
    p_wait.add_argument('--interval', type=int, default=5)
    p_wait.set_defaults(func=cmd_wait)

    args = parser.parse_args()
    _load_env_file()
    # INT-1820：项目名优先级 = --project > 环境/.env 的 COMPOSE_PROJECT_NAME > 现役栈缺省名
    if args.project:
        os.environ['COMPOSE_PROJECT_NAME'] = args.project
    else:
        os.environ.setdefault('COMPOSE_PROJECT_NAME', DEFAULT_PROJECT)
    sys.exit(args.func(args))


if __name__ == '__main__':
    main()
