# -*- coding: utf-8 -*-
"""ffmpeg 解码后端（INT-67 混音源载入）

职责单一：把任意容器/编码（WAV 各变体含 EXTENSIBLE、MP3/AAC/FLAC/OGG…）
解码成 float32 原始 PCM，并保留源采样率/声道数；后续的重采样、声道转换、
位深量化、SPL 增益仍由 AudioFormatAdapter 用 numpy/scipy 完成，保证混音
行为确定、与历史 SPL 校准一致。

为什么需要：Python 标准库 wave 只认 WAVE_FORMAT_PCM，ffmpeg 产出的 32bit
WAV 普遍是 WAVE_FORMAT_EXTENSIBLE(0xFFFE)，会解析失败并退化成「按元数据
s16 读」，表现为时长翻倍、全噪声。ffmpeg/ffprobe 不可用时由调用方回退到
format_adapter 的内置 RIFF 解析。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from typing import Optional, Tuple

_FFMPEG = shutil.which('ffmpeg')
_FFPROBE = shutil.which('ffprobe')
_TIMEOUT = 120

_CONTAINER_MAGICS = (
    b'RIFF', b'RIFX', b'FORM', b'OggS', b'fLaC', b'ID3',
    b'\x1aE\xdf\xa3',          # Matroska/WebM
    b'\xff\xfb', b'\xff\xf3',  # MP3 帧同步
)


def available() -> bool:
    """ffmpeg + ffprobe 均可用才走解码后端。"""
    return bool(_FFMPEG and _FFPROBE)


def is_container_payload(pcm: bytes) -> bool:
    """是否为带容器头的音频（RIFF/OGG/FLAC/MP3/MP4/MKV…）。

    裸 PCM 没有文件头，ffmpeg 无法盲猜采样率，必须按库内元数据解析。
    """
    if not pcm:
        return False
    if any(pcm.startswith(magic) for magic in _CONTAINER_MAGICS):
        return True
    if len(pcm) >= 8 and pcm[4:8] == b'ftyp':   # MP4/M4A
        return True
    return False


def decode_to_float32(pcm: bytes, suffix: str = '.bin') -> Optional[Tuple[bytes, int, int]]:
    """解码为 float32 裸 PCM，返回 (数据, 采样率, 声道数)；失败/不可用返回 None。"""
    if not available():
        return None
    fd, path = tempfile.mkstemp(suffix=suffix or '.bin')
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(pcm)
        probe = subprocess.run(
            [_FFPROBE, '-v', 'error', '-select_streams', 'a:0',
             '-show_entries', 'stream=sample_rate,channels', '-of', 'json', path],
            capture_output=True, timeout=_TIMEOUT, check=False,
        )
        if probe.returncode != 0:
            return None
        streams = (json.loads(probe.stdout or b'{}') or {}).get('streams') or []
        if not streams:
            return None
        rate = int(streams[0].get('sample_rate') or 0)
        channels = int(streams[0].get('channels') or 0)
        if rate <= 0 or channels <= 0:
            return None
        decoded = subprocess.run(
            [_FFMPEG, '-v', 'error', '-nostdin', '-i', path,
             '-f', 'f32le', '-acodec', 'pcm_f32le', 'pipe:1'],
            capture_output=True, timeout=_TIMEOUT, check=False,
        )
        if decoded.returncode != 0 or not decoded.stdout:
            return None
        return decoded.stdout, rate, channels
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def transcode_to_pcm16(src_path: str, dst_path: str) -> bool:
    """把任意可解码音频转成 16bit PCM WAV（保留源采样率/声道数）。

    用于标准库 `wave` 无法解析的 WAV（WAVE_FORMAT_IEEE_FLOAT=3 / EXTENSIBLE）。
    成功返回 True，ffmpeg 不可用或转码失败返回 False。
    """
    if not available():
        return False
    try:
        proc = subprocess.run(
            [_FFMPEG, '-v', 'error', '-nostdin', '-y', '-i', src_path,
             '-map', '0:a:0', '-acodec', 'pcm_s16le', '-f', 'wav', dst_path],
            capture_output=True, timeout=_TIMEOUT, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    if proc.returncode != 0:
        return False
    try:
        return os.path.getsize(dst_path) > 0
    except OSError:
        return False
