# -*- coding: utf-8 -*-
"""2-Way UI 矩阵：视口（桌面 1440×900 / 移动 390×844）× 主题（浅色 / 深色）。

平台为全中文单语言（frontend-react/AGENTS.md §3.1），语言维度只有 1 个取值，
因此 2×2=4 次执行即可两两覆盖（视口, 主题）全部组合，等价于技能 6 行矩阵去掉
语言维度后的子集。
"""
from __future__ import annotations

import pytest

from support.ui import goto_page, wait_body_contains

CORE_PAGES = [
    ('/dashboard', '工作台'),
    ('/tasks/daily', '任务管理'),
    ('/testcases/by-group', '用例管理'),
    ('/report-center', '报告中心'),
]


@pytest.mark.parametrize('viewport,theme', [
    ('desktop', 'light'),
    ('desktop', 'dark'),
    ('mobile', 'light'),
    ('mobile', 'dark'),
])
def test_ui_matrix_core_pages(session_builder, settings, viewport, theme):
    sess = session_builder(viewport=viewport, theme=theme, authenticated=True)
    page, guard = sess['page'], sess['guard']

    errors = []
    for route, must_text in CORE_PAGES:
        try:
            goto_page(page, settings, route, must_text=must_text, wait_after=400)
            if route == '/tasks/daily':
                page.wait_for_function(
                    "() => document.querySelectorAll('table tbody tr').length > 0"
                    " || (document.body.innerText || '').includes('共 0 条')",
                    timeout=15000)
            elif route == '/testcases/by-group':
                page.wait_for_function(
                    "() => { const t = document.body.innerText || '';"
                    " return t.includes('已加载全部') || t.includes('没有找到')"
                    " || t.includes('个分组'); }",
                    timeout=15000)
            elif route == '/report-center':
                page.wait_for_function(
                    "() => document.querySelectorAll('table tbody tr').length > 0"
                    " || (document.body.innerText || '').includes('共 0 个报告')"
                    " || (document.body.innerText || '').includes('未找到匹配报告')",
                    timeout=15000)
            page.wait_for_timeout(400)

            # 主题实际生效断言（html.dark）
            html_cls = page.evaluate('document.documentElement.className') or ''
            if theme == 'dark':
                assert 'dark' in html_cls.split(), f'{route} 深色主题未应用: {html_cls!r}'
            else:
                assert 'dark' not in html_cls.split(), f'{route} 浅色主题被深色污染: {html_cls!r}'

            guard.audit(label=f'matrix:{viewport}/{theme}:{route}')
        except Exception as exc:  # noqa: BLE001
            errors.append(f'{route}: {type(exc).__name__}: {str(exc)[:180]}')
    assert not errors, f'矩阵 {viewport}/{theme} 失败:\n' + '\n'.join(errors)
    guard.assert_clean(extra=f'{viewport}/{theme}')
