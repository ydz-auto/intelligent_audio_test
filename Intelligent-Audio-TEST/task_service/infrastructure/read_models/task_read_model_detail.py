# -*- coding: utf-8 -*-
"""TaskDetailReadModelMixin - 任务详情读模型 Mixin。

从 task_read_model.py 按职责拆分，承担：
- 任务详情 DTO 组装（含关联用例/分组/标签）
- 设备/API 列表的 gRPC 批量查询（P3 改造，替代 task.devices / task.apis 关系）

由 TaskReadModel 组合复用，不单独实例化。
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from sqlalchemy.orm import selectinload

from shared.models.database import get_db_session
from shared.utils.status_utils import task_case_not_removed
from task_service.domain.services.task_case_stats import (
    aggregate_case_rows,
    case_level_counts,
)
from task_service.infrastructure.persistence.models import Task, TaskCase

logger = logging.getLogger(__name__)


class TaskDetailReadModelMixin:
    """任务详情读模型 Mixin：详情 DTO 组装 + 设备/API 列表查询。"""

    @staticmethod
    def extract_case_evaluation_dimensions(config) -> list:
        """从用例 config 提取评估维度去重列表（INT-302/F3）。

        覆盖整体口径（config.dimensions）与逐轮口径（config.rounds[n].
        evaluation.dimensions），维度条目形如 {id, name, weight, threshold}；
        只保留 id/name（重评估维度勾选的展示与过滤所需），按首次出现去重。

        Returns:
            list[dict]: [{'id': int, 'name': str}]，无维度配置返回空列表
        """
        if not isinstance(config, dict):
            return []
        seen: dict = {}

        def _collect(entries):
            for d in entries or []:
                if isinstance(d, dict) and d.get('id') is not None:
                    dim_id = d['id']
                    if dim_id not in seen:
                        seen[dim_id] = {'id': dim_id, 'name': d.get('name') or str(dim_id)}

        _collect(config.get('dimensions'))
        for rnd in (config.get('rounds') or []):
            if isinstance(rnd, dict):
                ev = rnd.get('evaluation')
                if isinstance(ev, dict):
                    _collect(ev.get('dimensions'))
        return list(seen.values())

    @staticmethod
    def group_result_types_by_case(rows) -> Dict[str, list]:
        """按用例聚合结果类型（重评估「结果类型」候选集，去重保序）。

        rows 为 (test_case_id, result_type) 二元组序列；NULL/空串归一缺值哨兵
        ``default``，实时历史写法归一 ``real-time``（与评估侧过滤口径一致）。
        """
        from shared.utils.status_constants import normalize_result_type

        grouped: Dict[str, list] = {}
        for case_id, raw_type in rows:
            key = str(case_id)
            value = normalize_result_type(raw_type)
            bucket = grouped.setdefault(key, [])
            if value not in bucket:
                bucket.append(value)
        return grouped

    @staticmethod
    def extract_case_rounds_count(config) -> int:
        """用例实际轮次数（len(config.rounds)），供任务详情「轮次」列展示分母。

        旧扁平配置（无 rounds）在执行侧仍按单轮跑，故缺省计 1 轮；
        非 dict 轮次条目（脏数据）不计入。
        """
        if not isinstance(config, dict):
            return 1
        rounds = config.get('rounds')
        if not isinstance(rounds, list):
            return 1
        return max(1, len([r for r in rounds if isinstance(r, dict)]))

    def find_by_id_with_relations(self, task_id: int) -> Optional[Dict[str, Any]]:
        """按 ID 查询单个任务，含关联用例/设备/API/标签详情。

        INT-423：私有任务对非 owner 视为不存在（返回 None → 网关 404）。
        """
        from shared.infrastructure.visibility_filter import VisibilityDenied, check_visible
        from task_service.infrastructure.visibility_context import visibility_identity
        from task_service.infrastructure.read_models.task_dual_status_expr import (
            EXECUTION_STATUS_EXPR, EVALUATION_STATUS_EXPR,
        )
        session = get_db_session()
        try:
            row = session.query(Task, EXECUTION_STATUS_EXPR, EVALUATION_STATUS_EXPR).filter(
                Task.id == task_id, Task.deleted == False  # noqa: E712
            ).first()
            if row is None:
                return None
            task, execution_status, evaluation_status = row
            uid, is_admin = visibility_identity()
            try:
                check_visible(task.created_by_user_id, task.visibility, uid, is_admin)
            except VisibilityDenied:
                return None
            dto = self._to_detail_dto(task, session)
            # INT-301：SQL 派生的任务级执行/评估双状态（与列表同口径）
            dto['execution_status'] = execution_status
            dto['evaluation_status'] = evaluation_status
            return dto
        finally:
            session.close()

    @staticmethod
    def _fetch_device_list(device_ids):
        """通过 gRPC 批量获取设备列表（含 id/name/status），替代 task.devices 关系。

        P3 改造：Device 是 e2e_test_service 自有 PO，通过
        DeviceConfigService.GetDeviceStatuses 批量查询。
        注：GetDeviceStatuses 不返回 model 字段，列表视图可接受缺失。
        失败时返回空列表（仅日志告警）。
        """
        if not device_ids:
            return []

        from task_service.infrastructure.acl.device_acl_repository import device_acl_repository

        items = device_acl_repository.get_device_statuses(device_ids)
        return [
            {
                'id': item.get('id'),
                'name': item.get('name'),
                'status': item.get('status'),
                'model': None,  # GetDeviceStatuses 不返回 model
            }
            for item in items
        ]

    @staticmethod
    def _fetch_api_list(api_ids):
        """通过 gRPC 批量获取 API 列表（含 id/name/status），替代 task.apis 关系。

        P3 改造：API 是 api_test_service 自有 PO，通过
        APITestService.GetAPIConfig 逐个查询（无批量按 ids 查询接口）。
        失败时返回空列表（仅日志告警）。
        """
        if not api_ids:
            return []

        from task_service.infrastructure.acl.report_acl_repository import api_test_acl_repository

        return api_test_acl_repository.fetch_api_list(api_ids)

    def _to_detail_dto(self, task: Task, session) -> Dict[str, Any]:
        """含关联的详情 DTO。"""
        from task_service.infrastructure.persistence.models import TestCase, TaskDevice, TaskAPI, TestResult
        from task_service.infrastructure.persistence.models.testcase_models import TestCaseGroup
        from task_service.infrastructure.persistence.review_repository import review_repository

        # INT-340：人工复核标注（任务级复核计数 + 用例级是否含复核结果，覆盖提醒/标记展示用）
        reviewed_ids = review_repository.reviewed_result_ids(task.id, session)
        review_count = len(reviewed_ids)
        case_reviewed: Dict[str, bool] = {}
        if reviewed_ids:
            for (_rid, cid) in session.query(TestResult.id, TestResult.test_case_id).filter(
                    TestResult.task_id == task.id,
                    TestResult.id.in_(list(reviewed_ids)),
            ).all():
                case_reviewed[cid] = True

        cases = []
        # 按用例聚合结果类型（重评估按结果类型筛选的候选集）：仅已完成执行、
        # 未排除/未逻辑删除的结果行参与（与重评收集口径一致）。
        # 候选集是详情增强字段，读取失败（如精简表结构/历史库）降级为空，不阻断详情；
        # 用 savepoint 包住可选查询，失败只回滚该段，不污染外层详情事务。
        task_id_value = task.id
        result_types_by_case: Dict[str, list] = {}
        try:
            from shared.utils.status_constants import ExecutionStatus
            from task_service.infrastructure.persistence.models import TaskCherryPickRelation
            with session.begin_nested():
                container_ids = [
                    row[0] for row in session.query(TaskCherryPickRelation.result_id).filter(
                        TaskCherryPickRelation.cherry_pick_task_id == task_id_value,
                    ).all() if row[0] is not None
                ]
                rt_filter = (
                    TestResult.id.in_(container_ids) if container_ids
                    else TestResult.task_id == task_id_value
                )
                rt_rows = session.query(TestResult.test_case_id, TestResult.result_type).filter(
                    rt_filter,
                    TestResult.excluded.is_(False),
                    TestResult.deleted.is_(False),
                    TestResult.execution_status == ExecutionStatus.COMPLETED,
                ).order_by(TestResult.id).all()
                result_types_by_case = self.group_result_types_by_case(rt_rows)
        except Exception as e:
            logger.warning('聚合任务详情结果类型候选集失败（降级为空）: task_id=%s, err=%s',
                           task_id_value, e)
        # INT-305：移除留痕行（error_message = '用例已被移除'）从详情剔除
        task_cases = session.query(TaskCase).filter(
            TaskCase.task_id == task.id,
            task_case_not_removed(TaskCase),
        ).all()
        # 用例级聚合：一行 = 一个用例；同一用例的多个执行行（用例 × API/设备）
        # 收进 targets，避免混选任务在详情里重复出条
        rows_by_case: Dict[str, list] = {}
        for tc in task_cases:
            rows_by_case.setdefault(str(tc.test_case_id), []).append(tc)
        # 预取分组名映射，避免逐条查询
        group_ids = set(rows_by_case)
        # tags 用 selectinload 批量预取（否则下面逐用例访问 case_info.tags 会产生 N+1，
        # 600+ 用例时约 600 次查询、耗时 2s；预取后降为 2 次查询）
        case_infos = {c.id: c for c in session.query(TestCase).options(
            selectinload(TestCase.tags)).filter(TestCase.id.in_(list(group_ids))).all()} if group_ids else {}
        group_name_map = {}
        for ci in case_infos.values():
            if ci.group_id and ci.group_id not in group_name_map:
                g = session.get(TestCaseGroup, ci.group_id)
                group_name_map[ci.group_id] = g.name if g else None
        for case_id, rows in rows_by_case.items():
            case_info = case_infos.get(case_id)
            agg = aggregate_case_rows(rows)
            cases.append({
                'case_id': case_id,
                'name': case_info.name if case_info else "未知用例",
                'status': agg['status'],
                'execution_status': agg['execution_status'],
                'evaluation_status': agg['evaluation_status'],
                'started_at': agg['started_at'],
                'completed_at': agg['completed_at'],
                'duration': agg['duration'],
                # 用例真实轮次数（config.rounds 长度）——任务详情「轮次」列分母
                'rounds_count': self.extract_case_rounds_count(case_info.config if case_info else None),
                'error_message': agg['error_message'],
                'group_name': group_name_map.get(case_info.group_id) if case_info else None,
                'tags': [t.name for t in case_info.tags] if case_info and case_info.tags else [],
                # INT-302/F3：本任务用例聚合的评估维度（重评估维度勾选候选集）
                'evaluation_dimensions': self.extract_case_evaluation_dimensions(
                    case_info.config if case_info else None),
                # 本任务用例的结果类型（重评估结果类型勾选候选集）
                'result_types': result_types_by_case.get(str(case_id), []),
                # INT-340：该用例下是否存在人工复核结果（任务详情「人工复核」标记）
                'reviewed': bool(case_reviewed.get(case_id)),
                # 用例级执行目标（API/设备）明细：详情内可逐目标对比
                'target_count': agg['target_count'],
                'targets': agg['targets'],
            })
        case_counts = case_level_counts(task_cases)

        # P3 改造：task.devices / task.apis 关系已移除，
        # 通过 TaskDevice/TaskAPI 关联表 + gRPC 查询设备/API 信息
        task_device_ids = [td.device_id for td in
                           session.query(TaskDevice).filter_by(task_id=task.id).all()]
        task_api_ids = [ta.api_id for ta in
                        session.query(TaskAPI).filter_by(task_id=task.id).all()]
        devices = self._fetch_device_list(task_device_ids)
        apis = self._fetch_api_list(task_api_ids)
        tag_names = [tag.name for tag in task.tags]

        # 目标名回填：报告侧按「设备/API 资源」对比，详情 targets 需同名可比
        name_map = {}
        for a in apis:
            name_map[('api', str(a.get('id')))] = a.get('name')
        for d in devices:
            name_map[('device', str(d.get('id')))] = d.get('name')
        for c in cases:
            for t in c['targets']:
                t['target_name'] = name_map.get((t['target_type'], str(t['device_id'])))

        # 用例级被测设备类型集合（差异#2 收尾：取代 task.type 输出）
        # INT-1233：无用例级 device_type 行（含无 task_case_relations 的历史任务）
        # 按任务级设备/API 关系回退派生（与 search_tasks / stats 同口径）。
        from task_service.infrastructure.read_models.task_device_type_derivation import (
            fetch_task_device_types,
        )
        device_types = fetch_task_device_types(session, [task.id]).get(task.id, [])

        # 实验室扩展（INT-540）：任务关联实验室 [{id, code, name}]（多实验室 N:M）
        labs = self._fetch_labs_map(session, [task.id]).get(task.id, [])

        return {
            'id': task.id,
            'name': task.name,
            'description': task.description,
            'status': task.status,
            # INT-573/INT-982：可见性字段——网关侧 admin 私有任务审计预取
            # （preload_private_state）与 legacy /api/v1/execution/ 防旁路守卫
            # 依赖，详情经网关 TaskDetailData schema 显式挑选，不外泄给前端
            'visibility': task.visibility,
            'created_by_user_id': task.created_by_user_id,
            'device_types': device_types,
            'config': task.config or {},
            'algorithm_type': task.algorithm_type,
            'algorithm_params': task.algorithm_params,
            'started_at': task.started_at.isoformat() if task.started_at else None,
            'completed_at': task.completed_at.isoformat() if task.completed_at else None,
            # 用例级口径：total_cases/completed/failed 按去重用例数（目标多行不重复计）
            'total_cases': case_counts['total'],
            'case_count': case_counts['total'],
            'device_count': len(devices),
            'completed_cases': case_counts['completed'],
            'failed_cases': case_counts['failed'],
            'review_count': review_count,
            'tags': tag_names,
            'cases': cases,
            'devices': devices,
            'apis': apis,
            'labs': labs,
            'created_at': task.created_at.isoformat() if task.created_at else None,
            'updated_at': task.updated_at.isoformat() if task.updated_at else None,
            # INT-423/466：资源可见性与归属人（网关路由层 owner 校验 / 前端徽标）
            'visibility': task.visibility,
            'created_by_user_id': task.created_by_user_id,
        }
