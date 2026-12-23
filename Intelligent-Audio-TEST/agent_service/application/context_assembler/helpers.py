# -*- coding: utf-8 -*-
"""上下文组装的纯函数与备忘 schema 常量（从 context_assembler.py 拆出，行为不变）。"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from agent_service.domain.enums import LlmMessageRole
from agent_service.domain.services.token_estimator import estimate_message_tokens

# L3 备忘的固定 schema（§8.2）；模型必须按这些键输出
MEMO_KEYS = (
    'goal', 'constraints', 'facts', 'decisions', 'artifacts',
    'open_questions', 'next_steps',
)

# 备忘 / 摘要消息的标题前缀（同时用于调试识别）
MEMO_PREFIX = '[上下文备忘 L3]'
L1_PREFIX = '[L1 摘要]'

_PK_MAX_LEN = 36
_ARTIFACT_ID_PREFIX = 'art-'
_SNAPSHOT_ID_PREFIX = 'snap-'


MEMO_KEYS = (
    'goal', 'constraints', 'facts', 'decisions', 'artifacts',
    'open_questions', 'next_steps',
)


MEMO_PREFIX = '[上下文备忘 L3]'


L1_PREFIX = '[L1 摘要]'


def _args_hash(arguments: Optional[Dict[str, Any]]) -> str:
    canonical = json.dumps(arguments or {}, sort_keys=True,
                           ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()


def _dedupe_ids(ids: Iterable[str]) -> List[str]:
    seen: set = set()
    ordered: List[str] = []
    for item in ids:
        if item and item not in seen:
            seen.add(item)
            ordered.append(item)
    return ordered


def _drop_orphan_tool_messages(
        messages: Sequence[ContextMessage]) -> List[ContextMessage]:
    """丢弃没有所属 assistant tool_calls 的 tool 消息（隐藏消息后的收尾）。"""
    call_ids = {
        call.get('id')
        for message in messages
        if message.role == LlmMessageRole.ASSISTANT.value
        for call in message.tool_calls
    }
    return [
        message for message in messages
        if message.role != LlmMessageRole.TOOL.value
        or not message.tool_call_id or message.tool_call_id in call_ids
    ]


def _clip_text(text: str, max_tokens: int) -> str:
    """按估算 token 数裁剪文本（摘要输入预算用，不需要精确）。"""
    if max_tokens <= 0:
        return ''
    tokens = estimate_message_tokens(text)
    if tokens <= max_tokens:
        return text
    keep = max(1, int(len(text) * max_tokens / tokens))
    return text[:keep]


def _memo_input_payload(old: Sequence['ContextMessage'], previous_memo: str,
                        *, max_tokens: int, max_chars: int
                        ) -> List[Dict[str, Any]]:
    """构造 L3 摘要输入：先裁剪到摘要模型可接收的大小。

    规则：上一版备忘始终保留（压缩必须可累加）；旧消息从**最新**往前装，
    装不下的整条省略，并在首部标注省略条数，避免「摘要请求本身超窗」。
    """
    budget = max(1, int(max_tokens))
    used = 0
    entries: List[Dict[str, Any]] = []
    if previous_memo:
        content = _clip_text(previous_memo, budget // 2)
        used += estimate_message_tokens(content)
        entries.append({'message_id': 'system:memo', 'role': 'system',
                        'tool': None, 'content': content})
    kept: List[Dict[str, Any]] = []
    omitted = 0
    for message in reversed(list(old)):
        content = (message.content or '')[:max(1, max_chars)]
        cost = estimate_message_tokens(content)
        if kept and used + cost > budget:
            omitted += 1
            continue
        used += cost
        kept.append({'message_id': message.message_id, 'role': message.role,
                     'tool': message.tool, 'content': content})
    kept.reverse()
    if omitted:
        entries.append({
            'message_id': 'system:omitted', 'role': 'system', 'tool': None,
            'content': (f'{L1_PREFIX} 更早 {omitted} 条消息超出摘要输入预算，'
                        f'未纳入本次摘要；已有备忘中的事实仍然有效。')})
    return entries + kept


def _first_block(content: str, limit: int) -> str:
    text = ' '.join(content.split())
    if len(text) <= limit:
        return text
    return text[:max(0, limit)] + '…'


def _key_fields(content: str, limit: int) -> List[str]:
    """提取「关键字段」：JSON 的标量键值（含一层嵌套），最多 ``limit`` 个。"""
    try:
        data = json.loads(content)
    except (TypeError, ValueError):
        return []
    fields: List[str] = []

    def add(prefix: str, value: Any) -> None:
        if len(fields) >= limit:
            return
        if isinstance(value, (str, int, float, bool)) or value is None:
            fields.append(f'{prefix}={_short_value(value)}')

    if isinstance(data, dict):
        for key, value in data.items():
            if isinstance(value, dict):
                for sub_key, sub_value in value.items():
                    add(f'{key}.{sub_key}', sub_value)
            else:
                add(str(key), value)
    elif isinstance(data, list):
        for index, value in enumerate(data[:limit]):
            add(f'[{index}]', value)
    return fields[:limit]


def _short_value(value: Any, limit: int = 80) -> str:
    text = json.dumps(value, ensure_ascii=False) \
        if not isinstance(value, str) else value
    text = ' '.join(text.split())
    return text if len(text) <= limit else text[:limit] + '…'


def _normalize_memo(raw: Optional[Dict[str, Any]]
                    ) -> Optional[Dict[str, Any]]:
    """校验 / 归一 L3 备忘固定 schema；结构不符视为失败（回退 L1）。"""
    if not isinstance(raw, dict):
        return None
    memo: Dict[str, Any] = {}
    for key in MEMO_KEYS:
        default: Any = '' if key == 'goal' else []
        value = raw.get(key, default)
        if key == 'goal':
            if not isinstance(value, str):
                return None
        elif not isinstance(value, list):
            return None
        memo[key] = value
    # 事实必须带来源 ID（§8.2 / §8.4）
    facts: List[Dict[str, Any]] = []
    for item in memo['facts']:
        if not isinstance(item, dict):
            return None
        if 'fact' not in item and 'value' not in item:
            return None
        source = item.get('source_id')
        if not source:
            return None
        facts.append({
            'fact': str(item.get('fact') or item.get('value')),
            'value': item.get('value'),
            'source_id': source,
        })
    memo['facts'] = facts
    return memo


def _split_memo(content: str) -> Tuple[str, str]:
    """把系统提示拆成「基础部分」与「L3 备忘块」。"""
    index = (content or '').find(MEMO_PREFIX)
    if index < 0:
        return content or '', ''
    return content[:index].rstrip('\n'), content[index:]


def _safe_name(value: str) -> str:
    keep = '-_.'
    return ''.join(ch if ch.isalnum() or ch in keep else '_'
                   for ch in (value or 'artifact'))[:120]


_PK_MAX_LEN = 36


_ARTIFACT_ID_PREFIX = 'art-'


_SNAPSHOT_ID_PREFIX = 'snap-'


def _artifact_id(run_id: str, message_id: str) -> str:
    """产物主键：同一 (run, message) 恒等（重启后据此去重），总长 ≤36。"""
    digest = hashlib.sha1(f'{run_id}:{message_id}'.encode('utf-8')).hexdigest()
    keep = _PK_MAX_LEN - len(_ARTIFACT_ID_PREFIX)
    return _ARTIFACT_ID_PREFIX + digest[:keep]


def _snapshot_id(run_id: str, version: int) -> str:
    """快照主键：同一 (run, version) 恒等，总长 ≤36。"""
    digest = hashlib.sha1(f'{run_id}:{version}'.encode('utf-8')).hexdigest()
    keep = _PK_MAX_LEN - len(_SNAPSHOT_ID_PREFIX)
    return _SNAPSHOT_ID_PREFIX + digest[:keep]
