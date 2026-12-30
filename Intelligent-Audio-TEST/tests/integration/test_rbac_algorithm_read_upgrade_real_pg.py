# -*- coding: utf-8 -*-
"""RBAC ``algorithm:read`` 种子升级（存量库幂等重放 + 接口验收）。

背景（owner 裁定）：
严格算法关联守卫上线后，新增设备必须选择 ``supported_algorithms``，而设备
表单的算法选项来自受 ``algorithm:read`` 门控的 ``GET /algorithm/options``；
``device_admin`` 缺少该权限导致无法新增设备。处置为：给需要算法关联操作的
系统角色授予 ``algorithm:read``（``scripts/seed_data.json``）。

本文件在真实 PostgreSQL 临时库（整库创建 → 建表 → 用后即删）上复核：
1. 存量库升级路径：``scripts/seed.py --apply --only rbac`` 重复执行不报错、
   不产生重复行；``device_admin`` 获授且仅获授 ``algorithm:read``（不越权
   算法写权限）；``guest`` 不被过度授权；
2. 接口链路：``device_admin`` 账号经真实 auth_service ``LoginWithPassword``
   校验后拿到的生效权限，可调 ``GET /api/v1/algorithm/definitions``（200）
   并带合法 ``supported_algorithms`` 调 ``POST /api/v1/test-devices``（201）；
   非法算法仍被算法关联守卫 400 拦截；``guest`` 无 ``algorithm:read`` → 403。

DB：本机 Postgres（不可用时跳过），临时库用后即删。
"""
import json
import os
import subprocess
import sys
import uuid

os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

import bcrypt
import psycopg2
import pytest

PG_HOST = os.environ.get('INT35_PG_HOST', '127.0.0.1')
PG_PORT = int(os.environ.get('INT35_PG_PORT', '5432'))
PG_USER = os.environ.get('INT35_PG_USER', 'intelligent_audio_test')
PG_PASSWORD = os.environ.get('INT35_PG_PASSWORD', 'intelligent_audio_test666')

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
_SEED = os.path.join(PROJECT_ROOT, 'scripts', 'seed.py')


def _pg_reachable():
    try:
        conn = psycopg2.connect(
            host=PG_HOST, port=PG_PORT, user=PG_USER, password=PG_PASSWORD,
            dbname='postgres', connect_timeout=3)
        conn.close()
        return True
    except Exception:
        return False


def _run_seed_rbac(uri):
    env = dict(os.environ)
    env['DATABASE_URI'] = uri
    env.pop('DATABASE_URL', None)
    return subprocess.run(
        [sys.executable, _SEED, '--apply', '--only', 'rbac'],
        env=env, cwd=PROJECT_ROOT, capture_output=True, text=True)


@pytest.fixture(scope='module')
def rbac_pg_db():
    """真实 Postgres 临时库：整库创建 → auth/算法/设备模型建表 → 用后即删。"""
    if not _pg_reachable():
        pytest.skip(f'本机 Postgres {PG_HOST}:{PG_PORT} 不可用，'
                    'RBAC algorithm:read 实方言用例跳过')

    from sqlalchemy import create_engine

    import shared.models.database as database
    import auth_service.infrastructure.persistence.models  # noqa: F401
    import algorithm_service.infrastructure.persistence.models  # noqa: F401
    import device_service.infrastructure.persistence.models  # noqa: F401

    dbname = f'rbacalgo_{uuid.uuid4().hex[:10]}'
    admin = psycopg2.connect(
        host=PG_HOST, port=PG_PORT, user=PG_USER, password=PG_PASSWORD,
        dbname='postgres', connect_timeout=5)
    admin.autocommit = True
    cur = admin.cursor()
    # TEMPLATE template0：本机 template1 带中文 collation，直接建库会失败
    cur.execute(f'CREATE DATABASE {dbname} ENCODING utf8 TEMPLATE template0')
    cur.close()

    uri = f'postgresql://{PG_USER}:{PG_PASSWORD}@{PG_HOST}:{PG_PORT}/{dbname}'
    engine = create_engine(uri, pool_pre_ping=True)
    old_engine = database._engine
    database._engine = engine
    database._SessionFactory.configure(bind=engine)
    database.Base.metadata.create_all(engine)

    yield uri

    database.remove_db_session()
    database._SessionFactory.configure(bind=old_engine)
    database._engine = old_engine
    engine.dispose()
    cur = admin.cursor()
    cur.execute(f'DROP DATABASE IF EXISTS {dbname} WITH (FORCE)')
    cur.close()
    admin.close()


@pytest.fixture(autouse=True)
def _fresh_session(rbac_pg_db):
    """清主线程 session scope，避免先序用例缓存旧 engine 的 session。"""
    from shared.models.database import remove_db_session
    remove_db_session()
    yield
    remove_db_session()


@pytest.fixture()
def seeded_db(rbac_pg_db):
    """重放统一 seed 的 rbac 段两次：首次落地、二次验证幂等。"""
    first = _run_seed_rbac(rbac_pg_db)
    assert first.returncode == 0, first.stdout + first.stderr
    conn = psycopg2.connect(rbac_pg_db)
    try:
        cur = conn.cursor()
        cur.execute('SELECT count(*) FROM role_permissions')
        first_count = cur.fetchone()[0]
    finally:
        conn.close()

    second = _run_seed_rbac(rbac_pg_db)
    assert second.returncode == 0, second.stdout + second.stderr
    conn = psycopg2.connect(rbac_pg_db)
    try:
        cur = conn.cursor()
        cur.execute('SELECT count(*) FROM role_permissions')
        second_count = cur.fetchone()[0]
    finally:
        conn.close()
    assert second_count == first_count, (
        f'seed 重放不应新增 role_permissions 行: {first_count} → {second_count}')
    return rbac_pg_db


def _role_algorithm_perms(cur, role_name):
    cur.execute(
        "SELECT p.name FROM role_permissions rp "
        "JOIN roles r ON r.id = rp.role_id "
        "JOIN permissions p ON p.id = rp.permission_id "
        "WHERE r.name = %s AND p.name LIKE 'algorithm:%%' ORDER BY p.name",
        (role_name,))
    return [row[0] for row in cur.fetchall()]


def test_seed_replay_grants_device_admin_algorithm_read_idempotently(seeded_db):
    conn = psycopg2.connect(seeded_db)
    try:
        cur = conn.cursor()
        assert _role_algorithm_perms(cur, 'device_admin') == ['algorithm:read']
        assert _role_algorithm_perms(cur, 'guest') == []
        assert _role_algorithm_perms(cur, 'project_manager') == ['algorithm:read']

        cur.execute(
            "SELECT count(*) FROM role_permissions rp "
            "JOIN roles r ON r.id = rp.role_id "
            "JOIN permissions p ON p.id = rp.permission_id "
            "WHERE r.name = 'device_admin' AND p.name = 'algorithm:read'")
        assert cur.fetchone()[0] == 1
    finally:
        conn.close()


def _insert_login_user(role_name, password):
    """在临时库插入可登录用户（bcrypt 真实密码），返回用户名。"""
    from shared.models.database import get_db_session
    from auth_service.infrastructure.persistence.models import Role, User

    username = f'rbac_{role_name}_{uuid.uuid4().hex[:8]}'
    session = get_db_session()
    role = session.query(Role).filter_by(name=role_name).one()
    session.add(User(
        username=username,
        password_hash=bcrypt.hashpw(password.encode('utf-8'),
                                    bcrypt.gensalt()).decode('utf-8'),
        role_id=role.id,
        status='active',
    ))
    session.commit()
    return username


def _login_permissions(username, password):
    """走真实 auth_service LoginWithPassword（bcrypt + 角色权限解析）。"""
    from auth_service.interfaces.grpc.servicers import AuthServicer
    from shared.proto import auth_service_pb2 as auth_pb

    resp = AuthServicer().LoginWithPassword(auth_pb.LoginWithPasswordRequest(
        username=username, password=password))
    assert resp.success, resp.message
    return json.loads(resp.data)['permissions']


def _gateway_client(permissions, user_id=1):
    """最小网关 app：真实路由 + 权限中间件注入。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api_gateway.middleware import RequestAdapterMiddleware
    from api_gateway.routes.algorithm_bp import router as algorithm_router
    from api_gateway.routes.device_bp import router as device_router

    app = FastAPI()
    app.add_middleware(RequestAdapterMiddleware)

    @app.middleware('http')
    async def _inject_permissions(request, call_next):
        request.state.permissions = list(permissions)
        request.state.user_id = user_id
        request.state.username = 'rbac-test'
        return await call_next(request)

    app.include_router(algorithm_router, prefix='/api/v1/algorithm')
    app.include_router(device_router, prefix='/api/v1/test-devices')
    return TestClient(app)


def test_device_admin_login_can_read_algorithms_and_create_device(
        seeded_db, monkeypatch):
    from shared.models.database import get_db_session
    from algorithm_service.infrastructure.persistence.models import (
        AlgorithmDefinition,
    )

    algo_type = f'asr_{uuid.uuid4().hex[:8]}'
    session = get_db_session()
    session.add(AlgorithmDefinition(
        type=algo_type, name='RBAC 验收算法', status='online', deleted=False))
    session.commit()
    session.close()

    password = 'DeviceAdmin@123'
    username = _insert_login_user('device_admin', password)
    permissions = _login_permissions(username, password)
    assert 'algorithm:read' in permissions
    assert 'device:create' in permissions
    assert 'algorithm:definition_manage' not in permissions

    import api_gateway.application.services.algorithm.algorithm_query_service as aqs
    import api_gateway.application.services.device.device_command_service as dcs

    class _FakeAlgorithmAcl:
        def list_algorithms(self, status=None, group_id=None):
            return {'success': True, 'message': 'ok',
                    'data': {'items': [{'type': algo_type, 'name': 'RBAC 验收算法'}]}}

    class _FakeDeviceAcl:
        def __init__(self):
            self.created = []

        def create(self, data):
            self.created.append(data)
            return {'success': True, 'message': '设备注册成功',
                    'data': {'id': 9001}}

    fake_device_acl = _FakeDeviceAcl()
    monkeypatch.setattr(aqs, '_algorithm_acl', _FakeAlgorithmAcl())
    monkeypatch.setattr(dcs, '_device_acl', fake_device_acl)

    client = _gateway_client(permissions)

    resp = client.get('/api/v1/algorithm/definitions')
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body['success'] is True
    assert body['data']['items'][0]['type'] == algo_type

    payload = {
        'deviceName': 'RBAC 验收设备',
        'deviceType': 'phone',
        'model': 'M1',
        'system': 'Android',
        'system_version': '14',
        'app_name': 'demo',
        'app_version': '1.0',
        'supported_algorithms': [algo_type],
    }
    resp = client.post('/api/v1/test-devices', json=payload)
    assert resp.status_code == 201, resp.text
    assert resp.json()['success'] is True
    assert fake_device_acl.created[0]['supported_algorithms'] == [algo_type]

    # 算法关联守卫真实生效：不存在算法仍 400
    bad = dict(payload, supported_algorithms=['no_such_algorithm'])
    resp = client.post('/api/v1/test-devices', json=bad)
    assert resp.status_code == 400, resp.text
    assert '不存在' in resp.json()['message']


def test_guest_login_cannot_read_algorithms(seeded_db):
    password = 'Guest@1234'
    username = _insert_login_user('guest', password)
    permissions = _login_permissions(username, password)
    assert 'algorithm:read' not in permissions

    client = _gateway_client(permissions)
    resp = client.get('/api/v1/algorithm/definitions')
    assert resp.status_code == 403, resp.text
