# -*- coding: utf-8 -*-
"""报告聚合统计 — 用例列表 Mixin（P4-5 大文件拆分）。

职责：从报告用例子实体构建统一的 case dict，
并完成分页/过滤/排序（供 handle_get_report_cases / handle_search_report_cases 调用）。
"""
from __future__ import annotations

import re

from report_service.application.services.report_aggregation.stats_mixin import _AggregationStatsMixin


class _AggregationCasesMixin:
    """用例列表 Mixin：用例 dict 构建、过滤、分页与排序。"""

    # ==================================================================
    # 用例列表构建（供 handle_get_report_cases / handle_search_report_cases 调用）
    # ==================================================================

    @staticmethod
    def build_case_dict_from_entity(c) -> dict:
        """从用例子实体构建统一的 case dict。"""
        rs = c.result_summary or {}
        return {
            'test_case_id': c.test_case_id,
            'name': rs.get('name'),
            'description': rs.get('description'),
            'category': rs.get('category'),
            'tags': rs.get('tags') or [],
            'metrics': rs.get('metrics') or {},
            'results': rs.get('results') or [],
            'audios': rs.get('audios') or [],
            'reference_params': rs.get('reference_params') or {},
            'algorithm_results': rs.get('algorithm_results') or {},
            'algorithm_type': rs.get('algorithm_type'),
            'logs': rs.get('logs'),
        }

    @staticmethod
    def build_case_item(case: dict) -> dict:
        """构建前端用例项（展开算法结果和参考参数）。"""
        raw_algo_results = case.get('algorithm_results')
        raw_ref_params = case.get('reference_params')
        expanded_algo = _AggregationStatsMixin._expand_algorithm_results_for_report(
            raw_algo_results, case.get('algorithm_type')
        )
        expanded_ref = _AggregationStatsMixin._expand_reference_params_for_report(raw_ref_params)
        return {
            "id": case.get('test_case_id'),
            "name": case.get('name'),
            "description": case.get('description') or "",
            "category": case.get('category'),
            "tags": case.get('tags') or [],
            "metrics": case.get('metrics') or {},
            "results": case.get('results') or [],
            "audios": case.get('audios') or [],
            "referenceParams": expanded_ref,
            "algorithmResults": expanded_algo,
            "algorithmType": case.get('algorithm_type'),
            "logs": case.get('logs')
        }

    @staticmethod
    def _case_tag_names(case: dict) -> set:
        """收集用例标签名集合（兼容字符串 / {name} / {tag_name} 对象，真实落库为对象数组）。"""
        names = set()
        for raw in case.get('tags') or []:
            if isinstance(raw, str):
                if raw:
                    names.add(raw)
                continue
            if isinstance(raw, dict):
                name = raw.get('name') or raw.get('tag_name')
                if name:
                    names.add(str(name))
                continue
            name = getattr(raw, 'name', None) or getattr(raw, 'tag_name', None)
            if name:
                names.add(str(name))
        return names

    @staticmethod
    def filter_cases(all_cases: list, keyword: str, category: str, tags: list) -> list:
        """按 keyword/category/tags 客户端过滤用例列表。"""
        filtered = []
        for case in all_cases:
            if not isinstance(case, dict):
                continue
            if keyword:
                kw = str(keyword).lower()
                case_name = str(case.get('name') or '').lower()
                case_desc = str(case.get('description') or '').lower()
                if kw not in case_name and kw not in case_desc:
                    continue
            if category:
                if str(case.get('category')) != str(category):
                    continue
            if tags:
                case_tags = _AggregationCasesMixin._case_tag_names(case)
                if not all(str(t) in case_tags for t in tags):
                    continue
            filtered.append(case)
        return filtered

    @staticmethod
    def paginate(cases: list, page: int, per_page: int) -> tuple:
        """分页，返回 (paged_cases, total, pages)。"""
        total = len(cases)
        start = (page - 1) * per_page
        end = start + per_page
        paged = cases[start:end]
        pages = (total + per_page - 1) // per_page if per_page > 0 else 1
        return paged, total, pages

    @staticmethod
    def parse_tags(raw_tags) -> list:
        """解析 tags 参数，支持逗号分隔字符串或列表。"""
        tags = []
        if isinstance(raw_tags, list):
            for t in raw_tags:
                if t is None:
                    continue
                parts = [p.strip() for p in str(t).split(',') if p.strip()]
                tags.extend(parts)
        else:
            tags = [t.strip() for t in str(raw_tags).split(',') if t.strip()]
        return tags

    @staticmethod
    def filter_cases_advanced(
        all_cases: list, keyword, category, categories, tags,
        include_untagged: bool, metrics_filter: list
    ) -> list:
        """高级过滤：支持 keyword/category/categories/tags/metrics 多条件。"""
        filtered = []
        tag_set = set(str(t) for t in tags)
        cat_list = [str(c) for c in categories if c] if categories else []
        cat_set = set(cat_list) if cat_list else None

        for case in all_cases:
            if not isinstance(case, dict):
                continue
            if not _AggregationCasesMixin._match_keyword(case, keyword):
                continue
            if category and str(case.get('category')) != str(category):
                continue
            if cat_set and str(case.get('category')) not in cat_set:
                continue
            if not _AggregationCasesMixin._match_tags(case, tag_set, tags, include_untagged):
                continue
            if metrics_filter and not _AggregationCasesMixin._match_metrics(case, metrics_filter):
                continue
            filtered.append(case)
        return filtered

    @staticmethod
    def _match_keyword(case: dict, keyword) -> bool:
        """检查 case 是否匹配 keyword（name/description/test_case_id）。"""
        if not keyword:
            return True
        kw = str(keyword).lower()
        case_name = str(case.get('name') or '').lower()
        case_desc = str(case.get('description') or '').lower()
        case_tc_id = str(case.get('test_case_id') or '').lower()
        return kw in case_name or kw in case_desc or kw in case_tc_id

    @staticmethod
    def _match_tags(case: dict, tag_set: set, tags: list, include_untagged: bool) -> bool:
        """检查 case 是否匹配 tags 过滤条件（用例标签归一化为名称集合后匹配）。"""
        case_tag_names = _AggregationCasesMixin._case_tag_names(case)
        if include_untagged and not tag_set:
            return not case_tag_names
        if tag_set:
            return any(str(t) in case_tag_names for t in tags)
        return True

    @staticmethod
    def _metric_base_name(name) -> str:
        """指标 key 去轮次后缀（@overall / @round:N）→ 基础维度名（与前端 parseMetricKey 同口径）。"""
        text = str(name or '').strip()
        for suffix in ('@overall', '@round:'):
            idx = text.lower().find(suffix)
            if idx > 0:
                return text[:idx]
        return text

    @staticmethod
    def _collect_case_metric_names(case: dict) -> set:
        """收集用例 metrics 的基础维度名集合（兼容 dict / list 双格式与轮次后缀）。"""
        case_metrics = case.get('metrics')
        names = set()

        def _add(name):
            base = _AggregationCasesMixin._metric_base_name(name)
            if base:
                names.add(base)

        def _collect_resource(resource_metrics):
            if isinstance(resource_metrics, dict):
                for key in resource_metrics.keys():
                    _add(key)
            elif isinstance(resource_metrics, list):
                for item in resource_metrics:
                    if isinstance(item, dict):
                        _add(item.get('metric') or item.get('name'))

        if isinstance(case_metrics, dict):
            # {resource: {dimension: value}} 或 {resource: [{metric, value}]}
            for resource_values in case_metrics.values():
                _collect_resource(resource_values)
        elif isinstance(case_metrics, list):
            # [{resource, metrics: [{metric, value}]}]（报告用例标准落库格式）
            for group in case_metrics:
                if isinstance(group, dict):
                    _collect_resource(group.get('metrics'))
        return names

    @staticmethod
    def _match_metrics(case: dict, metrics_filter: list) -> bool:
        """检查 case 的 metrics 中是否包含任一筛选维度（筛选值为基础维度名）。"""
        metric_names = _AggregationCasesMixin._collect_case_metric_names(case)
        wanted = {
            _AggregationCasesMixin._metric_base_name(m)
            for m in metrics_filter
            if _AggregationCasesMixin._metric_base_name(m)
        }
        return bool(metric_names & wanted)

    @staticmethod
    def sort_and_paginate_cases(
        filtered: list, sort_by: str, sort_order: str,
        sort_metric: str, page: int, per_page: int, sort_resource: str = None,
        sort_round: str = None
    ) -> tuple:
        """排序并分页用例列表，返回 (paged_cases, total, pages)。"""
        asc = (sort_order != 'desc')

        if sort_by == 'metric' and sort_metric:
            return _AggregationCasesMixin._sort_by_metric_and_paginate(
                filtered, str(sort_metric), asc, page, per_page, sort_resource, sort_round
            )

        # 常规排序
        if sort_by == 'category':
            filtered.sort(key=lambda c: str(c.get('category') or ''), reverse=not asc)
        elif sort_by == 'createdat':
            filtered.sort(key=lambda c: str(c.get('test_case_id') or ''), reverse=not asc)
        else:
            filtered.sort(key=lambda c: str(c.get('name') or ''), reverse=not asc)

        total = len(filtered)
        start = (page - 1) * per_page
        paged_cases = filtered[start:start + per_page]
        pages = (total + per_page - 1) // per_page if per_page > 0 else 1
        return paged_cases, total, pages

    @staticmethod
    def _sort_by_metric_and_paginate(filtered: list, metric_name: str, asc: bool, page: int, per_page: int,
                                     sort_resource: str = None, sort_round: str = None) -> tuple:
        """按评估维度排序并分页。

        指标名按基础维度名匹配（去掉 @overall / @round:N 轮次后缀），与筛选同口径；
        sort_round 指定轮次时只取该轮次的指标值：
        - round:N：键 = 基础维度@round:N；
        - overall：键 = 基础维度@overall；
        - last：取该用例该资源下最大的 @round:N 轮次；
        缺省聚合所有轮次与资源取平均。sort_resource 指定时只取该资源下的指标值
        （metrics 为 dict 或 list 格式均兼容）。无该维度值的用例排在末尾且不丢用例。
        """
        target = _AggregationCasesMixin._metric_base_name(metric_name)
        round_scope = str(sort_round or '').strip()
        target_key = f'{target}@{round_scope}'.lower() if round_scope and round_scope != 'last' else None
        round_suffix_re = re.compile(r'@round:(\d+)$', re.IGNORECASE)

        def _collect_entries(resource_values):
            entries = []
            if isinstance(resource_values, dict):
                # dict 格式: {dim_name: value}
                entries.extend(resource_values.items())
            elif isinstance(resource_values, list):
                # list 格式: [{metric/name: ..., value: ...}]
                for item in resource_values:
                    if isinstance(item, dict):
                        entries.append((item.get('metric') or item.get('name'), item.get('value')))
            return entries

        def _collect_values(resource_values):
            """从单个资源的值（dict 或 list 格式）中提取目标维度/轮次的数值列表"""
            entries = _collect_entries(resource_values)
            if not entries:
                return []
            if round_scope == 'last':
                # 取本资源下该维度的最大轮次；无轮次后缀时回退基础维度键
                round_vals = []
                for name, value in entries:
                    raw = str(name or '').strip()
                    m = round_suffix_re.search(raw)
                    if m and _AggregationCasesMixin._metric_base_name(raw) == target:
                        round_vals.append((int(m.group(1)), value))
                if round_vals:
                    last_round = max(n for n, _ in round_vals)
                    picked = [v for n, v in round_vals if n == last_round]
                else:
                    picked = [
                        v for name, v in entries
                        if str(name or '').strip() == target
                    ]
            elif round_scope:
                picked = [
                    v for name, v in entries
                    if str(name or '').strip().lower() == target_key
                ]
            else:
                picked = [
                    v for name, v in entries
                    if _AggregationCasesMixin._metric_base_name(name) == target
                ]
            vals = []
            for value in picked:
                try:
                    vals.append(float(value))
                except (TypeError, ValueError):
                    pass
            return vals

        def _metric_key(case_item):
            m = case_item.get('metrics') or {}
            if isinstance(m, dict):
                if sort_resource:
                    # 指定资源对象：只取该资源下该维度的值
                    vals = _collect_values(m.get(sort_resource))
                    if vals:
                        return (0, sum(vals) / len(vals))
                    return (1, 0)
                # 未指定资源：聚合所有资源（平均）
                vals = []
                for resource_values in m.values():
                    vals.extend(_collect_values(resource_values))
                if vals:
                    return (0, sum(vals) / len(vals))
            elif isinstance(m, list):
                # list 格式: [{resource: ..., metrics: [...]}]
                all_vals = []
                for group in m:
                    if not isinstance(group, dict):
                        continue
                    group_resource = group.get('resource')
                    if sort_resource and group_resource != sort_resource:
                        continue
                    all_vals.extend(_collect_values(group.get('metrics')))
                if all_vals:
                    return (0, sum(all_vals) / len(all_vals))
            # 没有该维度的 case 排到最后
            return (1, 0)

        keyed = [(c, _metric_key(c)) for c in filtered]
        with_metric = [(c, k[1]) for c, k in keyed if k[0] == 0]
        without_metric = [c for c, k in keyed if k[0] != 0]
        with_metric.sort(key=lambda item: item[1], reverse=not asc)
        ordered = [c for c, _ in with_metric] + without_metric

        total = len(ordered)
        start = (page - 1) * per_page
        paged_cases = ordered[start:start + per_page]
        pages = (total + per_page - 1) // per_page if per_page > 0 else 1
        return paged_cases, total, pages
