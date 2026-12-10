# -*- coding: utf-8 -*-
"""单次分析执行：取数 → 拼提示词 → 调用户模型 → 解析 → 落库 → 发事件。"""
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
from analysis_service.infrastructure import llm_client
from analysis_service.infrastructure.context_source import ContextError
from analysis_service.infrastructure.skill_loader import (
    SkillLoader, SkillUnavailable, build_prompt,
)

logger = logging.getLogger(__name__)

_DATA_INCOMPLETE = AnalysisErrorCode.DATA_INCOMPLETE.value


class AnalysisRunner:
    """一条分析记录的完整执行链路（幂等：completed 直接复用）。"""

    def __init__(self, *, repository, skills: SkillLoader, context):
        self._repo = repository
        self._skills = skills
        self._context = context

    # ------------------------------------------------------------ public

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

    def run_case_execution(self, task_id: int, case_id: str,
                           success: bool) -> Optional[Dict[str, Any]]:
        task = self._context.get_task(task_id)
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
                             case_id, algorithms, build)

    def run_case_evaluation(self, task_id: int, case_id: str
                            ) -> Optional[Dict[str, Any]]:
        task = self._context.get_task(task_id)
        if self._selection(task, AnalysisItem.CASE_EVALUATION) is None:
            return None

        payload = self._context.get_case_results(task_id, case_id)
        results = payload.get('results') or []
        result_ids = [r.get('id') or r.get('result_id') for r in results]
        dimension_map = self._context.get_dimensions(result_ids, include_body=True)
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
                             case_id, algorithms, build)

    def run_task(self, task_id: int) -> Optional[Dict[str, Any]]:
        task = self._context.get_task(task_id, use_cache=False)
        if self._selection(task, AnalysisItem.TASK_SUMMARY) is None:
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
                             algorithms, build)

    # ------------------------------------------------------------ internal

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
                       prompt_version) -> Dict[str, Any]:
        return {
            'scope': SCOPE_BY_ITEM[item].value,
            'status': 'pending',
            'task_id': int(task_id),
            'test_case_id': case_id or '',
            'result_id': 0,
            'owner_id': int(task.get('created_by_user_id') or 0) or None,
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
                 build_messages: Callable[[str], List[Dict[str, str]]]):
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
        if record and record.get('status') == 'completed':
            return record
        if record is None:
            record = self._repo.create_pending(**self._record_fields(
                task, item, task_id, case_id, bundle, refs, prompt_version))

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
        attempts = max(1, int(Config.MAX_ATTEMPTS))
        messages_attempt = messages

        for attempt in range(attempts):
            try:
                response = llm_client.complete(
                    owner_id=int(task.get('created_by_user_id') or 0),
                    tenant_id=Config.DEFAULT_TENANT_ID,
                    messages=messages_attempt,
                    temperature=Config.LLM_TEMPERATURE,
                    max_output_tokens=Config.LLM_MAX_OUTPUT_TOKENS)
                raw_text = response.get('text') or ''
                data = parse_conclusion(raw_text)
                if data is None:
                    finish = response.get('finish_reason') or ''
                    raise llm_client.LlmCallError(
                        AnalysisErrorCode.INVALID_OUTPUT.value,
                        (f'模型输出不是合法 JSON 结论（finish={finish}，'
                         f'原文开头：{raw_text[:300]}）'), retryable=True)
                normalized = normalize_conclusion(data)
                usage = response.get('usage') or {}
                completed = self._repo.mark_completed(
                    record['id'],
                    conclusion=normalized['conclusion'],
                    findings=normalized['findings'],
                    severity=normalized['severity'],
                    verdict=normalized['verdict'],
                    model=str(response.get('model') or ''),
                    provider_id=str(response.get('provider_id') or ''),
                    tokens_in=int(usage.get('prompt_tokens') or 0),
                    tokens_out=int(usage.get('completion_tokens') or 0),
                    latency_ms=int((time.monotonic() - started) * 1000),
                )
                publish_status(completed, EventType.ANALYSIS_COMPLETED)
                return completed
            except llm_client.LlmCallError as exc:
                last_error = exc
                if (exc.code == AnalysisErrorCode.INVALID_OUTPUT.value
                        and attempt + 1 < attempts):
                    # 格式修复重试：明确要求只输出 JSON
                    messages_attempt = list(messages) + [{
                        'role': 'user',
                        'content': ('上一次输出不是合法 JSON。请只输出一个 JSON '
                                    '对象，不要解释、不要 Markdown 代码块。'),
                    }]
                    continue
                if not exc.retryable:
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
