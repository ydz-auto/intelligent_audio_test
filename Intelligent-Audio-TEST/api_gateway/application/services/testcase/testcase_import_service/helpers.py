# -*- coding: utf-8 -*-
"""测试用例导入的纯函数辅助（从 testcase_import_service.py 拆出，行为不变）。"""
from __future__ import annotations

import pandas as pd

from shared.utils import testcase_helpers as common


def detect_import_format(filename):
    file_extension = filename.split('.')[-1].lower()
    if file_extension == 'json':
        return 'json'
    elif file_extension in ('csv', 'xlsx', 'xls'):
        return file_extension
    elif file_extension == 'zip':
        return 'zip'
    return None


def parse_int_or_none(val):
    try:
        return int(str(val).strip()) if pd.notna(val) and str(val).strip() else None
    except Exception:
        return None


def normalize_cell(val):
    if val is None or (hasattr(pd, "isna") and pd.isna(val)):
        return None
    text = str(val).strip()
    return text if text else None


def merge_audios_config(merged_config, case_data):
    if 'audios' not in case_data or not case_data['audios']:
        return
    standard_audios = []
    for audio_item in case_data['audios']:
        standard_audios.append({
            'audio_id': audio_item.get('audio_id'),
            'spl': audio_item.get('spl'),
            'playback_device_id': common.normalize_optional_int(audio_item.get('playback_device_id')),
            'play_order': audio_item.get('play_order', 1),
        })
    merged_config['audios'] = standard_audios


def merge_dimensions_config(merged_config, case_data):
    if 'dimensions' not in case_data or not case_data['dimensions']:
        return
    dimensions_data = case_data['dimensions']
    if isinstance(dimensions_data, list):
        dimension_ids = [d.get('id') if isinstance(d, dict) else d for d in dimensions_data]
        merged_config['dimensions'] = dimension_ids


def collect_tag_names(case_data):
    names = []
    for tag_link in case_data.get('tag_links') or []:
        name = (tag_link.get('tag_name') or '').strip()
        if name and name not in names:
            names.append(name)
    for tag in case_data.get('tags') or []:
        name = tag.get('name') if isinstance(tag, dict) else str(tag)
        name = (name or '').strip()
        if name and name not in names:
            names.append(name)
    return names


def normalize_preview_case(row):
    if not isinstance(row, dict):
        return {}

    def pick(*keys):
        for key in keys:
            value = row.get(key)
            if value is None:
                continue
            try:
                if pd.isna(value):
                    continue
            except (TypeError, ValueError):
                pass
            if str(value).strip():
                return value
        return None

    return {
        'id': pick('id', 'ID'),
        'name': pick('name', 'NAME', '用例名称'),
        'group': pick('group', 'GROUP_NAME', '分组'),
        'group_id': pick('group_id', 'GROUP_ID', '分组ID'),
    }


def collect_referenced_audio_ids(case_data):
    direct_ids, noise_ids = common.collect_case_audio_references(
        case_data.get('config') or {})
    audio_ids = list(direct_ids)
    for audio_id in noise_ids:
        if audio_id not in audio_ids:
            audio_ids.append(audio_id)

    flat_audios = case_data.get('audios')
    if isinstance(flat_audios, list):
        for item in flat_audios:
            if not isinstance(item, dict):
                continue
            audio_id = parse_int_or_none(item.get('audio_id'))
            if audio_id is not None and audio_id not in audio_ids:
                audio_ids.append(audio_id)
    return audio_ids
