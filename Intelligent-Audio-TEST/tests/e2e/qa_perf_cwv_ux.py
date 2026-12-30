# -*- coding: utf-8 -*-
"""React 前端（localhost:15173）CWV / 内存 / 无障碍与 UX 实测（§5、§7C，只读）。

只读语义：仅登录与页面浏览/筛选，不提交任何写请求、不写库；不改生产代码。
artifacts 输出到 tests/ui/artifacts/qa_perf/（.gitignore 已忽略）。

硬门禁：--base 必须为回环地址且 <base>/health 的 database == intelligent_audio_test_test
（隔离栈；仅 SEC_ALLOW_SHARED_STACK=1 可绕过并告警）。先起隔离栈：
python docker/run_stack_iso.py up --name qa-perf-iso --offset 2800 --auth-mode dev

跑法（仓库根目录）::

    UI_TEST_PASSWORD=... python tests/e2e/qa_perf_cwv_ux.py \
        --base http://127.0.0.1:10880 --username admin

输出 JSON：cwv_ux.json（各路由 LCP/CLS/INP、overflow、axe 等价检查、对比度、
内存采样、脏文本/破图/console error）。
"""
import argparse
import json
import os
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


ART = os.path.join(PROJECT_ROOT, 'tests', 'ui', 'artifacts', 'qa_perf')

ROUTES = [
    '/dashboard', '/tasks', '/testcases', '/audio-import', '/devices',
    '/reports', '/report-center', '/AlgorithmConfig', '/Evaluation', '/logs',
]

PERF_INIT = r"""
window.__qaPerf = {lcp: 0, lcpEl: '', cls: 0, shifts: [], events: []};
try {
  new PerformanceObserver(list => {
    for (const e of list.getEntries()) {
      window.__qaPerf.lcp = Math.round(e.startTime);
      const el = e.element;
      window.__qaPerf.lcpEl = el ? (el.tagName + (el.className ? '.' + String(el.className).slice(0, 50) : '')) : (e.url || '');
    }
  }).observe({type: 'largest-contentful-paint', buffered: true});
} catch (e) {}
try {
  new PerformanceObserver(list => {
    for (const e of list.getEntries()) {
      if (!e.hadRecentInput && e.value) { window.__qaPerf.cls += e.value; window.__qaPerf.shifts.push(Math.round(e.startTime)); }
    }
  }).observe({type: 'layout-shift', buffered: true});
} catch (e) {}
try {
  new PerformanceObserver(list => {
    for (const e of list.getEntries()) {
      if (e.interactionId) window.__qaPerf.events.push({id: e.interactionId, name: e.name, duration: Math.round(e.duration), start: Math.round(e.startTime)});
    }
  }).observe({type: 'event', buffered: true, durationThreshold: 16});
} catch (e) {}
"""

CHECK_JS = r"""
() => {
  const out = {};
  const bodyText = document.body ? document.body.innerText : '';
  out.visibleTextLength = bodyText.trim().length;
  out.heading = (document.querySelector('h1,h2') || {}).innerText || '';
  // 脏文本
  const dirtyPatterns = [/\bNaN\b/, /\bundefined\b/, /Invalid Date/, /\[object Object\]/, /\?\?\?/];
  const dirty = [];
  const walker = document.createTreeWalker(document.body || document, NodeFilter.SHOW_TEXT);
  let n;
  while ((n = walker.nextNode())) {
    const t = (n.textContent || '').trim();
    if (!t || t.length > 300) continue;
    if (dirtyPatterns.some(re => re.test(t))) {
      const parent = n.parentElement;
      const style = parent ? getComputedStyle(parent) : null;
      if (style && style.display !== 'none' && style.visibility !== 'hidden') dirty.push(t.slice(0, 80));
    }
  }
  out.dirtyTextSamples = Array.from(new Set(dirty)).slice(0, 8);
  // 破图
  const imgs = Array.from(document.querySelectorAll('img'));
  out.imageCount = imgs.length;
  out.brokenImages = imgs.filter(i => i.complete && i.naturalWidth === 0).map(i => i.getAttribute('src') || '').slice(0, 5);
  // 横向溢出
  out.scrollWidth = document.documentElement.scrollWidth;
  out.innerWidth = window.innerWidth;
  out.horizontalOverflowPx = Math.max(0, document.documentElement.scrollWidth - window.innerWidth);
  // 地标 / 表单可访问名（axe 等价基础检查）
  out.mainCount = document.querySelectorAll('main').length;
  const named = el => {
    const aria = el.getAttribute('aria-label') || '';
    const label = el.getAttribute('title') || '';
    const text = (el.innerText || el.textContent || '').trim();
    return !!(aria || label || text);
  };
  const unnamedButtons = Array.from(document.querySelectorAll('button,[role="button"]')).filter(el => {
    const s = getComputedStyle(el); return s.display !== 'none' && s.visibility !== 'hidden' && !named(el);
  }).map(el => el.outerHTML.slice(0, 120));
  out.unnamedButtons = unnamedButtons.slice(0, 8);
  out.unnamedButtonCount = unnamedButtons.length;
  const unnamedLinks = Array.from(document.querySelectorAll('a[href]')).filter(el => {
    const s = getComputedStyle(el); return s.display !== 'none' && s.visibility !== 'hidden' && !named(el)
      && !el.querySelector('img[alt]:not([alt=""])');
  }).map(el => el.outerHTML.slice(0, 120));
  out.unnamedLinks = unnamedLinks.slice(0, 8);
  out.unnamedLinkCount = unnamedLinks.length;
  const imgNoAlt = Array.from(document.querySelectorAll('img')).filter(i => !i.hasAttribute('alt') || (!i.getAttribute('alt') && (i.innerText || '').trim()));
  out.imagesMissingAlt = imgNoAlt.map(i => (i.getAttribute('src') || '').slice(0, 80)).slice(0, 5);
  const inputs = Array.from(document.querySelectorAll('input,select,textarea')).filter(el => {
    const s = getComputedStyle(el); return s.display !== 'none' && s.visibility !== 'hidden' && el.type !== 'hidden';
  });
  const unlabeledInputs = inputs.filter(el => {
    if (el.getAttribute('aria-label') || el.getAttribute('title') || el.getAttribute('placeholder')) return false;
    if (el.id && document.querySelector(`label[for="${el.id}"]`)) return false;
    if (el.closest('label')) return false;
    return true;
  }).map(el => el.outerHTML.slice(0, 120));
  out.inputCount = inputs.length;
  out.unlabeledInputs = unlabeledInputs.slice(0, 8);
  out.unlabeledInputCount = unlabeledInputs.length;
  // 移动端点击热区（<44x44）
  const smallTargets = [];
  for (const el of document.querySelectorAll('button,a[href],input,select,[role="button"],[role="tab"]')) {
    const s = getComputedStyle(el);
    if (s.display === 'none' || s.visibility === 'hidden') continue;
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) continue;
    if (r.width < 44 || r.height < 44) {
      smallTargets.push({w: Math.round(r.width), h: Math.round(r.height),
        tag: el.tagName, text: ((el.innerText || el.getAttribute('aria-label') || '').trim()).slice(0, 24)});
    }
  }
  out.smallTargetCount = smallTargets.length;
  out.smallTargetSamples = smallTargets.slice(0, 10);
  // 对比度（浅/深由参数注入时当前 class 决定）
  function parseColor(c) {
    const m = c.match(/rgba?\(([^)]+)\)/);
    if (!m) return null;
    const p = m[1].split(',').map(x => parseFloat(x));
    return {r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1};
  }
  function lum({r, g, b}) {
    const f = v => { v = v / 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
  }
  function bgOf(el) {
    let cur = el;
    while (cur && cur !== document.documentElement) {
      const c = parseColor(getComputedStyle(cur).backgroundColor);
      if (c && c.a > 0.5) return c;
      cur = cur.parentElement;
    }
    return document.documentElement.classList.contains('dark') ? {r: 10, g: 10, b: 14, a: 1} : {r: 255, g: 255, b: 255, a: 1};
  }
  const lowContrast = [];
  const tw = document.createTreeWalker(document.body || document, NodeFilter.SHOW_TEXT);
  const seen = new Set();
  while ((n = tw.nextNode())) {
    const t = (n.textContent || '').trim();
    if (t.length < 2) continue;
    const el = n.parentElement;
    if (!el) continue;
    const s = getComputedStyle(el);
    if (s.display === 'none' || s.visibility === 'hidden' || parseFloat(s.opacity) === 0) continue;
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) continue;
    const fg = parseColor(s.color); const bg = bgOf(el);
    if (!fg) continue;
    const L1 = lum(fg), L2 = lum(bg);
    const ratio = (Math.max(L1, L2) + 0.05) / (Math.min(L1, L2) + 0.05);
    const fs = parseFloat(s.fontSize) || 14; const fw = parseInt(s.fontWeight, 10) || 400;
    const large = fs >= 24 || (fs >= 18.66 && fw >= 700);
    const need = large ? 3.0 : 4.5;
    if (ratio < need) {
      const key = t.slice(0, 30) + ratio.toFixed(2);
      if (seen.has(key)) continue; seen.add(key);
      lowContrast.push({text: t.slice(0, 40), ratio: Number(ratio.toFixed(2)), need,
        color: s.color, bg: `rgb(${bg.r},${bg.g},${bg.b})`, fontSize: fs, tag: el.tagName});
    }
  }
  lowContrast.sort((a, b) => a.ratio - b.ratio);
  out.lowContrast = lowContrast.slice(0, 10);
  out.lowContrastCount = lowContrast.length;
  // 弹窗/遮罩可见数量（用于路由稳定性观察）
  out.dialogsOpen = document.querySelectorAll('[role="dialog"]').length;
  return out;
}
"""


def attach_listeners(page, issues):
    page.on('pageerror', lambda e: issues.append({'type': 'pageerror', 'text': str(e)[:300]}))
    page.on('console', lambda m: issues.append({'type': 'console.error', 'text': m.text[:300]})
            if m.type == 'error' else None)

    def on_response(resp):
        if resp.status >= 500:
            issues.append({'type': 'http_5xx', 'status': resp.status, 'url': resp.url[:160]})
    page.on('response', on_response)


def goto_settle(page, url, timeout=30000):
    page.goto(url, wait_until='domcontentloaded', timeout=timeout)
    try:
        page.wait_for_function(
            "() => document.body && document.body.innerText.trim().length > 12", timeout=15000)
    except Exception:
        pass
    # 等待常见加载占位消失（最多 6s）
    try:
        page.wait_for_function(
            "() => !/页面加载中|正在加载/.test(document.body.innerText)", timeout=6000)
    except Exception:
        pass
    page.wait_for_timeout(2500)


def login(page, base, username, password):
    page.goto(base + '/login', wait_until='domcontentloaded')
    page.wait_for_selector('#username', timeout=20000)
    page.fill('#username', username)
    page.fill('#password', password)
    page.click("button[type='submit']")
    page.wait_for_url(lambda u: '/login' not in u.lower(), timeout=30000)
    page.wait_for_timeout(1200)


def read_perf(page):
    return page.evaluate("() => ({lcp: window.__qaPerf?.lcp || 0, lcpEl: window.__qaPerf?.lcpEl || '',"
                         " cls: Math.round((window.__qaPerf?.cls || 0) * 10000) / 10000,"
                         " events: window.__qaPerf?.events || []})")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--base', default='http://localhost:15173')
    ap.add_argument('--username', default=os.environ.get('UI_TEST_USERNAME', 'admin'))
    ap.add_argument('--password', default=os.environ.get('UI_TEST_PASSWORD', ''))
    ap.add_argument('--report', default=os.path.join(ART, 'cwv_ux.json'))
    args = ap.parse_args()
    base = args.base.rstrip('/')
    _assert_isolated_stack(base, '前端/网关')
    os.makedirs(ART, exist_ok=True)
    result = {'base': base, 'routes': {}, 'memory': [], 'spa_nav': []}

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        # 登录一次，保存 storage state 复用（token 不落盘到报告）
        auth_ctx = browser.new_context(viewport={'width': 1440, 'height': 900})
        auth_page = auth_ctx.new_page()
        login(auth_page, base, args.username, args.password)
        storage = auth_ctx.storage_state()
        auth_ctx.close()

        # ── 1) 各路由冷加载：CWV + UX/无障碍（桌面 1440×900，浅色）──
        for route in ROUTES:
            ctx = browser.new_context(viewport={'width': 1440, 'height': 900}, storage_state=storage)
            ctx.add_init_script(PERF_INIT)
            page = ctx.new_page()
            issues = []
            attach_listeners(page, issues)
            rec = {'route': route}
            try:
                goto_settle(page, base + route)
                perf = read_perf(page)
                rec['lcp_ms'] = perf['lcp']
                rec['lcp_element'] = perf['lcpEl']
                rec['cls'] = perf['cls']
                rec['checks_light'] = page.evaluate(CHECK_JS)
                # 安全交互以采集 INP（点击侧栏当前项/搜索框等）；失败不视为异常
                try:
                    sid = page.locator(f'a[href="{route}"]').first
                    if sid.count() > 0:
                        sid.click(timeout=3000)
                    else:
                        page.mouse.click(720, 420)
                    page.wait_for_timeout(800)
                except Exception:
                    pass
                perf2 = read_perf(page)
                events = perf2.get('events') or []
                by_id = {}
                for ev in events:
                    by_id[ev['id']] = max(by_id.get(ev['id'], 0), ev['duration'])
                rec['inp_ms'] = max(by_id.values()) if by_id else None
                rec['interaction_count'] = len(by_id)
                # 深色对比度
                page.evaluate("() => document.documentElement.classList.add('dark')")
                page.wait_for_timeout(600)
                dark_checks = page.evaluate(CHECK_JS)
                rec['checks_dark_contrast'] = {
                    'lowContrastCount': dark_checks.get('lowContrastCount'),
                    'lowContrast': dark_checks.get('lowContrast'),
                }
                rec['dark_mainCount'] = dark_checks.get('mainCount')
                page.screenshot(path=os.path.join(ART, 'route_%s.png' % route.strip('/').replace('/', '_')))
            except Exception as exc:  # noqa: BLE001
                rec['error'] = f'{type(exc).__name__}: {exc}'[:300]
                try:
                    page.screenshot(path=os.path.join(ART, 'route_%s_error.png' % route.strip('/').replace('/', '_')))
                except Exception:
                    pass
            rec['console_page_issues'] = [i for i in issues if i['type'] != 'http_5xx'][:6]
            rec['http_5xx'] = [i for i in issues if i['type'] == 'http_5xx'][:6]
            result['routes'][route] = rec
            print('[cwv]', route, 'lcp=', rec.get('lcp_ms'), 'cls=', rec.get('cls'),
                  'inp=', rec.get('inp_ms'), 'issues=', len(rec['console_page_issues']),
                  'err=', rec.get('error', ''), flush=True)
            ctx.close()

        # ── 2) 移动端（390×844）横向溢出与热区 ──
        for route in ROUTES:
            ctx = browser.new_context(viewport={'width': 390, 'height': 844}, storage_state=storage)
            page = ctx.new_page()
            rec = result['routes'].setdefault(route, {'route': route})
            try:
                goto_settle(page, base + route)
                checks = page.evaluate(CHECK_JS)
                rec['mobile'] = {
                    'horizontalOverflowPx': checks.get('horizontalOverflowPx'),
                    'scrollWidth': checks.get('scrollWidth'),
                    'innerWidth': checks.get('innerWidth'),
                    'smallTargetCount': checks.get('smallTargetCount'),
                    'smallTargetSamples': checks.get('smallTargetSamples'),
                }
                if (checks.get('horizontalOverflowPx') or 0) > 4:
                    page.screenshot(path=os.path.join(ART, 'mobile_overflow_%s.png' % route.strip('/').replace('/', '_')))
            except Exception as exc:  # noqa: BLE001
                rec['mobile'] = {'error': f'{type(exc).__name__}: {exc}'[:200]}
            ctx.close()
            print('[mobile]', route, result['routes'][route].get('mobile', {}).get('horizontalOverflowPx'),
                  'smallTargets=', result['routes'][route].get('mobile', {}).get('smallTargetCount'), flush=True)

        # ── 3) 内存平稳：连续路由切换 12+ 次（GC 后量 JSHeapUsedSize）──
        ctx = browser.new_context(viewport={'width': 1440, 'height': 900}, storage_state=storage)
        page = ctx.new_page()
        cdp = ctx.new_cdp_session(page)
        cdp.send('Performance.enable')
        start_route = '/dashboard'
        goto_settle(page, base + start_route, timeout=30000)
        page.wait_for_timeout(1000)
        heap_samples = []
        cycle_routes = ['/tasks', '/testcases', '/audio-import', '/devices', '/reports',
                        '/report-center', '/AlgorithmConfig', '/Evaluation', '/logs', '/dashboard']
        for i in range(20):
            route = cycle_routes[i % len(cycle_routes)]
            try:
                link = page.locator(f'a[href="{route}"]').first
                if link.count() > 0:
                    link.click(timeout=5000)
                else:
                    page.goto(base + route, wait_until='domcontentloaded')
                page.wait_for_function(
                    "() => document.body && document.body.innerText.trim().length > 12", timeout=12000)
                page.wait_for_timeout(900)
            except Exception:
                pass
            try:
                cdp.send('HeapProfiler.collectGarbage')
                heap = cdp.send('Runtime.getHeapUsage')
                used_mb = round(heap.get('usedSize', 0) / (1024 * 1024), 2)
                heap_samples.append({'iter': i + 1, 'route': route, 'heapUsedMB': used_mb})
            except Exception as exc:  # noqa: BLE001
                heap_samples.append({'iter': i + 1, 'route': route, 'error': str(exc)[:100]})
        result['memory'] = heap_samples
        ctx.close()

        # ── 4) SPA 导航 INP（从工作台点击侧栏逐路由切换，采集交互延迟）──
        ctx = browser.new_context(viewport={'width': 1440, 'height': 900}, storage_state=storage)
        ctx.add_init_script(PERF_INIT)
        page = ctx.new_page()
        goto_settle(page, base + '/dashboard')
        for route in ROUTES:
            if route == '/dashboard':
                continue
            rec = {'route': route}
            try:
                link = page.locator(f'a[href="{route}"]').first
                if link.count() == 0:
                    rec['error'] = 'nav link not found'
                    result['spa_nav'].append(rec)
                    continue
                t0 = time.perf_counter()
                link.click(timeout=5000)
                try:
                    page.wait_for_function(
                        "() => !/页面加载中|正在加载/.test(document.body.innerText) && document.body.innerText.trim().length > 12",
                        timeout=10000)
                except Exception:
                    pass
                rec['nav_settle_ms'] = round((time.perf_counter() - t0) * 1000, 1)
                page.wait_for_timeout(600)
                perf = read_perf(page)
                by_id = {}
                for ev in perf.get('events') or []:
                    by_id[ev['id']] = max(by_id.get(ev['id'], 0), ev['duration'])
                rec['inp_ms'] = max(by_id.values()) if by_id else None
                rec['interactions'] = len(by_id)
                rec['url'] = page.url
            except Exception as exc:  # noqa: BLE001
                rec['error'] = f'{type(exc).__name__}: {exc}'[:200]
            result['spa_nav'].append(rec)
            print('[spa]', route, rec.get('nav_settle_ms'), 'inp=', rec.get('inp_ms'), rec.get('error', ''), flush=True)
        ctx.close()
        browser.close()

    with open(args.report, 'w', encoding='utf-8') as fh:
        json.dump(result, fh, ensure_ascii=False, indent=2)
    print('REPORT', args.report)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
