# -*- coding: utf-8 -*-
"""缺陷基线登记。

2026-12-30 更新（验证基线：本地 HEAD b344a7a7c，隔离栈 qa-e2e-iso + 重建前端）：
`ydz-auto/fix-e2e-p2-frontend@b65bc6dee` 已合入，原 7 项 P2 基线在隔离栈重跑中
全部不再命中：
- E2E-KNOWN-001 唯一 <main id="content">（原嵌套/重复 main）—— 已修复并验证；
- E2E-KNOWN-002 侧栏「切换侧边栏」（原英文 Toggle Sidebar）—— 已修复并验证；
- E2E-KNOWN-003 Dialog/Sheet「关闭」（原英文 Close）—— 已修复并验证；
  仅剩 Sonner Toast 关闭按钮 aria-label 仍为英文 `Close toast`，拆为未修复基线
  E2E-KNOWN-008（见下）；
- E2E-KNOWN-004 缺失创建人 →「未知用户」（不再显示「用户#N」）—— 前端逻辑
  已修复并验证（404 归约为空名 + 未知用户占位）；
- E2E-KNOWN-005 浅色状态/类型徽章对比度 ≥4.5:1 —— 已修复并验证；
- E2E-KNOWN-006 深色主色文字对比度 —— 已修复并验证；
- E2E-KNOWN-007 用例标签回退色对比度 —— 已修复并验证。

已修复项已从基线匹配中**移除**：若回归重现（嵌套 main、英文 Toggle Sidebar/Close、
对比度 < 4.5:1、外露「用户#N」），护栏将作为未登记 P2 直接失败；正向断言见
test_p2_fixes_regression.py。

当前仅保留已确认未修复的基线：
- E2E-KNOWN-008（P2）：Sonner toast 关闭钮 aria-label 仍为英文 `Close toast`
  （frontend-react/src/components/ui/sonner.tsx 启用 closeButton 后未覆盖
  sonner 默认 aria-label；本轮 P2 修复只覆盖 Dialog/Sheet 的「关闭」）。
"""
from __future__ import annotations

KNOWN_ISSUES = {
    'E2E-KNOWN-008': {
        'severity': 'P2',
        'status': 'open',
        'title': 'Sonner Toast 关闭按钮 aria-label 仍为英文 "Close toast"',
        'phenomenon': (
            '登录失败 toast、表单校验 toast 等可见通知右侧关闭按钮的可访问名称为英文 '
            '"Close toast"（Sonner 默认文案），全中文界面的屏幕阅读器会读出英文；'
            'Dialog/Sheet 的关闭按钮已在 b344a7a7c 中文化为「关闭」。'
        ),
        'repro': (
            '登录页输入错误口令触发 toast（或任一校验 toast），'
            '检查 [data-sonner-toast] 内关闭按钮的 aria-label 为 "Close toast"。'
        ),
        'root_cause': (
            'frontend-react/src/components/ui/sonner.tsx 启用 closeButton 但未传入'
            '中文 aria-label / 自定义关闭按钮；文案来自 sonner 默认实现。'
            '修复建议：自定义 closeButton 或覆盖 aria-label 为「关闭通知」。'
        ),
    },
}

# 已修复并验证的历史基线（保留供追溯；不参与匹配，不掩盖回归）
RESOLVED_ISSUES = {
    'E2E-KNOWN-001': {'status': 'verified_fixed', 'fix_ref': 'b344a7a7c', 'title': '嵌套/重复 <main> → 唯一 <main id="content">'},
    'E2E-KNOWN-002': {'status': 'verified_fixed', 'fix_ref': 'b344a7a7c', 'title': 'Toggle Sidebar → 切换侧边栏'},
    'E2E-KNOWN-003': {'status': 'verified_fixed_partial', 'fix_ref': 'b344a7a7c', 'title': 'Dialog/Sheet Close → 关闭（Toast 另见 E2E-KNOWN-008）'},
    'E2E-KNOWN-004': {'status': 'verified_fixed', 'fix_ref': 'b344a7a7c', 'title': '缺失创建人「用户#N」→「未知用户」'},
    'E2E-KNOWN-005': {'status': 'verified_fixed', 'fix_ref': 'b344a7a7c', 'title': '浅色状态/类型徽章对比度 ≥4.5:1'},
    'E2E-KNOWN-006': {'status': 'verified_fixed', 'fix_ref': 'b344a7a7c', 'title': '深色主色文字对比度 ≥4.5:1'},
    'E2E-KNOWN-007': {'status': 'verified_fixed', 'fix_ref': 'b344a7a7c', 'title': '用例标签徽章对比度 ≥4.5:1'},
}


def classify_known(finding) -> str | None:
    """返回命中的未修复基线编号；未命中返回 None（未登记 P2 将直接失败）。"""
    kind = finding.kind
    text = f'{finding.message} {finding.detail}'
    if kind == 'untranslated' and 'Close toast' in text:
        return 'E2E-KNOWN-008'
    return None
