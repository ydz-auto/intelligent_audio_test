# -*- coding: utf-8 -*-
"""安全黑盒套件的目标栈护栏。

安全套件会创建/软删 qa_sec_ 账号、分组、用例，SEC-08 还会驱动 audio_service
在容器临时目录写文件；因此默认只允许对「隔离测试库栈」且在回环地址上运行：
1. SEC_GATEWAY / SEC_FRONTEND / SEC_AUTH_DIRECT 必须是回环地址
   （localhost / 127.0.0.0/8 / ::1），否则需显式设置 SEC_ALLOW_NON_LOOPBACK=1；
2. /health 返回的 database 必须是 intelligent_audio_test_test（即
   ``python stack.py up --test-db`` 起的隔离栈），否则 fail；除非显式设置
   SEC_ALLOW_SHARED_STACK=1（危险：会写入共享业务库）。
"""
from __future__ import annotations

import ipaddress
import os
from urllib.parse import urlsplit

ISOLATED_TEST_DB_NAME = 'intelligent_audio_test_test'

ENV_ALLOW_SHARED_STACK = 'SEC_ALLOW_SHARED_STACK'
ENV_ALLOW_NON_LOOPBACK = 'SEC_ALLOW_NON_LOOPBACK'

_TRUE_VALUES = ('1', 'true', 'yes', 'on')
_LOOPBACK_HOSTNAMES = frozenset({
    'localhost', 'localhost.localdomain', '127.0.0.1', '::1',
})


class StackGuardError(RuntimeError):
    """目标栈不满足安全隔离要求（调用方应 fail，禁止继续写数据）。"""


class StackUnavailableError(RuntimeError):
    """目标栈不可用（调用方应 skip）。"""


def _env_flag(env, key: str) -> bool:
    return (env.get(key) or '').strip().lower() in _TRUE_VALUES


def is_loopback_url(url: str) -> bool:
    """URL 是否为 http/https 且主机名为回环地址。"""
    if not isinstance(url, str) or not url.strip():
        return False
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return False
    if (parts.scheme or '').lower() not in ('http', 'https'):
        return False
    host = (parts.hostname or '').strip().rstrip('.').lower()
    if not host:
        return False
    if host in _LOOPBACK_HOSTNAMES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def validate_target_urls(gateway_url, frontend_url, auth_direct_url=None,
                         *, env=None) -> None:
    """校验三个目标地址均为回环（或显式 SEC_ALLOW_NON_LOOPBACK=1）。"""
    env = os.environ if env is None else env
    if _env_flag(env, ENV_ALLOW_NON_LOOPBACK):
        return
    targets = [
        ('SEC_GATEWAY', gateway_url),
        ('SEC_FRONTEND', frontend_url),
    ]
    if auth_direct_url is not None:
        targets.append(('SEC_AUTH_DIRECT', auth_direct_url))
    for name, url in targets:
        if not is_loopback_url(url):
            raise StackGuardError(
                f'{name} 必须指向回环地址（当前 {url!r}），拒绝向非回环目标'
                f'发起写入型安全测试；如确需对非回环隔离栈运行，请显式设置 '
                f'{ENV_ALLOW_NON_LOOPBACK}=1')


def validate_health_database(health_payload, *, env=None) -> None:
    """校验 /health.database 为隔离测试库；否则 fail（可显式豁免）。"""
    env = os.environ if env is None else env
    if _env_flag(env, ENV_ALLOW_SHARED_STACK):
        return
    database = None
    if isinstance(health_payload, dict):
        database = health_payload.get('database')
    if database != ISOLATED_TEST_DB_NAME:
        raise StackGuardError(
            f'目标栈 /health database={database!r}，不是隔离测试库 '
            f'{ISOLATED_TEST_DB_NAME!r}；请先执行 '
            f'python stack.py up --test-db --no-host 启动隔离栈。默认业务库'
            f'主栈会写入并软删 qa_sec_ 账号/分组/用例，SEC-08 还会在 '
            f'audio_service 容器 /tmp 写文件；如确需对共享栈运行，必须显式设置 '
            f'{ENV_ALLOW_SHARED_STACK}=1')


def validate_stack_health(stack_helpers, *, env=None) -> None:
    """完整护栏：先校验目标地址（不触网），再探测 /health 并校验 database。"""
    env = os.environ if env is None else env
    validate_target_urls(
        getattr(stack_helpers, 'GATEWAY', None),
        getattr(stack_helpers, 'FRONTEND', None),
        getattr(stack_helpers, 'AUTH_DIRECT', None),
        env=env,
    )
    health_payload = stack_helpers.health_doc()
    if not isinstance(health_payload, dict) or not health_payload:
        raise StackUnavailableError(
            f'本地测试栈 {getattr(stack_helpers, "GATEWAY", "?")} 不可用')
    validate_health_database(health_payload, env=env)


def guarded_stack(stack_helpers, *, env=None):
    """conftest ``stack`` fixture 的统一入口：guard 失败即 pytest.fail。"""
    import pytest

    try:
        validate_stack_health(stack_helpers, env=env)
    except StackUnavailableError as exc:
        pytest.skip(str(exc))
    except StackGuardError as exc:
        pytest.fail(str(exc))
    return stack_helpers
