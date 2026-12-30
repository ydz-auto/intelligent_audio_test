# -*- coding: utf-8 -*-
"""device_service 防腐层仓储 — gRPC ACL 适配层。

封装 task_service 对 device_service 的跨域 gRPC 调用，
消除 infrastructure/persistence / read_models 层对
shared.clients.grpc_clients 的直接依赖。

相关 stub：
- shared.clients.grpc_clients.get_device_config_service_stub

proto：shared/proto/device_service_pb2
"""
import json
import logging
from typing import Dict, List, Optional

from shared.utils.grpc_json import loads as _loads

_logger = logging.getLogger(__name__)


class DeviceAclRepository:
    """device_service 防腐层仓储（gRPC ACL 适配层）。"""

    def get_device_statuses(self, device_ids: List[int]) -> List[dict]:
        """批量查询设备状态。

        Perf：`GetDeviceStatuses` 底层只是 `devices` 表窄字段查询，task 列表每次
        请求跨服务 RPC 一次（实测 9~150ms，且占用 device_service 线程池）。所有
        服务共用同一 Postgres 库，改共享库只读投影一次 IN 查询（口径同源实现：
        `deleted = FALSE`），返回 [{'id', 'name', 'status', 'last_online_at'}, ...]；
        失败返回空列表（与旧实现降级口径一致）。
        """
        if not device_ids:
            return []
        int_ids = []
        for raw in device_ids:
            try:
                int_ids.append(int(raw))
            except (TypeError, ValueError):
                continue
        if not int_ids:
            return []
        from shared.models.database import get_db_session
        from task_service.infrastructure.acl._read_projection import fetch_rows
        rows = fetch_rows(
            get_db_session(),
            'SELECT id, name, status, last_online_at FROM devices '
            'WHERE id IN :ids AND deleted = FALSE',
            int_ids,
        )
        return [
            {
                'id': int(r[0]),
                'name': r[1],
                'status': r[2],
                'last_online_at': (
                    r[3].isoformat() if r[3] is not None else None),
            }
            for r in rows
        ]

    def get_device(self, device_id: int) -> dict:
        """查询单个设备详情（含 serial_number）。

        封装 device_service.DeviceConfigService.GetDevice RPC；
        失败返回空 dict。供物理设备互斥按 SN 加锁等需要设备身份的调用方使用。
        """
        if not device_id:
            return {}
        from shared.clients.grpc_clients import get_device_config_service_stub
        from shared.proto import device_service_pb2 as e2e_pb
        try:
            stub = get_device_config_service_stub()
            resp = stub.GetDevice(e2e_pb.GetDeviceRequest(device_id=int(device_id)))
            if not resp.success:
                _logger.warning("GetDevice gRPC 失败: device_id=%s, %s", device_id, resp.message)
                return {}
            payload = _loads(resp.data, {}) or {}
            return payload if isinstance(payload, dict) else {}
        except Exception as e:
            _logger.warning("GetDevice gRPC 异常: device_id=%s, %s", device_id, e)
            return {}

    def list_devices(self, page: int = 1, per_page: int = 1) -> dict:
        """查询设备列表（分页）。

        封装 device_service.DeviceConfigService.ListDevices RPC，
        返回 {'total': N, 'items': [...]}；失败返回空 dict。
        """
        from shared.clients.grpc_clients import get_device_config_service_stub
        from shared.proto import device_service_pb2 as e2e_pb
        try:
            stub = get_device_config_service_stub()
            resp = stub.ListDevices(e2e_pb.ListDevicesRequest(
                page=page, per_page=per_page,
            ))
            if not resp.success:
                return {}
            return _loads(resp.data, {}) or {}
        except Exception as e:
            _logger.warning("ListDevices gRPC 异常: %s", e)
            return {}

    def get_device_config_stub(self):
        """获取 DeviceConfigService gRPC stub。

        封装 shared.clients.grpc_clients.get_device_config_service_stub，
        供需要直接调用 stub 的场景使用。
        """
        from shared.clients.grpc_clients import get_device_config_service_stub
        return get_device_config_service_stub()


# 模块级单例
device_acl_repository = DeviceAclRepository()
