# -*- coding: utf-8 -*-
"""voice_llm 算法专用 WS（请求-响应式）适配器（注册键 (voice_llm, WEBSOCKET, ANY)）。"""
from api_test_service.infrastructure.adapters.any.websocket.any.v1 import (
    WebSocketAdapter,
)
from api_test_service.infrastructure.adapters.registry import (
    register_vendor_adapter,
)


@register_vendor_adapter
class VoiceLlmWebSocketAdapter(WebSocketAdapter):
    """voice_llm 算法 WS 适配器（含 execute_voice_llm_chat 契约）。"""

    algorithm_type = 'voice_llm'


__all__ = ['VoiceLlmWebSocketAdapter']
