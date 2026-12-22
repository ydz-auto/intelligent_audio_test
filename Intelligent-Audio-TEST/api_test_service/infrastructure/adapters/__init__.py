# -*- coding: utf-8 -*-
"""api_test_service 基础设施层 — 厂商适配器包（INT-62 / INT-497）。

厂商协议差异（报文格式、WS 帧协议、字段映射）唯一落位；执行链只经
vendor_adapter_registry 分发获取 Port 实例，禁止 import 本包内具体适配器
（具体实现模块仅供注册表装载与测试直接引用）。

INT-497 三级体系：ApiVendorAdapter (Port) → 协议级 base → 品牌适配器；
注册表主 key (protocol, vendor) 与设备驱动注册表同构。目录按「协议 / 厂商 /
版本」三层组织（与 device_service/infrastructure/drivers 平台 / 应用 / 版本
同构），目录名即注册维度（ANY 记为 any），实现写在 v1/__init__.py：

- any/api_driver/v1     ApiDriverAdapter       (ANY, API_DRIVER)
- any/mock/v1           MockVendorAdapter      (ANY, MOCK)
- grpc/any/v1           GrpcAdapter            (GRPC, ANY)
- realtime/any/v1       RealtimeAdapterBase    (REALTIME, ANY) 协议级 base
- realtime/openai/v1    OpenAIRealtimeAdapter  (REALTIME, OPENAI) 品牌级
- websocket/any/v1      WebSocketAdapter       (WEBSOCKET, ANY)

传输件与公共工具：common/（proxy_utils / audio_input）、http/transport/v1
（http_client + sse_client）、grpc/transport/v1（grpc_client）、
realtime/transport/v1（realtime_ws_client）。

新增适配器只需在「协议 / 厂商 / 版本」目录下实现类并加
`@register_vendor_adapter`，无需修改本文件——包导入时由 `load_all_adapters()`
递归发现并导入（与 device_service/infrastructure/drivers 的
`load_all_drivers()` 同构）。
"""
from api_test_service.infrastructure.adapters.registry import (
    _ADAPTER_TYPE_CONFIG_KEY,
    VendorAdapterNotFoundError,
    VendorAdapterRegistry,
    VendorAdapterStatus,
    adapter_type_from_config,
    dimensions_from_config,
    infer_protocol,
    register_vendor_adapter,
    vendor_adapter_registry,
)

# 非适配器的基础设施/传输件，不参与自动发现（避免导入期副作用与循环依赖）
_INFRA_MODULES = {'registry', 'common'}
_INFRA_PACKAGES = {'transport'}


def load_all_adapters():
    """递归发现并导入本包内全部适配器模块，完成 @register_vendor_adapter 注册。

    新增适配器/版本只要放进本包（协议/厂商/版本目录）并加装饰器即可，无需再
    手工改 import（漏注册会导致运行期 VendorAdapterNotFoundError）。单个适配器
    缺少可选依赖时只跳过该模块，不影响其他适配器；已导入模块会被 importlib
    缓存，不会重复执行注册。
    """
    import importlib
    import logging
    import os

    logger = logging.getLogger(__name__)

    def _iter_children(pkg_paths):
        """列出子模块/子包名（含缺失 __init__.py 的 namespace 目录）。"""
        seen = set()
        for base in pkg_paths:
            for entry in sorted(os.scandir(base), key=lambda e: e.name):
                name = entry.name
                if name.startswith('_') or name.startswith('.'):
                    continue
                if name in seen:
                    continue
                seen.add(name)
                if entry.is_dir():
                    yield name
                elif name.endswith('.py'):
                    yield name[:-3]

    def _walk(pkg_name, pkg_path):
        for name in _iter_children(pkg_path):
            if pkg_name == __name__ and name in _INFRA_MODULES:
                continue
            if name in _INFRA_PACKAGES:
                continue
            module_name = f"{pkg_name}.{name}"
            try:
                module = importlib.import_module(module_name)
            except ImportError as exc:
                # 可选依赖缺失：该适配器不可用，跳过
                logger.debug("跳过适配器模块 %s（依赖缺失: %s）", module_name, exc)
                continue
            except Exception as exc:  # 单个适配器异常不应拖垮整个服务启动
                logger.warning("适配器模块 %s 导入失败，已跳过: %s", module_name, exc)
                continue
            if hasattr(module, '__path__'):
                # 兼容缺失 __init__.py 的 namespace package（如 websocket/any）
                _walk(module_name, module.__path__)

    _walk(__name__, __path__)


# 包导入即完成全部适配器注册（装饰器入表）
load_all_adapters()

__all__ = [
    'VendorAdapterNotFoundError',
    'VendorAdapterRegistry',
    'VendorAdapterStatus',
    'adapter_type_from_config',
    'dimensions_from_config',
    'infer_protocol',
    'register_vendor_adapter',
    'vendor_adapter_registry',
    'load_all_adapters',
]
