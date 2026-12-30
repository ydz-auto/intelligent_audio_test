# -*- coding: utf-8 -*-
"""P2 修复正向回归（b344a7a7c / fix-e2e-p2-frontend@b65bc6dee）。

覆盖 8 项已修复 P2 基线转正：
- 唯一 <main id="content">（原嵌套/重复 main）；
- 侧栏「切换侧边栏」/ 弹窗「关闭」中文可访问名称（原 Toggle Sidebar / Close）；
- 缺失创建人显示「未知用户」且不出现「用户#N」（首访 404 后缓存）；
- 浅色/深色核心页对比度 >= 4.5:1（CONTRAST_AUDIT_JS 无命中）；
- Sonner toast 关闭按钮「关闭提示」/ 容器「通知 alt+T」（原 Close toast，3c1a41252）。
"""
from __future__ import annotations

import base64
import copy
import json

import pytest

from support.guardrails import CONTRAST_AUDIT_JS
from support.ui import (
    goto_page, wait_body_contains, wait_dialog_open, wait_dialogs_closed,
    wait_page_ready, wait_toast, goto_url,
)


def test_unique_main_and_chinese_chrome_labels(desktop_light):
    """唯一 main#content；侧栏/弹窗中文可访问名称，不再出现英文旧文案。"""
    s = desktop_light
    page, guard = s['page'], s['guard']
    settings = s['settings']

    goto_page(page, settings, '/dashboard', must_text='工作台')
    page.wait_for_selector('main', timeout=15000)
    mains = page.locator('main')
    assert mains.count() == 1, f'认证页应有且仅有 1 个 main，实际 {mains.count()}'
    assert mains.first.get_attribute('id') == 'content', '唯一 main 缺少 id="content"'

    body = page.locator('body').inner_text()
    assert 'Toggle Sidebar' not in body, '页面仍出现旧英文 Toggle Sidebar'
    assert page.get_by_role('button', name='切换侧边栏').count() >= 1, \
        '缺少中文可访问名称「切换侧边栏」的侧栏触发按钮'
    guard.audit(label='p2:唯一main与中文侧栏')

    page.get_by_role('button', name='打开主题设置').click()
    dlg = wait_dialog_open(page)
    txt = dlg.inner_text()
    assert '关闭' in txt and 'Close' not in txt, f'弹窗关闭文案未中文化: {txt[:120]}'
    assert dlg.get_by_role('button', name='关闭').count() >= 1, '弹窗关闭按钮可访问名称应为「关闭」'
    guard.audit_dialogs(label='p2:弹窗关闭中文')
    page.keyboard.press('Escape')
    wait_dialogs_closed(page)
    guard.audit(label='p2:弹窗关闭后')
    guard.assert_clean()


@pytest.mark.parametrize('theme', ['light', 'dark'])
def test_p2_contrast_core_pages(session_builder, settings, task_factory,
                                case_factory, theme):
    """浅/深色核心页（任务列表 + 用例卡片）无 WCAG AA 对比度失败。"""
    task_factory(f'contrast_{theme}')
    rec = case_factory(f'contrast_{theme}')
    sess = session_builder(viewport='desktop', theme=theme, authenticated=True)
    page, guard = sess['page'], sess['guard']

    goto_page(page, settings, '/tasks/daily', must_text='任务管理',
              api_pattern=r'/api/v1/tasks\?')
    page.wait_for_selector('table tbody tr', timeout=25000)
    page.wait_for_timeout(700)
    low = page.evaluate(CONTRAST_AUDIT_JS) or []
    assert not low, f'{theme} 任务列表存在低对比文本: {low[:5]}'
    guard.audit(label=f'p2:contrast:{theme}:tasks')

    goto_page(page, settings, '/testcases/by-group', must_text='用例管理',
              api_pattern=r'/api/v1/groups\?')
    wait_body_contains(page, rec['group']['name'], timeout=25000)
    page.get_by_text(rec['group']['name'], exact=True).first.click()
    page.wait_for_function(
        "n => (document.body.innerText || '').includes(n)",
        arg=rec['case']['name'], timeout=25000)
    page.wait_for_timeout(600)
    low = page.evaluate(CONTRAST_AUDIT_JS) or []
    assert not low, f'{theme} 用例卡片存在低对比文本: {low[:5]}'
    guard.audit(label=f'p2:contrast:{theme}:cases')
    guard.assert_clean()


def test_unknown_user_display_not_raw_user_id(desktop_light, task_factory, api):
    """缺失创建人（不存在 id=9999）：首访 404 后显示「未知用户」，页面不外露「用户#N」。

    隔离栈没有历史缺失用户数据：用 CDP 只替换任务列表响应的 created_by_user_id
    为不存在的 9999（DTO/组件/真实 /auth/users/9999 404 链路全部走真实实现）。
    """
    s = desktop_light
    page, guard = s['page'], s['guard']
    settings = s['settings']
    task = task_factory('ghostuser')
    raw = api.request('GET', f'/tasks?page=1&per_page=10&search={task["name"]}')
    items = [i for i in ((raw.get('data') or {}).get('items') or [])
             if i.get('name') == task['name']]
    assert items, '未查到自建任务用于未知用户回归'
    item = copy.deepcopy(items[0])
    item['created_by_user_id'] = 9999
    item['updated_by_user_id'] = 9999
    for k in ('created_by_name', 'creator_name', 'creatorName', 'updated_by_name'):
        if k in item:
            item[k] = None
    payload = copy.deepcopy(raw)
    payload['data']['items'] = [item]
    payload['data']['total'] = 1
    payload['data']['page'] = 1
    payload['data']['pages'] = 1
    body_b64 = base64.b64encode(json.dumps(payload, ensure_ascii=False).encode('utf-8')).decode('ascii')

    cdp = s['ctx'].new_cdp_session(page)
    cdp.send('Fetch.enable', {
        'patterns': [{'urlPattern': '*api/v1/tasks?page=*', 'requestStage': 'Request'}],
    })

    def _on_paused(event):
        try:
            cdp.send('Fetch.fulfillRequest', {
                'requestId': event['requestId'],
                'responseCode': 200,
                'responseHeaders': [{'name': 'Content-Type', 'value': 'application/json'}],
                'body': body_b64,
            })
        except Exception:
            pass

    cdp.on('Fetch.requestPaused', _on_paused)

    ghost_requests = []

    def _on_resp(resp):
        if '/api/v1/auth/users/9999' in resp.url:
            ghost_requests.append(resp.status)

    page.on('response', _on_resp)

    goto_url(page, settings.base_url + '/tasks/daily', timeout=20000)
    wait_page_ready(page, '任务管理')
    wait_body_contains(page, task['name'], timeout=25000)
    page.wait_for_timeout(800)

    row_text = page.locator('table tbody tr').filter(has_text=task['name']).first.inner_text()
    assert '未知用户' in page.locator('body').inner_text(), '缺失创建人未显示「未知用户」'
    assert '用户#' not in row_text, f'行内仍外露「用户#N」: {row_text[:160]}'
    # 首访 404 一次后由 React Query 缓存（5 分钟），同页不重复请求
    assert ghost_requests and ghost_requests[0] == 404, f'未观察到 /auth/users/9999 404: {ghost_requests}'
    assert len(ghost_requests) == 1, f'/auth/users/9999 重复请求（未缓存）: {ghost_requests}'
    guard.audit(label='p2:未知用户')
    guard.assert_clean()


def test_toast_close_button_chinese_a11y_label(fresh_desktop):
    """Sonner toast 无障碍文案中文化（E2E-KNOWN-008 / 3c1a41252）。

    触发登录失败 toast，断言关闭按钮可访问名称为「关闭提示」且可见可用，
    页面不出现英文 `Close toast`；容器 aria-label 为 Sonner 固定格式「通知 alt+T」，
    仅要求含中文「通知」且不含英文 Notifications/Close toast。
    """
    s = fresh_desktop
    page, guard = s['page'], s['guard']
    settings = s['settings']
    guard.allow_http(r'/api/v1/auth/login$', 401)
    goto_url(page, settings.base_url + '/login', wait_selector='#username')
    page.wait_for_selector('#username', timeout=20000)
    page.fill('#username', settings.username)
    page.fill('#password', 'NotARealPassword!qa_e2e_toast')
    page.click("button[type='submit']")
    wait_toast(page, '登录失败', timeout=15000)

    close_btn = page.get_by_role('button', name='关闭提示')
    assert close_btn.count() >= 1, 'toast 关闭按钮缺少中文可访问名称「关闭提示」'
    assert close_btn.first.is_visible() and close_btn.first.is_enabled(), \
        'toast 关闭按钮不可见或不可用'
    body = page.locator('body').inner_text()
    assert 'Close toast' not in body, 'toast 仍出现旧英文 Close toast'
    labels = page.eval_on_selector_all(
        '[aria-label]', "els => els.map(e => e.getAttribute('aria-label') || '')")
    assert not any(('Close toast' in l) or l.strip() == 'Notifications' for l in labels), \
        f'toast 无障碍标签仍含英文: {labels[:20]}'
    assert any('通知' in l for l in labels), \
        '未找到中文 toast 容器 aria-label（Sonner 固定格式「通知 alt+T」）'
    guard.audit(label='p2:toast中文无障碍')
    guard.assert_clean()
