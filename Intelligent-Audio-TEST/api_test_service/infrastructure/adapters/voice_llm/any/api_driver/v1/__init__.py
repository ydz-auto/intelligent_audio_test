# -*- coding: utf-8 -*-
"""voice_llm 算法专用 HTTP/WS 适配器（注册键 (voice_llm, ANY, API_DRIVER)）。

继承通用 ``ApiDriverAdapter`` 的请求渲染 / 密钥轮换 / 响应解析基础设施，
以算法维度独立注册：执行链按用例 algorithm_type 解析时优先命中本类，
其余算法回落 ``any`` 通用适配器。voice_llm 专属行为后续在此覆写，
不再向通用协议适配器堆叠算法分支。
"""
from api_test_service.infrastructure.adapters.any.any.api_driver.v1 import (
    ApiDriverAdapter,
)
from api_test_service.infrastructure.adapters.registry import (
    register_vendor_adapter,
)


@register_vendor_adapter
class VoiceLlmApiDriverAdapter(ApiDriverAdapter):
    """voice_llm 算法 HTTP/WS 适配器（含 execute_voice_llm_chat 契约）。"""

    algorithm_type = 'voice_llm'


__all__ = ['VoiceLlmApiDriverAdapter']
