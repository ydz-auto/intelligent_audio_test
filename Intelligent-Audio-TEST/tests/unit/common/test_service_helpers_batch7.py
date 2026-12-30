# -*- coding: utf-8 -*-
"""补齐低覆盖率模块单测：realtime_session_executor/helpers 与 api_crud_service/helpers。"""
import os

os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

from api_test_service.core.realtime_session_executor import helpers as rth
from api_test_service.application.api_crud_service import helpers as crh


# ---------------------------------------------------------------- realtime helpers

def test_render_placeholders_nested_and_none_context():
    assert rth._render_placeholders('{{a}}', None) == '{{a}}'
    assert rth._render_placeholders(
        {'x': '{{a}}', 'y': ['{{b}}', {'z': '{{a}}-{{b}}'}]}, {'a': 1, 'b': 2}
    ) == {'x': '1', 'y': ['2', {'z': '1-2'}]}
    assert rth._render_placeholders(5, {'a': 1}) == 5


def test_plan_paced_chunks_edge_cases():
    pcm = b'\x00' * 20
    # 零/负 size 跳过；pcm 用尽后 break；剩余尾巴紧接
    plan, cursor = rth._plan_paced_chunks(pcm, [(0, 0), (0, -1), (0, 8)], 8000, 0.0)
    assert len(plan) == 2
    assert plan[0][0] == 0 and len(plan[0][1]) == 8
    assert plan[1][0] == 8 and len(plan[1][1]) == 12
    assert cursor == 20

    # 负时间戳被钳到 0
    plan, _ = rth._plan_paced_chunks(b'\x00' * 4, [(-1.0, 4)], 8000, 0.0)
    assert plan[0][0] == 0

    # chunk 超出 pcm 时 break，不再追加尾巴
    plan, cursor = rth._plan_paced_chunks(b'\x00' * 4, [(0, 8)], 8000, 0.0)
    assert len(plan) == 1 and len(plan[0][1]) == 4 and cursor == 4


def test_ai_burst_ranges_merges_adjacent_and_skips_invalid_rate():
    assert rth._ai_burst_ranges([], 8000) == []
    assert rth._ai_burst_ranges([(0, b'\x00' * 10)], 0) == []
    # 相邻两块间隔很小 → 合并为一段
    one = rth._ai_burst_ranges([(0, b'\x00' * 160), (160, b'\x00' * 160)], 8000)
    assert len(one) == 1
    # 间隔足够大 → 拆成两段
    two = rth._ai_burst_ranges([(0, b'\x00' * 160), (5000, b'\x00' * 160)], 8000)
    assert len(two) == 2


def test_timeline_segments_burst_cross_reply_boundary():
    timeline = {'rounds': [{
        'question_text': ' 用户\n 问题 ',
        'input_start_ms': 0, 'input_end_ms': 1000,
        'ai_start_ms': 2000, 'ai_segments_ms': [
            [2000, 2500],
            [2800, 3200],
            'bad', [None, 1], [5, 5],
        ],
        'reply_texts': ['第一句。第二句。', '第三句。第四句。'],
        'reply_audio_ms': [1000, 1000],
    }]}
    segs = rth.timeline_segments(timeline)
    assert segs[0] == {'speaker': 'user', 'start': 0.0, 'end': 1.0, 'text': '用户 问题'}
    ai = [s for s in segs if s['speaker'] == 'ai']
    # 第二个 burst 跨 3.0s 边界被拆成两段，共 3 段
    assert len(ai) == 3
    assert ai[0]['start'] == 2.0 and ai[0]['end'] == 2.5
    assert ai[1]['end'] == 3.0
    assert ai[2]['start'] == 3.0 and ai[2]['end'] == 3.2
    assert all(s['text'] for s in ai)


def test_timeline_segments_single_reply_multi_bursts_and_no_text():
    timeline = {'rounds': [{
        'ai_segments_ms': [[0, 500], [1000, 1500]],
        'reply_texts': ['第一段文字。第二段文字。'],
    }]}
    segs = rth.timeline_segments(timeline)
    assert len(segs) == 2
    assert all(s['speaker'] == 'ai' and s['text'] for s in segs)

    no_text = rth.timeline_segments({'rounds': [{
        'ai_segments_ms': [[0, 500], [1000, 1500]],
        'reply_texts': [],
        'reply_text': '',
    }]})
    assert [(s['start'], s['end'], s['text']) for s in no_text] == [
        (0.0, 0.5, ''), (1.0, 1.5, '')]


def test_timeline_segments_matching_and_mismatched_reply_counts():
    # reply_texts 数量 == bursts 数量：一一对应
    matched = rth.timeline_segments({'rounds': [{
        'ai_segments_ms': [[0, 500], [1000, 1500]],
        'reply_texts': ['回复一。', '回复二。'],
    }]})
    assert [s['text'] for s in matched] == ['回复一。', '回复二。']

    # 数量对不上：合并文本后按片段时长拆分
    mismatched = rth.timeline_segments({'rounds': [{
        'ai_segments_ms': [[0, 500], [1000, 1500]],
        'reply_texts': ['甲。乙。', '丙。丁。', '戊。'],
    }]})
    assert len(mismatched) == 2
    assert all(s['text'] for s in mismatched)


def test_timeline_segments_fallback_ai_window_and_invalid_user_window():
    timeline = {'rounds': [
        {
            'input_start_ms': 1000, 'input_end_ms': 500,
            'ai_start_ms': 1000, 'ai_end_ms': 2000,
            'reply_texts': ['回答 ', '内容'],
        },
        {'input_start_ms': None, 'input_end_ms': None},
    ]}
    segs = rth.timeline_segments(timeline)
    assert segs == [{'speaker': 'ai', 'start': 1.0, 'end': 2.0, 'text': '回答 内容'}]
    assert rth.timeline_segments({}) == []


# ---------------------------------------------------------------- api_crud helpers

def test_validate_ms_field_branches():
    assert crh._validate_ms_field({'k': None}, 'k', 10) == ''
    assert '整数毫秒' in crh._validate_ms_field({'k': True}, 'k', 10)
    assert '必须在' in crh._validate_ms_field({'k': -1}, 'k', 10)


def test_validate_sse_config_all_branches():
    assert crh.validate_sse_config('bad') is None
    assert crh.validate_sse_config({'sse': None}) is None
    assert 'JSON 对象' in crh.validate_sse_config({'sse': []})
    assert '非法' in crh.validate_sse_config({'sse': {'unknown': 1}})
    assert '非空字符串' in crh.validate_sse_config({'sse': {'event_name_field': ''}})
    assert '必须为整数毫秒' in crh.validate_sse_config({'sse': {'idle_timeout_ms': '1'}})
    assert '必须在' in crh.validate_sse_config({'sse': {'max_duration_ms': 0}})
    assert '必须在' in crh.validate_sse_config({'sse': {'retry_ms': -1}})
    assert '必须为布尔值' in crh.validate_sse_config({'sse': {'reconnect_enabled': 1}})
    assert '重连次数上限' in crh.validate_sse_config({'sse': {'max_reconnect_attempts': True}})
    assert '重连次数上限' in crh.validate_sse_config({'sse': {'max_reconnect_attempts': 999}})
    assert '请求参数' in crh.validate_sse_config({'sse': {'params': []}})
    assert crh.validate_sse_config({'sse': {
        'event_name_field': 'data',
        'idle_timeout_ms': 1000,
        'max_duration_ms': 2000,
        'retry_ms': 100,
        'reconnect_enabled': True,
        'max_reconnect_attempts': 1,
        'params': {},
    }}) is None


def test_validate_endpoint_data_branches():
    assert '无效的接口地址' in crh.validate_endpoint_data({'endpoint': 'not-a-url'})
    assert '无效的协议' in crh.validate_endpoint_data({'endpoint': 'ftp://host/x'})
    assert crh.validate_endpoint_data({'endpoint': 'ws://host/x'}) is None
    assert '最大超时时间' in crh.validate_endpoint_data({'max_timeout': 301})
    assert '最大音频时长' in crh.validate_endpoint_data({'max_audio_duration': 3601})
    assert crh.validate_endpoint_data({'delay_check': 'max_timeout'}) is None
    assert crh.validate_endpoint_data({'max_timeout': 30, 'max_audio_duration': 60, 'priority': 0}) is None


def test_validate_lane_combo_branches():
    assert crh.validate_lane_combo('invalid-protocol', True) is not None
    assert '必须为布尔值' in crh.validate_lane_combo('http', 'yes')
    assert crh.validate_lane_combo('websocket', True) is None


def test_validate_api_keys_branches():
    assert '必须是字符串数组' in crh.validate_api_keys('a')
    assert '非空字符串' in crh.validate_api_keys(['a', ' '])
    assert '元素不能重复' in crh.validate_api_keys([' a ', 'a'])
    assert crh.validate_api_keys([]) is None
