# -*- coding: utf-8 -*-
"""第二批拆分纯函数辅助单测（覆盖 algorithm/audio/api_gateway/api_test/auth/transfer/e2e/analysis）。"""
import os
from types import SimpleNamespace

import numpy as np
import pytest

os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

from algorithm_service.infrastructure.persistence.config_cache import helpers as cc
from audio_service.infrastructure.audio.audio_driver import helpers as ad
from api_gateway.application.services.testcase.testcase_export_service import helpers as ex
from api_test_service.core.realtime_session_executor import helpers as rt
from auth_service.application.handlers.auth_handlers import helpers as ah
from transfer_agent.application.handlers.transfer_handlers import helpers as th
from e2e_test_service.application.services.e2e_executor import helpers as e2e
from analysis_service.application.services.analysis_runner import helpers as an
from shared.models.common_enums import AuthErrorCode, TransferStatus


# ---------------------------------------------------------------- config_cache

def test_config_cache_merge_helpers():
    assert cc._api_param_merge_key({'direction': 'in', 'code': 'a'}) == ('in', 'a')
    assert cc._mapping_merge_key({'source': 's', 'source_param': 'p', 'dimension_id': 3}) == ('s', 'p', 3)

    rows = [
        {'id': 1, 'api_id': None, 'code': 'a', 'v': 'algo'},
        {'id': 2, 'api_id': None, 'code': 'b', 'v': 'algo-b'},
        {'id': 3, 'api_id': 9, 'code': 'a', 'v': 'api'},
        {'id': 4, 'api_id': 9, 'code': 'c', 'v': 'api-c'},
    ]
    key = lambda r: r['code']
    assert cc._merge_scoped_rows(rows, 'api_id', None, key) == [rows[0], rows[1]]
    merged = cc._merge_scoped_rows(rows, 'api_id', 9, key)
    assert [r['code'] for r in merged] == ['a', 'b', 'c']
    assert merged[0]['v'] == 'api'
    assert cc._merge_level_rows(rows, 9, key) == merged

    profile = [{'id': 10, 'code': 'a', 'v': 'profile'}, {'id': 11, 'code': 'b', 'v': 'profile-b'}]
    overrides = [{'id': 20, 'code': 'a', 'v': 'override'}]
    scoped = cc._resolve_scope_rows(profile, overrides, key)
    assert [r['v'] for r in scoped] == ['override', 'profile-b']

    mapping_rows = [
        {'id': 1, 'api_id': None, 'source': 's', 'source_param': 'a', 'dimension_id': 1, 'v': 'algo'},
        {'id': 2, 'api_id': 9, 'source': 's', 'source_param': 'a', 'dimension_id': 1, 'v': 'api'},
    ]
    assert cc._merge_mapping_buckets({'x': mapping_rows}, 9)['x'] == [mapping_rows[1]]


def test_config_cache_tag_resolved_layers():
    profile = [{'id': 1, 'code': 'a'}, {'id': 2, 'code': 'b'}]
    override = [{'id': 1, 'code': 'a'}]
    resolved = [{'id': 99, 'code': 'a'}, {'id': 99, 'code': 'b'}, {'id': 99, 'code': 'c'}]
    tagged = cc._tag_resolved_layers(resolved, profile, override)
    assert [t['resolved_from'] for t in tagged] == [
        cc.ParamResolvedFrom.DEVICE, cc.ParamResolvedFrom.PROFILE, cc.ParamResolvedFrom.ALGORITHM]
    assert tagged[1]['id'] is None and tagged[1]['profile_param_id'] == 99
    assert tagged[0]['id'] == 99


# ---------------------------------------------------------------- audio_driver

def test_audio_gain_from_frame_sq_means():
    assert ad.gain_from_frame_sq_means(np.array([]), -30.0, 0.1, -60.0) == (1.0, None)
    assert ad.gain_from_frame_sq_means(np.array([0.0, 0.0]), -30.0, 0.1, -60.0) == (1.0, None)
    # 满幅 int16 正弦近似：rms=32768 → 0dB，目标 -30dB → 增益 10^(-1.5)
    gain, rms_db = ad.gain_from_frame_sq_means(np.array([32768.0 ** 2]), -30.0, 0.1, -60.0)
    assert rms_db == pytest.approx(0.0)
    assert gain == pytest.approx(10 ** (-30.0 / 20.0))


def test_audio_gcd():
    assert ad.gcd(12, 18) == 6
    assert ad.gcd(7, 0) == 7


# ---------------------------------------------------------------- testcase export

def test_export_pure_helpers():
    item = {'id': 'c1', 'name': '用例一'}
    assert ex.build_audio_config_row(item, {'audio_id': 3, 'audio_name': 'a', 'play_order': 2}) == {
        'CASE_ID': 'c1', 'CASE_NAME': '用例一', 'AUDIO_ID': 3, 'AUDIO_NAME': 'a',
        'SPL': '', 'PLAYBACK_DEVICE_ID': '', 'PLAYBACK_DEVICE_NAME': '', 'PLAY_ORDER': 2,
    }
    assert ex.build_dimension_row(item, 5, {'name': '准确率', 'weight': 70}) == {
        'CASE_ID': 'c1', 'CASE_NAME': '用例一', 'DIMENSION_ID': 5,
        'DIMENSION_NAME': '准确率', 'DIMENSION_DISPLAY_NAME': '准确率',
        'WEIGHT': 70, 'THRESHOLD': 80,
    }
    assert ex.build_dimension_row(item, 5, None)['WEIGHT'] == 50
    assert ex.build_case_tag_row(item, {'tag_id': 7, 'tag_name': '标签'}) == {
        'CASE_ID': 'c1', 'CASE_NAME': '用例一', 'TAG_ID': 7, 'TAG_NAME': '标签'}

    assert ex.format_audio_details([
        {'audio_name': 'b', 'spl': '-20', 'playback_device_name': 'd2', 'play_order': 2},
        {'audio_name': 'a', 'spl': '-10', 'playback_device_name': 'd1', 'play_order': 1},
    ]) == ['[1] a(-10dB, 设备:d1)', '[2] b(-20dB, 设备:d2)']

    assert ex.normalize_source_md5({'md5': 'A' * 32}) == 'a' * 32
    assert ex.normalize_source_md5({'md5': 'xyz'}) is None
    assert ex.normalize_source_md5(None) is None

    assert ex.audio_relative_path('audios/dir/sub/name.wav', 'name', 'wav') == 'dir/sub/name.wav'
    assert ex.audio_relative_path('audios/flat.wav', 'flat', 'wav') == ''
    assert ex.resolve_audio_extension({'format': '.WAV'}) == 'wav'
    assert ex.resolve_audio_extension({'file_path': 'x/a.mp3'}) == 'mp3'
    assert ex.resolve_audio_extension({}) == 'bin'

    entry = ex.manifest_audio_entry({
        'id': 1, 'name': 'n', 'file': 'f', 'md5': 'm', 'size': 2,
        'format': 'wav', 'audio_type': '', 'source_md5': 's',
    })
    assert entry['audio_type'] == ex.DEFAULT_AUDIO_TYPE
    assert entry['source_md5'] == 's'
    assert set(ex.AUDIO_MANIFEST_KEYS) <= set(entry)

    assert ex.extract_dim_ids_from_list([{'id': 1}, 2, None]) == [1, 2]
    assert ex.get_dimension_ids([{'dimensionId': '3'}, {'id': 4}, 'bad']) == [3, 4]
    assert ex.case_audio_name_map({'audios': [{'audio_id': '2', 'audio_name': 'a'}, 'bad']}) == {2: 'a'}
    assert ex.resolve_audio_name(2, 'fallback', {2: 'mapped'}) == 'mapped'
    assert ex.resolve_audio_name(2, None, {}) == '未知音频'
    assert ex.build_export_filename('xlsx').startswith('testcases_export_')
    assert ex.format_cell_value(None) is None
    assert ex.format_cell_value(5) == 5


# ---------------------------------------------------------------- realtime executor

def test_realtime_placeholders_and_quota():
    assert rt._render_placeholders(
        {'a': '{{x}}', 'list': ['{{y}}', 1]}, {'x': '1', 'y': '2'}
    ) == {'a': '1', 'list': ['2', 1]}
    assert rt._is_quota_exceeded('error 45000292') is True
    assert rt._is_quota_exceeded('Quota exceeded') is True
    assert rt._is_quota_exceeded('invalid api key') is False
    assert rt._is_quota_exceeded(None) is False


def test_realtime_paced_chunks_and_bursts():
    pcm = b'\x00' * 16  # 8 samples @ 8000Hz → 1ms? rate=8000 → 1 sample = 0.125ms, 8 samples=1ms
    plan, cursor = rt._plan_paced_chunks(pcm, [(0.0, 8), (0.01, 8)], 8000, 0.0)
    assert len(plan) == 2
    assert plan[0][0] == 0
    assert plan[1][0] >= plan[0][0] + 8
    assert cursor == plan[1][0] + 8

    # 无 marks 时只剩尾巴不追加（plan 为空）
    assert rt._plan_paced_chunks(pcm, [], 8000, 0.0) == ([], 0)

    bursts = rt._ai_burst_ranges([(0, b'\x00' * 160), (5000, b'\x00' * 160)], 8000)
    assert len(bursts) == 2
    assert rt._ai_burst_ranges([], 8000) == []


def test_realtime_timeline_segments_basic():
    timeline = {'rounds': [{
        'input_start_ms': 0, 'input_end_ms': 1000, 'question_text': '你好',
        'ai_start_ms': 1000, 'ai_end_ms': 2000, 'reply_text': ' 回答 ',
    }]}
    segs = rt.timeline_segments(timeline)
    assert segs == [
        {'speaker': 'user', 'start': 0.0, 'end': 1.0, 'text': '你好'},
        {'speaker': 'ai', 'start': 1.0, 'end': 2.0, 'text': '回答'},
    ]


# ---------------------------------------------------------------- auth / transfer / e2e / analysis

def test_auth_helpers():
    from auth_service.domain.exceptions import AuthDomainError
    ah._raise_if(False, 'x', AuthErrorCode.INVALID_PARAMS)
    with pytest.raises(AuthDomainError):
        ah._raise_if(True, 'x', AuthErrorCode.INVALID_PARAMS)
    ah._validate_admin_password(None)
    ah._validate_admin_password('a' * 8)
    with pytest.raises(AuthDomainError):
        ah._validate_admin_password('short')


def test_transfer_helpers():
    class Pkg:
        transfer_id = 't1'
        ttl_seconds = 60

        def __init__(self):
            from datetime import datetime
            self.expires_at = datetime(2026, 1, 1)
            self.expired = False
            self.required = []

        def is_expired(self, now=None):
            return self.expired

        def _require(self, *statuses):
            self.required.append(statuses)

    pkg = Pkg()
    th.require_not_expired(pkg)
    th.require_transferring(pkg)
    assert pkg.required == [(TransferStatus.CREATED, TransferStatus.TRANSFERRING)]
    pkg.expired = True
    with pytest.raises(Exception):
        th.require_not_expired(pkg)


def test_e2e_helpers():
    assert e2e.as_switch_on(True) is True
    assert e2e.as_switch_on('是') is True
    assert e2e.as_switch_on('false') is False
    assert e2e.as_switch_on(None) is False

    ids = {1, 2}
    assert e2e.result_device_key({'device_id': '1'}, ids) == 1
    assert e2e.result_device_key({'device_sn': 'sn2'}, ids, {'sn2': 2}) == 2
    assert e2e.result_device_key({}, {3}) == 3
    assert e2e.result_device_key({}, ids) is None

    data = e2e.failed_round_data(2, {1: 'a', 2: 'b'})
    assert set(data) == {1, 2}
    assert data[1] == {'round': 2, 'input': {}, 'output': {}, 'latency': None, 'evaluation': {}}
    assert e2e.failed_round_data(1, {}) == {}

    state = e2e.empty_case_state()
    state['playback_timestamps'][1] = 'x'
    assert e2e.empty_case_state()['playback_timestamps'] == {}


def test_analysis_helpers():
    assert an._result_fingerprint_rows([{'id': 1, 'created_at': 't'}]) == [(1, 't')]
    assert an._dimension_fingerprint_rows({1: [{'id': 2, 'created_at': 't'}]}) == [(2, 't')]
    hint = an._agent_tool_hint(['task_diagnose', 'unknown'])
    assert 'task_diagnose' in hint and 'unknown' not in hint
    assert '不提供额外只读工具' in an._agent_tool_hint([])
    msg = an._agent_message([{'role': 'user', 'content': '内容'}], ['report_query'])
    assert '内容' in msg and 'report_query' in msg
