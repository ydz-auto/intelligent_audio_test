# -*- coding: utf-8 -*-
"""User 聚合根 — 用户领域实体。

归属：auth_service（用户与权限上下文）
本文件为纯领域对象，不依赖 SQLAlchemy / db.Model。
PO 映射仍在 infrastructure/persistence/models/user_models.py。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import List, Optional


class UserStatus(Enum):
    """用户状态枚举。"""
    ACTIVE = 'active'        # 正常
    INACTIVE = 'inactive'    # 未激活
    LOCKED = 'locked'        # 锁定
    DELETED = 'deleted'      # 已删除


@dataclass
class UserAggregate:
    """用户聚合根。

    持有用户身份、状态、角色与权限集合，封装用户行为。
    所有字段为纯数据，不耦合任何 ORM。
    """
    id: Optional[int] = None
    username: str = ''
    email: Optional[str] = None
    role_id: Optional[int] = None
    status: str = 'active'
    permissions: List[str] = field(default_factory=list)
    # 生效权限数（INT-1465）：列表场景不加载 permissions，只带计数供列表页展示；
    # 详情场景仍以 permissions 明细为准，此字段不参与权限判断。
    permission_count: int = 0
    deleted: bool = False
    oauth_provider: Optional[str] = None
    oauth_subject: Optional[str] = None
    # 企业统一认证用户 UUID（隐藏身份：一人唯一，可关联多个工号登录账号）
    enterprise_uuid: Optional[str] = None
    display_name: Optional[str] = None  # 显示名（INT-697，可空；空=前端兜底 username）
    # 展示字段（仓储从 roles 表 join / PO 时间戳透出，聚合根不负责修改）
    role_name: str = ''
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    last_login_at: Optional[datetime] = None

    # ---- 状态变更 ----
    def lock(self) -> None:
        """锁定用户账户。"""
        self.status = UserStatus.LOCKED.value

    def unlock(self) -> None:
        """解锁用户账户（恢复为 active）。"""
        self.status = UserStatus.ACTIVE.value

    def is_active(self) -> bool:
        """是否处于可用状态（active 且未删除）。"""
        return (
            not self.deleted
            and self.status == UserStatus.ACTIVE.value
        )

    # ---- 权限 ----
    def has_permission(self, perm: str) -> bool:
        """判断是否拥有指定权限码（含通配 '*'）。"""
        if not self.is_active():
            return False
        if not perm:
            return False
        return perm in self.permissions or '*' in self.permissions

    def grant_permission(self, perm: str) -> None:
        """授予权限码（去重，幂等）。"""
        if not perm:
            return
        if perm not in self.permissions:
            self.permissions.append(perm)

    def revoke_permission(self, perm: str) -> None:
        """撤销权限码（不存在则无操作，幂等）。"""
        if perm in self.permissions:
            self.permissions.remove(perm)
