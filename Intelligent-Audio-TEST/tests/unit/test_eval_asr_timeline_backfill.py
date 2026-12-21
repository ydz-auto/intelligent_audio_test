# -*- coding: utf-8 -*-
"""评估 ASR 文本回填 STM/RTTM 统一能力单测。"""
import os

os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')
os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')

from shared.utils.eval_asr_timeline_backfill import (
    backfill_result_payloads,
    extract_asr_entries,
    fill_stm_text_with_asr,
)


def _dim_rows():
    words = [
        {'speaker': 'user', 'start': 0.1, 'end': 0.4, 'text': '你'},
        {'speaker': 'user', 'start': 0.4, 'end': 0.8, 'text': '好'},
        {'speaker': 'model', 'start': 1.2, 'end': 1.5, 'text': '在'},
        {'speaker': 'model', 'start': 1.5, 'end': 1.9, 'text': '的'},
        # 第二轮（全局时间 10s+）
        {'speaker': 'user', 'start': 10.1, 'end': 10.5, 'text': '问'},
        {'speaker': 'model', 'start': 11.2, 'end': 11.8, 'text': '答'},
    ]
    return [{
        'dimension_id': 72,
        'round_number': None,
        'api_raw_response': {
            'full_timeline_input': {'full_word_timeline': words},
            'interaction_text': '',
        },
    }]


def test_extract_words_and_fill_stm_preserves_existing_text():
    entries = extract_asr_entries(_dim_rows())
    stm = (
        'livechat 1 user 0.000 1.000\n'
        'livechat 1 ai 1.000 2.000 已有回复\n'
    )
    out = fill_stm_text_with_asr(stm, entries, offset_sec=0.0)
    assert out is not None
    assert out['stm_hyp'].splitlines() == [
        'livechat 1 user 0.000 1.000 你好',
        'livechat 1 ai 1.000 2.000 已有回复',
    ]
    assert 'livechat 1 user 0.000 1.000 你好' in out['rttm_hyp'] or '你好' in out['rttm_hyp']


def test_e2e_rounds_offset_backfill():
    algo_result = {
        'rounds': [
            {'output': {
                'start_ms': 1000000, 'first_frame_ms': 1001200,
                'stm_hyp': 'livechat 1 user 0.000 1.000\nlivechat 1 ai 1.000 2.000',
                'rttm_hyp': '',
                'question': '', 'answer': '',
            }},
            {'output': {
                'start_ms': 1010000, 'first_frame_ms': 1011200,
                'stm_hyp': 'livechat 1 user 0.000 1.000\nlivechat 1 ai 1.000 2.000',
                'rttm_hyp': '',
                'question': '', 'answer': '',
            }},
        ],
    }
    result_data = {'algorithm_results': [
        {'param_code': 'stm_hyp@round:1', 'value': algo_result['rounds'][0]['output']['stm_hyp']},
        {'param_code': 'stm_hyp@round:2', 'value': algo_result['rounds'][1]['output']['stm_hyp']},
    ]}
    assert backfill_result_payloads(result_data, algo_result, _dim_rows()) is True
    out1 = algo_result['rounds'][0]['output']
    out2 = algo_result['rounds'][1]['output']
    assert out1['stm_hyp'].splitlines()[0].endswith('你好')
    assert out1['stm_hyp'].splitlines()[1].endswith('在的')
    assert out2['stm_hyp'].splitlines()[0].endswith('问')
    assert out2['stm_hyp'].splitlines()[1].endswith('答')
    assert out1['question'] == '你好' and out1['answer'] == '在的'
    assert result_data['algorithm_results'][0]['value'] == out1['stm_hyp']


def test_interaction_text_fallback():
    rows = [{
        'api_raw_response': {
            'interaction_text': 'query [0:00; 0:02]你好\nanswer [0:03; 0:05]在的\n',
        },
    }]
    entries = extract_asr_entries(rows)
    assert entries[0]['speaker'] == 'user' and entries[0]['text'] == '你好'
    stm = 'livechat 1 user 0.000 2.000\nlivechat 1 ai 3.000 5.000\n'
    out = fill_stm_text_with_asr(stm, entries)
    assert out['stm_hyp'].splitlines() == [
        'livechat 1 user 0.000 2.000 你好',
        'livechat 1 ai 3.000 5.000 在的',
    ]
