# -*- coding: utf-8 -*-
"""INT-120 守卫：执行引擎忙等退避与评估挂起超时仲裁。

原缺陷（INT-95 主链实机验收复跑）：评估侧连接池耗尽（INT-116）导致
task_case_relations 永久停留 evaluating 时，执行引擎忙等循环暴露纵深防御
缺失——主循环 _handle_no_pending_case 每轮固定间隔刷「等待 N 个执行中/
评估中的用例完成」日志（同 logger 累计 24.5 万行）且无最大等待上限，
任务 493 永不收敛、需验收侧手工 UPDATE 解锁。

修复（EvaluationArbiterMixin，task_service 执行引擎侧纵深防御）：
- 忙等退避：等待间隔自 wait_initial_interval 倍增至 wait_max_interval，
  活跃集合变化（有进展）即重置；事件通知到达提前返回，正常路径无劣化；
- 等待日志跟随 wait_max_interval 节流：挂起场景同 logger 5 分钟 < 20 条；
- 挂起超时仲裁（按每用例自身时间预算，非全局静默阈值）：执行中用例
  now - started_at ≥ execution_hang_timeout（未开始执行的 pending/queued
  回落到 created_at ≥ test_case_wait_time）、执行已完成用例
  now - completed_at ≥ evaluation_hang_timeout 时，按 INT-107 终态口径判
  failed（evaluation_status=FAILED、status 推导 failed、原因写
  error_message），逐用例发布 CASE_EVENTS/CASE_FAILED、任务级发布
  TASK_EVENTS/TASK_FAILED，主循环下一轮自然退出、任务收敛，无需人工干预；
  长耗时用例（小时级执行/评估）不会被全局静默阈值误杀。

本文件覆盖（纯单测，不触真实 DB/Redis）：
- 退避语义：间隔倍增封顶、快照变化重置、事件等待收到当前间隔；
- 日志节流：模拟 5 分钟真实挂起，同 logger 等待日志 < 20 条（验收标准 1）；
- 仲裁触发条件矩阵：评估挂起达阈值触发；未达阈值不触发；执行侧仍有
  活跃用例时不提前触发；执行等待上限触发全量收敛；
- 终态口径矩阵（_finalize_hung_case）：评估挂起 / 执行挂起×评估
  未启动/已启动，全部落两个过程状态终态 + status 推导终态；
- 收敛事件：逐用例 CASE_FAILED + 任务级 TASK_FAILED，payload 字段
  对齐 evaluation_service 既有口径；
- 幂等与异常安全：无挂起用例返回 False 不发事件；写库失败回滚并
  返回 False（下一拍重试）。

真实 Postgres 链路（评估端点不可达 → 挂起 → 仲裁 → 收敛）由集成测试
覆盖，不在本文件范围。
"""
import os
import threading
import time as _time
from datetime import timezone, timedelta

# BaseConfig 在 import 时校验环境变量（本用例纯单测不触库，与仓库既有测试同款兜底）
os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

import pytest

import shared.utils.redis_pubsub as redis_pubsub_mod
from shared.utils.status_constants import (
    TaskStatus, TaskCaseStatus, ExecutionStatus, EvaluationStatus,
    ACTIVE_EXECUTION_STATUSES, ACTIVE_EVALUATION_STATUSES, FINISHED_CASE_STATUSES,
)
from shared.utils.status_utils import derive_task_case_status
from task_service.core.execution_engine.mixins import evaluation_arbiter as arbiter_mod
from task_service.core.execution_engine.mixins.evaluation_arbiter import (
    EvaluationArbiterMixin,
    ARBITRATION_REASON_EVALUATION_HANG,
    ARBITRATION_REASON_EXECUTION_HANG,
)
from task_service.core.execution_engine.mixins.task_finalize import TaskFinalizeMixin
from task_service.infrastructure.persistence.models import Task, TaskCase


class _Engine(EvaluationArbiterMixin):
    """与 ExecutionEngine 同构的最小组合（仅仲裁 Mixin，等待点打桩）。"""

    def __init__(self, evaluation_hang_timeout=600, execution_hang_timeout=86400,
                 test_case_wait_time=3000, evaluation_queue_timeout=86400):
        self.utc_plus_8 = timezone(timedelta(hours=8))
        self.evaluation_hang_timeout = evaluation_hang_timeout
        self.evaluation_queue_timeout = evaluation_queue_timeout
        self.execution_hang_timeout = execution_hang_timeout
        self.test_case_wait_time = test_case_wait_time
        self.wait_initial_interval = 2
        self.wait_max_interval = 30
        self.task_wait_states = {}
        self.task_completion_events = {}
        self.logs = []
        self.alerts = []
        self.progress_emitted = []
        self.counts_refreshed = []
        self.wait_calls = []

    def _log(self, **kwargs):
        self.logs.append(kwargs)

    def _emit_alert(self, task_id, message, level='error'):
        self.alerts.append((task_id, message))

    def _emit_progress(self, task, force=False):
        self.progress_emitted.append(task)

    def refresh_task_counts_atomic(self, task_id):
        self.counts_refreshed.append(task_id)

    def _wait_completion_event(self, task_id, timeout=None, stop_event=None):
        self.wait_calls.append((task_id, timeout))


class _RealWaitEngine(TaskFinalizeMixin):
    """仅承载 TaskFinalizeMixin._wait_completion_event 的最小引擎。"""

    def __init__(self):
        self.task_completion_events = {}

    def _log(self, **kwargs):
        pass


def _hung_eval_case(case_id='tc-rel-1', test_case_id='case-1',
                    evaluation_status=EvaluationStatus.RUNNING, age_seconds=0,
                    error_message=None):
    """模拟执行已完成、评估挂起的 TaskCase 行（不入库，仅属性级）。"""
    from task_service.core.time_utils import utcnow

    tc = TaskCase()
    tc.id = case_id
    tc.task_id = 'task-1'
    tc.test_case_id = test_case_id
    tc.execution_status = ExecutionStatus.COMPLETED
    tc.evaluation_status = evaluation_status
    tc.completed_at = utcnow() - timedelta(seconds=age_seconds)
    tc.error_message = error_message
    return tc


def _physical_eval_case(case_id='tc-rel-9', test_case_id='case-9',
                        evaluation_status=EvaluationStatus.RUNNING,
                        created_age_seconds=0):
    """模拟 physical 用例行：执行完成，但 started_at/completed_at 均为空。

    任务 517 事故数据形态：执行结果已落库（执行成功），行上仅 created_at
    有值，而 created_at 是任务创建时间，可能早于本轮开跑数小时。
    """
    from task_service.core.time_utils import utcnow

    tc = TaskCase()
    tc.id = case_id
    tc.task_id = 'task-1'
    tc.test_case_id = test_case_id
    tc.execution_status = ExecutionStatus.COMPLETED
    tc.evaluation_status = evaluation_status
    tc.started_at = None
    tc.completed_at = None
    tc.created_at = utcnow() - timedelta(seconds=created_age_seconds)
    tc.error_message = None
    return tc


def _stuck_exec_case(case_id='tc-rel-2', test_case_id='case-2',
                     execution_status=ExecutionStatus.QUEUED,
                     evaluation_status=EvaluationStatus.PENDING, age_seconds=0):
    """模拟执行中挂起的 TaskCase 行（不入库，仅属性级）。

    QUEUED/PENDING 无 started_at（未真正开跑）→ 按 created_at 计；
    RUNNING 有 started_at → 按 execution_hang_timeout 计。
    """
    from task_service.core.time_utils import utcnow

    tc = TaskCase()
    tc.id = case_id
    tc.task_id = 'task-1'
    tc.test_case_id = test_case_id
    tc.execution_status = execution_status
    tc.evaluation_status = evaluation_status
    tc.created_at = utcnow() - timedelta(seconds=age_seconds)
    if execution_status == ExecutionStatus.RUNNING:
        tc.started_at = utcnow() - timedelta(seconds=age_seconds)
    return tc


def _task_row():
    task = Task()
    task.id = 'task-1'
    task.status = TaskStatus.RUNNING
    return task


class _FakeQuery:
    def __init__(self, items):
        self._items = list(items)

    def filter(self, *args, **kwargs):
        return self

    def all(self):
        return list(self._items)


class _FakeSession:
    """最小 DB session 打桩：query/get/commit/rollback/close。"""

    def __init__(self, cases=(), task=None, commit_error=None):
        self._cases = list(cases)
        self._task = task
        self._commit_error = commit_error
        self.committed = 0
        self.rolled_back = 0
        self.closed = 0

    def query(self, model):
        return _FakeQuery(self._cases)

    def get(self, model, obj_id):
        return self._task

    def commit(self):
        if self._commit_error is not None:
            raise self._commit_error
        self.committed += 1

    def rollback(self):
        self.rolled_back += 1

    def close(self):
        self.closed += 1


class _SpyEventBus:
    """EventBus 打桩：记录 publish 调用（替代真实 Redis）。"""

    def __init__(self, events):
        self._events = events

    def publish(self, channel, event_type, payload):
        self._events.append((channel, event_type, dict(payload)))


# ── 退避语义 ─────────────────────────────────────────────────────────────


class TestInt120WaitBackoff:
    """忙等退避：间隔倍增封顶、快照变化重置、事件等待收到当前间隔。"""

    def test_interval_doubles_and_caps_at_max(self):
        eng = _Engine()
        eng._active_cases_snapshot = lambda task_id: ((1, 'completed', 'running'),)

        for expected in (2, 4, 8, 16, 30, 30):
            eng._wait_active_cases_with_backoff('task-1')
            assert eng.wait_calls[-1] == ('task-1', expected)

    def test_snapshot_change_resets_interval(self):
        eng = _Engine()
        snapshots = iter([
            ((1, 'completed', 'running'),),
            ((1, 'completed', 'calculating'),),  # 评估推进 → 有进展
        ])
        eng._active_cases_snapshot = lambda task_id: next(snapshots)

        eng._wait_active_cases_with_backoff('task-1')  # 间隔 2 → 4
        eng._wait_active_cases_with_backoff('task-1')  # 快照变化 → 重置为 2
        assert eng.wait_calls[-1] == ('task-1', 2)

    def test_arbitration_tick_returns_without_wait(self, monkeypatch):
        """仲裁发生的那一拍立即返回（不进入事件等待），下一拍主循环自然退出。"""
        eng = _Engine(evaluation_hang_timeout=600)
        eng._active_cases_snapshot = lambda task_id: ((1, 'completed', 'running'),)
        monkeypatch.setattr(arbiter_mod, 'get_db_session',
                            lambda: _FakeSession(cases=[_hung_eval_case(age_seconds=601)],
                                                 task=_task_row()))

        eng._wait_active_cases_with_backoff('task-1')

        assert eng.wait_calls == []  # 仲裁拍不等待
        state = eng.task_wait_states['task-1']
        assert state['interval'] == eng.wait_initial_interval  # 仲裁后重置


class TestInt120LogThrottling:
    """日志节流：挂起场景同 logger 5 分钟 < 20 条（验收标准 1）。"""

    def test_hang_scenario_wait_log_under_20_per_5min(self, monkeypatch):
        eng = _Engine()
        # 挂起场景：活跃快照恒定，评估永不完成
        eng._active_cases_snapshot = lambda task_id: ((1, 'completed', 'running'),)

        # 假时钟推进 300 秒真实挂起：每拍后按当前退避间隔推进时钟
        clock = {'now': 1000.0}
        monkeypatch.setattr(arbiter_mod.time, 'time', lambda: clock['now'])
        while clock['now'] < 1000.0 + 300:
            eng._wait_active_cases_with_backoff('task-1')
            clock['now'] += eng.task_wait_states['task-1']['interval']

        wait_logs = [l for l in eng.logs if '等待' in str(l.get('content', ''))]
        assert len(wait_logs) < 20

    def test_first_tick_always_logs(self):
        eng = _Engine()
        eng._active_cases_snapshot = lambda task_id: ()
        eng._wait_active_cases_with_backoff('task-1')
        assert len(eng.logs) == 1


# ── 仲裁触发条件 ─────────────────────────────────────────────────────────


class TestInt120ArbitrationTriggers:
    """评估挂起超时仲裁的触发条件矩阵。"""

    def test_evaluation_hang_at_timeout_triggers_arbitration(self, monkeypatch):
        eng = _Engine(evaluation_hang_timeout=600)
        cases = [_hung_eval_case(age_seconds=601)]
        session = _FakeSession(cases=cases, task=_task_row())
        monkeypatch.setattr(arbiter_mod, 'get_db_session', lambda: session)
        eng._active_cases_snapshot = lambda task_id: ((1, 'completed', 'running'),)

        eng._wait_active_cases_with_backoff('task-1')

        assert session.committed == 1
        assert cases[0].evaluation_status == EvaluationStatus.FAILED
        assert eng.counts_refreshed == ['task-1']
        assert eng.alerts and eng.progress_emitted
        assert eng.wait_calls == []  # 仲裁拍不等待

    def test_no_arbitration_below_timeout(self, monkeypatch):
        eng = _Engine(evaluation_hang_timeout=600)
        session = _FakeSession(cases=[_hung_eval_case(age_seconds=100)], task=_task_row())
        monkeypatch.setattr(arbiter_mod, 'get_db_session', lambda: session)
        eng._active_cases_snapshot = lambda task_id: ((1, 'completed', 'running'),)

        eng._wait_active_cases_with_backoff('task-1')  # 用例自身仅 100s

        assert session.committed == 0
        assert eng.counts_refreshed == []
        assert eng.wait_calls  # 继续正常退避等待

    def test_queued_evaluation_uses_queue_budget_not_calc_budget(self, monkeypatch):
        """排队中的评估使用独立排队预算，不按 4h 计算预算误判挂起（任务541）"""
        eng = _Engine(evaluation_hang_timeout=600, evaluation_queue_timeout=7200)
        case = _hung_eval_case(evaluation_status=EvaluationStatus.QUEUED,
                               age_seconds=3600)
        session = _FakeSession(cases=[case], task=_task_row())
        monkeypatch.setattr(arbiter_mod, 'get_db_session', lambda: session)
        eng._active_cases_snapshot = lambda task_id: ((1, 'completed', 'queued'),)

        eng._wait_active_cases_with_backoff('task-1')

        assert session.committed == 0
        assert case.evaluation_status == EvaluationStatus.QUEUED
        assert eng.wait_calls  # 继续排队等待而非判失败

    def test_running_evaluation_still_uses_calc_budget(self, monkeypatch):
        """已开始计算的评估仍按计算预算判定，不被排队预算放过"""
        eng = _Engine(evaluation_hang_timeout=600, evaluation_queue_timeout=7200)
        case = _hung_eval_case(evaluation_status=EvaluationStatus.RUNNING,
                               age_seconds=601)
        session = _FakeSession(cases=[case], task=_task_row())
        monkeypatch.setattr(arbiter_mod, 'get_db_session', lambda: session)
        eng._active_cases_snapshot = lambda task_id: ((1, 'completed', 'running'),)

        eng._wait_active_cases_with_backoff('task-1')

        assert session.committed == 1
        assert case.evaluation_status == EvaluationStatus.FAILED

    def test_evaluation_hang_arbitrated_while_other_cases_executing(self, monkeypatch):
        """评估挂起按用例自身预算仲裁：其他用例仍在执行不影响该用例判定。"""
        eng = _Engine(evaluation_hang_timeout=600, test_case_wait_time=3000)
        eval_case = _hung_eval_case(age_seconds=601)
        exec_case = _stuck_exec_case(execution_status=ExecutionStatus.RUNNING,
                                     evaluation_status=EvaluationStatus.PENDING,
                                     age_seconds=10)
        cases = [eval_case, exec_case]
        session = _FakeSession(cases=cases, task=_task_row())
        monkeypatch.setattr(arbiter_mod, 'get_db_session', lambda: session)
        eng._active_cases_snapshot = lambda task_id: (
            (1, 'completed', 'running'), (2, 'running', 'pending'))

        eng._wait_active_cases_with_backoff('task-1')

        assert session.committed == 1
        assert eval_case.evaluation_status == EvaluationStatus.FAILED
        assert exec_case.execution_status == ExecutionStatus.RUNNING  # 未超执行预算，不动

    def test_execution_wait_limit_converges_all_stuck(self, monkeypatch):
        """未开始执行（queued 无 started_at）超 test_case_wait_time 一并收敛。"""
        eng = _Engine(test_case_wait_time=3000)
        cases = [_stuck_exec_case(age_seconds=3001),
                 _hung_eval_case(age_seconds=3001)]
        session = _FakeSession(cases=cases, task=_task_row())
        monkeypatch.setattr(arbiter_mod, 'get_db_session', lambda: session)
        eng._active_cases_snapshot = lambda task_id: (
            (2, 'queued', 'pending'), (1, 'completed', 'running'))

        eng._wait_active_cases_with_backoff('task-1')

        assert session.committed == 1
        assert all(tc.status == TaskCaseStatus.FAILED for tc in cases)

    def test_long_running_case_not_killed_before_own_budget(self, monkeypatch):
        """合法长用例（执行数小时）不被全局静默阈值误杀（回归 3600s 误杀）。"""
        eng = _Engine(test_case_wait_time=3600, execution_hang_timeout=86400)
        long_case = _stuck_exec_case(execution_status=ExecutionStatus.RUNNING,
                                     evaluation_status=EvaluationStatus.PENDING,
                                     age_seconds=5 * 3600)
        session = _FakeSession(cases=[long_case], task=_task_row())
        monkeypatch.setattr(arbiter_mod, 'get_db_session', lambda: session)
        eng._active_cases_snapshot = lambda task_id: ((2, 'running', 'pending'),)

        eng._wait_active_cases_with_backoff('task-1')

        assert session.committed == 0
        assert long_case.execution_status == ExecutionStatus.RUNNING

    def test_long_evaluation_not_killed_before_own_budget(self, monkeypatch):
        """异步长评估（如 1.5h 计算）不被 600s 全局静默阈值误杀。"""
        eng = _Engine(evaluation_hang_timeout=14400)
        eval_case = _hung_eval_case(evaluation_status=EvaluationStatus.CALCULATING,
                                    age_seconds=90 * 60)
        session = _FakeSession(cases=[eval_case], task=_task_row())
        monkeypatch.setattr(arbiter_mod, 'get_db_session', lambda: session)
        eng._active_cases_snapshot = lambda task_id: ((1, 'completed', 'calculating'),)

        eng._wait_active_cases_with_backoff('task-1')

        assert session.committed == 0
        assert eval_case.evaluation_status == EvaluationStatus.CALCULATING


# ── 终态口径（_finalize_hung_case） ──────────────────────────────────────


class TestInt120HungCaseFinalization:
    """挂起用例判 failed 的终态口径矩阵（INT-107 口径沿袭）。"""

    def test_evaluation_hang_marks_evaluation_failed(self):
        tc = _hung_eval_case()
        reason = _Engine()._finalize_hung_case(tc, silent_seconds=601.0)

        assert reason == ARBITRATION_REASON_EVALUATION_HANG
        assert tc.execution_status == ExecutionStatus.COMPLETED  # 执行侧不动
        assert tc.evaluation_status == EvaluationStatus.FAILED
        assert tc.status == TaskCaseStatus.FAILED
        assert '评估挂起超时' in tc.error_message
        assert '601' in tc.error_message

    def test_evaluation_hang_covers_calculating_status(self):
        tc = _hung_eval_case(evaluation_status=EvaluationStatus.CALCULATING)
        _Engine()._finalize_hung_case(tc, silent_seconds=601.0)

        assert tc.evaluation_status == EvaluationStatus.FAILED
        assert tc.status == TaskCaseStatus.FAILED

    def test_execution_hang_bumps_pending_evaluation_to_completed(self):
        """执行挂起且评估未启动：补写评估终态（_finalize_dispatch_failure 口径）。"""
        tc = _stuck_exec_case(execution_status=ExecutionStatus.QUEUED,
                              evaluation_status=EvaluationStatus.PENDING)
        reason = _Engine()._finalize_hung_case(tc, silent_seconds=3001.0)

        assert reason == ARBITRATION_REASON_EXECUTION_HANG
        assert tc.execution_status == ExecutionStatus.FAILED
        assert tc.evaluation_status == EvaluationStatus.COMPLETED
        assert tc.status == TaskCaseStatus.FAILED
        assert tc.completed_at is not None
        assert tc.duration == 0
        assert '执行挂起超时' in tc.error_message

    def test_execution_hang_marks_started_evaluation_failed(self):
        tc = _stuck_exec_case(execution_status=ExecutionStatus.RUNNING,
                              evaluation_status=EvaluationStatus.RUNNING)
        _Engine()._finalize_hung_case(tc, silent_seconds=3001.0)

        assert tc.execution_status == ExecutionStatus.FAILED
        assert tc.evaluation_status == EvaluationStatus.FAILED
        assert tc.status == TaskCaseStatus.FAILED

    def test_finalized_case_is_terminal_in_both_dimensions(self):
        """收敛不变量：仲裁后两个过程状态均终态，主循环可退出、任务可收敛。"""
        eng = _Engine()
        cases = [
            _hung_eval_case(),
            _hung_eval_case(evaluation_status=EvaluationStatus.CALCULATING),
            _stuck_exec_case(execution_status=ExecutionStatus.QUEUED,
                             evaluation_status=EvaluationStatus.PENDING),
            _stuck_exec_case(execution_status=ExecutionStatus.RUNNING,
                             evaluation_status=EvaluationStatus.RUNNING),
        ]
        for tc in cases:
            eng._finalize_hung_case(tc, silent_seconds=601.0)

            assert tc.execution_status not in ACTIVE_EXECUTION_STATUSES
            assert tc.evaluation_status not in ACTIVE_EVALUATION_STATUSES
            assert tc.status in FINISHED_CASE_STATUSES
            assert derive_task_case_status(tc.execution_status,
                                           tc.evaluation_status) == TaskCaseStatus.FAILED


# ── 收敛事件 ─────────────────────────────────────────────────────────────


class TestInt120ArbitrationEvents:
    """仲裁收敛事件：逐用例 CASE_FAILED + 任务级 TASK_FAILED（验收标准 3）。"""

    def test_events_published_for_evaluation_hang(self, monkeypatch):
        events = []
        monkeypatch.setattr(redis_pubsub_mod, 'EventBus', lambda: _SpyEventBus(events))
        eng = _Engine(evaluation_hang_timeout=600)
        cases = [_hung_eval_case(age_seconds=601),
                 _hung_eval_case('tc-rel-3', 'case-3', EvaluationStatus.CALCULATING,
                                 age_seconds=601)]
        session = _FakeSession(cases=cases, task=_task_row())
        monkeypatch.setattr(arbiter_mod, 'get_db_session', lambda: session)

        assert eng._arbitrate_hung_cases('task-1', include_execution_stuck=False,
                                         silent_seconds=601.0) is True

        case_events = [e for e in events if e[1] == 'case_failed']
        task_events = [e for e in events if e[1] == 'task_failed']
        assert len(case_events) == 2
        assert len(task_events) == 1

        channel, _, payload = case_events[0]
        assert channel == 'case_events'
        assert payload['task_id'] == 'task-1'
        assert payload['evaluation_status'] == EvaluationStatus.FAILED
        assert payload['case_status'] == TaskCaseStatus.FAILED
        assert payload['success'] is False
        assert payload['reason'] == ARBITRATION_REASON_EVALUATION_HANG

        _, _, task_payload = task_events[0]
        assert task_payload['task_id'] == 'task-1'
        assert task_payload['status'] == TaskStatus.FAILED

    def test_task_event_reason_reflects_execution_hang(self, monkeypatch):
        events = []
        monkeypatch.setattr(redis_pubsub_mod, 'EventBus', lambda: _SpyEventBus(events))
        eng = _Engine(test_case_wait_time=3000)
        session = _FakeSession(cases=[_stuck_exec_case(age_seconds=3001)],
                               task=_task_row())
        monkeypatch.setattr(arbiter_mod, 'get_db_session', lambda: session)

        eng._arbitrate_hung_cases('task-1', include_execution_stuck=True,
                                  silent_seconds=3001.0)

        task_events = [e for e in events if e[1] == 'task_failed']
        assert task_events[0][2]['reason'] == ARBITRATION_REASON_EXECUTION_HANG


# ── 重评估新一轮评估锚点（任务 494 事故） ─────────────────────────────────


class TestInt120ReevaluationAttemptAnchor:
    """重评估/评估重试把终态行翻回活跃时，不按旧锚点当拍误杀。

    任务 494：重评估把 10 行从 failed 置回 queued，但行上 completed_at/
    created_at 仍是数天前的旧锚点，仲裁当拍判挂起把刚排队的结果误杀。
    观测到「终态 → 活跃」翻转时，以观测时刻作为新一轮评估起点。
    """

    @staticmethod
    def _setup(monkeypatch, tc, task_status=TaskStatus.RUNNING):
        # 本类验证锚点/重评估语义，排队预算与计算预算取同值，
        # 避免把「排队预算更长」的新口径混入锚点断言
        eng = _Engine(evaluation_hang_timeout=600, evaluation_queue_timeout=600)
        task = _task_row()
        task.status = task_status
        session = _FakeSession(cases=[tc], task=task)
        monkeypatch.setattr(arbiter_mod, 'get_db_session', lambda: session)
        return eng, session

    def test_terminal_to_active_flip_uses_observation_anchor(self, monkeypatch):
        tc = _hung_eval_case(age_seconds=7200,
                             evaluation_status=EvaluationStatus.FAILED)
        eng, session = self._setup(monkeypatch, tc)

        # 第一拍：终态行不仲裁，同时把终态记入观测
        assert eng._arbitrate_hung_cases('task-1', include_execution_stuck=False,
                                         silent_seconds=0) is False

        tc.evaluation_status = EvaluationStatus.QUEUED  # 重评估重新排队
        assert eng._arbitrate_hung_cases('task-1', include_execution_stuck=False,
                                         silent_seconds=0) is False
        assert tc.evaluation_status == EvaluationStatus.QUEUED
        assert session.committed == 0

    def test_flipped_case_arbitrated_after_fresh_budget(self, monkeypatch):
        clock = {'now': arbiter_mod.utcnow()}
        monkeypatch.setattr(arbiter_mod, 'utcnow', lambda: clock['now'])
        events = []
        monkeypatch.setattr(redis_pubsub_mod, 'EventBus', lambda: _SpyEventBus(events))
        tc = _hung_eval_case(age_seconds=7200,
                             evaluation_status=EvaluationStatus.FAILED)
        eng, session = self._setup(monkeypatch, tc)
        eng._arbitrate_hung_cases('task-1', include_execution_stuck=False,
                                  silent_seconds=0)

        tc.evaluation_status = EvaluationStatus.QUEUED
        eng._arbitrate_hung_cases('task-1', include_execution_stuck=False,
                                  silent_seconds=0)

        clock['now'] += timedelta(seconds=601)  # 新一轮评估预算耗尽
        assert eng._arbitrate_hung_cases('task-1', include_execution_stuck=False,
                                         silent_seconds=601) is True
        assert tc.evaluation_status == EvaluationStatus.FAILED

    def test_first_seen_active_with_history_error_gets_fresh_budget(self, monkeypatch):
        """进程重启后首次观测：行上有历史错误说明是被重新排队的历史行。"""
        tc = _hung_eval_case(age_seconds=7200,
                             evaluation_status=EvaluationStatus.QUEUED,
                             error_message='评估失败：维度服务超时')
        eng, session = self._setup(monkeypatch, tc)

        assert eng._arbitrate_hung_cases('task-1', include_execution_stuck=False,
                                         silent_seconds=0) is False
        assert tc.evaluation_status == EvaluationStatus.QUEUED

    def test_first_seen_active_under_reevaluation_task_gets_fresh_budget(self, monkeypatch):
        tc = _hung_eval_case(age_seconds=7200,
                             evaluation_status=EvaluationStatus.QUEUED)
        eng, session = self._setup(monkeypatch, tc,
                                   task_status=TaskStatus.REEVALUATE_QUEUED)

        assert eng._arbitrate_hung_cases('task-1', include_execution_stuck=False,
                                         silent_seconds=0) is False
        assert tc.evaluation_status == EvaluationStatus.QUEUED

    def test_first_seen_requeued_after_retry_gets_fresh_budget(self, monkeypatch):
        """retry 重置（error_message 已清空）后首次观测：行锚点早于本轮尝试
        边界（本轮开始时间 / 上一轮收尾时间）→ 视为重新排队，按新一轮起算。"""
        from task_service.core.time_utils import utcnow

        tc = _hung_eval_case(age_seconds=7200,
                             evaluation_status=EvaluationStatus.PENDING)
        eng, session = self._setup(monkeypatch, tc, task_status=TaskStatus.QUEUED)
        # 上一轮收尾于 1h 前；行锚点（2h 前）早于边界 → 本轮重新排队的行
        session._task.completed_at = utcnow() - timedelta(seconds=3600)

        assert eng._arbitrate_hung_cases('task-1', include_execution_stuck=False,
                                         silent_seconds=0) is False
        assert tc.evaluation_status == EvaluationStatus.PENDING

    def test_first_seen_active_after_attempt_boundary_still_arbitrated(self, monkeypatch):
        """行锚点晚于本轮任务尝试起点（本轮真正挂起的行）仍按库锚点仲裁。"""
        from task_service.core.time_utils import utcnow

        events = []
        monkeypatch.setattr(redis_pubsub_mod, 'EventBus', lambda: _SpyEventBus(events))
        tc = _hung_eval_case(age_seconds=7200,
                             evaluation_status=EvaluationStatus.QUEUED)
        eng, session = self._setup(monkeypatch, tc)
        # 本轮尝试起于 1 天前，行锚点（2h 前）晚于边界 → 不是重新排队的老行
        session._task.started_at = utcnow() - timedelta(days=1)

        assert eng._arbitrate_hung_cases('task-1', include_execution_stuck=False,
                                         silent_seconds=7201) is True
        assert tc.evaluation_status == EvaluationStatus.FAILED


class TestInt120ExecutionRetryAttemptAnchor:
    """重新执行后，上一轮遗留的活跃行按本轮起点重新计时，不当拍误杀。

    任务 494/516 事故「执行挂起超时：已运行 4710s（阈值 3600s）」：retry 只把
    任务置回 pending，不清行上的 created_at/started_at；重新执行后被重新排队
    的行若仍按旧锚点计时，会在本轮刚开跑时即被判超预算失败。执行侧与评估侧
    共用同一「本轮尝试边界」：行锚点早于本轮开始时间 / 上一轮收尾时间时，
    锚点钳到边界，预算从本轮起点重新起算。
    """

    @staticmethod
    def _setup(monkeypatch, tc, **engine_kwargs):
        eng = _Engine(**engine_kwargs)
        session = _FakeSession(cases=[tc], task=_task_row())
        monkeypatch.setattr(arbiter_mod, 'get_db_session', lambda: session)
        return eng, session

    def test_queued_case_old_created_at_not_arbitrated_after_retry(self, monkeypatch):
        """queued 行无 started_at、created_at 仍是上一轮：按本轮起点计时不仲裁。"""
        from task_service.core.time_utils import utcnow

        eng, session = self._setup(monkeypatch, _stuck_exec_case(age_seconds=7200),
                                   test_case_wait_time=3000)
        # 上一轮收尾于 10 分钟前；行 created_at（2h 前）早于本轮起点
        session._task.completed_at = utcnow() - timedelta(seconds=600)

        assert eng._arbitrate_hung_cases('task-1', include_execution_stuck=True,
                                         silent_seconds=7200) is False
        assert session.committed == 0

    def test_running_case_old_started_at_not_arbitrated_after_retry(self, monkeypatch):
        """running 行 started_at 仍是上一轮：按本轮起点计时不仲裁。"""
        from task_service.core.time_utils import utcnow

        tc = _stuck_exec_case(execution_status=ExecutionStatus.RUNNING, age_seconds=7200)
        eng, session = self._setup(monkeypatch, tc, execution_hang_timeout=3600)
        session._task.started_at = utcnow() - timedelta(seconds=1800)

        assert eng._arbitrate_hung_cases('task-1', include_execution_stuck=True,
                                         silent_seconds=7200) is False
        assert tc.execution_status == ExecutionStatus.RUNNING

    def test_requeued_case_arbitrated_after_fresh_budget(self, monkeypatch):
        """钳到本轮起点后，本轮预算耗尽仍正常仲裁（不放过真正挂起）。"""
        from task_service.core.time_utils import utcnow

        clock = {'now': utcnow()}
        monkeypatch.setattr(arbiter_mod, 'utcnow', lambda: clock['now'])
        events = []
        monkeypatch.setattr(redis_pubsub_mod, 'EventBus', lambda: _SpyEventBus(events))
        eng, session = self._setup(monkeypatch, _stuck_exec_case(age_seconds=7200),
                                   test_case_wait_time=3000)
        # 本轮尝试起于 100s 前（_run_task 开跑时刷新 task.started_at）
        session._task.started_at = clock['now'] - timedelta(seconds=100)

        assert eng._arbitrate_hung_cases('task-1', include_execution_stuck=True,
                                         silent_seconds=7100) is False

        clock['now'] += timedelta(seconds=3000)  # 本轮排队预算耗尽
        assert eng._arbitrate_hung_cases('task-1', include_execution_stuck=True,
                                         silent_seconds=10100) is True
        assert session.committed == 1


# ── physical 行缺执行时间戳时的评估锚点（任务 517 事故） ──────────────────


class TestInt120PhysicalEvaluationAnchor:
    """physical 行无 completed_at/started_at 时，评估锚点不得回落到 created_at。

    任务 517：任务 14:54 创建、18:50 才启动；两行 physical 用例行 created_at
    已是约 4h 前，首次观测时距预算还差 248s 没能改锚，4 分钟后即按
    created_at 撞满 14400s 预算，被判「评估挂起超时」，而真实执行（18:51、
    18:54 结果落库）与评估均成功。修复后锚点回落到本轮任务尝试起点。
    """

    @staticmethod
    def _setup(monkeypatch, tc, task_started_age_seconds):
        from task_service.core.time_utils import utcnow

        clock = {'now': utcnow()}
        monkeypatch.setattr(arbiter_mod, 'utcnow', lambda: clock['now'])
        eng = _Engine(evaluation_hang_timeout=14400)
        task = _task_row()
        task.started_at = clock['now'] - timedelta(seconds=task_started_age_seconds)
        session = _FakeSession(cases=[tc], task=task)
        monkeypatch.setattr(arbiter_mod, 'get_db_session', lambda: session)
        return eng, session, clock

    def test_created_at_budget_exhausted_after_startup_not_arbitrated(self, monkeypatch):
        """启动前排队 14000s：跨过 created_at 的 4h 线也不误杀。"""
        tc = _physical_eval_case(created_age_seconds=14000)
        eng, session, clock = self._setup(monkeypatch, tc, task_started_age_seconds=0)

        # 首拍：距 created_at 14000s，未超 14400s，不改锚
        assert eng._arbitrate_hung_cases('task-1', include_execution_stuck=False,
                                         silent_seconds=0) is False

        clock['now'] += timedelta(seconds=500)  # 距 created_at 已 14500s
        assert eng._arbitrate_hung_cases('task-1', include_execution_stuck=False,
                                         silent_seconds=49) is False
        assert tc.evaluation_status == EvaluationStatus.RUNNING
        assert session.committed == 0

    def test_arbitrated_after_budget_from_attempt_start(self, monkeypatch):
        """锚点回落到本轮起点后，本轮真实评估耗尽预算仍正常仲裁。"""
        events = []
        monkeypatch.setattr(redis_pubsub_mod, 'EventBus', lambda: _SpyEventBus(events))
        tc = _physical_eval_case(created_age_seconds=14000)
        eng, session, clock = self._setup(monkeypatch, tc, task_started_age_seconds=0)

        assert eng._arbitrate_hung_cases('task-1', include_execution_stuck=False,
                                         silent_seconds=0) is False

        clock['now'] += timedelta(seconds=14401)  # 本轮评估预算耗尽
        assert eng._arbitrate_hung_cases('task-1', include_execution_stuck=False,
                                         silent_seconds=14401) is True
        assert tc.evaluation_status == EvaluationStatus.FAILED
        assert session.committed == 1

    def test_no_attempt_boundary_falls_back_to_created_at(self):
        """任务未起跑（无边界）时仍用 created_at 兜底，不放过真挂起。"""
        eng = _Engine(evaluation_hang_timeout=600)
        tc = _physical_eval_case(created_age_seconds=601)

        result = eng._case_hang_elapsed(tc, False, arbiter_mod.utcnow(),
                                        attempt_boundary=None)

        assert result is not None
        assert result[1] == 600


# ── 幂等与异常安全 ───────────────────────────────────────────────────────


class TestInt120ArbitrationSafety:
    """无挂起用例不动作；写库失败回滚并返回 False（下一拍重试）。"""

    def test_no_hung_cases_returns_false_without_events(self, monkeypatch):
        events = []
        monkeypatch.setattr(redis_pubsub_mod, 'EventBus', lambda: _SpyEventBus(events))
        eng = _Engine()
        session = _FakeSession(cases=[], task=_task_row())
        monkeypatch.setattr(arbiter_mod, 'get_db_session', lambda: session)

        assert eng._arbitrate_hung_cases('task-1', include_execution_stuck=False,
                                         silent_seconds=700.0) is False
        assert session.committed == 0
        assert events == []
        assert eng.counts_refreshed == []

    def test_commit_failure_rolls_back_and_returns_false(self, monkeypatch):
        events = []
        monkeypatch.setattr(redis_pubsub_mod, 'EventBus', lambda: _SpyEventBus(events))
        eng = _Engine()
        session = _FakeSession(cases=[_hung_eval_case(age_seconds=601)], task=_task_row(),
                               commit_error=RuntimeError('db down'))
        monkeypatch.setattr(arbiter_mod, 'get_db_session', lambda: session)

        assert eng._arbitrate_hung_cases('task-1', include_execution_stuck=False,
                                         silent_seconds=700.0) is False
        assert session.rolled_back == 1
        assert session.committed == 0
        assert events == []  # 事件只在写库成功后发布

    def test_session_always_closed(self, monkeypatch):
        eng = _Engine()
        session = _FakeSession(cases=[], task=_task_row())
        monkeypatch.setattr(arbiter_mod, 'get_db_session', lambda: session)

        eng._arbitrate_hung_cases('task-1', include_execution_stuck=False,
                                  silent_seconds=700.0)
        assert session.closed == 1


# ── 等待状态生命周期与事件等待参数 ────────────────────────────────────────


class TestInt120WaitStateLifecycle:
    def test_reset_wait_state_pops_entry(self):
        eng = _Engine()
        eng._get_wait_state('task-1')
        assert 'task-1' in eng.task_wait_states

        eng._reset_wait_state('task-1')
        assert 'task-1' not in eng.task_wait_states

    def test_wait_completion_event_waits_in_slices_until_timeout(self):
        """INT-308：等待拆片（0.5s），总等待时长收敛到 timeout；事件对象被持续轮询"""
        class _WaitEvent:
            def __init__(self):
                self.timeouts = []

            def wait(self, timeout=None):
                self.timeouts.append(timeout)
                return False  # 从不置位

        eng = _RealWaitEngine()
        event = _WaitEvent()
        eng.task_completion_events['task-1'] = event

        start = _time.time()
        eng._wait_completion_event('task-1', timeout=17)
        elapsed = _time.time() - start

        # 每片 0.5s，总计 ≥17s（timeout 到期）；事件对象被反复轮询
        assert elapsed >= 17
        assert event.timeouts and all(t == 0.5 for t in event.timeouts)
        assert len(event.timeouts) >= int(17 / 0.5)

    def test_wait_completion_event_event_arrives_early(self, monkeypatch):
        """INT-308：完成事件到达立即返回，不再睡满 timeout（既有语义保留）"""
        import task_service.core.execution_engine.mixins.task_finalize as finalize_mod
        eng = _RealWaitEngine()
        event = threading.Event()
        eng.task_completion_events['task-1'] = event

        threading.Timer(0.3, event.set).start()
        start = _time.time()
        eng._wait_completion_event('task-1', timeout=30)
        elapsed = _time.time() - start

        assert elapsed < 2.0

    def test_wait_completion_event_default_sleeps_5s(self):
        """无事件时 sleep 兜底：INT-308 拆片后总等待仍收敛到缺省 5s"""
        eng = _RealWaitEngine()

        start = _time.time()
        eng._wait_completion_event('task-1')  # 无事件 → sleep 兜底
        elapsed = _time.time() - start
        assert 4.5 <= elapsed <= 6.5

        start = _time.time()
        eng._wait_completion_event('task-1', timeout=1)
        elapsed = _time.time() - start
        assert 0.8 <= elapsed <= 2.5


# ── 配置化（禁魔法数字） ─────────────────────────────────────────────────


class TestInt120ConfigWiring:
    def test_concurrency_config_contains_arbiter_keys(self):
        from shared.utils.config_manager import config_manager

        assert config_manager.get_value('execution_engine', 'execution_hang_timeout') == 86400
        assert config_manager.get_value('execution_engine', 'evaluation_hang_timeout') == 14400
        assert config_manager.get_value('execution_engine', 'wait_initial_interval') == 2
        assert config_manager.get_value('execution_engine', 'wait_max_interval') == 30

    def test_engine_instance_loads_arbiter_config(self):
        from task_service.core.execution_engine import execution_engine

        assert execution_engine.execution_hang_timeout == 86400
        assert execution_engine.evaluation_hang_timeout == 14400
        assert execution_engine.wait_initial_interval == 2
        assert execution_engine.wait_max_interval == 30
        assert execution_engine.task_wait_states == {}
