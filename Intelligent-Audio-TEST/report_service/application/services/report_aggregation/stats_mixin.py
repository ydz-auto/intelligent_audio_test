# -*- coding: utf-8 -*-
"""报告聚合统计 — 统计计算 Mixin（P4-5 大文件拆分）。

职责：
- 编排入口 calculate_averages：计算平均值、正态分布、资源列表等统计信息
- 维度过滤与名称映射、全局加权平均、分类×资源平均值矩阵
- 算法结果展开 / 音频路径规范化（从 handler 迁移）
"""
from __future__ import annotations

import logging

from shared.utils.audio_path_utils import normalize_audio_path
from shared.utils.percent_utils import PERCENT_SCALE_METHODS
from report_service.application.handlers._report_case_filters import (
    filter_results_by_case_evaluation,
)
from report_service.application.services.report_aggregation.common import _r_get
from report_service.application.services.report_helpers import ReportHelpers
from report_service.domain.services.aggregation_strategies import (
    dimension_value_range,
    is_valid_dimension_value,
    needs_raw_response,
)
from report_service.infrastructure.clients.grpc_clients import (
    _grpc_list_dimensions_all,
    _grpc_get_dimension_params,
    _grpc_get_dimension_results_by_result_ids as _grpc_get_dim_results,
    _dim_id, _dim_name,
    _dim_statistic_method, _dim_score_unit, _dim_agg_denominator, _dim_exclude_rounds,
)

logger = logging.getLogger(__name__)


class _AggregationStatsMixin:
    """统计计算 Mixin：平均值计算、维度过滤、算法结果展开等。"""

    # ==================================================================
    # _calculate_averages 拆分：编排方法 + 子方法
    # ==================================================================

    @classmethod
    def calculate_averages(cls, task, filtered_case_ids: list, test_results: list, task_id: int,
                           tasks_map: dict = None, use_time_prefix: bool = False) -> dict:
        """计算平均值、正态分布、资源列表等统计信息（编排入口）。

        Args:
            task: 任务对象
            filtered_case_ids: 过滤后的用例 ID 列表
            test_results: 测试结果列表
            task_id: 任务 ID（int 或 list，对比报告传源任务集合）
            tasks_map: {task_id: task}（对比报告传源任务映射，用于按源任务聚合资源 key）
            use_time_prefix: 对比/二次对比报告为 True——资源 key 带 t{task}-{time} 前缀，
                与对比报告摘要列一致（INT-1059 返工）；任务报告为 False 保持无前缀口径

        Returns:
            dict: 统计信息字典
        """
        # 1. 维度过滤与名称映射
        all_dimensions, metric_name_to_id = cls._filter_visible_dimensions(test_results)

        # 1.5 维度聚合策略信息（statistic_method / agg_denominator / exclude_rounds / output_params）
        dim_strategy_info = cls._build_dim_strategy_info(all_dimensions)

        # 1.6 批量查询维度评估结果（轻量：不含原始响应），作为后续完整性基准
        # INT-1752：存在加权维度（weighted_sum_ratio / weighted_wer）时才进一步拉取
        # api_raw_response —— 分子/分母从原始响应提取，不带则策略无法计算。
        need_raw_body = any(
            needs_raw_response(info.get('method')) for info in dim_strategy_info.values()
        )
        res_ids = [rid for rid in (_r_get(r, 'id') for r in test_results) if rid is not None]
        base_map = _grpc_get_dim_results(res_ids, include_body=False) if res_ids else {}
        dim_results_map = base_map

        # 1.7 统计前置过滤：用例任一维度评估状态非 completed → 该用例所有结果不参与统计
        # （对齐 V9.7.10 ReportUtils.filter_results_by_case_evaluation；filtered_case_ids
        #   保持 category/tags 过滤口径不变，仅参与统计的结果集被收窄）
        # INT-2381 O1：过滤放在 body 拉取之前，覆盖信息按「实际参与聚合的结果集」统计，
        # 不再把被评估过滤排除的结果误记为缺 body。
        test_results = filter_results_by_case_evaluation(test_results, dim_results_map)

        # 1.8 加权维度：逐块拉取原始响应，块内提取分子/分母标量后释放（INT-2381），
        # 沿用 INT-2379 行级合并（body 块失败只丢字段不丢行）与覆盖标记。
        aggregation_coverage = {}
        if need_raw_body:
            res_ids = [rid for rid in (_r_get(r, 'id') for r in test_results) if rid is not None]
            if res_ids:
                from report_service.application.services.report_data_builder import ReportDataBuilder
                output_params_by_dim = {
                    info['dim_id']: info['output_params']
                    for name, info in dim_strategy_info.items()
                    if info.get('dim_id') is not None
                    and needs_raw_response(info.get('method'))
                }
                dim_results_map, aggregation_coverage = (
                    ReportDataBuilder._get_dimension_results_compressed(
                        base_map, res_ids, output_params_by_dim))

        # 2. 收集维度得分并计算全局加权平均
        # INT-1752：加权策略算不出来时不再静默丢值——按 item 原始值降级为简单平均，
        # 并把降级说明记入 aggregation_degraded（随 summary 下发，供报告页标注）。
        aggregation_degraded = {}
        averages_map, overall_averages = cls._compute_weighted_averages(
            test_results, all_dimensions, metric_name_to_id, dim_strategy_info, dim_results_map,
            degraded_out=aggregation_degraded,
        )

        # 3. 聚合设备/API 资源列表（任务报告：无时间前缀、含版本、含 result_type 后缀；
        #    对比报告：带 t{task}-{time} 前缀、按源任务聚合，与对比摘要列一致）
        resources, resource_headers = cls._aggregate_resource_list(
            task, task_id, test_results, tasks_map, use_time_prefix
        )

        # 4. 加载测试用例映射表
        test_cases_map = cls._load_test_cases_map(test_results)

        # 5. 按分类×资源累积维度分数和原始数据
        dim_names = [_dim_name(dim) for dim in all_dimensions]
        raw_data = {res: {dn: [] for dn in dim_names} for res in resources}
        accumulator = {}
        tag_accumulator = {}
        cls._accumulate_category_resource_scores(
            test_results, test_cases_map, all_dimensions,
            dim_names, resources, raw_data, accumulator, dim_strategy_info, dim_results_map,
            tasks_map, use_time_prefix,
        )
        # 5.1 按标签×资源累积（供 tag_metric_data：对比/二次对比与任务筛选标签聚合共用）
        cls._accumulate_tag_resource_scores(
            test_results, test_cases_map, all_dimensions,
            dim_names, resources, tag_accumulator, dim_strategy_info, dim_results_map,
            tasks_map, use_time_prefix,
        )

        # 6. 计算分类×资源 / 标签×资源的平均值矩阵
        metric_data = cls._compute_category_resource_averages(
            accumulator, dim_strategy_info, degraded_out=aggregation_degraded)
        tag_metric_data = cls._compute_tag_resource_averages(
            tag_accumulator, dim_strategy_info, degraded_out=aggregation_degraded)

        # 7. 计算正态分布
        normal_distribution_data = ReportHelpers.calculate_normal_distribution(raw_data)

        result = cls._build_summary_result(
            filtered_case_ids, test_results, overall_averages, averages_map,
            metric_data, tag_metric_data, raw_data, normal_distribution_data,
            resources, resource_headers, metric_name_to_id
        )
        # INT-1752：降级说明（空 dict 表示无降级）
        result['aggregation_degraded'] = aggregation_degraded
        # INT-2379 C2：查询链同时输出覆盖信息（缺失 result_id / 失败块）
        result['aggregation_coverage'] = aggregation_coverage
        # 维度百分数元数据（供读取边界按单位/统计方式归一，前端不再猜量级）
        result['all_metrics'] = cls._build_percent_meta(
            all_dimensions, aggregation_degraded)
        return result

    @staticmethod
    def _build_percent_meta(all_dimensions: list, degradation: dict = None) -> list:
        """构建与报告 all_metrics 同口径的维度百分数元数据。"""
        all_metrics = []
        for dim in all_dimensions or []:
            name = _dim_name(dim)
            if not name:
                continue
            method = _dim_statistic_method(dim) or 'average'
            score_unit = _dim_score_unit(dim) or ''
            unit = '%' if method in PERCENT_SCALE_METHODS else score_unit
            meta = {
                'name': name,
                'unit': unit,
                'score_unit': score_unit,
                'statistic_method': method,
            }
            applied = (degradation or {}).get(name, {}).get('applied_method')
            if applied:
                meta['applied_method'] = applied
            all_metrics.append(meta)
        return all_metrics

    # ------------------------------------------------------------------
    # 子方法：维度聚合策略信息
    # ------------------------------------------------------------------

    @staticmethod
    def _build_dim_strategy_info(all_dimensions: list) -> dict:
        """构建 维度名 -> 聚合策略信息 映射。

        非 average 维度加载 output_params（供 weighted_wer/pass_rate/ratio 策略按 agg_role 提取）。
        """
        info = {}
        for dim in all_dimensions:
            dim_id = _dim_id(dim)
            dim_name = _dim_name(dim)
            if dim_id is None or dim_name is None:
                continue
            sm = (_dim_statistic_method(dim) or 'average')
            output_params = []
            if sm != 'average':
                output_params = [
                    p for p in (_grpc_get_dimension_params(dim_id) or [])
                    if isinstance(p, dict) and p.get('param_direction') == 'output'
                ]
            info[dim_name] = {
                'method': sm,
                'denominator_mode': _dim_agg_denominator(dim),
                'exclude_rounds': _dim_exclude_rounds(dim),
                'dim_id': dim_id,
                'value_range': dimension_value_range(dim),
                'output_params': output_params,
            }
        return info

    # ------------------------------------------------------------------
    # 子方法：维度过滤
    # ------------------------------------------------------------------

    @staticmethod
    def _filter_visible_dimensions(test_results: list) -> tuple:
        """过滤可见维度，返回 (all_dimensions, metric_name_to_id)。

        根据 TestResult 关联的 dimension_results 确定实际使用的维度，
        再排除 visible_in_report=False 的维度。
        """
        all_dimensions_all = _grpc_list_dimensions_all()
        used_dim_ids = _AggregationStatsMixin._collect_used_dim_ids(test_results)
        all_dimensions = [d for d in all_dimensions_all if _dim_id(d) in used_dim_ids] if used_dim_ids else all_dimensions_all

        # 过滤掉 visible_in_report=False 的维度
        all_output_dim_ids, visible_dim_ids = _AggregationStatsMixin._collect_visible_dim_ids(all_dimensions_all)
        hidden_dim_ids = all_output_dim_ids - visible_dim_ids
        if hidden_dim_ids:
            all_dimensions = [d for d in all_dimensions if _dim_id(d) not in hidden_dim_ids]

        metric_name_to_id = {
            str(_dim_name(dim)): int(_dim_id(dim))
            for dim in all_dimensions
            if _dim_id(dim) is not None and _dim_name(dim) is not None
        }
        return all_dimensions, metric_name_to_id

    @staticmethod
    def _collect_used_dim_ids(test_results: list) -> set:
        """从测试结果中收集实际使用的维度 ID 集合。"""
        used_dim_ids = set()
        res_ids = [_r_get(r, 'id') for r in test_results]
        res_ids = [rid for rid in res_ids if rid is not None]
        if res_ids:
            dim_map = _grpc_get_dim_results(res_ids)
            for rid, items in dim_map.items():
                for it in items:
                    if isinstance(it, dict):
                        dim_id = it.get('dimension_id')
                        if dim_id is not None:
                            used_dim_ids.add(dim_id)
        return used_dim_ids

    @staticmethod
    def _collect_visible_dim_ids(all_dimensions_all: list) -> tuple:
        """遍历所有维度参数，返回 (all_output_dim_ids, visible_dim_ids)。"""
        all_output_dim_ids = set()
        visible_dim_ids = set()
        for dim in all_dimensions_all:
            dim_id = _dim_id(dim)
            if dim_id is None:
                continue
            params = _grpc_get_dimension_params(dim_id)
            for p in params:
                if not isinstance(p, dict):
                    continue
                if p.get('param_direction') != 'output':
                    continue
                if p.get('deleted', False):
                    continue
                all_output_dim_ids.add(dim_id)
                if p.get('visible_in_report', True):
                    visible_dim_ids.add(dim_id)
        return all_output_dim_ids, visible_dim_ids

    # ------------------------------------------------------------------
    # 子方法：全局加权平均
    # ------------------------------------------------------------------

    @staticmethod
    def _compute_weighted_averages(test_results: list, all_dimensions: list, metric_name_to_id: dict,
                                   dim_strategy_info: dict, dim_results_map: dict = None,
                                   degraded_out: dict = None) -> tuple:
        """计算全局加权平均，返回 (averages_map, overall_averages)。

        非 average 维度（pass_rate/ratio/weighted_wer）用策略聚合（按 agg_denominator
        取分母口径 + exclude_rounds 排除轮次）；average 维度按口径取样本：
          - case（默认）：每用例 1 个样本（整体值优先）
          - round：每轮 1 个样本（无轮次记录回退整体值）

        INT-1752：加权策略返回 None 时按 item 的 dimension_value 降级为简单平均，
        并把降级说明写入 degraded_out[dim_name]（不再静默丢值）。
        """
        from report_service.domain.services.aggregation_strategies import (
            explain_aggregation_degradation, get_strategy, simple_average_of_items,
        )

        custom_agg_items = {}   # dim_name -> [item, ...]（策略聚合用）
        average_samples = {}    # dim_name -> [样本, ...]

        for result in test_results:
            result_id = _r_get(result, 'id')
            dim_values = ReportHelpers.extract_dimension_values(result_id, all_dimensions, dim_results_map)
            for dim_name, score in dim_values.items():
                if score is None:
                    continue
                info = dim_strategy_info.get(dim_name)
                if not info:
                    continue
                if info['method'] != 'average':
                    custom_agg_items.setdefault(dim_name, []).extend(
                        _AggregationStatsMixin._collect_dim_items(
                            result_id, info['dim_id'], dim_results_map, info['exclude_rounds'],
                            info.get('denominator_mode'), info.get('value_range')
                        )
                    )
                elif info['denominator_mode'] == 'round':
                    average_samples.setdefault(dim_name, []).extend(
                        _AggregationStatsMixin._get_round_value_samples(
                            result_id, info['dim_id'], dim_results_map, info['exclude_rounds'], score,
                            info.get('value_range')
                        )
                    )
                else:
                    if is_valid_dimension_value(score, value_range=info.get('value_range')):
                        average_samples.setdefault(dim_name, []).append(score)

        averages_map = {}
        for dim_name, info in dim_strategy_info.items():
            if info['method'] != 'average':
                items = custom_agg_items.get(dim_name) or []
                if not items:
                    continue
                val = get_strategy(info['method']).aggregate(
                    items, output_params=info['output_params'], denominator_mode=info['denominator_mode']
                )
                # INT-2379 C2：部分 item 缺原始响应时，即使能算出加权值也要打标
                degradation = explain_aggregation_degradation(
                    info['method'], items, output_params=info['output_params'],
                    denominator_mode=info['denominator_mode'], aggregate_value=val)
                if degradation is not None and degraded_out is not None:
                    degraded_out.setdefault(dim_name, degradation)
                if val is None:
                    fallback = (simple_average_of_items(items)
                                if degradation is not None else None)
                    if fallback is not None:
                        averages_map[dim_name] = fallback
                    continue
                averages_map[dim_name] = val
            else:
                samples = average_samples.get(dim_name) or []
                if samples:
                    averages_map[dim_name] = sum(samples) / len(samples)

        overall_averages = [
            {"id": metric_name_to_id.get(str(dim_name)), "metric": str(dim_name), "value": value}
            for dim_name, value in sorted(averages_map.items(), key=lambda kv: kv[0])
        ]
        return averages_map, overall_averages

    @staticmethod
    def _collect_dim_items(result_id, dim_id, dim_results_map: dict, exclude_set: set,
                           denominator_mode: str = None, value_range=None) -> list:
        """收集某用例某维度用于策略聚合的 item 列表（委托共用口径源）。"""
        from report_service.domain.services.round_caliber import collect_dim_items
        return collect_dim_items(
            result_id, dim_id, dim_results_map, exclude_set, denominator_mode, value_range)

    @staticmethod
    def _get_round_value_samples(result_id, dim_id, dim_results_map: dict, exclude_set: set,
                                 fallback_score, value_range=None) -> list:
        """按轮次口径取样本（委托共用口径源）。"""
        from report_service.domain.services.round_caliber import get_round_value_samples
        return get_round_value_samples(
            result_id, dim_id, dim_results_map, exclude_set, fallback_score, value_range)

    @staticmethod
    def _resolve_exclude_rounds(result_id, dim_id, dim_results_map: dict, exclude_set: set) -> set:
        """解析排除轮次集合（委托共用口径源）。"""
        from report_service.domain.services.round_caliber import resolve_exclude_rounds
        return resolve_exclude_rounds(result_id, dim_id, dim_results_map, exclude_set)

    # ------------------------------------------------------------------
    # 子方法：按分类×资源累积维度分数
    # ------------------------------------------------------------------

    @staticmethod
    def _accumulate_category_resource_scores(
        test_results: list, test_cases_map: dict, all_dimensions: list,
        dim_names: list, resources: list, raw_data: dict, accumulator: dict,
        dim_strategy_info: dict = None, dim_results_map: dict = None,
        tasks_map: dict = None, use_time_prefix: bool = False
    ) -> None:
        """遍历测试结果，按分类×资源累积维度分数和原始数据。

        结果直接写入 accumulator 和 raw_data（原地修改）。
        非 average 维度收集策略聚合 item（items），average 维度累积 sum/count。
        对比/二次对比报告（use_time_prefix=True）按结果所属源任务聚合资源 key
        （t{task}-{time}-{resource} 前缀），与对比摘要列一致（INT-1059 返工）。
        """
        dim_strategy_info = dim_strategy_info or {}
        for result in test_results:
            resource = _AggregationStatsMixin._resource_key_for_result(
                result, tasks_map, use_time_prefix
            )
            if resource not in resources:
                continue

            result_tc_id = _r_get(result, 'test_case_id')
            test_case = test_cases_map.get(result_tc_id) if result_tc_id else None
            if not test_case:
                continue

            # 获取 group name 作为分类名
            cat_name = _AggregationStatsMixin._get_case_category_name(test_case)

            if cat_name not in accumulator:
                accumulator[cat_name] = {}
            if resource not in accumulator[cat_name]:
                accumulator[cat_name][resource] = {dn: {'sum': 0, 'count': 0, 'items': []} for dn in dim_names}

            result_id = _r_get(result, 'id')
            dim_values = ReportHelpers.extract_dimension_values(result_id, all_dimensions, dim_results_map)
            for dim_name, score in dim_values.items():
                if score is None:
                    continue
                info = dim_strategy_info.get(dim_name)
                bucket = accumulator[cat_name][resource][dim_name]
                if info and info['method'] != 'average':
                    bucket['items'].extend(
                        _AggregationStatsMixin._collect_dim_items(
                            result_id, info['dim_id'], dim_results_map, info['exclude_rounds'],
                            info.get('denominator_mode'), info.get('value_range')
                        )
                    )
                else:
                    if is_valid_dimension_value(
                            score, value_range=info.get('value_range') if info else None):
                        bucket['sum'] += score
                        bucket['count'] += 1
                if dim_name in raw_data[resource]:
                    raw_data[resource][dim_name].append(score)

    @staticmethod
    def _get_case_category_name(test_case) -> str:
        """从测试用例中提取分类名称（group.name），缺失则返回"未分类"。

        task_service ListTestCases 透传 group_name/group_id 顶层字段（无 group 对象），
        回退 group_name（INT-1059 P2：分组筛选聚合侧口径）。
        """
        if isinstance(test_case, dict):
            g = test_case.get('group')
            if isinstance(g, dict):
                return g.get('name') or "未分类"
            elif g is not None:
                return getattr(g, 'name', None) or "未分类"
            else:
                return test_case.get('group_name') or "未分类"
        else:
            g = getattr(test_case, 'group', None)
            if g:
                return getattr(g, 'name', None) or "未分类"
            return getattr(test_case, 'group_name', None) or "未分类"

    @staticmethod
    def _get_case_tags(test_case) -> list:
        """从测试用例中提取标签名列表，无标签返回空列表。"""
        if isinstance(test_case, dict):
            t = test_case.get('tags') or []
        else:
            t = getattr(test_case, 'tags', None) or []
        names = []
        for tag in t:
            name = tag.get('name') if isinstance(tag, dict) else tag
            if name:
                names.append(str(name))
        return names

    @staticmethod
    def _resource_key_for_result(result, tasks_map: dict = None, use_time_prefix: bool = False) -> str:
        """按结果计算资源 key（对比/二次对比报告按源任务加 t{task}-{time} 前缀）。

        tasks_map 为空或找不到结果所属任务时回退无前缀口径（任务报告行为）。
        """
        if use_time_prefix and tasks_map:
            result_task_id = _r_get(result, 'task_id')
            result_task = tasks_map.get(result_task_id) if result_task_id is not None else None
            if result_task is not None:
                return ReportHelpers.get_resource_name(result, result_task, use_time_prefix=True)
        return ReportHelpers.get_resource_name(result, None, use_time_prefix=False)

    @staticmethod
    def _accumulate_tag_resource_scores(
        test_results: list, test_cases_map: dict, all_dimensions: list,
        dim_names: list, resources: list, tag_accumulator: dict,
        dim_strategy_info: dict = None, dim_results_map: dict = None,
        tasks_map: dict = None, use_time_prefix: bool = False
    ) -> None:
        """遍历测试结果，按标签×资源累积维度分数（供 tag_metric_data）。

        与 _accumulate_category_resource_scores 同口径：非 average 维度收集策略聚合
        item（含失败轮 0 值），average 维度累积 sum/count；无标签用例归入"未标记"。
        对比/二次对比报告（use_time_prefix=True）按源任务聚合资源 key。
        结果直接写入 tag_accumulator（原地修改）。
        """
        dim_strategy_info = dim_strategy_info or {}
        for result in test_results:
            resource = _AggregationStatsMixin._resource_key_for_result(
                result, tasks_map, use_time_prefix
            )
            if resource not in resources:
                continue

            result_tc_id = _r_get(result, 'test_case_id')
            test_case = test_cases_map.get(result_tc_id) if result_tc_id else None
            if not test_case:
                continue

            tags = _AggregationStatsMixin._get_case_tags(test_case)
            if not tags:
                tags = ['未标记']

            result_id = _r_get(result, 'id')
            dim_values = ReportHelpers.extract_dimension_values(result_id, all_dimensions, dim_results_map)
            # 先按维度取一次策略 item，再分发到各标签桶（避免每标签重复 collect_dim_items）
            for dim_name, score in dim_values.items():
                if score is None:
                    continue
                info = dim_strategy_info.get(dim_name)
                collected_items = None
                for tag in tags:
                    if tag not in tag_accumulator:
                        tag_accumulator[tag] = {}
                    if resource not in tag_accumulator[tag]:
                        tag_accumulator[tag][resource] = {dn: {'sum': 0, 'count': 0, 'items': []} for dn in dim_names}
                    bucket = tag_accumulator[tag][resource][dim_name]
                    if info and info['method'] != 'average':
                        if collected_items is None:
                            collected_items = _AggregationStatsMixin._collect_dim_items(
                                result_id, info['dim_id'], dim_results_map, info['exclude_rounds'],
                                info.get('denominator_mode'), info.get('value_range')
                            )
                        bucket['items'].extend(collected_items)
                    else:
                        if is_valid_dimension_value(
                                score, value_range=info.get('value_range') if info else None):
                            bucket['sum'] += score
                            bucket['count'] += 1

    # ------------------------------------------------------------------
    # 子方法：标签×资源平均值
    # ------------------------------------------------------------------

    @staticmethod
    def _compute_tag_resource_averages(tag_accumulator: dict, dim_strategy_info: dict = None,
                                       degraded_out: dict = None) -> dict:
        """根据累积器计算标签×资源的平均值矩阵（策略聚合与简单平均，同 metric_data 口径）。

        非 average 维度（pass_rate/ratio/weighted_sum_ratio）按策略聚合产出 0~100 百分比，
        避免前端手写平均导致超 100%（INT-1059 对齐 7bb9fd339/e4e5dface）。

        INT-1752：加权策略返回 None 时按 item 原始值降级为简单平均并记入 degraded_out。
        """
        from report_service.domain.services.aggregation_strategies import (
            explain_aggregation_degradation, get_strategy, simple_average_of_items,
        )
        dim_strategy_info = dim_strategy_info or {}
        tag_metric_data = {}
        for tag_name, res_data in tag_accumulator.items():
            tag_metric_data[tag_name] = {}
            for res, dims in res_data.items():
                tag_metric_data[tag_name][res] = {}
                for dim_name, stats in dims.items():
                    info = dim_strategy_info.get(dim_name)
                    if info and info['method'] != 'average':
                        items = stats.get('items') or []
                        if not items:
                            tag_metric_data[tag_name][res][dim_name] = None
                            continue
                        val = get_strategy(info['method']).aggregate(
                            items, output_params=info['output_params'], denominator_mode=info['denominator_mode']
                        )
                        degradation = explain_aggregation_degradation(
                            info['method'], items, output_params=info['output_params'],
                            denominator_mode=info['denominator_mode'], aggregate_value=val)
                        if degradation is not None and degraded_out is not None:
                            degraded_out.setdefault(dim_name, degradation)
                        if val is None:
                            val = (simple_average_of_items(items)
                                   if degradation is not None else None)
                        tag_metric_data[tag_name][res][dim_name] = val
                    else:
                        tag_metric_data[tag_name][res][dim_name] = (stats['sum'] / stats['count']) if stats['count'] > 0 else 0
        return tag_metric_data

    # ------------------------------------------------------------------
    # 子方法：分类×资源平均值
    # ------------------------------------------------------------------

    @staticmethod
    def _compute_category_resource_averages(accumulator: dict, dim_strategy_info: dict = None,
                                            degraded_out: dict = None) -> dict:
        """根据累积器计算分类×资源的平均值矩阵。

        非 average 维度用策略聚合（按 agg_denominator 取分母口径），average 维度用算术平均。
        INT-1752：加权策略返回 None 时按 item 原始值降级为简单平均并记入 degraded_out。
        """
        from report_service.domain.services.aggregation_strategies import (
            explain_aggregation_degradation, get_strategy, simple_average_of_items,
        )
        dim_strategy_info = dim_strategy_info or {}
        metric_data = {}
        for cat_name, res_data in accumulator.items():
            metric_data[cat_name] = {}
            for res, dims in res_data.items():
                metric_data[cat_name][res] = {}
                for dim_name, stats in dims.items():
                    info = dim_strategy_info.get(dim_name)
                    if info and info['method'] != 'average':
                        items = stats.get('items') or []
                        if not items:
                            metric_data[cat_name][res][dim_name] = None
                            continue
                        val = get_strategy(info['method']).aggregate(
                            items, output_params=info['output_params'], denominator_mode=info['denominator_mode']
                        )
                        degradation = explain_aggregation_degradation(
                            info['method'], items, output_params=info['output_params'],
                            denominator_mode=info['denominator_mode'], aggregate_value=val)
                        if degradation is not None and degraded_out is not None:
                            degraded_out.setdefault(dim_name, degradation)
                        if val is None:
                            val = (simple_average_of_items(items)
                                   if degradation is not None else None)
                        metric_data[cat_name][res][dim_name] = val
                    else:
                        metric_data[cat_name][res][dim_name] = (stats['sum'] / stats['count']) if stats['count'] > 0 else 0
        return metric_data

    # ------------------------------------------------------------------
    # 子方法：构建最终结果字典
    # ------------------------------------------------------------------

    @staticmethod
    def _build_summary_result(
        filtered_case_ids: list, test_results: list, overall_averages: list,
        averages_map: dict, metric_data: dict, tag_metric_data: dict, raw_data: dict,
        normal_distribution_data: dict, resources: list, resource_headers: list,
        metric_name_to_id: dict
    ) -> dict:
        """构建最终统计结果字典。"""
        return {
            'filtered_case_ids': filtered_case_ids,
            'test_results': test_results,
            'overall_averages': overall_averages,
            'averages_map': averages_map,
            'metric_data': metric_data,
            'tag_metric_data': tag_metric_data,
            'raw_data': raw_data,
            'normal_distribution_data': normal_distribution_data,
            'resources': resources,
            'resource_headers': resource_headers,
            'metric_name_to_id': metric_name_to_id,
        }

    # ==================================================================
    # 算法结果展开 / 音频路径规范化（从 handler 迁移）
    # ==================================================================

    @staticmethod
    def _normalize_audio_paths_in_results(algorithm_results):
        """将 algorithm_results 中 audio_file 类型字段的绝对路径转为相对路径。

        使用 shared/utils/audio_path_utils.normalize_audio_path 完成路径规范化。
        """
        if not isinstance(algorithm_results, list):
            return algorithm_results
        from report_service.config.config import Config
        static_base = getattr(Config, 'STATIC_BASE_PATH', '')
        if not static_base:
            return algorithm_results
        for item in algorithm_results:
            if not isinstance(item, dict):
                continue
            param_type = item.get('param_type') or item.get('paramType') or item.get('field_type')
            if param_type != 'audio_file':
                continue
            val = item.get('value')
            if not isinstance(val, str) or not val:
                continue
            # 使用共享工具函数规范化音频路径
            normalized = normalize_audio_path(val, static_base)
            if normalized != val:
                item['value'] = normalized
        return algorithm_results

    @staticmethod
    def _expand_algorithm_results_for_report(algorithm_results, algorithm_type=None):
        """报告页 algorithm_results 后处理：

        对 voice_llm 多轮场景，把 rounds 数组展开成
        各 output 字段@round:N 文本字段（跳过 evaluation）。
        """
        if not isinstance(algorithm_results, list):
            return algorithm_results  # 非列表类型不处理

        # 找到 rounds 字段
        rounds_item = None
        for item in algorithm_results:
            if not isinstance(item, dict):
                continue
            code = item.get('paramCode') or item.get('param_code')
            if code == 'rounds':
                rounds_item = item
                break
        if not rounds_item:
            return _AggregationStatsMixin._normalize_audio_paths_in_results(algorithm_results)

        rounds_value = rounds_item.get('value')
        logger.debug('[expand_algo] rounds_item found, value type=%s, is_list=%s, len=%s',
                     type(rounds_value).__name__, isinstance(rounds_value, list),
                     len(rounds_value) if isinstance(rounds_value, list) else 'N/A')
        if not isinstance(rounds_value, list) or not rounds_value:
            return _AggregationStatsMixin._normalize_audio_paths_in_results(algorithm_results)

        # 构建展开后的新列表
        expanded = _AggregationStatsMixin._expand_rounds(algorithm_results, rounds_item, rounds_value)
        return _AggregationStatsMixin._normalize_audio_paths_in_results(expanded)

    @staticmethod
    def _expand_rounds(algorithm_results: list, rounds_item: dict, rounds_value: list) -> list:
        """将 rounds 数组展开为各 output 字段@round:N 文本字段。"""
        expanded = []
        device = rounds_item.get('device', 'default')

        # 保留非 rounds 字段
        for item in algorithm_results:
            if item is rounds_item:
                continue
            expanded.append(item)

        # 展开各轮 output 字段
        for r_idx, r_item in enumerate(rounds_value):
            if not isinstance(r_item, dict):
                continue
            raw_round = r_item.get('round')
            rn = (raw_round + 1) if isinstance(raw_round, int) else (r_idx + 1)
            output = r_item.get('output') or {}
            if isinstance(output, dict):
                for sub_key, val in output.items():
                    if val is None or sub_key == 'evaluation':
                        continue
                    expanded.append({
                        'device': device,
                        'param_code': f'{sub_key}@round:{rn}',
                        'paramCode': f'{sub_key}@round:{rn}',
                        'param_type': 'text',
                        'paramType': 'text',
                        'label': f'{sub_key} (第{rn}轮)',
                        'value': val,
                        'round_number': rn,
                        'roundNumber': rn,
                    })

        # rounds 整体保留（标记为 json）
        rounds_item_copy = dict(rounds_item)
        rounds_item_copy['param_type'] = 'json'
        rounds_item_copy['paramType'] = 'json'
        expanded.append(rounds_item_copy)
        return expanded

    @staticmethod
    def _expand_reference_params_for_report(reference_params):
        """报告页 reference_params 后处理：

        调用 algo_get_reference_params_for_report 做多轮展开，
        兼容 reference_params 是字典（已是报告格式）或 DB 原始列格式。
        """
        if not reference_params:
            return {}
        try:
            from report_service.infrastructure.clients.grpc_clients import _grpc_algo_get_reference_params_for_report
            # 如果已经是扁平字典格式（code -> {code, type, value}），直接原样返回
            if isinstance(reference_params, dict):
                if any(isinstance(v, dict) and ('reference_params_path' in v or 'referenceParamsPath' in v) for v in reference_params.values()):
                    return _grpc_algo_get_reference_params_for_report(reference_params)
                return reference_params
            if isinstance(reference_params, list):
                return _grpc_algo_get_reference_params_for_report(reference_params)
        except Exception:
            # 参考参数展开失败不能静默降级，否则报告会以缺失参数继续生成
            logger.error("gRPC 展开参考参数失败", exc_info=True)
            raise
