# -*- coding: utf-8 -*-
"""内部有界 run 的只读资源范围校验（tool_gateway.check_tool_scope）。

背景：analysis_service 触发的内部 run 用共享只读服务账号凭证回源，
无法按 run owner 收敛可见性，因此建 run 时登记 task_ids / report_ids，
工具执行前校验参数是否落在范围内。
"""
from agent_service.application.tool_gateway import check_tool_scope


class TestCheckToolScope:
    def test_no_scope_means_no_restriction(self):
        assert check_tool_scope('task_diagnose', {'task_id': 999}, None) is None
        assert check_tool_scope('report_query', {'report_id': 999}, {}) is None

    def test_task_tool_must_stay_in_bound_tasks(self):
        scope = {'task_ids': [11, 12]}
        assert check_tool_scope('task_diagnose', {'task_id': 11}, scope) is None
        denied = check_tool_scope('task_diagnose', {'task_id': 99}, scope)
        assert denied is not None and '越权' in denied

    def test_task_tool_requires_task_id_when_scoped(self):
        denied = check_tool_scope('log_diagnose', {'case_id': 'c1'},
                                  {'task_ids': [11]})
        assert denied is not None and 'task_id' in denied

    def test_report_tool_must_stay_in_bound_reports(self):
        scope = {'report_ids': [521]}
        assert check_tool_scope('report_query', {'report_id': 521}, scope) is None
        assert check_tool_scope('report_query', {'report_id': '521'}, scope) is None
        assert check_tool_scope('report_query', {'report_id': 522}, scope) is not None

    def test_report_compare_checks_all_report_ids(self):
        scope = {'report_ids': [521, 522]}
        assert check_tool_scope('report_compare', {'report_ids': [521, 522]}, scope) is None
        assert check_tool_scope('report_compare', {'report_ids': [521, 999]}, scope) is not None

    def test_unscoped_tool_kinds_are_not_blocked(self):
        scope = {'task_ids': [11], 'report_ids': [521]}
        assert check_tool_scope('tool_search', {'query': 'task'}, scope) is None
