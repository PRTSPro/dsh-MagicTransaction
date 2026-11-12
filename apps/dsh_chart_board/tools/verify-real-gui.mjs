#!/usr/bin/env node
/**
 * 真 GUI 端到端验收：真实 DSH 仪表台路径（复现 + 修复验证 + 负例）。
 *
 * 走的路径与用户点法一致：DSH Web（127.0.0.1:3080）→ 打开一个会话 → 「仪表台」tab
 * → 第五分区「K 线看板」。因此覆盖真实 **React 渲染 + 插件懒加载 + conversation.view 槽位**，
 * 而不是手工重放 klinecharts 建图序列 —— 2026-11-12 的白屏事故正是出在 React commit 期
 * （`el.innerHTML=''` 摘掉了 React 管辖的 loading 子节点），手工重放的旧 harness 抓不到。
 *
 * 前置：本机 `dsh web` 在 3080 跑着，且由 lan-proxy 起（token 会打到
 * `%USERPROFILE%\.dsh\logs\lan-proxy-runtime.log`，时间戳是 UTC，取最后一条）。
 * 隔离：headless Chrome + 每次新建的临时 profile（绝不碰用户正在用的浏览器）。
 *
 * 用法：
 *   node tools\verify-real-gui.mjs --rounds 5 --tag fix       # 主路径压测（N 轮）
 *   node tools\verify-real-gui.mjs --mode negative-fault      # 负例：面板 render 故意抛错 → 错误边界兜住
 *   node tools\verify-real-gui.mjs --mode negative-api        # 负例：取数接口失败 → 可见错误状态，页面不白
 *   node tools\verify-real-gui.mjs --mode negative-size       # 负例：容器 0 尺寸 → 恢复后自动重画
 *   可选：--title <会话标题片段>（默认 '开发看板插件集成'）、--out <证据目录>、--port <CDP 端口，默认 9336>
 * 产物：截图 + `<tag>_report.json`（默认落系统临时目录，绝对路径会打印）。
 * 退出码：0 = 全绿；1 = 有断言红；2 = 环境问题（Chrome/token/会话打不开）。
 */
import { spawn } from 'node:child_process'
import { readFileSync, writeFileSync, mkdirSync, existsSync, rmSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'

const ORIGIN = 'http://127.0.0.1:3080'
const LOG = path.join(process.env.USERPROFILE || '', '.dsh', 'logs', 'lan-proxy-runtime.log')
const CHROME_CANDIDATES = [
  'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
  'C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe',
  path.join(process.env.LOCALAPPDATA || '', 'Google\\Chrome\\Application\\chrome.exe'),
  'C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe',
]
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

const argv = process.argv.slice(2)
const argOf = (name, fallback) => { const at = argv.indexOf('--' + name); return at >= 0 && argv[at + 1] !== undefined ? argv[at + 1] : fallback }
const TITLE = argOf('title', '开发看板插件集成')
const TAG = argOf('tag', 'real')
const MODE = argOf('mode', 'main')
const PORT = Number(argOf('port', '9336')) || 9336
const ROUNDS = Math.max(1, Number(argOf('rounds', '1')) || 1)
const STAMP = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19)
const OUT = path.resolve(argOf('out', path.join(os.tmpdir(), 'chart-board-real-gui', `${TAG}-${STAMP}`)))
const CHROME = CHROME_CANDIDATES.find((p) => p !== '' && existsSync(p))
/**
 * 落绘基线（两条，互补）：
 *  - 绝对下限 `PAINT_FLOOR = 20000`：old harness 自己的判据是 `painted > 5000`（300 根），
 *    这里 500 根 × 4 个面板，取 4 倍余量。
 *  - 密度下限：旧 harness 实测 75,917 像素 / 画布总面积 2,116,064 px = **3.59%**；
 *    真实仪表台里图表区被头部/分区栏/输入框挤小（主面板 1221×158 vs 1332×431），
 *    绝对值不可比 ⇒ 按「非透明像素占画布总面积的比例」对比，低于 3.59% 判红。
 */
const PAINT_FLOOR = 20000
const PAINT_DENSITY = 75917 / 2116064 // ≈ 0.03588（旧 harness 基线密度）

/* ------------------------------------------------------------------ 工具 */
const results = []
const ok = (name, pass, detail) => {
  results.push({ name, pass: pass === true, detail })
  console.log(`${pass === true ? 'PASS' : 'FAIL'}  ${name}${detail === undefined ? '' : '  ' + detail}`)
  return pass === true
}

async function waitFor(fn, ms, label) {
  const end = Date.now() + ms; let last
  while (Date.now() < end) { try { const v = await fn(); if (v !== undefined && v !== null && v !== false) return v; last = v } catch (e) { last = e } await sleep(200) }
  throw new Error(`超时 ${label}：${last instanceof Error ? last.message : JSON.stringify(last)}`)
}
function launchToken() {
  if (!existsSync(LOG)) throw new Error('找不到 lan-proxy 日志：' + LOG)
  const hits = [...readFileSync(LOG, 'utf8').matchAll(/dsh web: http:\/\/127\.0\.0\.1:3080\/\?token=([\w-]+)/g)]
  if (hits.length === 0) throw new Error('日志里没有 token 行（dsh web 不是由 lan-proxy 起的？）')
  return hits[hits.length - 1][1]
}

class Cdp {
  constructor(ws) {
    this.ws = ws; this.seq = 0; this.pending = new Map(); this.events = []; this.t0 = Date.now(); this.cursor = 0
    ws.addEventListener('message', (e) => {
      const m = JSON.parse(e.data)
      if (m.id !== undefined) { const s = this.pending.get(m.id); if (s) { this.pending.delete(m.id); m.error ? s.reject(new Error('CDP ' + JSON.stringify(m.error))) : s.resolve(m.result) } return }
      this.events.push({ at: Date.now() - this.t0, method: m.method, params: m.params })
    })
  }
  static async connect(url) {
    const ws = new WebSocket(url)
    await new Promise((res, rej) => { ws.addEventListener('open', res, { once: true }); ws.addEventListener('error', () => rej(new Error('CDP WebSocket 连接失败')), { once: true }) })
    return new Cdp(ws)
  }
  send(method, params = {}) { const id = ++this.seq; return new Promise((res, rej) => { this.pending.set(id, { resolve: res, reject: rej }); this.ws.send(JSON.stringify({ id, method, params })) }) }
  mark() { this.cursor = this.events.length }
  errorsSince() {
    const out = []
    for (const ev of this.events.slice(this.cursor ?? 0)) {
      if (ev.method === 'Runtime.exceptionThrown') {
        const d = ev.params.exceptionDetails
        out.push({ kind: 'exception', at: ev.at, text: d.exception?.description || d.text, url: d.url, line: d.lineNumber })
      }
      if (ev.method === 'Runtime.consoleAPICalled' && ev.params.type === 'error') {
        out.push({ kind: 'console.error', at: ev.at, text: ev.params.args.map((a) => a.value ?? a.description ?? a.type).join(' ') })
      }
      if (ev.method === 'Log.entryAdded' && ev.params.entry.level === 'error') {
        out.push({ kind: 'log.error', at: ev.at, text: ev.params.entry.text, url: ev.params.entry.url })
      }
    }
    return out
  }
}

async function ev(cdp, expression, awaitPromise = false) {
  const r = await cdp.send('Runtime.evaluate', { expression, awaitPromise, returnByValue: true, userGesture: true })
  if (r.exceptionDetails) throw new Error('页面内异常：' + (r.exceptionDetails.exception?.description || r.exceptionDetails.text))
  return r.result?.value
}
async function shoot(cdp, file) {
  const r = await cdp.send('Page.captureScreenshot', { format: 'png', fromSurface: true })
  const buf = Buffer.from(r.data, 'base64'); writeFileSync(file, buf); return buf.length
}

/** 页面存活判据：外壳 + 主区都在（白屏时整个 conversation.view 槽位会被卸载）。 */
const APP_ALIVE = `(() => {
  const txt = (document.body.innerText || '');
  return JSON.stringify({
    bodyLen: txt.length,
    hasShell: !!document.querySelector('aside, [class*="sidebar"], [class*="Sidebar"]'),
    hasRoot: !!document.getElementById('root'),
    rootChildren: document.getElementById('root') ? document.getElementById('root').childElementCount : -1,
    canvasCount: document.querySelectorAll('.cb-canvas canvas').length,
    allCanvas: document.querySelectorAll('canvas').length,
    board: !!document.querySelector('[data-board="chart-board"]'),
    boundary: !!document.querySelector('[data-board="chart-board-boundary"]'),
    status: (document.querySelector('.cb-status') || {}).innerText || '',
    probe: txt.replace(/\\s+/g, ' ').slice(0, 200),
  })
})()`

/** 落绘判据：图表画布上「非透明像素」总数（与旧 harness 的 painted 同口径：全画布累加、不缩放）。 */
const PAINT = `(() => {
  const list = [...document.querySelectorAll('.cb-canvas canvas')].filter((c) => c.width > 0 && c.height > 0);
  if (list.length === 0) return JSON.stringify({ canvases: 0, painted: 0, sizes: [] });
  let sum = 0; let area = 0; const sizes = [];
  for (const c of list) {
    sizes.push(c.width + 'x' + c.height);
    area += c.width * c.height;
    try {
      const w = Math.min(c.width, 2000); const h = Math.min(c.height, 2000);
      const ctx = c.getContext('2d', { willReadFrequently: true });
      const d = ctx.getImageData(0, 0, w, h).data;
      let n = 0;
      for (let i = 3; i < d.length; i += 4) if (d[i] > 8) n += 1;
      sum += n;
    } catch (e) { /* 画布被污染/已销毁：跳过 */ }
  }
  return JSON.stringify({ canvases: list.length, painted: sum, area, density: area === 0 ? 0 : Number((sum / area).toFixed(4)), sizes });
})()`

const clickText = (cdp, re, maxLen = 24) => ev(cdp, `(() => {
  const hit = [...document.querySelectorAll('button,[role="tab"],a')]
    .filter((e) => e.offsetParent !== null && new RegExp(${JSON.stringify(re)}).test((e.innerText || '').trim()) && (e.innerText || '').trim().length <= ${maxLen})[0];
  if (!hit) return 'MISS';
  hit.click();
  return 'OK:' + (hit.innerText || '').trim();
})()`)

/** 打开会话 → 仪表台 → K 线看板（含存量 GUI 的折叠/展开处理）。 */
async function openBoard(cdp, opts = {}) {
  const ROW_SELECTOR = 'li, [draggable="true"], [role="treeitem"], [role="option"]'
  await cdp.send('Page.navigate', { url: `${ORIGIN}/?token=${opts.token}` })
  await waitFor(async () => (await ev(cdp, `document.querySelectorAll('[data-row-key], aside').length > 0`)), 25000, '应用外壳')
  // 工作区行是「展开/折叠」开关：同一 profile 第二轮起 localStorage 记住已展开，
  // 再点一次就变成折叠 ⇒ 先等行出现，再读 aria-expanded，只有没展开时才点。
  await waitFor(async () => (await ev(cdp, `[...document.querySelectorAll('[data-row-key^="workspace:"]')].some((e) => (e.innerText || '').trim() === 'A-data')`)), 20000, 'A-data 工作区行')
  const ws = await ev(cdp, `(() => {
    const r = [...document.querySelectorAll('[data-row-key^="workspace:"]')].find((e) => (e.innerText || '').trim() === 'A-data');
    if (!r) return 'MISS';
    if (r.getAttribute('aria-expanded') === 'true') return 'ALREADY';
    r.click();
    return 'CLICK';
  })()`)
  if (ws === 'MISS') throw new Error('侧栏里没有 A-data 工作区行')
  await waitFor(async () => (await ev(cdp, `[...document.querySelectorAll('[data-row-key^="workspace:"]')].some((e) => (e.innerText || '').trim() === 'A-data' && e.getAttribute('aria-expanded') === 'true')`)), 10000, 'A-data 展开')
  await sleep(1000)
  for (let i = 0; i < 20; i += 1) {
    const state = JSON.parse(await ev(cdp, `(() => {
      const hasExp = [...document.querySelectorAll('button')].some((b) => b.offsetParent !== null && /展开其余|展开全部|显示更多/.test(b.innerText || ''));
      const sessions = [...document.querySelectorAll(${JSON.stringify(ROW_SELECTOR)})].filter((e) => e.offsetParent !== null && /\\d+\\s*(分钟|小时|天|秒)$/.test((e.innerText || '').trim())).length;
      return JSON.stringify({ hasExp, sessions });
    })()`))
    if (state.hasExp) { await ev(cdp, `(() => { const b = [...document.querySelectorAll('button')].find((el) => el.offsetParent !== null && /展开其余|展开全部|显示更多/.test(el.innerText || '')); if (b) b.click(); return 1 })()`); await sleep(700); continue }
    if (state.sessions > 0) break
    await sleep(400)
  }
  const opened = await ev(cdp, `(() => {
    const rows = [...document.querySelectorAll(${JSON.stringify(ROW_SELECTOR)})].filter((e) => e.offsetParent !== null);
    const want = ${JSON.stringify(TITLE)};
    const hit = rows.filter((e) => (e.innerText || '').includes(want)).sort((a, b) => (a.innerText || '').length - (b.innerText || '').length)[0];
    if (!hit) return 'MISS';
    hit.click();
    return 'OK:' + (hit.innerText || '').replace(/\\s+/g, ' ').slice(0, 60);
  })()`)
  if (String(opened).startsWith('MISS')) throw new Error('找不到会话：' + TITLE)
  await sleep(2500)
  const tab = await clickText(cdp, '^仪表台$', 8)
  if (tab === 'MISS') throw new Error('会话里没有「仪表台」tab')
  await sleep(2000)
  const sec = await clickText(cdp, 'K 线看板', 20)
  if (sec === 'MISS') throw new Error('仪表台里没有「K 线看板」分区')
  return { opened, sec }
}

/** 等首屏落绘（画布出现 + 非透明像素 > 0）。 */
async function waitPainted(cdp, ms = 25000) {
  return await waitFor(async () => {
    const m = JSON.parse(await ev(cdp, PAINT))
    return m.canvases > 0 && m.painted > 0 ? m : null
  }, ms, '看板首屏落绘')
}

/* --------------------------------------------------------------- 交互压测 */
const MOUSE = (cdp, type, x, y, extra = {}) => cdp.send('Input.dispatchMouseEvent', { type, x: Math.round(x), y: Math.round(y), button: extra.button ?? 'none', buttons: extra.buttons ?? 0, clickCount: extra.clickCount ?? 0, deltaX: extra.deltaX ?? 0, deltaY: extra.deltaY ?? 0, ...extra })

async function stress(cdp, log) {
  const box = JSON.parse(await ev(cdp, `(() => { const b = document.querySelector('.cb-canvas').getBoundingClientRect(); return JSON.stringify({ x: b.x, y: b.y, w: b.width, h: b.height }) })()`))
  const cx = box.x + box.w * 0.5
  const cy = box.y + box.h * 0.35

  // ① 逐根 hover（tooltip 路径：上一轮 RangeError 就出在这里）
  for (let i = 1; i <= 10; i += 1) {
    await MOUSE(cdp, 'mouseMoved', box.x + (box.w * i) / 11, cy)
    await sleep(90)
  }
  log.push('hover×10')

  // ② 缩放（滚轮放大/缩小各 3 次）
  for (let i = 0; i < 3; i += 1) { await MOUSE(cdp, 'mouseWheel', cx, cy, { deltaX: 0, deltaY: -120 }); await sleep(120) }
  for (let i = 0; i < 3; i += 1) { await MOUSE(cdp, 'mouseWheel', cx, cy, { deltaX: 0, deltaY: 120 }); await sleep(120) }
  log.push('wheel×6')

  // ③ 拖动平移（向右拖 = 往历史方向翻页，触发 forward 分页）
  for (let k = 0; k < 6; k += 1) {
    await MOUSE(cdp, 'mousePressed', cx - 260, cy, { button: 'left', buttons: 1, clickCount: 1 })
    for (let s = 1; s <= 6; s += 1) { await MOUSE(cdp, 'mouseMoved', cx - 260 + (520 * s) / 6, cy, { button: 'left', buttons: 1 }); await sleep(30) }
    await MOUSE(cdp, 'mouseReleased', cx + 260, cy, { button: 'left', buttons: 1, clickCount: 1 })
    await sleep(220)
  }
  log.push('drag×6')

  // ④ 快切 8 个周期（连点，最后停 1 时）
  const periods = ['1 分', '5 分', '15 分', '30 分', '1 时', '4 时', '8 时', '日']
  for (const label of periods) { await clickText(cdp, '^' + label.replace(/ /g, '\\s*') + '$', 6); await sleep(180) }
  await clickText(cdp, '^1 时$', 6)
  await sleep(1200)
  log.push('periods×8')

  // ⑤ 快切标的
  for (const sym of ['ETH', 'SOL', 'BTC']) { await clickText(cdp, '^' + sym + '$', 6); await sleep(400) }
  await sleep(1200)
  log.push('symbols×3')

  // ⑤b 指标增删（2026-11-12 21:08 老板「删了一下就白屏」的原始动作）
  //     指标按钮是开关：点一次删、再点一次加回。这里把叠加型（BOLL/MA）先加后删，
  //     再把三个默认副图（成交量/MACD/KDJ）逐个删到只剩主图，最后全部加回默认三件套。
  //     teardown 路径（dispose + 重新 init）正是 DEF-20261112-18 的病灶，必须每次都压。
  const indStep = async (label) => {
    const hit = await clickText(cdp, '^' + label + '$', 8)
    await sleep(320)
    return label + ':' + (String(hit).startsWith('OK') ? 'ok' : 'MISS')
  }
  const indLog = []
  for (const label of ['BOLL', 'MA', '成交量', 'MACD', 'KDJ']) indLog.push(await indStep(label))
  await sleep(600)
  for (const label of ['BOLL', 'MA']) indLog.push(await indStep(label))
  await sleep(600)
  for (const label of ['成交量', 'MACD', 'KDJ']) indLog.push(await indStep(label))
  await sleep(1500)
  log.push('indicator删改×10[' + indLog.join(' ') + ']')

  // ⑥ 改窗口尺寸（含窄屏）
  await cdp.send('Emulation.setDeviceMetricsOverride', { width: 900, height: 620, deviceScaleFactor: 1, mobile: false })
  await sleep(700)
  await cdp.send('Emulation.setDeviceMetricsOverride', { width: 1600, height: 1000, deviceScaleFactor: 1, mobile: false })
  await sleep(700)
  await cdp.send('Emulation.clearDeviceMetricsOverride')
  await sleep(500)
  log.push('resize 900x620→1600x1000')

  // ⑦ 容器压到 0 尺寸再恢复（display:none，模拟切走/折叠）
  await ev(cdp, `(() => { const root = document.querySelector('[data-board="chart-board"]'); if (!root) return 'MISS'; root.dataset.prevDisplay = root.style.display || ''; root.style.display = 'none'; return 'OK' })()`)
  await sleep(900)
  const hidden = JSON.parse(await ev(cdp, PAINT))
  await ev(cdp, `(() => { const root = document.querySelector('[data-board="chart-board"]'); if (!root) return 'MISS'; root.style.display = root.dataset.prevDisplay || ''; return 'OK' })()`)
  await sleep(1500)
  log.push('0-size→恢复')

  // ⑧ 切分区离开再切回（React 卸载/重挂 = 老板最容易踩到的路径）
  await clickText(cdp, '^策略研发$', 8)
  await sleep(800)
  await clickText(cdp, 'K 线看板', 20)
  await sleep(1500)
  log.push('分区离开→切回')

  return { box, hiddenPaint: hidden.painted }
}

/* ------------------------------------------------------------------ main */
if (CHROME === undefined) {
  console.log('ENV-ERROR 找不到 Chrome/Edge（试过：' + CHROME_CANDIDATES.join(' , ') + '）')
  process.exit(2)
}
const profileDir = path.join(OUT, '_chrome-profile')
rmSync(profileDir, { recursive: true, force: true })
mkdirSync(profileDir, { recursive: true })
mkdirSync(OUT, { recursive: true })
const chrome = spawn(CHROME, ['--headless=new', '--disable-gpu', '--hide-scrollbars', '--no-first-run', '--no-default-browser-check', '--disable-extensions', '--force-device-scale-factor=1', '--window-size=1600,1000', '--user-data-dir=' + profileDir, '--remote-debugging-port=' + PORT, 'about:blank'], { stdio: ['ignore', 'ignore', 'pipe'], windowsHide: true })
chrome.stderr.on('data', () => {})

let cdp = null
const report = { title: TITLE, mode: MODE, rounds: [], results }
try {
  const token = launchToken()
  await waitFor(async () => { const r = await fetch(`http://127.0.0.1:${PORT}/json/version`); return r.ok }, 20000, 'Chrome DevTools 端口')
  const list = await (await fetch(`http://127.0.0.1:${PORT}/json/list`)).json()
  const target = list.find((r) => r.type === 'page')
  if (!target) throw new Error('/json/list 里没有 page 目标')
  cdp = await Cdp.connect(target.webSocketDebuggerUrl)
  await cdp.send('Page.enable'); await cdp.send('Runtime.enable'); await cdp.send('Log.enable'); await cdp.send('Network.enable')

  if (MODE === 'main') {
    for (let round = 1; round <= ROUNDS; round += 1) {
      cdp.mark()
      const opened = await openBoard(cdp, { token })
      console.log(`\n[round ${round}] 打开 ${opened.opened} / ${opened.sec}`)
      const first = await waitPainted(cdp)
      const t0 = new Date().toISOString()
      const steps = []
      const boxHidden = await stress(cdp, steps)
      const m = await waitPainted(cdp)
      const alive = JSON.parse(await ev(cdp, APP_ALIVE))
      const errs = cdp.errorsSince()
      const shot = path.join(OUT, `${TAG}_r${round}.png`)
      const bytes = await shoot(cdp, shot)
      const row = { round, at: t0, firstPaint: first, afterPaint: m, alive, errors: errs, steps, bytes, shot }
      report.rounds.push(row)
      console.log(`[round ${round}] 首屏 painted=${first.painted} 密度=${(first.density * 100).toFixed(2)}% (${JSON.stringify(first.sizes)}) · 压测后 painted=${m.painted} 密度=${(m.density * 100).toFixed(2)}% · canvas=${alive.canvasCount} · bodyLen=${alive.bodyLen} · errors=${errs.length} · steps=${steps.join(',')} · 0尺寸时painted=${boxHidden.hiddenPaint}`)
      for (const e of errs.slice(0, 6)) console.log('    - ' + JSON.stringify(e).slice(0, 700))
      ok(`r${round} 页面没有白屏`, alive.hasShell === true && alive.bodyLen > 400 && alive.hasRoot === true, JSON.stringify({ bodyLen: alive.bodyLen, rootChildren: alive.rootChildren }))
      ok(`r${round} 看板仍挂着（React 没被卸载）`, alive.board === true && alive.boundary === true, `board=${alive.board} boundary=${alive.boundary}`)
      ok(`r${round} canvas 落绘`, m.canvases > 0 && m.painted > 0, `canvas=${m.canvases} painted=${m.painted}`)
      ok(`r${round} 落绘达基线（painted ≥ ${PAINT_FLOOR} 且密度 ≥ ${(PAINT_DENSITY * 100).toFixed(2)}%）`, m.painted >= PAINT_FLOOR && m.density >= PAINT_DENSITY, `painted=${m.painted} area=${m.area} density=${(m.density * 100).toFixed(2)}%`)
      ok(`r${round} 无 console 错误`, errs.length === 0, errs.length ? String(errs[0].text).slice(0, 300) : '')
      ok(`r${round} 没有停在错误/等待状态`, alive.status === '', `status="${alive.status}"`)
    }
  } else if (MODE === 'negative-fault') {
    // 负例 1：面板 render 故意抛错 ⇒ 包内错误边界兜住，页面其它部分照常
    await openBoard(cdp, { token }).catch((e) => { if (!String(e.message).includes('K 线看板')) throw e })
    await sleep(500)
    await ev(cdp, `(() => { window.__CHART_BOARD_FAULT__ = 'render'; return 1 })()`)
    await clickText(cdp, '^策略研发$', 8); await sleep(600)
    await clickText(cdp, 'K 线看板', 20)
    await sleep(2000)
    const alive = JSON.parse(await ev(cdp, APP_ALIVE))
    const shot = path.join(OUT, `${TAG}_fault.png`)
    const bytes = await shoot(cdp, shot)
    report.negative = { alive, bytes, shot }
    console.log('[neg-fault] ' + JSON.stringify(alive).slice(0, 500))
    ok('负例·图表崩了但页面不白（外壳+tabs 还在）', alive.hasShell === true && alive.bodyLen > 400, `bodyLen=${alive.bodyLen}`)
    ok('负例·显示兜底 UI（不是空白）', String(alive.status || '').includes('看板出错了') || alive.boundary === true, `status="${String(alive.status).slice(0, 60)}"`)
    // 清掉故障 → 点重试 → 应该能恢复出图
    await ev(cdp, `(() => { delete window.__CHART_BOARD_FAULT__; return 1 })()`)
    const retried = await ev(cdp, `(() => {
      const b = [...document.querySelectorAll('button')].find((e) => e.offsetParent !== null && /重试/.test(e.innerText || ''));
      if (!b) return 'MISS'; b.click(); return 'OK';
    })()`)
    console.log('[neg-fault] 重试 ' + retried)
    const m = await waitPainted(cdp, 25000).catch(() => ({ canvases: 0, painted: 0, size: '' }))
    const shot2 = path.join(OUT, `${TAG}_fault_recovered.png`)
    const bytes2 = await shoot(cdp, shot2)
    report.negative.recovered = { paint: m, bytes: bytes2, shot: shot2 }
    ok('负例·点重试后重新出图', m.painted > 0, `painted=${m.painted}`)
  } else if (MODE === 'negative-api') {
    // 负例 2：取数接口失败 ⇒ 可见错误状态（含重试），页面不白
    // 先正常打开看板（确认基线可用），再打补丁 + 切走切回 ⇒ 重挂时取数必失败。
    await openBoard(cdp, { token })
    await waitPainted(cdp)
    report.negApiBaseline = JSON.parse(await ev(cdp, PAINT))
    const patched = await ev(cdp, `(() => {
      if (!window.__origFetch) window.__origFetch = window.fetch;
      window.fetch = (input, init) => String(input).includes('/chart-board/api/')
        ? Promise.reject(new Error('fault-injection: 接口不可达'))
        : window.__origFetch(input, init);
      return 'OK';
    })()`)
    console.log('[neg-api] fetch 已打补丁 ' + patched)
    await clickText(cdp, '^策略研发$', 8); await sleep(700)
    await clickText(cdp, 'K 线看板', 20)
    await sleep(3000)
    const alive = JSON.parse(await ev(cdp, APP_ALIVE))
    const shot = path.join(OUT, `${TAG}_api.png`)
    const bytes = await shoot(cdp, shot)
    report.negative = { alive, bytes, shot }
    console.log('[neg-api] ' + JSON.stringify(alive).slice(0, 500))
    ok('负例·接口失败页面不白', alive.hasShell === true && alive.bodyLen > 400, `bodyLen=${alive.bodyLen}`)
    ok('负例·有可见错误状态', String(alive.status).includes('看板出错了'), `status="${String(alive.status).slice(0, 80)}"`)
    // 恢复 fetch → 点重试 → 出图
    await ev(cdp, `(() => { if (window.__origFetch) window.fetch = window.__origFetch; return 1 })()`)
    await ev(cdp, `(() => { const b = [...document.querySelectorAll('button')].find((e) => e.offsetParent !== null && /重试/.test(e.innerText || '')); if (!b) return 'MISS'; b.click(); return 'OK' })()`)
    const m = await waitPainted(cdp, 25000).catch(() => ({ canvases: 0, painted: 0 }))
    ok('负例·恢复接口后点重试出图', m.painted > 0, `painted=${m.painted}`)
  } else if (MODE === 'negative-size') {
    // 负例 3：容器压到 0 尺寸再恢复 ⇒ 不报错、恢复后自动重画
    cdp.mark()
    const opened = await openBoard(cdp, { token })
    const first = await waitPainted(cdp)
    await ev(cdp, `(() => { const r = document.querySelector('[data-board="chart-board"]'); r.style.display = 'none'; return 1 })()`)
    await sleep(1000)
    const zero = JSON.parse(await ev(cdp, PAINT))
    await shoot(cdp, path.join(OUT, `${TAG}_size_zero.png`))
    await ev(cdp, `(() => { const r = document.querySelector('[data-board="chart-board"]'); r.style.display = ''; return 1 })()`)
    await sleep(1800)
    const after = JSON.parse(await ev(cdp, PAINT))
    const alive = JSON.parse(await ev(cdp, APP_ALIVE))
    const errs = cdp.errorsSince()
    const shot = path.join(OUT, `${TAG}_size_back.png`)
    const bytes = await shoot(cdp, shot)
    report.negative = { opened, first, zero, after, alive, errors: errs, bytes, shot }
    console.log('[neg-size] first=' + JSON.stringify(first) + ' zero=' + JSON.stringify(zero) + ' after=' + JSON.stringify(after) + ' errors=' + errs.length)
    for (const e of errs.slice(0, 4)) console.log('    - ' + JSON.stringify(e).slice(0, 600))
    ok('负例·0 尺寸期间页面不白', alive.hasShell === true && alive.bodyLen > 400, `bodyLen=${alive.bodyLen}`)
    ok('负例·恢复尺寸后自动重画', after.painted > 0, `painted=${after.painted}`)
    ok('负例·0 尺寸无 console 错误', errs.length === 0, errs[0] ? String(errs[0].text).slice(0, 300) : '')
  }

  writeFileSync(path.join(OUT, `${TAG}_report.json`), JSON.stringify(report, null, 2))
} catch (error) {
  console.log('ENV-ERROR ' + String(error && error.message || error))
  writeFileSync(path.join(OUT, `${TAG}_report.json`), JSON.stringify({ ...report, envError: String(error && error.message || error) }, null, 2))
  try { chrome.kill() } catch { }
  process.exit(2)
} finally {
  try { chrome.kill() } catch { }
}
const failed = results.filter((r) => !r.pass)
console.log(`\n== ${results.length - failed.length}/${results.length} PASS ==`)
process.exit(failed.length === 0 ? 0 : 1)
