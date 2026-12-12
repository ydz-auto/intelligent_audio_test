# -*- coding: utf-8 -*-
"""平台 Skill 读取（分析提示词正文 + 算法 profile）。

与网关的 Skill 下载包同一读取口径：``shared.skill_package.read_skill_directory``，
不依赖 agent_service 的注册表/工具可见性逻辑。平台 Skill 无热更新，
本模块按 TTL 重新读文件。
"""
import hashlib
import logging
import os
import threading
import time
from dataclasses import dataclass
from typing import Dict, Iterable, List, Mapping, Tuple

import yaml

from shared.constants.analysis import DEFAULT_ALGORITHM_PROFILE
from shared.skill_package import read_skill_directory, split_frontmatter

logger = logging.getLogger(__name__)

_SKILL_FILE = 'SKILL.md'
_REFERENCES_DIR = 'references'


class SkillUnavailable(RuntimeError):
    """平台 Skill 缺失 / 无法解析 / 正文为空。"""


@dataclass(frozen=True)
class SkillBundle:
    name: str
    version: str
    content_hash: str
    body: str
    profiles: Mapping[str, str]
    # Skill frontmatter 声明的只读工具白名单（agent 模式的工具提示按此生成）
    allowed_tools: Tuple[str, ...] = ()


class SkillLoader:
    """按 skills/<name>/ 读取 SKILL.md 与 references/。"""

    def __init__(self, skills_root: str, ttl_seconds: float):
        self._root = skills_root
        self._ttl = max(0.0, float(ttl_seconds))
        self._lock = threading.Lock()
        self._cache: Dict[str, Tuple[float, SkillBundle]] = {}

    def get(self, skill_name: str) -> SkillBundle:
        now = time.monotonic()
        with self._lock:
            cached = self._cache.get(skill_name)
            if cached and now - cached[0] < self._ttl:
                return cached[1]
        bundle = self._load(skill_name)
        with self._lock:
            self._cache[skill_name] = (now, bundle)
        return bundle

    # ------------------------------------------------------------ internal

    def _load(self, skill_name: str) -> SkillBundle:
        directory = os.path.join(self._root, skill_name)
        try:
            package = read_skill_directory(directory)
        except Exception as exc:  # noqa: BLE001 - 统一转成可回报的不可用原因
            raise SkillUnavailable(f'平台 Skill 不可用：{skill_name}（{exc}）') from exc

        frontmatter_text, body = split_frontmatter(package.skill_md)
        body = (body or '').strip()
        if not body:
            raise SkillUnavailable(f'平台 Skill 正文为空：{skill_name}')

        meta = {}
        if frontmatter_text:
            try:
                meta = yaml.safe_load(frontmatter_text) or {}
            except yaml.YAMLError as exc:
                raise SkillUnavailable(
                    f'平台 Skill frontmatter 解析失败：{skill_name}（{exc}）') from exc
            if not isinstance(meta, dict):
                meta = {}

        profiles: Dict[str, str] = {}
        for path, content in (package.resources or {}).items():
            normalized = str(path).replace('\\', '/')
            if not normalized.startswith(f'{_REFERENCES_DIR}/'):
                continue
            if not normalized.endswith('.md'):
                continue
            name = os.path.splitext(os.path.basename(normalized))[0]
            try:
                profiles[name] = content.decode('utf-8')
            except UnicodeDecodeError:
                logger.warning('Skill reference 非 UTF-8，已跳过：%s/%s',
                               skill_name, normalized)

        return SkillBundle(
            name=str(meta.get('name') or skill_name),
            version=str(meta.get('version') or ''),
            content_hash=hashlib.sha256(
                package.skill_md.encode('utf-8')).hexdigest(),
            body=body,
            profiles=profiles,
            allowed_tools=_text_list(meta.get('allowed-tools')),
        )


def _text_list(value: object) -> Tuple[str, ...]:
    """frontmatter 的 allowed-tools：兼容列表与逗号分隔字符串。"""
    if isinstance(value, str):
        items = value.split(',')
    elif isinstance(value, (list, tuple)):
        items = value
    else:
        return ()
    result: List[str] = []
    for item in items:
        name = str(item or '').strip()
        if name and name not in result:
            result.append(name)
    return tuple(result)


def build_prompt(bundle: SkillBundle,
                 algorithm_types: Iterable[str]) -> Tuple[str, List[str]]:
    """拼装系统提示词：SKILL.md 正文 + 命中的算法 profile。

    Returns:
        (prompt, profile_refs)：profile_refs 为实际使用的文件名（不含扩展名），
        写入 analysis_records.profile_refs 便于追溯。
    """
    wanted: List[str] = []
    for name in algorithm_types:
        clean = (name or '').strip()
        if clean and clean not in wanted:
            wanted.append(clean)

    sections = [bundle.body]
    refs: List[str] = []
    for name in wanted:
        if name in bundle.profiles:
            refs.append(name)
            sections.append(f'## 算法 profile：{name}\n\n'
                            f'{bundle.profiles[name].strip()}')

    if not refs and DEFAULT_ALGORITHM_PROFILE in bundle.profiles:
        refs.append(DEFAULT_ALGORITHM_PROFILE)
        sections.append('## 算法 profile：_default\n\n'
                        f'{bundle.profiles[DEFAULT_ALGORITHM_PROFILE].strip()}')

    return '\n\n'.join(sections), refs
