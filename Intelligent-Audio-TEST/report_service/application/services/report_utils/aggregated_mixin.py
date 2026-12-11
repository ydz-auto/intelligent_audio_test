# -*- coding: utf-8 -*-
"""多轮整体评估聚合值（algorithm_result.aggregated）读取。

评估侧 RoundAggregator 把整体值写进 ``TestResult.algorithm_result['aggregated']``，
key 形如 ``avg_{dimension_name}``。报告层整体口径优先取该聚合值，缺失时再回退
逐轮维度记录（见 doc/voice_llm/99_E2E用例端到端示例.md §6.1 数据读取口径）。

背景：整体评估提交失败/空提交时 ``test_result_dimensions`` 的
``round_number=NULL`` 行可能是 ``score=0`` 且 ``dimension_value=NULL``，而聚合器
按「整体评估优先」设计不会覆盖，报告若只读维度行就会整列显示「—」。
"""
import json
from typing import Any, Dict

from shared.utils.number_utils import to_finite_float

#: 聚合键前缀（RoundAggregator 写入口径）
AGGREGATED_KEY_PREFIX = 'avg_'


def _as_dict(value: Any) -> Dict[str, Any]:
    """把 JSON 字符串 / dict / None 归一为 dict（兼容历史双重序列化）。"""
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return value if isinstance(value, dict) else {}


class AggregatedMixin:
    @staticmethod
    def extract_aggregated_overall(result) -> Dict[str, float]:
        """读取测试结果的整体聚合值。

        Args:
            result: TestResult（dict 或 DTO/ORM 对象，需带 algorithm_result）

        Returns:
            {dimension_name: value}；只保留有限数值，``avg_`` 前缀已剥离。
            纯过渡参数（round_count / completed_rounds 等）不含 avg_ 前缀，天然排除。
        """
        if result is None:
            return {}
        raw_algo = result.get('algorithm_result') if isinstance(result, dict) else getattr(
            result, 'algorithm_result', None)
        aggregated = _as_dict(_as_dict(raw_algo).get('aggregated'))
        values: Dict[str, float] = {}
        for key, raw_value in aggregated.items():
            if not isinstance(key, str) or not key.startswith(AGGREGATED_KEY_PREFIX):
                continue
            dim_name = key[len(AGGREGATED_KEY_PREFIX):]
            value = to_finite_float(raw_value)
            if dim_name and value is not None:
                values[dim_name] = value
        return values
