# -*- coding: utf-8 -*-
"""企业统一认证 OAuth 回调 → UUID 识别用户 + 挂载工号账号（网关侧单测）。"""
import json
import os
import tempfile

import pytest

os.environ.setdefault('DATABASE_URL',
                      'sqlite:///' + tempfile.mkdtemp(prefix='entoauth_')
                      + '/gw.db')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

from api_gateway.application.services.auth.auth_service import AuthService
from api_gateway.domain.value_objects.auth_value_objects import UserInfo
from shared.proto import auth_service_pb2 as auth_pb
from api_gateway.application.services.auth.oauth_provider_service import (
    PRESET_HUAWEI_SLUG as PRESET_SLUG,
)


class _RecordingStub:
    def __init__(self, responses):
        self._responses = responses
        self.calls = []

    def __getattr__(self, name):
        def _call(req):
            self.calls.append((name, req))
            preset = self._responses[name]
            if isinstance(preset, list):
                return preset.pop(0) if len(preset) > 1 else preset[0]
            if callable(preset):
                return preset(req)
            return preset
        return _call


def _install_stub(monkeypatch, responses):
    stub = _RecordingStub(responses)
    proxy = type('P', (), {'stub': stub})()
    import api_gateway.infrastructure.grpc_proxies as proxies_pkg
    monkeypatch.setattr(proxies_pkg, 'auth_config_service', proxy)
    import api_gateway.application.services.auth.management_common as mc
    monkeypatch.setattr(mc, 'auth_config_service', proxy)
    return stub


def _ok(data):
    return auth_pb.AuthResponse(
        success=True, message='ok',
        data=data if isinstance(data, str) else json.dumps(data))


def _fail(message='失败', error_code=''):
    data = json.dumps({'error_code': error_code}) if error_code else ''
    return auth_pb.AuthResponse(success=False, message=message, data=data)


def _user_row(user_id=9, username='w60085971', enterprise_uuid=''):
    return json.dumps({
        'id': user_id, 'username': username, 'role_id': 2,
        'role_name': 'guest', 'permissions': [], 'is_active': True,
        'enterprise_uuid': enterprise_uuid,
    })


class TestEnterpriseUuidOAuthFlow:

    def test_existing_uuid_user_attaches_current_account(self, monkeypatch):
        stub = _install_stub(monkeypatch, {
            'GetUserByOAuth': _ok(_user_row(
                user_id=7, username='w60085971',
                enterprise_uuid='uuid-100')),
            'AttachEnterpriseIdentity': _ok({}),
        })
        user = AuthService._find_or_create_user(
            UserInfo(username='z00951077', external_id='uuid-100'),
            provider=PRESET_SLUG)
        assert user.id == 7
        attach = [req for name, req in stub.calls
                  if name == 'AttachEnterpriseIdentity']
        assert len(attach) == 1
        assert attach[0].user_id == 7
        assert attach[0].enterprise_uuid == 'uuid-100'
        assert attach[0].account == 'z00951077'
        assert 'CreateUser' not in [name for name, _ in stub.calls]

    def test_legacy_preset_username_merge_binds_uuid(self, monkeypatch):
        stub = _install_stub(monkeypatch, {
            'GetUserByOAuth': _fail('用户不存在'),
            'GetUserByUsername': _ok(_user_row(
                user_id=5, username='y30013820', enterprise_uuid='')),
            'AttachEnterpriseIdentity': _ok({}),
        })
        user = AuthService._find_or_create_user(
            UserInfo(username='y30013820', external_id='uuid-200'),
            provider=PRESET_SLUG)
        assert user.id == 5
        attach = [req for name, req in stub.calls
                  if name == 'AttachEnterpriseIdentity']
        assert len(attach) == 1
        assert attach[0].user_id == 5
        assert attach[0].enterprise_uuid == 'uuid-200'
        assert attach[0].account == 'y30013820'
        assert 'CreateUser' not in [name for name, _ in stub.calls]

    def test_new_oauth_user_created_with_uuid(self, monkeypatch):
        stub = _install_stub(monkeypatch, {
            'GetUserByOAuth': _fail('用户不存在'),
            'GetUserByUsername': _fail('用户不存在'),
            'CreateUser': _ok({'user_id': 88}),
            'GetUser': _ok(_user_row(
                user_id=88, username='s00837617',
                enterprise_uuid='uuid-300')),
        })
        user = AuthService._find_or_create_user(
            UserInfo(username='s00837617', email='s@x.com',
                     external_id='uuid-300'),
            provider=PRESET_SLUG)
        assert user.id == 88
        creates = [req for name, req in stub.calls if name == 'CreateUser']
        assert len(creates) == 1
        assert creates[0].enterprise_uuid == 'uuid-300'
        assert creates[0].oauth_subject == 'uuid-300'
        assert creates[0].username == 's00837617'

    def test_username_bound_to_other_uuid_not_merged(self, monkeypatch):
        """同名工号已绑定其他 UUID：不合并，降级新用户名建号。"""
        stub = _install_stub(monkeypatch, {
            'GetUserByOAuth': _fail('用户不存在'),
            'GetUserByUsername': _ok(_user_row(
                user_id=6, username='w60085971',
                enterprise_uuid='uuid-old')),
            'CreateUser': [
                _fail('用户名已存在: w60085971', 'USERNAME_DUPLICATED'),
                _ok({'user_id': 99}),
            ],
            'GetUser': _ok(_user_row(
                user_id=99, username=f'{PRESET_SLUG}_w60085971',
                enterprise_uuid='uuid-new')),
        })
        user = AuthService._find_or_create_user(
            UserInfo(username='w60085971', external_id='uuid-new'),
            provider=PRESET_SLUG)
        assert user.id == 99
        assert user.username == f'{PRESET_SLUG}_w60085971'
        creates = [req for name, req in stub.calls if name == 'CreateUser']
        assert [r.username for r in creates] == ['w60085971',
                                                 f'{PRESET_SLUG}_w60085971']
        assert all(r.enterprise_uuid == 'uuid-new' for r in creates)
