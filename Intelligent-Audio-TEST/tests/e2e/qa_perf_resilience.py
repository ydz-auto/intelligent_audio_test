# -*- coding: utf-8 -*-
"""React 前端（localhost:15173）故障注入韧性矩阵（§7C，Playwright page.route）。

所有写接口（PUT /api/option/ 等）均在浏览器侧拦截并直接 fulfill/延迟，
绝不把写请求放行到真实后端；只读语义，不写库、不改生产代码。

硬门禁：--base 必须为回环地址且 <base>/health 的 database == intelligent_audio_test_test
（隔离栈；仅 SEC_ALLOW_SHARED_STACK=1 可绕过并告警）。先起隔离栈：
python docker/run_stack_iso.py up --name qa-perf-iso --offset 2800 --auth-mode dev

用法（仓库根目录）::

    UI_TEST_PASSWORD=... python tests/e2e/qa_perf_resilience.py --base http://127.0.0.1:10880

结果 JSON：tests/ui/artifacts/qa_perf/resilience.json（含失败截图文件名）。
"""
import argparse
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, PROJECT_ROOT)

from playwright.sync_api import sync_playwright  # noqa: E402

# ── 隔离门禁：仅本地回环 + 隔离测试库（性能/韧性/金丝雀脚本硬门禁）──────
LOOPBACK_HOSTS = {'localhost', '127.0.0.1', '::1'}
ALLOW_SHARED_STACK_ENV = 'SEC_ALLOW_SHARED_STACK'


def _isolated_db_name():
    try:
        from shared.constants.database import ISOLATED_TEST_DB_NAME
        return ISOLATED_TEST_DB_NAME
    except Exception:  # noqa: BLE001
        return 'intelligent_audio_test_test'


def _assert_loopback(url, label):
    from urllib.parse import urlparse
    host = (urlparse(url).hostname or '').lower()
    if host in LOOPBACK_HOSTS:
        return
    if os.environ.get(ALLOW_SHARED_STACK_ENV) == '1':
        print(f'[WARN][GATE] {label} 目标 {host} 非回环地址；已设置 {ALLOW_SHARED_STACK_ENV}=1 '
              '强制绕过，风险由操作者承担！', flush=True)
        return
    raise SystemExit(
        f'[GATE] 拒绝执行：{label} 目标地址 {url} 非本机回环地址（仅允许 localhost/127.0.0.1/::1）。'
        f'如确需访问非回环目标，请显式设置 {ALLOW_SHARED_STACK_ENV}=1（高风险）。')


def _assert_isolated_stack(base_url, label='目标栈'):
    """启动前硬门禁：目标仅限回环地址，且 /health.database == 隔离测试库。

    仅显式设置 SEC_ALLOW_SHARED_STACK=1 可绕过（输出 WARN，共享业务库上压测/
    故障注入风险由操作者承担）；默认拒绝，避免把负载或写入打向负责人业务库。
    """
    import json
    import urllib.request
    _assert_loopback(base_url, label)
    isolated = _isolated_db_name()
    health_url = base_url.rstrip('/') + '/health'
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    last_exc = None
    status, body = 0, {}
    for _attempt in range(2):  # 共享/高负载主机上 /health 偶尔 >8s，重试一次再判失败
        try:
            with opener.open(health_url, timeout=12) as resp:
                status = resp.status
                body = json.loads(resp.read().decode('utf-8'))
            last_exc = None
            break
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
    if last_exc is not None:
        raise SystemExit(
            f'[GATE] 拒绝执行：{label} {health_url} 不可达（{type(last_exc).__name__}: {last_exc}）。'
            '请先起隔离栈：`python docker/run_stack_iso.py up --name qa-perf-iso --offset 2800 '
            '--auth-mode dev` 或 `python stack.py up --test-db`。')
    db_name = body.get('database') if isinstance(body, dict) else None
    if status == 200 and db_name == isolated:
        return
    hint = ('`python docker/run_stack_iso.py up --name qa-perf-iso --offset 2800 --auth-mode dev` '
            '或 `python stack.py up --test-db`')
    if os.environ.get(ALLOW_SHARED_STACK_ENV) == '1':
        print(f'[WARN][GATE] {label} /health 显示 database={db_name!r}（非隔离库 {isolated!r}）；'
              f'已设置 {ALLOW_SHARED_STACK_ENV}=1 强制绕过，共享业务库上的压测/探测风险由操作者承担！',
              flush=True)
        return
    raise SystemExit(
        f'[GATE] 拒绝执行：{label} /health 显示 database={db_name!r}，要求隔离测试库 '
        f'{isolated!r}（共享业务库 intelligent_audio_test 禁止压测/写入/故障注入）。'
        f'请先起隔离栈：{hint}；仅显式设置 {ALLOW_SHARED_STACK_ENV}=1 可绕过（高风险）。')
# ── 隔离门禁结束 ──────────────────────────────────────────────────────

ART = os.path.join(PROJECT_ROOT, 'tests', 'ui', 'artifacts', 'qa_perf', 'resilience')
os.makedirs(ART, exist_ok=True)


def login(page, base, username, password):
    page.goto(base + '/login', wait_until='domcontentloaded')
    page.wait_for_selector('#username', timeout=20000)
    page.fill('#username', username)
    page.fill('#password', password)
    page.click("button[type='submit']")
    page.wait_for_url(lambda u: '/login' not in u.lower(), timeout=30000)
    page.wait_for_timeout(1000)


def page_summary(page):
    return page.evaluate(r"""
    () => {
      const text = document.body ? document.body.innerText : '';
      const visible = Array.from(document.querySelectorAll('button,[role=button],a[href]'))
        .filter(el => { const s = getComputedStyle(el); const r = el.getBoundingClientRect();
          return s.display !== 'none' && s.visibility !== 'hidden' && r.width > 0 && r.height > 0; })
        .map(el => (el.innerText || el.getAttribute('aria-label') || '').trim())
        .filter(Boolean);
      const retry = visible.filter(t => /重试|重新加载|再试|刷新重试/.test(t)).slice(0, 6);
      const errorish = /加载失败|请求失败|服务异常|服务暂时不可用|出错|错误|稍后重试|网络异常|请求过于频繁/.test(text);
      const loading = /加载中|正在加载/.test(text);
      const toasts = Array.from(document.querySelectorAll('[data-sonner-toast]')).map(t => t.innerText.trim().slice(0, 80));
      return { textLength: text.trim().length, retryButtons: retry, errorish, loading, toasts,
               bodyHead: text.trim().replace(/\s+/g, ' ').slice(0, 160) };
    }
    """)


def shot(page, name):
    path = os.path.join(ART, name)
    try:
        page.screenshot(path=path)
    except Exception:
        pass
    return os.path.basename(path)


def json_route(status, message):
    def handler(route):
        route.fulfill(status=status, content_type='application/json; charset=utf-8',
                      body=json.dumps({'success': False, 'code': status, 'message': message, 'data': None},
                                      ensure_ascii=False))
    return handler


def run_case(browser, base, name, setup, action, cleanup=None):
    ctx = browser.new_context(viewport={'width': 1440, 'height': 900})
    page = ctx.new_page()
    issues = []
    page.on('pageerror', lambda e: issues.append({'type': 'pageerror', 'text': str(e)[:200]}))
    page.on('console', lambda m: issues.append({'type': 'console.error', 'text': m.text[:200]})
            if m.type == 'error' else None)
    rec = {'case': name}
    try:
        login(page, base, USER, PASSWORD)
        if setup:
            setup(page, ctx)
        rec.update(action(page, ctx) or {})
    except Exception as exc:  # noqa: BLE001
        rec['error'] = f'{type(exc).__name__}: {exc}'[:250]
        rec['screenshot'] = shot(page, name + '_error.png')
    finally:
        rec['pageerrors'] = [i for i in issues if i['type'] == 'pageerror'][:4]
        rec['consoleErrors'] = [i for i in issues if i['type'] == 'console.error'][:4]
        try:
            ctx.close()
        except Exception:
            pass
    print('[resilience]', name, json.dumps(
        {k: v for k, v in rec.items() if k in ('ok', 'textLength', 'retryButtons', 'toasts',
                                              'errorish', 'requests', 'screenshot', 'error', 'notes')},
        ensure_ascii=False), flush=True)
    return rec


def case_429_tasks(browser, base):
    def setup(page, ctx):
        page.route(re.compile(r'/api/v1/tasks\?page=1&per_page=10'),
                   json_route(429, '请求过于频繁，请稍后重试'))

    def action(page, ctx):
        page.goto(base + '/tasks', wait_until='domcontentloaded')
        page.wait_for_timeout(3000)
        s = page_summary(page)
        out = {'textLength': s['textLength'], 'retryButtons': s['retryButtons'],
               'errorish': s['errorish'], 'loading': s['loading'], 'bodyHead': s['bodyHead']}
        out['screenshot'] = shot(page, '429_tasks_list.png')
        out['ok'] = s['textLength'] > 100 and s['errorish'] and bool(s['retryButtons'])
        # 解除故障并重试
        page.unroute(re.compile(r'/api/v1/tasks\?page=1&per_page=10'))
        retried = False
        if s['retryButtons']:
            try:
                page.get_by_role('button', name=re.compile('重试|重新加载|再试')).first.click(timeout=3000)
                retried = True
            except Exception:
                retried = False
        if not retried:
            page.reload(wait_until='domcontentloaded')
        page.wait_for_timeout(2500)
        txt = page.evaluate("() => document.body.innerText")
        out['retry_recovered'] = len(txt.strip()) > 100 and '请求过于频繁' not in txt
        out['retry_clicked'] = retried
        return out
    return run_case(browser, base, '429_tasks_list', setup, action)


def case_429_dashboard(browser, base):
    def setup(page, ctx):
        page.route(re.compile(r'/api/v1/home/stats/(summary|details)'),
                   json_route(429, '请求过于频繁，请稍后重试'))

    def action(page, ctx):
        page.goto(base + '/dashboard', wait_until='domcontentloaded')
        page.wait_for_timeout(3000)
        s = page_summary(page)
        out = {'textLength': s['textLength'], 'retryButtons': s['retryButtons'],
               'errorish': s['errorish'], 'bodyHead': s['bodyHead']}
        out['screenshot'] = shot(page, '429_dashboard_stats.png')
        out['ok'] = s['textLength'] > 100 and (s['errorish'] or bool(s['retryButtons']))
        return out
    return run_case(browser, base, '429_dashboard_status_init', setup, action)


def case_503_algorithm_config(browser, base):
    def setup(page, ctx):
        page.route(re.compile(r'/api/v1/algorithm/definitions'),
                   json_route(503, '服务暂时不可用'))

    def action(page, ctx):
        page.goto(base + '/AlgorithmConfig', wait_until='domcontentloaded')
        page.wait_for_timeout(3000)
        s = page_summary(page)
        out = {'textLength': s['textLength'], 'retryButtons': s['retryButtons'],
               'errorish': s['errorish'], 'bodyHead': s['bodyHead']}
        out['screenshot'] = shot(page, '503_algorithm_config.png')
        out['ok'] = s['textLength'] > 50 and s['errorish']
        return out
    return run_case(browser, base, '503_algorithm_config', setup, action)


def case_502_testcases_list(browser, base):
    def setup(page, ctx):
        page.route(re.compile(r'/api/v1/testcases\?page=1'),
                   json_route(502, '网关错误'))

    def action(page, ctx):
        page.goto(base + '/testcases', wait_until='domcontentloaded')
        page.wait_for_timeout(3000)
        s = page_summary(page)
        out = {'textLength': s['textLength'], 'retryButtons': s['retryButtons'],
               'errorish': s['errorish'], 'bodyHead': s['bodyHead']}
        out['screenshot'] = shot(page, '502_testcases_list.png')
        out['ok'] = s['textLength'] > 100 and s['errorish']
        return out
    return run_case(browser, base, '502_testcases_list', setup, action)


def case_503_dirty_form(browser, base):
    state = {'puts': 0}

    def setup(page, ctx):
        def handler(route):
            if route.request.method == 'PUT':
                state['puts'] += 1
                route.fulfill(status=503, content_type='application/json; charset=utf-8',
                              body=json.dumps({'success': False, 'code': 503,
                                               'message': '服务暂时不可用', 'data': None},
                                              ensure_ascii=False))
            else:
                route.continue_()
        page.route(re.compile(r'/api/option/'), handler)

    def action(page, ctx):
        page.goto(base + '/system-settings/site', wait_until='domcontentloaded')
        page.wait_for_selector('#site-name', timeout=15000)
        page.wait_for_timeout(800)
        baseline = page.input_value('#site-name')
        dirty_val = 'qa_perf_unsaved_%d' % int(time.time())
        page.fill('#site-name', dirty_val)
        page.wait_for_timeout(300)
        save_btn = page.get_by_role('button', name=re.compile('保存更改|保存中'))
        enabled_before = save_btn.is_enabled()
        save_btn.click(timeout=5000)
        page.wait_for_timeout(1500)
        after_val = page.input_value('#site-name')
        s = page_summary(page)
        out = {'dirty_before_save': baseline != dirty_val, 'save_enabled_when_dirty': enabled_before,
               'input_retained_after_503': after_val == dirty_val,
               'toasts': s['toasts'], 'puts': state['puts'],
               'save_enabled_after_error': save_btn.is_enabled(),
               'bodyHead': s['bodyHead']}
        out['screenshot'] = shot(page, '503_site_form_unsaved.png')
        out['ok'] = (out['save_enabled_when_dirty'] and out['input_retained_after_503']
                     and (bool(s['toasts']) or s['errorish']))
        # 重置（无写请求）
        try:
            page.get_by_role('button', name='重置').click(timeout=3000)
            page.wait_for_timeout(500)
            out['reset_restored'] = page.input_value('#site-name') == baseline
        except Exception as exc:  # noqa: BLE001
            out['reset_restored'] = f'err:{str(exc)[:60]}'
        out['puts_total'] = state['puts']
        return out
    return run_case(browser, base, '503_site_form_unsaved_preserved', setup, action)


def case_slow_submit_dedup(browser, base):
    state = {'puts': 0, 'pending': []}

    def setup(page, ctx):
        def handler(route):
            if route.request.method == 'PUT':
                state['puts'] += 1
                state['pending'].append(route)  # 挂起不响应，模拟慢接口（不阻塞同步事件泵）
            else:
                route.continue_()
        page.route(re.compile(r'/api/option/'), handler)

    def action(page, ctx):
        page.goto(base + '/system-settings/site', wait_until='domcontentloaded')
        page.wait_for_selector('#site-name', timeout=15000)
        page.wait_for_timeout(800)
        page.fill('#site-name', 'qa_perf_slow_%d' % int(time.time()))
        page.wait_for_timeout(300)
        save_btn = page.get_by_role('button', name=re.compile('保存更改|保存中'))
        t0 = time.perf_counter()
        save_btn.click(timeout=5000)
        page.wait_for_timeout(400)
        disabled_during = not save_btn.is_enabled()
        loading_text = save_btn.inner_text().strip()
        # 尝试二次点击（若仍可点则会触发第二次请求）
        if save_btn.is_enabled():
            try:
                save_btn.click(timeout=800)
            except Exception:
                pass
            page.wait_for_timeout(300)
        pending_count_while_slow = len(state['pending'])
        # 放行挂起的写请求（浏览器侧伪造 200，真实后端零写入）
        for r in state['pending']:
            try:
                r.fulfill(status=200, content_type='application/json; charset=utf-8',
                          body=json.dumps({'success': True, 'code': 200, 'message': 'ok',
                                           'data': None}, ensure_ascii=False))
            except Exception:
                pass
        page.wait_for_timeout(1200)
        elapsed = round((time.perf_counter() - t0) * 1000)
        s = page_summary(page)
        out = {'disabled_during_slow': disabled_during, 'button_text_during': loading_text,
               'put_requests': state['puts'], 'pending_while_slow': pending_count_while_slow,
               'elapsed_ms': elapsed, 'toasts': s['toasts'],
               'zero_duplicate_submit': state['puts'] == 1}
        out['screenshot'] = shot(page, 'slow_site_form_submit.png')
        out['ok'] = out['zero_duplicate_submit'] and disabled_during
        return out
    return run_case(browser, base, 'slow_submit_zero_duplicate', setup, action)


def case_slow_filter_tabs(browser, base):
    state = {'pending': [], 'all': [], 'failed': []}

    def setup(page, ctx):
        page.on('requestfailed', lambda req: state['failed'].append(
            {'url': req.url.replace(base, '')[:110], 'err': (req.failure or '')[:80]}))

        def handler(route):
            url = route.request.url
            state['all'].append(url.replace(base, '')[:130])
            try:
                resp = route.fetch()  # 立即取真实只读响应体，挂起不返回给页面
                state['pending'].append((route, resp))
            except Exception as exc:  # noqa: BLE001
                state['failed'].append({'url': url[:100], 'err': str(exc)[:80]})
                try:
                    route.continue_()
                except Exception:
                    pass
        page.route(re.compile(r'/api/v1/reports\?page=1'), handler)

    def action(page, ctx):
        page.goto(base + '/report-center', wait_until='domcontentloaded')
        page.wait_for_timeout(3000)
        # 点击「任务报告」页签（触发被挂起的第一笔列表请求），随后快速切到「对比报告」
        clicked = False
        try:
            page.get_by_role('button', name=re.compile('任务报告')).first.click(timeout=4000)
            clicked = True
        except Exception:
            pass
        page.wait_for_timeout(500)
        pending_after_first = len(state['pending'])
        during = page_summary(page)
        try:
            page.get_by_role('button', name=re.compile('对比报告')).first.click(timeout=4000)
        except Exception:
            pass
        page.wait_for_timeout(1200)
        mid = page_summary(page)
        aborted_after_switch = len(state['failed'])
        # 切 Tab 之后才放行第一笔（旧）响应，验证过期响应不会把界面改回旧 Tab / 错误态
        for route, resp in state['pending']:
            try:
                route.fulfill(response=resp)
            except Exception as exc:  # noqa: BLE001
                state['failed'].append({'url': 'fulfill', 'err': str(exc)[:80]})
        page.wait_for_timeout(1200)
        end = page_summary(page)
        active = page.evaluate(r"""
        () => Array.from(document.querySelectorAll('button,[role=tab]'))
          .filter(el => (el.getAttribute('aria-selected') === 'true' || el.getAttribute('data-active') === 'true'
                         || /bg-primary|text-primary/.test(String(el.className))))
          .map(el => el.innerText.trim().replace(/\s+/g, ' ').slice(0, 30)).slice(0, 6)
        """)
        out = {'tab_clicked': clicked, 'delayed_requests': len(state['pending']),
               'pending_after_first': pending_after_first,
               'aborted_after_switch': aborted_after_switch,
               'loading_seen': during['loading'],
               'errorish_mid': mid['errorish'], 'errorish_end': end['errorish'],
               'text_length_end': end['textLength'], 'active_buttons': active,
               'request_urls': state['all'][:8], 'failed': state['failed'][:4]}
        out['screenshot'] = shot(page, 'slow_filter_rapid_tabs.png')
        out['ok'] = end['textLength'] > 100 and not end['errorish']
        return out
    return run_case(browser, base, 'slow_filter_rapid_tab_switch', setup, action)


def case_third_party_blocked(browser, base):
    state = {'blocked': []}

    def setup(page, ctx):
        def handler(route):
            url = route.request.url
            if url.startswith('http://localhost') or url.startswith('http://127.0.0.1') or url.startswith('data:') or url.startswith('blob:'):
                route.continue_()
            else:
                state['blocked'].append(url[:160])
                route.abort()
        page.route(re.compile(r'^https?://'), handler)

    def action(page, ctx):
        page.goto(base + '/dashboard', wait_until='domcontentloaded')
        page.wait_for_timeout(3000)
        s = page_summary(page)
        out = {'blocked_external_requests': state['blocked'][:10],
               'blocked_count': len(state['blocked']),
               'textLength': s['textLength'], 'errorish': s['errorish'],
               'bodyHead': s['bodyHead']}
        out['screenshot'] = shot(page, 'third_party_blocked.png')
        out['ok'] = s['textLength'] > 100
        return out
    return run_case(browser, base, 'third_party_cdn_unavailable', setup, action)


def main():
    global USER, PASSWORD
    ap = argparse.ArgumentParser()
    ap.add_argument('--base', default='http://localhost:15173')
    ap.add_argument('--username', default=os.environ.get('UI_TEST_USERNAME', 'admin'))
    ap.add_argument('--password', default=os.environ.get('UI_TEST_PASSWORD', ''))
    ap.add_argument('--report', default=os.path.join(PROJECT_ROOT, 'tests', 'ui', 'artifacts',
                                                     'qa_perf', 'resilience.json'))
    args = ap.parse_args()
    global base, USER, PASSWORD
    base = args.base.rstrip('/')
    _assert_isolated_stack(base, '前端/网关')
    USER = args.username
    PASSWORD = args.password
    os.makedirs(ART, exist_ok=True)
    results = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        for fn in (case_429_tasks, case_429_dashboard, case_503_algorithm_config,
                   case_502_testcases_list, case_503_dirty_form, case_slow_submit_dedup,
                   case_slow_filter_tabs, case_third_party_blocked):
            results.append(fn(browser, base))
        browser.close()
    with open(args.report, 'w', encoding='utf-8') as fh:
        json.dump(results, fh, ensure_ascii=False, indent=2)
    passed = sum(1 for r in results if r.get('ok'))
    print(f'\n=== RESILIENCE MATRIX {passed}/{len(results)} PASS ===')
    for r in results:
        print(f'{r["case"]:36s} {"PASS" if r.get("ok") else "FAIL"}  '
              f'text={r.get("textLength")} retry={r.get("retryButtons")} toasts={r.get("toasts")}')
    print('REPORT', args.report)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
