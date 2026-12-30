# -*- coding: utf-8 -*-
"""上传相对路径安全校验（SEC-08）。

- 拒绝绝对路径、盘符、UNC、`..` 穿越、NUL；
- 统一反斜杠为 `/` 并归一空段/`.`；
- resolve_path_within：在给定根目录内解析路径，含符号链接真实路径校验。
"""
from __future__ import annotations

import os
import re

_DRIVE_RE = re.compile(r'^[A-Za-z]:')


class UnsafePathError(ValueError):
    """相对路径不合法或越出存储根目录。"""


def validate_relative_path(value, *, max_length: int = 1024) -> str:
    """校验并归一 relative_path；空值返回空串；非法抛 UnsafePathError。"""
    if value is None:
        return ''
    if not isinstance(value, str):
        raise UnsafePathError('relative_path 必须为字符串')
    if '\x00' in value:
        raise UnsafePathError('relative_path 包含非法字符')
    text = value.strip()
    if not text:
        return ''
    if len(text) > max_length:
        raise UnsafePathError('relative_path 过长')
    text = text.replace('\\', '/')
    if text.startswith('/'):
        raise UnsafePathError('relative_path 不允许绝对路径')
    if _DRIVE_RE.match(text):
        raise UnsafePathError('relative_path 不允许盘符路径')
    parts = []
    for part in text.split('/'):
        if part in ('', '.'):
            continue
        if part == '..':
            raise UnsafePathError('relative_path 不允许包含 .. 路径穿越')
        # Windows 保留/非法文件名字符防御（冒号含 ADS）
        if ':' in part:
            raise UnsafePathError('relative_path 包含非法字符')
        parts.append(part)
    if not parts:
        raise UnsafePathError('relative_path 不合法')
    return '/'.join(parts)


def resolve_path_within(base_dir: str, relative_path: str) -> str:
    """把 relative_path 解析到 base_dir 内；越出（含符号链接）抛 UnsafePathError。"""
    rel = validate_relative_path(relative_path)
    if not rel:
        raise UnsafePathError('relative_path 不能为空')
    base = os.path.realpath(base_dir)
    candidate = os.path.normpath(os.path.join(base, *rel.split('/')))
    if candidate != base and not candidate.startswith(base + os.sep):
        raise UnsafePathError('路径越出存储根目录')
    # 符号链接/目录联接检查：解析真实路径后仍须落在根内
    real = os.path.realpath(candidate)
    if real != base and not real.startswith(base + os.sep):
        raise UnsafePathError('路径经符号链接越出存储根目录')
    return candidate
