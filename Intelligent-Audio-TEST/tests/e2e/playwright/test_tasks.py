# -*- coding: utf-8 -*-
"""任务域 E2E：列表搜索/筛选/页签、任务 CRUD（重命名/收藏/标签/删除）、详情。"""
from __future__ import annotations

import re
import time

from support.ui import (
    wait_url_matches,
    api_call, goto_page, wait_dialog_open, wait_dialogs_closed, wait_page_ready,
)

ROW = 'table tbody tr'


def _task_rows(page):
    return page.locator(ROW)


def _wait_row_with_text(page, text: str, timeout: int = 20000):
    page.wait_for_function(
        "n => [...document.querySelectorAll('table tbody tr')].some(r => (r.innerText || '').includes(n))",
        arg=text, timeout=timeout)


def _search_task(page, name: str):
    box = page.get_by_placeholder('搜索任务名称、描述或标签')
    box.fill(name)
    with api_call(page, r'/api/v1/tasks\?.*search=', status=200, timeout=30000):
        page.get_by_role('button', name='查询', exact=True).click()
    if name:
        row_js = ("n => { const rows = [...document.querySelectorAll('table tbody tr')];"
                  " return rows.length === 1 && (rows[0].innerText || '').includes(n); }")
        # 唯一前缀名称应精确收敛为 1 行；等搜索结果真正替换旧列表后再继续
        page.wait_for_function(row_js, arg=name, timeout=25000)
        # 等列表把搜索态同步进 URL（期间可能触发一次重取），再确认行已稳定
        page.wait_for_function(
            "n => location.href.includes(n) || location.href.includes(encodeURIComponent(n))",
            arg=name, timeout=25000)
        page.wait_for_function(row_js, arg=name, timeout=25000)
    else:
        page.wait_for_function(
            "() => [...document.querySelectorAll('table tbody tr')].length > 1",
            timeout=20000)


def test_task_list_search_filters_and_tabs(desktop_light, task_factory, api):
    """任务列表：搜索定位、只看收藏、执行状态筛选、日常/已发布/挑选合并页签。"""
    s = desktop_light
    page, guard = s['page'], s['guard']
    settings = s['settings']
    task = task_factory('list')
    name = task['name']

    goto_page(page, settings, '/tasks/daily', must_text='任务管理',
              api_pattern=r'/api/v1/tasks\?')
    # 隔离栈全新库可能 0 数据：空态或列表行均可，但不能白屏
    body0 = page.locator('main').last.inner_text()
    assert _task_rows(page).count() > 0 or '共 0 条' in body0 or '暂无' in body0
    guard.audit(label='tasks:日常列表')

    # 搜索定位唯一前缀任务（自建数据，不依赖既有业务任务）
    _search_task(page, name)
    assert _task_rows(page).count() == 1, f'按唯一名称搜索应仅 1 行，实际 {_task_rows(page).count()}'
    guard.audit(label='tasks:搜索命中')

    # 只看收藏：新建任务未被收藏 → 不应出现
    with api_call(page, r'/api/v1/tasks\?', status=200):
        page.get_by_role('button', name='只看收藏').click()
        page.get_by_role('button', name='查询', exact=True).click()
    page.wait_for_function(
        "n => ![...document.querySelectorAll('table tbody tr')].some(r => (r.innerText || '').includes(n))",
        arg=name, timeout=15000)
    guard.audit(label='tasks:只看收藏空结果')

    # 取消只看收藏，恢复列表
    with api_call(page, r'/api/v1/tasks\?', status=200):
        page.get_by_role('button', name='只看收藏').click()
        page.get_by_role('button', name='查询', exact=True).click()
    _wait_row_with_text(page, name)

    # 执行状态筛选：0 用例任务在隔离栈会被调度器自动拉起并快速完成，
    # 先等状态稳定（completed 或长时间 pending），再按实际状态验证命中/排除。
    def _exec_status():
        items = api.find_tasks(name)
        if not items:
            return None
        it = items[0]
        return it.get('executionStatus') or it.get('execution_status') or it.get('status')

    labels = {
        'pending': '待执行', 'queued': '排队中', 'running': '执行中',
        'completed': '已完成', 'failed': '执行失败', 'paused': '已暂停',
        'stopped': '已停止', 'skipped': '已跳过', 'merged': '已合并',
    }
    terminal = {'completed', 'failed', 'stopped', 'skipped', 'merged'}
    deadline = time.time() + 40
    status = None
    while time.time() < deadline:
        status = _exec_status()
        if status in terminal:
            break
        page.wait_for_timeout(700)
    label = labels.get(status)
    assert label, f'未获取到可映射的任务执行状态: {status!r}'
    # 排除项选该任务不可能处于的稳定终态，避免非终态流转导致负向断言抖动
    other = '已停止' if label != '已停止' else '已跳过'

    page.get_by_role('button', name=re.compile(r'^执行状态\s+全部$')).click()
    page.get_by_role('button', name=label, exact=True).click()
    with api_call(page, r'/api/v1/tasks\?', status=200):
        page.get_by_role('button', name='查询', exact=True).click()
    page.wait_for_function(
        "([n, l]) => [...document.querySelectorAll('table tbody tr')].some(r =>"
        " (r.innerText || '').includes(n) && (r.innerText || '').includes(l))",
        arg=[name, label], timeout=25000)
    guard.audit(label=f'tasks:执行状态筛选-{label}命中')

    page.get_by_role('button', name=re.compile(r'^执行状态\s+\S+$')).click()
    page.get_by_role('button', name=other, exact=True).click()
    with api_call(page, r'/api/v1/tasks\?', status=200):
        page.get_by_role('button', name='查询', exact=True).click()
    page.wait_for_function(
        "n => ![...document.querySelectorAll('table tbody tr')].some(r => (r.innerText || '').includes(n))",
        arg=name, timeout=25000)
    guard.audit(label=f'tasks:执行状态筛选-{other}排除')

    # 页签：已发布（全新库可 0 数据；筛选工具栏与页面结构必须正常）
    with api_call(page, r'/api/v1/published-tasks\?', status=200):
        page.get_by_role('tab', name=re.compile('已发布')).click()
    wait_url_matches(page, r'/tasks/published')
    wait_page_ready(page, '已发布')
    assert page.get_by_text('发布状态').count() > 0
    guard.audit(label='tasks:已发布页签')

    # 页签：挑选合并
    page.get_by_role('tab', name=re.compile('挑选合并')).click()
    wait_url_matches(page, r'/tasks/cherry-picks')
    wait_page_ready(page)
    assert '任务管理' in page.locator('body').inner_text()
    guard.audit(label='tasks:挑选合并页签')
    guard.assert_clean()


def test_task_crud_rename_favorite_tag_delete(desktop_light, task_factory):
    """任务 CRUD：收藏、只看收藏复核、重命名、标签弹窗、删除确认（取消/确认）。"""
    s = desktop_light
    page, guard = s['page'], s['guard']
    settings = s['settings']
    task = task_factory('crud')
    name = task['name']
    renamed = name + '_rn'

    goto_page(page, settings, '/tasks/daily', must_text='任务管理',
              api_pattern=r'/api/v1/tasks\?')
    _search_task(page, name)

    def row():
        return page.locator(ROW).filter(has_text=name).first

    def row_renamed():
        return page.locator(ROW).filter(has_text=renamed).first

    def row_menu_click(row_locator, menu_label: str):
        """打开行操作菜单并点击菜单项（容忍下拉动画期 DOM detach 后重试）。"""
        last = None
        for attempt in range(3):
            try:
                row_locator.get_by_role('button', name='任务操作').click()
                item = page.get_by_role('menuitem', name=menu_label, exact=True)
                item.wait_for(state='visible', timeout=8000)
                page.wait_for_timeout(250)
                item.click(timeout=8000)
                return
            except Exception as exc:  # noqa: BLE001
                last = exc
                page.wait_for_timeout(400)
        raise last

    # 1) 收藏
    row_menu_click(row(), '收藏')
    page.wait_for_function(
        "n => [...document.querySelectorAll('table tbody tr')].some(r => (r.innerText||'').includes(n) && (r.innerText||'').includes('收藏：'))",
        arg=name, timeout=15000)
    guard.audit(label='tasks:已收藏')

    # 收藏后「只看收藏」应包含该任务
    with api_call(page, r'/api/v1/tasks\?', status=200):
        page.get_by_role('button', name='只看收藏').click()
        page.get_by_role('button', name='查询', exact=True).click()
    _wait_row_with_text(page, name)
    guard.audit(label='tasks:只看收藏命中')

    # 2) 重命名
    row_menu_click(row(), '重命名')
    dlg = wait_dialog_open(page)
    assert '重命名任务' in dlg.inner_text()
    inp = page.locator('#rename-task-input')
    assert inp.input_value() == name
    inp.fill(renamed)
    dlg.get_by_role('button', name='确定', exact=True).click()
    wait_dialogs_closed(page)
    page.wait_for_timeout(600)

    # 以新名称重新搜索确认列表刷新
    box = page.get_by_placeholder('搜索任务名称、描述或标签')
    box.fill(renamed)
    with api_call(page, r'/api/v1/tasks\?', status=200):
        page.get_by_role('button', name='查询', exact=True).click()
    page.wait_for_function(
        "n => [...document.querySelectorAll('table tbody tr')].some(r => (r.innerText||'').includes(n))",
        arg=renamed, timeout=15000)
    guard.audit(label='tasks:重命名后')

    # 3) 标签弹窗：打开有内容、Escape 关闭不保存
    row_menu_click(row_renamed(), '编辑标签')
    tag_dlg = wait_dialog_open(page)
    assert '编辑任务标签' in tag_dlg.inner_text()
    assert tag_dlg.get_by_placeholder('输入标签名后按回车添加').count() == 1
    guard.audit_dialogs(label='tasks:标签弹窗')
    page.keyboard.press('Escape')
    wait_dialogs_closed(page)
    guard.audit(label='tasks:标签弹窗关闭后')

    # 4) 删除：先取消（任务仍在），再确认（移入回收站）
    row_menu_click(row_renamed(), '删除')
    del_dlg = wait_dialog_open(page)
    txt = del_dlg.inner_text()
    assert '删除任务' in txt and '回收站' in txt
    del_dlg.get_by_role('button', name='取消', exact=True).click()
    wait_dialogs_closed(page)
    _wait_row_with_text(page, renamed)

    row_menu_click(row_renamed(), '删除')
    del_dlg = wait_dialog_open(page)
    del_dlg.get_by_role('button', name='删除', exact=True).click()
    wait_dialogs_closed(page)
    page.wait_for_function(
        "n => ![...document.querySelectorAll('table tbody tr')].some(r => (r.innerText || '').includes(n))",
        arg=renamed, timeout=15000)
    assert page.evaluate("!!localStorage.getItem('iatp:auth:token:v1')") is True
    guard.audit(label='tasks:删除后')
    guard.assert_clean()


def test_task_detail_page_and_related_cases(desktop_light, task_factory):
    """任务详情：从列表进入自建任务详情，标题/关联用例区渲染；契约 404 不误报。"""
    s = desktop_light
    page, guard = s['page'], s['guard']
    settings = s['settings']
    task = task_factory('detail')
    name = task['name']
    goto_page(page, settings, '/tasks/daily', must_text='任务管理',
              api_pattern=r'/api/v1/tasks\?')
    _search_task(page, name)
    row = page.locator(ROW).filter(has_text=name).first
    row.locator("button[title='查看详情']").first.click()
    wait_url_matches(page, r'/tasks/\d+')
    wait_page_ready(page, '关联用例')
    page.wait_for_timeout(800)
    body = page.locator('body').inner_text()
    assert name[:40] in body, '任务详情未展示任务名称'
    assert '关联用例' in body, '任务详情缺少关联用例区'
    guard.audit(label='tasks:详情')
    guard.assert_clean()


def test_task_create_entry_dialog_contract(desktop_light):
    """「创建新任务」入口弹窗契约：完整落入视口、Escape 关闭、开始测试进入流程页。"""
    s = desktop_light
    page, guard = s['page'], s['guard']
    settings = s['settings']
    goto_page(page, settings, '/tasks/daily', must_text='任务管理',
              api_pattern=r'/api/v1/tasks\?')

    page.get_by_role('button', name='创建新任务', exact=True).click()
    dlg = wait_dialog_open(page)
    assert '创建新任务' in dlg.inner_text()
    dialogs = guard.audit_dialogs(label='tasks:创建新任务弹窗')
    assert dialogs and not any(d['clipped'] for d in dialogs), dialogs
    page.keyboard.press('Escape')
    wait_dialogs_closed(page)
    guard.audit(label='tasks:创建新任务弹窗关闭后')

    # 再次打开并点击「开始测试」进入测试流程页
    page.get_by_role('button', name='创建新任务', exact=True).click()
    dlg = wait_dialog_open(page)
    dlg.get_by_role('button', name=re.compile('开始测试')).first.click()
    wait_url_matches(page, r'/start-test')
    wait_page_ready(page, '开始测试')
    guard.audit(label='start-test:入口页')
    guard.assert_clean()
