"""
Redis Pub/Sub 与 KV 封装 - 共享层
用于服务间 WebSocket 推送解耦，以及跨服务状态共享（如异步任务进度）。

各子服务（task_service / e2e_test_service / api_test_service）无 SocketIO 实例，
通过 Redis PubSub 发布日志/进度，由 api_gateway 订阅后转发给前端 WebSocket。
"""
import redis
import json
import logging
import threading
from enum import Enum

from shared.infrastructure.config import BaseConfig

logger = logging.getLogger(__name__)


# ========== 事件总线枚举 ==========

class EventChannel(str, Enum):
    """Redis 事件总线频道枚举 — 禁止裸字符串

    频道名统一带环境前缀 BaseConfig.EVENT_CHANNEL_PREFIX（默认空）：
    真实库栈（real_stack.py 启动时设置 real_）订阅/发布到 real_task_events 等，
    与 5000 段开发栈（前缀为空）在共享 Redis pub/sub 上按命名空间隔离，
    避免测试栈事件被真实栈 SSE 转发（INT-1235 / INT-1227）。
    发布与订阅必须走同一枚举，前缀不一致会丢事件。
    """
    TASK_EVENTS = BaseConfig.EVENT_CHANNEL_PREFIX + 'task_events'          # 任务级事件（创建/完成/停止）
    CASE_EVENTS = BaseConfig.EVENT_CHANNEL_PREFIX + 'case_events'         # 用例级事件（执行完成/评估完成）
    DEVICE_EVENTS = BaseConfig.EVENT_CHANNEL_PREFIX + 'device_events'     # 设备状态变更事件
    REPORT_EVENTS = BaseConfig.EVENT_CHANNEL_PREFIX + 'report_events'    # 报告生成事件
    CONFIG_EVENTS = BaseConfig.EVENT_CHANNEL_PREFIX + 'config_events'     # 配置变更事件（维度 CRUD 等）
    ANALYSIS_EVENTS = BaseConfig.EVENT_CHANNEL_PREFIX + 'analysis_events'  # LLM 分析状态事件


class EventType(str, Enum):
    """事件类型枚举 — 各服务发布事件时必须使用此枚举"""
    # 任务级
    TASK_CREATED = 'task_created'
    TASK_COMPLETED = 'task_completed'
    TASK_FAILED = 'task_failed'
    TASK_STOPPED = 'task_stopped'
    TASK_IMPORTED = 'task_imported'
    # 任务级实时推送（api_gateway 订阅 TASK_EVENTS 转发前端 Socket.IO/SSE）
    TASK_LOG = 'task_log'                # 日志推送（log_handler 统一经 EventBus 发布）
    TASK_PROGRESS = 'task_progress'      # 任务进度推送（event_manager）
    IMPORT_PROGRESS = 'import_progress'  # 数据导入进度推送（INT-25）
    TASK_ALERT = 'task_alert'            # 任务告警推送（error_alert 事件）
    # 用例级
    CASE_EXECUTION_COMPLETED = 'case_execution_completed'
    CASE_EVALUATION_COMPLETED = 'case_evaluation_completed'
    CASE_EVALUATION_CANCELLED = 'case_evaluation_cancelled'  # 评估取消审计（INT-308：执行中删除用例/任务停止联动取消评估）
    CASE_REMOVED = 'case_removed'  # 用例移除审计（INT-305：执行详情模态窗删除用例，操作人/阶段语义随 payload）
    CASE_FAILED = 'case_failed'
    CASE_BATCH_ACTION_COMPLETED = 'case_batch_action_completed'  # 用例批量操作完成/异步提交（INT-75）
    # 设备级
    DEVICE_STATUS_CHANGED = 'device_status_changed'
    # 报告级
    REPORT_GENERATED = 'report_generated'
    SECONDARY_COMPARE_GENERATED = 'secondary_compare_generated'  # 二次对比报告生成
    # LLM 分析级（analysis_service → api_gateway 前端推送）
    ANALYSIS_STATUS_CHANGED = 'analysis_status_changed'  # 分析状态/结论变更
    ANALYSIS_COMPLETED = 'analysis_completed'
    ANALYSIS_FAILED = 'analysis_failed'
    # Realtime 流式双通道（INT-61 新增）
    REALTIME_FRAME = 'realtime_frame'
    REALTIME_SUMMARY = 'realtime_summary'
    # 配置级
    DIMENSION_CONFIG_CHANGED = 'dimension_config_changed'
    API_CONFIG_CHANGED = 'api_config_changed'          # 被测 API 配置变更（UC-0901）
    SPL_MAPPING_CONFIG_CHANGED = 'spl_mapping_config_changed'  # API RMS→SPL 映射变更（UC-0902）
    LABORATORY_CONFIG_CHANGED = 'laboratory_config_changed'  # 实验室配置变更（INT-493/INT-537）
    SYSTEM_OPTION_CHANGED = 'system_option_changed'    # 系统选项 KV 变更（INT-620）


# ========== Redis Pub/Sub 封装 ==========

class RedisPubSub:
    _instance = None

    def __new__(cls, redis_url=None):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            redis_url = redis_url or BaseConfig.REDIS_URL
            cls._instance.redis_client = redis.from_url(redis_url)
        return cls._instance

    def publish(self, channel, message):
        self.redis_client.publish(channel, json.dumps(message, ensure_ascii=False))

    def subscribe(self, channels, callback):
        """订阅 Redis 频道，监听消息并回调。带自动重连。

        阻塞方法，应在后台线程中调用。Redis 断开后等待 3 秒重连。
        """
        import time
        while True:
            try:
                pubsub = self.redis_client.pubsub()
                pubsub.subscribe(channels)
                for message in pubsub.listen():
                    if message['type'] == 'message':
                        channel = message['channel']
                        if isinstance(channel, bytes):
                            channel = channel.decode('utf-8')
                        data = json.loads(message['data'])
                        callback(channel, data)
            except Exception as e:
                print(f"[RedisPubSub] connection lost: {e}, retrying in 3s...", flush=True)
                time.sleep(3)


def create_blocking_redis_client(redis_url=None):
    """创建阻塞命令（BRPOP/BLPOP 等）专用 Redis 客户端

    redis-py 8.x 起 socket_timeout 默认为 5s：当阻塞等待时长 >= socket_timeout 时，
    客户端读超时会先于命令超时触发，抛出 "Timeout reading from socket"。
    阻塞客户端必须将 socket_timeout 设为 None，等待时长由命令自身的 timeout 参数控制。
    """
    return redis.from_url(redis_url or BaseConfig.REDIS_URL, socket_timeout=None)


# ========== 事件总线 ==========

class EventBus:
    """跨服务事件总线（基于 Redis Pub/Sub）

    各服务完成操作后发布事件，消费方订阅处理，实现服务间解耦。
    替代 gRPC 同步回传，支持故障降级（Redis 不可用时只打日志不阻塞业务）。

    用法:
        # 发布事件
        EventBus().publish(EventChannel.CASE_EVENTS, EventType.CASE_EVALUATION_COMPLETED, {
            'task_id': 123, 'test_case_id': 'abc', 'result_id': 456, 'success': True
        })

        # 订阅事件（在后台线程中调用）
        EventBus().subscribe_events(
            EventChannel.CASE_EVENTS,
            {EventType.CASE_EVALUATION_COMPLETED: on_case_evaluated},
        )
    """

    def __init__(self, redis_url=None):
        self._pubsub = RedisPubSub(redis_url)

    @property
    def _client(self):
        """获取 Redis 客户端（复用 RedisPubSub 单例连接）"""
        return self._pubsub.redis_client

    def publish(self, channel: EventChannel, event_type: EventType, payload: dict) -> None:
        """发布领域事件到指定频道

        Args:
            channel: 事件频道（EventChannel 枚举）
            event_type: 事件类型（EventType 枚举）
            payload: 事件数据 dict
        """
        message = {
            'event_type': event_type.value,
            'payload': payload,
        }
        try:
            self._pubsub.publish(channel.value, message)
        except Exception as e:
            logger.warning(f"[EventBus] 发布事件 {event_type.value} 到 {channel.value} 失败: {e}")

    def subscribe_events(self, channel: EventChannel, handlers: dict) -> None:
        """订阅指定频道的事件，按 event_type 分发到不同 handler

        阻塞方法，应在后台线程中调用。

        Args:
            channel: 事件频道（EventChannel 枚举）
            handlers: {EventType: callback(payload_dict)} 映射
        """
        import time
        handler_map = {et.value: cb for et, cb in handlers.items()}
        while True:
            try:
                pubsub = self._client.pubsub()
                pubsub.subscribe(channel.value)
                for message in pubsub.listen():
                    if message['type'] != 'message':
                        continue
                    try:
                        data = json.loads(message['data'])
                        event_type = data.get('event_type', '')
                        payload = data.get('payload', {})
                        handler = handler_map.get(event_type)
                        if handler:
                            handler(payload)
                    except Exception as e:
                        logger.error(f"[EventBus] 处理 {channel.value} 事件异常: {e}")
            except Exception as e:
                logger.warning(f"[EventBus] {channel.value} 连接断开: {e}，3秒后重连")
                time.sleep(3)

    def start_subscriber(self, channel: EventChannel, handlers: dict, name: str = None) -> threading.Thread:
        """在后台线程中启动事件订阅

        Args:
            channel: 事件频道
            handlers: {EventType: callback(payload_dict)} 映射
            name: 线程名

        Returns:
            启动的后台线程
        """
        thread = threading.Thread(
            target=self.subscribe_events,
            args=(channel, handlers),
            name=name or f'EventSub-{channel.value}',
            daemon=True,
        )
        thread.start()
        return thread


class RedisStore:
    """跨服务共享的 Redis KV 存储（替代进程内 dict）。

    用于异步任务状态等需要跨进程读取的临时数据。
    每条记录用 HASH 存储，字段对应任务进度字段。
    自带 TTL，避免内存泄漏。
    """
    _instance = None

    def __new__(cls, redis_url=None):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            redis_url = redis_url or BaseConfig.REDIS_URL
            cls._instance.redis_client = redis.from_url(redis_url)
        return cls._instance

    def save_task(self, key: str, fields: dict, ttl_seconds: int = 86400) -> None:
        """保存任务进度字段（HASH）。ttl_seconds=0 表示不过期。"""
        if not fields:
            return
        pipe = self.redis_client.pipeline()
        pipe.hset(key, mapping={k: json.dumps(v, ensure_ascii=False) for k, v in fields.items()})
        if ttl_seconds > 0:
            pipe.expire(key, ttl_seconds)
        pipe.execute()

    def load_task(self, key: str) -> dict:
        """读取任务进度字段，自动反 JSON。key 不存在返回空 dict。"""
        raw = self.redis_client.hgetall(key)
        if not raw:
            return {}
        result = {}
        for k, v in raw.items():
            if isinstance(k, bytes):
                k = k.decode('utf-8')
            if isinstance(v, bytes):
                v = v.decode('utf-8')
            try:
                result[k] = json.loads(v)
            except Exception:
                result[k] = v
        return result

    def remove_fields(self, key: str, *fields: str) -> None:
        """删除 HASH 中指定字段（HDEL，字段级删除而非整体覆盖）。

        最后一个字段被删后 Redis 自动移除整个 key。key 不存在时无操作。
        多段共用一个 HASH 键、各自移除自己字段时必须用本方法，
        load → 修改 → save_task 的覆盖写会因 HSET 合并语义丢不掉旧字段。
        """
        if not fields:
            return
        self.redis_client.hdel(key, *fields)

    def delete_task(self, key: str) -> None:
        self.redis_client.delete(key)

    def scan_keys(self, pattern: str, count: int = 500) -> list:
        """按 pattern SCAN 迭代匹配的 key（非阻塞，替代 KEYS）；Redis 异常时返回空列表。"""
        keys = []
        try:
            for k in self.redis_client.scan_iter(match=pattern, count=count):
                keys.append(k.decode('utf-8') if isinstance(k, bytes) else k)
        except Exception as e:
            logger.warning("SCAN %s 失败: %s", pattern, e)
        return keys

