# -*- coding: utf-8 -*-
"""voice_llm 算法专用 gRPC 适配器（注册键 (voice_llm, GRPC, ANY)）。"""
from api_test_service.infrastructure.adapters.any.grpc.any.v1 import GrpcAdapter
from api_test_service.infrastructure.adapters.registry import (
    register_vendor_adapter,
)


@register_vendor_adapter
class VoiceLlmGrpcAdapter(GrpcAdapter):
    """voice_llm 算法 gRPC 适配器（含 execute_voice_llm_chat 契约）。"""

    algorithm_type = 'voice_llm'


__all__ = ['VoiceLlmGrpcAdapter']
