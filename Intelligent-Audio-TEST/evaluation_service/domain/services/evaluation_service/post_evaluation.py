"""评估后状态更新混入：更新 TaskCase 状态、任务统计并通知执行引擎

P0 DDD 改造：移除模块级 infrastructure/acl import，改用方法内延迟导入。

P1.4 改造：所有 TaskCase/Task 读写通过 gRPC 调 task_service。
注意：跨服务调用无原子事务，失败时通过日志告警。

INT-116 改造：TaskCase/Task gRPC 读写对 task_service 瞬时过载（连接池耗尽
导致超时/失败）具备内联重试能力（重试在 ACL 仓储实现内，本混入仍只依赖
注入的 ABC），杜绝用例永久停留 evaluating / 任务永不收敛。
"""
from datetime import datetime, timezone, timedelta
from shared.utils.status_constants import (
    ExecutionStatus, EvaluationStatus, TaskCaseStatus, TaskStatus,
    FINISHED_EXECUTION_STATUSES, FINISHED_CASE_STATUSES, ACTIVE_EVALUATION_STATUSES,
)
from shared.utils.status_utils import derive_task_case_status


class PostEvaluationMixin:
    """评估完成后的状态更新与执行引擎通知"""

    def _post_evaluate_updates(self, task_id, test_case_id=None):
        """
        评估后的状态更新

        更新用例的status字段和统计信息，任务状态由执行引擎统一更新

        P1.4 改造：所有 TaskCase/Task 读写通过 gRPC 调 task_service。
        注意：跨服务调用无原子事务，失败时通过日志告警。
        """
        try:
            task = self._update_task_case_and_progress(task_id, test_case_id)
            if task is not None:
                self._notify_engine_completion(task_id, test_case_id, task)
        except Exception as e:
            self._log(level='ERROR', content=f"评估后更新任务状态失败: {str(e)}", task_id=task_id, test_case_id=test_case_id)

    def _case_has_inflight_evaluation(self, task_id, test_case_id):
        """该用例是否仍有在途评估任务（本进程评估任务注册表）。

        延迟导入基础设施模块，保持 domain 层不依赖 infrastructure。
        注册表不可用时按「无在途」处理，保留原有收口能力。
        """
        if not test_case_id:
            return False
        try:
            from evaluation_service.infrastructure.evaluation_api.api_request_handler import (
                eval_task_registry,
            )
            return bool(eval_task_registry.has_inflight(task_id, str(test_case_id)))
        except Exception:
            return False

    def _update_task_case_and_progress(self, task_id, test_case_id=None):
        """更新 TaskCase 的 evaluation_status 和 status，并更新任务统计信息

        Returns:
            dict: 已更新的任务信息（来自 task_service）；无对应 task 则返回 None
        """
        # P0-1: 通过依赖注入的 ABC 访问 ACL，domain 层不 import infrastructure
        # 1. 读取该任务的所有 TaskCase（P1.4: 通过 gRPC；瞬时失败由仓储内联重试）
        tc_rels = self._task_acl_repo.get_task_case_by_ids(task_id=task_id)
        if not tc_rels:
            return None

        # 2. 收口本次评估对应的用例终态。
        #    只处理 test_case_id 命中的行：原实现扫描整个任务，会把同任务其他
        #    仍在排队/评估中的用例一并翻成 completed，少评/漏评被伪装成成功。
        target_rels = (
            tc_rels if test_case_id is None
            else [tc for tc in tc_rels if str(tc.test_case_id) == str(test_case_id)]
        )
        # 该用例仍有评估任务在途时，queued/pending/calculating 是在途真实状态，
        # 不能提前收口（否则任务会在端点回调前被误判完成；回调丢失即永久假成功）。
        # 在途评估到齐后由正常收口路径写终态；无在途（无维度/全部跳过等零提交路径）
        # 才允许把遗留 active 状态收口，避免永久停留 queued。
        if target_rels and self._case_has_inflight_evaluation(task_id, test_case_id):
            target_rels = []

        any_updated = False
        for tc in target_rels:
            if (tc.evaluation_status in [EvaluationStatus.QUEUED, EvaluationStatus.PENDING,
                                         EvaluationStatus.CALCULATING]
                    and tc.execution_status in FINISHED_EXECUTION_STATUSES):
                # INT-632：评估收口为 completed 时 status 必须按 execution+evaluation
                # 重新推导。原实现保留 tc.status（无维度收尾/重评跳过路径下停留在
                # evaluating），导致 execution/evaluation 均已 completed 而 status
                # 仍卡 evaluating——任务详情/列表持续显示"进行中"假象。
                new_status = derive_task_case_status(tc.execution_status, EvaluationStatus.COMPLETED)
                ok = self._task_acl_repo.update_task_case_status(
                    task_id=task_id,
                    case_id=str(tc.test_case_id),
                    status=new_status or tc.status or TaskCaseStatus.COMPLETED,
                    evaluation_status=EvaluationStatus.COMPLETED,
                    tc_rel_id=tc.id,
                )
                if ok:
                    tc.status = new_status or tc.status or TaskCaseStatus.COMPLETED
                    tc.evaluation_status = EvaluationStatus.COMPLETED
                    any_updated = True
            elif (tc.evaluation_status == EvaluationStatus.COMPLETED
                    and tc.status == TaskCaseStatus.PENDING
                    and tc.execution_status in FINISHED_EXECUTION_STATUSES):
                # 已完成评估的用例：同步 status 字段（覆盖服务重启后 status 停留在 pending 的情况）
                new_status = tc.execution_status
                ok = self._task_acl_repo.update_task_case_status(
                    task_id=task_id,
                    case_id=str(tc.test_case_id),
                    status=new_status,
                    tc_rel_id=tc.id,
                )
                if ok:
                    tc.status = new_status
                    any_updated = True

        # 3. 统计已处理/失败/完成的用例数
        total_cases = len(tc_rels)
        processed_cases = sum(1 for tc in tc_rels if tc.status in FINISHED_CASE_STATUSES)
        failed_cases = sum(1 for tc in tc_rels if tc.status == TaskCaseStatus.FAILED)
        completed_cases = sum(1 for tc in tc_rels if tc.status == TaskCaseStatus.COMPLETED)

        # 4. 读取 Task（P1.4: 通过 gRPC）
        task = self._task_acl_repo.get_task_by_id(task_id)
        if not task:
            return None

        # 5. 当任务处于评估过渡态时，检查是否所有用例都已完成评估
        if task.status == TaskStatus.EVALUATING:
            pending_eval_count = sum(
                1 for tc in tc_rels
                if tc.evaluation_status in ACTIVE_EVALUATION_STATUSES
            )
            if pending_eval_count == 0:
                # 所有用例评估完成，通过 gRPC 更新任务最终状态
                new_task_status = TaskStatus.FAILED if failed_cases > 0 else TaskStatus.COMPLETED
                ok = self._task_acl_repo.update_task_status(task_id, new_task_status)
                self._log(
                    level='INFO' if ok else 'ERROR',
                    content=f"任务 {task_id} 所有用例评估完成，更新状态为 {new_task_status}: {'成功' if ok else '失败'} (completed={completed_cases}, failed={failed_cases})",
                    task_id=task_id,
                    test_case_id=test_case_id,
                )
                task.status = new_task_status
                if ok:
                    self._publish_task_terminal_event(task_id, new_task_status, test_case_id)

        self._log(
            level='DEBUG',
            content=f"评估后更新任务 {task_id} 统计信息: completed={completed_cases}, failed={failed_cases}, total={total_cases}",
            task_id=task_id,
            test_case_id=test_case_id
        )

        return task

    def _publish_task_terminal_event(self, task_id, new_task_status, test_case_id=None):
        """发布任务级终态事件（TASK_COMPLETED/TASK_FAILED）。

        对齐 ResultStatusMixin 的原有行为：评估收敛到终态后发布事件，
        report_service 订阅 TASK_COMPLETED 自动生成任务报告。
        """
        from shared.utils.redis_pubsub import EventBus, EventChannel, EventType

        if new_task_status == TaskStatus.COMPLETED:
            task_event_type = EventType.TASK_COMPLETED
        elif new_task_status == TaskStatus.FAILED:
            task_event_type = EventType.TASK_FAILED
        else:
            return

        try:
            EventBus().publish(
                EventChannel.TASK_EVENTS,
                task_event_type,
                {
                    'task_id': str(task_id),
                    'status': new_task_status,
                    'test_case_id': str(test_case_id) if test_case_id else None,
                },
            )
        except Exception as e:
            self._log(
                level='WARNING',
                content=f"发布任务终态事件失败: {e}",
                task_id=task_id,
                test_case_id=test_case_id,
            )

    def _notify_engine_completion(self, task_id, test_case_id, task):
        """发送进度更新并通知执行引擎某个用例的评估已完成

        事件驱动改造: 同时发布 CaseEvaluationCompleted 事件到 Redis 事件总线，
        task_service 订阅后唤醒等待线程，替代 gRPC 同步通知的强依赖。
        gRPC 调用保留作为同步路径，事件作为异步通知补充。
        """
        # P0-1: 通过依赖注入的 ABC 通知，domain 层不 import shared.clients.grpc_clients
        self._task_acl_repo.notify_task_progress(task_id, force=True)

        # 通过 gRPC 通知 task_service 唤醒等待线程（同步路径，保留兼容）
        self._task_acl_repo.notify_case_completed(task_id)

        # 发布用例评估完成事件到事件总线（异步通知 task_service）
        from shared.utils.redis_pubsub import EventBus, EventChannel, EventType
        EventBus().publish(
            EventChannel.CASE_EVENTS,
            EventType.CASE_EVALUATION_COMPLETED,
            {
                'task_id': str(task_id),
                'test_case_id': str(test_case_id) if test_case_id else None,
                'success': True,
            }
        )
