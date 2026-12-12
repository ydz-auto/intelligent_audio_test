# -*- coding: utf-8 -*-
"""报告级灵犀分析渲染器（输出单份自包含 HTML）。

调用链：report_service 报告生成完成后（用户勾选「生成灵犀分析」）→
``POST /internal/analysis/report``（本服务）→ 平台 Skill ``report-analysis`` 提示词
+ 用户自带模型 → 返回 HTML 交给 report_service 存储（报告详情透出）。

与用例/任务分析的区别：不落 ``analysis_records``（报告的 AI 分析属于报告本身，
由 report_service 存进报告 config），也不做 JSON 结论解析，输出必须是 HTML。
"""
import json
import logging
import re
from typing import Any, Dict, List

from analysis_service.config.config import Config
from analysis_service.infrastructure import agent_run_client
from analysis_service.infrastructure.llm_client import LlmCallError, complete
from analysis_service.infrastructure.skill_loader import (
    SkillLoader,
    SkillUnavailable,
    build_prompt,
)

logger = logging.getLogger(__name__)

# 模型偶尔会套 Markdown 围栏：抽取时优先去围栏，再兜底截取完整文档
_FENCE_RE = re.compile(r'^\s*```(?:html)?\s*|\s*```\s*$', re.IGNORECASE)
_DOC_START_RE = re.compile(r'<!DOCTYPE\s+html|<html[\s>]', re.IGNORECASE)
_DOC_END = '</html>'
# 原始输出保留长度上限（错误信息里带原文开头，避免日志爆炸）
_RAW_EXCERPT_CHARS = 400
# 输出被截断（未闭合）时的一次精简重写指令：报告维度多时模型容易写超输出上限
_COMPACT_RETRY_INSTRUCTION = (
    '上一次输出被截断（未完整闭合）。请输出精简版：只保留 总体判定 / 关键指标 / 分布与对比 / '
    '风险与异常 / 行动建议 五段，指标卡不超过 6 张、统计图 4 张以内（每张 ≤6 行），正文控制在 4200 字以内；'
    '只输出 <div class="ra-report">…</div> 片段，不要代码围栏、不要 <style>。'
)


def _agent_message(user_content: str, allowed_tools) -> str:
    """Agent 模式的用户消息：预取上下文 + 只读工具提示（按 Skill 白名单生成）。"""
    tools = [str(name).strip() for name in (allowed_tools or ()) if str(name).strip()]
    tip = (f'缺证据时可调用 Skill 允许的只读工具补查：{"、".join(tools)}。'
           if tools else '本次不提供额外只读工具，按预取上下文分析。')
    return (
        f'{tip}\n最终只输出一个 <div class="ra-report">…</div> 片段，'
        '不要解释、不要 Markdown 代码块、不要 <style>。\n\n'
        f'【预取上下文】\n{user_content}'
    )


def _agent_scope(payload: Dict[str, Any]) -> Dict[str, Any]:
    """本次报告分析允许工具访问的资源范围（报告 + 关联任务）。"""
    scope: Dict[str, Any] = {}
    report_id = payload.get('report_id')
    try:
        if report_id:
            scope['report_ids'] = [int(report_id)]
    except (TypeError, ValueError):
        pass
    task_ids = []
    for value in payload.get('task_ids') or []:
        try:
            task_ids.append(int(value))
        except (TypeError, ValueError):
            continue
    if task_ids:
        scope['task_ids'] = task_ids
    return scope


class ReportAnalysisError(RuntimeError):
    """报告分析失败（code 对齐 AnalysisErrorCode 值）。"""

    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(message)


def _strip_fence(text: str) -> str:
    return _FENCE_RE.sub('', (text or '').strip()).strip()


def _extract_html(text: str) -> str:
    """从模型输出中抽取分析 HTML（完整文档或 `.ra-report` 片段，去围栏）。"""
    stripped = _strip_fence(text)
    if not stripped:
        raise ReportAnalysisError('INVALID_OUTPUT', '模型未返回内容')
    start = _DOC_START_RE.search(stripped)
    if start is not None:
        end_index = stripped.lower().rfind(_DOC_END)
        if end_index < 0:
            excerpt = stripped[:_RAW_EXCERPT_CHARS]
            raise ReportAnalysisError(
                'INVALID_OUTPUT', f'模型返回的 HTML 不完整（缺少 </html>），原文开头：{excerpt}')
        return stripped[start.start():end_index + len(_DOC_END)]
    # 片段契约（<div class="ra-report">…</div>，平台统一注入样式）
    lower = stripped.lower()
    if '<div' in lower:
        fragment = stripped[lower.find('<div'):].rstrip()
        if fragment.endswith('</div>'):
            return fragment
        excerpt = stripped[:_RAW_EXCERPT_CHARS]
        raise ReportAnalysisError(
            'INVALID_OUTPUT', f'模型返回的 HTML 片段不完整（缺少 </div>），原文开头：{excerpt}')
    excerpt = stripped[:_RAW_EXCERPT_CHARS]
    raise ReportAnalysisError(
        'INVALID_OUTPUT', f'模型未返回 HTML，原文开头：{excerpt}')


def _repair_truncated_document(text: str) -> str:
    """截断兜底：完整文档补 body/html 结束标签，片段补 </div>（内容可能不完整但可展示）。"""
    stripped = _strip_fence(text)
    start = _DOC_START_RE.search(stripped)
    if start is not None:
        html = stripped[start.start():]
        if '</body>' not in html.lower():
            html += '\n</body>'
        return html + '\n</html>'
    lower = stripped.lower()
    if '<div' in lower:
        return stripped[lower.find('<div'):].rstrip() + '\n</div>'
    raise ReportAnalysisError(
        'INVALID_OUTPUT',
        f'模型未返回 HTML，原文开头：{stripped[:_RAW_EXCERPT_CHARS]}')


class ReportAnalysisRenderer:
    """报告灵犀分析渲染器（Skill 提示词 + 用户模型 → HTML）。"""

    def __init__(self, skills: SkillLoader):
        self._skills = skills

    def render(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """渲染一份报告分析 HTML。

        Args:
            payload: 报告上下文（report_type/name/task/summary/cases/analysis/owner_id）

        Returns:
            {'html', 'model', 'tokens_in', 'tokens_out', 'skill_name', 'skill_version'}

        Raises:
            ReportAnalysisError: Skill 不可用 / 模型失败 / 输出不是 HTML。
        """
        owner_id = self._owner_id(payload)
        try:
            bundle = self._skills.get(Config.REPORT_SKILL_NAME)
        except SkillUnavailable as exc:
            raise ReportAnalysisError('SKILL_UNAVAILABLE', str(exc)) from exc

        system_prompt, profile_refs = build_prompt(bundle, self._algorithm_types(payload))
        user_content = self._serialize_payload(payload)
        messages = [
            {'role': 'system', 'content': system_prompt},
            {'role': 'user', 'content': user_content},
        ]
        try:
            text, model, usage, mode, run_id = self._generate(
                owner_id, messages, user_content, payload, bundle)
        except LlmCallError as exc:
            raise ReportAnalysisError(exc.code, str(exc)) from exc
        try:
            html = _extract_html(text)
        except ReportAnalysisError as exc:
            if exc.code != 'INVALID_OUTPUT':
                raise
            # 输出被截断（维度多时很常见）：先要一次精简版，仍不完整则补结束标签兜底
            logger.warning('报告分析输出不完整，重试精简版 report_type=%s: %s',
                           payload.get('report_type'), exc.message)
            retry_messages = messages + [
                {'role': 'assistant', 'content': text[-2000:]},
                {'role': 'user', 'content': _COMPACT_RETRY_INSTRUCTION},
            ]
            try:
                retry_response = self._complete(owner_id, retry_messages)
            except LlmCallError as retry_exc:
                raise ReportAnalysisError(retry_exc.code, str(retry_exc)) from retry_exc
            retry_text = str(retry_response.get('text') or '')
            model = retry_response.get('model') or model
            usage = retry_response.get('usage') or usage
            # 精简版由一次性补全产出，模式口径随之回退
            mode = 'completion'
            run_id = ''
            try:
                html = _extract_html(retry_text)
            except ReportAnalysisError:
                html = _repair_truncated_document(retry_text)
                logger.warning('报告分析精简版仍不完整，已补结束标签 report_type=%s chars=%s',
                               payload.get('report_type'), len(html))

        logger.info('报告分析渲染完成 report_type=%s mode=%s model=%s chars=%s profiles=%s',
                    payload.get('report_type'), mode, model, len(html),
                    ','.join(profile_refs) or '-')
        return {
            'html': html,
            'model': model,
            'tokens_in': usage.get('prompt_tokens') or usage.get('input_tokens'),
            'tokens_out': usage.get('completion_tokens') or usage.get('output_tokens'),
            'skill_name': bundle.name,
            'skill_version': bundle.version,
            # 实际命中的算法 profile（报告详情可追溯口径）
            'profiles': profile_refs,
            # 生成方式与内部 run（排障 / 成本核算可追溯）
            'mode': mode,
            'run_id': run_id,
        }

    # ------------------------------------------------------------ internal

    def _generate(self, owner_id: int, messages: List[Dict[str, str]],
                  user_content: str, payload: Dict[str, Any],
                  bundle) -> tuple:
        """执行一次生成：agent 模式走内部多轮 run，失败回退一次性补全。

        Returns:
            (text, model, usage, mode, run_id)
        """
        if str(Config.MODE).lower() == 'agent':
            try:
                result = agent_run_client.run(
                    owner_id=owner_id,
                    tenant_id=Config.DEFAULT_TENANT_ID,
                    skill=Config.REPORT_SKILL_NAME,
                    message=_agent_message(user_content, bundle.allowed_tools),
                    max_rounds=Config.REPORT_AGENT_MAX_ROUNDS,
                    max_tool_calls=Config.REPORT_AGENT_MAX_TOOL_CALLS,
                    scope=_agent_scope(payload),
                )
                logger.info('报告分析走 Agent 多轮 run_id=%s report_type=%s',
                            result.get('run_id'), payload.get('report_type'))
                usage = {
                    'prompt_tokens': int(result.get('token_in') or 0),
                    'completion_tokens': int(result.get('token_out') or 0),
                }
                return (str(result.get('text') or ''),
                        str(result.get('model') or ''), usage, 'agent',
                        str(result.get('run_id') or ''))
            except agent_run_client.AgentRunError as exc:
                logger.warning('报告分析 Agent 模式失败，回退一次性补全 report_type=%s: %s',
                               payload.get('report_type'), exc)

        response = self._complete(owner_id, messages)
        return (str(response.get('text') or ''), response.get('model') or '',
                response.get('usage') or {}, 'completion', '')

    @staticmethod
    def _complete(owner_id: int, messages: List[Dict[str, str]]) -> Dict[str, Any]:
        return complete(
            owner_id=owner_id,
            tenant_id=Config.DEFAULT_TENANT_ID,
            messages=messages,
            temperature=Config.LLM_TEMPERATURE,
            max_output_tokens=Config.REPORT_MAX_OUTPUT_TOKENS,
        )

    @staticmethod
    def _algorithm_types(payload: Dict[str, Any]) -> list:
        raw = payload.get('algorithm_types') or []
        if isinstance(raw, str):
            raw = [raw]
        return [str(item).strip() for item in raw if str(item or '').strip()]

    @staticmethod
    def _owner_id(payload: Dict[str, Any]) -> int:
        try:
            owner_id = int(payload.get('owner_id') or 0)
        except (TypeError, ValueError):
            owner_id = 0
        if owner_id <= 0:
            raise ReportAnalysisError('OWNER_REQUIRED', '缺少报告创建人，无法选择模型供应商')
        return owner_id

    @staticmethod
    def _serialize_payload(payload: Dict[str, Any]) -> str:
        """序列化报告上下文（去掉 owner_id；超长按上限截断并显式标注）。"""
        data = {k: v for k, v in payload.items() if k != 'owner_id'}
        text = json.dumps(data, ensure_ascii=False, default=str)
        limit = Config.REPORT_PAYLOAD_MAX_CHARS
        if limit > 0 and len(text) > limit:
            text = text[:limit] + '…（上下文超长已截断，统计以 summary 为准）'
        return text


_renderer: ReportAnalysisRenderer = None  # type: ignore[assignment]


def get_renderer() -> ReportAnalysisRenderer:
    """惰性单例（Skills 根目录随 Config 读取）。"""
    global _renderer
    if _renderer is None:
        _renderer = ReportAnalysisRenderer(
            SkillLoader(Config.SKILLS_ROOT, Config.SKILL_CACHE_TTL_SECONDS))
    return _renderer
