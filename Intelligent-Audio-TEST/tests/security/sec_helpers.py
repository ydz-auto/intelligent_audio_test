# -*- coding: utf-8 -*-
"""QA 安全黑盒探针公共工具（仅限回环地址本地测试栈：localhost / localhost.localdomain / 127.0.0.0/8 / ::1）。

约束：
- 不打印/落盘明文密码、Token、Cookie；
- 账号统一 qa_sec_<时间戳> 前缀，用完经管理员接口清理。
"""
import base64
import hashlib
import hmac as _hmac
import json
import os
import time
from urllib.parse import urlsplit

import requests
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

GATEWAY = os.environ.get('SEC_GATEWAY', 'http://localhost:15000')
FRONTEND = os.environ.get('SEC_FRONTEND', 'http://localhost:15173')
AUTH_DIRECT = os.environ.get('SEC_AUTH_DIRECT', 'http://localhost:15009')

# 管理员引导账号凭据只从环境变量读取（仓库不落任何明文口令）。
# 本地 dev 栈：账号/口令按 docker/.env 的 DEV_DEFAULT_USERNAME /
# DEV_DEFAULT_PASSWORD 配置，由运行者 export 后执行测试；未设置时 conftest skip。
ADMIN_USER = os.environ.get('SEC_ADMIN_USER', 'admin')
ADMIN_PASSWORD = os.environ.get('SEC_ADMIN_PASSWORD', '')

S = requests.Session()
S.trust_env = False

# 默认请求超时（秒）；共享机上负载高时可经 SEC_TIMEOUT 放宽，不改变默认口径
_DEFAULT_TIMEOUT = float(os.environ.get('SEC_TIMEOUT', '20'))

_ENC_KEY_CACHE = {}


def enc(password: str) -> dict:
    """按登录 RSA 公钥（OAEP-SHA256）加密口令，返回提交字段。"""
    doc = _ENC_KEY_CACHE.get('v')
    if doc is None:
        r = S.get(f'{GATEWAY}/api/v1/auth/login/encryption-key', timeout=10)
        doc = r.json()
        _ENC_KEY_CACHE['v'] = doc
    pub = serialization.load_pem_public_key(doc['public_key'].encode())
    ct = pub.encrypt(password.encode(), padding.OAEP(
        mgf=padding.MGF1(algorithm=hashes.SHA256()),
        algorithm=hashes.SHA256(), label=None))
    return {
        'password_encrypted': base64.b64encode(ct).decode(),
        'encryption_key_id': doc['kid'],
    }


def login(username: str, password: str) -> str:
    payload = {'username': username, **enc(password)}
    r = S.post(f'{GATEWAY}/api/v1/auth/login', json=payload,
               timeout=max(_DEFAULT_TIMEOUT, 15))
    if r.status_code != 200:
        raise RuntimeError(f'login failed for {username}: HTTP {r.status_code}')
    return r.json()['access_token']


def h(token: str, extra: dict = None) -> dict:
    hh = {'Authorization': f'Bearer {token}'}
    if extra:
        hh.update(extra)
    return hh


def call(method: str, path: str, token: str = None, **kw):
    hh = kw.pop('headers', {}) or {}
    if token:
        hh = {**hh, **h(token)}
    kw.setdefault('timeout', _DEFAULT_TIMEOUT)
    try:
        r = S.request(method, f'{GATEWAY}{path}', headers=hh, **kw)
        return r.status_code, r
    except Exception as e:  # noqa: BLE001
        return -1, str(e)


def b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode()


def forge_jwt(payload: dict, secret: str = None, alg: str = 'HS256') -> str:
    """构造伪造/篡改 JWT（仅用于负向测试，不用于获得真实访问）。"""
    if alg.lower() == 'none':
        header = {'alg': 'none', 'typ': 'JWT'}
    else:
        header = {'alg': alg, 'typ': 'JWT'}
    hp = b64u(json.dumps(header, separators=(',', ':')).encode())
    pp = b64u(json.dumps(payload, separators=(',', ':')).encode())
    signing_input = f'{hp}.{pp}'
    if alg.lower() == 'none':
        return signing_input + '.'
    sig = _hmac.new((secret or 'x').encode(), signing_input.encode(),
                    hashlib.sha256).digest()
    return signing_input + '.' + b64u(sig)


def stack_ready() -> bool:
    try:
        r = S.get(f'{GATEWAY}/health', timeout=3)
        return r.status_code == 200
    except Exception:  # noqa: BLE001
        return False


def gateway_offset():
    """由网关端口推导隔离栈 offset（base 5000 + offset）；无法推导返回 None。"""
    try:
        port = urlsplit(GATEWAY).port
    except ValueError:
        return None
    if port is None or port < 5000:
        return None
    return port - 5000


def direct_service_ports():
    """隔离栈各直连 HTTP 服务端口（与 docker/run_stack_iso.HTTP_PORTS 同源）。"""
    offset = gateway_offset()
    if offset is None:
        return None
    return [5009 + offset, 5001 + offset, 5006 + offset, 5007 + offset,
            5004 + offset]


def health_doc() -> dict:
    """GET /health 返回 JSON（不可用/非 JSON 返回空 dict，供隔离库护栏校验）。"""
    try:
        r = S.get(f'{GATEWAY}/health', timeout=max(_DEFAULT_TIMEOUT, 5))
        if r.status_code != 200:
            return {}
        payload = r.json()
        return payload if isinstance(payload, dict) else {}
    except Exception:  # noqa: BLE001
        return {}
