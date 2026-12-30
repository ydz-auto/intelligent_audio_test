# -*- coding: utf-8 -*-
"""近似的 Python 静态安全扫描（仓库未安装 ruff/bandit/mypy 时的替代检查）。

用法：python tests/security/static_scan.py
只读扫描 git 跟踪的 *.py：危险的动态执行、yaml/pickle 反序列化、
TLS 校验关闭、shell=True、生产代码中的动态 SQL 拼接、硬编码密钥。
"""
import ast
import re
import subprocess


def main():
    files = [
        f for f in subprocess.check_output(
            ['git', 'ls-files', '*.py'], text=True, encoding='utf-8',
            errors='replace').splitlines()
        if '_pb2' not in f
    ]
    res = {k: [] for k in (
        'eval', 'exec', 'yaml_unsafe', 'pickle', 'verify_false',
        'shell_true', 'sql_dynamic_prod', 'hardcoded_secret')}
    secret_pat = re.compile(
        r'(?i)(password|passwd|secret|api[_-]?key|token|access_key)'
        r'\s*[:=]\s*["\']([^"\']{6,})["\']')
    allow = re.compile(
        r'(?i)(example|changeme|your_|placeholder|dummy|test|mock|fake|'
        r'xxx|<|\$\{|os\.environ|getenv|redacted|masked|sandbox|secrets\.)')
    for f in files:
        try:
            src = open(f, encoding='utf-8', errors='replace').read()
            tree = ast.parse(src)
        except Exception:  # noqa: BLE001
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn = node.func
            if isinstance(fn, ast.Name) and fn.id in ('eval', 'exec'):
                res[fn.id].append((f, node.lineno, ast.unparse(node)[:90]))
            if isinstance(fn, ast.Attribute) and fn.attr in (
                    'load', 'loads', 'unsafe_load'):
                mod = ast.unparse(fn.value)
                if 'yaml' in mod:
                    kws = {k.arg: ast.unparse(k.value) for k in node.keywords
                           if k.arg}
                    if 'SafeLoader' not in kws.get('Loader', ''):
                        res['yaml_unsafe'].append(
                            (f, node.lineno, ast.unparse(node)[:90]))
                if any(x in mod for x in ('pickle', 'dill', 'marshal')):
                    res['pickle'].append(
                        (f, node.lineno, ast.unparse(node)[:90]))
            if isinstance(fn, ast.Attribute) and fn.attr in (
                    'get', 'post', 'put', 'delete', 'request', 'head'):
                mod = ast.unparse(fn.value)
                if any(x in mod for x in ('requests', 'httpx', 'session')):
                    for kw in node.keywords:
                        if kw.arg == 'verify' and ast.unparse(kw.value) == 'False':
                            res['verify_false'].append(
                                (f, node.lineno, ast.unparse(node)[:90]))
            if isinstance(fn, ast.Attribute) and fn.attr in (
                    'run', 'Popen', 'call', 'check_output', 'check_call'):
                for kw in node.keywords:
                    if kw.arg == 'shell' and ast.unparse(kw.value) == 'True':
                        res['shell_true'].append(
                            (f, node.lineno, ast.unparse(node)[:90]))
            if isinstance(fn, ast.Attribute) and fn.attr in (
                    'execute', 'executemany', 'text') and node.args:
                a = node.args[0]
                if isinstance(a, ast.JoinedStr) and not f.startswith(
                        ('tests/', 'scripts/')):
                    s = ast.unparse(a)
                    if any(w in s.lower() for w in (
                            'select', 'insert', 'update', 'delete')):
                        res['sql_dynamic_prod'].append(
                            (f, node.lineno, s[:120]))
        if not f.startswith('tests/'):
            for i, line in enumerate(src.splitlines(), 1):
                m = secret_pat.search(line)
                if m and not allow.search(line) and not line.strip().startswith('#'):
                    res['hardcoded_secret'].append(
                        (f, i, line.strip()[:120]))
    print(f'python files scanned: {len(files)}')
    for k, v in res.items():
        print(f'{k}: {len(v)}')
        for item in v[:15]:
            print(f'  {item[0]}:{item[1]} {item[2][:110]}')


if __name__ == '__main__':
    main()
