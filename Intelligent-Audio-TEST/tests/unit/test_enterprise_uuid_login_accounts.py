# -*- coding: utf-8 -*-
"""企业统一认证 UUID + 多工号登录账号（auth_service 真实 SQLite 链路）。

覆盖：
- 创建用户带 enterprise_uuid（隐藏身份）→ 登录账号（工号）落 user_login_accounts；
- 同一 UUID 再次 OAuth 登录携带新工号 → 挂到同一用户下，多工号共用同一 user_id；
- 不同工号（格式不固定，不做格式校验）可用各自密码登录同一用户；
- 一个 UUID 只能绑定一个用户（冲突拒绝）；
- 账号已被其他用户占用时不抢占；
- 存量用户（仅 users.username/password_hash，无子表行）登录兜底与补建。
"""
import json
import os
import tempfile
import uuid

import pytest

os.environ.setdefault('DATABASE_URL',
                      'sqlite:///' + tempfile.mkdtemp(prefix='entuuid_')
                      + '/auth.db')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

from sqlalchemy import BigInteger
from sqlalchemy.ext.compiler import compiles

from shared.models.database import init_db, get_db_session, get_engine, remove_db_session

_RUN = uuid.uuid4().hex[:6]


@compiles(BigInteger, 'sqlite')
def _render_bigint_as_integer_sqlite(type_, compiler, **kw):
    return 'INTEGER'


@pytest.fixture(scope='module')
def svc():
    init_db(pool_size=3)
    engine = get_engine()
    remove_db_session()
    from shared.models.database import Base
    from auth_service.infrastructure.persistence.models import (
        Role, Permission, RolePermission, UserPermission, User,
        UserLoginAccount, CustomOAuthProvider,
    )
    Base.metadata.create_all(
        bind=engine,
        tables=[Role.__table__, Permission.__table__, RolePermission.__table__,
                UserPermission.__table__, User.__table__,
                UserLoginAccount.__table__, CustomOAuthProvider.__table__],
    )
    from auth_service.interfaces.grpc.servicers import AuthServicer
    yield AuthServicer()
    remove_db_session()


def _ok_data(resp):
    assert resp.success, resp.message
    return json.loads(resp.data) if resp.data else {}


class TestEnterpriseUuidLoginAccounts:

    def test_create_user_with_uuid_and_login_by_account(self, svc):
        from shared.proto import auth_service_pb2 as pb
        username = f'w{_RUN}001'
        uuid_val = f'uuid-{_RUN}-1'
        data = _ok_data(svc.CreateUser(pb.CreateUserRequest(
            username=username, email=f'{username}@x.com',
            password='Secret-123', enterprise_uuid=uuid_val)))
        user_id = data['user_id']

        # 按 UUID 查找
        by_uuid = _ok_data(svc.GetUserByOAuth(pb.GetUserByOAuthRequest(
            provider='enterprise-idp', subject=uuid_val)))
        assert by_uuid['id'] == user_id
        assert by_uuid['enterprise_uuid'] == uuid_val

        # 账号密码登录（主工号）
        login = _ok_data(svc.LoginWithPassword(pb.LoginWithPasswordRequest(
            username=username, password='Secret-123')))
        assert login['id'] == user_id

        # 子表存在主账号行
        from auth_service.infrastructure.persistence.models import (
            UserLoginAccount,
        )
        session = get_db_session()
        row = session.query(UserLoginAccount).filter_by(account=username).one()
        assert row.user_id == user_id
        assert row.password_hash

    def test_one_uuid_multiple_accounts_same_user(self, svc):
        from shared.proto import auth_service_pb2 as pb
        acc1 = f'y{_RUN}100'
        acc2 = f'zsy{_RUN}200'  # 故意不同格式：账号不校验格式
        uuid_val = f'uuid-{_RUN}-2'
        user_id = _ok_data(svc.CreateUser(pb.CreateUserRequest(
            username=acc1, password='Secret-123',
            enterprise_uuid=uuid_val)))['user_id']

        # 同一 UUID 携带新工号 OAuth 登录 → 挂到同一用户
        _ok_data(svc.AttachEnterpriseIdentity(pb.AttachEnterpriseIdentityRequest(
            user_id=user_id, enterprise_uuid=uuid_val,
            oauth_provider='enterprise-idp', oauth_subject=uuid_val,
            account=acc2)))

        # 新工号按账号查找命中同一用户
        found = _ok_data(svc.GetUserByUsername(
            pb.GetUserByUsernameRequest(username=acc2)))
        assert found['id'] == user_id

        # 给新工号设置密码后，两工号均可登录同一用户
        from auth_service.infrastructure.persistence.models import (
            UserLoginAccount,
        )
        from auth_service.infrastructure.persistence.user_repository import (
            _hash_password,
        )
        session = get_db_session()
        row = session.query(UserLoginAccount).filter_by(account=acc2).one()
        row.password_hash = _hash_password('Other-456')
        session.commit()

        assert _ok_data(svc.LoginWithPassword(pb.LoginWithPasswordRequest(
            username=acc1, password='Secret-123')))['id'] == user_id
        assert _ok_data(svc.LoginWithPassword(pb.LoginWithPasswordRequest(
            username=acc2, password='Other-456')))['id'] == user_id
        # 错误密码仍拒绝
        assert not svc.LoginWithPassword(pb.LoginWithPasswordRequest(
            username=acc2, password='Secret-123')).success

    def test_uuid_unique_per_user(self, svc):
        from shared.proto import auth_service_pb2 as pb
        uuid_val = f'uuid-{_RUN}-3'
        _ok_data(svc.CreateUser(pb.CreateUserRequest(
            username=f'w{_RUN}300', password='Secret-123',
            enterprise_uuid=uuid_val)))

        resp = svc.CreateUser(pb.CreateUserRequest(
            username=f'w{_RUN}301', password='Secret-123',
            enterprise_uuid=uuid_val))
        assert not resp.success
        err = json.loads(resp.data)
        assert err['error_code'] == 'ENTERPRISE_UUID_DUPLICATED'

        # 另一用户尝试绑定已被占用的 UUID → 拒绝
        other_id = _ok_data(svc.CreateUser(pb.CreateUserRequest(
            username=f'w{_RUN}302', password='Secret-123')))['user_id']
        resp2 = svc.AttachEnterpriseIdentity(pb.AttachEnterpriseIdentityRequest(
            user_id=other_id, enterprise_uuid=uuid_val,
            account=f'w{_RUN}302'))
        assert not resp2.success
        assert json.loads(resp2.data)['error_code'] == 'ENTERPRISE_UUID_DUPLICATED'

    def test_account_owned_by_other_user_not_stolen(self, svc):
        from shared.proto import auth_service_pb2 as pb
        acc1 = f'w{_RUN}400'
        acc2 = f'w{_RUN}401'
        user1 = _ok_data(svc.CreateUser(pb.CreateUserRequest(
            username=acc1, password='Secret-123',
            enterprise_uuid=f'uuid-{_RUN}-4')))['user_id']
        user2 = _ok_data(svc.CreateUser(pb.CreateUserRequest(
            username=acc2, password='Secret-123',
            enterprise_uuid=f'uuid-{_RUN}-5')))['user_id']

        # user2 的 UUID 登录携带 user1 的工号：不抢占该工号
        _ok_data(svc.AttachEnterpriseIdentity(pb.AttachEnterpriseIdentityRequest(
            user_id=user2, enterprise_uuid=f'uuid-{_RUN}-5',
            account=acc1)))

        found = _ok_data(svc.GetUserByUsername(
            pb.GetUserByUsernameRequest(username=acc1)))
        assert found['id'] == user1
        assert _ok_data(svc.LoginWithPassword(pb.LoginWithPasswordRequest(
            username=acc1, password='Secret-123')))['id'] == user1

    def test_legacy_user_without_account_row_fallback(self, svc):
        """存量/直插 users 行（无 user_login_accounts 行）仍可登录并补建。"""
        from shared.proto import auth_service_pb2 as pb
        from auth_service.infrastructure.persistence.models import User
        from auth_service.infrastructure.persistence.user_repository import (
            _hash_password,
        )
        session = get_db_session()
        username = f'legacy{_RUN}'
        po = User(username=username, password_hash=_hash_password('Secret-123'),
                  status='active')
        session.add(po)
        session.commit()
        user_id = po.id

        assert _ok_data(svc.LoginWithPassword(pb.LoginWithPasswordRequest(
            username=username, password='Secret-123')))['id'] == user_id

        # 首次企业登录绑定 UUID + 工号，补建主账号行
        _ok_data(svc.AttachEnterpriseIdentity(pb.AttachEnterpriseIdentityRequest(
            user_id=user_id, enterprise_uuid=f'uuid-{_RUN}-6',
            oauth_provider='enterprise-idp', oauth_subject=f'uuid-{_RUN}-6',
            account=username)))
        from auth_service.infrastructure.persistence.models import (
            UserLoginAccount,
        )
        session.expire_all()
        row = session.query(UserLoginAccount).filter_by(account=username).one()
        assert row.user_id == user_id
