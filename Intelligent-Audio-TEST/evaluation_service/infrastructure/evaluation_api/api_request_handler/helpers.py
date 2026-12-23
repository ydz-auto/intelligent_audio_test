# -*- coding: utf-8 -*-
"""评估 API 请求处理的纯/静态辅助（从 api_request_handler.py 拆出，行为不变）。"""
from __future__ import annotations

import logging
import os

import requests

from shared.infrastructure.storage import storage as _default_storage
from shared.models.common_enums import EvalErrorKind

logger = logging.getLogger(__name__)


def connection_error(message):
    return {'__error__': message, '__error_kind__': EvalErrorKind.CONNECTION.value}


def timeout_error(message):
    return {'__error__': message, '__error_kind__': EvalErrorKind.TIMEOUT.value}


def classify_request_exception(exc):
    if isinstance(exc, requests.exceptions.ConnectTimeout):
        return EvalErrorKind.CONNECTION.value
    if isinstance(exc, requests.exceptions.ConnectionError):
        return EvalErrorKind.CONNECTION.value
    if isinstance(exc, requests.exceptions.Timeout):
        return EvalErrorKind.TIMEOUT.value
    return None


def is_file_value(value, is_audio_field=False, *, storage=None):
    storage = storage if storage is not None else _default_storage
    if not isinstance(value, str) or not value:
        return False
    if value.startswith('data:') and ',' in value:
        return True
    if len(value) >= 4096:
        return False
    if os.path.isabs(value):
        return os.path.exists(value)
    if value.startswith(('oss://', 'http://', 'https://')):
        return is_audio_field
    try:
        path = value if value.startswith(('oss://', 'local://')) else storage.build_path('audios', value)
        return storage.exists(path)
    except Exception:
        return False


def resolve_relative_path(value, *, storage=None):
    storage = storage if storage is not None else _default_storage
    norm = value.replace('\\', os.sep).replace('/', os.sep)
    if os.path.exists(norm):
        return os.path.abspath(norm), False
    try:
        path = value if value.startswith(('oss://', 'local://')) else storage.build_path('audios', value)
        return storage.load_file(path), True
    except Exception:
        logger.warning("存储路径 %r 下载失败，音频值降级原值透传（eval_server 兜底）",
                       value, exc_info=True)
        return None, False


def poll_request_timeout():
    try:
        from shared.infrastructure.config import get_settings
        return int(getattr(get_settings(), 'eval_poll_request_timeout', 120) or 120)
    except Exception:
        return 120
