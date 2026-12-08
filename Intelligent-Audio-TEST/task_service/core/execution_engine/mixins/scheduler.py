import threading
import time
import json
from datetime import timedelta
from sqlalchemy import or_, func
from task_service.core.time_utils import utcnow
from task_service.infrastructure.persistence.models import Task, TaskCase
from shared.models.database import get_db_session
from shared.utils.config_manager import config_manager
from shared.utils.service_registry import RedisServiceRegistry
from shared.utils.status_constants import (
    TaskStatus, FINISHED_TASK_STATUSES, TaskCaseStatus, FINISHED_CASE_STATUSES,
    ExecutionStatus, EvaluationStatus,
    ACTIVE_EXECUTION_STATUSES, ACTIVE_EVALUATION_STATUSES,
)
from shared.utils.status_utils import task_case_not_removed, derive_task_case_status
from shared.utils.redis_pubsub import RedisPubSub, create_blocking_redis_client

import logging

logger = logging.getLogger(__name__)

# Redis 任务队列 key
TASK_QUEUE_KEY = 'task:queue'
# BRPOP 阻塞等待默认超时（秒），可经 execution_engine.brpop_timeout 配置覆盖，超时后回退 DB 兜底
DEFAULT_BRPOP_TIMEOUT = 5


class SchedulerMixin:
    """调度器相关的逻辑：初始化、启动、停止、主循环、pending 任务调度

    事件驱动改造: 任务创建时 LPUSH 到 Redis 队列，调度器用 BRPOP 阻塞消费，
    实现零延迟调度。同时保留 DB 轮询作为兜底（防止 Redis 队列丢失或服务重启后遗漏）。
    """

    # 本实例中间态对账时单轮最多恢复的任务数（防止一次性重置过多任务造成抖动）
    _STALLED_RECONCILE_MAX_PER_TICK = 20

    def _init_scheduler(self):
        """初始化并启动后台调度线程（在 _log 方法定义后调用）"""
        if self._scheduler_initialized:
            return

        self.scheduler_stop_event = threading.Event()
        # BRPOP 阻塞消费专用连接（socket_timeout=None，避免客户端读超时先于阻塞超时触发）
        self.redis_blocking_client = create_blocking_redis_client()
        self.scheduler_thread = threading.Thread(
            target=self._scheduler_loop,
            name="TaskScheduler",
            daemon=True
        )
        self.scheduler_thread.start()
        # 定时体检线程：不依赖任务工作线程，兜底收敛孤儿任务的超预算用例
        self.watchdog_thread = threading.Thread(
            target=self._task_hang_watchdog_loop,
            name="TaskHangWatchdog",
            daemon=True
        )
        self.watchdog_thread.start()
        self._scheduler_initialized = True
        self._log(level='INFO', content="任务调度器已启动（Redis 队列 + DB 兜底 + 定时体检）")

    def _start_scheduler(self):
        """启动后台调度线程，用于自动检查和启动 pending 状态的任务"""
        self._init_scheduler()

    def _stop_scheduler(self):
        """停止后台调度线程"""
        self.scheduler_stop_event.set()
        self.scheduler_event.set()  # 唤醒调度器以便快速退出
        if self.scheduler_thread is not None and self.scheduler_thread.is_alive():
            self.scheduler_thread.join(timeout=5)
        watchdog_thread = getattr(self, 'watchdog_thread', None)
        if watchdog_thread is not None and watchdog_thread.is_alive():
            watchdog_thread.join(timeout=5)
        self._log(level='INFO', content="任务调度器已停止")

    def trigger_scheduler_check(self):
        """触发调度器立即检查，用于事件驱动"""
        self.scheduler_event.set()

    def enqueue_task(self, task_id):
        """将任务推入 Redis 队列，供调度器 BRPOP 消费

        在任务创建时调用，实现零延迟调度。
        """
        try:
            client = RedisPubSub().redis_client
            client.lpush(TASK_QUEUE_KEY, str(task_id))
        except Exception as e:
            logger.warning(f"推入 Redis 任务队列失败 (task_id={task_id}): {e}，依赖 DB 兜底")

    def _scheduler_loop(self):
        """调度器主循环：优先用 BRPOP 消费 Redis 队列，超时后 DB 兜底"""
        if self.scheduler_stop_event is None:
            return

        db_check_interval = config_manager.get_value('execution_engine', 'scheduler_interval', 30)
        brpop_timeout = config_manager.get_value('execution_engine', 'brpop_timeout', DEFAULT_BRPOP_TIMEOUT)

        while not self.scheduler_stop_event.is_set():
            try:
                # 优先尝试从 Redis 队列消费（阻塞最多 brpop_timeout 秒）
                self._consume_redis_queue(brpop_timeout)
            except Exception as e:
                logger.warning(f"[Scheduler] Redis 队列消费异常: {e}")

            # DB 兜底：定期检查是否有遗漏的 pending 任务
            try:
                self._schedule_pending_tasks()
            except Exception as e:
                logger.error(f"[Scheduler] DB 兜底调度检查失败: {e}")
            finally:
                try:
                    from shared.models.database import remove_db_session
                    remove_db_session()
                except Exception:
                    logger.debug("调度器循环结束清理 DB session 失败", exc_info=True)

            # 等待下一轮（DB 兜底间隔较长，Redis 队列靠 BRPOP 阻塞实现低延迟）
            # INT-308 停止传播：固定 db_check_interval 拆成 ≤1s 的片轮询停止标志，
            # 调度器停止时 ≤1s 内退出，不再最长等一个 db_check_interval（默认 30s）；
            # 被事件显式唤醒（trigger_scheduler_check / _stop_scheduler）立即进入下一轮。
            self._wait_scheduler_interval(db_check_interval)

    def _wait_scheduler_interval(self, db_check_interval):
        """按拆片等待下一轮调度间隔（INT-308 停止传播）。

        语义与原 scheduler_event.wait(timeout=db_check_interval) + clear() 等价：
        事件到达提前返回并清位；差异仅在等待期间每片检查停止标志。
        """
        remaining = db_check_interval
        while remaining > 0 and not self.scheduler_stop_event.is_set():
            slice_wait = min(1.0, remaining)
            if self.scheduler_event.wait(timeout=slice_wait):
                self.scheduler_event.clear()
                return
            remaining -= slice_wait

    def _consume_redis_queue(self, brpop_timeout):
        """从 Redis 队列 BRPOP 消费任务 ID，立即尝试启动"""
        if self.scheduler_stop_event is not None and self.scheduler_stop_event.is_set():
            return

        try:
            # BRPOP 阻塞等待，超时后返回 None（专用连接 socket_timeout=None，见 _init_scheduler）
            result = self.redis_blocking_client.brpop(TASK_QUEUE_KEY, timeout=brpop_timeout)
            if result is None:
                return

            # result = (key_bytes, value_bytes)
            _, task_id_bytes = result
            task_id_str = task_id_bytes.decode('utf-8') if isinstance(task_id_bytes, bytes) else task_id_bytes

            try:
                task_id = int(task_id_str)
            except ValueError:
                logger.warning(f"[Scheduler] Redis 队列收到无效 task_id: {task_id_str}")
                return

            # 归属校验：多实例下只执行归属本实例（或未归属）的任务
            my_instance_id = getattr(self, 'instance_id', None)
            owner = None
            try:
                db_session = get_db_session()
                try:
                    owned_row = db_session.query(Task.worker_instance_id).filter(Task.id == task_id).first()
                    owner = owned_row[0] if owned_row else None
                finally:
                    db_session.close()
            except Exception as e:
                logger.warning(f"[Scheduler] 查询任务 {task_id} 归属失败: {e}")

            if owner and owner != my_instance_id:
                # 归属其他实例：对方存活则放回队列等其消费；对方已下线则收养（置 NULL）后放回
                if owner not in self._get_alive_instance_ids():
                    try:
                        adopt_session = get_db_session()
                        try:
                            adopt_session.query(Task).filter(
                                Task.id == task_id,
                                Task.worker_instance_id == owner,
                            ).update({Task.worker_instance_id: None}, synchronize_session=False)
                            adopt_session.commit()
                            logger.info(f"[Scheduler] 收养孤儿任务 {task_id}（归属实例 {owner} 已下线）")
                        finally:
                            adopt_session.close()
                    except Exception as e:
                        logger.warning(f"[Scheduler] 收养任务 {task_id} 失败: {e}")
                # 放回队列，待归属方（或收养后的任一实例）消费；sleep 防空转
                self.redis_blocking_client.lpush(TASK_QUEUE_KEY, task_id_str)
                time.sleep(0.2)
                return

            # 检查任务是否已在运行或队列中
            if task_id in self.workers and self.workers[task_id].is_alive():
                return

            with self.queue_lock:
                if any(t['id'] == task_id for t in self.task_queue):
                    return

            # 尝试启动任务
            try:
                success, message = self.start_task(task_id)
                if success:
                    self._log(level='INFO', content=f"任务 {task_id} 从 Redis 队列消费并启动成功")
                else:
                    self._log(level='DEBUG', content=f"任务 {task_id} 从 Redis 队列消费但启动失败: {message}")
            except Exception as e:
                logger.error(f"[Scheduler] Redis 队列消费启动任务 {task_id} 失败: {e}")
        except Exception as e:
            logger.warning(f"[Scheduler] BRPOP 消费异常: {e}")

    def _schedule_pending_tasks(self):
        """DB 兜底：检查并自动启动 pending 状态的任务

        调度规则（差异#2 收尾：互斥依据由 task.type 迁至执行画像 ——
        含物理用例的任务占 e2e 单飞槽位，API 用例按 api_ids 并发互斥）：
        - 物理任务：同时只能运行一个
        - API 任务：可以并发运行，但不能使用相同的 API
        """
        local_db_session = get_db_session()
        try:
            # 孤儿收养：归属实例已下线的任务解除归属（中间态回退 PENDING），
            # 保证死实例名下的任务可被任一存活实例重新拉起
            self._adopt_orphan_tasks(local_db_session)

            # 本实例中间态对账：工作线程已死但任务仍停留 queued/running 时回退 PENDING，
            # 避免 DB 兜底只扫 pending 导致任务永久卡住（回退后本轮 pending 扫描即会拉起）
            self._reconcile_stalled_local_tasks(local_db_session)

            # 归属过滤：只拉起归属本实例（或未归属）的 PENDING 任务
            my_instance_id = getattr(self, 'instance_id', None)
            pending_tasks = local_db_session.query(Task).filter(
                Task.status == TaskStatus.PENDING,
                Task.deleted == False,  # noqa: E712
                or_(
                    Task.worker_instance_id.is_(None),
                    Task.worker_instance_id == my_instance_id,
                ),
            ).order_by(Task.created_at.asc()).all()

            if not pending_tasks:
                return

            # INT-40：start_task 内部会 close 线程共享的 scoped session，
            # 循环若跨该调用持有 ORM 对象，对象被 expunge（且已被本方法/
            # start_task 的 commit 过期）后访问属性即抛 DetachedInstanceError，
            # 整轮兜底调度中止。先抽取纯数据，循环内不持有 ORM 对象。
            from task_service.infrastructure.persistence.task_repository import task_repository
            profiles = task_repository.get_execution_profiles([t.id for t in pending_tasks])
            candidates = [(t.id, profiles.get(t.id, {'has_physical': False, 'api_ids': []}))
                          for t in pending_tasks]

            for task_id, profile in candidates:
                if self.scheduler_stop_event.is_set():
                    break

                if task_id in self.workers and self.workers[task_id].is_alive():
                    continue

                with self.queue_lock:
                    if any(t['id'] == task_id for t in self.task_queue):
                        continue

                has_physical = profile['has_physical']
                api_ids = profile['api_ids']

                can_run = False

                if has_physical and self.running_e2e:
                    can_run = False
                elif set(api_ids) & self.running_apis:
                    can_run = False
                else:
                    can_run = True

                if can_run:
                    try:
                        success, message = self.start_task(task_id)
                        if success:
                            self._log(level='INFO', content=f"任务 {task_id} DB兜底调度启动成功")
                    except Exception as e:
                        logger.error(f"[Scheduler] DB兜底自动启动任务 {task_id} 失败: {e}")

        except Exception as e:
            logger.error(f"[Scheduler] DB兜底调度处理失败: {e}")
        finally:
            local_db_session.close()

    def _reconcile_stalled_local_tasks(self, local_db_session):
        """本实例中间态对账：工作线程已死但任务仍停留 queued/running 时回退 PENDING。

        背景：任务线程异常退出（或派发链路抖动）后，DB 状态可能停留在
        queued/running，而 DB 兜底调度只扫描 pending，任务会被永久卡住。

        仅处理「派发阶段」的 queued/running：
        - evaluating/reevaluating 由 evaluation_service 推进，重置会触发整任务重跑；
        - 归属本实例；多实例下不碰 NULL 归属，避免误抢其它实例在跑的任务；
        - 无存活本地 worker、不在本地队列、无已置位停止信号；
        - updated_at 已超过 running_reconcile_stale_seconds（默认 180s），
          给刚启动的 worker 留出注册与首轮更新时间；
        - 仍存在待执行（pending/queued）用例，避免「只差收尾」的任务整单重跑；
          用例全部处于 running 的任务不自动重置（可能仍有执行器在跑），仅记录告警。
        """
        staleness = config_manager.get_value(
            'execution_engine', 'running_reconcile_stale_seconds', 180)
        if not staleness or staleness <= 0:
            return

        my_instance_id = getattr(self, 'instance_id', None)
        if not my_instance_id:
            owner_cond = Task.worker_instance_id.is_(None)
        else:
            owner_cond = Task.worker_instance_id == my_instance_id
            if len(self._get_alive_instance_ids()) <= 1:
                # 单实例存活时 NULL 归属任务同样只能由本实例推进
                owner_cond = or_(owner_cond, Task.worker_instance_id.is_(None))

        cutoff = utcnow() - timedelta(seconds=staleness)
        rows = local_db_session.query(Task.id).filter(
            Task.status.in_([TaskStatus.QUEUED, TaskStatus.RUNNING]),
            Task.deleted == False,  # noqa: E712
            owner_cond,
            Task.updated_at < cutoff,
        ).order_by(Task.updated_at.asc()).limit(
            self._STALLED_RECONCILE_MAX_PER_TICK * 5).all()
        if not rows:
            return

        candidate_ids = []
        for (task_id,) in rows:
            if task_id in self.workers and self.workers[task_id].is_alive():
                continue
            with self.queue_lock:
                if any(t['id'] == task_id for t in self.task_queue):
                    continue
            stop_event = self.stop_flags.get(task_id)
            if stop_event is not None and stop_event.is_set():
                continue
            candidate_ids.append(task_id)

        if not candidate_ids:
            return

        # 只恢复仍有待执行用例的任务；用例全部 running 的留在原位观察
        status_counts = {}
        for task_id, exec_status, cnt in local_db_session.query(
            TaskCase.task_id, TaskCase.execution_status, func.count()
        ).filter(
            TaskCase.task_id.in_(candidate_ids),
            task_case_not_removed(TaskCase),
        ).group_by(TaskCase.task_id, TaskCase.execution_status).all():
            status_counts.setdefault(task_id, {})[exec_status] = cnt

        resettable = []
        stuck_running = []
        for task_id in candidate_ids:
            counts = status_counts.get(task_id, {})
            pending_like = (counts.get(ExecutionStatus.PENDING, 0)
                            + counts.get(ExecutionStatus.QUEUED, 0))
            if pending_like > 0:
                resettable.append(task_id)
            elif counts.get(ExecutionStatus.RUNNING, 0) > 0:
                stuck_running.append(task_id)

        newly_stuck = [t for t in stuck_running
                       if t not in getattr(self, '_stuck_reported_ids', set())]
        self._stuck_reported_ids = set(stuck_running)
        if newly_stuck:
            logger.warning(
                "[Scheduler] 工作线程已退出但用例仍为 running 的任务（不自动重置，需人工确认）: %s",
                newly_stuck)

        if not resettable:
            return

        resettable = resettable[:self._STALLED_RECONCILE_MAX_PER_TICK]
        try:
            # 二次 CAS 校验（状态 + 陈旧时间），避免与刚启动/刚更新的任务竞争
            updated = local_db_session.query(Task).filter(
                Task.id.in_(resettable),
                Task.status.in_([TaskStatus.QUEUED, TaskStatus.RUNNING]),
                Task.updated_at < cutoff,
            ).update({
                Task.status: TaskStatus.PENDING,
                Task.completed_at: None,
            }, synchronize_session=False)
            local_db_session.commit()
            if updated:
                logger.warning(
                    "[Scheduler] 本实例工作线程丢失，任务回退 PENDING 重新派发: %s", resettable)
            if updated != len(resettable):
                logger.info(
                    "[Scheduler] 中间态对账部分任务已被并发推进（预期 %s，实际 %s）",
                    len(resettable), updated)
        except Exception as e:
            local_db_session.rollback()
            logger.error("[Scheduler] 本实例中间态对账失败: %s", e)

    def _get_alive_instance_ids(self):
        """存活实例 ID 集合（含本实例）。Redis 不可用时返回仅含本实例的集合。"""
        try:
            alive = RedisServiceRegistry().get_alive_ids('task_service')
        except Exception as e:
            logger.warning(f"[Scheduler] 获取存活实例列表失败: {e}")
            alive = set()
        my_instance_id = getattr(self, 'instance_id', None)
        if my_instance_id:
            alive.add(my_instance_id)
        return alive

    def _adopt_orphan_tasks(self, local_db_session):
        """收养归属已下线实例的任务。

        归属实例心跳过期（已下线，不再可被 get_alive_ids 发现）的任务，
        对任何存活实例都不再可靠推进：
        - worker_instance_id 置 NULL（解除归属）；
        - 中间态（queued/running/...）回退 PENDING，交 DB 兜底调度重新拉起；
        - 中间态任务的**用例行一并复位**：执行 queued/running、评估活跃的用例
          回到 pending，否则任务虽被重新拉起，调度只挑 pending 用例，残留的
          running/queued 行会永远等不到执行方（收尸只能靠 24h 仲裁）；
        - 终态任务保持不动（仅解除归属，不需重跑）。
        """
        alive_ids = self._get_alive_instance_ids()
        orphan_rows = local_db_session.query(Task.id).filter(
            Task.deleted == False,  # noqa: E712
            Task.worker_instance_id.isnot(None),
            Task.worker_instance_id.notin_(alive_ids),
        ).all()
        if not orphan_rows:
            return
        ids = [row[0] for row in orphan_rows]
        try:
            local_db_session.query(Task).filter(Task.id.in_(ids)).update(
                {Task.worker_instance_id: None}, synchronize_session=False)
            resettable_ids = [row[0] for row in local_db_session.query(Task.id).filter(
                Task.id.in_(ids),
                Task.status.notin_(FINISHED_TASK_STATUSES),
            ).all()]
            if resettable_ids:
                local_db_session.query(Task).filter(
                    Task.id.in_(resettable_ids),
                ).update({
                    Task.status: TaskStatus.PENDING,
                    Task.completed_at: None,
                }, synchronize_session=False)
                # 用例行复位：只归零活跃态（执行 queued/running、评估活跃），
                # 已终态的用例保持原结果，避免无辜重跑
                case_reset_count = local_db_session.query(TaskCase).filter(
                    TaskCase.task_id.in_(resettable_ids),
                    task_case_not_removed(TaskCase),
                    or_(
                        TaskCase.execution_status.in_(ACTIVE_EXECUTION_STATUSES),
                        TaskCase.evaluation_status.in_(ACTIVE_EVALUATION_STATUSES),
                    ),
                ).update({
                    TaskCase.execution_status: ExecutionStatus.PENDING,
                    TaskCase.evaluation_status: EvaluationStatus.PENDING,
                    TaskCase.status: derive_task_case_status(
                        ExecutionStatus.PENDING, EvaluationStatus.PENDING),
                    TaskCase.started_at: None,
                    TaskCase.completed_at: None,
                    TaskCase.duration: None,
                    TaskCase.error_message: None,
                }, synchronize_session=False)
            else:
                case_reset_count = 0
            local_db_session.commit()
            logger.info(
                f"[Scheduler] 孤儿收养完成，重置 {len(resettable_ids)} 个任务、"
                f"{case_reset_count} 条用例（归属实例已下线）")
        except Exception as e:
            local_db_session.rollback()
            logger.error(f"[Scheduler] 孤儿收养失败: {e}")

    # ---- 定时体检：无任务循环支撑的脏行兜底收敛 ----

    def _task_hang_watchdog_loop(self):
        """定时体检线程：周期扫描超预算活跃用例并收尾孤儿任务。

        任务主循环内的挂起仲裁只在本地有工作线程时生效。归属实例已下线、
        进程重启后无人持有的中间态任务没有引擎循环，超预算的活跃行会永久
        残留（如需求 494：任务行 running 但 13 行 calculating 无人体检）。
        本线程不依赖任务工作线程，按 task_hang_watchdog_interval 周期扫描。
        """
        interval = config_manager.get_value(
            'execution_engine', 'task_hang_watchdog_interval', 60)
        try:
            interval = max(10, int(interval))
        except (TypeError, ValueError):
            interval = 60
        while not self.scheduler_stop_event.wait(timeout=interval):
            try:
                self._scan_orphan_active_tasks()
            except Exception as e:
                logger.error(f"[Watchdog] 定时体检失败: {e}")
            finally:
                try:
                    from shared.models.database import remove_db_session
                    remove_db_session()
                except Exception:
                    logger.debug("体检线程清理 DB session 失败", exc_info=True)

    def _scan_orphan_active_tasks(self):
        """扫描归属本实例/未归属且无本地工作线程的中间态任务并触发仲裁。"""
        local_db_session = get_db_session()
        try:
            my_instance_id = getattr(self, 'instance_id', None)
            owner_cond = Task.worker_instance_id.is_(None)
            if my_instance_id:
                owner_cond = or_(owner_cond, Task.worker_instance_id == my_instance_id)
            rows = local_db_session.query(Task.id).filter(
                Task.status.in_([
                    TaskStatus.QUEUED, TaskStatus.RUNNING, TaskStatus.EVALUATING,
                    TaskStatus.REEVALUATE_QUEUED, TaskStatus.REEVALUATING,
                ]),
                Task.deleted == False,  # noqa: E712
                owner_cond,
            ).all()
            candidate_ids = []
            for (task_id,) in rows:
                if task_id in self.workers and self.workers[task_id].is_alive():
                    continue
                with self.queue_lock:
                    if any(t['id'] == task_id for t in self.task_queue):
                        continue
                stop_event = self.stop_flags.get(task_id)
                if stop_event is not None and stop_event.is_set():
                    continue
                candidate_ids.append(task_id)
        finally:
            local_db_session.close()

        for task_id in candidate_ids:
            try:
                self._arbitrate_hung_cases(
                    task_id, include_execution_stuck=True,
                    silent_seconds=0, publish_task_event=False)
                self._finalize_orphan_task(task_id)
            except Exception as e:
                logger.error(f"[Watchdog] 任务 {task_id} 定时体检失败: {e}")

    def _finalize_orphan_task(self, task_id):
        """全部用例已终态时收尾孤儿任务；仍有未终态用例则留待下一轮观察。

        仍未终态的用例通常是待执行/待评估行——交由 DB 兜底调度（中间态对账
        回退 PENDING 后重新派发）处理，此处不越权判失败。
        """
        local_db_session = get_db_session()
        try:
            task = local_db_session.get(Task, task_id)
            if task is None or task.status in FINISHED_TASK_STATUSES:
                return
            if task.status == TaskStatus.PAUSED:
                return
            if task.status in (TaskStatus.REEVALUATE_QUEUED, TaskStatus.REEVALUATING):
                # 重评估任务由 evaluation_service 的 ReevaluationExecutor 收敛；
                # 提交窗口内用例行可能仍是上一轮的 failed，task_service 不越权
                # 提前把任务收尾为 failed（任务 494 事故）
                return
            not_removed = task_case_not_removed(TaskCase)
            remaining = local_db_session.query(func.count(TaskCase.id)).filter(
                TaskCase.task_id == task_id,
                not_removed,
                TaskCase.status.notin_(FINISHED_CASE_STATUSES),
            ).scalar() or 0
            if remaining > 0:
                return
            has_failed = local_db_session.query(func.count(TaskCase.id)).filter(
                TaskCase.task_id == task_id,
                not_removed,
                TaskCase.status == TaskCaseStatus.FAILED,
            ).scalar() or 0
        finally:
            local_db_session.close()

        stop_event = self.stop_flags.get(task_id) or threading.Event()
        self._finalize_task_status(task_id, task, stop_event)
        if has_failed > 0:
            self._publish_task_failed_event(task_id, include_execution_stuck=True)
        self._log(
            level='WARNING',
            content=(f"定时体检收尾孤儿任务 {task_id}：用例已全部终态"
                     f"（失败 {has_failed} 个），任务状态已收敛"),
            task_id=task_id)
