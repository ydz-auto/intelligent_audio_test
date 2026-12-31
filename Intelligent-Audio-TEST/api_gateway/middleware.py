"""
FastAPI 中间件

- RequestAdapterMiddleware: 将当前请求注入 request_adapter 的 ContextVar
- AuthMiddleware: 认证与权限注入（JWT 解析 → request.state.user_id / permissions）
"""
import json
import logging
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from api_gateway.infrastructure.request_adapter import set_current_request
from shared.infrastructure.config import BaseConfig
from shared.utils.secret_mask import mask_text

logger = logging.getLogger(__name__)


class RequestAdapterMiddleware(BaseHTTPMiddleware):
    """将 FastAPI 请求注入 request_adapter 的 ContextVar"""

    async def dispatch(self, request, call_next):
        # 预解析 JSON body（如果 content-type 是 application/json）
        content_type = request.headers.get('content-type', '')
        if 'application/json' in content_type:
            try:
                body = await request.body()
                if body:
                    request.state._json_body = json.loads(body)
                else:
                    request.state._json_body = None
            except Exception:
                request.state._json_body = None
        else:
            request.state._json_body = None

        # 预解析 multipart/form-data（分片上传等文件表单，INT-106）：
        # 字段进 _form_data，文件进 _files，经 request_adapter 的
        # form / files 代理以 Flask 语义消费
        if 'multipart/form-data' in content_type:
            request.state._form_data = {}
            request.state._files = {}
            try:
                # INT-111：必须先经 body() 缓存原始请求体。BaseHTTPMiddleware 的
                # _CachedRequest 仅在 _body 已缓存时才向下游回灌 body，只调 form()
                # （内部走 stream()）会把流耗尽且不回灌 → 下游 FastAPI 原生
                # UploadFile 路由拿到空 body → 422（import/preview 回归根因）。
                # _body 已缓存后 form() 从缓存体解析，两者共用无冲突。
                await request.body()
                form = await request.form()
                fields, files = {}, {}
                for key, value in form.multi_items():
                    if hasattr(value, 'file') and hasattr(value, 'filename'):
                        files[key] = value
                    else:
                        fields[key] = value
                request.state._form_data = fields
                request.state._files = files
            except Exception:
                logger.warning("multipart 表单解析失败: %s", request.url.path,
                               exc_info=True)

        # 注入到 ContextVar
        set_current_request(request)

        response = await call_next(request)

        # 错误响应(>=400)记录响应体，方便排查问题。
        # INT-2509：上游可能把请求体（含供应商明文 API Key）回显在 422 里，
        # 落日志前统一走 shared 脱敏（同一事实源，§6.4-2 / §13-4）；
        # 只脱敏日志文本，回给调用方的响应体原样透传。
        if response.status_code >= 400:
            try:
                resp_body = b""
                async for chunk in response.body_iterator:
                    resp_body += chunk
                resp_text = mask_text(
                    resp_body.decode('utf-8', errors='replace'))[:500]
                logger.info(
                    f"API Response - URL: {request.url.path} | Method: {request.method} | "
                    f"Status: {response.status_code} | Body: {resp_text}"
                )
                # 重建 response（body 已被消费）
                from starlette.responses import Response
                response = Response(
                    content=resp_body,
                    status_code=response.status_code,
                    headers=dict(response.headers),
                    media_type=response.media_type,
                )
            except Exception:
                pass

        # 清理
        set_current_request(None)
        return response


class AuthMiddleware(BaseHTTPMiddleware):
    """认证中间件 — 解析 JWT 并注入用户信息到 request.state"""

    # 无需认证的路由前缀（白名单）。
    # 匹配按路径段边界（见 _is_public_path）：/api/v1/auth/oauth 不得误伤
    # /api/v1/auth/oauth-providers 这类共享字符串前缀的管理端路径
    PUBLIC_PATHS = (
        '/api/v1/auth/login',
        '/api/v1/auth/callback',
        '/api/v1/auth/register',
        # 注册策略（是否需要邀请码）——注册页在登录前就要按策略渲染邀请码输入
        '/api/v1/auth/registration-policy',
        # INT-179：登录前 RSA 公钥下发（旧库路径别名，与 /login/encryption-key
        # 同源）——公钥用于加密登录密码，拿公钥本身不得先登录
        '/api/v1/auth/encryption-key',
        # INT-179：refresh 路由自解析 Bearer 并自验签（过期 token 须由路由
        # 返回刷新失败语义，而非被网关在路由前拦死）
        '/api/v1/auth/refresh',
        # INT-180：当前生效认证模式（启动自检）——登录前前端就要比对
        # VITE_AUTH_MODE 与后端 AUTH_MODE，拿 mode 本身不得先登录
        '/api/v1/auth/mode',
        '/api/v1/auth/oauth',  # INT-51：提供方列表 / 授权跳转 / 授权回调
        # INT-674：站点配置（公开展示数据，登录页品牌角标需未登录态可取）
        '/api/v1/home/site',
        # INT-971：报告分享公开读取（token 在 handler 内自校验：密码/访问口径/
        # 过期；可选 Bearer 解析得 user_id 供 login/specific 判定）
        '/api/v1/reports/shared',
        # INT-766/INT-787：系统健康汇总（网关 + 认证服务）——「关于」页
        # 状态卡登录前也要能取真实健康数据，须公开（AUTH_MODE=prod 强制态下
        # 匿名可访问，语义同根路径 /health）
        '/api/v1/system/health',
        # 服务间运行时配置拉取：路由内以 X-Internal-Token 校验（非用户身份，
        # 未配置 token 时端点 503 fail-closed）
        '/api/internal/eval-config',
        '/docs',
        '/openapi.json',
        '/redoc',
        '/health',
        '/socket.io',
    )

    # 生产模式下需鉴权的文档/Schema 路径（观察项：避免匿名暴露全部接口 schema）
    DOCS_PATHS = ('/docs', '/redoc', '/openapi.json')

    def __init__(self, app, auth_mode: str = 'off'):
        super().__init__(app)
        self.auth_mode = auth_mode

    @classmethod
    def _is_public_path(cls, path: str) -> bool:
        return any(
            path == p or path.startswith(p.rstrip('/') + '/')
            for p in cls.PUBLIC_PATHS
        )

    @classmethod
    def _is_docs_path(cls, path: str) -> bool:
        return any(
            path == p or path.startswith(p + '/')
            for p in cls.DOCS_PATHS
        )

    async def dispatch(self, request, call_next):
        from shared.infrastructure.user_context import (
            set_current_user_id, set_current_user_is_admin,
            set_current_user_permissions,
        )

        auth_header = request.headers.get('Authorization', '')
        bearer = auth_header[7:] if auth_header.startswith('Bearer ') else ''

        # 媒体取流（/api/v1/audios/download）：<audio>/<video> 无法携带
        # Authorization 头，取流 URL 内嵌短效签名 token（绑定 path + 过期）。
        # 校验通过仅授予 audio:read，避免把用户 JWT 塞进 URL（防日志/历史泄露）。
        if (not bearer and request.url.path == '/api/v1/audios/download'):
            path_param = request.query_params.get('path', '')
            token_param = request.query_params.get('token', '')
            if path_param and token_param:
                from shared.infrastructure.media_token import verify_media_token
                if verify_media_token(path_param, token_param):
                    request.state.user_id = 0
                    request.state.username = 'media-token'
                    request.state.role_id = 1
                    request.state.permissions = ['audio:read']
                    set_current_user_id(None)
                    set_current_user_is_admin(False)
                    set_current_user_permissions(request.state.permissions)
                    try:
                        return await call_next(request)
                    finally:
                        set_current_user_id(None)
                        set_current_user_is_admin(False)
                        set_current_user_permissions(None)

        # off 模式：可选认证（INT-774 方案 A，INT-751 拍板）——Bearer 有合法
        # 身份注入真实 user_id；无/无效 token 保持 None 空态。Bearer 身份优先
        # JWT，其次 access token（INT-1140）——外部 agent 持真实 token 必须先
        # 尝试 access token 查证，再回落 dev_user，不得被降级为 dev_user
        # 管理员权限（真栈/测试栈行为一致）。
        if self.auth_mode == 'off':
            if bearer:
                # access token 查证含同步 gRPC（ValidateAccessToken/
                # GetUserPermissions/GetUser，各 10s deadline）——丢线程池异步化，
                # 防 auth_service 假死拖垮网关事件循环全部并发请求（INT-1149 审计 P2）
                identity = await run_in_threadpool(
                    self._resolve_bearer, request, bearer)
                if identity is not None:
                    self._inject_identity(request, identity)
                    # INT-141：操作人上下文（出站 gRPC 自动附加 x-user-id /
                    # x-user-is-admin metadata，下游服务据此填 CUD 操作人列）
                    set_current_user_id(request.state.user_id)
                    set_current_user_is_admin(
                        '*' in (request.state.permissions or []))
                    set_current_user_permissions(request.state.permissions)
                    try:
                        return await call_next(request)
                    finally:
                        set_current_user_id(None)
                        set_current_user_is_admin(False)
                        set_current_user_permissions(None)
            # 无/无效 token → None 空态（user_id=0 归一化为 None，不充当真实
            # 操作人；dev 身份 permissions=['*'] → admin，出站 gRPC 自动透传）
            request.state.user_id = 0
            request.state.username = 'dev_user'
            request.state.role_id = 1
            request.state.permissions = ['*']
            set_current_user_id(None)
            set_current_user_is_admin(True)
            set_current_user_permissions(request.state.permissions)
            try:
                return await call_next(request)
            finally:
                set_current_user_id(None)
                set_current_user_is_admin(False)
                set_current_user_permissions(None)

        # 白名单路由：跳过认证（生产模式 docs/openapi 需鉴权）
        if self._is_public_path(request.url.path) and not (
                self.auth_mode == 'prod'
                and self._is_docs_path(request.url.path)):
            return await call_next(request)

        # 从 Authorization 头提取 Bearer token
        if not auth_header.startswith('Bearer '):
            return self._unauthorized('缺少认证令牌')

        token = auth_header[7:]

        # Bearer 单分支切换（INT-1140）：JWT 优先，非 JWT → access token
        # 查证（外部 agent 经 skill/MCP 持明文 token 调本网关）。两者均无效
        # → 401。不写兼容层、不留双口径：前端仍只认 Bearer。
        # 查证含同步 gRPC（各 10s deadline）——丢线程池异步化，防 auth_service
        # 假死阻塞事件循环（INT-1149 审计 P2）。
        identity = await run_in_threadpool(self._resolve_bearer, request, token)
        if identity is None:
            return self._unauthorized('令牌无效')

        # 注入用户信息到 request.state
        self._inject_identity(request, identity)

        # INT-141：操作人上下文（出站 gRPC 拦截器自动附加 x-user-id /
        # x-user-is-admin metadata，下游服务据此填 CUD 操作人列与 purge 鉴权）
        set_current_user_id(request.state.user_id)
        set_current_user_is_admin('*' in (request.state.permissions or []))
        set_current_user_permissions(request.state.permissions)
        try:
            return await call_next(request)
        finally:
            set_current_user_id(None)
            set_current_user_is_admin(False)
            set_current_user_permissions(None)

    @staticmethod
    def _resolve_bearer(request, token):
        """Bearer 身份解析：JWT 优先，失败回落 access token 查证（INT-1140）。

        Returns: (user_id, username, role_id, permissions) 或 None（均无效）。

        JWT 的 permissions 只是登录时快照；这里向 auth_service 取用户当前权限
        （短 TTL 缓存 + 变更主动失效），避免权限调整后必须重新登录才生效。
        """
        try:
            from api_gateway.application.services.auth.token_service import TokenService
            payload = TokenService.verify(token)
        except Exception:
            return AuthMiddleware._resolve_access_token(request, token)
        from api_gateway.infrastructure.permission_cache import resolve_permissions
        user_id = payload.get('user_id', 0)
        return (
            user_id,
            payload.get('username', ''),
            payload.get('role_id', 0),
            resolve_permissions(user_id, payload.get('permissions', [])),
        )

    @staticmethod
    def _resolve_access_token(request, token):
        """Access token 查证（INT-1140）：经 auth_service gRPC 校验并计算
        生效权限 = 用户当前权限 ∩ token scopes。失败返回 None（401 语义）。
        """
        from api_gateway.application.services.auth.access_token_service import (
            resolve_access_token_identity,
        )
        client = getattr(request, 'client', None)
        ip = client.host if client else ''
        return resolve_access_token_identity(token, ip)

    @staticmethod
    def _inject_identity(request, identity):
        """把身份元组注入 request.state（与既有 JWT 注入字段完全一致）。"""
        request.state.user_id, request.state.username, \
            request.state.role_id, request.state.permissions = identity

    @staticmethod
    def _unauthorized(detail: str) -> JSONResponse:
        return JSONResponse(
            status_code=401,
            content={'detail': detail},
        )


class SecurityHeadersMiddleware:
    """SEC-10：统一安全响应头（nosniff / 防点击劫持 / Referrer-Policy / CSP）。

    纯 ASGI 实现（非 BaseHTTPMiddleware）：在 http.response.start 上补齐头，
    不引入额外 anyio 任务组封装。
    """

    _CSP = (
        "default-src 'self'; "
        "frame-ancestors 'self'; "
        "base-uri 'self'; "
        "form-action 'self'"
    )

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get('type') != 'http':
            await self.app(scope, receive, send)
            return
        path = scope.get('path') or ''
        defaults = [
            (b'x-content-type-options', b'nosniff'),
            (b'x-frame-options', b'SAMEORIGIN'),
            (b'referrer-policy', b'strict-origin-when-cross-origin'),
        ]
        # Swagger/ReDoc 页面依赖 CDN 脚本，不附加严格 CSP，避免文档页白屏
        if not path.startswith(('/docs', '/redoc', '/openapi.json')):
            defaults.append((b'content-security-policy', self._CSP.encode('latin-1')))

        async def send_wrapper(message):
            if message['type'] == 'http.response.start':
                headers = list(message.get('headers') or [])
                existing = {k.lower() for k, _ in headers}
                for name, value in defaults:
                    if name not in existing:
                        headers.append((name, value))
                message = dict(message, headers=headers)
            await send(message)

        await self.app(scope, receive, send_wrapper)


# INT-406：认证模式提示头中间件（共享组件，见 shared/utils/auth_mode_middleware.py）。
# 在此 re-export，保持 api_gateway.middleware 为网关中间件统一入口
from shared.utils.auth_mode_middleware import AuthModeHeaderMiddleware  # noqa: E402
