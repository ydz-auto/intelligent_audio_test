/**
 * 用例日志文件列表 / 打包下载公共实现（报告入口与任务执行详情入口共用）。
 * 路径由调用方拼好（/reports/{id}/cases/{cid}/... 或 /tasks/{id}/cases/{cid}/...），
 * 响应契约一致：列表 { items: [{name, size, updated_at?}] }；下载返回 zip 字节流，
 * OSS 可用时为 presigned JSON 信封 { download_url, filename, size }。
 */
import type { ReportLogFile } from '@/domain/models/report'

import { ApiError } from './api-error'
import { API_BASE_URL, request } from './client'
import { authTokenStore } from '@/infrastructure/storage/auth-token'

interface ReportLogFileRaw {
  name: string
  size: number
  updated_at?: string
}

/** 日志文件列表（name 与下载 ZIP arcname / ?files= 同一套逻辑名） */
export async function fetchCaseLogFilesByPath(
  path: string
): Promise<ReportLogFile[]> {
  const data = await request<{ items?: ReportLogFileRaw[] }>('GET', path)
  return (data.items ?? []).map((item) => ({
    name: item.name,
    size: item.size,
    updatedAt: item.updated_at,
  }))
}

/** 用例日志下载进度（loaded/total 单位 bytes；total 无 Content-Length 时为 0） */
export interface CaseLogDownloadProgress {
  /** 已下载字节数 */
  loaded: number
  /** 总字节数（Content-Length；未知为 0） */
  total: number
  /** 近 500ms 平均速率（bytes/s） */
  speed: number
}

/** 用例日志下载结果：presigned 模式携带 OSS 预签名 URL（浏览器直连下载），否则为 zip Blob */
export interface CaseLogDownloadResult {
  blob: Blob
  size: number
  /**
   * INT-1116：OSS 可用时网关回 presigned JSON 信封（download_url），浏览器需直连该
   * OSS 端点下载（跨源导航下载无 CORS 约束；缺省 undefined = 本地降级 zip 字节流）。
   */
  downloadUrl?: string
}

/**
 * 下载用例日志（logs/download；?files= 按选，缺省整包）。
 * files 传入选打包文件（URL 编码 JSON 字符串数组）。
 *
 * INT-1116 契约分支：
 * - OSS 可用 → 网关回 presigned JSON 信封 `{download_url, filename, size}`，前端消费
 *   download_url 触发浏览器直连下载（跨源导航，rustfs 需暴露浏览器可达地址）；
 * - OSS 不可用 / 本地降级 → 响应体即 zip 字节流，走 fetch ReadableStream 逐块读取，
 *   上报真实进度（onProgress 500ms 采样速率）。
 * 错误体沿用 client.ts 同款 JSON 解析归拢 ApiError。
 */
export async function downloadCaseLogsByPath(
  path: string,
  files?: string[],
  onProgress?: (progress: CaseLogDownloadProgress) => void
): Promise<CaseLogDownloadResult> {
  const url = `${API_BASE_URL}${path}${
    files && files.length > 0 ? `?files=${encodeURIComponent(JSON.stringify(files))}` : ''
  }`

  const headers: Record<string, string> = { Accept: 'application/json' }
  const token = authTokenStore.get()
  if (token) headers.Authorization = `Bearer ${token}`

  let response: Response
  try {
    response = await fetch(url, { headers })
  } catch (err) {
    throw new ApiError({
      httpStatus: null,
      detail: err instanceof Error ? err.message : String(err),
      isNetworkError: true,
    })
  }

  if (!response.ok) {
    let payload: { code?: unknown; message?: unknown; detail?: unknown } = {}
    try {
      const text = await response.text()
      if (text) payload = JSON.parse(text) as typeof payload
    } catch {
      // 非 JSON 错误体，走 HTTP 状态码兜底文案
    }
    throw new ApiError({
      code: payload.code,
      httpStatus: response.status,
      message: typeof payload.message === 'string' ? payload.message : '',
      detail: payload.detail,
    })
  }

  // INT-1116：OSS 可用时网关回 presigned JSON 信封 → 消费 download_url（浏览器直连下载）。
  const contentType = response.headers.get('content-type') ?? ''
  if (contentType.includes('application/json')) {
    const envelope = (await response.json()) as {
      data?: { download_url?: string; filename?: string; size?: number }
    }
    const downloadUrl = envelope?.data?.download_url
    if (!downloadUrl) {
      throw new ApiError({
        httpStatus: response.status,
        message: '日志下载响应缺少下载地址',
      })
    }
    const size = Number(envelope?.data?.size ?? 0)
    onProgress?.({ loaded: size, total: size, speed: 0 })
    return { blob: new Blob([], { type: 'application/zip' }), size, downloadUrl }
  }

  if (!response.body) {
    const blob = await response.blob()
    onProgress?.({ loaded: blob.size, total: blob.size, speed: 0 })
    return { blob, size: blob.size }
  }

  const total = Number(response.headers.get('content-length') ?? 0)
  const reader = response.body.getReader()
  const chunks: Uint8Array[] = []
  let received = 0
  let lastTime = Date.now()
  let lastBytes = 0
  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      chunks.push(value)
      received += value.length
      const now = Date.now()
      if (now - lastTime >= 500) {
        const speed = (received - lastBytes) / ((now - lastTime) / 1000)
        onProgress?.({ loaded: received, total, speed })
        lastTime = now
        lastBytes = received
      }
    }
  } finally {
    reader.releaseLock()
  }
  onProgress?.({ loaded: received, total, speed: 0 })
  // reader.read() 返回 Uint8Array<ArrayBufferLike>，Blob 构造要求 BlobPart（照 audios-api 同款断言）
  const blob = new Blob(chunks as unknown as BlobPart[], { type: 'application/zip' })
  return { blob, size: received }
}
