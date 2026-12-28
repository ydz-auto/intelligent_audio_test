# -*- coding: utf-8 -*-
"""已发布任务应用服务（Published Task Service）

对齐 V9.7.10 published_task_controller 的完整业务逻辑：
- publish：日常任务 → 已发布任务（配置快照 + 版本 v1 + 报告冻结）
- get_list / get_detail：当前版本列表（分页+筛选）/ 详情（版本历史 + 来源摘要 + 执行历史）
- execute：读取快照创建新的日常任务（带追溯字段）
- create_version：不可变版本 vN → vN+1（旧版本 is_current=False）
- archive：幂等归档
- update_name：重命名作用于整个版本链

约定：所有方法返回 dict: {success, message, data, code}（与 task_service 应用服务一致）。
数据经 gRPC 序列化为 JSON，网关层负责转换 snake_case 契约。
"""
import copy
import json
import logging
from datetime import datetime

from shared.models.common_enums import AuditEvent, AuditLogCategory

from task_service.infrastructure.persistence._task_converters import _UTC_PLUS_8
from task_service.infrastructure.persistence.published_task_repository import (
    published_task_repository as repo,
    PUBLISHABLE_STATUSES,
)

logger = logging.getLogger(__name__)


class PublishedTaskService:
    """已发布任务应用服务（静态方法 + 模块级单例）。"""

    # ---------- 快照与校验 ----------

    @staticmethod
    def _build_snapshot(task):
        """从日常任务生成不可变配置快照（camelCase 字段名契约）。

        INT-303：快照内联冻结任务详情全量数据（taskSnapshot）——任务基本信息、
        用例完整配置深拷贝（rounds/音频引用/标签/分组/评价维度/算法参数/参考
        参数内容）、关联设备/API/播放设备引用快照。源任务/源用例后续被编辑/
        删除不再影响已发布版本（与 INT-258 报告冻结同一语义）。

        Args:
            task: Task PO（必须已加载 config/algorithm_type/algorithm_params）
        """
        case_ids = repo.get_task_case_ids(task.id)
        if not case_ids:
            # 历史数据兜底：task_case_relations 缺失时，从该任务的报告用例取
            case_ids = repo.get_task_report_case_ids(task.id)
        case_devices = repo.get_task_case_devices(task.id)
        device_ids = repo.get_task_device_ids(task.id)
        api_ids = repo.get_task_api_ids(task.id)
        tag_names = repo.get_task_tag_names(task.id)
        return {
            'caseIds': list(dict.fromkeys(case_ids)),  # 去重保序
            # 用例级被测设备选择（差异#2 收尾：执行时按此还原 device_type 路由，
            # 取代已废弃的 task.type 快照语义）
            'caseDevices': case_devices,
            'deviceIds': list(dict.fromkeys(device_ids)),
            'apiIds': list(dict.fromkeys(api_ids)),
            'config': task.config or {},
            'algorithmType': task.algorithm_type,
            'algorithmParams': task.algorithm_params or {},
            'tags': tag_names,
            'sourceTaskId': task.id,
            # 任务详情冻结（INT-303）：发布时内联任务详情全量数据
            'taskSnapshot': repo.freeze_task_snapshot(task),
        }

    @staticmethod
    def _get_publishable_task(source_task_id):
        """校验并返回可发布的源日常任务（设计文档 §5.1/§5.2）。"""
        if not source_task_id:
            return None, 'sourceTaskId 不能为空', 100, 400
        task = repo.get_task(source_task_id)
        if not task or task.deleted:
            return None, '源任务不存在或已删除', 201, 404
        if task.status not in PUBLISHABLE_STATUSES:
            return None, (
                f'任务当前状态为 {task.status}，仅 completed/failed/stopped/pending 可发布'
            ), 203, 400
        return task, None, 0, 0

    @staticmethod
    def _validate_snapshot(snapshot):
        """快照完整性校验：至少一个存在用例；已删除的用例 ID 自动过滤。"""
        case_ids = snapshot.get('caseIds') or []
        if not case_ids:
            return None, '已发布任务至少需要包含一个测试用例', 100, 400
        existing = repo.get_existing_case_ids(case_ids)
        valid = [cid for cid in dict.fromkeys(case_ids) if cid in existing]
        if not valid:
            return None, '用例不存在（已删除），无法发布', 100, 400
        return valid, None, 0, 0

    @staticmethod
    def _resolve_executable_cases(snapshot):
        """执行/建新版本前的用例口径解析（INT-303 双轨）。

        - 快照带 taskSnapshot.cases（冻结轨）→ 引用 caseIds 可已失效，以冻结
          用例为准（跳过引用轨校验，源用例被删不阻塞版本执行）；
        - 否则（存量引用轨）→ 校验源用例仍存在。

        Returns:
            (frozen_cases, case_ids, err, code)：冻结轨时 case_ids 为空占位
            （执行链路由还原结果给出）；引用轨时 case_ids 为过滤后的存活子集。
        """
        frozen_cases = (snapshot.get('taskSnapshot') or {}).get('cases') or []
        if frozen_cases:
            return frozen_cases, [], None, 0
        case_ids, err, code, _ = PublishedTaskService._validate_snapshot(snapshot)
        return [], case_ids or [], err, code

    # ---------- 发布 ----------

    @staticmethod
    def _coerce_benchmark(value) -> bool:
        """benchmark 请求字段归一化：接受 bool / 'true'/'false' 字符串，默认 False。"""
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.strip().lower() == 'true'
        return bool(value)

    @staticmethod
    def _merge_benchmark_snapshot_fields(snapshot: dict, data: dict) -> dict:
        """Benchmark 分组字段合并进快照（设计文档 §6.2）。

        benchmarkSuite / benchmarkCategory：请求显式指定时写入快照；
        未指定时保留快照原值（新版本继承语义由调用方按当前版本快照处理）。
        """
        snapshot = dict(snapshot or {})
        for key in ('benchmarkSuite', 'benchmarkCategory'):
            value = data.get(key) or data.get(
                'benchmark_suite' if key == 'benchmarkSuite' else 'benchmark_category')
            if value is not None and str(value).strip():
                snapshot[key] = str(value).strip()
        return snapshot

    @staticmethod
    def _write_audit(event: AuditEvent, payload: dict) -> None:
        """审计事件落审计文件（category=System，INT-1793 S4 改调审计写入器）。

        task_service 是审计文件的唯一写盘者（H4），本进程内直接调用写入器，
        不再直写 logs 表（logs 表零写入）。审计写入失败仅告警不回滚：
        主流程已成功，审计为旁路记录。
        """
        try:
            from shared.logging.audit_writer import write_audit_event
            write_audit_event(
                event=event.value,
                category=AuditLogCategory.SYSTEM.value,
                module='published_task',
                source='published_task_service',
                content=json.dumps({
                    'event': event.value,
                    **payload,
                    'result': 'success',
                }, ensure_ascii=False),
            )
        except Exception:
            logger.warning('审计事件 %s 写审计文件失败', event.value, exc_info=True)

    @staticmethod
    def _resolve_operator(data: dict):
        """从请求上下文提取操作人用户 ID（网关从 JWT 注入；AUTH_MODE=off 时为 None）。"""
        value = (data or {}).get('operator_user_id')
        if value in (None, '', 0):
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _audit_benchmark_marked(pt) -> None:
        """Benchmark 标记审计事件落库（PUBLISHED_TASK_BENCHMARK_MARKED）。"""
        PublishedTaskService._write_audit(AuditEvent.PUBLISHED_TASK_BENCHMARK_MARKED, {
            'published_task_id': pt.id,
            'task_group_id': pt.task_group_id or pt.id,
            'version': pt.version,
            'source_task_id': pt.source_task_id,
            'published_by': pt.published_by,
        })

    @staticmethod
    def publish(data: dict) -> dict:
        """发布：日常任务 → 已发布任务 v1（冻结快照 + 报告快照）。"""
        try:
            source_task_id = data.get('source_task_id') or data.get('sourceTaskId')
            name = (data.get('name') or '').strip()
            if not source_task_id:
                return {'success': False, 'message': 'sourceTaskId 不能为空', 'data': None, 'code': 100}
            if not name:
                return {'success': False, 'message': '任务名称不能为空', 'data': None, 'code': 101}

            task, err, code, http = PublishedTaskService._get_publishable_task(source_task_id)
            if err:
                return {'success': False, 'message': err, 'data': None, 'code': code}

            # INT-423：源任务私有非 owner 不允许发布（越权读取源数据 → 403）
            from shared.infrastructure.visibility_filter import check_visible
            from task_service.infrastructure.visibility_context import visibility_identity
            _uid, _is_admin = visibility_identity()
            try:
                check_visible(task.created_by_user_id, task.visibility, _uid, _is_admin)
            except PermissionError as e:
                return {'success': False, 'message': str(e), 'data': None, 'code': 403}

            snapshot = PublishedTaskService._build_snapshot(task)
            snapshot = PublishedTaskService._merge_benchmark_snapshot_fields(snapshot, data)
            _, err, code, _ = PublishedTaskService._validate_snapshot(snapshot)
            if err:
                return {'success': False, 'message': err, 'data': None, 'code': code}
            report_snapshot = repo.freeze_report_snapshot(source_task_id)

            benchmark = PublishedTaskService._coerce_benchmark(data.get('benchmark'))
            operator = PublishedTaskService._resolve_operator(data)
            pt = repo.create(
                name=name,
                description=data.get('description'),
                source_task_id=source_task_id,
                algorithm_type=snapshot.get('algorithmType'),
                status='published',
                version=1,
                is_current=True,
                benchmark=benchmark,
                snapshot_config=snapshot,
                report_snapshot=report_snapshot,
                publish_reason=data.get('publish_reason') or data.get('publishReason'),
                published_by=operator,
            )
            if benchmark:
                PublishedTaskService._audit_benchmark_marked(pt)
            PublishedTaskService._write_audit(AuditEvent.PUBLISHED_TASK_CREATED, {
                'published_task_id': pt.id,
                'task_group_id': pt.task_group_id or pt.id,
                'version': pt.version,
                'source_task_id': source_task_id,
                'published_by': pt.published_by,
            })
            return {'success': True, 'message': '已发布任务创建成功', 'data': {'id': pt.id}, 'code': 201}
        except Exception as e:
            logger.exception('发布已发布任务失败')
            return {'success': False, 'message': str(e), 'data': None, 'code': 301}

    # ---------- 查询 ----------

    @staticmethod
    def _normalize_report_snapshot(snapshot):
        """冻结报告快照读取边界归一百分数（与报告详情/用例搜索同口径）。

        快照按发布时原值冻结（保证 canonical bytes 不变），展示前按
        summary.allMetrics 元数据统一换算，前端只按单位格式化、不再猜量级。
        """
        if not isinstance(snapshot, dict):
            return snapshot
        from shared.utils.percent_utils import (
            normalize_case_metrics,
            normalize_metric_nodes,
            percent_metric_meta,
        )
        summary = snapshot.get('summary')
        metas = percent_metric_meta(summary if isinstance(summary, dict) else {})
        if not metas:
            return snapshot
        normalized = dict(snapshot)
        if isinstance(summary, dict):
            new_summary = dict(summary)
            aggregated_fields = (
                'metricData', 'tagMetricData', 'tagCategoryMetricData',
                'caseTypeStats', 'deviceStats', 'apiStats',
            )
            for key in aggregated_fields:
                value = new_summary.get(key)
                if value in (None, [], {}):
                    continue
                new_summary[key] = normalize_metric_nodes(
                    value, metas, aggregated=True)
            raw_data = new_summary.get('rawData')
            if raw_data not in (None, [], {}):
                new_summary['rawData'] = normalize_metric_nodes(
                    raw_data, metas, aggregated=False)
            normalized['summary'] = new_summary
        if snapshot.get('cases'):
            normalized['cases'] = normalize_case_metrics(
                snapshot['cases'], metas)
        return normalized

    @staticmethod
    def _item_dict(pt, version_count=None) -> dict:
        """PublishedTask PO → 列表项 dict（snake_case 契约）。"""
        return {
            'id': pt.id,
            'source_task_id': pt.source_task_id,
            'name': pt.name,
            'description': pt.description,
            'algorithm_type': getattr(pt, 'algorithm_type', None),
            'status': pt.status,
            'benchmark': bool(pt.benchmark),
            'version': pt.version,
            'is_current': pt.is_current,
            'version_count': version_count,
            'published_by': pt.published_by,
            'published_at': pt.published_at.isoformat() if pt.published_at else None,
            # 已发布任务卡「创建人」展示（姓名由前端按需解析）
            'created_by_user_id': getattr(pt, 'created_by_user_id', None),
            'archived_at': pt.archived_at.isoformat() if pt.archived_at else None,
            'created_at': pt.created_at.isoformat() if pt.created_at else None,
        }

    @staticmethod
    def get_list(page: int = 1, per_page: int = 10, status: str = '',
                 keyword: str = '',
                 algorithm_type: str = '',
                 benchmark=None,
                 start_date: str = '', end_date: str = '') -> dict:
        """当前版本列表（分页 + status/keyword/algorithm_type/benchmark/时间筛选 + 版本数统计）。"""
        try:
            rows, total = repo.get_list(
                page=page, per_page=per_page, status=status, keyword=keyword,
                algorithm_type=algorithm_type,
                benchmark=benchmark,
                start_date=start_date, end_date=end_date,
            )
            group_ids = [r.task_group_id or r.id for r in rows]
            version_counts = repo.get_version_counts(group_ids)
            items = [
                PublishedTaskService._item_dict(
                    r, version_counts.get(r.task_group_id or r.id, 1)
                )
                for r in rows
            ]
            pages = (total + per_page - 1) // per_page if total else 0
            return {
                'success': True,
                'message': 'ok',
                'data': {
                    'items': items,
                    'total': total,
                    'page': page,
                    'per_page': per_page,
                    'pages': pages,
                },
                'code': 0,
            }
        except Exception as e:
            logger.exception('查询已发布任务列表失败')
            return {'success': False, 'message': str(e), 'data': None, 'code': 301}

    @staticmethod
    def get_detail(published_task_id: int) -> dict:
        """详情（元数据 + 快照 + 来源任务摘要 + 版本历史 + 执行历史）。

        INT-423：私有已发布任务对非 owner 视为不存在（404 语义，存量 NULL
        owner 行默认 shared 不受影响）。
        """
        try:
            pt = repo.get_by_id(published_task_id)
            if not pt:
                return {'success': False, 'message': '已发布任务不存在', 'data': None, 'code': 201}

            from shared.infrastructure.visibility_filter import VisibilityDenied, check_visible
            from task_service.infrastructure.visibility_context import visibility_identity
            _uid, _is_admin = visibility_identity()
            try:
                check_visible(pt.created_by_user_id, pt.visibility, _uid, _is_admin)
            except VisibilityDenied:
                return {'success': False, 'message': '已发布任务不存在', 'data': None, 'code': 201}

            source_summary = repo.get_source_task_summary(pt.source_task_id)

            group_id = pt.task_group_id or pt.id
            group_versions = repo.get_group_versions(group_id)
            versions = [
                PublishedTaskService._item_dict(v) for v in group_versions
            ]

            version_ids = [v.id for v in group_versions]
            execution_history = repo.get_execution_history(version_ids)
            for item in execution_history:
                if not item.get('version'):
                    item['version'] = pt.version

            return {
                'success': True,
                'message': 'ok',
                'data': {
                    'id': pt.id,
                    'task_group_id': group_id,
                    'source_task_id': pt.source_task_id,
                    'name': pt.name,
                    'description': pt.description,
                    'status': pt.status,
                    'benchmark': bool(pt.benchmark),
                    'version': pt.version,
                    'is_current': pt.is_current,
                    'snapshot_config': pt.snapshot_config or {},
                    # INT-303：任务详情冻结标记（存量快照无 taskSnapshot → 历史版本）
                    'has_task_snapshot': bool(
                        (pt.snapshot_config or {}).get('taskSnapshot')),
                    'publish_reason': pt.publish_reason,
                    'published_by': pt.published_by,
                    'published_at': pt.published_at.isoformat() if pt.published_at else None,
                    'archived_by': pt.archived_by,
                    'archived_at': pt.archived_at.isoformat() if pt.archived_at else None,
                    'source_task_name': source_summary['name'] if source_summary else None,
                    'source_task_status': source_summary['status'] if source_summary else None,
                    'source_task_total_cases': source_summary['total_cases'] if source_summary else None,
                    'source_task_completed_cases': source_summary['completed_cases'] if source_summary else None,
                    'report_snapshot': PublishedTaskService._normalize_report_snapshot(
                        pt.report_snapshot) if pt.report_snapshot else None,
                    'has_report_snapshot': bool(pt.report_snapshot),
                    'versions': versions,
                    'execution_history': execution_history,
                },
                'code': 0,
            }
        except Exception as e:
            logger.exception('查询已发布任务详情失败')
            return {'success': False, 'message': str(e), 'data': None, 'code': 301}

    # ---------- 执行 ----------

    @staticmethod
    def execute(published_task_id: int, operator_user_id=None) -> dict:
        """执行：按快照创建新的日常任务（带追溯字段）。

        INT-303 版本执行语义：每次执行都是快照的复现——快照带 taskSnapshot
        （冻结任务详情）时，用例按冻结数据还原（源用例被删/改后仍按发布时
        配置执行）；存量快照无 taskSnapshot 时回退引用轨（源用例必须存在）。
        """
        try:
            pt = repo.get_by_id(published_task_id)
            if not pt:
                return {'success': False, 'message': '已发布任务不存在', 'data': None, 'code': 201}
            if pt.status == 'archived':
                return {'success': False, 'message': '已归档任务禁止执行，请选择可用版本', 'data': None, 'code': 203}

            # INT-423：私有已发布任务非 owner 不允许执行（写操作 403 语义）
            from shared.infrastructure.visibility_filter import check_visible
            from task_service.infrastructure.visibility_context import visibility_identity
            _uid, _is_admin = visibility_identity()
            try:
                check_visible(pt.created_by_user_id, pt.visibility, _uid, _is_admin)
            except PermissionError as e:
                return {'success': False, 'message': str(e), 'data': None, 'code': 403}

            snapshot = pt.snapshot_config or {}
            frozen_cases, case_ids, err, code = PublishedTaskService._resolve_executable_cases(snapshot)
            if err:
                return {'success': False, 'message': err, 'data': None, 'code': code}

            # INT-303：taskSnapshot 存在时按冻结数据还原用例（影子用例 + 路由重映射）
            restored_cases = None
            if frozen_cases:
                restored_cases = repo.restore_frozen_cases(
                    frozen_cases, snapshot.get('caseDevices'))
                # 还原结果按 (用例, 路由) 展开，用例 ID 去重后作为 case_ids 口径
                case_ids = list(dict.fromkeys(rc[0] for rc in restored_cases))

            new_task_id = repo.create_daily_task(
                name=f"{pt.name} (v{pt.version})",
                description=pt.description,
                snapshot_config=snapshot,
                case_ids=case_ids,
                restored_cases=restored_cases,
            )
            repo.update_task_trace(
                new_task_id,
                execution_source='published_task',
                published_task_id=pt.id,
                published_task_version=pt.version,
            )
            PublishedTaskService._write_audit(AuditEvent.PUBLISHED_TASK_EXECUTED, {
                'published_task_id': pt.id,
                'task_group_id': pt.task_group_id or pt.id,
                'version': pt.version,
                'new_task_id': new_task_id,
                'operator_user_id': operator_user_id,
            })
            return {
                'success': True,
                'message': '日常任务创建成功，可前往任务列表执行',
                'data': {
                    'task_id': new_task_id,
                    'task_name': f"{pt.name} (v{pt.version})",
                    'published_task_id': pt.id,
                    'published_task_version': pt.version,
                },
                'code': 0,
            }
        except Exception as e:
            logger.exception('执行已发布任务失败')
            return {'success': False, 'message': str(e), 'data': None, 'code': 301}

    # ---------- 新版本 ----------

    @staticmethod
    def create_version(published_task_id: int, data: dict) -> dict:
        """创建新版本：不可变版本 vN → vN+1（旧版本 is_current=False）。"""
        try:
            pt = repo.get_by_id(published_task_id)
            if not pt:
                return {'success': False, 'message': '已发布任务不存在', 'data': None, 'code': 201}

            # INT-423：私有已发布任务非 owner 不允许建新版本（写操作 403 语义）
            from shared.infrastructure.visibility_filter import check_visible
            from task_service.infrastructure.visibility_context import visibility_identity
            _uid, _is_admin = visibility_identity()
            try:
                check_visible(pt.created_by_user_id, pt.visibility, _uid, _is_admin)
            except PermissionError as e:
                return {'success': False, 'message': str(e), 'data': None, 'code': 403}

            group_id = pt.task_group_id or pt.id
            current = repo.get_current_version(group_id) or pt

            source_task_id = data.get('source_task_id') or data.get('sourceTaskId')
            if source_task_id:
                task, err, code, _ = PublishedTaskService._get_publishable_task(source_task_id)
                if err:
                    return {'success': False, 'message': err, 'data': None, 'code': code}
                # INT-423：新版本指定新来源任务时，源任务私有非 owner 不允许（403）
                from shared.infrastructure.visibility_filter import check_visible
                from task_service.infrastructure.visibility_context import visibility_identity
                _uid, _is_admin = visibility_identity()
                try:
                    check_visible(task.created_by_user_id, task.visibility, _uid, _is_admin)
                except PermissionError as e:
                    return {'success': False, 'message': str(e), 'data': None, 'code': 403}
                snapshot = PublishedTaskService._build_snapshot(task)
                new_source_task_id = task.id
                # INT-258：新版本指定新来源任务时，冻结该任务当前的真实报告（引用+冻结双轨）
                new_report_snapshot = repo.freeze_report_snapshot(new_source_task_id)
            else:
                # 深拷贝：沿用当前版本快照（含 taskSnapshot 冻结任务详情，INT-303
                # 版本链语义延续——不重新冻结，版本 vN+1 的任务详情即 vN 冻结值）
                snapshot = copy.deepcopy(current.snapshot_config or {})
                new_source_task_id = current.source_task_id
                # 来源任务未变化，沿用当前版本冻结报告（版本链语义延续）
                new_report_snapshot = current.report_snapshot
            # Benchmark 分组字段：请求未显式指定时继承当前版本快照（版本链语义延续）
            request_snapshot = PublishedTaskService._merge_benchmark_snapshot_fields({}, data)
            if not request_snapshot.get('benchmarkSuite'):
                request_snapshot['benchmarkSuite'] = (current.snapshot_config or {}).get('benchmarkSuite')
            if not request_snapshot.get('benchmarkCategory'):
                request_snapshot['benchmarkCategory'] = (current.snapshot_config or {}).get('benchmarkCategory')
            snapshot = PublishedTaskService._merge_benchmark_snapshot_fields(
                snapshot, request_snapshot)
            # INT-303 双轨校验：快照带冻结任务详情时以冻结用例为准（源用例可已失效）
            _, valid_case_ids, err, code = PublishedTaskService._resolve_executable_cases(snapshot)
            if err:
                return {'success': False, 'message': err, 'data': None, 'code': code}
            _ = valid_case_ids

            # benchmark 标记：请求未显式指定时继承当前版本（版本链语义延续）
            if data.get('benchmark') is not None:
                benchmark = PublishedTaskService._coerce_benchmark(data.get('benchmark'))
            else:
                benchmark = bool(current.benchmark)

            new_version = repo.create_version(
                task_group_id=group_id,
                source_task_id=new_source_task_id,
                name=(data.get('name') or '').strip() or current.name,
                description=data.get('description')
                if data.get('description') is not None else current.description,
                version=current.version + 1,
                algorithm_type=snapshot.get('algorithmType'),
                benchmark=benchmark,
                snapshot_config=snapshot,
                report_snapshot=new_report_snapshot,
                publish_reason=data.get('publish_reason') or data.get('publishReason'),
                published_by=PublishedTaskService._resolve_operator(data),
                demote_id=current.id,  # 同事务：旧版本 is_current=False
            )
            if benchmark:
                PublishedTaskService._audit_benchmark_marked(new_version)
            PublishedTaskService._write_audit(AuditEvent.PUBLISHED_TASK_VERSION_CREATED, {
                'published_task_id': new_version.id,
                'task_group_id': group_id,
                'version': new_version.version,
                'source_task_id': new_source_task_id,
                'published_by': new_version.published_by,
                'previous_version_id': current.id,
            })
            return {
                'success': True,
                'message': f'已发布任务 v{new_version.version} 创建成功',
                'data': {'id': new_version.id},
                'code': 201,
            }
        except Exception as e:
            logger.exception('创建已发布任务新版本失败')
            return {'success': False, 'message': str(e), 'data': None, 'code': 301}

    # ---------- 归档 ----------

    @staticmethod
    def archive(published_task_id: int, operator_user_id=None) -> dict:
        """归档（幂等：已归档直接返回成功）。"""
        try:
            pt = repo.get_by_id(published_task_id)
            if not pt:
                return {'success': False, 'message': '已发布任务不存在', 'data': None, 'code': 201}
            if pt.status == 'archived':
                return {
                    'success': True, 'message': '任务已归档',
                    'data': {'id': pt.id, 'status': pt.status}, 'code': 0,
                }
            # INT-423：私有已发布任务非 owner 不允许归档（写操作 403 语义）
            from shared.infrastructure.visibility_filter import check_visible
            from task_service.infrastructure.visibility_context import visibility_identity
            _uid, _is_admin = visibility_identity()
            try:
                check_visible(pt.created_by_user_id, pt.visibility, _uid, _is_admin)
            except PermissionError as e:
                return {'success': False, 'message': str(e), 'data': None, 'code': 403}
            pt = repo.archive(published_task_id, archived_by=operator_user_id)
            PublishedTaskService._write_audit(AuditEvent.PUBLISHED_TASK_ARCHIVED, {
                'published_task_id': pt.id,
                'task_group_id': pt.task_group_id or pt.id,
                'version': pt.version,
                'source_task_id': pt.source_task_id,
                'operator_id': operator_user_id or pt.archived_by,
                'archived_by': pt.archived_by,
            })
            return {
                'success': True, 'message': '任务已归档',
                'data': {'id': pt.id, 'status': pt.status}, 'code': 0,
            }
        except Exception as e:
            logger.exception('归档已发布任务失败')
            return {'success': False, 'message': str(e), 'data': None, 'code': 301}

    # ---------- 重命名 ----------

    @staticmethod
    def update_name(published_task_id: int, data: dict) -> dict:
        """重命名（作用于整个版本链，task_group_id 锚点）。"""
        try:
            name = (data.get('name') or '').strip()
            if not name:
                return {'success': False, 'message': '任务名称不能为空', 'data': None, 'code': 101}
            pt = repo.get_by_id(published_task_id)
            if not pt:
                return {'success': False, 'message': '已发布任务不存在', 'data': None, 'code': 201}
            # INT-423：私有已发布任务非 owner 不允许重命名（写操作 403 语义）
            from shared.infrastructure.visibility_filter import check_visible
            from task_service.infrastructure.visibility_context import visibility_identity
            _uid, _is_admin = visibility_identity()
            try:
                check_visible(pt.created_by_user_id, pt.visibility, _uid, _is_admin)
            except PermissionError as e:
                return {'success': False, 'message': str(e), 'data': None, 'code': 403}
            repo.update_name(published_task_id, name)
            return {
                'success': True, 'message': '任务名称已更新',
                'data': {'id': pt.id, 'name': name}, 'code': 0,
            }
        except Exception as e:
            logger.exception('重命名已发布任务失败')
            return {'success': False, 'message': str(e), 'data': None, 'code': 301}


# 模块级单例
published_task_service = PublishedTaskService()
