# -*- coding: utf-8 -*-
"""G3 登录体系改造网关 HTTP 层端到端验收（INT-51 测试工程师独立验收）。

开发自测覆盖 servicer 层（sqlite e2e）与 mock httpx 编排层；本文件补
网关 HTTP 路由层验收缺口：真实 FastAPI 路由 + 真实 AuthMiddleware 白名单
+ 真实 gRPC servicer（直连真实 SQLAlchemy/SQLite，bcrypt 真实校验），
并起本地 mock IdP HTTP 服务验证真实授权回调（验收标准 2「本地 mock
provider 验证」要求，mock IdP 为真实 TCP 服务而非 monkeypatch）。

覆盖（对照验收标准）：
- AC1 注册→登录→me 全流程（HTTP 层 201→token→me）；关闭注册开关 403
- AC2 管理端配置提供方 → /oauth/providers 公开可见（无凭证字段）→
  authorize 跳转 → 本地 mock IdP 真实回调 30x oauth_token → me 可用；
  state 篡改 → 30x oauth_error；管理端 CRUD 走 HTTP（201/409 掩码）
- AC2 权限回归：guest 访问 /oauth-providers 403；admin 200
- AC3 华为云预置：/auth/login 入口在 DB 无记录时回退环境预置提供方
  （30x 授权 URL 等效旧硬编码行为，state 可验签）

不依赖外部服务：auth_config_service 代理以真实 AuthServicer 注入
（进程内直连，与 test_g3_oauth_provider_management 同款模式）。
"""
import json
import os
import tempfile
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

# 网关 RedirectResponse 默认 307（与旧 /login 行为一致，GET 语义等效 302）
_REDIRECT_STATUSES = (301, 302, 303, 307, 308)


def _assert_redirect(resp):
    """断言响应为重定向并返回 Location。"""
    assert resp.status_code in _REDIRECT_STATUSES, resp.text
    return resp.headers['location']


os.environ.setdefault('DATABASE_URL',
                      'sqlite:///' + tempfile.mkdtemp(prefix='int51http_')
                      + '/auth.db')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

from sqlalchemy import BigInteger
from sqlalchemy.ext.compiler import compiles

from shared.models.database import init_db, get_db_session, get_engine, remove_db_session

_RUN = uuid.uuid4().hex[:8]


@pytest.fixture(scope='module', autouse=True)
def _purge_oauth_fixtures():
    """模块 teardown 按 run tag 清夹具：共享库（DATABASE_URL 已显式设置
    时 setdefault 失效）下不留验收残留（INT-179）。"""
    yield
    from tests.unit.oauth_fixture_cleanup import purge_oauth_test_fixtures
    purge_oauth_test_fixtures(_RUN)


@compiles(BigInteger, 'sqlite')
def _render_bigint_as_integer_sqlite(type_, compiler, **kw):
    """SQLite 不支持 BigInteger 主键自增，建表时渲染为 INTEGER。"""
    return 'INTEGER'


@pytest.fixture(scope='module')
def svc():
    """真实 AuthServicer + 真实 SQLite 库（auth 相关表）。"""
    init_db(pool_size=3)
    # INT-55 缺陷一夹具自证：本文件经 HTTP 线程池线程取 session（跨线程），
    # 库必须是文件型——:memory: 下每个 engine 是独立空库，建表库与请求库
    # 不一致，servicer 必报 no such table: users
    engine = get_engine()
    assert ':memory:' not in str(engine.url), \
        f'G3 e2e 需要文件型 sqlite（跨线程共享表），实际绑定 {engine.url}'
    # 清先序模块可能残留的主线程 session（绑在旧 engine 上），
    # 确保建表与本文件请求全部落在 init_db 刚创建的 engine 上
    remove_db_session()
    from shared.models.database import Base
    from auth_service.infrastructure.persistence.models import (
        Role, Permission, RolePermission, UserPermission, User,
        CustomOAuthProvider, UserLoginAccount,
    )
    Base.metadata.create_all(
        bind=engine,
        tables=[Role.__table__, Permission.__table__,
                RolePermission.__table__, UserPermission.__table__,
                User.__table__, CustomOAuthProvider.__table__,
                UserLoginAccount.__table__],
    )
    from auth_service.interfaces.grpc.servicers import AuthServicer
    servicer = AuthServicer()
    yield servicer
    remove_db_session()


@pytest.fixture(scope='module')
def seeded(svc):
    """RBAC 种子：guest（注册默认角色）/ admin（绑定 auth:manage_provider）。"""
    session = get_db_session()
    from auth_service.infrastructure.persistence.models import (
        Role, Permission, RolePermission,
    )
    if session.query(Role).filter(Role.name == 'guest').count() == 0:
        session.add(Role(name='guest', description='注册默认角色'))
    if session.query(Role).filter(Role.name == 'admin').count() == 0:
        role = Role(name='admin', description='验收管理员角色')
        session.add(role)
        session.flush()
        perm = Permission(name='auth:manage_provider',
                          description='管理自定义 OAuth 提供方')
        session.add(perm)
        session.flush()
        session.add(RolePermission(role_id=role.id, permission_id=perm.id))
    for role_name, desc in (('tester', '测试工程师'),
                            ('algo_engineer', '算法工程师'),
                            ('test_manager', '测试经理'),
                            ('project_manager', '项目经理'),
                            ('dev_manager', '开发经理')):
        if session.query(Role).filter(Role.name == role_name).count() == 0:
            session.add(Role(name=role_name, description=desc))
    session.commit()
    return True


@pytest.fixture(scope='module')
def client(seeded, svc):
    """最小网关应用：真实路由 + 真实中间件；gRPC 代理直连真实 servicer。"""
    from auth_service.interfaces.grpc.servicers import AuthServicer
    from api_gateway.config.config import Config
    proxy = type('P', (), {'stub': AuthServicer()})()
    import api_gateway.infrastructure.grpc_proxies as proxies_pkg
    import api_gateway.application.services.auth.management_common as mc
    mp = pytest.MonkeyPatch()
    # INT-147：登录/注册密码默认走 RSA 加密传输；本文件验证注册/登录
    # 基础契约，关闭加密开关保持明文契约（加密链路由 test_int147_* 覆盖）
    mp.setattr(Config, 'AUTH_PASSWORD_ENCRYPTION_ENABLED', False)
    mp.setattr(proxies_pkg, 'auth_config_service', proxy)
    # management_common 在模块导入期绑定代理对象，需同步替换模块绑定
    mp.setattr(mc, 'auth_config_service', proxy)

    from fastapi import FastAPI
    from api_gateway.middleware import RequestAdapterMiddleware, AuthMiddleware
    from api_gateway.routes.auth_bp import router as auth_router
    from api_gateway.routes.user_bp import router as user_router
    from api_gateway.routes.oauth_bp import router as oauth_router

    app = FastAPI()
    app.add_middleware(RequestAdapterMiddleware)
    app.add_middleware(AuthMiddleware, auth_mode='dev')
    app.include_router(auth_router, prefix='/api/v1/auth')
    app.include_router(user_router, prefix='/api/v1/auth')
    app.include_router(oauth_router, prefix='/api/v1/auth')
    # 真实 uvicorn 服务（仓库既有验收模式，INT-29 同款）：持久事件循环 +
    # anyio worker 线程跨请求复用，等效生产 gRPC worker 的会话驻留边界。
    # 不用 starlette TestClient：每请求新线程会让 scoped session 失去
    # DbScopeInterceptor 清理语义而耗尽连接池（非生产形态）。
    import time
    import uvicorn
    config = uvicorn.Config(app, host='127.0.0.1', port=0,
                            lifespan='off', log_level='error')
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    assert server.started, '网关最小应用 uvicorn 启动失败'
    host, port = server.servers[0].sockets[0].getsockname()[:2]
    # trust_env=False：Windows 系统代理会劫持 localhost 请求（见 tests/api/conftest）
    yield httpx.Client(base_url=f'http://{host}:{port}',
                       trust_env=False, follow_redirects=False,
                       timeout=15)
    server.should_exit = True
    thread.join(timeout=5)
    mp.undo()


def _register_and_login(client, username, password='pass123456'):
    # INT-285：注册邮箱必填（网关 400 校验），helper 统一携带
    resp = client.post('/api/v1/auth/register',
                       json={'username': username, 'password': password,
                             'email': f'{username}@example.com'})
    assert resp.status_code == 201, resp.text
    resp = client.post('/api/v1/auth/login',
                       data={'username': username, 'password': password})
    assert resp.status_code == 200, resp.text
    token = resp.json()['access_token']
    return {'Authorization': f'Bearer {token}'}


def _create_provider_http(client, headers, slug, token_url='https://t/x',
                          userinfo_url='https://u/x', enabled=True):
    return client.post('/api/v1/auth/oauth-providers', headers=headers,
                       json={'name': '验收提供方', 'slug': slug,
                             'client_id': 'cid-acc', 'client_secret': 'sec-acc',
                             'authorize_url': 'https://idp.example.com/authorize',
                             'token_url': token_url,
                             'userinfo_url': userinfo_url,
                             'enabled': enabled})


class _MockIdPHandler(BaseHTTPRequestHandler):
    """本地 mock OAuth IdP：/token 发 token，/userinfo 校验 Bearer 后回用户信息。"""
    # username/email 带 run tag：回调建号的行须落在模块 teardown 的
    # 清理范围内，且共享库（显式 DATABASE_URL）复跑不撞历史残留（INT-179）
    userinfo = {'sub': 'ext-1001', 'preferred_username': f'zhangsan_{_RUN}',
                'name': '张三', 'email': f'zhangsan_{_RUN}@example.com'}

    def do_POST(self):
        length = int(self.headers.get('Content-Length', 0))
        if length:
            self.rfile.read(length)
        body = json.dumps({'access_token': 'mock-access-token',
                           'token_type': 'Bearer'}).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self.headers.get('Authorization', '')\
                .startswith('Bearer mock-access-token'):
            self.send_response(401)
            self.end_headers()
            return
        body = json.dumps(type(self).userinfo).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # 静默访问日志
        pass


@pytest.fixture()
def mock_idp():
    server = ThreadingHTTPServer(('127.0.0.1', 0), _MockIdPHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_address[1]}'
    finally:
        server.shutdown()
        server.server_close()


class TestRegistrationLoginMeHttp:
    """AC1：注册→登录→me 全流程（HTTP 层）；关闭注册开关 403。"""

    def test_register_login_me_full_flow(self, client, seeded):
        username = f'e2e_reg_{_RUN}'
        headers = _register_and_login(client, username)
        resp = client.get('/api/v1/auth/me', headers=headers)
        assert resp.status_code == 200, resp.text
        assert resp.json()['username'] == username

    def test_register_display_name_stored_and_returned(self, client, seeded):
        """注册携带 display_name（用户名），登录与 /auth/me 均返回。"""
        username = f'e2e_regname_{_RUN}'
        resp = client.post('/api/v1/auth/register', json={
            'display_name': '李四', 'username': username,
            'password': 'pass123456',
            'email': f'{username}@example.com'})
        assert resp.status_code == 201, resp.text
        login = client.post('/api/v1/auth/login', data={
            'username': username, 'password': 'pass123456'})
        assert login.status_code == 200, login.text
        body = login.json()
        assert body['user']['username'] == username
        assert body['user']['display_name'] == '李四'
        me = client.get('/api/v1/auth/me', headers={
            'Authorization': f"Bearer {body['access_token']}"})
        assert me.status_code == 200, me.text
        assert me.json()['display_name'] == '李四'

    def test_login_and_me_return_display_name(self, client, seeded, svc):
        """登录响应与 /auth/me 返回 display_name（展示名优先于账号）。"""
        from shared.proto import auth_service_pb2 as auth_pb
        username = f'e2e_disp_{_RUN}'
        resp = svc.CreateUser(auth_pb.CreateUserRequest(
            username=username, password='pass123456',
            email=f'{username}@example.com', display_name='张三',
            role_name='guest'))
        assert resp.success, resp.message
        login = client.post('/api/v1/auth/login', data={
            'username': username, 'password': 'pass123456'})
        assert login.status_code == 200, login.text
        body = login.json()
        assert body['user']['username'] == username
        assert body['user']['display_name'] == '张三'
        me = client.get('/api/v1/auth/me', headers={
            'Authorization': f"Bearer {body['access_token']}"})
        assert me.status_code == 200, me.text
        assert me.json()['username'] == username
        assert me.json()['display_name'] == '张三'

    def test_register_role_selection_and_default_guest(self, client, seeded):
        """注册可选角色：tester / algo_engineer；不选默认 guest；admin 拒绝。"""
        # 先确保已有用户，避免首个注册用户 admin 引导策略覆盖所选角色
        bootstrap = f'e2e_boot_{_RUN}'
        assert client.post('/api/v1/auth/register', json={
            'username': bootstrap, 'password': 'pass123456',
            'email': f'{bootstrap}@example.com'}).status_code == 201

        for idx, (role_name, expected) in enumerate((
                ('tester', 'tester'),
                ('algo_engineer', 'algo_engineer'),
                ('test_manager', 'test_manager'),
                ('project_manager', 'project_manager'),
                ('dev_manager', 'dev_manager'),
                (None, 'guest'))):
            username = f'e2e_role_{idx}_{_RUN}'
            body = {'username': username, 'password': 'pass123456',
                    'email': f'{username}@example.com'}
            if role_name:
                body['role_name'] = role_name
            resp = client.post('/api/v1/auth/register', json=body)
            assert resp.status_code == 201, resp.text
            login = client.post('/api/v1/auth/login', data={
                'username': username, 'password': 'pass123456'})
            assert login.status_code == 200, login.text
            assert login.json()['user']['role_name'] == expected

        invalid = f'e2e_role_bad_{_RUN}'
        resp = client.post('/api/v1/auth/register', json={
            'username': invalid, 'password': 'pass123456',
            'email': f'{invalid}@example.com', 'role_name': 'admin'})
        assert resp.status_code == 400, resp.text

    def test_register_duplicate_username_rejected(self, client, seeded):
        username = f'e2e_dup_{_RUN}'
        assert client.post('/api/v1/auth/register', json={
            'username': username, 'password': 'pass123456',
            'email': f'{username}@example.com'}).status_code == 201
        assert client.post('/api/v1/auth/register', json={
            'username': username, 'password': 'pass123456',
            'email': f'{username}_2@example.com'}).status_code == 400

    def test_register_disabled_returns_403(self, client, seeded,
                                           monkeypatch):
        from api_gateway.config.config import Config
        monkeypatch.setattr(Config, 'AUTH_REGISTRATION_ENABLED', False)
        resp = client.post('/api/v1/auth/register', json={
            'username': f'e2e_closed_{_RUN}', 'password': 'pass123456',
            'email': f'e2e_closed_{_RUN}@example.com'})
        assert resp.status_code == 403

    def test_login_wrong_password_rejected(self, client, seeded):
        username = f'e2e_wrongpw_{_RUN}'
        _register_and_login(client, username)
        resp = client.post('/api/v1/auth/login',
                           data={'username': username,
                                 'password': 'not-the-pass'})
        assert resp.status_code == 401


class TestRegistrationPolicyHttp:
    """INT-285 注册口径（成员裁定）：邮箱必填 + 密码最短长度网关校验。

    口径①密码最短 6 位（AUTH_PASSWORD_MIN_LENGTH 配置化，默认 6，
    与前端 LoginPage minlength 同源）；口径②邮箱必填。
    """

    def test_register_missing_email_rejected_400(self, client, seeded):
        """邮箱缺失（含纯空白）→ 400，先于 auth_service 落库。"""
        from api_gateway.application.services.auth.user_management_service import (
            REGISTER_ERR_MISSING_EMAIL,
        )
        username = f'e2e_noemail_{_RUN}'
        resp = client.post('/api/v1/auth/register', json={
            'username': username, 'password': 'pass123456'})
        assert resp.status_code == 400, resp.text
        assert resp.json()['message'] == REGISTER_ERR_MISSING_EMAIL
        resp = client.post('/api/v1/auth/register', json={
            'username': username, 'password': 'pass123456', 'email': '   '})
        assert resp.status_code == 400, resp.text
        assert resp.json()['message'] == REGISTER_ERR_MISSING_EMAIL

    def test_register_password_below_min_rejected_400(self, client, seeded):
        """密码 5 位（< 默认下限 6）→ 400，文案含配置下限值。"""
        from api_gateway.application.services.auth.user_management_service import (
            AUTH_PASSWORD_MIN_LENGTH, REGISTER_ERR_PASSWORD_TOO_SHORT,
        )
        username = f'e2e_shortpw_{_RUN}'
        resp = client.post('/api/v1/auth/register', json={
            'username': username, 'password': 'a' * (AUTH_PASSWORD_MIN_LENGTH - 1),
            'email': f'{username}@example.com'})
        assert resp.status_code == 400, resp.text
        assert resp.json()['message'] == REGISTER_ERR_PASSWORD_TOO_SHORT

    def test_register_password_at_min_accepted(self, client, seeded):
        """密码恰好 6 位（默认下限）→ 201 注册成功（口径①不误伤）。"""
        from api_gateway.application.services.auth.user_management_service import (
            AUTH_PASSWORD_MIN_LENGTH,
        )
        username = f'e2e_minpw_{_RUN}'
        resp = client.post('/api/v1/auth/register', json={
            'username': username, 'password': 'a' * AUTH_PASSWORD_MIN_LENGTH,
            'email': f'{username}@example.com'})
        assert resp.status_code == 201, resp.text

    def test_register_password_min_length_configurable(self, client, seeded,
                                                       monkeypatch):
        """下限经 .env 上调（AUTH_PASSWORD_MIN_LENGTH=8）：6 位被拒 8 位通过。"""
        import api_gateway.application.services.auth.user_management_service as ums
        from api_gateway.config.config import Config
        monkeypatch.setattr(ums, 'AUTH_PASSWORD_MIN_LENGTH', 8)
        monkeypatch.setattr(ums, 'REGISTER_ERR_PASSWORD_TOO_SHORT', '密码长度不能少于 8 位')
        username = f'e2e_cfg8_{_RUN}'
        resp = client.post('/api/v1/auth/register', json={
            'username': username, 'password': '123456',
            'email': f'{username}@example.com'})
        assert resp.status_code == 400, resp.text
        resp = client.post('/api/v1/auth/register', json={
            'username': username, 'password': '12345678',
            'email': f'{username}@example.com'})
        assert resp.status_code == 201, resp.text

    def test_register_email_stored_and_login_by_email(self, client, seeded):
        """邮箱落库并可用于登录（基线 AC：email 与 username 等价登录）。"""
        username = f'e2e_mail_{_RUN}'
        email = f'{username}@example.com'
        resp = client.post('/api/v1/auth/register', json={
            'username': username, 'password': 'pass123456', 'email': email})
        assert resp.status_code == 201, resp.text
        resp = client.post('/api/v1/auth/login',
                           data={'username': email, 'password': 'pass123456'})
        assert resp.status_code == 200, resp.text
        assert resp.json()['user']['username'] == username


class TestInviteCodeRegistrationHttp:
    """邀请码注册（系统选项 auth.invite_code_registration 开启时生效）。

    邀请码取 auth.invite_code，仅服务端校验；注册请求 body.invite_code
    缺失/不一致均拒绝，一致则正常建号（邀请码可重复使用）。
    """

    _INVITE_CODE = 'INV-2026'

    def _enable(self, monkeypatch, code=_INVITE_CODE):
        from api_gateway.application.services.system_option_service import (
            SystemOptionService,
        )
        monkeypatch.setattr(
            SystemOptionService, 'is_invite_code_registration_required',
            lambda: True)
        monkeypatch.setattr(
            SystemOptionService, 'get_invite_code', lambda: code)

    def test_register_missing_invite_code_rejected_400(self, client, seeded,
                                                       monkeypatch):
        from api_gateway.application.services.auth.user_management_service import (
            REGISTER_ERR_INVITE_CODE_REQUIRED,
        )
        self._enable(monkeypatch)
        username = f'e2e_inv_missing_{_RUN}'
        resp = client.post('/api/v1/auth/register', json={
            'username': username, 'password': 'pass123456',
            'email': f'{username}@example.com'})
        assert resp.status_code == 400, resp.text
        assert resp.json()['message'] == REGISTER_ERR_INVITE_CODE_REQUIRED

    def test_register_wrong_invite_code_rejected_400(self, client, seeded,
                                                     monkeypatch):
        from api_gateway.application.services.auth.user_management_service import (
            REGISTER_ERR_INVITE_CODE_INVALID,
        )
        self._enable(monkeypatch)
        username = f'e2e_inv_wrong_{_RUN}'
        resp = client.post('/api/v1/auth/register', json={
            'username': username, 'password': 'pass123456',
            'email': f'{username}@example.com', 'invite_code': 'WRONG'})
        assert resp.status_code == 400, resp.text
        assert resp.json()['message'] == REGISTER_ERR_INVITE_CODE_INVALID

    def test_register_valid_invite_code_accepted(self, client, seeded,
                                                 monkeypatch):
        self._enable(monkeypatch)
        username = f'e2e_inv_ok_{_RUN}'
        resp = client.post('/api/v1/auth/register', json={
            'username': username, 'password': 'pass123456',
            'email': f'{username}@example.com',
            'invite_code': self._INVITE_CODE})
        assert resp.status_code == 201, resp.text

    def test_register_invite_enabled_but_unconfigured_rejected_400(
            self, client, seeded, monkeypatch):
        from api_gateway.application.services.auth.user_management_service import (
            REGISTER_ERR_INVITE_CODE_NOT_CONFIGURED,
        )
        self._enable(monkeypatch, code='')
        username = f'e2e_inv_unset_{_RUN}'
        resp = client.post('/api/v1/auth/register', json={
            'username': username, 'password': 'pass123456',
            'email': f'{username}@example.com', 'invite_code': 'ANY'})
        assert resp.status_code == 400, resp.text
        assert resp.json()['message'] == REGISTER_ERR_INVITE_CODE_NOT_CONFIGURED

    def test_registration_policy_public_and_no_code_leak(self, client,
                                                         monkeypatch):
        """公开策略端点：匿名可读、只下发策略布尔口径（同 /auth/mode 扁平口径）。"""
        self._enable(monkeypatch)
        resp = client.get('/api/v1/auth/registration-policy')
        assert resp.status_code == 200, resp.text
        assert resp.json() == {
            'invite_code_required': True,
            # 邀请码注册开启 → 首页强制注册后可见
            'home_require_registration': True,
        }
        assert self._INVITE_CODE not in resp.text

    def test_registration_policy_home_visible_switch(self, client,
                                                     monkeypatch):
        """邀请码注册关闭时，首页可见性按 site.home_require_registration 独立配置。"""
        from api_gateway.application.services.system_option_service import (
            SystemOptionService,
        )
        monkeypatch.setattr(
            SystemOptionService, 'is_invite_code_registration_required',
            lambda: False)
        monkeypatch.setattr(
            SystemOptionService, '_read_option',
            lambda key: key == 'site.home_require_registration')
        resp = client.get('/api/v1/auth/registration-policy')
        assert resp.status_code == 200, resp.text
        assert resp.json() == {
            'invite_code_required': False,
            'home_require_registration': True,
        }


class TestCustomOAuthCallbackHttp:
    """AC2：自定义提供方登录页可见 → 真实 mock IdP 授权回调 → 建号登录。"""

    def test_public_provider_list_no_secret(self, client, seeded, svc):
        from shared.proto import auth_service_pb2 as auth_pb
        slug = f'pub-idp-{_RUN}'
        resp = svc.CreateOAuthProvider(auth_pb.CreateOAuthProviderRequest(
            name='公开提供方', slug=slug, icon='', enabled=True,
            client_id='cid', client_secret='sec',
            authorize_url='https://a', token_url='https://t',
            userinfo_url='https://ui', operator_id=1))
        assert resp.success, resp.message
        resp = client.get('/api/v1/auth/oauth/providers')  # 无认证头（白名单）
        assert resp.status_code == 200, resp.text
        providers = resp.json()['providers']
        target = [p for p in providers if p['slug'] == slug]
        assert target, f'公开列表缺少 {slug}'
        assert 'client_secret' not in target[0]

    def test_authorize_then_real_callback_creates_user(self, client, seeded,
                                                       svc, mock_idp):
        from shared.proto import auth_service_pb2 as auth_pb
        from api_gateway.config.config import Config
        slug = f'cb-idp-{_RUN}'
        resp = svc.CreateOAuthProvider(auth_pb.CreateOAuthProviderRequest(
            name='回调验收提供方', slug=slug, icon='', enabled=True,
            client_id='cid-cb', client_secret='sec-cb',
            authorize_url=f'{mock_idp}/authorize',
            token_url=f'{mock_idp}/token',
            userinfo_url=f'{mock_idp}/userinfo',
            user_id_field='sub', username_field='preferred_username',
            display_name_field='name', email_field='email',
            operator_id=1))
        assert resp.success, resp.message

        # 授权跳转（白名单端点，无认证头）：30x → IdP 授权页，state 可验签
        loc = _assert_redirect(
            client.get(f'/api/v1/auth/oauth/{slug}/authorize'))
        assert loc.startswith(f'{mock_idp}/authorize')
        state = parse_qs(urlparse(loc).query)['state'][0]
        from api_gateway.application.services.auth.oauth_provider_service import (
            OAuthProviderService,
        )
        OAuthProviderService._verify_state(state, slug)

        # 真实回调（mock IdP 为真实 TCP 服务）：换 token → 拉 userinfo → 30x
        resp = client.get(
            f'/api/v1/auth/oauth/{slug}/callback',
            params={'code': 'good-code', 'state': state})
        loc = _assert_redirect(resp)
        assert loc.startswith(
            f"{Config.OAUTH_REDIRECT_BASE.rstrip('/')}/#/login?oauth_token=")
        token = parse_qs(
            urlparse(loc).fragment.split('?', 1)[1])['oauth_token'][0]

        # 签发的 JWT 可直接访问 me
        import jwt as pyjwt
        claims = pyjwt.decode(token, Config.JWT_SECRET,
                              algorithms=[Config.JWT_ALGORITHM])
        assert claims['username'] == f'zhangsan_{_RUN}'
        resp = client.get('/api/v1/auth/me',
                          headers={'Authorization': f'Bearer {token}'})
        assert resp.status_code == 200, resp.text
        assert resp.json()['username'] == f'zhangsan_{_RUN}'

        # OAuth 用户落库：oauth_provider=slug、oauth_id=外部标识
        from auth_service.infrastructure.persistence.models import User
        session = get_db_session()
        row = (session.query(User)
               .filter(User.username == f'zhangsan_{_RUN}').one_or_none())
        assert row is not None
        assert row.oauth_provider == slug
        assert row.oauth_id == 'ext-1001'

    def test_callback_tampered_state_redirects_error(self, client, seeded,
                                                     svc, mock_idp):
        from shared.proto import auth_service_pb2 as auth_pb
        slug = f'bad-idp-{_RUN}'
        resp = svc.CreateOAuthProvider(auth_pb.CreateOAuthProviderRequest(
            name='防伪验收提供方', slug=slug, icon='', enabled=True,
            client_id='cid', client_secret='sec',
            authorize_url=f'{mock_idp}/authorize',
            token_url=f'{mock_idp}/token',
            userinfo_url=f'{mock_idp}/userinfo', operator_id=1))
        assert resp.success, resp.message
        loc = _assert_redirect(
            client.get(f'/api/v1/auth/oauth/{slug}/authorize'))
        state = parse_qs(urlparse(loc).query)['state'][0]
        resp = client.get(f'/api/v1/auth/oauth/{slug}/callback',
                          params={'code': 'c', 'state': state + 'x'})
        fragment = urlparse(_assert_redirect(resp)).fragment
        assert 'oauth_error=' in fragment
        assert 'oauth_token' not in fragment


class TestProviderManagementPermissionHttp:
    """AC2 权限回归：guest 403 / admin 200（client_secret 掩去）。"""

    def test_guest_cannot_manage_providers(self, client, seeded):
        username = f'e2e_guest_{_RUN}'
        headers = _register_and_login(client, username)
        resp = client.get('/api/v1/auth/oauth-providers', headers=headers)
        assert resp.status_code == 403, resp.text

    def test_admin_can_manage_and_secret_masked(self, client, seeded, svc):
        from shared.proto import auth_service_pb2 as auth_pb
        username = f'e2e_admin_{_RUN}'
        resp = svc.CreateUser(auth_pb.CreateUserRequest(
            username=username, password='admin-pass-123',
            role_name='admin', operator_id=1))
        assert resp.success, resp.message
        resp = client.post('/api/v1/auth/login',
                           data={'username': username,
                                 'password': 'admin-pass-123'})
        assert resp.status_code == 200, resp.text
        headers = {'Authorization':
                   f"Bearer {resp.json()['access_token']}"}

        slug = f'managed-idp-{_RUN}'
        resp = _create_provider_http(client, headers, slug)
        assert resp.status_code == 201, resp.text
        assert resp.json()['data']['provider_id']

        # 重复 slug → 409（OAUTH_SLUG_DUPLICATED 的网关映射）
        resp = _create_provider_http(client, headers, slug)
        assert resp.status_code == 409, resp.text

        resp = client.get('/api/v1/auth/oauth-providers', headers=headers)
        assert resp.status_code == 200, resp.text
        providers = resp.json()['data']['providers']
        target = [p for p in providers if p['slug'] == slug]
        assert target, '管理端列表缺少新建提供方'
        assert 'client_secret' not in target[0]
        assert target[0]['has_client_secret'] is True


class TestHuaweiPresetHttpEntry:
    """AC3：DB 无 huawei 记录时 /auth/login 入口回退环境预置提供方。"""

    def test_login_entry_falls_back_to_env_preset(self, client, seeded,
                                                  monkeypatch):
        from api_gateway.config.config import Config
        monkeypatch.setattr(Config, 'AUTH_MODE', 'prod')
        monkeypatch.setattr(Config, 'HW_OAUTH_CLIENT_ID', 'hw-acc-1')
        monkeypatch.setattr(Config, 'HW_OAUTH_CLIENT_SECRET', 'hw-sec-1')
        monkeypatch.setattr(Config, 'HW_OAUTH_AUTHORIZE_URL',
                            'https://oauth.huaweicloud.com/oauth2/authorize')
        monkeypatch.setattr(Config, 'HW_OAUTH_REDIRECT_URI',
                            'http://localhost:8000/api/v1/auth/callback')
        resp = client.get('/api/v1/auth/login')
        loc = _assert_redirect(resp)
        parsed = urlparse(loc)
        assert (f'{parsed.scheme}://{parsed.netloc}{parsed.path}'
                == 'https://oauth.huaweicloud.com/oauth2/authorize')
        qs = parse_qs(parsed.query)
        assert qs['client_id'] == ['hw-acc-1']
        assert qs['response_type'] == ['code']
        assert qs['redirect_uri'] == [
            'http://localhost:8000/api/v1/auth/callback']
        from api_gateway.application.services.auth.oauth_provider_service import (
            OAuthProviderService,
        )
        OAuthProviderService._verify_state(qs['state'][0], 'huawei')


class TestOAuthTakeoverGuardHttp:
    """审计 P1-1 e2e：自定义提供方 OAuth 同名 userinfo 不接管既有账户。"""

    def test_same_username_callback_creates_distinct_account(
            self, client, seeded, svc, mock_idp):
        from shared.proto import auth_service_pb2 as auth_pb
        from api_gateway.config.config import Config
        existing = f'e2e_victim_{_RUN}'
        _register_and_login(client, existing)

        # mock IdP 回 userinfo：用户名与既有本地账户同名，外部 subject 不同
        original_userinfo = _MockIdPHandler.userinfo
        _MockIdPHandler.userinfo = {
            'sub': f'ext-hijack-{_RUN}', 'preferred_username': existing,
            'name': '攻击者', 'email': f'evil_{_RUN}@example.com'}
        slug = f'takeover-idp-{_RUN}'
        try:
            resp = svc.CreateOAuthProvider(auth_pb.CreateOAuthProviderRequest(
                name='接管防护验收', slug=slug, icon='', enabled=True,
                client_id='cid-tk', client_secret='sec-tk',
                authorize_url=f'{mock_idp}/authorize',
                token_url=f'{mock_idp}/token',
                userinfo_url=f'{mock_idp}/userinfo',
                user_id_field='sub', username_field='preferred_username',
                operator_id=1))
            assert resp.success, resp.message

            loc = _assert_redirect(
                client.get(f'/api/v1/auth/oauth/{slug}/authorize'))
            state = parse_qs(urlparse(loc).query)['state'][0]
            resp = client.get(f'/api/v1/auth/oauth/{slug}/callback',
                              params={'code': 'good-code', 'state': state})
            loc = _assert_redirect(resp)
            assert 'oauth_error' not in loc, loc
            token = parse_qs(
                urlparse(loc).fragment.split('?', 1)[1])['oauth_token'][0]

            # 签发的是降级新账户 {slug}_{username}，而非既有同名账户
            import jwt as pyjwt
            claims = pyjwt.decode(token, Config.JWT_SECRET,
                                  algorithms=[Config.JWT_ALGORITHM])
            assert claims['username'] == f'{slug}_{existing}'

            resp = client.get('/api/v1/auth/me',
                              headers={'Authorization': f'Bearer {token}'})
            assert resp.status_code == 200, resp.text
            assert resp.json()['username'] == f'{slug}_{existing}'
        finally:
            _MockIdPHandler.userinfo = original_userinfo

        # 既有账户未被绑定外部身份（接管未发生）；降级新账户正常落库
        from auth_service.infrastructure.persistence.models import User
        session = get_db_session()
        victim = session.query(User).filter(User.username == existing).one()
        assert not victim.oauth_provider
        assert not victim.oauth_id
        newcomer = session.query(User).filter(
            User.username == f'{slug}_{existing}').one()
        assert newcomer.oauth_provider == slug
        assert newcomer.oauth_id == f'ext-hijack-{_RUN}'


class TestPresetProviderDisableHttp:
    """审计 P1-2 e2e：预置 huawei 禁用后，环境回退不再复活 SSO 入口。"""

    def test_disabled_huawei_blocks_authorize_callback_login_entry(
            self, client, seeded, monkeypatch):
        from api_gateway.config.config import Config
        # 生产迁移形态：环境变量保留 + DB 禁用 huawei
        monkeypatch.setattr(Config, 'AUTH_MODE', 'prod')
        monkeypatch.setattr(Config, 'HW_OAUTH_CLIENT_ID', 'hw-acc-1')
        monkeypatch.setattr(Config, 'HW_OAUTH_CLIENT_SECRET', 'hw-sec-1')
        monkeypatch.setattr(Config, 'HW_OAUTH_AUTHORIZE_URL',
                            'https://oauth.huaweicloud.com/oauth2/authorize')
        monkeypatch.setattr(Config, 'HW_OAUTH_REDIRECT_URI',
                            'http://localhost:8000/api/v1/auth/callback')

        from auth_service.infrastructure.persistence.models import (
            CustomOAuthProvider,
        )
        session = get_db_session()
        row = CustomOAuthProvider(
            name='华为云', slug='huawei', icon='', enabled=False,
            client_id='hw-acc-1', client_secret='hw-sec-1',
            authorize_url='https://oauth.huaweicloud.com/oauth2/authorize',
            token_url='https://oauth.huaweicloud.com/oauth2/token',
            userinfo_url='https://oauth.huaweicloud.com/oauth2/userinfo')
        session.add(row)
        session.commit()
        try:
            # 授权跳转：拒绝并回跳前端错误页，不下发 IdP 授权 URL
            resp = client.get('/api/v1/auth/oauth/huawei/authorize')
            loc = _assert_redirect(resp)
            assert 'oauth_error=' in urlparse(loc).fragment
            assert 'oauth.huaweicloud.com' not in loc

            # 回调：同样拒绝
            resp = client.get('/api/v1/auth/oauth/huawei/callback',
                              params={'code': 'c', 'state': 'x'})
            loc = _assert_redirect(resp)
            assert 'oauth_error=' in urlparse(loc).fragment

            # 登录入口：不再回退旧硬编码授权页（账号密码登录页仍可用）
            resp = client.get('/api/v1/auth/login')
            loc = _assert_redirect(resp)
            assert 'oauth.huaweicloud.com' not in loc
        finally:
            session.delete(row)
            session.commit()
