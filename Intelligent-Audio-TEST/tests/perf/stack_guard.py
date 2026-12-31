# -*- coding: utf-8 -*-
"""性能/韧性/金丝雀脚本共用的隔离硬门禁。

已收敛复用安全套件 ``tests/security/stack_guard.py``（新口径 e11c9c481）：
  - 共享业务库**永不豁免**：``/health.database`` 必须等于 ``ISOLATED_TEST_DB_NAME``；
    ``SEC_ALLOW_SHARED_STACK`` 已废止、不再读取（即使设置也不放行共享库）；
  - host 放宽只走 ``ENV_ALLOW_NON_LOCAL_HOST``（``SEC_ALLOW_NON_LOCAL_HOST``），
    且仅放宽 host 校验，数据库隔离校验仍强制生效；
  - 环境开关取值 ``_env_flag``（1/true/yes/on，大小写不敏感，fail-closed）；
  - 回环判定复用 ``is_loopback_url``（仅限回环地址：localhost /
    localhost.localdomain / 127.0.0.0/8 / ::1），
    数据库拒绝复用 ``validate_health_database``（共享库永不豁免）。

本模块只保留性能/韧性/金丝雀脚本所需的两点封装：``/health`` 探测重试，以及
``allow_non_local_host`` 调用方开关（供 canary --allow-remote）与 ``[WARN][GATE]``
风险告警。默认 fail-closed。

用法::

    from stack_guard import assert_isolated_stack, assert_loopback
    info = assert_isolated_stack('http://127.0.0.1:7800', 'API 网关')
"""
import json
import os
import urllib.request

from tests.security import stack_guard as _security_guard

#: 已废止（仅用于检测并提示，不再读取放行共享库）
DEPRECATED_SHARED_STACK_ENV = _security_guard.ENV_ALLOW_SHARED_STACK
#: 唯一的 host 放宽开关（远端*隔离*栈场景；数据库隔离校验仍强制）
ALLOW_NON_LOCAL_HOST_ENV = _security_guard.ENV_ALLOW_NON_LOCAL_HOST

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


def assert_loopback(url: str, label: str, allow_non_local_host: bool = False) -> bool:
    """校验 URL 为本机回环（复用安全套件 is_loopback_url）；返回是否显式放宽 host。

    回环口径以 ``tests/security/stack_guard.py::is_loopback_url`` 为准：仅限回环地址
    （localhost / localhost.localdomain / 127.0.0.0/8 / ::1）。
    """
    if _security_guard.is_loopback_url(url):
        return False
    if allow_non_local_host or env_flag(ALLOW_NON_LOCAL_HOST_ENV):
        source = ('调用方显式允许（--allow-remote）' if allow_non_local_host
                  else f'环境变量 {ALLOW_NON_LOCAL_HOST_ENV}')
        print(f'[WARN][GATE] {label} 目标 {url} 非本机回环地址；已通过 {source} 仅放宽 '
              'host 校验（数据库仍必须为隔离测试库，共享业务库永不豁免），风险由操作者承担！',
              flush=True)
        return True
    raise SystemExit(
        f'[GATE] 拒绝执行：{label} 目标地址 {url} 非回环地址（仅限回环地址：'
        f'localhost / localhost.localdomain / 127.0.0.0/8 / ::1，'
        f'口径同 tests/security/stack_guard.py）。'
        f'如确需访问非本机隔离栈，请显式设置 {ALLOW_NON_LOCAL_HOST_ENV}=1'
        '（仅放宽 host，隔离库校验仍生效；生产金丝雀还需地址与书面授权）。')


def assert_isolated_stack(base_url: str, label: str = '目标栈',
                          allow_non_local_host: bool = False,
                          health_timeout: float = 12.0,
                          health_retries: int = 2) -> dict:
    """启动前硬门禁：host 默认仅限回环地址（localhost / localhost.localdomain /
    127.0.0.0/8 / ::1），且 /health.database == 隔离测试库。

    共享业务库永不豁免（无 allow_shared 参数；SEC_ALLOW_SHARED_STACK 已废止不读取）。
    返回 ``{'database': ..., 'bypassed_non_local_host': bool}``。host 被显式放宽时
    输出 ``[WARN][GATE]``；数据库不是隔离测试库时一律拒绝（fail-closed）。
    """
    bypassed_non_local_host = assert_loopback(
        base_url, label, allow_non_local_host=allow_non_local_host)
    if env_flag(DEPRECATED_SHARED_STACK_ENV):
        print(f'[WARN][GATE] {DEPRECATED_SHARED_STACK_ENV} 已废止：共享业务库永不豁免，'
              '该变量不会放行共享库。', flush=True)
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
            'bypassed_non_local_host': bypassed_non_local_host}
    if status == 200 and db_name == isolated:
        return info
    if status != 200:
        raise SystemExit(
            f'[GATE] 拒绝执行：{label} {health_url} HTTP {status}（database={db_name!r}），'
            f'要求隔离测试库 {isolated!r}。请先起隔离栈：{_ISOLATE_HINT}。')
    # 复用安全套件的共享库拒绝语义与文案（共享业务库永不豁免）
    try:
        _security_guard.validate_health_database(body if isinstance(body, dict) else {})
    except _security_guard.StackGuardError as exc:
        raise SystemExit(
            f'[GATE] 拒绝执行：{label} {exc}；请先起隔离栈：{_ISOLATE_HINT}；'
            f'共享业务库永不豁免（{DEPRECATED_SHARED_STACK_ENV} 已废止）；'
            f'非本机目标需显式设置 {ALLOW_NON_LOCAL_HOST_ENV}=1（仅放宽 host）。')
    # 理论上不会到这里（validate_health_database 对非隔离库必然抛出）
    raise SystemExit(
        f'[GATE] 拒绝执行：{label} /health 显示 database={db_name!r}，要求隔离测试库 '
        f'{isolated!r}；请先起隔离栈：{_ISOLATE_HINT}。')
