"""
统一响应工具 —— FastAPI 兼容

success_response / error_response 返回 (dict_payload, http_code) 元组，
路由层用 JSONResponse 包装，或由 FastAPI 自动序列化。
"""
import logging
import math
import functools
from datetime import date, datetime, time
from typing import Type, TypeVar, List, Any, Tuple, Dict, Optional
from pydantic import BaseModel
from pydantic.alias_generators import to_camel
from shared.utils.error_codes import ErrorCode
from shared.schemas.response import ApiResponse

logger = logging.getLogger(__name__)

T = TypeVar('T', bound=BaseModel)


def model_from_orm(model_class: Type[T], orm_obj: Any) -> T:
    return model_class.model_validate(orm_obj)


def models_from_orm(model_class: Type[T], orm_objs: List[Any]) -> List[T]:
    return [model_class.model_validate(obj) for obj in orm_objs]


def _normalize_payload_data(value):
    # 快路径：JSON 原生标量与日期类型直接放行，避免每个标量都执行
    # ``import numpy/pandas`` + ``pd.isna``（列表页几百个标量时单次响应
    # 可省 0.3~0.6ms CPU）。第三方数值标量走下方兜底。
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, (date, datetime, time)):
        # pd.NaT 是 datetime 子类：NaT != NaT 为 True，按旧 pd.isna 语义归一为 None
        return None if value != value else value
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return None
        return value if type(value) is float else float(value)
    if isinstance(value, BaseModel):
        dumped = value.model_dump(by_alias=True, exclude_none=True)
        return _normalize_payload_data(dumped)
    if isinstance(value, list):
        return [_normalize_payload_data(v) for v in value]
    if isinstance(value, dict):
        new_data = {}
        for k, v in value.items():
            if isinstance(k, str) and '_' in k:
                new_key = to_camel(k)
            else:
                new_key = k
            new_data[new_key] = _normalize_payload_data(v)
        return new_data
    # 其余标量（numpy / pandas 标量、Decimal NaN 等）：惰性引入第三方库兜底
    try:
        import numpy as np
        if isinstance(value, (np.floating, np.integer)):
            if isinstance(value, np.floating) and (math.isnan(value) or math.isinf(value)):
                return None
            return value.item()
    except Exception:
        logger.debug("numpy 不可用或类型转换失败", exc_info=True)
    try:
        import pandas as pd
        if pd.isna(value):
            return None
    except Exception:
        logger.debug("pandas 不可用或 NaN 检测失败", exc_info=True)
    return value


def convert_keys_to_camel(data):
    if isinstance(data, list):
        return [convert_keys_to_camel(i) for i in data]
    if isinstance(data, dict):
        new_data = {}
        for k, v in data.items():
            if isinstance(k, str) and '_' in k:
                new_key = to_camel(k)
            else:
                new_key = k
            new_data[new_key] = convert_keys_to_camel(v)
        return new_data
    return data


def success_response(data=None, message="Success", code=ErrorCode.SUCCESS, http_code=200) -> Tuple[Dict, int]:
    formatted_data = _normalize_payload_data(data) if data is not None else None
    payload = ApiResponse.ok(data=formatted_data, message=message, code=int(code))
    return payload.model_dump(by_alias=True, exclude_none=True), http_code


def error_response(message="Error", code=ErrorCode.OPERATION_FAILED, http_code=400, errors=None, detail=None) -> Tuple[Dict, int]:
    formatted_detail = _normalize_payload_data(detail) if detail is not None else None
    payload = ApiResponse.fail(message=message, code=int(code), detail=formatted_detail)
    return payload.model_dump(by_alias=True, exclude_none=True), http_code


def format_response(code=ErrorCode.SUCCESS, message="Success", data=None, detail=None):
    return {
        "success": int(code) == ErrorCode.SUCCESS or int(code) == 200,
        "code": int(code),
        "message": message,
        "data": data,
        "detail": detail
    }


def db_transaction(func):
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        from shared.models.database import get_db_session
        try:
            result = func(*args, **kwargs)
            if isinstance(result, tuple) and len(result) == 2 and isinstance(result[0], dict):
                return result
            if isinstance(result, dict):
                return result
            get_db_session().commit()
            return success_response(None, result)
        except Exception as e:
            get_db_session().rollback()
            return error_response(str(e))
    return wrapper
