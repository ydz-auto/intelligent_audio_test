# -*- coding: utf-8 -*-
"""重新执行/重新评估后旧分析结论自动作废（AnalysisRunner 数据版本指纹）。

背景：分析记录幂等键只跟 Skill 口径（schema + 版本 + 内容哈希）有关，与结果
数据无关；重新执行会重建结果行、重新评估会重写维度行，若只按幂等键判断就会
一直复用上一轮结论。这里用「结果/维度行 id + 创建时间」做数据版本指纹，
数据变了就让记录就地重跑（覆盖旧结论，不产生重复行）。
"""
from analysis_service.application.services.analysis_runner import (
    AnalysisRunner,
    _dimension_fingerprint_rows,
    _result_fingerprint_rows,
)


class TestDataVersionFingerprint:
    def test_same_rows_share_fingerprint(self):
        rows = [{'id': 9039, 'created_at': '2026-12-08T08:47:28'}]

        assert AnalysisRunner._fingerprint(_result_fingerprint_rows(rows)) == (
            AnalysisRunner._fingerprint(_result_fingerprint_rows(rows)))

    def test_recreated_result_rows_change_fingerprint(self):
        before = [{'id': 9039, 'created_at': '2026-12-08T08:47:28'}]
        after = [{'id': 9040, 'created_at': '2026-12-14T02:30:00'}]

        assert AnalysisRunner._fingerprint(_result_fingerprint_rows(before)) != (
            AnalysisRunner._fingerprint(_result_fingerprint_rows(after)))

    def test_reevaluated_dimension_rows_change_fingerprint(self):
        """重评重写维度行（id 不变、created_at 变）也算数据变化。"""
        before = {9039: [{'id': 1, 'created_at': '2026-12-08T08:49:41'}]}
        after = {9039: [{'id': 1, 'created_at': '2026-12-14T02:31:00'}]}

        assert AnalysisRunner._fingerprint(_dimension_fingerprint_rows(before)) != (
            AnalysisRunner._fingerprint(_dimension_fingerprint_rows(after)))


class TestDataChanged:
    def test_completed_record_with_same_fingerprint_is_reused(self):
        record = {'status': 'completed', 'context_sha256': 'abc'}

        assert AnalysisRunner._data_changed(record, 'abc') is False

    def test_fingerprint_mismatch_marks_stale(self):
        record = {'status': 'completed', 'context_sha256': 'abc'}

        assert AnalysisRunner._data_changed(record, 'def') is True

    def test_legacy_record_without_fingerprint_reruns_once(self):
        record = {'status': 'completed', 'context_sha256': None}

        assert AnalysisRunner._data_changed(record, 'def') is True

    def test_no_fingerprint_available_keeps_record(self):
        record = {'status': 'completed', 'context_sha256': 'abc'}

        assert AnalysisRunner._data_changed(record, '') is False
