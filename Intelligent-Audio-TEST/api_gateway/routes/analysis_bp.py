# -*- coding: utf-8 -*-
"""LLM 分析代理（analysis_service）。

- GET  /api/v1/analysis            按任务查询分析记录（可筛 scope / 用例）
- GET  /api/v1/analysis/{id}       单条记录
- POST /api/v1/analysis/run        手动触发一次分析（忽略任务勾选，force）
- POST /api/v1/analysis/{id}/retry 重跑

鉴权在网关（task:read）；查询只读，不暴露 owner_id / 快照指针等内部字段。
写操作转发 X-User-Id：模型额度按「谁跑用谁」记在本次操作人名下。
"""
import logging
from typing import Optional

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from api_gateway.application.services.auth.dependencies import require_permission
from api_gateway.config.config import Config
from shared.infrastructure.user_context import get_current_user_id

logger = logging.getLogger(__name__)

router = APIRouter()


def _upstream(path: str, query: str = '') -> str:
    return (f'{Config.ANALYSIS_SERVICE_URL}{path}'
            + (f'?{query}' if query else ''))


def _forward(request: Request, method: str, path: str,
             content: Optional[bytes] = None) -> Response:
    headers = {}
    if content is not None:
        headers['Content-Type'] = 'application/json'
        user_id = get_current_user_id()
        if user_id:
            headers['X-User-Id'] = str(user_id)
    try:
        with httpx.Client(
                timeout=Config.ANALYSIS_SERVICE_TIMEOUT_SECONDS) as client:
            upstream = client.request(
                method, _upstream(path, request.url.query),
                content=content,
                headers=headers or None)
    except httpx.HTTPError:
        logger.warning('analysis_service 不可用 %s %s', method, path,
                       exc_info=True)
        return JSONResponse(status_code=503,
                            content={'detail': 'analysis service unavailable'})
    return Response(content=upstream.content,
                    status_code=upstream.status_code,
                    media_type=upstream.headers.get('content-type'))


@router.post('/run')
async def run_analysis(request: Request,
                       _: None = require_permission('task:read')):
    """手动触发一次分析（前端「立即灵犀分析」；请求体透传给 analysis_service）。"""
    body = await request.body()
    return _forward(request, 'POST', '/api/v1/analysis/run', content=body)


@router.get('')
def list_analysis(request: Request, _: None = require_permission('task:read')):
    return _forward(request, 'GET', '/api/v1/analysis')


@router.get('/{analysis_id}')
def get_analysis(analysis_id: int, request: Request,
                 _: None = require_permission('task:read')):
    return _forward(request, 'GET', f'/api/v1/analysis/{int(analysis_id)}')


@router.post('/{analysis_id}/retry')
def retry_analysis(analysis_id: int, request: Request,
                   _: None = require_permission('task:read')):
    return _forward(request, 'POST', f'/api/v1/analysis/{int(analysis_id)}/retry')
