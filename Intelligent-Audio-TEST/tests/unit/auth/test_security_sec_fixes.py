# -*- coding: utf-8 -*-
"""SEC-01~12 后端修复单测（安全回归）。

覆盖：
- SEC-01 登出吊销 JWT（黑名单）
- SEC-02 改密吊销用户旧令牌 + refresh 会话上限
- SEC-03 OAuth state 一次性消费（重放拒绝）
- SEC-04 OAuth discovery SSRF 拒绝内网/回环/元数据地址
- SEC-05 存储对象不存在映射 404
- SEC-06 类型混淆输入返回 400 而非 500
- SEC-07 url_import SSRF 校验
- SEC-08 relative_path 路径穿越/绝对路径校验
- SEC-09 CORS 默认不反射任意 Origin / 白名单生效
- SEC-10 网关安全响应头
- SEC-11 非法 group_id 建用例 400
- SEC-12 生产配置校验 fail-closed（弱 JWT_SECRET 拒绝启动）
"""
import json
import os
import tempfile
import time
import uuid
from types import SimpleNamespace

import jwt as pyjwt
import pytest

os.environ.setdefault(
    'DATABASE_URL',
    'sqlite:///' + tempfile.mkdtemp(prefix='secfix_') + '/sec.db')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')


# ------------------------------------------------------------------ SEC-01/02

class TestTokenRevocation:

    def test_logout_blacklists_access_and_refresh(self):
        from api_gateway.application.services.auth.token_service import (
            TokenService,
        )
        uid = 910000 + uuid.uuid4().int % 10000
        tok = TokenService.create_token(uid, 'sec_u', 2, ['task:read'])
        assert TokenService.verify(tok)['user_id'] == uid
        TokenService.revoke(tok)
        with pytest.raises(pyjwt.PyJWTError):
            TokenService.verify(tok)
        with pytest.raises(pyjwt.PyJWTError):
            TokenService.refresh(tok)

    def test_change_password_revokes_all_existing_tokens(self):
        from api_gateway.application.services.auth.token_service import (
            TokenService,
        )
        uid = 920000 + uuid.uuid4().int % 10000
        old_a = TokenService.create_token(uid, 'sec_u', 2, ['task:read'])
        old_b = TokenService.create_token(uid, 'sec_u', 2, ['task:read'])
        time.sleep(0.002)
        TokenService.revoke_user_tokens(uid)
        for old in (old_a, old_b):
            with pytest.raises(pyjwt.PyJWTError):
                TokenService.verify(old)
            with pytest.raises(pyjwt.PyJWTError):
                TokenService.refresh(old)
        # 改密后新登录签发的令牌不受影响
        new_tok = TokenService.create_token(uid, 'sec_u', 2, ['task:read'])
        assert TokenService.verify(new_tok)['user_id'] == uid
        assert TokenService.refresh(new_tok)

    def test_refresh_rejected_after_session_max_age(self):
        from api_gateway.application.services.auth.token_service import (
            TokenService, TokenRevokedError,
        )
        uid = 930000 + uuid.uuid4().int % 10000
        now = int(time.time())
        token = pyjwt.encode({
            'user_id': uid, 'username': 'sec_u', 'role_id': 2,
            'permissions': ['task:read'],
            'issued_ns': time.time_ns(),
            'session_exp': now - 1,
            'iat': now - 7200, 'exp': now + 3600,
        }, TokenService.SECRET, algorithm=TokenService.ALGORITHM)
        with pytest.raises(TokenRevokedError):
            TokenService.refresh(token)

    def test_refresh_keeps_session_exp_ceiling(self, monkeypatch):
        from api_gateway.application.services.auth.token_service import (
            TokenService,
        )
        from api_gateway.config.config import Config
        monkeypatch.setattr(Config, 'JWT_REFRESH_MAX_HOURS', 1)
        uid = 940000 + uuid.uuid4().int % 10000
        tok = TokenService.create_token(uid, 'sec_u', 2, ['task:read'])
        payload = TokenService.verify(tok)
        refreshed = TokenService.refresh(tok)
        new_payload = TokenService.verify(refreshed)
        assert new_payload['session_exp'] == payload['session_exp']


# ------------------------------------------------------------------ SEC-03/04

class TestOAuthStateAndDiscovery:

    _PARAMS = {
        'id': 1, 'name': 'sec', 'slug': 'sec-idp', 'icon': '',
        'enabled': True, 'client_id': 'cid', 'client_secret': 'csec',
        'authorize_url': 'https://idp.example.com/authorize',
        'token_url': 'https://idp.example.com/token',
        'userinfo_url': 'https://idp.example.com/userinfo',
        'scopes': 'openid', 'user_id_field': 'sub',
        'username_field': 'preferred_username',
        'display_name_field': 'name', 'email_field': 'email',
    }

    def _mock_idp(self, monkeypatch):
        class _Resp:
            def __init__(self, payload):
                self._payload = payload

            def raise_for_status(self):
                return None

            def json(self):
                return self._payload

        monkeypatch.setattr(
            'httpx.post',
            lambda *a, **k: _Resp({'access_token': 'at-sec'}))
        monkeypatch.setattr(
            'httpx.get',
            lambda *a, **k: _Resp({
                'sub': 'sec-sub', 'preferred_username': 'sec-oauth-u',
                'name': 'Sec User', 'email': 'sec@example.com'}))
        from api_gateway.application.services.auth.oauth_provider_service import (
            OAuthProviderService,
        )
        monkeypatch.setattr(
            OAuthProviderService, 'get_provider_config',
            staticmethod(lambda slug, include_disabled=False:
                         dict(self._PARAMS) if slug == 'sec-idp' else None))

    def test_state_single_use_replay_rejected(self, monkeypatch):
        from api_gateway.application.services.auth.oauth_provider_service import (
            OAuthProviderError, OAuthProviderService,
        )
        self._mock_idp(monkeypatch)
        state = OAuthProviderService._sign_state('sec-idp')
        info = OAuthProviderService.handle_callback(
            'sec-idp', 'code-1', state, 'http://localhost/cb')
        assert info.external_id == 'sec-sub'
        with pytest.raises(OAuthProviderError):
            OAuthProviderService.handle_callback(
                'sec-idp', 'code-1', state, 'http://localhost/cb')

    def test_verify_state_intent_does_not_consume(self, monkeypatch):
        from api_gateway.application.services.auth.oauth_provider_service import (
            OAuthProviderService,
        )
        self._mock_idp(monkeypatch)
        state = OAuthProviderService._sign_state('sec-idp')
        assert OAuthProviderService.verify_state_intent(
            state, 'sec-idp') == 'login'
        # 回调路由先 verify_state_intent 再 handle_callback，不得被误消费
        info = OAuthProviderService.handle_callback(
            'sec-idp', 'code-2', state, 'http://localhost/cb')
        assert info.external_id == 'sec-sub'

    @pytest.mark.parametrize('url', [
        'http://127.0.0.1:5000/health',
        'http://localhost:5000/health',
        'http://169.254.169.254/latest/meta-data/',
        'http://10.0.0.1/.well-known/openid-configuration',
        'http://api_gateway:5000/health',
        'ftp://idp.example.com/.well-known/openid-configuration',
        'file:///etc/passwd',
    ])
    def test_discovery_blocks_internal_targets(self, monkeypatch, url):
        from api_gateway.config.config import Config
        from api_gateway.application.services.auth.oauth_provider_service import (
            OAuthProviderService,
        )
        monkeypatch.setattr(Config, 'OAUTH_DISCOVERY_ALLOW_PRIVATE', False)
        monkeypatch.setattr(Config, 'OAUTH_DISCOVERY_ALLOWED_HOSTS', ())
        called = []
        monkeypatch.setattr(
            'httpx.get', lambda *a, **k: called.append(a) or None)
        payload, http_code = OAuthProviderService.fetch_discovery(
            {'well_known_url': url})
        assert http_code == 400, payload
        assert payload.get('success') is False
        assert called == [], '内网/非法 URL 不得发起外呼'

    def test_discovery_allows_public_target(self, monkeypatch):
        from api_gateway.config.config import Config
        from api_gateway.application.services.auth.oauth_provider_service import (
            OAuthProviderService,
        )

        class _Resp:
            status_code = 200

            def json(self):
                return {'issuer': 'https://idp.example.com',
                        'token_endpoint': 'https://idp.example.com/token'}

        monkeypatch.setattr(Config, 'OAUTH_DISCOVERY_ALLOW_PRIVATE', False)
        monkeypatch.setattr(Config, 'OAUTH_DISCOVERY_ALLOWED_HOSTS',
                            ('idp.example.com',))
        monkeypatch.setattr('httpx.get', lambda *a, **k: _Resp())
        payload, http_code = OAuthProviderService.fetch_discovery(
            {'well_known_url':
             'https://idp.example.com/.well-known/openid-configuration'})
        assert http_code == 200, payload


# ------------------------------------------------------------------ SEC-05

class TestAudioDownloadMissingObject:

    def test_storage_not_found_mapped_to_404(self, monkeypatch):
        from api_gateway.application.services.audio import audio_query_service as mod

        class _MissingObject(Exception):
            response = {
                'Error': {'Code': 'NoSuchKey'},
                'ResponseMetadata': {'HTTPStatusCode': 404},
            }

        class _QueryParams:
            def __init__(self, data):
                self._data = data

            def to_dict(self):
                return dict(self._data)

            def getlist(self, key):
                return []

            def __iter__(self):
                return iter(self._data)

            def items(self):
                return self._data.items()

        class _FakeRequest:
            args = _QueryParams({'path': 'missing.wav'})
            query_params = {'path': 'missing.wav'}
            headers = {}
            state = SimpleNamespace(_json_body=None)

        from api_gateway.infrastructure.request_adapter import (
            set_current_request,
        )
        set_current_request(_FakeRequest())
        try:
            monkeypatch.setattr(
                mod._audio_acl, 'stream_audio_by_path',
                lambda _data: {'success': True, 'data': {'url': '/x'}})
            import shared.infrastructure.storage as storage_mod
            monkeypatch.setattr(
                storage_mod.storage, 'load_stream',
                lambda _path: (_ for _ in ()).throw(_MissingObject('NoSuchKey')))
            payload, http_code = mod.AudioQueryService.download()
        finally:
            set_current_request(None)
        assert http_code == 404, payload


# ------------------------------------------------------------------ SEC-06/11

class _ReqState:
    def __init__(self, body=None, user_id=901234):
        self._json_body = body
        self.user_id = user_id
        self.permissions = ['*']


class _FakeRequest:
    def __init__(self, body=None, user_id=901234):
        self.state = _ReqState(body, user_id)


def _set_request(body=None, user_id=901234):
    from api_gateway.infrastructure.request_adapter import set_current_request
    set_current_request(_FakeRequest(body, user_id))


class TestInputTypeConfusion:

    def test_update_self_non_string_email_400(self):
        from api_gateway.application.services.auth.auth_service import (
            AuthService,
        )
        from api_gateway.infrastructure.request_adapter import (
            set_current_request,
        )
        _set_request({'email': {'x': 1}})
        try:
            payload, http_code = AuthService.update_self_profile(
                _ReqState({'email': {'x': 1}}))
        finally:
            set_current_request(None)
        assert http_code == 400, payload

    @pytest.mark.parametrize('body', [
        {'username': 123, 'email': 'x@qa.local', 'password': 'Passw0rd!23'},
        {'username': 'ok_user', 'email': 123, 'password': 'Passw0rd!23'},
        {'username': 'ok_user', 'email': 'x@qa.local',
         'password': 'Passw0rd!23', 'role_id': 'abc'},
        {'username': 'ok_user', 'email': 'x@qa.local',
         'password': 'Passw0rd!23', 'role_id': {'x': 1}},
    ])
    def test_create_user_type_confusion_400(self, body):
        from api_gateway.application.services.auth.user_management_service import (
            UserManagementService,
        )
        from api_gateway.infrastructure.request_adapter import (
            set_current_request,
        )
        _set_request(body)
        try:
            payload, http_code = UserManagementService.create_user()
        finally:
            set_current_request(None)
        assert http_code == 400, payload

    def test_register_non_string_fields_400(self, monkeypatch):
        from api_gateway.config.config import Config
        from api_gateway.application.services.auth.user_management_service import (
            UserManagementService,
        )
        from api_gateway.infrastructure.request_adapter import (
            set_current_request,
        )
        monkeypatch.setattr(Config, 'AUTH_PASSWORD_ENCRYPTION_ENABLED', False)
        _set_request({'username': 123, 'password': 'Passw0rd!23',
                      'email': 'x@qa.local'})
        try:
            payload, http_code = UserManagementService.register()
        finally:
            set_current_request(None)
        assert http_code == 400, payload


class TestInvalidGroupIdCreate:

    def test_unknown_group_id_rejected_400(self, monkeypatch):
        from task_service.application.testcase.testcase_crud_service import (
            TestCaseCrudService,
        )
        import shared.utils.algorithm_association as assoc

        monkeypatch.setattr(
            assoc, 'validate_algorithm_type_exists',
            lambda *a, **k: None)
        monkeypatch.setattr(assoc, 'normalize_algorithm_type',
                            lambda v: (v or '').strip() or None)

        class _Repo:
            created_payload = None

            def get_group_by_id(self, group_id):
                return None

            def get_group_by_name(self, name):
                return None

        svc = TestCaseCrudService()
        svc.repo = _Repo()
        resp = svc.create({'name': 'bad-group', 'group_id': 'not-a-uuid',
                           'config': {}, 'algorithm_type': 'asr'})
        assert resp['success'] is False and resp['code'] == 400, resp
        assert svc.repo.created_payload is None


# ------------------------------------------------------------------ SEC-07/08

class TestSsrfAndPathGuard:

    def test_ssrf_blocks_private_and_internal(self):
        from shared.utils.ssrf_guard import UnsafeURLError, validate_public_url
        for url in ('http://127.0.0.1/x', 'http://localhost/x',
                    'http://169.254.169.254/latest', 'http://[::1]/x',
                    'http://10.0.0.1/x', 'http://192.168.1.10/x',
                    'http://172.16.0.1/x', 'http://api_gateway:5000/x',
                    'ftp://example.com/x', 'file:///etc/passwd'):
            with pytest.raises(UnsafeURLError):
                validate_public_url(url)

    def test_ssrf_redirect_to_internal_blocked(self, monkeypatch):
        import requests
        from shared.utils.ssrf_guard import UnsafeURLError, safe_requests_get

        called = []

        class _Redirect:
            status_code = 302
            headers = {'Location': 'http://127.0.0.1:5000/admin'}

        def _fake_get(url, **kwargs):
            called.append(url)
            return _Redirect()

        monkeypatch.setattr(requests, 'get', _fake_get)
        with pytest.raises(UnsafeURLError):
            safe_requests_get('https://example.com/start',
                              allowed_hosts=('example.com',))
        assert called == ['https://example.com/start']

    @pytest.mark.parametrize('value', [
        '/tmp/evil.wav', '\\tmp\\evil.wav', '../evil.wav', 'a/../../evil.wav',
        'C:\\evil.wav', '//server/share/evil.wav', 'a\x00b.wav',
    ], ids=[
        'unix-abs', 'win-abs', 'dotdot', 'nested-dotdot',
        'drive-prefix', 'unc', 'nul-byte',
    ])
    def test_relative_path_rejects_escape(self, value):
        from shared.utils.path_guard import UnsafePathError, validate_relative_path
        with pytest.raises(UnsafePathError):
            validate_relative_path(value)

    def test_relative_path_accepts_safe(self):
        from shared.utils.path_guard import validate_relative_path
        assert validate_relative_path('test/a.wav') == 'test/a.wav'
        assert validate_relative_path('test\\sub\\a.wav') == 'test/sub/a.wav'

    def test_resolve_path_within_root(self, tmp_path):
        from shared.utils.path_guard import (
            UnsafePathError, resolve_path_within,
        )
        target = resolve_path_within(str(tmp_path), 'a/b.wav')
        assert target.startswith(os.path.realpath(str(tmp_path)))
        with pytest.raises(UnsafePathError):
            resolve_path_within(str(tmp_path), '../evil.wav')

    def test_upload_storage_path_rejects_absolute(self, tmp_path):
        from shared.utils.path_guard import UnsafePathError
        from audio_service.application.services.audio_upload.transcoding_service import (
            _generate_audio_storage_path,
        )
        with pytest.raises(UnsafePathError):
            _generate_audio_storage_path(
                'x.wav', str(tmp_path), '', '/tmp/evil.wav')

    def test_merge_local_chunks_rejects_traversal(self, tmp_path):
        from shared.utils.path_guard import UnsafePathError
        from audio_service.application.services.audio_upload.transcoding_service import (
            AudioTranscodingService,
        )
        upload_file = SimpleNamespace(
            id='f1', filename='x.wav', relative_path='../evil.wav',
            total_chunks=1)
        with pytest.raises(UnsafePathError):
            AudioTranscodingService().merge_local_chunks(
                upload_file, str(tmp_path), str(tmp_path))

    def test_register_schema_rejects_absolute_relative_path(self):
        from pydantic import ValidationError
        from api_gateway.schemas.audio import RegisterUploadFileRequest
        for bad in ('/tmp/evil.wav', '../evil.wav', 'C:\\evil.wav'):
            with pytest.raises(ValidationError):
                RegisterUploadFileRequest.model_validate({
                    'task_id': 't1',
                    'files': [{'name': 'a.wav', 'size': 10, 'md5': '',
                               'relative_path': bad}],
                })

    def test_url_import_blocks_internal_without_request(self, monkeypatch):
        import requests
        import shared.utils.algorithm_association as assoc
        from audio_service.application.services.audio_upload.service import (
            AudioUploadService,
        )
        monkeypatch.setattr(assoc, 'validate_algorithm_type_exists',
                            lambda *a, **k: None)
        monkeypatch.setattr(assoc, 'normalize_algorithm_type',
                            lambda v: v)
        called = []
        monkeypatch.setattr(requests, 'get', lambda *a, **k: called.append(a))
        svc = AudioUploadService.__new__(AudioUploadService)
        svc.repo = None
        resp = svc.url_import({'url': 'http://api_gateway:5000/api/v1/nope',
                               'algorithm_type': 'asr'})
        assert resp['success'] is False and resp['code'] == 400, resp
        assert called == []
        assert 'api_gateway' not in resp['message']


# ------------------------------------------------------------------ SEC-09/10/12

class TestCorsHeadersAndProdConfig:

    def test_cors_default_does_not_reflect(self, monkeypatch):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from api_gateway.config.config import Config
        from api_gateway.app import _configure_cors
        monkeypatch.setattr(Config, 'CORS_ALLOW_ORIGINS', ())
        app = FastAPI()

        @app.get('/ping')
        def _ping():
            return {'ok': True}

        _configure_cors(app)
        client = TestClient(app)
        resp = client.get('/ping', headers={'Origin': 'https://evil.example'})
        assert 'access-control-allow-origin' not in resp.headers

    def test_cors_whitelist_allows_only_listed_origin(self, monkeypatch):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from api_gateway.config.config import Config
        from api_gateway.app import _configure_cors
        monkeypatch.setattr(Config, 'CORS_ALLOW_ORIGINS',
                            ('https://ok.example',))
        app = FastAPI()

        @app.get('/ping')
        def _ping():
            return {'ok': True}

        _configure_cors(app)
        client = TestClient(app)
        ok = client.get('/ping', headers={'Origin': 'https://ok.example'})
        assert ok.headers.get('access-control-allow-origin') == 'https://ok.example'
        evil = client.get('/ping', headers={'Origin': 'https://evil.example'})
        assert 'access-control-allow-origin' not in evil.headers

    def test_security_headers_middleware(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from api_gateway.middleware import SecurityHeadersMiddleware
        app = FastAPI()
        app.add_middleware(SecurityHeadersMiddleware)

        @app.get('/ping')
        def _ping():
            return {'ok': True}

        resp = TestClient(app).get('/ping')
        assert resp.headers.get('x-content-type-options') == 'nosniff'
        assert resp.headers.get('x-frame-options')
        assert resp.headers.get('content-security-policy')

    def test_prod_validate_rejects_default_jwt_secret(self, monkeypatch):
        from api_gateway.config.config import Config
        from shared.infrastructure.config import ConfigValidationError
        monkeypatch.setattr(Config, 'AUTH_MODE', 'prod')
        monkeypatch.setattr(Config, 'JWT_SECRET',
                            'dev-secret-change-in-production')
        with pytest.raises(ConfigValidationError, match='JWT_SECRET'):
            Config.validate()

    def test_prod_validate_accepts_strong_random_secret(self, monkeypatch):
        from api_gateway.config.config import Config
        import secrets
        monkeypatch.setattr(Config, 'AUTH_MODE', 'prod')
        monkeypatch.setattr(Config, 'JWT_SECRET', secrets.token_urlsafe(32))
        Config.validate()

    def test_make_prod_env_no_weak_defaults(self):
        from pathlib import Path
        text = Path('docker/make_prod_env.py').read_text(encoding='utf-8')
        assert 'AUTH_MODE=dev' not in text
        assert 'DEV_DEFAULT_PASSWORD=admin123' not in text


# ------------------------------------------------------------------ 安全套件栈护栏 / P3 加固

class TestSecurityStackGuard:
    """tests/security stack fixture 护栏：仅允许回环地址 + 隔离测试库。"""

    def test_loopback_url_detection(self):
        from tests.security import stack_guard as G
        for url in ('http://localhost:15000', 'http://127.0.0.1:15173',
                    'http://127.0.0.2:15009', 'http://[::1]:15000',
                    'https://localhost:8443'):
            assert G.is_loopback_url(url) is True, url
        for url in ('http://192.168.1.20:15000', 'https://evil.example',
                    'http://example.localhost', 'http://0.0.0.0:15000',
                    'localhost:15000', '', None):
            assert G.is_loopback_url(url) is False, url

    def test_target_urls_reject_non_loopback(self):
        from tests.security import stack_guard as G
        with pytest.raises(G.StackGuardError, match='回环'):
            G.validate_target_urls('http://192.168.1.20:15000',
                                   'http://localhost:15173',
                                   'http://localhost:15009', env={})
        with pytest.raises(G.StackGuardError, match='SEC_FRONTEND'):
            G.validate_target_urls('http://localhost:15000',
                                   'https://demo.example',
                                   'http://localhost:15009', env={})
        # scheme 仅允许 http/https
        with pytest.raises(G.StackGuardError):
            G.validate_target_urls('ftp://localhost:15000',
                                   'http://localhost:15173',
                                   'http://localhost:15009', env={})
        # 旧开关名 SEC_ALLOW_NON_LOOPBACK 已废弃，不再放行
        with pytest.raises(G.StackGuardError, match='回环'):
            G.validate_target_urls('http://192.168.1.20:15000',
                                   'http://localhost:15173',
                                   'http://localhost:15009',
                                   env={'SEC_ALLOW_NON_LOOPBACK': '1'})
        # 显式 SEC_ALLOW_NON_LOCAL_HOST=1 才放行非本机
        G.validate_target_urls('http://192.168.1.20:15000',
                               'http://localhost:15173',
                               'http://localhost:15009',
                               env={'SEC_ALLOW_NON_LOCAL_HOST': '1'})

    def test_health_database_requires_isolated_test_db(self):
        from tests.security import stack_guard as G
        G.validate_health_database(
            {'status': 'ok', 'database': 'intelligent_audio_test_test'},
            env={})
        for bad in ({'status': 'ok', 'database': 'intelligent_audio_test'},
                    {'status': 'ok'}, {}, None):
            with pytest.raises(G.StackGuardError,
                               match='intelligent_audio_test_test'):
                G.validate_health_database(bad, env={})
        # 共享业务库永不豁免（INT-246）：SEC_ALLOW_SHARED_STACK 已废止，
        # 即使显式设置也不能放行共享库
        for env in ({'SEC_ALLOW_SHARED_STACK': '1'},
                    {'SEC_ALLOW_SHARED_STACK': '1',
                     'SEC_ALLOW_NON_LOCAL_HOST': '1'}):
            with pytest.raises(G.StackGuardError,
                               match='intelligent_audio_test_test'):
                G.validate_health_database(
                    {'database': 'intelligent_audio_test'}, env=env)
        # 隔离库在带风险开关时仍通过
        G.validate_health_database(
            {'database': 'intelligent_audio_test_test'},
            env={'SEC_ALLOW_SHARED_STACK': '1'})

    def test_validate_stack_health_checks_url_before_network(self):
        from tests.security import stack_guard as G

        class _FakeHelpers:
            GATEWAY = 'http://10.1.2.3:15000'
            FRONTEND = 'http://localhost:15173'
            AUTH_DIRECT = 'http://localhost:15009'
            health_calls = 0

            @classmethod
            def health_doc(cls):
                cls.health_calls += 1
                return {'database': 'intelligent_audio_test_test'}

        with pytest.raises(G.StackGuardError):
            G.validate_stack_health(_FakeHelpers, env={})
        assert _FakeHelpers.health_calls == 0

    def test_guarded_stack_fails_on_shared_db(self):
        from _pytest.outcomes import Failed, Skipped
        from tests.security import stack_guard as G

        class _FakeHelpers:
            GATEWAY = 'http://localhost:15000'
            FRONTEND = 'http://localhost:15173'
            AUTH_DIRECT = 'http://localhost:15009'

            def __init__(self, health):
                self._health = health

            def health_doc(self):
                return self._health

        shared = _FakeHelpers({'status': 'ok',
                               'database': 'intelligent_audio_test'})
        with pytest.raises(Failed, match='intelligent_audio_test_test'):
            G.guarded_stack(shared, env={})
        # 隔离库通过
        isolated = _FakeHelpers({'status': 'ok',
                                 'database': 'intelligent_audio_test_test'})
        assert G.guarded_stack(isolated, env={}) is isolated
        # 栈不可用 skip
        with pytest.raises(Skipped):
            G.guarded_stack(_FakeHelpers({}), env={})
        # 非本机需显式 SEC_ALLOW_NON_LOCAL_HOST；旧 SEC_ALLOW_NON_LOOPBACK
        # 不再生效，只开已废止的 SEC_ALLOW_SHARED_STACK 也被拦
        non_loopback = _FakeHelpers(
            {'database': 'intelligent_audio_test_test'})
        non_loopback.GATEWAY = 'http://192.168.1.30:15000'
        with pytest.raises(Failed, match='回环'):
            G.guarded_stack(non_loopback, env={})
        with pytest.raises(Failed, match='回环'):
            G.guarded_stack(non_loopback, env={'SEC_ALLOW_NON_LOOPBACK': '1'})
        with pytest.raises(Failed, match='回环'):
            G.guarded_stack(non_loopback, env={'SEC_ALLOW_SHARED_STACK': '1'})
        assert G.guarded_stack(
            non_loopback,
            env={'SEC_ALLOW_NON_LOCAL_HOST': '1'}) is non_loopback
        # 共享库永不豁免：即使两个开关同时设置仍失败
        only_shared = _FakeHelpers({'database': 'intelligent_audio_test'})
        for env in ({'SEC_ALLOW_SHARED_STACK': '1'},
                    {'SEC_ALLOW_SHARED_STACK': '1',
                     'SEC_ALLOW_NON_LOCAL_HOST': '1'}):
            with pytest.raises(Failed, match='intelligent_audio_test_test'):
                G.guarded_stack(only_shared, env=env)


class TestTokenStoreRedisHardening:
    """P3：Redis 超时短熔断 + 黑名单/用户吊销合并查询。"""

    def test_breaker_skips_redis_after_timeout(self, monkeypatch):
        import time
        from api_gateway.infrastructure import token_revocation_store as store

        class _BrokenRedis:
            def __init__(self):
                self.calls = 0

            def pipeline(self, *args, **kwargs):
                self.calls += 1
                raise TimeoutError('redis timeout')

            def get(self, *args, **kwargs):
                self.calls += 1
                raise TimeoutError('redis timeout')

        broken = _BrokenRedis()
        monkeypatch.setenv('REDIS_URL', 'redis://127.0.0.1:6399/0')
        monkeypatch.setattr(store, '_redis_client', broken)
        monkeypatch.setattr(store, '_redis_fail_until', 0.0)
        uid = 950000 + uuid.uuid4().int % 10000
        token = 'breaker-token-' + uuid.uuid4().hex

        assert store.is_token_revoked(token, uid, None) is False
        assert broken.calls == 1
        assert store._redis_fail_until > time.monotonic()
        # 熔断窗口内第二次校验不应再触达 Redis（不再串行等超时）
        assert store.is_token_revoked(token + '2', uid, None) is False
        assert broken.calls == 1

    def test_merged_query_uses_single_pipeline(self, monkeypatch):
        from api_gateway.infrastructure import token_revocation_store as store

        class _PipelineRedis:
            def __init__(self, values):
                self.values = values
                self.pipeline_calls = 0
                self.keys = []

            def pipeline(self, *args, **kwargs):
                self.pipeline_calls += 1
                pipe = self

                class _P:
                    def get(self, key):
                        pipe.keys.append(key)
                        return self

                    def execute(self):
                        return [pipe.values.get(k) for k in pipe.keys]

                return _P()

        uid = 960000 + uuid.uuid4().int % 10000
        token = 'merged-token-' + uuid.uuid4().hex
        token_hash = store._sha256(token)
        fake = _PipelineRedis({
            store._USER_REVOKED_PREFIX + str(uid): str(time.time_ns()),
        })
        monkeypatch.setenv('REDIS_URL', 'redis://127.0.0.1:6399/0')
        monkeypatch.setattr(store, '_redis_client', fake)
        monkeypatch.setattr(store, '_redis_fail_until', 0.0)
        # 旧 issued_ns 命中用户级吊销；一次 pipeline 同时取两键
        assert store.is_token_revoked(token, uid, 1) is True
        assert fake.pipeline_calls == 1
        assert set(fake.keys) == {
            store._BLACKLIST_PREFIX + token_hash,
            store._USER_REVOKED_PREFIX + str(uid),
        }
        # 新 issued_ns 未命中；黑名单命中仍返回 True
        fake.keys.clear()
        assert store.is_token_revoked(token, uid, time.time_ns()) is False
        fake2 = _PipelineRedis({
            store._BLACKLIST_PREFIX + token_hash: '1',
        })
        monkeypatch.setattr(store, '_redis_client', fake2)
        assert store.is_token_revoked(token, 0, None) is True


class TestStorageNotFoundTightening:
    """P3：对象不存在判定收紧到错误码/类型，不认消息里的裸 404。"""

    def test_matches_structured_not_found(self):
        from api_gateway.application.services.audio.audio_query_service import (
            _is_storage_not_found_error as is_missing,
        )
        assert is_missing(FileNotFoundError('x')) is True

        class _S3ClientError(Exception):
            response = {'Error': {'Code': 'NoSuchKey'}}

        class _StatusError(Exception):
            response = {'ResponseMetadata': {'HTTPStatusCode': 404}}

        class _CodedError(Exception):
            code = 'NoSuchKey'

        class NoSuchKey(Exception):
            pass

        assert is_missing(_S3ClientError()) is True
        assert is_missing(_StatusError()) is True
        assert is_missing(_CodedError()) is True
        assert is_missing(NoSuchKey()) is True

    def test_does_not_match_generic_404_text(self):
        from api_gateway.application.services.audio.audio_query_service import (
            _is_storage_not_found_error as is_missing,
        )
        for exc in (RuntimeError('upstream returned HTTP 404'),
                    RuntimeError('request failed: 404'),
                    RuntimeError('connection reset')):
            assert is_missing(exc) is False, str(exc)
