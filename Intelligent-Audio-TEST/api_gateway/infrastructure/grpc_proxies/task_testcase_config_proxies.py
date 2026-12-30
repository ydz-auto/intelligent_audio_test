# -*- coding: utf-8 -*-
"""Task / TestCase 配置 CRUD 代理（从 task_config_proxies.py 拆分，P4-4）。

Task/TestCase 的 gRPC 代理类及模块级单例，作为 api_gateway 的 ACL 层，
避免 application 层直接 import shared.clients.grpc_clients。
"""
import json

from shared.clients.grpc_clients import (
    get_task_config_service_stub,
    get_testcase_config_service_stub,
)

from ._common import _attach_code, _grpc_call

from shared.proto import task_service_pb2 as task_pb


# ==================== Task 配置 CRUD 代理 ====================

class _TaskConfigProxy:
    """Task 配置 CRUD 代理：把方法调用转发到 gRPC TaskConfigService

    替代原 TaskCommandService/TaskQueryService/TaskLifecycleService 直接操作 DB 的方式，
    网关侧不再 import Task 模型和 get_db_session()，统一走 gRPC。
    所有方法返回 dict: {success, message, data, code}
    """

    def _resp(self, resp):
        """统一解析 TaskConfigResponse 为 dict（业务码透传，INT-1759 proto code）"""
        data = json.loads(resp.data) if resp.data else None
        return _attach_code({'success': resp.success, 'message': resp.message,
                             'data': data}, resp)

    @property
    def stub(self):
        """获取 TaskConfigService stub（供需要直接调 RPC 的场景使用）"""
        return get_task_config_service_stub()

    # ---- 写操作 ----

    def create(self, data):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_task_config_service_stub()
            resp = stub.CreateTaskConfig(task_pb.CreateTaskConfigRequest(
                data=json.dumps(data or {}, ensure_ascii=False, default=str),
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'创建任务失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='创建任务失败',
        )

    def update(self, task_id, data):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_task_config_service_stub()
            resp = stub.UpdateTaskConfig(task_pb.UpdateTaskConfigRequest(
                task_id=int(task_id),
                data=json.dumps(data or {}, ensure_ascii=False, default=str),
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'更新任务失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='更新任务失败',
        )

    def delete(self, task_id):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_task_config_service_stub()
            resp = stub.DeleteTaskConfig(task_pb.DeleteTaskConfigRequest(
                task_id=int(task_id),
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'删除任务失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='删除任务失败',
        )

    def update_cases(self, task_id, data):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_task_config_service_stub()
            resp = stub.UpdateTaskCases(task_pb.UpdateTaskCasesRequest(
                task_id=int(task_id),
                data=json.dumps(data or {}, ensure_ascii=False, default=str),
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'更新用例失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='更新用例失败',
        )

    def batch_action(self, data):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_task_config_service_stub()
            resp = stub.BatchActionTasks(task_pb.BatchActionTasksRequest(
                data=json.dumps(data or {}, ensure_ascii=False, default=str),
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'批量操作失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='批量操作失败',
        )

    def merge(self, data):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_task_config_service_stub()
            resp = stub.MergeTasks(task_pb.MergeTasksRequest(
                data=json.dumps(data or {}, ensure_ascii=False, default=str),
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'合并任务失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='合并任务失败',
        )

    # ---- 读操作 ----

    def list_tasks(self, page=1, per_page=10, status=None, device_type=None,
                   algorithm_type=None, search=None, start_date=None, end_date=None,
                   favorite=False, deleted=False, evaluation_status=None, merged=False,
                   cherry_pick=False, execution_status=None, merge_type=None,
                   stats=False, visibility=None, tags=None, device_ids=None, case_ids=None):
        """任务列表（device_type 经 proto type 字段承载：按用例级被测设备类型过滤）

        favorite/deleted（INT-141）：收藏/回收站过滤；操作人 user_id 经
        x-user-id metadata 自动透传（ClientUserContextInterceptor）。
        evaluation_status（INT-301）：按任务级评估状态过滤（与执行状态并列）。
        merged（INT-298）：仅合并容器任务（对齐 V9.7.10 合并页签数据源）。
        cherry_pick（INT-339）：仅挑选合并容器任务（专有关系表存在性判定）。
        execution_status（INT-301 F1）：按任务级执行状态过滤（复用派生口径，
        徽章展示与筛选命中一致）。
        merge_type（INT-577）：合并方式快捷筛选（whole|picked）——网关已映射为
        merged/cherry_pick 布尔，此处仅透传（供兼容/审计），实际过滤由布尔承载。
        stats（INT-577）：页签计数统计（merged ∪ cherry_pick 并集），task_service
        恒返回 stats 块，此处保留签名占位。
        visibility（INT-466）：可见性筛选（shared/private；空=全部）。
        """
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_task_config_service_stub()
            resp = stub.ListTasks(task_pb.ListTasksRequest(
                page=int(page),
                per_page=int(per_page),
                status=status or '',
                type=device_type or '',
                algorithm_type=algorithm_type or '',
                search=search or '',
                start_date=start_date or '',
                end_date=end_date or '',
                favorite=bool(favorite),
                deleted=bool(deleted),
                evaluation_status=evaluation_status or '',
                merged=bool(merged),
                cherry_pick=bool(cherry_pick),
                execution_status=execution_status or '',
                visibility=visibility or '',
                tags=[str(t) for t in (tags or [])],
                device_ids=[str(d) for d in (device_ids or [])],
                case_ids=[str(c) for c in (case_ids or [])],
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'查询任务列表失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='查询任务列表失败',
        )

    # ---- 收藏 / 回收站（INT-141）----

    def favorite(self, entity_type, entity_id):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_task_config_service_stub()
            resp = stub.FavoriteTask(task_pb.FavoriteEntityRequest(
                entity_type=str(entity_type),
                entity_id=str(entity_id),
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'收藏失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='收藏失败',
        )

    def unfavorite(self, entity_type, entity_id):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_task_config_service_stub()
            resp = stub.UnfavoriteTask(task_pb.FavoriteEntityRequest(
                entity_type=str(entity_type),
                entity_id=str(entity_id),
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'取消收藏失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='取消收藏失败',
        )

    def list_favorite_ids(self, entity_type=None):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_task_config_service_stub()
            resp = stub.ListFavoriteIds(task_pb.ListFavoriteIdsRequest(
                entity_type=entity_type or '',
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'查询收藏列表失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='查询收藏列表失败',
        )

    def list_deleted_tasks(self, page=1, per_page=20, search=None):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_task_config_service_stub()
            resp = stub.ListDeletedTasks(task_pb.ListDeletedTasksRequest(
                page=int(page), per_page=int(per_page), search=search or '',
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'查询任务回收站失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='查询任务回收站失败',
        )

    def restore_tasks(self, task_ids):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_task_config_service_stub()
            resp = stub.RestoreTasks(task_pb.RestoreTasksRequest(
                task_ids=[int(i) for i in (task_ids or [])],
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'恢复任务失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='恢复任务失败',
        )

    def purge_tasks(self, task_ids):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_task_config_service_stub()
            resp = stub.PurgeTasks(task_pb.PurgeTasksRequest(
                task_ids=[int(i) for i in (task_ids or [])],
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'彻底删除任务失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='彻底删除任务失败',
        )

    def get_task_detail(self, task_id):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_task_config_service_stub()
            resp = stub.GetTaskDetail(task_pb.GetTaskDetailRequest(
                task_id=int(task_id),
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'获取任务详情失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='获取任务详情失败',
        )

    def get_task_progress(self, task_id):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_task_config_service_stub()
            resp = stub.GetTaskProgress(task_pb.GetTaskProgressRequest(
                task_id=int(task_id),
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'获取任务进度失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='获取任务进度失败',
        )

    def get_task_stats(self, task_id):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_task_config_service_stub()
            resp = stub.GetTaskStats(task_pb.GetTaskStatsRequest(
                task_id=int(task_id),
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'获取任务统计失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='获取任务统计失败',
        )

    def get_case_detail(self, task_id, case_id):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_task_config_service_stub()
            resp = stub.GetCaseDetail(task_pb.GetCaseDetailRequest(
                task_id=int(task_id),
                case_id=str(case_id),
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'获取用例详情失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='获取用例详情失败',
        )

    def get_case_results(self, task_id, case_id):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_task_config_service_stub()
            resp = stub.GetCaseResults(task_pb.GetCaseResultsRequest(
                task_id=int(task_id),
                case_id=str(case_id),
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'获取用例结果失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='获取用例结果失败',
        )

    # ---- 生命周期操作 ----

    def start(self, task_id):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_task_config_service_stub()
            resp = stub.StartTaskLifecycle(task_pb.StartTaskLifecycleRequest(
                task_id=int(task_id),
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'启动任务失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='启动任务失败',
        )

    def retry(self, task_id, data=None):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_task_config_service_stub()
            resp = stub.RetryTaskLifecycle(task_pb.RetryTaskLifecycleRequest(
                task_id=int(task_id),
                # INT-302：data JSON 承载按用例选择（case_ids/mode），缺省空串整任务语义
                data=json.dumps(data or {}, ensure_ascii=False, default=str) if data else '',
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'重试任务失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='重试任务失败',
        )

    def control(self, task_id, data):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_task_config_service_stub()
            resp = stub.ControlTaskLifecycle(task_pb.ControlTaskLifecycleRequest(
                task_id=int(task_id),
                data=json.dumps(data or {}, ensure_ascii=False, default=str),
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'控制任务失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='控制任务失败',
        )

    def stop(self, task_id):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_task_config_service_stub()
            resp = stub.StopTaskLifecycle(task_pb.StopTaskLifecycleRequest(
                task_id=int(task_id),
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'停止任务失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='停止任务失败',
        )

    def reextract(self, task_id, data):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_task_config_service_stub()
            resp = stub.RextractTaskLifecycle(task_pb.RextractTaskLifecycleRequest(
                task_id=int(task_id),
                data=json.dumps(data or {}, ensure_ascii=False, default=str),
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'重新提取失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='重新提取失败',
        )

    def remove_case(self, task_id, case_id):
        """移除任务用例（INT-305）：操作人经出站拦截器 x-user-id metadata 透传"""

        def _call():
            stub = get_task_config_service_stub()
            resp = stub.RemoveTaskCaseLifecycle(task_pb.RemoveTaskCaseLifecycleRequest(
                task_id=int(task_id),
                case_id=str(case_id),
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'移除用例失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='移除用例失败',
        )


# Task 配置 CRUD 模块级单例
task_config_service = _TaskConfigProxy()


# ==================== TestCase 配置 CRUD 代理 ====================

class _TestCaseConfigProxy:
    """TestCase 配置 CRUD 代理：把方法调用转发到 gRPC TestCaseConfigService

    替代原 TestCaseCommandService/TestCaseQueryService 直接操作 DB 的方式，
    网关侧不再 import TestCase 模型和 get_db_session()，统一走 gRPC。
    所有方法返回 dict: {success, message, data, code}
    """

    def _resp(self, resp):
        """统一解析 TestCaseConfigResponse 为 dict"""
        data = json.loads(resp.data) if resp.data else None
        result = {'success': resp.success, 'message': resp.message, 'data': data}
        # 失败响应的业务码经 data JSON 透传，提升到顶层（同 Task 侧，INT-141 F2）
        if not resp.success and isinstance(data, dict) and isinstance(data.get('code'), int):
            result['code'] = data['code']
        return result

    @property
    def stub(self):
        """获取 TestCaseConfigService stub（供需要直接调 RPC 的场景使用）"""
        return get_testcase_config_service_stub()

    # ---- 写操作 ----

    def create(self, data):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_testcase_config_service_stub()
            resp = stub.CreateTestCaseConfig(task_pb.CreateTestCaseConfigRequest(
                data=json.dumps(data or {}, ensure_ascii=False, default=str),
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'创建测试用例失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='创建测试用例失败',
        )

    def update(self, tc_id, data):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_testcase_config_service_stub()
            resp = stub.UpdateTestCaseConfig(task_pb.UpdateTestCaseConfigRequest(
                tc_id=str(tc_id),
                data=json.dumps(data or {}, ensure_ascii=False, default=str),
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'更新测试用例失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='更新测试用例失败',
        )

    def delete(self, tc_id):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_testcase_config_service_stub()
            resp = stub.DeleteTestCaseConfig(task_pb.DeleteTestCaseConfigRequest(
                tc_id=str(tc_id),
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'删除测试用例失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='删除测试用例失败',
        )

    def copy(self, tc_id):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_testcase_config_service_stub()
            resp = stub.CopyTestCaseConfig(task_pb.CopyTestCaseConfigRequest(
                tc_id=str(tc_id),
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'复制测试用例失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='复制测试用例失败',
        )

    def batch_action(self, data):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_testcase_config_service_stub()
            resp = stub.BatchActionTestCases(task_pb.BatchActionTestCasesRequest(
                data=json.dumps(data or {}, ensure_ascii=False, default=str),
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'批量操作失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='批量操作失败',
        )

    def update_ref_params(self, tc_id, round_number, data):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_testcase_config_service_stub()
            resp = stub.UpdateTestCaseRefParams(task_pb.UpdateTestCaseRefParamsRequest(
                tc_id=str(tc_id),
                round_number=int(round_number),
                data=json.dumps(data or {}, ensure_ascii=False, default=str),
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'更新参考参数失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='更新参考参数失败',
        )

    # ---- 用例版本化 ----

    def create_version(self, tc_id, data=None):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_testcase_config_service_stub()
            resp = stub.CreateTestCaseVersion(task_pb.CreateTestCaseVersionRequest(
                tc_id=str(tc_id),
                data=json.dumps(data or {}, ensure_ascii=False, default=str),
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'创建用例版本失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='创建用例版本失败',
        )

    def list_versions(self, tc_id):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_testcase_config_service_stub()
            resp = stub.ListTestCaseVersions(task_pb.ListTestCaseVersionsRequest(tc_id=str(tc_id)))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'查询用例版本失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='查询用例版本失败',
        )

    def get_version_detail(self, tc_id, version_id):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_testcase_config_service_stub()
            resp = stub.GetTestCaseVersionDetail(task_pb.GetTestCaseVersionDetailRequest(
                tc_id=str(tc_id), version_id=str(version_id),
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'查询用例版本详情失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='查询用例版本详情失败',
        )

    def diff_versions(self, tc_id, from_version, to_version):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_testcase_config_service_stub()
            resp = stub.DiffTestCaseVersions(task_pb.DiffTestCaseVersionsRequest(
                tc_id=str(tc_id), from_version=str(from_version or ''),
                to_version=str(to_version or ''),
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'对比用例版本失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='对比用例版本失败',
        )

    def rollback_version(self, tc_id, version_id, data=None):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_testcase_config_service_stub()
            resp = stub.RollbackTestCaseVersion(task_pb.RollbackTestCaseVersionRequest(
                tc_id=str(tc_id), version_id=str(version_id),
                data=json.dumps(data or {}, ensure_ascii=False, default=str),
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'回滚用例版本失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='回滚用例版本失败',
        )

    def list_revisions(self, tc_id, include_snapshot=False):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_testcase_config_service_stub()
            resp = stub.ListTestCaseRevisions(task_pb.ListTestCaseRevisionsRequest(
                tc_id=str(tc_id), include_snapshot=bool(include_snapshot),
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'查询用例修订记录失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='查询用例修订记录失败',
        )

    def get_revision_detail(self, tc_id, revision_no):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_testcase_config_service_stub()
            resp = stub.GetTestCaseRevisionDetail(task_pb.GetTestCaseRevisionDetailRequest(
                tc_id=str(tc_id), revision_no=int(revision_no),
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'查询用例修订详情失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='查询用例修订详情失败',
        )

    # ---- 读操作 ----

    def list_testcases(self, page=1, per_page=10, keyword=None, tag=None,
                       group_id=None, algorithm_type=None,
                       view=None, include_deleted=False, dimension_id=None,
                       favorite=False, only_deleted=False, lab_ids=None,
                       visibility=None):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_testcase_config_service_stub()
            resp = stub.ListTestCases(task_pb.ListTestCasesRequest(
                page=int(page),
                per_page=int(per_page),
                keyword=keyword or '',
                tag=tag or '',
                group_id=group_id or '',
                algorithm_type=algorithm_type or '',
                view=view or '',
                include_deleted=bool(include_deleted),
                dimension_id=int(dimension_id) if dimension_id else 0,
                favorite=bool(favorite),
                only_deleted=bool(only_deleted),
                # INT-539：按实验室过滤（含通用用例；None/空 = 不过滤）
                lab_ids=[int(i) for i in (lab_ids or [])],
                # INT-466：可见性筛选（shared/private；空=全部）
                visibility=visibility or '',
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'查询测试用例列表失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='查询测试用例列表失败',
        )

    # ---- 收藏 / 回收站（INT-141）----

    def favorite(self, entity_type, entity_id):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_testcase_config_service_stub()
            resp = stub.FavoriteTestCase(task_pb.FavoriteEntityRequest(
                entity_type=str(entity_type),
                entity_id=str(entity_id),
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'收藏失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='收藏失败',
        )

    def unfavorite(self, entity_type, entity_id):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_testcase_config_service_stub()
            resp = stub.UnfavoriteTestCase(task_pb.FavoriteEntityRequest(
                entity_type=str(entity_type),
                entity_id=str(entity_id),
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'取消收藏失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='取消收藏失败',
        )

    def list_deleted_testcases(self, page=1, per_page=20, keyword=None):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_testcase_config_service_stub()
            resp = stub.ListDeletedTestCases(task_pb.ListDeletedTestCasesRequest(
                page=int(page), per_page=int(per_page), keyword=keyword or '',
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'查询用例回收站失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='查询用例回收站失败',
        )

    def restore_testcases(self, case_ids):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_testcase_config_service_stub()
            resp = stub.RestoreTestCases(task_pb.RestoreTestCasesRequest(
                case_ids=[str(i) for i in (case_ids or [])],
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'恢复用例失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='恢复用例失败',
        )

    def purge_testcases(self, case_ids):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_testcase_config_service_stub()
            resp = stub.PurgeTestCases(task_pb.PurgeTestCasesRequest(
                case_ids=[str(i) for i in (case_ids or [])],
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'彻底删除用例失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='彻底删除用例失败',
        )

    def get_testcase_detail(self, tc_id):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_testcase_config_service_stub()
            resp = stub.GetTestCaseDetail(task_pb.GetTestCaseDetailRequest(
                tc_id=str(tc_id),
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'获取测试用例详情失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='获取测试用例详情失败',
        )

    def get_testcases_by_ids(self, ids, include_deleted=False):
        """按 ID 列表批量取用例详情（INT-2313，单片 ≤200）。

        返回 {success, message, data:{test_cases:[detail...], missing_ids:[...]}}，
        与 get_testcase_detail 的 data 逐字段同构（服务端同一装配实现）。
        """
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_testcase_config_service_stub()
            resp = stub.GetTestCasesByIds(task_pb.GetTestCasesByIdsRequest(
                ids=[str(i) for i in (ids or [])],
                include_deleted=bool(include_deleted),
            ))
            test_cases = []
            for raw in resp.test_cases:
                parsed = json.loads(raw) if raw else None
                if isinstance(parsed, dict):
                    test_cases.append(parsed)
            return {
                'success': resp.success,
                'message': resp.message,
                'data': {
                    'test_cases': test_cases,
                    'missing_ids': [str(i) for i in resp.missing_ids],
                },
            }

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'批量获取测试用例详情失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='批量获取测试用例详情失败',
        )

    def get_testcase_stats(self):
        from shared.proto import task_service_pb2 as task_pb
        def _call():
            stub = get_testcase_config_service_stub()
            resp = stub.GetTestCaseStats(task_pb.GetTestCaseStatsRequest())
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'获取测试用例统计失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='获取测试用例统计失败',
        )

    def get_testcase_tags(self):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_testcase_config_service_stub()
            resp = stub.GetTestCaseTags(task_pb.GetTestCaseTagsRequest())
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'获取标签列表失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='获取标签列表失败',
        )

    def get_testcase_ref_params(self, tc_id, round_number):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_testcase_config_service_stub()
            resp = stub.GetTestCaseRefParams(task_pb.GetTestCaseRefParamsRequest(
                tc_id=str(tc_id),
                round_number=int(round_number),
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'获取参考参数失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='获取参考参数失败',
        )

    def fetch_case_ids(self, data):
        from shared.proto import task_service_pb2 as task_pb

        def _call():
            stub = get_testcase_config_service_stub()
            resp = stub.FetchCaseIds(task_pb.FetchCaseIdsRequest(
                data=json.dumps(data or {}, ensure_ascii=False, default=str),
            ))
            return self._resp(resp)

        return _grpc_call(
            _call,
            default_return=lambda e: {'success': False, 'message': f'查询用例ID失败: {e}', 'data': None, 'code': 500},
            error_msg_prefix='查询用例ID失败',
        )


# TestCase 配置 CRUD 模块级单例
testcase_config_service = _TestCaseConfigProxy()
