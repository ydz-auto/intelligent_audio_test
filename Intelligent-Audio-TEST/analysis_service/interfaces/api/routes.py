# -*- coding: utf-8 -*-
"""analysis_service HTTP 接口（内部使用，由 api_gateway 代理/聚合）。"""
import logging
from typing import Optional

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from shared.constants.analysis import AnalysisScope
from analysis_service.config.config import Config
from analysis_service.infrastructure.persistence.analysis_repository import (
    analysis_repository,
)

logger = logging.getLogger(__name__)

router = APIRouter()


def _public(record: dict) -> dict:
    """对外字段（snake_case 契约；不含 owner_id / 快照指针等内部信息）。"""
    return {
        'id': record.get('id'),
        'scope': record.get('scope'),
        'status': record.get('status'),
        'task_id': record.get('task_id'),
        'test_case_id': record.get('test_case_id') or '',
        'algorithm_type': record.get('algorithm_type'),
        'severity': record.get('severity'),
        'verdict': record.get('verdict'),
        'conclusion': record.get('conclusion'),
        'findings': record.get('findings'),
        'model': record.get('model'),
        'skill_name': record.get('skill_name'),
        'skill_version': record.get('skill_version'),
        'tokens_in': record.get('tokens_in'),
        'tokens_out': record.get('tokens_out'),
        'latency_ms': record.get('latency_ms'),
        'error_code': record.get('error_code'),
        'error_message': record.get('error_message'),
        'created_at': record.get('created_at'),
        'updated_at': record.get('updated_at'),
        'completed_at': record.get('completed_at'),
    }


@router.get('')
def list_analysis(task_id: int = Query(..., ge=1),
                  scope: Optional[str] = None,
                  test_case_id: Optional[str] = None):
    """按任务查询分析记录（可再按 scope / 用例过滤）。"""
    if scope is not None:
        try:
            AnalysisScope(scope)
        except ValueError:
            return JSONResponse(status_code=400,
                                content={'detail': f'未知 scope：{scope}'})
    items = analysis_repository.list_records(
        task_id=task_id, scope=scope, test_case_id=test_case_id,
        limit=int(Config.QUERY_MAX_ROWS))
    return {'items': [_public(item) for item in items]}


@router.get('/{analysis_id}')
def get_analysis(analysis_id: int):
    record = analysis_repository.get_by_id(analysis_id)
    if record is None:
        return JSONResponse(status_code=404, content={'detail': '分析记录不存在'})
    return _public(record)


@router.post('/{analysis_id}/retry')
def retry_analysis(analysis_id: int, request: Request):
    """重跑一条分析（按 scope 重新取数与调用模型）。"""
    record = analysis_repository.get_by_id(analysis_id)
    if record is None:
        return JSONResponse(status_code=404, content={'detail': '分析记录不存在'})
    runner = getattr(request.app.state, 'runner', None)
    if runner is None:
        return JSONResponse(status_code=503, content={'detail': 'analysis 未就绪'})
    scope = record.get('scope')
    task_id = int(record.get('task_id') or 0)
    case_id = record.get('test_case_id') or ''
    try:
        if scope == AnalysisScope.CASE_EXECUTION.value:
            runner.run_case_execution(task_id, case_id, success=False)
        elif scope == AnalysisScope.CASE_EVALUATION.value:
            runner.run_case_evaluation(task_id, case_id)
        elif scope == AnalysisScope.TASK.value:
            runner.run_task(task_id)
        else:
            return JSONResponse(status_code=400,
                                content={'detail': f'未知 scope：{scope}'})
    except Exception as exc:  # noqa: BLE001
        logger.exception('重跑分析失败 id=%s', analysis_id)
        return JSONResponse(status_code=500, content={'detail': str(exc)})
    latest = analysis_repository.get_by_id(analysis_id)
    return _public(latest) if latest else {'status': 'submitted'}
