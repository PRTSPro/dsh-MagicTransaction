/**
 * @local/dsh-adata-console-ui — Client 半（浏览器）。
 *
 * 零构建、零前端依赖（React 来自平台共享模块表）：
 *   `window.__ModuleLoader__.load({ id, factory })` 注册懒工厂，工厂返回 `{ inject, apply }`，
 *   在 apply 里把**一个会话级视图 tab** 挂进 GUI：
 *
 *   `conversation.view`（kind:list, scope:session）—— 与「对话」「轨迹」同一行，
 *   id=`adata-console`，order=20，label「仪表台」；点开是整页策略研发界面。
 *
 * 数据与动作全部走 Host 半 `@local/dsh-adata-console` 的 `/adata-console/api/*` 路由，
 * 本文件不含任何后端逻辑；同源 fetch 自动带 DSH 浏览器 cookie，Host 侧走
 * `ctx.connection.requestRejection` 栅栏（浏览器里不放任何令牌）。
 *
 * 页面三栏：策略清单 / 版本链 / 回测详情+图表；底部抽屉 = 画布（自定义图表与报告）。
 * 曲线全部手写 SVG（不引第三方图表库）。
 */
window.__ModuleLoader__.load({
  id: '@local/dsh-adata-console-ui',
  factory(require) {
    const React = require('react')
    const h = React.createElement
    const { useState, useEffect, useMemo, useRef, useCallback } = React

    /** 本插件的 locale 命名空间（字典 + 槽位文案都走它）。 */
    const NS = 'adata-console'
    /** 会话视图 tab 的 id（与 Host 无关，仅用于 slot entry）。 */
    const VIEW_ID = 'adata-console'
    /** Host 路由前缀。 */
    const API = '/adata-console/api'
    /** 建索引时的状态轮询间隔。 */
    const POLL_MS = 1000

    const zh = {
      'view.label': '仪表台',
      title: '策略研发仪表台',
      subtitle: '只读回测产物 · 版本链按 strategy_sha256 · 数值与 runs list 同源',
      refresh: '刷新',
      reindex: '重建索引',
      canvas: '画布',
      canvasClose: '收起画布',
      loading: '正在读取…',
      building: '建索引中',
      ready: '索引就绪',
      failed: '读取失败',
      retry: '重试',
      search: '搜策略名…',
      sort: '排序',
      sortActive: '最近活跃',
      sortName: '名称',
      sortRuns: 'run 数',
      sortReturn: '最新总收益',
      sortSharpe: '最新夏普',
      colStrategy: '策略清单',
      colVersions: '版本链',
      colDetail: '回测详情',
      runs: 'run',
      lastRun: '最新 run',
      noStrategy: '没有匹配的策略',
      pickStrategy: '左侧选一个策略',
      liveFile: '当前工作区策略文件',
      liveNew: '未回测的新版本',
      liveNewHint: '实时 sha256 与历史所有版本都不同 ⇒ 这个文件改动还没跑过回测',
      liveMissing: '未定位到策略文件（run.json 无 strategy_file，按文件名也没搜到）',
      liveMatch: '与历史版本一致',
      sha: 'sha256',
      version: '版本',
      firstSeen: '首跑',
      lastSeen: '末跑',
      best: '最佳',
      latest: '最新',
      metricsBad: '未验证',
      metricsBadHint: 'metrics.json 读不到或解析失败 ⇒ 不显示任何数字（fail-closed，不拿 0 或旧值冒充）',
      totalReturn: '总收益',
      annualized: '年化',
      maxDrawdown: '最大回撤',
      sharpe: '夏普',
      trades: '成交',
      winRate: '胜率',
      equityFinal: '期末权益',
      fees: '总费用',
      obs: '观测数',
      rejects: '拒单',
      equityCurve: '权益曲线（首日归一）',
      drawdownCurve: '回撤',
      benchmark: '基准',
      pointsNote: '曲线点数',
      csvRows: 'CSV 行数',
      sampledNote: '已等距采样显示',
      notSampled: '未采样（全量绘制）',
      perfPng: 'performance.png 原件',
      reportMd: 'report.md 原文',
      artifacts: '产物 9 件套',
      noArtifact: '缺',
      emptyCanvas: '画布目录还是空的（把 svg / png / md 放进去就会出现在这里）',
      canvasHint: '画布目录',
      report: '报告',
      run: 'run',
      statusActive: '在役',
      statusDormant: '休眠',
      statusRetired: '退役',
      statusExperiment: '实验',
      statusUnknown: '无记录',
      statusRule: '状态口径：`_` 前缀=实验；最近 run ≤30 天=在役；>180 天=退役；其余=休眠（活跃度，不是投资结论）',
      metricsError: '读取错误',
      mode: '模式',
      window: '区间',
      when: '运行时刻',
      converged: '收敛',
      inputsDirty: '输入并发写',
      unknown: '—',
    }

    const en = {
      'view.label': 'Console',
      title: 'Strategy research console',
      subtitle: 'Read-only backtest artifacts · version chain by strategy_sha256 · numbers from the same source as runs list',
      refresh: 'Refresh',
      reindex: 'Rebuild index',
      canvas: 'Canvas',
      canvasClose: 'Hide canvas',
      loading: 'Loading…',
      building: 'Indexing',
      ready: 'Index ready',
      failed: 'Failed to read',
      retry: 'Retry',
      search: 'Search strategy…',
      sort: 'Sort',
      sortActive: 'Recently active',
      sortName: 'Name',
      sortRuns: 'Run count',
      sortReturn: 'Latest return',
      sortSharpe: 'Latest Sharpe',
      colStrategy: 'Strategies',
      colVersions: 'Version chain',
      colDetail: 'Run detail',
      runs: 'runs',
      lastRun: 'latest run',
      noStrategy: 'No matching strategy',
      pickStrategy: 'Pick a strategy on the left',
      liveFile: 'Current workspace strategy file',
      liveNew: 'New, unbacktested version',
      liveNewHint: 'Live sha256 differs from every historical version — this edit has never been backtested',
      liveMissing: 'Strategy file not located (no strategy_file in run.json, name search found nothing)',
      liveMatch: 'matches a historical version',
      sha: 'sha256',
      version: 'version',
      firstSeen: 'first run',
      lastSeen: 'last run',
      best: 'best',
      latest: 'latest',
      metricsBad: 'Unverified',
      metricsBadHint: 'metrics.json missing or unparseable — no numbers shown (fail-closed, no zeros or stale values)',
      totalReturn: 'Total return',
      annualized: 'Annualized',
      maxDrawdown: 'Max drawdown',
      sharpe: 'Sharpe',
      trades: 'Trades',
      winRate: 'Win rate',
      equityFinal: 'Final equity',
      fees: 'Total fees',
      obs: 'Observations',
      rejects: 'Rejects',
      equityCurve: 'Equity curve (day-1 normalized)',
      drawdownCurve: 'Drawdown',
      benchmark: 'Benchmark',
      pointsNote: 'Curve points',
      csvRows: 'CSV rows',
      sampledNote: 'evenly sampled for display',
      notSampled: 'no sampling (all rows drawn)',
      perfPng: 'performance.png (original)',
      reportMd: 'report.md (raw)',
      artifacts: 'Artifacts',
      noArtifact: 'missing',
      emptyCanvas: 'Canvas folder is empty (drop svg / png / md in and they show up here)',
      canvasHint: 'Canvas folder',
      report: 'Report',
      run: 'run',
      statusActive: 'Active',
      statusDormant: 'Dormant',
      statusRetired: 'Retired',
      statusExperiment: 'Experiment',
      statusUnknown: 'No runs',
      statusRule: 'Status = activity only: `_` prefix=experiment; last run ≤30d=active; >180d=retired; else dormant. Not an investment verdict.',
      metricsError: 'Read error',
      mode: 'Mode',
      window: 'Window',
      when: 'Run at',
      converged: 'Converged',
      inputsDirty: 'Inputs written concurrently',
      unknown: '—',
    }

    const CSS = `
.adc-root{flex:1;min-height:0;display:flex;flex-direction:column;overflow:hidden;
  color:var(--dsw-alias-label-primary,#1f2328);
  font:13px/1.5 -apple-system,"Segoe UI","Microsoft YaHei",system-ui,sans-serif}
.adc-head{display:flex;align-items:center;gap:10px;flex-wrap:wrap;padding:9px 14px;
  border-bottom:1px solid var(--dsw-alias-border-l2,rgba(127,127,127,.22));flex:0 0 auto}
.adc-title{font-size:14px;font-weight:600;letter-spacing:.2px}
.adc-sub{color:var(--dsw-alias-label-secondary,#6b7280);font-size:12px}
.adc-spacer{flex:1 1 auto}
.adc-btn{border:1px solid var(--dsw-alias-border-l2,rgba(127,127,127,.3));background:transparent;
  color:inherit;border-radius:6px;padding:3px 9px;font-size:12px;cursor:pointer;line-height:1.5}
.adc-btn:hover{background:var(--dsw-alias-interactive-bg-hover,rgba(127,127,127,.12))}
.adc-btn[aria-pressed="true"]{border-color:var(--dsw-alias-brand-primary,#3b82f6);
  color:var(--dsw-alias-brand-primary,#3b82f6)}
.adc-chip{display:inline-flex;align-items:center;gap:4px;border-radius:999px;padding:1px 8px;
  font-size:11px;line-height:18px;border:1px solid transparent;white-space:nowrap}
.adc-chip.active{color:#0a7f43;background:rgba(16,185,129,.14);border-color:rgba(16,185,129,.35)}
.adc-chip.dormant{color:#8a6d1f;background:rgba(234,179,8,.14);border-color:rgba(234,179,8,.32)}
.adc-chip.retired{color:#6b7280;background:rgba(107,114,128,.14);border-color:rgba(107,114,128,.3)}
.adc-chip.experiment{color:#b45309;background:rgba(249,115,22,.14);border-color:rgba(249,115,22,.32)}
.adc-chip.unknown{color:#6b7280;background:rgba(107,114,128,.12);border-color:rgba(107,114,128,.28)}
/* 「只报不判」徽标：灰色虚线描边 + 黄点 —— 视觉上**明显不同于**真告警的实心黄标 */
.adc-chip.unj{color:var(--dsw-alias-label-secondary,#6b7280);background:transparent;
  border:1px dashed rgba(127,127,127,.6);font-weight:500}
.adc-chip.unj::before{content:"";display:inline-block;width:6px;height:6px;border-radius:50%;
  background:#eab308;margin-right:4px;flex:0 0 auto}
.adc-cardhead{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-bottom:4px}
.adc-cardhead .adc-canvasname{font-weight:600}
/* 实盘分类块：A股与ETF / 加密 / 期货 三块各自带标题与计数（期货空着也保留） */
.adc-livecat{margin:0 14px 14px;border:1px solid var(--dsw-alias-border-l2,rgba(127,127,127,.22));
  border-radius:10px;padding:8px 10px 4px;background:var(--dsw-alias-bg-layer-1,rgba(127,127,127,.03))}
.adc-livecathead{display:flex;align-items:center;gap:8px;margin-bottom:6px}
.adc-livecat .adc-canvasgrid{margin:0 0 6px}
.adc-livecat .adc-cmp-table{width:100%;margin-bottom:4px}
.adc-chip.ok{color:#0a7f43;background:rgba(16,185,129,.14);border-color:rgba(16,185,129,.35)}
.adc-chip.bad{color:#c0392b;background:rgba(239,68,68,.14);border-color:rgba(239,68,68,.36)}
.adc-body{flex:1 1 auto;min-height:0;display:grid;
  grid-template-columns:var(--adc-col-left,280px) minmax(0,1fr) var(--adc-col-right,316px);overflow:hidden}
.adc-col{min-height:0;overflow:auto;padding:10px 12px;
  border-right:1px solid var(--dsw-alias-border-l2,rgba(127,127,127,.22))}
.adc-col:last-child{border-right:0}
/* 可收起栏：收起后只剩一条窄边（竖排标题按钮），点一下展开 */
.adc-col.collapsed{overflow:hidden;padding:8px 0;display:flex;justify-content:center;
  background:var(--dsw-alias-bg-layer-1,rgba(127,127,127,.05))}
.adc-collapsed-label{writing-mode:vertical-rl;text-orientation:mixed;letter-spacing:.12em;
  font-size:11.5px;font-weight:600;color:var(--dsw-alias-label-secondary,#6b7280);
  background:transparent;border:0;cursor:pointer;padding:6px 2px;border-radius:6px;white-space:nowrap}
.adc-collapsed-label:hover{background:var(--dsw-alias-interactive-bg-hover,rgba(127,127,127,.14));
  color:var(--dsw-alias-label-primary,#1f2328)}
.adc-coltoggle{font-size:11px;line-height:1;padding:2px 6px;border-radius:6px;border:1px solid transparent;
  background:transparent;color:var(--dsw-alias-label-caption,#8b949e);cursor:pointer}
.adc-coltoggle:hover{background:var(--dsw-alias-interactive-bg-hover,rgba(127,127,127,.14));
  color:var(--dsw-alias-label-primary,#1f2328)}
.adc-colhead{font-size:12px;font-weight:600;color:var(--dsw-alias-label-secondary,#6b7280);
  text-transform:none;letter-spacing:.3px;margin:0 0 8px;display:flex;align-items:center;gap:6px}
.adc-input{width:100%;box-sizing:border-box;padding:5px 8px;border-radius:6px;font-size:12px;
  border:1px solid var(--dsw-alias-border-l2,rgba(127,127,127,.3));
  background:var(--dsw-alias-bg-layer-1,rgba(127,127,127,.06));color:inherit;outline:none}
.adc-input:focus{border-color:var(--dsw-alias-brand-primary,#3b82f6)}
.adc-tools{display:flex;gap:6px;margin-bottom:8px}
.adc-row{display:block;width:100%;text-align:left;border:0;background:transparent;color:inherit;
  border-radius:7px;padding:6px 8px;cursor:pointer;border-left:2px solid transparent}
.adc-row:hover{background:var(--dsw-alias-interactive-bg-hover,rgba(127,127,127,.12))}
.adc-row[data-selected="true"]{background:var(--dsw-alias-interactive-bg-active,rgba(59,130,246,.14));
  border-left-color:var(--dsw-alias-brand-primary,#3b82f6)}
.adc-rowmain{display:flex;align-items:center;gap:6px;justify-content:space-between}
.adc-name{font-family:ui-monospace,Consolas,monospace;font-size:12px;font-weight:600;
  overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:170px}
.adc-rmeta{display:flex;gap:8px;color:var(--dsw-alias-label-caption,#8b949e);font-size:11px;margin-top:1px;
  font-variant-numeric:tabular-nums}
.adc-num{font-variant-numeric:tabular-nums}
.adc-pos{color:#0a7f43}.adc-neg{color:#c0392b}
.adc-card{border:1px solid var(--dsw-alias-border-l2,rgba(127,127,127,.22));border-radius:8px;
  padding:8px 10px;margin-bottom:10px;background:var(--dsw-alias-bg-layer-1,rgba(127,127,127,.04))}
.adc-card.newver{border-style:dashed;border-color:rgba(127,127,127,.55);
  background:rgba(127,127,127,.07);color:var(--dsw-alias-label-secondary,#6b7280)}
.adc-verhead{display:flex;align-items:center;gap:6px;justify-content:space-between}
.adc-vlabel{font-weight:700;font-size:12px}
.adc-sha{font-family:ui-monospace,Consolas,monospace;font-size:11px;
  color:var(--dsw-alias-label-secondary,#6b7280)}
.adc-kv{display:grid;grid-template-columns:auto 1fr;gap:1px 8px;font-size:11px;margin-top:4px;
  color:var(--dsw-alias-label-secondary,#6b7280)}
.adc-kv b{font-weight:600;color:inherit;font-variant-numeric:tabular-nums}
.adc-metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(96px,1fr));gap:8px;margin-bottom:10px}
.adc-metric{border:1px solid var(--dsw-alias-border-l2,rgba(127,127,127,.22));border-radius:8px;
  padding:6px 9px;background:var(--dsw-alias-bg-layer-1,rgba(127,127,127,.04))}
.adc-mlabel{font-size:11px;color:var(--dsw-alias-label-caption,#8b949e)}
.adc-mval{font-size:15px;font-weight:600;font-variant-numeric:tabular-nums;margin-top:1px}
.adc-banner{border-radius:8px;padding:8px 10px;font-size:12px;margin-bottom:10px}
.adc-banner.bad{background:rgba(239,68,68,.12);border:1px solid rgba(239,68,68,.4);color:#c0392b}
.adc-banner.info{background:rgba(59,130,246,.1);border:1px solid rgba(59,130,246,.32)}
.adc-banner.warn{background:rgba(234,179,8,.12);border:1px solid rgba(234,179,8,.36);color:#8a6d1f}
.adc-chart{border:1px solid var(--dsw-alias-border-l2,rgba(127,127,127,.22));border-radius:8px;
  padding:8px 10px 6px;margin-bottom:10px;background:var(--dsw-alias-bg-layer-1,rgba(127,127,127,.04))}
.adc-charthead{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap;font-size:12px;font-weight:600}
.adc-legend{display:flex;gap:10px;flex-wrap:wrap;font-size:11px;font-weight:400;
  color:var(--dsw-alias-label-secondary,#6b7280);margin-top:2px}
.adc-swatch{display:inline-block;width:9px;height:9px;border-radius:2px;margin-right:4px}
.adc-note{font-size:11px;color:var(--dsw-alias-label-caption,#8b949e);margin-top:2px}
.adc-img{max-width:100%;border-radius:6px;border:1px solid var(--dsw-alias-border-l2,rgba(127,127,127,.22));
  display:block;background:#fff}
.adc-pre{white-space:pre-wrap;word-break:break-word;font-family:ui-monospace,Consolas,monospace;
  font-size:11.5px;line-height:1.55;margin:0;max-height:420px;overflow:auto;
  background:var(--dsw-alias-bg-layer-2,rgba(127,127,127,.07));border-radius:6px;padding:8px 10px}
.adc-md h1,.adc-md h2,.adc-md h3{margin:10px 0 4px;line-height:1.3}
.adc-md h1{font-size:15px}.adc-md h2{font-size:13.5px}.adc-md h3{font-size:12.5px}
.adc-md p{margin:4px 0}.adc-md ul{margin:4px 0;padding-left:18px}
.adc-md table{border-collapse:collapse;margin:6px 0;font-size:11.5px}
.adc-md th,.adc-md td{border:1px solid var(--dsw-alias-border-l2,rgba(127,127,127,.3));
  padding:2px 7px;text-align:left}
.adc-md th{background:var(--dsw-alias-bg-layer-2,rgba(127,127,127,.1))}
.adc-md code{font-family:ui-monospace,Consolas,monospace;font-size:11px;
  background:var(--dsw-alias-bg-layer-2,rgba(127,127,127,.12));border-radius:3px;padding:0 3px}
.adc-drawer{flex:0 0 auto;max-height:46%;overflow:auto;border-top:1px solid var(--dsw-alias-border-l2,rgba(127,127,127,.22));
  padding:10px 14px;background:var(--dsw-alias-bg-layer-1,rgba(127,127,127,.04))}
.adc-cmp-table{width:100%;border-collapse:collapse;font-size:12px;margin:0 0 10px}
.adc-cmp-table th,.adc-cmp-table td{border-bottom:1px solid var(--dsw-alias-border-l2,rgba(127,127,127,.22));
  padding:3px 8px;text-align:right;font-variant-numeric:tabular-nums}
.adc-cmp-table th:first-child,.adc-cmp-table td:first-child{text-align:left}
.adc-cmp-table th{font-weight:600;color:var(--dsw-alias-label-secondary,#6b7280)}
.adc-cmp-table tr.changed td{background:rgba(234,179,8,.1)}
.adc-cmp-head{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:8px}
.adc-cmp-side{font-family:ui-monospace,Consolas,monospace;font-size:11.5px;font-weight:600}
.adc-sections{display:flex;gap:4px;padding:2px;border:1px solid var(--dsw-alias-border-l2,rgba(127,127,127,.22));
  border-radius:8px;background:var(--dsw-alias-bg-layer-1,rgba(127,127,127,.04))}
.adc-sections .adc-btn{border-color:transparent}
.adc-sections .adc-btn[aria-pressed="true"]{background:var(--dsw-alias-interactive-bg-active,rgba(59,130,246,.16));
  border-color:var(--dsw-alias-brand-primary,#3b82f6)}
.adc-section{flex:1 1 auto;min-height:0;overflow:auto;padding:0 0 14px}
.adc-section .adc-head{padding-left:0;padding-right:0;border-bottom:0}
.adc-section .adc-canvasgrid,.adc-section .adc-cmp-table,.adc-section .adc-card,.adc-section .adc-banner,
.adc-section .adc-metrics,.adc-section .adc-tools,.adc-section .adc-chart{margin-left:14px;margin-right:14px}
.adc-section .adc-cmp-table{width:calc(100% - 28px)}
.adc-drawerhead{display:flex;align-items:center;gap:8px;margin-bottom:8px}
.adc-canvasgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:10px}
.adc-canvasitem{border:1px solid var(--dsw-alias-border-l2,rgba(127,127,127,.22));border-radius:8px;
  padding:8px 10px;background:var(--dsw-alias-bg-base,transparent)}
.adc-canvasname{font-family:ui-monospace,Consolas,monospace;font-size:11.5px;font-weight:600;
  display:flex;justify-content:space-between;gap:8px;margin-bottom:6px}
.adc-kind{font-size:10px;border-radius:4px;padding:0 5px;border:1px solid rgba(127,127,127,.4);
  color:var(--dsw-alias-label-secondary,#6b7280)}
.adc-empty{padding:14px;color:var(--dsw-alias-label-caption,#8b949e);font-size:12px;text-align:center}
.adc-scroll{min-height:0}
.adc-runrow{display:flex;justify-content:space-between;gap:8px;align-items:center}
/* 三栏顺序：策略清单 | 回测详情 | 版本链（回测详情占主位）。窄屏只压两侧宽度，顺序不变。 */
@media (max-width:1180px){.adc-body{grid-template-columns:var(--adc-col-left,236px) minmax(0,1fr) var(--adc-col-right,268px)}}
@media (max-width:900px){.adc-body{grid-template-columns:1fr;grid-auto-rows:minmax(0,auto);overflow:auto}
  .adc-col{border-right:0;border-bottom:1px solid var(--dsw-alias-border-l2,rgba(127,127,127,.22));max-height:46vh}
  .adc-col.collapsed{max-height:none;padding:6px 0}
  .adc-collapsed-label{writing-mode:horizontal-tb}}
`

    /* ------------------------------------------------------------ 工具 */

    const fmtPct = (v, digits = 2) => (v === null || v === undefined
      ? '—'
      : (v >= 0 ? '+' : '') + (Number(v) * 100).toFixed(digits) + '%')
    /** 不带正号（胜率这类 0~1 的比率）。 */
    const fmtPctPlain = (v, digits = 2) => (v === null || v === undefined ? '—' : (Number(v) * 100).toFixed(digits) + '%')
    /**
     * 最大回撤：metrics.json 里 `perf.max_drawdown` 存的是**正幅值**（0.212028 = 回撤 21.20%），
     * CLI 也原样返回这个正数。页面按人读习惯加负号显示，原值放 title 里以便逐值核对。
     */
    const fmtDrawdown = (v, digits = 2) => (v === null || v === undefined ? '—' : '-' + Math.abs(Number(v) * 100).toFixed(digits) + '%')
    const rawHint = (v) => (v === null || v === undefined ? '' : String(v))
    const fmtNum = (v, digits = 4) => (v === null || v === undefined ? '—' : Number(v).toFixed(digits))
    const fmtInt = (v) => (v === null || v === undefined ? '—' : Number(v).toLocaleString('zh-CN'))
    const fmtMoney = (v) => (v === null || v === undefined ? '—' : Number(v).toLocaleString('zh-CN', { maximumFractionDigits: 2 }))
    const signClass = (v) => (v === null || v === undefined ? '' : (v >= 0 ? 'adc-pos' : 'adc-neg'))
    const fmtWhen = (when) => {
      if (typeof when !== 'string' || when.length < 15) return when || '—'
      return when.slice(0, 4) + '-' + when.slice(4, 6) + '-' + when.slice(6, 8) +
        ' ' + when.slice(9, 11) + ':' + when.slice(11, 13) + ':' + when.slice(13, 15)
    }
    const fmtBytes = (n) => {
      if (n === null || n === undefined) return '—'
      if (n < 1024) return n + ' B'
      if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' KB'
      return (n / 1024 / 1024).toFixed(1) + ' MB'
    }

    async function apiGet(path) {
      const res = await fetch(API + path, { headers: { accept: 'application/json' }, credentials: 'same-origin' })
      const json = await res.json().catch(() => null)
      if (!res.ok) {
        const message = (json && (json.message || json.error)) || ('HTTP ' + res.status)
        const error = new Error(message)
        error.payload = json
        throw error
      }
      return json
    }

    /* ------------------------------------------------------------ 图表 */

    const CHART_W = 760
    const CHART_H = 236
    const PAD = { l: 46, r: 10, t: 10, b: 22 }

    /**
     * 手写 SVG 折线图（零依赖）。
     * @param props.series - `[{name, color, values:[number|null]}]`
     * @param props.dates - x 轴日期（与 values 等长）
     * @param props.percent - y 轴是否按百分比显示
     */
    function LineChart({ series, dates, percent, fill, ariaLabel }) {
      const usable = series.filter((s) => Array.isArray(s.values) && s.values.length > 1)
      if (usable.length === 0) return h('div', { className: 'adc-empty' }, '—')
      let min = Infinity
      let max = -Infinity
      for (const s of usable) {
        for (const v of s.values) {
          if (v === null || v === undefined || !Number.isFinite(v)) continue
          if (v < min) min = v
          if (v > max) max = v
        }
      }
      if (!Number.isFinite(min) || !Number.isFinite(max)) return h('div', { className: 'adc-empty' }, '—')
      if (min === max) {
        min -= 1
        max += 1
      }
      const span = max - min
      min -= span * 0.06
      max += span * 0.06
      const n = Math.max(...usable.map((s) => s.values.length))
      const plotW = CHART_W - PAD.l - PAD.r
      const plotH = CHART_H - PAD.t - PAD.b
      const xAt = (i) => PAD.l + (n <= 1 ? 0 : (i / (n - 1)) * plotW)
      const yAt = (v) => PAD.t + (1 - (v - min) / (max - min)) * plotH

      const ticks = []
      for (let k = 0; k <= 4; k += 1) {
        const value = min + ((max - min) * k) / 4
        ticks.push({ y: yAt(value), value })
      }
      const xTicks = [0, Math.floor((n - 1) / 2), n - 1].filter((v, i, arr) => arr.indexOf(v) === i)

      const paths = usable.map((s, si) => {
        let d = ''
        let open = false
        s.values.forEach((v, i) => {
          if (v === null || v === undefined || !Number.isFinite(v)) {
            open = false
            return
          }
          const cmd = open ? 'L' : 'M'
          d += cmd + xAt(i).toFixed(1) + ' ' + yAt(v).toFixed(1) + ' '
          open = true
        })
        const area = fill === true
          ? d + 'L' + xAt(s.values.length - 1).toFixed(1) + ' ' + yAt(0 > min ? 0 : min).toFixed(1) +
            ' L' + xAt(0).toFixed(1) + ' ' + yAt(0 > min ? 0 : min).toFixed(1) + ' Z'
          : null
        return { d, area, color: s.color, key: si }
      })

      return h('svg', {
        viewBox: '0 0 ' + CHART_W + ' ' + CHART_H,
        width: '100%',
        role: 'img',
        'aria-label': ariaLabel || 'chart',
        'data-chart-points': String(n),
        style: { display: 'block', height: 'auto' },
      }, [
        ...ticks.map((t, i) => h('line', {
          key: 'g' + i,
          x1: PAD.l, x2: CHART_W - PAD.r, y1: t.y, y2: t.y,
          stroke: 'rgba(127,127,127,.22)', strokeWidth: 1, strokeDasharray: i === 0 ? '' : '3 3',
        })),
        ...ticks.map((t, i) => h('text', {
          key: 't' + i,
          x: PAD.l - 6, y: t.y + 3.5, textAnchor: 'end', fontSize: 10,
          fill: 'currentColor', opacity: 0.62,
        }, percent ? (t.value * 100).toFixed(0) + '%' : t.value.toFixed(2))),
        ...xTicks.map((i) => h('text', {
          key: 'x' + i,
          x: xAt(i), y: CHART_H - 6, textAnchor: i === 0 ? 'start' : (i === n - 1 ? 'end' : 'middle'),
          fontSize: 10, fill: 'currentColor', opacity: 0.62,
        }, (dates && dates[i]) || ('#' + i))),
        ...paths.map((p) => (p.area !== null ? h('path', {
          key: 'a' + p.key, d: p.area, fill: p.color, opacity: 0.13, stroke: 'none',
        }) : null)),
        ...paths.map((p) => h('path', {
          key: 'p' + p.key, d: p.d, fill: 'none', stroke: p.color, strokeWidth: 1.6,
          strokeLinejoin: 'round', strokeLinecap: 'round',
        })),
      ])
    }

    const COLORS = ['#3b82f6', '#f59e0b', '#8b5cf6', '#10b981', '#ef4444']

    /* ------------------------------------------------------- 极简 md 渲染 */

    /** 把一小段 markdown 渲染成 React 节点（标题/表格/列表/代码/粗体；够读就行，不引解析库）。 */
    function renderMarkdown(text) {
      const lines = String(text ?? '').split(/\r?\n/)
      const blocks = []
      let i = 0
      let key = 0
      const inline = (s) => {
        const parts = []
        const re = /(\*\*[^*]+\*\*|`[^`]+`)/g
        let last = 0
        let m
        while ((m = re.exec(s)) !== null) {
          if (m.index > last) parts.push(s.slice(last, m.index))
          const token = m[0]
          if (token.startsWith('**')) parts.push(h('strong', { key: 'b' + key++ }, token.slice(2, -2)))
          else parts.push(h('code', { key: 'c' + key++ }, token.slice(1, -1)))
          last = m.index + token.length
        }
        if (last < s.length) parts.push(s.slice(last))
        return parts.length === 0 ? s : parts
      }
      while (i < lines.length) {
        const line = lines[i]
        if (/^\s*```/.test(line)) {
          const buf = []
          i += 1
          while (i < lines.length && !/^\s*```/.test(lines[i])) {
            buf.push(lines[i])
            i += 1
          }
          i += 1
          blocks.push(h('pre', { key: 'pre' + key++, className: 'adc-pre' }, buf.join('\n')))
          continue
        }
        const heading = /^(#{1,6})\s+(.*)$/.exec(line)
        if (heading !== null) {
          const level = Math.min(3, heading[1].length)
          blocks.push(h('h' + level, { key: 'h' + key++ }, inline(heading[2])))
          i += 1
          continue
        }
        if (/^\s*\|/.test(line) && i + 1 < lines.length && /^\s*\|[\s:|-]+\|\s*$/.test(lines[i + 1])) {
          const cells = (row) => row.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map((c) => c.trim())
          const head = cells(line)
          i += 2
          const rows = []
          while (i < lines.length && /^\s*\|/.test(lines[i])) {
            rows.push(cells(lines[i]))
            i += 1
          }
          blocks.push(h('table', { key: 'tb' + key++ }, [
            h('thead', { key: 'th' }, h('tr', { key: 'tr' }, head.map((c, ci) => h('th', { key: ci }, inline(c))))),
            h('tbody', { key: 'tb' }, rows.map((row, ri) => h('tr', { key: ri },
              row.map((c, ci) => h('td', { key: ci }, inline(c)))))),
          ]))
          continue
        }
        if (/^\s*[-*]\s+/.test(line)) {
          const items = []
          while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
            items.push(h('li', { key: 'li' + key++ }, inline(lines[i].replace(/^\s*[-*]\s+/, ''))))
            i += 1
          }
          blocks.push(h('ul', { key: 'ul' + key++ }, items))
          continue
        }
        if (line.trim() === '') {
          i += 1
          continue
        }
        blocks.push(h('p', { key: 'p' + key++ }, inline(line)))
        i += 1
      }
      return h('div', { className: 'adc-md' }, blocks)
    }

    /* ---------------------------------------------------------- 子组件 */

    function StatusChip({ status, t }) {
      const label = {
        active: t('statusActive'),
        dormant: t('statusDormant'),
        retired: t('statusRetired'),
        experiment: t('statusExperiment'),
        unknown: t('statusUnknown'),
      }[status] || status
      return h('span', { className: 'adc-chip ' + status }, label)
    }

    function StrategyRow({ row, selected, onSelect, t }) {
      const latest = row.latest
      const bad = latest !== null && latest.metricsState !== 'ok'
      return h('button', {
        type: 'button',
        className: 'adc-row',
        'data-selected': selected ? 'true' : 'false',
        'data-strategy': row.name,
        onClick: () => onSelect(row.name),
        title: row.name + ' · ' + row.runs + ' runs',
      }, [
        h('div', { className: 'adc-rowmain', key: 'm' }, [
          h('span', { className: 'adc-name', key: 'n' }, row.name),
          h(StatusChip, { key: 's', status: row.status, t }),
        ]),
        h('div', { className: 'adc-rmeta', key: 'r' }, [
          h('span', { key: 'c' }, row.runs + ' ' + t('runs')),
          h('span', { key: 'w' }, fmtWhen(row.lastWhen)),
          h('span', {
            key: 'v',
            className: bad ? 'adc-neg' : signClass(latest?.total_return),
          }, bad ? t('metricsBad') : fmtPct(latest?.total_return)),
          h('span', { key: 'sh' }, 'SR ' + fmtNum(latest?.sharpe, 2)),
        ]),
      ])
    }

    function VersionNode({ node, isLiveNew, selected, onSelect, onCompare, inCompare, t }) {
      const latest = node.latest
      return h('div', {
        className: 'adc-card' + (isLiveNew ? ' newver' : ''),
        'data-version': node.label,
        'data-sha8': node.sha8,
      }, [
        h('div', { className: 'adc-verhead', key: 'h' }, [
          h('span', { className: 'adc-vlabel', key: 'l' }, isLiveNew ? t('liveNew') : node.label),
          h('span', { className: 'adc-sha', key: 's' }, node.sha8),
          isLiveNew ? null : h('span', { className: 'adc-chip', key: 'c' }, node.runCount + ' ' + t('runs')),
        ]),
        isLiveNew
          ? h('div', { className: 'adc-note', key: 'n' }, t('liveNewHint'))
          : h('div', { className: 'adc-kv', key: 'k' }, [
            h('span', { key: 'a' }, t('firstSeen')), h('b', { key: 'b' }, fmtWhen(node.firstSeen)),
            h('span', { key: 'c' }, t('lastSeen')), h('b', { key: 'd' }, fmtWhen(node.lastSeen)),
            h('span', { key: 'e' }, t('best') + ' ' + t('totalReturn')),
            h('b', { key: 'f', className: signClass(node.best?.total_return) }, fmtPct(node.best?.total_return)),
            h('span', { key: 'g' }, t('latest') + ' ' + t('totalReturn')),
            h('b', { key: 'i', className: signClass(latest?.total_return) }, fmtPct(latest?.total_return)),
          ]),
        isLiveNew ? null : h('div', { style: { marginTop: '6px', display: 'flex', gap: '6px' } }, [
          h('button', {
            type: 'button',
            className: 'adc-btn',
            key: 'sel',
            'aria-pressed': selected ? 'true' : 'false',
            onClick: () => onSelect(node),
          }, selected ? '已选' : '查看该版本 run'),
          h('button', {
            type: 'button',
            className: 'adc-btn',
            key: 'cmp',
            'data-compare-version': node.label,
            'aria-pressed': inCompare ? 'true' : 'false',
            title: '把这个版本的最新 run 加入对比（选两个）',
            onClick: () => onCompare(node),
          }, inCompare ? '✓ 对比中' : '对比'),
        ]),
      ])
    }

    function RunDetail({ detail, t }) {
      if (detail === null) return h('div', { className: 'adc-empty' }, t('loading'))
      if (detail.ready === false) return h('div', { className: 'adc-empty' }, t('building') + '…')
      const run = detail.run || {}
      const perf = detail.perf
      const stats = detail.stats
      const bad = detail.metricsState !== 'ok'
      const equity = detail.equity
      const dd = detail.drawdown
      const bench = detail.benchmark

      const metricCards = [
        [t('totalReturn'), bad ? '—' : fmtPct(perf?.total_return), bad ? '' : signClass(perf?.total_return), rawHint(perf?.total_return)],
        [t('annualized'), bad ? '—' : fmtPct(perf?.annualized), bad ? '' : signClass(perf?.annualized), rawHint(perf?.annualized)],
        [t('maxDrawdown'), bad ? '—' : fmtDrawdown(perf?.max_drawdown), 'adc-neg', rawHint(perf?.max_drawdown)],
        [t('sharpe'), bad ? '—' : fmtNum(perf?.sharpe, 4), '', rawHint(perf?.sharpe)],
        [t('trades'), bad ? '—' : fmtInt(stats?.trades), '', rawHint(stats?.trades)],
        [t('winRate'), bad ? '—' : fmtPctPlain(stats?.win_rate), '', rawHint(stats?.win_rate)],
        [t('equityFinal'), bad ? '—' : fmtMoney(stats?.equity_final), '', rawHint(stats?.equity_final)],
        [t('fees'), bad ? '—' : fmtMoney(stats?.total_fees), '', rawHint(stats?.total_fees)],
        [t('obs'), bad ? '—' : fmtInt(perf?.obs), '', rawHint(perf?.obs)],
        [t('rejects'), bad ? '—' : fmtInt(stats?.rejects), '', rawHint(stats?.rejects)],
      ]

      const equitySeries = []
      if (!bad && equity && Array.isArray(equity.points) && equity.points.length > 1) {
        const base = equity.points[0][1]
        equitySeries.push({
          name: '策略',
          color: COLORS[0],
          values: equity.points.map(([, v]) => (base > 0 ? v / base : null)),
        })
        const benchSeries = (bench?.series ?? []).slice(0, 2)
        benchSeries.forEach((s, i) => {
          equitySeries.push({
            name: s.name,
            color: COLORS[(i + 1) % COLORS.length],
            values: s.points.map(([, v]) => (v === null || v === undefined ? null : 1 + v)),
          })
        })
      }
      const dates = equity && Array.isArray(equity.points) ? equity.points.map(([d]) => d) : []

      const ddSeries = dd && Array.isArray(dd.points) && dd.points.length > 1
        ? [{ name: t('drawdownCurve'), color: COLORS[4], values: dd.points.map(([, v]) => v) }]
        : []
      const ddDates = dd && Array.isArray(dd.points) ? dd.points.map(([d]) => d) : []

      const png = (detail.artifacts ?? []).find((a) => a.name === 'performance.png')

      return h('div', { key: 'detail' }, [
        h('div', { className: 'adc-colhead', key: 'head' }, [
          h('span', { key: 'n' }, t('colDetail')),
          h('span', { className: 'adc-sha', key: 'r' }, run.run || ''),
        ]),
        h('div', { className: 'adc-rmeta', key: 'meta', style: { marginBottom: '8px' } }, [
          h('span', { key: 'w' }, t('when') + ' ' + fmtWhen(run.when)),
          h('span', { key: 'm' }, t('mode') + ' ' + (run.mode || '—')),
          h('span', { key: 'r' }, t('window') + ' ' + (run.start || '—') + '~' + (run.end || '—')),
          h('span', { key: 's' }, 'sha8 ' + (run.strategy_sha256 ? run.strategy_sha256.slice(0, 8) : '—')),
        ]),
        bad
          ? h('div', { className: 'adc-banner bad', key: 'bad', 'data-metrics-state': detail.metricsState },
            h('div', null, '⚠ ' + t('metricsBad') + '（' + detail.metricsState + '）'),
            h('div', { className: 'adc-note' }, detail.metricsError || ''),
            h('div', { className: 'adc-note' }, t('metricsBadHint')))
          : null,
        h('div', { className: 'adc-metrics', key: 'grid', 'data-metrics-state': detail.metricsState },
          metricCards.map(([label, value, cls, raw], i) => h('div', { className: 'adc-metric', key: i }, [
            h('div', { className: 'adc-mlabel', key: 'l' }, label),
            h('div', { className: 'adc-mval ' + (cls || ''), key: 'v', title: raw ? '原值 ' + raw : '' }, value),
          ]))),
        h('div', { className: 'adc-chart', key: 'eq' }, [
          h('div', { className: 'adc-charthead', key: 'h' }, [
            h('span', { key: 't' }, t('equityCurve')),
            h('span', { className: 'adc-note', key: 'n' },
              t('pointsNote') + ' ' + (equity?.points?.length ?? 0) + ' / ' + t('csvRows') + ' ' + (equity?.rows ?? 0) +
              '（' + (equity?.sampled ? t('sampledNote') : t('notSampled')) + '）'),
          ]),
          h('div', { className: 'adc-legend', key: 'l' },
            equitySeries.map((s, i) => h('span', { key: i },
              h('span', { className: 'adc-swatch', style: { background: s.color } }), s.name))),
          bad ? h('div', { className: 'adc-empty', key: 'e' }, t('metricsBad'))
            : h(LineChart, { key: 'c', series: equitySeries, dates, percent: false, ariaLabel: 'equity' }),
        ]),
        h('div', { className: 'adc-chart', key: 'dd' }, [
          h('div', { className: 'adc-charthead', key: 'h' }, [
            h('span', { key: 't' }, t('drawdownCurve')),
            h('span', { className: 'adc-note', key: 'n' }, 'max ' + fmtPct(dd?.max)),
          ]),
          bad ? h('div', { className: 'adc-empty', key: 'e' }, t('metricsBad'))
            : h(LineChart, { key: 'c', series: ddSeries, dates: ddDates, percent: true, fill: true, ariaLabel: 'drawdown' }),
        ]),
        png && png.exists
          ? h('div', { className: 'adc-chart', key: 'png' }, [
            h('div', { className: 'adc-charthead', key: 'h' }, t('perfPng')),
            h('img', { key: 'i', className: 'adc-img', src: png.url, alt: 'performance.png', loading: 'lazy' }),
          ])
          : null,
        h('div', { className: 'adc-chart', key: 'rep' }, [
          h('div', { className: 'adc-charthead', key: 'h' }, t('reportMd') + (detail.reportTruncated ? '（已截断）' : '')),
          detail.reportMd
            ? renderMarkdown(detail.reportMd)
            : h('div', { className: 'adc-empty', key: 'e' }, '（没有 report.md）'),
        ]),
        h('div', { className: 'adc-chart', key: 'art' }, [
          h('div', { className: 'adc-charthead', key: 'h' }, t('artifacts')),
          h('div', { className: 'adc-kv', key: 'k' }, (detail.artifacts ?? []).flatMap((a, i) => [
            h('span', { key: 'n' + i, className: a.exists ? '' : 'adc-neg' }, a.name),
            h('b', { key: 'v' + i }, a.exists ? fmtBytes(a.size) : t('noArtifact')),
          ])),
        ]),
      ])
    }

    /* -------------------------------------------------------- 版本对比 */

    /** 把权益点列按各自首值归一到 1（两条曲线同轴对比的唯一公平口径）。 */
    const normalizeEquity = (equity) => {
      const points = equity && Array.isArray(equity.points) ? equity.points : []
      if (points.length === 0) return []
      const base = points[0][1]
      if (!(base > 0)) return points.map(() => null)
      return points.map(([, v]) => v / base)
    }

    const fmtParamValue = (v) => {
      if (v === null || v === undefined) return '—'
      if (typeof v === 'number') return String(v)
      if (typeof v === 'string') return v
      try {
        return JSON.stringify(v)
      } catch {
        return String(v)
      }
    }

    const fmtDeltaPct = (v, digits = 2) => (v === null || v === undefined
      ? '—'
      : (v >= 0 ? '+' : '') + (Number(v) * 100).toFixed(digits) + '%')
    const fmtDeltaNum = (v, digits = 4) => (v === null || v === undefined
      ? '—'
      : (v >= 0 ? '+' : '') + Number(v).toFixed(digits))
    const fmtDeltaInt = (v) => (v === null || v === undefined ? '—' : (v >= 0 ? '+' : '') + Number(v).toLocaleString('zh-CN'))

    /**
     * 版本/run 并排对比面板：指标差 + 计数差 + 参数 diff + 曲线叠加。
     * 数字全部来自 `/api/compare`（它又直接读两侧 run.json / metrics.json / csv，不做换算）。
     */
    function ComparePanel({ data, error, onExit, t }) {
      const [showBench, setShowBench] = useState(false)
      if (error !== null) return h('div', { className: 'adc-col' }, h('div', { className: 'adc-banner bad' }, error))
      if (data === null) return h('div', { className: 'adc-empty' }, t('loading'))
      if (data.ready === false) return h('div', { className: 'adc-empty' }, t('building') + '…')

      const a = data.a
      const b = data.b
      const badA = a.metricsState !== 'ok'
      const badB = b.metricsState !== 'ok'
      const val = (side, getter, bad) => (bad ? '—' : getter(side))

      const metricRows = [
        [t('totalReturn'), val(a, (s) => fmtPct(s.perf?.total_return), badA), val(b, (s) => fmtPct(s.perf?.total_return), badB),
          fmtDeltaPct(data.delta.total_return), signClass(data.delta.total_return)],
        [t('annualized'), val(a, (s) => fmtPct(s.perf?.annualized), badA), val(b, (s) => fmtPct(s.perf?.annualized), badB),
          fmtDeltaPct(data.delta.annualized), signClass(data.delta.annualized)],
        [t('maxDrawdown'), val(a, (s) => fmtDrawdown(s.perf?.max_drawdown), badA), val(b, (s) => fmtDrawdown(s.perf?.max_drawdown), badB),
          fmtDeltaPct(data.delta.max_drawdown), data.delta.max_drawdown === null ? '' : (data.delta.max_drawdown > 0 ? 'adc-neg' : 'adc-pos')],
        [t('sharpe'), val(a, (s) => fmtNum(s.perf?.sharpe, 4), badA), val(b, (s) => fmtNum(s.perf?.sharpe, 4), badB),
          fmtDeltaNum(data.delta.sharpe), signClass(data.delta.sharpe)],
        [t('trades'), val(a, (s) => fmtInt(s.stats?.trades), badA), val(b, (s) => fmtInt(s.stats?.trades), badB),
          fmtDeltaInt(data.delta.trades), ''],
        [t('winRate'), val(a, (s) => fmtPctPlain(s.stats?.win_rate), badA), val(b, (s) => fmtPctPlain(s.stats?.win_rate), badB),
          fmtDeltaPct(data.delta.win_rate), signClass(data.delta.win_rate)],
      ]

      const countRows = [
        ['决策行', 'decisions'],
        ['成交', 'trades'],
        ['拒单', 'rejects'],
        ['卖出', 'sells'],
        ['赢/亏', null],
      ].map(([label, key]) => {
        if (key === null) {
          return [label,
            badA ? '—' : fmtInt(a.stats?.wins) + ' / ' + fmtInt(a.stats?.losses),
            badB ? '—' : fmtInt(b.stats?.wins) + ' / ' + fmtInt(b.stats?.losses),
            '—', '']
        }
        const cell = data.counts[key]
        return [label,
          badA ? '—' : fmtInt(cell.a),
          badB ? '—' : fmtInt(cell.b),
          fmtDeltaInt(cell.delta), '']
      })

      const changedRows = (data.params?.rows ?? []).filter((row) => row.changed)
      const unchanged = data.params?.unchanged ?? []

      const valuesA = normalizeEquity(a.equity)
      const valuesB = normalizeEquity(b.equity)
      const series = [
        { name: 'A ' + (a.run?.run ?? '').slice(0, 15), color: COLORS[0], values: valuesA },
        { name: 'B ' + (b.run?.run ?? '').slice(0, 15), color: COLORS[1], values: valuesB },
      ]
      if (showBench) {
        const benchA = (a.benchmark?.series ?? [])[0]
        const benchB = (b.benchmark?.series ?? [])[0]
        if (benchA !== undefined) {
          series.push({ name: 'A 基准(' + benchA.name + ')', color: COLORS[2], values: benchA.points.map(([, v]) => (v === null ? null : 1 + v)) })
        }
        if (benchB !== undefined) {
          series.push({ name: 'B 基准(' + benchB.name + ')', color: COLORS[3], values: benchB.points.map(([, v]) => (v === null ? null : 1 + v)) })
        }
      }
      const sameLen = (a.equity?.points?.length ?? -1) === (b.equity?.points?.length ?? -2)
      const dates = sameLen ? (a.equity?.points ?? []).map(([d]) => d) : null

      return h('div', { 'data-compare': 'panel' }, [
        h('div', { className: 'adc-cmp-head', key: 'head' }, [
          h('span', { className: 'adc-colhead', key: 't', style: { margin: 0 } }, '版本对比'),
          h('span', { className: 'adc-spacer', key: 's' }),
          h('label', { key: 'bench', className: 'adc-note', style: { display: 'flex', gap: '4px', alignItems: 'center' } }, [
            h('input', {
              key: 'cb',
              type: 'checkbox',
              checked: showBench,
              onChange: (event) => setShowBench(event.target.checked),
              'data-role': 'compare-bench',
            }),
            '叠加基准',
          ]),
          h('button', { type: 'button', className: 'adc-btn', key: 'x', onClick: onExit, 'data-role': 'compare-exit' }, '退出对比'),
        ]),
        h('div', { className: 'adc-note', key: 'win' },
          'A：' + (a.run?.run ?? '') + '（' + (a.run?.start ?? '?') + '~' + (a.run?.end ?? '?') + '）　'
          + 'B：' + (b.run?.run ?? '') + '（' + (b.run?.start ?? '?') + '~' + (b.run?.end ?? '?') + '）'
          + (data.sameWindow ? '　区间相同' : '　⚠ 区间不同：指标不可直接横比，曲线按各自首日归一到 1')),
        (badA || badB)
          ? h('div', { className: 'adc-banner bad', key: 'bad' },
            '⚠ 未验证：' + (badA ? 'A ' + a.metricsState + '（' + (a.metricsError || '') + '）' : '')
            + (badB ? ' B ' + b.metricsState + '（' + (b.metricsError || '') + '）' : ''))
          : null,
        h('table', { className: 'adc-cmp-table', key: 'm', 'data-table': 'compare-metrics' }, [
          h('thead', { key: 'h' }, h('tr', { key: 'r' }, [
            h('th', { key: 'c0' }, '指标'),
            h('th', { key: 'c1' }, 'A'),
            h('th', { key: 'c2' }, 'B'),
            h('th', { key: 'c3' }, 'Δ (B−A)'),
          ])),
          h('tbody', { key: 'b' }, metricRows.map((row, i) => h('tr', { key: i }, [
            h('td', { key: 'l' }, row[0]),
            h('td', { key: 'a' }, row[1]),
            h('td', { key: 'b' }, row[2]),
            h('td', { key: 'd', className: row[4] || '' }, row[3]),
          ]))),
        ]),
        h('table', { className: 'adc-cmp-table', key: 'c', 'data-table': 'compare-counts' }, [
          h('thead', { key: 'h' }, h('tr', { key: 'r' }, [
            h('th', { key: 'c0' }, '决策 / 成交'),
            h('th', { key: 'c1' }, 'A'),
            h('th', { key: 'c2' }, 'B'),
            h('th', { key: 'c3' }, 'Δ (B−A)'),
          ])),
          h('tbody', { key: 'b' }, countRows.map((row, i) => h('tr', { key: i }, [
            h('td', { key: 'l' }, row[0]),
            h('td', { key: 'a' }, row[1]),
            h('td', { key: 'b' }, row[2]),
            h('td', { key: 'd' }, row[3]),
          ]))),
        ]),
        h('div', { className: 'adc-chart', key: 'params' }, [
          h('div', { className: 'adc-charthead', key: 'h' },
            '参数 diff（run.json.params）：变了 ' + changedRows.length + ' 项 / 未变 ' + unchanged.length + ' 项'),
          changedRows.length === 0
            ? h('div', { className: 'adc-empty', key: 'e' }, '两侧 params 完全相同')
            : h('table', { className: 'adc-cmp-table', key: 't', 'data-table': 'params-diff' }, [
              h('thead', { key: 'h' }, h('tr', { key: 'r' }, [
                h('th', { key: 'c0' }, '键'),
                h('th', { key: 'c1' }, 'A'),
                h('th', { key: 'c2' }, 'B'),
                h('th', { key: 'c3' }, '变化'),
              ])),
              h('tbody', { key: 'b' }, changedRows.map((row) => h('tr', {
                key: row.key, className: 'changed', 'data-param-changed': row.key,
              }, [
                h('td', { key: 'k' }, row.key),
                h('td', { key: 'a' }, fmtParamValue(row.a) + (row.onlyInB ? '（无）' : '')),
                h('td', { key: 'b' }, fmtParamValue(row.b) + (row.onlyInA ? '（无）' : '')),
                h('td', { key: 'd' }, '→'),
              ]))),
            ]),
          h('div', { className: 'adc-note', key: 'u', 'data-params-unchanged': String(unchanged.length) },
            '未变：' + (unchanged.length === 0 ? '（无）' : unchanged.join('、'))),
        ]),
        h('div', { className: 'adc-chart', key: 'chart' }, [
          h('div', { className: 'adc-charthead', key: 'h' }, [
            h('span', { key: 't' }, '权益曲线叠加（各自归一到 1）'),
            h('span', { className: 'adc-note', key: 'n' },
              'A ' + (a.equity?.rows ?? 0) + ' 行/' + valuesA.length + ' 点　B ' + (b.equity?.rows ?? 0) + ' 行/' + valuesB.length + ' 点'
              + (sameLen ? '　（同长度，横轴用 A 的日期）' : '　（长度不同，横轴=各自第 N 个点）')),
          ]),
          h('div', { className: 'adc-legend', key: 'l' },
            series.map((s, i) => h('span', { key: i },
              h('span', { className: 'adc-swatch', style: { background: s.color } }), s.name))),
          h(LineChart, { key: 'c', series, dates, percent: false, ariaLabel: 'compare-equity' }),
        ]),
      ])
    }

    function CanvasPanel({ canvas, onClose, t }) {
      const [openFile, setOpenFile] = useState(null)
      const [textCache, setTextCache] = useState({})
      const files = canvas?.files ?? []
      useEffect(() => {
        if (openFile === null) return
        const file = files.find((f) => f.name === openFile)
        if (file === undefined || file.kind !== 'md' || textCache[openFile] !== undefined) return
        let alive = true
        fetch(file.url, { credentials: 'same-origin' })
          .then((r) => r.text())
          .then((text) => { if (alive) setTextCache((prev) => ({ ...prev, [openFile]: text })) })
          .catch(() => { if (alive) setTextCache((prev) => ({ ...prev, [openFile]: '（读取失败）' })) })
        return () => { alive = false }
      }, [openFile, files, textCache])

      return h('div', { className: 'adc-drawer', 'data-slot': 'adata-canvas' }, [
        h('div', { className: 'adc-drawerhead', key: 'h' }, [
          h('span', { className: 'adc-title', key: 't' }, t('canvas')),
          h('span', { className: 'adc-note', key: 'p' }, t('canvasHint') + '：' + (canvas?.root ?? '')),
          h('span', { className: 'adc-spacer', key: 's' }),
          h('button', { type: 'button', className: 'adc-btn', key: 'c', onClick: onClose }, t('canvasClose')),
        ]),
        files.length === 0
          ? h('div', { className: 'adc-empty', key: 'e' }, t('emptyCanvas'))
          : h('div', { className: 'adc-canvasgrid', key: 'g' }, files.map((file) => h('div', {
            className: 'adc-canvasitem',
            key: file.name,
            'data-canvas-file': file.name,
          }, [
            h('div', { className: 'adc-canvasname', key: 'n' }, [
              h('span', { key: 'a' }, file.name),
              h('span', { className: 'adc-kind', key: 'b' }, file.kind + ' · ' + fmtBytes(file.size)),
            ]),
            file.kind === 'svg' || file.kind === 'png'
              ? h('img', { key: 'i', className: 'adc-img', src: file.url, alt: file.name, loading: 'lazy' })
              : null,
            file.kind === 'md'
              ? h('div', { key: 'm' }, [
                h('button', {
                  type: 'button',
                  className: 'adc-btn',
                  key: 'b',
                  onClick: () => setOpenFile(openFile === file.name ? null : file.name),
                }, openFile === file.name ? '收起' : '展开'),
                openFile === file.name
                  ? h('div', { key: 't', style: { marginTop: '6px', maxHeight: '260px', overflow: 'auto' } },
                    textCache[file.name] === undefined
                      ? h('div', { className: 'adc-empty' }, t('loading'))
                      : renderMarkdown(textCache[file.name]))
                  : null,
              ])
              : null,
          ]))),
      ])
    }

    /* ------------------------------------------------------------ 主视图 */

    /* ------------------------------------------- P1-2 三模块（健康/门禁/实盘） */

    const statusChipClass = (status) => {
      if (status === 'ok') return 'ok'
      if (status === 'stale') return 'dormant'
      if (status === 'missing') return 'bad'
      return 'unknown'
    }

    /**
     * 数据健康：11 个 section 卡片 + summary。
     * ⚠️ md_tools status 实测 ~20 秒 ⇒ GET 只读缓存；缓存过期才由本组件**显式**触发一次采集，
     *    刷新页面不会反复跑（采集期间显示进度）。
     */
    function HealthSection({ t }) {
      const [state, setState] = useState(null)
      const [error, setError] = useState(null)
      const [refreshing, setRefreshing] = useState(false)
      const askedRef = useRef(false)

      useEffect(() => {
        let alive = true
        const load = async () => {
          try {
            const data = await apiGet('/health')
            if (!alive) return
            setState(data)
            setError(null)
            const stale = data.ready !== true || (data.ageMs ?? Infinity) > data.ttlMs
            if (stale && !data.running && !askedRef.current) {
              askedRef.current = true
              setRefreshing(true)
              fetch(API + '/health/refresh', { method: 'POST', credentials: 'same-origin' })
                .catch(() => {})
                .finally(() => { if (alive) setRefreshing(false) })
            }
          } catch (err) {
            if (alive) setError(String(err.message || err))
          }
        }
        void load()
        const timer = setInterval(load, 1500)
        return () => { alive = false; clearInterval(timer) }
      }, [])

      if (error !== null) return h('div', { className: 'adc-col' }, h('div', { className: 'adc-banner bad' }, error))
      if (state === null) return h('div', { className: 'adc-empty' }, t('loading'))

      const data = state.data
      const summary = data?.summary ?? null
      const sections = data?.sections ?? []
      const busy = state.running === true
      /* 卡片右上角要写「采集于 hh:mm:ss」—— 别让人把 latest 当成实时读数 */
      const collectedAt = (() => {
        const raw = state.cachedAt
        if (typeof raw !== 'string') return null
        const hit = /(\d{2}:\d{2}:\d{2})/.exec(raw)
        return hit === null ? null : hit[1]
      })()

      return h('div', { className: 'adc-section', 'data-section': 'health' }, [
        h('div', { className: 'adc-head', key: 'head' }, [
          h('span', { className: 'adc-title', key: 't' }, '数据健康'),
          h('span', { className: 'adc-sub', key: 's' }, 'md_tools status --json · 11 个 section'),
          h('span', { className: 'adc-spacer', key: 'sp' }),
          busy
            ? h('span', { className: 'adc-chip dormant', key: 'b' }, '采集状态中…')
            : state.ready
              ? h('span', { className: 'adc-chip ' + (data?.all_ok ? 'ok' : 'dormant'), key: 'b' },
                data?.all_ok ? '全绿' : '有非 ok 项')
              : h('span', { className: 'adc-chip unknown', key: 'b' }, '尚未采集'),
          h('span', { className: 'adc-note', key: 'c' },
            state.cachedAt === null ? '' : '采集于 ' + state.cachedAt + '（' + (state.lastMs ?? '?') + 'ms）'),
          h('button', {
            type: 'button', className: 'adc-btn', key: 'r', 'data-role': 'health-refresh',
            onClick: () => {
              setRefreshing(true)
              fetch(API + '/health/refresh', { method: 'POST', credentials: 'same-origin' })
                .catch(() => {})
                .finally(() => setRefreshing(false))
            },
          }, busy || refreshing ? '采集中…' : '重新采集'),
        ]),
        state.error !== null ? h('div', { className: 'adc-banner bad', key: 'err' }, state.error) : null,
        summary !== null
          ? h('div', { className: 'adc-metrics', key: 'sum' }, [
            ['stale', summary.stale], ['missing', summary.missing], ['busy', summary.busy],
            ['judged', summary.judged], ['not_judged', (summary.not_judged ?? []).length],
          ].map(([label, value]) => h('div', { className: 'adc-metric', key: label }, [
            h('div', { className: 'adc-mlabel', key: 'l' }, label),
            h('div', {
              className: 'adc-mval ' + (label === 'stale' || label === 'missing' ? (value > 0 ? 'adc-neg' : '') : ''),
              key: 'v',
            }, String(value ?? '—')),
          ])))
          : null,
        summary !== null && (summary.not_judged ?? []).length > 0
          ? h('div', { className: 'adc-banner info', key: 'nj', 'data-role': 'health-not-judged' },
            '未纳入判定（只报不判）：' + summary.not_judged.join('、')
            + (summary.not_judged_stale?.length ? '　其中 stale：' + summary.not_judged_stale.join('、') : ''))
          : null,
        h('div', { className: 'adc-canvasgrid', key: 'cards', 'data-cards': String(sections.length) },
          sections.map((s) => {
            /* crypto 这类域的 detail.tables 里带逐档位水位（kline:1m / 1h / 1d）——
               老板原话「crypto 从没有 ok 过」的展示层解法：把分档位落后摊开，而不是只给一个 stale 徽标。 */
            const tables = s.detail?.tables ?? {}
            const freqRows = ['1m', '1h', '1d']
              .map((freq) => ({ freq, row: tables['kline:' + freq] }))
              .filter((item) => item.row !== undefined && item.row !== null)
            const judged = s.judged === true
            return h('div', {
              className: 'adc-canvasitem',
              key: s.name,
              'data-health-section': s.name,
              'data-judged': judged ? 'true' : 'false',
              'data-has-freq': freqRows.length > 0 ? 'true' : 'false',
              style: freqRows.length > 0 ? { gridColumn: 'span 2' } : undefined,
            }, [
              h('div', { className: 'adc-cardhead', key: 'h' }, [
                h('span', { className: 'adc-canvasname', key: 'n', style: { marginBottom: 0 } },
                  h('span', { key: 'a' }, s.name)),
                judged
                  ? h('span', { className: 'adc-chip ' + statusChipClass(s.status), key: 'b', 'data-chip': 'status' },
                    s.status ?? '—')
                  : h('span', { className: 'adc-chip unj', key: 'b', 'data-chip': 'not-judged', title: '该域只报不判' },
                    '只报不判'),
                h('span', { className: 'adc-spacer', key: 'sp' }),
                h('span', { className: 'adc-note', key: 'meta', 'data-card-meta': 'latest+collected' },
                  '最新 ' + (s.latest ?? '—') + (collectedAt === null ? '' : ' · 采集于 ' + collectedAt)),
              ]),
              judged
                ? null
                : h('div', { className: 'adc-note', key: 'unj-note', 'data-role': 'not-judged-note' },
                  '只报不判（' + (s.status ?? '—') + '）：数据源判定见 md_tools status，本卡只报不判'),
              freqRows.length > 0
                ? h('table', { className: 'adc-cmp-table', key: 'freq', 'data-table': 'health-freq' }, [
                  h('thead', { key: 'th' }, h('tr', { key: 'r' }, [
                    h('th', { key: 'c0' }, '档位'),
                    h('th', { key: 'c1' }, '落后'),
                    h('th', { key: 'c2' }, '新鲜标的'),
                    h('th', { key: 'c3' }, '覆盖率'),
                    h('th', { key: 'c4' }, '水位'),
                  ])),
                  h('tbody', { key: 'tb' }, freqRows.map(({ freq, row }) => h('tr', {
                    key: freq, 'data-freq': freq,
                  }, [
                    h('td', { key: 'f' }, freq),
                    h('td', {
                      key: 'lag',
                      className: (row.median_lag_hours ?? 0) > 26 ? 'adc-neg' : '',
                      title: '中位落后 ' + (row.median_lag_hours ?? '?') + ' 小时（p90 ' + (row.p90_lag_hours ?? '?') + '）',
                    }, row.median_lag_hours === undefined || row.median_lag_hours === null
                      ? '—'
                      : Math.floor(row.median_lag_hours) + 'h'),
                    h('td', { key: 'fresh' },
                      (row.symbols_fresh ?? '—') + '/' + (row.symbols_total ?? '—')),
                    h('td', {
                      key: 'cov',
                      className: row.coverage === 'PASS' ? '' : 'adc-neg',
                    }, row.coverage ?? '—'),
                    h('td', { key: 'w' }, String(row.latest ?? '—')),
                  ]))),
                ])
                : null,
              h('div', { className: 'adc-kv', key: 'k' }, [
                h('span', { key: 'l2' }, '判定'), h('b', { key: 'v2' }, judged ? '纳入' : '只报不判'),
                ...(freqRows.length === 0
                  ? [h('span', { key: 'l1' }, '最新'), h('b', { key: 'v1' }, s.latest ?? '—')]
                  : []),
              ]),
              h('div', { className: 'adc-note', key: 'note', title: s.note ?? '' }, String(s.note ?? '').slice(0, 220)),
            ])
          })),
      ])
    }

    /**
     * 门禁：域清单（--dry-run --full --json）+ 最近一次运行结果。
     * 🔴 刷新页面**不会**跑任何域：GET 只读缓存；运行只由按钮触发（POST /api/gate/run）。
     */
    function GateSection({ t }) {
      const [domains, setDomains] = useState(null)
      const [state, setState] = useState(null)
      const [error, setError] = useState(null)
      const [filter, setFilter] = useState('')
      const [cls, setCls] = useState('all')
      const askedRef = useRef(false)

      useEffect(() => {
        let alive = true
        const load = async () => {
          try {
            const [d, s] = await Promise.all([apiGet('/gate/domains'), apiGet('/gate/state')])
            if (!alive) return
            setDomains(d)
            setState(s)
            setError(null)
            if (d.ready !== true && d.running !== true && !askedRef.current) {
              askedRef.current = true
              fetch(API + '/gate/domains/refresh', { method: 'POST', credentials: 'same-origin' }).catch(() => {})
            }
          } catch (err) {
            if (alive) setError(String(err.message || err))
          }
        }
        void load()
        const timer = setInterval(load, 1500)
        return () => { alive = false; clearInterval(timer) }
      }, [])

      const runGate = (body) => {
        fetch(API + '/gate/run', {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'content-type': 'application/json' },
          body: JSON.stringify(body),
        }).catch(() => {})
      }

      if (error !== null) return h('div', { className: 'adc-col' }, h('div', { className: 'adc-banner bad' }, error))
      if (domains === null || state === null) return h('div', { className: 'adc-empty' }, t('loading'))

      const data = domains.data
      const all = data?.domains ?? []
      const shown = all.filter((row) => (cls === 'all' || row.class === cls)
        && (filter === '' || String(row.domain).toLowerCase().includes(filter.toLowerCase())))
      const last = state.last
      const running = state.running === true

      return h('div', { className: 'adc-section', 'data-section': 'gate' }, [
        h('div', { className: 'adc-head', key: 'head' }, [
          h('span', { className: 'adc-title', key: 't' }, '门禁'),
          h('span', { className: 'adc-sub', key: 's' },
            (data?.will_run ?? all.length) + ' 个域 · 全量约 ' + (data?.est_minutes ?? '?') + ' 分钟 · **刷新不会触发任何域**'),
          h('span', { className: 'adc-spacer', key: 'sp' }),
          running
            ? h('span', { className: 'adc-chip dormant', key: 'r', 'data-role': 'gate-running' },
              '运行中 ' + Math.round((state.elapsedMs ?? 0) / 1000) + 's · ' + (state.args ?? []).join(' '))
            : h('span', { className: 'adc-chip unknown', key: 'r' }, '空闲'),
          h('button', {
            type: 'button', className: 'adc-btn', key: 'sec', 'data-role': 'gate-run-sec',
            disabled: running, onClick: () => runGate({ tier: 'sec' }),
          }, '跑 sec 档（27 域）'),
          h('button', {
            type: 'button', className: 'adc-btn', key: 'dev', 'data-role': 'gate-run-dev',
            disabled: running, onClick: () => runGate({ tier: 'dev' }),
          }, '跑 dev 档（46 域）'),
        ]),
        h('div', { className: 'adc-note', key: 'warn' },
          '⚠ 全量（' + (data?.will_run ?? '?') + ' 域 / ~' + (data?.est_minutes ?? '?') + ' 分钟）不允许从界面触发；要全量请在终端跑 `门禁.py --full --yes`。'),
        last !== null && last !== undefined
          ? h('div', { className: 'adc-card', key: 'last', 'data-role': 'gate-last' }, [
            h('div', { className: 'adc-verhead', key: 'h' }, [
              h('span', { className: 'adc-vlabel', key: 'a' }, '最近一次运行'),
              h('span', {
                className: 'adc-chip ' + (last.rc === 0 ? 'ok' : 'bad'),
                key: 'b',
              }, 'rc=' + last.rc),
              h('span', { className: 'adc-sha', key: 'c' }, (last.args ?? []).join(' ')),
            ]),
            h('div', { className: 'adc-kv', key: 'k' }, [
              h('span', { key: 'l1' }, '时间'), h('b', { key: 'v1' }, last.at),
              h('span', { key: 'l2' }, '覆盖'), h('b', { key: 'v2' }, String(last.coverage) + ' 域'),
              h('span', { key: 'l3' }, '耗时'), h('b', { key: 'v3' }, (last.ms / 1000).toFixed(1) + 's'),
              h('span', { key: 'l4' }, '失败域'), h('b', { key: 'v4', className: (last.failed ?? []).length > 0 ? 'adc-neg' : '' },
                (last.failed ?? []).join('、') || '（无）'),
              h('span', { key: 'l5' }, 'WARN 域'), h('b', { key: 'v5' }, (last.warned ?? []).join('、') || '（无）'),
            ]),
            (last.gates ?? []).length > 0
              ? h('table', { className: 'adc-cmp-table', key: 'tb', 'data-table': 'gate-result' }, [
                h('thead', { key: 'h' }, h('tr', { key: 'r' }, [
                  h('th', { key: 'c0' }, '域'), h('th', { key: 'c1' }, 'rc'),
                  h('th', { key: 'c2' }, '耗时'), h('th', { key: 'c3' }, '判读'),
                ])),
                h('tbody', { key: 'b' }, last.gates.map((g, i) => h('tr', { key: i }, [
                  h('td', { key: 'n' }, g.name),
                  h('td', { key: 'r', className: g.rc === 0 ? '' : 'adc-neg' }, String(g.rc)),
                  h('td', { key: 's' }, String(g.seconds) + 's'),
                  h('td', { key: 'v' }, (g.verdict ?? '') + (g.warn ? ' +WARN' : '') + (g.skip ? ' +SKIP' : '')),
                ]))),
              ])
              : null,
          ])
          : h('div', { className: 'adc-note', key: 'nolast' }, '还没有从仪表台跑过门禁（点上面的按钮开始；结果会落盘，刷新还在）'),
        h('div', { className: 'adc-tools', key: 'tools', style: { marginTop: '8px' } }, [
          h('input', {
            key: 'q', className: 'adc-input', placeholder: '筛域名…', value: filter,
            onChange: (event) => setFilter(event.target.value), 'data-role': 'gate-filter',
          }),
          h('select', {
            key: 'c', className: 'adc-input', style: { width: '130px', flex: '0 0 auto' },
            value: cls, onChange: (event) => setCls(event.target.value), 'data-role': 'gate-class',
          }, [
            h('option', { key: 'all', value: 'all' }, '全部类'),
            h('option', { key: 'struct', value: 'struct' }, 'struct'),
            h('option', { key: 'code', value: 'code' }, 'code'),
            h('option', { key: 'data', value: 'data' }, 'data'),
            h('option', { key: 'external', value: 'external' }, 'external'),
            h('option', { key: 'meta', value: 'meta' }, 'meta'),
          ]),
          h('span', { className: 'adc-note', key: 'n' }, shown.length + ' / ' + all.length + ' 域'),
        ]),
        h('table', { className: 'adc-cmp-table', key: 'domains', 'data-table': 'gate-domains', 'data-rows': String(shown.length) }, [
          h('thead', { key: 'h' }, h('tr', { key: 'r' }, [
            h('th', { key: 'c0' }, '域'), h('th', { key: 'c1' }, '类'),
            h('th', { key: 'c2' }, 'p50 耗时'), h('th', { key: 'c3' }, '操作'),
          ])),
          h('tbody', { key: 'b' }, shown.map((row) => h('tr', { key: row.domain, 'data-domain': row.domain }, [
            h('td', { key: 'n' }, row.domain),
            h('td', { key: 'c' }, row.class),
            h('td', { key: 's' }, String(row.cost_p50_s) + 's'),
            h('td', { key: 'a' }, h('button', {
              type: 'button', className: 'adc-btn', key: 'b',
              'data-run-domain': row.domain,
              disabled: running,
              onClick: () => runGate({ tier: 'only', only: row.domain }),
            }, '跑此域')),
          ]))),
        ]),
      ])
    }

    /** 实盘：只读台账/持仓/操作单。🔴 信号=建议 · 持仓=事实 · 不自动下单 —— 页面上没有下单/改台账入口。 */
    function LiveSection({ t }) {
      const [overview, setOverview] = useState(null)
      const [error, setError] = useState(null)
      const [picked, setPicked] = useState(null)
      const [report, setReport] = useState(null)
      const [reportError, setReportError] = useState(null)

      useEffect(() => {
        let alive = true
        apiGet('/live').then((data) => { if (alive) setOverview(data) }).catch((err) => { if (alive) setError(String(err.message || err)) })
        return () => { alive = false }
      }, [])

      useEffect(() => {
        if (picked === null) return undefined
        let alive = true
        setReport(null)
        setReportError(null)
        apiGet('/live/report?strategy=' + encodeURIComponent(picked.strategy) + '&date=' + encodeURIComponent(picked.date))
          .then((data) => { if (alive) setReport(data) })
          .catch((err) => { if (alive) setReportError(String(err.message || err)) })
        return () => { alive = false }
      }, [picked])

      if (error !== null) return h('div', { className: 'adc-col' }, h('div', { className: 'adc-banner bad' }, error))
      if (overview === null) return h('div', { className: 'adc-empty' }, t('loading'))

      const runs = overview.runs ?? []
      const positions = overview.positions ?? {}
      const s = report?.summary ?? null

      /**
       * 实盘按类别分块（老板 2026-11-06：「实盘按类别分开，A股与ETF，加密，期货」）。
       * 分类规则**只按名字**，且规则写在页面上，不猜：
       *   `fut*` → 期货　`crypto*` → 加密　`b2_*`/`etf_*`/`csi*` → A股与ETF
       *   其余 → 仍放 A股与ETF，但行上标「域名未知」（拿不准就标出来，不自己编归属）。
       */
      const classifyLive = (name) => {
        const n = String(name ?? '')
        if (/^fut/i.test(n)) return { id: 'fut', unknown: false }
        if (/^crypto/i.test(n)) return { id: 'crypto', unknown: false }
        if (/^(b2_|etf_|csi)/i.test(n)) return { id: 'ashare', unknown: false }
        return { id: 'ashare', unknown: true }
      }
      const CATEGORIES = [
        { id: 'ashare', label: 'A 股与 ETF', empty: '暂无 A 股 / ETF 策略或账户' },
        { id: 'crypto', label: '加密', empty: '暂无加密策略或账户' },
        { id: 'fut', label: '期货', empty: '暂无期货策略（期货域还没有策略，按老板原话「可以不做，或留空」——这块保留占位）' },
      ]
      const grouped = { ashare: { runs: [], strategies: [] }, crypto: { runs: [], strategies: [] }, fut: { runs: [], strategies: [] } }
      for (const row of runs) {
        const cls = classifyLive(row.strategy)
        grouped[cls.id].runs.push({ ...row, _unknown: cls.unknown })
      }
      for (const name of overview.strategies ?? []) {
        const cls = classifyLive(name)
        grouped[cls.id].strategies.push({ name, _unknown: cls.unknown })
      }

      const runTable = (rows, catId) => h('table', {
        className: 'adc-cmp-table', key: 'runs-' + catId, 'data-table': 'live-runs', 'data-category': catId,
      }, [
        h('thead', { key: 'h' }, h('tr', { key: 'r' }, [
          h('th', { key: 'c0' }, '策略'),
          h('th', { key: 'c1' }, '日期'),
          h('th', { key: 'c2' }, '判定'),
          h('th', { key: 'c3' }, '候选'),
          h('th', { key: 'c4' }, '退出建议'),
          h('th', { key: 'c5' }, '拦截'),
          h('th', { key: 'c6' }, '持仓'),
          h('th', { key: 'c7' }, '秒'),
        ])),
        h('tbody', { key: 'b' }, rows.map((row) => h('tr', {
          key: row.strategy + row.date,
          'data-live-run': row.strategy + '@' + row.date,
          'data-unknown-domain': row._unknown ? 'true' : undefined,
          onClick: () => setPicked({ strategy: row.strategy, date: row.date }),
          style: { cursor: 'pointer' },
          className: picked !== null && picked.strategy === row.strategy && picked.date === row.date ? 'changed' : '',
        }, [
          h('td', { key: 's' }, [
            h('span', { key: 'n' }, row.strategy),
            row._unknown
              ? h('span', { className: 'adc-chip unknown', key: 'u', style: { marginLeft: '4px' } }, '域名未知')
              : null,
          ]),
          h('td', { key: 'd' }, row.date),
          h('td', { key: 'v', className: row.verdict === 'ok' ? '' : 'adc-neg' }, row.verdict),
          h('td', { key: 'c' }, String(row.summary?.candidates ?? '—')),
          h('td', { key: 'e' }, String(row.summary?.exit_suggests ?? '—')),
          h('td', { key: 'b' }, String(row.summary?.blocks ?? '—')),
          h('td', { key: 'p' }, String(row.summary?.positions ?? '—')),
          h('td', { key: 't' }, String(row.seconds ?? '—')),
        ]))),
      ])

      const categoryBlock = (cat) => {
        const bucket = grouped[cat.id]
        const total = bucket.runs.length + bucket.strategies.length
        return h('div', {
          className: 'adc-livecat',
          key: 'cat-' + cat.id,
          'data-live-category': cat.id,
          'data-live-category-count': String(bucket.strategies.length),
        }, [
          h('div', { className: 'adc-livecathead', key: 'h' }, [
            h('span', { className: 'adc-title', key: 't', style: { fontSize: '13px' } }, cat.label),
            h('span', { className: 'adc-chip ' + (total === 0 ? 'unknown' : 'ok'), key: 'c' },
              bucket.strategies.length + ' 个策略/账户 · ' + bucket.runs.length + ' 条运行'),
          ]),
          total === 0
            ? h('div', { className: 'adc-empty', key: 'e', 'data-live-empty': cat.id }, cat.empty)
            : h('div', { key: 'body' }, [
              bucket.strategies.length > 0
                ? h('div', { className: 'adc-canvasgrid', key: 'pos' }, bucket.strategies.map((item) => {
                  const p = positions[item.name] ?? {}
                  return h('div', { className: 'adc-canvasitem', key: item.name, 'data-live-position': item.name }, [
                    h('div', { className: 'adc-canvasname', key: 'n' }, [
                      h('span', { key: 'a' }, item.name),
                      item._unknown
                        ? h('span', { className: 'adc-chip unknown', key: 'u' }, '域名未知')
                        : null,
                      h('span', { className: 'adc-chip ' + (p.ok ? 'ok' : 'bad'), key: 'b' }, p.ok ? '持仓可读' : 'CLI 拒绝'),
                    ]),
                    p.ok
                      ? h('div', { className: 'adc-kv', key: 'k' }, [
                        h('span', { key: 'l1' }, '现金'), h('b', { key: 'v1' }, fmtMoney(p.cash)),
                        h('span', { key: 'l2' }, '持仓数'), h('b', { key: 'v2' }, String(p.positions?.length ?? 0)),
                      ])
                      : h('div', { className: 'adc-note', key: 'e', title: p.error?.message ?? '' },
                        String(p.error?.message ?? '读不到').slice(0, 220)),
                  ])
                }))
                : null,
              bucket.runs.length > 0 ? runTable(bucket.runs, cat.id) : null,
            ]),
        ])
      }

      return h('div', { className: 'adc-section', 'data-section': 'live' }, [
        h('div', { className: 'adc-banner warn', key: 'rule', 'data-role': 'live-rule' },
          h('div', null, '🔴 信号=建议 · 持仓=事实 · 不自动下单'),
          h('div', { className: 'adc-note' }, '本页只读：不提供下单、不改台账、不动持仓。台账口径以 apps\\live 为准。')),
        h('div', { className: 'adc-head', key: 'head' }, [
          h('span', { className: 'adc-title', key: 't' }, '实盘台账'),
          h('span', { className: 'adc-sub', key: 's' },
            runs.length + ' 条运行记录 · ' + (overview.strategies ?? []).length + ' 个策略/账户 · python -m live logs/positions/report --json'),
          h('span', { className: 'adc-spacer', key: 'sp' }),
          h('span', { className: 'adc-note', key: 'c' }, overview.cached ? '缓存' : '刚取'),
        ]),
        h('div', { className: 'adc-note', key: 'clsrule', 'data-role': 'live-classify-rule', style: { margin: '0 14px 8px' } },
          '分类规则（只按名字，不猜归属）：`fut*` → 期货　`crypto*` → 加密　`b2_*` / `etf_*` / `csi*` → A股与ETF　其余 → A股与ETF 并标「域名未知」。'),
        ...CATEGORIES.map(categoryBlock),
        picked !== null
          ? h('div', { className: 'adc-chart', key: 'detail', 'data-role': 'live-report' }, [
            h('div', { className: 'adc-charthead', key: 'h' },
              '操作单 · ' + picked.strategy + ' · ' + picked.date + (report?.mode ? '（' + report.mode + '）' : '')),
            reportError !== null
              ? h('div', { className: 'adc-banner bad', key: 'e' }, reportError)
              : report === null
                ? h('div', { className: 'adc-empty', key: 'l' }, t('loading'))
                : h('div', { key: 'body' }, [
                  h('div', { className: 'adc-metrics', key: 'm' }, [
                    ['守门', s?.gate?.ok === true ? '通过' : '不通过'],
                    ['候选', String((s?.candidates ?? []).length)],
                    ['目标持仓', String((s?.targetHold ?? []).length)],
                    ['计划退出', String((s?.plannedExits ?? []).length)],
                    ['卖出建议', String((s?.suggestions?.sells ?? []).length)],
                    ['拦截', String((s?.suggestions?.blocks ?? []).length)],
                  ].map(([label, value]) => h('div', { className: 'adc-metric', key: label }, [
                    h('div', { className: 'adc-mlabel', key: 'l' }, label),
                    h('div', { className: 'adc-mval', key: 'v' }, value),
                  ]))),
                  h('div', { className: 'adc-kv', key: 'k' }, [
                    h('span', { key: 'l1' }, '生成时间'), h('b', { key: 'v1' }, s?.generatedAt ?? '—'),
                    h('span', { key: 'l2' }, '策略 sha'), h('b', { key: 'v2' }, String(s?.strategySha ?? '').slice(0, 12)),
                    h('span', { key: 'l3' }, '操作单'), h('b', { key: 'v3' }, report.markdownPath ?? '—'),
                  ]),
                  (s?.positions ?? []).length > 0
                    ? h('table', { className: 'adc-cmp-table', key: 'pos' }, [
                      h('thead', { key: 'h' }, h('tr', { key: 'r' }, [
                        h('th', { key: 'c0' }, '代码'), h('th', { key: 'c1' }, '数量'),
                        h('th', { key: 'c2' }, '成本'), h('th', { key: 'c3' }, '现价'),
                      ])),
                      h('tbody', { key: 'b' }, (s.positions ?? []).slice(0, 30).map((p, i) => h('tr', { key: i }, [
                        h('td', { key: 'c' }, String(p.code ?? p.ts_code ?? '—')),
                        h('td', { key: 'q' }, String(p.qty ?? p.quantity ?? '—')),
                        h('td', { key: 'b' }, String(p.cost ?? p.avg_cost ?? '—')),
                        h('td', { key: 'p' }, String(p.price ?? p.last ?? '—')),
                      ]))),
                    ])
                    : h('div', { className: 'adc-note', key: 'nopos' }, '该日无持仓（positions=[]）'),
                  h('div', { className: 'adc-note', key: 'sha' },
                    '口径：信号=建议、持仓=事实、不自动下单。此面板只是把 `python -m live report` 的 JSON 读出来展示。'),
                ]),
          ])
          : h('div', { className: 'adc-note', key: 'pick' }, '点上面任意一行看那天的操作单（候选 / 退出建议 / 持仓 / 守门）'),
      ])
    }

    function ConsoleView() {
      const [status, setStatus] = useState(null)
      const [statusError, setStatusError] = useState(null)
      const [list, setList] = useState(null)
      const [query, setQuery] = useState('')
      const [sort, setSort] = useState('active')
      const [selected, setSelected] = useState(null)
      const [versions, setVersions] = useState(null)
      const [versionError, setVersionError] = useState(null)
      const [pickedVersion, setPickedVersion] = useState(null)
      const [detail, setDetail] = useState(null)
      const [detailError, setDetailError] = useState(null)
      const [canvas, setCanvas] = useState(null)
      const [canvasOpen, setCanvasOpen] = useState(false)
      /* 页面分区：策略研发（默认）/ 数据健康 / 门禁 / 实盘 —— 四个是同一 tab 内的分区，不挤掉策略研发 */
      const [section, setSection] = useState('strategy')
      /* 两栏可收起（本次会话内记住即可，不持久化）：收起后回测详情自动占满剩余宽度 */
      const [listCollapsed, setListCollapsed] = useState(false)
      const [versionsCollapsed, setVersionsCollapsed] = useState(false)
      /* 对比选择：最多两个 {label, run}（同策略内的版本/run） */
      const [compare, setCompare] = useState([])
      const [compareData, setCompareData] = useState(null)
      const [compareError, setCompareError] = useState(null)
      const [tick, setTick] = useState(0)

      /* 索引状态：建索引期间轮询（C5：不白屏，显示进度） */
      useEffect(() => {
        let alive = true
        const load = async () => {
          try {
            const s = await apiGet('/status')
            if (!alive) return
            setStatus(s)
            setStatusError(null)
          } catch (error) {
            if (alive) setStatusError(String(error.message || error))
          }
        }
        void load()
        const timer = setInterval(load, POLL_MS)
        return () => { alive = false; clearInterval(timer) }
      }, [tick])

      const ready = status !== null && status.hasIndex === true && status.progress.building === false

      /* 策略清单 */
      useEffect(() => {
        if (status === null || status.hasIndex !== true) return undefined
        let alive = true
        const timer = setTimeout(() => {
          apiGet('/strategies?limit=400&sort=' + encodeURIComponent(sort) + '&q=' + encodeURIComponent(query))
            .then((data) => { if (alive) setList(data) })
            .catch(() => { if (alive) setList({ strategies: [], counts: {} }) })
        }, query === '' ? 0 : 220)
        return () => { alive = false; clearTimeout(timer) }
      }, [status, query, sort, tick])

      /* 默认选中第一个策略 */
      useEffect(() => {
        if (selected !== null || list === null) return
        const first = (list.strategies ?? [])[0]
        if (first !== undefined) setSelected(first.name)
      }, [list, selected])

      /* 版本链 */
      useEffect(() => {
        if (selected === null) return undefined
        let alive = true
        setVersions(null)
        setVersionError(null)
        apiGet('/versions?strategy=' + encodeURIComponent(selected))
          .then((data) => {
            if (!alive) return
            setVersions(data)
            const last = (data.versions ?? [])[(data.versions ?? []).length - 1]
            setPickedVersion(last === undefined ? null : last.sha256)
            setDetail(null)
          })
          .catch((error) => { if (alive) setVersionError(String(error.message || error)) })
        return () => { alive = false }
      }, [selected, tick])

      /* 选中版本 → 取该版本最新 run */
      const pickedNode = useMemo(() => {
        if (versions === null || pickedVersion === null) return null
        return (versions.versions ?? []).find((v) => v.sha256 === pickedVersion) ?? null
      }, [versions, pickedVersion])

      useEffect(() => {
        if (selected === null || pickedNode === null) return undefined
        const run = pickedNode.latest?.run
        if (run === undefined) return undefined
        let alive = true
        setDetail(null)
        setDetailError(null)
        apiGet('/run?strategy=' + encodeURIComponent(selected) + '&run=' + encodeURIComponent(run))
          .then((data) => { if (alive) setDetail(data) })
          .catch((error) => { if (alive) setDetailError(String(error.message || error)) })
        return () => { alive = false }
      }, [selected, pickedNode])

      /* 对比：选满两个就拉 /api/compare（不在渲染里跑，避免每次刷新重复请求） */
      const toggleCompare = useCallback((target) => {
        setCompare((prev) => {
          const hit = prev.find((row) => row.run === target.run)
          if (hit !== undefined) return prev.filter((row) => row.run !== target.run)
          const next = [...prev, target]
          return next.length > 2 ? next.slice(next.length - 2) : next
        })
      }, [])

      useEffect(() => {
        if (compare.length !== 2 || selected === null) {
          setCompareData(null)
          setCompareError(null)
          return undefined
        }
        let alive = true
        setCompareData(null)
        setCompareError(null)
        apiGet('/compare?strategy=' + encodeURIComponent(selected)
          + '&a=' + encodeURIComponent(compare[0].run)
          + '&b=' + encodeURIComponent(compare[1].run))
          .then((data) => { if (alive) setCompareData(data) })
          .catch((error) => { if (alive) setCompareError(String(error.message || error)) })
        return () => { alive = false }
      }, [compare, selected])

      /* 切换策略时清空对比选择（跨策略的 run 不可比） */
      useEffect(() => {
        setCompare([])
      }, [selected])

      /* 画布 */
      const loadCanvas = useCallback(() => {
        apiGet('/canvas').then(setCanvas).catch(() => setCanvas({ files: [], exists: false }))
      }, [])
      useEffect(() => {
        if (!canvasOpen) return
        loadCanvas()
        const timer = setInterval(loadCanvas, 5000)
        return () => clearInterval(timer)
      }, [canvasOpen, loadCanvas])

      const t = useCallback((key) => (zh[key] !== undefined ? zh[key] : key), [])

      const head = h('div', { className: 'adc-head', key: 'head' }, [
        h('span', { className: 'adc-title', key: 't' }, t('title')),
        h('span', { className: 'adc-sub', key: 's' },
          section === 'strategy' ? t('subtitle') : (section === 'health' ? '数据健康' : section === 'gate' ? '门禁' : '实盘台账')),
        h('span', { className: 'adc-spacer', key: 'sp0' }),
        h('div', { className: 'adc-sections', key: 'sec', 'data-role': 'section-tabs' }, [
          ['strategy', '策略研发'],
          ['health', '数据健康'],
          ['gate', '门禁'],
          ['live', '实盘'],
        ].map(([id, label]) => h('button', {
          key: id,
          type: 'button',
          className: 'adc-btn',
          'data-section-tab': id,
          'aria-pressed': section === id ? 'true' : 'false',
          onClick: () => setSection(id),
        }, label))),
        h('span', { className: 'adc-spacer', key: 'sp' }),
        section !== 'strategy'
          ? null
          : status === null
            ? h('span', { className: 'adc-chip', key: 'l' }, t('loading'))
            : status.progress.building
              ? h('span', { className: 'adc-chip dormant', key: 'l', 'data-index-state': 'building' },
                t('building') + ' ' + status.progress.done + '/' + status.progress.total)
              : h('span', { className: 'adc-chip ok', key: 'l', 'data-index-state': 'ready' },
                t('ready') + ' · ' + status.index.strategyCount + ' / ' + status.index.runCount),
        section !== 'strategy' ? null : h('span', { className: 'adc-note', key: 'b' }, status?.index?.builtAt ?? ''),
        section !== 'strategy' ? null : h('button', {
          type: 'button', className: 'adc-btn', key: 'r', onClick: () => setTick((v) => v + 1),
        }, t('refresh')),
        section !== 'strategy' ? null : h('button', {
          type: 'button',
          className: 'adc-btn',
          key: 'i',
          onClick: () => {
            fetch(API + '/reindex', { method: 'POST', credentials: 'same-origin' })
              .then(() => setTick((v) => v + 1))
              .catch(() => {})
          },
        }, t('reindex')),
        section !== 'strategy' ? null : h('button', {
          type: 'button',
          className: 'adc-btn',
          key: 'c',
          'aria-pressed': canvasOpen ? 'true' : 'false',
          onClick: () => setCanvasOpen((v) => !v),
        }, t('canvas')),
      ])

      const colList = h('div', { className: 'adc-col', key: 'c1', 'data-column': 'strategies' }, [
        h('div', { className: 'adc-colhead', key: 'h' }, [
          h('span', { key: 'a' }, t('colStrategy')),
          h('span', { className: 'adc-note', key: 'b' },
            list === null ? '' : (list.counts?.shown ?? 0) + '/' + (list.counts?.strategies ?? 0)),
          h('span', { className: 'adc-spacer', key: 'sp' }),
          h('button', {
            type: 'button', className: 'adc-coltoggle', key: 'col',
            'data-collapse': 'strategies',
            title: '收起策略清单（回测详情会占满剩余宽度）',
            onClick: () => setListCollapsed(true),
          }, '◀ 收起'),
        ]),
        h('div', { className: 'adc-tools', key: 'tools' }, [
          h('input', {
            key: 'q',
            className: 'adc-input',
            placeholder: t('search'),
            value: query,
            onChange: (event) => setQuery(event.target.value),
            'data-role': 'strategy-search',
          }),
          h('select', {
            key: 's',
            className: 'adc-input',
            style: { width: '120px', flex: '0 0 auto' },
            value: sort,
            onChange: (event) => setSort(event.target.value),
            'data-role': 'strategy-sort',
          }, [
            h('option', { key: 'active', value: 'active' }, t('sortActive')),
            h('option', { key: 'name', value: 'name' }, t('sortName')),
            h('option', { key: 'runs', value: 'runs' }, t('sortRuns')),
            h('option', { key: 'return', value: 'return' }, t('sortReturn')),
            h('option', { key: 'sharpe', value: 'sharpe' }, t('sortSharpe')),
          ]),
        ]),
        list === null
          ? h('div', { className: 'adc-empty', key: 'l' }, status?.progress?.building ? (t('building') + ' ' + status.progress.done + '/' + status.progress.total) : t('loading'))
          : (list.strategies ?? []).length === 0
            ? h('div', { className: 'adc-empty', key: 'e' }, t('noStrategy'))
            : h('div', { key: 'rows' }, list.strategies.map((row) => h(StrategyRow, {
              key: row.name,
              row,
              selected: row.name === selected,
              onSelect: setSelected,
              t,
            }))),
        h('div', { className: 'adc-note', key: 'rule', style: { marginTop: '10px' } }, t('statusRule')),
      ])

      const colVersions = h('div', { className: 'adc-col', key: 'c2', 'data-column': 'versions' }, [
        h('div', { className: 'adc-colhead', key: 'h' }, [
          h('span', { key: 'a' }, t('colVersions')),
          h('span', { className: 'adc-note', key: 'b' }, selected ?? ''),
          h('span', { className: 'adc-spacer', key: 'sp' }),
          h('button', {
            type: 'button', className: 'adc-coltoggle', key: 'col',
            'data-collapse': 'versions',
            title: '收起版本链（回测详情会占满剩余宽度）',
            onClick: () => setVersionsCollapsed(true),
          }, '收起 ▶'),
        ]),
        selected === null
          ? h('div', { className: 'adc-empty', key: 'e' }, t('pickStrategy'))
          : versionError !== null
            ? h('div', { className: 'adc-banner bad', key: 'e' }, versionError)
            : versions === null
              ? h('div', { className: 'adc-empty', key: 'l' }, t('loading'))
              : h('div', { key: 'body' }, [
                h('div', { className: 'adc-card', key: 'live' }, [
                  h('div', { className: 'adc-verhead', key: 'h' }, [
                    h('span', { className: 'adc-vlabel', key: 'a' }, t('liveFile')),
                    h('span', { className: 'adc-sha', key: 'b' }, versions.live?.sha8 ?? '—'),
                  ]),
                  versions.live?.path === null || versions.live?.path === undefined
                    ? h('div', { className: 'adc-note', key: 'n' }, t('liveMissing'))
                    : h('div', { key: 'p' }, [
                      h('div', { className: 'adc-sha', key: 'p', style: { wordBreak: 'break-all' } }, versions.live.path),
                      h('div', { className: 'adc-note', key: 'm' },
                        (versions.live.isNew
                          ? '⚠ ' + t('liveNew')
                          : t('liveMatch') + '：' + (versions.live.matchedLabel ?? '—')) +
                        (versions.live.mtime ? ' · mtime ' + versions.live.mtime : '') +
                        (versions.live.error ? ' · ' + versions.live.error : '')),
                    ]),
                ]),
                h('div', { className: 'adc-note', key: 'cnt', style: { marginBottom: '6px' } },
                  versions.runCount + ' ' + t('runs') + ' / ' + (versions.versions ?? []).length + ' 个版本节点'),
                compare.length > 0
                  ? h('div', { className: 'adc-banner info', key: 'cmpbar', 'data-compare-bar': String(compare.length) },
                    '已选对比 ' + compare.length + '/2：' + compare.map((row) => row.label).join(' ⇄ ')
                    + (compare.length === 2 ? '（右侧已切到对比面板）' : '　再选一个开始对比')
                    + '　', h('button', {
                      type: 'button', className: 'adc-btn', key: 'clear',
                      onClick: () => setCompare([]),
                    }, '清空'))
                  : null,
                ...(versions.versions ?? []).map((node) => h(VersionNode, {
                  key: node.sha256,
                  node,
                  isLiveNew: false,
                  selected: pickedVersion === node.sha256,
                  onSelect: (picked) => setPickedVersion(picked.sha256),
                  inCompare: compare.some((row) => row.run === node.latest?.run),
                  onCompare: (target) => toggleCompare({
                    label: target.label + ' ' + (target.latest?.run ?? '').slice(0, 15),
                    run: target.latest?.run ?? '',
                  }),
                  t,
                })),
                versions.live?.isNew
                  ? h(VersionNode, {
                    key: 'newver',
                    node: { label: t('liveNew'), sha8: versions.live.sha8, runCount: 0 },
                    isLiveNew: true,
                    selected: false,
                    onSelect: () => {},
                    inCompare: false,
                    onCompare: () => {},
                    t,
                  })
                  : null,
                pickedNode !== null
                  ? h('div', { key: 'runs' }, [
                    h('div', { className: 'adc-colhead', key: 'h', style: { marginTop: '10px' } },
                      pickedNode.label + ' 的 run（' + pickedNode.runs.length + '）'),
                    ...pickedNode.runs.map((run) => h('div', {
                      key: run.run,
                      className: 'adc-runline',
                      style: { display: 'flex', gap: '6px', alignItems: 'center' },
                    }, [
                      h('button', {
                        key: 'row',
                        type: 'button',
                        className: 'adc-row',
                        style: { flex: '1 1 auto', minWidth: 0 },
                        'data-run': run.run,
                        'data-selected': detail !== null && detail.run?.run === run.run ? 'true' : 'false',
                        onClick: () => {
                          if (selected === null) return
                          setDetail(null)
                          setDetailError(null)
                          apiGet('/run?strategy=' + encodeURIComponent(selected) + '&run=' + encodeURIComponent(run.run))
                            .then(setDetail)
                            .catch((error) => setDetailError(String(error.message || error)))
                        },
                      }, h('div', { className: 'adc-runrow', key: 'r' }, [
                        h('span', { className: 'adc-name', key: 'n' }, fmtWhen(run.when)),
                        h('span', {
                          className: run.metricsState === 'ok' ? signClass(run.total_return) : 'adc-neg',
                          key: 'v',
                        }, run.metricsState === 'ok' ? fmtPct(run.total_return) : t('metricsBad')),
                      ])),
                      h('button', {
                        key: 'cmp',
                        type: 'button',
                        className: 'adc-btn',
                        'data-compare-run': run.run,
                        'aria-pressed': compare.some((row) => row.run === run.run) ? 'true' : 'false',
                        title: '把这个 run 加入对比（选两个）',
                        onClick: () => toggleCompare({ label: 'run ' + fmtWhen(run.when), run: run.run }),
                      }, compare.some((row) => row.run === run.run) ? '✓' : '对比'),
                    ])),
                  ])
                  : null,
              ]),
      ])

      const colDetail = h('div', { className: 'adc-col', key: 'c3', 'data-column': 'detail' }, [
        compare.length === 2
          ? h(ComparePanel, {
            key: 'cmp',
            data: compareData,
            error: compareError,
            onExit: () => setCompare([]),
            t,
          })
          : detailError !== null
            ? h('div', { className: 'adc-banner bad', key: 'e' }, detailError)
            : h(RunDetail, { key: 'd', detail, t }),
      ])

      /* 收起后的窄边（竖排标题，点一下展开）—— 只留一条边，不占宽度 */
      const collapsedStrip = (label, side, onExpand, count) => h('div', {
        className: 'adc-col collapsed',
        key: 'collapsed-' + side,
        'data-column': side,
        'data-collapsed': 'true',
        title: '点一下展开「' + label + '」',
      }, h('button', {
        type: 'button',
        className: 'adc-collapsed-label',
        'data-expand': side,
        onClick: onExpand,
      }, label + (count === undefined ? '' : ' ' + count) + ' ▸'))

      return h('div', { className: 'adc-root', 'data-slot': 'adata-console', 'data-active-section': section }, [
        head,
        section === 'strategy'
          ? h('div', {
            className: 'adc-body',
            key: 'body',
            'data-col-order': 'strategies,detail,versions',
            style: {
              '--adc-col-left': listCollapsed ? '34px' : undefined,
              '--adc-col-right': versionsCollapsed ? '34px' : undefined,
            },
          }, [
            listCollapsed
              ? collapsedStrip('策略清单', 'strategies', () => setListCollapsed(false),
                list === null ? undefined : (list.counts?.strategies ?? 0))
              : colList,
            colDetail,
            versionsCollapsed
              ? collapsedStrip('版本链', 'versions', () => setVersionsCollapsed(false),
                versions === null ? undefined : (versions.versions ?? []).length)
              : colVersions,
          ])
          : section === 'health'
            ? h(HealthSection, { key: 'health', t })
            : section === 'gate'
              ? h(GateSection, { key: 'gate', t })
              : h(LiveSection, { key: 'live', t }),
        section === 'strategy' && canvasOpen
          ? h(CanvasPanel, { key: 'canvas', canvas, onClose: () => setCanvasOpen(false), t })
          : null,
        statusError !== null && section === 'strategy'
          ? h('div', { className: 'adc-banner bad', key: 'se', style: { margin: '6px 14px' } }, statusError)
          : null,
      ])
    }

    return {
      inject: ['slots', 'locale'],
      apply(ctx) {
        ctx.effect(() => {
          try {
            return ctx.locale.register(NS, { zh, en })
          } catch {
            return () => {}
          }
        }, 'dsh-adata-console-ui: dictionaries')

        ctx.effect(() => {
          const tag = document.createElement('style')
          tag.dataset.plugin = '@local/dsh-adata-console-ui'
          tag.textContent = CSS
          document.head.append(tag)
          return () => {
            tag.remove()
          }
        }, 'dsh-adata-console-ui: styles')

        const t = ctx.locale.bind(NS)

        /* 会话级视图 tab：与「对话」「轨迹」同一行（conversation.view, kind:list, scope:session） */
        ctx.slots.inject('conversation.view', () => ctx.slots.register({
          name: 'conversation.view',
          id: VIEW_ID,
          order: 20,
          locale: NS,
          label: () => t('view.label'),
        }, ConsoleView))
      },
    }
  },
})
