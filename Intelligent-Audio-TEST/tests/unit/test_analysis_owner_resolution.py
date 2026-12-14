# -*- coding: utf-8 -*-
"""灵犀分析的模型额度归属（AnalysisRunner._owner_id）：谁跑用谁的 token。

- 手动触发：带操作人（网关转发的 X-User-Id），记在点击分析的用户名下；
- 事件驱动：无请求身份，用任务最后更新人（重新执行/重新评估会切到提交人）；
- 历史任务没有更新人才回退创建人。
"""
from analysis_service.application.services.analysis_runner import AnalysisRunner


class TestOwnerResolution:
    def test_operator_wins_over_task_fields(self):
        task = {'created_by_user_id': 2, 'updated_by_user_id': 3}

        assert AnalysisRunner._owner_id(task, operator_id=7) == 7

    def test_event_path_uses_last_operator(self):
        """重新执行/重新评估把更新人切到提交人，事件分析跟更新人。"""
        task = {'created_by_user_id': 2, 'updated_by_user_id': 3}

        assert AnalysisRunner._owner_id(task) == 3

    def test_falls_back_to_creator(self):
        task = {'created_by_user_id': 2, 'updated_by_user_id': None}

        assert AnalysisRunner._owner_id(task) == 2

    def test_returns_none_without_any_user(self):
        assert AnalysisRunner._owner_id({}) is None

    def test_invalid_values_are_ignored(self):
        task = {'created_by_user_id': 'oops', 'updated_by_user_id': 0}

        assert AnalysisRunner._owner_id(task, operator_id=-1) is None
