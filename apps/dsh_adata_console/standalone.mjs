#!/usr/bin/env node
/**
 * A-data 仪表台 · 独立前端服务（P0）
 *
 * 把 DSH 插件 `@local/dsh-adata-console` 的 Host 半原样跑成一个独立 HTTP 服务：
 *   - 静态页 `ui/standalone.html`（复用 `ui/client.js` 的渲染逻辑，不重写界面）；
 *   - API 复用 `engine.js` 的 `/adata-console/api/*`（策略清单 / 版本链 / run 详情 / 两 run 对比 /
 *     画布 / raw / status / reindex / health / gate / live / monitor …）；
 *   - 默认只绑 `127.0.0.1:8787`；设 `ADATA_CONSOLE_TOKEN` 后所有请求都要带令牌
 *     （`x-adata-console-token` 头 / `adata_console_token` cookie / `?token=` 一次性进门）。
 *
 * 为什么能原样复用 engine.js：engine 只依赖 ctx 的四个面 —— `logger` / `effect` /
 * `webServer.register` / `connection.requestRejection`（外加只用于自证的 `clientModules`）。
 * 这里给一个**最小假 ctx**：register 捕获路由、requestRejection 恒放行（鉴权在 HTTP 层做）。
 * ⇒ DSH 原生插件与独立服务跑的是同一份引擎代码，不存在两套后端。
 *
 * 环境变量（全部可选）：
 *   ADATA_CONSOLE_HOST          监听地址（默认 127.0.0.1；容器里设 0.0.0.0）
 *   ADATA_CONSOLE_PORT          端口（默认 8787）
 *   ADATA_CONSOLE_TOKEN         访问令牌（默认空 = 不校验；容器/服务器上建议设）
 *   ADATA_CONSOLE_STATE_DIR     索引缓存目录（默认 $DSH_HOME/storages/adata-console）
 *   ADATA_CONSOLE_REPORT_ROOT   回测产物根（默认 E:\A-data\报告\回测）
 *   ADATA_CONSOLE_CANVAS_ROOT   画布目录（默认 E:\A-data\报告\仪表台\自定义）
 *   ADATA_CONSOLE_REPO_ROOT     仓根（默认 E:\A-data；容器里 = /data/repo）
 *   ADATA_CONSOLE_APPS_DIR      apps 目录（默认 <repo>/apps）
 *   ADATA_CONSOLE_PYTHON        python 解释器（monitor/live/gate 用；容器里通常没有）
 *   ADATA_CONSOLE_MDTOOLS       md_tools 可执行文件（health 用）
 *   ADATA_CONSOLE_GATE_SCRIPT   门禁脚本路径（gate 用）
 *   ADATA_CONSOLE_REFRESH_MINUTES 索引刷新间隔（默认 15）
 *   ADATA_CONSOLE_MONITOR_ROOT  监测实例隔离根（默认 <repo>/_state/console_monitor）
 *
 * 用法：`node apps/dsh_adata_console/standalone.mjs`
 */
import { createServer } from 'node:http'
import { existsSync, readFileSync, statSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { timingSafeEqual } from 'node:crypto'
import { start } from './engine.js'

const HERE = path.dirname(fileURLToPath(import.meta.url))
const UI_DIR = path.join(HERE, 'ui')
const VENDOR_DIR = path.join(UI_DIR, 'vendor')

const ENV = process.env
const HOST = String(ENV.ADATA_CONSOLE_HOST || '127.0.0.1').trim() || '127.0.0.1'
const PORT = Number(ENV.ADATA_CONSOLE_PORT || 8787)
const TOKEN = String(ENV.ADATA_CONSOLE_TOKEN || '').trim()
const REPO_ROOT = String(ENV.ADATA_CONSOLE_REPO_ROOT || 'E:\\A-data')

const log = (level, message) => {
  const line = new Date().toISOString() + ' [' + level + '] ' + message
  if (level === 'error') console.error(line)
  else console.log(line)
}

const config = {
  reportRoot: ENV.ADATA_CONSOLE_REPORT_ROOT || path.join(REPO_ROOT, '报告', '回测'),
  canvasRoot: ENV.ADATA_CONSOLE_CANVAS_ROOT || path.join(REPO_ROOT, '报告', '仪表台', '自定义'),
  refreshMinutes: Number(ENV.ADATA_CONSOLE_REFRESH_MINUTES || 15),
  repoRoot: REPO_ROOT,
  appsDir: ENV.ADATA_CONSOLE_APPS_DIR || path.join(REPO_ROOT, 'apps'),
  python: ENV.ADATA_CONSOLE_PYTHON || undefined,
  mdTools: ENV.ADATA_CONSOLE_MDTOOLS || undefined,
  gateScript: ENV.ADATA_CONSOLE_GATE_SCRIPT || undefined,
  monitorRoot: ENV.ADATA_CONSOLE_MONITOR_ROOT || undefined,
}

/* ------------------------------------------------------------ 假 ctx（最小面） */

let routeHandler = null
const handlers = new Map()
const noop = () => {}
const fakeCtx = {
  logger: {
    info: (message) => log('info', String(message)),
    warn: (message) => log('warn', String(message)),
    error: (message) => log('error', String(message)),
  },
  effect(fn) {
    try {
      return fn()
    } catch (error) {
      log('error', 'ctx.effect 异常: ' + String(error))
      return noop
    }
  },
  webServer: {
    register({ path: prefix, handler }) {
      /* 插件按前缀注册；这里收进表里，HTTP 层再按前缀分发（仪表台 /chart-board 可共存） */
      handlers.set(String(prefix ?? ''), handler)
      if (String(prefix) === '/adata-console') routeHandler = handler
      return noop
    },
  },
  /* 鉴权在 HTTP 层统一做（见 tokenAllowed）；这里恒放行，避免两处判据打架 */
  connection: { requestRejection: () => undefined },
  clientModules: undefined,
}

/* ------------------------------------------------------------ 鉴权 */

const safeEqual = (a, b) => {
  const left = Buffer.from(String(a), 'utf8')
  const right = Buffer.from(String(b), 'utf8')
  if (left.length !== right.length) return false
  try {
    return timingSafeEqual(left, right)
  } catch {
    return false
  }
}

const parseCookies = (header) => {
  const out = {}
  for (const part of String(header ?? '').split(';')) {
    const index = part.indexOf('=')
    if (index <= 0) continue
    out[part.slice(0, index).trim()] = decodeURIComponent(part.slice(index + 1).trim())
  }
  return out
}

/** 令牌三入口：头 / cookie / 查询串（查询串用于第一次打开页面，随后种 cookie）。 */
const tokenAllowed = (req, url) => {
  if (TOKEN === '') return true
  const header = req.headers['x-adata-console-token']
  if (typeof header === 'string' && safeEqual(header, TOKEN)) return true
  const cookie = parseCookies(req.headers.cookie).adata_console_token
  if (cookie !== undefined && safeEqual(cookie, TOKEN)) return true
  const query = url.searchParams.get('token')
  if (query !== null && safeEqual(query, TOKEN)) return true
  return false
}

/* ------------------------------------------------------------ 静态资源 */

const CONTENT_TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.png': 'image/png',
  '.svg': 'image/svg+xml; charset=utf-8',
  '.ico': 'image/x-icon',
  '.txt': 'text/plain; charset=utf-8',
}

const sendFile = (res, file, status = 200) => {
  let buf
  try {
    buf = readFileSync(file)
  } catch {
    return false
  }
  res.statusCode = status
  res.setHeader('content-type', CONTENT_TYPES[path.extname(file).toLowerCase()] ?? 'application/octet-stream')
  res.setHeader('cache-control', 'no-store')
  res.setHeader('content-length', buf.length)
  res.end(buf)
  return true
}

const send = (res, status, type, body, extra = {}) => {
  const buf = Buffer.isBuffer(body) ? body : Buffer.from(String(body), 'utf8')
  res.statusCode = status
  res.setHeader('content-type', type)
  res.setHeader('cache-control', 'no-store')
  res.setHeader('content-length', buf.length)
  for (const [key, value] of Object.entries(extra)) res.setHeader(key, value)
  res.end(buf)
}

const sendJson = (res, status, value) => send(res, status, 'application/json; charset=utf-8', JSON.stringify(value))

const PAGE_FILE = path.join(UI_DIR, 'standalone.html')

/* ------------------------------------------------------------ 启动 */

const handle = await start(fakeCtx, config)
const startedAtMs = Date.now()

if (typeof routeHandler !== 'function') {
  log('error', 'engine.start 没有注册路由 —— 独立服务无法启动')
  process.exit(1)
}

/* ---- K 线看板：把 @local/dsh-chart-board 的 Host 半也挂上来（同一进程、同一端口） ---- */
const CHART_UI_DIR = ENV.ADATA_CONSOLE_CHARTBOARD_UI || path.join(REPO_ROOT, 'apps', 'dsh_chart_board', 'ui')
const CHART_ENGINE = ENV.ADATA_CONSOLE_CHARTBOARD_ENGINE || path.join(REPO_ROOT, 'apps', 'dsh_chart_board', 'engine.js')
let chartMounted = false
try {
  if (existsSync(CHART_ENGINE)) {
    const chartMod = await import(pathToFileURL(CHART_ENGINE).href)
    await chartMod.start(fakeCtx, { mdTools: ENV.ADATA_CONSOLE_MDTOOLS || undefined })
    chartMounted = handlers.has('/chart-board')
    log('info', chartMounted ? 'K 线看板 Host 半已挂载：/chart-board' : 'K 线看板 Host 半未注册 /chart-board')
  } else {
    log('warn', '未找到 K 线看板引擎（跳过）：' + CHART_ENGINE)
  }
} catch (error) {
  log('error', 'K 线看板挂载失败：' + String(error && error.stack ? error.stack : error))
}

const server = createServer((req, res) => {
  const url = new URL(req.url ?? '/', 'http://127.0.0.1')
  const pathname = url.pathname

  /* 健康探针最先处理：容器 healthcheck 不能依赖令牌/索引就绪 */
  if (pathname === '/healthz') {
    sendJson(res, 200, {
      schema: 1,
      ok: true,
      service: 'adata-console-standalone',
      uptimeMs: Date.now() - startedAtMs,
      hasIndex: handle.index !== null,
      pid: process.pid,
    })
    return
  }

  if (!tokenAllowed(req, url)) {
    send(res, 401, 'text/plain; charset=utf-8', '需要访问令牌：请用 http://<host>:<port>/?token=… 打开一次（会种 cookie），或带 x-adata-console-token 头\n')
    return
  }

  /* 页面（带 ?token= 时顺便种 cookie，后续 fetch 自动带上） */
  if (pathname === '/' || pathname === '/index.html') {
    let body
    try {
      body = readFileSync(PAGE_FILE)
    } catch (error) {
      send(res, 500, 'text/plain; charset=utf-8', 'standalone.html 缺失: ' + String(error))
      return
    }
    const extra = {}
    if (TOKEN !== '' && url.searchParams.get('token') !== null) {
      extra['set-cookie'] = `adata_console_token=${encodeURIComponent(TOKEN)}; Path=/; HttpOnly; SameSite=Strict`
    }
    send(res, 200, 'text/html; charset=utf-8', body, extra)
    return
  }

  /* 健康探针（容器 healthcheck 用；不依赖 engine 索引就绪） */
  if (pathname === '/healthz') {
    sendJson(res, 200, {
      schema: 1,
      ok: true,
      service: 'adata-console-standalone',
      uptimeMs: Date.now() - startedAtMs,
      reportRoot: path.resolve(String(config.reportRoot)),
      hasIndex: handle.index !== null,
      pid: process.pid,
    })
    return
  }

  if (pathname === '/ui/client.js') {
    if (!sendFile(res, path.join(UI_DIR, 'client.js'))) send(res, 404, 'text/plain; charset=utf-8', 'not found\n')
    return
  }

  /* 仪表台自己的包内 chunk（uPlot）：与 DSH 侧 require.async('./client.vendor-uplot.js') 同一文件 */
  if (pathname.startsWith('/ui-chunks/')) {
    const name = pathname.slice('/ui-chunks/'.length)
    if (!/^[A-Za-z0-9._-]+$/.test(name)) {
      send(res, 400, 'text/plain; charset=utf-8', 'bad chunk path\n')
      return
    }
    if (!sendFile(res, path.join(UI_DIR, name))) send(res, 404, 'text/plain; charset=utf-8', 'not found\n')
    return
  }

  if (pathname.startsWith('/vendor/')) {
    const name = pathname.slice('/vendor/'.length)
    if (!/^[A-Za-z0-9._-]+$/.test(name)) {
      send(res, 400, 'text/plain; charset=utf-8', 'bad vendor path\n')
      return
    }
    if (!sendFile(res, path.join(VENDOR_DIR, name))) send(res, 404, 'text/plain; charset=utf-8', 'not found\n')
    return
  }

  /* K 线看板 Client 半（client.js / vendor chunk / indicators chunk）静态供给 */
  if (pathname.startsWith('/chartboard-static/')) {
    const name = pathname.slice('/chartboard-static/'.length)
    if (!/^[A-Za-z0-9._-]+$/.test(name)) {
      send(res, 400, 'text/plain; charset=utf-8', 'bad chartboard path\n')
      return
    }
    if (!sendFile(res, path.join(CHART_UI_DIR, name))) send(res, 404, 'text/plain; charset=utf-8', 'not found\n')
    return
  }

  /* API 与降级页：与 DSH 插件同一条路由 */
  if (pathname === '/adata-console' || pathname.startsWith('/adata-console/')) {
    Promise.resolve(routeHandler(req, res)).catch((error) => {
      log('error', '路由未捕获异常: ' + String(error))
      if (!res.headersSent) sendJson(res, 500, { schema: 1, ok: false, error: 'internal' })
    })
    return
  }

  /* K 线看板 Host 半（/chart-board/api/*） */
  if (pathname === '/chart-board' || pathname.startsWith('/chart-board/')) {
    const chartHandler = handlers.get('/chart-board')
    if (typeof chartHandler !== 'function') {
      sendJson(res, 503, { schema: 1, ok: false, error: 'chartboard_unmounted', message: 'K 线看板 Host 半未挂载（缺 engine.js 或启动失败）' })
      return
    }
    Promise.resolve(chartHandler(req, res)).catch((error) => {
      log('error', 'K 线看板路由异常: ' + String(error))
      if (!res.headersSent) sendJson(res, 500, { schema: 1, ok: false, error: 'internal' })
    })
    return
  }

  send(res, 404, 'text/plain; charset=utf-8', 'not found\n')
})

server.requestTimeout = 0
server.headersTimeout = 60_000
server.listen(PORT, HOST, () => {
  log('info', `独立服务已启动 http://${HOST}:${PORT}  report=${path.resolve(String(config.reportRoot))}  token=${TOKEN === '' ? 'off' : 'on'}`)
})

const shutdown = (signal) => {
  log('info', `收到 ${signal}，关闭服务`)
  server.close(() => process.exit(0))
  setTimeout(() => process.exit(0), 3000).unref()
}
process.on('SIGINT', () => shutdown('SIGINT'))
process.on('SIGTERM', () => shutdown('SIGTERM'))
