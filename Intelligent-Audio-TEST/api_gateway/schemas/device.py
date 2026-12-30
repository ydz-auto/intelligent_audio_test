from datetime import date
from typing import Any, Dict, List, Optional
from pydantic import Field, field_validator

from api_gateway.schemas.base import APIModel
from api_gateway.schemas.common import PaginatedData
from shared.models.common_enums import DeviceSystem


def _normalize_device_system(value):
    """system 写入归一：harmony 等别名 → 规范值；空/未知值 ValidationError → 400（INT-206）"""
    if value is None:
        return None
    return DeviceSystem.normalize(value).value


def _normalize_supported_algorithms(value):
    """supported_algorithms 写入校验：非空字符串数组，去首尾空白。

    服务端算法关联守卫（1b63be8a9 评审 P1）：显式携带空数组/空串一律拒绝；
    创建时缺失由 DeviceCommandService / device_service 服务入口拦截（返回 400）。
    """
    if value is None:
        return None
    if not isinstance(value, list):
        raise ValueError('supported_algorithms 必须为非空字符串数组：请选择有效算法')
    cleaned = []
    for raw in value:
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError('supported_algorithms 必须为非空字符串数组：请选择有效算法')
        cleaned.append(raw.strip())
    if not cleaned:
        raise ValueError('supported_algorithms 不能为空：请至少为设备关联一个算法')
    return cleaned


class DeviceListQuery(APIModel):
    page: int = Field(1)
    per_page: int = Field(10)
    keyword: Optional[str] = Field(None)
    status: Optional[str] = Field(None)
    device_type: Optional[str] = Field(None, alias='type')
    algorithm_type: Optional[str] = Field(None)
    lab_id: Optional[int] = Field(None)


class DeviceStatusQuery(APIModel):
    ids: Optional[List[int]] = Field(None)

    @field_validator('ids', mode='before')
    @classmethod
    def _split_comma_ids(cls, value):
        """query 形态兼容：ids=1,2（前端 CSV 轮询序列化）拆分为列表"""
        if isinstance(value, str):
            parts = [p.strip() for p in value.split(',') if p.strip()]
            return [int(p) for p in parts] if parts else None
        return value


class DeviceCreateSchema(APIModel):
    name: str = Field(..., validation_alias='deviceName')
    model: str = Field(...)
    type: str = Field(..., validation_alias='deviceType')
    system: str = Field(...)
    system_version: str = Field(...)
    app_name: str = Field(...)
    app_version: str = Field(...)
    description: Optional[str] = Field(None)
    location: Optional[str] = Field(None)
    max_audio_duration: Optional[int] = Field(None)
    needs_prompt_audio: Optional[bool] = Field(None)
    prompt_config: Optional[Dict[str, Any]] = Field(None)
    connection_type: Optional[str] = Field(None)
    keywords: Optional[str] = Field(None)
    serial_number: Optional[str] = Field(None)
    ip: Optional[str] = Field(None)
    status: Optional[str] = Field('offline')
    supported_algorithms: Optional[List[str]] = Field(None)
    # 实验室归属（写入侧此前缺失，只能靠迁移脚本挂 lab_id）
    lab_id: Optional[int] = Field(None, description='所属实验室ID')

    @field_validator('system', mode='before')
    @classmethod
    def _normalize_system(cls, value):
        return _normalize_device_system(value)

    @field_validator('supported_algorithms', mode='before')
    @classmethod
    def _validate_supported_algorithms(cls, value):
        return _normalize_supported_algorithms(value)


class DeviceUpdateSchema(APIModel):
    name: Optional[str] = Field(None)
    model: Optional[str] = Field(None)
    type: Optional[str] = Field(None)
    system: Optional[str] = Field(None)
    system_version: Optional[str] = Field(None)
    app_name: Optional[str] = Field(None)
    app_version: Optional[str] = Field(None)
    description: Optional[str] = Field(None)
    location: Optional[str] = Field(None)
    max_audio_duration: Optional[int] = Field(None)
    needs_prompt_audio: Optional[bool] = Field(None)
    prompt_config: Optional[Dict[str, Any]] = Field(None)
    connection_type: Optional[str] = Field(None)
    keywords: Optional[str] = Field(None)
    serial_number: Optional[str] = Field(None)
    ip: Optional[str] = Field(None)
    status: Optional[str] = Field(None)
    supported_algorithms: Optional[List[str]] = Field(None)
    # 实验室归属（写入侧此前缺失，只能靠迁移脚本挂 lab_id）
    lab_id: Optional[int] = Field(None, description='所属实验室ID')

    @field_validator('system', mode='before')
    @classmethod
    def _normalize_system(cls, value):
        return _normalize_device_system(value)

    @field_validator('supported_algorithms', mode='before')
    @classmethod
    def _validate_supported_algorithms(cls, value):
        return _normalize_supported_algorithms(value)


class DeviceItem(APIModel):
    id: int = Field(...)
    name: str = Field(...)
    model: Optional[str] = Field(None)
    description: Optional[str] = Field(None)
    type: Optional[str] = Field(None)
    system: Optional[str] = Field(None)
    system_version: Optional[str] = Field(None)
    app_name: Optional[str] = Field(None)
    app_version: Optional[str] = Field(None)
    location: Optional[str] = Field(None)
    max_audio_duration: Optional[int] = Field(None)
    needs_prompt_audio: Optional[bool] = Field(None)
    prompt_config: Optional[Dict[str, Any]] = Field(None)
    connection_type: Optional[str] = Field(None)
    keywords: Optional[str] = Field(None)
    serial_number: Optional[str] = Field(None)
    ip: Optional[str] = Field(None)
    status: Optional[str] = Field(None)
    last_online_at: Optional[str] = Field(None)
    created_at: Optional[str] = Field(None)
    updated_at: Optional[str] = Field(None)
    driver_name: Optional[str] = Field(None)
    supported_algorithms: Optional[List[str]] = Field(None)
    # 实验室扩展：所属实验室 + 占用状态（null=无占用；lab_name 由网关装饰）
    lab_id: Optional[int] = Field(None, description='所属实验室ID')
    lab_name: Optional[str] = Field(None, description='所属实验室名称（网关装饰）')
    occupied_status: Optional[str] = Field(None)
    occupied_task_id: Optional[int] = Field(None)


class DeviceListData(PaginatedData[DeviceItem]):
    pass


class DeviceStatusItem(APIModel):
    id: int = Field(...)
    name: str = Field(...)
    status: Optional[str] = Field(None)
    last_online_at: Optional[str] = Field(None)


class DeviceStatusListData(PaginatedData[DeviceStatusItem]):
    pass


class DeviceScanItem(APIModel):
    serial: str = Field(...)
    model: Optional[str] = Field(None)
    system: Optional[str] = Field(None)
    status: Optional[str] = Field(None)
    is_registered: Optional[bool] = Field(None)
    id: Optional[str] = Field(None)
    name: Optional[str] = Field(None)
    type: Optional[str] = Field(None)
    system_version: Optional[str] = Field(None)
    app_name: Optional[str] = Field(None)
    app_version: Optional[str] = Field(None)
    ip: Optional[str] = Field(None)


class DeviceTestData(APIModel):
    id: int = Field(...)
    status: str = Field(...)
    wakeup_command: Optional[str] = Field(None)


class DeviceHealthItem(APIModel):
    id: int = Field(...)
    name: str = Field(...)
    status: Optional[str] = Field(None)
    last_online_at: Optional[str] = Field(None)
    model: Optional[str] = Field(None)
    system: Optional[str] = Field(None)


class DeviceHealthCheckRequest(APIModel):
    device_ids: Optional[List[int]] = Field(None)


# ==================== INT-80 设备操作/批量 ====================

class DeviceControlRequest(APIModel):
    """设备操作请求（connect/disconnect/reboot/shutdown/install_app/uninstall_app）"""
    params: Optional[Dict[str, Any]] = Field(None)
    idempotency_key: Optional[str] = Field(None)


class DeviceBatchActionRequest(APIModel):
    """设备批量操作请求（动作白名单见 shared DeviceOperation）"""
    action: str = Field(...)
    device_ids: List[int] = Field(default_factory=list)
    params: Optional[Dict[str, Any]] = Field(None)
    idempotency_key: Optional[str] = Field(None)


class DeviceStatusHistoryQuery(APIModel):
    device_ids: Optional[List[int]] = Field(None)
    event_type: Optional[str] = Field(None)
    start_time: Optional[str] = Field(None)
    end_time: Optional[str] = Field(None)
    page: int = Field(1)
    per_page: int = Field(50)

    @field_validator('device_ids', mode='before')
    @classmethod
    def _split_comma_ids(cls, value):
        """query 形态兼容：device_ids=1,2（URLSearchParams 数组序列化）与 1&device_ids=2 均可"""
        if isinstance(value, str):
            parts = [p.strip() for p in value.split(',') if p.strip()]
            return [int(p) for p in parts] if parts else None
        return value


class DeviceMonitorStatsQuery(APIModel):
    """设备监控统计查询（INT-1578，历史监控 → 统计分析四图）。

    区间与粒度合法性（end >= start、跨度 ≤ 90 天、granularity 仅 day）在
    DeviceQueryService 侧按契约返回 400；本模型负责类型与 CSV 形态归一。
    """
    device_ids: Optional[List[int]] = Field(None)
    lab_id: Optional[int] = Field(None)
    start_date: date = Field(...)
    end_date: date = Field(...)
    granularity: str = Field('day')

    @field_validator('device_ids', mode='before')
    @classmethod
    def _split_comma_ids(cls, value):
        """query 形态：device_ids=1,2,3 拆分；也允许重复参数组成的列表"""
        if isinstance(value, str):
            parts = [p.strip() for p in value.split(',') if p.strip()]
            return [int(p) for p in parts] if parts else None
        return value


# ==================== INT-80 设备分组 ====================

class DeviceGroupListQuery(APIModel):
    page: int = Field(1)
    per_page: int = Field(100)
    keyword: Optional[str] = Field(None)
    group_type: Optional[str] = Field(None)


class DeviceGroupCreateSchema(APIModel):
    name: str = Field(...)
    parent_id: Optional[str] = Field(None)
    description: Optional[str] = Field(None)
    group_type: Optional[str] = Field('test')
    device_ids: Optional[List[int]] = Field(None)


class DeviceGroupUpdateSchema(APIModel):
    name: Optional[str] = Field(None)
    parent_id: Optional[str] = Field(None)
    description: Optional[str] = Field(None)
    group_type: Optional[str] = Field(None)


class DeviceGroupMoveSchema(APIModel):
    """移动分组请求体（INT-832）：parent_id 为空串/null 表示移到根"""
    parent_id: Optional[str] = Field(None)


class DeviceGroupMembersRequest(APIModel):
    device_ids: List[int] = Field(...)


class DeviceGroupDeleteQuery(APIModel):
    cascade: bool = Field(False)


# ==================== INT-80 监控告警 ====================

class AlarmRuleListQuery(APIModel):
    page: int = Field(1)
    per_page: int = Field(50)
    metric_type: Optional[str] = Field(None)
    enabled: Optional[bool] = Field(None)


class AlarmRuleCreateSchema(APIModel):
    name: str = Field(...)
    metric_type: str = Field(...)
    threshold_value: float = Field(...)
    severity: Optional[str] = Field('warning')
    notify_email: Optional[bool] = Field(True)
    enabled: Optional[bool] = Field(True)


class AlarmRuleUpdateSchema(APIModel):
    name: Optional[str] = Field(None)
    metric_type: Optional[str] = Field(None)
    threshold_value: Optional[float] = Field(None)
    severity: Optional[str] = Field(None)
    notify_email: Optional[bool] = Field(None)
    enabled: Optional[bool] = Field(None)


class AlarmListQuery(APIModel):
    page: int = Field(1)
    per_page: int = Field(50)
    status: Optional[str] = Field(None)
    severity: Optional[str] = Field(None)
    device_id: Optional[int] = Field(None)


class AlarmAcknowledgeRequest(APIModel):
    acknowledged_by: Optional[str] = Field(None)


# ==================== INT-2578 设备 UI 探索 ====================

class DeviceUiScreenshotRequest(APIModel):
    """截图请求：``label`` 仅写日志 / 便于回放定位，不参与对象键。"""
    label: Optional[str] = Field(None, max_length=64)


class DeviceUiActionRequest(APIModel):
    """动作请求：``action_type`` 取 UiActionType 七枚举（网关先校验）。

    ``node`` 为定位键 ``{resource_id, key, text, bounds, ...}``；
    ``params`` 为动作参数（SWIPE direction+duration / INPUT_TEXT text / WAIT seconds）。
    """
    action_type: str = Field(...)
    node: Optional[Dict[str, Any]] = Field(default_factory=dict)
    params: Optional[Dict[str, Any]] = Field(default_factory=dict)
