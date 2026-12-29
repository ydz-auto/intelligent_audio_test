# -*- coding: utf-8 -*-
"""算法维度注册表单测 — 设备驱动 / API 适配器按 algorithm_type 分层解析。

覆盖：
- 驱动注册键 (algorithm_type, app_type, version, platform)，resolve 精确算法 →
  any 通用兜底 → 抛错；algorithm_type 缺省保持三元组兼容语义
- 适配器注册键 (algorithm_type, protocol, vendor)，resolve 精确算法 →
  通用 any 兜底；旧扁平 key / 无算法调用保持历史语义
- 内置适配器：voice_llm 命中 voice_llm 专用实现，其他算法回落 any 通用实现
- list_adapters / list_drivers 自描述带 algorithm_type
"""
import os
from types import SimpleNamespace

import pytest

os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

from shared.models.common_enums import (
    ALGORITHM_ANY,
    AdapterProtocol,
    AdapterVendor,
    VendorAdapterType,
)
from device_service.infrastructure.drivers.contracts import AppDriver
from device_service.infrastructure.drivers.driver_types import DevicePlatform
from device_service.infrastructure.drivers.registry import (
    DriverNotFoundError,
    DriverRegistry,
)
from api_test_service.domain.ports import ApiVendorAdapter
from api_test_service.infrastructure.adapters.registry import (
    VendorAdapterRegistry,
    dimensions_from_config,
    infer_algorithm_type,
)


def _driver_cls(name, app_type, algorithm_type=ALGORITHM_ANY,
                version='v1', platform=DevicePlatform.HARMONYOS):
    return type(name, (AppDriver,), {
        'algorithm_type': algorithm_type,
        'app_type': app_type,
        'version': version,
        'platform': platform,
        'keywords': f'{platform.value}.{app_type}.{version}',
    })


class TestDriverRegistryAlgorithmDimension:
    def test_same_app_multiple_algorithms_isolated(self):
        reg = DriverRegistry()
        voice = _driver_cls('VoiceDriver', 'smart_app', 'voice_llm')
        trans = _driver_cls('TransDriver', 'smart_app', 'translation')
        reg.register(voice)
        reg.register(trans)
        assert reg.resolve('smart_app', 'v1', DevicePlatform.HARMONYOS,
                           algorithm_type='voice_llm') is voice
        assert reg.resolve('smart_app', 'v1', DevicePlatform.HARMONYOS,
                           algorithm_type='translation') is trans
        assert reg.get_by_key(
            'smart_app', 'v1', DevicePlatform.HARMONYOS,
            algorithm_type='voice_llm').driver_cls is voice

    def test_any_algorithm_fallback(self):
        reg = DriverRegistry()
        generic = _driver_cls('GenericDriver', 'shared_app', ALGORITHM_ANY)
        reg.register(generic)
        # 具体算法未注册 → 回落 any 通用驱动
        assert reg.resolve('shared_app', 'v1', DevicePlatform.HARMONYOS,
                           algorithm_type='asr') is generic

    def test_unknown_algorithm_raises(self):
        reg = DriverRegistry()
        reg.register(_driver_cls('VoiceDriver', 'smart_app', 'voice_llm'))
        with pytest.raises(DriverNotFoundError, match='algorithm=translation'):
            reg.resolve('smart_app', 'v1', DevicePlatform.HARMONYOS,
                        algorithm_type='translation')

    def test_legacy_resolve_without_algorithm_still_works(self):
        reg = DriverRegistry()
        voice = _driver_cls('VoiceDriver', 'smart_app', 'voice_llm')
        reg.register(voice)
        assert reg.resolve('smart_app', 'v1', DevicePlatform.HARMONYOS) is voice

    def test_list_drivers_exposes_algorithm_type(self):
        reg = DriverRegistry()
        reg.register(_driver_cls('VoiceDriver', 'smart_app', 'voice_llm'))
        listed = reg.list_drivers()
        assert listed[0]['algorithm_type'] == 'voice_llm'


def _adapter_cls(name, algorithm_type=ALGORITHM_ANY, *,
                 protocol=AdapterProtocol.HTTP, vendor=AdapterVendor.MOCK):
    class _Base(ApiVendorAdapter):
        def render_request_parts(self, context_data):
            return {}, {}

        def execute(self, context_data, files=None, method=None):
            return {'success': True}

    _Base.__name__ = name
    _Base.algorithm_type = algorithm_type
    _Base.protocol = protocol
    _Base.vendor = vendor
    return _Base


class TestAdapterRegistryAlgorithmDimension:
    def test_algorithm_specific_overrides_generic(self):
        reg = VendorAdapterRegistry()
        voice = _adapter_cls('VoiceAdapter', 'voice_llm')
        generic = _adapter_cls('GenericAdapter', ALGORITHM_ANY)
        reg.register(voice)
        reg.register(generic)
        assert reg.resolve(AdapterProtocol.HTTP, AdapterVendor.MOCK,
                           algorithm_type='voice_llm') is voice
        # 其他算法未注册专用实现 → 回落 any 通用适配器
        assert reg.resolve(AdapterProtocol.HTTP, AdapterVendor.MOCK,
                           algorithm_type='asr') is generic

    def test_no_algorithm_resolves_generic_when_present(self):
        reg = VendorAdapterRegistry()
        voice = _adapter_cls('VoiceAdapter', 'voice_llm')
        generic = _adapter_cls('GenericAdapter', ALGORITHM_ANY)
        reg.register(voice)
        reg.register(generic)
        assert reg.resolve(AdapterProtocol.HTTP, AdapterVendor.MOCK) is generic

    def test_list_exposes_algorithm_type(self):
        reg = VendorAdapterRegistry()
        reg.register(_adapter_cls('VoiceAdapter', 'voice_llm'))
        assert reg.list_adapters()[0]['algorithm_type'] == 'voice_llm'

    def test_infer_algorithm_type_priority(self):
        cfg = SimpleNamespace(algorithm_type='voice_llm')
        assert infer_algorithm_type(cfg, {}) == 'voice_llm'
        assert infer_algorithm_type(cfg, {'algorithm_type': 'asr'}) == 'asr'
        assert infer_algorithm_type(cfg, {}, 'translation') == 'translation'
        assert infer_algorithm_type(SimpleNamespace(), {}) == ALGORITHM_ANY


class TestBuiltinAlgorithmDispatch:
    def test_voice_llm_http_resolves_voice_adapter(self):
        from api_test_service.infrastructure.adapters import vendor_adapter_registry
        from api_test_service.infrastructure.adapters.voice_llm.any.api_driver.v1 import (
            VoiceLlmApiDriverAdapter,
        )
        cfg = SimpleNamespace(
            id=1, meta={}, api_endpoints=[{'endpoint': 'http://x'}],
            algorithm_type='voice_llm', protocol='http', max_timeout=30)
        adapter = vendor_adapter_registry.create_from_config(cfg)
        assert isinstance(adapter, VoiceLlmApiDriverAdapter)

    def test_other_algorithm_http_falls_back_generic_adapter(self):
        from api_test_service.infrastructure.adapters import vendor_adapter_registry
        from api_test_service.infrastructure.adapters.any.any.api_driver.v1 import (
            ApiDriverAdapter,
        )
        cfg = SimpleNamespace(
            id=2, meta={}, api_endpoints=[{'endpoint': 'http://x'}],
            algorithm_type='translation', protocol='http', max_timeout=30)
        adapter = vendor_adapter_registry.create_from_config(cfg)
        assert type(adapter) is ApiDriverAdapter

    def test_realtime_openai_resolves_with_voice_llm(self):
        from api_test_service.infrastructure.adapters import vendor_adapter_registry
        from api_test_service.infrastructure.adapters.voice_llm.realtime.openai.v1 import (
            OpenAIRealtimeAdapter,
        )
        assert vendor_adapter_registry.resolve(
            AdapterProtocol.REALTIME, AdapterVendor.OPENAI,
            algorithm_type='voice_llm') is OpenAIRealtimeAdapter

    def test_dimensions_from_config_contract_unchanged(self):
        cfg = SimpleNamespace(algorithm_type='voice_llm', protocol='http', meta={})
        assert dimensions_from_config(cfg, {}) == (
            AdapterProtocol.HTTP, AdapterVendor.API_DRIVER)
