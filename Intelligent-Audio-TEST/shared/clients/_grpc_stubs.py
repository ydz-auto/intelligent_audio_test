# -*- coding: utf-8 -*-
"""各服务 gRPC stub 工厂函数（从 grpc_clients.py 拆分，P4-4）。

按服务分组的 stub 懒加载工厂，全部基于 _grpc_channels 中的共享 channel。
"""
import logging
import time
from functools import lru_cache

from shared.clients._grpc_channels import (
    AUDIO_AGENT_GRPC_ADDR,
    _get_e2e_channel,
    _get_audio_channel,
    _get_audio_agent_channel,
    _get_device_channel,
    _get_task_channel,
    _get_api_test_channel,
    _get_evaluation_channel,
    _get_algorithm_channel,
    _get_report_channel,
    _get_auth_channel,
)

logger = logging.getLogger(__name__)


# ==================== e2e_test_service stubs ====================

@lru_cache(maxsize=1)
def get_e2e_execution_service_stub():
    """ExecutionService stub（e2e_test_service）：启动/停止 E2E 任务、获取状态"""
    from shared.proto import e2e_test_service_pb2_grpc
    return e2e_test_service_pb2_grpc.ExecutionServiceStub(_get_e2e_channel())


# ==================== audio_service stubs ====================
#
# 两个 channel 的职责边界（audio 拆分）：
# - 数据面 AUDIO_SERVICE_*（服务器容器 AUDIO_ROLE=server）：音频库 CRUD/元数据/历史查询。
# - 硬件面 AUDIO_AGENT_*（执行机宿主 AUDIO_ROLE=agent）：真声卡播放/停止/试听。

_AUDIO_AGENT_ADDR_TTL_SECONDS = 10.0
_audio_agent_addr_cache = {}  # lab_name -> (expire_monotonic, addr)

# 以下地址说明配置本身就是「执行机可达地址」，应直连静态地址：
# - 回环地址：当前进程就跑在执行机上；
# - Docker 宿主别名：容器内可通过该别名访问宿主端口映射（方案乙网关就是这种配置）。
# 注册表里的广播地址（如 10.0.0.9）只对云端/远端可达，本机容器用别名更可靠。
_LOCAL_AGENT_HOSTS = ('127.0.0.1', 'localhost', '::1', '[::1]')
_DOCKER_HOST_ALIASES = ('host.docker.internal', 'gateway.docker.internal', 'host.containers.internal')
_DIRECT_AGENT_HOSTS = _LOCAL_AGENT_HOSTS + _DOCKER_HOST_ALIASES


def _is_local_agent_addr(addr: str) -> bool:
    return addr.rsplit(':', 1)[0].strip('[]') in _DIRECT_AGENT_HOSTS


def _pick_fresh_instance(registry, service_name: str, lab_name: str = None):
    """按心跳挑选存活实例。

    注册表不主动清理已下线实例（僵尸条目会一直留在 set 里），
    这里必须过滤心跳超过 TTL 的条目，否则会连到已释放的端口。
    """
    instances = registry.discover(service_name, lab_name=lab_name)
    now = time.time()
    for inst in instances:
        try:
            if now - float(inst.get('last_heartbeat') or 0) <= registry.ttl:
                return inst
        except (TypeError, ValueError):
            continue
    return None


def resolve_audio_agent_addr(lab_name: str = None) -> str:
    """解析执行机 audio_agent 地址（多 lab 路由）。

    当前进程已能直达 agent（AUDIO_AGENT_HOST 为回环地址或 Docker 宿主别名
    host.docker.internal 等）时直接用静态地址，避免命中注册表里给云端/远端
    用的广播地址（如 10.0.0.9）导致本机不可达；否则优先 Redis 注册表中心跳
    未过期的 `audio_agent` 实例（按 lab_name 过滤），未命中回退
    AUDIO_AGENT_HOST:AUDIO_AGENT_GRPC_PORT。结果按 lab 短缓存 10s（§7.5）。
    """
    key = lab_name or ''
    now = time.monotonic()
    cached = _audio_agent_addr_cache.get(key)
    if cached and cached[0] > now:
        return cached[1]

    addr = AUDIO_AGENT_GRPC_ADDR
    if not _is_local_agent_addr(addr):
        try:
            from shared.utils.service_registry import RedisServiceRegistry
            registry = RedisServiceRegistry()
            inst = (_pick_fresh_instance(registry, 'audio_agent', lab_name) if lab_name else None) \
                or _pick_fresh_instance(registry, 'audio_agent')
            if inst and inst.get('host') and inst.get('grpc_port'):
                addr = f"{inst['host']}:{inst['grpc_port']}"
        except Exception:
            logger.debug("audio_agent 注册表解析失败，回退静态地址", exc_info=True)

    _audio_agent_addr_cache[key] = (now + _AUDIO_AGENT_ADDR_TTL_SECONDS, addr)
    return addr


def get_audio_service_stub(lab_name: str = None):
    """AudioService stub（硬件面）：播放/停止音频、播放状态、SPL 测量、物理设备

    每次按 lab 解析地址（10s 缓存），channel 按地址复用；stub 本身很轻，不做缓存。
    """
    from shared.proto import audio_service_pb2_grpc
    return audio_service_pb2_grpc.AudioServiceStub(
        _get_audio_agent_channel(resolve_audio_agent_addr(lab_name)))


def get_playback_service_stub(lab_name: str = None):
    """PlaybackService stub（硬件面）：开始/停止播放编排"""
    from shared.proto import audio_service_pb2_grpc
    return audio_service_pb2_grpc.PlaybackServiceStub(
        _get_audio_agent_channel(resolve_audio_agent_addr(lab_name)))


@lru_cache(maxsize=1)
def get_audio_config_service_stub():
    """AudioConfigService stub（数据面）：音频 CRUD/列表/详情/上传/导入/转换/历史查询

    注意：PreviewAudio/StopPreviewAudio 自 audio 拆分后只在执行机 audio_agent 上实现，
    请改用 get_audio_agent_config_stub()。
    """
    from shared.proto import audio_service_pb2_grpc
    return audio_service_pb2_grpc.AudioConfigServiceStub(_get_audio_channel())


def get_audio_agent_config_stub(lab_name: str = None):
    """AudioConfigService stub（硬件面，仅试听）：PreviewAudio / StopPreviewAudio"""
    from shared.proto import audio_service_pb2_grpc
    return audio_service_pb2_grpc.AudioConfigServiceStub(
        _get_audio_agent_channel(resolve_audio_agent_addr(lab_name)))


# ==================== device_service stubs ====================

@lru_cache(maxsize=1)
def get_device_service_stub():
    """DeviceService stub：创建/销毁设备驱动、注册/注销/获取任务事件、驱动扫描/解锁/模式控制"""
    from shared.proto import device_service_pb2_grpc
    return device_service_pb2_grpc.DeviceServiceStub(_get_device_channel())


@lru_cache(maxsize=1)
def get_device_result_service_stub():
    """DeviceResultService stub：采集/重新提取设备结果"""
    from shared.proto import device_service_pb2_grpc
    return device_service_pb2_grpc.DeviceResultServiceStub(_get_device_channel())


@lru_cache(maxsize=1)
def get_env_device_service_stub():
    """EnvDeviceService stub：控制环境设备（导轨旋转等）"""
    from shared.proto import device_service_pb2_grpc
    return device_service_pb2_grpc.EnvDeviceServiceStub(_get_device_channel())


@lru_cache(maxsize=1)
def get_device_config_service_stub():
    """DeviceConfigService stub：设备 CRUD（创建/更新/删除/列表/详情/状态/扫描/测试/驱动关键字/健康检查/可用序列号）"""
    from shared.proto import device_service_pb2_grpc
    return device_service_pb2_grpc.DeviceConfigServiceStub(_get_device_channel())


@lru_cache(maxsize=1)
def get_playback_config_service_stub():
    """PlaybackConfigService stub：播放设备 CRUD（创建/更新/删除/列表/详情/扫描/状态/关联SPL/测试/停止）"""
    from shared.proto import device_service_pb2_grpc
    return device_service_pb2_grpc.PlaybackConfigServiceStub(_get_device_channel())


@lru_cache(maxsize=1)
def get_spl_config_service_stub():
    """SPLConfigService stub：SPL 映射 CRUD（创建/更新/删除/列表/详情/历史/校准数据/统计/按设备/校准/播放测试音/停止测试音）"""
    from shared.proto import device_service_pb2_grpc
    return device_service_pb2_grpc.SPLConfigServiceStub(_get_device_channel())


@lru_cache(maxsize=1)
def get_laboratory_config_service_stub():
    """LaboratoryConfigService stub（INT-655）：实验室 CRUD（创建/更新/删除/列表/详情/资源统计）"""
    from shared.proto import device_service_pb2_grpc
    return device_service_pb2_grpc.LaboratoryConfigServiceStub(_get_device_channel())


@lru_cache(maxsize=1)
def get_device_ui_service_stub():
    """DeviceUiService stub（INT-2577）：设备 UI 探索三 RPC

    RPC（与 device_service/interfaces/grpc/device_ui_servicers.DeviceUiServiceServicer 对齐）：
    DumpUiTree / PerformUiAction / CaptureUiScreenshot
    """
    from shared.proto import device_service_pb2_grpc
    return device_service_pb2_grpc.DeviceUiServiceStub(_get_device_channel())


# ==================== task_service stubs ====================

@lru_cache(maxsize=1)
def get_execution_service_stub():
    """ExecutionService stub：创建/启动/停止/暂停/恢复任务、获取引擎信息、通知进度/用例完成"""
    from shared.proto import task_service_pb2_grpc
    return task_service_pb2_grpc.ExecutionServiceStub(_get_task_channel())


@lru_cache(maxsize=1)
def get_task_config_service_stub():
    """TaskConfigService stub：任务 CRUD（创建/更新/删除/列表/详情/进度/统计/用例详情/用例结果/启动/重试/控制/停止/重新提取/批量操作/合并）"""
    from shared.proto import task_service_pb2_grpc
    return task_service_pb2_grpc.TaskConfigServiceStub(_get_task_channel())


@lru_cache(maxsize=1)
def get_data_transfer_service_stub():
    """DataTransferService stub：任务数据导入导出（导出/预检/执行导入/批次回滚，INT-25）"""
    from shared.proto import task_service_pb2_grpc
    return task_service_pb2_grpc.DataTransferServiceStub(_get_task_channel())


@lru_cache(maxsize=1)
def get_published_task_config_service_stub():
    """PublishedTaskConfigService stub：已发布任务 CRUD（发布/列表/详情/执行/新版本/归档/重命名）"""
    from shared.proto import task_service_pb2_grpc
    return task_service_pb2_grpc.PublishedTaskConfigServiceStub(_get_task_channel())


@lru_cache(maxsize=1)
def get_testcase_config_service_stub():
    """TestCaseConfigService stub：测试用例 CRUD（创建/更新/删除/复制/批量操作/更新参考参数/列表/详情/统计/标签/参考参数）"""
    from shared.proto import task_service_pb2_grpc
    return task_service_pb2_grpc.TestCaseConfigServiceStub(_get_task_channel())


@lru_cache(maxsize=1)
def get_tag_config_service_stub():
    """TagConfigService stub：标签及标签分类 CRUD（创建/更新/删除/批量更新分类/列表/详情/按分类查询）"""
    from shared.proto import task_service_pb2_grpc
    return task_service_pb2_grpc.TagConfigServiceStub(_get_task_channel())


@lru_cache(maxsize=1)
def get_algorithm_config_service_stub():
    """AlgorithmConfigService stub：算法定义/分组/参数/用例参数/参考参数/映射/维度关联 CRUD + 批量操作"""
    from shared.proto import task_service_pb2_grpc
    return task_service_pb2_grpc.AlgorithmConfigServiceStub(_get_task_channel())


@lru_cache(maxsize=1)
def get_task_data_service_stub():
    """TaskDataService stub（P1.5 新增）：跨服务数据查询

    供 evaluation_service / api_test_service / e2e_test_service 跨服务读 task_service 数据：
    - GetTestResultById / GetTaskCaseByIds / GetTaskById / GetTaskDevices / GetTaskApis
    - SubmitResult / UpdateTaskCaseStatus
    - GetTaskStats / GetTestCaseStats（聚合统计 count/group_by，供 stats_cache / home_service 用）
    """
    from shared.proto import task_service_pb2_grpc
    return task_service_pb2_grpc.TaskDataServiceStub(_get_task_channel())


@lru_cache(maxsize=1)
def get_cherry_pick_service_stub():
    """CherryPickService stub（INT-339）：挑选合并（购物车/挑选集/候选查询/下单三出口/溯源）"""
    from shared.proto import task_service_pb2_grpc
    return task_service_pb2_grpc.CherryPickServiceStub(_get_task_channel())


@lru_cache(maxsize=1)
def get_review_service_stub():
    """ReviewService stub（INT-340）：测试结果人工复核（提交/计数/历史）"""
    from shared.proto import task_service_pb2_grpc
    return task_service_pb2_grpc.ReviewServiceStub(_get_task_channel())


@lru_cache(maxsize=1)
def get_evaluation_strategy_service_stub():
    """EvaluationStrategyService stub（INT-590）：评估策略 CRUD（创建/更新/删除/列表/详情）

    策略实体归 task_service（用例域）：整体评估维度+全局背景噪声抽为可复用策略，
    列表含 referenced_case_count（列表展示 + 删保护同源）。
    """
    from shared.proto import task_service_pb2_grpc
    return task_service_pb2_grpc.EvaluationStrategyServiceStub(_get_task_channel())


@lru_cache(maxsize=1)
def get_evaluation_service_stub():
    """EvaluationService stub：评估单个用例（EvaluateCase）、重新评估（Reevaluate / ReevaluateMultiRound / ReevaluateSingle）

    注：已从 task_service.ExecutionService 迁移至 evaluation_service.EvaluationService。
    """
    from shared.proto import evaluation_service_pb2_grpc
    return evaluation_service_pb2_grpc.EvaluationServiceStub(_get_evaluation_channel())


@lru_cache(maxsize=1)
def get_evaluation_config_service_stub():
    """EvaluationConfigService stub：评估维度/分类 CRUD + 批量操作 + 分值计算 + 健康检查

    注：已从 task_service 迁移至 evaluation_service，使用 evaluation_service proto。
    """
    from shared.proto import evaluation_service_pb2_grpc
    return evaluation_service_pb2_grpc.EvaluationConfigServiceStub(_get_evaluation_channel())


@lru_cache(maxsize=1)
def get_evaluation_data_service_stub():
    """EvaluationDataService stub：跨服务查询/删除 TestResultDimension

    供 task_service 跨服务访问 evaluation_service 自有 PO（TestResultDimension）。
    """
    from shared.proto import evaluation_service_pb2_grpc
    return evaluation_service_pb2_grpc.EvaluationDataServiceStub(_get_evaluation_channel())


# ==================== api_test_service stubs ====================

@lru_cache(maxsize=1)
def get_api_test_service_stub():
    """APITestService stub：创建/启动/停止 API 测试、获取 API 测试状态"""
    from shared.proto import api_test_service_pb2_grpc
    return api_test_service_pb2_grpc.APITestServiceStub(_get_api_test_channel())


@lru_cache(maxsize=1)
def get_api_rms_spl_config_service_stub():
    """ApiRmsSplConfigService stub：被测 API RMS→SPL 映射 CRUD/校准/默认项（UC-0902）"""
    from shared.proto import api_test_service_pb2_grpc
    return api_test_service_pb2_grpc.ApiRmsSplConfigServiceStub(_get_api_test_channel())


# ==================== algorithm_service stubs ====================
# algorithm_service 的 proto 已接入（shared/proto/algorithm_service.proto 及
# algorithm_service_pb2 / algorithm_service_pb2_grpc 已生成）。servicer 继承
# proto 基类并实现全部 RPC（见 algorithm_service/interfaces/grpc/servicers.py）。
# task_service 的 AlgorithmConfigServiceServicer 与 task_service/application/algorithm/*
# 旧 CRUD 为兼容保留，待调用方全部切换后删除。

@lru_cache(maxsize=1)
def get_algorithm_group_service_stub():
    """AlgorithmGroupService stub：算法分组 CRUD

    RPC（与 algorithm_service/interfaces/grpc/servicers.AlgorithmGroupServicer 对齐）：
    CreateAlgorithmGroup / UpdateAlgorithmGroup / DeleteAlgorithmGroup /
    GetAlgorithmGroup / ListAlgorithmGroups
    """
    from shared.proto import algorithm_service_pb2_grpc
    return algorithm_service_pb2_grpc.AlgorithmGroupServiceStub(_get_algorithm_channel())


@lru_cache(maxsize=1)
def get_algorithm_definition_service_stub():
    """AlgorithmDefinitionService stub：算法定义/参数/映射/维度关联 CRUD

    RPC（与 algorithm_service/interfaces/grpc/servicers.AlgorithmDefinitionServicer 对齐）：
    CreateAlgorithm / UpdateAlgorithm / DeleteAlgorithm /
    ListAlgorithms / GetAlgorithm / GetAlgorithmOptions /
    ListParams / GetParam / ListCaseParams / ListReferenceParams /
    ListMappings / GetDimensionParams / GetAlgorithmDimensions /
    CreateDimensionRelation / UpdateDimensionRelation / DeleteDimensionRelation /
    DeleteRelationsByDimension / GetRelationsByDimension / SyncDimensionRelations /
    CreateDimensionParam / DeleteDimensionParamsByDirection / FindAudioDimensionIds /
    SyncParamMappings / ListParamMappingsForDimension /
    DeleteParamMappingsByDimension /
    ImportAlgorithms / ReloadAlgorithmConfig
    """
    from shared.proto import algorithm_service_pb2_grpc
    return algorithm_service_pb2_grpc.AlgorithmDefinitionServiceStub(_get_algorithm_channel())


@lru_cache(maxsize=1)
def get_algorithm_query_service_stub():
    """AlgorithmQueryService stub：算法领域查询（CQRS 读侧，迁移自 shared/algorithm）

    RPC（与 algorithm_service/interfaces/grpc/algorithm_query_servicer.AlgorithmQueryServicer 对齐）：
    GetAlgorithmConfig / GetAllAlgorithmsList / GetAlgorithmParamsMerged /
    GetDeviceParamsList / GetApiParamsList / GetCaseParamsList / GetReferenceParamsList /
    GetParamMappingForComponent / GetEvaluationDimensionParams / GetAlgorithmDefinitionInfo / ReloadConfig /
    GetFieldMappings / GetEvaluationFieldMappings / BuildApiRequestData / ConvertFieldValue /
    GetOutputFields / GetReferenceOutputFields / ExtractResultFields / GetTimelineFields /
    GetFullFieldMapping / MapApiResults / ExtractRoundResults /
    ExtractCaseAllParams / NormalizeAlgorithmParams / NormalizeAlgorithmParamsToList /
    GetRoundAlgoParams / GetAlgoParam / BuildCaseFormSchema /
    GenerateReferenceParams / LoadReferenceParamsFile / GetReferenceTextValue /
    GetAllReferenceParams / GetReferenceParamsForReport
    """
    from shared.proto import algorithm_service_pb2_grpc
    return algorithm_service_pb2_grpc.AlgorithmQueryServiceStub(_get_algorithm_channel())


# ==================== report_service stubs ====================

@lru_cache(maxsize=1)
def get_report_config_service_stub():
    """ReportConfigService stub：报告 CRUD + 查询

    RPC（与 report_service/interfaces/grpc/servicers.ReportServicer 对齐）：
    CreateReport / UpdateReport / DeleteReport / BatchActionReports /
    ListReports / GetReportDetail / GetReportByTask /
    GenerateReport / UpdateReportStatus
    """
    from shared.proto import report_service_pb2_grpc
    return report_service_pb2_grpc.ReportConfigServiceStub(_get_report_channel())


@lru_cache(maxsize=1)
def get_benchmark_config_service_stub():
    """BenchmarkConfigService stub：Benchmark 双轨排行（D1）

    RPC（与 report_service/interfaces/grpc/servicers.BenchmarkServicer 对齐）：
    ComputeBenchmarkRanking / GetBenchmarkRanking / GetBenchmarkRankingSubjects /
    ListBenchmarkSources / CreateBenchmarkSource / ListBenchmarkBaselines /
    ImportBenchmarkBaselines / ListBenchmarkMetricMappings /
    CreateBenchmarkMetricMapping / UpdateBenchmarkMetricMapping
    """
    from shared.proto import report_service_pb2_grpc
    return report_service_pb2_grpc.BenchmarkConfigServiceStub(_get_report_channel())


@lru_cache(maxsize=1)
def get_report_studio_service_stub():
    """ReportStudioService stub：Report Studio 业务资产（INT-673）

    RPC（与 report_service/interfaces/grpc/servicers.StudioServicer 对齐）：
    CreateStudioDocument / GetStudioDocument / UpdateStudioDocument /
    ListStudioDocumentVersions / RestoreStudioDocumentVersion /
    GetStudioChartData / CreateStudioExportJob / GetStudioExportJob /
    DownloadStudioExport
    """
    from shared.proto import report_service_pb2_grpc
    return report_service_pb2_grpc.ReportStudioServiceStub(_get_report_channel())


# ==================== auth_service stubs ====================

@lru_cache(maxsize=1)
def get_auth_service_stub():
    """AuthService stub：用户管理 + 权限查询 + 认证校验

    RPC（与 auth_service/interfaces/grpc/servicers.AuthServicer 对齐）：
    GetUser / GetUserByUsername / GetUserByOAuth / CreateUser /
    UpdateLastLogin / GetUserPermissions / ListRoles / ListUsers /
    UpdateUserStatus / GrantPermission / RevokePermission / DeleteUser
    """
    from shared.proto import auth_service_pb2_grpc
    return auth_service_pb2_grpc.AuthServiceStub(_get_auth_channel())
