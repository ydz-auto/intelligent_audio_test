# -*- coding: utf-8 -*-
"""算法配置域 E2E：列表/搜索/参数策略弹窗；新建抽屉校验与脏态离开守卫。"""
from __future__ import annotations

from support.ui import (
    goto_page, wait_body_contains, wait_dialog_open, wait_dialogs_closed,
)


def test_algorithm_list_search_and_policy_dialog(desktop_light):
    """算法配置：列表渲染、300ms 防抖搜索、空结果、参数策略弹窗。"""
    s = desktop_light
    page, guard = s['page'], s['guard']
    settings = s['settings']

    goto_page(page, settings, '/AlgorithmConfig', must_text='算法配置',
              api_pattern=r'/api/v1/algorithm/definitions')
    wait_body_contains(page, '小艺语音大模型')
    body = page.locator('main').last.inner_text()
    assert 'voice_llm' in body
    guard.audit(label='algo:列表')

    search = page.get_by_placeholder('搜索算法类型或名称')
    search.fill('小艺')
    page.wait_for_timeout(700)
    assert page.get_by_text('小艺语音大模型', exact=True).count() > 0
    guard.audit(label='algo:搜索命中')

    search.fill('qa_e2e_no_such_algorithm_zzz')
    page.wait_for_timeout(800)
    body = page.locator('main').last.inner_text()
    assert '小艺语音大模型' not in body
    assert '共 0 个算法' in body or '暂无' in body or '没有' in body
    guard.audit(label='algo:搜索空结果')

    search.fill('')
    page.wait_for_timeout(800)
    wait_body_contains(page, '小艺语音大模型')

    page.get_by_role('button', name='参数策略').click()
    dlg = wait_dialog_open(page)
    assert '参数策略' in dlg.inner_text()
    assert '新建API策略' in dlg.inner_text() and '新建设备策略' in dlg.inner_text()
    page.wait_for_function(
        "() => (document.body.innerText || '').includes('default')",
        timeout=25000)
    assert 'default' in dlg.inner_text()
    guard.audit_dialogs(label='algo:参数策略弹窗')
    page.keyboard.press('Escape')
    wait_dialogs_closed(page)
    guard.audit(label='algo:参数策略关闭后')
    guard.assert_clean()


def test_algorithm_create_dialog_validation_and_dirty_guard(desktop_light):
    """新建算法抽屉：必填禁用保存、脏态 Escape 离开守卫（留在当前页/离开并丢弃）。"""
    s = desktop_light
    page, guard = s['page'], s['guard']
    settings = s['settings']

    goto_page(page, settings, '/AlgorithmConfig', must_text='算法配置',
              api_pattern=r'/api/v1/algorithm/definitions')
    page.get_by_role('button', name='新建算法').click()
    dlg = wait_dialog_open(page)
    assert '新建算法' in dlg.inner_text()

    publish = dlg.get_by_role('button', name='发布', exact=True)
    draft = dlg.get_by_role('button', name='保存草稿', exact=True)
    assert publish.is_disabled(), '必填为空时发布应禁用'
    assert draft.is_disabled(), '必填为空时保存草稿应禁用'

    dlg.locator('#algo-type').fill('qa_e2e_type')
    dlg.locator('#algo-name').fill('qa_e2e_name')
    page.wait_for_timeout(300)
    assert not publish.is_disabled(), '填写算法代码与显示名称后发布应可用'
    guard.audit(label='algo:新建抽屉填写后')

    # Escape 触发脏态离开守卫：先留在当前页，再确认离开并丢弃
    page.keyboard.press('Escape')
    page.wait_for_selector('[role=alertdialog]:visible', timeout=8000)
    alert = page.locator('[role=alertdialog]:visible').first
    assert '有未保存的更改' in alert.inner_text()
    guard.audit_dialogs(label='algo:脏态离开确认')
    alert.get_by_role('button', name='留在当前页').click()
    page.wait_for_function(
        "() => document.querySelectorAll('[role=alertdialog]').length === 0", timeout=8000)
    assert '新建算法' in dlg.inner_text(), '选择留在当前页后原抽屉应保留'

    page.keyboard.press('Escape')
    page.wait_for_selector('[role=alertdialog]:visible', timeout=8000)
    alert = page.locator('[role=alertdialog]:visible').first
    alert.get_by_role('button', name='离开并丢弃').click()
    wait_dialogs_closed(page)

    # 未保存 → 列表中不应出现该测试算法
    page.wait_for_timeout(500)
    assert 'qa_e2e_type' not in page.locator('main').last.inner_text()
    guard.audit(label='algo:离开后列表')
    guard.assert_clean()
