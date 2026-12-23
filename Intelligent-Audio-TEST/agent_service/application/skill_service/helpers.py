# -*- coding: utf-8 -*-
"""Skill 服务的纯校验/解析辅助（从 skill_service.py 拆出，行为不变）。"""
from __future__ import annotations

import hashlib
import json
from datetime import date, datetime
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

import yaml

from agent_service.application.skill_guard import GuardIssue
from agent_service.application.skill_registry import SkillIssue
from agent_service.domain.enums import SkillIssueCode, SkillIssueSeverity
from agent_service.domain.exceptions import SkillImportInvalid
from agent_service.domain.model.skill import (
    FIELD_ALLOWED_TOOLS, FIELD_BUDGETS, FIELD_DESCRIPTION, FIELD_NAME,
    FIELD_PERMISSIONS, FIELD_VERSION, WILDCARD_PERMISSION, Skill, SkillMeta,
)
from shared.skill_package import PackageIssueCode


def _now() -> datetime:
    from shared.utils.time_utils import utcnow
    return utcnow()


def _text_list(value) -> Tuple[str, ...]:
    from agent_service.domain.services.skill_visibility import text_list
    return text_list(value)


def _budget_map(value) -> Dict[str, int]:
    from agent_service.domain.services.skill_visibility import budget_map
    return budget_map(value)


def _frontmatter_from_meta(meta: SkillMeta) -> Dict[str, Any]:
    frontmatter: Dict[str, Any] = {
        FIELD_NAME: meta.name, FIELD_DESCRIPTION: meta.description}
    if meta.version:
        frontmatter[FIELD_VERSION] = meta.version
    if meta.owner:
        frontmatter['owner'] = meta.owner
    if meta.allowed_tools:
        frontmatter[FIELD_ALLOWED_TOOLS] = list(meta.allowed_tools)
    if meta.permissions:
        frontmatter[FIELD_PERMISSIONS] = list(meta.permissions)
    if meta.budgets:
        frontmatter[FIELD_BUDGETS] = dict(meta.budgets)
    return frontmatter


def _parse_skill_md(raw: str) -> Tuple[Dict[str, Any], str]:
    from shared.skill_package import split_frontmatter
    frontmatter_text, body = split_frontmatter(raw)
    if frontmatter_text is None:
        raise SkillImportInvalid(
            f'SKILL.md 缺少 --- frontmatter',
            issues=[SkillIssue(code=SkillIssueCode.INVALID_FRONTMATTER,
                               severity=SkillIssueSeverity.ERROR,
                               skill='', path='', field='frontmatter',
                               message='SKILL.md 缺少 --- frontmatter')])
    try:
        data = yaml.safe_load(frontmatter_text) or {}
    except yaml.YAMLError as exc:
        raise SkillImportInvalid(
            f'frontmatter YAML 解析失败：{exc}',
            issues=[SkillIssue(code=SkillIssueCode.INVALID_FRONTMATTER,
                               severity=SkillIssueSeverity.ERROR,
                               skill='', path='', field='frontmatter',
                               message=f'frontmatter YAML 解析失败：{exc}')])
    if not isinstance(data, Mapping):
        raise SkillImportInvalid(
            'frontmatter 必须是映射（key: value）',
            issues=[SkillIssue(code=SkillIssueCode.INVALID_FRONTMATTER,
                               severity=SkillIssueSeverity.ERROR,
                               skill='', path='', field='frontmatter',
                               message='frontmatter 必须是映射')])
    return _normalize_frontmatter(dict(data)), body


def _normalize_frontmatter(value, *, path: str = ''):
    """frontmatter 标量归一为 JSON 可序列化值（返工 P3：YAML 日期）。

    ``yaml.safe_load`` 会把 ``released: 2026-11-14`` 解析成 ``datetime.date``，
    原样进 ``content_hash`` 的 ``json.dumps`` 与 JSONB 落库都会 500。这里统一
    转 ISO 字符串；其他非 JSON 标量（``!!binary`` 的 bytes、``!!set`` 等）
    按 ``INVALID_FRONTMATTER`` 拒绝，不让一个字段把导入打成 500。
    """
    if isinstance(value, Mapping):
        return {
            str(key): _normalize_frontmatter(
                item, path=f'{path}.{key}' if path else str(key))
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_normalize_frontmatter(item, path=f'{path}[{index}]')
                for index, item in enumerate(value)]
    if isinstance(value, datetime):
        # datetime 是 date 的子类，先判 datetime 保留时间部分
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise SkillImportInvalid(
        f'frontmatter 字段 {path or "(root)"} 不是合法的 JSON 标量：'
        f'{type(value).__name__}',
        issues=[SkillIssue(
            code=SkillIssueCode.INVALID_FRONTMATTER,
            severity=SkillIssueSeverity.ERROR, skill='', path='',
            field=f'frontmatter.{path}' if path else 'frontmatter',
            message=(f'frontmatter 字段 {path or "(root)"} 的类型 '
                     f'{type(value).__name__} 不受支持（只允许字符串 / 数字 / '
                     '布尔 / 列表 / 映射）'))])


def normalize_body(text: str) -> str:
    """正文归一：去掉尾随换行，保证「导出 → 重新导入」内容指纹一致。"""
    return (text or '').rstrip('\n')


def content_hash(meta: SkillMeta, frontmatter: Mapping[str, Any],
                 body: str) -> str:
    """版本内容指纹（frontmatter + 正文，规范化 JSON 后 sha256）。"""
    payload = json.dumps(
        {'frontmatter': dict(frontmatter or {}), 'body': body or ''},
        sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


def _guard_issue_to_skill(issue: GuardIssue, skill_name: str) -> SkillIssue:
    return SkillIssue(code=issue.code, severity=issue.severity,
                      skill=skill_name, path='', message=issue.message,
                      field=issue.field)


def _package_code(code: PackageIssueCode) -> SkillIssueCode:
    try:
        return SkillIssueCode(code.value)
    except ValueError:
        return SkillIssueCode.INVALID_PATH


def _is_text(payload: bytes) -> bool:
    return b'\x00' not in payload


def _text_resources(resources: Optional[Mapping[str, bytes]]
                    ) -> Dict[str, str]:
    """可解码为 UTF-8 的资源（二进制资源由 ``check_structure`` 兜底）。"""
    texts: Dict[str, str] = {}
    for path, payload in (resources or {}).items():
        try:
            texts[path] = payload.decode('utf-8')
        except UnicodeDecodeError:
            continue
    return texts


def _iter_frontmatter_texts(frontmatter: Mapping[str, Any],
                            *, skip: Iterable[str] = ()
                            ) -> List[Tuple[str, str]]:
    """frontmatter 里的自由文本值（逐项做凭证 / 内网 / 二进制检测）。

    键名只用于报错定位；``skip`` 跳过已单独判定的顶层键（``description``
    由调用方以 ``description`` 字段名单独校验，避免一处命中报两次）。
    """
    skipped = set(skip)
    found: List[Tuple[str, str]] = []

    def walk(node, prefix: str) -> None:
        if isinstance(node, Mapping):
            for key, value in node.items():
                if not prefix and str(key) in skipped:
                    continue
                walk(value, f'{prefix}.{key}' if prefix else str(key))
        elif isinstance(node, (list, tuple)):
            for index, value in enumerate(node):
                walk(value, f'{prefix}[{index}]')
        elif isinstance(node, str) and node:
            found.append((f'frontmatter.{prefix}', node))

    walk(frontmatter or {}, '')
    return found


def _granted(skill: Skill, granted: set) -> bool:
    required = skill.meta.permissions
    if not required:
        return True
    if WILDCARD_PERMISSION in granted:
        return True
    return bool(granted & set(required))
