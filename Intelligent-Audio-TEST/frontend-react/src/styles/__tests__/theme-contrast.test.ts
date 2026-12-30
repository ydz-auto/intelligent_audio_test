/**
 * 主题语义 token 对比度回归（WCAG 2.1 AA）：
 * 浅/深色下状态色、图表色、主色与前景配对均需 ≥ 4.5:1（小字号正文/徽章）。
 * 防止 E2E-KNOWN-005/006/007 这类低对比配色被再次改回。
 */
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

import { describe, expect, it } from 'vitest'

const themeCss = readFileSync(
  resolve(process.cwd(), 'src/styles/theme.css'),
  'utf8'
)

type Rgb = [number, number, number]

function extractBlock(selector: string): string {
  const start = themeCss.indexOf(`${selector} {`)
  if (start < 0) throw new Error(`未找到 ${selector} 块`)
  const open = themeCss.indexOf('{', start)
  let depth = 0
  for (let i = open; i < themeCss.length; i++) {
    if (themeCss[i] === '{') depth++
    if (themeCss[i] === '}') {
      depth--
      if (depth === 0) return themeCss.slice(open + 1, i)
    }
  }
  throw new Error(`${selector} 块未闭合`)
}

function parseTokens(block: string): Record<string, string> {
  const tokens: Record<string, string> = {}
  const re = /(--[\w-]+)\s*:\s*([^;]+);/g
  let match: RegExpExecArray | null
  while ((match = re.exec(block))) {
    tokens[match[1]] = match[2].trim()
  }
  return tokens
}

/** OKLCH → sRGB（0-255），与浏览器 CSS Color 4 计算口径一致（超出色域按 sRGB 裁剪） */
function oklchToRgb(L: number, C: number, h: number): Rgb {
  const rad = (h * Math.PI) / 180
  const a = C * Math.cos(rad)
  const b = C * Math.sin(rad)
  const l_ = L + 0.3963377774 * a + 0.2158037573 * b
  const m_ = L - 0.1055613458 * a - 0.0638541728 * b
  const s_ = L - 0.0894841775 * a - 1.291485548 * b
  const l = l_ ** 3
  const m = m_ ** 3
  const s = s_ ** 3
  const linear = [
    4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
    -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
    -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s,
  ]
  const encode = (value: number) => {
    const clipped = Math.min(1, Math.max(0, value))
    const srgb =
      clipped <= 0.0031308
        ? 12.92 * clipped
        : 1.055 * clipped ** (1 / 2.4) - 0.055
    return Math.round(srgb * 255)
  }
  return [encode(linear[0]), encode(linear[1]), encode(linear[2])]
}

function parseColor(value: string): Rgb {
  const v = value.trim()
  if (/^#[0-9a-f]{6}$/i.test(v)) {
    return [
      parseInt(v.slice(1, 3), 16),
      parseInt(v.slice(3, 5), 16),
      parseInt(v.slice(5, 7), 16),
    ]
  }
  const m = /^oklch\(\s*([\d.]+)\s+([\d.]+)\s+([\d.]+)\s*\)$/.exec(v)
  if (m) return oklchToRgb(Number(m[1]), Number(m[2]), Number(m[3]))
  throw new Error(`不支持的颜色写法：${value}`)
}

function luminance([r, g, b]: Rgb): number {
  const channels = [r, g, b].map((channel) => {
    const value = channel / 255
    return value <= 0.03928
      ? value / 12.92
      : ((value + 0.055) / 1.055) ** 2.4
  })
  return (
    0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]
  )
}

function contrast(foreground: Rgb, background: Rgb): number {
  const a = luminance(foreground)
  const b = luminance(background)
  const [hi, lo] = a >= b ? [a, b] : [b, a]
  return (hi + 0.05) / (lo + 0.05)
}

const light = parseTokens(extractBlock(':root'))
const dark = parseTokens(extractBlock('.dark'))

function expectContrast(
  tokens: Record<string, string>,
  fgToken: string,
  bgToken: string
): void {
  const fgValue = tokens[`--${fgToken}`]
  const bgValue = tokens[`--${bgToken}`]
  expect(fgValue, `缺少 token --${fgToken}`).toBeDefined()
  expect(bgValue, `缺少 token --${bgToken}`).toBeDefined()
  const fg = parseColor(fgValue)
  const bg = parseColor(bgValue)
  const ratio = contrast(fg, bg)
  expect(
    ratio,
    `--${fgToken}=${fgValue} 对 --${bgToken}=${bgValue} 仅 ${ratio.toFixed(2)}:1`
  ).toBeGreaterThanOrEqual(4.5)
}

const LIGHT_SURFACES = ['background', 'card', 'muted', 'secondary']
const DARK_SURFACES = ['background', 'card', 'popover', 'muted', 'secondary']

describe('theme.css 主题 token 对比度（WCAG AA ≥ 4.5:1）', () => {
  it('浅色主题：状态/图表/主色文字色对所有浅色表面达标', () => {
    for (const token of [
      'primary',
      'secondary-foreground',
      'muted-foreground',
      'accent-foreground',
      'destructive',
      'success',
      'warning',
      'info',
      'chart-1',
      'chart-2',
      'chart-3',
      'chart-4',
      'chart-5',
    ]) {
      for (const surface of LIGHT_SURFACES) {
        expectContrast(light, token, surface)
      }
    }
  })

  it('浅色主题：实心底色与前景配对达标', () => {
    for (const pair of [
      ['primary-foreground', 'primary'],
      ['destructive-foreground', 'destructive'],
      ['success-foreground', 'success'],
      ['warning-foreground', 'warning'],
      ['info-foreground', 'info'],
      ['sidebar-primary-foreground', 'sidebar-primary'],
    ] as const) {
      expectContrast(light, pair[0], pair[1])
    }
  })

  it('深色主题：状态/图表/主色文字色对所有深色表面达标', () => {
    for (const token of [
      'primary',
      'secondary-foreground',
      'muted-foreground',
      'accent-foreground',
      'destructive',
      'success',
      'warning',
      'info',
      'chart-1',
      'chart-2',
      'chart-3',
      'chart-4',
      'chart-5',
    ]) {
      for (const surface of DARK_SURFACES) {
        expectContrast(dark, token, surface)
      }
    }
  })

  it('深色主题：实心底色与前景配对达标', () => {
    for (const pair of [
      ['primary-foreground', 'primary'],
      ['destructive-foreground', 'destructive'],
      ['success-foreground', 'success'],
      ['warning-foreground', 'warning'],
      ['info-foreground', 'info'],
      ['sidebar-primary-foreground', 'sidebar-primary'],
    ] as const) {
      expectContrast(dark, pair[0], pair[1])
    }
  })
})
