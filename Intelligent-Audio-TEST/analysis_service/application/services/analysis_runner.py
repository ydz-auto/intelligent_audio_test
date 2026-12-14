# -*- coding: utf-8 -*-
"""单次分析执行：取数 → 拼提示词 → 调用户模型 → 解析 → 落库 → 发事件。"""
import hashlib
import json
import logging
import time
from typing import Any, Callable, Dict, List, Optional

from shared.constants.analysis import (
    ANALYSIS_SCHEMA_VERSION, AnalysisErrorCode, AnalysisItem, AnalysisScope,
    SCOPE_BY_ITEM, SKILL_BY_ITEM,
)
from shared.domain.analysis_policy import CONFIG_KEY, parse_analysis_config
from shared.utils.redis_pubsub import EventType

from analysis_service.application.services import prompt_builder
from analysis_service.application.services.analysis_support import (
    normalize_conclusion, parse_conclusion, publish_status,
)
from analysis_service.config.config import Config
from analysis_service.infrastructure import agent_run_client, llm_client
from analysis_service.infrastructure.context_source import ContextError
from analysis_service.infrastructure.skill_loader import (
    SkillLoader, SkillUnavailable, build_prompt,
)

logger = logging.getLogger(__name__)

_DATA_INCOMPLETE = AnalysisErrorCode.DATA_INCOMPLETE.value

# scope → 分析项（手动触发用；与 SCOPE_BY_ITEM 互逆）
_ITEM_BY_SCOPE = {
    AnalysisScope.CASE_EXECUTION.value: AnalysisItem.CASE_EXECUTION,
    AnalysisScope.CASE_EVALUATION.value: AnalysisItem.CASE_EVALUATION,
    AnalysisScope.TASK.value: AnalysisItem.TASK_SUMMARY,
}

# 数据版本指纹用到的字段：结果/维度行的 id + 创建时间
# （重新执行会删旧结果重建、重新评估会重写维度行，两者都会让指纹变化）


def _result_fingerprint_rows(results: List[Dict[str, Any]]) -> List[Any]:
    """执行结果的数据版本行（id + 创建时间）。"""
    return [(row.get('id'), row.get('created_at')) for row in results]


def _dimension_fingerprint_rows(
        dimension_map: Dict[int, List[Dict[str, Any]]]) -> List[Any]:
    """维度评估结果的数据版本行（id + 创建时间，重评会重写该行）。"""
    rows: List[Any] = []
    for items in dimension_map.values():
        for item in items:
            rows.append((item.get('id'), item.get('created_at')))
    return rows


# Agent 模式的用户消息前缀：预取上下文照旧随消息下发，缺证据时模型自行调只读工具补查。
# 工具名按 Skill frontmatter 的 allowed-tools 生成，避免提示模型调用白名单外的工具。
_TOOL_HINTS = {
    'task_diagnose': 'task_diagnose（任务/用例执行、结果与算法摘要）',
    'log_diagnose': 'log_diagnose（按任务/用例查日志）',
    'report_query': 'report_query（报告维度、用例与统计只读查询）',
    'report_compare': 'report_compare（多报告/二次对比只读查询）',
    'tool_search': 'tool_search（检索其他只读工具 Schema）',
}


def _agent_tool_hint(allowed_tools) -> str:
    tools = [name for name in (allowed_tools or ()) if name in _TOOL_HINTS]
    if tools:
        joined = '、'.join(_TOOL_HINTS[name] for name in tools)
        tip = f'缺证据时可调用只读工具自行核对：{joined}。'
    else:
        tip = '本次不提供额外只读工具，按预取上下文分析。'
    return (
        f'按上方平台 Skill 的输入/输出契约分析本任务数据。预取上下文可能不全，{tip}'
        '核对清楚后只输出一个 JSON 对象结论，不要解释、不要 Markdown 代码块。'
    )


def _agent_message(messages: List[Dict[str, str]], allowed_tools=()) -> str:
    """把「system + user」提示词转成 Agent 模式的一轮用户消息（Skill 由 Agent 侧注入）。"""
    user_payload = ''
    for message in messages:
        if message.get('role') == 'user':
            user_payload = str(message.get('content') or '')
    return f'{_agent_tool_hint(allowed_tools)}\n\n【预取上下文】\n{user_payload}'


class AnalysisRunner:
    """一条分析记录的完整执行链路（幂等：completed 直接复用）。"""

    def __init__(self, *, repository, skills: SkillLoader, context):
        self._repo = repository
        self._skills = skills
        self._context = context

    # ------------------------------------------------------------ public

    @staticmethod
    def _owner_id(task: Dict[str, Any],
                  operator_id: Optional[int] = None) -> Optional[int]:
        """本次分析消耗谁的模型额度：谁跑用谁的 token。

        优先本次操作人（手动触发带过来的登录用户）；事件驱动没有请求身份，
        用任务最后更新人（重新执行/重新评估会把更新人切到提交人），
        都没有才回退创建人（兼容历史任务）。
        """
        for candidate in (operator_id, task.get('updated_by_user_id'),
                          task.get('created_by_user_id')):
            try:
                value = int(candidate or 0)
            except (TypeError, ValueError):
                continue
            if value > 0:
                return value
        return None

    def ensure_pending(self, item: AnalysisItem, task_id: int, case_id: str = '',
                       success: bool = True) -> None:
        """事件到达即建 pending 记录，让前端立刻看到「排队中/分析中」。

        不取执行/评估上下文（不阻塞事件线程）；任何异常都吞掉，真正的失败由
        执行阶段落 failed。未勾选 / 仅异常用例过滤时不建记录。
        """
        try:
            task = self._context.get_task(task_id)
            selection = self._selection(task, item)
            if selection is None:
                return
            if (item == AnalysisItem.CASE_EXECUTION
                    and selection.only_abnormal_cases and success):
                return
            bundle = self._skills.get(SKILL_BY_ITEM[item])
            prompt_version = self._prompt_version(bundle)
            scope = SCOPE_BY_ITEM[item].value
            record = self._repo.get(scope=scope, task_id=task_id,
                                    test_case_id=case_id or '',
                                    prompt_version=prompt_version)
            if record is None:
                self._repo.create_pending(**self._record_fields(
                    task, item, task_id, case_id, bundle, [], prompt_version))
        except Exception:  # noqa: BLE001 - 预热失败不影响正式执行
            logger.warning('分析 pending 预热失败 task=%s case=%s item=%s',
                           task_id, case_id, item, exc_info=True)

    def prepare_manual_run(self, scope: str, task_id: int,
                           case_id: str = '',
                           operator_id: Optional[int] = None
                           ) -> Optional[Dict[str, Any]]:
        """手动触发前同步建/重置 pending 记录（前端立刻可见「分析中」）。

        - 已有 completed：原样返回（幂等，不重复调用模型）
        - pending/running：原样返回（避免并发重复跑）
        - failed/skipped：重置为 pending，交给后台线程重跑

        operator_id：本次点击分析的用户，额度按「谁跑用谁」记在该用户名下。
        """
        item = _ITEM_BY_SCOPE.get(scope)
        if item is None:
            return None
        try:
            task = self._context.get_task(task_id, use_cache=False)
            bundle = self._skills.get(SKILL_BY_ITEM[item])
            prompt_version = self._prompt_version(bundle)
            record = self._repo.get(scope=scope, task_id=task_id,
                                    test_case_id=case_id or '',
                                    prompt_version=prompt_version)
            if record is None:
                return self._repo.create_pending(**self._record_fields(
                    task, item, task_id, case_id, bundle, [], prompt_version,
                    operator_id=operator_id))
            if record.get('status') in ('completed', 'pending', 'running'):
                return record
            return self._repo.update(record['id'], status='pending',
                                     error_code=None, error_message=None,
                                     completed_at=None,
                                     owner_id=self._owner_id(task, operator_id))
        except Exception:  # noqa: BLE001
            logger.warning('准备手动分析失败 task=%s case=%s scope=%s',
                           task_id, case_id, scope, exc_info=True)
            return None

    def prepare_retry(self, scope: str, task_id: int,
                      case_id: str = '',
                      operator_id: Optional[int] = None
                      ) -> Optional[Dict[str, Any]]:
        """重跑前把记录重置为 pending（completed/failed/skipped 都可重跑）。"""
        item = _ITEM_BY_SCOPE.get(scope)
        if item is None:
            return None
        try:
            task = self._context.get_task(task_id, use_cache=False)
            bundle = self._skills.get(SKILL_BY_ITEM[item])
            prompt_version = self._prompt_version(bundle)
            record = self._repo.get(scope=scope, task_id=task_id,
                                    test_case_id=case_id or '',
                                    prompt_version=prompt_version)
            if record is None:
                return self._repo.create_pending(**self._record_fields(
                    task, item, task_id, case_id, bundle, [], prompt_version,
                    operator_id=operator_id))
            if record.get('status') in ('pending', 'running'):
                return record
            return self._repo.update(record['id'], status='pending',
                                     error_code=None, error_message=None,
                                     completed_at=None,
                                     owner_id=self._owner_id(task, operator_id))
        except Exception:  # noqa: BLE001
            logger.warning('准备重跑分析失败 task=%s case=%s scope=%s',
                           task_id, case_id, scope, exc_info=True)
            return None

    def execute_manual(self, scope: str, task_id: int, case_id: str = '',
                       operator_id: Optional[int] = None) -> None:
        """后台线程执行手动分析；不满足条件时把 pending 落 skipped，避免卡在「分析中」。"""
        try:
            if scope == AnalysisScope.CASE_EXECUTION.value:
                record = self.run_case_execution(
                    task_id, case_id, success=False, force=True,
                    operator_id=operator_id)
            elif scope == AnalysisScope.CASE_EVALUATION.value:
                record = self.run_case_evaluation(
                    task_id, case_id, force=True, operator_id=operator_id)
            else:
                record = self.run_task(
                    task_id, force=True, operator_id=operator_id)
            if record is None:
                self._skip_pending(
                    scope, task_id, case_id,
                    '当前不满足分析条件（任务未收敛或没有可分析的数据）')
        except Exception as exc:  # noqa: BLE001
            logger.exception('手动分析执行失败 task=%s case=%s scope=%s',
                             task_id, case_id, scope)
            # 跳过原因带原始错误摘要，前端「已跳过」直接展示可读原因
            self._skip_pending(scope, task_id, case_id,
                               f'分析执行异常：{exc}')

    def _skip_pending(self, scope: str, task_id: int, case_id: str,
                      message: str) -> None:
        item = _ITEM_BY_SCOPE.get(scope)
        if item is None:
            return
        try:
            bundle = self._skills.get(SKILL_BY_ITEM[item])
            record = self._repo.get(scope=scope, task_id=task_id,
                                    test_case_id=case_id or '',
                                    prompt_version=self._prompt_version(bundle))
            if record is None or record.get('status') not in ('pending', 'running'):
                return
            skipped = self._repo.mark_skipped(
                record['id'], _DATA_INCOMPLETE, message)
            publish_status(skipped, EventType.ANALYSIS_FAILED)
        except Exception:  # noqa: BLE001
            logger.warning('手动分析跳过落库失败 scope=%s task=%s',
                           scope, task_id, exc_info=True)

    def run_case_execution(self, task_id: int, case_id: str,
                           success: bool,
                           force: bool = False,
                           operator_id: Optional[int] = None
                           ) -> Optional[Dict[str, Any]]:
        """用例执行分析。

        force=True（前端手动「立即灵犀分析」）时不看任务勾选与「仅异常用例」过滤，
        用户点了就分析该用例。
        """
        task = self._context.get_task(task_id)
        if not force:
            selection = self._selection(task, AnalysisItem.CASE_EXECUTION)
            if selection is None:
                return None
            # 只分析异常用例：成功的用例直接不建记录（省调用、省表空间）
            if selection.only_abnormal_cases and success:
                return None

        payload = self._context.get_case_results(task_id, case_id)
        results = payload.get('results') or []
        if not results:
            return self._finish_without_llm(
                task, AnalysisItem.CASE_EXECUTION, task_id, case_id,
                _DATA_INCOMPLETE, '该用例没有可分析的结果')
        logs_payload = self._context.get_case_logs(task_id, case_id)
        logs = logs_payload.get('items') or []
        logs_source = logs_payload.get('source') or 'none'
        algorithms = self._algorithms(task, results)

        def build(prompt: str) -> List[Dict[str, str]]:
            return prompt_builder.build_case_execution_messages(
                system_prompt=prompt, task=task,
                case_name=payload.get('case_name') or case_id,
                results=results, logs=logs, logs_source=logs_source)

        return self._run_llm(task, AnalysisItem.CASE_EXECUTION, task_id,
                             case_id, algorithms, build,
                             fingerprint=self._fingerprint(
                                 _result_fingerprint_rows(results)),
                             operator_id=operator_id)

    def run_case_evaluation(self, task_id: int, case_id: str,
                            force: bool = False,
                            operator_id: Optional[int] = None
                            ) -> Optional[Dict[str, Any]]:
        """用例评估分析（force=True 时忽略任务勾选，手动触发即分析）。"""
        task = self._context.get_task(task_id)
        if not force and self._selection(task, AnalysisItem.CASE_EVALUATION) is None:
            return None

        payload = self._context.get_case_results(task_id, case_id)
        results = payload.get('results') or []
        result_ids = [r.get('id') or r.get('result_id') for r in results]
        dimension_map = self._dimension_map(result_ids, task_id, case_id)
        if not dimension_map:
            return self._finish_without_llm(
                task, AnalysisItem.CASE_EVALUATION, task_id, case_id,
                _DATA_INCOMPLETE, '该用例没有维度评估结果')
        logs_payload = self._context.get_case_logs(task_id, case_id)
        logs = logs_payload.get('items') or []
        logs_source = logs_payload.get('source') or 'none'
        algorithms = self._algorithms(task, results)

        def build(prompt: str) -> List[Dict[str, str]]:
            return prompt_builder.build_case_evaluation_messages(
                system_prompt=prompt, task=task,
                case_name=payload.get('case_name') or case_id,
                results=results, dimension_map=dimension_map, logs=logs,
                logs_source=logs_source)

        return self._run_llm(task, AnalysisItem.CASE_EVALUATION, task_id,
                             case_id, algorithms, build,
                             fingerprint=self._fingerprint(
                                 _dimension_fingerprint_rows(dimension_map)),
                             operator_id=operator_id)

    def run_task(self, task_id: int,
                 force: bool = False,
                 operator_id: Optional[int] = None
                 ) -> Optional[Dict[str, Any]]:
        """任务总结分析（force=True 时忽略任务勾选，但执行/评估仍须收敛）。"""
        task = self._context.get_task(task_id, use_cache=False)
        if not force and self._selection(task, AnalysisItem.TASK_SUMMARY) is None:
            return None
        # 任务级分析以「评估也收敛」为准：评估未终态时不分析，等事件再触发
        if str(task.get('status') or '') not in ('completed', 'failed'):
            return None
        task_cases = self._context.get_task_cases(task_id)
        unfinished = ('pending', 'queued', 'running', 'calculating')
        for case in task_cases:
            if str(case.get('evaluation_status') or '') in unfinished:
                logger.info('任务评估未收敛，跳过任务分析 task=%s', task_id)
                return None

        results = self._context.get_task_results(task_id)
        if not results:
            return self._finish_without_llm(
                task, AnalysisItem.TASK_SUMMARY, task_id, '',
                _DATA_INCOMPLETE, '任务没有可分析的结果')
        result_ids = [r.get('id') or r.get('result_id') for r in results]
        dimension_map = self._context.get_dimensions(result_ids)
        algorithms = self._algorithms(task, results)
        case_analyses = [
            {'test_case_id': row.get('test_case_id'),
             'conclusion': row.get('conclusion')}
            for row in self._repo.list_records(
                task_id=task_id,
                scope=AnalysisScope.CASE_EXECUTION.value)
            if row.get('status') == 'completed' and row.get('conclusion')
        ]

        def build(prompt: str) -> List[Dict[str, str]]:
            return prompt_builder.build_task_messages(
                system_prompt=prompt, task=task, task_cases=task_cases,
                results=results, dimension_map=dimension_map,
                case_analyses=case_analyses)

        return self._run_llm(task, AnalysisItem.TASK_SUMMARY, task_id, '',
                             algorithms, build,
                             # 任务总结同时依据结果与维度评估：两者任一重建都要重跑
                             fingerprint=self._fingerprint(
                                 _result_fingerprint_rows(results)
                                 + _dimension_fingerprint_rows(dimension_map)),
                             operator_id=operator_id)

    # ------------------------------------------------------------ internal

    def _dimension_map(self, result_ids, task_id: int,
                       case_id: str) -> Dict[int, List[Dict[str, Any]]]:
        """维度评估结果：优先带原始报文，报文对象缺失时降级为仅评分。

        报文按指针读对象（sha256 校验），单个对象缺失即整批失败；评估分析
        缺报文仍有维度分/结论/错误信息可用，因此降级继续，不整条落 skipped。
        两次都失败时由 ContextError 上抛，由编排层落可读跳过原因。
        """
        try:
            return self._context.get_dimensions(result_ids, include_body=True)
        except ContextError as exc:
            logger.warning('维度原始报文不可用，降级为仅评分分析 task=%s case=%s: %s',
                           task_id, case_id, exc)
            return self._context.get_dimensions(result_ids, include_body=False)

    @staticmethod
    def _selection(task: Dict[str, Any], item: AnalysisItem):
        config = task.get('config') or {}
        selection = parse_analysis_config(config.get(CONFIG_KEY))
        return selection if selection.wants(item) else None

    @staticmethod
    def _prompt_version(bundle) -> str:
        """口径版本：schema + Skill version + 内容哈希（Skill 改动即产生新记录）。"""
        return (f'{ANALYSIS_SCHEMA_VERSION}:{bundle.version or "0"}:'
                f'{bundle.content_hash[:8]}')

    @staticmethod
    def _fingerprint(rows: List[Any]) -> str:
        """结果/维度行的数据版本指纹（同一批数据得到同一指纹）。"""
        raw = json.dumps(rows, ensure_ascii=False, sort_keys=True, default=str)
        return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:32]

    @staticmethod
    def _data_changed(record: Dict[str, Any], fingerprint: str) -> bool:
        """分析记录依据的数据是否已重建（重新执行 / 重新评估）。

        幂等键只跟 Skill 口径有关，数据变化不会换 key；这里比对结果指纹：
        重新执行会删旧结果重建、重新评估会重写维度行，指纹随之变化。
        历史记录未存指纹（None）按已变化处理，下次事件到达时补跑并写入指纹。
        """
        if not fingerprint:
            return False
        return str(record.get('context_sha256') or '') != fingerprint

    @staticmethod
    def _algorithms(task: Dict[str, Any],
                    results: List[Dict[str, Any]]) -> List[str]:
        names: List[str] = []
        for result in results:
            name = (result.get('algorithm_type')
                    or task.get('algorithm_type') or '').strip()
            if name and name not in names:
                names.append(name)
        return names[:3]

    def _record_fields(self, task, item, task_id, case_id, bundle, refs,
                       prompt_version,
                       operator_id: Optional[int] = None) -> Dict[str, Any]:
        return {
            'scope': SCOPE_BY_ITEM[item].value,
            'status': 'pending',
            'task_id': int(task_id),
            'test_case_id': case_id or '',
            'result_id': 0,
            'owner_id': self._owner_id(task, operator_id),
            'algorithm_type': (task.get('algorithm_type') or ''),
            'skill_name': bundle.name,
            'skill_version': bundle.version,
            'content_hash': bundle.content_hash,
            'profile_refs': refs,
            'prompt_version': prompt_version,
        }

    def _finish_without_llm(self, task, item, task_id, case_id,
                            code: str, message: str):
        bundle = self._skills.get(SKILL_BY_ITEM[item])
        prompt_version = self._prompt_version(bundle)
        record = self._repo.get(
            scope=SCOPE_BY_ITEM[item].value, task_id=task_id,
            test_case_id=case_id or '', prompt_version=prompt_version)
        if record is None:
            record = self._repo.create_pending(**self._record_fields(
                task, item, task_id, case_id, bundle, [], prompt_version))
        if record.get('status') in ('completed', 'skipped'):
            return record
        skipped = self._repo.mark_skipped(record['id'], code, message)
        publish_status(skipped, EventType.ANALYSIS_FAILED)
        return skipped

    def _run_llm(self, task, item, task_id, case_id, algorithms,
                 build_messages: Callable[[str], List[Dict[str, str]]],
                 fingerprint: str = '',
                 operator_id: Optional[int] = None):
        try:
            bundle = self._skills.get(SKILL_BY_ITEM[item])
        except SkillUnavailable as exc:
            logger.error('分析 Skill 不可用：%s', exc)
            return self._finish_without_llm(
                task, item, task_id, case_id,
                AnalysisErrorCode.SKILL_UNAVAILABLE.value, str(exc))

        prompt, refs = build_prompt(bundle, algorithms)
        prompt_version = self._prompt_version(bundle)
        scope = SCOPE_BY_ITEM[item].value
        record = self._repo.get(scope=scope, task_id=task_id,
                                test_case_id=case_id or '',
                                prompt_version=prompt_version)
        # 额度归属：谁跑用谁的 token（操作人 > 任务更新人 > 创建人）
        owner_id = self._owner_id(task, operator_id)
        if record and (int(record.get('owner_id') or 0) or None) != owner_id:
            record = self._repo.update(record['id'], owner_id=owner_id) or record
        if record and record.get('status') == 'completed':
            if not self._data_changed(record, fingerprint):
                return record
            # 数据已重建（重新执行/重新评估）：旧结论作废，就地重跑覆盖
            logger.info('分析依据的数据已变化，重跑分析 scope=%s task=%s case=%s',
                        scope, task_id, case_id)
            record = self._repo.update(
                record['id'], status='pending', completed_at=None,
                error_code=None, error_message=None)
        if record is None:
            record = self._repo.create_pending(**self._record_fields(
                task, item, task_id, case_id, bundle, refs, prompt_version,
                operator_id=operator_id))

        try:
            messages = build_messages(prompt)
        except ContextError as exc:
            failed = self._repo.mark_failed(
                record['id'], _DATA_INCOMPLETE, str(exc))
            publish_status(failed, EventType.ANALYSIS_FAILED)
            return failed

        record = self._repo.mark_running(record['id'])
        # 预热阶段没算 profile，正式执行时补齐追溯字段
        self._repo.update(record['id'], profile_refs=refs,
                          skill_version=bundle.version,
                          content_hash=bundle.content_hash)
        publish_status(record, EventType.ANALYSIS_STATUS_CHANGED)
        started = time.monotonic()
        last_error: Optional[llm_client.LlmCallError] = None
        # 多轮 + 只读工具：模型可按需查执行与日志（Skill allowed-tools 白名单约束）
        agent_mode = str(Config.MODE).lower() == 'agent'
        # Agent 失败回退单轮补全不占用重试次数：额外预留一次尝试
        attempts = max(1, int(Config.MAX_ATTEMPTS)) + (1 if agent_mode else 0)
        messages_attempt = messages
        owner_id = owner_id or 0
        scope = {'task_ids': [int(task_id)]}

        for attempt in range(attempts):
            try:
                if agent_mode:
                    agent_result = agent_run_client.run(
                        owner_id=owner_id,
                        tenant_id=Config.DEFAULT_TENANT_ID,
                        skill=SKILL_BY_ITEM[item],
                        message=_agent_message(messages, bundle.allowed_tools),
                        scope=scope)
                    raw_text = str(agent_result.get('text') or '')
                    model_name = str(agent_result.get('model') or '')
                    provider_name = ''
                    usage = {
                        'prompt_tokens': int(agent_result.get('token_in') or 0),
                        'completion_tokens': int(
                            agent_result.get('token_out') or 0),
                    }
                    logger.info(
                        '灵犀分析走 Agent 多轮 run_id=%s scope=%s task=%s case=%s',
                        agent_result.get('run_id'), scope, task_id, case_id)
                    finish_reason = ''
                else:
                    response = llm_client.complete(
                        owner_id=owner_id,
                        tenant_id=Config.DEFAULT_TENANT_ID,
                        messages=messages_attempt,
                        temperature=Config.LLM_TEMPERATURE,
                        max_output_tokens=Config.LLM_MAX_OUTPUT_TOKENS)
                    raw_text = response.get('text') or ''
                    model_name = str(response.get('model') or '')
                    provider_name = str(response.get('provider_id') or '')
                    usage = response.get('usage') or {}
                    finish_reason = response.get('finish_reason') or ''
                data = parse_conclusion(raw_text)
                if data is None:
                    raise llm_client.LlmCallError(
                        AnalysisErrorCode.INVALID_OUTPUT.value,
                        (f'模型输出不是合法 JSON 结论（finish={finish_reason}，'
                         f'原文开头：{raw_text[:300]}）'), retryable=True)
                normalized = normalize_conclusion(data)
                completed = self._repo.mark_completed(
                    record['id'],
                    conclusion=normalized['conclusion'],
                    findings=normalized['findings'],
                    severity=normalized['severity'],
                    verdict=normalized['verdict'],
                    model=model_name,
                    provider_id=provider_name,
                    tokens_in=int(usage.get('prompt_tokens') or 0),
                    tokens_out=int(usage.get('completion_tokens') or 0),
                    latency_ms=int((time.monotonic() - started) * 1000),
                    # 记录本次分析依据的数据版本，重新执行/重新评估后据此重跑
                    context_sha256=fingerprint or (record.get('context_sha256') or None),
                )
                publish_status(completed, EventType.ANALYSIS_COMPLETED)
                return completed
            except (llm_client.LlmCallError,
                    agent_run_client.AgentRunError) as exc:
                if isinstance(exc, agent_run_client.AgentRunError):
                    last_error = llm_client.LlmCallError(
                        exc.code, str(exc), retryable=exc.retryable)
                else:
                    last_error = exc
                # Agent 模式失败（工具无凭证 / 超时 / 终态失败）：按配置回退单轮补全
                if agent_mode and Config.FALLBACK_TO_COMPLETION:
                    logger.warning(
                        'Agent 分析失败，回退一次性补全 scope=%s task=%s case=%s: %s',
                        scope, task_id, case_id, last_error)
                    agent_mode = False
                    messages_attempt = list(messages)
                    continue
                if (last_error.code == AnalysisErrorCode.INVALID_OUTPUT.value
                        and attempt + 1 < attempts):
                    if agent_mode and Config.FALLBACK_TO_COMPLETION:
                        agent_mode = False
                    # 格式修复重试：明确要求只输出 JSON
                    messages_attempt = list(messages) + [{
                        'role': 'user',
                        'content': ('上一次输出不是合法 JSON。请只输出一个 JSON '
                                    '对象，不要解释、不要 Markdown 代码块。'),
                    }]
                    continue
                if not last_error.retryable:
                    break
            except Exception as exc:  # noqa: BLE001 - 未预期异常也要落 failed，避免卡 running
                logger.exception('分析执行异常 scope=%s task=%s case=%s',
                                 scope, task_id, case_id)
                last_error = llm_client.LlmCallError(
                    AnalysisErrorCode.LLM_INVOCATION_ERROR.value, str(exc),
                    retryable=False)
                break

        failed = self._repo.mark_failed(
            record['id'], (last_error.code if last_error
                           else AnalysisErrorCode.LLM_INVOCATION_ERROR.value),
            str(last_error or '分析失败'),
            latency_ms=int((time.monotonic() - started) * 1000))
        publish_status(failed, EventType.ANALYSIS_FAILED)
        return failed
