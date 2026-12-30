# -*- coding: utf-8 -*-
"""报告域 E2E：报告中心（搜索/筛选/空态/详情）、展示页与报告详情弹窗（导出/分享）。

隔离栈全新库没有业务报告：报告中心/展示页在 0 数据时校验空态与筛选骨架；
若库中存在报告（如共享测试库或预置数据），自动走完整详情/导出/分享弹窗链路。
"""
from __future__ import annotations

import re

from support.ui import (
    wait_url_matches,
    goto_page, wait_body_contains, wait_dialog_open, wait_dialogs_closed,
    wait_page_ready,
)

ROW = 'table tbody tr'


def _total_from_text(text: str):
    m = re.search(r'共\s*(\d+)\s*个(?:已发布)?报告', text)
    return int(m.group(1)) if m else None


def test_report_center_search_filter_empty_state_and_detail(desktop_light):
    """报告中心：列表/空态、关键字搜索、已发布筛选；有数据时进入详情。"""
    s = desktop_light
    page, guard = s['page'], s['guard']
    settings = s['settings']

    goto_page(page, settings, '/report-center', must_text='报告中心',
              api_pattern=r'/api/v1/reports\?')
    page.wait_for_function(
        "() => /共\\s*\\d+\\s*个/.test(document.body.innerText || '')",
        timeout=25000)
    page.wait_for_timeout(500)
    main = page.locator('main').last
    total = _total_from_text(main.inner_text())
    assert total is not None, '报告中心未展示报告计数'
    assert page.get_by_role('button', name='生成报告').count() >= 1
    guard.audit(label='reports:报告中心列表')

    # 关键字无命中 → 空态引导，不白屏（有无既有数据均成立）
    search = page.get_by_placeholder('搜索报告名称或描述...')
    search.fill('qa_e2e_nonexistent_report_zzz')
    search.press('Enter')
    page.wait_for_function(
        "() => (document.body.innerText || '').includes('未找到匹配报告')",
        timeout=15000)
    body = main.inner_text()
    assert '清除全部筛选' in body
    guard.audit(label='reports:报告中心空态')

    # 清空搜索恢复
    search.fill('')
    search.press('Enter')
    page.wait_for_timeout(1200)
    if total > 0:
        page.wait_for_function(
            "() => !(document.body.innerText || '').includes('未找到匹配报告')",
            timeout=15000)
        page.wait_for_selector(ROW, timeout=15000)
        page.wait_for_timeout(400)

    # 已发布筛选
    page.get_by_role('button', name='已发布', exact=True).first.click()
    page.wait_for_timeout(1200)
    if total > 0:
        rows = page.locator(ROW)
        assert rows.count() > 0, '已发布筛选后无报告'
        for i in range(min(rows.count(), 5)):
            assert '已发布' in rows.nth(i).inner_text()
        guard.audit(label='reports:报告中心已发布筛选')
        # 行点击进入报告详情
        rows.first.click()
        wait_url_matches(page, r'/report/\d+')
        wait_page_ready(page, '总览')
        wait_body_contains(page, '用例总数', timeout=15000)
        page.wait_for_timeout(600)
        guard.audit(label='reports:报告详情(management)')
    else:
        # 全新隔离库：0 报告 → 已发布筛选仍为空态，页面不崩、无 5xx
        body = main.inner_text()
        assert ('共 0 个报告' in body) or ('未找到匹配报告' in body)
        assert page.locator(ROW).count() == 0
        guard.audit(label='reports:报告中心已发布筛选(空态)')
    guard.assert_clean()


def test_reports_showcase_and_report_view_export_share_dialogs(desktop_light):
    """报告展示页筛选 → 详情与导出/分享弹窗；全新库 0 报告时校验空态骨架。"""
    s = desktop_light
    page, guard = s['page'], s['guard']
    settings = s['settings']

    goto_page(page, settings, '/reports', must_text='已发布报告')
    page.wait_for_function(
        "() => /共\\s*\\d+\\s*个/.test(document.body.innerText || '')",
        timeout=25000)
    body = page.locator('main').last.inner_text()
    total = _total_from_text(body)
    assert total is not None, '报告展示页未展示已发布报告计数'
    guard.audit(label='reports:展示页')

    # 类型筛选：任务报告
    page.get_by_role('button', name='任务报告', exact=True).first.click()
    page.wait_for_timeout(1000)
    guard.audit(label='reports:展示页任务报告筛选')

    view_btns = page.get_by_role('button', name='查看', exact=True)
    if total > 0 and view_btns.count() > 0:
        view_btns.first.click()
        wait_url_matches(page, r'/report/')
        wait_page_ready(page, '总览')
        wait_body_contains(page, '用例总数', timeout=15000)
        page.wait_for_timeout(800)
        body = page.locator('body').inner_text()
        assert '导出' in body and '分享' in body
        guard.audit(label='reports:报告详情(showcase)')

        # 导出弹窗：打开 → Escape 关闭（不实际执行导出）
        page.get_by_role('button', name='导出', exact=True).first.click()
        dlg = wait_dialog_open(page)
        assert '导出报告' in dlg.inner_text()
        guard.audit_dialogs(label='reports:导出弹窗')
        page.keyboard.press('Escape')
        wait_dialogs_closed(page)
        guard.audit(label='reports:导出弹窗关闭后')

        # 分享弹窗：打开 → Escape 关闭（不生成链接）
        page.get_by_role('button', name='分享', exact=True).first.click()
        dlg = wait_dialog_open(page)
        assert '分享报告' in dlg.inner_text()
        guard.audit_dialogs(label='reports:分享弹窗')
        page.keyboard.press('Escape')
        wait_dialogs_closed(page)
        guard.audit(label='reports:分享弹窗关闭后')
    else:
        # 全新隔离库无已发布报告：筛选后应保持空态且筛选骨架可用
        assert total == 0, f'展示页计数为 {total} 但无「查看」按钮'
        page.wait_for_timeout(600)
        body = page.locator('main').last.inner_text()
        assert ('共 0 个' in body) or ('没有' in body) or ('暂无' in body)
        assert view_btns.count() == 0
        print('[E2E][note] 全新隔离库无已发布报告：跳过详情/导出/分享弹窗（有数据时自动覆盖）')
        guard.audit(label='reports:展示页空态')
    guard.assert_clean()
