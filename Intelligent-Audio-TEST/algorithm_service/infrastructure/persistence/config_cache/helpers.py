# -*- coding: utf-8 -*-
"""算法配置缓存的纯函数与作用域合并辅助（从 config_cache 模块拆出，行为不变）。"""
from __future__ import annotations

from typing import Any, Dict, Optional


def _api_param_merge_key(param: Dict[str, Any]):
    """algorithm_api_params 的合并键 = 唯一键 (direction, param_code)。"""
    return (param.get('direction'), param.get('code'))


def _mapping_merge_key(mapping: Dict[str, Any]):
    """param_mappings 的合并键 = 唯一键 (source, source_param, dimension_id)。

    ``target_param`` 不在唯一键里，API 级换 target 时按同键覆盖，而不是两行并存。
    """
    return (mapping.get('source'), mapping.get('source_param'),
            mapping.get('dimension_id'))


def _device_param_merge_key(param: Dict[str, Any]):
    """algorithm_device_params 的合并键 = 唯一键 (direction, code)。"""
    return (param.get('direction'), param.get('code'))


class ParamResolvedFrom:
    """三层解析的层来源标识（INT-2299 C3）。"""

    ALGORITHM = 'algorithm'   # 算法类型级默认行（作用域字段 IS NULL）
    PROFILE = 'profile'       # 绑定策略行（param_profile_params）
    DEVICE = 'device'         # 本设备覆盖行（algorithm_device_params.device_id）
    API = 'api'               # 本 API 覆盖行（algorithm_api_params.api_id）


def _tag_resolved_layers(resolved_rows, profile_rows, override_rows,
                         key_fn=_device_param_merge_key,
                         override_layer: str = ParamResolvedFrom.DEVICE):
    """给三层解析结果逐行打层来源标识（INT-2299）。

    只在带作用域（``device_id`` / ``api_id``）的解析分支调用：无作用域路径
    输出必须与改造前逐字节一致（C5），因此本函数不参与。

    层归属按合并键反查——覆盖行 > 策略行 > 算法级；这与
    ``_resolve_scope_rows`` 的优先级完全一致，且同一层内同键行也已由该函数
    按「首个命中」收敛。行的来源是 L1 快照里的共享 dict，必须 ``dict(row)``
    复制后再写键，否则会污染后续 no-device 调用与执行链路。

    策略层的 ``id`` 置空：``param_profile_params`` 与 ``algorithm_device_params``
    各自自增、可能同号，写侧 ``PUT/DELETE /algorithm/params/{id}`` 按
    ``param_type_source`` 选表，前端拿策略行 id 去改删会静默打到同号的设备
    参数行上；原名改带 ``profile_param_id``（C3）。
    """
    override_keys = {key_fn(row) for row in override_rows or []}
    profile_keys = {key_fn(row) for row in profile_rows or []}
    tagged = []
    for row in resolved_rows:
        key = key_fn(row)
        if key in override_keys:
            layer = override_layer
        elif key in profile_keys:
            layer = ParamResolvedFrom.PROFILE
        else:
            layer = ParamResolvedFrom.ALGORITHM
        entry = dict(row)
        entry['resolved_from'] = layer
        if layer == ParamResolvedFrom.PROFILE:
            entry['profile_param_id'] = row.get('id')
            entry['id'] = None
        tagged.append(entry)
    return tagged


def _merge_scoped_rows(rows, scope_field: str, scope_value, key_fn):
    """按作用域字段合并行（scope_value 为 None 时只返回算法级行）。

    - 不传作用域值：只保留作用域字段为 NULL 的算法级行（其它设备/实例的行不会串进来）；
    - 传值：命中该作用域的行覆盖同键算法级行（覆盖行占据算法级行的位置，
      保持输出顺序稳定），未被覆盖的算法级行原样保留；作用域独有的行按缓存顺序追加。
    """
    rows = rows or []
    level_rows = [r for r in rows if r.get(scope_field) is None]
    if scope_value is None:
        return level_rows
    scoped_rows = [r for r in rows if r.get(scope_field) == scope_value]
    if not scoped_rows:
        return level_rows
    overrides = {}
    for row in scoped_rows:
        overrides.setdefault(key_fn(row), row)
    merged = []
    used_keys = set()
    for row in level_rows:
        key = key_fn(row)
        override = overrides.get(key)
        if override is not None:
            merged.append(override)
            used_keys.add(key)
        else:
            merged.append(row)
    for row in scoped_rows:
        key = key_fn(row)
        if key in used_keys:
            continue
        used_keys.add(key)
        merged.append(row)
    return merged


def _merge_level_rows(rows, api_id: Optional[int], key_fn):
    """算法级 + API 级行按唯一键合并（api_id 为 None 时只返回算法级行）。"""
    return _merge_scoped_rows(rows, 'api_id', api_id, key_fn)


def _resolve_scope_rows(profile_rows, override_rows, key_fn):
    """策略行 + 实例覆盖行按唯一键合并（覆盖行替换同键策略行）。

    与 ``_merge_level_rows`` 的区别：来源是「策略声明」而不是「算法级默认行」，
    因此策略行为空时只返回覆盖行；调用方按需在更前面再叠一层算法级默认。
    """
    overrides = {}
    for row in override_rows or []:
        overrides.setdefault(key_fn(row), row)
    merged = []
    used_keys = set()
    for row in profile_rows or []:
        key = key_fn(row)
        override = overrides.get(key)
        if override is not None:
            merged.append(override)
            used_keys.add(key)
        else:
            merged.append(row)
    for row in override_rows or []:
        key = key_fn(row)
        if key in used_keys:
            continue
        used_keys.add(key)
        merged.append(row)
    return merged


def _merge_mapping_buckets(mappings, api_id: Optional[int]):
    """对 mappings 的每个来源桶分别做 api_id 作用域合并。"""
    merged = {}
    for bucket, rows in (mappings or {}).items():
        if not isinstance(rows, list):
            merged[bucket] = rows
            continue
        merged[bucket] = _merge_level_rows(rows, api_id, _mapping_merge_key)
    return merged
