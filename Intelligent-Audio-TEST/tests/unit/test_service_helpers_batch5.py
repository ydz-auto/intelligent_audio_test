# -*- coding: utf-8 -*-
"""第五批拆分纯函数辅助单测（skill_service / api_executor）。"""
import os
from datetime import date, datetime
from types import SimpleNamespace

os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

import pytest

from agent_service.application.skill_service import helpers as sh
from agent_service.domain.exceptions import SkillImportInvalid
from agent_service.domain.model.skill import SkillMeta
from api_test_service.core.api_executor import helpers as aeh


def test_skill_helpers_basic():
    meta = SkillMeta(
        name='demo', description='desc', version='1.0', owner='u',
        allowed_tools=('tool_a',), permissions=('task:read',), budgets={'max_tool_calls': 3})
    fm = sh._frontmatter_from_meta(meta)
    assert fm['name'] == 'demo' and fm['allowed-tools'] == ['tool_a']
    assert fm['budgets'] == {'max_tool_calls': 3}

    assert sh.normalize_body('a\n\n') == 'a'
    h1 = sh.content_hash(meta, fm, 'body')
    h2 = sh.content_hash(meta, fm, 'body')
    assert len(h1) == 64 and h1 == h2

    assert sh._is_text(b'abc') is True
    assert sh._is_text(b'a\x00b') is False
    assert sh._text_resources({'a.txt': b'hi', 'b.bin': b'\xff\xfe'}) == {'a.txt': 'hi'}
    assert sh._iter_frontmatter_texts(
        {'description': 'd', 'nested': {'k': 'v'}, 'list': ['x']}, skip=('description',)
    ) == [('frontmatter.nested.k', 'v'), ('frontmatter.list[0]', 'x')]


def test_skill_normalize_frontmatter_and_granted():
    assert sh._normalize_frontmatter({
        'd': date(2026, 1, 2), 'dt': datetime(2026, 1, 2, 3, 4, 5), 'n': None,
    }) == {'d': '2026-01-02', 'dt': '2026-01-02T03:04:05', 'n': None}
    with pytest.raises(SkillImportInvalid):
        sh._normalize_frontmatter({'bad': {1, 2}})

    skill = SimpleNamespace(meta=SimpleNamespace(permissions=('task:read',)))
    assert sh._granted(skill, set()) is False
    assert sh._granted(skill, {'task:read'}) is True
    assert sh._granted(skill, {'*'}) is True
    assert sh._granted(SimpleNamespace(meta=SimpleNamespace(permissions=())), set()) is True


def test_skill_parse_skill_md():
    raw = '---\nname: demo\ndescription: desc\nreleased: 2026-11-14\n---\n\nbody\n'
    fm, body = sh._parse_skill_md(raw)
    assert fm['name'] == 'demo'
    assert fm['released'] == '2026-11-14'
    assert body.strip() == 'body'
    with pytest.raises(SkillImportInvalid):
        sh._parse_skill_md('no frontmatter')
    with pytest.raises(SkillImportInvalid):
        sh._parse_skill_md('---\n- not\n- mapping\n---\nbody')


def test_api_executor_param_merge_helpers():
    assert aeh._param_items({'a': 1, 'b': 2}) == [
        {'field_code': 'a', 'field_value': 1}, {'field_code': 'b', 'field_value': 2}]
    assert aeh._param_items([{'x': 1}, {'field_code': 'y', 'field_value': 2}, 'bad']) == [
        {'field_code': 'x', 'field_value': 1}, {'field_code': 'y', 'field_value': 2}]
    assert aeh._round_num_key('2') == '2'
    assert aeh._round_num_key('abc') == 'abc'

    cfg = {'rounds': [
        {'round_number': 1, 'timing': 'response'},
        {'round_number': 2, 'is_interruption': False},
    ]}
    raw = [{'round_number': 2, 'params': [{'field_code': 'speed', 'field_value': 'fast'}]}]
    merged = aeh.merge_round_algorithm_params(cfg, raw)
    assert merged['rounds'][0]['is_interruption'] is True
    assert merged['rounds'][1]['algorithm_params'] == [{'field_code': 'speed', 'field_value': 'fast'}]
    assert merged['rounds'][1]['speed'] == 'fast'
    assert merged['rounds'][1]['is_interruption'] is False

    # 无 rounds 原样返回浅拷贝；顶层 algorithm_params 从首轮补齐
    assert aeh.merge_round_algorithm_params({'x': 1}, raw) == {'x': 1}
    cfg2 = {'rounds': [{'algorithm_params': {'a': 1}}]}
    assert aeh.merge_round_algorithm_params(cfg2, []) == {
        'rounds': [{'algorithm_params': [{'field_code': 'a', 'field_value': 1}], 'a': 1}],
        'algorithm_params': {'a': 1},
    }
