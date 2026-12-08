# -*- coding: utf-8 -*-
"""需求 494 守卫：残留脏行的三项兜底修复。

背景：任务 494 执行全完成、评估 13 行 calculating 从 12-07 残留至今，任务行
running 却无本地工作线程，重启也无法清掉。三处漏洞与修复：

1. 启动恢复只处理中间态任务，终态任务下「执行已完成但评估活跃」的行不在范围
   → mark_interrupted_tasks_failed 新增步骤 6 兜底清理；
2. 孤儿收养只回退任务状态、不复位用例行 → _adopt_orphan_tasks 同步把活跃
   用例行复位 pending，避免重拉后 running/queued 行永远没人执行；
3. 恢复只在启动时跑一次，运行期无任务循环的孤儿任务无人体检 → 新增定时
   体检线程（_task_hang_watchdog_loop/_scan_orphan_active_tasks/
   _finalize_orphan_task），复用挂起仲裁收敛并收尾任务。

隔离方式：sqlite 内存库（StaticPool）建 Task/TaskCase/TestResult 三表，
scheduler/lifecycle 模块的 get_db_session 替换为 sessionmaker；EventBus 打桩。
"""
import os
import threading
from collections import deque
from types import SimpleNamespace

# BaseConfig 在 import 时校验环境变量（本文件自建 sqlite 库，与仓库既有测试同款兜底）
os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import shared.utils.redis_pubsub as redis_pubsub_mod
import task_service.core.execution_engine.mixins.scheduler as scheduler_mod
import task_service.infrastructure.persistence._task_lifecycle_mixin as lifecycle_module
from shared.models.database import Base
from shared.utils.status_constants import (
    ExecutionStatus, EvaluationStatus, TaskCaseStatus, TaskStatus,
)
from task_service.core.execution_engine.mixins.evaluation_arbiter import (
    EvaluationArbiterMixin,
)
from task_service.core.execution_engine.mixins.scheduler import SchedulerMixin
from task_service.infrastructure.persistence._task_lifecycle_mixin import (
    TaskLifecycleMixin, _STALE_TERMINAL_EVAL_MESSAGE,
)
from task_service.infrastructure.persistence.models import Task, TaskCase, TestResult


@pytest.fixture()
def session_factory(monkeypatch):
    """独立 sqlite 库：scheduler / lifecycle 两个模块共用同一会话工厂。"""
    engine = create_engine(
        'sqlite://',
        connect_args={'check_same_thread': False},
        poolclass=StaticPool)
    Base.metadata.create_all(bind=engine, tables=[
        Task.__table__, TaskCase.__table__, TestResult.__table__])
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(scheduler_mod, 'get_db_session', factory)
    monkeypatch.setattr(lifecycle_module, 'get_db_session', factory)
    yield factory
    engine.dispose()


class _SpyEventBus:
    def __init__(self, events):
        self._events = events

    def publish(self, channel, event_type, payload):
        self._events.append((channel, event_type, dict(payload)))


class _ScanEngine(SchedulerMixin, EvaluationArbiterMixin):
    """定时体检扫描路径所需的最小属性面（仲裁/收尾打桩）。"""

    def __init__(self, instance_id='inst-a'):
        self.instance_id = instance_id
        self.workers = {}
        self.stop_flags = {}
        self.task_queue = deque()
        self.queue_lock = threading.Lock()
        self.scheduler_stop_event = threading.Event()
        self.logs = []
        self.arbitrated = []
        self.finalized = []

    def _log(self, **kwargs):
        self.logs.append(kwargs)

    def _arbitrate_hung_cases(self, task_id, include_execution_stuck, silent_seconds,
                              publish_task_event=True):
        self.arbitrated.append(
            (task_id, include_execution_stuck, silent_seconds, publish_task_event))
        return False

    def _finalize_orphan_task(self, task_id):
        self.finalized.append(task_id)


class _FinalizeEngine(_ScanEngine):
    """收尾路径：保留真实 _finalize_orphan_task，打桩任务状态收敛与事件。"""

    _finalize_orphan_task = SchedulerMixin._finalize_orphan_task

    def __init__(self):
        super().__init__()
        self.status_finalized = []
        self.task_failed_events = []

    def _finalize_task_status(self, task_id, task, stop_event):
        self.status_finalized.append(task_id)

    def _publish_task_failed_event(self, task_id, include_execution_stuck):
        self.task_failed_events.append((task_id, include_execution_stuck))


def _seed_tasks(factory, rows):
    session = factory()
    try:
        for row in rows:
            session.add(Task(**row))
        session.commit()
    finally:
        session.close()


def _seed_cases(factory, task_id, task_status, cases):
    session = factory()
    try:
        session.add(Task(id=task_id, name=f'任务{task_id}', status=task_status,
                         deleted=False, worker_instance_id=None))
        for idx, (exec_st, eval_st, case_st) in enumerate(cases):
            session.add(TaskCase(
                task_id=task_id, test_case_id=f'case-{idx}',
                execution_status=exec_st, evaluation_status=eval_st,
                status=case_st))
        session.commit()
    finally:
        session.close()


# ── 修复 3：定时体检扫描 ─────────────────────────────────────────────────


class TestWatchdogScan:
    def test_only_orphan_tasks_without_live_worker_are_checked(self, session_factory):
        _seed_tasks(session_factory, [
            dict(id=1, name='queued 孤儿', status=TaskStatus.QUEUED,
                 deleted=False, worker_instance_id=None),
            dict(id=2, name='有存活线程', status=TaskStatus.RUNNING,
                 deleted=False, worker_instance_id='inst-a'),
            dict(id=3, name='已终态', status=TaskStatus.COMPLETED,
                 deleted=False, worker_instance_id=None),
            dict(id=4, name='归属其他实例', status=TaskStatus.RUNNING,
                 deleted=False, worker_instance_id='inst-b'),
            dict(id=5, name='已暂停', status=TaskStatus.PAUSED,
                 deleted=False, worker_instance_id='inst-a'),
            dict(id=6, name='线程已死', status=TaskStatus.RUNNING,
                 deleted=False, worker_instance_id='inst-a'),
            dict(id=7, name='已在调度队列', status=TaskStatus.QUEUED,
                 deleted=False, worker_instance_id='inst-a'),
        ])
        eng = _ScanEngine()
        eng.workers[2] = SimpleNamespace(is_alive=lambda: True)
        eng.workers[6] = SimpleNamespace(is_alive=lambda: False)
        eng.task_queue.append({'id': 7})

        eng._scan_orphan_active_tasks()

        checked = {item[0] for item in eng.arbitrated}
        assert checked == {1, 6}
        assert set(eng.finalized) == {1, 6}  # 每轮仲裁后都尝试收尾（收尾自带门禁）

    def test_arbitration_uses_watchdog_contract(self, session_factory):
        _seed_tasks(session_factory, [
            dict(id=1, name='孤儿', status=TaskStatus.RUNNING,
                 deleted=False, worker_instance_id=None),
        ])
        eng = _ScanEngine()

        eng._scan_orphan_active_tasks()

        assert eng.arbitrated == [(1, True, 0, False)]

    def test_scan_failure_does_not_kill_thread(self, session_factory, monkeypatch):
        _seed_tasks(session_factory, [
            dict(id=1, name='孤儿', status=TaskStatus.RUNNING,
                 deleted=False, worker_instance_id=None),
        ])
        eng = _ScanEngine()
        eng._arbitrate_hung_cases = lambda *a, **k: (_ for _ in ()).throw(
            RuntimeError('仲裁炸了'))

        eng._scan_orphan_active_tasks()  # 单任务异常被捕获，扫描线程不中断

        assert eng.finalized == []

    def test_watchdog_loop_exits_on_stop_event(self, monkeypatch):
        eng = _ScanEngine()
        calls = []
        eng._scan_orphan_active_tasks = lambda: calls.append(1)
        monkeypatch.setattr(scheduler_mod.config_manager, 'get_value',
                            lambda *a, **k: 10)
        eng.scheduler_stop_event.set()

        eng._task_hang_watchdog_loop()

        assert calls == []

    def test_config_contains_watchdog_interval(self):
        from shared.utils.config_manager import config_manager

        assert config_manager.get_value(
            'execution_engine', 'task_hang_watchdog_interval') == 60


# ── 修复 3：孤儿任务收尾 ─────────────────────────────────────────────────


class TestFinalizeOrphanTask:
    def test_all_cases_terminal_finalizes_and_publishes_failed(self, session_factory):
        _seed_cases(session_factory, 10, TaskStatus.RUNNING, [
            (ExecutionStatus.COMPLETED, EvaluationStatus.COMPLETED, TaskCaseStatus.COMPLETED),
            (ExecutionStatus.COMPLETED, EvaluationStatus.FAILED, TaskCaseStatus.FAILED),
        ])
        eng = _FinalizeEngine()

        eng._finalize_orphan_task(10)

        assert eng.status_finalized == [10]
        assert eng.task_failed_events == [(10, True)]

    def test_remaining_active_case_skips_finalize(self, session_factory):
        _seed_cases(session_factory, 11, TaskStatus.RUNNING, [
            (ExecutionStatus.COMPLETED, EvaluationStatus.COMPLETED, TaskCaseStatus.COMPLETED),
            (ExecutionStatus.PENDING, EvaluationStatus.PENDING, TaskCaseStatus.PENDING),
        ])
        eng = _FinalizeEngine()

        eng._finalize_orphan_task(11)

        assert eng.status_finalized == []
        assert eng.task_failed_events == []

    def test_paused_task_skips_finalize(self, session_factory):
        _seed_cases(session_factory, 12, TaskStatus.PAUSED, [
            (ExecutionStatus.COMPLETED, EvaluationStatus.COMPLETED, TaskCaseStatus.COMPLETED),
        ])
        eng = _FinalizeEngine()

        eng._finalize_orphan_task(12)

        assert eng.status_finalized == []

    def test_terminal_task_skips_finalize(self, session_factory):
        _seed_cases(session_factory, 13, TaskStatus.COMPLETED, [
            (ExecutionStatus.COMPLETED, EvaluationStatus.COMPLETED, TaskCaseStatus.COMPLETED),
        ])
        eng = _FinalizeEngine()

        eng._finalize_orphan_task(13)

        assert eng.status_finalized == []

    def test_reevaluating_task_skips_finalize(self, session_factory):
        """重评估状态由 evaluation_service 收敛，体检不越权提前判 failed。"""
        _seed_cases(session_factory, 14, TaskStatus.REEVALUATE_QUEUED, [
            (ExecutionStatus.COMPLETED, EvaluationStatus.FAILED, TaskCaseStatus.FAILED),
        ])
        eng = _FinalizeEngine()

        eng._finalize_orphan_task(14)

        assert eng.status_finalized == []
        assert eng.task_failed_events == []


# ── 修复 3：仲裁事件开关 ─────────────────────────────────────────────────


class TestArbitrationTaskEventSwitch:
    @staticmethod
    def _case():
        return SimpleNamespace(test_case_id='case-1',
                               evaluation_status=EvaluationStatus.FAILED,
                               status=TaskCaseStatus.FAILED)

    def test_watchdog_path_skips_task_failed(self, monkeypatch):
        events = []
        monkeypatch.setattr(redis_pubsub_mod, 'EventBus', lambda: _SpyEventBus(events))
        eng = _ScanEngine()

        eng._publish_arbitration_events(
            '1', [(self._case(), 'evaluation_hang_timeout')], True,
            publish_task_event=False)

        assert [e[1] for e in events] == ['case_failed']

    def test_engine_path_still_publishes_task_failed(self, monkeypatch):
        events = []
        monkeypatch.setattr(redis_pubsub_mod, 'EventBus', lambda: _SpyEventBus(events))
        eng = _ScanEngine()

        eng._publish_arbitration_events(
            '1', [(self._case(), 'evaluation_hang_timeout')], True)

        assert [e[1] for e in events] == ['case_failed', 'task_failed']


# ── 修复 1：启动恢复清理终态任务下的残留评估行 ───────────────────────────


class TestStartupRecoveryTerminalStaleEvaluation:
    def test_terminal_task_active_evaluation_marked_failed(self, session_factory):
        session = session_factory()
        try:
            session.add(Task(id=494, name='需求494', status=TaskStatus.COMPLETED,
                             deleted=False, worker_instance_id=None))
            # 幽灵行：执行已完成、评估停在 calculating，且无 started_at
            session.add(TaskCase(task_id=494, test_case_id='ghost-1',
                                 execution_status=ExecutionStatus.COMPLETED,
                                 evaluation_status=EvaluationStatus.CALCULATING,
                                 status=TaskCaseStatus.EVALUATING,
                                 started_at=None, completed_at=None))
            # 对照行：评估已终态，不应被改写
            session.add(TaskCase(task_id=494, test_case_id='done-1',
                                 execution_status=ExecutionStatus.COMPLETED,
                                 evaluation_status=EvaluationStatus.COMPLETED,
                                 status=TaskCaseStatus.COMPLETED))
            session.commit()
        finally:
            session.close()

        class _Repo(TaskLifecycleMixin):
            pass

        counts = _Repo().mark_interrupted_tasks_failed(instance_id=None)

        assert counts['terminal_stale_evaluation'] == 1
        session = session_factory()
        try:
            ghost = session.query(TaskCase).filter_by(test_case_id='ghost-1').one()
            assert ghost.evaluation_status == EvaluationStatus.FAILED
            assert ghost.status == TaskCaseStatus.FAILED
            assert ghost.error_message == _STALE_TERMINAL_EVAL_MESSAGE
            assert ghost.completed_at is not None

            done = session.query(TaskCase).filter_by(test_case_id='done-1').one()
            assert done.evaluation_status == EvaluationStatus.COMPLETED
            assert done.status == TaskCaseStatus.COMPLETED
        finally:
            session.close()

    def test_active_task_evaluation_not_touched(self, session_factory):
        """任务仍是中间态时不由步骤 6 处理（走步骤 1-5 的中断口径）。"""
        session = session_factory()
        try:
            session.add(Task(id=495, name='运行中', status=TaskStatus.PAUSED,
                             deleted=False, worker_instance_id=None))
            session.add(TaskCase(task_id=495, test_case_id='running-1',
                                 execution_status=ExecutionStatus.COMPLETED,
                                 evaluation_status=EvaluationStatus.RUNNING,
                                 status=TaskCaseStatus.EVALUATING))
            session.commit()
        finally:
            session.close()

        class _Repo(TaskLifecycleMixin):
            pass

        counts = _Repo().mark_interrupted_tasks_failed(instance_id=None)

        assert counts['terminal_stale_evaluation'] == 0
        session = session_factory()
        try:
            running = session.query(TaskCase).filter_by(test_case_id='running-1').one()
            assert running.evaluation_status == EvaluationStatus.FAILED
            assert running.error_message == '服务重启导致任务中断'
        finally:
            session.close()
