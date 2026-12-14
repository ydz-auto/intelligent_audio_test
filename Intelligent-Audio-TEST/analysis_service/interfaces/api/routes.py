# -*- coding: utf-8 -*-
"""analysis_service HTTP 接口（内部使用，由 api_gateway 代理/聚合）。"""
import logging
import threading
from typing import Optional

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from shared.constants.analysis import AnalysisScope
from analysis_service.config.config import Config
from analysis_service.infrastructure.persistence.analysis_repository import (
    analysis_repository,
)

logger = logging.getLogger(__name__)

router = APIRouter()


class RunAnalysisBody(BaseModel):
    """手动触发分析的请求体（scope 与 AnalysisScope 同值）。"""
    scope: str
    task_id: int = Field(..., ge=1)
    test_case_id: Optional[str] = None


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


def _operator_id(request: Request) -> Optional[int]:
    """本次操作人（网关转发的 X-User-Id）：模型额度按「谁跑用谁」归属。"""
    raw = (request.headers.get('X-User-Id') or '').strip()
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


@router.post('/run')
def run_analysis(body: RunAnalysisBody, request: Request):
    """手动触发一次分析（前端「立即灵犀分析」）。

    同步只做两件事：建/重置 pending 记录（前端立刻可见「分析中」）+ 起后台线程执行；
    真正取数与调用模型在后台跑，前端靠列表轮询收敛。已 completed 的记录直接返回，不重复调用模型。
    """
    try:
        scope = AnalysisScope(body.scope)
    except ValueError:
        return JSONResponse(status_code=400,
                            content={'detail': f'未知 scope：{body.scope}'})
    case_id = (body.test_case_id or '').strip()
    if scope != AnalysisScope.TASK and not case_id:
        return JSONResponse(status_code=400,
                            content={'detail': '用例级分析需要 test_case_id'})
    runner = getattr(request.app.state, 'runner', None)
    if runner is None:
        return JSONResponse(status_code=503, content={'detail': 'analysis 未就绪'})
    operator_id = _operator_id(request)
    record = runner.prepare_manual_run(scope.value, body.task_id, case_id,
                                       operator_id=operator_id)
    if record is None:
        return JSONResponse(status_code=503,
                            content={'detail': '分析记录创建失败，请稍后重试'})
    if record.get('status') == 'completed':
        return _public(record)
    if record.get('status') not in ('pending', 'running'):
        return JSONResponse(status_code=409,
                            content={'detail': '分析记录状态异常，请稍后重试'})
    if record.get('status') == 'pending':
        threading.Thread(
            target=runner.execute_manual,
            args=(scope.value, body.task_id, case_id),
            kwargs={'operator_id': operator_id},
            daemon=True,
            name=f'analysis-run-{scope.value}').start()
    # 202：已受理（往返状态的记录体；前端据此立刻展示「分析中」并轮询）
    return JSONResponse(status_code=202, content=_public(record))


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
    """重跑一条分析（重置 pending + 后台线程执行；前端立刻看到「分析中」）。"""
    record = analysis_repository.get_by_id(analysis_id)
    if record is None:
        return JSONResponse(status_code=404, content={'detail': '分析记录不存在'})
    runner = getattr(request.app.state, 'runner', None)
    if runner is None:
        return JSONResponse(status_code=503, content={'detail': 'analysis 未就绪'})
    scope = str(record.get('scope') or '')
    task_id = int(record.get('task_id') or 0)
    case_id = record.get('test_case_id') or ''
    operator_id = _operator_id(request)
    pending = runner.prepare_retry(scope, task_id, case_id,
                                   operator_id=operator_id)
    if pending is None:
        return JSONResponse(status_code=409,
                            content={'detail': '重跑准备失败，请稍后重试'})
    if pending.get('status') == 'pending':
        threading.Thread(
            target=runner.execute_manual,
            args=(scope, task_id, case_id),
            kwargs={'operator_id': operator_id},
            daemon=True,
            name=f'analysis-retry-{scope}').start()
    return JSONResponse(status_code=202, content=_public(pending))
