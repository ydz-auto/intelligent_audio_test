# -*- coding: utf-8 -*-
"""静态卫生/配置类安全回归（只读仓库文件，不发请求）。"""
import json
import os
import re
import subprocess

import pytest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))


def _git(*args):
    return subprocess.check_output(
        ['git', *args], cwd=PROJECT_ROOT, text=True, encoding='utf-8',
        errors='replace')


def test_no_env_or_private_key_tracked():
    tracked = _git('ls-files').splitlines()
    env_files = [f for f in tracked
                 if os.path.basename(f) == '.env' or f.endswith('/.env')]
    assert not env_files, f'被跟踪的 .env 文件: {env_files}'
    out = subprocess.run(
        ['git', 'grep', '-nE',
         r'BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY', '--', '.'],
        cwd=PROJECT_ROOT, capture_output=True, text=True,
        encoding='utf-8', errors='replace')
    assert out.returncode == 1, f'疑似私钥入库: {out.stdout[:300]}'


def test_prod_compose_has_no_fail_open_auth_defaults():
    path = os.path.join(PROJECT_ROOT, 'docker', 'docker-compose.prod.yml')
    text = open(path, encoding='utf-8').read()
    assert not re.search(r'JWT_SECRET:\s*\$\{JWT_SECRET:-[^}]+\}', text)
    assert not re.search(r'AUTH_MODE:\s*\$\{AUTH_MODE:-dev\}', text)


@pytest.mark.xfail(reason='SEC-13: 前端生产依赖 DOMPurify 3.4.13 / KaTeX 0.17 存在'
                          '已知 XSS 相关公告（pnpm audit）', strict=True)
def test_frontend_sanitizer_dependencies_patched():
    path = os.path.join(PROJECT_ROOT, 'frontend-react', 'package.json')
    pkg = json.load(open(path, encoding='utf-8'))
    deps = {**pkg.get('dependencies', {}), **pkg.get('devDependencies', {})}
    dompurify = deps.get('dompurify', '')
    nums = [int(x) for x in re.findall(r'\d+', dompurify)[:3]] or [0, 0, 0]
    assert tuple(nums) >= (3, 5, 0), f'dompurify={dompurify}'
