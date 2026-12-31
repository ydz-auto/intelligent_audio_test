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


def test_default_thresholds_are_owner_confirmed_values():
    """owner 已确认的默认阈值：身份 50rps/burst100、IP 150rps/burst300 不得被放宽。"""
    from api_gateway.config.config import Config
    assert float(Config.RATE_LIMIT_DEFAULT_RATE) == 50.0
    assert int(Config.RATE_LIMIT_DEFAULT_BURST) == 100
    assert float(Config.RATE_LIMIT_IP_RATE) == 150.0
    assert int(Config.RATE_LIMIT_IP_BURST) == 300


def test_identity_bucket_shared_across_endpoints_same_token():
    """同一 Bearer token 的身份桶跨接口共享（默认统一阈值，不按 endpoint 分桶）。"""
    app = FastAPI()

    @app.get('/a')
    def a():
        return {'ok': True}

    @app.get('/b')
    def b():
        return {'ok': True}

    app.add_middleware(
        RateLimitMiddleware, enabled=True, default_rate=0.001,
        default_burst=2, ip_rate=1000.0, ip_burst=1000,
        exempt_prefixes=(), honor_system_option=False,
    )
    client = TestClient(app)
    headers = {'Authorization': 'Bearer same-token'}
    assert client.get('/a', headers=headers).status_code == 200
    assert client.get('/a', headers=headers).status_code == 200
    # /a 已耗尽同一身份桶 → /b 直接 429；换 token 有独立桶
    assert client.get('/b', headers=headers).status_code == 429
    assert client.get(
        '/b', headers={'Authorization': 'Bearer other-token'}
    ).status_code == 200


def test_burst_200_immediate_hits_identity_bucket_expected():
    """20 并发 × 200 请求无间隔：默认身份桶 burst100 打满后 429 属预期。"""
    limiter = TokenBucketLimiter()
    specs = [('id:admin', 50.0, 100)]
    now = 1000.0
    allowed = sum(1 for _ in range(200) if limiter.check_many(specs, now=now)[0])
    assert allowed == 100

    # 按真实节拍 50rps（200 次分布在 4s 内）全部放行
    limiter.reset()
    allowed = sum(
        1 for i in range(200)
        if limiter.check_many(specs, now=1000.0 + i / 50.0)[0]
    )
    assert allowed == 200


def test_fast_endpoint_burst_depletes_shared_bucket_for_next_endpoint():
    """快接口 200 请求 <1s 打满身份桶后，紧随其后的快接口继续 429（QA 观测模型）。"""
    limiter = TokenBucketLimiter()
    specs = [('id:u', 50.0, 100), ('ip:127.0.0.1', 150.0, 300)]
    # 200 请求 1s 内到达：可用约 burst + 期间补充（100 + 50*1）
    allowed_first = sum(
        1 for i in range(200)
        if limiter.check_many(specs, now=100.0 + i * 0.005)[0]
    )
    assert 145 <= allowed_first <= 152
    # 桶已接近耗尽，下一接口 200 请求 0.4s 内只放行补充量（<40）
    allowed_next = sum(
        1 for i in range(200)
        if limiter.check_many(specs, now=101.0 + i * 0.002)[0]
    )
    assert allowed_next < 40


def test_refill_caps_at_burst():
    limiter = TokenBucketLimiter()
    assert limiter.check_many([('k', 10.0, 3)], now=0.0)[0] is True
    # 长时间空闲后 token 最多补回 burst（3），本次消费后剩余 2
    allowed, _ra, burst, remaining = limiter.check_many(
        [('k', 10.0, 3)], now=1000.0)
    assert allowed is True and burst == 3 and remaining == 2
