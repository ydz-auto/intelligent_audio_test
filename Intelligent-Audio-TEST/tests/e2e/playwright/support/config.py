# -*- coding: utf-8 -*-
"""运行配置、本地地址守卫与隔离测试库硬门禁（复用 tests/security/stack_guard.py 新口径）。

硬门禁（对齐安全/性能套件统一口径 e11c9c481 / tests/security/stack_guard.py）：
1. 地址守卫：E2E_BASE_URL / E2E_API_URL 默认仅限回环地址
   （is_loopback_url：localhost / localhost.localdomain / 127.0.0.0/8 / ::1）；
   仅显式设置
   ``SEC_ALLOW_NON_LOCAL_HOST``（1/true/yes/on）可放宽 host 校验。
   旧 ``SEC_ALLOW_NON_LOOPBACK`` 已失效、旧 ``SEC_ALLOW_SHARED_STACK`` 已废止。
2. 隔离库门禁：GET /health 的 database 必须等于
   ``shared.constants.database.ISOLATED_TEST_DB_NAME``（intelligent_audio_test_test）；
   共享业务库 intelligent_audio_test **永不豁免**（即使设置 SEC_ALLOW_SHARED_STACK=1
   也拒绝并打印已废止告警）。默认 fail-closed。
3. 环境开关只对 host 放宽生效；数据库隔离校验始终强制。

凭据只从环境变量读取，任何日志/产物/异常信息都不输出明文密码与 Token。
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

# tests/e2e/playwright/support/config.py -> 项目根 Intelligent-Audio-TEST
PROJECT_ROOT = Path(__file__).resolve().parents[4]
SUITE_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# 复用安全套件统一护栏（tests/security/stack_guard.py）：回环判定 / env flag /
# 隔离库拒绝语义（共享库永不豁免）全部以它为准，避免两套口径漂移。
from tests.security import stack_guard as _sec_guard  # noqa: E402

# 默认账号名来自 docker/.env DEV_DEFAULT_USERNAME 种子口径；口令不内置明文，必须由环境变量提供
DEFAULT_USERNAME = 'admin'

ISOLATED_DB_FALLBACK = _sec_guard.ISOLATED_TEST_DB_NAME
# 唯一的 host 放宽开关（仅放宽 host；数据库隔离校验仍强制）
ALLOW_NON_LOCAL_HOST_ENV = _sec_guard.ENV_ALLOW_NON_LOCAL_HOST
# 已废止变量（仅检测并告警，不再读取放行）
DEPRECATED_SHARED_STACK_ENV = _sec_guard.ENV_ALLOW_SHARED_STACK
DEPRECATED_NON_LOOPBACK_ENV = 'SEC_ALLOW_NON_LOOPBACK'
START_HINT = (
    'python docker/run_stack_iso.py up --name qa-e2e-iso --offset 2600 --auth-mode dev '
    '（或 python stack.py up --test-db）'
)

_WARNED_ENV: set[str] = set()


class GateError(RuntimeError):
    """隔离门禁拒绝执行（携带明确提示）。"""


def allow_non_local_host() -> bool:
    """host 放宽开关（1/true/yes/on，大小写不敏感，fail-closed；复用安全套件 _env_flag）。"""
    return _sec_guard._env_flag(os.environ, ALLOW_NON_LOCAL_HOST_ENV)


def _warn_env_once(key: str, message: str) -> None:
    if key in _WARNED_ENV:
        return
    _WARNED_ENV.add(key)
    print(message, flush=True)


def _warn_deprecated_env() -> None:
    """对已废止/已失效变量仅输出告警，绝不放行（共享库永不豁免 / 旧 host 开关无效）。"""
    if _sec_guard._env_flag(os.environ, DEPRECATED_SHARED_STACK_ENV):
        _warn_env_once(
            'shared-stack',
            f'[WARN][GATE] {DEPRECATED_SHARED_STACK_ENV} 已废止：共享业务库永不豁免，'
            '该变量不会放行共享库（仍将拒绝执行）。',
        )
    if _sec_guard._env_flag(os.environ, DEPRECATED_NON_LOOPBACK_ENV):
        _warn_env_once(
            'non-loopback',
            f'[WARN][GATE] {DEPRECATED_NON_LOOPBACK_ENV} 已失效：不再放宽 host 校验；'
            f'如需访问非本机隔离栈请使用 {ALLOW_NON_LOCAL_HOST_ENV}=1'
            '（仅放宽 host，共享业务库仍拒绝）。',
        )


def isolated_db_name() -> str:
    """隔离测试库名：优先 shared.constants.database 常量，兜底安全套件常量。"""
    try:
        from shared.constants.database import ISOLATED_TEST_DB_NAME
        return ISOLATED_TEST_DB_NAME
    except Exception:  # noqa: BLE001
        return ISOLATED_DB_FALLBACK


def _local_only(url: str, name: str) -> str:
    """地址守卫：默认仅回环；仅 SEC_ALLOW_NON_LOCAL_HOST 可放宽 host（数据库仍强制隔离）。"""
    parsed = urlparse(url)
    if parsed.scheme not in ('http', 'https'):
        raise GateError(f'[GATE] 拒绝执行：{name} 协议不支持: {url!r}')
    if _sec_guard.is_loopback_url(url):
        return url.rstrip('/')
    if allow_non_local_host():
        print(
            f'[WARN][GATE] {name} 目标 {url} 非本机回环地址；已通过 '
            f'{ALLOW_NON_LOCAL_HOST_ENV} 仅放宽 host 校验（数据库仍必须为隔离测试库，'
            '共享业务库永不豁免），风险由操作者承担！',
            flush=True,
        )
        return url.rstrip('/')
    raise GateError(
        f'[GATE] 拒绝执行：{name} 目标地址 {url!r} 非回环地址（仅限回环地址：'
        'localhost / localhost.localdomain / 127.0.0.0/8 / ::1，'
        '口径同 tests/security/stack_guard.py）。'
        f'本套件含写操作与故障注入，请改用回环地址的隔离栈，或显式设置 '
        f'{ALLOW_NON_LOCAL_HOST_ENV}=1（仅放宽 host，隔离库校验仍生效；'
        f'{DEPRECATED_SHARED_STACK_ENV} 已废止、{DEPRECATED_NON_LOOPBACK_ENV} 已失效）。'
        f'先起隔离栈：{START_HINT}'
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


def _validate_health_db(payload: dict, label: str) -> None:
    """复用安全套件 validate_health_database：共享库永不豁免（任何 env 开关都不放行）。"""
    try:
        _sec_guard.validate_health_database(payload if isinstance(payload, dict) else {},
                                            env=os.environ)
    except _sec_guard.StackGuardError as exc:
        raise GateError(
            f'[GATE] 拒绝执行：{label} /health {exc}；请先起隔离栈并把 E2E_BASE_URL / '
            f'E2E_API_URL 指向偏移端口：{START_HINT}；共享业务库永不豁免'
            f'（{DEPRECATED_SHARED_STACK_ENV} 已废止）；非本机目标需显式设置 '
            f'{ALLOW_NON_LOCAL_HOST_ENV}=1（仅放宽 host）。'
        ) from exc


def assert_isolated_stack(settings: 'Settings') -> dict:
    """启动前硬门禁：回环地址（或显式 non-local host 开关）+ /health.database==隔离库。

    同时校验 API 网关 /health（必达）与前端 /health（若可达）。
    共享业务库永不豁免；SEC_ALLOW_SHARED_STACK=1 仅告警、仍拒绝。
    """
    _warn_deprecated_env()
    isolated = isolated_db_name()
    api_health = _fetch_health(settings.api_url + '/health', 'E2E_API_URL')
    _validate_health_db(api_health, 'E2E_API_URL')

    frontend_db = None
    try:
        fe_health = _fetch_health(settings.base_url + '/health', 'E2E_BASE_URL')
        frontend_db = fe_health.get('database')
    except GateError:
        # 前端 /health 不可达不在此处直接拒绝：后续浏览器用例会明确失败；
        # 仍以 API 网关 /health 为准（某些自定义前端可能未代理 /health）。
        fe_health = None
    if fe_health is not None:
        _validate_health_db(fe_health, 'E2E_BASE_URL')

    print(f'[GATE] 隔离栈校验通过：database={isolated!r}（{settings.api_url}）', flush=True)
    return {
        'api': api_health,
        'frontend_database': frontend_db,
        'bypassed_non_local_host': allow_non_local_host(),
    }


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
    _warn_deprecated_env()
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
