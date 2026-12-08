# -*- coding: utf-8 -*-
"""Realtime 轮次驱动（TransportDriver）单元测试。

覆盖二期接线契约：打断轮在 mark_commit 之前排空已到达事件，避免上一轮遗留的
user_speech_started 被传输层迟到过滤误丢（barge-in 漏检）；以及渲染失败时
执行层 success 只表示流程失败的收敛口径。
"""
import time
from types import SimpleNamespace

from api_test_service.application.realtime_round_driver import (
    RealtimeRoundContext,
    RealtimeVoiceLlmRoundDriver,
)
from api_test_service.domain.services.voice_llm_round_plan_builder import (
    build_voice_llm_round_plan,
)
from shared.models.common_enums import RealtimeRoundMode


class _FakeClient:
    """最小 Realtime 客户端替身：模拟 commit 基线后的迟到事件过滤。"""

    def __init__(self):
        self.output = {
            'audio': bytearray(b'\x00\x01' * 10), 'frame_results': [],
            'text': 'ok', 'latency_ms': 3, 'ai_complete': False,
            'barge_in_detected': False, 'barge_in_latency_ms': None,
        }
        self._events = [{'type': 'user_speech_started'},
                        {'type': 'response_cancelled'}]
        self._commit_ts = None
        self.committed = False
        self.chunks = []

    def recv(self, timeout=None):
        if not self._events:
            return {'type': 'recv_timeout'}
        event = self._events.pop(0)
        # 与 RealtimeWSClient 一致：commit 之前到达的语音事件才计 barge-in，
        # commit 之后才解析到的旧事件按迟到丢弃
        if (event['type'] in ('user_speech_started', 'response_cancelled')
                and self._commit_ts is None):
            self.output['barge_in_detected'] = True
        return event

    def mark_commit(self):
        self._commit_ts = time.time()

    def send_audio_chunk(self, chunk_b64):
        self.chunks.append(chunk_b64)

    def commit_input(self):
        self.committed = True

    def wait_ai_speaking(self, start_timeout=None, stop_check=None):
        return True

    def wait_ai_complete(self, start_timeout=None, end_timeout=None,
                         stop_check=None):
        self.output['ai_complete'] = True
        return True


def _driver(round_config):
    return RealtimeVoiceLlmRoundDriver(
        cfg=lambda key, default: {
            'chunk_duration_ms': 0,
            'barge_in_window_seconds': 0.05,
            'ai_start_fallback_seconds': 1,
            'ai_start_timeout_seconds': 1,
            'ai_complete_timeout_seconds': 1,
        }.get(key, default),
        handle_control=lambda task_id: None,
        stop_check=lambda task_id: None,
        render_chunks=lambda *args: iter([
            SimpleNamespace(sequence=0, data_b64='eA==', message=''),
        ]),
        resolve_interrupt_cfg=lambda rd, api, case, key, default:
            (rd or {}).get(key, default),
        resolve_pacing=lambda api, case: SimpleNamespace(
            effective_fallback_end_timeout=lambda default: default),
        pacing_gate=lambda client, pacing, task_id: 'pass',
    )


def _run_interruption():
    round_config = {'round_number': 2, 'interruption_delay_ms': 1}
    client = _FakeClient()
    ctx = RealtimeRoundContext(
        client=client, api_config=SimpleNamespace(id=7),
        round_config=round_config, round_number=2, task_id='T1',
        case_config={}, round_mode=RealtimeRoundMode.INTERRUPTION.value)
    observation = _driver(round_config).run(ctx)
    return observation, client


def test_pending_speech_events_detected_as_barge_in():
    """commit 前已到达的语音事件必须计为 barge-in（迟到过滤前先排空）。"""
    observation, client = _run_interruption()
    assert observation.barge_in_detected is True
    assert client.committed is True
    assert observation.metadata['result']['barge_in_detected'] is True
    assert observation.metadata['result']['success'] is True


def test_render_failure_marks_flow_failed():
    """渲染失败：执行层 success=False（流程未跑完），无音频产出。"""
    round_config = {'round_number': 2, 'interruption_delay_ms': 1}
    driver = _driver(round_config)
    driver._render_chunks = lambda *args: iter([
        SimpleNamespace(sequence=-1, data_b64='', message='断流'),
    ])
    client = _FakeClient()
    ctx = RealtimeRoundContext(
        client=client, api_config=SimpleNamespace(id=7),
        round_config=round_config, round_number=2, task_id='T1',
        case_config={}, round_mode=RealtimeRoundMode.INTERRUPTION.value)
    observation = driver.run(ctx)
    assert observation.success is False
    assert '断流' in observation.metadata['result']['error']
    assert client.chunks == []


def test_plan_skips_when_ai_not_started():
    """模型未按 timing 开口：计划策略为跳过本轮而非判执行失败。"""
    plan = build_voice_llm_round_plan({'round_number': 1})
    assert plan.on_ai_not_started == 'skip'
