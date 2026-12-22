# -*- coding: utf-8 -*-
"""CherryPickService 的纯函数与只读查询辅助（从 cherry_pick_service.py 拆出）。

- 树装配（分组行 → 四层树）与状态聚合：纯函数，无副作用；
- 用例名称 / 用例元信息 / 源结果快照 / 用例级设备路由：批量只读查询。

CherryPickService 保留同名 staticmethod 委托，调用方与测试口径不变。
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from shared.utils.status_constants import (
    ExecutionStatus, EvaluationStatus, RESULT_TYPE_PENDING,
)
from shared.utils.status_utils import task_case_not_removed

from task_service.core.time_utils import local_naive_to_utc_naive

logger = logging.getLogger(__name__)

# 同用例多条所选结果 → 容器 TaskCase 执行状态的聚合优先级（INT-1715 ②）
_CASE_EXEC_PRECEDENCE = (
    ExecutionStatus.FAILED,
    ExecutionStatus.STOPPED,
    ExecutionStatus.RUNNING,
    ExecutionStatus.QUEUED,
    ExecutionStatus.SKIPPED,
    ExecutionStatus.PENDING,
)

# 所选结果维度行 → 容器 TaskCase 评估状态的聚合优先级（INT-1715 ②）
_CASE_EVAL_PRECEDENCE = (
    EvaluationStatus.FAILED,
    EvaluationStatus.STOPPED,
    EvaluationStatus.CALCULATING,
    EvaluationStatus.RUNNING,
    EvaluationStatus.QUEUED,
    EvaluationStatus.PENDING,
)

_STATUS_KEYS = ('completed', 'failed', 'stopped', 'skipped')


def parse_iso_dt(value) -> Optional[datetime]:
    """ISO 8601 时间串 → 库内 UTC naive（非法值按未传处理，与 candidates 同口径）。"""
    if not value:
        return None
    try:
        return local_naive_to_utc_naive(datetime.fromisoformat(str(value)))
    except ValueError:
        return None


def blank_node_summary() -> Dict[str, Any]:
    """节点状态汇总初值（执行状态分布 + 已评估数 + 末条结果时间）。"""
    return {
        'execution_status_counts': {k: 0 for k in _STATUS_KEYS},
        'evaluated_count': 0,
        'last_result_at': None,
    }


def merge_node_summary(node: Dict[str, Any], group: Dict[str, Any]) -> None:
    """把分组行的状态汇总滚加到树节点（任务/用例/设备/result_type 逐层）。"""
    counts = group.get('execution_status_counts') or {}
    target = node['execution_status_counts']
    for key in _STATUS_KEYS:
        target[key] += int(counts.get(key) or 0)
    node['evaluated_count'] += int(group.get('evaluated_count') or 0)
    last = group.get('last_result_at')
    if last and (node['last_result_at'] is None or last > node['last_result_at']):
        node['last_result_at'] = last


def assemble_tree(groups: List[Dict[str, Any]]) -> tuple:
    """把仓储的分组行装配为四层树（只在分组行上做字典归并，与行数无关）。"""
    task_map: Dict[int, Dict[str, Any]] = {}
    case_ids, device_ids, api_ids = set(), set(), set()
    total = 0
    for group in groups:
        count = int(group.get('count') or 0)
        total += count
        task_id = group['task_id']
        case_id = group.get('case_id')
        if case_id:
            case_ids.add(case_id)
        if group.get('device_id') is not None:
            device_ids.add(group['device_id'])
        if group.get('api_id') is not None:
            api_ids.add(group['api_id'])

        task_node = task_map.setdefault(
            task_id,
            {'task_id': task_id, 'count': 0, 'cases': {},
             **blank_node_summary()})
        task_node['count'] += count
        merge_node_summary(task_node, group)
        case_node = task_node['cases'].setdefault(
            case_id,
            {'case_id': case_id, 'count': 0, 'devices': {},
             **blank_node_summary()})
        case_node['count'] += count
        merge_node_summary(case_node, group)
        device_key = (group.get('device_id'), group.get('api_id'))
        device_node = case_node['devices'].setdefault(device_key, {
            'device_id': group.get('device_id'),
            'api_id': group.get('api_id'),
            'count': 0,
            'result_types': [],
            **blank_node_summary(),
        })
        device_node['count'] += count
        merge_node_summary(device_node, group)
        rt_node = {
            'result_type': group.get('result_type'),
            'count': count,
            'result_ids': list(group.get('result_ids') or []),
            **blank_node_summary(),
        }
        merge_node_summary(rt_node, group)
        device_node['result_types'].append(rt_node)

    tree = []
    for task_id in sorted(task_map):
        task_node = task_map[task_id]
        cases = []
        for case_id in sorted(task_node['cases'],
                              key=lambda c: (c is None, c or '')):
            case_node = task_node['cases'][case_id]
            devices = []
            for key in sorted(case_node['devices'],
                              key=lambda k: (k[0] is None, k[0] or 0,
                                             k[1] is None, k[1] or 0)):
                device_node = case_node['devices'][key]
                device_node['result_types'].sort(
                    key=lambda rt: (rt['result_type'] or ''))
                devices.append(device_node)
            cases.append({'case_id': case_id, 'count': case_node['count'],
                          'devices': devices,
                          'execution_status_counts': case_node['execution_status_counts'],
                          'evaluated_count': case_node['evaluated_count'],
                          'last_result_at': case_node['last_result_at']})
        tree.append({'task_id': task_id, 'count': task_node['count'],
                     'cases': cases,
                     'execution_status_counts': task_node['execution_status_counts'],
                     'evaluated_count': task_node['evaluated_count'],
                     'last_result_at': task_node['last_result_at']})
    return tree, total, case_ids, device_ids, api_ids


def aggregate_case_exec_status(statuses) -> str:
    """所选结果执行状态 → 容器 TaskCase 执行状态（单条即原值，多条取最差）。"""
    present = {s for s in statuses if s}
    for candidate in _CASE_EXEC_PRECEDENCE:
        if candidate in present:
            return candidate
    return ExecutionStatus.COMPLETED


def aggregate_case_eval_status(statuses) -> Optional[str]:
    """所选结果维度行的评估过程状态 → 容器 TaskCase 评估状态（多条取最差）。"""
    present = {s for s in statuses if s}
    if not present:
        return None
    for candidate in _CASE_EVAL_PRECEDENCE:
        if candidate in present:
            return candidate
    return EvaluationStatus.COMPLETED


def case_name_map(case_ids) -> Dict[str, Optional[str]]:
    """批量查询用例名称（test_cases 为用例目录，id 主键）。"""
    ids = [str(c) for c in (case_ids or []) if c]
    if not ids:
        return {}
    from task_service.infrastructure.persistence.models import TestCase
    from shared.models.database import get_db_session
    session = get_db_session()
    try:
        rows = session.query(TestCase.id, TestCase.name).filter(
            TestCase.id.in_(ids)).all()
        return {str(r[0]): r[1] for r in rows}
    except Exception as e:
        logger.warning(f"批量查询用例名称失败: {e}")
        return {}
    finally:
        session.close()


def source_result_snapshots(result_ids: List[int]) -> Dict[int, Dict[str, Any]]:
    """批量取源结果级字段（INT-1714 §11-8 溯源补字段）。"""
    ids = sorted({int(r) for r in (result_ids or [])})
    if not ids:
        return {}
    from task_service.infrastructure.persistence.models import TestResult
    from shared.models.database import get_db_session
    session = get_db_session()
    try:
        rows = session.query(
            TestResult.id, TestResult.result_type, TestResult.execution_status,
            TestResult.created_at, TestResult.test_case_id,
            TestResult.device_id, TestResult.api_id,
        ).filter(
            TestResult.id.in_(ids),
            TestResult.excluded.is_(False),  # noqa: E712 — 软删结果按缺失处理
            TestResult.deleted.is_(False),  # noqa: E712 — 已逻辑删除的结果按缺失处理
        ).all()
        return {int(r[0]): {
            'result_type': r[1] or RESULT_TYPE_PENDING,
            'execution_status': r[2],
            'result_created_at': r[3].isoformat() if r[3] else None,
            'test_case_id': r[4],
            'device_id': r[5],
            'api_id': r[6],
        } for r in rows}
    finally:
        session.close()


def case_meta_map(case_ids, with_duration: bool = True) -> Dict[str, Dict[str, Any]]:
    """批量查询用例级元信息（INT-1130 §11-7）：tags/group_id/group_name/duration/rounds。"""
    ids = [str(c) for c in (case_ids or []) if c]
    if not ids:
        return {}
    from task_service.infrastructure.persistence.models import TestCase
    from shared.models.database import get_db_session
    from sqlalchemy.orm import joinedload
    from shared.utils import testcase_helpers as common
    session = get_db_session()
    try:
        rows = (session.query(TestCase)
                .options(joinedload(TestCase.group), joinedload(TestCase.tags))
                .filter(TestCase.id.in_(ids),
                        TestCase.deleted == False)  # noqa: E712
                .all())
        # duration 同源 total_duration：批量收集引用音频，经 gRPC 一次性查时长
        audio_ids = set()
        if with_duration:
            for tc in rows:
                for audio_item in common.collect_audios(tc.config or {}):
                    aid = audio_item.get('audio_id')
                    if aid is not None:
                        audio_ids.add(aid)
        audio_map = {}
        if audio_ids:
            from task_service.infrastructure.acl.audio_acl_repository import audio_acl_repository
            durations = audio_acl_repository.get_audio_durations(audio_ids, session=session)
            audio_map = {aid: {'duration': dur} for aid, dur in durations.items()}
        out: Dict[str, Dict[str, Any]] = {}
        for tc in rows:
            config = tc.config or {}
            duration = 0.0
            if with_duration:
                for audio_item in common.collect_audios(config):
                    audio_id = audio_item.get('audio_id')
                    if audio_id:
                        audio = audio_map.get(audio_id)
                        if audio and audio.get('duration'):
                            duration += float(audio.get('duration'))
            out[str(tc.id)] = {
                'case_name': tc.name,
                'algorithm_type': tc.algorithm_type,
                'tags': list(dict.fromkeys(t.name for t in tc.tags)),
                'group_id': tc.group_id,
                'group_name': tc.group.name if tc.group else None,
                'duration': round(duration, 2) if duration > 0 else None,
                'rounds': len(config.get('rounds') or []),
            }
        return out
    except Exception as e:
        logger.warning(f"批量查询用例元信息失败: {e}")
        return {}
    finally:
        session.close()


def inherit_case_devices(rows: Dict[int, tuple]) -> List[Dict[str, Any]]:
    """从源 TaskCase 继承用例级被测设备路由。"""
    from task_service.infrastructure.persistence.models import TaskCase
    from shared.models.database import get_db_session

    case_ids = sorted({r.test_case_id for r, _t in rows.values() if r.test_case_id})
    source_task_ids = sorted({t.id for _r, t in rows.values()})
    if not case_ids or not source_task_ids:
        return []
    session = get_db_session()
    try:
        tc_rows = (session.query(TaskCase)
                   .filter(TaskCase.task_id.in_(source_task_ids),
                           TaskCase.test_case_id.in_(case_ids),
                           task_case_not_removed(TaskCase)).all())
        seen: Dict[str, Dict[str, Any]] = {}
        for tc in tc_rows:
            if tc.test_case_id in seen:
                continue
            if not tc.device_type:
                continue
            seen[tc.test_case_id] = {
                'case_id': tc.test_case_id,
                'device_type': tc.device_type,
                'device_id': tc.device_id,
                'lab_id': getattr(tc, 'lab_id', None),
            }
        return list(seen.values())
    finally:
        session.close()
