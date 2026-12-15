# -*- coding: utf-8 -*-
"""用例评估入队 — 流式道各执行器共用（INT-1790 提库）。

评估入参口径与 WS 会话（`RealtimeSessionExecutor._submit_evaluation`）一致：
`algorithm_params` / `reference_params` / `algorithm_type` 经算法服务
`extract_case_all_params` 展开后，只取 `evaluation` 段，补用例级
`device_type`（physical / http_api / websocket_api），
连同任务与结果 id 提交 evaluation_service 评估队列（异步入队，不阻塞执行收尾）。

INT-1790（A2）把原方法提库：按轮次切（WS）与按事件切（SSE）两条流式策略共用
同一实现，避免两份入参口径漂移。

性能：`extract_case_all_params` + `submit_evaluate_case` 是跨服务同步调用
（实测单次 EvaluateCase 约 2.2s），直接在会话收尾线程里执行会占死执行槽位。
现改为共享评估提交池异步提交（按用例保序 + 积压反压），避免无界排队。
"""
import logging

from shared.utils.dto_utils import dto_to_dict
from shared.infrastructure.base_executor._results_mixin import _eval_submitter
from api_test_service.infrastructure.acl import (
    AlgorithmQueryAclRepositoryImpl,
    EvaluationAclRepositoryImpl,
)

logger = logging.getLogger(__name__)

# 跨服务出站 gRPC 经 ACL 仓储（返回 DTO），不返回 raw dict
_evaluation_acl = EvaluationAclRepositoryImpl()
_algo_acl = AlgorithmQueryAclRepositoryImpl()

# 多轮整体评估口径的 round_scope 取值（与评估侧 case_loader 一致）
OVERALL_ROUND_SCOPE = 'multi'


def round_evaluation_enabled(case_config, round_idx):
    """本轮是否配置了逐轮评估维度（对齐 E2E / 重评链路判定口径）。

    用例未配置 rounds 时返回 False：线/会话执行道不按轮提交，
    由整体评估兜底，避免无维度配置时产生空提交。
    """
    rounds = (case_config or {}).get('rounds') or []
    if not rounds:
        return False
    if round_idx < len(rounds) and isinstance(rounds[round_idx], dict):
        evaluation = rounds[round_idx].get('evaluation', {})
        if isinstance(evaluation, dict):
            if evaluation.get('enabled', True) is False:
                return False
            if not evaluation.get('dimensions'):
                return False
    return True


def has_overall_evaluation_dimensions(case_config):
    """是否存在整体评估维度（顶层 dimensions 或轮次注入的 round_scope=multi）。"""
    if not isinstance(case_config, dict):
        return False
    if case_config.get('dimensions'):
        return True
    for round_item in case_config.get('rounds') or []:
        if not isinstance(round_item, dict):
            continue
        evaluation = round_item.get('evaluation', {})
        if not isinstance(evaluation, dict):
            continue
        for dim in evaluation.get('dimensions') or []:
            if isinstance(dim, dict) and dim.get('round_scope') == OVERALL_ROUND_SCOPE:
                return True
    return False


def submit_case_evaluation(**kwargs):
    """异步提交评估：立即返回，实际入队由共享评估提交池完成

    与 E2E / BaseExecutor 共用 ``shared`` 的按用例保序提交池：
    同一 (task_id, test_case_id) 的逐轮评估与整体评估按提交顺序串行，
    跨用例并行（整体评估需在逐轮之后，避免重复判定）。
    ``on_error``：可选回调，接收提交异常；异步后异常不再抛回执行线程，
    调用方用它补「执行保持、评估置 FAILED」终态。
    """
    on_error = kwargs.pop('on_error', None)
    key = (str(kwargs.get('task_id')), str(kwargs.get('test_case_id')))
    _eval_submitter.submit(
        key, lambda: _submit_case_evaluation_sync(**kwargs), on_error)


def _submit_case_evaluation_sync(*, task_id, result_id, test_case_id,
                                 algorithm_result, case_algorithm_params=None,
                                 algorithm_params_col=None,
                                 reference_params=None, reference_params_col=None,
                                 algorithm_type=None,
                                 device_type=None, api_id=None,
                                 round_number=None, log=None, acl=None):
    """按用例把结果提交评估队列（result_id 且全轮成功时由执行器调用）

    ``device_type``：用例级执行路由（physical / http_api / websocket_api），
    评估侧按该路由判定物理/API 口径。
    ``api_id``：结果所属 API 实例（评估映射按「策略 + 实例覆盖」解析）。
    ``reference_params_col``：test_cases.reference_params 原始列表（含
    reference_params_path），供评估侧 source='reference' 映射按轮加载参考文本；
    缺失会让首评 query 等参考字段为空。
    ``round_number``：0 基轮次下标；逐轮评估传该值，整体评估传 None。
    ``acl``：评估服务 ACL 端口（缺省用本模块单例）。保持可注入是为了既有集成
    测试的替身注入点（经执行器模块的 `_evaluation_acl` 注入）。
    """
    from shared.models.common_enums import DeviceType

    acl = acl or _evaluation_acl
    algorithm_type = algorithm_type or 'translation'
    full_case_params = {
        'algorithm_params': case_algorithm_params or {},
        'reference_params': reference_params or {},
        'reference_params_col': reference_params_col,
        'algorithm_type': algorithm_type,
        'api_id': api_id,
    }
    all_params = dto_to_dict(
        _algo_acl.extract_case_all_params(full_case_params)) or {}
    # 算法服务不可达时 ACL 回退 ExtractedCaseParamsDTO()（evaluation=None），
    # 键存在但值为 None，get 默认值不生效 → 显式 None 兜底（INT-119）
    eval_params = (all_params.get('evaluation') or {}) \
        if isinstance(all_params, dict) else {}
    eval_params['algorithm_type'] = algorithm_type
    device_type = device_type or DeviceType.HTTP_API.value
    eval_params['device_type'] = device_type
    # 按轮分组的 algorithm_params 列原样透传（与 E2E 链 _evaluate_result 同口径），
    # 供评估侧 _build_rounds_list 的 source='case' 映射按轮取 is_reject/timing/type，
    # 否则 rounds 缺逐轮 is_reject，拒识裁判整例跳过、报告无评估明细。
    per_round_params = algorithm_params_col
    if not (isinstance(per_round_params, list) and any(
        isinstance(item, dict) and 'round_number' in item for item in per_round_params
    )):
        per_round_params = case_algorithm_params
    if isinstance(per_round_params, list) and any(
        isinstance(item, dict) and 'round_number' in item for item in per_round_params
    ):
        eval_params['algorithm_params_col'] = per_round_params
    if reference_params_col is not None:
        eval_params['reference_params_col'] = reference_params_col
    # 0 基轮次下标：逐轮评估传 rounds[round_number]，整体评估不传（取 rounds[-1]）
    if round_number is not None:
        eval_params['round_number'] = round_number

    acl.submit_evaluate_case(
        task_id=task_id,
        result_id=result_id,
        test_case_id=test_case_id,
        algorithm_result=algorithm_result,
        eval_params=eval_params,
        device_type=device_type,
    )
    if callable(log):
        log('INFO', f"结果 {result_id} 已提交评估队列（device_type={device_type}）")
