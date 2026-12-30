# -*- coding: utf-8 -*-
"""第四批拆分纯函数辅助单测（mcp_registry / log_query_service / api_crud_service）。"""
import os
from datetime import datetime, timezone

os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

from shared.agent_tools import mcp_registry
from shared.agent_tools.mcp_registry import helpers as mcp_helpers
from api_gateway.application.services.log.log_query_service import helpers as log_helpers
from api_test_service.application.api_crud_service import helpers as crud_helpers


def test_mcp_registry_tool_entry_and_lookup():
    tool = mcp_registry._tool(
        'demo', 'desc', {'id': mcp_helpers._int('id', True), 'q': mcp_helpers._str('q')},
        ['task:read'], 'post', '/api/v1/demo/{id}',
        path_params=['id'], query_params=['q'])
    assert tool['name'] == 'demo'
    assert tool['method'] == 'POST'
    assert tool['inputSchema']['required'] == ['id']
    assert tool['permissions'] == ['task:read']

    assert mcp_registry.tool_entry is mcp_helpers._tool
    assert mcp_registry.get_tool('task_list') is not None
    assert mcp_registry.get_tool('not_exist') is None
    assert any(t['name'] == 'task_list' for t in mcp_registry.list_tools())
    assert mcp_registry.risk_of('task_list') == 'READ'
    assert mcp_registry.risk_of('not_exist') is None


def test_mcp_build_path_and_body():
    get_tool = {'path': '/api/v1/tasks/{task_id}', 'method': 'GET',
                'path_params': ['task_id'], 'query_params': ['q']}
    assert mcp_helpers.build_path(get_tool, {'task_id': 7, 'q': 'x', 'page': 2}) == (
        '/api/v1/tasks/7?q=x&page=2')
    post_tool = {'path': '/api/v1/tasks', 'method': 'POST',
                 'path_params': [], 'query_params': ['force']}
    assert mcp_helpers.build_path(post_tool, {'force': True, 'name': 'n'}) == (
        '/api/v1/tasks?force=True')
    assert mcp_helpers.build_body(get_tool, {'a': 1}) is None
    assert mcp_helpers.build_body(post_tool, {'force': True, 'name': 'n'}) == {'name': 'n'}
    assert mcp_helpers.build_body(post_tool, {'body': {'x': 1}, 'name': 'n'}) == {'x': 1}
    assert mcp_helpers.build_body(post_tool, {}) is None


def test_log_query_pure_helpers():
    assert log_helpers._to_iso_utc(None) is None
    assert log_helpers._to_iso_utc('x') == 'x'
    assert log_helpers._to_iso_utc(datetime(2026, 1, 2, 3, 4, 5)) == '2026-01-02T03:04:05Z'
    aware = datetime(2026, 1, 2, 11, 4, 5, tzinfo=timezone.utc)
    assert log_helpers._to_iso_utc(aware) == '2026-01-02T11:04:05Z'

    assert log_helpers._to_export_row({'id': 1, 'time': 't', 'level': 'INFO'}) == (
        1, 't', 'INFO', '', '', '')
    item = log_helpers._to_log_item({
        'id': 2, 'time': 't', 'level': 'ERROR', 'module': 'm', 'created_by_user_id': 9,
    })
    assert item.id == 2 and item.user_id == 9

    assert log_helpers._parse_log_time('') == float('-inf')
    assert log_helpers._parse_log_time('bad') == float('-inf')
    assert log_helpers._parse_log_time('2026-01-01 00:00:00') == (
        datetime(2026, 1, 1, 0, 0, 0).timestamp())


def test_api_crud_validators():
    assert crud_helpers._validate_ms_field({}, 'idle_timeout_ms', 100) == ''
    assert '必须为整数毫秒' in crud_helpers._validate_ms_field(
        {'idle_timeout_ms': '10'}, 'idle_timeout_ms', 100)
    assert '必须在' in crud_helpers._validate_ms_field(
        {'idle_timeout_ms': 200}, 'idle_timeout_ms', 100)

    assert crud_helpers.validate_sse_config(None) is None
    assert crud_helpers.validate_sse_config({'sse': {'bad': 1}}) is not None
    assert crud_helpers.validate_sse_config({'sse': {'reconnect_enabled': 'yes'}}) is not None
    assert crud_helpers.validate_sse_config({'sse': {'idle_timeout_ms': 1000}}) is None

    assert crud_helpers.validate_endpoint_data({'endpoint': 'http://localhost:1'}) is None
    assert crud_helpers.validate_endpoint_data({'endpoint': 'ftp://x'}) is not None
    assert crud_helpers.validate_endpoint_data({'max_process': 0}) is not None
    assert crud_helpers.validate_endpoint_data({'priority': -1}) is not None

    assert crud_helpers.validate_lane_combo('http', False) is None
    assert crud_helpers.validate_lane_combo('sse', False) is not None

    assert crud_helpers.validate_api_keys(['a', 'b']) is None
    assert crud_helpers.validate_api_keys(['a', 'a']) is not None
    assert crud_helpers.validate_api_keys('a') is not None
    assert crud_helpers.validate_api_keys(['x'] * 21) is not None
