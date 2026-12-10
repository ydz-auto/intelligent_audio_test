# -*- coding: utf-8 -*-
"""algorithm_service.AlgorithmQueryService ACL 仓储 — gRPC 实现。"""
from __future__ import annotations

import logging
import time
from typing import List, Optional

from report_service.domain.dto import (
    AlgoFieldMappingDTO,
    AlgoNormalizedParamsDTO,
    AlgoReferenceParamsDTO,
    DimensionParamDTO,
)
from report_service.domain.repositories.acl.algorithm_acl_repository import (
    AlgorithmConfigAclRepository,
)
from shared.utils.dto_utils import dict_to_dto

logger = logging.getLogger(__name__)

# 报告参考参数获取：有限重试后仍失败必须显式报错（报告结论依赖该数据）
_REFERENCE_PARAMS_MAX_ATTEMPTS = 3
_REFERENCE_PARAMS_RETRY_INTERVAL_SECONDS = 0.5


def _attach(dto, payload):
    if dto is not None and payload is not None:
        try:
            dto.result_data = payload
        except Exception:
            logger.debug("附加 result_data 到 DTO 失败", exc_info=True)
    return dto


class AlgorithmConfigAclRepositoryImpl(AlgorithmConfigAclRepository):
    """algorithm_service.AlgorithmQueryService 跨域只读查询 gRPC 实现。"""

    def get_dimension_params(self, dimension_id) -> List[DimensionParamDTO]:
        from shared.clients.grpc_clients import get_algorithm_config_service_stub
        from shared.proto import task_service_pb2 as task_pb
        from shared.utils.grpc_json import loads as _loads
        try:
            stub = get_algorithm_config_service_stub()
            resp = stub.GetDimensionParams(task_pb.GetDimensionParamsRequest(dimension_id=dimension_id))
            if not resp.success:
                return []
            data = _loads(resp.data, None)
            if isinstance(data, dict):
                items = data.get('params', []) or []
            else:
                items = data if isinstance(data, list) else []
            return [_attach(dict_to_dto(d, DimensionParamDTO), d)
                    for d in items if isinstance(d, dict)]
        except Exception as e:
            logger.warning("get_dimension_params gRPC failed: %s", e)
            return []

    def normalize_algorithm_params(self, algorithm_params) -> AlgoNormalizedParamsDTO:
        from shared.clients.grpc_clients import algo_normalize_algorithm_params
        try:
            data = algo_normalize_algorithm_params(algorithm_params)
            if not isinstance(data, dict):
                return None
            return _attach(dict_to_dto(data, AlgoNormalizedParamsDTO), data)
        except Exception as e:
            logger.warning("normalize_algorithm_params gRPC failed: %s", e)
            return None

    def get_reference_params_for_report(self, reference_params_col) -> AlgoReferenceParamsDTO:
        """获取报告参考参数。

        报告结论依赖参考参数，失败时必须显式报错而不是静默返回空；
        有限重试后仍失败则抛 RuntimeError，由报告生成链路向上暴露。
        """
        from shared.clients.grpc_clients import algo_get_reference_params_for_report
        last_error = None
        for attempt in range(1, _REFERENCE_PARAMS_MAX_ATTEMPTS + 1):
            try:
                data = algo_get_reference_params_for_report(reference_params_col)
                if isinstance(data, dict):
                    return _attach(dict_to_dto(data, AlgoReferenceParamsDTO), data)
                last_error = f'返回类型非法: {type(data).__name__}'
            except Exception as e:
                last_error = str(e)
            logger.error(
                "get_reference_params_for_report 第 %s/%s 次获取失败: %s",
                attempt, _REFERENCE_PARAMS_MAX_ATTEMPTS, last_error)
            if attempt < _REFERENCE_PARAMS_MAX_ATTEMPTS:
                time.sleep(_REFERENCE_PARAMS_RETRY_INTERVAL_SECONDS)
        raise RuntimeError(
            f"获取报告参考参数失败（已重试 {_REFERENCE_PARAMS_MAX_ATTEMPTS} 次）: {last_error}")

    def get_full_field_mapping(self, algorithm_type,
                               api_id: Optional[int] = None) -> Optional[AlgoFieldMappingDTO]:
        from shared.clients.grpc_clients import algo_get_full_field_mapping
        try:
            data = algo_get_full_field_mapping(algorithm_type, api_id=api_id)
            if not isinstance(data, dict):
                return None
            return _attach(dict_to_dto(data, AlgoFieldMappingDTO), data)
        except Exception as e:
            logger.warning("get_full_field_mapping gRPC failed: %s", e)
            return None
