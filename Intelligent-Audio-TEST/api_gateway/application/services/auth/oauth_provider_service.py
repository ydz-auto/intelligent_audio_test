# -*- coding: utf-8 -*-
"""自定义 OAuth 提供方网关服务（INT-51 登录体系改造）。

对齐 DDD：网关不直接操作 DB，经 auth_config_service ACL 代理调
auth_service gRPC；OAuth 授权码流程（authorize 跳转 / code 换 token /
userinfo 拉取 / 字段映射）在本服务编排 —— 外部 IdP 表示 → 平台
UserInfo 的转换即 ACL 防腐层职责。

- state 防伪：JWT 签名（purpose=oauth_state，短时效），无服务端存储；
- 管理端 CRUD：client_secret 掩去，更新空串=保留原值；
- 华为云预置提供方：DB 无记录且配置了 HW_OAUTH_* 环境变量时，
  回退到环境配置构造的预置提供方（等效旧行为，避免未 seed 部署断裂）。
"""
from __future__ import annotations

import logging
import secrets
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlencode

import jwt

from api_gateway.config.config import Config
from api_gateway.domain.value_objects.auth_value_objects import UserInfo
from api_gateway.utils.response import success_response
from shared.utils.grpc_json import loads as _loads

logger = logging.getLogger(__name__)

# 预置提供方 slug（华为云，seed 脚本 materialize；历史用户 oauth_provider='huawei'）
PRESET_HUAWEI_SLUG = 'huawei'


class OAuthProviderError(Exception):
    """OAuth 流程失败（登录链路 401 语义）。"""


def _provider_error(resp, default_message: str) -> Tuple[Dict, int]:
    """管理端失败响应：复用 management_common 的 AuthErrorCode → HTTP 映射。

    servicer 失败响应 data 携带 {"error_code": "<AuthErrorCode>"}，
    命中映射表转对应状态码（如 OAUTH_SLUG_DUPLICATED → 409），未知/缺失 400。
    """
    from api_gateway.application.services.auth.management_common import (
        mapped_error_response,
    )
    return mapped_error_response(resp.message, resp.data, default_message)


class OAuthProviderService:
    """OAuth 提供方：登录页公开列表 / 管理端 CRUD / 授权码流程编排"""

    # ---------- 登录页（公开） ----------

    @staticmethod
    def list_public_providers() -> List[Dict]:
        """已启用提供方公开信息（登录页动态渲染，无凭证字段）。"""
        from api_gateway.infrastructure.grpc_proxies import auth_config_service
        resp = auth_config_service.stub.ListEnabledOAuthProviders(
            _pb().ListEnabledOAuthProvidersRequest())
        if not resp.success:
            logger.warning('ListEnabledOAuthProviders 失败: %s', resp.message)
            return []
        data = _loads(resp.data, {}) or {}
        return [
            {'id': p.get('id'), 'name': p.get('name', ''),
             'slug': p.get('slug', ''), 'icon': p.get('icon', '')}
            for p in (data.get('providers') or [])
        ]

    # ---------- 管理端 ----------

    @staticmethod
    def list_providers() -> Tuple[Dict, int]:
        """全部提供方（含禁用；client_secret 掩去）。"""
        from api_gateway.infrastructure.grpc_proxies import auth_config_service
        resp = auth_config_service.stub.ListOAuthProviders(
            _pb().ListOAuthProvidersRequest(include_disabled=True))
        if not resp.success:
            return _provider_error(resp, '查询提供方失败')
        data = _loads(resp.data, {}) or {}
        return success_response({'providers': data.get('providers', [])})

    @staticmethod
    def get_provider(provider_id: int) -> Tuple[Dict, int]:
        """提供方详情（client_secret 掩去，仅回传是否已配置）。"""
        from api_gateway.infrastructure.grpc_proxies import auth_config_service
        resp = auth_config_service.stub.GetOAuthProvider(
            _pb().GetOAuthProviderRequest(provider_id=provider_id))
        if not resp.success:
            return _provider_error(resp, '提供方不存在')
        return success_response(_loads(resp.data, {}) or {})

    @staticmethod
    def create_provider(body: Dict, operator_id: int) -> Tuple[Dict, int]:
        """创建提供方（name/slug/client_id/client_secret/三端点必填）。"""
        from api_gateway.infrastructure.grpc_proxies import auth_config_service
        resp = auth_config_service.stub.CreateOAuthProvider(
            _pb().CreateOAuthProviderRequest(
                name=(body.get('name') or '').strip(),
                slug=(body.get('slug') or '').strip(),
                icon=body.get('icon') or '',
                enabled=bool(body.get('enabled', False)),
                client_id=body.get('client_id') or '',
                client_secret=body.get('client_secret') or '',
                authorize_url=body.get('authorize_url') or '',
                token_url=body.get('token_url') or '',
                userinfo_url=body.get('userinfo_url') or '',
                scopes=body.get('scopes') or '',
                user_id_field=body.get('user_id_field') or '',
                username_field=body.get('username_field') or '',
                display_name_field=body.get('display_name_field') or '',
                email_field=body.get('email_field') or '',
                operator_id=operator_id,
            ))
        if not resp.success:
            return _provider_error(resp, '创建提供方失败')
        data = _loads(resp.data, {}) or {}
        return success_response(
            {'provider_id': data.get('provider_id')}, '创建成功',
            http_code=201)

    @staticmethod
    def update_provider(provider_id: int, body: Dict,
                        operator_id: int) -> Tuple[Dict, int]:
        """更新提供方（body 键缺省=不修改；client_secret 空串=保留原值）。"""
        req = _pb().UpdateOAuthProviderRequest(
            provider_id=provider_id,
            name=body.get('name') or '',
            slug=body.get('slug') or '',
            icon=body.get('icon') or '',
            client_id=body.get('client_id') or '',
            client_secret=body.get('client_secret') or '',
            authorize_url=body.get('authorize_url') or '',
            token_url=body.get('token_url') or '',
            userinfo_url=body.get('userinfo_url') or '',
            scopes=body.get('scopes') or '',
            user_id_field=body.get('user_id_field') or '',
            username_field=body.get('username_field') or '',
            display_name_field=body.get('display_name_field') or '',
            email_field=body.get('email_field') or '',
            operator_id=operator_id,
        )
        if 'enabled' in body:
            req.update_enabled = True
            req.enabled = bool(body.get('enabled'))
        from api_gateway.infrastructure.grpc_proxies import auth_config_service
        resp = auth_config_service.stub.UpdateOAuthProvider(req)
        if not resp.success:
            return _provider_error(resp, '更新提供方失败')
        return success_response(None, '更新成功')

    @staticmethod
    def delete_provider(provider_id: int, operator_id: int) -> Tuple[Dict, int]:
        """删除提供方。"""
        from api_gateway.infrastructure.grpc_proxies import auth_config_service
        resp = auth_config_service.stub.DeleteOAuthProvider(
            _pb().DeleteOAuthProviderRequest(
                provider_id=provider_id, operator_id=operator_id))
        if not resp.success:
            return _provider_error(resp, '删除提供方失败')
        return success_response(None, '删除成功')

    # ---------- 授权码流程 ----------

    @staticmethod
    def get_provider_config(slug: str, include_disabled: bool = False
                            ) -> Optional[Dict]:
        """按 slug 取提供方完整配置（DB；仅「未配置」回退华为云环境预置）。

        servicer 失败三态显式（INT-51 审计 P1-2）：不存在 →
        OAUTH_PROVIDER_NOT_FOUND，存在但禁用 → OAUTH_PROVIDER_DISABLED。
        环境预置回退仅对 NOT_FOUND 生效：禁用/其他失败一律拒绝，
        禁用开关对预置提供方必须真实生效（事件响应切断 SSO 的手段）。
        """
        from api_gateway.infrastructure.grpc_proxies import auth_config_service
        resp = auth_config_service.stub.GetOAuthProviderBySlug(
            _pb().GetOAuthProviderBySlugRequest(slug=slug))
        if resp.success and resp.data:
            data = _loads(resp.data, {}) or {}
            if data:
                return data
        from shared.models.common_enums import AuthErrorCode
        try:
            error_code = AuthErrorCode(
                (_loads(resp.data, {}) or {}).get('error_code'))
        except ValueError:
            error_code = None
        if (slug == PRESET_HUAWEI_SLUG and Config.HW_OAUTH_CLIENT_ID
                and error_code == AuthErrorCode.OAUTH_PROVIDER_NOT_FOUND):
            # 兼容回退：未执行 seed 的部署，以环境变量构造预置提供方
            # （等效旧 HuaweiOAuthProvider 硬编码行为）；禁用不走此分支
            logger.info('huawei 提供方未配置，回退环境预置（等效旧行为）')
            return _huawei_preset_config()
        return None

    @staticmethod
    def build_authorize_url(config: Dict, redirect_uri: str,
                            intent: str = 'login') -> str:
        """构造授权页跳转 URL（state 为短时效签名 token，携带 intent）。

        ACL 内联实现（不跨服务 import auth_service 领域模块）：
        scopes 为空时不携带 scope 参数。
        """
        state = OAuthProviderService._sign_state(config['slug'], intent=intent)
        params = {
            'client_id': config.get('client_id', ''),
            'redirect_uri': redirect_uri,
            'response_type': 'code',
            'state': state,
        }
        if config.get('scopes'):
            params['scope'] = config['scopes']
        return f"{config.get('authorize_url', '')}?{urlencode(params)}"

    @staticmethod
    def handle_callback(slug: str, code: str, state: str,
                        redirect_uri: str,
                        intent: str = 'login') -> UserInfo:
        """回调编排：state 校验 → 换 token → 拉 userinfo → 字段映射。

        intent 须与 authorize 时签入 state 的意图一致（INT-147 绑定流程），
        失败抛 OAuthProviderError（路由层映射 401）。
        """
        config = OAuthProviderService.get_provider_config(slug)
        if config is None:
            raise OAuthProviderError(f'OAuth 提供方不存在或未启用: {slug}')
        OAuthProviderService._verify_state(state, slug, intent=intent)
        # SEC-03：state 一次性消费（校验通过后原子标记已用，重放直接拒绝）
        OAuthProviderService._consume_state(state)

        token = OAuthProviderService._exchange_token(config, code, redirect_uri)
        userinfo = OAuthProviderService._fetch_userinfo(config, token)
        user_id, username, display_name, email = OAuthProviderService._map_fields(
            config, userinfo)
        return UserInfo(
            username=username or f'{slug}_{user_id}',
            email=email or None,
            external_id=user_id,
            display_name=display_name or None,
        )

    # ---- intent=bind 绑定票据（INT-147）----

    @staticmethod
    def verify_state_intent(state: str, slug: str) -> str:
        """校验 state 并返回其携带的 intent（'login'/'bind'）。

        供回调路由在登录/绑定分支前判定流程意图；无效 state 抛
        OAuthProviderError。历史 state（无 intent 声明）按 login 处理。
        """
        try:
            payload = jwt.decode(state, Config.JWT_SECRET,
                                 algorithms=[Config.JWT_ALGORITHM])
        except Exception as e:
            raise OAuthProviderError(f'state 校验失败: {e}') from e
        if payload.get('purpose') != 'oauth_state':
            raise OAuthProviderError('state 用途不符')
        if payload.get('slug') != slug:
            raise OAuthProviderError('state 与提供方不匹配')
        intent = payload.get('intent') or 'login'
        return intent if intent in ('login', 'bind') else 'login'

    @staticmethod
    def sign_bind_ticket(provider_id: int, slug: str, provider_user_id: str,
                         display_name: str = '') -> str:
        """签发绑定票据（JWT，purpose=oauth_bind，短时效）。

        intent=bind 回调不落库，仅把「已验真的第三方身份」以签名票据
        回传前端，由前端携票据 + 登录态调 POST /oauth/bindings 完成绑定
        （回调跳转无 Authorization 头，绑定完成必须回到已认证 API 通道）。
        """
        now = jwt_ts()
        payload = {
            'purpose': 'oauth_bind',
            'provider_id': int(provider_id),
            'slug': slug,
            'provider_user_id': provider_user_id,
            'display_name': display_name or '',
            'iat': now,
            'exp': now + Config.OAUTH_BIND_TICKET_TTL_SECONDS,
        }
        return jwt.encode(payload, Config.JWT_SECRET,
                          algorithm=Config.JWT_ALGORITHM)

    @staticmethod
    def verify_bind_ticket(bind_ticket: str) -> Dict:
        """校验绑定票据，返回 {provider_id, slug, provider_user_id, display_name}。

        过期/篡改/用途不符抛 OAuthProviderError。
        """
        try:
            payload = jwt.decode(bind_ticket or '', Config.JWT_SECRET,
                                 algorithms=[Config.JWT_ALGORITHM])
        except Exception as e:
            raise OAuthProviderError(f'绑定票据校验失败: {e}') from e
        if payload.get('purpose') != 'oauth_bind':
            raise OAuthProviderError('绑定票据用途不符')
        provider_id = int(payload.get('provider_id', 0) or 0)
        provider_user_id = str(payload.get('provider_user_id', '') or '')
        if not provider_id or not provider_user_id:
            raise OAuthProviderError('绑定票据缺少身份字段')
        return {
            'provider_id': provider_id,
            'slug': payload.get('slug', ''),
            'provider_user_id': provider_user_id,
            'display_name': payload.get('display_name', ''),
        }

    # ---- OIDC Discovery（INT-147 对齐旧库 POST /oauth/admin/discovery）----

    @staticmethod
    def fetch_discovery(body: Dict) -> Tuple[Dict, int]:
        """拉取 OIDC Discovery 文档供提供方表单自动填充端点。

        body: {well_known_url} 或 {issuer_url}（二选一，兼容 camelCase
        wellKnownUrl/issuerUrl）；仅 issuer_url 时自动拼接
        /.well-known/openid-configuration。discovery 原文整体返回，
        字段提取由前端表单完成（对齐旧库语义）。
        """
        from api_gateway.utils.error_codes import ErrorCode
        from api_gateway.utils.response import error_response
        well_known_raw = body.get('well_known_url') or body.get('wellKnownUrl')
        issuer_raw = body.get('issuer_url') or body.get('issuerUrl')
        if (well_known_raw is not None and not isinstance(well_known_raw, str)) or (
                issuer_raw is not None and not isinstance(issuer_raw, str)):
            return error_response('Discovery URL 必须为字符串',
                                  code=ErrorCode.INVALID_PARAMS, http_code=400)
        well_known_url = (well_known_raw or '').strip()
        issuer_url = (issuer_raw or '').strip()
        if not well_known_url and not issuer_url:
            return error_response('请填写 Discovery URL 或 Issuer URL',
                                  code=ErrorCode.INVALID_PARAMS, http_code=400)
        target_url = well_known_url or (
            issuer_url.rstrip('/') + '/.well-known/openid-configuration')
        from shared.utils.ssrf_guard import UnsafeURLError, safe_httpx_get
        try:
            resp = safe_httpx_get(
                target_url, headers={'Accept': 'application/json'}, timeout=20,
                allow_private=bool(getattr(
                    Config, 'OAUTH_DISCOVERY_ALLOW_PRIVATE', False)),
                allowed_hosts=tuple(getattr(
                    Config, 'OAUTH_DISCOVERY_ALLOWED_HOSTS', ()) or ()),
            )
        except UnsafeURLError:
            return error_response(
                'Discovery URL 不合法或指向内网/保留地址，已拒绝访问',
                code=ErrorCode.INVALID_PARAMS, http_code=400)
        except Exception as exc:
            return error_response(f'获取 Discovery 配置失败: {exc}',
                                  code=ErrorCode.OPERATION_FAILED,
                                  http_code=400)
        if resp.status_code != 200:
            return error_response(
                f'获取 Discovery 配置失败: HTTP {resp.status_code}',
                code=ErrorCode.OPERATION_FAILED, http_code=400)
        try:
            discovery = resp.json()
        except ValueError:
            return error_response('解析 Discovery 配置失败',
                                  code=ErrorCode.OPERATION_FAILED,
                                  http_code=400)
        return success_response({'well_known_url': target_url,
                                 'discovery': discovery})

    # ---- 内部方法 ----

    @staticmethod
    def _sign_state(slug: str, intent: str = 'login') -> str:
        """签发 OAuth state（JWT，purpose=oauth_state，短时效防 CSRF/重放）。

        intent（login/bind）签入 payload，回调按同意图校验（INT-147）。
        """
        now = jwt_ts()
        payload = {
            'purpose': 'oauth_state',
            'slug': slug,
            'intent': intent,
            'nonce': secrets.token_urlsafe(16),
            'iat': now,
            'exp': now + Config.OAUTH_STATE_TTL_SECONDS,
        }
        return jwt.encode(payload, Config.JWT_SECRET,
                          algorithm=Config.JWT_ALGORITHM)

    @staticmethod
    def _verify_state(state: str, slug: str, intent: str = 'login') -> None:
        """校验 state 签名/时效/slug/intent 一致性，失败抛 OAuthProviderError。"""
        try:
            payload = jwt.decode(state, Config.JWT_SECRET,
                                 algorithms=[Config.JWT_ALGORITHM])
        except Exception as e:
            raise OAuthProviderError(f'state 校验失败: {e}') from e
        if payload.get('purpose') != 'oauth_state':
            raise OAuthProviderError('state 用途不符')
        if payload.get('slug') != slug:
            raise OAuthProviderError('state 与提供方不匹配')
        state_intent = payload.get('intent') or 'login'
        if state_intent != intent:
            raise OAuthProviderError('state 流程意图与请求不符')

    @staticmethod
    def _consume_state(state: str) -> None:
        """SEC-03：state 一次性消费；已消费/重放抛 OAuthProviderError。"""
        from api_gateway.infrastructure.token_revocation_store import (
            consume_oauth_state,
        )
        ttl = int(getattr(Config, 'OAUTH_STATE_TTL_SECONDS', 600) or 600)
        try:
            payload = jwt.decode(state, Config.JWT_SECRET,
                                 algorithms=[Config.JWT_ALGORITHM])
            exp = payload.get('exp')
            if exp is not None:
                import time
                ttl = max(1, int(exp) - int(time.time()))
        except Exception:
            pass
        if not consume_oauth_state(state, ttl):
            raise OAuthProviderError('state 已使用或已失效，请重新发起授权')

    @staticmethod
    def _exchange_token(config: Dict, code: str, redirect_uri: str) -> str:
        """授权码换 access_token（客户端凭证以 POST 表单参数携带）。"""
        import httpx
        data = {
            'grant_type': 'authorization_code',
            'code': code,
            'client_id': config.get('client_id', ''),
            'client_secret': config.get('client_secret', ''),
            'redirect_uri': redirect_uri,
        }
        resp = httpx.post(config.get('token_url', ''), data=data, timeout=10)
        resp.raise_for_status()
        token = resp.json().get('access_token')
        if not token:
            raise OAuthProviderError('提供方未返回 access_token')
        return token

    @staticmethod
    def _fetch_userinfo(config: Dict, access_token: str) -> Dict:
        """access_token 拉取 userinfo。"""
        import httpx
        headers = {'Authorization': f'Bearer {access_token}',
                   'Accept': 'application/json'}
        resp = httpx.get(config.get('userinfo_url', ''),
                         headers=headers, timeout=10)
        resp.raise_for_status()
        return resp.json()

    @staticmethod
    def _map_fields(config: Dict, userinfo: Dict) -> Tuple[str, str, str, str]:
        """按提供方字段映射提取 (user_id, username, display_name, email)。

        ACL 防腐层：外部 IdP userinfo 表示 → 平台 UserInfo；
        点路径提取（如 'data.user.id'），user_id 缺失视为映射失败。
        """
        def _extract(path: str) -> str:
            current = userinfo
            for part in (path or '').split('.'):
                if not part:
                    return ''
                if not isinstance(current, dict):
                    return ''
                current = current.get(part)
                if current is None:
                    return ''
            if isinstance(current, (dict, list)):
                return ''
            return str(current)

        user_id = _extract(config.get('user_id_field') or 'sub')
        if not user_id:
            raise OAuthProviderError(
                f"userinfo 缺少用户标识字段: {config.get('user_id_field')}")
        username = _extract(config.get('username_field')
                            or 'preferred_username')
        display_name = _extract(config.get('display_name_field') or 'name')
        email = _extract(config.get('email_field') or 'email')
        return user_id, username, display_name, email


def jwt_ts() -> int:
    """当前 Unix 时间戳（秒）。"""
    import time
    return int(time.time())


def _huawei_preset_config() -> Dict:
    """环境变量构造的华为云预置提供方配置（兼容回退）。"""
    return {
        'id': 0,
        'name': '华为云',
        'slug': PRESET_HUAWEI_SLUG,
        'icon': '',
        'enabled': True,
        'client_id': Config.HW_OAUTH_CLIENT_ID,
        'client_secret': Config.HW_OAUTH_CLIENT_SECRET,
        'authorize_url': Config.HW_OAUTH_AUTHORIZE_URL,
        'token_url': Config.HW_OAUTH_TOKEN_URL,
        'userinfo_url': Config.HW_OAUTH_USERINFO_URL,
        'scopes': '',
        'user_id_field': 'sub',
        'username_field': 'preferred_username',
        'display_name_field': 'name',
        'email_field': 'email',
    }


def _pb():
    """延迟导入 pb2（避免导入期 gRPC 依赖）。"""
    from shared.proto import auth_service_pb2 as auth_pb
    return auth_pb
