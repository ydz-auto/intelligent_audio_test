# -*- coding: utf-8 -*-
"""api_test_service 基础设施层 — 厂商适配器包（INT-62 / INT-497）。

厂商协议差异（报文格式、WS 帧协议、字段映射）唯一落位；执行链只经
vendor_adapter_registry 分发获取 Port 实例，禁止 import 本包内具体适配器
（具体实现模块仅供注册表装载与测试直接引用）。

目录按「算法 / 协议 / 厂商 / 版本」四层组织（注册键 (algorithm_type,
protocol, vendor)，与设备驱动注册表同构）：
    adapters/<algorithm_type>/<protocol>/<vendor>/<version>/

- voice_llm/any/api_driver/v1     VoiceLlmApiDriverAdapter   (voice_llm, ANY, API_DRIVER)
- voice_llm/any/mock/v1           VoiceLlmMockAdapter        (voice_llm, ANY, MOCK)
- voice_llm/grpc/any/v1           VoiceLlmGrpcAdapter        (voice_llm, GRPC, ANY)
- voice_llm/websocket/any/v1      VoiceLlmWebSocketAdapter   (voice_llm, WEBSOCKET, ANY)
- voice_llm/realtime/any/v1       RealtimeAdapterBase        (voice_llm, REALTIME, ANY) 协议级 base
- voice_llm/realtime/openai/v1    OpenAIRealtimeAdapter      (voice_llm, REALTIME, OPENAI) 品牌级
- voice_llm/realtime/doubao_seed/v1 DoubaoSeedRealtimeAdapter (voice_llm, REALTIME, DOUBAO_SEED)
- any/any/api_driver/v1           ApiDriverAdapter           (ANY, ANY, API_DRIVER) 通用兜底
- any/any/mock/v1                 MockVendorAdapter          (ANY, ANY, MOCK) 通用兜底
- any/grpc/any/v1                 GrpcAdapter                (ANY, GRPC, ANY) 通用兜底
- any/websocket/any/v1            WebSocketAdapter           (ANY, WEBSOCKET, ANY) 通用兜底

传输件与公共工具：common/（proxy_utils / audio_input）、http/transport/v1
（http_client + sse_client）、grpc/transport/v1（grpc_client）、
realtime/transport/v1（realtime_ws_client）。
"""
from api_test_service.infrastructure.adapters.registry import (
    _ADAPTER_TYPE_CONFIG_KEY,
    VendorAdapterNotFoundError,
    VendorAdapterRegistry,
    VendorAdapterStatus,
    adapter_type_from_config,
    dimensions_from_config,
    infer_algorithm_type,
    infer_protocol,
    register_vendor_adapter,
    vendor_adapter_registry,
)

# 内置适配器注册副作用（装饰器入表）
from api_test_service.infrastructure.adapters.any.any.api_driver.v1 import (  # noqa: F401
    ApiDriverAdapter,
)
from api_test_service.infrastructure.adapters.any.any.mock.v1 import (  # noqa: F401
    MockVendorAdapter,
)
from api_test_service.infrastructure.adapters.any.grpc.any.v1 import (  # noqa: F401
    GrpcAdapter,
)
from api_test_service.infrastructure.adapters.any.websocket.any.v1 import (  # noqa: F401
    WebSocketAdapter,
)
from api_test_service.infrastructure.adapters.voice_llm.any.api_driver.v1 import (  # noqa: F401
    VoiceLlmApiDriverAdapter,
)
from api_test_service.infrastructure.adapters.voice_llm.any.mock.v1 import (  # noqa: F401
    VoiceLlmMockAdapter,
)
from api_test_service.infrastructure.adapters.voice_llm.grpc.any.v1 import (  # noqa: F401
    VoiceLlmGrpcAdapter,
)
from api_test_service.infrastructure.adapters.voice_llm.websocket.any.v1 import (  # noqa: F401
    VoiceLlmWebSocketAdapter,
)
from api_test_service.infrastructure.adapters.voice_llm.realtime.any.v1 import (  # noqa: F401
    RealtimeAdapterBase,
)
from api_test_service.infrastructure.adapters.voice_llm.realtime.openai.v1 import (  # noqa: F401
    OpenAIRealtimeAdapter,
)
from api_test_service.infrastructure.adapters.voice_llm.realtime.doubao_seed.v1 import (  # noqa: F401
    DoubaoSeedRealtimeAdapter,
)

__all__ = [
    'VendorAdapterNotFoundError',
    'VendorAdapterRegistry',
    'VendorAdapterStatus',
    'adapter_type_from_config',
    'dimensions_from_config',
    'infer_algorithm_type',
    'infer_protocol',
    'register_vendor_adapter',
    'vendor_adapter_registry',
]
