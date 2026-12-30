/**
 * 角色模型与访问策略单测（以数据库 / scripts/seed_data.json 实际权限为事实源）：
 * - 8 个系统内置角色权限码与 DB 实际一致（tester 119 / algo_engineer 108 /
 *   device_admin 32 含 algorithm:read / guest 10 / test_manager 119 /
 *   project_manager 30 / dev_manager 108；admin 持 * 通配）；
 * - 算法功能访问规则为「algorithm:read 且非 device_admin」：device_admin 仅设备关联只读，
 *   自定义角色持 algorithm:read 不被白名单误拒；
 * - 角色判定辅助（role_id / 角色名归一）兜底不猜测未知角色。
 */
import { describe, expect, it } from 'vitest'

import {
  ALGORITHM_ACCESS_DENIED_ROLES,
  ROLE_META,
  SYSTEM_ROLES,
  getSystemRole,
  roleCodeFromId,
  roleCodeFromName,
} from '@/domain/models/role'
import { ALGORITHM_READ_ACCESS, canAccessAlgorithmFeatures, satisfiesAccess } from '@/domain/models/user'

function algorithmPerms(roleCode: string): string[] {
  return (getSystemRole(roleCode)?.permissions ?? [])
    .filter((code) => code.startsWith('algorithm:'))
    .sort()
}

describe('SYSTEM_ROLES 同步 DB 实际权限', () => {
  it('包含种子全部 8 个系统内置角色，角色码齐备', () => {
    expect(SYSTEM_ROLES.map((role) => role.code)).toEqual([
      'admin',
      'tester',
      'algo_engineer',
      'device_admin',
      'guest',
      'test_manager',
      'project_manager',
      'dev_manager',
    ])
    expect(Object.keys(ROLE_META).sort()).toEqual(
      [...SYSTEM_ROLES.map((role) => role.code)].sort()
    )
  })

  it('各角色权限点数与数据库/seed_data.json 实际权限一致（不按旧设计文档数字写断言）', () => {
    const counts = Object.fromEntries(
      SYSTEM_ROLES.map((role) => [role.code, role.permissions.length])
    )
    expect(counts).toEqual({
      admin: 2,
      tester: 119,
      algo_engineer: 108,
      device_admin: 32,
      guest: 10,
      test_manager: 119,
      project_manager: 30,
      dev_manager: 108,
    })
  })

  it('device_admin 新获 algorithm:read，且仅持只读码（不越权算法写权限）', () => {
    expect(algorithmPerms('device_admin')).toEqual(['algorithm:read'])
  })

  it('algo_engineer / tester / test_manager / dev_manager 持算法配置全 5 码；project_manager 仅只读', () => {
    const allAlgorithm = [
      'algorithm:case_param_manage',
      'algorithm:definition_manage',
      'algorithm:group_manage',
      'algorithm:param_manage',
      'algorithm:read',
    ]
    for (const code of ['algo_engineer', 'tester', 'test_manager', 'dev_manager']) {
      expect(algorithmPerms(code)).toEqual(allAlgorithm)
    }
    expect(algorithmPerms('project_manager')).toEqual(['algorithm:read'])
  })

  it('guest 不授任何算法权限；admin 持 * 通配', () => {
    expect(algorithmPerms('guest')).toEqual([])
    expect(getSystemRole('admin')?.permissions).toContain('*')
  })

  it('所有持设备/用例/音频等算法关联写权限的角色都持 algorithm:read', () => {
    const associationWrites = [
      'device:create',
      'device:update',
      'testcase:create',
      'audio:upload',
      'evaluation:dim_manage',
      'spl:create',
    ]
    for (const role of SYSTEM_ROLES) {
      const holdsWrite = associationWrites.some((code) =>
        role.permissions.includes(code)
      )
      if (holdsWrite && !role.permissions.includes('*')) {
        expect(role.permissions, role.code).toContain('algorithm:read')
      }
    }
  })
})

describe('算法功能访问规则（algorithm:read 且非 device_admin）', () => {
  function userWith(roleCode: string, permissions: string[]) {
    return {
      id: '1',
      username: roleCode,
      displayName: roleCode,
      roleName: roleCode,
      roleCode,
      permissions,
    }
  }

  it('禁用角色仅 device_admin（仅设备关联只读 algorithm:read）', () => {
    expect(ALGORITHM_ACCESS_DENIED_ROLES).toEqual(['device_admin'])
  })

  it('device_admin 即便持 algorithm:read 也不开放算法配置页/算法切换', () => {
    const user = userWith('device_admin', ['algorithm:read', 'device:read'])
    expect(satisfiesAccess(user, ALGORITHM_READ_ACCESS)).toBe(false)
    expect(canAccessAlgorithmFeatures(user)).toBe(false)
  })

  it('algo_engineer / tester / project_manager 持 algorithm:read 正常放开', () => {
    for (const role of ['algo_engineer', 'tester', 'project_manager']) {
      expect(
        canAccessAlgorithmFeatures(userWith(role, ['algorithm:read'])),
        role
      ).toBe(true)
    }
  })

  it('自定义角色持 algorithm:read 不被固定系统角色白名单误拒；缺权限码仍拒绝', () => {
    expect(
      canAccessAlgorithmFeatures(userWith('custom_role', ['algorithm:read']))
    ).toBe(true)
    expect(
      canAccessAlgorithmFeatures(userWith('custom_role', ['report:read']))
    ).toBe(false)
  })

  it('admin 通配 * 放开', () => {
    expect(canAccessAlgorithmFeatures(userWith('admin', ['*']))).toBe(true)
  })
})

describe('角色码归一辅助', () => {
  it('roleCodeFromId 映射 8 个系统角色 id，未知/空返回空串', () => {
    expect(roleCodeFromId(1)).toBe('admin')
    expect(roleCodeFromId(3)).toBe('algo_engineer')
    expect(roleCodeFromId(4)).toBe('device_admin')
    expect(roleCodeFromId(8)).toBe('dev_manager')
    expect(roleCodeFromId(99)).toBe('')
    expect(roleCodeFromId(null)).toBe('')
  })

  it('roleCodeFromName 同时接受角色码、中文角色名与自定义角色名', () => {
    expect(roleCodeFromName('algo_engineer')).toBe('algo_engineer')
    expect(roleCodeFromName('算法工程师')).toBe('algo_engineer')
    expect(roleCodeFromName('设备管理员')).toBe('device_admin')
    expect(roleCodeFromName('自定义角色')).toBe('自定义角色')
    expect(roleCodeFromName('')).toBe('')
  })
})
