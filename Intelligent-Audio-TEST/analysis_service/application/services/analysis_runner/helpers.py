# -*- coding: utf-8 -*-
"""分析执行器的纯函数辅助（从 analysis_runner.py 拆出，行为不变）。"""
from __future__ import annotations

from typing import Any, Dict, List


def _result_fingerprint_rows(results: List[Dict[str, Any]]) -> List[Any]:
    """执行结果的数据版本行（id + 创建时间）。"""
    return [(row.get('id'), row.get('created_at')) for row in results]


def _dimension_fingerprint_rows(
        dimension_map: Dict[int, List[Dict[str, Any]]]) -> List[Any]:
    """维度评估结果的数据版本行（id + 创建时间，重评会重写该行）。"""
    rows: List[Any] = []
    for items in dimension_map.values():
        for item in items:
            rows.append((item.get('id'), item.get('created_at')))
    return rows


_TOOL_HINTS = {
    'task_diagnose': 'task_diagnose（任务/用例执行、结果与算法摘要）',
    'log_diagnose': 'log_diagnose（按任务/用例查日志）',
    'report_query': 'report_query（报告维度、用例与统计只读查询）',
    'report_compare': 'report_compare（多报告/二次对比只读查询）',
    'tool_search': 'tool_search（检索其他只读工具 Schema）',
}


def _agent_tool_hint(allowed_tools) -> str:
    tools = [name for name in (allowed_tools or ()) if name in _TOOL_HINTS]
    if tools:
        joined = '、'.join(_TOOL_HINTS[name] for name in tools)
        tip = f'缺证据时可调用只读工具自行核对：{joined}。'
    else:
        tip = '本次不提供额外只读工具，按预取上下文分析。'
    return (
        f'按上方平台 Skill 的输入/输出契约分析本任务数据。预取上下文可能不全，{tip}'
        '核对清楚后只输出一个 JSON 对象结论，不要解释、不要 Markdown 代码块。'
    )


def _agent_message(messages: List[Dict[str, str]], allowed_tools=()) -> str:
    """把「system + user」提示词转成 Agent 模式的一轮用户消息（Skill 由 Agent 侧注入）。"""
    user_payload = ''
    for message in messages:
        if message.get('role') == 'user':
            user_payload = str(message.get('content') or '')
    return f'{_agent_tool_hint(allowed_tools)}\n\n【预取上下文】\n{user_payload}'
