# -*- coding: utf-8 -*-
"""内部一次性补全端点（服务间调用，非 Agent Run）。

用途：analysis_service 等后台任务按 **任务创建人** 的模型供应商做一次
「system + user → 文本」补全，不创建 AgentRun、不进 run 历史与预算、不占
对话 worker。

鉴权：共享密钥头 ``X-Internal-Token`` 与 ``INTERNAL_AGENT_TOKEN`` 比对；
未配置密钥时端点整体关闭（503），不提供匿名补全。

Key 约束：api_key 只在 ``ProviderRegistry.build_client`` 内内存解密，响应体、
日志与本模块的任何输出都不含 Key / 密文。
"""
import hmac
import logging
from typing import List

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from agent_service.config.config import Config
from agent_service.domain.exceptions import (
    LlmConfigurationError, LlmInvocationError, LlmProviderNotConfigured,
)
from agent_service.domain.model.entities import LlmMessage
from agent_service.domain.ports.llm import (
    LlmFinished, LlmRequest, LlmTextDelta, LlmUsage,
)

logger = logging.getLogger(__name__)

router = APIRouter()

INTERNAL_TOKEN_HEADER = 'X-Internal-Token'
_ALLOWED_ROLES = frozenset({'system', 'user', 'assistant'})
_MAX_MESSAGES = 64


class CompletionMessage(BaseModel):
    role: str
    content: str = ''


class CompletionRequest(BaseModel):
    """一次补全请求（messages 必须由调用方按 system → user 顺序组装）。"""

    owner_id: int = Field(..., ge=0)
    tenant_id: str = ''
    provider_id: str = ''
    model: str = ''
    messages: List[CompletionMessage]
    temperature: float = 0.2
    max_output_tokens: int = 0


def _require_internal_token(request: Request) -> None:
    expected = (Config.INTERNAL_AGENT_TOKEN or '').strip()
    if not expected:
        raise HTTPException(status_code=503,
                            detail='internal completion disabled')
    provided = request.headers.get(INTERNAL_TOKEN_HEADER, '')
    if not provided or not hmac.compare_digest(provided, expected):
        raise HTTPException(status_code=401, detail='invalid internal token')


def _validate(request: CompletionRequest) -> None:
    if not request.messages:
        raise HTTPException(status_code=400, detail='messages 不能为空')
    if len(request.messages) > _MAX_MESSAGES:
        raise HTTPException(status_code=400,
                            detail=f'messages 最多 {_MAX_MESSAGES} 条')
    total_chars = 0
    for message in request.messages:
        role = (message.role or '').strip().lower()
        if role not in _ALLOWED_ROLES:
            raise HTTPException(status_code=400,
                                detail=f'不支持的 role：{message.role}')
        total_chars += len(message.content or '')
    if total_chars > Config.INTERNAL_LLM_MAX_INPUT_CHARS:
        raise HTTPException(
            status_code=413,
            detail=(f'输入 {total_chars} 字符，超过上限 '
                    f'{Config.INTERNAL_LLM_MAX_INPUT_CHARS}'))


def _error(status: int, code: str, message: str) -> JSONResponse:
    # 不回传上游响应原文（可能含鉴权细节），只回错误码与短描述
    return JSONResponse(status_code=status,
                        content={'success': False, 'code': code,
                                 'message': message})


def _complete(container, request: CompletionRequest) -> dict:
    registry = getattr(container, 'provider_registry', None)
    if registry is None:
        raise LlmConfigurationError('供应商解析器未装配')

    provider = registry.resolve_for_owner(
        owner_id=request.owner_id,
        tenant_id=(request.tenant_id or Config.DEFAULT_TENANT_ID),
        provider_id=request.provider_id,
        model=request.model,
    )
    client = registry.build_client(provider)

    max_output = request.max_output_tokens or Config.INTERNAL_LLM_MAX_OUTPUT_TOKENS
    max_output = min(max_output, Config.INTERNAL_LLM_MAX_OUTPUT_TOKENS)
    llm_request = LlmRequest(
        messages=tuple(
            LlmMessage(role=(m.role or '').strip().lower(), content=m.content)
            for m in request.messages),
        model=provider.model,
        temperature=float(request.temperature),
        max_output_tokens=max_output,
    )

    parts: List[str] = []
    usage = LlmUsage()
    finish_reason = 'stop'
    for chunk in client.stream(llm_request):
        if isinstance(chunk, LlmTextDelta):
            parts.append(chunk.text)
        elif isinstance(chunk, LlmUsage):
            usage = chunk
        elif isinstance(chunk, LlmFinished):
            finish_reason = chunk.finish_reason

    return {
        'success': True,
        'text': ''.join(parts),
        'model': provider.model,
        'provider_id': provider.provider_id,
        'finish_reason': finish_reason,
        'usage': {
            'prompt_tokens': int(usage.prompt_tokens or 0),
            'completion_tokens': int(usage.completion_tokens or 0),
        },
    }


@router.post('/llm/completions')
def complete(request: Request, payload: CompletionRequest):
    """按 owner 的默认供应商执行一次非流式补全（内部调用）。

    同步实现：FastAPI 会把 def 路由放进线程池，避免阻塞事件循环。
    """
    _require_internal_token(request)
    _validate(payload)

    container = getattr(request.app.state, 'container', None)
    if container is None:
        return _error(503, 'AGENT_UNAVAILABLE', 'agent service 未就绪')

    try:
        return _complete(container, payload)
    except LlmProviderNotConfigured as exc:
        return _error(409, 'PROVIDER_NOT_CONFIGURED', str(exc))
    except LlmConfigurationError as exc:
        return _error(400, 'LLM_CONFIGURATION_ERROR', str(exc))
    except LlmInvocationError as exc:
        logger.warning('内部补全失败 owner_id=%s: %s',
                       payload.owner_id, exc)
        return _error(502, getattr(exc, 'code', '') or 'LLM_INVOCATION_ERROR',
                      str(exc))
    except Exception as exc:  # noqa: BLE001 - 后台调用，失败必须可回报
        logger.exception('内部补全异常 owner_id=%s', payload.owner_id)
        return _error(500, 'LLM_INVOCATION_ERROR', str(exc))
