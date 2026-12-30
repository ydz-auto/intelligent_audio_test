/**
 * 导航壳/侧栏 config 完整性测试（INT-377 基座产出 + INT-486 六组终态对齐）：
 * 路由/权限/activeUrls 与 04_控制台.md §3.2（INT-486 口径）一致；URL 不重复、
 * 每项必带图标与权限码（INT-1153 二轮返工后导航栏不再有炫彩 magic 条目）。
 */
import { describe, expect, it } from 'vitest'

import { ROOT_SIDEBAR_NAV } from '@/components/layout/config/sidebar-nav.config'
import { SYSTEM_SETTINGS_VIEW } from '@/components/layout/config/system-settings.config'
import { resolveSidebarView } from '@/components/layout/lib/sidebar-view-registry'

const allItems = ROOT_SIDEBAR_NAV.flatMap((group) => group.items)

describe('ROOT_SIDEBAR_NAV 完整性', () => {
  it('六组导航分组标题齐备（INT-486 终态：总览/AI 工具/测试执行/测试资产/测试配置/管理）', () => {
    expect(ROOT_SIDEBAR_NAV.map((g) => g.title)).toEqual([
      '总览',
      'AI 工具',
      '测试执行',
      '测试资产',
      '测试配置',
      '管理',
    ])
  })

  it('每组至少一项，条目总数与规范一致（INT-486 六组十四项 + INT-2493 模型供应商 + INT-2550 Skill 管理=十六项；INT-1153 二轮返工后导航栏无「连接你的 agent」条目）', () => {
    expect(allItems.length).toBe(16)
    expect(ROOT_SIDEBAR_NAV.every((g) => g.items.length >= 1)).toBe(true)
  })

  it('AI 工具组含模型供应商入口（INT-2493；供应商按用户隔离，登录即可配置）', () => {
    const aiTools = ROOT_SIDEBAR_NAV.find((g) => g.id === 'ai-tools')
    const provider = aiTools?.items.find((i) => i.url === '/agent-providers')
    expect(provider?.title).toBe('模型供应商')
    expect(provider?.requiredPermission).toBe('auth:me')
  })

  it('AI 工具组含 Skill 管理入口（INT-2550，权限码 agent:skill:manage）', () => {
    const aiTools = ROOT_SIDEBAR_NAV.find((g) => g.id === 'ai-tools')
    const skill = aiTools?.items.find((i) => i.url === '/agent-skills')
    expect(skill?.title).toBe('Skill 管理')
    expect(skill?.requiredPermission).toBe('agent:skill:manage')
  })

  it('总览组首项为「概览」指向 /dashboard', () => {
    const overview = ROOT_SIDEBAR_NAV.find((g) => g.id === 'overview')
    expect(overview?.items[0]?.title).toBe('概览')
    expect(overview?.items[0]?.url).toBe('/dashboard')
  })

  it('测试配置组四项齐备（算法配置/评估维度/SPL 映射/标签管理）', () => {
    const testConfig = ROOT_SIDEBAR_NAV.find((g) => g.id === 'test-config')
    expect(testConfig?.items.map((i) => i.title)).toEqual([
      '算法配置',
      '评估维度',
      'SPL 映射',
      '标签管理',
    ])
    expect(testConfig?.items.map((i) => i.url)).toEqual([
      '/AlgorithmConfig',
      '/Evaluation',
      '/SPLMapping',
      '/TagManagement',
    ])
  })

  it('每个条目必带 icon 与访问判定（requiredPermission / requiredPermissions / access）', () => {
    for (const item of allItems) {
      expect(item.icon).toBeDefined()
      const hasGate = Boolean(item.requiredPermission) ||
        Boolean(item.requiredPermissions?.length) ||
        Boolean(item.access?.permissions?.length) ||
        Boolean(item.access?.roles?.length)
      expect(hasGate).toBe(true)
    }
  })

  it('开始测试按实际权限（task:execute / task:read_execute_view）判定，算法配置为 algorithm:read 且排除 device_admin', () => {
    const startTest = allItems.find((item) => item.url === '/start-test')
    expect(startTest?.requiredPermissions).toEqual([
      'task:execute',
      'task:read_execute_view',
    ])

    const algorithmConfig = allItems.find((item) => item.url === '/AlgorithmConfig')
    expect(algorithmConfig?.access?.permissions).toEqual(['algorithm:read'])
    expect(algorithmConfig?.access?.match).toBe('all')
    expect(algorithmConfig?.access?.excludeRoles).toEqual(['device_admin'])
  })

  it('一级 URL 无重复', () => {
    const urls = allItems.map((i) => i.url).filter(Boolean)
    expect(new Set(urls).size).toBe(urls.length)
  })

  it('系统设置入口经 drill-in 视图且其子项 URL 均在 /system-settings 下', () => {
    const systemSettings = allItems.find((i) =>
      SYSTEM_SETTINGS_VIEW.pathPattern.test(String(i.url ?? ''))
    )
    expect(systemSettings).toBeDefined()
    const viewGroups = SYSTEM_SETTINGS_VIEW.getNavGroups()
    // 叶子 URL 递归收集（支持 NavCollapsible 嵌套）
    const leafUrls: string[] = []
    for (const group of viewGroups) {
      for (const item of group.items) {
        if (item.items) {
          leafUrls.push(...item.items.map((leaf) => String(leaf.url)))
        } else {
          leafUrls.push(String(item.url))
        }
      }
    }
    for (const url of leafUrls) {
      expect(url).toMatch(/^\/system-settings\//)
    }
  })
})

describe('resolveSidebarView', () => {
  it('/system-settings 路径命中嵌套视图，其余返回 null', () => {
    expect(resolveSidebarView('/system-settings/site')?.id).toBe(
      'system-settings'
    )
    expect(resolveSidebarView('/system-settings')?.id).toBe('system-settings')
    expect(resolveSidebarView('/dashboard')).toBeNull()
  })

  it('getNavGroupsForPath 仅命中视图时返回导航组', () => {
    const groups = resolveSidebarView('/system-settings/users')
    expect(groups?.getNavGroups().length).toBeGreaterThanOrEqual(1)
    expect(resolveSidebarView('/tasks')).toBeNull()
  })
})
