# -*- coding: utf-8 -*-
"""INT-453 启动守卫共享实现（测试/业务库隔离，INT-246 同语义）。

旧 run_all.py 的启动守卫只覆盖宿主全栈；现启动链拆为 stack.py（compose + 宿主）、
docker/run_stack.py（compose-only）与 host_onestart.py（宿主三件套 + 隧道）。
本模块提供统一的目标库解析与拒绝逻辑，避免三处各写一套：
- 目标库为共享业务库 ``intelligent_audio_test`` 且未显式 --test-db /
  --allow-shared-db（或等价环境变量 / 目标库指向隔离库）时拒绝启动；
- --test-db（等价 IAT_TEST_DB=1）切隔离测试库 ``intelligent_audio_test_test``；
- --allow-shared-db（等价 IAT_ALLOW_SHARED_DB=1）是 INT-1190 真实库栈的唯一显式例外；
- 非 Postgres（sqlite）、空目标与其他非共享库名不受影响。

本模块只依赖 shared.constants.database，不读环境副作用（除调用方显式传入的
environ / 配置文件字典 / remote_values），可被 CLI、脚本与单测安全导入。
"""
from __future__ import annotations

import os
from pathlib import Path

from shared.constants.database import (
    ISOLATED_TEST_DB_NAME,
    SHARED_BUSINESS_DB_NAME,
    database_name_of,
)

# 与 --test-db / --allow-shared-db 等价的进程环境变量（纳入 session / CI 口径）。
TEST_DB_ENV = 'IAT_TEST_DB'
ALLOW_SHARED_DB_ENV = 'IAT_ALLOW_SHARED_DB'
_TRUE_FLAGS = {'1', 'true', 'yes', 'on'}
_FALSE_FLAGS = {'0', 'false', 'no', 'off'}



def explicit_flag(raw):
    """解析显式布尔开关：未配置/空串返回 None；true/false 返回 bool；非法值返回 None。"""
    value = str(raw or '').strip().lower()
    if not value:
        return None
    if value in _TRUE_FLAGS:
        return True
    if value in _FALSE_FLAGS:
        return False
    return None


def env_flag(raw) -> bool:
    """布尔环境变量：1/true/yes/on 为真（大小写不敏感），其余为假。"""
    return explicit_flag(raw) is True


def read_dotenv_values(path) -> dict[str, str]:
    """读取单个 .env 文件（缺失/不可读返回空）；不修改进程环境。"""
    file_path = Path(path)
    if not file_path.is_file():
        return {}
    try:
        from dotenv import dotenv_values
        return {k: v for k, v in dotenv_values(file_path).items() if v is not None}
    except ImportError:
        pass
    except OSError:
        return {}
    values: dict[str, str] = {}
    try:
        text = file_path.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return values
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, _, value = line.partition('=')
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def test_db_requested(cli_value: bool, environ=None) -> bool:
    """--test-db 或等价环境变量 IAT_TEST_DB=1。"""
    env = os.environ if environ is None else environ
    return bool(cli_value) or env_flag(env.get(TEST_DB_ENV))


def allow_shared_requested(cli_value: bool, environ=None, remote_values=None) -> bool:
    """是否显式放行共享业务库（--allow-shared-db / IAT_ALLOW_SHARED_DB）。

    优先级：CLI ``cli_value=True`` > 进程环境 IAT_ALLOW_SHARED_DB > ``remote_values``
    （执行机/宿主链的 logs/host_services/remote.env）。进程环境显式写 0/false 会覆盖
    remote.env 的 1，便于临时禁用；空串/未设置才回落到 remote.env。
    """
    if bool(cli_value):
        return True
    env = os.environ if environ is None else environ
    explicit = explicit_flag(env.get(ALLOW_SHARED_DB_ENV))
    if explicit is not None:
        return explicit
    remote = explicit_flag((remote_values or {}).get(ALLOW_SHARED_DB_ENV))
    return bool(remote)


def with_database_name(url: str, db_name: str) -> str:
    """把 Postgres URL 的库名替换为 db_name（保留协议/driver、凭据、主机端口与 query）。"""
    from urllib.parse import urlsplit, urlunsplit
    parts = urlsplit(url)
    scheme = parts.scheme.split('+', 1)[0].lower()
    if scheme not in ('postgresql', 'postgres'):
        raise ValueError(f'非 Postgres URL，无法替换库名: {url!r}')
    return urlunsplit((parts.scheme, parts.netloc, '/' + db_name,
                       parts.query, parts.fragment))


def resolve_startup_db_names(*, test_db: bool = False, compose: bool = True,
                             host: bool = True, environ=None, root_env=None,
                             docker_env=None, remote_values=None,
                             default_db: str = SHARED_BUSINESS_DB_NAME,
                             env_database_url: bool = True) -> list[str]:
    """解析本次启动实际会连接的库名（compose / 宿主服务两条链分别取）。

    - compose：进程环境 POSTGRES_DB（--test-db 时置隔离库）> docker/.env >
      仓库根 .env > 默认共享库；
    - 宿主服务：进程环境 POSTGRES_DB（--test-db 时置隔离库）> 仓库根 .env >
      默认共享库；remote_values（remote.env）的 DATABASE_URL 若给出则覆盖宿主目标库；
    - ``env_database_url=True`` 时（stack.py 会把它同步回 POSTGRES_DB），进程环境
      显式 DATABASE_URL（Postgres）在 POSTGRES_DB 未设时作为目标库；
      run_stack/host_onestart 实际不据此连库，传 False 以免误放行。
    """
    env = os.environ if environ is None else environ
    root = root_env or {}
    docker = docker_env or {}
    remote = remote_values or {}
    default = default_db or SHARED_BUSINESS_DB_NAME

    if test_db or env_flag(env.get(TEST_DB_ENV)):
        env_db = ISOLATED_TEST_DB_NAME
    else:
        env_db = str(env.get('POSTGRES_DB') or '').strip()
        if not env_db and env_database_url:
            env_url = str(env.get('DATABASE_URL') or '').strip()
            if env_url:
                env_db = database_name_of(env_url) or ''
    root_db = str((root or {}).get('POSTGRES_DB') or '').strip()
    docker_db = str((docker or {}).get('POSTGRES_DB') or '').strip()

    names: list[str] = []
    if compose:
        names.append(env_db or docker_db or root_db or default)
    if host:
        host_db = env_db or root_db or default
        remote_url = str((remote or {}).get('DATABASE_URL') or '').strip()
        if remote_url:
            host_db = database_name_of(remote_url) or ''
        names.append(host_db)
    result: list[str] = []
    for name in names:
        if name and name not in result:
            result.append(name)
    return result


def assert_not_shared_db(database_names, allow_shared_db: bool = False, *,
                         printer=print, environ=None, remote_values=None) -> None:
    """INT-453：拒绝无 --test-db / --allow-shared-db 直连共享业务库。

    目标库指向共享业务库 ``intelligent_audio_test`` 且未显式 --test-db
    （或等价 IAT_TEST_DB / POSTGRES_DB=隔离库）时抛 RuntimeError；隔离测试库
    ``intelligent_audio_test_test``、非 Postgres（sqlite）与其它非共享库名不受影响。
    --allow-shared-db（或 IAT_ALLOW_SHARED_DB=1，进程环境优先于 remote_values）为
    INT-1190 真实库栈唯一例外。
    """
    if database_names is None:
        database_names = []
    elif isinstance(database_names, str):
        database_names = [database_names]
    names = [str(name).strip() for name in database_names if str(name or '').strip()]
    shared = [name for name in names if name == SHARED_BUSINESS_DB_NAME]
    allow = allow_shared_requested(
        allow_shared_db, environ=environ, remote_values=remote_values)
    if shared and not allow:
        raise RuntimeError(
            "INT-453 启动守卫：当前启动目标数据库（POSTGRES_DB/DATABASE_URL）"
            f"指向共享业务库 '{SHARED_BUSINESS_DB_NAME}' 且未显式 --test-db / "
            "--allow-shared-db，拒绝启动（零进程零写入）。共享业务库只允许负责人"
            "手动操作、冒烟只读探测与真实库栈（--allow-shared-db，INT-1190）；"
            f"请带 --test-db 起栈（自动切隔离测试库 {ISOLATED_TEST_DB_NAME}），"
            f"或指定测试库（POSTGRES_DB={ISOLATED_TEST_DB_NAME}）。")
    if shared:
        printer(
            f"[GUARD] INT-453 守卫已显式放行直连共享业务库 '{SHARED_BUSINESS_DB_NAME}'"
            "（--allow-shared-db / IAT_ALLOW_SHARED_DB，INT-1190 真实库栈专用；"
            "仅走查/设计/页面实测）。")


__all__ = [
    'ALLOW_SHARED_DB_ENV', 'TEST_DB_ENV',
    'allow_shared_requested', 'assert_not_shared_db', 'database_name_of',
    'env_flag', 'explicit_flag', 'read_dotenv_values', 'resolve_startup_db_names',
    'test_db_requested', 'with_database_name',
    'ISOLATED_TEST_DB_NAME', 'SHARED_BUSINESS_DB_NAME',
]
