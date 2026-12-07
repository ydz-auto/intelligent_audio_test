/**
 * 复制文本到剪贴板，返回真实成功与否。
 *
 * 内网 HTTP / file:// 等非安全上下文下 navigator.clipboard 不可用或写入被拒，
 * 直接 `void navigator.clipboard?.writeText(...)` 会静默失败却提示「已复制」。
 * 这里统一走：安全上下文优先异步 API，失败/不可用回落到同页 textarea +
 * document.execCommand('copy')，以 execCommand 的返回值为准。
 */
export async function copyText(text: string): Promise<boolean> {
  if (navigator.clipboard && window.isSecureContext) {
    try {
      await navigator.clipboard.writeText(text)
      return true
    } catch {
      // 权限被拒等异常：继续走兜底
    }
  }
  return legacyCopy(text)
}

function legacyCopy(text: string): boolean {
  try {
    const area = document.createElement('textarea')
    area.value = text
    area.style.position = 'fixed'
    area.style.left = '-9999px'
    area.setAttribute('readonly', '')
    document.body.appendChild(area)
    area.select()
    const ok = document.execCommand('copy')
    document.body.removeChild(area)
    return ok
  } catch {
    return false
  }
}
