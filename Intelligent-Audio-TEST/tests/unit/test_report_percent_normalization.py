# -*- coding: utf-8 -*-
"""报告读取边界百分数归一单测（normalize_percent_metric_values）。

背景：聚合链路里 unit='%' 的维度存 0~1 比率，直接拼 % 会显示成「0.72%」；
后端在报告读取出口按维度单位统一换算为百分数（精确到 0.01%），
所有消费方（详情/导出/工作台/AI）拿到同一口径。
"""
import pytest

from report_service.application.services.normalize import (
    normalize_percent_metric_values,
)
from shared.utils.percent_utils import (
    normalize_dimension_rows,
    percent_metric_meta_from_list,
)


def _summary(**overrides):
    summary = {
        'all_metrics': [
            {'name': '误接管率占比', 'unit': '%', 'statistic_method': 'weighted_sum_ratio'},
            {'name': '拒识询问数量', 'unit': '%', 'statistic_method': 'weighted_sum_ratio'},
            {'name': '接管率占比', 'unit': '%', 'statistic_method': 'weighted_sum_ratio'},
            {'name': '降级接管率', 'unit': '%', 'statistic_method': 'weighted_sum_ratio',
             'applied_method': 'average'},
            {'name': '接话率', 'unit': '%', 'statistic_method': 'average'},
            {'name': '环境理解准确率', 'unit': '%', 'score_unit': '%'},
            {'name': '接管时延平均值', 'unit': 'ms'},
        ],
    }
    summary.update(overrides)
    return summary


class TestPercentMetricNormalization:
    def test_ratio_values_are_converted_with_two_decimals(self):
        summary = normalize_percent_metric_values(_summary(metric_data=[
            {'resource': '1-yibu', 'metrics': [
                {'metric': '接话率', 'value': 0.17189707},
                {'metric': '接管时延平均值', 'value': 1864.398},
            ]},
        ]))
        values = summary['metric_data'][0]['metrics']
        # average 口径的 0~1 比率 ×100 并保留两位（0.01% 精度）
        assert values[0]['value'] == pytest.approx(17.19)
        # 非 % 维度不受影响
        assert values[1]['value'] == pytest.approx(1864.398)

    def test_weighted_percent_below_one_is_not_scaled(self):
        """聚合策略已产出 0~100：0.578 表示 0.578%，不能再放大成 57.8%。"""
        summary = normalize_percent_metric_values(_summary(metric_data=[
            {'resource': 'r1', 'metrics': [
                {'metric': '接管率占比', 'value': 78.9017},
                {'metric': '未接管率占比', 'value': 0.578},
                {'metric': '误接管-未接管率占比', 'value': 0.578},
            ]},
        ]))
        values = {m['metric']: m['value']
                  for m in summary['metric_data'][0]['metrics']}
        assert values['接管率占比'] == pytest.approx(78.9017)
        assert values['未接管率占比'] == pytest.approx(0.578)
        assert values['误接管-未接管率占比'] == pytest.approx(0.578)

    def test_degraded_weighted_ratio_is_scaled(self):
        """降级为 simple average 时取值是逐用例 0~1 比率的平均，仍需 ×100。"""
        summary = normalize_percent_metric_values(_summary(metric_data=[
            {'resource': 'r1', 'metrics': [
                {'metric': '降级接管率', 'value': 0.7195},
            ]},
        ]))
        assert summary['metric_data'][0]['metrics'][0]['value'] == pytest.approx(71.95)

    def test_raw_data_is_scaled_as_per_case_ratio(self):
        """raw_data 是逐用例原值，比率维度 0.5 表示 50%。"""
        summary = normalize_percent_metric_values(_summary(raw_data=[
            {'resource': 'r1', 'metrics': [
                {'metric': '接管率占比', 'values': [0.5, 1.0, None]},
            ]},
        ]))
        assert summary['raw_data'][0]['metrics'][0]['values'] == [50.0, 100.0, None]

    def test_already_percent_values_are_kept(self):
        summary = normalize_percent_metric_values(_summary(metric_data=[
            {'resource': 'r1', 'metrics': [
                {'metric': '环境理解准确率', 'value': 50.0},
                {'metric': '拒识询问数量', 'value': 0.0},
            ]},
        ]))
        values = summary['metric_data'][0]['metrics']
        assert values[0]['value'] == pytest.approx(50.0)
        assert values[1]['value'] == pytest.approx(0.0)

    def test_group_tag_and_device_stats_are_normalized(self):
        summary = normalize_percent_metric_values(_summary(
            case_type_stats=[
                {'group_id': 'g1', 'group_name': '话轮接管', 'metrics': [
                    {'metric': '接话率', 'value': 0.7},
                ]},
            ],
            tag_metric_data=[
                {'resource': 'r1', 'tags': [
                    {'tag_name': '完整指令', 'metrics': [
                        {'metric': '接话率', 'value': 0.25},
                    ]},
                ]},
            ],
            device_stats=[
                {'id': 1, 'metrics': {'接话率': 0.5, '接管时延平均值': 1800}},
            ],
        ))
        assert summary['case_type_stats'][0]['metrics'][0]['value'] == pytest.approx(70.0)
        assert summary['tag_metric_data'][0]['tags'][0]['metrics'][0]['value'] == pytest.approx(25.0)
        assert summary['device_stats'][0]['metrics']['接话率'] == pytest.approx(50.0)
        assert summary['device_stats'][0]['metrics']['接管时延平均值'] == pytest.approx(1800)

    def test_legacy_dict_metric_data_is_normalized(self):
        """历史二次对比报告的 dict 形态 {资源: {维度: 数值}} 同样归一。"""
        summary = normalize_percent_metric_values(_summary(
            metric_data={'r1': {'接话率': 0.3, '接管时延平均值': 1500}},
        ))
        assert summary['metric_data']['r1']['接话率'] == pytest.approx(30.0)
        assert summary['metric_data']['r1']['接管时延平均值'] == pytest.approx(1500)

    def test_without_metric_units_keeps_values(self):
        summary = normalize_percent_metric_values({
            'metric_data': [{'resource': 'r1', 'metrics': [
                {'metric': '误接管率占比', 'value': 0.3},
            ]}],
        })
        assert summary['metric_data'][0]['metrics'][0]['value'] == pytest.approx(0.3)

    def test_input_summary_is_not_mutated(self):
        original = _summary(metric_data=[
            {'resource': 'r1', 'metrics': [{'metric': '误接管率占比', 'value': 0.5}]},
        ])
        normalize_percent_metric_values(original)
        assert original['metric_data'][0]['metrics'][0]['value'] == pytest.approx(0.5)

    def test_cases_metrics_are_normalized_as_per_case(self):
        """报告用例列表 metrics 同属逐用例视图：0~1 比率 ×100，已是百分数原样。"""
        summary = normalize_percent_metric_values(_summary(cases=[
            {'id': 'c1', 'metrics': [{'resource': 'r1', 'metrics': [
                {'metric': '接话率', 'value': 0.1719},
                {'metric': '环境理解准确率', 'value': 50.0},
                {'metric': '接管时延平均值', 'value': 1864.4},
            ]}]},
            {'id': 'c2', 'metrics': {'r1': {'接话率': 0.5}}},
        ]))
        case1 = summary['cases'][0]['metrics'][0]['metrics']
        assert case1[0]['value'] == pytest.approx(17.19)
        assert case1[1]['value'] == pytest.approx(50.0)
        assert case1[2]['value'] == pytest.approx(1864.4)
        assert summary['cases'][1]['metrics']['r1']['接话率'] == pytest.approx(50.0)

    def test_camel_case_snapshot_metadata_is_supported(self):
        """冻结快照 summary.allMetrics 为 camelCase 键名，同样按元数据归一。"""
        summary = normalize_percent_metric_values({
            'allMetrics': [
                {'name': '接话率', 'unit': '%', 'scoreUnit': '', 'statisticMethod': 'average'},
                {'name': '接管率占比', 'unit': '%', 'scoreUnit': '',
                 'statisticMethod': 'weighted_sum_ratio'},
            ],
            'cases': [{'metrics': {'r1': {'接话率': 0.5, '接管率占比': 0.5}}}],
            'metric_data': [{'resource': 'r1', 'metrics': [
                {'metric': '接话率', 'value': 0.5},
                {'metric': '接管率占比', 'value': 0.578},
            ]}],
        })
        # 聚合视图 weighted_sum_ratio 的 0.578 是 0.578%，不能放大
        metric_values = {m['metric']: m['value'] for m in summary['metric_data'][0]['metrics']}
        assert metric_values['接话率'] == pytest.approx(50.0)
        assert metric_values['接管率占比'] == pytest.approx(0.578)
        # 逐用例视图 0.5 是 50%
        assert summary['cases'][0]['metrics']['r1']['接话率'] == pytest.approx(50.0)
        assert summary['cases'][0]['metrics']['r1']['接管率占比'] == pytest.approx(50.0)

    def test_statistic_method_percent_without_unit_is_still_scaled(self):
        """老报告/老快照 score_unit 与 unit 都为空时，按 statistic_method 兜底识别百分数。"""
        summary = normalize_percent_metric_values({
            'all_metrics': [
                {'name': '接管率占比', 'statistic_method': 'weighted_sum_ratio'},
                {'name': '降级接管率', 'statistic_method': 'weighted_sum_ratio',
                 'applied_method': 'average'},
            ],
            'metric_data': [{'resource': 'r1', 'metrics': [
                {'metric': '接管率占比', 'value': 0.578},
                {'metric': '降级接管率', 'value': 0.7195},
            ]}],
        })
        values = {m['metric']: m['value']
                  for m in summary['metric_data'][0]['metrics']}
        assert values['接管率占比'] == pytest.approx(0.578)
        assert values['降级接管率'] == pytest.approx(71.95)

    def test_raw_data_resource_metric_list_dict_is_scaled(self):
        """case-averages 的 raw_data 为 {资源: {维度: [逐用例值]}}，同样按逐用例比率换算。"""
        summary = normalize_percent_metric_values(_summary(raw_data={
            'r1': {'接话率': [0.5, 1.0, None], '接管时延平均值': [1800]},
        }))
        assert summary['raw_data']['r1']['接话率'] == [50.0, 100.0, None]
        assert summary['raw_data']['r1']['接管时延平均值'] == [1800]

    def test_search_report_cases_handler_normalizes_case_metrics(self):
        """报告用例搜索接口读取边界归一：逐用例 0~1 比率 ×100，聚合口径 0.578% 不受影响。"""
        from types import SimpleNamespace

        from report_service.application.handlers._report_cases_query_mixin import (
            ReportCasesQueryMixin,
        )

        class _Repo:
            def get_by_id(self, rid):
                return SimpleNamespace(id=rid)

            def load_cases(self, rid):
                return [SimpleNamespace(
                    test_case_id='c1',
                    result_summary={
                        'name': '用例1',
                        'metrics': [{'resource': 'r1', 'metrics': [
                            {'metric': '接话率', 'value': 0.5},
                            {'metric': '接管率占比', 'value': 0.578},
                        ]}],
                    },
                )]

            def load_all_metrics(self, rid):
                return [
                    {'name': '接话率', 'unit': '%', 'score_unit': '%',
                     'statistic_method': 'average'},
                    {'name': '接管率占比', 'unit': '%', 'score_unit': '',
                     'statistic_method': 'weighted_sum_ratio'},
                ]

        mixin = ReportCasesQueryMixin()
        mixin.repository = _Repo()
        out = mixin.handle_search_report_cases(1, {'page': 1, 'per_page': 20})
        values = {m['metric']: m['value']
                  for m in out['items'][0]['metrics'][0]['metrics']}
        assert values['接话率'] == pytest.approx(50.0)
        # 逐用例视图下 weighted_sum_ratio 主输出是 0~1 比率（0.578 = 57.8%）
        assert values['接管率占比'] == pytest.approx(57.8)

    def test_dimension_rows_are_normalized_for_case_detail(self):
        """用例执行详情维度行（/results dimensions）与报告用例指标同口径归一。"""
        metas = percent_metric_meta_from_list([
            {'name': '接话率', 'unit': '%', 'score_unit': '%',
             'statistic_method': 'average'},
            {'name': '接管率占比', 'unit': '%', 'score_unit': '',
             'statistic_method': 'weighted_sum_ratio'},
            {'name': '接管时延平均值', 'unit': 'ms', 'score_unit': 'ms',
             'statistic_method': 'average'},
        ])
        rows = normalize_dimension_rows([
            {'name': '接话率', 'value': 0.1719},
            {'name': '接管率占比', 'value': 0.5},
            {'name': '接管时延平均值', 'value': 1864.4},
        ], metas)
        assert rows[0]['value'] == pytest.approx(17.19)
        assert rows[1]['value'] == pytest.approx(50.0)
        assert rows[2]['value'] == pytest.approx(1864.4)
