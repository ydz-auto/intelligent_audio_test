/*
Copyright (C) 2023-2026 QuantumNous

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU Affero General Public License as
published by the Free Software Foundation, either version 3 of the
License, or (at your option) any later version.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
GNU Affero General Public License for more details.

You should have received a copy of the GNU Affero General Public License
along with this program. If not, see <https://www.gnu.org/licenses/>.

For commercial licensing, please contact support@quantumnous.com
*/
import { useNavigate, useRouter } from '@tanstack/react-router'
import { useEffect, useState } from 'react'

import { ErrorState } from '@/components/error-state'
import { Button } from '@/components/ui/button'
import { cn } from '@/lib/utils'

type GeneralErrorProps = React.HTMLAttributes<HTMLDivElement> & {
  minimal?: boolean
  error?: unknown
}

function getHttpStatus(error: unknown): number | undefined {
  if (typeof error !== 'object' || error === null) return undefined
  const response = (error as Record<string, unknown>).response
  if (typeof response !== 'object' || response === null) return undefined
  const status = (response as Record<string, unknown>).status
  return typeof status === 'number' ? status : undefined
}

function isChunkLoadError(error: unknown): boolean {
  if (!error || typeof error !== 'object') return false
  return (
    ('name' in error && error.name === 'ChunkLoadError') ||
    ('code' in error && error.code === 'CSS_CHUNK_LOAD_FAILED') ||
    ('message' in error &&
      typeof error.message === 'string' &&
      /^(Failed to fetch dynamically imported module|error loading dynamically imported module|Importing a module script failed)/.test(
        error.message
      ))
  )
}

// 发版窗口期缺失的分包可能被历史镜像以长缓存回成 404，浏览器会把该 404 留在
// HTTP 缓存里；普通刷新/清站点数据都不清 HTTP 缓存，只能强制回源覆盖。
const CHUNK_RECOVERY_KEY = 'iat:chunk-recovery-at'
const CHUNK_RECOVERY_COOLDOWN_MS = 60_000
const CHUNK_URL_RE = /https?:\/\/[^\s)'"]+\.(?:js|css)/g

function collectFailedAssetUrls(error: unknown): string[] {
  const urls = new Set<string>()
  if (
    error &&
    typeof error === 'object' &&
    'message' in error &&
    typeof error.message === 'string'
  ) {
    CHUNK_URL_RE.lastIndex = 0
    let match: RegExpExecArray | null
    while ((match = CHUNK_URL_RE.exec(error.message)) !== null) {
      urls.add(match[0])
    }
  }
  for (const entry of performance.getEntriesByType('resource')) {
    const { name, responseStatus } = entry as PerformanceResourceTiming & {
      responseStatus?: number
    }
    if (responseStatus && responseStatus >= 400 && name.includes('/static/')) {
      urls.add(name)
    }
  }
  return [...urls]
}

async function reloadWithFreshAssets(urls: string[]): Promise<void> {
  await Promise.allSettled(
    urls.map((url) => fetch(url, { cache: 'reload' }).catch(() => undefined))
  )
  window.location.reload()
}

/**
 * 500 页面（newAPI 版式照搬；minimal 变体隐藏大数字与按钮组供内嵌复用；
 * 429 特判；ChunkLoadError 降级为 ErrorState）。
 * 去 newAPI 的 GitHub Issues 反馈外链（本平台无公开仓库）。
 */
export function GeneralError({
  className,
  minimal = false,
  error,
}: GeneralErrorProps) {
  const navigate = useNavigate()
  const { history } = useRouter()
  const status = getHttpStatus(error)
  const chunkError = isChunkLoadError(error)
  const [recovering, setRecovering] = useState(false)

  useEffect(() => {
    if (!chunkError) return
    const lastAttempt = Number(sessionStorage.getItem(CHUNK_RECOVERY_KEY) ?? 0)
    if (Date.now() - lastAttempt < CHUNK_RECOVERY_COOLDOWN_MS) return
    sessionStorage.setItem(CHUNK_RECOVERY_KEY, String(Date.now()))
    setRecovering(true)
    void reloadWithFreshAssets(collectFailedAssetUrls(error))
  }, [chunkError, error])

  if (chunkError) {
    return (
      <main
        id='content'
        className={cn(
          'flex h-svh w-full items-center justify-center',
          className
        )}
      >
        <ErrorState
          title='页面加载失败'
          description={
            recovering
              ? '正在重新拉取页面资源，稍后会自动刷新。'
              : '页面资源加载失败，请刷新页面重试。'
          }
          action={
            <Button
              onClick={() => {
                setRecovering(true)
                void reloadWithFreshAssets(collectFailedAssetUrls(error))
              }}
            >
              刷新页面
            </Button>
          }
        />
      </main>
    )
  }
  const isRateLimited = status === 429
  const title = isRateLimited ? '请求过于频繁' : '糟糕！出错了'
  const description = isRateLimited ? '请稍候再试。' : '请稍后再试。'

  return (
    <main id='content' className={cn('h-svh w-full', className)}>
      <div className='m-auto flex h-full w-full flex-col items-center justify-center gap-2'>
        {!minimal && (
          <h1 className='text-[7rem] leading-tight font-bold'>
            {status ?? 500}
          </h1>
        )}
        <span className='font-medium'>{title}</span>
        <p className='text-muted-foreground text-center'>
          对于由此造成的不便，我们深表歉意。 <br /> {description}
        </p>
        {!minimal && (
          <div className='mt-6 flex flex-wrap justify-center gap-4'>
            <Button variant='outline' onClick={() => history.go(-1)}>
              返回
            </Button>
            <Button variant='outline' onClick={() => window.location.reload()}>
              刷新页面
            </Button>
            <Button onClick={() => navigate({ to: '/' })}>返回主页</Button>
          </div>
        )}
      </div>
    </main>
  )
}
