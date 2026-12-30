# -*- coding: utf-8 -*-
"""用例卫生与防腐守卫（轻量、静态为主、毫秒级）。

固化 tests/README.md 的禁止项与 quarantine 7 天闭环：
1. tests 中的项目模块 import 必须能解析到真实模块文件（退役/改名模块引用即红）；
2. tests 中的仓库相对路径字面量必须存在（合成路径白名单显式登记）；
3. 禁止永久 skip（pytest.mark.skip 无理由）/ 无理由 xfail / 无消息 pytest.skip；
4. 参数化 id 不得来自时间戳 / 随机值 / 内存地址 / 二进制字节，收集后的 nodeid
   不得含内存地址或二进制转义；
5. 注册表计数断言必须走 tests/support/agent_tool_counts.py 单一常量，不得在
   用例里直接与数字字面量比较；
6. quarantine 条目不得过期（登记日 + 7 天），且用例上的 quarantine 标记必须
   在 tests/quarantine.md 登记；
7. tests/README.md 必须记录 tests/unit 当前全部模块目录（防目录漂移失文档）。
"""
from __future__ import annotations

import ast
import datetime as _dt
import functools
import os
import re
from pathlib import Path

# BaseConfig 导入期校验兜底（守卫本身纯静态，不触库/网；teardown 日志夹具会导入 shared）
os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
TESTS_DIR = PROJECT_ROOT / 'tests'
UNIT_DIR = TESTS_DIR / 'unit'
QUARANTINE_MD = TESTS_DIR / 'quarantine.md'
TESTS_README = TESTS_DIR / 'README.md'
TOOL_COUNTS_MODULE = 'tests/support/agent_tool_counts.py'

# 项目一级包（import 扫描范围）
PROJECT_PACKAGES = {
    'shared', 'task_service', 'e2e_test_service', 'api_test_service',
    'evaluation_service', 'report_service', 'algorithm_service',
    'auth_service', 'device_service', 'audio_service', 'transfer_agent',
    'agent_service', 'analysis_service', 'api_gateway', 'scripts',
    'mock_services', 'tests',
}

# 合成路径白名单：容器/沙箱/技能包内的虚拟文件（非仓库文件），或「断言不存在」的
# 退役脚本路径。新增白名单须在此注明原因。
SYNTHETIC_PATH_ALLOWLIST = {
    # 沙箱容器内工作目录 / 逃逸探针路径
    'scripts/main.py', 'scripts/x.py', 'scripts/other.py', 'scripts/run.py',
    'scripts/nope.py', 'scripts/../../outside.py', 'scripts//../x.py',
    'tests/test_smoke.py', 'tests/registry_resolve.py',
    'tests/test_contract_openai.py',
    # Skill 包引用文件占位
    'skills/tag-group/references/x.md',
    # 断言「已随统一种子移除」的旧迁移脚本（期望不存在）
    'scripts/migrations/202609/seed_turn_eval.py',
    'scripts/migrations/202610/seed_turn_eval.py',
}

_PATH_PREFIXES = (
    'scripts/', 'docker/', 'shared/', 'frontend-react/', 'api_gateway/',
    'task_service/', 'e2e_test_service/', 'api_test_service/',
    'evaluation_service/', 'report_service/', 'algorithm_service/',
    'auth_service/', 'device_service/', 'audio_service/', 'transfer_agent/',
    'agent_service/', 'analysis_service/', 'doc/', 'docs/', 'skills/',
    'mock_services/', 'tests/',
)
_PATH_LITERAL_RE = re.compile(
    r'^[A-Za-z0-9_./\-]+\.(py|ts|tsx|js|jsx|json|md|yaml|yml|txt|proto|sql|'
    r'ps1|cmd|sh|html|css)$')


def _iter_test_files():
    for dirpath, dirs, files in os.walk(TESTS_DIR):
        dirs[:] = [d for d in dirs if d != '__pycache__']
        for name in sorted(files):
            if name.endswith('.py'):
                yield Path(dirpath) / name


def _iter_ast(path: Path):
    """解析结果按 (路径, mtime) 缓存：多个守卫共享一次 AST 解析（全目录 ~1s）。"""
    return _parse_cached(str(path), path.stat().st_mtime_ns)


@functools.lru_cache(maxsize=None)
def _parse_cached(path_str: str, _mtime_ns: int):
    try:
        source = Path(path_str).read_text(encoding='utf-8', errors='replace')
    except OSError:
        return None, None
    try:
        return source, ast.parse(source)
    except SyntaxError:
        return source, None


def _module_exists(module: str) -> bool:
    parts = module.split('.')
    base = PROJECT_ROOT.joinpath(*parts)
    return (base.with_suffix('.py').is_file()
            or (base / '__init__.py').is_file()
            or base.is_dir())


def _is_guard_call(node) -> bool:
    return (isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == 'raises')


def _collect_imports(node, guarded=False, out=None):
    """递归收集非 guarding 上下文（pytest.raises / try-except ImportError）内的 import。"""
    if out is None:
        out = []
    if isinstance(node, ast.With):
        is_guard = guarded or any(_is_guard_call(i.context_expr)
                                  for i in node.items)
        for item in node.items:
            _collect_imports(item.context_expr, is_guard, out)
        for stmt in node.body:
            _collect_imports(stmt, is_guard, out)
        return out
    if isinstance(node, ast.Try):
        catches_import_error = any(
            any(isinstance(n, ast.Name) and n.id in ('ImportError', 'ModuleNotFoundError')
                for n in ast.walk(h.type) if isinstance(n, ast.Name))
            for h in node.handlers if h.type is not None)
        for stmt in node.body:
            _collect_imports(stmt, guarded or catches_import_error, out)
        for h in node.handlers:
            for stmt in h.body:
                _collect_imports(stmt, guarded, out)
        for stmt in (node.orelse or []) + (node.finalbody or []):
            _collect_imports(stmt, guarded, out)
        return out
    if isinstance(node, ast.Import):
        for alias in node.names:
            out.append((alias.name, node.lineno, guarded))
        return out
    if isinstance(node, ast.ImportFrom):
        if node.level == 0 and node.module:
            out.append((node.module, node.lineno, guarded))
        return out
    for child in ast.iter_child_nodes(node):
        _collect_imports(child, guarded, out)
    return out


# ---------------------------------------------------------------- 1. 失效引用

def test_imports_of_project_modules_resolve():
    missing = []
    for path in _iter_test_files():
        _, tree = _iter_ast(path)
        if tree is None:
            continue
        for module, lineno, guarded in _collect_imports(tree):
            top = module.split('.')[0]
            if top not in PROJECT_PACKAGES or guarded:
                continue
            if not _module_exists(module):
                rel = path.relative_to(PROJECT_ROOT).as_posix()
                missing.append(f'{rel}:{lineno} import {module}')
    assert not missing, '测试引用了不存在的模块（模块已删/改名请同步测试）：' + '; '.join(missing[:20])


def test_path_literals_point_to_existing_files():
    missing = []
    for path in _iter_test_files():
        _, tree = _iter_ast(path)
        if tree is None:
            continue
        rel = path.relative_to(PROJECT_ROOT).as_posix()
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
                continue
            value = node.value
            if not value.startswith(_PATH_PREFIXES):
                continue
            if not _PATH_LITERAL_RE.match(value):
                continue
            if any(ch in value for ch in '{}$*<>%\n\t'):
                continue
            if value in SYNTHETIC_PATH_ALLOWLIST:
                continue
            if not (PROJECT_ROOT / value).exists():
                missing.append(f'{rel}:{node.lineno} -> {value}')
    assert not missing, '测试引用的仓库相对路径不存在：' + '; '.join(missing[:20])


# ---------------------------------------------------------------- 2. skip/xfail

def _decorator_name(node) -> str:
    return ast.unparse(node)


def test_no_permanent_unmarked_skip_or_xfail():
    offenders = []
    for path in _iter_test_files():
        _, tree = _iter_ast(path)
        if tree is None:
            continue
        rel = path.relative_to(PROJECT_ROOT).as_posix()
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for dec in node.decorator_list:
                src = _decorator_name(dec)
                # 永久 skip（无理由）一律禁止；skipif / xfail 必须带 reason
                if re.match(r'pytest\.mark\.skip$', src) or (
                        'pytest.mark.skip(' in src and 'reason' not in src):
                    offenders.append(f'{rel}:{node.lineno} {node.name} {src}')
                if 'pytest.mark.xfail' in src and 'reason' not in src:
                    offenders.append(f'{rel}:{node.lineno} {node.name} {src}')
                if src.startswith('pytest.mark.skipif') and 'reason' not in src:
                    offenders.append(f'{rel}:{node.lineno} {node.name} {src}')
            for sub in ast.walk(node):
                if (isinstance(sub, ast.Call)
                        and isinstance(sub.func, ast.Attribute)
                        and sub.func.attr in ('skip', 'xfail')
                        and isinstance(sub.func.value, ast.Name)
                        and sub.func.value.id == 'pytest'):
                    has_msg = bool(sub.args) and isinstance(
                        sub.args[0], (ast.Constant, ast.JoinedStr))
                    if not has_msg:
                        offenders.append(
                            f'{rel}:{sub.lineno} pytest.{sub.func.attr}(无消息)')
    assert not offenders, '禁止无理由永久 skip / xfail：' + '; '.join(offenders[:20])


# ---------------------------------------------------------------- 3. 参数化 id

_RISKY_PARAM_RE = re.compile(
    r'time\.time\(|datetime\.now\(|\buuid\b|random\.|os\.urandom|'
    r'(?<![A-Za-z_])id\(|_excel_.*bytes|bytes\(')


def test_parametrize_ids_have_no_time_random_or_binary_values():
    offenders = []
    for path in _iter_test_files():
        source, tree = _iter_ast(path)
        if tree is None:
            continue
        rel = path.relative_to(PROJECT_ROOT).as_posix()
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == 'parametrize'):
                continue
            src = ast.unparse(node)
            ids_kw = next((kw for kw in node.keywords if kw.arg == 'ids'), None)
            if ids_kw is not None and not _RISKY_PARAM_RE.search(ast.unparse(ids_kw.value)):
                # 显式稳定 ids 已覆盖默认自动 id，底层数据生成方式不影响用例 id
                continue
            if _RISKY_PARAM_RE.search(src):
                offenders.append(f'{rel}:{node.lineno} {src[:120]}')
    assert not offenders, '参数化 id 不得依赖时间/随机/二进制字节：' + '; '.join(offenders[:10])


def test_collected_nodeids_have_no_memory_address_or_binary_bytes(request):
    bad = []
    for item in request.session.items:
        nodeid = str(getattr(item, 'nodeid', ''))
        if 'tests/unit/' not in nodeid.replace('\\', '/'):
            continue
        if re.search(r'0x[0-9a-fA-F]{8,}', nodeid) or '\\x' in nodeid:
            bad.append(nodeid[:160])
    assert not bad, '用例收集 id 含内存地址/二进制转义（参数化数据不可直接做 id）：' + '; '.join(bad[:10])


# ---------------------------------------------------------------- 4. 注册表计数

_REGISTRY_COLLECTIONS = (
    'mcp_registry.TOOLS', 'INTENT_TOOLS', 'TOOL_INDEX',
    'INTENT_TOOL_BY_NAME', 'coverage.EXTERNAL_ONLY', 'coverage.rows',
)


def test_registry_count_assertions_use_shared_constants():
    """禁止 len(注册表) == 数字字面量；统一使用 tests/support/agent_tool_counts.py。"""
    offenders = []
    for path in _iter_test_files():
        rel = path.relative_to(PROJECT_ROOT).as_posix()
        if rel == TOOL_COUNTS_MODULE or rel.endswith('test_hygiene_guards.py'):
            continue
        _, tree = _iter_ast(path)
        if tree is None:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Compare):
                continue
            src = ast.unparse(node)
            has_len = any(
                isinstance(c, ast.Call) and isinstance(c.func, ast.Name)
                and c.func.id == 'len' for c in [node.left] + list(node.comparators))
            if not has_len:
                continue
            if not any(coll in src for coll in _REGISTRY_COLLECTIONS):
                continue
            if re.search(r'\b(20[0-9]|3[0-9])\b', src):
                offenders.append(f'{rel}:{node.lineno} {src[:120]}')
    assert not offenders, (
        '注册表计数断言不得硬编码数字，请从 tests/support/agent_tool_counts.py 导入：'
        + '; '.join(offenders[:10]))


def test_tool_count_constants_have_single_definition():
    offenders = []
    for path in _iter_test_files():
        rel = path.relative_to(PROJECT_ROOT).as_posix()
        if rel == TOOL_COUNTS_MODULE:
            continue
        _, tree = _iter_ast(path)
        if tree is None:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if (isinstance(target, ast.Name)
                            and target.id.endswith('_TOOL_COUNT')
                            and isinstance(node.value, ast.Constant)
                            and isinstance(node.value.value, int)):
                        offenders.append(f'{rel}:{node.lineno} {target.id}={node.value.value}')
    assert not offenders, '工具总数常量只能定义在 tests/support/agent_tool_counts.py：' + '; '.join(offenders)


# ---------------------------------------------------------------- 5. quarantine

def _quarantine_rows():
    text = QUARANTINE_MD.read_text(encoding='utf-8')
    rows = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith('|'):
            continue
        cells = [c.strip() for c in stripped.strip('|').split('|')]
        if len(cells) < 4:
            continue
        case = cells[0].strip('` ')
        if '::' not in case or not case.startswith('tests/'):
            continue
        dates = re.findall(r'\d{4}-\d{2}-\d{2}', stripped)
        if len(dates) < 2:
            continue
        rows.append((case, _dt.date.fromisoformat(dates[0]),
                     _dt.date.fromisoformat(dates[1])))
    return rows


def test_quarantine_entries_not_expired():
    assert QUARANTINE_MD.is_file(), 'missing tests/quarantine.md'
    text = QUARANTINE_MD.read_text(encoding='utf-8')
    assert '当前隔离清单' in text, 'quarantine 清单缺少「当前隔离清单」章节'
    today = _dt.date.today()
    rows = _quarantine_rows()
    # 清单允许为空（全部隔离缺陷修复后清零），但登记行格式必须可解析
    expired = []
    for case, registered, deadline in rows:
        if deadline < today or registered > today:
            expired.append(f'{case} 登记 {registered} 截止 {deadline}')
        if (deadline - registered).days != 7:
            expired.append(f'{case} 隔离期不是 7 天（{registered}→{deadline}）')
    assert not expired, (
        f'quarantine 过期或超期（今日 {today}）必须修复/删除，不得续期：'
        + '; '.join(expired))


def test_every_quarantine_marker_is_documented():
    listed = {case for case, _, _ in _quarantine_rows()}
    marked = set()
    for path in _iter_test_files():
        _, tree = _iter_ast(path)
        if tree is None:
            continue
        rel = path.relative_to(PROJECT_ROOT).as_posix()
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for dec in node.decorator_list:
                if 'pytest.mark.quarantine' in ast.unparse(dec):
                    marked.add(f'{rel}::{node.name}')
    assert marked == listed, (
        'quarantine 标记与 tests/quarantine.md 不一致：'
        f'未登记={sorted(marked - listed)} 无标记={sorted(listed - marked)}')


# ---------------------------------------------------------------- 6. 文档

def test_tests_readme_documents_unit_modules():
    readme = TESTS_README.read_text(encoding='utf-8')
    modules = sorted(
        p.name for p in UNIT_DIR.iterdir()
        if p.is_dir() and p.name != '__pycache__' and not p.name.startswith('.')
    )
    missing = [m for m in modules if f'`{m}/`' not in readme and f'`{m}`' not in readme]
    assert not missing, f'tests/README.md 未记录 tests/unit 模块目录：{missing}'
