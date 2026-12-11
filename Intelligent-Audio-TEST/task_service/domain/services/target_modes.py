# -*- coding: utf-8 -*-
"""逐目标执行模式（Task.config.target_modes）更新校验。

与创建侧契约一致（api_gateway.schemas.task.TargetModeItem）：
``{target_type, target_id, mode}``，target_type ∈ TargetType，
mode ∈ ExecutionMode；列表顺序即串行链顺序。

引擎（task_dispatch._row_target_key / _mode_from_modes）按
``(target_type, str(target_id))`` 读取模式，本模块用同一口径校验，
保证「改配置」与「派发读配置」不会出现键不一致。
"""
from typing import Dict, Iterable, List, Tuple

from shared.models.common_enums import ExecutionMode, TargetType

_TARGET_TYPES = tuple(item.value for item in TargetType)
_EXECUTION_MODES = tuple(item.value for item in ExecutionMode)


class TargetModesValidationError(ValueError):
    """target_modes 不满足契约（应用层转 400）。"""


def normalize_target_modes(raw) -> List[Dict]:
    """校验并归一化 target_modes；None/空数组 = 全目标并行（清空配置）。

    Returns:
        [{'target_type': str, 'target_id': int, 'mode': str}, ...]（保持入参顺序）
    """
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise TargetModesValidationError('target_modes 必须是数组')

    items: List[Dict] = []
    for index, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            raise TargetModesValidationError(f'第 {index} 项 target_modes 必须是对象')
        target_type = item.get('target_type')
        mode = item.get('mode') or ExecutionMode.PARALLEL.value
        if target_type not in _TARGET_TYPES:
            raise TargetModesValidationError(
                f'第 {index} 项 target_type 非法: {target_type}；合法值: {list(_TARGET_TYPES)}')
        if mode not in _EXECUTION_MODES:
            raise TargetModesValidationError(
                f'第 {index} 项 mode 非法: {mode}；合法值: {list(_EXECUTION_MODES)}')
        try:
            target_id = int(item.get('target_id'))
        except (TypeError, ValueError):
            raise TargetModesValidationError(
                f'第 {index} 项 target_id 非法: {item.get("target_id")}')
        items.append({
            'target_type': target_type,
            'target_id': target_id,
            'mode': mode,
        })
    return items


def validate_target_modes_coverage(items: Iterable[Dict],
                                   target_keys: Iterable[Tuple[str, str]]) -> None:
    """target_modes 必须恰好覆盖任务全部执行目标一次。

    Args:
        items: normalize_target_modes 的输出
        target_keys: 任务未移除 TaskCase 行的目标键 (target_type, str(target_id))

    Raises:
        TargetModesValidationError: 缺失/多余/重复时，消息列出全部问题。
    """
    selected = {(str(target_type), str(target_id))
                for target_type, target_id in target_keys}

    seen = set()
    extra, duplicate = [], []
    for item in items:
        key = (item['target_type'], str(item['target_id']))
        if key not in selected:
            extra.append(key)
        elif key in seen:
            duplicate.append(key)
        seen.add(key)
    missing = [key for key in selected if key not in seen]

    if missing or extra or duplicate:
        problems = []
        if missing:
            problems.append(f"缺失: {'、'.join(f'{t} {i}' for t, i in sorted(missing))}")
        if extra:
            problems.append(f"多余: {'、'.join(f'{t} {i}' for t, i in extra)}")
        if duplicate:
            problems.append(f"重复: {'、'.join(f'{t} {i}' for t, i in duplicate)}")
        raise TargetModesValidationError(
            f"target_modes 必须恰好覆盖任务全部执行目标一次（{'; '.join(problems)}）")


def apply_target_modes(config: Dict, items: List[Dict]) -> Dict:
    """把归一化后的 target_modes 写回任务 config（空数组 = 移除配置，全并行）。"""
    updated = dict(config or {})
    if items:
        updated['target_modes'] = items
    else:
        updated.pop('target_modes', None)
    return updated
