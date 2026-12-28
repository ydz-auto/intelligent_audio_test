# -*- coding: utf-8 -*-
"""百分比展示值归一（跨服务共享）。

约定：报告/任务读取边界把比率类指标统一换算为 0~100 百分数展示值，
消费方（前端、导出、AI）只按单位格式化，不再自行 ×100。

量级由维度元数据决定，不按维度名或数值范围盲猜：
  - 单位取 ``score_unit`` / ``unit``（兼容 camelCase ``scoreUnit``），或
    ``statistic_method`` 属于聚合策略直接产出 0~100 的口径；
  - 聚合视图：策略产出已是 0~100 原样保留，仅降级为 simple average 时
    按 0~1 比率 ×100；
  - 逐用例视图（raw_data / cases / 用例执行详情维度值）：0~1 视为比率 ×100。
"""
from typing import Any, Dict, Optional

# 百分数展示精度：统一精确到 0.01%
PERCENT_DECIMALS = 2
#: 聚合策略直接产出 0~100 百分数的 statistic_method。这些维度即使值落在
#: 0~1（如 0.578%），也不能按 0~1 比率再 ×100。
PERCENT_SCALE_METHODS = frozenset(
    {'pass_rate', 'ratio', 'weighted_sum_ratio', 'weighted_wer'})


def _first_value(metric: dict, *keys):
    for key in keys:
        value = metric.get(key)
        if value is not None and value != '':
            return value
    return None


def percent_metric_meta_from_list(all_metrics) -> Dict[str, Dict[str, Any]]:
    """维度名 → 百分数展示元数据（单位 / 统计方式 / 实际聚合方式）。

    兼容 snake_case（报告/任务服务）与 camelCase（冻结快照 allMetrics）键名。
    单位缺失但 statistic_method 属于百分数策略时，按 ``%`` 处理，避免老数据
    /老快照因 score_unit 为空漏换算。
    """
    metas: Dict[str, Dict[str, Any]] = {}
    for metric in all_metrics or []:
        if not isinstance(metric, dict):
            continue
        name = _first_value(metric, 'name', 'metric')
        if not name:
            continue
        method = _first_value(metric, 'statistic_method', 'statisticMethod')
        unit = _first_value(metric, 'unit') or ''
        score_unit = _first_value(metric, 'score_unit', 'scoreUnit') or ''
        applied = _first_value(metric, 'applied_method', 'appliedMethod')
        if not unit and not score_unit and method in PERCENT_SCALE_METHODS:
            unit = '%'
        metas[str(name)] = {
            'unit': str(unit) if unit else '',
            'score_unit': str(score_unit) if score_unit else '',
            'statistic_method': method,
            'applied_method': applied,
        }
    return metas


def percent_metric_meta(summary: dict) -> Dict[str, Dict[str, Any]]:
    """从报告摘要/快照 summary 提取维度百分数元数据。"""
    if not isinstance(summary, dict):
        return {}
    return percent_metric_meta_from_list(
        summary.get('all_metrics') or summary.get('allMetrics') or [])


def _is_percent_meta(meta: dict, aggregated: bool) -> bool:
    if not isinstance(meta, dict):
        return False
    if aggregated:
        unit = meta.get('unit') or meta.get('score_unit')
    else:
        unit = meta.get('score_unit') or meta.get('unit')
    if unit == '%':
        return True
    return meta.get('statistic_method') in PERCENT_SCALE_METHODS


def to_display_percent(value: Any, meta: Optional[Dict[str, Any]],
                       aggregated: bool = True) -> Any:
    """按指标口径把取值换算为百分数展示值。

    - 非百分数维度或非数值：原样返回；
    - 取值不在 0~1：视为已是百分数，原样返回；
    - 聚合视图（``aggregated=True``）且统计方式本身产出 0~100
      （pass_rate / ratio / weighted_sum_ratio / weighted_wer）：原样返回，
      避免把真实值 0.578（即 0.578%）误放大成 57.8%。只有该维度因缺少原始
      响应降级为 simple average（``applied_method='average'``）时，取值才是
      逐用例 0~1 比率的平均，需要 ×100；
    - 逐用例原始值（``aggregated=False``）或未知统计方式：0~1 视为比率 ×100。
    """
    if not _is_percent_meta(meta, aggregated):
        return value
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return value
    if not 0 <= value <= 1:
        return value
    if aggregated:
        method = meta.get('statistic_method')
        if method in PERCENT_SCALE_METHODS and meta.get('applied_method') != 'average':
            return value
    return round(value * 100, PERCENT_DECIMALS)


def normalize_metric_nodes(node: Any, metas: Dict[str, Dict[str, Any]],
                           aggregated: bool = True) -> Any:
    """递归换算指标取值（兼容数组/字典/逐用例 values 三种历史形态）。"""
    if not isinstance(metas, dict) or not metas:
        return node
    if isinstance(node, list):
        return [normalize_metric_nodes(item, metas, aggregated) for item in node]
    if not isinstance(node, dict):
        return node
    metric_name = node.get('metric')
    # 聚合行：{metric, value}
    if isinstance(metric_name, str) and 'value' in node:
        normalized = dict(node)
        normalized['value'] = to_display_percent(
            node.get('value'), metas.get(metric_name), aggregated)
        return normalized
    # 逐用例原始值：{metric, values: [...]}
    if isinstance(metric_name, str) and isinstance(node.get('values'), list):
        normalized = dict(node)
        normalized['values'] = [
            to_display_percent(item, metas.get(metric_name), aggregated)
            for item in node['values']
        ]
        return normalized
    # 旧 dict 形态：{维度名: 数值} / {资源: {维度名: 数值}}（允许 None 缺失值）
    if node and all(
        (isinstance(item, (int, float)) and not isinstance(item, bool))
        or item is None
        for item in node.values()
    ):
        return {str(key): to_display_percent(item, metas.get(str(key)), aggregated)
                for key, item in node.items()}
    # 逐用例原始值 dict 形态：{维度名: [values]}（资源层）
    if node and all(
        isinstance(item, list) and all(
            (isinstance(x, (int, float)) and not isinstance(x, bool)) or x is None
            for x in item
        )
        for item in node.values()
    ):
        return {
            str(key): [
                to_display_percent(x, metas.get(str(key)), aggregated)
                for x in item
            ]
            for key, item in node.items()
        }
    return {key: normalize_metric_nodes(item, metas, aggregated)
            for key, item in node.items()}


def normalize_case_metrics(cases: Any, metas: Dict[str, Dict[str, Any]]) -> Any:
    """归一用例列表的 ``metrics``（逐用例视图，aggregated=False）。"""
    if not isinstance(cases, list) or not isinstance(metas, dict) or not metas:
        return cases
    normalized = []
    for case in cases:
        if not isinstance(case, dict) or 'metrics' not in case:
            normalized.append(case)
            continue
        new_case = dict(case)
        new_case['metrics'] = normalize_metric_nodes(
            case.get('metrics'), metas, aggregated=False)
        normalized.append(new_case)
    return normalized


def normalize_dimension_rows(rows: Any, metas: Dict[str, Dict[str, Any]]) -> Any:
    """归一用例执行详情维度行（``{name, value, ...}``，逐用例视图）。"""
    if not isinstance(rows, list) or not isinstance(metas, dict) or not metas:
        return rows
    normalized = []
    for row in rows:
        if not isinstance(row, dict) or 'value' not in row:
            normalized.append(row)
            continue
        name = row.get('name') or row.get('dimension_name') or row.get('dimensionName')
        if name is None:
            normalized.append(row)
            continue
        new_row = dict(row)
        new_row['value'] = to_display_percent(
            row.get('value'), metas.get(str(name)), aggregated=False)
        normalized.append(new_row)
    return normalized
