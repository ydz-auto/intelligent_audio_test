# -*- coding: utf-8 -*-
"""分析编排：事件订阅 → 防抖队列 → 并发执行（按 owner 限流）。

防抖原因：API 路径按 result 发布执行完成事件，一个用例可能触发多次；这里在
静默期后回查 TaskCase 是否收敛，未收敛则重新排队，靠 analysis_records 唯一键
保证只真正调用一次模型。
"""
import heapq
import itertools
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Dict, Optional, Set, Tuple

from shared.utils.redis_pubsub import EventBus, EventChannel, EventType
from shared.utils.status_constants import ExecutionStatus, TaskStatus
from shared.constants.analysis import AnalysisItem

from analysis_service.application.services.analysis_runner import AnalysisRunner
from analysis_service.config.config import Config

logger = logging.getLogger(__name__)

_TERMINAL_TASK_STATUSES = frozenset({
    TaskStatus.COMPLETED, TaskStatus.FAILED})
_UNFINISHED_CASE_STATUSES = frozenset({
    ExecutionStatus.PENDING, ExecutionStatus.QUEUED,
    ExecutionStatus.RUNNING})
# 无评估任务不会发 TASK_COMPLETED：进度终态兜底，延后到评估窗口之后再判定
_TASK_FALLBACK_DELAY_SECONDS = 30.0

# 队列 kind → 分析项（pending 预热用）
_ITEM_BY_KIND = {
    'case_execution': AnalysisItem.CASE_EXECUTION,
    'case_evaluation': AnalysisItem.CASE_EVALUATION,
    'task': AnalysisItem.TASK_SUMMARY,
}


@dataclass(order=True)
class _Job:
    due: float
    seq: int
    kind: str = field(compare=False)
    task_id: int = field(compare=False)
    case_id: str = field(compare=False, default='')
    success: bool = field(compare=False, default=True)
    attempt: int = field(compare=False, default=0)


class AnalysisOrchestrator:
    """订阅三个节点的事件并调度分析。"""

    def __init__(self, *, runner: AnalysisRunner, context):
        self._runner = runner
        self._context = context
        self._executor = ThreadPoolExecutor(
            max_workers=max(1, int(Config.MAX_CONCURRENCY)),
            thread_name_prefix='analysis-worker')
        self._queue: list = []
        self._seq = itertools.count()
        self._lock = threading.Lock()
        self._wake = threading.Condition(self._lock)
        self._pending: Set[Tuple[str, int, str]] = set()
        self._stopping = threading.Event()
        self._scheduler: Optional[threading.Thread] = None
        self._owner_semaphores: Dict[int, threading.Semaphore] = {}

    # ------------------------------------------------------------ lifecycle

    def start(self) -> None:
        self._scheduler = threading.Thread(
            target=self._schedule_loop, name='analysis-scheduler', daemon=True)
        self._scheduler.start()
        bus = EventBus()
        bus.start_subscriber(EventChannel.CASE_EVENTS, {
            EventType.CASE_EXECUTION_COMPLETED: self._on_case_execution,
            EventType.CASE_FAILED: self._on_case_execution,
            EventType.CASE_EVALUATION_COMPLETED: self._on_case_evaluation,
        }, name='AnalysisCaseSub')
        bus.start_subscriber(EventChannel.TASK_EVENTS, {
            EventType.TASK_COMPLETED: self._on_task,
            EventType.TASK_FAILED: self._on_task,
            EventType.TASK_PROGRESS: self._on_task_progress,
        }, name='AnalysisTaskSub')
        logger.info('analysis_service 事件订阅已启动（case/task/progress）')

    def stop(self) -> None:
        self._stopping.set()
        with self._wake:
            self._wake.notify_all()
        self._executor.shutdown(wait=False)

    # ------------------------------------------------------------ handlers

    def _on_case_execution(self, payload: dict) -> None:
        task_id = _int(payload.get('task_id'))
        case_id = str(payload.get('test_case_id') or '')
        if not task_id or not case_id:
            return
        self._enqueue('case_execution', task_id, case_id,
                      success=bool(payload.get('success', True)),
                      delay=Config.DEBOUNCE_SECONDS)

    def _on_case_evaluation(self, payload: dict) -> None:
        task_id = _int(payload.get('task_id'))
        case_id = str(payload.get('test_case_id') or '')
        if not task_id or not case_id:
            return
        self._enqueue('case_evaluation', task_id, case_id,
                      delay=min(5.0, Config.DEBOUNCE_SECONDS))

    def _on_task(self, payload: dict) -> None:
        task_id = _int(payload.get('task_id'))
        if task_id:
            self._enqueue('task', task_id)

    def _on_task_progress(self, payload: dict) -> None:
        """无评估任务不会发 TASK_COMPLETED，用进度终态兜底（唯一键去重）。"""
        task_id = _int(payload.get('task_id') or (payload.get('data') or {}).get('task_id'))
        data = payload.get('data') if isinstance(payload.get('data'), dict) else {}
        status = str(data.get('status') or payload.get('status') or '')
        if task_id and status in _TERMINAL_TASK_STATUSES:
            self._enqueue('task', task_id, delay=_TASK_FALLBACK_DELAY_SECONDS)

    # ------------------------------------------------------------ scheduling

    def _enqueue(self, kind: str, task_id: int, case_id: str = '',
                 success: bool = True, delay: float = 0.0) -> None:
        if not Config.ENABLED:
            return
        key = (kind, int(task_id), case_id)
        with self._lock:
            if key in self._pending:
                return
            self._pending.add(key)
            heapq.heappush(self._queue, _Job(
                due=time.monotonic() + max(0.0, delay),
                seq=next(self._seq), kind=kind, task_id=int(task_id),
                case_id=case_id, success=success))
            self._wake.notify()
        # 锁外预热 pending 记录（含 gRPC 取任务配置，不能占调度锁）
        self._prewarm(kind, int(task_id), case_id, success)

    def _prewarm(self, kind: str, task_id: int, case_id: str,
                 success: bool) -> None:
        """事件到达即落 pending，前端马上能看到「排队中」。"""
        item = _ITEM_BY_KIND.get(kind)
        if item is None:
            return
        try:
            self._runner.ensure_pending(item, task_id, case_id, success)
        except Exception:  # noqa: BLE001 - 预热失败不影响调度
            logger.warning('分析预热失败 kind=%s task=%s case=%s',
                           kind, task_id, case_id, exc_info=True)

    def _schedule_loop(self) -> None:
        while not self._stopping.is_set():
            with self._lock:
                while not self._queue and not self._stopping.is_set():
                    self._wake.wait(timeout=1.0)
                if self._stopping.is_set():
                    return
                job = self._queue[0]
                wait = job.due - time.monotonic()
                if wait > 0:
                    self._wake.wait(timeout=min(wait, 1.0))
                    continue
                heapq.heappop(self._queue)
                self._pending.discard((job.kind, job.task_id, job.case_id))
            self._dispatch(job)

    def _dispatch(self, job: _Job) -> None:
        if job.kind == 'case_execution' and self._case_unfinished(
                job.task_id, job.case_id):
            if job.attempt < int(Config.DEBOUNCE_MAX_RETRY):
                self._enqueue('case_execution', job.task_id, job.case_id,
                              job.success, Config.DEBOUNCE_SECONDS)
            logger.info('用例未收敛，延后分析 task=%s case=%s',
                        job.task_id, job.case_id)
            return
        self._executor.submit(self._run_job, job)

    def _case_unfinished(self, task_id: int, case_id: str) -> bool:
        try:
            rows = self._context.get_task_cases(task_id, [case_id])
        except Exception:  # noqa: BLE001 - 回查失败按已收敛处理，避免无限延期
            return False
        for row in rows:
            if str(row.get('test_case_id') or '') == case_id:
                return str(row.get('execution_status') or '') in _UNFINISHED_CASE_STATUSES
        return False

    # ------------------------------------------------------------ execution

    def _run_job(self, job: _Job) -> None:
        semaphore = self._owner_semaphore(job.task_id)
        # 同 owner 串行：拿不到许可就回队列，避免占着 worker 线程空等
        if not semaphore.acquire(timeout=1.0):
            self._enqueue(job.kind, job.task_id, job.case_id, job.success,
                          delay=5.0)
            return
        try:
            if job.kind == 'case_execution':
                self._runner.run_case_execution(
                    job.task_id, job.case_id, job.success)
            elif job.kind == 'case_evaluation':
                self._runner.run_case_evaluation(job.task_id, job.case_id)
            else:
                self._runner.run_task(job.task_id)
        except Exception:  # noqa: BLE001 - 单条失败不影响其它任务
            logger.exception('分析执行异常 kind=%s task=%s case=%s',
                             job.kind, job.task_id, job.case_id)
        finally:
            semaphore.release()

    def _owner_semaphore(self, task_id: int) -> threading.Semaphore:
        """按任务创建人限流（同 owner 同时只跑 N 条，避免撞用户 Key 限流）。"""
        try:
            owner = int(self._context.get_task(task_id).get('created_by_user_id') or 0)
        except Exception:  # noqa: BLE001
            owner = 0
        with self._lock:
            semaphore = self._owner_semaphores.get(owner)
            if semaphore is None:
                semaphore = threading.Semaphore(
                    max(1, int(Config.PER_OWNER_CONCURRENCY)))
                self._owner_semaphores[owner] = semaphore
            return semaphore


def _int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0
