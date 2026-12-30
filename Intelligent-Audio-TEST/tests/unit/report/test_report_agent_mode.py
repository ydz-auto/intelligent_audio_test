# -*- coding: utf-8 -*-
"""报告灵犀分析的 Agent 多轮模式与回退（report_analysis.ReportAnalysisRenderer）。

覆盖：
- agent 模式成功：走内部 run，回传 mode/run_id，输出按片段契约抽取；
- agent 失败：自动回退一次性补全，mode=completion；
- 工具提示按 Skill allowed-tools 生成（不写死工具名）。
"""
import pytest

from analysis_service.application.services import report_analysis
from analysis_service.application.services.report_analysis import (
    ReportAnalysisRenderer, _agent_message,
)
from analysis_service.config.config import Config
from analysis_service.infrastructure.agent_run_client import AgentRunError


class _Bundle:
    name = 'report-analysis'
    version = '1.0.0'
    content_hash = 'abcdef0123456789'
    body = '报告分析 Skill 正文'
    profiles = {'_default': '通用口径'}
    allowed_tools = ('report_query', 'task_diagnose')


class _Skills:
    def get(self, _name):
        return _Bundle()


FRAGMENT = '<div class="ra-report"><h1>报告</h1><p>结论</p></div>'


def _payload():
    return {
        'owner_id': 2,
        'report_id': 521,
        'task_ids': [519],
        'report_type': 'standard',
        'name': '报告',
        'algorithm_types': ['voice_llm'],
        'task': {'name': 't'},
        'summary': {'total_cases': 1},
        'cases': [],
    }


@pytest.fixture(autouse=True)
def _agent_mode(monkeypatch):
    monkeypatch.setattr(Config, 'MODE', 'agent', raising=False)
    monkeypatch.setattr(Config, 'FALLBACK_TO_COMPLETION', True, raising=False)


def test_agent_mode_returns_mode_and_run_id(monkeypatch):
    calls = {}

    def fake_run(**kwargs):
        calls.update(kwargs)
        return {'text': FRAGMENT, 'model': 'm', 'status': 'SUCCEEDED',
                'token_in': 10, 'token_out': 20, 'run_id': 'run-1'}

    monkeypatch.setattr(report_analysis.agent_run_client, 'run', fake_run)

    result = ReportAnalysisRenderer(_Skills()).render(_payload())

    assert result['html'] == FRAGMENT
    assert result['mode'] == 'agent'
    assert result['run_id'] == 'run-1'
    assert result['tokens_in'] == 10
    # 只读范围随 run 下发（工具只能访问本次报告与关联任务）
    assert calls['scope'] == {'report_ids': [521], 'task_ids': [519]}
    assert calls['skill'] == 'report-analysis'


def test_agent_failure_falls_back_to_completion(monkeypatch):
    def fake_run(**kwargs):
        raise AgentRunError('LLM_INVOCATION_ERROR', '工具无凭证')

    monkeypatch.setattr(report_analysis.agent_run_client, 'run', fake_run)
    monkeypatch.setattr(
        report_analysis, 'complete',
        lambda **kwargs: {'text': FRAGMENT, 'model': 'm2', 'usage': {}})

    result = ReportAnalysisRenderer(_Skills()).render(_payload())

    assert result['html'] == FRAGMENT
    assert result['mode'] == 'completion'
    assert result['run_id'] == ''


def test_agent_message_lists_skill_allowed_tools():
    message = _agent_message('{"summary": {}}', _Bundle.allowed_tools)
    assert 'report_query' in message
    assert 'task_diagnose' in message
    assert '【预取上下文】' in message
    assert 'ra-report' in message
