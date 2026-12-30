# -*- coding: utf-8 -*-
"""实机门禁公共契约单测：平台版本标记与 AUTH_MODE 登录门控。

覆盖：
1. 平台版本回落：BaseConfig.PLATFORM_VERSION 为空/环境变量为空时统一回落
   V10.11.2（避免 /health 版本比对与隔离栈健康检查只剩旧版本集合）；
2. docker/run_stack_iso.py 版本集合包含当前版本并拒绝其它版本；
3. tests/api/conftest.py `_login_bearer_token` 的 AUTH_MODE 门控：
   off 不登录、prod 拒绝、dev 仅隔离栈且凭据只来自环境变量/显式参数、
   登录失败显式报错且没有 dev_user 弱口令回退；
4. compose api_gateway/agent_service 透传 PLATFORM_VERSION。
"""
import base64
import importlib.util
import os

import pytest
import yaml

os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')
os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
_ISO_SCRIPT = os.path.join(PROJECT_ROOT, 'docker', 'run_stack_iso.py')

import tests.api.conftest as api_conftest  # noqa: E402


def _load_iso_module():
    spec = importlib.util.spec_from_file_location(
        'unit_live_gates_run_stack_iso', _ISO_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


iso = _load_iso_module()


# ---------------------------------------------------------------- 版本标记

class TestPlatformVersionFallback:
    def test_api_marker_non_empty_and_matches_resolver(self):
        assert api_conftest._PLATFORM_MARKER
        assert api_conftest._PLATFORM_MARKER == api_conftest._platform_version()

    def test_api_marker_empty_config_and_env_falls_back(self, monkeypatch):
        from shared.infrastructure.config import BaseConfig
        monkeypatch.setattr(BaseConfig, 'PLATFORM_VERSION', '')
        monkeypatch.setenv('PLATFORM_VERSION', '')
        assert api_conftest._platform_version() == 'V10.11.2'

    def test_api_marker_uses_valid_config_or_env(self, monkeypatch):
        from shared.infrastructure.config import BaseConfig
        monkeypatch.setattr(BaseConfig, 'PLATFORM_VERSION', 'V10.99.0')
        monkeypatch.setenv('PLATFORM_VERSION', 'V10.88.0')
        assert api_conftest._platform_version() == 'V10.99.0'

        monkeypatch.setattr(BaseConfig, 'PLATFORM_VERSION', '')
        assert api_conftest._platform_version() == 'V10.88.0'

    def test_iso_version_fallback_and_accepted_set(self, monkeypatch):
        from shared.infrastructure.config import BaseConfig
        monkeypatch.setattr(BaseConfig, 'PLATFORM_VERSION', '')
        monkeypatch.setenv('PLATFORM_VERSION', '')
        assert iso.resolve_current_platform_version() == 'V10.11.2'

        monkeypatch.setattr(BaseConfig, 'PLATFORM_VERSION', 'V10.77.0')
        assert iso.resolve_current_platform_version() == 'V10.77.0'
        assert 'V9.7.31' in iso._ACCEPTED_PLATFORM_VERSIONS
        assert 'V9.7.10' in iso._ACCEPTED_PLATFORM_VERSIONS
        assert iso._CURRENT_PLATFORM_VERSION in iso._ACCEPTED_PLATFORM_VERSIONS
        assert iso._CURRENT_PLATFORM_VERSION != ''

    def test_iso_api_test_container_grpc_port_matches_compose(self):
        with open(os.path.join(PROJECT_ROOT, 'docker', 'docker-compose.yml'),
                  encoding='utf-8') as fh:
            compose = yaml.safe_load(fh)
        env_lines = compose['services']['api_test_service']['environment']
        assert 'GRPC_PORT=51071' in env_lines
        assert iso.API_TEST_CONTAINER_GRPC_PORT == 51071

    def test_compose_passes_platform_version_to_health_services(self):
        with open(os.path.join(PROJECT_ROOT, 'docker', 'docker-compose.yml'),
                  encoding='utf-8') as fh:
            compose = yaml.safe_load(fh)
        for service in ('api_gateway', 'agent_service'):
            assert 'PLATFORM_VERSION=${PLATFORM_VERSION:-V10.11.2}' in \
                compose['services'][service]['environment']


class _HealthCtx:
    def __init__(self, payload):
        self.status = 200
        self._payload = payload

    def read(self):
        import json
        return json.dumps(self._payload).encode('utf-8')

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _HealthOpener:
    def __init__(self, payload):
        self._payload = payload

    def open(self, url, timeout=None):
        if self._payload is None:
            raise OSError('unreachable')
        return _HealthCtx(self._payload)


class TestIsoHttpHealthVersion:
    def _probe(self, monkeypatch, payload):
        import urllib.request
        monkeypatch.setattr(
            urllib.request, 'build_opener',
            lambda handlers=None: _HealthOpener(payload))
        return iso._http_health(7500)

    def test_accepts_current_and_legacy_versions(self, monkeypatch):
        assert self._probe(
            monkeypatch, {'version': iso._CURRENT_PLATFORM_VERSION}) is True
        assert self._probe(monkeypatch, {'version': 'V9.7.31'}) is True
        assert self._probe(monkeypatch, {'version': 'V9.7.10'}) is True

    def test_rejects_other_version_and_accepts_healthy_status(
            self, monkeypatch):
        assert self._probe(monkeypatch, {'version': 'V8.0.0'}) is False
        assert self._probe(monkeypatch, {'status': 'healthy'}) is True
        assert self._probe(monkeypatch, {'status': 'down'}) is False
        assert self._probe(monkeypatch, None) is False


# ---------------------------------------------------------------- 登录门控

class _Resp:
    def __init__(self, status_code=200, body=None, text=''):
        self.status_code = status_code
        self._body = body
        self.text = text
        self.headers = (
            {'content-type': 'application/json'} if body is not None else {})

    def json(self):
        return self._body


class _FakeClient:
    def __init__(self, mode='dev', key_resp=None, login_resp=None):
        self.calls = []
        self._mode = mode
        self._key_resp = key_resp or _Resp(500, text='unused')
        self._login_resp = login_resp or _Resp(500, text='unused')

    def get(self, path):
        self.calls.append(('GET', path))
        if path == '/auth/mode':
            if isinstance(self._mode, Exception):
                raise self._mode
            return _Resp(200, {'auth_mode': self._mode})
        if path == '/auth/login/encryption-key':
            if isinstance(self._key_resp, Exception):
                raise self._key_resp
            return self._key_resp
        raise AssertionError(f'unexpected GET {path}')

    def post(self, path, data=None):
        self.calls.append(('POST', path, data))
        if isinstance(self._login_resp, Exception):
            raise self._login_resp
        return self._login_resp


def _isolated_health(*args, **kwargs):
    return _Resp(200, {'database': 'intelligent_audio_test_test'})


def _shared_health(*args, **kwargs):
    return _Resp(200, {'database': 'intelligent_audio_test'})


@pytest.fixture(scope='module')
def _rsa_public_pem():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    return pem, key


class TestLoginBearerTokenGate:
    def test_off_mode_returns_empty_without_login_attempt(self, monkeypatch):
        monkeypatch.setenv('DEV_DEFAULT_USERNAME', 'admin')
        monkeypatch.setenv('DEV_DEFAULT_PASSWORD', 'admin123')
        client = _FakeClient(mode='off')

        def _no_health(*a, **k):
            raise AssertionError('off 模式不应请求 /health 或登录')

        token = api_conftest._login_bearer_token(
            client, health_url='http://x/health', http_get=_no_health)
        assert token == ''
        assert client.calls == [('GET', '/auth/mode')]

    def test_prod_mode_fails_without_login_attempt(self, monkeypatch):
        monkeypatch.setenv('DEV_DEFAULT_USERNAME', 'admin')
        monkeypatch.setenv('DEV_DEFAULT_PASSWORD', 'admin123')
        client = _FakeClient(mode='prod')
        with pytest.raises(pytest.fail.Exception) as exc:
            api_conftest._login_bearer_token(
                client, health_url='http://x/health',
                http_get=_isolated_health)
        assert 'AUTH_MODE=prod' in str(exc.value)
        assert client.calls == [('GET', '/auth/mode')]

    def test_invalid_mode_fails(self, monkeypatch):
        client = _FakeClient(mode='staging')
        with pytest.raises(pytest.fail.Exception) as exc:
            api_conftest._login_bearer_token(
                client, health_url='http://x/health',
                http_get=_isolated_health)
        assert '非法 auth_mode' in str(exc.value)
        assert ('GET', '/auth/login/encryption-key') not in client.calls

    def test_mode_endpoint_error_fails(self):
        client = _FakeClient(mode=RuntimeError('connection refused'))
        with pytest.raises(pytest.fail.Exception) as exc:
            api_conftest._login_bearer_token(
                client, health_url='http://x/health',
                http_get=_isolated_health)
        assert 'AUTH_MODE 探测失败' in str(exc.value)

    def test_dev_non_isolated_stack_fails_before_credentials(self, monkeypatch):
        monkeypatch.setenv('DEV_DEFAULT_USERNAME', 'admin')
        monkeypatch.setenv('DEV_DEFAULT_PASSWORD', 'admin123')
        client = _FakeClient(mode='dev')
        with pytest.raises(pytest.fail.Exception) as exc:
            api_conftest._login_bearer_token(
                client, health_url='http://x/health',
                http_get=_shared_health)
        assert '仅允许隔离测试库' in str(exc.value)
        assert ('GET', '/auth/login/encryption-key') not in client.calls
        assert not any(c[0] == 'POST' for c in client.calls)

    def test_dev_missing_credentials_fails_without_login(self, monkeypatch):
        monkeypatch.delenv('DEV_DEFAULT_USERNAME', raising=False)
        monkeypatch.delenv('DEV_DEFAULT_PASSWORD', raising=False)
        client = _FakeClient(mode='dev')
        with pytest.raises(pytest.fail.Exception) as exc:
            api_conftest._login_bearer_token(
                client, health_url='http://x/health',
                http_get=_isolated_health)
        assert 'DEV_DEFAULT_USERNAME' in str(exc.value)
        assert ('GET', '/auth/login/encryption-key') not in client.calls
        assert not any(c[0] == 'POST' for c in client.calls)

    def test_dev_success_uses_env_credentials_once(self, monkeypatch,
                                                   _rsa_public_pem):
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding

        pem, private_key = _rsa_public_pem
        monkeypatch.setenv('DEV_DEFAULT_USERNAME', 'qa-admin')
        monkeypatch.setenv('DEV_DEFAULT_PASSWORD', 'qa-secret-123')
        client = _FakeClient(
            mode='dev',
            key_resp=_Resp(200, {'enabled': True, 'kid': 'k1',
                                 'public_key': pem}),
            login_resp=_Resp(200, {'access_token': 'tok-1'}))

        token = api_conftest._login_bearer_token(
            client, health_url='http://x/health',
            http_get=_isolated_health)
        assert token == 'tok-1'
        login_calls = [c for c in client.calls if c[0] == 'POST']
        assert len(login_calls) == 1
        data = login_calls[0][2]
        assert data['username'] == 'qa-admin'
        assert data['encryption_key_id'] == 'k1'
        plain = private_key.decrypt(
            base64.b64decode(data['password_encrypted']),
            padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),
                         algorithm=hashes.SHA256(), label=None))
        assert plain == b'qa-secret-123'

    def test_dev_explicit_credentials_override_env(self, monkeypatch,
                                                   _rsa_public_pem):
        pem, _ = _rsa_public_pem
        monkeypatch.setenv('DEV_DEFAULT_USERNAME', 'env-user')
        monkeypatch.setenv('DEV_DEFAULT_PASSWORD', 'env-pass')
        client = _FakeClient(
            mode='dev',
            key_resp=_Resp(200, {'enabled': True, 'kid': 'k2',
                                 'public_key': pem}),
            login_resp=_Resp(200, {'data': {'token': 'tok-2'}}))

        token = api_conftest._login_bearer_token(
            client, health_url='http://x/health', http_get=_isolated_health,
            username='explicit-user', password='explicit-pass')
        assert token == 'tok-2'
        data = [c for c in client.calls if c[0] == 'POST'][0][2]
        assert data['username'] == 'explicit-user'

    def test_dev_login_failure_no_dev_user_fallback(self, monkeypatch,
                                                    _rsa_public_pem):
        pem, _ = _rsa_public_pem
        monkeypatch.setenv('DEV_DEFAULT_USERNAME', 'admin')
        monkeypatch.setenv('DEV_DEFAULT_PASSWORD', 'wrong-pass')
        client = _FakeClient(
            mode='dev',
            key_resp=_Resp(200, {'enabled': True, 'kid': 'k3',
                                 'public_key': pem}),
            login_resp=_Resp(401, text='invalid credentials'))

        with pytest.raises(pytest.fail.Exception) as exc:
            api_conftest._login_bearer_token(
                client, health_url='http://x/health',
                http_get=_isolated_health)
        assert 'HTTP 401' in str(exc.value)
        posts = [c for c in client.calls if c[0] == 'POST']
        assert len(posts) == 1, '不得再发 dev_user/dev_password 第二次登录'
        assert posts[0][2]['username'] == 'admin'

    def test_dev_encryption_disabled_fails(self, monkeypatch):
        monkeypatch.setenv('DEV_DEFAULT_USERNAME', 'admin')
        monkeypatch.setenv('DEV_DEFAULT_PASSWORD', 'admin123')
        client = _FakeClient(
            mode='dev',
            key_resp=_Resp(200, {'enabled': False}))
        with pytest.raises(pytest.fail.Exception) as exc:
            api_conftest._login_bearer_token(
                client, health_url='http://x/health',
                http_get=_isolated_health)
        assert 'enabled=false' in str(exc.value)
        assert not any(c[0] == 'POST' for c in client.calls)
