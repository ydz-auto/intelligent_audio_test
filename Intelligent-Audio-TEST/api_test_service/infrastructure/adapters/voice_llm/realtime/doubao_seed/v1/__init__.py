# -*- coding: utf-8 -*-
"""豆包 Seed Realtime 品牌适配器（Doubao-Seed-Realtime-1.0，协议 1.3.0.0）。

继承 RealtimeAdapterBase，仅覆写传输构造（_build_client）注入
SeedRealtimeWSClient；生命周期 / 密钥池轮换 / 代理 / 同形方法面全部继承，
执行器轮次编排零改动（接入指南_RealtimeAPI测试 §2.3）。

厂商差异两处（官方文档 + 冒烟任务 484 实证）：
1. 会话确认：session.create → session.created（基类只等 session.updated）；
2. 下行事件方言：response.output_audio.delta / response.output_text.delta /
   response.canceled（单 l）/ conversation.item.input_audio_transcription.*。
3. 全双工上行：网关服务端 VAD 依赖持续上行音频判定说话结束（同事网关脚本
   实证：语音结束后持续发 20ms 静音保活才触发自动回复）。平台执行器
   commit 后即停发音频，故传输层内置静音保活线程：会话确认后启动，
   真实推流期间自动让位（按 chunk 间隔判定），close 时停止。
4. 完成边界：网关 response.done（携带 usage）晚于 response.output_audio.done
   约 1s（本地多轮实证）；线上网关实测只下发 output_audio.done、不下发
   response.done。故完成判定双通道：response.done 经基类「本轮回复归属」
   过滤后认（须有本轮 response.created/delta 开启的回复生命周期）；
   output_audio.done 再带一层守卫认（本轮已 commit 且本轮已有 AI 输出、
   事件不早于本轮 commit 基线），既避免「上一轮迟到完成事件把下一轮
   误判完成」，也不会在只发 output_audio.done 的网关上永远等不到完成。

别名改写必须发生在基类 _parse_event 之前——音频累计、首帧延迟、barge-in
状态副作用都在基类归一化内，适配器层 recv 改名会丢失音频采集。
"""
from __future__ import annotations

import base64
import threading
import time
from typing import Optional

from shared.models.common_enums import (
    AdapterProtocol,
    AdapterVendor,
    RealtimeFrameType,
    VendorAdapterType,
)
from shared.utils.config_manager import config_manager

from api_test_service.infrastructure.adapters.voice_llm.realtime.any.v1 import (
    RealtimeAdapterBase,
)
from api_test_service.infrastructure.adapters.realtime.transport.v1 import (
    RealtimeWSClient,
)
from api_test_service.infrastructure.adapters.registry import register_vendor_adapter


class SeedRealtimeWSClient(RealtimeWSClient):
    """Seed Realtime 传输：事件别名归一化 + session.created 会话确认。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._usage_audio_ms = 0
        self._usage_vision_ms = 0
        self._usage_response_count = 0
        self._usage_details = []
        self._send_lock = threading.RLock()
        self._last_uplink_ts = 0.0
        self._keepalive_stop = threading.Event()
        self._keepalive_stop.set()
        self._keepalive_thread = None
        self._silence_b64 = None

    def _send_json(self, data: dict):
        with self._send_lock:
            super()._send_json(data)

    def send_audio_chunk(self, pcm_b64: str):
        with self._send_lock:
            super().send_audio_chunk(pcm_b64)
            self._last_uplink_ts = time.monotonic()

    def _start_keepalive(self, input_rate: int):
        chunk_ms = self._chunk_duration_ms or 20
        silence = b'\x00' * (int(input_rate * chunk_ms / 1000) * 2)
        self._silence_b64 = base64.b64encode(silence).decode('ascii')
        self._keepalive_stop.clear()
        self._keepalive_thread = threading.Thread(
            target=self._keepalive_loop, name='seed-uplink-keepalive', daemon=True)
        self._keepalive_thread.start()

    def _keepalive_loop(self):
        interval = (self._chunk_duration_ms or 20) / 1000.0
        while not self._keepalive_stop.is_set():
            try:
                with self._send_lock:
                    if (self.connected and self._silence_b64
                            and time.monotonic() - self._last_uplink_ts
                            >= interval * 1.5):
                        super()._send_json({
                            'type': 'input_audio_buffer.append',
                            'audio': self._silence_b64,
                        })
                        self._last_uplink_ts = time.monotonic()
            except Exception:
                return
            self._keepalive_stop.wait(0.005)

    def close(self):
        self._keepalive_stop.set()
        thread = self._keepalive_thread
        if thread is not None:
            thread.join(timeout=1)
            self._keepalive_thread = None
        super().close()

    @staticmethod
    def _extract_input_rate(first_frame: Optional[dict],
                            session_config: dict) -> int:
        for source in (first_frame, session_config):
            if not isinstance(source, dict):
                continue
            session = source.get('session')
            if source is session_config and 'audio' in source:
                session = source
            rate = (((session or {}).get('audio') or {}).get('input')
                    or {}).get('format', {}).get('rate')
            if isinstance(rate, int) and rate > 0:
                return rate
        return 16000

    # Seed（1.3.0.0）下行事件 → OpenAI 等价事件名（基类 _EVENT_TYPE_MAP 消费）
    _SEED_EVENT_ALIASES = {
        'response.output_audio.delta': 'response.audio.delta',
        'response.output_text.delta': 'response.text.delta',
        'response.output_text.done': 'response.text.done',
        'response.canceled': 'response.cancelled',
        'conversation.item.input_audio_transcription.started':
            'input_audio_buffer.speech_started',
        'conversation.item.input_audio_transcription.completed':
            'input_audio_buffer.speech_stopped',
    }

    def _parse_event(self, event: dict) -> dict:
        etype = event.get('type', '')
        if etype == 'response.done':
            self._capture_usage(event)
        elif etype == 'response.output_audio.done' and self._is_round_output_done(event):
            # 线上网关不下发 response.done：带守卫把 output_audio.done 认作本轮完成
            event = dict(event, type='response.audio.done')
        alias = self._SEED_EVENT_ALIASES.get(event.get('type', ''))
        if alias is not None:
            event = dict(event, type=alias)
        return super()._parse_event(event)

    def _is_round_output_done(self, event: dict) -> bool:
        """output_audio.done 完成判定守卫（迟到事件 / 本轮尚无输出都不认）。

        仅当本轮已 commit 且本轮已收到 AI 输出（音频或文本）时才算完成：
        上一轮迟到的 done（早于本轮 commit 基线，或本轮尚无任何输出）不得
        把下一轮误判完成——这是原「只认 response.done」要规避的轮次错位。
        """
        ts = event.get('ts')
        if self._commit_ts is None:
            return False
        if ts is not None and ts < self._commit_ts:
            return False
        return bool(self._ai_audio_chunks or self._ai_text_chunks)

    def _capture_usage(self, event: dict) -> None:
        """response.done 用量采集：duration_details 毫秒累加 + 原始 usage 留档。

        口径与网关核对脚本一致（sum_upstream_ms）：各 response.done 增量相加；
        原始 usage 全量保留（含网关可能透传的 token 等字段），不猜测字段名。
        """
        self._usage_response_count += 1
        response = event.get('response')
        usage = (response or {}).get('usage') if isinstance(response, dict) else None
        if usage is None:
            usage = event.get('usage')
        if not isinstance(usage, dict):
            return
        details = usage.get('duration_details')
        if isinstance(details, dict):
            self._usage_audio_ms += int(details.get('audio_duration_ms') or 0)
            self._usage_vision_ms += int(details.get('vision_duration_ms') or 0)
        self._usage_details.append(usage)

    def reset_round_state(self):
        super().reset_round_state()
        self._usage_audio_ms = 0
        self._usage_vision_ms = 0
        self._usage_response_count = 0
        self._usage_details = []

    @property
    def output(self) -> dict:
        out = super().output
        out['usage'] = {
            'audio_duration_ms': self._usage_audio_ms,
            'vision_duration_ms': self._usage_vision_ms,
            'response_count': self._usage_response_count,
            'details': list(self._usage_details),
        }
        return out

    def pre_process(self, session_config: Optional[dict] = None,
                    wait_confirm_timeout: float = 10.0,
                    first_frame: Optional[dict] = None) -> bool:
        """首帧（默认 session.create 模板经 first_frame 传入）→ 确认。

        Seed 会话确认事件为 session.created；兼容 session.update →
        session.updated 路径，两者任一即确认。
        确认成功后启动静音保活（全双工上行，服务端 VAD 依赖尾随静音）。
        """
        config = session_config or {}
        self.last_error = None
        self._send_json(first_frame if isinstance(first_frame, dict) else {
            'type': 'session.update',
            'session': config,
        })
        deadline = time.time() + wait_confirm_timeout
        confirmed = False
        while time.time() < deadline:
            event = self.recv(timeout=1.0)
            if event.get('type') in (RealtimeFrameType.SESSION_CREATED.value,
                                     RealtimeFrameType.SESSION_UPDATED.value):
                confirmed = True
                break
            if event.get('type') == RealtimeFrameType.ERROR.value:
                self._record_confirm_error(event)
                return False
            if event.get('type') == RealtimeFrameType.CONNECTION_CLOSED.value:
                if not self.last_error:
                    self._record_confirm_error(event)
                return False
        if confirmed:
            self._start_keepalive(self._extract_input_rate(first_frame, config))
        return confirmed


@register_vendor_adapter
class DoubaoSeedRealtimeAdapter(RealtimeAdapterBase):
    """豆包 Seed Realtime 品牌适配器 — 注册键 (REALTIME, DOUBAO_SEED)。

    分发配置：apis.meta.vendor_adapter='doubao_seed'（或 'doubao_seed_realtime'，
    用例级 vendor_adapter 同键覆盖）。
    """

    protocol = AdapterProtocol.REALTIME
    algorithm_type = "voice_llm"
    vendor = AdapterVendor.DOUBAO_SEED
    adapter_type = VendorAdapterType.DOUBAO_SEED_REALTIME
    display_name = '豆包 Seed Realtime 适配器'

    _transport_vendor = 'doubao_seed'

    def _build_client(self) -> SeedRealtimeWSClient:
        url = self.endpoint or self._resolve_ws_url(self.api_config)
        headers = self._headers or self._resolve_ws_headers(
            self.api_config, case_api_key=self._case_level_key(self.case_config))
        chunk_ms = self._chunk_duration_ms or int(
            config_manager.get_value('realtime_session', 'chunk_duration_ms', 100))
        return SeedRealtimeWSClient(
            url, headers=headers,
            vendor=self._transport_vendor,
            event_listener=self._event_listener,
            chunk_duration_ms=chunk_ms,
            proxy_type=self._proxy_type,
            proxy_url=self._proxy_url,
        )

    @property
    def output(self) -> dict:
        """同形输出 + 本会话使用的密钥尾号（末 4 位，零明文）。"""
        out = dict(super().output)
        key = self._current_api_key or ''
        out['api_key_tail'] = key[-4:] if key else None
        return out
