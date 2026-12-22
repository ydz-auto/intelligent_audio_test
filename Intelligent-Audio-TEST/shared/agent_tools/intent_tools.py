# -*- coding: utf-8 -*-
"""意图级工具注册表 —— 内部 Agent 的唯一事实源（方案 §6.1，INT-2453）。

按用户意图分组，不按 REST 1:1。全表 31 个（含 ``tool_search``、2 个记忆工具、
3 个探索工具；业务意图工具 25 个），与方案 §6.1 表逐条对应。探索-生成层
（``ui_tree`` / ``ui_action`` / ``api_spec``）由 INT-2492 实现并启用，
口径全部在 ``ui_exploration``。

本卡（M0）实现 3 个业务意图工具 + ``tool_search``，M1 音频域卡（INT-2458）
追加 ``audio_query``，评估域卡（INT-2462）追加 ``evaluation_query``，
算法域卡（INT-2464）追加 ``algorithm_query``，设备 / SPL 域卡（INT-2459）
追加 ``device_query``（SPL 只读是该工具的子集，见 ``device_tools``），
报告域卡（INT-2463）扩全 ``report_query`` 并启用 ``report_compare``：

- ``platform_contract``：平台口径（服务 / 接口前缀 / 枚举 / 权限码 / 工具 Schema）；
- ``task_query``：任务只读子集（映射 MCP ``task_*`` 只读工具）；
- ``report_query``：报告只读子集（映射 MCP ``report_*`` 只读工具）；
- ``report_compare``：多报告 / 二次对比与趋势（只读；本地组合，不生成平台报告）；
- ``report_generate`` / ``report_export``：报告写（INT-2471，M2）—— 生成 /
  重生成任务报告、Studio 草稿 / 编辑 / 版本恢复、Studio 文档导出
  （pdf/pptx/html/md）；动作表、动作级权限、body 白名单在 ``report_tools``，
  写调用一律提案 + 审批（INT-2466 通用审批表）。
- ``audio_query``：音频只读子集（映射 MCP ``audio_*`` 只读工具）；
- ``evaluation_query``：评估维度 / 分类只读子集（映射 MCP ``evaluation_*`` 只读工具）；
- ``evaluation_manage``：评估域写操作（INT-2469，M2）—— 维度 / 分类 CRUD、
  维度可见性、触发重评估；动作表、动作级权限、body 字段白名单在
  ``evaluation_tools``，写调用一律提案 + 审批（INT-2466 通用审批表）；
- ``algorithm_query``：算法定义 / 参数 / 映射 / 表单 Schema 只读子集（映射 MCP ``algorithm_*`` 只读工具）；
- ``memory_search`` / ``memory_write``：文件式长期记忆（INT-2490，§8.6）；
  检索走 ``rg``、写入需审批，路径由服务端按 tenant/owner 构造；两项都是
  ``kind='local'``，不经 REST 回源；
- ``tool_search``：对 205 个 MCP 工具 + 意图工具建索引，按关键词返回 Schema。
  其中宿主语境专用工具（``AGENT_UNEXPOSED_MCP_TOOLS``，当前为
  ``audio_get_by_ids``）不进索引、不可被 Agent 调用（INT-2530）。

M1 各域卡按域启用自己的只读意图工具（已完成：``audio_query`` INT-2458、
``evaluation_query`` INT-2462、``algorithm_query`` INT-2464、
``device_query`` INT-2459 —— 含 SPL 只读子集、
``testcase_query`` / ``testcase_generate`` INT-2460、
``task_query`` / ``task_diagnose`` / ``log_diagnose`` / ``dashboard_query``
INT-2461、``report_query`` / ``report_compare`` INT-2463）；
M2 写卡（INT-2467 等）实现写意图工具：动作 → 写 REST 目标由域模块解析
（``audio_tools`` / ``device_tools``），执行前一律走 INT-2466 的提案 + 审批 +
幂等；``driver_propose`` 是本地工具（代码提案 + T2 验证，见
``agent_service/application/driver_proposal_service.py``）。
每个域工具 = 动作 → MCP 只读工具的映射，REST 路径 / 查询参数
仍由 ``mcp_registry`` 的共享构造器决定，不复制 Schema。
用例域少量只读路由（统计 / 轮次参考参数 / 导出作业状态 / 刷新状态）不在
外部 MCP 表里，映射到 ``testcase_tools.TESTCASE_READ_TOOLS``（同形工具项）。

``task_diagnose`` / ``log_diagnose.diagnose`` 是本地只读聚合：由 ToolGateway
用同一份 MCP 定义组合多个只读接口，纯函数汇总在
``shared/agent_tools/diagnostics.py``，输出带来源 ID，不估算数值。

M2 写域卡按域启用写意图工具（当前：``evaluation_manage`` INT-2469）；写工具
同样走动作 → 工具映射，但执行前必须携带审批凭据（``context.approval``），
提案 / 审批 / 幂等由 Loop 与审批服务统一承担（INT-2466），工具层只做
参数校验、权限收窄与审批预览。分类更新 / 删除在外部 MCP 表未登记，映射到
``evaluation_tools.EVALUATION_WRITE_TOOLS``（同形工具项，不外扩外部契约）。

``report_compare`` 是**本地组合**的只读域工具（``kind='local'``，与
``tool_search`` / ``platform_contract`` 同层）：平台的对接口径
（``POST /reports/compare`` / ``POST /reports/secondary-compare``）会**落库生成
新报告**，属写操作，不能作为只读工具暴露；本工具改为按报告 ID 逐个读
``GET /reports/{id}`` 的权威字段并排列出，对比结论由模型基于返回原文叙述，
数值不重算、不落报告（大结果由上下文压缩落 ``context_tool_result`` artifact）。

M2 写意图（``testcase_write`` / ``tag_group_manage`` / ``task_run``，INT-2468）
已启用：动作表 / 参数白名单 / 条件必填 / 动作级权限与风险在
``testcase_write_tools`` / ``tag_group_tools`` / ``task_write_tools``，本文件
只做分发（``WRITE_RESOLVERS``）。写工具一律经 M2 基座（INT-2466）的
提案 → 审批 → 幂等执行，工具层本身不执行任何未经审批的写；删除类动作在动作
层记 ``DESTRUCTIVE``（``risk_for``）。

算法域写意图（``algorithm_manage``，INT-2470）已启用：定义 / 参数 / 参考参数 /
映射的 CRUD、批量导入与热重载，动作表与 body 字段白名单在
``algorithm_tools``（权限按动作收窄到 ``algorithm:definition_manage`` /
``algorithm:param_manage``，与网关真实路由一致）。热重载只重建配置缓存、
不改业务数据，失败按 ``UPSTREAM_ERROR`` 如实返回，不静默成功。

报告写工具（INT-2471）同属 ``kind='local'``：``report_generate`` 按动作映射到
平台既有生成 / Studio 写接口，``report_export`` 在网关内编排「解析文档 →
固定版本 → 建异步导出作业 → 轮询终态」，避免把二进制产物塞进工具结果。

探索-生成层（INT-2492）已实现并启用：``ui_tree`` / ``ui_action`` /
``api_spec`` 的口径在 ``ui_exploration``，执行在
``agent_service/application/exploration_service.py``（设备租约 / 审批 /
预算 / 轨迹）。

其余意图工具在本注册表**预留名称与 Schema**（``enabled=False``），调用返回
``TOOL_NOT_ENABLED``；实现分别归 M1 / M2 各域卡。预留名称进入 Skill
allowed-tools 校验与 tool_search 索引，启动时不会出现 ``UNKNOWN_TOOL``。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import (
    Any, Callable, Dict, List, NamedTuple, Optional, Sequence, Tuple,
)

from shared.agent_tools import contract as platform_contract_catalog
from shared.agent_tools import algorithm_tools
from shared.agent_tools import audio_tools, device_tools, driver_tools
from shared.agent_tools import evaluation_tools
from shared.agent_tools import report_tools
from shared.agent_tools import tag_group_tools
from shared.agent_tools import task_write_tools
from shared.agent_tools import testcase_tools as case_tools
from shared.agent_tools import testcase_write_tools as case_write_tools
from shared.agent_tools import ui_exploration
from shared.agent_tools.diagnostics import (
    DEFAULT_LOG_ROWS as LOG_DIAGNOSE_DEFAULT_MAX_ROWS,
    MAX_LOG_ROWS as LOG_DIAGNOSE_MAX_ROWS,
)
from shared.agent_tools.mcp_registry import TOOLS as MCP_TOOLS, get_tool
from shared.agent_tools.pagination import (
    PAGE_MIN,
    PER_PAGE_MAX,
    check_page_bounds,
)
from shared.models.common_enums import DeviceType

# ---------------------------------------------------------------- schema 辅助


from shared.agent_tools.intent_catalog import (
    ACTION_REQUIRED,
    ALGORITHM_DEFINITIONS_FILTERS,
    ALGORITHM_QUERY_ACTIONS,
    AUDIO_DURATION_BUCKETS,
    AUDIO_QUERY_ACTIONS,
    AUDIO_QUERY_PARAMS,
    CONDITIONAL_REQUIRED,
    DASHBOARD_QUERY_ACTIONS,
    DASHBOARD_QUERY_PARAMS,
    EVALUATION_MANAGE_ACTIONS,
    EVALUATION_QUERY_ACTIONS,
    INTENT_TOOLS,
    IntentTool,
    LOG_DIAGNOSE_ACTIONS,
    LOG_DIAGNOSE_ALL_ACTIONS,
    LOG_DIAGNOSE_LOCAL_ACTIONS,
    LOG_DIAGNOSE_PARAMS,
    LOG_DIAGNOSE_STATS_UNSUPPORTED_PARAMS,
    REPORT_COMPARE_ACTIONS,
    REPORT_COMPARE_MAX_REPORTS,
    REPORT_COMPARE_MIN_REPORTS,
    REPORT_COMPARE_TREND_PARAMS,
    REPORT_EXPORT_FORMATS,
    REPORT_GENERATE_ACTIONS,
    REPORT_PAGE_MIN,
    REPORT_PER_PAGE_MAX,
    REPORT_QUERY_ACTIONS,
    REPORT_QUERY_PARAMS,
    RISK_LEVELS,
    TASK_DOMAIN_STATS_GRANULARITIES,
    TASK_QUERY_ACTIONS,
    TASK_QUERY_PARAMS,
    TESTCASE_QUERY_ACTIONS,
    TESTCASE_QUERY_PARAMS,
    TESTCASE_VISIBILITY_VALUES,
    WRITE_RISK_LEVELS,
)


INTENT_TOOL_BY_NAME: Dict[str, IntentTool] = {t.name: t for t in INTENT_TOOLS}

# 已启用的工具集合（执行前判定；预留工具返回 TOOL_NOT_ENABLED）
ENABLED_TOOLS = frozenset(t.name for t in INTENT_TOOLS if t.enabled)

# Harness 级常驻工具：与具体 Skill 无关，激活任何 Skill 都保持可用
# （长期记忆读写只作用于调用者自己的私有记忆，不改变平台业务能力）。
# 组装与执行期范围校验都并上这个集合，否则「先激活业务 Skill 再用记忆」会被
# allowed-tools 拦掉。
ALWAYS_AVAILABLE_TOOLS = frozenset({'memory_search', 'memory_write'})

# 宿主语境专用工具：REST 端点在用（用例回填 / 批量标注匹配），但 Agent 侧
# 一律不暴露 —— 不进 tool_search 索引、platform_contract 不返回、解析层拒绝。
# 理由见 AUDIO_QUERY_ACTIONS 上方注释（INT-2530 / INT-2523 P1-1）：这类批量
# 读通道不做归属 / 可见性校验，模型可借用户 Authorization 越过行级可见性。
AGENT_UNEXPOSED_MCP_TOOLS: Dict[str, str] = {
    'audio_get_by_ids': '按 ID 批量读是宿主语境通道（不做归属校验），Agent 侧不可调用',
}

# 审计脱敏：这些工具的参数正文不落 agent_tool_call / 事件（§8.6：审计不落记忆
# 正文）。值替换成 {redacted, sha256, length}，模型侧仍有 args_hash 可追溯。
#
# 约束（INT-2560，INT-2559 P2-4）：进本表的工具**不得走通用审批链**。
# 通用审批链（Loop 提案 → agent_approval → 审批后执行 / 崩溃后重提案）拿
# ``record.arguments`` 去执行和重提案，而这里的参数已是 ``redact_for_audit``
# 之后的占位值 —— 通用链一旦拿到脱敏体，审批通过的「原文」会变成
# ``{redacted, sha256, length}``。故本表只登记自带提案原语的工具
# （``ToolGateway.proposal_capable``，当前仅 ``memory_write``：提案内容存
# artifact，审计记录只留哈希）。域写工具要脱敏，必须先有同款提案原语并
# 排除出通用审批链，否则不许登记到这里。
AUDIT_REDACTED_ARGUMENTS: Dict[str, Tuple[str, ...]] = {
    'memory_write': ('content',),
}


def redact_for_audit(name: str,
                     arguments: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """按工具名脱敏审计参数；未登记的工具原样返回。"""
    payload = dict(arguments or {})
    keys = AUDIT_REDACTED_ARGUMENTS.get(name)
    if not keys:
        return payload
    for key in keys:
        if key not in payload:
            continue
        value = payload[key]
        raw = value if isinstance(value, str) else json.dumps(
            value, ensure_ascii=False, sort_keys=True, default=str)
        payload[key] = {
            'redacted': True,
            'sha256': hashlib.sha256(raw.encode('utf-8')).hexdigest(),
            'length': len(raw),
        }
    return payload

# tool_search 索引：205 个 MCP 工具 + 意图工具（含 5 个预留名称）。
# MCP 与意图工具存在同名项（report_compare / report_export）：
# - 已启用的意图工具优先 —— 否则索引里留下的是 MCP 那条 1:1 写接口
#   （``POST /reports/compare`` 会落库生成报告，risk=WRITE、Schema 是 body 包），
#   模型按它调用会撞上意图 Schema 的 INVALID_ARGUMENTS，且语义上是写操作
#   （INT-2463：Agent 侧 report_compare 是只读组合工具）；
# - 未启用的意图工具（如 report_export）仍保留 MCP 条目（可直接调用）。
# 宿主语境工具（AGENT_UNEXPOSED_MCP_TOOLS）不计入索引。
_MCP_NAMES = frozenset(t['name'] for t in MCP_TOOLS)
_ENABLED_INTENT_NAMES = frozenset(t.name for t in INTENT_TOOLS if t.enabled)

TOOL_INDEX: List[dict] = [
    {'name': t['name'], 'description': t['description'],
     'inputSchema': t['inputSchema'], 'permissions': list(t['permissions']),
     'risk': 'READ' if t['method'] == 'GET' else 'WRITE', 'kind': 'mcp'}
    for t in MCP_TOOLS
    if t['name'] not in AGENT_UNEXPOSED_MCP_TOOLS
    and t['name'] not in _ENABLED_INTENT_NAMES
] + [
    {'name': t.name, 'description': t.description,
     'inputSchema': t.parameters, 'permissions': list(t.permissions),
     'risk': t.risk, 'kind': t.kind, 'enabled': t.enabled}
    for t in INTENT_TOOLS
    if t.name not in _MCP_NAMES or t.name in _ENABLED_INTENT_NAMES
]

TOOL_INDEX_BY_NAME: Dict[str, dict] = {t['name']: t for t in TOOL_INDEX}


# ---------------------------------------------------------------- 参数校验


_TYPE_CHECKS = {
    'string': lambda v: isinstance(v, str),
    'integer': lambda v: isinstance(v, int) and not isinstance(v, bool),
    'number': lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    'boolean': lambda v: isinstance(v, bool),
    'array': lambda v: isinstance(v, list),
    'object': lambda v: isinstance(v, dict),
}


def validate_arguments(schema: dict, arguments: Any) -> Optional[str]:
    """校验参数 Schema（required / type / enum）。返回错误文本或 None。

    只做意图工具契约必需的最小校验；目标 REST 端点仍会做 pydantic 二次校验。
    """
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        return '工具参数必须是对象'
    properties = schema.get('properties') or {}
    for name in schema.get('required') or ():
        if name not in arguments or arguments[name] is None:
            return f'缺少必填参数：{name}'
    for name, value in arguments.items():
        spec = properties.get(name)
        if spec is None:
            continue
        if value is None:
            continue
        expected = spec.get('type')
        if isinstance(expected, (list, tuple)):
            # 联合类型（如 sample_rate 的 string | number）：任一匹配即通过
            checkers = [_TYPE_CHECKS.get(t) for t in expected]
            if not any(c is not None and c(value) for c in checkers):
                return f'参数 {name} 类型应为 {" 或 ".join(expected)}'
        else:
            checker = _TYPE_CHECKS.get(expected)
            if checker is not None and not checker(value):
                return f'参数 {name} 类型应为 {expected}'
        enum = spec.get('enum')
        if enum and value not in enum:
            return f'参数 {name} 取值必须是 {"/".join(map(str, enum))} 之一'
        minimum = spec.get('minimum')
        maximum = spec.get('maximum')
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if minimum is not None and value < minimum:
                return f'参数 {name} 不能小于 {minimum}'
            if maximum is not None and value > maximum:
                return f'参数 {name} 不能大于 {maximum}'
    return None


def required_for_action(name: str, action: str) -> Tuple[str, ...]:
    """按动作返回条件必填参数（Schema 无法表达的部分）。"""
    return ACTION_REQUIRED.get(name, {}).get(action, ())


def conditional_required(name: str, action: str,
                         arguments: Dict[str, Any]) -> Tuple[str, ...]:
    """按「触发参数 → 连带必填」规则返回本次调用额外必填的参数。"""
    rules = CONDITIONAL_REQUIRED.get(name, {}).get(action, ())
    missing: List[str] = []
    for trigger, value, needed in rules:
        actual = arguments.get(trigger)
        if actual is None:
            continue
        if value != '*' and actual != value:
            continue
        missing.extend(p for p in needed if arguments.get(p) is None)
    return tuple(missing)


_REST_ACTION_MAP: Dict[str, Dict[str, str]] = {
    'task_query': TASK_QUERY_ACTIONS,
    'report_query': REPORT_QUERY_ACTIONS,
    'audio_query': AUDIO_QUERY_ACTIONS,
    'evaluation_query': EVALUATION_QUERY_ACTIONS,
    'algorithm_query': ALGORITHM_QUERY_ACTIONS,
    'testcase_query': TESTCASE_QUERY_ACTIONS,
    # log_diagnose 只有 search / stats 走 REST；diagnose 是本地下游聚合
    'log_diagnose': LOG_DIAGNOSE_ACTIONS,
    'dashboard_query': DASHBOARD_QUERY_ACTIONS,
}

# 非 GET 但语义只读的 REST 目标（INT-2560）：这四个端点用 POST 只是为了让
# 过滤条件走 JSON body（数组 / 嵌套字段），不产生任何副作用。
# 注册期风险断言据此放行 ``risk='READ'``；任何**新增**的 POST / PUT / PATCH /
# DELETE 映射若不在本表，就必须声明 WRITE / DESTRUCTIVE（fail-closed：宁可
# 多要求一次审批，也不让写操作按只读直发）。
READ_ONLY_NON_GET_TOOLS: Dict[str, str] = {
    'audio_get_by_md5': '按 MD5 批量查重：body 只承载 md5_list',
    'audio_folder_tree': '音频目录树：body 只承载目录过滤条件',
    'report_cases_search': '报告内用例搜索：body 只承载过滤 / 排序条件',
    'report_case_averages': '用例指标均值：body 只承载过滤条件',
}

# 动作级参数白名单：动作不支持的参数在工具层直接报错（服务端静默忽略）。
_ACTION_PARAM_TABLE: Dict[str, Dict[str, Tuple[str, ...]]] = {
    'task_query': TASK_QUERY_PARAMS,
    'log_diagnose': LOG_DIAGNOSE_PARAMS,
    'dashboard_query': DASHBOARD_QUERY_PARAMS,
}

# 本地工具：不直接解析为目标 REST（tool_search / platform_contract 纯本地；
# task_diagnose 与 log_diagnose.diagnose 组合多个只读接口，由 ToolGateway 执行）。
LOCAL_TOOL_NAMES = frozenset({'tool_search', 'platform_contract',
                              'task_diagnose', 'log_diagnose'})

# 写意图工具的动作级解析（INT-2468，M2）：三个域的动作表、参数白名单、
# 条件必填与 body 注入都在各自模块（testcase_write_tools / tag_group_tools /
# task_write_tools），本文件只做分发，不复制第二套动作口径。
WRITE_RESOLVERS: Dict[str, Any] = {
    'testcase_write': case_write_tools.resolve,
    'tag_group_manage': tag_group_tools.resolve,
    'task_run': task_write_tools.resolve,
    # 算法域写（INT-2470）：定义 / 参数 / 参考参数 / 映射 / 导入 / 热重载，
    # 动作表与 body 白名单在 ``algorithm_tools``。
    'algorithm_manage': algorithm_tools.resolve,
}

# 动作级权限 / 风险的分发：testcase_write / task_run 按动作表，tag_group_manage
# 还要看 target_kind 与 batch_action（见其模块的 permissions_for / risk_for）。
WRITE_ACTION_TABLES: Dict[str, Dict[str, Any]] = {
    'testcase_write': case_write_tools.ACTIONS,
    'task_run': task_write_tools.ACTIONS,
    'algorithm_manage': algorithm_tools.ACTIONS,
}


def _lookup_rest_tool(name: str) -> Optional[dict]:
    """按工具名取 REST 工具定义：MCP 注册表优先，其次用例域只读表。"""
    return get_tool(name) or case_tools.get_tool(name)


# 各写域模块的 Agent 专用写入口（不在外部 MCP 契约里，同形工具项）。
_WRITE_INTERNAL_TOOLS: Dict[str, dict] = {}
for _module in (case_write_tools, task_write_tools, tag_group_tools):
    _WRITE_INTERNAL_TOOLS.update(getattr(_module, 'INTERNAL_TOOLS', {}))


def _write_target_for(tool_name: str) -> Optional[dict]:
    """写动作的目标工具名 → 静态 REST 目标定义（MCP 优先，内部写入口兜底）。"""
    return _lookup_rest_tool(tool_name) or _WRITE_INTERNAL_TOOLS.get(tool_name)


def _write_action_target(spec: Any) -> Optional[dict]:
    """``WriteAction`` → 它的目标工具定义（无动作 / 目标缺失时返回 None）。"""
    if spec is None:
        return None
    return _write_target_for(spec.tool)


def _tag_group_target(action: str) -> Optional[dict]:
    """标签 / 分组写动作的静态目标：``batch_tag`` 单列，CRUD 按标签口径取。"""
    if action == 'batch_tag':
        return _write_target_for(tag_group_tools.BATCH_TAG_ACTION.tool)
    return _write_action_target(tag_group_tools.CRUD_ACTIONS.get(('tag', action)))


class DomainActionMap(NamedTuple):
    """一个意图工具的动作表与静态目标解析器（INT-2562）。

    写域（``evaluation_manage``）与 Agent 专用目标（``device_query`` 的 SPL
    子集）不在 ``_REST_ACTION_MAP`` 里，动作表放在各自的域模块。这里登记
    一次，注册期风险探针按本表自动枚举 —— 新增域卡不必再手改探针。
    """
    actions: Tuple[str, ...]
    target: Callable[[str], Optional[dict]]


# 意图工具名 → 域动作表（INT-2562）。新增 ``kind='intent_rest'`` 的域工具
# 时必须在此登记，否则 ``test_risk_probe_covers_every_rest_mapping`` 会判红：
# 未登记的域对风险探针不可见，写操作可以按只读直发、绕开审批链（INT-2559
# P1-1 的 fail-open 形态）。
DOMAIN_ACTION_MAPS: Dict[str, DomainActionMap] = {
    # 设备动作走 MCP GET 目标，SPL 动作走本模块的 Agent 专用只读目标；
    # ``rest_target`` 是执行期同一条解析（条件路由含 status_history）。
    'device_query': DomainActionMap(
        device_tools.DEVICE_QUERY_ACTION_NAMES,
        lambda action: device_tools.rest_target(action, {})),
    # 评估写动作：前 6 项在 MCP 注册表，后 2 项是 evaluation_tools 的
    # Agent 专用写目标（分类更新 / 删除）。
    'evaluation_manage': DomainActionMap(
        tuple(evaluation_tools.EVALUATION_MANAGE_ACTIONS),
        evaluation_tools.rest_target),
    # 音频写（INT-2467）：动作 → 共享 MCP 注册表的写工具名，静态目标直接查表。
    'audio_import': DomainActionMap(
        tuple(audio_tools.AUDIO_IMPORT_ACTIONS),
        lambda action: _write_target_for(
            audio_tools.AUDIO_IMPORT_ACTIONS.get(action, ''))),
    'audio_annotate': DomainActionMap(
        tuple(audio_tools.AUDIO_ANNOTATE_ACTIONS),
        lambda action: _write_target_for(
            audio_tools.AUDIO_ANNOTATE_ACTIONS.get(action, ''))),
    # 设备控制（INT-2467）：动作 → MCP 写工具名。
    'device_control': DomainActionMap(
        tuple(device_tools.DEVICE_CONTROL_ACTIONS),
        lambda action: _write_target_for(
            device_tools.DEVICE_CONTROL_ACTIONS.get(action, ''))),
    # SPL 校准（INT-2467）：动作表本身就是静态目标定义。
    'spl_calibrate': DomainActionMap(
        tuple(device_tools.SPL_CALIBRATE_TARGETS),
        lambda action: device_tools.SPL_CALIBRATE_TARGETS.get(action)),
    # 用例 / 任务写（INT-2468）：动作 → ``WriteAction.tool``，内部写入口兜底。
    'testcase_write': DomainActionMap(
        tuple(case_write_tools.ACTIONS),
        lambda action: _write_action_target(
            case_write_tools.ACTIONS.get(action))),
    'task_run': DomainActionMap(
        tuple(task_write_tools.ACTIONS),
        lambda action: _write_action_target(
            task_write_tools.ACTIONS.get(action))),
    # 标签 / 分组写（INT-2468）：batch_tag 单列，CRUD 按标签口径取静态目标。
    'tag_group_manage': DomainActionMap(
        tuple(tag_group_tools.ACTION_NAMES),
        _tag_group_target),
    # 算法写（INT-2470）：定义 / 参数 / 参考参数 / 映射 / 导入 / 热重载，
    # 目标全部取自 MCP 注册表的 ``algorithm_*`` 写工具（无内部写入口）。
    'algorithm_manage': DomainActionMap(
        tuple(algorithm_tools.ACTION_NAMES),
        lambda action: _write_action_target(
            algorithm_tools.ACTIONS.get(action))),
}


def rest_action_targets() -> List[Tuple[str, str, Optional[dict]]]:
    """所有映射到 REST 的意图动作：(意图工具名, 动作, 静态 REST 目标定义)。

    注册期风险探针的唯一事实源（INT-2562）：
    - ``_REST_ACTION_MAP``：只读业务域意图工具的动作表；
    - ``DOMAIN_ACTION_MAPS``：写域与 Agent 专用目标（``device_query`` 的设备 /
      SPL 动作、``evaluation_manage`` 的评估写动作）。

    新增域只需登记到 ``DOMAIN_ACTION_MAPS`` 就自动进入探针，不必再改测试。
    """
    rows: List[Tuple[str, str, Optional[dict]]] = []
    for name, mapping in _REST_ACTION_MAP.items():
        for action, target_name in mapping.items():
            rows.append((name, action, _lookup_rest_tool(target_name)))
    for name, domain in DOMAIN_ACTION_MAPS.items():
        for action in domain.actions:
            rows.append((name, action, domain.target(action)))
    return rows


def is_staging_smoke(name: str, arguments: Optional[Dict[str, Any]]) -> bool:
    """``task_run(mode=SMOKE)``：本地 staging 冒烟（不映射 REST）。"""
    return (name == 'task_run' and isinstance(arguments, dict)
            and str(arguments.get('mode') or '').upper() == 'SMOKE')


def validate_staging_smoke_arguments(arguments: Any) -> Optional[str]:
    """``task_run(mode=SMOKE)`` 的参数校验：driver_ref / case_ref 必填且互斥 action。"""
    if not isinstance(arguments, dict):
        return '工具参数必须是对象'
    if arguments.get('action') is not None:
        return 'mode=SMOKE 不能与 action 同时出现（普通任务写操作请去掉 mode）'
    missing = [name for name in ('driver_ref', 'case_ref')
               if not str(arguments.get(name) or '').strip()]
    if missing:
        return f'mode=SMOKE 缺少必填参数：{"、".join(missing)}'
    device_id = arguments.get('device_id')
    if device_id is not None:
        if isinstance(device_id, bool) or not isinstance(device_id, int) \
                or device_id <= 0:
            return 'mode=SMOKE 的 device_id 必须是正整数（租用设备 ID）'
    return None


def permissions_for(name: str,
                    arguments: Optional[Dict[str, Any]] = None
                    ) -> Optional[Tuple[str, ...]]:
    """按调用参数解析所需权限（OR 语义）；未知工具返回 None。

    绝大多数工具是「工具 = 一个权限域」，直接用工具级声明。``device_query``
    横跨 device / spl / digital_spl 三个域，工具级声明只表达可见性，调用时按
    ``action`` 收窄，避免持有 device:read 的用户读 SPL 映射（反之亦然）。
    ``evaluation_manage`` 同理：维度 / 分类 / 执行 / 分享四个权限域，按
    ``action`` 收窄，避免持有维度管理权限的用户删除分类或触发重评估。
    ``spl_calibrate`` 同理（物理域 create/update/delete/test_tone 与数字域
    四个码）；``device_control`` 各动作统一 device:control。
    M2 写意图工具同理按动作收窄（``task_run.start`` 要 ``task:execute``，
    ``task_run.merge`` 要 ``task:merge``；``tag_group_manage.delete`` 按
    target_kind 分别要 ``tag:delete`` / ``group:delete``），避免持有单一权限码
    的用户执行其它写动作。动作非法时回落到工具级权限，由解析层给出明确的
    action 错误。
    ``report_generate`` 同理：生成报告 vs Studio 起草 / 编辑 / 恢复是四个权限域，
    按 ``action`` 收窄，避免持有 report:create 的用户改 Studio 文档。
    动作非法时回落到工具级权限，由解析层给出明确的 action 错误。
    """
    tool = INTENT_TOOL_BY_NAME.get(name)
    if tool is None:
        if name in AGENT_UNEXPOSED_MCP_TOOLS:
            return None
        mcp = get_tool(name)
        return tuple(mcp['permissions']) if mcp is not None else None
    if isinstance(arguments, dict):
        action = arguments.get('action')
        by_action: Optional[Tuple[str, ...]] = None
        if is_staging_smoke(name, arguments):
            # staging 冒烟会操作租用设备（真机执行器接入后），与 ui_action 同
            # 权限域；mock 模式也要求设备控制权限，避免绕过设备租用门禁。
            return ('device:control',)
        if name == 'device_query':
            by_action = device_tools.action_permissions(action)
        elif name in ('device_control', 'spl_calibrate'):
            by_action = device_tools.write_action_permissions(name, action)
        elif name == 'evaluation_manage':
            by_action = evaluation_tools.action_permissions(action)
        elif name == 'tag_group_manage':
            by_action = tag_group_tools.permissions_for(action, arguments)
        else:
            actions = WRITE_ACTION_TABLES.get(name)
            if actions is not None and isinstance(action, str):
                spec = actions.get(action)
                if spec is not None:
                    by_action = tuple(spec.permissions)
        if by_action is not None:
            return by_action
    if name == 'report_generate' and isinstance(arguments, dict):
        by_action = report_tools.action_permissions(arguments.get('action'))
        if by_action is not None:
            return by_action
    return tuple(tool.permissions)


def risk_for(name: str,
             arguments: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """按调用参数解析工具风险（动作级优先）；未知工具返回 ``None``。

    写意图工具的工具级风险是 ``WRITE``（与方案 §6.1 表一致），但删除类动作
    （``testcase_write.delete`` / ``tag_group_manage.delete`` /
    ``batch_tag.rename_tag``）在动作层是 ``DESTRUCTIVE``。审批单与
    ``agent_tool_call.risk`` 记录动作级值，审批人能看到「这条提案会删什么」；
    审批门禁不变（WRITE / DESTRUCTIVE 都要先提案）。
    """
    tool = INTENT_TOOL_BY_NAME.get(name)
    if tool is None:
        return risk_of(name)
    if isinstance(arguments, dict):
        if name == 'tag_group_manage':
            by_action = tag_group_tools.risk_for(
                arguments.get('action'), arguments)
            if by_action is not None:
                return by_action
        else:
            actions = WRITE_ACTION_TABLES.get(name)
            if actions is not None:
                spec = actions.get(arguments.get('action')) \
                    if isinstance(arguments.get('action'), str) else None
                if spec is not None:
                    return spec.risk
    return tool.risk


# 本地实现的意图工具（不映射单一 REST）：tool_search / platform_contract 在网关
# 内部完成；report_compare 由 ToolGateway 组合只读 REST；report_generate /
# report_export 由 ToolGateway 按动作映射 / 编排（见模块 docstring）。
LOCAL_INTENT_TOOL_NAMES = frozenset(
    {'tool_search', 'platform_contract', 'report_compare', 'report_generate',
     'report_export', 'report_export_raw', 'driver_propose'})

# 写意图工具（INT-2467）：动作 → 目标 REST 由各域模块解析。执行前一律走
# INT-2466 的提案 + 审批 + 幂等；`driver_propose` 是本地工具（代码生成 + T2
# 验证），不映射 REST，故不在本表。
WRITE_ACTION_TOOL_NAMES = frozenset(
    {'audio_import', 'audio_annotate', 'device_control', 'spl_calibrate'})


def resolve_write_call(name: str, arguments: Dict[str, Any]
                       ) -> Tuple[Optional[dict], Optional[dict], Optional[str]]:
    """写意图工具 → ``(目标工具, 合并参数, 错误文本)``（域模块各自解析）。"""
    if name in ('audio_import', 'audio_annotate'):
        return audio_tools.resolve_call(name, arguments)
    if name == 'device_control':
        return device_tools.resolve_control_call(arguments)
    if name == 'spl_calibrate':
        return device_tools.resolve_spl_calibrate_call(arguments)
    return None, None, f'未知写工具：{name}'


def validate_write_arguments(name: str, arguments: Any) -> Optional[str]:
    """写工具的完整参数校验：Schema + 动作白名单 + 跨字段规则。

    提案阶段（Loop 落 ``agent_approval`` 之前）与审批后执行前用同一份口径，
    避免「提案时不校验、批准后才 422」。``driver_propose`` 的材料 / 能力画像
    校验在应用层（``driver_proposal_service``）执行，不在这里。
    """
    if name not in WRITE_ACTION_TOOL_NAMES:
        return None
    if arguments is not None and not isinstance(arguments, dict):
        return '工具参数必须是对象'
    if is_staging_smoke(name, arguments):
        return validate_staging_smoke_arguments(arguments)
    _tool, _merged, error = resolve_write_call(name, arguments or {})
    return error


def risk_of(name: str) -> Optional[str]:
    """工具风险：意图工具取声明值；MCP 工具 GET=READ、其余=WRITE。

    宿主语境专用 MCP 工具（``AGENT_UNEXPOSED_MCP_TOOLS``）返回 ``None``，
    与「两份注册表都查不到」同口径 —— 调用方按未注册 / 不可用 fail-closed。
    """
    tool = INTENT_TOOL_BY_NAME.get(name)
    if tool is not None:
        return tool.risk
    if name in AGENT_UNEXPOSED_MCP_TOOLS:
        return None
    mcp = get_tool(name)
    if mcp is None:
        return None
    return 'READ' if mcp['method'] == 'GET' else 'WRITE'


def _sample_rate_hz(value: Any) -> Optional[float]:
    """采样率入参归一到 Hz（数值）。无法解析返回 None。

    接受 48000 / "48000" / "48 kHz" / "48khz" / 48；无单位的纯数值 < 1000
    按 kHz 解释（与列表 REST 的 kHz 口径一致），≥ 1000 按 Hz。
    """
    if isinstance(value, bool):
        return None
    text = str(value).strip().lower().replace(' ', '')
    if not text:
        return None
    if text.endswith('khz'):
        number, multiplier = text[:-3], 1000.0
    elif text.endswith('hz'):
        number, multiplier = text[:-2], 1.0
    else:
        number, multiplier = text, None
    try:
        amount = float(number)
    except ValueError:
        return None
    if amount <= 0:
        return None
    if multiplier is not None:
        return amount * multiplier
    return amount * 1000.0 if amount < 1000 else amount


def _format_khz(hz: float) -> str:
    """Hz → 列表 REST 的 kHz 字符串口径（48000 → "48"，44100 → "44.1"）。"""
    return f'{hz / 1000:g}'


def _normalize_audio_query_arguments(action: str,
                                     merged: Dict[str, Any]) -> Optional[str]:
    """按动作归一 audio_query 参数，返回错误文本或 None。

    - 动作不支持的参数直接拒绝（服务端会静默忽略，放过去等于返回全量）；
    - ``sample_rate`` 统一归一：list 发 kHz 字符串，folder_tree 发 Hz 整数；
    - ``duration`` 只接受档位（short / medium / long）；
    - ``tags`` 在 list 只接受字符串（AND），对象 OR 只在 folder_tree 有效。
    """
    allowed = set(AUDIO_QUERY_PARAMS.get(action, ()))
    allowed |= set(required_for_action('audio_query', action))
    unknown = sorted(name for name in merged if name not in allowed)
    if unknown:
        return f'action={action} 不支持参数：{"、".join(unknown)}'

    if merged.get('sample_rate') is not None:
        hz = _sample_rate_hz(merged['sample_rate'])
        if hz is None:
            return (f'参数 sample_rate 无法解析：{merged["sample_rate"]}'
                    '（示例：48、48000、48 kHz）')
        merged['sample_rate'] = _format_khz(hz) if action == 'list' else int(hz)

    duration = merged.get('duration')
    if duration is not None and duration not in AUDIO_DURATION_BUCKETS:
        return (f'参数 duration 取值必须是 '
                f'{"/".join(AUDIO_DURATION_BUCKETS)} 之一（时长档位）')

    tags = merged.get('tags')
    if tags:
        for tag in tags:
            if isinstance(tag, dict):
                if action == 'list':
                    return ('参数 tags 在 list 只支持字符串数组（AND）；'
                            'OR 语义请用 folder_tree')
                if not str(tag.get('name') or '').strip():
                    return '参数 tags 对象必须含非空 name'
    return None


def _normalize_algorithm_query_arguments(action: str,
                                        merged: Dict[str, Any]
                                        ) -> Optional[str]:
    """按动作校验 algorithm_query 参数，返回错误文本或 None。

    网关查询 Schema 基类 ``extra='ignore'``：不认识的参数被静默丢弃，
    不会报错。工具层必须拦下「传了但不会生效」的组合，否则模型会把
    算法级 / 未过滤的结果当成目标作用域的回答。

    - ``definitions``：网关只认 ``status`` / ``group_id``，``algorithm_type``
      静默无效（``/definitions?algorithm_type=asr`` 仍返回全量）；
    - ``params``：``api_id`` 只在 ``param_type=api`` 时生效，``device_id``
      只在 ``param_type=device`` 时生效（网关对后者的冲突组合直接 400）。
    """
    if action == 'definitions' and merged.get('algorithm_type') is not None:
        supported = ' / '.join(ALGORITHM_DEFINITIONS_FILTERS)
        return (f'action=definitions 不支持 algorithm_type 过滤（网关只支持 {supported}，'
                '其余参数会被静默忽略）；需要按算法类型过滤请对返回行自行筛选')

    if action == 'params':
        param_type = merged.get('param_type')
        if merged.get('api_id') is not None and param_type != 'api':
            current = f'param_type={param_type}' if param_type else '未传 param_type'
            return ('参数 api_id 只在 param_type=api 时生效（当前 '
                    f'{current}），网关会静默忽略 api_id 并返回算法级原始行。'
                    '正确用法：param_type=api&api_id=<id>（可带 algorithm_type）')
        if merged.get('device_id') is not None and param_type not in (None, 'device'):
            return (f'参数 device_id 只支持 param_type=device（当前 param_type={param_type}）。'
                    '查 API 实例作用域请用 param_type=api&api_id=<id>')
    return None


def _normalize_testcase_query_arguments(action: str,
                                       merged: Dict[str, Any]
                                       ) -> Optional[str]:
    """按动作校验 testcase_query 参数，返回错误文本或 None。

    网关 TestCaseListQuery 基类 ``extra='ignore'``：不认识的过滤参数不会报错、
    只会返回全量，模型会把「没过滤」当成「没有匹配」。所以这里先拒掉动作
    不支持的参数（例如 ``status``——用例列表没有状态过滤），再补网关会 422
    的边界（``page`` < 1、``round_number`` < 1）提前给出可读错误。
    """
    allowed = set(TESTCASE_QUERY_PARAMS.get(action, ()))
    allowed |= set(required_for_action('testcase_query', action))
    unknown = sorted(name for name in merged if name not in allowed)
    if unknown:
        return f'action={action} 不支持参数：{"、".join(unknown)}'

    if action == 'round_ref_params':
        round_number = merged.get('round_number')
        if round_number is not None and (not isinstance(round_number, int)
                                         or isinstance(round_number, bool)
                                         or round_number < 1):
            return '参数 round_number 必须是 ≥ 1 的整数（轮次从 1 开始）'
    return None


def _normalize_action_arguments(name: str, action: str,
                               merged: Dict[str, Any]) -> Optional[str]:
    """按动作参数白名单拒绝「传了但不会生效」的参数。

    网关查询 Schema 基类 ``extra='ignore'``：不认识的参数被静默丢弃，
    不会报错。放过去会让模型把全量结果当成过滤结果（INT-2461）。
    """
    allowed = set(action_params(name, action) or ())
    unknown = sorted(key for key in merged if key not in allowed)
    if unknown:
        return (f'action={action} 不支持参数：{"、".join(unknown)}'
                '（网关会静默忽略这些参数）')
    return None


def action_params(name: str, action: str) -> Optional[Tuple[str, ...]]:
    """动作级参数白名单（含该动作的必填参数）；无此工具 / 动作返回 None。

    没有白名单的意图工具（audio_query / algorithm_query / report_query 等）
    返回 None，由各自的归一函数处理。
    """
    table = _ACTION_PARAM_TABLE.get(name)
    if table is None or action not in table:
        return None
    return tuple(table[action]) + required_for_action(name, action)


def _normalize_task_query_arguments(action: str,
                                    merged: Dict[str, Any]) -> Optional[str]:
    error = _normalize_action_arguments('task_query', action, merged)
    if error:
        return error
    granularity = merged.get('granularity')
    if granularity is not None and \
            granularity not in TASK_DOMAIN_STATS_GRANULARITIES:
        return (f'参数 granularity 取值必须是 '
                f'{"/".join(TASK_DOMAIN_STATS_GRANULARITIES)} 之一')
    return None


def _normalize_log_diagnose_arguments(action: str,
                                      merged: Dict[str, Any]) -> Optional[str]:
    """动作参数白名单；``max_rows`` 的上下界由参数 Schema 的
    minimum / maximum 统一校验（validate_arguments，本地 diagnose 同样经过）。"""
    return _normalize_action_arguments('log_diagnose', action, merged)


def _report_query_param_owners(name: str) -> Tuple[str, ...]:
    """参数在 report_query 里被哪些动作使用（含动作必填参数）。"""
    required = ACTION_REQUIRED.get('report_query', {})
    return tuple(action for action in REPORT_QUERY_ACTIONS
                 if name in REPORT_QUERY_PARAMS.get(action, ())
                 or name in required.get(action, ()))


def _normalize_report_query_arguments(action: str,
                                     merged: Dict[str, Any]) -> Optional[str]:
    """按动作校验 / 归一 report_query 参数，返回错误文本或 None。

    - 动作不支持的参数直接拒绝（网关查询 Schema ``extra='ignore'``，传错参数
      会被静默丢弃并返回全量）；报错追加该参数真正归属的动作，供模型自纠；
    - ``page`` / ``per_page`` 边界由 ``pagination.check_page_bounds`` 统一校验；
    - ``case_averages`` 的 ``report_id`` / ``task_id`` 二选一。
    """
    allowed = set(REPORT_QUERY_PARAMS.get(action, ()))
    allowed |= set(required_for_action('report_query', action))
    unknown = sorted(name for name in merged
                     if name not in allowed and merged[name] is not None)
    if unknown:
        hints = []
        for name in unknown:
            owners = _report_query_param_owners(name)
            if owners:
                hints.append(f'参数 {name} 只用于 {" / ".join(owners)}')
        suffix = f'（{"；".join(hints)}）' if hints else ''
        return f'action={action} 不支持参数：{"、".join(unknown)}{suffix}'

    if action == 'case_averages':
        if merged.get('report_id') is None and merged.get('task_id') is None:
            return ('action=case_averages 需要 report_id 或 task_id 之一'
                    '（接口按报告或任务聚合用例指标均值）')
        if merged.get('report_id') is not None and merged.get('task_id') is not None:
            return ('action=case_averages 的 report_id 与 task_id 只能二选一；'
                    '按报告聚合会从对比矩阵解析源任务集合，同时传任务口径会产生歧义')
    return None


def validate_report_compare(action: str,
                            arguments: Dict[str, Any]) -> Optional[str]:
    """校验 report_compare 的动作 / 参数组合，返回错误文本或 None。

    compare / secondary_compare：
    - ``report_ids`` 必填、元素为非零整数、去重后 2~10 个（平台对比至少 2 份）；
    - 其余参数只允许 trend 的三个时间 / 类型参数，传别的一律拒绝。
    trend：只允许 ``trend_type`` / ``metric`` / ``start_time`` / ``end_time``。
    """
    if action not in REPORT_COMPARE_ACTIONS:
        return f'action 取值必须是 {"/".join(REPORT_COMPARE_ACTIONS)} 之一'

    if action == 'trend':
        unknown = sorted(name for name in arguments
                         if name != 'action'
                         and name not in REPORT_COMPARE_TREND_PARAMS
                         and arguments[name] is not None)
        if unknown:
            return f'action=trend 不支持参数：{"、".join(unknown)}'
        return None

    unknown = sorted(name for name in arguments
                     if name != 'action' and name != 'report_ids'
                     and arguments[name] is not None)
    if unknown:
        return f'action={action} 不支持参数：{"、".join(unknown)}'

    raw_ids = arguments.get('report_ids')
    if not raw_ids:
        return f'action={action} 缺少必填参数：report_ids'
    if not isinstance(raw_ids, list):
        return '参数 report_ids 必须是整数数组'
    ids: List[int] = []
    for value in raw_ids:
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            return f'参数 report_ids 只能包含正整数报告 ID（收到 {value!r}）'
        if value in ids:
            return f'参数 report_ids 含重复报告 ID：{value}'
        ids.append(value)
    if len(ids) < REPORT_COMPARE_MIN_REPORTS:
        return (f'action={action} 至少需要 {REPORT_COMPARE_MIN_REPORTS} 个报告，'
                f'当前 {len(ids)} 个')
    if len(ids) > REPORT_COMPARE_MAX_REPORTS:
        return (f'action={action} 单次最多 {REPORT_COMPARE_MAX_REPORTS} 个报告，'
                f'当前 {len(ids)} 个；请分批对比')
    return None


def resolve_rest_call(name: str, arguments: Dict[str, Any]
                      ) -> Tuple[Optional[dict], Optional[dict], Optional[str]]:
    """把意图工具 / 长尾 MCP 工具解析为 ``(MCP 工具, 合并参数, 错误文本)``。

    - ``task_query`` / ``report_query`` / ``evaluation_query`` / ``audio_query`` /
      ``algorithm_query``：按 ``action`` 映射到对应 MCP 只读工具，去掉 ``action``
      后其余参数原样透传（路径 / 查询 / body 由共享构造器决定）；
    - ``device_query``：设备动作映射 MCP ``device_*`` GET 工具，SPL 动作映射
      ``device_tools`` 的 Agent 专用只读目标（该域没有对外 MCP 工具）；
    - ``evaluation_manage``：写动作映射 MCP ``evaluation_*`` 写工具（分类更新 /
      删除映射 ``evaluation_tools`` 的 Agent 专用写目标），由 ``evaluation_tools``
      做动作级参数校验与 body 白名单；
    - 音频 / 设备 / SPL 写意图工具（``audio_import`` / ``audio_annotate`` /
      ``device_control`` / ``spl_calibrate``）：由 ``resolve_write_call`` 交给
      各域模块解析；
    - M2 写意图工具（``testcase_write`` / ``tag_group_manage`` / ``task_run`` /
      ``algorithm_manage``）：
      交给各域模块的动作表解析（``WRITE_RESOLVERS``），动作级权限 / 风险 /
      条件必填 / body 注入都在那边；
    - 其他 MCP 工具名（tool_search 命中后直接调用）：原样透传参数；
    - 本地实现的工具（``LOCAL_INTENT_TOOL_NAMES``，含 ``report_compare``）不走
      REST 映射：返回错误文本，避免同名 MCP 的写接口被当成本地只读工具执行；
    - 未知名称或动作非法：返回错误文本，由 ToolGateway 收敛为普通失败结果。
    """
    if name == 'device_query':
        return device_tools.resolve_call(arguments or {})
    if name == 'evaluation_manage':
        # M2 写工具：动作表 / body 白名单 / 权限收窄都在 evaluation_tools，
        # 与只读工具的 _REST_ACTION_MAP 分开，避免写动作误入只读解析分支。
        return evaluation_tools.resolve_call(arguments or {})
    if name in WRITE_ACTION_TOOL_NAMES:
        return resolve_write_call(name, arguments or {})
    if is_staging_smoke(name, arguments):
        error = validate_staging_smoke_arguments(arguments or {})
        if error:
            return None, None, error
        return None, None, None
    write_resolver = WRITE_RESOLVERS.get(name)
    if write_resolver is not None:
        return write_resolver(arguments or {})
    if name in LOCAL_INTENT_TOOL_NAMES:
        return None, None, f'工具 {name} 由本地实现，不映射 REST 接口'
    mapping = _REST_ACTION_MAP.get(name)
    if mapping is not None:
        action = arguments.get('action')
        if name == 'log_diagnose' and action in LOG_DIAGNOSE_LOCAL_ACTIONS:
            return None, None, (
                'action=diagnose 由本地日志聚合执行（ToolGateway 组合 log_stats + '
                'log_list），不解析为目标 REST')
        if action not in mapping:
            return None, None, (
                f'action 取值必须是 {"/".join(mapping)} 之一')
        missing = [p for p in required_for_action(name, action)
                   if arguments.get(p) is None]
        missing.extend(conditional_required(name, action, arguments))
        if missing:
            return None, None, f'action={action} 缺少必填参数：{"、".join(missing)}'
        mcp = _lookup_rest_tool(mapping[action])
        if mcp is None:  # pragma: no cover - 注册表内部一致性防御
            return None, None, f'工具映射失效：{name}.{action}'
        if mcp['name'] in AGENT_UNEXPOSED_MCP_TOOLS:  # pragma: no cover - 同上
            return None, None, (
                f'工具 {mcp["name"]} 不在 Agent 可用通道内：'
                f'{AGENT_UNEXPOSED_MCP_TOOLS[mcp["name"]]}')
        merged = {k: v for k, v in arguments.items() if k != 'action'}
        # 分页边界：全部查询类意图工具同口径（Schema 的 minimum / maximum 同源），
        # 网关本身对 page=0 / 超大 per_page 不报错（INT-2552）。
        bounds_error = check_page_bounds(action, merged)
        if bounds_error:
            return None, None, bounds_error
        if name == 'audio_query':
            normalize_error = _normalize_audio_query_arguments(action, merged)
            if normalize_error:
                return None, None, normalize_error
        if name == 'algorithm_query':
            normalize_error = _normalize_algorithm_query_arguments(action, merged)
            if normalize_error:
                return None, None, normalize_error
        if name == 'testcase_query':
            normalize_error = _normalize_testcase_query_arguments(action, merged)
            if normalize_error:
                return None, None, normalize_error
        if name == 'task_query':
            normalize_error = _normalize_task_query_arguments(action, merged)
            if normalize_error:
                return None, None, normalize_error
        if name == 'log_diagnose':
            normalize_error = _normalize_log_diagnose_arguments(action, merged)
            if normalize_error:
                return None, None, normalize_error
        if name == 'dashboard_query':
            normalize_error = _normalize_action_arguments(name, action, merged)
            if normalize_error:
                return None, None, normalize_error
        if name == 'report_query':
            normalize_error = _normalize_report_query_arguments(action, merged)
            if normalize_error:
                return None, None, normalize_error
        return mcp, merged, None
    if name in AGENT_UNEXPOSED_MCP_TOOLS:
        return None, None, (
            f'工具 {name} 不在 Agent 可用通道内：'
            f'{AGENT_UNEXPOSED_MCP_TOOLS[name]}')
    mcp = get_tool(name)
    if mcp is not None:
        return mcp, dict(arguments), None
    return None, None, f'未知工具：{name}'


def tool_search(query: str, permissions: Sequence[str], limit: int = 10) -> dict:
    """按关键词检索工具索引；只返回当前权限可用的工具 Schema。"""
    from shared.agent_tools.search import search
    return search(query, permissions, limit=limit)


def platform_contract(query: str = '', section: str = 'all') -> dict:
    """平台口径查询；工具名精确命中时直接返回该工具 Schema。"""
    query = (query or '').strip()
    if query in INTENT_TOOL_BY_NAME:
        tool = INTENT_TOOL_BY_NAME[query]
        return {'query': query, 'tool': _serialize_intent(tool)}
    if query in {t['name'] for t in MCP_TOOLS} \
            and query not in AGENT_UNEXPOSED_MCP_TOOLS:
        mcp = next(t for t in MCP_TOOLS if t['name'] == query)
        return {'query': query, 'tool': {
            'name': mcp['name'], 'description': mcp['description'],
            'inputSchema': mcp['inputSchema'],
            'permissions': list(mcp['permissions']),
            'risk': 'READ', 'kind': 'mcp', 'enabled': True}}
    result = platform_contract_catalog.lookup(query, section)
    if query:
        # 工具匹配复用 tool_search 索引（MCP + 意图工具），口径与检索一致
        from shared.agent_tools.search import search
        result['tools'] = search(query, ('*',), limit=20)['tools']
    else:
        result['tools'] = [_serialize_intent(t) for t in INTENT_TOOLS]
    return result


def _serialize_intent(tool: IntentTool) -> dict:
    return {
        'name': tool.name, 'description': tool.description,
        'inputSchema': tool.parameters, 'risk': tool.risk,
        'permissions': list(tool.permissions), 'enabled': tool.enabled,
        'kind': tool.kind,
    }


__all__ = [
    'ACTION_REQUIRED', 'AGENT_UNEXPOSED_MCP_TOOLS', 'ALGORITHM_QUERY_ACTIONS',
    'ALWAYS_AVAILABLE_TOOLS',
    'AUDIO_QUERY_ACTIONS', 'AUDIT_REDACTED_ARGUMENTS',
    'CONDITIONAL_REQUIRED', 'DASHBOARD_QUERY_ACTIONS',
    'DASHBOARD_QUERY_PARAMS', 'DOMAIN_ACTION_MAPS', 'DomainActionMap',
    'ENABLED_TOOLS', 'EVALUATION_MANAGE_ACTIONS',
    'EVALUATION_QUERY_ACTIONS',
    'INTENT_TOOL_BY_NAME', 'INTENT_TOOLS', 'IntentTool',
    'LOCAL_INTENT_TOOL_NAMES', 'LOCAL_TOOL_NAMES', 'LOG_DIAGNOSE_ACTIONS',
    'LOG_DIAGNOSE_ALL_ACTIONS', 'LOG_DIAGNOSE_DEFAULT_MAX_ROWS',
    'LOG_DIAGNOSE_LOCAL_ACTIONS', 'LOG_DIAGNOSE_MAX_ROWS',
    'LOG_DIAGNOSE_PARAMS', 'LOG_DIAGNOSE_STATS_UNSUPPORTED_PARAMS', 'MCP_TOOLS',
    'REPORT_COMPARE_ACTIONS', 'REPORT_COMPARE_MAX_REPORTS',
    'PAGE_MIN', 'PER_PAGE_MAX',
    'REPORT_COMPARE_MIN_REPORTS', 'REPORT_PAGE_MIN', 'REPORT_PER_PAGE_MAX',
    'REPORT_EXPORT_FORMATS', 'REPORT_GENERATE_ACTIONS',
    'REPORT_QUERY_ACTIONS', 'REPORT_QUERY_PARAMS', 'READ_ONLY_NON_GET_TOOLS',
    'RISK_LEVELS',
    'TASK_DOMAIN_STATS_GRANULARITIES',
    'TASK_QUERY_ACTIONS', 'TASK_QUERY_PARAMS', 'TESTCASE_QUERY_ACTIONS',
    'TESTCASE_QUERY_PARAMS', 'TESTCASE_VISIBILITY_VALUES', 'TOOL_INDEX',
    'TOOL_INDEX_BY_NAME', 'WRITE_ACTION_TABLES', 'WRITE_ACTION_TOOL_NAMES',
    'WRITE_RESOLVERS', 'WRITE_RISK_LEVELS',
    'action_params', 'conditional_required',
    'permissions_for', 'risk_for',
    'platform_contract', 'redact_for_audit',
    'required_for_action', 'resolve_rest_call', 'resolve_write_call',
    'rest_action_targets', 'risk_of',
    'tool_search', 'validate_arguments', 'validate_report_compare',
    'validate_write_arguments',
]
