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
