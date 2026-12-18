# -*- coding: utf-8 -*-
"""任务 541 根因回归：AI 时间轴逐 chunk 落位（保留打断停顿）

覆盖：
- burst 之间的真实停顿按到达时刻保留（旧实现连续铺满会压掉）
- 同一 burst 内到达早于上一块末尾 → 紧接，不重叠
- marks 覆盖不足时尾巴紧接最后一块，不丢音频
- 会话时间轴 ai_end_ms = 实际落位末尾（含停顿），不是「首帧 + 音频总长」
- 落位计划抛异常时逐轮回退旧连续铺满，时间轴不整体丢失
"""
import os
import wave
import io
from types import SimpleNamespace

import pytest

os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

from shared.infrastructure import storage as storage_mod
from api_test_service.core import realtime_session_executor as rt_mod
from api_test_service.core.realtime_session_executor import (
    RealtimeSessionExecutor,
    _plan_paced_chunks,
)

RATE = 1000  # 1 帧 = 1 样本 = 2 字节，便于用秒直接验算


def _pcm(n_frames: int) -> bytes:
    return bytes([1]) * (n_frames * 2)


def _api_cfg():
    return SimpleNamespace(audio_config={
        'input': {'sample_rate': RATE},
        'output': {'sample_rate': RATE},
    })


def test_pause_between_bursts_is_preserved():
    pcm = _pcm(10) + _pcm(10)  # 两次 10 帧的 burst
    marks = [(0.0, len(pcm) // 2), (2.0, len(pcm) // 2)]
    plan, end = _plan_paced_chunks(pcm, marks, RATE, t0=0.0)
    assert plan[0][0] == 0
    assert plan[1][0] == 2 * RATE * 2  # 2s 处的到达时刻原样保留
    assert end == plan[1][0] + 20


def test_burst_chunks_do_not_overlap():
    pcm = _pcm(10) + _pcm(10)
    marks = [(0.0, 20), (0.005, 20)]  # 第二块到达早于第一块末尾
    plan, _ = _plan_paced_chunks(pcm, marks, RATE, t0=0.0)
    assert plan[0][0] == 0
    assert plan[1][0] == 20  # 紧接上一块，不覆盖、不重叠


def test_tail_is_not_dropped_when_marks_are_short():
    pcm = _pcm(10) + _pcm(10)
    marks = [(0.0, 20)]  # 只标记了前 10 帧
    plan, end = _plan_paced_chunks(pcm, marks, RATE, t0=0.0)
    assert len(plan) == 2
    assert plan[1][0] == 20
    assert plan[0][1] + plan[1][1] == pcm  # 音频一字不丢
    assert end == 40


def _run_timeline(monkeypatch, timelines):
    saved = {}

    def _fake_save(buf, category, key, content_type=None, dual=False):
        saved[key] = buf
        return f'stub://{key}'

    monkeypatch.setattr(storage_mod.storage, 'save_bytes', _fake_save)
    fake_self = SimpleNamespace(_wav_bytes=RealtimeSessionExecutor._wav_bytes)
    timeline = RealtimeSessionExecutor._save_timeline_audios(
        fake_self, timelines, 541, 1, _api_cfg())
    return timeline, saved


def test_ai_end_ms_uses_actual_placement(monkeypatch):
    timelines = [{
        'round_number': 1,
        'input_marks': [(0.0, 200)],
        'input_pcm': _pcm(100),
        'input_end_ts': 0.1,
        # 0.5s 首帧，1.0s 处模型先停；1.5s 恢复 —— 停顿 0.5s 必须保留
        'ai_marks': [(0.5, 200), (1.5, 200)],
        'ai_pcm': _pcm(100) + _pcm(100),
    }]
    timeline, saved = _run_timeline(monkeypatch, timelines)
    meta = timeline['rounds'][0]
    assert meta['ai_start_ms'] == 500
    assert meta['ai_end_ms'] == 1600  # 1.5s 恢复 + 0.1s 音频
    # 停顿处切成两段真实语音，STM 不再压成一条连续色条
    assert meta['ai_segments_ms'] == [[500, 600], [1500, 1600]]

    wav_key = next(k for k in saved if 'timeline_ai' in k)
    with wave.open(io.BytesIO(saved[wav_key]), 'rb') as w:
        data = w.readframes(w.getnframes())
    # 落位：1000..1200 有音频，1200..3000 静音（停顿），3000..3200 恢复音频
    assert data[1000:1200] == _pcm(100)
    assert set(data[1200:3000]) == {0}
    assert data[3000:3200] == _pcm(100)


def test_falls_back_to_contiguous_when_planner_raises(monkeypatch):
    def _boom(*_a, **_kw):
        raise RuntimeError('planner failure')

    monkeypatch.setattr(rt_mod, '_plan_paced_chunks', _boom)
    timelines = [{
        'round_number': 1,
        'input_marks': [(0.0, 200)],
        'input_pcm': _pcm(100),
        'input_end_ts': 0.1,
        'ai_marks': [(0.5, 200), (1.5, 200)],
        'ai_pcm': _pcm(100) + _pcm(100),
    }]
    timeline, saved = _run_timeline(monkeypatch, timelines)
    # 回退旧行为：首帧 0.5s 起连续铺满，停顿被压掉
    assert timeline['rounds'][0]['ai_end_ms'] == 700
    assert timeline['rounds'][0]['ai_segments_ms'] == [[500, 700]]
    wav_key = next(k for k in saved if 'timeline_ai' in k)
    with wave.open(io.BytesIO(saved[wav_key]), 'rb') as w:
        data = w.readframes(w.getnframes())
    assert data[1000:1400] == _pcm(100) + _pcm(100)
