/**
 * algorithm:read 新种子（device_admin 获授只读码）与设计复核后路由守卫回归：
 * - 开始测试(/start-test) 与旧链 /E2ETest /APITest 按实际权限判定：
 *   task:execute 完整交互态 / task:read_execute_view 只读观察；device_admin 即便持
 *   algorithm:read 也不得进入（跳 /403）；
 * - 算法配置(/AlgorithmConfig)：algorithm:read 且非 device_admin → 放行；
 *   device_admin 持码仍跳 /403；自定义角色持 algorithm:read 不再被白名单误拒。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { useAuthStore } from '@/infrastructure/stores/auth-store'
import type { AuthUser } from '@/domain/models/user'
import { Route as StartTestRoute } from '@/routes/_authenticated/start-test'
import { Route as E2ETestRoute } from '@/routes/_authenticated/E2ETest'
import { Route as APITestRoute } from '@/routes/_authenticated/APITest'
import { Route as AlgorithmConfigRoute } from '@/routes/_authenticated/AlgorithmConfig'

vi.mock('@/infrastructure/api/authApi', () => ({
  authApi: {
    login: vi.fn(),
    getMe: vi.fn(),
    logout: vi.fn(),
    getAuthMode: vi.fn(),
  },
}))

// 路由守卫测试只需 beforeLoad，不加载页面实现（避免测试环境引入 VChart 等重型依赖）
vi.mock('@/features/test-execution', () => ({
  TestExecutionPage: () => null,
}))
vi.mock('@/features/algorithm-config', () => ({
  AlgorithmConfigPage: () => null,
}))

function makeUser(
  roleCode: string,
  permissions: string[],
  roleName = roleCode
): AuthUser {
  return {
    id: '1',
    username: roleCode,
    displayName: roleCode,
    roleName,
    roleCode,
    permissions,
  }
}

const deviceAdmin = makeUser('device_admin', [
  'home:read',
  'device:read',
  'device:create',
  'algorithm:read',
])
const algoEngineer = makeUser('algo_engineer', [
  'home:read',
  'report:read',
  'task:read',
  'task:execute',
  'task:read_execute_view',
  'algorithm:read',
])
const tester = makeUser('tester', [
  'task:execute',
  'algorithm:read',
  'home:read',
])

function redirectOptions(err: unknown): {
  to?: string
  search?: { from?: string }
} {
  return (
    (err as { options?: { to?: string; search?: { from?: string } } })
      .options ?? {}
  )
}

function runGuard(
  beforeLoad: ((args: unknown) => unknown) | undefined,
  pathname: string
): Promise<unknown> {
  if (!beforeLoad) return Promise.resolve(undefined)
  return Promise.resolve().then(() =>
    beforeLoad({ location: { pathname, href: pathname } })
  )
}

function runStartTestGuard(): Promise<unknown> {
  return runGuard(
    StartTestRoute.options.beforeLoad as ((args: unknown) => unknown) | undefined,
    '/start-test'
  )
}

function runAlgorithmConfigGuard(): Promise<unknown> {
  return runGuard(
    AlgorithmConfigRoute.options.beforeLoad as
      | ((args: unknown) => unknown)
      | undefined,
    '/AlgorithmConfig'
  )
}

describe('/start-test 路由守卫：按实际权限判定（task:execute / task:read_execute_view）', () => {
  beforeEach(() => {
    useAuthStore.setState({ user: null })
  })

  it('device_admin 持 algorithm:read → /403?from=/start-test', async () => {
    useAuthStore.setState({ user: deviceAdmin })
    const err = await runStartTestGuard().catch((e) => e)
    expect(redirectOptions(err).to).toBe('/403')
    expect(redirectOptions(err).search?.from).toBe('/start-test')
  })

  it('algo_engineer 按 DB 实际持 task:execute → 放行完整交互态', async () => {
    useAuthStore.setState({ user: algoEngineer })
    await expect(runStartTestGuard()).resolves.toBeUndefined()
  })

  it('仅持 task:read_execute_view（无 task:execute）→ 放行只读观察', async () => {
    useAuthStore.setState({
      user: makeUser('custom_role', ['task:read', 'task:read_execute_view']),
    })
    await expect(runStartTestGuard()).resolves.toBeUndefined()
  })

  it('tester 持 task:execute → 放行完整交互态', async () => {
    useAuthStore.setState({ user: tester })
    await expect(runStartTestGuard()).resolves.toBeUndefined()
  })

  it('仅持 algorithm:read 无 task 权限（tester/自定义角色）→ /403（权限码不再替代执行权限）', async () => {
    useAuthStore.setState({
      user: makeUser('tester', ['algorithm:read', 'home:read']),
    })
    const err = await runStartTestGuard().catch((e) => e)
    expect(redirectOptions(err).to).toBe('/403')
  })

  it('旧链 /E2ETest /APITest：device_admin → /403，algo_engineer → 重定向 /start-test', async () => {
    for (const route of [E2ETestRoute, APITestRoute]) {
      useAuthStore.setState({ user: deviceAdmin })
      const denied = await runGuard(
        route.options.beforeLoad as ((args: unknown) => unknown) | undefined,
        '/E2ETest'
      ).catch((e) => e)
      expect(redirectOptions(denied).to).toBe('/403')

      useAuthStore.setState({ user: algoEngineer })
      const allowed = await runGuard(
        route.options.beforeLoad as ((args: unknown) => unknown) | undefined,
        '/E2ETest'
      ).catch((e) => e)
      expect(redirectOptions(allowed).to).toBe('/start-test')
    }
  })
})

describe('/AlgorithmConfig 路由守卫：algorithm:read 且非 device_admin', () => {
  beforeEach(() => {
    useAuthStore.setState({ user: null })
  })

  it('device_admin 持 algorithm:read → /403?from=/AlgorithmConfig', async () => {
    useAuthStore.setState({ user: deviceAdmin })
    const err = await runAlgorithmConfigGuard().catch((e) => e)
    expect(redirectOptions(err).to).toBe('/403')
    expect(redirectOptions(err).search?.from).toBe('/AlgorithmConfig')
  })

  it('algo_engineer / tester / project_manager 持 algorithm:read → 放行', async () => {
    for (const user of [
      algoEngineer,
      tester,
      makeUser('project_manager', ['algorithm:read', 'report:read']),
    ]) {
      useAuthStore.setState({ user })
      await expect(runAlgorithmConfigGuard()).resolves.toBeUndefined()
    }
  })

  it('admin 通配 → 放行', async () => {
    useAuthStore.setState({ user: makeUser('admin', ['*']) })
    await expect(runAlgorithmConfigGuard()).resolves.toBeUndefined()
  })

  it('自定义角色持 algorithm:read → 放行（P3：不被固定角色白名单误拒）', async () => {
    useAuthStore.setState({
      user: makeUser('custom_role', ['algorithm:read']),
    })
    await expect(runAlgorithmConfigGuard()).resolves.toBeUndefined()
  })

  it('自定义角色无 algorithm:read → /403', async () => {
    useAuthStore.setState({
      user: makeUser('custom_role', ['report:read']),
    })
    const err = await runAlgorithmConfigGuard().catch((e) => e)
    expect(redirectOptions(err).to).toBe('/403')
  })

  it('guest 无 algorithm:read → /403', async () => {
    useAuthStore.setState({ user: makeUser('guest', ['report:read']) })
    const err = await runAlgorithmConfigGuard().catch((e) => e)
    expect(redirectOptions(err).to).toBe('/403')
  })
})
