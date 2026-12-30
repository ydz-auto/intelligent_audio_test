# -*- coding: utf-8 -*-
"""Perf/韧性：网关通用接口限流（令牌桶）单测。

覆盖：
- TokenBucketLimiter 突发容量、超限拒绝与 Retry-After 估算、补充恢复；
- 中间件返回 429 + Retry-After + X-RateLimit-*，按 Bearer token 分桶、
  按 IP 聚合桶生效；
- 豁免路径（/health 等）与 RATE_LIMIT_ENABLED=false 整体关闭；
- 自定义接口分组规则（RATE_LIMIT_RULES）覆盖默认阈值。
"""
import os

os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api_gateway.rate_limit import RateLimitMiddleware, TokenBucketLimiter


def _app(**kwargs):
    app = FastAPI()

    @app.get('/ping')
    def ping():
        return {'ok': True}

    @app.get('/health')
    def health():
        return {'status': 'ok'}

    app.add_middleware(RateLimitMiddleware, **kwargs)
    return app


def test_token_bucket_burst_then_deny_and_refill():
    limiter = TokenBucketLimiter()
    specs = [('k', 10.0, 2)]
    assert limiter.check_many(specs, now=100.0)[0] is True
    assert limiter.check_many(specs, now=100.0)[0] is True
    allowed, retry_after, burst, remaining = limiter.check_many(specs, now=100.0)
    assert allowed is False
    assert burst == 2 and remaining == 0
    # 10 req/s -> 0.1s 后补满 1 个 token
    assert 0.0 < retry_after <= 0.11
    assert limiter.check_many(specs, now=100.11)[0] is True


def test_token_bucket_all_or_nothing_across_buckets():
    limiter = TokenBucketLimiter()
    # 身份桶充足、IP 桶不足：整体拒绝且不扣减身份桶
    specs = [('id', 100.0, 5), ('ip', 100.0, 1)]
    assert limiter.check_many(specs, now=0.0)[0] is True
    assert limiter.check_many(specs, now=0.0)[0] is False
    # IP 桶补充后，身份桶仍应有 4 个剩余（未被失败请求扣减）
    allowed, _ra, _b, remaining = limiter.check_many(
        [('id', 100.0, 5)], now=0.002)
    assert allowed and remaining == 3


def test_middleware_429_with_retry_after_and_token_isolation():
    app = _app(enabled=True, default_rate=0.001, default_burst=2,
               ip_rate=1000.0, ip_burst=1000,
               exempt_prefixes=('/health',), honor_system_option=False)
    client = TestClient(app)
    headers_a = {'Authorization': 'Bearer token-a'}
    headers_b = {'Authorization': 'Bearer token-b'}
    assert client.get('/ping', headers=headers_a).status_code == 200
    assert client.get('/ping', headers=headers_a).status_code == 200
    resp = client.get('/ping', headers=headers_a)
    assert resp.status_code == 429
    assert resp.headers.get('Retry-After')
    assert int(resp.headers['Retry-After']) >= 1
    assert resp.headers.get('X-RateLimit-Limit') == '2'
    body = resp.json()
    assert body['code'] == 429 and body['error'] == 'rate_limited'
    # 另一 token 拥有独立桶
    assert client.get('/ping', headers=headers_b).status_code == 200


def test_middleware_ip_bucket_blocks_many_tokens_same_ip():
    app = _app(enabled=True, default_rate=1000.0, default_burst=1000,
               ip_rate=0.001, ip_burst=1,
               exempt_prefixes=('/health',), honor_system_option=False)
    client = TestClient(app)
    assert client.get('/ping', headers={'Authorization': 'Bearer t1'}).status_code == 200
    resp = client.get('/ping', headers={'Authorization': 'Bearer t2'})
    assert resp.status_code == 429


def test_middleware_exempt_path_and_disabled_switch():
    app = _app(enabled=True, default_rate=0.001, default_burst=1,
               ip_rate=0.001, ip_burst=1,
               exempt_prefixes=('/health',), honor_system_option=False)
    client = TestClient(app)
    for _ in range(5):
        assert client.get('/health').status_code == 200

    off_app = _app(enabled=False, default_rate=0.001, default_burst=1,
                   ip_rate=0.001, ip_burst=1,
                   exempt_prefixes=('/health',), honor_system_option=False)
    off_client = TestClient(off_app)
    for _ in range(5):
        assert off_client.get('/ping').status_code == 200


def test_middleware_rule_overrides_default_limits():
    app = _app(enabled=True, default_rate=1000.0, default_burst=100,
               ip_rate=1000.0, ip_burst=100,
               exempt_prefixes=('/health',), honor_system_option=False,
               rules=[('GET', '/ping', 0.001, 1)])
    client = TestClient(app)
    assert client.get('/ping').status_code == 200
    assert client.get('/ping').status_code == 429
