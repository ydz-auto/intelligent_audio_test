# -*- coding: utf-8 -*-
"""第 7 层：发版后只读金丝雀巡检脚本（本地 Docker 栈替身）。

检查项（全部只读 GET，不写任何状态、不登录）：
  1. API 网关 /health 可达性与版本/库名；
  2. 前端关键页面可达性（SPA 壳 + /login + 静态资源）；
  3. 静态资源缓存头：带 hash 资源是否 immutable / 压缩（br|gzip），index.html 是否 no-cache；
  4. 安全响应头现状（已知 SEC-10：缺失安全头，顺带记录，不判失败）。

硬门禁（默认 fail-closed，口径同 tests/security/stack_guard.py e11c9c481）：
  - API /health.database 必须为隔离测试库 intelligent_audio_test_test；
    共享业务库**永不豁免**（SEC_ALLOW_SHARED_STACK 已废止、不再读取）；
  - host 默认仅限回环地址（localhost / localhost.localdomain / 127.0.0.0/8 / ::1）；
    仅以下开关（取值 1/true/yes/on）可放宽 host 校验且**仅放宽 host**（数据库隔离校验仍生效）：
    · SEC_ALLOW_NON_LOCAL_HOST：环境变量开关；
    · ``--allow-remote``：命令行等价开关（并输出告警/在报告 target 字段标注风险）。

用法（仓库根目录；隔离栈 offset 2800 示例）::

    python tests/perf/canary_readonly.py \
        --frontend http://127.0.0.1:10880 --api http://127.0.0.1:7800 \
        --report tests/ui/artifacts/qa_perf/canary.json

说明：真实生产金丝雀需要**生产地址与书面授权**（脚本默认拒绝非本机目标，
需显式 --allow-remote 或 SEC_ALLOW_NON_LOCAL_HOST 才放宽 host，且目标 /health 仍须为
隔离测试库；生产还可能需要认证/灰度头/内网出口）。本机只能做本地替身；本脚本只做只读探测，不触发任何写接口。
"""
import argparse
import json
import os
import re
import sys
from urllib.parse import urljoin, urlparse

import httpx

sys.path.insert(0, __file__.rsplit('tests', 1)[0])
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from stack_guard import (  # noqa: E402
    ALLOW_NON_LOCAL_HOST_ENV, DEPRECATED_SHARED_STACK_ENV,
    assert_isolated_stack, assert_loopback, env_flag,
)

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
                    help='显式允许远程/非本机目标：仅放宽 host 校验，数据库仍必须为隔离测试库'
                         '（共享业务库永不豁免；生产金丝雀需要生产地址与书面授权）')
    ap.add_argument('--report', default='')
    args = ap.parse_args()
    allow_remote = bool(args.allow_remote)
    if allow_remote:
        print('[WARN][GATE] canary 已启用 --allow-remote：仅放宽 host 校验（数据库仍必须为隔离'
              '测试库，共享业务库永不豁免）；生产/远程巡检需生产地址与书面授权，风险由操作者承担！',
              flush=True)
    frontend_bypassed_non_local = assert_loopback(
        args.frontend, '前端', allow_non_local_host=allow_remote)
    gate_info = assert_isolated_stack(
        args.api, 'API 网关', allow_non_local_host=allow_remote)
    report = {
        'target': {
            'frontend': args.frontend, 'api': args.api,
            'note': '本地 Docker 栈替身（非生产）；生产金丝雀需生产地址与授权',
            'allow_remote': allow_remote,
            'bypassed_non_local_host': bool(
                frontend_bypassed_non_local or gate_info.get('bypassed_non_local_host')),
            'health_database': gate_info.get('database'),
            'env_allow_non_local_host': env_flag(ALLOW_NON_LOCAL_HOST_ENV),
            'deprecated_allow_shared_stack_env_ignored': env_flag(DEPRECATED_SHARED_STACK_ENV),
        },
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
