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
      入口（正常频率不拦、不参与失败计数）；登录失败限流由本模块的
      ``LoginFailureLimiter`` 在 ``POST /api/v1/auth/login`` 路由内独立实现：
      按「账号 + 客户端 IP」统计失败次数，窗口内达到阈值即临时锁定并返回
      429 + ``Retry-After``，成功登录清零；配置见 Config.AUTH_LOGIN_FAILURE_*
      （``AUTH_LOGIN_FAILURE_LIMIT_ENABLED=false`` 可关闭）。refresh / OAuth
      回调 / encryption-key / mode 等非失败登录路径不计数、不误伤。
      当前为进程内计数，适用于单副本/本机 dev；多副本 prod 时各副本独立计数，
      后续可切换 Redis/共享存储实现跨副本统一计数。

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
from starlette.requests import Request
from starlette.responses import JSONResponse

logger = logging.getLogger(__name__)

# 默认豁免路径：健康检查、文档、认证入口（登录失败由 LoginFailureLimiter 独立计数）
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


class LoginFailureLimiter:
    """登录失败计数 + 临时锁定（按「账号 + 客户端 IP」维度，进程内线程安全）。

    语义：
    - 仅统计失败尝试（密码错误/账号禁用/加密载荷无效等），正常请求不预扣；
    - 同一 key 在 ``window_seconds`` 滑动窗口内累计失败达到 ``max_attempts``
      次后锁定 ``lockout_seconds``；窗口过期自动重新计数；
    - 第 ``max_attempts`` 次失败仍返回原认证失败响应（401/403，本次完成计数并
      写入锁定截止时间），第 ``max_attempts + 1`` 次请求起由 ``check`` 拦截并返回
      429 + ``Retry-After``；
    - 锁定期间 ``check`` 返回 (False, retry_after_seconds)，路由层回 429 +
      ``Retry-After``；成功后调用 ``clear(key)`` 清零；
    - 当前为进程内计数，适用于单副本/本机 dev；多副本 prod 时各副本独立计数，
      后续可切换 Redis/共享存储实现跨副本统一计数（与 TokenBucketLimiter 同口径）。
    """

    def __init__(
        self,
        max_attempts: int = 5,
        window_seconds: float = 60.0,
        lockout_seconds: float = 60.0,
        max_keys: int = 20000,
    ):
        self.max_attempts = max(1, int(max_attempts))
        self.window_seconds = max(1.0, float(window_seconds))
        self.lockout_seconds = max(1.0, float(lockout_seconds))
        self._max_keys = max(100, int(max_keys or 20000))
        self._lock = threading.Lock()
        # key -> (window_start, failures, locked_until)
        self._records: Dict[str, Tuple[float, int, float]] = {}

    def check(self, key: str, now: Optional[float] = None) -> Tuple[bool, int]:
        """检查 key 是否处于锁定态，返回 (allowed, retry_after_seconds)。"""
        now = time.monotonic() if now is None else now
        with self._lock:
            rec = self._records.get(key)
            if rec is None:
                return True, 0
            window_start, failures, locked_until = rec
            if locked_until > now:
                return False, max(1, int(math.ceil(locked_until - now)))
            if locked_until or now - window_start >= self.window_seconds:
                # 锁定期已过或统计窗口过期：记录作废
                self._records.pop(key, None)
            return True, 0

    def record_failure(self, key: str, now: Optional[float] = None) -> Tuple[bool, int]:
        """记录一次失败，返回 (locked, retry_after_seconds)。

        达到阈值时写入锁定截止时间；调用方通常继续返回原认证失败响应，
        下一次请求起由 ``check`` 拦截为 429。
        """
        now = time.monotonic() if now is None else now
        with self._lock:
            rec = self._records.get(key)
            if rec is not None and rec[2] > now:
                return True, max(1, int(math.ceil(rec[2] - now)))
            if rec is not None and not rec[2] and now - rec[0] < self.window_seconds:
                window_start, failures = rec[0], rec[1]
            else:
                window_start, failures = now, 0
            failures += 1
            locked_until = 0.0
            if failures >= self.max_attempts:
                locked_until = now + self.lockout_seconds
            self._records[key] = (window_start, failures, locked_until)
            self._evict_if_needed_locked()
            if locked_until > now:
                return True, max(1, int(math.ceil(locked_until - now)))
            return False, 0

    def clear(self, key: str) -> None:
        """清除 key 的失败记录（成功登录清零）。"""
        with self._lock:
            self._records.pop(key, None)

    def _evict_if_needed_locked(self) -> None:
        if len(self._records) <= self._max_keys:
            return
        overflow = len(self._records) - self._max_keys
        oldest = sorted(
            self._records,
            key=lambda k: max(self._records[k][0], self._records[k][2]),
        )[:overflow]
        for key in oldest:
            self._records.pop(key, None)

    def reset(self) -> None:
        with self._lock:
            self._records.clear()


def client_ip_from_request(request, trust_forwarded_for: Optional[bool] = None) -> str:
    """解析请求客户端 IP：反代场景取 X-Forwarded-For **最右侧**（最近可信跳），
    否则取连接地址。

    trust_forwarded_for=true 时不能取首跳：客户端可自带 X-Forwarded-For 伪造首跳
    绕过限流。约定可信反代（如 docker/nginx-frontend.conf）以
    ``proxy_set_header X-Forwarded-For $remote_addr`` 覆盖客户端值，只把真实
    客户端 IP 写给网关；若前面还有可信 L7 代理链，需由最近一跳追加/覆盖，
    网关始终取最右条目。
    """
    if trust_forwarded_for is None:
        from api_gateway.config.config import Config
        trust_forwarded_for = bool(
            getattr(Config, 'RATE_LIMIT_TRUST_FORWARDED_FOR', False))
    if trust_forwarded_for:
        headers = getattr(request, 'headers', None)
        forwarded = headers.get('x-forwarded-for', '') if headers else ''
        if forwarded:
            parts = [p.strip() for p in forwarded.split(',') if p.strip()]
            if parts:
                return parts[-1]
    client = getattr(request, 'client', None)
    return (getattr(client, 'host', None) if client else None) or 'unknown'


def login_failure_key(username: str, request,
                      canonical_account: Optional[str] = None) -> str:
    """登录失败限流 key：账号 + 客户端 IP（不同账号/IP 互不影响）。

    canonical_account 为解析后的规范账号标识（如 ``uid:42``，见
    AuthService.resolve_login_account_identifier）；提供时以它作为账号维度，
    使同一账号的用户名/邮箱/工号别名共享计数；解析不到时回退 lower(identifier)。
    """
    account = (canonical_account or '').strip()
    if not account:
        account = (username or '').strip().lower() or '-'
    return f'login:{account}:{client_ip_from_request(request)}'


# 登录标识（lower）→ 规范账号（uid:<id>）缓存：失败时解析一次，后续同标识
# 请求无需重复 gRPC 查询即可按规范账号预检锁定态；TTL 覆盖默认窗口/锁定时长。
_LOGIN_ACCOUNT_KEY_CACHE_TTL_SECONDS = 300.0
_login_account_key_cache: Dict[str, Tuple[str, float]] = {}
_login_account_key_cache_lock = threading.Lock()


def remember_login_account_key(identifier: str, canonical_account: str,
                               now: Optional[float] = None) -> None:
    """缓存登录标识 → 规范账号映射（空值忽略）。"""
    ident = (identifier or '').strip().lower()
    canonical = (canonical_account or '').strip()
    if not ident or not canonical:
        return
    now = time.monotonic() if now is None else now
    with _login_account_key_cache_lock:
        if len(_login_account_key_cache) >= 20000:
            oldest = sorted(
                _login_account_key_cache,
                key=lambda k: _login_account_key_cache[k][1])[:1000]
            for key in oldest:
                _login_account_key_cache.pop(key, None)
        _login_account_key_cache[ident] = (canonical, now)


def lookup_login_account_key(identifier: str,
                             now: Optional[float] = None) -> Optional[str]:
    """查询登录标识的规范账号缓存（过期/未命中返回 None）。"""
    ident = (identifier or '').strip().lower()
    if not ident:
        return None
    now = time.monotonic() if now is None else now
    with _login_account_key_cache_lock:
        entry = _login_account_key_cache.get(ident)
        if entry is None:
            return None
        canonical, at = entry
        if now - at >= _LOGIN_ACCOUNT_KEY_CACHE_TTL_SECONDS:
            _login_account_key_cache.pop(ident, None)
            return None
        return canonical


_login_failure_limiter: Optional[LoginFailureLimiter] = None
_login_failure_limiter_lock = threading.Lock()


def get_login_failure_limiter() -> LoginFailureLimiter:
    """按当前 Config 阈值返回登录失败限流器单例（阈值变更时重建）。"""
    from api_gateway.config.config import Config
    max_attempts = max(1, int(getattr(
        Config, 'AUTH_LOGIN_FAILURE_MAX_ATTEMPTS', 5)))
    window = max(1.0, float(getattr(
        Config, 'AUTH_LOGIN_FAILURE_WINDOW_SECONDS', 60.0)))
    lockout = max(1.0, float(getattr(
        Config, 'AUTH_LOGIN_FAILURE_LOCKOUT_SECONDS', 60.0)))
    global _login_failure_limiter
    with _login_failure_limiter_lock:
        limiter = _login_failure_limiter
        if limiter is None or (
                limiter.max_attempts, limiter.window_seconds,
                limiter.lockout_seconds) != (max_attempts, window, lockout):
            limiter = LoginFailureLimiter(
                max_attempts=max_attempts,
                window_seconds=window,
                lockout_seconds=lockout,
            )
            _login_failure_limiter = limiter
        return limiter


def reset_login_failure_limiter() -> None:
    """清空登录失败限流状态与账号别名缓存（测试/运维用）。"""
    global _login_failure_limiter
    with _login_failure_limiter_lock:
        if _login_failure_limiter is not None:
            _login_failure_limiter.reset()
    with _login_account_key_cache_lock:
        _login_account_key_cache.clear()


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


class RateLimitMiddleware:
    """网关限流中间件（挂在中间件最外层，尽早拒绝超限请求）。

    纯 ASGI 实现（非 BaseHTTPMiddleware）：超限请求直接返回 429，正常请求
    直接透传，不引入额外 anyio 任务组 / memory stream 封装。
    """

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
        self.app = app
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
        return client_ip_from_request(request, self.trust_forwarded_for)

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

    async def __call__(self, scope, receive, send):
        if scope.get('type') != 'http' or not self.enabled:
            await self.app(scope, receive, send)
            return
        method = scope.get('method', 'GET')
        path = scope.get('path', '')
        if self._is_exempt(method, path):
            await self.app(scope, receive, send)
            return
        if not await self._system_option_enabled():
            await self.app(scope, receive, send)
            return

        request = Request(scope)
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
            response = JSONResponse(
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
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)
