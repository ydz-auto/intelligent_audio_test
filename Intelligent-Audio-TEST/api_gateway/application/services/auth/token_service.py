"""
JWT 签发与校验服务

使用 PyJWT (jwt) 库，HS256 对称加密。
payload 包含 user_id / username / role_id / permissions 以及：
- issued_ns：签发纳秒时间戳（SEC-02：改密后按用户级吊销时间比较）；
- session_exp：会话最长有效期（SEC-02：refresh 不得无限续期）。

SEC-01/02：verify 额外校验登出黑名单与用户级吊销（见
api_gateway.infrastructure.token_revocation_store）。
"""
import time
from datetime import datetime, timedelta, timezone

import jwt

from api_gateway.config.config import Config


class TokenRevokedError(jwt.PyJWTError):
    """令牌已吊销/会话过期（调用方按 401 处理）。"""


class TokenService:
    """JWT 签发与校验"""

    SECRET = Config.JWT_SECRET
    ALGORITHM = Config.JWT_ALGORITHM
    EXPIRE_HOURS = Config.JWT_EXPIRE_HOURS

    @staticmethod
    def _refresh_max_hours() -> float:
        return float(getattr(Config, 'JWT_REFRESH_MAX_HOURS', 168))

    @staticmethod
    def create_token(user_id: int, username: str, role_id: int,
                     permissions: list[str],
                     session_exp: int = None,
                     expires_at: int = None) -> str:
        """签发 JWT"""
        now = datetime.now(timezone.utc)
        now_ts = int(time.time())
        if session_exp is None:
            session_exp = now_ts + int(
                TokenService._refresh_max_hours() * 3600)
        if expires_at is None:
            expires_at = now_ts + int(
                TokenService.EXPIRE_HOURS * 3600)
        expires_at = min(int(expires_at), int(session_exp))
        payload = {
            'user_id': user_id,
            'username': username,
            'role_id': role_id,
            'permissions': permissions,
            'issued_ns': time.time_ns(),
            'session_exp': int(session_exp),
            'iat': now,
            'exp': datetime.fromtimestamp(expires_at, tz=timezone.utc),
        }
        return jwt.encode(payload, TokenService.SECRET,
                          algorithm=TokenService.ALGORITHM)

    @staticmethod
    def verify(token: str) -> dict:
        """校验 JWT（签名/时效/吊销），返回 payload；失败抛 jwt.PyJWTError 子类"""
        payload = jwt.decode(token, TokenService.SECRET,
                             algorithms=[TokenService.ALGORITHM])
        from api_gateway.infrastructure import token_revocation_store as store
        if store.is_token_blacklisted(token):
            raise TokenRevokedError('令牌已登出失效')
        if store.is_user_token_revoked(
                payload.get('user_id'), payload.get('issued_ns')):
            raise TokenRevokedError('令牌已因密码变更失效')
        return payload

    @staticmethod
    def refresh(token: str) -> str:
        """刷新 token（重新签发；权限按当前生效值重算，不再复制旧快照）。

        JWT 里的 permissions 是登录时的快照——原实现整份复制会让续期后的
        token 继续携带旧权限。这里经权限实时化缓存（短 TTL）取当前权限，
        取不到时回落旧快照，保证续期不放大也不丢失既有权限。

        SEC-02：续期不得无限延长会话——沿用原 token 的 session_exp 上限，
        到达上限后拒绝续期；已登出/改密的 token 在 verify 阶段即被拒绝。
        """
        payload = TokenService.verify(token)
        now_ts = int(time.time())
        session_exp = payload.get('session_exp')
        if session_exp is None:
            # 兼容旧 token：以其签发时间 + 会话上限作为天花板
            iat = payload.get('iat')
            try:
                base_ts = int(iat)
            except (TypeError, ValueError):
                base_ts = now_ts
            session_exp = base_ts + int(
                TokenService._refresh_max_hours() * 3600)
        session_exp = int(session_exp)
        if now_ts >= session_exp:
            raise TokenRevokedError('会话已超过最长有效期，请重新登录')
        permissions = list(payload.get('permissions') or [])
        try:
            from api_gateway.infrastructure.permission_cache import resolve_permissions
            permissions = resolve_permissions(
                int(payload['user_id']), permissions)
        except Exception:  # 权限服务不可用不阻断续期
            pass
        new_expires_at = min(
            now_ts + int(TokenService.EXPIRE_HOURS * 3600), session_exp)
        return TokenService.create_token(
            user_id=payload['user_id'],
            username=payload['username'],
            role_id=payload['role_id'],
            permissions=permissions,
            session_exp=session_exp,
            expires_at=new_expires_at,
        )

    @staticmethod
    def revoke(token: str) -> None:
        """登出吊销：把 token 加入黑名单直到其自然过期（SEC-01）。"""
        if not token:
            return
        try:
            payload = jwt.decode(token, TokenService.SECRET,
                                 algorithms=[TokenService.ALGORITHM])
        except jwt.PyJWTError:
            return
        exp = payload.get('exp')
        try:
            ttl = int(exp) - int(time.time()) if exp is not None else 0
        except (TypeError, ValueError):
            ttl = 0
        if ttl <= 0:
            ttl = int(TokenService.EXPIRE_HOURS * 3600)
        from api_gateway.infrastructure import token_revocation_store as store
        store.blacklist_token(token, ttl)

    @staticmethod
    def revoke_user_tokens(user_id: int) -> None:
        """用户级吊销：改动凭证后使该用户所有已签发 token 失效（SEC-02）。"""
        if not user_id:
            return
        ttl = int(max(TokenService._refresh_max_hours(),
                      float(TokenService.EXPIRE_HOURS)) * 3600) + 3600
        from api_gateway.infrastructure import token_revocation_store as store
        store.revoke_user_tokens(int(user_id), ttl)
