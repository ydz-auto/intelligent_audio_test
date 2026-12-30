# -*- coding: utf-8 -*-
"""React 前端（localhost:15173）故障注入韧性矩阵（§7C，Playwright page.route）。

所有写接口均在浏览器侧拦截：/api/option/ 的任意非 GET 请求一律 fulfill/挂起，
其余非 GET 请求由兜底路由 abort，绝不把写请求放行到真实后端；只读语义，不写库、不改生产代码。

硬门禁（默认 fail-closed）：--base 必须为回环地址且 <base>/health 的 database ==
intelligent_audio_test_test（隔离栈）；开关与安全套件同口径（取值 1/true/yes/on）：
SEC_ALLOW_SHARED_STACK 放行共享库、SEC_ALLOW_NON_LOOPBACK 放行非回环（均告警）。先起隔离栈：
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
sys.path.insert(0, os.path.join(PROJECT_ROOT, 'tests', 'perf'))

from playwright.sync_api import sync_playwright  # noqa: E402

from stack_guard import assert_isolated_stack  # noqa: E402

ART = os.path.join(PROJECT_ROOT, 'tests', 'ui', 'artifacts', 'qa_perf', 'resilience')

#: 统计徽章行（ReportStatsRow）专属选择器：其按钮带 title「统计随当前关键词/收藏/
#: 回收站筛选收缩，点击徽章快速筛选」，避免命中 ReportHero 的同名类型 chip。
STATS_BADGE_SELECTOR = "button[aria-pressed][title*='统计随当前关键词']"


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
        os.makedirs(ART, exist_ok=True)
        page.screenshot(path=path)
    except Exception:
        pass
    return os.path.basename(path)


def report_filter_snapshot(page):
    """报告中心列表筛选 UI 快照：URL 筛选参数 + 统计徽章选中态 + 主区文本。"""
    return page.evaluate(r"""
    () => ({
      href: location.pathname + location.search,
      badges: Array.from(document.querySelectorAll("button[aria-pressed][title*='统计随当前关键词']"))
        .map(b => ({label: (b.innerText || '').trim().replace(/\s+/g, ' ').slice(0, 24),
                    pressed: b.getAttribute('aria-pressed') === 'true'})),
      mainText: (((document.querySelector('main') || {}).innerText) || document.body.innerText || '')
        .replace(/\s+/g, ' ').slice(0, 1200),
      listText: ((document.querySelector('table') || {}).innerText || '')
        .replace(/\s+/g, ' ').slice(0, 800),
    })
    """)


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
        # 错误态可能经历前端重试/慢响应才出现：轮询等待错误文案或重试按钮，最多 15s
        wait_ms = 0
        s = page_summary(page)
        while wait_ms < 15000 and not (s['errorish'] or s['retryButtons']):
            page.wait_for_timeout(250)
            wait_ms += 250
            s = page_summary(page)
        out = {'textLength': s['textLength'], 'retryButtons': s['retryButtons'],
               'errorish': s['errorish'], 'error_state_wait_ms': wait_ms,
               'bodyHead': s['bodyHead']}
        out['screenshot'] = shot(page, '502_testcases_list.png')
        out['ok'] = s['textLength'] > 100 and s['errorish']
        return out
    return run_case(browser, base, '502_testcases_list', setup, action)


def case_503_dirty_form(browser, base):
    state = {'puts': 0, 'methods': [], 'fulfilled_503': 0, 'responses': [],
             'other_writes': 0, 'other_write_urls': []}

    def setup(page, ctx):
        page.on('response', lambda resp: state['responses'].append(resp.status)
                if '/api/option/' in resp.url
                and resp.request.method not in ('GET', 'HEAD', 'OPTIONS') else None)

        def fallback(route):
            req = route.request
            if req.method in ('GET', 'HEAD', 'OPTIONS'):
                route.continue_()
                return
            state['other_writes'] += 1
            state['other_write_urls'].append(f'{req.method} {req.url[:120]}')
            try:
                route.abort()
            except Exception:  # noqa: BLE001
                pass

        def handler(route):
            req = route.request
            if req.method in ('GET', 'HEAD', 'OPTIONS'):
                route.continue_()
                return
            # 任意非 GET 写请求一律浏览器侧拦截，绝不 continue 到真实后端
            state['puts'] += 1
            state['methods'].append(req.method)
            state['fulfilled_503'] += 1
            try:
                route.fulfill(status=503, content_type='application/json; charset=utf-8',
                              body=json.dumps({'success': False, 'code': 503,
                                               'message': '服务暂时不可用', 'data': None},
                                              ensure_ascii=False))
            except Exception:  # noqa: BLE001
                pass
        page.route(re.compile(r'^https?://'), fallback)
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
        responses = list(state['responses'])
        out = {'dirty_before_save': baseline != dirty_val,
               'save_enabled_when_dirty': enabled_before,
               'input_retained_after_503': after_val == dirty_val,
               'toasts': s['toasts'], 'puts': state['puts'],
               'methods': state['methods'],
               'fulfilled_503': state['fulfilled_503'],
               'option_write_responses': responses,
               'response_503_seen': 503 in responses,
               'other_writes': state['other_writes'],
               'other_write_urls': state['other_write_urls'][:3],
               'save_enabled_after_error': save_btn.is_enabled(),
               'bodyHead': s['bodyHead']}
        out['screenshot'] = shot(page, '503_site_form_unsaved.png')
        out['ok'] = bool(
            out['save_enabled_when_dirty'] and out['input_retained_after_503']
            and (bool(s['toasts']) or s['errorish'])
            and out['puts'] == 1 and out['fulfilled_503'] == 1
            and out['response_503_seen'] and out['other_writes'] == 0)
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
    state = {'puts': 0, 'methods': [], 'pending': [],
             'other_writes': 0, 'other_write_urls': []}

    def setup(page, ctx):
        def fallback(route):
            req = route.request
            if req.method in ('GET', 'HEAD', 'OPTIONS'):
                route.continue_()
                return
            state['other_writes'] += 1
            state['other_write_urls'].append(f'{req.method} {req.url[:120]}')
            try:
                route.abort()
            except Exception:  # noqa: BLE001
                pass

        def handler(route):
            req = route.request
            if req.method in ('GET', 'HEAD', 'OPTIONS'):
                route.continue_()
                return
            # 任意非 GET 写请求一律挂起（不 continue / 不 fetch），稍后浏览器侧伪造 200
            state['puts'] += 1
            state['methods'].append(req.method)
            state['pending'].append(route)
        page.route(re.compile(r'^https?://'), fallback)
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
            except Exception:  # noqa: BLE001
                pass
            page.wait_for_timeout(300)
        pending_count_while_slow = len(state['pending'])
        # 放行挂起的写请求（浏览器侧伪造 200，真实后端零写入）
        for r in state['pending']:
            try:
                r.fulfill(status=200, content_type='application/json; charset=utf-8',
                          body=json.dumps({'success': True, 'code': 200, 'message': 'ok',
                                           'data': None}, ensure_ascii=False))
            except Exception:  # noqa: BLE001
                pass
        page.wait_for_timeout(1200)
        elapsed = round((time.perf_counter() - t0) * 1000)
        s = page_summary(page)
        out = {'disabled_during_slow': disabled_during, 'button_text_during': loading_text,
               'put_requests': state['puts'], 'puts': state['puts'],
               'methods': state['methods'],
               'pending_while_slow': pending_count_while_slow,
               'other_writes': state['other_writes'],
               'other_write_urls': state['other_write_urls'][:3],
               'elapsed_ms': elapsed, 'toasts': s['toasts'],
               'zero_duplicate_submit': state['puts'] == 1}
        out['screenshot'] = shot(page, 'slow_site_form_submit.png')
        out['ok'] = bool(
            out['zero_duplicate_submit'] and out['put_requests'] == 1
            and out['puts'] == 1 and pending_count_while_slow == 1
            and out['other_writes'] == 0 and disabled_during)
        return out
    return run_case(browser, base, 'slow_submit_zero_duplicate', setup, action)


def case_slow_filter_quick_filter(browser, base):
    """慢「对比报告」筛选 + 快速切回「全部报告」。

    现状报告中心为单一列表视图（挂载即请求 GET /api/v1/reports?page=1 全量）。
    「对比报告」是统计徽章快速筛选（aria-pressed 按钮，写 type=comparison →
    report_type=comparison）。断言：
    - 仅对 report_type=comparison 的列表请求 fetch 并挂起（首屏全量请求直接放行）；
    - 点击统计徽章行内「对比报告」真实触发并挂起该请求（clicked/delayed_requests/pending>0）；
    - 快速点统计徽章行内「全部报告」后 URL/徽章/主区回到全部报告（回切可能复用首屏
      React Query 缓存，不强求新网络请求）；
    - 当前 use-report-list.ts 的 queryFn 无 AbortSignal，不做「请求被取消」假设；
      切换完成后放行旧对比响应，断言界面不回写（before→fulfill→after 的
      href/徽章/mainText 完全一致）；
    - 以上全部纳入 ok。
    """
    state = {'held': [], 'seen': [], 'failed': [], 'delayed': 0, 'initial_all_done': False,
             'counts_done': False, 'fulfilled': 0}

    def setup(page, ctx):
        page.on('requestfailed', lambda req: state['failed'].append(
            {'url': req.url.replace(base, '')[:120], 'err': (req.failure or '')[:80]}))
        def on_response(resp):
            if '/api/v1/reports?page=1' in resp.url and 'report_type=comparison' not in resp.url:
                state['initial_all_done'] = True
            elif '/api/v1/reports/tab-counts' in resp.url:
                state['counts_done'] = True
        page.on('response', on_response)

        def handler(route):
            url = route.request.url
            state['seen'].append(url.replace(base, '')[:160])
            # 只挂起「对比报告」筛选请求；首屏全量/其它列表请求直接放行
            if 'report_type=comparison' in url and not state['held']:
                state['delayed'] += 1
                try:
                    resp = route.fetch()  # 立即取真实只读响应体，挂起不返回给页面
                    state['held'].append((route, resp, url))
                except Exception as exc:  # noqa: BLE001
                    state['failed'].append({'url': url[:100], 'err': str(exc)[:80]})
                    try:
                        route.continue_()
                    except Exception:  # noqa: BLE001
                        pass
            else:
                route.continue_()
        page.route(re.compile(r'/api/v1/reports\?page=1'), handler)

    def action(page, ctx):
        page.goto(base + '/report-center', wait_until='domcontentloaded')
        # 等首屏全量列表与 tab-counts 响应均落地（两者均由 handler 直接放行），保证
        # 后续主区文本对比不受首屏/计数慢响应干扰；高负载主机最多等 20s。
        deadline0 = time.time() + 20
        while not (state['initial_all_done'] and state['counts_done']) and time.time() < deadline0:
            page.wait_for_timeout(150)
        page.wait_for_timeout(1200)
        clicked = False
        click_err = ''
        try:
            badge_cmp = page.locator(STATS_BADGE_SELECTOR).filter(has_text='对比报告').first
            badge_cmp.wait_for(state='visible', timeout=15000)
            badge_cmp.click(timeout=5000)
            clicked = True
        except Exception as exc:  # noqa: BLE001
            click_err = f'{type(exc).__name__}: {exc}'[:140]
        # 同步 Playwright 需 wait_for_timeout 驱动网络事件泵，等对比报告请求被挂起
        deadline = time.time() + 8
        while not state['held'] and time.time() < deadline:
            page.wait_for_timeout(150)
        pending_after_first = len(state['held'])
        held_urls = [u for _, _, u in state['held']]
        first_url_has_comparison = bool(held_urls) and all(
            'report_type=comparison' in u for u in held_urls)
        during = page_summary(page)
        during_ui = report_filter_snapshot(page)

        final_clicked = False
        final_click_err = ''
        try:
            badge_all = page.locator(STATS_BADGE_SELECTOR).filter(has_text='全部报告').first
            badge_all.click(timeout=5000)
            final_clicked = True
        except Exception as exc:  # noqa: BLE001
            final_click_err = f'{type(exc).__name__}: {exc}'[:140]
        # 等回切到「全部报告」生效（URL 不再带 type=comparison；回切可能复用首屏
        # React Query 缓存而不发新请求，因此按 UI/URL 判定而非按 seen 计数）
        deadline = time.time() + 6
        switched_back = False
        while time.time() < deadline:
            try:
                cur = page.evaluate(
                    "() => ({href: location.pathname + location.search,"
                    " all_pressed: !!Array.from(document.querySelectorAll("
                    "\"button[aria-pressed][title*='统计随当前关键词']\"))"
                    ".find(b => (b.innerText || '').includes('全部报告')"
                    " && b.getAttribute('aria-pressed') === 'true')})")
            except Exception:  # noqa: BLE001
                cur = {'href': '', 'all_pressed': False}
            if 'type=comparison' not in cur['href'] and cur['all_pressed']:
                switched_back = True
                break
            page.wait_for_timeout(150)
        page.wait_for_timeout(1200)
        before = report_filter_snapshot(page)

        # 回切完成后再放行被挂起的旧「对比报告」响应：验证不会回写界面
        fulfill_errors = []
        for route, resp, url in state['held']:
            try:
                route.fulfill(response=resp)
                state['fulfilled'] += 1
            except Exception as exc:  # noqa: BLE001
                fulfill_errors.append(f'{type(exc).__name__}: {exc}'[:80])
                state['failed'].append({'url': 'fulfill', 'err': str(exc)[:80]})
        page.wait_for_timeout(1200)
        after = report_filter_snapshot(page)
        end = page_summary(page)

        # 当前 use-report-list.ts 的 queryFn 无 AbortSignal，不做「请求被取消」假设；
        # 切换完成拍 before 快照 → 放行旧对比响应 → 拍 after，断言 href/badges/mainText
        # 完全不变（旧响应不回写界面）。
        before_badges = [b['pressed'] for b in before['badges']]
        after_badges = [b['pressed'] for b in after['badges']]
        stale_ui_changed = (
            after['href'] != before['href']
            or after_badges != before_badges
            or after['mainText'] != before['mainText'])
        stale_ui_unchanged = not stale_ui_changed
        fulfilled_ok = state['fulfilled'] == len(state['held']) and state['fulfilled'] >= 1
        final_filter_ok = bool(
            'type=comparison' not in after['href']
            and any(b['label'].startswith('全部报告') and b['pressed']
                    for b in after['badges'])
            and not any(b['label'].startswith('对比报告') and b['pressed']
                        for b in after['badges']))

        out = {'clicked': clicked, 'final_clicked': final_clicked,
               'click_error': click_err, 'final_click_error': final_click_err,
               'delayed_requests': state['delayed'],
               'pending_after_first': pending_after_first,
               'held_urls': held_urls[:3],
               'first_url_has_comparison': first_url_has_comparison,
               'switched_back': switched_back,
               'counts_done': state['counts_done'],
               'aborted_after_switch': len(state['failed']) > 0,
               'fulfilled': state['fulfilled'],
               'fulfilled_ok': fulfilled_ok,
               'fulfill_errors': fulfill_errors[:3],
               'stale_ui_changed': stale_ui_changed,
               'stale_response_not_overwritten': stale_ui_unchanged,
               'final_filter_ok': final_filter_ok,
               'loading_seen': during['loading'],
               'errorish_mid': during['errorish'], 'errorish_end': end['errorish'],
               'text_length_end': end['textLength'],
               'initial_all_done': state['initial_all_done'],
               'during_badges': during_ui['badges'],
               'final_badges': after['badges'], 'final_href': after['href'],
               'request_urls': state['seen'][:8], 'failed': state['failed'][:4]}
        out['screenshot'] = shot(page, 'slow_filter_quick_filter.png')
        out['ok'] = bool(
            clicked and final_clicked and switched_back
            and out['delayed_requests'] > 0 and pending_after_first > 0
            and first_url_has_comparison and final_filter_ok
            and fulfilled_ok and stale_ui_unchanged
            and end['textLength'] > 100 and not end['errorish'])
        return out
    return run_case(browser, base, 'slow_filter_quick_filter_switch', setup, action)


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
    assert_isolated_stack(base, '前端/网关')
    USER = args.username
    PASSWORD = args.password
    os.makedirs(ART, exist_ok=True)
    results = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        for fn in (case_429_tasks, case_429_dashboard, case_503_algorithm_config,
                   case_502_testcases_list, case_503_dirty_form, case_slow_submit_dedup,
                   case_slow_filter_quick_filter, case_third_party_blocked):
            results.append(fn(browser, base))
        browser.close()
    if args.report:
        os.makedirs(os.path.dirname(os.path.abspath(args.report)), exist_ok=True)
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
