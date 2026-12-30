# -*- coding: utf-8 -*-
"""性能/韧性/金丝雀脚本共用的隔离硬门禁。

已收敛复用安全套件 ``tests/security/stack_guard.py``（HEAD 已稳定存在）的隔离口径：
  - 环境变量名：``ENV_ALLOW_SHARED_STACK`` / ``ENV_ALLOW_NON_LOOPBACK``；
  - 隔离库名常量：``ISOLATED_TEST_DB_NAME``；
  - 取值口径：``_env_flag``（1/true/yes/on，大小写不敏感，fail-closed）；
  - 回环判定：``is_loopback_url``（含 localhost / 127.0.0.0/8 / ::1）与
    ``validate_health_database`` 的共享库拒绝语义。

本模块只保留性能/韧性/金丝雀脚本所需的两点封装：``/health`` 探测重试，以及
``allow_shared`` / ``allow_non_loopback`` 调用方开关（供 canary --allow-remote）
与 ``[WARN][GATE]`` 风险告警。默认 fail-closed：

  - 非回环地址：默认拒绝；仅 ``SEC_ALLOW_NON_LOOPBACK`` 或调用方显式 allow 放行；
  - 共享业务库（/health.database != 隔离测试库）：默认拒绝；仅
    ``SEC_ALLOW_SHARED_STACK`` 或调用方显式 allow 放行。

用法::

    from stack_guard import assert_isolated_stack, assert_loopback
    info = assert_isolated_stack('http://127.0.0.1:7800', 'API 网关')
"""
import json
import os
import urllib.request

from tests.security import stack_guard as _security_guard

LOOPBACK_HOSTS = {'localhost', '127.0.0.1', '::1'}
ALLOW_SHARED_STACK_ENV = _security_guard.ENV_ALLOW_SHARED_STACK
ALLOW_NON_LOOPBACK_ENV = _security_guard.ENV_ALLOW_NON_LOOPBACK

_ISOLATE_HINT = (
    '`python docker/run_stack_iso.py up --name qa-perf-iso --offset 2800 --auth-mode dev` '
    '或 `python stack.py up --test-db`'
)


def env_flag(name: str) -> bool:
    """环境变量开关取值口径（复用安全套件 _env_flag：1/true/yes/on）。"""
    return _security_guard._env_flag(os.environ, name)


def isolated_db_name() -> str:
    try:
        from shared.constants.database import ISOLATED_TEST_DB_NAME
        return ISOLATED_TEST_DB_NAME
    except Exception:  # noqa: BLE001
        return _security_guard.ISOLATED_TEST_DB_NAME


def assert_loopback(url: str, label: str, allow_non_loopback: bool = False) -> bool:
    """校验 URL 为回环（复用安全套件 is_loopback_url）；返回是否显式放行绕过。"""
    if _security_guard.is_loopback_url(url):
        return False
    if allow_non_loopback or env_flag(ALLOW_NON_LOOPBACK_ENV):
        source = '调用方显式允许' if allow_non_loopback else f'环境变量 {ALLOW_NON_LOOPBACK_ENV}'
        print(f'[WARN][GATE] {label} 目标 {url} 非回环地址；已通过 {source} 放行，'
              '风险由操作者承担！', flush=True)
        return True
    raise SystemExit(
        f'[GATE] 拒绝执行：{label} 目标地址 {url} 非本机回环地址（仅允许 '
        f'localhost/127.0.0.1/::1 等回环地址，口径同 tests/security/stack_guard.py）。'
        f'如确需访问非回环目标，请显式设置 {ALLOW_NON_LOOPBACK_ENV}=1'
        '（高风险；生产金丝雀还需地址与书面授权）。')


def assert_isolated_stack(base_url: str, label: str = '目标栈',
                          allow_shared: bool = False,
                          allow_non_loopback: bool = False,
                          health_timeout: float = 12.0,
                          health_retries: int = 2) -> dict:
    """启动前硬门禁：目标仅限回环地址，且 /health.database == 隔离测试库。

    返回 ``{'database': ..., 'bypassed_non_loopback': bool, 'bypassed_shared': bool}``。
    任一校验被显式开关绕过时输出 ``[WARN][GATE]``，风险由操作者承担；默认 fail-closed。
    """
    bypassed_non_loopback = assert_loopback(base_url, label,
                                            allow_non_loopback=allow_non_loopback)
    isolated = isolated_db_name()
    health_url = base_url.rstrip('/') + '/health'
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    last_exc = None
    status, body = 0, {}
    for _attempt in range(max(1, health_retries)):
        try:
            with opener.open(health_url, timeout=health_timeout) as resp:
                status = resp.status
                body = json.loads(resp.read().decode('utf-8'))
            last_exc = None
            break
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
    if last_exc is not None:
        raise SystemExit(
            f'[GATE] 拒绝执行：{label} {health_url} 不可达（{type(last_exc).__name__}: {last_exc}）。'
            f'请先起隔离栈：{_ISOLATE_HINT}。')
    db_name = body.get('database') if isinstance(body, dict) else None
    info = {'database': db_name,
            'bypassed_non_loopback': bypassed_non_loopback,
            'bypassed_shared': False}
    if status == 200 and db_name == isolated:
        return info
    if allow_shared or env_flag(ALLOW_SHARED_STACK_ENV):
        source = '调用方显式允许' if allow_shared else f'环境变量 {ALLOW_SHARED_STACK_ENV}'
        print(f'[WARN][GATE] {label} /health 显示 database={db_name!r}（非隔离库 {isolated!r}）；'
              f'已通过 {source} 放行，共享业务库上的压测/探测风险由操作者承担！', flush=True)
        info['bypassed_shared'] = True
        return info
    if status != 200:
        raise SystemExit(
            f'[GATE] 拒绝执行：{label} {health_url} HTTP {status}（database={db_name!r}），'
            f'要求隔离测试库 {isolated!r}。请先起隔离栈：{_ISOLATE_HINT}。')
    # 复用安全套件的共享库拒绝语义与文案（DB 指向共享业务库 / 字段缺失）
    try:
        _security_guard.validate_health_database(body if isinstance(body, dict) else {})
    except _security_guard.StackGuardError as exc:
        raise SystemExit(
            f'[GATE] 拒绝执行：{label} {exc}；请先起隔离栈：{_ISOLATE_HINT}；'
            f'仅显式设置 {ALLOW_SHARED_STACK_ENV}=1 可绕过（高风险）；'
            f'非回环目标需显式设置 {ALLOW_NON_LOOPBACK_ENV}=1。')
    # 理论上不会到这里（validate_health_database 仅在 env 开关放行时返回，上面已处理）
    info['bypassed_shared'] = True
    info['database'] = db_name
    return info
