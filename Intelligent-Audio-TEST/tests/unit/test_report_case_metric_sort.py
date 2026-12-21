# -*- coding: utf-8 -*-
"""报告用例按评估维度排序 / 标签筛选回归。

覆盖线上真实数据形态：
- metrics 为标准落库 list 格式，多轮指标带 @overall / @round:N 后缀；
- tags 为对象数组 [{name}]（非字符串数组）。
"""
import os

os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

from report_service.application.services.report_aggregation.cases_mixin import (  # noqa: E402
    _AggregationCasesMixin,
)


def _case(cid, metrics, tags=None, resource='dev1'):
    """构造标准落库形态用例（metrics=[{resource, metrics:[{metric,value}]}]）。"""
    return {
        'test_case_id': cid,
        'name': cid,
        'tags': tags if tags is not None else [],
        'metrics': [{'resource': resource, 'metrics': metrics}],
    }


def _sort(cases, metric='响应时延', order='asc', resource=None):
    paged, total, _ = _AggregationCasesMixin.sort_and_paginate_cases(
        list(cases), 'metric', order, metric, 1, 100, resource
    )
    assert total == len(cases)
    return [c['test_case_id'] for c in paged]


def test_multi_round_suffix_sorted_by_base_dimension():
    """指标键带 @round:N/@overall 时，按基础维度名仍能排序且不返回空列表。"""
    cases = [
        _case('c1', [
            {'metric': '响应时延@round:1', 'value': 300},
            {'metric': '响应时延@overall', 'value': 300},
        ]),
        _case('c2', [
            {'metric': '响应时延@round:1', 'value': 100},
            {'metric': '响应时延@overall', 'value': 100},
        ]),
        _case('c3', [{'metric': '响应时延@round:1', 'value': 200}]),
    ]
    assert _sort(cases, '响应时延', 'asc') == ['c2', 'c3', 'c1']
    assert _sort(cases, '响应时延', 'desc') == ['c1', 'c3', 'c2']


def test_metric_value_equal_one_not_duplicated_or_dropped():
    """平均值为 1 的用例不能被当成「无指标」重复插入或丢失。"""
    cases = [
        _case('c1', [{'metric': '接管率', 'value': 1}]),
        _case('c2', [{'metric': '接管率', 'value': 0.5}]),
        _case('c3', [{'metric': '其它维度', 'value': 2}]),
    ]
    result = _sort(cases, '接管率', 'asc')
    assert result == ['c2', 'c1', 'c3']
    assert sorted(result) == ['c1', 'c2', 'c3']


def test_missing_dimension_cases_kept_at_end_and_all_cases_preserved():
    """完全没有目标维度的用例排在末尾，且任何情况下不丢用例。"""
    cases = [
        _case('c1', [{'metric': '其它维度', 'value': 1}]),
        _case('c2', [{'metric': '响应时延', 'value': 2}]),
    ]
    assert _sort(cases, '不存在的维度', 'asc') == ['c1', 'c2']
    assert _sort(cases, '响应时延', 'asc') == ['c2', 'c1']


def test_sort_round_uses_specified_round_value():
    """指定轮次（round:N / overall）时只按该轮次指标值排序，结果与其它轮次不同。"""
    cases = [
        _case('c1', [
            {'metric': '响应时延@round:1', 'value': 300},
            {'metric': '响应时延@round:2', 'value': 100},
            {'metric': '响应时延@overall', 'value': 200},
        ]),
        _case('c2', [
            {'metric': '响应时延@round:1', 'value': 100},
            {'metric': '响应时延@round:2', 'value': 500},
            {'metric': '响应时延@overall', 'value': 300},
        ]),
        _case('c3', [
            {'metric': '响应时延@round:1', 'value': 200},
            {'metric': '响应时延@round:2', 'value': 300},
            {'metric': '响应时延@overall', 'value': 250},
        ]),
    ]

    def _sort_round(round_tag, order='asc'):
        paged, total, _ = _AggregationCasesMixin.sort_and_paginate_cases(
            list(cases), 'metric', order, '响应时延', 1, 100, None, round_tag
        )
        assert total == len(cases)
        return [c['test_case_id'] for c in paged]

    assert _sort_round('round:1') == ['c2', 'c3', 'c1']
    assert _sort_round('round:2') == ['c1', 'c3', 'c2']
    assert _sort_round('overall') == ['c1', 'c3', 'c2']
    assert _sort_round('round:1', 'desc') == ['c1', 'c3', 'c2']


def test_sort_last_round_uses_each_case_last_round():
    """sort_round='last' 时每个用例取自身最大轮次的指标值，轮次数不同也按各自最后一轮排序。"""
    cases = [
        _case('c1', [
            {'metric': '响应时延@round:1', 'value': 300},
            {'metric': '响应时延@round:2', 'value': 100},
            {'metric': '响应时延@overall', 'value': 200},
        ]),
        _case('c2', [
            {'metric': '响应时延@round:1', 'value': 100},
            {'metric': '响应时延@round:2', 'value': 500},
            {'metric': '响应时延@round:3', 'value': 400},
        ]),
        _case('c3', [{'metric': '响应时延@round:1', 'value': 200}]),
        _case('c4', [{'metric': '其它维度@round:1', 'value': 1}]),
    ]
    paged, total, _ = _AggregationCasesMixin.sort_and_paginate_cases(
        list(cases), 'metric', 'asc', '响应时延', 1, 100, None, 'last'
    )
    assert total == 4
    # c1 最后一轮(round:2)=100，c3(round:1)=200，c2 最后一轮(round:3)=400，无该维度 c4 末尾
    assert [c['test_case_id'] for c in paged] == ['c1', 'c3', 'c2', 'c4']


def test_sort_round_with_resource_and_missing_round_last():
    """轮次 + 资源同时指定；缺该轮次值的用例排末尾且不丢失。"""
    cases = [
        _case('c1', [{'metric': '响应时延@round:1', 'value': 300}], resource='r1'),
        _case('c2', [{'metric': '响应时延@round:1', 'value': 100}], resource='r1'),
        _case('c3', [{'metric': '响应时延@round:2', 'value': 50}], resource='r1'),
        _case('c4', [{'metric': '响应时延@round:1', 'value': 200}], resource='r2'),
    ]
    paged, total, _ = _AggregationCasesMixin.sort_and_paginate_cases(
        list(cases), 'metric', 'asc', '响应时延', 1, 100, 'r1', 'round:1'
    )
    assert total == 4
    assert [c['test_case_id'] for c in paged[:2]] == ['c2', 'c1']
    assert sorted(c['test_case_id'] for c in paged[2:]) == ['c3', 'c4']


def test_sort_resource_filters_values_by_resource():
    """指定资源时只按该资源下的维度值排序（兼容多资源行）。"""
    case_a = {
        'test_case_id': 'c1', 'name': 'c1', 'tags': [],
        'metrics': [
            {'resource': 'r1', 'metrics': [{'metric': '响应时延@round:1', 'value': 300}]},
            {'resource': 'r2', 'metrics': [{'metric': '响应时延@round:1', 'value': 100}]},
        ],
    }
    case_b = {
        'test_case_id': 'c2', 'name': 'c2', 'tags': [],
        'metrics': [
            {'resource': 'r1', 'metrics': [{'metric': '响应时延@round:1', 'value': 100}]},
            {'resource': 'r2', 'metrics': [{'metric': '响应时延@round:1', 'value': 300}]},
        ],
    }
    assert _sort([case_a, case_b], '响应时延', 'asc', 'r1') == ['c2', 'c1']
    assert _sort([case_a, case_b], '响应时延', 'asc', 'r2') == ['c1', 'c2']


def test_tag_filter_matches_object_tags():
    """真实落库 tags 为对象数组 [{name}]，标签筛选必须命中（原实现恒不命中）。"""
    cases = [
        _case('c1', [], tags=[{'name': '极短'}, {'name': '完整指令'}]),
        _case('c2', [], tags=[{'name': '极短'}]),
        _case('c3', [], tags=[]),
    ]
    hit = _AggregationCasesMixin.filter_cases_advanced(
        cases, keyword=None, category=None, categories=None,
        tags=['极短'], include_untagged=False, metrics_filter=[],
    )
    assert [c['test_case_id'] for c in hit] == ['c1', 'c2']
    untagged = _AggregationCasesMixin.filter_cases_advanced(
        cases, keyword=None, category=None, categories=None,
        tags=[], include_untagged=True, metrics_filter=[],
    )
    assert [c['test_case_id'] for c in untagged] == ['c3']


def test_tag_filter_matches_string_tags():
    """字符串数组标签仍可命中（兼容旧测试与旧数据）。"""
    cases = [_case('c1', [], tags=['极短']), _case('c2', [], tags=['其它'])]
    hit = _AggregationCasesMixin.filter_cases_advanced(
        cases, keyword=None, category=None, categories=None,
        tags=['极短'], include_untagged=False, metrics_filter=[],
    )
    assert [c['test_case_id'] for c in hit] == ['c1']
