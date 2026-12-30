# -*- coding: utf-8 -*-
"""运行配置、本地地址守卫与隔离测试库硬门禁。

硬门禁（对齐安全/性能套件口径）：
1. 地址守卫：E2E_BASE_URL / E2E_API_URL 的 host 仅允许
   localhost / 127.0.0.1 / ::1；
2. 隔离库门禁：GET /health 的 database 必须等于
   shared.constants.database.ISOLATED_TEST_DB_NAME（intelligent_audio_test_test）；
   共享业务库 intelligent_audio_test 禁止执行本套件（含写操作/故障注入）。
3. 仅显式设置 SEC_ALLOW_SHARED_STACK=1 可绕过以上两项（输出 [WARN][GATE]，
   风险由操作者承担）。

凭据只从环境变量或仓库既有种子口径读取，任何日志/产物/异常信息都不输出
明文密码与 Token。
"""
from __future__ import annotations

import json
import os
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

# tests/e2e/playwright/support/config.py -> 项目根 Intelligent-Audio-TEST
PROJECT_ROOT = Path(__file__).resolve().parents[4]
SUITE_ROOT = Path(__file__).resolve().parents[1]

# 默认账号名来自 docker/.env DEV_DEFAULT_USERNAME 种子口径；口令不内置明文，必须由环境变量提供
DEFAULT_USERNAME = 'admin'

ALLOWED_HOSTS = {'localhost', '127.0.0.1', '::1'}
ALLOW_SHARED_STACK_ENV = 'SEC_ALLOW_SHARED_STACK'

ISOLATED_DB_FALLBACK = 'intelligent_audio_test_test'
START_HINT = (
    'python docker/run_stack_iso.py up --name qa-e2e-iso --offset 2600 --auth-mode dev '
    '（或 python stack.py up --test-db）'
)


class GateError(RuntimeError):
    """隔离门禁拒绝执行（携带明确提示）。"""


def allow_shared_stack() -> bool:
    return os.environ.get(ALLOW_SHARED_STACK_ENV) == '1'


def isolated_db_name() -> str:
    """隔离测试库名：优先 shared.constants.database 常量，兜底同名字面量。"""
    try:
        from shared.constants.database import ISOLATED_TEST_DB_NAME
        return ISOLATED_TEST_DB_NAME
    except Exception:  # noqa: BLE001
        return ISOLATED_DB_FALLBACK


def _local_only(url: str, name: str) -> str:
    parsed = urlparse(url)
    host = (parsed.hostname or '').lower()
    if parsed.scheme not in ('http', 'https'):
        raise GateError(f'[GATE] 拒绝执行：{name} 协议不支持: {url!r}')
    if host in ALLOWED_HOSTS:
        return url.rstrip('/')
    if allow_shared_stack():
        print(f'[WARN][GATE] {name} 目标 {host} 非本机回环地址；已设置 '
              f'{ALLOW_SHARED_STACK_ENV}=1 强制绕过（高风险，风险由操作者承担）',
              flush=True)
        return url.rstrip('/')
    raise GateError(
        f'[GATE] 拒绝执行：{name} 目标地址 {url!r} 非本机回环地址'
        '（仅允许 localhost / 127.0.0.1 / ::1）。'
        f'本套件含写操作与故障注入，只允许隔离栈；请改用回环地址的隔离栈，'
        f'或显式设置 {ALLOW_SHARED_STACK_ENV}=1（高风险）。' + f' 先起隔离栈：{START_HINT}'
    )


def _fetch_health(url: str, label: str) -> dict:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    last_exc = None
    for attempt in range(3):
        try:
            with opener.open(url, timeout=8) as resp:
                status = resp.status
                body = json.loads(resp.read().decode('utf-8'))
            break
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt < 2:
                time.sleep(1.0)
    else:
        raise GateError(
            f'[GATE] 拒绝执行：{label} {url} 不可达'
            f'（{type(last_exc).__name__}: {str(last_exc)[:120]}）。请先起隔离栈：{START_HINT}'
        ) from last_exc
    if status != 200 or not isinstance(body, dict):
        raise GateError(
            f'[GATE] 拒绝执行：{label} {url} 返回异常（HTTP {status}）。'
            f'请先起隔离栈：{START_HINT}'
        )
    return body


def assert_isolated_stack(settings: 'Settings') -> dict:
    """启动前硬门禁：本地地址 + /health.database == 隔离测试库。

    同时校验 API 网关 /health（必达）；若前端 /health 也可达且报告了不同的
    database（环境变量错配：前端隔离、网关共享等），同样拒绝。
    仅显式 SEC_ALLOW_SHARED_STACK=1 可绕过（输出 WARN）。
    """
    isolated = isolated_db_name()
    api_health = _fetch_health(settings.api_url + '/health', 'E2E_API_URL')
    api_db = api_health.get('database')
    frontend_db = None
    try:
        fe_health = _fetch_health(settings.base_url + '/health', 'E2E_BASE_URL')
        frontend_db = fe_health.get('database')
    except GateError:
        # 前端 /health 不可达不在此处直接拒绝：后续浏览器用例会明确失败；
        # 仍以 API 网关 /health 为准（某些自定义前端可能未代理 /health）。
        frontend_db = None

    mismatch = (api_db != isolated) or (
        frontend_db is not None and frontend_db != isolated
    )
    if not mismatch:
        print(f'[GATE] 隔离栈校验通过：database={api_db!r}（{settings.api_url}）', flush=True)
        return {'api': api_health, 'frontend_database': frontend_db}

    db_desc = f'api={api_db!r}' + (
        f', frontend={frontend_db!r}' if frontend_db is not None else ''
    )
    if allow_shared_stack():
        print(f'[WARN][GATE] /health database={db_desc}（要求隔离库 {isolated!r}）；'
              f'已设置 {ALLOW_SHARED_STACK_ENV}=1 强制绕过，共享业务库上的写入/'
              '故障注入风险由操作者承担！', flush=True)
        return {'api': api_health, 'frontend_database': frontend_db}

    raise GateError(
        f'[GATE] 拒绝执行：/health 显示 {db_desc}，要求隔离测试库 {isolated!r}'
        '（共享业务库 intelligent_audio_test 禁止执行本套件：含 qa_e2e_ 前缀写入、'
        '任务/分组 CRUD 与 503 故障注入）。'
        f'请先起隔离栈并把 E2E_BASE_URL / E2E_API_URL 指向偏移端口：{START_HINT}；'
        f'仅显式设置 {ALLOW_SHARED_STACK_ENV}=1 可绕过（高风险）。'
    )


@dataclass
class Settings:
    base_url: str
    api_url: str
    username: str
    password: str = field(repr=False)
    headless: bool
    run_id: str
    artifact_root: Path
    default_timeout_ms: int = 30000
    nav_timeout_ms: int = 60000

    @property
    def data_prefix(self) -> str:
        return f'qa_e2e_{self.run_id}'

    def artifact_dir(self, test_name: str) -> Path:
        safe = ''.join(c if (c.isalnum() or c in '-_.') else '_' for c in test_name)[:120]
        return self.artifact_root / safe


def load_settings() -> Settings:
    base_url = _local_only(
        os.environ.get('E2E_BASE_URL', 'http://localhost:15173'), 'E2E_BASE_URL')
    api_url = _local_only(
        os.environ.get('E2E_API_URL', 'http://localhost:15000'), 'E2E_API_URL')
    username = (
        os.environ.get('E2E_USERNAME')
        or os.environ.get('UI_TEST_USERNAME')
        or DEFAULT_USERNAME
    )
    # 口令仅从环境变量读取（套件不内置明文密码）；不写进任何日志/产物。
    password = (
        os.environ.get('E2E_PASSWORD')
        or os.environ.get('UI_TEST_PASSWORD')
        or ''
    )
    if not password:
        raise GateError(
            '[GATE] 拒绝执行：未设置 E2E_PASSWORD（或 UI_TEST_PASSWORD）。'
            '请使用隔离栈 dev 种子账号口令（对应平台 DEV_DEFAULT_PASSWORD 种子），'
            '套件不内置任何明文口令。'
        )
    headless = os.environ.get('E2E_HEADED', '') not in ('1', 'true', 'yes')
    run_id = os.environ.get('E2E_RUN_ID') or (
        time.strftime('%Y%m%d%H%M%S') + f'-{os.getpid()}'
    )
    art_env = os.environ.get('E2E_ARTIFACT_DIR')
    artifact_root = (
        Path(art_env) if art_env
        else SUITE_ROOT / 'artifacts' / f'run_{run_id}'
    )
    return Settings(
        base_url=base_url,
        api_url=api_url,
        username=username,
        password=password,
        headless=headless,
        run_id=run_id,
        artifact_root=artifact_root,
    )
