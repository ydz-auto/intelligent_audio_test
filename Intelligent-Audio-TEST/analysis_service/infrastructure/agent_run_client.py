# -*- coding: utf-8 -*-
"""调用 agent_service 内部有界 Agent run（多轮 + 只读工具）。

用途：灵犀分析不再只靠一次性预取上下文——分析时模型可自行调用
``task_diagnose`` / ``log_diagnose`` / ``tool_search``（Skill allowed-tools 白名单）
按需查任务、用例执行结果与日志，再给出 JSON 结论。

Key 与工具凭证都留在 agent_service；本模块只拿最终文本与用量。
"""
import json
import logging
import socket
import urllib.error
import urllib.request
from typing import Any, Dict, Optional

from shared.constants.analysis import AnalysisErrorCode

from analysis_service.config.config import Config

logger = logging.getLogger(__name__)

_RUN_PATH = '/internal/agent/runs'


class AgentRunError(RuntimeError):
    """一次内部 Agent run 失败（code 为 AnalysisErrorCode 值）。"""

    def __init__(self, code: str, message: str, retryable: bool = False):
        self.code = code
        self.retryable = retryable
        super().__init__(message)


def run(*, owner_id: int, tenant_id: str, skill: str, message: str,
        max_rounds: int = 0, max_tool_calls: int = 0,
        scope: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """执行一次内部有界 run，返回 {text, model, status, token_in, token_out, run_id}。

    ``scope`` 是本次分析关联的只读资源范围（``task_ids`` / ``report_ids``），
    agent_service 会用它限制诊断/报告类工具只能访问这些资源。

    Raises:
        AgentRunError: 端点未配置 / 不可用 / 终态非成功时抛出。
    """
    if not Config.INTERNAL_AGENT_TOKEN:
        raise AgentRunError(AnalysisErrorCode.LLM_INVOCATION_ERROR,
                            'INTERNAL_AGENT_TOKEN 未配置，无法调用 Agent run')
    url = Config.AGENT_SERVICE_URL + _RUN_PATH
    body = json.dumps({
        'owner_id': int(owner_id),
        'tenant_id': tenant_id or '',
        'skill': skill or '',
        'message': message,
        'scope': scope or {},
        'max_rounds': int(max_rounds or Config.AGENT_MAX_ROUNDS),
        'max_tool_calls': int(max_tool_calls or Config.AGENT_MAX_TOOL_CALLS),
        'wait_seconds': int(Config.AGENT_RUN_TIMEOUT_SECONDS),
    }, ensure_ascii=False).encode('utf-8')
    request = urllib.request.Request(
        url, data=body, method='POST',
        headers={
            'Content-Type': 'application/json',
            'X-Internal-Token': Config.INTERNAL_AGENT_TOKEN,
        })
    # HTTP 客户端超时略大于服务端等待上限，避免服务端还在收尾时先断开
    timeout = float(Config.AGENT_RUN_TIMEOUT_SECONDS) + 30.0
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read().decode('utf-8'))
    except socket.timeout as exc:
        raise AgentRunError(AnalysisErrorCode.LLM_TIMEOUT,
                            f'Agent run 超时（>{timeout:.0f}s）',
                            retryable=True) from exc
    except urllib.error.HTTPError as exc:
        raw = ''
        try:
            raw = exc.read().decode('utf-8')
            detail = json.loads(raw).get('detail') if raw else ''
        except (ValueError, OSError):
            detail = ''
        raise AgentRunError(
            AnalysisErrorCode.LLM_INVOCATION_ERROR,
            f'agent_service 返回 {exc.code}：{detail or raw[:200]}',
            retryable=exc.code >= 500) from exc
    except urllib.error.URLError as exc:
        raise AgentRunError(AnalysisErrorCode.LLM_INVOCATION_ERROR,
                            f'agent_service 不可用：{exc.reason}',
                            retryable=True) from exc
    except ValueError as exc:
        raise AgentRunError(AnalysisErrorCode.LLM_INVOCATION_ERROR,
                            'agent_service 响应不是合法 JSON',
                            retryable=True) from exc

    status = str(data.get('status') or '')
    if status != 'SUCCEEDED':
        raise AgentRunError(
            AnalysisErrorCode.LLM_INVOCATION_ERROR,
            f'Agent run 未成功（status={status}）：{data.get("error") or "无输出"}',
            retryable=status in ('FAILED', 'BUDGET_EXCEEDED'))
    text = str(data.get('text') or '')
    if not text.strip():
        raise AgentRunError(AnalysisErrorCode.INVALID_OUTPUT,
                            'Agent run 结束但没有最终文本', retryable=True)
    return data
