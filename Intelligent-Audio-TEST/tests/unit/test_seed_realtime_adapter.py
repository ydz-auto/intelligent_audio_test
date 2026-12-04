# -*- coding: utf-8 -*-
"""豆包 Seed Realtime 品牌适配器单测（协议 1.3.0.0 事件方言）。

覆盖：
- 注册分发：(REALTIME, DOUBAO_SEED) 注册键；vendor_adapter='doubao_seed' /
  'doubao_seed_realtime' 扁平键经 resolve_for 严格分发；未配置走默认（零回归）
- 事件别名归一化：output_audio/output_text/canceled(单l)/ASR transcription →
  RealtimeFrameType；音频累计与 barge-in 状态副作用不丢
- 会话确认：session.create → session.created 确认；兼容 session.updated；
  error → pre_process 失败
- 生命周期：进程内伪 seed WS 服务器跑通 推流→commit→等完整回复→输出聚合
- 打断：response.canceled + transcription.started → barge_in 标记，新回复收敛
"""
import asyncio
import base64
import json
import os
import threading
import time
from types import SimpleNamespace

import pytest

os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

from shared.models.common_enums import (
    AdapterProtocol,
    AdapterVendor,
    RealtimeFrameType,
    RealtimeRoundMode,
    VendorAdapterType,
)
from api_test_service.infrastructure.adapters import vendor_adapter_registry
from api_test_service.infrastructure.adapters.realtime.any.v1 import (
    RealtimeAdapterBase,
)
from api_test_service.infrastructure.adapters.realtime.doubao_seed.v1 import (
    DoubaoSeedRealtimeAdapter,
    SeedRealtimeWSClient,
)
from api_test_service.infrastructure.adapters.registry import dimensions_from_config


class FakeSeedRealtimeServer:
    """进程内伪 Seed Realtime WS 服务器（1.3.0.0 下行事件方言）"""

    def __init__(self, mode='normal'):
        self.mode = mode
        self.received = []
        self.speech_appends = 0
        self.port = None
        self._commits = 0
        self._canceled = False
        self._server = None
        self._loop = None
        self._thread = None
        self._started = threading.Event()

    def start(self):
        import websockets

        async def handler(ws):
            async for raw in ws:
                event = json.loads(raw)
                etype = event.get('type')
                self.received.append(etype)
                if etype == 'session.create':
                    if self.mode == 'error':
                        await ws.send(json.dumps(
                            {'type': 'error', 'error': {'message': 'mock seed error'}}))
                    else:
                        await ws.send(json.dumps(
                            {'type': 'session.created', 'session': {'id': 'mock'}}))
                elif etype == 'session.update':
                    await ws.send(json.dumps({'type': 'session.updated'}))
                elif etype == 'input_audio_buffer.append':
                    audio = base64.b64decode(event.get('audio') or '')
                    if not any(audio):
                        continue
                    self.speech_appends += 1
                    if (self.mode == 'barge_in' and self._commits == 1
                            and not self._canceled):
                        self._canceled = True
                        await ws.send(json.dumps({'type':
                            'conversation.item.input_audio_transcription.started'}))
                        await ws.send(json.dumps({'type': 'response.canceled'}))
                elif etype == 'input_audio_buffer.commit':
                    self._commits += 1
                    await ws.send(json.dumps({'type': 'input_audio_buffer.committed'}))
                    await ws.send(json.dumps({'type': 'response.created'}))
                    if self.mode == 'barge_in' and self._commits == 1:
                        await ws.send(json.dumps({
                            'type': 'response.output_audio.delta',
                            'delta': base64.b64encode(b'\x01\x02').decode('ascii')}))
                    else:
                        for _ in range(3):
                            await ws.send(json.dumps({
                                'type': 'response.output_audio.delta',
                                'delta': base64.b64encode(b'\x01\x02').decode('ascii')}))
                        await ws.send(json.dumps(
                            {'type': 'response.output_text.delta', 'delta': 'seed 回复'}))
                        await ws.send(json.dumps({'type': 'response.output_text.done'}))
                        await ws.send(json.dumps({'type': 'response.output_audio.done'}))
                        await ws.send(json.dumps({'type': 'response.done'}))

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
                                        name='seed-fake-vendor-ws')
        self._thread.start()
        assert self._started.wait(timeout=5), '伪 seed 服务器启动超时'

    @property
    def url(self):
        return f'ws://127.0.0.1:{self.port}'

    def stop(self):
        if self._server is not None and self._loop is not None:
            try:
                async def _close():
                    self._server.close()
                    await self._server.wait_closed()
                asyncio.run_coroutine_threadsafe(_close(), self._loop).result(timeout=5)
            except Exception:
                pass
            if self._thread is not None and self._thread.is_alive():
                try:
                    self._loop.call_soon_threadsafe(self._loop.stop)
                except Exception:
                    pass
        if self._thread is not None:
            self._thread.join(timeout=5)
        if self._loop is not None and not self._loop.is_closed():
            try:
                self._loop.close()
            except Exception:
                pass


@pytest.fixture()
def seed_server():
    server = FakeSeedRealtimeServer(mode='normal')
    server.start()
    yield server
    server.stop()


@pytest.fixture()
def seed_barge_server():
    server = FakeSeedRealtimeServer(mode='barge_in')
    server.start()
    yield server
    server.stop()


def _make_api_config(url, meta=None):
    return SimpleNamespace(
        id=1, endpoint=url, api_endpoints=[], meta=dict(meta or {}),
        max_timeout=30, vendor=None)


def _chunk_b64(n_bytes=80):
    return base64.b64encode(b'\x00\x01' * (n_bytes // 2)).decode('ascii')


def _first_frame():
    return {'type': 'session.create', 'session': {'model': '1.3.0.0'}}


class TestRegistrationAndDispatch:
    def test_class_attrs_and_hierarchy(self):
        assert issubclass(DoubaoSeedRealtimeAdapter, RealtimeAdapterBase)
        assert DoubaoSeedRealtimeAdapter.protocol is AdapterProtocol.REALTIME
        assert DoubaoSeedRealtimeAdapter.vendor is AdapterVendor.DOUBAO_SEED
        assert DoubaoSeedRealtimeAdapter.adapter_type is VendorAdapterType.DOUBAO_SEED_REALTIME

    def test_registered_in_global_registry(self):
        assert vendor_adapter_registry.resolve(
            AdapterProtocol.REALTIME, AdapterVendor.DOUBAO_SEED
        ) is DoubaoSeedRealtimeAdapter

    def test_resolve_for_flat_keys(self):
        for flat in (VendorAdapterType.DOUBAO_SEED,
                     VendorAdapterType.DOUBAO_SEED_REALTIME,
                     'doubao_seed', 'doubao_seed_realtime'):
            assert vendor_adapter_registry.resolve_for(
                AdapterProtocol.REALTIME, flat) is DoubaoSeedRealtimeAdapter

    def test_dimensions_from_meta_vendor_adapter(self):
        cfg = _make_api_config('ws://127.0.0.1:1',
                               meta={'vendor_adapter': 'doubao_seed'})
        assert dimensions_from_config(cfg, {}) == (
            AdapterProtocol.REALTIME, AdapterVendor.DOUBAO_SEED)

    def test_unconfigured_keeps_default(self):
        assert vendor_adapter_registry.resolve_for(
            AdapterProtocol.REALTIME, VendorAdapterType.API_DRIVER) is None


class TestEventAliasNormalization:
    def _client(self):
        return SeedRealtimeWSClient('ws://127.0.0.1:1')

    def test_audio_delta_accumulates(self):
        client = self._client()
        payload = base64.b64encode(b'\x01\x02' * 40).decode('ascii')
        normalized = client._parse_event(
            {'type': 'response.output_audio.delta', 'delta': payload, 'ts': 1.0})
        assert normalized['type'] == RealtimeFrameType.AI_AUDIO_DELTA.value
        assert client.output['audio'] == b'\x01\x02' * 40

    def test_text_delta_aggregates(self):
        client = self._client()
        client._parse_event({'type': 'response.output_text.delta', 'delta': '你好', 'ts': 1.0})
        client._parse_event({'type': 'response.output_text.done', 'ts': 2.0})
        assert client.output['text'] == '你好'

    def test_completion_driven_by_response_done_only(self):
        client = self._client()
        client._parse_event({'type': 'response.output_audio.done', 'ts': 1.0})
        assert client.output['ai_complete'] is False
        client._parse_event({
            'type': 'response.done', 'ts': 2.0,
            'response': {'usage': {'duration_details': {'audio_duration_ms': 1000}}}})
        assert client.output['ai_complete'] is True
        assert client.output['usage']['audio_duration_ms'] == 1000

    def test_canceled_single_l_maps_barge_in(self):
        client = self._client()
        normalized = client._parse_event({'type': 'response.canceled', 'ts': 1.0})
        assert normalized['type'] == RealtimeFrameType.RESPONSE_CANCELLED.value
        assert client.barge_in_detected is True

    def test_transcription_started_maps_user_speech(self):
        client = self._client()
        client.mark_commit()
        normalized = client._parse_event(
            {'type': 'conversation.item.input_audio_transcription.started', 'ts': 9.0})
        assert normalized['type'] == RealtimeFrameType.USER_SPEECH_STARTED.value
        assert client.barge_in_detected is True

    def test_transcription_completed_maps_speech_stopped(self):
        client = self._client()
        normalized = client._parse_event(
            {'type': 'conversation.item.input_audio_transcription.completed', 'ts': 1.0})
        assert normalized['type'] == RealtimeFrameType.USER_SPEECH_STOPPED.value

    def test_unknown_event_passthrough(self):
        client = self._client()
        normalized = client._parse_event({'type': 'response.created', 'ts': 1.0})
        assert normalized['type'] == 'response.created'


class TestResolveRoundMode:
    """打断轮识别与 e2e 豆包/小艺同口径（显式 is_interruption 优先 + timing 词表）"""

    def _adapter(self):
        return DoubaoSeedRealtimeAdapter(_make_api_config('ws://127.0.0.1:1'),
                                         case_config={})

    def test_structural_snake_is_interruption(self):
        adapter = self._adapter()
        assert adapter.resolve_round_mode(
            {'is_interruption': True}) is RealtimeRoundMode.INTERRUPTION
        assert adapter.resolve_round_mode(
            {'is_interruption': '0'}) is RealtimeRoundMode.NORMAL

    def test_structural_camel_isInterruption(self):
        adapter = self._adapter()
        assert adapter.resolve_round_mode(
            {'isInterruption': 'true'}) is RealtimeRoundMode.INTERRUPTION
        assert adapter.resolve_round_mode(
            {'isInterruption': 0}) is RealtimeRoundMode.NORMAL

    def test_case_param_is_interruption_list_form(self):
        adapter = self._adapter()
        rounds = {'algorithm_params': [
            {'field_code': 'is_interruption', 'field_value': '1'},
            {'field_code': 'timing', 'field_value': 'response'},
        ]}
        assert adapter.resolve_round_mode(
            rounds) is RealtimeRoundMode.INTERRUPTION

    def test_case_param_is_interruption_dict_form(self):
        adapter = self._adapter()
        assert adapter.resolve_round_mode(
            {'algorithm_params': {'is_interruption': 'true'}}
        ) is RealtimeRoundMode.INTERRUPTION

    def test_explicit_false_wins_over_timing(self):
        # e2e 口径：显式 is_interruption 假值即非打断轮，不再看 timing
        adapter = self._adapter()
        rounds = {'is_interruption': 'false',
                  'algorithm_params': [
                      {'field_code': 'timing', 'field_value': 'response'}]}
        assert adapter.resolve_round_mode(rounds) is RealtimeRoundMode.NORMAL

    def test_timing_word_list_interruption_values(self):
        adapter = self._adapter()
        for timing in ('response', 'Response', '回复过程中', ' 回复过程中 '):
            rounds = {'algorithm_params': [
                {'field_code': 'timing', 'field_value': timing}]}
            assert adapter.resolve_round_mode(
                rounds) is RealtimeRoundMode.INTERRUPTION, timing

    def test_timing_word_list_non_interruption_values(self):
        adapter = self._adapter()
        for timing in ('silence', '静默', '', '  '):
            rounds = {'algorithm_params': [
                {'field_code': 'timing', 'field_value': timing}]}
            assert adapter.resolve_round_mode(
                rounds) is RealtimeRoundMode.NORMAL, timing

    def test_timing_unknown_value_falls_back_non_interruption(self):
        # e2e 口径：未知 timing 记 WARNING 按非打断处理，不抛错
        adapter = self._adapter()
        rounds = {'algorithm_params': [
            {'field_code': 'timing', 'field_value': 'whenever'}]}
        assert adapter.resolve_round_mode(rounds) is RealtimeRoundMode.NORMAL

    def test_plain_round_stays_normal(self):
        adapter = self._adapter()
        assert adapter.resolve_round_mode(
            {'round_number': 1, 'audios': []}) is RealtimeRoundMode.NORMAL
        assert adapter.resolve_round_mode({}) is RealtimeRoundMode.NORMAL
        assert adapter.resolve_round_mode(None) is RealtimeRoundMode.NORMAL


class TestSessionConfirm:
    def test_session_create_confirmed_by_session_created(self, seed_server):
        adapter = DoubaoSeedRealtimeAdapter(
            _make_api_config(seed_server.url), case_config={}, endpoint=seed_server.url)
        assert adapter.initialize() is True
        try:
            assert adapter.pre_process(first_frame=_first_frame()) is True
            assert seed_server.received[0] == 'session.create'
        finally:
            adapter.teardown()

    def test_session_update_path_still_confirmed(self, seed_server):
        adapter = DoubaoSeedRealtimeAdapter(
            _make_api_config(seed_server.url), case_config={}, endpoint=seed_server.url)
        adapter.initialize()
        try:
            assert adapter.pre_process({'voice': 'x'}) is True
            assert seed_server.received[0] == 'session.update'
        finally:
            adapter.teardown()

    def test_error_fails_pre_process(self):
        server = FakeSeedRealtimeServer(mode='error')
        server.start()
        try:
            adapter = DoubaoSeedRealtimeAdapter(
                _make_api_config(server.url), case_config={}, endpoint=server.url)
            adapter.initialize()
            try:
                assert adapter.pre_process(first_frame=_first_frame()) is False
            finally:
                adapter.teardown()
        finally:
            server.stop()


class TestLifecycle:
    def test_full_round_output_aggregation(self, seed_server):
        adapter = DoubaoSeedRealtimeAdapter(
            _make_api_config(seed_server.url), case_config={}, endpoint=seed_server.url)
        assert adapter.initialize() is True
        try:
            assert adapter.pre_process(first_frame=_first_frame()) is True
            for _ in range(3):
                adapter.send_audio_chunk(_chunk_b64())
            adapter.commit_input()
            assert adapter.wait_ai_complete(start_timeout=5, end_timeout=5) is True
            output = adapter.post_process()
            assert output['ai_complete'] is True
            assert output['audio'] == b'\x01\x02' * 3
            assert output['text'] == 'seed 回复'
            assert output['latency_ms'] is not None
            types = {f['type'] for f in output['frame_results']}
            assert RealtimeFrameType.SESSION_CREATED.value in types
            assert RealtimeFrameType.AI_AUDIO_DELTA.value in types
            assert RealtimeFrameType.AI_AUDIO_DONE.value in types
            assert RealtimeFrameType.AI_TEXT_DELTA.value in types
            assert seed_server.speech_appends == 3
            assert 'input_audio_buffer.commit' in seed_server.received
        finally:
            adapter.teardown()
        assert adapter.connected is False


class TestBargeIn:
    def test_interrupt_cancels_and_new_response_completes(self, seed_barge_server):
        adapter = DoubaoSeedRealtimeAdapter(
            _make_api_config(seed_barge_server.url), case_config={},
            endpoint=seed_barge_server.url)
        adapter.initialize()
        try:
            assert adapter.pre_process(first_frame=_first_frame()) is True
            adapter.commit_input()
            assert adapter.wait_ai_speaking(start_timeout=5) is True
            adapter.send_audio_chunk(_chunk_b64())
            canceled = False
            end = time.time() + 5
            while time.time() < end:
                event = adapter.recv(timeout=1)
                if event.get('type') == RealtimeFrameType.RESPONSE_CANCELLED.value:
                    canceled = True
                    break
            assert canceled, '未收敛 response.canceled → response_cancelled'
            assert adapter.output['barge_in_detected'] is True
            adapter.commit_input()
            assert adapter.wait_ai_complete(start_timeout=5, end_timeout=5) is True
            assert adapter.output['audio'] == b'\x01\x02' * 4
        finally:
            adapter.teardown()
