# -*- coding: utf-8 -*-
"""分析执行公共件：结论 JSON 解析、状态归一、事件发布。"""
import json
import logging
import re
from typing import Any, Dict, Optional

from shared.constants.analysis import (
    ANALYSIS_SCHEMA_VERSION, AnalysisSeverity, AnalysisStatus, AnalysisVerdict,
)
from shared.utils.redis_pubsub import EventBus, EventChannel, EventType

logger = logging.getLogger(__name__)

_FENCE = re.compile(r'^```(?:json)?\s*|\s*```$', re.MULTILINE)


def parse_conclusion(text: str) -> Optional[Dict[str, Any]]:
    """从模型输出里抽取 JSON 对象；失败返回 None（由调用方置 INVALID_OUTPUT）。"""
    raw = (text or '').strip()
    if not raw:
        return None
    cleaned = _FENCE.sub('', raw).strip()
    candidates = [cleaned]
    start, end = cleaned.find('{'), cleaned.rfind('}')
    if start >= 0 and end > start:
        candidates.append(cleaned[start:end + 1])
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except (TypeError, ValueError):
            continue
        if isinstance(data, dict):
            return data
    return None


def _enum_value(enum_cls, value, default: str) -> str:
    try:
        return enum_cls(str(value)).value
    except (ValueError, TypeError):
        return default


def normalize_conclusion(data: Dict[str, Any]) -> Dict[str, Any]:
    """把模型输出归一为可落库字段（结论 / 结构化 / 严重级 / 验收建议）。"""
    conclusion = str(data.get('conclusion') or '').strip()
    findings = {key: data.get(key) for key in
                ('root_causes', 'anomalies', 'suggestions', 'facts')
                if data.get(key) is not None}
    findings['schema_version'] = data.get('schema_version') or ANALYSIS_SCHEMA_VERSION
    severity = _enum_value(AnalysisSeverity, data.get('severity'),
                           AnalysisSeverity.INFO.value)
    verdict = None
    if data.get('verdict') is not None:
        verdict = _enum_value(AnalysisVerdict, data.get('verdict'),
                              AnalysisVerdict.INSUFFICIENT_DATA.value)
    confidence = data.get('confidence')
    try:
        if confidence is not None:
            findings['confidence'] = max(0.0, min(1.0, float(confidence)))
    except (TypeError, ValueError):
        pass
    return {'conclusion': conclusion[:8000], 'findings': findings,
            'severity': severity, 'verdict': verdict}


def publish_status(record: Dict[str, Any], event_type: EventType) -> None:
    """发布分析状态事件（供网关 SSE 转发前端）；Redis 不可用时内部降级。"""
    payload = {
        'analysis_id': record.get('id'),
        'scope': record.get('scope'),
        'task_id': record.get('task_id'),
        'test_case_id': record.get('test_case_id') or '',
        'status': record.get('status') or AnalysisStatus.PENDING.value,
        'severity': record.get('severity'),
        'error_code': record.get('error_code'),
    }
    EventBus().publish(EventChannel.ANALYSIS_EVENTS, event_type, payload)
