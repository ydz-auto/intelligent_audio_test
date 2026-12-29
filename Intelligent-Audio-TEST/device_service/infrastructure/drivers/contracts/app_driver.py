"""应用驱动统一契约（DDD Port）。

贡献者只需继承 AppDriver 并声明元数据，无需修改调度器代码。
兼容实现基类：``BaseDeviceDriver``（drivers/base_driver.py）继承本契约并保留
无参构造（``ctx: DriverContext = None``），既有运行时设施（Redis 分布式
stop/pause、UI 抓取降级、teardown 自动关 App 等）全部保留；现有全部驱动
（AndroidDriver/HarmonyDriver 及专用驱动）传递继承 BaseDeviceDriver，
零改动接入新契约。注册表（registry.py）校验注册类必须是 AppDriver 子类。
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Optional

from ..driver_types import DevicePlatform
from shared.models.common_enums import ALGORITHM_ANY


@dataclass
class DriverContext:
    """驱动运行时上下文 — 由调度器注入，驱动不自己 new 工厂/连设备

    Attributes:
        platform_ops: 平台原子能力对象（AndroidPlatform / HarmonyPlatform）
                      提供 unlock / close_popups / connect / scan / set_volume 等
        config: 驱动专属配置 dict（从 config_manager 读取）
        logger: 日志对象
        task_id: 任务 ID
        test_case_id: 用例 ID
        device_id: 设备数据库 ID
        mock_mode: 是否模拟模式
        extra: 扩展字段，向前兼容
    """
    platform_ops: Any = None
    config: dict = field(default_factory=dict)
    logger: Any = None
    task_id: Optional[str] = None
    test_case_id: Optional[str] = None
    device_id: Optional[int] = None
    mock_mode: bool = False
    extra: dict = field(default_factory=dict)


class AppDriver(ABC):
    """应用驱动策略接口 — 版本无关的统一契约

    贡献者实现步骤:
        1. 继承 AppDriver
        2. 声明类属性: algorithm_type / app_type / version / platform / display_name
           （algorithm_type 为 algorithm_definitions.type，通用平台驱动可保留
           缺省 ALGORITHM_ANY 作为兜底）
        3. 可选声明: dependencies / fallback_version
        4. 实现 initialize / get_results 等方法
        5. 加 @register_driver 装饰器（见 registry.py）

    示例:
        @register_driver
        class PlaudDriverV1(AppDriver):
            algorithm_type = "asr"
            app_type = "plaud"
            version = "v1"
            platform = DevicePlatform.ANDROID
            display_name = "Plaud AI 录音 v1"

            def initialize(self, device_sn, **ctx):
                self.platform_ops.unlock(device_sn)
                ...
    """

    # —— 元数据：贡献者在类上声明（app_type/version 为自定义开放字符串，INT-1167 追加）——
    # 算法维度（algorithm_definitions.type 开放字符串；any 为通用兜底）
    algorithm_type: str = ALGORITHM_ANY
    app_type: str
    version: str
    platform: DevicePlatform
    display_name: str = ""
    # 驱动目标设备信息（驱动列表展示：应用名 / 设备型号 / ROM 版本）
    # app_name（应用包名）由具体驱动在 __init__ 中赋值；以下两项按平台在基类声明
    device_model: Optional[str] = None
    rom_version: Optional[str] = None

    # 可选：依赖声明，缺失时注册表标记 unavailable
    dependencies: list[str] = []

    # 可选：版本降级目标，resolve 找不到本版本时尝试此版本
    fallback_version: Optional[str] = None

    def __init__(self, ctx: DriverContext):
        """接收调度器注入的上下文"""
        self.ctx = ctx
        self.platform_ops = ctx.platform_ops
        self.config = ctx.config
        self.logger = ctx.logger
        self._task_id = ctx.task_id
        self._test_case_id = ctx.test_case_id
        self._device_id = ctx.device_id
        self._mock_mode = ctx.mock_mode

    # —— 生命周期方法：子类按需覆写 ——

    @abstractmethod
    def initialize(self, device_sn: str, **kwargs) -> bool:
        """初始化设备（解锁、启动 App 等）"""
        ...

    def pre_process(self, device_sn: str, **kwargs) -> bool:
        """预处理（进入功能页面等）— 默认空实现"""
        return True

    @abstractmethod
    def get_results(self, device_sn: str, **kwargs) -> list[dict]:
        """获取设备输出结果"""
        ...

    def post_process(self, device_sn: str, **kwargs) -> bool:
        """后处理（清理等）— 默认空实现"""
        return True

    def feed_audio(self, device_sn: str, **kwargs) -> bool:
        """将混音后的音频灌入设备（不经音箱）— 默认不支持

        device_feed 投递方式下由 E2E 执行器按轮调用；支持设备直灌的驱动覆写本方法。
        kwargs: audio_path（存储路径，驱动经 shared.infrastructure.storage 读取）、
        audio_format（sample_rate/bit_depth/channels/container/duration_s）、
        duration_s、round_number 等，以及任务级 device_feed 配置透传项。
        返回 True=已开始灌入；False=不支持/失败（由执行器判定本轮失败）。
        """
        return False

    def feed_audio_chunk(self, device_sn: str, **kwargs) -> bool:
        """将实时混音的一个 chunk 灌入设备（device_feed + realtime 混音）— 默认不支持

        kwargs: chunk_b64（裸 PCM base64）、sequence、is_last、chunk_duration_ms、
        audio_format（sample_rate/bit_depth/channels/container/duration_s）、
        duration_s、round_number 等。返回 True=该分片已送入设备；False=不支持/失败。
        """
        return False

    def teardown(self, device_sn: str, **kwargs) -> bool:
        """用例结束后清理 — 默认空实现"""
        return True

    # —— 可选能力：不支持的方法返回默认值 ——

    def is_locked(self, device_sn: str) -> bool:
        """检查设备是否锁屏 — 默认委托平台能力"""
        if self.platform_ops:
            return self.platform_ops.is_locked(device_sn)
        return False

    def set_volume(self, device_sn: str, level: int) -> bool:
        """设置设备音量 — 默认委托平台能力"""
        if self.platform_ops:
            return self.platform_ops.set_volume(device_sn, level)
        return True

    def get_volume(self, device_sn: str) -> int:
        """获取设备音量 — 默认委托平台能力"""
        if self.platform_ops:
            return self.platform_ops.get_volume(device_sn)
        return -1

    def scan(self) -> list[dict]:
        """扫描设备 — 默认委托平台能力"""
        if self.platform_ops:
            return self.platform_ops.scan()
        return []

    def supports_device_watch(self) -> bool:
        """是否支持设备热插拔事件监听（可选能力，默认不支持）。

        不支持时由调用方降级为周期扫描兜底。
        """
        return False

    def watch_device_snapshots(self, stop_event=None):
        """设备表变化快照流（可选能力）。

        每次设备表变化 yield ``{serial: state}`` 全量快照；生成器结束表示
        监听流断开（调用方按退避重连）。``stop_event`` 为调用方的停止信号
        （轮询型实现用它及时退出）。默认不产生任何快照。
        """
        return
        yield  # pragma: no cover - 保持生成器语义

    def stop_device_watch(self) -> None:
        """请求结束 ``watch_device_snapshots``（阻塞式实现用它释放子进程）。

        默认空实现；轮询型实现由 stop_event 自行退出。
        """
        return

    def extract_results_from_archive(self, **kwargs) -> list[dict]:
        """从存档文件提取结果 — 默认无"""
        return []

    def get_final_results(self, device_sn: str, **kwargs) -> list[dict]:
        """所有轮次完成后获取最终聚合结果 — 默认无"""
        return []

    # —— 工具方法 ——

    def _log(self, level: str = "INFO", content: str = "", **kwargs):
        """统一日志入口"""
        if self.logger:
            log_fn = getattr(self.logger, level.lower(), None) or self.logger.info
            log_fn(content)
