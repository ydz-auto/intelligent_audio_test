# -*- coding: utf-8 -*-
"""Realtime 轮次驱动（TransportDriver）：一轮交互的时序编排。

执行器只按 ``RoundDriver`` 契约的固定顺序调用本驱动，驱动负责
「什么时候做什么」：推送输入、等模型开口、打断点等待、barge-in 检测窗口、
等待重新回复与事实采集；厂商报文/帧方言仍由传输对象（RealtimeWSClient
与品牌适配器）负责「话怎么说」。

事实与结论分离：``collect`` 只产出 ``RoundObservation`` 与结果事实，
``success`` 仅表示流程是否跑完（completed/skipped/failed）；打断/拒识是否
达标由评估维度基于音频与事件判定。

二期接线范围：``RealtimeSessionExecutor._execute_normal_round`` /
``_execute_interruption_round`` 委托本驱动，签名与结果键保持不变。
"""
from __future__ import annotations

import base64
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional

from shared.models.common_enums import (
    RealtimeFrameType,
    RealtimeInterruptMode,
    RealtimeRoundMode,
)
from api_test_service.domain.entities.api import resolve_audio_sample_rate
from api_test_service.domain.services.voice_llm_round_plan_builder import (
    build_voice_llm_round_plan,
)
from api_test_service.domain.value_objects.round_execution_plan import (
    RoundExecutionPlan,
    RoundObservation,
)

logger = logging.getLogger(__name__)


def audio_bytes_to_ms(audio_bytes: int, sample_rate: int,
                      bytes_per_sample: int = 2) -> float:
    """PCM 音频字节数 → 毫秒（s16 单声道：每样本 2 字节，与 session 契约一致）。

    output_duration 打断点的换算基础：基于已返回 AI 音频流长度判定打断时机。
    0 长度 / 非法采样率收敛为 0，不做除零。
    """
    if sample_rate <= 0 or audio_bytes <= 0:
        return 0.0
    return audio_bytes / (sample_rate * bytes_per_sample) * 1000.0


@dataclass
class RealtimeRoundContext:
    """一轮执行的上下文（驱动读取输入、写入本轮事实）。"""

    client: Any
    api_config: Any
    round_config: Dict[str, Any]
    round_number: int
    task_id: Any
    case_config: Dict[str, Any]
    algorithm_type: Optional[str] = None
    round_mode: str = RealtimeRoundMode.NORMAL.value
    defer_reply: bool = False
    state: Dict[str, Any] = field(default_factory=dict)


class RealtimeVoiceLlmRoundDriver:
    """voice_llm Realtime 轮次驱动实现（正常轮 / 打断轮共用一套时序）。"""

    def __init__(self, *, cfg: Callable[[str, Any], Any],
                 handle_control: Callable[[Any], None],
                 stop_check: Callable[[Any], Optional[Callable[[], bool]]],
                 render_chunks: Callable[..., Any],
                 resolve_interrupt_cfg: Callable[..., Any],
                 resolve_pacing: Callable[[Any, Any], Any],
                 pacing_gate: Callable[[Any, Any, Any], str]):
        self._cfg = cfg
        self._handle_control = handle_control
        self._stop_check = stop_check
        self._render_chunks = render_chunks
        self._resolve_interrupt_cfg = resolve_interrupt_cfg
        self._resolve_pacing = resolve_pacing
        self._pacing_gate = pacing_gate

    # ── 生命周期入口 ──
    def run(self, ctx: RealtimeRoundContext,
            plan: Optional[Any] = None) -> RoundObservation:
        """按契约固定顺序执行一轮，返回本轮事实。"""
        ctx.state.setdefault('start_time', time.time())
        self.initialize(ctx)
        exec_plan = self.coerce_plan(plan, ctx.round_config)
        self.pre_process(ctx, exec_plan)
        self.send(ctx, exec_plan)
        self.wait_for_start(ctx, exec_plan)
        self.interrupt(ctx, exec_plan)
        self.wait_for_finish(ctx, exec_plan)
        observation = self.collect(ctx, exec_plan)
        self.post_process(ctx, observation)
        self.teardown(ctx)
        return observation

    # ── 契约方法 ──
    def initialize(self, case_context: Any) -> None:
        """连接由执行器建立，驱动无额外初始化。"""

    def build_plan(self, round_config: Dict[str, Any],
                   session_state: Any = None) -> RoundExecutionPlan:
        return build_voice_llm_round_plan(round_config)

    def coerce_plan(self, plan: Optional[Any],
                    round_config: Dict[str, Any]) -> RoundExecutionPlan:
        """兼容执行器既有 ``plan`` 入参（None / 旧 dict / 值对象）。"""
        if isinstance(plan, RoundExecutionPlan):
            return plan
        if isinstance(plan, dict) and plan:
            play_during_reply = bool(plan.get('play_during_reply'))
            return RoundExecutionPlan(
                timing=str(plan.get('timing') or ''),
                play_during_reply=play_during_reply,
                wait_prev_reply=bool(plan.get('wait_prev_reply', True)),
                expect_reply=bool(plan.get('expect_reply', True)),
                mode=plan.get('mode') or (
                    RealtimeRoundMode.INTERRUPTION.value
                    if play_during_reply else RealtimeRoundMode.NORMAL.value),
                on_ai_not_started=plan.get('on_ai_not_started', 'skip'),
            )
        return self.build_plan(round_config)

    def pre_process(self, ctx: RealtimeRoundContext,
                    plan: RoundExecutionPlan) -> None:
        """打断轮在推流前解析打断点配置（兜底链与既有语义一致）。"""
        if ctx.round_mode != RealtimeRoundMode.INTERRUPTION.value:
            return
        cfg = self._cfg
        interrupt_mode = self._resolve_interrupt_cfg(
            ctx.round_config, ctx.api_config, ctx.case_config,
            'interrupt_mode', RealtimeInterruptMode.FIXED_DELAY.value)
        try:
            interrupt_mode = RealtimeInterruptMode(interrupt_mode).value
        except ValueError:
            logger.warning('未知 interrupt_mode=%r，回退 fixed_delay', interrupt_mode)
            interrupt_mode = RealtimeInterruptMode.FIXED_DELAY.value
        ctx.state.update({
            'interrupt_mode': interrupt_mode,
            'interrupt_delay_ms': float(self._resolve_interrupt_cfg(
                ctx.round_config, ctx.api_config, ctx.case_config,
                'interruption_delay_ms', 1000)),
            'interrupt_after_ms': float(self._resolve_interrupt_cfg(
                ctx.round_config, ctx.api_config, ctx.case_config,
                'interrupt_after_ms', 3000)),
            'expect_reply': plan.expect_reply,
        })

    def send(self, ctx: RealtimeRoundContext, plan: RoundExecutionPlan) -> None:
        """正常轮：流式推送混音音频（RenderAudioStream 消费链路）→ commit。"""
        if ctx.round_mode != RealtimeRoundMode.NORMAL.value:
            return
        client = ctx.client
        chunk_ms = int(self._cfg('chunk_duration_ms', 100))
        pacing = self._resolve_pacing(ctx.api_config, ctx.case_config)
        state = ctx.state
        state['chunk_ms'] = chunk_ms
        state['input_chunk_count'] = 0
        state['input_interrupted'] = False
        timeline_marks = []
        timeline_pcm = bytearray()
        state['timeline_marks'] = timeline_marks
        state['timeline_pcm'] = timeline_pcm

        # 混音渲染经 ACL（多源时间轴混音在 audio_service 进程内）；
        # chunk 恒定时长，逐 chunk 推送 + sleep 模拟实时速率
        chunks = self._render_chunks(
            ctx.api_config, ctx.round_config, ctx.case_config, ctx.task_id)
        for chunk in chunks:
            if chunk.sequence < 0 and chunk.message:
                # ACL 失败收敛终止帧（gRPC 异常 / 渲染失败）：轮次失败，不静默吞掉
                state['failure'] = {
                    'round_number': ctx.round_number, 'success': False,
                    'error': f'混音渲染失败: {chunk.message}',
                }
                return
            self._handle_control(ctx.task_id)
            decision = self._pacing_gate(client, pacing, ctx.task_id)
            if decision == 'interrupt':
                # ALLOW_BARGE_IN：模型提前回话/打断，收敛输入推流（剩余输入不再推）
                state['input_interrupted'] = True
                break
            if decision == 'abort':
                break
            pcm = base64.b64decode(chunk.data_b64)
            client.send_audio_chunk(chunk.data_b64)
            timeline_marks.append((time.time(), len(pcm)))
            timeline_pcm += pcm
            state['input_chunk_count'] += 1
            time.sleep(chunk_ms / 1000.0)

        client.commit_input()

    def wait_for_start(self, ctx: RealtimeRoundContext,
                       plan: RoundExecutionPlan) -> None:
        """打断轮步骤①：等 AI 开始说话（timing=response 已在流中则直接放行）。"""
        if ctx.round_mode != RealtimeRoundMode.INTERRUPTION.value:
            return
        client = ctx.client
        state = ctx.state
        out = client.output
        already_speaking = bool(out['audio']) and not out['ai_complete']
        if already_speaking:
            ai_started = True
        elif out['ai_complete']:
            # 上一轮回复已在进入本轮前结束（timing=response 落空），不再空等
            ai_started = False
        else:
            # 兜底：模型未按 timing 预期开始回复时，最多等 ai_start_fallback_seconds
            # 就放行到下一轮，不再空等 25s 并判整条用例执行失败
            fallback = float(self._cfg('ai_start_fallback_seconds', 10))
            ai_start_wait = min(
                float(plan.ai_start_timeout_s)
                if plan.ai_start_timeout_s is not None
                else float(self._cfg('ai_start_timeout_seconds', 25)),
                fallback)
            ai_started = client.wait_ai_speaking(
                start_timeout=ai_start_wait,
                stop_check=self._stop_check(ctx.task_id))

        state['before_size'] = len(client.output['audio'])
        if ai_started:
            return
        if plan.on_ai_not_started == 'fail':
            state['failure'] = {
                'round_number': ctx.round_number,
                'mode': RealtimeRoundMode.INTERRUPTION.value,
                'interrupt_mode': state['interrupt_mode'],
                'success': False,
                'error': 'AI 未按 timing 预期开始回复',
            }
            return
        # 等待超时 / 模型行为不符合 timing 预期：跳过本轮，直接播下一轮。
        # 不判失败，是否拒识/打断达标由评估维度基于已有音频判定。
        state['skipped_result'] = {
            'round_number': ctx.round_number,
            'mode': RealtimeRoundMode.INTERRUPTION.value,
            'interrupt_mode': state['interrupt_mode'],
            'success': True,
            'skipped': True,
            'skip_reason': 'AI 未按 timing 预期开始回复，跳过本轮',
        }

    def interrupt(self, ctx: RealtimeRoundContext,
                  plan: RoundExecutionPlan) -> None:
        """打断轮步骤②③④：打断点等待 → 推送打断音频 → barge-in 检测窗口。"""
        if ctx.round_mode != RealtimeRoundMode.INTERRUPTION.value:
            return
        state = ctx.state
        if state.get('failure') or state.get('skipped_result'):
            return
        client = ctx.client
        cfg = self._cfg
        chunk_ms = int(cfg('chunk_duration_ms', 100))
        interrupt_mode = state['interrupt_mode']
        interrupt_after_ms = state['interrupt_after_ms']
        state['chunk_ms'] = chunk_ms

        # ② 等打断点：fixed_delay 保持现状 sleep；output_duration 轮询已返回
        #    AI 音频长度（按采样率换算 ms）达 interrupt_after_ms
        if interrupt_mode == RealtimeInterruptMode.OUTPUT_DURATION.value:
            sample_rate = resolve_audio_sample_rate(
                ctx.api_config, direction='output')
            interrupt_trigger_ms = self._wait_output_duration(
                client, interrupt_after_ms, sample_rate, ctx.task_id,
                timeout=float(cfg('ai_complete_timeout_seconds', 60)))
        else:
            time.sleep(state['interrupt_delay_ms'] / 1000.0)
            interrupt_trigger_ms = state['interrupt_delay_ms']
        state['interrupt_trigger_ms'] = interrupt_trigger_ms

        # ③ 流式推送打断音频（RenderAudioStream 消费链路）+ commit
        # 时间轴素材：本轮的 AI 音频包含打断前已播 + 打断后新回复，统一按到达时刻对齐
        timeline_marks = []
        timeline_pcm = bytearray()
        state['timeline_marks'] = timeline_marks
        state['timeline_pcm'] = timeline_pcm
        chunks = self._render_chunks(
            ctx.api_config, ctx.round_config, ctx.case_config, ctx.task_id)
        # commit 前非阻塞排空事件队列：上一轮遗留（或 fixed_delay sleep 期间到达）的
        # user_speech_started / response_cancelled 若等到 mark_commit 之后才解析，
        # 会被传输层迟到过滤（ts < commit_ts）丢弃，导致 barge-in 漏检。
        self._drain_pending_events(client)
        client.mark_commit()
        for chunk in chunks:
            if chunk.sequence < 0 and chunk.message:
                state['failure'] = {
                    'round_number': ctx.round_number,
                    'mode': RealtimeRoundMode.INTERRUPTION.value,
                    'interrupt_mode': interrupt_mode,
                    'interrupt_trigger_ms': interrupt_trigger_ms,
                    'success': False,
                    'error': f'混音渲染失败: {chunk.message}',
                }
                return
            self._handle_control(ctx.task_id)
            pcm = base64.b64decode(chunk.data_b64)
            client.send_audio_chunk(chunk.data_b64)
            timeline_marks.append((time.time(), len(pcm)))
            timeline_pcm += pcm
            time.sleep(chunk_ms / 1000.0)
        client.commit_input()

        # ④ barge-in 检测窗口：等 user_speech_started / response_cancelled
        barge_in_window = float(cfg('barge_in_window_seconds', 5))
        deadline = time.time() + barge_in_window
        while time.time() < deadline:
            event = client.recv(timeout=0.5)
            etype = event.get('type')
            if etype in ('user_speech_started', 'response_cancelled'):
                break
            if etype == 'connection_closed':
                break
        state['at_window_end_size'] = len(client.output['audio'])
        state['barge_in_detected'] = client.output['barge_in_detected']

    def wait_for_finish(self, ctx: RealtimeRoundContext,
                        plan: RoundExecutionPlan) -> None:
        """正常轮等回复/观察窗口；打断轮步骤⑤等 AI 重新回复。"""
        client = ctx.client
        state = ctx.state
        if state.get('failure') or state.get('skipped_result'):
            return
        if ctx.round_mode != RealtimeRoundMode.INTERRUPTION.value:
            self._wait_normal_finish(ctx, plan)
            return

        # ⑤ 打断成功则等 AI 重新回复（INT-308 停止传播；INT-475 兜底超时收敛）
        renewed = False
        if state['barge_in_detected']:
            pacing = self._resolve_pacing(ctx.api_config, ctx.case_config)
            renewed = client.wait_ai_complete(
                start_timeout=pacing.effective_fallback_end_timeout(
                    float(self._cfg('ai_start_timeout_seconds', 25))),
                end_timeout=pacing.effective_fallback_end_timeout(
                    float(self._cfg('ai_complete_timeout_seconds', 60))),
                stop_check=self._stop_check(ctx.task_id))
        state['ai_renewed'] = renewed
        state['output'] = client.output
        # 打断后音频量 = 重新回复部分（整轮累计扣除打断窗口结束时已有量）
        state['after_size'] = max(
            len(client.output['audio']) - state['at_window_end_size'], 0)

    def _wait_normal_finish(self, ctx: RealtimeRoundContext,
                            plan: RoundExecutionPlan) -> None:
        client = ctx.client
        state = ctx.state
        if ctx.defer_reply:
            # timing=response：本轮回复不在这里等完，交给下一轮在「回复过程中」
            # 播放打断音频（下一轮进入打断分支时接管仍在进行的回复）
            state['output'] = client.output
            state['success'] = True
            state['error'] = None
            return
        ai_start_timeout = float(self._cfg('ai_start_timeout_seconds', 25))
        ai_complete_timeout = float(self._cfg('ai_complete_timeout_seconds', 60))
        if plan.expect_reply:
            pacing = self._resolve_pacing(ctx.api_config, ctx.case_config)
            # INT-308 停止传播 + INT-475 TIMEOUT_FALLBACK 兜底超时
            complete = client.wait_ai_complete(
                start_timeout=pacing.effective_fallback_end_timeout(ai_start_timeout),
                end_timeout=pacing.effective_fallback_end_timeout(ai_complete_timeout),
                stop_check=self._stop_check(ctx.task_id))
            output = client.output
            state['output'] = output
            state['success'] = bool(complete and output['ai_complete'])
            state['error'] = None if complete else 'AI 回复未在超时内完成'
            return
        # 拒识轮（timing=silence 等）：模型不应回复；给一个有界观察窗口，
        # 沉默/回复都收音频，行为好坏由 reject_judge 判定，执行层不判失败
        window = plan.observe_window_s
        if window is None:
            window = float(self._cfg('reject_reply_window_seconds', 5))
        client.wait_ai_complete(
            start_timeout=float(window), end_timeout=float(window),
            stop_check=self._stop_check(ctx.task_id))
        state['output'] = client.output
        state['success'] = True
        state['error'] = None

    def collect(self, ctx: RealtimeRoundContext,
                plan: RoundExecutionPlan) -> RoundObservation:
        """采集本轮事实；``metadata['result']`` 为结果骨架，落库由执行器完成。"""
        state = ctx.state
        latency = round(time.time() - state.get('start_time', time.time()), 3)
        if state.get('failure'):
            result = dict(state['failure'])
            result.setdefault('latency', latency)
            return RoundObservation(
                round_number=ctx.round_number, success=False,
                error=result.get('error', ''),
                metadata={'result': result})
        if state.get('skipped_result'):
            result = dict(state['skipped_result'])
            result.setdefault('latency', latency)
            return RoundObservation(
                round_number=ctx.round_number, success=True, skipped=True,
                skip_reason=result.get('skip_reason', ''),
                metadata={'result': result})

        client = ctx.client
        output = state['output']
        timeline = None
        if state.get('timeline_marks'):
            timeline = {
                'round_number': ctx.round_number,
                'input_marks': state['timeline_marks'],
                'input_pcm': bytes(state['timeline_pcm']),
                'input_end_ts': state['timeline_marks'][-1][0]
                                + state['chunk_ms'] / 1000.0,
                'ai_marks': getattr(client, 'ai_audio_marks', []),
                'ai_pcm': bytes(output['audio']),
            }

        if ctx.round_mode == RealtimeRoundMode.INTERRUPTION.value:
            result = {
                'round_number': ctx.round_number,
                'mode': RealtimeRoundMode.INTERRUPTION.value,
                # 打断点依据：模式 + 触发点时长 + output_duration 阈值
                'interrupt_mode': state['interrupt_mode'],
                'interrupt_trigger_ms': state['interrupt_trigger_ms'],
                'interrupt_after_ms': state['interrupt_after_ms'],
                # 执行层 success 只表示流程跑完；打断是否达标由评估维度判定
                'success': True,
                'latency': latency,
                'barge_in_detected': state['barge_in_detected'],
                'barge_in_latency_ms': output['barge_in_latency_ms'],
                'interruption_delay_ms': state['interrupt_delay_ms'],
                'ai_response_before_interrupt_size': state['before_size'],
                'ai_response_after_interrupt_size': state['after_size'],
                'ai_renewed': state['ai_renewed'],
                'answer_text': output['text'],
                'error': None,
            }
            obs = RoundObservation(
                round_number=ctx.round_number, success=True,
                barge_in_detected=state['barge_in_detected'],
                ai_renewed=state['ai_renewed'])
        else:
            result = {
                'round_number': ctx.round_number,
                'mode': RealtimeRoundMode.NORMAL.value,
                'success': state['success'],
                'reply_deferred': bool(ctx.defer_reply),
                'latency': latency,
                'input_chunk_count': state['input_chunk_count'],
                'input_interrupted': state['input_interrupted'],
                'output_audio_size': len(output['audio']),
                'answer_text': output['text'],
                'first_frame_latency_ms': output['latency_ms'],
                'frame_count': len(output['frame_results']),
                'error': state['error'],
            }
            obs = RoundObservation(
                round_number=ctx.round_number, success=state['success'],
                error=state['error'] or '')

        obs.metadata = {
            'result': result,
            'output': output,
            'input_pcm': bytes(state.get('timeline_pcm') or b''),
            'ai_pcm': bytes(output['audio']),
            'timeline': timeline,
            'defer_reply': bool(ctx.defer_reply),
        }
        return obs

    def post_process(self, ctx: RealtimeRoundContext,
                     observation: RoundObservation) -> None:
        """轮次收尾由执行器统一处理（reset_round_state / 时间轴拼接）。"""

    def teardown(self, case_context: Any) -> None:
        """连接由执行器关闭，驱动无额外清理。"""

    # ── 内部辅助 ──
    def _drain_pending_events(self, client, limit: int = 200) -> None:
        """非阻塞排空当前已到达事件（解析即生效，避免 commit 基线后误判迟到）。"""
        for _ in range(limit):
            try:
                event = client.recv(timeout=0)
            except Exception:      # 连接已收敛：交给后续步骤收敛
                return
            if not isinstance(event, dict):
                return
            if event.get('type') in ('recv_timeout', 'connection_closed', 'error'):
                return

    def _wait_output_duration(self, client, interrupt_after_ms, sample_rate,
                              task_id, timeout=60.0) -> float:
        """output_duration 打断点等待：轮询已返回 AI 音频长度达阈值，返回触发时长 ms。

        复用 before_size 累计机制（client.output['audio']），每次 recv() 后按
        采样率换算已返回音频毫秒数，≥ interrupt_after_ms 即返回。AI 输出 turn
        结束、打断信号已到、连接收敛或任务停止时提前返回（不无限等待）。
        """
        stop_check = self._stop_check(task_id)
        deadline = time.time() + max(float(timeout), 0)
        while time.time() < deadline:
            audio_ms = audio_bytes_to_ms(len(client.output['audio']), sample_rate)
            if audio_ms >= interrupt_after_ms:
                return round(audio_ms, 3)
            event = client.recv(timeout=0.2)
            etype = event.get('type')
            if etype in (RealtimeFrameType.AI_AUDIO_DONE.value,
                         RealtimeFrameType.AI_TEXT_DONE.value,
                         RealtimeFrameType.USER_SPEECH_STARTED.value,
                         RealtimeFrameType.RESPONSE_CANCELLED.value,
                         RealtimeFrameType.CONNECTION_CLOSED.value,
                         RealtimeFrameType.ERROR.value):
                break
            if stop_check is not None and stop_check():
                break
        return round(audio_bytes_to_ms(len(client.output['audio']), sample_rate), 3)
