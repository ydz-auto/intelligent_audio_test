# -*- coding: utf-8 -*-
"""V10.11.2 本地 Docker 测试栈黑盒安全回归（OWASP ASVS 攻击面抽样）。

仅访问 localhost：API 网关 15000、React 前端 15173、各服务直连端口。
只使用 qa_sec_ 前缀自建账号/资源并在 teardown 清理；不打印任何凭据/令牌。
已知缺陷用 xfail(strict=True) 锁定：修复后 XPASS 会迫使同步更新用例。
"""
import base64
import io
import json
import os
import secrets
import socket
import threading
import time
import uuid
import wave
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

import pytest
import requests

from tests.security import sec_helpers as H

PROTECTED = [
    ('GET', '/api/v1/auth/me'),
    ('GET', '/api/v1/auth/users'),
    ('POST', '/api/v1/auth/users'),
    ('GET', '/api/v1/auth/roles'),
    ('GET', '/api/v1/tasks'),
    ('GET', '/api/v1/testcases'),
    ('GET', '/api/v1/audios'),
    ('GET', '/api/v1/test-devices'),
    ('GET', '/api/v1/reports'),
    ('GET', '/api/v1/algorithm/definitions'),
    ('GET', '/api/v1/logs'),
    ('GET', '/api/v1/agent/sessions'),
    ('GET', '/api/v1/agent/skills'),
    ('GET', '/api/option/'),
    ('GET', '/api/option/secrets'),
    ('GET', '/api/v1/home/stats/summary'),
]


# ------------------------------------------------------------------ 认证与会话

def test_unauthenticated_returns_401(stack):
    for method, path in PROTECTED:
        st, _ = H.call(method, path)
        assert st == 401, f'{method} {path} -> {st}'
    st, _ = H.call('GET', '/api/v1/system/health')
    assert st == 200


def test_forged_jwt_variants_rejected(stack, accounts):
    now = int(time.time())
    guest_id = accounts['accounts']['guest']['user_id']
    admin_claims = {
        'user_id': guest_id, 'username': 'qa', 'role_id': 1,
        'permissions': ['*'], 'iat': now, 'exp': now + 3600,
    }
    real = accounts['token']('guest')
    parts = real.split('.')
    tampered_payload = json.loads(base64.urlsafe_b64decode(parts[1] + '=='))
    tampered_payload['permissions'] = ['*']
    tampered_payload['role_id'] = 1
    tampered = (parts[0] + '.' + H.b64u(json.dumps(
        tampered_payload, separators=(',', ':')).encode()) + '.' + parts[2])
    tokens = {
        'alg_none': H.forge_jwt(admin_claims, alg='none'),
        'bad_sig': H.forge_jwt(admin_claims, secret=secrets.token_hex(8)),
        'expired': H.forge_jwt({**admin_claims, 'iat': now - 7200,
                                'exp': now - 3600}, secret=secrets.token_hex(4)),
        'tampered': tampered,
        'empty': '',
    }
    for name, tok in tokens.items():
        for path in ('/api/v1/auth/me', '/api/v1/auth/users'):
            st, _ = H.call('GET', path, tok)
            assert st == 401, f'{name} {path} -> {st}'


def test_spoofed_identity_headers_do_not_escalate(stack, accounts):
    spoof = {'X-User-Id': '15', 'X-User-Is-Admin': 'true',
             'X-Username': 'admin', 'X-Tenant-Id': 'admin'}
    st, _ = H.call('GET', '/api/v1/auth/users', headers=spoof)
    assert st == 401
    st, _ = H.call('GET', '/api/v1/auth/users', accounts['token']('guest'),
                   headers=spoof)
    assert st == 403
    st, r = H.call('GET', '/api/v1/auth/me', accounts['token']('guest'),
                   headers=spoof)
    assert st == 200
    body = r.json()
    assert body['user_id'] == accounts['accounts']['guest']['user_id']
    assert '*' not in body['permissions']


def test_login_error_is_generic_no_enumeration(stack, accounts):
    acc = accounts['accounts']['tester_a']
    wrong_pw = secrets.token_urlsafe(16)
    r1 = H.S.post(f'{H.GATEWAY}/api/v1/auth/login', json={
        'username': acc['username'], **H.enc(wrong_pw)}, timeout=15)
    r2 = H.S.post(f'{H.GATEWAY}/api/v1/auth/login', json={
        'username': f'{accounts["prefix"]}_no_such_user',
        **H.enc(wrong_pw)}, timeout=15)
    assert r1.status_code == r2.status_code == 401
    j1, j2 = r1.json(), r2.json()
    assert j1.get('detail') == j2.get('detail')
    assert j1.get('code') == j2.get('code')


# ------------------------------------------------------------------ RBAC 纵向越权

def test_rbac_vertical_matrix(stack, accounts):
    admin_only = [
        ('GET', '/api/v1/auth/users', None),
        ('GET', '/api/v1/auth/roles', None),
        ('GET', '/api/v1/auth/oauth-providers', None),
        ('POST', '/api/v1/auth/users',
         {'username': f'{accounts["prefix"]}_x', 'email': 'x@qa.local',
          'password': secrets.token_urlsafe(16), 'role_id': 2}),
    ]
    for role in ('guest', 'tester_a', 'device'):
        tok = accounts['token'](role)
        for method, path, body in admin_only:
            kw = {'json': body} if body else {}
            st, _ = H.call(method, path, tok, **kw)
            assert st == 403, f'{role} {method} {path} -> {st}'

    guest = accounts['token']('guest')
    for path in ('/api/v1/tasks', '/api/v1/testcases', '/api/v1/audios',
                 '/api/v1/test-devices', '/api/v1/algorithm/definitions',
                 '/api/v1/agent/skills', '/api/v1/spl',
                 '/api/v1/benchmarks/ranking'):
        st, _ = H.call('GET', path, guest)
        assert st == 403, f'guest GET {path} -> {st}'

    device = accounts['token']('device')
    assert H.call('GET', '/api/v1/algorithm/definitions', device)[0] == 200
    assert H.call('POST', '/api/v1/algorithm/definitions', device,
                  json={'type': 'x', 'name': 'y'})[0] == 403
    assert H.call('GET', '/api/v1/tasks', device)[0] == 403
    assert H.call('GET', '/api/v1/logs', device)[0] == 403

    tester = accounts['token']('tester_a')
    assert H.call('GET', '/api/v1/tasks', tester)[0] == 200
    assert H.call('GET', '/api/v1/logs', tester)[0] == 200
    assert H.call('GET', '/api/v1/agent/skills', tester)[0] == 200


# ------------------------------------------------------------------ 横向 IDOR

def test_idor_private_testcase(stack, accounts):
    tok_a = accounts['token']('tester_a')
    tok_b = accounts['token']('tester_b')
    admin = accounts['admin_token']
    prefix = accounts['prefix']
    gid = tc_id = None
    try:
        st, r = H.call('POST', '/api/v1/groups', tok_a, json={
            'name': f'{prefix}_grp', 'algorithm_type': 'voice_llm'})
        assert st == 201, r.text[:120]
        gid = r.json()['data']['id']
        st, r = H.call('POST', '/api/v1/testcases', tok_a, json={
            'name': f'{prefix}_private_case', 'description': 'qa sec private',
            'algorithm_type': 'voice_llm', 'visibility': 'private',
            'group_id': gid})
        assert st == 201, r.text[:120]
        tc_id = r.json()['data']['id']

        assert H.call('GET', f'/api/v1/testcases/{tc_id}', tok_a)[0] == 200
        assert H.call('GET', f'/api/v1/testcases/{tc_id}', admin)[0] == 200
        assert H.call('GET', f'/api/v1/testcases/{tc_id}', tok_b)[0] == 404
        assert H.call('GET', f'/api/v1/testcases/{tc_id}',
                      accounts['token']('guest'))[0] == 403
        assert H.call('GET', f'/api/v1/testcases/{tc_id}',
                      accounts['token']('device'))[0] == 403
        # 非 owner 写/删不得成功（当前返回 HTTP 400 + body code 403）
        st, r = H.call('PUT', f'/api/v1/testcases/{tc_id}', tok_b,
                       json={'name': 'hijack'})
        assert st not in (200, 204) and r.json().get('code') in (403, 404)
        st, _ = H.call('DELETE', f'/api/v1/testcases/{tc_id}', tok_b)
        assert st not in (200, 204)
        st, r = H.call('GET', f'/api/v1/testcases?keyword={prefix}_private_case',
                       tok_b)
        assert st == 200 and r.json()['data']['total'] == 0
    finally:
        if tc_id:
            H.call('DELETE', f'/api/v1/testcases/{tc_id}', admin)
            H.call('POST', '/api/v1/testcases/purge', admin, json={'ids': [tc_id]})
        if gid:
            H.call('DELETE', f'/api/v1/groups/{gid}', admin)


def test_idor_access_token(stack, accounts):
    owner = accounts['token']('tester_b')
    other = accounts['token']('tester_a')
    token_id = None
    plain = None
    try:
        st, r = H.call('POST', '/api/v1/auth/access-tokens', owner,
                       json={'name': f'{accounts["prefix"]}_tok'})
        assert st in (200, 201), r.text[:120]
        data = r.json()['data']
        token_id = data['id']
        plain = data.get('token')
        assert plain
        for method in ('GET', 'DELETE'):
            st, _ = H.call(method, f'/api/v1/auth/access-tokens/{token_id}', other)
            assert st in (403, 404), f'{method} -> {st}'
        assert H.call('GET', '/api/v1/auth/access-tokens', other)[0] == 200
        # 明文 access token 可作 Bearer；删除后立即失效
        assert H.call('GET', '/api/v1/auth/me', plain)[0] == 200
        assert H.call('DELETE', f'/api/v1/auth/access-tokens/{token_id}',
                      owner)[0] == 200
        token_id = None
        assert H.call('GET', '/api/v1/auth/me', plain)[0] == 401
    finally:
        if token_id:
            H.call('DELETE', f'/api/v1/auth/access-tokens/{token_id}', owner)


def test_logout_revokes_existing_token(stack, accounts):
    acc = accounts['accounts']['tester_a']
    tok = H.login(acc['username'], acc['password'])
    assert H.call('POST', '/api/v1/auth/logout', tok)[0] == 200
    st, _ = H.call('GET', '/api/v1/auth/me', tok)
    assert st == 401


def test_change_password_revokes_existing_token(stack, accounts):
    acc = accounts['accounts']['tester_b']
    tok = H.login(acc['username'], acc['password'])
    cur, new = H.enc(acc['password']), H.enc(acc['password'] + '_new1')
    st, r = H.call('POST', '/api/v1/auth/change-password', tok, json={
        'current_password_encrypted': cur['password_encrypted'],
        'new_password_encrypted': new['password_encrypted'],
        'encryption_key_id': cur['encryption_key_id'],
    })
    assert st == 200, r.text[:120]
    assert H.call('GET', '/api/v1/auth/me', tok)[0] == 401


# ------------------------------------------------------------------ OAuth / OIDC

def _create_provider(admin_token, slug, token_url, userinfo_url):
    body = {
        'name': 'QA Sec OAuth', 'slug': slug, 'enabled': True,
        'client_id': 'qa-client', 'client_secret': secrets.token_urlsafe(16),
        'authorize_url': 'https://idp.example.invalid/authorize',
        'token_url': token_url, 'userinfo_url': userinfo_url,
        'scopes': 'openid', 'user_id_field': 'sub',
        'username_field': 'preferred_username',
    }
    st, r = H.call('POST', '/api/v1/auth/oauth-providers', admin_token, json=body)
    assert st == 201, r.text[:160]
    return r.json()['data']['provider_id']


def test_oauth_authorize_redirect_uri_and_pkce(stack, accounts):
    admin = accounts['admin_token']
    slug = f'qa-sec-pytest-{int(time.time())}'
    pid = _create_provider(admin, slug, 'https://idp.example.invalid/token',
                           'https://idp.example.invalid/userinfo')
    try:
        st, r = H.call(
            'GET',
            f'/api/v1/auth/oauth/{slug}/authorize?intent=login'
            '&redirect_uri=https://evil.example'
            '&code_challenge=plainchallenge&code_challenge_method=plain',
            None, allow_redirects=False)
        assert st in (302, 307), st
        loc = r.headers.get('location', '')
        assert loc.startswith('https://idp.example.invalid/authorize?')
        q = parse_qs(urlparse(loc).query)
        assert 'code_challenge' not in q
        assert 'code_challenge_method' not in q
        redirect_uri = (q.get('redirect_uri') or [''])[0]
        assert redirect_uri.endswith(f'/api/v1/auth/oauth/{slug}/callback')
        assert 'evil.example' not in redirect_uri
        assert (q.get('state') or [''])[0]
    finally:
        H.call('DELETE', f'/api/v1/auth/oauth-providers/{pid}', admin)

    # 未知提供方：错误跳转固定前端页面，不反射外部 redirect_uri
    st, r = H.call(
        'GET', f'/api/v1/auth/oauth/no-such-{slug}/authorize'
               '?redirect_uri=https://evil.example', None, allow_redirects=False)
    assert st in (302, 307)
    loc = r.headers.get('location', '')
    assert 'evil.example' not in loc and 'oauth_error=' in loc


def test_oauth_state_tampered_and_alg_none_rejected(stack):
    now = int(time.time())
    for label, state in (
        ('tampered', 'a.b.c'),
        ('alg_none', H.forge_jwt(
            {'purpose': 'oauth_state', 'slug': 'x', 'intent': 'login',
             'iat': now, 'exp': now + 300}, alg='none')),
    ):
        st, r = H.call('GET',
                       f'/api/v1/auth/oauth/x/callback?code=c&state={state}',
                       None, allow_redirects=False)
        assert st in (302, 307), label
        loc = r.headers.get('location', '')
        assert 'oauth_error=' in loc, f'{label} -> {loc[:100]}'


class _StubIdP(BaseHTTPRequestHandler):
    hits = {'token': 0, 'userinfo': 0}

    def log_message(self, *args):  # noqa: D401
        return

    def do_POST(self):
        n = int(self.headers.get('Content-Length', '0') or 0)
        self.rfile.read(n)
        type(self).hits['token'] += 1
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(json.dumps({
            'access_token': secrets.token_urlsafe(16),
            'token_type': 'Bearer'}).encode())

    def do_GET(self):
        type(self).hits['userinfo'] += 1
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(json.dumps({
            'sub': 'qa_sec_stub_sub', 'preferred_username': 'qa_sec_stub_u',
            'name': 'QA Stub'}).encode())


def test_oauth_callback_state_single_use(stack, accounts):
    admin = accounts['admin_token']
    srv = HTTPServer(('0.0.0.0', 0), _StubIdP)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    slug = f'qa-sec-replay-{int(time.time())}'
    pid = _create_provider(
        admin, slug,
        f'http://host.docker.internal:{port}/token',
        f'http://host.docker.internal:{port}/userinfo')
    try:
        st, r = H.call('GET', f'/api/v1/auth/oauth/{slug}/authorize',
                       None, allow_redirects=False)
        state = (parse_qs(urlparse(r.headers['location']).query)
                 .get('state') or [''])[0]
        assert state
        for _ in range(2):
            H.call('GET',
                   f'/api/v1/auth/oauth/{slug}/callback?code=fixed&state={state}',
                   None, allow_redirects=False)
        hits = _StubIdP.hits['token']
        if hits == 0:
            pytest.skip('容器未连通本机桩（host.docker.internal）')
        assert hits <= 1
    finally:
        srv.shutdown()
        H.call('DELETE', f'/api/v1/auth/oauth-providers/{pid}', admin)


def test_oauth_discovery_blocks_internal_target(stack, accounts):
    st, r = H.call('POST', '/api/v1/auth/oauth/admin/discovery',
                   accounts['admin_token'],
                   json={'well_known_url': 'http://127.0.0.1:5000/health'})
    assert st == 400 or not r.json().get('success')


# ------------------------------------------------------------------ 内部桥接 / HMAC

def test_internal_eval_config_fail_closed(stack):
    for headers in ({}, {'X-Internal-Token': 'wrong'}, {'X-Internal-Token': ''}):
        st, _ = H.call('GET', '/api/internal/eval-config', headers=headers)
        assert st in (401, 403), f'{list(headers.values())} -> {st}'


def test_mcp_guest_cannot_call_privileged_tools(stack, accounts):
    guest = accounts['token']('guest')
    st, r = H.call('POST', '/api/v1/mcp', guest, json={
        'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
    assert st == 200 and r.json()['result']['tools']
    st, r = H.call('POST', '/api/v1/mcp', guest, json={
        'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
        'params': {'name': 'task_list', 'arguments': {'page': 1}}})
    assert st == 200
    result = r.json()['result']
    assert result.get('isError') is True
    assert 'task:read' in json.dumps(result, ensure_ascii=False)


def test_media_token_tamper_and_path_binding(stack, accounts):
    tok = accounts['token']('tester_a')
    path = f'qa_sec_nonexistent_{int(time.time())}.wav'
    st, _ = H.call('GET', f'/api/v1/audios/download?path={path}')
    assert st == 401
    st, _ = H.call('GET', f'/api/v1/audios/download?path={path}&token=abc')
    assert st == 401
    bad_token = f'9999999999.{secrets.token_hex(8)}'
    st, _ = H.call('GET', f'/api/v1/audios/download?path={path}'
                          f'&token={bad_token}')
    assert st == 401
    st, r = H.call('GET', f'/api/v1/audios/stream-by-path?path={path}', tok)
    assert st == 200
    signed = r.json()['url']
    q = parse_qs(urlparse(signed).query)
    token = (q.get('token') or [''])[0]
    assert token
    # 同一 token 换路径 / 篡改签名均 401
    other = path.replace('.wav', '_other.wav')
    assert H.call('GET', f'/api/v1/audios/download?path={other}'
                          f'&token={token}')[0] == 401
    assert H.call('GET', f'/api/v1/audios/download?path={path}'
                          f'&token={token[:-4]}ffff')[0] == 401


def test_media_download_missing_object_not_500(stack, accounts):
    tok = accounts['token']('tester_a')
    path = f'qa_sec_missing_{int(time.time())}.wav'
    st, r = H.call('GET', f'/api/v1/audios/stream-by-path?path={path}', tok)
    assert st == 200
    url = r.json()['url']
    rs = H.S.get(f'{H.GATEWAY}{url}', timeout=15)
    assert rs.status_code < 500


def test_audios_download_path_traversal_blocked(stack, accounts):
    tok = accounts['token']('tester_a')
    for p in (
        '/api/v1/audios/download?path=../../../../etc/passwd',
        '/api/v1/audios/download?path=..%2f..%2f..%2fetc%2fpasswd.wav',
        '/api/v1/audios/download?path=..%5c..%5csecret.wav',
        '/api/v1/audios/stream-by-path?path=../../secret.wav',
    ):
        st, r = H.call('GET', p, tok)
        if 'stream-by-path' in p:
            # stream-by-path 允许返回签名 URL，但下载端点必须拒绝穿越路径
            assert st == 200
            url = r.json().get('url', '')
            rs = H.S.get(f'{H.GATEWAY}{url}', timeout=15)
            assert rs.status_code == 403
        else:
            assert st == 403, f'{p} -> {st}'


# ------------------------------------------------------------------ 输入滥用 / 注入

def test_xss_payload_stored_as_json_media_type(stack, accounts):
    tok = accounts['token']('tester_a')
    admin = accounts['admin_token']
    gid = None
    try:
        name = (f'{accounts["prefix"]}_xss_<script>alert(1)</script>'
                '<img src=x onerror=alert(2)>')
        st, r = H.call('POST', '/api/v1/groups', tok,
                       json={'name': name, 'algorithm_type': 'voice_llm'})
        assert st == 201, r.text[:120]
        gid = r.json()['data']['id']
        st, r = H.call('GET', '/api/v1/groups', tok)
        assert st == 200
        assert r.headers.get('content-type', '').startswith('application/json')
        assert 'text/html' not in r.headers.get('content-type', '')
    finally:
        if gid:
            H.call('DELETE', f'/api/v1/groups/{gid}', admin)


@pytest.mark.parametrize('method,path,token_key,body,allowed', [
    ('GET', '/api/v1/testcases/not-a-uuid', 'tester_a', None, (400, 404)),
    ('GET', '/api/v1/testcases/-1', 'tester_a', None, (400, 404)),
    ('GET', '/api/v1/tasks/999999999999999999999999', 'tester_a', None, (400, 404, 422)),
    ('POST', '/api/v1/testcases', 'tester_a', None, (400, 422)),
    ('POST', '/api/v1/testcases', 'tester_a',
     {'name': 'x', 'algorithm_type': 'voice_llm'}, (400, 422)),
    ('GET', '/api/v1/audios/abc', 'tester_a', None, (400, 422)),
    ('GET', '/api/v1/test-devices/abc', 'tester_a', None, (400, 422)),
    ('POST', '/api/v1/auth/users', 'admin_token',
     {'username': 'qa_sec_bad', 'email': 'x@qa.local', 'password': 'short'},
     (400, 422)),
    ('GET', '/api/v1/reports/999999999999999999999999', 'tester_a', None,
     (400, 404, 422)),
])
def test_malformed_inputs_never_500(stack, accounts, method, path,
                                    token_key, body, allowed):
    if token_key == 'admin_token':
        tok = accounts['admin_token']
    else:
        tok = accounts['token'](token_key)
    kw = {'json': body} if body is not None else {}
    st, r = H.call(method, path, tok, **kw)
    assert st in allowed, f'{method} {path} -> {st} {str(r)[:100]}'


def test_invalid_group_id_testcase_rejected(stack, accounts):
    tok = accounts['token']('tester_a')
    admin = accounts['admin_token']
    tc_id = None
    try:
        st, r = H.call('POST', '/api/v1/testcases', tok, json={
            'name': f'{accounts["prefix"]}_bad_group',
            'algorithm_type': 'voice_llm', 'group_id': 'not-a-uuid'})
        if st == 201:
            tc_id = (r.json().get('data') or {}).get('id')
        assert st in (400, 422), f'非法 group_id -> {st} {r.text[:120]}'
    finally:
        if tc_id:
            H.call('DELETE', f'/api/v1/testcases/{tc_id}', admin)
            H.call('POST', '/api/v1/testcases/purge', admin,
                   json={'ids': [tc_id]})


@pytest.mark.parametrize('method,path,token_key,body', [
    ('PUT', '/api/v1/auth/self', 'tester_a', {'email': {'x': 1}}),
    ('POST', '/api/v1/auth/users', 'admin_token',
     {'username': 123, 'email': 'x@qa.local', 'password': secrets.token_urlsafe(16)}),
])
def test_type_confusion_fields_not_500(stack, accounts, method, path,
                                       token_key, body):
    tok = (accounts['admin_token'] if token_key == 'admin_token'
           else accounts['token'](token_key))
    st, _ = H.call(method, path, tok, json=body)
    assert 400 <= st < 500, f'{method} {path} -> {st}'


@pytest.mark.parametrize('path', [
    '/api/v1/testcases/import/preview',
    '/api/v1/test-devices/import',
    '/api/v1/apis/import',
])
def test_import_rejects_malformed_upload(stack, accounts, path):
    tok = accounts['token']('tester_a')
    st, _ = H.call('POST', path, tok,
                   files={'file': ('evil.zip', b'PK\x03\x04not-a-zip',
                                   'application/zip')})
    assert 400 <= st < 500, f'{path} -> {st}'
    st, _ = H.call('POST', path, tok,
                   files={'file': ('a.exe', b'MZ\x90\x00',
                                   'application/octet-stream')})
    assert 400 <= st < 500, f'{path} -> {st}'


def test_url_import_blocks_internal_target(stack, accounts):
    tok = accounts['token']('tester_a')
    st, r = H.call('POST', '/api/v1/audios/url-import', tok, json={
        'url': 'http://api_gateway:5000/api/v1/nope',
        'algorithm_type': 'voice_llm'})
    text = r.text if hasattr(r, 'text') else str(r)
    assert st == 400
    # 不得出现内网服务已响应/连接尝试的痕迹
    for marker in ('状态码', 'Connection aborted', 'BadStatusLine',
                   'api_gateway'):
        assert marker not in text, f'内网目标被访问: {text[:160]}'


def _tiny_wav_bytes() -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b'\x00\x00' * 800)
    return buf.getvalue()


def test_upload_relative_path_is_not_absolute(stack, accounts):
    tok = accounts['token']('tester_a')
    target = f'/tmp/qa_sec_pytest_{uuid.uuid4().hex[:8]}.wav'
    audio_id = None
    try:
        st, r = H.call('POST', '/api/v1/audios/upload/init', tok, json={})
        assert st == 200
        task_id = r.json()['data']['task_id']
        wav = _tiny_wav_bytes()
        st, r = H.call('POST', '/api/v1/audios/upload/register', tok, json={
            'task_id': task_id,
            'files': [{'name': 'qa_sec_origin.wav', 'size': len(wav),
                       'md5': '', 'relative_path': target}]})
        if st != 200:
            # 修复后可在 register 入口即拒绝绝对路径（400/422）
            assert st in (400, 422), f'register 非预期状态: {st} {r.text[:140]}'
            return
        f = r.json()['data']['files'][0]
        fid = f['file_id']
        st, _ = H.call('POST', '/api/v1/audios/upload/chunk', tok,
                       data={'file_id': fid, 'chunk_index': '0',
                             'total_chunks': str(f['total_chunks']),
                             'task_id': task_id},
                       files={'chunk': ('chunk_0', wav,
                                        'application/octet-stream')})
        assert st == 200
        st, r = H.call('POST', '/api/v1/audios/upload/merge', tok, json={
            'file_id': fid, 'task_id': task_id,
            'algorithm_type': 'voice_llm'})
        audio_id = (r.json().get('data') or {}).get('audio_id') if st == 200 else None
        assert st != 200, f'absolute relative_path 被接受: {r.text[:140]}'
    finally:
        if audio_id:
            H.call('DELETE', f'/api/v1/audios/{audio_id}', tok)


def test_cors_does_not_reflect_arbitrary_origin(stack, accounts):
    tok = accounts['token']('tester_a')
    r = requests.get(f'{H.GATEWAY}/api/v1/auth/me', headers={
        'Authorization': f'Bearer {tok}', 'Origin': 'https://evil.example'},
        timeout=10)
    assert r.headers.get('access-control-allow-origin') != 'https://evil.example'


def test_frontend_security_headers(stack):
    r = requests.get(f'{H.FRONTEND}/', timeout=10)
    assert r.status_code == 200
    lower = {k.lower(): v for k, v in r.headers.items()}
    assert 'x-content-type-options' in lower
    assert any(k in lower for k in ('x-frame-options', 'content-security-policy'))


def test_direct_service_ports_expose_no_business_api(stack):
    for port in (15009, 15001, 15006, 15007, 15004):
        for path in ('/api/v1/tasks', '/api/v1/auth/users', '/api/v1/reports'):
            r = requests.get(f'http://localhost:{port}{path}', timeout=3)
            assert r.status_code == 404, f':{port}{path} -> {r.status_code}'
