# -*- coding: utf-8 -*-
"""报告用例按评估维度筛选（metrics 兼容 dict/list 双格式与轮次后缀）。"""
import os

os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

from report_service.application.services.report_aggregation.cases_mixin import (  # noqa: E402
    _AggregationCasesMixin,
)


def _filter_cases(metrics, metrics_filter):
    cases = [{'test_case_id': 'c1', 'name': '用例', 'metrics': metrics}]
    return _AggregationCasesMixin.filter_cases_advanced(
        cases, keyword=None, category=None, categories=None,
        tags=[], include_untagged=False, metrics_filter=metrics_filter,
    )


def test_list_format_metrics_matches_base_dimension():
    """标准落库格式 [{resource, metrics:[{metric, value}]}] 命中筛选维度。"""
    metrics = [{
        'resource': 'dev1',
        'metrics': [
            {'metric': '拒识成功数量', 'value': 1},
            {'metric': '回复时延', 'value': 0.5},
        ],
    }]
    assert _filter_cases(metrics, ['拒识成功数量']) == [
        {'test_case_id': 'c1', 'name': '用例', 'metrics': metrics}
    ]
    assert _filter_cases(metrics, ['不存在的维度']) == []


def test_dict_format_metrics_matches_dimension():
    """旧格式 {resource: {dimension: value}} 仍可命中。"""
    metrics = {'dev1': {'拒识成功数量': 1, '回复时延': 0.5}}
    assert len(_filter_cases(metrics, ['回复时延'])) == 1
    assert _filter_cases(metrics, ['不存在的维度']) == []


def test_multi_round_metric_suffix_matches_base_dimension():
    """多轮指标 key 带 @overall / @round:N 后缀，按基础维度名可筛选。"""
    metrics = [{
        'resource': 'dev1',
        'metrics': [
            {'metric': '静默时拒识恢复行为数量@overall', 'value': 2},
            {'metric': '回复时拒识恢复行为数量@round:1', 'value': 1},
        ],
    }]
    assert len(_filter_cases(metrics, ['静默时拒识恢复行为数量'])) == 1
    assert len(_filter_cases(metrics, ['回复时拒识恢复行为数量'])) == 1
    assert _filter_cases(metrics, ['拒识成功数量']) == []


def test_empty_metrics_never_matches():
    """metrics 为空（{} / []）时不命中任何维度筛选。"""
    assert _filter_cases({}, ['拒识成功数量']) == []
    assert _filter_cases([], ['拒识成功数量']) == []
