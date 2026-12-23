# -*- coding: utf-8 -*-
"""API 执行器的纯参数合并辅助（从 api_executor.py 拆出，行为不变）。"""
from __future__ import annotations


def _param_items(params):
    """逐轮参数归一为 [{field_code, field_value}]（兼容扁平 dict / 扁平 list）。"""
    if isinstance(params, dict):
        return [{'field_code': k, 'field_value': v} for k, v in params.items()]
    items = []
    for item in (params or []):
        if not isinstance(item, dict):
            continue
        if item.get('field_code'):
            items.append({'field_code': item['field_code'],
                          'field_value': item.get('field_value')})
        else:
            items.extend({'field_code': k, 'field_value': v} for k, v in item.items())
    return items


def _round_num_key(value):
    try:
        return str(int(value))
    except (TypeError, ValueError):
        return str(value)


def merge_round_algorithm_params(case_config, raw_params):
    """把 test_cases.algorithm_params 列按轮合并进 config.rounds[]。

    用例编辑页把逐轮参数（is_reject / timing / is_interruption …）存在
    test_cases.algorithm_params 独立列（[{round_number, params:[{field_code,
    field_value}]}]），而执行链只读 config.rounds[].algorithm_params。此处按
    round_number 合并，并把字段平铺到轮次顶层（resolve_round_mode /
    _resolve_interrupt_cfg / 渲染服务按平铺键取值）。
    """
    cfg = dict(case_config or {})
    rounds = cfg.get('rounds')
    if not isinstance(rounds, list) or not rounds:
        return cfg

    by_round = {}
    if isinstance(raw_params, list):
        for idx, item in enumerate(raw_params):
            if not isinstance(item, dict):
                continue
            by_round[_round_num_key(item.get('round_number', idx + 1))] = \
                _param_items(item.get('params', item))
    elif isinstance(raw_params, dict):
        by_round['1'] = _param_items(raw_params)

    merged = []
    for idx, rd in enumerate(rounds):
        if not isinstance(rd, dict):
            merged.append(rd)
            continue
        rd = dict(rd)
        params = _param_items(rd.get('algorithm_params')) or \
            by_round.get(_round_num_key(rd.get('round_number', idx + 1)), [])
        if params:
            rd['algorithm_params'] = params
            for item in params:
                code = item.get('field_code')
                if code and rd.get(code) is None:
                    rd[code] = item.get('field_value')
        # timing 是用例口径的播放时机（拒识）：response=上一轮回复过程中播放
        timing = str(rd.get('timing') or '').strip().lower()
        if timing and rd.get('is_interruption') is None:
            rd['is_interruption'] = timing in ('response', '回复过程中',
                                               'during_response', 'replying')
        merged.append(rd)
    cfg['rounds'] = merged

    first = merged[0] if isinstance(merged[0], dict) else {}
    first_items = first.get('algorithm_params') or []
    if first_items and not cfg.get('algorithm_params'):
        cfg['algorithm_params'] = {item['field_code']: item.get('field_value')
                                   for item in first_items if item.get('field_code')}
    return cfg
