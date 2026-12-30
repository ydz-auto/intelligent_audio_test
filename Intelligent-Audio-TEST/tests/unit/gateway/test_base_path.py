# -*- coding: utf-8 -*-
"""上下文根 / 子路径部署（BASE_PATH）纯函数与链路单测。"""
import os

os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

from shared.utils.base_path import (  # noqa: E402
    normalize_base_path,
    request_base_path,
    with_base_path,
    with_base_path_url,
)


class _Req:
    def __init__(self, headers=None, query_params=None, url=None):
        self.headers = headers or {}
        self.query_params = query_params or {}
        self.url = url


def test_normalize_base_path():
    assert normalize_base_path(None) == ''
    assert normalize_base_path('') == ''
    assert normalize_base_path('/') == ''
    assert normalize_base_path('/agent/') == '/agent'
    assert normalize_base_path('agent') == '/agent'
    assert normalize_base_path('/a//b/') == '/a/b'
    # 非法字符/穿越拒绝
    assert normalize_base_path('/../etc') == ''
    assert normalize_base_path('/a b') == ''
    assert normalize_base_path('/a?x=1') == ''


def test_with_base_path_idempotent_and_absolute_untouched():
    assert with_base_path('/api/v1/tasks', '/agent') == '/agent/api/v1/tasks'
    assert with_base_path('/agent/api/v1/tasks', '/agent') == '/agent/api/v1/tasks'
    assert with_base_path('https://x/a', '/agent') == 'https://x/a'
    assert with_base_path('/api/v1/tasks', '') == '/api/v1/tasks'


def test_with_base_path_url():
    assert with_base_path_url('https://host', '/agent') == 'https://host/agent'
    assert with_base_path_url('https://host/', '/agent') == 'https://host/agent'
    assert (
        with_base_path_url('https://host/agent', '/agent')
        == 'https://host/agent'
    )
    assert (
        with_base_path_url('https://host/agent/api/v1', '/agent')
        == 'https://host/agent/api/v1'
    )
    assert with_base_path_url('https://host:8000', '') == 'https://host:8000'


def test_request_base_path_config_first_then_header(monkeypatch):
    monkeypatch.delenv('BASE_PATH', raising=False)
    req = _Req(headers={'x-forwarded-prefix': '/agent'})
    assert request_base_path(req) == '/agent'
    # 显式配置优先于请求头
    assert request_base_path(req, '/configured') == '/configured'
    # 非法头被忽略
    bad = _Req(headers={'x-forwarded-prefix': '//evil'})
    assert request_base_path(bad) == ''


def test_site_status_api_base_url_includes_base_path(monkeypatch):
    from api_gateway.application.services.site_status_service import (
        SiteStatusService,
    )

    monkeypatch.setenv('BASE_PATH', '/agent')
    req = _Req(headers={
        'x-forwarded-proto': 'https',
        'x-forwarded-host': 'host.example',
    })
    resp = SiteStatusService.get_site_status(req)
    data = resp[0]['data']
    assert data['server_address'] == 'https://host.example'
    assert data['api_base_url'] == 'https://host.example/agent/api/v1'


def test_skill_resolve_base_url_appends_base_path(monkeypatch):
    from api_gateway.application.services.mcp.skill_package import (
        resolve_base_url,
    )

    monkeypatch.setenv('BASE_PATH', '/agent')
    # Origin/Host 兜底补前缀
    req = _Req(headers={'Origin': 'https://host.example'})
    assert resolve_base_url(req) == 'https://host.example/agent'
    # 显式 base_url 已带前缀时不重复
    req2 = _Req(query_params={'base_url': 'https://host.example/agent/'})
    assert resolve_base_url(req2) == 'https://host.example/agent'


def test_oauth_frontend_base_includes_base_path(monkeypatch):
    from api_gateway.config.config import Config
    from api_gateway.routes import oauth_bp

    monkeypatch.setenv('BASE_PATH', '/agent')
    monkeypatch.setattr(Config, 'BASE_PATH', '/agent')
    monkeypatch.setattr(Config, 'OAUTH_REDIRECT_BASE', 'https://host.example')
    assert oauth_bp._frontend_base() == 'https://host.example/agent'
    assert oauth_bp._callback_redirect_uri('demo') == (
        'https://host.example/agent/api/v1/auth/oauth/demo/callback'
    )
    # 配置本身已含前缀时幂等
    monkeypatch.setattr(
        Config, 'OAUTH_REDIRECT_BASE', 'https://host.example/agent')
    assert oauth_bp._frontend_base() == 'https://host.example/agent'
