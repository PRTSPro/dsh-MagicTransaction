#!/usr/bin/env node
/**
 * verify-monitor-ui.mjs —— 仪表台「实盘 · 监测」页面的**真浏览器**语义回归。
 *
 * 为什么有这个脚本（2026-11-17 事故）：
 *   老板报「不论我怎么切，跑的还是 R4b」。查下来 Host 与监测子进程都正常，
 *   坏的是**页面语义**：① 状态栏从不显示"正在跑哪只策略"（只能看下拉框，而下拉框是本地 state）；
 *   ②「启动监测」在跑时是 disabled，但 CSS 没有 `:disabled` 规则 ⇒ 看起来能点、点下去静默无反应；
 *   ③ 选择只存在 React state 里，切分区/重挂载后被打回默认（= mtime 最新的那只）。
 *   这三条都只在**真浏览器**里成立/证伪（React 受控组件 + CSS + localStorage），
 *   静态读源码看不出来 ⇒ 必须走真界面。
 *
 * 判据（任一条不成立即 rc=1，`--json` 给机器接口）：
 *   A1 运行态可见：状态栏 chip 的策略名 == Host `/monitor/status` 报的运行策略（不跑时两边都空）
 *   A2 结构存在：`[data-monitor-running-strategy]` / 信号流「策略」列 / 每轮 `data-round-strategy`
 *   A3 禁用态可见：样式表里 `.adc-btn:disabled` 有 opacity < 1（不是"看起来能点"）
 *   A4 差异提示：下拉选另一只时，提示区 `data-monitor-switch-hint` 必须报 differs 且主按钮变「切换策略」
 *   A5 选择不丢：切到别的分区再切回「实盘」，下拉框仍是刚选的那只（活过 React 卸载重挂）
 *   A6 页面无 adc/monitor 相关 JS 报错
 *
 * 🔴 零副作用：本脚本**只点导航、改下拉、绝不点启动/停止/切换/跑一轮** ——
 *    不会停掉老板正在跑的监测会话；浏览器用临时 profile，不碰用户自己的 Chrome 与 localStorage。
 *
 * 用法：
 *   node apps/dsh_adata_console/tools/verify-monitor-ui.mjs [--json] [--headed] [--port 9337]
 *                                                           [--out <目录>] [--keep-profile]
 * 退出码：0 全绿 / 1 有判据失败 / 2 环境不可用（找不到 Chrome / token / 页面没起来）
 */
import { spawn } from 'node:child_process'
import { existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { get as httpGet } from 'node:http'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import vm from 'node:vm'

const ORIGIN = 'http://127.0.0.1:3080'
const LOG = path.join(process.env.USERPROFILE || '', '.dsh', 'logs', 'lan-proxy-runtime.log')
const TOKEN_FILE = path.join(process.env.USERPROFILE || '', '.dsh', 'storages', 'adata-console', 'control.token')
const CHROME_CANDIDATES = [
  'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
  'C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe',
  path.join(process.env.LOCALAPPDATA || '', 'Google', 'Chrome', 'Application', 'chrome.exe'),
]

const argv = process.argv.slice(2)
const flag = (name) => argv.includes('--' + name)
const argOf = (name, fallback) => {
  const at = argv.indexOf('--' + name)
  return at >= 0 && argv[at + 1] !== undefined ? argv[at + 1] : fallback
}
const AS_JSON = flag('json')
const HEADED = flag('headed')
const PORT = Number(argOf('port', '9337')) || 9337
const OFFLINE_RECORD = argOf('offline', null)
const STAMP = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19)
const OUT = path.resolve(argOf('out', path.join(os.tmpdir(), 'adata-console-monitor-ui', STAMP)))
const KEEP_PROFILE = flag('keep-profile')

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

const checks = []
const record = (name, pass, detail) => {
  checks.push({ name, pass: pass === true, detail: detail === undefined ? null : detail })
  if (!AS_JSON) console.log(`${pass === true ? 'PASS' : 'FAIL'}  ${name}${detail === undefined ? '' : '  → ' + detail}`)
  return pass === true
}
const fatal = (msg) => { fatalMsg = String(msg); return null }
let fatalMsg = null

function launchToken() {
  if (!existsSync(LOG)) throw new Error('找不到 lan-proxy 日志：' + LOG)
  const hits = [...readFileSync(LOG, 'utf8').matchAll(/dsh web: http:\/\/127\.0\.0\.1:3080\/\?token=([\w-]+)/g)]
  if (hits.length === 0) throw new Error('日志里没有 token 行（dsh web 不是由 lan-proxy 起的？）')
  return hits[hits.length - 1][1]
}

/** 直接用控制令牌问 Host「你到底在跑哪只」—— 判据的唯一真相，不能拿页面自己的话当真相。 */
function hostGet(pathname, query = '') {
  const token = readFileSync(TOKEN_FILE, 'utf8').trim()
  const url = `${ORIGIN}/adata-console/api/${pathname}${query === '' ? '' : '?' + query}`
  return new Promise((resolve, reject) => {
    const req = httpGet(url, { headers: { 'x-adata-console-token': token } }, (res) => {
      let body = ''
      res.setEncoding('utf8')
      res.on('data', (c) => { body += c })
      res.on('end', () => {
        try {
          const json = JSON.parse(body)
          resolve(json?.data ?? json)
        } catch (err) { reject(new Error(`Host ${pathname} 不是 JSON：` + body.slice(0, 200))) }
      })
    })
    req.on('error', reject)
    req.setTimeout(15000, () => { req.destroy(new Error(`Host ${pathname} 超时`)) })
  })
}

/** 旧调用面：默认查旧单策略根（slug=''）。多实例真相走 hostRuns。 */
function hostMonitorStatus(market = 'crypto', slug = '') {
  return hostGet('monitor/status', `market=${market}&slug=${encodeURIComponent(slug)}&limit=3`)
}

/** 多实例真相：所有在跑的实例（2026-11-18 起一个市场可并行多个策略）。 */
async function hostRuns(market = 'crypto') {
  const json = await hostGet('monitor/runs', `market=${market}`)
  const runs = Array.isArray(json?.runs) ? json.runs : []
  const running = runs.filter((r) => r.running === true)
  /* 操作单/A7 的取证对象：优先「在跑且最近一轮有目标持仓」的实例 ——
     没有持仓的实例本来就没有操作单可验（2026-11-19 实测：默认选到空仓的 5m 实例，A7/A9 白判红）。
     其次任一在跑，其次第一个实例，最后旧根 ''。 */
  let primarySlug = running.length > 0 ? String(running[0].slug ?? '') : (runs.length > 0 ? String(runs[0].slug ?? '') : '')
  for (const r of running) {
    const st = await hostMonitorStatus(market, String(r.slug ?? ''))
    const pos = st?.lastRound?.orders?.positions
    if (Array.isArray(pos) && pos.length > 0) { primarySlug = String(r.slug ?? ''); break }
  }
  return {
    runs,
    running,
    runningStrategy: running.length === 1 ? String(running[0].strategy ?? '') : '',
    primarySlug,
  }
}

class Cdp {
  constructor(ws) {
    this.ws = ws
    this.seq = 0
    this.pending = new Map()
    this.events = []
    ws.addEventListener('message', (e) => {
      const m = JSON.parse(e.data)
      if (m.id !== undefined) {
        const slot = this.pending.get(m.id)
        if (slot) { this.pending.delete(m.id); m.error ? slot.reject(new Error('CDP ' + JSON.stringify(m.error))) : slot.resolve(m.result) }
        return
      }
      this.events.push({ method: m.method, params: m.params })
    })
  }
  static async connect(url) {
    const ws = new WebSocket(url)
    await new Promise((res, rej) => {
      ws.addEventListener('open', res, { once: true })
      ws.addEventListener('error', () => rej(new Error('CDP WebSocket 连接失败')), { once: true })
    })
    return new Cdp(ws)
  }
  send(method, params = {}) {
    const id = ++this.seq
    return new Promise((res, rej) => {
      this.pending.set(id, { resolve: res, reject: rej })
      this.ws.send(JSON.stringify({ id, method, params }))
    })
  }
  errors(limit = 20) {
    const out = []
    for (const ev of this.events) {
      if (ev.method === 'Runtime.exceptionThrown') {
        out.push({ kind: 'exception', text: ev.params.exceptionDetails?.exception?.description || ev.params.exceptionDetails?.text })
      } else if (ev.method === 'Runtime.consoleAPICalled' && ev.params.type === 'error') {
        out.push({ kind: 'console.error', text: ev.params.args.map((a) => a.value ?? a.description ?? a.type).join(' ') })
      } else if (ev.method === 'Log.entryAdded' && ev.params.entry?.level === 'error') {
        out.push({ kind: 'log.error', text: ev.params.entry.text })
      }
    }
    return out.slice(-limit)
  }
}

async function ev(cdp, expression, awaitPromise = false) {
  const r = await cdp.send('Runtime.evaluate', { expression, awaitPromise, returnByValue: true, userGesture: true })
  if (r.exceptionDetails) throw new Error('页面内异常：' + (r.exceptionDetails.exception?.description || r.exceptionDetails.text))
  return r.result?.value
}

async function waitFor(fn, ms, label) {
  const end = Date.now() + ms
  let last
  while (Date.now() < end) {
    try {
      const v = await fn()
      if (v !== undefined && v !== null && v !== false) return v
      last = v
    } catch (err) { last = err }
    await sleep(250)
  }
  throw new Error(`超时 ${label}：${last instanceof Error ? last.message : JSON.stringify(last)}`)
}

const clickText = (cdp, re, maxLen = 24) => ev(cdp, `(() => {
  const hit = [...document.querySelectorAll('button,[role="tab"],a')]
    .filter((e) => e.offsetParent !== null && new RegExp(${JSON.stringify(re)}).test((e.innerText || '').trim()) && (e.innerText || '').trim().length <= ${maxLen})[0];
  if (!hit) return 'MISS';
  hit.click();
  return 'OK:' + (hit.innerText || '').trim();
})()`)

/** 打开会话 → 仪表台 → 实盘（侧栏工作区/会话行与 chart-board 的入口约定一致）。 */
async function openLiveSection(cdp, token) {
  await cdp.send('Page.navigate', { url: `${ORIGIN}/?token=${token}` })
  await waitFor(async () => (await ev(cdp, `document.querySelectorAll('[data-row-key], aside').length > 0`)), 30000, '应用外壳')
  await waitFor(async () => (await ev(cdp, `[...document.querySelectorAll('[data-row-key^="workspace:"]')].some((e) => (e.innerText || '').trim() === 'A-data')`)), 20000, 'A-data 工作区行')
  await ev(cdp, `(() => {
    const r = [...document.querySelectorAll('[data-row-key^="workspace:"]')].find((e) => (e.innerText || '').trim() === 'A-data');
    if (r && r.getAttribute('aria-expanded') !== 'true') r.click();
    return 1;
  })()`)
  /* 展开是异步的：等 aria-expanded 变 true 再找会话行（不等就会偶发"侧栏空"） */
  await waitFor(async () => (await ev(cdp, `(() => {
    const r = [...document.querySelectorAll('[data-row-key^="workspace:"]')].find((e) => (e.innerText || '').trim() === 'A-data');
    return !!(r && r.getAttribute('aria-expanded') === 'true');
  })()`)), 15000, 'A-data 展开')
  await sleep(800)
  const ROW_SELECTOR = 'li, [draggable="true"], [role="treeitem"], [role="option"]'
  const SESSION_ROWS = `[...document.querySelectorAll(${JSON.stringify(ROW_SELECTOR)})].filter((e) => e.offsetParent !== null && !String(e.getAttribute('data-row-key') || '').startsWith('workspace:'))`
  /* 会话多时侧栏只显示前几条 + 「展开其余」按钮 */
  for (let i = 0; i < 20; i += 1) {
    const info = JSON.parse(await ev(cdp, `(() => {
      const exp = [...document.querySelectorAll('button')].find((b) => b.offsetParent !== null && /展开其余|展开全部|显示更多/.test(b.innerText || ''));
      const rows = ${SESSION_ROWS};
      const want = rows.filter((e) => /\\d+\\s*(分钟|小时|天|秒)$/.test((e.innerText || '').trim())).length;
      return JSON.stringify({ exp: !!exp, want, all: rows.length });
    })()`))
    if (info.exp && info.want === 0) {
      await ev(cdp, `(() => { const b = [...document.querySelectorAll('button')].find((el) => el.offsetParent !== null && /展开其余|展开全部|显示更多/.test(el.innerText || '')); if (b) b.click(); return 1 })()`)
      await sleep(800)
      continue
    }
    if (info.want > 0 || info.all > 0) break
    await sleep(500)
  }
  const opened = await ev(cdp, `(() => {
    const rows = ${SESSION_ROWS};
    const recent = rows.filter((e) => /\\d+\\s*(分钟|小时|天|秒)$/.test((e.innerText || '').trim()))
      .sort((a, b) => (a.innerText || '').length - (b.innerText || '').length)[0]
      ?? rows.sort((a, b) => (a.innerText || '').length - (b.innerText || '').length)[0];
    if (!recent) return 'MISS';
    recent.click();
    return 'OK:' + (recent.innerText || '').replace(/\\s+/g, ' ').slice(0, 60);
  })()`)
  if (String(opened).startsWith('MISS')) {
    /* 环境变了（侧栏行结构/时间文案变了）时留下证据，别只报一句 MISS */
    const dump = await ev(cdp, `(() => {
      const rows = [...document.querySelectorAll('li, [draggable="true"], [role="treeitem"], [role="option"], [data-row-key]')];
      return JSON.stringify(rows.filter((e) => e.offsetParent !== null).map((e) => (e.innerText || '').replace(/\\s+/g, ' ').trim()).filter((t) => t !== '').slice(0, 60));
    })()`)
    writeFileSync(path.join(OUT, 'sidebar-dump.json'), String(dump), 'utf8')
    throw new Error('侧栏里没有可打开的会话（行文本已存 sidebar-dump.json）')
  }
  await sleep(2500)
  const tab = await clickText(cdp, '^仪表台$', 8)
  if (tab === 'MISS') throw new Error('会话里没有「仪表台」tab')
  await sleep(1500)
  const sec = await clickText(cdp, '^实盘$', 8)
  if (sec === 'MISS') throw new Error('仪表台里没有「实盘」分区')
  return { opened, sec }
}

/** 页面里读"实盘 · 监测"这一屏的可判读状态。 */
const READ_STATE = `(() => {
  const q = (sel) => document.querySelector(sel);
  const chip = q('[data-monitor-running-strategy]');
  const sel = q('[data-monitor-strategy]');
  const statusBox = q('[data-monitor-status]');
  const selectedSlug = statusBox === null ? null : String(statusBox.getAttribute('data-monitor-slug') ?? '');
  const hint = q('[data-monitor-switch-hint]');
  const primary = q('[data-monitor-primary]');
  const stop = q('[data-monitor-stop]');
  const once = q('[data-monitor-once]');
  /* 操作单（怎么买 / 怎么卖）：取**第一个** [data-monitor-orders] = 最近一轮那块 */
  const ord = q('[data-monitor-orders]');
  const holdChip = q('[data-monitor-order-count="hold"]');
  const exitEl = q('[data-monitor-order-exit]');
  const exitHowEl = q('[data-monitor-order-exit-how]');
  const noOrders = q('[data-monitor-no-orders]');
  const roundCells = [...document.querySelectorAll('[data-round-strategy]')];
  const headers = [...document.querySelectorAll('[data-table="monitor-rounds"] th')].map((th) => (th.innerText || '').trim());
  const posHeaders = [...document.querySelectorAll('[data-table="monitor-positions"] th')].map((th) => (th.innerText || '').trim());
  /* 「.adc-btn:disabled」的可见性判据：直接查样式表规则（同源可读 cssRules） */
  let disabledRule = null;
  try {
    for (const sheet of document.styleSheets) {
      let rules = [];
      try { rules = [...sheet.cssRules] } catch { continue }
      for (const rule of rules) {
        if (!rule.selectorText || !rule.style) continue;
        if (/\\.adc-btn[^,{]*:disabled/.test(rule.selectorText) && rule.style.opacity !== '') {
          disabledRule = { selector: rule.selectorText, opacity: rule.style.opacity };
        }
      }
    }
  } catch {}
  /* 真算一遍禁用态的对比度：拿一个临时禁用的按钮比对（不点击任何东西） */
  let opacitySample = null;
  try {
    if (once) {
      const before = getComputedStyle(once).opacity;
      once.setAttribute('disabled', 'disabled');
      const after = getComputedStyle(once).opacity;
      once.removeAttribute('disabled');
      opacitySample = { before, after };
    }
  } catch {}
  return JSON.stringify({
    alive: !!document.body.innerText,
    running: (q('[data-monitor-status]') || {}).getAttribute ? q('[data-monitor-status]').getAttribute('data-running') : null,
    chipText: chip ? (chip.innerText || '').trim() : null,
    selectedSlug,
    selectValue: sel ? sel.value : null,
    selectOptions: sel ? [...sel.options].map((o) => o.value) : [],
    /* 面板自己的报错横幅（API 挂了会在这里说话；判据失败时要能一眼看出是哪一类失败） */
    errorText: (q('.adc-banner.bad') || {}).innerText || null,
    noticeText: (q('[data-monitor-notice]') || {}).innerText || null,
    marketTabs: [...document.querySelectorAll('[data-live-market], .adc-tab')].map((e) => (e.innerText || '').trim()).slice(0, 8),
    hintKind: hint ? hint.getAttribute('data-monitor-switch-hint') : null,
    hintText: hint ? (hint.innerText || '').trim() : null,
    primaryLabel: primary ? (primary.innerText || '').trim() : null,
    primaryKind: primary ? primary.getAttribute('data-monitor-start') : null,
    primaryDisabled: primary ? primary.disabled === true : null,
    hasStrategyColumn: headers.includes('策略'),
    roundCells: roundCells.length,
    /* 多实例（2026-11-18）：实例总览表 / 健康 chip / 持仓锚点 */
    runsRows: document.querySelectorAll('[data-monitor-card]').length,
    cardModes: [...document.querySelectorAll('[data-monitor-card]')].map((e) => e.getAttribute('data-monitor-mode')),
    drawerOpen: document.querySelector('[data-monitor-drawer]') !== null,
    networkLeaks: (() => {
      const section = document.querySelector('[data-section="live"]')
      if (section === null) return []
      const drawer = document.querySelector('[data-monitor-drawer]')
      const text = section.innerText || ''
      const needles = ['monitor.jsonl', '隔离目录', 'console_monitor', ' rc ']
      return needles.filter((needle) => text.includes(needle) && drawer === null)
    })(),
    runSlugs: [...document.querySelectorAll('[data-monitor-run]')].map((e) => e.getAttribute('data-monitor-run')),
    runningRunSlugs: [...document.querySelectorAll('[data-monitor-run-status="running"]')].map((e) => e.getAttribute('data-monitor-run')),
    stoppedRunSlugs: [...document.querySelectorAll('[data-monitor-run-status="stopped"]')].map((e) => e.getAttribute('data-monitor-run')),
    removeButtons: [...document.querySelectorAll('[data-monitor-remove]')].map((e) => e.getAttribute('data-monitor-remove')),
    resumeButtons: [...document.querySelectorAll('[data-monitor-resume]')].map((e) => e.getAttribute('data-monitor-resume')),
    removeConfirmButtons: [...document.querySelectorAll('[data-monitor-remove-confirm]')].map((e) => e.getAttribute('data-monitor-remove-confirm')),
    healthLevels: [...document.querySelectorAll('[data-monitor-health]')].map((e) => e.getAttribute('data-monitor-health')),
    anchorCells: [...document.querySelectorAll('[data-monitor-anchor]')]
      .map((e) => (e.innerText || '').trim()).filter((t) => t !== '' && t !== '—'),
    anchorColumn: posHeaders.some((h) => /持有锚点/.test(h)),
    /* 「怎么买 / 怎么卖」操作单（2026-11-17 需求二）：最近一轮那块 + 逐轮「单」列 */
    ordersAttr: ord ? ord.getAttribute('data-monitor-orders') : null,
    posRows: document.querySelectorAll('[data-table="monitor-positions"] tbody tr').length,
    buyRows: document.querySelectorAll('[data-table="monitor-orders-buy"] tbody tr').length,
    sellRows: document.querySelectorAll('[data-table="monitor-orders-sell"] tbody tr').length,
    holdText: holdChip ? (holdChip.innerText || '').trim() : null,
    exitText: exitEl ? (exitEl.innerText || '').trim() : null,
    exitHowText: exitHowEl ? (exitHowEl.innerText || '').trim() : null,
    hasNoOrders: noOrders !== null,
    notionalValue: (q('[data-monitor-notional]') || {}).value ?? null,
    hasOrdersColumn: headers.includes('单'),
    roundOrdersFilled: [...document.querySelectorAll('[data-round-orders]')]
      .map((e) => String(e.getAttribute('data-round-orders') ?? '')).filter((t) => t !== '').length,
    roundOrdersCells: document.querySelectorAll('[data-round-orders]').length,
    disabledRule,
    opacitySample,
  });
})()`

const pickStrategy = (cdp, name) => ev(cdp, `(() => {
  const sel = document.querySelector('[data-monitor-strategy]');
  if (!sel) return 'MISS';
  sel.value = ${JSON.stringify(name)};
  sel.dispatchEvent(new Event('change', { bubbles: true }));
  return 'OK:' + sel.value;
})()`)

/* 点「删除」按钮（第一下只上膛，第二下才真删——这里只点第一下，验证它不删东西）。 */
const clickRemove = (cdp, slug) => ev(cdp, `(() => {
  const sel = '[data-monitor-remove=' + JSON.stringify(${JSON.stringify(slug)}) + ']';
  const btn = document.querySelector(sel);
  if (!btn) return 'MISS';
  btn.click();
  return 'OK';
})()`)

/* 切市场 tab（用 data-live-market-tab，不靠可见文字——tab 不是 button，clickText 匹配不到）。 */
const switchMarket = (cdp, id) => ev(cdp, `(() => {
  const el = document.querySelector('[data-live-market-tab=' + JSON.stringify(${JSON.stringify(id)}) + ']');
  if (!el) return 'MISS';
  el.click();
  return 'OK';
})()`)

/* 点实例表里的某一行（选中它的详情/操作单）。 */
const clickRun = (cdp, slug) => ev(cdp, `(() => {
  const el = document.querySelector('[data-monitor-run=' + JSON.stringify(${JSON.stringify(slug)}) + ']');
  if (!el) return 'MISS';
  el.click();
  return 'OK';
})()`)

/* ══════════════════════════════════════════════════════════════════════════════════
   离线渲染模式（`--offline <record.json>`）—— 2026-11-20 新增
   为什么要有它：线上监测进程跑的是**旧代码**（它写进 monitor.jsonl 的记录没有 `exit_state`），
   而且有些时点策略目标全 0（= 没有持仓行可看）。这时「真实出场点显示对不对」没法用线上页面验。
   办法：在 Node 里加载**真实的** `ui/client.js`（React 用假实现替身），
   调它自己的 `renderOrders()` 把一条**真数据记录**渲染成元素树 ⇒ 文案与字段全部来自生产代码，
   页面侧一条都不复刻（复刻就等于以后随时能漂移）。
   `LiveMonitorSection` 挂载时会把 `anchorCell / orderTable / renderOrders` 登记到
   `globalThis.__ADATA_CONSOLE_TEST_HOOKS__`；生产环境没有这个全局 ⇒ 那几行不执行。
   ⚠️ 本模式**不连 Host、不碰线上 state、不启动/停止任何监测进程**。
   ══════════════════════════════════════════════════════════════════════════════════ */
const HERE = path.dirname(fileURLToPath(import.meta.url))
const REPO = path.resolve(HERE, '..', '..', '..')
const CLIENT_JS = path.join(REPO, 'apps', 'dsh_adata_console', 'ui', 'client.js')

const flatKids = (arr) => arr.flat(Infinity)
  .filter((c) => c !== null && c !== undefined && c !== false && c !== true)

/** 假 React：只够把组件体跑完并拿到元素树（hooks 全部退化成"初值 + 空 setter"）。 */
function fakeReact() {
  const createElement = (type, props, ...children) => {
    const p = (props === null || props === undefined) ? {} : props
    const kids = flatKids(children)
    if (typeof type === 'function') return type({ ...p, children: kids })
    return { type: String(type), props: p, children: kids }
  }
  return {
    createElement,
    useState: (init) => [typeof init === 'function' ? init() : init, () => {}],
    useEffect: () => {},
    useMemo: (fn) => fn(),
    useRef: (v) => ({ current: v === undefined ? null : v }),
    useCallback: (fn) => fn,
  }
}

/** 在 vm 沙箱里跑真实 client.js，返回它自己登记的渲染函数。 */
function loadRealRenderers() {
  const src = readFileSync(CLIENT_JS, 'utf8')
  const bag = {}
  let captured = null
  const noopEl = { dataset: {}, style: {}, textContent: '', append() {}, remove() {} }
  const sandbox = {
    __ADATA_CONSOLE_TEST_HOOKS__: bag,
    window: { __ModuleLoader__: { load: (m) => { captured = m } } },
    document: {
      createElement: () => noopEl,
      querySelector: () => null,
      querySelectorAll: () => [],
      addEventListener() {}, removeEventListener() {},
      head: { append() {} }, body: { append() {} },
    },
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    location: { href: 'about:blank' },
    fetch: () => Promise.reject(new Error('offline：本模式不联网')),
    setTimeout: () => 0, clearTimeout: () => {},
    setInterval: () => 0, clearInterval: () => {},
    console,
  }
  sandbox.globalThis = sandbox
  const ctx = vm.createContext(sandbox)
  vm.runInContext(src, ctx, { filename: CLIENT_JS })
  if (captured === null) throw new Error('client.js 没有调用 window.__ModuleLoader__.load（文件结构变了？）')
  const mod = captured.factory((name) => {
    if (name === 'react') return fakeReact()
    throw new Error('意外的 require：' + name)
  })
  const views = {}
  mod.apply({
    effect: () => {},                                    /* 不执行副作用（不插 style / 不起定时器） */
    locale: { register: () => () => {}, bind: () => (k) => k },
    slots: { inject: (name, fn) => fn(), register: (spec, comp) => { views[spec?.id ?? ''] = comp; return () => {} } },
  })
  const ConsoleView = Object.values(views)[0]
  if (typeof ConsoleView !== 'function') throw new Error('slots.register 没拿到视图组件')
  try { ConsoleView({}) } catch { /* 挂载只为触发测试钩子；渲染崩了不影响下面直接调渲染函数 */ }
  /* ConsoleView 默认停在「策略」分区 ⇒ LiveMonitorSection 不会被挂载；这里直接挂它一次，
     让组件体执行、把 renderOrders/anchorCell/orderTable 登记到钩子袋里。 */
  if (typeof bag.renderOrders !== 'function' && typeof bag.LiveMonitorSection === 'function') {
    try { bag.LiveMonitorSection({ t: (k) => k }) } catch { /* 同上 */ }
  }
  const need = ['renderOrders', 'anchorCell', 'orderTable']
  const missing = need.filter((k) => typeof bag[k] !== 'function')
  if (missing.length > 0) throw new Error('测试钩子没登记到：' + missing.join(',') + '（client.js 里的 TEST_HOOKS 段被删了？）')
  return bag
}

const escHtml = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  .replace(/"/g, '&quot;')

/** 元素树 → 纯文本（每块一行；表格按行拼）。 */
function toText(node) {
  if (node === null || node === undefined || node === false) return ''
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(toText).filter((t) => t !== '').join('\n')
  const inner = toText(node.children)
  if (node.type === 'tr') return '| ' + node.children.map((c) => toText(c)).join(' | ')
  if (node.type === 'td' || node.type === 'th') return inner
  if (node.type === 'div' || node.type === 'tr' || node.type === 'table' || node.type === 'tbody') return inner
  return inner
}

/** 元素树 → HTML（给截图用）。 */
function toHtml(node, depth = 0) {
  if (node === null || node === undefined || node === false) return ''
  if (typeof node === 'string' || typeof node === 'number') return escHtml(node)
  if (Array.isArray(node)) return node.map((n) => toHtml(n, depth)).join('')
  const p = node.props ?? {}
  const attrs = Object.entries(p)
    .filter(([k, v]) => k !== 'children' && typeof v !== 'function' && v !== null && v !== undefined
      && k !== 'style' && k !== 'key')
    .map(([k, v]) => ' ' + k + '="' + escHtml(v) + '"').join('')
  const style = p.style ? ' style="' + escHtml(Object.entries(p.style)
    .map(([k, v]) => k.replace(/[A-Z]/g, (m) => '-' + m.toLowerCase()) + ':' + String(v)).join(';')) + '"' : ''
  const tag = /^(table|thead|tbody|tr|td|th|div|span|b|br|p|ul|li)$/.test(node.type) ? node.type : 'div'
  if (tag === 'br') return '<br/>'
  return '<' + tag + attrs + style + '>' + toHtml(node.children, depth + 1) + '</' + tag + '>'
}

/** 用临时 profile 起一个 headless Chrome，给离线 HTML 截图（不碰用户自己的 Chrome）。 */
async function screenshotHtml(htmlPath, pngPath) {
  const chromePath = CHROME_CANDIDATES.find((p) => p !== '' && existsSync(p))
  if (!chromePath) throw new Error('找不到 Chrome（试过：' + CHROME_CANDIDATES.join(' ; ') + '）')
  const profileDir = path.join(OUT, '_chrome-profile-offline')
  const port = PORT + 7
  const args = ['--headless=new', '--disable-gpu', '--hide-scrollbars', '--no-first-run',
    '--no-default-browser-check', '--disable-extensions', '--force-device-scale-factor=1',
    '--window-size=1400,900', '--user-data-dir=' + profileDir,
    '--remote-debugging-port=' + String(port), 'about:blank']
  const chrome = spawn(chromePath, args, { stdio: ['ignore', 'ignore', 'pipe'], windowsHide: true })
  let cdp = null
  try {
    await waitFor(async () => {
      const r = await fetch(`http://127.0.0.1:${port}/json/version`).catch(() => null)
      return r?.ok === true ? r : null
    }, 25000, 'Chrome DevTools 端口（离线截图）')
    const list = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()
    const target = list.find((r) => r.type === 'page')
    cdp = await Cdp.connect(target.webSocketDebuggerUrl)
    await cdp.send('Page.enable')
    await cdp.send('Runtime.enable')
    await cdp.send('Page.navigate', { url: 'file:///' + htmlPath.replace(/\\/g, '/') })
    await sleep(900)
    const shot = await cdp.send('Page.captureScreenshot', { format: 'png', fromSurface: true, captureBeyondViewport: true })
    writeFileSync(pngPath, Buffer.from(shot.data, 'base64'))
  } finally {
    try { cdp?.ws?.close() } catch {}
    try { chrome.kill() } catch {}
    await sleep(400)
    if (!KEEP_PROFILE) { try { rmSync(profileDir, { recursive: true, force: true }) } catch {} }
  }
}

/** 把一份记录渲染成 HTML 文件（带页面同款气泡样式，够人眼看）。 */
function writeRenderHtml(htmlPath, title, bodyHtml) {
  writeFileSync(htmlPath, `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>${escHtml(title)}</title>
<style>
 body{background:#0f1115;color:#e6e8ee;font:13px/1.5 "Segoe UI","Microsoft YaHei",sans-serif;padding:16px}
 .adc-livecat{background:#161a22;border:1px solid #262c38;border-radius:8px;padding:10px;margin-bottom:12px}
 .adc-livecathead{display:flex;gap:12px;align-items:center;margin:4px 0}
 .adc-title{font-weight:600}
 .adc-note{color:#9aa4b2;font-size:11px}
 .adc-pos{color:#3ddc84}
 .adc-neg{color:#ff6b6b}
 .adc-tablewrap{overflow:auto;margin:8px 0}
 .adc-cmp-table{border-collapse:collapse;width:100%}
 .adc-cmp-table th,.adc-cmp-table td{border:1px solid #262c38;padding:4px 8px;text-align:left;vertical-align:top;font-size:12px}
 .adc-cmp-table th{background:#1b2130;color:#c8d0dc;white-space:nowrap}
 .adc-chip{border:1px solid #3a4050;border-radius:10px;padding:0 8px;font-size:11px}
 .adc-banner{border-radius:6px;padding:6px 8px;font-size:11px;margin-top:6px}
 .adc-banner.warn{background:#3a2a12;color:#ffd08a}
 .adc-banner.info{background:#12232e;color:#8fd0ff}
</style></head><body>${bodyHtml}</body></html>`, 'utf8')
}

/** 多腿合一（per_leg）用例的判据：**只**看这一份记录渲染出来是否把「设计性缺失」说清楚。
 *  返回 `{ok, detail, fails[]}` —— 变异反证要靠 `fails` 说明"为什么红灯"。 */
function perLegVerdict(rec, renderers) {
  const pos = (rec.orders?.positions ?? [])[0] ?? null
  const tree = renderers.renderOrders(rec, 'monitor-orders')
  const flat = toText(tree).replace(/\s+/g, ' ')
  const cell = pos === null ? '' : toText(renderers.anchorCell(pos.anchor ?? null, pos.exit_state ?? null, pos.side ?? 'long'))
  const lines = cell.split('\n').filter((s) => s.trim() !== '')
  const exitText = String(rec.orders?.exit?.text ?? '')
  const fails = []
  if ((lines[0] ?? '') !== '多腿合一 · 无单一平仓触发价') fails.push('单元格首行=' + JSON.stringify(lines[0] ?? ''))
  if (/⚠️/.test(cell)) fails.push('单元格出现 ⚠️（把设计当故障）')
  if (!/各腿上限/.test(cell)) fails.push('缺「各腿上限」')
  if (!/各腿兜底不可知/.test(cell)) fails.push('缺「各腿兜底不可知」')
  if (!/③ 各腿各走各的/.test(flat)) fails.push('③ 说明没写成 per-leg 那一档')
  if (/最长持有/.test(flat) || /到期（最长持有根数）/.test(flat)) fails.push('出现「最长持有」话术')
  if (exitText !== '' && (!/多腿合一/.test(exitText) || !/无单一平仓触发价/.test(exitText))) {
    fails.push('exit.text 没说清多腿合一/无单一触发价：' + JSON.stringify(exitText))
  }
  return { ok: fails.length === 0, fails, detail: fails.length === 0
    ? '首行=' + JSON.stringify(lines[0] ?? '') + ' ③=per-leg 且无「最长持有」'
    : fails.join(' · ') }
}

async function runOffline(recordPath) {
  mkdirSync(OUT, { recursive: true })
  const renderers = loadRealRenderers()
  record('B0 能从真实 client.js 取到 renderOrders/anchorCell/orderTable（测试钩子）', true,
    '钩子=' + Object.keys(renderers).join(','))

  const cases = [
    { name: '真数据（有真实出场点）', file: recordPath, kind: 'positions' },
  ]
  const main = JSON.parse(readFileSync(recordPath, 'utf8'))
  /* 旧格式记录（线上旧代码 / 2026-11-17 之前那批写的）：没有 exit_state，锚点也没声明 per_segment，
     「怎么卖」还是旧的「最长持有 N 根」文案。用它验向后兼容 —— 旧记录不该被新代码改写口径。 */
  const legacy = JSON.parse(JSON.stringify(main))
  for (const p of (legacy.orders?.positions ?? [])) {
    delete p.exit_state
    if (p.anchor) delete p.anchor.hold_limit_scope
    if (p.anchor) delete p.anchor.semantics_ref
  }
  const OLD_EXIT_TEXT = '止盈 12.00% · 止损 20.00% · 最长持有 40 根（≈6.67 天）'
  if (legacy.orders?.exit) legacy.orders.exit.text = OLD_EXIT_TEXT
  if (legacy.orders) delete legacy.orders.exit_state
  const fcPath = path.join(path.dirname(recordPath), 'record_failclosed.json')
  if (existsSync(fcPath)) cases.push({ name: 'fail-closed（钩子算不出）', file: fcPath, kind: 'failclosed' })
  /* 多腿合一（magic 六族，`exit_semantics="per_leg"`）：**没有单一平仓触发价是设计**
     （老板 2026-11-22 09:11 拍板选 A）⇒ 必须渲染中性说明，不许打 ⚠️、不许写「最长持有 N 根」。 */
  const plPath = path.join(path.dirname(recordPath), 'record_per_leg.json')
  if (existsSync(plPath)) cases.push({ name: '多腿合一（per_leg，设计性无单一触发价）', file: plPath, kind: 'per_leg' })
  cases.push({ name: '旧格式（无 exit_state，向后兼容）', obj: legacy, kind: 'legacy' })

  for (const c of cases) {
    const rec = c.obj ?? JSON.parse(readFileSync(c.file, 'utf8'))
    const tree = renderers.renderOrders(rec, 'monitor-orders')
    const text = toText(tree)
    const tag = c.kind
    writeFileSync(path.join(OUT, 'render-' + tag + '.txt'), text, 'utf8')
    const htmlPath = path.join(OUT, 'render-' + tag + '.html')
    writeRenderHtml(htmlPath, '监测操作单（离线渲染 · ' + c.name + '）', toHtml(tree))

    const pos = (rec.orders?.positions ?? [])[0] ?? null
    const xs = pos?.exit_state ?? null
    const flatText = text.replace(/\s+/g, ' ')
    /* 锚点单元格单独渲染一次：判据要的是「持仓行第一眼看到什么」，不是整页包含什么 */
    const cell = pos === null ? '' : toText(renderers.anchorCell(pos.anchor ?? null, pos.exit_state ?? null, pos.side ?? 'long'))
    const cellLines = cell.split('\n').filter((s) => s.trim() !== '')
    writeFileSync(path.join(OUT, 'anchor-cell-' + tag + '.txt'), cell, 'utf8')
    if (c.kind === 'positions') {
      const wantPx = String(xs?.trigger_px ?? '')
      record('B1 持仓行第一眼是「平仓触发价」，且与后端 trigger_px 同值',
        wantPx !== '' && (cellLines[0] ?? '') === '平仓触发价 ' + wantPx,
        `trigger_px=${wantPx} 单元格首行=${JSON.stringify(cellLines[0] ?? '')}`)
      record('B2 存活段数与兜底到期都在同一格，且兜底到期按北京时间显示',
        cell.includes('存活 ' + String(xs?.alive_spans ?? '?') + ' 段')
          && cell.includes('兜底到期 ' + bjOf(String(xs?.cover_end_bar ?? '')))
          && cell.includes('距兜底 ' + String(xs?.remaining_bars ?? '?') + ' 根'),
        `alive=${String(xs?.alive_spans)} cover_end=${String(xs?.cover_end_bar)} → 北京 ${bjOf(String(xs?.cover_end_bar ?? ''))} 剩余=${String(xs?.remaining_bars)}`)
      record('B3 不再出现「最长持有 / 剩 0 根 / 到期 2026-11-20 12:00」这类单段假上限',
        !/最长持有/.test(flatText) && !/剩\s*0\s*根/.test(flatText)
          && !flatText.includes('到期 ' + bjOf('2026-11-20 04:00:00')),
        `含最长持有=${/最长持有/.test(flatText)} 含"到期 ${bjOf('2026-11-20 04:00:00')}"=${flatText.includes('到期 ' + bjOf('2026-11-20 04:00:00'))}`)
      record('B4 DOM 字段就位（data-anchor-trigger-px / -alive-spans / -cover-end）',
        /data-anchor-trigger-px="/.test(toHtml(tree))
          && /data-anchor-alive-spans="/.test(toHtml(tree))
          && /data-anchor-cover-end="/.test(toHtml(tree)),
        '见 render-positions.html')
      record('B5 「③」说明随真实出场点改写（指向兜底到期，不再说"到期（最长持有根数）"）',
        /③ 兜底到期/.test(flatText) && /不是持仓上限/.test(flatText)
          && !/到期（最长持有根数）/.test(flatText),
        `exitHow=${JSON.stringify((flatText.match(/怎么卖：①[^]*?③[^。]*。/) ?? [''])[0].slice(0, 150))}`)
    } else if (c.kind === 'failclosed') {
      record('B6 钩子算不出 ⇒ 明说「真实出场点未计算出」，且不回落成「最长持有 N 根」',
        (cellLines[0] ?? '').startsWith('⚠️ 真实出场点未计算出')
          && !/平仓触发价/.test(cell) && !/最长持有/.test(cell),
        `单元格首行=${JSON.stringify(cellLines[0] ?? '')}`)
    } else if (c.kind === 'per_leg') {
      /* 多腿合一：设计性缺失 ⇒ 中性说明；只有**真失败**才用 ⚠️（判据 B10/B11 把这条钉死） */
      const v = perLegVerdict(rec, renderers)
      record('B10 per_leg ⇒ 中性说明（不是 ⚠️ 假故障）：无单一平仓触发价 + 各腿上限 + 各腿兜底不可知',
        v.ok, v.detail)
      record('B11 per_leg DOM 字段就位（data-anchor-exit-state="per_leg" / data-monitor-exit-how-kind="per-leg"）',
        /data-anchor-exit-state="per_leg"/.test(toHtml(tree))
          && /data-monitor-exit-how-kind="per-leg"/.test(toHtml(tree)),
        '见 render-per_leg.html')
    } else {
      record('B7 旧格式记录（无 exit_state）⇒ 仍是原文案（向后兼容）',
        /^开仓 /.test(cellLines[0] ?? '') && /持有 \d+\/\d+ 根 · 剩 \d+ 根/.test(cell)
          && /^到期 /m.test(cell) && !/平仓触发价/.test(cell) && !/真实出场点未计算出/.test(cell)
          && flatText.includes(OLD_EXIT_TEXT) && /③ 到期（最长持有根数）/.test(flatText),
        `单元格=${JSON.stringify(cell)}`)
    }

    record('B9 渲染结果里没有 NaN / undefined / null 字面（拿不到就留空，不编数）· ' + c.name,
      !/\bNaN\b|\bundefined\b/.test(text) && !/：null/.test(text),
      `NaN=${/\bNaN\b/.test(text)} undefined=${/\bundefined\b/.test(text)}`)

    /* 真浏览器截图（可选：找不到 Chrome 就记一条 warn，不判红 —— 判据本身是文本/DOM 断言） */
    const png = path.join(OUT, 'render-' + tag + '.png')
    try {
      await screenshotHtml(htmlPath, png)
      record('B8 离线 HTML 用真 Chrome 渲染出图（' + c.name + '）', existsSync(png),
        png + ' (' + (existsSync(png) ? String(readFileSync(png).length) : '0') + ' bytes)')
    } catch (err) {
      record('B8 离线 HTML 用真 Chrome 渲染出图（' + c.name + '）', false, String(err?.message ?? err))
    }
  }
  /* ===== 变异反证（per_leg）：判据本身必须能变红，否则它只是"看起来在验" =====
     M1 把 per_leg 当成算失败 ⇒ 渲染成 ⚠️ 假故障；
     M2 把出场文案写回「最长持有 N 根」（单腿话术套合并仓）。
     两个变异都必须让 `perLegVerdict` 判红。 */
  if (existsSync(plPath)) {
    const base = JSON.parse(readFileSync(plPath, 'utf8'))
    const muts = [
      ['M1 变异：per_leg 被当成算失败（⚠️ 假故障）', (r) => {
        for (const p of (r.orders?.positions ?? [])) {
          if (p.anchor) p.anchor.hold_limit_scope = 'per_segment'
          p.exit_state = { ok: false, error: '（变异）钩子缺失' }
        }
      }],
      ['M2 变异：出场文案退回「最长持有 N 根」', (r) => {
        if (r.orders?.exit) r.orders.exit.text = OLD_EXIT_TEXT
      }],
    ]
    for (const [label, mutate] of muts) {
      const rec = JSON.parse(JSON.stringify(base))
      mutate(rec)
      const v = perLegVerdict(rec, renderers)
      const tag = 'mut_' + label.slice(0, 2)
      writeFileSync(path.join(OUT, 'render-' + tag + '.txt'),
        toText(renderers.renderOrders(rec, 'monitor-orders')), 'utf8')
      record(label + ' ⇒ 判据必须判红', v.ok === false,
        v.ok ? '⚠️ 变异后仍然全绿 ⇒ 判据失效' : '如预期判红：' + v.detail)
    }
  }

  writeFileSync(path.join(OUT, 'offline-summary.json'),
    JSON.stringify({ at: STAMP, record: path.resolve(recordPath), checks }, null, 1), 'utf8')
}

/** UTC naive 字符串 → 北京时间 mm-dd HH:MM（与页面 bjTime 同口径，仅用于断言）。 */
function bjOf(s) {
  if (s === '') return '—'
  const iso = s.includes('T') ? s : s.replace(' ', 'T')
  const t = Date.parse(/([zZ]|[+-]\d\d:?\d\d)$/.test(iso) ? iso : (iso + 'Z'))
  if (!Number.isFinite(t)) return s
  const d = new Date(t + 8 * 3600 * 1000)
  const p = (n) => String(n).padStart(2, '0')
  return p(d.getUTCMonth() + 1) + '-' + p(d.getUTCDate()) + ' ' + p(d.getUTCHours()) + ':' + p(d.getUTCMinutes())
}

async function main() {
  if (checks.length === 0 && fatalMsg === null) mkdirSync(OUT, { recursive: true })
  const token = launchToken()
  const host = await hostRuns('crypto')
  const hostRunning = host.running.length > 0
  const hostStrategy = host.runningStrategy
  mkdirSync(OUT, { recursive: true })
  writeFileSync(path.join(OUT, 'host-status.json'), JSON.stringify(host, null, 1), 'utf8')

  const chromePath = CHROME_CANDIDATES.find((p) => p !== '' && existsSync(p))
  if (!chromePath) throw new Error('找不到 Chrome（试过：' + CHROME_CANDIDATES.join(' ; ') + '）')
  const profileDir = path.join(OUT, '_chrome-profile')
  const args = ['--disable-gpu', '--hide-scrollbars', '--no-first-run', '--no-default-browser-check',
    '--disable-extensions', '--force-device-scale-factor=1', '--window-size=1600,1000',
    '--user-data-dir=' + profileDir, '--remote-debugging-port=' + PORT]
  if (!HEADED) args.unshift('--headless=new')
  args.push('about:blank')
  const chrome = spawn(chromePath, args, { stdio: ['ignore', 'ignore', 'pipe'], windowsHide: true })
  let chromeErr = ''
  chrome.stderr?.on('data', (b) => { chromeErr += String(b) })

  let cdp = null
  try {
    await waitFor(async () => {
      const r = await fetch(`http://127.0.0.1:${PORT}/json/version`).catch(() => null)
      return r?.ok === true ? r : null
    }, 25000, 'Chrome DevTools 端口')
    /* 直接连 page 目标（浏览器级 Target.attachToTarget 在部分版本对 Page.* 域不生效，
       实测会报 "'Page.enable' wasn't found"）—— chart_board 的 verify-real-gui 也用这条路。 */
    const list = await (await fetch(`http://127.0.0.1:${PORT}/json/list`)).json()
    const target = list.find((r) => r.type === 'page')
    if (!target) throw new Error('/json/list 里没有 page 目标')
    cdp = await Cdp.connect(target.webSocketDebuggerUrl)
    await cdp.send('Page.enable')
    await cdp.send('Runtime.enable')
    await cdp.send('Log.enable')

    const open = await openLiveSection(cdp, token)
    /* 多实例：点中 Host 选定的主实例（有持仓的那个），否则页面默认选第一个，
       可能正好是"空仓 + 无出场规则"的实例，让 A7/A9 白判红（2026-11-19 实测）。 */
    if (host.primarySlug !== '') {
      await waitFor(async () => {
        if (await clickRun(cdp, host.primarySlug) === 'MISS') return null
        await sleep(400)
        const s = JSON.parse(await ev(cdp, READ_STATE))
        return s.selectedSlug === host.primarySlug ? true : null
      }, 20000, '选中主实例 ' + host.primarySlug)
    }
    /* 等面板把数据真的拉到（空面板下 select.value 就是 ''，只看"非 null"会读到半成品状态：
       实测会拿 `status=null / strategies=null` 的首帧去判 A1/A2，白判成 FAIL） */
    const state = await waitFor(async () => {
      const s = JSON.parse(await ev(cdp, READ_STATE))
      return (s.selectOptions.length > 0 && s.chipText !== null && s.selectValue !== null) ? s : null
    }, 45000, '实盘监测分区（策略清单 + 运行状态都到齐）')

    /* A1 运行态可见：页面报的策略名 == Host 报的（多实例：唯一在跑才比名字，多个比"运行中 N 个"） */
    if (host.running.length === 1) {
      record('A1 状态栏显示"正在跑的策略"且与 Host 一致', state.chipText === hostStrategy,
        `页面=${JSON.stringify(state.chipText)} host=${JSON.stringify(hostStrategy)}`)
    } else if (host.running.length > 1) {
      record('A1 多实例时状态栏报"运行中 N 个实例"（不拿第一个冒充全局）',
        /^运行中\s*\d+\s*个实例$/.test(String(state.chipText ?? '')),
        `页面=${JSON.stringify(state.chipText)} host.running=${host.running.length}`)
    } else {
      record('A1 未运行时状态栏明说"策略未运行"', state.chipText === '策略未运行',
        `页面=${JSON.stringify(state.chipText)} host.running=0`)
    }

    /* A2 结构：逐轮策略列存在 */
    record('A2 信号流有「策略」列且每轮都能标出策略', state.hasStrategyColumn === true && state.roundCells > 0,
      `列=${state.hasStrategyColumn} 轮次单元格=${state.roundCells}`)

    /* A3 禁用态可见：样式规则 + 真算出来的 opacity */
    const opacityValue = Number(state.disabledRule?.opacity)
    const sampleOk = state.opacitySample !== null
      && Number(state.opacitySample.before) === 1
      && Number(state.opacitySample.after) < 1
    record('A3 禁用按钮看得出被禁用（不是"看起来能点"）',
      Number.isFinite(opacityValue) && opacityValue < 1 && sampleOk === true,
      `规则=${JSON.stringify(state.disabledRule)} 实测=${JSON.stringify(state.opacitySample)}`)

    /* A4 选另一只 ⇒ 明确提示差异 + 主按钮变「切换策略」（只改下拉，不点） */
    const other = state.selectOptions.find((name) => name !== hostStrategy && name !== state.selectValue)
      ?? state.selectOptions.find((name) => name !== state.selectValue)
    if (other === undefined) {
      record('A4 存在可切换的其它策略', false, '下拉里只有一只策略，无法验证切换语义')
    } else {
      const picked = await pickStrategy(cdp, other)
      await sleep(600)
      const after = JSON.parse(await ev(cdp, READ_STATE))
      if (hostRunning) {
        record('A4 选了与运行中不同的策略 ⇒ 提示差异 + 主按钮=「启动新实例」（多实例不切换）',
          after.hintKind === 'differs' && after.primaryKind === 'start' && after.primaryLabel === '启动新实例',
          `picked=${picked} hint=${after.hintKind} label=${JSON.stringify(after.primaryLabel)} kind=${after.primaryKind}`)
      } else {
        record('A4 未运行时选策略 ⇒ 主按钮=「启动监测」且不误报差异',
          after.hintKind === 'idle' && after.primaryLabel === '启动监测' && after.primaryKind === 'start',
          `picked=${picked} hint=${after.hintKind} label=${JSON.stringify(after.primaryLabel)} kind=${after.primaryKind}`)
      }

      /* A5 选择活过 React 卸载重挂：切去别的分区再切回 */
      const away = await clickText(cdp, '^策略研发$', 8)
      await sleep(1200)
      const back = await clickText(cdp, '^实盘$', 8)
      const remount = await waitFor(async () => {
        const s = JSON.parse(await ev(cdp, READ_STATE))
        return s.selectValue !== null && s.selectOptions.length > 0 ? s : null
      }, 20000, '切回实盘分区')
      record('A5 切分区回来选择不丢（不再被打回默认策略）',
        away !== 'MISS' && back !== 'MISS' && remount.selectValue === other
          && remount.hintKind === (hostRunning ? 'differs' : 'idle'),
        `离开=${away} 回来=${back} 选择=${JSON.stringify(remount.selectValue)} 期望=${JSON.stringify(other)} hint=${remount.hintKind}`)
    }

    /* A6 页面无本插件相关报错。
       ⚠️ 只看报错**首行**：所有 client 插件被打进同一个 `??` 合并 bundle，任何插件报错的堆栈 URL 里
       都会出现 `@local/dsh-adata-console-ui/client.js` —— 拿整段 text 去匹配等于把外壳的错算到自己头上
       （实测踩过：DSH 侧栏 "Session reference ... is released" 被误判成 adc 的错）。 */
    const firstLine = (e) => String(e.text ?? '').split('\n')[0]
    const errs = cdp.errors().filter((e) => /\badc[-_ ]|data-monitor|adata-console/i.test(firstLine(e)))
    record('A6 页面无 adc/monitor 相关 JS 报错', errs.length === 0,
      errs.length === 0 ? '无' : JSON.stringify(errs.slice(0, 3).map((e) => ({ kind: e.kind, head: firstLine(e).slice(0, 160) }))))

    /* A7 操作单：最近一轮的「怎么买 / 怎么卖」必须与 Host 同一份记录同数。
       这里**重新读一次**页面（A5 刚做过卸载重挂）⇒ 顺带证明操作单块活过重挂载。 */
    let state2 = JSON.parse(await ev(cdp, READ_STATE))
    const ordersOfHost = async () => ((await hostMonitorStatus('crypto', host.primarySlug))?.lastRound?.orders) ?? null
    let hostOrders = await ordersOfHost()
    const counts = (h) => ({
      schema: String(h?.schema ?? 1),
      pos: Array.isArray(h?.positions) ? h.positions.length : 0,
      buy: Array.isArray(h?.buy) ? h.buy.length : 0,
      sell: Array.isArray(h?.sell) ? h.sell.length : 0,
      hold: Number.isFinite(Number(h?.hold_n)) ? Number(h.hold_n) : 0,
    })
    const pageCounts = (s) => ({ schema: String(s.ordersAttr), pos: s.posRows, buy: s.buyRows, sell: s.sellRows })
    const sameCounts = (p, h) => String(p.schema) === String(h.schema) && p.pos === h.pos && p.buy === h.buy && p.sell === h.sell
    if (hostOrders === null) {
      record('A7 最近一轮记录带 orders（没有就无法验证操作单）', false,
        'Host lastRound 里没有 orders 字段：先让监测跑完一轮带 orders 的记录再验')
    } else {
      /* 竞态：验证期间监测可能刚跑完新的一轮 ⇒ 数不一致就重取一次 Host 再比 */
      if (!sameCounts(pageCounts(state2), counts(hostOrders))) {
        const again = await ordersOfHost()
        if (again !== null) hostOrders = again
        await sleep(250)
        state2 = JSON.parse(await ev(cdp, READ_STATE))
      }
      const eh = counts(hostOrders)
      const ep = pageCounts(state2)
      record('A7 操作单块与 Host 记录同源同数（目标持仓 / BUY / SELL）', sameCounts(ep, eh),
        `页面=${JSON.stringify(ep)} host=${JSON.stringify(eh)}`)
      record('A7 无增量时明说"本轮无需下单"，有增量时逐笔列出', eh.buy + eh.sell === 0
        ? state2.hasNoOrders === true
        : (state2.buyRows === eh.buy && state2.sellRows === eh.sell),
      `页面 noOrders=${state2.hasNoOrders} buyRows=${state2.buyRows} sellRows=${state2.sellRows} host buy=${eh.buy} sell=${eh.sell}`)
      const holdOk = new RegExp('不动\\s*' + String(eh.hold) + '\\s*只').test(String(state2.holdText ?? ''))
      /* 出场规则要能被认出是"怎么卖"这一栏（只出现数值不算 —— 变异实验里删掉标题串曾混过去），
         并且必须有「不代算价位」的口径说明（本机无账户，乱报价位就是骗人）。 */
      const exitOk = hostOrders?.exit?.text
        ? (String(state2.exitText ?? '').includes(String(hostOrders.exit.text))
          && /怎么卖/.test(String(state2.exitText ?? '')))
        : state2.exitText !== null
      const howOk = /入场价/.test(String(state2.exitHowText ?? ''))
      record('A7 「不动 N 只」与出场规则（怎么卖）都显示、且不代算价位', holdOk && exitOk === true && howOk,
        `hold=${JSON.stringify(state2.holdText)} 期望不动${eh.hold}只 · exit=${JSON.stringify(String(state2.exitText ?? '').slice(0, 90))} · exitHow=${JSON.stringify(String(state2.exitHowText ?? '').slice(0, 60))}`)
    }
    record('A7b 信号流有「单」列且每轮都标出 B/S 或"不动"',
      state2.hasOrdersColumn === true && state2.roundOrdersCells > 0 && state2.roundOrdersFilled > 0,
      `列=${state2.hasOrdersColumn} 单元格=${state2.roundOrdersCells} 有值=${state2.roundOrdersFilled}`)

    /* A8 多实例总览：实例表存在且行数与 Host 的 runs 一致（多策略同时监测的入口） */
    record('A8 实例总览表列出全部监测实例（与 Host runs 同数）',
      state2.runsRows === host.runs.length && state2.runsRows > 0,
      `页面行=${state2.runsRows} host runs=${host.runs.length} slugs=${JSON.stringify(state2.runSlugs)}`)

    /* A13 卡片制：主界面不许出现技术细节（隔离目录 / monitor.jsonl / rc），详情抽屉没开时也不许 */
    record('A13 主界面不暴露技术细节（隔离目录 / monitor.jsonl / rc）',
      state2.networkLeaks.length === 0 && state2.drawerOpen === false,
      `泄漏=${JSON.stringify(state2.networkLeaks)} drawerOpen=${String(state2.drawerOpen)}`)

    /* A9 持仓锚点：Host 说 anchor.available 时，页面「持有锚点」列必须真有内容（不是 —） */
    const hostOrders2 = await ordersOfHost()
    const anchorHost = hostOrders2?.anchor ?? null
    if (anchorHost?.available === true) {
      record('A9 目标持仓表有「持有锚点」列且至少一行有开仓/持有信息',
        state2.anchorColumn === true && state2.anchorCells.length > 0,
        `列=${state2.anchorColumn} 有内容行=${state2.anchorCells.length} 首行=${JSON.stringify(state2.anchorCells[0] ?? null)}`)
    } else {
      record('A9 锚点不可用时页面明说原因（不假装有锚点）',
        state2.anchorColumn === true && (state2.anchorCells.length === 0 || String(anchorHost?.why ?? '') !== ''),
        `列=${state2.anchorColumn} anchor.available=${String(anchorHost?.available)} why=${JSON.stringify(anchorHost?.why ?? null)}`)
    }

    /* A10 删除入口：只有已停止的实例才给「删除」（在跑的不给——删正在写的目录 = 事故） */
    const removable = state2.removeButtons
    const stoppedOk = state2.stoppedRunSlugs.every((s) => removable.includes(s))
    const runningClean = state2.runningRunSlugs.every((s) => !removable.includes(s))
    record('A10 已停止实例有「删除」入口、在跑实例没有',
      stoppedOk && runningClean
        && state2.stoppedRunSlugs.length + state2.runningRunSlugs.length === state2.runsRows,
      `stopped=${JSON.stringify(state2.stoppedRunSlugs)} running=${JSON.stringify(state2.runningRunSlugs)} remove=${JSON.stringify(removable)}`)

    /* A12「继续」入口：已停止的实例要有（沿用同一目录接着跑），在跑的不给（避免误点重复起一份）。
       只查入口一致性，不点（点它会真的拉起监测进程）。 */
    const resumable = state2.resumeButtons
    const resumeOk = state2.stoppedRunSlugs.every((s) => resumable.includes(s))
    const resumeClean = state2.runningRunSlugs.every((s) => !resumable.includes(s))
    record('A12 已停止实例有「继续」入口、在跑实例没有',
      resumeOk && resumeClean,
      `stopped=${JSON.stringify(state2.stoppedRunSlugs)} running=${JSON.stringify(state2.runningRunSlugs)} resume=${JSON.stringify(resumable)}`)

    /* A11 删除必须二次确认：第一次点只"上膛"（出现确认按钮），目录与 Host runs 都不许变；
       再用「切市场→切回」复位（market effect 清 armed 与提示），保证截图是干净状态 */
    if (state2.stoppedRunSlugs.length > 0) {
      const targetSlug = state2.stoppedRunSlugs[0]
      const clicked = await clickRemove(cdp, targetSlug)
      await sleep(500)
      const armed = JSON.parse(await ev(cdp, READ_STATE))
      const hostAfter = await hostRuns('crypto')
      const away = await switchMarket(cdp, 'ashare')
      await sleep(800)
      const back = await switchMarket(cdp, 'crypto')
      await sleep(1500)
      const left = await ev(cdp, `document.querySelectorAll('[data-monitor-remove-confirm]').length`)
      record('A11 删除要二次确认（第一下只上膛、不删目录；切市场能复位）',
        clicked === 'OK' && armed.removeConfirmButtons.includes(targetSlug)
          && hostAfter.runs.length === host.runs.length
          && away === 'OK' && back === 'OK' && Number(left) === 0,
        `click=${clicked} confirm=${JSON.stringify(armed.removeConfirmButtons)} host runs ${host.runs.length}→${hostAfter.runs.length} away=${away} back=${back} left=${left}`)
    } else {
      record('A11 删除要二次确认（当前没有已停止实例，跳过实点）', true, '无 stopped 实例')
    }

    const shot = await cdp.send('Page.captureScreenshot', { format: 'png', fromSurface: true })
    writeFileSync(path.join(OUT, 'live-monitor.png'), Buffer.from(shot.data, 'base64'))
    writeFileSync(path.join(OUT, 'report.json'), JSON.stringify({ at: STAMP, open, host: { running: hostRunning, strategy: hostStrategy }, final: JSON.parse(await ev(cdp, READ_STATE)), checks }, null, 1), 'utf8')
  } finally {
    try { cdp?.ws?.close() } catch {}
    try { chrome.kill() } catch {}
    await sleep(600)
    if (!KEEP_PROFILE) { try { rmSync(profileDir, { recursive: true, force: true }) } catch {} }
  }
}

let rc = 0
try {
  /* `--offline <record.json>`：只渲染给定记录（不连 Host、不起监测、不碰线上 state） */
  if (OFFLINE_RECORD !== null && OFFLINE_RECORD !== undefined) await runOffline(String(OFFLINE_RECORD))
  else await main()
  if (checks.length === 0) throw new Error(fatalMsg ?? '没有任何判据被执行')
  rc = checks.every((c) => c.pass) ? 0 : 1
} catch (err) {
  rc = 2
  record('环境可用', false, String(err?.stack ?? err?.message ?? err).split('\n').slice(0, 6).join(' | '))
}

if (AS_JSON) {
  console.log(JSON.stringify({ ok: rc === 0, rc, out: OUT, checks }, null, 1))
} else {
  console.log('')
  console.log(`判据 ${checks.filter((c) => c.pass).length}/${checks.length} 通过 · rc=${rc} · 证据 ${OUT}`)
}
process.exit(rc)
