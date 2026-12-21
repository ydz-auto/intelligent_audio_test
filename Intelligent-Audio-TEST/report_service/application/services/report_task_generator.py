# -*- coding: utf-8 -*-
"""任务报告生成器（从 api_gateway 迁移至 report_service）。

承载任务报告生成相关的静态方法，保持原有生成逻辑不变。
迁移要点：
- 移除 PO 直连导入，改由 report_repository 提供原始 PO 查询
- 移除 api_gateway 相关导入（request/schemas/response/error_codes）
- generate_task_report 不再解析 HTTP 请求，改为直接接收参数并返回 dict
- 异步生成逻辑中去掉手动的 commit/rollback，事务由仓储方法自行管理
"""
import os
import sys
import json
import time
import traceback
import threading
from typing import Dict, List
from concurrent.futures import ThreadPoolExecutor

from report_service.application.services.report_utils import ReportUtils
from report_service.application.services.report_query_builder import ReportQueryBuilder
from report_service.application.services.report_data_builder import ReportDataBuilder
from report_service.application.handlers._report_case_filters import (
    filter_results_by_case_evaluation,
)
from report_service.config.config import Config
from report_service.domain.entities.report import GenerationStage
from report_service.infrastructure.clients.grpc_clients import (
    _grpc_get_tasks_by_ids,
    _grpc_get_devices_by_ids,
    _grpc_get_apis_by_ids,
    _grpc_list_dimensions_all,
    _grpc_algo_get_field_mapping,
    _dim_statistic_method,
)
from report_service.infrastructure.persistence.report_repository import report_repository
from shared.infrastructure.user_context import capture_identity, run_with_identity
from shared.domain.algorithm_result_builder import collect_dimension_aux_entries
from shared.models.common_enums import TaskStatus
from shared.utils.log_handler import log_and_emit
from shared.utils.query_utils import now_cst
from shared.utils.distributed_coordinator import DistributedLock

import os
import json


def _emit_report_event(event_name, data):
    """经 EventBus REPORT_EVENTS 发布报告生成事件，由 api_gateway 订阅五通道后转发前端"""
    try:
        from shared.utils.redis_pubsub import EventBus, EventChannel, EventType
        event_type = (EventType.SECONDARY_COMPARE_GENERATED
                      if event_name == 'secondary_compare_generated'
                      else EventType.REPORT_GENERATED)
        EventBus().publish(EventChannel.REPORT_EVENTS, event_type,
                           {'event': event_name, 'data': data})
    except Exception as _e:
        import logging as _log
        _log.getLogger(__name__).warning(f"SSE event emit failed: {_e}")


# 异步报告生成线程池（INT-1505：容量配置化，原硬编码 3 并发时排队饥饿）
_report_executor = ThreadPoolExecutor(
    max_workers=Config.REPORT_GEN_MAX_WORKERS, thread_name_prefix='report_gen')
# 报告生成去重锁 key 前缀与 TTL（分布式锁，替代原进程内 set+threading.Lock）
_REPORT_GEN_LOCK_PREFIX = 'report:gen:'
# 30 分钟兜底 TTL，防止持有者崩溃后死锁；正常路径在 finally 中主动释放
_GENERATION_LOCK_TTL = 1800


def _now() -> float:
    """单调时钟（看门狗与轨迹注册表统一取时点，测试可 monkeypatch）。"""
    return time.monotonic()


class GenerationTracker:
    """报告生成轨迹注册表（INT-117 卡死可观察）。

    记录每次生成的阶段与时间戳，供看门狗线程观测：
    - 卡死可观察：总时长超阈值时输出工作线程当前调用栈（精确定位卡死行）
    - 队列饥饿可观察：QUEUED 停留过长说明线程池工作线程（REPORT_GEN_MAX_WORKERS
      个，INT-1505 起可配置）被占满，已知饥饿模式见 INT-117 / INT-1505
    工作线程写、看门狗线程读，锁保护。
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._entries = {}

    def mark_submitted(self, task_id, meta=None):
        """登记一次生成提交（进入 QUEUED 阶段；同 task 重复提交覆盖旧轨迹）。

        meta（INT-122 扩展，向后兼容）：链路元数据（如 {'chain': 'secondary',
        'reportIds': [...]}），供链路专属看门狗构建失败事件载荷。
        """
        with self._lock:
            self._entries[task_id] = {
                'task_id': task_id,
                'stage': GenerationStage.QUEUED.value,
                'submitted_at': _now(),
                'stage_since': _now(),
                'queue_warned': False,
                'timeout_reported': False,
                'timeout_warn_count': 0,
                'thread_id': None,
                'meta': meta if meta is not None else {},
            }

    def mark_stage(self, task_id, stage, thread_id=None):
        """推进阶段；thread_id 记录首次进入工作线程的标识（看门狗取栈用）。"""
        with self._lock:
            entry = self._entries.get(task_id)
            if entry is None:
                return
            entry['stage'] = stage.value if isinstance(stage, GenerationStage) else str(stage)
            entry['stage_since'] = _now()
            if thread_id is not None:
                entry['thread_id'] = thread_id

    def current_stage(self, task_id) -> str:
        with self._lock:
            entry = self._entries.get(task_id)
            return entry['stage'] if entry else GenerationStage.QUEUED.value

    def mark_queue_warned(self, task_id):
        with self._lock:
            entry = self._entries.get(task_id)
            if entry is not None:
                entry['queue_warned'] = True

    def mark_timeout_reported(self, task_id):
        with self._lock:
            entry = self._entries.get(task_id)
            if entry is not None:
                entry['timeout_reported'] = True
                entry['timeout_warn_count'] += 1

    def finish(self, task_id):
        """生成结束（成功/失败/异常）移除轨迹。"""
        with self._lock:
            self._entries.pop(task_id, None)

    def snapshot(self):
        with self._lock:
            return [dict(entry) for entry in self._entries.values()]


_generation_tracker = GenerationTracker()


class _StageSpan:
    """阶段埋点上下文管理器：登记阶段、慢阶段 WARNING、完成时长 DEBUG。"""

    def __init__(self, task_id, stage):
        self.task_id = task_id
        self.stage = stage
        self._start = _now()

    def __enter__(self):
        _generation_tracker.mark_stage(self.task_id, self.stage, threading.get_ident())
        log_and_emit('DEBUG', 'report',
                     f'[generate_task_report_async] stage={self.stage.value} enter',
                     task_id=self.task_id)
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        elapsed = _now() - self._start
        if exc_type is None:
            level = 'WARNING' if elapsed > Config.REPORT_GEN_SLOW_STAGE_SECONDS else 'DEBUG'
            log_and_emit(level, 'report',
                         f'[generate_task_report_async] stage={self.stage.value} done in {elapsed:.1f}s',
                         task_id=self.task_id)
        return False


def _error_message(error):
    """从 error_response 元组 (payload, http_code) 提取 message（兼容 dict/str）。"""
    if isinstance(error, tuple) and error and isinstance(error[0], dict):
        return error[0].get('message') or '任务验证失败'
    if isinstance(error, dict):
        return error.get('message') or '任务验证失败'
    return str(error) if error else '任务验证失败'


def _thread_stack(thread_id):
    """按线程 ID 取当前调用栈文本（看门狗卡死定位的核心埋点）。"""
    if thread_id is None:
        return '<worker thread not started (still queued)>'
    frame = sys._current_frames().get(thread_id)
    if frame is None:
        return '<thread exited>'
    return ''.join(traceback.format_stack(frame))


def _executor_queue_depth():
    """线程池待执行队列深度（CPython 私有属性，取不到返回 None）。"""
    try:
        return _report_executor._work_queue.qsize()
    except Exception:
        return None


def _executor_status():
    """任务报告生成线程池负载快照（INT-1505 队列深度可观测）。

    - max_workers：容量（配置化，见 Config.REPORT_GEN_MAX_WORKERS）
    - workers：已创建且存活的工作线程数
    - queued：待执行队列深度（None = 平台取不到私有属性）
    - in_flight：轨迹注册表中未结束的生成数（含排队与执行中）

    仅供观测（提交日志、看门狗告警、/health），不参与调度决策。
    """
    try:
        max_workers = _report_executor._max_workers
    except Exception:
        max_workers = None
    try:
        workers = sum(1 for t in list(_report_executor._threads) if t.is_alive())
    except Exception:
        workers = None
    try:
        in_flight = len(_generation_tracker.snapshot())
    except Exception:
        in_flight = None
    return {
        'max_workers': max_workers,
        'workers': workers,
        'queued': _executor_queue_depth(),
        'in_flight': in_flight,
    }


def report_generation_status():
    """报告生成可观测快照（/health 暴露，INT-1505）：容量、负载与在途任务。"""
    status = _executor_status()
    try:
        task_ids = [entry['task_id'] for entry in _generation_tracker.snapshot()]
    except Exception:
        task_ids = []
    status['task_ids'] = task_ids
    return status


_watchdog_thread = None
_watchdog_stop_event = threading.Event()


def start_generation_watchdog():
    """启动报告生成看门狗守护线程（幂等；report_service lifespan 调用）。

    扫描 GenerationTracker：总时长超 REPORT_GEN_TIMEOUT_SECONDS 判卡死——
    CRITICAL 日志（含工作线程调用栈）+ report_generated 失败事件（一次），
    之后每次扫描升级 WARNING（时长倍增退避）；QUEUED 停留超
    REPORT_GEN_QUEUE_STUCK_SECONDS 告警线程池饥饿。
    """
    global _watchdog_thread
    if _watchdog_thread is not None and _watchdog_thread.is_alive():
        return _watchdog_thread
    _watchdog_stop_event.clear()
    _watchdog_thread = threading.Thread(
        target=_watchdog_loop, name='ReportGenWatchdog', daemon=True)
    _watchdog_thread.start()
    log_and_emit(
        'INFO', 'report',
        f'[watchdog] 报告生成看门狗已启动：扫描周期 {Config.REPORT_GEN_WATCHDOG_INTERVAL_SECONDS}s，'
        f'超时阈值 {Config.REPORT_GEN_TIMEOUT_SECONDS}s，队列饥饿阈值 {Config.REPORT_GEN_QUEUE_STUCK_SECONDS}s，'
        f'线程池容量 {_report_executor._max_workers}')
    return _watchdog_thread


def stop_generation_watchdog():
    """停止看门狗（lifespan shutdown 调用；未启动时为无害空操作）。"""
    _watchdog_stop_event.set()


def _watchdog_loop():
    interval = Config.REPORT_GEN_WATCHDOG_INTERVAL_SECONDS
    while not _watchdog_stop_event.wait(interval):
        try:
            _watchdog_scan_once()
        except Exception as e:
            log_and_emit('ERROR', 'report', f'[watchdog] 扫描异常: {e}\n{traceback.format_exc()}')


def _watchdog_scan_once():
    """单次扫描：对每条未完成轨迹做队列饥饿与超时判定。"""
    timeout_seconds = Config.REPORT_GEN_TIMEOUT_SECONDS
    queue_stuck_seconds = Config.REPORT_GEN_QUEUE_STUCK_SECONDS
    now = _now()
    for entry in _generation_tracker.snapshot():
        task_id = entry['task_id']
        stage = entry['stage']
        queued_elapsed = now - entry['submitted_at']

        if stage == GenerationStage.QUEUED.value:
            if queued_elapsed > queue_stuck_seconds and not entry['queue_warned']:
                _generation_tracker.mark_queue_warned(task_id)
                pool = _executor_status()
                log_and_emit(
                    'WARNING', 'report',
                    f'[watchdog] task_id={task_id} 提交后排队 {queued_elapsed:.0f}s 未开始执行'
                    f'（线程池 max_workers={pool["max_workers"]} 已全部在工作线程上，'
                    f'队列深度={pool["queued"]}，在途生成={pool["in_flight"]}）',
                    task_id=task_id)

        total_elapsed = now - entry['submitted_at']
        if total_elapsed <= timeout_seconds:
            continue

        stage_elapsed = now - entry['stage_since']
        if not entry['timeout_reported']:
            _generation_tracker.mark_timeout_reported(task_id)
            stack = _thread_stack(entry.get('thread_id'))
            log_and_emit(
                'CRITICAL', 'report',
                f'[watchdog] task_id={task_id} 报告生成疑似卡死：总耗时 {total_elapsed:.0f}s '
                f'超过阈值 {timeout_seconds}s，卡在阶段 {stage}（已停留 {stage_elapsed:.0f}s）。'
                f'注意：去重锁仍由该线程持有，直至 TTL {_GENERATION_LOCK_TTL}s 兜底过期。'
                f'工作线程调用栈：\n{stack}',
                task_id=task_id)
            _emit_report_event('report_generated', {
                'taskId': task_id,
                'success': False,
                'error': f'报告生成超时（超过 {timeout_seconds}s 未完成），卡在阶段 {stage}',
                'status': 'timeout',
                'stage': stage,
            })
        else:
            # 持续卡死：时长每翻倍升一次 WARNING，避免逐扫描周期刷屏
            warn_count = entry['timeout_warn_count']
            if total_elapsed >= timeout_seconds * (2 ** warn_count):
                _generation_tracker.mark_timeout_reported(task_id)
                log_and_emit(
                    'WARNING', 'report',
                    f'[watchdog] task_id={task_id} 仍在生成中（总耗时 {total_elapsed:.0f}s，'
                    f'阶段 {stage} 停留 {stage_elapsed:.0f}s），超时失败事件已于此前上报',
                    task_id=task_id)


def _submit_generation(task_id, lock, name, description, submit_log_message,
                       ai_analysis=False):
    """登记轨迹并提交线程池；提交失败回收轨迹与锁并上报失败（INT-117 失败可上报）。

    INT-1572 返工三轮：把发起请求的操作人身份带进生成线程。生成线程里的跨域
    用例取数经出站拦截器附加 x-user-id，缺身份时 task_service 会把 PRIVATE 用例
    按 404 返回——owner 自己的私有用例会在报告里静默消失。
    """
    _generation_tracker.mark_submitted(task_id)
    identity = capture_identity()
    try:
        _report_executor.submit(
            run_with_identity, identity,
            ReportTaskGenerator._generate_task_report_async,
            task_id, name, description, lock, ai_analysis
        )
    except Exception as submit_err:
        _generation_tracker.finish(task_id)
        if lock is not None:
            try:
                lock.release()
            except Exception:
                pass
        log_and_emit('ERROR', 'report',
                     f'{submit_log_message} 提交失败: {submit_err}', task_id=task_id)
        _emit_report_event('report_generated', {
            'taskId': task_id,
            'success': False,
            'error': f'报告生成任务提交失败: {submit_err}',
        })
        return False
    pool = _executor_status()
    # 误报修复：submit 后立刻读 qsize 会把刚提交的任务自己算进队列深度——
    # 空闲池首次提交时 worker 尚未取走任务，必然误报"工作线程已占满"。改以
    # 轨迹注册表中真实执行中（stage != QUEUED）的生成数判定：仅当执行中数
    # 达到容量上限时，本次提交才真的会排队等待。
    max_workers = pool['max_workers'] or Config.REPORT_GEN_MAX_WORKERS
    executing = sum(
        1 for e in _generation_tracker.snapshot()
        if e.get('stage') != GenerationStage.QUEUED.value)
    if executing >= max_workers:
        log_and_emit(
            'WARNING', 'report',
            f'{submit_log_message} 已提交，但线程池执行中={executing} 已达上限'
            f' max_workers={max_workers}（本次生成将排队等待，队列深度={pool["queued"]}）',
            task_id=task_id)
    else:
        log_and_emit(
            'DEBUG', 'report',
            f'{submit_log_message} 已提交（线程池 max_workers={max_workers}，'
            f'存活工作线程={pool["workers"]}，执行中={executing}，队列深度={pool["queued"]}）',
            task_id=task_id)
    return True


def _acquire_generation_lock(task_id):
    """非阻塞获取报告生成去重锁（分布式）。

    成功返回 DistributedLock 实例（调用方需在 finally 中 release）；
    已被其它实例占用（正在生成）返回 None。Redis 不可用时降级放行（返回锁实例）。
    """
    lock = DistributedLock(
        key=f'{_REPORT_GEN_LOCK_PREFIX}{task_id}',
        ttl=_GENERATION_LOCK_TTL,
    )
    if lock.acquire(blocking=False):
        return lock
    return None


def is_generation_locked(task_id) -> bool:
    """探测指定任务的报告生成锁是否被持有（正在生成）。

    Redis 不可用时返回 False（降级为"未在生成"，与锁的降级放行语义一致）。
    """
    try:
        from shared.utils.distributed_coordinator import _client, _enabled
        if not _enabled():
            return False
        client = _client()
        if client is None:
            return False
        return bool(client.exists(f'{_REPORT_GEN_LOCK_PREFIX}{task_id}'))
    except Exception:
        return False


class ReportTaskGenerator:
    """任务报告生成（原 ReportCommandService 中 C 组方法）。

    承载任务报告生成相关的静态方法，保持原有逻辑不变。
    """

    @staticmethod
    def generate_task_report(task_id: int, name: str = None, description: str = None,
                             ai_analysis: bool = False) -> dict:
        """生成任务报告。

        迁移说明：不再从 HTTP request 解析参数，改为直接接收参数；
        返回统一 dict 结构 {'success': bool, 'data': {...}, 'message': str}。
        """
        log_and_emit('DEBUG', 'report', f'[generate_task_report] Starting task_id={task_id}', task_id=task_id)

        task = None
        _tasks = _grpc_get_tasks_by_ids([task_id])
        if _tasks:
            task = _tasks[0]
        if not task:
            return {'success': False, 'data': None, 'message': '未找到指定任务'}

        existing_report = report_repository.get_report_by_task_id_raw(task_id)
        if existing_report:
            return {'success': True, 'data': {'id': existing_report.id, 'status': 'exists'}, 'message': '任务报告已存在'}

        task_status = task.get('status') if isinstance(task, dict) else task.status
        if task_status not in [TaskStatus.COMPLETED.value, TaskStatus.FAILED.value, TaskStatus.MERGED.value]:
            return {'success': False, 'data': None, 'message': '只有任务状态为completed、failed或merged时才能生成报告'}

        # 分布式去重锁：防止多实例并发重复生成同一任务的报告
        lock = _acquire_generation_lock(task_id)
        if lock is None:
            return {'success': True, 'data': {'taskId': task_id, 'status': 'generating'}, 'message': '报告正在生成中'}

        log_and_emit('INFO', 'report', f'[generate_task_report] Submitting async task for task_id={task_id}', task_id=task_id)
        if not _submit_generation(task_id, lock, name, description,
                                  f'[generate_task_report] task_id={task_id}',
                                  ai_analysis=ai_analysis):
            return {'success': False, 'data': None, 'message': '报告生成任务提交失败，请稍后重试'}
        log_and_emit('INFO', 'report', f'[generate_task_report] Async task submitted for task_id={task_id}', task_id=task_id)

        return {'success': True, 'data': {'taskId': task_id, 'status': 'generating'}, 'message': '报告生成中，请稍后刷新'}

    # ===== 事件驱动：订阅 TaskCompleted 事件，自动触发报告生成 =====

    @staticmethod
    def _on_task_completed(payload: dict) -> None:
        """处理 TaskCompleted 事件，自动触发报告生成。

        收到事件后调用 generate_task_report，复用既有生成逻辑（含去重）。
        事件驱动只是补充手段，手动触发能力保持不变。
        """
        task_id = payload.get('task_id')
        if task_id is None:
            log_and_emit('WARNING', 'report', '[on_task_completed] 事件缺少 task_id 字段，已忽略')
            return
        # 事件 payload 中 task_id 可能为字符串，统一转为 int 以匹配 generate_task_report 签名
        try:
            task_id = int(task_id)
        except (TypeError, ValueError):
            log_and_emit('WARNING', 'report', f'[on_task_completed] task_id 无法转换为整数: {task_id}，已忽略')
            return

        log_and_emit(
            'INFO', 'report',
            f'[on_task_completed] 收到 TaskCompleted 事件，自动触发报告生成 task_id={task_id}',
            task_id=task_id
        )
        ReportTaskGenerator.generate_task_report(task_id)

    @staticmethod
    def start_event_subscriber() -> threading.Thread:
        """启动事件订阅线程，监听 TaskCompleted 事件。

        在 report_service 启动时调用，后台守护线程阻塞监听 Redis 频道，
        Redis 不可用时自动重连，不影响主服务启动。
        """
        from shared.utils.redis_pubsub import EventBus, EventChannel, EventType

        event_bus = EventBus()
        thread = event_bus.start_subscriber(
            EventChannel.TASK_EVENTS,
            {EventType.TASK_COMPLETED: ReportTaskGenerator._on_task_completed},
            name='ReportEventSub'
        )
        log_and_emit('INFO', 'report', '[start_event_subscriber] 事件订阅线程已启动，监听 TaskCompleted 事件')
        return thread

    @staticmethod
    def regenerate_report(report_id: int) -> dict:
        """重新生成报告：删除旧报告数据，基于原 task_id 重新生成。

        流程：
        1. 查询旧报告获取 task_id
        2. 检查是否正在生成
        3. 删除旧报告（级联删除 summary_meta, raw_data, cases, metric_stats）
        4. 异步重新生成
        """
        # 查询旧报告
        aggregate = report_repository.get_by_id(report_id)
        if aggregate is None:
            return {'success': False, 'data': None, 'message': '未找到测试报告'}

        task_id = aggregate.task_id
        if not task_id:
            return {'success': False, 'data': None, 'message': '报告未关联任务，无法重新生成'}

        # 分布式去重锁：检查是否正在生成
        lock = _acquire_generation_lock(task_id)
        if lock is None:
            return {'success': True, 'data': {'taskId': task_id, 'status': 'generating'}, 'message': '报告正在生成中'}

        # 删除旧报告（级联删除子表）
        try:
            report_repository.hard_delete(report_id)
            log_and_emit('INFO', 'report', f'[regenerate_report] Deleted old report {report_id}, regenerating for task_id={task_id}', task_id=task_id)
        except Exception as e:
            lock.release()
            log_and_emit('ERROR', 'report', f'[regenerate_report] Failed to delete old report: {e}', task_id=task_id)
            return {'success': False, 'data': None, 'message': '删除旧报告失败，请稍后重试'}

        # 异步重新生成
        if not _submit_generation(task_id, lock, None, None,
                                  f'[regenerate_report] task_id={task_id}'):
            return {'success': False, 'data': None, 'message': '报告生成任务提交失败，请稍后重试'}
        log_and_emit('INFO', 'report', f'[regenerate_report] Async task submitted for task_id={task_id}', task_id=task_id)

        return {'success': True, 'data': {'taskId': task_id, 'status': 'generating'}, 'message': '报告重新生成中，请稍后刷新'}

    @staticmethod
    def _collect_field_mappings_snapshot(test_cases, results):
        """收集报告内涉及的所有算法类型，获取字段映射快照。

        返回 {algorithm_type: {result: [...], reference: [...]}} 映射。

        声明按 API 实例解析（算法类型级默认层已废弃）：同一算法类型下可能涉及
        多个 ``api_id``，快照键保持 ``algorithm_type``（不破坏渲染契约），值取
        这些 ``api_id`` 的并集；无 ``api_id`` 时退回算法级口径。
        """
        api_ids: Dict[str, set] = {}

        def _register(item):
            algo_type = item.get('algorithm_type') if isinstance(item, dict) else getattr(item, 'algorithm_type', None)
            if not algo_type:
                return
            api_ids.setdefault(algo_type, set())
            raw_api_id = item.get('api_id') if isinstance(item, dict) else getattr(item, 'api_id', None)
            if raw_api_id:
                api_ids[algo_type].add(raw_api_id)

        for tc in test_cases:
            _register(tc)
        for r in results:
            _register(r)

        field_mappings = {}
        for algo_type, scopes in api_ids.items():
            try:
                if scopes:
                    mapping = ReportTaskGenerator._merge_field_mappings([
                        _grpc_algo_get_field_mapping(algo_type, api_id=api_id)
                        for api_id in sorted(scopes)
                    ])
                else:
                    mapping = _grpc_algo_get_field_mapping(algo_type)
                if mapping:
                    field_mappings[algo_type] = mapping
            except Exception as e:
                log_and_emit('WARNING', 'report', f'[_collect_field_mappings] Failed to get field mapping for {algo_type}: {e}')
        return field_mappings

    @staticmethod
    def _merge_field_mappings(mappings) -> Dict[str, List[Dict]]:
        """多个 api_id 的字段映射取并集（按 param_code 去重，先到先得）。"""
        merged: Dict[str, List[Dict]] = {}
        seen: Dict[str, set] = {}
        for mapping in mappings:
            if not isinstance(mapping, dict):
                continue
            for section in ('result', 'reference'):
                rows = mapping.get(section) or []
                bucket = merged.setdefault(section, [])
                keys = seen.setdefault(section, set())
                for row in rows:
                    code = row.get('param_code') if isinstance(row, dict) else None
                    if code is None or code in keys:
                        continue
                    keys.add(code)
                    bucket.append(row)
        return {section: rows for section, rows in merged.items() if rows}

    @staticmethod
    def _prepare_report_data(task, task_id, results):
        """准备报告数据。返回 dict 或 None（如果出错，已发射事件）。"""
        source_task_ids = ReportDataBuilder._get_source_task_ids(task)
        task_ids_for_query = source_task_ids if source_task_ids else [task_id]

        def _task_get(key, default=None):
            if isinstance(task, dict):
                return task.get(key, default)
            return getattr(task, key, default)

        total_cases = _task_get('total_cases', 0) or 0
        failed_cases_val = _task_get('failed_cases', 0) or 0
        # task.completed_cases 口径为 status=completed 的用例数，与 failed_cases 不相交（INT-107：不可再减，
        # 否则全失败任务出现 completed_cases=-1 / pass_rate=-100）
        completed_cases = _task_get('completed_cases', 0) or 0
        success_rate = (completed_cases / total_cases * 100) if total_cases > 0 else 0

        res_ids = [r.get('id') if isinstance(r, dict) else r.id for r in results]

        dim_results_map, dim_stats = ReportDataBuilder._get_dimension_results_batch(res_ids)

        # 统计前置过滤（对齐 V9.7.10 ReportUtils.filter_results_by_case_evaluation）：
        # 用例任一维度评估状态非 completed → 该用例所有结果不参与统计。
        # 过滤后重取 res_ids / dim_results_map / dim_stats，保证下游（all_dimensions /
        # summary_dim_values / core_metrics 等）口径与 V9.7.10 过滤后一致。
        filtered_results = filter_results_by_case_evaluation(results, dim_results_map)
        if len(filtered_results) != len(results):
            results = filtered_results
            res_ids = [r.get('id') if isinstance(r, dict) else r.id for r in results]
            dim_results_map, dim_stats = ReportDataBuilder._get_dimension_results_batch(res_ids)

        if not dim_results_map:
            _emit_report_event('report_generated', {
                'taskId': task_id,
                'success': False,
                'error': '未找到维度得分数据'
            })
            return None

        all_dimensions_all = _grpc_list_dimensions_all()
        dim_stats = ReportDataBuilder._build_dim_stats(dim_results_map, all_dimensions_all)
        summary_dim_values = ReportDataBuilder._calculate_summary_dimensions(dim_stats)

        # INT-1571：结果引用的维度可能已停用/软删（不在活跃列表里），按 ID 补全历史维度，
        # 否则老任务会得到空指标集并在下方被判定「任务没有关联任何评估维度」
        all_dimensions = ReportDataBuilder._get_result_dimensions(all_dimensions_all, dim_stats)

        # INT-1752：存在加权维度（weighted_sum_ratio / weighted_wer）时二次拉取带
        # api_raw_response 的维度结果——分子/分母从原始响应提取，不带则策略恒返回 None。
        # 首次拉取不带 body 是为了先确定维度集合（维度列表由维度结果推导，鸡生蛋）。
        # INT-2379 C1：二次拉取结果按行合并进首次完整 map，任何 body 块失败都不得删行；
        # C2：覆盖信息随聚合说明标注到 all_metrics 指标项。
        # INT-2381：改为逐块拉取 + 块内提取标量，原始响应不再整份常驻（峰值只与单块相关）。
        from report_service.domain.services.aggregation_strategies import needs_raw_response
        aggregation_coverage = {}
        aux_params_map = ReportDataBuilder._load_aux_params_map(all_dimensions, dim_results_map)
        aux_entries_by_result = None
        # 加权聚合分支已把全部结果数据读入内存（data_by_id），
        # 这里透传给用例组装复用，避免同一次生成内重复读存储。
        preloaded_result_data = None
        if any(needs_raw_response(_dim_statistic_method(d)) for d in all_dimensions):
            aux_extractor = None
            if aux_params_map:
                # 同一次 body 拉取里顺带提取 aux 明细，避免 build_case_data 再全量拉一遍
                data_by_id, resource_by_id = ReportDataBuilder._build_aux_lookup(results, task)
                preloaded_result_data = data_by_id
                aux_entries_by_result = {}

                def _collect_aux_entries(chunk_rows):
                    for rid, rows in (chunk_rows or {}).items():
                        if not rows:
                            continue
                        entries = collect_dimension_aux_entries(
                            aux_params_map, rows, data_by_id.get(rid),
                            resource_by_id.get(rid, ''))
                        if entries:
                            aux_entries_by_result[rid] = entries

                aux_extractor = _collect_aux_entries

            dim_results_map, aggregation_coverage = (
                ReportDataBuilder._get_dimension_results_compressed(
                    dim_results_map, res_ids,
                    ReportDataBuilder._load_raw_field_params(all_dimensions),
                    aux_extractor=aux_extractor))

        test_cases, test_case_ids = ReportDataBuilder._get_task_test_cases(task_ids_for_query)
        devices_list, apis_list, device_ids, api_ids = ReportDataBuilder._get_task_resources(task_ids_for_query)

        device_result_types, api_result_types = ReportDataBuilder._get_resource_result_types_batch(
            task_ids_for_query, device_ids, api_ids
        )

        # 通过 gRPC 批量查询 Device / API
        devices_data = _grpc_get_devices_by_ids(device_ids) if device_ids else {}
        apis_data = _grpc_get_apis_by_ids(api_ids) if api_ids else {}
        resources = ReportDataBuilder._build_resources_list(
            list(devices_data.values()),
            list(apis_data.values()),
            task, device_result_types, api_result_types
        )

        all_metrics = ReportDataBuilder._build_all_metrics(all_dimensions)

        if not devices_list and not apis_list:
            _emit_report_event('report_generated', {
                'taskId': task_id,
                'success': False,
                'error': '任务没有关联任何设备或API'
            })
            return None

        if not all_metrics:
            _emit_report_event('report_generated', {
                'taskId': task_id,
                'success': False,
                'error': '任务没有关联任何评估维度'
            })
            return None

        task_id_val = _task_get('id', task_id)
        tasks_map = {task_id_val: task}
        if source_task_ids:
            source_tasks = _grpc_get_tasks_by_ids(source_task_ids)
            for st in source_tasks:
                st_id = st.get('id') if isinstance(st, dict) else getattr(st, 'id', None)
                if st_id is not None:
                    tasks_map[st_id] = st

        # 收集算法字段映射快照
        field_mappings = ReportTaskGenerator._collect_field_mappings_snapshot(test_cases, results)

        core_metrics = ReportUtils.calculate_core_metrics(
            results=results,
            all_dimensions=all_dimensions,
            resources=resources,
            dim_results_map=dim_results_map,
            tasks_map=tasks_map,
            use_time_prefix=False
        )

        # INT-1752：加权维度降级为简单平均时，在 all_metrics 对应指标上打标，
        # 随报告详情下发（all_metrics 持久化在 ReportSummaryMeta，前端据此标注）。
        aggregation_degraded = core_metrics.get('aggregation_degraded') or {}
        ReportTaskGenerator._mark_degraded_metrics(all_metrics, aggregation_degraded)

        metric_data = core_metrics['metric_data']
        # 按用例分组的指标平均（用例分组对比表口径），由 normalize 合并进 metric_data
        metric_data_by_category = core_metrics.get('metric_data_by_category') or {}
        tag_metric_data = core_metrics['tag_metric_data']
        raw_data = core_metrics['raw_data']
        case_type_stats = core_metrics['case_type_stats']
        resources = core_metrics['resources']

        resource_headers = ReportUtils.build_resource_headers(
            resources=resources,
            results=results,
            tasks_map=tasks_map,
            use_time_prefix=False,
        )

        device_stats, api_stats = ReportUtils.calculate_device_api_stats(
            results=results,
            all_dimensions=all_dimensions,
            dim_results_map=dim_results_map
        )

        cases = ReportDataBuilder._build_case_data(
            test_cases, results, all_dimensions, dim_results_map, task,
            aux_params_map=aux_params_map,
            aux_entries_by_result=aux_entries_by_result,
            result_data_by_id=preloaded_result_data,
        )

        case_categories_list, case_tags_list = ReportQueryBuilder.extract_case_categories_and_tags(test_cases)

        return {
            "total_cases": total_cases,
            "completed_cases": completed_cases,
            "failed_cases": failed_cases_val,
            "success_rate": success_rate,
            "summary_dim_values": summary_dim_values,
            "devices_list": devices_list,
            "apis_list": apis_list,
            "resources": resources,
            "resource_headers": resource_headers,
            "all_metrics": all_metrics,
            "metric_data": metric_data,
            "metric_data_by_category": metric_data_by_category,
            "tag_metric_data": tag_metric_data,
            "raw_data": raw_data,
            "device_stats": device_stats,
            "api_stats": api_stats,
            "case_type_stats": case_type_stats,
            "cases": cases,
            "case_categories_list": case_categories_list,
            "case_tags_list": case_tags_list,
            "source_task_ids": source_task_ids,
            "field_mappings": field_mappings,
            "aggregation_degraded": aggregation_degraded,
            "aggregation_coverage": aggregation_coverage,
        }

    @staticmethod
    def _mark_degraded_metrics(all_metrics: list, aggregation_degraded: dict) -> None:
        """把加权聚合降级说明打到 all_metrics 对应指标项上（原地修改）。

        INT-1752：报告详情此前对「加权指标算不出来」静默显示简单平均；现在指标项带
        aggregation_degraded / degradation_reason / degradation_detail，
        前端与导出据此标注「已降级为简单平均」。
        INT-2379 C2：部分覆盖（partial_api_raw_response_coverage）同样落标，并带
        coverage（requested/covered/missing/missing_total），说明加权值只覆盖了哪些 item。
        """
        if not aggregation_degraded or not isinstance(all_metrics, list):
            return
        for metric in all_metrics:
            if not isinstance(metric, dict):
                continue
            info = aggregation_degraded.get(metric.get('name'))
            if not info:
                continue
            metric['aggregation_degraded'] = True
            metric['configured_method'] = info.get('configured_method')
            metric['applied_method'] = info.get('applied_method', 'average')
            metric['degradation_reason'] = info.get('reason')
            metric['degradation_detail'] = info.get('detail')
            if info.get('coverage') is not None:
                metric['coverage'] = info['coverage']

    @staticmethod
    def _build_task_summary(task, task_id, results, data_dict):
        """构建 summary dict。"""
        def _task_get(key, default=None):
            if isinstance(task, dict):
                return task.get(key, default)
            return getattr(task, key, default)

        def _fmt_time(value):
            """兼容 str / datetime 两种时间表示。"""
            if value is None:
                return None
            if isinstance(value, str):
                return value
            return value.isoformat() if hasattr(value, 'isoformat') else None

        actual_duration = _task_get('actual_duration')
        started_at = _task_get('started_at')
        completed_at = _task_get('completed_at')

        summary = {
            "total_cases": data_dict["total_cases"],
            "completed_cases": data_dict["completed_cases"],
            "failed_cases": data_dict["failed_cases"],
            "overall_success_rate": round(data_dict["success_rate"], 2),
            # INT-340：人工复核标记（复核后已生成报告不自动重算——详情页提示重新生成；
            # 重新生成时 summary 按复核后判定统计，review_count 随行展示）
            "review_count": sum(
                1 for r in results
                if (r.get('reviewed') if isinstance(r, dict) else getattr(r, 'reviewed', 0))
            ),
            "dimension_values": data_dict["summary_dim_values"],
            "duration": actual_duration,
            "started_at": _fmt_time(started_at),
            "completed_at": _fmt_time(completed_at),
            "case_categories": data_dict["case_categories_list"],
            "all_case_tags": data_dict["case_tags_list"],
            "all_tags": data_dict["case_tags_list"],
            "devices": data_dict["devices_list"],
            "apis": data_dict["apis_list"],
            "resources": data_dict["resources"],
            "resource_headers": data_dict["resource_headers"],
            "all_metrics": data_dict["all_metrics"],
            "metric_data": data_dict["metric_data"],
            # 按用例分组的指标平均：normalize_summary_metrics 合并进 metric_data 的 categories
            "metric_data_by_category": data_dict.get("metric_data_by_category") or {},
            "tag_metric_data": data_dict["tag_metric_data"],
            "raw_data": data_dict["raw_data"],
            "device_stats": data_dict["device_stats"],
            "api_stats": data_dict["api_stats"],
            "case_type_stats": data_dict["case_type_stats"],
            "cases": data_dict["cases"],
            "source_task_ids": data_dict["source_task_ids"],
            "is_merged": bool(data_dict["source_task_ids"]),
            "field_mappings": data_dict.get("field_mappings", {}),
        }

        summary = ReportUtils.normalize_summary_metrics(summary)
        return summary

    @staticmethod
    def _generate_task_report_async(task_id, name, description, lock,
                                    ai_analysis=False):
        """异步生成任务报告。

        迁移说明：去掉手动的 commit/rollback，仓储方法自行管理事务；
        _create_report_record 等由 ReportDataBuilder 委托仓储完成写入。
        去重锁由调用方传入，在 finally 中释放（分布式锁替代原进程内 set）。

        INT-117 可观察性：每个阶段经 _StageSpan 埋点（轨迹注册表 + 慢阶段
        WARNING + 时长日志）；失败路径（验证失败/数据准备失败/异常）一律
        ERROR 日志 + report_generated 失败事件，不再静默返回。
        """
        try:
            log_and_emit('INFO', 'report', f'[generate_task_report_async] Starting for task_id={task_id}', task_id=task_id)

            with _StageSpan(task_id, GenerationStage.VALIDATE_TASK):
                task, results, error = ReportDataBuilder._validate_task_and_get_results(task_id)
            if error:
                error_msg = _error_message(error)
                log_and_emit('ERROR', 'report',
                             f'[generate_task_report_async] 任务验证失败: {error_msg}',
                             task_id=task_id)
                _emit_report_event('report_generated', {
                    'taskId': task_id,
                    'success': False,
                    'error': error_msg,
                })
                return

            with _StageSpan(task_id, GenerationStage.CHECK_EXISTING):
                existing_report = report_repository.get_report_by_task_id_raw(task_id)
            if existing_report:
                _emit_report_event('report_generated', {
                    'taskId': task_id,
                    'reportId': existing_report.id,
                    'success': True,
                    'status': 'exists'
                })
                return

            if not name:
                task_name = task.get('name') if isinstance(task, dict) else getattr(task, 'name', '')
                name = f"任务报告_{task_name}_{now_cst().strftime('%Y%m%d%H%M%S')}"

            with _StageSpan(task_id, GenerationStage.PREPARE_DATA):
                data_dict = ReportTaskGenerator._prepare_report_data(task, task_id, results)
            if data_dict is None:
                # 失败事件已由 _prepare_report_data 内部按具体原因发布，此处补日志防静默
                log_and_emit('ERROR', 'report',
                             f'[generate_task_report_async] 报告数据准备失败（具体原因见 report_generated 失败事件与上游 WARNING）',
                             task_id=task_id)
                return

            with _StageSpan(task_id, GenerationStage.BUILD_SUMMARY):
                summary = ReportTaskGenerator._build_task_summary(task, task_id, results, data_dict)

            with _StageSpan(task_id, GenerationStage.PERSIST_RECORD):
                # _create_report_record 返回新报告的 id（int）
                new_report_id = ReportDataBuilder._create_report_record(name, task_id, description)
            log_and_emit('DEBUG', 'report', f'[generate_task_report_async] Created report id={new_report_id}', task_id=task_id)

            with _StageSpan(task_id, GenerationStage.PERSIST_SUMMARY):
                summary_id, meta_id = ReportDataBuilder._create_report_summary(new_report_id, task, summary)
            log_and_emit('DEBUG', 'report', f'[generate_task_report_async] Created summary_info id={summary_id}, report_id={new_report_id}', task_id=task_id)

            with _StageSpan(task_id, GenerationStage.PERSIST_DETAIL):
                raw_data_record, metric_stats_record = ReportDataBuilder._create_report_detail_data(new_report_id, summary)
            log_and_emit('DEBUG', 'report', f'[generate_task_report_async] Created detail data for report_id={new_report_id}', task_id=task_id)

            report_id = new_report_id

            # 报告级灵犀分析（用户勾选时异步渲染 HTML；失败只落 ai_analysis 状态，不影响报告）
            if ai_analysis:
                try:
                    from report_service.application.services.report_ai_analysis import (
                        build_task_context,
                        report_ai_analysis_service,
                    )
                    report_ai_analysis_service.trigger(
                        report_id,
                        report_type='standard',
                        name=name,
                        # 用例条目带逐用例维度取值（接管率/时延等），比原始结果行更适合分析
                        context=build_task_context(
                            task, summary, data_dict.get('cases')),
                        # Agent 多轮时工具只允许访问本任务与当前报告
                        task_ids=[task_id],
                    )
                except Exception as _ai_err:  # noqa: BLE001 - 分析提交失败不阻塞报告
                    log_and_emit('WARNING', 'report',
                                 f'[generate_task_report_async] 报告灵犀分析提交失败: {_ai_err}',
                                 task_id=task_id)

            # 报告生成后保持草稿态（draft），由用户确认后再手动发布
            log_and_emit('INFO', 'report', f'[generate_task_report_async] Report generated as draft, report_id={report_id}', task_id=task_id)

            emit_data = {
                'taskId': task_id,
                'reportId': report_id,
                'success': True,
                'status': 'completed'
            }
            with _StageSpan(task_id, GenerationStage.EMIT_DONE):
                log_and_emit('INFO', 'report', f'[generate_task_report_async] Emitting report_generated: {emit_data}', task_id=task_id)
                _emit_report_event('report_generated', emit_data)

        except Exception as e:
            stage = _generation_tracker.current_stage(task_id)
            log_and_emit('ERROR', 'report',
                         f'[generate_task_report_async] Error (stage={stage}): {e}\n{traceback.format_exc()}',
                         task_id=task_id)
            emit_data = {
                'taskId': task_id,
                'success': False,
                'error': '报告生成失败，请稍后重试'
            }
            log_and_emit('INFO', 'report', f'[generate_task_report_async] Emitting error: {emit_data}', task_id=task_id)
            _emit_report_event('report_generated', emit_data)
        finally:
            _generation_tracker.finish(task_id)
            # 释放分布式去重锁（替代原进程内 set.discard）
            if lock is not None:
                lock.release()
