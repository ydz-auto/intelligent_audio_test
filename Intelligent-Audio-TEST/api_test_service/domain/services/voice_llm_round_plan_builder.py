# -*- coding: utf-8 -*-
"""voice_llm 轮次计划构建。

把用例里的 ``timing`` / ``is_reject`` / ``play_during_reply`` 映射为
``RoundExecutionPlan``；执行器不再自行解释这些字段。
"""
from __future__ import annotations

from api_test_service.domain.value_objects.round_execution_plan import (
    RoundExecutionPlan,
)


def _as_bool(value) -> bool:
    """布尔兼容解析（bool / int / 'true'|'1' 三形态）。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in ('true', '1', 'yes', 'y', '是')
    return False


def build_voice_llm_round_plan(round_config) -> RoundExecutionPlan:
    """根据单轮用例配置生成执行计划。

    逐轮参数可能平铺在 ``round_config``，也可能只在
    ``algorithm_params`` 列表里（``test_cases.algorithm_params`` 列经
    ``api_executor`` 合并后的形态均兼容）。
    """
    rd = round_config or {}
    params = {}
    for item in (rd.get('algorithm_params') or []):
        if isinstance(item, dict) and item.get('field_code'):
            params.setdefault(item['field_code'], item.get('field_value'))

    def _param(key, default=None):
        if rd.get(key) is not None:
            return rd.get(key)
        return params.get(key, default)

    timing = str(_param('timing') or '').strip().lower()
    is_reject = _as_bool(_param('is_reject'))
    play_during_reply = _as_bool(_param('play_during_reply')) or \
        timing in ('response', '回复过程中', 'during_response', 'replying')

    return RoundExecutionPlan(
        timing=timing,
        is_reject=is_reject,
        play_during_reply=play_during_reply,
        # timing=silence：等上一轮回复完再播；timing=response：上一轮回复中播
        wait_prev_reply=not play_during_reply,
        # 拒识轮不要求模型回复：沉默/停止由 reject_judge 判定
        expect_reply=not is_reject,
        # 一期仅表达计划意图；实际模式仍由传输对象按厂商方言归一化
        mode="interruption" if play_during_reply else "normal",
        # 模型未按 timing 预期开口：退化为普通轮继续播放本轮音频并等回复，
        # 保证每一轮输入都真实送给模型，不跳过本轮（是否打断达标由评估维度判定）
        on_ai_not_started="continue",
    )
