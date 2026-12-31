# -*- coding: utf-8 -*-
"""Playwright 真实浏览器 E2E 套件 pytest 夹具。

- 会话级浏览器 / API 客户端 / 真实表单登录态（仅内存，不落盘）；
- 每个用例独立 BrowserContext，带主题/视口初始化脚本与浏览器护栏；
- 失败自动保存脱敏截图 + trace + findings 到 artifacts/<run_id>/<用例>/；
- 结束清理本 run 前缀（qa_e2e_<run_id>_*）的任务与分组，并写 summary.json/md。
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from support.api import ApiClient, extract_tokens_from_storage_state  # noqa: E402
from support.config import (  # noqa: E402
    GateError, Settings, assert_isolated_stack, load_settings,
)
from support.guardrails import Guard, sanitize_trace_zip, write_run_summary  # noqa: E402
from support.ui import login_ui  # noqa: E402

_SETTINGS: Settings | None = None
_SECRETS: list[str] = []
_GATE_INFO: dict | None = None
_CLEANUP_FAILURE: str | None = None

VIEWPORTS = {
    'desktop': {'width': 1440, 'height': 900},
    'mobile': {'width': 390, 'height': 844},
}

E2E_ENABLE_ENV = 'E2E_ENABLE'
SKIP_REASON = (
    'E2E 套件默认跳过（全量回归 `pytest tests` 不运行本套件）；'
    f'请设置 {E2E_ENABLE_ENV}=1 显式开启（仅隔离栈，见 tests/e2e/playwright/README.md）'
)


def _e2e_enabled() -> bool:
    """显式开启开关（1/true/yes/on；默认 fail-closed 跳过收集到的用例）。"""
    return (os.environ.get(E2E_ENABLE_ENV) or '').strip().lower() in (
        '1', 'true', 'yes', 'on')


def pytest_configure(config):
    config.addinivalue_line('markers', 'e2e: Playwright real-browser E2E against local Docker stack')


def pytest_collection_modifyitems(session, config, items):
    """未显式开启时对子目录收集到的用例统一 skip（不执行、不 setup ERROR）。

    `pytest tests` 全量回归会收集本目录；用显式 skip marker（仅作用于本目录
    fspath 下的用例）保证不触发 settings/auth_session 等 session fixture 与硬门禁，
    也不影响 tests/ 其它子目录。
    """
    if _e2e_enabled():
        return
    root = str(HERE).replace('\\', '/').rstrip('/') + '/'
    for item in items:
        fspath = str(getattr(item, 'fspath', '')).replace('\\', '/')
        if fspath.startswith(root):
            item.add_marker(pytest.mark.skip(reason=SKIP_REASON))


def pytest_sessionstart(session):
    """显式开启时在会话启动做前置硬门禁（仅回环 + 隔离测试库，共享库永不豁免）。

    未设置 E2E_ENABLE 时直接返回（用例由 pytest_collection_modifyitems 统一 skip）。
    """
    global _GATE_INFO
    if session.config.option.collectonly:
        return
    if not _e2e_enabled():
        return
    try:
        s = load_settings()
        _GATE_INFO = assert_isolated_stack(s)
    except GateError as exc:
        raise pytest.exit(str(exc), returncode=2) from exc


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    rep = outcome.get_result()
    setattr(item, f'rep_{rep.when}', rep)


def _redact(text: str, secrets) -> str:
    out = str(text or '')
    for s in secrets or []:
        if s is not None and str(s) != '':
            out = out.replace(str(s), '[REDACTED]')
    return out


def _safe_name(name: str) -> str:
    return ''.join(c if (c.isalnum() or c in '-_.') else '_' for c in name)[:140]


@pytest.fixture(scope='session')
def settings():
    global _SETTINGS, _GATE_INFO
    if not _e2e_enabled():
        # 使用字面量消息（f-string）满足卫生守卫对 skip 必须带显式消息的静态扫描
        pytest.skip(f'{SKIP_REASON}')
    try:
        s = load_settings()
        # 硬门禁在任何浏览器/API/写操作之前执行，不依赖 pytest 启动参数/惰性加载时序
        _GATE_INFO = assert_isolated_stack(s)
    except GateError as exc:
        raise pytest.exit(str(exc), returncode=2) from exc
    s.artifact_root.mkdir(parents=True, exist_ok=True)
    (s.artifact_root / 'records').mkdir(parents=True, exist_ok=True)
    _SETTINGS = s
    return s


@pytest.fixture(scope='session')
def playwright_instance():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        yield p


@pytest.fixture(scope='session')
def browser(playwright_instance, settings):
    b = playwright_instance.chromium.launch(headless=settings.headless)
    yield b
    try:
        b.close()
    except Exception:
        pass


@pytest.fixture(scope='session')
def api(settings):
    global _SECRETS, _CLEANUP_FAILURE
    client = ApiClient(settings.api_url)
    client.login(settings.username, settings.password)
    _SECRETS = list(dict.fromkeys(_SECRETS + [settings.password, client.token]))
    yield client
    # 会话收尾清理本 run 前缀数据，并断言残留归零（清理失败不静默）
    cleanup_path = settings.artifact_root / 'cleanup.json'
    report = None
    cleanup_error = None
    try:
        report = client.cleanup_prefix(settings.data_prefix)
    except Exception as exc:  # noqa: BLE001
        cleanup_error = _redact(str(exc), _SECRETS)
    payload = dict(report or {})
    if cleanup_error:
        payload['error'] = cleanup_error
    problems = []
    if cleanup_error:
        problems.append(f'清理过程异常: {cleanup_error}')
    elif report is not None:
        residue = report.get('residue') or {}
        for key in ('tasks_active', 'tasks_deleted', 'cases_active',
                    'cases_deleted', 'groups_active', 'tags_active',
                    'reports_active', 'reports_deleted'):
            if residue.get(key):
                problems.append(f'{key}={residue.get(key)}')
    else:
        problems.append('cleanup_prefix 未返回摘要')
    cleanup_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    if problems:
        _CLEANUP_FAILURE = '; '.join(problems)
        raise AssertionError(
            f'[E2E][CLEANUP] 数据清理未归零: {_CLEANUP_FAILURE}（详见 {cleanup_path}）')


@pytest.fixture(scope='session')
def auth_session(browser, settings):
    """真实表单登录一次，得到内存态 storage_state（不写磁盘、不打印 Token）。"""
    ctx = browser.new_context(viewport=VIEWPORTS['desktop'], locale='zh-CN')
    try:
        page = ctx.new_page()
        page.set_default_timeout(settings.default_timeout_ms)
        page.set_default_navigation_timeout(settings.nav_timeout_ms)
        login_ui(page, settings)
        state = ctx.storage_state()
    finally:
        try:
            ctx.close()
        except Exception:
            pass
    tokens = extract_tokens_from_storage_state(state)
    return {'state': state, 'tokens': tokens}


def _build_session(browser, settings, auth_session, api, request, *,
                   viewport='desktop', theme='light', authenticated=True):
    vp = dict(VIEWPORTS[viewport])
    kwargs = {'viewport': vp, 'locale': 'zh-CN'}
    if viewport == 'mobile':
        kwargs.update(is_mobile=True, has_touch=True)
    if authenticated:
        kwargs['storage_state'] = auth_session['state']
    ctx = browser.new_context(**kwargs)
    # 在文档脚本执行前写入主题偏好，确保深浅色在首屏生效
    ctx.add_init_script(
        "try { localStorage.setItem('iatp:theme:v1:mode', %s); } catch (e) {}"
        % json.dumps(theme)
    )
    try:
        ctx.tracing.start(screenshots=True, snapshots=False, sources=False)
    except Exception:
        pass
    page = ctx.new_page()
    page.set_default_timeout(settings.default_timeout_ms)
    page.set_default_navigation_timeout(settings.nav_timeout_ms)

    secrets = list(dict.fromkeys(
        [settings.password, api.token] + (auth_session['tokens'] if authenticated else [])
    ))
    guard = Guard(page, settings, secrets=secrets)
    page._e2e_guard = guard  # 供 goto_page 在静态 chunk 端口转发 reset 时重试前清理瞬时事件
    sess = {
        'ctx': ctx, 'page': page, 'guard': guard, 'settings': settings,
        'viewport': viewport, 'theme': theme, 'authenticated': authenticated,
        'secrets': secrets, 'started': time.time(),
    }

    def _finalize():
        node = request.node
        rep = getattr(node, 'rep_call', None)
        if rep is None:
            rep = getattr(node, 'rep_setup', None)
        failed = bool(rep is not None and rep.failed)
        skipped = bool(rep is not None and rep.skipped and not failed)
        outcome = 'failed' if failed else ('skipped' if skipped else 'passed')
        duration = round(time.time() - sess['started'], 2)
        nodeid = node.nodeid
        art_dir = settings.artifact_dir(nodeid.split('::')[-1] + '_' + str(abs(hash(nodeid)) % 100000))
        blocking, known, p3 = guard.classify()
        rec = {
            'nodeid': nodeid,
            'outcome': outcome,
            'duration_s': duration,
            'viewport': viewport,
            'theme': theme,
            'authenticated': authenticated,
            'known_ids': sorted({f.known_id for f in known if f.known_id}),
            'known_count': len(known),
            'blocking': [f.to_dict() for f in blocking],
            'p3': [f.to_dict() for f in p3],
            'artifact_dir': None,
            'error': None,
        }
        if failed:
            rec['error'] = _redact(
                getattr(rep, 'longreprtext', '') or str(getattr(rep, 'longrepr', '')), secrets)[:4000]
            try:
                art_dir.mkdir(parents=True, exist_ok=True)
                rec['artifact_dir'] = str(art_dir)
                try:
                    page.screenshot(path=str(art_dir / 'failure.png'), full_page=False, timeout=15000)
                except Exception:
                    pass
                try:
                    trace_path = art_dir / 'trace.zip'
                    ctx.tracing.stop(path=str(trace_path))
                    sanitize_trace_zip(trace_path, secrets)
                except Exception:
                    pass
                guard.write_findings(art_dir / 'findings.json')
                (art_dir / 'error.txt').write_text(rec['error'] or '', encoding='utf-8')
            except Exception:
                pass
        else:
            try:
                ctx.tracing.stop()
            except Exception:
                pass
            try:
                guard.write_findings(settings.artifact_root / 'records' / (
                    _safe_name(nodeid) + '.findings.json'))
            except Exception:
                pass
        try:
            ctx.close()
        except Exception:
            pass
        try:
            rec_path = settings.artifact_root / 'records' / (
                _safe_name(nodeid) + '.json')
            rec_path.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding='utf-8')
        except Exception:
            pass

    request.addfinalizer(_finalize)
    return sess


@pytest.fixture
def desktop_light(browser, settings, auth_session, api, request):
    return _build_session(browser, settings, auth_session, api, request,
                          viewport='desktop', theme='light', authenticated=True)


@pytest.fixture
def desktop_dark(browser, settings, auth_session, api, request):
    return _build_session(browser, settings, auth_session, api, request,
                          viewport='desktop', theme='dark', authenticated=True)


@pytest.fixture
def mobile_light(browser, settings, auth_session, api, request):
    return _build_session(browser, settings, auth_session, api, request,
                          viewport='mobile', theme='light', authenticated=True)


@pytest.fixture
def mobile_dark(browser, settings, auth_session, api, request):
    return _build_session(browser, settings, auth_session, api, request,
                          viewport='mobile', theme='dark', authenticated=True)


@pytest.fixture
def fresh_desktop(browser, settings, api, request):
    """未登录干净上下文（登录页 / 错误凭据 / 路由守卫用例）。"""
    return _build_session(browser, settings, None, api, request,
                          viewport='desktop', theme='light', authenticated=False)


@pytest.fixture
def session_builder(browser, settings, auth_session, api, request):
    """按需构造自定义视口/主题/登录态（矩阵用例）。"""
    def _make(*, viewport='desktop', theme='light', authenticated=True):
        return _build_session(browser, settings, auth_session, api, request,
                              viewport=viewport, theme=theme,
                              authenticated=authenticated)
    return _make


@pytest.fixture
def task_factory(api, settings):
    """创建唯一前缀任务，用例结束自动清理（软删 + 彻底删除）。"""
    created = []

    def _make(suffix: str, **kwargs) -> dict:
        name = f'{settings.data_prefix}_{suffix}'
        data = api.create_task(name, description='Playwright E2E 自动化用例自建，结束清理', **kwargs)
        rec = {'id': data['id'], 'name': name}
        created.append(rec['id'])
        return rec

    yield _make
    for tid in created:
        api.delete_task_hard(tid)


@pytest.fixture
def case_factory(api, settings):
    """自建唯一前缀的用例分组 + 标签 + 用例（全新隔离库也能独立跑），结束清理。

    清理顺序：用例彻底删除 → 标签删除 → 分组删除（后端要求分组下无活动用例）。
    分组/标签为后端软删除语义（deleted=true，列表不可见）。
    """
    created = []

    def _make(suffix: str = 'case', with_tag: bool = True) -> dict:
        group_name = f'{settings.data_prefix}_{suffix}_grp'
        group = api.create_group(group_name, description='Playwright E2E 分组自建')
        tag = None
        tags = []
        try:
            if with_tag:
                tag_name = f'{settings.data_prefix}_{suffix}_tag'
                tag_data = api.create_tag(tag_name, description='Playwright E2E 标签自建')
                tag = {'id': tag_data.get('id'),
                       'name': tag_data.get('name') or tag_name}
                tags = [tag['name']]
            case_name = f'{settings.data_prefix}_{suffix}_JG0236'
            case = api.create_case(case_name, group_id=group['id'], tags=tags)
        except Exception:
            # create_case/标签失败：回滚已建标签与分组，避免遗留孤儿数据
            try:
                if tag:
                    api.delete_tag(tag['id'])
            except Exception:
                pass
            try:
                api.delete_group(group['id'])
            except Exception:
                pass
            raise
        rec = {
            'group': {'id': group['id'], 'name': group_name},
            'case': {'id': case['id'], 'name': case_name},
            'tag': tag,
        }
        created.append(rec)
        return rec

    yield _make
    for rec in reversed(created):
        try:
            api.delete_case_hard(rec['case']['id'])
        except Exception:
            pass
        try:
            if rec.get('tag'):
                api.delete_tag(rec['tag']['id'])
        except Exception:
            pass
        try:
            api.delete_group(rec['group']['id'])
        except Exception:
            pass


@pytest.fixture
def group_cleaner(api, settings):
    """用例结束清理本 run 前缀的用例分组与标签；清理异常显式失败。"""
    yield
    errors = []
    try:
        for g in api.find_groups_with_prefix(settings.data_prefix):
            if not api.delete_group(g.get('id')):
                errors.append(f"group {g.get('id')}")
        for t in api.find_tags_with_prefix(settings.data_prefix):
            if not api.delete_tag(t.get('id')):
                errors.append(f"tag {t.get('id')}")
    except Exception as exc:  # noqa: BLE001
        errors.append(f'{type(exc).__name__}: {exc}')
    if errors:
        raise AssertionError('[E2E][CLEANUP] group_cleaner 清理失败: ' + ', '.join(errors))


def pytest_sessionfinish(session, exitstatus):
    settings = _SETTINGS
    if _CLEANUP_FAILURE:
        print('\n[E2E][CLEANUP] 会话末数据清理未通过: %s' % _CLEANUP_FAILURE)
        if not session.exitstatus:
            session.exitstatus = 1
    if settings is None:
        return
    records_dir = settings.artifact_root / 'records'
    records = []
    if records_dir.is_dir():
        for p in sorted(records_dir.glob('*.json')):
            if p.name.endswith('.findings.json'):
                continue
            try:
                rec = json.loads(p.read_text(encoding='utf-8'))
                records.append(rec)
            except Exception:
                continue
    if records:
        summary = write_run_summary(settings.artifact_root, settings, records)
        print('\n[E2E] 运行汇总: total=%s passed=%s failed=%s skipped=%s duration=%ss'
              % (summary['total'], summary['passed'], summary['failed'],
                 summary['skipped'], summary['duration_s']))
        print('[E2E] 汇总文件: %s' % (settings.artifact_root / 'summary.md'))
        print('[E2E] 已知基线命中: %s' % (', '.join(summary['known_issue_hits']) or '无'))
