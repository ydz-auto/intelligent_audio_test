# -*- coding: utf-8 -*-
"""Perf：报告列表 task_name 批量取数（GetTasksByIds）单测。

锁定：
- N 个 task_id 只发起 1 次 GetTasksByIds RPC（不再逐条 GetTaskById）；
- 旧版 task_service 无该 RPC（UNIMPLEMENTED）时回落逐条 GetTaskById；
- 批量失败按空结果降级，不抛异常。
"""
import json
import os
from types import SimpleNamespace

os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

import shared.clients.grpc_clients as shared_grpc_clients
from report_service.infrastructure.clients.grpc_clients import _grpc_get_tasks_by_ids


class _BatchStub:
    def __init__(self):
        self.batch_calls = []
        self.single_calls = []

    def GetTasksByIds(self, req):
        self.batch_calls.append(list(req.task_ids))
        items = [{'id': tid, 'name': f'T{tid}', 'status': 'completed'}
                 for tid in req.task_ids]
        return SimpleNamespace(success=True, message='ok',
                               data=json.dumps(items))

    def GetTaskById(self, req):
        self.single_calls.append(req.task_id)
        return SimpleNamespace(success=True, message='ok',
                               data=json.dumps({'id': req.task_id,
                                                'name': f'T{req.task_id}'}))


def test_batch_rpc_single_call(monkeypatch):
    stub = _BatchStub()
    monkeypatch.setattr(shared_grpc_clients, 'get_task_data_service_stub',
                        lambda: stub)
    tasks = _grpc_get_tasks_by_ids([398, 413, 398])
    assert len(stub.batch_calls) == 1
    assert stub.batch_calls[0] == [398, 413]
    assert stub.single_calls == []
    assert {t['id']: t['name'] for t in tasks} == {398: 'T398', 413: 'T413'}


class _LegacyStub(_BatchStub):
    def GetTasksByIds(self, req):
        self.batch_calls.append(list(req.task_ids))
        exc = RuntimeError('UNIMPLEMENTED')

        class _Code:
            def __call__(self):
                return 'UNIMPLEMENTED'
        exc.code = _Code()
        raise exc


def test_legacy_service_falls_back_to_single_calls(monkeypatch):
    stub = _LegacyStub()
    monkeypatch.setattr(shared_grpc_clients, 'get_task_data_service_stub',
                        lambda: stub)
    tasks = _grpc_get_tasks_by_ids([1, 2])
    assert stub.batch_calls == [[1, 2]]
    assert stub.single_calls == [1, 2]
    assert {t['id']: t['name'] for t in tasks} == {1: 'T1', 2: 'T2'}


class _BrokenStub(_BatchStub):
    def GetTasksByIds(self, req):
        raise RuntimeError('task_service down')


def test_batch_failure_degrades_to_empty(monkeypatch):
    stub = _BrokenStub()
    monkeypatch.setattr(shared_grpc_clients, 'get_task_data_service_stub',
                        lambda: stub)
    assert _grpc_get_tasks_by_ids([1, 2]) == []
