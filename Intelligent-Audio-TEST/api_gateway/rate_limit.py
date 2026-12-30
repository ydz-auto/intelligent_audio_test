# -*- coding: utf-8 -*-
"""网关通用接口限流中间件（令牌桶）。

背景（qa-perf 性能/韧性基线）：
    60 并发 × 15s 突发在只读接口上全 200、无 429，吞吐饱和后只能靠客户端
    超时兜底；慢请求会占满网关线程池与下游 gRPC 工作线程，缺少显式背压。

策略：
    - 网关进程内令牌桶（纯内存，多进程/多副本部署时**每个进程/副本独立计数**，
      不是全局共享额度；如需全局限流需换 Redis 等共享存储后端，当前未实现）；
    - 双层桶：身份桶（Bearer token 哈希；匿名/无 token 回退客户端 IP）+ 客户端
      IP 桶（防同一来源用多个 token 绕过）；
    - 按接口分组可配置规则（方法 + 路径前缀 → rate/burst），默认统一阈值；
    - 超限返回 JSON 429 + ``Retry-After``（秒）+ ``X-RateLimit-*`` 头；
    - 配置全部走环境变量（见 api_gateway/config/config.py 的 RATE_LIMIT_*）：
      ``RATE_LIMIT_ENABLED=false`` 可整开关关闭（压测/排障），
      ``RATE_LIMIT_EXEMPT_PREFIXES`` 豁免路径（健康检查/公开登录入口等）。
      **注意：自定义 RATE_LIMIT_EXEMPT_PREFIXES（逗号分隔）会整体替换默认豁免
      集而非追加**；若只想新增一条豁免，请把完整列表一并写上（默认集合见
      ``DEFAULT_EXEMPT_PREFIXES`` / Config.RATE_LIMIT_EXEMPT_PREFIXES）；
    - 尊重系统选项 ``security.rate_limit``（缺省 True，库内显式关闭即整体
      放行；短 TTL 缓存避免每请求查库）；
    - 与登录失败限流的分工：本中间件默认豁免 ``/api/v1/auth/login`` 等认证
      入口，登录失败锁定/限流仍由认证链路（安全分支）独立实现，二者不双重
      计数；如需统一出口，可将本模块的 ``TokenBucketLimiter`` 作为共享存储
      复用（pending_depends 直接在 AuthMiddleware 里调用同一 limiter 实例）。

实现为纯内存 + 小锁，单次检查微秒级；``_buckets`` 有键数上限防止 token
洪水导致内存无界增长。
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import threading
import time
from typing import Dict, Iterable, List, Optional, Tuple

from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

logger = logging.getLogger(__name__)

# 默认豁免路径：健康检查、文档、认证入口（登录失败限流由安全分支独立处理）
DEFAULT_EXEMPT_PREFIXES = (
    '/health',
    '/docs',
    '/openapi.json',
    '/redoc',
    '/socket.io',
    '/api/v1/auth/login',
    '/api/v1/auth/register',
    '/api/v1/auth/refresh',
    '/api/v1/auth/encryption-key',
    '/api/v1/auth/mode',
    '/api/v1/auth/callback',
    '/api/v1/sse',
)

# 默认按接口分组规则：(method, 路径前缀, rate req/s, burst)。空 = 统一默认阈值。
DEFAULT_RULES: Tuple[Tuple[str, str, float, int], ...] = ()


def _parse_bool(value, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ('1', 'true', 'yes', 'on')


def _parse_rules(raw: Optional[str]) -> List[Tuple[str, str, float, int]]:
    """解析 RATE_LIMIT_RULES（JSON 数组：[{method,prefix,rate,burst}]）。"""
    if not raw or not str(raw).strip():
        return []
    try:
        items = json.loads(raw)
    except (TypeError, ValueError):
        logger.warning('RATE_LIMIT_RULES 不是合法 JSON，忽略自定义规则')
        return []
    if not isinstance(items, list):
        logger.warning('RATE_LIMIT_RULES 应为数组，忽略自定义规则')
        return []
    rules = []
    for item in items:
        if not isinstance(item, dict):
            continue
        prefix = str(item.get('prefix') or '').strip()
        if not prefix.startswith('/'):
            continue
        try:
            rate = float(item.get('rate', 0) or 0)
            burst = int(item.get('burst', 0) or 0)
        except (TypeError, ValueError):
            continue
        if rate <= 0 or burst <= 0:
            continue
        method = str(item.get('method') or '').upper()
        rules.append((method, prefix, rate, burst))
    # 前缀越长越优先（更具体规则先匹配）
    rules.sort(key=lambda r: len(r[1]), reverse=True)
    return rules


def _match_prefix(path: str, prefix: str) -> bool:
    if not prefix:
        return False
    if path == prefix:
        return True
    base = prefix.rstrip('/')
    return path == base or path.startswith(base + '/')


class TokenBucketLimiter:
    """线程安全的进程内令牌桶集合（双层桶共用）。"""

    def __init__(self, max_keys: int = 20000):
        self._lock = threading.Lock()
        self._buckets: Dict[str, Tuple[float, float]] = {}
        self._max_keys = max(100, int(max_keys or 20000))

    def check_many(
        self,
        specs: Iterable[Tuple[str, float, int]],
        now: Optional[float] = None,
    ) -> Tuple[bool, float, int, int]:
        """原子检查并消费多个桶。

        Args:
            specs: [(key, rate_per_sec, burst), ...]；按序检查，全部允许才消费。

        Returns:
            (allowed, retry_after_seconds, limit_burst, remaining)；
            任一桶不足时返回该桶的等待信息，且所有桶都不扣减（避免误伤）。
        """
        now = time.monotonic() if now is None else now
        items = []
        for key, rate, burst in specs:
            rate = max(float(rate), 0.001)
            burst = max(int(burst), 1)
            items.append((key, rate, burst))
        with self._lock:
            computed = []          # (key, 补充后的 tokens, burst)
            denied = None          # (retry_after, burst, remaining_tokens)
            for key, rate, burst in items:
                entry = self._buckets.get(key)
                if entry is None:
                    tokens = float(burst)
                else:
                    tokens = min(float(burst),
                                 entry[0] + (now - entry[1]) * rate)
                computed.append((key, tokens, burst))
                if tokens < 1.0:
                    retry_after = (1.0 - tokens) / rate
                    if denied is None or retry_after > denied[0]:
                        denied = (retry_after, burst, int(tokens))
            if denied is not None:
                # 任一桶不足：所有桶都不扣减，仅刷新补充后的 token 状态
                for key, tokens, _burst in computed:
                    self._buckets[key] = (tokens, now)
                self._evict_if_needed_locked()
                retry_after, burst, remaining = denied
                return False, retry_after, burst, max(remaining, 0)
            last_burst = 1
            last_remaining = 0
            for key, tokens, burst in computed:
                remaining = tokens - 1.0
                self._buckets[key] = (remaining, now)
                last_burst = burst
                last_remaining = int(remaining)
            self._evict_if_needed_locked()
            return True, 0.0, last_burst, last_remaining

    def _evict_if_needed_locked(self) -> None:
        if len(self._buckets) <= self._max_keys:
            return
        overflow = len(self._buckets) - self._max_keys
        oldest = sorted(self._buckets, key=lambda k: self._buckets[k][1])[:overflow]
        for key in oldest:
            self._buckets.pop(key, None)

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


def _read_security_rate_limit_option() -> bool:
    """读取系统选项 security.rate_limit（缺省 True；异常回退默认值）。"""
    try:
        from api_gateway.domain.entities.system_option import (
            SYSTEM_OPTION_DEFAULTS,
        )
        from api_gateway.infrastructure.models.system_option_model import (
            SystemOption,
        )
        from shared.models.database import create_db_session
    except Exception:
        return True
    session = None
    try:
        session = create_db_session()
        row = (session.query(SystemOption)
               .filter_by(key='security.rate_limit').one_or_none())
        if row is None:
            return bool(SYSTEM_OPTION_DEFAULTS.get('security.rate_limit', True))
        return _parse_bool(row.value, True)
    except Exception:
        # 库未初始化 / 单元测试用内存 SQLite 等：回退领域默认（开启）
        return True
    finally:
        if session is not None:
            try:
                session.close()
            except Exception:
                pass


class RateLimitMiddleware(BaseHTTPMiddleware):
    """网关限流中间件（挂在中间件最外层，尽早拒绝超限请求）。"""

    def __init__(
        self,
        app,
        *,
        enabled: Optional[bool] = None,
        default_rate: Optional[float] = None,
        default_burst: Optional[int] = None,
        ip_rate: Optional[float] = None,
        ip_burst: Optional[int] = None,
        exempt_prefixes: Optional[Iterable[str]] = None,
        rules: Optional[Iterable[Tuple[str, str, float, int]]] = None,
        trust_forwarded_for: Optional[bool] = None,
        honor_system_option: Optional[bool] = None,
        system_option_ttl: Optional[float] = None,
    ):
        super().__init__(app)
        from api_gateway.config.config import Config
        if enabled is not None:
            self.enabled = bool(enabled)
        elif os.environ.get('RATE_LIMIT_ENABLED') is not None:
            self.enabled = _parse_bool(os.environ.get('RATE_LIMIT_ENABLED'), True)
        else:
            self.enabled = bool(getattr(Config, 'RATE_LIMIT_ENABLED', True))
        self.default_rate = float(
            default_rate if default_rate is not None
            else getattr(Config, 'RATE_LIMIT_DEFAULT_RATE', 50.0))
        self.default_burst = int(
            default_burst if default_burst is not None
            else getattr(Config, 'RATE_LIMIT_DEFAULT_BURST', 100))
        self.ip_rate = float(
            ip_rate if ip_rate is not None
            else getattr(Config, 'RATE_LIMIT_IP_RATE', 150.0))
        self.ip_burst = int(
            ip_burst if ip_burst is not None
            else getattr(Config, 'RATE_LIMIT_IP_BURST', 300))
        if exempt_prefixes is None:
            env_exempt = os.environ.get('RATE_LIMIT_EXEMPT_PREFIXES')
            if env_exempt is not None and env_exempt.strip():
                exempt_prefixes = [p.strip() for p in env_exempt.split(',')
                                   if p.strip()]
            else:
                exempt_prefixes = getattr(
                    Config, 'RATE_LIMIT_EXEMPT_PREFIXES',
                    DEFAULT_EXEMPT_PREFIXES)
        self.exempt_prefixes = tuple(exempt_prefixes or ())
        if rules is None:
            env_rules = os.environ.get('RATE_LIMIT_RULES')
            rules = (_parse_rules(env_rules) if env_rules is not None
                     else getattr(Config, 'RATE_LIMIT_RULES', ()))
        self.rules = tuple(rules or ())
        self.trust_forwarded_for = (
            _parse_bool(os.environ.get('RATE_LIMIT_TRUST_FORWARDED_FOR'), False)
            if trust_forwarded_for is None
            else bool(trust_forwarded_for))
        if trust_forwarded_for is None and hasattr(
                Config, 'RATE_LIMIT_TRUST_FORWARDED_FOR'):
            self.trust_forwarded_for = bool(Config.RATE_LIMIT_TRUST_FORWARDED_FOR)
        self.honor_system_option = (
            _parse_bool(os.environ.get('RATE_LIMIT_HONOR_SYSTEM_OPTION'), True)
            if honor_system_option is None
            else bool(honor_system_option))
        self.system_option_ttl = float(
            system_option_ttl if system_option_ttl is not None
            else getattr(Config, 'RATE_LIMIT_SYSTEM_OPTION_TTL_SECONDS', 10.0))
        self.limiter = TokenBucketLimiter()
        self._option_lock = threading.Lock()
        self._option_cache = {'at': 0.0, 'enabled': True}

    def _is_exempt(self, method: str, path: str) -> bool:
        if method.upper() == 'OPTIONS':
            return True
        return any(_match_prefix(path, prefix) for prefix in self.exempt_prefixes)

    def _client_ip(self, request) -> str:
        if self.trust_forwarded_for:
            forwarded = request.headers.get('x-forwarded-for', '')
            if forwarded:
                return forwarded.split(',')[0].strip() or 'unknown'
        client = getattr(request, 'client', None)
        return (getattr(client, 'host', None) if client else None) or 'unknown'

    def _identity(self, request, ip: str) -> str:
        auth = request.headers.get('authorization', '') or ''
        if auth.startswith('Bearer '):
            token = auth[7:].strip()
            if token:
                digest = hashlib.sha256(token.encode('utf-8', 'ignore')).hexdigest()
                return f'u:{digest[:24]}'
        return f'ip:{ip}'

    def _match_rule(self, method: str, path: str
                    ) -> Optional[Tuple[float, int]]:
        method = method.upper()
        for rule_method, prefix, rate, burst in self.rules:
            if rule_method and rule_method != method:
                continue
            if _match_prefix(path, prefix):
                return rate, burst
        return None

    async def _system_option_enabled(self) -> bool:
        if not self.honor_system_option:
            return True
        now = time.monotonic()
        with self._option_lock:
            if (self._option_cache['at']
                    and now - self._option_cache['at'] < self.system_option_ttl):
                return self._option_cache['enabled']
        value = await run_in_threadpool(_read_security_rate_limit_option)
        with self._option_lock:
            self._option_cache['at'] = now
            self._option_cache['enabled'] = bool(value)
        return bool(value)

    async def dispatch(self, request, call_next):
        if not self.enabled:
            return await call_next(request)
        method = request.method
        path = request.url.path
        if self._is_exempt(method, path):
            return await call_next(request)
        if not await self._system_option_enabled():
            return await call_next(request)

        ip = self._client_ip(request)
        identity = self._identity(request, ip)
        rule = self._match_rule(method, path)
        rate, burst = rule if rule else (self.default_rate, self.default_burst)
        specs = [
            (f'id:{identity}', rate, burst),
            (f'ip:{ip}', self.ip_rate, self.ip_burst),
        ]
        allowed, retry_after, limit_burst, remaining = self.limiter.check_many(specs)
        if not allowed:
            seconds = max(1, int(math.ceil(retry_after)))
            return JSONResponse(
                status_code=429,
                content={
                    'success': False,
                    'code': 429,
                    'detail': '请求过于频繁，请稍后重试',
                    'error': 'rate_limited',
                },
                headers={
                    'Retry-After': str(seconds),
                    'X-RateLimit-Limit': str(limit_burst),
                    'X-RateLimit-Remaining': str(max(remaining, 0)),
                    'X-RateLimit-Reset': str(int(time.time()) + seconds),
                },
            )
        return await call_next(request)
