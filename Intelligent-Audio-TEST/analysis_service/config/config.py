# -*- coding: utf-8 -*-
"""analysis_service 配置。"""
import os

from shared.config.service_ports import ANALYSIS_SERVICE_HTTP_PORT
from shared.infrastructure.config import BaseConfig, _get_bool, _get_float, _get_int

_PROJECT_DIR = os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))))


class Config(BaseConfig):
    """LLM 分析编排配置。

    端口：HTTP 5012（shared/config/service_ports.py）。
    """

    PORT = _get_int('PORT', ANALYSIS_SERVICE_HTTP_PORT)
    SERVICE_NAME = 'analysis_service'
    DB_POOL_SIZE = _get_int('ANALYSIS_DB_POOL_SIZE', 3)

    # ===== 平台 Skill =====
    # 与 agent_service 的 AGENT_SKILLS_ROOT 同一物理目录（部署只读挂载）
    SKILLS_ROOT = os.environ.get(
        'AGENT_SKILLS_ROOT', os.path.join(_PROJECT_DIR, 'skills'))
    # 平台 Skill 无热更新：本服务按 TTL 重新读取文件
    SKILL_CACHE_TTL_SECONDS = _get_float('ANALYSIS_SKILL_CACHE_TTL_SECONDS', 60.0)

    # ===== 用户模型调用（agent_service 内部补全端点）=====
    AGENT_SERVICE_URL = os.environ.get(
        'AGENT_SERVICE_URL', 'http://127.0.0.1:5011').rstrip('/')
    INTERNAL_AGENT_TOKEN = os.environ.get('INTERNAL_AGENT_TOKEN', '')
    LLM_TIMEOUT_SECONDS = _get_float('ANALYSIS_LLM_TIMEOUT_SECONDS', 120.0)
    LLM_MAX_OUTPUT_TOKENS = _get_int('ANALYSIS_LLM_MAX_OUTPUT_TOKENS', 4096)
    LLM_TEMPERATURE = _get_float('ANALYSIS_LLM_TEMPERATURE', 0.2)
    # 租户口径与 agent_service 对齐（供应商按 owner + tenant 隔离）
    DEFAULT_TENANT_ID = os.environ.get('AGENT_DEFAULT_TENANT_ID', 'default')

    # ===== 编排 =====
    ENABLED = _get_bool('ANALYSIS_ENABLED', True)
    # 用例级事件到实际分析之间的静默期（API 路径按 result 发事件，需等用例收敛）
    DEBOUNCE_SECONDS = _get_float('ANALYSIS_DEBOUNCE_SECONDS', 30.0)
    DEBOUNCE_MAX_RETRY = _get_int('ANALYSIS_DEBOUNCE_MAX_RETRY', 10)
    MAX_CONCURRENCY = _get_int('ANALYSIS_MAX_CONCURRENCY', 4)
    # 同一用户的并发上限（避免撞用户 Key 的限流）
    PER_OWNER_CONCURRENCY = _get_int('ANALYSIS_PER_OWNER_CONCURRENCY', 1)
    MAX_ATTEMPTS = _get_int('ANALYSIS_MAX_ATTEMPTS', 2)

    # ===== 上下文 =====
    LOG_MAX_ROWS = _get_int('ANALYSIS_LOG_MAX_ROWS', 60)
    LOG_LEVELS = os.environ.get('ANALYSIS_LOG_LEVELS', 'error,critical,warning')
    MAX_RESULTS = _get_int('ANALYSIS_MAX_RESULTS', 50)
    # 超过该字节数时上下文快照落盘（当前实现只做记录字段预留，不写盘）
    CONTEXT_SNAPSHOT_THRESHOLD_BYTES = _get_int(
        'ANALYSIS_CONTEXT_SNAPSHOT_THRESHOLD_BYTES', 32768)

    # ===== 查询接口 =====
    QUERY_MAX_ROWS = _get_int('ANALYSIS_QUERY_MAX_ROWS', 500)
