# -*- coding: utf-8 -*-
"""安全黑盒测试夹具：仅隔离测试库栈，自建 qa_sec_<ts> 前缀账号并在结束时清理。"""
import secrets
import time

import pytest

from tests.security import sec_helpers as H
from tests.security import stack_guard as G


@pytest.fixture(scope='session')
def stack():
    # 唯一护栏实现见 stack_guard：仅允许回环地址上的隔离测试库栈
    # （intelligent_audio_test_test）；共享业务库永不豁免（INT-246）。
    # 非本机隔离栈需显式 SEC_ALLOW_NON_LOCAL_HOST=1，数据库隔离校验仍生效。
    return G.guarded_stack(H)


@pytest.fixture(scope='session')
def accounts(stack):
    if not H.ADMIN_PASSWORD:
        pytest.skip(
            '未设置 SEC_ADMIN_PASSWORD：请 export 本地 dev 隔离栈引导账号口令'
            '（对应 docker/.env 的 DEV_DEFAULT_USERNAME / DEV_DEFAULT_PASSWORD，'
            '仅用于本地隔离测试栈）；套件不内置任何明文口令')
    admin_token = H.login(H.ADMIN_USER, H.ADMIN_PASSWORD)
    prefix = f'qa_sec_pytest_{int(time.time())}'
    roles = {}
    created = {}
    try:
        st, r = H.call('GET', '/api/v1/auth/roles', admin_token)
        if st == 200:
            for role in r.json().get('data', {}).get('roles', []):
                roles[role['name']] = role['id']
        for suffix, role_name in (('tester_a', 'tester'),
                                  ('tester_b', 'tester'),
                                  ('guest', 'guest'),
                                  ('device', 'device_admin')):
            username = f'{prefix}_{suffix}'
            pw = secrets.token_urlsafe(12)
            st, r = H.call('POST', '/api/v1/auth/users', admin_token, json={
                'username': username, 'email': f'{username}@qa.local',
                'password': pw, 'role_id': roles.get(role_name, 0),
            })
            if st != 201:
                raise RuntimeError(f'create {suffix} failed: HTTP {st}')
            uid = r.json()['data']['user_id']
            created[suffix] = {
                'username': username, 'password': pw, 'user_id': uid,
                'role_name': role_name,
                'token': None,
            }

        def token(name):
            acc = created[name]
            if acc['token'] is None:
                acc['token'] = H.login(acc['username'], acc['password'])
            return acc['token']

        ctx = {
            'prefix': prefix,
            'admin_token': admin_token,
            'accounts': created,
            'role_ids': roles,
            'token': token,
        }
        yield ctx
    finally:
        # 清理本轮自建账号（管理员软删）；建号中途失败也走这里，避免脏账号残留
        for acc in created.values():
            try:
                H.call('DELETE', f'/api/v1/auth/users/{acc["user_id"]}',
                       admin_token)
            except Exception:  # noqa: BLE001
                pass
