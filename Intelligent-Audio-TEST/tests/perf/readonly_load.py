# -*- coding: utf-8 -*-
"""只读接口压测脚本：基线负载 / 突发 / 恢复（§7B）。

只对**隔离本地 Docker 栈**的**只读 GET** 接口发压；不发写请求、不写库。
启动前硬门禁：目标必须回环地址且 GET /health 的 database == intelligent_audio_test_test
（仅 SEC_ALLOW_SHARED_STACK=1 可绕过并告警）。登录口径与 tests/ui/utils/api_client.py 一致。

用法（先起隔离栈 python docker/run_stack_iso.py up --name qa-perf-iso --offset 2800 --auth-mode dev）::

    export UI_TEST_PASSWORD='<隔离栈账号口令>'
    python tests/perf/readonly_load.py baseline \
        --base http://127.0.0.1:7800 --username admin \
        --concurrency 20 --requests 200 --report tests/ui/artifacts/qa_perf/iso_load_baseline.json

    python tests/perf/readonly_load.py burst \
        --base http://127.0.0.1:7800 --username admin \
        --concurrency 60 --duration 15 --report tests/ui/artifacts/qa_perf/iso_load_burst.json

账号默认取环境变量 UI_TEST_USERNAME / UI_TEST_PASSWORD（默认用户名 admin）；
口令不落盘：经环境变量 UI_TEST_PASSWORD 或 --password 传入。
"""
import argparse
import json
import os
import statistics
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx

sys.path.insert(0, __file__.rsplit('tests', 1)[0])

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


from tests.ui.utils.api_client import ApiClient  # noqa: E402

_CLIENT = dict(timeout=15, trust_env=False)

#: 代表性只读接口（登录后可用；覆盖任务/用例/音频/设备/报告/日志/算法/首页统计）
DEFAULT_PATHS = (
    '/api/v1/tasks?page=1&per_page=20',
    '/api/v1/testcases?page=1&per_page=20',
    '/api/v1/audios?page=1&per_page=20',
    '/api/v1/test-devices?page=1&per_page=20',
    '/api/v1/reports?page=1&per_page=20',
    '/api/v1/logs?page=1&per_page=20',
    '/api/v1/algorithm/options',
    '/api/v1/home/stats/summary',
)


def _percentile(values, pct):
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, int(round(pct / 100.0 * (len(ordered) - 1))))
    return ordered[idx]


def _summarize(latencies, status_counts, error_samples, elapsed, concurrency, target, requests=None):
    counts = {str(k): v for k, v in status_counts.items()}
    total = sum(counts.values())
    ok = counts.get('200', 0)
    server_err = sum(v for k, v in status_counts.items()
                     if k != 'timeout' and k != 'net_error' and int(k) >= 500)
    client_err = sum(v for k, v in status_counts.items()
                     if k != 'timeout' and k != 'net_error' and 400 <= int(k) < 500)
    timeouts = counts.get('timeout', 0)
    net_err = counts.get('net_error', 0)
    return {
        'target': target,
        'concurrency': concurrency,
        'requests': requests if requests is not None else total,
        'total': total,
        'ok': ok,
        'success_rate': round(ok / total * 100, 2) if total else 0.0,
        'status_counts': {k: v for k, v in sorted(counts.items())},
        'server_5xx': server_err,
        'client_4xx': client_err,
        'timeouts': timeouts,
        'net_errors': net_err,
        'error_samples': error_samples[:3],
        'avg_ms': round(statistics.fmean(latencies), 1) if latencies else 0.0,
        'p50_ms': round(_percentile(latencies, 50), 1),
        'p95_ms': round(_percentile(latencies, 95), 1),
        'p99_ms': round(_percentile(latencies, 99), 1),
        'max_ms': round(max(latencies), 1) if latencies else 0.0,
        'rps': round(ok / elapsed, 1) if elapsed > 0 else 0.0,
        'elapsed_s': round(elapsed, 2),
    }


def _one_request(client, url, token):
    t0 = time.perf_counter()
    try:
        resp = client.get(url, headers={'Authorization': f'Bearer {token}'})
        dt = (time.perf_counter() - t0) * 1000
        return resp.status_code, dt, (resp.text[:100] if resp.status_code != 200 else '')
    except httpx.TimeoutException as exc:
        return 'timeout', (time.perf_counter() - t0) * 1000, repr(exc)[:100]
    except Exception as exc:  # noqa: BLE001
        return 'net_error', (time.perf_counter() - t0) * 1000, f'{type(exc).__name__}:{exc}'[:100]


def run_fixed(target, token, concurrency, requests):
    """固定总请求数：concurrency 并发 × 共 requests 次。"""
    latencies = []
    status_counts = {}
    error_samples = []
    lock = threading.Lock()
    counter = {'done': 0}

    def worker():
        with httpx.Client(**_CLIENT) as client:
            while True:
                with lock:
                    if counter['done'] >= requests:
                        return
                    counter['done'] += 1
                status, dt, sample = _one_request(client, target, token)
                with lock:
                    status_counts[str(status)] = status_counts.get(str(status), 0) + 1
                    if status == 200:
                        latencies.append(dt)
                    elif sample:
                        error_samples.append(f'{status}:{sample}')

    t0 = time.perf_counter()
    threads = min(concurrency, requests)
    with ThreadPoolExecutor(max_workers=threads) as pool:
        for _ in range(threads):
            pool.submit(worker)
    elapsed = time.perf_counter() - t0
    return _summarize(latencies, status_counts, error_samples, elapsed, threads, target, requests)


def run_duration(target, token, concurrency, duration):
    """定时并发：concurrency 个 worker 持续 duration 秒不断请求。"""
    latencies = []
    status_counts = {}
    error_samples = []
    lock = threading.Lock()
    deadline = time.perf_counter() + duration
    stop = threading.Event()

    def worker():
        with httpx.Client(**_CLIENT) as client:
            while not stop.is_set():
                if time.perf_counter() >= deadline:
                    return
                status, dt, sample = _one_request(client, target, token)
                with lock:
                    status_counts[str(status)] = status_counts.get(str(status), 0) + 1
                    if status == 200:
                        latencies.append(dt)
                    elif sample:
                        error_samples.append(f'{status}:{sample}')

    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        for _ in range(concurrency):
            pool.submit(worker)
        time.sleep(max(0.0, deadline - time.perf_counter()))
        stop.set()
    elapsed = time.perf_counter() - t0
    res = _summarize(latencies, status_counts, error_samples, elapsed, concurrency, target)
    res['duration_s'] = duration
    return res


def _login(args):
    last_exc = None
    for attempt in range(3):
        client = ApiClient(args.base)
        try:
            client.login(args.username, args.password)
            return client.token
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            print(f'[login] 第 {attempt + 1} 次登录失败：{type(exc).__name__}: {str(exc)[:100]}',
                  flush=True)
            time.sleep(2)
    raise SystemExit(f'[login] 连续 3 次登录失败：{last_exc}')


def cmd_baseline(args):
    _assert_isolated_stack(args.base, 'API 网关')
    token = _login(args)
    base = args.base.rstrip('/')
    paths = [base + (p if p.startswith('/api/') else '/api/v1' + p)
             for p in (args.paths or DEFAULT_PATHS)]
    results = []
    with httpx.Client(**_CLIENT) as warm:
        for url in paths:
            warm.get(url, headers={'Authorization': f'Bearer {token}'})  # 预热
    for url in paths:
        res = run_fixed(url, token, args.concurrency, args.requests)
        results.append(res)
        print(json.dumps(res, ensure_ascii=False), flush=True)
    if args.report:
        with open(args.report, 'w', encoding='utf-8') as fh:
            json.dump(results, fh, ensure_ascii=False, indent=2)
    # 汇总
    print('\n=== BASELINE SUMMARY ===')
    print(f'{"endpoint":46s} {"ok%":>6s} {"P50":>7s} {"P95":>7s} {"P99":>7s} {"RPS":>7s}  pass')
    for r in results:
        path = r['target'].split('15000')[-1]
        passed = (r['server_5xx'] == 0 and r['timeouts'] == 0 and r['net_errors'] == 0
                  and r['p95_ms'] < 100 and r['p99_ms'] < 250)
        print(f'{path:46s} {r["success_rate"]:6.2f} {r["p50_ms"]:7.1f} {r["p95_ms"]:7.1f} '
              f'{r["p99_ms"]:7.1f} {r["rps"]:7.1f}  {"PASS" if passed else "FAIL"}')
    return 0


def cmd_burst(args):
    _assert_isolated_stack(args.base, 'API 网关')
    token = _login(args)
    base = args.base.rstrip('/')
    paths = [base + (p if p.startswith('/api/') else '/api/v1' + p)
             for p in (args.paths or DEFAULT_PATHS[:2])]
    results = []
    with httpx.Client(**_CLIENT) as warm:
        for url in paths:
            warm.get(url, headers={'Authorization': f'Bearer {token}'})
    for url in paths:
        res = run_duration(url, token, args.concurrency, args.duration)
        results.append(res)
        print(json.dumps(res, ensure_ascii=False), flush=True)
        # 停止后 10 秒内恢复：立刻用恢复期并发采样（短时 20 并发 × 60 次）
        time.sleep(0.2)
        rec = run_fixed(url, token, args.recovery_concurrency, args.recovery_requests)
        print('RECOVERY', json.dumps(rec, ensure_ascii=False), flush=True)
        results.append({'phase': 'recovery', **rec})
    if args.report:
        with open(args.report, 'w', encoding='utf-8') as fh:
            json.dump(results, fh, ensure_ascii=False, indent=2)
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('mode', choices=['baseline', 'burst'])
    ap.add_argument('--base', default='http://127.0.0.1:15000')
    ap.add_argument('--username', default=(__import__('os').environ.get('UI_TEST_USERNAME') or 'admin'))
    ap.add_argument('--password', default=__import__('os').environ.get('UI_TEST_PASSWORD', ''))
    ap.add_argument('--paths', nargs='*', default=None)
    ap.add_argument('--concurrency', type=int, default=20)
    ap.add_argument('--requests', type=int, default=200)
    ap.add_argument('--duration', type=float, default=15.0)
    ap.add_argument('--recovery-concurrency', type=int, default=20)
    ap.add_argument('--recovery-requests', type=int, default=60)
    ap.add_argument('--timeout', type=float, default=15.0,
                    help='单请求读超时（秒）；高负载隔离主机可调大')
    ap.add_argument('--report', default='')
    args = ap.parse_args()
    _CLIENT['timeout'] = args.timeout
    if args.mode == 'baseline':
        return cmd_baseline(args)
    return cmd_burst(args)


if __name__ == '__main__':
    raise SystemExit(main())
