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
    if (hit) { hit.click(); return 'OK:' + (hit.innerText || '').replace(/\\s+/g, ' ').slice(0, 60) }
    // 兜底：默认标题是某个历史会话；它被归档/改名后不能就此判「环境坏」。
    // 仪表台槽位是全局注册的，任一 A-data 会话都能进 —— 点最近的一条会话行。
    const recent = rows.filter((e) => /\\d+\\s*(分钟|小时|天|秒)$/.test((e.innerText || '').trim()))
      .sort((a, b) => (a.innerText || '').length - (b.innerText || '').length)[0];
    if (!recent) return 'MISS';
    recent.click();
    return 'FALLBACK:' + (recent.innerText || '').replace(/\\s+/g, ' ').slice(0, 60);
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
  //     旧 UI 的 BOLL/MA/成交量/MACD/KDJ 开关按钮已随 v1.2.0 指标库改版移除；
  //     等价的「加/删指标 → 重建 → 缩放保持」压测改由 features() 走指标库弹窗与 ⚙ 抽屉。
  log.push('indicator旧按钮已移除→features()')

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

  const feats = await features(cdp, log)
  return { box, hiddenPaint: hidden.painted, feats }
}

/* --------------------------------------------------------- 新 UI 功能验收（v1.2.0） */
/** 只读测试缝：页面里的 window.__CHART_BOARD_DEBUG__() 返回实例/副图/指标/成交点的真身。 */
async function debugState(cdp) {
  return JSON.parse(await ev(cdp, `(() => { const fn = window.__CHART_BOARD_DEBUG__; return JSON.stringify(fn ? fn() : null) })()`))
}

async function features(cdp, log) {
  const out = { steps: [] }

  // ⓪ 主图左上角：涨跌幅 / 振幅（跟随十字光标；默认最后一根）
  out.statsText = await ev(cdp, `(() => {
    const el = document.querySelector('[data-cb-stats]');
    return el ? String(el.innerText || '').replace(/\\s+/g, ' ').trim() : 'MISS';
  })()`)
  const statsState = await debugState(cdp)
  out.statsOk = statsState !== null && statsState.barStat !== null && statsState.barStat !== undefined &&
    Number.isFinite(statsState.barStat.chg) && Number.isFinite(statsState.barStat.amp) &&
    /涨跌幅/.test(String(out.statsText)) && /振幅/.test(String(out.statsText))

  // ⓪b 十字光标移动 → 涨跌幅/振幅必须换一根（防止 getCrosshair 不存在这类回归静默）
  const canvasRect = JSON.parse(await ev(cdp, `(() => {
    const c = document.querySelector('.cb-canvas'); if (!c) return 'null';
    const r = c.getBoundingClientRect();
    return JSON.stringify({ x: r.x, y: r.y, w: r.width, h: r.height });
  })()`))
  const seen = []
  if (canvasRect !== null) {
    const yy = Math.round(canvasRect.y + Math.min(80, canvasRect.h * 0.25))
    for (const frac of [0.2, 0.45, 0.7]) {
      await MOUSE(cdp, 'mouseMoved', canvasRect.x + canvasRect.w * frac, yy)
      await new Promise((r) => setTimeout(r, 350))
      const d = await debugState(cdp)
      if (d !== null && d.barStat && Number.isInteger(d.barStat.index)) {
        seen.push({ index: d.barStat.index, chg: d.barStat.chg, text: await ev(cdp, `(() => { const el = document.querySelector('[data-cb-stats]'); return el ? String(el.innerText || '').replace(/\\s+/g, ' ').trim() : 'MISS' })()`) })
      }
    }
  }
  out.crossSeen = seen
  out.crossOk = seen.length >= 3 && new Set(seen.map((x) => x.index)).size >= 2 &&
    seen.every((x) => Number.isFinite(x.chg))

  // ① 指标库弹窗 + 添加自研 ER（pane 型 → 应真的多出一个副图）
  out.pickerClick = await clickText(cdp, '指标库…', 12)
  out.pickerOpen = await waitFor(async () => (await ev(cdp, `!!document.querySelector('[data-cb-picker="open"]')`)), 8000, '指标库弹窗').catch(() => false)
  out.pickerCards = Number(await ev(cdp, `document.querySelectorAll('[data-cb-picker="open"] [data-variant-card]').length`))
  out.addEr = await ev(cdp, `(() => { const b = document.querySelector('[data-variant="er"]'); if (!b) return 'MISS'; b.click(); return 'OK' })()`)
  const afterAdd = await waitFor(async () => {
    const d = await debugState(cdp)
    return d !== null && d.instances.some((x) => x.id === 'er') ? d : null
  }, 8000, 'ER 实例').catch(() => null)
  out.afterAdd = afterAdd === null ? null : {
    instances: afterAdd.instances.length,
    panes: afterAdd.panes.length,
    gears: afterAdd.gears.length,
    indicators: afterAdd.indicators.map((i) => i.name),
  }
  out.erMounted = afterAdd !== null && afterAdd.indicators.some((i) => i.name === 'CB_ER')
  out.erPane = afterAdd !== null && afterAdd.panes.some((p) => String(p.id).startsWith('cbp_'))
  const erIid = afterAdd === null ? null : (afterAdd.instances.find((x) => x.id === 'er') || {}).iid

  // ①b 新指标 CORR：指标库弹窗加自研 ER 后会关闭，重新打开再加 price_corr
  out.reopenPicker = await clickText(cdp, '指标库…', 12)
  out.pickerOpen2 = await waitFor(async () => (await ev(cdp, `!!document.querySelector('[data-cb-picker="open"]')`)), 8000, '指标库弹窗(第二次)').catch(() => false)
  out.addCorr = out.pickerOpen2 ? await ev(cdp, `(() => {
    const b = document.querySelector('[data-variant="price_corr"]');
    if (!b) return 'MISS';
    b.scrollIntoView({ block: 'center' });
    b.click();
    return 'OK';
  })()`) : 'SKIP'
  const basePaneCount = afterAdd === null ? 0 : afterAdd.panes.length
  const afterCorr = await waitFor(async () => {
    const d = await debugState(cdp)
    return d !== null && d.instances.some((x) => x.id === 'price_corr') ? d : null
  }, 8000, 'CORR 实例').catch(() => null)
  out.corrMounted = afterCorr !== null && afterCorr.indicators.some((i) => i.name === 'CB_PRICE_CORR')
  out.corrPane = afterCorr !== null && afterCorr.panes.length === basePaneCount + 1 &&
    afterCorr.panes.some((p) => String(p.id).startsWith('cbp_'))

  // ①c VWAP（overlay 型、三线）：能从指标库加入、挂主图、且不新建副图
  out.reopenPicker3 = await clickText(cdp, '指标库…', 12)
  out.pickerOpen3 = await waitFor(async () => (await ev(cdp, `!!document.querySelector('[data-cb-picker="open"]')`)), 8000, '指标库弹窗(第三次)').catch(() => false)
  out.addVwap = out.pickerOpen3 ? await ev(cdp, `(() => {
    const b = document.querySelector('[data-variant="vwap"]');
    if (!b) return 'MISS';
    b.scrollIntoView({ block: 'center' });
    b.click();
    return 'OK';
  })()`) : 'SKIP'
  const panesBeforeVwap = afterCorr === null ? basePaneCount + 1 : afterCorr.panes.length
  const afterVwap = await waitFor(async () => {
    const d = await debugState(cdp)
    return d !== null && d.instances.some((x) => x.id === 'vwap') ? d : null
  }, 8000, 'VWAP 实例').catch(() => null)
  out.vwapMounted = afterVwap !== null && afterVwap.indicators.some((i) => i.name === 'CB_VWAP')
  out.vwapOverlay = afterVwap !== null && afterVwap.panes.length === panesBeforeVwap
  // 三条线都要真的算出来（resultKeys = 3），不能只挂一条
  out.vwapFigures = afterVwap === null ? -1 : (() => {
    const ind = afterVwap.indicators.find((i) => i.name === 'CB_VWAP')
    return ind && Array.isArray(ind.resultKeys) ? ind.resultKeys.length : -1
  })()
  // 留一张「VWAP 三线已挂主图」的实拍（指标库弹窗已关，图上应能看到金/蓝/橙三条线）
  await shoot(cdp, path.join(OUT, `${TAG}_vwap.png`)).catch(() => {})

  // ② 副图 ⚙：调参必须走 overrideIndicator（不 dispose 重建，缩放不丢）
  out.gearOpen = erIid === null ? 'SKIP' : await ev(cdp, `(() => {
    const b = document.querySelector('[data-cb-gear="${erIid}"]') || [...document.querySelectorAll('.cb-pane-rail button')].find((x) => /ER/i.test(x.innerText || ''));
    if (!b) return 'MISS'; b.click(); return 'OK'
  })()`)
  out.drawerPane = await waitFor(async () => (await ev(cdp, `!!document.querySelector('[data-cb-drawer="pane"]')`)), 6000, '副图设置抽屉').catch(() => false)
  out.paramSet = erIid === null ? 'SKIP' : await ev(cdp, `(() => {
    const inp = document.querySelector('[data-cb-drawer] input[data-param]');
    if (!inp) return 'MISS';
    const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
    setter.call(inp, '30');
    inp.dispatchEvent(new Event('input', { bubbles: true }));
    return 'OK';
  })()`)
  out.paramInputType = await ev(cdp, `(() => { const i = document.querySelector('[data-cb-drawer] input[data-param]'); return i ? i.type : 'MISS' })()`)
  const afterParam = await waitFor(async () => {
    const d = await debugState(cdp)
    if (d === null) return null
    const inst = d.instances.find((x) => x.iid === erIid)
    const ind = d.indicators.find((i) => i.name === 'CB_ER')
    return inst && inst.params && inst.params.n === 30 && ind && Array.isArray(ind.calcParams) && ind.calcParams[0] === 30 ? d : null
  }, 6000, 'ER 参数生效').catch(() => null)
  out.paramApplied = afterParam !== null

  // ③ 边界线：加一条 → cbHLine 覆盖物 +1；删掉 → 回到基线
  //    指标自带的默认参考线（如 CORR 的 0 / ±0.5）也会进 lines，所以按基线增量断言。
  const beforeLine = await debugState(cdp)
  const baseLineCount = beforeLine === null ? 0 : beforeLine.lines.length
  const baseHLineCount = beforeLine === null ? 0 : beforeLine.overlays.filter((o) => o.name === 'cbHLine').length
  out.lineAdd = await ev(cdp, `(() => { const b = [...document.querySelectorAll('[data-cb-drawer] button')].find((x) => /加一条/.test(x.innerText || '')); if (!b) return 'MISS'; b.click(); return 'OK' })()`)
  const afterLine = await waitFor(async () => {
    const d = await debugState(cdp)
    return d !== null && d.lines.length === baseLineCount + 1 ? d : null
  }, 6000, '边界线').catch(() => null)
  const newLine = afterLine === null || beforeLine === null
    ? null
    : afterLine.lines.find((l) => !beforeLine.lines.some((b) => b.lid === l.lid))
  const newLid = newLine ? newLine.lid : ''
  out.lineDrawn = newLid !== '' && afterLine.overlays.filter((o) => o.name === 'cbHLine').length === baseHLineCount + 1
  // 边界线数值：手输 3 位小数必须原样生效（参数/线值都走 text 输入，不用 number 的滚轮）
  out.linePrecisionSet = newLid === '' ? 'MISS' : await ev(cdp, `(() => {
    const inp = document.querySelector('[data-line-value="${newLid}"]');
    if (!inp) return 'MISS';
    const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
    setter.call(inp, '68279.123');
    inp.dispatchEvent(new Event('input', { bubbles: true }));
    return inp.type;
  })()`)
  const afterPrecision = await waitFor(async () => {
    const d = await debugState(cdp)
    const line = d === null || newLid === '' ? null : d.lines.find((x) => x.lid === newLid)
    return line !== null && line !== undefined && line.value === 68279.123 ? d : null
  }, 5000, '边界线三位小数').catch(() => null)
  out.linePrecisionOk = out.linePrecisionSet === 'text' && afterPrecision !== null
  out.lineRemove = newLid === '' ? 'SKIP' : await ev(cdp, `(() => {
    const inp = document.querySelector('[data-line-value="${newLid}"]');
    const row = inp ? inp.closest('.cb-line-row') : null;
    const b = row ? [...row.querySelectorAll('button')].find((x) => (x.getAttribute('title') || '') === '删除这条线') : null;
    if (!b) return 'MISS'; b.click(); return 'OK'
  })()`)
  const afterLineRemoved = await waitFor(async () => {
    const d = await debugState(cdp)
    return d !== null && d.lines.length === baseLineCount ? d : null
  }, 5000, '边界线删除').catch(() => null)
  out.lineGone = afterLineRemoved !== null && afterLineRemoved.overlays.filter((o) => o.name === 'cbHLine').length === baseHLineCount

  // ④ 关抽屉
  out.drawerClose = await ev(cdp, `(() => { const d = document.querySelector('[data-cb-drawer]'); if (!d) return 'MISS'; const b = [...d.querySelectorAll('button')].find((x) => (x.innerText || '').trim() === '关闭'); if (!b) return 'MISS'; b.click(); return 'OK' })()`)

  // ⑤ 成交点：列 run → 选第一条 → CB_TRADES 上主图
  out.tradesClick = await clickText(cdp, '成交点…', 12)
  out.runsOpen = await waitFor(async () => (await ev(cdp, `!!document.querySelector('[data-cb-runs="open"] [data-run]')`)), 12000, 'run 清单').catch(() => false)
  out.runPick = await ev(cdp, `(() => { const r = document.querySelector('[data-cb-runs="open"] [data-run]'); if (!r) return 'MISS'; r.click(); return 'OK:' + r.getAttribute('data-run') })()`)
  const afterTrades = await waitFor(async () => {
    const d = await debugState(cdp)
    return d !== null && d.tradeLegs > 0 && d.indicators.some((i) => i.name === 'CB_TRADES') ? d : null
  }, 25000, '成交点载入').catch(() => null)
  out.tradeLegs = afterTrades === null ? 0 : afterTrades.tradeLegs
  out.tradeIndicator = afterTrades !== null && afterTrades.indicators.some((i) => i.name === 'CB_TRADES')
  out.tradeMarks = afterTrades === null ? 0 : afterTrades.tradeMarks
  out.tradeDraw = afterTrades !== null && afterTrades.tradeDraw === true
  out.tradeSummary = afterTrades === null ? null : afterTrades.tradeSummary
  out.tradeViewEnd = afterTrades === null ? null : afterTrades.viewEnd

  // ⑥ 一键清除成交点 + 回到最新（m00873 的要求）
  await clickText(cdp, '成交点…', 12)
  await waitFor(async () => (await ev(cdp, `!!document.querySelector('[data-cb-runs="open"]')`)), 8000, 'run 弹窗重开').catch(() => false)
  out.clearClick = await ev(cdp, `(() => {
    const b = [...document.querySelectorAll('[data-cb-runs="open"] button')].find((x) => (x.innerText || '').trim() === '清除成交点');
    if (!b) return 'MISS'; b.click(); return 'OK';
  })()`)
  const afterClear = await waitFor(async () => {
    const d = await debugState(cdp)
    return d !== null && d.tradeLegs === 0 && !d.indicators.some((i) => i.name === 'CB_TRADES') ? d : null
  }, 8000, '清除成交点').catch(() => null)
  out.tradeCleared = afterClear !== null
  out.backLatest = await ev(cdp, `(() => {
    const b = [...document.querySelectorAll('.cb-bar button')].find((x) => (x.innerText || '').trim() === '回到最新');
    if (!b) return 'MISS'; b.click(); return 'OK';
  })()`)
  const afterBack = await waitFor(async () => {
    const d = await debugState(cdp)
    return d !== null && d.viewEnd === null ? d : null
  }, 10000, '回到最新').catch(() => null)
  out.backOk = afterBack !== null

  // ⑦ 年度截取：选 2025 ⇒ 窗口右端 2026-01-01、自动日线 365 根；选「全部」⇒ 恢复原周期与最新
  out.yearPick = await ev(cdp, `(() => {
    const s = document.querySelector('[data-cb-year]');
    if (!s) return 'MISS';
    const setter = Object.getOwnPropertyDescriptor(window.HTMLSelectElement.prototype, 'value').set;
    setter.call(s, '2025');
    s.dispatchEvent(new Event('change', { bubbles: true }));
    return 'OK';
  })()`)
  const afterYear = await waitFor(async () => {
    const d = await debugState(cdp)
    return d !== null && d.year === 2025 && d.freq === '1d' && String(d.viewEnd || '').startsWith('2026-01-01') &&
      d.meta !== null && d.meta !== undefined && d.meta.firstIso === '2025-01-01 00:00:00' ? d : null
  }, 25000, '年度视图').catch(() => null)
  out.yearOk = afterYear !== null
  out.yearLimit = afterYear === null ? null : afterYear.limit
  out.yearMeta = afterYear === null ? null : afterYear.meta
  out.yearAll = await ev(cdp, `(() => {
    const s = document.querySelector('[data-cb-year]');
    if (!s) return 'MISS';
    const setter = Object.getOwnPropertyDescriptor(window.HTMLSelectElement.prototype, 'value').set;
    setter.call(s, 'all');
    s.dispatchEvent(new Event('change', { bubbles: true }));
    return 'OK';
  })()`)
  const afterAll = await waitFor(async () => {
    const d = await debugState(cdp)
    return d !== null && d.year === null && d.viewEnd === null && d.freq === '1h' && d.limit === 500 ? d : null
  }, 15000, '年度回到全部').catch(() => null)
  out.yearAllOk = afterAll !== null

  // ⑭ 演练：开始（只揭示到开始日第一根）→ 开多 → 略过 → 平仓 → 结束弹窗 → B/S 开关 → 退出
  out.replayOpen = await ev(cdp, `(() => {
    const b = document.querySelector('[data-cb-replay="open"]'); if (!b) return 'MISS'; b.click(); return 'OK';
  })()`)
  await waitFor(async () => (await ev(cdp, `!!document.querySelector('[data-cb-replay-date]')`)) === true, 8000, '演练日期弹窗').catch(() => null)
  out.replayDate = await ev(cdp, `(() => {
    const el = document.querySelector('[data-cb-replay-date]'); if (!el) return 'MISS';
    const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
    setter.call(el, '2025-11-01');
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
    return el.value;
  })()`)
  out.replayGo = await ev(cdp, `(() => {
    const b = document.querySelector('[data-cb-replay-go]'); if (!b || b.disabled) return 'MISS'; b.click(); return 'OK';
  })()`)
  const started = await waitFor(async () => {
    const d = await debugState(cdp)
    return d !== null && d.replay !== null && d.replay.active === true && d.replay.bars >= 100 && d.replay.idx >= 10 ? d : null
  }, 30000, '演练开始').catch(() => null)
  out.replayStartedOk = started !== null
  out.replayStartIdx = started === null ? null : started.replay.startIdx
  out.replayNoFuture = started !== null && started.meta !== null && started.meta !== undefined && started.meta.count === started.replay.idx + 1
  out.replaySaved = await ev(cdp, `(() => { const raw = localStorage.getItem('cb.replay.v1'); if (!raw) return null; const o = JSON.parse(raw); return { idx: o.idx, active: o.active, bars: o.bars.length } })()`)
  out.replaySavedOk = out.replaySaved !== null && out.replaySaved.active === true && started !== null && out.replaySaved.idx === started.replay.idx
  out.replayOpenAct = await ev(cdp, `(() => {
    const b = document.querySelector('[data-cb-replay-act="openLong"]'); if (!b || b.disabled) return 'MISS'; b.click(); return 'OK';
  })()`)
  const held = await waitFor(async () => {
    const d = await debugState(cdp)
    return d !== null && d.replay !== null && d.replay.pos !== null && d.replay.pos.side === 'long' ? d : null
  }, 12000, '演练开多').catch(() => null)
  out.replayHeldOk = held !== null
  out.replayEntry = held === null ? null : held.replay.pos.entry
  out.replayLiq = held === null ? null : held.replay.pos.liq
  out.replayHudText = await ev(cdp, `(() => { const el = document.querySelector('[data-cb-replay-hud]'); return el ? (el.innerText || '') : '' })()`)
  out.replayHudLiqOk = held !== null && /强平价/.test(out.replayHudText) && Number.isFinite(out.replayLiq)
  out.replayLiqLineOk = held !== null && Array.isArray(held.overlays) && held.overlays.some((o) => o.id === 'cbl_replay_liq')
  out.replaySkip = await ev(cdp, `(() => {
    const b = document.querySelector('[data-cb-replay-act="skip"]'); if (!b || b.disabled) return 'MISS'; b.click(); return 'OK';
  })()`)
  await new Promise((r) => setTimeout(r, 500))
  out.replaySkip2 = await ev(cdp, `(() => {
    const b = document.querySelector('[data-cb-replay-act="skip"]'); if (!b || b.disabled) return 'MISS'; b.click(); return 'OK';
  })()`)
  await new Promise((r) => setTimeout(r, 600))
  const skipped = await debugState(cdp)
  out.replaySkipOk = held !== null && skipped !== null && skipped.replay !== null && skipped.replay.idx >= held.replay.idx + 2 &&
    skipped.meta !== null && skipped.meta !== undefined && skipped.meta.count === skipped.replay.idx + 1
  out.replayCloseAct = await ev(cdp, `(() => {
    const b = document.querySelector('[data-cb-replay-act="close"]'); if (!b || b.disabled) return 'MISS'; b.click(); return 'OK';
  })()`)
  const closed = await waitFor(async () => {
    const d = await debugState(cdp)
    if (d === null || d.replay === null || d.replay.pos !== null) return null
    const n = Array.isArray(d.replay.trades) ? d.replay.trades.length : d.replay.trades
    return n >= 1 ? d : null
  }, 12000, '演练平仓').catch(() => null)
  out.replayClosedOk = closed !== null
  out.replayTradeCount = closed === null ? 0 : (Array.isArray(closed.replay.trades) ? closed.replay.trades.length : closed.replay.trades)
  out.replayCash = closed === null ? null : closed.replay.cash
  out.replayNet = closed === null ? null : closed.replay.netPnl
  out.replayFees = closed === null ? null : closed.replay.fees
  out.replayFeeOk = closed !== null && Number.isFinite(closed.replay.fees) && closed.replay.fees > 0 &&
    Math.abs(closed.replay.cash - (100 + closed.replay.netPnl)) < 1e-6
  out.replayEndAct = await ev(cdp, `(() => {
    const b = document.querySelector('[data-cb-replay-act="end"]'); if (!b || b.disabled) return 'MISS'; b.click(); return 'OK';
  })()`)
  const ended = await waitFor(async () => {
    const d = await debugState(cdp)
    return d !== null && d.replay !== null && d.replay.status === 'ended' ? d : null
  }, 12000, '演练结束').catch(() => null)
  out.replayEndedOk = ended !== null && ended.replay.endReason === 'manual'
  out.replayEndText = await ev(cdp, `(() => {
    const el = document.querySelector('[data-cb-replay-end="open"]');
    return el ? (el.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 400) : '';
  })()`)
  out.replayEndStatsOk = /交易笔数/.test(out.replayEndText) && /胜率/.test(out.replayEndText) && /总盈利/.test(out.replayEndText)
  out.replayMarksOn = ended === null ? false : (ended.replay.marks || 0) > 0 && ended.indicators.some((i) => i.name === 'CB_REPLAY')
  out.replayMarksToggle = await ev(cdp, `(() => {
    const b = document.querySelector('[data-cb-replay-marks]'); if (!b) return 'MISS'; b.click(); return 'OK';
  })()`)
  await new Promise((r) => setTimeout(r, 600))
  const marksOff = await debugState(cdp)
  out.replayMarksOffOk = out.replayMarksToggle === 'OK' && marksOff !== null && marksOff.replay !== null &&
    marksOff.replay.showMarks === false && !marksOff.indicators.some((i) => i.name === 'CB_REPLAY')
  out.replayRestartAct = await ev(cdp, `(() => {
    const b = document.querySelector('[data-cb-replay-restart]'); if (!b) return 'MISS'; b.click(); return 'OK';
  })()`)
  const restarted = await waitFor(async () => {
    const d = await debugState(cdp)
    return d !== null && d.replay !== null && d.replay.active === true && d.replay.status === 'running' &&
      d.replay.trades === 0 && d.replay.idx === d.replay.startIdx ? d : null
  }, 30000, '演练再来一次').catch(() => null)
  out.replayRestartOk = out.replayRestartAct === 'OK' && restarted !== null
  out.replayEndAgain = await ev(cdp, `(() => {
    const b = document.querySelector('[data-cb-replay-act="end"]'); if (!b || b.disabled) return 'MISS'; b.click(); return 'OK';
  })()`)
  await waitFor(async () => (await ev(cdp, `!!document.querySelector('[data-cb-replay-end="open"]')`)) === true,
    12000, '再次结束弹窗').catch(() => null)
  out.replayExit = await ev(cdp, `(() => {
    const b = [...document.querySelectorAll('[data-cb-replay-end="open"] button')].find((e) => (e.innerText || '').trim() === '退出演练');
    if (!b) return 'MISS'; b.click(); return 'OK';
  })()`)
  const exited = await waitFor(async () => {
    const d = await debugState(cdp)
    return d !== null && d.replay === null && d.phase === 'ready' ? d : null
  }, 20000, '退出演练').catch(() => null)
  out.replayExitOk = exited !== null
  out.replayStorageCleared = await ev(cdp, `localStorage.getItem('cb.replay.v1') === null`)

  // ⑫ 工具栏可收起 / 展开（收起后所有 .cb-group 必须真的不占位）
  out.barCollapse = await ev(cdp, `(() => {
    const b = document.querySelector('[data-cb-bar-toggle]'); if (!b) return 'MISS';
    b.click(); return 'OK';
  })()`)
  await new Promise((r) => setTimeout(r, 400))
  const collapsed = await debugState(cdp)
  out.barCollapsedOk = out.barCollapse === 'OK' && collapsed !== null && collapsed.ui.barCollapsed === true
  out.barGroupsHidden = await ev(cdp, `(() => {
    const groups = [...document.querySelectorAll('.cb-bar .cb-group')];
    return groups.length > 0 && groups.every((g) => getComputedStyle(g).display === 'none');
  })()`)
  out.barExpand = await ev(cdp, `(() => {
    const b = document.querySelector('[data-cb-bar-toggle]'); if (!b) return 'MISS';
    b.click(); return 'OK';
  })()`)
  await new Promise((r) => setTimeout(r, 400))
  const expanded = await debugState(cdp)
  out.barExpandedOk = out.barExpand === 'OK' && expanded !== null && expanded.ui.barCollapsed === false

  // ⑬ 黄色「只接通加密」说明可隐藏 / 再打开
  out.marketHide = await ev(cdp, `(() => {
    const b = document.querySelector('[data-cb-hide-market]'); if (!b) return 'MISS';
    b.click(); return 'OK';
  })()`)
  await new Promise((r) => setTimeout(r, 400))
  const hidden = await debugState(cdp)
  out.marketHiddenOk = out.marketHide === 'OK' && hidden !== null && hidden.ui.hideMarketNotice === true &&
    (await ev(cdp, `![...document.querySelectorAll('.cb-banner')].some((e) => /本版只接通加密/.test(e.innerText || ''))`)) === true
  out.marketShow = await ev(cdp, `(() => {
    const b = document.querySelector('[data-cb-show-market]'); if (!b) return 'MISS';
    b.click(); return 'OK';
  })()`)
  await new Promise((r) => setTimeout(r, 400))
  const shown = await debugState(cdp)
  out.marketShownOk = out.marketShow === 'OK' && shown !== null && shown.ui.hideMarketNotice === false &&
    (await ev(cdp, `[...document.querySelectorAll('.cb-banner')].some((e) => /本版只接通加密/.test(e.innerText || ''))`)) === true

  log.push('指标库+ER=' + String(out.erMounted) + ' CORR=' + String(out.corrMounted && out.corrPane) + ' 齿轮=' + String(out.gearOpen) + ' 调参=' + String(out.paramApplied) +
    ' 边界线=' + String(out.lineDrawn) + '/' + String(out.lineGone) + ' 成交点=' + String(out.tradeLegs) +
    ' 跳时段=' + String(out.tradeViewEnd) + ' 清除=' + String(out.tradeCleared) + ' 回最新=' + String(out.backOk) +
    ' 年度=' + String(out.yearOk) + '/' + String(out.yearAllOk) + '(limit=' + String(out.yearLimit) + ')' +
    ' 收起栏=' + String(out.barCollapsedOk) + '/' + String(out.barExpandedOk) + '/' + String(out.barGroupsHidden) +
    ' 黄框=' + String(out.marketHiddenOk) + '/' + String(out.marketShownOk) +
    ' 演练=' + String(out.replayStartedOk) + '/' + String(out.replayHeldOk) + '/' + String(out.replayClosedOk) +
    '(idx=' + String(out.replayStartIdx) + ',noFuture=' + String(out.replayNoFuture) + ',trades=' + String(out.replayTradeCount) + ')' +
    ' 结束=' + String(out.replayEndedOk) + '/' + String(out.replayEndStatsOk) + ' B/S=' + String(out.replayMarksOn) + '/' + String(out.replayMarksOffOk) +
    ' 退出=' + String(out.replayExitOk))
  return out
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
      // 只把「看板自己的错」算红：仪表台外壳的其它插件在页面里打的 404（如 /api/changes.summary）
      // 与本插件无关，混进来会把看板的判据变成环境噪声判据。仍然全量记录在 report 里。
      const boardErrs = errs.filter((e) => /chart-board|chart_board|cb-canvas|client\.indicators|CB_ER|cbHLine/.test(String(e.text || '') + ' ' + String(e.url || '')))
      const shellErrs = errs.filter((e) => !boardErrs.includes(e))
      const shot = path.join(OUT, `${TAG}_r${round}.png`)
      const bytes = await shoot(cdp, shot)
      const row = { round, at: t0, firstPaint: first, afterPaint: m, alive, errors: errs, boardErrors: boardErrs, shellErrors: shellErrs, steps, features: boxHidden.feats, bytes, shot }
      report.rounds.push(row)
      console.log(`[round ${round}] 首屏 painted=${first.painted} 密度=${(first.density * 100).toFixed(2)}% (${JSON.stringify(first.sizes)}) · 压测后 painted=${m.painted} 密度=${(m.density * 100).toFixed(2)}% · canvas=${alive.canvasCount} · bodyLen=${alive.bodyLen} · errors=${errs.length}(board=${boardErrs.length} shell=${shellErrs.length}) · steps=${steps.join(',')} · 0尺寸时painted=${boxHidden.hiddenPaint}`)
      for (const e of errs.slice(0, 6)) console.log('    - ' + JSON.stringify(e).slice(0, 700))
      ok(`r${round} 页面没有白屏`, alive.hasShell === true && alive.bodyLen > 400 && alive.hasRoot === true, JSON.stringify({ bodyLen: alive.bodyLen, rootChildren: alive.rootChildren }))
      ok(`r${round} 看板仍挂着（React 没被卸载）`, alive.board === true && alive.boundary === true, `board=${alive.board} boundary=${alive.boundary}`)
      ok(`r${round} canvas 落绘`, m.canvases > 0 && m.painted > 0, `canvas=${m.canvases} painted=${m.painted}`)
      ok(`r${round} 落绘达基线（painted ≥ ${PAINT_FLOOR} 且密度 ≥ ${(PAINT_DENSITY * 100).toFixed(2)}%）`, m.painted >= PAINT_FLOOR && m.density >= PAINT_DENSITY, `painted=${m.painted} area=${m.area} density=${(m.density * 100).toFixed(2)}%`)
      ok(`r${round} 无 console 错误（看板范围内）`, boardErrs.length === 0, boardErrs.length ? String(boardErrs[0].text).slice(0, 300) : (shellErrs.length > 0 ? `外壳其它插件 ${shellErrs.length} 条已单列（不计红）` : ''))
      ok(`r${round} 没有停在错误/等待状态`, alive.status === '', `status="${alive.status}"`)
      const f = boxHidden.feats || {}
      ok(`r${round} 指标库：弹窗卡片流可开、能加自研 ER、副图真建出`, f.pickerOpen === true && f.erMounted === true && f.erPane === true && f.pickerCards >= 10,
        `picker=${f.pickerOpen} cards=${f.pickerCards} mounted=${f.erMounted} pane=${f.erPane} after=${JSON.stringify(f.afterAdd)}`)
      ok(`r${round} 新指标 CORR：能从指标库加入并建出副图`, f.pickerOpen2 === true && f.addCorr === 'OK' && f.corrMounted === true && f.corrPane === true,
        `reopen=${f.reopenPicker} picker2=${f.pickerOpen2} add=${f.addCorr} mounted=${f.corrMounted} pane=${f.corrPane}`)
      ok(`r${round} 新指标 VWAP（overlay，三线）：能从指标库加入、挂主图、不新建副图且三条线都算出`, f.pickerOpen3 === true && f.addVwap === 'OK' && f.vwapMounted === true && f.vwapOverlay === true && f.vwapFigures === 3,
        `reopen3=${f.reopenPicker3} picker3=${f.pickerOpen3} add=${f.addVwap} mounted=${f.vwapMounted} overlay=${f.vwapOverlay} lines=${f.vwapFigures}`)
      ok(`r${round} 副图 ⚙：能开设置并调参生效（override 不重建）`, f.drawerPane === true && f.paramApplied === true,
        `gear=${f.gearOpen} drawer=${f.drawerPane} set=${f.paramSet} applied=${f.paramApplied}`)
      ok(`r${round} 参数输入是纯文本框（无 number 滚轮）、边界线支持三位小数`,
        f.paramInputType === 'text' && f.linePrecisionOk === true,
        `paramType=${f.paramInputType} lineSet=${f.linePrecisionSet} lineOk=${f.linePrecisionOk}`)
      ok(`r${round} 主图左上角显示涨跌幅 / 振幅`, f.statsOk === true,
        `stats="${String(f.statsText).slice(0, 120)}"`)
      ok(`r${round} 涨跌幅 / 振幅随十字光标换一根`, f.crossOk === true,
        `seen=${JSON.stringify((f.crossSeen || []).map((x) => ({ i: x.index, chg: Number(x.chg).toFixed(3) })))}`)
      ok(`r${round} 边界线：加一条出现 cbHLine、删掉消失`, f.lineDrawn === true && f.lineGone === true,
        `add=${f.lineAdd} drawn=${f.lineDrawn} remove=${f.lineRemove} gone=${f.lineGone}`)
      ok(`r${round} 成交点：能列出回测 run、导入并挂主图`, f.tradeLegs > 0 && f.tradeIndicator === true,
        `runs=${f.runsOpen} pick=${f.runPick} legs=${f.tradeLegs} indicator=${f.tradeIndicator} summary=${JSON.stringify(f.tradeSummary)}`)
      ok(`r${round} 成交点标记真的可画（数值价 + 自绘 draw）`, f.tradeMarks > 0 && f.tradeDraw === true,
        `marks=${f.tradeMarks} draw=${f.tradeDraw}`)
      ok(`r${round} 选 run 后自动跳到回测时段`, typeof f.tradeViewEnd === 'string' && f.tradeViewEnd.length > 0,
        `viewEnd=${String(f.tradeViewEnd)}`)
      ok(`r${round} 一键清除成交点 / 回到最新`, f.tradeCleared === true && f.backOk === true,
        `clear=${f.clearClick} cleared=${f.tradeCleared} back=${f.backLatest}/${f.backOk}`)
      ok(`r${round} 年度截取：选 2025 只显示该年（日线 365 根、窗右端 2026-01-01、首根 2025-01-01）`,
        f.yearOk === true && f.yearLimit === 365 && f.yearMeta !== null && f.yearMeta !== undefined && f.yearMeta.firstIso === '2025-01-01 00:00:00',
        `pick=${f.yearPick} ok=${f.yearOk} limit=${f.yearLimit} first=${f.yearMeta && f.yearMeta.firstIso}`)
      ok(`r${round} 年度截取：选「全部」恢复原周期与最新`, f.yearAllOk === true && f.yearAll === 'OK',
        `all=${f.yearAll} ok=${f.yearAllOk}`)
      ok(`r${round} 设置栏可收起 / 展开（收起后分组真的不占位）`,
        f.barCollapsedOk === true && f.barGroupsHidden === true && f.barExpandedOk === true,
        `collapse=${f.barCollapse} collapsed=${f.barCollapsedOk} hidden=${f.barGroupsHidden} expand=${f.barExpand}/${f.barExpandedOk}`)
      ok(`r${round} 黄色「只接通加密」说明可隐藏 / 再打开`,
        f.marketHiddenOk === true && f.marketShownOk === true,
        `hide=${f.marketHide} hidden=${f.marketHiddenOk} show=${f.marketShow} shown=${f.marketShownOk}`)
      ok(`r${round} 演练：开始后只揭示到开始日第一根（不能偷看未来）`,
        f.replayStartedOk === true && f.replayNoFuture === true && f.replayStartIdx > 0,
        `open=${f.replayOpen} date=${f.replayDate} go=${f.replayGo} started=${f.replayStartedOk} startIdx=${f.replayStartIdx} noFuture=${f.replayNoFuture}`)
      ok(`r${round} 演练：开多成交、略过推进、平仓入账`,
        f.replayHeldOk === true && f.replaySkipOk === true && f.replayClosedOk === true,
        `openAct=${f.replayOpenAct} held=${f.replayHeldOk} entry=${f.replayEntry} skip=${f.replaySkip}/${f.replaySkip2}/${f.replaySkipOk} close=${f.replayCloseAct}/${f.replayClosedOk} trades=${f.replayTradeCount}`)
      ok(`r${round} 演练：手续费只计一次（现金 = 100 + Σ单笔净盈亏）`,
        f.replayFeeOk === true,
        `cash=${f.replayCash} net=${f.replayNet} fees=${f.replayFees}`)
      ok(`r${round} 演练：持仓时 HUD 写「强平价」并在主图画强平价线`,
        f.replayHudLiqOk === true && f.replayLiqLineOk === true,
        `hud="${String(f.replayHudText || '').replace(/\s+/g, ' ').slice(0, 120)}" liq=${f.replayLiq} line=${f.replayLiqLineOk}`)
      ok(`r${round} 演练：开始写 localStorage、退出清掉（刷新可续）`,
        f.replaySavedOk === true && f.replayStorageCleared === true,
        `saved=${JSON.stringify(f.replaySaved)} cleared=${f.replayStorageCleared}`)
      ok(`r${round} 演练：主动结束出绩效弹窗（笔数/胜率/总盈利）+ B/S 可关`,
        f.replayEndedOk === true && f.replayEndStatsOk === true && f.replayMarksOn === true && f.replayMarksOffOk === true,
        `end=${f.replayEndAct}/${f.replayEndedOk} stats=${f.replayEndStatsOk} text="${String(f.replayEndText).slice(0, 160)}" marks=${f.replayMarksOn}/${f.replayMarksOffOk}`)
      ok(`r${round} 演练：结束弹窗「再来一次」重置到开始根`,
        f.replayRestartOk === true,
        `restart=${f.replayRestartAct}/${f.replayRestartOk} endAgain=${f.replayEndAgain}`)
      ok(`r${round} 演练：退出后回到正常图（replay=null、phase=ready）`,
        f.replayExitOk === true, `exit=${f.replayExit}/${f.replayExitOk}`)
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
