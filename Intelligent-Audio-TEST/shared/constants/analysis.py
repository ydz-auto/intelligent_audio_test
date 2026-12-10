# -*- coding: utf-8 -*-
"""LLM 分析域枚举 — 分析项 / 作用域 / 状态 / 结论等级。

禁止在事件、任务配置、接口与前端里裸写字符串；新增分析项时只改这里。
"""
from enum import StrEnum


class AnalysisItem(StrEnum):
    """任务启动时可选的分析项（落 Task.config.analysis.items）。"""

    CASE_EXECUTION = 'case_execution'     # 用例执行完成即触发
    CASE_EVALUATION = 'case_evaluation'   # 用例评估完成触发
    TASK_SUMMARY = 'task_summary'         # 任务（评估）全部收敛后触发


class AnalysisScope(StrEnum):
    """分析记录的作用域（analysis_records.scope）。"""

    CASE_EXECUTION = 'case_execution'
    CASE_EVALUATION = 'case_evaluation'
    TASK = 'task'


class AnalysisStatus(StrEnum):
    """分析记录状态机。"""

    PENDING = 'pending'
    RUNNING = 'running'
    COMPLETED = 'completed'
    FAILED = 'failed'
    SKIPPED = 'skipped'


class AnalysisSeverity(StrEnum):
    """结论严重级别。"""

    INFO = 'info'
    WARNING = 'warning'
    CRITICAL = 'critical'


class AnalysisVerdict(StrEnum):
    """任务级验收建议（仅 task_summary 使用）。"""

    ACCEPT = 'accept'
    ACCEPT_WITH_RISK = 'accept_with_risk'
    REJECT = 'reject'
    INSUFFICIENT_DATA = 'insufficient_data'


class AnalysisErrorCode(StrEnum):
    """失败原因码（analysis_records.error_code），前端据此给引导。"""

    PROVIDER_NOT_CONFIGURED = 'PROVIDER_NOT_CONFIGURED'
    PROVIDER_AUTH_FAILED = 'PROVIDER_AUTH_FAILED'
    PROVIDER_GONE = 'PROVIDER_GONE'
    LLM_TIMEOUT = 'LLM_TIMEOUT'
    LLM_INVOCATION_ERROR = 'LLM_INVOCATION_ERROR'
    INVALID_OUTPUT = 'INVALID_OUTPUT'
    SKILL_UNAVAILABLE = 'SKILL_UNAVAILABLE'
    DATA_INCOMPLETE = 'DATA_INCOMPLETE'
    DISABLED = 'DISABLED'


#: 分析项 → 记录作用域
SCOPE_BY_ITEM: dict[AnalysisItem, AnalysisScope] = {
    AnalysisItem.CASE_EXECUTION: AnalysisScope.CASE_EXECUTION,
    AnalysisItem.CASE_EVALUATION: AnalysisScope.CASE_EVALUATION,
    AnalysisItem.TASK_SUMMARY: AnalysisScope.TASK,
}

#: 分析项 → 平台 Skill 目录名（skills/<name>/SKILL.md）
SKILL_BY_ITEM: dict[AnalysisItem, str] = {
    AnalysisItem.CASE_EXECUTION: 'case-execution-analysis',
    AnalysisItem.CASE_EVALUATION: 'case-evaluation-analysis',
    AnalysisItem.TASK_SUMMARY: 'task-summary-analysis',
}

#: 算法 profile 兜底文件（references/ 下）
DEFAULT_ALGORITHM_PROFILE = '_default'

#: 结论 JSON 契约版本（与 SKILL.md 的 schema_version 对齐）
ANALYSIS_SCHEMA_VERSION = 1
