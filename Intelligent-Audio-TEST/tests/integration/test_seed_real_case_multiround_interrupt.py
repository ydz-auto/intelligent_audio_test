# -*- coding: utf-8 -*-
"""本地真实用例 × Seed 适配器多轮打断链路验收（真实 PG + 进程内伪 Seed 厂商）。

背景：打断用例包导入的轮次只有 round_number+audios，打断语义参数
（is_interruption / timing）全部落在 algorithm_params 独立列；API 侧
_load_case_config 此前不合并 → 适配器读不到 → 打断轮被当正常轮执行。
本测试用本机 Postgres 里的真实多轮打断用例（JS008 多轮拒识）验证修复后
的整条链路：

1. APIExecutor._load_case_config：algorithm_params 列按轮合并进 rounds
   （e2e shared _db_mixin 同口径，列表形态 [{field_code, field_value}]）。
2. 合并后轮次经 DoubaoSeedRealtimeAdapter.resolve_round_mode：轮 1
   NORMAL / 轮 2 INTERRUPTION——真实用例的结构字段与参数列相反，必须
   以参数列（e2e kwargs 合并优先级）为准。
3. 真实 RealtimeSessionExecutor.execute 全链路：轮 1 正常轮 → 轮 2 打断轮
   （等 AI 开口 → 推打断音频 → barge-in 命中 → AI 重新回复），聚合
   barge_in_total=1 / barge_in_success=1。

外部边界替身（与 tests/integration/test_int61_realtime_full_chain.py 同口径）：
厂商 Seed WS 服务器（进程内伪服务）、混音渲染桩、发布/评估 ACL 桩、
SPL 仓储桩。真实执行器 / 真实适配器 / 真实传输客户端不替换。

环境与运行（PowerShell）：
    $env:DATABASE_URL = '<本地 PG 连接串>'   # 或先 source .env
    $env:SEED_REAL_CASE_ID = '7a89ddd4-4553-453b-8df8-797c9bdb6e08'
    python -m pytest tests/integration/test_seed_real_case_multiround_interrupt.py -q

本机 Postgres 不可达或用例不存在时整文件 skip（CI 无真库不红）。
"""
import asyncio
import base64
import json
import os
import threading

import pytest

# conftest 已为 pytest 进程兜底 DATABASE_URL；本文件只读真实 PG，不写库。
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

from shared.models.common_enums import (
    DeviceType,
    RealtimeRoundMode,
)
from shared.utils.config_manager import config_manager
import api_test_service.core.api_executor as api_executor_module
import api_test_service.core.realtime_session_executor as rt_executor_module
from api_test_service.core.api_executor import APIExecutor
from api_test_service.core.realtime_session_executor import RealtimeSessionExecutor
from api_test_service.domain.repositories.acl.audio_render_acl_repository import (
    RenderChunkDTO,
)
from api_test_service.infrastructure.acl import AlgorithmQueryAclRepositoryImpl
from api_test_service.infrastructure.adapters.realtime.doubao_seed.v1 import (
    DoubaoSeedRealtimeAdapter,
)

# 本机真实用例：JS008 多轮拒识（轮 1 结构 is_interruption=true/参数 false+silence，
# 轮 2 结构 false/参数 true+response——正可验证「参数覆盖结构字段」优先级）
DEFAULT_REAL_CASE_ID = '7a89ddd4-4553-453b-8df8-797c9bdb6e08'
REAL_CASE_ID = os.environ.get('SEED_REAL_CASE_ID') or DEFAULT_REAL_CASE_ID

PG_HOST = os.environ.get('INT35_PG_HOST', '127.0.0.1')
PG_PORT = int(os.environ.get('INT35_PG_PORT', '5432'))
PG_USER = os.environ.get('INT35_PG_USER', 'intelligent_audio_test')
PG_PASSWORD = os.environ.get('INT35_PG_PASSWORD', 'intelligent_audio_test666')
PG_DB = os.environ.get('INT35_PG_DB', 'intelligent_audio_test')


def _db_url():
    """真实 PG 连接串：DATABASE_URL（postgres）优先，否则 INT35_* 缺省。"""
    url = os.environ.get('DATABASE_URL', '')
    if url.startswith('postgresql'):
        return url
    return f'postgresql://{PG_USER}:{PG_PASSWORD}@{PG_HOST}:{PG_PORT}/{PG_DB}'


def _load_real_case(case_id):
    """从真实 PG 读用例行（task_service test_cases 表），返回 gRPC 同形 dict。"""
    from sqlalchemy import create_engine, text

    engine = create_engine(_db_url(), connect_args={'connect_timeout': 5})
    try:
        with engine.connect() as conn:
            row = conn.execute(text(
                'select id, name, config, algorithm_params, reference_params, '
                'algorithm_type from test_cases where id = :cid and deleted = false'
            ), {'cid': case_id}).fetchone()
    finally:
        engine.dispose()
    if row is None:
        return None
    return {
        'id': row[0], 'name': row[1], 'config': row[2],
        'algorithm_params': row[3], 'reference_params': row[4],
        'algorithm_type': row[5],
    }


@pytest.fixture(scope='module')
def real_case():
    try:
        case = _load_real_case(REAL_CASE_ID)
    except Exception as exc:  # 连接失败 / 驱动缺失 / 表不存在
        pytest.skip(f'本机 Postgres 不可用（{type(exc).__name__}: {exc}），'
                    f'真实用例打断链路验收跳过')
    if case is None:
        pytest.skip(f'真实用例 {REAL_CASE_ID} 不在本机库中，验收跳过')
    return case


@pytest.fixture()
def merged_case_config(real_case, monkeypatch):
    """走真实 APIExecutor._load_case_config（ACL 只替换数据来源）。"""
    fake_acl = type('CaseAclStub', (), {
        'get_test_case_detail': staticmethod(lambda tc_id: real_case),
    })()
    monkeypatch.setattr(api_executor_module, '_testcase_acl', fake_acl)
    executor = object.__new__(APIExecutor)
    executor._log = lambda *a, **k: None
    config = executor._load_case_config(REAL_CASE_ID)
    assert config and config.get('rounds'), '真实用例配置加载为空'
    return config


# ── 伪 Seed 厂商服务器（1.3.0.0 事件方言 + 打断轮前奏）──

class RealCaseSeedVendorServer:
    """第 1 轮正常回复后预置「AI 仍在说话 + 用户开口 + 回复被取消」前奏，
    模拟打断轮开始时 AI 正在说话的真实时序（与 int61 BargeInVendorServer 同法，
    事件名换成 Seed 方言）。"""

    def __init__(self):
        self.received = []
        self.speech_appends = 0
        self._commits = 0
        self._server = None
        self._loop = None
        self._thread = None
        self._started = threading.Event()

    @staticmethod
    def _delta(raw: bytes):
        return json.dumps({'type': 'response.output_audio.delta',
                           'delta': base64.b64encode(raw).decode('ascii')})

    def start(self):
        import websockets

        async def handler(ws):
            async for raw in ws:
                event = json.loads(raw)
                etype = event.get('type')
                self.received.append(etype)
                if etype == 'input_audio_buffer.append':
                    audio = base64.b64decode(event.get('audio') or '')
                    if any(audio):
                        self.speech_appends += 1
                elif etype in ('session.create', 'session.update'):
                    await ws.send(json.dumps({
                        'type': 'session.created' if etype == 'session.create'
                        else 'session.updated'}))
                elif etype == 'input_audio_buffer.commit':
                    self._commits += 1
                    await ws.send(json.dumps(
                        {'type': 'input_audio_buffer.committed'}))
                    await ws.send(json.dumps({'type': 'response.created'}))
                    for _ in range(3):
                        await ws.send(self._delta(b'\x01\x02'))
                    await ws.send(json.dumps({
                        'type': 'response.output_text.delta',
                        'delta': f'第{self._commits}轮回复'}))
                    await ws.send(json.dumps({'type': 'response.output_text.done'}))
                    await ws.send(json.dumps({'type': 'response.output_audio.done'}))
                    await ws.send(json.dumps({
                        'type': 'response.done',
                        'response': {'usage': {'duration_details': {
                            'audio_duration_ms': 150}}}}))
                    if self._commits == 1:
                        # 打断轮前奏：上一轮回复未结束（AI 还在说）+ 用户开口 + 取消
                        await ws.send(self._delta(b'\x03\x04'))
                        await ws.send(json.dumps({
                            'type': 'conversation.item.input_audio_transcription.started'}))
                        await ws.send(json.dumps({'type': 'response.canceled'}))

        async def serve():
            self._server = await websockets.serve(handler, '127.0.0.1', 0)
            self.port = self._server.sockets[0].getsockname()[1]
            self._started.set()
            await self._server.serve_forever()

        def _run():
            try:
                self._loop.run_until_complete(serve())
            except (Exception, asyncio.CancelledError):
                pass

        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=_run, daemon=True,
                                        name='real-case-seed-vendor-ws')
        self._thread.start()
        assert self._started.wait(timeout=5), '伪 Seed 厂商启动超时'

    @property
    def url(self):
        return f'ws://127.0.0.1:{self.port}'

    def stop(self):
        if self._server is not None and self._loop is not None:
            try:
                async def _close():
                    self._server.close()
                    await self._server.wait_closed()
                asyncio.run_coroutine_threadsafe(
                    _close(), self._loop).result(timeout=5)
            except Exception:
                pass
        if self._thread is not None:
            self._thread.join(timeout=5)
        if self._loop is not None and not self._loop.is_closed():
            try:
                self._loop.close()
            except Exception:
                pass


# ── 执行器替身（与 int61 同口径）──

class EngineStub:
    def update_case_round_progress(self, task_id, tc_rel_id, current, total):
        pass

    def _emit_progress(self, task_id, force=False):
        pass


class ConcurrencyStub:
    def acquire(self, api_id, task_id, tc_rel_id, max_process=None, timeout=None):
        return True

    def release(self, api_id, task_id):
        pass


class ExecutorStub:
    def __init__(self):
        self.execution_engine = EngineStub()
        self._concurrency = ConcurrencyStub()
        self.result_calls = []
        self.failure_calls = []

    def _handle_control(self, task_id):
        pass

    def _is_task_stopped(self, task_id):
        return False

    def _log(self, level='INFO', content='', **kwargs):
        pass

    class _ResultProcessor:
        def __init__(self, outer):
            self._outer = outer

        def create_multi_round_test_result(self, task_id, test_case_id,
                                           api_config_id, algorithm_type,
                                           aggregated, success, tc_rel_id=None):
            self._outer.result_calls.append({
                'task_id': task_id, 'test_case_id': test_case_id,
                'api_config_id': api_config_id, 'aggregated': aggregated,
                'success': success, 'tc_rel_id': tc_rel_id})
            return 9001

        def update_task_case_failure(self, task_id, tc_rel_id, error_msg,
                                     utc_plus_8=None):
            self._outer.failure_calls.append(error_msg)

    @property
    def _result_processor(self):
        return self._ResultProcessor(self)


class PublisherStub:
    def __init__(self):
        self.frames = []
        self.summaries = []

    def publish_frame(self, *args, **kwargs):
        self.frames.append(kwargs)

    def publish_summary(self, *args, **kwargs):
        self.summaries.append(kwargs)


class EvaluationAclStub:
    def __init__(self):
        self.calls = []

    def submit_evaluate_case(self, *args, **kwargs):
        self.calls.append(kwargs)
        return True


class SplRepoStub:
    def get_default_mapping(self, api_id):
        return None

    def get_mapping(self, mapping_id):
        return None


class RenderStub:
    """混音渲染桩：每轮 8 × 20ms s16 非静音 chunk（真实混音由 audio_service 覆盖）。"""

    def __init__(self, chunk_count=8):
        self.chunk_count = chunk_count
        self.stream_calls = []

    def stream_round_chunks(self, api_config, round_config, case_config, task_id):
        self.stream_calls.append(round_config.get('round_number'))
        payload = base64.b64encode(b'\x10\x27' * 240).decode('ascii')  # 20ms @24k s16
        return iter([
            RenderChunkDTO(sequence=i, data_b64=payload,
                           is_last=i == self.chunk_count - 1, message='')
            for i in range(self.chunk_count)
        ])


@pytest.fixture()
def rt_config():
    """提速：20ms chunk、50ms 打断点、5s 等待超时；用后恢复。"""
    config_manager.config.setdefault('realtime_session', {})
    section = config_manager.config['realtime_session']
    saved = dict(section)
    section.update({
        'chunk_duration_ms': 20,
        'interruption_delay_ms': 50,
        'ai_start_timeout_seconds': 5,
        'ai_complete_timeout_seconds': 5,
        'barge_in_window_seconds': 3,
    })
    yield section
    config_manager.config['realtime_session'] = saved


@pytest.fixture()
def harness(monkeypatch):
    server = RealCaseSeedVendorServer()
    server.start()

    monkeypatch.setattr(rt_executor_module, '_evaluation_acl', EvaluationAclStub())
    monkeypatch.setattr(
        AlgorithmQueryAclRepositoryImpl, 'extract_case_all_params',
        lambda self, params: {'evaluation': {}})
    import shared.infrastructure.storage as storage_mod
    monkeypatch.setattr(
        storage_mod.storage, 'save_bytes',
        lambda data, category, key, content_type=None: f'local://{category}/{key}')

    stub = ExecutorStub()
    executor = RealtimeSessionExecutor(stub)
    executor._publisher = PublisherStub()
    executor._session_registry = type('RegistryStub', (), {
        'bind': lambda self, task_id: ('inst-local', False),
        'release': lambda self, task_id: None,
    })()
    executor._spl_repo = SplRepoStub()
    from api_test_service.domain.services.api_rms_spl_service import ApiRmsSplService
    executor._spl_service = ApiRmsSplService(executor._spl_repo)
    executor._render_service = RenderStub()

    from types import SimpleNamespace
    api_config = SimpleNamespace(
        id=7,
        api_endpoints=[{'endpoint': server.url}],
        endpoint=server.url,
        default_max_process=2,
        meta={'vendor_adapter': 'doubao_seed', 'vendor': 'doubao_seed'},
        max_timeout=30, vendor='doubao_seed',
        proxy_type=None, proxy_url=None)
    yield {'executor': executor, 'stub': stub, 'server': server,
           'api_config': api_config}
    server.stop()
    # 清理线程局部 session，防污染同进程后续测试
    try:
        from shared.models.database import remove_db_session
        remove_db_session()
    except Exception:
        pass


# ── 验收 1：真实用例按轮合并参数 ──────────────────────────

class TestRealCaseParamMerge:
    def test_algorithm_params_merged_per_round(self, merged_case_config):
        rounds = merged_case_config['rounds']
        assert [r['round_number'] for r in rounds] == [1, 2]
        params = {
            r['round_number']: {p['field_code']: p['field_value']
                                for p in r['algorithm_params']}
            for r in rounds
        }
        # 真实用例：结构字段与参数列相反，参数列是 e2e 合并后的有效值
        assert params[1]['timing'] == 'silence'
        assert str(params[1]['is_interruption']).lower() == 'false'
        assert params[2]['timing'] == 'response'
        assert str(params[2]['is_interruption']).lower() == 'true'

    def test_adapter_resolves_round_mode_from_merged_params(
            self, real_case, merged_case_config):
        adapter = DoubaoSeedRealtimeAdapter(
            api_config=None, case_config=merged_case_config)
        rounds = merged_case_config['rounds']
        assert adapter.resolve_round_mode(rounds[0]) is RealtimeRoundMode.NORMAL
        assert adapter.resolve_round_mode(rounds[1]) \
            is RealtimeRoundMode.INTERRUPTION

    def test_without_merge_structural_fields_would_misclassify(
            self, merged_case_config):
        """回归护栏：只读结构字段（修复前行为）会把两轮都判反。"""
        adapter = DoubaoSeedRealtimeAdapter(
            api_config=None, case_config=merged_case_config)
        for round_cfg in merged_case_config['rounds']:
            structure_only = {k: v for k, v in round_cfg.items()
                              if k != 'algorithm_params'}
            expected = (RealtimeRoundMode.NORMAL if round_cfg['round_number'] == 1
                        else RealtimeRoundMode.INTERRUPTION)
            actual = adapter.resolve_round_mode(structure_only)
            assert actual is not expected


# ── 验收 2：真实执行器全链路（轮 1 正常 → 轮 2 打断）────────

class TestRealCaseMultiRoundInterruptChain:
    def test_execute_real_case_with_barge_in_round(
            self, real_case, merged_case_config, harness, rt_config):
        executor = harness['executor']
        stub = harness['stub']
        server = harness['server']
        api_config = harness['api_config']
        algorithm_params_col = real_case.get('algorithm_params') or []

        data = {
            'task_id': 9001, 'tc_rel_id': 1,
            'test_case_id': REAL_CASE_ID,
            'case_name': real_case['name'],
            'algorithm_type': real_case.get('algorithm_type') or 'voice_llm',
            'device_type': DeviceType.WEBSOCKET_API.value,
            'api_configs': [api_config],
            'api_specific_config': {},
            'audio': {}, 'total_audio_duration': 0.3,
            'case_algorithm_params': {},
            'algorithm_params_col': algorithm_params_col,
        }

        ok = executor.execute(task_id=9001, tc_rel_id=1,
                              data=data, case_config=merged_case_config)
        assert ok is True
        assert stub.failure_calls == []
        assert stub.result_calls, '会话结果未落库（结果处理器未被调用）'

        result = stub.result_calls[-1]
        assert result['success'] is True
        algo = result['aggregated']['algorithm_result']
        assert algo['round_count'] == 2

        r1, r2 = algo['rounds']
        assert r1['mode'] == RealtimeRoundMode.NORMAL.value
        assert r1['success'] is True
        assert r2['mode'] == RealtimeRoundMode.INTERRUPTION.value
        assert r2['barge_in_detected'] is True
        assert r2['ai_renewed'] is True
        assert r2['success'] is True
        assert algo['barge_in_total'] == 1
        assert algo['barge_in_success'] == 1

        # 真实传输：两轮各 commit 一次；打断音频确实是推送出去的音频
        assert server.received.count('input_audio_buffer.commit') == 2
        assert server.speech_appends > 0
