# -*- coding: utf-8 -*-
"""SharedToolGateway 的纯函数与口径常量（从 tool_gateway.py 拆出，行为不变）。

只做入参 → 结果计算与常量声明，不持有 transport / credentials / registry 状态。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence

from agent_service.domain.model.entities import ToolCallRequest, ToolResult
from shared.models.common_enums import ReportType

PERMISSION_DENIED = 'PERMISSION_DENIED'
INVALID_ARGUMENTS = 'INVALID_ARGUMENTS'
TOOL_NOT_ENABLED = 'TOOL_NOT_ENABLED'
UNKNOWN_TOOL = 'UNKNOWN_TOOL'
RESOURCE_NOT_FOUND = 'NOT_FOUND'
UPSTREAM_ERROR = 'UPSTREAM_ERROR'
UPSTREAM_UNAVAILABLE = 'UPSTREAM_UNAVAILABLE'

# 本地只读聚合工具名（INT-2461）
TASK_DIAGNOSE = 'task_diagnose'
LOG_DIAGNOSE = 'log_diagnose'
LOG_DIAGNOSE_ACTION = 'diagnose'
# log:read 是诊断拉日志的必需权限（task_diagnose 声明 OR，缺该码时降级）
LOG_READ_PERMISSION = 'log:read'

# 默认不启用记忆工具（无记忆服务时按「未启用」fail-closed）
MEMORY_TOOLS = frozenset({'memory_search', 'memory_write'})

# 探索-生成层工具（INT-2492）
EXPLORATION_TOOLS = frozenset({'ui_tree', 'ui_action', 'api_spec'})

# 内部有界 run 的资源范围
_TASK_SCOPED_TOOLS = frozenset({
    'task_diagnose', 'log_diagnose', 'task_query', 'task_get_case_detail',
})
_REPORT_SCOPED_TOOLS = frozenset({
    'report_query', 'report_compare', 'report_statistics_trend',
})


def _int_set(values: Any) -> set:
    result = set()
    for value in values or []:
        try:
            result.add(int(value))
        except (TypeError, ValueError):
            continue
    return result


def check_tool_scope(name: str, arguments: Optional[Dict[str, Any]],
                     scope: Optional[Dict[str, Any]]) -> Optional[str]:
    """校验工具参数是否落在本次内部 run 的只读资源范围内。"""
    if not scope:
        return None
    args = arguments or {}
    task_ids = _int_set(scope.get('task_ids'))
    report_ids = _int_set(scope.get('report_ids'))
    if name in _TASK_SCOPED_TOOLS and task_ids:
        try:
            task_id = int(args.get('task_id'))
        except (TypeError, ValueError):
            return '越权：本次分析只允许访问关联任务的只读数据（task_id 缺失或非法）'
        if task_id not in task_ids:
            return '越权：本次分析只允许访问关联任务的只读数据'
    if name in _REPORT_SCOPED_TOOLS and report_ids:
        raw_reports = args.get('report_ids')
        if raw_reports is None:
            raw_reports = [args.get('report_id')]
        elif not isinstance(raw_reports, (list, tuple)):
            raw_reports = [raw_reports]
        reports = _int_set(raw_reports)
        if reports and not reports <= report_ids:
            return '越权：本次分析只允许访问关联报告的只读数据'
    return None


def _is_staging_smoke(name: str, arguments: Optional[Dict[str, Any]]) -> bool:
    """``task_run(mode=SMOKE)``：本地 staging 冒烟（INT-2491）。"""
    return (name == 'task_run' and isinstance(arguments, dict)
            and str(arguments.get('mode') or '').upper() == 'SMOKE')


# 不泄漏存在性的统一文案（403/404 同一口径）
_DENIED_TEXT = '无权访问该资源，或该资源不存在。'
_NOT_FOUND_TEXT = '资源不存在或无权访问。'

# 404 语义是「这一轮没有参考参数 / 轮次不存在」而不是越权的只读工具
_NOT_FOUND_MESSAGE_TOOLS = frozenset({'testcase_round_ref_params'})

_BUSINESS_NOT_FOUND_CODES = frozenset({203, 404})
_BUSINESS_NOT_FOUND_TERMS = ('未找到', '不存在', 'not found')

GROUP_LOOKUP_PER_PAGE = 200
GROUP_LOOKUP_MAX_PAGES = 50


def _business_not_found(result) -> bool:
    """上游以 400 + 业务 code / 文案表达「资源不存在」。"""
    payload = getattr(result, 'payload', None)
    if not isinstance(payload, dict):
        return False
    if payload.get('code') in _BUSINESS_NOT_FOUND_CODES:
        return True
    message = payload.get('message')
    if isinstance(message, str):
        text = message.strip().lower()
        return any(term in text for term in _BUSINESS_NOT_FOUND_TERMS)
    return False


REPORT_DETAIL_TOOL = 'report_get'
REPORT_TREND_TOOL = 'report_statistics_trend'

REPORT_COMPARABLE_TYPES = frozenset({
    ReportType.COMPARISON.value, ReportType.SECONDARY_COMPARISON.value})

_REPORT_SUMMARY_FIELDS = (
    'total_cases', 'completed_cases', 'failed_cases', 'pass_rate')
_REPORT_MATRIX_FIELDS = (
    'resources', 'resource_headers', 'all_metrics', 'metric_data',
    'tag_metric_data', 'case_type_stats', 'device_stats', 'api_stats')


def _project_report(report_id: int, data: Dict[str, Any]) -> Dict[str, Any]:
    """把报告详情压成对比需要的权威字段（数值原样搬运）。"""
    summary = data.get('summary') if isinstance(data.get('summary'), dict) else {}
    projected: Dict[str, Any] = {
        'report_id': data.get('id') or report_id,
        'name': data.get('name'),
        'type': data.get('type') or data.get('report_type'),
        'status': data.get('status'),
        'task_id': data.get('task_id'),
        'task_name': data.get('task_name'),
        'created_at': data.get('created_at'),
        'visibility': data.get('visibility'),
        'summary': {name: summary.get(name) for name in _REPORT_SUMMARY_FIELDS},
    }
    for name in _REPORT_MATRIX_FIELDS:
        projected[name] = summary.get(name) if summary.get(name) is not None else []
    source_task_ids: List[Any] = []
    for item in data.get('summaries') or ():
        metadata = item.get('metadata') if isinstance(item, dict) else None
        if isinstance(metadata, dict) and metadata.get('task_ids'):
            source_task_ids = list(metadata['task_ids'])
            break
    if source_task_ids:
        projected['source_task_ids'] = source_task_ids
    return projected


def _granted(granted: Sequence[str], required: Sequence[str]) -> bool:
    """权限 OR 语义；``*`` 通配；required 为空表示仅需登录。"""
    if not required:
        return True
    perms = set(granted or ())
    if '*' in perms:
        return True
    return bool(perms & set(required))


def _upstream_message(result) -> Optional[str]:
    """取上游 JSON 的 ``message``（用于「读未命中」类 404 的原文透传）。"""
    payload = getattr(result, 'payload', None)
    if isinstance(payload, dict):
        message = payload.get('message')
        if isinstance(message, str) and message.strip():
            return _plain_upstream_text(message.strip())
    return None


_INTERNAL_ERROR_PATTERN = re.compile(
    r'psycopg2|sqlalchemy|operator does not exist|syntax error at or near'
    r'|traceback \(most recent call last\)|(?:^|\n)\s*(?:LINE \d+:|HINT:)',
    re.IGNORECASE)
_INTERNAL_ERROR_TEXT = '服务内部错误，请稍后重试或联系管理员。'
_MAX_UPSTREAM_TEXT = 500


def _plain_upstream_text(text: Optional[str]) -> str:
    """上游正文脱敏：内部实现细节收敛为普通文案，普通正文截断到可读长度。"""
    body = (text or '').strip()
    if _INTERNAL_ERROR_PATTERN.search(body):
        return _INTERNAL_ERROR_TEXT
    return body[:_MAX_UPSTREAM_TEXT]


def _upstream_error_text(status: int, text: Optional[str]) -> str:
    """``目标接口返回 <status>：<脱敏后的上游正文>`` 的统一拼装。"""
    plain = _plain_upstream_text(text)
    return f'目标接口返回 {status}：{plain}' if plain else f'目标接口返回 {status}'


def _envelope_items(payload: Optional[dict]):
    """取统一分页信封的 ``data.items``；结构不符返回 ``None``。"""
    if not isinstance(payload, dict):
        return None
    data = payload.get('data')
    if not isinstance(data, dict):
        return None
    items = data.get('items')
    return items if isinstance(items, list) else None


def _algorithm_values(payload: Optional[dict]):
    """取算法下拉选项的取值集合（``data.algorithms[].value``）。"""
    if not isinstance(payload, dict):
        return None
    data = payload.get('data')
    if not isinstance(data, dict):
        return None
    rows = data.get('algorithms')
    if not isinstance(rows, list):
        return None
    return {str(row['value']) for row in rows
            if isinstance(row, dict) and row.get('value') is not None}


def payload_data(result) -> Dict[str, Any]:
    payload = getattr(result, 'payload', None)
    if not isinstance(payload, dict):
        return {}
    data = payload.get('data')
    return dict(data) if isinstance(data, dict) else {}


def code_for_status(status: int) -> str:
    """HTTP 状态 → 工具错误码（403/404 同一口径，不泄漏存在性）。"""
    if status == 0:
        return UPSTREAM_UNAVAILABLE
    if status in (401, 403):
        return PERMISSION_DENIED
    if status == 404:
        return RESOURCE_NOT_FOUND
    if status == 422:
        return INVALID_ARGUMENTS
    return UPSTREAM_ERROR


def ok_result(call: ToolCallRequest, content: str) -> ToolResult:
    return ToolResult(tool_call_id=call.tool_call_id, tool=call.name,
                      ok=True, content=content, error_code='OK')


def fail_result(call: ToolCallRequest, code: str, content: str,
                ok: bool = False) -> ToolResult:
    return ToolResult(tool_call_id=call.tool_call_id, tool=call.name,
                      ok=ok, content=content, error_code=code)
