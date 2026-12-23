# -*- coding: utf-8 -*-
"""第三批拆分纯函数辅助单测（context_assembler / api_request_handler / testcase_import_service）。"""
import os
from types import SimpleNamespace

import pytest
import requests

os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

from agent_service.application.context_assembler import helpers as cah
from evaluation_service.infrastructure.evaluation_api.api_request_handler import helpers as arh
from api_gateway.application.services.testcase.testcase_import_service import helpers as tih
from shared.models.common_enums import EvalErrorKind


# ---------------------------------------------------------------- context_assembler

def test_context_assembler_basic_helpers():
    assert len(cah._args_hash({'b': 1, 'a': 2})) == 64
    assert cah._args_hash({'b': 1, 'a': 2}) == cah._args_hash({'a': 2, 'b': 1})
    assert cah._dedupe_ids(['a', '', 'b', 'a']) == ['a', 'b']
    assert cah._first_block('  a   b  ', 10) == 'a b'
    assert cah._first_block('abcdef', 3) == 'abc…'
    assert cah._short_value('  x   y  ') == 'x y'
    assert cah._short_value('abcdef', 3) == 'abc…'
    assert cah._safe_name('a/b c') == 'a_b_c'
    assert cah._safe_name('') == 'artifact'
    assert len(cah._artifact_id('r1', 'm1')) <= 36
    assert cah._artifact_id('r1', 'm1') == cah._artifact_id('r1', 'm1')
    assert len(cah._snapshot_id('r1', 2)) <= 36
    assert cah._snapshot_id('r1', 2).startswith('snap-')


def test_context_assembler_memo_helpers():
    assert cah._key_fields('{"a": 1, "nested": {"b": "x"}, "list": [1, 2]}', 10) == [
        'a=1', 'nested.b=x']
    assert cah._key_fields('not json', 10) == []
    assert cah._split_memo('head\n[上下文备忘 L3]\nbody') == ('head', '[上下文备忘 L3]\nbody')
    assert cah._split_memo('head') == ('head', '')

    valid = {
        'goal': 'g', 'constraints': [], 'facts': [
            {'fact': 'f', 'value': 1, 'source_id': 'm1'}],
        'decisions': [], 'artifacts': [], 'open_questions': [], 'next_steps': [],
    }
    normalized = cah._normalize_memo(valid)
    assert normalized['facts'][0] == {'fact': 'f', 'value': 1, 'source_id': 'm1'}
    assert cah._normalize_memo({'goal': 1}) is None
    assert cah._normalize_memo({**valid, 'facts': [{'fact': 'f'}]}) is None
    assert cah._normalize_memo(None) is None


def test_context_assembler_drop_orphan_tool_messages():
    from agent_service.application.context_assembler import ContextMessage
    assistant = ContextMessage(
        message_id='a1', run_id='r1', turn=1, role='assistant', content='',
        tool_calls=({'id': 'call-1'},), tool_call_id=None, tool=None)
    orphan = ContextMessage(
        message_id='t1', run_id='r1', turn=1, role='tool', content='x',
        tool_calls=(), tool_call_id='call-2', tool=None)
    kept = ContextMessage(
        message_id='t2', run_id='r1', turn=1, role='tool', content='y',
        tool_calls=(), tool_call_id='call-1', tool=None)
    out = cah._drop_orphan_tool_messages([assistant, orphan, kept])
    assert [m.message_id for m in out] == ['a1', 't2']


def test_context_assembler_clip_and_memo_payload():
    assert cah._clip_text('abcdef', 0) == ''
    assert cah._clip_text('abc', 100) == 'abc'
    clipped = cah._clip_text('a' * 200, 5)
    assert len(clipped) < 200 and clipped.startswith('a')
    msg = SimpleNamespace(message_id='m1', role='user', tool=None, content='hello')
    entries = cah._memo_input_payload([msg], '', max_tokens=1000, max_chars=100)
    assert entries[0]['message_id'] == 'm1'


# ---------------------------------------------------------------- api_request_handler

def test_api_request_handler_helpers(monkeypatch):
    assert arh.connection_error('x') == {'__error__': 'x', '__error_kind__': EvalErrorKind.CONNECTION.value}
    assert arh.timeout_error('x') == {'__error__': 'x', '__error_kind__': EvalErrorKind.TIMEOUT.value}
    assert arh.classify_request_exception(requests.exceptions.ConnectTimeout()) == EvalErrorKind.CONNECTION.value
    assert arh.classify_request_exception(requests.exceptions.ReadTimeout()) == EvalErrorKind.TIMEOUT.value
    assert arh.classify_request_exception(ValueError('x')) is None

    class FakeStorage:
        def __init__(self):
            self.files = {'oss://audios/a.wav': '/tmp/a.wav'}
            self.loaded = []

        def build_path(self, bucket, key):
            return f'{bucket}/{key}'

        def exists(self, path):
            return path in self.files

        def load_file(self, path):
            if path not in self.files:
                raise FileNotFoundError(path)
            self.loaded.append(path)
            return self.files[path]

    storage = FakeStorage()
    assert arh.is_file_value('data:audio/wav;base64,AAA') is True
    assert arh.is_file_value('oss://audios/a.wav', True, storage=storage) is True
    assert arh.is_file_value('oss://audios/a.wav', False, storage=storage) is False
    assert arh.is_file_value('audios/missing.wav', False, storage=storage) is False
    assert arh.resolve_relative_path('oss://audios/a.wav', storage=storage) == ('/tmp/a.wav', True)
    assert arh.resolve_relative_path('oss://audios/missing.wav', storage=storage) == (None, False)
    assert arh.poll_request_timeout() >= 1


# ---------------------------------------------------------------- testcase_import_service

def test_testcase_import_pure_helpers():
    assert tih.detect_import_format('a.JSON') == 'json'
    assert tih.detect_import_format('a.csv') == 'csv'
    assert tih.detect_import_format('a.zip') == 'zip'
    assert tih.detect_import_format('a.txt') is None
    assert tih.parse_int_or_none('12') == 12
    assert tih.parse_int_or_none('') is None
    assert tih.normalize_cell(' x ') == 'x'
    assert tih.normalize_cell(None) is None

    cfg = {}
    tih.merge_audios_config(cfg, {'audios': [{'audio_id': 1, 'spl': 2, 'playback_device_id': '3'}]})
    assert cfg['audios'] == [{'audio_id': 1, 'spl': 2, 'playback_device_id': 3, 'play_order': 1}]
    tih.merge_dimensions_config(cfg, {'dimensions': [{'id': 4}, 5]})
    assert cfg['dimensions'] == [4, 5]

    assert tih.collect_tag_names({
        'tag_links': [{'tag_name': 'a'}, {'tag_name': 'a'}],
        'tags': [{'name': 'b'}, 'c', 'b'],
    }) == ['a', 'b', 'c']

    assert tih.normalize_preview_case({'ID': '1', 'NAME': 'n', 'GROUP_NAME': 'g'}) == {
        'id': '1', 'name': 'n', 'group': 'g', 'group_id': None}
    assert tih.normalize_preview_case('bad') == {}

    ids = tih.collect_referenced_audio_ids({'config': {}, 'audios': [{'audio_id': '7'}, {'audio_id': '7'}]})
    assert 7 in ids
