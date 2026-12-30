# -*- coding: utf-8 -*-
"""意图工具目录（纯数据与 Schema 定义）。

从 ``intent_tools.py`` 拆出：Schema 辅助、``IntentTool`` 定义与全部静态
工具 / 动作表。校验、权限、REST 路由解析仍留在 ``intent_tools.py``，
两模块对外导出口径不变（行为不变）。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Sequence, Tuple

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
from shared.agent_tools.pagination import (
    PAGE_MIN,
    PER_PAGE_MAX,
)
from shared.models.common_enums import DeviceType

def _prop(kind, description: str, *, required: bool = False,
          enum: Optional[Sequence[str]] = None,
          items: Optional[dict] = None,
          minimum: Optional[int] = None,
          maximum: Optional[int] = None) -> dict:
    """构造参数 Schema；``kind`` 可以是单个类型或类型元组（联合类型）。"""
    prop_type = list(kind) if isinstance(kind, (list, tuple)) else kind
    prop: Dict[str, Any] = {'type': prop_type, 'description': description}
    if enum:
        prop['enum'] = list(enum)
    if items:
        prop['items'] = items
    if minimum is not None:
        prop['minimum'] = minimum
    if maximum is not None:
        prop['maximum'] = maximum
    if required:
        prop['x-required'] = True
    return prop


def _page_prop(description: str) -> dict:
    """``page`` 参数 Schema：下界与工具层共用 ``pagination.PAGE_MIN``。"""
    return _prop('integer', description, minimum=PAGE_MIN)


def _per_page_prop(description: str) -> dict:
    """``per_page`` 参数 Schema：上下界与工具层共用 ``pagination`` 常量。"""
    return _prop('integer', f'{description}，最大 {PER_PAGE_MAX}',
                 minimum=PAGE_MIN, maximum=PER_PAGE_MAX)


def _schema(properties: Dict[str, Any],
            required: Sequence[str] = ()) -> Dict[str, Any]:
    schema: Dict[str, Any] = {
        'type': 'object',
        'properties': dict(properties),
        'additionalProperties': False,
    }
    if required:
        schema['required'] = list(required)
    return schema


# ---------------------------------------------------------------- 工具定义

# 风险等级取值（与 ``agent_service.domain.enums.ToolRisk`` 同口径）。
# ``WRITE_RISK_LEVELS`` 是「需要审批」的两级，注册期测试按它校验 REST 写映射。
RISK_LEVELS: Tuple[str, ...] = ('READ', 'WRITE', 'DESTRUCTIVE')
WRITE_RISK_LEVELS = frozenset({'WRITE', 'DESTRUCTIVE'})


@dataclass(frozen=True)
class IntentTool:
    """一个意图级工具定义（风险 / 权限 / Schema / 实现状态）。"""

    name: str
    description: str
    parameters: Dict[str, Any]
    # 必填、无默认值（INT-2560 / INT-2559 P1-1）：risk 是「是否需要审批」的
    # 唯一声明。留默认 READ 会让漏写 risk 的新写工具在注册期被当成只读 ——
    # 不进提案、网关按只读放行、REST 按 POST 直发，绕开整条审批链。
    risk: str
    permissions: Tuple[str, ...] = ()
    enabled: bool = False
    kind: str = 'intent'  # intent | intent_rest | local | reserved

    def __post_init__(self) -> None:
        if self.risk not in RISK_LEVELS:
            raise ValueError(
                f'工具 {self.name} 的 risk 取值非法：{self.risk!r}'
                f'（必须是 {"/".join(RISK_LEVELS)} 之一）')

    @property
    def requires_approval(self) -> bool:
        return self.risk != 'READ'


# 任务只读动作 → MCP 工具名（复用同一份 1:1 Schema 与 REST 路径）
TASK_QUERY_ACTIONS: Dict[str, str] = {
    'list': 'task_list',
    'detail': 'task_get',
    'progress': 'task_get_progress',
    'stats': 'task_get_stats',
    'domain_stats': 'task_stats',
    'case_detail': 'task_get_case_detail',
    'case_results': 'task_get_case_results',
    'labs': 'task_get_labs',
}

# 各动作可用的可选参数（动作独立口径，INT-2461）。
# 网关查询 Schema 基类 APIModel 是 ``extra='ignore'``：未声明的参数被静默
# 丢弃，放过去会让模型把「全量」当成「过滤结果」，因此在工具层直接拒绝。
# list 的过滤字段与网关 TaskListQuery 逐字一致（api_gateway/schemas/task.py）。
TASK_QUERY_PARAMS: Dict[str, Tuple[str, ...]] = {
    # tags / device_ids / case_ids 为数组过滤（网关按多值查询串解析，支持重复参数
    # 或逗号分隔）：tags 为 AND 语义，device_ids / case_ids 为 OR 语义。
    'list': ('search', 'status', 'execution_status', 'evaluation_status',
             'algorithm_type', 'start_date', 'end_date', 'favorite', 'deleted',
             'merged', 'cherry_pick', 'merge_type', 'visibility', 'stats',
             'tags', 'device_ids', 'case_ids', 'page', 'per_page'),
    'detail': (),
    'progress': (),
    'stats': (),
    # GET /api/v1/tasks/stats 的 TaskDomainStatsQuery 只有 granularity
    'domain_stats': ('granularity',),
    'case_detail': (),
    'case_results': (),
    'labs': (),
}

# 任务域聚合统计的分桶粒度（TaskDomainStatsQuery.granularity 的接口取值，
# 非法值由 task_service 返回 400）。
TASK_DOMAIN_STATS_GRANULARITIES: Tuple[str, ...] = (
    'day', 'week', 'month', 'year')

# 日志诊断动作 → MCP 只读工具（INT-2461）。
# ``diagnose`` 不映射 REST：它是本地聚合（日志统计 + 错误日志行 → 来源归因），
# 由 ToolGateway 组合执行，见 ``LOG_DIAGNOSE_LOCAL_ACTIONS``。
LOG_DIAGNOSE_ACTIONS: Dict[str, str] = {
    'search': 'log_list',
    'stats': 'log_stats',
}
LOG_DIAGNOSE_LOCAL_ACTIONS: Tuple[str, ...] = ('diagnose',)
LOG_DIAGNOSE_ALL_ACTIONS: Tuple[str, ...] = (
    tuple(LOG_DIAGNOSE_ACTIONS) + LOG_DIAGNOSE_LOCAL_ACTIONS)
# 各动作可用的可选参数（对齐 LogListQuery / LogStatsQuery 的真实字段）。
# stats 端点没有 test_case_id / page / per_page，工具层不声明。
# diagnose 额外接受取样上限（默认 / 上限取自 diagnostics 模块，Schema 用
# minimum / maximum 校验，不支持静默截断）。
LOG_DIAGNOSE_PARAMS: Dict[str, Tuple[str, ...]] = {
    'search': ('keyword', 'level', 'module', 'category', 'task_id',
               'test_case_id', 'start_time', 'end_time', 'page', 'per_page'),
    'stats': ('keyword', 'level', 'module', 'category', 'task_id',
              'start_time', 'end_time'),
    'diagnose': ('keyword', 'level', 'module', 'category', 'task_id',
                 'test_case_id', 'start_time', 'end_time', 'max_rows'),
}

# ``diagnose`` 里只作用于日志取样、不能进入级别统计的参数（INT-2461 P2）：
# ``GET /api/v1/logs/stats`` 的 ``LogStatsQuery`` 没有 ``test_case_id``
# （``APIModel`` 是 ``extra='ignore'``，会静默丢弃）。若整体带进
# ``stats_filters``，统计值会被误标成「按用例过滤」，实际是任务 / 全局口径；
# 因此该参数只进 ``list_filters``，诊断输出的 ``notes`` 写明统计口径。
LOG_DIAGNOSE_STATS_UNSUPPORTED_PARAMS: Tuple[str, ...] = ('test_case_id',)

# 首页统计只读动作 → MCP 工具名（INT-2461；缓存刷新是写侧，留 M2）
DASHBOARD_QUERY_ACTIONS: Dict[str, str] = {
    'details': 'home_stats_details',
    'summary': 'home_stats_summary',
}
DASHBOARD_QUERY_PARAMS: Dict[str, Tuple[str, ...]] = {
    'details': (),
    'summary': (),
}

# 报告只读动作 → MCP 工具名（INT-2463 扩全字段）
#
# 覆盖卡面「三类报告事实 / 指标 / 用例 / 统计 / 进度 / 页签计数」：
# list / detail / by_task 取报告事实与指标矩阵，cases / cases_search 取用例与
# 异常下钻，case_averages 取用例级指标均值，statistics 取维度统计，
# tab_counts 取页签计数，progress 取生成进度。
#
# 刻意不放进来：
# - ``report_statistics_trend``：趋势按方案 §4.3 / §6.1 归 ``report_compare``
#   的 ``trend`` 动作（同一个 MCP 工具不挂两个意图动作，避免双口径）；
# - ``report_statistics_report`` / ``report_export_get`` / ``report_export``：
#   返回二进制文件流（csv/excel/pdf/html），工具层只承载 JSON，二进制通道
#   由产品页下载（mcp_registry 顶部的「非 JSON 文本通道」边界）；
# - ``report_cases_logs`` / ``logs/download``：用例日志下载同上；
# - ``report_compare`` / ``report_secondary_compare``：POST 会落库生成新报告，
#   属写操作，Agent 侧改走只读组合工具 ``report_compare``（见下方注释）。
REPORT_QUERY_ACTIONS: Dict[str, str] = {
    'list': 'report_list',
    'detail': 'report_get',
    'by_task': 'report_by_task',
    'tab_counts': 'report_tab_counts',
    'statistics': 'report_statistics',
    'progress': 'report_progress',
    'cases': 'report_cases',
    'cases_search': 'report_cases_search',
    'case_averages': 'report_case_averages',
}

# 报告只读动作的可用参数（动作独立口径）。
# 动作不支持的参数在工具层直接报错：网关查询 Schema 基类 ``extra='ignore'``，
# 传错参数会被**静默丢弃**并返回全量，模型会把「全量」当成「过滤结果」
# （INT-2529 / INT-2524 同型教训）。
#
# 参数名逐字对齐网关查询 Schema（api_gateway/schemas/report.py）：
# - ``ReportListQuery``：page / per_page / keyword / report_type（别名 type）/
#   status / task_id / algorithm_type / start_time / end_time / favorite /
#   deleted；``sort_by`` / ``order`` 网关不往 gRPC 传，故不暴露；
# - ``ReportCaseListQuery``：page / per_page / keyword / category；
#   **``tags`` 不暴露**——本接口（报告用例列表）网关只取查询串首值（字符串），
#   pydantic 要求 List[str]，带 tags 恒 400（实测），带标签过滤请走
#   ``cases_search``（JSON body）。注意任务列表 ``GET /api/v1/tasks`` 已按多值
#   查询串解析 tags / device_ids / case_ids（见 TASK_QUERY_PARAMS），两者口径不同；
# - ``ReportStatisticsQuery``：dimension / start_time / end_time / algorithm_type；
# - ``ReportSearchCasesRequest`` / ``GetCaseAveragesRequest``：POST body，
#   字段名与 REST 逐字一致。
REPORT_QUERY_PARAMS: Dict[str, Tuple[str, ...]] = {
    'list': ('page', 'per_page', 'keyword', 'report_type', 'status', 'task_id',
             'algorithm_type', 'start_time', 'end_time', 'favorite', 'deleted'),
    'detail': (),
    'by_task': (),
    'tab_counts': ('keyword', 'favorite', 'deleted'),
    'statistics': ('dimension', 'start_time', 'end_time', 'algorithm_type'),
    'progress': (),
    'cases': ('report_id', 'page', 'per_page', 'keyword', 'category'),
    'cases_search': ('report_id', 'keyword', 'category', 'categories', 'tags',
                     'include_untagged', 'metrics', 'sort_by', 'sort_metric',
                     'sort_resource', 'sort_order', 'page', 'per_page'),
    'case_averages': ('report_id', 'task_id', 'category', 'categories', 'tags',
                      'include_untagged'),
}

# 分页边界：网关对 page=0 与超大 per_page **不报错**（实测 page=0 返回首页、
# per_page=1000 一次返回全量），放过去会让模型用一次调用拉全表。
# 常量集中在 ``shared.agent_tools.pagination``（INT-2552 起全部查询类意图工具
# 与 Schema 共用同一份）；这里保留报告域先落地时的旧名，指向同一对象。
REPORT_PAGE_MIN = PAGE_MIN
REPORT_PER_PAGE_MAX = PER_PAGE_MAX

# 报告对比的只读动作（INT-2463，本地组合实现，见模块 docstring）
# - ``compare``：按报告 ID 逐个读权威字段并排（任意报告类型）；
# - ``secondary_compare``：二次对比，源报告必须是平台已有的对比 / 二次对比报告；
# - ``trend``：统计趋势序列（映射 MCP ``report_statistics_trend``，GET 只读）。
REPORT_COMPARE_ACTIONS: Tuple[str, ...] = (
    'compare', 'secondary_compare', 'trend')

REPORT_COMPARE_TREND_PARAMS: Tuple[str, ...] = (
    'trend_type', 'metric', 'start_time', 'end_time')

# 一次并排的报告数量上限：平台对比报告按 2~N 个任务聚合，这里取 10 作为
# 单次上下文可承载的上限，超过请分批（多轮对比结果由 artifact 承载）。
REPORT_COMPARE_MAX_REPORTS = 10
REPORT_COMPARE_MIN_REPORTS = 2

# 报告写动作 / 导出格式（INT-2471，M2）：动作表、动作级权限、body 白名单在
# ``report_tools``，此处别名只供注册表与调用方按同一份口径读取。
REPORT_GENERATE_ACTIONS: Dict[str, str] = report_tools.REPORT_GENERATE_ACTIONS
REPORT_EXPORT_FORMATS: Tuple[str, ...] = report_tools.REPORT_EXPORT_FORMATS

# 音频只读动作 → MCP 工具名（映射 MCP audio_* 只读子集，INT-2458）
#
# INT-2530（INT-2523 P1-1）：不暴露 ``by_ids``。该动作是无归属校验的批量读
# 通道（INT-564 规划师裁定为宿主语境专用：用例回填 / 批量标注匹配），而 Agent
# 工具调用沿用**用户自己的** Authorization，不是宿主语境——有 ``audio:read``
# 的用户即可用任意 id 枚举他人 ``private`` 音频的元数据 / 标签 / 标注。
# 宿主侧 REST ``/api/v1/audios/by-ids`` 行为不变，只是不进 Agent 动作表，
# 见 ``AGENT_UNEXPOSED_MCP_TOOLS``。
AUDIO_QUERY_ACTIONS: Dict[str, str] = {
    'list': 'audio_list',
    'detail': 'audio_get',
    'by_md5': 'audio_get_by_md5',
    'tags': 'audio_list_tags',
    'folder_tree': 'audio_folder_tree',
    'features': 'audio_features',
    'quality': 'audio_quality',
    'algorithms': 'audio_get_algorithms',
    'playback_history': 'audio_playback_history',
}

# 各动作可用的可选参数（动作独立口径）。
# 动作不支持的参数在工具层直接报错——服务端对这些参数是静默忽略的，
# 放过去会让模型把「全量」当成「过滤结果」。
AUDIO_QUERY_PARAMS: Dict[str, Tuple[str, ...]] = {
    'list': ('keyword', 'page', 'per_page', 'format', 'audio_type',
             'sample_rate', 'duration', 'tags', 'direction',
             'algorithm_type', 'visibility'),
    'detail': (),
    'by_md5': (),
    'tags': (),
    'folder_tree': ('keyword', 'format', 'audio_type', 'sample_rate',
                    'duration', 'tags', 'direction', 'algorithm_type',
                    'parent_path', 'depth'),
    'features': (),
    'quality': (),
    'algorithms': (),
    'playback_history': ('page', 'per_page'),
}

# 时长过滤只认档位（audio_service/_audio_query_filters._DURATION_BUCKETS）：
# short ≤30s、medium 30~300s、long >300s；传区间字符串会被服务端静默忽略。
AUDIO_DURATION_BUCKETS: Tuple[str, ...] = ('short', 'medium', 'long')

# 评估只读动作 → MCP 工具名（INT-2462）。
# 评分口径 / 可见性 / 输入输出参数都是维度详情的字段，不另设端点；
# 健康探测与维度选项属维护 / UI 下拉数据源，M1 未开放为意图动作。
EVALUATION_QUERY_ACTIONS: Dict[str, str] = {
    'dimensions': 'evaluation_dimension_list',
    'dimension': 'evaluation_dimension_get',
    'categories': 'evaluation_category_list',
}

# 评估写动作 → 目标工具名（INT-2469，M2 写域卡）：动作表 / 权限收窄 / body
# 白名单在 ``evaluation_tools``，此处别名只供注册表与调用方按同一份口径读取。
EVALUATION_MANAGE_ACTIONS: Dict[str, str] = (
    evaluation_tools.EVALUATION_MANAGE_ACTIONS)

# 用例只读动作 → 工具名（INT-2460）。
# list / detail 直接复用 MCP 只读工具；统计 / 轮次参考参数 / 导出作业状态 /
# 刷新状态在网关有只读路由但外部 MCP 表未登记，取
# ``testcase_tools.TESTCASE_READ_TOOLS``（同形工具项、同一构造器）。
TESTCASE_QUERY_ACTIONS: Dict[str, str] = {
    'list': 'testcase_list',
    'detail': 'testcase_get',
    'stats': 'testcase_stats',
    'round_ref_params': 'testcase_round_ref_params',
    'export_status': 'testcase_export_job_status',
    'refresh_status': 'testcase_refresh_status',
}

# 各动作可用的可选参数（动作独立口径）。网关 TestCaseListQuery 是
# ``extra='ignore'``，传不认识的参数不会报错、只会静默返回全量——工具层必须先拒。
# 注意：用例列表**没有** ``status`` 过滤（MCP ``testcase_list`` 声明的 ``status``
# 在网关被静默丢弃），状态相关属任务域；``view=tag`` 的标签聚合视图输出是
# camelCase 的另一套字段，本工具不收，标签口径走 tag-group Skill。
TESTCASE_QUERY_PARAMS: Dict[str, Tuple[str, ...]] = {
    'list': ('page', 'per_page', 'keyword', 'tag', 'group_id', 'algorithm_type',
             'dimension_id', 'lab_id', 'visibility', 'favorite', 'only_deleted',
             'include_deleted'),
    'detail': (),
    'stats': (),
    'round_ref_params': (),
    'export_status': (),
    'refresh_status': (),
}

# 用例列表可见性取值（网关 TestCaseListQuery.visibility，空=全部）
TESTCASE_VISIBILITY_VALUES: Tuple[str, ...] = ('shared', 'private')

# 用例可见性与回收站口径的接口取值见 ``contract.ENUMS``（单一事实源）。

# 算法只读动作 → MCP 工具名（INT-2464；写动作归 M2 algorithm_manage / 热重载）
# 逐条对应网关 GET /api/v1/algorithm/* 的只读路由（routes/algorithm_bp.py）。
ALGORITHM_QUERY_ACTIONS: Dict[str, str] = {
    'definitions': 'algorithm_definition_list',
    'definition': 'algorithm_definition_get',
    'definition_draft': 'algorithm_definition_draft_get',
    'groups': 'algorithm_group_list',
    'group': 'algorithm_group_get',
    'params': 'algorithm_param_list',
    'param': 'algorithm_param_get',
    'reference_params': 'algorithm_reference_param_list',
    'reference_param': 'algorithm_reference_param_get',
    'mappings': 'algorithm_mapping_list',
    'case_params': 'algorithm_case_param_list',
    'case_param': 'algorithm_case_param_get',
    'form_schema': 'algorithm_form_schema',
    'options': 'algorithm_options',
    'dimensions': 'algorithm_dimension_list',
    'dimension_params': 'algorithm_dimension_params',
}

# 算法定义列表的网关查询 Schema 只有 status / group_id
# （api_gateway/schemas/_algorithm_param_schemas.py AlgorithmListQuery，基类
# APIModel ``extra='ignore'``）：其余过滤参数会被静默丢弃。
ALGORITHM_DEFINITIONS_FILTERS: Tuple[str, ...] = ('status', 'group_id')

# 算法定义状态 / 参数作用域 / 映射源类型的接口取值见
# ``contract.ALGORITHM_*``（平台口径单一事实源），此处不再重复字面量。

# 动作的必填参数（参数 Schema 无法表达的条件必填）
ACTION_REQUIRED: Dict[str, Dict[str, Tuple[str, ...]]] = {
    'task_query': {
        'detail': ('task_id',),
        'progress': ('task_id',),
        'stats': ('task_id',),
        'case_detail': ('task_id', 'case_id'),
        'case_results': ('task_id', 'case_id'),
        'labs': ('task_id',),
    },
    'report_query': {
        'detail': ('report_id',),
        'by_task': ('task_id',),
        'progress': ('report_id',),
        'cases': ('report_id',),
        'cases_search': ('report_id',),
        # case_averages 是「report_id 或 task_id 二选一」，由
        # ``_normalize_report_query_arguments`` 做 one-of 校验：
        # 单列 report_id 会把「按任务查均值」误判为缺参。
    },
    # 参数名与目标 REST 逐字一致（ids / md5_list 直接作为请求体字段）：
    # 不在这里做改名映射，避免意图层与 REST 出现两套字段口径。
    'audio_query': {
        'detail': ('audio_id',),
        'by_md5': ('md5_list',),
        'features': ('audio_id',),
        'quality': ('audio_id',),
        'algorithms': ('audio_id',),
        'playback_history': ('audio_id',),
    },
    'evaluation_query': {
        'dimension': ('dim_id',),
    },
    'testcase_query': {
        'detail': ('tc_id',),
        'round_ref_params': ('tc_id', 'round_number'),
        'export_status': ('task_id',),
        'refresh_status': ('task_id',),
    },
    'algorithm_query': {
        'definition': ('algo_type',),
        'definition_draft': ('algo_type',),
        # 网关 GET /algorithm/reference-params 无 algorithm_type 直接 400
        'reference_params': ('algorithm_type',),
        'param': ('param_id',),
        'reference_param': ('param_id',),
        'case_param': ('param_id',),
        'group': ('group_id',),
        'form_schema': ('algo_type',),
        'dimensions': ('algo_type',),
        'dimension_params': ('dimension_id',),
    },
    # 设备 / SPL 只读动作（INT-2459）；动作表、参数白名单与动作级权限
    # 集中在 ``device_tools``，此处只登记条件必填，避免两套口径。
    'device_query': device_tools.DEVICE_QUERY_REQUIRED,
}

# 条件必填：同一动作下，某参数出现（或取到某值）时连带必填的参数。
# 结构：tool -> action -> ((触发参数, 触发值 | '*', 连带必填), ...)；
# '*' 表示「该参数出现即触发」。
# params 的三条护栏分两类：
# - param_type=api 必须带 api_id、device_id 必须带 algorithm_type 是网关校验，
#   缺参网关直接 400，工具层提前拦下省一次调用；
# - api_id 出现即要求 param_type：缺 param_type 时网关**不报错**，按默认
#   device 走算法级列表并静默忽略 api_id，返回的不是 API 作用域行。
# 取值冲突（param_type 非 api / 非 device）的详细报错见
# ``_normalize_algorithm_query_arguments``。
# mappings 的 device_id → algorithm_type 也只是工具层护栏：网关对不带
# algorithm_type 的 /mappings?device_id= 返回 200 + 空数组，**不会报错**，
# 放过去模型会把「没查到」当成「设备没有映射」。
CONDITIONAL_REQUIRED: Dict[str, Dict[str, Tuple[Tuple[str, str, Tuple[str, ...]], ...]]] = {
    'algorithm_query': {
        'params': (
            ('param_type', 'api', ('api_id',)),
            ('api_id', '*', ('param_type',)),
            ('device_id', '*', ('algorithm_type',)),
        ),
        'mappings': (
            ('device_id', '*', ('algorithm_type',)),
        ),
    },
}


INTENT_TOOLS: List[IntentTool] = [
    # ---------------- M0 已实现（3 个业务 + tool_search） ----------------
    IntentTool(
        name='platform_contract',
        description=('查询平台口径：服务与端口、接口前缀、枚举取值、权限码、'
                     '命名规则、工具 Schema。回答「平台怎么描述自己」时先查这里，'
                     '不要凭记忆编造接口、字段或权限码。'),
        parameters=_schema({
            'query': _prop('string', '关键词，如「任务状态」「报告类型」「权限码」'),
            'section': _prop('string', '限定检索范围',
                             enum=['all', 'services', 'endpoints', 'enums',
                                   'naming', 'conventions']),
        }),
        risk='READ', permissions=(), enabled=True, kind='local'),
    IntentTool(
        name='tool_search',
        description=('按关键词检索长尾工具并返回可直接调用的 Schema。'
                     '只调用返回结果中出现过的工具；未返回表示平台没有该能力。'),
        parameters=_schema({
            'query': _prop('string', '意图关键词，如「导出报告」「SPL 校准」「批量标注」',
                           required=True),
            'limit': _prop('integer', '返回条数上限（默认 10，最大 30）'),
        }, required=('query',)),
        risk='READ', permissions=(), enabled=True, kind='local'),
    IntentTool(
        name='task_query',
        description=('任务只读查询：列表（状态 / 执行状态 / 评估状态 / 时间 / 可见性 / '
                     '收藏 / 回收站 / 合并容器 / 标签 / 被测设备 / 被测用例过滤）、'
                     '详情、进度、用例统计、任务域聚合统计、用例详情 / 结果、实验室'
                     '关系。字段口径与 REST /api/v1/tasks 一致，不估算、不编造数值。'),
        parameters=_schema({
            'action': _prop('string', '查询动作', required=True,
                            enum=list(TASK_QUERY_ACTIONS)),
            'task_id': _prop('integer', '任务 ID（detail / progress / stats / 用例动作 / labs 必填）'),
            'case_id': _prop('string', '用例 ID（用例详情 / 结果动作必填）'),
            'search': _prop('string', '关键词过滤（list）'),
            'status': _prop('string', '任务状态过滤（list，取值见 platform_contract 的 task_status）'),
            'execution_status': _prop('string', '执行状态过滤（list）'),
            'evaluation_status': _prop('string', '评估状态过滤（list）'),
            'algorithm_type': _prop('string', '算法类型过滤（list）'),
            'start_date': _prop('string', '创建时间下界（list，ISO 8601）'),
            'end_date': _prop('string', '创建时间上界（list，ISO 8601）'),
            'favorite': _prop('boolean', '仅当前用户收藏（list）'),
            'deleted': _prop('boolean', '仅回收站（list）'),
            'merged': _prop('boolean', '仅合并容器任务（list）'),
            'cherry_pick': _prop('boolean', '仅挑选合并容器任务（list）'),
            'merge_type': _prop('string', '合并方式快捷筛选（list）',
                                enum=['whole', 'picked']),
            'visibility': _prop('string', '可见性过滤（list）',
                                enum=['shared', 'private']),
            'tags': _prop('array', '任务标签名过滤（list，AND 语义：多个标签需同时命中）',
                          items={'type': 'string'}),
            'device_ids': _prop('array', '被测设备 ID 过滤（list，OR 语义；字符串数组）',
                                items={'type': 'string'}),
            'case_ids': _prop('array', '被测用例 ID 过滤（list，OR 语义；字符串数组）',
                              items={'type': 'string'}),
            'stats': _prop('boolean', '返回合并容器统计块（list）'),
            'granularity': _prop('string', '趋势分桶粒度（domain_stats，默认 day）',
                                 enum=list(TASK_DOMAIN_STATS_GRANULARITIES)),
            'page': _page_prop('页码（list，默认 1）'),
            'per_page': _per_page_prop('每页条数（list）'),
        }, required=('action',)),
        risk='READ', permissions=('task:read',), enabled=True, kind='intent_rest'),
    IntentTool(
        name='task_diagnose',
        description=('任务失败诊断（只读聚合）：读真实执行进度 / 用例统计 / 失败用例，'
                     '并按任务拉取 ERROR / CRITICAL 日志做来源归因，输出带来源 ID 的'
                     '失败清单、日志行与重测建议。只读，不触发重跑、不改任务状态。'),
        parameters=_schema({
            'task_id': _prop('integer', '任务 ID', required=True),
            'case_id': _prop('string', '只诊断该用例（可选；不给则诊断全部失败用例）'),
            'keyword': _prop('string', '日志关键词过滤（可选）'),
        }, required=('task_id',)),
        risk='READ', permissions=('task:read', 'log:read'), enabled=True,
        kind='local'),
    IntentTool(
        name='log_diagnose',
        description=('日志只读查询与诊断：search 按级别 / 模块 / 任务 / 用例 / 时间'
                     '检索日志行，stats 取真实级别统计，diagnose 聚合错误日志的来源与'
                     '样本（带日志 ID）。不导出、不清除、不刷新。'),
        parameters=_schema({
            'action': _prop('string', '动作', required=True,
                            enum=list(LOG_DIAGNOSE_ALL_ACTIONS)),
            'keyword': _prop('string', '关键词过滤（三个动作都支持）'),
            'level': _prop('string', '日志级别（可逗号分隔多级别，如 error,critical）'),
            'module': _prop('string', '模块过滤（all = 不过滤）'),
            'category': _prop('string', '分类过滤（all = 不过滤）'),
            'task_id': _prop('integer', '任务 ID 过滤'),
            'test_case_id': _prop(
                'string', '用例 ID 过滤（search；按用例检索需同时带 task_id。'
                          'diagnose 只用它取样，级别统计不支持按用例过滤）'),
            'start_time': _prop('string', '开始时间（ISO 8601）'),
            'end_time': _prop('string', '结束时间（ISO 8601）'),
            'page': _page_prop('页码（search，默认 1）'),
            'per_page': _per_page_prop('每页条数（search，默认 50）'),
            'max_rows': _prop('integer',
                              f'diagnose 取样行数上限（默认 '
                              f'{LOG_DIAGNOSE_DEFAULT_MAX_ROWS}，最大 '
                              f'{LOG_DIAGNOSE_MAX_ROWS}）',
                              minimum=1, maximum=LOG_DIAGNOSE_MAX_ROWS),
        }, required=('action',)),
        risk='READ', permissions=('log:read',), enabled=True, kind='local'),
    IntentTool(
        name='dashboard_query',
        description=('首页统计只读查询：details 取用例 / 任务 / 设备 / 音频 / API / '
                     '报告 / 评估维度汇总，summary 取最近任务 / TOP 分组 / 设备在线'
                     '状态。数值原样来自接口；缓存刷新是写侧（M2），本工具不刷新。'),
        parameters=_schema({
            'action': _prop('string', '统计动作', required=True,
                            enum=list(DASHBOARD_QUERY_ACTIONS)),
        }, required=('action',)),
        risk='READ', permissions=('home:read',), enabled=True,
        kind='intent_rest'),
    IntentTool(
        name='report_query',
        description=('报告只读查询：列表（类型 / 状态 / 任务 / 算法 / 时间 / 收藏 / '
                     '回收站过滤）、详情（指标矩阵、设备 / API 统计、用例分类统计）、'
                     '按任务查、页签计数、维度统计、生成进度、用例列表 / 用例搜索、'
                     '用例指标均值。字段口径与 REST /api/v1/reports 一致，'
                     '数值一律取接口返回值，不重新计算、不四舍五入。'),
        parameters=_schema({
            'action': _prop('string', '查询动作', required=True,
                            enum=list(REPORT_QUERY_ACTIONS)),
            'report_id': _prop('integer', '报告 ID（detail / progress / cases / '
                                          'cases_search 必填；case_averages 需与 '
                                          'task_id 二选一）；list 不接受，查单份'
                                          '报告请用 detail'),
            'task_id': _prop('integer', '任务 ID（by_task 必填；case_averages 需与 '
                                        'report_id 二选一；list 可按任务过滤）'),
            'keyword': _prop('string', '关键词过滤（list / tab_counts / cases / '
                                       'cases_search）'),
            'report_type': _prop('string', '报告类型过滤（list）',
                                 enum=list(platform_contract_catalog.REPORT_TYPE_VALUES)),
            'status': _prop('string', '发布状态过滤（list），只表达 draft / published；'
                                      '生成进度看 progress 动作',
                            enum=list(platform_contract_catalog.REPORT_STATUS_VALUES)),
            'algorithm_type': _prop('string', '算法类型过滤（list / statistics）'),
            'start_time': _prop('string', '起始时间过滤（list / statistics，如 '
                                          '2026-10-01 或 ISO 8601）'),
            'end_time': _prop('string', '结束时间过滤（list / statistics，如 '
                                        '2026-11-30 或 ISO 8601）'),
            'favorite': _prop('boolean', '仅当前用户收藏（list / tab_counts）'),
            'deleted': _prop('boolean', '仅回收站软删除项（list / tab_counts）'),
            'dimension': _prop('string', '统计维度（statistics）',
                               enum=list(platform_contract_catalog.REPORT_STATISTICS_DIMENSIONS)),
            'page': _page_prop('页码，从 1 开始（list / cases / cases_search）'),
            'per_page': _per_page_prop('每页条数（list / cases / cases_search）'),
            'category': _prop('string', '用例分类过滤（cases / cases_search / '
                                        'case_averages；单分类）'),
            'categories': _prop('array', '用例分类多选过滤（cases_search / '
                                         'case_averages，与 category 并存时按 IN 过滤）',
                                items={'type': 'string'}),
            'tags': _prop('array', '标签过滤（cases_search / case_averages）；'
                                   'GET cases 不支持 tags（网关按字符串校验会 400）',
                          items={'type': 'string'}),
            'include_untagged': _prop('boolean', '未打标签用例口径（cases_search / '
                                                 'case_averages）：与 tags 同用时取'
                                                 '「命中标签 + 未打标签」并集，单独使用时'
                                                 '等于「只看未打标签用例」'),
            'metrics': _prop('array', '按指标名筛选用例（cases_search，用例 metrics 中'
                                      '包含该指标名）', items={'type': 'string'}),
            'sort_by': _prop('string', '用例排序字段（cases_search）',
                             enum=['name', 'category', 'createdat', 'metric']),
            'sort_metric': _prop('string', '按指标排序时的指标名（cases_search，'
                                           'sort_by=metric 时用）'),
            'sort_resource': _prop('string', '按指标排序时限定资源（cases_search，'
                                             '设备 / API 名，缺省聚合所有资源）'),
            'sort_order': _prop('string', '排序方向（cases_search）',
                                enum=['asc', 'desc']),
        }, required=('action',)),
        risk='READ', permissions=('report:read',), enabled=True, kind='intent_rest'),
    IntentTool(
        name='audio_query',
        description=('音频只读查询：列表 / 详情 / 按 MD5 查重 / 标签 / '
                     '目录树 / 特征分析 / 质量评估 / 已配算法 / 播放历史。'
                     '字段口径与 REST /api/v1/audios 一致，缺失就是缺失，不编造数值。'),
        parameters=_schema({
            'action': _prop('string', '查询动作', required=True,
                            enum=list(AUDIO_QUERY_ACTIONS)),
            'audio_id': _prop('integer', '音频 ID（detail / features / quality / '
                                         'algorithms / playback_history 必填）'),
            'md5_list': _prop('array', 'MD5 列表（by_md5 必填）',
                              items={'type': 'string'}),
            'keyword': _prop('string', '关键词过滤（list 匹配文件名 / 原名，'
                                       'folder_tree 额外匹配 asr_text）'),
            'page': _page_prop('页码（list / playback_history，默认 1）'),
            'per_page': _per_page_prop('每页条数（list / playback_history）'),
            'format': _prop('string', '音频格式过滤（list / folder_tree，如 wav / mp3）'),
            'audio_type': _prop('string', '音频类型过滤（list / folder_tree，如 dry / noise）'),
            'sample_rate': _prop(('string', 'number'),
                                 '采样率过滤（list / folder_tree）。可传 48、48000、'
                                 '"48 kHz"：工具统一按 Hz 归一，list 转 kHz 精确匹配，'
                                 'folder_tree 按 Hz ±100 容差'),
            'duration': _prop('string', '时长档位过滤（list / folder_tree），'
                                        '不是任意区间',
                              enum=list(AUDIO_DURATION_BUCKETS)),
            'tags': _prop('array', '标签过滤：list 只收字符串数组（AND）；'
                                   'folder_tree 另支持 {name, mode: "or"} 对象',
                          items={'type': ['string', 'object']}),
            'direction': _prop('string', '语种方向过滤（list / folder_tree）'),
            'algorithm_type': _prop('string', '算法类型过滤（list / folder_tree）'),
            'visibility': _prop('string', '可见性过滤（list）',
                                enum=['shared', 'private']),
            'parent_path': _prop('string', '目录树父路径（folder_tree，缺省为根）'),
            'depth': _prop('integer', '目录树展开深度（folder_tree，默认 1）'),
        }, required=('action',)),
        risk='READ', permissions=('audio:read',), enabled=True, kind='intent_rest'),

    # ---------------- M1 已实现（INT-2462 评估域只读） ----------------
    IntentTool(
        name='evaluation_query',
        description=('评估只读查询：维度列表（可按分类 / 关键词过滤、分页）、'
                     '维度详情（评分口径、可见性、输入输出参数、关联算法）、'
                     '评估分类列表。字段口径与 REST /api/v1/evaluation 一致，'
                     '评分口径解释必须引用接口返回原文，不得二次计算。'),
        parameters=_schema({
            'action': _prop('string', '查询动作', required=True,
                            enum=list(EVALUATION_QUERY_ACTIONS)),
            'dim_id': _prop('integer', '维度 ID（dimension 动作必填）'),
            'category_id': _prop('integer', '分类 ID 过滤（dimensions）'),
            'search': _prop('string', '关键词过滤（dimensions）'),
            'page': _page_prop('页码（dimensions，默认 1）'),
            'per_page': _per_page_prop('每页条数（dimensions）'),
        }, required=('action',)),
        risk='READ', permissions=('evaluation:read',), enabled=True,
        kind='intent_rest'),

    # ---------------- M1 已实现（INT-2460 用例 / 标签域只读） ----------------
    IntentTool(
        name='testcase_query',
        description=('用例只读查询：列表（关键词 / 标签 / 分组 / 算法 / 维度 / '
                     '实验室 / 可见性 / 收藏 / 回收站过滤、分页）、详情（含轮次配置 '
                     'config.rounds、评估维度、音频、参数）、统计、指定轮次参考参数、'
                     '导出作业状态、参考参数刷新状态。字段口径与 REST '
                     '/api/v1/testcases 一致，缺失就是缺失，不编造用例 ID、轮次或数值。'),
        parameters=_schema({
            'action': _prop('string', '查询动作', required=True,
                            enum=list(TESTCASE_QUERY_ACTIONS)),
            'tc_id': _prop('string', '用例 ID（detail / round_ref_params 必填）'),
            'round_number': _prop('integer', '轮次号，从 1 开始（round_ref_params 必填）'),
            'task_id': _prop('string', '作业 / 刷新任务 ID（export_status / '
                                       'refresh_status 必填）'),
            'page': _page_prop('页码（list，默认 1）'),
            'per_page': _per_page_prop('每页条数（list）'),
            'keyword': _prop('string', '关键词过滤（list，匹配用例名 / 描述）'),
            'tag': _prop('string', '标签名过滤（list）'),
            'group_id': _prop('string', '用例分组 ID 过滤（list）'),
            'algorithm_type': _prop('string', '算法类型过滤（list）'),
            'dimension_id': _prop('integer', '评估维度 ID 过滤（list）'),
            'lab_id': _prop('integer', '实验室 ID 过滤（list，含通用用例）'),
            'visibility': _prop('string', '可见性过滤（list）',
                                enum=list(TESTCASE_VISIBILITY_VALUES)),
            'favorite': _prop('boolean', '仅当前用户收藏（list）'),
            'only_deleted': _prop('boolean', '仅回收站（list）'),
            'include_deleted': _prop('boolean', '包含回收站（list）'),
        }, required=('action',)),
        risk='READ', permissions=('testcase:read',), enabled=True,
        kind='intent_rest'),
    IntentTool(
        name='testcase_generate',
        description=('由音频标注推导用例草案（**只读生成，不落库**）：复用音频标注的 '
                     '轮次 / 声压 / 播放设备与算法用例参数口径，产出可直接照抄到'
                     '「新建用例」的草案（含 config.rounds、algorithm_params、'
                     'evaluation.dimensions）。引用资源（算法类型 / 评估维度 / '
                     '播放设备 / 分组）先回源校验存在性，非法参数显式失败。草案'
                     '没有真实用例 ID，返回后不会写库；确认后创建请用 '
                     'testcase_write（提案 + 审批）。'),
        parameters=_schema({
            'audio_ids': _prop('array', '源音频 ID 列表（必填，单次最多 '
                                       f'{case_tools.MAX_GENERATE_AUDIOS} 条）',
                               items={'type': 'integer'}),
            'algorithm_type': _prop('string', '算法类型（用于挑选用例参数与标注 code）'),
            'device_type': _prop('string', '目标设备类型（缺省 http_api）',
                                 enum=[d.value for d in DeviceType]),
            'dimension_ids': _prop(
                'array', '评估维度列表：正整数 ID 或 {id, round_scope?, '
                         'device_type?} 对象（逐项校验存在性，非法项显式失败）',
                items={'type': ['integer', 'object']}),
            'dimension_round_scope': _prop(
                'string', '评估维度口径：single/per_round 逐轮、multi 多轮整体',
                enum=list(case_tools.ROUND_SCOPES)),
            'group_id': _prop('string', '目标用例分组 ID（校验存在性，仅回显不落库）'),
            'spl': _prop('number', '播放声压（显式值覆盖标注；缺省取标注，'
                                   '标注没有按 65.0）'),
            'playback_device_id': _prop(
                'integer', '播放设备 ID（显式值覆盖标注，校验存在性；缺省取标注）'),
            'inherit_tags': _prop('boolean', '是否继承音频标签（默认 true）'),
        }, required=('audio_ids',)),
        risk='READ', permissions=('testcase:read',), enabled=True,
        kind='local'),

    # ---------------- 探索-生成层（INT-2492，M2 已实现并启用） ----------------
    # 权限码口径（INT-2501）：一律取 RBAC 事实源
    # （scripts/seed.py（rbac 段））与同能力 MCP 工具
    # （mcp_registry.py）实际使用的码，多码按 OR 判定；不自己拼不存在的码。
    # memory_write 只要求登录（记忆域无 RBAC 码，隔离由服务端构造路径 + 审批）；
    # driver_propose 在 INT-2467 用 device:update 作为持有者判定（RBAC 仍无独立
    # 驱动码），详见该工具定义处的注释。
    # 三个工具都是本地能力（kind='local'）：树裁剪 / diff / 预算 / 契约解析在
    # ``ui_exploration``，设备租约与执行在 ``exploration_service``；不经 REST 回源。
    IntentTool(
        name='ui_tree',
        description=('读取设备 UI 树（裁剪后最多 200 节点）：节点字段 id / text / '
                     'resource_id（无则 key）/ class / bounds / clickable / enabled，'
                     '附截图引用与上次快照 diff；不返回整页 XML / base64。'
                     '必须已租用并锁定设备；遇到登录 / 验证码 / 实名 / 支付页会以 '
                     'stop_reason 交回用户，不尝试绕过。'),
        parameters=_schema({
            'device_id': _prop('integer', '设备 ID', required=True),
            'max_nodes': _prop('integer', '节点上限（默认 200，硬上限 200）'),
            'include_screenshot': _prop('boolean', '是否返回截图引用（默认 true）'),
            'diff_with_last': _prop('boolean', '是否与上次快照 diff（默认 true）'),
        }, required=('device_id',)),
        risk='READ', permissions=('device:read',), enabled=True, kind='local'),
    IntentTool(
        name='ui_action',
        description=('设备 UI 动作（写，需审批）：TAP / LONG_PRESS / SWIPE / '
                     'INPUT_TEXT / BACK / HOME / WAIT。首个动作走审批，同一探索计划内'
                     '后续动作自动放行；每次动作返回新的树 diff 并写入 ui_trace.json。'
                     '卸载 / 重启 / 支付 / 删账号等破坏性动作一律拒绝（'
                     'DESTRUCTIVE_BLOCKED）；预算 30 个动作 / 5 分钟，超限以 BUDGET '
                     '停止。dry_run=true 只预演、不下发设备动作。'),
        parameters=_schema({
            'device_id': _prop('integer', '设备 ID', required=True),
            'action_type': _prop('string', '动作类型', required=True,
                                 enum=['TAP', 'LONG_PRESS', 'SWIPE', 'INPUT_TEXT',
                                       'BACK', 'HOME', 'WAIT']),
            'target': _prop('object', '目标元素定位（TAP / LONG_PRESS / INPUT_TEXT '
                                      '必填）：{id | resource_id | text}，须在最近一次 '
                                      'ui_tree 快照里存在'),
            'params': _prop('object', '动作参数：INPUT_TEXT 用 text；SWIPE 用 to_x / '
                                      'to_y；WAIT / LONG_PRESS 用 duration_ms'),
            'dry_run': _prop('boolean', '预演：返回预计树变化，不真正下发设备动作'),
            'validate': _prop('boolean', '只做目标 / 安全 / 预算校验，不下发动作'),
        }, required=('device_id', 'action_type')),
        risk='WRITE', permissions=('device:control',), enabled=True, kind='local'),
    IntentTool(
        name='api_spec',
        description=('解析 OpenAPI / gRPC proto / WebSocket 契约：输出端点、鉴权方式、'
                     '请求响应样例；**不做任何真实 API 调用**。契约内容以文本提供'
                     '（JSON / YAML / proto 文本），畸形契约返回明确错误。'),
        parameters=_schema({
            'content': _prop('string', '契约内容（JSON / YAML / proto 文本）',
                             required=True),
            'kind': _prop('string', '契约类型（缺省自动识别）',
                          enum=list(ui_exploration.CONTRACT_KINDS)),
            'endpoint': _prop('string', '只看匹配该子串的端点（方法 + 路径 / rpc 名）'),
            'source_ref': _prop('string', '契约来源标记（URL / 文件名，仅回显，'
                                          '不发起请求）'),
        }, required=('content',)),
        risk='READ', permissions=('api_config:read',), enabled=True, kind='local'),
    # ---------------- M1 已实现（INT-2490 长期记忆：文件树 + rg，无向量 RAG） ----------------
    # 权限口径：记忆域没有 RBAC 权限码（INT-2501 待规格名单），且隔离由服务端
    # 按登录身份构造路径 + 审批占位保证，因此两项都只要求登录（permissions 为空）。
    # 模型入参里没有任何 tenant / owner / 路径字段（§8.6.1）。
    IntentTool(
        name='memory_search',
        description=('检索长期记忆与 Skill references（rg 关键词检索，'
                     'tenant / owner 严格隔离，无向量 RAG）。只能看到调用者自己的'
                     '用户偏好与项目记忆；跨用户 / 跨租户返回空。细节一律以检索结果为准，'
                     '不编造记忆内容。'),
        parameters=_schema({
            'query': _prop('string', '检索关键词（按字面匹配，不是正则）',
                           required=True),
            'scope': _prop('string', '检索范围：USER 全部个人记忆 / '
                                     'PROJECT 单个项目 / SKILL_REFERENCES 共享只读知识',
                           enum=['USER', 'PROJECT', 'SKILL_REFERENCES']),
            'project_id': _prop('string', '项目标识（scope=PROJECT 必填）'),
            'limit': _prop('integer', '返回条数上限（受服务端上限约束）'),
        }, required=('query',)),
        risk='READ', permissions=(), enabled=True, kind='local'),
    IntentTool(
        name='memory_write',
        description=('写入用户偏好或项目规则（需审批）。只生成待审批提案，'
                     '审批通过后才会落盘；敏感信息（Key / 密码 / token / PII）'
                     '会被拦截或脱敏。只能写调用者自己的记忆目录。'),
        parameters=_schema({
            'section': _prop('string', '写入区段：用户偏好 / 项目规则 / 话题记录',
                             required=True,
                             enum=['USER_PROFILE', 'PROJECT_MEMORY', 'TOPIC']),
            'content': _prop('string', '要记住的内容（用户明确要求记住的事实，'
                                       '不得写入模型猜测）', required=True),
            'project_id': _prop('string', '项目标识（PROJECT_MEMORY / TOPIC 必填）'),
            'reason': _prop('string', '为什么值得长期记住（进审批信息，不落正文）'),
        }, required=('section', 'content')),
        risk='WRITE', permissions=(), enabled=True, kind='local'),

    # ---------------- 其余业务意图工具（预留，M1 / M2 实现） ----------------
    # INT-2467：音频 / 设备 / SPL / 驱动提案写工具已实现并启用（写路径一律
    # 先提案后审批，见 §5.2 / §9.4 与 INT-2466）。
    IntentTool(
        name='audio_import',
        description=('音频导入（写，需审批）：URL 导入、分片上传初始化 / 合并、'
                     'OSS 直传完成确认。分片二进制字节不经 Agent 通道（非 JSON '
                     '文本通道），Agent 只发起 / 收尾上传流程。'),
        parameters=_schema({
            'action': _prop('string', '导入动作', required=True,
                            enum=list(audio_tools.AUDIO_IMPORT_ACTIONS)),
            'url': _prop('string', '音频 URL（url_import 必填）'),
            'relative_path': _prop('string', '保留的原始目录路径（url_import）'),
            'audio_type': _prop('string', '音频类型（如 dry / noise）'),
            'body': _prop('object', '分片合并请求体（upload_merge 必填；'
                                     'MergeChunksRequest，至少含 file_id / task_id）'),
            'oss_key': _prop('string', 'OSS 对象键（confirm 必填）'),
            'upload_id': _prop('string', '上传会话 ID（confirm）'),
            'filename': _prop('string', '文件名（confirm 必填）'),
            'md5': _prop('string', '文件 MD5（confirm）'),
            'file_size': _prop('integer', '文件字节数（confirm）'),
            'duration': _prop('number', '时长（秒，confirm）'),
            'sample_rate': _prop('integer', '采样率 Hz（confirm）'),
            'tags': _prop('array', '标签列表（confirm）',
                          items={'type': 'string'}),
            'asr_text': _prop('string', 'ASR 文本（confirm）'),
        }, required=('action',)),
        risk='WRITE', permissions=audio_tools.AUDIO_IMPORT_PERMISSIONS,
        enabled=True, kind='intent_rest'),
    IntentTool(
        name='audio_annotate',
        description=('音频标注写入（写，需审批）：批量标注 / 附加标签、'
                     '单条元数据、单条算法配置。批量算法配置的网关路由被 '
                     '/{audio_id}/algorithms 遮蔽（URL 不可达），批量场景请逐个调用。'),
        parameters=_schema({
            'action': _prop('string', '标注动作', required=True,
                            enum=list(audio_tools.AUDIO_ANNOTATE_ACTIONS)),
            'audio_id': _prop('integer', '音频 ID（update_meta / set_algorithms 必填）'),
            'items': _prop('array', '批量标注项 [{audio_id, annotations?, tags?}]'
                                    '（batch_annotate 必填）',
                           items={'type': 'object'}),
            'algorithm_type': _prop('string', '算法类型（batch_annotate；'
                                              '取值以 algorithm options 为准）'),
            'refresh_test_cases': _prop('boolean', '是否联动刷新用例参数'
                                                   '（batch_annotate，默认 true）'),
            'metadata': _prop('object', '单条元数据字段（update_meta 必填；可用：'
                                        + '、'.join(audio_tools.AUDIO_METADATA_FIELDS)
                                        + '；tags 是字符串）'),
            'algorithms': _prop('array', '算法关系 [{algorithm_type, is_primary?, '
                                         'weight?, params?}]（set_algorithms 必填）',
                                items={'type': 'object'}),
        }, required=('action',)),
        risk='WRITE', permissions=audio_tools.AUDIO_ANNOTATE_PERMISSIONS,
        enabled=True, kind='intent_rest'),
    # ---------------- M2 已实现（INT-2468 用例 / 标签 / 任务写意图） ----------------
    IntentTool(
        name='testcase_write',
        description=('用例写操作（需提案 + 审批，批准后才执行）：create 新建、'
                     'update 修改、copy 复制、delete 删除（软删进回收站，按破坏性'
                     '动作审批）、tag 给单条用例加 / 去标签。用例字段一律用 body '
                     '透传网关用例载荷（字段口径同 testcase-authoring 的字段表）；'
                     '加标签对不存在的标签名会由服务端自动登记标签字典'
                     '（get-or-create，与产品页一致），要指定颜色 / 分类 / 可见性'
                     '请先用 tag_group_manage 建标签。删除后可到产品回收站恢复，'
                     '本工具不提供恢复 / 彻底删除。'),
        parameters=_schema({
            'action': _prop('string', '写动作', required=True,
                            enum=list(case_write_tools.ACTION_NAMES)),
            'tc_id': _prop('string', '用例 ID（update / copy / delete / tag 必填）'),
            'body': _prop('object', '用例字段：create 至少含 name 与 group_id（或 group）；'
                                    'update 只放要改的字段；形状同 REST 创建 / 修改载荷'
                                    '（snake_case）'),
            'tag_mode': _prop('string', '打标签方式（tag 必填）',
                              enum=list(case_write_tools.TAG_MODES)),
            'tags': _prop('array', '标签名数组（tag 必填、非空；不存在的名字会被'
                                   '服务端自动登记为标签）', items={'type': 'string'}),
        }, required=('action',)),
        risk='WRITE',
        permissions=('testcase:create', 'testcase:update', 'testcase:copy',
                     'testcase:delete'),
        enabled=True, kind='intent_rest'),
    IntentTool(
        name='tag_group_manage',
        description=('标签与用例分组写操作（需提案 + 审批）：target_kind=tag / group '
                     '的 create / update / delete，以及 batch_tag 批量打标'
                     '（add_tags / remove_tags / rename_tag）。删除与 rename_tag 按'
                     '破坏性动作审批；分组下仍有未删除用例时 delete 必须显式 '
                     'cascade=true（会连带把分组下的用例软删进回收站），否则接口'
                     '拒绝。add_tags 对不存在的标签名由服务端自动登记标签字典'
                     '（get-or-create，与产品页一致）。'),
        parameters=_schema({
            'action': _prop('string', '写动作', required=True,
                            enum=list(tag_group_tools.ACTION_NAMES)),
            'target_kind': _prop('string', '目标类型（create / update / delete 必填）',
                                 enum=list(tag_group_tools.TARGET_KINDS)),
            'tag_id': _prop('integer', '标签 ID（target_kind=tag 的 update / delete 必填）'),
            'group_id': _prop('string', '分组 ID（UUID 字符串；target_kind=group 的 '
                                        'update / delete 必填）'),
            'body': _prop('object', '标签 / 分组字段：create 至少含 name；update 只放'
                                    '要改的字段（snake_case）'),
            'cascade': _prop('boolean', '是否级联删除（delete；分组下有用例时缺省会'
                                        '被接口拒绝）'),
            'batch_action': _prop('string', '批量打标子动作（batch_tag 必填）',
                                  enum=list(tag_group_tools.BATCH_ACTIONS)),
            'ids': _prop('array', '用例 ID 数组（add_tags / remove_tags 必填）',
                         items={'type': 'string'}),
            'tags': _prop('array', '标签名数组（add_tags / remove_tags 必填）',
                          items={'type': 'string'}),
            'old_tag_name': _prop('string', '原标签名（rename_tag 必填）'),
            'new_tag_name': _prop('string', '新标签名（rename_tag 必填）'),
        }, required=('action',)),
        risk='WRITE',
        permissions=('tag:create', 'tag:update', 'tag:delete',
                     'group:create', 'group:update', 'group:delete',
                     'testcase:update', 'testcase:delete'),
        enabled=True, kind='intent_rest'),
    # ---------------- M2 已实现（INT-2469 评估域写） ----------------
    IntentTool(
        name='evaluation_manage',
        description=('评估配置写操作（提案 → 审批 → 执行，审批前不产生副作用）：'
                     '维度创建 / 修改 / 删除（级联软删）、维度可见性切换、'
                     '分类创建 / 修改 / 删除（软删）、触发任务重新评估。'
                     'body 字段名与 REST /api/v1/evaluation 一致（snake_case），'
                     '不认识的字段会被拒绝而不是静默忽略；重评估只重算评估结论、'
                     '不重跑执行，同一任务已在队列 / 正在重评估时后端拒绝重复提交。'),
        parameters=_schema({
            'action': _prop('string', '写动作', required=True,
                            enum=list(evaluation_tools.EVALUATION_MANAGE_ACTIONS)),
            'dim_id': _prop('integer', '维度 ID（dimension_update / '
                                       'dimension_delete / dimension_visibility 必填）',
                            minimum=1),
            'cat_id': _prop('integer', '分类 ID（category_update / '
                                       'category_delete 必填）', minimum=1),
            'visibility': _prop('string', '目标可见性（dimension_visibility 必填）',
                                enum=list(evaluation_tools.VISIBILITY_VALUES)),
            'body': _prop('object', '维度 / 分类字段或重评估参数（create / update / '
                                    'reevaluate 必填）'),
        }, required=('action',)),
        risk='WRITE', permissions=(
            evaluation_tools.DIM_MANAGE, evaluation_tools.CATEGORY_MANAGE,
            evaluation_tools.EVALUATION_EXECUTE, evaluation_tools.EVALUATION_SHARE),
        enabled=True, kind='intent_rest'),

    IntentTool(
        name='algorithm_query',
        description=('算法配置只读查询（INT-2464）：定义 / 草稿 / 分组、设备与 API 参数、'
                     '参考参数、参数映射、用例专属参数、表单 Schema、下拉选项、'
                     '关联评估维度。字段与默认值一律以接口返回为准，不编造可选值。'),
        parameters=_schema({
            'action': _prop('string', '查询动作', required=True,
                            enum=list(ALGORITHM_QUERY_ACTIONS)),
            'algo_type': _prop('string', '算法类型（如 voice_llm；取值以 options 动作为准）'),
            'algorithm_type': _prop('string', '算法类型过滤（params / mappings / '
                                               'reference_params / case_params 用；'
                                               'definitions 不支持，只认 status / group_id）'),
            'param_id': _prop('integer', '参数 ID（param / reference_param / case_param 必填）'),
            'group_id': _prop('integer', '算法分组 ID（group 必填）'),
            'dimension_id': _prop('integer', '评估维度 ID（dimension_params 必填）'),
            'status': _prop('string', '算法定义状态过滤（definitions）',
                            enum=list(platform_contract_catalog.ALGORITHM_STATUS_VALUES)),
            'param_type': _prop('string', '参数作用域（params；缺省 device）',
                                enum=list(platform_contract_catalog.ALGORITHM_PARAM_TYPE_VALUES)),
            'api_id': _prop('integer', 'API 实例 ID（params 必须同时给 param_type=api，'
                                       '否则网关静默忽略；映射用于 API 作用域行）'),
            'device_id': _prop('integer', '设备 ID（设备作用域参数 / 映射）'),
            'source_type': _prop('string', '映射源类型（mappings）',
                                 enum=list(platform_contract_catalog.ALGORITHM_MAPPING_SOURCE_VALUES)),
            'scope': _prop('string', '用例参数作用域（case_params，取值以接口返回为准）'),
        }, required=('action',)),
        risk='READ', permissions=('algorithm:read',), enabled=True, kind='intent_rest'),
    # ---------------- M1 已实现（INT-2459 设备与 SPL 域只读） ----------------
    # SPL 没有独立意图工具（§6.1 只有写工具 spl_calibrate）：物理域
    # /api/v1/spl 与数字域 /api/v1/digital-spl 的只读端点都是本工具的动作，
    # 目标定义见 ``device_tools``。工具级 permission 是三个域的并集（只决定
    # 可见性），调用时按 action 收窄到 device:read / spl:read /
    # digital_spl:read（``permissions_for``）。
    IntentTool(
        name='device_query',
        description=('设备与 SPL 只读查询：被测设备列表 / 详情 / 分组 / 分组详情 / '
                     '状态 / 状态历史（含健康检查事件）/ 告警 / 告警规则 / '
                     '可用序列号 / 驱动关键词；SPL 物理域与数字域的映射 / 统计 / '
                     '按设备或 API 查 / 校准历史 / 最新校准点集（测试音校准点）。'
                     '只读，不连接 / 重启 / 扫描 / 安装设备，不执行校准、不播放测试音。'),
        parameters=_schema({
            'action': _prop('string', '查询动作', required=True,
                            enum=list(device_tools.DEVICE_QUERY_ACTION_NAMES)),
            'device_id': _prop('integer', '设备 ID（detail 必填；status_history 可选，'
                                         '给了就查单设备；spl_by_device 必填，'
                                         '但那是**播放设备** ID，不是被测设备 ID）'),
            'group_id': _prop('string', '设备分组 ID（group 必填）'),
            'mapping_id': _prop('integer', 'SPL 映射 ID（spl_mapping / spl_history / '
                                           'spl_calibration_data / digital_spl_mapping 必填）'),
            'api_id': _prop('integer', '被测 API ID（digital_spl_by_api 必填；'
                                       'digital_spl_mappings 可作过滤）'),
            'ids': _prop('array', '被测设备 ID 列表（status 过滤；服务端按逗号串接收）',
                         items={'type': 'integer'}),
            'device_ids': _prop('array', '被测设备 ID 列表（status_history 全量口径）',
                                items={'type': 'integer'}),
            'page': _page_prop('页码（列表类动作，默认 1）'),
            'per_page': _per_page_prop('每页条数（列表类动作）'),
            'keyword': _prop('string', '关键词过滤（list 匹配设备名 / 序列号等；'
                                       'groups 匹配分组名；spl_mappings 匹配映射名）'),
            'status': _prop('string', '状态过滤：list 按设备状态原值（如 online / offline），'
                                      'alarms 按告警状态 ' +
                                      '/'.join(device_tools.ALARM_STATUS_VALUES)),
            'device_type': _prop('string', '设备类型过滤（list，接口原值，如 phone）'),
            'algorithm_type': _prop('string', '算法类型过滤（list，算法类型取值以算法 options 为准）'),
            'lab_id': _prop('integer', '实验室 ID 过滤（list）'),
            'group_type': _prop('string', '设备分组类型过滤（groups）',
                                enum=list(device_tools.GROUP_TYPE_VALUES)),
            'severity': _prop('string', '告警级别过滤（alarms）',
                              enum=list(device_tools.ALARM_SEVERITY_VALUES)),
            'metric_type': _prop('string', '告警指标过滤（alarm_rules）',
                                 enum=list(device_tools.ALARM_METRIC_VALUES)),
            'enabled': _prop('boolean', '告警规则启用状态过滤（alarm_rules）'),
            'event_type': _prop('string', '状态事件类型过滤（status_history）',
                                enum=list(device_tools.STATUS_EVENT_TYPE_VALUES)),
            'start_time': _prop('string', '起始时间（status_history，接口原样透传，'
                                          '如 2026-11-01 00:00:00）'),
            'end_time': _prop('string', '结束时间（status_history，接口原样透传）'),
            'calibration_status': _prop('string', '校准状态过滤（spl_mappings / '
                                                  'digital_spl_mappings）',
                                        enum=list(device_tools.CALIBRATION_STATUS_VALUES)),
        }, required=('action',)),
        risk='READ', permissions=device_tools.DEVICE_QUERY_PERMISSIONS,
        enabled=True, kind='intent_rest'),
    IntentTool(
        name='algorithm_manage',
        description=('算法配置写操作（需提案 + 审批，批准后才执行）：算法定义新建 / '
                     '修改 / 全量保存 / 软删除、设备与 API 参数增改软删、参考参数增改软删、'
                     '参数映射增改软删、批量导入算法定义、热重载（重建配置缓存）。'
                     '定义 / 导入 / 热重载要 algorithm:definition_manage，'
                     '参数 / 参考参数 / 映射要 algorithm:param_manage。'
                     '动作与字段以 algorithm-config Skill 的写章节为准；'
                     '热重载不改配置数据，可重复执行。'),
        parameters=_schema({
            'action': _prop('string', '写动作', required=True,
                            enum=list(algorithm_tools.ACTION_NAMES)),
            'algo_type': _prop('string', '算法类型代码（definition_update / '
                                         'definition_delete 必填；取值以 '
                                         'algorithm_query 的 options 为准）'),
            'param_id': _prop('integer', '参数 ID（param_update / param_delete / '
                                         'reference_param_update / '
                                         'reference_param_delete 必填；先查 '
                                         'algorithm_query 的 param / reference_param）'),
            'mapping_id': _prop('integer', '映射 ID（mapping_update / '
                                           'mapping_delete 必填；先查 algorithm_query '
                                           '的 mappings）'),
            'body': _prop('object', '请求体（create / update / save / import 动作必填；'
                                    '字段白名单见 algorithm-config Skill 的动作表）'),
        }, required=('action',)),
        risk='WRITE', permissions=algorithm_tools.MANAGE_PERMISSIONS,
        enabled=True, kind='intent_rest'),
    IntentTool(
        name='task_run',
        description=('任务写操作（需提案 + 审批，批准后才执行）：create 创建、'
                     'start 启动、stop 停止、retry 重新执行、merge 合并已完成任务、'
                     'reextract 重新提取设备输出。start / stop 是幂等的（已运行 / '
                     '已在队列时接口返回成功并说明），不会重复建任务或重复执行；'
                     'merge 至少两个任务；retry 指定 case_ids 时必须同时给 '
                     'mode=selected。mode=SMOKE 是对 staging 接入包跑冒烟'
                     '（驱动通过 driver_propose 生成；不写生产注册表），需'
                     ' driver_ref / case_ref；传 device_id 时真机执行器未接入会'
                     '明确 NOT_EXECUTED，不以 mock 冒充真机通过。'),
        parameters=_schema({
            'action': _prop('string', '写动作（普通任务操作用；mode=SMOKE 时'
                                      '不需要）',
                            required=True,
                            enum=list(task_write_tools.ACTION_NAMES)),
            'mode': _prop('string', '执行模式：SMOKE=staging 接入包冒烟'
                                    '（不写生产注册表）', enum=['SMOKE']),
            'driver_ref': _prop('string', '接入包引用（driver_propose 返回的 '
                                          'onboarding.driver_ref；mode=SMOKE 必填）'),
            'case_ref': _prop('string', '冒烟用例引用（smoke_case.json 的 '
                                        'case_ref；mode=SMOKE 必填）'),
            'device_id': _prop('integer', '租用设备 ID（真机冒烟；执行器未接入'
                                          '时明确未覆盖）'),
            'task_id': _prop('integer', '任务 ID（start / stop / retry / reextract 必填）'),
            'body': _prop('object', '任务字段：create 至少含 name（同 REST 创建载荷）；'
                                    'retry 可放 {case_ids, mode}；merge 放 {task_ids}'),
            'execution_status': _prop(
                'string', '重新提取时执行线状态（reextract，缺省 completed）',
                enum=list(task_write_tools.EXECUTION_STATUS_VALUES)),
            'evaluation_status': _prop(
                'string', '重新提取时评估线状态（reextract，可选）',
                enum=list(task_write_tools.EVALUATION_STATUS_VALUES)),
        }),
        risk='WRITE',
        permissions=('task:create', 'task:execute', 'task:merge',
                     'task:reextract'),
        enabled=True, kind='intent_rest'),
    IntentTool(
        name='spl_calibrate',
        description=('SPL 映射 / 校准 / 测试音（写，需审批）：物理域 /api/v1/spl 的'
                     '映射创建 / 修改 / 删除、执行校准、播放 / 停止测试音；'
                     '数字域 /api/v1/digital-spl 的 RMS→SPL 映射创建 / 修改 / 删除、'
                     '提交校准点集、设置默认映射。校准会写校准点集，测试音会出声。'),
        parameters=_schema({
            'action': _prop('string', '校准动作', required=True,
                            enum=list(device_tools.SPL_CALIBRATE_TARGETS)),
            'mapping_id': _prop('integer', '映射 ID（修改 / 删除 / 校准必填）'),
            'api_id': _prop('integer', '被测 API ID（digital_mapping_create / '
                                       'digital_set_default 必填）'),
            'unique_id': _prop('string', '测试音目标设备唯一标识（不传用后端扬声器）'),
            'gain_value': _prop('number', '测试音增益（默认 50）'),
            'gain_offset': _prop('number', '测试音增益偏移'),
            'target_spl': _prop('number', '目标声压级'),
            'name': _prop('string', '映射名称（创建必填）'),
            'description': _prop('string', '描述'),
            'device_id': _prop('integer', '播放设备 ID（物理域映射；不是被测设备）'),
            'device_type': _prop('string', '设备类型（物理域映射）'),
            'distance': _prop('number', '测试距离（米）'),
            'digital_gain': _prop('number', '数字增益'),
            'test_frequency': _prop('integer', '测试频率 Hz'),
            'is_current': _prop('boolean', '是否设为当前映射（mapping_update）'),
            'calibration_status': _prop('string', '校准状态（以接口返回为准）',
                                        enum=list(device_tools.CALIBRATION_STATUS_VALUES)),
            'calibration_data': _prop('object', '校准点集（物理域 / 数字域字段不同，'
                                                '以 Schema 描述为准）'),
            'reference_spl': _prop('number', '数字域参考声压级'),
            'reference_gain_linear': _prop('number', '数字域参考增益（线性）'),
            'min_gain_linear': _prop('number', '数字域最小增益（线性）'),
            'max_gain_linear': _prop('number', '数字域最大增益（线性）'),
            'vendor': _prop('string', '数字域厂商（以被测 API 配置为准）'),
            'protocol': _prop('string', '数字域协议（以被测 API 配置为准）'),
        }, required=('action',)),
        risk='WRITE', permissions=device_tools.SPL_CALIBRATE_PERMISSIONS,
        enabled=True, kind='intent_rest'),
    IntentTool(
        name='device_control',
        description=('设备控制（破坏性写，需审批 + 二次确认）：连接 / 断开 / 重启 / '
                     '关机 / 安装应用 / 卸载应用 / 扫描 / 批量控制。批量动作的 '
                     'operation 取值与单设备动作一致。未审批不执行。'),
        parameters=_schema({
            'action': _prop('string', '控制动作', required=True,
                            enum=list(device_tools.DEVICE_CONTROL_ACTIONS)),
            'device_id': _prop('integer', '设备 ID（单设备动作必填）'),
            'device_ids': _prop('array', '批量设备 ID（batch 必填）',
                                items={'type': 'integer'}),
            'operation': _prop('string', '批量动作类型（batch 必填）',
                               enum=list(device_tools.DEVICE_BATCH_OPERATIONS)),
            'params': _prop('object', '操作参数：install 需 file_path'
                                      '（服务器侧安装包路径），uninstall 需 '
                                      'package_name；其余动作按需'),
            'idempotency_key': _prop('string', '幂等键（batch，可选）'),
        }, required=('action',)),
        risk='DESTRUCTIVE',
        permissions=device_tools.DEVICE_CONTROL,
        enabled=True, kind='intent_rest'),
    # ---------------- M2 已实现（INT-2471 报告域写 / Studio 编排） ----------------
    IntentTool(
        name='report_generate',
        description=('报告生成与 Studio 文档写（提案 → 审批 → 执行，审批前不产生'
                     '副作用）：按任务生成标准报告、重生成任务报告（旧报告软删进'
                     '回收站后重建）、用已取数的报告创建 Studio 草稿、编辑 Studio '
                     '文档生成新版本（乐观锁 expected_version）、把历史版本恢复为'
                     '新版本。studio_draft / studio_edit 成功后前端会自动打开右侧'
                     '文档面板并渲染该文档，需要交付时再用 report_export 导出。'
                     '任务已有报告时 generate 复用原报告（status=exists），'
                     '正在生成时返回 generating，不产生第二份报告；起草必须基于 '
                     'report_query 的真实数值，正文里每个数字都要能对上返回字段。'),
        parameters=_schema({
            'action': _prop('string', '写动作', required=True,
                            enum=list(report_tools.REPORT_GENERATE_ACTIONS)),
            'task_id': _prop('integer', '任务 ID（generate 必填）', minimum=1),
            'report_id': _prop('integer', '报告 ID（regenerate / studio_draft 必填）',
                               minimum=1),
            'doc_id': _prop('string', 'Studio 文档 ID（studio_edit / '
                                      'studio_restore 必填）'),
            'body': _prop('object', '动作参数：generate / regenerate 收 '
                                    'name/description；studio_draft 收 '
                                    'markdown_content（必填）/title/chart_refs/'
                                    'style_prefs；studio_edit 收 expected_version+'
                                    'markdown_content（必填）；studio_restore 收 '
                                    'version+expected_version（必填）'),
        }, required=('action',)),
        risk='WRITE', permissions=(
            report_tools.REPORT_CREATE, report_tools.STUDIO_CREATE,
            report_tools.STUDIO_EDIT, report_tools.STUDIO_UNDO),
        enabled=True, kind='local'),
    IntentTool(
        name='report_compare',
        description=('报告对比（只读）：多报告并排取数（指标矩阵 / 设备与 API 统计 / '
                     '用例分类统计）、二次对比（源报告须为已有对比报告）、'
                     '统计趋势序列。逐报告返回接口原文数值，不做二次计算、'
                     '不生成平台对比报告（生成对比报告是写操作，M2 走审批）。'),
        parameters=_schema({
            'action': _prop('string', '对比动作', required=True,
                            enum=list(REPORT_COMPARE_ACTIONS)),
            'report_ids': _prop('array', f'参与并排的报告 ID（compare / '
                                         f'secondary_compare 必填，'
                                         f'{REPORT_COMPARE_MIN_REPORTS}~'
                                         f'{REPORT_COMPARE_MAX_REPORTS} 个）',
                                items={'type': 'integer'}),
            'trend_type': _prop('string', '趋势类型（trend，缺省 time）',
                                enum=list(platform_contract_catalog.REPORT_TREND_TYPES)),
            'metric': _prop('string', '趋势指标过滤（trend，取值以接口返回为准）'),
            'start_time': _prop('string', '趋势起始时间（trend）'),
            'end_time': _prop('string', '趋势结束时间（trend）'),
        }, required=('action',)),
        risk='READ', permissions=('report:compare',), enabled=True, kind='local'),
    IntentTool(
        name='report_export',
        description=('导出 Report Studio 文档（提案 → 审批 → 执行）：按固定文档'
                     '版本异步渲染 PDF / PPTX / HTML / MD，返回导出作业与鉴权'
                     '下载引用。完成后前端会话会渲染产物卡（PDF/PPTX 直接下载、'
                     'MD/HTML 在线预览）并自动展开文档面板；download_ref 需要登录'
                     '鉴权，不要把它当作可直接粘贴打开的链接。doc_id 优先，也可给 '
                     'report_id 自动定位该报告最近'
                     '更新的 Studio 文档；version 缺省为当前版本。作业复用只在'
                     '**当前操作人本人**的同参数作业里找（他人作业下载会被拒），'
                     '不重复产文件；作业超时未推进会判失效并重建；作业未完成时'
                     '如实返回 pending，再调一次同一入参即继续复用/查询该作业。'
                     '声明权限是 report:studio:export，编排内部读文档另需 '
                     'report:read（RBAC 里含 export 的角色都已具备）。'),
        parameters=_schema({
            'doc_id': _prop('string', 'Studio 文档 ID（与 report_id 二选一，优先）'),
            'report_id': _prop('integer', '平台报告 ID（自动定位其 Studio 文档）',
                               minimum=1),
            'version': _prop('integer', '要导出的文档版本（缺省当前版本）',
                             minimum=1),
            'format': _prop('string', '导出格式', required=True,
                            enum=list(report_tools.REPORT_EXPORT_FORMATS)),
            'theme': _prop('string', '导出主题（缺省 default）'),
        }, required=('format',)),
        risk='WRITE', permissions=(report_tools.STUDIO_EXPORT,),
        enabled=True, kind='local'),
    IntentTool(
        name='report_export_raw',
        description=('导出**平台原始报告**（提案 → 审批 → 执行）：按 report_id 取报告'
                     '当前数据与全量用例，同步渲染为含用例明细的静态产物——HTML 里'
                     '每条用例可展开查看各轮次 × 资源 × 维度的原值，并带关键词过滤；'
                     'MD 为汇总表 + 按用例分节的维度表。适用于用户要「把报告完整'
                     '导出来 / 每条用例的值都要能看到」的场景；与 report_export'
                     '（只导 AI 起草的 Studio 分析文档，不含用例明细）是两条通道。'
                     '音频不随报告打包（数据量口径），产物里会标注「音频需在平台内'
                     '播放」。返回 export_id / status / download_ref；download_ref '
                     '需登录鉴权，不能当公开链接。'),
        parameters=_schema({
            'report_id': _prop('integer', '平台报告 ID', required=True, minimum=1),
            'format': _prop('string', '导出格式', required=True,
                            enum=list(report_tools.RAW_EXPORT_FORMATS)),
            'theme': _prop('string', '导出主题（缺省 default）'),
        }, required=('report_id', 'format')),
        risk='WRITE', permissions=(report_tools.STUDIO_EXPORT,),
        enabled=True, kind='local'),
    IntentTool(
        name='driver_propose',
        description=('生成设备驱动（AppDriver）与厂商 API 适配器（ApiVendorAdapter）'
                     '代码提案（写，需审批）：产出文件清单 + diff + 依赖 + 风险 + '
                     '回滚方案 + capabilities.json，并在 T2 沙箱跑导入/编译、单测、'
                     'mock 厂商契约、注册表 resolve。只提案，不执行、不注册、不发布；'
                     '发布必须另有单独的 DESTRUCTIVE 审批且默认关闭。'
                     '同时产出固定接入包 onboarding/<app_type|vendor>/（10 项：'
                     'driver.py/adapter.py、config.yaml、capabilities.json、'
                     'test_plan.md、ui_trace.json、tests/、smoke_case.json、'
                     'manifest.json、onboarding_report.md），落 staging 目录。'
                     'target_kind = DEVICE_DRIVER / API_ADAPTER / PAIR。'),
        parameters=_schema({
            'target_kind': _prop('string', '提案目标', required=True,
                                 enum=list(driver_tools.TARGET_KINDS)),
            'capabilities': _prop('object', '能力画像 capabilities.json：'
                                            'stimulus_modes / capture_modes / '
                                            'timing_points / result_fields / '
                                            'supported_metrics / limitations（必填）'),
            'app_type': _prop('string', 'App 类型（设备驱动必填，如 doubao）'),
            'version': _prop('string', '驱动版本（设备驱动必填，如 v1）'),
            'platform': _prop('string', '设备平台（设备驱动必填）',
                              enum=list(driver_tools.DEVICE_PLATFORMS)),
            'display_name': _prop('string', '驱动展示名（可选）'),
            'ui_trace': _prop('object', 'UI 探索轨迹 ui_trace.json：动作序列 + '
                                        '页面树 + 截图引用（设备驱动必填；元素定位'
                                        '优先 resource_id / key，退化到 text 必须写 '
                                        'fallback_reason）'),
            'api_id': _prop('integer', '被测 API ID（API 适配器必填）'),
            'vendor': _prop('string', '厂商（API 适配器必填）',
                            enum=list(driver_tools.API_ADAPTER_VENDORS)),
            'protocol': _prop('string', '协议（API 适配器必填）',
                              enum=list(driver_tools.API_ADAPTER_PROTOCOLS)),
            'contract': _prop('object', 'API 契约：端点 / 鉴权 / 请求响应样例'
                                        '（API 适配器必填）'),
            'measurement_profile': _prop(
                'object', '测量路径（§6.5.1，受理阶段确定）：test_goals（ASR / '
                          'TTS / DIALOG / TRANSLATION / NOISE_REDUCTION / '
                          'BARGE_IN）+ 可选的 stimulus_modes / capture_modes / '
                          'timing_points / capture_details / completion / '
                          'assets / extra_recognition；算不出来的指标在提案阶段'
                          '拒绝并给出降级说明'),
            'iterations': _prop(
                'array', '迭代历史（≤3 轮）：[{round, outcome: PASSED|FAILED, '
                         'evidence}]；失败轮必须带新证据，第 3 轮仍不收敛交回诊断',
                items={'type': 'object'}),
        }, required=('target_kind', 'capabilities')),
        risk='WRITE',
        # RBAC 里没有独立的驱动码（INT-2501「待规格」）。INT-2467 用 device:update
        # 作为持有者判定：驱动属于设备接入能力，且工具本身只产提案、发布默认关闭；
        # 需求规划师后续若定专用码（如 device:driver_manage），改这一行即可。
        permissions=('device:update',),
        enabled=True, kind='local'),
]
