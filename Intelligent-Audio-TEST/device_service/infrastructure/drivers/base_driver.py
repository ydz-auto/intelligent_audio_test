from .utils import get_task_events, log_and_emit
from shared.utils import distributed_coordinator as dc
from shared.constants.ui_capture import (
    UiCaptureDegradeReason,
    UiCaptureUnavailable,
)
from .contracts import AppDriver, DriverContext


class BaseDeviceDriver(AppDriver):
    """基础设备驱动类 — AppDriver 契约的兼容实现基类（无参构造，INT-1167）

    全部既有运行时设施保留：Redis 分布式 stop/pause、UI 抓取降级、
    teardown 自动关 App、播放时间戳提取、事件注册表等。
    子类 ``__init__`` 继续以无参调用 ``super().__init__()`` 即保持原行为；
    需要注入运行时上下文时传 ``ctx: DriverContext``。
    """

    def __init__(self, ctx: DriverContext = None):
        """初始化基础驱动

        Args:
            ctx: 驱动运行时上下文；缺省时构造空 DriverContext
                 （task_id/test_case_id/device_id/mock_mode 均为默认空值，
                 与旧无参构造行为一致）。
        """
        super().__init__(ctx or DriverContext())
        # UI 抓取层能力标记（INT-296）：默认可用；降级必须由驱动 initialize 显式标记，
        # 严禁隐式默认降级（审计红线）。initialize 入口先重置，防单例跨用例残留。
        self.ui_capture_available = True
        self.ui_degrade_reason = None
        # 弹窗处理相关配置
        self._close_buttons = ['确定', '取消', '关闭', 'Done', 'Cancel', 'Close']
        self._popup_keywords = ['权限', 'permission', '授权', 'authorize']

    def set_mock_mode(self, mock_mode: bool):
        """设置模拟模式
        
        Args:
            mock_mode: 是否启用模拟模式
        """
        self._mock_mode = mock_mode

    def get_mock_mode(self) -> bool:
        """获取模拟模式状态
        
        Returns:
            bool: 是否启用模拟模式
        """
        return self._mock_mode

    def set_task_id(self, task_id):
        """设置任务ID
        
        Args:
            task_id: 任务ID
        """
        self._task_id = task_id

    def set_test_case_id(self, test_case_id):
        """设置测试用例ID
        
        Args:
            test_case_id: 测试用例ID
        """
        self._test_case_id = test_case_id

    def set_device_id(self, device_id):
        """设置设备数据库ID（用于日志记录）
        
        Args:
            device_id: 设备在数据库中的ID（整数）
        """
        self._device_id = device_id

    def _get_events(self):
        """获取任务事件
        
        Returns:
            dict: 任务事件字典
        """
        if not self._task_id:
            return None
        return get_task_events(self._task_id)

    def scan(self):
        """扫描设备
        
        Returns:
            list: 设备列表
        """
        return []

    def initialize(self, device_sn, task_id=None, test_case_id=None, **kwargs) -> bool:
        """初始化设备

        Args:
            device_sn: 设备序列号
            task_id: 任务ID
            test_case_id: 测试用例ID
            **kwargs: 其他参数

        Returns:
            bool: 是否初始化成功
        """
        return True

    def reset_ui_capture_state(self):
        """重置 UI 抓取层能力标记（initialize 入口调用，防单例跨用例残留）"""
        self.ui_capture_available = True
        self.ui_degrade_reason = None

    def mark_ui_capture_degraded(self, reason: UiCaptureDegradeReason):
        """标记 UI 抓取层降级（仅 explicit_degrade 模式下由 initialize 判定后调用）

        Args:
            reason: 结构化降级原因（UiCaptureDegradeReason 枚举）
        """
        self.ui_capture_available = False
        self.ui_degrade_reason = reason.value if isinstance(reason, UiCaptureDegradeReason) else reason

    def get_ui_capabilities(self) -> dict:
        """返回 UI 抓取层能力标记（servicer 透传给 e2e 侧，e2e 据此分流 UI 抓取步骤）"""
        return {
            'ui_capture_available': self.ui_capture_available,
            'degrade_reason': self.ui_degrade_reason,
        }

    # ==================== 设备 UI 探索三能力（INT-2577） ====================
    # 默认实现一律显式失败：未覆写的驱动 = 该平台没有 UI 探索能力。
    # 审计红线：**永不返回空树 / 空结果冒充成功**（同 INT-296）。

    def dump_ui_tree(self, device_sn, **kwargs) -> dict:
        """读取当前页 UI 树（平台原始结构，不裁剪）。

        Returns:
            dict: ``{'platform', 'format', 'payload', 'node_count'}``
                - platform：``UiCapturePlatform`` 值（ANDROID / HARMONYOS）
                - format：``UiTreeFormat`` 值（ANDROID_XML / HARMONY_COMPONENTS）
                - payload：原始结构文本（XML / 组件树 JSON）
                - node_count：原始节点数（裁剪在 agent 侧）

        Raises:
            UiCaptureUnavailable: 平台不支持 / 设备不可用 / 树不可解析
        """
        raise UiCaptureUnavailable(
            f'{type(self).__name__} 未实现 UI 树读取',
            reason=UiCaptureDegradeReason.PLATFORM_NOT_SUPPORTED)

    def perform_ui_action(self, device_sn, action_type, *, node=None,
                          params=None) -> dict:
        """下发一个 UiActionType 动作。

        Args:
            device_sn: 设备序列号
            action_type: 已通过七枚举白名单校验的动作名
            node: 定位键（``resource_id`` / ``key`` / ``text`` / ``bounds``）
            params: 动作参数（SWIPE direction+duration / INPUT_TEXT text / WAIT seconds）

        Returns:
            dict: ``{'action_type', 'performed'}``

        Raises:
            UiCaptureUnavailable: 平台不支持 / 设备不可用
        """
        raise UiCaptureUnavailable(
            f'{type(self).__name__} 未实现 UI 动作下发',
            reason=UiCaptureDegradeReason.PLATFORM_NOT_SUPPORTED)

    def capture_ui_screenshot(self, device_sn, **kwargs) -> dict:
        """截取当前屏（PNG 字节，上传由 servicer 负责）。

        Returns:
            dict: ``{'png': bytes, 'format': 'PNG', 'width': int, 'height': int}``

        Raises:
            UiCaptureUnavailable: 平台不支持 / 设备不可用 / 截图失败
        """
        raise UiCaptureUnavailable(
            f'{type(self).__name__} 未实现 UI 截图',
            reason=UiCaptureDegradeReason.PLATFORM_NOT_SUPPORTED)

    def unlock(self, device_sn, **kwargs) -> None:
        """解锁设备
        
        Args:
            device_sn: 设备序列号
            **kwargs: 其他参数
        """
        pass

    def get_results(self, device_sn, task_id=None, test_case_id=None, **kwargs) -> dict:
        """获取设备结果
        
        Args:
            device_sn: 设备序列号
            task_id: 任务ID
            test_case_id: 测试用例ID
            **kwargs: 其他参数
            
        Returns:
            dict: 结果字典
        """
        return {}

    def pre_process(self, device_sn, task_id=None, test_case_id=None, **kwargs) -> bool:
        """预处理设备
        
        Args:
            device_sn: 设备序列号
            task_id: 任务ID
            test_case_id: 测试用例ID
            **kwargs: 其他参数
            
        Returns:
            bool: 是否预处理成功
        """
        return True

    def is_locked(self, device_sn):
        """检查设备是否锁屏
        
        Args:
            device_sn: 设备序列号
            
        Returns:
            bool: 是否锁屏
        """
        return False

    def post_process(self, device_sn, task_id=None, test_case_id=None, **kwargs) -> bool:
        """后处理设备

        Args:
            device_sn: 设备序列号
            task_id: 任务ID
            test_case_id: 测试用例ID
            **kwargs: 其他参数

        Returns:
            bool: 是否后处理成功
        """
        return True

    def feed_audio(self, device_sn, task_id=None, test_case_id=None, **kwargs) -> bool:
        """将混音后的音频灌入设备（device_feed 投递方式，不经音箱）。

        默认不支持（返回 False），由支持设备直灌的驱动覆写。
        mock 模式统一返回 True，与既有驱动 mock 行为一致。
        """
        if getattr(self, '_mock_mode', False):
            self._log(level='INFO',
                      content=f"[MOCK] 设备灌音模拟成功: device_sn={device_sn}",
                      task_id=task_id, test_case_id=test_case_id)
            return True
        self._log(level='ERROR',
                  content=f"当前驱动 {type(self).__name__} 未实现 feed_audio，无法灌入设备",
                  task_id=task_id, test_case_id=test_case_id)
        return False

    def feed_audio_chunk(self, device_sn, task_id=None, test_case_id=None, **kwargs) -> bool:
        """将实时混音的一个 chunk 灌入设备（device_feed + realtime 混音）。

        默认不支持（返回 False），由支持设备直灌的驱动覆写；mock 模式统一返回 True。
        """
        if getattr(self, '_mock_mode', False):
            return True
        self._log(level='ERROR',
                  content=f"当前驱动 {type(self).__name__} 未实现 feed_audio_chunk，无法实时灌入设备",
                  task_id=task_id, test_case_id=test_case_id)
        return False

    def extract_results_from_archive(self, task_id=None, test_case_id=None, device_sn=None, **kwargs):
        """从存档文件提取设备输出结果

        当设备结果不是实时获取、而是先拉取存档文件再解析时，
        子类可重写此方法实现非实时结果的提取逻辑。

        Args:
            task_id: 任务ID
            test_case_id: 用例ID
            device_sn: 设备序列号
            **kwargs: 其他参数

        Returns:
            list: 结果列表，每项为包含 result_type / success / message 等字段的 dict；
                  默认返回空列表表示无需存档提取
        """
        return []

    def get_final_results(self, device_sn, task_id=None, test_case_id=None, **kwargs) -> list:
        """所有轮次完成后获取最终聚合结果

        多轮测试场景下，当配置了多轮评估维度时，所有单轮结果采集完毕后
        调用此方法获取跨轮次聚合的最终结果（如合并所有轮次 ASR 日志后
        重新生成的修复结果）。

        子类可覆写以实现具体的最终结果获取逻辑。
        默认返回空列表表示无需获取最终结果。

        Args:
            device_sn: 设备序列号
            task_id: 任务ID
            test_case_id: 测试用例ID
            **kwargs: 其他参数（如 all_round_results、round_count 等）

        Returns:
            list: 最终结果列表，每项为 dict；默认返回空列表
        """
        return []

    def teardown(self, device_sn, task_id=None, test_case_id=None, **kwargs) -> bool:
        """用例结束后清理设备状态（与 initialize 对称）

        在每轮循环结束或整个用例结束时调用，用于退出功能页面、
        停止录音、关闭 APP 等资源释放操作。

        默认实现：关闭 APP（若子类定义了 app_name 且 driver 提供关闭方法）。
        子类可覆写以增加更多清理逻辑。

        Args:
            device_sn: 设备序列号
            task_id: 任务ID
            test_case_id: 测试用例ID
            **kwargs: 其他参数

        Returns:
            bool: 是否清理成功
        """
        app_name = getattr(self, 'app_name', None)
        if not app_name:
            return True

        get_driver_fn = getattr(self, '_get_driver', None) or getattr(self, 'get_driver', None)
        if not callable(get_driver_fn):
            return True

        driver = None
        try:
            driver = get_driver_fn(device_sn)
        except Exception as e:
            self._log(level='WARNING', content=f"teardown: 获取 driver 失败: {e}",
                      task_id=task_id, test_case_id=test_case_id)
            return False

        if not driver:
            return True

        # 兼容 HarmonyOS(stop_app) 与 Android(app_stop) 两种命名
        stop_fn = getattr(driver, 'stop_app', None) or getattr(driver, 'app_stop', None)
        if callable(stop_fn):
            try:
                stop_fn(app_name)
                self._log(level='DEBUG', content=f"teardown: 已关闭 APP {app_name}",
                          task_id=task_id, test_case_id=test_case_id)
            except Exception as e:
                self._log(level='WARNING', content=f"teardown: 关闭 APP {app_name} 失败: {e}",
                          task_id=task_id, test_case_id=test_case_id)
                return False

        return True

    def set_volume(self, device_sn, level: int) -> bool:
        """设置设备系统音量(0-100)，默认不操作
        
        Args:
            device_sn: 设备序列号
            level: 音量级别(0-100)
            
        Returns:
            bool: 是否设置成功
        """
        self._log(level='DEBUG', content=f"设备 {device_sn} 不支持音量控制")
        return True

    def get_volume(self, device_sn) -> int:
        """获取设备系统音量(0-100)
        
        Args:
            device_sn: 设备序列号
            
        Returns:
            int: 当前音量(0-100)，不支持返回 -1
        """
        return -1

    def _extract_playback_timestamps(self, kwargs):
        """从 kwargs 中提取毫秒级播放起止时间戳（由 e2e_collector 注入）。

        在 get_results() / post_process() 等接收 **kwargs 的方法中调用：
            info = self._extract_playback_timestamps(kwargs)
            start_ms = info['start_ms']  # 本轮首个音频播放开始的毫秒时间戳
            end_ms   = info['end_ms']    # 本轮最后一个音频播放结束的毫秒时间戳
            detail   = info['detail']    # 每个音频的起止时间戳明细列表

        Returns:
            dict: 包含 start_ms / end_ms / detail 三键；不存在时对应值为 None。
        """
        return {
            'start_ms': kwargs.get('playback_start_time_ms'),
            'end_ms': kwargs.get('playback_end_time_ms'),
            'detail': kwargs.get('playback_timestamps_detail'),
        }

    def _log(self, level='INFO', content='', test_case_id=None, task_id=None, **kwargs):
        """记录日志
        
        Args:
            level: 日志级别
            content: 日志内容
            test_case_id: 测试用例ID
            task_id: 任务ID
            **kwargs: 其他参数
        """
        final_test_case_id = test_case_id or self._test_case_id
        final_task_id = task_id or self._task_id
        final_device_id = self._device_id
        log_and_emit(level=level, module='DeviceDriver', content=content, task_id=final_task_id, test_case_id=final_test_case_id, device_id=final_device_id, **kwargs)

    def _check_stop(self, operation_name=""):
        """检查是否需要停止操作

        多实例下优先读 Redis 分布式停止/暂停信号（task:stop: / task:pause:），
        Redis 不可用（DISTRIBUTED_COORDINATOR_ENABLED=false 或连接失败）时
        降级为本进程注册表事件，保证单实例行为不变。

        Args:
            operation_name: 操作名称

        Returns:
            bool: 是否需要停止
        """
        # 优先读取 Redis 分布式信号（多实例一致）
        if self._task_id and (dc.is_task_stopped(self._task_id) or dc.is_task_paused(self._task_id)):
            return self._check_control_from_redis(operation_name)

        # 降级：本进程注册表事件（单实例 / Redis 未启用）
        events = self._get_events()
        if events is None:
            return False

        stop_event = events.get('stop_event')
        if stop_event and stop_event.is_set():
            self._log(level='INFO', content=f"Task stopped during {operation_name} operation")
            return True

        pause_event = events.get('pause_event')
        if pause_event and not pause_event.is_set():
            self._log(level='INFO', content=f"Task paused during {operation_name} operation")
            import time
            # 等待恢复；暂停期间同时检测停止
            while not pause_event.is_set():
                time.sleep(0.1)
                if stop_event and stop_event.is_set():
                    self._log(level='INFO', content=f"Task stopped during {operation_name} operation")
                    return True

        return False

    def _check_control_from_redis(self, operation_name=""):
        """基于 Redis 分布式信号检查停止/暂停（多实例路径）

        Returns:
            bool: 是否需要停止（暂停会阻塞等待恢复，恢复后返回 False）
        """
        if not self._task_id:
            return False
        import time
        if dc.is_task_stopped(self._task_id):
            self._log(level='INFO', content=f"Task stopped during {operation_name} operation")
            return True
        if dc.is_task_paused(self._task_id):
            self._log(level='INFO', content=f"Task paused during {operation_name} operation")
            while dc.is_task_paused(self._task_id):
                time.sleep(0.1)
                if dc.is_task_stopped(self._task_id):
                    self._log(level='INFO', content=f"Task stopped during {operation_name} operation")
                    return True
        return False

    def _wait_for_condition(self, condition_fn, timeout=30, interval=1.0, operation_name=""):
        """等待条件满足，带超时和停止检查

        Args:
            condition_fn: 无参可调用对象，返回 True 表示条件满足
            timeout: 最大等待秒数
            interval: 轮询间隔秒数
            operation_name: 操作名称（用于日志）

        Returns:
            bool: True 表示条件满足，False 表示超时或被停止
        """
        import time
        start = time.time()
        while time.time() - start < timeout:
            if self._check_stop(operation_name):
                return False
            try:
                if condition_fn():
                    return True
            except Exception:
                logger.debug("等待条件时调用 condition_fn 失败 operation_name=%s", operation_name, exc_info=True)
            time.sleep(interval)
        self._log(
            level='WARNING',
            content=f"等待条件超时: {operation_name or 'condition'}, timeout={timeout}s"
        )
        return False
