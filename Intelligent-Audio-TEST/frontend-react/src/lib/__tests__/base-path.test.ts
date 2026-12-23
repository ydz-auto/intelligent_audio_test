/**
 * 上下文根 / 子路径部署（BASE_PATH）工具单测。
 * 默认构建未注入 __APP_BASE_PATH__，APP_BASE_PATH 应为空（根路径部署行为不变）；
 * 带前缀的纯函数行为通过显式 basePath 参数锁定。
 */
import { describe, expect, it } from 'vitest'

import {
  APP_BASE_PATH,
  appBaseUrl,
  normalizeBasePath,
  stripBasePath,
  toRouterPath,
  withBasePath,
} from '@/lib/base-path'

describe('base-path', () => {
  it('normalizeBasePath 规范化空白/斜杠/无前导斜杠', () => {
    expect(normalizeBasePath(undefined)).toBe('')
    expect(normalizeBasePath('')).toBe('')
    expect(normalizeBasePath('/')).toBe('')
    expect(normalizeBasePath('/agent/')).toBe('/agent')
    expect(normalizeBasePath('agent')).toBe('/agent')
    expect(normalizeBasePath(' /agent/v1/ ')).toBe('/agent/v1')
  })

  it('默认构建 APP_BASE_PATH 为空（根路径部署不受影响）', () => {
    expect(APP_BASE_PATH).toBe('')
    expect(withBasePath('/api/v1/tasks')).toBe('/api/v1/tasks')
    expect(stripBasePath('/dashboard')).toBe('/dashboard')
    expect(toRouterPath('/dashboard?tab=1')).toBe('/dashboard?tab=1')
  })

  it('withBasePath 前缀拼接幂等，绝对地址原样返回', () => {
    expect(withBasePath('/api/v1/tasks', '/agent')).toBe('/agent/api/v1/tasks')
    expect(withBasePath('api/v1/tasks', '/agent')).toBe('/agent/api/v1/tasks')
    expect(withBasePath('/agent/api/v1/tasks', '/agent')).toBe(
      '/agent/api/v1/tasks'
    )
    expect(withBasePath('/agent', '/agent')).toBe('/agent')
    expect(withBasePath('https://cdn.example/a.js', '/agent')).toBe(
      'https://cdn.example/a.js'
    )
    expect(withBasePath('//cdn.example/a.js', '/agent')).toBe(
      '//cdn.example/a.js'
    )
  })

  it('stripBasePath 去掉前缀并保留 query/hash', () => {
    expect(stripBasePath('/agent/dashboard', '/agent')).toBe('/dashboard')
    expect(stripBasePath('/agent/dashboard?tab=1', '/agent')).toBe(
      '/dashboard?tab=1'
    )
    expect(stripBasePath('/agent?x=1', '/agent')).toBe('/?x=1')
    expect(stripBasePath('/agent', '/agent')).toBe('/')
    expect(stripBasePath('/dashboard', '/agent')).toBe('/dashboard')
  })

  it('toRouterPath 消费带前缀的重定向地址，避免 router basepath 二次拼接', () => {
    expect(toRouterPath('/agent/dashboard?tab=1', '/agent')).toBe(
      '/dashboard?tab=1'
    )
    expect(toRouterPath('/dashboard', '/agent')).toBe('/dashboard')
    expect(toRouterPath('/agent', '/agent')).toBe('/')
  })

  it('appBaseUrl 返回带前缀的站点根地址', () => {
    expect(appBaseUrl('https://host.example')).toBe('https://host.example')
  })
})
