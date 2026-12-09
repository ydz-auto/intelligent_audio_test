"""文本内容对齐（动态规划）方法"""

import difflib
import statistics
from shared.domain.ports.logging_port import log_not_emit
from .constants import (
    MAX_CANDIDATE_PAIRS,
    MIN_TEXT_SIMILARITY,
    MIN_CONTENT_MATCH_PAIRS,
    CONTENT_ALIGNMENT_SKIP_PENALTY,
    CONTENT_OUTLIER_OFFSET_THRESHOLD,
    DRIFT_MIN_BIN_SECONDS,
    DRIFT_MAX_CONTROL_POINTS,
    DRIFT_MIN_TIME_SPAN,
    DRIFT_MIN_CORRELATION,
    DRIFT_MIN_R_SQUARED,
    MIN_DRIFT_BINS,
)


class ContentAlignmentMixin:
    """基于文本内容的对齐方法：相似度计算、候选配对、DP 对齐"""

    def _compute_text_similarity(self, text_a, text_b):
        """计算两个文本的相似度（SequenceMatcher 字符级序列匹配）

        Args:
            text_a: 文本A
            text_b: 文本B

        Returns:
            float: 相似度 (0.0-1.0)
        """
        if not text_a or not text_b:
            return 0.0

        text_a = text_a.strip().lower()
        text_b = text_b.strip().lower()

        if len(text_a) < 3 or len(text_b) < 3:
            return 0.0

        return difflib.SequenceMatcher(None, text_a, text_b).ratio()

    def _find_candidate_pairs_by_text(self, device_segments, ref_segments, min_similarity=0.3):
        """基于文本相似度找到候选匹配对

        Args:
            device_segments: 设备片段列表
            ref_segments: 参考片段列表
            min_similarity: 最小相似度阈值

        Returns:
            list: [(device_idx, ref_idx, similarity), ...]
        """
        candidates = []

        for i, d_seg in enumerate(device_segments):
            d_text = d_seg.get('text', '')
            if not d_text:
                continue

            for j, r_seg in enumerate(ref_segments):
                r_text = r_seg.get('text', '')
                if not r_text:
                    continue

                similarity = self._compute_text_similarity(d_text, r_text)
                if similarity >= min_similarity:
                    candidates.append((i, j, similarity))

        candidates.sort(key=lambda x: x[2], reverse=True)
        return candidates[:MAX_CANDIDATE_PAIRS]

    def _align_by_content(self, device_segments, ref_segments):
        """基于文本内容的动态规划对齐

        使用 SequenceMatcher 构建 N×M 相似度矩阵，通过 DP 找到最优的
        设备-参考片段配对路径，从匹配对的时间差中计算鲁棒的偏移量。

        Args:
            device_segments: 设备片段列表 (each has 'start', 'end', 'text')
            ref_segments: 参考片段列表 (each has 'start', 'end', 'text')

        Returns:
            tuple: (offset, confidence, details_dict)
                - offset: float or None (None if alignment failed)
                - confidence: float (0.0-1.0)
                - details_dict: {
                    'matched_pairs': [(dev_idx, ref_idx, similarity, offset)],
                    'skipped_device': int,
                    'skipped_ref': int,
                  }
        """
        empty_details = {'matched_pairs': [], 'skipped_device': 0, 'skipped_ref': 0}

        if not device_segments or not ref_segments:
            return None, 0.0, empty_details

        # 提取文本
        d_texts = [seg.get('text', '').strip() for seg in device_segments]
        r_texts = [seg.get('text', '').strip() for seg in ref_segments]

        if not any(d_texts) or not any(r_texts):
            return None, 0.0, empty_details

        N = len(device_segments)
        M = len(ref_segments)

        # DP 对齐
        sim, dp, traceback = self._build_dp_alignment(d_texts, r_texts, device_segments, ref_segments, N, M)

        # 回溯
        matched_pairs, skipped_device, skipped_ref = self._backtrace_dp(
            traceback, sim, device_segments, ref_segments, N, M
        )

        if len(matched_pairs) < MIN_CONTENT_MATCH_PAIRS:
            details = {'matched_pairs': matched_pairs, 'skipped_device': skipped_device, 'skipped_ref': skipped_ref}
            return None, 0.0, details

        # 计算偏移量和置信度
        return self._compute_offset_and_confidence(
            matched_pairs, skipped_device, skipped_ref, N, ref_segments)

    def _build_dp_alignment(self, d_texts, r_texts, device_segments, ref_segments, N, M):
        """构建 DP 对齐表"""
        sim = [[0.0] * M for _ in range(N)]
        for i in range(N):
            if not d_texts[i]:
                continue
            for j in range(M):
                if not r_texts[j]:
                    continue
                sim[i][j] = self._compute_text_similarity(d_texts[i], r_texts[j])

        dp = [[0.0] * (M + 1) for _ in range(N + 1)]
        traceback = [[''] * (M + 1) for _ in range(N + 1)]

        for i in range(1, N + 1):
            for j in range(1, M + 1):
                match_score = float('-inf')
                if sim[i - 1][j - 1] >= MIN_TEXT_SIMILARITY:
                    time_penalty = max(
                        -0.01 * abs(device_segments[i - 1]['start'] - ref_segments[j - 1]['start']),
                        -0.5
                    )
                    match_score = dp[i - 1][j - 1] + sim[i - 1][j - 1] + time_penalty

                skip_ref_score = dp[i][j - 1] + CONTENT_ALIGNMENT_SKIP_PENALTY
                skip_dev_score = dp[i - 1][j] + CONTENT_ALIGNMENT_SKIP_PENALTY

                best = max(match_score, skip_ref_score, skip_dev_score)
                dp[i][j] = best

                if best == match_score:
                    traceback[i][j] = 'match'
                elif best == skip_ref_score:
                    traceback[i][j] = 'skip_ref'
                else:
                    traceback[i][j] = 'skip_device'

        return sim, dp, traceback

    def _backtrace_dp(self, traceback, sim, device_segments, ref_segments, N, M):
        """回溯 DP 表恢复对齐路径"""
        matched_pairs = []
        skipped_device = 0
        skipped_ref = 0
        i, j = N, M
        while i > 0 and j > 0:
            action = traceback[i][j]
            if action == 'match':
                dev_idx = i - 1
                ref_idx = j - 1
                pair_offset = device_segments[dev_idx]['start'] - ref_segments[ref_idx]['start']
                matched_pairs.append((dev_idx, ref_idx, sim[dev_idx][ref_idx], pair_offset))
                i -= 1
                j -= 1
            elif action == 'skip_ref':
                skipped_ref += 1
                j -= 1
            elif action == 'skip_device':
                skipped_device += 1
                i -= 1
            else:
                break
        while i > 0:
            skipped_device += 1
            i -= 1
        while j > 0:
            skipped_ref += 1
            j -= 1
        matched_pairs.reverse()
        return matched_pairs, skipped_device, skipped_ref

    @staticmethod
    def _pearson_r(points):
        """控制点 (t, offset) 的 Pearson 相关系数；方差为 0 时返回 None"""
        n = len(points)
        if n < 2:
            return None
        mean_t = sum(p['t'] for p in points) / n
        mean_o = sum(p['offset'] for p in points) / n
        cov = sum((p['t'] - mean_t) * (p['offset'] - mean_o) for p in points)
        var_t = sum((p['t'] - mean_t) ** 2 for p in points)
        var_o = sum((p['offset'] - mean_o) ** 2 for p in points)
        if var_t <= 0 or var_o <= 0:
            return None
        return cov / ((var_t ** 0.5) * (var_o ** 0.5))

    def _drift_enabled(self, curve):
        """渐进漂移启用门控：控制点数、时间跨度、线性相关性与拟合优度

        相关性 > 0.7、R² > 0.8、时间跨度 > 5s 才启用 offset(t) 曲线；
        任一条件不满足即返回 False，由调用方回退全局常量偏移。
        """
        # 少于 3 个控制点无法验证线性趋势（2 点必然 r=±1），按不启用处理
        if len(curve) < max(MIN_DRIFT_BINS, 3):
            log_not_emit('DEBUG', 'device_collector',
                         f'[drift] 控制点不足({len(curve)} < 3)，回退全局常量偏移', category='engine')
            return False

        span = max(p['t'] for p in curve) - min(p['t'] for p in curve)
        if span <= DRIFT_MIN_TIME_SPAN:
            log_not_emit('DEBUG', 'device_collector',
                         f'[drift] 时间跨度 {span:.1f}s <= {DRIFT_MIN_TIME_SPAN}s，回退全局常量偏移',
                         category='engine')
            return False

        r = self._pearson_r(curve)
        if r is None or abs(r) <= DRIFT_MIN_CORRELATION:
            log_not_emit('DEBUG', 'device_collector',
                         f'[drift] 相关性不足(r={r})，回退全局常量偏移', category='engine')
            return False
        r_squared = r * r
        if r_squared <= DRIFT_MIN_R_SQUARED:
            log_not_emit('DEBUG', 'device_collector',
                         f'[drift] R²={r_squared:.3f} <= {DRIFT_MIN_R_SQUARED}，回退全局常量偏移',
                         category='engine')
            return False
        return True

    def _build_drift_curve(self, matched_pairs, ref_segments):
        """按参考时间分箱拟合 offset(t) 渐进漂移曲线

        设备/播放时钟相对参考时钟存在渐进漂移，单一常量偏移会随音频时长累积误差。
        以参考片段起始时间分箱，每箱取匹配对偏移中位数作为该时间段的偏移锚点；
        同时按 play_order 分别分箱（多音频各轨独立漂移）。

        分箱最小 10s，控制点最多 30 个（箱宽随跨度自适应放大）；
        仅当曲线通过相关性/拟合优度/跨度门控时才启用，否则该曲线不产出，
        由调用方回退全局常量偏移。

        Returns:
            dict | None: {'global': [{'t','offset','count'}...],
                          'by_play_order': {play_order: [{'t','offset','count'}...]}}
            所有曲线均未通过门控时返回 None（退化为常量偏移）。
        """
        if not matched_pairs:
            return None

        def _collect(pairs):
            points = []
            for pair in pairs:
                ref_idx = pair[1]
                if ref_idx is None or ref_idx >= len(ref_segments):
                    continue
                t = ref_segments[ref_idx].get('start')
                if t is None:
                    continue
                points.append((float(t), float(pair[3])))
            return points

        def _bin(points):
            if not points:
                return []
            times = [t for t, _ in points]
            span = max(times) - min(times)
            # 分箱最小 10s；箱宽随跨度放大，保证控制点不超过 30 个
            bin_seconds = max(
                DRIFT_MIN_BIN_SECONDS,
                span / max(1, DRIFT_MAX_CONTROL_POINTS - 1),
            )
            buckets = {}
            for t, offset in points:
                key = int(t // bin_seconds)
                buckets.setdefault(key, []).append((t, offset))
            curve = [{
                't': statistics.median([x[0] for x in items]),
                'offset': statistics.median([x[1] for x in items]),
                'count': len(items),
            } for items in buckets.values()]
            curve.sort(key=lambda p: p['t'])
            return curve

        def _validated_curve(pairs):
            curve = _bin(_collect(pairs))
            if not curve or not self._drift_enabled(curve):
                return None
            return curve

        global_curve = _validated_curve(matched_pairs) or []

        po_groups = {}
        for pair in matched_pairs:
            ref_idx = pair[1]
            if ref_idx is None or ref_idx >= len(ref_segments):
                continue
            po = ref_segments[ref_idx].get('play_order')
            if po is not None:
                po_groups.setdefault(po, []).append(pair)
        by_play_order = {}
        for po, pairs in po_groups.items():
            curve = _validated_curve(pairs)
            if curve:
                by_play_order[po] = curve

        if not global_curve and not by_play_order:
            return None

        po_points = {po: len(c) for po, c in by_play_order.items()}
        log_not_emit('INFO', 'device_collector',
                     f'[drift] 启用 offset(t) 曲线: global_points={len(global_curve)}, '
                     f'by_play_order={po_points}',
                     category='engine')
        return {'global': global_curve, 'by_play_order': by_play_order}

    def _compute_offset_and_confidence(self, matched_pairs, skipped_device, skipped_ref, N,
                                       ref_segments=None):
        """从匹配对计算偏移量和置信度"""
        offsets = [p[3] for p in matched_pairs]
        median_offset = statistics.median(offsets)

        filtered_pairs = [
            p for p in matched_pairs
            if abs(p[3] - median_offset) <= CONTENT_OUTLIER_OFFSET_THRESHOLD
        ]

        if len(filtered_pairs) < MIN_CONTENT_MATCH_PAIRS:
            details = {'matched_pairs': matched_pairs, 'skipped_device': skipped_device, 'skipped_ref': skipped_ref}
            return None, 0.0, details

        final_offset = statistics.median([p[3] for p in filtered_pairs])

        avg_similarity = statistics.mean([p[2] for p in filtered_pairs])
        unique_device_matched = len(set(p[0] for p in filtered_pairs))
        device_coverage = unique_device_matched / N

        if len(filtered_pairs) >= 3:
            offset_stdev = statistics.stdev([p[3] for p in filtered_pairs])
            offset_consistency = max(0.0, 1.0 - offset_stdev / CONTENT_OUTLIER_OFFSET_THRESHOLD)
        else:
            offsets = [p[3] for p in filtered_pairs]
            offset_consistency = max(0.0, 1.0 - abs(offsets[0] - offsets[1]) / CONTENT_OUTLIER_OFFSET_THRESHOLD)

        confidence = avg_similarity * device_coverage * offset_consistency

        details = {
            'matched_pairs': filtered_pairs,
            'skipped_device': skipped_device,
            'skipped_ref': skipped_ref,
            # 渐进漂移曲线用未按全局中位数剔除的匹配对建模：
            # 长时间播放的尾部漂移会偏离全局中位数，若先剔除会丢失漂移信息
            'drift_curve': self._build_drift_curve(matched_pairs, ref_segments),
        }
        return final_offset, confidence, details
