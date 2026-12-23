# -*- coding: utf-8 -*-
"""auth_service 应用层 —— 命令/查询处理器（CQRS Handler）。

设计要点：
- AuthCommandHandler 处理所有写命令，通过 user_repository 操作 UserAggregate；
- AuthQueryHandler 处理所有读查询，通过 user_repository / role_repository 返回领域实体；
- Handler 不直接 import 任何 PO（持久化对象），仅与领域实体打交道，
  保证应用层与 ORM/持久化解耦；
- Handler 不返回 HTTP 响应格式（不耦合 success_response/error_response），
  只返回领域对象或基础类型，由上层 interfaces 层负责包装响应；
- 领域校验失败抛 AuthDomainError（携带 AuthErrorCode）；
- 管理写命令成功落库后写 auth 审计事件（旁路，失败不阻断，INT-30）。

归属：auth_service（用户与权限上下文）
"""
from __future__ import annotations

from typing import List, Optional, Tuple

from auth_service.config.config import Config
from auth_service.domain.entities.user import UserAggregate
from auth_service.domain.entities.role import PermissionEntity, RoleEntity
from auth_service.domain.exceptions import AuthDomainError
from auth_service.domain.services.auth_service import (
    validate_email_format,
    validate_grant,
    validate_revoke,
    validate_role_deletion,
    validate_role_permission_set,
    validate_status_transition,
)
from auth_service.infrastructure.persistence.user_repository import (
    user_repository,
    role_repository,
)
from auth_service.infrastructure.persistence.oauth_provider_repository import (
    oauth_provider_repository,
)
from auth_service.infrastructure.persistence.oauth_binding_repository import (
    oauth_binding_repository,
)
from auth_service.domain.entities.oauth_provider import OAuthProviderEntity
from auth_service.domain.services.oauth_provider_service import (
    validate_provider_config,
)
from auth_service.application.services.auth_audit import write_auth_audit
from auth_service.application.commands.auth_commands import (
    RegisterUserCommand,
    UpdateUserStatusCommand,
    UpdateUserCommand,
    ChangePasswordCommand,
    UpdateSelfProfileCommand,
    GrantPermissionCommand,
    RevokePermissionCommand,
    CreateUserCommand,
    DeleteUserCommand,
    SetUserRoleCommand,
    CreateRoleCommand,
    UpdateRoleCommand,
    SetRolePermissionsCommand,
    DeleteRoleCommand,
    CreateOAuthProviderCommand,
    UpdateOAuthProviderCommand,
    DeleteOAuthProviderCommand,
    BindOAuthIdentityCommand,
    UnbindOAuthIdentityCommand,
    AttachEnterpriseIdentityCommand,
)
from auth_service.application.queries.auth_queries import (
    GetUserQuery,
    GetUserByUsernameQuery,
    GetUserByOAuthQuery,
    GetAuthModeQuery,
    ListUsersQuery,
    GetUserPermissionsQuery,
    ListRolesQuery,
    GetRoleQuery,
    ListPermissionsQuery,
    ListUserOverridesQuery,
    ListOAuthProvidersQuery,
    GetOAuthProviderQuery,
    GetOAuthProviderBySlugQuery,
    ListUserOAuthBindingsQuery,
)
from shared.models.common_enums import AuditEvent, AuthErrorCode
from .helpers import (
    ADMIN_PASSWORD_ERR_OUT_OF_RANGE, _raise_if, _validate_admin_password,
)

_AUDIT_MODULE_USER = 'user_management'
_AUDIT_MODULE_ROLE = 'role_management'
_AUDIT_MODULE_OAUTH = 'oauth_provider_management'

# 首个注册用户角色策略（INT-147 对齐旧库 New API 初始化语义）：
# 空库时首个自助注册 / OAuth 引导用户自动获得 admin，保证新部署
# 必有初始管理账号；后续用户走注册默认角色 guest。
_FIRST_USER_ROLE_NAME = 'admin'




# 用户管理入口密码长度契约（INT-1590）：admin 建号 / admin 改资料带密码时
# 8–128 位，非空才校验。这是「用户管理」产品面口径，与自助注册
# （网关 AUTH_PASSWORD_MIN_LENGTH 默认 6）和自助改密（同 6）不同入口，
# 不要合并；本校验是 gRPC 直连绕过网关时的兜底。




class AuthCommandHandler:
    """认证命令处理器 —— 处理所有用户与权限相关写操作。

    通过 user_repository / role_repository 持久化，不直接操作 PO。
    事务边界由调用方（如 interfaces 层的工作单元）决定 commit 时机，
    repository 写操作仅 flush。
    """

    def handle_register_user(self, cmd: RegisterUserCommand) -> int:
        """注册本地账号用户，返回新用户 ID。

        与 handle_create_user 共享创建逻辑（重名校验 + 密码哈希落库）。
        """
        create_cmd = CreateUserCommand(
            username=cmd.username,
            email=cmd.email,
            oauth_provider='',
            oauth_subject='',
            role_id=cmd.role_id,
            password=cmd.password,
            # 自助注册标记（INT-1590）：此前漏标会被当成 admin 建号，既让
            # 用户管理入口的 8–128 口径误伤注册（注册下限是 6），也让审计
            # 事件落成 AUTH_USER_CREATED。
            registered=True,
        )
        return self.handle_create_user(create_cmd)

    def handle_create_user(self, cmd: CreateUserCommand) -> int:
        """创建用户，返回新用户 ID。

        - username 必填且唯一（重名 → USERNAME_DUPLICATED）；
        - role_name 优先于 role_id 解析目标角色（默认注册走 role_name='guest'）；
        - 指定角色不存在 → ROLE_NOT_FOUND；
        - password 非空时由仓储哈希落库；admin 建号（registered=False）密码
          须 8–128 位（INT-1590），自助注册仍走网关的 6 位下限口径。
        """
        _raise_if(not cmd.username, '用户名不能为空', AuthErrorCode.USERNAME_DUPLICATED)
        if not cmd.registered:
            _validate_admin_password(cmd.password)
        _raise_if(
            user_repository.get_by_username(cmd.username) is not None,
            f'用户名已存在: {cmd.username}', AuthErrorCode.USERNAME_DUPLICATED,
        )
        enterprise_uuid = (cmd.enterprise_uuid or '').strip()
        if enterprise_uuid:
            _raise_if(
                user_repository.get_by_enterprise_uuid(enterprise_uuid) is not None,
                f'企业UUID已存在: {enterprise_uuid}',
                AuthErrorCode.ENTERPRISE_UUID_DUPLICATED,
            )
        role_id = self._resolve_role_id(cmd.role_name, cmd.role_id)
        if ((cmd.registered or (not cmd.role_name and not cmd.role_id))
                and user_repository.count_all() == 0):
            first_role = role_repository.get_by_name(_FIRST_USER_ROLE_NAME)
            if first_role is not None:
                role_id = first_role.id
        aggregate = UserAggregate(
            username=cmd.username,
            email=cmd.email,
            oauth_provider=cmd.oauth_provider,
            oauth_subject=cmd.oauth_subject,
            enterprise_uuid=enterprise_uuid or None,
            role_id=role_id,
            status='active',
            display_name=cmd.display_name or None,
        )
        user_id = user_repository.add(aggregate, password=cmd.password or None)
        # 自助注册与管理员建号审计事件区分（INT-51）
        event = (AuditEvent.AUTH_USER_REGISTERED if cmd.registered
                 else AuditEvent.AUTH_USER_CREATED)
        write_auth_audit(event, _AUDIT_MODULE_USER, {
            'operator_id': cmd.operator_id,
            'target_id': user_id,
            'delta': {
                'username': cmd.username, 'email': cmd.email,
                'role_id': role_id, 'oauth_provider': cmd.oauth_provider,
                'has_password': bool(cmd.password),
                'registered': cmd.registered,
                'display_name': cmd.display_name or None,
                'enterprise_uuid': enterprise_uuid or None,
            },
        })
        return user_id

    def handle_attach_enterprise_identity(
        self, cmd: AttachEnterpriseIdentityCommand
    ) -> None:
        """绑定企业 UUID 并挂载工号登录账号（OAuth 登录链路）。

        - 用户不存在 → USER_NOT_FOUND；
        - 用户已绑定其他企业 UUID，或该 UUID 已被其他用户占用 →
          ENTERPRISE_UUID_DUPLICATED；
        - 同 UUID 重复登录幂等；新工号挂载为同一用户下的登录账号（无密码）。
        """
        aggregate = user_repository.get_by_id(cmd.user_id)
        _raise_if(aggregate is None,
                  f'用户不存在: id={cmd.user_id}', AuthErrorCode.USER_NOT_FOUND)
        uuid = (cmd.enterprise_uuid or '').strip()
        if uuid:
            if aggregate.enterprise_uuid and aggregate.enterprise_uuid != uuid:
                raise AuthDomainError(
                    '用户已绑定其他企业UUID',
                    AuthErrorCode.ENTERPRISE_UUID_DUPLICATED,
                )
            holder = user_repository.get_by_enterprise_uuid(uuid)
            if holder is not None and holder.id != cmd.user_id:
                raise AuthDomainError(
                    '企业UUID已被其他用户占用',
                    AuthErrorCode.ENTERPRISE_UUID_DUPLICATED,
                )
        account = (cmd.account or '').strip()
        user_repository.attach_enterprise_identity(
            cmd.user_id,
            enterprise_uuid=uuid,
            oauth_provider=(cmd.oauth_provider or '').strip(),
            oauth_subject=(cmd.oauth_subject or '').strip(),
            account=account,
        )
        write_auth_audit(AuditEvent.AUTH_USER_UPDATED, _AUDIT_MODULE_USER, {
            'operator_id': cmd.operator_id,
            'target_id': cmd.user_id,
            'delta': {
                'enterprise_uuid': uuid or None,
                'account': account or None,
                'oauth_provider': cmd.oauth_provider or None,
            },
        })

    def _resolve_role_id(self, role_name: str,
                         role_id: Optional[int]) -> Optional[int]:
        """角色解析：role_name 优先（按名查 id），否则透传 role_id。

        指定了角色（名或 ID）但不存在 → ROLE_NOT_FOUND。
        """
        if role_name:
            role = role_repository.get_by_name(role_name)
            _raise_if(role is None,
                      f'角色不存在: {role_name}', AuthErrorCode.ROLE_NOT_FOUND)
            return role.id
        if role_id:
            role = role_repository.get_by_id(role_id)
            _raise_if(role is None,
                      f'角色不存在: id={role_id}', AuthErrorCode.ROLE_NOT_FOUND)
            return role.id
        return None

    def handle_update_status(self, cmd: UpdateUserStatusCommand) -> None:
        """更新用户状态（active/inactive/locked；软删除走 handle_delete_user）。"""
        validate_status_transition(cmd.status)
        _raise_if(
            user_repository.get_by_id(cmd.user_id) is None,
            f'用户不存在: id={cmd.user_id}', AuthErrorCode.USER_NOT_FOUND,
        )
        user_repository.update_status(cmd.user_id, cmd.status)
        write_auth_audit(AuditEvent.AUTH_USER_STATUS_CHANGED, _AUDIT_MODULE_USER, {
            'operator_id': cmd.operator_id,
            'target_id': cmd.user_id,
            'delta': {'status': cmd.status},
        })

    def handle_update_user(self, cmd: UpdateUserCommand) -> None:
        """更新用户资料（None 字段不修改）。

        - username 唯一性校验（改为已存在的用户名 → USERNAME_DUPLICATED）；
        - status 经 UserStatus 枚举校验（active/inactive/locked）；
        - password 非空时须 8–128 位（INT-1590，gRPC 直连同样拒绝），
          通过后由仓储哈希落库；None/空串=不修改。
        """
        aggregate = user_repository.get_by_id(cmd.user_id)
        _raise_if(aggregate is None,
                  f'用户不存在: id={cmd.user_id}', AuthErrorCode.USER_NOT_FOUND)
        _validate_admin_password(cmd.password)
        if cmd.username is not None and cmd.username != aggregate.username:
            _raise_if(not cmd.username, '用户名不能为空',
                      AuthErrorCode.USERNAME_DUPLICATED)
            existing = user_repository.get_by_username(cmd.username)
            _raise_if(existing is not None and existing.id != cmd.user_id,
                      f'用户名已存在: {cmd.username}',
                      AuthErrorCode.USERNAME_DUPLICATED)
        if cmd.status is not None:
            validate_status_transition(cmd.status)
        user_repository.update_user_fields(
            cmd.user_id,
            username=cmd.username,
            email=cmd.email,
            status=cmd.status,
            password=cmd.password or None,
            display_name=cmd.display_name,
        )
        # 规格§六：AUTH_USER_STATUS_CHANGED 含禁用/解锁/锁定（软删走 DeleteUser）；
        # 仅资料字段变更才落 AUTH_USER_UPDATED
        event = (
            AuditEvent.AUTH_USER_STATUS_CHANGED
            if cmd.status is not None
            else AuditEvent.AUTH_USER_UPDATED
        )
        write_auth_audit(event, _AUDIT_MODULE_USER, {
            'operator_id': cmd.operator_id,
            'target_id': cmd.user_id,
            'delta': {
                'username': cmd.username, 'email': cmd.email,
                'status': cmd.status, 'password_changed': bool(cmd.password),
                'display_name': cmd.display_name,
            },
        })

    def handle_change_password(self, cmd: ChangePasswordCommand) -> None:
        """当前登录用户自助修改密码（INT-794 方案 A）。

        - 用户不存在 → USER_NOT_FOUND；
        - 原密码校验失败（或无本地密码，如 OAuth 用户）→ AUTH_CREDENTIALS_INVALID
          （网关映射 401 + code:106，与登录链防枚举语义一致）；
        - 新密码最短长度由网关侧统一校验（复用 AUTH_PASSWORD_MIN_LENGTH），
          服务端不做二次截断/兜底，保持注册链路同口径；
        - 落库走 update_user_fields(password=...)（bcrypt 哈希），成功落
          AUTH_PASSWORD_CHANGED 审计（旁路）。
        """
        _raise_if(
            user_repository.get_by_id(cmd.user_id) is None,
            f'用户不存在: id={cmd.user_id}', AuthErrorCode.USER_NOT_FOUND,
        )
        if not user_repository.verify_password_by_user_id(
                cmd.user_id, cmd.current_password):
            raise AuthDomainError(
                '当前密码错误', AuthErrorCode.AUTH_CREDENTIALS_INVALID,
            )
        user_repository.update_user_fields(cmd.user_id, password=cmd.new_password)
        write_auth_audit(AuditEvent.AUTH_PASSWORD_CHANGED, _AUDIT_MODULE_USER, {
            'operator_id': cmd.user_id,
            'target_id': cmd.user_id,
            'delta': {'password_changed': True},
        })

    def handle_update_self_profile(self, cmd: UpdateSelfProfileCommand) -> None:
        """当前登录用户更新自我资料（INT-792：仅 email，服务端字段白名单）。

        - 目标=操作人（网关 JWT 注入，operator_id 同 user_id）；
          用户不存在 → USER_NOT_FOUND；
        - 命令结构只承载 email（无 username/status/password 字段），
          从入口杜绝改非开放字段；
        - email 空串=不修改（对齐 admin UpdateUser 空串语义）；
        - 非空 email 格式校验（validate_email_format）。
        """
        _raise_if(
            user_repository.get_by_id(cmd.user_id) is None,
            f'用户不存在: id={cmd.user_id}', AuthErrorCode.USER_NOT_FOUND,
        )
        if cmd.email is not None:
            email = cmd.email.strip()
            validate_email_format(email)
            if email:
                user_repository.update_user_fields(cmd.user_id, email=email)
        write_auth_audit(AuditEvent.AUTH_USER_UPDATED, _AUDIT_MODULE_USER, {
            'operator_id': cmd.operator_id,
            'target_id': cmd.user_id,
            'delta': {'email': cmd.email},
        })

    def handle_delete_user(self, cmd: DeleteUserCommand) -> bool:
        """软删除用户（status='deleted'），返回是否执行了删除。

        - 不可删除自己（SELF_OPERATION_FORBIDDEN，防自我锁死）；
        - 目标不存在 → USER_NOT_FOUND。
        """
        _raise_if(
            cmd.operator_id and cmd.operator_id == cmd.user_id,
            '不允许删除当前登录用户自己', AuthErrorCode.SELF_OPERATION_FORBIDDEN,
        )
        _raise_if(
            user_repository.get_by_id(cmd.user_id) is None,
            f'用户不存在: id={cmd.user_id}', AuthErrorCode.USER_NOT_FOUND,
        )
        deleted = user_repository.soft_delete(cmd.user_id)
        if deleted:
            write_auth_audit(AuditEvent.AUTH_USER_STATUS_CHANGED,
                             _AUDIT_MODULE_USER, {
                                 'operator_id': cmd.operator_id,
                                 'target_id': cmd.user_id,
                                 'delta': {'status': 'deleted'},
                             })
        return deleted

    def handle_set_user_role(self, cmd: SetUserRoleCommand) -> None:
        """设置用户角色（管理端分配角色）。

        - 不可修改自己的角色（SELF_OPERATION_FORBIDDEN，防自我降权锁死）；
        - 用户不存在或已软删除 → USER_NOT_FOUND（软删除用户对管理接口不可见）；
        - 角色不存在 → ROLE_NOT_FOUND。
        """
        _raise_if(
            cmd.operator_id and cmd.operator_id == cmd.user_id,
            '不允许修改当前登录用户自己的角色',
            AuthErrorCode.SELF_OPERATION_FORBIDDEN,
        )
        aggregate = user_repository.get_by_id(cmd.user_id)
        _raise_if(
            aggregate is None or aggregate.deleted,
            f'用户不存在: id={cmd.user_id}', AuthErrorCode.USER_NOT_FOUND,
        )
        role = role_repository.get_by_id(cmd.role_id)
        _raise_if(role is None,
                  f'角色不存在: id={cmd.role_id}', AuthErrorCode.ROLE_NOT_FOUND)
        aggregate.role_id = role.id
        user_repository.save(aggregate)
        write_auth_audit(AuditEvent.AUTH_USER_ROLE_ASSIGNED, _AUDIT_MODULE_USER, {
            'operator_id': cmd.operator_id,
            'target_id': cmd.user_id,
            'delta': {'role_id': role.id, 'role_name': role.name},
        })

    def handle_grant_permission(self, cmd: GrantPermissionCommand) -> int:
        """向用户授予附加权限码（差量 upsert override granted=True），返回权限点 ID。

        - 通配 '*' 拒绝授予（WILDCARD_FORBIDDEN）；
        - 用户不存在 → USER_NOT_FOUND；权限码不存在 → PERMISSION_NOT_FOUND；
        - 幂等：重复授予覆盖同一 override 行，不产生重复数据。
        """
        validate_grant(cmd.permission)
        _raise_if(
            user_repository.get_by_id(cmd.user_id) is None,
            f'用户不存在: id={cmd.user_id}', AuthErrorCode.USER_NOT_FOUND,
        )
        perm = role_repository.get_permission_by_code(cmd.permission)
        _raise_if(perm is None,
                  f'权限不存在: {cmd.permission}', AuthErrorCode.PERMISSION_NOT_FOUND)
        user_repository.upsert_override(cmd.user_id, perm.id, granted=True)
        write_auth_audit(AuditEvent.AUTH_USER_PERMISSION_GRANTED,
                         _AUDIT_MODULE_USER, {
                             'operator_id': cmd.operator_id,
                             'target_id': cmd.user_id,
                             'delta': {
                                 'permission_id': perm.id,
                                 'permission': perm.code,
                                 'granted': True,
                             },
                         })
        return perm.id

    def handle_revoke_permission(self, cmd: RevokePermissionCommand) -> str:
        """差量撤销用户权限，返回执行动作（override_revoke/delete_grant/noop）。

        编排语义（spec §五.3）：
        0. 通配 '*' 拒绝撤销（WILDCARD_FORBIDDEN，与授予双向封禁）；
        1. 权限点不存在（按 permission_id 或 permission 码定位）→ PERMISSION_NOT_FOUND；
        2. 权限 ∈ 用户角色基线 → upsert_override(granted=False)（覆盖撤销角色权限）；
        3. 否则存在 granted=True 的 override 行 → delete_override（收回附加授予）；
        4. 否则幂等 no-op 返回成功。
        """
        _raise_if(
            user_repository.get_by_id(cmd.user_id) is None,
            f'用户不存在: id={cmd.user_id}', AuthErrorCode.USER_NOT_FOUND,
        )
        perm = self._resolve_permission(cmd)
        validate_revoke(perm.code)
        baseline = set(user_repository.get_user_role_baseline(cmd.user_id))
        action = 'noop'
        if perm.code in baseline:
            user_repository.upsert_override(cmd.user_id, perm.id, granted=False)
            action = 'override_revoke'
        else:
            overrides = {
                o['permission_id']: o
                for o in user_repository.list_overrides(cmd.user_id)
            }
            row = overrides.get(perm.id)
            if row is not None and row['granted']:
                user_repository.delete_override(cmd.user_id, perm.id)
                action = 'delete_grant'
        if action != 'noop':
            write_auth_audit(AuditEvent.AUTH_USER_PERMISSION_REVOKED,
                             _AUDIT_MODULE_USER, {
                                 'operator_id': cmd.operator_id,
                                 'target_id': cmd.user_id,
                                 'delta': {
                                     'permission_id': perm.id,
                                     'permission': perm.code,
                                     'action': action,
                                 },
                             })
        return action

    def _resolve_permission(self, cmd: RevokePermissionCommand) -> PermissionEntity:
        """按 permission_id 优先解析权限点，其次 permission 码。"""
        if cmd.permission_id:
            perm = role_repository.get_permission_by_id(cmd.permission_id)
            _raise_if(perm is None,
                      f'权限不存在: id={cmd.permission_id}',
                      AuthErrorCode.PERMISSION_NOT_FOUND)
            return perm
        perm = role_repository.get_permission_by_code(cmd.permission or '')
        _raise_if(perm is None,
                  f'权限不存在: {cmd.permission}', AuthErrorCode.PERMISSION_NOT_FOUND)
        return perm

    def handle_create_role(self, cmd: CreateRoleCommand) -> int:
        """创建自定义角色（is_system 固定 False），返回新角色 ID。

        - name 唯一（重名 → ROLE_NAME_DUPLICATED）；
        - 未知权限码 → PERMISSION_NOT_FOUND；
        - 权限映射随创建一并写入。
        """
        _raise_if(not cmd.name, '角色名不能为空', AuthErrorCode.ROLE_NAME_DUPLICATED)
        _raise_if(
            role_repository.get_by_name(cmd.name) is not None,
            f'角色名已存在: {cmd.name}', AuthErrorCode.ROLE_NAME_DUPLICATED,
        )
        permission_ids = self._resolve_permission_ids(cmd.permission_codes or [])
        role_id = role_repository.add(cmd.name, cmd.description, is_system=False)
        role_repository.set_permissions(role_id, permission_ids)
        write_auth_audit(AuditEvent.AUTH_ROLE_CREATED, _AUDIT_MODULE_ROLE, {
            'operator_id': cmd.operator_id,
            'target_id': role_id,
            'delta': {
                'name': cmd.name, 'description': cmd.description,
                'permission_codes': list(cmd.permission_codes or []),
            },
        })
        return role_id

    def handle_update_role(self, cmd: UpdateRoleCommand) -> None:
        """更新角色信息（name/description，None=不修改）。

        name 唯一性校验（重名 → ROLE_NAME_DUPLICATED）。
        """
        role = role_repository.get_by_id(cmd.role_id)
        _raise_if(role is None,
                  f'角色不存在: id={cmd.role_id}', AuthErrorCode.ROLE_NOT_FOUND)
        if cmd.name is not None and cmd.name != role.name:
            _raise_if(not cmd.name, '角色名不能为空',
                      AuthErrorCode.ROLE_NAME_DUPLICATED)
            existing = role_repository.get_by_name(cmd.name)
            _raise_if(existing is not None and existing.id != cmd.role_id,
                      f'角色名已存在: {cmd.name}',
                      AuthErrorCode.ROLE_NAME_DUPLICATED)
        entity = RoleEntity(
            id=role.id,
            name=cmd.name if cmd.name is not None else role.name,
            description=(cmd.description
                         if cmd.description is not None else role.description),
            is_system=role.is_system,
        )
        role_repository.save(entity)
        write_auth_audit(AuditEvent.AUTH_ROLE_UPDATED, _AUDIT_MODULE_ROLE, {
            'operator_id': cmd.operator_id,
            'target_id': cmd.role_id,
            'delta': {'name': cmd.name, 'description': cmd.description},
        })

    def handle_set_role_permissions(self, cmd: SetRolePermissionsCommand) -> List[str]:
        """全量替换角色权限映射，返回最终生效权限码列表。

        - admin 角色的 '*' 不可移除（WILDCARD_FORBIDDEN）；
        - 未知权限码 → PERMISSION_NOT_FOUND。
        """
        role = role_repository.get_by_id(cmd.role_id)
        _raise_if(role is None,
                  f'角色不存在: id={cmd.role_id}', AuthErrorCode.ROLE_NOT_FOUND)
        validate_role_permission_set(role.name, cmd.permission_codes or [])
        permission_ids = self._resolve_permission_ids(cmd.permission_codes or [])
        role_repository.set_permissions(cmd.role_id, permission_ids)
        write_auth_audit(AuditEvent.AUTH_ROLE_PERMISSIONS_SET,
                         _AUDIT_MODULE_ROLE, {
                             'operator_id': cmd.operator_id,
                             'target_id': cmd.role_id,
                             'delta': {
                                 'role_name': role.name,
                                 'permission_codes':
                                     list(cmd.permission_codes or []),
                             },
                         })
        return list(cmd.permission_codes or [])

    def handle_delete_role(self, cmd: DeleteRoleCommand) -> None:
        """删除角色（连带 role_permissions 行）。

        - 系统内置角色 → ROLE_IS_SYSTEM；
        - 仍有用户引用 → ROLE_IN_USE（提示先迁移）。
        """
        role = role_repository.get_by_id(cmd.role_id)
        _raise_if(role is None,
                  f'角色不存在: id={cmd.role_id}', AuthErrorCode.ROLE_NOT_FOUND)
        validate_role_deletion(role.is_system, role_repository.count_users(cmd.role_id))
        role_repository.delete(cmd.role_id)
        write_auth_audit(AuditEvent.AUTH_ROLE_DELETED, _AUDIT_MODULE_ROLE, {
            'operator_id': cmd.operator_id,
            'target_id': cmd.role_id,
            'delta': {'name': role.name},
        })

    def _resolve_permission_ids(self, codes: List[str]) -> List[int]:
        """权限码列表 → 权限点 ID 列表（未知码 → PERMISSION_NOT_FOUND）。"""
        ids: List[int] = []
        for code in dict.fromkeys(codes or []):
            perm = role_repository.get_permission_by_code(code)
            _raise_if(perm is None,
                      f'权限不存在: {code}', AuthErrorCode.PERMISSION_NOT_FOUND)
            ids.append(perm.id)
        return ids

    # ---- OAuth 提供方管理（INT-51）----

    def handle_create_oauth_provider(self, cmd: CreateOAuthProviderCommand) -> int:
        """创建自定义 OAuth 提供方，返回新 ID。

        - name/slug/client_id/client_secret/三端点必填，slug 规则校验；
        - slug 唯一（重复 → OAUTH_SLUG_DUPLICATED）；
        - 字段映射缺省自动补默认值（validate_provider_config 就地填充）。
        """
        entity = OAuthProviderEntity(
            name=cmd.name.strip(), slug=cmd.slug, icon=cmd.icon,
            enabled=cmd.enabled, client_id=cmd.client_id,
            client_secret=cmd.client_secret,
            authorize_url=cmd.authorize_url, token_url=cmd.token_url,
            userinfo_url=cmd.userinfo_url, scopes=cmd.scopes,
            user_id_field=cmd.user_id_field,
            username_field=cmd.username_field,
            display_name_field=cmd.display_name_field,
            email_field=cmd.email_field,
        )
        validate_provider_config(entity)
        _raise_if(
            oauth_provider_repository.slug_exists(entity.slug),
            f'slug 已被占用: {entity.slug}', AuthErrorCode.OAUTH_SLUG_DUPLICATED,
        )
        provider_id = oauth_provider_repository.add(entity)
        write_auth_audit(AuditEvent.AUTH_OAUTH_PROVIDER_CREATED,
                         _AUDIT_MODULE_OAUTH, {
                             'operator_id': cmd.operator_id,
                             'target_id': provider_id,
                             'delta': {
                                 'name': entity.name, 'slug': entity.slug,
                                 'enabled': entity.enabled,
                                 'client_id': entity.client_id,
                                 'authorize_url': entity.authorize_url,
                             },
                         })
        return provider_id

    def handle_update_oauth_provider(self, cmd: UpdateOAuthProviderCommand) -> None:
        """更新 OAuth 提供方（None=不修改；client_secret 空串=保留原值）。

        - 提供方不存在 → OAUTH_PROVIDER_NOT_FOUND；
        - slug 变更时唯一性校验（OAUTH_SLUG_DUPLICATED）；
        - 变更后整体重校验配置（含必填端点与字段映射默认值）。
        """
        entity = oauth_provider_repository.get_by_id(cmd.provider_id)
        _raise_if(entity is None,
                  f'提供方不存在: id={cmd.provider_id}',
                  AuthErrorCode.OAUTH_PROVIDER_NOT_FOUND)
        old_slug = entity.slug
        if cmd.name is not None:
            entity.name = cmd.name.strip()
        if cmd.slug is not None:
            entity.slug = cmd.slug
        if cmd.icon is not None:
            entity.icon = cmd.icon
        if cmd.enabled is not None:
            entity.enabled = cmd.enabled
        if cmd.client_id is not None:
            entity.client_id = cmd.client_id
        if cmd.client_secret:  # None/空串均保留原值
            entity.client_secret = cmd.client_secret
        if cmd.authorize_url is not None:
            entity.authorize_url = cmd.authorize_url
        if cmd.token_url is not None:
            entity.token_url = cmd.token_url
        if cmd.userinfo_url is not None:
            entity.userinfo_url = cmd.userinfo_url
        if cmd.scopes is not None:
            entity.scopes = cmd.scopes
        if cmd.user_id_field is not None:
            entity.user_id_field = cmd.user_id_field
        if cmd.username_field is not None:
            entity.username_field = cmd.username_field
        if cmd.display_name_field is not None:
            entity.display_name_field = cmd.display_name_field
        if cmd.email_field is not None:
            entity.email_field = cmd.email_field
        validate_provider_config(entity)
        if entity.slug != old_slug:
            _raise_if(
                oauth_provider_repository.slug_exists(entity.slug,
                                                      exclude_id=entity.id),
                f'slug 已被占用: {entity.slug}',
                AuthErrorCode.OAUTH_SLUG_DUPLICATED,
            )
        oauth_provider_repository.save(entity)
        write_auth_audit(AuditEvent.AUTH_OAUTH_PROVIDER_UPDATED,
                         _AUDIT_MODULE_OAUTH, {
                             'operator_id': cmd.operator_id,
                             'target_id': entity.id,
                             'delta': {
                                 'name': entity.name, 'slug': entity.slug,
                                 'enabled': entity.enabled,
                                 'slug_changed': entity.slug != old_slug,
                                 'secret_changed': bool(cmd.client_secret),
                             },
                         })

    def handle_delete_oauth_provider(self, cmd: DeleteOAuthProviderCommand) -> None:
        """删除 OAuth 提供方（不存在 → OAUTH_PROVIDER_NOT_FOUND）。

        用户侧 oauth_provider 字段按 slug 字符串存储，删除提供方
        不级联改写用户（历史用户保留登录记录，重新配置同 slug 可续登）。
        """
        entity = oauth_provider_repository.get_by_id(cmd.provider_id)
        _raise_if(entity is None,
                  f'提供方不存在: id={cmd.provider_id}',
                  AuthErrorCode.OAUTH_PROVIDER_NOT_FOUND)
        oauth_provider_repository.delete(cmd.provider_id)
        write_auth_audit(AuditEvent.AUTH_OAUTH_PROVIDER_DELETED,
                         _AUDIT_MODULE_OAUTH, {
                             'operator_id': cmd.operator_id,
                             'target_id': cmd.provider_id,
                             'delta': {'name': entity.name,
                                       'slug': entity.slug},
                         })

    # ---- 第三方账号绑定（INT-147 对齐旧库 intent=bind 流程）----

    def handle_bind_oauth_identity(self, cmd: BindOAuthIdentityCommand) -> dict:
        """当前登录用户绑定第三方身份，返回绑定视图 dict。

        冲突语义对齐旧库 bind_current_user：
        - 身份 (provider_id, provider_user_id) 已绑定其他用户 → 异常；
        - 身份被 users 表 OAuth 字段占用（预置 huawei 历史行）且属主非
          当前用户 → 同样视为已绑定冲突；
        - 当前用户重复绑定同一身份 → 幂等成功（no-op）。
        """
        _raise_if(
            user_repository.get_by_id(cmd.user_id) is None,
            f'用户不存在: id={cmd.user_id}', AuthErrorCode.USER_NOT_FOUND,
        )
        provider = oauth_provider_repository.get_by_id(cmd.provider_id)
        _raise_if(provider is None,
                  f'提供方不存在: id={cmd.provider_id}',
                  AuthErrorCode.OAUTH_PROVIDER_NOT_FOUND)
        existing = oauth_binding_repository.get_by_provider_identity(
            cmd.provider_id, cmd.provider_user_id)
        if existing is not None and existing.user_id != cmd.user_id:
            # 身份冲突未归类 AuthErrorCode（泛化错误 → 网关 400）
            raise AuthDomainError('该第三方账号已被其他用户绑定')
        holder = user_repository.get_by_oauth(
            provider.slug, cmd.provider_user_id)
        if holder is not None and holder.id != cmd.user_id:
            raise AuthDomainError('该第三方账号已被其他用户绑定')
        if existing is None:
            oauth_binding_repository.add(
                cmd.user_id, cmd.provider_id, cmd.provider_user_id)
        return {
            'provider_id': provider.id,
            'provider_name': provider.name,
            'provider_slug': provider.slug,
            'provider_icon': provider.icon,
            'provider_user_id': cmd.provider_user_id,
        }

    def handle_unbind_oauth_identity(self, cmd: UnbindOAuthIdentityCommand) -> None:
        """解绑指定提供方（幂等：无绑定行也视为成功，对齐旧库）。"""
        oauth_binding_repository.delete_by_user_and_provider(
            cmd.user_id, cmd.provider_id)


class AuthQueryHandler:
    """认证查询处理器 —— 处理所有用户与权限相关读操作。

    通过 user_repository / role_repository 查询，返回领域实体，
    不泄漏 PO 结构。
    """

    def handle_get_user(self, query: GetUserQuery) -> UserAggregate:
        """按用户 ID 查询用户聚合（含生效权限），不存在抛 USER_NOT_FOUND。"""
        user = user_repository.get_by_id(query.user_id)
        if user is None:
            raise AuthDomainError(
                f'用户不存在: id={query.user_id}', AuthErrorCode.USER_NOT_FOUND,
            )
        return user

    def handle_get_user_by_username(
        self, query: GetUserByUsernameQuery
    ) -> Optional[UserAggregate]:
        """按用户名查询用户聚合（登录链路：不存在返回 None，不抛错）。"""
        return user_repository.get_by_username(query.username)

    def handle_get_user_by_oauth(
        self, query: GetUserByOAuthQuery
    ) -> Optional[UserAggregate]:
        """按 OAuth 提供商与外部主体 ID 查询用户聚合。

        查找顺序对齐旧库 OAuthService.find_or_create_user「首查绑定」
        （INT-147 审计 P1：绑定的第三方身份必须参与 OAuth 登录，否则绑定
        后登录稳定进孤儿账号且自锁）：
        ① user_oauth_bindings (provider_id, provider_user_id)——slug 经
           提供方仓储解析得 provider_id，命中即登录绑定账号；
        ② 回退 users.oauth 字段查找（预置 huawei 存量兼容，未绑定身份照常命中）。
        """
        provider = oauth_provider_repository.get_by_slug(query.provider)
        if provider is not None:
            binding = oauth_binding_repository.get_by_provider_identity(
                provider.id, query.subject)
            if binding is not None:
                bound_user = user_repository.get_by_id(binding.user_id)
                if bound_user is None:
                    # 绑定行存在而用户缺失属数据不一致（对齐旧库
                    # 「绑定用户不存在」显式报错），不得静默放行使网关
                    # 另建孤儿账号
                    raise AuthDomainError(
                        f'绑定用户不存在: binding_id={binding.id}',
                        AuthErrorCode.USER_NOT_FOUND,
                    )
                return bound_user
        # 企业统一认证 UUID（一人一 UUID，可关联多个工号登录账号）
        by_uuid = user_repository.get_by_enterprise_uuid(query.subject)
        if by_uuid is not None:
            return by_uuid
        return user_repository.get_by_oauth(query.provider, query.subject)

    def handle_list_users(
        self, query: ListUsersQuery
    ) -> Tuple[int, List[UserAggregate]]:
        """分页查询用户列表，返回 (总数, 当前页用户聚合列表)。

        status 为 None 表示不过滤状态；keyword 模糊匹配 username/email；
        role_id 过滤指定角色的用户。
        """
        return user_repository.list_users(
            page=query.page,
            page_size=query.page_size,
            status=query.status,
            keyword=query.keyword,
            role_id=query.role_id,
        )

    def handle_get_user_permissions(
        self, query: GetUserPermissionsQuery
    ) -> List[str]:
        """获取用户生效权限码列表。"""
        return user_repository.get_user_permissions(query.user_id)

    def handle_list_roles(self, query: ListRolesQuery) -> List[RoleEntity]:
        """列出全部角色（含权限码列表与 is_system 标记）。"""
        return role_repository.get_all()

    def handle_get_role(self, query: GetRoleQuery) -> RoleEntity:
        """按角色 ID 查询角色（含权限码列表），不存在抛 ROLE_NOT_FOUND。"""
        role = role_repository.get_by_id(query.role_id)
        if role is None:
            raise AuthDomainError(
                f'角色不存在: id={query.role_id}', AuthErrorCode.ROLE_NOT_FOUND,
            )
        return role

    def handle_list_permissions(self, query: ListPermissionsQuery) -> List[PermissionEntity]:
        """列出全部权限点（含描述，按 id 升序）。"""
        return role_repository.list_permissions()

    def handle_list_user_overrides(
        self, query: ListUserOverridesQuery
    ) -> List[dict]:
        """列出用户权限 override 明细 [{permission_id, code, granted}]。"""
        return user_repository.list_overrides(query.user_id)

    # ---- OAuth 提供方查询（INT-51）----

    def handle_list_oauth_providers(
        self, query: ListOAuthProvidersQuery
    ) -> List[OAuthProviderEntity]:
        """列出 OAuth 提供方（include_disabled=False 仅启用）。"""
        return oauth_provider_repository.get_all(
            include_disabled=query.include_disabled)

    def handle_get_oauth_provider(
        self, query: GetOAuthProviderQuery
    ) -> OAuthProviderEntity:
        """按 ID 获取提供方，不存在抛 OAUTH_PROVIDER_NOT_FOUND。"""
        entity = oauth_provider_repository.get_by_id(query.provider_id)
        _raise_if(entity is None,
                  f'提供方不存在: id={query.provider_id}',
                  AuthErrorCode.OAUTH_PROVIDER_NOT_FOUND)
        return entity

    def handle_get_oauth_provider_by_slug(
        self, query: GetOAuthProviderBySlugQuery
    ) -> Optional[OAuthProviderEntity]:
        """按 slug 获取提供方（登录链路：不存在返回 None，不抛错）。"""
        return oauth_provider_repository.get_by_slug(query.slug)

    def handle_verify_credentials(
        self, query: VerifyCredentialsQuery
    ) -> Optional[UserAggregate]:
        """账号(用户名或邮箱)+密码凭证校验（登录链路，只读；失败返回 None 不抛错）。"""
        return user_repository.verify_password(query.username, query.password)

    def handle_list_user_oauth_bindings(
        self, query: ListUserOAuthBindingsQuery
    ) -> List[dict]:
        """列出用户第三方账号绑定视图（提供方已删除的行静默跳过，对齐旧库）。"""
        bindings = oauth_binding_repository.list_by_user(query.user_id)
        result = []
        for binding in bindings:
            provider = oauth_provider_repository.get_by_id(binding.provider_id)
            if provider is None:
                continue
            result.append({
                'provider_id': provider.id,
                'provider_name': provider.name,
                'provider_slug': provider.slug,
                'provider_icon': provider.icon,
                'provider_user_id': binding.provider_user_id,
            })
        return result

    def handle_get_auth_mode(self, query: GetAuthModeQuery) -> str:
        """当前生效认证模式（INT-180 启动自检；仅回枚举值，无其他配置）。

        读 auth_service 自身 AUTH_MODE 环境注入；compose 与 api_gateway
        注入同一变量保持两侧一致。非法取值经枚举归一抛错（启动即自曝）。
        """
        from auth_service.config.config import Config
        from shared.constants.auth_mode import normalize_auth_mode
        return normalize_auth_mode(Config.AUTH_MODE)
