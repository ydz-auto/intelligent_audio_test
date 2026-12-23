# -*- coding: utf-8 -*-
"""auth_service 应用层 —— 命令（写操作）。

CQRS Command 侧：描述对用户与权限的写操作意图。
所有命令为 frozen dataclass，不可变，便于序列化与审计。

归属：auth_service（用户与权限上下文）
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional


@dataclass(frozen=True)
class RegisterUserCommand:
    """注册本地账号用户（用户名 + 密码）。

    password 为明文密码，由应用层下游（repository/infrastructure）
    负责哈希持久化；命令本身只承载意图，不处理哈希。
    """
    username: str
    email: str
    password: str
    role_id: Optional[int] = None


@dataclass(frozen=True)
class UpdateUserStatusCommand:
    """更新用户状态（active/inactive/locked/deleted）。"""
    user_id: int
    status: str
    operator_id: int = 0


@dataclass(frozen=True)
class GrantPermissionCommand:
    """向用户授予附加权限码。"""
    user_id: int
    permission: str
    operator_id: int = 0


@dataclass(frozen=True)
class RevokePermissionCommand:
    """撤销用户附加权限码。

    permission_id 优先：差量撤销语义按权限点 ID 编排；
    仅给 permission 码时按码解析。
    """
    user_id: int
    permission: str = ''
    permission_id: Optional[int] = None
    operator_id: int = 0


@dataclass(frozen=True)
class CreateUserCommand:
    """创建用户（OAuth 登录场景无密码；本地注册可带密码）。"""
    username: str
    email: Optional[str]
    oauth_provider: str
    oauth_subject: str
    role_id: Optional[int] = None
    role_name: str = ''
    password: str = ''
    operator_id: int = 0
    registered: bool = False  # 自助注册（INT-51）：审计事件区分管理员建号
    display_name: str = ''    # 显示名（INT-697，空串/未传=不填，落 NULL）
    enterprise_uuid: str = ''  # 企业统一认证用户 UUID（隐藏身份，可空）


@dataclass(frozen=True)
class AttachEnterpriseIdentityCommand:
    """绑定企业身份并挂载工号登录账号。

    - enterprise_uuid：企业统一认证回调返回的用户 UUID（唯一，一人一 UUID）；
    - oauth_provider / oauth_subject：兼容存量 users.oauth_* 字段查找；
    - account：本次 OAuth 登录携带的工号，挂到该用户名下（已有则幂等，
      已被其他用户占用则不抢占）。
    """
    user_id: int
    enterprise_uuid: str = ''
    oauth_provider: str = ''
    oauth_subject: str = ''
    account: str = ''
    operator_id: int = 0


@dataclass(frozen=True)
class DeleteUserCommand:
    """删除用户（软删除，置 status='deleted'）。"""
    user_id: int
    operator_id: int = 0


@dataclass(frozen=True)
class UpdateUserCommand:
    """更新用户资料（username/email/status/password，None=不修改）。

    display_name（INT-697）：None=不修改、''=清空、非空=设置。
    """
    user_id: int
    username: Optional[str] = None
    email: Optional[str] = None
    status: Optional[str] = None
    password: Optional[str] = None
    display_name: Optional[str] = None
    operator_id: int = 0


@dataclass(frozen=True)
class ChangePasswordCommand:
    """当前登录用户自助修改密码（INT-794 方案 A）。

    current_password 为明文原密码（网关 RSA 解密后经内网 gRPC 传递），
    new_password 为明文新密码，由应用层下游哈希落库；命令只承载意图。
    原密码校验失败语义（AUTH_CREDENTIALS_INVALID）与登录链防枚举一致。
    """
    user_id: int
    current_password: str
    new_password: str


@dataclass(frozen=True)
class UpdateSelfProfileCommand:
    """当前登录用户更新自我资料（INT-792）。

    服务端字段白名单：命令结构只承载 email——消息层不含
    username/status/password，从入口杜绝改非开放字段
    （防网关白名单漏配导致经 admin UpdateUser 路径改 username 等）。
    """
    user_id: int
    email: Optional[str] = None   # 空串=不修改；非空须为合法邮箱格式
    operator_id: int = 0


@dataclass(frozen=True)
class SetUserRoleCommand:
    """设置用户角色。"""
    user_id: int
    role_id: int
    operator_id: int = 0


@dataclass(frozen=True)
class CreateRoleCommand:
    """创建角色（is_system 固定 False，系统角色只由 seed 管理）。"""
    name: str
    description: str = ''
    permission_codes: List[str] = None
    operator_id: int = 0


@dataclass(frozen=True)
class UpdateRoleCommand:
    """更新角色信息（None=不修改；空串视为不修改由网关层归一）。"""
    role_id: int
    name: Optional[str] = None
    description: Optional[str] = None
    operator_id: int = 0


@dataclass(frozen=True)
class SetRolePermissionsCommand:
    """全量替换角色权限（permission_codes 为权限码列表）。"""
    role_id: int
    permission_codes: List[str] = None
    operator_id: int = 0


@dataclass(frozen=True)
class DeleteRoleCommand:
    """删除角色（连带 role_permissions）。"""
    role_id: int
    operator_id: int = 0


@dataclass(frozen=True)
class CreateOAuthProviderCommand:
    """创建自定义 OAuth 提供方（INT-51）。"""
    name: str
    slug: str
    client_id: str
    client_secret: str
    authorize_url: str
    token_url: str
    userinfo_url: str
    icon: str = ''
    enabled: bool = False
    scopes: str = ''
    user_id_field: str = ''
    username_field: str = ''
    display_name_field: str = ''
    email_field: str = ''
    operator_id: int = 0


@dataclass(frozen=True)
class UpdateOAuthProviderCommand:
    """更新 OAuth 提供方（None=不修改；client_secret None=保留原值）。"""
    provider_id: int
    name: Optional[str] = None
    slug: Optional[str] = None
    icon: Optional[str] = None
    enabled: Optional[bool] = None
    client_id: Optional[str] = None
    client_secret: Optional[str] = None
    authorize_url: Optional[str] = None
    token_url: Optional[str] = None
    userinfo_url: Optional[str] = None
    scopes: Optional[str] = None
    user_id_field: Optional[str] = None
    username_field: Optional[str] = None
    display_name_field: Optional[str] = None
    email_field: Optional[str] = None
    operator_id: int = 0


@dataclass(frozen=True)
class DeleteOAuthProviderCommand:
    """删除 OAuth 提供方。"""
    provider_id: int
    operator_id: int = 0


@dataclass(frozen=True)
class BindOAuthIdentityCommand:
    """当前登录用户绑定第三方身份（INT-147 对齐旧库 intent=bind 流程）。

    幂等语义对齐旧库 bind_current_user：同一用户重复绑定同一身份 =
    成功 no-op；身份已被其他用户绑定 → 领域异常（含 users 表 OAuth
    字段占用的身份一并判定冲突）。
    """
    user_id: int
    provider_id: int
    provider_user_id: str


@dataclass(frozen=True)
class UnbindOAuthIdentityCommand:
    """当前登录用户解绑指定提供方（幂等：无绑定也视为成功，对齐旧库）。"""
    user_id: int
    provider_id: int
