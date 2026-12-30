# -*- coding: utf-8 -*-
"""性能/韧性/金丝雀脚本共用的隔离硬门禁。

口径与安全套件 ``tests/security/stack_guard.py`` 对齐（该文件目前在安全分支，本分支
暂无；先抽到 tests/perf 下公共模块，后续合并时可直接复用/合并为同一实现）：
  - 非回环地址：默认拒绝；仅 ``SEC_ALLOW_NON_LOOPBACK`` 显式放行；
  - 共享业务库（/health.database != 隔离测试库）：默认拒绝；仅
    ``SEC_ALLOW_SHARED_STACK`` 显式放行；
  - 两个环境变量均接受 1/true/yes/on（大小写不敏感），其余值视为未设置（fail-closed）。

用法::

    from stack_guard import assert_isolated_stack, assert_loopback
    info = assert_isolated_stack('http://127.0.0.1:7800', 'API 网关')
"""
import json
import os
import urllib.request
from urllib.parse import urlparse

LOOPBACK_HOSTS = {'localhost', '127.0.0.1', '::1'}
ALLOW_SHARED_STACK_ENV = 'SEC_ALLOW_SHARED_STACK'
ALLOW_NON_LOOPBACK_ENV = 'SEC_ALLOW_NON_LOOPBACK'
_TRUTHY = {'1', 'true', 'yes', 'on'}

_ISOLATE_HINT = (
    '`python docker/run_stack_iso.py up --name qa-perf-iso --offset 2800 --auth-mode dev` '
    '或 `python stack.py up --test-db`'
)


def env_flag(name: str) -> bool:
    """环境变量开关取值口径：1/true/yes/on（忽略大小写与首尾空白）。"""
    return os.environ.get(name, '').strip().lower() in _TRUTHY


def isolated_db_name() -> str:
    try:
        from shared.constants.database import ISOLATED_TEST_DB_NAME
        return ISOLATED_TEST_DB_NAME
    except Exception:  # noqa: BLE001
        return 'intelligent_audio_test_test'


def assert_loopback(url: str, label: str, allow_non_loopback: bool = False) -> bool:
    """校验 URL host 为回环；返回是否通过显式放行绕过了非回环校验。"""
    host = (urlparse(url).hostname or '').lower()
    if host in LOOPBACK_HOSTS:
        return False
    if allow_non_loopback or env_flag(ALLOW_NON_LOOPBACK_ENV):
        source = '调用方显式允许' if allow_non_loopback else f'环境变量 {ALLOW_NON_LOOPBACK_ENV}'
        print(f'[WARN][GATE] {label} 目标 {host} 非回环地址；已通过{source}放行，'
              '风险由操作者承担！', flush=True)
        return True
    raise SystemExit(
        f'[GATE] 拒绝执行：{label} 目标地址 {url} 非本机回环地址（仅允许 '
        f'localhost/127.0.0.1/::1）。如确需访问非回环目标，请显式设置 '
        f'{ALLOW_NON_LOOPBACK_ENV}=1（高风险；生产金丝雀还需地址与书面授权）。')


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
              f'已通过{source}放行，共享业务库上的压测/探测风险由操作者承担！', flush=True)
        info['bypassed_shared'] = True
        return info
    raise SystemExit(
        f'[GATE] 拒绝执行：{label} /health 显示 database={db_name!r}，要求隔离测试库 '
        f'{isolated!r}（共享业务库 intelligent_audio_test 禁止压测/写入/故障注入）。'
        f'请先起隔离栈：{_ISOLATE_HINT}；仅显式设置 {ALLOW_SHARED_STACK_ENV}=1 可绕过（高风险）；'
        f'非回环目标需显式设置 {ALLOW_NON_LOOPBACK_ENV}=1。')
