# -*- coding: utf-8 -*-
"""voice_llm 算法专用 mock 适配器（注册键 (voice_llm, ANY, MOCK)）。"""
from api_test_service.infrastructure.adapters.any.any.mock.v1 import (
    MockVendorAdapter,
)
from api_test_service.infrastructure.adapters.registry import (
    register_vendor_adapter,
)


@register_vendor_adapter
class VoiceLlmMockAdapter(MockVendorAdapter):
    """voice_llm 算法 mock 适配器（会话轮次预设回放）。"""

    algorithm_type = 'voice_llm'


__all__ = ['VoiceLlmMockAdapter']
