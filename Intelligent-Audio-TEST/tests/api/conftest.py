# -*- coding: utf-8 -*-
"""API 接口测试 fixtures: httpx 客户端、样例音频文件、统一标注 rounds 配置。

样例文件来源: doc/voice_llm/样例/ (3 个 WAV + 样例.json 统一标注)。
后端未运行时自动 skip 全部 API 测试。
"""
import os
import json
import hashlib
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
def _platform_version() -> str:
    try:
        from shared.infrastructure.config import BaseConfig
        return BaseConfig.PLATFORM_VERSION
    except Exception:  # noqa: BLE001 - 单测环境未配置 OSS/DB 时回落默认版本
        return os.environ.get('PLATFORM_VERSION', 'V10.11.2')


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


# ── httpx 客户端 ──────────────────────────────────────────
@pytest.fixture(scope='session')
def api_client(require_backend):
    # trust_env=False: 忽略系统代理（Windows 注册表代理会劫持 localhost 请求）
    with httpx.Client(base_url=API_BASE, timeout=30, trust_env=False) as client:
        yield client


# ── 样例音频 fixtures ─────────────────────────────────────
@pytest.fixture(scope='session')
def sample_dir():
    assert os.path.isdir(SAMPLE_DIR), f'样例目录不存在: {SAMPLE_DIR}'
    return SAMPLE_DIR


@pytest.fixture(scope='session')
def sample_audio_files(sample_dir):
    """返回 [{path, name, size, md5, relativePath}] 列表。"""
    files = []
    for name in SAMPLE_AUDIO_FILES:
        path = os.path.join(sample_dir, name)
        assert os.path.isfile(path), f'样例音频不存在: {path}'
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
