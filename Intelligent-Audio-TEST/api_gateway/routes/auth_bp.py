"""
认证路由 — interfaces 层

对齐 DDD 重构方案第八章「auth_bp 路由」。
登录/回调/登出/刷新/获取当前用户信息/登录密码加密公钥（INT-147）。
"""
import logging
import time

from fastapi import APIRouter, Request, Form, Query
from fastapi.responses import RedirectResponse, JSONResponse

from api_gateway.application.services.auth.auth_service import AuthService
from api_gateway.config.config import Config
from api_gateway.routes._response import to_response

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get('/login/encryption-key')
def encryption_key():
    """登录密码加密公钥下发（INT-147 对齐旧库 GET /auth/encryption-key）。

    挂 /login 前缀下以复用 AuthMiddleware 登录白名单（登录/注册前无
    token，须免认证可达）。加密开关关闭时返回 {enabled: false}，前端
    回退明文提交。
    """
    return _encryption_key_payload()


@router.get('/encryption-key')
def encryption_key_alias():
    """旧库路径别名 GET /auth/encryption-key（INT-179）。

    对齐旧库公开端点路径：白名单含 /api/v1/auth/encryption-key，与
    /login/encryption-key 同源同响应，旧脚本/人工联调不因路径断代 401。
    """
    return _encryption_key_payload()


def _encryption_key_payload():
    from api_gateway.application.services.auth.password_encryption import (
        PasswordEncryptionService,
    )
    if not Config.AUTH_PASSWORD_ENCRYPTION_ENABLED:
        return to_response({'enabled': False})
    try:
        public_key_pem, kid = PasswordEncryptionService.get_public_key_info(
            Config.AUTH_RSA_KEY_PATH)
    except Exception:  # noqa: BLE001 — 密钥不可用收敛为 500，固定文案不暴露细节
        logger.warning('登录加密公钥加载失败', exc_info=True)
        return JSONResponse(status_code=500,
                            content={'detail': '登录加密公钥不可用'})
    payload = {'enabled': True, 'kid': kid, 'public_key': public_key_pem}
    # INT-245：降级公钥一并下发——前端非安全上下文（http+IP）WebCrypto
    # 不可用时走 jsencrypt PKCS1v15 + 降级 kid。加载失败仅缺降级能力
    # （主路径不受影响），不阻塞安全上下文登录。
    try:
        fb_pem, fb_kid = (
            PasswordEncryptionService.get_fallback_public_key_info(
                Config.AUTH_RSA_FALLBACK_KEY_PATH))
        payload['fallback'] = {'kid': fb_kid, 'public_key': fb_pem}
    except Exception:  # noqa: BLE001
        logger.warning('登录加密降级公钥加载失败', exc_info=True)
    return to_response(payload)


@router.get('/mode')
def auth_mode():
    """当前生效认证模式（INT-180 前端启动自检数据源，未认证可读）。

    仅回枚举 mode 值（off|dev|prod），无其他配置项；前端启动时与
    本地 VITE_AUTH_MODE 比对，错位即页面告警——杜绝"后端改 AUTH_MODE、
    前端构建期变量无感知"的静默失配。值取网关自身 AUTH_MODE（认证
    强制点，见 AuthService.get_auth_mode）。
    """
    return to_response({'auth_mode': AuthService.get_auth_mode()})


@router.get('/registration-policy')
def registration_policy():
    """注册策略（公开端点，登录前可读）：是否需要邀请码、首页是否注册后可见。

    仅下发策略布尔口径，绝不返回邀请码本身（auth.invite_code 只在服务端
    POST /auth/register 校验时读取）。
    """
    from api_gateway.application.services.system_option_service import (
        SystemOptionService,
    )
    return to_response({
        'invite_code_required':
            SystemOptionService.is_invite_code_registration_required(),
        'home_require_registration':
            SystemOptionService.is_home_require_registration(),
    })


@router.get('/login')
def login_page():
    """登录入口：dev 重定向到前端登录页，prod 重定向到华为云"""
    entry = AuthService.get_login_entry()
    return RedirectResponse(url=entry)


def _login_guard_keys(request: Request, username: str):
    """登录失败限流 key 组：(原始标识 key, 规范账号 key|None)；配置关闭返回 None。

    规范账号 key 仅在别名缓存命中时返回，用于验密前预检跨别名锁定；
    未命中时失败路径会解析一次并写入缓存。
    """
    if not bool(getattr(Config, 'AUTH_LOGIN_FAILURE_LIMIT_ENABLED', True)):
        return None
    from api_gateway.rate_limit import (
        login_failure_key, lookup_login_account_key,
    )
    raw_key = login_failure_key(username, request)
    cached = lookup_login_account_key(username)
    canonical_key = (login_failure_key(username, request, cached)
                     if cached else None)
    return raw_key, canonical_key


def _record_login_failure(limiter, request, username, raw_key, *,
                          resolve_canonical: bool):
    """记录一次登录失败；返回 (already_locked, retry_after_seconds)。

    - 账号维度优先按规范账号（``uid:<id>``）归并：用户名/邮箱/工号别名共享计数；
      缓存未命中且 resolve_canonical=True 时才调 auth_service 解析（仅失败路径，
      不给成功登录增加 gRPC 开销）；解析不到回落 lower(identifier)。
    - 规范账号已处于锁定态时返回 (True, retry_after)，调用方回 429；
      否则记录本次失败（第 N 次仍回原 401/403，第 N+1 次起 429）。
    """
    from api_gateway.rate_limit import (
        login_failure_key, lookup_login_account_key,
        remember_login_account_key,
    )
    canonical = lookup_login_account_key(username)
    if resolve_canonical and not canonical:
        canonical = AuthService.resolve_login_account_identifier(username)
        if canonical:
            remember_login_account_key(username, canonical)
    key = login_failure_key(username, request, canonical) if canonical else raw_key
    if canonical:
        allowed, retry_after = limiter.check(key)
        if not allowed:
            return True, retry_after
    limiter.record_failure(key)
    return False, 0


def _clear_login_failures(limiter, request, username, result) -> None:
    """成功登录清零：清除原始 key 与规范账号 key，并缓存标识→uid 供后续预检。"""
    from api_gateway.rate_limit import (
        login_failure_key, lookup_login_account_key,
        remember_login_account_key,
    )
    limiter.clear(login_failure_key(username, request))
    canonical = ''
    try:
        uid = ((result or {}).get('user') or {}).get('id')
        if uid:
            canonical = f'uid:{int(uid)}'
    except Exception:
        canonical = ''
    if not canonical:
        canonical = lookup_login_account_key(username) or ''
    if canonical:
        remember_login_account_key(username, canonical)
        limiter.clear(login_failure_key(username, request, canonical))


def _login_locked_response(retry_after, max_attempts: int) -> JSONResponse:
    """登录失败锁定响应：429 + Retry-After + 明确中文文案。"""
    seconds = max(1, int(retry_after))
    return JSONResponse(
        status_code=429,
        content={
            'success': False,
            'code': 429,
            'detail': f'登录失败次数过多，已临时锁定，请 {seconds} 秒后重试',
            'error': 'rate_limited',
        },
        headers={
            'Retry-After': str(seconds),
            'X-RateLimit-Limit': str(max_attempts),
            'X-RateLimit-Remaining': '0',
            'X-RateLimit-Reset': str(int(time.time()) + seconds),
        },
    )


@router.post('/login')
def login_submit(request: Request,
                 username: str = Form(''),
                 password: str = Form(''),
                 password_encrypted: str = Form(''),
                 encryption_key_id: str = Form('')):
    """账号(用户名/邮箱)+密码登录（INT-147：密码 RSA 加密传输 + 邮箱登录）。

    INT-179：请求体双格式兼容——表单编码（application/x-www-form-urlencoded，
    前端契约）与 JSON body 均可（JSON 经 RequestAdapterMiddleware 预解析进
    request.state._json_body 兜底），消除 Content-Type 契约不匹配的 422。

    加密开关开启时仅接受 password_encrypted/encryption_key_id（明文
    password 字段被忽略，对齐旧库无明文回退）。401 保持统一状态码防
    用户名枚举，但以 error code 区分语义（INT-188）：加密载荷无效
    （旧缓存包/明文回退/公钥轮换）回 AUTH_ENCRYPTION_INVALID 并引导
    刷新页面，凭证错误回 AUTH_CREDENTIALS_INVALID。

    登录失败限流：按「账号 + 客户端 IP」统计失败次数（密码错误/禁用/
    加密载荷无效），窗口内达阈值即临时锁定并返回 429 + Retry-After；
    成功登录清零。账号维度优先按规范账号（user_id）归并用户名/邮箱/工号
    别名，解析不到回落 lower(identifier)。第 N 次失败仍回原 401/403，第 N+1
    次请求起 429。阈值与开关见 Config.AUTH_LOGIN_FAILURE_*。
    """
    if not any((username, password, password_encrypted, encryption_key_id)):
        body = getattr(request.state, '_json_body', None)
        if isinstance(body, dict):
            username = str(body.get('username') or '')
            password = str(body.get('password') or '')
            password_encrypted = str(body.get('password_encrypted') or '')
            encryption_key_id = str(body.get('encryption_key_id') or '')
    from api_gateway.utils.error_codes import ErrorCode
    from api_gateway.application.services.auth.password_encryption import (
        PasswordEncryptionError, PasswordEncryptionService,
    )

    # 登录失败限流：锁定期间直接 429（不验密/不触达下游）
    guard = _login_guard_keys(request, username)
    limiter = None
    raw_key = None
    if guard is not None:
        raw_key, canonical_key = guard
        from api_gateway.rate_limit import get_login_failure_limiter
        limiter = get_login_failure_limiter()
        allowed, retry_after = limiter.check(raw_key)
        if not allowed:
            return _login_locked_response(retry_after, limiter.max_attempts)
        if canonical_key:
            allowed, retry_after = limiter.check(canonical_key)
            if not allowed:
                return _login_locked_response(retry_after, limiter.max_attempts)

    if Config.AUTH_PASSWORD_ENCRYPTION_ENABLED:
        try:
            password = PasswordEncryptionService.decrypt_password(
                password_encrypted, encryption_key_id,
                Config.AUTH_RSA_KEY_PATH, Config.AUTH_RSA_FALLBACK_KEY_PATH)
        except PasswordEncryptionError:
            if limiter is not None:
                locked, retry_after = _record_login_failure(
                    limiter, request, username, raw_key,
                    resolve_canonical=False)
                if locked:
                    return _login_locked_response(
                        retry_after, limiter.max_attempts)
            return JSONResponse(
                status_code=401,
                content={'detail': '登录加密校验失败，请刷新页面重试',
                         'code': ErrorCode.AUTH_ENCRYPTION_INVALID},
            )
    try:
        result = AuthService.login_with_password(username, password)
        if limiter is not None:
            _clear_login_failures(limiter, request, username, result)
        return to_response(result)
    except PermissionError as e:
        if limiter is not None:
            locked, retry_after = _record_login_failure(
                limiter, request, username, raw_key, resolve_canonical=True)
            if locked:
                return _login_locked_response(retry_after, limiter.max_attempts)
        return JSONResponse(
            status_code=403,
            content={'detail': str(e)},
        )
    except ValueError as e:
        if limiter is not None:
            locked, retry_after = _record_login_failure(
                limiter, request, username, raw_key, resolve_canonical=True)
            if locked:
                return _login_locked_response(retry_after, limiter.max_attempts)
        return JSONResponse(
            status_code=401,
            content={'detail': str(e),
                     'code': ErrorCode.AUTH_CREDENTIALS_INVALID},
        )


@router.get('/callback')
def callback(code: str = Query(...), state: str = Query('')):
    """OAuth 回调（生产模式：华为云授权码）"""
    try:
        result = AuthService.handle_callback(code, state)
        return to_response(result)
    except PermissionError as e:
        return JSONResponse(
            status_code=403,
            content={'detail': str(e)},
        )
    except Exception as e:
        return JSONResponse(
            status_code=401,
            content={'detail': f'OAuth 回调失败: {e}'},
        )


@router.post('/refresh')
def refresh_token(request: Request):
    """刷新 token"""
    auth_header = request.headers.get('Authorization', '')
    token = auth_header[7:] if auth_header.startswith('Bearer ') else ''
    try:
        result = AuthService.refresh_token(token)
        return to_response(result)
    except Exception as e:
        return JSONResponse(
            status_code=401,
            content={'detail': f'令牌刷新失败: {e}'},
        )


@router.post('/logout')
def logout(request: Request):
    """登出（JWT 无状态，前端清除 token 即可）。

    INT-406：登出落 AUTH_LOGOUT 审计（旁路，失败不阻断）。操作人取
    AuthMiddleware 注入的 request.state（AUTH_MODE=off 时为 dev_user）。
    """
    from api_gateway.application.services.auth.auth_audit import write_auth_audit
    from shared.models.common_enums import AuditEvent
    # SEC-01：登出吊销当前 Bearer JWT（加入黑名单直至自然过期），
    # 旧 access/refresh token 均立即失效。失败不阻断审计与登出响应。
    auth_header = request.headers.get('Authorization', '')
    if auth_header.startswith('Bearer '):
        try:
            from api_gateway.application.services.auth.token_service import (
                TokenService,
            )
            TokenService.revoke(auth_header[7:])
        except Exception:  # noqa: BLE001
            logger.warning('登出吊销令牌失败', exc_info=True)
    write_auth_audit(AuditEvent.AUTH_LOGOUT, 'auth_logout', {
        'operator_id': getattr(request.state, 'user_id', None),
        'operator': getattr(request.state, 'username', '') or '',
    })
    return to_response({'message': '已登出'})


@router.get('/me')
def me(request: Request):
    """获取当前用户信息（INT-792：扩展 email，经 auth_service 实时合并）"""
    return to_response(AuthService.get_current_user_info(request.state))


@router.post('/change-password')
def change_password(request: Request):
    """当前登录用户自助修改密码（INT-794 方案 A）。

    鉴权为「当前登录用户本人」（JWT user_id 注入），非 admin 管他人
    （不走 user:update）。body 复用登录 RSA 公钥体系：
    current_password_encrypted + new_password_encrypted + encryption_key_id
    （加密开关关闭时回退明文 current_password / new_password）。
    原密码错误 → 401 + code:106；新密码长度不足 → 400；
    成功 → 200 + notice 提示清 token 重新登录。
    """
    from api_gateway.application.services.auth.dependencies import require_auth
    require_auth(request)
    from api_gateway.application.services.auth.user_management_service import (
        UserManagementService,
    )
    return to_response(UserManagementService.change_password())


@router.put('/self')
def update_self(request: Request):
    """更新当前登录用户自我资料（INT-792：仅 email；username 平台口径不可改）。

    鉴权取 request.state.user_id 为本人（operator_id 同值），不要求
    user:update（那是 admin 管他人）；body 携带 username 等其他字段 → 400。
    """
    return to_response(AuthService.update_self_profile(request.state))


# ===== Access Token 个人配置页 CRUD（INT-1140，BE1 领域已实现）=====
# 网关转发 auth_service 本组 HTTP 端点（同前缀 /api/v1/auth/access-tokens，
# 由 BE1 INT-1148 提供），鉴权「当前登录用户本人」= AuthMiddleware 注入的
# request.state.user_id（对齐 /auth/self INT-792 语义，不需新权限码）。
# 响应透传 auth_service；off 模式 dev_user（user_id=0）→ 401。

@router.post('/access-tokens')
def create_access_token():
    """创建个人 Access Token（明文仅本响应返回一次，库中只存哈希）。"""
    from api_gateway.application.services.auth.access_token_service import (
        AccessTokenService,
    )
    from api_gateway.infrastructure.request_adapter import request
    return AccessTokenService.forward(
        'POST', '/access-tokens', request.get_json())


@router.get('/access-tokens')
def list_access_tokens():
    """列出当前用户 Access Token（掩码：token_hint，无明文/哈希）。"""
    from api_gateway.application.services.auth.access_token_service import (
        AccessTokenService,
    )
    return AccessTokenService.forward('GET', '/access-tokens')


@router.get('/access-tokens/{token_id}')
def get_access_token(token_id: int):
    """获取当前用户单个 Access Token 详情（掩码）。"""
    from api_gateway.application.services.auth.access_token_service import (
        AccessTokenService,
    )
    return AccessTokenService.forward('GET', f'/access-tokens/{token_id}')


@router.patch('/access-tokens/{token_id}')
def update_access_token(token_id: int):
    """更新当前用户 Access Token（重命名/scopes/状态/过期时间，None=不修改）。"""
    from api_gateway.application.services.auth.access_token_service import (
        AccessTokenService,
    )
    from api_gateway.infrastructure.request_adapter import request
    return AccessTokenService.forward(
        'PATCH', f'/access-tokens/{token_id}', request.get_json())


@router.delete('/access-tokens/{token_id}')
def delete_access_token(token_id: int):
    """软删除当前用户 Access Token（保留行供审计）。"""
    from api_gateway.application.services.auth.access_token_service import (
        AccessTokenService,
    )
    return AccessTokenService.forward('DELETE', f'/access-tokens/{token_id}')
