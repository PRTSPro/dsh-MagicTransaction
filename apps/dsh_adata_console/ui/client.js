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
    /** 左侧栏面板 id（sidebar.panellist 的 id 与 main 的 key 都用它；选中即整页渲染）。 */
    const PANEL_ID = 'adata-console'
    /** Host 路由前缀。 */
    const API = '/adata-console/api'
    /** 建索引时的状态轮询间隔。 */
    const POLL_MS = 1000

    const zh = {
      'panel.label': '仪表台',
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
      'panel.label': 'Console',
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
/* 可读性收敛（2026-12-03 老板：「好多数字都淡到看不清」）——只调对比度/字号/字重，不动版面。
   深色主题下把次级/说明文字统一提到 label-secondary（DSH 主题里比 caption 更亮），
   数值单元格加一档字重；对比度见 README 的「UI 可读性对照」。 */
.adc-sub,.adc-colhead,.adc-mlabel,.adc-note,.adc-rmeta,.adc-empty,.adc-signal-none,
.adc-cmp-table th,.adc-cmp-table td,.adc-runrow{color:var(--dsw-alias-label-secondary,#c9d1d9)}
.adc-num,.adc-cmp-table td{font-weight:500}

/* ══════════════ 2026-12-03 三栏重排 + 家族树 + 图表强化（只加样式，不推倒版面） ══════════════ */
/* 比例：左栏家族树 320（能放下 30 字符策略名）、中栏图表吃满剩余、右栏 run 表 356 */
.adc-body{grid-template-columns:var(--adc-col-left,320px) minmax(0,1fr) var(--adc-col-right,356px)}
@media (max-width:1280px){.adc-body{grid-template-columns:var(--adc-col-left,280px) minmax(0,1fr) var(--adc-col-right,320px)}}
@media (max-width:1180px){.adc-body{grid-template-columns:var(--adc-col-left,248px) minmax(0,1fr) var(--adc-col-right,300px)}}
/* 关键 6 数：一眼看到，字号比原来的通用指标卡大一档 */
.adc-key{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:8px;margin:0 0 10px}
@media (max-width:1100px){.adc-key{grid-template-columns:repeat(3,minmax(0,1fr))}}
.adc-key .adc-metric{padding:7px 10px}
.adc-key .adc-mval{font-size:19px;letter-spacing:.2px}
.adc-key .adc-mlabel{font-size:11.5px}
/* 次级指标：紧凑两列，不跟关键数抢视觉 */
.adc-submetrics{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:6px;margin-bottom:10px}
.adc-submetrics .adc-metric{padding:5px 9px;background:transparent}
.adc-submetrics .adc-mval{font-size:13.5px;font-weight:600}
/* 图表容器：中栏吃满宽度，图高由组件给（默认 320），比表格区高 */
.adc-uplot{width:100%;position:relative}
.adc-uplot .u-over{cursor:crosshair}
.adc-xhair{font-size:11.5px;line-height:1.5;color:var(--dsw-alias-label-secondary,#c9d1d9);
  font-variant-numeric:tabular-nums;margin:2px 0 4px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.adc-xhair[data-cursor="idle"]{color:var(--dsw-alias-label-caption,#8b949e)}
.adc-rangestat{display:flex;gap:12px;align-items:center;flex-wrap:wrap;font-size:11.5px;
  padding:4px 8px;margin-top:4px;border-radius:6px;background:var(--dsw-alias-bg-layer-2,rgba(127,127,127,.10))}
.adc-rangetitle{font-weight:600;color:var(--dsw-alias-label-secondary,#c9d1d9)}
/* 左栏家族树 / 虚拟滚动列表 */
.adc-vlist{flex:1 1 auto;min-height:0;overflow:auto;position:relative;margin:0 -4px}
.adc-vlistinner{position:relative;width:100%}
.adc-vrow{position:absolute;left:0;right:0;display:flex;align-items:center;gap:6px;
  padding:0 6px;border-radius:6px;cursor:pointer;border:0;background:transparent;color:inherit;
  text-align:left;font-size:12px;box-sizing:border-box}
.adc-vrow:hover{background:var(--dsw-alias-interactive-bg-hover,rgba(127,127,127,.12))}
.adc-vrow[data-selected="true"]{background:var(--dsw-alias-interactive-bg-active,rgba(59,130,246,.16));
  box-shadow:inset 2px 0 0 var(--dsw-alias-brand-primary,#3b82f6)}
.adc-vrow[data-kind="family"]{font-weight:600;color:var(--dsw-alias-label-secondary,#c9d1d9)}
.adc-chev{width:12px;flex:0 0 12px;font-size:10px;opacity:.8}
.adc-vname{flex:1 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;
  font-family:ui-monospace,Consolas,monospace}
.adc-vmeta{flex:0 0 auto;font-size:11px;color:var(--dsw-alias-label-caption,#9aa7b4);
  font-variant-numeric:tabular-nums}
.adc-famcount{flex:0 0 auto;font-size:10.5px;border-radius:999px;padding:0 6px;line-height:16px;
  border:1px solid var(--dsw-alias-border-l2,rgba(127,127,127,.3));color:var(--dsw-alias-label-caption,#9aa7b4)}
.adc-indent{width:14px;flex:0 0 14px}
/* 右栏 run 表：可排序表头 + 紧凑行 */
.adc-runtable{width:100%;border-collapse:collapse;font-size:11.5px}
.adc-runtable th{position:sticky;top:0;z-index:1;text-align:right;font-weight:600;font-size:11px;
  color:var(--dsw-alias-label-secondary,#c9d1d9);padding:4px 6px;cursor:pointer;white-space:nowrap;
  background:var(--dsw-alias-bg-base,#0d1117);border-bottom:1px solid var(--dsw-alias-border-l2,rgba(127,127,127,.28))}
.adc-runtable th:first-child{text-align:left}
.adc-runtable th[data-sorted="true"]{color:var(--dsw-alias-brand-primary,#3b82f6)}
.adc-runtable td{text-align:right;padding:3px 6px;font-variant-numeric:tabular-nums;
  border-bottom:1px solid var(--dsw-alias-border-l2,rgba(127,127,127,.12));white-space:nowrap}
.adc-runtable td:first-child{text-align:left}
.adc-runtable tbody tr{cursor:pointer}
.adc-runtable tbody tr:hover td{background:var(--dsw-alias-interactive-bg-hover,rgba(127,127,127,.12))}
.adc-runtable tbody tr[data-selected="true"] td{background:var(--dsw-alias-interactive-bg-active,rgba(59,130,246,.16))}
.adc-runfilter{display:flex;gap:6px;margin-bottom:6px}
.adc-runfilter .adc-input{height:26px}
/* 月度热力图 */
.adc-heat{display:grid;grid-template-columns:44px repeat(12,minmax(0,1fr));gap:2px;font-size:10.5px}
.adc-heatlabel{color:var(--dsw-alias-label-caption,#9aa7b4);text-align:right;padding-right:4px;
  font-variant-numeric:tabular-nums;line-height:18px}
.adc-heathead{text-align:center;color:var(--dsw-alias-label-caption,#9aa7b4);line-height:16px}
.adc-heatcell{height:18px;border-radius:2px;line-height:18px;text-align:center;
  font-variant-numeric:tabular-nums;font-size:10px;color:#e6edf3;overflow:hidden}
/* 直方图 */
.adc-hist{display:flex;align-items:flex-end;gap:1px;height:96px;margin:4px 0 2px}
.adc-histbar{flex:1 1 auto;border-radius:1px 1px 0 0;min-height:1px}
.adc-histaxis{display:flex;justify-content:space-between;font-size:10.5px;
  color:var(--dsw-alias-label-caption,#9aa7b4);font-variant-numeric:tabular-nums}
/* 回撤段表 / 加线栏 */
.adc-episodes{width:100%;border-collapse:collapse;font-size:11.5px;margin-top:4px}
.adc-episodes th,.adc-episodes td{padding:2px 6px;text-align:right;
  border-bottom:1px solid var(--dsw-alias-border-l2,rgba(127,127,127,.12));font-variant-numeric:tabular-nums}
.adc-episodes th:first-child,.adc-episodes td:first-child{text-align:left}
.adc-addline{display:flex;gap:6px;align-items:center;flex-wrap:wrap;font-size:11.5px;margin:4px 0 2px}
.adc-linemat{display:inline-flex;align-items:center;gap:4px;border-radius:999px;padding:1px 4px 1px 8px;
  border:1px solid var(--dsw-alias-border-l2,rgba(127,127,127,.3));font-size:11px;white-space:nowrap}
.adc-linemat[data-off="true"]{opacity:.45}
.adc-linemat button{border:0;background:transparent;color:inherit;cursor:pointer;padding:0 3px;
  font-size:11px;line-height:1}
.adc-inline-note{font-size:11px;color:var(--dsw-alias-label-caption,#9aa7b4);margin-top:3px}
.adc-two{display:grid;grid-template-columns:1fr 1fr;gap:10px}
@media (max-width:1320px){.adc-two{grid-template-columns:1fr}}

/* uPlot 1.6.31 发行样式内联（DSH 侧没有外链 css；与 uPlot.min.css 等值） */
.uplot, .uplot *, .uplot *::before, .uplot *::after {box-sizing: border-box;}.uplot {font-family: system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, "Noto Sans", sans-serif, "Apple Color Emoji", "Segoe UI Emoji", "Segoe UI Symbol", "Noto Color Emoji";line-height: 1.5;width: min-content;}.u-title {text-align: center;font-size: 18px;font-weight: bold;}.u-wrap {position: relative;user-select: none;}.u-over, .u-under {position: absolute;}.u-under {overflow: hidden;}.uplot canvas {display: block;position: relative;width: 100%;height: 100%;}.u-axis {position: absolute;}.u-legend {font-size: 14px;margin: auto;text-align: center;}.u-inline {display: block;}.u-inline * {display: inline-block;}.u-inline tr {margin-right: 16px;}.u-legend th {font-weight: 600;}.u-legend th > * {vertical-align: middle;display: inline-block;}.u-legend .u-marker {width: 1em;height: 1em;margin-right: 4px;background-clip: padding-box !important;}.u-inline.u-live th::after {content: ":";vertical-align: middle;}.u-inline:not(.u-live) .u-value {display: none;}.u-series > * {padding: 4px;}.u-series th {cursor: pointer;}.u-legend .u-off > * {opacity: 0.3;}.u-select {background: rgba(0,0,0,0.07);position: absolute;pointer-events: none;}.u-cursor-x, .u-cursor-y {position: absolute;left: 0;top: 0;pointer-events: none;will-change: transform;}.u-hz .u-cursor-x, .u-vt .u-cursor-y {height: 100%;border-right: 1px dashed #607D8B;}.u-hz .u-cursor-y, .u-vt .u-cursor-x {width: 100%;border-bottom: 1px dashed #607D8B;}.u-cursor-pt {position: absolute;top: 0;left: 0;border-radius: 50%;border: 0 solid;pointer-events: none;will-change: transform;background-clip: padding-box !important;}.u-axis.u-off, .u-select.u-off, .u-cursor-x.u-off, .u-cursor-y.u-off, .u-cursor-pt.u-off {display: none;}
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
          x: PAD.l - 6, y: t.y + 3.5, textAnchor: 'end', fontSize: 11,
          fill: 'currentColor', opacity: 0.85,
        }, percent ? (t.value * 100).toFixed(0) + '%' : t.value.toFixed(2))),
        ...xTicks.map((i) => h('text', {
          key: 'x' + i,
          x: xAt(i), y: CHART_H - 6, textAnchor: i === 0 ? 'start' : (i === n - 1 ? 'end' : 'middle'),
          fontSize: 11, fill: 'currentColor', opacity: 0.85,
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

    /* --------------------------------------- 权益曲线 → 绩效衍生（纯前端算） */

    /** 权益点 `[[date, value]]` → 逐 bar 简单收益（首点没有前值，跳过）。 */
    function barReturns(points) {
      const out = []
      if (!Array.isArray(points)) return out
      for (let i = 1; i < points.length; i += 1) {
        const prev = points[i - 1]?.[1]
        const cur = points[i]?.[1]
        if (!Number.isFinite(prev) || !Number.isFinite(cur) || prev <= 0) continue
        out.push({ date: String(points[i][0]).slice(0, 10), ret: cur / prev - 1 })
      }
      return out
    }

    /** 两个 ISO 日期相差的自然日数（都按 UTC 零点算，避免时区把天数算歪）。 */
    const daysBetween = (from, to) => {
      const a = Date.parse(String(from).slice(0, 10) + 'T00:00:00Z')
      const b = Date.parse(String(to).slice(0, 10) + 'T00:00:00Z')
      if (!Number.isFinite(a) || !Number.isFinite(b)) return null
      return Math.round((b - a) / 86400000)
    }

    /**
     * 回撤段（水下区间）：连续 dd<0 的一段 = 一次回撤。
     * 深度 = 段内最小 dd（负数）；恢复天数 = 谷底→回到 0 的自然日；未回到 0 记 null（还在水下）。
     */
    function drawdownEpisodes(points) {
      const episodes = []
      if (!Array.isArray(points) || points.length === 0) {
        return { episodes, avgDepth: null, avgRecovery: null, maxRecovery: null, maxDepth: null, ongoing: null }
      }
      let open = null
      for (const [rawDate, dd] of points) {
        const date = String(rawDate).slice(0, 10)
        if (!(dd < 0)) {
          if (open !== null) {
            open.recoverDate = date
            open.recoveryDays = daysBetween(open.troughDate, date)
            episodes.push(open)
            open = null
          }
          continue
        }
        if (open === null) open = { startDate: date, troughDate: date, depth: dd, recoverDate: null, recoveryDays: null }
        else if (dd < open.depth) {
          open.depth = dd
          open.troughDate = date
        }
      }
      if (open !== null) episodes.push(open)
      let depthSum = 0
      let recSum = 0
      let recCount = 0
      let maxRecovery = 0
      let maxDepth = 0
      for (const ep of episodes) {
        depthSum += Math.abs(ep.depth)
        if (Math.abs(ep.depth) > maxDepth) maxDepth = Math.abs(ep.depth)
        if (ep.recoveryDays !== null) {
          recSum += ep.recoveryDays
          recCount += 1
          if (ep.recoveryDays > maxRecovery) maxRecovery = ep.recoveryDays
        }
      }
      return {
        episodes,
        avgDepth: episodes.length === 0 ? null : depthSum / episodes.length,
        avgRecovery: recCount === 0 ? null : recSum / recCount,
        maxRecovery,
        maxDepth,
        ongoing: episodes.length > 0 && episodes[episodes.length - 1].recoveryDays === null
          ? episodes[episodes.length - 1]
          : null,
      }
    }

    /** 月度收益：月内最后权益 / 上月最后权益 - 1（首月用月内首个权益做基）。 */
    function monthlyReturns(points) {
      const out = []
      if (!Array.isArray(points) || points.length === 0) return out
      let prevMonthLast = null
      let month = null
      let monthFirst = null
      let monthLast = null
      const flush = () => {
        if (month === null) return
        const base = prevMonthLast === null ? monthFirst : prevMonthLast
        if (Number.isFinite(base) && base > 0 && Number.isFinite(monthLast)) {
          out.push({ ym: month, ret: monthLast / base - 1 })
        }
        prevMonthLast = monthLast
      }
      for (const [rawDate, value] of points) {
        const ym = String(rawDate).slice(0, 7)
        if (ym !== month) {
          flush()
          month = ym
          monthFirst = value
        }
        monthLast = value
      }
      flush()
      return out
    }

    /** 滚动统计：窗口 w 根 bar 的均值/标准差 → 年化夏普与年化波动。 */
    function rollingStats(rets, window, annualBars = 252) {
      const out = []
      if (!Array.isArray(rets) || rets.length < window || window < 2) return out
      let sum = 0
      let sumSq = 0
      for (let i = 0; i < rets.length; i += 1) {
        const r = rets[i].ret
        sum += r
        sumSq += r * r
        if (i >= window) {
          const drop = rets[i - window].ret
          sum -= drop
          sumSq -= drop * drop
        }
        if (i >= window - 1) {
          const mean = sum / window
          const variance = Math.max(0, sumSq / window - mean * mean)
          const sd = Math.sqrt(variance)
          out.push({
            date: rets[i].date,
            sharpe: sd > 0 ? (mean / sd) * Math.sqrt(annualBars) : null,
            vol: sd * Math.sqrt(annualBars),
          })
        }
      }
      return out
    }

    /** 等宽分箱直方图（返回箱中心/计数，空数组时返回 []）。 */
    function histogram(values, bins = 21) {
      const nums = (Array.isArray(values) ? values : []).filter((v) => Number.isFinite(v))
      if (nums.length === 0) return []
      let min = Math.min(...nums)
      let max = Math.max(...nums)
      if (min === max) {
        min -= 0.001
        max += 0.001
      }
      const width = (max - min) / bins
      const counts = new Array(bins).fill(0)
      for (const v of nums) {
        const idx = Math.min(bins - 1, Math.max(0, Math.floor((v - min) / width)))
        counts[idx] += 1
      }
      return counts.map((n, i) => ({ center: min + width * (i + 0.5), count: n, width }))
    }

    /**
     * trades.json → 成交级指标。
     * 最好/最差/平均每笔取 `pnl`（卖出行的已实现盈亏）；
     * 持仓时长用 FIFO 把 buy 队列与 sell 配对（同一标的），单位自然日。
     */
    function tradeStatsFrom(rows) {
      const list = Array.isArray(rows) ? rows : []
      const pnls = []
      for (const row of list) {
        /* ⚠ 不要直接 Number(row.pnl)：Number(null) === 0，会把「未实现盈亏」当 0 混进平均 */
        const raw = row?.pnl
        if (raw === null || raw === undefined || raw === '') continue
        const v = Number(raw)
        if (Number.isFinite(v)) pnls.push(v)
      }
      const openLots = new Map()
      const holds = []
      for (const row of list) {
        const sym = String(row?.ts_code ?? row?.symbol ?? row?.code ?? '')
        const side = String(row?.side ?? '').toLowerCase()
        const date = String(row?.date ?? row?.time ?? '').slice(0, 10)
        if (date === '') continue
        if (side === 'buy') {
          const q = openLots.get(sym)
          if (q === undefined) openLots.set(sym, [date])
          else q.push(date)
        } else if (side === 'sell') {
          const q = openLots.get(sym)
          if (q !== undefined && q.length > 0) {
            const bought = q.shift()
            const held = daysBetween(bought, date)
            if (held !== null && held >= 0) holds.push(held)
          }
        }
      }
      const sum = pnls.reduce((acc, v) => acc + v, 0)
      return {
        n: pnls.length,
        best: pnls.length === 0 ? null : Math.max(...pnls),
        worst: pnls.length === 0 ? null : Math.min(...pnls),
        avg: pnls.length === 0 ? null : sum / pnls.length,
        maxHold: holds.length === 0 ? null : Math.max(...holds),
        avgHold: holds.length === 0 ? null : holds.reduce((acc, v) => acc + v, 0) / holds.length,
        paired: holds.length,
      }
    }

    const COLORS = ['#3b82f6', '#f59e0b', '#8b5cf6', '#10b981', '#ef4444']

    /* --------------------------------------------- 交互图（uPlot，按需加载） */

    /** uPlot 的包内 chunk（与 K 线看板同样是「UMD + __ModuleLoader__ 外壳」，不走 npm）。 */
    const UPLOT_CHUNK = './client.vendor-uplot.js'
    let uplotPromise = null

    /** 懒加载 uPlot：首次画图才拉 chunk；失败可重试，且调用方会退回手写 SVG。 */
    function loadUPlot() {
      if (typeof window !== 'undefined' && typeof window.uPlot === 'function') return Promise.resolve(window.uPlot)
      if (uplotPromise !== null) return uplotPromise
      uplotPromise = Promise.resolve()
        .then(() => require.async(UPLOT_CHUNK))
        .then((mod) => {
          const lib = mod !== null && typeof mod?.default === 'function' ? mod.default : (window.uPlot || mod)
          if (typeof lib !== 'function') throw new Error('uPlot 模块未导出构造函数')
          return lib
        })
        .catch((error) => {
          uplotPromise = null
          throw error
        })
      return uplotPromise
    }

    const AXIS_STROKE = '#8b949e'
    const GRID_STROKE = 'rgba(127,127,127,.20)'

    /**
     * 交互式多线图。
     * 功能：十字光标（吸附到最近 bar，读数精确到日）+ 滚轮缩放 + 拖拽平移 + 框选区间统计 +
     * 图例逐条开关（由父组件管可见性，这里只画传入的线）。
     * uPlot 加载失败时退回手写 SVG（`LineChart`）：功能降级，但绝不白屏。
     */
    function InteractiveChart({ lines, dates, height = 320, percent = false, ariaLabel, emptyHint }) {
      const hostRef = useRef(null)
      const chartRef = useRef(null)
      const [width, setWidth] = useState(0)
      const [failed, setFailed] = useState(null)
      const [hover, setHover] = useState(null)
      const [range, setRange] = useState(null)

      const usable = useMemo(
        () => (Array.isArray(lines) ? lines : []).filter((l) => Array.isArray(l?.values) && l.values.length > 1),
        [lines],
      )
      const pointCount = Array.isArray(dates) ? dates.length : 0
      const data = useMemo(() => {
        const xs = new Array(pointCount)
        for (let i = 0; i < pointCount; i += 1) xs[i] = i
        return [xs, ...usable.map((l) => l.values.map((v) => (Number.isFinite(v) ? v : null)))]
      }, [usable, pointCount])

      useEffect(() => {
        const el = hostRef.current
        if (el === null) return undefined
        const measure = () => setWidth(Math.max(240, Math.floor(el.clientWidth)))
        measure()
        const ro = new ResizeObserver(measure)
        ro.observe(el)
        return () => ro.disconnect()
      }, [])

      useEffect(() => {
        let alive = true
        if (width === 0 || usable.length === 0 || pointCount < 2) return undefined
        loadUPlot().then((uPlot) => {
          if (!alive || hostRef.current === null) return
          if (chartRef.current !== null) {
            chartRef.current.destroy()
            chartRef.current = null
          }
          const pad = [10, 12, 0, 0]
          const opts = {
            width,
            height,
            padding: pad,
            legend: { show: false },
            cursor: {
              drag: { x: true, y: false, setScale: true, uni: 4, dist: 8 },
              points: { size: 5 },
              focus: { prox: 24 },
            },
            scales: { x: { time: false }, y: { auto: true } },
            axes: [
              {
                stroke: AXIS_STROKE,
                grid: { stroke: GRID_STROKE, width: 1 },
                ticks: { stroke: GRID_STROKE, width: 1 },
                font: '11px -apple-system,"Segoe UI","Microsoft YaHei",system-ui,sans-serif',
                size: 26,
                values: (_u, splits) => splits.map((i) => {
                  const idx = Math.round(i)
                  const label = dates[idx]
                  return label === undefined ? '' : String(label).slice(0, 10)
                }),
              },
              {
                stroke: AXIS_STROKE,
                grid: { stroke: GRID_STROKE, width: 1 },
                ticks: { stroke: GRID_STROKE, width: 1 },
                font: '11px -apple-system,"Segoe UI","Microsoft YaHei",system-ui,sans-serif',
                size: 58,
                values: (_u, splits) => splits.map((v) => (percent ? (v * 100).toFixed(1) + '%' : v.toFixed(2))),
              },
            ],
            series: [
              {},
              ...usable.map((l) => ({
                label: l.name,
                stroke: l.color,
                width: l.dash === true ? 1.2 : 1.7,
                dash: l.dash === true ? [5, 4] : undefined,
                points: { show: false },
                spanGaps: false,
              })),
            ],
            hooks: {
              setCursor: [((u) => {
                const idx = u.cursor.idx
                if (idx === null || idx === undefined) {
                  setHover(null)
                  return
                }
                const row = { i: idx, date: dates[idx] === undefined ? '' : String(dates[idx]).slice(0, 10) }
                row.values = usable.map((l) => l.values[idx])
                setHover(row)
              })],
              setScale: [((u) => {
                const x = u.scales.x
                if (x === undefined || !Number.isFinite(x.min) || !Number.isFinite(x.max)) return
                const from = Math.max(0, Math.round(x.min))
                const to = Math.min(pointCount - 1, Math.round(x.max))
                if (to - from < 1 || (from === 0 && to === pointCount - 1)) {
                  setRange(null)
                  return
                }
                setRange({ from, to })
              })],
            },
          }
          const chart = new uPlot(opts, data, hostRef.current)
          chartRef.current = chart
          setFailed(null)
          /* 滚轮缩放（以光标位置为锚点）＋ 双击复位 */
          const over = chart.over
          if (over !== undefined && over !== null) {
            over.addEventListener('wheel', (event) => {
              event.preventDefault()
              const x = chart.scales.x
              if (x === undefined) return
              const span = x.max - x.min
              const box = over.getBoundingClientRect()
              const ratio = box.width > 0 ? Math.min(1, Math.max(0, (event.clientX - box.left) / box.width)) : 0.5
              const center = x.min + span * ratio
              const factor = event.deltaY > 0 ? 1.18 : 1 / 1.18
              const nextMin = Math.max(0, center - (center - x.min) * factor)
              const nextMax = Math.min(pointCount - 1, center + (x.max - center) * factor)
              if (nextMax - nextMin > 3) chart.setScale('x', { min: nextMin, max: nextMax })
            }, { passive: false })
            over.addEventListener('dblclick', () => chart.setScale('x', { min: 0, max: pointCount - 1 }))
          }
        }).catch((error) => {
          if (alive) setFailed(String(error && error.message !== undefined ? error.message : error))
        })
        return () => {
          alive = false
          if (chartRef.current !== null) {
            chartRef.current.destroy()
            chartRef.current = null
          }
        }
      }, [width, height, data, usable, dates, pointCount, percent])

      if (usable.length === 0) {
        return h('div', { className: 'adc-empty' }, emptyHint ?? '—')
      }

      /* uPlot 不可用 ⇒ 退回手写 SVG（无十字光标，但曲线仍在） */
      if (failed !== null) {
        return h('div', { key: 'fallback' }, [
          h(LineChart, {
            key: 'svg',
            series: usable,
            dates,
            percent,
            ariaLabel,
          }),
          h('div', { className: 'adc-note', key: 'note' },
            '交互图组件未加载（' + failed + '）⇒ 已退回静态曲线；缩放/十字光标暂不可用。'),
        ])
      }

      const readout = hover === null
        ? '移动光标看具体日期与各线数值 · 滚轮缩放 · 拖拽框选一段'
        : hover.date + '　' + usable.map((l) => {
          const v = hover.values[usable.indexOf(l)]
          return l.name + ' ' + (Number.isFinite(v) ? v.toFixed(4) : '—')
        }).join('　') + (() => {
          const base = hover.values[0]
          const cur = hover.values[usable.length - 1]
          if (usable.length < 2 || !Number.isFinite(base) || !Number.isFinite(cur) || base === 0) return ''
          const excess = cur / base - 1
          return '　超额 ' + (excess >= 0 ? '+' : '') + (excess * 100).toFixed(2) + '%'
        })()

      const rangeStats = (() => {
        if (range === null) return null
        const out = []
        for (const l of usable) {
          const a = l.values[range.from]
          const b = l.values[range.to]
          if (!Number.isFinite(a) || !Number.isFinite(b) || a === 0) continue
          let peak = -Infinity
          let worst = 0
          for (let i = range.from; i <= range.to; i += 1) {
            const v = l.values[i]
            if (!Number.isFinite(v)) continue
            if (v > peak) peak = v
            if (peak > 0) worst = Math.min(worst, v / peak - 1)
          }
          out.push({ name: l.name, ret: b / a - 1, mdd: worst })
        }
        return out
      })()

      return h('div', { key: 'interactive' }, [
        h('div', { className: 'adc-xhair', key: 'readout', 'data-cursor': hover === null ? 'idle' : 'active' }, readout),
        h('div', {
          key: 'host',
          ref: hostRef,
          className: 'adc-uplot',
          style: { height: height + 'px' },
          'data-points': String(pointCount),
        }),
        range !== null && rangeStats !== null
          ? h('div', { className: 'adc-rangestat', key: 'range' }, [
            h('span', { key: 't', className: 'adc-rangetitle' },
              '区间 ' + String(dates[range.from] ?? '').slice(0, 10) + ' ~ ' + String(dates[range.to] ?? '').slice(0, 10)
              + '（' + (range.to - range.from + 1) + ' 根）'),
            ...rangeStats.map((s, i) => h('span', { key: 's' + i, className: 'adc-num' },
              s.name + ' ' + fmtPct(s.ret) + ' / 区间回撤 ' + fmtDrawdown(s.mdd))),
            h('button', {
              key: 'reset',
              type: 'button',
              className: 'adc-btn',
              onClick: () => {
                if (chartRef.current !== null) chartRef.current.setScale('x', { min: 0, max: pointCount - 1 })
                setRange(null)
              },
            }, '复位'),
          ])
          : null,
      ])
    }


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

    /* ------------------------------------------------ 家族树 / Run 表 / 新图 */

    const FAMILY_PREFIXES = ['crypto', 'btc', 'etf', 'fut', 'ashare', 'idx']

    /** 去掉市场前缀（crypto_/btc_/etf_/fut_/ashare_/idx_）后的策略名核心。 */
    function coreName(name) {
      for (const prefix of FAMILY_PREFIXES) {
        if (name.startsWith(prefix + '_')) return name.slice(prefix.length + 1)
      }
      return name
    }

    /**
     * 家族自动聚类（默认视图）——规则是 Leader 2026-12-03 定的：
     * 去掉市场前缀后按 **token 对齐的最长公共前缀** 聚类，前缀至少覆盖 2 个成员才算家族，
     * 覆盖不到的算单例。实测 520 策略 → 约 150 家族 / 27 单例（与 Leader 读数一致）。
     * `overrides` 来自 group_overrides.json（`策略名 → 家族名` 或 `→ "__single__"`），
     * 精确分类由 Javes 产出后直接覆盖，**代码里不硬编码任何分组**。
     */
    function clusterFamilies(names, overrides) {
      const list = Array.isArray(names) ? names : []
      const tokens = new Map()
      for (const name of list) tokens.set(name, coreName(name).split('_'))
      const prefixCount = new Map()
      for (const [, toks] of tokens) {
        for (let k = 1; k < toks.length; k += 1) {
          const key = toks.slice(0, k).join('_')
          prefixCount.set(key, (prefixCount.get(key) ?? 0) + 1)
        }
      }
      const groups = new Map()
      for (const name of list) {
        const toks = tokens.get(name)
        let family = null
        for (let k = 1; k < toks.length; k += 1) {
          const key = toks.slice(0, k).join('_')
          if ((prefixCount.get(key) ?? 0) >= 2) family = key
          else break
        }
        const override = overrides !== null && overrides !== undefined ? overrides[name] : undefined
        if (typeof override === 'string') family = override === '__single__' ? null : override
        const key = family === null ? '\u0000single\u0000' + name : family
        const bucket = groups.get(key)
        if (bucket === undefined) groups.set(key, [name])
        else bucket.push(name)
      }
      return groups
    }

    /** 虚拟滚动列表：只渲染视口内的行（520 条策略展开也不卡）。 */
    function VirtualList({ rows, rowHeight, renderRow }) {
      const boxRef = useRef(null)
      const [height, setHeight] = useState(420)
      const [scrollTop, setScrollTop] = useState(0)
      useEffect(() => {
        const el = boxRef.current
        if (el === null) return undefined
        const measure = () => setHeight(Math.max(120, Math.floor(el.clientHeight)))
        measure()
        const ro = new ResizeObserver(measure)
        ro.observe(el)
        return () => ro.disconnect()
      }, [])
      const overscan = 8
      const start = Math.max(0, Math.floor(scrollTop / rowHeight) - overscan)
      const count = Math.ceil(height / rowHeight) + overscan * 2
      const slice = rows.slice(start, start + count)
      return h('div', {
        className: 'adc-vlist',
        ref: boxRef,
        onScroll: (event) => setScrollTop(event.currentTarget.scrollTop),
        'data-rows': String(rows.length),
      }, h('div', { className: 'adc-vlistinner', style: { height: (rows.length * rowHeight) + 'px' } },
        slice.map((row, i) => h('div', {
          key: row.key,
          style: {
            position: 'absolute',
            top: ((start + i) * rowHeight) + 'px',
            left: 0,
            right: 0,
            height: rowHeight + 'px',
          },
        }, renderRow(row)))))
    }

    /** 左栏一行：家族（可折叠，显示成员数 + run 合计）或策略。 */
    function TreeRow({ item, onToggle, onSelect, t }) {
      if (item.kind === 'family') {
        return h('button', {
          type: 'button',
          className: 'adc-vrow',
          'data-kind': 'family',
          'data-family': item.label,
          onClick: () => onToggle(item.groupKey === undefined ? item.label : item.groupKey),
          title: item.label + ' · ' + item.count + ' 个策略 · ' + item.runs + ' runs',
        }, [
          h('span', { key: 'c', className: 'adc-chev' }, item.expanded ? '▾' : '▸'),
          h('span', { key: 'n', className: 'adc-vname' }, item.label),
          h('span', { key: 'k', className: 'adc-famcount' }, String(item.count)),
          h('span', { key: 'r', className: 'adc-vmeta' }, item.runs + ' run'),
        ])
      }
      const row = item.row
      const latest = row.latest
      const bad = latest !== null && latest !== undefined && latest.metricsState !== 'ok'
      return h('button', {
        type: 'button',
        className: 'adc-vrow',
        'data-selected': row.name === item.selected ? 'true' : 'false',
        'data-strategy': row.name,
        onClick: () => onSelect(row.name),
        title: row.name + ' · ' + row.runs + ' runs' + (bad ? ' · 指标异常' : ''),
      }, [
        h('span', { key: 'i', className: 'adc-indent' }),
        h('span', { key: 'n', className: 'adc-vname' }, row.name),
        h('span', { key: 'm', className: 'adc-vmeta' }, String(row.runs)),
        h('span', {
          key: 'v',
          className: 'adc-vmeta ' + (bad ? 'adc-neg' : (latest === null || latest === undefined ? '' : signClass(latest.total_return))),
        }, bad ? '—' : fmtPct(latest?.total_return)),
      ])
    }

    /** 右栏 Run 表：可排序表头 + 区间/模式筛选；行点击切详情，右侧按钮加入对比。 */
    function RunTable({ runs, currentRun, onPick, onCompare, compare, t }) {
      const [sortKey, setSortKey] = useState('when')
      const [sortDesc, setSortDesc] = useState(true)
      const [filter, setFilter] = useState('')
      const sorted = useMemo(() => {
        const list = Array.isArray(runs) ? runs.slice() : []
        const key = sortKey
        list.sort((a, b) => {
          const av = a[key]
          const bv = b[key]
          if (typeof av === 'string' || typeof bv === 'string') {
            const cmp = String(av ?? '').localeCompare(String(bv ?? ''))
            return sortDesc ? -cmp : cmp
          }
          const an = Number.isFinite(av) ? av : -Infinity
          const bn = Number.isFinite(bv) ? bv : -Infinity
          return sortDesc ? bn - an : an - bn
        })
        const q = filter.trim().toLowerCase()
        return q === '' ? list : list.filter((r) => String(r.run ?? '').toLowerCase().includes(q)
          || String(r.when ?? '').toLowerCase().includes(q))
      }, [runs, sortKey, sortDesc, filter])
      const head = (key, label) => h('th', {
        key,
        'data-sorted': sortKey === key ? 'true' : 'false',
        onClick: () => {
          if (sortKey === key) setSortDesc((v) => !v)
          else {
            setSortKey(key)
            setSortDesc(key !== 'run')
          }
        },
      }, label + (sortKey === key ? (sortDesc ? ' ↓' : ' ↑') : ''))
      return h('div', null, [
        h('div', { className: 'adc-runfilter', key: 'f' }, h('input', {
          key: 'q',
          className: 'adc-input',
          placeholder: '筛 run（名字/日期）…',
          value: filter,
          onChange: (event) => setFilter(event.target.value),
          'data-role': 'run-filter',
        })),
        h('div', { key: 'w', className: 'adc-tablewrap' }, h('table', { className: 'adc-runtable' }, [
          h('thead', { key: 'h' }, h('tr', { key: 'r' }, [
            head('when', '时间'),
            head('total_return', '收益'),
            head('sharpe', '夏普'),
            head('max_drawdown', '回撤'),
            head('trades', '成交'),
            h('th', { key: 'x', title: '加入对比（选两个）' }, '对比'),
          ])),
          h('tbody', { key: 'b' }, sorted.map((run) => {
            const bad = run.metricsState !== 'ok'
            const inCompare = (compare ?? []).some((row) => row.run === run.run)
            return h('tr', {
              key: run.run,
              'data-run': run.run,
              'data-selected': currentRun === run.run ? 'true' : 'false',
              onClick: () => onPick(run),
            }, [
              h('td', { key: 'w' }, fmtWhen(run.when)),
              h('td', { key: 'r', className: bad ? 'adc-neg' : signClass(run.total_return) },
                bad ? t('metricsBad') : fmtPct(run.total_return)),
              h('td', { key: 's' }, bad ? '—' : fmtNum(run.sharpe, 2)),
              h('td', { key: 'd', className: 'adc-num' }, bad ? '—' : fmtDrawdown(run.max_drawdown)),
              h('td', { key: 't' }, bad ? '—' : fmtInt(run.trades)),
              h('td', { key: 'c' }, h('button', {
                type: 'button',
                className: 'adc-btn',
                'data-compare-run': run.run,
                'aria-pressed': inCompare ? 'true' : 'false',
                onClick: (event) => {
                  event.stopPropagation()
                  onCompare(run)
                },
              }, inCompare ? '✓' : '对比')),
            ])
          })),
        ])),
      ])
    }

    /** 月度收益热力图（年 × 月，红绿）+ 最好/最差 3 个月。 */
    function MonthlyHeatmap({ months }) {
      if (!Array.isArray(months) || months.length === 0) {
        return h('div', { className: 'adc-empty' }, '这个 run 没有跨月数据，热力图不适用')
      }
      const years = [...new Set(months.map((m) => m.ym.slice(0, 4)))].sort()
      const byYm = new Map(months.map((m) => [m.ym, m.ret]))
      const maxAbs = Math.max(...months.map((m) => Math.abs(m.ret)), 0.0001)
      const cells = []
      cells.push(h('div', { key: 'corner', className: 'adc-heatlabel' }, ''))
      for (let m = 1; m <= 12; m += 1) {
        cells.push(h('div', { key: 'h' + m, className: 'adc-heathead' }, String(m).padStart(2, '0')))
      }
      for (const year of years) {
        cells.push(h('div', { key: 'y' + year, className: 'adc-heatlabel' }, year))
        for (let m = 1; m <= 12; m += 1) {
          const ym = year + '-' + String(m).padStart(2, '0')
          const ret = byYm.get(ym)
          const ratio = ret === undefined ? 0 : Math.min(1, Math.abs(ret) / maxAbs)
          const bg = ret === undefined
            ? 'transparent'
            : (ret >= 0
              ? 'rgba(63,185,80,' + (0.14 + ratio * 0.72).toFixed(2) + ')'
              : 'rgba(255,123,114,' + (0.14 + ratio * 0.72).toFixed(2) + ')')
          cells.push(h('div', {
            key: 'c' + ym,
            className: 'adc-heatcell',
            style: { background: bg },
            title: ym + (ret === undefined ? '：无数据' : '：' + fmtPct(ret)),
          }, ret === undefined ? '' : (ret * 100).toFixed(1)))
        }
      }
      const ranked = months.slice().sort((a, b) => b.ret - a.ret)
      const fmtList = (list) => list.map((m) => m.ym + ' ' + fmtPct(m.ret)).join('　')
      return h('div', null, [
        h('div', { key: 'g', className: 'adc-heat' }, cells),
        h('div', { key: 'n', className: 'adc-inline-note' },
          '最好：' + fmtList(ranked.slice(0, 3)) + '　｜　最差：' + fmtList(ranked.slice(-3).reverse())),
      ])
    }

    /** 逐 bar 收益分布直方图 + 最好/最差单日。 */
    function ReturnHistogram({ returns }) {
      const values = (Array.isArray(returns) ? returns : []).map((r) => r.ret)
      if (values.length < 3) return h('div', { className: 'adc-empty' }, '收益样本不足')
      const bins = histogram(values, 21)
      const maxCount = Math.max(...bins.map((b) => b.count), 1)
      const positive = values.filter((v) => v > 0).length
      const negative = values.filter((v) => v < 0).length
      const sorted = values.slice().sort((a, b) => a - b)
      return h('div', null, [
        h('div', { key: 'h', className: 'adc-hist' }, bins.map((bin, i) => h('div', {
          key: i,
          className: 'adc-histbar',
          title: fmtPct(bin.center, 2) + '：' + bin.count + ' 根',
          style: {
            height: Math.max(2, Math.round((bin.count / maxCount) * 92)) + 'px',
            background: bin.center >= 0 ? '#3fb950' : '#ff7b72',
            opacity: 0.85,
          },
        }))),
        h('div', { key: 'a', className: 'adc-histaxis' }, [
          h('span', { key: 'l' }, fmtPct(sorted[0], 2)),
          h('span', { key: 'm' }, '0'),
          h('span', { key: 'r' }, fmtPct(sorted[sorted.length - 1], 2)),
        ]),
        h('div', { key: 'n', className: 'adc-inline-note' },
          '样本 ' + values.length + ' 根（上涨 ' + positive + ' / 下跌 ' + negative + ' / 平 '
          + (values.length - positive - negative) + '）　最好单根 ' + fmtPct(sorted[sorted.length - 1], 2)
          + '　最差单根 ' + fmtPct(sorted[0], 2)),
      ])
    }

    /** 滚动指标（夏普 / 波动，窗口可调）。 */
    function RollingPanel({ returns, height }) {
      const [window, setWindow] = useState(30)
      const rolling = useMemo(() => rollingStats(returns, window, 252), [returns, window])
      const lines = useMemo(() => ([
        { name: '滚动夏普', color: '#58a6ff', values: rolling.map((r) => r.sharpe) },
        { name: '滚动波动', color: '#d29922', values: rolling.map((r) => r.vol) },
      ]), [rolling])
      const dates = rolling.map((r) => r.date)
      if (rolling.length < 2) {
        return h('div', { className: 'adc-empty' }, '样本不足以算 ' + window + ' 根滚动指标')
      }
      return h('div', null, [
        h('div', { key: 'w', className: 'adc-addline' }, [
          h('span', { key: 'l', className: 'adc-inline-note' }, '窗口'),
          ...[20, 30, 60, 120].map((w) => h('button', {
            key: w,
            type: 'button',
            className: 'adc-btn',
            'aria-pressed': window === w ? 'true' : 'false',
            onClick: () => setWindow(w),
          }, w + ' 根')),
        ]),
        h('div', { key: 's', className: 'adc-note' }, '上：滚动夏普（年化 √252）；下：滚动波动（年化）。窗口 = ' + window + ' 根 bar。'),
        h(InteractiveChart, {
          key: 'sharpe',
          lines: [lines[0]],
          dates,
          height: Math.round((height ?? 300) * 0.5),
          ariaLabel: 'rolling-sharpe',
        }),
        h(InteractiveChart, {
          key: 'vol',
          lines: [lines[1]],
          dates,
          height: Math.round((height ?? 300) * 0.5),
          percent: true,
          ariaLabel: 'rolling-vol',
        }),
      ])
    }

    /** 回撤详情：深度/持续/恢复三要素 + 最深 5 段明细。 */
    function DrawdownDetail({ episodes }) {
      const data = episodes
      const rows = (data.episodes ?? []).slice().sort((a, b) => a.depth - b.depth).slice(0, 5)
      return h('div', null, [
        h('div', { key: 'k', className: 'adc-submetrics' }, [
          ['最大回撤', fmtDrawdown(data.maxDepth)],
          ['平均回撤', fmtDrawdown(data.avgDepth)],
          ['最长恢复', data.maxRecovery === null ? '—' : data.maxRecovery + ' 天'],
          ['平均恢复', data.avgRecovery === null ? '—' : data.avgRecovery.toFixed(1) + ' 天'],
          ['回撤次数', String((data.episodes ?? []).length)],
          ['当前水下', data.ongoing === null ? '已回到峰值' : '未恢复（' + data.ongoing.startDate + ' 起）'],
        ].map(([label, value], i) => h('div', { className: 'adc-metric', key: i }, [
          h('div', { className: 'adc-mlabel', key: 'l' }, label),
          h('div', { className: 'adc-mval', key: 'v' }, value),
        ]))),
        rows.length === 0 ? null : h('table', { key: 't', className: 'adc-episodes' }, [
          h('thead', { key: 'h' }, h('tr', { key: 'r' }, [
            h('th', { key: 'a' }, '开始'), h('th', { key: 'b' }, '谷底'), h('th', { key: 'c' }, '深度'),
            h('th', { key: 'd' }, '恢复天数'), h('th', { key: 'e' }, '恢复日'),
          ])),
          h('tbody', { key: 'b' }, rows.map((ep, i) => h('tr', { key: i }, [
            h('td', { key: 'a' }, ep.startDate),
            h('td', { key: 'b' }, ep.troughDate),
            h('td', { key: 'c', className: 'adc-neg' }, fmtDrawdown(ep.depth)),
            h('td', { key: 'd' }, ep.recoveryDays === null ? '未恢复' : String(ep.recoveryDays)),
            h('td', { key: 'e' }, ep.recoverDate ?? '—'),
          ]))),
        ]),
      ])
    }

    /**
     * 回测详情（中栏）：
     *   关键 6 数一眼看到 → 主图（多线叠加 + 十字光标 + 缩放/框选）→ 回撤三要素 →
     *   月度热力图 / 收益分布 / 滚动指标 → 报告与产物。
     * 数字来源：equity / drawdown / perf / stats 全来自 `/api/run`（前端算，不新增后端依赖）；
     * 成交级指标（最好/最差/平均每笔、持仓时长）读同一 run 目录的 `trades.json`（经 /api/raw 只读）。
     */
    function RunDetail({ detail, t, strategies }) {
      const [extraLines, setExtraLines] = useState([])
      const [hiddenLines, setHiddenLines] = useState([])
      const [addError, setAddError] = useState(null)
      const [addBusy, setAddBusy] = useState(null)
      const [pickStrategy, setPickStrategy] = useState('')
      const [tradeStats, setTradeStats] = useState(null)
      const [tradeError, setTradeError] = useState(null)
      const detailDir = detail?.dir ?? null
      const equity = detail?.equity
      const dd = detail?.drawdown
      const bench = detail?.benchmark
      const perf = detail?.perf
      const stats = detail?.stats
      const run = detail?.run ?? {}
      const bad = detail !== null && detail.metricsState !== 'ok'

      /* 换 run 时清空叠加线与成交级指标（避免把上一个 run 的线留在图上） */
      useEffect(() => {
        setExtraLines([])
        setHiddenLines([])
        setAddError(null)
        setTradeStats(null)
        setTradeError(null)
      }, [detailDir])

      /* 成交级明细：trades.json 走 /api/raw（同源只读；读不到就如实报，不假装有数） */
      useEffect(() => {
        if (detailDir === null) return undefined
        let alive = true
        const sep = detailDir.includes('\\') ? '\\' : '/'
        const target = detailDir + sep + 'trades.json'
        fetch('/adata-console/api/raw?path=' + encodeURIComponent(target), { credentials: 'same-origin' })
          .then((res) => {
            if (!res.ok) throw new Error('HTTP ' + res.status)
            return res.json()
          })
          .then((rows) => {
            if (alive) setTradeStats(tradeStatsFrom(rows))
          })
          .catch((error) => {
            if (alive) {
              setTradeStats(null)
              setTradeError(String(error && error.message !== undefined ? error.message : error))
            }
          })
        return () => {
          alive = false
        }
      }, [detailDir])

      const dates = useMemo(
        () => (Array.isArray(equity?.points) ? equity.points.map(([d]) => String(d).slice(0, 10)) : []),
        [equity],
      )
      const returns = useMemo(() => barReturns(equity?.points), [equity])
      const months = useMemo(() => monthlyReturns(equity?.points), [equity])
      const episodes = useMemo(() => drawdownEpisodes(dd?.points), [dd])

      const strategyLine = useMemo(() => {
        if (bad || !Array.isArray(equity?.points) || equity.points.length < 2) return null
        const base = equity.points[0][1]
        if (!(base > 0)) return null
        return {
          key: 'strategy',
          name: '策略',
          color: COLORS[0],
          source: 'strategy',
          values: equity.points.map(([, v]) => (Number.isFinite(v) ? v / base : null)),
        }
      }, [equity, bad])

      const benchLines = useMemo(() => (Array.isArray(bench?.series) ? bench.series : []).map((s, i) => ({
        key: 'bench:' + s.name,
        name: s.name,
        color: COLORS[(i + 1) % COLORS.length],
        source: 'benchmark',
        values: s.points.map(([, v]) => (v === null || v === undefined ? null : 1 + v)),
      })), [bench])

      /* 把别的 run 的权益按本 run 的日期轴对齐（前值填充）并归一到 1 —— 叠加对比的唯一公平口径 */
      const alignEquity = useCallback((points) => {
        const map = new Map()
        for (const [d, v] of points) map.set(String(d).slice(0, 10), v)
        let last = null
        const out = []
        for (const day of dates) {
          const v = map.get(day)
          if (Number.isFinite(v)) last = v
          out.push(last)
        }
        const first = out.find((v) => Number.isFinite(v) && v > 0)
        return out.map((v) => (Number.isFinite(v) && Number.isFinite(first) && first > 0 ? v / first : null))
      }, [dates])

      const addStrategyRun = useCallback(async (name) => {
        if (name === '') return
        setAddBusy(name)
        setAddError(null)
        try {
          const versions = await apiGet('/versions?strategy=' + encodeURIComponent(name))
          const nodes = versions.versions ?? []
          const node = nodes[nodes.length - 1]
          const runName = node?.latest?.run
          if (runName === undefined) throw new Error('这个策略还没有 run')
          const data = await apiGet('/run?strategy=' + encodeURIComponent(name) + '&run=' + encodeURIComponent(runName))
          if (data.ready === false) throw new Error('索引正在重建，稍后再试')
          const points = data.equity?.points
          if (!Array.isArray(points) || points.length < 2) throw new Error('这个 run 没有权益曲线')
          const key = 'run:' + name + ':' + runName
          setExtraLines((prev) => {
            if (prev.some((line) => line.key === key)) return prev
            return [...prev, {
              key,
              name: name + ' ' + String(runName).slice(0, 15),
              color: COLORS[(prev.length + 3) % COLORS.length],
              source: 'other',
              values: alignEquity(points),
            }]
          })
        } catch (error) {
          setAddError(String(error && error.message !== undefined ? error.message : error))
        } finally {
          setAddBusy(null)
        }
      }, [alignEquity])

      const addBenchmark = useCallback((key) => {
        const hit = benchLines.find((line) => line.key === key)
        if (hit === undefined) return
        setExtraLines((prev) => (prev.some((line) => line.key === hit.key) ? prev : [...prev, { ...hit }]))
      }, [benchLines])

      if (detail === null) return h('div', { className: 'adc-empty' }, t('loading'))
      if (detail.ready === false) return h('div', { className: 'adc-empty' }, t('building') + '…')

      /* 可用的线 = 策略 + 全部基准 + 手加的线；可见性：策略+第 1 条基准默认开，其余按需 */
      const allLines = []
      if (strategyLine !== null) allLines.push(strategyLine)
      for (const line of benchLines) allLines.push(line)
      for (const line of extraLines) {
        if (!allLines.some((row) => row.key === line.key)) allLines.push(line)
      }
      const defaultVisible = (line) => {
        if (line.source === 'strategy') return true
        if (line.source === 'benchmark') {
          const idx = benchLines.findIndex((row) => row.key === line.key)
          return idx === 0 || extraLines.some((row) => row.key === line.key)
        }
        return true
      }
      const visibleLines = allLines.filter((line) => defaultVisible(line) && !hiddenLines.includes(line.key))
      const toggleLine = (key) => {
        if (hiddenLines.includes(key)) {
          setHiddenLines(hiddenLines.filter((row) => row !== key))
          return
        }
        if (defaultVisible(allLines.find((line) => line.key === key) ?? { source: 'other' })
          && (allLines.filter((line) => defaultVisible(line)).length <= 1)) return
        setHiddenLines([...hiddenLines, key])
      }

      const peak = Array.isArray(equity?.points) && equity.points.length > 0
        ? Math.max(...equity.points.map(([, v]) => v).filter((v) => Number.isFinite(v)))
        : null
      const finalEquity = Array.isArray(equity?.points) && equity.points.length > 0
        ? equity.points[equity.points.length - 1][1]
        : null
      const underwater = peak !== null && finalEquity !== null && peak > 0 ? finalEquity / peak - 1 : null

      const keyMetrics = [
        [t('totalReturn'), bad ? '—' : fmtPct(perf?.total_return), bad ? '' : signClass(perf?.total_return), rawHint(perf?.total_return)],
        [t('annualized'), bad ? '—' : fmtPct(perf?.annualized), bad ? '' : signClass(perf?.annualized), rawHint(perf?.annualized)],
        [t('maxDrawdown'), bad ? '—' : fmtDrawdown(perf?.max_drawdown), 'adc-neg', rawHint(perf?.max_drawdown)],
        [t('sharpe'), bad ? '—' : fmtNum(perf?.sharpe, 2), '', rawHint(perf?.sharpe)],
        [t('trades'), bad ? '—' : fmtInt(stats?.trades), '', rawHint(stats?.trades)],
        [t('winRate'), bad ? '—' : fmtPctPlain(stats?.win_rate), '', rawHint(stats?.win_rate)],
      ]
      const subMetrics = [
        [t('equityFinal'), bad ? '—' : fmtMoney(stats?.equity_final)],
        ['权益峰值', peak === null ? '—' : fmtMoney(peak)],
        ['距峰值', underwater === null ? '—' : fmtPct(underwater)],
        [t('fees'), bad ? '—' : fmtMoney(stats?.total_fees)],
        [t('obs'), bad ? '—' : fmtInt(perf?.obs)],
        [t('rejects'), bad ? '—' : fmtInt(stats?.rejects)],
        ['最好一笔', tradeStats === null ? '—' : fmtMoney(tradeStats.best)],
        ['最差一笔', tradeStats === null ? '—' : fmtMoney(tradeStats.worst)],
        ['平均每笔', tradeStats === null ? '—' : fmtMoney(tradeStats.avg)],
        ['最长持仓', tradeStats === null || tradeStats.maxHold === null ? '—' : tradeStats.maxHold + ' 天'],
        ['平均持仓', tradeStats === null || tradeStats.avgHold === null ? '—' : tradeStats.avgHold.toFixed(1) + ' 天'],
        ['配对笔数', tradeStats === null ? '—' : fmtInt(tradeStats.paired)],
      ]

      const benchNames = benchLines.map((line) => line.name)
      const hasBtc = benchNames.some((name) => /btc/i.test(name))
      const btcNote = benchNames.length === 0
        ? '这个 run 没有 benchmark_curve.csv ⇒ 只有策略一条线'
        : (hasBtc ? '' : '此 run 的基准只有 ' + benchNames.join(' / ') + '，没有 BTC 序列 ⇒ BTC 同时段无法叠加（不造线）')

      const legend = h('div', { className: 'adc-legend', key: 'legend' }, allLines.map((line) => {
        const off = hiddenLines.includes(line.key) || !defaultVisible(line)
        return h('button', {
          key: line.key,
          type: 'button',
          className: 'adc-linemat',
          'data-off': off ? 'true' : 'false',
          'data-line': line.key,
          title: off ? '点一下显示这条线' : '点一下隐藏这条线',
          onClick: () => (off && !defaultVisible(line) ? setExtraLines((prev) => [...prev, { ...line }]) : toggleLine(line.key)),
        }, [
          h('span', { key: 's', className: 'adc-swatch', style: { background: line.color } }),
          h('span', { key: 'n' }, line.name),
          h('span', { key: 'x', style: { opacity: 0.7 } }, off ? '＋' : '✓'),
        ])
      }))

      const addBar = h('div', { className: 'adc-addline', key: 'addbar' }, [
        h('span', { key: 'l', className: 'adc-inline-note' }, '加线：'),
        h('select', {
          key: 'b',
          className: 'adc-input',
          style: { width: '170px' },
          value: '',
          onChange: (event) => {
            if (event.target.value !== '') addBenchmark(event.target.value)
          },
        }, [
          h('option', { key: '', value: '' }, '＋ 基准线…'),
          ...benchLines.map((line) => h('option', { key: line.key, value: line.key }, line.name)),
        ]),
        h('select', {
          key: 's',
          className: 'adc-input',
          style: { width: '210px' },
          value: pickStrategy,
          onChange: (event) => setPickStrategy(event.target.value),
        }, [
          h('option', { key: '', value: '' }, '＋ 其他策略…'),
          ...(Array.isArray(strategies) ? strategies : []).map((row) => h('option', {
            key: row.name,
            value: row.name,
          }, row.name)),
        ]),
        h('button', {
          key: 'go',
          type: 'button',
          className: 'adc-btn',
          disabled: pickStrategy === '' || addBusy !== null,
          onClick: () => { void addStrategyRun(pickStrategy) },
        }, addBusy === null ? '加该策略最新 run' : '加载 ' + addBusy + '…'),
        btcNote === '' ? null : h('span', { key: 'btc', className: 'adc-inline-note' }, btcNote),
        addError === null ? null : h('span', { key: 'err', className: 'adc-neg' }, '加线失败：' + addError),
      ])

      const png = (detail.artifacts ?? []).find((a) => a.name === 'performance.png')

      return h('div', { key: 'detail' }, [
        h('div', { className: 'adc-colhead', key: 'head' }, [
          h('span', { key: 'n' }, t('colDetail')),
          h('span', { className: 'adc-sha', key: 'r' }, run.run ?? ''),
        ]),
        h('div', { className: 'adc-rmeta', key: 'meta', style: { marginBottom: '8px' } }, [
          h('span', { key: 'w' }, t('when') + ' ' + fmtWhen(run.when)),
          h('span', { key: 'm' }, t('mode') + ' ' + (run.mode ?? '—')),
          h('span', { key: 'r' }, t('window') + ' ' + (run.start ?? '—') + '~' + (run.end ?? '—')),
          h('span', { key: 's' }, 'sha8 ' + (run.strategy_sha256 ? run.strategy_sha256.slice(0, 8) : '—')),
        ]),
        bad
          ? h('div', { className: 'adc-banner bad', key: 'bad', 'data-metrics-state': detail.metricsState }, [
            h('div', { key: 'a' }, '⚠ ' + t('metricsBad') + '（' + detail.metricsState + '）'),
            h('div', { className: 'adc-note', key: 'b' }, detail.metricsError ?? ''),
            h('div', { className: 'adc-note', key: 'c' }, t('metricsBadHint')),
          ])
          : null,
        h('div', { className: 'adc-key', key: 'key', 'data-metrics-state': detail.metricsState },
          keyMetrics.map(([label, value, cls, raw], i) => h('div', { className: 'adc-metric', key: i }, [
            h('div', { className: 'adc-mlabel', key: 'l' }, label),
            h('div', { className: 'adc-mval ' + (cls ?? ''), key: 'v', title: raw ? '原值 ' + raw : '' }, value),
          ]))),
        h('div', { className: 'adc-submetrics', key: 'sub' },
          subMetrics.map(([label, value], i) => h('div', { className: 'adc-metric', key: i }, [
            h('div', { className: 'adc-mlabel', key: 'l' }, label),
            h('div', { className: 'adc-mval adc-num', key: 'v' }, value),
          ]))),
        tradeError === null ? null : h('div', { className: 'adc-inline-note', key: 'tradeerr' },
          '成交级指标读不到 trades.json（' + tradeError + '）⇒ 最好/最差/持仓时长显示 —，没有拿别的口径凑数。'),
        h('div', { className: 'adc-chart', key: 'eq' }, [
          h('div', { className: 'adc-charthead', key: 'h' }, [
            h('span', { key: 't' }, t('equityCurve') + '（归一到 1）'),
            h('span', { className: 'adc-note', key: 'n' },
              t('pointsNote') + ' ' + (equity?.points?.length ?? 0) + ' / ' + t('csvRows') + ' ' + (equity?.rows ?? 0)
              + '（' + (equity?.sampled ? t('sampledNote') : t('notSampled')) + '）'),
          ]),
          legend,
          addBar,
          bad
            ? h('div', { className: 'adc-empty', key: 'e' }, t('metricsBad'))
            : h(InteractiveChart, {
              key: 'c',
              lines: visibleLines,
              dates,
              height: 340,
              ariaLabel: 'equity',
              emptyHint: '没有可画的权益曲线',
            }),
        ]),
        h('div', { className: 'adc-chart', key: 'dd' }, [
          h('div', { className: 'adc-charthead', key: 'h' }, [
            h('span', { key: 't' }, t('drawdownCurve')),
            h('span', { className: 'adc-note', key: 'n' }, 'max ' + fmtPct(dd?.max)),
          ]),
          bad
            ? h('div', { className: 'adc-empty', key: 'e' }, t('metricsBad'))
            : h('div', { key: 'body' }, [
              h(InteractiveChart, {
                key: 'c',
                lines: dd && Array.isArray(dd.points) && dd.points.length > 1
                  ? [{ name: t('drawdownCurve'), color: COLORS[4], values: dd.points.map(([, v]) => v) }]
                  : [],
                dates: dd && Array.isArray(dd.points) ? dd.points.map(([d]) => String(d).slice(0, 10)) : [],
                height: 170,
                percent: true,
                ariaLabel: 'drawdown',
                emptyHint: '没有回撤序列',
              }),
              h(DrawdownDetail, { key: 'd', episodes }),
            ]),
        ]),
        h('div', { className: 'adc-two', key: 'viz2' }, [
          h('div', { className: 'adc-chart', key: 'heat' }, [
            h('div', { className: 'adc-charthead', key: 'h' }, [
              h('span', { key: 't' }, '月度收益热力图'),
              h('span', { className: 'adc-note', key: 'n' }, months.length + ' 个月'),
            ]),
            h(MonthlyHeatmap, { key: 'm', months }),
          ]),
          h('div', { className: 'adc-chart', key: 'hist' }, [
            h('div', { className: 'adc-charthead', key: 'h' }, '单根收益分布'),
            h(ReturnHistogram, { key: 'h2', returns }),
          ]),
        ]),
        h('div', { className: 'adc-chart', key: 'roll' }, [
          h('div', { className: 'adc-charthead', key: 'h' }, '滚动指标（判断“一直有效”还是“最近失效”）'),
          h(RollingPanel, { key: 'r', returns, height: 300 }),
        ]),
        png !== null && png !== undefined && png.exists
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
     * 左侧栏面板图标：九宫格 + 上升折线（纯装饰，无障碍标签由侧栏提供）。
     * 老板 2026-12-03 决定：仪表台从会话顶部 tab 移到左侧栏，做成独立全页面（原生渲染）。
     */
    function PanelIcon(props) {
      const size = props && props.size ? props.size : 18
      return h('svg', {
        width: size,
        height: size,
        viewBox: '0 0 24 24',
        fill: 'none',
        stroke: 'currentColor',
        strokeWidth: 1.7,
        strokeLinecap: 'round',
        strokeLinejoin: 'round',
        'aria-hidden': true,
      },
      h('rect', { x: 3, y: 4, width: 7, height: 7, rx: 1.5 }),
      h('rect', { x: 14, y: 4, width: 7, height: 7, rx: 1.5 }),
      h('rect', { x: 3, y: 13, width: 7, height: 7, rx: 1.5 }),
      h('path', { d: 'M14 19l2.5-3 2 1.5L22 14' }))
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
      /* 家族树：折叠状态 + 精确分类覆盖表（Javes 产出 group_overrides.json ⇒ /api/groups） */
      const [collapsedFamilies, setCollapsedFamilies] = useState(() => new Set())
      const [overrides, setOverrides] = useState(null)
      const [groupSource, setGroupSource] = useState(null)
      /* 右栏 Run 表选中的 run（null = 该版本的最新 run） */
      const [runPick, setRunPick] = useState(null)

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
          apiGet('/strategies?limit=1000&sort=' + encodeURIComponent(sort) + '&q=' + encodeURIComponent(query))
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
            setRunPick(last === undefined ? null : (last.latest?.run ?? null))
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

      /* 精确分类覆盖表：拿不到就用自动聚类（不硬编码任何分组） */
      useEffect(() => {
        let alive = true
        apiGet('/groups')
          .then((data) => {
            if (!alive) return
            const map = data !== null && typeof data === 'object' && data.overrides !== undefined ? data.overrides : null
            setOverrides(map !== null && typeof map === 'object' ? map : {})
            setGroupSource(data?.source ?? (data?.found === false ? 'auto（无覆盖表）' : null))
          })
          .catch(() => {
            if (alive) {
              setOverrides({})
              setGroupSource('auto（覆盖表接口不可用）')
            }
          })
        return () => { alive = false }
      }, [tick])

      /* 切版本节点 ⇒ 右栏 Run 表跟着回到该版本的最新 run（否则会留在上一版本的 run 上） */
      useEffect(() => {
        if (pickedNode === null) {
          setRunPick(null)
          return
        }
        setRunPick(pickedNode.latest?.run ?? null)
      }, [pickedNode])

      useEffect(() => {
        if (selected === null || pickedNode === null) return undefined
        const run = runPick ?? pickedNode.latest?.run
        if (run === undefined || run === null) return undefined
        let alive = true
        setDetail(null)
        setDetailError(null)
        apiGet('/run?strategy=' + encodeURIComponent(selected) + '&run=' + encodeURIComponent(run))
          .then((data) => { if (alive) setDetail(data) })
          .catch((error) => { if (alive) setDetailError(String(error.message || error)) })
        return () => { alive = false }
      }, [selected, pickedNode, runPick])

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

      /* ---------------- 家族树（自动聚类 + 覆盖表）与虚拟滚动行 ---------------- */

      const strategyRows = useMemo(() => (list?.strategies ?? []), [list])
      const rowByName = useMemo(() => {
        const map = new Map()
        for (const row of strategyRows) map.set(row.name, row)
        return map
      }, [strategyRows])

      const familyGroups = useMemo(() => {
        if (strategyRows.length === 0) return []
        const groups = clusterFamilies(strategyRows.map((row) => row.name), overrides)
        const out = []
        for (const [key, members] of groups) {
          const single = key.startsWith('\u0000single\u0000')
          let runs = 0
          for (const name of members) runs += Number(rowByName.get(name)?.runs ?? 0)
          out.push({ key, label: single ? members[0] : key, members, runs, single })
        }
        out.sort((a, b) => {
          if (a.single !== b.single) return a.single ? 1 : -1
          return b.members.length - a.members.length || a.label.localeCompare(b.label)
        })
        return out
      }, [strategyRows, overrides, rowByName])

      /* 选中策略所在家族自动展开，别让选中项藏在折叠里 */
      useEffect(() => {
        if (selected === null || familyGroups.length === 0) return
        const hit = familyGroups.find((group) => !group.single && group.members.includes(selected))
        if (hit === undefined) return
        setCollapsedFamilies((prev) => {
          if (!prev.has(hit.key)) return prev
          const next = new Set(prev)
          next.delete(hit.key)
          return next
        })
      }, [selected, familyGroups])

      const toggleFamily = useCallback((groupKey) => {
        setCollapsedFamilies((prev) => {
          const next = new Set(prev)
          if (next.has(groupKey)) next.delete(groupKey)
          else next.add(groupKey)
          return next
        })
      }, [])

      const treeRows = useMemo(() => {
        const out = []
        const searching = query.trim() !== ''
        for (const group of familyGroups) {
          if (group.single) {
            const row = rowByName.get(group.members[0])
            if (row !== undefined) out.push({ key: 's:' + group.key, kind: 'strategy', row, selected })
            continue
          }
          const expanded = searching || !collapsedFamilies.has(group.key)
          out.push({
            key: 'f:' + group.key,
            kind: 'family',
            groupKey: group.key,
            label: group.label,
            count: group.members.length,
            runs: group.runs,
            expanded,
          })
          if (!expanded) continue
          for (const name of group.members) {
            const row = rowByName.get(name)
            if (row !== undefined) out.push({ key: 'x:' + group.key + ':' + name, kind: 'strategy', row, selected })
          }
        }
        return out
      }, [familyGroups, collapsedFamilies, rowByName, selected, query])

      const familyCount = familyGroups.filter((group) => !group.single).length

      const colList = h('div', { className: 'adc-col', key: 'c1', 'data-column': 'strategies' }, [
        h('div', { className: 'adc-colhead', key: 'h' }, [
          h('span', { key: 'a' }, t('colStrategy')),
          h('span', { className: 'adc-note', key: 'b' },
            list === null
              ? ''
              : familyCount + ' 家族 · ' + strategyRows.length + ' 策略'),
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
          : strategyRows.length === 0
            ? h('div', { className: 'adc-empty', key: 'e' }, t('noStrategy'))
            : h(VirtualList, {
              key: 'rows',
              rows: treeRows,
              rowHeight: 28,
              renderRow: (item) => h(TreeRow, {
                key: item.key,
                item,
                onToggle: toggleFamily,
                onSelect: setSelected,
                t,
              }),
            }),
        h('div', { className: 'adc-note', key: 'rule', style: { marginTop: '10px' } },
          t('statusRule') + (groupSource === null ? '' : '　·　分组来源：' + groupSource)),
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
                  ? h('div', { key: 'runs', style: { marginTop: '10px' } }, [
                    h('div', { className: 'adc-colhead', key: 'h' },
                      pickedNode.label + ' 的 run（' + pickedNode.runs.length + '）'),
                    h(RunTable, {
                      key: 'table',
                      runs: pickedNode.runs,
                      currentRun: detail?.run?.run ?? runPick,
                      onPick: (run) => setRunPick(run.run),
                      onCompare: (run) => toggleCompare({ label: 'run ' + fmtWhen(run.when), run: run.run }),
                      compare,
                      t,
                    }),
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
            : h(RunDetail, { key: 'd', detail, t, strategies: strategyRows }),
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
      /* 纯函数自检出口：只给离线对拍用（不参与运行时，DSH/独立服务都不会调它）。
         用它把「月度收益 / 回撤段 / 滚动指标 / 直方图 / 成交级指标 / 家族聚类」
         拿真实 run 的 equity_curve.csv 逐值核一遍。 */
      __test: {
        barReturns,
        monthlyReturns,
        drawdownEpisodes,
        rollingStats,
        histogram,
        tradeStatsFrom,
        clusterFamilies,
        coreName,
      },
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

        /* 左侧栏「面板列表」一行：点击 ⇒ ctx.layout.selectPanel(PANEL_ID)（照 dsh_data_daily 样板） */
        ctx.slots.inject('sidebar.panellist', () => ctx.slots.register({
          name: 'sidebar.panellist',
          id: PANEL_ID,
          order: 16,
          locale: NS,
          label: () => t('panel.label'),
        }, PanelIcon))

        /* 主区整页：entryKey 与面板 id 相同，选中时渲染（原生渲染，不是 iframe） */
        ctx.slots.inject('main', () => ctx.slots.register({
          name: 'main',
          key: PANEL_ID,
          locale: NS,
        }, ConsoleView))
      },
    }
  },
})
