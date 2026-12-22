# -*- coding: utf-8 -*-
"""ReevaluationExecutor 的无状态辅助（从 reevaluation_executor.py 拆出，行为不变）。

均为原类中不引用 self 的方法：只经 ACL 仓储 / 日志 / 评估服务做收口与清理，
移到模块级便于单独阅读与测试；ReevaluationExecutor 保留同名方法委托。
"""
from __future__ import annotations

from evaluation_service.infrastructure.acl import (
    task_acl_repository as _task_acl_repository,
    device_result_acl_repository as _device_result_acl_repository,
)
from evaluation_service.infrastructure.persistence.evaluation_dimension_repository import (
    evaluation_dimension_repository as _evaluation_dimension_repository,
)
from evaluation_service.infrastructure.evaluation_service_host import evaluation_service as _evaluation_service
from evaluation_service.domain.services.reevaluation_service import reevaluation_service as _reevaluation_service
from shared.utils.log_handler import log_and_emit as _log_and_emit
from shared.utils.status_constants import (
    TaskStatus, ExecutionStatus, EvaluationStatus, TaskCaseStatus, ACTIVE_EVALUATION_STATUSES,
)

REEVALUATE_TYPE_FAILED = 'failed'


def _executed_case_gate(task_id, case_ids=None, *, task_acl_repository=None, device_result_acl_repository=None, evaluation_dimension_repository=None, evaluation_service=None, reevaluation_service=None, log_and_emit=None):
    """执行未成功的用例不参与重评：范围内无执行成功用例时返回拒绝原因。

    重评只修正评估结论、不重跑执行，执行失败的用例没有可修正的有效产出。
    用例状态查询失败时放行（收集阶段同样按用例执行状态过滤，最终仍不会提交）。
    """
    task_acl_repository = task_acl_repository if task_acl_repository is not None else _task_acl_repository
    device_result_acl_repository = device_result_acl_repository if device_result_acl_repository is not None else _device_result_acl_repository
    evaluation_dimension_repository = evaluation_dimension_repository if evaluation_dimension_repository is not None else _evaluation_dimension_repository
    evaluation_service = evaluation_service if evaluation_service is not None else _evaluation_service
    reevaluation_service = reevaluation_service if reevaluation_service is not None else _reevaluation_service
    log_and_emit = log_and_emit if log_and_emit is not None else _log_and_emit
    try:
        task_cases = task_acl_repository.get_task_case_by_ids(task_id=task_id)
    except Exception as e:
        log_and_emit('WARNING', 'reevaluator',
                     f"重评前置校验读取用例失败，跳过校验: task_id={task_id}, err={e}",
                     task_id=task_id)
        return None
    if not task_cases:
        return None
    wanted = {str(c) for c in (case_ids or [])}
    scoped = [tc for tc in task_cases if not wanted or str(tc.test_case_id) in wanted]
    if not scoped:
        return None
    if any(tc.execution_status == ExecutionStatus.COMPLETED for tc in scoped):
        return None
    return "没有执行成功的用例，无法重新评估"


def _cancel_previous_evaluations(task_id, *, task_acl_repository=None, device_result_acl_repository=None, evaluation_dimension_repository=None, evaluation_service=None, reevaluation_service=None, log_and_emit=None):
    """取消该任务此前已提交、仍在途的评估任务（方案A+B）。

    方案A：从在途评估注册表（eval_task_registry）按 task_id 摘除旧条目并标记
    取消，旧评估结果到达时被消费方幂等忽略；
    方案B：逐个 DELETE {endpoint}/api/cancel_task/{eval_task_id} 通知子服务
    真正取消。子服务无该接口/不可达 → 记 WARNING 继续，不失败（契约兼容项，
    子服务能力由负责人整体复制后到位）。
    """
    task_acl_repository = task_acl_repository if task_acl_repository is not None else _task_acl_repository
    device_result_acl_repository = device_result_acl_repository if device_result_acl_repository is not None else _device_result_acl_repository
    evaluation_dimension_repository = evaluation_dimension_repository if evaluation_dimension_repository is not None else _evaluation_dimension_repository
    evaluation_service = evaluation_service if evaluation_service is not None else _evaluation_service
    reevaluation_service = reevaluation_service if reevaluation_service is not None else _reevaluation_service
    log_and_emit = log_and_emit if log_and_emit is not None else _log_and_emit
    try:
        from evaluation_service.infrastructure.evaluation_api.api_request_handler import eval_task_registry

        old_tasks = eval_task_registry.pop_by_task(task_id)
        if not old_tasks:
            return

        canceled = 0
        for eval_task_id, endpoint_url in old_tasks:
            if not endpoint_url:
                continue
            try:
                import requests
                cancel_url = f"{endpoint_url.rstrip('/')}/api/cancel_task/{eval_task_id}"
                resp = requests.delete(cancel_url, timeout=5)
                if resp.status_code < 300:
                    canceled += 1
            except Exception as e:
                log_and_emit('WARNING', 'reevaluator',
                             f"通知子服务取消评估任务失败: eval_task_id={eval_task_id}, err={e}",
                             task_id=task_id)

        log_and_emit('INFO', 'reevaluator',
                     f"重新评估前清理旧评估任务: task_id={task_id}, "
                     f"移除注册={len(old_tasks)}, 子服务取消={canceled}",
                     task_id=task_id)
    except Exception as e:
        log_and_emit('WARNING', 'reevaluator',
                     f"清理旧评估任务异常: err={e}", task_id=task_id)


def _clear_case_cancel_markers(task_id, case_ids=None, *, task_acl_repository=None, device_result_acl_repository=None, evaluation_dimension_repository=None, evaluation_service=None, reevaluation_service=None, log_and_emit=None):
    """解除本次重评范围内用例的 case 级评估取消标记（best effort）。

    case_ids 为空表示整任务重评，需解除该任务全部用例的标记；
    与 task_service 重执行前置清理（clear_case_evaluation_cancel）同口径，
    避免旧取消标记把新一轮评估提交静默核销。
    """
    task_acl_repository = task_acl_repository if task_acl_repository is not None else _task_acl_repository
    device_result_acl_repository = device_result_acl_repository if device_result_acl_repository is not None else _device_result_acl_repository
    evaluation_dimension_repository = evaluation_dimension_repository if evaluation_dimension_repository is not None else _evaluation_dimension_repository
    evaluation_service = evaluation_service if evaluation_service is not None else _evaluation_service
    reevaluation_service = reevaluation_service if reevaluation_service is not None else _reevaluation_service
    log_and_emit = log_and_emit if log_and_emit is not None else _log_and_emit
    try:
        from evaluation_service.infrastructure.evaluation_api.api_request_handler import eval_task_registry

        cases = [str(c) for c in (case_ids or []) if c]
        if not cases:
            task_cases = task_acl_repository.get_task_case_by_ids(task_id=task_id)
            cases = [str(tc.test_case_id) for tc in (task_cases or [])]
        if not cases:
            return
        cleared = eval_task_registry.clear_case_cancelled(task_id, cases)
        if cleared:
            log_and_emit('INFO', 'reevaluator',
                         f"解除残留评估取消标记: task_id={task_id}, 清除={cleared}, "
                         f"范围用例={len(cases)}",
                         task_id=task_id)
    except Exception as e:
        log_and_emit('WARNING', 'reevaluator',
                     f"解除残留评估取消标记失败(不阻断重评): task_id={task_id}, err={e}",
                     task_id=task_id)


def _finalize_unselected_case_statuses(task_id, reevaluated_case_ids, *, task_acl_repository=None, device_result_acl_repository=None, evaluation_dimension_repository=None, evaluation_service=None, reevaluation_service=None, log_and_emit=None):
    """把未进入重评范围的已完成用例从 ACTIVE 评估态收敛为 COMPLETED。

    收集阶段为空时同样调用（传空集合）：清掉上次取消/重提取遗留的
    queued/running，避免任务被判为仍在评估而永不收敛。
    """
    task_acl_repository = task_acl_repository if task_acl_repository is not None else _task_acl_repository
    device_result_acl_repository = device_result_acl_repository if device_result_acl_repository is not None else _device_result_acl_repository
    evaluation_dimension_repository = evaluation_dimension_repository if evaluation_dimension_repository is not None else _evaluation_dimension_repository
    evaluation_service = evaluation_service if evaluation_service is not None else _evaluation_service
    reevaluation_service = reevaluation_service if reevaluation_service is not None else _reevaluation_service
    log_and_emit = log_and_emit if log_and_emit is not None else _log_and_emit
    try:
        all_tc_rels = task_acl_repository.get_task_case_by_ids(task_id=task_id)
        for tc_rel in all_tc_rels or []:
            tc_case_id = tc_rel.test_case_id
            if (tc_case_id not in reevaluated_case_ids
                    and tc_rel.execution_status == ExecutionStatus.COMPLETED
                    and tc_rel.evaluation_status in ACTIVE_EVALUATION_STATUSES):
                # INT-2234：逐行遍历就逐行写回，不带 tc_rel_id 会按
                # (task_id, test_case_id) 命中同用例所有路由行
                task_acl_repository.update_task_case_status(
                    task_id=task_id,
                    case_id=str(tc_case_id),
                    evaluation_status=EvaluationStatus.COMPLETED,
                    tc_rel_id=tc_rel.id,
                )
    except Exception as e:
        log_and_emit('WARNING', 'reevaluator',
                     f"收敛未重评用例评估状态失败: task_id={task_id}, err={e}",
                     task_id=task_id)


def _is_task_stopped(task_id, *, task_acl_repository=None, device_result_acl_repository=None, evaluation_dimension_repository=None, evaluation_service=None, reevaluation_service=None, log_and_emit=None):
    """读取任务状态判断是否已停止（查询失败按未停止处理，不阻断重评）。"""
    task_acl_repository = task_acl_repository if task_acl_repository is not None else _task_acl_repository
    device_result_acl_repository = device_result_acl_repository if device_result_acl_repository is not None else _device_result_acl_repository
    evaluation_dimension_repository = evaluation_dimension_repository if evaluation_dimension_repository is not None else _evaluation_dimension_repository
    evaluation_service = evaluation_service if evaluation_service is not None else _evaluation_service
    reevaluation_service = reevaluation_service if reevaluation_service is not None else _reevaluation_service
    log_and_emit = log_and_emit if log_and_emit is not None else _log_and_emit
    try:
        task = task_acl_repository.get_task_by_id(task_id)
        return bool(task and task.status == TaskStatus.STOPPED)
    except Exception as e:
        log_and_emit('WARNING', 'reevaluator',
                     f"读取任务状态失败，按未停止处理: task_id={task_id}, err={e}",
                     task_id=task_id)
        return False


def _mark_cases_evaluation_failed(task_id, case_ids, *, task_acl_repository=None, device_result_acl_repository=None, evaluation_dimension_repository=None, evaluation_service=None, reevaluation_service=None, log_and_emit=None):
    """把重评提交失败的用例收口为评估失败（不带 tc_rel_id，命中同用例所有路由行）。"""
    task_acl_repository = task_acl_repository if task_acl_repository is not None else _task_acl_repository
    device_result_acl_repository = device_result_acl_repository if device_result_acl_repository is not None else _device_result_acl_repository
    evaluation_dimension_repository = evaluation_dimension_repository if evaluation_dimension_repository is not None else _evaluation_dimension_repository
    evaluation_service = evaluation_service if evaluation_service is not None else _evaluation_service
    reevaluation_service = reevaluation_service if reevaluation_service is not None else _reevaluation_service
    log_and_emit = log_and_emit if log_and_emit is not None else _log_and_emit
    for case_id in {str(c) for c in case_ids}:
        try:
            task_acl_repository.update_task_case_status(
                task_id=task_id,
                case_id=case_id,
                evaluation_status=EvaluationStatus.FAILED,
            )
        except Exception as e:
            log_and_emit('WARNING', 'reevaluator',
                         f"标记用例评估失败异常: case_id={case_id}, err={e}",
                         task_id=task_id, test_case_id=case_id)


def _remap_fields_from_raw(algo_result, full_data, test_case_id, result_id=None, *, task_acl_repository=None, device_result_acl_repository=None, evaluation_dimension_repository=None, evaluation_service=None, reevaluation_service=None, log_and_emit=None):
    """从 raw_results 重新映射字段（Infrastructure 编排，涉及 ACL 仓储 + field_mapper）"""
    task_acl_repository = task_acl_repository if task_acl_repository is not None else _task_acl_repository
    device_result_acl_repository = device_result_acl_repository if device_result_acl_repository is not None else _device_result_acl_repository
    evaluation_dimension_repository = evaluation_dimension_repository if evaluation_dimension_repository is not None else _evaluation_dimension_repository
    evaluation_service = evaluation_service if evaluation_service is not None else _evaluation_service
    reevaluation_service = reevaluation_service if reevaluation_service is not None else _reevaluation_service
    log_and_emit = log_and_emit if log_and_emit is not None else _log_and_emit
    raw_results_list = full_data.get('raw_results_list') if full_data else None
    if not raw_results_list:
        return
    from evaluation_service.infrastructure.acl import algorithm_acl_repository
    test_case = task_acl_repository.get_test_case_detail(str(test_case_id))
    algorithm_type = test_case.algorithm_type if test_case and test_case.algorithm_type else 'translation'
    remapped_results = device_result_acl_repository.convert_results(
        [dict(r, raw_results=r.get('raw_results', {})) for r in raw_results_list],
        algorithm_type
    )
    rounds_in_algo = algo_result.get('rounds', [])
    for ri, remapped in enumerate(remapped_results):
        if ri < len(rounds_in_algo):
            field_defs = algorithm_acl_repository.get_field_mappings(algorithm_type)
            mapped_fields = field_defs.get_mapped_device_fields_list(algorithm_type)
            round_output = rounds_in_algo[ri].setdefault('output', {})
            if isinstance(mapped_fields, list):
                for f in mapped_fields:
                    target = f.get('code') or f.get('target_param')
                    dim_id = f.get('dimension_id')
                    if dim_id is not None:
                        dim_key = f'{target}__dim_{dim_id}'
                        dim_val = remapped.get(dim_key)
                        if dim_val is not None:
                            round_output[dim_key] = dim_val
                    # 通用 key：重新评估时无条件用 raw_results_list 的值覆盖
                    val = remapped.get(target)
                    if val is not None:
                        round_output[target] = val

    # 写回数据库：raw_results_list 重新映射后的 algo_result 需要持久化
    # JSON 字段应直接存 dict，避免双重序列化
    if result_id is not None:
        task_acl_repository.update_test_result_algorithm_result(
            result_id=result_id,
            algorithm_result=algo_result if isinstance(algo_result, dict) else {},
        )


def _finalize_skipped_reevaluation(task_id, result, test_case_id, failed_dims_by_round, *, task_acl_repository=None, device_result_acl_repository=None, evaluation_dimension_repository=None, evaluation_service=None, reevaluation_service=None, log_and_emit=None):
    """全部轮次被跳过、无任何评估提交时的用例收尾（防 TaskCase 悬挂 queued）。

    - 只重评失败维度（failed_dims_by_round 非空）：失败 TRD 保留为 failed 终态，
      用例按评估失败收口（失败原因聚合自失败 TRD）；
    - 全量重评但无任何可评估维度（INT-64 口径，保留）：标记结果完成并推进
      用例评估状态。
    """
    task_acl_repository = task_acl_repository if task_acl_repository is not None else _task_acl_repository
    device_result_acl_repository = device_result_acl_repository if device_result_acl_repository is not None else _device_result_acl_repository
    evaluation_dimension_repository = evaluation_dimension_repository if evaluation_dimension_repository is not None else _evaluation_dimension_repository
    evaluation_service = evaluation_service if evaluation_service is not None else _evaluation_service
    reevaluation_service = reevaluation_service if reevaluation_service is not None else _reevaluation_service
    log_and_emit = log_and_emit if log_and_emit is not None else _log_and_emit
    if failed_dims_by_round:
        try:
            from evaluation_service.infrastructure.evaluation_mixin import (
                resolve_route_tc_rel_id,
                update_task_case_status_in_db,
            )
            from evaluation_service.domain.services.evaluation_utils import compose_case_error_message
            reasons = [
                score.error_message
                for score in evaluation_dimension_repository.list_scores_by_result_id(result)
                if score.evaluation_status == EvaluationStatus.FAILED and score.error_message
            ]
            if not reasons:
                reasons = ['重新评估（失败维度）无可用评估配置，失败维度保留失败终态']
            # INT-2234：评估侧只回写评估终态 + 命中本结果路由行（不改写兄弟路由执行状态）
            update_task_case_status_in_db(
                None, task_id, str(test_case_id),
                TaskCaseStatus.FAILED, EvaluationStatus.FAILED,
                execution_status=None,
                error_message=compose_case_error_message(reasons),
                tc_rel_id=resolve_route_tc_rel_id(task_id, test_case_id, result),
            )
            log_and_emit('INFO', 'reevaluator',
                        f"E2E/API 重评全部轮次被跳过，用例按评估失败收口: test_case_id={test_case_id}",
                        task_id=task_id, test_case_id=test_case_id)
        except Exception as e:
            log_and_emit('WARNING', 'reevaluator',
                        f"E2E/API 重评跳过收尾失败: test_case_id={test_case_id}, error={e}",
                        task_id=task_id, test_case_id=test_case_id)
        return

    # 无任何可评估维度：对齐旧行为收尾——标记结果完成并推进用例评估状态，
    # 避免 TaskCase 在重评后悬挂在 queued（旧整体单次调用会经评估入口无维度跳过路径收尾）
    try:
        evaluation_service.result_processor.mark_test_result_completed(result)
        evaluation_service._post_evaluate_updates(task_id, test_case_id)
        log_and_emit('INFO', 'reevaluator',
                    f"E2E 重评无维度可评估，已收尾: test_case_id={test_case_id}",
                    task_id=task_id, test_case_id=test_case_id)
    except Exception as e:
        log_and_emit('WARNING', 'reevaluator',
                    f"E2E 重评无维度收尾失败: test_case_id={test_case_id}, error={e}",
                    task_id=task_id, test_case_id=test_case_id)


def _sweep_out_of_scope_active_scores(result_id, submitted_rounds, task_id, test_case_id, *, task_acl_repository=None, device_result_acl_repository=None, evaluation_dimension_repository=None, evaluation_service=None, reevaluation_service=None, log_and_emit=None):
    """收口「不在本次重评提交范围」的遗留非终态 TRD（INT-174 缺陷1）。

    提交范围外的非终态 TRD（重启崩溃残留的 pending、被配置排除轮次的
    中间态）永远不会被评估触达，统一收尾的全维终态门控会拒绝收敛。
    收口为 failed 终态（带原因），已提交轮次的在途 TRD 保持不动。
    收口失败仅记日志——该收口是收敛保障，不阻断重评提交本身。
    """
    task_acl_repository = task_acl_repository if task_acl_repository is not None else _task_acl_repository
    device_result_acl_repository = device_result_acl_repository if device_result_acl_repository is not None else _device_result_acl_repository
    evaluation_dimension_repository = evaluation_dimension_repository if evaluation_dimension_repository is not None else _evaluation_dimension_repository
    evaluation_service = evaluation_service if evaluation_service is not None else _evaluation_service
    reevaluation_service = reevaluation_service if reevaluation_service is not None else _reevaluation_service
    log_and_emit = log_and_emit if log_and_emit is not None else _log_and_emit
    try:
        swept = evaluation_dimension_repository.mark_active_scores_failed_excluding_rounds(
            result_id,
            submitted_rounds,
            '重新评估未覆盖该维度（重启遗留或无评估配置），收口为失败',
        )
        if swept:
            log_and_emit('WARNING', 'reevaluator',
                         f"已收口重评范围外的遗留非终态维度 {swept} 个: "
                         f"result_id={result_id}, 保留轮次={sorted(str(r) for r in (submitted_rounds or []))}",
                         task_id=task_id, test_case_id=test_case_id)
    except Exception as e:
        log_and_emit('ERROR', 'reevaluator',
                     f"收口重评范围外遗留非终态维度失败: result_id={result_id}, error={e}",
                     task_id=task_id, test_case_id=test_case_id)


def _rollback_case_if_stuck_queued(task_id, test_case_id, reevaluate_type=None,
                                   result_id=None, *, task_acl_repository=None, device_result_acl_repository=None, evaluation_dimension_repository=None, evaluation_service=None, reevaluation_service=None, log_and_emit=None):
    """重评未提交任何评估时，回滚仍停留 queued/pending 的用例到终态（INT-364）。

    - failed 型重评回滚为 evaluation_status=failed（失败原因写入 error_message）；
    - 其余类型回滚为 evaluation_status=completed；
    - status 不直接写：按行自身 execution + 本次 evaluation 由 task_service 派生
      （INT-2234，原先直写 status 会绕过双状态派生）。
    幂等安全：仅当用例仍处 queued/pending 中间态才写，评估入口已收尾
    （终态）的用例不再触碰。
    INT-2234：按 result_id 解析路由行，只回滚本次重评的行，不碰兄弟路由。
    """
    task_acl_repository = task_acl_repository if task_acl_repository is not None else _task_acl_repository
    device_result_acl_repository = device_result_acl_repository if device_result_acl_repository is not None else _device_result_acl_repository
    evaluation_dimension_repository = evaluation_dimension_repository if evaluation_dimension_repository is not None else _evaluation_dimension_repository
    evaluation_service = evaluation_service if evaluation_service is not None else _evaluation_service
    reevaluation_service = reevaluation_service if reevaluation_service is not None else _reevaluation_service
    log_and_emit = log_and_emit if log_and_emit is not None else _log_and_emit
    try:
        from evaluation_service.infrastructure.evaluation_mixin import (
            resolve_row_tc_rel_id,
        )
        tc_rels = task_acl_repository.get_task_case_by_ids(
            task_id=task_id, case_ids=[str(test_case_id)])
        if not tc_rels:
            return
        tc_rel_id = resolve_row_tc_rel_id(tc_rels, result_id)
        tc_rel = (next((r for r in tc_rels if getattr(r, 'id', None) == tc_rel_id),
                       tc_rels[0])
                  if tc_rel_id else tc_rels[0])
        if tc_rel.evaluation_status not in (
                EvaluationStatus.QUEUED, EvaluationStatus.PENDING):
            return  # 评估入口已收尾（终态）或评估在途，不动

        rollback_eval = (
            EvaluationStatus.FAILED
            if reevaluate_type == REEVALUATE_TYPE_FAILED
            else EvaluationStatus.COMPLETED
        )
        task_acl_repository.update_task_case_status(
            task_id=task_id,
            case_id=str(test_case_id),
            evaluation_status=rollback_eval,
            error_message=(
                f"重新评估无维度可提交，回滚用例评估状态为 {rollback_eval}"
                if reevaluate_type == REEVALUATE_TYPE_FAILED else ''
            ),
            tc_rel_id=tc_rel_id,
        )
        log_and_emit('WARNING', 'reevaluator',
                     f"重新评估无维度可提交，回滚用例评估状态: test_case_id={test_case_id}, "
                     f"evaluation_status={rollback_eval}, tc_rel_id={tc_rel_id}",
                     task_id=task_id, test_case_id=test_case_id)
    except Exception as e:
        log_and_emit('WARNING', 'reevaluator',
                     f"重评无维度提交回滚用例状态失败: test_case_id={test_case_id}, error={e}",
                     task_id=task_id, test_case_id=test_case_id)


def _compute_and_store_api_aggregated(result_id, algorithm_result, *, task_acl_repository=None, device_result_acl_repository=None, evaluation_dimension_repository=None, evaluation_service=None, reevaluation_service=None, log_and_emit=None):
    """API 结果没有顶层 aggregated，从 rounds 计算 — Application 层编排。

    P0-2 DDD: 聚合计算委托 Domain Service，gRPC 写回留在 Application。
    """
    task_acl_repository = task_acl_repository if task_acl_repository is not None else _task_acl_repository
    device_result_acl_repository = device_result_acl_repository if device_result_acl_repository is not None else _device_result_acl_repository
    evaluation_dimension_repository = evaluation_dimension_repository if evaluation_dimension_repository is not None else _evaluation_dimension_repository
    evaluation_service = evaluation_service if evaluation_service is not None else _evaluation_service
    reevaluation_service = reevaluation_service if reevaluation_service is not None else _reevaluation_service
    log_and_emit = log_and_emit if log_and_emit is not None else _log_and_emit
    algo = reevaluation_service.deserialize_algorithm_result(algorithm_result)
    rounds = algo.get('rounds', [])
    if not rounds:
        return

    aggregated = reevaluation_service.compute_api_aggregated(rounds)
    if aggregated:
        algo['aggregated'] = aggregated
        task_acl_repository.update_test_result_algorithm_result(
            result_id=result_id,
            algorithm_result=algo,
        )
