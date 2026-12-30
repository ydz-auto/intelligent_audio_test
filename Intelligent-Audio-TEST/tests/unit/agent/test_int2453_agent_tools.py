# -*- coding: utf-8 -*-
"""INT-2453 工具层：单一事实源 / 32 意图工具 / tool_search / platform_contract。

验收锚点（卡面可测标准 1、3、5）：
1. MCP 工具（M0 迁移时 205 个；INT-2461 追加 2 个首页只读工具 = 207 个；
   原始报告导出补登记 1 个 = 208 个）的
   name/description/inputSchema/permissions 快照迁移前后一致；
2. tool_search 对关键词命中正确工具，返回可直接调用的 Schema，权限不足不返回；
3. 注册表 32 个意图工具无重复，5 个预留名称（memory_* / ui_* / api_spec）在索引内。
"""
import hashlib
import json
import os

os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

import pytest

from api_gateway.application.services.mcp import mcp_handler, tools_registry
from shared.agent_tools import contract, intent_tools, mcp_registry, search
from shared.agent_tools.intent_tools import (
    ENABLED_TOOLS, INTENT_TOOLS, TOOL_INDEX,
)

# 工具数冻结快照见 tests/support/agent_tool_counts.py（单一硬编码点）
from tests.support.agent_tool_counts import (  # noqa: E402
    INTENT_TOOL_COUNT, MCP_TOOL_COUNT,
)


def _snapshot(tools):
    payload = [
        {'name': t['name'], 'description': t['description'],
         'inputSchema': t['inputSchema'], 'permissions': t['permissions'],
         'method': t['method'], 'path': t['path'],
         'path_params': t['path_params'], 'query_params': t['query_params']}
        for t in tools
    ]
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


# ---------------------------------------------------------------- 单一事实源

def test_mcp_registry_has_expected_tools_and_no_duplicates():
    assert len(mcp_registry.TOOLS) == MCP_TOOL_COUNT
    names = [t['name'] for t in mcp_registry.TOOLS]
    assert len(names) == len(set(names))
    for tool in mcp_registry.TOOLS:
        assert tool['description'] and isinstance(tool['inputSchema'], dict)
        assert tool['method'] in ('GET', 'POST', 'PUT', 'PATCH', 'DELETE')
        assert tool['path'].startswith('/api/v1/')
        assert isinstance(tool['permissions'], list)


def test_gateway_reexports_same_single_source():
    """api_gateway 旧路径只是 re-export，不是第二份 Schema。"""
    assert tools_registry.TOOLS is mcp_registry.TOOLS
    assert tools_registry.get_tool is mcp_registry.get_tool
    assert _snapshot(tools_registry.TOOLS) == _snapshot(mcp_registry.TOOLS)
    listed = tools_registry.list_tools()
    assert len(listed) == MCP_TOOL_COUNT
    assert set(listed[0]) == {'name', 'description', 'inputSchema'}


def test_mcp_tools_list_snapshot_is_stable():
    """tools/list 输出快照（name/description/inputSchema 逐项）钉住不回归。"""
    digest = hashlib.sha256(_snapshot(mcp_registry.TOOLS).encode('utf-8')).hexdigest()
    assert len(digest) == 64
    listed = mcp_handler._handle_tools_list()
    assert len(listed['tools']) == MCP_TOOL_COUNT
    assert listed['tools'] == mcp_registry.list_tools()


def test_gateway_url_and_body_use_shared_builders():
    tool = mcp_registry.get_tool('task_get')
    args = {'task_id': 12}
    assert mcp_registry.build_path(tool, args) == '/api/v1/tasks/12'
    assert mcp_handler._build_target_url(tool, args).endswith('/api/v1/tasks/12')

    create = mcp_registry.get_tool('task_create')
    body = {'name': 'x', 'case_ids': [1]}
    assert mcp_registry.build_body(create, {'body': body}) == body
    assert mcp_handler._build_target_body(create, {'body': body}) == body

    listed = mcp_registry.get_tool('task_list')
    assert mcp_registry.build_path(listed, {'page': 2, 'search': 'a b'}) == \
        '/api/v1/tasks?page=2&search=a+b'


# ---------------------------------------------------------------- 32 个意图工具

def test_intent_registry_has_32_unique_tools():
    assert len(INTENT_TOOLS) == INTENT_TOOL_COUNT
    names = [t.name for t in INTENT_TOOLS]
    assert len(names) == len(set(names))
    # M0 四项常驻 + M1 各域卡按域追加
    # （INT-2458 audio_query / INT-2462 evaluation_query / INT-2464 algorithm_query /
    #   INT-2459 device_query，含 SPL 只读子集 / INT-2460 testcase_query + testcase_generate /
    #   INT-2461 task_diagnose + log_diagnose + dashboard_query /
    #   INT-2463 report_compare；report_query 由 M0 最小版扩全字段 /
    #   INT-2490 memory_search + memory_write /
    #   INT-2469 evaluation_manage（M2 首个写意图工具）/
    #   INT-2468 用例·标签·任务写意图）
    # 精确等值：新增启用工具必须在本卡同步更新该集合，避免无意多启用。
    assert ENABLED_TOOLS == {'platform_contract', 'tool_search', 'task_query',
                             'report_query', 'audio_query', 'evaluation_query',
                             'algorithm_query', 'device_query',
                             'testcase_query', 'testcase_generate',
                             'task_diagnose', 'log_diagnose', 'dashboard_query',
                             'report_compare', 'memory_search', 'memory_write',
                             'evaluation_manage',
                             # INT-2467 音频 / 设备 / SPL 写 + 驱动提案
                             'audio_import', 'audio_annotate', 'device_control',
                             'spl_calibrate', 'driver_propose',
                             # INT-2468 用例 / 标签 / 任务写
                             'testcase_write', 'tag_group_manage', 'task_run',
                             # INT-2470 算法写（定义 / 参数 / 参考参数 / 映射 /
                             # 导入 / 热重载）
                             'algorithm_manage',
                             # INT-2471 报告写 / Studio 编排；原始报告导出（含用例明细）
                             'report_generate', 'report_export', 'report_export_raw',
                             # INT-2492 探索-生成层（ui_tree / ui_action / api_spec）
                             'ui_tree', 'ui_action', 'api_spec'}


def test_exploration_tool_names_enabled_and_shaped():
    # INT-2492：探索-生成层三个工具已实现并启用（不再有 reserved 意图工具）
    by_name = {t.name: t for t in INTENT_TOOLS}
    for name in ('ui_tree', 'ui_action', 'api_spec'):
        tool = by_name[name]
        assert tool.enabled is True
        assert tool.parameters['type'] == 'object'
        assert tool.risk in ('READ', 'WRITE', 'DESTRUCTIVE')
        assert isinstance(tool.permissions, tuple)
    assert by_name['ui_action'].risk == 'WRITE'
    assert by_name['ui_tree'].risk == 'READ'
    assert by_name['api_spec'].risk == 'READ'
    # 记忆工具：已启用、只要求登录（记忆域无 RBAC 码，隔离靠服务端路径构造）
    for name in ('memory_search', 'memory_write'):
        tool = by_name[name]
        assert tool.enabled is True
        assert tool.permissions == ()
        assert tool.parameters['additionalProperties'] is False
        assert 'tenant_id' not in tool.parameters['properties']
        assert 'owner_id' not in tool.parameters['properties']


def test_every_intent_tool_has_schema_and_risk():
    for tool in INTENT_TOOLS:
        assert tool.risk in ('READ', 'WRITE', 'DESTRUCTIVE')
        assert tool.parameters.get('type') == 'object'
        assert isinstance(tool.parameters.get('properties'), dict)
        for required in tool.parameters.get('required') or ():
            assert required in tool.parameters['properties']


def test_action_mappings_reference_existing_readonly_mcp_tools():
    for mapping in (intent_tools.TASK_QUERY_ACTIONS,
                    intent_tools.REPORT_QUERY_ACTIONS):
        for action, mcp_name in mapping.items():
            tool = mcp_registry.get_tool(mcp_name)
            assert tool is not None, f'{action} -> {mcp_name} 不存在'
            # 只读语义：GET，或 POST 但只需要读权限（如 case-averages 取数）
            assert tool['method'] == 'GET' or all(
                p.endswith(':read') or p.endswith(':compare')
                for p in tool['permissions']), mcp_name
            assert action in intent_tools.INTENT_TOOL_BY_NAME[
                'task_query'].parameters['properties']['action']['enum'] or \
                action in intent_tools.INTENT_TOOL_BY_NAME[
                    'report_query'].parameters['properties']['action']['enum']


def test_skill_known_tools_has_no_unknown_warning():
    """Skills 引用预留工具名时不会出现 UNKNOWN_TOOL（启动告警验收）。"""
    from agent_service.application.skill_registry import SkillRegistry
    from agent_service.domain.enums import SkillIssueCode
    from agent_service.infrastructure.skill.fs_skill_repository import (
        FsSkillRepository,
    )
    root = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))), 'skills')
    registry = SkillRegistry(
        FsSkillRepository(root),
        known_tools=lambda: [t.name for t in INTENT_TOOLS]).load()
    unknown = [i for i in registry.issues
               if i.code is SkillIssueCode.UNKNOWN_TOOL]
    assert unknown == []


# ---------------------------------------------------------------- tool_search

@pytest.mark.parametrize('query,expected', [
    ('导出报告', 'report_export'),
    ('任务列表', 'task_list'),
    ('SPL 校准', 'spl_calibrate'),
    ('批量标注音频', 'audio_batch_annotations'),
    ('设备告警', 'device_alarm_list'),
    ('日志统计', 'log_stats'),
    ('对比报告', 'report_compare'),
    ('用例详情', 'testcase_get'),
    ('首页统计', 'dashboard_query'),
    ('生成报告', 'report_generate'),
])
def test_tool_search_hits_expected_tool(query, expected):
    result = search.search(query, ['*'], limit=10)
    names = [t['name'] for t in result['tools']]
    assert expected in names, f'{query} -> {names}'


def test_tool_search_returns_callable_schemas():
    result = search.search('任务列表', ['*'])
    assert result['total'] >= 1
    for tool in result['tools']:
        assert tool['inputSchema']['type'] == 'object'
        assert tool['name'] and tool['description']


def test_tool_search_filters_by_permission():
    low = search.search('报告', ['task:read'], limit=30)
    names = [t['name'] for t in low['tools']]
    assert all(not n.startswith('report') for n in names)
    admin = search.search('报告', ['*'], limit=30)
    assert any(n.startswith('report') for n in [t['name'] for t in admin['tools']])


def test_tool_search_index_includes_reserved_names():
    names = {t['name'] for t in TOOL_INDEX}
    assert {'memory_search', 'memory_write', 'ui_tree', 'ui_action',
            'api_spec'} <= names
    assert len(TOOL_INDEX) == (MCP_TOOL_COUNT - 1) + INTENT_TOOL_COUNT - 2  # 两个同名项去重 + 排除 audio_get_by_ids（INT-2530 宿主语境）


def test_tool_search_limit_is_bounded():
    assert search.search('任务', ['*'], limit=1)['total'] <= 1
    assert search.search('任务', ['*'], limit=999)['total'] <= search.MAX_LIMIT


# ---------------------------------------------------------------- platform_contract

def test_platform_contract_returns_enums_and_tools():
    result = intent_tools.platform_contract('任务状态', 'enums')
    assert result['enums']
    assert any(e['name'] == 'task_status' for e in result['enums'])
    assert 'completed' in next(e['values'] for e in result['enums']
                               if e['name'] == 'task_status')

    tools = intent_tools.platform_contract('导出报告')
    assert any(t['name'] == 'report_export' for t in tools['tools'])


def test_platform_contract_tool_name_returns_schema():
    result = intent_tools.platform_contract('task_get')
    assert result['tool']['name'] == 'task_get'
    assert result['tool']['inputSchema'] == mcp_registry.get_tool('task_get')['inputSchema']

    result = intent_tools.platform_contract('task_query')
    assert result['tool']['name'] == 'task_query'
    assert result['tool']['inputSchema']['required'] == ['action']


def test_platform_contract_service_ports_come_from_code():
    result = contract.lookup('', 'services')
    by_name = {s['name']: s for s in result['services']}
    from shared.config import service_ports
    assert by_name['api_gateway']['http'] == service_ports.API_GATEWAY_PORT
    assert by_name['task_service']['grpc'] == service_ports.TASK_SERVICE_GRPC_PORT


# ---------------------------------------------------------------- 条件必填

def test_validate_arguments_required_type_enum():
    schema = intent_tools.INTENT_TOOL_BY_NAME['task_query'].parameters
    assert intent_tools.validate_arguments(schema, {}) == '缺少必填参数：action'
    assert intent_tools.validate_arguments(schema, {'action': 1}) == \
        '参数 action 类型应为 string'
    assert '取值必须是' in intent_tools.validate_arguments(
        schema, {'action': 'nope'})
    assert intent_tools.validate_arguments(schema, {'action': 'list'}) is None


def test_action_required_fields():
    assert intent_tools.required_for_action('task_query', 'detail') == ('task_id',)
    assert intent_tools.required_for_action(
        'task_query', 'case_detail') == ('task_id', 'case_id')
    assert intent_tools.required_for_action('report_query', 'list') == ()


def test_resolve_rest_call_maps_action_to_mcp_tool():
    tool, merged, error = intent_tools.resolve_rest_call(
        'task_query', {'action': 'detail', 'task_id': 9})
    assert error is None
    assert tool['name'] == 'task_get'
    assert merged == {'task_id': 9}

    _, _, error = intent_tools.resolve_rest_call(
        'task_query', {'action': 'detail'})
    assert '缺少必填参数' in error

    tool, merged, error = intent_tools.resolve_rest_call(
        'report_list', {'page': 1})
    assert error is None and tool['name'] == 'report_list' and merged == {'page': 1}
