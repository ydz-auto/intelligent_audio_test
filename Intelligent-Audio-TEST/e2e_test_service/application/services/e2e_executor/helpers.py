# -*- coding: utf-8 -*-
"""E2E 执行器纯辅助（从 rounds_loop_mixin.py / executor.py 拆出，行为不变）。"""
from __future__ import annotations


def as_switch_on(value):
    """轮次开关参数归一：只认显式真值（bool True / 非零数 / 'true'/'1' 等字符串）。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in ('true', '1', 'yes', 'y', '是')
    return False


def result_device_key(result, result_ids, sn_map=None):
    """结果归属设备键：device_id 优先 → device_sn 映射 → 单设备回落唯一键。"""
    raw_device_id = result.get('device_id')
    device_key = None
    if raw_device_id not in (None, ''):
        try:
            device_key = int(raw_device_id)
        except (TypeError, ValueError):
            device_key = None
    if device_key in result_ids:
        return device_key
    raw_sn = str(result.get('device_sn') or '')
    mapped = (sn_map or {}).get(raw_sn)
    if mapped in result_ids:
        return mapped
    if len(result_ids) == 1:
        return next(iter(result_ids))
    return None


def failed_round_data(round_idx, result_ids):
    """轮次失败占位 round_data：每台设备各一份，保留失败轮在结果时序中的位置。"""
    if not isinstance(result_ids, dict) or not result_ids:
        return {}
    placeholder = {'round': round_idx, 'input': {}, 'output': {}, 'latency': None, 'evaluation': {}}
    return {device_key: dict(placeholder) for device_key in result_ids}


def empty_case_state():
    """全新用例上下文（一个用例一份，不复用可变对象）"""
    return {
        'playback_timestamps': {},
        'audio_local_paths': {},
        'ui_capture_degraded': None,
        'ui_capture_degraded_note': None,
        'task_config': {},
        'audio_delivery': 'speaker',
    }
