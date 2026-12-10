# -*- coding: utf-8 -*-
"""分析上下文取数（跨服务只读 ACL，gRPC）。

只做「取到/取不到」的事实返回；异常统一抛 ContextError，由编排层决定
降级为 data_incomplete 还是失败。不直连其它服务的数据库。
"""
import json
import logging
import threading
import time
from typing import Any, Dict, Iterable, List, Optional

from analysis_service.config.config import Config

logger = logging.getLogger(__name__)

_TASK_META_TTL_SECONDS = 60.0


class ContextError(RuntimeError):
    """取数失败（任务不存在 / gRPC 异常）。"""


def _loads(raw: str, default: Any) -> Any:
    try:
        return json.loads(raw) if raw else default
    except (TypeError, ValueError):
        logger.warning('gRPC 返回不是合法 JSON，已按空值处理')
        return default


class TaskContextSource:
    """任务/结果/维度/日志的只读取数器（task_service + evaluation_service）。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._task_cache: Dict[int, tuple] = {}

    # ------------------------------------------------------------ task

    def get_task(self, task_id: int, use_cache: bool = True) -> Dict[str, Any]:
        task_id = int(task_id)
        if use_cache:
            with self._lock:
                cached = self._task_cache.get(task_id)
                if cached and time.monotonic() - cached[0] < _TASK_META_TTL_SECONDS:
                    return cached[1]
        from shared.clients.grpc_clients import get_task_data_service_stub
        from shared.proto import task_service_pb2 as task_pb

        stub = get_task_data_service_stub()
        try:
            resp = stub.GetTaskById(task_pb.GetTaskByIdRequest(task_id=task_id))
        except Exception as exc:  # noqa: BLE001
            raise ContextError(f'读取任务 {task_id} 失败：{exc}') from exc
        if not resp.success:
            raise ContextError(resp.message or f'任务 {task_id} 不存在')
        task = _loads(resp.data, {}) or {}
        with self._lock:
            self._task_cache[task_id] = (time.monotonic(), task)
        return task

    def get_task_cases(self, task_id: int,
                       case_ids: Optional[Iterable[str]] = None
                       ) -> List[Dict[str, Any]]:
        from shared.clients.grpc_clients import get_task_data_service_stub
        from shared.proto import task_service_pb2 as task_pb

        stub = get_task_data_service_stub()
        request = task_pb.GetTaskCaseByIdsRequest(
            task_id=int(task_id),
            case_ids=[str(c) for c in (case_ids or [])],
        )
        try:
            resp = stub.GetTaskCaseByIds(request)
        except Exception as exc:  # noqa: BLE001
            raise ContextError(f'读取任务用例失败：{exc}') from exc
        if not resp.success:
            raise ContextError(resp.message or '读取任务用例失败')
        return _loads(resp.data, []) or []

    # ------------------------------------------------------------ results

    def get_case_results(self, task_id: int, case_id: str) -> Dict[str, Any]:
        """返回 {case_name, results[]}；用例不存在时抛 ContextError。"""
        from shared.clients.grpc_clients import get_task_config_service_stub
        from shared.proto import task_service_pb2 as task_pb

        stub = get_task_config_service_stub()
        try:
            resp = stub.GetCaseResults(task_pb.GetCaseResultsRequest(
                task_id=int(task_id), case_id=str(case_id)))
        except Exception as exc:  # noqa: BLE001
            raise ContextError(f'读取用例结果失败：{exc}') from exc
        if not resp.success:
            raise ContextError(resp.message or '读取用例结果失败')
        data = _loads(resp.data, {}) or {}
        if not isinstance(data, dict):
            return {'case_name': '', 'results': data if isinstance(data, list) else []}
        return {'case_name': data.get('case_name') or '',
                'results': data.get('results') or []}

    def get_task_results(self, task_id: int) -> List[Dict[str, Any]]:
        from shared.clients.grpc_clients import get_task_data_service_stub
        from shared.proto import task_service_pb2 as task_pb

        stub = get_task_data_service_stub()
        try:
            resp = stub.GetTestResultsByTaskAndCase(
                task_pb.GetTestResultsByTaskAndCaseRequest(task_id=int(task_id)))
        except Exception as exc:  # noqa: BLE001
            raise ContextError(f'读取任务结果失败：{exc}') from exc
        if not resp.success:
            raise ContextError(resp.message or '读取任务结果失败')
        items = _loads(resp.data, []) or []
        return [item for item in items
                if isinstance(item, dict)
                and not item.get('excluded') and not item.get('deleted')]

    # ------------------------------------------------------------ evaluation

    def get_dimensions(self, result_ids: Iterable[int],
                       include_body: bool = False) -> Dict[int, List[Dict[str, Any]]]:
        ids = [int(rid) for rid in result_ids if int(rid or 0) > 0]
        if not ids:
            return {}
        from shared.clients.grpc_clients import get_evaluation_data_service_stub
        from shared.proto import evaluation_service_pb2 as eval_pb

        stub = get_evaluation_data_service_stub()
        try:
            resp = stub.GetDimensionResultsByResultIds(
                eval_pb.GetDimensionResultsByResultIdsRequest(
                    result_ids=json.dumps(ids, ensure_ascii=False),
                    include_body=bool(include_body),
                ))
        except Exception as exc:  # noqa: BLE001
            raise ContextError(f'读取维度评估结果失败：{exc}') from exc
        if not resp.success:
            raise ContextError(resp.message or '读取维度评估结果失败')
        data = _loads(resp.data, {}) or {}
        items = data.get('items', []) if isinstance(data, dict) else []
        grouped: Dict[int, List[Dict[str, Any]]] = {}
        for item in items:
            if not isinstance(item, dict):
                continue
            rid = item.get('test_result_id') or item.get('result_id')
            if rid is None:
                continue
            grouped.setdefault(int(rid), []).append(item)
        return grouped

    # ------------------------------------------------------------ logs

    def get_case_logs(self, task_id: int, case_id: str,
                      device_id: int = 0, api_id: int = 0) -> Dict[str, Any]:
        """按用例（可选设备/API）取样本日志。

        优先 DB 行；DB 为空时回退业务日志文件（logs/business/...，与日志查询
        页面同源）。返回 ``{'items': [...], 'source': 'db'|'file'|'none'}``，
        调用方据此在提示词里如实标注日志来源，避免把「DB 无行」写成「没有日志」。
        """
        db_items = self._query_db_logs(task_id, case_id, device_id, api_id,
                                       level=Config.LOG_LEVELS)
        if db_items:
            return {'items': db_items, 'source': 'db'}
        # 告警级没有行时取全部级别（业务日志文件常以 info 为主）
        db_items = self._query_db_logs(task_id, case_id, device_id, api_id,
                                       level='')
        if db_items:
            return {'items': db_items, 'source': 'db'}
        file_items = self._read_file_logs(task_id, case_id, device_id, api_id)
        if file_items:
            return {'items': file_items, 'source': 'file'}
        return {'items': [], 'source': 'none'}

    def _query_db_logs(self, task_id: int, case_id: str,
                       device_id: int, api_id: int, level: str) -> List[Dict[str, Any]]:
        from shared.clients.grpc_clients import get_task_data_service_stub
        from shared.proto import task_service_pb2 as task_pb

        stub = get_task_data_service_stub()
        request = task_pb.ListLogsRequest(
            task_id=int(task_id),
            test_case_id=str(case_id or ''),
            device_id=int(device_id or 0),
            api_id=int(api_id or 0),
            level=level,
            page=1,
            per_page=int(Config.LOG_MAX_ROWS),
        )
        try:
            resp = stub.ListLogs(request)
        except Exception as exc:  # noqa: BLE001
            logger.warning('读取用例日志失败 task=%s case=%s: %s',
                           task_id, case_id, exc)
            return []
        if not resp.success:
            logger.warning('读取用例日志失败 task=%s case=%s: %s',
                           task_id, case_id, resp.message)
            return []
        data = _loads(resp.data, {}) or {}
        items = data.get('items', []) if isinstance(data, dict) else []
        return [item for item in items if isinstance(item, dict)]

    def _read_file_logs(self, task_id: int, case_id: str,
                        device_id: int, api_id: int) -> List[Dict[str, Any]]:
        """业务日志文件兜底（与日志查询页同源的 JSON Lines）。"""
        try:
            from shared.logging.business_reader import BusinessLogReader

            reader = BusinessLogReader()
            return reader.read_entries(
                task_id=int(task_id), test_case_id=str(case_id or ''),
                device_id=int(device_id or 0) or None,
                api_id=int(api_id or 0) or None,
                level=Config.LOG_LEVELS,
            )[:int(Config.LOG_MAX_ROWS)] or reader.read_entries(
                task_id=int(task_id), test_case_id=str(case_id or ''),
                device_id=int(device_id or 0) or None,
                api_id=int(api_id or 0) or None,
            )[:int(Config.LOG_MAX_ROWS)]
        except Exception as exc:  # noqa: BLE001 - 文件日志读取失败不阻断分析
            logger.warning('读取业务日志文件失败 task=%s case=%s: %s',
                           task_id, case_id, exc)
            return []


task_context_source = TaskContextSource()
