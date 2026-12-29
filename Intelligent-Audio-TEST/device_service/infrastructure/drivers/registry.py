"""驱动注册表 — 装饰器注册 + 依赖检测 + 版本降级 resolve + 热更新。

核心入口:
    from .registry import register_driver, driver_registry, DriverRegistry

贡献者使用:
    @register_driver
    class MyDriver(AppDriver):
        app_type = "my_app"
        ...

调度器使用:
    driver_cls = driver_registry.resolve("plaud", "v1", DevicePlatform.ANDROID,
                                         algorithm_type="asr")

热更新:
    driver_registry.reload_module('device_service.infrastructure.drivers.asr.android.plaud.v1')
    driver_registry.unregister("plaud", "v1", DevicePlatform.ANDROID,
                               algorithm_type="asr")
    driver_registry.register(NewDriverClass)
"""

import importlib
import importlib.util
import logging
import threading
from typing import Optional

from shared.models.common_enums import ALGORITHM_ANY, normalize_algorithm_type

from .driver_types import DevicePlatform, DriverStatus
from .contracts import AppDriver

logger = logging.getLogger(__name__)


class DriverNotFoundError(Exception):
    """请求的驱动不存在或依赖缺失"""

    def __init__(self, app_type, version, platform, algorithm_type=None,
                 reason: str = ""):
        self.app_type = app_type
        self.version = version
        self.platform = platform
        self.algorithm_type = algorithm_type
        self.reason = reason
        algo_part = f"algorithm={algorithm_type}, " if algorithm_type else ""
        super().__init__(
            f"Driver not found: {algo_part}app={app_type}, version={version}, platform={platform}"
            + (f" — {reason}" if reason else "")
        )


def _check_dependencies(dependencies: list[str]) -> tuple[bool, str]:
    """检测依赖包是否可用

    Returns:
        (is_available, missing_module_name)
    """
    for dep in dependencies:
        try:
            if importlib.util.find_spec(dep) is None:
                return False, dep
        except (ImportError, ValueError):
            return False, dep
    return True, ""


class DriverEntry:
    """注册表中单个驱动条目"""

    def __init__(self, driver_cls, status: DriverStatus, missing_dep: str = "",
                 module_name: str = "", algorithm_type: str = ALGORITHM_ANY):
        self.driver_cls = driver_cls
        self.algorithm_type: str = normalize_algorithm_type(algorithm_type)
        self.app_type: str = driver_cls.app_type
        self.version: str = driver_cls.version
        self.platform: DevicePlatform = driver_cls.platform
        self.display_name: str = getattr(driver_cls, "display_name", driver_cls.__name__)
        self.dependencies: list[str] = getattr(driver_cls, "dependencies", [])
        self.status = status
        self.missing_dep = missing_dep
        # 记录来源模块，供 hot_reload 定位
        self.module_name = module_name or driver_cls.__module__

    @property
    def is_available(self) -> bool:
        return self.status == DriverStatus.AVAILABLE

    def to_dict(self) -> dict:
        """自描述信息（供管理界面/调试用）"""
        return {
            "algorithm_type": self.algorithm_type,
            "app_type": self.app_type,
            "version": self.version,
            "platform": self.platform.value,
            "display_name": self.display_name,
            "status": self.status.value,
            "missing_dependency": self.missing_dep or None,
            "dependencies": self.dependencies,
            "module": self.module_name,
            "class": self.driver_cls.__name__,
        }


class DriverRegistry:
    """驱动注册表 — 调度器唯一依赖

    Key = (algorithm_type: str, app_type: str, version: str, DevicePlatform) 四元组
    算法维度取 algorithm_definitions.type（开放字符串），any 为通用平台驱动兜底。
    同一 key 只能注册一个驱动，后注册覆盖先注册（并告警）。
    线程安全：所有写操作加锁，读操作走快照。
    """

    def __init__(self):
        self._table: dict[tuple, DriverEntry] = {}
        self._lock = threading.RLock()

    # —— 注册 ——

    def register(self, driver_cls) -> type:
        """注册一个驱动类

        自动检测依赖，缺失时标记为 MISSING_DEPENDENCY 但仍注册（供 list_drivers 展示）。
        可作为装饰器使用。
        """
        self._validate_metadata(driver_cls)

        deps = getattr(driver_cls, "dependencies", [])
        is_ok, missing = _check_dependencies(deps)
        status = DriverStatus.AVAILABLE if is_ok else DriverStatus.MISSING_DEPENDENCY

        algorithm_type = normalize_algorithm_type(
            getattr(driver_cls, "algorithm_type", ALGORITHM_ANY))
        key = (algorithm_type, driver_cls.app_type,
               driver_cls.version, driver_cls.platform)
        entry = DriverEntry(driver_cls, status, missing,
                            module_name=driver_cls.__module__,
                            algorithm_type=algorithm_type)

        with self._lock:
            old = self._table.get(key)
            if old:
                logger.info(
                    "驱动覆盖: %s → %s (旧: %s)",
                    key, driver_cls.__name__, old.driver_cls.__name__
                )
            self._table[key] = entry

        return driver_cls

    def _validate_metadata(self, driver_cls):
        """校验类属性完整性 + AppDriver 契约（对齐 api_test_service 注册表 Port 校验）。

        非 AppDriver 子类禁止注册（Port 契约红线）；随后校验类属性完整性。
        """
        if not (isinstance(driver_cls, type) and issubclass(driver_cls, AppDriver)):
            raise TypeError(
                f"{driver_cls.__name__} 不是 AppDriver 子类，禁止注册")
        raw_algo = getattr(driver_cls, "algorithm_type", ALGORITHM_ANY)
        if not isinstance(raw_algo, str) or not raw_algo.strip():
            raise TypeError(
                f"{driver_cls.__name__}.algorithm_type 必须是非空字符串，"
                f"而不是 {type(raw_algo).__name__}"
            )
        required = ["app_type", "version", "platform"]
        for attr in required:
            val = getattr(driver_cls, attr, None)
            if val is None:
                raise TypeError(
                    f"{driver_cls.__name__} 缺少必需的类属性 '{attr}'，"
                    f"请声明 app_type / version / platform"
                )
            if attr == "platform":
                # 封闭集合（DevicePlatform）仍需枚举校验
                if not isinstance(val, DevicePlatform):
                    raise TypeError(
                        f"{driver_cls.__name__}.{attr} 必须是 DevicePlatform 枚举，"
                        f"而不是 {type(val).__name__}"
                    )
            elif not isinstance(val, str) or not val.strip():
                # app_type / version 为自定义开放字符串（INT-1167 追加）
                raise TypeError(
                    f"{driver_cls.__name__}.{attr} 必须是非空字符串，"
                    f"而不是 {type(val).__name__}"
                )

    # —— 注销 ——

    def unregister(
        self, app_type: str, version: str, platform: DevicePlatform,
        algorithm_type: Optional[str] = None,
    ) -> Optional[DriverEntry]:
        """从注册表移除驱动（热删）

        algorithm_type 缺省时按旧三元组匹配（兼容旧调用，移除该 app/version/platform
        下全部算法的条目并返回首个）；传入时精确移除对应算法维度条目。

        Returns:
            被移除的 DriverEntry；不存在时返回 None
        """
        with self._lock:
            if algorithm_type is not None:
                key = (normalize_algorithm_type(algorithm_type),
                       app_type, version, platform)
                entry = self._table.pop(key, None)
                removed = [entry] if entry else []
            else:
                keys = [k for k in self._table
                        if k[1] == app_type and k[2] == version and k[3] == platform]
                keys.sort(key=lambda k: (k[0] != ALGORITHM_ANY, k[0]))
                removed = [self._table.pop(k) for k in keys]
                entry = removed[0] if removed else None
        if entry:
            logger.info("驱动注销: (%s, %s, %s, %s) (%s)",
                        entry.algorithm_type, app_type, version, platform,
                        entry.driver_cls.__name__)
        return entry

    def unregister_module(self, module_name: str) -> list[DriverEntry]:
        """移除指定模块注册的所有驱动（热删整个文件）

        Args:
            module_name: 模块全限定名

        Returns:
            被移除的条目列表
        """
        removed = []
        with self._lock:
            keys_to_remove = [
                key for key, entry in self._table.items()
                if entry.module_name == module_name
            ]
            for key in keys_to_remove:
                removed.append(self._table.pop(key))
        if removed:
            logger.info("按模块注销 %d 个驱动: %s", len(removed), module_name)
        return removed

    # —— 热重载 ——

    def reload_module(self, module_name: str) -> list[DriverEntry]:
        """热重载一个驱动模块（热改）

        流程:
            1. 先注销该模块的旧驱动
            2. importlib.reload 重新加载模块
            3. 扫描 reload 后的模块中所有带 @register_driver 标记的类
               （reload 会自动触发装饰器重新注册）

        Returns:
            reload 后该模块注册的驱动条目列表
        """
        with self._lock:
            # 1. 先记录旧条目
            old_entries = self.unregister_module(module_name)

            # 2. reload 模块（装饰器会在 reload 过程中自动注册新类）
            try:
                mod = importlib.import_module(module_name)
                mod = importlib.reload(mod)
            except Exception as e:
                # reload 失败：恢复旧条目
                for entry in old_entries:
                    key = (entry.algorithm_type, entry.app_type,
                           entry.version, entry.platform)
                    self._table[key] = entry
                logger.error("模块 %s reload 失败，已恢复旧驱动: %s", module_name, e)
                raise

            # 3. 收集 reload 后新注册的条目
            new_entries = [
                entry for entry in self._table.values()
                if entry.module_name == module_name
            ]

        logger.info(
            "模块 %s 热重载完成: 旧 %d 个 → 新 %d 个",
            module_name, len(old_entries), len(new_entries)
        )
        return new_entries

    # —— 查询（无锁，走 dict 快照）——

    def resolve(
        self,
        app_type: str,
        version: str,
        platform: DevicePlatform,
        *,
        algorithm_type: Optional[str] = None,
        fallback_v1: bool = True,
    ) -> type:
        """精确匹配 → 版本降级 → 抛 DriverNotFoundError

        算法维度解析规则（algorithm_type 显式传入时）：
        1. (algorithm_type, app_type, version, platform) 精确
        2. 版本降级 v1（同上）
        3. 同 app/版本/平台下 algorithm_type=ANY 的通用兜底驱动
        4. 同 app_type + platform 下任意可用版本（保留算法匹配/ANY 兜底）
        algorithm_type 缺省（None）保持历史三元组语义：在任意算法条目中匹配
        （优先 ANY），保证存量调用零回归。

        Args:
            app_type: 应用类型（驱动自声明字符串）
            version: 期望版本（驱动自声明字符串；"latest" 走现有降级链）
            platform: 设备平台
            algorithm_type: 用例算法类型（algorithm_definitions.type；缺省 None 兼容旧调用）
            fallback_v1: 找不到精确版本时是否降级到 "v1"

        Returns:
            驱动类（type，未实例化）
        """
        requested = (normalize_algorithm_type(algorithm_type)
                     if algorithm_type is not None else None)

        def _lookup(ver: str) -> Optional[DriverEntry]:
            if requested is not None:
                for algo in (requested, ALGORITHM_ANY):
                    entry = self._table.get((algo, app_type, ver, platform))
                    if entry and entry.is_available:
                        return entry
                return None
            matches = [
                (algo, entry)
                for (algo, app, v, p), entry in self._table.items()
                if app == app_type and v == ver and p == platform and entry.is_available
            ]
            if not matches:
                return None
            matches.sort(key=lambda item: (item[0] != ALGORITHM_ANY, item[0]))
            return matches[0][1]

        # 1. 精确匹配
        entry = _lookup(version)
        if entry is not None:
            return entry.driver_cls

        # 2. 自动降级到 "v1"。驱动实现版本可以复用给其他设备版本。
        if fallback_v1 and version != "v1":
            entry_v1 = _lookup("v1")
            if entry_v1 is not None:
                return entry_v1.driver_cls

        # 3. 同 app_type + platform 下任意可用版本（算法维度规则同上）。
        for ver in sorted({k[2] for k in self._table}):
            entry_any = _lookup(ver)
            if entry_any is not None:
                return entry_any.driver_cls

        probe = None
        for algo in ([requested, ALGORITHM_ANY] if requested is not None
                     else [ALGORITHM_ANY]):
            probe = self._table.get((algo, app_type, version, platform))
            if probe is not None:
                break
        if probe is None and requested is None:
            probe = next((e for (a, app, v, p), e in self._table.items()
                          if app == app_type and v == version and p == platform), None)
        reason = (f"依赖缺失: {probe.missing_dep}"
                  if probe is not None and not probe.is_available
                  else "无可用驱动实现")
        raise DriverNotFoundError(app_type, version, platform,
                                  algorithm_type=requested, reason=reason)

    def get_by_key(
        self, app_type: str, version: str, platform: DevicePlatform,
        algorithm_type: Optional[str] = None,
    ) -> Optional[DriverEntry]:
        """查一个条目（不降级），返回原始 entry

        algorithm_type 缺省时保持历史三元组查询（优先 ANY 算法条目，否则匹配
        该 app/version/platform 下的首个条目）。
        """
        if algorithm_type is not None:
            return self._table.get((normalize_algorithm_type(algorithm_type),
                                    app_type, version, platform))
        matches = [
            (algo, entry)
            for (algo, app, v, p), entry in self._table.items()
            if app == app_type and v == version and p == platform
        ]
        if not matches:
            return None
        matches.sort(key=lambda item: (item[0] != ALGORITHM_ANY, item[0]))
        return matches[0][1]

    def list_drivers(self) -> list[dict]:
        """列出所有已注册驱动（供管理界面/调试）"""
        with self._lock:
            return [entry.to_dict() for entry in self._table.values()]

    def get_driver_classes(self) -> list[type]:
        """返回已注册的驱动类，供运行时统一实例化。"""
        with self._lock:
            return [entry.driver_cls for entry in self._table.values()]

    def list_available(self, platform: Optional[DevicePlatform] = None) -> list[dict]:
        """列出可用驱动"""
        with self._lock:
            return [
                entry.to_dict()
                for entry in self._table.values()
                if entry.is_available
                and (platform is None or entry.platform == platform)
            ]

    def is_available(
        self, app_type: str, version: str, platform: DevicePlatform,
        algorithm_type: Optional[str] = None,
    ) -> bool:
        """检查驱动是否可用"""
        entry = self.get_by_key(app_type, version, platform,
                                algorithm_type=algorithm_type)
        return entry is not None and entry.is_available


# —— 模块级单例 ——

driver_registry = DriverRegistry()


def register_driver(driver_cls=None, *, registry: DriverRegistry = None):
    """装饰器：注册驱动到注册表

    用法:
        @register_driver
        class MyDriver(AppDriver): ...

        @register_driver(registry=custom_registry)
        class MyDriver(AppDriver): ...
    """
    reg = registry or driver_registry

    def _wrap(cls):
        return reg.register(cls)

    if driver_cls is not None:
        # 无参数装饰器: @register_driver
        return _wrap(driver_cls)
    # 带参数装饰器: @register_driver(registry=...)
    return _wrap
