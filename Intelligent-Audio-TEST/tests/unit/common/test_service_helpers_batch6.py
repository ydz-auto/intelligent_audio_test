# -*- coding: utf-8 -*-
"""第六批单元测试（不改代码，覆盖 sandbox_runner / report servicers / intent_tools 纯逻辑）。"""
import os
from hashlib import sha256
from types import SimpleNamespace

import pytest

os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

from agent_service.application import sandbox_runner as sr
from agent_service.application.sandbox_runner import (
    SandboxConfigurationError, T2Phase,
)
from report_service.interfaces.grpc import servicers
from shared.agent_tools import intent_tools


# ---------------------------------------------------------------- sandbox_runner

def test_parse_container_identity_valid_and_rejects_root():
    assert sr.parse_container_identity('1000') == (1000, 1000)
    assert sr.parse_container_identity('1000:2000') == (1000, 2000)
    for bad in ('0', '000', '0:65534', 'root', 'abc', ''):
        with pytest.raises(SandboxConfigurationError):
            sr.parse_container_identity(bad)
    with pytest.raises(SandboxConfigurationError):
        sr.parse_container_identity('4294967296')


def test_canonical_code_sha256_is_order_independent_and_content_sensitive():
    a = sr.canonical_code_sha256({'b.py': '2', 'a.py': '1'})
    b = sr.canonical_code_sha256({'a.py': '1', 'b.py': '2'})
    c = sr.canonical_code_sha256({'a.py': '1', 'b.py': '3'})
    assert a == b
    assert a != c
    assert len(a) == 64


def test_default_validation_phases():
    phases = sr.default_validation_phases(compile_target='/input', interpreter='python3')
    assert all(isinstance(p, T2Phase) for p in phases)
    assert [p.name for p in phases] == [
        'import_compile', 'unit_test', 'mock_contract', 'registry_resolve']


def test_credential_and_docker_socket_guards():
    assert sr.looks_like_credential('AWS_SECRET_ACCESS_KEY') is True
    assert sr.looks_like_credential('PLAIN_FLAG') is False
    sr.assert_env_is_credential_free({'PATH': '/usr/bin'})
    with pytest.raises(SandboxConfigurationError):
        sr.assert_env_is_credential_free({'OPENAI_API_KEY': 'x'})
    sr.assert_no_docker_socket('/tmp/run.sock', 'volume')
    with pytest.raises(SandboxConfigurationError):
        sr.assert_no_docker_socket('/var/run/docker.sock', 'volume')


def test_sha256_file_and_bytecode_cache(tmp_path):
    f = tmp_path / 'a.txt'
    f.write_bytes(b'hello')
    assert sr.sha256_file(f) == sha256(b'hello').hexdigest()
    work = tmp_path
    assert sr._is_bytecode_cache(work / '__pycache__' / 'x.cpython.pyc', work) is True
    assert sr._is_bytecode_cache(work / 'x.pyc', work) is True
    assert sr._is_bytecode_cache(work / 'src' / 'x.py', work) is False
    assert sr._is_bytecode_cache(tmp_path.parent / 'other.pyc', work) is False


# ---------------------------------------------------------------- report servicers

def test_aggregate_to_dict_serializes_report_fields():
    assert servicers._aggregate_to_dict(None) is None
    aggregate = SimpleNamespace(
        id=5, task_id=9, name='报告', report_type='task', status='published',
        config={'description': 'd', 'analysis': 'a', 'visibility': 'private'},
        visibility='private', created_by_user_id=7, deleted=False, deleted_at=None,
        deleted_by_user_id=None, created_at=None, full_summary=None,
        flat_summary=lambda: {'total': 1},
        summaries=[], cases=[], metric_stats=[], raw_data=[],
    )
    out = servicers._aggregate_to_dict(aggregate)
    assert out['id'] == 5 and out['task_id'] == 9
    assert out['name'] == '报告' and out['type'] == 'task'
    assert out['description'] == 'd'
    assert out['conclusion'] == 'a'
    assert out['ai_analysis'] == {'status': 'none'}
    assert out['summary'] == {'total': 1}
    assert out['visibility'] == 'private'


def test_budget_scope_without_context():
    ctx = servicers._budget_scope(None)
    with ctx:
        pass


# ---------------------------------------------------------------- intent_tools pure logic

def test_intent_tools_redact_and_validate():
    original = {'a': 1}
    assert intent_tools.redact_for_audit('unknown_tool', original) == {'a': 1}
    assert intent_tools.redact_for_audit('unknown_tool', original) is not original

    schema = {
        'type': 'object',
        'properties': {
            'name': {'type': 'string', 'enum': ['a', 'b']},
            'count': {'type': 'integer'},
            'ratio': {'type': ['string', 'number']},
        },
        'required': ['name'],
    }
    assert intent_tools.validate_arguments(schema, None) is not None
    assert intent_tools.validate_arguments(schema, 'bad') is not None
    assert intent_tools.validate_arguments(schema, {'name': 'a', 'count': 1}) is None
    assert intent_tools.validate_arguments(schema, {'name': 'c'}) is not None
    assert intent_tools.validate_arguments(schema, {'name': 'a', 'count': '1'}) is not None
    assert intent_tools.validate_arguments(schema, {'name': 'a', 'ratio': 1}) is None
    assert intent_tools.validate_arguments(schema, {'name': 'a', 'ratio': 'x'}) is None
    assert intent_tools.validate_arguments(schema, {'name': 'a', 'extra': 1}) is None


def test_intent_tools_permission_risk_and_resolve():
    assert intent_tools.permissions_for('unknown_tool') is None
    assert intent_tools.permissions_for('task_query') is not None
    assert intent_tools.risk_for('unknown_tool') is None
    assert intent_tools.risk_for('task_query') == 'READ'

    mcp, merged, err = intent_tools.resolve_rest_call(
        'task_query', {'action': 'list', 'page': 1, 'per_page': 20})
    assert err is None
    assert mcp is not None and mcp['name'] == 'task_list'
    assert 'action' not in merged and merged['page'] == 1

    mcp, merged, err = intent_tools.resolve_rest_call('not_a_tool', {})
    assert mcp is None and merged is None and err
