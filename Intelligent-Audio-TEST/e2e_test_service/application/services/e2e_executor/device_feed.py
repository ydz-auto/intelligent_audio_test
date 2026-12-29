# -*- coding: utf-8 -*-
"""E2E 设备灌音（device_feed）投递：离线混音 → 推送/灌入设备。

音箱播放（speaker）走 audio_service/audio_driver 的**实时混音**；
设备灌音（device_feed）不复用声卡输出，改用 ``shared.audio_mix`` 离线混音
（与 API 链路同源的多源叠加 + 时间轴 + SPL 增益），产出混音音频后经
device_service 的驱动 ``feed_audio`` 动作灌入被测设备，等待与混音音频
等长的时长后由既有后处理/采集链路抓日志。

本模块只做「配置归一 + 混音 + 时间轴」，不直接发 gRPC/调驱动；
设备投递由 E2EDeviceManager.feed_audio_devices 负责，便于单测替身。
"""
from __future__ import annotations

import base64
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterator, List, Optional

from shared.models.common_enums import AudioDeliveryMode, AudioMixMode

# 默认灌音目标格式：24kHz / s16 / mono / wav（可被 Task.config.device_feed_format 覆盖）
DEFAULT_DEVICE_FEED_FORMAT = {
    'sample_rate': 24000,
    'bit_depth': 's16',
    'channels': 1,
    'container': 'wav',
}

_DELIVERY_KEY = 'audio_delivery'
_FEED_FORMAT_KEY = 'device_feed_format'


def resolve_audio_delivery_mode(task_config: Optional[Dict[str, Any]]) -> str:
    """解析任务级音频投递方式；缺省/未知值回落 speaker（旧任务零回归）。"""
    raw = (task_config or {}).get(_DELIVERY_KEY)
    if isinstance(raw, AudioDeliveryMode):
        return raw.value
    val = str(raw or '').strip().lower()
    if val == AudioDeliveryMode.DEVICE_FEED.value:
        return AudioDeliveryMode.DEVICE_FEED.value
    return AudioDeliveryMode.SPEAKER.value


def is_device_feed(task_config: Optional[Dict[str, Any]]) -> bool:
    """任务是否选择「混音灌入设备」投递方式。"""
    return resolve_audio_delivery_mode(task_config) == AudioDeliveryMode.DEVICE_FEED.value


def resolve_mix_mode(task_config: Optional[Dict[str, Any]]) -> str:
    """解析任务级混音方式（Task.config.mix_mode）。

    显式配置 realtime / offline 优先；缺省按投递方式回落：
    speaker → realtime（沿用现有实时混音），device_feed → offline（整段混音文件灌入）。
    """
    cfg = task_config or {}
    raw = cfg.get('mix_mode', cfg.get('audio_mix_mode'))
    if isinstance(raw, AudioMixMode):
        val = raw.value
    else:
        val = str(raw or '').strip().lower()
    if val in (AudioMixMode.REALTIME.value, AudioMixMode.OFFLINE.value):
        return val
    return (AudioMixMode.OFFLINE.value if is_device_feed(cfg)
            else AudioMixMode.REALTIME.value)


def is_offline_mix(task_config: Optional[Dict[str, Any]]) -> bool:
    """是否按离线混音（整段渲染）执行。"""
    return resolve_mix_mode(task_config) == AudioMixMode.OFFLINE.value


DEVICE_AUDIO_MODES_KEY = 'device_audio_modes'


def normalize_device_audio_modes(task_config: Optional[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """归一任务级逐设备覆盖配置（Task.config.device_audio_modes）。

    结构：{"<device_id>": {"audio_delivery": "speaker|device_feed",
                           "mix_mode": "realtime|offline"}}
    仅保留合法键值；未配置/非法返回空 dict。
    """
    raw = (task_config or {}).get(DEVICE_AUDIO_MODES_KEY)
    if not isinstance(raw, dict):
        return {}
    result: Dict[str, Dict[str, Any]] = {}
    for device_id, entry in raw.items():
        if not isinstance(entry, dict):
            continue
        normalized: Dict[str, Any] = {}
        delivery = entry.get('audio_delivery')
        if delivery in (AudioDeliveryMode.SPEAKER.value, AudioDeliveryMode.DEVICE_FEED.value):
            normalized['audio_delivery'] = delivery
        mix_mode = entry.get('mix_mode')
        if mix_mode in (AudioMixMode.REALTIME.value, AudioMixMode.OFFLINE.value):
            normalized['mix_mode'] = mix_mode
        if normalized:
            result[str(device_id)] = normalized
    return result


def effective_task_config_for_device(task_config: Optional[Dict[str, Any]],
                                     device_id) -> Dict[str, Any]:
    """叠加指定设备的音频投递/混音覆盖项，返回该设备生效的任务配置。"""
    effective = dict(task_config or {})
    if device_id in (None, ''):
        return effective
    modes = normalize_device_audio_modes(task_config)
    override = modes.get(str(device_id))
    if not override:
        return effective
    effective.update(override)
    return effective


def resolve_effective_audio_config(task_config: Optional[Dict[str, Any]],
                                   device_id) -> tuple[str, str]:
    """返回指定设备生效的 (audio_delivery, mix_mode)。"""
    effective = effective_task_config_for_device(task_config, device_id)
    return resolve_audio_delivery_mode(effective), resolve_mix_mode(effective)


def resolve_target_format(task_config: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """解析灌音目标音频格式（缺省 24kHz/s16/mono/wav）。"""
    fmt = dict(DEFAULT_DEVICE_FEED_FORMAT)
    custom = (task_config or {}).get(_FEED_FORMAT_KEY)
    if isinstance(custom, dict):
        for key in ('sample_rate', 'bit_depth', 'channels', 'container'):
            if custom.get(key) is not None:
                fmt[key] = custom[key]
    return fmt


def _audio_attr(audio: Any, name: str, default=None):
    if audio is None:
        return default
    if isinstance(audio, dict):
        return audio.get(name, default)
    return getattr(audio, name, default)


def _to_int(value) -> Optional[int]:
    if value in (None, ''):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _default_audio_lookup(audio_id: int):
    from e2e_test_service.infrastructure.acl import AudioAclRepositoryImpl
    return AudioAclRepositoryImpl().get_audio_by_id(int(audio_id))


def _enrich_audio_entry(cfg: Dict[str, Any], lookup: Callable[[int], Any],
                        *, default_type: str) -> Optional[Dict[str, Any]]:
    """补齐混音条目资源字段（file_path/sample_rate/duration），缺 audio_id 返回 None。

    混音模块按 storage 读源文件，file_path 必须是 audio 表存储路径
    （GetAudio 返回的 file_path，与 API 混音链路同一约定）。
    """
    audio_id = _to_int(cfg.get('audio_id'))
    if audio_id is None:
        return None
    audio = lookup(audio_id)
    if audio is None:
        raise ValueError(f"音频 {audio_id} 不存在，无法构建灌音混音配置")
    entry = dict(cfg)
    entry['audio_id'] = audio_id
    entry.setdefault('type', default_type)
    file_path = entry.get('file_path') or _audio_attr(audio, 'file_path')
    if not file_path:
        raise ValueError(f"音频 {audio_id} 缺少 file_path，无法混音")
    entry['file_path'] = file_path
    if entry.get('sample_rate') is None:
        entry['sample_rate'] = _audio_attr(audio, 'sample_rate')
    if entry.get('duration') is None:
        entry['duration'] = _audio_attr(audio, 'duration')
    return entry


def _round_noise_block(round_config: Dict[str, Any],
                       case_config: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """解析本轮生效噪声配置块（优先级 case 级 > 轮次级 > segment 级）。

    与 E2E 音箱链路 build_noise_info 的优先级口径一致；灌音不需要播放设备，
    只要音频有效即生效。
    """
    candidates = []
    if isinstance(case_config.get('background_noise'), dict):
        candidates.append(case_config.get('background_noise'))
    if isinstance(round_config.get('background_noise'), dict):
        candidates.append(round_config.get('background_noise'))
    audios = round_config.get('audios') or []
    if audios and isinstance(audios[0], dict) and isinstance(audios[0].get('background_noise'), dict):
        candidates.append(audios[0].get('background_noise'))
    for block in candidates:
        if _to_int(block.get('audio_id')) is not None:
            return block
    return None


def _interferer_delay_ms(interferer: Dict[str, Any]) -> float:
    """干扰人开始延迟归一为毫秒（嵌套结构为毫秒，扁平结构为秒）。"""
    raw = interferer.get('start_delay')
    if raw is None:
        raw = interferer.get('startDelay', 0)
    try:
        raw = float(raw or 0)
    except (TypeError, ValueError):
        raw = 0.0
    if raw < 0:
        return 0.0
    # 与 playback_config_builder 同款启发式：>100 视为毫秒，否则视为秒
    return raw if raw > 100 else raw * 1000.0


def _extract_interferers(round_config: Dict[str, Any],
                         round_algo_params: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """提取干扰人配置（算法参数独立列 > 轮次级 > segment 级）。"""
    for candidate in (
        (round_algo_params or {}).get('interferers'),
        round_config.get('interferers'),
        (round_config.get('audios') or [{}])[0].get('interferers')
        if round_config.get('audios') and isinstance(round_config.get('audios')[0], dict) else None,
    ):
        if isinstance(candidate, list) and candidate:
            return candidate
    return []


def _normalize_interferer(interferer: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    if not isinstance(interferer, dict):
        return None
    audio_info = interferer.get('audio') if isinstance(interferer.get('audio'), dict) else {}
    audio_id = _to_int(
        interferer.get('audio_id')
        or audio_info.get('id')
        or audio_info.get('audio_id')
    )
    if audio_id is None:
        return None
    return {
        'audio_id': audio_id,
        'type': 'interferer',
        'spl': interferer.get('spl'),
        'loop': bool(interferer.get('loop', False)),
        'delay': _interferer_delay_ms(interferer),
        'play_order': 0,
    }


def _normalize_noise_block(block: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not isinstance(block, dict):
        return None
    audio_id = _to_int(block.get('audio_id'))
    if audio_id is None:
        return None
    return {
        'audio_id': audio_id,
        'type': 'noise',
        'spl': block.get('spl'),
        'loop': bool(block.get('loop', True)),
        'delay': float(block.get('delay') or 0),
        'play_order': 0,
    }


def _extract_param(round_algo_params: Dict[str, Any], case_config: Dict[str, Any],
                   key: str, default: float = 0.0) -> float:
    value = (round_algo_params or {}).get(key)
    if value is None:
        algo = case_config.get('algorithm_params')
        if isinstance(algo, dict):
            value = algo.get(key)
    if value is None:
        value = case_config.get(key)
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return default


def build_render_config(task_id: str, round_config: Dict[str, Any],
                        case_config: Dict[str, Any],
                        round_algo_params: Optional[Dict[str, Any]] = None,
                        target_format: Optional[Dict[str, Any]] = None,
                        audio_lookup: Optional[Callable[[int], Any]] = None) -> Dict[str, Any]:
    """E2E 轮次配置 → shared.audio_mix render_config。

    - 干声：rounds[].audios（跳过 audio_type=noise 的资源）；
    - 噪声：case 级 > 轮次级 > segment 级 background_noise，loop 默认 True；
    - 干扰人：算法参数 interferers > 轮次级 > segment 级 interferers，
      start_delay 归一为毫秒。
    """
    round_config = round_config if isinstance(round_config, dict) else {}
    case_config = case_config if isinstance(case_config, dict) else {}
    lookup = audio_lookup or _default_audio_lookup

    cache: Dict[int, Any] = {}

    def cached_lookup(audio_id: int):
        if audio_id not in cache:
            cache[audio_id] = lookup(audio_id)
        return cache[audio_id]

    audios: List[Dict[str, Any]] = []
    for raw in round_config.get('audios') or []:
        if not isinstance(raw, dict):
            continue
        audio_id = _to_int(raw.get('audio_id'))
        if audio_id is None:
            continue
        audio = cached_lookup(audio_id)
        audio_type = str(_audio_attr(audio, 'audio_type', '') or '').lower()
        if audio_type == 'noise':
            continue
        entry = {
            'audio_id': audio_id,
            'type': 'speaker',
            'spl': raw.get('spl'),
            'play_order': raw.get('play_order', 0),
        }
        enriched = _enrich_audio_entry(entry, cached_lookup, default_type='speaker')
        if enriched:
            audios.append(enriched)

    for idx, raw in enumerate(_extract_interferers(round_config, round_algo_params or {})):
        normalized = _normalize_interferer(raw)
        if not normalized:
            continue
        normalized['play_order'] = idx
        enriched = _enrich_audio_entry(normalized, cached_lookup, default_type='interferer')
        if enriched:
            audios.append(enriched)

    noise = _normalize_noise_block(_round_noise_block(round_config, case_config))
    if noise:
        noise = _enrich_audio_entry(noise, cached_lookup, default_type='noise')

    if not audios and not noise:
        return {'audios': [], 'target_format': dict(target_format or DEFAULT_DEVICE_FEED_FORMAT),
                'task_id': str(task_id)}

    config: Dict[str, Any] = {
        'task_id': str(task_id),
        'audios': audios or [],
        'overlap_rate': _extract_param(round_algo_params or {}, case_config, 'overlap_rate'),
        'overlap_time': _extract_param(round_algo_params or {}, case_config, 'overlap_time'),
        'target_format': dict(target_format or DEFAULT_DEVICE_FEED_FORMAT),
    }
    if noise:
        # 已按 E2E 优先级（case > round > segment）归一，统一走 round_noise 槽位
        config['round_noise'] = noise
    return config


@dataclass
class FeedAudioArtifact:
    """一次混音的产物与时间轴（相对时间，待投递起点落定后补齐绝对时间戳）。

    storage_path 为空表示流式混音（realtime），不落混音文件。
    """

    storage_path: str
    container: str
    sample_rate: int
    bit_depth: str
    channels: int
    duration_s: float
    timeline_specs: List[Dict[str, Any]] = field(default_factory=list)
    chunk_duration_ms: int = 0

    def format_info(self) -> Dict[str, Any]:
        return {
            'container': self.container,
            'sample_rate': self.sample_rate,
            'bit_depth': self.bit_depth,
            'channels': self.channels,
            'duration_s': self.duration_s,
        }


def _build_timeline_specs(context, render_config: Dict[str, Any]) -> List[Dict[str, Any]]:
    """按混音 placement 生成每条音频的相对时间轴（供 _collect_playback_timestamps 消费）。"""
    rate = context.target_format.sample_rate
    channels = max(1, context.target_format.channels)
    total_duration = context.total_frames / rate if rate else 0.0
    specs: List[Dict[str, Any]] = []
    for src_idx, start_frame in context.placements:
        src = context.sources[src_idx]
        frames = len(src.samples) // channels if src.samples is not None else 0
        start_sec = start_frame / rate if rate else 0.0
        if src.kind == 'noise' and src.loop:
            end_sec = total_duration
        else:
            end_sec = start_sec + (frames / rate if rate else 0.0)
        specs.append({
            'config': {
                'audio_id': src.audio_id,
                'play_order': src.play_order,
                'type': src.kind,
                'is_noise': src.kind == 'noise',
            },
            'audio': None,
            'file': '',
            'start': start_sec,
            'end': end_sec,
            'timeline_duration': (frames / rate if rate else 0.0),
            'is_noise': src.kind == 'noise',
        })
    return specs


def _prepare_context(task_id: str, round_config: Dict[str, Any],
                     case_config: Dict[str, Any],
                     round_algo_params: Optional[Dict[str, Any]] = None,
                     target_format: Optional[Dict[str, Any]] = None,
                     audio_lookup: Optional[Callable[[int], Any]] = None):
    """构建 render_config 并完成混音前置（源加载/格式适配/增益/时间轴）。"""
    render_config = build_render_config(
        task_id, round_config, case_config,
        round_algo_params=round_algo_params,
        target_format=target_format,
        audio_lookup=audio_lookup,
    )
    if not render_config.get('audios') and not render_config.get('round_noise'):
        raise ValueError("本轮没有可混音的音频")
    from shared.audio_mix.orchestrator import audio_stream_orchestrator
    context = audio_stream_orchestrator.prepare(render_config)
    return render_config, context


def mix_round_to_storage(task_id: str, round_config: Dict[str, Any],
                         case_config: Dict[str, Any],
                         round_algo_params: Optional[Dict[str, Any]] = None,
                         test_case_id: Optional[str] = None,
                         round_number: int = 0,
                         target_format: Optional[Dict[str, Any]] = None,
                         audio_lookup: Optional[Callable[[int], Any]] = None,
                         storage_backend=None) -> FeedAudioArtifact:
    """离线混音本轮音频并写入存储，返回产物路径、格式与相对时间轴。

    Raises:
        ValueError: 本轮无音频可混音或音频资源缺失。
    """
    render_config, context = _prepare_context(
        task_id, round_config, case_config,
        round_algo_params=round_algo_params,
        target_format=target_format,
        audio_lookup=audio_lookup,
    )
    from shared.audio_mix.render_file import RenderAudioFile

    rendered = RenderAudioFile.render(context)
    audio_bytes = base64.b64decode(rendered.get('audio_base64', ''))
    if not audio_bytes:
        raise ValueError("灌音混音产物为空")

    container = str(rendered.get('container') or render_config['target_format'].get('container') or 'wav').lower()
    ext = 'wav' if container == 'wav' else 'pcm'
    key = (f"device_feed/{task_id}/{test_case_id or 'case'}/"
           f"round_{int(round_number)}_{int(time.time() * 1000)}.{ext}")
    content_type = 'audio/wav' if ext == 'wav' else 'audio/pcm'

    if storage_backend is None:
        from shared.infrastructure.storage import storage as storage_backend
    storage_path = storage_backend.save_bytes(audio_bytes, 'case_result', key,
                                              content_type=content_type)

    rate = int(rendered.get('sample_rate') or context.target_format.sample_rate)
    duration_s = float(context.total_frames) / rate if rate else 0.0
    return FeedAudioArtifact(
        storage_path=storage_path,
        container=container,
        sample_rate=rate,
        bit_depth=str(rendered.get('bit_depth') or context.target_format.bit_depth),
        channels=int(rendered.get('channels') or context.target_format.channels),
        duration_s=duration_s,
        timeline_specs=_build_timeline_specs(context, render_config),
    )


def stream_round_chunks(task_id: str, round_config: Dict[str, Any],
                        case_config: Dict[str, Any],
                        round_algo_params: Optional[Dict[str, Any]] = None,
                        target_format: Optional[Dict[str, Any]] = None,
                        audio_lookup: Optional[Callable[[int], Any]] = None
                        ) -> tuple[FeedAudioArtifact, Iterator[Dict[str, Any]]]:
    """实时流式混音：按 100ms 窗口逐 chunk 产出裸 PCM（base64），不落混音文件。

    返回 (artifact_meta, chunks)；artifact_meta.storage_path 为空，
    container='pcm'（chunk 为裸 PCM，不含 WAV 头）。
    """
    render_config, context = _prepare_context(
        task_id, round_config, case_config,
        round_algo_params=round_algo_params,
        target_format=target_format,
        audio_lookup=audio_lookup,
    )
    from shared.audio_mix.orchestrator import AudioStreamOrchestrator
    from shared.audio_mix.render_stream import RenderAudioStream

    fmt = context.target_format
    rate = int(fmt.sample_rate)
    duration_s = float(context.total_frames) / rate if rate else 0.0
    artifact = FeedAudioArtifact(
        storage_path='',
        container='pcm',
        sample_rate=rate,
        bit_depth=str(fmt.bit_depth),
        channels=int(fmt.channels),
        duration_s=duration_s,
        timeline_specs=_build_timeline_specs(context, render_config),
        chunk_duration_ms=AudioStreamOrchestrator.chunk_duration_ms(),
    )
    return artifact, RenderAudioStream.render(context)


def materialize_timelines(artifact: FeedAudioArtifact, start_epoch: float) -> List[Dict[str, Any]]:
    """把相对时间轴落到灌音起点（epoch 秒），补齐绝对起止与毫秒时间戳。"""
    timelines: List[Dict[str, Any]] = []
    for spec in artifact.timeline_specs:
        timeline = dict(spec)
        timeline['config'] = dict(spec.get('config') or {})
        actual_play_time = start_epoch + float(spec.get('start') or 0)
        actual_end_time = start_epoch + float(spec.get('end') or 0)
        timeline['actual_play_time'] = actual_play_time
        timeline['actual_end_time'] = actual_end_time
        timeline['playback_start_time_ms'] = int(round(actual_play_time * 1000))
        timeline['playback_end_time_ms'] = int(round(actual_end_time * 1000))
        timelines.append(timeline)
    return timelines
