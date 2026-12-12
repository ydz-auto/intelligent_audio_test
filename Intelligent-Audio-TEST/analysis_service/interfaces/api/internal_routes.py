# -*- coding: utf-8 -*-
"""analysis_service 内部接口：报告灵犀分析（输出 HTML）。

仅供 report_service 内部调用（X-Internal-Token 校验），不对外暴露：
报告生成完成后把紧凑的报告上下文推过来，本接口用平台 Skill + 用户自带模型
渲染一份 HTML 分析报告并原样返回，由 report_service 存进报告记录。
"""
import logging
from typing import Any, Dict, List

from fastapi import APIRouter, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from analysis_service.application.services.report_analysis import (
    ReportAnalysisError,
    get_renderer,
)
from analysis_service.config.config import Config

logger = logging.getLogger(__name__)

router = APIRouter()


class ReportAnalysisRequest(BaseModel):
    """报告分析入参（字段与 report_service 侧 payload 一一对应）。"""

    # 报告创建人（决定用哪个用户的模型供应商；缺失直接 422）
    owner_id: int = Field(..., ge=1)
    # 报告与关联任务：agent 多轮时作为只读工具的资源范围（防越权读取）
    report_id: int = Field(0, ge=0)
    task_ids: List[int] = Field(default_factory=list)
    report_type: str = Field('standard')
    name: str = Field('')
    # 报告涉及的算法类型（命中的 profile 决定报告关注点与指标口径）
    algorithm_types: List[str] = Field(default_factory=list)
    task: Dict[str, Any] = Field(default_factory=dict)
    summary: Dict[str, Any] = Field(default_factory=dict)
    cases: List[Dict[str, Any]] = Field(default_factory=list)
    analysis: str = Field('')


@router.post('/report')
def render_report_analysis(body: ReportAnalysisRequest,
                           x_internal_token: str = Header('')):
    """渲染报告分析 HTML（成功返回 html/model/tokens/skill 信息）。"""
    expected = Config.INTERNAL_SERVICE_TOKEN
    if expected and x_internal_token != expected:
        return JSONResponse(status_code=401,
                            content={'code': 'UNAUTHORIZED',
                                     'message': '内部令牌无效'})
    try:
        result = get_renderer().render(body.model_dump())
    except ReportAnalysisError as exc:
        logger.warning('报告分析失败 report_type=%s code=%s: %s',
                       body.report_type, exc.code, exc.message)
        return JSONResponse(status_code=502,
                            content={'code': exc.code, 'message': exc.message})
    return result
