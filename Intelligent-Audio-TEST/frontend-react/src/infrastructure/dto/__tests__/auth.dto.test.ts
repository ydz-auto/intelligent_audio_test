/**
 * auth DTO 单测（角色名映射，INT-1226）：
 * - toAuthUser：登录响应 role_name（角色码）→ ROLE_META 中文名（admin→超级管理员…）；
 *   未知码/空串沿用原值。
 * - toAuthUserFromMe：/auth/me 契约缺 role_name，roleName 由 fallbackRoleName 兜底，
 *   同样照 ROLE_META 映射中文名，不因缺字段清空。
 */
import { describe, expect, it } from 'vitest'

import {
  toAuthUser,
  toAuthUserFromMe,
} from '@/infrastructure/dto/auth.dto'

describe('auth.dto 角色名映射（INT-1226）', () => {
  describe('toAuthUser（登录响应）', () => {
    it('admin → 超级管理员', () => {
      const user = toAuthUser({
        id: 1,
        username: 'admin',
        role_id: 1,
        role_name: 'admin',
        permissions: ['*'],
      })
      expect(user.roleName).toBe('超级管理员')
      expect(user.roleCode).toBe('admin')
    })

    it('tester → 测试工程师', () => {
      const user = toAuthUser({
        id: 2,
        username: 'tester',
        role_id: 2,
        role_name: 'tester',
        permissions: ['task:read'],
      })
      expect(user.roleName).toBe('测试工程师')
      expect(user.roleCode).toBe('tester')
    })

    it('device_admin 角色码原样保留（新种子获授 algorithm:read）', () => {
      const user = toAuthUser({
        id: 7,
        username: 'device_admin',
        role_id: 4,
        role_name: 'device_admin',
        permissions: ['algorithm:read', 'device:read'],
      })
      expect(user.roleName).toBe('设备管理员')
      expect(user.roleCode).toBe('device_admin')
    })

    it('未知角色码沿用原码', () => {
      const user = toAuthUser({
        id: 3,
        username: 'custom',
        role_id: 9,
        role_name: '自定义角色',
        permissions: [],
      })
      expect(user.roleName).toBe('自定义角色')
      expect(user.roleCode).toBe('自定义角色')
    })

    it('role_name 空串 → 空串', () => {
      const user = toAuthUser({
        id: 4,
        username: 'x',
        role_id: null,
        role_name: '',
        permissions: [],
      })
      expect(user.roleName).toBe('')
    })

    it('display_name 优先作为 displayName，空则兜底 username', () => {
      const named = toAuthUser({
        id: 5,
        username: 'y30013820',
        display_name: '张三',
        role_id: 2,
        role_name: 'tester',
        permissions: [],
      })
      expect(named.username).toBe('y30013820')
      expect(named.displayName).toBe('张三')

      const fallback = toAuthUser({
        id: 6,
        username: 'y30013820',
        display_name: '   ',
        role_id: 2,
        role_name: 'tester',
        permissions: [],
      })
      expect(fallback.displayName).toBe('y30013820')
    })
  })

  describe('toAuthUserFromMe（/auth/me 会话恢复）', () => {
    it('fallback 传角色码 → 映射中文名', () => {
      const user = toAuthUserFromMe(
        { user_id: 369, username: '接线测试_admin', role_id: 1, permissions: ['*'] },
        'admin'
      )
      expect(user.username).toBe('接线测试_admin')
      expect(user.roleName).toBe('超级管理员')
      expect(user.roleCode).toBe('admin')
    })

    it('fallback 已是中文名 → 原样保留', () => {
      const user = toAuthUserFromMe(
        { user_id: 370, username: '接线测试_tester', role_id: 2, permissions: [] },
        '测试工程师'
      )
      expect(user.roleName).toBe('测试工程师')
      expect(user.roleCode).toBe('tester')
    })

    it('无 fallback → roleName 空串（不显示错角色）；roleCode 按 role_id 兜底系统角色', () => {
      const user = toAuthUserFromMe({
        user_id: 373,
        username: '接线测试_guest',
        role_id: 5,
        permissions: ['home:read'],
      })
      expect(user.roleName).toBe('')
      expect(user.roleCode).toBe('guest')
    })

    it('缓存角色名与 /auth/me role_id 冲突时以会话缓存为准（OAuth/刷新不丢角色）', () => {
      const user = toAuthUserFromMe(
        { user_id: 375, username: 'algo', role_id: 3, permissions: ['algorithm:read'] },
        '测试工程师'
      )
      expect(user.roleCode).toBe('tester')
      expect(user.roleName).toBe('测试工程师')
    })

    it('/auth/me 未知 role_id（自定义角色且无 fallback）→ roleCode 空串，不猜测', () => {
      const user = toAuthUserFromMe({
        user_id: 376,
        username: 'custom',
        role_id: 99,
        permissions: [],
      })
      expect(user.roleCode).toBe('')
    })

    it('/auth/me 返回 display_name 时优先映射为 displayName', () => {
      const user = toAuthUserFromMe(
        {
          user_id: 374,
          username: 'y30013820',
          display_name: '张三',
          role_id: 2,
          permissions: [],
        },
        'tester'
      )
      expect(user.username).toBe('y30013820')
      expect(user.displayName).toBe('张三')
    })
  })
})
