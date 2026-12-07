# -*- coding: utf-8 -*-
"""回收站仓储（INT-141，task_service 分治域：task|testcase）

- 列表：deleted=True 项 + 删除人/删除时间
- 恢复：单个+批量统一入口（复用 batch_restore 口径：deleted=False、deleted_at=None）
- purge：物理删除，子→父顺序对齐 TaskServiceCleaner.hard_delete_expired；
  purge 仅针对当前处于软删除状态的行，活跃行不受影响

SQL 写法跨库兼容（PostgreSQL 生产 / SQLite 测试）：模糊匹配用
``lower(col) LIKE lower(:kw)``，不使用 ILIKE。
"""
from sqlalchemy import text, bindparam

from shared.infrastructure.purge_permission import filter_purgeable_owners
from shared.infrastructure.user_context import get_current_user_id
from shared.models.database import get_db_session, utc8now
from shared.utils.db_session import with_session


def _bind_in(sql: str):
    return text(sql).bindparams(bindparam('ids', expanding=True))


def _visibility_where(table_alias: str, user_id, is_admin: bool):
    """INT-423 回收站行级可见性 WHERE 片段（非 admin 仅 shared 或自己创建的行）。

    Returns:
        (sql_fragment, params)；admin 返回空片段。片段以空格开头以便直接拼接。
    """
    if is_admin:
        return '', {}
    if user_id is None:
        return f" AND {table_alias}.visibility = 'shared'", {}
    return (
        f" AND ({table_alias}.visibility = 'shared' "
        f"OR {table_alias}.created_by_user_id = :vis_uid)",
        {'vis_uid': user_id},
    )


class TrashRepository:
    """test_tasks / test_cases 回收站读写"""

    # ------------------------------------------------------------------
    # 任务
    # ------------------------------------------------------------------
    @with_session(auto_commit=False)
    def list_deleted_tasks(self, page: int = 1, per_page: int = 20, search: str | None = None) -> dict:
        """回收站任务列表（INT-423：私有任务对非 owner 不可见）。"""
        from shared.infrastructure.user_context import get_current_user_id, get_current_user_is_admin
        session = get_db_session()
        vis_sql, vis_params = _visibility_where(
            'test_tasks', get_current_user_id(), get_current_user_is_admin())
        where = "WHERE deleted = TRUE" + vis_sql
        params = dict(vis_params)
        if search:
            where += " AND (lower(name) LIKE lower(:kw) OR lower(CAST(id AS VARCHAR)) LIKE lower(:kw))"
            params['kw'] = f"%{search}%"
        total = session.execute(
            text(f"SELECT COUNT(*) FROM test_tasks {where}"), params).scalar() or 0
        rows = session.execute(text(
            f"SELECT id, name, algorithm_type, status, deleted_at, deleted_by_user_id "
            f"FROM test_tasks {where} "
            f"ORDER BY deleted_at DESC LIMIT :lim OFFSET :off"),
            {**params, 'lim': per_page, 'off': (page - 1) * per_page}).mappings().all()
        return {'total': int(total), 'items': [dict(r) for r in rows]}

    @with_session(auto_commit=True)
    def restore_tasks(self, task_ids: list) -> int:
        """恢复任务（仅恢复当前处于软删除状态的行；回填 updated_by 记录恢复人）。

        INT-423：仅恢复当前用户可见的行（共享 + 自己创建的私有行）。
        """
        if not task_ids:
            return 0
        from shared.infrastructure.user_context import get_current_user_id, get_current_user_is_admin
        session = get_db_session()
        vis_sql, vis_params = _visibility_where(
            'test_tasks', get_current_user_id(), get_current_user_is_admin())
        count = session.execute(
            text("UPDATE test_tasks SET deleted = FALSE, deleted_at = NULL, "
                 "deleted_by_user_id = NULL, updated_by_user_id = :uid "
                 "WHERE id IN :ids AND deleted = TRUE" + vis_sql).bindparams(
                bindparam('ids', expanding=True)),
            {"ids": [int(i) for i in task_ids],
             'uid': get_current_user_id(), **vis_params}).rowcount
        return int(count or 0)

    @with_session(auto_commit=True)
    def purge_tasks(self, task_ids: list, user_id=None, is_admin: bool = False) -> int:
        """彻底删除任务及关联数据（子→父，对齐 TaskServiceCleaner）。

        权限收敛（INT-141，审计 P2-1）：admin 放行整批；非 admin 逐行校验
        owner（创建人/删除人）——非 owned 行跳过不删，全非 owned 抛
        PurgePermissionDenied（HTTP 403）。
        """
        if not task_ids:
            return 0
        session = get_db_session()
        ids = [int(i) for i in task_ids]
        # 仅对软删除行执行 purge；活跃行直接跳过（防误删）
        rows = session.execute(
            text("SELECT id, created_by_user_id, deleted_by_user_id FROM test_tasks "
                 "WHERE id IN :ids AND deleted = TRUE").bindparams(
                bindparam('ids', expanding=True)), {"ids": ids}).all()
        if not rows:
            return 0
        # 逐行 owner 过滤（审计 P2-1）：非 admin 仅 purge 自己创建/删除的行，
        # 非_owned 行跳过（体现在返回计数），全非_owned 抛 403 语义异常
        purgeable = filter_purgeable_owners(rows, user_id, is_admin)
        # 关联表与子表
        session.execute(_bind_in("DELETE FROM task_tags WHERE task_id IN :ids"), {"ids": purgeable})
        session.execute(_bind_in("DELETE FROM task_case_relations WHERE task_id IN :ids"), {"ids": purgeable})
        session.execute(_bind_in("DELETE FROM task_device_relations WHERE task_id IN :ids"), {"ids": purgeable})
        session.execute(_bind_in("DELETE FROM task_api_relations WHERE task_id IN :ids"), {"ids": purgeable})
        session.execute(text(
            "DELETE FROM task_merge_relations "
            "WHERE merged_task_id IN :ids OR source_task_id IN :ids").bindparams(
            bindparam('ids', expanding=True)), {"ids": purgeable})
        # INT-401 返工：cherry-pick 容器任务 purge 须先清专有关系（cherry_pick_task_id
        # REFERENCES test_tasks(id)，不清则 DELETE test_tasks 触发 FK 违约 500，
        # 容器任务不可彻底删除；源任务侧引用不清——容器对已删源结果的
        # 「源结果已缺失」标注依赖 relation 行保留）
        session.execute(text(
            "DELETE FROM task_cherry_pick_relations WHERE cherry_pick_task_id IN :ids").bindparams(
            bindparam('ids', expanding=True)), {"ids": purgeable})
        # INT-337：孙代下探——先删 TRD（test_result_dimensions，归属
        # evaluation_service 的表但与 test_results 同库，purge 作为同步用户操作
        # 须即时清理，不等评估侧 24h 周期的孤儿兜底扫描），再删 test_results
        session.execute(_bind_in(
            "DELETE FROM test_result_dimensions WHERE test_result_id IN "
            "(SELECT id FROM test_results WHERE task_id IN :ids)"), {"ids": purgeable})
        session.execute(_bind_in("DELETE FROM test_results WHERE task_id IN :ids"), {"ids": purgeable})
        session.execute(_bind_in("DELETE FROM logs WHERE task_id IN :ids"), {"ids": purgeable})
        # 收藏悬挂引用清理
        session.execute(text(
            "DELETE FROM favorites WHERE entity_type = 'task' "
            "AND entity_id IN :sids").bindparams(bindparam('sids', expanding=True)),
            {"sids": [str(i) for i in purgeable]})
        # 主表
        session.execute(_bind_in("DELETE FROM test_tasks WHERE id IN :ids"), {"ids": purgeable})
        return len(purgeable)

    # ------------------------------------------------------------------
    # 用例
    # ------------------------------------------------------------------
    @with_session(auto_commit=False)
    def list_deleted_testcases(self, page: int = 1, per_page: int = 20, keyword: str | None = None) -> dict:
        """回收站用例列表（INT-423：私有用例对非 owner 不可见）。"""
        from shared.infrastructure.user_context import get_current_user_id, get_current_user_is_admin
        session = get_db_session()
        vis_sql, vis_params = _visibility_where(
            'test_cases', get_current_user_id(), get_current_user_is_admin())
        where = "WHERE deleted = TRUE" + vis_sql
        params = dict(vis_params)
        if keyword:
            where += " AND (lower(name) LIKE lower(:kw) OR lower(id) LIKE lower(:kw))"
            params['kw'] = f"%{keyword}%"
        total = session.execute(
            text(f"SELECT COUNT(*) FROM test_cases {where}"), params).scalar() or 0
        rows = session.execute(text(
            f"SELECT id, name, algorithm_type, deleted_at, deleted_by_user_id "
            f"FROM test_cases {where} "
            f"ORDER BY deleted_at DESC LIMIT :lim OFFSET :off"),
            {**params, 'lim': per_page, 'off': (page - 1) * per_page}).mappings().all()
        return {'total': int(total), 'items': [dict(r) for r in rows]}

    @with_session(auto_commit=True)
    def restore_testcases(self, case_ids: list) -> int:
        """恢复用例（衔接 testcase 批量恢复口径；回填 updated_by 记录恢复人）。

        INT-423：仅恢复当前用户可见的行（共享 + 自己创建的私有行）。
        """
        if not case_ids:
            return 0
        from shared.infrastructure.user_context import get_current_user_id, get_current_user_is_admin
        session = get_db_session()
        vis_sql, vis_params = _visibility_where(
            'test_cases', get_current_user_id(), get_current_user_is_admin())
        count = session.execute(
            text("UPDATE test_cases SET deleted = FALSE, deleted_at = NULL, "
                 "deleted_by_user_id = NULL, updated_by_user_id = :uid, updated_at = :now "
                 "WHERE id IN :ids AND deleted = TRUE" + vis_sql).bindparams(
                bindparam('ids', expanding=True)),
            {"ids": [str(i) for i in case_ids], 'now': utc8now(),
             'uid': get_current_user_id(), **vis_params}).rowcount
        # 用例恢复联动：解除历史结果的 deleted 标记（仅恢复成功的行）
        session.execute(text(
            "UPDATE test_results SET deleted = FALSE WHERE test_case_id IN "
            "(SELECT id FROM test_cases WHERE id IN :ids AND deleted = FALSE)").bindparams(
                bindparam('ids', expanding=True)),
            {"ids": [str(i) for i in case_ids]})
        return int(count or 0)

    @with_session(auto_commit=True)
    def purge_testcases(self, case_ids: list, user_id=None, is_admin: bool = False) -> int:
        """彻底删除用例及关联数据（子→父，对齐 TaskServiceCleaner.test_cases 段）。

        权限收敛（INT-141，审计 P2-1）：逐行 owner 校验，同 purge_tasks。
        """
        if not case_ids:
            return 0
        session = get_db_session()
        ids = [str(i) for i in case_ids]
        rows = session.execute(
            text("SELECT id, created_by_user_id, deleted_by_user_id FROM test_cases "
                 "WHERE id IN :ids AND deleted = TRUE").bindparams(
                bindparam('ids', expanding=True)), {"ids": ids}).all()
        if not rows:
            return 0
        # 逐行 owner 过滤（审计 P2-1），同 purge_tasks
        purgeable = filter_purgeable_owners(rows, user_id, is_admin)
        session.execute(_bind_in("DELETE FROM test_case_tags WHERE test_case_id IN :ids"), {"ids": purgeable})
        session.execute(_bind_in("DELETE FROM task_case_relations WHERE test_case_id IN :ids"), {"ids": purgeable})
        # INT-337：孙代下探，同 purge_tasks（先 TRD 后 test_results）
        session.execute(_bind_in(
            "DELETE FROM test_result_dimensions WHERE test_result_id IN "
            "(SELECT id FROM test_results WHERE test_case_id IN :ids)"), {"ids": purgeable})
        session.execute(_bind_in("DELETE FROM test_results WHERE test_case_id IN :ids"), {"ids": purgeable})
        session.execute(_bind_in("DELETE FROM logs WHERE test_case_id IN :ids"), {"ids": purgeable})
        session.execute(text(
            "DELETE FROM favorites WHERE entity_type = 'testcase' "
            "AND entity_id IN :sids").bindparams(bindparam('sids', expanding=True)),
            {"sids": purgeable})
        session.execute(_bind_in("DELETE FROM test_cases WHERE id IN :ids"), {"ids": purgeable})
        return len(purgeable)


# 单例
trash_repository = TrashRepository()
