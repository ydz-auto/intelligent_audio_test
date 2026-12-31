# -*- coding: utf-8 -*-
"""安全黑盒套件的目标栈护栏。

安全套件会创建/软删 qa_sec_ 账号、分组、用例，SEC-08 还会驱动 audio_service
在容器临时目录写文件；因此默认只允许对「隔离测试库栈」且在回环地址上运行：
1. SEC_GATEWAY / SEC_FRONTEND / SEC_AUTH_DIRECT 必须是本机回环地址
   （仅限回环地址：localhost / localhost.localdomain / 127.0.0.0/8 / ::1），
   否则需显式设置 SEC_ALLOW_NON_LOCAL_HOST=1；
2. /health 返回的 database 必须是 intelligent_audio_test_test（即
   ``python stack.py up --test-db`` 或 run_stack_iso 起的隔离栈），否则 fail。
   共享业务库（intelligent_audio_test）**永不豁免**（INT-246 红线）；
   SEC_ALLOW_SHARED_STACK 已废止，即使设置也不再放行共享库。
"""
from __future__ import annotations

import ipaddress
import os
from urllib.parse import urlsplit

ISOLATED_TEST_DB_NAME = 'intelligent_audio_test_test'

# 仅用于提示的已废止变量名（不再读取，共享库永不豁免）
ENV_ALLOW_SHARED_STACK = 'SEC_ALLOW_SHARED_STACK'
# 唯一的 host 放宽开关（远端*隔离*栈场景）：数据库隔离校验仍强制生效
ENV_ALLOW_NON_LOCAL_HOST = 'SEC_ALLOW_NON_LOCAL_HOST'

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
    """校验三个目标地址均为回环（或显式 SEC_ALLOW_NON_LOCAL_HOST=1）。"""
    env = os.environ if env is None else env
    if _env_flag(env, ENV_ALLOW_NON_LOCAL_HOST):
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
                f'{name} 必须指向回环地址（当前 {url!r}，仅允许 http/https），'
                f'拒绝向非本机目标发起写入型安全测试；如确需对非本机隔离栈运行，'
                f'请显式设置 {ENV_ALLOW_NON_LOCAL_HOST}=1（隔离库校验仍生效）')


def validate_health_database(health_payload, *, env=None) -> None:
    """校验 /health.database 为隔离测试库；否则 fail（共享库永不豁免）。"""
    # env 参数仅为调用方/单测兼容保留；任何开关都不能放行共享业务库（INT-246）。
    database = None
    if isinstance(health_payload, dict):
        database = health_payload.get('database')
    if database != ISOLATED_TEST_DB_NAME:
        raise StackGuardError(
            f'目标栈 /health database={database!r}，不是隔离测试库 '
            f'{ISOLATED_TEST_DB_NAME!r}；共享业务库永不豁免（INT-246 红线，'
            f'{ENV_ALLOW_SHARED_STACK} 已废止、不再放行共享库）。请先启动隔离栈：'
            f'python stack.py up --test-db --no-host 或 '
            f'python docker/run_stack_iso.py up --name qa-sec-iso --offset 2400 '
            f'--auth-mode dev；默认业务库主栈会写入/软删 qa_sec_ 账号/分组/用例，'
            f'SEC-08 还会在 audio_service 容器 /tmp 写文件')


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
        pytest.skip(f'本地/目标安全测试栈不可用：{exc}')
    except StackGuardError as exc:
        pytest.fail(str(exc))
    return stack_helpers
