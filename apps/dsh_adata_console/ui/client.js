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
      'view.standaloneLabel': '仪表台·独立',
      'standalone.hint': '独立前端服务（同一份 UI/API，iframe 嵌入）：原生「仪表台」tab 保留作回退。',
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
      'view.standaloneLabel': 'Console · Standalone',
      'standalone.hint': 'Standalone frontend (same UI/API embedded via iframe); the native Console tab stays as fallback.',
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
/* 2026-11-17：disabled 必须**看得出来**。事故现场（老板「怎么切都还是 R4b」）里「启动监测」在
   监测在跑时是 disabled 的，但没有 :disabled 样式 ⇒ 外观与可点按钮一模一样，点下去静默无反应。 */
.adc-btn:disabled{opacity:.42;cursor:not-allowed}
.adc-btn:disabled:hover{background:transparent}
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
/* 最近一轮目标：**响应式多列网格**（宽屏 4 列 / 窄屏 2 列）—— 老板 2026-11-06：
   「一列一长串不方便查看」⇒ 每格 SYMBOL + 权重 一行，一眼扫完。 */
.adc-targetgrid{display:grid;gap:2px 10px;margin:6px 0 4px;
  grid-template-columns:repeat(auto-fill,minmax(260px,1fr))}
@media (max-width:760px){.adc-targetgrid{grid-template-columns:repeat(auto-fill,minmax(200px,1fr))}}
.adc-targetcell{display:flex;justify-content:space-between;align-items:baseline;gap:10px;
  padding:3px 8px;border-radius:6px;font-size:12px;
  background:var(--dsw-alias-bg-layer-1,rgba(127,127,127,.06))}
.adc-targetsym{font-family:ui-monospace,Consolas,monospace}
.adc-targetw{font-variant-numeric:tabular-nums}
/* 信号流「有信号」行：左侧色条 + 轻背景（老板 2026-11-06：滚列表要一眼看到哪几轮真出了信号） */
.adc-has-signal{background:rgba(16,185,129,.10);box-shadow:inset 3px 0 0 rgba(16,185,129,.75)}
.adc-has-signal:hover{background:rgba(16,185,129,.16)}
.adc-signal-yes{color:#0a7f43;font-weight:600;white-space:nowrap}
.adc-signal-none{color:var(--dsw-alias-label-caption,#8b949e);white-space:nowrap}
/* 信号流 8 列：窄屏横向滚动，不压列不串列 */
.adc-tablewrap{overflow-x:auto;max-width:100%}
.adc-tablewrap > table{min-width:820px}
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
/* 实盘三个界面（加密 / A股 / 期货）的市场切换条 */
.adc-tabs{display:flex;gap:6px;padding:8px 14px 2px;align-items:center;flex-wrap:wrap}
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
    /* 监测策略的"上次选择"记忆（按市场分开；localStorage 不可用时静默降级为仅本次会话）。
       存在理由见下方换市场 effect 的注释：选择必须活过重挂载，否则页面显示会退回默认值。 */
    const strategyStoreKey = (market) => 'adc.monitor.strategy.' + String(market)
    function readStoredStrategy(market) {
      try {
        return String(window.localStorage.getItem(strategyStoreKey(market)) ?? '')
      } catch {
        return ''
      }
    }
    function storeStrategy(market, name) {
      try {
        if (name === '') window.localStorage.removeItem(strategyStoreKey(market))
        else window.localStorage.setItem(strategyStoreKey(market), name)
      } catch {
        /* 隐私模式/配额满：不影响主流程 */
      }
    }

    /* 操作单的"折算本金"（USDT）—— 老板 2026-11-17 要求「最近信号要同步显示怎么买/怎么卖」。
       记录里只存**每 1 份本金**的原始量（敞口 / 参考价 / 交易所杠杆），本金是页面的显示参数：
       改了本金只等比缩放名义/数量/保证金，**不回写 jsonl、不影响策略**。
       ⚠️ 不复用 `adc.monitor.strategy.*` 的命名空间，免得清选择时误删本金。 */
    const NOTIONAL_DEFAULT = 1000
    const notionalStoreKey = 'adc.monitor.notional'
    function readStoredNotional() {
      try {
        const v = Number(window.localStorage.getItem(notionalStoreKey) ?? '')
        return Number.isFinite(v) && v > 0 ? v : NOTIONAL_DEFAULT
      } catch {
        return NOTIONAL_DEFAULT
      }
    }
    function storeNotional(v) {
      try {
        window.localStorage.setItem(notionalStoreKey, String(v))
      } catch {
        /* 同上：localStorage 不可用时仅本次会话有效 */
      }
    }

    /**
     * 实盘 = **本机信号监测**（老板 2026-11-06 改方向：「不是一个账本台账，而是实盘信号监测」）。
     *
     * 三个界面：**加密（默认，完整版）/ A 股（骨架）/ 期货（占位）**。
     * 🔴 只产出信号：EXEC 恒 off、不读账户（本机无 key）、不下单、不写事实表；
     *    隔离根 `_state\console_monitor\<market>\<slug>`（每策略独立锁 / 独立 bars_cache / 独立 jsonl），与生产 state 零共享。
     * 🔴 2026-11-18 多策略：**同一市场可同时跑多只策略**，每只一个 slug 目录、一个子进程；
     *    「正在跑谁」只认 Host 报的运行态（`runs[].running`），下拉框只是"要新起谁"。
     *    同一策略只允许一份（双份取数会互相抢限频、读数还各自不同）；总数上限 ADATA_MONITOR_MAX_RUNS（默认 4）。
     * 🔴 2026-11-18 持仓锚点：目标持仓必须能回答「这仓从哪来、拿了多久、还剩多久」——
     *    开仓 bar / 开仓价 / 已持有根数 / 剩余根数 / 到期 bar 来自 `monitor.py::_anchor_block`（decisions + bars 缓存反推）。
     */
    /* 🔴 测试钩子（2026-11-20，DEF-20261103-19 真实出场点）：把「实盘」分区组件本身也登记出去。
   为什么：`renderOrders / anchorCell / orderTable` 定义在 LiveMonitorSection 体内，只有在它
   挂载时才登记；而 ConsoleView 默认停在「策略」分区，离线脚本挂 ConsoleView 走不到这里。
   生产环境没有 `globalThis.__ADATA_CONSOLE_TEST_HOOKS__` ⇒ 这行什么也不做。 */
if (typeof globalThis !== 'undefined' && globalThis.__ADATA_CONSOLE_TEST_HOOKS__) {
  globalThis.__ADATA_CONSOLE_TEST_HOOKS__.LiveMonitorSection = LiveMonitorSection
}

function LiveMonitorSection({ t }) {
      const [market, setMarket] = useState('crypto')
      const [runs, setRuns] = useState(null)
      const [detail, setDetail] = useState(null)
      const [strategies, setStrategies] = useState(null)
      /* null = 自动选中（唯一在跑 → 第一个实例）；字符串 = 明确选中的实例 slug（'' = 旧单策略根） */
      const [pick, setPick] = useState(null)
      const [strategy, setStrategy] = useState('')
      const [engine, setEngine] = useState('magic')
      const [intervalSec, setIntervalSec] = useState(300)
      const [error, setError] = useState(null)
      const [busy, setBusy] = useState(null)
      const [pickedRound, setPickedRound] = useState(null)
      const [notice, setNotice] = useState(null)
      const [onlyAction, setOnlyAction] = useState(false)
      /* 删除实例要二次确认：第一次点只「上膛」，第二次点才真删（删的是整个实例目录，不能误触） */
      const [removeArmed, setRemoveArmed] = useState(null)
      /* 折算本金（只影响本页显示，不影响策略）：默认 1000 USDT，改过就记在 localStorage */
      const [notional, setNotional] = useState(readStoredNotional)

      const refreshRuns = useCallback(() => {
        let alive = true
        apiGet('/monitor/runs?market=' + market)
          .then((data) => { if (alive) { setRuns(data); setError(null) } })
          .catch((err) => { if (alive) setError(String(err.message || err)) })
        apiGet('/monitor/strategies?market=' + market)
          .then((data) => { if (alive) setStrategies(data) })
          .catch(() => { if (alive) setStrategies(null) })
        return () => { alive = false }
      }, [market])

      useEffect(() => { const stop = refreshRuns(); const id = setInterval(refreshRuns, 10000); return () => { clearInterval(id); stop() } }, [refreshRuns])

      /* 换市场：清掉上一市场的选择/错误（策略名在两个市场不通用），并把该市场上次的选择捡回来。
         🔴 2026-11-17：这份选择必须**活过重挂载/刷新** —— 事故现场（老板「怎么切都还是 R4b」）
         里 React 卸载重挂（切分区/切 tab 再回来）把 `strategy` 打回空串，下拉框按默认值显示成
         mtime 最新的那只（= R4b），于是"页面显示的"和"真在跑的"彻底两码事。 */
      useEffect(() => {
        setStrategy(readStoredStrategy(market))
        setPick(null)
        setPickedRound(null)
        setError(null)
        setNotice(null)
        setRemoveArmed(null)
        setEngine(market === 'ashare' ? 'live-signals' : 'magic')
      }, [market])

      const list = strategies?.strategies ?? []
      const runList = runs?.runs ?? []
      const runningRuns = runList.filter((run) => run.running === true)
      /* 全局运行态（给状态栏 chip 用）：只有 1 个在跑才报具体策略名，多个就报个数 —— 不拿"第一个"冒充全局。 */
      const runningStrategy = runningRuns.length === 1 ? String(runningRuns[0].strategy ?? '') : ''
      /* 自动选中：优先唯一在跑的实例 → 否则第一个实例；用户点过就以用户为准（若它还在）。 */
      const autoRun = runningRuns.length > 0 ? runningRuns[0] : (runList.length > 0 ? runList[0] : null)
      const selectedRun = pick === null ? autoRun : (runList.find((run) => run.slug === pick) ?? autoRun)
      const slug = selectedRun === null ? null : selectedRun.slug
      const first = list.length > 0 ? list[0].name : ''
      const chosenStrategy = strategy !== '' ? strategy : (selectedRun?.strategy || first)
      const duplicateRun = chosenStrategy === ''
        ? null
        : runningRuns.find((run) => run.strategy === chosenStrategy) ?? null
      const pickStrategy = (name) => {
        setStrategy(name)
        storeStrategy(market, name)
      }

      /* 选中实例的逐轮明细：只在 slug/市场变了时重建轮询，避免 10s 内重复建定时器 */
      useEffect(() => {
        if (slug === null) { setDetail(null); return undefined }
        let alive = true
        const load = () => {
          apiGet('/monitor/status?market=' + market + '&slug=' + encodeURIComponent(slug) + '&limit=80')
            .then((data) => { if (alive) setDetail(data) })
            .catch((err) => { if (alive) setError(String(err.message || err)) })
        }
        load()
        const id = setInterval(load, 10000)
        return () => { alive = false; clearInterval(id) }
      }, [market, slug])

      const act = async (kind, opts) => {
        const target = opts ?? {}
        setBusy(kind + ':' + String(target.slug ?? target.strategy ?? ''))
        setNotice(null)
        const post = (path, payload) => fetch(API + path, {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'content-type': 'application/json' },
          body: JSON.stringify(payload),
        }).then((r) => r.json().then((json) => ({ ok: r.ok, json })))
        const fail = (prefix, json, ok) => new Error(prefix + String(json?.message || json?.error || ('HTTP ' + String(ok))))
        try {
          if (kind === 'start') {
            const res = await post('/monitor/start', {
              market,
              strategy: target.strategy ?? chosenStrategy,
              engine: target.engine ?? engine,
              interval: target.interval ?? intervalSec,
            })
            if (res.json?.ok !== true) throw fail('启动失败：', res.json, res.ok)
            setNotice('已启动 ' + String(res.json.strategy) + '（pid ' + String(res.json.pid)
              + '，每 ' + String(res.json.interval) + 's，目录 ' + String(res.json.slug) + '）')
            setPick(res.json.slug)
            setError(null)
          } else if (kind === 'resume') {
            /* 继续一个已停止的实例：沿用**同一个 slug/目录**，轮次从 rounds_base 接着算，不是新建。 */
            const res = await post('/monitor/start', {
              market,
              strategy: target.strategy ?? chosenStrategy,
              engine: target.engine ?? engine,
              interval: Number(target.interval) || intervalSec,
              slug: target.slug,
            })
            if (res.json?.ok !== true) throw fail('继续失败：', res.json, res.ok)
            setNotice('已继续实例 ' + String(res.json.slug) + '（pid ' + String(res.json.pid)
              + '，沿用上次目录与轮次）')
            setPick(res.json.slug)
            setError(null)
          } else if (kind === 'restart') {
            /* 同一策略已在跑：先停该实例，再按同一策略/引擎/节奏起回来（多实例下只动这一个 slug）。 */
            const stopped = await post('/monitor/stop', { market, slug: target.slug })
            if (stopped.json?.ok !== true && stopped.json?.stopped !== true) throw fail('重启失败（停止阶段）：', stopped.json, stopped.ok)
            const res = await post('/monitor/start', {
              market,
              strategy: target.strategy ?? chosenStrategy,
              engine: target.engine ?? engine,
              interval: target.interval ?? intervalSec,
            })
            if (res.json?.ok !== true) throw fail('重启失败（启动阶段）：', res.json, res.ok)
            setNotice('已重启 ' + String(res.json.strategy) + '（pid ' + String(res.json.pid) + '，实例 ' + String(res.json.slug) + '）')
            setPick(res.json.slug)
            setError(null)
          } else if (kind === 'stop') {
            const res = await post('/monitor/stop', { market, slug: target.slug ?? slug })
            if (res.json?.ok !== true && res.json?.stopped !== true) throw fail('停止失败：', res.json, res.ok)
            setNotice(res.json?.stopped === false
              ? '没有在跑的实例'
              : ('已停止 ' + String(res.json.slug ?? '') + '（pid ' + String(res.json.pid) + '，残留进程=' + String(res.json.aliveAfter) + '）'))
            setError(null)
          } else if (kind === 'remove') {
            /* 删已停止的实例：连实例目录（缓存/日志/账本）一起删，Host 端会再核一次「没在跑」。 */
            const res = await post('/monitor/remove', { market, slug: target.slug })
            if (res.json?.ok !== true) throw fail('删除失败：', res.json, res.ok)
            const mb = (Number(res.json.bytes ?? 0) / (1024 * 1024)).toFixed(1)
            setNotice(res.json.removed === false
              ? ('实例 ' + String(target.slug) + ' 已经不在（目录不存在）')
              : ('已删除实例 ' + String(res.json.slug) + '（' + String(res.json.files ?? 0) + ' 个文件 / ' + mb + ' MB）'))
            setRemoveArmed(null)
            if (pick === target.slug) setPick(null)
            setError(null)
          } else if (kind === 'once') {
            const body = {
              market,
              strategy: target.strategy ?? chosenStrategy,
              engine: target.engine ?? engine,
            }
            if (target.slug !== undefined) body.slug = target.slug
            else if (slug !== null) body.slug = slug
            const res = await post('/monitor/once', body)
            if (res.json?.ok !== true) throw fail('跑一轮失败：', res.json, res.ok)
            const rec = res.json.record
            setNotice('跑完一轮：' + (rec
              ? (String(rec.bar) + ' · 目标 ' + String(Object.keys(rec.targets ?? {}).length) + ' 只 · ' + String(rec.ms) + 'ms')
              : ''))
            if (rec) setPickedRound(rec)
            setError(null)
          }
        } catch (err) {
          setError(String(err.message || err))
        } finally {
          setBusy(null)
          refreshRuns()
        }
      }

      const d = detail !== null && detail.slug === slug ? detail : null
      const last = d?.lastRound ?? null
      const rounds = d?.rounds ?? []
      const why = last?.why ?? null
      const targets = last?.targets ?? {}
      const health = d?.health ?? selectedRun?.health ?? null
      /* 目标列表：**只保留真正有目标的标的**（|w|>1e-12）——老板 2026-11-06：
         「这个应该就是展现有目标的标的，一列一长串不方便查看」。全 0 时给明确空态，不铺一屏 0。 */
      const targetRows = Object.keys(targets)
        .map((sym) => ({ sym, w: Number(targets[sym]) }))
        .filter((row) => Number.isFinite(row.w) && Math.abs(row.w) > 1e-12)
        .sort((a, b) => Math.abs(b.w) - Math.abs(a.w))
      const blocked = last?.blocked ?? []

      /* ── 本轮操作单：**怎么买 / 怎么卖**（老板 2026-11-17 15:15 要求）────────────────────
         🔴 数据源 = 该轮 JSONL 记录的 `orders` 字段（`monitor.py::orders_block` 生成，与 `targets` 同源）。
            页面**只做等比缩放 + 排版**，方向/数量/杠杆/止损一律照抄记录，绝不自己推算 ——
            "买还是卖"是按**交易所真实下单方向**分的：做空开仓在交易所就是 SELL。
         🔴 记录里的名义/数量/保证金是**按它自己的 `notional_base`** 算的（后端缺省 1000 USDT）；
            页面本金不同就等比缩放（数量∝本金、保证金∝本金），不重算策略口径。
         旧记录没有 `orders`（2026-11-17 之前落的行）⇒ 明说"旧格式"，**不假装有操作单**。 */
      const ordersOf = (rec) => (rec !== null && rec !== undefined && rec.orders && typeof rec.orders === 'object')
        ? rec.orders
        : null
      const baseOf = (o) => {
        const b = Number(o?.notional_base)
        return Number.isFinite(b) && b > 0 ? b : NOTIONAL_DEFAULT
      }
      const scaleOf = (o) => {
        const n = Number(notional)
        return (Number.isFinite(n) && n > 0 ? n : NOTIONAL_DEFAULT) / baseOf(o)
      }
      const numTxt = (v, digits) => (v === null || v === undefined || !Number.isFinite(Number(v)))
        ? '—'
        : Number(v).toLocaleString('zh-CN', { maximumFractionDigits: digits === undefined ? 2 : digits })
      const pxTxt = (v) => (v === null || v === undefined || !Number.isFinite(Number(v))) ? '—' : String(v)
      const levTxt = (v) => (v === null || v === undefined || !Number.isFinite(Number(v))) ? '—' : (String(v) + 'x')
      const stopTxt = (r) => (r.stop_px === null || r.stop_px === undefined)
        ? '—'
        : (pxTxt(r.stop_px) + (r.stop_pct === null || r.stop_pct === undefined ? '' : '（' + String(r.stop_pct) + '%）'))
      const shortTime = (v) => {
        const s = String(v ?? '')
        return s.length >= 16 ? s.slice(5, 16).replace('T', ' ') : s
      }
      /* 2026-11-19（老板质疑锚点「11-13 下午 4 点」）：bar 时间来自 pandas，是 **UTC naive**，
         后端/日志/决策表也一律 UTC。页面原来直接截字符串 ⇒ 北京时间读者差 8 小时。
         这里统一转北京时间显示，并在表头/说明里标注「北京」。 */
      const BEIJING_OFFSET_MS = 8 * 3600 * 1000
      const bjTime = (v) => {
        const s = String(v ?? '')
        if (s === '') return '—'
        const iso = s.includes('T') ? s : s.replace(' ', 'T')
        const t = Date.parse(/([zZ]|[+-]\d\d:?\d\d)$/.test(iso) ? iso : (iso + 'Z'))
        if (!Number.isFinite(t)) return s
        const d = new Date(t + BEIJING_OFFSET_MS)
        const p = (n) => String(n).padStart(2, '0')
        return p(d.getUTCMonth() + 1) + '-' + p(d.getUTCDate()) + ' '
          + p(d.getUTCHours()) + ':' + p(d.getUTCMinutes())
      }
      /* 持仓锚点单元格：回答「这仓从哪来、拿了多久、**真实出场点在哪**」（老板 2026-11-18 要求）。
         数据全部来自后端：`a` = decisions 的 signal 连续段 + bars 开盘价反推的锚点；
         `xs` = 策略 `exit_state()` 钩子在同一份 span/cover CTE 上算出的真实出场状态。
         页面只排版，绝不自己推算价位/根数。
         🔴 2026-11-20（DEF-20261103-19，老板原话「当然要给出的是真实出场点啊」）：
           ① **平仓触发价 `trigger_px` 放第一行**（做空：下一根收盘 ≤ 该价 ⇒ 次根开盘平仓）；存活段数、兜底到期紧跟着；
           ② 「到期」改叫「**兜底到期**」= 覆盖最新 bar 的存活 span 最远终点（不触发止盈才会走到），**不是持仓上限**；
           ③ `exit_state.ok` 不为 true ⇒ 明说「真实出场点未计算出：<原因>」，**绝不回落**成「最长持有 N 根」那种假上限
              —— 对连续触发的策略（span 取并集）那句话是错的，宁可留白也不撒谎。
         旧记录/无钩子策略（`xs` 为空且没声明 span_union）走原来的三行文案，一字不改。 */
      const anchorCell = (a, xs, side) => {
        if (a === null || a === undefined || a.available === false) return '—'
        if (a.state === 'pending_entry') {
          return h('div', { style: { lineHeight: '1.35', fontSize: '11px' } }, [
            h('div', { key: 'a' }, '待进场（次根开盘）'),
            h('div', { key: 'b', className: 'adc-note' }, '信号 ' + bjTime(a.signal_bar)),
          ])
        }
        const spanUnion = a.hold_limit_scope === 'per_segment'
        /* 🔴 2026-11-22（老板拍板「magic 不做单一全平触发价」）：多腿合一（`per_leg`）的
           「没有单一触发价」是**设计**，不是算失败 ⇒ 这里渲染中性说明行，**不许**打 ⚠️。
           只有真正的失败（加载失败/抛异常/缺列/缺 bars）才继续用「真实出场点未计算出」。 */
        const perLeg = a.hold_limit_scope === 'per_leg'
        const xok = xs !== null && xs !== undefined && xs.ok === true
        const xerr = (xs === null || xs === undefined) ? '' : String(xs.error ?? '')
        const isShort = side === 'short'
        const lines = []
        if (perLeg) {
          const legs = a.leg_hold_bars ?? null
          const legTxt = (legs !== null && typeof legs === 'object')
            ? Object.keys(legs).sort().map((k) => k + ' ' + (legs[k] === null || legs[k] === undefined
              ? '不设上限' : String(legs[k]) + ' 根')).join(' / ')
            : ''
          lines.push(h('div', {
            key: 'x1',
            'data-anchor-exit-state': 'per_leg',
            title: '多腿合一：每条腿各自止盈/止损/持有上限，合并仓位没有单一平仓触发价'
              + '（这是设计，不是算不出来）',
          }, '多腿合一 · 无单一平仓触发价'))
          lines.push(h('div', {
            key: 'x2',
            className: 'adc-note',
            'data-anchor-per-leg-legs': legTxt,
          }, '各腿上限 ' + (legTxt === '' ? '未提供' : legTxt)))
          lines.push(h('div', {
            key: 'x3',
            className: 'adc-note',
            'data-anchor-cover-end': 'unknown',
          }, '各腿兜底不可知（每腿各走各的，没有单一到期时间）'))
        } else if (xok) {
          /* 真实出场点：先说「什么价走」，再说「什么时候兜底走」 */
          lines.push(h('div', {
            key: 'x1',
            'data-anchor-trigger-px': String(xs.trigger_px ?? ''),
            title: (isShort ? '做空：' : '做多：') + '下一根收盘 ' + (isShort ? '≤' : '≥') + ' 该价时该段离场；'
              + '所有存活段都离场 ⇒ signal 翻 0 ⇒ 次根开盘平仓。'
              + ((xs.first_breach_px === null || xs.first_breach_px === undefined)
                ? ''
                : '（最先被跌破的是 ' + pxTxt(xs.first_breach_px) + '，只平掉部分存活段）'),
          }, '平仓触发价 ' + pxTxt(xs.trigger_px)))
          lines.push(h('div', {
            key: 'x2',
            className: 'adc-note',
            'data-anchor-alive-spans': String(xs.alive_spans ?? ''),
            'data-anchor-cover-end': String(xs.cover_end_bar ?? ''),
          }, '存活 ' + String(xs.alive_spans ?? '—') + ' 段 · 兜底到期 ' + bjTime(xs.cover_end_bar)
            + '（北京；距兜底 ' + String(xs.remaining_bars ?? '—') + ' 根）'))
        } else if (spanUnion) {
          lines.push(h('div', {
            key: 'x1',
            className: 'adc-neg',
            'data-anchor-exit-state': 'missing',
          }, '⚠️ 真实出场点未计算出' + (xerr === '' ? '' : '：' + xerr)))
        }
        lines.push(h('div', { key: 'a' }, '开仓 ' + bjTime(a.entry_bar) + ' @ ' + pxTxt(a.entry_px)))
        if (perLeg) {
          /* 多腿合并仓位没有单一持仓上限 ⇒ 不给 "held/上限" 那种除法，也不给「剩 N 根」 */
          lines.push(h('div', { key: 'b', className: 'adc-note' },
            '持有 ' + String(a.held_bars ?? '—') + ' 根（合并仓位，无单一持仓上限）'))
          lines.push(h('div', { key: 'c', className: 'adc-note' }, '到期 不可知（各腿各自兜底）'))
        } else if (spanUnion) {
          /* 单段上限只是"每段到点就走"，连续触发会叠加 ⇒ 不给 "held/上限" 那种除法，也不给「剩 N 根」 */
          lines.push(h('div', { key: 'b', className: 'adc-note' },
            '持有 ' + String(a.held_bars ?? '—') + ' 根（单段上限 ' + String(a.hold_bars ?? '—') + ' 根，非持仓上限）'))
          if (!xok) lines.push(h('div', { key: 'c', className: 'adc-note' }, '到期 不可知（真实出场点未计算出）'))
        } else {
          lines.push(h('div', { key: 'b', className: 'adc-note' },
            '持有 ' + String(a.held_bars ?? '—') + '/' + String(a.hold_bars ?? '—') + ' 根 · 剩 '
            + String(a.remaining_bars ?? '—') + ' 根'))
          lines.push(h('div', { key: 'c', className: 'adc-note' }, '到期 ' + bjTime(a.expiry_bar)))
        }
        if (a.pnl_pct !== null && a.pnl_pct !== undefined && Number.isFinite(Number(a.pnl_pct))) {
          /* 2026-11-19：浮盈按**每轮现价**算（老板要求「按频率」），取不到现价才退回 bar 收盘。 */
          const pnlSrc = a.pnl_src === 'ticker'
            ? ('现价 ' + (a.pnl_ts ? bjTime(a.pnl_ts).slice(-5) : '—'))
            : 'bar 收盘'
          lines.push(h('div', {
            key: 'd',
            className: Number(a.pnl_pct) >= 0 ? 'adc-pos' : 'adc-neg',
            title: a.pnl_px !== null && a.pnl_px !== undefined ? ('按 ' + String(a.pnl_px) + ' 计算') : undefined,
          }, '浮动 ' + (Number(a.pnl_pct) >= 0 ? '+' : '') + Number(a.pnl_pct).toFixed(2) + '%（' + pnlSrc + '）'))
        }
        return h('div', { style: { lineHeight: '1.35', fontSize: '11px' } }, lines)
      }

      const ORDER_COLS = ['标的', '动作', '敞口', '杠杆', '参考价', '名义 USDT', '数量', '保证金 USDT', '止损价', '备注']
      const POSITION_COLS = ['标的', '动作', '敞口', '杠杆', '参考价', '持有锚点（北京）', '名义 USDT', '数量', '保证金 USDT', '止损价', '备注']
      /* opts.withSide=false 用于「目标持仓」表：那里列出的是**已经该持有**的仓位，
         「（SELL）」会被误读成"现在就卖"，所以方向只放 tooltip + 备注里的"平仓要 X"。 */
      const orderTable = (rows, sc, tag, opts) => {
        const withSide = !(opts && opts.withSide === false)
        const withAnchor = !!(opts && opts.withAnchor === true)
        const sideTitle = (opts && opts.sideTitle) ? opts.sideTitle : '真实下单方向'
        const cols = withAnchor ? POSITION_COLS : ORDER_COLS
        return h('div', { className: 'adc-tablewrap', key: tag, 'data-table-wrap': tag },
        h('table', { className: 'adc-cmp-table', key: 'tb', 'data-table': tag }, [
          h('thead', { key: 'th' }, h('tr', { key: 'r' }, cols.map((c, i) => h('th', { key: 'h' + String(i) }, c)))),
          h('tbody', { key: 'b' }, rows.map((r, i) => h('tr', {
            key: String(r.symbol ?? i) + ':' + String(i),
            'data-monitor-order-row': String(r.symbol ?? ''),
            'data-order-side': String(r.order_side ?? ''),
            'data-order-intent': String(r.intent ?? ''),
          }, [
            h('td', { key: 's' }, String(r.symbol ?? '—')),
            h('td', {
              key: 'i',
              className: r.order_side === 'BUY' ? 'adc-signal-yes' : '',
              title: sideTitle + '：' + String(r.order_side ?? '—'),
            }, String(r.intent_zh ?? r.intent ?? '—') + (withSide ? '（' + String(r.order_side ?? '—') + '）' : '')),
            h('td', { key: 'e' }, r.exposure_pct === undefined ? '—' : String(r.exposure_pct) + '%'),
            h('td', { key: 'l' }, levTxt(r.leverage)),
            h('td', { key: 'p' }, pxTxt(r.ref_px)),
            withAnchor
              ? h('td', { key: 'an', 'data-monitor-anchor': String(r.symbol ?? '') }, anchorCell(r.anchor, r.exit_state, r.side))
              : null,
            h('td', { key: 'n' }, numTxt(r.notional_usdt === null || r.notional_usdt === undefined ? null : Number(r.notional_usdt) * sc, 2)),
            h('td', { key: 'q' }, numTxt(r.qty === null || r.qty === undefined ? null : Number(r.qty) * sc, 6)),
            h('td', { key: 'm' }, numTxt(r.margin_usdt === null || r.margin_usdt === undefined ? null : Number(r.margin_usdt) * sc, 2)),
            h('td', { key: 'st' }, stopTxt(r)),
            h('td', { key: 'nt', className: 'adc-note' }, String(r.note ?? '')),
          ]))),
          ]))
      }

      const renderOrders = (rec, key) => {
        const o = ordersOf(rec)
        const head = h('div', { className: 'adc-livecathead', key: 'h' }, [
          h('span', { className: 'adc-title', key: 't', style: { fontSize: '13px' } }, '怎么买 / 怎么卖'),
          h('span', { className: 'adc-note', key: 'n' }, o === null ? '该轮无操作单' : String(o.summary ?? '')),
        ])
        if (o === null) {
          return h('div', { className: 'adc-livecat', key, 'data-monitor-orders': 'missing' }, [
            head,
            h('div', { className: 'adc-banner info', key: 'b' },
              '该轮记录是**旧格式**（没有 orders 字段）⇒ 只有目标权重，不编操作单；下一轮起自动带上。'),
          ])
        }
        const sc = scaleOf(o)
        const positions = o.positions ?? []
        const buys = o.buy ?? []
        const sells = o.sell ?? []
        const skips = o.skip ?? []
        const exit = o.exit ?? null
        const anchor = o.anchor ?? null
        /* 「③ 到期」那句话 2026-11-20 分档、2026-11-22 补 per-leg（DEF-20261103-19）：
           cover-end = 至少一仓拿到了真实兜底到期（钩子 ok）⇒ 就指「兜底到期」；
           per-leg   = 多腿合一（magic 六族）⇒ **没有单一到期时间**，明说"各腿各走各的"（设计，不是故障）；
           unknown   = 策略声明了单段语义但真实出场点算不出 ⇒ 明说算不出，别退回"最长持有根数"；
           legacy    = 旧记录/无钩子策略 ⇒ 原文案一字不改。 */
        const exitHowKind = positions.some((p) => p !== null && p !== undefined
          && p.exit_state !== null && p.exit_state !== undefined && p.exit_state.ok === true)
          ? 'cover-end'
          : (positions.some((p) => p !== null && p !== undefined
            && p.anchor !== null && p.anchor !== undefined && p.anchor.hold_limit_scope === 'per_leg')
            ? 'per-leg'
            : (positions.some((p) => p !== null && p !== undefined
              && p.anchor !== null && p.anchor !== undefined && p.anchor.hold_limit_scope === 'per_segment')
              ? 'unknown'
              : 'legacy'))
        const notionalInput = h('label', {
          className: 'adc-note', key: 'nb', 'data-monitor-notional-box': 'true',
          style: { display: 'inline-flex', alignItems: 'center', gap: '4px' },
        }, [
          h('span', { key: 'l' }, '折算本金'),
          h('input', {
            key: 'i',
            type: 'number',
            min: '1',
            step: '100',
            value: String(notional),
            'data-monitor-notional': 'true',
            style: { width: '92px', padding: '1px 4px' },
            onChange: (ev) => {
              const v = Number(ev.target.value)
              if (Number.isFinite(v) && v > 0) { setNotional(v); storeNotional(v) }
            },
          }),
          h('span', { key: 'u' }, 'USDT'),
        ])
        return h('div', { className: 'adc-livecat', key, 'data-monitor-orders': String(o.schema ?? 1) }, [
          head,
          h('div', { className: 'adc-livecathead', key: 'h2' }, [
            notionalInput,
            h('span', { className: 'adc-spacer', key: 'sp' }),
            h('span', { className: 'adc-chip ' + (buys.length + sells.length > 0 ? 'ok' : 'unknown'), key: 'c1', 'data-monitor-order-count': 'buy' },
              'BUY ' + String(buys.length) + ' 笔'),
            h('span', { className: 'adc-chip ' + (buys.length + sells.length > 0 ? 'ok' : 'unknown'), key: 'c2', 'data-monitor-order-count': 'sell' },
              'SELL ' + String(sells.length) + ' 笔'),
            h('span', { className: 'adc-chip unknown', key: 'c3', 'data-monitor-order-count': 'hold' },
              '不动 ' + String(o.hold_n ?? 0) + ' 只'),
          ]),
          positions.length > 0
            ? h('div', { key: 'pos' }, [
              h('div', { className: 'adc-note', key: 't', 'data-monitor-positions-title': 'true' },
                '目标持仓（策略要求持有这么多；名义/数量/保证金按上面本金折算）'),
              anchor !== null && anchor.available === false
                ? h('div', { className: 'adc-banner warn', key: 'aw', 'data-monitor-anchor-unavailable': 'true' },
                  '⚠️ 持仓锚点读不到：' + String(anchor.why ?? '原因未给') + '（目标敞口仍有效，只是不知道这仓从哪来/还剩多久）')
                : null,
              orderTable(positions.map((p) => ({
                symbol: p.symbol,
                side: p.side,
                order_side: p.side === 'short' ? 'SELL' : 'BUY',
                intent: p.action_now,
                intent_zh: (String(p.side_zh ?? '') + '·' + String(p.action_now_zh ?? '')),
                exposure_pct: p.exposure_pct,
                leverage: p.leverage,
                ref_px: p.ref_px,
                anchor: p.anchor,
                exit_state: p.exit_state,
                notional_usdt: p.notional_usdt,
                qty: p.qty,
                margin_usdt: p.margin_usdt,
                stop_px: p.stop_px,
                stop_pct: p.stop_pct,
                note: p.blocked ? ('被挡 ' + String(p.blocked) + (p.blocked_why ? '：' + String(p.blocked_why).slice(0, 40) : ''))
                  : ((p.price_time ? '参考价时间 ' + bjTime(p.price_time) + '（北京）' : '')
                    + (p.side === 'short' ? ' · 平仓要 BUY' : ' · 平仓要 SELL')),
              })), sc, 'monitor-positions', { withSide: false, withAnchor: true, sideTitle: '开这笔仓要用的下单方向' }),
            ])
            : h('div', { className: 'adc-empty', key: 'pos0', 'data-monitor-positions-empty': 'true' }, '本轮没有要持有的标的（策略目标全 0 = 应空仓）'),
          h('div', { className: 'adc-note', key: 'dlt', 'data-monitor-delta-title': 'true' },
            '本轮要下的单（与上一轮目标比的增量；没有增量就不用动，持仓见上表）'),
          (buys.length + sells.length) === 0
            ? h('div', { className: 'adc-note', key: 'no', 'data-monitor-no-orders': 'true' },
              '本轮无需下单：目标与上一轮一致 ⇒ 不用再开新单（已持有的照上表拿住，出场看下面的规则）')
            : h('div', { key: 'tabs' }, [
              sells.length > 0 ? orderTable(sells, sc, 'monitor-orders-sell') : null,
              buys.length > 0 ? orderTable(buys, sc, 'monitor-orders-buy') : null,
            ]),
          skips.length > 0
            ? h('div', { className: 'adc-note', key: 'sk', 'data-monitor-order-skip': String(skips.length) },
              '跳过 ' + String(skips.length) + ' 只：' + skips.slice(0, 8).map((s) => String(s.symbol) + '(' + String(s.code ?? '—') + ')').join(' · ')
              + (skips.length > 8 ? ' …' : ''))
            : null,
          exit !== null && exit !== undefined && exit.text
            ? h('div', { className: 'adc-note', key: 'ex', 'data-monitor-order-exit': 'true' },
              '怎么卖（出场规则，策略参数原样）：' + String(exit.text))
            : null,
          h('div', {
            className: 'adc-note',
            key: 'how',
            'data-monitor-order-exit-how': 'true',
            'data-monitor-exit-how-kind': exitHowKind,
          },
          '怎么卖：① 触发止盈/止损（幅度见上；具体价位取决于你的实际入场价，本机无账户 ⇒ 不代算价位）；'
            + '② 策略目标归零或反向信号 ⇒ 平仓（见「本轮要下的单」）；'
            + (exitHowKind === 'cover-end'
              ? '③ 兜底到期（覆盖最新 bar 的存活段最远终点）同样按 ② 处理 —— 真实平仓价看「平仓触发价」那一行；'
                + '单段 hold_bars 只是每段兜底、连续触发会叠加，**不是持仓上限**。'
              : (exitHowKind === 'per-leg'
                ? '③ 各腿各走各的：每腿有自己的止盈/止损/持有上限，**没有单一到期时间**（各腿兜底不可知）；'
                  + '仓位还在不在看上面的目标持仓表 —— 单腿 hold_bars 是**该腿**上限，不是合并持仓上限。'
                : (exitHowKind === 'unknown'
                  ? '③ 真实出场点未计算出（见持仓表）—— 单段 hold_bars 只是每段兜底、连续触发会叠加，**不是持仓上限**。'
                  : '③ 到期（最长持有根数）同样按 ② 处理。')))),
          h('div', { className: 'adc-note', key: 'bs', 'data-monitor-order-basis': 'true' }, String(o.basis ?? '')),
          h('div', { className: 'adc-banner info', key: 'warn' },
            '🔴 这是**建议**，本页不会下单：监测会话恒 dry（EXEC=off）、本机无 key、不读账户；'
            + '平/减仓数量按上轮目标反推（记录标 est_from_prev）。'),
        ])
      }

      /* 🔴 测试钩子（2026-11-20，DEF-20261103-19 真实出场点）：这三个渲染函数只在组件体内可见，
         Node 侧的离线渲染脚本（`tools\verify-monitor-ui.mjs --offline`）要调**真实**的它们来验文案与字段，
         而不是另抄一份 —— 抄一份就等于以后随时能漂移。
         生产环境没有 `globalThis.__ADATA_CONSOLE_TEST_HOOKS__` ⇒ 这几行什么也不做。 */
      if (typeof globalThis !== 'undefined' && globalThis.__ADATA_CONSOLE_TEST_HOOKS__) {
        Object.assign(globalThis.__ADATA_CONSOLE_TEST_HOOKS__, { anchorCell, orderTable, renderOrders })
      }

      const marketTabs = h('div', { className: 'adc-tabs', key: 'mt', 'data-live-market-tabs': 'true' },
        [['crypto', '加密'], ['ashare', 'A 股'], ['fut', '期货']].map(([id, label]) => h('button', {
          type: 'button',
          key: id,
          className: 'adc-btn' + (market === id ? ' on' : ''),
          'data-live-market-tab': id,
          'aria-pressed': market === id ? 'true' : 'false',
          onClick: () => setMarket(id),
        }, label + (id === 'crypto' ? '（默认）' : ''))))

      const rule = h('div', { className: 'adc-banner warn', key: 'rule', 'data-role': 'live-rule' }, [
        h('div', { key: 'a' }, '🔴 本机信号监测：只产出信号 · 不读账户 · 不下单 · 不写事实表'),
        h('div', { className: 'adc-note', key: 'b' },
          'EXEC 恒 off；每策略独立隔离根（_state\\console_monitor\\<market>\\<slug>），与生产 state（容器 /srv/adata、本机 apps\\live\\data）零共享。台账/持仓仍是事实，但不在本页改动。'),
      ])

      if (market === 'fut') {
        return h('div', { className: 'adc-section', 'data-section': 'live', 'data-live-market': 'fut' }, [
          rule,
          marketTabs,
          h('div', { className: 'adc-empty', key: 'ph', 'data-live-placeholder': 'fut' },
            '暂无期货实盘（占位）—— 期货域还没有上线策略，按老板口径「可以不做，或留空」。'),
        ])
      }

      const busyStart = busy !== null && (busy.indexOf('start:') === 0 || busy.indexOf('restart:') === 0)
      const busyStop = busy !== null && busy.indexOf('stop:') === 0
      const busyOnce = busy !== null && busy.indexOf('once:') === 0
      /* 主按钮语义（多实例版，2026-11-18）：同一策略已在跑 ⇒ 重启；别的实例在跑 ⇒ 启动新实例（不切换）；都没有 ⇒ 启动。 */
      const chosenRunning = chosenStrategy === ''
        ? null
        : (runningRuns.find((run) => String(run.strategy ?? '') === chosenStrategy) ?? null)
      /* 该策略有一个已停止的实例 ⇒ 主按钮是「继续该实例」（沿用同一 slug/目录），不是新建。 */
      const chosenStopped = (chosenStrategy === '' || chosenRunning !== null)
        ? null
        : (runList.find((run) => String(run.strategy ?? '') === chosenStrategy && run.running !== true) ?? null)
      const primaryKind = chosenRunning !== null ? 'restart' : (chosenStopped !== null ? 'resume' : 'start')
      const primaryLabel = busyStart
        ? '启动中…'
        : (chosenRunning !== null
          ? '重启监测'
          : (chosenStopped !== null ? '继续该实例' : (runningRuns.length > 0 ? '启动新实例' : '启动监测')))
      const switchHint = chosenStrategy === ''
        ? { kind: 'idle', text: '先选一个策略' }
        : (chosenRunning !== null
          ? { kind: 'same', text: '该策略已在实例 ' + (chosenRunning.slug || '旧单策略根') + ' 里运行 —— 再点就是「重启」（先停再起）' }
          : (chosenStopped !== null
            ? { kind: 'same', text: '该策略有一个已停止的实例 ' + (chosenStopped.slug || '旧单策略根') + ' —— 点「继续该实例」接着上次的轮次跑（沿用同一目录，不是新建）' }
            : (runningRuns.length > 0
              ? { kind: 'differs', text: '当前有 ' + String(runningRuns.length) + ' 个实例在跑；点「启动新实例」会新增一个，不会停掉已运行的（多策略并行）' }
              : { kind: 'idle', text: '未运行 —— 启动后按节奏轮询（同一策略只允许一份）' })))
      const healthChip = (hlt) => {
        const level = String(hlt?.level ?? 'unknown')
        const cls = level === 'ok' ? 'ok' : (level === 'bad' ? 'bad' : 'unknown')
        const text = level === 'ok'
          ? '正常'
          : (level === 'bad' ? '异常' : (level === 'warn' ? '注意' : (level === 'idle' ? '已停止' : '未知')))
        return h('span', {
          className: 'adc-chip ' + cls,
          'data-monitor-health': level,
          title: String(hlt?.summary ?? ''),
        }, text)
      }

      /* ── 新建监测实例：策略 / 引擎 / 节奏 ─────────────────────────────────── */
      const newBar = h('div', { className: 'adc-livecat', key: 'new', 'data-monitor-new': market }, [
        h('div', { className: 'adc-livecathead', key: 'h' }, [
          h('span', { className: 'adc-title', key: 't', style: { fontSize: '13px' } }, '新建监测实例'),
          h('span', { className: 'adc-note', key: 'n' },
            '策略 ' + String(list.length) + ' 个 · 引擎 ' + ((runs?.engines ?? []).join(' / ') || '—')
            + ' · 同一策略只允许一份 · 最多 ' + String(runs?.maxRuns ?? 4) + ' 份'),
        ]),
        h('div', { className: 'adc-tools', key: 'row' }, [
          h('select', {
            key: 's', className: 'adc-input', style: { maxWidth: '340px' },
            'data-monitor-strategy': 'true',
            value: chosenStrategy,
            onChange: (event) => pickStrategy(event.target.value),
          }, list.slice(0, 200).map((item) => h('option', { key: item.name, value: item.name }, item.name))),
          market === 'crypto'
            ? h('select', {
              key: 'e', className: 'adc-input', style: { maxWidth: '140px' },
              'data-monitor-engine': 'true',
              value: engine,
              onChange: (event) => setEngine(event.target.value),
            }, ['magic', 'intraday'].map((name) => h('option', { key: name, value: name }, name)))
            : null,
          h('select', {
            key: 'i', className: 'adc-input', style: { maxWidth: '120px' },
            'data-monitor-interval': 'true',
            value: String(intervalSec),
            onChange: (event) => setIntervalSec(Number(event.target.value)),
          }, [60, 300, 900, 1800].map((sec) => h('option', { key: sec, value: String(sec) }, sec + 's'))),
          h('button', {
            type: 'button', className: 'adc-btn', key: 'start',
            'data-monitor-primary': 'true',
            'data-monitor-start': primaryKind,
            disabled: busy !== null || chosenStrategy === '',
            onClick: () => (chosenRunning !== null
              ? act('restart', { slug: chosenRunning.slug })
              : (chosenStopped !== null ? act('resume', chosenStopped) : act('start'))),
          }, primaryLabel),
          h('button', {
            type: 'button', className: 'adc-btn', key: 'once',
            'data-monitor-once': 'new',
            disabled: busy !== null || chosenStrategy === '',
            onClick: () => act('once', { slug: undefined }),
          }, busyOnce ? '跑一轮中…（约 10~60s）' : '试跑一轮'),
        ]),
        duplicateRun !== null && chosenRunning === null
          ? h('div', { className: 'adc-note', key: 'dup', 'data-monitor-duplicate': duplicateRun.slug },
            '⚠ 策略 ' + chosenStrategy + ' 已在运行（实例 ' + (duplicateRun.slug || '旧单策略根') + '）——点下面那一行查看，不用再起一份。')
          : null,
        h('div', {
          className: 'adc-note', key: 'hint',
          'data-monitor-switch-hint': switchHint.kind,
        }, switchHint.text),
        error !== null ? h('div', { className: 'adc-banner bad', key: 'err' }, error) : null,
        notice !== null ? h('div', { className: 'adc-note', key: 'ok', 'data-monitor-notice': 'true' }, notice) : null,
      ])

      /* ── 实例总览：多策略同时监测的入口 ─────────────────────────────────── */
      const runRows = runList.map((run) => {
        const active = selectedRun !== null && run.slug === selectedRun.slug
        return h('tr', {
          key: 'run:' + run.slug,
          'data-monitor-run': run.slug,
          'data-monitor-run-status': run.running ? 'running' : 'stopped',
          className: active ? 'changed' : '',
          style: { cursor: 'pointer' },
          onClick: () => { setPick(run.slug); setPickedRound(null) },
        }, [
          h('td', { key: 's' }, (run.running ? '● ' : '○ ') + String(run.strategy ?? '—')),
          h('td', { key: 'e' }, String(run.engine ?? '—')),
          h('td', { key: 'i' }, String(run.interval ?? '—') + 's'),
          h('td', { key: 'r', className: run.running ? 'adc-signal-yes' : 'adc-signal-none' },
            run.running ? ('在跑 pid ' + String(run.pid ?? '—')) : '已停止'),
          h('td', { key: 'h' }, healthChip(run.health)),
          h('td', { key: 'b' }, bjTime(run.lastBar)),
          h('td', { key: 't' }, shortTime(run.lastTs)),
          h('td', { key: 'n' }, String(run.rounds ?? 0)),
          h('td', { key: 'a' }, h('span', { style: { display: 'inline-flex', gap: '4px' } }, [
            run.running
              ? h('button', {
                type: 'button', className: 'adc-btn', key: 'st', 'data-monitor-stop': run.slug,
                disabled: busy !== null,
                onClick: (ev) => { ev.stopPropagation(); act('stop', { slug: run.slug }) },
              }, busyStop ? '停止中…' : '停止')
              : h('button', {
                type: 'button', className: 'adc-btn', key: 'rs', 'data-monitor-resume': run.slug,
                title: '继续这个实例：沿用同一个目录，轮次接着上次（不是新建）',
                disabled: busy !== null,
                onClick: (ev) => { ev.stopPropagation(); act('resume', run) },
              }, busy === ('resume:' + String(run.slug)) ? '启动中…' : '继续'),
            run.running
              ? null
              : (removeArmed === run.slug
                ? h('button', {
                  type: 'button', className: 'adc-btn', key: 'rm2', 'data-monitor-remove-confirm': run.slug,
                  title: '再点一次：删除实例目录（缓存/日志/账本），不可恢复',
                  disabled: busy !== null,
                  onClick: (ev) => { ev.stopPropagation(); act('remove', { slug: run.slug }) },
                }, busy === ('remove:' + String(run.slug)) ? '删除中…' : '确认删除')
                : h('button', {
                  type: 'button', className: 'adc-btn', key: 'rm', 'data-monitor-remove': run.slug,
                  title: '删除这个实例（含缓存与日志）——需要点两次确认',
                  disabled: busy !== null,
                  onClick: (ev) => {
                    ev.stopPropagation()
                    setRemoveArmed(run.slug)
                    setNotice('再点一次「确认删除」就会删掉实例 ' + String(run.slug) + '（含缓存与日志，不能恢复）')
                  },
                }, '删除')),
            h('button', {
              type: 'button', className: 'adc-btn', key: 'on', 'data-monitor-once': run.slug,
              disabled: busy !== null,
              onClick: (ev) => { ev.stopPropagation(); act('once', { strategy: run.strategy, engine: run.engine, slug: run.slug }) },
            }, '跑一轮'),
          ])),
        ])
      })

      const runsBlock = h('div', { className: 'adc-livecat', key: 'runs', 'data-monitor-runs': market }, [
        h('div', { className: 'adc-livecathead', key: 'h' }, [
          h('span', { className: 'adc-title', key: 't', style: { fontSize: '13px' } }, '监测实例'),
          h('span', { className: 'adc-chip ' + (runningRuns.length > 0 ? 'ok' : 'unknown'), key: 'c' },
            '运行中 ' + String(runningRuns.length) + ' / ' + String(runList.length)),
          h('span', { className: 'adc-spacer', key: 'sp' }),
          h('span', { className: 'adc-note', key: 'n' }, '点一行看该实例的轮次与操作单 · 已停止的点「继续」接着上次跑，不想要的可直接删除'),
        ]),
        runList.length === 0
          ? h('div', { className: 'adc-empty', key: 'e', 'data-monitor-runs-empty': 'true' },
            '还没有监测实例 —— 在上面选好策略点「启动监测」')
          : h('div', { className: 'adc-tablewrap', key: 'tw' },
            h('table', { className: 'adc-cmp-table', key: 'tb', 'data-table': 'monitor-runs' }, [
              h('thead', { key: 'th' }, h('tr', { key: 'r' }, [
                h('th', { key: 's' }, '策略'), h('th', { key: 'e' }, '引擎'), h('th', { key: 'i' }, '节奏'),
                h('th', { key: 'r' }, '状态'), h('th', { key: 'h' }, '健康'),
                h('th', { key: 'b' }, '上次 bar（北京）'), h('th', { key: 't' }, '上次轮次'),
                h('th', { key: 'n' }, '轮数'), h('th', { key: 'a' }, '操作'),
              ])),
              h('tbody', { key: 'b' }, runRows),
            ])),
      ])

      /* ── 选中实例的详情 ─────────────────────────────────────────────────── */
      const selectedTitle = selectedRun === null
        ? '未选择实例'
        : (String(selectedRun.strategy ?? '—') + (selectedRun.slug === '' ? '（旧单策略根）' : ''))
      const statusBar = h('div', {
        className: 'adc-livecat', key: 'st', 'data-monitor-status': market,
        'data-running': selectedRun?.running === true ? 'true' : 'false',
        'data-monitor-slug': slug === null ? '' : slug,
      }, [
        h('div', { className: 'adc-livecathead', key: 'h' }, [
          h('span', { className: 'adc-title', key: 't', style: { fontSize: '13px' } }, '实例状态：' + selectedTitle),
          /* 2026-11-18：全局运行态 chip（旧版 `data-monitor-running-strategy` 的契约保留 ——
             verify-monitor-ui.mjs 的 A1 拿它跟 Host 对；多个实例时不拿"第一个"冒充全局）。 */
          h('span', {
            className: 'adc-chip ' + (runningRuns.length === 0 ? 'unknown' : 'ok'),
            key: 'rs', 'data-monitor-running-strategy': runningStrategy,
          }, runningRuns.length === 0
            ? '策略未运行'
            : (runningStrategy !== '' ? runningStrategy : ('运行中 ' + String(runningRuns.length) + ' 个实例'))),
          h('span', { className: 'adc-chip ' + (selectedRun?.running === true ? 'ok' : 'unknown'), key: 'r', 'data-monitor-running': 'true' },
            selectedRun?.running === true ? '在跑（pid ' + String(selectedRun.pid) + '）' : '未运行'),
          healthChip(health),
          h('span', { className: 'adc-note', key: 'n' },
            '引擎 ' + String(last?.engine ?? selectedRun?.engine ?? '—')
            + ' · 节奏 ' + String(d?.status?.interval ?? selectedRun?.interval ?? '—') + 's'
            + ' · 上次 bar ' + bjTime(last?.bar) + '（北京）'
            + ' · ' + (last === null ? '尚无轮次'
              : (last.computed === true || (last.computed === undefined && last.ok === true
                && (last.code === null || last.code === undefined))
                ? '已计算' : '未计算（' + String(last.code ?? 'NOT_COMPUTED') + '）'))
            + ' · rc ' + String(last?.rc ?? '—') + ' / ' + String(last?.ms ?? '—') + 'ms'),
        ]),
        health !== null && health.level !== 'ok'
          ? h('div', { className: 'adc-banner ' + (health.level === 'bad' ? 'bad' : 'warn'), key: 'hb', 'data-monitor-health-banner': health.level },
            '⚠️ ' + String(health.summary ?? ''))
          : null,
        last?.gap !== null && last?.gap !== undefined && Number(last.gap.missed_bars ?? 0) > 0
          ? h('div', { className: 'adc-banner warn', key: 'gb', 'data-monitor-gap': String(last.gap.missed_bars) },
            '⏭ 上一轮到本轮跨了 ' + String(last.gap.missed_bars) + ' 根 bar（监测可能停机过）：'
            + (Number(last.gap.missed_entries?.length ?? 0) > 0
              ? ('其中 ' + String(last.gap.missed_entries.length) + ' 个开仓信号没被当时的监测捕获，已列在下面信号流点开的详情里')
              : '这段时间没有开仓信号（持仓延续不受影响）'))
          : null,
        h('div', { className: 'adc-kv', key: 'kv' }, [
          h('span', { key: 'l1' }, '隔离目录'), h('b', { key: 'v1', style: { fontFamily: 'ui-monospace, monospace', fontSize: '11px' } }, String(d?.paths?.root ?? selectedRun?.root ?? '—')),
          h('span', { key: 'l2' }, 'state'), h('b', { key: 'v2', style: { fontFamily: 'ui-monospace, monospace', fontSize: '11px' } }, String(d?.paths?.stateDir ?? '—')),
          h('span', { key: 'l3' }, '落盘'), h('b', { key: 'v3' }, String(d?.roundsTotal ?? selectedRun?.rounds ?? 0) + ' 轮 · monitor.jsonl ' + String(d?.jsonlBytes ?? 0) + ' B'),
        ]),
        (d?.files ?? []).length > 0
          ? h('div', { className: 'adc-note', key: 'files', 'data-monitor-files': 'true' },
            '目录内容：' + d.files.map((f) => f.name + (f.dir ? '/' : ' (' + f.size + 'B)')).join(' · '))
          : null,
      ])

      const whyBlock = why === null ? null : h('div', { className: 'adc-livecat', key: 'why', 'data-monitor-why': 'true' }, [
        h('div', { className: 'adc-livecathead', key: 'h' }, [
          h('span', { className: 'adc-title', key: 't', style: { fontSize: '13px' } }, '为什么没触发'),
        ]),
        h('div', { className: 'adc-note', key: 's', 'data-monitor-why-summary': 'true' }, String(why.summary ?? '')),
        why.closest === null
          ? h('div', { className: 'adc-note', key: 'c', 'data-monitor-why-closest': 'none' }, String(why.closest_why ?? '该策略未暴露触发距离'))
          : h('table', { className: 'adc-cmp-table', key: 'c', 'data-monitor-why-closest': 'table' }, [
            h('thead', { key: 'th' }, h('tr', { key: 'r' }, [
              h('th', { key: 'a' }, '标的'), h('th', { key: 'b' }, 'prio'),
              /* 尺寸列名按 decisions 真实列名显示（weight 或 frac）——frac 口径不许冒充 weight */
              h('th', { key: 'c' }, '尺寸(' + String(why.closest[0]?.size_col ?? 'weight') + ')'),
              h('th', { key: 'd' }, 'signal'),
            ])),
            h('tbody', { key: 'tb' }, why.closest.map((row) => h('tr', { key: row.symbol }, [
              h('td', { key: 'a' }, row.symbol), h('td', { key: 'b' }, String(row.prio)),
              h('td', { key: 'c' }, String(row.size ?? row.weight ?? '—')), h('td', { key: 'd' }, String(row.signal)),
            ]))),
          ]),
        why.basis !== null && why.basis !== undefined
          ? h('div', { className: 'adc-note', key: 'b' }, String(why.basis))
          : null,
        Object.keys(why.params ?? {}).length > 0
          ? h('div', { className: 'adc-note', key: 'p', 'data-monitor-why-params': 'true' },
            '策略参数（阈值来源，原样）：' + Object.keys(why.params).map((k) => k + '=' + JSON.stringify(why.params[k])).join(' · '))
          : null,
      ])

      /* 信号流：默认全部轮次；勾上「只看有动作/异常」后只留 有单 / 未计算 / 漏 bar 的轮次。
         老板 2026-11-18 要求「多策略同时监测 + UI 优化」——60 轮里绝大多数是"不动"，要能一眼筛出来。 */
      const shownRounds = (onlyAction ? rounds.filter((row) => {
        const o = row.orders && typeof row.orders === 'object' ? row.orders : null
        const n = (Array.isArray(o?.buy) ? o.buy.length : 0) + (Array.isArray(o?.sell) ? o.sell.length : 0)
        const computed = row.computed === true
          || (row.computed === undefined && row.ok === true && (row.code === null || row.code === undefined))
        return n > 0 || !computed || Number(row.gap?.missed_bars ?? 0) > 0
      }) : rounds)

      const flow = h('div', { className: 'adc-livecat', key: 'flow', 'data-monitor-flow': market }, [
        h('div', { className: 'adc-livecathead', key: 'h' }, [
          h('span', { className: 'adc-title', key: 't', style: { fontSize: '13px' } }, '信号流'),
          h('span', { className: 'adc-note', key: 'n' },
            '最近 ' + String(rounds.length) + ' 轮' + (onlyAction ? '（筛后 ' + String(shownRounds.length) + '）' : '') + '（点一行看该轮完整操作单）'),
          h('span', { className: 'adc-spacer', key: 'sp' }),
          h('label', { className: 'adc-note', key: 'f', 'data-monitor-flow-filter': 'true', style: { display: 'inline-flex', alignItems: 'center', gap: '4px' } }, [
            h('input', {
              key: 'i', type: 'checkbox', checked: onlyAction,
              onChange: (event) => setOnlyAction(event.target.checked),
            }),
            h('span', { key: 'l' }, '只看有动作/异常'),
          ]),
          h('span', { className: 'adc-chip ok', key: 'c1', 'data-monitor-count': 'computed' },
            '已计算 ' + String(d?.counts?.computed ?? 0) + ' 轮'),
          h('span', {
            className: 'adc-chip ' + ((d?.counts?.notComputed ?? 0) > 0 ? 'bad' : 'unknown'),
            key: 'c2', 'data-monitor-count': 'not-computed',
          }, '未计算 ' + String(d?.counts?.notComputed ?? 0) + ' 轮'),
        ]),
        rounds.length === 0
          ? h('div', { className: 'adc-empty', key: 'e' }, '还没有轮次 —— 点「跑一轮」或「启动监测」')
          : h('div', { className: 'adc-tablewrap', key: 'tw', 'data-table-wrap': 'monitor-rounds' },
            h('table', { className: 'adc-cmp-table', key: 'tb', 'data-table': 'monitor-rounds' }, [
            h('thead', { key: 'th' }, h('tr', { key: 'r' }, [
              h('th', { key: 'a' }, '时间'), h('th', { key: 'b' }, 'bar（北京）'), h('th', { key: 'e' }, '引擎'),
              /* 🔴 2026-11-17：每轮都标出跑的是哪只策略 —— 这一列是"到底在跑谁"的逐轮证据，
                 事故现场就是因为页面上任何地方都看不到它，老板只能靠下拉框猜。 */
              h('th', { key: 'st', title: '该轮实际使用的策略文件名（来自 monitor.jsonl 原始记录）' }, '策略'),
              /* 「参与」= 参与计算的标的数（57）；老板曾把它误读成"信号数" ⇒ 改名 + 旁边单列「信号」 */
              h('th', { key: 'c', title: '参与本轮计算的标的数（不是信号数）' }, '参与'),
              h('th', { key: 's', title: '本轮真正有目标（非零权重）的标的数' }, '信号'),
              h('th', { key: 'g' }, '是否已计算'),
              /* 2026-11-17：这一列让老板一眼看出"该轮要不要动手"（点行看怎么买/怎么卖的明细） */
              h('th', { key: 'o', title: '该轮要下的单：B=BUY 笔数 / S=SELL 笔数；「不动」= 目标与上一轮一致' }, '单'),
              h('th', { key: 'd' }, '原因码'), h('th', { key: 'f' }, '耗时'),
            ])),
            h('tbody', { key: 'b' }, shownRounds.slice().reverse().map((row, i) => {
              /* 🔴 「算了但没信号」vs「根本没算」必须长得不一样（老板 2026-11-06 要求） */
              const rowComputed = row.computed === true
                || (row.computed === undefined && row.ok === true && (row.code === null || row.code === undefined))
              const code = row.code ?? (rowComputed ? null : 'NOT_COMPUTED')
              /* 「参与」与「信号」**直接读引擎给的现成字段**（`why.n_symbols` / `why.n_nonzero`），不另算口径；
                 老记录没有 why 时退回 targets 的长度（同样不是新口径）。 */
              const tgt = row.targets ?? {}
              const nPart = Number(row.why?.n_symbols ?? Object.keys(tgt).length)
              const nNonzero = Number(row.why?.n_nonzero
                ?? Object.values(tgt).filter((w) => Math.abs(Number(w)) > 1e-12).length)
              const maxW = Object.values(tgt).reduce((acc, w) => {
                const v = Math.abs(Number(w))
                return Number.isFinite(v) && v > acc ? v : acc
              }, 0)
              const hasSignal = rowComputed && nNonzero > 0
              /* 该轮的操作单笔数（老记录没有 orders ⇒ '—'，不冒充"不动"） */
              const rowOrders = row.orders && typeof row.orders === 'object' ? row.orders : null
              const nBuy = Array.isArray(rowOrders?.buy) ? rowOrders.buy.length : 0
              const nSell = Array.isArray(rowOrders?.sell) ? rowOrders.sell.length : 0
              const missed = Number(row.gap?.missed_bars ?? 0)
              return h('tr', {
                key: String(row.ts_ms ?? i) + i,
                'data-monitor-round': String(row.ts_ms ?? i),
                'data-round-computed': rowComputed ? 'true' : 'false',
                'data-round-code': code ?? '',
                'data-round-ok': row.ok === true ? 'true' : 'false',
                'data-round-signal': hasSignal ? 'true' : 'false',
                'data-round-nonzero': String(rowComputed ? nNonzero : ''),
                'data-round-participating': String(rowComputed ? nPart : ''),
                'data-round-missed-bars': String(missed),
                onClick: () => setPickedRound(row),
                style: { cursor: 'pointer' },
                className: (pickedRound !== null && pickedRound.ts_ms === row.ts_ms ? 'changed ' : '')
                  + (hasSignal ? 'adc-has-signal ' : '')
                  + (rowComputed ? '' : 'adc-neg'),
              }, [
                h('td', { key: 'a' }, [
                  h('span', { key: 't' }, String(row.ts ?? '—')),
                  missed > 0
                    ? h('span', { className: 'adc-chip bad', key: 'g', title: '上一轮到本轮之间跳过的 bar 数（监测可能停机过）' }, ' ⏭' + String(missed))
                    : null,
                ]),
                h('td', { key: 'b' }, bjTime(row.bar)),
                h('td', { key: 'e' }, String(row.engine ?? '—')),
                h('td', {
                  key: 'st',
                  'data-round-strategy': String(row.strategy ?? ''),
                  className: (selectedRun !== null && row.strategy === selectedRun.strategy) ? 'adc-signal-yes' : '',
                }, String(row.strategy ?? '—')),
                h('td', { key: 'c', 'data-round-participating-cell': rowComputed ? 'true' : 'false' },
                  rowComputed ? String(nPart) : '—'),
                h('td', {
                  key: 's',
                  'data-round-signal-cell': rowComputed ? (hasSignal ? 'yes' : 'none') : 'na',
                  className: hasSignal ? 'adc-signal-yes' : (rowComputed ? 'adc-signal-none' : ''),
                }, hasSignal
                  ? h('span', null, [
                    h('b', { key: 'n' }, '● ' + String(nNonzero) + ' 只'),
                    h('span', { className: 'adc-note', key: 'm' }, ' 最大 +' + maxW.toFixed(4)),
                  ])
                  : (rowComputed ? '0 只' : '—')),
                h('td', { key: 'g', 'data-round-computed-cell': rowComputed ? 'true' : 'false' },
                  rowComputed
                    ? '✓ 已计算'
                    : '✗ 未计算（' + String(row.reason ?? code ?? '原因未给').slice(0, 40) + '）'),
                h('td', {
                  key: 'o',
                  'data-round-orders': rowOrders === null ? '' : (nBuy + nSell > 0 ? 'B' + String(nBuy) + '/S' + String(nSell) : 'none'),
                  className: (nBuy + nSell > 0) ? 'adc-signal-yes' : 'adc-note',
                }, rowOrders === null ? '—' : (nBuy + nSell > 0 ? 'B' + String(nBuy) + '/S' + String(nSell) : '不动')),
                h('td', { key: 'd' }, code === null ? '—' : String(code)),
                h('td', { key: 'f' }, String(row.ms ?? '—') + 'ms'),
              ])
            })),
            ])),
        pickedRound === null
          ? null
          : h('div', { key: 'picked' }, [
            /* 点开某轮 = 看这一轮**当时**该怎么买/怎么卖（不是最近一轮的口径） */
            renderOrders(pickedRound, 'picked-orders'),
            h('div', { className: 'adc-note', key: 'json', 'data-monitor-round-json': String(pickedRound.ts_ms ?? '') },
              JSON.stringify(pickedRound, null, 1).slice(0, 4000)),
          ]),
      ])

      const lastComputed = last !== null && (last.computed === true
        || (last.computed === undefined && last.ok === true && (last.code === null || last.code === undefined)))
      const targetBlock = h('div', { className: 'adc-livecat', key: 'tg', 'data-monitor-targets': market, 'data-last-computed': lastComputed ? 'true' : 'false' }, [
        h('div', { className: 'adc-livecathead', key: 'h' }, [
          h('span', { className: 'adc-title', key: 't', style: { fontSize: '13px' } }, '最近一轮目标'),
          lastComputed
            ? h('span', { className: 'adc-note', key: 'n' },
              String(Object.keys(targets).length) + ' 只 · 非零 ' + String(targetRows.filter((r) => Math.abs(r.w) > 1e-12).length)
              + ' · gross ' + String(last?.gross ?? '—'))
            : h('span', { className: 'adc-chip bad', key: 'n', 'data-monitor-not-computed': 'true' },
              '未计算（' + String(last?.code ?? 'NOT_COMPUTED') + '）'),
        ]),
        lastComputed ? null : h('div', { className: 'adc-banner bad', key: 'nc' },
          '本轮**未计算**：' + String(last?.reason ?? '原因未给') + '　—— 这不是"算了但没信号"，是根本没算出目标。'),
        blocked.length > 0
          ? h('div', { className: 'adc-note', key: 'bl', 'data-monitor-blocked': 'true' },
            '被挡：' + blocked.map((b) => b.code + (b.symbols && b.symbols.length ? '(' + b.symbols.join(',') + ')' : '')).join(' · '))
          : null,
        market === 'ashare'
          ? (!lastComputed ? null : h('div', { key: 'sig' }, (last?.signals ?? []).length === 0
            ? h('div', { className: 'adc-empty', key: 'e', 'data-ashare-signal-empty': 'true' }, '本轮无有效信号')
            : h('table', { className: 'adc-cmp-table', key: 'tb', 'data-table': 'ashare-signals' }, [
              h('thead', { key: 'th' }, h('tr', { key: 'r' }, [
                h('th', { key: 'a' }, '标的'), h('th', { key: 'b' }, '类型'), h('th', { key: 'c' }, '当时建议'), h('th', { key: 'd' }, '状态'),
              ])),
              h('tbody', { key: 'b' }, (last.signals ?? []).map((row, i) => h('tr', { key: i, 'data-ashare-signal': String(row.ts_code) }, [
                h('td', { key: 'a' }, String(row.ts_code)), h('td', { key: 'b' }, String(row.kind ?? '')),
                h('td', { key: 'c' }, String(row.brief ?? '')), h('td', { key: 'd' }, String(row.status ?? '')),
              ]))),
            ])))
          : (!lastComputed
            ? null
            : (targetRows.length === 0
              ? h('div', { className: 'adc-empty', key: 'e', 'data-monitor-target-empty': 'true' },
                '本轮 ' + String(Object.keys(targets).length) + ' 只全部为 0（无目标标的）· gross ' + String(last?.gross ?? '—'))
              : h('div', { className: 'adc-targetgrid', key: 'grid', 'data-monitor-targetgrid': 'true' },
                targetRows.map((row) => h('div', {
                  className: 'adc-targetcell',
                  key: row.sym,
                  'data-monitor-target': row.sym,
                  title: row.sym + ' = ' + String(row.w),
                }, [
                  h('span', { className: 'adc-targetsym', key: 's' }, row.sym),
                  h('b', { className: 'adc-targetw', key: 'w' },
                    (row.w >= 0 ? '+' : '') + row.w.toFixed(4)),
                ]))))),
      ])

      /* 页面顺序（老板 2026-06 排版意见 + 2026-11-17 新增操作单 + 2026-11-18 多实例）：
         实例总览 → 状态 → **怎么买/怎么卖（操作单，主位）** → 最近一轮目标 → 信号流 → 为什么没触发（沉底）。
         操作单提到目标前面：老板要的是"我该做什么"，目标权重是它背后的证据。 */
      return h('div', { className: 'adc-section', 'data-section': 'live', 'data-live-market': market }, [
        rule,
        marketTabs,
        newBar,
        runsBlock,
        selectedRun === null ? null : statusBar,
        selectedRun !== null && lastComputed ? renderOrders(last, 'orders-last') : null,
        selectedRun === null ? null : targetBlock,
        selectedRun === null ? null : flow,
        selectedRun === null ? null : whyBlock,
      ])
    }

    /* ---------------- 第五分区：K 线看板（跨包懒加载，形态 A） ----------------
     * 为什么在仪表台里而不是独立 tab：老板的硬约束是「打开现有仪表台就能看到看板」，
     * 长出一个并行的 conversation.view tab 不满足这条。看板代码仍放在**独立包**
     * `@local/dsh-chart-board-ui`（含 240 KB 第三方 vendor chunk），这里只留一个挂载点。
     * 为什么懒加载：KLineChart 是第三方代码且体积大；只有真点开这一分区才 require.async，
     * 看板装失败/加载失败只影响本分区，策略研发 / 数据健康 / 门禁 / 实盘四个分区照常可用。
     */
    function ChartBoardMount() {
      const [state, setState] = useState({ phase: 'loading', mod: null, error: null })
      useEffect(() => {
        let alive = true
        let task = null
        try {
          task = require.async('@local/dsh-chart-board-ui')
        } catch (error) {
          setState({ phase: 'error', mod: null, error: String((error && error.message) || error) })
          return () => { alive = false }
        }
        Promise.resolve(task)
          .then((mod) => { if (alive) setState({ phase: 'ready', mod, error: null }) })
          .catch((error) => {
            if (alive) setState({ phase: 'error', mod: null, error: String((error && error.message) || error) })
          })
        return () => { alive = false }
      }, [])

      const wrap = (children) => h('div', {
        className: 'adc-section',
        'data-section': 'chart',
        style: { display: 'flex', flexDirection: 'column', overflow: 'hidden', paddingBottom: '8px' },
      }, children)

      if (state.phase === 'loading') {
        return wrap(h('div', { className: 'adc-banner info', key: 'l' }, '正在加载 K 线看板组件（klinecharts 10.1.0）…'))
      }
      if (state.phase === 'error' || typeof (state.mod && state.mod.ChartBoardPanel) !== 'function') {
        return wrap([
          h('div', { className: 'adc-banner bad', key: 'bad' },
            'K 线看板插件未就绪：' + (state.error ?? '插件没有导出 ChartBoardPanel')),
          h('div', { className: 'adc-banner info', key: 'fix' }, [
            h('div', { key: 'l1' }, '安装（一次性，Host 半与 Client 半都要装）：'),
            h('div', { key: 'c1' }, h('code', null, 'plugin_manager install_bundle target=E:\\A-data\\apps\\dsh_chart_board')),
            h('div', { key: 'c2' }, h('code', null, 'plugin_manager install_bundle target=E:\\A-data\\apps\\dsh_chart_board\\ui')),
            h('div', { key: 'l2' }, '装完刷新本页（或停用→启用仪表台）。看板是懒加载的，其余四个分区不受影响。'),
          ]),
        ])
      }
      return h(state.mod.ChartBoardPanel, { key: 'board' })
    }

    /**
     * 独立前端服务（P0）：薄 iframe 壳。
     *
     * 背景（老板 2026-12-03）：仪表台要能**脱离 DSH** 用独立端口打开；DSH 侧则以插件形式打开同一端口。
     * 实现：`standalone.mjs` 把同一份 `engine.js`（Host 半）跑成 `http://127.0.0.1:8787`，
     * 页面复用本文件（Client 半）的渲染 —— 所以这里**只放一个 iframe**，不复制任何 UI 代码。
     * 原生「仪表台」tab（VIEW_ID）保留不删，作为回退与对照。
     */
    function StandaloneFrameView() {
      const url = 'http://127.0.0.1:8787/'
      return h('div', {
        className: 'adc-root',
        'data-slot': 'adata-console-standalone',
        style: { display: 'flex', flexDirection: 'column', height: '100%', minHeight: '520px' },
      }, [
        h('div', {
          className: 'adc-banner info',
          key: 'hint',
          style: { margin: '6px 14px', flex: '0 0 auto' },
        }, t('standalone.hint') + ' ' + url),
        h('iframe', {
          key: 'frame',
          src: url,
          title: 'A-data 仪表台 · 独立服务',
          style: { flex: '1', width: '100%', border: '0', background: '#0d1117', minHeight: '460px' },
        }),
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
      /* 页面分区：策略研发（默认）/ 数据健康 / 门禁 / 实盘 / K 线看板 —— 五个是同一 tab 内的分区，不挤掉策略研发 */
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
          section === 'strategy'
            ? t('subtitle')
            : section === 'health'
              ? '数据健康'
              : section === 'gate'
                ? '门禁'
                : section === 'chart'
                  ? 'K 线看板 · 加密（时间轴 UTC）'
                  : '实盘台账'),
        h('span', { className: 'adc-spacer', key: 'sp0' }),
        h('div', { className: 'adc-sections', key: 'sec', 'data-role': 'section-tabs' }, [
          ['strategy', '策略研发'],
          ['health', '数据健康'],
          ['gate', '门禁'],
          ['live', '实盘'],
          ['chart', 'K 线看板'],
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
              : section === 'chart'
                ? h(ChartBoardMount, { key: 'chart' })
                : h(LiveMonitorSection, { key: 'live', t }),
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

        /* 独立前端服务（iframe 壳）：同一个端口 http://127.0.0.1:8787，与原生 tab 并存 */
        ctx.slots.inject('conversation.view', () => ctx.slots.register({
          name: 'conversation.view',
          id: 'adata-console-standalone',
          order: 21,
          locale: NS,
          label: () => t('view.standaloneLabel'),
        }, StandaloneFrameView))
      },
    }
  },
})
