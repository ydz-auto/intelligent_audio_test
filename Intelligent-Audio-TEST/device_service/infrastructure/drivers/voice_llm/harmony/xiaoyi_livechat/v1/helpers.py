# -*- coding: utf-8 -*-
"""小艺通话驱动 v1 的纯工具函数（从 __init__.py 拆出，行为不变）。"""
import os
import re
import subprocess

from device_service.infrastructure.drivers.driver_constants import HDC_TIMEOUT


def as_bool(value):
    """兼容配置中 snake/camel 的布尔值（与 e2e_aggregator._as_bool 一致）。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in ('true', '1', 'yes', 'y', '是')
    return False


def hdc_shell(device_sn, *args):
    return subprocess.run(
        ['hdc', '-t', device_sn, 'shell'] + list(args),
        check=False, capture_output=True, text=True, timeout=HDC_TIMEOUT
    )


def parse_pcm_fmt(remote):
    """从 PCM 文件名解析 (sample_rate, channels, sample_width)。"""
    base = os.path.basename(remote)
    parts = re.sub(r'^r\d+_', '', base).split('_')
    try:
        sr, ch, bdf = int(parts[1]), int(parts[2]), int(parts[3])
    except (IndexError, ValueError):
        return None
    if bdf != 1:  # 仅支持 16-bit
        return None
    return sr, ch, 2


def classify_hw_params(out):
    """hw_params 输出分类: True=有参数内容(正在回复); False=closed(回复完成); None=未知。"""
    if not out or not out.strip():
        return None
    return 'closed' not in out.splitlines()[0].strip().lower()


def remove_quietly(path):
    """删除临时文件（失败仅忽略，不阻断主流程）"""
    try:
        if path and os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def write_pcm_wav(pcm_path, wav_path, sample_rate, channels, sample_width=2,
                  extract_channel=None):
    """把裸 PCM 分块写为 wav（可选抽单声道）；异常由调用方捕获并记录。"""
    import array
    import wave

    frame_size = sample_width * channels
    chunk_bytes = sample_rate * frame_size  # 每次读 1 秒
    if extract_channel is not None:
        with wave.open(wav_path, 'wb') as wf:
            wf.setnchannels(1)
            wf.setsampwidth(sample_width)
            wf.setframerate(sample_rate)
            with open(pcm_path, 'rb') as f:
                while True:
                    raw = f.read(chunk_bytes)
                    if not raw:
                        break
                    raw = raw[:len(raw) - (len(raw) % frame_size)]
                    if not raw:
                        break
                    samples = array.array('h')
                    samples.frombytes(raw)
                    mono = samples[extract_channel::channels]
                    wf.writeframes(mono.tobytes())
        return wav_path
    with wave.open(wav_path, 'wb') as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sample_width)
        wf.setframerate(sample_rate)
        with open(pcm_path, 'rb') as f:
            while True:
                raw = f.read(chunk_bytes)
                if not raw:
                    break
                raw = raw[:len(raw) - (len(raw) % frame_size)]
                if not raw:
                    break
                wf.writeframes(raw)
    return wav_path
