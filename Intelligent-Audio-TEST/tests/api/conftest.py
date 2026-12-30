# -*- coding: utf-8 -*-
"""API 接口测试 fixtures: httpx 客户端、样例音频文件、统一标注 rounds 配置。

样例音频：优先使用 doc/voice_llm/样例/ 下已有的 3 个 WAV；缺失时在会话级
tmp 目录用代码生成合法 WAV（不依赖未入库素材），统一标注仍读仓库内已跟踪的
样例.json。后端未运行时自动 skip 全部 API 测试。
"""
import array
import hashlib
import json
import math
import os
import wave

import httpx
import pytest

# ── 路径常量 ──────────────────────────────────────────────
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SAMPLE_DIR = os.path.join(PROJECT_ROOT, 'doc', 'voice_llm', '样例')
# INT-102 验收发现：本机 httpx 走 localhost（解析出 ::1）偶发 30s+ 读超时，
# 127.0.0.1 直连稳定；服务端 uvicorn 绑 0.0.0.0（仅 IPv4），::1 必属误连。
API_BASE = os.environ.get('API_BASE_URL', 'http://127.0.0.1:5000/api/v1')
HEALTH_URL = os.environ.get('HEALTH_URL', 'http://127.0.0.1:5000/health')

# 样例音频文件（3 轮，每轮一个 WAV）
SAMPLE_AUDIO_FILES = ['2026144010.wav', '2026144019.wav', '2026144026.wav']


# ── 后端健康检查 ──────────────────────────────────────────
# 平台版本标记：优先取代码当前平台版本（BaseConfig.PLATFORM_VERSION）；同端口可能被
# 其它版本进程占用，据此区分避免跨版本误连假失败。
_DEFAULT_PLATFORM_VERSION = 'V10.11.2'


def _platform_version() -> str:
    version = ''
    try:
        from shared.infrastructure.config import BaseConfig
        version = (BaseConfig.PLATFORM_VERSION or '').strip()
    except Exception:  # noqa: BLE001 - 单测环境未配置 OSS/DB 时回落默认版本
        pass
    return (version
            or os.environ.get('PLATFORM_VERSION', '').strip()
            or _DEFAULT_PLATFORM_VERSION)


_PLATFORM_MARKER = _platform_version()


def _backend_alive() -> bool:
    try:
        # trust_env=False: 忽略系统代理（Windows 注册表代理会劫持 localhost 请求）
        r = httpx.get(HEALTH_URL, timeout=3, trust_env=False)
        if r.status_code != 200:
            return False
        body = r.json() if r.headers.get('content-type', '').startswith('application/json') else {}
        return body.get('version') == _PLATFORM_MARKER
    except Exception:
        return False


@pytest.fixture(scope='session', autouse=True)
def _live_stack_gate():
    """实机栈用例默认退出回归（INT-163 隔离规范）。

    本目录全部用例直击运行中的实机栈：栈在跑时它们被偶然纳入
    并行回归，与栈的既有业务数据/其它在途验收互相污染，产生大批非确定性
    失败（INT-163 当轮 60+ 假失败）；栈不在跑时又整体 skip——同一命令两
    种结果，回归口径不稳。故默认一律 skip，实机验收显式
    `RUN_LIVE_STACK=1` 纳入（届时仍受 require_backend 版本标记约束）。

    INT-246 测试/业务库隔离门禁：RUN_LIVE_STACK=1 时栈必须已切隔离测试库
    （/health 的 database == intelligent_audio_test_test）。指向共享业务库
    的栈一律 fail（写入型用例会把验收数据写进负责人业务库——本门禁与
    tests/conftest.py 的会话守卫共同构成双保险）；栈未运行时维持既有 skip
    语义。
    """
    if os.environ.get('RUN_LIVE_STACK', '') != '1':
        pytest.skip('RUN_LIVE_STACK!=1：实机栈用例不参与默认回归（tests/README.md 隔离规范）')

    from shared.constants.database import (
        ISOLATED_TEST_DB_NAME, SHARED_BUSINESS_DB_NAME,
    )

    try:
        # trust_env=False: 忽略系统代理（Windows 注册表代理会劫持 localhost 请求）
        r = httpx.get(HEALTH_URL, timeout=3, trust_env=False)
    except Exception:
        pytest.skip('实机栈未运行（/health 不可达），跳过 API 集成测试。')
    body = {}
    if r.status_code == 200 and r.headers.get('content-type', '').startswith('application/json'):
        body = r.json()
    db_name = body.get('database')
    if db_name == SHARED_BUSINESS_DB_NAME:
        pytest.fail(
            'INT-246 测试隔离门禁：实机栈 /health 显示 database='
            f"'{db_name}'（共享业务库），写入型验收禁止执行。请用 "
            '`python stack.py up --test-db` 把整栈切到隔离测试库后重跑。')
    if db_name != ISOLATED_TEST_DB_NAME:
        pytest.fail(
            'INT-246 测试隔离门禁：实机栈 /health 未报告隔离测试库 '
            f"'{ISOLATED_TEST_DB_NAME}'（实际 database={db_name!r}；字段缺失"
            '多为旧版栈），拒绝执行。请以本仓库代码经 '
            '`python stack.py up --test-db` 重启栈。')


@pytest.fixture(scope='session')
def require_backend():
    """当前平台版本后端未运行（或端口被其他版本进程占用）时跳过全部 API 测试。"""
    if not _backend_alive():
        pytest.skip(
            f'后端未运行或版本不符（/health 无 {_PLATFORM_MARKER} 标记），'
            '跳过 API 集成测试。')


def _fetch_auth_mode(client) -> str:
    """读取公开端点 /auth/mode（off|dev|prod），异常/非法值显式失败。"""
    try:
        r = client.get('/auth/mode')
    except Exception as exc:  # noqa: BLE001
        pytest.fail(f'AUTH_MODE 探测失败（GET /auth/mode）: {exc}', pytrace=False)
    if r.status_code != 200:
        pytest.fail(
            f'AUTH_MODE 探测失败（GET /auth/mode HTTP {r.status_code}）: '
            f'{str(getattr(r, "text", ""))[:200]}', pytrace=False)
    try:
        body = r.json() or {}
    except Exception as exc:  # noqa: BLE001
        pytest.fail(f'/auth/mode 返回非 JSON: {exc}', pytrace=False)
    if isinstance(body.get('data'), dict):
        body = body['data']
    mode = str(body.get('auth_mode') or '').strip().lower()
    if mode not in ('off', 'dev', 'prod'):
        pytest.fail(
            f'/auth/mode 返回非法 auth_mode={mode!r}（期望 off|dev|prod）',
            pytrace=False)
    return mode


def _assert_isolated_stack_for_login(*, health_url=None, http_get=None) -> None:
    """dev 自动登录前复核栈库为隔离测试库（非隔离栈拒绝发送凭据）。"""
    from shared.constants.database import ISOLATED_TEST_DB_NAME

    url = health_url or HEALTH_URL
    getter = http_get or httpx.get
    try:
        r = getter(url, timeout=3, trust_env=False)
    except Exception as exc:  # noqa: BLE001
        pytest.fail(f'AUTH_MODE=dev 自动登录前健康检查失败（{url}）: {exc}',
                    pytrace=False)
    body = {}
    if (getattr(r, 'status_code', 0) == 200
            and 'json' in r.headers.get('content-type', '')):
        try:
            body = r.json() or {}
        except Exception:  # noqa: BLE001
            body = {}
    db_name = body.get('database')
    if db_name != ISOLATED_TEST_DB_NAME:
        pytest.fail(
            f'AUTH_MODE=dev 自动登录仅允许隔离测试库 {ISOLATED_TEST_DB_NAME!r}'
            f'（当前 /health database={db_name!r}），拒绝向非隔离栈发送登录凭据',
            pytrace=False)


def _login_bearer_token(client, *, health_url=None, http_get=None,
                        username=None, password=None) -> str:
    """AUTH_MODE 门控下的实机登录。

    - off：免认证，直接返回空串（不读取公钥、不登录）；
    - prod / 非法模式：fail（禁止自动注入 admin Bearer 或尝试弱口令）；
    - dev：仅允许隔离测试库栈；凭据只从显式参数或环境变量
      DEV_DEFAULT_USERNAME / DEV_DEFAULT_PASSWORD 读取（无弱口令回退）；
      公钥/登录失败、缺少 token 一律显式 fail 并带原因。
    """
    mode = _fetch_auth_mode(client)
    if mode == 'off':
        return ''
    if mode != 'dev':
        pytest.fail(
            f'AUTH_MODE={mode} 下禁止 tests/api 自动登录取 admin Bearer'
            '（仅 dev 模式允许；prod 请显式提供凭据或离线运行）',
            pytrace=False)

    _assert_isolated_stack_for_login(health_url=health_url, http_get=http_get)

    user = username if username is not None else os.environ.get('DEV_DEFAULT_USERNAME', '')
    pwd = password if password is not None else os.environ.get('DEV_DEFAULT_PASSWORD', '')
    if not user or not pwd:
        pytest.fail(
            'AUTH_MODE=dev 自动登录缺少凭据：请设置 DEV_DEFAULT_USERNAME / '
            'DEV_DEFAULT_PASSWORD（或显式传入 username/password）；'
            '不提供硬编码弱口令回退', pytrace=False)

    try:
        r = client.get('/auth/login/encryption-key')
    except Exception as exc:  # noqa: BLE001
        pytest.fail(f'AUTH_MODE=dev 读取登录公钥失败: {exc}', pytrace=False)
    if r.status_code != 200:
        pytest.fail(
            f'AUTH_MODE=dev 读取登录公钥失败（GET /auth/login/encryption-key '
            f'HTTP {r.status_code}）: {str(getattr(r, "text", ""))[:200]}',
            pytrace=False)
    try:
        info = r.json() or {}
        if isinstance(info.get('data'), dict):
            info = info['data']
    except Exception as exc:  # noqa: BLE001
        pytest.fail(f'/auth/login/encryption-key 返回非 JSON: {exc}', pytrace=False)
    if not info.get('enabled'):
        pytest.fail('AUTH_MODE=dev 但登录加密未启用（encryption-key enabled=false），'
                    '无法完成自动登录', pytrace=False)

    try:
        import base64
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding

        pub = serialization.load_pem_public_key(str(info['public_key']).encode())
        cipher = base64.b64encode(pub.encrypt(
            pwd.encode(),
            padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),
                         algorithm=hashes.SHA256(), label=None))).decode()
    except Exception as exc:  # noqa: BLE001
        pytest.fail(f'AUTH_MODE=dev 登录密码加密失败: {exc}', pytrace=False)

    try:
        r = client.post('/auth/login', data={
            'username': user, 'password_encrypted': cipher,
            'encryption_key_id': info.get('kid')})
    except Exception as exc:  # noqa: BLE001
        pytest.fail(f'AUTH_MODE=dev 登录请求失败（user={user!r}）: {exc}',
                    pytrace=False)
    if r.status_code != 200:
        pytest.fail(
            f'AUTH_MODE=dev 登录失败（user={user!r} HTTP {r.status_code}）: '
            f'{str(getattr(r, "text", ""))[:200]}', pytrace=False)
    try:
        body = r.json() or {}
    except Exception as exc:  # noqa: BLE001
        pytest.fail(f'AUTH_MODE=dev 登录响应非 JSON: {exc}', pytrace=False)
    token = body.get('access_token') or (body.get('data') or {}).get('token') or ''
    if not token:
        pytest.fail('AUTH_MODE=dev 登录响应缺少 access_token', pytrace=False)
    return token


# ── httpx 客户端 ──────────────────────────────────────────
@pytest.fixture(scope='session')
def api_client(require_backend):
    # trust_env=False: 忽略系统代理（Windows 注册表代理会劫持 localhost 请求）
    with httpx.Client(base_url=API_BASE, timeout=30, trust_env=False) as client:
        token = _login_bearer_token(client)
        if token:
            client.headers['Authorization'] = f'Bearer {token}'
        yield client


# ── 样例音频 fixtures ─────────────────────────────────────
_SAMPLE_WAV_SPECS = {
    # 文件名 → (正弦频率 Hz, 时长秒)；24kHz/mono/s16 合法 PCM WAV
    '2026144010.wav': (440.0, 1.0),
    '2026144019.wav': (660.0, 1.1),
    '2026144026.wav': (880.0, 1.2),
}


def _write_sine_wav(path, freq_hz, seconds=1.0, sample_rate=24000):
    """生成确定性合法单声道 s16 WAV（测试专用，不落仓库目录）。"""
    frames = max(1, int(sample_rate * seconds))
    samples = array.array('h', (
        int(12000 * math.sin(2.0 * math.pi * freq_hz * i / sample_rate))
        for i in range(frames)))
    with wave.open(path, 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(samples.tobytes())


@pytest.fixture(scope='session')
def sample_dir(tmp_path_factory):
    """返回含 3 个样例 WAV 的目录：仓库已跟踪素材齐全则复用，否则会话 tmp 生成。"""
    if all(os.path.isfile(os.path.join(SAMPLE_DIR, n))
           for n in SAMPLE_AUDIO_FILES):
        return SAMPLE_DIR
    directory = str(tmp_path_factory.mktemp('api_sample_audio'))
    for name in SAMPLE_AUDIO_FILES:
        if not os.path.isfile(os.path.join(directory, name)):
            freq, seconds = _SAMPLE_WAV_SPECS.get(name, (440.0, 1.0))
            _write_sine_wav(os.path.join(directory, name), freq, seconds)
    return directory


@pytest.fixture(scope='session')
def sample_audio_files(sample_dir):
    """返回 [{path, name, size, md5, relativePath}] 列表。"""
    files = []
    for name in SAMPLE_AUDIO_FILES:
        path = os.path.join(sample_dir, name)
        if not os.path.isfile(path):
            pytest.skip(f'样例音频生成失败（目录不可写？）: {path}')
        with open(path, 'rb') as f:
            md5 = hashlib.md5(f.read()).hexdigest()
        files.append({
            'path': path,
            'name': name,
            'size': os.path.getsize(path),
            'md5': md5,
            # 注意: relativePath 用 ASCII 前缀规避对象存储对非 ASCII 对象名的兼容性问题
            'relativePath': f'sample/{name}',
        })
    return files


@pytest.fixture(scope='session')
def unified_rounds():
    """从 样例.json 解析统一标注，生成后端期望的 rounds 格式。

    格式与前端 FolderImportModal.ts 的 unifiedRounds 构建逻辑一致:
    [{ roundNumber, audios: [{ audio_name, play_order, spl, playback_device_name }] }]
    """
    json_path = os.path.join(SAMPLE_DIR, '样例.json')
    with open(json_path, 'r', encoding='utf-8') as f:
        raw = json.load(f)

    rounds = []
    for ri, round_data in enumerate(raw.get('rounds', [])):
        segments = round_data.get('segments', [])
        audios = []
        for idx, seg in enumerate(segments):
            audio_name = seg.get('audio') or seg.get('audio_name') or ''
            cfg = {'audio_name': audio_name, 'play_order': idx}
            if seg.get('spl') is not None and seg.get('spl') != '':
                cfg['spl'] = float(seg['spl'])
            if seg.get('playback_device_name'):
                cfg['playback_device_name'] = seg['playback_device_name']
            audios.append(cfg)
        rounds.append({
            'roundNumber': round_data.get('round_number', ri + 1),
            'audios': audios,
        })
    return rounds
