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

# 报告参考参数获取：有限重试后降级为空并记日志（algorithm_service 不可达
# 不能阻塞报告构建），空入参直接返回不调远端。
_REFERENCE_PARAMS_MAX_ATTEMPTS = 3
_REFERENCE_PARAMS_RETRY_INTERVAL_SECONDS = 0.5


def _has_reference_params_input(reference_params_col) -> bool:
    """入参是否携带可解析的参考参数（与报告侧空参判定同口径）。"""
    if not reference_params_col:
        return False
    if isinstance(reference_params_col, dict):
        if reference_params_col.get('reference_params'):
            return True
        if (reference_params_col.get('reference_params_path')
                or reference_params_col.get('referenceParamsPath')):
            return True
        rounds = reference_params_col.get('rounds')
        if isinstance(rounds, list):
            if any(
                isinstance(round_item, dict)
                and (round_item.get('reference_params_path')
                     or round_item.get('referenceParamsPath'))
                for round_item in rounds
            ):
                return True
        # 带 rounds / reference_params 结构但无任何参考参数路径 → 空参数
        if 'rounds' in reference_params_col or \
                'reference_params' in reference_params_col:
            return False
        # 其他非空参数映射（如已展开的参考参数字典）视为携带参考参数
        return True
    if isinstance(reference_params_col, list):
        return any(
            not isinstance(item, dict)
            or item.get('code') is not None
            or item.get('reference_params_path')
            or item.get('referenceParamsPath')
            for item in reference_params_col
        )
    return True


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

        空入参直接返回 None（不调远端）；algorithm_service 不可达或返回非法时
        有限重试后记录 ERROR 日志并降级返回 None，不阻塞报告构建。
        """
        if not _has_reference_params_input(reference_params_col):
            return None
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
        logger.error(
            "获取报告参考参数失败（已重试 %s 次），降级为空: %s",
            _REFERENCE_PARAMS_MAX_ATTEMPTS, last_error)
        return None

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
