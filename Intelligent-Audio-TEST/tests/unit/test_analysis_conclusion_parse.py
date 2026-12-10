# -*- coding: utf-8 -*-
"""分析结论 JSON 抽取：代码块/夹带说明文字/带括号字符串。"""
from analysis_service.application.services.analysis_support import parse_conclusion


def test_parse_plain_json():
    assert parse_conclusion('{"conclusion": "ok"}') == {'conclusion': 'ok'}


def test_parse_markdown_fence():
    text = '```json\n{"conclusion": "ok", "severity": "info"}\n```'
    assert parse_conclusion(text)['conclusion'] == 'ok'


def test_parse_json_embedded_in_prose():
    text = '分析如下：{"conclusion": "含 } 的字符串", "facts": {}} 以上。'
    data = parse_conclusion(text)
    assert data is not None
    assert data['conclusion'] == '含 } 的字符串'


def test_parse_invalid_returns_none():
    assert parse_conclusion('这不是 JSON') is None
