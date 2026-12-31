# -*- coding: utf-8 -*-
"""Perf：网关/共享中间件纯 ASGI 化单测。

锁定：RateLimit / SecurityHeaders / AuthModeHeader / NamingAlias 改为纯 ASGI
后，对外行为与 BaseHTTPMiddleware 版本一致（响应头、query 别名、429 语义）。
"""
import os

os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

from fastapi import FastAPI, Request, Response
from fastapi.testclient import TestClient

from api_gateway.middleware import (
    AuthModeHeaderMiddleware,
    SecurityHeadersMiddleware,
)
from api_gateway.rate_limit import RateLimitMiddleware
from shared.utils.naming_middleware import NamingAliasMiddleware


def test_security_headers_added_and_existing_not_overwritten():
    app = FastAPI()

    @app.get('/plain')
    def plain():
        return {'ok': True}

    @app.get('/custom')
    def custom():
        return Response(
            content='{}', media_type='application/json',
            headers={'X-Frame-Options': 'DENY'},
        )

    app.add_middleware(SecurityHeadersMiddleware)
    client = TestClient(app)

    resp = client.get('/plain')
    assert resp.headers['x-content-type-options'] == 'nosniff'
    assert resp.headers['x-frame-options'] == 'SAMEORIGIN'
    assert resp.headers['referrer-policy'] == 'strict-origin-when-cross-origin'
    assert "default-src 'self'" in resp.headers['content-security-policy']

    # setdefault 语义：路由已显式设置的头不被覆盖
    resp_custom = client.get('/custom')
    assert resp_custom.headers['x-frame-options'] == 'DENY'
    assert resp_custom.headers['x-content-type-options'] == 'nosniff'


def test_security_headers_skip_csp_for_docs_paths():
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.get('/docs/anything')
    def docs_like():
        return {'ok': True}

    @app.get('/redoc/anything')
    def redoc_like():
        return {'ok': True}

    @app.get('/openapi.json')
    def openapi_like():
        return {'ok': True}

    app.add_middleware(SecurityHeadersMiddleware)
    client = TestClient(app)
    for path in ('/docs/anything', '/redoc/anything', '/openapi.json'):
        resp = client.get(path)
        assert 'content-security-policy' not in resp.headers, path
        assert resp.headers['x-content-type-options'] == 'nosniff'


def test_auth_mode_header_on_success_and_not_found():
    app = FastAPI()

    @app.get('/ok')
    def ok():
        return {'ok': True}

    app.add_middleware(AuthModeHeaderMiddleware, auth_mode='dev')
    client = TestClient(app)
    assert client.get('/ok').headers['x-auth-mode'] == 'dev'
    # 404 响应同样带认证模式提示头
    assert client.get('/missing').headers['x-auth-mode'] == 'dev'


def test_naming_alias_middleware_rewrites_query_string():
    app = FastAPI()

    @app.get('/echo')
    def echo(request: Request):
        return {'params': dict(request.query_params)}

    app.add_middleware(NamingAliasMiddleware)
    client = TestClient(app)

    params = client.get('/echo?taskId=5').json()['params']
    assert params.get('taskId') == '5'
    assert params.get('task_id') == '5'

    # 无 query 的请求原样透传
    assert client.get('/echo').json()['params'] == {}


def test_rate_limit_pure_asgi_returns_429_and_passes_through():
    app = FastAPI()

    @app.get('/ping')
    def ping():
        return {'ok': True}

    app.add_middleware(
        RateLimitMiddleware, enabled=True, default_rate=0.001, default_burst=1,
        ip_rate=1000.0, ip_burst=1000, exempt_prefixes=('/health',),
        honor_system_option=False,
    )
    client = TestClient(app)
    headers = {'Authorization': 'Bearer tok'}
    assert client.get('/ping', headers=headers).status_code == 200
    resp = client.get('/ping', headers=headers)
    assert resp.status_code == 429
    assert resp.json()['error'] == 'rate_limited'
    assert resp.headers.get('retry-after')
    assert resp.headers.get('x-ratelimit-limit') == '1'


def test_rate_limit_pure_asgi_disabled_passes_everything():
    app = FastAPI()

    @app.get('/ping')
    def ping():
        return {'ok': True}

    app.add_middleware(
        RateLimitMiddleware, enabled=False, default_rate=0.001,
        default_burst=1, ip_rate=0.001, ip_burst=1,
        exempt_prefixes=(), honor_system_option=False,
    )
    client = TestClient(app)
    for _ in range(5):
        assert client.get('/ping').status_code == 200
