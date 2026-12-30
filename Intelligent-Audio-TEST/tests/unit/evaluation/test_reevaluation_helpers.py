# -*- coding: utf-8 -*-
"""reevaluation_helpers 单测（依赖注入 fakes，不触达真实 DB/gRPC）。"""
import os
from types import SimpleNamespace

import pytest

os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

from evaluation_service.application.handlers.reevaluation_executor import helpers as rh
from shared.utils.status_constants import (
    ExecutionStatus, EvaluationStatus, TaskStatus,
)

# 导入 reevaluation 包会在 collection 期实例化 evaluation_service host 单例并创建无 bind 的
# scoped session；导入后立即清理，避免污染后续使用 get_db_session() 的测试。
from shared.models.database import remove_db_session as _remove_db_session
_remove_db_session()


class _Log:
    def __init__(self):
        self.calls = []

    def __call__(self, level, name, message, **kwargs):
        self.calls.append((level, message, kwargs))


class _Repo:
    def __init__(self, **attrs):
        self.__dict__.update(attrs)
        self.updates = []
        self.task_case_calls = []

    def get_task_case_by_ids(self, task_id=None, case_ids=None):
        self.task_case_calls.append((task_id, case_ids))
        if isinstance(self._tc_rels, Exception):
            raise self._tc_rels
        return self._tc_rels

    def get_task_by_id(self, task_id):
        if isinstance(self._task, Exception):
            raise self._task
        return self._task

    def get_test_case_detail(self, case_id):
        return self._test_case

    def update_task_case_status(self, **kwargs):
        if getattr(self, '_update_error', None):
            raise self._update_error
        self.updates.append(kwargs)

    def update_test_result_algorithm_result(self, **kwargs):
        self.updates.append(kwargs)


def test_executed_case_gate_allows_when_any_completed():
    repo = _Repo(_tc_rels=[
        SimpleNamespace(test_case_id='c1', execution_status=ExecutionStatus.COMPLETED),
        SimpleNamespace(test_case_id='c2', execution_status=ExecutionStatus.FAILED),
    ])
    assert rh._executed_case_gate(1, task_acl_repository=repo, log_and_emit=_Log()) is None


def test_executed_case_gate_rejects_when_none_completed_in_scope():
    repo = _Repo(_tc_rels=[
        SimpleNamespace(test_case_id='c1', execution_status=ExecutionStatus.COMPLETED),
        SimpleNamespace(test_case_id='c2', execution_status=ExecutionStatus.FAILED),
    ])
    err = rh._executed_case_gate(1, case_ids=['c2'], task_acl_repository=repo, log_and_emit=_Log())
    assert err == "没有执行成功的用例，无法重新评估"


def test_executed_case_gate_query_failure_allows():
    repo = _Repo(_tc_rels=RuntimeError('boom'))
    log = _Log()
    assert rh._executed_case_gate(1, task_acl_repository=repo, log_and_emit=log) is None
    assert any('跳过校验' in msg for _, msg, _ in log.calls)


def test_is_task_stopped():
    log = _Log()
    assert rh._is_task_stopped(1, task_acl_repository=_Repo(_task=SimpleNamespace(status=TaskStatus.STOPPED)), log_and_emit=log) is True
    assert rh._is_task_stopped(1, task_acl_repository=_Repo(_task=SimpleNamespace(status=TaskStatus.RUNNING)), log_and_emit=log) is False
    assert rh._is_task_stopped(1, task_acl_repository=_Repo(_task=RuntimeError('x')), log_and_emit=log) is False
    assert any('读取任务状态失败' in msg for _, msg, _ in log.calls)


def test_mark_cases_evaluation_failed_continues_after_error():
    log = _Log()
    repo = _Repo(_update_error=None)
    calls = {'n': 0}
    orig = repo.update_task_case_status

    def flaky(**kwargs):
        calls['n'] += 1
        if calls['n'] == 1:
            raise RuntimeError('db down')
        orig(**kwargs)

    repo.update_task_case_status = flaky
    rh._mark_cases_evaluation_failed(1, ['c1', 'c2'], task_acl_repository=repo, log_and_emit=log)
    assert calls['n'] == 2
    assert any('标记用例评估失败异常' in msg for _, msg, _ in log.calls)
    assert repo.updates and repo.updates[0]['evaluation_status'] == EvaluationStatus.FAILED


def test_finalize_unselected_case_statuses_only_active_completed_unselected():
    repo = _Repo(_tc_rels=[
        SimpleNamespace(id=11, test_case_id='c1', execution_status=ExecutionStatus.COMPLETED,
                        evaluation_status=EvaluationStatus.RUNNING),
        SimpleNamespace(id=12, test_case_id='c2', execution_status=ExecutionStatus.COMPLETED,
                        evaluation_status=EvaluationStatus.COMPLETED),
        SimpleNamespace(id=13, test_case_id='c3', execution_status=ExecutionStatus.COMPLETED,
                        evaluation_status=EvaluationStatus.QUEUED),
    ])
    rh._finalize_unselected_case_statuses(1, {'c3'}, task_acl_repository=repo, log_and_emit=_Log())
    assert repo.updates == [{
        'task_id': 1, 'case_id': 'c1',
        'evaluation_status': EvaluationStatus.COMPLETED, 'tc_rel_id': 11,
    }]


def test_rollback_case_if_stuck_queued_failed_type(monkeypatch):
    from evaluation_service.infrastructure import evaluation_mixin
    monkeypatch.setattr(evaluation_mixin, 'resolve_row_tc_rel_id', lambda rels, result_id: 7)
    repo = _Repo(_tc_rels=[SimpleNamespace(id=7, evaluation_status=EvaluationStatus.QUEUED)])
    log = _Log()
    rh._rollback_case_if_stuck_queued(
        1, 'c1', reevaluate_type=rh.REEVALUATE_TYPE_FAILED, result_id=99,
        task_acl_repository=repo, log_and_emit=log,
    )
    assert len(repo.updates) == 1
    assert repo.updates[0]['evaluation_status'] == EvaluationStatus.FAILED
    assert repo.updates[0]['tc_rel_id'] == 7
    assert '回滚用例评估状态为 failed' in repo.updates[0]['error_message']


def test_rollback_case_if_stuck_queued_skips_terminal(monkeypatch):
    from evaluation_service.infrastructure import evaluation_mixin
    monkeypatch.setattr(evaluation_mixin, 'resolve_row_tc_rel_id', lambda rels, result_id: 7)
    repo = _Repo(_tc_rels=[SimpleNamespace(id=7, evaluation_status=EvaluationStatus.COMPLETED)])
    rh._rollback_case_if_stuck_queued(
        1, 'c1', reevaluate_type='all', result_id=99,
        task_acl_repository=repo, log_and_emit=_Log(),
    )
    assert repo.updates == []


def test_sweep_out_of_scope_active_scores_logs_swept_and_error():
    class DimRepo:
        def __init__(self, value=None, err=None):
            self.value, self.err = value, err

        def mark_active_scores_failed_excluding_rounds(self, result_id, rounds, reason):
            if self.err:
                raise self.err
            return self.value

    log = _Log()
    rh._sweep_out_of_scope_active_scores(
        5, [1, 2], 1, 'c1', evaluation_dimension_repository=DimRepo(value=2), log_and_emit=log)
    assert any('已收口重评范围外' in msg for _, msg, _ in log.calls)
    log2 = _Log()
    rh._sweep_out_of_scope_active_scores(
        5, [], 1, 'c1', evaluation_dimension_repository=DimRepo(err=RuntimeError('x')), log_and_emit=log2)
    assert any(level == 'ERROR' and '收口重评范围外遗留非终态维度失败' in msg for level, msg, _ in log2.calls)


def test_compute_and_store_api_aggregated():
    repo = _Repo()

    class ReevalSvc:
        def deserialize_algorithm_result(self, raw):
            return raw

        def compute_api_aggregated(self, rounds):
            return {'score': sum(r['score'] for r in rounds)}

    rh._compute_and_store_api_aggregated(
        9, {'rounds': [{'score': 1}, {'score': 2}]},
        task_acl_repository=repo, reevaluation_service=ReevalSvc(), log_and_emit=_Log())
    assert repo.updates[0]['result_id'] == 9
    assert repo.updates[0]['algorithm_result']['aggregated'] == {'score': 3}

    repo2 = _Repo()
    rh._compute_and_store_api_aggregated(
        9, {'rounds': []}, task_acl_repository=repo2,
        reevaluation_service=ReevalSvc(), log_and_emit=_Log())
    assert repo2.updates == []


def test_finalize_skipped_reevaluation_no_dims_marks_completed():
    calls = []

    class EvalSvc:
        result_processor = SimpleNamespace(
            mark_test_result_completed=lambda result: calls.append(('mark', result)))

        def _post_evaluate_updates(self, task_id, test_case_id):
            calls.append(('post', task_id, test_case_id))

    rh._finalize_skipped_reevaluation(
        1, 11, 'c1', {}, evaluation_service=EvalSvc(), log_and_emit=_Log())
    assert calls == [('mark', 11), ('post', 1, 'c1')]


def test_finalize_skipped_reevaluation_failed_dims_marks_case_failed(monkeypatch):
    from evaluation_service.infrastructure import evaluation_mixin
    from evaluation_service.domain.services import evaluation_utils

    recorded = {}
    monkeypatch.setattr(evaluation_mixin, 'resolve_route_tc_rel_id', lambda task_id, case_id, result: 42)
    monkeypatch.setattr(
        evaluation_mixin, 'update_task_case_status_in_db',
        lambda *args, **kwargs: recorded.update(args=args, kwargs=kwargs))
    monkeypatch.setattr(evaluation_utils, 'compose_case_error_message', lambda reasons: '|'.join(reasons))

    class DimRepo:
        def list_scores_by_result_id(self, result):
            return [
                SimpleNamespace(evaluation_status=EvaluationStatus.FAILED, error_message='r1'),
                SimpleNamespace(evaluation_status=EvaluationStatus.FAILED, error_message='r2'),
                SimpleNamespace(evaluation_status=EvaluationStatus.COMPLETED, error_message='ignored'),
            ]

    rh._finalize_skipped_reevaluation(
        1, 11, 'c1', {1: [3]},
        evaluation_dimension_repository=DimRepo(), log_and_emit=_Log())
    assert recorded['kwargs']['tc_rel_id'] == 42
    assert recorded['kwargs']['error_message'] == 'r1|r2'


def test_remap_fields_from_raw_maps_and_writes_back(monkeypatch):
    from evaluation_service.infrastructure.acl import algorithm_acl_repository

    class FieldDefs:
        def get_mapped_device_fields_list(self, algorithm_type):
            return [
                {'code': 'asr', 'dimension_id': 3},
                {'target_param': 'intent'},
            ]

    monkeypatch.setattr(algorithm_acl_repository, 'get_field_mappings', lambda algorithm_type: FieldDefs())

    repo = _Repo(_test_case=SimpleNamespace(algorithm_type='voice_llm'))

    class DeviceResultRepo:
        def convert_results(self, rows, algorithm_type):
            return [{'asr__dim_3': 'dim-val', 'asr': 'plain', 'intent': 'ask'}]

    algo_result = {'rounds': [{'output': {}}]}
    rh._remap_fields_from_raw(
        algo_result,
        {'raw_results_list': [{'raw_results': {}}]},
        'c1', result_id=5,
        task_acl_repository=repo,
        device_result_acl_repository=DeviceResultRepo(),
        log_and_emit=_Log(),
    )
    out = algo_result['rounds'][0]['output']
    assert out == {'asr__dim_3': 'dim-val', 'asr': 'plain', 'intent': 'ask'}
    assert repo.updates[0]['result_id'] == 5
    assert repo.updates[0]['algorithm_result'] is algo_result


def test_remap_fields_from_raw_noop_without_raw_results():
    repo = _Repo(_test_case=None)
    algo_result = {'rounds': [{'output': {}}]}
    rh._remap_fields_from_raw(
        algo_result, {}, 'c1', result_id=5,
        task_acl_repository=repo, log_and_emit=_Log())
    assert repo.updates == []
    assert algo_result['rounds'][0]['output'] == {}


def test_cancel_previous_evaluations_and_clear_markers(monkeypatch):
    import requests
    from evaluation_service.infrastructure.evaluation_api import api_request_handler

    class Registry:
        def __init__(self):
            self.cleared = None

        def pop_by_task(self, task_id):
            return [('t1', 'http://svc/'), ('t2', None)]

        def clear_case_cancelled(self, task_id, cases):
            self.cleared = (task_id, cases)
            return 2

    registry = Registry()
    monkeypatch.setattr(api_request_handler, 'eval_task_registry', registry)
    deleted = []
    monkeypatch.setattr(requests, 'delete', lambda url, timeout=None: deleted.append(url) or SimpleNamespace(status_code=200))

    log = _Log()
    rh._cancel_previous_evaluations(1, log_and_emit=log)
    assert deleted == ['http://svc/api/cancel_task/t1']
    assert any('清理旧评估任务' in msg for _, msg, _ in log.calls)

    repo = _Repo(_tc_rels=[SimpleNamespace(test_case_id='c1'), SimpleNamespace(test_case_id='c2')])
    rh._clear_case_cancel_markers(1, task_acl_repository=repo, log_and_emit=_Log())
    assert registry.cleared == (1, ['c1', 'c2'])
