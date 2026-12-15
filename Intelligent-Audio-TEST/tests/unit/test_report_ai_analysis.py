# -*- coding: utf-8 -*-
"""报告级灵犀分析单测：上下文压缩、异常用例抽样、HTML 输出抽取。

覆盖报告 AI 分析（HTML）链路里与模型无关的纯函数部分：报告生成侧把上下文
压成可送模型的摘要，分析服务侧从模型输出里抽取完整 HTML 文档。
"""
import pytest

from analysis_service.application.services.report_analysis import (
    ReportAnalysisError,
    _extract_html,
    _repair_truncated_document,
)
from analysis_service.config.config import Config
from analysis_service.infrastructure.skill_loader import SkillLoader, build_prompt
from report_service.application.services.report_ai_analysis import (
    _algorithm_types_from_tasks,
    _compact_cases,
    _compact_summary,
    _compact_task,
    _infer_algorithm_types,
    _trim,
)


class TestExtractHtml:
    def test_strips_markdown_fence(self):
        html = _extract_html('```html\n<!DOCTYPE html><html><body>ok</body></html>\n```')
        assert html.startswith('<!DOCTYPE html>')
        assert html.endswith('</html>')

    def test_keeps_only_document_from_prefixed_text(self):
        html = _extract_html('好的，结果如下：\n<html><body>x</body></html>\n以上。')
        assert html == '<html><body>x</body></html>'

    def test_rejects_non_html_output(self):
        with pytest.raises(ReportAnalysisError) as exc:
            _extract_html('这是一段结论，不是 HTML')
        assert exc.value.code == 'INVALID_OUTPUT'

    def test_rejects_incomplete_document(self):
        with pytest.raises(ReportAnalysisError) as exc:
            _extract_html('<html><body>缺结尾')
        assert '不完整' in exc.value.message

    def test_repair_truncated_document_closes_tags(self):
        """模型输出撞上限被截断时补结束标签兜底（维度多时会出现）。"""
        repaired = _repair_truncated_document('<html><body><p>写到一半')
        assert repaired.endswith('</body>\n</html>')
        assert '写到一半' in repaired

    def test_accepts_ra_report_fragment_contract(self):
        """片段契约：只输出 <div class="ra-report">…</div>，平台注入样式。"""
        fragment = '<div class="ra-report"><h1>报告</h1><p>结论</p></div>'
        assert _extract_html('```html\n' + fragment + '\n```') == fragment
        assert _extract_html('结果如下：\n' + fragment) == fragment

    def test_repairs_truncated_fragment(self):
        repaired = _repair_truncated_document('<div class="ra-report"><h2>关键指标</h2>')
        assert repaired.endswith('</div>')
        assert '关键指标' in repaired


class TestTrim:
    def test_truncates_long_string_and_list(self):
        trimmed = _trim({'text': 'x' * 600, 'items': list(range(60))})
        assert trimmed['text'].endswith('…')
        assert len(trimmed['text']) < 600
        # 场景/维度列表放宽到 40 条（话轮接管的 14 场景 / 18 维度不被截断）
        assert len(trimmed['items']) == 40


class TestCompactCases:
    def test_failed_first(self):
        rows = _compact_cases([
            {'case_name': '正常用例', 'execution_status': 'completed'},
            {'case_name': '失败用例', 'execution_status': 'failed'},
        ])
        assert [row['case_name'] for row in rows] == ['失败用例', '正常用例']

    def test_keeps_whitelisted_fields_only(self):
        rows = _compact_cases([{
            'case_name': 'c1',
            'execution_status': 'failed',
            'unknown_field': 'drop-me',
        }])
        assert rows == [{'case_name': 'c1', 'execution_status': 'failed'}]

    def test_report_case_item_keeps_dimension_values(self):
        """报告用例条目（带 metrics）保留维度取值，失败用例排前。"""
        rows = _compact_cases([
            {
                'id': 'c-normal', 'name': '正常用例', 'category': '话轮接管',
                'tags': [{'name': '完整指令'}], 'algorithm_type': 'voice_llm',
                'results': [{'resource': '1-yibu', 'execution_status': 'completed'}],
                'metrics': [{'resource': '1-yibu', 'metrics': [
                    {'metric': '接管率占比', 'value': 99.7},
                    {'metric': '接管时延平均值', 'value': 1711.2},
                ]}],
                'logs': '',
            },
            {
                'id': 'c-failed', 'name': '失败用例', 'category': '话轮接管',
                'results': [{'resource': '1-yibu', 'execution_status': 'failed',
                             'error_message': '混音渲染失败'}],
                'metrics': [{'resource': '1-yibu', 'metrics': [
                    {'metric': '未接管率占比', 'value': 100.0},
                ]}],
                'logs': '混音渲染失败：文件不存在',
            },
        ])
        assert [row['case_name'] for row in rows] == ['失败用例', '正常用例']
        normal = rows[1]
        assert normal['tags'] == ['完整指令']
        assert normal['metrics'][0]['values'] == {
            '接管率占比': 99.7, '接管时延平均值': 1711.2,
        }
        assert rows[0]['results'][0]['error_message'] == '混音渲染失败'


    def test_case_item_without_results_is_abnormal(self):
        """无结果行（执行未产出）的用例排前，避免把未完成用例当正常样本。"""
        rows = _compact_cases([
            {'name': '正常用例', 'results': [{'resource': 'r1', 'status': '成功'}],
             'metrics': []},
            {'name': '未产出结果', 'results': [], 'metrics': []},
        ])
        assert [row['case_name'] for row in rows] == ['未产出结果', '正常用例']


class TestCompactSummary:
    def test_keeps_dimension_definitions_and_drops_case_raw_data(self):
        """维度定义/取值必须保留，逐用例 raw_data 不进上下文。"""
        summary = _compact_summary({
            'total_cases': 242,
            'all_metrics': [{'name': '接管率占比', 'unit': '%'}],
            'metric_data': [{'resource': '1-yibu', 'metrics': [
                {'metric': '接管率占比', 'value': 99.7},
            ]}],
            'raw_data': [{'case': index} for index in range(500)],
        })
        assert summary['total_cases'] == 242
        assert summary['all_metrics'][0]['name'] == '接管率占比'
        # 聚合值拍平为 {资源: {维度: 数值}}，模型才拿得到总体数值
        assert summary['metric_data'] == {'1-yibu': {'接管率占比': 99.7}}
        assert 'raw_data' not in summary

    def test_metric_data_keeps_aggregate_values(self):
        """metric_data 第 4 层的 metric dict 不能被 _trim 压成 '…'。"""
        summary = _compact_summary({
            'metric_data': [
                {'resource': '1-yibu', 'metrics': [
                    {'id': 87, 'metric': '接管时延平均值', 'value': 1864.4},
                    {'id': 84, 'metric': '接管率占比', 'value': 0.7195},
                ]},
                {'resource': '3-volcengine', 'metrics': [
                    {'id': 87, 'metric': '接管时延平均值', 'value': 2785.0},
                ]},
            ],
        })
        assert summary['metric_data']['1-yibu']['接管时延平均值'] == 1864.4
        assert summary['metric_data']['3-volcengine']['接管时延平均值'] == 2785.0

    def test_case_type_stats_and_totals_keep_aggregate_shape(self):
        """按用例类型聚合与总量统计（通过率）必须进上下文。"""
        summary = _compact_summary({
            'total_cases': 646, 'completed_cases': 630, 'failed_cases': 16,
            'overall_success_rate': 97.52,
            'case_type_stats': [
                {'group_id': 'g1', 'group_name': '打断与恢复', 'metrics': [
                    {'metric': '打断回复内容评分', 'value': 2.16},
                ]},
            ],
        })
        assert summary['total_cases'] == 646
        assert summary['overall_success_rate'] == 97.52
        assert summary['case_type_stats']['打断与恢复']['打断回复内容评分'] == 2.16

    def test_metric_data_rounds_prefer_overall_values(self):
        """多轮报告：整体口径优先，逐轮值只在名额内补足。"""
        summary = _compact_summary({
            'metric_data': [{'resource': 'r1', 'metrics': [
                {'metric': '接管率占比@round:1', 'value': 10.0},
                {'metric': '接管率占比@overall', 'value': 20.0},
            ]}],
        })
        values = summary['metric_data']['r1']
        assert values['接管率占比@overall'] == 20.0
        assert values['接管率占比@round:1'] == 10.0

    def test_weighted_percent_values_are_kept_as_percentage_points(self):
        """weighted_sum_ratio 聚合已是 0~100：0.7195 表示 0.7195%，不能放大 100 倍。"""
        summary = _compact_summary({
            'all_metrics': [
                {'name': '接管率占比', 'unit': '%',
                 'statistic_method': 'weighted_sum_ratio'},
                {'name': '接管时延平均值', 'unit': 'ms'},
            ],
            'metric_data': [{'resource': 'r1', 'metrics': [
                {'metric': '接管率占比', 'value': 0.7195},
                {'metric': '接管时延平均值', 'value': 1864.4},
            ]}],
            'case_type_stats': [{'group_name': '话轮接管', 'metrics': [
                {'metric': '接管率占比', 'value': 0.7},
            ]}],
        })
        assert summary['metric_data']['r1']['接管率占比'] == 0.7195
        assert summary['metric_data']['r1']['接管时延平均值'] == 1864.4
        assert summary['case_type_stats']['话轮接管']['接管率占比'] == 0.7

    def test_degraded_weighted_and_average_percent_values_are_scaled(self):
        """降级为 simple average（或 average 维度）时，0~1 比率需 ×100。"""
        summary = _compact_summary({
            'all_metrics': [
                {'name': '降级接管率', 'unit': '%',
                 'statistic_method': 'weighted_sum_ratio', 'applied_method': 'average'},
                {'name': '接话率', 'unit': '%', 'statistic_method': 'average'},
            ],
            'metric_data': [{'resource': 'r1', 'metrics': [
                {'metric': '降级接管率', 'value': 0.7195},
                {'metric': '接话率', 'value': 0.7},
            ]}],
        })
        assert summary['metric_data']['r1']['降级接管率'] == 71.95
        assert summary['metric_data']['r1']['接话率'] == 70.0


class TestCompactTask:
    def test_only_whitelisted_fields(self):
        compact = _compact_task({
            'name': '任务A', 'status': 'completed', 'noise': {'big': 'x' * 500},
        })
        assert compact == {'name': '任务A', 'status': 'completed'}

    def test_none_task_returns_empty(self):
        assert _compact_task(None) == {}


class TestAlgorithmProfiles:
    def test_algorithm_types_dedup_and_keep_order(self):
        types = _algorithm_types_from_tasks([
            {'algorithm_type': 'voice_llm'},
            {'algorithm_type': ' asr '},
            {'algorithm_type': 'voice_llm'},
        ])
        assert types == ['voice_llm', 'asr']

    def test_infer_algorithm_types_from_metric_names(self):
        """合并/挑选容器任务没有 algorithm_type：按维度名兜底推断。"""
        summary = {'all_metrics': [
            {'name': '接管率占比'}, {'name': '打断时延'}, {'name': '拒识成功数量'},
        ]}
        assert _infer_algorithm_types(summary) == ['voice_llm']
        assert _infer_algorithm_types({'all_metrics': [{'name': '识别准确率'}]}) == ['asr']

    def test_skill_ships_per_algorithm_references(self):
        bundle = SkillLoader(Config.SKILLS_ROOT, 0).get('report-analysis')
        assert {'_default', 'voice_llm', 'asr', 'translation'} <= set(bundle.profiles)

    def test_prompt_includes_matched_algorithm_profile(self):
        bundle = SkillLoader(Config.SKILLS_ROOT, 0).get('report-analysis')
        prompt, refs = build_prompt(bundle, ['voice_llm'])
        assert refs == ['voice_llm']
        assert 'voice_llm 报告分析关注点' in prompt

    def test_prompt_falls_back_to_default_profile(self):
        bundle = SkillLoader(Config.SKILLS_ROOT, 0).get('report-analysis')
        prompt, refs = build_prompt(bundle, ['unknown_algo'])
        assert refs == ['_default']
        assert '报告分析通用关注点' in prompt
