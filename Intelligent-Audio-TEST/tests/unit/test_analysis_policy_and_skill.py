# -*- coding: utf-8 -*-
"""LLM 分析：任务分析配置解析 + 平台 Skill 提示词组装。"""
from pathlib import Path

import pytest

from analysis_service.infrastructure.skill_loader import SkillLoader, build_prompt
from shared.constants.analysis import AnalysisItem
from shared.domain.analysis_policy import (
    AnalysisConfigError,
    build_analysis_config,
    parse_analysis_config,
)

_SKILLS_ROOT = str(Path(__file__).resolve().parents[2] / 'skills')


def test_analysis_missing_config_is_disabled():
    selection = parse_analysis_config(None)
    assert selection.enabled is False
    assert selection.items == frozenset()
    assert selection.wants(AnalysisItem.CASE_EXECUTION) is False


def test_analysis_rejects_unknown_item():
    with pytest.raises(AnalysisConfigError):
        parse_analysis_config({'enabled': True, 'items': {'nope': True}})


def test_analysis_enabled_requires_at_least_one_item():
    with pytest.raises(AnalysisConfigError):
        parse_analysis_config({'enabled': True, 'items': {}})


def test_analysis_roundtrip_keeps_items():
    selection = parse_analysis_config({
        'enabled': True,
        'items': {'case_execution': True, 'case_evaluation': False,
                  'task_summary': True},
        'only_abnormal_cases': False,
    })
    assert selection.wants(AnalysisItem.CASE_EXECUTION)
    assert not selection.wants(AnalysisItem.CASE_EVALUATION)
    assert selection.only_abnormal_cases is False
    raw = build_analysis_config(selection)
    assert raw['items']['case_evaluation'] is False


def test_platform_skill_loads_and_selects_algorithm_profile():
    loader = SkillLoader(_SKILLS_ROOT, ttl_seconds=0)
    bundle = loader.get('case-execution-analysis')
    assert bundle.version
    prompt, refs = build_prompt(bundle, ['voice_llm'])
    assert refs == ['voice_llm']
    assert '## 输出契约' in prompt
    assert 'voice_llm' in prompt


def test_platform_skill_falls_back_to_default_profile():
    loader = SkillLoader(_SKILLS_ROOT, ttl_seconds=0)
    bundle = loader.get('task-summary-analysis')
    _, refs = build_prompt(bundle, ['unknown_algorithm'])
    assert refs == ['_default']
