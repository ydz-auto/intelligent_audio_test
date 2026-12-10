# -*- coding: utf-8 -*-
"""用户模型供应商解析（§6.4-3 / §6.4-5 / §12.1）。

- 按 ``run.owner_id``（+ tenant）取默认供应商；没有 / 已删 / 密文为空一律
  抛 LlmProviderNotConfigured，run 以 LLM_PROVIDER_NOT_CONFIGURED 失败，
  **不发起任何模型请求**，也不回退平台 Key；
- 只把非敏感元数据（协议 / base_url / model / 有效窗口）交给 application；
- Key 在 ``build_client`` 里从仓储读取并按版本解密，直接交给协议适配器，
  用后即弃：不进入上下文、事件、日志、审计与沙箱。
"""
import logging
from agent_service.domain.enums import LlmProtocol
from agent_service.domain.exceptions import (
    LlmConfigurationError, LlmProviderNotConfigured,
)
from agent_service.domain.model.entities import AgentRun
from agent_service.domain.ports.llm import LlmClient
from agent_service.domain.ports.llm_provider import (
    LlmProviderResolver, ResolvedProvider,
)
from agent_service.domain.repositories import LlmProviderRepository
from agent_service.domain.services.context_window_resolver import (
    ContextWindowResolver,
)
from agent_service.infrastructure.llm.anthropic import AnthropicLlmClient
from agent_service.infrastructure.llm.credential_store import CredentialStore
from agent_service.infrastructure.llm.openai_compatible import (
    OpenAICompatibleLlmClient,
)

logger = logging.getLogger(__name__)


class ProviderRegistry(LlmProviderResolver):
    """默认供应商解析 + 协议适配器构造。"""

    def __init__(self, *, providers: LlmProviderRepository,
                 credentials: CredentialStore,
                 windows: ContextWindowResolver,
                 timeout_seconds: float = 60.0,
                 temperature: float = 0.2,
                 include_usage: bool = True,
                 output_token_cap: int = 8192,
                 output_token_ratio: float = 0.10,
                 http_transport=None):
        self._providers = providers
        self._credentials = credentials
        self._windows = windows
        self._timeout = float(timeout_seconds or 60.0)
        self._temperature = float(temperature)
        self._include_usage = bool(include_usage)
        self._output_cap = int(output_token_cap)
        self._output_ratio = float(output_token_ratio)
        self._http_transport = http_transport

    # ------------------------------------------------------------ resolve

    def resolve_for_run(self, run: AgentRun) -> ResolvedProvider:
        # 显式指定供应商优先（对话页供应商下拉，按 owner + tenant 校验归属）；
        # 未指定时沿用 owner 默认供应商。
        return self.resolve_for_owner(
            owner_id=run.owner_id, tenant_id=run.tenant_id,
            provider_id=run.provider_id or '', model=run.model or '')

    def resolve_for_owner(self, *, owner_id: int, tenant_id: str,
                          provider_id: str = '',
                          model: str = '') -> ResolvedProvider:
        """按 owner + tenant 解析供应商（run 之外的内部一次性调用同样走这里）。"""
        record = None
        if provider_id:
            record = self._providers.get_for_owner(
                provider_id, owner_id, tenant_id)
        if record is None:
            record = self._providers.get_default(owner_id, tenant_id)
        if record is None or not record.api_key_ciphertext:
            # 只报事实，不提示平台 Key（平台 Key 分支未实现）
            raise LlmProviderNotConfigured(
                f'用户 {owner_id} 未配置可用的模型供应商')
        # 对话页可在同一供应商（Key / Base URL）下切换模型：显式 model 优先；
        # 上下文窗口覆盖只对供应商原配置模型生效，切换后的模型按目录默认解析。
        resolved_model = (model or '').strip() or record.model
        override = record.context_window if resolved_model == record.model else None
        resolution = self._windows.resolve(record.protocol, resolved_model, override)
        output_limit = self._windows.output_token_limit(
            resolution.effective_context_window,
            cap=self._output_cap, ratio=self._output_ratio,
            protocol=record.protocol, model=resolved_model)
        return ResolvedProvider(
            provider_id=record.id,
            owner_id=record.owner_id,
            tenant_id=record.tenant_id,
            protocol=record.protocol,
            base_url=record.base_url,
            model=resolved_model,
            key_version=record.key_version,
            effective_context_window=resolution.effective_context_window,
            context_window_source=resolution.source,
            catalog_context_window=resolution.catalog_context_window or 0,
            max_output_tokens=output_limit,
        )

    def resolve_record(self, provider: ResolvedProvider):
        """再次按 owner + tenant 取供应商（防止解析后被删/被换）。"""
        return self._providers.get_for_owner(
            provider.provider_id, provider.owner_id, provider.tenant_id)

    # ------------------------------------------------------------ client

    def build_client(self, provider: ResolvedProvider) -> LlmClient:
        record = self.resolve_record(provider)
        if record is None or not record.api_key_ciphertext:
            raise LlmProviderNotConfigured('模型供应商已不存在或已删除')
        api_key = self._credentials.decrypt(
            record.api_key_ciphertext, key_version=record.key_version,
            owner_id=record.owner_id, provider_id=record.id)
        if provider.protocol is LlmProtocol.OPENAI_COMPATIBLE:
            return OpenAICompatibleLlmClient(
                base_url=provider.base_url, api_key=api_key,
                model=provider.model, timeout_seconds=self._timeout,
                temperature=self._temperature,
                max_output_tokens=provider.max_output_tokens,
                include_usage=self._include_usage,
                http_transport=self._http_transport)
        if provider.protocol is LlmProtocol.ANTHROPIC:
            return AnthropicLlmClient(
                base_url=provider.base_url, api_key=api_key,
                model=provider.model, timeout_seconds=self._timeout,
                temperature=self._temperature,
                max_output_tokens=provider.max_output_tokens,
                http_transport=self._http_transport)
        raise LlmConfigurationError(
            f'不支持的模型供应商协议: {provider.protocol}')


__all__ = ['ProviderRegistry']
