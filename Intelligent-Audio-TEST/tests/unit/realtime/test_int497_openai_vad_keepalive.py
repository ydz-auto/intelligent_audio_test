# -*- coding: utf-8 -*-
"""OpenAI Realtime 传输的 VAD 静音保活单测。

背景：server_vad / smart_turn 模式下厂商忽略 ``input_audio_buffer.commit``
（官方文档：仅 push-to-talk 生效），且服务端 VAD 依赖持续上行音频累计静音
才能判 ``speech_stopped``。平台每轮推完音频即停发时，模型收不到收尾信号、
不回复，只能等首包超时判失败（任务 540 实证：speech_stopped 直到下一轮音频
到达才出现）。传输层因此在会话确认且 turn_detection 启用后启动静音保活，
真实推流期间自动让位。
"""
import base64
import time

from api_test_service.infrastructure.adapters.realtime.openai.v1 import (
    OpenAIRealtimeWSClient,
)


class _RecordingClient(OpenAIRealtimeWSClient):
    """替换底层 WS：记录上行报文，不建立真实连接。"""

    def __init__(self, **kwargs):
        super().__init__('ws://stub', **kwargs)
        self.sent = []

    @property
    def connected(self):
        return True

    def _send_json(self, data):
        self.sent.append(data)


def _silence_appends(client):
    """只挑出保活静音帧（排除真实推流的音频块）。"""
    return [
        msg for msg in client.sent
        if msg.get('type') == 'input_audio_buffer.append'
        and msg.get('audio') == client._silence_b64
    ]


def test_vad_flag_detection():
    """turn_detection 为对象才启用保活；null / 缺失 / 仅 first_frame 兜底。"""
    assert OpenAIRealtimeWSClient._vad_enabled(
        {'turn_detection': {'type': 'server_vad'}}, None) is True
    assert OpenAIRealtimeWSClient._vad_enabled(
        {'turn_detection': None}, None) is False
    assert OpenAIRealtimeWSClient._vad_enabled({}, {'session': {}}) is False
    assert OpenAIRealtimeWSClient._vad_enabled(
        {}, {'session': {'turn_detection': {'type': 'smart_turn_v2'}}}) is True
    assert OpenAIRealtimeWSClient._vad_enabled({'turn_detection': None},
                                               {'session': {}}) is False


def test_silence_keepalive_after_idle():
    """上行空闲超过 1.5 个 chunk 后自动补静音（内容全 0、按输入采样率换算）。"""
    client = _RecordingClient(chunk_duration_ms=20, input_sample_rate=16000)
    client._start_keepalive()
    try:
        deadline = time.time() + 2.0
        while time.time() < deadline and not _silence_appends(client):
            time.sleep(0.01)
    finally:
        client.close()
    appends = _silence_appends(client)
    assert appends, '上行空闲后应补静音帧'
    payload = base64.b64decode(appends[0]['audio'])
    assert len(payload) == int(16000 * 0.02) * 2
    assert set(payload) == {0}


def test_keepalive_defers_during_streaming():
    """真实推流期间保活让位：chunk 间隔内不插入静音帧。"""
    client = _RecordingClient(chunk_duration_ms=200, input_sample_rate=16000)
    client._start_keepalive()
    try:
        client.send_audio_chunk(base64.b64encode(b'\x00\x00' * 160).decode())
        time.sleep(0.1)  # < 1.5 × 200ms
        assert _silence_appends(client) == []
    finally:
        client.close()
