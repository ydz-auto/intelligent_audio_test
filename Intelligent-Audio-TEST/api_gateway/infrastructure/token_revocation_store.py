# -*- coding: utf-8 -*-
"""JWT 吊销 + OAuth state 一次性消费存储（SEC-01/02/03）。

存储选型（最小可行）：
- 网关容器 compose 显式注入 ``REDIS_URL``（多副本/重启后被吊销令牌仍不可用）；
  未显式设置 ``REDIS_URL``（如单测/进程内）使用进程内存储，避免单测污染共享 Redis。
- Redis 暂不可用时降级进程内存储（本地仍生效，记限频告警）。
- key 带 ``iat:auth:`` 前缀；OAuth state 消费用 SET NX EX 保证一次性。
"""
from __future__ import annotations

import hashlib
import logging
import os
import threading
import time

logger = logging.getLogger(__name__)

_KEY_PREFIX = 'iat:auth:'
_BLACKLIST_PREFIX = _KEY_PREFIX + 'jwt:bl:'
_USER_REVOKED_PREFIX = _KEY_PREFIX + 'jwt:revoke_before:'
_STATE_USED_PREFIX = _KEY_PREFIX + 'oauth:state_used:'

_lock = threading.Lock()
_memory_blacklist: dict[str, float] = {}
_memory_user_revoked: dict[str, tuple[int, float]] = {}
_memory_state_used: dict[str, float] = {}
_next_cleanup = 0.0

_redis_client = None
_redis_checked_at = 0.0
_REDIS_RETRY_SECONDS = 30.0


def _cleanup_memory(now: float) -> None:
    global _next_cleanup
    if now < _next_cleanup:
        return
    _next_cleanup = now + 60.0
    for store in (_memory_blacklist, _memory_state_used):
        for key, exp in list(store.items()):
            if exp <= now:
                store.pop(key, None)
    for key, (_ns, exp) in list(_memory_user_revoked.items()):
        if exp <= now:
            _memory_user_revoked.pop(key, None)


def _redis():
    """返回 Redis 客户端；仅在显式配置 ``REDIS_URL`` 时启用。失败后 30s 再试。"""
    global _redis_client, _redis_checked_at
    url = (os.environ.get('REDIS_URL') or '').strip()
    if not url:
        return None
    now = time.monotonic()
    if _redis_client is not None:
        return _redis_client
    if _redis_checked_at and (now - _redis_checked_at) < _REDIS_RETRY_SECONDS:
        return None
    _redis_checked_at = now
    try:
        import redis
        client = redis.from_url(
            url, socket_connect_timeout=0.5, socket_timeout=0.5,
            decode_responses=True)
        client.ping()
        _redis_client = client
        return client
    except Exception as exc:  # noqa: BLE001
        logger.warning('吊销/状态存储 Redis 不可用，降级进程内存储: %s', exc)
        return None


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode('utf-8', errors='replace')).hexdigest()


# ---------- JWT 黑名单（登出吊销单个 token） ----------

def blacklist_token(token: str, ttl_seconds: int) -> None:
    ttl = max(1, int(ttl_seconds))
    token_hash = _sha256(token)
    now = time.time()
    with _lock:
        _cleanup_memory(now)
        _memory_blacklist[token_hash] = now + ttl
    client = _redis()
    if client is not None:
        try:
            client.setex(_BLACKLIST_PREFIX + token_hash, ttl, '1')
        except Exception as exc:  # noqa: BLE001
            logger.warning('写入 JWT 黑名单 Redis 失败（进程内已生效）: %s', exc)


def is_token_blacklisted(token: str) -> bool:
    token_hash = _sha256(token)
    now = time.time()
    with _lock:
        exp = _memory_blacklist.get(token_hash)
        if exp is not None:
            if exp > now:
                return True
            _memory_blacklist.pop(token_hash, None)
    client = _redis()
    if client is not None:
        try:
            if client.get(_BLACKLIST_PREFIX + token_hash):
                return True
        except Exception as exc:  # noqa: BLE001
            logger.debug('查询 JWT 黑名单 Redis 失败: %s', exc)
    return False


# ---------- 用户级吊销（改密使全部旧会话失效） ----------

def revoke_user_tokens(user_id: int, ttl_seconds: int) -> None:
    if not user_id:
        return
    ttl = max(1, int(ttl_seconds))
    revoked_before_ns = time.time_ns()
    now = time.time()
    with _lock:
        _cleanup_memory(now)
        prev = _memory_user_revoked.get(str(user_id))
        if prev is not None and prev[0] >= revoked_before_ns:
            revoked_before_ns = prev[0]
        _memory_user_revoked[str(user_id)] = (revoked_before_ns, now + ttl)
    client = _redis()
    if client is not None:
        key = _USER_REVOKED_PREFIX + str(user_id)
        try:
            existing = client.get(key)
            if existing and int(existing) > revoked_before_ns:
                revoked_before_ns = int(existing)
            client.setex(key, ttl, str(revoked_before_ns))
        except Exception as exc:  # noqa: BLE001
            logger.warning('写入用户级吊销 Redis 失败（进程内已生效）: %s', exc)


def get_user_revoked_before_ns(user_id: int) -> int:
    if not user_id:
        return 0
    key = str(user_id)
    now = time.time()
    result = 0
    with _lock:
        item = _memory_user_revoked.get(key)
        if item is not None:
            if item[1] > now:
                result = int(item[0])
            else:
                _memory_user_revoked.pop(key, None)
    client = _redis()
    if client is not None:
        try:
            value = client.get(_USER_REVOKED_PREFIX + key)
            if value:
                result = max(result, int(value))
        except Exception as exc:  # noqa: BLE001
            logger.debug('查询用户级吊销 Redis 失败: %s', exc)
    return result


def is_user_token_revoked(user_id, issued_ns) -> bool:
    """token 签发时间早于该用户最近一次改密时间 → 已失效。"""
    revoked_before = get_user_revoked_before_ns(int(user_id or 0))
    if not revoked_before:
        return False
    if issued_ns is None:
        # 改密前签发的旧格式令牌（无 issued_ns）：一律按失效处理
        return True
    try:
        return int(issued_ns) < revoked_before
    except (TypeError, ValueError):
        return True


# ---------- OAuth state 一次性消费 ----------

def consume_oauth_state(state: str, ttl_seconds: int) -> bool:
    """原子消费 state；首次返回 True，重放返回 False。"""
    ttl = max(1, int(ttl_seconds))
    state_hash = _sha256(state)
    now = time.time()
    redis_said_used = False
    client = _redis()
    if client is not None:
        try:
            ok = client.set(
                _STATE_USED_PREFIX + state_hash, '1', nx=True, ex=ttl)
            redis_said_used = not bool(ok)
        except Exception as exc:  # noqa: BLE001
            logger.warning('OAuth state Redis 消费失败（进程内兜底）: %s', exc)
    with _lock:
        _cleanup_memory(now)
        exp = _memory_state_used.get(state_hash)
        if exp is not None and exp > now:
            return False
        if redis_said_used:
            return False
        _memory_state_used[state_hash] = now + ttl
    return True
