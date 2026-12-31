# -*- coding: utf-8 -*-
"""认证域 E2E：登录页基线、错误凭据、登录持久化、登出与路由守卫。"""
from __future__ import annotations

import pytest

from support.ui import (
    wait_url_matches,
    goto_page, goto_url, login_ui, visible_dialogs, wait_dialog_open,
    wait_dialogs_closed, wait_page_ready, wait_toast,
)


def test_login_page_baseline_and_empty_validation(fresh_desktop):
    """登录页首屏渲染 + 表单必填校验（不发起登录请求）。"""
    s = fresh_desktop
    page, guard = s['page'], s['guard']
    goto_url(page, s['settings'].base_url + '/login', wait_selector='#username')
    wait_page_ready(page)
    guard.audit(label='login:首屏')

    assert page.locator('#username').is_visible()
    assert page.locator('#password').is_visible()
    assert page.get_by_role('button', name='登 录').is_visible()

    # 空表单提交 → 字段级校验，不发生跳转
    page.click("button[type='submit']")
    page.wait_for_function(
        "() => (document.body.innerText || '').includes('请输入账号或邮箱')")
    body = page.locator('body').inner_text()
    assert '请输入账号或邮箱' in body
    assert '请输入密码' in body
    assert '/login' in page.url
    guard.audit(label='login:空表单校验')
    guard.assert_clean()


def test_login_invalid_password_shows_generic_error(fresh_desktop):
    """错误口令：通用错误提示、停留在登录页、不落 token（负向用例）。"""
    s = fresh_desktop
    page, guard = s['page'], s['guard']
    # 负向用例预期 POST /auth/login 返回 401
    guard.allow_http(r'/api/v1/auth/login$', 401)
    goto_url(page, s['settings'].base_url + '/login', wait_selector='#username')
    wait_page_ready(page)

    wrong_password = 'NotARealPassword!qa_e2e'
    page.fill('#username', s['settings'].username)
    page.fill('#password', wrong_password)
    page.click("button[type='submit']")

    toast = wait_toast(page, '登录失败', timeout=12000)
    assert any('账号或密码错误' in t or '用户名或密码错误' in t for t in toast), toast
    assert '/login' in page.url
    assert page.evaluate("localStorage.getItem('iatp:auth:token:v1')") is None
    # 不可回显用户输入的口令
    assert wrong_password not in page.locator('body').inner_text()
    guard.audit(label='login:错误口令')
    guard.assert_clean()


def test_login_success_redirects_and_persists_session(fresh_desktop):
    """真实表单登录成功 → /dashboard；刷新后会话保持。"""
    s = fresh_desktop
    page, guard = s['page'], s['guard']
    login_ui(page, s['settings'])
    wait_page_ready(page, '工作台')
    assert '/dashboard' in page.url
    token_present = page.evaluate("!!localStorage.getItem('iatp:auth:token:v1')")
    assert token_present is True
    guard.audit(label='dashboard:登录后')

    page.reload(wait_until='domcontentloaded', timeout=20000)
    wait_page_ready(page, '工作台')
    assert '/dashboard' in page.url
    assert page.locator('#username').count() == 0
    guard.audit(label='dashboard:刷新后会话保持')
    guard.assert_clean()


def test_logout_clears_session_and_guards_protected_route(fresh_desktop):
    """登出确认弹窗（取消/确认）→ 返回 /login、清 token、受保护路由弹回登录。

    使用独立 fresh 上下文重新登录一份会话再登出：SEC-01 后 /auth/logout 会吊销
    当前 Bearer JWT，不得复用 session 级共享 auth_session token（否则后续用例 401）。
    """
    s = fresh_desktop
    page, guard = s['page'], s['guard']
    settings = s['settings']
    # 独立登录（本上下文自建 token，不污染共享 auth_session 登录态）
    login_ui(page, settings)
    wait_page_ready(page, '工作台')
    assert '/dashboard' in page.url
    goto_page(page, settings, '/dashboard', must_text='工作台')

    # 打开用户菜单 → 登出 → 取消，会话仍在
    page.get_by_role('button', name='用户菜单').click()
    page.get_by_role('menuitem', name='登出').click()
    dlg = wait_dialog_open(page)
    assert '确认登出？' in dlg.inner_text()
    dlg.get_by_role('button', name='取消').click()
    wait_dialogs_closed(page)
    assert page.evaluate("!!localStorage.getItem('iatp:auth:token:v1')") is True

    # 再次登出并确认
    page.get_by_role('button', name='用户菜单').click()
    page.get_by_role('menuitem', name='登出').click()
    dlg = wait_dialog_open(page)
    dlg.get_by_role('button', name='登出').click()
    wait_url_matches(page, r'/login')
    wait_page_ready(page)
    assert page.evaluate("localStorage.getItem('iatp:auth:token:v1')") is None
    guard.audit(label='login:登出后')

    # 未登录访问受保护路由 → 重定向回登录并携带 redirect
    goto_url(page, settings.base_url + '/tasks/daily', timeout=15000)
    wait_url_matches(page, r'/login')
    assert 'redirect=' in page.url
    page.wait_for_selector('#username', timeout=20000)
    assert page.locator('#username').is_visible()
    guard.audit(label='login:未登录守卫')
    guard.assert_clean()
