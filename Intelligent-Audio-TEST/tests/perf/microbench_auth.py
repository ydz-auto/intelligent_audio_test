# -*- coding: utf-8 -*-
"""热点纯函数微基准（§7B）：JWT 校验、bcrypt 校验、RSA-OAEP 解密、JSON 序列化。

不写任何存储、不发业务请求；只量纯 CPU 路径的单次耗时。启动前仍过隔离门禁：
--api（默认 QA_PERF_API_BASE 或 127.0.0.1:15000）指向的栈 /health.database 必须为
intelligent_audio_test_test（仅 SEC_ALLOW_SHARED_STACK=1 可绕过并告警）。
用法（仓库根目录）::

    python tests/perf/microbench_auth.py --api http://127.0.0.1:7800 --iterations 500
"""
import argparse
import base64
import json
import os
import statistics
import sys
import time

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



def _bench(name, fn, iterations):
    # 预热
    for _ in range(min(20, iterations)):
        fn()
    samples = []
    for _ in range(iterations):
        t0 = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - t0) * 1000.0)
    samples.sort()
    p50 = samples[len(samples) // 2]
    p95 = samples[int(len(samples) * 0.95)]
    p99 = samples[min(len(samples) - 1, int(len(samples) * 0.99))]
    print(json.dumps({
        'bench': name, 'iterations': iterations,
        'p50_ms': round(p50, 4), 'p95_ms': round(p95, 4),
        'p99_ms': round(p99, 4), 'max_ms': round(samples[-1], 4),
        'mean_ms': round(statistics.fmean(samples), 4),
        'ops_per_sec': round(1000.0 / statistics.fmean(samples), 1),
    }, ensure_ascii=False), flush=True)
    return {'bench': name, 'p50_ms': round(p50, 4), 'p95_ms': round(p95, 4),
            'ops_per_sec': round(1000.0 / statistics.fmean(samples), 1)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--api', default=os.environ.get('QA_PERF_API_BASE', 'http://127.0.0.1:15000'),
                    help='用于隔离门禁校验 /health database 的 API 网关（默认 127.0.0.1:15000；隔离栈用偏移端口）')
    ap.add_argument('--iterations', type=int, default=300)
    ap.add_argument('--report', default='')
    args = ap.parse_args()
    # 纯 CPU 微基准不连栈，但仍先过隔离门禁：防止在共享业务库环境下无意运行性能脚本
    _assert_isolated_stack(args.api, 'API 网关（隔离门禁校验目标）')
    results = []

    # 1) JWT HS256 签发 + 校验（api_gateway token_service 口径）
    try:
        import jwt as pyjwt
        import secrets
        secret = os.environ.get('MICROBENCH_JWT_SECRET') or secrets.token_hex(32)
        payload = {'sub': '1', 'username': 'admin', 'role_id': 1, 'exp': int(time.time()) + 3600}
        token = pyjwt.encode(payload, secret, algorithm='HS256')
        results.append(_bench('jwt_decode_hs256',
                              lambda: pyjwt.decode(token, secret, algorithms=['HS256']),
                              args.iterations))
        results.append(_bench('jwt_encode_hs256',
                              lambda: pyjwt.encode(payload, secret, algorithm='HS256'),
                              max(50, args.iterations // 5)))
    except Exception as exc:  # noqa: BLE001
        print('jwt bench skipped:', exc)

    # 2) bcrypt 校验（登录热路径；cost=12 默认）
    try:
        import bcrypt
        hashed = bcrypt.hashpw(b'microbench-password', bcrypt.gensalt())
        results.append(_bench('bcrypt_checkpw_cost12',
                              lambda: bcrypt.checkpw(b'microbench-password', hashed),
                              max(5, min(30, args.iterations // 10))))
    except Exception as exc:  # noqa: BLE001
        print('bcrypt bench skipped:', exc)

    # 3) RSA-OAEP/SHA-256 解密（网关登录口令解密路径；密钥 2048）
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding, rsa
        private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        public_key = private_key.public_key()
        ciphertext = public_key.encrypt(
            b'microbench-password',
            padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),
                         algorithm=hashes.SHA256(), label=None))
        results.append(_bench('rsa_oaep_decrypt_2048',
                              lambda: private_key.decrypt(
                                  ciphertext,
                                  padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),
                                               algorithm=hashes.SHA256(), label=None)),
                              max(20, args.iterations // 2)))
        # PEM 公钥加载（每次登录 encryption-key 路径会解析/返回公钥）
        pem = public_key.public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        results.append(_bench('rsa_load_pem_public_key',
                              lambda: serialization.load_pem_public_key(pem),
                              max(20, args.iterations // 2)))
    except Exception as exc:  # noqa: BLE001
        print('rsa bench skipped:', exc)

    # 4) 列表响应 JSON 序列化（200 条任务列表项的典型载荷）
    items = [{
        'id': i, 'name': f'任务_{i}', 'status': 'completed',
        'total_cases': 12, 'completed_cases': 12, 'failed_cases': 0,
        'created_at': '2026-12-30T08:00:00', 'updated_at': '2026-12-30T08:10:00',
        'device_types': ['phone'], 'tags': ['回归'], 'is_favorite': False,
    } for i in range(200)]
    body = {'success': True, 'code': 200, 'message': '',
            'data': {'items': items, 'total': 646, 'page': 1, 'per_page': 20, 'pages': 33}}
    results.append(_bench('json_dumps_200_task_items',
                          lambda: json.dumps(body, ensure_ascii=False, default=str),
                          max(50, args.iterations // 2)))

    if args.report:
        with open(args.report, 'w', encoding='utf-8') as fh:
            json.dump(results, fh, ensure_ascii=False, indent=2)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
