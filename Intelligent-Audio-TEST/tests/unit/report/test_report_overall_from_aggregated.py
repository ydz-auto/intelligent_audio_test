# -*- coding: utf-8 -*-
"""报告整体指标口径：整体值优先 algorithm_result.aggregated，再回退逐轮均值。

原缺陷：整体评估空提交时 ``test_result_dimensions``（round_number=NULL）行是
score=0 / dimension_value=NULL，报告链只读维度行 → 页面「整体」列全为「—」；
而评估侧 RoundAggregator 已把整体均值写入 ``algorithm_result.aggregated['avg_*']``。
文档口径（doc/voice_llm/99_E2E用例端到端示例.md §6.1）：报告取数优先 aggregated。
"""
import os

os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

from report_service.application.services.report_data_builder_case_mixin import (
    ReportDataCaseMixin,
)
from report_service.application.services.report_helpers import ReportHelpers
from report_service.application.services.report_utils import ReportUtils

_DIMS = [
    {'id': 1, 'name': '回复时延'},
    {'id': 2, 'name': '打断成功数量'},
]


def _metrics_of(rows, aggregated):
    results = [{
        'id': 1,
        'task_id': 7,
        'test_case_id': 'case-1',
        'device_id': None,
        'api_id': None,
        'algorithm_result': {'aggregated': aggregated},
        'result_data': {},
        'result_data_path': None,
    }]
    metrics_list = ReportDataCaseMixin._build_case_metrics(
        {'id': 'case-1'}, results, _DIMS, {1: rows}, None,
    )
    assert metrics_list, 'metrics_list 不应为空'
    return {m['metric']: m['value'] for m in metrics_list[0]['metrics']}


class TestExtractAggregatedOverall:
    def test_parses_double_serialized_algorithm_result(self):
        result = {
            'algorithm_result': (
                '{"aggregated": {"avg_回复时延": 798.0, "avg_打断成功数量": 0.5, "round_count": 2}}'
            )
        }
        assert ReportUtils.extract_aggregated_overall(result) == {
            '回复时延': 798.0, '打断成功数量': 0.5}

    def test_skips_null_and_non_finite(self):
        result = {'algorithm_result': {'aggregated': {
            'avg_A': None, 'avg_B': 'NaN', 'avg_C': 0.0, 'round_count': 3}}}
        assert ReportUtils.extract_aggregated_overall(result) == {'C': 0.0}

    def test_missing_algorithm_result(self):
        assert ReportUtils.extract_aggregated_overall({'id': 1}) == {}
        assert ReportUtils.extract_aggregated_overall(None) == {}


class TestExtractDimensionValuesPrefersAggregated:
    def test_aggregated_beats_round_average(self):
        rows = {1: [
            {'dimension_id': 1, 'dimension_value': None, 'round_number': None},
            {'dimension_id': 1, 'dimension_value': 998.0, 'round_number': 0},
            {'dimension_id': 1, 'dimension_value': 598.0, 'round_number': 1},
            {'dimension_id': 2, 'dimension_value': None, 'round_number': None},
        ]}
        values = ReportHelpers.extract_dimension_values(
            1, _DIMS, dim_results_map=rows,
            aggregated_values={'回复时延': 798.0, '打断成功数量': 0.5},
        )
        assert values['回复时延'] == 798.0
        assert values['打断成功数量'] == 0.5

    def test_round_average_without_aggregated(self):
        rows = {1: [
            {'dimension_id': 1, 'dimension_value': 10.0, 'round_number': 0},
            {'dimension_id': 1, 'dimension_value': 30.0, 'round_number': 1},
        ]}
        values = ReportHelpers.extract_dimension_values(1, _DIMS, dim_results_map=rows)
        assert values['回复时延'] == 20.0


class TestBuildCaseMetricsOverall:
    def test_overall_filled_from_aggregated_when_dimension_value_null(self):
        rows = [
            {'dimension_id': 1, 'dimension_name': '回复时延',
             'dimension_value': None, 'round_number': None},
            {'dimension_id': 1, 'dimension_name': '回复时延',
             'dimension_value': 998.0, 'round_number': 0},
            {'dimension_id': 2, 'dimension_name': '打断成功数量',
             'dimension_value': None, 'round_number': None},
            {'dimension_id': 2, 'dimension_name': '打断成功数量',
             'dimension_value': 1.0, 'round_number': 0},
        ]
        metrics = _metrics_of(rows, {'avg_回复时延': 798.0, 'avg_打断成功数量': 0.5})
        assert metrics['回复时延@overall'] == 798.0
        assert metrics['打断成功数量@overall'] == 0.5
        assert metrics['回复时延@round:1'] == 998.0

    def test_overall_added_when_dimension_row_missing(self):
        rows = [
            {'dimension_id': 1, 'dimension_name': '回复时延',
             'dimension_value': 998.0, 'round_number': 0},
        ]
        metrics = _metrics_of(rows, {'avg_回复时延': 798.0})
        assert metrics['回复时延@overall'] == 798.0

    def test_round_average_when_no_aggregated(self):
        rows = [
            {'dimension_id': 1, 'dimension_name': '回复时延',
             'dimension_value': None, 'round_number': None},
            {'dimension_id': 1, 'dimension_name': '回复时延',
             'dimension_value': 10.0, 'round_number': 0},
            {'dimension_id': 1, 'dimension_name': '回复时延',
             'dimension_value': 30.0, 'round_number': 1},
        ]
        metrics = _metrics_of(rows, {})
        assert metrics['回复时延@overall'] == 20.0
