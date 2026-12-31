# -*- coding: utf-8 -*-
"""登录失败限流单测（安全观察项：/api/v1/auth/* 无限流）。

覆盖：
- 同一账号 + IP 连续失败达到阈值（第 5 次仍 401，第 6 次起 429 + Retry-After）；
- 锁定期间即使密码正确也 429（不触达凭据校验）；
- 成功登录清零失败计数；
- 不同账号 / 不同 IP 互不影响（按账号 + IP 维度）；
- X-Forwarded-For 取最右侧可信跳（忽略客户端伪造首跳）+ nginx 覆盖式 XFF 静态断言；
- 账号维度按规范账号（user_id）归并用户名/邮箱别名，解析不到回落 lower(identifier)；
- 正常 refresh / OAuth 回调 / encryption-key / mode 路径不计数、不误伤；
- 配置关闭开关与阈值可调。
"""
import os

os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api_gateway.application.services.auth.auth_service import AuthService
from api_gateway.config.config import Config
from api_gateway.middleware import RequestAdapterMiddleware
from api_gateway.rate_limit import (
    LoginFailureLimiter,
    login_failure_key,
    reset_login_failure_limiter,
)
from api_gateway.routes.auth_bp import router as auth_router
from api_gateway.routes.oauth_bp import router as oauth_router

# 真实实现（autouse fixture 默认替换为空解析；解析器单测需恢复真实方法）
_REAL_RESOLVE_LOGIN_ACCOUNT = AuthService.resolve_login_account_identifier


@pytest.fixture(autouse=True)
def _clean_limiter(monkeypatch):
    reset_login_failure_limiter()
    monkeypatch.setattr(Config, 'AUTH_PASSWORD_ENCRYPTION_ENABLED', False)
    monkeypatch.setattr(Config, 'AUTH_LOGIN_FAILURE_LIMIT_ENABLED', True)
    monkeypatch.setattr(Config, 'AUTH_LOGIN_FAILURE_MAX_ATTEMPTS', 5)
    monkeypatch.setattr(Config, 'AUTH_LOGIN_FAILURE_WINDOW_SECONDS', 60.0)
    monkeypatch.setattr(Config, 'AUTH_LOGIN_FAILURE_LOCKOUT_SECONDS', 30.0)
    monkeypatch.setattr(Config, 'RATE_LIMIT_TRUST_FORWARDED_FOR', False)
    # 默认不做规范账号 gRPC 解析（单测隔离，不触达 auth_service）；需要归并的用例
    # 自行 monkeypatch 返回值。
    monkeypatch.setattr(
        AuthService, 'resolve_login_account_identifier', staticmethod(lambda _id: ''))
    yield
    reset_login_failure_limiter()


@pytest.fixture
def client():
    app = FastAPI()
    app.add_middleware(RequestAdapterMiddleware)
    app.include_router(auth_router, prefix='/api/v1/auth')
    app.include_router(oauth_router, prefix='/api/v1/auth')
    return TestClient(app)


def _wire_login(monkeypatch, username='alice', password='correct-pass',
                user_id=42):
    def fake_login(user, pwd):
        if (user, pwd) == (username, password):
            return {'access_token': 'tk', 'token_type': 'Bearer',
                    'user': {'id': user_id, 'username': user}}
        raise ValueError('用户名或密码错误')

    monkeypatch.setattr(AuthService, 'login_with_password', staticmethod(fake_login))


def _login(client, username='alice', password='wrong', headers=None):
    return client.post('/api/v1/auth/login',
                       data={'username': username, 'password': password},
                       headers=headers or {})


# ---------- 限流器单元 ----------

class TestLoginFailureLimiter:
    def test_threshold_lock_and_retry_after(self):
        limiter = LoginFailureLimiter(
            max_attempts=3, window_seconds=60, lockout_seconds=30)
        assert limiter.check('k', now=0.0) == (True, 0)
        assert limiter.record_failure('k', now=0.0) == (False, 0)
        assert limiter.record_failure('k', now=1.0) == (False, 0)
        locked, retry = limiter.record_failure('k', now=2.0)
        assert locked is True and retry == 30
        assert limiter.check('k', now=10.0) == (False, 22)
        # 锁定期满自动解除
        assert limiter.check('k', now=32.0) == (True, 0)

    def test_window_expiry_resets_failures(self):
        limiter = LoginFailureLimiter(
            max_attempts=2, window_seconds=60, lockout_seconds=30)
        limiter.record_failure('k', now=0.0)
        limiter.record_failure('k', now=61.0)  # 超过窗口，重新计数
        assert limiter.check('k', now=61.0) == (True, 0)

    def test_clear_and_key_isolation(self):
        limiter = LoginFailureLimiter(
            max_attempts=2, window_seconds=60, lockout_seconds=30)
        limiter.record_failure('a:1', now=0.0)
        limiter.record_failure('a:1', now=0.0)
        assert limiter.check('a:1', now=1.0)[0] is False
        assert limiter.check('a:2', now=1.0) == (True, 0)
        limiter.clear('a:1')
        assert limiter.check('a:1', now=1.0) == (True, 0)


# ---------- 路由集成 ----------

class TestLoginRouteFailureLimit:
    def test_consecutive_failures_return_429_with_retry_after(
            self, client, monkeypatch):
        _wire_login(monkeypatch)
        # 语义：第 5 次失败仍返回原 401（本次完成计数并进入锁定），第 6 次起 429
        for _ in range(5):
            resp = _login(client)
            assert resp.status_code == 401
        resp = _login(client)
        assert resp.status_code == 429
        assert int(resp.headers['Retry-After']) >= 1
        assert resp.headers['X-RateLimit-Remaining'] == '0'
        body = resp.json()
        assert body['code'] == 429 and body['error'] == 'rate_limited'
        assert '登录失败次数过多' in body['detail']
        # 锁定期间即使密码正确也拒绝（不触达凭据校验）
        locked_ok = _login(client, password='correct-pass')
        assert locked_ok.status_code == 429

    def test_success_login_clears_failures(self, client, monkeypatch):
        _wire_login(monkeypatch)
        for _ in range(4):
            assert _login(client).status_code == 401
        assert _login(client, password='correct-pass').status_code == 200
        # 清零后重新累计：再失败 5 次仍为 401，第 6 次才 429
        for _ in range(5):
            assert _login(client).status_code == 401
        assert _login(client).status_code == 429

    def test_different_accounts_same_ip_independent(self, client, monkeypatch):
        def fake_login(user, pwd):
            if user == 'bob' and pwd == 'bob-pass':
                return {'access_token': 'tk', 'token_type': 'Bearer',
                        'user': {'username': user}}
            raise ValueError('用户名或密码错误')

        monkeypatch.setattr(AuthService, 'login_with_password', staticmethod(fake_login))
        for _ in range(5):
            assert _login(client, username='alice').status_code == 401
        assert _login(client, username='alice').status_code == 429
        # 不同账号不受 alice 锁定影响
        assert _login(client, username='bob',
                      password='bob-pass').status_code == 200

    def test_same_account_different_ip_independent(self, client, monkeypatch):
        _wire_login(monkeypatch, username='alice', password='alice-pass')
        monkeypatch.setattr(Config, 'RATE_LIMIT_TRUST_FORWARDED_FOR', True)
        ip1 = {'X-Forwarded-For': '10.0.0.1'}
        ip2 = {'X-Forwarded-For': '10.0.0.2'}
        for _ in range(5):
            assert _login(client, headers=ip1).status_code == 401
        assert _login(client, headers=ip1).status_code == 429
        # 同账号换 IP 不受影响
        assert _login(client, password='alice-pass',
                      headers=ip2).status_code == 200

    def test_refresh_and_oauth_paths_not_counted_or_blocked(
            self, client, monkeypatch):
        _wire_login(monkeypatch)
        from api_gateway.application.services.auth.oauth_provider_service import (
            OAuthProviderService,
        )
        monkeypatch.setattr(
            OAuthProviderService, 'list_public_providers',
            staticmethod(lambda: []))
        monkeypatch.setattr(
            AuthService, 'handle_callback',
            staticmethod(lambda code, state='': (_ for _ in ()).throw(
                PermissionError('OAuth 回调失败'))))

        # 正常 refresh / OAuth 回调 / 公钥 / 模式 / 提供方列表反复访问不触发 429
        for _ in range(10):
            assert client.post('/api/v1/auth/refresh').status_code == 401
        for _ in range(5):
            assert client.get('/api/v1/auth/callback',
                              params={'code': 'x'}).status_code == 403
        for _ in range(10):
            assert client.get('/api/v1/auth/login/encryption-key').status_code == 200
            assert client.get('/api/v1/auth/mode').status_code == 200
            assert client.get('/api/v1/auth/oauth/providers').status_code == 200
        # 上述路径不计入登录失败次数：正常登录仍成功
        assert _login(client, password='correct-pass').status_code == 200

    def test_config_switch_disables_limit(self, client, monkeypatch):
        _wire_login(monkeypatch)
        monkeypatch.setattr(Config, 'AUTH_LOGIN_FAILURE_LIMIT_ENABLED', False)
        for _ in range(10):
            assert _login(client).status_code == 401

    def test_config_thresholds_adjustable(self, client, monkeypatch):
        _wire_login(monkeypatch)
        monkeypatch.setattr(Config, 'AUTH_LOGIN_FAILURE_MAX_ATTEMPTS', 2)
        monkeypatch.setattr(Config, 'AUTH_LOGIN_FAILURE_LOCKOUT_SECONDS', 10.0)
        assert _login(client).status_code == 401
        assert _login(client).status_code == 401
        resp = _login(client)
        assert resp.status_code == 429
        assert 1 <= int(resp.headers['Retry-After']) <= 10

    def test_login_failure_key_normalizes_account_and_ip(self, monkeypatch):
        class _Req:
            headers = {'x-forwarded-for': ' 10.1.2.3 , 10.9.9.9'}
            client = type('C', (), {'host': '172.18.0.1'})()

        assert login_failure_key(' Alice ', _Req()) == 'login:alice:172.18.0.1'
        monkeypatch.setattr(Config, 'RATE_LIMIT_TRUST_FORWARDED_FOR', True)
        # trust=true 取最右侧（最近可信跳），忽略客户端伪造首跳
        assert login_failure_key('alice', _Req()) == 'login:alice:10.9.9.9'
        # 规范账号提供时作为账号维度
        assert login_failure_key('alice@example.com', _Req(), 'uid:7') == (
            'login:uid:7:10.9.9.9')

    def test_forwarded_for_rightmost_hop_ignores_spoofed_left(self, client, monkeypatch):
        _wire_login(monkeypatch)
        monkeypatch.setattr(Config, 'RATE_LIMIT_TRUST_FORWARDED_FOR', True)
        # 客户端伪造不同首跳、真实最右 IP 相同 → 仍共享同一限流桶
        for i in range(5):
            resp = _login(client, headers={
                'X-Forwarded-For': f'1.2.3.{i}, 10.0.0.9'})
            assert resp.status_code == 401
        resp = _login(client, headers={'X-Forwarded-For': '9.9.9.9, 10.0.0.9'})
        assert resp.status_code == 429
        # 另一个最右 IP 不受影响
        assert _login(client, password='correct-pass', headers={
            'X-Forwarded-For': '10.0.0.10'}).status_code == 200

    def test_nginx_config_overrides_forwarded_for_with_remote_addr(self):
        from pathlib import Path
        root = Path(__file__).resolve().parents[3]
        for rel in ('docker/nginx-frontend.conf',
                    'docker/nginx-frontend.conf.template'):
            text = (root / rel).read_text(encoding='utf-8')
            active = [ln.strip() for ln in text.splitlines()
                      if ln.strip() and not ln.strip().startswith('#')]
            assert 'proxy_set_header X-Forwarded-For $remote_addr;' in active, rel
            assert not any('X-Forwarded-For $proxy_add_x_forwarded_for' in ln
                           for ln in active), rel

    def test_canonical_account_key_merges_username_and_email_aliases(
            self, client, monkeypatch):
        """用户名 / 邮箱别名解析到同一 user_id → 共享失败计数与锁定。"""
        def fake_login(user, pwd):
            if user in ('alice', 'alice@example.com') and pwd == 'good-pass':
                return {'access_token': 'tk', 'token_type': 'Bearer',
                        'user': {'id': 42, 'username': 'alice'}}
            raise ValueError('用户名或密码错误')

        monkeypatch.setattr(AuthService, 'login_with_password', staticmethod(fake_login))
        monkeypatch.setattr(
            AuthService, 'resolve_login_account_identifier',
            staticmethod(lambda ident: (
                'uid:42' if ident in ('alice', 'alice@example.com') else '')))

        for _ in range(3):
            assert _login(client, username='alice').status_code == 401
        for _ in range(2):
            assert _login(client, username='alice@example.com').status_code == 401
        # 规范账号累计 5 次失败已锁定：两个别名第 6 次起均 429
        assert _login(client, username='alice').status_code == 429
        assert _login(client, username='alice@example.com').status_code == 429

    def test_success_via_alias_clears_canonical_failures(self, client, monkeypatch):
        def fake_login(user, pwd):
            if user in ('alice', 'alice@example.com') and pwd == 'good-pass':
                return {'access_token': 'tk', 'token_type': 'Bearer',
                        'user': {'id': 42, 'username': 'alice'}}
            raise ValueError('用户名或密码错误')

        monkeypatch.setattr(AuthService, 'login_with_password', staticmethod(fake_login))
        monkeypatch.setattr(
            AuthService, 'resolve_login_account_identifier',
            staticmethod(lambda ident: (
                'uid:42' if ident in ('alice', 'alice@example.com') else '')))

        for _ in range(4):
            assert _login(client, username='alice').status_code == 401
        assert _login(client, username='alice@example.com',
                      password='good-pass').status_code == 200
        # 成功清零后重新累计：4 次 401 未锁，第 5 次 401 锁，第 6 次 429
        for _ in range(4):
            assert _login(client, username='alice').status_code == 401
        assert _login(client, username='alice@example.com').status_code == 401
        assert _login(client, username='alice').status_code == 429

    def test_unresolved_account_falls_back_to_identifier_key(
            self, client, monkeypatch):
        """不存在用户解析不到 uid → 回退 lower(identifier)，不同标识互不影响。"""
        _wire_login(monkeypatch)
        for _ in range(5):
            assert _login(client, username='ghost').status_code == 401
        assert _login(client, username='ghost').status_code == 429
        assert _login(client, username='ghost2').status_code == 401

    def test_resolve_login_account_identifier_uses_existing_rpcs(self, monkeypatch):
        import json
        monkeypatch.setattr(
            AuthService, 'resolve_login_account_identifier',
            _REAL_RESOLVE_LOGIN_ACCOUNT)

        class _Stub:
            def __init__(self, by_username=None, list_items=None):
                self.by_username = by_username
                self.list_items = list_items or []

            def GetUserByUsername(self, req):
                data = self.by_username.get(req.username) if self.by_username else None
                return type('R', (), {
                    'success': data is not None,
                    'data': json.dumps(data) if data is not None else '',
                })()

            def ListUsers(self, req):
                return type('R', (), {
                    'success': True,
                    'data': json.dumps({'items': self.list_items}),
                })()

        import api_gateway.infrastructure.grpc_proxies as proxies_pkg
        stub = _Stub(
            by_username={'alice': {'id': 42}, 'emp001': {'id': 7}},
            list_items=[{'id': 42, 'username': 'alice',
                         'email': 'alice@example.com'}],
        )
        monkeypatch.setattr(proxies_pkg, 'auth_config_service',
                            type('P', (), {'stub': stub})())

        assert AuthService.resolve_login_account_identifier('alice') == 'uid:42'
        assert AuthService.resolve_login_account_identifier('emp001') == 'uid:7'
        assert AuthService.resolve_login_account_identifier(
            'alice@example.com') == 'uid:42'
        assert AuthService.resolve_login_account_identifier('nobody') == ''
        assert AuthService.resolve_login_account_identifier('') == ''
