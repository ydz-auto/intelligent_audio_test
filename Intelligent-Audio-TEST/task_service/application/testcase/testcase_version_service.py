# -*- coding: utf-8 -*-
"""测试用例版本化服务 — 隐性审计修订 + 显式用户版本 + 任务快照冻结。

设计分两层：
- 隐性修订（test_case_revisions）：每次成功写入自动追加完整快照，不原地修改，
  满足审计追溯；用户日常保存不产生正式版本。
- 显式版本（test_case_versions）：用户主动创建，版本名按东八区日期时间精确到
  分钟（YYYY-MM-DD HH:MM），创建后不可变，用于查看/对比/回滚。
- 任务锁定：建任务时把用例当前工作副本完整快照冻结到 TaskCase.case_snapshot，
  执行/重跑/重评估均读快照，用例后续修改不影响已创建任务。
"""
from __future__ import annotations

import copy
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from shared.models.database import get_db_session, utcnow
from shared.infrastructure.user_context import get_current_user_id

logger = logging.getLogger(__name__)

_CST = timezone(timedelta(hours=8))
_VERSION_TIME_FORMAT = '%Y-%m-%d %H:%M'

# 参与快照与对比的用例字段
SNAPSHOT_FIELDS = (
    'name',
    'description',
    'group_id',
    'config',
    'algorithm_params',
    'reference_params',
    'algorithm_type',
    'strategy_id',
    'strategy_overrides',
    'tags',
)


def _cst_now() -> datetime:
    return datetime.now(_CST)


def format_version_name(dt: Optional[datetime] = None) -> str:
    """版本名称：东八区日期时间精确到分钟（YYYY-MM-DD HH:MM）。"""
    value = dt or _cst_now()
    if isinstance(value, datetime) and value.tzinfo is not None:
        value = value.astimezone(_CST)
    elif isinstance(value, datetime):
        # 库内 UTC naive 时间按 UTC 解释后转东八区
        value = value.replace(tzinfo=timezone.utc).astimezone(_CST)
    return value.strftime(_VERSION_TIME_FORMAT)


def _json_copy(value):
    if value is None:
        return None
    return copy.deepcopy(value)


def build_snapshot(tc, include_tags: bool = True) -> Dict[str, Any]:
    """从 TestCase PO 生成完整 JSON 快照（含标签名）。"""
    tags = []
    if include_tags:
        try:
            tags = [tag.name for tag in (tc.tags or [])]
        except Exception:
            tags = []
    return {
        'id': getattr(tc, 'id', None),
        'name': getattr(tc, 'name', None),
        'description': getattr(tc, 'description', None),
        'group_id': getattr(tc, 'group_id', None),
        'config': _json_copy(getattr(tc, 'config', None)) or {},
        'algorithm_params': _json_copy(getattr(tc, 'algorithm_params', None)),
        'reference_params': _json_copy(getattr(tc, 'reference_params', None)),
        'algorithm_type': getattr(tc, 'algorithm_type', None),
        'strategy_id': getattr(tc, 'strategy_id', None),
        'strategy_overrides': _json_copy(getattr(tc, 'strategy_overrides', None)),
        'tags': tags,
    }


def snapshot_changed(old: Optional[dict], new: Optional[dict]) -> bool:
    """两次快照的语义内容是否不同（忽略 id/时间等非内容字段）。"""
    if old is None or new is None:
        return True
    for field in SNAPSHOT_FIELDS:
        if old.get(field) != new.get(field):
            return True
    return False


def _flatten_diff(path: str, before, after, out: List[dict], limit: int = 200) -> None:
    if len(out) >= limit or before == after:
        return
    if isinstance(before, dict) and isinstance(after, dict):
        keys = list(dict.fromkeys(list(before.keys()) + list(after.keys())))
        for key in keys:
            child = f'{path}.{key}' if path else str(key)
            _flatten_diff(child, before.get(key), after.get(key), out, limit)
        return
    if isinstance(before, list) and isinstance(after, list):
        for idx in range(max(len(before), len(after))):
            left = before[idx] if idx < len(before) else None
            right = after[idx] if idx < len(after) else None
            child = f'{path}.{idx}' if path else str(idx)
            _flatten_diff(child, left, right, out, limit)
        return
    out.append({'path': path or '(root)', 'before': before, 'after': after})


def diff_snapshots(old: Optional[dict], new: Optional[dict]) -> List[dict]:
    """返回字段级/配置级差异列表 [{path, before, after}]。"""
    changes: List[dict] = []
    old = old or {}
    new = new or {}
    for field in SNAPSHOT_FIELDS:
        _flatten_diff(field, old.get(field), new.get(field), changes)
    return changes


class TestCaseVersionService:
    """用例隐性修订 / 显式版本 / 快照冻结服务。"""

    @staticmethod
    def _check_visible(tc) -> bool:
        """行级可见性校验：私有非 owner 视为不存在（与用例详情 404 口径一致）。"""
        try:
            from shared.infrastructure.visibility_filter import VisibilityDenied
            from task_service.infrastructure.visibility_context import (
                check_object_visible, visibility_identity,
            )
            uid, is_admin = visibility_identity()
            try:
                check_object_visible(tc, uid, is_admin)
            except (PermissionError, VisibilityDenied):
                return False
            return True
        except Exception:
            return True

    # ---------- 隐性修订 ----------

    def _next_revision_no(self, session, tc) -> int:
        from task_service.infrastructure.persistence.models import TestCaseRevision

        current = getattr(tc, 'current_revision_no', None) or 0
        if current:
            return int(current) + 1
        row = (
            session.query(TestCaseRevision.revision_no)
            .filter(TestCaseRevision.test_case_id == tc.id)
            .order_by(TestCaseRevision.revision_no.desc())
            .first()
        )
        return int(row[0]) + 1 if row and row[0] else 1

    def record_revision(
        self,
        tc,
        change_type: str = 'update',
        change_source: Optional[str] = None,
        change_note: Optional[str] = None,
        batch_id: Optional[str] = None,
        snapshot: Optional[dict] = None,
    ) -> Optional[dict]:
        """追加一条隐性修订并推进 current_revision_no（未 commit）。

        已存在相同内容的最近修订时不重复追加，返回 None（避免无变化空保存）。
        """
        from task_service.infrastructure.persistence.models import TestCaseRevision

        if tc is None:
            return None
        session = get_db_session()
        snap = snapshot if snapshot is not None else build_snapshot(tc)

        latest = (
            session.query(TestCaseRevision)
            .filter(TestCaseRevision.test_case_id == tc.id)
            .order_by(TestCaseRevision.revision_no.desc())
            .first()
        )
        if latest is not None and latest.snapshot == snap:
            # 内容无变化：不追加重复修订
            if not getattr(tc, 'current_revision_no', None):
                tc.current_revision_no = latest.revision_no
            return None

        revision_no = self._next_revision_no(session, tc)
        row = TestCaseRevision(
            test_case_id=tc.id,
            revision_no=revision_no,
            snapshot=snap,
            change_type=change_type,
            change_source=change_source,
            change_note=change_note,
            batch_id=batch_id,
            created_by_user_id=get_current_user_id(),
            created_at=utcnow(),
        )
        session.add(row)
        tc.current_revision_no = revision_no
        session.flush()
        return self._revision_to_dict(row, include_snapshot=False)

    def ensure_baseline(self, tc, with_version: bool = True) -> None:
        """存量/旧数据兜底：无任何修订时先补 r1（可选补初始显式版本）。"""
        from task_service.infrastructure.persistence.models import TestCaseRevision, TestCaseVersion

        if tc is None:
            return
        session = get_db_session()
        exists = (
            session.query(TestCaseRevision.id)
            .filter(TestCaseRevision.test_case_id == tc.id)
            .first()
        )
        if exists:
            if not getattr(tc, 'current_revision_no', None):
                latest_no = (
                    session.query(TestCaseRevision.revision_no)
                    .filter(TestCaseRevision.test_case_id == tc.id)
                    .order_by(TestCaseRevision.revision_no.desc())
                    .first()
                )
                tc.current_revision_no = latest_no[0] if latest_no else 1
            return
        baseline_time = getattr(tc, 'created_at', None) or utcnow()
        snap = build_snapshot(tc)
        row = TestCaseRevision(
            test_case_id=tc.id,
            revision_no=1,
            snapshot=snap,
            change_type='baseline',
            change_source='baseline',
            created_by_user_id=getattr(tc, 'created_by_user_id', None),
            created_at=utcnow(),
        )
        session.add(row)
        tc.current_revision_no = 1
        if with_version:
            has_version = (
                session.query(TestCaseVersion.id)
                .filter(TestCaseVersion.test_case_id == tc.id)
                .first()
            )
            if not has_version:
                name = self._unique_version_name(session, tc.id, format_version_name(baseline_time))
                baseline_version_id = str(uuid.uuid4())
                session.add(TestCaseVersion(
                    id=baseline_version_id,
                    test_case_id=tc.id,
                    version_name=name,
                    revision_no=1,
                    snapshot=snap,
                    note='初始版本',
                    created_by_user_id=getattr(tc, 'created_by_user_id', None),
                    created_at=utcnow(),
                ))
                tc.current_version_id = baseline_version_id
                tc.current_version_name = name
                tc.current_version_revision_no = 1
        session.flush()

    # ---------- 显式版本 ----------

    def _unique_version_name(self, session, tc_id: str, base_name: str) -> str:
        from task_service.infrastructure.persistence.models import TestCaseVersion

        name = base_name
        suffix = 2
        while session.query(TestCaseVersion.id).filter(
            TestCaseVersion.test_case_id == tc_id,
            TestCaseVersion.version_name == name,
        ).first():
            name = f'{base_name} ({suffix})'
            suffix += 1
        return name

    @staticmethod
    def _version_to_dict(row, include_snapshot: bool = False, is_current: bool = False) -> dict:
        data = {
            'id': row.id,
            'test_case_id': row.test_case_id,
            'version_name': row.version_name,
            'revision_no': row.revision_no,
            'note': row.note,
            'created_by_user_id': row.created_by_user_id,
            'created_at': row.created_at.isoformat() if row.created_at else None,
            'is_current': bool(is_current),
        }
        if include_snapshot:
            data['snapshot'] = copy.deepcopy(row.snapshot or {})
        return data

    @staticmethod
    def _revision_to_dict(row, include_snapshot: bool = False) -> dict:
        data = {
            'id': row.id,
            'test_case_id': row.test_case_id,
            'revision_no': row.revision_no,
            'change_type': row.change_type,
            'change_source': row.change_source,
            'change_note': row.change_note,
            'batch_id': row.batch_id,
            'created_by_user_id': row.created_by_user_id,
            'created_at': row.created_at.isoformat() if row.created_at else None,
        }
        if include_snapshot:
            data['snapshot'] = copy.deepcopy(row.snapshot or {})
        return data

    def create_version_for_case(self, session, tc, note: Optional[str] = None,
                                version_name: Optional[str] = None, snapshot: Optional[dict] = None) -> dict:
        """在当前事务内为用例创建显式版本（未 commit），返回版本 dict。"""
        from task_service.infrastructure.persistence.models import TestCaseVersion

        snap = snapshot if snapshot is not None else build_snapshot(tc)
        rev_no = getattr(tc, 'current_revision_no', None) or 1
        base_name = (version_name or '').strip() or format_version_name()
        name = self._unique_version_name(session, tc.id, base_name)
        version = TestCaseVersion(
            id=str(uuid.uuid4()),
            test_case_id=tc.id,
            version_name=name,
            revision_no=rev_no,
            snapshot=snap,
            note=note,
            created_by_user_id=get_current_user_id(),
            created_at=utcnow(),
        )
        session.add(version)
        tc.current_version_id = version.id
        tc.current_version_name = version.version_name
        tc.current_version_revision_no = rev_no
        session.flush()
        return self._version_to_dict(version, include_snapshot=False, is_current=True)

    def create_version(self, tc_id: str, note: Optional[str] = None,
                       version_name: Optional[str] = None) -> dict:
        """用户主动创建显式版本（版本名默认东八区当前时间精确到分钟）。"""
        from task_service.infrastructure.persistence.testcase_repository import testcase_repository

        tc = testcase_repository.get_testcase(tc_id)
        if not tc or not self._check_visible(tc):
            return {'success': False, 'message': '未找到测试用例', 'data': None, 'code': 404}
        session = get_db_session()
        try:
            self.ensure_baseline(tc, with_version=True)
            data = self.create_version_for_case(session, tc, note=note, version_name=version_name)
            session.commit()
            return {'success': True, 'message': '版本创建成功', 'data': data, 'code': 201}
        except Exception as e:
            session.rollback()
            logger.error('创建用例版本失败: %s', e, exc_info=True)
            return {'success': False, 'message': str(e), 'data': None, 'code': 500}

    def list_versions(self, tc_id: str) -> dict:
        from task_service.infrastructure.persistence.models import TestCaseVersion

        session = get_db_session()
        try:
            tc = session.query(self._testcase_model()).filter_by(id=tc_id, deleted=False).first()
            if not tc or not self._check_visible(tc):
                return {'success': False, 'message': '未找到测试用例', 'data': None, 'code': 404}
            rows = (
                session.query(TestCaseVersion)
                .filter(TestCaseVersion.test_case_id == tc_id)
                .order_by(TestCaseVersion.created_at.desc(), TestCaseVersion.version_name.desc())
                .all()
            )
            current_id = getattr(tc, 'current_version_id', None)
            items = [
                self._version_to_dict(r, is_current=(r.id == current_id))
                for r in rows
            ]
            return {'success': True, 'message': '', 'data': {
                'items': items,
                'total': len(items),
                'current_version_id': current_id,
                'current_version_name': getattr(tc, 'current_version_name', None),
                'current_revision_no': getattr(tc, 'current_revision_no', 0),
                'has_unversioned_changes': self._has_unversioned_changes(session, tc, rows),
            }}
        finally:
            session.close()

    @staticmethod
    def _testcase_model():
        from task_service.infrastructure.persistence.models import TestCase
        return TestCase

    @staticmethod
    def _has_unversioned_changes(session, tc, versions) -> bool:
        """当前工作副本是否领先于最近显式版本（存在未打版本的修改）。"""
        if not versions:
            return True
        ver_rev = getattr(tc, 'current_version_revision_no', None)
        if ver_rev is not None:
            return (getattr(tc, 'current_revision_no', None) or 0) != ver_rev
        current_id = getattr(tc, 'current_version_id', None)
        current = next((v for v in versions if v.id == current_id), versions[0])
        return (getattr(tc, 'current_revision_no', None) or 0) != (current.revision_no or 0)

    def get_version_detail(self, tc_id: str, version_id: str) -> dict:
        from task_service.infrastructure.persistence.models import TestCaseVersion

        session = get_db_session()
        try:
            tc = session.query(self._testcase_model()).filter_by(id=tc_id, deleted=False).first()
            if not tc or not self._check_visible(tc):
                return {'success': False, 'message': '未找到测试用例', 'data': None, 'code': 404}
            row = (
                session.query(TestCaseVersion)
                .filter(
                    TestCaseVersion.test_case_id == tc_id,
                    (TestCaseVersion.id == version_id) | (TestCaseVersion.version_name == version_id),
                )
                .first()
            )
            if not row:
                return {'success': False, 'message': '未找到指定版本', 'data': None, 'code': 404}
            data = self._version_to_dict(row, include_snapshot=True,
                                         is_current=(row.id == getattr(tc, 'current_version_id', None)))
            return {'success': True, 'message': '', 'data': data}
        finally:
            session.close()

    def list_revisions(self, tc_id: str, include_snapshot: bool = False) -> dict:
        from task_service.infrastructure.persistence.models import TestCaseRevision

        session = get_db_session()
        try:
            tc = session.query(self._testcase_model()).filter_by(id=tc_id, deleted=False).first()
            if not tc or not self._check_visible(tc):
                return {'success': False, 'message': '未找到测试用例', 'data': None, 'code': 404}
            rows = (
                session.query(TestCaseRevision)
                .filter(TestCaseRevision.test_case_id == tc_id)
                .order_by(TestCaseRevision.revision_no.desc())
                .all()
            )
            items = [self._revision_to_dict(r, include_snapshot=include_snapshot) for r in rows]
            return {'success': True, 'message': '', 'data': {
                'items': items,
                'total': len(items),
                'current_revision_no': getattr(tc, 'current_revision_no', 0),
            }}
        finally:
            session.close()

    def get_revision_detail(self, tc_id: str, revision_no: int) -> dict:
        from task_service.infrastructure.persistence.models import TestCaseRevision

        session = get_db_session()
        try:
            tc = session.query(self._testcase_model()).filter_by(id=tc_id, deleted=False).first()
            if not tc or not self._check_visible(tc):
                return {'success': False, 'message': '未找到测试用例', 'data': None, 'code': 404}
            row = (
                session.query(TestCaseRevision)
                .filter(
                    TestCaseRevision.test_case_id == tc_id,
                    TestCaseRevision.revision_no == int(revision_no),
                )
                .first()
            )
            if not row:
                return {'success': False, 'message': '未找到指定修订', 'data': None, 'code': 404}
            return {'success': True, 'message': '',
                    'data': self._revision_to_dict(row, include_snapshot=True)}
        finally:
            session.close()

    def diff_versions(self, tc_id: str, from_version: str, to_version: str) -> dict:
        """对比两个显式版本；from/to 支持版本 ID、版本名，或 'current' 当前工作副本。"""
        from task_service.infrastructure.persistence.models import TestCaseVersion

        session = get_db_session()
        try:
            tc = session.query(self._testcase_model()).filter_by(id=tc_id, deleted=False).first()
            if not tc or not self._check_visible(tc):
                return {'success': False, 'message': '未找到测试用例', 'data': None, 'code': 404}

            def _resolve(ref: str):
                ref = (ref or '').strip()
                if ref in ('current', 'working', ''):
                    return build_snapshot(tc), {'id': 'current', 'version_name': '当前工作副本',
                                                'revision_no': getattr(tc, 'current_revision_no', 0)}
                row = (
                    session.query(TestCaseVersion)
                    .filter(
                        TestCaseVersion.test_case_id == tc_id,
                        (TestCaseVersion.id == ref) | (TestCaseVersion.version_name == ref),
                    )
                    .first()
                )
                if not row:
                    return None, None
                return row.snapshot or {}, self._version_to_dict(row)

            left_snap, left_meta = _resolve(from_version)
            right_snap, right_meta = _resolve(to_version)
            if left_meta is None or right_meta is None:
                return {'success': False, 'message': '未找到指定版本', 'data': None, 'code': 404}
            changes = diff_snapshots(left_snap, right_snap)
            return {'success': True, 'message': '', 'data': {
                'from': left_meta,
                'to': right_meta,
                'changes': changes,
                'has_changes': bool(changes),
            }}
        finally:
            session.close()

    def rollback(self, tc_id: str, version_id: str, note: Optional[str] = None,
                 create_version: bool = False) -> dict:
        """将工作副本恢复为指定显式版本内容（追加 rollback 修订，可选择立即生成新版本）。"""
        from task_service.infrastructure.persistence.models import TestCaseVersion
        from task_service.infrastructure.persistence.testcase_repository import testcase_repository

        tc = testcase_repository.get_testcase(tc_id)
        if not tc or not self._check_visible(tc):
            return {'success': False, 'message': '未找到测试用例', 'data': None, 'code': 404}
        session = get_db_session()
        try:
            row = (
                session.query(TestCaseVersion)
                .filter(
                    TestCaseVersion.test_case_id == tc_id,
                    (TestCaseVersion.id == version_id) | (TestCaseVersion.version_name == version_id),
                )
                .first()
            )
            if not row:
                return {'success': False, 'message': '未找到指定版本', 'data': None, 'code': 404}
            snap = copy.deepcopy(row.snapshot or {})
            tc.name = snap.get('name', tc.name)
            tc.description = snap.get('description')
            tc.group_id = snap.get('group_id', tc.group_id)
            tc.config = snap.get('config') or {}
            tc.algorithm_params = snap.get('algorithm_params')
            tc.reference_params = snap.get('reference_params')
            tc.algorithm_type = snap.get('algorithm_type', tc.algorithm_type)
            tc.strategy_id = snap.get('strategy_id')
            tc.strategy_overrides = snap.get('strategy_overrides')
            tag_names = snap.get('tags') or []
            testcase_repository.set_testcase_tags(tc, tag_names)
            tc.updated_at = utcnow()
            tc.updated_by_user_id = get_current_user_id()
            session.flush()

            revision = self.record_revision(
                tc,
                change_type='rollback',
                change_source='rollback',
                change_note=note or f'回滚至版本 {row.version_name}',
            )

            created_version = None
            if create_version:
                version_name = self._unique_version_name(session, tc_id, format_version_name())
                new_version = TestCaseVersion(
                    id=str(uuid.uuid4()),
                    test_case_id=tc_id,
                    version_name=version_name,
                    revision_no=tc.current_revision_no or 1,
                    snapshot=build_snapshot(tc),
                    note=note or f'回滚自版本 {row.version_name}',
                    created_by_user_id=get_current_user_id(),
                    created_at=utcnow(),
                )
                session.add(new_version)
                tc.current_version_id = new_version.id
                tc.current_version_name = new_version.version_name
                tc.current_version_revision_no = new_version.revision_no
                created_version = self._version_to_dict(new_version, is_current=True)

            session.commit()
            try:
                from api_gateway.application.services.stats_cache import refresh_stats_cache
                refresh_stats_cache()
            except Exception:
                logger.debug('回滚后刷新统计缓存失败', exc_info=True)
            return {'success': True, 'message': f'已恢复到版本 {row.version_name}', 'data': {
                'rolled_back_from': row.version_name,
                'revision': revision,
                'current_revision_no': getattr(tc, 'current_revision_no', 0),
                'version': created_version,
            }}
        except Exception as e:
            session.rollback()
            logger.error('回滚用例版本失败: %s', e, exc_info=True)
            return {'success': False, 'message': str(e), 'data': None, 'code': 500}

    # ---------- 任务快照冻结 ----------

    def freeze_for_task(self, tc, include_tags: bool = True) -> dict:
        """冻结用例当前工作副本供任务执行锁定（含版本/修订元信息）。"""
        snap = build_snapshot(tc, include_tags=include_tags)
        snap['_meta'] = {
            'revision_no': getattr(tc, 'current_revision_no', None),
            'version_id': getattr(tc, 'current_version_id', None),
            'version_name': getattr(tc, 'current_version_name', None),
            'frozen_at': utcnow().isoformat(),
        }
        return snap

    @staticmethod
    def _case_meta(tc) -> dict:
        return {
            'case_revision_no': getattr(tc, 'current_revision_no', None),
            'case_version_id': getattr(tc, 'current_version_id', None),
            'case_version_name': getattr(tc, 'current_version_name', None),
        }


testcase_version_service = TestCaseVersionService()
