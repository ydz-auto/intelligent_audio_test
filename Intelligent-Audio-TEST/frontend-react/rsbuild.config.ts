import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { defineConfig } from '@rsbuild/core'
import { pluginReact } from '@rsbuild/plugin-react'
import { pluginTailwindcss } from '@rsbuild/plugin-tailwindcss'
import { tanstackRouter } from '@tanstack/router-plugin/rspack'

const __dirname = path.dirname(fileURLToPath(import.meta.url))

/** 与 src/lib/base-path.ts 同口径：BASE_PATH 规范化后作为部署上下文根 */
function normalizeBasePath(value: string | undefined): string {
  let basePath = (value ?? '').trim()
  if (!basePath || basePath === '/') return ''
  if (!basePath.startsWith('/')) basePath = `/${basePath}`
  basePath = basePath.replace(/\/+$/, '')
  return basePath === '/' ? '' : basePath
}

export default defineConfig(({ envMode }) => {
  const isProd = envMode === 'production'
  // 接线侧现状：dev 代理默认指向 5700 真实库栈（INT-1290 起）；INT-1274 引入 env 覆盖，
  // 默认值保留接线侧的 5700，不静默改回 5000。
  const apiTarget = process.env.API_PROXY_TARGET ?? 'http://localhost:5700'
  // 上下文根部署（BASE_PATH，例如 /agent）：构建期注入产物静态资源前缀、
  // 前端路由 basepath、API/WS/SSE 前缀；留空保持根路径部署不变。
  const basePath = normalizeBasePath(process.env.BASE_PATH)
  // dev 代理匹配的是剥离前 URL（Rsbuild 的 base 中间件晚于 proxy 注册）
  const proxyPath = (suffix: string) =>
    basePath ? `${basePath}${suffix}` : suffix
  const proxyRewrite = basePath ? { [`^${basePath}`]: '' } : undefined
  const withRewrite = (options: Record<string, unknown>) =>
    proxyRewrite ? { ...options, pathRewrite: proxyRewrite } : options

  return {
    plugins: [pluginReact(), pluginTailwindcss({ optimize: false })],
    source: {
      entry: {
        index: './src/main.tsx',
      },
      define: {
        __APP_BASE_PATH__: JSON.stringify(basePath),
      },
    },
    resolve: {
      alias: {
        '@': path.resolve(__dirname, './src'),
      },
    },
    html: {
      template: './index.html',
    },
    server: {
      host: '0.0.0.0',
      // server.base 同时驱动 dev 访问前缀与默认 assetPrefix（构建产物静态资源
      // 前缀由 output.assetPrefix 继承）；根路径部署保持 '/'。
      base: basePath ? `${basePath}/` : '/',
      // 3000 被 newAPI 参照实例（D:\00_code\newAPI\new-api.exe --port 3000）常驻占用（负责人 2026-10-15），
      // React 可视稿 dev server 钉死 5273（避开 5173 Vue 主前端家族与 6xxx UI 测试栈）；strictPort 失败即报错，禁止静默漂移。
      port: 5273,
      strictPort: true,
      // 接线基座（INT-605）：/api 代理到 api_gateway（service_ports.py gateway=5000；
      // 旧 Vue .env.development VITE_API_TARGET=http://localhost:5000 同款）。
      // INT-763：/ws + /socket.io 代理到同一网关——Socket.IO /ws/logs 实时日志通道
      // 引擎挂 /socket.io（app.py:193 mount），命名空间 /ws/logs 走协议内 handshake；
      // ws:true 启用 engine upgrade。
      // INT-1274：dev 代理目标改走 API_PROXY_TARGET 覆盖（docker 化实测栈网关 15000），
      // 默认值保留接线侧的 5700 真实库栈。
      // 前缀部署：代理键含 BASE_PATH，pathRewrite 剥掉前缀（与生产 nginx 同口径）。
      proxy: {
        [proxyPath('/api')]: withRewrite({
          target: apiTarget,
          changeOrigin: true,
        }),
        [proxyPath('/ws')]: withRewrite({
          target: apiTarget,
          changeOrigin: true,
          ws: true,
        }),
        [proxyPath('/socket.io')]: withRewrite({
          target: apiTarget,
          changeOrigin: true,
          ws: true,
        }),
      },
    },
    output: {
      minify: isProd,
      target: 'web',
      distPath: {
        root: 'dist',
      },
    },
    performance: {
      removeConsole: isProd ? ['log'] : false,
    },
    tools: {
      rspack: {
        plugins: [
          tanstackRouter({
            target: 'react',
            autoCodeSplitting: isProd,
          }),
        ],
        module: {
          rules: [
            // 构建期 ?raw 文本资产（content/about.md 中文正文，06_关于.md §7）
            { test: /\.md$/, type: 'asset/source' },
            // INT-1274 字体瘦身：KaTeX 自带 woff2 / woff / ttf 三份同字形字体，
            // katex.min.css 的 @font-face src 按 woff2 → woff → ttf 排列，现代浏览器
            // 只会请求 woff2；另两份（20 个 woff + 20 个 ttf，约 800 kB）不再输出。
            {
              test: /\.(woff|ttf)$/,
              type: 'asset/resource',
              generator: { emit: false },
            },
          ],
        },
      },
    },
  }
})
