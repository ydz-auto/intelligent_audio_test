# -*- coding: utf-8 -*-
"""缺陷基线登记（当前基线为空：7 项 P2 + E2E-KNOWN-008 均已修复并验证）。

2026-12-30 修复验证：
- `ydz-auto/fix-e2e-p2-frontend@b65bc6dee` 合入 `b344a7a7c` 后，原 7 项 P2 基线
  （E2E-KNOWN-001 ~ 007）在隔离栈重跑中全部不再命中，已移出基线匹配并转为
  `test_p2_fixes_regression.py` 正向回归断言。
- E2E-KNOWN-008（Sonner toast 关闭按钮 aria-label 英文 `Close toast`）已由
  `3c1a41252` 修复（`frontend-react/src/components/ui/sonner.tsx` 设置
  `closeButtonAriaLabel: '关闭提示'`、`containerAriaLabel: '通知'`），
  同步移入 `RESOLVED_ISSUES` 并从 `classify_known` 移除豁免；正向断言见
  `test_p2_fixes_regression.py::test_toast_close_button_chinese_a11y_label`。

当前 `KNOWN_ISSUES` 为空：任何 P0/P1/P2（包括英文 `Close toast` 回归、嵌套 main、
对比度不足、外露「用户#N」等）都会作为未登记问题直接失败。
"""
from __future__ import annotations

# 当前无未修复基线；保留结构供后续新增（同样需登记原因与有效期）。
KNOWN_ISSUES: dict[str, dict] = {}

# 已修复并验证的历史基线（保留供追溯；不参与匹配，不掩盖回归）
RESOLVED_ISSUES = {
    'E2E-KNOWN-001': {'status': 'verified_fixed', 'fix_ref': 'b344a7a7c', 'title': '嵌套/重复 <main> → 唯一 <main id="content">'},
    'E2E-KNOWN-002': {'status': 'verified_fixed', 'fix_ref': 'b344a7a7c', 'title': 'Toggle Sidebar → 切换侧边栏'},
    'E2E-KNOWN-003': {'status': 'verified_fixed', 'fix_ref': 'b344a7a7c', 'title': 'Dialog/Sheet Close → 关闭'},
    'E2E-KNOWN-004': {'status': 'verified_fixed', 'fix_ref': 'b344a7a7c', 'title': '缺失创建人「用户#N」→「未知用户」'},
    'E2E-KNOWN-005': {'status': 'verified_fixed', 'fix_ref': 'b344a7a7c', 'title': '浅色状态/类型徽章对比度 ≥4.5:1'},
    'E2E-KNOWN-006': {'status': 'verified_fixed', 'fix_ref': 'b344a7a7c', 'title': '深色主色文字对比度 ≥4.5:1'},
    'E2E-KNOWN-007': {'status': 'verified_fixed', 'fix_ref': 'b344a7a7c', 'title': '用例标签徽章对比度 ≥4.5:1'},
    'E2E-KNOWN-008': {
        'status': 'verified_fixed',
        'fix_ref': '3c1a41252',
        'title': 'Sonner toast 关闭按钮 aria-label「Close toast」→「关闭提示」/ 容器「通知」',
        'verified_by': 'test_p2_fixes_regression.py::test_toast_close_button_chinese_a11y_label',
    },
}


def classify_known(finding) -> str | None:
    """当前无未修复基线：始终返回 None，所有 P0-P2 均按未登记问题处理。"""
    return None
