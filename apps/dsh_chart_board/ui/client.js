/**
 * dsh-chart-board-ui —— K 线看板（Client 半，浏览器里跑）。
 *
 * 形态：不是独立 tab，而是**挂在现有仪表台里**的第五分区「K 线看板」（老板硬约束：
 * 打开仪表台就能看到看板）。挂载方式 = 仪表台 `ui/client.js` 里
 * `require.async('@local/dsh-chart-board-ui')`（dsh-client-modules 的 `import()` 支持跨包懒加载），
 * 拿到本文件导出的 `ChartBoardPanel` 渲染。本包缺失/加载失败时仪表台只显示一条安装提示，
 * 不会把整页拖垮（懒加载 + try/catch 隔离）。
 *
 * 渲染库：KLineChart 10.1.0（Apache-2.0），UMD 原文随包放在
 * `client.vendor-klinecharts.js`（= UMD + 3 行 `__ModuleLoader__.load` 外壳），
 * 通过 `require.async('./client.vendor-klinecharts.js')` 在**首次进入看板时**才加载
 * —— 不进首屏包，不装 npm、不跑构建。
 *
 * 数据：只认 Host 半 `/chart-board/api/kline`（`{t,o,h,l,c,v,qv}`，t = 开盘时刻毫秒 UTC）。
 * 时间口径：加密 `ts` 是 **UTC naive**，本组件用 `timezone:'UTC'` 渲染并显式标注 UTC。
 */
window.__ModuleLoader__.load({
  id: '@local/dsh-chart-board-ui',
  factory(require) {
    const React = require('react')
    if (React === null || typeof React !== 'object' || typeof React.createElement !== 'function') {
      throw new Error('chart-board-ui: require("react") 没拿到 React 构造函数')
    }
    const h = React.createElement
    const { useCallback, useEffect, useMemo, useRef, useState } = React

    /* ------------------------------------------------------------ 常量 */

    const API = '/chart-board/api'
    const VENDOR_CHUNK = './client.vendor-klinecharts.js'
    const STYLE_ID = 'chart-board-ui-css'
    const DEFAULT_LIMIT = 500
    const MAX_LIMIT = 1500

    /** 兜底周期表（正常从 `/chart-board/api/markets` 拿，Host 是唯一真相）。 */
    const FALLBACK_FREQS = [
      { id: '1m', label: '1 分', kc: { type: 'minute', span: 1 } },
      { id: '5m', label: '5 分', kc: { type: 'minute', span: 5 } },
      { id: '15m', label: '15 分', kc: { type: 'minute', span: 15 } },
      { id: '30m', label: '30 分', kc: { type: 'minute', span: 30 } },
      { id: '1h', label: '1 时', kc: { type: 'hour', span: 1 } },
      { id: '4h', label: '4 时', kc: { type: 'hour', span: 4 } },
      { id: '8h', label: '8 时', kc: { type: 'hour', span: 8 } },
      { id: '1d', label: '日', kc: { type: 'day', span: 1 } },
    ]

    /** 指标：pane = 独立副图；overlay = 叠在蜡烛主图（KLineChart 只允许与蜡烛兼容的那几个）。 */
    const INDICATORS = [
      { id: 'VOL', label: '成交量', kind: 'pane' },
      { id: 'MACD', label: 'MACD', kind: 'pane' },
      { id: 'KDJ', label: 'KDJ', kind: 'pane' },
      { id: 'RSI', label: 'RSI', kind: 'pane' },
      { id: 'BOLL', label: 'BOLL', kind: 'overlay' },
      { id: 'MA', label: 'MA', kind: 'overlay' },
    ]
    const DEFAULT_INDICATORS = ['VOL', 'MACD', 'KDJ']

    /** 快捷标的（其余从 /symbols 的 datalist 里选，或直接手输）。 */
    const QUICK_SYMBOLS = ['BTCUSDT', 'ETHUSDT', 'SOLUSDT', 'BNBUSDT', 'XRPUSDT', 'DOGEUSDT']

    /* -------------------------------------------------------------- CSS */

    const CSS = [
      '.cb-root{flex:1;min-height:0;display:flex;flex-direction:column;overflow:hidden;gap:8px}',
      '.cb-bar{display:flex;flex-wrap:wrap;align-items:center;gap:6px 10px;flex:0 0 auto}',
      '.cb-group{display:flex;align-items:center;gap:4px}',
      '.cb-label{font-size:11.5px;color:var(--dsw-alias-label-caption,#8b949e)}',
      '.cb-select,.cb-input{border:1px solid var(--dsw-alias-border-l2,rgba(127,127,127,.3));background:transparent;',
      'color:inherit;border-radius:6px;padding:3px 6px;font-size:12px;line-height:1.5;max-width:200px}',
      '.cb-input{width:132px;text-transform:uppercase}',
      '.cb-btn{border:1px solid var(--dsw-alias-border-l2,rgba(127,127,127,.3));background:transparent;color:inherit;',
      'border-radius:6px;padding:3px 9px;font-size:12px;cursor:pointer;line-height:1.5}',
      '.cb-btn:hover{background:var(--dsw-alias-interactive-bg-hover,rgba(127,127,127,.12))}',
      '.cb-btn[aria-pressed="true"]{border-color:var(--dsw-alias-brand-primary,#3b82f6);color:var(--dsw-alias-brand-primary,#3b82f6)}',
      '.cb-btn:disabled{opacity:.45;cursor:not-allowed}',
      '.cb-info{flex:0 0 auto;font-size:11.5px;color:var(--dsw-alias-label-secondary,#6b7280);',
      'display:flex;flex-wrap:wrap;gap:4px 12px;align-items:baseline}',
      '.cb-info b{font-weight:600;color:var(--dsw-alias-label-primary,#1f2328);font-variant-numeric:tabular-nums}',
      '.cb-num{font-variant-numeric:tabular-nums}',
      '.cb-chart{flex:1 1 auto;min-height:420px;position:relative;border-radius:8px;overflow:hidden;',
      'border:1px solid var(--dsw-alias-border-l2,rgba(127,127,127,.22))}',
      '.cb-banner{flex:0 0 auto;border-radius:8px;padding:6px 10px;font-size:12px;line-height:1.6}',
      '.cb-banner.warn{background:rgba(234,179,8,.12);border:1px solid rgba(234,179,8,.32);color:#8a6d1f}',
      '.cb-banner.err{background:rgba(239,68,68,.10);border:1px solid rgba(239,68,68,.32);color:#c0392b}',
      '.cb-banner.ok{background:rgba(16,185,129,.10);border:1px solid rgba(16,185,129,.3);color:#0a7f43}',
      '.cb-banner code{background:rgba(127,127,127,.14);padding:1px 5px;border-radius:4px}',
      '.cb-canvas{position:absolute;inset:0;overflow:hidden}',
      '.cb-status{position:absolute;inset:0;z-index:2;display:flex;flex-direction:column;align-items:center;',
      'justify-content:center;gap:8px;padding:16px;text-align:center;font-size:12.5px;line-height:1.7;',
      'color:var(--dsw-alias-label-secondary,#6b7280);background:rgba(127,127,127,.05)}',
      '.cb-status.warn{color:#8a6d1f;background:rgba(234,179,8,.10)}',
      '.cb-status.err{color:#c0392b;background:rgba(239,68,68,.08)}',
      '.cb-status-title{font-weight:600;font-size:13px}',
      '.cb-status-actions{display:flex;gap:8px;align-items:center}',
      '.cb-boundary{flex:1;min-height:0;display:flex;flex-direction:column;gap:8px;overflow:hidden}',
      '.cb-details{font-size:11.5px;color:var(--dsw-alias-label-secondary,#6b7280)}',
      '.cb-details pre{max-height:160px;overflow:auto;background:rgba(127,127,127,.08);padding:6px;border-radius:6px;margin:4px 0 0}',
    ].join('')

    function ensureStyles() {
      if (typeof document === 'undefined') return
      if (document.getElementById(STYLE_ID) !== null) return
      const tag = document.createElement('style')
      tag.id = STYLE_ID
      tag.dataset.plugin = 'chart-board-ui'
      tag.textContent = CSS
      document.head.appendChild(tag)
    }

    /* ---------------------------------------------------------- 工具函数 */

    const pad2 = (n) => String(n).padStart(2, '0')

    /** 毫秒 → UTC `YYYY-MM-DD HH:MM`（看板一律 UTC，避免本地时区误读）。 */
    function fmtUtc(ms, withSeconds) {
      if (ms === undefined || ms === null || !Number.isFinite(ms)) return '—'
      const d = new Date(ms)
      const base = d.getUTCFullYear() + '-' + pad2(d.getUTCMonth() + 1) + '-' + pad2(d.getUTCDate()) +
        ' ' + pad2(d.getUTCHours()) + ':' + pad2(d.getUTCMinutes())
      return withSeconds === true ? base + ':' + pad2(d.getUTCSeconds()) : base
    }

    /** 毫秒 → `YYYY-MM-DD HH:MM:SS`（UTC naive，Host 的 `end` 参数只认这个形态）。 */
    const fmtUtcParam = (ms) => fmtUtc(ms, true)

    /** 数值缩写（成交量轴上不至于一屏 8 位数）。 */
    function fmtCompact(value) {
      const n = Number(value)
      if (!Number.isFinite(n)) return '—'
      const abs = Math.abs(n)
      if (abs >= 1e9) return (n / 1e9).toFixed(2) + 'B'
      if (abs >= 1e6) return (n / 1e6).toFixed(2) + 'M'
      if (abs >= 1e3) return (n / 1e3).toFixed(2) + 'K'
      return String(Math.round(n * 100) / 100)
    }

    /**
     * Host 的紧凑 bar `{t,o,h,l,c,v,qv}` → KLineChart v10 的 KLineData
     * `{timestamp,open,high,low,close,volume,turnover}`。
     * 🔴 别省这层映射：v10 只认 `timestamp/close…`，喂紧凑字段会画出 NaN 蜡烛、
     * 副图全 NaN、tooltip 抛 `RangeError: Invalid time value`（2026-11-12 浏览器实测抓到）。
     */
    function toKLineBars(list) {
      if (!Array.isArray(list)) return []
      const out = []
      for (const b of list) {
        if (b === null || typeof b !== 'object') continue
        const timestamp = Number(b.t)
        const open = Number(b.o)
        const high = Number(b.h)
        const low = Number(b.l)
        const close = Number(b.c)
        const volume = Number(b.v)
        if (!Number.isFinite(timestamp) || !Number.isFinite(open) || !Number.isFinite(high) ||
            !Number.isFinite(low) || !Number.isFinite(close)) continue
        const bar = { timestamp, open, high, low, close, volume: Number.isFinite(volume) ? volume : 0 }
        const turnover = Number(b.qv)
        if (Number.isFinite(turnover)) bar.turnover = turnover
        out.push(bar)
      }
      return out
    }

    /** 统一的 `{schema:1,ok}` 取数：非 2xx / ok!==true / 超时 一律抛错（不吞、不猜）。 */
    const API_TIMEOUT_MS = 25000
    async function apiGet(action, params) {
      const usp = new URLSearchParams()
      for (const [key, value] of Object.entries(params || {})) {
        if (value === undefined || value === null || value === '') continue
        usp.set(key, String(value))
      }
      const url = API + '/' + action + (usp.toString() === '' ? '' : '?' + usp.toString())
      // 超时保护：Host 半卡住时不能在 UI 上无限「取数中」（老板看到的就是一直转圈）。
      const ctrl = typeof AbortController === 'function' ? new AbortController() : null
      let timer = 0
      if (ctrl !== null) timer = setTimeout(() => { try { ctrl.abort() } catch { /* 忽略 */ } }, API_TIMEOUT_MS)
      let res = null
      let text = ''
      try {
        res = await fetch(url, { headers: { accept: 'application/json' }, cache: 'no-store', signal: ctrl === null ? undefined : ctrl.signal })
        text = await res.text()
      } catch (e) {
        const aborted = e !== null && e !== undefined && (e.name === 'AbortError' || (ctrl !== null && ctrl.signal.aborted))
        const error = new Error(aborted
          ? `接口超时（>${Math.round(API_TIMEOUT_MS / 1000)} 秒无响应）：${url}`
          : '接口不可达：' + String((e && e.message) || e))
        error.code = aborted ? 'timeout' : 'network_error'
        throw error
      } finally {
        if (timer !== 0) clearTimeout(timer)
      }
      let body = null
      try {
        body = JSON.parse(text)
      } catch {
        throw new Error(`接口返回非 JSON（HTTP ${res.status}）：${String(text).slice(0, 200)}`)
      }
      if (body === null || body.ok !== true) {
        const err = (body && body.error) || {}
        const error = new Error(err.message || `HTTP ${res.status}`)
        error.code = err.code || 'http_' + res.status
        error.detail = err.detail || null
        error.status = res.status
        throw error
      }
      return body.data
    }

    /**
     * 容器是否真的有可绘面积。
     * 🔴 0 尺寸时调 `klinecharts.init()` 会拿到 0×0 画布（或库内除零）——必须等布局恢复再建图，
     * 而不是把异常抛给外层 React（那会把整个槽位带走）。
     */
    function hasLayout(el) {
      if (el === null || el === undefined) return false
      return (el.clientWidth | 0) >= 2 && (el.clientHeight | 0) >= 2
    }

    /**
     * 清空**图表自己拥有**的节点（`.cb-canvas`，React 从不在里面渲染子节点）。
     * 🔴 绝不对 React 管辖的节点做 `innerHTML=''`：那会把 React 记录的子节点删掉，
     * 下一次 commit 的 `removeChild` 就抛 NotFoundError，冒泡出去整个 `conversation.view` 槽位塌掉
     * （2026-11-12 真实仪表台复现，老板看到「闪一下即白屏」）。
     */
    function clearOwned(node) {
      if (node === null || node === undefined) return
      try {
        while (node.firstChild !== null) node.removeChild(node.firstChild)
      } catch { /* 节点已被移出文档 */ }
    }

    /* ------------------------------------------------ KLineChart 动态加载 */

    let vendorPromise = null
    /** 懒加载 vendor（UMD 原文 + 3 行外壳），失败缓存错误、不静默重试。 */
    function loadVendor() {
      if (vendorPromise !== null) return vendorPromise
      vendorPromise = Promise.resolve()
        .then(() => require.async(VENDOR_CHUNK))
        .then((mod) => {
          const kc = mod && (typeof mod.init === 'function' ? mod : mod.klinecharts)
          if (kc === undefined || kc === null || typeof kc.init !== 'function') {
            throw new Error('KLineChart 模块没导出 init（chunk 外壳或 UMD 被改坏？）')
          }
          return kc
        })
        .catch((error) => {
          vendorPromise = null
          throw new Error('加载 KLineChart 失败：' + String((error && error.message) || error))
        })
      return vendorPromise
    }

    /* ------------------------------------------------------------ 主题 */

    const DARK = {
      bg: '#131722',
      grid: 'rgba(42,46,57,.85)',
      line: '#2a2e39',
      text: '#9aa4b2',
      cross: '#758696',
      crossBg: '#4c525e',
      up: '#26a69a',
      down: '#ef5350',
      noChange: '#8b949e',
    }
    const LIGHT = {
      bg: '#ffffff',
      grid: 'rgba(229,231,235,.9)',
      line: '#e5e7eb',
      text: '#6b7280',
      cross: '#9ca3af',
      crossBg: '#4b5563',
      up: '#26a69a',
      down: '#ef5350',
      noChange: '#9ca3af',
    }

    /** 从容器继承的 `color` 亮度判深浅（DSH 主题走 CSS 变量，读不到就按浅色）。 */
    function readPalette(el) {
      let dark = false
      try {
        const color = getComputedStyle(el || document.body).color || ''
        const m = /rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)/.exec(color)
        if (m !== null) {
          const lum = Number(m[1]) * 0.299 + Number(m[2]) * 0.587 + Number(m[3]) * 0.114
          dark = lum > 140
        }
      } catch {
        dark = false
      }
      return dark ? DARK : LIGHT
    }

    /** KLineChart 样式（v10 的 styles 是深合并，未知键会被忽略；这里只用稳的键）。 */
    function buildStyles(el) {
      const p = readPalette(el)
      return {
        grid: {
          horizontal: { color: p.grid, style: 'dashed', size: 1 },
          vertical: { color: p.grid, style: 'dashed', size: 1 },
        },
        candle: {
          bar: {
            upColor: p.up,
            downColor: p.down,
            noChangeColor: p.noChange,
            upBorderColor: p.up,
            downBorderColor: p.down,
            upWickColor: p.up,
            downWickColor: p.down,
          },
          priceMark: {
            last: { upColor: p.up, downColor: p.down, noChangeColor: p.noChange, text: { color: '#ffffff' } },
            high: { color: p.text, text: { color: p.text } },
            low: { color: p.text, text: { color: p.text } },
          },
          tooltip: { text: { color: p.text } },
        },
        indicator: {
          tooltip: { text: { color: p.text } },
          lastValueMark: { text: { color: '#ffffff' } },
        },
        xAxis: {
          axisLine: { color: p.line },
          tickLine: { color: p.line },
          tickText: { color: p.text },
        },
        yAxis: {
          axisLine: { color: p.line },
          tickLine: { color: p.line },
          tickText: { color: p.text },
        },
        separator: { color: p.line },
        crosshair: {
          horizontal: { line: { color: p.cross }, text: { backgroundColor: p.crossBg, color: '#ffffff' } },
          vertical: { line: { color: p.cross }, text: { backgroundColor: p.crossBg, color: '#ffffff' } },
        },
      }
    }

    /* --------------------------------------------------------- 错误边界 */

    /**
     * 看板错误边界（包内兜底）。
     *
     * 为什么必须在**包内**做：仪表台只用一个 `try/catch` 包 `require.async`（加载失败），
     * 没有 render/effect 级边界；而槽位 `conversation.view` 里任何**没被边界接住**的异常都会
     * 让宿主把整个槽位卸载 —— 老板看到的就是「闪一下整块白屏，dsh 本身没崩」。
     * 本组件保证：看板自身炸了只在分区内显示「错误摘要 + 重试」，页面其余部分照常可用。
     */
    class ChartBoardErrorBoundary extends React.Component {
      constructor(props) {
        super(props)
        this.state = { error: null, seq: 0 }
        this.retry = this.retry.bind(this)
      }

      static getDerivedStateFromError(error) {
        return { error: error instanceof Error ? error : new Error(String(error)) }
      }

      componentDidCatch(error, info) {
        // 只记不抛：边界自己在 catch 里再抛，整个槽位一样会塌。
        try {
          console.warn('[chart-board] 看板渲染崩了（已由包内边界拦住，宿主其余部分不受影响）', error, info && info.componentStack)
        } catch { /* 忽略 */ }
      }

      retry() {
        this.setState((prev) => ({ error: null, seq: prev.seq + 1 }))
      }

      render() {
        if (this.state.error !== null) {
          const message = String((this.state.error && this.state.error.message) || this.state.error)
          return h('div', { className: 'cb-boundary', 'data-board': 'chart-board-boundary' }, [
            h('div', { key: 'card', className: 'cb-banner err' }, [
              h('div', { key: 't' }, h('b', null, 'K 线看板渲染异常（其它页面不受影响）')),
              h('div', { key: 'm', className: 'cb-num', style: { wordBreak: 'break-all' } }, message),
              h('div', { key: 'a', style: { marginTop: '6px' } },
                h('button', { type: 'button', className: 'cb-btn', onClick: this.retry }, '重试（重建看板）')),
              h('details', { key: 'd', className: 'cb-details' }, [
                h('summary', { key: 's' }, '堆栈'),
                h('pre', { key: 'p' }, String((this.state.error && this.state.error.stack) || '').slice(0, 4000)),
              ]),
            ]),
          ])
        }
        return h('div', { className: 'cb-boundary', 'data-board': 'chart-board-boundary' },
          h(ChartBoardPanel, { key: this.state.seq }))
      }
    }

    /* --------------------------------------------------------- 主组件 */

    function ChartBoardPanel() {
      ensureStyles()

      /**
       * 测试缝（唯一一处，正常路径永不触发）：页面上显式设置
       * `window.__CHART_BOARD_FAULT__ === 'render'` 时让面板 render 抛错，
       * 用来在**真实仪表台**里验证包内错误边界确实能兜住（负例：图表崩了但页面不白）。
       */
      if (typeof window !== 'undefined' && window.__CHART_BOARD_FAULT__ === 'render') {
        throw new Error('fault-injection: 面板 render 故意抛错（验证错误边界）')
      }

      const hostRef = useRef(null)
      /** 图表独占节点：React 只渲染这一个**空** div（从不在里面放子节点），KLineChart 往这里挂画布。 */
      const canvasRef = useRef(null)
      const chartRef = useRef(null)
      const kcRef = useRef(null)
      /** 首屏预取（避免"取一次算精度 + 再取一次画图"的重复 CLI）。 */
      const prefetchRef = useRef(null)
      /** dataLoader 读它拿当前参数（回调里不能闭包旧 state）。 */
      const wantRef = useRef({ symbol: 'BTCUSDT', freq: '1h', limit: DEFAULT_LIMIT })

      const [symbol, setSymbol] = useState('BTCUSDT')
      const [symbolDraft, setSymbolDraft] = useState('BTCUSDT')
      const [freq, setFreq] = useState('1h')
      const [limit, setLimit] = useState(DEFAULT_LIMIT)
      const [indSet, setIndSet] = useState(DEFAULT_INDICATORS)
      const [reloadSeq, setReloadSeq] = useState(0)

      const [freqs, setFreqs] = useState(FALLBACK_FREQS)
      const [markets, setMarkets] = useState([])
      const [symbolList, setSymbolList] = useState([])
      const [catalogInfo, setCatalogInfo] = useState(null)

      const [phase, setPhase] = useState('boot') // boot | wait-size | loading | ready | error
      const [error, setError] = useState(null)
      const [meta, setMeta] = useState(null)
      const [themeKey, setThemeKey] = useState(0)
      /** 0→有尺寸 时 +1：容器从隐藏/0 尺寸恢复后要重新 init（init 只在有面积时做）。 */
      const [sizeSeq, setSizeSeq] = useState(0)

      /* ---- 启动：市场矩阵 + 标的清单（任何一项失败都不阻塞看图） ---- */
      useEffect(() => {
        let alive = true
        void (async () => {
          try {
            const data = await apiGet('markets')
            if (!alive) return
            if (Array.isArray(data.freqs) && data.freqs.length > 0) setFreqs(data.freqs)
            if (Array.isArray(data.markets)) setMarkets(data.markets)
          } catch (e) {
            if (alive) setMarkets([])
          }
          try {
            const data = await apiGet('symbols', { market: 'crypto', limit: 1000 })
            if (!alive) return
            setSymbolList(Array.isArray(data.symbols) ? data.symbols : [])
            setCatalogInfo({ total: data.total, lastDay: data.lastDay, generatedAt: data.generatedAt, source: data.source, note: data.note })
          } catch (e) {
            if (alive) setCatalogInfo({ error: String((e && e.message) || e) })
          }
        })()
        return () => { alive = false }
      }, [])

      /* ---- 主题跟随：DSH 切深/浅色时重建（读 color 亮度） ---- */
      useEffect(() => {
        const el = hostRef.current
        if (el === undefined || el === null) return undefined
        let last = null
        try {
          last = readPalette(el) === DARK ? 'dark' : 'light'
        } catch {
          last = null
        }
        const obs = typeof MutationObserver === 'function' && document.documentElement !== null
          ? new MutationObserver(() => {
            const now = readPalette(hostRef.current) === DARK ? 'dark' : 'light'
            if (now !== last) {
              last = now
              setThemeKey((n) => n + 1)
            }
          })
          : null
        if (obs !== null) obs.observe(document.documentElement, { attributes: true, attributeFilter: ['class', 'data-theme', 'style'] })
        return () => { if (obs !== null) obs.disconnect() }
      }, [])

      /* ---- 明细数据加载：预取 → 建图（symbol/freq/limit/indicator/主题 变了就重建） ---- */
      const indicatorKey = useMemo(() => indSet.slice().sort().join(','), [indSet])

      useEffect(() => {
        let alive = true
        const el = hostRef.current
        /** 🔴 图表独占节点：React 只在里面渲染**一个空 div**，所有 DOM 增删都由本组件负责。 */
        const node = canvasRef.current
        if (el === undefined || el === null || node === null || node === undefined) return undefined

        const teardown = () => {
          const kc = kcRef.current
          if (kc !== null && typeof kc.dispose === 'function') {
            try { kc.dispose(node) } catch { /* 已销毁 */ }
          }
          chartRef.current = null
          // 只清图表自己的节点；**绝不** innerHTML='' 宿主（React）管辖的容器（根因，见 clearOwned 注释）。
          clearOwned(node)
        }

        // 0 尺寸（分区刚切回 / 面板被折叠 / 显示为 0 高）：不建图，等 ResizeObserver 报尺寸后再重建。
        if (!hasLayout(node)) {
          setPhase('wait-size')
          return () => { teardown() }
        }

        void (async () => {
          setPhase('loading')
          setError(null)
          wantRef.current = { symbol, freq, limit }

          let payload = null
          try {
            payload = await apiGet('kline', { market: 'crypto', symbol, freq, limit })
          } catch (e) {
            if (!alive) return
            setPhase('error')
            setError({ message: String((e && e.message) || e), code: e && e.code, detail: e && e.detail })
            return
          }
          if (!alive) return

          const data = payload
          const bars = toKLineBars(data.bars)
          prefetchRef.current = {
            key: symbol + '|' + freq + '|' + limit,
            bars,
            more: (data.meta && data.meta.more) || { forward: false, backward: false },
          }
          // 宿主把数据源名放在信封顶层 data.source，meta 里没有 ⇒ 合并一份，免得界面渲染出 "undefined"。
          setMeta(data.meta
            ? { ...data.meta, source: data.meta.source || data.source || null }
            : null)

          let kc = null
          try {
            kc = await loadVendor()
          } catch (e) {
            if (!alive) return
            setPhase('error')
            setError({ message: String((e && e.message) || e), code: 'vendor_load_failed' })
            return
          }
          if (!alive) return
          // 取数期间分区可能已被切走/折叠：此时不许 init（0 尺寸建图必炸）。
          if (!hasLayout(node)) {
            setPhase('wait-size')
            return
          }

          teardown()
          kcRef.current = kc

          let chart = null
          try {
            chart = kc.init(node, { locale: 'zh-CN', timezone: 'UTC', styles: buildStyles(el) })
          } catch (styleError) {
            // 样式键在版本间有漂移 ⇒ 退到库默认样式，绝不因为配色把看板整块打死。
            try {
              chart = kc.init(node, { locale: 'zh-CN', timezone: 'UTC' })
            } catch (initError) {
              chart = null
              if (alive) {
                setPhase('error')
                setError({ message: 'klinecharts.init() 失败：' + String((initError && initError.message) || initError), code: 'init_failed' })
              }
              return
            }
          }
          if (chart === null || chart === undefined) {
            setPhase('error')
            setError({ message: 'klinecharts.init() 返回空', code: 'init_failed' })
            return
          }
          chartRef.current = chart

          const freqMeta = freqs.find((f) => f.id === freq) || FALLBACK_FREQS.find((f) => f.id === freq) || FALLBACK_FREQS[4]

          chart.setDataLoader({
            getBars: async ({ type, timestamp, callback }) => {
              const want = wantRef.current
              const key = want.symbol + '|' + want.freq + '|' + want.limit
              /**
               * 🔴 dispose 之后的异步回调防线：库可能已经销毁（切周期/切分区/卸载），
               * 这时 callback 打进去要么抛、要么把数据塞进死对象 —— 先看 alive，再兜住 callback。
               */
              const reply = (list, more) => {
                try { callback(list, more) } catch { /* 图已销毁，丢弃这次翻页 */ }
              }
              const dead = () => !alive
              try {
                if (type === 'init') {
                  const pre = prefetchRef.current
                  if (pre !== null && pre.key === key) {
                    prefetchRef.current = null
                    reply(pre.bars, pre.more || false)
                    if (alive) setPhase((prev) => (prev === 'error' ? prev : 'ready'))
                    return
                  }
                  const d = await apiGet('kline', { market: 'crypto', symbol: want.symbol, freq: want.freq, limit: want.limit })
                  if (dead()) { reply([], false); return }
                  setMeta(d.meta ? { ...d.meta, source: d.meta.source || d.source || null } : null)
                  reply(toKLineBars(d.bars), (d.meta && d.meta.more) || false)
                  setPhase((prev) => (prev === 'error' ? prev : 'ready'))
                  return
                }
                if (type === 'forward' && Number.isFinite(timestamp)) {
                  const d = await apiGet('kline', {
                    market: 'crypto', symbol: want.symbol, freq: want.freq, limit: want.limit,
                    end: fmtUtcParam(timestamp),
                  })
                  if (dead()) { reply([], false); return }
                  reply(toKLineBars(d.bars), (d.meta && d.meta.more) || false)
                  return
                }
                // backward（向新方向）：首屏已取到最新，不再追；空数组 + more=false 收口。
                reply([], false)
              } catch (e) {
                // 翻页失败只降级到「不再翻页」+ 横幅，不冒泡（冒泡会把整个槽位带走）。
                if (alive) {
                  setError({ message: '翻页取数失败：' + String((e && e.message) || e), code: e && e.code, detail: e && e.detail })
                  setPhase('error')
                }
                reply([], false)
              }
            },
          })

          const precision = Number.isFinite(Number(data.meta && data.meta.precision)) ? Number(data.meta.precision) : 2
          chart.setSymbol({ ticker: symbol, pricePrecision: precision, volumePrecision: 2 })
          chart.setPeriod(freqMeta.kc)

          for (const id of indSet) {
            const def = INDICATORS.find((row) => row.id === id)
            try {
              if (def !== undefined && def.kind === 'overlay') {
                chart.createIndicator({ name: id, paneId: 'candle_pane' }, true)
              } else {
                chart.createIndicator(id)
              }
            } catch (e) {
              // 单个指标失败不影响 K 线主体；错误留在横幅里可见。
              setError({ message: `指标 ${id} 创建失败：` + String((e && e.message) || e), code: 'indicator_failed' })
            }
          }

          if (bars.length === 0) setPhase('ready')
          else setPhase((prev) => (prev === 'loading' ? prev : 'ready'))
        })().catch((e) => {
          // 兜底：异步链上任何没预料到的异常都收敛成「可见错误状态」，绝不变成 unhandled rejection。
          if (!alive) return
          setPhase('error')
          setError({ message: '看板初始化异常：' + String((e && e.message) || e), code: (e && e.code) || 'boot_failed', detail: e && e.detail })
        })

        return () => {
          alive = false
          teardown()
        }
      }, [symbol, freq, limit, indicatorKey, reloadSeq, themeKey, freqs, sizeSeq])

      /* ---- 容器尺寸变化 → 让 KLineChart 重算；0→有尺寸时触发重建 ---- */
      useEffect(() => {
        const el = hostRef.current
        if (el === undefined || el === null || typeof ResizeObserver !== 'function') return undefined
        let raf = 0
        let had = hasLayout(el)
        const resizeNow = () => {
          const chart = chartRef.current
          if (chart !== null && typeof chart.resize === 'function') {
            // 隐藏（切 tab / 最小化）或 0 尺寸时 resize 没意义，还会踩库内的 0 除。
            if (document.visibilityState === 'hidden' || !hasLayout(el)) return
            try { chart.resize() } catch { /* 忽略 */ }
          }
        }
        const obs = new ResizeObserver(() => {
          const now = hasLayout(el)
          if (now !== had) {
            had = now
            if (now) setSizeSeq((n) => n + 1) // 0/隐藏 → 有面积：重建（此前根本没建过图）
            return
          }
          if (!now) return
          if (raf !== 0) return
          raf = requestAnimationFrame(() => {
            raf = 0
            resizeNow()
          })
        })
        obs.observe(el)
        const onVisible = () => { if (document.visibilityState === 'visible') resizeNow() }
        document.addEventListener('visibilitychange', onVisible)
        return () => {
          if (raf !== 0) cancelAnimationFrame(raf)
          obs.disconnect()
          document.removeEventListener('visibilitychange', onVisible)
        }
      }, [])

      /* ---- 交互 ---- */
      const applySymbol = useCallback((raw) => {
        const next = String(raw || '').trim().toUpperCase()
        if (!/^[A-Z0-9]{2,24}$/.test(next)) {
          setError({ message: `标的要形如 BTCUSDT（2~24 位大写字母数字），收到 "${raw}"`, code: 'bad_symbol' })
          return
        }
        setSymbolDraft(next)
        setSymbol(next)
      }, [])

      const toggleIndicator = useCallback((id) => {
        setIndSet((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : prev.concat([id])))
      }, [])

      const freqLabel = (freqs.find((f) => f.id === freq) || {}).label || freq
      const indKeyOwned = useMemo(() => new Set(indSet), [indSet])
      const disabledMarkets = markets.filter((m) => m.enabled === false)

      const infoLeft = h('span', null, [
        h('b', { key: 'sym' }, symbol),
        ' · ',
        h('span', { key: 'freq' }, freqLabel),
        ' · ',
        meta === null ? h('span', { key: 'n' }, '— 根') : h('span', { key: 'n', className: 'cb-num' }, meta.count + ' 根'),
        meta === null || meta.lastIso === null ? null : h('span', { key: 'span' }, [
          ' · UTC ',
          h('span', { key: 'r', className: 'cb-num' }, String(meta.firstIso || '—') + ' → ' + String(meta.lastIso || '—')),
        ]),
      ])

      const infoRight = meta === null ? null : h('span', null, [
        meta.cached === true
          ? h('span', { key: 'c', className: 'cb-banner ok', style: { padding: '1px 6px', border: '0' } }, '缓存命中 ' + Math.round((meta.cachedAgeMs || 0)) + ' ms')
          : h('span', { key: 'c', className: 'cb-num' }, '首屏 ' + Math.round((meta.totalMs || 0)) + ' ms（CLI ' + Math.round(meta.cliMs || 0) + ' ms）'),
        h('span', { key: 's' }, ' · ' + String(meta.source || '—') + ' · 窗口 ' + Math.round((meta.rowsRead || 0)) + ' 行取尾 ' + meta.count),
      ])

      const banners = []
      if (disabledMarkets.length > 0) {
        banners.push(h('div', { key: 'mk', className: 'cb-banner warn' },
          '本版只接通加密：' + disabledMarkets.map((m) => m.label + '（' + (m.reason || '') + '）').join('；')))
      }
      if (meta !== null && meta.count === 0) {
        banners.push(h('div', { key: 'empty', className: 'cb-banner warn' }, String(meta.emptyReason || '窗口内没有 K 线')))
      }
      if (error !== null) {
        banners.push(h('div', { key: 'err', className: 'cb-banner err' }, [
          h('div', { key: 'm' }, [
            h('b', { key: 'c' }, String(error.code || 'error') + '：'),
            String(error.message || ''),
          ]),
          error.detail === null || error.detail === undefined ? null : h('details', { key: 'd', className: 'cb-details' }, [
            h('summary', { key: 's' }, '详细信息'),
            h('pre', { key: 'p' }, JSON.stringify(error.detail, null, 2).slice(0, 4000)),
          ]),
        ]))
      }

      /* ---- 图区上的可见状态层（绝对定位覆盖在画布上；与画布是**兄弟**，不是父子） ---- */
      const retryNow = () => {
        setError(null)
        setPhase('loading')
        setReloadSeq((n) => n + 1)
      }
      let statusNode = null
      if (phase === 'error') {
        statusNode = h('div', { className: 'cb-status err' }, [
          h('div', { key: 't', className: 'cb-status-title' }, '看板出错了（页面其余部分不受影响）'),
          h('div', { key: 'm', className: 'cb-num', style: { maxWidth: '720px', wordBreak: 'break-all' } },
            String((error && error.code) || 'error') + '：' + String((error && error.message) || '未知错误')),
          h('div', { key: 'a', className: 'cb-status-actions' },
            h('button', { type: 'button', className: 'cb-btn', onClick: retryNow }, '重试')),
        ])
      } else if (phase === 'wait-size') {
        statusNode = h('div', { className: 'cb-status' }, '容器尺寸为 0（分区刚切回 / 面板被折叠），等布局恢复后自动重画')
      } else if (phase === 'boot' || phase === 'loading') {
        statusNode = h('div', { className: 'cb-status' }, '取数 / 渲染中…（首个周期要起 md_tools，约 1 秒）')
      } else if (phase === 'ready' && meta !== null && meta.count === 0) {
        statusNode = h('div', { className: 'cb-status warn' }, '窗口内没有 K 线：' + String(meta.emptyReason || '换周期或缩短窗口试试'))
      }

      return h('div', { className: 'cb-root', 'data-board': 'chart-board' }, [
        h('div', { className: 'cb-bar', key: 'bar' }, [
          h('div', { className: 'cb-group', key: 'mk' }, [
            h('span', { key: 'l', className: 'cb-label' }, '市场'),
            h('select', {
              key: 's',
              className: 'cb-select',
              value: 'crypto',
              onChange: () => { /* 只有加密接通；A股/期货在下方横幅说明理由 */ },
            }, [
              h('option', { key: 'crypto', value: 'crypto' }, '加密（USDT 永续）'),
              ...markets.filter((m) => m.enabled === false).map((m) =>
                h('option', { key: m.id, value: m.id, disabled: true }, m.label + '（未接通）')),
            ]),
          ]),
          h('div', { className: 'cb-group', key: 'sym' }, [
            h('span', { key: 'l', className: 'cb-label' }, '标的'),
            h('input', {
              key: 'i',
              className: 'cb-input',
              list: 'cb-symbol-options',
              value: symbolDraft,
              spellCheck: false,
              onChange: (event) => setSymbolDraft(event.target.value.toUpperCase()),
              onKeyDown: (event) => { if (event.key === 'Enter') applySymbol(symbolDraft) },
              title: '可直接手输任意 <SYMBOL>USDT',
            }),
            h('datalist', { key: 'dl', id: 'cb-symbol-options' },
              symbolList.map((s) => h('option', { key: s, value: s }))),
            h('button', { key: 'go', type: 'button', className: 'cb-btn', onClick: () => applySymbol(symbolDraft) }, '载入'),
          ]),
          h('div', { className: 'cb-group', key: 'quick' }, QUICK_SYMBOLS.map((s) =>
            h('button', {
              key: s,
              type: 'button',
              className: 'cb-btn',
              'aria-pressed': symbol === s ? 'true' : 'false',
              onClick: () => applySymbol(s),
            }, s.replace('USDT', '')))),
          h('div', { className: 'cb-group', key: 'freq' }, [
            h('span', { key: 'l', className: 'cb-label' }, '周期'),
            ...freqs.map((f) => h('button', {
              key: f.id,
              type: 'button',
              className: 'cb-btn',
              'aria-pressed': freq === f.id ? 'true' : 'false',
              onClick: () => setFreq(f.id),
            }, f.label)),
          ]),
          h('div', { className: 'cb-group', key: 'ind' }, [
            h('span', { key: 'l', className: 'cb-label' }, '指标'),
            ...INDICATORS.map((row) => h('button', {
              key: row.id,
              type: 'button',
              className: 'cb-btn',
              'aria-pressed': indKeyOwned.has(row.id) ? 'true' : 'false',
              title: row.kind === 'overlay' ? '叠加在主图' : '独立副图',
              onClick: () => toggleIndicator(row.id),
            }, row.label)),
          ]),
          h('div', { className: 'cb-group', key: 'op' }, [
            h('button', {
              key: 'r',
              type: 'button',
              className: 'cb-btn',
              onClick: () => setReloadSeq((n) => n + 1),
            }, '刷新'),
            h('select', {
              key: 'lim',
              className: 'cb-select',
              value: String(limit),
              onChange: (event) => setLimit(Number(event.target.value)),
              title: '首屏根数（越大首屏越慢）',
            }, [200, 300, 500, 800, 1000, 1500].map((n) => h('option', { key: n, value: String(n) }, n + ' 根'))),
          ]),
        ]),
        ...banners,
        h('div', { className: 'cb-info', key: 'info' }, [h('span', { key: 'l' }, infoLeft), h('span', { key: 'r' }, infoRight)]),
        /**
         * 🔴 结构契约（根因修复的核心）：`.cb-chart` 的子节点**全部**由 React 管；
         * 其中 `.cb-canvas` 是**永远没有 React 子节点**的空 div，KLineChart 独占它。
         * 绝不能让 React 的节点和画布铺在同一层 —— 一旦 `innerHTML=''` 清掉 React 记着的
         * `.cb-loading`，下一次 commit 的 removeChild 就抛 NotFoundError，整个槽位塌成白屏。
         */
        h('div', { className: 'cb-chart', key: 'chart', ref: hostRef }, [
          h('div', { className: 'cb-canvas', key: 'canvas', ref: canvasRef }),
          statusNode === null ? null : h('div', { key: 'status', style: { display: 'contents' } }, statusNode),
        ]),
        catalogInfo === null ? null : h('div', { className: 'cb-info', key: 'cat' },
          h('span', null, catalogInfo.error !== undefined
            ? '标的清单不可用：' + String(catalogInfo.error) + '（可直接手输标的）'
            : `标的清单 ${String(catalogInfo.total)} 个 · 数据日 ${String(catalogInfo.lastDay)} · 生成于 ${String(catalogInfo.generatedAt)} · ${String(catalogInfo.note || '')}`)),
      ])
    }

    return {
      // 对外只暴露带错误边界的组件：宿主 `h(mod.ChartBoardPanel)` 拿到的就是「炸了也不白屏」的那个。
      ChartBoardPanel: ChartBoardErrorBoundary,
      ChartBoardInner: ChartBoardPanel,
      ChartBoardErrorBoundary,
      version: '1.1.0',
      vendor: 'klinecharts@10.1.0 (Apache-2.0)',
      loadVendor,
      // 本包是「模块 + 空插件」形态：client 半需要进入 boot graph 才能被
      // require.async('@local/dsh-chart-board-ui') 懒加载，但 Cordis 会把每个
      // dsh.client 条目当作插件初始化，因此必须导出 apply（空实现即可）。
      apply() {},
    }
  },
})
