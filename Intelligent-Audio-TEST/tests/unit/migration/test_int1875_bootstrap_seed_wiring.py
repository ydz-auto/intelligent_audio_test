# -*- coding: utf-8 -*-
"""引导链「配置种子必须真的被引导链执行」守卫。

背景：INT-1875 的原始形态是「种子脚本随卡落盘，但集成合入时整份取了另一侧的
``docker/db_bootstrap_entrypoint.py``，追加项静默丢失」——新环境跑完引导链，
voice_llm 的 ``direction=output`` 声明与 ``source='api'`` 映射都没有来源。

配置种子现已统一为 ``scripts/seed.py`` + ``scripts/seed_data.json``（原 19 个
``seed_*.py`` 已删除）。本守卫钉住三件事（任一被删/被挤出末位即红）：

1. 统一种子在 ``BOOTSTRAP_STEPS`` 里出现两次：一次 ``--only rbac``（早于
   ``fix_users_schema_drift``，供后者种子管理员），一次全量 ``--apply``；
2. 全量那一步排在全部结构 DDL 之后、INT-1741 的 ``ANALYZE`` 兜底之前 ——
   分析后再写数据会让统计过期；
3. README 执行顺序总览登记了统一种子。
"""
import importlib.util
import os

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
_ENTRYPOINT = os.path.join(_REPO_ROOT, 'docker', 'db_bootstrap_entrypoint.py')

_SEED = 'scripts/seed.py'
_ANALYZE_1741 = 'scripts/migrations/202610/analyze_stale_statistics_int1741.py'
_FIX_USERS = 'scripts/migrations/202610/fix_users_schema_drift.py'


def _load_entrypoint():
    """只加载常量（模块级无副作用：psycopg2 在函数内 import）。"""
    spec = importlib.util.spec_from_file_location('_db_bootstrap_seed_wiring', _ENTRYPOINT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _step_indexes(steps, script_rel):
    return [idx for idx, step in enumerate(steps) if step[1] == script_rel]


def test_seed_step_is_in_bootstrap_chain():
    """统一配置种子必须被引导链执行（rbac 段 + 全量段各一次）。"""
    steps = _load_entrypoint().BOOTSTRAP_STEPS
    indexes = _step_indexes(steps, _SEED)
    assert len(indexes) == 2, (
        f'{_SEED} 应在 BOOTSTRAP_STEPS 里出现两次（rbac 段 + 全量段），实际 {len(indexes)} 次')
    args = [steps[i][2:] for i in indexes]
    assert ('--apply', '--only', 'rbac') in args, '缺少 rbac 段（fix_users_schema_drift 前置）'
    assert ('--apply',) in args, '缺少全量段（其余配置无来源）'


def test_rbac_segment_runs_before_bootstrap_user():
    """fix_users_schema_drift 依赖 roles 才能种子管理员。"""
    steps = _load_entrypoint().BOOTSTRAP_STEPS
    rbac_idx = next(i for i in _step_indexes(steps, _SEED)
                    if steps[i][2:] == ('--apply', '--only', 'rbac'))
    assert rbac_idx < _step_indexes(steps, _FIX_USERS)[0]


def test_full_seed_runs_before_analyze_last_step():
    """写数据的种子必须排在 INT-1741 的 ANALYZE 兜底之前（后者保持末位）。"""
    steps = _load_entrypoint().BOOTSTRAP_STEPS
    assert steps[-1][1] == _ANALYZE_1741, 'ANALYZE 兜底必须仍是引导链最后一步'
    full_idx = next(i for i in _step_indexes(steps, _SEED)
                    if steps[i][2:] == ('--apply',))
    assert full_idx < len(steps) - 1


def test_seed_declared_in_migrations_readme():
    """README 执行顺序总览里必须登记统一种子。"""
    with open(os.path.join(_REPO_ROOT, 'scripts', 'migrations', 'README.md'),
              encoding='utf-8') as fh:
        content = fh.read()
    assert 'scripts/seed.py' in content, 'README 缺 scripts/seed.py 的登记'
