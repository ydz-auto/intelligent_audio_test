# -*- coding: utf-8 -*-
"""RunOrchestrator 的纯函数辅助（从 run_orchestrator.py 拆出，行为不变）。

只做入参 → 结果的纯计算，不持有 run / repository / transport 状态。
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Optional, Sequence, Tuple

from agent_service.domain.enums import SandboxTier
from shared.agent_tools.intent_tools import ALWAYS_AVAILABLE_TOOLS


def parse_memo(text: str) -> Optional[Dict]:
    """解析 L3 备忘 JSON；非 JSON / 结构不符返回 None（调用方回退 L1）。"""
    raw = (text or '').strip()
    if not raw:
        return None
    if raw.startswith('```'):
        raw = raw.strip('`')
        if raw.lower().startswith('json'):
            raw = raw[4:]
        raw = raw.strip()
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        start, end = raw.find('{'), raw.rfind('}')
        if start < 0 or end <= start:
            return None
        try:
            data = json.loads(raw[start:end + 1])
        except (TypeError, ValueError):
            return None
    return data if isinstance(data, dict) else None


def has_permission(granted: Sequence[str],
                   required: Sequence[str]) -> bool:
    """权限 OR 语义；``*`` 通配；required 为空表示仅需登录。"""
    if not required:
        return True
    perms = set(granted or ())
    if '*' in perms:
        return True
    return bool(perms & set(required))


def interval_union_seconds(
        intervals: Sequence[Tuple[float, float]]) -> float:
    """区间并集总时长（秒）：重叠的等待只算一次（§9.4.1 第 11 条）。"""
    if not intervals:
        return 0.0
    ordered = sorted(intervals)
    total = 0.0
    start, end = ordered[0]
    for next_start, next_end in ordered[1:]:
        if next_start <= end:
            end = max(end, next_end)
            continue
        total += max(0.0, end - start)
        start, end = next_start, next_end
    total += max(0.0, end - start)
    return total


def as_sandbox_tier(value) -> Optional[SandboxTier]:
    """把 descriptor 的沙箱层级收敛成枚举；未知取值返回 ``None``。"""
    if isinstance(value, SandboxTier):
        return value
    try:
        return SandboxTier(str(value))
    except ValueError:
        return None


def scope_denial(name: str, descriptor: Any,
                 allowed_tools: Optional[frozenset],
                 allow_discovered: bool) -> Optional[tuple]:
    """执行期工具范围校验（§6.3）。"""
    if name in ALWAYS_AVAILABLE_TOOLS:
        return None
    if descriptor is not None:
        if allowed_tools is not None and name not in allowed_tools:
            return ('SKILL_TOOL_DENIED',
                    f'工具 {name} 未对当前激活 Skill 开放，请改用声明过的工具。',
                    'deny')
        return None
    if not allow_discovered:
        return ('SKILL_TOOL_DENIED',
                '当前激活 Skill 未声明 tool_search，长尾工具未开放。', 'deny')
    return None


def proposal_message(approvals: Sequence[Any]) -> str:
    total = len(approvals)
    base = '已生成待审批提案（未执行、无副作用）；批准后才会执行。'
    if total <= 1:
        return base
    return (f'已生成待审批提案（未执行、无副作用）：本批 {total} 张单，'
            '全部批准后才会一次性执行（任一张拒绝或过期则整批不执行）。')


def batch_object_label(batch: Sequence[Any], statuses: set) -> str:
    """回灌文案里的「被拒 / 过期对象」摘要（§9.4.1：带被拒对象）。"""
    ids: List[Any] = []
    kinds = set()
    hit = 0
    for item in batch:
        if item.status not in statuses:
            continue
        hit += 1
        ref = item.object_ref or {}
        if ref.get('kind'):
            kinds.add(str(ref['kind']))
        ids.extend(list(ref.get('ids') or []))
    parts = [f'本批 {len(batch)} 张审批单，{hit} 张已结算。']
    if ids:
        sample = '、'.join(str(value) for value in ids[:10])
        suffix = '…' if len(ids) > 10 else ''
        kind = ' / '.join(sorted(kinds)) or '对象'
        parts.append(f'涉及对象 {kind} 共 {len(ids)} 个（{sample}{suffix}）。')
    return ''.join(parts)


def approval_audit(approvals: Sequence[Any], *,
                   statuses: Optional[set] = None) -> Dict[str, Any]:
    """审计用审批事实（整批）：谁批准 / 何时 / 哪些单（§9.4.1 拆单）。"""
    items = [item for item in approvals
             if statuses is None or item.status in statuses]
    if not items:
        items = list(approvals)
    first = items[0]
    decided = [item.decided_at for item in items if item.decided_at]
    actors = {item.decided_by for item in items
              if item.decided_by is not None}
    return {
        'approval_id': first.id,
        'approval_ids': [item.id for item in items],
        'batch_id': first.batch_id,
        'batch_index': first.batch_index,
        'batch_total': first.batch_total,
        # 同一批通常同一审批人；跨人时如实回列表，不挑一个冒充
        'decided_by': (next(iter(actors)) if len(actors) == 1
                       else sorted(actors) or None),
        'decided_at': (max(decided).isoformat() if decided else None),
    }


def result_from_record(record: Any):
    from agent_service.domain.model.entities import ToolResult
    stored = record.result or {}
    return ToolResult(
        tool_call_id=record.tool_call_id, tool=record.tool,
        ok=bool(stored.get('ok')),
        content=str(stored.get('content') or ''),
        error_code=stored.get('error_code'),
    )


def idempotency_key(run_id: str, step_id: str, call: Any,
                    args_hash: str) -> str:
    """幂等键口径（§9.2 演进裁定：并入 tool_call_id，见模型列注释）。"""
    return (f'{run_id}:{step_id}:{call.tool_call_id}:'
            f'{call.name}:{args_hash}')[:255]


def args_hash(arguments: Dict) -> str:
    canonical = json.dumps(arguments or {}, sort_keys=True,
                           ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()


def sandbox_detail_from_record(record: Any) -> str:
    """从落库的 tool_result 还原人读的失败详情（与首次收口文案对齐）。"""
    stored = record.result or {}
    try:
        payload = json.loads(str(stored.get('content') or '{}'))
    except (TypeError, ValueError):
        payload = None
    if isinstance(payload, dict):
        detail = payload.get('detail')
        if detail:
            return str(detail)
    return record.error or str(stored.get('content') or '')
