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
   约 1s（本地多轮实证）。若沿用基类「audio.done 即完成」，上一轮迟到的
   response.done 会把下一轮误判完成，轮次级联错位并触发网关断连。故
   output_audio.done 不做别名（透传记录），完成判定只由 response.done 驱动，
   轮次边界与网关响应生命周期对齐，usage 归属正确轮次。

别名改写必须发生在基类 _parse_event 之前——音频累计、首帧延迟、barge-in
状态副作用都在基类归一化内，适配器层 recv 改名会丢失音频采集。
"""
from __future__ import annotations

import base64
import logging
import threading
import time
from typing import Optional

from shared.models.common_enums import (
    AdapterProtocol,
    AdapterVendor,
    RealtimeFrameType,
    RealtimeRoundMode,
    VendorAdapterType,
)
from shared.utils.config_manager import config_manager

from api_test_service.infrastructure.adapters.realtime.any.v1 import (
    RealtimeAdapterBase,
)
from api_test_service.infrastructure.adapters.realtime.transport.v1 import (
    RealtimeWSClient,
)
from api_test_service.infrastructure.adapters.registry import register_vendor_adapter

logger = logging.getLogger(__name__)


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
        if event.get('type') == 'response.done':
            self._capture_usage(event)
        alias = self._SEED_EVENT_ALIASES.get(event.get('type', ''))
        if alias is not None:
            event = dict(event, type=alias)
        return super()._parse_event(event)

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
            if event.get('type') in (RealtimeFrameType.ERROR.value,
                                     RealtimeFrameType.CONNECTION_CLOSED.value):
                return False
        if confirmed:
            self._start_keepalive(self._extract_input_rate(first_frame, config))
        return confirmed


@register_vendor_adapter
class DoubaoSeedRealtimeAdapter(RealtimeAdapterBase):
    """豆包 Seed Realtime 品牌适配器 — 注册键 (REALTIME, DOUBAO_SEED)。

    分发配置：apis.meta.vendor_adapter='doubao_seed'（或 'doubao_seed_realtime'，
    用例级 vendor_adapter 同键覆盖）。

    打断轮识别与 e2e 豆包/小艺驱动同口径（resolve_round_mode 覆写，INT-1299
    厂商方言覆写点）：打断用例包导入的轮次仅含 round_number+audios，打断语义
    参数（is_interruption / timing）全部落在 algorithm_params 用例参数列——
    基类只认轮次结构字段 is_interruption（蛇形），会把这些用例当正常轮执行
    （打断音频等 AI 说完才推，非 barge-in）。覆写后显式 is_interruption 优先
    （结构字段蛇/驼 + 用例参数），缺省才由 timing 词表推导，与 device_service
    豆包/小艺驱动 + 拒识轮 RejectTimingMixin 一份口径。
    """

    protocol = AdapterProtocol.REALTIME
    vendor = AdapterVendor.DOUBAO_SEED
    adapter_type = VendorAdapterType.DOUBAO_SEED_REALTIME
    display_name = '豆包 Seed Realtime 适配器'

    _transport_vendor = 'doubao_seed'

    # timing 词表（e2e reject_timing.py INT-2363 定稿口径；strip 后比较，
    # 英文小写归一）：打断型 response / 回复过程中；非打断型 silence / 静默 / 空
    _INTERRUPTION_TIMING_VALUES = ('response', '回复过程中')
    _NON_INTERRUPTION_TIMING_VALUES = ('silence', '静默', '')

    @staticmethod
    def _normalize_round_params(round_config) -> dict:
        """轮次用例参数归一：algorithm_params（[{field_code, field_value}] 列表 /
        dict）→ {field_code: field_value}。

        与 e2e rounds_loop 的 normalize_algorithm_params 同语义（按轮合并进
        round_config['algorithm_params'] 的用例参数列，见
        api_executor._load_case_config）；dict 形态（旧数据）原样透传。
        """
        params = None
        if isinstance(round_config, dict):
            params = round_config.get('algorithm_params')
        if isinstance(params, dict):
            return params
        if isinstance(params, list):
            return {
                item['field_code']: item.get('field_value')
                for item in params
                if isinstance(item, dict) and item.get('field_code')
            }
        return {}

    def resolve_round_mode(self, round_config) -> RealtimeRoundMode:
        """打断轮识别（e2e 豆包/小艺同口径，INT-1299 厂商方言覆写点）。

        1. 显式 is_interruption 优先：用例参数（algorithm_params）→ 轮次结构
           字段蛇形/驼形（与 e2e _EXEC_CONTROL_FIELD_ALIASES 双形兼容一致），
           显式假值（'0'/'false'）即非打断轮，不再看 timing；
        2. 缺省才由 timing 词表推导：response / 回复过程中 → 打断轮；
           silence / 静默 / 空 → 非打断；未知值记 WARNING 按非打断处理，不抛错。
        其余回退基类默认（is_interruption 蛇形结构字段 + _as_bool 类型兼容）。
        """
        rc = round_config if isinstance(round_config, dict) else {}
        params = self._normalize_round_params(rc)
        explicit = params.get('is_interruption')
        if explicit is None:
            explicit = rc.get('is_interruption')
        if explicit is None:
            explicit = rc.get('isInterruption')
        if explicit is not None:
            return (RealtimeRoundMode.INTERRUPTION if self._as_bool(explicit)
                    else RealtimeRoundMode.NORMAL)
        timing = params.get('timing')
        if timing is None:
            timing = rc.get('timing')
        if timing is not None:
            key = str(timing).strip().lower()
            if key in self._INTERRUPTION_TIMING_VALUES:
                return RealtimeRoundMode.INTERRUPTION
            if key in self._NON_INTERRUPTION_TIMING_VALUES:
                return RealtimeRoundMode.NORMAL
            logger.warning('打断轮 timing 取值未知(%r)，按非打断轮处理（e2e 同口径）',
                           timing)
        return super().resolve_round_mode(round_config)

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
