# -*- coding: utf-8 -*-
"""内部有界 Agent run 端点（服务间调用，非用户对话）。

用途：analysis_service 的灵犀分析需要**多轮 + 只读工具**（按需查任务/用例执行、
日志、维度结果），而不是一次性补全。本端点按 **任务创建人** 身份建会话与 run，
绑定平台分析 Skill（allowed-tools 白名单由 Skill frontmatter 约束），同步等到终态
后返回最终文本与用量；不占用户对话入口，鉴权用共享内部密钥。

鉴权：``X-Internal-Token`` 与 ``INTERNAL_AGENT_TOKEN`` 比对；未配置时端点关闭（503）。

工具凭证：只读 ToolGateway 以用户身份回源网关 REST，这里用部署方配置的
``INTERNAL_AGENT_TOOL_TOKEN``（只读服务账号访问令牌）；未配置时不注入，
工具调用会失败——调用方（analysis_service）按失败回退一次性补全。
"""
import hmac
import logging
import time
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from agent_service.config.config import Config
from agent_service.domain.enums import RunMode, RunStatus
from agent_service.interfaces.api.dependencies import get_container
from agent_service.interfaces.api.internal_llm_routes import (
    INTERNAL_TOKEN_HEADER,
)

logger = logging.getLogger(__name__)

router = APIRouter()

_MAX_MESSAGE_CHARS = 400000


class InternalRunRequest(BaseModel):
    """一次内部有界 run 请求。"""

    owner_id: int = Field(..., ge=1)
    tenant_id: str = ''
    # 平台 Skill 名（analysis_service 的 SKILL_BY_ITEM 同值）；空 = 不绑定 Skill
    skill: str = ''
    message: str
    # 工具权限白名单（只读）；空 = 用 INTERNAL_AGENT_PERMISSIONS
    permissions: List[str] = []
    # 只读资源范围：{"task_ids": [...], "report_ids": [...]}。
    # 工具网关据此限制诊断/报告类工具只能访问本次分析关联的资源。
    scope: Dict[str, Any] = Field(default_factory=dict)
    model: str = ''
    provider_id: str = ''
    # 0 = 用服务端默认（INTERNAL_AGENT_MAX_ROUNDS / MAX_TOOL_CALLS）
    max_rounds: int = 0
    max_tool_calls: int = 0
    # 0 = 用服务端默认 INTERNAL_AGENT_RUN_TIMEOUT_SECONDS
    wait_seconds: int = 0


class InternalRunResponse(BaseModel):
    run_id: str
    session_id: str
    status: str
    text: str = ''
    model: str = ''
    token_in: int = 0
    token_out: int = 0
    error: str = ''


def _require_internal_token(request: Request) -> None:
    expected = (Config.INTERNAL_AGENT_TOKEN or '').strip()
    if not expected:
        raise HTTPException(status_code=503,
                            detail='internal agent run disabled')
    provided = request.headers.get(INTERNAL_TOKEN_HEADER, '')
    if not provided or not hmac.compare_digest(provided, expected):
        raise HTTPException(status_code=401, detail='invalid internal token')


def _normalize_scope(raw: Dict[str, Any]) -> Dict[str, List[int]]:
    """只保留 task_ids / report_ids 的正整数，其余键丢弃（范围最小化）。"""
    scope: Dict[str, List[int]] = {}
    for key in ('task_ids', 'report_ids'):
        values = raw.get(key) if isinstance(raw, dict) else None
        if not isinstance(values, (list, tuple)):
            continue
        ids: List[int] = []
        for value in values:
            try:
                number = int(value)
            except (TypeError, ValueError):
                continue
            if number > 0 and number not in ids:
                ids.append(number)
        if ids:
            scope[key] = ids
    return scope


def _last_assistant_text(container: Any, session_id: str, run) -> str:
    """终态后取该 run 最后一条 assistant 文本（工具中间步骤不计）。"""
    try:
        messages = container.assembler.recent_messages(
            session_id, run, Config.CONTEXT_RECENT_MESSAGES)
    except Exception:  # noqa: BLE001 - 取文本失败不影响终态返回
        logger.warning('读取内部 run 消息失败 run=%s', run.id, exc_info=True)
        return ''
    for message in reversed(messages or []):
        if message.get('role') == 'assistant' and (message.get('content') or '').strip():
            return str(message['content'])
    return ''


@router.post('/agent/runs', response_model=InternalRunResponse)
def create_internal_run(payload: InternalRunRequest,
                        request: Request) -> InternalRunResponse:
    """按 owner 身份执行一次有界 Agent run，同步返回终态文本。"""
    _require_internal_token(request)
    message = (payload.message or '').strip()
    if not message:
        raise HTTPException(status_code=400, detail='message 不能为空')
    if len(message) > _MAX_MESSAGE_CHARS:
        raise HTTPException(status_code=413, detail='message 过长')

    container = get_container(request)
    permissions = tuple(payload.permissions or Config.INTERNAL_AGENT_PERMISSIONS)
    # 服务端预算兜底：请求只能收紧，不能放大内部 run 的轮次/工具调用开销
    max_rounds = min(
        int(payload.max_rounds or Config.INTERNAL_AGENT_MAX_ROUNDS),
        int(Config.INTERNAL_AGENT_MAX_ROUNDS))
    max_tool_calls = min(
        int(payload.max_tool_calls or Config.INTERNAL_AGENT_MAX_TOOL_CALLS),
        int(Config.INTERNAL_AGENT_MAX_TOOL_CALLS))
    budget_overrides: Dict[str, int] = {
        'max_rounds': max(1, max_rounds), 'max_tool_calls': max(0, max_tool_calls)}
    scope = _normalize_scope(payload.scope)

    try:
        session = container.run_service.create_session(
            owner_id=payload.owner_id, tenant_id=payload.tenant_id or '',
            title=(payload.skill or 'internal-run')[:200],
            active_skill=(payload.skill or None),
            model=payload.model or '', permissions=permissions)
        run, created = container.run_service.create_run(
            session.id, owner_id=payload.owner_id,
            tenant_id=payload.tenant_id or '', message=message,
            permissions=permissions, active_skill=(payload.skill or None),
            model=(payload.model or None),
            provider_id=(payload.provider_id or None),
            mode=RunMode.CHAT.value, budget_overrides=budget_overrides)
    except Exception as exc:  # noqa: BLE001 - 统一转 400，调用方据 detail 降级
        logger.warning('创建内部 run 失败 owner=%s skill=%s: %s',
                       payload.owner_id, payload.skill, exc)
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if created:
        token = Config.INTERNAL_AGENT_TOOL_TOKEN
        if token:
            container.credentials.put(run.id, f'Bearer {token}')
        # 只读资源范围：诊断/报告类工具只能访问本次分析关联的资源
        scopes = getattr(container, 'scopes', None)
        if scopes is not None and scope:
            scopes.put(run.id, scope)
        container.executor.submit(run.id)

    timeout = float(payload.wait_seconds
                    or Config.INTERNAL_AGENT_RUN_TIMEOUT_SECONDS)
    deadline = time.monotonic() + max(1.0, min(timeout, 900.0))
    latest = run
    while time.monotonic() < deadline:
        fetched = container.repositories['runs'].get(run.id)
        if fetched is not None:
            latest = fetched
            if latest.status.is_terminal:
                break
        time.sleep(max(0.05, Config.INTERNAL_AGENT_POLL_INTERVAL_SECONDS))

    scopes = getattr(container, 'scopes', None)
    if scopes is not None and latest.status.is_terminal:
        scopes.clear(run.id)

    text = ''
    if latest.status in (RunStatus.SUCCEEDED, RunStatus.BUDGET_EXCEEDED):
        text = _last_assistant_text(container, session.id, latest)
    logger.info('内部 run 结束 run=%s status=%s owner=%s skill=%s',
                latest.id, latest.status.value, payload.owner_id, payload.skill)
    return InternalRunResponse(
        run_id=latest.id, session_id=session.id,
        status=latest.status.value, text=text, model=latest.model or '',
        token_in=int(latest.token_in or 0), token_out=int(latest.token_out or 0),
        error=(latest.error or '') if latest.status is not RunStatus.SUCCEEDED else '')
