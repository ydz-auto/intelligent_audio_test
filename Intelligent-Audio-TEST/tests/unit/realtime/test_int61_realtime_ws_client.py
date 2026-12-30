# -*- coding: utf-8 -*-
"""INT-61 Realtime 厂商 WS 客户端单测 — 真实 WS 握手 + 进程内伪厂商服务器

覆盖：
- 连接生命周期：connect / close / 接收线程随关闭退出
- 会话配置：session.update → session.updated 确认（pre_process）
- 流式推送：audio chunk 发送、commit 时间戳
- 事件归一化：OpenAI 事件协议 → RealtimeFrameType（delta/done/speech/cancelled/error）
- 帧聚合：ai_audio 拼接、首帧延迟、barge-in 标记与延迟
- wait_ai_speaking / wait_ai_complete 状态机
"""
import asyncio
import base64
import json
import threading
import time

import pytest

from shared.models.common_enums import RealtimeFrameType
from api_test_service.infrastructure.adapters.realtime.transport.v1 import RealtimeWSClient

# 测试提速：接收轮询步长由 recv(timeout) 控制，此处保持默认即可


class FakeVendorRealtimeServer:
    """进程内伪厂商 Realtime WS 服务器（asyncio websockets，独立线程事件循环）"""

    def __init__(self, mode='normal'):
        self.mode = mode
        self.received = []
        self.port = None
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
                if etype == 'session.update':
                    await ws.send(json.dumps({'type': 'session.updated'}))
                elif etype == 'input_audio_buffer.append':
                    if self.mode == 'barge_in' and 'speech_started' not in self.received:
                        await ws.send(json.dumps({'type': 'response.audio.delta', 'delta': 'AAAA'}))
                        await ws.send(json.dumps({'type': 'input_audio_buffer.speech_started'}))
                        await ws.send(json.dumps({'type': 'response.cancelled'}))
                elif etype == 'input_audio_buffer.commit':
                    await ws.send(json.dumps({'type': 'input_audio_buffer.committed'}))
                    for _ in range(3):
                        await ws.send(json.dumps(
                            {'type': 'response.audio.delta',
                             'delta': base64.b64encode(b'\x01\x02').decode('ascii')}))
                    await ws.send(json.dumps({'type': 'response.done'}))

        async def serve():
            self._server = await websockets.serve(handler, '127.0.0.1', 0)
            self.port = self._server.sockets[0].getsockname()[1]
            self._started.set()
            await self._server.serve_forever()

        def _run():
            try:
                self._loop.run_until_complete(serve())
            except Exception:
                # stop() 强制收口时 serve_forever 中途退出属预期，不抛线程异常
                pass

        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=_run, daemon=True,
                                        name='int61-fake-vendor-ws')
        self._thread.start()
        assert self._started.wait(timeout=5), '伪厂商服务器启动超时'

    @property
    def url(self):
        return f'ws://127.0.0.1:{self.port}'

    def stop(self):
        """优雅关停（P3#3 夹具噪音收口）+ INT-1187 宿主环境容错。

        P3#3 原实现：await 关闭完成 → serve_forever() 随 wait_closed() 正常返回、
        线程自然退出。原实现 close 后立即 loop.stop()，未完成的 Server._close
        任务被销毁，产生 PytestUnhandledThreadExceptionWarning（Event loop stopped
        before Future completed / Server._close never awaited）。

        INT-1187 加固：全量 collection-order 下跨文件 asyncio 状态可能使本循环
        处于已停止/已关闭状态（Event loop is closed / Task destroyed but pending），
        此时跨线程提交 _close() 会直接抛异常打爆 fixture teardown。收口改为容错：
        - 优先优雅 await close+wait_closed（serve_forever 随 wait_closed 正常返回）
        - 提交/等待失败（循环已关、线程已死、超时）一律吞掉，改走强制停循环线程
        - join 收尾（daemon 线程随进程退出回收）
        """
        if self._server is not None and self._loop is not None:
            try:
                async def _close():
                    self._server.close()
                    await self._server.wait_closed()
                asyncio.run_coroutine_threadsafe(_close(), self._loop).result(timeout=5)
            except Exception:
                # 循环已关 / 线程已死 / 超时：走兜底强制停循环线程
                pass
            if self._thread is not None and self._thread.is_alive():
                try:
                    self._loop.call_soon_threadsafe(self._loop.stop)
                except Exception:
                    pass
        if self._thread is not None:
            self._thread.join(timeout=5)
        # 收口：循环不再被线程引用后显式关闭，杜绝未回收循环/挂起任务跨文件泄漏
        # （全量 collection-order 下 websockets-asyncio teardown ERROR 的污染源）
        if self._loop is not None and not self._loop.is_closed():
            try:
                self._loop.close()
            except Exception:
                pass


@pytest.fixture
def normal_server():
    server = FakeVendorRealtimeServer(mode='normal')
    server.start()
    yield server
    server.stop()


@pytest.fixture
def barge_in_server():
    server = FakeVendorRealtimeServer(mode='barge_in')
    server.start()
    yield server
    server.stop()


class TestConnectAndSession:
    def test_connect_and_close(self, normal_server):
        client = RealtimeWSClient(normal_server.url)
        assert client.connect() is True
        assert client.connected is True
        client.close()
        assert client.connected is False

    def test_connect_failure_returns_false(self):
        client = RealtimeWSClient('ws://127.0.0.1:1')
        assert client.connect() is False
        client.close()

    def test_pre_process_waits_session_updated(self, normal_server):
        client = RealtimeWSClient(normal_server.url)
        assert client.connect() is True
        assert client.pre_process({'voice': 'alloy'}) is True
        client.close()


class TestStreamRound:
    def test_normal_round_frames_and_output(self, normal_server):
        client = RealtimeWSClient(normal_server.url)
        assert client.connect() is True
        assert client.pre_process() is True

        client.send_audio_chunk(base64.b64encode(b'\x00\x01').decode('ascii'))
        client.commit_input()
        assert client.wait_ai_complete(start_timeout=5, end_timeout=5) is True

        output = client.output
        assert output['ai_complete'] is True
        # 3 × 2 字节 delta 拼接
        assert output['audio'] == b'\x01\x02' * 3
        types = [f['type'] for f in output['frame_results']]
        assert RealtimeFrameType.AI_AUDIO_DELTA.value in types
        assert RealtimeFrameType.AI_AUDIO_DONE.value in types
        # 首帧延迟：commit → 首个 delta
        assert output['latency_ms'] is not None and output['latency_ms'] >= 0
        client.close()

    def test_wait_ai_speaking_true_on_delta(self, normal_server):
        client = RealtimeWSClient(normal_server.url)
        client.connect()
        client.pre_process()
        client.send_audio_chunk(base64.b64encode(b'\x00\x01').decode('ascii'))
        client.commit_input()
        assert client.wait_ai_speaking(start_timeout=5) is True
        client.close()

    def test_barge_in_events_normalized(self, barge_in_server):
        client = RealtimeWSClient(barge_in_server.url)
        client.connect()
        client.pre_process()
        client.send_audio_chunk(base64.b64encode(b'\x00\x01').decode('ascii'))
        client.commit_input()
        # 服务器先推 delta（AI 开始说话）再推 speech_started + cancelled
        assert client.wait_ai_speaking(start_timeout=5) is True
        deadline = time.time() + 5
        seen_cancelled = False
        while time.time() < deadline:
            event = client.recv(timeout=0.5)
            if event.get('type') == RealtimeFrameType.RESPONSE_CANCELLED.value:
                seen_cancelled = True
                break
        assert client.barge_in_detected is True
        assert seen_cancelled is True
        output = client.output
        types = {f['type'] for f in output['frame_results']}
        assert RealtimeFrameType.USER_SPEECH_STARTED.value in types
        assert RealtimeFrameType.RESPONSE_CANCELLED.value in types
        client.close()


class TestEventListenerAndParse:
    def test_event_listener_receives_normalized_frames(self, normal_server):
        seen = []
        client = RealtimeWSClient(normal_server.url,
                                  event_listener=lambda f: seen.append(f))
        client.connect()
        client.pre_process()
        client.commit_input()
        client.wait_ai_complete(start_timeout=5, end_timeout=5)
        frame_types = [f['type'] for f in seen]
        assert RealtimeFrameType.SESSION_UPDATED.value in frame_types
        assert RealtimeFrameType.AI_AUDIO_DELTA.value in frame_types
        client.close()

    def test_error_event_payload(self, normal_server):
        client = RealtimeWSClient(normal_server.url)
        client.connect()
        # 直接注入原始 error 事件走归一化路径
        normalized = client._parse_event(
            {'type': 'error', 'error': {'message': 'boom'}, 'ts': time.time()})
        assert normalized['type'] == RealtimeFrameType.ERROR.value
        assert normalized['payload'] == {'message': 'boom'}
        client.close()

    def test_unknown_event_passthrough(self, normal_server):
        client = RealtimeWSClient(normal_server.url)
        normalized = client._parse_event({'type': 'vendor.custom', 'ts': time.time()})
        assert normalized['type'] == 'vendor.custom'
        client.close()

    def test_recv_timeout_semantics(self, normal_server):
        client = RealtimeWSClient(normal_server.url)
        client.connect()
        event = client.recv(timeout=0.2)
        assert event['type'] == 'recv_timeout'
        client.close()


class TestCrossRoundDone:
    """跨轮迟到 done 回归：上一轮完成事件不得污染下一轮完成判定。

    环境理解第二轮 AI 回复被截断为单帧（341ms）即此根因：上一轮
    response.done 在下一轮才被消费，把下一轮首帧后立即标记为已完成。
    """

    def test_stale_done_after_round_reset_is_ignored(self):
        client = RealtimeWSClient('ws://127.0.0.1:1')
        base = time.time()
        # 第一轮：delta → done 正常完成
        client._parse_event({'type': 'response.audio.delta',
                             'delta': 'AAAA', 'ts': base})
        client._parse_event({'type': 'response.audio.done', 'ts': base + 0.1})
        assert client.output['ai_complete'] is True
        # 轮次边界重置后，上一轮迟到的 response.done 不得置完成
        client.reset_round_state()
        assert client.output['ai_complete'] is False
        client._parse_event({'type': 'response.done', 'ts': base + 0.2})
        assert client.output['ai_complete'] is False
        # 第二轮自己的 delta → done 才生效
        client._parse_event({'type': 'response.audio.delta',
                             'delta': 'AAAA', 'ts': base + 1.0})
        assert client.output['ai_complete'] is False
        client._parse_event({'type': 'response.audio.done', 'ts': base + 1.1})
        assert client.output['ai_complete'] is True

    def test_wait_ai_complete_does_not_stop_at_stale_done(self):
        client = RealtimeWSClient('ws://127.0.0.1:1')
        base = time.time()
        # 队首是上一轮迟到的 done，其后再是第二轮完整的两帧 + done
        for event in (
            {'type': 'response.done', 'ts': base},
            {'type': 'response.audio.delta',
             'delta': base64.b64encode(b'\x01\x02').decode('ascii'),
             'ts': base + 0.1},
            {'type': 'response.audio.delta',
             'delta': base64.b64encode(b'\x03\x04').decode('ascii'),
             'ts': base + 0.2},
            {'type': 'response.audio.done', 'ts': base + 0.3},
        ):
            client._event_queue.put(event)
        assert client.wait_ai_complete(start_timeout=2, end_timeout=2) is True
        assert client.output['ai_complete'] is True
        # 迟到的 done 不得让等待在首帧后提前返回（旧实现只收到 1 帧）
        assert client.output['audio'] == b'\x01\x02\x03\x04'

    def test_interruption_round_ignores_prev_reply_tail_before_commit(self):
        """DD195 回归：打断轮推流期间上一轮尾音 + done 不得认作本轮完成。"""

        class _FakeWS:
            def send(self, _data):
                pass

        client = RealtimeWSClient('ws://127.0.0.1:1')
        client._ws = _FakeWS()
        client.begin_round(interruption=True)
        base = time.time()
        # 上一轮被打断的回复尾音与 done 在推流期间到达（先于本轮 commit）
        client._parse_event({'type': 'response.audio.delta',
                             'delta': base64.b64encode(b'\x01\x02').decode('ascii'),
                             'ts': base})
        client._parse_event({'type': 'response.audio.done', 'ts': base + 0.01})
        assert client.output['ai_complete'] is False
        # commit 后基线落为真实时间：之前音频全部归 before，仍未完成
        client.commit_input()
        assert client.output['ai_complete'] is False
        assert client.ai_audio_split == {'before': 2, 'after': 0}
        gate = client._reply_gate_ts
        # 本轮新回复：created → delta → done 才置完成
        client._parse_event({'type': 'response.created', 'ts': gate + 0.01})
        client._parse_event({'type': 'response.audio.delta',
                             'delta': base64.b64encode(b'\x03\x04').decode('ascii'),
                             'ts': gate + 0.02})
        client._parse_event({'type': 'response.audio.done', 'ts': gate + 0.03})
        assert client.output['ai_complete'] is True
        assert client.ai_audio_split == {'before': 2, 'after': 2}
