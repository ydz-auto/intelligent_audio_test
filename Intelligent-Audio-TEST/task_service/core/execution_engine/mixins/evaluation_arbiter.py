# -*- coding: utf-8 -*-
"""忙等退避与评估挂起超时仲裁 Mixin（INT-120）。

执行引擎忙等循环的纵深防御（INT-95 复跑事故：评估挂起 → 主循环每轮刷屏
24.5 万行等待日志、任务永不收敛需手工 UPDATE）：

- 退避：等待执行中/评估中用例时按递增间隔轮询（间隔自 wait_initial_interval
  倍增至 wait_max_interval），事件通知到达或活跃集合变化（有进展）即重置，
  正常路径等待仍以事件驱动为主，无感知劣化；
- 仲裁：按「每个用例自身的时间预算」判定挂起，而不是「全局状态快照多久
  没变」。执行与评估都是异步长耗时链路（单轮跑音可达小时级，评估排队+
  计算可达 eval_max_wait_time），快照不变只说明没有用例换状态，不代表
  用例已死；用固定 3600s/600s 的全局静默阈值会把合法长用例误判失败。
  - 执行中：now - started_at ≥ execution_hang_timeout（24h；未开始执行的
    pending/queued 用例回落到 now - created_at ≥ test_case_wait_time）；
  - 评估中（执行已结束）：now - completed_at ≥ evaluation_hang_timeout；
  命中后按 INT-107 终态口径判 failed（evaluation_status=FAILED、status 推导
  failed、原因写 error_message），逐用例发布 CASE_EVENTS/CASE_FAILED，
  任务级发布 TASK_EVENTS/TASK_FAILED，主循环下一轮即满足退出条件，
  任务由 _finalize_task_status 自然收敛，无需人工干预。
"""
import logging
import time

from shared.models.database import get_db_session
from shared.utils.status_constants import (
    TaskStatus, ExecutionStatus, EvaluationStatus,
    ACTIVE_EXECUTION_STATUSES, ACTIVE_EVALUATION_STATUSES,
)
from shared.utils.status_utils import derive_task_case_status, task_case_not_removed
from task_service.core.time_utils import utcnow
from task_service.infrastructure.persistence.models import Task, TaskCase

logger = logging.getLogger(__name__)

# 仲裁原因标记（事件 payload 用，供消费方区分终态来源）
ARBITRATION_REASON_EVALUATION_HANG = 'evaluation_hang_timeout'
ARBITRATION_REASON_EXECUTION_HANG = 'execution_hang_timeout'

# 挂起判 failed 的原因话术（写入 task_case_relations.error_message）
EVALUATION_HANG_ERROR_MESSAGE = (
    '评估挂起超时：已 {silent_seconds}s 无终态更新（阈值 {timeout_seconds}s），'
    '执行引擎超时仲裁判定评估失败'
)
EXECUTION_HANG_ERROR_MESSAGE = (
    '执行挂起超时：已运行 {silent_seconds}s（阈值 {timeout_seconds}s），'
    '执行引擎超时仲裁判定执行失败'
)

# 评估尝试观测缓存的任务数上限（超出按插入顺序淘汰最旧任务），
# 避免长驻进程观测表无界增长
EVAL_OBSERVE_MAX_TASKS = 500

# 重评估由 evaluation_service 收敛（ReevaluationExecutor.maybe_finalize），
# 其提交窗口内用例行可能仍是上一轮的 failed，task_service 不越权收尾
REEVALUATION_TASK_STATUSES = (TaskStatus.REEVALUATE_QUEUED, TaskStatus.REEVALUATING)


class EvaluationArbiterMixin:
    """忙等退避与评估挂起超时仲裁

    依赖 ExecutionEngine 实例上的共享属性：
    - evaluation_hang_timeout / execution_hang_timeout / wait_initial_interval /
      wait_max_interval / test_case_wait_time（config_manager 加载，秒）
    - task_wait_states = {}（每任务等待状态，__new__ 初始化、清理时弹出）
    - _log / _emit_progress / _emit_alert / _wait_completion_event
    """

    # ---- 等待状态管理 ----

    def _get_wait_state(self, task_id):
        """获取（或惰性创建）任务的等待退避状态"""
        state = self.task_wait_states.get(task_id)
        if state is None:
            state = {
                'interval': self.wait_initial_interval,
                'progress_at': time.time(),
                'last_log_at': 0.0,
                'snapshot': None,
            }
            self.task_wait_states[task_id] = state
        return state

    def _reset_wait_state(self, task_id):
        """清除任务等待状态（任务收尾/恢复派发时）"""
        self.task_wait_states.pop(task_id, None)

    def _reset_wait_interval(self, state):
        """仲裁或进展后重置退避间隔与挂起计时起点"""
        state['interval'] = self.wait_initial_interval
        state['progress_at'] = time.time()

    # ---- 活跃集合快照（进展检测） ----

    def _active_cases_snapshot(self, task_id):
        """当前活跃用例快照：(id, execution_status, evaluation_status) 有序元组。

        任一用例完成或状态推进都会改变快照 → 视为有进展，重置挂起计时；
        快照恒定（含状态字段）超过阈值即判定挂起。
        """
        session = get_db_session()
        try:
            rows = session.query(
                TaskCase.id, TaskCase.execution_status, TaskCase.evaluation_status,
            ).filter(
                TaskCase.task_id == task_id,
                (TaskCase.execution_status.in_(ACTIVE_EXECUTION_STATUSES))
                | (TaskCase.evaluation_status.in_(ACTIVE_EVALUATION_STATUSES)),
            ).all()
            return tuple(sorted(rows))
        finally:
            session.close()

    @staticmethod
    def _count_snapshot_actives(snapshot):
        """从快照统计执行侧/评估侧活跃用例数"""
        exec_active = sum(
            1 for _, exec_st, _ in snapshot if exec_st in ACTIVE_EXECUTION_STATUSES)
        eval_active = sum(
            1 for _, _, eval_st in snapshot if eval_st in ACTIVE_EVALUATION_STATUSES)
        return exec_active, eval_active

    # ---- 主循环等待路径（task_dispatch._handle_no_pending_case 调用） ----

    def _wait_active_cases_with_backoff(self, task_id, stop_event=None):
        """主循环等待执行中/评估中用例：退避轮询 + 挂起仲裁（INT-120）。

        替代原先每轮固定日志 + 固定间隔的忙等：日志跟随 wait_max_interval
        节流（挂起场景同 logger 5 分钟 < 20 条），间隔倍增封顶；事件通知
        到达时等待提前返回，正常路径不受影响。
        INT-308：stop_event 透传给等待点，任务停止时等待立即中断。
        """
        state = self._get_wait_state(task_id)
        snapshot = self._active_cases_snapshot(task_id)
        if snapshot != state['snapshot']:
            state['snapshot'] = snapshot
            self._reset_wait_interval(state)

        exec_active, eval_active = self._count_snapshot_actives(snapshot)
        silent_seconds = time.time() - state['progress_at']

        if self._arbitrate_on_hang(task_id, exec_active, eval_active, silent_seconds):
            self._reset_wait_interval(state)
            return

        self._log_active_wait(task_id, exec_active, eval_active, silent_seconds, state)
        self._wait_completion_event(task_id, timeout=state['interval'], stop_event=stop_event)
        state['interval'] = min(state['interval'] * 2, self.wait_max_interval)

    def _arbitrate_on_hang(self, task_id, exec_active, eval_active, silent_seconds):
        """按「每用例时间预算」触发仲裁，返回是否发生了仲裁。

        不再用全局静默时长当判据：评估是异步链路，长用例执行/评估期间
        状态字段本来就长时间不变，全局静默阈值会误杀合法长用例。
        """
        if exec_active == 0 and eval_active == 0:
            return False
        return self._arbitrate_hung_cases(
            task_id, include_execution_stuck=exec_active > 0, silent_seconds=silent_seconds)

    def _log_active_wait(self, task_id, exec_active, eval_active, silent_seconds, state):
        """等待日志：跟随 wait_max_interval 节流输出，不再每轮刷屏"""
        now = time.time()
        if now - state['last_log_at'] < self.wait_max_interval:
            return
        state['last_log_at'] = now
        self._log(level='DEBUG', content=(
            f"等待 {exec_active + eval_active} 个执行中/评估中的用例完成 "
            f"(执行中: {exec_active}, 评估中: {eval_active})，"
            f"已 {int(silent_seconds)}s 无进展..."), task_id=task_id)

    # ---- 等待循环辅助（task_finalize._wait_for_cases_completion 每拍调用） ----

    def _register_wait_tick(self, task_id):
        """等待循环每拍：刷新活跃快照并登记进展，返回 (state, snapshot)"""
        state = self._get_wait_state(task_id)
        snapshot = self._active_cases_snapshot(task_id)
        if snapshot != state['snapshot']:
            state['snapshot'] = snapshot
            self._reset_wait_interval(state)
        return state, snapshot

    def _log_throttled(self, state, log_callable, *args, **kwargs):
        """按 wait_max_interval 节流的周期日志"""
        now = time.time()
        if now - state['last_log_at'] < self.wait_max_interval:
            return
        state['last_log_at'] = now
        log_callable(*args, **kwargs)

    # ---- 仲裁核心 ----

    @staticmethod
    def _task_attempt_boundary(task):
        """本轮任务尝试起点：取「本轮开始时间」与「上一轮收尾时间」的较大者。

        重新执行（retry）只把任务置回 pending，不清上一轮 started_at/
        completed_at；新一轮真正开跑时 _run_task 会刷新 started_at。行锚点
        早于该边界说明是上一轮遗留、本轮被重新排队的行，仲裁须按本轮起点
        重新计时（对齐 _observe_eval_attempts 的评估侧重置口径）。
        """
        if task is None:
            return None
        boundary = task.started_at
        if task.completed_at is not None and (
                boundary is None or task.completed_at > boundary):
            boundary = task.completed_at
        return boundary

    def _case_hang_elapsed(self, tc, include_execution_stuck, now,
                           eval_active_since=None, attempt_boundary=None):
        """单用例挂起判定：返回 (已运行秒数, 预算秒数) 或 None（未超预算）。

        以用例自身时间戳为锚点，而非全局状态快照：
        - 执行中：started_at 起算 execution_hang_timeout；未开始（无
          started_at，仍在 pending/queued 排队）回落到 created_at 起算
          test_case_wait_time；若锚点早于本轮任务尝试起点（重新执行后行
          被重新排队，但 created_at 仍是上一轮的时间），按本轮起点重新
          计时，避免重执行后当拍被判超时；
        - 评估中（执行已结束）：completed_at 起算 evaluation_hang_timeout；
          该列为空（physical 用例行常态）时依次回落到 started_at、本轮任务
          尝试起点，最后才用 created_at（任务 517：created_at 早于开跑 4h，
          曾把启动前的排队等待算成评估耗时导致误杀）；
          若观测到该行是「终态翻回活跃」（重评估/评估重试），优先用观测到的
          新一轮评估起点 eval_active_since（旧 completed_at 可能是数天前的，
          直接按旧锚点会当拍误杀刚排队的新一轮评估）。
        """
        if tc.execution_status in ACTIVE_EXECUTION_STATUSES:
            if not include_execution_stuck:
                return None
            if tc.started_at is not None:
                anchor, budget = tc.started_at, self.execution_hang_timeout
            else:
                anchor, budget = tc.created_at, self.test_case_wait_time
            if (attempt_boundary is not None and anchor is not None
                    and anchor < attempt_boundary):
                anchor = attempt_boundary
        elif tc.evaluation_status in ACTIVE_EVALUATION_STATUSES:
            # 物理用例行执行链路不写 completed_at/started_at（历史数据均为 NULL），
            # 不能回落到 created_at：任务可能创建数小时后才启动（任务 517：14:54
            # 创建、18:50 启动），启动前的排队等待会被算成评估耗时，开跑几分钟
            # 即撞满 4h 预算被误判「评估挂起」。回落到本轮任务尝试边界，
            # 使评估预算从本轮开跑起算。
            anchor = (eval_active_since or tc.completed_at or tc.started_at
                      or attempt_boundary or tc.created_at)
            # 排队态（pending/queued）尚未真正开始计算：评估服务资源紧张时
            # 合法排队可能长达数小时，用计算预算 4h 会把饥饿误杀成挂起
            # （任务 541：170 个用例排队中被判「评估挂起超时」）。此类状态
            # 使用独立的排队预算；running/calculating 仍用计算预算。
            if tc.evaluation_status in (EvaluationStatus.PENDING,
                                        EvaluationStatus.QUEUED):
                budget = getattr(self, 'evaluation_queue_timeout',
                                 self.evaluation_hang_timeout)
            else:
                budget = self.evaluation_hang_timeout
        else:
            return None
        if anchor is None:
            return None
        elapsed = (now - anchor).total_seconds()
        if elapsed < budget:
            return None
        return elapsed, budget

    def _observe_eval_attempts(self, session, task_id, now):
        """观测该任务用例行的评估状态变化，返回 {用例行 id: 新一轮评估起点}。

        重评估/评估重试会把已终态行翻回 queued/running/pending，此时行上的
        completed_at/created_at 仍是上一轮（可达数天前）的锚点，按旧锚点会在
        当拍判挂起并误杀刚排队的新一轮评估（任务 494/510 事故）。判定规则：
        - 终态 → 活跃：以本次观测时刻作为新一轮评估起点；
        - 首次观测即活跃：仅当旧锚点已超预算、且行上有历史 error_message、
          任务处于重评估状态，或行锚点早于本轮任务尝试起点（重新执行把
          失败行翻回活跃并清空了 error_message，锚点仍是上一轮）时，
          按新一轮起算；否则沿用库内锚点，进程重启后仍能及时收敛真正
          挂起的行；
        - 持续活跃：沿用已记录的起点。
        返回的起点只包含仍活跃且需要改锚的行；未命中的行沿用库内锚点。
        """
        cache = getattr(self, '_eval_attempt_observe', None)
        if cache is None:
            cache = {}
            self._eval_attempt_observe = cache
        previous = cache.get(task_id) or {}
        task = session.get(Task, task_id)
        in_reevaluation = (task is not None and task.status in REEVALUATION_TASK_STATUSES)
        # 本轮任务尝试边界：重新执行把任务重置为 pending 时并不清上一轮
        # 收尾时间，行锚点早于「本轮开始时间 / 上一轮收尾时间」即说明是
        # 上一轮遗留、本轮被重新排队的行（不能拿旧锚点当拍判挂起）
        attempt_boundary = self._task_attempt_boundary(task)

        observed = {}
        rows = session.query(TaskCase).filter(
            TaskCase.task_id == task_id,
            task_case_not_removed(TaskCase),
        ).all()
        for tc in rows:
            if tc.evaluation_status not in ACTIVE_EVALUATION_STATUSES:
                observed[tc.id] = (tc.evaluation_status, None)
                continue
            prev = previous.get(tc.id)
            if prev is None:
                db_anchor = tc.completed_at or tc.started_at or tc.created_at
                over_budget = (db_anchor is not None and
                               (now - db_anchor).total_seconds() >= self.evaluation_hang_timeout)
                requeued_in_attempt = (
                    attempt_boundary is not None and db_anchor is not None
                    and db_anchor < attempt_boundary)
                if over_budget and (tc.error_message or in_reevaluation or requeued_in_attempt):
                    active_since = now
                else:
                    active_since = None
            elif prev[0] not in ACTIVE_EVALUATION_STATUSES:
                active_since = now
            else:
                active_since = prev[1]
            observed[tc.id] = (tc.evaluation_status, active_since)

        # 整体替换该任务的观测（行被删除时自然裁剪），并做 LRU 淘汰
        cache.pop(task_id, None)
        cache[task_id] = observed
        while len(cache) > EVAL_OBSERVE_MAX_TASKS:
            cache.pop(next(iter(cache)))
        return {case_id: since for case_id, (_st, since) in observed.items()
                if since is not None}

    def _arbitrate_hung_cases(self, task_id, include_execution_stuck, silent_seconds,
                              publish_task_event=True):
        """挂起超时仲裁：超出自有时间预算的用例判 failed 终态并发布收敛事件。

        用例终态口径见 _finalize_hung_case；事件口径见 _publish_arbitration_events。
        仲裁后主循环下一轮即满足退出条件（无活跃用例），任务由
        _finalize_task_status 自然收敛为 failed，无需人工 UPDATE。

        Args:
            include_execution_stuck: False 仅仲裁评估挂起（执行已完成）；
                True 连执行中超预算的用例一并收敛
            silent_seconds: 全局无进展时长（秒），仅用于日志/话术
            publish_task_event: 是否同时发布任务级 TASK_FAILED。任务主循环
                路径为 True（用例已收敛，任务随即收尾）；定时体检路径传
                False（任务尚未收尾，由 _finalize_orphan_task 统一发事件）

        Returns:
            bool: 是否发生了仲裁（有挂起用例且写库成功）
        """
        session = get_db_session()
        try:
            query = session.query(TaskCase).filter(
                TaskCase.task_id == task_id,
                task_case_not_removed(TaskCase),
                TaskCase.evaluation_status.in_(ACTIVE_EVALUATION_STATUSES)
                | TaskCase.execution_status.in_(ACTIVE_EXECUTION_STATUSES),
            )
            now = utcnow()
            eval_active_since = self._observe_eval_attempts(session, task_id, now)
            # 本轮尝试边界：重新执行后遗留的活跃行按本轮起点重新计时
            attempt_boundary = self._task_attempt_boundary(session.get(Task, task_id))
            hung_cases = []
            for tc in query.all():
                aged = self._case_hang_elapsed(
                    tc, include_execution_stuck, now,
                    eval_active_since=eval_active_since.get(tc.id),
                    attempt_boundary=attempt_boundary)
                if aged is not None:
                    hung_cases.append((tc, aged[0], aged[1]))
            if not hung_cases:
                return False

            finalized = [(tc, self._finalize_hung_case(tc, elapsed, budget))
                         for tc, elapsed, budget in hung_cases]
            session.commit()

            self._publish_arbitration_events(
                task_id, finalized, include_execution_stuck,
                publish_task_event=publish_task_event)
            self.refresh_task_counts_atomic(task_id)

            task = session.get(Task, task_id)
            if task is not None:
                # 计数已由 refresh_task_counts_atomic 原子刷新，此处仅取对象发事件
                self._emit_alert(
                    task_id,
                    f"任务 {task_id} 检测到 {len(hung_cases)} 个用例超出时间预算"
                    f"（执行 {int(self.execution_hang_timeout)}s / 评估 "
                    f"{int(self.evaluation_hang_timeout)}s），已仲裁为 failed 并收敛任务")
                self._emit_progress(task)
            self._log(level='WARNING', content=(
                f"挂起超时仲裁：任务 {task_id} {len(hung_cases)} 个用例超出自身时间预算"
                f"（全局无进展 {int(silent_seconds)}s），已判 failed 并发布收敛事件"),
                task_id=task_id)
            return True
        except Exception as e:
            try:
                session.rollback()
            except Exception:
                logger.debug("仲裁回滚失败 task_id=%s", task_id, exc_info=True)
            self._log(level='ERROR', content=f"挂起超时仲裁失败 task_id={task_id}: {e}", task_id=task_id)
            return False
        finally:
            session.close()

    def _finalize_hung_case(self, tc, silent_seconds, timeout_seconds=None):
        """单个挂起用例判 failed 终态，返回仲裁原因标记（纯逻辑，便于单测）。

        - 执行挂起：execution_status=FAILED（口径同 _finalize_task_status
          未完成用例兜底）；评估未启动（pending/queued）补写 COMPLETED
          （失败由执行侧承载，同 _finalize_dispatch_failure 口径），评估已
          启动置 FAILED，保证两个过程状态都落终态、主循环可退出；
        - 评估挂起（执行已完成）：按 INT-107 终态口径 evaluation_status=FAILED、
          status 由 derive_task_case_status 推导为 failed、原因写 error_message
          （执行侧 completed_at/duration 不动）。
        """
        if tc.execution_status in ACTIVE_EXECUTION_STATUSES:
            tc.execution_status = ExecutionStatus.FAILED
            tc.completed_at = utcnow()
            tc.duration = 0
            if (tc.evaluation_status or EvaluationStatus.PENDING) in (
                    EvaluationStatus.PENDING, EvaluationStatus.QUEUED):
                tc.evaluation_status = EvaluationStatus.COMPLETED
            elif tc.evaluation_status in ACTIVE_EVALUATION_STATUSES:
                tc.evaluation_status = EvaluationStatus.FAILED
            tc.error_message = EXECUTION_HANG_ERROR_MESSAGE.format(
                silent_seconds=int(silent_seconds),
                timeout_seconds=int(timeout_seconds
                                    if timeout_seconds is not None else self.execution_hang_timeout))
            reason = ARBITRATION_REASON_EXECUTION_HANG
        else:
            tc.evaluation_status = EvaluationStatus.FAILED
            tc.error_message = EVALUATION_HANG_ERROR_MESSAGE.format(
                silent_seconds=int(silent_seconds),
                timeout_seconds=int(timeout_seconds
                                    if timeout_seconds is not None else self.evaluation_hang_timeout))
            reason = ARBITRATION_REASON_EVALUATION_HANG
        tc.status = derive_task_case_status(tc.execution_status, tc.evaluation_status)
        return reason

    def _publish_arbitration_events(self, task_id, finalized, include_execution_stuck,
                                    publish_task_event=True):
        """发布仲裁收敛事件：逐用例 CASE_FAILED（可选任务级 TASK_FAILED）

        payload 对齐 evaluation_service._apply_final_status /
        _update_task_status_and_notify 的既有字段，保持查询侧一致。
        EventBus 在 Redis 不可用时内部降级只打日志，不影响写侧主流程。

        Args:
            finalized: [(TaskCase, reason)] 仲裁后的用例与原因标记
            include_execution_stuck: 是否含执行挂起（决定任务级事件原因标记）
            publish_task_event: 是否发布任务级 TASK_FAILED（定时体检路径由
                任务收尾方统一发布，此处传 False 避免提前宣告任务失败）
        """
        from shared.utils.redis_pubsub import EventBus, EventChannel, EventType

        event_bus = EventBus()
        for tc, reason in finalized:
            event_bus.publish(
                EventChannel.CASE_EVENTS,
                EventType.CASE_FAILED,
                {
                    'task_id': str(task_id),
                    'test_case_id': str(tc.test_case_id),
                    'evaluation_status': tc.evaluation_status,
                    'case_status': tc.status,
                    'success': False,
                    'reason': reason,
                },
            )
        if publish_task_event:
            self._publish_task_failed_event(task_id, include_execution_stuck)

    def _publish_task_failed_event(self, task_id, include_execution_stuck):
        """发布任务级 TASK_FAILED 收敛事件（仲裁/体检收尾共用）"""
        from shared.utils.redis_pubsub import EventBus, EventChannel, EventType

        EventBus().publish(
            EventChannel.TASK_EVENTS,
            EventType.TASK_FAILED,
            {
                'task_id': str(task_id),
                'status': TaskStatus.FAILED,
                'reason': (ARBITRATION_REASON_EXECUTION_HANG if include_execution_stuck
                           else ARBITRATION_REASON_EVALUATION_HANG),
            },
        )
