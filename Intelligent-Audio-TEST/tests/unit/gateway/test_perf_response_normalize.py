# -*- coding: utf-8 -*-
"""Perf：统一响应归一化快路径单测。

``_normalize_payload_data`` 对 JSON 原生标量/日期直接放行（不再逐标量
import numpy/pandas + pd.isna）；非原生标量（numpy/pandas 标量、Decimal NaN）
仍走惰性第三方库兜底。本文件锁定两条路径的语义等价。
"""
from datetime import date, datetime, time
from decimal import Decimal

from pydantic import BaseModel

from api_gateway.utils.response import (
    _normalize_payload_data,
    success_response,
)
from shared.utils.response import (
    _normalize_payload_data as shared_normalize,
)


class _Item(BaseModel):
    name: str
    score: float
    nested: dict


def test_primitives_and_dates_pass_through_unchanged():
    dt = datetime(2026, 1, 2, 3, 4, 5)
    d = date(2026, 1, 2)
    t = time(3, 4, 5)
    data = {
        's': '文本', 'i': 1, 'b': True, 'b2': False, 'none': None,
        'f': 1.5, 'zero': 0.0, 'dt': dt, 'd': d, 't': t,
    }
    out = _normalize_payload_data(data)
    assert out == data
    assert out['dt'] is dt
    assert out['d'] is d
    assert out['t'] is t


def test_nan_and_inf_become_none():
    out = _normalize_payload_data({
        'nan': float('nan'),
        'inf': float('inf'),
        'ninf': float('-inf'),
        'ok': 1.0,
    })
    assert out == {'nan': None, 'inf': None, 'ninf': None, 'ok': 1.0}


def test_basemodel_nested_lists_and_dicts():
    item = _Item(
        name='n',
        score=float('nan'),
        nested={'x': [1, 2, float('inf'), {'deep': float('nan')}]},
    )
    out = _normalize_payload_data(item)
    assert out == {
        'name': 'n',
        'score': None,
        'nested': {'x': [1, 2, None, {'deep': None}]},
    }


def test_third_party_scalars_keep_fallback_semantics():
    try:
        import numpy as np
    except ImportError:  # pragma: no cover - 运行环境无 numpy 时仅验 Decimal
        np = None

    payload = {'dec_nan': Decimal('NaN'), 'dec': Decimal('1.5')}
    if np is not None:
        payload.update({
            'np_nan': np.float64('nan'),
            'np_inf': np.float64('inf'),
            'np_int': np.int64(7),
            'np_f32': np.float32(2.5),
        })
    out = _normalize_payload_data(payload)
    assert out['dec_nan'] is None
    assert out['dec'] == Decimal('1.5')
    if np is not None:
        assert out['np_nan'] is None
        assert out['np_inf'] is None
        assert out['np_int'] == 7 and type(out['np_int']) is int
        assert type(out['np_f32']) is float
        assert abs(out['np_f32'] - 2.5) < 1e-6


def test_success_response_envelope_unchanged():
    payload, code = success_response({'items': [{'name': 'a', 'v': float('nan')}]})
    assert code == 200
    assert payload['data'] == {'items': [{'name': 'a', 'v': None}]}


def test_shared_variant_keeps_camel_case_aliasing():
    out = shared_normalize({
        'task_name': 'T',
        'nested_item': {'inner_key': 1, 'items_list': [{'a_b': float('nan')}]},
    })
    assert out == {
        'taskName': 'T',
        'nestedItem': {'innerKey': 1, 'itemsList': [{'aB': None}]},
    }

def test_nat_is_normalized_to_none_like_old_pd_isna():
    """pd.NaT 是 datetime 子类：快路径不得原样放行，需按旧 pd.isna 归一为 None。"""
    try:
        import pandas as pd
    except ImportError:  # pragma: no cover - 无 pandas 环境跳过 NaT 专项
        return
    nat = pd.NaT
    assert isinstance(nat, datetime)
    assert nat != nat  # NaT != NaT 为 True
    dt = datetime(2026, 1, 2, 3, 4, 5)
    d = date(2026, 1, 2)
    t = time(3, 4, 5)
    payload = {
        'nat': nat,
        'ts_nat': pd.Timestamp('NaT'),
        'dt': dt,
        'd': d,
        't': t,
        'nested': [nat, {'x': nat}],
        'nan': float('nan'),
        'inf': float('inf'),
    }
    out = _normalize_payload_data(payload)
    assert out['nat'] is None
    assert out['ts_nat'] is None
    assert out['dt'] is dt and out['d'] is d and out['t'] is t
    assert out['nested'] == [None, {'x': None}]
    assert out['nan'] is None and out['inf'] is None

    shared_out = shared_normalize({
        'nat': nat,
        'nested_item': {'ts_nat': pd.Timestamp('NaT'), 'nan': float('nan')},
    })
    assert shared_out == {
        'nat': None,
        'nestedItem': {'tsNat': None, 'nan': None},
    }
