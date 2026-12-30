# -*- coding: utf-8 -*-
"""拆分出的纯函数模块回归锁（不改行为的重构护栏）。

覆盖：
- shared/agent_tools/intent_catalog.py（与 intent_tools 的导出一致）
- agent_service/application/orchestrator_helpers.py
- agent_service/application/tool_gateway_helpers.py
- task_service/application/task/cherry_pick_helpers.py
- device_service/.../xiaoyi_livechat/v1/helpers.py
"""
import json
import os
import wave
from types import SimpleNamespace

os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

import pytest

from agent_service.application.run_orchestrator import helpers as oh
from agent_service.application.tool_gateway import helpers as tgh
from shared.agent_tools import intent_tools
from shared.agent_tools.intent_tools import catalog as intent_catalog
from task_service.application.task.cherry_pick_service import helpers as cph
from device_service.infrastructure.drivers.harmony.xiaoyi_livechat.v1 import helpers as xyh


# ---------------------------------------------------------------- intent_catalog

def test_intent_catalog_is_single_source_for_intent_tools():
    assert intent_tools.INTENT_TOOLS is intent_catalog.INTENT_TOOLS
    assert intent_tools.ACTION_REQUIRED is intent_catalog.ACTION_REQUIRED
    assert intent_tools.CONDITIONAL_REQUIRED is intent_catalog.CONDITIONAL_REQUIRED
    names = [tool.name for tool in intent_catalog.INTENT_TOOLS]
    assert len(names) == len(set(names))
    assert all(tool.risk in intent_catalog.RISK_LEVELS
               for tool in intent_catalog.INTENT_TOOLS)


# ---------------------------------------------------------------- orchestrator_helpers

def test_parse_memo_accepts_plain_and_fenced_json():
    assert oh.parse_memo('{"goal": "g"}') == {'goal': 'g'}
    assert oh.parse_memo('```json\n{"goal": "g"}\n```') == {'goal': 'g'}
    assert oh.parse_memo('prefix {"goal": "g"} suffix') == {'goal': 'g'}
    assert oh.parse_memo('not json') is None
    assert oh.parse_memo('[1, 2]') is None
    assert oh.parse_memo('') is None


def test_has_permission_or_semantics_and_wildcard():
    assert oh.has_permission([], []) is True
    assert oh.has_permission(['task:read'], ['task:read', 'report:read']) is True
    assert oh.has_permission(['*'], ['anything']) is True
    assert oh.has_permission(['task:read'], ['report:read']) is False


def test_interval_union_seconds_merges_overlaps():
    assert oh.interval_union_seconds([]) == 0.0
    assert oh.interval_union_seconds([(0.0, 10.0)]) == pytest.approx(10.0)
    assert oh.interval_union_seconds([(0.0, 10.0), (5.0, 15.0)]) == pytest.approx(15.0)
    assert oh.interval_union_seconds([(0.0, 10.0), (20.0, 25.0)]) == pytest.approx(15.0)
    assert oh.interval_union_seconds([(0.0, 10.0), (2.0, 4.0), (8.0, 12.0)]) == pytest.approx(12.0)


def test_as_sandbox_tier_converges_unknown_to_none():
    from agent_service.domain.enums import SandboxTier
    assert oh.as_sandbox_tier(SandboxTier.T0_NONE) is SandboxTier.T0_NONE
    assert oh.as_sandbox_tier(SandboxTier.T0_NONE.value) is SandboxTier.T0_NONE
    assert oh.as_sandbox_tier('NOT_A_TIER') is None
    assert oh.as_sandbox_tier(None) is None


def test_scope_denial_covers_skill_and_discovered_tools():
    assert oh.scope_denial('memory_search', None, frozenset(), False) is None
    desc = SimpleNamespace(name='task_query')
    assert oh.scope_denial('task_query', desc, None, False) is None
    denied = oh.scope_denial('task_query', desc, frozenset({'report_query'}), False)
    assert denied and denied[0] == 'SKILL_TOOL_DENIED'
    assert oh.scope_denial('task_list', None, frozenset(), True) is None
    discovered_denied = oh.scope_denial('task_list', None, frozenset(), False)
    assert discovered_denied and discovered_denied[0] == 'SKILL_TOOL_DENIED'


def test_proposal_message_and_batch_object_label():
    assert '批准后才会执行' in oh.proposal_message([object()])
    multi = oh.proposal_message([object(), object()])
    assert '本批 2 张单' in multi and '全部批准后才会一次性执行' in multi

    batch = [
        SimpleNamespace(status='REJECTED', object_ref={'kind': 'case', 'ids': [1, 2]}),
        SimpleNamespace(status='APPROVED', object_ref={'kind': 'case', 'ids': [3]}),
    ]
    label = oh.batch_object_label(batch, {'REJECTED'})
    assert '本批 2 张审批单，1 张已结算' in label
    assert 'case 共 2 个（1、2）' in label


def test_approval_audit_aggregates_decided_actor_and_time():
    import datetime
    t1 = datetime.datetime(2026, 1, 1, 0, 0, 0)
    t2 = datetime.datetime(2026, 1, 1, 0, 0, 5)
    approvals = [
        SimpleNamespace(id=1, status='APPROVED', decided_at=t1, decided_by=7,
                        batch_id='b1', batch_index=1, batch_total=2),
        SimpleNamespace(id=2, status='APPROVED', decided_at=t2, decided_by=7,
                        batch_id='b1', batch_index=2, batch_total=2),
    ]
    audit = oh.approval_audit(approvals)
    assert audit['approval_id'] == 1
    assert audit['approval_ids'] == [1, 2]
    assert audit['batch_id'] == 'b1'
    assert audit['decided_by'] == 7
    assert audit['decided_at'] == t2.isoformat()

    cross = [approvals[0], SimpleNamespace(**{**approvals[1].__dict__, 'decided_by': 8})]
    assert oh.approval_audit(cross)['decided_by'] == [7, 8]


def test_idempotency_key_and_args_hash_are_stable():
    call = SimpleNamespace(tool_call_id='tc1', name='task_query')
    key = oh.idempotency_key('r1', 's1', call, 'h')
    assert key == 'r1:s1:tc1:task_query:h'
    assert len(oh.idempotency_key('r' * 300, 's', call, 'h')) == 255
    assert oh.args_hash({'b': 1, 'a': 2}) == oh.args_hash({'a': 2, 'b': 1})
    assert len(oh.args_hash({'a': 1})) == 64


def test_sandbox_detail_from_record_prefers_detail_field():
    rec = SimpleNamespace(result={'content': json.dumps({'detail': 'boom'})},
                          error='err', tool_call_id='tc1')
    assert oh.sandbox_detail_from_record(rec) == 'boom'
    rec2 = SimpleNamespace(result={'content': 'plain'}, error='err', tool_call_id='tc1')
    assert oh.sandbox_detail_from_record(rec2) == 'err'
    rec3 = SimpleNamespace(result={}, error=None, tool_call_id='tc1')
    assert oh.sandbox_detail_from_record(rec3) == ''


# ---------------------------------------------------------------- tool_gateway_helpers

def test_check_tool_scope_task_and_report():
    scope = {'task_ids': [1, 2], 'report_ids': [10, 11]}
    assert tgh.check_tool_scope('task_query', {'task_id': 1}, scope) is None
    assert '越权' in tgh.check_tool_scope('task_query', {'task_id': 9}, scope)
    assert '越权' in tgh.check_tool_scope('task_query', {}, scope)
    assert tgh.check_tool_scope('report_query', {'report_id': 10}, scope) is None
    assert '越权' in tgh.check_tool_scope('report_query', {'report_ids': [10, 99]}, scope)
    assert tgh.check_tool_scope('task_query', {'task_id': 9}, None) is None


def test_business_not_found_and_error_text_helpers():
    assert tgh._business_not_found(SimpleNamespace(payload={'code': 203})) is True
    assert tgh._business_not_found(SimpleNamespace(payload={'message': '资源未找到'})) is True
    assert tgh._business_not_found(SimpleNamespace(payload={'code': 400, 'message': 'bad'})) is False
    assert tgh._business_not_found(SimpleNamespace(payload=None)) is False

    internal = 'psycopg2.errors.UndefinedTable: relation "x" does not exist\nLINE 1: ...'
    assert tgh._plain_upstream_text(internal) == '服务内部错误，请稍后重试或联系管理员。'
    assert tgh._plain_upstream_text('  ok  ') == 'ok'
    assert tgh._upstream_error_text(500, internal) == (
        '目标接口返回 500：服务内部错误，请稍后重试或联系管理员。')
    assert tgh._upstream_error_text(404, '') == '目标接口返回 404'


def test_project_report_and_payload_parsers():
    data = {
        'id': 3, 'name': 'r', 'type': 'comparison', 'status': 'published',
        'summary': {'total_cases': 5, 'pass_rate': 0.8, 'resources': ['d1']},
        'summaries': [{'metadata': {'task_ids': [7, 8]}}],
    }
    projected = tgh._project_report(3, data)
    assert projected['report_id'] == 3
    assert projected['summary'] == {
        'total_cases': 5, 'completed_cases': None,
        'failed_cases': None, 'pass_rate': 0.8,
    }
    assert projected['resources'] == ['d1']
    assert projected['source_task_ids'] == [7, 8]

    assert tgh._envelope_items({'data': {'items': [1]}}) == [1]
    assert tgh._envelope_items({'data': {}}) is None
    assert tgh._algorithm_values({'data': {'algorithms': [{'value': 'a'}]}}) == {'a'}
    assert tgh._algorithm_values({'data': {}}) is None
    assert tgh._granted([], []) is True
    assert tgh._granted(['*'], ['x']) is True
    assert tgh._granted(['a'], ['b']) is False


def test_tool_result_constructors_and_status_mapping():
    call = SimpleNamespace(tool_call_id='tc', name='tool')
    ok = tgh.ok_result(call, 'done')
    assert ok.ok is True and ok.error_code == 'OK' and ok.content == 'done'
    fail = tgh.fail_result(call, tgh.INVALID_ARGUMENTS, 'bad')
    assert fail.ok is False and fail.error_code == 'INVALID_ARGUMENTS'
    assert tgh.code_for_status(0) == tgh.UPSTREAM_UNAVAILABLE
    assert tgh.code_for_status(401) == tgh.PERMISSION_DENIED
    assert tgh.code_for_status(403) == tgh.PERMISSION_DENIED
    assert tgh.code_for_status(404) == tgh.RESOURCE_NOT_FOUND
    assert tgh.code_for_status(422) == tgh.INVALID_ARGUMENTS
    assert tgh.code_for_status(500) == tgh.UPSTREAM_ERROR
    assert tgh.payload_data(SimpleNamespace(payload={'data': {'a': 1}})) == {'a': 1}
    assert tgh.payload_data(SimpleNamespace(payload=None)) == {}


# ---------------------------------------------------------------- cherry_pick_helpers

def test_parse_iso_dt_converts_local_wall_clock_to_utc_naive():
    dt = cph.parse_iso_dt('2026-11-01T00:00:00')
    assert dt.isoformat() == '2026-10-31T16:00:00'
    assert cph.parse_iso_dt('') is None
    assert cph.parse_iso_dt('not-a-date') is None


def test_assemble_tree_aggregates_and_sorts_four_levels():
    groups = [
        {'task_id': 2, 'case_id': 'c2', 'device_id': 5, 'api_id': None,
         'result_type': 'default', 'count': 1, 'result_ids': [9],
         'execution_status_counts': {'completed': 1},
         'evaluated_count': 1, 'last_result_at': '2026-01-02'},
        {'task_id': 1, 'case_id': 'c1', 'device_id': 3, 'api_id': None,
         'result_type': 'default', 'count': 2, 'result_ids': [1, 2],
         'execution_status_counts': {'failed': 1, 'completed': 1},
         'evaluated_count': 1, 'last_result_at': '2026-01-01'},
    ]
    tree, total, case_ids, device_ids, api_ids = cph.assemble_tree(groups)
    assert total == 3
    assert case_ids == {'c1', 'c2'}
    assert device_ids == {3, 5}
    assert api_ids == set()
    assert [node['task_id'] for node in tree] == [1, 2]
    assert tree[0]['execution_status_counts'] == {
        'completed': 1, 'failed': 1, 'stopped': 0, 'skipped': 0}
    assert tree[0]['cases'][0]['devices'][0]['result_types'][0]['result_ids'] == [1, 2]


def test_aggregate_case_statuses_pick_worst():
    assert cph.aggregate_case_exec_status(['completed', 'failed', 'running']) == 'failed'
    assert cph.aggregate_case_exec_status(['completed', 'skipped']) == 'skipped'
    assert cph.aggregate_case_exec_status([]) == 'completed'
    assert cph.aggregate_case_eval_status([]) is None
    assert cph.aggregate_case_eval_status(['completed', 'pending']) == 'pending'
    assert cph.aggregate_case_eval_status(['completed']) == 'completed'


# ---------------------------------------------------------------- xiaoyi helpers

def test_xiaoyi_bool_and_pcm_fmt_helpers():
    assert xyh.as_bool(True) is True
    assert xyh.as_bool(0) is False
    assert xyh.as_bool(' yes ') is True
    assert xyh.as_bool('否') is False
    assert xyh.as_bool(None) is False
    assert xyh.parse_pcm_fmt('/tmp/r1_100188_48000_2_1_cap_client_out.pcm') == (48000, 2, 2)
    assert xyh.parse_pcm_fmt('/tmp/100188_48000_2_2_x.pcm') is None
    assert xyh.parse_pcm_fmt('/tmp/garbage.pcm') is None


def test_xiaoyi_classify_hw_params():
    assert xyh.classify_hw_params('') is None
    assert xyh.classify_hw_params('closed\n') is False
    assert xyh.classify_hw_params('rate=48000\n') is True


def test_xiaoyi_write_pcm_wav_and_remove_quietly(tmp_path):
    pcm = tmp_path / '100188_8000_1_1_in.pcm'
    frames = b'\x01\x00' * 16  # 16 samples mono 16-bit
    pcm.write_bytes(frames)
    out = tmp_path / '100188_8000_1_1_in.wav'
    xyh.write_pcm_wav(str(pcm), str(out), 8000, 1, 2)
    with wave.open(str(out), 'rb') as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == 8000
        assert wf.getnframes() == 16
    xyh.remove_quietly(str(out))
    assert not out.exists()
    xyh.remove_quietly(str(out))  # 不存在不报错
    xyh.remove_quietly(None)


def test_tool_gateway_remaining_branch_helpers():
    assert tgh._is_staging_smoke('task_run', {'mode': 'smoke'}) is True
    assert tgh._is_staging_smoke('task_run', {'mode': 'full'}) is False
    assert tgh._is_staging_smoke('task_query', {'mode': 'SMOKE'}) is False
    result = SimpleNamespace(payload={'message': '  上游未找到  '})
    assert tgh._upstream_message(result) == '上游未找到'
    assert tgh._upstream_message(SimpleNamespace(payload={'message': '  '})) is None
    assert tgh._upstream_message(SimpleNamespace(payload=None)) is None
    long_text = 'x' * 600
    assert len(tgh._plain_upstream_text(long_text)) == 500


def test_orchestrator_result_from_record_roundtrip():
    from agent_service.domain.model.entities import ToolResult
    record = SimpleNamespace(
        tool_call_id='tc1', tool='task_query',
        result={'ok': True, 'content': 'done', 'error_code': 'OK'},
    )
    out = oh.result_from_record(record)
    assert isinstance(out, ToolResult)
    assert out.tool_call_id == 'tc1' and out.tool == 'task_query'
    assert out.ok is True and out.content == 'done' and out.error_code == 'OK'


def test_xiaoyi_write_pcm_wav_extract_channel(tmp_path):
    # 2ch 立体声交织：L=1,2,3,4；R=10,11,12,13（int16）
    import array
    samples = array.array('h', [1, 10, 2, 11, 3, 12, 4, 13])
    pcm = tmp_path / '100188_8000_2_1_cap.pcm'
    pcm.write_bytes(samples.tobytes())
    out = tmp_path / 'mono.wav'
    xyh.write_pcm_wav(str(pcm), str(out), 8000, 2, 2, extract_channel=1)
    with wave.open(str(out), 'rb') as wf:
        assert wf.getnchannels() == 1
        assert wf.getnframes() == 4
        data = wf.readframes(wf.getnframes())
    got = array.array('h')
    got.frombytes(data)
    assert list(got) == [10, 11, 12, 13]
