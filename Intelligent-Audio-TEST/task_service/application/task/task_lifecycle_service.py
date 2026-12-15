# -*- coding: utf-8 -*-
"""TaskLifecycleService — 任务生命周期应用服务。

从 TaskCrudService 拆分而来，专门处理任务运行时生命周期操作：
- start: 启动任务
- retry: 重试失败用例
- control: 运行时控制（暂停/恢复/停止/跳过/单用例重试）
- stop: 停止任务
- rextract: 重新提取设备输出

约定：
- 所有方法返回 dict: {success, message, data, code?}
- 失败信封按库内契约（参照 evaluation_strategy_crud_service）：data 内嵌
  {'code': N} 供网关代理 _resp 经 gRPC data JSON 提升顶层 code（proto 仅
  success/message/data 三字段，INT-982 修复前失败 code 在序列化链丢失，
  私有任务非 owner 403 被网关误映射 HTTP 400）。
- 生命周期操作内部调用 execution_engine
- 通过 task_repository 访问 DB，不直接持有 session
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from shared.utils.status_utils import derive_task_case_status
# INT-302 重执行范围模式（枚举化，拒绝魔法字符串）：缺省 all 保持整任务语义
from shared.models.common_enums import RetryScopeMode
from shared.utils.status_constants import (
    TaskStatus, ExecutionStatus, EvaluationStatus, TaskCaseStatus, ACTIVE_EXECUTION_STATUSES,
    FINISHED_TASK_STATUSES,
)

from task_service.infrastructure.persistence.task_repository import task_repository

logger = logging.getLogger(__name__)

# INT-305：用例移除留痕常量（与仓储层 _REMOVED_CASE_MESSAGE 同值，软删行判定依据）
REMOVED_CASE_MESSAGE = '用例已被移除'


class TaskLifecycleService:
    """任务生命周期应用服务。"""

    def start(self, task_id: int) -> dict:
        """启动任务。"""
        try:
            # 幂等/状态校验：通过仓储获取 Task ORM
            task = task_repository.get_task_for_start_check(task_id)
            if task is None:
                return {'success': False, 'message': '任务 ID 不存在', 'data': {'code': 404}, 'code': 404}

            # INT-573：私有任务执行（start）owner 校验——非 owner 403（共享回落 RBAC）
            denied = self._check_owner_visible(task)
            if denied:
                return denied

            # 幂等：已在运行或排队
            if task.status in (TaskStatus.RUNNING, TaskStatus.QUEUED):
                return {
                    'success': True,
                    'message': '任务已在运行中' if task.status == TaskStatus.RUNNING else '任务已在队列中',
                    'data': {'id': task.id, 'status': task.status},
                }

            # INT-418：COMPLETED 不再允许直接 start —— 已完成的整任务重跑须走
            # retry（重新执行）语义（含结果清理/计数重置）。原实现放行 COMPLETED
            # 后 CAS 只匹配 pending/queued 恒失败，旧回滚分支触发自死锁（已修复），
            # 此处显式拒绝并给出业务指引
            if task.status not in [TaskStatus.PENDING, TaskStatus.FAILED, TaskStatus.STOPPED]:
                if task.status == TaskStatus.COMPLETED:
                    return {'success': False,
                            'message': '任务已完成，不能直接启动；如需重新执行请使用重新执行功能',
                            'data': {'code': 400}, 'code': 400}
                return {'success': False, 'message': '非法的任务状态转换操作', 'data': {'code': 400}, 'code': 400}

            # 重置失败/停止状态（原子提交）
            if task.status in [TaskStatus.FAILED, TaskStatus.STOPPED]:
                if not task_repository.reset_task_for_start(task_id):
                    return {'success': False, 'message': '任务 ID 不存在', 'data': {'code': 404}, 'code': 404}

            # 环境预检
            can_start, err_msg = task_repository.check_environment_for_start(task_id)
            if not can_start:
                return {'success': False, 'message': err_msg, 'data': {'code': 400}, 'code': 400}

            # 调用执行引擎
            from task_service.core.execution_engine import execution_engine
            # INT-573：启动操作人记录（控制操作校验「owner 或启动人」）
            from shared.infrastructure.user_context import get_current_user_id
            task_repository.record_task_starter(task.id, get_current_user_id())
            success, message = execution_engine.start_task(task.id)

            if not success:
                return {'success': False, 'message': message, 'data': {'code': 500}, 'code': 500}

            time_estimate = execution_engine.event_manager.calculate_time_estimate(task)

            return {
                'success': True,
                'message': message,
                'data': {
                    'task_id': str(task.id),
                    # epoch ms 是绝对时刻：naive utcnow().timestamp() 会按本地时区解释，
                    # 东八区下偏 8 小时（INT-2283）
                    'start_time': int(datetime.now(timezone.utc).timestamp() * 1000),
                    'status': TaskStatus.QUEUED if '队列' in message else TaskStatus.RUNNING,
                    'expected_total_time': time_estimate.get('expected_total_time'),
                    'expected_complete_time': time_estimate.get('expected_complete_time'),
                },
            }
        except Exception as e:
            logger.error(f"启动任务失败: {e}", exc_info=True)
            return {'success': False, 'message': str(e), 'data': {'code': 500}, 'code': 500}

    def retry(self, task_id: int, options: dict = None) -> dict:
        """重新执行失败或未完成的用例。

        INT-302：options 可选 {case_ids: [str], mode: 'selected'|'failed_only'|'all'}——
        selected 时仅重执行指定用例（状态机对齐既有 retry 语义：结果重置、
        队列重新入队）；failed_only 仅执行失败/中断或评估失败/中断用例；缺省 all 保持
        整任务语义（既有调用方零改动）。
        """
        options = options or {}
        mode = options.get('mode') or RetryScopeMode.ALL.value
        selected_case_ids = [str(c) for c in (options.get('case_ids') or [])]
        if mode == RetryScopeMode.SELECTED.value and not selected_case_ids:
            return {'success': False, 'message': '选择用例重执行时 case_ids 不能为空', 'data': {'code': 400}, 'code': 400}
        if mode not in (RetryScopeMode.ALL.value, RetryScopeMode.SELECTED.value, RetryScopeMode.FAILED_ONLY.value):
            return {'success': False, 'message': f'非法的重执行范围: {mode}', 'data': {'code': 400}, 'code': 400}

        try:
            task = task_repository.get_task_orm(task_id)
            if task is None:
                return {'success': False, 'message': '未找到任务', 'data': {'code': 404}, 'code': 404}

            # INT-573：私有任务执行（retry）owner 校验——非 owner 403（共享回落 RBAC）
            denied = self._check_owner_visible(task)
            if denied:
                return denied

            if task.status in [TaskStatus.RUNNING, TaskStatus.PAUSED, TaskStatus.QUEUED]:
                from task_service.core.execution_engine import execution_engine
                execution_engine.control_task(task_id, 'stop')

            # 查询需要重试的用例（all=整任务全部未移除用例；范围模式走 scoped 查询）
            if mode == RetryScopeMode.ALL.value:
                retry_cases = task_repository.find_retry_cases(task_id)
            else:
                retry_cases = task_repository.find_retry_cases_scoped(task_id, mode, selected_case_ids)

            if not retry_cases:
                # 空范围不得伪装成功：停止任务时若用例都已在执行/评估阶段终态完成
                # （典型：评估阶段停止且结果已回写），默认的「仅失败用例」范围会
                # 命中 0 条。旧实现返回 success=True，前端固定提示“已发起重新执行”，
                # 实际既不重置也不入队，表现为点击无反应、任务状态不变。
                logger.warning(
                    "重执行范围为空，未重置/未入队: task_id=%s, mode=%s, status=%s",
                    task_id, mode, task.status)
                return {
                    'success': False,
                    'message': '所选范围内没有需要重新执行的用例，请改用「全部用例」后重试',
                    'data': {'code': 400},
                    'code': 400,
                }

            # 「重新执行」语义（INT-302 口径修正）：
            # - all / selected：范围内用例一律重置并重新执行（含已成功用例）——
            #   清旧结果、执行+评估回 PENDING 重新下发设备；
            # - failed_only：按失败阶段分流——
            #   执行未完成（执行失败/中断）→ 删旧结果、重置执行+评估，重新下发设备；
            #   执行已完成但评估失败 → 只重评，保留 algorithm_result（重评估的输入），
            #   仅清旧复核标记，不删执行结果。
            if mode in (RetryScopeMode.ALL.value, RetryScopeMode.SELECTED.value):
                task_repository.cleanup_case_results(
                    task_id, [tc.test_case_id for tc in retry_cases], preserve_test_result=False
                )
                # 单条批量 UPDATE，避免逐用例 merge+commit 的 N 次数据库往返
                task_repository.bulk_reset_task_cases_for_retry(
                    task_id, [tc.id for tc in retry_cases], reset_execution=True
                )
                completed_cases = []
            else:
                completed_cases = [tc for tc in retry_cases if tc.execution_status == ExecutionStatus.COMPLETED]
                incomplete_cases = [tc for tc in retry_cases if tc.execution_status != ExecutionStatus.COMPLETED]

                # 清理旧结果：执行完成的只清复核标记（保留 algorithm_result 供重评），
                # 执行未完成/失败的删结果后重新下发设备。
                if completed_cases:
                    task_repository.cleanup_case_results(
                        task_id, [tc.test_case_id for tc in completed_cases], preserve_test_result=True
                    )
                if incomplete_cases:
                    task_repository.cleanup_case_results(
                        task_id, [tc.test_case_id for tc in incomplete_cases], preserve_test_result=False
                    )

                # 批量重置 TaskCase 状态（各一条 UPDATE）
                task_repository.bulk_reset_task_cases_for_retry(
                    task_id, [tc.id for tc in completed_cases], reset_execution=False
                )
                task_repository.bulk_reset_task_cases_for_retry(
                    task_id, [tc.id for tc in incomplete_cases], reset_execution=True
                )

            # 重新统计并重置任务状态
            task_repository.recount_task_cases(task_id)
            task_repository.reset_task_to_pending(task_id)

            # 触发已执行完成用例的重新评估
            if completed_cases:
                self._trigger_reevaluate(task_id, completed_cases)

            # 解除上一轮「停止/删除用例」写入的评估取消标记：不解除则新一轮评估
            # 提交会在 evaluation_service 被静默核销，任务永远停在评估中。
            # best effort，失败不阻断重执行（评估侧仍有核销兜底）。
            try:
                from shared.clients.grpc_clients import clear_case_evaluation_cancel
                clear_result = clear_case_evaluation_cancel(
                    task_id, [tc.test_case_id for tc in retry_cases])
                if not clear_result.get('success'):
                    logger.warning(
                        f"解除评估取消标记失败(不阻断重执行): task_id={task_id}, "
                        f"{clear_result.get('message')}")
            except Exception as e:
                logger.warning(
                    f"解除评估取消标记 gRPC 调用失败(不阻断重执行): task_id={task_id}, {e}")

            # 启动任务
            from task_service.core.execution_engine import execution_engine
            # INT-573：启动操作人记录（retry 亦属启动，控制校验「owner 或启动人」）
            from shared.infrastructure.user_context import get_current_user_id
            task_repository.record_task_starter(task.id, get_current_user_id())
            success, message = execution_engine.start_task(task.id)

            if not success:
                return {'success': False, 'message': message, 'data': {'code': 500}, 'code': 500}

            return {
                'success': True,
                'message': message or '重试任务已启动',
                'data': {
                    'task_id': str(task.id),
                    # 同 API/设备槽位被占用时只入队不立即执行，状态须如实返回
                    'status': (TaskStatus.QUEUED if '队列' in message
                               else TaskStatus.RUNNING),
                    'retry_mode': mode,
                    'retry_case_count': len(retry_cases),
                },
            }
        except Exception as e:
            logger.error(f"重试任务失败: {e}", exc_info=True)
            return {'success': False, 'message': str(e), 'data': {'code': 500}, 'code': 500}

    def control(self, task_id: int, data: dict) -> dict:
        """任务运行时控制。"""
        try:
            action = data.get('action')
            case_id = data.get('case_id')

            if action == 'retry' and not case_id:
                return self.retry(task_id)

            task = task_repository.get_task_orm(task_id)
            if task is None:
                return {'success': False, 'message': '未找到任务', 'data': {'code': 404}, 'code': 404}

            # INT-573：私有任务控制校验——owner 或启动人放行，其余 403（共享回落 RBAC）
            denied = self._check_control_visible(task)
            if denied:
                return denied

            # 单用例控制
            if action in ['skip', 'retry'] and case_id:
                tc = task_repository.find_task_case(task_id, case_id)
                if tc is None:
                    return {'success': False, 'message': '未找到指定用例关联', 'data': {'code': 404}, 'code': 404}

                if tc.execution_status in ACTIVE_EXECUTION_STATUSES or tc.evaluation_status == EvaluationStatus.RUNNING:
                    return {'success': False, 'message': '用例执行中不允许此操作', 'data': {'code': 400}, 'code': 400}

                if action == 'skip':
                    tc.execution_status = ExecutionStatus.STOPPED
                    tc.evaluation_status = EvaluationStatus.STOPPED
                    tc.status = derive_task_case_status(tc.execution_status, tc.evaluation_status)
                    tc.error_message = tc.error_message or '用例被手动跳过'
                    task_repository.commit_task_case(tc)
                else:  # retry
                    if tc.execution_status == ExecutionStatus.COMPLETED:
                        tc.evaluation_status = EvaluationStatus.PENDING
                        tc.status = derive_task_case_status(tc.execution_status, tc.evaluation_status)
                        tc.error_message = None
                        task_repository.commit_task_case(tc)
                        task_repository.cleanup_case_results(
                            task_id, [case_id], preserve_test_result=True
                        )
                    else:
                        tc.execution_status = ExecutionStatus.PENDING
                        tc.evaluation_status = EvaluationStatus.PENDING
                        tc.status = derive_task_case_status(tc.execution_status, tc.evaluation_status)
                        tc.started_at = None
                        tc.completed_at = None
                        tc.duration = None
                        tc.error_message = None
                        task_repository.commit_task_case(tc)
                        task_repository.cleanup_case_results(
                            task_id, [case_id], preserve_test_result=False
                        )

                    task_repository.recount_task_cases(task_id)
                    task_repository.reset_task_to_pending(task_id)

                # retry 已执行完成的用例，触发重新评估
                if action == 'retry' and tc.execution_status == ExecutionStatus.COMPLETED:
                    self._trigger_reevaluate(task_id, [tc])

                # 如果任务当前没在运行，且是 retry，则尝试重启
                task_status = task_repository.get_task_orm(task_id)
                if action == 'retry' and task_status and task_status.status not in [TaskStatus.RUNNING, TaskStatus.PAUSED]:
                    from task_service.core.execution_engine import execution_engine
                    # INT-573：控制内触发重启亦属启动——记录操作人（owner 或启动人已通过校验）
                    from shared.infrastructure.user_context import get_current_user_id
                    task_repository.record_task_starter(task_id, get_current_user_id())
                    execution_engine.start_task(task_id)

                return {'success': True, 'message': f"Action '{action}' executed successfully", 'data': None}

            # 全局任务控制
            from task_service.core.execution_engine import execution_engine
            success, message = execution_engine.control_task(task_id, action)
            if not success:
                return {'success': False, 'message': message, 'data': {'code': 400}, 'code': 400}

            updated = task_repository.get_task_orm(task_id)
            return {
                'success': True,
                'message': f"Action '{action}' executed successfully",
                'data': {'task_id': str(task_id), 'status': updated.status if updated else None},
            }
        except Exception as e:
            logger.error(f"控制任务失败: {e}", exc_info=True)
            return {'success': False, 'message': str(e), 'data': {'code': 500}, 'code': 500}

    def stop(self, task_id: int) -> dict:
        """停止任务。"""
        try:
            task = task_repository.find_task_for_stop(task_id)
            if task is None:
                return {'success': False, 'message': '未找到任务', 'data': {'code': 404}, 'code': 404}

            # INT-573：私有任务控制校验——owner 或启动人放行，其余 403（共享回落 RBAC）
            denied = self._check_control_visible(task)
            if denied:
                return denied

            from task_service.core.execution_engine import execution_engine
            success, message = execution_engine.control_task(task_id, 'stop')
            if not success:
                return {'success': False, 'message': message, 'data': {'code': 400}, 'code': 400}
            return {'success': True, 'message': message, 'data': None}
        except Exception as e:
            logger.error(f"停止任务失败: {e}", exc_info=True)
            return {'success': False, 'message': str(e), 'data': {'code': 500}, 'code': 500}

    def remove_case(self, task_id: int, case_id: str) -> dict:
        """移除任务用例（INT-305：执行详情模态窗删除用例，四阶段全允许）。

        按任务阶段分语义：
        - 待执行（pending/queued）：物理删除 TaskCase 行 + 引擎队列/领取摘除，
          计数重算；
        - 执行中（running/evaluating/reevaluating/paused）：置用例级中断信号
          （执行器轮次边界检测后收敛）→ 联动取消评估侧产出（复用 INT-308
          CancelEvaluation reason=case_deleted）→ 软删留痕 + TestResult excluded
          → 计数重算 → 中断事件推送；
        - 已完成/评估完成（completed/failed/stopped）：软删留痕 + TestResult
          excluded（保审计）→ 计数重算 → 任务状态按剩余用例重新派生（INT-2232：
          移除唯一失败用例后 failed → completed）→ 触发报告重算。

        全程审计事件（操作人经 x-user-id metadata 透传，get_current_user_id 读取）。

        INT-2233：多路由任务（INT-604，同一用例 × 多设备/API 落多行）按
        `(task_id, test_case_id)` **全量路由行**收敛，任一在途行即置中断信号；
        计数重算与报告剔除随全量行收敛，详情/列表/统计不再残留。

        Returns:
            dict: {success, message, data, code?}
        """
        try:
            task = task_repository.get_task_orm(task_id)
            if task is None:
                return {'success': False, 'message': '未找到任务', 'data': {'code': 404}, 'code': 404}

            # INT-573：私有任务控制校验——owner 或启动人放行，其余 403（共享回落 RBAC）
            denied = self._check_control_visible(task)
            if denied:
                return denied

            # INT-2233：多路由任务同一用例落多行（INT-604），用例级移除按全量行收敛
            tcs = task_repository.find_task_cases(task_id, case_id)
            if not tcs:
                return {'success': False, 'message': '未找到该任务关联的用例', 'data': {'code': 404}, 'code': 404}

            live_tcs = [tc for tc in tcs
                        if not tc.deleted
                        and (tc.error_message or '') != REMOVED_CASE_MESSAGE]
            # 已移除留痕行幂等成功（重复删除不报错）
            if not live_tcs:
                return {'success': True, 'message': '用例已被移除', 'data': {'removed': True, 'idempotent': True}}

            from shared.infrastructure.user_context import get_current_user_id
            operator_id = get_current_user_id()

            # 阶段语义判定（enum 化，拒绝魔法字符串集合裸写——复用状态集合常量）
            is_active_task = task.status in (TaskStatus.RUNNING, TaskStatus.QUEUED,
                                             TaskStatus.EVALUATING, TaskStatus.REEVALUATE_QUEUED,
                                             TaskStatus.REEVALUATING, TaskStatus.PAUSED)

            # 1. 执行中：先置用例级中断信号（执行器轮次边界/长阻塞点检测收敛）
            #    INT-2233：任一路由行在途即置信号（不能只看首行）
            if is_active_task and any(
                    tc.execution_status in ACTIVE_EXECUTION_STATUSES for tc in live_tcs):
                from shared.utils import distributed_coordinator as _dc
                _dc.set_task_case_stop(task_id, case_id)

            # 2. 联动取消评估侧产出（INT-308 复用：case_deleted 命令语义信任请求方，
            #    评估已实际产出的用例返回 completed 由本侧标记 excluded）
            cancel_result = None
            if is_active_task:
                try:
                    from shared.clients.grpc_clients import cancel_case_evaluations
                    cancel_result = cancel_case_evaluations(
                        task_id, [case_id], reason='case_deleted')
                except Exception as e:
                    logger.warning("移除用例联动取消评估失败(不阻塞删除) task_id=%s case=%s: %s",
                                   task_id, case_id, e)

            # 3. 移除 TaskCase + 级联处置 TestResult（仓储内按有无结果分软删/物理删）
            removal = task_repository.remove_task_case(task_id, case_id, deleted_by_user_id=operator_id)
            if removal is None:
                return {'success': False, 'message': '未找到该任务关联的用例', 'data': {'code': 404}, 'code': 404}

            # 4. 计数重算（recount 按移除留痕行剔除口径）
            task_repository.recount_task_cases(task_id)

            # 4b. 终态任务：按剩余用例重新派生并回写任务状态（INT-2232）。
            #     移除唯一失败用例后 stored status 必须收敛 completed，否则
            #     /tasks/stats（按 Task.status 分组）仍计失败，与计数/双状态
            #     徽章互相矛盾。进行中任务由执行引擎收敛，此处不改写。
            if task.status in FINISHED_TASK_STATUSES:
                refreshed_status = task_repository.refresh_terminal_task_status(task_id)
                if refreshed_status:
                    logger.info("移除用例后任务状态重新派生 task_id=%s %s→%s",
                                task_id, task.status, refreshed_status)

            # 5. 执行中：任务行 updated_by 留痕 + 唤醒等待线程推进收敛 + 进度推送
            if is_active_task:
                task_repository.touch_task_updated_by(task_id, operator_id)
                try:
                    from task_service.core.execution_engine import execution_engine
                    execution_engine.notify_case_completed(task_id)
                    task_repository.expire_progress_cache(task_id)
                    execution_engine._emit_progress(task_id, force=True)
                except Exception as e:
                    logger.warning("移除用例后推送进度失败(不阻塞删除) task_id=%s: %s", task_id, e)

            # 6. 终态任务：触发报告重算（report_service RegenerateTaskReport：
            #    重建时 valid_case_ids 以 TaskCase 现存行为准，被删用例自动剔除）
            report_requeued = False
            if task.status in FINISHED_TASK_STATUSES:
                report_requeued = self._trigger_report_recalculate(task_id)

            # 7. 审计事件（CASE_EVENTS / case_removed，操作人透传）
            self._publish_removal_audit(task_id, case_id, operator_id,
                                        removed_semantics=removal.get('purged', False),
                                        eval_cancel=cancel_result,
                                        report_requeued=report_requeued)

            logger.info("移除任务用例完成 task_id=%s case_id=%s operator=%s purged=%s report_requeued=%s",
                        task_id, case_id, operator_id, removal.get('purged'), report_requeued)
            return {
                'success': True,
                'message': '用例已移除',
                'data': {
                    'task_id': str(task_id),
                    'case_id': str(case_id),
                    'removed': True,
                    'idempotent': False,
                    'purged': removal.get('purged', False),
                    'report_requeued': report_requeued,
                    'operator_id': operator_id,
                },
            }
        except Exception as e:
            logger.error(f"移除任务用例失败: {e}", exc_info=True)
            return {'success': False, 'message': str(e), 'data': {'code': 500}, 'code': 500}

    def _trigger_report_recalculate(self, task_id: int) -> bool:
        """终态任务用例变更后触发报告重算（report_service 再生成）。

        经 report_service.ReportConfigService.RegenerateTaskReport RPC：
        报告不存在时幂等成功（no-op）；生成锁被持有时排队语义由
        report_service 内部去重锁承载。失败降级 WARNING（不阻塞删除主链，
        报告可手动重新生成）。
        """
        try:
            from task_service.infrastructure.acl.report_acl_repository import report_acl_repository
            return report_acl_repository.recalculate_task_report(task_id)
        except Exception as e:
            logger.warning("触发报告重算失败(降级跳过，可手动重生成) task_id=%s: %s", task_id, e)
            return False

    def _publish_removal_audit(self, task_id, case_id, operator_id,
                               removed_semantics, eval_cancel, report_requeued):
        """发布 case_removed 审计事件到 CASE_EVENTS（Redis 不可用时只打日志）。"""
        try:
            from shared.utils.redis_pubsub import EventBus, EventChannel, EventType
            event_bus = EventBus()
            event_bus.publish(
                EventChannel.CASE_EVENTS,
                EventType.CASE_REMOVED,
                {
                    'task_id': str(task_id),
                    'test_case_id': str(case_id),
                    'operator_id': operator_id,
                    'purged': bool(removed_semantics),
                    'eval_cancel': (eval_cancel or {}).get('data', {}),
                    'report_requeued': bool(report_requeued),
                    'removed_at': datetime.utcnow().isoformat() + 'Z',
                },
            )
        except Exception as e:
            logger.warning("发布用例移除审计事件失败 task_id=%s case=%s: %s", task_id, case_id, e)

    def rextract(self, task_id: int, data: dict) -> dict:
        """重新提取设备输出。"""
        try:
            execution_status = data.get('execution_status', ExecutionStatus.COMPLETED)
            evaluation_status = data.get('evaluation_status')
            case_ids = [str(c) for c in (data.get('case_ids') or []) if str(c).strip()]

            task = task_repository.find_task_for_reextract(task_id)
            if task is None:
                return {'success': False, 'message': '未找到任务', 'data': {'code': 404}, 'code': 404}

            # INT-573：私有任务控制校验——owner 或启动人放行，其余 403（共享回落 RBAC）
            denied = self._check_control_visible(task)
            if denied:
                return denied

            if task.status not in [TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.STOPPED, TaskStatus.PAUSED, TaskStatus.SKIPPED]:
                return {'success': False, 'message': '只有已完成/失败/停止/暂停/跳过的任务才能重新提取', 'data': {'code': 400}, 'code': 400}

            # 通过 ACL 仓储调用 device_service 的重新提取服务
            from task_service.infrastructure.acl.evaluation_acl_repository import evaluation_acl_repository
            _eval_repo = evaluation_acl_repository
            result = _eval_repo.reextract_result(
                task_id=task_id,
                execution_status=execution_status,
                evaluation_status=evaluation_status,
                case_ids=case_ids,
            )

            if result['success']:
                data = result['data']
                message = data.get('message', '重新提取成功')
                reextracted_cases = data.get('reextracted_cases', [])
                return {
                    'success': True,
                    'message': message,
                    'data': {
                        'task_id': task_id,
                        'reextracted_count': len(reextracted_cases),
                        'reextracted_cases': reextracted_cases,
                    },
                }
            fail_msg = result['data'].get('message') or result['message'] or '未知错误'
            return {'success': False, 'message': f"重新提取失败: {fail_msg}", 'data': {'code': 400}, 'code': 400}
        except Exception as e:
            logger.error(f"重新提取失败: {e}", exc_info=True)
            return {'success': False, 'message': str(e), 'data': {'code': 500}, 'code': 500}

    # ==================== 内部辅助 ====================

    def _check_owner_visible(self, task) -> dict | None:
        """私有任务执行（start/retry）owner 校验（INT-573）。

        私有任务非 owner 一律 403（admin 豁免）；共享任务回落 RBAC
        `task:execute` 既有语义，此处不叠加。返回 403 dict 或 None（放行）。
        """
        from task_service.infrastructure.visibility_context import check_object_visible
        try:
            check_object_visible(task)
        except PermissionError as e:
            return {'success': False, 'message': str(e), 'data': {'code': 403}, 'code': 403}
        return None

    def _check_control_visible(self, task) -> dict | None:
        """私有任务控制（stop/control/remove_case/rextract）owner 或启动人校验（INT-573）。

        私有任务仅 owner（created_by_user_id）或启动人（last_started_by_user_id）
        可控制，其余 403；admin 豁免；共享任务回落 RBAC 既有语义。返回 403
        dict 或 None（放行）。
        """
        from task_service.infrastructure.visibility_context import check_task_control_visible
        try:
            check_task_control_visible(task)
        except PermissionError as e:
            return {'success': False, 'message': str(e), 'data': {'code': 403}, 'code': 403}
        return None

    def _trigger_reevaluate(self, task_id, completed_cases):
        """把「执行已完成、评估失败」的用例一次性交给 evaluation_service 后台重评。

        原实现用线程池逐用例同步调用 ReevaluateMultiRound（单次 2-5s），用例多时
        把「重新执行」提交阻塞到分钟级并撞上 60s gRPC deadline（前端只见「提交中」）。
        改为一次任务级 Reevaluate：evaluation_service 入队后立即返回，由其自身
        并发队列后台执行；manage_task_status=False 表示任务状态仍由本服务的重执行
        链路驱动，避免任务被改写成 reevaluate_queued/reevaluating。
        """
        if not completed_cases:
            return
        case_ids = [str(tc.test_case_id) for tc in completed_cases]
        try:
            from shared.clients.grpc_clients import submit_reevaluate
            resp = submit_reevaluate(
                task_id=task_id,
                reextract_device_output=False,
                reevaluate_type='failed',
                options={
                    'mode': 'failed_only',
                    'case_ids': case_ids,
                    # 显式清单：重执行已把用例评估状态重置为 pending，
                    # 评估侧按状态收集会得到空集，必须按清单显式重评
                    'explicit_case_ids': case_ids,
                    'manage_task_status': False,
                },
            )
            if resp.get('success'):
                logger.info(
                    f"已提交评估失败用例的后台重评: task_id={task_id}, cases={len(case_ids)}")
                return
            message = resp.get('message') or '未知错误'
        except Exception as e:
            message = str(e)

        # 与旧逐用例语义对齐：批量提交失败时把这批用例置为评估失败，保证任务可收敛
        logger.warning(
            f"批量提交重新评估失败，按评估失败收口: task_id={task_id}, "
            f"cases={len(case_ids)}, error={message}")
        try:
            task_repository.bulk_mark_evaluation_failed(
                task_id, [(tc.id, f'重新评估触发失败: {message}') for tc in completed_cases])
        except Exception as e:
            logger.error(f"标记重新评估失败状态异常: task_id={task_id}, error={e}", exc_info=True)


# 模块级单例
task_lifecycle_service = TaskLifecycleService()
