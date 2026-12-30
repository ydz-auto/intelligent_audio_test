# -*- coding: utf-8 -*-
"""主框架导航 E2E：侧栏全量入口、顶栏公开页、移动端侧栏与弹窗视口契约。"""
from __future__ import annotations

from support.ui import (
    wait_url_matches,
    goto_page, goto_url, open_sidebar_link, wait_dialog_open, wait_dialogs_closed,
    wait_page_ready,
)

SIDEBAR_ROUTES = [
    ('/dashboard', '工作台'),
    ('/ai-chat', '灵犀Agent'),
    ('/agent-providers', '模型供应商'),
    ('/agent-skills', 'Skill 管理'),
    ('/start-test', '开始测试'),
    ('/tasks', '任务管理'),
    ('/testcases', '用例管理'),
    ('/audio-import', '音频管理'),
    ('/devices', '设备管理'),
    ('/report-center', '报告中心'),
    ('/AlgorithmConfig', '算法配置'),
    ('/Evaluation', '评估维度'),
    ('/SPLMapping', 'SPL 映射'),
    ('/TagManagement', '标签管理'),
    ('/logs', '日志查看'),
    ('/system-settings/site', '系统管理'),
]


def test_sidebar_navigation_all_entries_render(desktop_light):
    """侧栏 16 个入口逐页直达：版本可达、正文渲染、护栏无新增 P0-P2。"""
    s = desktop_light
    page, guard = s['page'], s['guard']
    settings = s['settings']

    goto_page(page, settings, '/dashboard', must_text='工作台')
    # 从真实 DOM 读取侧栏链接，与期望清单对齐（防路由改名/漏项）
    hrefs = page.evaluate(
        """() => {
          const root = document.querySelector('[data-slot="sidebar"]') || document.body;
          const out = [];
          for (const a of root.querySelectorAll('a[href]')) {
            const h = a.getAttribute('href');
            if (h && h.startsWith('/') && !h.startsWith('//') && !out.includes(h)) out.push(h);
          }
          return out;
        }""")
    expected_hrefs = [r[0] for r in SIDEBAR_ROUTES]
    missing = [h for h in expected_hrefs if h not in hrefs]
    assert not missing, f'侧栏缺少入口: {missing}; 实际: {hrefs}'

    errors = []
    for route, must_text in SIDEBAR_ROUTES:
        try:
            goto_page(page, settings, route, must_text=must_text, wait_after=650)
            txt = page.locator('main').last.inner_text()
            assert len(txt.strip()) > 20, f'{route} 主内容过短({len(txt.strip())})'
            guard.audit(label=f'nav:{route}')
        except Exception as exc:  # noqa: BLE001
            errors.append(f'{route}: {type(exc).__name__}: {str(exc)[:180]}')
    assert not errors, '部分路由失败:\n' + '\n'.join(errors)
    guard.assert_clean()


def test_top_nav_public_pages_render(desktop_light):
    """顶栏公开页（报告展示 / 排行榜 / 文档 / 关于）可直达且无护栏问题。"""
    s = desktop_light
    page, guard = s['page'], s['guard']
    settings = s['settings']
    route_expect = {
        '/reports': '报告',
        '/rankings': '排行榜',
        '/user-guide': '文档',
        '/about': '关于',
    }
    errors = []
    for route, text in route_expect.items():
        try:
            goto_url(page, settings.base_url + route, timeout=15000)
            wait_page_ready(page, text)
            body = page.locator('body').inner_text()
            assert len(body.strip()) > 40, f'{route} 正文过短'
            guard.audit(label=f'topnav:{route}')
        except Exception as exc:  # noqa: BLE001
            errors.append(f'{route}: {type(exc).__name__}: {str(exc)[:180]}')
    assert not errors, '顶栏公开页失败:\n' + '\n'.join(errors)
    guard.assert_clean()


def test_mobile_sidebar_navigation_and_dialog_viewport(mobile_light):
    """移动端（390×844）：侧栏展开导航、无横向溢出、弹窗不裁切、Escape 可关闭。"""
    s = mobile_light
    page, guard = s['page'], s['guard']
    settings = s['settings']

    goto_page(page, settings, '/dashboard', must_text='工作台')
    guard.audit(label='mobile:dashboard')

    # 展开移动端侧栏并点击「任务管理」
    open_sidebar_link(page, '/tasks', link_name='任务管理')
    wait_url_matches(page, r'/tasks')
    wait_page_ready(page, '任务管理')
    page.wait_for_timeout(600)
    guard.audit(label='mobile:任务管理')

    # 打开「创建新任务」弹窗：完整落在视口内（P3 仅记录，不阻塞），Escape 干净关闭
    page.get_by_role('button', name='创建新任务', exact=True).click()
    dlg = wait_dialog_open(page)
    assert '创建新任务' in dlg.inner_text()
    dialogs = guard.audit_dialogs(label='mobile:创建新任务弹窗')
    assert dialogs, '未检测到可见弹窗'
    assert dialogs[0]['left'] >= -1 and dialogs[0]['right'] <= dialogs[0]['vw'] + 1
    page.keyboard.press('Escape')
    wait_dialogs_closed(page)
    guard.audit(label='mobile:弹窗关闭后')
    guard.assert_clean()
