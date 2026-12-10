# -*- coding: utf-8 -*-
"""调用 agent_service 内部一次性补全端点（用户自带模型）。

Key 只在 agent_service 内解密；本模块只拿文本与用量，日志中不出现 Key。
"""
import json
import logging
import socket
import urllib.error
import urllib.request
from typing import Any, Dict, List

from shared.constants.analysis import AnalysisErrorCode

from analysis_service.config.config import Config

logger = logging.getLogger(__name__)

_COMPLETION_PATH = '/internal/llm/completions'


class LlmCallError(RuntimeError):
    """一次补全失败（code 为 AnalysisErrorCode 值，retryable 决定是否重试）。"""

    def __init__(self, code: str, message: str, retryable: bool = False):
        self.code = code
        self.retryable = retryable
        super().__init__(message)


def _post(payload: Dict[str, Any]) -> Dict[str, Any]:
    url = Config.AGENT_SERVICE_URL + _COMPLETION_PATH
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    request = urllib.request.Request(
        url, data=body, method='POST',
        headers={
            'Content-Type': 'application/json',
            'X-Internal-Token': Config.INTERNAL_AGENT_TOKEN,
        })
    timeout = float(Config.LLM_TIMEOUT_SECONDS)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode('utf-8'))
    except socket.timeout as exc:
        raise LlmCallError(AnalysisErrorCode.LLM_TIMEOUT,
                           f'模型调用超时（>{timeout:.0f}s）', retryable=True) from exc
    except urllib.error.HTTPError as exc:
        raw = ''
        try:
            raw = exc.read().decode('utf-8')
            data = json.loads(raw) if raw else {}
        except (ValueError, OSError):
            data = {}
        code = str(data.get('code') or '')
        message = str(data.get('message') or data.get('detail') or raw)
        if code == AnalysisErrorCode.PROVIDER_NOT_CONFIGURED:
            raise LlmCallError(AnalysisErrorCode.PROVIDER_NOT_CONFIGURED,
                               message or '任务创建人未配置模型供应商',
                               retryable=False) from exc
        if code == AnalysisErrorCode.PROVIDER_AUTH_FAILED:
            raise LlmCallError(AnalysisErrorCode.PROVIDER_AUTH_FAILED,
                               message, retryable=False) from exc
        # 主密钥变更 / 密文损坏：Key 解密失败，用户需重新保存供应商密钥
        if ('密文校验失败' in message
                or code in ('CREDENTIAL_DECRYPT_FAILED',
                            'CREDENTIAL_STORE_UNAVAILABLE')):
            raise LlmCallError(
                AnalysisErrorCode.PROVIDER_AUTH_FAILED,
                '模型密钥不可用（可能主密钥已更换），请到「模型供应商」重新保存 Key',
                retryable=False) from exc
        retryable = exc.code >= 500
        raise LlmCallError(AnalysisErrorCode.LLM_INVOCATION_ERROR,
                           f'agent_service 返回 {exc.code}：{message}',
                           retryable=retryable) from exc
    except urllib.error.URLError as exc:
        raise LlmCallError(AnalysisErrorCode.LLM_INVOCATION_ERROR,
                           f'agent_service 不可用：{exc.reason}', retryable=True) from exc
    except ValueError as exc:
        raise LlmCallError(AnalysisErrorCode.LLM_INVOCATION_ERROR,
                           'agent_service 响应不是合法 JSON', retryable=True) from exc


def complete(*, owner_id: int, tenant_id: str, messages: List[Dict[str, str]],
             temperature: float, max_output_tokens: int) -> Dict[str, Any]:
    """执行一次补全，返回 {text, model, provider_id, usage}。"""
    if not Config.INTERNAL_AGENT_TOKEN:
        raise LlmCallError(AnalysisErrorCode.LLM_INVOCATION_ERROR,
                           'INTERNAL_AGENT_TOKEN 未配置，无法调用模型',
                           retryable=False)
    data = _post({
        'owner_id': int(owner_id),
        'tenant_id': tenant_id or '',
        'messages': messages,
        'temperature': float(temperature),
        'max_output_tokens': int(max_output_tokens),
    })
    if not data.get('success'):
        raise LlmCallError(AnalysisErrorCode.LLM_INVOCATION_ERROR,
                           str(data.get('message') or '模型调用失败'),
                           retryable=False)
    return data
