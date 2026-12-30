# -*- coding: utf-8 -*-
"""RBAC 种子：需要算法关联操作的角色必须持有 ``algorithm:read``。

背景（严格算法关联守卫）：
- 设备新增/更新必须关联 ``supported_algorithms``（后端校验算法存在性，前端下拉
  数据源 ``GET /algorithm/options`` 受 ``algorithm:read`` 门控）；
- 用例新增/更新/导入、音频 URL 导入/批量标注、评估维度关联算法等同样需要读取
  算法定义；这些写入口的角色若缺 ``algorithm:read``，前端拿不到算法选项，用户
  无法完成新增/更新。

本文件以 ``scripts/seed_data.json``（RBAC 事实源）做静态断言：
1. ``algorithm:read`` 权限点已注册；
2. ``device_admin`` 获授 ``algorithm:read``（且仅获授只读，不越权授写权限）；
3. 所有持有算法关联写权限的角色（设备/用例/音频/评估/SPL/实验室/播放设备等）
   都必须同时持有 ``algorithm:read``（admin 以 ``*`` 通配覆盖）；
4. 不参与算法关联的纯只读/展示角色（``guest``）不被过度授权；
5. ``role_permissions`` 无重复、外键引用均可解析。
"""
import json
import os

os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))
SEED_DATA = os.path.join(PROJECT_ROOT, 'scripts', 'seed_data.json')

# 写入路径会落算法关联字段的权限码（按网关路由与 schema 核对）
ALGORITHM_ASSOCIATION_WRITE_PERMS = {
    # 设备新增/更新 supported_algorithms、设备导入导出
    'device:create', 'device:update',
    # 用例新增/更新/复制/导入 algorithm_type
    'testcase:create', 'testcase:update', 'testcase:copy',
    'testcase:import_export',
    # 音频上传/URL 导入/批量标注 algorithm_type
    'audio:upload', 'audio:update',
    # 评估维度新增/更新/导入主维度与子维度关联算法
    'evaluation:dim_manage', 'evaluation:import_export',
    # SPL 映射 / 数字 SPL / 实验室 / 播放设备的算法关联字段
    'spl:create', 'spl:update',
    'digital_spl:create', 'digital_spl:update',
    'lab:create', 'lab:update',
    'playback:create', 'playback:update',
}


def _load_rbac():
    with open(SEED_DATA, encoding='utf-8') as handle:
        tables = json.load(handle)['tables']
    role_names = {row['id']: row['name'] for row in tables['roles']}
    perm_names = {row['id']: row['name'] for row in tables['permissions']}
    granted = {}
    for row in tables['role_permissions']:
        granted.setdefault(role_names[row['role_id']], set()).add(
            perm_names[row['permission_id']])
    return tables, role_names, perm_names, granted


def test_algorithm_read_permission_registered():
    _, _, perm_names, _ = _load_rbac()
    assert 'algorithm:read' in perm_names.values()


def test_device_admin_granted_algorithm_read_only():
    """设备管理员需要读算法以关联设备，但不得借此获得算法配置写权限。"""
    _, _, _, granted = _load_rbac()
    device_perms = granted['device_admin']
    assert 'algorithm:read' in device_perms
    assert {p for p in device_perms if p.startswith('algorithm:')} == {
        'algorithm:read'}


def test_every_role_with_algorithm_association_writes_can_read_algorithm():
    """任何持有算法关联写权限的内置角色都必须能读算法（admin 由 * 通配覆盖）。"""
    _, _, _, granted = _load_rbac()
    for role, perms in granted.items():
        if '*' in perms:
            continue
        if perms & ALGORITHM_ASSOCIATION_WRITE_PERMS:
            assert 'algorithm:read' in perms, (
                f'角色 {role} 持有算法关联写权限但缺 algorithm:read')


def test_guest_not_over_granted_algorithm_permissions():
    """游客为纯只读展示角色（无算法关联写入口），不授予任何算法权限。"""
    _, _, _, granted = _load_rbac()
    guest_perms = granted['guest']
    assert not {p for p in guest_perms if p.startswith('algorithm:')}


def test_project_manager_keeps_read_only_algorithm_access():
    """项目经理只读查看任务/报告，仅保留 algorithm:read，不越权授写权限。"""
    _, _, _, granted = _load_rbac()
    manager_algorithm = {p for p in granted['project_manager']
                         if p.startswith('algorithm:')}
    assert manager_algorithm == {'algorithm:read'}


def test_seed_role_permissions_well_formed_and_unique():
    tables, role_names, perm_names, _ = _load_rbac()
    pairs = [(row['role_id'], row['permission_id'])
             for row in tables['role_permissions']]
    assert len(pairs) == len(set(pairs)), 'role_permissions 存在重复 (role_id, permission_id)'
    for role_id, permission_id in pairs:
        assert role_id in role_names, f'未知 role_id={role_id}'
        assert permission_id in perm_names, f'未知 permission_id={permission_id}'
