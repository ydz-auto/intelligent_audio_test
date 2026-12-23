# -*- coding: utf-8 -*-
"""测试用例导出的纯函数辅助（从 testcase_export_service 拆出，行为不变）。"""
from __future__ import annotations

import os
import re
from datetime import datetime

import pandas as pd

from shared.constants.testcase_transfer import AUDIOS_DIR
from shared.utils import testcase_helpers as common

# manifest `audios[]` 条目的键清单（INT-2311 起含 `audio_type`：噪声音频回导不再落成 dry）
AUDIO_MANIFEST_KEYS = ('id', 'name', 'file', 'md5', 'size', 'format', 'audio_type')

# 音频 `audio_type` 缺失/空串时的回落值（与导入端兜底一致）
DEFAULT_AUDIO_TYPE = 'dry'


def build_audio_config_row(item, audio):
    return {
        "CASE_ID": item['id'],
        "CASE_NAME": item['name'],
        "AUDIO_ID": audio.get('audio_id') or "",
        "AUDIO_NAME": audio.get('audio_name', ''),
        "SPL": audio.get('spl', ''),
        "PLAYBACK_DEVICE_ID": audio.get('playback_device_id') or "",
        "PLAYBACK_DEVICE_NAME": audio.get('playback_device_name', ''),
        "PLAY_ORDER": audio.get('play_order', 0),
    }


def build_dimension_row(item, dim_id, dim_obj):
    dim_name = dim_obj.get('name') if dim_obj else str(dim_id)
    return {
        "CASE_ID": item['id'],
        "CASE_NAME": item['name'],
        "DIMENSION_ID": dim_id,
        "DIMENSION_NAME": dim_name,
        "DIMENSION_DISPLAY_NAME": dim_name,
        "WEIGHT": dim_obj.get('weight') if dim_obj else 50,
        "THRESHOLD": 80,
    }


def build_case_tag_row(item, tag_item):
    return {
        "CASE_ID": item['id'],
        "CASE_NAME": item['name'],
        "TAG_ID": tag_item.get("tag_id") or "",
        "TAG_NAME": tag_item.get("tag_name") or "",
    }


def format_cell_value(val):
    if val is None or (hasattr(pd, "isna") and pd.isna(val)):
        return None
    return val


def build_export_filename(format_type):
    return (f"testcases_export_"
            f"{datetime.now().strftime('%Y%m%d_%H%M%S')}.{format_type}")


def manifest_audio_entry(entry):
    item = {key: entry.get(key) for key in AUDIO_MANIFEST_KEYS}
    item['audio_type'] = (str(entry.get('audio_type') or '').strip()
                          or DEFAULT_AUDIO_TYPE)
    if entry.get('source_md5'):
        item['source_md5'] = entry['source_md5']
    return item


def normalize_source_md5(record):
    if not isinstance(record, dict):
        return None
    value = str(record.get('md5') or '').strip().lower()
    if re.fullmatch(r'[0-9a-f]{32}', value):
        return value
    return None


def audio_relative_path(file_path, name, ext):
    raw = str(file_path or '').replace('\\', '/')
    rel = ''
    for prefix in (f'{AUDIOS_DIR}/', 'oss://audios/', 'local://audios/'):
        if raw.startswith(prefix):
            rel = raw[len(prefix):]
            break
    if not rel:
        return ''
    parts = [p for p in os.path.dirname(rel).split('/')
             if p and p not in ('.', '..')]
    base = os.path.basename(str(name or '').replace('\\', '/')).strip()
    if not parts or not base:
        return ''
    if not os.path.splitext(base)[1]:
        base = f'{base}.{ext}'
    return '/'.join(parts + [base])


def resolve_audio_extension(record):
    pattern = re.compile(r'^[a-z0-9]{1,10}$')
    fmt = str(record.get('format') or '').strip().lstrip('.').lower()
    if pattern.match(fmt):
        return fmt
    file_path = str(record.get('file_path') or '').split('?', 1)[0]
    ext = os.path.splitext(file_path)[1].lstrip('.').lower()
    if pattern.match(ext):
        return ext
    return 'bin'


def extract_dim_ids_from_list(dim_list):
    d_ids = []
    for item in dim_list:
        d_id = item.get('id') if isinstance(item, dict) else item
        if d_id:
            d_ids.append(d_id)
    return d_ids


def get_dimension_ids(dim_list):
    ids = []
    if not dim_list:
        return ids
    for item in dim_list:
        d_id = None
        if isinstance(item, dict):
            d_id = item.get('id') or item.get('dimension_id') or item.get('dimensionId')
        else:
            d_id = item
        if d_id is None:
            continue
        try:
            ids.append(int(d_id))
        except Exception:
            continue
    return ids


def format_audio_details(audios):
    audio_details = []
    sorted_audios = sorted(audios, key=lambda x: x.get('play_order', 0))
    for i, audio_item in enumerate(sorted_audios):
        order = i + 1
        a_name = audio_item.get('audio_name', '未知音频')
        a_spl = audio_item.get('spl', '-')
        a_device = audio_item.get('playback_device_name', '-')
        audio_details.append(f"[{order}] {a_name}({a_spl}dB, 设备:{a_device})")
    return audio_details


def case_audio_name_map(tc):
    names = {}
    for audio in tc.get('audios') or []:
        if not isinstance(audio, dict):
            continue
        audio_id = common.normalize_optional_int(audio.get('audio_id'))
        name = audio.get('audio_name')
        if audio_id is not None and name:
            names[audio_id] = name
    return names


def resolve_audio_name(audio_id, fallback_name, name_map=None):
    audio_name = fallback_name or "未知音频"
    resolved = (name_map or {}).get(common.normalize_optional_int(audio_id))
    if resolved:
        audio_name = resolved
    return audio_name
