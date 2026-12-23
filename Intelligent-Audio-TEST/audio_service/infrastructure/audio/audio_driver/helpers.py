# -*- coding: utf-8 -*-
"""音频驱动纯数值辅助（从 audio_driver.py 拆出，行为不变）。"""
from __future__ import annotations

import math

import numpy as np

# int16 满量程（模块常量，不进配置）
_INT16_FULL_SCALE = 32768.0


def gain_from_frame_sq_means(frame_sq_means, target_dbfs, threshold_factor,
                             abs_floor_dbfs):
    """由各帧平方均值算补偿增益（INT-2407 口径，wave / pydub 两条路径共用）。"""
    if frame_sq_means.size == 0:
        return 1.0, None
    frame_rms = np.sqrt(frame_sq_means)
    max_rms = float(frame_rms.max())
    if max_rms <= 0:
        return 1.0, None
    abs_floor = _INT16_FULL_SCALE * (10 ** (abs_floor_dbfs / 20.0))
    gate = max(max_rms * threshold_factor, abs_floor)
    active = frame_rms > gate
    if active.any():
        active_rms = float(np.sqrt(np.mean(np.square(frame_rms[active]))))
    else:
        active_rms = float(np.sqrt(np.mean(np.square(frame_rms))))
    current_rms_db = 20 * math.log10(max(active_rms, 1e-12) / _INT16_FULL_SCALE)
    gain_db = target_dbfs - current_rms_db
    return 10 ** (gain_db / 20), current_rms_db


def gcd(a, b):
    """计算最大公约数。"""
    while b:
        a, b = b, a % b
    return a
