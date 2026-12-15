# -*- coding: utf-8 -*-
"""normalize_summary_metrics 共享实现。

从 shared/utils/report/normalize.py 迁移至 report_service，
统一报告归一化逻辑到 report_service。

各服务（api_gateway 等）如需调用，应通过 gRPC 调用 report_service 的报告 RPC，
或直接 import report_service.application.services.normalize（跨服务 import 仍属违规，
仅作为过渡，后续应迁移为 gRPC 调用）。

仅 dimension_lookup 回调不同（各服务 gRPC 客户端不同）。
"""
from typing import Any, Callable, Dict, Optional

from shared.models.common_enums import DeviceType

# 百分数展示精度：统一精确到 0.01%
_PERCENT_DECIMALS = 2
# 需要按维度单位换算取值的统计字段（覆盖维度聚合 / 分组 / 标签 / 设备 / 原始逐用例值）
_PERCENT_FIELDS = (
    'metric_data', 'tag_metric_data', 'tag_category_metric_data',
    'case_type_stats', 'device_stats', 'api_stats', 'raw_data',
)
#: 聚合策略直接产出 0~100 百分数的 statistic_method。这些维度即使值落在
#: 0~1（如 0.578%），也不能按 0~1 比率再 ×100。
_PERCENT_SCALE_METHODS = frozenset(
    {'pass_rate', 'ratio', 'weighted_sum_ratio', 'weighted_wer'})


def percent_metric_meta(summary: dict) -> Dict[str, Dict[str, Any]]:
    """维度名 → 百分数展示元数据（单位 / 统计方式 / 实际聚合方式）。"""
    metas: Dict[str, Dict[str, Any]] = {}
    for metric in summary.get('all_metrics') or []:
        if not isinstance(metric, dict) or not metric.get('name'):
            continue
        unit = metric.get('score_unit') or metric.get('unit')
        if not unit:
            continue
        metas[str(metric['name'])] = {
            'unit': str(unit),
            'statistic_method': metric.get('statistic_method'),
            'applied_method': metric.get('applied_method'),
        }
    return metas


def to_display_percent(value: Any, meta: Optional[Dict[str, Any]],
                       aggregated: bool = True) -> Any:
    """按指标口径把取值换算为百分数展示值。

    - 单位非 ``%`` 或非数值：原样返回；
    - 取值不在 0~1：视为已是百分数，原样返回；
    - 聚合视图（``aggregated=True``）且统计方式本身产出 0~100
      （pass_rate / ratio / weighted_sum_ratio / weighted_wer）：原样返回，
      避免把真实值 0.578（即 0.578%）误放大成 57.8%。只有该维度因缺少原始
      响应降级为 simple average（``applied_method='average'``）时，取值才是
      逐用例 0~1 比率的平均，需要 ×100；
    - 逐用例原始值（``aggregated=False``）或未知统计方式：0~1 视为比率 ×100。
    """
    if not isinstance(meta, dict):
        return value
    if meta.get('unit') != '%' or isinstance(value, bool) or not isinstance(value, (int, float)):
        return value
    if not 0 <= value <= 1:
        return value
    if aggregated:
        method = meta.get('statistic_method')
        if method in _PERCENT_SCALE_METHODS and meta.get('applied_method') != 'average':
            return value
    return round(value * 100, _PERCENT_DECIMALS)


def _normalize_metric_nodes(node: Any, metas: Dict[str, Dict[str, Any]],
                            aggregated: bool = True) -> Any:
    """递归换算指标取值（兼容数组/字典/逐用例 values 三种历史形态）。"""
    if isinstance(node, list):
        return [_normalize_metric_nodes(item, metas, aggregated) for item in node]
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
    # 旧 dict 形态：{维度名: 数值} / {资源: {维度名: 数值}}
    if node and all(
        isinstance(item, (int, float)) and not isinstance(item, bool)
        for item in node.values()
    ):
        return {str(key): to_display_percent(item, metas.get(str(key)), aggregated)
                for key, item in node.items()}
    return {key: _normalize_metric_nodes(item, metas, aggregated)
            for key, item in node.items()}


def normalize_percent_metric_values(summary: dict) -> dict:
    """按维度口径把比率类取值统一换算为百分数（报告读取边界的唯一归一）。

    背景：聚合视图与逐用例视图的数值量级不同——``pass_rate`` /
    ``ratio`` / ``weighted_sum_ratio`` 聚合产出 0~100 百分数（真实值
    0.578 表示 0.578%），而逐用例的比率维度值是 0~1（0.578 表示 57.8%）。
    如果只按值域 ``0 <= value <= 1`` 猜测，会把 0.578% 误放大成 57.8%。

    这里在报告读取出口统一归一：
      - 聚合字段按 ``all_metrics.statistic_method`` 判定量级，只有降级为
        simple average 时才按 0~1 比率换算；
      - ``raw_data`` 是逐用例原值，按 0~1 比率换算；
      - 非 ``%`` 单位或已是百分数的值原样保留。

    Args:
        summary: 报告读取模型（含 all_metrics 与各统计字段）

    Returns:
        归一后的新 dict（不修改入参）
    """
    if not isinstance(summary, dict):
        return summary
    metas = percent_metric_meta(summary)
    if not metas:
        return summary
    normalized = dict(summary)
    for field in _PERCENT_FIELDS:
        value = normalized.get(field)
        if value in (None, [], {}):
            continue
        normalized[field] = _normalize_metric_nodes(
            value, metas, aggregated=field != 'raw_data')
    return normalized



def normalize_summary_metric_dicts(summary: dict) -> dict:
    """把历史 dict 形态的统计字段归一为对外契约的数组形态。

    背景：任务报告/对比报告在生成时已经过 normalize_summary_metrics 落库为数组，
    但二次对比报告（secondary_comparison）历史数据仍有 dict 形态：
      - metric_data:        {resource: {metric: value}}
      - tag_metric_data:    {tag: {resource: {metric: value}}}
      - case_type_stats:    {group_id: {metric: value}}
      - raw_data:           {resource: {metric: [values]}}
    前端详情页按数组消费（metric_data.map），dict 会直接渲染异常（报告 424）。

    只处理 dict 形态，已是数组的字段原样返回，避免对既有数组二次归一出错。

    Args:
        summary: 报告摘要 dict（snake_case）

    Returns:
        归一后的新 dict（不修改入参）
    """
    from report_service.application.services.report_utils import ReportUtils

    if not isinstance(summary, dict):
        return {}
    normalized = dict(summary)
    category_items = (
        summary.get('case_categories')
        or summary.get('case_categories_list')
        or []
    )
    tag_items = (
        summary.get('all_case_tags')
        or summary.get('case_tags_list')
        or summary.get('all_tags')
        or []
    )
    category_id_to_name = ReportUtils._build_id_name_map(category_items)
    tag_id_to_name = ReportUtils._build_id_name_map(tag_items)
    metric_name_to_id = ReportUtils._build_metric_name_id_map(summary.get('all_metrics') or [])

    if isinstance(normalized.get('raw_data'), dict):
        normalized['raw_data'] = ReportUtils.flatten_raw_data(normalized['raw_data'])
    if isinstance(normalized.get('metric_data'), dict):
        normalized['metric_data'] = ReportUtils.flatten_metric_data(
            normalized['metric_data'], category_id_to_name, metric_name_to_id)
    if isinstance(normalized.get('tag_metric_data'), dict):
        normalized['tag_metric_data'] = ReportUtils.flatten_tag_metric_data(
            normalized['tag_metric_data'], tag_id_to_name, metric_name_to_id)
    if isinstance(normalized.get('case_type_stats'), dict):
        normalized['case_type_stats'] = ReportUtils.flatten_case_type_stats(
            normalized['case_type_stats'], category_id_to_name, metric_name_to_id)
    return normalized


def normalize_summary_metrics(summary: dict, dimension_lookup: Optional[Callable] = None) -> dict:
    """归一化报告摘要数据。

    Args:
        summary: 原始摘要 dict
        dimension_lookup: 可选回调，接收 dim_id 列表，返回 {id: decimal_places}。
                          为 None 时跳过 decimal_places 补全。

    Returns:
        归一化后的 dict
    """
    from report_service.application.services.report_utils import ReportUtils

    if not isinstance(summary, dict):
        return {}

    category_items = summary.get('case_categories') or []
    tag_items = summary.get('all_case_tags') or summary.get('all_tags') or []
    category_id_to_name = ReportUtils._build_id_name_map(category_items)
    tag_id_to_name = ReportUtils._build_id_name_map(tag_items)
    all_metrics_items = summary.get('all_metrics') or summary.get('allMetrics') or []
    if isinstance(all_metrics_items, list) and dimension_lookup:
        needs_decimal_places = any(
            isinstance(m, dict)
            and m.get('id') is not None
            and ('decimal_places' not in m and 'decimalPlaces' not in m)
            for m in all_metrics_items
        )
        if needs_decimal_places:
            ids = []
            for m in all_metrics_items:
                if not isinstance(m, dict):
                    continue
                mid = m.get('id')
                if mid is None:
                    continue
                try:
                    ids.append(int(mid))
                except Exception:
                    continue
            if ids:
                try:
                    id_to_decimal_places = dimension_lookup(list(set(ids)))
                except Exception:
                    id_to_decimal_places = {}
                for m in all_metrics_items:
                    if not isinstance(m, dict):
                        continue
                    if 'decimal_places' in m or 'decimalPlaces' in m:
                        continue
                    mid = m.get('id')
                    try:
                        mid_int = int(mid)
                    except Exception:
                        continue
                    if mid_int in id_to_decimal_places:
                        m['decimal_places'] = id_to_decimal_places[mid_int]

    raw_data_flat = ReportUtils.flatten_raw_data(summary.get('raw_data') or summary.get('rawData'))
    used_metric_names = set()
    for item in raw_data_flat:
        if not isinstance(item, dict):
            continue
        metrics = item.get('metrics') or []
        if not isinstance(metrics, list):
            continue
        for m in metrics:
            if not isinstance(m, dict):
                continue
            name = m.get('metric')
            values = m.get('values')
            if name is None:
                continue
            if isinstance(values, list) and len(values) > 0:
                used_metric_names.add(str(name))
            elif values is not None and not isinstance(values, list):
                used_metric_names.add(str(name))

    filtered_all_metrics_items = all_metrics_items
    if isinstance(all_metrics_items, list) and used_metric_names:
        filtered_all_metrics_items = [
            m
            for m in all_metrics_items
            if isinstance(m, dict)
            and m.get('name') is not None
            and str(m.get('name')) in used_metric_names
        ]
        # 补回有子维度被保留的主维度（主维度自身可能无值，但子维度有值）
        filtered_names = {
            str(fm.get('name'))
            for fm in filtered_all_metrics_items
            if isinstance(fm, dict) and fm.get('name') is not None
        }
        parent_names_to_preserve = {
            str(m['parent_dimension_name'])
            for m in all_metrics_items
            if isinstance(m, dict)
            and m.get('dimension_type') == 'sub'
            and m.get('parent_dimension_name')
            and str(m['parent_dimension_name']) not in filtered_names
        }
        if parent_names_to_preserve:
            for m in all_metrics_items:
                if (isinstance(m, dict)
                        and m.get('dimension_type') == 'main'
                        and m.get('name') is not None
                        and str(m.get('name')) in parent_names_to_preserve
                        and m not in filtered_all_metrics_items):
                    filtered_all_metrics_items.append(m)

    metric_name_to_id = ReportUtils._build_metric_name_id_map(filtered_all_metrics_items)

    normalized = dict(summary)
    normalized['raw_data'] = raw_data_flat
    if 'rawData' in normalized:
        normalized['rawData'] = raw_data_flat
    if 'all_metrics' in normalized:
        normalized['all_metrics'] = filtered_all_metrics_items
    if 'allMetrics' in normalized:
        normalized['allMetrics'] = filtered_all_metrics_items
    normalized['metric_data'] = ReportUtils.flatten_metric_data(summary.get('metric_data'), category_id_to_name, metric_name_to_id)
    # 用例分组维度的指标平均：合并进 metric_data 每个 resource 条目（保留 metrics 全局值，
    # 额外带 categories），「用例分组」对比表直接用真实分组值，不再由前端广播全局值兜底。
    metric_data_by_category = summary.get('metric_data_by_category')
    if metric_data_by_category:
        category_entries = ReportUtils.flatten_metric_data(metric_data_by_category, category_id_to_name, metric_name_to_id)
        categories_by_resource = {
            str(entry.get('resource')): entry.get('categories')
            for entry in category_entries
            if isinstance(entry, dict) and entry.get('categories')
        }
        for entry in normalized['metric_data']:
            if not isinstance(entry, dict):
                continue
            categories = categories_by_resource.get(str(entry.get('resource')))
            if categories and 'categories' not in entry:
                entry['categories'] = categories
    normalized.pop('metric_data_by_category', None)
    normalized['tag_metric_data'] = ReportUtils.flatten_tag_metric_data(summary.get('tag_metric_data'), tag_id_to_name, metric_name_to_id)
    normalized['case_type_stats'] = ReportUtils.flatten_case_type_stats(summary.get('case_type_stats'), category_id_to_name, metric_name_to_id)

    cases = summary.get('cases')
    if isinstance(cases, list):
        normalized_cases = []
        for case in cases:
            if not isinstance(case, dict):
                normalized_cases.append(case)
                continue
            new_case = dict(case)
            results = case.get('results')
            if isinstance(results, dict):
                result_rows = []
                for resource in sorted(results.keys(), key=lambda x: str(x)):
                    info = results.get(resource)
                    if not isinstance(info, dict):
                        continue
                    result_rows.append({"resource": str(resource), **info})
                new_case['results'] = result_rows

            metrics = case.get('metrics')
            if isinstance(metrics, list):
                new_case['metrics'] = metrics
            elif isinstance(metrics, dict):
                metric_groups = []
                for resource in sorted(metrics.keys(), key=lambda x: str(x)):
                    dim_values = metrics.get(resource)
                    if not isinstance(dim_values, dict):
                        continue
                    metric_list = []
                    for metric in sorted(dim_values.keys(), key=lambda x: str(x)):
                        value = dim_values.get(metric)
                        m_name = str(metric)
                        metric_list.append({"id": metric_name_to_id.get(m_name), "metric": m_name, "value": 0 if value is None else value})
                    metric_groups.append({"resource": str(resource), "metrics": metric_list})
                    new_case['metrics'] = metric_groups

            # 处理 reference_params 字段
            reference_params = case.get('reference_params')
            if isinstance(reference_params, dict) and reference_params:
                normalized_ref_params = {}
                for code, param_info in reference_params.items():
                    if not isinstance(param_info, dict):
                        continue
                    normalized_ref_params[code] = {
                        "code": param_info.get('code', code),
                        "type": param_info.get('type', 'text'),
                        "value": param_info.get('value'),
                    }
                    if param_info.get('segments'):
                        normalized_ref_params[code]["segments"] = param_info.get('segments')
                    if param_info.get('text'):
                        normalized_ref_params[code]["text"] = param_info.get('text')
                    if param_info.get('json'):
                        normalized_ref_params[code]["json"] = param_info.get('json')
                new_case['reference_params'] = normalized_ref_params

            # 处理 algorithm_results 字段
            algorithm_results = case.get('algorithm_results')
            if isinstance(algorithm_results, list) and algorithm_results:
                normalized_algo_list = []
                for item in algorithm_results:
                    if isinstance(item, dict) and item.get('value') is not None:
                        normalized_algo_list.append(item)
                new_case['algorithm_results'] = normalized_algo_list
            elif isinstance(algorithm_results, dict) and algorithm_results:
                normalized_algo_results = {}
                for resource, algo_data in algorithm_results.items():
                    if not isinstance(algo_data, dict):
                        continue
                    normalized_algo_results[resource] = {}
                    for field_key, field_value in algo_data.items():
                        if field_value is not None:
                            normalized_algo_results[resource][field_key] = field_value
                new_case['algorithm_results'] = normalized_algo_results

            # 处理 audios 字段
            audios = case.get('audios')
            if audios and isinstance(audios, list):
                normalized_audios = []
                for audio in audios:
                    if not isinstance(audio, dict):
                        continue
                    try:
                        from report_service.application.schemas.report_items import ReportAudioItem
                        audio_item = ReportAudioItem.model_validate(audio)
                        result = audio_item.model_dump(mode='json')
                        normalized_audios.append(result)
                    except Exception:
                        normalized_audios.append(audio)
                    new_case['audios'] = normalized_audios
            else:
                old_audios = []
                api_audio = case.get('api_audio')
                e2e_audio = case.get('e2e_audio')
                e2e_audios = case.get('e2e_audios', [])
                old_audio = case.get('audio')

                if api_audio and isinstance(api_audio, dict):
                    api_audio['audio_type'] = DeviceType.HTTP_API.value
                    old_audios.append(api_audio)
                if e2e_audio and isinstance(e2e_audio, dict):
                    e2e_audio['audio_type'] = DeviceType.PHYSICAL.value
                    old_audios.append(e2e_audio)
                if isinstance(e2e_audios, list):
                    for audio in e2e_audios:
                        if isinstance(audio, dict) and audio not in old_audios:
                            audio['audio_type'] = DeviceType.PHYSICAL.value
                            old_audios.append(audio)
                if old_audio and isinstance(old_audio, dict) and old_audio not in old_audios:
                    old_audio['audio_type'] = old_audio.get('audio_type', DeviceType.HTTP_API.value)
                    old_audios.append(old_audio)
                if old_audios:
                    new_case['audios'] = old_audios

            normalized_cases.append(new_case)
        normalized['cases'] = normalized_cases

    return normalized
