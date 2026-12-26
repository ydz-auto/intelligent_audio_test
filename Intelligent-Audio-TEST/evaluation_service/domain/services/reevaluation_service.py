# -*- coding: utf-8 -*-
"""重评估领域服务（Domain 层）

P0-2 DDD 改造：从 application/handlers/reevaluation_executor.py 下沉的业务规则。
- 哪些用例需要重评估（all / failed 过滤逻辑）
- 算法结果反序列化（双重序列化兼容）
- 多轮/单轮分发决策
- API 聚合结果计算
- case_info 构建

纯业务逻辑，不依赖 infrastructure 层。ACL 访问由 Application 层编排时注入。
"""
from typing import Any, Dict, List, Optional
from shared.utils.status_constants import (
    ExecutionStatus, EvaluationStatus, normalize_result_type,
)
from shared.utils.json_utils import deserialize_algorithm_result
from shared.utils.testcase_helpers import (
    select_adjusted_reference_params,
    select_adjusted_reference_params_by_round,
)


class ReevaluationService:
    """重评估领域服务"""

    @staticmethod
    def deserialize_algorithm_result(raw: Any) -> dict:
        """反序列化 algorithm_result，处理可能的双重序列化旧数据。"""
        return deserialize_algorithm_result(raw)

    @staticmethod
    def normalize_result_type_set(result_types: Optional[List[str]]) -> Optional[set]:
        """重评结果类型过滤集（None/空 = 不过滤；实时历史写法归一到 real-time）。"""
        if not result_types:
            return None
        values = {
            normalize_result_type(rt)
            for rt in result_types
            if str(rt or '').strip()
        }
        return values or None

    @staticmethod
    def effective_result_type(result: Any, full_data: Optional[dict] = None) -> str:
        """结果行的有效结果类型：优先落库列（INT-1510 物化），旧数据回退 result_data。"""
        raw = getattr(result, 'result_type', None)
        if not raw and isinstance(full_data, dict):
            raw = full_data.get('result_type')
        return normalize_result_type(raw)

    @staticmethod
    def collect_cases_all(
        test_results: List[Any],
        full_data_map: Dict[str, dict],
        task_case_map: Dict[str, Any],
        reextract_device_output: bool,
        result_types: Optional[List[str]] = None,
    ) -> List[dict]:
        """收集所有需要重新评估的用例（all 类型）。

        纯业务逻辑：根据 execution_status 过滤，构建 case_info。
        不直接访问 ACL — 由 Application 层预先准备好 test_results、full_data_map、task_case_map。

        执行未成功的用例（TaskCase.execution_status != completed）不参与重评：
        重评只修正评估结论，不重跑执行，执行失败的用例没有可修正的有效产出。

        result_types 非空时只收集结果类型命中的结果行（None/空 = 全量）。

        Args:
            test_results: TestResultDTO 列表
            full_data_map: {test_case_id: full_data} 预加载的结果数据
            task_case_map: {test_case_id: tc_rel} 预加载的 TaskCaseDTO
            reextract_device_output: 是否重新提取了设备输出
            result_types: 结果类型过滤集（如 ['real-time']）
        """
        allowed_types = ReevaluationService.normalize_result_type_set(result_types)
        cases = []
        for result in test_results:
            if result.execution_status != ExecutionStatus.COMPLETED:
                continue

            test_case_id = result.test_case_id
            tc_rel = task_case_map.get(str(test_case_id))
            if not tc_rel or tc_rel.execution_status != ExecutionStatus.COMPLETED:
                continue

            algo_result = ReevaluationService.deserialize_algorithm_result(
                result.algorithm_result or {}
            )
            # 同一用例可能有多条结果（不同 result_type/设备/API）：优先按 result.id
            # 取自身数据，避免后采集的类型覆盖先采集的参考参数。
            full_data = (full_data_map.get(str(getattr(result, 'id', '')))
                         or full_data_map.get(str(test_case_id), {}))
            if (allowed_types and ReevaluationService.effective_result_type(result, full_data)
                    not in allowed_types):
                continue
            result_type = ((full_data.get('result_type') if full_data else None)
                           or getattr(result, 'result_type', None))

            case_info = ReevaluationService._build_case_info(
                result, algo_result, full_data, reextract_device_output, tc_rel, result_type
            )
            cases.append(case_info)
        return cases

    @staticmethod
    def collect_cases_failed(
        test_results: List[Any],
        full_data_map: Dict[str, dict],
        task_case_map: Dict[str, Any],
        reextract_device_output: bool,
        result_types: Optional[List[str]] = None,
    ) -> List[dict]:
        """收集评估失败的用例（failed 类型）。

        纯业务逻辑：execution_status == completed 且 evaluation_status == failed。
        执行未成功的用例同样不参与重评（口径同 collect_cases_all）。
        result_types 非空时只收集结果类型命中的结果行（None/空 = 全量）。
        """
        allowed_types = ReevaluationService.normalize_result_type_set(result_types)
        cases = []
        for result in test_results:
            if result.execution_status != ExecutionStatus.COMPLETED:
                continue

            test_case_id = result.test_case_id
            tc_rel = task_case_map.get(str(test_case_id))
            if (not tc_rel
                    or tc_rel.execution_status != ExecutionStatus.COMPLETED
                    or tc_rel.evaluation_status != EvaluationStatus.FAILED):
                continue

            algo_result = ReevaluationService.deserialize_algorithm_result(
                result.algorithm_result or {}
            )
            # 口径同 collect_cases_all：按 result.id 优先取本结果自身数据
            full_data = (full_data_map.get(str(getattr(result, 'id', '')))
                         or full_data_map.get(str(test_case_id), {}))
            if (allowed_types and ReevaluationService.effective_result_type(result, full_data)
                    not in allowed_types):
                continue
            result_type = ((full_data.get('result_type') if full_data else None)
                           or getattr(result, 'result_type', None)
                           or 'unknown')

            case_info = ReevaluationService._build_case_info(
                result, algo_result, full_data, reextract_device_output, tc_rel, result_type
            )
            cases.append(case_info)
        return cases

    @staticmethod
    def _build_case_info(
        result: Any,
        algo_result: dict,
        full_data: dict,
        reextract_device_output: bool,
        tc_rel: Any,
        result_type: Optional[str] = None,
    ) -> dict:
        """构建 case_info 字典（纯业务逻辑）。"""
        device_id = result.device_id
        # adjusted_reference_params 按 result_type / 设备分组，必须取当前结果的类型与设备
        adjusted_reference_params = select_adjusted_reference_params(
            full_data, result_type, device_id=device_id)
        # 多轮逐轮对齐参考：每轮播放偏移不同，不能把整体（最后一轮）参考套到每一轮
        adjusted_reference_params_by_round = select_adjusted_reference_params_by_round(
            full_data, device_id=device_id)
        case_info = {
            'test_case_id': result.test_case_id,
            'result_id': result.id,
            'algorithm_result': algo_result,
            # 单轮重评沿用 reference_params 键（下游兼容）；多轮只认显式的
            # adjusted_reference_params，避免把「原始参考」误当作「对齐参考」
            'reference_params': adjusted_reference_params,
            'adjusted_reference_params': adjusted_reference_params,
            'adjusted_reference_params_by_round': adjusted_reference_params_by_round,
            'device_id': device_id,
            'task_id': result.task_id,
            'reextracted': reextract_device_output,
            # API 实例作用域：重评时评估映射按该实例的策略 + 覆盖解析
            'api_id': getattr(result, 'api_id', None),
        }
        if result_type is not None:
            case_info['result_type'] = result_type
        return case_info

    @staticmethod
    def is_multi_round(algorithm_result: Any) -> bool:
        """判断是否为多轮结果（业务决策）。"""
        algo = ReevaluationService.deserialize_algorithm_result(algorithm_result)
        return bool(algo and 'rounds' in algo)

    @staticmethod
    def compute_api_aggregated(rounds: List[dict]) -> Optional[dict]:
        """从 rounds 的 evaluation 中计算聚合结果（纯业务逻辑，与 E2E 同字段）。"""
        if not rounds:
            return None
        evals = [r.get('evaluation', {}) for r in rounds if r.get('evaluation')]
        if not evals:
            return None
        return {
            'avg_wer': sum(e.get('wer', 0) for e in evals) / len(evals),
            'avg_llm_judge': sum(e.get('llm_judge', 0) for e in evals) / len(evals) if any('llm_judge' in e for e in evals) else None,
            'avg_latency': sum(r.get('latency', 0) for r in rounds) / len(rounds),
            'round_count': len(rounds),
        }


# 模块级单例
reevaluation_service = ReevaluationService()
