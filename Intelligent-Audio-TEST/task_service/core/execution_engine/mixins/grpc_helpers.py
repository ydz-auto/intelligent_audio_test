# gRPC 调用封装：把对 e2e_test_service 的直接 import 调用替换为 gRPC stub 调用
# 注意：stub 获取函数采用方法内延迟 import，避免模块顶层 import 导致循环依赖。

import logging

logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────────────────────────
#  gRPC 调用封装：把对 e2e_test_service 的直接 import 调用替换为 gRPC stub 调用
# ──────────────────────────────────────────────────────────────────

def _stop_task_audio_via_grpc(task_id):
    """通过 gRPC AudioService 停止任务音频（原 audio_service.stop_task_audio）"""
    import json as _json
    from shared.proto import audio_service_pb2
    # 延迟 import 避免循环依赖
    from shared.clients.grpc_clients import get_audio_service_stub
    try:
        stub = get_audio_service_stub()
        stub.StopAudio(audio_service_pb2.StopAudioRequest(task_id=str(task_id)))
    except Exception:
        logger.debug("gRPC 停止任务音频失败 task_id=%s", task_id, exc_info=True)


def _cleanup_devices_via_grpc(task_id):
    """通过 gRPC DeviceService 清理任务设备（原 device_driver_factory.cleanup_devices）"""
    import json as _json
    from shared.proto import device_service_pb2
    # 延迟 import 避免 circular dependency
    from shared.clients.grpc_clients import get_device_service_stub
    try:
        stub = get_device_service_stub()
        stub.DestroyDriver(device_service_pb2.DestroyDriverRequest(
            task_id=str(task_id),
            driver_id='',
        ))
    except Exception:
        logger.debug("gRPC 清理任务设备失败 task_id=%s", task_id, exc_info=True)


def _unregister_task_events_via_grpc(task_id):
    """通过 gRPC DeviceService 注销任务事件（原 unregister_task_events）"""
    import json as _json
    from shared.proto import device_service_pb2
    # 延迟 import 避免 circular dependency
    from shared.clients.grpc_clients import get_device_service_stub
    try:
        stub = get_device_service_stub()
        stub.UnregisterTaskEvents(device_service_pb2.UnregisterTaskEventsRequest(
            task_id=str(task_id)
        ))
    except Exception:
        logger.debug("gRPC 注销任务事件失败 task_id=%s", task_id, exc_info=True)


def _get_task_events_via_grpc(task_id):
    """通过 gRPC DeviceService 获取任务事件（原 get_task_events）

    返回 None 表示未注册事件（用于 resume 时判断是否需要重新注册）
    """
    import json as _json
    from shared.proto import device_service_pb2
    # 延迟 import 避免 circular dependency
    from shared.clients.grpc_clients import get_device_service_stub
    try:
        stub = get_device_service_stub()
        resp = stub.GetTaskEvents(device_service_pb2.GetTaskEventsRequest(
            task_id=str(task_id), max_events=1
        ))
        if not resp.success or not resp.data:
            return None
        return _json.loads(resp.data)
    except Exception:
        return None


def _register_task_events_via_grpc(task_id, stop_event, pause_event):
    """通过 gRPC DeviceService 注册/同步任务事件

    e2e_test_service 端首次调用创建本地 Event，后续调用根据传入的
    stop_event_set/pause_event_set 同步其本地 Event 状态，实现跨进程事件通知。
    """
    import json as _json
    from shared.proto import device_service_pb2
    # 延迟 import 避免 circular dependency
    from shared.clients.grpc_clients import get_device_service_stub
    try:
        stub = get_device_service_stub()
        callback_config = {
            'stop_event_set': stop_event.is_set() if stop_event else False,
            'pause_event_set': pause_event.is_set() if pause_event else True,
        }
        stub.RegisterTaskEvents(device_service_pb2.RegisterTaskEventsRequest(
            task_id=str(task_id),
            callback_config=_json.dumps(callback_config)
        ))
    except Exception:
        logger.debug("gRPC 注册任务事件失败 task_id=%s", task_id, exc_info=True)


def _execute_e2e_case_via_grpc(task_id, tc_rel_id, device_id=None, device_ids=None,
                               test_case_id=None):
    """通过 gRPC 调用 e2e_test_service 的 ExecutionService.StartE2ETask

    原 `self.e2e_executor.execute_e2e_case(task_id, tc_rel_id)` 已替换为跨服务
    gRPC 调用，E2E 业务逻辑已下沉到 e2e_test_service 进程。

    device_id：当前派发的物理路由行绑定的被测设备（task_case_relations.device_id）。
    E2E 用例按物理设备行逐行执行，执行器只准备/驱动该设备——同机多 App 的
    多条设备记录各跑各的，串行/并行语义才能落到真实设备上。

    device_ids：组执行（同实验室、同用例、不同 SN 的多台设备）——非空时优先，
    执行器一次驱动组内全部设备、每轮音频只播一次，结果按设备分别落库。
    """
    import json as _json
    from shared.proto import e2e_test_service_pb2
    # 延迟 import 避免 circular dependency
    from shared.clients.grpc_clients import get_e2e_execution_service_stub
    from shared.infrastructure.config import BaseConfig
    try:
        stub = get_e2e_execution_service_stub()
        normalized_device_ids = [int(item) for item in (device_ids or []) if item]
        # 显式放宽 deadline（INT-54 P1-1）：StartE2ETask 在 e2e_test_service
        # 处理器内同步执行整个多轮 E2E 用例（设备准备/播放/采集/评估），
        # 总时长结构性可超默认 60s deadline；不放宽则合法慢用例被误杀标 FAILED。
        resp = stub.StartE2ETask(
            e2e_test_service_pb2.StartE2ETaskRequest(
                task_id=str(task_id),
                tc_rel_id=str(tc_rel_id),
                e2e_config='',
                device_id=int(device_id) if device_id else 0,
                device_ids=normalized_device_ids,
            ),
            timeout=BaseConfig.GRPC_E2E_SYNC_TIMEOUT_SECONDS,
        )
        if not resp.success:
            return False
        return True
    except Exception as e:
        import logging as _logging
        _logging.getLogger('task_service').exception(
            f"[_execute_e2e_case_via_grpc] gRPC调用StartE2ETask异常: task_id={task_id}, tc_rel_id={tc_rel_id}, error={e}"
        )
        # 派发失败必须留下用例级业务日志：用例详情「执行日志」按 task_id+test_case_id
        # 过滤，这里不写则失败原因只剩应用日志，面板显示「暂无日志信息」。
        try:
            from shared.utils.log_handler import log_and_emit
            log_and_emit(
                level='ERROR',
                module='E2EDispatch',
                content=(f"调用 e2e_test_service 执行用例失败（服务不可达/超时/异常）: "
                         f"tc_rel_id={tc_rel_id}, device_id={device_id}, error={e}"),
                category='execution',
                source='task_service',
                task_id=str(task_id),
                device_id=device_id,
                test_case_id=test_case_id,
            )
        except Exception:
            _logging.getLogger('task_service').debug(
                "写用例级派发失败日志失败 task_id=%s tc_rel_id=%s", task_id, tc_rel_id,
                exc_info=True)
        return False
