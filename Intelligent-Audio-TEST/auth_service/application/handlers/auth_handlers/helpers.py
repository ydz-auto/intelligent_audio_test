# -*- coding: utf-8 -*-
"""认证命令/查询处理的纯校验辅助（从 auth_handlers.py 拆出，行为不变）。"""
from __future__ import annotations

from typing import Optional

from auth_service.config.config import Config
from auth_service.domain.exceptions import AuthDomainError
from shared.models.common_enums import AuthErrorCode

ADMIN_PASSWORD_ERR_OUT_OF_RANGE = '密码长度需为 {min_len}–{max_len} 位'


def _raise_if(condition: bool, message: str, error_code: AuthErrorCode) -> None:
    if condition:
        raise AuthDomainError(message, error_code)


def _validate_admin_password(password: Optional[str]) -> None:
    if not password:
        return
    min_len = int(Config.USER_ADMIN_PASSWORD_MIN_LENGTH)
    max_len = int(Config.PASSWORD_MAX_LENGTH)
    _raise_if(
        not (min_len <= len(password) <= max_len),
        ADMIN_PASSWORD_ERR_OUT_OF_RANGE.format(min_len=min_len, max_len=max_len),
        AuthErrorCode.INVALID_PARAMS,
    )
