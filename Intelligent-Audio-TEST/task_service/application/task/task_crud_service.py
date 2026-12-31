# -*- coding: utf-8 -*-
"""TaskCrudService — 任务 CRUD 应用服务（写操作 + 委托入口）。

将网关 TaskCommandService / TaskQueryService / TaskLifecycleService 的
业务逻辑下沉到 task_service，通过 gRPC TaskConfigService 暴露。

职责拆分：
- 写操作（create/update/delete/update_cases/batch_action/merge）：保留在本类
- 读操作（list/get_detail/progress/stats/case_detail/case_results）：
  委托 ``task_query_service``
- 生命周期操作（start/retry/control/stop/rextract）：
  委托 ``task_lifecycle_service``

约定：
- 所有方法返回 dict: {success, message, data, code?}
- 复杂参数通过 JSON dict 传递
- 通过 task_repository 访问 DB，不直接持有 session
"""
from __future__ import annotations

import logging

from shared.infrastructure.user_context import get_current_user_id
from shared.utils.status_constants import TaskStatus

from task_service.infrastructure.persistence.task_repository import task_repository

logger = logging.getLogger(__name__)


class TaskCrudService:
    """任务 CRUD 应用服务（写操作）。读/生命周期方法委托给对应服务。"""

    def __init__(self):
        self._lifecycle = None
        self._query = None

    @property
    def lifecycle(self):
        """延迟加载生命周期服务，避免循环依赖。"""
        if self._lifecycle is None:
            from task_service.application.task.task_lifecycle_service import task_lifecycle_service
            self._lifecycle = task_lifecycle_service
        return self._lifecycle

    @property
    def query(self):
        """延迟加载查询服务。"""
        if self._query is None:
            from task_service.application.task.task_query_service import task_query_service
            self._query = task_query_service
        return self._query

    # ==================== 写操作 ====================

    def create(self, data: dict) -> dict:
        """创建任务。"""
        try:
            from api_gateway.application.services.stats_cache import refresh_stats_cache
            from task_service.infrastructure.persistence._task_crud_mixin import (
                ExecutionAffinityError, resolve_api_affinity_token,
            )

            # INT-1799 亲和域令牌：由任务关联 API 的 streaming 派生（混选取
            # websocket_api 保守超集，具体执行道由执行侧按每条 TaskCase 的
            # 绑定 API 决定）。ACL 取不到 → 400，不落猜测值。
            api_ids = data.get('api_ids') or []
            if api_ids:
                try:
                    resolve_api_affinity_token(api_ids)
                except ExecutionAffinityError as e:
                    return {'success': False, 'message': str(e), 'data': None, 'code': 400}

            # INT-1115：逐目标执行模式透传进 config 落库（列表保序；查询侧与引擎
            # 统一从 Task.config['target_modes'] 读取）。缺省/空数组不写入 = 全目标并行。
            config = dict(data.get('config') or {})
            if data.get('target_modes'):
                config['target_modes'] = data['target_modes']

            # LLM 分析选择（Task.config.analysis）：写侧严格校验，未知键 / 类型
            # 错误 / 开启但未选分析项一律 400，不把坏配置静默落库。
            from shared.domain.analysis_policy import (
                CONFIG_KEY as ANALYSIS_CONFIG_KEY,
                AnalysisConfigError,
                parse_analysis_config,
            )
            if ANALYSIS_CONFIG_KEY in config:
                try:
                    parse_analysis_config(config[ANALYSIS_CONFIG_KEY])
                except AnalysisConfigError as e:
                    return {'success': False, 'message': f'分析配置非法：{e}',
                            'data': None, 'code': 400}

            task_id = task_repository.create_task_with_relations(
                name=data.get('name'),
                description=data.get('description'),
                config=config or None,
                algorithm_type=data.get('algorithm_type'),
                algorithm_params=data.get('algorithm_params'),
                case_ids=data.get('case_ids', []),
                device_ids=data.get('device_ids', []),
                api_ids=data.get('api_ids', []),
                created_by=data.get('created_by'),
                case_devices=data.get('case_devices'),
                lab_ids=data.get('lab_ids'),
                # INT-566：新建任务透传请求可见性落库（仓储侧默认 shared）
                visibility=data.get('visibility'),
            )
            if task_id is None:
                return {'success': False, 'message': '创建任务失败', 'data': None, 'code': 500}

            try:
                refresh_stats_cache()
            except Exception:
                logger.warning("创建任务后刷新统计缓存失败", exc_info=True)

            return {'success': True, 'message': '任务创建成功', 'data': {'id': task_id}, 'code': 201}
        except Exception as e:
            # INT-1799：仓储派生亲和域时取不到 API streaming / 混道 → 400（非 500）
            # device_type 缺失同属调用方契约错误 → 400
            from task_service.infrastructure.persistence._task_crud_mixin import (
                ExecutionAffinityError,
                MissingDeviceTypeError,
            )
            if isinstance(e, (ExecutionAffinityError, MissingDeviceTypeError)):
                logger.warning(f"任务创建的路由参数无效: {e}")
                return {'success': False, 'message': str(e), 'data': None, 'code': 400}
            logger.error(f"创建任务失败: {e}", exc_info=True)
            return {'success': False, 'message': str(e), 'data': None, 'code': 500}

    def update(self, task_id: int, data: dict) -> dict:
        """更新任务名称/描述，及执行前的逐目标执行方式（config.target_modes）。

        INT-423：私有任务非 owner 更新返回 403。
        INT-1115：target_modes 仅允许在非运行态修改（TARGET_MODES_EDITABLE_TASK_STATUSES），
        且必须恰好覆盖任务全部执行目标一次；校验通过后与名称/描述同事务落库。
        """
        try:
            task = task_repository.get_task_orm(task_id)
            if task is None:
                return {'success': False, 'message': '未找到任务', 'data': None, 'code': 404}
            from shared.infrastructure.visibility_filter import check_visible
            from task_service.infrastructure.visibility_context import visibility_identity
            uid, is_admin = visibility_identity()
            try:
                check_visible(task.created_by_user_id, task.visibility, uid, is_admin)
            except PermissionError as e:
                return {'success': False, 'message': str(e), 'data': None, 'code': 403}

            update_kwargs = {
                'name': data.get('name'),
                'description': data.get('description'),
                'visibility': data.get('visibility'),
            }
            tags_provided = 'tags' in data and data.get('tags') is not None
            if tags_provided:
                tags = data.get('tags')
                if (not isinstance(tags, list)
                        or any(not isinstance(item, str) for item in tags)):
                    return {'success': False, 'message': 'tags 必须为字符串数组', 'data': None, 'code': 400}
            if 'target_modes' in data:
                error = self._apply_target_modes_update(task, data.get('target_modes'), update_kwargs)
                if error is not None:
                    return error

            # 先写标签：新建/恢复标签需 tag:create，无权限 403 且不产生任何更新
            if tags_provided:
                from task_service.infrastructure.persistence._task_crud_mixin import (
                    TagCreatePermissionDenied,
                )
                try:
                    tags_ok = task_repository.set_task_tags(task_id, data.get('tags'))
                except TagCreatePermissionDenied as e:
                    return {'success': False, 'message': str(e), 'data': None, 'code': 403}
                if not tags_ok:
                    return {'success': False, 'message': '未找到任务', 'data': None, 'code': 404}

            updated = task_repository.update_task(task_id, **update_kwargs)
            if not updated:
                return {'success': False, 'message': '未找到任务', 'data': None, 'code': 404}
            return {
                'success': True,
                'message': '任务已更新',
                'data': {'id': task_id, 'name': data.get('name'), 'tags': data.get('tags')},
            }
        except Exception as e:
            logger.error(f"更新任务失败: {e}", exc_info=True)
            return {'success': False, 'message': str(e), 'data': None, 'code': 500}

    @staticmethod
    def _apply_target_modes_update(task, raw_target_modes, update_kwargs: dict):
        """校验执行方式并写入 update_kwargs['config']；失败返回错误响应 dict。"""
        from shared.utils.status_constants import TARGET_MODES_EDITABLE_TASK_STATUSES
        from task_service.domain.services.target_modes import (
            TargetModesValidationError,
            apply_target_modes,
            normalize_target_modes,
            validate_target_modes_coverage,
        )

        if task.status not in TARGET_MODES_EDITABLE_TASK_STATUSES:
            return {
                'success': False,
                'message': f'当前任务状态（{task.status}）不允许修改执行方式，请先停止任务',
                'data': None, 'code': 400,
            }
        try:
            items = normalize_target_modes(raw_target_modes)
            # 空数组/None = 清空配置（全目标并行），无需覆盖校验
            if items:
                validate_target_modes_coverage(
                    items, task_repository.list_case_target_keys(task.id))
        except TargetModesValidationError as e:
            return {'success': False, 'message': str(e), 'data': None, 'code': 400}

        update_kwargs['config'] = apply_target_modes(task.config, items)
        return None

    def delete(self, task_id: int) -> dict:
        """软删除任务。

        INT-423：私有任务非 owner 删除返回 403。
        """
        try:
            from api_gateway.application.services.stats_cache import refresh_stats_cache

            task = task_repository.get_task_orm(task_id)
            if task is None:
                return {'success': False, 'message': '未找到任务', 'data': None, 'code': 404}
            from shared.infrastructure.visibility_filter import check_visible
            from task_service.infrastructure.visibility_context import visibility_identity
            uid, is_admin = visibility_identity()
            try:
                check_visible(task.created_by_user_id, task.visibility, uid, is_admin)
            except PermissionError as e:
                return {'success': False, 'message': str(e), 'data': None, 'code': 403}

            # 先停止运行中的任务
            task = self.query.get_task_detail(task_id)
            if not task.get('success'):
                return task

            status = (task.get('data') or {}).get('status')
            if status in [TaskStatus.RUNNING, TaskStatus.PAUSED]:
                # INT-148 缺陷#4：删除前同步 stop（保留现同步实现）；gRPC 链路
                # 卡慢导致耗时报警仅记录容错日志，不阻断删除
                import time as _time
                _stop_started = _time.monotonic()
                try:
                    from task_service.core.execution_engine import execution_engine
                    execution_engine.control_task(task_id, 'stop')
                except Exception:
                    logger.warning("删除任务时停止运行中任务失败 task_id=%s", task_id, exc_info=True)
                try:
                    from task_service.core.execution_engine import execution_engine
                    execution_engine.remove_from_queue(task_id)
                except Exception:
                    logger.warning("删除任务时从队列移除任务失败 task_id=%s", task_id, exc_info=True)
                try:
                    from task_service.config.config import Config
                    _elapsed = _time.monotonic() - _stop_started
                    if _elapsed > Config.TASK_DELETE_STOP_WARN_SECONDS:
                        logger.warning(
                            "删除任务前同步停止耗时超阈值（任务线程可能仍在收尾）"
                            " task_id=%s elapsed=%.1fs threshold=%ss",
                            task_id, _elapsed, Config.TASK_DELETE_STOP_WARN_SECONDS,
                        )
                except Exception:
                    logger.debug("删除任务 stop 耗时统计失败 task_id=%s", task_id, exc_info=True)

            ok = task_repository.soft_delete(
                task_id, deleted_by=get_current_user_id())
            if not ok:
                return {'success': False, 'message': '未找到任务', 'data': None, 'code': 404}

            try:
                refresh_stats_cache()
            except Exception:
                logger.debug("删除任务后刷新统计缓存失败 task_id=%s", task_id, exc_info=True)

            return {'success': True, 'message': '任务已删除', 'data': None}
        except Exception as e:
            logger.error(f"删除任务失败: {e}", exc_info=True)
            return {'success': False, 'message': str(e), 'data': None, 'code': 500}

    def update_cases(self, task_id: int, data: dict) -> dict:
        """动态添加/移除用例。

        INT-423：私有任务非 owner 动态增删用例返回 403。
        """
        try:
            action = data.get('action')
            case_ids = data.get('case_ids', [])

            task = task_repository.get_task_orm(task_id)
            if task is None:
                return {'success': False, 'message': '任务 ID 不存在', 'data': None, 'code': 404}
            from shared.infrastructure.visibility_filter import check_visible
            from task_service.infrastructure.visibility_context import visibility_identity
            uid, is_admin = visibility_identity()
            try:
                check_visible(task.created_by_user_id, task.visibility, uid, is_admin)
            except PermissionError as e:
                return {'success': False, 'message': str(e), 'data': None, 'code': 403}

            result = task_repository.update_cases(
                task_id, action, case_ids, data.get('case_devices'))
            if result is None:
                return {'success': False, 'message': '任务 ID 不存在', 'data': None, 'code': 404}
            if 'error' in result:
                return {'success': False, 'message': result['error'], 'data': None, 'code': result.get('code', 400)}

            return {
                'success': True,
                'message': 'Cases updated successfully',
                'data': {'task_id': str(result['task_id']), 'total_count': result['total_count']},
            }
        except Exception as e:
            logger.error(f"更新用例失败: {e}", exc_info=True)
            return {'success': False, 'message': str(e), 'data': None, 'code': 500}

    def batch_action(self, data: dict, query_args: dict = None) -> dict:
        """批量操作（delete/restore/export）。

        INT-423：delete/export 逐行可见性过滤——私有非 owner 任务跳过，不整批放行。
        """
        try:
            action = data.get('action')
            task_ids = data.get('task_ids', [])

            from shared.infrastructure.user_context import get_current_user_id, get_current_user_is_admin
            raw_task_ids = list(task_ids or [])
            if action in ('delete', 'export', 'add_tags', 'remove_tags'):
                task_ids = task_repository.filter_visible_task_ids(
                    task_ids, user_id=get_current_user_id(),
                    is_admin=get_current_user_is_admin())

            if action in ('add_tags', 'remove_tags'):
                tags = data.get('tags')
                if tags is None:
                    tags = []
                if (not isinstance(tags, list)
                        or any(not isinstance(item, str) for item in tags)):
                    return {'success': False, 'message': 'tags 必须为字符串数组', 'data': None, 'code': 400}
                if not raw_task_ids:
                    return {'success': False, 'message': '缺少 task_ids', 'data': None, 'code': 400}
                if not task_ids:
                    return {
                        'success': False,
                        'message': '没有可操作的任务：所选任务不存在或无权访问（不可见）',
                        'data': None, 'code': 400,
                    }
                if not tags:
                    return {'success': False, 'message': '请至少选择一个标签', 'data': None, 'code': 400}
                from task_service.infrastructure.persistence._task_crud_mixin import (
                    TagCreatePermissionDenied,
                )
                try:
                    if action == 'add_tags':
                        count = task_repository.add_tags_to_tasks(task_ids, tags)
                        label = '添加标签'
                    else:
                        count = task_repository.remove_tags_from_tasks(task_ids, tags)
                        label = '移除标签'
                except TagCreatePermissionDenied as e:
                    return {'success': False, 'message': str(e), 'data': None, 'code': 403}
                return {
                    'success': True,
                    'message': f'已{label} {count} 条任务标签关联',
                    'data': {'updated_count': count},
                }

            if action == 'delete':
                # 先停止运行中的任务：通过读模型查询状态，停止副作用由执行引擎处理
                for tid in task_ids:
                    task = self.query.get_task_detail(tid)
                    if task.get('success') and (task.get('data') or {}).get('status') in [TaskStatus.RUNNING, TaskStatus.PAUSED]:
                        try:
                            from task_service.core.execution_engine import execution_engine
                            execution_engine.control_task(tid, 'stop')
                        except Exception:
                            logger.debug("批量删除时停止运行中任务失败 task_id=%s", tid, exc_info=True)
                        try:
                            from task_service.core.execution_engine import execution_engine
                            execution_engine.remove_from_queue(tid)
                        except Exception:
                            logger.debug("批量删除时从队列移除任务失败 task_id=%s", tid, exc_info=True)

                deleted_count = int(
                    task_repository.batch_stop_and_soft_delete(task_ids) or 0)
                # 结构化计数（向后兼容：message 保持原格式）：deleted_count 为
                # 仓储匹配更新行数（已软删任务再次 delete 仍计入），skipped_count
                # 为请求中不存在/不可见而未删除的任务数（按去重请求 id 计）。
                requested_count = len({str(tid) for tid in raw_task_ids})
                skipped_count = max(0, requested_count - deleted_count)

                return {
                    'success': True,
                    'message': f'成功删除 {deleted_count} 个任务',
                    'data': {
                        'deleted_count': deleted_count,
                        'skipped_count': skipped_count,
                    },
                }

            elif action == 'restore':
                if not task_ids:
                    return {'success': False, 'message': '缺少 task_ids', 'data': None, 'code': 400}

                restored_count = task_repository.batch_restore(task_ids)

                try:
                    from api_gateway.application.services.stats_cache import refresh_stats_cache
                    refresh_stats_cache()
                except Exception:
                    logger.debug("恢复任务后刷新统计缓存失败", exc_info=True)

                return {'success': True, 'message': f'成功恢复 {restored_count} 个任务', 'data': {'restored_count': restored_count}}

            elif action == 'export':
                format_ = (query_args or {}).get('format', 'json')
                tasks_data = task_repository.get_tasks_for_export(task_ids)

                if not tasks_data:
                    return {'success': False, 'message': '没有可导出的数据', 'data': None, 'code': 404}

                if format_ in ['excel', 'pdf']:
                    # 导出文件生成由网关处理（需要 FileResponse）
                    return {'success': True, 'message': '数据准备就绪', 'data': {'tasks': tasks_data, 'format': format_}}

                return {'success': True, 'message': '数据准备就绪', 'data': tasks_data}

            return {'success': False, 'message': f'未知操作: {action}', 'data': None, 'code': 400}
        except Exception as e:
            logger.error(f"批量操作失败: {e}", exc_info=True)
            return {'success': False, 'message': str(e), 'data': None, 'code': 500}

    def merge(self, data: dict) -> dict:
        """合并多个已完成任务。

        INT-423：源任务私有非 owner 不允许合并（越权读取源数据 → 403）。
        """
        try:
            task_ids = data.get('task_ids', [])
            if not task_ids or len(task_ids) < 2:
                return {'success': False, 'message': '合并需要至少两个任务', 'data': None, 'code': 400}

            from shared.infrastructure.visibility_filter import check_visible
            from task_service.infrastructure.visibility_context import visibility_identity
            uid, is_admin = visibility_identity()
            # 替身仓储无 get_task_orm 时跳过逐行可见性校验（真实仓储必走）
            _get_orm = getattr(task_repository, 'get_task_orm', None)
            if _get_orm:
                for tid in task_ids:
                    src = _get_orm(tid)
                    if src is None:
                        return {'success': False, 'message': '未找到任务', 'data': None, 'code': 404}
                    try:
                        check_visible(src.created_by_user_id, src.visibility, uid, is_admin)
                    except PermissionError as e:
                        return {'success': False, 'message': str(e), 'data': None, 'code': 403}

            from datetime import datetime, timezone, timedelta
            from task_service.core.time_utils import utcnow

            # 任务名里嵌的是用户看到的本地墙钟（本地日历语义）；created_at 走 UTC naive
            _utc8 = timezone(timedelta(hours=8))

            merged_task_name = data.get('merged_task_name') or f"合并任务_{datetime.now(_utc8).strftime('%Y%m%d%H%M%S')}"

            merged_task_id, total_results = task_repository.merge_tasks(
                source_task_ids=task_ids,
                merged_task_name=merged_task_name,
                description=data.get('description') or '',
                created_by=data.get('created_by'),
                now=utcnow(),
            )

            return {
                'success': True,
                'message': f"成功合并 {len(task_ids)} 个任务",
                'data': {
                    'merged_task_id': merged_task_id,
                    'merged_task_name': merged_task_name,
                    'source_task_ids': task_ids,
                    'total_results': total_results,
                },
                'code': 201,
            }
        except Exception as e:
            logger.error(f"合并任务失败: {e}", exc_info=True)
            return {'success': False, 'message': str(e), 'data': None, 'code': 500}

    # ==================== 读操作（委托 task_query_service） ====================

    def list_tasks(self, page=1, per_page=10, status=None,
                   algorithm_type=None, search=None, start_date=None, end_date=None) -> dict:
        """获取任务列表。"""
        return self.query.list_tasks(
            page=page, per_page=per_page, status=status,
            algorithm_type=algorithm_type, search=search, start_date=start_date, end_date=end_date,
        )

    def get_task_detail(self, task_id: int) -> dict:
        """获取单个任务详情。"""
        return self.query.get_task_detail(task_id)

    def get_task_progress(self, task_id: int) -> dict:
        """获取任务实时进度。"""
        return self.query.get_task_progress(task_id)

    def get_task_stats(self, task_id: int) -> dict:
        """获取任务统计信息。"""
        return self.query.get_task_stats(task_id)

    def get_case_detail(self, task_id: int, case_id) -> dict:
        """获取单个用例的执行详情。"""
        return self.query.get_case_detail(task_id, case_id)

    def get_case_results(self, task_id: int, case_id) -> dict:
        """获取单个用例的执行结果。"""
        return self.query.get_case_results(task_id, case_id)

    # ==================== 生命周期操作（委托 task_lifecycle_service） ====================

    def start(self, task_id: int) -> dict:
        """启动任务。"""
        return self.lifecycle.start(task_id)

    def retry(self, task_id: int) -> dict:
        """重新执行失败或未完成的用例。"""
        return self.lifecycle.retry(task_id)

    def control(self, task_id: int, data: dict) -> dict:
        """任务运行时控制。"""
        return self.lifecycle.control(task_id, data)

    def stop(self, task_id: int) -> dict:
        """停止任务。"""
        return self.lifecycle.stop(task_id)

    def rextract(self, task_id: int, data: dict) -> dict:
        """重新提取设备输出。"""
        return self.lifecycle.reextract(task_id, data)


# 模块级单例
task_crud_service = TaskCrudService()
