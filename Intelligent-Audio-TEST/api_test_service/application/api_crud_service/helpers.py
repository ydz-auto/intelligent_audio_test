# -*- coding: utf-8 -*-
"""API 配置 CRUD 的纯校验辅助（从 api_crud_service.py 拆出，行为不变）。"""
from __future__ import annotations

from urllib.parse import urlparse

from shared.models.common_enums import (
    normalize_protocol, is_protocol_streaming_available,
)
from api_test_service.domain.value_objects.sse_policy import (
    SSE_MAX_MS as _SSE_MAX_MS,
    SSE_MAX_RECONNECT_ATTEMPTS as _SSE_MAX_RECONNECT_ATTEMPTS,
    SSE_MAX_RETRY_MS as _SSE_MAX_RETRY_MS,
)

_MAX_API_KEYS = 20
_SSE_CONFIG_KEYS = (
    'event_name_field', 'idle_timeout_ms', 'retry_ms', 'reconnect_enabled',
    'max_reconnect_attempts', 'max_duration_ms', 'params',
)


def _validate_ms_field(sse: dict, key: str, maximum: int, minimum: int = 0) -> str:
    value = sse.get(key)
    if value is None:
        return ''
    if isinstance(value, bool) or not isinstance(value, int):
        return f"SSE 配置 {key} (meta.sse.{key}) 必须为整数毫秒"
    if value < minimum or value > maximum:
        return (f"SSE 配置 {key} (meta.sse.{key}) 必须在 "
                f"{minimum}-{maximum} 毫秒之间")
    return ''


def validate_sse_config(meta) -> str:
    if not isinstance(meta, dict) or meta.get('sse') is None:
        return None
    sse = meta.get('sse')
    if not isinstance(sse, dict):
        return "SSE 配置 (meta.sse) 必须是一个 JSON 对象"
    invalid = sorted(set(sse) - set(_SSE_CONFIG_KEYS))
    if invalid:
        return (f"非法的 SSE 配置键 (meta.sse): {', '.join(invalid)}，"
                f"仅支持: {', '.join(_SSE_CONFIG_KEYS)}")
    event_name_field = sse.get('event_name_field')
    if event_name_field is not None and (
            not isinstance(event_name_field, str) or not event_name_field.strip()):
        return "SSE 事件名键 (meta.sse.event_name_field) 必须为非空字符串"
    timeout_error = _validate_ms_field(sse, 'idle_timeout_ms', _SSE_MAX_MS, minimum=1)
    if timeout_error:
        return timeout_error
    timeout_error = _validate_ms_field(sse, 'max_duration_ms', _SSE_MAX_MS, minimum=1)
    if timeout_error:
        return timeout_error
    timeout_error = _validate_ms_field(sse, 'retry_ms', _SSE_MAX_RETRY_MS, minimum=0)
    if timeout_error:
        return timeout_error
    reconnect = sse.get('reconnect_enabled')
    if reconnect is not None and not isinstance(reconnect, bool):
        return "SSE 重连开关 (meta.sse.reconnect_enabled) 必须为布尔值"
    attempts = sse.get('max_reconnect_attempts')
    if attempts is not None and (
            not isinstance(attempts, int) or isinstance(attempts, bool)
            or attempts < 0 or attempts > _SSE_MAX_RECONNECT_ATTEMPTS):
        return (f"SSE 重连次数上限 (meta.sse.max_reconnect_attempts) 必须在 "
                f"0-{_SSE_MAX_RECONNECT_ATTEMPTS} 之间")
    params = sse.get('params')
    if params is not None and not isinstance(params, dict):
        return "SSE 请求参数 (meta.sse.params) 必须是一个 JSON 对象"
    return None


def validate_endpoint_data(data):
    endpoint = data.get('endpoint')
    if endpoint:
        try:
            result = urlparse(endpoint)
            if not all([result.scheme, result.netloc]):
                return "无效的接口地址 (endpoint)，必须包含协议 (http/https/ws/wss)"
            allowed_schemes = ['http', 'https', 'ws', 'wss']
            if result.scheme not in allowed_schemes:
                return f"无效的协议 {result.scheme}，仅支持 http, https, ws, wss"
        except Exception:
            return "无效的接口地址 (endpoint)"
    if 'max_process' in data:
        val = data['max_process']
        if not isinstance(val, int) or val < 1 or val > 100:
            return "最大并发数 (max_process) 必须在 1-100 之间"
    if 'max_timeout' in data:
        val = data['max_timeout']
        if not isinstance(val, int) or val < 1 or val > 300:
            return "最大超时时间 (max_timeout) 必须在 1-300 之间"
    if 'max_audio_duration' in data:
        val = data['max_audio_duration']
        if not isinstance(val, int) or val < 1 or val > 3600:
            return "最大音频时长 (max_audio_duration) 必须在 1-3600 之间"
    if 'priority' in data:
        val = data['priority']
        if not isinstance(val, int) or val < 0:
            return "优先级 (priority) 必须为非负整数"
    return None


def validate_lane_combo(protocol, streaming):
    try:
        normalized = normalize_protocol(protocol)
    except ValueError as e:
        return str(e)
    if not isinstance(streaming, bool):
        return "流式性 (streaming) 必须为布尔值"
    if not is_protocol_streaming_available(normalized, streaming):
        return (f"协议 {normalized} 与流式性 streaming={str(bool(streaming)).lower()} "
                f"的组合实现未上线")
    return None


def validate_api_keys(api_keys, label='api_keys') -> str:
    if not isinstance(api_keys, list):
        return f"密钥池 ({label}) 必须是字符串数组"
    if len(api_keys) > _MAX_API_KEYS:
        return f"密钥池 ({label}) 最多支持 {_MAX_API_KEYS} 个密钥"
    seen = set()
    for key in api_keys:
        if not isinstance(key, str) or not str(key).strip():
            return f"密钥池 ({label}) 元素必须为非空字符串"
        stripped = str(key).strip()
        if stripped in seen:
            return f"密钥池 ({label}) 元素不能重复"
        seen.add(stripped)
    return None
