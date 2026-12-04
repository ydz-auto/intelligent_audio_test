# -*- coding: utf-8 -*-
"""算法配置查询处理器

CQRS 读侧 - 迁移自 algorithm_config_loader 的查询逻辑。
通过 infrastructure 层 config_cache 提供配置查询。
"""

from typing import Dict, List, Any, Optional

from algorithm_service.infrastructure.persistence.config_cache import get_config_cache


class AlgorithmConfigQueryHandler:
    """算法配置查询处理器"""

    @staticmethod
    def get_algorithm_config(algorithm_type: str) -> Optional[Dict[str, Any]]:
        cache = get_config_cache()
        return cache.get_algorithm_config(algorithm_type)

    @staticmethod
    def get_all_algorithms() -> List[Dict[str, Any]]:
        cache = get_config_cache()
        return cache.get_all_algorithms()

    @staticmethod
    def get_algorithm_params(algorithm_type: str) -> List[Dict[str, Any]]:
        cache = get_config_cache()
        return cache.get_algorithm_params(algorithm_type)

    @staticmethod
    def get_device_params(
        algorithm_type: str, device_id: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """设备参数列表（device_id 传入时按设备级合并覆盖算法级）。"""
        cache = get_config_cache()
        return cache.get_device_params(algorithm_type, device_id)

    @staticmethod
    def get_api_params(
        algorithm_type: str, api_id: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """API 参数列表（INT-1756：api_id 传入时按 API 实例级合并覆盖算法级）。"""
        cache = get_config_cache()
        return cache.get_api_params(algorithm_type, api_id)

    @staticmethod
    def get_case_params(algorithm_type: str) -> List[Dict[str, Any]]:
        cache = get_config_cache()
        return cache.get_case_params(algorithm_type)

    @staticmethod
    def get_reference_params(algorithm_type: str) -> List[Dict[str, Any]]:
        cache = get_config_cache()
        return cache.get_reference_params(algorithm_type)

    @staticmethod
    def get_param_mapping(
        algorithm_type: str,
        component_type: str,
        api_id: Optional[int] = None,
        device_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """组件参数映射（api_id / device_id 传入时按实例级合并覆盖算法级）。"""
        cache = get_config_cache()
        return cache.get_param_mapping(
            algorithm_type, component_type, api_id, device_id)

    @staticmethod
    def get_evaluation_dimension_params(dimension_id: int) -> List[Dict[str, Any]]:
        cache = get_config_cache()
        return cache.get_evaluation_dimension_params(dimension_id)

    @staticmethod
    def get_algorithm_definition(algorithm_type: str) -> Optional[Dict[str, Any]]:
        cache = get_config_cache()
        return cache.get_algorithm_definition(algorithm_type)

    @staticmethod
    def reload_config() -> bool:
        cache = get_config_cache()
        reloaded = cache.reload()
        # 输出字段声明缓存独立于 L1 快照，重载配置时一并清空，避免新配置不生效。
        from algorithm_service.application.queries.result_field_mapping_queries import (
            ResultFieldMappingQueryHandler,
        )
        ResultFieldMappingQueryHandler.clear_cache()
        return reloaded

    @staticmethod
    def get_last_reload_time() -> Optional[str]:
        cache = get_config_cache()
        return cache.get_last_reload_time()
