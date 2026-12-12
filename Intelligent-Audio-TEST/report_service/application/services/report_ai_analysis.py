# -*- coding: utf-8 -*-
"""报告级灵犀分析（HTML）：报告生成完成后异步渲染并写回报告记录。

流程：用户在生成报告时勾选「生成灵犀分析」→ 报告落库后在报告 config 里置
``ai_analysis.status=running`` → 线程池调用 analysis_service
``POST /internal/analysis/report``（平台 Skill ``report-analysis`` + 报告创建人
的模型供应商）→ 成功写回 ``status=completed`` + HTML；失败写 ``status=failed``
+ 原因。分析失败不回滚报告本身，报告详情照常可看详细数据。
"""
from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional

from report_service.config.config import Config
from report_service.infrastructure.persistence.report_repository import report_repository
from shared.utils.query_utils import now_cst

logger = logging.getLogger(__name__)

# 报告 AI 分析状态（报告详情 ai_analysis.status 取值）
AI_ANALYSIS_STATUS_NONE = 'none'
AI_ANALYSIS_STATUS_RUNNING = 'running'
AI_ANALYSIS_STATUS_COMPLETED = 'completed'
AI_ANALYSIS_STATUS_FAILED = 'failed'

_ANALYSIS_PATH = '/internal/analysis/report'
# 送模型前压缩：单字符串 / 列表 / 字典的最大保留量（统计口径不丢关键数字）
# 列表放宽到 40：话轮接管的场景/维度列表（如 14 场景、18 维度）不能被截断，
# 否则报告分析会把「场景分布/维度均分」当成未采集。
_MAX_STR_CHARS = 400
_MAX_LIST_ITEMS = 40
_MAX_DICT_KEYS = 60
# 失败原因落库长度上限
_MAX_ERROR_CHARS = 500

# 任务摘要字段白名单（不同来源 dict/对象统一取）
_TASK_FIELDS = (
    'name', 'status', 'execution_status', 'evaluation_status', 'algorithm_type',
    'device_types', 'case_count', 'total_cases', 'passed_cases', 'failed_cases',
    'started_at', 'completed_at', 'created_by_user_id',
)
# 异常用例抽样字段白名单
_CASE_FIELDS = (
    'case_id', 'test_case_id', 'case_name', 'test_case_name', 'name',
    'execution_status', 'evaluation_status', 'error_message', 'error',
    'duration', 'duration_ms', 'overall_score', 'evaluation_score', 'algorithm_type',
)
# 失败优先排序用的状态字段
_STATUS_KEYS = ('execution_status', 'evaluation_status')
# 报告统计白名单：raw_data（逐用例明细）等大字段不进上下文，保证维度定义/取值不被截断
# 注：all_metrics / metric_data / case_type_stats / tag_metric_data 嵌套过深，
# 统一走下面的拍平投影（见 _compact_summary），不在此逐项 _trim。
_SUMMARY_KEEP_KEYS = (
    'total_cases', 'completed_cases', 'failed_cases', 'overall_success_rate',
    'pass_rate', 'success_rate', 'task_count', 'tasks_info',
    'resources', 'resource_headers',
    'case_categories', 'all_case_tags', 'device_stats', 'api_stats',
    'duration', 'started_at', 'completed_at', 'review_count',
)
# 聚合指标投影上限：资源/分类/标签数、每组维度数、维度定义条数
_MAX_GROUPS = 12
_MAX_METRICS_PER_GROUP = 30
_MAX_TAG_RESOURCES = 4
_MAX_TAG_METRICS = 10
_MAX_METRIC_DEFS = 60
# 维度定义保留字段（名称/单位/统计方式/父子关系，判读口径够用且省 token）
_METRIC_DEF_FIELDS = ('name', 'unit', 'statistic_method', 'applied_method',
                      'dimension_type', 'parent_dimension_name')
# 用例级上下文：错误摘要长度、每条用例最多带几个资源结果、最多几个标签、最多几个维度值
_CASE_ITEM_ERROR_CHARS = 200
_CASE_ITEM_MAX_RESULTS = 3
_CASE_ITEM_MAX_TAGS = 6
_CASE_ITEM_MAX_METRICS = 20
# 报告用例结果行里表示失败的展示值（ReportHelpers.build_result_info 输出「成功/失败」）
_CASE_RESULT_FAILED_TEXT = '失败'

_executor = ThreadPoolExecutor(
    max_workers=Config.REPORT_AI_ANALYSIS_MAX_WORKERS,
    thread_name_prefix='report_ai')


def _now_text() -> str:
    return now_cst().strftime('%Y-%m-%d %H:%M:%S')


def _trim(value: Any, depth: int = 0) -> Any:
    """递归压缩上下文（只保留可读摘要，避免把整份报告塞给模型）。"""
    if depth > 3:
        return '…'
    if isinstance(value, str):
        return value if len(value) <= _MAX_STR_CHARS else value[:_MAX_STR_CHARS] + '…'
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    if isinstance(value, list):
        return [_trim(item, depth + 1) for item in value[:_MAX_LIST_ITEMS]]
    if isinstance(value, dict):
        return {
            str(key): _trim(item, depth + 1)
            for index, (key, item) in enumerate(value.items())
            if index < _MAX_DICT_KEYS
        }
    return str(value)


def _field(source: Any, key: str) -> Any:
    """dict / 对象统一取值（gRPC 侧返回 dict，ORM 侧可能为对象）。"""
    if isinstance(source, dict):
        return source.get(key)
    return getattr(source, key, None)


def _compact_task(task: Any) -> Dict[str, Any]:
    if task is None:
        return {}
    return {key: _trim(_field(task, key)) for key in _TASK_FIELDS
            if _field(task, key) is not None}


def _is_failed(item: Dict[str, Any]) -> bool:
    return any(str(item.get(key) or '') == 'failed' for key in _STATUS_KEYS)


def _metric_units(summary: Any) -> Dict[str, str]:
    """维度名 → 展示单位（score_unit 优先，回退 unit）。"""
    units: Dict[str, str] = {}
    if not isinstance(summary, dict):
        return units
    for metric in summary.get('all_metrics') or []:
        if not isinstance(metric, dict):
            continue
        name = metric.get('name')
        unit = metric.get('score_unit') or metric.get('unit')
        if name not in (None, '') and unit:
            units[str(name)] = str(unit)
    return units


def _display_metric_value(value: Any, unit: Optional[str]) -> Any:
    """比率类维度（unit='%'）展示值归一：0~1 小数 ×100 成百分数。

    聚合链路里 ``weighted_sum_ratio``（含降级为逐用例比率平均）存的是 0~1 比率
    （如 0.7195）；报告页与导出已统一按百分数展示，送模型也走同一口径，
    避免同一指标出现「0.72%」和「71.95%」两个量级。规则只看维度单位，
    对所有评估维度通用（话轮接管 / 打断 / 拒识 / ASR / 翻译…），不按维度名特判。
    """
    if unit != '%' or isinstance(value, bool) or not isinstance(value, (int, float)):
        return value
    return round(value * 100, 4) if 0 <= value <= 1 else value


def _pick_metric_values(metrics: Any, limit: int,
                        units: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """``[{metric, value}]`` → ``{维度名: 数值}``（整体口径优先，逐轮值在名额内补足）。"""
    if not isinstance(metrics, list):
        return {}
    units = units or {}
    overall: Dict[str, Any] = {}
    per_round: Dict[str, Any] = {}
    for item in metrics:
        if not isinstance(item, dict):
            continue
        name = item.get('metric')
        if name in (None, ''):
            continue
        key = str(name)
        value = _display_metric_value(item.get('value'), units.get(key))
        (per_round if '@round:' in key else overall)[key] = value
    values = dict(list(overall.items())[:limit])
    remaining = limit - len(values)
    if remaining > 0:
        values.update(dict(list(per_round.items())[:remaining]))
    return values


def _compact_metric_data(value: Any,
                         units: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """聚合指标投影：``{资源: {维度: 数值}}``。

    原始形态为 ``[{resource, metrics: [{metric, value}], categories}]``，metric dict
    位于第 4 层，通用 ``_trim`` 会直接压成 ``'…'``，导致模型拿不到总体聚合值、
    退化成按用例抽样值写结论。这里先拍平成两层结构再入上下文。
    """
    units = units or {}
    if isinstance(value, dict):
        # 历史 dict 形态 {resource: {metric: value}}
        return {
            str(resource): {
                str(metric): _display_metric_value(metric_value, units.get(str(metric)))
                for metric, metric_value in list(metrics.items())[:_MAX_METRICS_PER_GROUP]
            }
            for resource, metrics in list(value.items())[:_MAX_GROUPS]
            if isinstance(metrics, dict)
        }
    if not isinstance(value, list):
        return {}
    result: Dict[str, Any] = {}
    for entry in value[:_MAX_GROUPS]:
        if not isinstance(entry, dict):
            continue
        resource = entry.get('resource')
        if resource in (None, ''):
            continue
        values = _pick_metric_values(entry.get('metrics'), _MAX_METRICS_PER_GROUP, units)
        if values:
            result[str(resource)] = values
    return result


def _compact_group_metric_data(value: Any,
                               units: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """按用例类型聚合：``{分类: {维度: 数值}}``（case_type_stats 的列表形态）。"""
    if isinstance(value, dict):
        return _compact_metric_data(value, units)
    if not isinstance(value, list):
        return {}
    result: Dict[str, Any] = {}
    for entry in value[:_MAX_GROUPS]:
        if not isinstance(entry, dict):
            continue
        group = entry.get('group_name') or entry.get('group_id')
        if group in (None, ''):
            continue
        values = _pick_metric_values(entry.get('metrics'), _MAX_METRICS_PER_GROUP, units)
        if values:
            result[str(group)] = values
    return result


def _compact_tag_metric_data(value: Any,
                             units: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """按标签聚合：``{标签: {资源: {维度: 数值}}}``（标签/资源/维度均限量）。"""
    if not isinstance(value, dict):
        return {}
    units = units or {}
    result: Dict[str, Any] = {}
    for tag, by_resource in list(value.items())[:_MAX_GROUPS]:
        if not isinstance(by_resource, dict):
            continue
        rows: Dict[str, Any] = {}
        for resource, metrics in list(by_resource.items())[:_MAX_TAG_RESOURCES]:
            if not isinstance(metrics, dict):
                continue
            rows[str(resource)] = {
                str(metric): _display_metric_value(metric_value, units.get(str(metric)))
                for metric, metric_value in list(metrics.items())[:_MAX_TAG_METRICS]
            }
        if rows:
            result[str(tag)] = rows
    return result


def _compact_metric_defs(value: Any) -> List[Dict[str, Any]]:
    """维度定义投影：只留判读需要的字段（单位/统计方式/父子关系/聚合降级标记）。"""
    if not isinstance(value, list):
        return []
    rows: List[Dict[str, Any]] = []
    for item in value[:_MAX_METRIC_DEFS]:
        if not isinstance(item, dict) or item.get('name') in (None, ''):
            continue
        row = {key: item.get(key) for key in _METRIC_DEF_FIELDS
               if item.get(key) not in (None, '')}
        if item.get('aggregation_degraded'):
            row['aggregation_degraded'] = True
        rows.append(row)
    return rows


def _compact_summary(summary: Any) -> Dict[str, Any]:
    """报告统计投影：总量 + 维度定义 + 按资源/分类的聚合值（剔除逐用例 raw_data）。

    指标卡与统计图必须用这里的**总量口径**：``metric_data``（按资源聚合）、
    ``case_type_stats``（按用例类型聚合）、``tag_metric_data``（按标签聚合）
    逐一拍平保留数值；``cases`` 的抽样值只用于「需关注用例」，不能当总体指标。
    """
    if not isinstance(summary, dict):
        return _trim(summary or {})
    kept = {key: _trim(summary[key]) for key in _SUMMARY_KEEP_KEYS
            if summary.get(key) is not None}
    metric_defs = _compact_metric_defs(summary.get('all_metrics'))
    if metric_defs:
        kept['all_metrics'] = metric_defs
    units = _metric_units(summary)
    metric_data = _compact_metric_data(summary.get('metric_data'), units)
    if metric_data:
        kept['metric_data'] = metric_data
    case_type_stats = _compact_group_metric_data(summary.get('case_type_stats'), units)
    if case_type_stats:
        kept['case_type_stats'] = case_type_stats
    tag_metric_data = _compact_tag_metric_data(summary.get('tag_metric_data'), units)
    if tag_metric_data:
        kept['tag_metric_data'] = tag_metric_data
    return kept


def _is_case_item(item: Any) -> bool:
    """报告用例条目（data_dict['cases']：name + metrics + results）。"""
    return (isinstance(item, dict) and 'metrics' in item
            and 'results' in item and 'name' in item)


def _case_item_abnormal(item: Dict[str, Any]) -> bool:
    results = [result for result in item.get('results') or []
               if isinstance(result, dict)]
    # 无结果行 = 执行未产出（失败/未完成），同样属于「需关注用例」
    if not results:
        return True
    for result in results:
        # 报告用例条目：status=成功/失败；原始结果行：execution_status/evaluation_status
        if str(result.get('status') or '') == _CASE_RESULT_FAILED_TEXT:
            return True
        if str(result.get('execution_status') or '') == 'failed':
            return True
        if str(result.get('evaluation_status') or '') == 'failed':
            return True
    return False


def _compact_case_metrics(value: Any, units: Optional[Dict[str, str]] = None) -> Any:
    """用例指标压缩：只留数值，资源条数/维度数受限（避免多用例把上下文顶爆）。

    多轮用例的 metric key 会带 `@round:N` / `@overall` 后缀：优先保留整体口径，
    逐轮值只在名额内补足，避免 346 轮把单条用例顶到几千字符。
    比率类维度（unit='%'）与其他视图同口径，按百分数输出。
    """
    units = units or {}
    if isinstance(value, list):
        rows = []
        for entry in value[:_CASE_ITEM_MAX_RESULTS]:
            if not isinstance(entry, dict):
                continue
            metrics = entry.get('metrics')
            if isinstance(metrics, list):
                overall = {}
                per_round = {}
                for item in metrics:
                    if not isinstance(item, dict) or not item.get('metric'):
                        continue
                    key = str(item.get('metric'))
                    metric_value = _display_metric_value(item.get('value'), units.get(key))
                    if '@round:' in key:
                        per_round[key] = metric_value
                    else:
                        overall[key] = metric_value
                values = dict(list(overall.items())[:_CASE_ITEM_MAX_METRICS])
                remaining = _CASE_ITEM_MAX_METRICS - len(values)
                if remaining > 0:
                    values.update(dict(list(per_round.items())[:remaining]))
            else:
                values = {
                    str(metric): _display_metric_value(metric_value, units.get(str(metric)))
                    for metric, metric_value in metrics.items()
                } if isinstance(metrics, dict) else {}
            rows.append({'resource': entry.get('resource'), 'values': _trim(values)})
        return rows
    if isinstance(value, dict):
        return _trim({
            str(metric): _display_metric_value(metric_value, units.get(str(metric)))
            for metric, metric_value in value.items()
        })
    return None


def _compact_case_item(item: Dict[str, Any],
                       units: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """报告用例条目 → 送模型摘要（基本身份 + 资源状态 + 维度取值 + 错误摘要）。"""
    tags: List[str] = []
    for tag in item.get('tags') or []:
        name = tag.get('name') if isinstance(tag, dict) else tag
        if name:
            tags.append(str(name))
    results = []
    for result in (item.get('results') or [])[:_CASE_ITEM_MAX_RESULTS]:
        if not isinstance(result, dict):
            continue
        row = {key: _trim(result.get(key))
               for key in ('resource', 'status', 'execution_status',
                           'evaluation_status', 'error_message')
               if result.get(key)}
        if row:
            results.append(row)
    row = {
        'case_id': item.get('id'),
        'case_name': item.get('name'),
        'category': item.get('category'),
        'tags': tags[:_CASE_ITEM_MAX_TAGS],
        'algorithm_type': item.get('algorithm_type') or item.get('algorithmType'),
        'results': results,
        'metrics': _compact_case_metrics(item.get('metrics'), units),
    }
    error = str(item.get('logs') or '').strip()
    if error:
        row['error'] = error[:_CASE_ITEM_ERROR_CHARS]
    return {key: value for key, value in row.items()
            if value not in (None, '', [], {})}


def _compact_cases(items: Optional[List[Any]],
                   units: Optional[Dict[str, str]] = None) -> List[Dict[str, Any]]:
    """异常用例抽样：失败优先，其次按原顺序，最多 REPORT_AI_ANALYSIS_MAX_CASES 条。

    兼容两种来源：报告用例条目（data_dict['cases']，带维度取值）与测试结果行。
    """
    if not items:
        return []
    abnormal: List[Dict[str, Any]] = []
    normal: List[Dict[str, Any]] = []
    for item in items:
        if _is_case_item(item):
            row = _compact_case_item(item, units)
            if not row:
                continue
            (abnormal if _case_item_abnormal(item) else normal).append(row)
            continue
        row = {key: _trim(_field(item, key)) for key in _CASE_FIELDS
               if _field(item, key) not in (None, '')}
        if row:
            (abnormal if _is_failed(row) else normal).append(row)
    limit = max(0, int(Config.REPORT_AI_ANALYSIS_MAX_CASES))
    return (abnormal + normal)[:limit] if limit else []


def _algorithm_types_from_tasks(tasks: List[Any]) -> List[str]:
    """报告涉及的算法类型（去重保序）：决定报告分析 Skill 命中哪个算法 profile。"""
    types: List[str] = []
    for task in tasks or []:
        algorithm_type = _field(task, 'algorithm_type')
        if isinstance(algorithm_type, str):
            algorithm_type = algorithm_type.strip()
        if algorithm_type and algorithm_type not in types:
            types.append(str(algorithm_type))
    return types


# 维度名 → 算法类型的兜底推断（合并/挑选容器任务自身没有 algorithm_type）
_ALGORITHM_HINTS = (
    ('voice_llm', ('接管', '打断', '拒识', '话轮', '环境理解')),
    ('asr', ('识别准确', 'WER', '字准', '句准', '识别')),
    ('translation', ('翻译', 'BLEU', 'COMET', '译文')),
)


def _infer_algorithm_types(summary: Any) -> List[str]:
    """按维度定义名推断算法类型（任务缺少 algorithm_type 时用）。"""
    if not isinstance(summary, dict):
        return []
    names = [str(metric.get('name') or '')
             for metric in summary.get('all_metrics') or []
             if isinstance(metric, dict)]
    text = ' '.join(names)
    return [algo for algo, hints in _ALGORITHM_HINTS
            if any(hint in text for hint in hints)]


def build_task_context(task: Any, summary: Any,
                       cases: Optional[List[Any]]) -> Dict[str, Any]:
    """任务报告上下文（task 摘要 + 维度统计 + 异常用例抽样 + 算法类型）。

    ``cases`` 优先传报告用例条目（``data_dict['cases']``，含逐用例维度取值），
    也可传测试结果行；统计走白名单投影，剔除逐用例明细保证维度口径完整。
    """
    return {
        'algorithm_types': (_algorithm_types_from_tasks([task])
                            or _infer_algorithm_types(summary)),
        'task': _compact_task(task),
        'summary': _compact_summary(summary or {}),
        # 占比类维度与 summary 同口径（%），避免模型把 0~1 比率再当百分数
        'cases': _compact_cases(cases, _metric_units(summary)),
    }


def build_compare_context(tasks: List[Any], summary: Any) -> Dict[str, Any]:
    """对比报告上下文（各任务摘要 + 对比统计 + 算法类型并集；无单任务异常用例抽样）。"""
    return {
        'algorithm_types': _algorithm_types_from_tasks(tasks),
        'task': [_compact_task(item) for item in (tasks or [])],
        'summary': _compact_summary(summary or {}),
        'cases': [],
    }


def _post_analysis(payload: Dict[str, Any]) -> Dict[str, Any]:
    """调用 analysis_service 内部接口（返回 {html, model, ...}）。"""
    if not Config.ANALYSIS_SERVICE_URL:
        raise RuntimeError('ANALYSIS_SERVICE_URL 未配置，无法生成报告灵犀分析')
    url = Config.ANALYSIS_SERVICE_URL + _ANALYSIS_PATH
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    request = urllib.request.Request(
        url, data=body, method='POST',
        headers={
            'Content-Type': 'application/json',
            'X-Internal-Token': Config.INTERNAL_ANALYSIS_TOKEN,
        })
    try:
        with urllib.request.urlopen(
                request, timeout=Config.REPORT_AI_ANALYSIS_TIMEOUT_SECONDS) as response:
            data = json.loads(response.read().decode('utf-8'))
    except urllib.error.HTTPError as exc:
        raw = ''
        try:
            raw = exc.read().decode('utf-8')
            detail = json.loads(raw) if raw else {}
        except (ValueError, OSError):
            detail = {}
        message = detail.get('message') if isinstance(detail, dict) else None
        raise RuntimeError(message or f'分析服务返回 {exc.code}：{raw[:200]}') from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f'分析服务不可用：{exc.reason}') from exc

    if not isinstance(data, dict) or not data.get('html'):
        raise RuntimeError('分析服务未返回 HTML 分析结果')
    return data


class ReportAiAnalysisService:
    """报告灵犀分析编排（running → completed/failed 写回报告 config）。"""

    @staticmethod
    def trigger(report_id: int, *, report_type: str, name: str,
                context: Dict[str, Any], analysis: str = '',
                task_ids: Optional[List[int]] = None) -> bool:
        """登记并异步触发一次报告分析（不阻塞报告生成返回）。

        Args:
            task_ids: 报告关联的任务 id。分析走 Agent 多轮时，工具只能访问
                这些任务与当前报告（只读范围由 agent_service 校验）。

        Returns:
            True 表示已提交；False 表示缺少创建人（已写 failed 状态）。
        """
        try:
            owner_id = report_repository.get_owner_id_raw(report_id)
        except Exception as exc:  # noqa: BLE001 - 读取失败按未知处理，不阻塞报告
            logger.warning('报告灵犀分析读取创建人失败 report_id=%s: %s', report_id, exc)
            owner_id = 0
        if owner_id <= 0:
            report_repository.update_ai_analysis(report_id, {
                'status': AI_ANALYSIS_STATUS_FAILED,
                'error': '缺少报告创建人，无法选择模型供应商',
                'updated_at': _now_text(),
            })
            return False

        report_repository.update_ai_analysis(report_id, {
            'status': AI_ANALYSIS_STATUS_RUNNING,
            'updated_at': _now_text(),
        })
        payload = {
            'owner_id': owner_id,
            'report_id': int(report_id),
            'task_ids': [int(item) for item in (task_ids or []) if item],
            'report_type': report_type,
            'name': name or '',
            'algorithm_types': context.get('algorithm_types') or [],
            'task': context.get('task') or {},
            'summary': context.get('summary') or {},
            'cases': context.get('cases') or [],
            'analysis': analysis or '',
        }
        _executor.submit(ReportAiAnalysisService._run, report_id, payload)
        logger.info('报告灵犀分析已提交 report_id=%s report_type=%s', report_id, report_type)
        return True

    @staticmethod
    def _run(report_id: int, payload: Dict[str, Any]) -> None:
        try:
            result = _post_analysis(payload)
            report_repository.update_ai_analysis(report_id, {
                'status': AI_ANALYSIS_STATUS_COMPLETED,
                'html': result.get('html') or '',
                'model': result.get('model') or '',
                'tokens_in': result.get('tokens_in'),
                'tokens_out': result.get('tokens_out'),
                'skill_name': result.get('skill_name') or '',
                'skill_version': result.get('skill_version') or '',
                # 命中的算法 profile（报告详情可追溯本次分析口径）
                'profiles': result.get('profiles') or [],
                # 生成方式与内部 run（agent 多轮 / 单轮补全，排障与成本核算）
                'mode': result.get('mode') or '',
                'run_id': result.get('run_id') or '',
                'updated_at': _now_text(),
            })
            logger.info('报告灵犀分析完成 report_id=%s chars=%s',
                        report_id, len(str(result.get('html') or '')))
        except Exception as exc:  # noqa: BLE001 - 失败落状态，不抛出到线程外
            message = str(exc)[:_MAX_ERROR_CHARS]
            logger.warning('报告灵犀分析失败 report_id=%s: %s', report_id, message)
            try:
                report_repository.update_ai_analysis(report_id, {
                    'status': AI_ANALYSIS_STATUS_FAILED,
                    'error': message,
                    'updated_at': _now_text(),
                })
            except Exception as write_exc:  # noqa: BLE001
                logger.error('报告灵犀分析失败状态写入失败 report_id=%s: %s',
                             report_id, write_exc)


report_ai_analysis_service = ReportAiAnalysisService()
