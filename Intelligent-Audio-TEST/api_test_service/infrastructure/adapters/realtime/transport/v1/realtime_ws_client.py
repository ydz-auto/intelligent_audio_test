# -*- coding: utf-8 -*-
"""Realtime 厂商 WebSocket 客户端（INT-61）— 基础设施层

INT-1168 / INT-2079 迁移：原厂商 WS 传输包文件迁入
adapters/realtime/transport/v1/（传输层收拢，与 http_client 同属连接形态分区）。

与设计文档 RealtimeAPIAdapter 对称的实例内闭环实现：WS 长连接跨多轮保持，
后台接收线程 → 阻塞事件队列，executor 在执行线程中 recv() 取归一化事件。

- 厂商事件协议默认 OpenAI Realtime（session.update / input_audio_buffer.append /
  response.audio.delta ...），归一化映射见 _EVENT_TYPE_MAP；
  executor 与前端只消费 RealtimeFrameType，不接触厂商字段。
- 帧记录实时写入（不等回复结束），最终聚合经 output 属性按需读取。
- event_listener：executor 注入的帧回调（双通道 frame 推送入口），
  在执行线程的 recv() 中触发，无跨线程竞争。
"""
from __future__ import annotations

import base64
import json
import logging
import queue
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from shared.models.common_enums import RealtimeFrameType, RealtimeRoundMode
from api_test_service.infrastructure.adapters.common.proxy_utils import websocket_proxy_kwargs

logger = logging.getLogger(__name__)

# 原始 WS 事件日志（永久保留）：排查厂商事件时序 / 鉴权 / 打断漏检的第一手证据。
# 音频 base64 等长字段只记长度，单条整体截断，避免逐帧刷爆日志。
_RAW_EVENT_LOG_MAX_CHARS = 800


def _safe_ws_url(url: str) -> str:
    """日志用 URL：去掉 query（部分厂商把密钥放在 URL 参数里）。"""
    return str(url or '').split('?', 1)[0]


def _compact_event_for_log(event: dict) -> str:
    """原始事件压成单行日志：长字符串（音频 base64 等）只留长度。"""

    def _shrink(value):
        if isinstance(value, dict):
            return {k: _shrink(v) for k, v in value.items()}
        if isinstance(value, list):
            return [_shrink(v) for v in value]
        if isinstance(value, (bytes, bytearray)):
            return f'<bytes {len(value)}B>'
        if isinstance(value, str) and len(value) > 128:
            return f'<str {len(value)} chars>'
        return value

    try:
        text = json.dumps(_shrink(event), ensure_ascii=False, default=str)
    except Exception:
        text = str(event)
    if len(text) > _RAW_EVENT_LOG_MAX_CHARS:
        text = text[:_RAW_EVENT_LOG_MAX_CHARS] + f'...<truncated {len(text) - _RAW_EVENT_LOG_MAX_CHARS} chars>'
    return text


# 厂商原始事件类型 → 归一化帧类型（默认 OpenAI Realtime 事件协议，防腐层映射表）
_EVENT_TYPE_MAP = {
    'session.created': RealtimeFrameType.SESSION_CREATED,
    'session.updated': RealtimeFrameType.SESSION_UPDATED,
    'response.audio.delta': RealtimeFrameType.AI_AUDIO_DELTA,
    'response.audio.done': RealtimeFrameType.AI_AUDIO_DONE,
    'response.done': RealtimeFrameType.AI_AUDIO_DONE,
    'response.text.delta': RealtimeFrameType.AI_TEXT_DELTA,
    'response.text.done': RealtimeFrameType.AI_TEXT_DONE,
    # OpenAI/Qwen 音频模型（如 qwen-audio-realtime）的回复文本走 audio_transcript 事件
    'response.audio_transcript.delta': RealtimeFrameType.AI_TEXT_DELTA,
    'response.audio_transcript.done': RealtimeFrameType.AI_TEXT_DONE,
    'input_audio_buffer.speech_started': RealtimeFrameType.USER_SPEECH_STARTED,
    'input_audio_buffer.speech_stopped': RealtimeFrameType.USER_SPEECH_STOPPED,
    'response.cancelled': RealtimeFrameType.RESPONSE_CANCELLED,
    'error': RealtimeFrameType.ERROR,
    'input_audio_buffer.committed': RealtimeFrameType.INPUT_COMMITTED,
}


class RealtimeFrame:
    """归一化帧记录 {ts, type, payload}"""

    __slots__ = ('ts', 'type', 'payload')

    def __init__(self, ts: float, ftype: str, payload: Any = None):
        self.ts = ts
        self.type = ftype
        self.payload = payload

    def to_dict(self) -> dict:
        return {'ts': self.ts, 'type': self.type, 'payload': self.payload}


def _render_audio_frame(value, context):
    """音频帧模板占位符渲染（支持嵌套 dict / list，只替换字符串叶子）。"""
    if isinstance(value, dict):
        return {k: _render_audio_frame(v, context) for k, v in value.items()}
    if isinstance(value, list):
        return [_render_audio_frame(v, context) for v in value]
    if isinstance(value, str):
        for key, item in (context or {}).items():
            value = value.replace('{{' + str(key) + '}}', str(item))
    return value


class RealtimeWSClient:
    """厂商 Realtime WS 客户端：连接管理 + 接收线程 + 事件归一化 + 帧记录"""

    def __init__(self, url: str, headers: Optional[Dict[str, str]] = None,
                 vendor: str = 'openai',
                 event_listener: Optional[Callable[[dict], None]] = None,
                 chunk_duration_ms: int = 100,
                 proxy_type: Optional[str] = None,
                 proxy_url: Optional[str] = None,
                 audio_frame: Optional[dict] = None):
        self._url = url
        self._headers = headers or {}
        self._vendor = vendor
        self._listener = event_listener
        self._chunk_duration_ms = chunk_duration_ms
        # INT-839：被测 API 网络代理（websocket-client 代理参数注入）
        self._proxy_type = proxy_type
        self._proxy_url = proxy_url
        # WS 音频帧方言（apis.meta.audio_frame）：{"enabled": bool, "template": {...}}；
        # 未配置时走默认 input_audio_buffer.append（OpenAI / Qwen 同形）。
        self._audio_frame = audio_frame if isinstance(audio_frame, dict) else {}
        self._audio_frame_seq = 0

        self._ws = None
        self._event_queue: queue.Queue = queue.Queue()
        self._recv_thread: Optional[threading.Thread] = None
        self._connected = False
        # INT-1177：最近一次握手失败的状态码 / 错误信息（连接前为空，
        # 供适配器按 401/403/429 判定密钥池轮换）
        self._handshake_error_status: Optional[int] = None
        self._handshake_error = ''
        # 首帧确认阶段厂商返回的错误（如并发配额超限），供 executor 透出真实原因
        self.last_error: Optional[str] = None

        # 帧级中间状态（逐帧实时记录）
        self._frames: List[RealtimeFrame] = []
        self._ai_audio_chunks: List[bytes] = []
        # (接收时间戳, 字节数)：AI 音频逐帧到达时间，用于会话级时间轴对齐
        self._ai_audio_marks: List[tuple] = []
        self._ai_text_chunks: List[str] = []
        # 当前回复文本来源（text / audio_transcript）：同回复只取先到来源，避免重复拼接
        self._ai_text_source: Optional[str] = None
        # 按 response.created 分组的回复文本块（同轮多次回复时与 AI 片段顺序对齐）
        self._ai_text_response_chunks: List[str] = []
        # 与文本块同序的回复音频字节数（用于把多次回复映射到 AI 语音片段）
        self._ai_audio_response_sizes: List[int] = []
        self._raw_event_log: List[dict] = []

        # 首帧延迟 / commit 时间戳
        self._first_frame_ts: Optional[float] = None
        self._commit_ts: Optional[float] = None
        self._latency_ms: Optional[int] = None

        # 会话级状态
        self._ai_complete = False
        # 当前回复生命周期：本轮已收到音频 delta、尚未收到 done。
        # 用于过滤跨轮迟到的 done（上一轮 response.done 在下一轮才被消费），
        # 避免其把下一轮误判为「回复已完成」。
        self._response_active = False
        # 当前回复首个 delta 的到达时间（过滤先于本轮回复的迟到 done）
        self._reply_first_ts: Optional[float] = None
        # 本轮回复归属基线：到达时间早于基线的 delta/done 属上一轮回复，
        # 只累计音频、不开启可完成的回复生命周期（厂商事件无 response_id，
        # 只能按到达时间归属）。正常轮在轮开始时建立，打断轮推流期间为
        # inf（暂不认任何回复），commit_input 时落为真实时间戳。
        # None 仅表示「未启用轮次归属」（直连解析/单测旧路径），认全部事件。
        self._reply_gate_ts: Optional[float] = None
        self.barge_in_detected = False
        self.barge_in_latency_ms: Optional[int] = None
        self._speech_started_ts: Optional[float] = None
        # 本轮打断信号（user_speech_started / response_cancelled）到达时刻：
        # 判定「打断之后模型是否真的又有音频」的基准，缺省 None
        self._barge_in_ts: Optional[float] = None

    # ── 连接生命周期 ──
    def connect(self, proxy_type: Optional[str] = None,
                proxy_url: Optional[str] = None) -> bool:
        """建立 WebSocket 连接并启动后台接收线程

        proxy_type / proxy_url（INT-839）：显式入参优先于 __init__ 注入值；
        websocket-client 代理参数经 proxy_utils 分解（与 _call_websocket 同套）。

        INT-1177：WS 握手异常状态码透出 —— WebSocketBadStatusException 的
        status_code 记录到 last_handshake_status（现状吞成 generic Exception
        只返回 False，适配器无从判定密钥池轮换）。
        """
        self._handshake_error_status: Optional[int] = None
        self._handshake_error = ''
        try:
            import websocket  # websocket-client
            ws_proxy_kwargs = websocket_proxy_kwargs(
                proxy_type if proxy_type is not None else self._proxy_type,
                proxy_url if proxy_url is not None else self._proxy_url,
            )
            self._ws = websocket.create_connection(
                self._url, header=self._headers, timeout=10, enable_multithread=True,
                **ws_proxy_kwargs)
            self._connected = True
        except Exception as e:
            # INT-1177：透出握手 HTTP 状态码（401/403/429 → 密钥池轮换判定面）
            self._handshake_error_status = getattr(e, 'status_code', None)
            self._handshake_error = str(e)
            logger.error(f"Realtime WS 连接失败 url={self._url}: {e}")
            self._connected = False
            return False

        self._recv_thread = threading.Thread(
            target=self._recv_loop, name='realtime-ws-recv', daemon=True)
        self._recv_thread.start()
        return True

    def close(self):
        """关闭连接并停止接收线程（幂等）"""
        self._connected = False
        try:
            if self._ws is not None:
                self._ws.close()
        except Exception:
            logger.debug("关闭 Realtime WS 失败", exc_info=True)
        if self._recv_thread is not None:
            self._recv_thread.join(timeout=3)
            self._recv_thread = None
        self._ws = None

    # ── 推送方向（executor → 厂商）──
    def pre_process(self, session_config: Optional[dict] = None,
                    wait_confirm_timeout: float = 10.0,
                    first_frame: Optional[dict] = None) -> bool:
        """发送首帧配置会话，等待 session.updated 确认。

        首帧默认是 ``session.update``（session 配置）；``apis.meta.first_frame``
        配置了模板时由 executor 渲染成完整载荷后经 ``first_frame`` 传入，
        不同协议（如仅建连 payload）可各不相同。
        """
        config = session_config or {}
        self.last_error = None
        self._send_json(first_frame if isinstance(first_frame, dict) else {
            'type': 'session.update',
            'session': config,
        })
        deadline = time.time() + wait_confirm_timeout
        while time.time() < deadline:
            event = self.recv(timeout=1.0)
            if event.get('type') == RealtimeFrameType.SESSION_UPDATED.value:
                return True
            if event.get('type') == RealtimeFrameType.ERROR.value:
                self._record_confirm_error(event)
                return False
            if event.get('type') == RealtimeFrameType.CONNECTION_CLOSED.value:
                if not self.last_error:
                    self._record_confirm_error(event)
                return False
        return False

    def _record_confirm_error(self, event: dict) -> None:
        """记录首帧确认阶段的厂商错误（例如并发配额超限）。

        executor 据此把真实原因拼进异常信息，避免一律显示「session.updated 超时」。
        """
        payload = event.get('payload') or {}
        message = payload.get('message') or event.get('error') or '未知错误'
        code = payload.get('code')
        self.last_error = f"{code} {message}" if code else str(message)
        logger.error("Realtime 会话首帧确认失败: %s", self.last_error)

    def send_audio_chunk(self, pcm_b64: str):
        """推送一个 base64 PCM chunk。

        默认载荷 ``input_audio_buffer.append``；``apis.meta.audio_frame`` 配置了
        模板时按模板渲染（厂商字段名 / 追加 event_id、seq 等差异由配置表达）。
        """
        template = self._audio_frame.get('template') if self._audio_frame.get('enabled') else None
        if isinstance(template, dict) and template:
            self._audio_frame_seq += 1
            now_ms = int(time.time() * 1000)
            payload = _render_audio_frame(template, {
                'audio_b64': pcm_b64,
                'audio': pcm_b64,
                'event_id': f'event_{now_ms}_{self._audio_frame_seq}',
                'seq': self._audio_frame_seq,
                'timestamp_ms': now_ms,
            })
            if isinstance(payload, dict) and payload:
                self._send_json(payload)
                return
        self._send_json({'type': 'input_audio_buffer.append', 'audio': pcm_b64})

    def commit_input(self):
        """标记输入结束（记录 commit 时间戳，用于首帧延迟计算）"""
        self.mark_commit()
        if self._reply_gate_ts == float('inf'):
            # 打断轮推流期间基线为 inf（不认任何回复）：输入推流结束才落
            # 真实基线，推流期间到达的仍是上一轮被打断的回复，只累计音频。
            # None 表示未启用轮次归属（直连调用），保持不归属过滤。
            self._reply_gate_ts = time.time()
        self._send_json({'type': 'input_audio_buffer.commit'})

    def create_response(self, instructions: Optional[str] = None):
        """请求厂商生成回复"""
        payload: Dict[str, Any] = {'type': 'response.create', 'response': {}}
        if instructions:
            payload['response']['instructions'] = instructions
        self._send_json(payload)

    # ── 接收方向（厂商 → executor）──
    def reset_round_state(self):
        """轮次边界重置：AI 完成标记 / barge-in 状态 / 首帧延迟 / 帧与音频累计。

        连接跨多轮保持，但 _ai_complete 等会话级标记若跨轮残留，
        下一轮 wait_ai_complete 会立即误判完成（INT-61 集成测试实测发现）。
        帧与音频按轮累计，executor 负责跨轮拼接会话级口径。
        """
        self._frames = []
        self._ai_audio_chunks = []
        self._ai_audio_marks = []
        self._ai_text_chunks = []
        self._ai_text_source = None
        self._ai_text_response_chunks = []
        self._ai_audio_response_sizes = []
        self._raw_event_log = []
        self._first_frame_ts = None
        self._commit_ts = None
        self._latency_ms = None
        self._ai_complete = False
        self._response_active = False
        self._reply_first_ts = None
        self._reply_gate_ts = None
        self.barge_in_detected = False
        self.barge_in_latency_ms = None
        self._speech_started_ts = None
        self._barge_in_ts = None

    def begin_round(self, interruption: bool = False):
        """进入新一轮：重建「本轮回复归属」基线。

        - 正常轮：上一轮回复已收尾，进入本轮后的 delta 即本轮回复，
          基线取轮开始时间（ALLOW_BARGE_IN 提前开口也归本轮）；
        - 打断轮：进入时上一轮回复可能仍在流中（pending_reply 不做整轮
          reset），基线延迟到 commit_input（输入推流结束）再建立，
          之前的 delta/done 只累计音频，不得武装「本轮回复完成」。
        """
        if interruption:
            # inf：推流期间上一轮回复可能仍在流中，任何 delta/done 都先不认，
            # 待 commit_input（输入推流结束）再落真实基线
            self._reply_gate_ts = float('inf')
        else:
            self._reply_gate_ts = time.time()

    def _reply_belongs_to_round(self, ts: Optional[float]) -> bool:
        """事件到达时间是否落入本轮回复归属窗口（基线之前=上一轮迟到事件）。

        严格大于基线：Windows 下 time.time() 粒度约 15ms，commit 与推流末尾
        事件可能落在同一刻度；等号事件应算上一轮，避免尾音被误归属。
        """
        if self._reply_gate_ts is None:
            return True
        return ts is not None and ts > self._reply_gate_ts

    def reset_barge_in_baseline(self):
        """只重置打断基线（保留仍跨轮流式到达的回复音频/帧累计）。

        timing=response 场景上一轮"不等回复完"就进入下一轮，不能整轮 reset；
        但上一轮遗留的 speech_started / response_cancelled 若不清，下一轮
        mark_commit 之后消费到这些迟到事件会误判打断且 barge_in_latency_ms 为负。

        INT-541：同时清 `_commit_ts` 与 `_ai_complete`——
        - `_commit_ts` 不清会沿用上一轮的 commit 作基线（`mark_commit` 仅首次
          生效），`barge_in_latency_ms` 把上一轮时长也算进来（DD105 实测虚高
          约 7.6s），迟到事件过滤窗口也跟着错；
        - `_ai_complete` 不清会让上一轮回复的「完成」被本轮的
          `wait_ai_complete` 立即当成「已恢复」，制造 ai_renewed 假阳性。
        """
        self.barge_in_detected = False
        self.barge_in_latency_ms = None
        self._speech_started_ts = None
        self._barge_in_ts = None
        self._commit_ts = None
        self._ai_complete = False

    # ── 轮次语义（INT-1299：round_config → 轮次模式，类型兼容归一）──

    @staticmethod
    def _as_bool(value) -> bool:
        """布尔兼容解析（int/bool/str 三形态，对齐 harmony_xiaoyichat._as_bool）。

        轮次配置经 JSON 落库/传输后 is_interruption 可能为 int(1/0) / bool /
        str('true'/'1'/'0'/'false')，统一解析避免 '0'/'false' 字符串被裸 truthy
        误判为打断轮。
        """
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return value != 0
        if isinstance(value, str):
            return value.strip().lower() in ('true', '1', 'yes', 'y', '是')
        return False

    def resolve_round_mode(self, round_config) -> RealtimeRoundMode:
        """轮次语义归一化：round_config → 轮次模式（默认 is_interruption 字段）。

        RealtimeAdapterBase 同形方法面（默认传输路径直接使用本实现）；厂商协议
        方言不同（barge_in / interrupt 等字段名）在品牌适配器覆写本方法。
        """
        if self._as_bool((round_config or {}).get('is_interruption')):
            return RealtimeRoundMode.INTERRUPTION
        return RealtimeRoundMode.NORMAL

    def recv(self, timeout: float = 5.0) -> dict:
        """从事件队列取一条事件并归一化；超时返回 connection_closed 语义的等待超时事件"""
        try:
            raw_event = self._event_queue.get(timeout=timeout)
        except queue.Empty:
            return {'type': 'recv_timeout', 'ts': time.time()}
        return self._parse_event(raw_event)

    def wait_ai_speaking(self, start_timeout: float = 25.0,
                         stop_check: Optional[Callable[[], bool]] = None) -> bool:
        """等 AI 开始说话（首个 ai_audio_delta）

        stop_check（INT-308）：任务停止检测回调，返回 True 时立即中断等待（返回 False）。
        """
        deadline = time.time() + start_timeout
        while time.time() < deadline:
            event = self.recv(timeout=1.0)
            etype = event.get('type')
            if etype == RealtimeFrameType.AI_AUDIO_DELTA.value:
                return True
            if etype in (RealtimeFrameType.CONNECTION_CLOSED.value,
                         RealtimeFrameType.ERROR.value):
                return False
            if stop_check is not None and stop_check():
                return False
        return False

    def _wait_round_reply_start(self, start_timeout: float,
                                stop_check: Optional[Callable[[], bool]] = None) -> bool:
        """等「归属本轮的新回复」开口（基线之前的迟到 delta 只累计音频）。

        wait_ai_speaking 供打断轮 wait_for_start 侦测上一轮仍在进行的回复；
        本方法只认本轮回复归属基线之后到达的 delta，避免上一轮尾音把本轮
        提前推进到「等完成」。
        """
        if self._reply_gate_ts is None:
            return self.wait_ai_speaking(start_timeout, stop_check=stop_check)
        deadline = time.time() + start_timeout
        while time.time() < deadline:
            if self._ai_complete:
                return True
            event = self.recv(timeout=1.0)
            etype = event.get('type')
            if etype == RealtimeFrameType.AI_AUDIO_DELTA.value:
                if self._reply_belongs_to_round(event.get('ts')):
                    return True
            elif etype in (RealtimeFrameType.CONNECTION_CLOSED.value,
                           RealtimeFrameType.ERROR.value):
                return False
            if stop_check is not None and stop_check():
                return False
        return False

    def wait_ai_complete(self, start_timeout: float = 25.0,
                         end_timeout: float = 60.0,
                         stop_check: Optional[Callable[[], bool]] = None) -> bool:
        """等 AI 完整回复：等开始（ai_audio_delta）→ 等结束（ai_audio_done）

        完成标记只认当前回复生命周期内的 done（_parse_event 过滤跨轮迟到）
        stop_check（INT-308）：任务停止检测回调，等待期间命中即中断（返回 False）。
        """
        if not self._ai_complete:
            if not self._wait_round_reply_start(start_timeout, stop_check=stop_check):
                return False
        deadline = time.time() + end_timeout
        while time.time() < deadline:
            if self._ai_complete:
                return True
            event = self.recv(timeout=1.0)
            etype = event.get('type')
            # 迟到的 done 不置 _ai_complete（_parse_event 已过滤），此处同样不返回
            if (etype == RealtimeFrameType.AI_AUDIO_DONE.value
                    and self._ai_complete):
                return True
            if etype == RealtimeFrameType.CONNECTION_CLOSED.value:
                return False
            if stop_check is not None and stop_check():
                return False
        return False

    # ── 内部 ──
    def _send_json(self, data: dict):
        if self._ws is None:
            raise ConnectionError("Realtime WS 未连接")
        self._ws.send(json.dumps(data, ensure_ascii=False))

    def _recv_loop(self):
        """后台接收线程：只收消息入队，不做厂商字段解析"""
        while self._connected and self._ws is not None:
            try:
                raw = self._ws.recv()
            except Exception as e:
                if not self._connected:
                    break
                if self._is_recv_idle(e):
                    # 读超时 ≠ 断连：厂商只发业务事件、不发心跳，回复结束后
                    # 连接会长时间静默。若把 socket timeout 当 CONNECTION_CLOSED，
                    # 上一次回复结束约 10s 后连接即被误判断开（wait_ai_complete
                    # 直接失败，后续轮次也无法复用连接）。
                    continue
                self._event_queue.put({
                    'type': RealtimeFrameType.CONNECTION_CLOSED.value,
                    'error': str(e),
                    'ts': time.time(),
                })
                break
            if raw is None or raw == '':
                continue
            if isinstance(raw, bytes):
                logger.info("Realtime WS 原始事件 vendor=%s url=%s binary=%dB",
                            self._vendor, _safe_ws_url(self._url), len(raw))
                self._event_queue.put({'type': 'binary', 'data': raw, 'ts': time.time()})
                continue
            try:
                event = json.loads(raw)
            except (json.JSONDecodeError, TypeError):
                preview = raw[:200] if isinstance(raw, str) else repr(raw)[:200]
                logger.warning("Realtime WS 收到非 JSON 文本帧，丢弃 vendor=%s url=%s preview=%s",
                               self._vendor, _safe_ws_url(self._url), preview)
                continue
            event['ts'] = time.time()
            logger.info("Realtime WS 原始事件 vendor=%s url=%s %s",
                        self._vendor, _safe_ws_url(self._url),
                        _compact_event_for_log(event))
            self._event_queue.put(event)

    @staticmethod
    def _is_recv_idle(exc: Exception) -> bool:
        """recv 抛的是 socket 读超时（连接仍在线）而非对端关闭/协议错误。"""
        try:
            import websocket  # websocket-client
        except Exception:
            return False
        return isinstance(exc, websocket.WebSocketTimeoutException)

    def _parse_event(self, event: dict) -> dict:
        """厂商事件 → 归一化事件（防腐层）：记录原始事件 + 帧记录 + 状态副作用"""
        self._raw_event_log.append(event)
        raw_type = event.get('type', 'unknown')
        ntype = _EVENT_TYPE_MAP.get(raw_type, raw_type)
        # str-Enum 成员 isinstance(str) 恒真：统一落为纯字符串值
        if isinstance(ntype, RealtimeFrameType):
            ntype = ntype.value
        ts = event.get('ts', time.time())
        payload: Any = None

        if ntype == RealtimeFrameType.AI_AUDIO_DELTA.value:
            audio_b64 = event.get('delta', '')
            try:
                pcm = base64.b64decode(audio_b64) if audio_b64 else b''
            except Exception:
                pcm = b''
            if not self._response_active:
                # 新一轮回复的首个 delta：开启当前回复生命周期
                self._response_active = True
                self._reply_first_ts = ts
            elif (not self._reply_belongs_to_round(self._reply_first_ts)
                  and self._reply_belongs_to_round(ts)):
                # 回复跨越轮次归属基线：基线后的首帧作为本轮回复起点，
                # 上一轮尾音不武装「本轮回复完成」（迟到 done 由此失效）
                self._reply_first_ts = ts
            self._ai_audio_chunks.append(pcm)
            self._ai_audio_marks.append((ts, len(pcm)))
            if not self._ai_audio_response_sizes:
                self._ai_audio_response_sizes.append(0)
                self._ai_text_response_chunks.append('')
            self._ai_audio_response_sizes[-1] += len(pcm)
            if self._reply_belongs_to_round(self._reply_first_ts):
                self._mark_first_frame(ts)
            payload = {'size': len(pcm)}
        elif ntype == RealtimeFrameType.AI_TEXT_DELTA.value:
            delta = event.get('delta', '')
            source = ('audio_transcript'
                      if raw_type == 'response.audio_transcript.delta' else 'text')
            if delta:
                if self._ai_text_source is None:
                    self._ai_text_source = source
                elif source != self._ai_text_source:
                    # 同一次回复同时收到文本/转写两套事件时只保留先到的一套
                    delta = ''
            if delta:
                if not self._ai_text_response_chunks:
                    self._ai_text_response_chunks.append('')
                    self._ai_audio_response_sizes.append(0)
                self._ai_text_response_chunks[-1] += delta
            self._ai_text_chunks.append(delta)
            payload = {'delta': delta}
        elif ntype == RealtimeFrameType.AI_TEXT_DONE.value:
            # 仅在没有 delta 累积时兜底取 done 里的完整文本（OpenAI text /
            # Qwen audio_transcript）
            if not self._ai_text_chunks:
                done_text = event.get('transcript') or event.get('text') or ''
                if done_text:
                    self._ai_text_chunks.append(str(done_text))
                    if not self._ai_text_response_chunks:
                        self._ai_text_response_chunks.append('')
                        self._ai_audio_response_sizes.append(0)
                    self._ai_text_response_chunks[-1] += str(done_text)
        elif ntype == RealtimeFrameType.AI_AUDIO_DONE.value:
            # 只认本轮归属的回复生命周期内的 done：上一轮 response.audio.done /
            # response.done 可能在下一轮才被消费（跨轮迟到），若不过滤会把
            # 下一轮首帧后立即误判完成（环境理解第二轮被截断为单帧即此因）。
            if (self._response_active
                    and (self._reply_first_ts is None or ts >= self._reply_first_ts)):
                owned = self._reply_belongs_to_round(self._reply_first_ts)
                self._response_active = False
                if owned:
                    self._ai_complete = True
        elif raw_type == 'response.created':
            # 新回复创建：回复生命周期起点（仅文本回复无 audio delta 时也需据此
            # 识别本轮新回复）；基线之前创建的属上一轮，不武装本轮完成
            self._ai_text_response_chunks.append('')
            self._ai_audio_response_sizes.append(0)
            if self._reply_belongs_to_round(ts):
                self._response_active = True
                self._reply_first_ts = ts
        elif ntype == RealtimeFrameType.USER_SPEECH_STARTED.value:
            # 跨轮迟到事件（上一轮回复事件在下一轮 mark_commit 后才被消费）不参与
            # 本轮打断判定：其 ts 早于本轮 commit 基线，计入会得出负的打断时延。
            stale = self._commit_ts is not None and ts < self._commit_ts
            if not stale:
                self.barge_in_detected = True
                self._speech_started_ts = ts
                self._barge_in_ts = ts
                if self._commit_ts is not None:
                    self.barge_in_latency_ms = int((ts - self._commit_ts) * 1000)
        elif ntype == RealtimeFrameType.RESPONSE_CANCELLED.value:
            # 被打断的回复已终止：其随后的 done 属迟到事件，不得标记本轮完成
            self._response_active = False
            if self._commit_ts is None or ts >= self._commit_ts:
                self.barge_in_detected = True
                self._barge_in_ts = ts
        elif ntype == RealtimeFrameType.ERROR.value:
            err = event.get('error') or {}
            if isinstance(err, dict):
                payload = {'message': err.get('message', str(err))}
                if err.get('code'):
                    payload['code'] = err.get('code')
            else:
                payload = {'message': str(err)}

        frame = RealtimeFrame(ts=ts, ftype=ntype, payload=payload)
        self._frames.append(frame)

        normalized = {'type': ntype, 'ts': ts}
        if payload is not None:
            normalized['payload'] = payload
        if self._listener is not None:
            try:
                self._listener(normalized)
            except Exception:
                logger.debug("帧监听回调失败", exc_info=True)
        return normalized

    def _mark_first_frame(self, ts: float):
        """标记首帧时间戳并计算首帧延迟（commit → 首帧）"""
        if self._first_frame_ts is None:
            self._first_frame_ts = ts
            if self._commit_ts is not None:
                self._latency_ms = int((ts - self._commit_ts) * 1000)

    def mark_commit(self):
        """记录轮内提交基线（仅首次生效）。

        打断轮会先 mark_commit（推打断音频前）再 commit_input（推流结束），
        若允许覆盖，基线会晚于厂商 response.cancelled 的到达时刻，导致
        合法打断信号被 _parse_event 的迟到过滤误判丢弃。
        """
        if self._commit_ts is None:
            self._commit_ts = time.time()

    # ── 输出聚合（executor 唯一取数入口，按需实时聚合）──
    @property
    def text_responses(self) -> List[str]:
        """按 response 分组的回复文本列表（仅非空块；旧数据兜底单块）。"""
        blocks = [b for b in self._ai_text_response_chunks if b]
        if blocks:
            return blocks
        text = ''.join(self._ai_text_chunks)
        return [text] if text else []

    @property
    def reply_blocks(self) -> List[dict]:
        """按 response 分组的回复块（文本 + 音频字节数，同序对应）。"""
        blocks = []
        for idx, text in enumerate(self._ai_text_response_chunks):
            audio_bytes = (self._ai_audio_response_sizes[idx]
                           if idx < len(self._ai_audio_response_sizes) else 0)
            text = str(text or '')
            if not text and audio_bytes <= 0:
                continue
            blocks.append({'text': text, 'audio_bytes': audio_bytes})
        return blocks

    @property
    def output(self) -> dict:
        return {
            'audio': b''.join(self._ai_audio_chunks),
            'text': ''.join(self._ai_text_chunks),
            'frame_results': [f.to_dict() for f in self._frames],
            'event_log': [
                {'ts': e.get('ts'), 'type': e.get('type')} for e in self._raw_event_log
            ],
            'latency_ms': self._latency_ms,
            'ai_complete': self._ai_complete,
            'barge_in_detected': self.barge_in_detected,
            'barge_in_latency_ms': self.barge_in_latency_ms,
        }

    @property
    def ai_audio_marks(self) -> List[tuple]:
        """本轮 AI 音频帧到达时间戳与字节数 [(ts, size), ...]（时间轴对齐用）"""
        return list(self._ai_audio_marks)

    @property
    def ai_audio_split(self) -> dict:
        """按本轮回复归属基线切分 AI 音频字节数。

        基线之前到达的是上一轮被打断的回复（before），基线之后到达的
        是本轮新回复（after），供打断轮 before/after 音频量口径使用。
        """
        before = 0
        after = 0
        for ts, size in self._ai_audio_marks:
            if self._reply_belongs_to_round(ts):
                after += size
            else:
                before += size
        return {'before': before, 'after': after}

    @property
    def barge_in_ts(self) -> Optional[float]:
        """本轮打断信号（user_speech_started / response_cancelled）到达时刻"""
        return self._barge_in_ts

    def has_audio_after(self, ts: Optional[float]) -> bool:
        """指定时刻之后是否还有 AI 音频帧到达（判定打断后模型是否真的再开口）。

        只看本实例累计的 ai_audio_marks：timing=response 的顺延轮不清轮内累计，
        因此这里天然同时覆盖「上一轮迟到音频」与「本轮新回复」，按时间戳区分。
        """
        if ts is None:
            return False
        return any(mark[0] > ts for mark in self._ai_audio_marks)

    def raw_events(self) -> List[dict]:
        """本轮厂商原始事件全量（逐轮明细本地冷存用）。

        文本 base64 音频增量原样保留，二进制帧按 base64 转为字符串。
        按需调用：output 高频访问，不在此处预先复制。
        """
        return [self._json_safe_event(e) for e in self._raw_event_log]

    @staticmethod
    def _json_safe_event(event: dict) -> dict:
        """原始事件转 JSON 安全结构：二进制帧的 data 编码为 base64 字符串。"""
        safe = {}
        for key, value in event.items():
            if isinstance(value, (bytes, bytearray)):
                safe[key] = base64.b64encode(bytes(value)).decode('ascii')
            else:
                safe[key] = value
        return safe

    @property
    def frame_results(self) -> List[dict]:
        return [f.to_dict() for f in self._frames]

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def last_handshake_status(self) -> Optional[int]:
        """最近一次 WS 握手失败的 HTTP 状态码（无失败/未连接为 None）。"""
        return self._handshake_error_status

    @property
    def last_handshake_error(self) -> str:
        """最近一次 WS 握手失败的错误信息（无失败/未连接为空串）。"""
        return self._handshake_error
