# -*- coding: utf-8 -*-
"""analysis_records 仓储（analysis_service 自有表）。"""
import logging
from typing import Any, Dict, List, Optional

from shared.models.database import get_db_session, remove_db_session, utcnow

from analysis_service.infrastructure.persistence.models.analysis_models import (
    AnalysisRecord,
)

logger = logging.getLogger(__name__)

_COLUMNS = (
    'id', 'scope', 'status', 'task_id', 'test_case_id', 'result_id',
    'owner_id', 'algorithm_type', 'skill_name', 'skill_version',
    'content_hash', 'profile_refs', 'prompt_version', 'model', 'provider_id',
    'tokens_in', 'tokens_out', 'latency_ms', 'attempts', 'conclusion',
    'findings', 'severity', 'verdict', 'error_code', 'error_message',
    'context_uri', 'context_sha256', 'raw_output_uri', 'raw_output_sha256',
    'created_at', 'updated_at', 'completed_at',
)


def _to_dict(row: AnalysisRecord) -> Dict[str, Any]:
    data = {name: getattr(row, name) for name in _COLUMNS}
    for key in ('created_at', 'updated_at', 'completed_at'):
        value = data.get(key)
        data[key] = value.isoformat() if value else None
    return data


class AnalysisRepository:
    """按唯一键 (scope, task_id, test_case_id, prompt_version) 幂等读写。"""

    def get(self, *, scope: str, task_id: int, test_case_id: str,
            prompt_version: str) -> Optional[Dict[str, Any]]:
        session = get_db_session()
        try:
            row = session.query(AnalysisRecord).filter_by(
                scope=scope, task_id=int(task_id),
                test_case_id=test_case_id or '',
                prompt_version=str(prompt_version)).first()
            return _to_dict(row) if row else None
        finally:
            remove_db_session()

    def get_by_id(self, record_id: int) -> Optional[Dict[str, Any]]:
        session = get_db_session()
        try:
            row = session.query(AnalysisRecord).filter_by(id=int(record_id)).first()
            return _to_dict(row) if row else None
        finally:
            remove_db_session()

    def create_pending(self, **fields: Any) -> Dict[str, Any]:
        """插入 pending 行；命中唯一键时返回已有行（created=False）。"""
        session = get_db_session()
        try:
            row = AnalysisRecord(**fields)
            session.add(row)
            try:
                session.commit()
                session.refresh(row)
                return _to_dict(row)
            except Exception:
                session.rollback()
                existing = session.query(AnalysisRecord).filter_by(
                    scope=fields.get('scope'),
                    task_id=fields.get('task_id'),
                    test_case_id=fields.get('test_case_id', ''),
                    prompt_version=fields.get('prompt_version', '1')).first()
                if existing is None:
                    raise
                return _to_dict(existing)
        finally:
            remove_db_session()

    def update(self, record_id: int, **fields: Any) -> Optional[Dict[str, Any]]:
        session = get_db_session()
        try:
            row = session.query(AnalysisRecord).filter_by(id=int(record_id)).first()
            if row is None:
                return None
            for key, value in fields.items():
                if hasattr(row, key):
                    setattr(row, key, value)
            row.updated_at = utcnow()
            session.commit()
            session.refresh(row)
            return _to_dict(row)
        finally:
            remove_db_session()

    def mark_running(self, record_id: int) -> Optional[Dict[str, Any]]:
        session = get_db_session()
        try:
            row = session.query(AnalysisRecord).filter_by(id=int(record_id)).first()
            if row is None:
                return None
            row.status = 'running'
            row.attempts = int(row.attempts or 0) + 1
            row.error_code = None
            row.error_message = None
            row.updated_at = utcnow()
            session.commit()
            session.refresh(row)
            return _to_dict(row)
        finally:
            remove_db_session()

    def mark_completed(self, record_id: int, **fields: Any) -> Optional[Dict[str, Any]]:
        fields.setdefault('status', 'completed')
        fields.setdefault('completed_at', utcnow())
        return self.update(record_id, **fields)

    def mark_failed(self, record_id: int, error_code: str, error_message: str,
                    **fields: Any) -> Optional[Dict[str, Any]]:
        fields.update({'status': 'failed', 'error_code': error_code,
                       'error_message': (error_message or '')[:2000],
                       'completed_at': utcnow()})
        return self.update(record_id, **fields)

    def mark_skipped(self, record_id: int, error_code: str,
                     error_message: str) -> Optional[Dict[str, Any]]:
        return self.update(record_id, status='skipped', error_code=error_code,
                           error_message=(error_message or '')[:2000],
                           completed_at=utcnow())

    def list_records(self, *, task_id: int, scope: Optional[str] = None,
                     test_case_id: Optional[str] = None,
                     limit: int = 500) -> List[Dict[str, Any]]:
        session = get_db_session()
        try:
            query = session.query(AnalysisRecord).filter_by(task_id=int(task_id))
            if scope:
                query = query.filter_by(scope=scope)
            if test_case_id is not None:
                query = query.filter_by(test_case_id=test_case_id)
            rows = query.order_by(AnalysisRecord.id.asc()).limit(int(limit)).all()
            return [_to_dict(row) for row in rows]
        finally:
            remove_db_session()


analysis_repository = AnalysisRepository()
