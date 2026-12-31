# -*- coding: utf-8 -*-
"""UI 交互助手：带重试的导航、真实表单登录、全局算法选择、弹窗工具。"""
from __future__ import annotations

import re
import time
from contextlib import contextmanager

from playwright.sync_api import TimeoutError as PWTimeoutError
from playwright.sync_api import expect


@contextmanager
def api_call(page, url_pattern: str, status=None, timeout: int = 25000):
    """等待指定 API 响应（URL 正则 + 可选状态码）包裹一次 UI 动作。"""
    rx = re.compile(url_pattern)

    def pred(resp):
        try:
            if not rx.search(resp.url):
                return False
            return status is None or resp.status == status
        except Exception:
            return False

    with page.expect_response(pred, timeout=timeout) as info:
        yield info


def _wait_dom(page, timeout: int = 15000):
    page.wait_for_load_state('domcontentloaded', timeout=timeout)


def goto_url(page, url: str, *, wait_selector: str | None = None,
             attempts: int = 4, timeout: int = 15000):
    """带重试的页面导航（15173 偶发首次导航挂起，重试可恢复）。"""
    last = None
    for i in range(attempts):
        try:
            page.goto(url, wait_until='domcontentloaded', timeout=timeout)
            if wait_selector:
                page.wait_for_selector(wait_selector, timeout=timeout)
            return
        except PWTimeoutError as exc:
            last = exc
            try:
                page.wait_for_timeout(400)
            except Exception:
                pass
    raise AssertionError(f'导航失败（重试 {attempts} 次）: {url}: {str(last)[:160]}')


def wait_page_ready(page, must_text: str | None = None, timeout: int = 30000):
    """等待应用壳渲染完成（无 route-pending、有可见正文），再等指定文案。"""
    page.wait_for_function(
        """() => {
          if (document.querySelector('[data-testid="route-pending"]')) return false;
          const main = document.querySelector('main');
          const txt = (main ? main.innerText : (document.body ? document.body.innerText : '')) || '';
          return txt.trim().length > 20;
        }""",
        timeout=timeout,
    )
    if must_text:
        page.wait_for_function(
            "t => (document.body.innerText || '').includes(t)", arg=must_text,
            timeout=timeout)


def goto_page(page, settings, path: str, *, must_text: str | None = None,
              api_pattern: str | None = None, api_status=200,
              wait_after: int = 400, timeout: int = 30000):
    """导航到站内路径并等待页面与关键数据就绪。

    本机 Docker 端口转发偶发对静态 chunk 返回 ERR_CONNECTION_RESET，导致首屏
    渲染失败；若等待就绪失败，清理该瞬时静态资源事件后重试整页导航（最多 3 次）。
    """
    url = settings.base_url + path
    last = None
    for attempt in range(3):
        try:
            if api_pattern:
                try:
                    with api_call(page, api_pattern, status=api_status, timeout=timeout):
                        goto_url(page, url, timeout=15000)
                except PWTimeoutError:
                    wait_page_ready(page, must_text, timeout=timeout)
                    raise AssertionError(f'未观察到预期接口响应 {api_pattern}（{path}）')
            else:
                goto_url(page, url, timeout=15000)
            wait_page_ready(page, must_text, timeout=timeout)
            if wait_after:
                page.wait_for_timeout(wait_after)
            return
        except Exception as exc:  # noqa: BLE001
            last = exc
            guard = getattr(page, '_e2e_guard', None)
            if guard is not None:
                guard.drop_transient_asset_errors()
            if attempt == 2:
                raise
            page.wait_for_timeout(600)
    raise last


def wait_url_matches(page, pattern: str, timeout: int = 25000):
    """等待 SPA 路由 URL 命中正则（避免 wait_for_url 默认等 load 事件在 SPA 卡住）。"""
    page.wait_for_function("p => new RegExp(p).test(location.href)", arg=pattern,
                           timeout=timeout)


def login_ui(page, settings, timeout: int = 25000):
    """真实表单登录（RSA 加密由前端完成）；失败信息不含密码。"""
    last = None
    for attempt in range(2):
        try:
            goto_url(page, settings.base_url + '/login', wait_selector='#username',
                     timeout=15000, attempts=3)
            page.fill('#username', settings.username)
            page.fill('#password', settings.password)
            page.click("button[type='submit']")
            page.wait_for_url(lambda u: '/login' not in u, timeout=timeout)
            return
        except Exception as exc:  # noqa: BLE001
            last = exc
            page.wait_for_timeout(500)
    raise AssertionError(f'UI 登录失败: {type(last).__name__}: {str(last)[:160]}')


def select_algorithm(page, name: str = '小艺语音大模型'):
    """通过顶栏全局算法切换器选择算法（多个变更/新建入口的前置条件）。"""
    btn = page.get_by_role('button', name='切换全局算法')
    expect(btn).to_be_visible(timeout=10000)
    btn.click()
    page.get_by_role('button', name=name, exact=True).click()
    page.wait_for_timeout(400)
    expect(btn).to_contain_text(name, timeout=5000)


def open_sidebar_link(page, href: str, link_name: str | None = None):
    """点击侧栏链接（移动端先展开侧栏；只认侧栏内链接，避免命中正文同名卡片链接）。"""
    in_view_js = """() => {
      const s = document.querySelector('[data-slot="sidebar"]');
      if (!s) return false;
      const r = s.getBoundingClientRect();
      return r.width > 50 && r.left >= -1 && r.right > 10;
    }"""
    if not page.evaluate(in_view_js):
        # b344a7a7c 起侧栏按钮文案为「切换侧边栏」（旧版 Toggle Sidebar 已修复）
        toggle = page.get_by_role('button', name=re.compile('切换侧边栏'))
        if toggle.count() == 0:
            toggle = page.locator('[data-slot="sidebar-trigger"]:visible')
        if toggle.count():
            toggle.first.click()
            page.wait_for_function(in_view_js, timeout=5000)
            page.wait_for_timeout(300)
    page.locator(f'[data-slot="sidebar"] a[href="{href}"]:visible').first.click()


def visible_dialogs(page):
    return page.locator('[role=dialog]:visible, [role=alertdialog]:visible')


def wait_dialog_open(page, timeout: int = 8000):
    sel = '[role=dialog]:visible, [role=alertdialog]:visible'
    page.wait_for_selector(sel, timeout=timeout)
    loc = page.locator(sel).first
    # 等弹层滑入/淡入动画稳定（连续两次包围盒一致），避免动画中途量到裁切假象
    last = None
    deadline = time.time() + 3.0
    while time.time() < deadline:
        try:
            box = loc.bounding_box()
        except Exception:
            box = None
        if box and last and all(abs(box[k] - last[k]) < 0.5
                                for k in ('x', 'y', 'width', 'height')):
            break
        last = box
        page.wait_for_timeout(120)
    return loc


def wait_dialogs_closed(page, timeout: int = 8000):
    page.wait_for_function(
        """() => document.querySelectorAll('[role=dialog], [role=alertdialog]').length === 0""",
        timeout=timeout)


def wait_toast(page, text: str | None = None, timeout: int = 8000):
    sel = '[data-sonner-toast]'
    page.wait_for_selector(sel, state='visible', timeout=timeout)
    if text:
        page.wait_for_function(
            "t => [...document.querySelectorAll('[data-sonner-toast]')].some(e => (e.innerText||'').includes(t))",
            arg=text, timeout=timeout)
    return page.locator(sel).all_inner_texts()


def wait_body_contains(page, text: str, timeout: int = 25000):
    page.wait_for_function(
        "t => (document.body.innerText || '').includes(t)", arg=text, timeout=timeout)


# 报告中心统计徽章行（ReportStatsRow）稳定定位（前端 883cf52be 起）：
# 根节点（含加载骨架态）带 data-slot="report-stats-row"，四枚统计徽章按钮带
# data-slot="report-stats-badge"（保留 aria-pressed/title）。加载骨架态只有根节点、
# 没有徽章按钮，需等四枚徽章渲染完成后再断言/点击。不要裸用 button[aria-pressed]：
# report-filter-toolbar（视图切换）、report-hero（类型/状态 chips）、
# generate-report-dialog、report-compare-dialog 也有 aria-pressed 按钮会误命中。
STATS_ROW_SELECTOR = '[data-slot="report-stats-row"]'
STATS_BADGE_SELECTOR = (
    '[data-slot="report-stats-row"] [data-slot="report-stats-badge"]'
)
STATS_BADGE_COUNT = 4


def wait_stats_badges_ready(page, timeout: int = 15000):
    """等待统计徽章行渲染完成：根节点存在且四枚 data-slot 徽章按钮全部出现。"""
    page.wait_for_function(
        """([rowSel, badgeSel, count]) => {
          const row = document.querySelector(rowSel);
          return !!row && row.querySelectorAll(badgeSel).length === count;
        }""",
        arg=[STATS_ROW_SELECTOR, STATS_BADGE_SELECTOR, STATS_BADGE_COUNT],
        timeout=timeout,
    )


def stats_badge_locator(page, label: str):
    """返回统计徽章行内文案为 label 的徽章按钮（data-slot 定位，保留 aria-pressed）。"""
    return page.locator(STATS_BADGE_SELECTOR).filter(has_text=label).first
