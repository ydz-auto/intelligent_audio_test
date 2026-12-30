# -*- coding: utf-8 -*-
"""设置页脏表单契约 + 网络故障注入韧性（CDP 503）验证。"""
from __future__ import annotations

import base64
import json

from support.ui import (
    wait_url_matches,
    goto_page, wait_body_contains, wait_page_ready,
)


def test_system_settings_dirty_form_contract(desktop_light):
    """站点设置：干净态保存/重置禁用 → 修改后启用 → 重置恢复基线并回到禁用（不提交保存）。"""
    s = desktop_light
    page, guard = s['page'], s['guard']
    settings = s['settings']

    goto_page(page, settings, '/system-settings/site', must_text='站点信息')
    wait_body_contains(page, '站点名称', timeout=15000)
    page.wait_for_timeout(600)
    guard.audit(label='settings:初始态')

    save = page.get_by_role('button', name='保存更改')
    reset = page.get_by_role('button', name='重置')
    assert save.count() == 1 and reset.count() == 1
    assert save.is_disabled(), '干净态下保存更改应禁用'
    assert reset.is_disabled(), '干净态下重置应禁用'

    name_input = page.locator('#site-name')
    assert name_input.count() == 1
    original = name_input.input_value()
    name_input.fill(original + 'X')
    page.wait_for_timeout(300)
    assert not save.is_disabled(), '修改后保存更改应可用'
    assert not reset.is_disabled(), '修改后重置应可用'
    guard.audit(label='settings:脏态')

    reset.click()
    page.wait_for_timeout(500)
    assert name_input.input_value() == original, '重置后应恢复服务端基线值'
    assert save.is_disabled(), '重置后保存更改应重新禁用'
    assert reset.is_disabled(), '重置后重置应重新禁用'
    guard.audit(label='settings:重置后')
    guard.assert_clean()


def test_tasks_list_error_state_fault_injection_and_retry(desktop_light):
    """故障注入：CDP 仅让 /api/v1/tasks 列表（带查询参数）返回 503 → ErrorState + 重试。

    用 CDP Fetch.fulfillRequest 而非 Playwright page.route（后者在本 React 栈会卡死应用）。
    本用例预期 503 通过 guard.allow_http 显式登记，不作为生产缺陷。
    """
    s = desktop_light
    page, guard = s['page'], s['guard']
    settings = s['settings']

    goto_page(page, settings, '/dashboard', must_text='工作台')
    guard.allow_http(r'^/api/v1/tasks$', 503)

    cdp = s['ctx'].new_cdp_session(page)
    cdp.send('Fetch.enable', {
        'patterns': [{'urlPattern': '*api/v1/tasks?page=*', 'requestStage': 'Request'}],
    })

    def _on_paused(event):
        payload = json.dumps({'success': False, 'code': 503, 'message': 'E2E 故障注入'})
        body_b64 = base64.b64encode(payload.encode('utf-8')).decode('ascii')
        try:
            cdp.send('Fetch.fulfillRequest', {
                'requestId': event['requestId'],
                'responseCode': 503,
                'responseHeaders': [{'name': 'Content-Type', 'value': 'application/json'}],
                'body': body_b64,
            })
        except Exception:
            pass

    cdp.on('Fetch.requestPaused', _on_paused)

    page.locator('a[href="/tasks"]:visible').first.click()
    wait_url_matches(page, r'/tasks')
    wait_body_contains(page, '任务列表加载失败', timeout=15000)
    body = page.locator('main').last.inner_text()
    assert '请检查网络或后端服务后重试' in body
    assert page.get_by_role('button', name='重试').count() >= 1
    guard.audit(label='resilience:任务列表503错误态')

    # 关闭故障注入 → 重试恢复
    cdp.send('Fetch.disable')
    page.get_by_role('button', name='重试').first.click()
    wait_body_contains(page, '任务管理', timeout=10000)
    page.wait_for_function(
        "() => !(document.body.innerText || '').includes('任务列表加载失败')",
        timeout=20000)
    # 全新隔离库可 0 任务：行或空态均可，关键是错误态已消失
    page.wait_for_function(
        "() => document.querySelectorAll('table tbody tr').length > 0"
        " || (document.body.innerText || '').includes('共 0 条')",
        timeout=20000)
    page.wait_for_timeout(500)
    assert '任务列表加载失败' not in page.locator('main').last.inner_text()
    guard.audit(label='resilience:重试恢复后')
    guard.assert_clean()
