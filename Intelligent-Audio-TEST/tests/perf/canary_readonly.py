# -*- coding: utf-8 -*-
"""第 7 层：发版后只读金丝雀巡检脚本（本地 Docker 栈替身）。

检查项（全部只读 GET，不写任何状态、不登录）：
  1. API 网关 /health 可达性与版本/库名；
  2. 前端关键页面可达性（SPA 壳 + /login + 静态资源）；
  3. 静态资源缓存头：带 hash 资源是否 immutable / 压缩（br|gzip），index.html 是否 no-cache；
  4. 安全响应头现状（已知 SEC-10：缺失安全头，顺带记录，不判失败）。

硬门禁：默认仅允许回环地址（localhost/127.0.0.1/::1），且 API /health.database 必须为
隔离测试库 intelligent_audio_test_test（共享业务库默认拒绝）；仅显式 --allow-remote /
SEC_ALLOW_SHARED_STACK=1 可绕过并在输出/报告标注风险。

用法（仓库根目录；隔离栈 offset 2800 示例）::

    python tests/perf/canary_readonly.py \
        --frontend http://127.0.0.1:10880 --api http://127.0.0.1:7800 \
        --report tests/ui/artifacts/qa_perf/canary.json

说明：真实生产金丝雀需要**生产地址与书面授权**（脚本默认拒绝非 localhost 目标，
需显式 --allow-remote 才放行；生产还可能需要认证/灰度头/内网出口）。本机只能做
本地替身；本脚本只做只读探测，不触发任何写接口。
"""
import argparse
import json
import os
import re
import sys
from urllib.parse import urljoin, urlparse

import httpx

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

_CLIENT = dict(timeout=10, trust_env=False, follow_redirects=False)
SECURITY_HEADERS = (
    'strict-transport-security', 'content-security-policy', 'x-content-type-options',
    'x-frame-options', 'referrer-policy', 'permissions-policy', 'cross-origin-opener-policy',
)
ASSET_RE = re.compile(r'(?:src|href)=["\']([^"\']+\.(?:js|css|woff2?|png|svg))(?:\?[^"\']*)?["\']', re.I)
HASHED_RE = re.compile(r'[-.][A-Za-z0-9_]{8,}\.(?:js|css|woff2?|png|svg)$', re.I)


def _headers_dict(resp):
    return {k.lower(): v for k, v in resp.headers.items()}


def check_api(base):
    out = {'health': {}}
    try:
        r = httpx.get(base + '/health', **_CLIENT)
        body = {}
        try:
            body = r.json()
        except ValueError:
            body = {'raw': r.text[:200]}
        out['health'] = {'status': r.status_code, 'body': body,
                         'headers': {k: v for k, v in _headers_dict(r).items()
                                     if k in SECURITY_HEADERS or k in ('server', 'x-auth-mode')}}
    except Exception as exc:  # noqa: BLE001
        out['health'] = {'error': f'{type(exc).__name__}: {exc}'[:200]}
    # 只读：认证模式探测（公开端点）
    try:
        r = httpx.get(base + '/api/v1/auth/mode', **_CLIENT)
        out['auth_mode'] = {'status': r.status_code, 'body': r.text[:120]}
    except Exception as exc:  # noqa: BLE001
        out['auth_mode'] = {'error': str(exc)[:120]}
    return out


def check_frontend(base):
    out = {'pages': {}, 'index': {}, 'assets': [], 'security_headers': {}, 'index_headers': {}}
    # SPA 页面可达性（返回壳 index.html 即视为可达；前端路由由客户端接管）
    for path in ('/', '/login', '/dashboard', '/tasks', '/testcases', '/reports', '/logs'):
        try:
            r = httpx.get(base + path, headers={'Accept-Encoding': 'gzip, br'}, **_CLIENT)
            hdrs = _headers_dict(r)
            out['pages'][path] = {
                'status': r.status_code,
                'content_type': hdrs.get('content-type', ''),
                'length': len(r.content),
                'has_root': '<div id="root"' in r.text or 'id="root"' in r.text,
                'cache_control': hdrs.get('cache-control', ''),
            }
        except Exception as exc:  # noqa: BLE001
            out['pages'][path] = {'error': f'{type(exc).__name__}: {exc}'[:150]}

    # 首页壳 + 缓存头
    try:
        r = httpx.get(base + '/', headers={'Accept-Encoding': 'gzip, br'}, **_CLIENT)
        h = _headers_dict(r)
        out['index_headers'] = {k: v for k, v in h.items() if k in (
            'cache-control', 'etag', 'last-modified', 'content-encoding', 'content-type',
            'vary', 'server')}
        out['security_headers'] = {k: h.get(k, None) for k in SECURITY_HEADERS}
        out['security_headers']['server'] = h.get('server')
        # 提取静态资源
        assets = []
        for m in ASSET_RE.finditer(r.text):
            ref = m.group(1)
            if ref.startswith('data:'):
                continue
            if ref not in assets:
                assets.append(ref)
        for ref in assets[:20]:
            url = urljoin(base + '/', ref)
            try:
                ar = httpx.get(url, headers={'Accept-Encoding': 'gzip, br'}, **_CLIENT)
                ah = _headers_dict(ar)
                out['assets'].append({
                    'path': ref[:120],
                    'asset_path': urlparse(url).path[:140],
                    'hashed': bool(HASHED_RE.search(urlparse(url).path)),
                    'status': ar.status_code,
                    'content_length': len(ar.content),
                    'content_encoding': ah.get('content-encoding', ''),
                    'cache_control': ah.get('cache-control', ''),
                    'immutable': 'immutable' in ah.get('cache-control', '').lower(),
                    'content_type': ah.get('content-type', ''),
                })
            except Exception as exc:  # noqa: BLE001
                out['assets'].append({'path': ref[:120], 'error': str(exc)[:120]})
    except Exception as exc:  # noqa: BLE001
        out['error'] = f'{type(exc).__name__}: {exc}'[:200]
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--frontend', default='http://localhost:15173')
    ap.add_argument('--api', default='http://localhost:15000')
    ap.add_argument('--allow-remote', action='store_true',
                    help='显式允许非 localhost 目标（生产金丝雀需要书面授权）')
    ap.add_argument('--report', default='')
    args = ap.parse_args()
    bypassed = False
    for name, url in (('frontend', args.frontend), ('api', args.api)):
        host = (urlparse(url).hostname or '').lower()
        if host not in LOOPBACK_HOSTS:
            if args.allow_remote or os.environ.get(ALLOW_SHARED_STACK_ENV) == '1':
                bypassed = True
                print(f'[WARN][GATE] canary {name} 目标 {host} 非本机回环；已显式允许（'
                      f'{"--allow-remote" if args.allow_remote else ALLOW_SHARED_STACK_ENV + "=1"}），'
                      '生产/远程巡检需地址与书面授权，风险由操作者承担！', flush=True)
            else:
                print(f'REFUSE: {name} 目标 {host} 非 localhost；生产金丝雀需要地址与书面授权，'
                      f'确需执行请加 --allow-remote 或显式设置 {ALLOW_SHARED_STACK_ENV}=1')
                return 2
    # 硬门禁：/health.database 必须为隔离测试库（共享业务库默认拒绝；显式标志可绕过并告警）
    _assert_isolated_stack(args.api, 'API 网关')

    report = {
        'target': {'frontend': args.frontend, 'api': args.api,
                   'note': '本地 Docker 栈替身（非生产）；生产金丝雀需生产地址与授权',
                   'allow_shared_stack_bypass': os.environ.get(ALLOW_SHARED_STACK_ENV) == '1',
                   'allow_remote': bool(args.allow_remote)},
        'api': check_api(args.api.rstrip('/')),
        'frontend': check_frontend(args.frontend.rstrip('/')),
    }
    if args.report:
        os.makedirs(os.path.dirname(os.path.abspath(args.report)), exist_ok=True)
        with open(args.report, 'w', encoding='utf-8') as fh:
            json.dump(report, fh, ensure_ascii=False, indent=2)

    # 控制台摘要
    h = report['api']['health']
    print('[canary] API /health:', h.get('status'), h.get('body', h.get('error')))
    print('[canary] auth/mode:', report['api'].get('auth_mode'))
    fe = report['frontend']
    for p, v in fe.get('pages', {}).items():
        print(f'[canary] page {p:12s} status={v.get("status")} root={v.get("has_root")} '
              f'cache={v.get("cache_control", "")}')
    print('[canary] index headers:', json.dumps(fe.get('index_headers', {}), ensure_ascii=False))
    missing_sec = [k for k, v in (fe.get('security_headers') or {}).items() if not v and k != 'server']
    print('[canary] security headers missing:', missing_sec)
    for a in fe.get('assets', []):
        print(f'[canary] asset {a.get("path", "")[:60]:60s} status={a.get("status")} '
              f'hashed={a.get("hashed")} enc={a.get("content_encoding") or "identity"} '
              f'immutable={a.get("immutable")} cc={a.get("cache_control", "")[:50]}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
