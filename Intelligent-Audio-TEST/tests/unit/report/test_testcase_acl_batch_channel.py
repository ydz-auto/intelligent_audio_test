# -*- coding: utf-8 -*-
"""report_service ACL 批量取数通道 ``_fetch_batched`` 专项单测（INT-2313 / INT-1572）。

覆盖 ``TestCaseConfigAclRepositoryImpl._fetch_batched`` 的契约：
- 返回 ``(missing_ids, leftover)``：命中写 ``result_map`` + 缓存；缺失进 missing；
  既未返回也未标缺失（含异常/失败片）进 leftover 交回单条自适应取数；
- 按 200/片分片合并，单片失败不拖垮其它片；
- gRPC 抛错 / ``success=False`` / 非法载荷条目的回退语义；
- deadline 已耗尽或中途耗尽时剩余 id 全部落 leftover；
- 空 ids 短路、重复 id 去重（由公开入口在调批量通道前完成）。
"""
import json
import os
import time
from types import SimpleNamespace

import pytest

os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

from report_service.config.config import Config  # noqa: E402
from report_service.infrastructure.acl import testcase_acl_repository as acl_mod  # noqa: E402
from report_service.infrastructure.acl.testcase_acl_repository import (  # noqa: E402
    TestCaseConfigAclRepositoryImpl,
)
from shared.proto import task_service_pb2 as task_pb  # noqa: E402

IDENTITY = (7, False)


@pytest.fixture(autouse=True)
def _clean_acl(monkeypatch):
    acl_mod.clear_caches()
    monkeypatch.setattr(Config, 'TESTCASE_ACL_CACHE_TTL_SECONDS', 120.0)
    monkeypatch.setattr(Config, 'TESTCASE_ACL_NEGATIVE_CACHE_TTL_SECONDS', 30.0)
    monkeypatch.setattr(Config, 'TESTCASE_ACL_LOOKUP_TIMEOUT_SECONDS', 0.2)
    yield
    acl_mod.clear_caches()


def _payload(tc_id, *, name=None, visibility=None):
    payload = {'id': tc_id, 'name': name or f'case-{tc_id}', 'config': {}}
    if visibility is not None:
        payload['visibility'] = visibility
    return payload


def _raw(payload):
    return json.dumps(payload, ensure_ascii=False)


def _response(*, test_cases=(), missing_ids=(), success=True, message=''):
    return task_pb.GetTestCasesByIdsResponse(
        success=success,
        message=message,
        test_cases=list(test_cases),
        missing_ids=list(missing_ids),
    )


def _install_stub(monkeypatch, handler):
    """替换批量通道 stub 工厂，返回逐次调用记录 ``[{'ids', 'timeout'}]``。"""
    calls = []

    class _Stub:
        def GetTestCasesByIds(self, request, timeout=None):
            ids = list(request.ids)
            calls.append({'ids': ids, 'timeout': timeout})
            return handler(ids, timeout)

    import shared.clients.grpc_clients as grpc_clients
    monkeypatch.setattr(
        grpc_clients, 'get_testcase_config_service_stub', lambda: _Stub())
    return calls


def _fetch(ids, *, deadline=None, identity=IDENTITY):
    result_map = {}
    if deadline is None:
        deadline = time.monotonic() + 30
    missing, leftover = TestCaseConfigAclRepositoryImpl()._fetch_batched(
        list(ids), result_map, deadline, identity)
    return missing, leftover, result_map


def test_all_hits_populate_result_map_cache_and_leave_no_fallback(monkeypatch):
    payloads = {
        '101': _payload('101', name='case-101', visibility='shared'),
        '102': _payload('102', name='case-102'),
    }
    calls = _install_stub(monkeypatch, lambda ids, timeout: _response(
        test_cases=[_raw(payloads[tc_id]) for tc_id in ids]))

    missing, leftover, result_map = _fetch(['101', '102'])

    assert len(calls) == 1
    assert calls[0]['ids'] == ['101', '102']
    assert calls[0]['timeout'] == pytest.approx(1.0)
    assert missing == [] and leftover == []
    assert set(result_map) == {'101', '102'}
    assert result_map['101'].id == '101'
    assert result_map['101'].name == 'case-101'
    assert result_map['101'].result_data == payloads['101']
    # 批量命中同步写缓存：shared 跨身份可见，private 仅写入者身份可见
    assert acl_mod._cache_get('101', IDENTITY) == payloads['101']
    assert acl_mod._cache_get('101', (8, False)) == payloads['101']
    assert acl_mod._cache_get('102', IDENTITY) == payloads['102']
    assert acl_mod._cache_get('102', (8, False)) is None


def test_missing_and_unreturned_ids_are_split_between_missing_and_leftover(monkeypatch):
    _install_stub(monkeypatch, lambda ids, timeout: _response(
        test_cases=[_raw(_payload('101'))],
        missing_ids=['102', '103'],
    ))

    missing, leftover, result_map = _fetch(['101', '102', '103', '104'])

    assert set(result_map) == {'101'}
    assert missing == ['102', '103']
    assert leftover == ['104']


def test_invalid_or_incomplete_payload_entries_are_skipped_to_leftover(monkeypatch):
    _install_stub(monkeypatch, lambda ids, timeout: _response(
        test_cases=[
            _raw(_payload('1')),
            '',                                     # 空串 → 默认 {}
            '[]',                                   # 非 dict
            '{}',                                   # 缺 id
            json.dumps({'id': None, 'name': 'bad'}),  # id=None
            json.dumps({'id': '2', 'name': 'case-2', 'config': {}}),
        ],
        missing_ids=['3'],
    ))

    missing, leftover, result_map = _fetch(['1', '2', '3', '4'])

    assert set(result_map) == {'1', '2'}
    assert result_map['2'].name == 'case-2'
    assert missing == ['3']
    assert leftover == ['4']


def test_chunks_larger_than_batch_size_are_merged(monkeypatch):
    ids = [str(i) for i in range(1, 451)]
    calls = _install_stub(monkeypatch, lambda chunk, timeout: _response(
        test_cases=[_raw(_payload(tc_id)) for tc_id in chunk]))

    missing, leftover, result_map = _fetch(ids)

    assert [len(call['ids']) for call in calls] == [200, 200, 50]
    assert calls[0]['ids'] == ids[:200]
    assert calls[1]['ids'] == ids[200:400]
    assert calls[2]['ids'] == ids[400:]
    assert all(call['timeout'] == pytest.approx(1.0) for call in calls)
    assert missing == [] and leftover == []
    assert set(result_map) == set(ids)


def test_grpc_exception_falls_back_only_failed_shard_to_leftover(monkeypatch):
    ids = [str(i) for i in range(1, 451)]

    def handler(chunk, timeout):
        if chunk[0] == '201':
            raise TimeoutError('DEADLINE_EXCEEDED')
        return _response(test_cases=[_raw(_payload(tc_id)) for tc_id in chunk])

    calls = _install_stub(monkeypatch, handler)

    missing, leftover, result_map = _fetch(ids)

    assert len(calls) == 3
    assert set(result_map) == set(ids[:200]) | set(ids[400:])
    assert missing == []
    assert leftover == ids[200:400]


def test_response_success_false_falls_back_shard_and_continues(monkeypatch):
    ids = [str(i) for i in range(1, 251)]

    def handler(chunk, timeout):
        if chunk[0] == '1':
            return _response(success=False, message='backend busy')
        return _response(
            test_cases=[_raw(_payload(tc_id)) for tc_id in chunk if tc_id != '202'],
            missing_ids=['202'],
        )

    calls = _install_stub(monkeypatch, handler)

    missing, leftover, result_map = _fetch(ids)

    assert len(calls) == 2
    assert leftover == ids[:200]
    assert missing == ['202']
    assert set(result_map) == set(ids[200:]) - {'202'}


def test_rpc_timeout_is_clipped_to_remaining_deadline(monkeypatch):
    """单片 timeout 取 min(base_timeout*5, 剩余 deadline)。"""
    clock = {'now': 0.0}
    calls = _install_stub(monkeypatch, lambda ids, timeout: _response(
        test_cases=[_raw(_payload(tc_id)) for tc_id in ids]))
    monkeypatch.setattr(
        acl_mod, 'time', SimpleNamespace(monotonic=lambda: clock['now']))

    missing, leftover, result_map = _fetch(['1'], deadline=0.3)

    assert len(calls) == 1
    assert calls[0]['timeout'] == pytest.approx(0.3)
    assert set(result_map) == {'1'}
    assert missing == [] and leftover == []


def test_expired_deadline_returns_all_ids_leftover_without_rpc(monkeypatch):
    calls = _install_stub(monkeypatch, lambda ids, timeout: pytest.fail('不应发起 RPC'))

    missing, leftover, result_map = _fetch(
        ['1', '2'], deadline=time.monotonic() - 1)

    assert calls == []
    assert missing == []
    assert leftover == ['1', '2']
    assert result_map == {}


def test_deadline_exhausted_mid_shards_falls_back_remaining_ids(monkeypatch):
    ids = [str(i) for i in range(1, 451)]
    clock = {'now': 0.0}

    def handler(chunk, timeout):
        # 第一片返回后把时钟推过 deadline：后续分片应直接落 leftover、不再发 RPC
        clock['now'] = 11.0
        return _response(test_cases=[_raw(_payload(tc_id)) for tc_id in chunk])

    calls = _install_stub(monkeypatch, handler)
    monkeypatch.setattr(
        acl_mod, 'time', SimpleNamespace(monotonic=lambda: clock['now']))

    missing, leftover, result_map = _fetch(ids, deadline=10.0)

    assert len(calls) == 1
    assert calls[0]['ids'] == ids[:200]
    assert set(result_map) == set(ids[:200])
    assert missing == []
    assert leftover == ids[200:]


def test_empty_to_query_short_circuits_without_rpc(monkeypatch):
    calls = _install_stub(monkeypatch, lambda ids, timeout: pytest.fail('不应发起 RPC'))

    missing, leftover, result_map = _fetch([])

    assert calls == []
    assert missing == []
    assert leftover == []
    assert result_map == {}


def test_public_empty_input_short_circuits_before_stub_factory(monkeypatch):
    import shared.clients.grpc_clients as grpc_clients

    def _boom():
        raise AssertionError('空 ids 不应触达 gRPC stub 工厂')

    monkeypatch.setattr(grpc_clients, 'get_testcase_config_service_stub', _boom)

    result = TestCaseConfigAclRepositoryImpl().list_testcases_by_ids([])

    assert result.items == {}
    assert result.missing_ids == []
    assert result.partial is False


def test_public_deduplicates_ids_before_batch_request(monkeypatch):
    calls = _install_stub(monkeypatch, lambda chunk, timeout: _response(
        test_cases=[_raw(_payload(tc_id)) for tc_id in chunk]))

    result = TestCaseConfigAclRepositoryImpl().list_testcases_by_ids(
        [101, '101', None, 101, 102])

    assert len(calls) == 1
    assert calls[0]['ids'] == ['101', '102']
    assert set(result.items) == {'101', '102'}
    assert result.missing_ids == []
    assert result.incomplete_ids == []
