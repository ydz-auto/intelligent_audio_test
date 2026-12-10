# -*- coding: utf-8 -*-
"""任务级 LLM 分析策略解析（Task.config.analysis）。

配置形状（落在既有 Task.config JSON 列，无需迁移）::

    "analysis": {
      "enabled": true,
      "items": {"case_execution": true, "case_evaluation": false, "task_summary": true},
      "only_abnormal_cases": true
    }

写侧（task_service 创建/更新）与读侧（analysis_service 消费事件）共用本模块，
保证「配置非法直接拒绝、读侧不猜」。未提供配置 = 关闭（兼容历史任务）。
"""
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, Mapping, Optional

from shared.constants.analysis import AnalysisItem

#: Task.config 中的键名
CONFIG_KEY = 'analysis'
KEY_ENABLED = 'enabled'
KEY_ITEMS = 'items'
KEY_ONLY_ABNORMAL = 'only_abnormal_cases'

#: 未显式配置时是否只分析异常用例（控成本默认开）
DEFAULT_ONLY_ABNORMAL = True

_ALLOWED_KEYS = frozenset({KEY_ENABLED, KEY_ITEMS, KEY_ONLY_ABNORMAL})


class AnalysisConfigError(ValueError):
    """任务分析配置非法（未知键 / 类型错误 / 开启但无分析项）。"""


@dataclass(frozen=True)
class AnalysisSelection:
    """一个任务实际生效的分析选择。"""

    enabled: bool = False
    items: FrozenSet[AnalysisItem] = frozenset()
    only_abnormal_cases: bool = DEFAULT_ONLY_ABNORMAL

    def wants(self, item: AnalysisItem) -> bool:
        return self.enabled and item in self.items


def parse_analysis_config(raw: Optional[Mapping[str, Any]]) -> AnalysisSelection:
    """严格解析 Task.config.analysis。

    - 缺省 / None / 空 dict → 关闭；
    - 未知键、非 bool 值、开启但没有任何分析项 → 抛 AnalysisConfigError。
    """
    if raw is None:
        return AnalysisSelection()
    if not isinstance(raw, Mapping):
        raise AnalysisConfigError('analysis 必须是对象')
    if not raw:
        return AnalysisSelection()

    unknown = set(raw) - _ALLOWED_KEYS
    if unknown:
        raise AnalysisConfigError(
            'analysis 存在未知键：' + '、'.join(sorted(str(k) for k in unknown)))

    enabled_raw = raw.get(KEY_ENABLED, False)
    if not isinstance(enabled_raw, bool):
        raise AnalysisConfigError('analysis.enabled 必须是布尔值')

    items_raw = raw.get(KEY_ITEMS) or {}
    if not isinstance(items_raw, Mapping):
        raise AnalysisConfigError('analysis.items 必须是对象')

    selected = set()
    for key, value in items_raw.items():
        try:
            item = AnalysisItem(str(key))
        except ValueError as exc:
            raise AnalysisConfigError(f'未知分析项：{key}') from exc
        if not isinstance(value, bool):
            raise AnalysisConfigError(f'analysis.items.{key} 必须是布尔值')
        if value:
            selected.add(item)

    only_abnormal = raw.get(KEY_ONLY_ABNORMAL, DEFAULT_ONLY_ABNORMAL)
    if not isinstance(only_abnormal, bool):
        raise AnalysisConfigError('analysis.only_abnormal_cases 必须是布尔值')

    if enabled_raw and not selected:
        raise AnalysisConfigError('analysis.enabled=true 但未选择任何分析项')

    return AnalysisSelection(
        enabled=enabled_raw,
        items=frozenset(selected) if enabled_raw else frozenset(),
        only_abnormal_cases=only_abnormal,
    )


def build_analysis_config(selection: AnalysisSelection) -> Dict[str, Any]:
    """把选择序列化回 Task.config.analysis（写侧使用，键序稳定）。"""
    return {
        KEY_ENABLED: bool(selection.enabled),
        KEY_ITEMS: {item.value: item in selection.items
                    for item in AnalysisItem},
        KEY_ONLY_ABNORMAL: bool(selection.only_abnormal_cases),
    }
