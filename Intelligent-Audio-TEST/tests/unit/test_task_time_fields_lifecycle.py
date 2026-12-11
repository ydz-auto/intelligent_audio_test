# -*- coding: utf-8 -*-
"""任务时间字段生命周期口径（详情/列表共用 `TaskQueryService._resolve_time_fields`）。

原缺陷：时间字段只看 `completed_at` 是否存在与 Task.status，导致
- 重跑（retry）残留上一轮 completed_at → 已用时间为 0、预计完成时间停在过去；
- 重新评估让 Task.status 变成 reevaluating（非终态）→ 已定格的执行时长被改写成预估值；
- 暂停期间无 completed_at 又是非终态 → 已用时间持续增长。
本文件锁定修复后的口径：只有执行中（execution_status=running/queued）才预估，
其余状态一律用实际/冻结时长。
"""
import os
from datetime import timedelta

import pytest

# BaseConfig 在 import 时校验环境变量（本用例不触库）
os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

from task_service.application.task.task_query_service import TaskQueryService
from task_service.core.time_utils import utcnow


def _row(execution_status, started_at, completed_at=None, updated_at=None, status=None):
    return {
        'id': 526,
        'status': status or execution_status,
        'execution_status': execution_status,
        'total_cases': 2,
        'completed_cases': 1,
        'failed_cases': 0,
        'started_at': started_at.isoformat() if started_at else None,
        'completed_at': completed_at.isoformat() if completed_at else None,
        'updated_at': (updated_at or completed_at or started_at).isoformat()
        if (updated_at or completed_at or started_at) else None,
    }


@pytest.fixture
def service():
    return TaskQueryService()


@pytest.fixture
def estimate_calls(monkeypatch):
    """拦截时间预估：记录调用次数，返回固定预估。"""
    from task_service.core.execution_engine import execution_engine

    calls = []

    def _fake(task):
        calls.append(task)
        return {'expected_total_time': 300, 'expected_complete_time': '2026-12-11 18:05:00'}

    monkeypatch.setattr(execution_engine.event_manager, 'calculate_time_estimate', _fake)
    return calls


def test_not_started_task_returns_empty_fields(service, estimate_calls):
    """未开始任务：不预估，三个时间字段均为空。"""
    assert service._resolve_time_fields(_row('pending', None)) == (None, None, None)
    assert estimate_calls == []


def test_running_task_uses_estimate(service, estimate_calls):
    """执行中：已用时间按当前推算，预计完成走预估。"""
    started_at = utcnow() - timedelta(seconds=90)

    expected_total, expected_complete, used = service._resolve_time_fields(
        _row('running', started_at))

    assert expected_total == '5分钟'
    assert expected_complete == '2026-12-11 18:05:00'
    assert used.startswith('1分钟')
    assert len(estimate_calls) == 1


@pytest.mark.parametrize('status', ['reevaluating', 'evaluating', 'completed'])
def test_evaluation_side_status_does_not_rewrite_execution_duration(
        service, estimate_calls, status):
    """重新评估中：执行域已结束，沿用实际时长，绝不重新预估。"""
    started_at = utcnow() - timedelta(hours=2)
    completed_at = started_at + timedelta(seconds=120)

    expected_total, expected_complete, used = service._resolve_time_fields(
        _row('completed', started_at, completed_at=completed_at, status=status))

    assert expected_total == '2分钟'
    assert used == '2分钟'
    assert expected_complete  # 东八区墙钟展示串
    assert estimate_calls == []


def test_paused_task_freezes_at_updated_at(service, estimate_calls):
    """暂停：计时冻结在最后更新时间，不做预估。"""
    started_at = utcnow() - timedelta(minutes=10)
    updated_at = started_at + timedelta(seconds=60)

    expected_total, _, used = service._resolve_time_fields(
        _row('paused', started_at, updated_at=updated_at))

    assert expected_total == '1分钟'
    assert used == '1分钟'
    assert estimate_calls == []


def test_finished_without_completed_at_freezes_instead_of_growing(service, estimate_calls):
    """执行已结束但缺 completed_at（历史脏数据）：冻结在 updated_at，不再预估。"""
    started_at = utcnow() - timedelta(minutes=30)
    updated_at = started_at + timedelta(seconds=180)

    expected_total, _, used = service._resolve_time_fields(
        _row('failed', started_at, updated_at=updated_at))

    assert expected_total == '3分钟'
    assert used == '3分钟'
    assert estimate_calls == []


def test_estimate_failure_keeps_used_time(service, monkeypatch):
    """预估异常：列表/详情仍返回已用时间，不整页失败。"""
    from task_service.core.execution_engine import execution_engine

    def _boom(task):
        raise RuntimeError('gRPC 不可用')

    monkeypatch.setattr(execution_engine.event_manager, 'calculate_time_estimate', _boom)

    expected_total, expected_complete, used = service._resolve_time_fields(
        _row('running', utcnow() - timedelta(seconds=30)))

    assert expected_total is None
    assert expected_complete is None
    assert used
