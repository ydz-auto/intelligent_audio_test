# -*- coding: utf-8 -*-
"""OpenAI Realtime 品牌适配器（INT-497）— 三级体系第三级。

继承 RealtimeAdapterBase（协议级 base，组合复用 RealtimeWSClient 传输/状态机），
仅声明品牌维度；生命周期（initialize → pre_process → send → recv → post_process
→ teardown）与 RealtimeWSClient 同形方法面全部继承基类，厂商字段解读差异
（事件归一化等）由 RealtimeWSClient 防腐层承载，本层为注册键与品牌声明。

厂商差异一处（对齐豆包 Seed 的实测做法，见 doubao_seed/v1 模块注释第 3 条）：
服务端 VAD 依赖持续上行音频判定说话结束，且 server_vad / smart_turn 模式下
``input_audio_buffer.commit`` 被厂商忽略（官方文档：仅 push-to-talk 生效）。
平台执行器每轮推完音频即停发，模型收不到收尾信号、不回复，只能等首包超时
判失败（任务 540 实证：speech_stopped 直到下一轮音频到达才出现）。故传输层
内置静音保活线程：会话确认且 turn_detection 启用后启动，真实推流期间自动
让位（按 chunk 间隔判定），close 时停止。

注册键 (AdapterProtocol.REALTIME, AdapterVendor.OPENAI)，用例配置
vendor_adapter='openai_realtime' / 'openai' 在 websocket_api 路径分发到本适配器
（RealtimeSessionExecutor 最小接线，方案审计 2026-10-16 拍板第 5 项）。
"""
from __future__ import annotations

import base64
import threading
import time
from typing import Optional

from shared.models.common_enums import AdapterProtocol, AdapterVendor, VendorAdapterType
from shared.utils.config_manager import config_manager

from api_test_service.domain.entities.api import resolve_audio_sample_rate
from api_test_service.infrastructure.adapters.voice_llm.realtime.any.v1 import (
    RealtimeAdapterBase,
)
from api_test_service.infrastructure.adapters.realtime.transport.v1 import (
    RealtimeWSClient,
)
from api_test_service.infrastructure.adapters.registry import register_vendor_adapter


class OpenAIRealtimeWSClient(RealtimeWSClient):
    """OpenAI Realtime 传输：服务端 VAD 的静音保活上行。

    只在会话启用 turn_detection（server_vad / smart_turn 系）时启动；
    ``turn_detection=null``（push-to-talk，由 commit + response.create 手动
    驱动）不补静音，保持原行为。
    """

    def __init__(self, *args, input_sample_rate: int = 16000, **kwargs):
        super().__init__(*args, **kwargs)
        self._input_sample_rate = int(input_sample_rate or 16000)
        self._silence_b64: Optional[str] = None
        # 保活线程与推流线程共用同一 WS：上行统一加锁，避免帧交错
        self._send_lock = threading.RLock()
        self._last_uplink_ts = 0.0
        self._keepalive_stop = threading.Event()
        self._keepalive_stop.set()
        self._keepalive_thread: Optional[threading.Thread] = None

    # ── 上行（加锁）──
    def _send_json(self, data: dict):
        with self._send_lock:
            super()._send_json(data)

    def send_audio_chunk(self, pcm_b64: str):
        with self._send_lock:
            super().send_audio_chunk(pcm_b64)
            self._last_uplink_ts = time.monotonic()

    # ── 会话确认后按需启动保活 ──
    def pre_process(self, session_config: Optional[dict] = None,
                    wait_confirm_timeout: float = 10.0,
                    first_frame: Optional[dict] = None) -> bool:
        confirmed = super().pre_process(
            session_config, wait_confirm_timeout, first_frame=first_frame)
        if confirmed and self._vad_enabled(session_config, first_frame):
            self._start_keepalive()
        return confirmed

    @staticmethod
    def _vad_enabled(session_config: Optional[dict],
                     first_frame: Optional[dict]) -> bool:
        """会话是否启用服务端 VAD（turn_detection 为对象；null=push-to-talk）。

        ``first_frame`` 模板（apis.meta.first_frame）里也可能承载完整 session
        配置，两处任一命中即视为启用。
        """
        candidates = [session_config, (first_frame or {}).get('session')]
        for config in candidates:
            if isinstance(config, dict) and isinstance(
                    config.get('turn_detection'), dict):
                return True
        return False

    def _start_keepalive(self) -> None:
        chunk_ms = self._chunk_duration_ms or 20
        silence = b'\x00' * (int(self._input_sample_rate * chunk_ms / 1000) * 2)
        if not silence:
            return
        self._silence_b64 = base64.b64encode(silence).decode('ascii')
        # 从启动时刻起算空闲，避免会话确认后立刻灌静音
        self._last_uplink_ts = time.monotonic()
        self._keepalive_stop.clear()
        self._keepalive_thread = threading.Thread(
            target=self._keepalive_loop, name='openai-vad-keepalive', daemon=True)
        self._keepalive_thread.start()

    def _keepalive_loop(self) -> None:
        interval = (self._chunk_duration_ms or 20) / 1000.0
        while not self._keepalive_stop.is_set():
            try:
                with self._send_lock:
                    if (self.connected and self._silence_b64
                            and time.monotonic() - self._last_uplink_ts
                            >= interval * 1.5):
                        # 走实例方法：锁为可重入，且子类/替身可覆写 _send_json
                        self._send_json({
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


@register_vendor_adapter
class OpenAIRealtimeAdapter(RealtimeAdapterBase):
    """OpenAI Realtime 品牌适配器 — 厂商维度声明，行为继承协议级 base。"""

    protocol = AdapterProtocol.REALTIME
    algorithm_type = "voice_llm"
    vendor = AdapterVendor.OPENAI
    adapter_type = VendorAdapterType.OPENAI_REALTIME  # 用例配置扁平 key 兼容层
    display_name = 'OpenAI Realtime 适配器'

    # OpenAI Realtime 事件协议（RealtimeWSClient 归一化表默认覆盖，显式钉死）
    _transport_vendor = 'openai'

    def _build_client(self) -> OpenAIRealtimeWSClient:
        url = self.endpoint or self._resolve_ws_url(self.api_config)
        headers = self._headers or self._resolve_ws_headers(
            self.api_config, case_api_key=self._case_level_key(self.case_config))
        chunk_ms = self._chunk_duration_ms or int(
            config_manager.get_value('realtime_session', 'chunk_duration_ms', 100))
        return OpenAIRealtimeWSClient(
            url, headers=headers,
            vendor=self._transport_vendor,
            event_listener=self._event_listener,
            chunk_duration_ms=chunk_ms,
            proxy_type=self._proxy_type,
            proxy_url=self._proxy_url,
            # 静音保活按被测 API 的输入采样率生成（缺省 16k）
            input_sample_rate=resolve_audio_sample_rate(
                self.api_config, direction='input'),
        )
