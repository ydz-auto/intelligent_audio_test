# -*- coding: utf-8 -*-
"""Seed Realtime 真实网关冒烟（yibu 网关，本地直连，记录使用时长与令牌消费）。

设计（2026-12-04，配合 seed_realtime_gateway(3).py 同事基线脚本）：
- 场景 A（平台编排）：真实 RealtimeSessionExecutor + 注册表分发
  DoubaoSeedRealtimeAdapter（meta.vendor_adapter）直连真实网关，跑 DD061
  两轮素材（轮 1 正常提问 12s / 轮 2 打断轮，打断语义走 algorithm_params
  用例参数——真实网关上验证 resolve_round_mode / _resolve_round_ai_start_timeout
  改动链路）。预期观察：轮 1 完整回复；轮 2 打断轮 wait_ai_speaking 超时
  （平台 normal 轮等 response.done 后 AI 已停说，「打断上一轮回复中」窗口
  在当前编排下不存在），如实记录该限制。
- 场景 B（真实打断时序）：SeedRealtimeWSClient 直连，复刻「AI 正在回复中
  用户插话」：提问 commit → AI 开口 → 1.2s 打断点 → 推打断音频（网关 VAD
  → transcription.started + response.canceled）→ commit → 等新回复 →
  session.close 正常收尾。记录打断事件时延 / 打断前后 AI 音频量 / usage。
- 记录：每轮 usage（audio/vision ms、response_count、原始 usage 留档，
  网关若透传 token 字段一并保留）；墙钟；事件类型计数；跑完拉
  GET /api/log/token 令牌消费记录对账。JSON 报告落 seed_smoke_out/（不含令牌）。

用法（PowerShell，在项目根）：
    $env:GATEWAY_API_KEY = '<网关令牌>'
    python scripts/smoke_seed_real_gateway.py [--no-reconcile]

令牌只从环境变量 GATEWAY_API_KEY 读取，不写入任何输出文件。
"""
import argparse
import base64
import json
import os
import sys
import time
import urllib.request
from types import SimpleNamespace

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)
os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

import api_test_service.core.realtime_session_executor as rt_executor_module  # noqa: E402
from api_test_service.core.realtime_session_executor import RealtimeSessionExecutor  # noqa: E402
from api_test_service.infrastructure.adapters.realtime.doubao_seed.v1 import (  # noqa: E402
    SeedRealtimeWSClient,
)
from shared.models.common_enums import DeviceType, RealtimeRoundMode  # noqa: E402
from shared.utils.config_manager import config_manager  # noqa: E402

DEFAULT_BASE_URL = 'https://vip.yibuapi.com:8082'
DEFAULT_MODEL = 'doubao-seed-realtime-1.0'
PROTOCOL_MODEL = '1.3.0.0'
VOICE = 'zh_female_xiaohe_jupiter_bigtts'
OUT_DIR = os.path.join(PROJECT_ROOT, 'seed_smoke_out')
CHUNK_MS = 20
INPUT_RATE = 16000
CHUNK_BYTES = int(INPUT_RATE * CHUNK_MS / 1000) * 2   # 640B = 20ms s16

# 与同事基线脚本 build_session_create 同款首帧（session.create 模板）
SESSION_CREATE = {
    'type': 'session.create',
    'session': {
        'model': PROTOCOL_MODEL,
        'instructions': '你是一个实时语音助手，请用自然、简洁的中文回答用户。',
        'audio': {
            'input': {'format': {'type': 'pcm', 'rate': INPUT_RATE}},
            'output': {'format': {'type': 'pcm_s16le', 'rate': 24000},
                       'voice': VOICE},
        },
    },
    'extension': {
        'asr': {'extra': {}},
        'tts': {'extra': {}},
        'dialog': {'extra': {'enable_music': False}},
    },
}

REPORT = {'base_url': None, 'model': None, 'scenarios': {}, 'token_log': None}


def _ws_url(base_url, model):
    return f"{base_url.replace('https://', 'wss://').replace('http://', 'ws://')}/api/v3/realtime?model={model}"


def _load_pcm(name):
    with open(os.path.join(OUT_DIR, name), 'rb') as f:
        return f.read()


def _chunks(pcm, chunk_bytes=CHUNK_BYTES):
    return [pcm[i:i + chunk_bytes] for i in range(0, len(pcm), chunk_bytes)]


def _b64(raw):
    return base64.b64encode(raw).decode('ascii')


def _usage(client):
    """usage 快照（含网关透传 token 等原始字段），另附事件类型计数。"""
    out = dict(client.output)
    counts = {}
    for ev in getattr(client, '_raw_event_log', []) or []:
        counts[ev.get('type', '?')] = counts.get(ev.get('type', '?'), 0) + 1
    return {
        'usage': out.get('usage'),
        'answer_text': out.get('text', ''),
        'ai_audio_bytes': len(out.get('audio') or b''),
        'ai_complete': out.get('ai_complete'),
        'barge_in_detected': out.get('barge_in_detected'),
        'event_counts': counts,
    }


# ── 执行器替身（tests/integration 同口径）──

class _Stub:
    def _handle_control(self, task_id):
        pass

    def _is_task_stopped(self, task_id):
        return False

    def _log(self, level='INFO', content='', **kwargs):
        print(f"    [{level}] {content}")


class ExecutorStub(_Stub):
    def __init__(self):
        self.execution_engine = SimpleNamespace(
            update_case_round_progress=lambda *a, **k: None,
            _emit_progress=lambda *a, **k: None)
        self._concurrency = SimpleNamespace(
            acquire=lambda *a, **k: True, release=lambda *a, **k: None)
        self._result_calls = []
        self._failures = []

        class _RP:
            def create_multi_round_test_result(s, **kw):
                self._result_calls.append(kw)
                return 1

            def update_task_case_failure(s, *a, **k):
                self._failures.append(a)

        self._result_processor = _RP()


class RenderRealAudio:
    """真实素材渲染桩：指定 PCM 按 20ms chunk 流式产出（真实混音在 audio_service）。"""

    def __init__(self, pcm_by_round):
        self._pcm_by_round = pcm_by_round
        self.stream_calls = []

    def stream_round_chunks(self, api_config, round_config, case_config, task_id):
        rnd = round_config.get('round_number')
        self.stream_calls.append(rnd)
        payload = self._pcm_by_round.get(rnd, b'')
        segs = _chunks(payload)

        class _C:
            __slots__ = ('sequence', 'data_b64', 'is_last', 'message')

        chunks = []
        for i, seg in enumerate(segs):
            c = _C()
            c.sequence = i
            c.data_b64 = _b64(seg)
            c.is_last = i >= len(segs) - 1
            c.message = ''
            chunks.append(c)
        return iter(chunks)


def _api_config(ws_url, api_key):
    return SimpleNamespace(
        id=1,
        api_endpoints=[{'endpoint': ws_url}],
        endpoint=ws_url,
        default_max_process=2,
        max_timeout=120,
        vendor='doubao_seed',
        # 令牌经 meta.ws_headers 注入（executor _resolve_ws_headers 显式头优先，
        # 只在内存持有，不落盘）
        meta={
            'vendor_adapter': 'doubao_seed',
            'ws_headers': {'Authorization': f'Bearer {api_key}'},
            'first_frame': {'enabled': True, 'template': SESSION_CREATE},
        })


# ── 场景 A：平台执行器编排（真实网关）──

def scenario_a(api_key, base_url, model):
    print('\n=== 场景 A：RealtimeSessionExecutor 编排两轮（真实网关） ===', flush=True)
    config_manager.config.setdefault('realtime_session', {})
    saved = dict(config_manager.config['realtime_session'])
    config_manager.config['realtime_session'].update({
        'chunk_duration_ms': CHUNK_MS,
        'ai_start_timeout_seconds': 8,
        'ai_complete_timeout_seconds': 30,
        'barge_in_window_seconds': 8,
    })
    try:
        stub = ExecutorStub()
        executor = RealtimeSessionExecutor(stub)
        executor._publisher = SimpleNamespace(
            publish_frame=lambda *a, **k: None, publish_summary=lambda *a, **k: None)
        executor._session_registry = SimpleNamespace(
            bind=lambda task_id: ('smoke-inst', False),
            release=lambda task_id: None)
        executor._spl_repo = SimpleNamespace(
            get_default_mapping=lambda api_id: None)
        from api_test_service.domain.services.api_rms_spl_service import ApiRmsSplService
        executor._spl_service = ApiRmsSplService(executor._spl_repo)
        executor._render_service = RenderRealAudio({
            1: _load_pcm('round1_query.pcm'),
            2: _load_pcm('round2_interrupt.pcm'),
        })
        rt_executor_module._evaluation_acl = SimpleNamespace(
            submit_evaluate_case=lambda *a, **k: True)

        api_config = _api_config(_ws_url(base_url, model), api_key)
        data = {
            'task_id': 90001, 'tc_rel_id': 1, 'test_case_id': 'smoke-seed-dd061',
            'case_name': 'DD061 一次打断-切换话题（真实网关冒烟）',
            'algorithm_type': 'voice_llm',
            'device_type': DeviceType.WEBSOCKET_API.value,
            'api_configs': [api_config],
            'api_specific_config': {}, 'audio': {},
            'total_audio_duration': 15.2, 'case_algorithm_params': {},
        }
        # 打断语义走用例参数列（e2e 同口径；轮 2 打断轮 + 轮级 ai_start_timeout）
        case_config = {'rounds': [
            {'round_number': 1, 'audios': [], 'algorithm_params': [
                {'field_code': 'is_interruption', 'field_value': 'false'},
                {'field_code': 'timing', 'field_value': 'silence'}]},
            {'round_number': 2, 'audios': [], 'algorithm_params': [
                {'field_code': 'is_interruption', 'field_value': 'true'},
                {'field_code': 'timing', 'field_value': 'response'},
                {'field_code': 'ai_start_timeout', 'field_value': 6},
                {'field_code': 'interruption_delay_ms', 'field_value': 1200}]},
        ]}

        t0 = time.time()
        try:
            ok = executor.execute(task_id=90001, tc_rel_id=1,
                                   data=data, case_config=case_config)
        except Exception as exc:
            ok = False
            print(f'    场景 A 异常: {exc!r}', flush=True)
        wall = round(time.time() - t0, 1)
        print(f'    execute 返回 {ok}，墙钟 {wall}s', flush=True)

        result = stub._result_calls[-1] if stub._result_calls else None
        scenario = {'ok': ok, 'wall_s': wall, 'failures': stub._failures,
                    'all_success': None, 'rounds': []}
        if result:
            algo = result['aggregated']['algorithm_result']
            scenario['all_success'] = result['success']
            scenario['barge_in_total'] = algo.get('barge_in_total')
            for r in algo.get('rounds', []):
                scenario['rounds'].append({
                    'round': r.get('round_number'), 'mode': r.get('mode'),
                    'success': r.get('success'), 'error': r.get('error'),
                    'latency_s': r.get('latency'),
                    'barge_in_detected': r.get('barge_in_detected'),
                    'ai_renewed': r.get('ai_renewed'),
                    'answer_text': (r.get('answer_text') or '')[:80],
                    'output_usage': (r.get('output') or {}).get('usage'),
                })
            for row in scenario['rounds']:
                print(f"    轮{row['round']} mode={row['mode']} success={row['success']}"
                      f" latency={row['latency_s']}s err={row['error']}", flush=True)
                if row['output_usage']:
                    u = row['output_usage']
                    print(f"      usage: audio={u.get('audio_duration_ms')}ms "
                          f"vision={u.get('vision_duration_ms')}ms "
                          f"responses={u.get('response_count')}", flush=True)
                    print(f"      raw usage: {json.dumps(u.get('details'), ensure_ascii=False)[:300]}",
                          flush=True)
        return scenario
    finally:
        config_manager.config['realtime_session'] = saved


# ── 场景 B：真实打断时序（SeedRealtimeWSClient 直连）──

def scenario_b(api_key, base_url, model):
    print('\n=== 场景 B：AI 回复中插话打断（真实网关，直连传输层） ===', flush=True)
    ws_url = _ws_url(base_url, model)
    client = SeedRealtimeWSClient(
        ws_url, headers={'Authorization': f'Bearer {api_key}'},
        vendor='doubao_seed', chunk_duration_ms=CHUNK_MS)
    scenario = {}
    t0 = time.time()
    try:
        if not client.connect():
            return {'connected': False, 'error': 'WS 连接失败', 'wall_s': 0}
        if not client.pre_process(first_frame=SESSION_CREATE):
            return {'connected': True, 'error': 'session.created 未确认', 'wall_s': 0}
        print('    session.created 已确认（静音保活已启动）', flush=True)

        # ① 推提问（前 4s）→ commit → 等 AI 开口
        query = _load_pcm('round1_query.pcm')[:INPUT_RATE * 2 * 4]
        for seg in _chunks(query):
            client.send_audio_chunk(_b64(seg))
            time.sleep(CHUNK_MS / 1000.0)
        client.commit_input()
        if not client.wait_ai_speaking(start_timeout=15):
            scenario['error'] = 'AI 未开口'
            return scenario
        t_speak = time.time() - t0
        print(f'    AI 开口 @ {t_speak:.1f}s', flush=True)

        # ② 打断点：1.2s 后开始插话
        time.sleep(1.2)
        before_bytes = len(client.output['audio'])
        # ③ 推打断音频（AI 回复中插话），期间记录打断信号事件
        detected = {}
        for seg in _chunks(_load_pcm('round2_interrupt.pcm')):
            client.send_audio_chunk(_b64(seg))
            while True:
                ev = client.recv(timeout=0)
                etype = ev.get('type')
                if etype == 'recv_timeout':
                    break
                if etype in ('user_speech_started', 'response_cancelled'):
                    detected.setdefault(etype, round(time.time() - t0, 2))
            time.sleep(CHUNK_MS / 1000.0)
        client.commit_input()
        for k in ('user_speech_started', 'response_cancelled'):
            if k not in detected:
                deadline = time.time() + 5
                while time.time() < deadline and k not in detected:
                    ev = client.recv(timeout=0.5)
                    if ev.get('type') == k:
                        detected[k] = round(time.time() - t0, 2)
        print(f'    打断信号: {detected}', flush=True)

        # ④ 等 AI 新回复
        renewed = client.wait_ai_complete(start_timeout=15, end_timeout=30)
        after_bytes = len(client.output['audio'])
        usage = _usage(client)
        scenario.update({
            'connected': True,
            'interrupt_signals_at_s': detected,
            'ai_renewed': renewed,
            'ai_audio_before_interrupt_bytes': before_bytes,
            'ai_audio_total_bytes': after_bytes,
            'barge_in_detected': usage['barge_in_detected'],
            'answer_text': usage['answer_text'][:120],
            'event_counts': usage['event_counts'],
            'usage': usage['usage'],
        })

        # ⑤ 正常收尾：session.close → 等 session.closed
        try:
            client._send_json({'type': 'session.close'})
            deadline = time.time() + 5
            while time.time() < deadline:
                ev = client.recv(timeout=1.0)
                if ev.get('type') == 'session.closed':
                    scenario['session_closed'] = True
                    break
        except Exception as exc:
            scenario['session_close_error'] = repr(exc)
        scenario['wall_s'] = round(time.time() - t0, 1)
        print(f"    打断后新回复 renewed={renewed}，打断前 AI 音频 "
              f"{before_bytes}B / 总 {after_bytes}B，墙钟 {scenario['wall_s']}s",
              flush=True)
        if usage['usage']:
            u = usage['usage']
            print(f"    usage: audio={u.get('audio_duration_ms')}ms "
                  f"vision={u.get('vision_duration_ms')}ms "
                  f"responses={u.get('response_count')}", flush=True)
            print(f"    raw usage: {json.dumps(u.get('details'), ensure_ascii=False)[:400]}",
                  flush=True)
        return scenario
    finally:
        scenario.setdefault('wall_s', round(time.time() - t0, 1))
        client.close()


# ── 令牌消费记录 ──

def fetch_token_log(api_key, base_url, since_epoch):
    req = urllib.request.Request(
        f'{base_url}/api/log/token',
        headers={'Authorization': f'Bearer {api_key}'})
    with urllib.request.urlopen(req, timeout=20) as resp:
        body = json.loads(resp.read().decode())
    if not body.get('success'):
        return {'error': body.get('message')}
    logs = body.get('data') or []
    picked = []
    for log in logs:
        try:
            if (log.get('created_at') or 0) >= int(since_epoch) - 5:
                picked.append(log)
        except Exception:
            picked.append(log)
    return {'count_since_start': len(picked),
            'logs': picked[-8:],
            'total_recent': len(logs)}


def main():
    ap = argparse.ArgumentParser(description='Seed Realtime 真实网关冒烟')
    ap.add_argument('--base-url',
                    default=os.environ.get('GATEWAY_BASE_URL', DEFAULT_BASE_URL).rstrip('/'))
    ap.add_argument('--model', default=DEFAULT_MODEL)
    ap.add_argument('--no-reconcile', action='store_true', help='不拉令牌消费记录')
    args = ap.parse_args()

    api_key = os.environ.get('GATEWAY_API_KEY', '')
    if not api_key:
        print('缺少网关令牌：请设置环境变量 GATEWAY_API_KEY', file=sys.stderr)
        return 2
    print(f'网关: {args.base_url}  model={args.model}  key 尾号 …{api_key[-4:]}',
          flush=True)
    REPORT.update({'base_url': args.base_url, 'model': args.model,
                   'api_key_tail': api_key[-4:]})

    t_start = time.time()
    REPORT['scenarios']['A_platform_executor'] = scenario_a(api_key, args.base_url,
                                                            args.model)
    time.sleep(2)
    REPORT['scenarios']['B_manual_barge_in'] = scenario_b(api_key, args.base_url,
                                                          args.model)

    if not args.no_reconcile:
        time.sleep(5)   # 等网关消费日志落库
        try:
            REPORT['token_log'] = fetch_token_log(api_key, args.base_url, t_start)
            tl = REPORT['token_log']
            print(f"\n=== 令牌消费记录（{tl.get('count_since_start')} 条新记录） ===",
                  flush=True)
            for log in tl.get('logs', []):
                other = log.get('other')
                if isinstance(other, str):
                    try:
                        other = json.loads(other)
                    except ValueError:
                        pass
                print(f"    #{log.get('id')} {log.get('model_name')} "
                      f"created_at={log.get('created_at')} other={other}",
                      flush=True)
        except Exception as exc:
            REPORT['token_log'] = {'error': repr(exc)}
            print(f'    拉取消费记录失败: {exc!r}', flush=True)

    os.makedirs(OUT_DIR, exist_ok=True)
    out_path = os.path.join(OUT_DIR, 'real_gateway_smoke_report.json')
    with open(out_path, 'w', encoding='utf-8') as f:
        json.dump(REPORT, f, ensure_ascii=False, indent=2, default=str)
    print(f'\n报告已写入 {out_path}（不含令牌）', flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
