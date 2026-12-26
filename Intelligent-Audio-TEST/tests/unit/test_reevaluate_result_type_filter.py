# -*- coding: utf-8 -*-
"""重评估按结果类型筛选（实时 real-time / 非实时 non-real-time 等）回归守卫。

覆盖：
1. 结果类型规范化（空值→default、realtime/real_time→real-time）；
2. 领域收集函数按 result_types 过滤（all / failed 两口径，含落库列与 result_data 回退）；
3. 重评执行器 options 透传 + _run_reevaluation 将 result_types 交给收集函数；
4. 网关 /evaluation/task/reevaluate 解析 resultTypes（camelCase）并下发；
5. 任务详情按用例聚合 result_types（重评估候选集）+ 网关 DTO 透传。
"""
import os
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

import pytest

from shared.utils.status_constants import (
    EvaluationStatus, ExecutionStatus, normalize_result_type,
)

import evaluation_service.infrastructure.acl as _acl_pkg  # noqa: F401
from evaluation_service.infrastructure.acl import task_acl_repository
import evaluation_service.application.handlers.reevaluation_executor as reexec_module
from evaluation_service.application.handlers.reevaluation_executor import ReevaluationExecutor
from evaluation_service.domain.services.reevaluation_service import ReevaluationService

import api_gateway.application.services.evaluation.evaluation_command_service as eval_cmd_mod
from api_gateway.infrastructure.request_adapter import set_current_request

# 导入 evaluation_service 相关模块后清理残留的 scoped session（仓库既有测试同款兜底）
from shared.models.database import remove_db_session as _remove_db_session
_remove_db_session()


def _result(rid, case_id, result_type=None):
    return SimpleNamespace(
        id=rid,
        task_id=1,
        test_case_id=case_id,
        device_id=1,
        api_id=None,
        execution_status=ExecutionStatus.COMPLETED,
        algorithm_result={},
        result_data=None,
        result_data_path=None,
        result_type=result_type,
    )


def _task_case(case_id, evaluation_status=EvaluationStatus.COMPLETED):
    return SimpleNamespace(
        id=case_id,
        test_case_id=case_id,
        execution_status=ExecutionStatus.COMPLETED,
        evaluation_status=evaluation_status,
    )


class TestNormalizeResultType:
    def test_only_three_canonical_types(self):
        assert normalize_result_type(None) == 'default'
        assert normalize_result_type('') == 'default'
        assert normalize_result_type('  ') == 'default'
        assert normalize_result_type('real-time') == 'real-time'
        assert normalize_result_type('realtime') == 'real-time'
        assert normalize_result_type('Real_Time') == 'real-time'
        assert normalize_result_type('non-real-time') == 'non-real-time'
        # 非结果类型通道标记（api/e2e/final 等）统一归入默认
        assert normalize_result_type('api') == 'default'
        assert normalize_result_type('e2e') == 'default'
        assert normalize_result_type('final') == 'default'
        assert normalize_result_type(' FINAL ') == 'default'
        assert normalize_result_type('recording') == 'default'


class TestCollectCasesResultTypeFilter:
    def _fixture(self):
        results = [
            _result(1, 'c1', result_type='real-time'),
            _result(2, 'c1', result_type='non-real-time'),
            _result(3, 'c2'),  # 落库列为空，回退 result_data
            _result(4, 'c3'),  # 历史 realtime 写法
            _result(5, 'c4'),  # 无任何结果类型信息 → default
            _result(6, 'c5', result_type='api'),  # 非结果类型通道标记 → default
        ]
        full_data_map = {
            '1': {'result_type': 'real-time'},
            '2': {'result_type': 'non-real-time'},
            '3': {'result_type': 'real-time'},
            '4': {'result_type': 'realtime'},
            '5': {},
            '6': {'result_type': 'api'},
        }
        task_case_map = {c: _task_case(c) for c in ('c1', 'c2', 'c3', 'c4', 'c5')}
        return results, full_data_map, task_case_map

    def test_all_type_filters_selected_result_types(self):
        results, full_data_map, task_case_map = self._fixture()
        cases = ReevaluationService.collect_cases_all(
            results, full_data_map, task_case_map, False, result_types=['real-time'])
        assert [c['result_id'] for c in cases] == [1, 3, 4]

        cases = ReevaluationService.collect_cases_all(
            results, full_data_map, task_case_map, False, result_types=['non-real-time'])
        assert [c['result_id'] for c in cases] == [2]

        cases = ReevaluationService.collect_cases_all(
            results, full_data_map, task_case_map, False, result_types=['default'])
        assert [c['result_id'] for c in cases] == [5, 6]

    def test_empty_result_types_means_no_filter(self):
        results, full_data_map, task_case_map = self._fixture()
        for value in (None, []):
            cases = ReevaluationService.collect_cases_all(
                results, full_data_map, task_case_map, False, result_types=value)
            assert [c['result_id'] for c in cases] == [1, 2, 3, 4, 5, 6]

    def test_failed_type_filters_selected_result_types(self):
        results, full_data_map, _ = self._fixture()
        task_case_map = {
            c: _task_case(c, EvaluationStatus.FAILED)
            for c in ('c1', 'c2', 'c3', 'c4', 'c5')
        }
        cases = ReevaluationService.collect_cases_failed(
            results, full_data_map, task_case_map, False, result_types=['non-real-time'])
        assert [c['result_id'] for c in cases] == [2]


class TestExecutorResultTypeOption:
    @pytest.fixture(autouse=True)
    def _reset_executor_singleton(self):
        ReevaluationExecutor._instance = None
        yield
        ReevaluationExecutor._instance = None

    def test_submit_queue_carries_result_types(self):
        ex = ReevaluationExecutor()
        with patch.object(reexec_module.task_acl_repository, 'get_task_case_by_ids',
                          MagicMock(return_value=[_task_case('c1')])), \
             patch.object(reexec_module.task_acl_repository, 'update_task_status', MagicMock()), \
             patch.object(ex, '_cancel_previous_evaluations'), \
             patch.object(ex, '_check_queue'):
            ok, _ = ex.submit(
                1, reextract_device_output=False, reevaluate_type='all',
                options={'result_types': [' real-time ', '', 'non-real-time']},
            )
        assert ok is True
        assert ex.reevaluation_queue[-1]['options']['result_types'] == [
            'real-time', 'non-real-time']

    def test_run_reevaluation_passes_result_types_to_collect(self):
        ex = ReevaluationExecutor()
        result = _result(1, 'c1', result_type='real-time')
        with patch.object(task_acl_repository, 'get_test_results_by_task_and_case',
                          MagicMock(return_value=[result])), \
             patch.object(ex, '_collect_reevaluation_cases_all',
                          MagicMock(return_value=[])) as collect, \
             patch.object(ex, '_finalize_unselected_case_statuses'), \
             patch.object(ex, '_clear_case_cancel_markers'), \
             patch.object(ex, '_is_task_stopped', return_value=False), \
             patch.object(ex, '_on_complete'):
            ex._run_reevaluation(
                1, False, 'all',
                {'result_types': ['real-time'], 'mode': 'all'},
            )
        collect.assert_called_once()
        assert collect.call_args.kwargs['result_types'] == ['real-time']

    def test_run_reevaluation_passes_result_types_to_failed_collect(self):
        ex = ReevaluationExecutor()
        result = _result(1, 'c1', result_type='non-real-time')
        with patch.object(task_acl_repository, 'get_test_results_by_task_and_case',
                          MagicMock(return_value=[result])), \
             patch.object(ex, '_collect_reevaluation_cases_failed',
                          MagicMock(return_value=[])) as collect, \
             patch.object(ex, '_finalize_unselected_case_statuses'), \
             patch.object(ex, '_clear_case_cancel_markers'), \
             patch.object(ex, '_is_task_stopped', return_value=False), \
             patch.object(ex, '_on_complete'):
            ex._run_reevaluation(
                1, False, 'failed',
                {'result_types': ['non-real-time'], 'mode': 'failed_only'},
            )
        collect.assert_called_once()
        assert collect.call_args.kwargs['result_types'] == ['non-real-time']


class TestDeviceReextractResultTypeFilter:
    def test_result_dict_type_normalizes_column_and_data_fallback(self):
        from device_service.application.device_result_reextractor_service import (
            DeviceResultReextractor,
        )
        assert DeviceResultReextractor._result_dict_type(
            {'result_type': 'non-real-time'}) == 'non-real-time'
        assert DeviceResultReextractor._result_dict_type(
            {'result_type': None, 'result_data': {'result_type': 'realtime'}}) == 'real-time'
        assert DeviceResultReextractor._result_dict_type({}) == 'default'

    def test_process_extracted_results_filters_selected_type(self):
        import device_service.application.device_result_reextractor_service as reextract_mod
        from device_service.application.device_result_reextractor_service import (
            DeviceResultReextractor,
        )
        ex = DeviceResultReextractor()
        created = []

        def _fake_create(**kwargs):
            created.append(kwargs['result_type'])
            return len(created)

        with patch.object(reextract_mod, '_convert_device_output_to_algorithm_result',
                          return_value={}), \
             patch.object(reextract_mod, '_calculate_adjusted_reference_params',
                          return_value={}), \
             patch.object(ex, '_create_test_result', side_effect=_fake_create):
            ids = ex._process_extracted_results(
                1, 'c1', 1, 'asr',
                [
                    {'success': True, 'result_type': 'real-time'},
                    {'success': True, 'result_type': 'non-real-time'},
                    {'success': True, 'result_type': 'realtime'},  # 历史写法归入实时
                ],
                'harmony', None, None, allowed_types={'real-time'},
            )

        assert ids == [1, 2]
        assert created == ['real-time', 'realtime']

    def test_reextract_device_output_forwards_result_types(self):
        ex = ReevaluationExecutor()
        with patch.object(reexec_module.device_result_acl_repository, 'reextract_result',
                          MagicMock(return_value={'success': True, 'message': 'ok'})) as reextract, \
             patch.object(task_acl_repository, 'get_test_results_by_task_and_case',
                          MagicMock(return_value=[])):
            ex._reextract_device_output(
                1, 'all', case_ids=['c1'], result_types=['real-time'])

        reextract.assert_called_once_with(
            1, 'all', case_ids=['c1'], result_types=['real-time'])


class TestTaskDataUpdateOutcomeResultType:
    def test_update_outcome_forwards_result_type(self, monkeypatch):
        import task_service.interfaces.grpc.task_data_service as tds_mod
        from task_service.interfaces.grpc.task_data_service import TaskDataServiceServicer

        captured = {}

        def _fake_update_outcome(result_id, **kwargs):
            captured['result_id'] = result_id
            captured.update(kwargs)
            return True

        monkeypatch.setattr(tds_mod.test_result_repository, 'update_outcome', _fake_update_outcome)
        servicer = TaskDataServiceServicer()
        request = SimpleNamespace(
            result_id=11,
            algorithm_result='',
            execution_status='completed',
            response_time=1,
            error_message='',
            result_data_path='',
            result_type='real-time',
        )

        resp = servicer.UpdateTestResultOutcome(request)

        assert resp.success is True
        assert captured['result_id'] == 11
        assert captured['result_type'] == 'real-time'


class _StubReevaluationAcl:
    def __init__(self):
        self.calls = []

    def submit(self, task_id, reextract_device_output=True, reevaluate_type='all', options=None):
        self.calls.append({'task_id': task_id, 'options': options})
        return SimpleNamespace(success=True, message='已提交重新评估', result_data={})


def _fake_request(json_body=None):
    state = SimpleNamespace(_json_body=json_body, _files={}, _form_data={})
    return SimpleNamespace(state=state, query_params={})


class TestGatewayReevaluateResultTypes:
    def _run(self, monkeypatch, body):
        monkeypatch.setattr(
            eval_cmd_mod, '_task_acl',
            SimpleNamespace(get_task_detail=lambda tid: {
                'success': True, 'message': '', 'data': {
                    'id': tid, 'status': 'completed', 'total_cases': 3}}))
        reeval = _StubReevaluationAcl()
        monkeypatch.setattr(eval_cmd_mod, '_reevaluation_acl', reeval)
        set_current_request(_fake_request(json_body=body))
        try:
            result, http_code = eval_cmd_mod.EvaluationCommandService.reevaluate_task_results()
        finally:
            set_current_request(None)
        return result, http_code, reeval

    def test_camel_case_result_types_passed_as_options(self, monkeypatch):
        result, http_code, reeval = self._run(
            monkeypatch,
            {'task_id': 5, 'resultTypes': ['real-time'], 'mode': 'all'},
        )
        assert http_code == 200
        assert reeval.calls[0]['options'] == {
            'mode': 'all', 'result_types': ['real-time'],
        }

    def test_absent_result_types_keeps_legacy_options(self, monkeypatch):
        result, http_code, reeval = self._run(monkeypatch, {'task_id': 5})
        assert http_code == 200
        assert reeval.calls[0]['options'] is None


class TestTaskDetailResultTypes:
    def test_group_result_types_dedupes_and_normalizes(self):
        from task_service.infrastructure.read_models.task_read_model_detail import (
            TaskDetailReadModelMixin,
        )
        rows = [
            ('c1', 'real-time'),
            ('c1', 'realtime'),       # 同义写法不重复
            ('c1', 'non-real-time'),
            ('c1', ''),               # 空值归一 default
            ('c2', None),
        ]
        grouped = TaskDetailReadModelMixin.group_result_types_by_case(rows)
        assert grouped == {
            'c1': ['real-time', 'non-real-time', 'default'],
            'c2': ['default'],
        }

    def test_group_result_types_empty(self):
        from task_service.infrastructure.read_models.task_read_model_detail import (
            TaskDetailReadModelMixin,
        )
        assert TaskDetailReadModelMixin.group_result_types_by_case([]) == {}

    def test_gateway_detail_passes_result_types(self, monkeypatch):
        import api_gateway.application.services.task.task_query_service as tqs
        from api_gateway.application.services.task.task_query_service import TaskQueryService

        detail = {
            'id': 1,
            'name': '结果类型任务',
            'status': 'completed',
            'completed_cases': 1,
            'failed_cases': 0,
            'review_count': 0,
            'cases': [{
                'case_id': 'C1',
                'name': '用例1',
                'status': 'completed',
                'execution_status': 'completed',
                'evaluation_status': 'completed',
                'reviewed': False,
                'result_types': ['real-time', 'non-real-time'],
            }],
        }
        monkeypatch.setattr(tqs._task_acl, 'get_task_detail', lambda task_id: {
            'success': True, 'data': detail})

        payload, http_code = TaskQueryService.get_one(1)
        assert http_code == 200
        assert payload['data']['cases'][0]['result_types'] == [
            'real-time', 'non-real-time']
