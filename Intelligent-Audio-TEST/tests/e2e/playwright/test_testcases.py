# -*- coding: utf-8 -*-
"""用例域 E2E：分组/标签视图、搜索、收藏筛选、用例抽屉与弹窗契约、分组 CRUD。

隔离栈全新库没有业务用例/分组/标签：需要数据的用例通过 case_factory 自建
唯一前缀的分组 + 标签 + 用例，结束时按 用例→标签→分组 顺序清理。
"""
from __future__ import annotations

from support.ui import (
    wait_url_matches,
    api_call, goto_page, select_algorithm, wait_body_contains, wait_dialog_open,
    wait_dialogs_closed, wait_page_ready, wait_toast,
)

GROUP_HEADER_XPATH = 'xpath=ancestor::div[.//button[normalize-space()="删除"]][1]'


def _expand_group(page, group_name: str, case_hint: str):
    page.get_by_text(group_name, exact=True).first.click()
    page.wait_for_function(
        "n => (document.body.innerText || '').includes(n)",
        arg=case_hint, timeout=15000)


def test_testcases_group_and_tag_views_search_favorite(desktop_light, case_factory, api):
    """用例管理：自建分组/用例 → 按分组渲染、关键字命中、收藏筛选、按标签视图。"""
    s = desktop_light
    page, guard = s['page'], s['guard']
    settings = s['settings']
    rec_a = case_factory('viewA')
    rec_b = case_factory('viewB')
    group_a, group_b = rec_a['group']['name'], rec_b['group']['name']
    case_a = rec_a['case']['name']
    case_b = rec_b['case']['name']
    tag_a = rec_a['tag']['name'] if rec_a.get('tag') else None

    goto_page(page, settings, '/testcases/by-group', must_text='用例管理',
              api_pattern=r'/api/v1/groups\?')
    wait_body_contains(page, group_b, timeout=15000)
    body = page.locator('main').last.inner_text()
    assert group_a in body and group_b in body
    guard.audit(label='testcases:按分组')

    # 关键字搜索：唯一用例名命中 1 条，且落在自建分组
    search = page.get_by_placeholder('搜索用例名称或描述')
    search.fill(case_a)
    page.wait_for_function(
        "n => (document.body.innerText || '').includes('搜索「' + n + '」命中')",
        arg=case_a, timeout=15000)
    body = page.locator('main').last.inner_text()
    assert group_a in body and '个分组' in body
    guard.audit(label='testcases:搜索结果')

    search.fill('')
    page.wait_for_function(
        "n => !(document.body.innerText || '').includes('搜索「' + n + '」命中')",
        arg=case_a, timeout=15000)
    wait_body_contains(page, group_b, timeout=15000)

    # 展开自建分组：用例卡片渲染（编辑/操作按钮）
    _expand_group(page, group_a, case_a)
    assert page.get_by_role('button', name='编辑用例').count() > 0
    assert page.get_by_role('button', name='预览音频').count() > 0
    guard.audit(label='testcases:分组展开')

    # 收藏自建用例 A → 「只看收藏」下：分组 A 展开可见收藏用例 A；
    # 分组集合保持不变（分组视图按组内用例过滤），展开未收藏的 B 组不应出现用例 B
    api.favorite_case(rec_a['case']['id'], True)
    page.get_by_role('button', name='只看收藏').click()
    wait_body_contains(page, case_a, timeout=25000)
    page.wait_for_timeout(600)
    with api_call(page, r'/api/v1/testcases\?', status=200, timeout=30000):
        page.get_by_text(group_b, exact=True).first.click()
    page.wait_for_timeout(800)
    body = page.locator('main').last.inner_text()
    assert case_a in body, '只看收藏后未显示已收藏用例 A'
    assert case_b not in body, '只看收藏后仍显示了未收藏用例 B'
    guard.audit(label='testcases:只看收藏')
    with api_call(page, r'/api/v1/testcases\?', status=200, timeout=30000):
        page.get_by_role('button', name='只看收藏').click()
    wait_body_contains(page, case_b, timeout=25000)

    # 切到按标签视图：自建标签分组可见（标签创建失败时验证空态）
    page.get_by_role('tab', name='按标签').first.click()
    wait_url_matches(page, r'/testcases/by-tag')
    wait_page_ready(page, '按标签')
    page.wait_for_timeout(600)
    body = page.locator('main').last.inner_text()
    if tag_a:
        print(f'[E2E][note] 按标签视图校验自建标签: {tag_a}')
        wait_body_contains(page, tag_a, timeout=15000)
        assert tag_a in page.locator('main').last.inner_text()
    else:
        assert ('没有找到' in body) or ('个标签' in body)
    guard.audit(label='testcases:按标签')
    guard.assert_clean()


def test_testcase_new_drawer_validation_and_edit_preview_dialogs(
        desktop_light, case_factory):
    """用例弹窗契约：新增校验、编辑回填、预览音频（有音频时）/分组编辑，Escape 干净关闭。"""
    s = desktop_light
    page, guard = s['page'], s['guard']
    settings = s['settings']
    rec = case_factory('dialogs')
    group_name, case_name = rec['group']['name'], rec['case']['name']

    goto_page(page, settings, '/testcases/by-group', must_text='用例管理',
              api_pattern=r'/api/v1/groups\?')
    wait_body_contains(page, group_name, timeout=15000)

    # 未选择全局算法时点击「新增用例」→ 提示先选算法
    page.get_by_role('button', name='新增用例').first.click()
    wait_toast(page, '请先在右上角选择算法', timeout=8000)

    # 选择算法后：新增用例抽屉打开，空名保存被拦截
    select_algorithm(page, '小艺语音大模型')
    page.wait_for_timeout(800)
    page.get_by_role('button', name='新增用例').first.click()
    dlg = wait_dialog_open(page)
    assert '新增测试用例' in dlg.inner_text()
    assert dlg.locator('#case-name').input_value() == ''
    guard.audit_dialogs(label='testcases:新增用例抽屉')
    dlg.get_by_role('button', name='保存', exact=True).click()
    wait_toast(page, '请输入用例名称', timeout=8000)
    assert '请选择分组' in dlg.inner_text()
    guard.audit(label='testcases:新增用例校验')
    page.keyboard.press('Escape')
    wait_dialogs_closed(page)

    # 展开自建分组 → 编辑用例抽屉：预填名称、不越出视口
    _expand_group(page, group_name, case_name)
    page.get_by_role('button', name='编辑用例').first.click()
    edit_dlg = wait_dialog_open(page)
    assert '编辑测试用例' in edit_dlg.inner_text()
    name_val = edit_dlg.locator('input[placeholder="请输入用例名称"]').first.input_value()
    assert name_val.strip() == case_name, f'编辑抽屉回填名称不符: {name_val!r}'
    dialogs = guard.audit_dialogs(label='testcases:编辑用例抽屉')
    assert dialogs and not any(d['clipped'] for d in dialogs), dialogs
    page.keyboard.press('Escape')
    wait_dialogs_closed(page)

    # 预览音频：自建用例无关联音频时按钮禁用（契约）；有音频时打开试听配置弹窗
    prev_btn = page.get_by_role('button', name='预览音频').first
    if prev_btn.is_disabled():
        print('[E2E][note] 自建用例无音频：预览音频按钮禁用（仅校验禁用态）')
        assert prev_btn.is_disabled()
    else:
        prev_btn.click()
        prev_dlg = wait_dialog_open(page)
        assert '音频试听配置' in prev_dlg.inner_text()
        guard.audit_dialogs(label='testcases:预览音频弹窗')
        page.keyboard.press('Escape')
        wait_dialogs_closed(page)

    # 分组编辑弹窗：回填当前分组名，Escape 关闭
    box = page.get_by_text(group_name, exact=True).first.locator(GROUP_HEADER_XPATH)
    box.get_by_role('button', name='编辑', exact=True).first.click()
    grp_dlg = wait_dialog_open(page)
    assert '编辑分组' in grp_dlg.inner_text()
    assert page.locator('#group-name').input_value() == group_name
    page.keyboard.press('Escape')
    wait_dialogs_closed(page)

    guard.audit(label='testcases:弹窗全部关闭后')
    guard.assert_clean()


def test_group_crud_create_rename_delete(desktop_light, group_cleaner, case_factory, api, settings):
    """用例分组 CRUD（唯一前缀自建自清）：新建校验 → 创建 → 重命名 → 删除确认。

    分组视图以「可见用例集」决定空态（INT-1267）：全新库 0 用例时即使有分组也显示
    空态，因此先自建一条用例，使分组列表可渲染，再测分组 CRUD。
    """
    s = desktop_light
    page, guard = s['page'], s['guard']
    case_factory('groupbase')
    group_name = f'{settings.data_prefix}_grp'
    renamed = group_name + '_rn'

    goto_page(page, settings, '/testcases/by-group', must_text='用例管理',
              api_pattern=r'/api/v1/groups\?')
    select_algorithm(page, '小艺语音大模型')
    page.wait_for_timeout(600)

    # 新建分组：空名时保存禁用；合法名称创建成功
    page.get_by_role('button', name='新建分组').click()
    dlg = wait_dialog_open(page)
    assert '新建分组' in dlg.inner_text()
    save_btn = dlg.get_by_role('button', name='保存', exact=True)
    assert save_btn.is_disabled(), '空分组名时保存应禁用'
    page.fill('#group-name', group_name)
    assert not save_btn.is_disabled(), '填写合法分组名后保存应可用'
    with api_call(page, r'/api/v1/groups', status=None):
        save_btn.click()
    wait_dialogs_closed(page)
    wait_body_contains(page, group_name)
    guard.audit(label='testcases:分组创建后')

    def group_box(text):
        target = page.get_by_text(text, exact=True).first
        return target.locator(GROUP_HEADER_XPATH)

    # 重命名分组
    box = group_box(group_name)
    box.get_by_role('button', name='编辑', exact=True).first.click()
    dlg = wait_dialog_open(page)
    assert page.locator('#group-name').input_value() == group_name
    page.fill('#group-name', renamed)
    with api_call(page, r'/api/v1/groups', status=None):
        dlg.get_by_role('button', name='保存', exact=True).click()
    wait_dialogs_closed(page)
    wait_body_contains(page, renamed)
    assert page.get_by_text(group_name, exact=True).count() == 0
    guard.audit(label='testcases:分组重命名后')

    # 删除分组（确认弹窗）
    box = group_box(renamed)
    box.get_by_role('button', name='删除', exact=True).first.click()
    del_dlg = wait_dialog_open(page)
    txt = del_dlg.inner_text()
    assert '删除分组' in txt and '不可逆' in txt
    guard.audit_dialogs(label='testcases:删除分组确认')
    with api_call(page, r'/api/v1/groups', status=None):
        del_dlg.get_by_role('button', name='删除', exact=True).click()
    wait_dialogs_closed(page)
    page.wait_for_function(
        "n => ![...document.querySelectorAll('*')].some(e => e.children.length === 0 && (e.textContent || '').trim() === n)",
        arg=renamed, timeout=15000)
    residue = [g for g in api.find_groups_with_prefix(settings.data_prefix)
               if (g.get('name') or '') in (group_name, renamed)]
    assert not residue, f'分组删除后仍有残留: {[(g.get("id"), g.get("name")) for g in residue]}'
    guard.audit(label='testcases:分组删除后')
    guard.assert_clean()
