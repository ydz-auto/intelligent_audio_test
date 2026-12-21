# -*- coding: utf-8 -*-
"""维度轮次口径取值（查询链与报告主生成链的共用口径源）。

对齐"多轮评估维度隔离与报告聚合设计文档"§3.6/§3.7/§3.9：
- collect_dim_items：非 average 维度（pass_rate/ratio/weighted_wer 等）策略聚合的
  item 收集——取值优先级：无排除配置且整体存在 → 只取整体 1 个 item；有排除配置
  或无整体 → 取各轮独立 item（跳过被排除轮次）；否则整体兜底。每项携带
  round_count（该用例该维度有值轮次数），供按轮次口径取分母。
- get_round_value_samples：average 维度按轮次口径（agg_denominator='round'）的
  样本收集——各轮 dimension_value（跳过被排除轮次），无轮次记录回退整体值。
- resolve_exclude_rounds：exclude_rounds 中 -1（"最后一轮"哨兵）解析为该用例
  该维度的最大轮次；无轮次记录时 -1 无效。

纯逻辑，不触 DB/gRPC；report_service 查询链（report_aggregation.stats_mixin）与
报告主生成链（report_utils.metrics_mixin）共用本模块，保证两条链口径一致。
"""
from shared.utils.number_utils import to_finite_float
from report_service.domain.services.aggregation_strategies import (
    is_valid_dimension_value,
)


def resolve_exclude_rounds(result_id, dim_id, dim_results_map: dict, exclude_set) -> set:
    """解析排除轮次集合：将 -1（"最后一轮"选项）替换为该用例该维度的最大轮次。

    无轮次记录时 -1 无效（无最后一轮可排除）；返回不含 -1 的集合。
    """
    exclude_set = set(exclude_set or [])
    if -1 not in exclude_set:
        return exclude_set
    max_round = None
    if dim_results_map and result_id in dim_results_map:
        for dr in dim_results_map.get(result_id, []):
            if not isinstance(dr, dict):
                continue
            if (dr.get('dimension_id') or dr.get('id')) != dim_id:
                continue
            dr_round = dr.get('round_number')
            if dr_round is not None and (max_round is None or dr_round > max_round):
                max_round = dr_round
    if max_round is not None:
        exclude_set = (exclude_set - {-1}) | {max_round}
    else:
        exclude_set = exclude_set - {-1}
    return exclude_set


def get_round_value_samples(result_id, dim_id, dim_results_map: dict, exclude_set,
                            fallback_score, value_range=None) -> list:
    """按轮次口径取样本：各轮 dimension_value（排除轮次过滤），无轮次记录回退 [fallback_score]。

    只保留落在维度有效值范围 [result_min, result_max] 内的样本，
    范围外（如异常负值）视为无效，从均值分子分母中剔除；
    若存在轮次记录但全部无效，不回退整体值。
    """
    exclude_set = resolve_exclude_rounds(result_id, dim_id, dim_results_map, exclude_set)
    if not dim_results_map or result_id not in dim_results_map:
        fallback_value = to_finite_float(fallback_score)
        if not is_valid_dimension_value(fallback_value, value_range=value_range):
            return []
        return [fallback_value]
    vals = []
    has_invalid_round = False
    for dr in dim_results_map.get(result_id, []):
        if not isinstance(dr, dict):
            continue
        if dr.get('dimension_id') != dim_id:
            continue
        dr_val = to_finite_float(dr.get('dimension_value'))
        dr_round = dr.get('round_number')
        if dr_round is None:
            continue
        if dr_val is None:
            continue
        if not is_valid_dimension_value(dr_val, value_range=value_range):
            has_invalid_round = True
            continue
        if exclude_set and dr_round in exclude_set:
            continue
        vals.append(dr_val)
    if vals:
        return vals
    if has_invalid_round:
        return []
    fallback_value = to_finite_float(fallback_score)
    if not is_valid_dimension_value(fallback_value, value_range=value_range):
        return []
    return [fallback_value]


def collect_dim_items(result_id, dim_id, dim_results_map: dict, exclude_set,
                      denominator_mode: str = None, value_range=None) -> list:
    """收集某用例某维度用于策略聚合的 item 列表。

    取值优先级（与 V9.7.10 对齐）：
      无排除配置且整体存在 → 只取整体 1 个 item；
      有排除配置或无整体 → 取各轮独立 item（跳过被排除轮次）；否则整体兜底。
    每项含 dimension_value / raw_fields / test_result_id / round_count
    （round_count = 该用例该维度有值轮次数，ratio 策略按轮次口径用；
    INT-2381：raw_fields 是块内从 api_raw_response 提取的标量，item 不再携带原始响应）。

    口径留档（INT-614）：round_count 取「有值轮次数」而非 V9.7.10 的「用例配置轮次数」
    （_get_dimension_configured_rounds，读取 test_case.config.rounds）。本实现与设计文档
    《多轮评估维度隔离与报告聚合设计文档》§3.9「分母 = Σ各用例该维度有值轮次数」一致；
    配置 3 轮只执行 2 轮时 分母取 2（分子只含已执行轮，口径自洽），而 V9.7.10 回退路径
    取 3。此为有意口径选择，不做对齐修改。

    整体值落在维度有效值范围之外时，按用例口径整条用例剔除，
    不再用轮次值替代；按轮次口径时只剔除越界轮次。
    """
    exclude_set = resolve_exclude_rounds(result_id, dim_id, dim_results_map, exclude_set)
    if not dim_results_map or result_id not in dim_results_map:
        return []
    overall_item = None
    overall_invalid = False
    round_items = []
    for dr in dim_results_map.get(result_id, []):
        if not isinstance(dr, dict):
            continue
        if dr.get('dimension_id') != dim_id:
            continue
        dr_val = to_finite_float(dr.get('dimension_value'))
        dr_round = dr.get('round_number')
        valid = dr_val is not None and is_valid_dimension_value(dr_val, value_range=value_range)
        if not valid:
            if dr_round is None and dr_val is not None:
                overall_invalid = True
            continue
        item = {
            'dimension_value': dr_val,
            'raw_fields': dr.get('raw_fields'),
            'test_result_id': result_id,
        }
        if dr_round is None:
            overall_item = item
        else:
            if exclude_set and dr_round in exclude_set:
                continue  # 排除轮次不参与分子/分母
            round_items.append(item)

    if overall_invalid and (denominator_mode or 'case').lower() == 'case':
        return []
    if overall_item and not exclude_set:
        collected = [overall_item]
    elif round_items:
        collected = round_items
    elif overall_item:
        collected = [overall_item]
    else:
        collected = []
    if collected:
        round_count = len(round_items)
        for it in collected:
            it['round_count'] = round_count
    return collected
