# -*- coding: utf-8 -*-
"""只读接口压测脚本：基线负载 / 突发 / 恢复（§7B）。

只对**隔离本地 Docker 栈**的**只读 GET** 接口发压；不发写请求、不写库。
启动前硬门禁（默认 fail-closed，口径同 tests/security/stack_guard.py 新口径）：目标 host
默认仅限回环地址（localhost / localhost.localdomain / 127.0.0.0/8 / ::1），且
GET /health 的 database == intelligent_audio_test_test；共享业务库永不豁免
（SEC_ALLOW_SHARED_STACK 已废止、不再读取）；仅 SEC_ALLOW_NON_LOCAL_HOST（1/true/yes/on）
可放宽 host 校验且仅放宽 host（数据库隔离校验仍生效，告警）。
登录口径与 tests/support/api_client.py 一致。

用法（先起隔离栈 python docker/run_stack_iso.py up --name qa-perf-iso --offset 2800 --auth-mode dev）::

    export UI_TEST_PASSWORD='<隔离栈账号口令>'
    python tests/perf/readonly_load.py baseline \
        --base http://127.0.0.1:7800 --username admin \
        --concurrency 20 --requests 200 --report tests/artifacts/qa_perf/iso_load_baseline.json

    python tests/perf/readonly_load.py burst \
        --base http://127.0.0.1:7800 --username admin \
        --concurrency 60 --duration 15 --report tests/artifacts/qa_perf/iso_load_burst.json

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
from urllib.parse import urlsplit

import httpx

sys.path.insert(0, __file__.rsplit('tests', 1)[0])
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from stack_guard import assert_isolated_stack  # noqa: E402

from tests.support.api_client import ApiClient  # noqa: E402

_CLIENT = dict(timeout=15, trust_env=False)


def _build_url(base, path):
    """把 --paths 条目归一为完整 URL：/api/ 开头直接用，否则 `/api/v1/` + lstrip('/')。"""
    if path.startswith('/api/'):
        return base.rstrip('/') + path
    return base.rstrip('/') + '/api/v1/' + path.lstrip('/')


def _display_target(url):
    parts = urlsplit(url)
    return parts.path + (('?' + parts.query) if parts.query else '')


def _write_report(path, data):
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, 'w', encoding='utf-8') as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)


def _baseline_pass(res):
    """基线门槛：全部请求均为 200（直接判 ok == total，不依赖四舍五入的 success_rate），
    且 client_4xx == 0、server_5xx == 0、无超时/网络错误；本地读接口 P95 < 100ms、P99 < 250ms。
    """
    total = res.get('total')
    ok = res.get('ok')
    if total is None:
        total = sum((res.get('status_counts') or {}).values())
    if ok is None:
        ok = (res.get('status_counts') or {}).get('200', 0)
    return (total > 0 and ok == total
            and res.get('client_4xx', 0) == 0
            and res.get('server_5xx', 0) == 0
            and res.get('timeouts', 0) == 0
            and res.get('net_errors', 0) == 0
            and res.get('p95_ms', float('inf')) < 100
            and res.get('p99_ms', float('inf')) < 250)


def _burst_pass(res):
    """突发/恢复门槛：0 5xx/超时/网络错误，状态码仅允许 200 或优雅限流 409/429。"""
    if res['server_5xx'] or res['timeouts'] or res['net_errors']:
        return False
    return all(k in ('200', '409', '429') for k in (res.get('status_counts') or {}))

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


def run_fixed(target, token, concurrency, requests, pace_ms=0.0):
    """固定总请求数：concurrency 并发 × 共 requests 次。

    pace_ms>0 时每个 worker 在每次请求后额外等待 pace_ms 毫秒（模拟真实
    用户节拍）；网关默认限流（身份 50rps/burst100）下，无间隔压测的 20 并发
    × 200 请求会在 <1s 内打满 burst 并出现预期 429，需要按节拍或关闭限流。
    """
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
                if pace_ms > 0:
                    time.sleep(pace_ms / 1000.0)

    t0 = time.perf_counter()
    threads = min(concurrency, requests)
    with ThreadPoolExecutor(max_workers=threads) as pool:
        for _ in range(threads):
            pool.submit(worker)
    elapsed = time.perf_counter() - t0
    return _summarize(latencies, status_counts, error_samples, elapsed, threads, target, requests)


def run_duration(target, token, concurrency, duration, pace_ms=0.0):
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
                if pace_ms > 0:
                    time.sleep(pace_ms / 1000.0)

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
    assert_isolated_stack(args.base, 'API 网关')
    token = _login(args)
    base = args.base.rstrip('/')
    paths = [_build_url(base, p) for p in (args.paths or DEFAULT_PATHS)]
    results = []
    with httpx.Client(**_CLIENT) as warm:
        for url in paths:
            warm.get(url, headers={'Authorization': f'Bearer {token}'})  # 预热
    for url in paths:
        res = run_fixed(url, token, args.concurrency, args.requests,
                        pace_ms=args.pace_ms)
        results.append(res)
        print(json.dumps(res, ensure_ascii=False), flush=True)
    if args.report:
        _write_report(args.report, results)
    # 汇总
    print('\n=== BASELINE SUMMARY ===')
    print(f'{"endpoint":46s} {"ok%":>6s} {"P50":>7s} {"P95":>7s} {"P99":>7s} {"RPS":>7s}  pass')
    failures = []
    for r in results:
        path = _display_target(r['target'])
        passed = _baseline_pass(r)
        if not passed:
            failures.append(path)
        print(f'{path:46s} {r["success_rate"]:6.2f} {r["p50_ms"]:7.1f} {r["p95_ms"]:7.1f} '
              f'{r["p99_ms"]:7.1f} {r["rps"]:7.1f}  {"PASS" if passed else "FAIL"}')
    if failures:
        print(f'[thresholds] {len(failures)}/{len(results)} 未达基线门槛（全部请求 200：'
              'ok==total，client_4xx/server_5xx/超时/网络错误均为 0，P95<100ms, P99<250ms）；'
              '--strict 时退出码 1')
    return 1 if (args.strict and failures) else 0


def cmd_burst(args):
    assert_isolated_stack(args.base, 'API 网关')
    token = _login(args)
    base = args.base.rstrip('/')
    paths = [_build_url(base, p) for p in (args.paths or DEFAULT_PATHS[:2])]
    results = []
    with httpx.Client(**_CLIENT) as warm:
        for url in paths:
            warm.get(url, headers={'Authorization': f'Bearer {token}'})
    for url in paths:
        res = run_duration(url, token, args.concurrency, args.duration,
                           pace_ms=args.pace_ms)
        results.append(res)
        print(json.dumps(res, ensure_ascii=False), flush=True)
        # 停止后 10 秒内恢复：立刻用恢复期并发采样（短时 20 并发 × 60 次）
        time.sleep(0.2)
        rec = run_fixed(url, token, args.recovery_concurrency,
                        args.recovery_requests, pace_ms=args.pace_ms)
        print('RECOVERY', json.dumps(rec, ensure_ascii=False), flush=True)
        results.append({'phase': 'recovery', **rec})
    if args.report:
        _write_report(args.report, results)
    failures = [r for r in results if not _burst_pass(r)]
    if failures:
        print(f'[thresholds] {len(failures)}/{len(results)} 突发/恢复采样未达门槛'
              '（0 5xx/超时/网络错误，仅允许 200/409/429）；--strict 时退出码 1')
    return 1 if (args.strict and failures) else 0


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
    ap.add_argument('--pace-ms', type=float, default=0.0,
                    help='每个 worker 每次请求后的等待毫秒数（默认 0=无间隔）。'
                         '网关限流开启且单账号压测时，默认身份桶 50rps/burst100：'
                         '20 并发 × 200 请求无间隔会在 <1s 打满 burst 出现预期 429；'
                         '按真实节拍需满足 pace_ms >= 1000×并发数/50 − 平均延迟'
                         '（20 并发建议 >=450ms；350ms 在非满桶起步或持续压测下仍会 429）；'
                         '隔离栈压测可设 RATE_LIMIT_ENABLED=false')
    ap.add_argument('--strict', action='store_true',
                    help='未达门槛时以非 0 退出（基线 ok==total 全 200、0 4xx/0 5xx/0 超时/P95<100ms/P99<250ms；突发 0 5xx/仅 200|409|429）')
    ap.add_argument('--report', default='')
    args = ap.parse_args()
    _CLIENT['timeout'] = args.timeout
    if args.mode == 'baseline':
        return cmd_baseline(args)
    return cmd_burst(args)


if __name__ == '__main__':
    raise SystemExit(main())
