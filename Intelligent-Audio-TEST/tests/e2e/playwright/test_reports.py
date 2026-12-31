# -*- coding: utf-8 -*-
"""报告域 E2E（隔离全新库空态口径）。

隔离测试栈的库由 `db_bootstrap` 全新引导，不含业务报告（报告依赖任务执行结果
落库）。按评审口径拆为空态用例：校验报告中心/展示页的 0 数据计数、搜索空态、
筛选骨架与无 5xx；报告详情/导出/分享弹窗在 `coverage-manifest.json` 中明确标注
`empty_state_only` / `uncovered`，不再以条件分支伪装已覆盖。
"""
from __future__ import annotations

import re

from support.ui import (
    STATS_BADGE_COUNT, STATS_BADGE_SELECTOR, STATS_ROW_SELECTOR,
    goto_page, stats_badge_locator, wait_page_ready, wait_stats_badges_ready,
)

ROW = 'table tbody tr'


def _wait_report_count(page):
    page.wait_for_function(
        "() => /共\\s*\\d+\\s*个/.test(document.body.innerText || '')",
        timeout=25000)


def test_report_center_empty_state_search_and_filter(desktop_light):
    """报告中心（隔离全新库 0 报告）：空态计数、搜索空态、统计徽章 data-slot 已发布筛选骨架。"""
    s = desktop_light
    page, guard = s['page'], s['guard']
    settings = s['settings']

    goto_page(page, settings, '/report-center', must_text='报告中心',
              api_pattern=r'/api/v1/reports\?')
    _wait_report_count(page)
    page.wait_for_timeout(500)
    # 统计徽章行按 data-slot 稳定定位（不裸用 button[aria-pressed] 误命中 hero/toolbar）；
    # 加载骨架态只有根节点、无徽章按钮，等四枚徽章渲染完成后再断言/点击。
    wait_stats_badges_ready(page)
    assert page.locator(STATS_ROW_SELECTOR).count() == 1, '报告中心应有唯一统计徽章行'
    badges = page.locator(STATS_BADGE_SELECTOR)
    assert badges.count() == STATS_BADGE_COUNT, \
        f'统计徽章行应渲染 {STATS_BADGE_COUNT} 枚 data-slot 徽章，实际 {badges.count()}'
    assert badges.first.get_attribute('aria-pressed') in ('true', 'false')
    main = page.locator('main').last
    body = main.inner_text()
    assert re.search(r'共\s*0\s*个报告', body), \
        f'隔离全新库预期 0 报告，实际文本: {body[:200]}'
    assert page.get_by_role('button', name='生成报告').count() >= 1
    assert page.locator(ROW).count() == 0
    guard.audit(label='reports:报告中心空态')

    # 关键字无命中 → 空态引导，不白屏
    search = page.get_by_placeholder('搜索报告名称或描述...')
    search.fill('qa_e2e_nonexistent_report_zzz')
    search.press('Enter')
    page.wait_for_function(
        "() => (document.body.innerText || '').includes('未找到匹配报告')",
        timeout=15000)
    body = main.inner_text()
    assert '清除全部筛选' in body
    guard.audit(label='reports:报告中心搜索空态')

    # 清空搜索恢复 0 报告空态
    search.fill('')
    search.press('Enter')
    page.wait_for_timeout(1200)
    body = main.inner_text()
    assert ('共 0 个报告' in body) or ('未找到匹配报告' in body)
    assert page.locator(ROW).count() == 0

    # 已发布筛选：点击统计徽章行 data-slot 徽章（保留 aria-pressed 选中态断言）；
    # 仍为空态，页面不崩、无 5xx
    published_badge = stats_badge_locator(page, '已发布')
    published_badge.click()
    page.wait_for_function(
        """sel => {
          const el = Array.from(document.querySelectorAll(sel))
            .find(b => (b.innerText || '').includes('已发布'));
          return !!el && el.getAttribute('aria-pressed') === 'true';
        }""",
        arg=STATS_BADGE_SELECTOR, timeout=10000)
    page.wait_for_timeout(1200)
    body = main.inner_text()
    assert ('共 0 个报告' in body) or ('未找到匹配报告' in body)
    assert page.locator(ROW).count() == 0
    guard.audit(label='reports:报告中心已发布筛选空态')
    guard.assert_clean()


def test_reports_showcase_empty_state_and_type_filter(desktop_light):
    """报告展示页（隔离全新库 0 已发布报告）：0 计数、类型筛选骨架、无「查看」行。"""
    s = desktop_light
    page, guard = s['page'], s['guard']
    settings = s['settings']

    goto_page(page, settings, '/reports', must_text='已发布报告')
    _wait_report_count(page)
    body = page.locator('main').last.inner_text()
    m = re.search(r'共\s*(\d+)\s*个(?:已发布)?报告', body)
    total = int(m.group(1)) if m else None
    assert total == 0, f'隔离全新库展示页预期 0 已发布报告，实际 {total}'
    assert page.get_by_role('button', name='查看', exact=True).count() == 0
    guard.audit(label='reports:展示页空态')

    # 类型筛选：任务报告（空态下筛选骨架仍可用）
    page.get_by_role('button', name='任务报告', exact=True).first.click()
    page.wait_for_timeout(1000)
    body = page.locator('main').last.inner_text()
    assert ('共 0 个' in body) or ('没有' in body) or ('暂无' in body) or ('未找到' in body)
    assert page.get_by_role('button', name='查看', exact=True).count() == 0
    guard.audit(label='reports:展示页任务报告筛选空态')
    guard.assert_clean()
