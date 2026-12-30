# -*- coding: utf-8 -*-
"""设备 Command 应用服务（写侧）

把原 DeviceCrudService 的写操作（create/update/delete/scan/test/stop_test/health_check）
拆分到独立的 DeviceCommandService。
- 不再依赖 request 对象，改为接收 dict 参数
- 返回 dict（{success, message, data, code}），由 servicer 层包装为 gRPC 响应
- 设备扫描/测试逻辑中调用本地的 device_driver_factory（device_service 已有）
"""
import logging
import threading
from typing import Optional

from shared.utils.query_utils import now_cst
from shared.utils.log_handler import log_not_emit, log_and_emit
from api_gateway.application.services.stats_cache import refresh_stats_cache
from device_service.domain.repositories import DeviceRepositoryInterface
from shared.config.query_constants import QueryConstants
from shared.models.common_enums import DeviceStatusEventType, DeviceType

logger = logging.getLogger(__name__)

# 唤醒前在线探测超时（秒）；驱动扫描底层 adb/hdc 子进程无内建超时，超时按读取失败降级
_WAKEUP_ONLINE_PROBE_TIMEOUT_SECONDS = 5

# 健康检查每批落库的设备数（INT-2258）：状态更新一次提交 + 状态事件一次提交，
# 避免逐设备独立事务把批量检查放大成数百次 commit。
_HEALTH_CHECK_BATCH_SIZE = 50


class DeviceCommandService:
    """设备 Command 应用服务（写侧）"""

    def __init__(self, repo: DeviceRepositoryInterface = None):
        if repo is None:
            from device_service.infrastructure.persistence.device_repository import device_repository
            repo = device_repository
        self.repo = repo

    @staticmethod
    def _log(level, content, task_id=None, test_case_id=None, api_id=None,
             category='execution', module='TestDevice', source='backend', **kwargs):
        log_not_emit(
            level=level,
            module=module,
            content=content,
            category=category,
            source=source,
            task_id=task_id,
            api_id=api_id,
            test_case_id=test_case_id,
            **kwargs
        )

    # ========== 写操作 ==========

    def create(self, data: dict) -> dict:
        """注册新设备（含设备扫描在线检查）"""
        # 算法关联守卫（1b63be8a9 评审 P1）：新增设备必须关联至少一个算法
        from shared.utils.algorithm_association import (
            AlgorithmExistenceCheckError,
            validate_algorithm_types_exist,
        )
        try:
            algorithms, algo_err = validate_algorithm_types_exist(
                data.get('supported_algorithms'), 'supported_algorithms', '注册设备')
        except AlgorithmExistenceCheckError as e:
            return {'success': False, 'message': str(e), 'data': None, 'code': 503}
        if algo_err:
            return {'success': False, 'message': algo_err, 'data': None, 'code': 400}
        data = dict(data)
        data['supported_algorithms'] = algorithms

        try:
            new_device = self.repo.create_device(data)

            try:
                refresh_stats_cache()
            except Exception:
                logger.debug("创建设备后刷新统计缓存失败", exc_info=True)

            # 创建设备后立即检查设备是否在线
            try:
                from device_service.infrastructure.drivers.driver_factory import device_driver_factory
                driver = device_driver_factory.get_driver_by_system(new_device.system)
                if driver:
                    online_devices = driver.scan()
                    serial_number = new_device.serial_number
                    if serial_number:
                        for online_device in online_devices:
                            if online_device['serial'] == serial_number:
                                self.repo.update_device_status(
                                    new_device.id, 'online', now_cst()
                                )
                                break
            except Exception as scan_error:
                log_not_emit('ERROR', 'device_controller',
                             f'扫描设备状态失败: {scan_error}', category='device')

            return {
                'success': True,
                'message': '设备注册成功',
                'data': {'id': new_device.id},
                'code': 201,
            }
        except Exception as e:
            return {'success': False, 'message': str(e), 'data': None, 'code': 400}

    def update(self, device_id: int, data: dict) -> dict:
        """更新设备信息"""
        device = self.repo.get_device(device_id)
        if not device:
            return {'success': False, 'message': '未找到设备', 'data': None, 'code': 404}

        try:
            validated_dict = {k: v for k, v in data.items() if v is not None}
            # 更新显式携带 supported_algorithms 时校验非空与算法存在性（缺失=不改）
            if 'supported_algorithms' in validated_dict:
                from shared.utils.algorithm_association import (
                    AlgorithmExistenceCheckError,
                    validate_algorithm_types_exist,
                )
                try:
                    algorithms, algo_err = validate_algorithm_types_exist(
                        validated_dict.get('supported_algorithms'),
                        'supported_algorithms', '更新设备')
                except AlgorithmExistenceCheckError as e:
                    return {'success': False, 'message': str(e),
                            'data': None, 'code': 503}
                if algo_err:
                    return {'success': False, 'message': algo_err,
                            'data': None, 'code': 400}
                validated_dict['supported_algorithms'] = algorithms
            updated = self.repo.update_device(device_id, validated_dict)
            if not updated:
                return {'success': False, 'message': '未找到设备', 'data': None, 'code': 404}
            return {'success': True, 'message': '设备信息更新成功', 'data': None, 'code': 200}
        except Exception as e:
            return {'success': False, 'message': str(e), 'data': None, 'code': 400}

    def delete(self, device_id: int) -> dict:
        """软删除设备（含引用检查 TaskDevice）"""
        device = self.repo.get_device(device_id)
        if not device:
            return {'success': False, 'message': '未找到设备', 'data': None, 'code': 404}

        if self.repo.check_device_in_tasks(device_id):
            return {
                'success': False,
                'message': '该设备已关联测试任务，无法删除',
                'data': None,
                'code': 400,
            }

        try:
            self.repo.delete_device_tags(device_id)
            self.repo.delete_device(device_id)

            try:
                refresh_stats_cache()
            except Exception:
                logger.debug("删除设备后刷新统计缓存失败 device_id=%s", device_id, exc_info=True)

            return {
                'success': True,
                'message': '设备已删除 (逻辑删除)',
                'data': None,
                'code': 200,
            }
        except Exception as e:
            return {'success': False, 'message': str(e), 'data': None, 'code': 400}

    def scan(self) -> dict:
        """扫描物理设备（Android/iOS/HarmonyOS）"""
        from device_service.infrastructure.drivers.driver_factory import device_driver_factory

        all_devices = []

        # 1. 扫描 Android
        android_driver = device_driver_factory.get_driver_by_system('Android')
        if android_driver:
            original_mock_mode = getattr(android_driver, '_mock_mode', False)
            if hasattr(android_driver, '_mock_mode'):
                android_driver._mock_mode = False
            all_devices.extend(android_driver.scan())
            if hasattr(android_driver, '_mock_mode'):
                android_driver._mock_mode = original_mock_mode

        # 2. 扫描 iOS
        ios_driver = device_driver_factory.get_driver_by_system('iOS')
        if ios_driver:
            original_mock_mode = getattr(ios_driver, '_mock_mode', False)
            if hasattr(ios_driver, '_mock_mode'):
                ios_driver._mock_mode = False
            all_devices.extend(ios_driver.scan())
            if hasattr(ios_driver, '_mock_mode'):
                ios_driver._mock_mode = original_mock_mode

        # 3. 扫描 HarmonyOS
        harmony_driver = device_driver_factory.get_driver_by_system('HarmonyOS')
        if harmony_driver:
            original_mock_mode = getattr(harmony_driver, '_mock_mode', False)
            if hasattr(harmony_driver, '_mock_mode'):
                harmony_driver._mock_mode = False
            all_devices.extend(harmony_driver.scan())
            if hasattr(harmony_driver, '_mock_mode'):
                harmony_driver._mock_mode = original_mock_mode

        if not all_devices and device_driver_factory.get_mock_mode():
            all_devices = [
                {"serial": "mock-android-1", "model": "Mock Android Device", "system": "Android", "status": "online"},
                {"serial": "mock-ios-1", "model": "Mock iPhone (iPhone15,2)", "system": "iOS", "status": "online"},
                {"serial": "mock-harmony-1", "model": "Mock HarmonyOS Device", "system": "HarmonyOS", "status": "online"}
            ]

        registered_serials = set(self.repo.get_all_device_serials())
        for device in all_devices:
            # is_registered 仅作展示：有 serial 且在未删除设备里出现过即为已注册（INT-2185）。
            # 它不约束添加动作——serial 不唯一（同一物理机可多次登记不同配置/用例），
            # 扫描行始终可「添加」，不做「已添加」拦截。
            serial = device.get('serial')
            device['is_registered'] = bool(serial) and serial in registered_serials
            device['id'] = device.get('serial')
            device['name'] = f"{device['system']} {device['model']}"
            # 扫描源只产出实体设备，登记类型固定 physical（三值枚举
            # physical/http_api/websocket_api 之一，与执行路由口径一致）。
            # 此前写死 'phone' 与枚举不符，登记后设备只能按「未知」展示（INT-2643）。
            device['type'] = DeviceType.PHYSICAL.value
            device['system_version'] = device.get('system_version') or 'Unknown'
            device['app_name'] = device.get('app_name') or 'Default App'
            device['app_version'] = device.get('app_version') or '1.0.0'
            device['ip'] = device.get('ip', '')

        return {
            'success': True,
            'message': f'成功扫描到 {len(all_devices)} 个在线设备',
            'data': all_devices,
            'code': 200,
        }

    @staticmethod
    def _probe_device_online(device) -> Optional[bool]:
        """发送唤醒指令前探测设备在线状态（INT-164，驱动实时扫描判定）。

        Returns:
            True/False: 扫描结果判定在线/离线
            None: 探测不可用（无驱动/无可探测标识/异常/超时），
                  调用方降级为原 fire-and-forget 行为照发指令，
                  不因在线状态读取故障阻塞唤醒主流程
        """
        try:
            from device_service.infrastructure.drivers.driver_factory import device_driver_factory
            driver = device_driver_factory.get_driver_by_system(device.system)
            if not driver:
                return None
            target = str(device.serial_number or device.ip or '').strip()
            if not target:
                return None

            scan_results: list = []
            scan_errors: list = []

            def _scan():
                try:
                    scan_results.append(driver.scan())
                except Exception as exc:
                    scan_errors.append(exc)

            # 驱动扫描底层 adb/hdc 子进程无内建超时，守护线程 + join 超时兜底：
            # 卡死的扫描不阻塞唤醒主流程，超时按读取失败降级
            probe_thread = threading.Thread(target=_scan, name='wakeup-online-probe', daemon=True)
            probe_thread.start()
            probe_thread.join(timeout=_WAKEUP_ONLINE_PROBE_TIMEOUT_SECONDS)
            if probe_thread.is_alive():
                logger.warning(
                    "唤醒前在线探测超时(%ss) device_id=%s system=%s",
                    _WAKEUP_ONLINE_PROBE_TIMEOUT_SECONDS, device.id, device.system,
                )
                return None
            if scan_errors:
                # 扫描异常须显式上抛交由外层降级，否则空结果会被误判为离线
                raise scan_errors[0]

            for online_device in (scan_results[0] if scan_results else []):
                if str(online_device.get('serial') or '').strip() == target:
                    return True
            return False
        except Exception:
            logger.warning(
                "唤醒前在线探测失败，降级为照发指令 device_id=%s", device.id, exc_info=True,
            )
            return None

    def test(self, device_id: int) -> dict:
        """测试设备（唤醒）"""
        device = self.repo.get_device(device_id)
        if not device:
            return {'success': False, 'message': '未找到设备', 'data': None, 'code': 404}

        # INT-164 口径（方案1）：发送前查在线状态，离线直接返回业务性失败、不发指令；
        # 探测不可用（无驱动/无标识/异常/超时）降级为原 fire-and-forget 行为照发
        if self._probe_device_online(device) is False:
            self._log(
                level='WARNING',
                category='DeviceTest',
                source=f'Device:{device.name}',
                content=f"设备离线，拒绝发送唤醒指令: {device.name}",
                device_id=device.id,
            )
            return {
                'success': False,
                'message': '设备离线，无法发送唤醒指令',
                'data': {'id': device.id, 'status': device.status},
                'code': 400,
            }

        try:
            from device_service.infrastructure.drivers.driver_factory import device_driver_factory
            driver = device_driver_factory.get_driver_for_device(device.system, keywords=device.keywords)
            if driver:
                driver.unlock(device.serial_number or device.ip)

            wakeup_cmd = "input keyevent KEYCODE_WAKEUP" if device.system == 'Android' else "wake screen"

            self._log(
                level='INFO',
                category='DeviceTest',
                source=f'Device:{device.name}',
                content=f"正在尝试唤醒设备: {device.name}, 发送指令: {wakeup_cmd}",
                device_id=device.id
            )

            return {
                'success': True,
                'message': '唤醒指令已发送，正在测试',
                'data': {'id': device.id, 'status': device.status, 'wakeup_command': wakeup_cmd},
                'code': 200,
            }
        except Exception as e:
            logger.exception("唤醒设备测试失败 device_id=%s", device_id)
            return {'success': False, 'message': f'唤醒测试失败: {e}', 'data': None, 'code': 400}

    def stop_test(self, device_id: int) -> dict:
        """停止测试"""
        device = self.repo.get_device(device_id)
        if not device:
            return {'success': False, 'message': '未找到设备', 'data': None, 'code': 404}

        return {
            'success': True,
            'message': '测试已停止',
            'data': {'id': device.id, 'status': device.status},
            'code': 200,
        }

    @staticmethod
    def _collect_health_metrics(device_data: dict) -> dict:
        """采集健康检查性能指标（INT-1578）；任何异常都降级为空 dict。

        与监控线程共用同一个采集函数（``collect_device_metrics``），单点实现。
        """
        serial_number = device_data.get('serial_number')
        if not serial_number:
            return {}
        try:
            from device_service.infrastructure.drivers.device_metrics_collector import (
                collect_device_metrics,
            )
            return collect_device_metrics(device_data.get('system'), serial_number)
        except Exception:
            logger.debug(
                "健康检查指标采集失败 device_id=%s", device_data.get('id'), exc_info=True)
            return {}

    @staticmethod
    def _system_key(system) -> str:
        """设备 system 归一键（驱动工厂按大小写/别名匹配，分组时同样归一）。"""
        return (system or '').strip().lower()

    @staticmethod
    def _scan_driver_serials(driver, system: str) -> set:
        """对单个驱动做一次全量扫描，返回在线 serial 集合；异常降级为空集合。

        scan() 本身即全量扫描（adb/hdc 子进程），因此一次健康检查里必须按驱动复用结果，
        不能每台设备各扫一遍（INT-2258）。扫描期间临时关闭 mock 模式（原行为）。
        """
        has_mock_mode = hasattr(driver, '_mock_mode')
        original_mock_mode = getattr(driver, '_mock_mode', False)
        try:
            if has_mock_mode:
                driver._mock_mode = False
            online_devices = driver.scan() or []
        except Exception as scan_error:
            logger.debug("健康检查扫描 system=%s 时发生异常 error=%s", system, scan_error,
                         exc_info=True)
            return set()
        finally:
            if has_mock_mode:
                driver._mock_mode = original_mock_mode
        return {d['serial'] for d in online_devices
                if isinstance(d, dict) and d.get('serial')}

    def _scan_online_serials(self, devices: list, factory) -> dict:
        """按 system 分组扫描一次，返回 ``{system 归一键: 在线 serial 集合}``。

        每个驱动实例只扫描一次；映射到同一驱动的不同 system 写法共用结果。
        """
        serials_by_system = {}
        scanned_by_driver = {}
        for device_data in devices:
            key = self._system_key(device_data.get('system'))
            if key in serials_by_system:
                continue
            driver = factory.get_driver_by_system(device_data.get('system'))
            if driver is None:
                serials_by_system[key] = set()
                continue
            driver_key = id(driver)
            if driver_key not in scanned_by_driver:
                scanned_by_driver[driver_key] = self._scan_driver_serials(
                    driver, device_data.get('system'))
            serials_by_system[key] = scanned_by_driver[driver_key]
        return serials_by_system

    @staticmethod
    def _is_device_online(device_data: dict, online_serials: set) -> bool:
        serial_number = device_data.get('serial_number')
        return bool(serial_number) and serial_number in online_serials

    def _load_health_check_devices(self, device_ids: list) -> list:
        """取本次健康检查的目标设备。

        显式传入 ID 时只处理这些设备；为空时沿用接口契约「不传则检查所有设备」
        （``POST /test-devices/health-check``，监控线程内部也走这条全量路径）。
        """
        if not device_ids:
            result = self.repo.list_devices(page=1, per_page=QueryConstants.UNLIMITED_PAGE_SIZE)
            return result['items']
        devices = []
        for did in device_ids:
            d = self.repo.get_device(did)
            if d:
                devices.append(d.to_dict())
        return devices

    def health_check(self, device_ids: list = None) -> dict:
        """批量健康检查（每次结果落状态历史事件并发布 DEVICE_EVENTS，INT-80）。

        INT-2258 性能口径：删除逐设备人为随机等待；同一 system 的驱动只做一次
        全量 scan 并复用在线 serial 集合；状态更新与状态事件按 ``_HEALTH_CHECK_BATCH_SIZE``
        分批提交（每批各一次事务），批量检查不再产生每设备多次独立 commit。
        """
        from device_service.infrastructure.drivers.driver_factory import device_driver_factory
        from device_service.application.services.device_monitor_service import device_monitor_service

        devices = self._load_health_check_devices(device_ids)
        if not devices:
            return {'success': True, 'message': '没有可检查的设备', 'data': [], 'code': 200}

        online_serials_by_system = self._scan_online_serials(devices, device_driver_factory)

        health_results = []
        for start in range(0, len(devices), _HEALTH_CHECK_BATCH_SIZE):
            batch = devices[start:start + _HEALTH_CHECK_BATCH_SIZE]
            status_updates = []
            status_events = []

            for device_data in batch:
                is_online = self._is_device_online(
                    device_data,
                    online_serials_by_system.get(
                        self._system_key(device_data.get('system')), set()),
                )
                new_status = (
                    DeviceStatusEventType.ONLINE.value if is_online
                    else DeviceStatusEventType.OFFLINE.value
                )
                old_status = device_data.get('status')
                status_updates.append({
                    'id': device_data['id'],
                    'status': new_status,
                    'last_online_at': now_cst() if is_online else None,
                })

                # 状态历史事件落库 + DEVICE_EVENTS 发布（INT-80；INT-69 收敛至单一 EventBus 链路）
                detail = {'serial_number': device_data.get('serial_number')}
                if is_online:
                    # INT-1578：在线设备补充采集 cpu/memory/battery，写入同一条 health_check 事件的
                    # detail.metrics（采不到就不写该键；采集失败不影响 is_online 与整体成功）
                    metrics = self._collect_health_metrics(device_data)
                    if metrics:
                        detail['metrics'] = metrics
                status_events.append({
                    'device_id': device_data['id'],
                    'event_type': DeviceStatusEventType.HEALTH_CHECK.value,
                    'from_status': old_status,
                    'to_status': new_status,
                    'source': 'health_check',
                    'success': is_online,
                    'detail': detail,
                })
                if new_status != old_status:
                    status_events.append({
                        'device_id': device_data['id'],
                        'event_type': new_status,
                        'from_status': old_status,
                        'to_status': new_status,
                        'source': 'health_check',
                        'success': is_online,
                        'detail': {'serial_number': device_data.get('serial_number')},
                    })

                health_results.append({
                    'id': device_data['id'],
                    'name': device_data['name'],
                    'status': new_status,
                    'last_online_at': now_cst().isoformat() if is_online else None,
                    'model': device_data.get('model'),
                    'system': device_data.get('system'),
                })

            self.repo.update_device_statuses(status_updates)
            device_monitor_service.record_status_events(status_events)

        return {
            'success': True,
            'message': f'成功完成 {len(health_results)} 个设备的健康检查',
            'data': health_results,
            'code': 200,
        }


# 模块级实例
device_command_service = DeviceCommandService()
