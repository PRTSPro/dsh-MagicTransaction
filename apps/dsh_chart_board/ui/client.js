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
 * —— 不进首屏包，不装 npm、不跑构建（vendor chunk）。
 *
 * 指标库：源码在 `indicators/<market>/<family>/`（一族一个目录，含变体/迭代体 + README），
 * 由 `tools/build-indicator-chunk.mjs` 编译成 `ui/client.indicators.js`（同样走
 * `require.async` 懒加载）。加/改指标后必须重建 chunk；Host 的
 * `/chart-board/api/indicators` 会用同一套 hash 算法实时校验，不一致时页面顶部亮红条。
 *
 * 数据：只认 Host 半 `/chart-board/api/*`（kline / indicators / runs / trades）。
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
    const LIBRARY_CHUNK = './client.indicators.js'
    const STYLE_ID = 'chart-board-ui-css'
    const DEFAULT_LIMIT = 500
    const MAX_LIMIT = 1500
    const SAVE_KEY = 'cb.indicators.v1'
    /** 纯界面偏好（工具栏收起 / 黄框隐藏），与指标实例分开存，互不影响。 */
    const UI_KEY = 'cb.ui.v1'

    function loadUiPrefs() {
      try {
        const raw = localStorage.getItem(UI_KEY)
        if (raw === null || raw === '') return { barCollapsed: false, hideMarketNotice: false }
        const p = JSON.parse(raw)
        return {
          barCollapsed: p !== null && p.barCollapsed === true,
          hideMarketNotice: p !== null && p.hideMarketNotice === true,
        }
      } catch {
        return { barCollapsed: false, hideMarketNotice: false }
      }
    }

    function saveUiPrefs(prefs) {
      try { localStorage.setItem(UI_KEY, JSON.stringify({ v: 1, barCollapsed: prefs.barCollapsed === true, hideMarketNotice: prefs.hideMarketNotice === true })) } catch { /* 存不了不影响看图 */ }
    }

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

    /**
     * 首屏默认实例（只给 id，参数用指标库里的 default；库没载入前也能先把图画出来）。
     * 顺序 = 副图从上到下的顺序。
     */
    const DEFAULT_SEEDS = [
      { id: 'vol' },
      { id: 'macd' },
      { id: 'kdj' },
    ]

    /** 副图上限：再多主图就没法看了（视口高约 490px 时 6 个副图已到 52px 下限）。 */
    const MAX_PANES = 6

    /** 快捷标的（其余从 /symbols 的 datalist 里选，或直接手输）。 */
    const QUICK_SYMBOLS = ['BTCUSDT', 'ETHUSDT', 'SOLUSDT', 'BNBUSDT', 'XRPUSDT', 'DOGEUSDT']

    const TRADE_IND_NAME = 'CB_TRADES'
    const HLINE_NAME = 'cbHLine'

    /* ------------------------------------------------------------ 演练（回放） */
    const REPLAY_IND_NAME = 'CB_REPLAY'
    /** 演练固定口径（老板 m03284 指定）：100 USDT 起步、每笔 10% 保证金、10 倍杠杆。 */
    const REPLAY_START_EQUITY = 100
    const REPLAY_MARGIN = 10
    const REPLAY_LEVERAGE = 10
    /** 手续费 0.05%/边（需求里没写；按主流永续 taker 计，弹窗里明示）。 */
    const REPLAY_FEE_RATE = 0.0005
    const REPLAY_DATE_RE = /^(\d{4})-(\d{2})-(\d{2})$/
    const REPLAY_KEY = 'cb.replay.v1'

    /** 读回上次未完成的演练（刷新/关页后可继续）。坏数据一律当没有。 */
    function loadReplayState() {
      try {
        const raw = window.localStorage.getItem(REPLAY_KEY)
        if (raw === null || raw === '') return null
        const o = JSON.parse(raw)
        if (o === null || typeof o !== 'object') return null
        if (o.active !== true || o.status !== 'running') return null
        if (!Array.isArray(o.bars) || o.bars.length < 3) return null
        if (!Number.isInteger(o.idx) || o.idx < 0 || o.idx >= o.bars.length) return null
        if (typeof o.symbol !== 'string' || typeof o.freq !== 'string') return null
        if (!Number.isFinite(o.freqMs) || o.freqMs <= 0) return null
        if (!Number.isFinite(o.cash) || !Number.isFinite(o.equity)) return null
        if (!Array.isArray(o.trades) || !Array.isArray(o.marks)) return null
        return o
      } catch { return null }
    }

    /** 演练的 B/S 标记缓存（指标 calc 读它；每次成交后整体替换）。 */
    let replayMarksCache = []
    function setReplayMarksCache(marks) {
      replayMarksCache = Array.isArray(marks) ? marks.slice() : []
    }

    /** 逐仓强平价：10x ⇒ 价格反向 10% 打光保证金（不含手续费）。 */
    function replayLiqPrice(side, entry, leverage) {
      const k = 1 / Math.max(1, Number(leverage) || 1)
      return side === 'long' ? entry * (1 - k) : entry * (1 + k)
    }

    function replayDateMs(text) {
      const m = REPLAY_DATE_RE.exec(String(text || '').trim())
      if (m === null) return NaN
      return Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]))
    }

    /* -------------------------------------------------------------- CSS */

    const CSS = [
      '.cb-root{flex:1;min-height:0;display:flex;flex-direction:column;overflow:hidden;gap:8px;position:relative}',
      '.cb-bar{display:flex;flex-wrap:wrap;align-items:center;gap:6px 10px;flex:0 0 auto}',
      '.cb-bar.collapsed .cb-group{display:none}',
      '.cb-bar-toggle{flex:0 0 auto}',
      '.cb-bar-summary{font-size:12px;color:var(--dsw-alias-label-secondary,#6b7280);font-variant-numeric:tabular-nums}',
      '.cb-group{display:flex;align-items:center;gap:4px}',
      '.cb-label{font-size:11.5px;color:var(--dsw-alias-label-caption,#8b949e)}',
      '.cb-select,.cb-input{border:1px solid var(--dsw-alias-border-l2,rgba(127,127,127,.3));background:transparent;',
      'color:inherit;border-radius:6px;padding:3px 6px;font-size:12px;line-height:1.5;max-width:200px}',
      '.cb-input{width:132px;text-transform:uppercase}',
      '.cb-input.num{width:70px;text-transform:none}',
      '.cb-btn{border:1px solid var(--dsw-alias-border-l2,rgba(127,127,127,.3));background:transparent;color:inherit;',
      'border-radius:6px;padding:3px 9px;font-size:12px;cursor:pointer;line-height:1.5}',
      '.cb-btn:hover{background:var(--dsw-alias-interactive-bg-hover,rgba(127,127,127,.12))}',
      '.cb-btn[aria-pressed="true"]{border-color:var(--dsw-alias-brand-primary,#3b82f6);color:var(--dsw-alias-brand-primary,#3b82f6)}',
      '.cb-btn:disabled{opacity:.45;cursor:not-allowed}',
      '.cb-btn.sm{padding:1px 6px;font-size:11px}',
      '.cb-info{flex:0 0 auto;font-size:11.5px;color:var(--dsw-alias-label-secondary,#6b7280);',
      'display:flex;flex-wrap:wrap;gap:4px 12px;align-items:baseline}',
      '.cb-info b{font-weight:600;color:var(--dsw-alias-label-primary,#1f2328);font-variant-numeric:tabular-nums}',
      '.cb-num{font-variant-numeric:tabular-nums}',
      '.cb-chart{flex:1 1 auto;min-height:420px;position:relative;border-radius:8px;overflow:hidden;',
      'border:1px solid var(--dsw-alias-border-l2,rgba(127,127,127,.22))}',
      '.cb-banner{flex:0 0 auto;border-radius:8px;padding:6px 10px;font-size:12px;line-height:1.6}',
      '.cb-banner.row{display:flex;align-items:flex-start;gap:8px}',
      '.cb-banner.row .cb-banner-text{flex:1 1 auto;min-width:0}',
      '.cb-banner.warn{background:rgba(234,179,8,.12);border:1px solid rgba(234,179,8,.32);color:#8a6d1f}',
      '.cb-banner.err{background:rgba(239,68,68,.10);border:1px solid rgba(239,68,68,.32);color:#c0392b}',
      '.cb-banner.ok{background:rgba(16,185,129,.10);border:1px solid rgba(16,185,129,.3);color:#0a7f43}',
      '.cb-banner code{background:rgba(127,127,127,.14);padding:1px 5px;border-radius:4px}',
      '.cb-canvas{position:absolute;inset:0 0 0 54px;overflow:hidden}',
      '.cb-stats{position:absolute;right:64px;top:2px;z-index:3;display:flex;gap:12px;align-items:center;pointer-events:none;',
      'white-space:nowrap;font:11.5px/1.4 "Segoe UI","Microsoft YaHei",sans-serif;color:var(--cb-chip-fg,#6b7280);',
      'background:var(--cb-chip-bg,rgba(255,255,255,.82));border:1px solid rgba(127,127,127,.28);border-radius:6px;padding:2px 8px;}',
      '.cb-stats b{font-weight:600}',
      '.cb-stats .up{color:#26a69a}',
      '.cb-stats .down{color:#ef5350}',
      '.cb-gears{position:absolute;inset:0;pointer-events:none;z-index:4}',
      '.cb-gear{position:absolute;left:3px;width:46px;height:20px;line-height:18px;padding:0;border-radius:5px;',
      'border:1px solid rgba(127,127,127,.45);background:rgba(10,12,16,.55);color:inherit;font-size:12px;',
      'cursor:pointer;pointer-events:auto;opacity:.95;text-align:center;box-shadow:0 1px 4px rgba(0,0,0,.35)}',
      '.cb-gear:hover{opacity:1;background:rgba(59,130,246,.28);border-color:rgba(59,130,246,.7)}',
      '.cb-pane-rail{display:flex;flex-wrap:wrap;gap:6px;align-items:center;flex:0 0 auto;font-size:11.5px}',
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
      '.cb-drawer{position:absolute;top:10px;right:10px;bottom:10px;width:350px;max-width:92%;z-index:30;display:flex;flex-direction:column;',
      'border-radius:10px;border:1px solid rgba(127,127,127,.35);box-shadow:0 10px 36px rgba(0,0,0,.35);overflow:hidden}',
      '.cb-drawer-head{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:8px 10px;',
      'border-bottom:1px solid rgba(127,127,127,.25);font-size:12.5px;font-weight:600;flex:0 0 auto}',
      '.cb-drawer-body{flex:1 1 auto;overflow:auto;padding:8px 10px;display:flex;flex-direction:column;gap:10px;font-size:12px}',
      '.cb-field{display:flex;flex-direction:column;gap:3px}',
      '.cb-field-label{font-size:11.5px;opacity:.8;display:flex;justify-content:space-between;gap:8px}',
      '.cb-hint{font-size:11px;opacity:.65;line-height:1.5}',
      '.cb-sect{border-top:1px dashed rgba(127,127,127,.3);padding-top:8px;display:flex;flex-direction:column;gap:6px}',
      '.cb-sect-title{font-size:11.5px;font-weight:600;opacity:.85;display:flex;align-items:center;justify-content:space-between}',
      '.cb-line-row{display:flex;align-items:center;gap:5px}',
      '.cb-line-row .cb-input.num{width:76px}',
      '.cb-line-row .cb-input{width:100%;text-transform:none}',
      '.cb-mask{position:absolute;inset:0;z-index:40;background:rgba(0,0,0,.58);display:flex;align-items:center;justify-content:center;padding:20px;backdrop-filter:blur(2px)}',
      '.cb-modal{width:min(860px,100%);max-height:88%;display:flex;flex-direction:column;border-radius:12px;overflow:hidden;',
      'border:1px solid rgba(127,127,127,.42);box-shadow:0 24px 80px rgba(0,0,0,.62),0 0 0 1px rgba(255,255,255,.03) inset}',
      '.cb-modal-head{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:12px 14px;',
      'border-bottom:1px solid rgba(127,127,127,.28);font-size:13.5px;font-weight:600;flex:0 0 auto}',
      '.cb-modal-body{flex:1 1 auto;overflow:auto;padding:10px 14px 14px;display:flex;flex-direction:column;gap:10px}',
      '.cb-modal-foot{display:flex;justify-content:space-between;align-items:center;gap:8px;padding:9px 14px;',
      'border-top:1px solid rgba(127,127,127,.28);flex:0 0 auto}',
      '.cb-search{width:100%;border:1px solid rgba(127,127,127,.4);background:rgba(127,127,127,.06);color:inherit;',
      'border-radius:7px;padding:7px 10px;font-size:12px;outline:none}',
      '.cb-search:focus{border-color:rgba(59,130,246,.75)}',
      '.cb-fam{display:flex;flex-direction:column;gap:6px;margin-top:2px}',
      '.cb-fam-title{font-size:11.5px;font-weight:600;opacity:.8;letter-spacing:.02em;padding:2px 1px}',
      '.cb-card{display:flex;align-items:flex-start;gap:10px;padding:9px 10px;border-radius:9px;',
      'border:1px solid rgba(127,127,127,.24);background:rgba(127,127,127,.045)}',
      '.cb-card:hover{border-color:rgba(59,130,246,.55);background:rgba(59,130,246,.08)}',
      '.cb-card-main{flex:1 1 auto;min-width:0;display:flex;flex-direction:column;gap:3px}',
      '.cb-card-title{font-size:12.5px;display:flex;align-items:center;gap:6px;flex-wrap:wrap}',
      '.cb-card-desc{font-size:11.2px;opacity:.7;line-height:1.5}',
      '.cb-card-meta{font-size:10.8px;opacity:.6;display:flex;gap:10px;flex-wrap:wrap;font-variant-numeric:tabular-nums}',
      '.cb-card-acts{display:flex;flex-direction:column;gap:5px;align-items:stretch;flex:0 0 auto}',
      '.cb-card-acts .cb-btn{white-space:nowrap}',
      '.cb-var{display:flex;align-items:center;gap:8px;padding:5px 6px;border-radius:6px}',
      '.cb-var:hover{background:rgba(127,127,127,.08)}',
      '.cb-var-main{flex:1 1 auto;min-width:0;display:flex;flex-direction:column;gap:1px}',
      '.cb-var-name{font-size:12px;display:flex;align-items:center;gap:6px;flex-wrap:wrap}',
      '.cb-var-desc{font-size:11px;opacity:.65;line-height:1.45}',
      '.cb-tag{font-size:10px;padding:0 5px;border-radius:4px;border:1px solid rgba(127,127,127,.4);opacity:.85}',
      '.cb-tag.pane{color:#4c9aff;border-color:rgba(76,154,255,.5)}',
      '.cb-tag.overlay{color:#26a69a;border-color:rgba(38,166,154,.5)}',
      '.cb-tag.cb{color:#c084fc;border-color:rgba(192,132,252,.5)}',
      '.cb-jump{display:inline-flex;align-items:center;gap:6px;font-size:11.5px;padding:2px 8px;border-radius:999px;',
      'border:1px solid rgba(59,130,246,.5);background:rgba(59,130,246,.12);color:inherit}',
      '.cb-run{display:flex;align-items:flex-start;gap:10px;padding:9px 10px;border-radius:9px;cursor:pointer;',
      'border:1px solid rgba(127,127,127,.24);background:rgba(127,127,127,.045);flex-direction:column}',
      '.cb-run:hover{border-color:rgba(59,130,246,.55);background:rgba(59,130,246,.08)}',
      '.cb-run-top{display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:12px;width:100%}',
      '.cb-run-sub{font-size:11px;opacity:.68;display:flex;gap:10px;flex-wrap:wrap}',
      '.cb-empty{padding:14px;text-align:center;font-size:12px;opacity:.7}',
      '.cb-chip{display:inline-flex;align-items:center;gap:4px;padding:2px 8px;border-radius:999px;font-size:11px;',
      '  border:1px solid rgba(234,179,8,.45);background:rgba(234,179,8,.12);white-space:nowrap}',
      '.cb-legend{display:flex;gap:10px;flex-wrap:wrap;font-size:11px;opacity:.8}',
      /* 演练 HUD / 统计 */
      '.cb-replay-hud{display:flex;align-items:center;gap:10px;flex-wrap:wrap;justify-content:space-between;padding:6px 10px;border-radius:8px;background:var(--cb-chip-bg,rgba(17,19,24,.92));border:1px solid rgba(127,127,127,.42);font-size:12px;flex:0 0 auto}',
      '.cb-replay-info{display:flex;gap:12px;flex-wrap:wrap;align-items:center;font-variant-numeric:tabular-nums;color:var(--cb-chip-fg,#d0d6e0)}',
      '.cb-replay-info b{font-weight:600;color:inherit}',
      '.cb-replay-long{color:#26a69a}',
      '.cb-replay-short{color:#ef5350}',
      '.cb-replay-acts{display:flex;gap:6px;flex-wrap:wrap}',
      '.cb-replay-stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:8px}',
      '.cb-replay-stat{border:1px solid rgba(127,127,127,.26);background:rgba(127,127,127,.06);border-radius:9px;padding:8px 10px;display:flex;flex-direction:column;gap:2px}',
      '.cb-replay-stat .k{font-size:11px;opacity:.65}',
      '.cb-replay-stat .v{font-size:16px;font-weight:600;font-variant-numeric:tabular-nums}',
      '.cb-replay-table{width:100%;border-collapse:collapse;font-size:11.5px;font-variant-numeric:tabular-nums}',
      '.cb-replay-table th,.cb-replay-table td{border-bottom:1px solid rgba(127,127,127,.18);padding:3px 6px;text-align:right;white-space:nowrap}',
      '.cb-replay-table th:first-child,.cb-replay-table td:first-child{text-align:left}',
      '.cb-replay-table th{font-weight:600;opacity:.75}',
      '.cb-replay-wrap{max-height:260px;overflow:auto;border:1px solid rgba(127,127,127,.2);border-radius:8px}',
      '.cb-replay-rules{margin:4px 0 0;padding-left:18px;display:flex;flex-direction:column;gap:5px;font-size:11.8px;line-height:1.55;opacity:.85}',
      '.cb-replay-flat{opacity:.6}',
      '.cb-replay-stat .v.up,.cb-replay-table .up{color:#26a69a}',
      '.cb-replay-stat .v.down,.cb-replay-table .down{color:#ef5350}',
      '.cb-btn.primary{border-color:rgba(59,130,246,.7);background:rgba(59,130,246,.16)}',
      '.cb-btn.replay-long{border-color:rgba(38,166,154,.55);color:#26a69a}',
      '.cb-btn.replay-short{border-color:rgba(239,83,80,.55);color:#ef5350}',
    ].join('')

    function ensureStyles() {
      if (typeof document === 'undefined') return
      const existing = document.getElementById(STYLE_ID)
      if (existing !== null) {
        // 插件热更后同一个页面还留着旧 <style>：必须覆盖，否则新控件的定位/弹窗样式不生效。
        if (existing.textContent !== CSS) existing.textContent = CSS
        return
      }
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
    /** 解析后端回的 UTC naive 时间（`YYYY-MM-DD[ HH:MM[:SS]]`，也接受 `YYYYMMDD`）→ ms；坏值返回 NaN。 */
    const parseUtcMs = (text) => {
      if (typeof text !== 'string') return NaN
      const raw = text.trim()
      const compact = /^(\d{4})(\d{2})(\d{2})$/.exec(raw)
      if (compact !== null) return Date.UTC(Number(compact[1]), Number(compact[2]) - 1, Number(compact[3]))
      const m = /^(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2})(?::(\d{2}))?)?/.exec(raw)
      if (m === null) return NaN
      return Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]), Number(m[4] || 0), Number(m[5] || 0), Number(m[6] || 0))
    }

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

    /** 数值格式化（边界线/成交点数，保留合适小数位）。 */
    function fmtNum(value, digits = 4) {
      const n = Number(value)
      if (!Number.isFinite(n)) return '—'
      if (Math.abs(n) >= 1000) return n.toFixed(2)
      const s = n.toFixed(digits)
      return s.replace(/\.?0+$/, '')
    }

    /** 金额：固定两位小数（0 也要显示 0.00，便于对账）。 */
    function fmtMoney(value) {
      const n = Number(value)
      return Number.isFinite(n) ? n.toFixed(2) : '—'
    }

    /** UTC naive `YYYY-MM-DD[ HH:MM[:SS]]` → epoch ms（非法 NaN）。 */
    function parseUtcNaiveMs(text) {
      const m = /^(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2})(?::(\d{2}))?)?$/.exec(String(text ?? '').trim())
      if (m === null) return NaN
      return Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]), Number(m[4] ?? 0), Number(m[5] ?? 0), Number(m[6] ?? 0))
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

    /**
     * 把当前已加载的 bar 全部铺进可视区（年度视图用）。
     * KLineChart 默认只展示最近 ~100 根（`barSpace` 默认 8px）；年度 365 根若不适配，
     * 用户只能看到年末三个月 —— 那不叫「只看某年」。`barSpaceLimit` 是 [1,50]，宽度不够时
     * 按 1px 兜底（1500 根级别只能看到一部分，属接口上限内的已知取舍）。
     */
    function fitAllBars(chart) {
      if (chart === null || chart === undefined) return
      try {
        const size = typeof chart.getSize === 'function' ? chart.getSize() : null
        const list = typeof chart.getDataList === 'function' ? chart.getDataList() : null
        const count = Array.isArray(list) ? list.length : 0
        const width = size === null || size === undefined ? 0 : Number(size.width)
        if (!(width > 0) || count < 10) return
        const space = Math.max(1, Math.min(50, (width - 24) / (count + 8)))
        if (typeof chart.setBarSpace === 'function') chart.setBarSpace(space)
        if (typeof chart.scrollToDataIndex === 'function') chart.scrollToDataIndex(count - 1)
      } catch { /* 适配失败不影响看图 */ }
    }

    /* ------------------------------------------------ KLineChart 动态加载 */

    /**
     * 单根 bar 的涨跌幅 / 振幅（%）。基准优先前收，没有前收（第一根）用当根开盘。
     * 涨跌幅 = close/基准 − 1；振幅 = (high − low)/基准 —— 与常见行情软件口径一致。
     * 返回 null 表示这根 bar 还缺可用价格（不渲染，不显示 0% 假数）。
     */
    function barStatsOf(list, index) {
      if (!Array.isArray(list) || list.length === 0) return null
      const n = list.length
      const i = Number.isInteger(index) ? Math.max(0, Math.min(n - 1, index)) : n - 1
      const cur = list[i]
      if (cur === null || cur === undefined) return null
      const prev = i > 0 ? list[i - 1] : null
      let base = null
      if (prev !== null && Number.isFinite(prev.close) && prev.close !== 0) base = prev.close
      else if (Number.isFinite(cur.open) && cur.open !== 0) base = cur.open
      if (base === null) return null
      const chg = Number.isFinite(cur.close) ? (cur.close / base - 1) * 100 : null
      const amp = Number.isFinite(cur.high) && Number.isFinite(cur.low) ? ((cur.high - cur.low) / base) * 100 : null
      if (chg === null && amp === null) return null
      return { chg, amp, timestamp: cur.timestamp, index: i }
    }

    function fmtPct(v, withSign) {
      if (!Number.isFinite(v)) return '—'
      return (withSign && v > 0 ? '+' : '') + v.toFixed(2) + '%'
    }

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

    let libraryPromise = null
    /** 懒加载指标库 chunk（生成文件，含 meta + calc）。 */
    function loadLibrary() {
      if (libraryPromise !== null) return libraryPromise
      libraryPromise = Promise.resolve()
        .then(() => require.async(LIBRARY_CHUNK))
        .then((mod) => {
          if (mod === undefined || mod === null || typeof mod.meta !== 'object' || typeof mod.calc !== 'object') {
            throw new Error('指标库 chunk 没导出 {meta, calc}（先跑 tools/build-indicator-chunk.mjs）')
          }
          return mod
        })
        .catch((error) => {
          libraryPromise = null
          throw new Error('加载指标库失败：' + String((error && error.message) || error))
        })
      return libraryPromise
    }

    /* ------------------------------------------------------ 指标库适配层 */

    /** 指标库 meta（按市场/族/变体）→ 索引，供 UI 查询。markets 是对象（key=market）或数组，两种都吃。 */
    function indexLibrary(meta) {
      const variants = []
      const families = []
      const markets = meta && meta.markets !== undefined && meta.markets !== null
        ? (Array.isArray(meta.markets) ? meta.markets : Object.values(meta.markets))
        : []
      for (const mk of markets) {
        if (mk === null || typeof mk !== 'object') continue
        const list = Array.isArray(mk.families) ? mk.families : []
        for (const fam of list) {
          families.push({ market: mk.market, ...fam })
          const vs = Array.isArray(fam.variants) ? fam.variants : []
          for (const v of vs) {
            variants.push({ ...v, market: mk.market, family: fam.id, familyLabel: fam.label })
          }
        }
      }
      const byId = new Map(variants.map((v) => [v.id, v]))
      return { variants, families, byId, markets }
    }

    const cbRegName = (variant) => 'CB_' + String(variant.id).toUpperCase()

    /** KLineChart 里这个变体注册/内置的名字。 */
    const kcNameOf = (variant) => (variant.engine === 'cb' ? cbRegName(variant) : String(variant.kcName || variant.id).toUpperCase())

    /** 变体的参数默认值（实例没覆盖时用它）。 */
    function defaultParams(variant) {
      const out = {}
      for (const p of variant.params || []) out[p.key] = p.default
      return out
    }

    function resolvedParams(variant, inst) {
      const out = {}
      for (const p of variant.params || []) {
        const raw = inst && inst.params ? inst.params[p.key] : undefined
        const n = Number(raw)
        out[p.key] = Number.isFinite(n) ? n : p.default
      }
      return out
    }

    function buildCalcParams(variant, inst) {
      const p = resolvedParams(variant, inst)
      return (variant.params || []).map((meta) => Number(p[meta.key]))
    }

    /**
     * 「从上一根的同一序列值画到本根」的竖柱 —— 通达信 `STICKLINE(REF(v,1), v, 宽度, 0)` 语义。
     *
     * klinecharts 的 indicator figure 支持 `attrs(…)` 覆盖几何：内置 bar 几何算完后会用
     * `Object.assign(内置, attrs 返回值)`，所以这里给出的 `y` / `height` 会生效；
     * `width` 不返回 ⇒ 沿用内置的整根宽度（相邻柱首尾相接，才连成「砖墙」）。
     *
     * 前导 null（窗口不足）时返回 undefined，退回内置几何 —— 宁可画不出来，也不画假柱。
     */
    function makeStickAttrs(key) {
      return ({ data, yAxis, barSpace }) => {
        const cur = data && data.current ? data.current[key] : null
        const prv = data && data.prev ? data.prev[key] : null
        if (!Number.isFinite(cur) || !Number.isFinite(prv)) return undefined
        const yc = yAxis.convertToPixel(cur)
        const yp = yAxis.convertToPixel(prv)
        if (!Number.isFinite(yc) || !Number.isFinite(yp)) return undefined
        const out = { y: Math.min(yc, yp), height: Math.max(1, Math.abs(yc - yp)) }
        // 宽度取满整格（barSpace）：内置 `2*halfGapBar` 会留缝，缝隙让「砖」看起来是一截截虚线；
        // 占满整格后相邻柱首尾相接，才连成通达信那种实心砖墙。
        if (Number.isFinite(barSpace) && barSpace > 0) out.width = Math.max(1, Math.ceil(barSpace))
        return out
      }
    }

    /**
     * figure 的 `styles`：klinecharts 会**逐根**回调，参数带
     * `{data:{prev,current,next}, indicator, barSpace, defaultStyles}`（见 vendor 里的 `Lt`）。
     * 所以 `colorBy: "prev"` 可以按「本根 vs 上一根」换色 —— 红升绿降，通达信砖型图的惯常画法。
     *
     * 比较用的是 `stickKey || key` 这一路原始序列（不是柱高），因为柱子画的是
     * 「上一根→本根」的差值方向，方向本身来自同一序列的两根值。
     *
     * 灰化（`dimKey` / `colorDim`）：另一个 0/1 序列给定「环境侧」，方向与环境不一致时涂灰。
     * 砖型图的用法是环境侧 = VWAP 与布林中轨孰高孰低：上方只认红砖、下方只认绿砖。
     * 环境侧为 null（预热段）时不灰化，保留原色 —— 宁可先按方向画，也不凭空判它错。
     */
    function makeFigureStyles(f) {
      return ({ data } = {}) => {
        const styles = {}
        if (f.color !== undefined) styles.color = f.color
        if (f.size !== undefined) styles.size = f.size
        if (f.colorBy === 'prev') {
          const key = f.stickKey || f.key
          const cur = data && data.current ? data.current[key] : null
          const prv = data && data.prev ? data.prev[key] : null
          if (Number.isFinite(cur) && Number.isFinite(prv) && cur !== prv) {
            const up = cur > prv
            const c = up ? f.colorUp : f.colorDown
            if (c !== undefined) styles.color = c
            if (f.dimKey !== undefined) {
              const side = data && data.current ? data.current[f.dimKey] : null
              // side=1 环境偏多 ⇒ 只认升（红），降砖改 colorDownAlt；side=0 偏空 ⇒ 只认降（绿），升砖改 colorUpAlt。
              if (Number.isFinite(side)) {
                const agree = side > 0.5 ? up : !up
                if (!agree) {
                  const alt = up ? f.colorUpAlt : f.colorDownAlt
                  if (alt !== undefined) styles.color = alt
                  else if (f.colorDim !== undefined) styles.color = f.colorDim
                }
              }
            }
          }
        }
        return styles
      }
    }

    /** 把指标库变体注册进 KLineChart（cb 引擎要包一层 calc 适配；内置的什么都不做）。 */
    function registerVariant(kc, variant, calcFns, registered) {
      if (variant.engine !== 'cb') return
      const name = cbRegName(variant)
      if (registered.has(name)) return
      const calcFn = calcFns[variant.id]
      if (typeof calcFn !== 'function') throw new Error(`指标库缺 ${variant.id}.calc`)
      const figures = (variant.figures || []).map((f) => ({
        key: f.key,
        title: f.title || (f.key + ': '),
        type: f.type || 'line',
        ...(f.baseValue === undefined ? {} : { baseValue: f.baseValue }),
        // `stick: "prev"` = 从上一根同 key 的值画到本根（STICKLINE）。只在 bar/rect 上有意义。
        ...(f.stick === 'prev' ? { attrs: makeStickAttrs(f.stickKey || f.key) } : {}),
        // 逐根换色：colorBy="prev" 时按本根 vs 上一根决定 colorUp / colorDown，
        // 再用 dimKey 给的那一路 0/1 序列决定是否涂灰（colorDim）。
        styles: makeFigureStyles(f),
      }))
      kc.registerIndicator({
        name,
        shortName: variant.shortName || variant.label || variant.id,
        calcParams: (variant.params || []).map((p) => Number(p.default)),
        precision: Number.isFinite(variant.precision) ? variant.precision : 2,
        ...(variant.minValue === undefined ? {} : { minValue: variant.minValue }),
        ...(variant.maxValue === undefined ? {} : { maxValue: variant.maxValue }),
        figures,
        calc: (dataList, indicator) => {
          const params = {}
          ;(variant.params || []).forEach((p, i) => {
            const n = Number(indicator && indicator.calcParams ? indicator.calcParams[i] : NaN)
            params[p.key] = Number.isFinite(n) ? n : p.default
          })
          let raw = null
          try {
            raw = calcFn(dataList, params) || {}
          } catch (e) {
            // 单指标算错不能把整张图打死：返回全 null，并在控制台留一条可追的错。
            try { console.warn('[chart-board] 指标计算失败：' + variant.id, e) } catch { /* 忽略 */ }
            raw = {}
          }
          const rows = new Array(dataList.length)
          for (let i = 0; i < dataList.length; i++) {
            const row = {}
            for (const f of variant.figures || []) {
              const arr = raw[f.key]
              const v = arr !== undefined && arr !== null && typeof arr.length === 'number' ? arr[i] : null
              row[f.key] = typeof v === 'number' && Number.isFinite(v) ? v : null
            }
            // `aux` = 只给 styles/attrs 读、不画的辅助序列（如砖型图的 vwap_side）。
            for (const k of variant.aux || []) {
              const arr = raw[k]
              const v = arr !== undefined && arr !== null && typeof arr.length === 'number' ? arr[i] : null
              row[k] = typeof v === 'number' && Number.isFinite(v) ? v : null
            }
            rows[i] = row
          }
          return rows
        },
      })
      registered.add(name)
    }

    /** 自定义覆盖物：水平边界线（画满宽 + 右侧标签）。 */
    function registerHLine(kc, registered) {
      if (registered.has(HLINE_NAME)) return
      kc.registerOverlay({
        name: HLINE_NAME,
        totalStep: 1,
        needDefaultPointFigure: false,
        needDefaultXAxisFigure: false,
        needDefaultYAxisFigure: false,
        createPointFigures: ({ coordinates, bounding, overlay }) => {
          const first = coordinates && coordinates[0]
          if (first === undefined || first === null || !Number.isFinite(first.y)) return []
          const label = String((overlay && overlay.extendData && overlay.extendData.label) || '')
          const figures = [{ type: 'line', attrs: { coordinates: [{ x: 0, y: first.y }, { x: bounding.width, y: first.y }] } }]
          if (label !== '') {
            const pal = readPalette(document.querySelector('.cb-root') || document.body)
            figures.push({
              type: 'text',
              attrs: { x: bounding.width - 6, y: first.y - 3, text: label, align: 'right', baseline: 'bottom' },
              styles: {
                style: 'fill', color: pal.text, backgroundColor: 'transparent', weight: '600',
                size: 11, paddingLeft: 3, paddingRight: 3, paddingTop: 1, paddingBottom: 1,
              },
            })
          }
          return figures
        },
      })
      registered.add(HLINE_NAME)
    }

    /* ---- 成交点：模块级缓存（calc 是全局注册的，读它拿当前 run 的腿） ---- */

    /** [{ms, action, side, pnl}]，按时间升序。 */
    let tradeLegsCache = []

    function setTradeLegsCache(legs) {
      tradeLegsCache = Array.isArray(legs)
        ? legs
          .map((leg) => ({ ...leg, ms: parseUtcNaiveMs(leg.time) }))
          .filter((leg) => Number.isFinite(leg.ms))
          .sort((a, b) => a.ms - b.ms)
        : []
    }

    /** 在 bars 里找与 ms 最近的 bar（容差 = 半根 bar；找不到返回 -1）。 */
    function nearestBarIndex(bars, ms, spacing) {
      if (bars.length === 0) return -1
      let lo = 0
      let hi = bars.length - 1
      while (lo <= hi) {
        const mid = (lo + hi) >> 1
        const t = bars[mid].timestamp
        if (t === ms) return mid
        if (t < ms) lo = mid + 1
        else hi = mid - 1
      }
      const cand = []
      if (lo < bars.length) cand.push(lo)
      if (lo - 1 >= 0) cand.push(lo - 1)
      let best = -1
      let bestDiff = Infinity
      for (const i of cand) {
        const d = Math.abs(bars[i].timestamp - ms)
        if (d < bestDiff) { bestDiff = d; best = i }
      }
      const tol = spacing > 0 ? spacing * 0.5 : 0
      return bestDiff <= tol ? best : -1
    }

    /** 注册成交点指标（主图叠加；用 draw 自绘，text 图形本身不参与默认绘制）。 */
    function registerTrades(kc, registered) {
      if (registered.has(TRADE_IND_NAME)) return
      // 图上的字形与颜色。价格字段是数值（KLineChart 才能把它映射到 y），字形由 draw 画。
      const TRADE_MARKS = [
        { key: 'openLong', glyph: '▲', color: '#26a69a', offset: 12 },
        { key: 'openShort', glyph: '▼', color: '#ef5350', offset: -12 },
        { key: 'closeWin', glyph: '●', color: '#f5c542', offset: 0 },
        { key: 'closeLoss', glyph: '●', color: '#9aa4b2', offset: 0 },
      ]
      kc.registerIndicator({
        name: TRADE_IND_NAME,
        shortName: '成交点',
        calcParams: [],
        precision: 4,
        figures: TRADE_MARKS.map((m) => ({ key: m.key, type: 'text' })),
        calc: (dataList) => {
          const bars = dataList
          const marks = new Map()
          if (tradeLegsCache.length > 0 && bars.length > 1) {
            const spacing = Math.max(1, bars[1].timestamp - bars[0].timestamp)
            for (const leg of tradeLegsCache) {
              const idx = nearestBarIndex(bars, leg.ms, spacing)
              if (idx < 0) continue
              let cur = marks.get(idx)
              if (cur === undefined) { cur = {}; marks.set(idx, cur) }
              if (leg.action === 'open') cur.open = leg.side === 'sell' ? 'sell' : 'buy'
              else cur.close = leg.pnl === null ? 0 : leg.pnl
            }
          }
          const rows = new Array(bars.length)
          for (let i = 0; i < bars.length; i++) {
            const m = marks.get(i)
            if (m === undefined) { rows[i] = {}; continue }
            const b = bars[i]
            const row = {}
            if (m.open === 'buy') row.openLong = b.low
            if (m.open === 'sell') row.openShort = b.high
            if (m.close !== undefined) {
              if (m.close > 0) row.closeWin = b.close
              else row.closeLoss = b.close
            }
            rows[i] = row
          }
          return rows
        },
        draw: ({ ctx, indicator, xAxis, yAxis }) => {
          const rows = indicator.result || []
          if (rows.length === 0) return true
          const range = xAxis.getRange()
          const from = Math.max(0, Math.floor(range.from))
          const to = Math.min(rows.length - 1, Math.ceil(range.to))
          ctx.save()
          ctx.font = '600 11px "Segoe UI", system-ui, sans-serif'
          ctx.textAlign = 'center'
          ctx.textBaseline = 'middle'
          for (let i = from; i <= to; i++) {
            const row = rows[i]
            if (row === null || row === undefined) continue
            let x = null
            for (const mark of TRADE_MARKS) {
              const price = row[mark.key]
              if (typeof price !== 'number' || !Number.isFinite(price)) continue
              if (x === null) x = xAxis.convertToPixel(i)
              const y = yAxis.convertToPixel(price) + mark.offset
              ctx.fillStyle = mark.color
              ctx.fillText(mark.glyph, x, y)
            }
          }
          ctx.restore()
          return true
        },
      })
      registered.add(TRADE_IND_NAME)
    }

    /**
     * 演练成交标记（B/S）：只画「买」「卖」两个字。
     * 长仓开仓 B / 平仓 S；短仓开仓 S / 平仓 B —— 与交易软件口径一致。
     * 与 CB_TRADES 一样：calc 返回数值价（KLineChart 才能映射 y），字形由 draw 自绘。
     */
    function registerReplayMarks(kc, registered) {
      if (registered.has(REPLAY_IND_NAME)) return
      const LETTERS = [
        { key: 'buy', glyph: 'B', color: '#26a69a', offset: 12 },
        { key: 'sell', glyph: 'S', color: '#ef5350', offset: -12 },
      ]
      kc.registerIndicator({
        name: REPLAY_IND_NAME,
        shortName: '演练',
        calcParams: [],
        precision: 4,
        figures: LETTERS.map((m) => ({ key: m.key, type: 'text' })),
        calc: (dataList) => {
          const bars = dataList
          const marks = new Map()
          if (replayMarksCache.length > 0 && bars.length > 1) {
            const spacing = Math.max(1, bars[1].timestamp - bars[0].timestamp)
            for (const mark of replayMarksCache) {
              const idx = nearestBarIndex(bars, mark.ms, spacing)
              if (idx < 0) continue
              let cur = marks.get(idx)
              if (cur === undefined) { cur = {}; marks.set(idx, cur) }
              if (mark.letter === 'B') cur.buy = Number.isFinite(mark.price) ? mark.price : bars[idx].low
              else cur.sell = Number.isFinite(mark.price) ? mark.price : bars[idx].high
            }
          }
          const rows = new Array(bars.length)
          for (let i = 0; i < bars.length; i++) {
            const m = marks.get(i)
            rows[i] = m === undefined ? {} : m
          }
          return rows
        },
        draw: ({ ctx, indicator, xAxis, yAxis }) => {
          const rows = indicator.result || []
          if (rows.length === 0) return true
          const range = xAxis.getRange()
          const from = Math.max(0, Math.floor(range.from))
          const to = Math.min(rows.length - 1, Math.ceil(range.to))
          ctx.save()
          ctx.font = '700 12px "Segoe UI", system-ui, sans-serif'
          ctx.textAlign = 'center'
          ctx.textBaseline = 'middle'
          for (let i = from; i <= to; i++) {
            const row = rows[i]
            if (row === null || row === undefined) continue
            const x = xAxis.convertToPixel(i)
            for (const mark of LETTERS) {
              const price = row[mark.key]
              if (typeof price !== 'number' || !Number.isFinite(price)) continue
              ctx.fillStyle = mark.color
              ctx.fillText(mark.glyph, x, yAxis.convertToPixel(price) + mark.offset)
            }
          }
          ctx.restore()
          return true
        },
      })
      registered.add(REPLAY_IND_NAME)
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

    /* --------------------------------------------------------- 持久化 */

    function loadSavedState() {
      try {
        const raw = localStorage.getItem(SAVE_KEY)
        if (raw === null || raw === '') return null
        const parsed = JSON.parse(raw)
        if (parsed === null || typeof parsed !== 'object') return null
        const instances = Array.isArray(parsed.instances)
          ? parsed.instances.filter((x) => x && typeof x.iid === 'string' && typeof x.id === 'string')
          : []
        const lines = Array.isArray(parsed.lines)
          ? parsed.lines.filter((x) => x && typeof x.lid === 'string' && typeof x.pane === 'string')
          : []
        const run = parsed.run && typeof parsed.run.strategy === 'string' && typeof parsed.run.runId === 'string' ? parsed.run : null
        return { instances, lines, run }
      } catch {
        return null
      }
    }

    let iidSeq = 0
    function makeIid() {
      iidSeq += 1
      return 'i' + Date.now().toString(36) + iidSeq.toString(36) + Math.random().toString(36).slice(2, 5)
    }

    function seedInstances() {
      return DEFAULT_SEEDS.map((s) => ({ iid: makeIid(), id: s.id, params: {} }))
    }

    /** 变体默认边界线 → 实例的线（pane = 实例 iid）。 */
    function seedLines(variant, iid) {
      const out = []
      for (const line of variant.lines || []) {
        out.push({
          lid: makeIid(),
          pane: variant.kind === 'overlay' ? 'main' : iid,
          value: Number(line.value),
          label: String(line.label || ''),
          color: String(line.color || '#888888'),
          dashed: line.dashed !== false,
        })
      }
      return out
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
      const wantRef = useRef({ symbol: 'BTCUSDT', freq: '1h', limit: DEFAULT_LIMIT, end: null })

      const savedRef = useRef(null)
      if (savedRef.current === null) savedRef.current = loadSavedState()
      const saved = savedRef.current

      /** 界面偏好：工具栏收起 + 黄框隐藏（持久化，刷新/换会话仍生效）。 */
      const [uiPrefs, setUiPrefs] = useState(loadUiPrefs)
      const patchUiPrefs = useCallback((patch) => {
        setUiPrefs((prev) => {
          const next = { ...prev, ...patch }
          saveUiPrefs(next)
          return next
        })
      }, [])

      const [symbol, setSymbol] = useState(() => { const r = loadReplayState(); return r !== null ? r.symbol : 'BTCUSDT' })
      const [symbolDraft, setSymbolDraft] = useState(() => { const r = loadReplayState(); return r !== null ? r.symbol : 'BTCUSDT' })
      const [freq, setFreq] = useState(() => { const r = loadReplayState(); return r !== null ? r.freq : '1h' })
      const [limit, setLimit] = useState(DEFAULT_LIMIT)
      const [reloadSeq, setReloadSeq] = useState(0)
      /** 观察窗口右端（UTC ms）：null = 最新；设了它 = 已跳到某段回测（右端含）。 */
      const [viewEnd, setViewEnd] = useState(null)
      /** 年度视图：null = 全部（最新）；数字 = 只看该 UTC 年度（窗口右端 = 次年 1 月 1 日）。 */
      const [year, setYear] = useState(null)
      const preYearRef = useRef(null)
      /** 数据回调里不能闭包旧 state（主建图 effect 不依赖 year）⇒ 用 ref 读当前年度模式。 */
      const yearRef = useRef(null)
      yearRef.current = year
      const [notice, setNotice] = useState(null)

      /** 指标实例：`{iid, id, params}`；参数空对象 = 用库默认。 */
      const [instances, setInstances] = useState(() => (saved !== null && saved.instances.length > 0 ? saved.instances : seedInstances()))
      /** 边界线：`{lid, pane('main'|iid), value, label, color, dashed}`。 */
      const [lines, setLines] = useState(() => (saved !== null ? saved.lines : []))
      const [showTrades, setShowTrades] = useState(() => loadReplayState() === null)

      const [lib, setLib] = useState(null)
      const [libError, setLibError] = useState(null)
      const [libStatus, setLibStatus] = useState(null)

      const [pickerOpen, setPickerOpen] = useState(false)
      const [pickerQuery, setPickerQuery] = useState('')
      const [settingsPane, setSettingsPane] = useState(null)

      const [tradeRun, setTradeRun] = useState(() => (saved !== null ? saved.run : null))
      const [tradeData, setTradeData] = useState(null)
      const [tradePhase, setTradePhase] = useState('idle')
      const [tradeError, setTradeError] = useState(null)
      const [tradeLegs, setTradeLegs] = useState([])
      const [runsOpen, setRunsOpen] = useState(false)
      const [runsPhase, setRunsPhase] = useState('idle')
      const [runsError, setRunsError] = useState(null)
      const [runList, setRunList] = useState([])

      const [gears, setGears] = useState([])

      /** 演练（回放）：state 只存快照，重数据在 replayRef；刷新后可从 localStorage 续上。 */
      const [replay, setReplay] = useState(loadReplayState)
      const replayRef = useRef(null)
      replayRef.current = replay
      const [replayStartOpen, setReplayStartOpen] = useState(false)
      const [replayDate, setReplayDate] = useState('')
      const [replayStartErr, setReplayStartErr] = useState(null)
      const [replayStartBusy, setReplayStartBusy] = useState(false)
      const [replayEndOpen, setReplayEndOpen] = useState(false)

      /* 进行中的演练写入 localStorage：刷新/关页后可接着走；结束或退出即清。 */
      useEffect(() => {
        try {
          if (replay !== null && replay.active === true && replay.status === 'running') {
            window.localStorage.setItem(REPLAY_KEY, JSON.stringify(replay))
          } else {
            window.localStorage.removeItem(REPLAY_KEY)
          }
        } catch { /* 配额满 / 隐私模式：不阻断演练 */ }
      }, [replay])

      /* 刷新恢复后提示一次（实际数据由 getBars 的演练守卫返回）。 */
      const replayRestoredRef = useRef(false)
      useEffect(() => {
        if (replayRestoredRef.current) return
        replayRestoredRef.current = true
        const cur = replayRef.current
        if (cur !== null && cur.active === true) {
          setNotice(`已恢复上次演练（${fmtUtc(cur.bars[cur.idx].timestamp, false)} UTC 那根），继续逐根推进。`)
        }
      }, [])

      const [freqs, setFreqs] = useState(FALLBACK_FREQS)
      const [markets, setMarkets] = useState([])
      const [symbolList, setSymbolList] = useState([])
      const [catalogInfo, setCatalogInfo] = useState(null)

      const [phase, setPhase] = useState('boot') // boot | wait-size | loading | ready | error
      const [error, setError] = useState(null)
      const [meta, setMeta] = useState(null)
      /** 主图左上角的涨跌幅/振幅：跟随十字光标；没有光标时显示最后一根。 */
      const [barStat, setBarStat] = useState(null)
      /** 参数输入框的重挂序号：恢复默认参数时用它把文本框刷回默认值（正常输入不重挂）。 */
      const [paramRev, setParamRev] = useState(0)
      const [themeKey, setThemeKey] = useState(0)
      /** 0→有尺寸 时 +1：容器从隐藏/0 尺寸恢复后要重新 init（init 只在有面积时做）。 */
      const [sizeSeq, setSizeSeq] = useState(0)

      /* ---- 最新状态 ref（effect / 库回调里不能读旧闭包） ---- */
      const instancesRef = useRef(instances)
      instancesRef.current = instances
      const linesRef = useRef(lines)
      linesRef.current = lines
      const libRef = useRef(lib)
      libRef.current = lib
      const tradeLegsRef = useRef(tradeLegs)
      tradeLegsRef.current = tradeLegs
      const showTradesRef = useRef(showTrades)
      showTradesRef.current = showTrades

      /** 当前已应用到图上的东西（chart 换了就整套重建）。 */
      const appliedRef = useRef({ chart: null, ind: new Map(), lines: new Map(), tradeSig: '', replaySig: '', liqShown: false })
      const gearRafRef = useRef(0)
      const errorRef = useRef(null)
      /** 已注册进 KLineChart 的自定义指标/覆盖物名（kc 模块是全局单例，注册幂等）。 */
      const registeredRef = useRef(new Set())
      const symbolRef = useRef(symbol)
      symbolRef.current = symbol

      const reportError = useCallback((code, message, detail) => {
        const key = String(code) + '|' + String(message)
        if (errorRef.current === key) return
        errorRef.current = key
        setError({ code, message, detail })
      }, [])

      /** 变体查询（lib 没载入时返回 null）。 */
      const libIndex = useMemo(() => (lib === null ? null : indexLibrary(lib.meta)), [lib])

      const variantOf = useCallback((id) => {
        if (libIndex === null) return null
        return libIndex.byId.get(id) || null
      }, [libIndex])

      const paneIdOf = (paneKey) => (paneKey === 'main' ? 'candle_pane' : 'cbp_' + paneKey)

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

      /* ---- 指标库：加载 chunk + 校验源码指纹（stale 则亮红条） ---- */
      useEffect(() => {
        let alive = true
        void loadLibrary()
          .then((mod) => { if (alive) { setLib(mod); setLibError(null) } })
          .catch((e) => { if (alive) setLibError(String((e && e.message) || e)) })
        void apiGet('indicators')
          .then((status) => { if (alive) setLibStatus(status) })
          .catch(() => { /* 状态接口失败不阻塞看图 */ })
        return () => { alive = false }
      }, [])

      /* ---- 成交点：载入已保存的 run ---- */
      useEffect(() => {
        if (tradeRun === null) {
          setTradeData(null)
          setTradePhase('idle')
          setTradeError(null)
          return undefined
        }
        let alive = true
        setTradePhase('loading')
        setTradeError(null)
        void apiGet('trades', { strategy: tradeRun.strategy, run: tradeRun.runId })
          .then((data) => {
            if (!alive) return
            setTradeData(data)
            setTradePhase('ready')
          })
          .catch((e) => {
            if (!alive) return
            setTradeError({ code: (e && e.code) || 'trades_failed', message: String((e && e.message) || e) })
            setTradePhase('error')
          })
        return () => { alive = false }
      }, [tradeRun])

      /* ---- 成交点按当前标的过滤（多标的 run 只画本图的腿） ---- */
      useEffect(() => {
        if (tradeData === null) { setTradeLegs([]); return }
        const legs = tradeData.legs.filter((leg) => leg.symbol === '' || leg.symbol === symbol)
        setTradeLegs(legs)
      }, [tradeData, symbol])

      /* ---- 持久化（实例 / 边界线 / 成交点 run） ---- */
      useEffect(() => {
        try {
          localStorage.setItem(SAVE_KEY, JSON.stringify({ v: 1, instances, lines, run: tradeRun }))
        } catch { /* 隐私模式/配额满：不阻断 */ }
      }, [instances, lines, tradeRun])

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

      /* ---- 明细数据加载：预取 → 建图（symbol/freq/limit/主题/尺寸 变了才重建） ---- */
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
          appliedRef.current = { chart: null, ind: new Map(), lines: new Map(), tradeSig: '', replaySig: '', liqShown: false }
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
          errorRef.current = null
          wantRef.current = { symbol, freq, limit, end: viewEnd }

          let payload = null
          try {
            payload = await apiGet('kline', {
              market: 'crypto', symbol, freq, limit,
              ...(viewEnd === null ? {} : { end: fmtUtcParam(viewEnd) }),
            })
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
            key: symbol + '|' + freq + '|' + limit + '|' + (viewEnd === null ? '' : String(viewEnd)),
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
              const key = want.symbol + '|' + want.freq + '|' + want.limit + '|' + (want.end === null ? '' : String(want.end))
              /**
               * 🔴 dispose 之后的异步回调防线：库可能已经销毁（切周期/切分区/卸载），
               * 这时 callback 打进去要么抛、要么把数据塞进死对象 —— 先看 alive，再兜住 callback。
               */
              const reply = (list, more) => {
                try { callback(list, more) } catch { /* 图已销毁，丢弃这次翻页 */ }
              }
              const dead = () => !alive
              // 演练中：图上永远只给到当前根；翻页一律拒绝（否则会把未来 K 线翻出来）。
              const rep = replayRef.current
              if (rep !== null && rep.active === true) {
                if (type === 'init') {
                  const subset = rep.bars.slice(0, rep.idx + 1)
                  reply(subset, false)
                  if (alive) {
                    setBarStat(barStatsOf(subset))
                    setMeta((prev) => (prev !== null ? prev : {
                      count: rep.idx + 1,
                      firstIso: fmtUtcParam(rep.bars[0].timestamp),
                      lastIso: fmtUtcParam(rep.bars[rep.idx].timestamp),
                      source: '演练（已恢复）',
                      cached: true,
                    }))
                    setPhase((prev) => (prev === 'error' ? prev : 'ready'))
                  }
                  return
                }
                reply([], false)
                return
              }
              try {
                if (type === 'init') {
                  const pre = prefetchRef.current
                  if (pre !== null && pre.key === key) {
                    prefetchRef.current = null
                    reply(pre.bars, pre.more || false)
                    if (alive) setBarStat(barStatsOf(pre.bars))
                    if (alive) setPhase((prev) => (prev === 'error' ? prev : 'ready'))
                    if (alive && yearRef.current !== null) requestAnimationFrame(() => { if (alive) fitAllBars(chartRef.current) })
                    return
                  }
                  const d = await apiGet('kline', {
                    market: 'crypto', symbol: want.symbol, freq: want.freq, limit: want.limit,
                    ...(want.end === null ? {} : { end: fmtUtcParam(want.end) }),
                  })
                  if (dead()) { reply([], false); return }
                  setMeta(d.meta ? { ...d.meta, source: d.meta.source || d.source || null } : null)
                  const loaded = toKLineBars(d.bars)
                  reply(loaded, (d.meta && d.meta.more) || false)
                  if (alive) setBarStat(barStatsOf(loaded))
                  setPhase((prev) => (prev === 'error' ? prev : 'ready'))
                  // 年度视图：把该年所有 bar 铺满可视区（否则只看到年末 ~100 根）。
                  if (yearRef.current !== null) requestAnimationFrame(() => { if (alive) fitAllBars(chartRef.current) })
                  return
                }
                if (type === 'forward' && Number.isFinite(timestamp)) {
                  const d = await apiGet('kline', {
                    market: 'crypto', symbol: want.symbol, freq: want.freq, limit: want.limit,
                    end: fmtUtcParam(timestamp),
                  })
                  if (dead()) { reply([], false); return }
                  const added = toKLineBars(d.bars)
                  reply(added, (d.meta && d.meta.more) || false)
                  if (alive && added.length > 0) setBarStat(barStatsOf(added))
                  return
                }
                // backward（向新方向）：跳到历史时段后还要能往右翻。接口只有 end 没有 start，
                // 所以把「右端 = 当前边界 + limit 根」当窗口取，再筛掉 boundary 及更早的 bar。
                if (type === 'backward' && Number.isFinite(timestamp)) {
                  const barMs = Number(freqMeta.ms) > 0 ? Number(freqMeta.ms) : 0
                  if (barMs === 0) { reply([], false); return }
                  const d = await apiGet('kline', {
                    market: 'crypto', symbol: want.symbol, freq: want.freq, limit: want.limit,
                    end: fmtUtcParam(timestamp + barMs * want.limit),
                  })
                  if (dead()) { reply([], false); return }
                  const newer = toKLineBars(d.bars).filter((b) => b.timestamp > timestamp)
                  reply(newer, false)
                  return
                }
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

          // 主图左上角「涨跌幅 / 振幅」跟随十字光标；移出画布时 KLineChart 会把 dataIndex 归到最后一根。
          // ⚠️ 10.1.0 的公开 chart 实例**没有 getCrosshair()**（只有内部 ChartStore 有），
          // 所以必须用 onCrosshairChange 回调收到的原始 crosshair（含 x），再经 convertFromPixel 换算 index。
          try {
            chart.subscribeAction('onCrosshairChange', (cross) => {
              if (!alive) return
              let idx
              if (cross !== null && cross !== undefined && Number.isFinite(cross.x)) {
                try {
                  const conv = chart.convertFromPixel({ x: cross.x }, { paneId: cross.paneId || 'candle_pane' })
                  if (conv !== null && conv !== undefined && Number.isFinite(conv.dataIndex)) idx = Math.round(conv.dataIndex)
                } catch { /* 光标落在坐标区外时换算失败，按最后一根处理 */ }
              }
              let list = []
              try { list = chart.getDataList() } catch { /* 忽略 */ }
              setBarStat(barStatsOf(list, idx))
            })
          } catch { /* 老版本无此 action 也不影响看图 */ }

          // 指标由独立 effect 同步（改指标/参数不重建图 ⇒ 保住缩放与滚动位置）。
          if (libRef.current !== null) {
            try { applyAllRef.current() } catch (e) { reportError('indicator_apply_failed', String((e && e.message) || e)) }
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
      }, [symbol, freq, limit, reloadSeq, themeKey, freqs, sizeSeq, viewEnd])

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
            scheduleRelayout()
            scheduleGears()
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

      /* ------------------------------------------------ 图上的指标/线/成交点 */

      const refreshGears = useCallback(() => {
        if (gearRafRef.current !== 0) return
        gearRafRef.current = requestAnimationFrame(() => {
          gearRafRef.current = 0
          const chart = chartRef.current
          if (chart === null) { setGears([]); return }
          const library = libRef.current
          const index = library === null ? null : indexLibrary(library.meta)
          const list = [{ key: 'main', label: '主图' }]
          for (const inst of instancesRef.current) {
            const variant = index === null ? null : index.byId.get(inst.id) || null
            if (variant !== null && variant.kind === 'pane') list.push({ key: inst.iid, label: variant.label || inst.id })
          }
          const out = []
          for (const p of list) {
            try {
              const widget = typeof chart.getDrawPaneById === 'function' ? chart.getDrawPaneById(paneIdOf(p.key)) : null
              const box = widget !== null && widget !== undefined && typeof widget.getBounding === 'function' ? widget.getBounding() : null
              if (box !== null && box !== undefined && Number.isFinite(box.top)) {
                out.push({ key: p.key, label: p.label, top: box.top, height: Number.isFinite(box.height) ? box.height : 0 })
              }
            } catch { /* 单个 pane 取不到几何：跳过，下面会退回 rail */ }
          }
          setGears((prev) => (JSON.stringify(prev) === JSON.stringify(out) ? prev : out))
        })
      }, [])

      /**
       * 主副图分栏：KLineChart 新建副图默认高度 100，副图一多就把 candle_pane 挤到 0
       * （2026-11-14 老板实拍：加 CMO/VOL 后 K 线消失、只剩量柱）。
       * 这里显式分配：主图约 45%（至少 180px），其余副图均分，最少 52px、最多 120px。
       */
      const relayoutPanes = useCallback(() => {
        const chart = chartRef.current
        if (chart === null || typeof chart.getDrawPanes !== 'function' || typeof chart.setPaneOptions !== 'function') return
        try {
          const panes = chart.getDrawPanes().map((p) => {
            const box = typeof p.getBounding === 'function' ? p.getBounding() : null
            return { id: typeof p.getId === 'function' ? p.getId() : '', h: box !== null && Number.isFinite(box.height) ? box.height : 0 }
          })
          const main = panes.find((p) => p.id === 'candle_pane')
          const axis = panes.find((p) => p.id === 'x_axis_pane')
          const subs = panes.filter((p) => p.id !== 'candle_pane' && p.id !== 'x_axis_pane' && p.h > 0)
          if (main === undefined || axis === undefined) return
          const avail = Math.max(240, panes.reduce((sum, p) => sum + p.h, 0) - axis.h)
          const n = subs.length
          const MIN_MAIN = 180
          const MIN_SUB = 52
          const MAX_SUB = 120
          let mainH = avail
          let subH = 0
          if (n > 0) {
            mainH = Math.max(MIN_MAIN, Math.round(avail * 0.45))
            subH = Math.max(MIN_SUB, Math.min(MAX_SUB, Math.floor((avail - mainH) / n)))
            if (mainH + subH * n > avail) mainH = Math.max(120, avail - subH * n)
          }
          // 高度没变就别动：setPaneOptions 会改画布尺寸 → ResizeObserver 再进来，容易自激。
          const changed = Math.abs(main.h - mainH) > 1 || subs.some((p) => Math.abs(p.h - subH) > 1)
          if (!changed) return
          chart.setPaneOptions({ id: 'candle_pane', height: mainH, minHeight: 120 })
          for (const p of subs) chart.setPaneOptions({ id: p.id, height: subH, minHeight: MIN_SUB })
        } catch { /* 布局是增强项：失败也不影响指标渲染 */ }
      }, [])

      /** 把 state 里的实例/线/成交点同步到图上（chunk 换了整套重建；参数变了走 override）。 */
      const applyAll = useCallback(() => {
        const chart = chartRef.current
        const kc = kcRef.current
        const library = libRef.current
        if (chart === null || kc === null || library === null) return
        const applied = appliedRef.current
        if (applied.chart !== chart) {
          applied.chart = chart
          applied.ind.clear()
          applied.lines.clear()
          applied.tradeSig = ''
          applied.replaySig = ''
          applied.liqShown = false
        }
        const registered = registeredRef.current

        // 1) 注册自定义指标/覆盖物（幂等）
        try {
          for (const variant of Object.values(library.meta.markets || {}).flatMap((mk) => (mk.families || []).flatMap((f) => f.variants || []))) {
            registerVariant(kc, variant, library.calc || {}, registered)
          }
          registerHLine(kc, registered)
          registerTrades(kc, registered)
          registerReplayMarks(kc, registered)
        } catch (e) {
          reportError('indicator_register_failed', String((e && e.message) || e))
        }

        // 2) 指标实例：新增 → 创建；参数变 → override；删掉 → remove
        const wanted = new Map()
        for (const inst of instancesRef.current) {
          const variant = variantOf(inst.id)
          if (variant === null) continue
          wanted.set(inst.iid, { inst, variant, params: buildCalcParams(variant, inst) })
        }
        for (const [iid, want] of wanted) {
          const prev = applied.ind.get(iid)
          const name = kcNameOf(want.variant)
          if (prev === undefined) {
            try {
              const created = chart.createIndicator(
                { name, id: 'cbi_' + iid, paneId: paneIdOf(want.variant.kind === 'overlay' ? 'main' : iid) },
                want.variant.kind === 'overlay',
              )
              if (created !== null && created !== undefined) {
                // 创建时用的是库默认参数；实例参数不同就立刻覆盖一次（否则首帧参数是错的）。
                let paramsKey = JSON.stringify(buildCalcParams(want.variant, { params: {} }))
                if (paramsKey !== JSON.stringify(want.params)) {
                  try { chart.overrideIndicator({ id: created, calcParams: want.params }) } catch { /* 下一轮 override 还会试 */ }
                  paramsKey = JSON.stringify(want.params)
                }
                applied.ind.set(iid, { chartId: created, paramsKey })
              }
            } catch (e) {
              reportError('indicator_create_failed', `指标 ${want.variant.label || want.variant.id} 创建失败：` + String((e && e.message) || e))
            }
          } else if (prev.paramsKey !== JSON.stringify(want.params)) {
            try {
              chart.overrideIndicator({ id: prev.chartId, calcParams: want.params })
              prev.paramsKey = JSON.stringify(want.params)
            } catch (e) {
              // 覆盖失败就重建这一个指标（不重建整图）。
              try {
                chart.removeIndicator({ id: prev.chartId })
              } catch { /* 忽略 */ }
              applied.ind.delete(iid)
              try {
                const created = chart.createIndicator(
                  { name, id: 'cbi_' + iid, paneId: paneIdOf(want.variant.kind === 'overlay' ? 'main' : iid) },
                  want.variant.kind === 'overlay',
                )
                if (created !== null && created !== undefined) applied.ind.set(iid, { chartId: created, paramsKey: JSON.stringify(want.params) })
              } catch (e2) {
                reportError('indicator_override_failed', String((e2 && e2.message) || e2))
              }
            }
          }
        }
        for (const [iid, prev] of Array.from(applied.ind.entries())) {
          if (wanted.has(iid)) continue
          try { chart.removeIndicator({ id: prev.chartId }) } catch { /* 忽略 */ }
          applied.ind.delete(iid)
        }

        // 3) 边界线：新增/改值/删掉
        const lineMap = new Map(linesRef.current.map((l) => [l.lid, l]))
        for (const line of linesRef.current) {
          const paneId = paneIdOf(line.pane)
          const prev = applied.lines.get(line.lid)
          const label = line.label || fmtNum(line.value)
          const styles = {
            line: { color: line.color, style: line.dashed ? 'dashed' : 'solid', size: 1 },
            text: { color: line.color, size: 10 },
          }
          if (prev === undefined) {
            try {
              const oid = chart.createOverlay({
                name: HLINE_NAME,
                id: 'cbl_' + line.lid,
                paneId,
                points: [{ value: Number(line.value) }],
                lock: true,
                styles,
                extendData: { label },
              })
              if (oid !== null && oid !== undefined) applied.lines.set(line.lid, { overlayId: oid, sig: JSON.stringify([line.value, label, line.color, line.dashed]) })
            } catch (e) {
              reportError('line_create_failed', '边界线创建失败：' + String((e && e.message) || e))
            }
          } else {
            const sig = JSON.stringify([line.value, label, line.color, line.dashed])
            if (prev.sig !== sig) {
              try {
                chart.overrideOverlay({
                  id: prev.overlayId,
                  points: [{ value: Number(line.value) }],
                  styles,
                  extendData: { label },
                })
                prev.sig = sig
              } catch { /* 覆盖不支持就下次重建 */ }
            }
          }
        }
        for (const [lid, prev] of Array.from(applied.lines.entries())) {
          if (lineMap.has(lid)) continue
          try { chart.removeOverlay({ id: prev.overlayId }) } catch { /* 忽略 */ }
          applied.lines.delete(lid)
        }

        // 4) 成交点：run 或过滤后的腿变了 → 重建（calc 读模块级缓存）
        const legs = showTradesRef.current ? tradeLegsRef.current : []
        const sig = legs.length === 0 ? '' : (legs.length + '|' + legs[0].time + '|' + legs[legs.length - 1].time + '|' + symbolRef.current)
        if (sig !== applied.tradeSig) {
          if (applied.tradeSig !== '' || sig !== '') {
            // 先删旧（如果存在）
            const existing = chart.getIndicators ? chart.getIndicators().find((x) => x.name === TRADE_IND_NAME) : null
            if (existing !== null && existing !== undefined) {
              try { chart.removeIndicator({ id: existing.id }) } catch { /* 忽略 */ }
            }
            setTradeLegsCache(legs)
            if (legs.length > 0) {
              try {
                chart.createIndicator({ name: TRADE_IND_NAME, id: 'cbi_trades', paneId: 'candle_pane' }, true)
              } catch (e) {
                reportError('trades_create_failed', '成交点绘制失败：' + String((e && e.message) || e))
              }
            }
            applied.tradeSig = sig
          }
        }

        // 5) 演练 B/S：演练中（或结束后保留）按标记缓存重建；没有标记就删掉。
        const rep = replayRef.current
        const repVisible = rep !== null && rep.showMarks !== false && (rep.active === true || rep.status === 'ended')
        const marks = repVisible ? replayMarksCache : []
        const replaySig = marks.length === 0 ? '' : (marks.length + '|' + marks[0].ms + '|' + marks[marks.length - 1].ms)
        if (replaySig !== applied.replaySig) {
          const existing = chart.getIndicators ? chart.getIndicators().find((x) => x.name === REPLAY_IND_NAME) : null
          if (existing !== null && existing !== undefined) {
            try { chart.removeIndicator({ id: existing.id }) } catch { /* 忽略 */ }
          }
          if (marks.length > 0) {
            try {
              chart.createIndicator({ name: REPLAY_IND_NAME, id: 'cbi_replay', paneId: 'candle_pane' }, true)
            } catch (e) {
              reportError('replay_marks_failed', '演练标记绘制失败：' + String((e && e.message) || e))
            }
          }
          applied.replaySig = replaySig
        }

        // 5b) 持仓时把「强平价」画成主图红虚线：HUD 里那是价格，不是已经发生的事件。
        const shot = replayRef.current
        const liqVal = shot !== null && shot.active === true && shot.pos !== null ? Number(shot.pos.liq) : null
        if (liqVal !== null && Number.isFinite(liqVal)) {
          const liqStyles = {
            line: { color: '#ef5350', style: 'dashed', size: 1 },
            text: { color: '#ef5350', size: 10 },
          }
          try {
            if (applied.liqShown === true) {
              chart.overrideOverlay({ id: 'cbl_replay_liq', points: [{ value: liqVal }], styles: liqStyles, extendData: { label: '强平价' } })
            } else {
              const oid = chart.createOverlay({
                name: HLINE_NAME,
                id: 'cbl_replay_liq',
                paneId: 'candle_pane',
                points: [{ value: liqVal }],
                lock: true,
                styles: liqStyles,
                extendData: { label: '强平价' },
              })
              if (oid !== null && oid !== undefined) applied.liqShown = true
            }
          } catch { /* 画不出来不影响 HUD */ }
        } else if (applied.liqShown === true) {
          try { chart.removeOverlay({ id: 'cbl_replay_liq' }) } catch { /* 忽略 */ }
          applied.liqShown = false
        }

        relayoutPanes()
        refreshGears()
      }, [variantOf, refreshGears, relayoutPanes, reportError])

      const applyAllRef = useRef(applyAll)
      applyAllRef.current = applyAll

      const scheduleGears = useCallback(() => { refreshGears() }, [refreshGears])
      /** 尺寸变了要重新分配主/副图高度（KLineChart 只改容器高，不会自己重分 pane）。 */
      const scheduleRelayout = useCallback(() => { relayoutPanes() }, [relayoutPanes])

      /** 图/库/状态任一变化 → 重新同步（不重建 chart，缩放保持）。 */
      useEffect(() => {
        if (phase !== 'ready') return
        applyAll()
      }, [phase, instances, lines, tradeLegs, showTrades, lib, applyAll, replay])

      /**
       * 只读测试缝：真 GUI 验收脚本用它在页面里判读「实例 / 副图 / 指标 / 成交点」
       * 是否真的落到了图上 —— 光看画布颜色分不清「副图建了但算错」和「根本没建」。
       * 不暴露任何写入口；卸载时自删。
       */
      useEffect(() => {
        if (typeof window === 'undefined') return undefined
        const read = () => {
          const chart = chartRef.current
          const safe = (fn, fallback) => { try { return fn() } catch { return fallback } }
          const inds = chart === null ? [] : safe(() => chart.getIndicators(), [])
          const tradeInd = inds.find((i) => i.name === TRADE_IND_NAME) || null
          const tradeRows = tradeInd !== null && Array.isArray(tradeInd.result) ? tradeInd.result : []
          let tradeMarks = 0
          for (const row of tradeRows) {
            if (row === null || row === undefined) continue
            if (typeof row.openLong === 'number') tradeMarks++
            if (typeof row.openShort === 'number') tradeMarks++
            if (typeof row.closeWin === 'number') tradeMarks++
            if (typeof row.closeLoss === 'number') tradeMarks++
          }
          const ovs = chart === null || typeof chart.getOverlays !== 'function' ? [] : safe(() => chart.getOverlays(), [])
          const panes = chart === null || typeof chart.getDrawPanes !== 'function'
            ? []
            : safe(() => chart.getDrawPanes().map((p) => {
              const b = safe(() => p.getBounding(), null)
              return { id: p.getId(), top: b === null ? null : b.top, height: b === null ? null : b.height }
            }), [])
          return {
            version: '1.4.0',
            phase,
            libLoaded: lib !== null,
            instances: (instances || []).map((x) => ({ iid: x.iid, id: x.id, params: x.params })),
            lines: (lines || []).map((x) => ({ lid: x.lid, pane: x.pane, value: x.value })),
            showTrades,
            tradeRun: tradeRun === null ? null : { strategy: tradeRun.strategy, runId: tradeRun.runId },
            tradeLegs: tradeLegs.length,
            tradeSummary: tradeData === null ? null : tradeData.summary,
            tradeMarks,
            tradeDraw: tradeInd !== null && typeof tradeInd.draw === 'function',
            indicators: inds.map((i) => ({
              id: i.id,
              name: i.name,
              paneId: i.paneId,
              calcParams: i.calcParams,
              figures: Array.isArray(i.figures) ? i.figures.map((f) => f.key) : [],
              resultKeys: Array.isArray(i.result) ? Object.keys(i.result.find((r) => r && typeof r === 'object') || {}) : [],
            })),
            overlays: ovs.map((o) => ({ id: o.id, name: o.name, paneId: o.paneId })),
            panes,
            gears,
            symbol,
            freq,
            limit,
            viewEnd: viewEnd === null ? null : fmtUtcParam(viewEnd),
            year: year === null ? null : year,
            barStat: barStat === null ? null : { chg: barStat.chg, amp: barStat.amp, index: barStat.index },
            meta: meta === null ? null : { count: meta.count, firstIso: meta.firstIso, lastIso: meta.lastIso, rowsRead: meta.rowsRead },
            notice: notice === null ? null : String(notice),
            ui: { barCollapsed: uiPrefs.barCollapsed === true, hideMarketNotice: uiPrefs.hideMarketNotice === true },
            replay: replay === null ? null : {
              active: replay.active === true,
              status: replay.status,
              endReason: replay.endReason,
              idx: replay.idx,
              startIdx: replay.startIdx,
              bars: replay.bars.length,
              cash: replay.cash,
              equity: replay.equity,
              pos: replay.pos === null ? null : {
                side: replay.pos.side, entry: replay.pos.entry, size: replay.pos.size, liq: replay.pos.liq,
              },
              trades: replay.trades.length,
              netPnl: replay.trades.reduce((s, t) => s + (Number(t.pnl) || 0), 0),
              fees: replay.trades.reduce((s, t) => s + (Number(t.openFee) || 0) + (Number(t.exitFee) || 0), 0),
              marks: replay.marks.length,
              showMarks: replay.showMarks !== false,
              extending: replay.extending === true,
              barsEnded: replay.barsEnded === true,
              startDate: replay.startDate || null,
            },
          }
        }
        window.__CHART_BOARD_DEBUG__ = read
        return () => {
          if (window.__CHART_BOARD_DEBUG__ === read) {
            try { delete window.__CHART_BOARD_DEBUG__ } catch { window.__CHART_BOARD_DEBUG__ = null }
          }
        }
      }, [phase, lib, instances, lines, showTrades, tradeRun, tradeLegs, tradeData, gears, symbol, freq, limit, viewEnd, year, notice, meta, barStat, uiPrefs, replay])

      /* ---- 交互 ---- */
      const applySymbol = useCallback((raw) => {
        if (replayRef.current !== null && replayRef.current.active === true) {
          setNotice('演练进行中：标的已锁定，结束或退出演练后再切换。')
          return
        }
        const next = String(raw || '').trim().toUpperCase()
        if (!/^[A-Z0-9]{2,24}$/.test(next)) {
          setError({ message: `标的要形如 BTCUSDT（2~24 位大写字母数字），收到 "${raw}"`, code: 'bad_symbol' })
          return
        }
        setSymbolDraft(next)
        setSymbol(next)
      }, [])

      /* ---- 指标实例操作 ---- */
      const addVariant = useCallback((variant) => {
        // 同一变体只留一个实例（重复加会白占一个副图，还把主图挤小）。
        const existing = instancesRef.current.find((x) => x.id === variant.id)
        if (existing !== undefined) {
          setPickerOpen(false)
          setPickerQuery('')
          setSettingsPane(existing.iid)
          setNotice(`「${variant.label || variant.id}」已在图里，直接打开它的设置。`)
          return
        }
        if (variant.kind === 'pane') {
          const paneCount = instancesRef.current.filter((x) => {
            const v = variantOf(x.id)
            return v !== null && v.kind === 'pane'
          }).length
          if (paneCount >= MAX_PANES) {
            setNotice(`副图最多 ${MAX_PANES} 个（当前 ${paneCount} 个）。先在 ⚙ 里移除一个，再加新的。`)
            return
          }
        }
        const iid = makeIid()
        const seeded = seedLines(variant, iid)
        setInstances((prev) => prev.concat([{ iid, id: variant.id, params: {} }]))
        if (seeded.length > 0) setLines((ls) => ls.concat(seeded))
        setPickerOpen(false)
        setPickerQuery('')
      }, [variantOf])

      const removeInstance = useCallback((iid) => {
        setInstances((prev) => prev.filter((x) => x.iid !== iid))
        setLines((prev) => prev.filter((l) => l.pane !== iid))
        setSettingsPane((prev) => (prev === iid ? null : prev))
      }, [])

      const setParam = useCallback((iid, key, value) => {
        setInstances((prev) => prev.map((x) => (x.iid === iid ? { ...x, params: { ...x.params, [key]: value } } : x)))
      }, [])

      const resetParams = useCallback((iid) => {
        setInstances((prev) => prev.map((x) => (x.iid === iid ? { ...x, params: {} } : x)))
        setParamRev((n) => n + 1)
      }, [])

      /* ---- 边界线操作 ---- */
      const addLine = useCallback((pane) => {
        const chart = chartRef.current
        let value = 0
        try {
          const list = chart !== null && typeof chart.getDataList === 'function' ? chart.getDataList() : []
          const last = list.length > 0 ? list[list.length - 1] : null
          if (pane === 'main' && last !== null && Number.isFinite(last.close)) value = Math.round(last.close * 1000) / 1000
        } catch { /* 忽略 */ }
        setLines((prev) => prev.concat([{
          lid: makeIid(),
          pane,
          value,
          label: '',
          color: '#f5c542',
          dashed: true,
        }]))
      }, [])

      const patchLine = useCallback((lid, patch) => {
        setLines((prev) => prev.map((l) => (l.lid === lid ? { ...l, ...patch } : l)))
      }, [])

      const removeLine = useCallback((lid) => {
        setLines((prev) => prev.filter((l) => l.lid !== lid))
      }, [])

      /* ---- 回测 run 选择 ---- */
      const openRuns = useCallback(() => {
        if (replayRef.current !== null && replayRef.current.active === true) {
          setNotice('演练进行中：先结束演练，再看回测成交点。')
          return
        }
        setRunsOpen(true)
        setRunsPhase('loading')
        setRunsError(null)
        void apiGet('runs', { market: 'crypto', limit: 120 })
          .then((data) => {
            setRunList(Array.isArray(data.runs) ? data.runs : [])
            setRunsPhase('ready')
          })
          .catch((e) => {
            setRunsError(String((e && e.message) || e))
            setRunsPhase('error')
          })
      }, [])

      const jumpToRun = useCallback((run) => {
        const endMs = parseUtcMs(run && run.end)
        if (!Number.isFinite(endMs)) {
          setNotice('这次 run 没有可解析的 end 日期，无法跳到回测时段。')
          return
        }
        // 跳回测时段 = 退出年度视图（否则「只看某年」的窗口会盖掉 run 的时段），并恢复年度前的周期/根数。
        if (year !== null) {
          const prev = preYearRef.current
          preYearRef.current = null
          setYear(null)
          if (prev !== null) { setFreq(prev.freq); setLimit(prev.limit) }
        }
        // run.end 是回测最后一天（含）⇒ 窗口右端取次日 00:00 UTC，保证末日 bar 在窗口内。
        setViewEnd(endMs + 86400000)
        setNotice(`已跳到回测时段 ${String(run.start || '?')} → ${String(run.end)}（UTC）；点「回到最新」返回。`)
      }, [year])

      const pickRun = useCallback((run) => {
        setTradeRun({ strategy: run.strategy, runId: run.runId })
        setShowTrades(true)
        setRunsOpen(false)
        jumpToRun(run)
      }, [jumpToRun])

      const clearTrades = useCallback(() => {
        setTradeRun(null)
        setTradeData(null)
        setTradeLegs([])
        setShowTrades(false)
        setNotice('已清除成交点。')
      }, [])

      /* ---- 年度视图：只把窗口收到某个 UTC 年（窗右端 = 次年 1/1） ---- */
      const yearBars = (y, ms) => {
        const span = Math.max(1, Number(ms) || 3600000)
        const start = Date.UTC(y, 0, 1)
        const end = Math.min(Date.UTC(y + 1, 0, 1), Date.now())
        return Math.max(1, Math.ceil((end - start) / span))
      }
      const yearOptions = useMemo(() => {
        const cur = new Date().getUTCFullYear()
        const out = []
        for (let y = cur; y >= 2019; y--) out.push(y)
        return out
      }, [])
      const freqMetaOf = (id) => freqs.find((f) => f.id === id) || FALLBACK_FREQS.find((f) => f.id === id) || FALLBACK_FREQS[4]
      const applyYear = useCallback((y) => {
        if (replayRef.current !== null && replayRef.current.active === true) {
          setNotice('演练进行中：窗口已锁定，结束或退出演练后再切换年度。')
          return
        }
        if (y === null) {
          setYear(null)
          setViewEnd(null)
          const prev = preYearRef.current
          preYearRef.current = null
          if (prev !== null) { setFreq(prev.freq); setLimit(prev.limit) }
          setNotice('已回到最新（全部年度）。')
          return
        }
        if (year === null) preYearRef.current = { freq, limit }
        const f = freqMetaOf('1d')
        const bars = yearBars(y, f.ms)
        setYear(y)
        setFreq('1d')
        setLimit(Math.min(MAX_LIMIT, Math.max(20, bars)))
        setViewEnd(Date.UTC(y + 1, 0, 1))
        setNotice(`只看 ${y} 年：日线 ${bars} 根（UTC）；可换周期，点「全部」回到最新。`)
      }, [freq, limit, year, freqs])
      const changeFreq = useCallback((next) => {
        if (replayRef.current !== null && replayRef.current.active === true) {
          setNotice('演练进行中：周期已锁定，结束或退出演练后再切换。')
          return
        }
        setFreq(next)
        if (year === null) return
        const f = freqMetaOf(next)
        const bars = yearBars(year, f.ms)
        if (bars > MAX_LIMIT) {
          setLimit(MAX_LIMIT)
          setNotice(`${year} 年用 ${f.label} 约 ${bars} 根，超过单屏上限 ${MAX_LIMIT}，只显示年末一段；看全年请切日线。`)
        } else {
          setLimit(Math.max(20, bars))
          setNotice(`只看 ${year} 年：${f.label} ${bars} 根（UTC）。`)
        }
      }, [year, freqs])

      /* ------------------------------------------------------------ 演练（回放） */
      const replayActive = replay !== null && replay.active === true && replay.status === 'running'

      /** 把「已揭示的前 idx+1 根」塞进图里（演练开始 / 图被重建时用）。 */
      const applyReplayToChart = useCallback((rep) => {
        const chart = chartRef.current
        if (chart === null || rep === null) return false
        try {
          const store = typeof chart.getChartStore === 'function' ? chart.getChartStore() : null
          if (store === null || typeof store._addData !== 'function') return false
          const subset = rep.bars.slice(0, rep.idx + 1)
          store._addData(subset, 'init')
          try { chart.scrollToDataIndex(subset.length - 1) } catch { /* 忽略 */ }
          return true
        } catch {
          return false
        }
      }, [])

      const finishReplay = useCallback((rep, reason) => {
        if (rep === null) return
        setReplay({ ...rep, active: false, status: 'ended', endReason: reason })
        setReplayEndOpen(true)
        setNotice(reason === 'blown'
          ? '演练结束：账户已爆仓（权益归零 / 保证金不足）。'
          : reason === 'data_end'
            ? '演练结束：已到本次载入数据的最后一根（可换更晚的日期重开）。'
            : '演练结束：你主动点了结束。')
      }, [])

      /** 手动结束 / 数据到头时，把还开着的仓位按**当前根收盘**结掉（记一笔 reason='close'）。 */
      const settleOpenAtClose = useCallback((rep, atIdx) => {
        if (rep === null || rep.pos === null) return rep
        const i = Number.isInteger(atIdx) ? atIdx : rep.idx
        const bar = rep.bars[i]
        if (bar === undefined) return rep
        const pos = rep.pos
        const exit = bar.close
        const gross = (exit - pos.entry) * pos.size * (pos.side === 'long' ? 1 : -1)
        // 单笔净盈亏 = 价差 − 双边手续费；现金里从未预扣过开仓费，故这里一次结清。
        const exitFee = Math.abs(exit * pos.size) * REPLAY_FEE_RATE
        const pnl = gross - pos.openFee - exitFee
        const cash = rep.cash + pnl
        const trades = rep.trades.concat([{
          ...pos, exitTime: bar.timestamp, exit, pnl, exitFee, exitIdx: i, reason: 'close',
        }])
        const marks = rep.marks.concat([{
          ms: bar.timestamp,
          letter: pos.side === 'long' ? 'S' : 'B',
          price: pos.side === 'long' ? bar.high : bar.low,
        }])
        setReplayMarksCache(marks)
        return { ...rep, idx: i, cash, equity: cash, pos: null, trades, marks }
      }, [])

      const startReplayAt = useCallback(async (dateText) => {
        if (replayStartBusy) return
        if (phase !== 'ready') { setReplayStartErr('图还没准备好，等 K 线出来再开始。'); return }
        const startMs = replayDateMs(dateText)
        if (!Number.isFinite(startMs)) { setReplayStartErr('请选择开始日期（UTC，形如 2025-11-01）。'); return }
        const f = freqMetaOf(freq)
        const barMs = Number(f.ms) > 0 ? Number(f.ms) : 0
        if (barMs === 0) { setReplayStartErr('当前周期没有可用的毫秒宽度。'); return }
        setReplayStartBusy(true)
        setReplayStartErr(null)
        try {
          // end 是排他上界。留一半数据池给「开始日之前的历史」、一半给「未来」：
          // 图上先显示历史 + 开始日第一根，未来部分藏在内存里逐根揭示。
          const half = Math.max(2, Math.floor(MAX_LIMIT / 2))
          const endMs = Math.min(Date.now() + barMs, startMs + half * barMs)
          const d = await apiGet('kline', {
            market: 'crypto', symbol, freq, limit: MAX_LIMIT,
            end: fmtUtcParam(endMs),
          })
          const bars = toKLineBars(d.bars)
          if (bars.length === 0 || bars[0].timestamp > startMs + barMs) {
            setReplayStartErr('这一天早于本库最早 K 线（或该日无数据）；换日期或周期再试。')
            return
          }
          let idx = -1
          for (let i = 0; i < bars.length; i++) {
            if (bars[i].timestamp >= startMs) { idx = i; break }
          }
          if (idx < 0) { setReplayStartErr('这一天（UTC）之后没有 K 线；换日期或周期再试。'); return }
          if (bars.length - idx < 2) { setReplayStartErr('该日之后只有 1 根 K 线，不足以演练。'); return }
          const next = {
            active: true,
            status: 'running',
            endReason: null,
            symbol,
            freq,
            freqMs: barMs,
            startDate: fmtUtcParam(startMs).slice(0, 10),
            bars,
            idx,
            startIdx: idx,
            cash: REPLAY_START_EQUITY,
            equity: REPLAY_START_EQUITY,
            unreal: 0,
            curve: [REPLAY_START_EQUITY],
            pos: null,
            trades: [],
            marks: [],
            showMarks: true,
            extending: false,
            // 只有窗口右端顶到「现在」才算没有未来；早期窗口 bars 不足 1500 是历史起点，不是数据末端。
            barsEnded: endMs >= Date.now() - barMs,
          }
          setReplayMarksCache([])
          setReplay(next)
          setReplayEndOpen(false)
          setReplayStartOpen(false)
          setShowTrades(false) // 演练时先隐藏回测成交点，避免两套标记混在一起
          const ok = applyReplayToChart(next)
          if (!ok) { setReplayStartErr('图还没建好（没有 chart 实例）；等一秒再点开始。'); setReplay(null); return }
          setMeta({
            ...(d.meta || {}),
            count: idx + 1,
            firstIso: fmtUtcParam(bars[0].timestamp),
            lastIso: fmtUtcParam(bars[idx].timestamp),
            source: (d.meta && d.meta.source) || d.source || '演练',
            cached: false,
          })
          setBarStat(barStatsOf(bars, idx))
          setNotice(`演练开始：${fmtUtc(bars[idx].timestamp, true)}（UTC）起，逐根前进；每次动作都在下一根开盘成交。`)
        } catch (e) {
          setReplayStartErr(String((e && e.message) || e))
        } finally {
          setReplayStartBusy(false)
        }
      }, [replayStartBusy, phase, symbol, freq, freqs, applyReplayToChart])

      const startReplay = useCallback(() => { void startReplayAt(replayDate) }, [startReplayAt, replayDate])

      const restartReplay = useCallback(() => {
        const cur = replayRef.current
        if (cur === null) return
        setReplayEndOpen(false)
        setReplayDate(cur.startDate || fmtUtcParam(cur.bars[cur.startIdx].timestamp).slice(0, 10))
        void startReplayAt(cur.startDate || fmtUtcParam(cur.bars[cur.startIdx].timestamp).slice(0, 10))
      }, [startReplayAt])

      /**
       * 按需加载下一段「未来」K 线（只进内存，不揭示）：
       * 剩余不足时由 replayAct 触发；到数据末端把 barsEnded 置真。
       */
      const extendReplay = useCallback(async () => {
        const cur = replayRef.current
        if (cur === null || cur.active !== true || cur.status !== 'running') return
        if (cur.extending === true || cur.barsEnded === true) return
        const barMs = Number(cur.freqMs) || 0
        if (barMs <= 0 || cur.bars.length === 0) return
        const lastTs = cur.bars[cur.bars.length - 1].timestamp
        const endMs = Math.min(Date.now() + barMs, lastTs + MAX_LIMIT * barMs)
        setReplay((r) => (r !== null && r.active === true ? { ...r, extending: true } : r))
        try {
          const d = await apiGet('kline', {
            market: 'crypto', symbol: cur.symbol, freq: cur.freq, limit: MAX_LIMIT,
            end: fmtUtcParam(endMs),
          })
          const got = toKLineBars(d.bars).filter((b) => b.timestamp > lastTs)
          const latest = replayRef.current
          if (latest === null || latest.active !== true) return
          if (got.length === 0) {
            setReplay({ ...latest, extending: false, barsEnded: true })
            setNotice('已到数据末端：之后没有更新的 K 线，再前进就会结束演练。')
            return
          }
          const cappedNow = endMs >= Date.now() - barMs
          setReplay({ ...latest, bars: latest.bars.concat(got), extending: false, barsEnded: cappedNow && got.length < MAX_LIMIT })
        } catch (e) {
          const latest = replayRef.current
          if (latest !== null && latest.active === true) setReplay({ ...latest, extending: false })
          setNotice('加载下一段 K 线失败：' + String((e && e.message) || e) + '；稍后可再试。')
        }
      }, [])

      /**
       * 执行一次动作并揭示下一根：
       *  - 判断在当前根收盘做 → 下一根开盘成交；
       *  - 成交后按该根收盘 mark-to-market（权益按收盘计）；
       *  - 强平用该根 high/low 判（含上下影线），逐仓损失上限 = 保证金。
       */
      const replayAct = useCallback((action) => {
        const cur = replayRef.current
        const chart = chartRef.current
        if (cur === null || cur.active !== true || cur.status !== 'running' || chart === null) return
        const nextIdx = cur.idx + 1
        if (nextIdx >= cur.bars.length) {
          if (cur.barsEnded !== true) {
            setNotice('正在加载下一段 K 线，稍后再点一次。')
            void extendReplay()
            return
          }
          finishReplay(settleOpenAtClose(cur, cur.idx), 'data_end')
          return
        }
        const bar = cur.bars[nextIdx]
        const feeOf = (notional) => Math.abs(Number(notional) || 0) * REPLAY_FEE_RATE
        let cash = cur.cash
        let pos = cur.pos
        const trades = cur.trades.slice()
        const marks = cur.marks.slice()

        if (action === 'close' && pos !== null) {
          const exit = bar.open
          const gross = (exit - pos.entry) * pos.size * (pos.side === 'long' ? 1 : -1)
          const exitFee = feeOf(exit * pos.size)
          const pnl = gross - pos.openFee - exitFee
          cash += pnl
          trades.push({ ...pos, exitTime: bar.timestamp, exit, pnl, exitFee, exitIdx: nextIdx, reason: 'close' })
          marks.push({
            ms: bar.timestamp,
            letter: pos.side === 'long' ? 'S' : 'B',
            price: pos.side === 'long' ? bar.high : bar.low,
          })
          pos = null
        } else if ((action === 'openLong' || action === 'openShort') && pos === null) {
          if (cash < REPLAY_MARGIN + feeOf(REPLAY_MARGIN * REPLAY_LEVERAGE)) {
            setNotice(`可用权益 ${fmtNum(cash, 2)} USDT 不足 ${REPLAY_MARGIN} USDT 保证金 + 手续费，无法开仓。`)
            return
          }
          const side = action === 'openLong' ? 'long' : 'short'
          const entry = bar.open
          const notional = REPLAY_MARGIN * REPLAY_LEVERAGE
          const size = notional / entry
          const openFee = feeOf(notional)
          // 开仓手续费不在这里扣现金：统一在平仓/强平时从盈亏里结算，
          // 这样单笔 pnl 就是含双边手续费的净盈亏，现金也不会重复扣。
          pos = {
            side, entry, size, margin: REPLAY_MARGIN,
            entryTime: bar.timestamp, entryIdx: nextIdx, openFee,
            liq: replayLiqPrice(side, entry, REPLAY_LEVERAGE),
          }
          marks.push({
            ms: bar.timestamp,
            letter: side === 'long' ? 'B' : 'S',
            price: side === 'long' ? bar.low : bar.high,
          })
        }

        // 强平：同根影线打到强平价即出场（先成交再判 —— 开仓当根也算）。
        if (pos !== null) {
          const hit = pos.side === 'long' ? bar.low <= pos.liq : bar.high >= pos.liq
          if (hit) {
            const pnl = -(pos.margin + pos.openFee)
            cash += pnl
            trades.push({ ...pos, exitTime: bar.timestamp, exit: pos.liq, pnl, exitIdx: nextIdx, reason: 'liquidated' })
            marks.push({ ms: bar.timestamp, letter: pos.side === 'long' ? 'S' : 'B', price: pos.liq })
            setNotice('强平：' + (pos.side === 'long' ? '多单' : '空单') + ' ' + fmtNum(pos.entry, 4) + ' → ' + fmtNum(pos.liq, 4) + '（' + (pos.side === 'long' ? '-' : '+') + (100 / REPLAY_LEVERAGE).toFixed(1) + '%），亏损 ' + fmtMoney(pos.margin + pos.openFee) + ' USDT')
            pos = null
          }
        }

        let unreal = 0
        if (pos !== null) {
          unreal = (bar.close - pos.entry) * pos.size * (pos.side === 'long' ? 1 : -1) - pos.openFee - feeOf(bar.close * pos.size)
        }
        const equity = cash + unreal
        const curve = (Array.isArray(cur.curve) ? cur.curve : [REPLAY_START_EQUITY]).concat([equity])
        const next = { ...cur, idx: nextIdx, cash, equity, unreal, curve, pos, trades, marks }
        setReplayMarksCache(marks)
        setReplay(next)
        try {
          const store = typeof chart.getChartStore === 'function' ? chart.getChartStore() : null
          if (store !== null && typeof store._addData === 'function') store._addData(bar, 'update')
          chart.scrollToDataIndex(nextIdx)
        } catch { /* 揭示失败也不阻断记账 */ }
        setBarStat(barStatsOf(cur.bars, nextIdx))
        setMeta((prev) => (prev === null ? prev : { ...prev, count: nextIdx + 1, lastIso: fmtUtcParam(bar.timestamp) }))

        if (pos === null && (cash <= 0 || cash < REPLAY_MARGIN + feeOf(REPLAY_MARGIN * REPLAY_LEVERAGE))) finishReplay(next, 'blown')
        else if (equity <= 0) finishReplay(settleOpenAtClose(next, nextIdx), 'blown')
        else if (next.bars.length - (nextIdx + 1) < 60 && next.barsEnded !== true) void extendReplay()
      }, [finishReplay, settleOpenAtClose, extendReplay])

      const endReplay = useCallback(() => {
        const cur = replayRef.current
        if (cur === null || cur.status !== 'running') return
        finishReplay(settleOpenAtClose(cur, cur.idx), 'manual')
      }, [finishReplay, settleOpenAtClose])

      const exitReplay = useCallback(() => {
        setReplay(null)
        setReplayMarksCache([])
        setReplayEndOpen(false)
        setReplayStartOpen(false)
        setShowTrades(tradeRun !== null)
        setNotice('已退出演练，回到常规看板。')
        setReloadSeq((n) => n + 1)
      }, [tradeRun])

      const replayStats = useMemo(() => {
        if (replay === null) return null
        const closed = replay.trades
        const n = closed.length
        const wins = closed.filter((t) => t.pnl > 0)
        const losses = closed.filter((t) => t.pnl < 0)
        const pnlSum = closed.reduce((s, t) => s + t.pnl, 0)
        const winSum = wins.reduce((s, t) => s + t.pnl, 0)
        const lossSum = losses.reduce((s, t) => s + t.pnl, 0)
        const maxWin = closed.reduce((m, t) => Math.max(m, t.pnl), 0)
        const maxLoss = closed.reduce((m, t) => Math.min(m, t.pnl), 0)
        const liquidated = closed.filter((t) => t.reason === 'liquidated').length
        const openFees = closed.reduce((s, t) => s + (Number(t.openFee) || 0), 0)
        const exitFees = closed.reduce((s, t) => s + (Number(t.exitFee) || 0), 0)
        const longCount = closed.filter((t) => t.side === 'long').length
        const shortCount = closed.filter((t) => t.side === 'short').length
        const holdBars = closed.length === 0 ? 0 : closed.reduce((s, t) => s + Math.max(0, (t.exitIdx - t.entryIdx) + 1), 0) / closed.length
        let streak = 0
        let maxStreak = 0
        for (const t of closed) {
          if (t.pnl < 0) { streak += 1; maxStreak = Math.max(maxStreak, streak) } else streak = 0
        }
        // 权益曲线最大回撤：用每一步的权益（不是只看已平仓）。
        const curve = Array.isArray(replay.curve) && replay.curve.length > 0 ? replay.curve : [REPLAY_START_EQUITY, replay.equity]
        let peak = curve[0]
        let maxDD = 0
        for (const v of curve) {
          if (v > peak) peak = v
          if (peak > 0) maxDD = Math.min(maxDD, (v / peak - 1) * 100)
        }
        return {
          n, wins: wins.length, losses: losses.length, liquidated,
          winRate: n === 0 ? 0 : (wins.length / n) * 100,
          pnlSum,
          avg: n === 0 ? 0 : pnlSum / n,
          avgWin: wins.length === 0 ? 0 : winSum / wins.length,
          avgLoss: losses.length === 0 ? 0 : lossSum / losses.length,
          profitFactor: lossSum === 0 ? (winSum > 0 ? Infinity : 0) : winSum / Math.abs(lossSum),
          maxWin,
          maxLoss,
          fees: openFees + exitFees,
          longCount, shortCount,
          holdBars,
          maxConsecLoss: maxStreak,
          maxDD,
          finalEquity: replay.equity,
          total: replay.equity - REPLAY_START_EQUITY,
          returnPct: ((replay.equity - REPLAY_START_EQUITY) / REPLAY_START_EQUITY) * 100,
        }
      }, [replay])

      /** 把成交记录导出成 CSV（带 BOM，Excel 打开中文不乱码）。 */
      const exportReplay = useCallback(() => {
        const rep = replayRef.current
        if (rep === null || rep.trades.length === 0) { setNotice('还没有已平仓成交，无法导出。'); return }
        const cell = (v) => {
          const s = String(v === undefined || v === null ? '' : v)
          return /[",\r\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s
        }
        const rows = [['方向', '开仓时间(UTC)', '开仓价', '数量', '平仓时间(UTC)', '平仓价', '手续费(USDT)', '盈亏(USDT)', '持仓根数', '原因']]
        for (const t of rep.trades) {
          const fee = (Number(t.openFee) || 0) + (Number(t.exitFee) || 0)
          rows.push([
            t.side === 'long' ? '多' : '空',
            fmtUtcParam(t.entryTime), fmtNum(t.entry, 6), fmtNum(t.size, 8),
            fmtUtcParam(t.exitTime), fmtNum(t.exit, 6), fmtMoney(fee), fmtMoney(t.pnl),
            String(Math.max(0, (t.exitIdx - t.entryIdx) + 1)),
            t.reason === 'liquidated' ? '强平' : '平仓',
          ])
        }
        const text = '\ufeff' + rows.map((r) => r.map(cell).join(',')).join('\r\n')
        const stamp = fmtUtcParam(rep.bars[rep.idx].timestamp).replace(/[-: ]/g, '').slice(0, 12)
        const blob = new Blob([text], { type: 'text/csv;charset=utf-8' })
        const a = document.createElement('a')
        a.href = URL.createObjectURL(blob)
        a.download = `演练成交_${rep.symbol}_${stamp}.csv`
        document.body.appendChild(a)
        a.click()
        setTimeout(() => { try { URL.revokeObjectURL(a.href); a.remove() } catch { /* 忽略 */ } }, 1000)
        setNotice(`已导出 ${rep.trades.length} 笔成交（CSV）。`)
      }, [])

      /* 演练快捷键：1 开多 / 2 开空 / 3 平仓 / 空格或回车 略过（输入框内不抢键）。 */
      useEffect(() => {
        if (replay === null || replay.active !== true || replay.status !== 'running') return undefined
        const onKey = (e) => {
          if (e.ctrlKey || e.metaKey || e.altKey) return
          const t = e.target
          const tag = t !== null && t !== undefined ? String(t.tagName || '').toUpperCase() : ''
          if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || (t !== null && t.isContentEditable === true)) return
          if (e.key === '1') { e.preventDefault(); replayAct('openLong') }
          else if (e.key === '2') { e.preventDefault(); replayAct('openShort') }
          else if (e.key === '3') { e.preventDefault(); replayAct('close') }
          else if (e.key === ' ' || e.key === 'Enter') { e.preventDefault(); replayAct('skip') }
        }
        window.addEventListener('keydown', onKey)
        return () => window.removeEventListener('keydown', onKey)
      }, [replay, replayAct])

      const freqLabel = (freqs.find((f) => f.id === freq) || {}).label || freq
      const disabledMarkets = markets.filter((m) => m.enabled === false)

      /** 副图/主图清单（齿轮定位失败时的 rail 也用它）。 */
      const paneList = useMemo(() => {
        const list = [{ key: 'main', label: '主图' }]
        for (const inst of instances) {
          const variant = variantOf(inst.id)
          if (variant !== null && variant.kind === 'pane') list.push({ key: inst.iid, label: variant.label || inst.id })
        }
        return list
      }, [instances, variantOf])

      const palette = readPalette(hostRef.current || (typeof document !== 'undefined' ? document.body : null))
      const panelBg = palette.bg
      const panelFg = palette.text
      const panelLine = palette.line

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
      if (notice !== null) {
        banners.push(h('div', { key: 'notice', className: 'cb-banner ok', 'data-cb-notice': 'ok' }, [
          h('span', { key: 'm' }, notice),
          h('button', { key: 'x', type: 'button', className: 'cb-btn sm', onClick: () => setNotice(null) }, '知道了'),
        ]))
      }
      if (disabledMarkets.length > 0 && uiPrefs.hideMarketNotice !== true) {
        banners.push(h('div', { key: 'mk', className: 'cb-banner warn row', 'data-cb-market-notice': 'open' }, [
          h('span', { key: 'm', className: 'cb-banner-text' },
            '本版只接通加密：' + disabledMarkets.map((m) => m.label + '（' + (m.reason || '') + '）').join('；')),
          h('button', {
            key: 'x',
            type: 'button',
            className: 'cb-btn sm',
            'data-cb-hide-market': '1',
            title: '隐藏这条说明（可从工具栏「仅加密说明」再打开）',
            onClick: () => patchUiPrefs({ hideMarketNotice: true }),
          }, '隐藏'),
        ]))
      }
      if (libError !== null) {
        banners.push(h('div', { key: 'lib', className: 'cb-banner err' }, [
          h('b', { key: 'b' }, '指标库未载入：'),
          libError,
          h('code', { key: 'c', style: { marginLeft: '6px' } }, 'node tools/build-indicator-chunk.mjs'),
        ]))
      } else if (libStatus !== null && libStatus.stale === true) {
        banners.push(h('div', { key: 'stale', className: 'cb-banner err' }, [
          h('b', { key: 'b' }, '指标库已更新，但页面用的是旧构建：'),
          '源码 ' + String((libStatus.source && libStatus.source.hash) || '?').slice(0, 12) + '… ≠ 构建 ' + String((libStatus.built && libStatus.built.sourceHash) || '缺失').slice(0, 12) + '…',
          h('div', { key: 'c', style: { marginTop: '2px' } }, [
            '在 apps/dsh_chart_board 下跑 ',
            h('code', { key: 'cc' }, 'node tools/build-indicator-chunk.mjs'),
            '，再刷新页面（bundle 是 junction，不用重装）。',
          ]),
        ]))
      }
      if (tradePhase === 'error' && tradeError !== null) {
        banners.push(h('div', { key: 'tr', className: 'cb-banner err' },
          '成交点载入失败（' + tradeError.code + '）：' + tradeError.message + '（可在「成交点」里重新选择 run）'))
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
        errorRef.current = null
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

      /* ---- 齿轮层（每个 pane 左侧数值行旁一个「⚙ 设置」） ---- */
      const gearNodes = gears.map((g) => h('button', {
        key: g.key,
        type: 'button',
        className: 'cb-gear',
        'data-cb-gear': g.key,
        // 每个图左上角数值行旁：画布让出 34px 左侧檐，（几乎）与数值同一行；不压任何文字。
        style: { top: Math.max(2, g.top + 2) + 'px' },
        title: '设置：' + g.label + '（参数 / 边界线）',
        'aria-label': '设置 ' + g.label,
        onClick: () => setSettingsPane(g.key),
      }, '⚙ 设置'))
      const showRail = gears.length < paneList.length

      /* ---- 抽屉：当前 pane 的设置 ---- */
      /**
       * 参数输入：**纯手输文本框**（不用 number input，避免滚轮/上下箭头误改）。
       * 浮点参数精确到 0.001；窗口类（type='int'）只收整数。
       * 输入过程中只要当前文本是合法且界内的数就即时生效；失焦/回车再做取整、夹取与回显规范化。
       */
      const commitParam = (inst, variant, p, input, finalize) => {
        const cur = resolvedParams(variant, inst)[p.key]
        const fallback = cur === undefined ? (p.default === undefined ? '' : String(p.default)) : String(cur)
        const raw = String(input.value === undefined || input.value === null ? '' : input.value).trim()
        const isInt = p.type === 'int'
        const lo = Number(p.min)
        const hi = Number(p.max)
        if (raw === '') {
          if (finalize) input.value = fallback
          return
        }
        const num = Number(raw)
        if (!Number.isFinite(num) || (isInt && !Number.isInteger(num))) {
          if (finalize) input.value = fallback
          return
        }
        if (!finalize && (num < lo || num > hi)) return
        const clamped = Math.min(hi, Math.max(lo, isInt ? Math.round(num) : Math.round(num * 1000) / 1000))
        if (finalize) input.value = isInt ? String(clamped) : String(Number(clamped.toFixed(3)))
        if (clamped !== cur) setParam(inst.iid, p.key, clamped)
      }

      const renderParamFields = (inst, variant) => (variant.params || []).map((p) => {
        const value = resolvedParams(variant, inst)[p.key]
        return h('label', { key: p.key, className: 'cb-field' }, [
          h('span', { key: 'l', className: 'cb-field-label' }, [
            h('span', { key: 'n' }, p.label || p.key),
            h('span', { key: 'r', className: 'cb-num' },
              (p.type === 'int' ? '整数' : '三位小数') + ' [' + String(p.min) + ', ' + String(p.max) + ']'),
          ]),
          h('input', {
            key: 'i:' + inst.iid + ':' + paramRev,
            className: 'cb-input num',
            type: 'text',
            inputMode: 'decimal',
            autoComplete: 'off',
            spellCheck: false,
            defaultValue: String(value),
            'data-param': p.key,
            title: p.type === 'int' ? '手输整数；滚轮不会改值' : '手输，精确到 0.001；滚轮不会改值',
            onInput: (event) => commitParam(inst, variant, p, event.target, false),
            onBlur: (event) => commitParam(inst, variant, p, event.target, true),
            onKeyDown: (event) => {
              if (event.key === 'Enter') {
                event.preventDefault()
                commitParam(inst, variant, p, event.currentTarget, true)
                event.currentTarget.blur()
              }
            },
          }),
        ])
      })

      const renderLineEditor = (paneKey) => {
        const mine = lines.filter((l) => l.pane === paneKey)
        return h('div', { className: 'cb-sect' }, [
          h('div', { key: 't', className: 'cb-sect-title' }, [
            h('span', { key: 's' }, '边界线（' + mine.length + '）'),
            h('button', { key: 'a', type: 'button', className: 'cb-btn sm', onClick: () => addLine(paneKey) }, '+ 加一条'),
          ]),
          mine.length === 0
            ? h('div', { key: 'e', className: 'cb-hint' }, '还没有边界线。加一条后可改数值、标签、颜色与虚实。')
            : mine.map((l) => h('div', { key: l.lid, className: 'cb-line-row' }, [
              h('input', {
                key: 'v',
                className: 'cb-input num',
                type: 'text',
                inputMode: 'decimal',
                autoComplete: 'off',
                spellCheck: false,
                defaultValue: String(l.value),
                'data-line-value': l.lid,
                title: '手输价格，精确到 0.001；滚轮不会改值',
                onInput: (event) => {
                  const raw = String(event.target.value || '').trim()
                  const n = Number(raw)
                  if (raw === '' || !Number.isFinite(n)) return
                  const v = Math.round(n * 1000) / 1000
                  if (v !== l.value) patchLine(l.lid, { value: v })
                },
                onBlur: (event) => {
                  const raw = String(event.target.value || '').trim()
                  const n = Number(raw)
                  event.target.value = raw === '' || !Number.isFinite(n)
                    ? String(l.value)
                    : String(Math.round(n * 1000) / 1000)
                },
                onKeyDown: (event) => {
                  if (event.key === 'Enter') { event.preventDefault(); event.currentTarget.blur() }
                },
              }),
              h('input', {
                key: 'lb',
                className: 'cb-input',
                type: 'text',
                placeholder: '标签',
                value: l.label,
                onChange: (event) => patchLine(l.lid, { label: event.target.value }),
              }),
              h('input', {
                key: 'c',
                type: 'color',
                value: l.color,
                style: { width: '26px', height: '24px', padding: '0', border: '0', background: 'transparent' },
                onChange: (event) => patchLine(l.lid, { color: event.target.value }),
              }),
              h('button', {
                key: 'd',
                type: 'button',
                className: 'cb-btn sm',
                title: l.dashed ? '当前虚线（点击变实线）' : '当前实线（点击变虚线）',
                onClick: () => patchLine(l.lid, { dashed: !l.dashed }),
              }, l.dashed ? '┄' : '—'),
              h('button', { key: 'x', type: 'button', className: 'cb-btn sm', title: '删除这条线', onClick: () => removeLine(l.lid) }, '×'),
            ])),
        ])
      }

      const settingsVariant = settingsPane === null || settingsPane === 'main' ? null : variantOf((instances.find((x) => x.iid === settingsPane) || {}).id)
      const settingsInst = settingsPane === null ? null : instances.find((x) => x.iid === settingsPane) || null
      const mainOverlays = instances.filter((inst) => {
        const v = variantOf(inst.id)
        return v !== null && v.kind === 'overlay'
      })

      const drawer = settingsPane === null ? null : h('div', {
        className: 'cb-drawer',
        'data-cb-drawer': settingsPane === 'main' ? 'main' : 'pane',
        style: { background: panelBg, color: panelFg, borderColor: panelLine },
      }, [
        h('div', { key: 'h', className: 'cb-drawer-head' }, [
          h('span', { key: 't' }, settingsPane === 'main' ? '主图设置（蜡烛 + 叠加指标）' : ('设置：' + String((settingsVariant && settingsVariant.label) || '指标'))),
          h('button', { key: 'x', type: 'button', className: 'cb-btn sm', onClick: () => setSettingsPane(null) }, '关闭'),
        ]),
        h('div', { key: 'b', className: 'cb-drawer-body', style: { color: panelFg } }, settingsPane === 'main'
          ? [
            h('div', { key: 'ov', className: 'cb-sect' }, [
              h('div', { key: 't', className: 'cb-sect-title' }, '主图叠加指标（' + mainOverlays.length + '）'),
              mainOverlays.length === 0
                ? h('div', { key: 'e', className: 'cb-hint' }, '没有叠加指标。到「指标库」里加 MA / EMA / BOLL 这类 kind=overlay 的指标。')
                : mainOverlays.map((inst) => {
                  const v = variantOf(inst.id)
                  return h('div', { key: inst.iid, className: 'cb-sect' }, [
                    h('div', { key: 't', className: 'cb-sect-title' }, [
                      h('span', { key: 's' }, String(v.label)),
                      h('button', { key: 'x', type: 'button', className: 'cb-btn sm', onClick: () => removeInstance(inst.iid) }, '移除'),
                    ]),
                    h('div', { key: 'h', className: 'cb-hint' }, String(v.description || '')),
                    h('div', { key: 'p', style: { display: 'flex', flexWrap: 'wrap', gap: '8px' } }, renderParamFields(inst, v)),
                  ])
                }),
            ]),
            renderLineEditor('main'),
            h('div', { key: 'tr', className: 'cb-sect' }, [
              h('div', { key: 't', className: 'cb-sect-title' }, [
                h('span', { key: 's' }, '回测成交点'),
                h('label', { key: 'sw', style: { display: 'flex', gap: '4px', alignItems: 'center', fontSize: '11px', fontWeight: '400' } }, [
                  h('input', {
                    key: 'i',
                    type: 'checkbox',
                    checked: showTrades,
                    onChange: (event) => setShowTrades(event.target.checked),
                  }),
                  '显示',
                ]),
              ]),
              tradeRun === null
                ? h('div', { key: 'e', className: 'cb-hint' }, '未导入。点「选择回测 run」把开/平仓点叠到 K 线上（▲开多 ▼开空 ●平仓，金色=盈利、灰色=亏损）。')
                : h('div', { key: 'run', className: 'cb-hint' }, [
                  h('div', { key: 'r' }, '当前：' + tradeRun.strategy + ' / ' + tradeRun.runId),
                  tradeData === null ? null : h('div', { key: 's' }, [
                    '往返 ' + tradeData.summary.roundTrips + ' · 盈 ' + tradeData.summary.win + ' / 亏 ' + tradeData.summary.loss +
                    ' · 合计 ' + fmtNum(tradeData.summary.pnlSum, 2) + ' · 本图腿 ' + tradeLegs.length,
                  ]),
                  tradePhase === 'loading' ? h('div', { key: 'l' }, '载入中…') : null,
                ]),
              h('div', { key: 'a', style: { display: 'flex', gap: '6px', flexWrap: 'wrap' } }, [
                h('button', { key: 'pick', type: 'button', className: 'cb-btn', onClick: openRuns }, '选择回测 run'),
                tradeRun === null ? null : h('button', { key: 'clr', type: 'button', className: 'cb-btn', onClick: clearTrades }, '清除成交点'),
              ]),
            ]),
          ]
          : (settingsInst === null || settingsVariant === null
            ? h('div', { key: 'gone', className: 'cb-hint' }, '这个指标已不存在。')
            : [
              h('div', { key: 'desc', className: 'cb-hint' }, String(settingsVariant.description || '')),
              h('div', { key: 'p', style: { display: 'flex', flexWrap: 'wrap', gap: '8px' } }, renderParamFields(settingsInst, settingsVariant)),
              h('div', { key: 'ops', style: { display: 'flex', gap: '6px' } }, [
                h('button', { key: 'r', type: 'button', className: 'cb-btn sm', onClick: () => resetParams(settingsInst.iid) }, '恢复默认参数'),
                h('button', { key: 'x', type: 'button', className: 'cb-btn sm', onClick: () => removeInstance(settingsInst.iid) }, '移除这个指标'),
              ]),
              renderLineEditor(settingsInst.iid),
            ])),
      ])

      /* ---- 指标库弹窗 ---- */
      const pickerVariants = useMemo(() => {
        if (libIndex === null) return []
        const q = pickerQuery.trim().toLowerCase()
        return libIndex.variants.filter((v) => q === '' ||
          String(v.id).toLowerCase().includes(q) ||
          String(v.label).toLowerCase().includes(q) ||
          String(v.familyLabel || '').toLowerCase().includes(q) ||
          String(v.description || '').toLowerCase().includes(q))
      }, [libIndex, pickerQuery])

      const pickerFamilies = useMemo(() => {
        const groups = new Map()
        for (const v of pickerVariants) {
          const key = v.market + '/' + v.family
          if (!groups.has(key)) groups.set(key, { key, label: v.familyLabel || v.family, market: v.market, variants: [] })
          groups.get(key).variants.push(v)
        }
        return Array.from(groups.values())
      }, [pickerVariants])

      const picker = pickerOpen ? h('div', { className: 'cb-mask', 'data-cb-picker': 'open', onMouseDown: (e) => { if (e.target === e.currentTarget) setPickerOpen(false) } },
        h('div', { className: 'cb-modal', style: { background: panelBg, color: panelFg, borderColor: panelLine } }, [
          h('div', { key: 'h', className: 'cb-modal-head' }, [
            h('span', { key: 't' }, '指标库' + (libStatus !== null && libStatus.stale === true ? '（构建已过期）' : '')),
            h('button', { key: 'x', type: 'button', className: 'cb-btn sm', onClick: () => setPickerOpen(false) }, '关闭'),
          ]),
          h('div', { key: 'b', className: 'cb-modal-body' }, [
            h('input', {
              key: 'q',
              className: 'cb-search',
              type: 'search',
              placeholder: '搜索指标 / 族 / 说明（如 ER、波动、动量）',
              value: pickerQuery,
              onChange: (e) => setPickerQuery(e.target.value),
            }),
            h('div', { key: 'hint', className: 'cb-hint' },
              '一类指标一个族；参数在各图左上角数值旁的「⚙ 设置」里调。加完可直接调参，不必重建 chunk。'),
            libIndex === null
              ? h('div', { key: 'none', className: 'cb-empty' }, libError !== null ? ('指标库未载入：' + libError) : '指标库载入中…')
              : (pickerFamilies.length === 0
                ? h('div', { key: 'none', className: 'cb-empty' }, '没有匹配的指标')
                : pickerFamilies.map((fam) => h('div', { key: fam.key, className: 'cb-fam', 'data-family': fam.key }, [
                  h('div', { key: 't', className: 'cb-fam-title' }, fam.label + ' · ' + fam.market + '（' + fam.variants.length + '）'),
                  ...fam.variants.map((v) => {
                    const used = instances.filter((x) => x.id === v.id).length
                    const paramText = (v.params || []).map((p) => {
                      const value = resolvedParams(v, { params: {} })[p.key]
                      return String(p.key) + '=' + String(value)
                    }).join(' · ')
                    return h('div', { key: v.id, className: 'cb-card', 'data-variant-card': v.id }, [
                      h('div', { key: 'm', className: 'cb-card-main' }, [
                        h('div', { key: 'n', className: 'cb-card-title' }, [
                          h('b', { key: 'l' }, v.label || v.id),
                          h('span', { key: 'k', className: 'cb-tag ' + v.kind }, v.kind === 'overlay' ? '主图叠加' : '独立副图'),
                          h('span', { key: 'e', className: 'cb-tag cb' }, v.engine === 'cb' ? '自研' : '内置'),
                          used > 0 ? h('span', { key: 'u', className: 'cb-tag' }, '已在图') : null,
                        ]),
                        h('div', { key: 'd', className: 'cb-card-desc' }, String(v.description || '')),
                        h('div', { key: 'meta', className: 'cb-card-meta' }, [
                          h('span', { key: 'p' }, '参数 ' + (paramText || '—')),
                          h('span', { key: 'f' }, '族 ' + String(v.family || '')),
                        ]),
                      ]),
                      h('div', { key: 'a', className: 'cb-card-acts' }, [
                        h('button', {
                          key: 'add',
                          type: 'button',
                          className: 'cb-btn',
                          'data-variant': v.id,
                          onClick: () => addVariant(v),
                        }, used > 0 ? '去调参' : '添加'),
                      ]),
                    ])
                  }),
                ]))),
          ]),
          h('div', { key: 'f', className: 'cb-modal-foot' },
            h('button', { key: 'x', type: 'button', className: 'cb-btn', onClick: () => setPickerOpen(false) }, '关闭')),
        ])) : null

      /* ---- 回测 run 选择弹窗 ---- */
      const runsModal = runsOpen ? h('div', { className: 'cb-mask', 'data-cb-runs': 'open', onMouseDown: (e) => { if (e.target === e.currentTarget) setRunsOpen(false) } },
        h('div', { className: 'cb-modal', style: { background: panelBg, color: panelFg, borderColor: panelLine } }, [
          h('div', { key: 'h', className: 'cb-modal-head' }, [
            h('span', { key: 't' }, '选择回测 run（只列加密）'),
            h('button', { key: 'x', type: 'button', className: 'cb-btn sm', onClick: () => setRunsOpen(false) }, '关闭'),
          ]),
          h('div', { key: 'b', className: 'cb-modal-body' }, [
            h('div', { key: 'hint', className: 'cb-hint' }, '数据来自 报告/回测/<策略>/<run_id>/trades.json（只读）；开/平仓时间按 UTC 对齐 K 线。'),
            runsPhase === 'loading' ? h('div', { key: 'l', className: 'cb-empty' }, '读取 run 清单…') : null,
            runsPhase === 'error' ? h('div', { key: 'e', className: 'cb-banner err' }, String(runsError || '读取失败')) : null,
            runsPhase === 'ready' && runList.length === 0 ? h('div', { key: 'n', className: 'cb-empty' }, '没有找到带 run.json 的加密回测。') : null,
            ...runList.map((run) => h('div', {
              key: run.strategy + '/' + run.runId,
              className: 'cb-run',
              'data-run': run.strategy + '/' + run.runId,
              onClick: () => pickRun(run),
              title: '载入这次回测的成交点，并把图跳到它的回测时段',
            }, [
              h('div', { key: 't', className: 'cb-run-top' }, [
                h('b', { key: 's' }, run.strategy),
                h('span', { key: 'r', className: 'cb-num' }, run.runId),
              ]),
              h('div', { key: 's', className: 'cb-run-sub' }, [
                h('span', { key: 'd' }, String(run.start || '?') + ' → ' + String(run.end || '?')),
                h('span', { key: 'b' }, 'bars ' + String(run.bars ?? '?')),
                h('span', { key: 'sym' }, (run.symbols || []).join(',') || '—'),
                h('span', { key: 'tr' }, run.trades && run.trades.exists ? ('trades ' + fmtCompact(run.trades.bytes) + 'B') : '无 trades.json'),
              ]),
            ])),
          ]),
          h('div', { key: 'f', className: 'cb-modal-foot' }, [
            h('span', { key: 's', className: 'cb-hint' },
              tradeRun === null
                ? '未导入成交点'
                : ('已导入 ' + tradeRun.strategy + ' / ' + tradeRun.runId + ' · ' + tradeLegs.length + ' 条成交腿' + (showTrades ? '（显示中）' : '（已隐藏）'))),
            h('div', { key: 'a', style: { display: 'flex', gap: '8px' } }, [
              h('button', {
                key: 'c',
                type: 'button',
                className: 'cb-btn',
                disabled: tradeRun === null && tradeLegs.length === 0,
                onClick: clearTrades,
              }, '清除成交点'),
              h('button', { key: 'x', type: 'button', className: 'cb-btn', onClick: () => setRunsOpen(false) }, '关闭'),
            ]),
          ]),
        ])) : null

      /* ---- 演练：开始弹窗 / HUD / 结束弹窗 ---- */
      const replayStartModal = replayStartOpen ? h('div', {
        className: 'cb-mask',
        'data-cb-replay-start': 'open',
        onMouseDown: (e) => { if (e.target === e.currentTarget) setReplayStartOpen(false) },
      }, h('div', { className: 'cb-modal', style: { background: panelBg, color: panelFg, borderColor: panelLine } }, [
        h('div', { key: 'h', className: 'cb-modal-head' }, [
          h('span', { key: 't' }, '开始演练（逐根回放）'),
          h('button', { key: 'x', type: 'button', className: 'cb-btn sm', onClick: () => setReplayStartOpen(false) }, '关闭'),
        ]),
        h('div', { key: 'b', className: 'cb-modal-body' }, [
          h('div', { key: 'hint', className: 'cb-hint' },
            '从所选日期（UTC）的第一根 K 线开始；之后每点一次动作才揭示下一根，图上看不到未来。'),
          h('div', { key: 'date', style: { display: 'flex', gap: '10px', alignItems: 'center', margin: '12px 0' } }, [
            h('span', { key: 'l', className: 'cb-label' }, '开始日期（UTC）'),
            h('input', {
              key: 'i',
              type: 'date',
              className: 'cb-input',
              'data-cb-replay-date': '1',
              value: replayDate,
              onChange: (e) => setReplayDate(String(e.target.value || '')),
              title: '只取该 UTC 日的第一根 K 线；不选则不能开始',
            }),
          ]),
          h('ul', { key: 'rules', className: 'cb-replay-rules' }, [
            h('li', { key: '1' }, `起始权益 ${REPLAY_START_EQUITY} USDT；每次开仓固定 ${REPLAY_MARGIN} USDT 保证金、${REPLAY_LEVERAGE} 倍杠杆（名义 ${REPLAY_MARGIN * REPLAY_LEVERAGE} USDT）。`),
            h('li', { key: '2' }, `手续费按名义 ${(REPLAY_FEE_RATE * 100).toFixed(3)}%/边（开、平各收一次）；强平损失上限 = 保证金。`),
            h('li', { key: '3' }, '判断在当前根收盘做，成交在下一根开盘；成交后按该根收盘计权益。'),
            h('li', { key: '4' }, '强平按该根最高/最低价判（含上下影线）：多单 low ≤ 强平价、空单 high ≥ 强平价即出场。'),
            h('li', { key: '5' }, '爆仓或主动结束都会弹绩效；演练中不能切标的/周期/年度/根数，也不能看回测成交点。'),
            h('li', { key: '6' }, '快捷键：1 开多 / 2 开空 / 3 平仓 / 空格或回车 略过；刷新页面会从上次那根继续。'),
          ]),
          replayStartErr === null ? null : h('div', { key: 'e', className: 'cb-banner err' }, String(replayStartErr)),
        ]),
        h('div', { key: 'f', className: 'cb-modal-foot' }, [
          h('span', { key: 's', className: 'cb-hint' }, '演练只影响本地状态，不写任何数据。'),
          h('div', { key: 'a', style: { display: 'flex', gap: '8px' } }, [
            h('button', { key: 'c', type: 'button', className: 'cb-btn', onClick: () => setReplayStartOpen(false) }, '取消'),
            h('button', {
              key: 'go',
              type: 'button',
              className: 'cb-btn primary',
              'data-cb-replay-go': '1',
              disabled: replayStartBusy || String(replayDate || '').trim() === '',
              onClick: () => { void startReplay() },
            }, replayStartBusy ? '载入中…' : '开始演练'),
          ]),
        ]),
      ])) : null

      const replayHud = (replay !== null && replay.active === true && replay.status === 'running') ? (() => {
        const curBar = replay.bars[replay.idx]
        const pos = replay.pos
        const canOpen = pos === null && replay.cash >= REPLAY_MARGIN + REPLAY_MARGIN * REPLAY_LEVERAGE * REPLAY_FEE_RATE && replay.idx + 1 < replay.bars.length
        const canClose = pos !== null
        return h('div', { className: 'cb-replay-hud', 'data-cb-replay-hud': '1' }, [
          h('div', { key: 'info', className: 'cb-replay-info' }, [
            h('span', { key: 'k' }, `演练 · 已揭示 ${replay.idx + 1} / ${replay.bars.length} 根（未来剩 ${replay.bars.length - 1 - replay.idx}）`
              + (replay.extending === true ? ' · 加载中…' : (replay.barsEnded === true ? ' · 已到数据末端' : ''))),
            h('span', { key: 't' }, fmtUtc(curBar.timestamp, true) + ' UTC'),
            h('span', { key: 'eq' }, ['权益 ', h('b', { key: 'v' }, fmtMoney(replay.equity) + ' USDT')]),
            h('span', { key: 'cash' }, '现金 ' + fmtMoney(replay.cash)),
            pos === null
              ? h('span', { key: 'flat', className: 'cb-replay-flat' }, '空仓 · 单笔保证金 ' + REPLAY_MARGIN + ' USDT')
              : h('span', { key: 'pos', className: pos.side === 'long' ? 'cb-replay-long' : 'cb-replay-short' }, [
                  pos.side === 'long' ? '多 ' : '空 ',
                  fmtNum(pos.size, 5) + ' @ ' + fmtNum(pos.entry, 4),
                  ' · 强平价 ' + fmtNum(pos.liq, 4) + '（' + (pos.side === 'long' ? '-' : '+') + (100 / REPLAY_LEVERAGE).toFixed(1) + '%）',
                  ' · 保证金 ' + REPLAY_MARGIN + ' · 浮动 ' + fmtMoney(replay.unreal || 0),
                ]),
          ]),
          h('div', { key: 'acts', className: 'cb-replay-acts' }, [
            h('button', {
              key: 'ol', type: 'button', className: 'cb-btn replay-long', 'data-cb-replay-act': 'openLong',
              disabled: !canOpen, onClick: () => replayAct('openLong'),
              title: '下一根开盘开多；10 USDT 保证金 × 10 倍（快捷键 1）',
            }, '开多'),
            h('button', {
              key: 'os', type: 'button', className: 'cb-btn replay-short', 'data-cb-replay-act': 'openShort',
              disabled: !canOpen, onClick: () => replayAct('openShort'),
              title: '下一根开盘开空；10 USDT 保证金 × 10 倍（快捷键 2）',
            }, '开空'),
            h('button', {
              key: 'cl', type: 'button', className: 'cb-btn', 'data-cb-replay-act': 'close',
              disabled: !canClose, onClick: () => replayAct('close'),
              title: '下一根开盘平掉当前持仓（快捷键 3）',
            }, pos === null ? '平仓' : (pos.side === 'long' ? '平多' : '平空')),
            h('button', {
              key: 'sk', type: 'button', className: 'cb-btn', 'data-cb-replay-act': 'skip',
              disabled: replay.idx + 1 >= replay.bars.length,
              onClick: () => replayAct('skip'),
              title: '不动作，直接看下一根（持仓继续按收盘结算，快捷键 空格/回车）',
            }, '略过'),
            h('button', {
              key: 'en', type: 'button', className: 'cb-btn sm', 'data-cb-replay-act': 'end',
              onClick: endReplay, title: '结束演练并看绩效',
            }, '结束'),
          ]),
        ])
      })() : null

      const replayEndModal = (replayEndOpen && replay !== null) ? (() => {
        const st = replayStats
        const reasonText = replay.endReason === 'blown'
          ? '账户爆仓'
          : replay.endReason === 'data_end'
            ? '数据到头'
            : '你主动结束'
        const rows = replay.trades.slice(Math.max(0, replay.trades.length - 15)).reverse()
        return h('div', {
          className: 'cb-mask',
          'data-cb-replay-end': 'open',
          onMouseDown: (e) => { if (e.target === e.currentTarget) setReplayEndOpen(false) },
        }, h('div', { className: 'cb-modal', style: { background: panelBg, color: panelFg, borderColor: panelLine } }, [
          h('div', { key: 'h', className: 'cb-modal-head' }, [
            h('span', { key: 't' }, '演练结束 · ' + reasonText),
            h('button', { key: 'x', type: 'button', className: 'cb-btn sm', onClick: () => setReplayEndOpen(false) }, '关闭'),
          ]),
          h('div', { key: 'b', className: 'cb-modal-body' }, [
            st === null ? null : h('div', { key: 'st', className: 'cb-replay-stats' }, [
              h('div', { key: 'n', className: 'cb-replay-stat' }, [h('span', { key: 'k', className: 'k' }, '交易笔数'), h('b', { key: 'v', className: 'v' }, String(st.n))]),
              h('div', { key: 'w', className: 'cb-replay-stat' }, [h('span', { key: 'k', className: 'k' }, '胜率'), h('b', { key: 'v', className: 'v' }, fmtPct(st.winRate, false))]),
              h('div', { key: 'p', className: 'cb-replay-stat' }, [h('span', { key: 'k', className: 'k' }, '总盈利'), h('b', { key: 'v', className: 'v ' + (st.pnlSum >= 0 ? 'up' : 'down') }, fmtMoney(st.pnlSum) + ' USDT')]),
              h('div', { key: 'r', className: 'cb-replay-stat' }, [h('span', { key: 'k', className: 'k' }, '收益率'), h('b', { key: 'v', className: 'v ' + (st.returnPct >= 0 ? 'up' : 'down') }, fmtPct(st.returnPct, true))]),
              h('div', { key: 'e', className: 'cb-replay-stat' }, [h('span', { key: 'k', className: 'k' }, '最终权益'), h('b', { key: 'v', className: 'v' }, fmtMoney(st.finalEquity) + ' USDT')]),
              h('div', { key: 'l', className: 'cb-replay-stat' }, [h('span', { key: 'k', className: 'k' }, '爆仓次数'), h('b', { key: 'v', className: 'v' }, String(st.liquidated))]),
              h('div', { key: 'mw', className: 'cb-replay-stat' }, [h('span', { key: 'k', className: 'k' }, '最大单笔盈利'), h('b', { key: 'v', className: 'v up' }, fmtMoney(st.maxWin))]),
              h('div', { key: 'ml', className: 'cb-replay-stat' }, [h('span', { key: 'k', className: 'k' }, '最大单笔亏损'), h('b', { key: 'v', className: 'v down' }, fmtMoney(st.maxLoss))]),
              h('div', { key: 'avg', className: 'cb-replay-stat' }, [h('span', { key: 'k', className: 'k' }, '平均每笔'), h('b', { key: 'v', className: 'v ' + (st.avg >= 0 ? 'up' : 'down') }, fmtMoney(st.avg))]),
              h('div', { key: 'pf', className: 'cb-replay-stat' }, [h('span', { key: 'k', className: 'k' }, '盈亏比'), h('b', { key: 'v', className: 'v' }, Number.isFinite(st.profitFactor) ? fmtNum(st.profitFactor, 2) : '∞')]),
              h('div', { key: 'fee', className: 'cb-replay-stat' }, [h('span', { key: 'k', className: 'k' }, '总手续费'), h('b', { key: 'v', className: 'v' }, fmtMoney(st.fees))]),
              h('div', { key: 'dd', className: 'cb-replay-stat' }, [h('span', { key: 'k', className: 'k' }, '最大回撤'), h('b', { key: 'v', className: 'v down' }, fmtPct(st.maxDD, false))]),
              h('div', { key: 'ls', className: 'cb-replay-stat' }, [h('span', { key: 'k', className: 'k' }, '多 / 空'), h('b', { key: 'v', className: 'v' }, st.longCount + ' / ' + st.shortCount)]),
              h('div', { key: 'hd', className: 'cb-replay-stat' }, [h('span', { key: 'k', className: 'k' }, '平均持仓'), h('b', { key: 'v', className: 'v' }, fmtNum(st.holdBars, 1) + ' 根')]),
            ]),
            rows.length === 0 ? h('div', { key: 'empty', className: 'cb-empty' }, '这次演练没有已平仓的交易。') : h('div', { key: 'tw', className: 'cb-replay-wrap' },
              h('table', { className: 'cb-replay-table' }, [
                h('thead', { key: 'th' }, h('tr', null, ['方向', '开仓', '平仓', '盈亏', '原因'].map((t) => h('th', { key: t }, t)))),
                h('tbody', { key: 'tb' }, rows.map((t, i) => h('tr', { key: String(t.entryTime) + ':' + i }, [
                  h('td', { key: 's' }, (t.side === 'long' ? '多' : '空')),
                  h('td', { key: 'e' }, fmtNum(t.entry, 4) + ' @ ' + fmtUtc(t.entryTime, false)),
                  h('td', { key: 'x' }, fmtNum(t.exit, 4) + ' @ ' + fmtUtc(t.exitTime, false)),
                  h('td', { key: 'p', className: t.pnl >= 0 ? 'up' : 'down' }, fmtMoney(t.pnl)),
                  h('td', { key: 'r' }, t.reason === 'liquidated' ? '强平' : '平仓'),
                ]))),
              ])),
          ]),
          h('div', { key: 'f', className: 'cb-modal-foot' }, [
            h('span', { key: 's', className: 'cb-hint' },
              '已平仓 ' + String(st === null ? 0 : st.n) + ' 笔；结束后仍可把成交点标在图上（B=开仓，S=平仓）。'),
            h('div', { key: 'a', style: { display: 'flex', gap: '8px' } }, [
              h('button', {
                key: 'm',
                type: 'button',
                className: 'cb-btn',
                'data-cb-replay-marks': replay.showMarks === false ? 'off' : 'on',
                'aria-pressed': replay.showMarks === false ? 'false' : 'true',
                onClick: () => setReplay((r) => (r === null ? r : { ...r, showMarks: r.showMarks === false })),
              }, '图上标出 B/S：' + (replay.showMarks === false ? '关' : '开')),
              h('button', { key: 'csv', type: 'button', className: 'cb-btn', 'data-cb-replay-export': '1', onClick: exportReplay }, '导出 CSV'),
              h('button', { key: 'x', type: 'button', className: 'cb-btn', onClick: () => setReplayEndOpen(false) }, '留图查看'),
              h('button', { key: 'r', type: 'button', className: 'cb-btn', 'data-cb-replay-restart': '1', onClick: restartReplay }, '再来一次'),
              h('button', { key: 'e', type: 'button', className: 'cb-btn primary', onClick: exitReplay }, '退出演练'),
            ]),
          ]),
        ]))
      })() : null

      /* ---- 工具栏 ---- */
      const chipPal = readPalette(hostRef.current || document.body)
      return h('div', {
        className: 'cb-root',
        'data-board': 'chart-board',
        style: { '--cb-chip-bg': chipPal.bg, '--cb-chip-fg': chipPal.text },
      }, [
        h('div', { className: 'cb-bar' + (uiPrefs.barCollapsed ? ' collapsed' : ''), key: 'bar', 'data-cb-bar': uiPrefs.barCollapsed ? 'collapsed' : 'open' }, [
          h('button', {
            key: 'toggle',
            type: 'button',
            className: 'cb-btn sm cb-bar-toggle',
            'data-cb-bar-toggle': uiPrefs.barCollapsed ? 'collapsed' : 'open',
            'aria-expanded': uiPrefs.barCollapsed ? 'false' : 'true',
            title: uiPrefs.barCollapsed ? '展开设置栏' : '收起设置栏',
            onClick: () => patchUiPrefs({ barCollapsed: !uiPrefs.barCollapsed }),
          }, uiPrefs.barCollapsed ? '展开 ▾' : '收起 ▴'),
          uiPrefs.barCollapsed
            ? h('span', { key: 'sum', className: 'cb-bar-summary' },
                `${symbol} · ${freqLabel} · ${limit} 根${year !== null ? ' · ' + year + ' 年' : (viewEnd !== null ? ' · 已跳到 ' + fmtUtc(viewEnd, false) : '')}`)
            : null,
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
              disabled: replayActive,
              onChange: (event) => setSymbolDraft(event.target.value.toUpperCase()),
              onKeyDown: (event) => { if (event.key === 'Enter') applySymbol(symbolDraft) },
              title: '可直接手输任意 <SYMBOL>USDT',
            }),
            h('datalist', { key: 'dl', id: 'cb-symbol-options' },
              symbolList.map((s) => h('option', { key: s, value: s }))),
            h('button', { key: 'go', type: 'button', className: 'cb-btn', disabled: replayActive, onClick: () => applySymbol(symbolDraft) }, '载入'),
          ]),
          h('div', { className: 'cb-group', key: 'quick' }, QUICK_SYMBOLS.map((s) =>
            h('button', {
              key: s,
              type: 'button',
              className: 'cb-btn',
              'aria-pressed': symbol === s ? 'true' : 'false',
              disabled: replayActive,
              onClick: () => applySymbol(s),
            }, s.replace('USDT', '')))),
          h('div', { className: 'cb-group', key: 'freq' }, [
            h('span', { key: 'l', className: 'cb-label' }, '周期'),
            ...freqs.map((f) => h('button', {
              key: f.id,
              type: 'button',
              className: 'cb-btn',
              'aria-pressed': freq === f.id ? 'true' : 'false',
              disabled: replayActive,
              onClick: () => changeFreq(f.id),
            }, f.label)),
          ]),
          h('div', { className: 'cb-group', key: 'year' }, [
            h('span', { key: 'l', className: 'cb-label' }, '年度'),
            h('select', {
              key: 'y',
              className: 'cb-select',
              'data-cb-year': year === null ? 'all' : String(year),
              value: year === null ? 'all' : String(year),
              disabled: replayActive,
              title: '只看某个 UTC 年度（自动切日线；选「全部」回到最新）',
              onChange: (event) => applyYear(event.target.value === 'all' ? null : Number(event.target.value)),
            }, [
              h('option', { key: 'all', value: 'all' }, '全部'),
              ...yearOptions.map((y) => h('option', { key: String(y), value: String(y) }, String(y))),
            ]),
          ]),
          h('div', { className: 'cb-group', key: 'ind' }, [
            h('span', { key: 'l', className: 'cb-label' }, '指标'),
            h('button', { key: 'lib', type: 'button', className: 'cb-btn', disabled: replayActive, onClick: () => setPickerOpen(true) }, '指标库…'),
            h('button', { key: 'tr', type: 'button', className: 'cb-btn', disabled: replayActive, 'aria-pressed': showTrades && tradeRun !== null ? 'true' : 'false', onClick: openRuns }, '成交点…'),
          ]),
          h('div', { className: 'cb-group', key: 'rp' }, [
            h('span', { key: 'l', className: 'cb-label' }, '演练'),
            replayActive
              ? h('span', { key: 'chip', className: 'cb-chip', title: '逐根回放进行中' }, '演练中 · 第 ' + (replay.idx - replay.startIdx + 1) + ' 根')
              : h('button', {
                  key: 'open',
                  type: 'button',
                  className: 'cb-btn',
                  'data-cb-replay': 'open',
                  title: '从某天开始逐根回放，练手/验证手感（100 USDT、10% 保证金、10x）',
                  onClick: () => { setReplayStartErr(null); setReplayStartOpen(true) },
                }, '演练'),
            replayActive
              ? h('button', {
                  key: 'stop',
                  type: 'button',
                  className: 'cb-btn sm',
                  'data-cb-replay': 'stop',
                  onClick: endReplay,
                }, '结束演练')
              : null,
          ]),
          h('div', { className: 'cb-group', key: 'op' }, [
            year !== null
              ? h('span', { key: 'ychip', className: 'cb-chip', title: '当前只显示该 UTC 年度' }, '只看 ' + year + ' 年')
              : (viewEnd !== null ? h('span', { key: 'chip', className: 'cb-chip', title: '当前右侧端点（UTC）' }, '已跳到 ' + fmtUtc(viewEnd, false)) : null),
            (year !== null || viewEnd !== null) ? h('button', {
              key: 'back',
              type: 'button',
              className: 'cb-btn',
              onClick: () => (year !== null ? applyYear(null) : (setViewEnd(null), setNotice('已回到最新一根 K 线。'))),
            }, year !== null ? '全部' : '回到最新') : null,
            (uiPrefs.hideMarketNotice === true && disabledMarkets.length > 0) ? h('button', {
              key: 'mk',
              type: 'button',
              className: 'cb-btn sm',
              'data-cb-show-market': '1',
              title: '重新显示「本版只接通加密」说明',
              onClick: () => patchUiPrefs({ hideMarketNotice: false }),
            }, '仅加密说明') : null,
            h('button', {
              key: 'r',
              type: 'button',
              className: 'cb-btn',
              disabled: replayActive,
              onClick: () => setReloadSeq((n) => n + 1),
            }, '刷新'),
            h('select', {
              key: 'lim',
              className: 'cb-select',
              value: String(limit),
              disabled: replayActive,
              onChange: (event) => {
                // 根数是窗口大小控制，和「只看某年」冲突：手动改根数 ⇒ 退出年度视图（窗口右端保留）。
                if (year !== null) {
                  setYear(null)
                  setNotice('已退出年度视图（手动改了根数）；点「回到最新」返回。')
                }
                setLimit(Number(event.target.value))
              },
              title: '首屏根数（越大首屏越慢）',
            }, [200, 300, 500, 800, 1000, 1500].map((n) => h('option', { key: n, value: String(n) }, n + ' 根'))),
          ]),
        ]),
        ...banners,
        h('div', { className: 'cb-info', key: 'info' }, [h('span', { key: 'l' }, infoLeft), h('span', { key: 'r' }, infoRight)]),
        showRail ? h('div', { key: 'rail', className: 'cb-pane-rail' }, [
          h('span', { key: 'l', className: 'cb-label' }, '图窗设置'),
          ...paneList.map((p) => h('button', {
            key: p.key,
            type: 'button',
            className: 'cb-btn sm',
            onClick: () => setSettingsPane(p.key),
          }, p.label + ' ⚙')),
        ]) : null,
        /**
         * 🔴 结构契约（根因修复的核心）：`.cb-chart` 的子节点**全部**由 React 管；
         * 其中 `.cb-canvas` 是**永远没有 React 子节点**的空 div，KLineChart 独占它。
         * 绝不能让 React 的节点和画布铺在同一层 —— 一旦 `innerHTML=''` 清掉 React 记着的
         * `.cb-loading`，下一次 commit 的 removeChild 就抛 NotFoundError，整个槽位塌成白屏。
         */
        h('div', { className: 'cb-chart', key: 'chart', ref: hostRef }, [
          h('div', { className: 'cb-canvas', key: 'canvas', ref: canvasRef }),
          barStat === null ? null : h('div', {
            key: 'stats',
            className: 'cb-stats',
            'data-cb-stats': '1',
          }, [
            h('span', {
              key: 'c',
              className: Number.isFinite(barStat.chg) ? (barStat.chg >= 0 ? 'up' : 'down') : '',
            }, ['涨跌幅 ', h('b', { key: 'v' }, fmtPct(barStat.chg, true))]),
            h('span', { key: 'a' }, ['振幅 ', h('b', { key: 'v' }, fmtPct(barStat.amp, false))]),
          ]),
          h('div', { key: 'gears', className: 'cb-gears' }, gearNodes),
          statusNode === null ? null : h('div', { key: 'status', style: { display: 'contents' } }, statusNode),
        ]),
        replayHud,
        drawer,
        picker,
        runsModal,
        replayStartModal,
        replayEndModal,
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
      version: '1.4.0',
      vendor: 'klinecharts@10.1.0 (Apache-2.0)',
      loadVendor,
      loadLibrary,
      // 本包是「模块 + 空插件」形态：client 半需要进入 boot graph 才能被
      // require.async('@local/dsh-chart-board-ui') 懒加载，但 Cordis 会把每个
      // dsh.client 条目当作插件初始化，因此必须导出 apply（空实现即可）。
      apply() {},
    }
  },
})
