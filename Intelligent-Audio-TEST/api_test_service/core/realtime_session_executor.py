# -*- coding: utf-8 -*-
"""Realtime 多轮流式会话执行器（INT-61）

与 APISessionExecutor 平级的第三类执行器，由 APIExecutor 按 device_type
运行时分发（websocket_api → 本执行器，http_api → APISessionExecutor 不变）。

实例内闭环：WS 长连接与帧状态封闭在接单实例内存中；会话亲和经
RealtimeSessionRegistry（session:bind:{task_id}）记录 task → 实例绑定，
双副本下同会话粘同实例，绑定实例失联自动重路由。

流式双通道：frame（逐帧归一化事件）+ summary（会话汇总）经
RealtimeStreamPublisher 推送（REPORT_EVENTS 领域事件 + sse_events SSE 桥）。

混音渲染（INT-82 接线）：多源时间轴混音在 audio_service RenderAudioStream
进程内完成（08 设计文档 §7.1）；本执行器经 RoundRenderService → ACL 端口
「组装请求 + 消费 chunk」，逐 chunk 推送 WS 并按 chunk 时长 sleep 模拟实时速率，
不得直调 gRPC stub。

SPL 对称：推送增益与 AI 输出实测口径均经 ApiRmsSplService（被测 API 数字域
RMS→SPL 映射），与 E2E/API 结果对称可比。

评估异步：summary 落库后提交 evaluation_service 评估队列，不阻塞会话收尾。
"""
import io
import json
import logging
import time
import wave
from typing import Optional

from shared.constants.device_fields import (
    RESULT_AUDIO_ARCHIVE_KEY,
    RESULT_AUDIO_RESPONSE_KEY,
)
from shared.models.common_enums import (
    AdapterProtocol,
    RealtimeFrameType,
    RealtimePacingStrategy,
    RealtimeRoundMode,
)
from shared.utils.config_manager import config_manager
from shared.utils.timeline_text import build_timeline_text, split_text_by_durations
from shared.utils.api_key_provider import (
    endpoint_rotation_key,
    resolver_from_config,
)
from api_test_service.application.case_runner import CaseRunner, CaseRunHooks
from api_test_service.application.realtime_round_driver import (
    RealtimeRoundContext,
    RealtimeVoiceLlmRoundDriver,
    audio_bytes_to_ms,
)
from api_test_service.application.round_render_service import RoundRenderService
from api_test_service.core import eval_output_collector, evaluation_submitter
from api_test_service.core.eval_output_collector import collect_round_eval_fields
from api_test_service.core.evaluation_submitter import (
    has_overall_evaluation_dimensions,
    round_evaluation_enabled,
    submit_case_evaluation,
)
from api_test_service.domain.entities.api import resolve_audio_sample_rate
from api_test_service.domain.services.api_rms_spl_service import ApiRmsSplService
from api_test_service.domain.services.realtime_pacing_service import (
    RealtimePacingContext,
    RealtimePacingService,
)
from api_test_service.domain.value_objects.round_execution_plan import (
    RoundExecutionPlan,
)
from api_test_service.infrastructure.acl import (
    AudioConfigAclRepositoryImpl,
    AudioRenderACLRepositoryImpl,
)
from api_test_service.infrastructure.adapters import (
    _ADAPTER_TYPE_CONFIG_KEY,
    adapter_type_from_config,
    vendor_adapter_registry,
)
from api_test_service.infrastructure.messaging import RealtimeStreamPublisher
from api_test_service.infrastructure.adapters.realtime.transport.v1 import RealtimeWSClient
from api_test_service.infrastructure.persistence.api_rms_spl_repository import (
    ApiRmsSplRepositoryImpl,
)
from shared.utils.realtime_session_registry import RealtimeSessionRegistry

logger = logging.getLogger(__name__)


def _render_placeholders(value, context):
    """把模板中的 ``{{key}}`` 替换为 context 里的值（支持嵌套 dict / list）。"""
    if isinstance(value, dict):
        return {k: _render_placeholders(v, context) for k, v in value.items()}
    if isinstance(value, list):
        return [_render_placeholders(v, context) for v in value]
    if isinstance(value, str):
        for key, item in (context or {}).items():
            value = value.replace('{{' + str(key) + '}}', str(item))
    return value


def _is_quota_exceeded(detail) -> bool:
    """厂商实时会话并发配额错误判定（火山 45000292 / 通用 quota、concurrency 文案）。

    仅配额类错误允许退避重试；鉴权、协议错误重试无意义，立即失败。
    """
    text = str(detail or '').lower()
    return any(k in text for k in ('45000292', 'quota', 'concurrency'))


def _plan_paced_chunks(pcm: bytes, marks, rate: int, t0: float):
    """AI 轨逐 chunk 落位计划：[(起始字节, chunk), ...] + 实际落位末尾字节。

    入参 marks 为「(到达时间戳, 字节数)」列表（client.ai_audio_marks），pcm 为
    同一轮 AI 回传音频的连续拼接。落位规则：

    - 同一 burst 内（到达时刻早于上一块末尾）→ 紧接上一块，不重叠、不丢音频；
    - burst 之间（到达时刻晚于上一块末尾）→ 按到达时刻落位，保留真实停顿；
    - marks 与 pcm 长度不齐时，剩余尾巴紧接最后一块（不丢音频）。

    旧实现从首帧起连续铺满，把「模型停下再开口」的停顿压掉，评估侧看不到
    m_next 恢复段，打断时延全部无值（任务 541 一次打断用例根因）。
    """
    plan = []
    cursor = 0
    offset = 0
    for ts, size in marks:
        size = int(size or 0)
        if size <= 0:
            continue
        chunk = pcm[offset:offset + size]
        if not chunk:
            break
        start = max(cursor, max(0, int(round((ts - t0) * rate))) * 2)
        plan.append((start, chunk))
        cursor = start + len(chunk)
        offset += size
    if offset < len(pcm) and plan:
        # 末块之后仍有字节（到达标记缺失/截断）→ 紧接，保证音频不丢
        plan.append((cursor, pcm[offset:]))
        cursor += len(pcm) - offset
    return plan, cursor


#: AI 语音片段切分的最小停顿（毫秒）：小于该值的 chunk 间隔视为同一次连续说话
AI_BURST_GAP_SPLIT_MS = 200


def _ai_burst_ranges(plan, out_rate: int) -> list:
    """AI 落位计划 → 语音片段毫秒区间 ``[[start_ms, end_ms], ...]``（去停顿）。

    ``_plan_paced_chunks`` 在 burst 内紧接（start == 上一块末尾），burst 之间按
    到达时刻留出真实停顿；这里把停顿（≥ AI_BURST_GAP_SPLIT_MS）切成独立片段，
    供 STM/RTTM 按真实说话段输出，而不是把整轮压成一条连续色条。
    """
    if not plan or out_rate <= 0:
        return []

    def _ms(byte_offset: int) -> int:
        return round(byte_offset / 2 / out_rate * 1000)

    bursts = []
    cur_start = None
    cur_end = None
    for start, chunk in plan:
        end = start + len(chunk)
        if cur_start is None:
            cur_start, cur_end = start, end
            continue
        gap_ms = (start - cur_end) / 2 / out_rate * 1000
        if gap_ms >= AI_BURST_GAP_SPLIT_MS:
            bursts.append([_ms(cur_start), _ms(cur_end)])
            cur_start, cur_end = start, end
        else:
            cur_end = max(cur_end, end)
    if cur_start is not None and cur_end is not None:
        bursts.append([_ms(cur_start), _ms(cur_end)])
    return bursts


# 算法字段映射 / 评估入队 ACL 由 core/eval_output_collector 与
# core/evaluation_submitter 统一持有（INT-1790 提库）。本模块保留同名引用作为
# 既有单测 / 集成测试的替身注入点（rt_mod._algo_acl / rt_mod._evaluation_acl）。
_algo_acl = eval_output_collector._algo_acl
_evaluation_acl = evaluation_submitter._evaluation_acl

# 密钥链解析器（UC-0901 扩展流程 3a）：case_config → meta → env
# OPENAI_API_KEY 逐级回退，各级键名经 config_manager secrets 段配置
_key_resolver = resolver_from_config(config_manager.get_value)


class RealtimeSessionExecutor:
    """Realtime API 多轮流式会话执行器"""

    def __init__(self, executor):
        self._executor = executor
        self._spl_repo = ApiRmsSplRepositoryImpl()
        self._spl_service = ApiRmsSplService(self._spl_repo)
        # 混音渲染经 ACL 端口出站（RenderService 消费链路，INT-82 接线）
        self._render_service = RoundRenderService(
            AudioRenderACLRepositoryImpl(), spl_repo=self._spl_repo,
            audio_acl=AudioConfigAclRepositoryImpl())
        self._publisher = RealtimeStreamPublisher()
        self._session_registry = RealtimeSessionRegistry(
            bind_ttl_seconds=int(config_manager.get_value(
                'realtime_session', 'bind_ttl_seconds', 3600)))
        self._pacing_service = RealtimePacingService()
        self._frame_seq = 0

    @property
    def _log(self):
        return self._executor._log

    # ── 配置化参数（无魔法数字）──
    def _cfg(self, key, default):
        return config_manager.get_value('realtime_session', key, default)

    def _resolve_interrupt_cfg(self, round_config, api_config, case_config,
                               key, default):
        """打断轮打断点配置兜底链（INT-2080）：round_config → api.meta → 用例 → 全局 → 默认。

        与既有 interruption_delay_ms 取值语义一致（round 级 0/空值回退下一级），
        fixed_delay 缺省行为不变（零回归）。interrupt_mode / interrupt_after_ms /
        interruption_delay_ms 三个键共用本链。
        """
        value = None
        if isinstance(round_config, dict):
            value = round_config.get(key)
        if not value:
            meta = getattr(api_config, 'meta', None) or {}
            if isinstance(meta, dict):
                value = meta.get(key)
        if not value and isinstance(case_config, dict):
            value = case_config.get(key)
        if not value:
            value = self._cfg(key, default)
        return default if value is None else value

    def _stop_check(self, task_id):
        """INT-308 停止检测回调工厂（INT-316 向后兼容）：执行器带 ControlMixin
        （生产 APIExecutor）才有 _is_task_stopped；鸭子类型替身缺失时不启用
        停止检测（stop_check=None），等待行为退回 INT-308 之前的纯超时语义。"""
        stopped = getattr(self._executor, '_is_task_stopped', None)
        if stopped is None:
            return None
        return lambda: stopped(task_id)

    # ── 执行入口 ──
    def execute(self, task_id, tc_rel_id, data, case_config) -> bool:
        case_name = data['case_name']
        test_case_id = data['test_case_id']
        algorithm_type = data.get('algorithm_type', 'voice_llm')
        api_configs = data['api_configs']

        rounds = case_config.get('rounds') or []
        session_config = case_config.get('session', {})
        chunk_ms = int(self._cfg('chunk_duration_ms', 100))

        self._log(level='INFO',
                  content=f"开始 Realtime 流式会话执行: {case_name}, 共 {len(rounds)} 轮, "
                          f"chunk={chunk_ms}ms",
                  task_id=task_id, test_case_id=test_case_id)

        for api_config in api_configs:
            self._executor._handle_control(task_id)
            api_id = api_config.id

            max_process = getattr(api_config, 'default_max_process', None) or \
                config_manager.get_value('api_executor', 'default_max_process', 5)
            if not self._executor._concurrency.acquire(api_id, task_id, tc_rel_id,
                                                       max_process=max_process):
                self._log(level='ERROR', content=f"API {api_id} 执行权获取失败，跳过",
                          task_id=task_id, api_id=api_id)
                continue

            try:
                self._execute_for_api(task_id, tc_rel_id, data, case_config,
                                      api_config, rounds, session_config, chunk_ms)
            finally:
                self._executor._concurrency.release(api_id, task_id)

        return True

    def _execute_for_api(self, task_id, tc_rel_id, data, case_config,
                         api_config, rounds, session_config, chunk_ms):
        """单 API 的 Realtime 会话：绑定亲和 → WS 连接 → 多轮 → 聚合落库 → 评估"""
        api_id = api_config.id
        test_case_id = data['test_case_id']
        algorithm_type = data.get('algorithm_type', 'voice_llm')

        # 会话亲和：绑定 task → 本实例（双副本同会话粘同实例）
        instance_id, bound = self._session_registry.bind(task_id)
        self._log(level='INFO',
                  content=f"Realtime 会话亲和绑定: instance={instance_id}, "
                          f"redis_bound={bound}",
                  task_id=task_id, api_id=api_id)

        client = None
        session_id = f"rt-{task_id}-{api_id}"
        try:
            url = self._resolve_ws_url(api_config)
            headers = self._resolve_ws_headers(
                api_config,
                case_api_key=self._case_level_key(
                    data.get('api_specific_config'), case_config))
            session_cfg = self._build_session_config(api_config, session_config)
            first_frame = self._build_first_frame(api_config, session_cfg)
            client = self._open_session_with_quota_retry(
                task_id, test_case_id, session_id, data, case_config, api_config,
                url, headers, chunk_ms, session_cfg, first_frame)

            # 逐轮明细 + 原始帧：只供本地冷存 detail 文件，不写入 algorithm_result
            round_details = []
            session_ai_audio = bytearray()
            # 会话级时间轴素材：每轮用户输入/AI 音频的发送与到达时间戳
            timeline_rounds = []
            # INT-305：用例被移除（执行中删除）→ 本用例静默收敛
            _is_case_removed = getattr(self._executor, '_is_case_removed', None)
            hooks_state = {'pending_reply': False}

            def _should_stop():
                # 每轮开始前消费停止指令，并检查用例是否已被移除
                self._executor._handle_control(task_id)
                return bool(_is_case_removed
                            and _is_case_removed(task_id, test_case_id))

            def _before_round(round_idx, round_config, round_number):
                self._executor.execution_engine.update_case_round_progress(
                    task_id, tc_rel_id, round_idx, len(rounds))

            def _create_context(round_idx, round_config, round_number, plan, state):
                # 轮次边界重置（连接跨轮保持，状态按轮归零，会话级音频由本执行器
                # 拼接）。timing=response 时上一轮回复仍在流中，此处不得清零。
                # 打断轮进入前记录上一轮回复是否已结束（reset 会清 ai_complete）
                prev_reply_finished = bool(client.output.get('ai_complete'))
                if not state.get('pending_reply'):
                    client.reset_round_state()
                else:
                    # 只清打断基线：上一轮回复音频/帧仍需保留；迟到的
                    # speech_started 参与本轮判定会算出差值为负的打断时延
                    reset_barge = getattr(client, 'reset_barge_in_baseline', None)
                    if reset_barge is not None:
                        reset_barge()
                next_plan = None
                next_idx = round_idx + 1
                if next_idx < len(rounds) and isinstance(rounds[next_idx], dict):
                    next_plan = self._round_driver().build_plan(rounds[next_idx])
                return self._build_round_context(
                    client, api_config, round_config, round_number, task_id,
                    case_config, algorithm_type=algorithm_type, plan=plan,
                    test_case_id=test_case_id,
                    defer_reply=bool(next_plan and next_plan.play_during_reply),
                    prev_reply_pending=bool(state.get('pending_reply')),
                    round_index=round_idx, total_rounds=len(rounds),
                    prev_reply_finished=prev_reply_finished)

            def _on_error(ctx, round_number, exc):
                import traceback
                self._log(level='ERROR',
                          content=f"Realtime 第 {round_number} 轮异常: {exc}\n"
                                  f"{traceback.format_exc()}",
                          task_id=task_id, api_id=api_id)

            def _finalize(ctx, result, observation):
                if observation is not None:
                    result = self._finalize_round_result(
                        ctx, observation, api_config, ctx.round_config,
                        algorithm_type)
                    result.setdefault('round_number', ctx.round_number)
                hooks_state['pending_reply'] = bool(result.get('reply_deferred'))
                timeline = result.pop('_timeline', None)
                if timeline:
                    # 轮次类型 / 用例参数随 timeline 一起下发：报告端只注册 timeline
                    # 一个 json 字段即可拿到「每轮窗口 + 正常/打断/拒识」全部信息
                    cfg = ctx.round_config or {}
                    params = {
                        str(p.get('field_code')): p.get('field_value')
                        for p in (cfg.get('algorithm_params') or [])
                        if isinstance(p, dict)
                    }
                    timeline['mode'] = result.get('mode') or 'normal'
                    timeline['reply_deferred'] = bool(result.get('reply_deferred'))
                    # 结果文本随轮次下发：STM/RTTM 文本列与报告时间轴 hover 直接展示
                    reply_text = result.get('answer_text')
                    if reply_text is None:
                        output = result.get('output')
                        if isinstance(output, dict):
                            reply_text = output.get('answer')
                    timeline['reply_text'] = str(reply_text or '')
                    reply_blocks = list(getattr(client, 'reply_blocks', None) or [])
                    timeline['reply_texts'] = [
                        ' '.join(str(b.get('text') or '').split()) for b in reply_blocks
                    ]
                    try:
                        out_rate = resolve_audio_sample_rate(api_config, direction='output')
                        timeline['reply_audio_ms'] = [
                            round(float(b.get('audio_bytes') or 0) / 2 / out_rate * 1000, 3)
                            for b in reply_blocks
                        ]
                    except Exception:
                        timeline['reply_audio_ms'] = []
                    timeline['question_text'] = self._round_question_text(
                        case_config, ctx.round_number)
                    for code in ('is_reject', 'is_interruption', 'timing', 'type', 'stop_intent'):
                        if code in params:
                            timeline[code] = params[code]
                    timeline_rounds.append(timeline)
                round_output = client.output
                # 回复被顺延到下一轮（timing=response）时音频累计不清零，这段
                # 音频由下一轮统一收割，此处不重复累加，避免会话音频双计
                if not result.get('reply_deferred'):
                    session_ai_audio.extend(round_output['audio'])
                result['frame_count'] = len(round_output['frame_results'])
                # 逐轮明细快照：round result + 归一化帧 + 厂商原始事件（含音频 base64）
                round_details.append(dict(
                    result, frames=round_output.get('frame_results', []),
                    raw_events=client.raw_events()))
                return result

            run = CaseRunner(self._round_driver()).run_case(
                rounds,
                hooks=CaseRunHooks(
                    create_context=_create_context,
                    finalize=_finalize,
                    before_round=_before_round,
                    on_error=_on_error,
                    should_stop=_should_stop,
                    state=hooks_state))
            if run.stopped:
                self._log(level='INFO', content=f"用例 {case_name} 已被移除，中断会话轮次",
                          task_id=task_id, test_case_id=test_case_id)
                return False
            round_results = run.results
            all_success = run.all_success

            aggregated = self._aggregate(round_results, bytes(session_ai_audio),
                                         api_config)
            # 结果音频 WAV 头必须按「回传格式（output）」写：表单下行 input 与回传
            # output 采样率可不同（本例 16k 上行 / 24k 回传），沿用 input 会导致
            # 播放变速变调，与 API 配置里的输出格式不一致。
            aggregated[RESULT_AUDIO_ARCHIVE_KEY] = self._save_ai_audio(
                bytes(session_ai_audio), task_id, test_case_id,
                sample_rate=resolve_audio_sample_rate(api_config, direction='output'))
            # AI 输出音频归档路径并入 algorithm_result，随结果落库与评估入参下发
            aggregated['algorithm_result'][RESULT_AUDIO_ARCHIVE_KEY] = aggregated[RESULT_AUDIO_ARCHIVE_KEY]
            # API 测试无设备录音，执行详情页的音频播放只认 audio_file 输出字段，
            # 而 API 输出声明里的音频键名是 response_audio（ai_wav 仅内部归档），
            # 故同值再写一份 response_audio，详情快照才会带出可播放项。
            aggregated[RESULT_AUDIO_RESPONSE_KEY] = aggregated[RESULT_AUDIO_ARCHIVE_KEY]
            aggregated['algorithm_result'][RESULT_AUDIO_RESPONSE_KEY] = aggregated[RESULT_AUDIO_ARCHIVE_KEY]
            # 会话级时间轴音频：用户输入与 AI 回传分别按真实发送/到达时刻对齐
            # （轮间静默保留），便于直接测量回复时延
            timeline = self._save_timeline_audios(
                timeline_rounds, task_id, test_case_id, api_config)
            if timeline:
                aggregated['timeline'] = timeline
                aggregated['algorithm_result']['timeline'] = timeline
                # VOICE_LLM 说话人时间轴：会话 timeline → user/ai 双轨段 →
                # STM/RTTM 文本（前端时间轴对比直接解析，不声明字段的算法自动忽略）
                aggregated['algorithm_result'].update(build_timeline_text(
                    self._timeline_segments(timeline), file_name='realtime_session'))
                # turn_eval 多轮整体评估的入参口径（full_timeline_judge.evaluate）：
                # 只取「末轮 rounds[-1] 的 user_wav + ai_wav」作为会话累积录音，
                # 与合并后的全部 played_audios 做一次对齐 + ASR 后切轮。
                # 非末轮已在 _execute_round 内按轮归档独立 ai_wav；末轮仍回填
                # 会话级时间轴双轨（同一 t0、保留轮间静默），否则末轮只含单轮
                # 音频、与累积用户轨不一致，会触发 "Reply predates this user turn"。
                session_user_wav = timeline.get('user_input_wav') or ''
                session_ai_wav = timeline.get('ai_output_wav') or ''
                if session_user_wav:
                    aggregated['algorithm_result']['user_wav'] = session_user_wav
                if session_ai_wav:
                    aggregated['algorithm_result']['ai_wav'] = session_ai_wav
                if round_results:
                    last_output = round_results[-1].get('output')
                    if isinstance(last_output, dict):
                        if session_user_wav:
                            last_output['user_wav'] = session_user_wav
                        if session_ai_wav:
                            last_output['ai_wav'] = session_ai_wav
            result_id = self._executor._result_processor.create_multi_round_test_result(
                task_id=task_id, test_case_id=test_case_id, api_config_id=api_id,
                algorithm_type=algorithm_type, aggregated=aggregated,
                success=all_success, tc_rel_id=tc_rel_id,
                reference_params=(case_config or {}).get('reference_params', {}),
                rounds_detail=round_details)
            aggregated['result_id'] = result_id

            # summary 通道推送（会话汇总落库后）
            self._publisher.publish_summary(
                task_id, test_case_id, session_id=session_id,
                summary={
                    'success': all_success,
                    'round_count': aggregated.get('round_count', 0),
                    'total_latency': aggregated.get('total_latency', 0),
                    'avg_latency': aggregated.get('algorithm_result', {}).get('avg_latency', 0),
                    'barge_in_total': aggregated.get('algorithm_result', {}).get('barge_in_total', 0),
                    'barge_in_success_rate': aggregated.get('algorithm_result', {}).get('barge_in_success_rate', 0),
                    'ai_output_rms_dbfs': aggregated.get('ai_output_rms_dbfs'),
                    'ai_output_spl_db': aggregated.get('ai_output_spl_db'),
                    'rounds': aggregated.get('algorithm_result', {}).get('rounds', []),
                })

            if result_id and all_success:
                # 逐轮评估（0 基轮下标）+ 整体评估（None），与 E2E 同口径
                _case_cfg = case_config or {}
                _submitted = False
                for _round_idx in range(len(round_results)):
                    if not round_evaluation_enabled(_case_cfg, _round_idx):
                        continue
                    self._submit_evaluation(
                        task_id, result_id, test_case_id, case_config, data,
                        algorithm_type, aggregated, api_id,
                        round_number=_round_idx)
                    _submitted = True
                if has_overall_evaluation_dimensions(_case_cfg) or not _submitted:
                    self._submit_evaluation(
                        task_id, result_id, test_case_id, case_config, data,
                        algorithm_type, aggregated, api_id, round_number=None)

            self._refresh_progress(task_id)
            return all_success
        except Exception as e:
            import traceback
            error_msg = f"API {api_id} Realtime 会话执行异常: {e}"
            self._log(level='ERROR', content=f"{error_msg}\n{traceback.format_exc()}",
                      task_id=task_id, api_id=api_id)
            self._executor._result_processor.update_task_case_failure(
                task_id, tc_rel_id, error_msg)
            return False
        finally:
            if client is not None:
                client.close()
            self._session_registry.release(task_id)

    def _open_session_with_quota_retry(self, task_id, test_case_id, session_id,
                                       data, case_config, api_config, url,
                                       headers, chunk_ms, session_cfg,
                                       first_frame):
        """建连并完成首帧确认；厂商并发配额不足时指数退避重试。

        厂商实时会话并发配额是外部资源，被占满时（45000292 / quota exceeded）
        用指数退避重试，配额释放后自动续上；鉴权、协议类错误重试无意义，
        立即失败。返回已确认的 client（失败抛 ConnectionError）。
        """
        max_attempts = max(1, int(
            self._cfg('handshake_retry_max_attempts', 4)))
        base_delay = float(self._cfg('handshake_retry_base_seconds', 5))
        max_delay = float(self._cfg('handshake_retry_max_seconds', 60))
        for attempt in range(1, max_attempts + 1):
            client = self._resolve_realtime_transport(
                api_config, case_config, data.get('api_specific_config'),
                url, headers, chunk_ms, task_id, test_case_id, session_id,
                # INT-839：被测 API 网络代理（websocket-client 代理参数注入，
                # 适配器路径与 RealtimeWSClient 默认路径同口径透传）
                proxy_type=getattr(api_config, 'proxy_type', None),
                proxy_url=getattr(api_config, 'proxy_url', None))
            if not client.connect():
                raise ConnectionError(f"Realtime WS 连接失败: {url}")
            if client.pre_process(session_cfg, first_frame=first_frame):
                return client
            detail = getattr(client, 'last_error', None)
            client.close()
            if attempt >= max_attempts or not _is_quota_exceeded(detail):
                raise ConnectionError(
                    "Realtime 会话配置未确认（session.updated 超时）"
                    + (f": {detail}" if detail else ""))
            delay = min(base_delay * (2 ** (attempt - 1)), max_delay)
            self._log(
                level='WARNING',
                content=f"厂商实时会话并发配额不足，{delay:.0f}s 后重试"
                        f"（第 {attempt}/{max_attempts} 次）: {detail}",
                task_id=task_id, api_id=api_config.id)
            time.sleep(delay)
        raise ConnectionError("Realtime 会话配置未确认（session.updated 超时）")

    def _resolve_realtime_transport(self, api_config, case_config, api_specific_config,
                                    url, headers, chunk_ms, task_id, test_case_id,
                                    session_id, *, proxy_type=None, proxy_url=None):
        """Realtime 传输对象工厂（INT-497 最小接线，仅替换构造对象一处）

        INT-1299 分发表驱动化：不再用 if/else 白名单，统一经注册表表驱动入口
        resolve_for(REALTIME, flat_key) 查表——配置了 REALTIME 品牌适配器
        （vendor_adapter=openai / openai_realtime）命中映射 → 严格分发
        （resolve 失败必须抛错，不静默回退 RealtimeWSClient，防双通道语义歧义）；
        未映射（api_driver / mock / 未配置）→ None → 保持既有 RealtimeWSClient
        默认行为（向后兼容）。新增厂商只加注册表维度与实现，本方法零改动。
        轮次编排零改动——适配器暴露 RealtimeWSClient 同形方法面。

        配置来源与 HTTP 路径同口径：api_specific_config（API 级）优先，
        回退 case_config（用例级），再经 api.meta（adapter_type_from_config 内置）。
        proxy_type / proxy_url（INT-839）两条路径同口径透传，避免新适配器
        路径静默丢失基线已具备的被测 API 网络代理能力。
        """
        sel_config = dict(api_specific_config or {})
        if isinstance(case_config, dict):
            for key in (_ADAPTER_TYPE_CONFIG_KEY,):
                if key not in sel_config and case_config.get(key) is not None:
                    sel_config[key] = case_config[key]
        a_type = adapter_type_from_config(api_config, sel_config)
        adapter_cls = vendor_adapter_registry.resolve_for(
            AdapterProtocol.REALTIME, a_type)
        if adapter_cls is not None:
            return adapter_cls(
                api_config=api_config, case_config=case_config, endpoint=url,
                headers=headers,
                event_listener=lambda frame: self._on_frame(
                    task_id, test_case_id, session_id, frame),
                chunk_duration_ms=chunk_ms,
                test_case_id=test_case_id, task_id=task_id,
                proxy_type=proxy_type, proxy_url=proxy_url)
        return RealtimeWSClient(
            url, headers=headers,
            vendor=(getattr(api_config, 'vendor', None) or 'openai'),
            event_listener=lambda frame: self._on_frame(
                task_id, test_case_id, session_id, frame),
            chunk_duration_ms=chunk_ms,
            proxy_type=proxy_type, proxy_url=proxy_url,
            # WS 音频帧方言（apis.meta.audio_frame）：未配置走默认 append 载荷
            audio_frame=(getattr(api_config, 'meta', None) or {}).get('audio_frame'),
        )

    # ── 轮次执行 ──
    @staticmethod
    def _resolve_round_mode(client, round_config, plan,
                            prev_reply_pending=False) -> str:
        """本轮模式：计划显式要求或上一轮回复仍在流中 → 打断轮，否则正常轮。"""
        if isinstance(plan, RoundExecutionPlan):
            play_during_reply = plan.play_during_reply
        else:
            play_during_reply = bool((plan or {}).get('play_during_reply'))
        mode = client.resolve_round_mode(round_config)
        if play_during_reply or (
                prev_reply_pending and mode == RealtimeRoundMode.INTERRUPTION):
            return RealtimeRoundMode.INTERRUPTION.value
        return RealtimeRoundMode.NORMAL.value

    def _build_round_context(self, client, api_config, round_config,
                             round_number, task_id, case_config,
                             algorithm_type=None, plan=None, defer_reply=False,
                             prev_reply_pending=False, round_index=None,
                             total_rounds=None, prev_reply_finished=False,
                             test_case_id=None,
                             ) -> RealtimeRoundContext:
        return RealtimeRoundContext(
            client=client, api_config=api_config, round_config=round_config,
            round_number=round_number, task_id=task_id, case_config=case_config,
            test_case_id=test_case_id,
            algorithm_type=algorithm_type,
            round_mode=self._resolve_round_mode(
                client, round_config, plan, prev_reply_pending),
            defer_reply=defer_reply,
            round_index=round_index, total_rounds=total_rounds,
            prev_reply_finished=prev_reply_finished)

    def _execute_round(self, client, api_config, round_config, round_number,
                       total_rounds, task_id, case_config,
                       algorithm_type=None, plan=None, defer_reply=False,
                       prev_reply_pending=False) -> dict:
        """轮次分发：正常轮 / 打断轮。

        is_interruption 是用例标注口径（「本轮不等待模型完成，实际打断轮是下一轮」，
        见 seed_interruption_v2），不能单独作为「本轮即打断轮」的执行依据——首轮
        命中会去等一段并不存在的 AI 回复，25s 后误报「AI 未开始说话，无法打断」。
        真正的打断轮只由两种意图触发：本轮在上一轮回复过程中播放（timing=response
        → play_during_reply），或上一轮回复确实仍在流中（prev_reply_pending）且
        传输层按厂商方言判定为打断轮。
        """
        # INT-1299：轮次模式经传输对象 resolve_round_mode 归一化（默认 is_interruption，
        # 内部 _as_bool 类型兼容；厂商方言字段覆写），executor 不再自行 get 字段。
        mode = self._resolve_round_mode(
            client, round_config, plan, prev_reply_pending)
        if mode == RealtimeRoundMode.INTERRUPTION.value:
            return self._execute_interruption_round(
                client, api_config, round_config, round_number, task_id,
                case_config, algorithm_type=algorithm_type, plan=plan)
        return self._execute_normal_round(
            client, api_config, round_config, round_number, task_id, case_config,
            algorithm_type=algorithm_type, plan=plan, defer_reply=defer_reply,
            total_rounds=total_rounds)

    def _execute_normal_round(self, client, api_config, round_config,
                              round_number, task_id, case_config,
                              algorithm_type=None, plan=None,
                              defer_reply=False, total_rounds=None) -> dict:
        """正常轮：委托轮次驱动推流/等待/采集，执行器只组装结果并落库。

        INT-475 节奏：推流中按 RealtimePacingStrategy 插 recv() 检输出事件，
        模型输出 turn 进行中暂停推流（WAIT_TURN_END）或打断收敛（ALLOW_BARGE_IN）；
        默认 FIXED 恒定节奏，不消费事件（回归基线）。
        """
        ctx = RealtimeRoundContext(
            client=client, api_config=api_config, round_config=round_config,
            round_number=round_number, task_id=task_id, case_config=case_config,
            algorithm_type=algorithm_type,
            round_mode=RealtimeRoundMode.NORMAL.value, defer_reply=defer_reply,
            round_index=(round_number - 1) if total_rounds is not None else None,
            total_rounds=total_rounds)
        observation = self._round_driver().run(ctx, plan)
        return self._finalize_round_result(
            ctx, observation, api_config, round_config, algorithm_type)

    def _execute_interruption_round(self, client, api_config, round_config,
                                    round_number, task_id, case_config,
                                    algorithm_type=None, plan=None) -> dict:
        """打断轮（barge-in）：委托驱动执行等开口/打断点/检测窗口/重新回复。

        INT-475 节奏策略不套打断轮推流阶段：步骤①已确认 AI 在说话，步骤④已有
        独立 barge-in 检测窗口（recv 轮询），若在步骤③推流中套节奏门会抢占
        user_speech_started / response_cancelled 信号源，故打断轮保持既有时序。
        """
        ctx = RealtimeRoundContext(
            client=client, api_config=api_config, round_config=round_config,
            round_number=round_number, task_id=task_id, case_config=case_config,
            algorithm_type=algorithm_type,
            round_mode=RealtimeRoundMode.INTERRUPTION.value,
            prev_reply_finished=bool(client.output.get('ai_complete')))
        observation = self._round_driver().run(ctx, plan)
        return self._finalize_round_result(
            ctx, observation, api_config, round_config, algorithm_type)

    def _round_driver(self) -> RealtimeVoiceLlmRoundDriver:
        """按当前执行器状态构建轮次驱动（测试替换的协作者在调用时生效）。"""
        return RealtimeVoiceLlmRoundDriver(
            cfg=self._cfg,
            handle_control=lambda task_id: self._executor._handle_control(task_id),
            stop_check=self._stop_check,
            render_chunks=lambda *a: self._render_service.stream_round_chunks(*a),
            resolve_interrupt_cfg=self._resolve_interrupt_cfg,
            resolve_pacing=self._resolve_pacing,
            pacing_gate=self._pacing_gate,
        )

    def _finalize_round_result(self, ctx, observation, api_config,
                               round_config, algorithm_type) -> dict:
        """结果落库：评估入参、双通道 wav、会话级时间轴时间戳。"""
        meta = observation.metadata or {}
        result = meta.get('result')
        if result is None:
            return {'round_number': ctx.round_number,
                    'success': observation.success,
                    'error': observation.error}
        if 'output' not in meta:
            # 渲染失败 / 跳过等终止结果：无评估入参与音频归档
            return result

        output = meta['output']
        # INT-1746：评估入参统一落轮次 output 子字典（不再平铺到轮次顶层）
        result['output'] = self._collect_eval_fields(
            round_config, output, algorithm_type,
            text_output=result.get('answer_text'),
            api_id=getattr(api_config, 'id', None))
        # 用户通道音频归档：评估 rounds[].user_wav 只认轮次 output，API 场景
        # 无设备录音，须由执行器把本轮实际推送的上行 PCM 落 wav 后回填。
        user_wav = self._save_user_audio(
            meta['input_pcm'], ctx.task_id, ctx.test_case_id,
            sample_rate=int(resolve_audio_sample_rate(api_config, direction='input')),
            round_number=ctx.round_number)
        if user_wav:
            result['output']['user_wav'] = user_wav
        # AI 通道音频归档：保留逐轮 AI 音频，避免评估侧回退到会话级累积轨
        # （含其他轮回复）导致逐轮判定串轮；timing=response 的顺延轮不归档。
        if not meta.get('defer_reply'):
            ai_wav = self._save_ai_audio(
                meta['ai_pcm'], ctx.task_id, ctx.test_case_id,
                sample_rate=int(resolve_audio_sample_rate(api_config, direction='output')),
                round_number=ctx.round_number)
            if ai_wav:
                result['output']['ai_wav'] = ai_wav
        if meta.get('timeline'):
            result['_timeline'] = meta['timeline']
        return result

    # ── 节奏（INT-475：输出调输入）──
    def _resolve_pacing(self, api_config, case_config) -> RealtimePacingContext:
        """解析节奏上下文：case_config['pacing'] → meta['pacing'] → 全局配置 → 默认"""
        return self._pacing_service.resolve(api_config, case_config, cfg_getter=self._cfg)

    def _pacing_gate(self, client, pacing: RealtimePacingContext,
                     task_id) -> str:
        """推流节奏门：推流中检模型输出事件，按策略决定是否放行下一帧。

        返回 'pass'（放行下一帧）/ 'interrupt'（模型提前回话/打断，收敛输入推流）/
        'abort'（任务停止）。默认 FIXED 恒定节奏：不消费事件，恒放行（零回归）。

        输出信号经 RealtimeWSClient 内部事件队列 + recv() 轮询回流（评审修订③）；
        事件归一化与帧记录在收包侧（_parse_event），本方法只读状态、不改变产出链路。
        """
        if pacing.is_fixed():
            return 'pass'
        want_turn_end = pacing.has(RealtimePacingStrategy.WAIT_TURN_END)
        allow_barge_in = pacing.has(RealtimePacingStrategy.ALLOW_BARGE_IN)
        stop_check = self._stop_check(task_id)

        def stopped():
            return stop_check is not None and stop_check()

        # ① 非阻塞排空已有输出事件，判定输出 turn 是否进行中
        turn_active = False
        while True:
            event = client.recv(timeout=0)
            etype = event.get('type')
            if etype == 'recv_timeout':
                break
            if etype in (RealtimeFrameType.AI_AUDIO_DELTA.value,
                         RealtimeFrameType.AI_TEXT_DELTA.value):
                turn_active = True
            elif etype in (RealtimeFrameType.AI_AUDIO_DONE.value,
                           RealtimeFrameType.AI_TEXT_DONE.value):
                return 'pass'   # 输出 turn 已结束：放行下一帧
            elif etype in (RealtimeFrameType.USER_SPEECH_STARTED.value,
                           RealtimeFrameType.RESPONSE_CANCELLED.value):
                if allow_barge_in:
                    return 'interrupt'
            elif etype in (RealtimeFrameType.CONNECTION_CLOSED.value,
                           RealtimeFrameType.ERROR.value):
                return 'pass'   # 连接收敛：放行，由 wait_ai_complete 收敛轮次失败

        if not (turn_active and want_turn_end):
            return 'pass'   # 无输出 turn：恒定节奏放行

        # ② WAIT_TURN_END：输出 turn 进行中 → 暂停推流，等 turn 结束（或超时兜底）
        deadline = time.time() + pacing.effective_turn_end_timeout()
        while time.time() < deadline:
            if stopped():
                return 'abort'
            event = client.recv(timeout=0.2)
            etype = event.get('type')
            if etype in (RealtimeFrameType.AI_AUDIO_DONE.value,
                         RealtimeFrameType.AI_TEXT_DONE.value):
                return 'pass'   # turn 结束：放行下一帧
            if etype in (RealtimeFrameType.USER_SPEECH_STARTED.value,
                         RealtimeFrameType.RESPONSE_CANCELLED.value):
                if allow_barge_in:
                    return 'interrupt'
            if etype in (RealtimeFrameType.CONNECTION_CLOSED.value,
                         RealtimeFrameType.ERROR.value):
                return 'pass'

        # ③ 超时兜底：节奏等待非硬阻断，超时一律放行（模型无输出不无限等待）
        logger.info('Realtime 节奏等待超时（策略=%s），放行推流兜底',
                    [s.value for s in pacing.strategies])
        return 'pass'

    # ── 帧推送（frame 通道，客户端解析回调在执行线程触发）──
    def _on_frame(self, task_id, test_case_id, session_id, frame: dict):
        """帧监听：逐帧推送 frame 通道（轻量载荷，不含原始音频）"""
        self._frame_seq += 1
        try:
            self._publisher.publish_frame(
                task_id=task_id, test_case_id=test_case_id,
                session_id=session_id, round_number=0,
                seq=self._frame_seq, frame=frame)
        except Exception:
            logger.debug("frame 通道推送失败", exc_info=True)

    # ── 聚合与落库 ──
    def _aggregate(self, round_results, session_ai_audio: bytes, api_config) -> dict:
        """会话聚合：延迟统计 + barge-in 统计 + 会话级 AI 输出 SPL 口径实测"""
        total_latency = sum(r.get('latency', 0) for r in round_results)
        success_count = sum(1 for r in round_results if r.get('success'))
        total_count = len(round_results)

        interrupt_rounds = [r for r in round_results
                            if r.get('mode') == RealtimeRoundMode.INTERRUPTION.value]
        barge_in_total = len(interrupt_rounds)
        barge_in_success = sum(1 for r in interrupt_rounds if r.get('barge_in_detected'))

        spl_service = self._spl_service
        ai_rms_dbfs = spl_service.calculate_rms_dbfs(session_ai_audio) \
            if session_ai_audio else None
        mapping = None
        try:
            mapping = self._spl_repo.get_default_mapping(api_config.id)
        except Exception:
            logger.debug("查询 SPL 映射失败，按基准口径计算", exc_info=True)
        ai_spl = spl_service.rms_dbfs_to_spl(ai_rms_dbfs, mapping) if ai_rms_dbfs is not None else None

        first_frame_latencies = [
            r.get('first_frame_latency_ms') for r in round_results
            if r.get('first_frame_latency_ms') is not None
        ]

        algorithm_result = {
            'round_count': total_count,
            'success_count': success_count,
            'total_latency': round(total_latency, 3),
            'avg_latency': round(total_latency / total_count, 3) if total_count else 0,
            'barge_in_total': barge_in_total,
            'barge_in_success': barge_in_success,
            'barge_in_success_rate': round(barge_in_success / barge_in_total, 3) if barge_in_total else 0,
            'rounds': round_results,
            'first_frame_latency_ms': first_frame_latencies[0] if first_frame_latencies else None,
        }
        # 实测口径并入 algorithm_result：落库（TestResult）与评估入参均只消费
        # algorithm_result，顶层同名字段仅供 SSE summary 通道（对称可比，§AC3）
        algorithm_result['ai_output_rms_dbfs'] = ai_rms_dbfs
        algorithm_result['ai_output_spl_db'] = ai_spl
        return {
            'success': success_count == total_count,
            'algorithm_result': algorithm_result,
            'total_latency': round(total_latency, 3),
            'round_count': total_count,
            'session_summary': {
                'session_id': f"rt-{api_config.id}",
                'frame_count': sum(r.get('frame_count', 0) for r in round_results),
            },
            'ai_output_rms_dbfs': ai_rms_dbfs,
            'ai_output_spl_db': ai_spl,
        }

    def _save_ai_audio(self, output_audio: bytes, task_id, test_case_id,
                       sample_rate: int = 24000,
                       round_number=None) -> str:
        """AI 输出 PCM → wav → 存储归档（case_result/{task}/{case_id}/api），返回存储路径

        round_number 有值时归档为该轮独立 AI 音频，供评估 rounds[].ai_wav 使用；
        缺省保持原会话级命名（ai_output_{ts}.wav）。
        """
        if not output_audio:
            return ''
        try:
            buf = io.BytesIO()
            with wave.open(buf, 'wb') as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(sample_rate)
                w.writeframes(output_audio)
            from shared.infrastructure.storage import storage
            name = (f"ai_output_{round_number}_" if round_number is not None
                    else "ai_output_")
            key = f"{task_id}/{test_case_id}/api/{name}{int(time.time() * 1000)}.wav"
            return storage.save_bytes(buf.getvalue(), 'case_result', key,
                                      content_type='audio/wav', dual=True) or ''
        except Exception:
            logger.debug("保存 AI 输出音频失败", exc_info=True)
            return ''

    def _save_user_audio(self, input_pcm: bytes, task_id, test_case_id,
                         sample_rate: int = 16000,
                         round_number=None) -> str:
        """本轮用户上行 PCM → wav → 存储归档（case_result/{task}/{case_id}/api），返回路径。

        API 实时场景没有设备录音，AI 侧 ai_wav 由 _save_ai_audio 归档，用户侧
        若不归档，评估拿到的 rounds[].user_wav 恒为 None，turn_eval 等双路
        ASR 维度直接缺失用户通道音频。
        """
        if not input_pcm:
            return ''
        try:
            from shared.infrastructure.storage import storage
            key = (f"{task_id}/{test_case_id}/api/user_input_"
                   f"{round_number if round_number is not None else 0}_"
                   f"{int(time.time() * 1000)}.wav")
            return storage.save_bytes(self._wav_bytes(input_pcm, sample_rate),
                                      'case_result', key,
                                      content_type='audio/wav', dual=True) or ''
        except Exception:
            logger.debug("保存用户输入音频失败", exc_info=True)
            return ''

    def _save_timeline_audios(self, timelines, task_id, test_case_id,
                              api_config) -> dict:
        """会话级时间轴音频：用户输入 / AI 回传分别按真实发生时刻拼接。

        - 以会话内最早事件为 0 时刻，轮间静默按实际间隔保留；
        - 用户输入按逐 chunk 发送时刻落位（含轮间等待）；
        - AI 音频按逐 chunk 到达时刻落位：同一 burst 内紧接，burst 之间保留
          停顿（模型「先停、再答」的间隙），落位计划失败则该轮退回旧连续铺满；
        - 同时输出每轮 reply_latency_ms（AI 首帧 - 用户输入推完），便于直接
          测量回复时延。
        """
        if not timelines:
            return {}
        try:
            in_rate = int(resolve_audio_sample_rate(api_config, direction='input'))
            out_rate = int(resolve_audio_sample_rate(api_config, direction='output'))
            all_stamps = [m[0] for t in timelines for m in (t.get('input_marks') or [])]
            all_stamps += [m[0] for t in timelines for m in (t.get('ai_marks') or [])]
            if not all_stamps:
                return {}
            t0 = min(all_stamps)

            def _offset(ts, rate):
                return max(0, int(round((ts - t0) * rate)))

            user_end = max(
                (_offset(t['input_marks'][0][0], in_rate) * 2 + len(t['input_pcm'])
                 for t in timelines if t.get('input_marks')), default=0)

            # AI 轨逐 chunk 按到达时刻落位：同一 burst 内紧接，burst 之间保留真实
            # 停顿（模型「先停、再答」的间隙）。落位计划异常时逐轮退回旧「首帧起
            # 连续铺满」，避免单轮异常让整条会话时间轴丢失（下方 except 仍兜底）。
            ai_plans = []
            ai_end = 0
            for t in timelines:
                ai_marks = t.get('ai_marks') or []
                ai_pcm = t.get('ai_pcm') or b''
                ai_plan = None
                if ai_marks and ai_pcm:
                    try:
                        ai_plan, placed_end = _plan_paced_chunks(
                            ai_pcm, ai_marks, out_rate, t0)
                    except Exception:
                        logger.debug("AI 轨逐块落位失败，回退连续铺满", exc_info=True)
                        ai_plan, placed_end = None, 0
                    if not ai_plan:
                        start = _offset(ai_marks[0][0], out_rate) * 2
                        ai_plan = [(start, ai_pcm)]
                        placed_end = start + len(ai_pcm)
                    ai_end = max(ai_end, placed_end)
                placed_end_bytes = max(
                    (st + len(chunk) for st, chunk in (ai_plan or [])), default=0)
                ai_plans.append((t, ai_plan, placed_end_bytes,
                                 _ai_burst_ranges(ai_plan, out_rate)))

            # 两条时间轴音频补齐到同一时长：user 轨按实际输入结束会早于 AI 轨结束，
            # 短的一条补静音（按各自采样率换算帧数），保证双轨播放/波形长度一致。
            target_sec = max(user_end / 2 / in_rate, ai_end / 2 / out_rate)
            user_buf = bytearray(int(round(target_sec * in_rate)) * 2)
            ai_buf = bytearray(int(round(target_sec * out_rate)) * 2)
            rounds_meta = []
            for t, ai_plan, ai_placed_end, ai_bursts in ai_plans:
                marks = t.get('input_marks') or []
                if marks:
                    start = _offset(marks[0][0], in_rate) * 2
                    user_buf[start:start + len(t['input_pcm'])] = t['input_pcm']
                ai_marks = t.get('ai_marks') or []
                meta = {
                    'round_number': t.get('round_number'),
                    'input_start_ms': round((marks[0][0] - t0) * 1000) if marks else None,
                    'input_end_ms': (round((t['input_end_ts'] - t0) * 1000)
                                     if t.get('input_end_ts') else None),
                    'ai_start_ms': (round((ai_marks[0][0] - t0) * 1000)
                                    if ai_marks else None),
                    # 实际落位末尾（含保留的停顿），不是「首帧 + 音频总长」
                    'ai_end_ms': (round(ai_placed_end / 2 / out_rate * 1000)
                                  if ai_plan else None),
                    # AI 真实语音片段（含停顿切分），STM/RTTM 按段输出而非压成连续一条
                    'ai_segments_ms': ai_bursts,
                }
                if meta['ai_start_ms'] is not None and meta['input_end_ms'] is not None:
                    meta['reply_latency_ms'] = meta['ai_start_ms'] - meta['input_end_ms']
                # 轮次类型与用例参数（正常 / 打断 / 拒识）随每轮窗口一起下发
                for key in ('mode', 'reply_deferred', 'is_reject',
                            'is_interruption', 'timing', 'type', 'stop_intent'):
                    if t.get(key) is not None:
                        meta[key] = t.get(key)
                rounds_meta.append(meta)
                if ai_plan:
                    for start, chunk in ai_plan:
                        ai_buf[start:start + len(chunk)] = chunk

            from shared.infrastructure.storage import storage
            stamp = int(time.time() * 1000)
            timeline = {
                'user_input_rate': in_rate,
                'ai_output_rate': out_rate,
                't0_epoch': t0,
                'rounds': rounds_meta,
            }
            # 时间轴音频固定双写「本地冷存 + OSS 热存」：波形/回放是执行机高频
            # 读取的产物，冷存一份可断网复核，OSS 一份供跨节点访问。
            if any(user_buf):
                buf = self._wav_bytes(bytes(user_buf), in_rate)
                key = f"{task_id}/{test_case_id}/api/timeline_user_{stamp}.wav"
                timeline['user_input_wav'] = storage.save_bytes(
                    buf, 'case_result', key, content_type='audio/wav',
                    dual=True) or ''
            if any(ai_buf):
                buf = self._wav_bytes(bytes(ai_buf), out_rate)
                key = f"{task_id}/{test_case_id}/api/timeline_ai_{stamp}.wav"
                timeline['ai_output_wav'] = storage.save_bytes(
                    buf, 'case_result', key, content_type='audio/wav',
                    dual=True) or ''
            return timeline
        except Exception:
            logger.debug("保存会话时间轴音频失败", exc_info=True)
            return {}

    @staticmethod
    def _round_question_text(case_config, round_number) -> str:
        """取本轮用户输入文本（用例参考参数 query / query@round:N）。"""
        ref = (case_config or {}).get('reference_params') or {}
        keys = [f'query@round:{round_number}']
        if round_number == 1:
            keys.append('query')
        for key in keys:
            item = ref.get(key)
            value = item.get('value') if isinstance(item, dict) else item
            text = ' '.join(str(value or '').split())
            if text:
                return text
        return ''

    @staticmethod
    def _timeline_segments(timeline) -> list:
        """会话时间轴 → 说话人段（user/ai 双轨，单位秒）。

        rounds 内毫秒字段均相对会话 t0：user 段取 input_start→input_end；
        AI 段优先取 ``ai_segments_ms``（按真实停顿切分的语音片段），旧数据
        无该字段时回退 ``ai_start_ms``→``ai_end_ms`` 整轮一条。
        user 段文本取该轮 ``question_text``（用户输入文本），AI 段文本取
        该轮 ``reply_text``（结果回复文本），供 STM/RTTM 文本列与报告时间轴
        hover 展示；换行折叠为单空格，避免破坏 STM 行结构。
        """
        segments = []
        for meta in timeline.get('rounds') or []:
            question_text = ' '.join(str(meta.get('question_text') or '').split())
            reply_text = ' '.join(str(meta.get('reply_text') or '').split())
            reply_texts = [
                ' '.join(str(t or '').split())
                for t in (meta.get('reply_texts') or [])
            ]
            if not any(t for t in reply_texts) and reply_text:
                reply_texts = [reply_text]
            reply_audio_ms = []
            for item in (meta.get('reply_audio_ms') or []):
                try:
                    reply_audio_ms.append(float(item or 0))
                except (TypeError, ValueError):
                    reply_audio_ms.append(0.0)
            in_start = meta.get('input_start_ms')
            in_end = meta.get('input_end_ms')
            if in_start is not None and in_end is not None and in_end > in_start:
                segments.append({'speaker': 'user', 'start': in_start / 1000.0,
                                 'end': in_end / 1000.0, 'text': question_text})
            ai_bursts = meta.get('ai_segments_ms')
            bursts = []
            if isinstance(ai_bursts, list):
                for burst in ai_bursts:
                    if not isinstance(burst, (list, tuple)) or len(burst) < 2:
                        continue
                    try:
                        b_start = float(burst[0])
                        b_end = float(burst[1])
                    except (TypeError, ValueError):
                        continue
                    if b_end > b_start:
                        bursts.append((b_start / 1000.0, b_end / 1000.0))
            if bursts:
                # 同轮多次回复（如顺延回复+打断回复）：按回复音频时长计算每次回复在
                # 时间轴上的起止边界；跨回复边界的 AI 语音片段在边界处拆开，避免把
                # 后续回复文本压到前一段。同一回复被停顿切成多个语音片段时，按片段
                # 时长比例拆分该回复文本，使每个片段只展示该时段对应的文字（不再
                # 每个色块都重复整段全文）。
                if reply_texts:
                    intervals = []
                    if (len(reply_texts) > 1
                            and len(reply_audio_ms) == len(reply_texts)
                            and sum(reply_audio_ms) > 0
                            and meta.get('ai_start_ms') is not None):
                        cursor = float(meta['ai_start_ms']) / 1000.0
                        for ms, text in zip(reply_audio_ms, reply_texts):
                            dur = max(0.0, ms) / 1000.0
                            intervals.append((cursor, cursor + dur, text))
                            cursor += dur

                    def _reply_index_at(t):
                        for i, (_s, _e, _text) in enumerate(intervals):
                            if t < _e:
                                return i
                        return len(intervals) - 1

                    # 先切成 (start, end, reply_idx) 片段：跨回复边界的 burst 按边界拆开
                    pieces = []
                    texts = reply_texts
                    if intervals:
                        for b_start, b_end in bursts:
                            idx_start = _reply_index_at(b_start)
                            idx_end = _reply_index_at(max(b_start, b_end - 1e-6))
                            if idx_start == idx_end:
                                pieces.append((b_start, b_end, idx_start))
                                continue
                            cuts = [b_start]
                            for _s, _e, _text in intervals:
                                if b_start < _s < b_end:
                                    cuts.append(_s)
                            cuts.append(b_end)
                            cuts = sorted(set(cuts))
                            for s, e in zip(cuts[:-1], cuts[1:]):
                                if e - s <= 1e-6:
                                    continue
                                pieces.append((s, e, _reply_index_at((s + e) / 2.0)))
                    elif len(reply_texts) == len(bursts):
                        pieces = [(b_start, b_end, i)
                                  for i, (b_start, b_end) in enumerate(bursts)]
                    elif len(reply_texts) <= 1:
                        pieces = [(b_start, b_end, 0) for b_start, b_end in bursts]
                    else:
                        # 片段数与回复数无法一一对应：合并文本后按片段时长比例拆分
                        texts = [' '.join(t for t in reply_texts if t)]
                        pieces = [(b_start, b_end, 0) for b_start, b_end in bursts]

                    piece_texts = {}
                    for idx in sorted({item[2] for item in pieces}):
                        indexes = [i for i, item in enumerate(pieces) if item[2] == idx]
                        durations = [pieces[i][1] - pieces[i][0] for i in indexes]
                        parts = split_text_by_durations(texts[idx], durations)
                        for i, part in zip(indexes, parts):
                            piece_texts[i] = part
                    for i, (s, e, _idx) in enumerate(pieces):
                        segments.append({'speaker': 'ai', 'start': s, 'end': e,
                                         'text': piece_texts.get(i, '')})
                else:
                    for b_start, b_end in bursts:
                        segments.append({'speaker': 'ai', 'start': b_start,
                                         'end': b_end, 'text': ''})
                continue
            ai_start = meta.get('ai_start_ms')
            ai_end = meta.get('ai_end_ms')
            if ai_start is not None and ai_end is not None and ai_end > ai_start:
                segments.append({'speaker': 'ai', 'start': ai_start / 1000.0,
                                 'end': ai_end / 1000.0,
                                 'text': ' '.join(t for t in reply_texts if t)})
        return segments

    @staticmethod
    def _wav_bytes(pcm: bytes, sample_rate: int) -> bytes:
        buf = io.BytesIO()
        with wave.open(buf, 'wb') as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(sample_rate)
            w.writeframes(pcm)
        return buf.getvalue()

    # ── 评估提交（异步入队，不阻塞会话）──
    def _submit_evaluation(self, task_id, result_id, test_case_id, case_config,
                           data, algorithm_type, aggregated, api_id,
                           round_number=None):
        """提交评估：复用多轮会话评估入参链路，device_type 由用例级路由透传

        实现见 `core/evaluation_submitter.submit_case_evaluation`：INT-1790（A2）
        提库后与按事件切的流式策略共用同一入参口径。
        ``round_number``：0 基轮下标（逐轮），None 为整体评估。
        """
        submit_case_evaluation(
            task_id=task_id, result_id=result_id, test_case_id=test_case_id,
            algorithm_result=aggregated.get('algorithm_result', {}),
            case_algorithm_params=data.get('case_algorithm_params'),
            algorithm_params_col=data.get('algorithm_params_col'),
            reference_params=case_config.get('reference_params', {}),
            reference_params_col=data.get('reference_params_col'),
            algorithm_type=algorithm_type, acl=_evaluation_acl,
            round_number=round_number,
            device_type=(data.get('device_type') or 'websocket_api'),
            api_id=api_id,
            log=lambda level, msg: self._log(level=level, category='evaluation',
                                             content=f"API {api_id} Realtime 会话完成，"
                                                     f"{msg}",
                                             task_id=task_id, api_id=api_id))

    # ── 辅助 ──
    @staticmethod
    def _resolve_ws_endpoint(api_config) -> Optional[dict]:
        """解析当前 ws 端点 dict：api_endpoints 中 ws://wss:// endpoint（INT-1361
        api_url 移除后 api_endpoints 为唯一端点来源）。返回端点 dict（含 api_keys
        池，INT-1177 endpoint 级轮换池来源）；无 ws 端点返回 None。"""
        for ep in (getattr(api_config, 'api_endpoints', None) or []):
            url = (ep.get('endpoint') or '') if isinstance(ep, dict) else str(ep)
            if url.startswith(('ws://', 'wss://')):
                return ep if isinstance(ep, dict) else {'endpoint': str(ep)}
        return None

    @staticmethod
    def _resolve_ws_url(api_config) -> str:
        """解析 WS 连接地址：api_endpoints 中首个 ws://wss:// endpoint（INT-1361 api_url 移除）"""
        endpoint = RealtimeSessionExecutor._resolve_ws_endpoint(api_config)
        if endpoint is None:
            raise ValueError(
                f"API {getattr(api_config, 'id', '?')} 未配置 WebSocket 端点"
                "（需 ws:// 或 wss:// 前缀）")
        return endpoint.get('endpoint', '')

    @staticmethod
    def _case_level_key(api_specific_config, case_config) -> str:
        """密钥链 case 层候选：用例 api 段优先，回退用例顶层（键名可配置）"""
        case_key = _key_resolver.case_key
        if isinstance(api_specific_config, dict):
            value = api_specific_config.get(case_key)
            if value:
                return value
        if isinstance(case_config, dict):
            return case_config.get(case_key) or ''
        return ''

    @staticmethod
    def _resolve_ws_headers(api_config, case_api_key='') -> dict:
        """解析 WS 握手头（_build_connect_headers 语义）：meta.ws_headers
        直传 + 密钥链 case_config → meta → env（UC-0901 扩展流程 3a，
        禁止硬编码密钥）；显式 Authorization 头优先，不覆盖

        INT-1177 endpoint 级（INT-1230 审计 D5'）：经 resolve_rotating 消费
        **当前 ws 端点**的 api_keys 轮换池（传 `(api_id, ws endpoint URL)` 轮换
        key，同一端点跨协议同源轮换游标；case 层单值最高优先不变；未配池
        回退单值链）。
        """
        meta = getattr(api_config, 'meta', None) or {}
        headers = dict(meta.get('ws_headers') or {})
        endpoint = RealtimeSessionExecutor._resolve_ws_endpoint(api_config)
        api_key = _key_resolver.resolve_rotating(
            rotation_key=endpoint_rotation_key(
                getattr(api_config, 'id', None),
                (endpoint or {}).get('endpoint', '') or ''),
            endpoint=endpoint,
            case_value=case_api_key,
            meta=meta,
        )
        if api_key and not any(k.lower() == 'authorization' for k in headers):
            headers['Authorization'] = f'Bearer {api_key}'
        return headers

    @staticmethod
    def _build_session_config(api_config, session_config) -> dict:
        """会话配置（session.update 载荷）：VAD/音频格式/voice 全配置化

        采样率经 resolve_audio_sample_rate 取（顶层列优先、meta 存量兼容，
        INT-1771），与 HTTP / 轮次渲染同一口径。
        """
        meta = getattr(api_config, 'meta', None) or {}
        merged = dict(meta.get('session_config') or {})
        merged.update(session_config or {})
        merged.setdefault('input_audio_format', 'pcm16')
        merged.setdefault('input_audio_sample_rate',
                          resolve_audio_sample_rate(api_config, direction='input'))
        return merged

    @staticmethod
    def _build_first_frame(api_config, session_cfg) -> Optional[dict]:
        """首帧模板（``apis.meta.first_frame``）：未配置返回 None，回落 session.update。

        各协议首帧载荷格式不一（WS 建连 / session.update 声明），因此把首帧做成
        可配置模板：``{"enabled": bool, "template": {...} 或 "json 字符串"}``，
        ``{{placeholder}}`` 取自 meta.session_config 与用例级 session 配置。
        """
        meta = getattr(api_config, 'meta', None) or {}
        cfg = meta.get('first_frame')
        if not isinstance(cfg, dict) or not cfg.get('enabled'):
            return None
        template = cfg.get('template')
        if not template:
            return None
        context = dict(meta.get('session_config') or {})
        context.update(session_cfg or {})
        # 模板常用帧内时间戳（Qwen 等方言用 event_{{timestamp_ms}}）
        context.setdefault('timestamp_ms', int(time.time() * 1000))
        if isinstance(template, dict):
            return _render_placeholders(template, context)
        if isinstance(template, str):
            rendered = _render_placeholders(template, context)
            try:
                payload = json.loads(rendered)
            except (TypeError, ValueError):
                return None
            return payload if isinstance(payload, dict) else None
        return None

    def _collect_eval_fields(self, round_config, output, algorithm_type=None,
                             text_output=None, api_id=None) -> dict:
        """轮次评估输出 → ``{target_param: value}``（C0 裁定 1/2，INT-1299 / INT-1746）

        实现见 `core/eval_output_collector.collect_round_eval_fields`：INT-1790
        （A2）把本方法提库，按轮次切（WS）与按事件切（SSE）两条策略共用同一
        实现（字段提取 field_path → param_mappings 映射 → transform_type 变换）。
        返回值整体写入 ``rounds[i].output``。
        """
        return collect_round_eval_fields(
            output, algorithm_type=algorithm_type, api_id=api_id,
            text_output=text_output, log=self._log_eval_output,
            acl=_algo_acl)

    def _log_eval_output(self, level, message):
        """评估映射兜底日志：走执行器 _log（任务日志可见），替身无执行器时退模块日志。"""
        executor = getattr(self, '_executor', None)
        log_fn = getattr(executor, '_log', None)
        if callable(log_fn):
            log_fn(level=level, content=message)
        else:
            logger.log(logging.getLevelName(level) if isinstance(level, str)
                       else level, message)

    def _refresh_progress(self, task_id):
        """会话收尾：刷新进度（状态回写由 result_processor 统一负责）"""
        try:
            self._executor.execution_engine._emit_progress(task_id, force=True)
        except Exception:
            logger.debug("刷新进度失败", exc_info=True)
