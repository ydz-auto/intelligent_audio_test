# -*- coding: utf-8 -*-
"""任务 541 第二轮修复回归：顺延轮的打断基线 / 完成态继承 / 是否真恢复

覆盖：
- `reset_barge_in_baseline` 清 commit 基线与 ai_complete（不沿用上一轮）
- 打断延迟从本轮 commit 起算，不再把上一轮时长算进来
- 打断信号（speech_started / response_cancelled）记录时刻，用于「之后是否还有音频」
- 迟到事件仍按基线过滤
- 执行器 `_renewed_after_barge`：打断信号之后没有新音频 → 不算恢复
"""
import os
import base64

import pytest

os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

from api_test_service.infrastructure.adapters.realtime.transport.v1.realtime_ws_client import (
    RealtimeWSClient,
)
from api_test_service.application.realtime_round_driver import _renewed_after_barge


def _client() -> RealtimeWSClient:
    return RealtimeWSClient('ws://stub')


def _audio_delta(client, ts):
    client._parse_event({
        'type': 'response.audio.delta',
        'delta': base64.b64encode(b'\x01\x02').decode(),
        'ts': ts,
    })


def _speech(client, ts):
    client._parse_event({'type': 'input_audio_buffer.speech_started', 'ts': ts})


def _cancel(client, ts):
    client._parse_event({'type': 'response.cancelled', 'ts': ts})


def _done(client, ts):
    client._parse_event({'type': 'response.audio.done', 'ts': ts})


def test_reset_barge_in_baseline_clears_commit_and_complete():
    c = _client()
    c._commit_ts = 100.0          # 上一轮的 commit
    c._ai_complete = True         # 上一轮回复已完成
    c._speech_started_ts = 101.0
    c._barge_in_ts = 101.0
    c.barge_in_latency_ms = 1000

    c.reset_barge_in_baseline()

    assert c._commit_ts is None
    assert c._ai_complete is False
    assert c._speech_started_ts is None
    assert c._barge_in_ts is None
    assert c.barge_in_latency_ms is None
    assert c.barge_in_detected is False


def test_barge_in_latency_uses_new_round_commit():
    c = _client()
    c._commit_ts = 100.0
    c.reset_barge_in_baseline()
    # 进入本轮后 mark_commit 生效（此前是 no-op）
    c._commit_ts = 200.0
    _speech(c, 201.25)
    assert c.barge_in_detected is True
    assert c.barge_in_latency_ms == 1250
    assert c.barge_in_ts == 201.25


def test_barge_in_ts_recorded_from_response_cancelled():
    c = _client()
    _cancel(c, 300.0)
    assert c.barge_in_detected is True
    assert c.barge_in_ts == 300.0


def test_stale_speech_before_new_baseline_is_ignored():
    c = _client()
    c._commit_ts = 200.0
    _speech(c, 199.0)  # 上一轮迟到事件
    assert c.barge_in_detected is False
    assert c.barge_in_ts is None
    _speech(c, 200.5)
    assert c.barge_in_detected is True


def test_has_audio_after_signal():
    c = _client()
    _audio_delta(c, 100.0)
    _audio_delta(c, 105.0)
    _speech(c, 103.0)
    assert c.has_audio_after(c.barge_in_ts) is True
    assert c.has_audio_after(106.0) is False
    assert c.has_audio_after(None) is False


def test_renewed_requires_audio_after_barge_signal():
    class _Fake:
        def __init__(self, barge_ts, audio_after):
            self.barge_in_ts = barge_ts
            self._after = audio_after

        def has_audio_after(self, ts):
            return self._after

    # 打断前就说完、之后没有新音频 → 不算恢复（DD105 假阳性场景）
    assert _renewed_after_barge(_Fake(13.9, False), True) is False
    # 打断后确实又有音频 → 算恢复
    assert _renewed_after_barge(_Fake(13.9, True), True) is True
    # wait_ai_complete 本身没等到完成 → 仍然是 False
    assert _renewed_after_barge(_Fake(13.9, True), False) is False


def test_renewed_keeps_legacy_semantics_for_clients_without_baseline():
    class _Legacy:
        pass

    assert _renewed_after_barge(_Legacy(), True) is True
    assert _renewed_after_barge(_Legacy(), False) is False
