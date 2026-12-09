# -*- coding: utf-8 -*-
"""时间轴渐进漂移 offset(t) 分箱与门控单测。

覆盖验收口径：
- 分箱最小 10s、控制点最多 30 个；
- 有条件启用：时间跨度 > 5s、相关性 |r| > 0.7、R² > 0.8，否则回退全局常量偏移；
- 内容对齐置信度门控 = 0.4，通过后直接返回 offset（不再落到后续策略）。
"""
import os

os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

import pytest

from device_service.domain.services.timestamp_aligner._content_alignment import (
    ContentAlignmentMixin,
)
from device_service.domain.services.timestamp_aligner._strategies import StrategyMixin
from device_service.domain.services.timestamp_aligner import constants


class _FakeRttm:
    """记录 _apply_effective_offset 入参的替身"""

    def __init__(self):
        self.calls = []

    def _apply_effective_offset(self, params, offset, playback_time_offsets=None,
                                drift_curve=None):
        self.calls.append({
            'params': params, 'offset': offset,
            'playback_time_offsets': playback_time_offsets,
            'drift_curve': drift_curve,
        })
        return {'adjusted': True}


class _Host(ContentAlignmentMixin, StrategyMixin):
    """最小宿主：只装配被测能力，避免引入完整 TimestampAligner 依赖"""

    def __init__(self):
        self._rttm_utils = _FakeRttm()

    def _validate_offset_reasonable(self, offset, ref_segments):
        return True


def _segments(times, play_order=None):
    return [
        {'start': t, 'end': t + 1.0, 'text': f't{idx}',
         'play_order': play_order}
        for idx, t in enumerate(times)
    ]


def _pairs(times, offsets, play_order=None):
    ref_segments = _segments(times, play_order)
    matched = [(0, i, 0.9, offsets[i]) for i in range(len(times))]
    return matched, ref_segments


# ==================== 常量口径 ====================

def test_constants_match_acceptance_criteria():
    assert constants.CONTENT_ALIGNMENT_CONFIDENCE_THRESHOLD == 0.4
    assert constants.DRIFT_MIN_BIN_SECONDS == 10.0
    assert constants.DRIFT_MAX_CONTROL_POINTS == 30
    assert constants.DRIFT_MIN_TIME_SPAN == 5.0
    assert constants.DRIFT_MIN_CORRELATION == 0.7
    assert constants.DRIFT_MIN_R_SQUARED == 0.8


# ==================== Pearson 相关性 ====================

class TestPearsonR:

    def test_perfect_positive_linear(self):
        points = [{'t': float(t), 'offset': 2.0 * t} for t in range(5)]
        assert ContentAlignmentMixin._pearson_r(points) == pytest.approx(1.0)

    def test_perfect_negative_linear(self):
        points = [{'t': float(t), 'offset': -2.0 * t} for t in range(5)]
        assert ContentAlignmentMixin._pearson_r(points) == pytest.approx(-1.0)

    def test_constant_offset_returns_none(self):
        points = [{'t': float(t), 'offset': 3.0} for t in range(5)]
        assert ContentAlignmentMixin._pearson_r(points) is None

    def test_insufficient_points_returns_none(self):
        assert ContentAlignmentMixin._pearson_r([{'t': 0.0, 'offset': 1.0}]) is None


# ==================== 启用门控 ====================

class TestDriftEnabled:

    def _curve(self, offsets, step=10.0):
        return [
            {'t': i * step, 'offset': off, 'count': 1}
            for i, off in enumerate(offsets)
        ]

    def test_linear_drift_enabled(self):
        host = _Host()
        assert host._drift_enabled(self._curve([0.5 + 0.1 * i for i in range(6)])) is True

    def test_control_points_too_few(self):
        host = _Host()
        assert host._drift_enabled(self._curve([0.0, 1.0])) is False

    def test_time_span_too_short(self):
        """3 个控制点但总跨度 <= 5s：不启用"""
        host = _Host()
        curve = [
            {'t': 0.0, 'offset': 0.0, 'count': 1},
            {'t': 2.0, 'offset': 1.0, 'count': 1},
            {'t': 5.0, 'offset': 2.0, 'count': 1},
        ]
        assert host._drift_enabled(curve) is False

    def test_correlation_below_threshold(self):
        """跨度足够但偏移上下震荡，|r| <= 0.7：不启用"""
        host = _Host()
        offsets = [5.0 if i % 2 == 0 else -5.0 for i in range(10)]
        assert host._drift_enabled(self._curve(offsets)) is False

    def test_constant_offset_disabled(self):
        host = _Host()
        assert host._drift_enabled(self._curve([2.0] * 8)) is False


# ==================== 分箱 ====================

class TestBuildDriftCurve:

    def test_linear_drift_produces_curve(self):
        host = _Host()
        times = list(range(0, 400, 10))  # 0..390，跨度 390s
        offsets = [0.5 + 0.01 * t for t in times]
        matched, ref_segments = _pairs(times, offsets)
        curve = host._build_drift_curve(matched, ref_segments)
        assert curve is not None
        assert curve['global'], '线性漂移应产出全局曲线'
        assert len(curve['global']) <= constants.DRIFT_MAX_CONTROL_POINTS

    def test_min_bin_seconds_is_10(self):
        """跨度 100s、每秒一个点：最小箱宽 10s => 11 个控制点（0..10 号箱）"""
        host = _Host()
        times = list(range(0, 101))  # 0..100
        offsets = [0.01 * t for t in times]
        matched, ref_segments = _pairs(times, offsets)
        curve = host._build_drift_curve(matched, ref_segments)
        assert curve is not None
        assert len(curve['global']) == 11

    def test_max_control_points_capped_at_30(self):
        """跨度 3000s、每 10s 一个点：箱宽自适应放大，控制点不超过 30"""
        host = _Host()
        times = list(range(0, 3001, 10))  # 0..3000
        offsets = [0.001 * t for t in times]
        matched, ref_segments = _pairs(times, offsets)
        curve = host._build_drift_curve(matched, ref_segments)
        assert curve is not None
        assert len(curve['global']) <= constants.DRIFT_MAX_CONTROL_POINTS

    def test_constant_offset_falls_back_to_none(self):
        """偏移恒定：无漂移可建模，回退全局常量偏移"""
        host = _Host()
        times = list(range(0, 400, 10))
        matched, ref_segments = _pairs(times, [2.0] * len(times))
        assert host._build_drift_curve(matched, ref_segments) is None

    def test_non_linear_offset_falls_back_to_none(self):
        """偏移非线性震荡：相关性门控不通过，回退全局常量偏移"""
        host = _Host()
        times = list(range(0, 400, 10))
        offsets = [5.0 if i % 2 == 0 else -5.0 for i in range(len(times))]
        matched, ref_segments = _pairs(times, offsets)
        assert host._build_drift_curve(matched, ref_segments) is None

    def test_empty_pairs_returns_none(self):
        host = _Host()
        assert host._build_drift_curve([], []) is None

    def test_out_of_range_ref_index_skipped(self):
        host = _Host()
        ref_segments = _segments([0.0, 10.0])
        matched = [(0, 0, 0.9, 1.0), (0, 99, 0.9, 2.0)]
        # 仅剩 1 个有效点，不足以建模
        assert host._build_drift_curve(matched, ref_segments) is None

    def test_play_order_curve_built_independently(self):
        host = _Host()
        times = list(range(0, 400, 10))
        offsets = [0.5 + 0.01 * t for t in times]
        matched, ref_segments = _pairs(times, offsets, play_order=1)
        curve = host._build_drift_curve(matched, ref_segments)
        assert curve is not None
        assert 1 in curve['by_play_order']


# ==================== 内容对齐置信度门控 ====================

def _make_host(offset, confidence, details=None):
    host = _Host()
    det = details if details is not None else {
        'matched_pairs': [(0, 0, 0.9, offset or 0.0)],
        'skipped_device': 0, 'skipped_ref': 0,
    }
    host._align_by_content = lambda d, r: (offset, confidence, det)
    return host


class TestContentAlignmentConfidenceGate:

    def test_below_threshold_returns_none(self):
        host = _make_host(2.5, 0.399)
        info = host._init_alignment_info()
        assert host._try_content_alignment([], [], [], info) is None

    def test_at_threshold_passes_and_returns_offset(self):
        """置信度恰为 0.4（>= 门限）：通过并直接以内容对齐 offset 调整"""
        host = _make_host(2.5, 0.4)
        info = host._init_alignment_info()
        result = host._try_content_alignment([], [], [], info)
        assert result is not None
        assert info['method'] == 'content_alignment'
        assert info['offset'] == pytest.approx(2.5)
        assert host._rttm_utils.calls[0]['offset'] == pytest.approx(2.5)

    def test_none_offset_returns_none(self):
        host = _make_host(None, 0.9)
        info = host._init_alignment_info()
        assert host._try_content_alignment([], [], [], info) is None

    def test_drift_curve_passed_through(self):
        drift = {'global': [{'t': 0.0, 'offset': 1.0, 'count': 1},
                            {'t': 100.0, 'offset': 2.0, 'count': 1}],
                 'by_play_order': {}}
        host = _make_host(1.5, 0.9, details={
            'matched_pairs': [(0, 0, 0.9, 1.5)],
            'skipped_device': 0, 'skipped_ref': 0,
            'drift_curve': drift,
        })
        info = host._init_alignment_info()
        assert host._try_content_alignment([], [], [], info) is not None
        assert info['method'] == 'content_alignment_drift'
        assert host._rttm_utils.calls[0]['drift_curve'] == drift
