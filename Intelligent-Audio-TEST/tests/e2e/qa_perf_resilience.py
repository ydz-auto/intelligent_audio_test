# -*- coding: utf-8 -*-
"""React 前端（localhost:15173）故障注入韧性矩阵（§7C，Playwright page.route）。

所有写接口均在浏览器侧拦截：/api/option/ 的任意非 GET 请求一律 fulfill/挂起，
其余非 GET 请求由兜底路由 abort，绝不把写请求放行到真实后端；只读语义，不写库、不改生产代码。

硬门禁（默认 fail-closed，口径同 tests/security/stack_guard.py 新口径）：--base host 默认
仅限回环地址（localhost / localhost.localdomain / 127.0.0.0/8 / ::1）且
<base>/health 的 database == intelligent_audio_test_test（隔离栈）；共享业务库
永不豁免（SEC_ALLOW_SHARED_STACK 已废止、不再读取）；仅 SEC_ALLOW_NON_LOCAL_HOST
（1/true/yes/on）可放宽 host 校验且数据库隔离仍强制（告警）。先起隔离栈：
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

#: 统计徽章行（ReportStatsRow）稳定定位：前端 883cf52be 起根节点（含加载骨架态）带
#: data-slot="report-stats-row"，四枚统计徽章按钮带 data-slot="report-stats-badge"
#: （保留 aria-pressed/title）。加载骨架态下只有根节点、没有徽章按钮，需等待四枚徽章
#: 渲染完成后再快照/点击。不要裸用 button[aria-pressed]：reports 页的
#: report-filter-toolbar（视图切换）、report-hero（类型/状态 chips）、
#: generate-report-dialog、report-compare-dialog 也有 aria-pressed 按钮会误命中。
STATS_BADGE_ROW_SELECTOR = '[data-slot="report-stats-row"]'
STATS_BADGE_SELECTOR = (
    '[data-slot="report-stats-row"] [data-slot="report-stats-badge"]'
)
STATS_BADGE_COUNT = 4


def wait_stats_badges_ready(page, timeout=15000):
    """等待统计徽章行渲染完成：根节点存在且四枚 data-slot 徽章按钮全部出现。"""
    page.wait_for_function(
        """([rowSel, badgeSel, count]) => {
          const row = document.querySelector(rowSel);
          return !!row && row.querySelectorAll(badgeSel).length === count;
        }""",
        arg=[STATS_BADGE_ROW_SELECTOR, STATS_BADGE_SELECTOR, STATS_BADGE_COUNT],
        timeout=timeout,
    )


def stats_badge_locator(page, label):
    """返回统计徽章行内文案为 label 的徽章按钮 locator（data-slot 定位）。"""
    return page.locator(STATS_BADGE_SELECTOR).filter(has_text=label).first


def login(page, base, username, password):
    # 高负载隔离主机上首屏/登录可能较慢：放宽导航与登录等待，避免环境抖动误判
    page.goto(base + '/login', wait_until='domcontentloaded', timeout=60000)
    page.wait_for_selector('#username', timeout=45000)
    page.fill('#username', username)
    page.fill('#password', password)
    page.click("button[type='submit']")
    page.wait_for_url(lambda u: '/login' not in u.lower(), timeout=45000)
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
    """报告中心列表筛选 UI 快照：URL 筛选参数 + 统计徽章行选中态 + 主区文本。

    徽章行按 data-slot 定位（report-stats-row / report-stats-badge），不误命中其它
    aria-pressed 按钮；加载骨架态仅根节点无徽章，调用前先 wait_stats_badges_ready。
    """
    return page.evaluate(
        r"""([rowSel, badgeSel]) => {
          const statsRow = document.querySelector(rowSel);
          const badges = statsRow
            ? Array.from(statsRow.querySelectorAll(badgeSel))
                .map(b => ({label: (b.innerText || '').trim().replace(/\s+/g, ' ').slice(0, 24),
                            pressed: b.getAttribute('aria-pressed') === 'true'}))
            : [];
          return {
            href: location.pathname + location.search,
            badges,
            mainText: (((document.querySelector('main') || {}).innerText) || document.body.innerText || '')
              .replace(/\s+/g, ' ').slice(0, 1200),
            listText: ((document.querySelector('table') || {}).innerText || '')
              .replace(/\s+/g, ' ').slice(0, 800),
          };
        }""",
        [STATS_BADGE_ROW_SELECTOR, STATS_BADGE_SELECTOR],
    )


def json_route(status, message):
    def handler(route):
        route.fulfill(status=status, content_type='application/json; charset=utf-8',
                      body=json.dumps({'success': False, 'code': status, 'message': message, 'data': None},
                                      ensure_ascii=False))
    return handler

def inject_marker_report(body_text, marker):
    """在报告列表响应体中注入一条唯一标记报告（name/task_name=marker, type=comparison）。

    用于隔离栈空库（0 报告）时仍可区分「旧响应回写界面」：若旧对比响应被写入当前
    全部报告视图，界面会出现标记报告并改变 mainText。兼容网关信封
    {success, code, data:{items,...}}、裸 {items,...} 与裸列表。返回
    (mutated_body_text, injected)。
    """
    try:
        payload = json.loads(body_text)
    except Exception:  # noqa: BLE001
        return body_text, False
    default_data = {'items': [], 'total': 0, 'page': 1, 'per_page': 20, 'pages': 0}
    container = None
    if isinstance(payload, dict):
        data = payload.get('data')
        if isinstance(data, dict) and isinstance(data.get('items'), list):
            container = data
        elif 'items' in payload and isinstance(payload.get('items'), list):
            container = payload
        else:
            container = default_data
            if 'data' in payload:
                payload['data'] = container
            else:
                payload = {'success': True, 'code': 0, 'message': '', 'data': container}
    elif isinstance(payload, list):
        container = dict(default_data, items=list(payload), total=len(payload))
        payload = {'success': True, 'code': 0, 'message': '', 'data': container}
    if container is None:
        return body_text, False
    items = list(container.get('items') or [])
    template = items[0] if items and isinstance(items[0], dict) else None
    if template is not None:
        marker_item = dict(template)
        marker_item['name'] = marker
        marker_item['task_name'] = marker
        marker_item['type'] = 'comparison'
        try:
            marker_item['id'] = int(template.get('id') or 0) + 900000000
        except Exception:  # noqa: BLE001
            marker_item['id'] = 990000001
    else:
        marker_item = {
            'id': 990000001, 'name': marker, 'type': 'comparison', 'task_id': 0,
            'task_name': marker,
            'summary': {'total_cases': 1, 'completed_cases': 1, 'failed_cases': 0,
                        'pass_rate': 100.0},
            'status': 'published', 'created_at': '2026-12-30T00:00:00',
            'is_favorite': False,
        }
    container['items'] = [marker_item] + items
    try:
        total = int(container.get('total') or 0) + 1
        container['total'] = total
        per_page = int(container.get('per_page') or 20) or 20
        container['pages'] = max(1, (total + per_page - 1) // per_page)
    except Exception:  # noqa: BLE001
        pass
    try:
        return json.dumps(payload, ensure_ascii=False), True
    except Exception:  # noqa: BLE001
        return body_text, False


def run_case(browser, base, name, setup, action, cleanup=None):
    ctx = browser.new_context(viewport={'width': 1440, 'height': 900})
    page = ctx.new_page()
    page.set_default_timeout(30000)
    page.set_default_navigation_timeout(60000)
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
        # 429 错误态可能在慢响应/重试后出现：轮询等待错误文案或重试按钮，最多 12s
        wait_ms = 0
        s = page_summary(page)
        while wait_ms < 12000 and not (s['errorish'] or s['retryButtons']):
            page.wait_for_timeout(300)
            wait_ms += 300
            s = page_summary(page)
        out = {'textLength': s['textLength'], 'retryButtons': s['retryButtons'],
               'errorish': s['errorish'], 'loading': s['loading'],
               'error_state_wait_ms': wait_ms, 'bodyHead': s['bodyHead']}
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
        page.wait_for_selector('#site-name', timeout=30000)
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
        page.wait_for_selector('#site-name', timeout=30000)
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
    「对比报告」是统计徽章快速筛选（data-slot="report-stats-badge"、aria-pressed
    按钮，写 type=comparison → report_type=comparison）。徽章行按 data-slot 定位，
    加载骨架态仅根节点无徽章，需等四枚徽章渲染完成后再快照/点击。断言：
    - 仅对 report_type=comparison 的列表请求 fetch 并挂起（首屏全量请求直接放行）；
    - 点击统计徽章行内「对比报告」真实触发并挂起该请求（clicked/delayed_requests/pending>0）；
    - 快速点统计徽章行内「全部报告」后 URL/徽章/主区回到全部报告（回切可能复用首屏
      React Query 缓存，不强求新网络请求）；
    - 当前 use-report-list.ts 的 queryFn 无 AbortSignal，不做「请求被取消」假设；
      切换完成后在 fulfill 前改写旧对比响应体注入唯一标记报告，再拍 after，断言
      界面不回写（before→fulfill→after 的 href/徽章/mainText 完全一致，且标记报告
      不可见）；空库（0 报告）下若旧响应回写界面也必然出现标记并被抓住；
    - 以上全部纳入 ok。
    """
    state = {'held': [], 'seen': [], 'failed': [], 'delayed': 0, 'initial_all_done': False,
             'counts_done': False, 'fulfilled': 0, 'marker': '', 'marker_injected': False}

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
                    try:
                        body_text = resp.text()
                    except Exception:  # noqa: BLE001
                        raw = resp.body()
                        body_text = raw.decode('utf-8', 'replace') if isinstance(raw, (bytes, bytearray)) else str(raw)
                    state['held'].append({'route': route, 'resp': resp, 'url': url,
                                          'body': body_text})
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
        # 统计徽章行加载骨架态只有根节点、无徽章按钮：等四枚徽章渲染完成后再快照/点击
        wait_stats_badges_ready(page)
        clicked = False
        click_err = ''
        try:
            badge_cmp = stats_badge_locator(page, '对比报告')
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
        held_urls = [h['url'] for h in state['held']]
        first_url_has_comparison = bool(held_urls) and all(
            'report_type=comparison' in u for u in held_urls)
        during = page_summary(page)
        during_ui = report_filter_snapshot(page)

        final_clicked = False
        final_click_err = ''
        try:
            badge_all = stats_badge_locator(page, '全部报告')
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
                    """([rowSel, badgeSel]) => {
                      const row = document.querySelector(rowSel);
                      const all = row ? Array.from(row.querySelectorAll(badgeSel))
                        .find(b => (b.innerText || '').includes('全部报告')) : null;
                      return {href: location.pathname + location.search,
                              all_pressed: !!(all && all.getAttribute('aria-pressed') === 'true')};
                    }""",
                    [STATS_BADGE_ROW_SELECTOR, STATS_BADGE_SELECTOR],
                )
            except Exception:  # noqa: BLE001
                cur = {'href': '', 'all_pressed': False}
            if 'type=comparison' not in cur['href'] and cur['all_pressed']:
                switched_back = True
                break
            page.wait_for_timeout(150)
        page.wait_for_timeout(1200)
        wait_stats_badges_ready(page)
        before = report_filter_snapshot(page)

        # 回切完成后再放行被挂起的旧「对比报告」响应：fulfill 前在响应体注入一条
        # 唯一标记报告（隔离栈空库 0 报告时也能区分旧响应是否回写界面）。
        marker = 'QA_PERF_STALE_MARKER_%d' % int(time.time() * 1000)
        state['marker'] = marker
        fulfill_errors = []
        for held in state['held']:
            try:
                mutated, injected = inject_marker_report(held['body'], marker)
                if injected:
                    state['marker_injected'] = True
                route = held['route']
                resp = held['resp']
                route.fulfill(status=resp.status,
                              content_type='application/json; charset=utf-8',
                              body=mutated)
                state['fulfilled'] += 1
            except Exception as exc:  # noqa: BLE001
                fulfill_errors.append(f'{type(exc).__name__}: {exc}'[:80])
                state['failed'].append({'url': 'fulfill', 'err': str(exc)[:80]})
        page.wait_for_timeout(1200)
        wait_stats_badges_ready(page)
        after = report_filter_snapshot(page)
        end = page_summary(page)
        try:
            marker_visible_after = bool(page.evaluate(
                "m => (document.body.innerText || '').includes(m)", marker))
        except Exception:  # noqa: BLE001
            marker_visible_after = False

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
               'stale_marker': state['marker'],
               'marker_injected': state['marker_injected'],
               'marker_visible_after': marker_visible_after,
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
            and fulfilled_ok and out['marker_injected']
            and not marker_visible_after and stale_ui_unchanged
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
