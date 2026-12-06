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
/* 每条线挂哪根轴（左/右）：小胶囊按钮，点一下切换 */
.adc-axisbtn{border:1px solid var(--dsw-alias-border-l2,rgba(127,127,127,.35));background:transparent;
  color:var(--dsw-alias-label-secondary,#6b7280);border-radius:9px;font-size:10px;line-height:15px;
  padding:0 5px;cursor:pointer;margin-left:2px}
.adc-axisbtn[data-axis="right"]{color:#7c3aed;border-color:rgba(139,92,246,.55);background:rgba(139,92,246,.12)}
.adc-axisbtn:hover{filter:brightness(1.15)}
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
  font-variant-numeric:tabular-nums;margin:2px 0 4px;white-space:normal;overflow-wrap:anywhere}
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
.adc-vdate{max-width:86px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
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
/* 家族置顶按钮 + 家族行 */
.adc-pin{border:0;background:transparent;cursor:pointer;font-size:11px;line-height:1;padding:1px 4px;
  border-radius:4px;color:var(--dsw-alias-label-caption,#9aa7b4);flex:0 0 auto}
.adc-pin:hover{background:var(--dsw-alias-interactive-bg-hover,rgba(127,127,127,.16));
  color:var(--dsw-alias-label-primary,#e6edf3)}
.adc-pin[aria-pressed="true"]{color:#d29922}
.adc-vrow[data-pinned="true"]{box-shadow:inset 2px 0 0 #d29922}
/* 图例：眼睛（隐藏）/ ×（删除）；删除可撤回 */
.adc-eyebtn,.adc-delbtn{border:0;background:transparent;cursor:pointer;font-size:11px;line-height:1;
  padding:1px 3px;border-radius:4px;color:inherit;opacity:.9}
.adc-eyebtn:hover,.adc-delbtn:hover{background:var(--dsw-alias-interactive-bg-hover,rgba(127,127,127,.2))}
.adc-delbtn{color:#ff7b72;font-size:13px;font-weight:700;opacity:.55}
.adc-delbtn:hover{opacity:1}
.adc-undo{display:inline-flex;align-items:center;gap:6px;font-size:11px;padding:1px 6px;border-radius:999px;
  border:1px dashed rgba(127,127,127,.5);color:var(--dsw-alias-label-secondary,#c9d1d9)}
/* 右栏 Run 列表：两列（时间 / 收益）+ 悬停浮窗；不再横向滚动 */
.adc-runtable-2{table-layout:auto;width:100%}
.adc-runtable-2 th:first-child,.adc-runtable-2 td:first-child{width:56%}
.adc-runtable-2 th:nth-child(3),.adc-runtable-2 td:nth-child(3){width:56px;text-align:center}
.adc-hovercard{background:var(--dsw-alias-bg-layer-1,#161b22);
  border:1px solid var(--dsw-alias-border-l2,rgba(127,127,127,.45));border-radius:8px;
  box-shadow:0 8px 24px rgba(0,0,0,.45);padding:8px 10px;min-width:230px;max-width:300px;
  pointer-events:none;font-size:11.5px}
.adc-hoverrun{font-family:ui-monospace,Consolas,monospace;font-size:11px;font-weight:600;
  margin-bottom:4px;word-break:break-all;color:var(--dsw-alias-label-primary,#e6edf3)}
.adc-hovercard .adc-kv{grid-template-columns:auto 1fr;gap:1px 10px;color:var(--dsw-alias-label-secondary,#c9d1d9)}
.adc-hovercard .adc-kv b{color:var(--dsw-alias-label-primary,#e6edf3)}
/* ── 实盘卡片制（老板 2026-12-04：一个策略一张卡）── */
.adc-liverule{margin:8px 14px 0}
.adc-cards-wrap{margin:0 14px 10px}
.adc-cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(340px,1fr));gap:10px}
.adc-mcard{border:1px solid var(--dsw-alias-border-l2,rgba(127,127,127,.22));border-radius:10px;
  background:var(--dsw-alias-bg-layer-1,rgba(127,127,127,.04));padding:10px 12px;
  display:flex;flex-direction:column;gap:6px}
.adc-mcard.is-running{border-color:rgba(63,185,80,.42);box-shadow:inset 0 0 0 1px rgba(63,185,80,.12)}
.adc-mcardhead{display:flex;align-items:center;gap:6px;min-width:0}
.adc-mcardname{font-weight:600;font-size:12.5px;font-family:ui-monospace,Consolas,monospace;
  overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:190px}
.adc-dot{width:8px;height:8px;border-radius:50%;background:#6b7280;flex:0 0 auto}
.adc-dot[data-run-dot="on"]{background:#3fb950;box-shadow:0 0 0 3px rgba(63,185,80,.18)}
.adc-modechip{font-size:10.5px;line-height:16px;padding:0 6px;border-radius:999px;white-space:nowrap;
  border:1px solid rgba(127,127,127,.45);color:var(--dsw-alias-label-secondary,#c9d1d9)}
.adc-modechip[data-monitor-mode-chip="virtual"]{border-color:rgba(139,92,246,.55);color:#a78bfa}
.adc-mcardmeta{font-size:11px;color:var(--dsw-alias-label-caption,#9aa7b4)}
.adc-mcardnums{display:grid;grid-template-columns:repeat(auto-fit,minmax(72px,1fr));gap:4px 10px}
.adc-mcardnum{display:flex;flex-direction:column;gap:1px;min-width:0}
.adc-mcardnum .adc-mlabel{font-size:10.5px}
.adc-mcardnum b{font-size:14px;font-variant-numeric:tabular-nums;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.adc-mcardspark{display:flex;align-items:center;min-height:26px}
.adc-spark{width:100px;height:26px;flex:0 0 auto}
.adc-mcardfoot{display:flex;align-items:center;gap:6px;flex-wrap:wrap;
  border-top:1px solid var(--dsw-alias-border-l2,rgba(127,127,127,.14));padding-top:6px}
.adc-basisbtn{font-size:11px;padding:0 6px}
.adc-basisbox{margin-top:4px;padding:6px 8px;border-radius:8px;font-size:11px;line-height:1.6;
  background:var(--dsw-alias-bg-layer-2,rgba(127,127,127,.10));color:var(--dsw-alias-label-secondary,#c9d1d9)}
.adc-danger{border-color:rgba(255,123,114,.6);color:#ff7b72}
.adc-mcard .adc-spacer{flex:1 1 auto}
/* 新建实例：默认收成**一条工具条**（老板 2026-12-04：面板把「监测实例 N/M」标题压住了）。
   收起 = 只有「＋ 新建监测实例」按钮 + 将创建摘要；展开才出四个下拉与两个按钮，且**走正常文档流**
   （把列表往下推），不用绝对定位/浮层盖住列表。 */
.adc-newbar{margin:0 14px 14px;padding:0;border:0;background:transparent}
.adc-newbar[data-monitor-new-expanded="true"]{border:1px solid var(--dsw-alias-border-l2,rgba(127,127,127,.30));
  border-radius:10px;padding:8px 12px 10px;background:var(--dsw-alias-bg-layer-1,rgba(127,127,127,.04))}
.adc-newbar .adc-livecathead{margin-bottom:0;gap:8px;align-items:center}
.adc-newbar[data-monitor-new-expanded="true"] .adc-livecathead{margin-bottom:6px}
.adc-newbar-summary{font-variant-numeric:tabular-nums}
.adc-newbar-body{display:flex;flex-direction:column;gap:6px;margin-top:6px}
.adc-newbar-body .adc-tools{margin-bottom:0;align-items:center;flex-wrap:wrap;gap:6px}
.adc-newbar-body .adc-tools .adc-input{height:30px;flex:0 1 auto}
/* 参数区：折叠时一行摘要，展开才出键值输入 */
.adc-parambox{border-top:1px dashed var(--dsw-alias-border-l2,rgba(127,127,127,.28));padding-top:6px}
.adc-paramhead{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.adc-paramhead .adc-note{font-variant-numeric:tabular-nums}
.adc-paramrows{display:flex;flex-direction:column;gap:4px;margin-top:6px}
.adc-paramrow{display:grid;grid-template-columns:150px minmax(0,1fr);gap:8px;align-items:center}
.adc-paramkey{font-family:ui-monospace,Consolas,monospace;font-size:11.5px;color:var(--dsw-alias-label-secondary,#6b7280)}
.adc-paramrow .adc-input{height:26px;font-size:11.5px}
.adc-paramline{font-variant-numeric:tabular-nums}
/* 列表标题：与上面的工具条**明确分开**（分隔线 + 加粗），不再像是面板的一部分 */
.adc-cards-wrap > .adc-colhead{margin:0 0 8px;padding-top:8px;font-size:13px;font-weight:600;
  border-top:1px solid var(--dsw-alias-border-l2,rgba(127,127,127,.18))}
.adc-chip.slow{color:#b45309;background:rgba(234,179,8,.18);border-color:rgba(234,179,8,.45);font-weight:600}
.adc-chip.lag{color:#8a6d1f;background:rgba(234,179,8,.10);border-color:rgba(234,179,8,.28)}

/* ---- 交易复盘：成交明细表（虚拟滚动）+ 单笔 K 线弹窗（老板 2026-12-04）---- */
.adc-tradetable{--adc-trade-cols:140px 104px 58px 96px 88px 100px 76px 92px 84px;min-width:836px}
.adc-tradetoolbar{display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin:4px 0 8px}
.adc-tradetoolbar .adc-input{width:auto;min-width:86px;height:28px;padding:2px 6px;font-size:11.5px}
.adc-tradewrap{overflow-x:auto;max-width:100%}
.adc-tradehead,.adc-traderow{display:grid;grid-template-columns:var(--adc-trade-cols);align-items:center;
  font-variant-numeric:tabular-nums}
.adc-tradehead{font-size:11px;color:var(--dsw-alias-label-caption,#8b949e);
  border-bottom:1px solid var(--dsw-alias-border-l2,rgba(127,127,127,.22));padding:0 2px 4px}
.adc-tradehead > button{border:0;background:transparent;color:inherit;font:inherit;text-align:left;
  padding:0 4px;cursor:pointer;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.adc-tradehead > button[data-dir]{color:var(--dsw-alias-brand-primary,#3b82f6);font-weight:600}
.adc-tradescroll{overflow-y:auto;overflow-x:hidden;position:relative}
.adc-traderow{position:absolute;left:0;right:0;font-size:11.5px;cursor:pointer;
  border-bottom:1px solid var(--dsw-alias-border-l2,rgba(127,127,127,.10));padding:0 2px}
.adc-traderow:hover{background:var(--dsw-alias-interactive-bg-hover,rgba(127,127,127,.12))}
.adc-traderow[data-sel="true"]{background:rgba(59,130,246,.16);box-shadow:inset 2px 0 0 #3b82f6}
.adc-traderow > span{padding:0 4px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.adc-traderow > span.num{text-align:right}
.adc-tradesym{font-family:ui-monospace,Consolas,monospace;font-size:11px}
.adc-tradebadge{display:inline-block;border-radius:4px;padding:0 5px;font-size:10.5px;line-height:16px;
  border:1px solid transparent;white-space:nowrap}
.adc-tradebadge.long{color:#0a7f43;background:rgba(16,185,129,.16);border-color:rgba(16,185,129,.38)}
.adc-tradebadge.short{color:#b45309;background:rgba(249,115,22,.16);border-color:rgba(249,115,22,.38)}
.adc-tradebadge.closing{opacity:.8;border-style:dashed}
/* 弹窗（position:fixed —— 与右栏悬停浮窗同一姿势，不受容器 overflow 裁切）。
   配色不靠主题变量猜：用 body[data-ds-dark-theme] 两个明确分支，
   避免浅色主题下「浅字 + 透明白底」看不清（2026-12-04 实测踩过）。 */
.adc-mask{position:fixed;inset:0;z-index:9999;background:rgba(0,0,0,.56);display:flex;
  align-items:center;justify-content:center;padding:16px}
.adc-modal{width:min(1180px,96vw);max-height:92vh;overflow:auto;border-radius:12px;padding:12px 14px 14px;
  border:1px solid rgba(127,127,127,.45);background:#fff;color:#1f2328;
  box-shadow:0 18px 60px rgba(0,0,0,.45)}
body[data-ds-dark-theme] .adc-modal{background:#161b22;color:#e6edf3;border-color:rgba(127,127,127,.42)}
.adc-modalhead{display:flex;align-items:flex-start;gap:10px;flex-wrap:wrap}
.adc-modaltitle{font-size:14px;font-weight:700}
.adc-modalnav{display:flex;gap:6px;margin-left:auto;align-items:center}
.adc-modaldetail{display:flex;gap:14px;flex-wrap:wrap;font-size:11.5px;margin-top:4px;
  color:var(--dsw-alias-label-secondary,#8b949e);font-variant-numeric:tabular-nums}
.adc-modaltools{display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin:8px 0 6px}
.adc-candlewrap{position:relative;width:100%;border-radius:8px;overflow:hidden;
  border:1px solid var(--dsw-alias-border-l2,rgba(127,127,127,.22));
  background:var(--dsw-alias-bg-layer-1,rgba(127,127,127,.05))}
.adc-candlewrap canvas{display:block}
.adc-candlelegend{display:flex;gap:12px;flex-wrap:wrap;align-items:center;font-size:11px;margin-top:6px;
  color:var(--dsw-alias-label-secondary,#6b7280)}
.adc-candletip{position:absolute;pointer-events:none;z-index:3;padding:4px 7px;border-radius:6px;
  font-size:11px;line-height:1.5;white-space:pre;font-variant-numeric:tabular-nums;
  background:rgba(13,17,23,.95);color:#e6edf3;border:1px solid rgba(127,127,127,.45)}
.adc-candlecross{position:absolute;top:0;bottom:0;width:1px;pointer-events:none;z-index:2;
  background:rgba(139,148,158,.6)}
.adc-modaljson{margin-top:8px;font-size:11.5px}
.adc-modaljson summary{cursor:pointer;color:var(--dsw-alias-label-secondary,#6b7280)}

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

    /* ============================================ 交易复盘：明细表 + 单笔 K 线 ============================================
       老板 2026-12-04：不只是「什么时候买了什么」，而是点一行就能看到**那根 K 线长什么样**、
       开仓/平仓标在哪、持仓区间多久。

       数据：`<run>\trades.json` 走 `/api/raw`（只读）；K 线走 `/api/kline`（宿主 spawn md_tools）。
       ⚠️ 语义陷阱（做错整张图就废）：`side` 是**成交方向**、不是持仓方向 ——
          open+buy=开多、open+sell=开空、close+sell=平多、close+buy=平空。
          按「sell=卖」画，空头会被画成低位卖出的多头，因果全反。 */

    /** "YYYY-MM-DD HH:MM:SS"（加密域 UTC naive）→ epoch ms；**不经过本地时区**。 */
    const parseNaiveMs = (text) => {
      const m = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})(?::(\d{2}))?/.exec(String(text ?? ''))
      if (m === null) return null
      const ms = Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]),
        Number(m[4]), Number(m[5]), Number(m[6] ?? '0'))
      return Number.isFinite(ms) ? ms : null
    }
    const pad2 = (n) => String(n).padStart(2, '0')
    const utcDay = (ms) => {
      const d = new Date(ms)
      return d.getUTCFullYear() + '-' + pad2(d.getUTCMonth() + 1) + '-' + pad2(d.getUTCDate())
    }
    const utcStamp = (ms) => {
      const d = new Date(ms)
      return utcDay(ms) + ' ' + pad2(d.getUTCHours()) + ':' + pad2(d.getUTCMinutes())
    }
    const TRADE_FREQ_MS = {
      '1m': 60000, '5m': 300000, '15m': 900000, '30m': 1800000,
      '1h': 3600000, '4h': 14400000, '1d': 86400000,
    }
    const TRADE_FREQS = ['1d', '4h', '1h']
    const TRADE_PAD_OPTIONS = [30, 60, 120]

    const fmtTick = (v) => {
      const n = Number(v)
      if (!Number.isFinite(n)) return '—'
      const abs = Math.abs(n)
      if (abs >= 1000) return n.toFixed(1)
      if (abs >= 1) return n.toFixed(3)
      return Number(n.toPrecision(4)).toString()
    }
    const fmtTradePx = (v) => {
      if (v === null || v === undefined) return '—'
      const n = Number(v)
      if (!Number.isFinite(n)) return '—'
      return Math.abs(n) >= 100 ? n.toFixed(2) : n.toFixed(6)
    }
    const fmtTradeQty = (v) => (v === null || v === undefined
      ? '—'
      : Number(v).toLocaleString('zh-CN', { maximumFractionDigits: 4 }))
    const fmtHold = (ms) => {
      if (ms === null || ms === undefined) return '—'
      const days = ms / 86400000
      if (days >= 1) return days.toFixed(days >= 10 ? 0 : 1) + ' 天'
      const hours = ms / 3600000
      if (hours >= 1) return hours.toFixed(0) + ' 小时'
      return Math.max(1, Math.round(ms / 60000)) + ' 分钟'
    }
    /** run.json 的 `bars`（bars.crypto.4h.parquet）→ 默认周期；读不到再从策略名兜底。 */
    const freqFromBars = (barsName, strategyName) => {
      const fromBars = /\.(1m|5m|15m|30m|1h|4h|1d)\./.exec(String(barsName ?? ''))
      if (fromBars !== null) return fromBars[1]
      const fromName = /_(1m|5m|15m|30m|1h|4h|1d)(?:_|$)/.exec(String(strategyName ?? ''))
      if (fromName !== null) return fromName[1]
      return '4h'
    }

    /**
     * trades.json → 逐笔（含方向语义）+ 开平配对。
     * 配对用**同标的 FIFO**（同一标的同一时刻只可能有一个持仓）；配不上的平仓单独保留（不硬配）。
     */
    function buildTradeBook(rows) {
      const input = Array.isArray(rows) ? rows : []
      const seq = []
      let skipped = 0
      for (const raw of input) {
        const symbol = String(raw?.symbol ?? raw?.ts_code ?? raw?.code ?? '').trim().toUpperCase()
        const action = String(raw?.action ?? '').trim().toLowerCase()
        const side = String(raw?.side ?? '').trim().toLowerCase()
        const time = String(raw?.time ?? '').trim()
        const ms = parseNaiveMs(time)
        if (symbol === '' || ms === null) {
          skipped += 1
          continue
        }
        let kind = null
        let dir = null
        if (action === 'open' && side === 'buy') {
          kind = 'open'
          dir = 'long'
        } else if (action === 'open' && side === 'sell') {
          kind = 'open'
          dir = 'short'
        } else if (action === 'close' && side === 'sell') {
          kind = 'close'
          dir = 'long'
        } else if (action === 'close' && side === 'buy') {
          kind = 'close'
          dir = 'short'
        } else {
          skipped += 1
          continue
        }
        const price = Number(raw?.price)
        const size = Number(raw?.size)
        const fee = Number(raw?.fee)
        const pnlRaw = raw?.pnl
        const pnl = pnlRaw === null || pnlRaw === undefined || pnlRaw === '' ? null : Number(pnlRaw)
        seq.push({
          symbol,
          action,
          side,
          kind,
          dir,
          time,
          ms,
          decisionTime: raw?.decision_time ?? null,
          price: Number.isFinite(price) ? price : null,
          size: Number.isFinite(size) ? size : null,
          notional: Number.isFinite(price) && Number.isFinite(size) ? Math.abs(price * size) : null,
          fee: Number.isFinite(fee) ? fee : null,
          pnl: Number.isFinite(pnl) ? pnl : null,
          note: raw?.note ?? '',
          label: (kind === 'open' ? '开' : '平') + (dir === 'long' ? '多' : '空'),
          raw,
          trip: null,
        })
      }
      seq.sort((a, b) => a.ms - b.ms)
      seq.forEach((row, index) => { row.seq = index })

      const openQueues = new Map()
      const trips = []
      for (const row of seq) {
        if (row.kind === 'open') {
          const queue = openQueues.get(row.symbol) ?? []
          queue.push(row)
          openQueues.set(row.symbol, queue)
          continue
        }
        const queue = openQueues.get(row.symbol) ?? []
        const at = queue.findIndex((cand) => cand.dir === row.dir)
        if (at < 0) continue
        const openRow = queue.splice(at, 1)[0]
        const sign = row.dir === 'long' ? 1 : -1
        const priceRet = openRow.price !== null && openRow.price > 0 && row.price !== null
          ? (sign * (row.price - openRow.price)) / openRow.price
          : null
        const trip = {
          id: 'T' + trips.length,
          symbol: row.symbol,
          dir: row.dir,
          openRow,
          closeRow: row,
          openMs: openRow.ms,
          closeMs: row.ms,
          holdMs: row.ms - openRow.ms,
          openPx: openRow.price,
          closePx: row.price,
          size: row.size ?? openRow.size,
          fee: (openRow.fee ?? 0) + (row.fee ?? 0),
          pnl: row.pnl,
          priceRet,
        }
        openRow.trip = trip
        row.trip = trip
        trips.push(trip)
      }
      return { rows: seq, trips, skipped, openQueues }
    }

    const TRADE_COLS = [
      ['time', '时间', 'left'],
      ['symbol', '标的', 'left'],
      ['label', '动作', 'left'],
      ['price', '价格', 'right'],
      ['size', '数量', 'right'],
      ['notional', '名义额', 'right'],
      ['fee', '手续费', 'right'],
      ['pnl', '盈亏', 'right'],
      ['hold', '持仓时长', 'right'],
    ]
    const TRADE_ROW_H = 26
    const TRADE_VIEW_H = 336

    /** 成交明细表：筛选 + 排序 + 虚拟滚动（2,500+ 行只渲染可视区）。 */
    function TradePanel({ book, error, defaultFreq }) {
      const [symbol, setSymbol] = useState('')
      const [label, setLabel] = useState('')
      const [pnlFilter, setPnlFilter] = useState('')
      const [from, setFrom] = useState('')
      const [to, setTo] = useState('')
      const [sort, setSort] = useState({ key: 'time', dir: -1 })
      const [scrollTop, setScrollTop] = useState(0)
      const [openIndex, setOpenIndex] = useState(-1)
      const rows = book === null || book === undefined ? [] : book.rows

      const symbols = useMemo(() => {
        const set = new Set()
        for (const row of rows) set.add(row.symbol)
        return Array.from(set).sort()
      }, [rows])

      const list = useMemo(() => {
        let out = rows
        if (symbol !== '') out = out.filter((row) => row.symbol === symbol)
        if (label !== '') out = out.filter((row) => row.label === label)
        if (pnlFilter === 'win') out = out.filter((row) => row.pnl !== null && row.pnl > 0)
        else if (pnlFilter === 'loss') out = out.filter((row) => row.pnl !== null && row.pnl < 0)
        if (from !== '') out = out.filter((row) => String(row.time).slice(0, 10) >= from)
        if (to !== '') out = out.filter((row) => String(row.time).slice(0, 10) <= to)
        const dir = sort.dir
        const keyOf = (row) => {
          if (sort.key === 'time') return row.ms
          if (sort.key === 'symbol') return row.symbol
          if (sort.key === 'label') return row.label
          if (sort.key === 'hold') return row.trip === null || row.trip === undefined ? -1 : row.trip.holdMs
          const v = row[sort.key]
          return v === null || v === undefined ? -Infinity : v
        }
        return out.slice().sort((a, b) => {
          const av = keyOf(a)
          const bv = keyOf(b)
          if (typeof av === 'string' || typeof bv === 'string') {
            return dir * String(av).localeCompare(String(bv), 'zh-CN')
          }
          if (av === bv) return 0
          return dir * (av < bv ? -1 : 1)
        })
      }, [rows, symbol, label, pnlFilter, from, to, sort])

      const total = list.length
      const first = Math.max(0, Math.floor(scrollTop / TRADE_ROW_H) - 4)
      const visibleCount = Math.ceil(TRADE_VIEW_H / TRADE_ROW_H) + 8
      const slice = list.slice(first, first + visibleCount)
      const current = openIndex >= 0 && openIndex < total ? list[openIndex] : null

      const toggleSort = (key) => {
        setSort((prev) => (prev.key === key
          ? { key, dir: -prev.dir }
          : { key, dir: key === 'time' ? -1 : 1 }))
      }

      const cellOf = (row, key) => {
        if (key === 'time') return String(row.time).slice(0, 16)
        if (key === 'symbol') {
          return h('span', { className: 'adc-tradesym', key: 's' }, row.symbol)
        }
        if (key === 'label') {
          const cls = 'adc-tradebadge ' + (row.dir === 'long' ? 'long' : 'short')
            + (row.kind === 'close' ? ' closing' : '')
          return h('span', { className: cls, key: 'b', 'data-trade-label': row.label }, row.label)
        }
        if (key === 'price') return fmtTradePx(row.price)
        if (key === 'size') return fmtTradeQty(row.size)
        if (key === 'notional') return fmtMoney(row.notional)
        if (key === 'fee') return fmtMoney(row.fee)
        if (key === 'pnl') return row.pnl === null ? '—' : (row.pnl >= 0 ? '+' : '') + fmtMoney(row.pnl)
        if (key === 'hold') return row.trip === null || row.trip === undefined ? '—' : fmtHold(row.trip.holdMs)
        return ''
      }

      const filters = h('div', { className: 'adc-tradetoolbar', key: 'filters' }, [
        h('select', {
          key: 'sym',
          className: 'adc-input',
          value: symbol,
          'data-role': 'trade-filter-symbol',
          onChange: (event) => { setSymbol(event.target.value); setOpenIndex(-1) },
        }, [
          h('option', { key: '', value: '' }, '全部标的'),
          ...symbols.map((name) => h('option', { key: name, value: name }, name)),
        ]),
        h('select', {
          key: 'act',
          className: 'adc-input',
          value: label,
          'data-role': 'trade-filter-label',
          onChange: (event) => { setLabel(event.target.value); setOpenIndex(-1) },
        }, [
          h('option', { key: '', value: '' }, '全部动作'),
          ...['开多', '开空', '平多', '平空'].map((name) => h('option', { key: name, value: name }, name)),
        ]),
        h('select', {
          key: 'pnl',
          className: 'adc-input',
          value: pnlFilter,
          'data-role': 'trade-filter-pnl',
          onChange: (event) => { setPnlFilter(event.target.value); setOpenIndex(-1) },
        }, [
          h('option', { key: '', value: '' }, '盈亏：全部'),
          h('option', { key: 'win', value: 'win' }, '只看盈利'),
          h('option', { key: 'loss', value: 'loss' }, '只看亏损'),
        ]),
        h('input', {
          key: 'from',
          type: 'date',
          className: 'adc-input',
          value: from,
          'data-role': 'trade-filter-from',
          onChange: (event) => { setFrom(event.target.value); setOpenIndex(-1) },
        }),
        h('span', { key: 'dash', className: 'adc-inline-note' }, '~'),
        h('input', {
          key: 'to',
          type: 'date',
          className: 'adc-input',
          value: to,
          'data-role': 'trade-filter-to',
          onChange: (event) => { setTo(event.target.value); setOpenIndex(-1) },
        }),
        h('button', {
          key: 'clear',
          type: 'button',
          className: 'adc-btn',
          onClick: () => {
            setSymbol('')
            setLabel('')
            setPnlFilter('')
            setFrom('')
            setTo('')
            setOpenIndex(-1)
          },
        }, '清除筛选'),
        h('span', { key: 'count', className: 'adc-inline-note', 'data-role': 'trade-count' },
          '显示 ' + fmtInt(total) + ' / 全部 ' + fmtInt(rows.length)
          + (book !== null && book !== undefined && book.trips.length > 0
            ? '　配对 ' + fmtInt(book.trips.length) + ' 个持仓'
            : '')),
      ])

      const header = h('div', { className: 'adc-tradehead', key: 'head' },
        TRADE_COLS.map(([key, title, align]) => h('button', {
          key,
          type: 'button',
          'data-sort': key,
          'data-dir': sort.key === key ? (sort.dir > 0 ? 'asc' : 'desc') : undefined,
          style: align === 'right' ? { textAlign: 'right' } : undefined,
          onClick: () => toggleSort(key),
        }, title + (sort.key === key ? (sort.dir > 0 ? ' ↑' : ' ↓') : ''))))

      const body = total === 0
        ? h('div', { className: 'adc-empty', key: 'empty', style: { padding: '18px 4px', fontSize: '12px' } },
          rows.length === 0 ? '（这个 run 没有 trades.json 明细）' : '筛选后没有成交（清一下筛选试试）')
        : h('div', {
          key: 'scroll',
          className: 'adc-tradescroll',
          style: { height: TRADE_VIEW_H + 'px' },
          'data-role': 'trade-scroll',
          onScroll: (event) => setScrollTop(event.currentTarget.scrollTop),
        }, [
          h('div', { key: 'inner', style: { height: (total * TRADE_ROW_H) + 'px', position: 'relative' } },
            slice.map((row, offset) => {
              const index = first + offset
              return h('div', {
                key: row.seq,
                className: 'adc-traderow',
                'data-trade-row': String(row.seq),
                'data-trade-sym': row.symbol,
                'data-trade-label': row.label,
                'data-sel': current !== null && current.seq === row.seq ? 'true' : undefined,
                style: { top: (index * TRADE_ROW_H) + 'px', height: TRADE_ROW_H + 'px' },
                onClick: () => setOpenIndex(index),
              }, TRADE_COLS.map(([key, , align]) => h('span', {
                key,
                className: align === 'right' ? 'num' : (key === 'pnl' ? signClass(row.pnl) : undefined),
              }, cellOf(row, key))))
            })),
        ])

      return h('div', { className: 'adc-chart', key: 'trades', 'data-role': 'trade-panel' }, [
        h('div', { className: 'adc-charthead', key: 'h' }, [
          h('span', { key: 't' }, '成交明细（点一行看它在 K 线上的位置）'),
          h('span', { className: 'adc-note', key: 'n' },
            error === null ? '来源 trades.json · 只读' : '读取失败：' + error),
        ]),
        filters,
        h('div', { className: 'adc-tradewrap', key: 'wrap' }, h('div', { className: 'adc-tradetable' }, [header, body])),
        current === null ? null : h(TradeKlineModal, {
          key: 'modal',
          row: current,
          index: openIndex,
          total,
          defaultFreq,
          onStep: (delta) => setOpenIndex((prev) => Math.max(0, Math.min(total - 1, prev + delta))),
          onClose: () => setOpenIndex(-1),
        }),
      ])
    }

    /**
     * 蜡烛图（Canvas 手绘）。
     * 为什么不用 uPlot：uPlot 不原生支持蜡烛，而标注（三角/方块/持仓区间）本来就是自定义绘制 ——
     * 自绘更可控，也不会破坏已有的十字光标逻辑。
     */
    function CandleCanvas({ bars, freq, markers, height }) {
      const hostRef = useRef(null)
      const geoRef = useRef(null)
      const [tip, setTip] = useState(null)
      const geomKey = bars.length === 0 ? '0' : bars[0].t + '|' + bars[bars.length - 1].t + '|' + bars.length

      useEffect(() => {
        const host = hostRef.current
        if (host === null) return undefined
        const canvas = host.querySelector('canvas')
        if (canvas === null) return undefined

        const draw = () => {
          const dpr = window.devicePixelRatio || 1
          const width = Math.max(320, Math.round(host.clientWidth || 960))
          canvas.width = Math.round(width * dpr)
          canvas.height = Math.round(height * dpr)
          canvas.style.width = width + 'px'
          canvas.style.height = height + 'px'
          const ctx = canvas.getContext('2d')
          if (ctx === null) return
          ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
          ctx.clearRect(0, 0, width, height)

          const padL = 6
          const padR = 64
          const padT = 10
          const padB = 24
          const plotW = Math.max(60, width - padL - padR)
          const plotH = Math.max(60, height - padT - padB)
          const n = bars.length
          if (n === 0) return
          const stepMs = TRADE_FREQ_MS[freq] ?? 14400000
          const firstMs = parseNaiveMs(bars[0].t) ?? 0

          let min = Infinity
          let max = -Infinity
          for (const bar of bars) {
            if (Number.isFinite(bar.l) && bar.l < min) min = bar.l
            if (Number.isFinite(bar.h) && bar.h > max) max = bar.h
          }
          for (const mark of markers) {
            if (Number.isFinite(mark.price)) {
              if (mark.price < min) min = mark.price
              if (mark.price > max) max = mark.price
            }
          }
          if (!Number.isFinite(min) || !Number.isFinite(max)) return
          if (max <= min) {
            min -= 1
            max += 1
          }
          const span = max - min
          min -= span * 0.07
          max += span * 0.07
          const yAt = (price) => padT + ((max - price) / (max - min)) * plotH
          const barW = plotW / n
          const xAt = (i) => padL + (i + 0.5) * barW
          const bodyW = Math.max(1, Math.min(barW * 0.62, 12))

          /* 持仓区间：开→平整段打浅色底 + 两侧虚线 */
          const trip = markers.length === 2 && markers[0].kind === 'open' && markers[1].kind === 'close'
            ? { openMs: markers[0].ms, closeMs: markers[1].ms }
            : null
          if (trip !== null) {
            const i0 = Math.max(0, Math.min(n - 1, Math.floor((trip.openMs - firstMs) / stepMs)))
            const i1 = Math.max(0, Math.min(n - 1, Math.ceil((trip.closeMs - firstMs) / stepMs)))
            const x0 = padL + i0 * barW
            const x1 = padL + (i1 + 1) * barW
            ctx.fillStyle = 'rgba(59,130,246,.13)'
            ctx.fillRect(x0, padT, Math.max(2, x1 - x0), plotH)
            ctx.strokeStyle = 'rgba(59,130,246,.6)'
            ctx.setLineDash([3, 3])
            ctx.beginPath()
            ctx.moveTo(x0, padT)
            ctx.lineTo(x0, padT + plotH)
            ctx.moveTo(x1, padT)
            ctx.lineTo(x1, padT + plotH)
            ctx.stroke()
            ctx.setLineDash([])
          }

          /* 网格 + 价格刻度 */
          ctx.strokeStyle = GRID_STROKE
          ctx.fillStyle = AXIS_STROKE
          ctx.font = '10px ui-monospace, Consolas, monospace'
          ctx.textAlign = 'right'
          ctx.textBaseline = 'middle'
          for (let k = 0; k <= 4; k += 1) {
            const price = max - ((max - min) * k) / 4
            const y = yAt(price)
            ctx.beginPath()
            ctx.moveTo(padL, y)
            ctx.lineTo(padL + plotW, y)
            ctx.stroke()
            ctx.fillText(fmtTick(price), width - 4, y)
          }

          /* 蜡烛 */
          for (let i = 0; i < n; i += 1) {
            const bar = bars[i]
            const up = bar.c >= bar.o
            const color = up ? '#10b981' : '#ef4444'
            const x = xAt(i)
            ctx.strokeStyle = color
            ctx.fillStyle = color
            ctx.beginPath()
            ctx.moveTo(x, yAt(bar.h))
            ctx.lineTo(x, yAt(bar.l))
            ctx.stroke()
            const yO = yAt(bar.o)
            const yC = yAt(bar.c)
            ctx.fillRect(x - bodyW / 2, Math.min(yO, yC), bodyW, Math.max(1, Math.abs(yC - yO)))
          }

          /* 时间刻度（首尾刻度改成贴边对齐，避免标签被裁成「0-27 16:00」） */
          const ticks = Math.min(6, n)
          ctx.textBaseline = 'top'
          ctx.fillStyle = AXIS_STROKE
          for (let k = 0; k < ticks; k += 1) {
            const i = Math.round(((n - 1) * k) / Math.max(1, ticks - 1))
            const label = freq === '1d' ? String(bars[i].t).slice(0, 10) : String(bars[i].t).slice(5, 16)
            ctx.textAlign = k === 0 ? 'left' : (k === ticks - 1 ? 'right' : 'center')
            const x = k === 0
              ? padL
              : (k === ticks - 1 ? padL + plotW : Math.max(padL, Math.min(padL + plotW, xAt(i))))
            ctx.fillText(label, x, padT + plotH + 6)
          }

          /* 标注：开仓三角（开多朝上、开空朝下）+ 平仓方块（盈绿亏红） */
          for (const mark of markers) {
            if (!Number.isFinite(mark.price)) continue
            const i = Math.max(0, Math.min(n - 1, Math.floor((mark.ms - firstMs) / stepMs + 0.0001)))
            const x = xAt(i)
            const y = yAt(mark.price)
            if (mark.kind === 'open') {
              const color = mark.dir === 'long' ? '#3b82f6' : '#f59e0b'
              ctx.fillStyle = color
              ctx.strokeStyle = 'rgba(0,0,0,.55)'
              ctx.lineWidth = 1
              ctx.beginPath()
              if (mark.dir === 'long') {
                ctx.moveTo(x, y + 4)
                ctx.lineTo(x - 6, y + 14)
                ctx.lineTo(x + 6, y + 14)
              } else {
                ctx.moveTo(x, y - 4)
                ctx.lineTo(x - 6, y - 14)
                ctx.lineTo(x + 6, y - 14)
              }
              ctx.closePath()
              ctx.fill()
              ctx.stroke()
              ctx.font = '10px ui-monospace, Consolas, monospace'
              ctx.textAlign = 'center'
              ctx.textBaseline = mark.dir === 'long' ? 'top' : 'bottom'
              ctx.fillText(mark.dir === 'long' ? '开多' : '开空', x, mark.dir === 'long' ? y + 16 : y - 16)
            } else {
              const isWin = mark.pnl === null || mark.pnl === undefined ? null : mark.pnl >= 0
              const color = isWin === null ? '#8b949e' : (isWin ? '#10b981' : '#ef4444')
              ctx.fillStyle = color
              ctx.strokeStyle = 'rgba(0,0,0,.55)'
              ctx.beginPath()
              ctx.rect(x - 4, y - 4, 8, 8)
              ctx.fill()
              ctx.stroke()
              ctx.font = '10px ui-monospace, Consolas, monospace'
              ctx.textAlign = 'center'
              ctx.textBaseline = 'top'
              ctx.fillStyle = color
              ctx.fillText('平', x, y + 7)
            }
          }

          geoRef.current = { padL, plotW, barW, n, bars, width }
        }

        draw()
        let observer = null
        if (typeof ResizeObserver === 'function') {
          observer = new ResizeObserver(() => draw())
          observer.observe(host)
        }
        return () => {
          if (observer !== null) observer.disconnect()
        }
      }, [geomKey, markers, freq, height])

      const onMove = (event) => {
        const geo = geoRef.current
        if (geo === null) return
        const rect = event.currentTarget.getBoundingClientRect()
        const x = event.clientX - rect.left
        const i = Math.floor((x - geo.padL) / geo.barW)
        if (i < 0 || i >= geo.n) {
          setTip(null)
          return
        }
        const bar = geo.bars[i]
        const text = [String(bar.t).slice(0, 16),
          '开 ' + fmtTick(bar.o) + '　高 ' + fmtTick(bar.h),
          '低 ' + fmtTick(bar.l) + '　收 ' + fmtTick(bar.c),
          bar.v === null ? null : '量 ' + Number(bar.v).toLocaleString('zh-CN', { maximumFractionDigits: 2 }),
        ].filter((line) => line !== null).join('\n')
        setTip({ x: geo.padL + (i + 0.5) * geo.barW, text, width: geo.width })
      }

      /* 自证钩子：标注落在**第几根** K 线上、什么价 —— 供 CDP/审计逐项核对，不靠肉眼。 */
      const markerInfo = useMemo(() => {
        if (bars.length === 0) return ''
        const stepMs = TRADE_FREQ_MS[freq] ?? 14400000
        const firstMs = parseNaiveMs(bars[0].t) ?? 0
        return JSON.stringify(markers.map((mark) => {
          const raw = Math.floor((mark.ms - firstMs) / stepMs + 0.0001)
          const i = Math.max(0, Math.min(bars.length - 1, raw))
          return {
            kind: mark.kind,
            dir: mark.dir,
            price: mark.price,
            ms: mark.ms,
            i,
            bar: bars[i].t,
            barOpen: bars[i].o,
          }
        }))
      }, [bars, markers, freq])

      return h('div', {
        className: 'adc-candlewrap',
        ref: hostRef,
        onMouseMove: onMove,
        onMouseLeave: () => setTip(null),
        'data-kline-bars': String(bars.length),
        'data-kline-markers': markerInfo,
      }, [
        h('canvas', { key: 'c' }),
        tip === null ? null : h('div', {
          key: 'cross',
          className: 'adc-candlecross',
          style: { left: Math.round(tip.x) + 'px' },
        }),
        tip === null ? null : h('div', {
          key: 'tip',
          className: 'adc-candletip',
          style: {
            left: Math.round(Math.min(tip.x + 12, Math.max(8, tip.width - 190))) + 'px',
            top: '8px',
          },
        }, tip.text),
      ])
    }

    /** 单笔交易复盘弹窗：该标的的蜡烛图 + 开/平标注 + 持仓区间高亮 + 周期切换 + 上/下一笔。 */
    function TradeKlineModal({ row, index, total, defaultFreq, onStep, onClose }) {
      const trip = row?.trip ?? null
      const [freq, setFreq] = useState(defaultFreq)
      const [pad, setPad] = useState(60)
      const [state, setState] = useState({ loading: true, error: null, payload: null, bars: [] })
      /* 三个常用周期 + 策略自己的周期（1m/5m 策略不会被硬拽到 1h） */
      const freqChoices = useMemo(() => {
        const list = TRADE_FREQS.slice()
        if (!list.includes(defaultFreq)) list.push(defaultFreq)
        return list
      }, [defaultFreq])

      const win = useMemo(() => {
        const barMs = TRADE_FREQ_MS[freq] ?? 14400000
        const openMs = trip === null ? row.ms : trip.openMs
        const closeMs = trip === null ? (row.kind === 'close' ? row.ms : null) : trip.closeMs
        const spanBars = closeMs === null ? 0 : Math.max(0, Math.ceil((closeMs - openMs) / barMs))
        let padBars = pad
        if (spanBars + padBars * 2 > 1400) padBars = Math.max(8, Math.floor((1400 - spanBars) / 2))
        const startMs = Math.floor(openMs / barMs) * barMs - padBars * barMs
        const endMs = closeMs === null
          ? openMs + padBars * barMs
          : Math.ceil(closeMs / barMs) * barMs + padBars * barMs
        return { startMs, endMs, start: utcDay(startMs), end: utcDay(endMs), barMs }
      }, [row, trip, freq, pad])

      useEffect(() => {
        let alive = true
        setState({ loading: true, error: null, payload: null, bars: [] })
        const query = '/kline?symbol=' + encodeURIComponent(row.symbol) + '&freq=' + freq
          + '&start=' + win.start + '&end=' + win.end + '&limit=1500'
        apiGet(query)
          .then((payload) => {
            if (!alive) return
            const all = Array.isArray(payload?.bars) ? payload.bars : []
            const bars = all.filter((bar) => {
              const ms = parseNaiveMs(bar.t)
              return ms !== null && ms >= win.startMs && ms <= win.endMs + win.barMs
            })
            setState({ loading: false, error: null, payload, bars })
          })
          .catch((error) => {
            if (!alive) return
            setState({
              loading: false,
              error: String(error && error.message !== undefined ? error.message : error),
              payload: error?.payload ?? null,
              bars: [],
            })
          })
        return () => { alive = false }
      }, [row.symbol, freq, win.start, win.end])

      useEffect(() => {
        const onKey = (event) => {
          if (event.key === 'Escape') {
            event.preventDefault()
            onClose()
          } else if (event.key === 'ArrowLeft') {
            event.preventDefault()
            onStep(-1)
          } else if (event.key === 'ArrowRight') {
            event.preventDefault()
            onStep(1)
          }
        }
        window.addEventListener('keydown', onKey)
        return () => window.removeEventListener('keydown', onKey)
      }, [onClose, onStep])

      const markers = useMemo(() => {
        if (trip === null) {
          return [{
            ms: row.ms,
            price: row.price,
            kind: row.kind,
            dir: row.dir,
            pnl: row.pnl,
          }]
        }
        return [
          { ms: trip.openMs, price: trip.openPx, kind: 'open', dir: trip.dir, pnl: null },
          { ms: trip.closeMs, price: trip.closePx, kind: 'close', dir: trip.dir, pnl: trip.pnl },
        ]
      }, [row, trip])

      const closeLabel = row.kind === 'close' ? '平' : '开'
      const pnlText = (() => {
        if (trip !== null && trip.pnl !== null) {
          return (trip.pnl >= 0 ? '+' : '') + fmtMoney(trip.pnl)
            + (trip.priceRet === null ? '' : '（价差 ' + fmtPct(trip.priceRet) + '）')
        }
        if (row.pnl !== null) return (row.pnl >= 0 ? '+' : '') + fmtMoney(row.pnl)
        return '—'
      })()

      const body = () => {
        if (state.loading) {
          return h('div', { className: 'adc-empty', key: 'loading', style: { padding: '28px 4px' } }, '正在取 K 线…')
        }
        if (state.error !== null) {
          return h('div', { key: 'err', 'data-role': 'kline-error' }, [
            h('div', { className: 'adc-banner bad', key: 'b' }, [
              h('div', { key: 'a' }, '缺 K 线：' + row.symbol + ' ' + freq + '（' + win.start + ' ~ ' + win.end + '）'),
              h('div', { key: 'c' }, state.error),
            ]),
            h('div', { key: 'cmd', className: 'adc-note' }, '取数命令（本机可直接跑）：'),
            h('pre', { key: 'p', className: 'adc-pre' },
              'md_tools crypto query --symbol ' + row.symbol + ' --freq ' + freq
              + ' --start ' + win.start + ' --end ' + win.end + ' --out 报告\\仪表台\\基准\\'
              + row.symbol + '_' + freq + '.csv'),
            h('div', { key: 'n', className: 'adc-note' }, '没有画假蜡烛 —— 缺就是缺。'),
          ])
        }
        if (state.bars.length === 0) {
          return h('div', { className: 'adc-empty', key: 'none', style: { padding: '28px 4px' }, 'data-role': 'kline-error' },
            '这段区间没有 K 线（源数据只到 ' + (state.payload?.first ?? '?') + ' 附近）')
        }
        return h(CandleCanvas, {
          key: 'c',
          bars: state.bars,
          freq,
          markers,
          height: 380,
        })
      }

      return h('div', {
        className: 'adc-mask',
        key: 'mask',
        'data-role': 'trade-kline-modal',
        onMouseDown: (event) => {
          if (event.target === event.currentTarget) onClose()
        },
      }, h('div', { className: 'adc-modal' }, [
        h('div', { className: 'adc-modalhead', key: 'head' }, [
          h('div', { key: 'l' }, [
            h('div', { className: 'adc-modaltitle', key: 't' },
              '交易复盘 · ' + row.symbol + ' · ' + row.label),
            h('div', { className: 'adc-modaldetail', key: 'd' }, [
              h('span', { key: 'a' }, '开 ' + (trip === null && row.kind === 'close' ? '（无配对开仓）' : '')
                + (trip === null ? (row.kind === 'open' ? String(row.time).slice(0, 16) : '—') : utcStamp(trip.openMs))
                + ' @ ' + fmtTradePx(trip === null ? (row.kind === 'open' ? row.price : null) : trip.openPx)),
              h('span', { key: 'b' }, '平 ' + (trip === null
                ? (row.kind === 'close' ? String(row.time).slice(0, 16) + ' @ ' + fmtTradePx(row.price) : '仍未平（数据终点）')
                : utcStamp(trip.closeMs) + ' @ ' + fmtTradePx(trip.closePx))),
              h('span', { key: 'c' }, '数量 ' + fmtTradeQty(trip === null ? row.size : trip.size)),
              h('span', { key: 'e' }, '费 ' + fmtMoney(trip === null ? row.fee : trip.fee)),
              h('span', { key: 'f' }, '盈亏 ' + pnlText),
              h('span', { key: 'g' }, '持仓 ' + fmtHold(trip === null ? null : trip.holdMs)),
            ]),
          ]),
          h('div', { className: 'adc-modalnav', key: 'nav' }, [
            h('span', { key: 'pos', className: 'adc-inline-note' }, (index + 1) + ' / ' + total),
            h('button', {
              key: 'prev',
              type: 'button',
              className: 'adc-btn',
              disabled: index <= 0,
              onClick: () => onStep(-1),
            }, '← 上一笔'),
            h('button', {
              key: 'next',
              type: 'button',
              className: 'adc-btn',
              disabled: index >= total - 1,
              onClick: () => onStep(1),
            }, '下一笔 →'),
            h('button', { key: 'x', type: 'button', className: 'adc-btn', onClick: onClose }, '关闭（Esc）'),
          ]),
        ]),
        h('div', { className: 'adc-modaltools', key: 'tools' }, [
          h('span', { key: 'l', className: 'adc-inline-note' }, '周期：'),
          ...freqChoices.map((name) => h('button', {
            key: name,
            type: 'button',
            className: 'adc-btn',
            'aria-pressed': freq === name ? 'true' : 'false',
            'data-kline-freq': name,
            onClick: () => setFreq(name),
          }, name)),
          h('span', { key: 'p', className: 'adc-inline-note', style: { marginLeft: '10px' } }, '前后各：'),
          ...TRADE_PAD_OPTIONS.map((n) => h('button', {
            key: String(n),
            type: 'button',
            className: 'adc-btn',
            'aria-pressed': pad === n ? 'true' : 'false',
            onClick: () => setPad(n),
          }, n + ' 根')),
          h('span', { key: 'cov', className: 'adc-inline-note', style: { marginLeft: 'auto' } },
            state.payload === null || state.error !== null
              ? ''
              : '图上 ' + state.bars.length + ' 根 · 源 ' + state.payload.count + ' 根 · '
                + String(state.payload.first ?? '').slice(0, 16)
                + ' ~ ' + String(state.payload.last ?? '').slice(0, 16)
                + (state.payload.cached === true ? ' · 缓存命中' : '')),
        ]),
        body(),
        h('div', { className: 'adc-candlelegend', key: 'legend' }, [
          h('span', { key: 'a' }, '▲ 开多（蓝）　▼ 开空（橙）'),
          h('span', { key: 'b' }, '■ 平仓（盈绿 / 亏红）'),
          h('span', { key: 'c' }, '浅蓝底 = 持仓区间（开→平）'),
          h('span', { key: 'd' }, 'K 线涨绿跌红 · 时间轴为 UTC（加密域口径）'),
        ]),
        h('details', { className: 'adc-modaljson', key: 'json' }, [
          h('summary', { key: 's' }, '原始 trades.json 记录（逐项核对用）'),
          h('pre', { key: 'p', className: 'adc-pre' },
            JSON.stringify(trip === null ? [row.raw] : [trip.openRow.raw, trip.closeRow.raw], null, 1)),
        ]),
      ]))
    }

    const COLORS = ['#3b82f6', '#f59e0b', '#8b5cf6', '#10b981', '#ef4444']

    /**
     * 解析「标的日线」CSV（engine 的 /api/benchmarks 列出的文件）：取 `ts`/`date` 列与 `close` 列。
     * 不做插值、不补点：缺的日子交给对齐逻辑用前值填充（与老板口径一致）。
     */
    function parseSeriesCsv(text) {
      const rows = String(text ?? '').split(/\r?\n/).filter((row) => row.trim() !== '')
      if (rows.length < 2) return []
      const header = rows[0].split(',').map((cell) => cell.trim().toLowerCase())
      const iTs = header.findIndex((cell) => cell === 'ts' || cell === 'date' || cell === 'time')
      const iValue = header.findIndex((cell) => cell === 'close' || cell === 'value' || cell === 'price' || cell === 'equity')
      if (iTs < 0 || iValue < 0) return []
      const out = []
      for (let i = 1; i < rows.length; i += 1) {
        const cells = rows[i].split(',')
        const date = String(cells[iTs] ?? '').slice(0, 10)
        const value = Number(cells[iValue])
        if (date.length === 10 && Number.isFinite(value)) out.push([date, value])
      }
      return out
    }

    /* --------------------------------------------------- 交互图（uPlot 内联） */

    /**
     * uPlot 1.6.31 直接内联（MIT，见 `ui/vendor/LICENSE-uplot.txt`）。
     *
     * 为什么不再走 `require.async('./client.vendor-uplot.js')`：DSH 的 client module loader 会把这个
     * 文件当 bundle 拉下来，但要求 bundle 用**包全名 id**（`@local/dsh-adata-console-ui/client.vendor-uplot.js`）
     * 经 `__ModuleLoader__.load` 注册；相对 id 注册不进去 ⇒ 运行时报
     * 「loaded without registering … via __ModuleLoader__.load」并退回静态曲线（老板 2026-12-03 截图即此）。
     * 内联后没有第二份文件、没有 id 解析，DSH 与独立服务行为完全一致。
     */
    let uplotLib = null
    function uplotInline() {
      if (uplotLib !== null) return uplotLib
      /* ↓↓↓ 以下为 vendor/uPlot.iife.min.js 原样内联（只多包一层函数作用域） ↓↓↓ */
/*! https://github.com/leeoniya/uPlot (v1.6.31) */
var uPlot=function(){"use strict";const e="u-off",l="u-label",t="width",n="height",i="top",o="bottom",s="left",r="right",u="#000",a=u+"0",f="mousemove",c="mousedown",h="mouseup",d="mouseenter",p="mouseleave",m="dblclick",g="change",x="dppxchange",w="--",_="undefined"!=typeof window,b=_?document:null,v=_?window:null,k=_?navigator:null;let y,M;function S(e,l){if(null!=l){let t=e.classList;!t.contains(l)&&t.add(l)}}function E(e,l){let t=e.classList;t.contains(l)&&t.remove(l)}function T(e,l,t){e.style[l]=t+"px"}function z(e,l,t,n){let i=b.createElement(e);return null!=l&&S(i,l),null!=t&&t.insertBefore(i,n),i}function D(e,l){return z("div",e,l)}const P=new WeakMap;function A(l,t,n,i,o){let s="translate("+t+"px,"+n+"px)";s!=P.get(l)&&(l.style.transform=s,P.set(l,s),0>t||0>n||t>i||n>o?S(l,e):E(l,e))}const W=new WeakMap;function Y(e,l,t){let n=l+t;n!=W.get(e)&&(W.set(e,n),e.style.background=l,e.style.borderColor=t)}const C=new WeakMap;function F(e,l,t,n){let i=l+""+t;i!=C.get(e)&&(C.set(e,i),e.style.height=t+"px",e.style.width=l+"px",e.style.marginLeft=n?-l/2+"px":0,e.style.marginTop=n?-t/2+"px":0)}const H={passive:!0},R={...H,capture:!0};function G(e,l,t,n){l.addEventListener(e,t,n?R:H)}function I(e,l,t){l.removeEventListener(e,t,H)}function O(e,l,t,n){let i;t=t||0;let o=2147483647>=(n=n||l.length-1);for(;n-t>1;)i=o?t+n>>1:te((t+n)/2),e>l[i]?t=i:n=i;return e-l[t]>l[n]-e?n:t}function L(e,l,t,n){for(let i=1==n?l:t;i>=l&&t>=i;i+=n)if(null!=e[i])return i;return-1}function N(e,l,t,n){let i=ue(e),o=ue(l);e==l&&(-1==i?(e*=t,l/=t):(e/=t,l*=t));let s=10==t?ae:fe,r=1==o?ie:te,u=(1==i?te:ie)(s(le(e))),a=r(s(le(l))),f=re(t,u),c=re(t,a);return 10==t&&(0>u&&(f=Ee(f,-u)),0>a&&(c=Ee(c,-a))),n||2==t?(e=f*i,l=c*o):(e=Se(e,f),l=Me(l,c)),[e,l]}function j(e,l,t,n){let i=N(e,l,t,n);return 0==e&&(i[0]=0),0==l&&(i[1]=0),i}_&&function e(){let l=devicePixelRatio;y!=l&&(y=l,M&&I(g,M,e),M=matchMedia(`(min-resolution: ${y-.001}dppx) and (max-resolution: ${y+.001}dppx)`),G(g,M,e),v.dispatchEvent(new CustomEvent(x)))}();const U=.1,B={mode:3,pad:U},V={pad:0,soft:null,mode:0},$={min:V,max:V};function J(e,l,t,n){return He(t)?K(e,l,t):(V.pad=t,V.soft=n?0:null,V.mode=n?3:0,K(e,l,$))}function q(e,l){return null==e?l:e}function K(e,l,t){let n=t.min,i=t.max,o=q(n.pad,0),s=q(i.pad,0),r=q(n.hard,-he),u=q(i.hard,he),a=q(n.soft,he),f=q(i.soft,-he),c=q(n.mode,0),h=q(i.mode,0),d=l-e,p=ae(d),m=se(le(e),le(l)),g=ae(m),x=le(g-p);(1e-24>d||x>10)&&(d=0,0!=e&&0!=l||(d=1e-24,2==c&&a!=he&&(o=0),2==h&&f!=-he&&(s=0)));let w=d||m||1e3,_=ae(w),b=re(10,te(_)),v=Ee(Se(e-w*(0==d?0==e?.1:1:o),b/10),24),k=a>e||1!=c&&(3!=c||v>a)&&(2!=c||a>v)?he:a,y=se(r,k>v&&e>=k?k:oe(k,v)),M=Ee(Me(l+w*(0==d?0==l?.1:1:s),b/10),24),S=l>f||1!=h&&(3!=h||f>M)&&(2!=h||M>f)?-he:f,E=oe(u,M>S&&S>=l?S:se(S,M));return y==E&&0==y&&(E=100),[y,E]}const X=new Intl.NumberFormat(_?k.language:"en-US"),Z=e=>X.format(e),Q=Math,ee=Q.PI,le=Q.abs,te=Q.floor,ne=Q.round,ie=Q.ceil,oe=Q.min,se=Q.max,re=Q.pow,ue=Q.sign,ae=Q.log10,fe=Q.log2,ce=(e,l=1)=>Q.asinh(e/l),he=1/0;function de(e){return 1+(0|ae((e^e>>31)-(e>>31)))}function pe(e,l,t){return oe(se(e,l),t)}function me(e){return"function"==typeof e?e:()=>e}const ge=e=>e,xe=(e,l)=>l,we=()=>null,_e=()=>!0,be=(e,l)=>e==l,ve=/\.\d*?(?=9{6,}|0{6,})/gm,ke=e=>{if(Ce(e)||Te.has(e))return e;const l=""+e,t=l.match(ve);if(null==t)return e;let n=t[0].length-1;if(-1!=l.indexOf("e-")){let[e,t]=l.split("e");return+`${ke(e)}e${t}`}return Ee(e,n)};function ye(e,l){return ke(Ee(ke(e/l))*l)}function Me(e,l){return ke(ie(ke(e/l))*l)}function Se(e,l){return ke(te(ke(e/l))*l)}function Ee(e,l=0){if(Ce(e))return e;let t=10**l;return ne(e*t*(1+Number.EPSILON))/t}const Te=new Map;function ze(e){return((""+e).split(".")[1]||"").length}function De(e,l,t,n){let i=[],o=n.map(ze);for(let s=l;t>s;s++){let l=le(s),t=Ee(re(e,s),l);for(let r=0;n.length>r;r++){let u=10==e?+`${n[r]}e${s}`:n[r]*t,a=(0>s?l:0)+(o[r]>s?o[r]:0),f=10==e?u:Ee(u,a);i.push(f),Te.set(f,a)}}return i}const Pe={},Ae=[],We=[null,null],Ye=Array.isArray,Ce=Number.isInteger;function Fe(e){return"string"==typeof e}function He(e){let l=!1;if(null!=e){let t=e.constructor;l=null==t||t==Object}return l}function Re(e){return null!=e&&"object"==typeof e}const Ge=Object.getPrototypeOf(Uint8Array),Ie="__proto__";function Oe(e,l=He){let t;if(Ye(e)){let n=e.find((e=>null!=e));if(Ye(n)||l(n)){t=Array(e.length);for(let n=0;e.length>n;n++)t[n]=Oe(e[n],l)}else t=e.slice()}else if(e instanceof Ge)t=e.slice();else if(l(e)){t={};for(let n in e)n!=Ie&&(t[n]=Oe(e[n],l))}else t=e;return t}function Le(e){let l=arguments;for(let t=1;l.length>t;t++){let n=l[t];for(let l in n)l!=Ie&&(He(e[l])?Le(e[l],Oe(n[l])):e[l]=Oe(n[l]))}return e}function Ne(e,l,t){for(let n,i=0,o=-1;l.length>i;i++){let s=l[i];if(s>o){for(n=s-1;n>=0&&null==e[n];)e[n--]=null;for(n=s+1;t>n&&null==e[n];)e[o=n++]=null}}}const je="undefined"==typeof queueMicrotask?e=>Promise.resolve().then(e):queueMicrotask,Ue=["January","February","March","April","May","June","July","August","September","October","November","December"],Be=["Sunday","Monday","Tuesday","Wednesday","Thursday","Friday","Saturday"];function Ve(e){return e.slice(0,3)}const $e=Be.map(Ve),Je=Ue.map(Ve),qe={MMMM:Ue,MMM:Je,WWWW:Be,WWW:$e};function Ke(e){return(10>e?"0":"")+e}const Xe={YYYY:e=>e.getFullYear(),YY:e=>(e.getFullYear()+"").slice(2),MMMM:(e,l)=>l.MMMM[e.getMonth()],MMM:(e,l)=>l.MMM[e.getMonth()],MM:e=>Ke(e.getMonth()+1),M:e=>e.getMonth()+1,DD:e=>Ke(e.getDate()),D:e=>e.getDate(),WWWW:(e,l)=>l.WWWW[e.getDay()],WWW:(e,l)=>l.WWW[e.getDay()],HH:e=>Ke(e.getHours()),H:e=>e.getHours(),h:e=>{let l=e.getHours();return 0==l?12:l>12?l-12:l},AA:e=>12>e.getHours()?"AM":"PM",aa:e=>12>e.getHours()?"am":"pm",a:e=>12>e.getHours()?"a":"p",mm:e=>Ke(e.getMinutes()),m:e=>e.getMinutes(),ss:e=>Ke(e.getSeconds()),s:e=>e.getSeconds(),fff:e=>function(e){return(10>e?"00":100>e?"0":"")+e}(e.getMilliseconds())};function Ze(e,l){l=l||qe;let t,n=[],i=/\{([a-z]+)\}|[^{]+/gi;for(;t=i.exec(e);)n.push("{"==t[0][0]?Xe[t[1]]:t[0]);return e=>{let t="";for(let i=0;n.length>i;i++)t+="string"==typeof n[i]?n[i]:n[i](e,l);return t}}const Qe=(new Intl.DateTimeFormat).resolvedOptions().timeZone,el=e=>e%1==0,ll=[1,2,2.5,5],tl=De(10,-32,0,ll),nl=De(10,0,32,ll),il=nl.filter(el),ol=tl.concat(nl),sl="{YYYY}",rl="\n"+sl,ul="{M}/{D}",al="\n"+ul,fl=al+"/{YY}",cl="{aa}",hl="{h}:{mm}"+cl,dl="\n"+hl,pl=":{ss}",ml=null;function gl(e){let l=1e3*e,t=60*l,n=60*t,i=24*n,o=30*i,s=365*i;return[(1==e?De(10,0,3,ll).filter(el):De(10,-3,0,ll)).concat([l,5*l,10*l,15*l,30*l,t,5*t,10*t,15*t,30*t,n,2*n,3*n,4*n,6*n,8*n,12*n,i,2*i,3*i,4*i,5*i,6*i,7*i,8*i,9*i,10*i,15*i,o,2*o,3*o,4*o,6*o,s,2*s,5*s,10*s,25*s,50*s,100*s]),[[s,sl,ml,ml,ml,ml,ml,ml,1],[28*i,"{MMM}",rl,ml,ml,ml,ml,ml,1],[i,ul,rl,ml,ml,ml,ml,ml,1],[n,"{h}"+cl,fl,ml,al,ml,ml,ml,1],[t,hl,fl,ml,al,ml,ml,ml,1],[l,pl,fl+" "+hl,ml,al+" "+hl,ml,dl,ml,1],[e,pl+".{fff}",fl+" "+hl,ml,al+" "+hl,ml,dl,ml,1]],function(l){return(r,u,a,f,c,h)=>{let d=[],p=c>=s,m=c>=o&&s>c,g=l(a),x=Ee(g*e,3),w=Sl(g.getFullYear(),p?0:g.getMonth(),m||p?1:g.getDate()),_=Ee(w*e,3);if(m||p){let t=m?c/o:0,n=p?c/s:0,i=x==_?x:Ee(Sl(w.getFullYear()+n,w.getMonth()+t,1)*e,3),r=new Date(ne(i/e)),u=r.getFullYear(),a=r.getMonth();for(let o=0;f>=i;o++){let s=Sl(u+n*o,a+t*o,1),r=s-l(Ee(s*e,3));i=Ee((+s+r)*e,3),i>f||d.push(i)}}else{let o=i>c?c:i,s=_+(te(a)-te(x))+Me(x-_,o);d.push(s);let p=l(s),m=p.getHours()+p.getMinutes()/t+p.getSeconds()/n,g=c/n,w=h/r.axes[u]._space;for(;s=Ee(s+c,1==e?0:3),f>=s;)if(g>1){let e=te(Ee(m+g,6))%24,t=l(s).getHours()-e;t>1&&(t=-1),s-=t*n,m=(m+g)%24,.7>Ee((s-d[d.length-1])/c,3)*w||d.push(s)}else d.push(s)}return d}}]}const[xl,wl,_l]=gl(1),[bl,vl,kl]=gl(.001);function yl(e,l){return e.map((e=>e.map(((t,n)=>0==n||8==n||null==t?t:l(1==n||0==e[8]?t:e[1]+t)))))}function Ml(e,l){return(t,n,i,o,s)=>{let r,u,a,f,c,h,d=l.find((e=>s>=e[0]))||l[l.length-1];return n.map((l=>{let t=e(l),n=t.getFullYear(),i=t.getMonth(),o=t.getDate(),s=t.getHours(),p=t.getMinutes(),m=t.getSeconds(),g=n!=r&&d[2]||i!=u&&d[3]||o!=a&&d[4]||s!=f&&d[5]||p!=c&&d[6]||m!=h&&d[7]||d[1];return r=n,u=i,a=o,f=s,c=p,h=m,g(t)}))}}function Sl(e,l,t){return new Date(e,l,t)}function El(e,l){return l(e)}function Tl(e,l){return(t,n,i,o)=>null==o?w:l(e(n))}De(2,-53,53,[1]);const zl={show:!0,live:!0,isolate:!1,mount:()=>{},markers:{show:!0,width:2,stroke:function(e,l){let t=e.series[l];return t.width?t.stroke(e,l):t.points.width?t.points.stroke(e,l):null},fill:function(e,l){return e.series[l].fill(e,l)},dash:"solid"},idx:null,idxs:null,values:[]},Dl=[0,0];function Pl(e,l,t,n=!0){return e=>{0==e.button&&(!n||e.target==l)&&t(e)}}function Al(e,l,t,n=!0){return e=>{(!n||e.target==l)&&t(e)}}const Wl={show:!0,x:!0,y:!0,lock:!1,move:function(e,l,t){return Dl[0]=l,Dl[1]=t,Dl},points:{one:!1,show:function(e,l){let i=e.cursor.points,o=D(),s=i.size(e,l);T(o,t,s),T(o,n,s);let r=s/-2;T(o,"marginLeft",r),T(o,"marginTop",r);let u=i.width(e,l,s);return u&&T(o,"borderWidth",u),o},size:function(e,l){return e.series[l].points.size},width:0,stroke:function(e,l){let t=e.series[l].points;return t._stroke||t._fill},fill:function(e,l){let t=e.series[l].points;return t._fill||t._stroke}},bind:{mousedown:Pl,mouseup:Pl,click:Pl,dblclick:Pl,mousemove:Al,mouseleave:Al,mouseenter:Al},drag:{setScale:!0,x:!0,y:!1,dist:0,uni:null,click:(e,l)=>{l.stopPropagation(),l.stopImmediatePropagation()},_x:!1,_y:!1},focus:{dist:(e,l,t,n,i)=>n-i,prox:-1,bias:0},hover:{skip:[void 0],prox:null,bias:0},left:-10,top:-10,idx:null,dataIdx:null,idxs:null,event:null},Yl={show:!0,stroke:"rgba(0,0,0,0.07)",width:2},Cl=Le({},Yl,{filter:xe}),Fl=Le({},Cl,{size:10}),Hl=Le({},Yl,{show:!1}),Rl='12px system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, "Noto Sans", sans-serif, "Apple Color Emoji", "Segoe UI Emoji", "Segoe UI Symbol", "Noto Color Emoji"',Gl="bold "+Rl,Il={show:!0,scale:"x",stroke:u,space:50,gap:5,size:50,labelGap:0,labelSize:30,labelFont:Gl,side:2,grid:Cl,ticks:Fl,border:Hl,font:Rl,lineGap:1.5,rotate:0},Ol={show:!0,scale:"x",auto:!1,sorted:1,min:he,max:-he,idxs:[]};function Ll(e,l){return l.map((e=>null==e?"":Z(e)))}function Nl(e,l,t,n,i,o,s){let r=[],u=Te.get(i)||0;for(let e=t=s?t:Ee(Me(t,i),u);n>=e;e=Ee(e+i,u))r.push(Object.is(e,-0)?0:e);return r}function jl(e,l,t,n,i){const o=[],s=e.scales[e.axes[l].scale].log,r=te((10==s?ae:fe)(t));i=re(s,r),10==s&&(i=ol[O(i,ol)]);let u=t,a=i*s;10==s&&(a=ol[O(a,ol)]);do{o.push(u),u+=i,10!=s||Te.has(u)||(u=Ee(u,Te.get(i))),a>u||(a=(i=u)*s,10==s&&(a=ol[O(a,ol)]))}while(n>=u);return o}function Ul(e,l,t,n,i){let o=e.scales[e.axes[l].scale].asinh,s=n>o?jl(e,l,se(o,t),n,i):[o],r=0>n||t>0?[]:[0];return(-o>t?jl(e,l,se(o,-n),-t,i):[o]).reverse().map((e=>-e)).concat(r,s)}const Bl=/./,Vl=/[12357]/,$l=/[125]/,Jl=/1/,ql=(e,l,t,n)=>e.map(((e,i)=>4==l&&0==e||i%n==0&&t.test(e.toExponential()[0>e?1:0])?e:null));function Kl(e,l,t){let n=e.axes[t],i=n.scale,o=e.scales[i],s=e.valToPos,r=n._space,u=s(10,i),a=s(9,i)-u<r?s(7,i)-u<r?s(5,i)-u<r?Jl:$l:Vl:Bl;if(a==Jl){let e=le(s(1,i)-u);if(r>e)return ql(l.slice().reverse(),o.distr,a,ie(r/e)).reverse()}return ql(l,o.distr,a,1)}function Xl(e,l,t){let n=e.axes[t],i=n.scale,o=n._space,s=e.valToPos,r=le(s(1,i)-s(2,i));return o>r?ql(l.slice().reverse(),3,Bl,ie(o/r)).reverse():l}function Zl(e,l,t,n){return null==n?w:null==l?"":Z(l)}const Ql={show:!0,scale:"y",stroke:u,space:30,gap:5,size:50,labelGap:0,labelSize:30,labelFont:Gl,side:3,grid:Cl,ticks:Fl,border:Hl,font:Rl,lineGap:1.5,rotate:0},et={scale:null,auto:!0,sorted:0,min:he,max:-he},lt=(e,l,t,n,i)=>i,tt={show:!0,auto:!0,sorted:0,gaps:lt,alpha:1,facets:[Le({},et,{scale:"x"}),Le({},et,{scale:"y"})]},nt={scale:"y",auto:!0,sorted:0,show:!0,spanGaps:!1,gaps:lt,alpha:1,points:{show:function(e,l){let{scale:t,idxs:n}=e.series[0],i=e._data[0],o=e.valToPos(i[n[0]],t,!0),s=e.valToPos(i[n[1]],t,!0);return le(s-o)/(e.series[l].points.space*y)>=n[1]-n[0]},filter:null},values:null,min:he,max:-he,idxs:[],path:null,clip:null};function it(e,l,t){return t/10}const ot={time:!0,auto:!0,distr:1,log:10,asinh:1,min:null,max:null,dir:1,ori:0},st=Le({},ot,{time:!1,ori:1}),rt={};function ut(e){let l=rt[e];return l||(l={key:e,plots:[],sub(e){l.plots.push(e)},unsub(e){l.plots=l.plots.filter((l=>l!=e))},pub(e,t,n,i,o,s,r){for(let u=0;l.plots.length>u;u++)l.plots[u]!=t&&l.plots[u].pub(e,t,n,i,o,s,r)}},null!=e&&(rt[e]=l)),l}function at(e,l,t){const n=e.mode,i=e.series[l],o=2==n?e._data[l]:e._data,s=e.scales,r=e.bbox;let u=o[0],a=2==n?o[1]:o[l],f=2==n?s[i.facets[0].scale]:s[e.series[0].scale],c=2==n?s[i.facets[1].scale]:s[i.scale],h=r.left,d=r.top,p=r.width,m=r.height,g=e.valToPosH,x=e.valToPosV;return 0==f.ori?t(i,u,a,f,c,g,x,h,d,p,m,xt,_t,vt,yt,St):t(i,u,a,f,c,x,g,d,h,m,p,wt,bt,kt,Mt,Et)}function ft(e,l){let t=0,n=0,i=q(e.bands,Ae);for(let e=0;i.length>e;e++){let o=i[e];o.series[0]==l?t=o.dir:o.series[1]==l&&(n|=1==o.dir?1:2)}return[t,1==n?-1:2==n?1:3==n?2:0]}function ct(e,l,t,n,i){let o=e.series[l],s=e.scales[2==e.mode?o.facets[1].scale:o.scale];return-1==i?s.min:1==i?s.max:3==s.distr?1==s.dir?s.min:s.max:0}function ht(e,l,t,n,i,o){return at(e,l,((e,l,s,r,u,a,f,c,h,d,p)=>{let m=e.pxRound;const g=0==r.ori?_t:bt;let x,w;1==r.dir*(0==r.ori?1:-1)?(x=t,w=n):(x=n,w=t);let _=m(a(l[x],r,d,c)),b=m(f(s[x],u,p,h)),v=m(a(l[w],r,d,c)),k=m(f(1==o?u.max:u.min,u,p,h)),y=new Path2D(i);return g(y,v,k),g(y,_,k),g(y,_,b),y}))}function dt(e,l,t,n,i,o){let s=null;if(e.length>0){s=new Path2D;const r=0==l?vt:kt;let u=t;for(let l=0;e.length>l;l++){let t=e[l];if(t[1]>t[0]){let e=t[0]-u;e>0&&r(s,u,n,e,n+o),u=t[1]}}let a=t+i-u,f=10;a>0&&r(s,u,n-f/2,a,n+o+f)}return s}function pt(e,l,t,n,i,o,s){let r=[],u=e.length;for(let a=1==i?t:n;a>=t&&n>=a;a+=i)if(null===l[a]){let f=a,c=a;if(1==i)for(;++a<=n&&null===l[a];)c=a;else for(;--a>=t&&null===l[a];)c=a;let h=o(e[f]),d=c==f?h:o(e[c]),p=f-i;h=s>0||0>p||p>=u?h:o(e[p]);let m=c+i;d=0>s||0>m||m>=u?d:o(e[m]),h>d||r.push([h,d])}return r}function mt(e){return 0==e?ge:1==e?ne:l=>ye(l,e)}function gt(e){let l=0==e?xt:wt,t=0==e?(e,l,t,n,i,o)=>{e.arcTo(l,t,n,i,o)}:(e,l,t,n,i,o)=>{e.arcTo(t,l,i,n,o)},n=0==e?(e,l,t,n,i)=>{e.rect(l,t,n,i)}:(e,l,t,n,i)=>{e.rect(t,l,i,n)};return(e,i,o,s,r,u=0,a=0)=>{0==u&&0==a?n(e,i,o,s,r):(u=oe(u,s/2,r/2),a=oe(a,s/2,r/2),l(e,i+u,o),t(e,i+s,o,i+s,o+r,u),t(e,i+s,o+r,i,o+r,a),t(e,i,o+r,i,o,a),t(e,i,o,i+s,o,u),e.closePath())}}const xt=(e,l,t)=>{e.moveTo(l,t)},wt=(e,l,t)=>{e.moveTo(t,l)},_t=(e,l,t)=>{e.lineTo(l,t)},bt=(e,l,t)=>{e.lineTo(t,l)},vt=gt(0),kt=gt(1),yt=(e,l,t,n,i,o)=>{e.arc(l,t,n,i,o)},Mt=(e,l,t,n,i,o)=>{e.arc(t,l,n,i,o)},St=(e,l,t,n,i,o,s)=>{e.bezierCurveTo(l,t,n,i,o,s)},Et=(e,l,t,n,i,o,s)=>{e.bezierCurveTo(t,l,i,n,s,o)};function Tt(){return(e,l,t,n,i)=>at(e,l,((l,o,s,r,u,a,f,c,h,d,p)=>{let m,g,{pxRound:x,points:w}=l;0==r.ori?(m=xt,g=yt):(m=wt,g=Mt);const _=Ee(w.width*y,3);let b=(w.size-w.width)/2*y,v=Ee(2*b,3),k=new Path2D,M=new Path2D,{left:S,top:E,width:T,height:z}=e.bbox;vt(M,S-v,E-v,T+2*v,z+2*v);const D=e=>{if(null!=s[e]){let l=x(a(o[e],r,d,c)),t=x(f(s[e],u,p,h));m(k,l+b,t),g(k,l,t,b,0,2*ee)}};if(i)i.forEach(D);else for(let e=t;n>=e;e++)D(e);return{stroke:_>0?k:null,fill:k,clip:M,flags:3}}))}function zt(e){return(l,t,n,i,o,s)=>{n!=i&&(o!=n&&s!=n&&e(l,t,n),o!=i&&s!=i&&e(l,t,i),e(l,t,s))}}const Dt=zt(_t),Pt=zt(bt);function At(e){const l=q(e?.alignGaps,0);return(e,t,n,i)=>at(e,t,((o,s,r,u,a,f,c,h,d,p,m)=>{let g,x,w=o.pxRound,_=e=>w(f(e,u,p,h)),b=e=>w(c(e,a,m,d));0==u.ori?(g=_t,x=Dt):(g=bt,x=Pt);const v=u.dir*(0==u.ori?1:-1),k={stroke:new Path2D,fill:null,clip:null,band:null,gaps:null,flags:1},y=k.stroke;let M,S,E,T=he,z=-he,D=_(s[1==v?n:i]),P=L(r,n,i,1*v),A=L(r,n,i,-1*v),W=_(s[P]),Y=_(s[A]),C=!1;for(let e=1==v?n:i;e>=n&&i>=e;e+=v){let l=_(s[e]),t=r[e];l==D?null!=t?(S=b(t),T==he&&(g(y,l,S),M=S),T=oe(S,T),z=se(S,z)):null===t&&(C=!0):(T!=he&&(x(y,D,T,z,M,S),E=D),null!=t?(S=b(t),g(y,l,S),T=z=M=S):(T=he,z=-he,null===t&&(C=!0)),D=l)}T!=he&&T!=z&&E!=D&&x(y,D,T,z,M,S);let[F,H]=ft(e,t);if(null!=o.fill||0!=F){let l=k.fill=new Path2D(y),n=b(o.fillTo(e,t,o.min,o.max,F));g(l,Y,n),g(l,W,n)}if(!o.spanGaps){let a=[];C&&a.push(...pt(s,r,n,i,v,_,l)),k.gaps=a=o.gaps(e,t,n,i,a),k.clip=dt(a,u.ori,h,d,p,m)}return 0!=H&&(k.band=2==H?[ht(e,t,n,i,y,-1),ht(e,t,n,i,y,1)]:ht(e,t,n,i,y,H)),k}))}function Wt(e,l,t,n,i,o,s=he){if(e.length>1){let r=null;for(let u=0,a=1/0;e.length>u;u++)if(void 0!==l[u]){if(null!=r){let l=le(e[u]-e[r]);a>l&&(a=l,s=le(t(e[u],n,i,o)-t(e[r],n,i,o)))}r=u}}return s}function Yt(e,l,t,n,i){const o=e.length;if(2>o)return null;const s=new Path2D;if(t(s,e[0],l[0]),2==o)n(s,e[1],l[1]);else{let t=Array(o),n=Array(o-1),r=Array(o-1),u=Array(o-1);for(let t=0;o-1>t;t++)r[t]=l[t+1]-l[t],u[t]=e[t+1]-e[t],n[t]=r[t]/u[t];t[0]=n[0];for(let e=1;o-1>e;e++)0===n[e]||0===n[e-1]||n[e-1]>0!=n[e]>0?t[e]=0:(t[e]=3*(u[e-1]+u[e])/((2*u[e]+u[e-1])/n[e-1]+(u[e]+2*u[e-1])/n[e]),isFinite(t[e])||(t[e]=0));t[o-1]=n[o-2];for(let n=0;o-1>n;n++)i(s,e[n]+u[n]/3,l[n]+t[n]*u[n]/3,e[n+1]-u[n]/3,l[n+1]-t[n+1]*u[n]/3,e[n+1],l[n+1])}return s}const Ct=new Set;function Ft(){for(let e of Ct)e.syncRect(!0)}_&&(G("resize",v,Ft),G("scroll",v,Ft,!0),G(x,v,(()=>{Kt.pxRatio=y})));const Ht=At(),Rt=Tt();function Gt(e,l,t,n){return(n?[e[0],e[1]].concat(e.slice(2)):[e[0]].concat(e.slice(1))).map(((e,n)=>It(e,n,l,t)))}function It(e,l,t,n){return Le({},0==l?t:n,e)}function Ot(e,l,t){return null==l?We:[l,t]}const Lt=Ot;function Nt(e,l,t){return null==l?We:J(l,t,U,!0)}function jt(e,l,t,n){return null==l?We:N(l,t,e.scales[n].log,!1)}const Ut=jt;function Bt(e,l,t,n){return null==l?We:j(l,t,e.scales[n].log,!1)}const Vt=Bt;function $t(e,l,t,n,i){let o=se(de(e),de(l)),s=l-e,r=O(i/n*s,t);do{let e=t[r],l=n*e/s;if(l>=i&&17>=o+(5>e?Te.get(e):0))return[e,l]}while(++r<t.length);return[0,0]}function Jt(e){let l,t;return[e=e.replace(/(\d+)px/,((e,n)=>(l=ne((t=+n)*y))+"px")),l,t]}function qt(e){e.show&&[e.font,e.labelFont].forEach((e=>{let l=Ee(e[2]*y,1);e[0]=e[0].replace(/[0-9.]+px/,l+"px"),e[1]=l}))}function Kt(u,g,_){const k={mode:q(u.mode,1)},M=k.mode;function P(e,l){return((3==l.distr?ae(e>0?e:l.clamp(k,e,l.min,l.max,l.key)):4==l.distr?ce(e,l.asinh):100==l.distr?l.fwd(e):e)-l._min)/(l._max-l._min)}function W(e,l,t,n){let i=P(e,l);return n+t*(-1==l.dir?1-i:i)}function C(e,l,t,n){let i=P(e,l);return n+t*(-1==l.dir?i:1-i)}function H(e,l,t,n){return 0==l.ori?W(e,l,t,n):C(e,l,t,n)}k.valToPosH=W,k.valToPosV=C;let R=!1;k.status=0;const L=k.root=D("uplot");null!=u.id&&(L.id=u.id),S(L,u.class),u.title&&(D("u-title",L).textContent=u.title);const V=z("canvas"),$=k.ctx=V.getContext("2d"),K=D("u-wrap",L);G("click",K,(e=>{e.target===Z&&(Hn!=Wn||Rn!=Yn)&&Vn.click(k,e)}),!0);const X=k.under=D("u-under",K);K.appendChild(V);const Z=k.over=D("u-over",K),te=+q((u=Oe(u)).pxAlign,1),ue=mt(te);(u.plugins||[]).forEach((e=>{e.opts&&(u=e.opts(k,u)||u)}));const fe=u.ms||.001,de=k.series=1==M?Gt(u.series||[],Ol,nt,!1):function(e,l){return e.map(((e,t)=>0==t?{}:Le({},l,e)))}(u.series||[null],tt),ge=k.axes=Gt(u.axes||[],Il,Ql,!0),ve=k.scales={},ke=k.bands=u.bands||[];ke.forEach((e=>{e.fill=me(e.fill||null),e.dir=q(e.dir,-1)}));const Me=2==M?de[1].facets[0].scale:de[0].scale,Se={axes:function(){for(let e=0;ge.length>e;e++){let l=ge[e];if(!l.show||!l._show)continue;let t,n,u=l.side,a=u%2,f=l.stroke(k,e),c=0==u||3==u?-1:1;if(l.label){let e=ne((l._lpos+l.labelGap*c)*y);dn(l.labelFont[0],f,"center",2==u?i:o),$.save(),1==a?(t=n=0,$.translate(e,ne($l+ql/2)),$.rotate((3==u?-ee:ee)/2)):(t=ne(Vl+Jl/2),n=e),$.fillText(l.label,t,n),$.restore()}let[h,d]=l._found;if(0==d)continue;let p=ve[l.scale],m=0==a?Jl:ql,g=0==a?Vl:$l,x=ne(l.gap*y),w=l._splits,_=2==p.distr?w.map((e=>un[e])):w,b=2==p.distr?un[w[1]]-un[w[0]]:h,v=l.ticks,M=l.border,S=v.show?ne(v.size*y):0,E=l._rotate*-ee/180,T=ue(l._pos*y),z=T+(S+x)*c;n=0==a?z:0,t=1==a?z:0,dn(l.font[0],f,1==l.align?s:2==l.align?r:E>0?s:0>E?r:0==a?"center":3==u?r:s,E||1==a?"middle":2==u?i:o);let D=l.font[1]*l.lineGap,P=w.map((e=>ue(H(e,p,m,g)))),A=l._values;for(let e=0;A.length>e;e++){let l=A[e];if(null!=l){0==a?t=P[e]:n=P[e],l=""+l;let i=-1==l.indexOf("\n")?[l]:l.split(/\n/gm);for(let e=0;i.length>e;e++){let l=i[e];E?($.save(),$.translate(t,n+e*D),$.rotate(E),$.fillText(l,0,0),$.restore()):$.fillText(l,t,n+e*D)}}}v.show&&kn(P,v.filter(k,_,e,d,b),a,u,T,S,Ee(v.width*y,3),v.stroke(k,e),v.dash,v.cap);let W=l.grid;W.show&&kn(P,W.filter(k,_,e,d,b),a,0==a?2:1,0==a?$l:Vl,0==a?ql:Jl,Ee(W.width*y,3),W.stroke(k,e),W.dash,W.cap),M.show&&kn([T],[1],0==a?1:0,0==a?1:2,1==a?$l:Vl,1==a?ql:Jl,Ee(M.width*y,3),M.stroke(k,e),M.dash,M.cap)}zi("drawAxes")},series:function(){Wt>0&&(de.forEach(((e,l)=>{if(l>0&&e.show&&(gn(l,!1),gn(l,!0),null==e._paths)){rn!=e.alpha&&($.globalAlpha=rn=e.alpha);let t=2==M?[0,g[l][0].length-1]:function(e){let l=pe(Yt-1,0,Wt-1),t=pe(Ft+1,0,Wt-1);for(;null==e[l]&&l>0;)l--;for(;null==e[t]&&Wt-1>t;)t++;return[l,t]}(g[l]);e._paths=e.paths(k,l,t[0],t[1]),1!=rn&&($.globalAlpha=rn=1)}})),de.forEach(((e,l)=>{if(l>0&&e.show){rn!=e.alpha&&($.globalAlpha=rn=e.alpha),null!=e._paths&&xn(l,!1);{let t=null!=e._paths?e._paths.gaps:null,n=e.points.show(k,l,Yt,Ft,t),i=e.points.filter(k,l,n,t);(n||i)&&(e.points._paths=e.points.paths(k,l,Yt,Ft,i),xn(l,!0))}1!=rn&&($.globalAlpha=rn=1),zi("drawSeries",l)}})))}},De=(u.drawOrder||["axes","series"]).map((e=>Se[e]));function Ce(e){let l=ve[e];if(null==l){let t=(u.scales||Pe)[e]||Pe;if(null!=t.from)Ce(t.from),ve[e]=Le({},ve[t.from],t,{key:e});else{l=ve[e]=Le({},e==Me?ot:st,t),l.key=e;let n=l.time,i=l.range,o=Ye(i);if((e!=Me||2==M&&!n)&&(!o||null!=i[0]&&null!=i[1]||(i={min:null==i[0]?B:{mode:1,hard:i[0],soft:i[0]},max:null==i[1]?B:{mode:1,hard:i[1],soft:i[1]}},o=!1),!o&&He(i))){let e=i;i=(l,t,n)=>null==t?We:J(t,n,e)}l.range=me(i||(n?Lt:e==Me?3==l.distr?Ut:4==l.distr?Vt:Ot:3==l.distr?jt:4==l.distr?Bt:Nt)),l.auto=me(!o&&l.auto),l.clamp=me(l.clamp||it),l._min=l._max=null}}}Ce("x"),Ce("y"),1==M&&de.forEach((e=>{Ce(e.scale)})),ge.forEach((e=>{Ce(e.scale)}));for(let e in u.scales)Ce(e);const Ge=ve[Me],Ie=Ge.distr;let Ne,Ue;0==Ge.ori?(S(L,"u-hz"),Ne=W,Ue=C):(S(L,"u-vt"),Ne=C,Ue=W);const Be={};for(let e in ve){let l=ve[e];null==l.min&&null==l.max||(Be[e]={min:l.min,max:l.max},l.min=l.max=null)}const Ve=u.tzDate||(e=>new Date(ne(e/fe))),$e=u.fmtDate||Ze,Je=1==fe?_l(Ve):kl(Ve),qe=Ml(Ve,yl(1==fe?wl:vl,$e)),Ke=Tl(Ve,El("{YYYY}-{MM}-{DD} {h}:{mm}{aa}",$e)),Xe=[],Qe=k.legend=Le({},zl,u.legend),el=Qe.show,ll=Qe.markers;let tl,nl,sl;Qe.idxs=Xe,ll.width=me(ll.width),ll.dash=me(ll.dash),ll.stroke=me(ll.stroke),ll.fill=me(ll.fill);let rl,ul=[],al=[],fl=!1,cl={};if(Qe.live){const e=de[1]?de[1].values:null;fl=null!=e,rl=fl?e(k,1,0):{_:0};for(let e in rl)cl[e]=w}if(el)if(tl=z("table","u-legend",L),sl=z("tbody",null,tl),Qe.mount(k,tl),fl){nl=z("thead",null,tl,sl);let e=z("tr",null,nl);for(var hl in z("th",null,e),rl)z("th",l,e).textContent=hl}else S(tl,"u-inline"),Qe.live&&S(tl,"u-live");const dl={show:!0},pl={show:!1},ml=new Map;function gl(e,l,t,n=!0){const i=ml.get(l)||{},o=xt.bind[e](k,l,t,n);o&&(G(e,l,i[e]=o),ml.set(l,i))}function Sl(e,l){const t=ml.get(l)||{};for(let n in t)null!=e&&n!=e||(I(n,l,t[n]),delete t[n]);null==e&&ml.delete(l)}let Dl=0,Pl=0,Al=0,Yl=0,Cl=0,Fl=0,Hl=Cl,Rl=Fl,Gl=Al,Bl=Yl,Vl=0,$l=0,Jl=0,ql=0;k.bbox={};let et=!1,lt=!1,rt=!1,at=!1,ft=!1,ht=!1;function dt(e,l,t){(t||e!=k.width||l!=k.height)&&pt(e,l),Sn(!1),rt=!0,lt=!0,Nn()}function pt(e,l){k.width=Dl=Al=e,k.height=Pl=Yl=l,Cl=Fl=0,function(){let e=!1,l=!1,t=!1,n=!1;ge.forEach((i=>{if(i.show&&i._show){let{side:o,_size:s}=i,r=s+(null!=i.label?i.labelSize:0);r>0&&(o%2?(Al-=r,3==o?(Cl+=r,n=!0):t=!0):(Yl-=r,0==o?(Fl+=r,e=!0):l=!0))}})),zt[0]=e,zt[1]=t,zt[2]=l,zt[3]=n,Al-=At[1]+At[3],Cl+=At[3],Yl-=At[2]+At[0],Fl+=At[0]}(),function(){let e=Cl+Al,l=Fl+Yl,t=Cl,n=Fl;function i(i,o){switch(i){case 1:return e+=o,e-o;case 2:return l+=o,l-o;case 3:return t-=o,t+o;case 0:return n-=o,n+o}}ge.forEach((e=>{if(e.show&&e._show){let l=e.side;e._pos=i(l,e._size),null!=e.label&&(e._lpos=i(l,e.labelSize))}}))}();let t=k.bbox;Vl=t.left=ye(Cl*y,.5),$l=t.top=ye(Fl*y,.5),Jl=t.width=ye(Al*y,.5),ql=t.height=ye(Yl*y,.5)}const gt=3;k.setSize=function({width:e,height:l}){dt(e,l)};const xt=k.cursor=Le({},Wl,{drag:{y:2==M}},u.cursor);if(null==xt.dataIdx){let e=xt.hover,l=e.skip=new Set(e.skip??[]);l.add(void 0);let t=e.prox=me(e.prox),n=e.bias??=0;xt.dataIdx=(e,i,o,s)=>{if(0==i)return o;let r=o,u=t(e,i,o,s)??he,a=u>=0&&he>u,f=0==Ge.ori?Al:Yl,c=xt.left,h=g[0],d=g[i];if(l.has(d[o])){r=null;let e,t=null,i=null;if(0==n||-1==n)for(e=o;null==t&&e-- >0;)l.has(d[e])||(t=e);if(0==n||1==n)for(e=o;null==i&&e++<d.length;)l.has(d[e])||(i=e);if(null!=t||null!=i)if(a){let e=c-(null==t?-1/0:Ne(h[t],Ge,f,0)),l=(null==i?1/0:Ne(h[i],Ge,f,0))-c;e>l?l>u||(r=i):e>u||(r=t)}else r=null==i?t:null==t||o-t>i-o?i:t}else a&&le(c-Ne(h[o],Ge,f,0))>u&&(r=null);return r}}const wt=e=>{xt.event=e};xt.idxs=Xe,xt._lock=!1;let _t=xt.points;_t.show=me(_t.show),_t.size=me(_t.size),_t.stroke=me(_t.stroke),_t.width=me(_t.width),_t.fill=me(_t.fill);const bt=k.focus=Le({},u.focus||{alpha:.3},xt.focus),vt=bt.prox>=0,kt=vt&&_t.one;let yt=[],Mt=[],St=[];function Et(e,l){let t=_t.show(k,l);if(t)return S(t,"u-cursor-pt"),S(t,e.class),A(t,-10,-10,Al,Yl),Z.insertBefore(t,yt[l]),t}function Tt(t,n){if(1==M||n>0){let e=1==M&&ve[t.scale].time,l=t.value;t.value=e?Fe(l)?Tl(Ve,El(l,$e)):l||Ke:l||Zl,t.label=t.label||(e?"Time":"Value")}if(kt||n>0){t.width=null==t.width?1:t.width,t.paths=t.paths||Ht||we,t.fillTo=me(t.fillTo||ct),t.pxAlign=+q(t.pxAlign,te),t.pxRound=mt(t.pxAlign),t.stroke=me(t.stroke||null),t.fill=me(t.fill||null),t._stroke=t._fill=t._paths=t._focus=null;let e=function(e){return Ee(1*(3+2*(e||1)),3)}(se(1,t.width)),l=t.points=Le({},{size:e,width:se(1,.2*e),stroke:t.stroke,space:2*e,paths:Rt,_stroke:null,_fill:null},t.points);l.show=me(l.show),l.filter=me(l.filter),l.fill=me(l.fill),l.stroke=me(l.stroke),l.paths=me(l.paths),l.pxAlign=t.pxAlign}if(el){let i=function(t,n){if(0==n&&(fl||!Qe.live||2==M))return We;let i=[],o=z("tr","u-series",sl,sl.childNodes[n]);S(o,t.class),t.show||S(o,e);let s=z("th",null,o);if(ll.show){let e=D("u-marker",s);if(n>0){let l=ll.width(k,n);l&&(e.style.border=l+"px "+ll.dash(k,n)+" "+ll.stroke(k,n)),e.style.background=ll.fill(k,n)}}let r=D(l,s);for(var u in r.textContent=t.label,n>0&&(ll.show||(r.style.color=t.width>0?ll.stroke(k,n):ll.fill(k,n)),gl("click",s,(e=>{if(xt._lock)return;wt(e);let l=de.indexOf(t);if((e.ctrlKey||e.metaKey)!=Qe.isolate){let e=de.some(((e,t)=>t>0&&t!=l&&e.show));de.forEach(((t,n)=>{n>0&&Qn(n,e?n==l?dl:pl:dl,!0,Pi.setSeries)}))}else Qn(l,{show:!t.show},!0,Pi.setSeries)}),!1),vt&&gl(d,s,(e=>{xt._lock||(wt(e),Qn(de.indexOf(t),ni,!0,Pi.setSeries))}),!1)),rl){let e=z("td","u-value",o);e.textContent="--",i.push(e)}return[o,i]}(t,n);ul.splice(n,0,i[0]),al.splice(n,0,i[1]),Qe.values.push(null)}if(xt.show){Xe.splice(n,0,null);let e=null;kt?0==n&&(e=Et(t,n)):n>0&&(e=Et(t,n)),yt.splice(n,0,e),Mt.splice(n,0,0),St.splice(n,0,0)}zi("addSeries",n)}k.addSeries=function(e,l){l=null==l?de.length:l,e=1==M?It(e,l,Ol,nt):It(e,l,{},tt),de.splice(l,0,e),Tt(de[l],l)},k.delSeries=function(e){if(de.splice(e,1),el){Qe.values.splice(e,1),al.splice(e,1);let l=ul.splice(e,1)[0];Sl(null,l.firstChild),l.remove()}xt.show&&(Xe.splice(e,1),yt.splice(e,1)[0].remove(),Mt.splice(e,1),St.splice(e,1)),zi("delSeries",e)};const zt=[!1,!1,!1,!1];function Dt(e,l,t){let[n,i,o,s]=t,r=l%2,u=0;return 0==r&&(s||i)&&(u=0==l&&!n||2==l&&!o?ne(Il.size/3):0),1==r&&(n||o)&&(u=1==l&&!i||3==l&&!s?ne(Ql.size/2):0),u}const Pt=k.padding=(u.padding||[Dt,Dt,Dt,Dt]).map((e=>me(q(e,Dt)))),At=k._padding=Pt.map(((e,l)=>e(k,l,zt,0)));let Wt,Yt=null,Ft=null;const Kt=1==M?de[0].idxs:null;let Xt,Zt,Qt,en,ln,tn,nn,on,sn,rn,un=null,an=!1;function fn(e,l){if(k.data=k._data=g=null==e?[]:e,2==M){Wt=0;for(let e=1;de.length>e;e++)Wt+=g[e][0].length}else{0==g.length&&(k.data=k._data=g=[[]]),un=g[0],Wt=un.length;let e=g;if(2==Ie){e=g.slice();let l=e[0]=Array(Wt);for(let e=0;Wt>e;e++)l[e]=e}k._data=g=e}if(Sn(!0),zi("setData"),2==Ie&&(rt=!0),!1!==l){let e=Ge;e.auto(k,an)?cn():Zn(Me,e.min,e.max),at=at||xt.left>=0,ht=!0,Nn()}}function cn(){let e,l;an=!0,1==M&&(Wt>0?(Yt=Kt[0]=0,Ft=Kt[1]=Wt-1,e=g[0][Yt],l=g[0][Ft],2==Ie?(e=Yt,l=Ft):e==l&&(3==Ie?[e,l]=N(e,e,Ge.log,!1):4==Ie?[e,l]=j(e,e,Ge.log,!1):Ge.time?l=e+ne(86400/fe):[e,l]=J(e,l,U,!0))):(Yt=Kt[0]=e=null,Ft=Kt[1]=l=null)),Zn(Me,e,l)}function hn(e,l,t,n,i,o){e??=a,t??=Ae,n??="butt",i??=a,o??="round",e!=Xt&&($.strokeStyle=Xt=e),i!=Zt&&($.fillStyle=Zt=i),l!=Qt&&($.lineWidth=Qt=l),o!=ln&&($.lineJoin=ln=o),n!=tn&&($.lineCap=tn=n),t!=en&&$.setLineDash(en=t)}function dn(e,l,t,n){l!=Zt&&($.fillStyle=Zt=l),e!=nn&&($.font=nn=e),t!=on&&($.textAlign=on=t),n!=sn&&($.textBaseline=sn=n)}function pn(e,l,t,n,i=0){if(n.length>0&&e.auto(k,an)&&(null==l||null==l.min)){let l=q(Yt,0),o=q(Ft,n.length-1),s=null==t.min?3==e.distr?function(e,l,t){let n=he,i=-he;for(let o=l;t>=o;o++){let l=e[o];null!=l&&l>0&&(n>l&&(n=l),l>i&&(i=l))}return[n,i]}(n,l,o):function(e,l,t,n){let i=he,o=-he;if(1==n)i=e[l],o=e[t];else if(-1==n)i=e[t],o=e[l];else for(let n=l;t>=n;n++){let l=e[n];null!=l&&(i>l&&(i=l),l>o&&(o=l))}return[i,o]}(n,l,o,i):[t.min,t.max];e.min=oe(e.min,t.min=s[0]),e.max=se(e.max,t.max=s[1])}}k.setData=fn;const mn={min:null,max:null};function gn(e,l){let t=l?de[e].points:de[e];t._stroke=t.stroke(k,e),t._fill=t.fill(k,e)}function xn(e,l){let t=l?de[e].points:de[e],{stroke:n,fill:i,clip:o,flags:s,_stroke:r=t._stroke,_fill:u=t._fill,_width:a=t.width}=t._paths;a=Ee(a*y,3);let f=null,c=a%2/2;l&&null==u&&(u=a>0?"#fff":r);let h=1==t.pxAlign&&c>0;if(h&&$.translate(c,c),!l){let e=Vl-a/2,l=$l-a/2,t=Jl+a,n=ql+a;f=new Path2D,f.rect(e,l,t,n)}l?_n(r,a,t.dash,t.cap,u,n,i,s,o):function(e,l,t,n,i,o,s,r,u,a,f){let c=!1;0!=u&&ke.forEach(((h,d)=>{if(h.series[0]==e){let e,p=de[h.series[1]],m=g[h.series[1]],x=(p._paths||Pe).band;Ye(x)&&(x=1==h.dir?x[0]:x[1]);let w=null;p.show&&x&&function(e,l,t){for(l=q(l,0),t=q(t,e.length-1);t>=l;){if(null!=e[l])return!0;l++}return!1}(m,Yt,Ft)?(w=h.fill(k,d)||o,e=p._paths.clip):x=null,_n(l,t,n,i,w,s,r,u,a,f,e,x),c=!0}})),c||_n(l,t,n,i,o,s,r,u,a,f)}(e,r,a,t.dash,t.cap,u,n,i,s,f,o),h&&$.translate(-c,-c)}const wn=3;function _n(e,l,t,n,i,o,s,r,u,a,f,c){hn(e,l,t,n,i),(u||a||c)&&($.save(),u&&$.clip(u),a&&$.clip(a)),c?(r&wn)==wn?($.clip(c),f&&$.clip(f),vn(i,s),bn(e,o,l)):2&r?(vn(i,s),$.clip(c),bn(e,o,l)):1&r&&($.save(),$.clip(c),f&&$.clip(f),vn(i,s),$.restore(),bn(e,o,l)):(vn(i,s),bn(e,o,l)),(u||a||c)&&$.restore()}function bn(e,l,t){t>0&&(l instanceof Map?l.forEach(((e,l)=>{$.strokeStyle=Xt=l,$.stroke(e)})):null!=l&&e&&$.stroke(l))}function vn(e,l){l instanceof Map?l.forEach(((e,l)=>{$.fillStyle=Zt=l,$.fill(e)})):null!=l&&e&&$.fill(l)}function kn(e,l,t,n,i,o,s,r,u,a){let f=s%2/2;1==te&&$.translate(f,f),hn(r,s,u,a,r),$.beginPath();let c,h,d,p,m=i+(0==n||3==n?-o:o);0==t?(h=i,p=m):(c=i,d=m);for(let n=0;e.length>n;n++)null!=l[n]&&(0==t?c=d=e[n]:h=p=e[n],$.moveTo(c,h),$.lineTo(d,p));$.stroke(),1==te&&$.translate(-f,-f)}function yn(e){let l=!0;return ge.forEach(((t,n)=>{if(!t.show)return;let i=ve[t.scale];if(null==i.min)return void(t._show&&(l=!1,t._show=!1,Sn(!1)));t._show||(l=!1,t._show=!0,Sn(!1));let o=t.side,s=o%2,{min:r,max:u}=i,[a,f]=function(e,l,t,n){let i,o=ge[e];if(n>0){let s=o._space=o.space(k,e,l,t,n);i=$t(l,t,o._incrs=o.incrs(k,e,l,t,n,s),n,s)}else i=[0,0];return o._found=i}(n,r,u,0==s?Al:Yl);if(0==f)return;let c=t._splits=t.splits(k,n,r,u,a,f,2==i.distr),h=2==i.distr?c.map((e=>un[e])):c,d=2==i.distr?un[c[1]]-un[c[0]]:a,p=t._values=t.values(k,t.filter(k,h,n,f,d),n,f,d);t._rotate=2==o?t.rotate(k,p,n,f):0;let m=t._size;t._size=ie(t.size(k,p,n,e)),null!=m&&t._size!=m&&(l=!1)})),l}function Mn(e){let l=!0;return Pt.forEach(((t,n)=>{let i=t(k,n,zt,e);i!=At[n]&&(l=!1),At[n]=i})),l}function Sn(e){de.forEach(((l,t)=>{t>0&&(l._paths=null,e&&(1==M?(l.min=null,l.max=null):l.facets.forEach((e=>{e.min=null,e.max=null}))))}))}let En,Tn,zn,Dn,Pn,An,Wn,Yn,Cn,Fn,Hn,Rn,Gn=!1,In=!1,On=[];function Ln(){In=!1;for(let e=0;On.length>e;e++)zi(...On[e]);On.length=0}function Nn(){Gn||(je(jn),Gn=!0)}function jn(){if(et&&(function(){for(let e in ve){let l=ve[e];null==Be[e]&&(null==l.min||null!=Be[Me]&&l.auto(k,an))&&(Be[e]=mn)}for(let e in ve){let l=ve[e];null==Be[e]&&null!=l.from&&null!=Be[l.from]&&(Be[e]=mn)}null!=Be[Me]&&Sn(!0);let e={};for(let l in Be){let t=Be[l];if(null!=t){let n=e[l]=Oe(ve[l],Re);if(null!=t.min)Le(n,t);else if(l!=Me||2==M)if(0==Wt&&null==n.from){let e=n.range(k,null,null,l);n.min=e[0],n.max=e[1]}else n.min=he,n.max=-he}}if(Wt>0){de.forEach(((l,t)=>{if(1==M){let n=l.scale,i=Be[n];if(null==i)return;let o=e[n];if(0==t){let e=o.range(k,o.min,o.max,n);o.min=e[0],o.max=e[1],Yt=O(o.min,g[0]),Ft=O(o.max,g[0]),Ft-Yt>1&&(o.min>g[0][Yt]&&Yt++,g[0][Ft]>o.max&&Ft--),l.min=un[Yt],l.max=un[Ft]}else l.show&&l.auto&&pn(o,i,l,g[t],l.sorted);l.idxs[0]=Yt,l.idxs[1]=Ft}else if(t>0&&l.show&&l.auto){let[n,i]=l.facets,o=n.scale,s=i.scale,[r,u]=g[t],a=e[o],f=e[s];null!=a&&pn(a,Be[o],n,r,n.sorted),null!=f&&pn(f,Be[s],i,u,i.sorted),l.min=i.min,l.max=i.max}}));for(let l in e){let t=e[l],n=Be[l];if(null==t.from&&(null==n||null==n.min)){let e=t.range(k,t.min==he?null:t.min,t.max==-he?null:t.max,l);t.min=e[0],t.max=e[1]}}}for(let l in e){let t=e[l];if(null!=t.from){let n=e[t.from];if(null==n.min)t.min=t.max=null;else{let e=t.range(k,n.min,n.max,l);t.min=e[0],t.max=e[1]}}}let l={},t=!1;for(let n in e){let i=e[n],o=ve[n];if(o.min!=i.min||o.max!=i.max){o.min=i.min,o.max=i.max;let e=o.distr;o._min=3==e?ae(o.min):4==e?ce(o.min,o.asinh):100==e?o.fwd(o.min):o.min,o._max=3==e?ae(o.max):4==e?ce(o.max,o.asinh):100==e?o.fwd(o.max):o.max,l[n]=t=!0}}if(t){de.forEach(((e,t)=>{2==M?t>0&&l.y&&(e._paths=null):l[e.scale]&&(e._paths=null)}));for(let e in l)rt=!0,zi("setScale",e);xt.show&&xt.left>=0&&(at=ht=!0)}for(let e in Be)Be[e]=null}(),et=!1),rt&&(function(){let e=!1,l=0;for(;!e;){l++;let t=yn(l),n=Mn(l);e=l==gt||t&&n,e||(pt(k.width,k.height),lt=!0)}}(),rt=!1),lt){if(T(X,s,Cl),T(X,i,Fl),T(X,t,Al),T(X,n,Yl),T(Z,s,Cl),T(Z,i,Fl),T(Z,t,Al),T(Z,n,Yl),T(K,t,Dl),T(K,n,Pl),V.width=ne(Dl*y),V.height=ne(Pl*y),ge.forEach((({_el:l,_show:t,_size:n,_pos:i,side:o})=>{if(null!=l)if(t){let t=o%2==1;T(l,t?"left":"top",i-(3===o||0===o?n:0)),T(l,t?"width":"height",n),T(l,t?"top":"left",t?Fl:Cl),T(l,t?"height":"width",t?Yl:Al),E(l,e)}else S(l,e)})),Xt=Zt=Qt=ln=tn=nn=on=sn=en=null,rn=1,di(!0),Cl!=Hl||Fl!=Rl||Al!=Gl||Yl!=Bl){Sn(!1);let e=Al/Gl,l=Yl/Bl;if(xt.show&&!at&&xt.left>=0){xt.left*=e,xt.top*=l,zn&&A(zn,ne(xt.left),0,Al,Yl),Dn&&A(Dn,0,ne(xt.top),Al,Yl);for(let t=0;yt.length>t;t++){let n=yt[t];null!=n&&(Mt[t]*=e,St[t]*=l,A(n,ie(Mt[t]),ie(St[t]),Al,Yl))}}if(qn.show&&!ft&&qn.left>=0&&qn.width>0){qn.left*=e,qn.width*=e,qn.top*=l,qn.height*=l;for(let e in gi)T(Kn,e,qn[e])}Hl=Cl,Rl=Fl,Gl=Al,Bl=Yl}zi("setSize"),lt=!1}Dl>0&&Pl>0&&($.clearRect(0,0,V.width,V.height),zi("drawClear"),De.forEach((e=>e())),zi("draw")),qn.show&&ft&&(Xn(qn),ft=!1),xt.show&&at&&(ci(null,!0,!1),at=!1),Qe.show&&Qe.live&&ht&&(ai(),ht=!1),R||(R=!0,k.status=1,zi("ready")),an=!1,Gn=!1}function Un(e,l){let t=ve[e];if(null==t.from){if(0==Wt){let n=t.range(k,l.min,l.max,e);l.min=n[0],l.max=n[1]}if(l.min>l.max){let e=l.min;l.min=l.max,l.max=e}if(Wt>1&&null!=l.min&&null!=l.max&&1e-16>l.max-l.min)return;e==Me&&2==t.distr&&Wt>0&&(l.min=O(l.min,g[0]),l.max=O(l.max,g[0]),l.min==l.max&&l.max++),Be[e]=l,et=!0,Nn()}}k.batch=function(e,l=!1){Gn=!0,In=l,e(k),jn(),l&&On.length>0&&queueMicrotask(Ln)},k.redraw=(e,l)=>{rt=l||!1,!1!==e?Zn(Me,Ge.min,Ge.max):Nn()},k.setScale=Un;let Bn=!1;const Vn=xt.drag;let $n=Vn.x,Jn=Vn.y;xt.show&&(xt.x&&(En=D("u-cursor-x",Z)),xt.y&&(Tn=D("u-cursor-y",Z)),0==Ge.ori?(zn=En,Dn=Tn):(zn=Tn,Dn=En),Hn=xt.left,Rn=xt.top);const qn=k.select=Le({show:!0,over:!0,left:0,width:0,top:0,height:0},u.select),Kn=qn.show?D("u-select",qn.over?Z:X):null;function Xn(e,l){if(qn.show){for(let l in e)qn[l]=e[l],l in gi&&T(Kn,l,e[l]);!1!==l&&zi("setSelect")}}function Zn(e,l,t){Un(e,{min:l,max:t})}function Qn(l,t,n,i){null!=t.focus&&function(e){if(e!=ti){let l=null==e,t=1!=bt.alpha;de.forEach(((n,i)=>{if(1==M||i>0){let o=l||0==i||i==e;n._focus=l?null:o,t&&function(e,l){de[e].alpha=l,xt.show&&yt[e]&&(yt[e].style.opacity=l),el&&ul[e]&&(ul[e].style.opacity=l)}(i,o?1:bt.alpha)}})),ti=e,t&&Nn()}}(l),null!=t.show&&de.forEach(((n,i)=>{0>=i||l!=i&&null!=l||(n.show=t.show,function(l){let t=el?ul[l]:null;de[l].show?t&&E(t,e):(t&&S(t,e),A(kt?yt[0]:yt[l],-10,-10,Al,Yl))}(i),2==M?(Zn(n.facets[0].scale,null,null),Zn(n.facets[1].scale,null,null)):Zn(n.scale,null,null),Nn())})),!1!==n&&zi("setSeries",l,t),i&&Yi("setSeries",k,l,t)}let ei,li,ti;k.setSelect=Xn,k.setSeries=Qn,k.addBand=function(e,l){e.fill=me(e.fill||null),e.dir=q(e.dir,-1),ke.splice(l=null==l?ke.length:l,0,e)},k.setBand=function(e,l){Le(ke[e],l)},k.delBand=function(e){null==e?ke.length=0:ke.splice(e,1)};const ni={focus:!0};function ii(e,l,t){let n=ve[l];t&&(e=e/y-(1==n.ori?Fl:Cl));let i=Al;1==n.ori&&(i=Yl,e=i-e),-1==n.dir&&(e=i-e);let o=n._min,s=o+e/i*(n._max-o),r=n.distr;return 3==r?re(10,s):4==r?((e,l=1)=>Q.sinh(e)*l)(s,n.asinh):100==r?n.bwd(s):s}function oi(e,l){T(Kn,s,qn.left=e),T(Kn,t,qn.width=l)}function si(e,l){T(Kn,i,qn.top=e),T(Kn,n,qn.height=l)}el&&vt&&gl(p,tl,(e=>{xt._lock||(wt(e),null!=ti&&Qn(null,ni,!0,Pi.setSeries))})),k.valToIdx=e=>O(e,g[0]),k.posToIdx=function(e,l){return O(ii(e,Me,l),g[0],Yt,Ft)},k.posToVal=ii,k.valToPos=(e,l,t)=>0==ve[l].ori?W(e,ve[l],t?Jl:Al,t?Vl:0):C(e,ve[l],t?ql:Yl,t?$l:0),k.setCursor=(e,l,t)=>{Hn=e.left,Rn=e.top,ci(null,l,t)};let ri=0==Ge.ori?oi:si,ui=1==Ge.ori?oi:si;function ai(e,l){if(null!=e&&(e.idxs?e.idxs.forEach(((e,l)=>{Xe[l]=e})):(e=>void 0===e)(e.idx)||Xe.fill(e.idx),Qe.idx=Xe[0]),el&&Qe.live){for(let e=0;de.length>e;e++)(e>0||1==M&&!fl)&&fi(e,Xe[e]);!function(){if(el&&Qe.live)for(let e=2==M?1:0;de.length>e;e++){if(0==e&&fl)continue;let l=Qe.values[e],t=0;for(let n in l)al[e][t++].firstChild.nodeValue=l[n]}}()}ht=!1,!1!==l&&zi("setLegend")}function fi(e,l){let t,n=de[e],i=0==e&&2==Ie?un:g[e];fl?t=n.values(k,e,l)??cl:(t=n.value(k,null==l?null:i[l],e,l),t=null==t?cl:{_:t}),Qe.values[e]=t}function ci(e,l,t){let n;Cn=Hn,Fn=Rn,[Hn,Rn]=xt.move(k,Hn,Rn),xt.left=Hn,xt.top=Rn,xt.show&&(zn&&A(zn,ne(Hn),0,Al,Yl),Dn&&A(Dn,0,ne(Rn),Al,Yl)),ei=he,li=null;let i=0==Ge.ori?Al:Yl,o=1==Ge.ori?Al:Yl;if(0>Hn||0==Wt||Yt>Ft){n=xt.idx=null;for(let e=0;de.length>e;e++){let l=yt[e];null!=l&&A(l,-10,-10,Al,Yl)}vt&&Qn(null,ni,!0,null==e&&Pi.setSeries),Qe.live&&(Xe.fill(n),ht=!0)}else{let e,l,t;1==M&&(e=0==Ge.ori?Hn:Rn,l=ii(e,Me),n=xt.idx=O(l,g[0],Yt,Ft),t=Ne(g[0][n],Ge,i,0));let s=-10,r=-10,u=0,a=0,f=!0,c="",h="";for(let e=2==M?1:0;de.length>e;e++){let d=de[e],p=Xe[e],m=null==p?null:1==M?g[e][p]:g[e][1][p],x=xt.dataIdx(k,e,n,l),w=null==x?null:1==M?g[e][x]:g[e][1][x];ht=ht||w!=m||x!=p,Xe[e]=x;let _=x==n?t:Ne(1==M?g[0][x]:g[e][0][x],Ge,i,0);if(e>0&&d.show){let l=null==w?-10:Ue(w,1==M?ve[d.scale]:ve[d.facets[1].scale],o,0);if(vt&&null!=w){let t=1==Ge.ori?Hn:Rn,n=le(bt.dist(k,e,x,l,t));if(ei>n){let l=bt.bias;if(0!=l){let i=ii(t,d.scale),o=0>i?-1:1;o!=(0>w?-1:1)||(1==o?1==l?i>w:w>i:1==l?w>i:i>w)||(ei=n,li=e)}else ei=n,li=e}}if(ht||kt){let t,n;0==Ge.ori?(t=_,n=l):(t=l,n=_);let i,o,d,p,m,g,x=!0,w=_t.bbox;if(null!=w){x=!1;let l=w(k,e);d=l.left,p=l.top,i=l.width,o=l.height}else d=t,p=n,i=o=_t.size(k,e);if(g=_t.fill(k,e),m=_t.stroke(k,e),kt)e!=li||ei>bt.prox||(s=d,r=p,u=i,a=o,f=x,c=g,h=m);else{let l=yt[e];null!=l&&(Mt[e]=d,St[e]=p,F(l,i,o,x),Y(l,g,m),A(l,ie(d),ie(p),Al,Yl))}}}}if(kt){let e=bt.prox;if(ht||(null==ti?e>=ei:ei>e||li!=ti)){let e=yt[0];Mt[0]=s,St[0]=r,F(e,u,a,f),Y(e,c,h),A(e,ie(s),ie(r),Al,Yl)}}}if(qn.show&&Bn)if(null!=e){let[l,t]=Pi.scales,[n,s]=Pi.match,[r,u]=e.cursor.sync.scales,a=e.cursor.drag;if($n=a._x,Jn=a._y,$n||Jn){let a,f,c,h,d,{left:p,top:m,width:g,height:x}=e.select,w=e.scales[r].ori,_=e.posToVal,b=null!=l&&n(l,r),v=null!=t&&s(t,u);b&&$n?(0==w?(a=p,f=g):(a=m,f=x),c=ve[l],h=Ne(_(a,r),c,i,0),d=Ne(_(a+f,r),c,i,0),ri(oe(h,d),le(d-h))):ri(0,i),v&&Jn?(1==w?(a=p,f=g):(a=m,f=x),c=ve[t],h=Ue(_(a,u),c,o,0),d=Ue(_(a+f,u),c,o,0),ui(oe(h,d),le(d-h))):ui(0,o)}else xi()}else{let e=le(Cn-Pn),l=le(Fn-An);if(1==Ge.ori){let t=e;e=l,l=t}$n=Vn.x&&e>=Vn.dist,Jn=Vn.y&&l>=Vn.dist;let t,n,s=Vn.uni;null!=s?$n&&Jn&&($n=e>=s,Jn=l>=s,$n||Jn||(l>e?Jn=!0:$n=!0)):Vn.x&&Vn.y&&($n||Jn)&&($n=Jn=!0),$n&&(0==Ge.ori?(t=Wn,n=Hn):(t=Yn,n=Rn),ri(oe(t,n),le(n-t)),Jn||ui(0,o)),Jn&&(1==Ge.ori?(t=Wn,n=Hn):(t=Yn,n=Rn),ui(oe(t,n),le(n-t)),$n||ri(0,i)),$n||Jn||(ri(0,0),ui(0,0))}if(Vn._x=$n,Vn._y=Jn,null==e){if(t){if(null!=Ai){let[e,l]=Pi.scales;Pi.values[0]=null!=e?ii(0==Ge.ori?Hn:Rn,e):null,Pi.values[1]=null!=l?ii(1==Ge.ori?Hn:Rn,l):null}Yi(f,k,Hn,Rn,Al,Yl,n)}if(vt){let e=t&&Pi.setSeries,l=bt.prox;null==ti?ei>l||Qn(li,ni,!0,e):ei>l?Qn(null,ni,!0,e):li!=ti&&Qn(li,ni,!0,e)}}ht&&(Qe.idx=n,ai()),!1!==l&&zi("setCursor")}k.setLegend=ai;let hi=null;function di(e=!1){e?hi=null:(hi=Z.getBoundingClientRect(),zi("syncRect",hi))}function pi(e,l,t,n,i,o){xt._lock||Bn&&null!=e&&0==e.movementX&&0==e.movementY||(mi(e,l,t,n,i,o,0,!1,null!=e),null!=e?ci(null,!0,!0):ci(l,!0,!1))}function mi(e,l,t,n,i,o,s,r,u){if(null==hi&&di(!1),wt(e),null!=e)t=e.clientX-hi.left,n=e.clientY-hi.top;else{if(0>t||0>n)return Hn=-10,void(Rn=-10);let[e,s]=Pi.scales,r=l.cursor.sync,[u,a]=r.values,[f,c]=r.scales,[h,d]=Pi.match,p=l.axes[0].side%2==1,m=0==Ge.ori?Al:Yl,g=1==Ge.ori?Al:Yl,x=p?o:i,w=p?i:o,_=p?n:t,b=p?t:n;if(t=null!=f?h(e,f)?H(u,ve[e],m,0):-10:m*(_/x),n=null!=c?d(s,c)?H(a,ve[s],g,0):-10:g*(b/w),1==Ge.ori){let e=t;t=n,n=e}}u&&(t>1&&Al-1>t||(t=ye(t,Al)),n>1&&Yl-1>n||(n=ye(n,Yl))),r?(Pn=t,An=n,[Wn,Yn]=xt.move(k,t,n)):(Hn=t,Rn=n)}Object.defineProperty(k,"rect",{get:()=>(null==hi&&di(!1),hi)});const gi={width:0,height:0,left:0,top:0};function xi(){Xn(gi,!1)}let wi,_i,bi,vi;function ki(e,l,t,n,i,o){Bn=!0,$n=Jn=Vn._x=Vn._y=!1,mi(e,l,t,n,i,o,0,!0,!1),null!=e&&(gl(h,b,yi,!1),Yi(c,k,Wn,Yn,Al,Yl,null));let{left:s,top:r,width:u,height:a}=qn;wi=s,_i=r,bi=u,vi=a,xi()}function yi(e,l,t,n,i,o){Bn=Vn._x=Vn._y=!1,mi(e,l,t,n,i,o,0,!1,!0);let{left:s,top:r,width:u,height:a}=qn,f=u>0||a>0,c=wi!=s||_i!=r||bi!=u||vi!=a;if(f&&c&&Xn(qn),Vn.setScale&&f&&c){let e=s,l=u,t=r,n=a;if(1==Ge.ori&&(e=r,l=a,t=s,n=u),$n&&Zn(Me,ii(e,Me),ii(e+l,Me)),Jn)for(let e in ve){let l=ve[e];e!=Me&&null==l.from&&l.min!=he&&Zn(e,ii(t+n,e),ii(t,e))}xi()}else xt.lock&&(xt._lock=!xt._lock,ci(null,!0,!1));null!=e&&(Sl(h,b),Yi(h,k,Hn,Rn,Al,Yl,null))}function Mi(e){xt._lock||(wt(e),cn(),xi(),null!=e&&Yi(m,k,Hn,Rn,Al,Yl,null))}function Si(){ge.forEach(qt),dt(k.width,k.height,!0)}G(x,v,Si);const Ei={};Ei.mousedown=ki,Ei.mousemove=pi,Ei.mouseup=yi,Ei.dblclick=Mi,Ei.setSeries=(e,l,t,n)=>{-1!=(t=(0,Pi.match[2])(k,l,t))&&Qn(t,n,!0,!1)},xt.show&&(gl(c,Z,ki),gl(f,Z,pi),gl(d,Z,(e=>{wt(e),di(!1)})),gl(p,Z,(function(e){if(xt._lock)return;wt(e);let l=Bn;if(Bn){let e,l,t=!0,n=!0,i=10;0==Ge.ori?(e=$n,l=Jn):(e=Jn,l=$n),e&&l&&(t=i>=Hn||Hn>=Al-i,n=i>=Rn||Rn>=Yl-i),e&&t&&(Hn=Wn>Hn?0:Al),l&&n&&(Rn=Yn>Rn?0:Yl),ci(null,!0,!0),Bn=!1}Hn=-10,Rn=-10,ci(null,!0,!0),l&&(Bn=l)})),gl(m,Z,Mi),Ct.add(k),k.syncRect=di);const Ti=k.hooks=u.hooks||{};function zi(e,l,t){In?On.push([e,l,t]):e in Ti&&Ti[e].forEach((e=>{e.call(null,k,l,t)}))}(u.plugins||[]).forEach((e=>{for(let l in e.hooks)Ti[l]=(Ti[l]||[]).concat(e.hooks[l])}));const Di=(e,l,t)=>t,Pi=Le({key:null,setSeries:!1,filters:{pub:_e,sub:_e},scales:[Me,de[1]?de[1].scale:null],match:[be,be,Di],values:[null,null]},xt.sync);2==Pi.match.length&&Pi.match.push(Di),xt.sync=Pi;const Ai=Pi.key,Wi=ut(Ai);function Yi(e,l,t,n,i,o,s){Pi.filters.pub(e,l,t,n,i,o,s)&&Wi.pub(e,l,t,n,i,o,s)}function Ci(){zi("init",u,g),fn(g||u.data,!1),Be[Me]?Un(Me,Be[Me]):cn(),ft=qn.show&&(qn.width>0||qn.height>0),at=ht=!0,dt(u.width,u.height)}return Wi.sub(k),k.pub=function(e,l,t,n,i,o,s){Pi.filters.sub(e,l,t,n,i,o,s)&&Ei[e](null,l,t,n,i,o,s)},k.destroy=function(){Wi.unsub(k),Ct.delete(k),ml.clear(),I(x,v,Si),L.remove(),tl?.remove(),zi("destroy")},de.forEach(Tt),ge.forEach((function(e,l){if(e._show=e.show,e.show){let t=ve[e.scale];null==t&&(e.scale=e.side%2?de[1].scale:Me,t=ve[e.scale]);let n=t.time;e.size=me(e.size),e.space=me(e.space),e.rotate=me(e.rotate),Ye(e.incrs)&&e.incrs.forEach((e=>{!Te.has(e)&&Te.set(e,ze(e))})),e.incrs=me(e.incrs||(2==t.distr?il:n?1==fe?xl:bl:ol)),e.splits=me(e.splits||(n&&1==t.distr?Je:3==t.distr?jl:4==t.distr?Ul:Nl)),e.stroke=me(e.stroke),e.grid.stroke=me(e.grid.stroke),e.ticks.stroke=me(e.ticks.stroke),e.border.stroke=me(e.border.stroke);let i=e.values;e.values=Ye(i)&&!Ye(i[0])?me(i):n?Ye(i)?Ml(Ve,yl(i,$e)):Fe(i)?function(e,l){let t=Ze(l);return(l,n)=>n.map((l=>t(e(l))))}(Ve,i):i||qe:i||Ll,e.filter=me(e.filter||(3>t.distr||10!=t.log?3==t.distr&&2==t.log?Xl:xe:Kl)),e.font=Jt(e.font),e.labelFont=Jt(e.labelFont),e._size=e.size(k,null,l,0),e._space=e._rotate=e._incrs=e._found=e._splits=e._values=null,e._size>0&&(zt[l]=!0,e._el=D("u-axis",K))}})),_?_ instanceof HTMLElement?(_.appendChild(L),Ci()):_(k,Ci):Ci(),k}Kt.assign=Le,Kt.fmtNum=Z,Kt.rangeNum=J,Kt.rangeLog=N,Kt.rangeAsinh=j,Kt.orient=at,Kt.pxRatio=y,Kt.join=function(e,l){if(function(e){let l=e[0][0],t=l.length;for(let n=1;e.length>n;n++){let i=e[n][0];if(i.length!=t)return!1;if(i!=l)for(let e=0;t>e;e++)if(i[e]!=l[e])return!1}return!0}(e)){let l=e[0].slice();for(let t=1;e.length>t;t++)l.push(...e[t].slice(1));return function(e,l=100){const t=e.length;if(1>=t)return!0;let n=0,i=t-1;for(;i>=n&&null==e[n];)n++;for(;i>=n&&null==e[i];)i--;if(n>=i)return!0;const o=se(1,te((i-n+1)/l));for(let l=e[n],t=n+o;i>=t;t+=o){const n=e[t];if(null!=n){if(l>=n)return!1;l=n}}return!0}(l[0])||(l=function(e){let l=e[0],t=l.length,n=Array(t);for(let e=0;n.length>e;e++)n[e]=e;n.sort(((e,t)=>l[e]-l[t]));let i=[];for(let l=0;e.length>l;l++){let o=e[l],s=Array(t);for(let e=0;t>e;e++)s[e]=o[n[e]];i.push(s)}return i}(l)),l}let t=new Set;for(let l=0;e.length>l;l++){let n=e[l][0],i=n.length;for(let e=0;i>e;e++)t.add(n[e])}let n=[Array.from(t).sort(((e,l)=>e-l))],i=n[0].length,o=new Map;for(let e=0;i>e;e++)o.set(n[0][e],e);for(let t=0;e.length>t;t++){let s=e[t],r=s[0];for(let e=1;s.length>e;e++){let u=s[e],a=Array(i).fill(void 0),f=l?l[t][e]:1,c=[];for(let e=0;u.length>e;e++){let l=u[e],t=o.get(r[e]);null===l?0!=f&&(a[t]=l,2==f&&c.push(t)):a[t]=l}Ne(a,c,i),n.push(a)}}return n},Kt.fmtDate=Ze,Kt.tzDate=function(e,l){let t;return"UTC"==l||"Etc/UTC"==l?t=new Date(+e+6e4*e.getTimezoneOffset()):l==Qe?t=e:(t=new Date(e.toLocaleString("en-US",{timeZone:l})),t.setMilliseconds(e.getMilliseconds())),t},Kt.sync=ut;{Kt.addGap=function(e,l,t){let n=e[e.length-1];n&&n[0]==l?n[1]=t:e.push([l,t])},Kt.clipGaps=dt;let e=Kt.paths={points:Tt};e.linear=At,e.stepped=function(e){const l=q(e.align,1),t=q(e.ascDesc,!1),n=q(e.alignGaps,0),i=q(e.extend,!1);return(e,o,s,r)=>at(e,o,((u,a,f,c,h,d,p,m,g,x,w)=>{let _=u.pxRound,{left:b,width:v}=e.bbox,k=e=>_(d(e,c,x,m)),M=e=>_(p(e,h,w,g)),S=0==c.ori?_t:bt;const E={stroke:new Path2D,fill:null,clip:null,band:null,gaps:null,flags:1},T=E.stroke,z=c.dir*(0==c.ori?1:-1);s=L(f,s,r,1),r=L(f,s,r,-1);let D=M(f[1==z?s:r]),P=k(a[1==z?s:r]),A=P,W=P;i&&-1==l&&(W=b,S(T,W,D)),S(T,P,D);for(let e=1==z?s:r;e>=s&&r>=e;e+=z){let t=f[e];if(null==t)continue;let n=k(a[e]),i=M(t);1==l?S(T,n,D):S(T,A,i),S(T,n,i),D=i,A=n}let Y=A;i&&1==l&&(Y=b+v,S(T,Y,D));let[C,F]=ft(e,o);if(null!=u.fill||0!=C){let l=E.fill=new Path2D(T),t=M(u.fillTo(e,o,u.min,u.max,C));S(l,Y,t),S(l,W,t)}if(!u.spanGaps){let i=[];i.push(...pt(a,f,s,r,z,k,n));let h=u.width*y/2,d=t||1==l?h:-h,p=t||-1==l?-h:h;i.forEach((e=>{e[0]+=d,e[1]+=p})),E.gaps=i=u.gaps(e,o,s,r,i),E.clip=dt(i,c.ori,m,g,x,w)}return 0!=F&&(E.band=2==F?[ht(e,o,s,r,T,-1),ht(e,o,s,r,T,1)]:ht(e,o,s,r,T,F)),E}))},e.bars=function(e){const l=q((e=e||Pe).size,[.6,he,1]),t=e.align||0,n=e.gap||0;let i=e.radius;i=null==i?[0,0]:"number"==typeof i?[i,0]:i;const o=me(i),s=1-l[0],r=q(l[1],he),u=q(l[2],1),a=q(e.disp,Pe),f=q(e.each,(()=>{})),{fill:c,stroke:h}=a;return(e,l,i,d)=>at(e,l,((p,m,g,x,w,_,b,v,k,M,S)=>{let E,T,z=p.pxRound,D=t,P=n*y,A=r*y,W=u*y;0==x.ori?[E,T]=o(e,l):[T,E]=o(e,l);const Y=x.dir*(0==x.ori?1:-1);let C,F,H,R=0==x.ori?vt:kt,G=0==x.ori?f:(e,l,t,n,i,o,s)=>{f(e,l,t,i,n,s,o)},I=q(e.bands,Ae).find((e=>e.series[0]==l)),O=p.fillTo(e,l,p.min,p.max,null!=I?I.dir:0),L=z(b(O,w,S,k)),N=M,j=z(p.width*y),U=!1,B=null,V=null,$=null,J=null;null==c||0!=j&&null==h||(U=!0,B=c.values(e,l,i,d),V=new Map,new Set(B).forEach((e=>{null!=e&&V.set(e,new Path2D)})),j>0&&($=h.values(e,l,i,d),J=new Map,new Set($).forEach((e=>{null!=e&&J.set(e,new Path2D)}))));let{x0:K,size:X}=a;if(null!=K&&null!=X){D=1,m=K.values(e,l,i,d),2==K.unit&&(m=m.map((l=>e.posToVal(v+l*M,x.key,!0))));let t=X.values(e,l,i,d);F=2==X.unit?t[0]*M:_(t[0],x,M,v)-_(0,x,M,v),N=Wt(m,g,_,x,M,v,N),H=N-F+P}else N=Wt(m,g,_,x,M,v,N),H=N*s+P,F=N-H;1>H&&(H=0),F/2>j||(j=0),5>H&&(z=ge);let Z=H>0;F=z(pe(N-H-(Z?j:0),W,A)),C=(0==D?F/2:D==Y?0:F)-D*Y*((0==D?P/2:0)+(Z?j/2:0));const Q={stroke:null,fill:null,clip:null,band:null,gaps:null,flags:0},ee=U?null:new Path2D;let le=null;if(null!=I)le=e.data[I.series[1]];else{let{y0:t,y1:n}=a;null!=t&&null!=n&&(g=n.values(e,l,i,d),le=t.values(e,l,i,d))}let ne=E*F,ie=T*F;for(let t=1==Y?i:d;t>=i&&d>=t;t+=Y){let n=g[t];if(null==n)continue;if(null!=le){let e=le[t]??0;if(n-e==0)continue;L=b(e,w,S,k)}let i=_(2!=x.distr||null!=a?m[t]:t,x,M,v),o=b(q(n,O),w,S,k),s=z(i-C),r=z(se(o,L)),u=z(oe(o,L)),f=r-u;if(null!=n){let i=0>n?ie:ne,o=0>n?ne:ie;U?(j>0&&null!=$[t]&&R(J.get($[t]),s,u+te(j/2),F,se(0,f-j),i,o),null!=B[t]&&R(V.get(B[t]),s,u+te(j/2),F,se(0,f-j),i,o)):R(ee,s,u+te(j/2),F,se(0,f-j),i,o),G(e,l,t,s-j/2,u,F+j,f)}}return j>0?Q.stroke=U?J:ee:U||(Q._fill=0==p.width?p._fill:p._stroke??p._fill,Q.width=0),Q.fill=U?V:ee,Q}))},e.spline=function(e){return function(e,l){const t=q(l?.alignGaps,0);return(l,n,i,o)=>at(l,n,((s,r,u,a,f,c,h,d,p,m,g)=>{let x,w,_,b=s.pxRound,v=e=>b(c(e,a,m,d)),k=e=>b(h(e,f,g,p));0==a.ori?(x=xt,_=_t,w=St):(x=wt,_=bt,w=Et);const y=a.dir*(0==a.ori?1:-1);i=L(u,i,o,1),o=L(u,i,o,-1);let M=v(r[1==y?i:o]),S=M,E=[],T=[];for(let e=1==y?i:o;e>=i&&o>=e;e+=y)if(null!=u[e]){let l=v(r[e]);E.push(S=l),T.push(k(u[e]))}const z={stroke:e(E,T,x,_,w,b),fill:null,clip:null,band:null,gaps:null,flags:1},D=z.stroke;let[P,A]=ft(l,n);if(null!=s.fill||0!=P){let e=z.fill=new Path2D(D),t=k(s.fillTo(l,n,s.min,s.max,P));_(e,S,t),_(e,M,t)}if(!s.spanGaps){let e=[];e.push(...pt(r,u,i,o,y,v,t)),z.gaps=e=s.gaps(l,n,i,o,e),z.clip=dt(e,a.ori,d,p,m,g)}return 0!=A&&(z.band=2==A?[ht(l,n,i,o,D,-1),ht(l,n,i,o,D,1)]:ht(l,n,i,o,D,A)),z}))}(Yt,e)}}return Kt}();

      /* ↑↑↑ 内联结束 ↑↑↑ */
      if (typeof uPlot !== 'function') throw new Error('uPlot 内联后未产出构造函数')
      uplotLib = uPlot
      return uplotLib
    }

    /** 统一入口：保持 Promise 形状（调用点不用改），但不再有网络加载。 */
    function loadUPlot() {
      try {
        return Promise.resolve(uplotInline())
      } catch (error) {
        return Promise.reject(error)
      }
    }

    const AXIS_STROKE = '#8b949e'
    const GRID_STROKE = 'rgba(127,127,127,.20)'

    /** 右轴刻度：按量级缩写（BTC 这种 8 万的价格写全就挤满了）。 */
    const fmtAxisValue = (v) => {
      const n = Number(v)
      if (!Number.isFinite(n)) return ''
      const abs = Math.abs(n)
      if (abs >= 1_000_000) return (n / 1_000_000).toFixed(1) + 'M'
      if (abs >= 10_000) return (n / 1000).toFixed(0) + 'k'
      if (abs >= 1000) return (n / 1000).toFixed(1) + 'k'
      if (abs >= 10) return n.toFixed(1)
      return n.toFixed(2)
    }

    /**
     * 交互式多线图。
     * 功能：十字光标（吸附到最近 bar，读数精确到日）+ 滚轮缩放 + 拖拽平移 + 框选区间统计 +
     * 图例逐条开关（由父组件管可见性，这里只画传入的线）。
     * uPlot 加载失败时退回手写 SVG（`LineChart`）：功能降级，但绝不白屏。
     */
    function InteractiveChart({ lines, dates, height = 320, percent = false, ariaLabel, emptyHint, chartId }) {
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

      /* ⚠ 关键：effect 只按「数据签名」重建，不按数组身份。
         父组件（ConsoleView）每秒轮询 /status 会整树重渲染 ⇒ 传入的 lines/dates 每次都是新数组；
         若依赖它们，uPlot 会被每秒销毁重建（实测累积 72 个实例），十字光标刚出现就被清掉。 */
      const sig = useMemo(
        () => pointCount + '#' + usable.map((l) => (l.key ?? l.name) + ':' + l.values.length
          + ':' + (l.axis === 'right' ? 'R' : 'L')).join('|'),
        [usable, pointCount],
      )
      /* 有没有线挂右轴（决定要不要画第二根纵轴）。 */
      const hasRight = useMemo(() => usable.some((l) => l.axis === 'right'), [usable])

      /* 渲染期最新值放 ref：effect 里用 ref 读，hooks 里也读 ref，永远拿到当前数据 */
      const viewRef = useRef({ usable, dates, pointCount })
      viewRef.current = { usable, dates, pointCount }

      const data = useMemo(() => {
        const xs = new Array(pointCount)
        for (let i = 0; i < pointCount; i += 1) xs[i] = i
        return [xs, ...usable.map((l) => l.values.map((v) => (Number.isFinite(v) ? v : null)))]
      }, [usable, pointCount])
      const dataRef = useRef(data)
      dataRef.current = data

      useEffect(() => {
        const el = hostRef.current
        if (el === null) return undefined
        const measure = () => setWidth(Math.max(240, Math.floor(el.clientWidth)))
        measure()
        const ro = new ResizeObserver(measure)
        ro.observe(el)
        return () => ro.disconnect()
      }, [])

      /* 换数据（换 run / 加减线）时清掉残留读数 */
      useEffect(() => {
        setHover(null)
        setRange(null)
      }, [sig])

      useEffect(() => {
        let alive = true
        const view = viewRef.current
        if (width === 0 || view.usable.length === 0 || view.pointCount < 2) return undefined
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
            /* 双纵轴（老板 2026-12-04）：叠加序列（BTC 这种 8 万量级）与归一的权益差几万倍，
               共用左轴会被压成贴底直线 ⇒ 叠加线挂 'y2'，右轴按它自己的量级自动定刻度。
               🔴 只改轴、不改数：序列值原样，绝不为贴左轴再归一化。 */
            scales: {
              x: { time: false },
              y: { auto: true },
              ...(hasRight ? { y2: { auto: true } } : {}),
            },
            axes: [
              {
                scale: 'x',
                stroke: AXIS_STROKE,
                grid: { stroke: GRID_STROKE, width: 1 },
                ticks: { stroke: GRID_STROKE, width: 1 },
                font: '11px -apple-system,"Segoe UI","Microsoft YaHei",system-ui,sans-serif',
                size: 26,
                values: (_u, splits) => splits.map((i) => {
                  const label = viewRef.current.dates[Math.round(i)]
                  return label === undefined ? '' : String(label).slice(0, 10)
                }),
              },
              {
                scale: 'y',
                side: 1,
                stroke: AXIS_STROKE,
                grid: { stroke: GRID_STROKE, width: 1 },
                ticks: { stroke: GRID_STROKE, width: 1 },
                font: '11px -apple-system,"Segoe UI","Microsoft YaHei",system-ui,sans-serif',
                size: 58,
                values: (_u, splits) => splits.map((v) => (percent ? (v * 100).toFixed(1) + '%' : v.toFixed(2))),
              },
              ...(hasRight
                ? [{
                  scale: 'y2',
                  side: 3,
                  stroke: AXIS_STROKE,
                  /* 不画第二套横向网格：两套刻度线叠在一起会糊成一片 */
                  grid: { show: false },
                  ticks: { stroke: GRID_STROKE, width: 1 },
                  font: '11px -apple-system,"Segoe UI","Microsoft YaHei",system-ui,sans-serif',
                  size: 56,
                  /* 右轴也是**倍数**（首日=1），与左轴同一量纲语言 —— 老板 2026-12-04 更正口径 */
                  values: (_u, splits) => splits.map((v) => (percent ? (v * 100).toFixed(1) + '%' : v.toFixed(2))),
                }]
                : []),
            ],
            series: [
              {},
              ...view.usable.map((l) => ({
                label: l.name,
                stroke: l.color,
                width: l.dash === true ? 1.2 : 1.7,
                dash: l.dash === true ? [5, 4] : undefined,
                points: { show: false },
                spanGaps: false,
                scale: l.axis === 'right' ? 'y2' : 'y',
              })),
            ],
            hooks: {
              setCursor: [((u) => {
                const idx = u.cursor.idx
                const current = viewRef.current
                if (idx === null || idx === undefined) {
                  setHover(null)
                  return
                }
                const row = { i: idx, date: current.dates[idx] === undefined ? '' : String(current.dates[idx]).slice(0, 10) }
                row.names = current.usable.map((l) => l.name)
                row.values = current.usable.map((l) => l.values[idx])
                /* 读数要能分辨哪个数是哪根轴的口径（老板 2026-12-04） */
                row.axes = current.usable.map((l) => (l.axis === 'right' ? 'right' : 'left'))
                setHover(row)
              })],
              setScale: [((u) => {
                const x = u.scales.x
                const count = viewRef.current.pointCount
                if (x === undefined || !Number.isFinite(x.min) || !Number.isFinite(x.max)) return
                const from = Math.max(0, Math.round(x.min))
                const to = Math.min(count - 1, Math.round(x.max))
                if (to - from < 1 || (from === 0 && to === count - 1)) {
                  setRange(null)
                  return
                }
                setRange({ from, to })
              })],
            },
          }
          const chart = new uPlot(opts, dataRef.current, hostRef.current)
          chartRef.current = chart
          /* 调试用：最近一个实例 + 按 id 存一份（页面有多张图：权益/回撤，靠 id 取才对） */
          try {
            window.__adcLastChart = chart
            window.__adcCharts = window.__adcCharts ?? {}
            window.__adcCharts[chartId ?? 'default'] = chart
          } catch {
            /* 某些沙箱禁写 window，忽略 */
          }
          setFailed(null)
          /* 滚轮缩放（以光标位置为锚点）＋ 双击复位 */
          const over = chart.over
          if (over !== undefined && over !== null) {
            over.addEventListener('wheel', (event) => {
              event.preventDefault()
              const x = chart.scales.x
              if (x === undefined) return
              const count = viewRef.current.pointCount
              const span = x.max - x.min
              const box = over.getBoundingClientRect()
              const ratio = box.width > 0 ? Math.min(1, Math.max(0, (event.clientX - box.left) / box.width)) : 0.5
              const center = x.min + span * ratio
              const factor = event.deltaY > 0 ? 1.18 : 1 / 1.18
              const nextMin = Math.max(0, center - (center - x.min) * factor)
              const nextMax = Math.min(count - 1, center + (x.max - center) * factor)
              if (nextMax - nextMin > 3) chart.setScale('x', { min: nextMin, max: nextMax })
            }, { passive: false })
            over.addEventListener('dblclick', () => chart.setScale('x', { min: 0, max: viewRef.current.pointCount - 1 }))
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
      }, [sig, width, height, percent])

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
        : hover.date + '　' + (hover.names === undefined ? usable.map((l) => l.name) : hover.names).map((name, i) => {
          const v = hover.values[i]
          const right = hover.axes !== undefined && hover.axes[i] === 'right'
          /* 两边都是倍数（首日=1），所以统一 4 位小数 */
          return name + (right ? '（右轴）' : '') + ' '
            + (Number.isFinite(v) ? v.toFixed(4) : '—')
        }).join('　') + (() => {
          /* 超额 = 对照线倍数 ÷ 策略倍数 − 1；括号里给「倍数差」，两种口径都摆出来免得歧义。
             两边都按首日归一到 1，这个比值才有意义（一边价钱一边倍数时它是假的）。 */
          const names = hover.names ?? []
          if (names.length < 2) return ''
          const base = hover.values[0]
          const cur = hover.values[hover.values.length - 1]
          if (!Number.isFinite(base) || !Number.isFinite(cur) || base === 0) return ''
          const excess = cur / base - 1
          return '　超额(vs ' + names[names.length - 1] + ') ' + (excess >= 0 ? '+' : '') + (excess * 100).toFixed(2) + '%'
            + '（倍数差 ' + (cur - base >= 0 ? '+' : '') + (cur - base).toFixed(4) + '）'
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
    function TreeRow({ item, onToggle, onPin, onSelect, t }) {
      if (item.kind === 'family') {
        /* 家族行用 div + role=button：里面要塞「置顶」按钮，button 里不能再套 button */
        return h('div', {
          className: 'adc-vrow',
          'data-kind': 'family',
          'data-family': item.label,
          'data-pinned': item.pinned === true ? 'true' : 'false',
          role: 'button',
          tabIndex: 0,
          title: item.label + ' · ' + item.count + ' 个策略 · ' + item.runs + ' runs'
            + (item.lastActive === '' || item.lastActive === undefined ? '' : ' · 最近 ' + fmtWhen(item.lastActive)),
          onClick: () => onToggle(item.groupKey === undefined ? item.label : item.groupKey),
          onKeyDown: (event) => {
            if (event.key === 'Enter' || event.key === ' ') {
              event.preventDefault()
              onToggle(item.groupKey === undefined ? item.label : item.groupKey)
            }
          },
        }, [
          h('span', { key: 'c', className: 'adc-chev' }, item.expanded ? '▾' : '▸'),
          h('span', { key: 'n', className: 'adc-vname' }, item.label),
          h('span', { key: 'k', className: 'adc-famcount' }, String(item.count)),
          h('span', { key: 'r', className: 'adc-vmeta' }, item.runs + ' run'),
          h('button', {
            key: 'pin',
            type: 'button',
            className: 'adc-pin',
            'data-pin': item.groupKey,
            'aria-pressed': item.pinned === true ? 'true' : 'false',
            title: item.pinned === true ? '取消置顶' : '置顶这个家族（记在本地，刷新后还在）',
            onClick: (event) => {
              event.stopPropagation()
              if (typeof onPin === 'function') onPin(item.groupKey)
            },
          }, item.pinned === true ? '📌' : '☆'),
          h('span', { key: 't', className: 'adc-vmeta adc-vdate' },
            item.lastActive === '' || item.lastActive === undefined ? '—' : fmtWhen(item.lastActive).slice(0, 10)),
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
    /**
     * 右栏 Run 列表（老板 2026-12-03 口径）：
     * 默认**只显示两列（时间 + 收益）**，不再横向拖动；鼠标悬停弹浮窗给全部字段
     * （年化 / 夏普 / 回撤 / 成交 / 胜率 / 区间 / mode / sha8 / best·latest）。
     * 浮窗用 position:fixed 跟随鼠标，不受容器 overflow 裁切。
     */
    function RunTable({ runs, currentRun, onPick, onCompare, compare, t }) {
      const [sortKey, setSortKey] = useState('when')
      const [sortDesc, setSortDesc] = useState(true)
      const [filter, setFilter] = useState('')
      const [hover, setHover] = useState(null)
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
      const bestRun = useMemo(() => {
        const list = Array.isArray(runs) ? runs : []
        let best = null
        for (const row of list) {
          const value = Number(row.total_return)
          if (!Number.isFinite(value)) continue
          if (best === null || value > best.value) best = { run: row.run, value }
        }
        return best
      }, [runs])
      const latestRun = (Array.isArray(runs) ? runs : [])[0]?.run
      const head = (key, label, cls) => h('th', {
        key,
        className: cls ?? '',
        'data-sorted': sortKey === key ? 'true' : 'false',
        onClick: () => {
          if (sortKey === key) setSortDesc((v) => !v)
          else {
            setSortKey(key)
            setSortDesc(key !== 'run')
          }
        },
      }, label + (sortKey === key ? (sortDesc ? ' ↓' : ' ↑') : ''))
      const showHover = (run, event) => {
        const box = event.currentTarget.getBoundingClientRect()
        setHover({ run, x: box.left, y: box.bottom + 6 })
      }
      const card = hover === null ? null : h('div', {
        className: 'adc-hovercard',
        style: {
          position: 'fixed',
          left: Math.min(Math.max(8, hover.x), Math.max(8, (window.innerWidth ?? 1200) - 300)) + 'px',
          top: Math.min(hover.y, Math.max(8, (window.innerHeight ?? 800) - 240)) + 'px',
          zIndex: 60,
        },
        'data-role': 'run-hover',
      }, [
        h('div', { className: 'adc-hoverrun', key: 'r' }, hover.run.run),
        h('div', { className: 'adc-kv', key: 'kv' }, [
          h('span', { key: 'a' }, '时间'), h('b', { key: 'av' }, fmtWhen(hover.run.when)),
          h('span', { key: 'b' }, '总收益'), h('b', { key: 'bv', className: signClass(hover.run.total_return) }, fmtPct(hover.run.total_return)),
          h('span', { key: 'c' }, '年化'), h('b', { key: 'cv' }, fmtPct(hover.run.annualized)),
          h('span', { key: 'd' }, '夏普'), h('b', { key: 'dv' }, fmtNum(hover.run.sharpe, 2)),
          h('span', { key: 'e' }, '最大回撤'), h('b', { key: 'ev', className: 'adc-num' }, fmtDrawdown(hover.run.max_drawdown)),
          h('span', { key: 'f' }, '成交'), h('b', { key: 'fv' }, fmtInt(hover.run.trades)),
          h('span', { key: 'g' }, '胜率'), h('b', { key: 'gv' }, fmtPctPlain(hover.run.win_rate)),
          h('span', { key: 'h' }, '区间'), h('b', { key: 'hv' }, (hover.run.start ?? '—') + '~' + (hover.run.end ?? '—')),
          h('span', { key: 'i' }, '模式'), h('b', { key: 'iv' }, hover.run.mode ?? '—'),
          h('span', { key: 'j' }, 'sha8'), h('b', { key: 'jv' }, hover.run.strategy_sha256 === undefined ? '—' : String(hover.run.strategy_sha256).slice(0, 8)),
          h('span', { key: 'k' }, '标记'), h('b', { key: 'kv' },
            [hover.run.run === latestRun ? '最新' : '', bestRun !== null && bestRun.run === hover.run.run ? '最佳' : '']
              .filter((row) => row !== '').join(' · ') || '—'),
        ]),
      ])
      return h('div', null, [
        h('div', { className: 'adc-runfilter', key: 'f' }, h('input', {
          key: 'q',
          className: 'adc-input',
          placeholder: '筛 run（名字/日期）…',
          value: filter,
          onChange: (event) => setFilter(event.target.value),
          'data-role': 'run-filter',
        })),
        h('div', { key: 'w' }, h('table', { className: 'adc-runtable adc-runtable-2' }, [
          h('thead', { key: 'h' }, h('tr', { key: 'r' }, [
            head('when', '时间'),
            head('total_return', '收益'),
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
              onMouseEnter: (event) => showHover(run, event),
              onMouseMove: (event) => showHover(run, event),
              onMouseLeave: () => setHover(null),
            }, [
              h('td', { key: 'w' }, fmtWhen(run.when)),
              h('td', { key: 'r', className: bad ? 'adc-neg' : signClass(run.total_return) },
                bad ? t('metricsBad') : fmtPct(run.total_return)),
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
        card,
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
      /* 每条线挂哪根轴（老板 2026-12-04）：key → 'left' | 'right'。未登记 ⇒ 按线的默认值。 */
      const [axisMap, setAxisMap] = useState({})
      /* 删除是「真移除」，与隐藏分开；最近一次删除可撤回（按钮 / Ctrl+Z） */
      const [deletedKeys, setDeletedKeys] = useState([])
      const [lastDeleted, setLastDeleted] = useState(null)
      const [addError, setAddError] = useState(null)
      const [addBusy, setAddBusy] = useState(null)
      const [pickStrategy, setPickStrategy] = useState('')
      /* 成交明细：原始 trades.json 行（推导指标 + 配对 + 明细表 + K 线弹窗都吃它） */
      const [tradeRows, setTradeRows] = useState(null)
      const [tradeError, setTradeError] = useState(null)
      const detailDir = detail?.dir ?? null
      const equity = detail?.equity
      const dd = detail?.drawdown
      const bench = detail?.benchmark
      const perf = detail?.perf
      const stats = detail?.stats
      const run = detail?.run ?? {}
      const bad = detail !== null && detail.metricsState !== 'ok'
      /* 可叠加的标的序列（BTC/ETH/SOL…）：清单来自 /api/benchmarks，内容走 /api/raw 只读 */
      const [instruments, setInstruments] = useState([])
      const [addNote, setAddNote] = useState(null)

      useEffect(() => {
        let alive = true
        apiGet('/benchmarks')
          .then((data) => {
            if (!alive) return
            const items = Array.isArray(data?.items) ? data.items.filter((row) => row.usable === true) : []
            setInstruments(items)
          })
          .catch(() => {
            if (alive) setInstruments([])
          })
        return () => {
          alive = false
        }
      }, [])

      /* 换 run 时清空叠加线与成交级指标（避免把上一个 run 的线留在图上） */
      useEffect(() => {
        setExtraLines([])
        setHiddenLines([])
        setAxisMap({})
        setDeletedKeys([])
        setLastDeleted(null)
        setAddError(null)
        setTradeRows(null)
        setTradeError(null)
      }, [detailDir])

      /* Ctrl+Z 撤回最近一次删除 */
      useEffect(() => {
        if (lastDeleted === null) return undefined
        const onKeyDown = (event) => {
          if ((event.ctrlKey || event.metaKey) && String(event.key).toLowerCase() === 'z') {
            event.preventDefault()
            setDeletedKeys((prev) => prev.filter((key) => key !== lastDeleted.line.key))
            setLastDeleted(null)
          }
        }
        window.addEventListener('keydown', onKeyDown)
        return () => window.removeEventListener('keydown', onKeyDown)
      }, [lastDeleted])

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
            if (alive) setTradeRows(Array.isArray(rows) ? rows : [])
          })
          .catch((error) => {
            if (alive) {
              setTradeRows(null)
              setTradeError(String(error && error.message !== undefined ? error.message : error))
            }
          })
        return () => {
          alive = false
        }
      }, [detailDir])

      /* 成交级指标 + 开平配对（同一份 trades.json，不重复取数） */
      const tradeStats = useMemo(() => (tradeRows === null ? null : tradeStatsFrom(tradeRows)), [tradeRows])
      const book = useMemo(() => (tradeRows === null ? null : buildTradeBook(tradeRows)), [tradeRows])
      /* K 线弹窗默认周期 = run 自己的 bars（bars.crypto.4h.parquet ⇒ 4h），读不到按策略名兜底 */
      const tradeFreq = useMemo(() => freqFromBars(detail?.bars, detail?.strategy), [detail])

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
      /**
       * 把序列按本 run 的日期轴对齐（前值填充）。
       * normalize=true（默认）：归一到首个可用值 —— 权益/其它 run 的净值曲线用它才能同轴比。
       * normalize=false：**保留原始值** —— 标的（BTC 这类）要按真实价格画在右轴上，
       *   再归一就会变成「贴在 1 附近的一条线」，右轴也失去意义（老板 2026-12-04）。
       */
      const alignEquity = useCallback((points, normalize = true) => {
        const map = new Map()
        for (const [d, v] of points) map.set(String(d).slice(0, 10), v)
        let last = null
        const out = []
        for (const day of dates) {
          const v = map.get(day)
          if (Number.isFinite(v)) last = v
          out.push(last)
        }
        if (normalize !== true) return out.map((v) => (Number.isFinite(v) ? v : null))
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

      /**
       * 叠加**任意标的**的同时段序列（BTC / ETH / …）：
       * 读 CSV → 按本 run 的日期轴前值填充 → 归一到 1；取不到就报缺，不造假线。
       * 同时在 addNote 里给出「对齐后首个/最后一个日期与原始值」，便于核对时间轴。
       */
      const addInstrument = useCallback(async (label) => {
        const item = instruments.find((row) => row.label === label)
        if (item === undefined) return
        setAddBusy(label)
        setAddError(null)
        setAddNote(null)
        try {
          const res = await fetch('/adata-console/api/raw?path=' + encodeURIComponent(item.path), { credentials: 'same-origin' })
          if (!res.ok) throw new Error('读取序列失败 HTTP ' + res.status)
          const points = parseSeriesCsv(await res.text())
          if (points.length < 2) throw new Error('这个文件没有可用序列（缺 ts/close 列）')
          const key = 'inst:' + item.label
          const first = points[0]
          const inRange = points.filter(([date]) => dates.length === 0 || (date >= dates[0] && date <= dates[dates.length - 1]))
          const lastIn = inRange.length > 0 ? inRange[inRange.length - 1] : first
          setExtraLines((prev) => (prev.some((line) => line.key === key) ? prev : [...prev, {
            key,
            name: item.label,
            color: COLORS[(prev.length + 2) % COLORS.length],
            source: 'instrument',
            /* 标的序列**按首日归一到 1**（老板 2026-12-04 16:35：左右两边都用归一，叠加多少条都能直接比高低）。
               之前那版画原始价格（BTC 8 万）是上一单的口径，已被老板本句作废。 */
            axis: 'right',
            values: alignEquity(points),
          }]))
          setAddNote(item.label + '：序列 ' + first[0] + ' ~ ' + points[points.length - 1][0] + '（' + points.length + ' 根）'
            + '；与本 run 区间重叠 ' + inRange.length + ' 根，末值 ' + lastIn[0] + ' = ' + lastIn[1]
            + '；按**首日归一**挂右轴（起点 1.00）')
        } catch (error) {
          setAddError(String(error && error.message !== undefined ? error.message : error))
        } finally {
          setAddBusy(null)
        }
      }, [instruments, dates, alignEquity])

      if (detail === null) return h('div', { className: 'adc-empty' }, t('loading'))
      if (detail.ready === false) return h('div', { className: 'adc-empty' }, t('building') + '…')

      /* 可用的线 = 策略 + 全部基准 + 手加的线（**已删除的不再进 allLines**）；
         可见性：策略 + 第 1 条基准默认开，其余按需 */
      const allLines = []
      if (strategyLine !== null) allLines.push(strategyLine)
      for (const line of benchLines) {
        if (!deletedKeys.includes(line.key)) allLines.push(line)
      }
      for (const line of extraLines) {
        if (deletedKeys.includes(line.key)) continue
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
      const visibleLines = allLines
        .filter((line) => defaultVisible(line) && !hiddenLines.includes(line.key))
        .map((line) => ({ ...line, axis: axisMap[line.key] ?? line.axis ?? 'left' }))
      const toggleLine = (key) => {
        if (hiddenLines.includes(key)) {
          setHiddenLines(hiddenLines.filter((row) => row !== key))
          return
        }
        if (defaultVisible(allLines.find((line) => line.key === key) ?? { source: 'other' })
          && (allLines.filter((line) => defaultVisible(line)).length <= 1)) return
        setHiddenLines([...hiddenLines, key])
      }
      /* 删除（真移除）：策略主线不让删，其余可删；记下最后一个供撤回 */
      const deleteLine = (line) => {
        if (line.source === 'strategy') return
        setLastDeleted({ line })
        setDeletedKeys((prev) => (prev.includes(line.key) ? prev : [...prev, line.key]))
        setHiddenLines((prev) => prev.filter((row) => row !== line.key))
      }
      const undoDelete = () => {
        if (lastDeleted === null) return
        setDeletedKeys((prev) => prev.filter((key) => key !== lastDeleted.line.key))
        setLastDeleted(null)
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

      const instNames = instruments.map((row) => row.label)
      const hasBtcInst = instNames.some((name) => /btc/i.test(name))
      const btcNote = instruments.length === 0
        ? '缺 BTC/ETH 序列：报告\\仪表台\\基准\\ 下没有可用 CSV（生成命令见 README）'
        : (hasBtcInst ? '' : '标的序列里没有 BTC（现有 ' + instNames.join(' / ') + '）')

      /* 图例：眼睛 = 隐藏/显示（线还在）；× = 真删除（可撤回）。策略主线只可隐藏、不可删。 */
      const legend = h('div', { className: 'adc-legend', key: 'legend' }, [
        ...allLines.map((line) => {
          const off = hiddenLines.includes(line.key) || !defaultVisible(line)
          return h('span', {
            key: line.key,
            className: 'adc-linemat',
            'data-off': off ? 'true' : 'false',
            'data-line': line.key,
          }, [
            h('span', { key: 's', className: 'adc-swatch', style: { background: line.color } }),
            h('button', {
              key: 'eye',
              type: 'button',
              className: 'adc-eyebtn',
              'data-toggle-line': line.key,
              title: off ? '显示这条线（不删除）' : '隐藏这条线（数据还在）',
              onClick: () => {
                if (off && !defaultVisible(line)) {
                  setExtraLines((prev) => (prev.some((row) => row.key === line.key) ? prev : [...prev, { ...line }]))
                  return
                }
                toggleLine(line.key)
              },
            }, off ? '🚫' : '👁'),
            h('span', { key: 'n' }, line.name),
            line.source === 'strategy'
              ? null
              : h('button', {
                key: 'axis',
                type: 'button',
                className: 'adc-axisbtn',
                'data-axis-toggle': line.key,
                'data-axis': axisMap[line.key] ?? line.axis ?? 'left',
                title: (axisMap[line.key] ?? line.axis ?? 'left') === 'right'
                  ? '当前挂右轴（按它自己的量级画）。点一下改回左轴（与权益同尺度）'
                  : '当前挂左轴（与权益同尺度）。点一下改到右轴 —— BTC 这类原始价格必须走右轴，否则会被压成贴底直线',
                onClick: () => setAxisMap((prev) => ({
                  ...prev,
                  [line.key]: (prev[line.key] ?? line.axis ?? 'left') === 'right' ? 'left' : 'right',
                })),
              }, (axisMap[line.key] ?? line.axis ?? 'left') === 'right' ? '右轴' : '左轴'),
            line.source === 'strategy'
              ? null
              : h('button', {
                key: 'del',
                type: 'button',
                className: 'adc-delbtn',
                'data-delete-line': line.key,
                title: '删除这条线（鼠标/⌘/Ctrl+Z 可撤回）',
                onClick: () => deleteLine(line),
              }, '×'),
          ])
        }),
        lastDeleted === null
          ? null
          : h('span', { key: 'undo', className: 'adc-undo', 'data-role': 'undo-delete' }, [
            '已删除 ' + lastDeleted.line.name + '　',
            h('button', {
              key: 'b',
              type: 'button',
              className: 'adc-btn',
              onClick: undoDelete,
            }, '撤回删除（Ctrl+Z）'),
          ]),
      ])

      const addBar = h('div', { className: 'adc-addline', key: 'addbar' }, [
        h('span', { key: 'l', className: 'adc-inline-note' }, '加线：'),
        h('select', {
          key: 'i',
          className: 'adc-input',
          style: { width: '160px' },
          value: '',
          'data-role': 'add-instrument',
          onChange: (event) => {
            if (event.target.value !== '') void addInstrument(event.target.value)
          },
        }, [
          h('option', { key: '', value: '' }, instruments.length === 0 ? '缺标的序列' : '＋ 标的（BTC…）'),
          ...instruments.map((row) => h('option', { key: row.label, value: row.label },
            row.label + '（' + (row.first ?? '?') + '~' + (row.last ?? '?') + '）')),
        ]),
        h('select', {
          key: 'b',
          className: 'adc-input',
          style: { width: '150px' },
          value: '',
          onChange: (event) => {
            if (event.target.value !== '') addBenchmark(event.target.value)
          },
        }, [
          h('option', { key: '', value: '' }, benchLines.length === 0 ? '本 run 无基准' : '＋ 本 run 基准…'),
          ...benchLines.map((line) => h('option', { key: line.key, value: line.key }, line.name)),
        ]),
        h('select', {
          key: 's',
          className: 'adc-input',
          style: { width: '200px' },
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
        addNote === null ? null : h('span', { key: 'note', className: 'adc-inline-note', 'data-role': 'add-note' }, addNote),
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
          '读不到 trades.json（' + tradeError + '）⇒ 成交明细不显示、最好/最差/持仓时长显示 —，没有拿别的口径凑数。'),
        h('div', { className: 'adc-chart', key: 'eq' }, [
          h('div', { className: 'adc-charthead', key: 'h' }, [
            h('span', { key: 't' }, t('equityCurve') + '（归一到 1）'),
            h('span', { className: 'adc-note', key: 'n' },
              t('pointsNote') + ' ' + (equity?.points?.length ?? 0) + ' / ' + t('csvRows') + ' ' + (equity?.rows ?? 0)
              + '（' + (equity?.sampled ? t('sampledNote') : t('notSampled')) + '）'),
          ]),
          legend,
          addBar,
          h('div', {
            className: 'adc-inline-note', key: 'axishint', 'data-role': 'axis-hint',
          }, '两侧同为「倍数」口径（首日 = 1.00）：主策略/基准走左轴，标的默认走右轴，可逐线切换；'
            + '多条标的同时叠加时它们都在 1 附近起，能直接比高低。超额 = 对照线倍数 ÷ 策略倍数 − 1（括号内是倍数差）。'),
          bad
            ? h('div', { className: 'adc-empty', key: 'e' }, t('metricsBad'))
            : h(InteractiveChart, {
              key: 'c',
              chartId: 'equity',
              lines: visibleLines,
              dates,
              height: 340,
              ariaLabel: 'equity',
              emptyHint: '没有可画的权益曲线',
            }),
        ]),
        /* 老板 2026-12-04：交易复盘 —— 成交明细 + 点一行看它在标的 K 线上的位置 */
        h(TradePanel, {
          key: 'trades',
          book,
          error: tradeError,
          defaultFreq: tradeFreq,
        }),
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
                chartId: 'drawdown',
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
      /* 卡片制（老板 2026-12-04）：新建实例的运行方式 / 展开详情的实例 / 口径 ⓘ */
      const [mode, setMode] = useState('signal')
      const [openSlug, setOpenSlug] = useState(null)
      const [basisOpen, setBasisOpen] = useState(null)
      /* 新建面板默认收起（老板 2026-12-04：展开态把「监测实例」标题压住了） */
      const [newOpen, setNewOpen] = useState(false)
      /* 参数（老板 2026-12-04）：默认值来自该策略最近一次回测的 run.json.params */
      const [paramInfo, setParamInfo] = useState(null)
      const [paramDraft, setParamDraft] = useState({})
      const [paramOpen, setParamOpen] = useState(false)
      const [paramBusy, setParamBusy] = useState(false)

      const refreshRuns = useCallback(() => {
        let alive = true
        /* ⚠️ 成功时**不要** setError(null)：`act()` 的 finally 会调本函数，
           于是「启动失败：后端还不认 --mode …」这类人话提示刚设上就被清掉（2026-12-04 实测）。
           错误只在「动作开始」或「本次读取失败」时更新。 */
        apiGet('/monitor/runs?market=' + market)
          .then((data) => { if (alive) setRuns(data) })
          .catch((err) => { if (alive) setError('读取实例列表失败：' + String(err.message || err)) })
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

      /* 参数默认值 = 该策略**最近一次回测**的 run.json.params（老板 2026-12-04：
         signal_path 这类参数必须由调用方注入，策略自带的 DEFAULT_SIGNAL 是空串）。
         取不到就 found:false + hint —— 前端留空并提前提示，不让用户点了启动才发现。 */
      useEffect(() => {
        if (chosenStrategy === '') {
          setParamInfo(null)
          setParamDraft({})
          return undefined
        }
        let alive = true
        setParamBusy(true)
        apiGet('/monitor/params?market=' + market + '&strategy=' + encodeURIComponent(chosenStrategy))
          .then((data) => {
            if (!alive) return
            setParamInfo(data)
            setParamDraft(data?.found === true && data.params !== null && typeof data.params === 'object'
              ? { ...data.params }
              : {})
          })
          .catch(() => {
            if (!alive) return
            setParamInfo(null)
            setParamDraft({})
          })
          .finally(() => { if (alive) setParamBusy(false) })
        return () => { alive = false }
      }, [chosenStrategy, market])

      /** 草稿里的值都是输入框字符串：按原值类型还原（数字/布尔），空串视为没填。 */
      const buildParams = () => {
        const out = {}
        for (const [key, raw] of Object.entries(paramDraft)) {
          const original = paramInfo?.params?.[key]
          let value = raw
          if (typeof original === 'number') {
            const n = Number(raw)
            value = Number.isFinite(n) ? n : raw
          } else if (typeof original === 'boolean') {
            const text = String(raw).trim().toLowerCase()
            if (text === 'true') value = true
            else if (text === 'false') value = false
          }
          if (typeof value === 'string' && value.trim() === '') continue
          out[key] = value
        }
        return out
      }
      /** 这个策略是否「必须给 signal_path」：最近回测用过它就说明是硬参数。 */
      const needsSignalPath = paramInfo?.found === true
        && paramInfo?.params !== null && typeof paramInfo?.params === 'object'
        && Object.prototype.hasOwnProperty.call(paramInfo.params, 'signal_path')
      const signalDraft = typeof paramDraft.signal_path === 'string' ? paramDraft.signal_path.trim() : ''
      /* 用户是否**改过**参数：改过才在「继续/重启」时带参数（没改就按实例原来的跑法，不擅自改变语义）。 */
      const paramDirty = (() => {
        try {
          return JSON.stringify(paramDraft) !== JSON.stringify(paramInfo?.params ?? {})
        } catch {
          return true
        }
      })()
      /** 启动前的拦截：缺硬参数就别发请求（发了也只会跑成 bad_args）。 */
      const startBlocked = needsSignalPath && signalDraft === ''
        ? '这个策略必须提供 signal_path（最近回测 ' + String(paramInfo.run) + ' 用的是 '
          + String(paramInfo.signalFile ?? '—') + (paramInfo.signalRows ? '，' + paramInfo.signalRows + ' 行' : '')
          + '），现在为空 ⇒ 启动会直接 bad_args。展开「参数」填上，或点「用最近回测的值」恢复。'
        : null
      /** 参数区的摘要（折叠时也要能看清「这次会用哪份 signal」）。 */
      const paramSummaryText = (() => {
        if (paramBusy) return '参数：正在读该策略最近一次回测…'
        if (chosenStrategy === '') return '参数：选好策略后自动带出（默认取最近一次回测）'
        if (paramInfo === null) return '参数：读不到（/monitor/params 失败）—— 启动前请展开手动填'
        if (paramInfo.found !== true) return '⚠ 没找到回测参数：' + String(paramInfo.hint ?? '未知原因')
        const file = paramInfo.signalFile === null || paramInfo.signalFile === undefined
          ? (signalDraft === '' ? null : String(signalDraft).replace(/\\/g, '/').split('/').pop())
          : paramInfo.signalFile
        const rows = paramInfo.signalRows ? '（' + paramInfo.signalRows + ' 行）' : ''
        const source = '默认取自最近回测 ' + String(paramInfo.run)
        if (file === null) return source + '（该回测没有 signal_path）'
        return 'signal_path = ' + file + rows + ' · ' + source
          + (signalDraft === '' ? ' · ⚠ 已清空，启动会被拦下' : '')
      })()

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
        setError(null)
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
              mode: target.mode ?? mode,
              ...(Object.keys(buildParams()).length > 0 ? { params: buildParams() } : {}),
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
              /* 「继续该实例」必须按该实例自己的 mode 重传，否则会静默回落成 signal（Leader 2026-12-04） */
              mode: target.mode ?? 'signal',
              /* 用户**改过参数**才重传（没改就按原样继续，不擅自改变它的跑法） */
              ...(target.params !== undefined && Object.keys(target.params).length > 0 ? { params: target.params } : {}),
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
              mode: target.mode ?? mode,
              ...(target.params !== undefined && Object.keys(target.params).length > 0 ? { params: target.params } : {}),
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
      /* 🔴 2026-12-06（Magic 口径变更，合并 287f47ff）：操作单行的 `leverage` 现在是**执行层真实杠杆**，
         策略设计杠杆在 `leverage_strategy`；`margin_usdt` 的折算口径在 `margin_basis`。
         这里只把口径写进 title（鼠标悬停可见），**不动任何数据、不改列内容**。 */
      const levTitle = (r) => {
        const exec = (r && r.leverage !== null && r.leverage !== undefined) ? String(r.leverage) : ''
        const strat = (r && r.leverage_strategy !== null && r.leverage_strategy !== undefined) ? String(r.leverage_strategy) : ''
        if (exec === '') return '杠杆：本行未记录'
        return (strat !== '' && strat !== exec)
          ? ('执行杠杆 ' + exec + 'x（策略设计 ' + strat + 'x；本列按执行层显示）')
          : ('杠杆 ' + exec + 'x')
      }
      const marginTitle = (r) => {
        const b = (r && typeof r.margin_basis === 'string') ? r.margin_basis : ''
        if (b === 'exec_leverage') return '保证金 = 名义 ÷ 执行杠杆（真实保证金占用口径）'
        if (b === 'unknown') return '保证金：读不到执行杠杆 ⇒ 未折算（不凭空给数）'
        return '保证金 USDT'
      }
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
            h('td', { key: 'l', title: levTitle(r) }, levTxt(r.leverage)),
            h('td', { key: 'p' }, pxTxt(r.ref_px)),
            withAnchor
              ? h('td', { key: 'an', 'data-monitor-anchor': String(r.symbol ?? '') }, anchorCell(r.anchor, r.exit_state, r.side))
              : null,
            h('td', { key: 'n' }, numTxt(r.notional_usdt === null || r.notional_usdt === undefined ? null : Number(r.notional_usdt) * sc, 2)),
            h('td', { key: 'q' }, numTxt(r.qty === null || r.qty === undefined ? null : Number(r.qty) * sc, 6)),
            h('td', { key: 'm', title: marginTitle(r) }, numTxt(r.margin_usdt === null || r.margin_usdt === undefined ? null : Number(r.margin_usdt) * sc, 2)),
            h('td', { key: 'st' }, stopTxt(r)),
            h('td', { key: 'nt', className: 'adc-note' }, String(r.note ?? '')),
          ]))),
          ]))
      }

      const renderOrders = (rec, key) => {
        const o = ordersOf(rec)
        const headNote = o === null ? '该轮无操作单' : String(o.summary ?? '')
        if (o === null) {
          return h('div', { className: 'adc-livecat', key, 'data-monitor-orders': 'missing' }, [
            h('div', { className: 'adc-livecathead', key: 'h' }, [
              h('span', { className: 'adc-title', key: 't', style: { fontSize: '13px' } }, '怎么买 / 怎么卖'),
              h('span', { className: 'adc-note', key: 'n' }, headNote),
            ]),
            h('div', { className: 'adc-banner info', key: 'b' },
              '该轮记录是**旧格式**（没有 orders 字段）⇒ 只有目标权重，不编操作单；下一轮起自动带上。'),
          ])
        }
        const sc = scaleOf(o)
        const positions = o.positions ?? []
        const buys = o.buy ?? []
        const sells = o.sell ?? []
        /* 🔴 2026-12-06（Magic 口径变更）：每行有 `executable`（这批单会不会真发给交易所）与 `exec_basis`
           （为什么不会）。这里**只做展示层汇总**成一个徽章；旧记录没有这两个键 ⇒ 徽章不出现，页面与以前一模一样。
           数据一个字段都不改（`summary` 里那整句仍原样显示）。 */
        const allOrders = buys.concat(sells)
        const execFlag = allOrders.length === 0 ? null
          : allOrders.some((r) => r !== null && r !== undefined && r.executable === true)
        const execBasis = (allOrders.find((r) => r !== null && r !== undefined
          && typeof r.exec_basis === 'string' && r.exec_basis !== '') || {}).exec_basis || ''
        const execBadge = execFlag === null ? null : h('span', {
          className: 'adc-note', key: 'xb',
          'data-monitor-exec-badge': execFlag ? 'exec' : 'signal',
          title: execBasis || (execFlag ? '这些单会发给交易所' : '这些只是建议，不会发给交易所'),
          style: { color: execFlag ? '' : '#d97706', fontWeight: '600' },
        }, execFlag ? '可执行' : ('仅信号' + (execBasis === '' ? '' : '（不产生订单）')))
        const head = h('div', { className: 'adc-livecathead', key: 'h' }, [
          h('span', { className: 'adc-title', key: 't', style: { fontSize: '13px' } }, '怎么买 / 怎么卖'),
          execBadge,
          h('span', { className: 'adc-note', key: 'n' }, headNote),
        ])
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

      /* 顶部只留一行「这是建议、不会下单」；完整边界说明进 title 与每张卡的 ⓘ/详情抽屉 */
      const rule = h('div', {
        className: 'adc-note adc-liverule', key: 'rule', 'data-role': 'live-rule',
        title: '只产出信号：EXEC 恒 off；每策略独立隔离根（_state\\console_monitor\\<market>\\<slug>），'
          + '与生产 state（容器 /srv/adata、本机 apps\\live\\data）零共享；台账/持仓仍是事实，但不在本页改动。',
      }, '★ 建议，不会下单 · EXEC=off · 不读账户 · 不写事实表')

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

      /* ── 新建监测实例：默认收成一条工具条（点「＋ 新建监测实例」才展开） ────────────
         老板 2026-12-04：展开态的高面板把下面「监测实例 N/M」标题压住了，看着像"实例没了"。
         现在收起时只有按钮 + 将创建摘要；展开时四个下拉与两个按钮走**正常文档流**，把列表往下推。 */
      const newSummary = (chosenStrategy === '' ? '未选策略' : chosenStrategy)
        + ' · ' + String(engine || '—')
        + ' · ' + String(intervalSec) + 's · ' + (mode === 'virtual' ? '虚拟账户' : '信号扫描')
      const newBar = h('div', {
        className: 'adc-newbar',
        key: 'new',
        'data-monitor-new': market,
        'data-monitor-new-expanded': newOpen ? 'true' : 'false',
      }, [
        h('div', { className: 'adc-livecathead', key: 'h' }, [
          h('button', {
            type: 'button', className: 'adc-btn', key: 'toggle',
            'data-monitor-new-toggle': 'true',
            'aria-expanded': newOpen ? 'true' : 'false',
            title: newOpen ? '收起新建面板（列表回到原位）' : '展开新建面板：选策略 / 引擎 / 节奏 / 运行方式',
            onClick: () => setNewOpen((prev) => !prev),
          }, newOpen ? '▾ 收起' : '＋ 新建监测实例'),
          h('span', {
            className: 'adc-note adc-newbar-summary', key: 'sum', 'data-monitor-new-summary': 'true',
          }, '将创建：' + newSummary),
          h('span', { className: 'adc-spacer', key: 'sp' }),
          h('span', { className: 'adc-note', key: 'n' },
            '策略 ' + String(list.length) + ' 个 · 同一策略只允许一份 · 最多 ' + String(runs?.maxRuns ?? 4) + ' 份'),
        ]),
        newOpen
          ? h('div', { className: 'adc-newbar-body', key: 'body', 'data-monitor-new-body': 'true' }, [
            h('div', { className: 'adc-tools', key: 'row' }, [
              h('select', {
                key: 's', className: 'adc-input', style: { maxWidth: '340px' },
                'data-monitor-strategy': 'true',
                value: chosenStrategy,
                onChange: (event) => pickStrategy(event.target.value),
              }, [
                /* 记忆里的策略可能已经不在策略库（挪去 versions/ 或 _retired/）——
                   不补这个 option，<select> 会**显示成第一个选项**，于是「显示的策略」和「真会启动的策略」不是同一个
                   （2026-12-04 实测：显示 crypto_lsr_acd_4h_ex1_trim，实际还是 crypto_panic_rev_5m_2layer）。 */
                ...(chosenStrategy !== '' && !list.some((item) => item.name === chosenStrategy)
                  ? [h('option', { key: '__stale', value: chosenStrategy },
                    chosenStrategy + '（不在策略库：已退役或已挪走）')]
                  : []),
                ...list.slice(0, 200).map((item) => h('option', { key: item.name, value: item.name }, item.name)),
              ]),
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
              h('select', {
                key: 'm', className: 'adc-input', style: { maxWidth: '132px' },
                'data-monitor-mode-select': 'true',
                title: '运行方式：信号扫描=只出信号；虚拟账户=按目标模拟成交并记账（需后端 wt/live 已合入）',
                value: mode,
                onChange: (event) => setMode(event.target.value),
              }, [['signal', '信号扫描'], ['virtual', '虚拟账户']].map(([id, label]) =>
                h('option', { key: id, value: id }, label))),
              h('button', {
                type: 'button', className: 'adc-btn', key: 'start',
                'data-monitor-primary': 'true',
                'data-monitor-start': primaryKind,
                disabled: busy !== null || chosenStrategy === '',
                onClick: () => {
                  /* 缺硬参数就别发请求：后端只会跑成 bad_args，用户还以为是系统坏了。
                     新建 / 继续 / 重启三种动作都要过这一关（2026-12-04 实测：继续会绕过它）。 */
                  if (startBlocked !== null) {
                    setError(startBlocked)
                    setParamOpen(true)
                    return
                  }
                  const edited = paramDirty ? buildParams() : undefined
                  if (chosenRunning !== null) return act('restart', { slug: chosenRunning.slug, params: edited })
                  if (chosenStopped !== null) return act('resume', { ...chosenStopped, params: edited })
                  return act('start')
                },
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
            /* 参数区（老板 2026-12-04）：signal_path 这类参数必须由调用方注入，默认取该策略最近一次回测 */
            h('div', { className: 'adc-parambox', key: 'params', 'data-monitor-params': 'true' }, [
              h('div', { className: 'adc-paramhead', key: 'h' }, [
                h('button', {
                  type: 'button', className: 'adc-btn', key: 't',
                  'data-monitor-param-toggle': 'true',
                  'aria-expanded': paramOpen ? 'true' : 'false',
                  onClick: () => setParamOpen((prev) => !prev),
                }, paramOpen ? '▾ 收起参数' : '▴ 参数'),
                h('span', {
                  className: 'adc-note', key: 'sum', 'data-monitor-param-summary': 'true',
                }, paramSummaryText),
                paramInfo !== null && paramInfo.found === true
                  ? h('button', {
                    type: 'button', className: 'adc-btn', key: 'reset',
                    'data-monitor-param-reset': 'true',
                    title: '把参数恢复成该策略最近一次回测用的值',
                    onClick: () => setParamDraft({ ...paramInfo.params }),
                  }, '用最近回测的值')
                  : null,
              ]),
              paramOpen
                ? h('div', { className: 'adc-paramrows', key: 'rows', 'data-monitor-param-rows': 'true' },
                  Object.keys(paramDraft).length === 0
                    ? h('div', { className: 'adc-note', key: 'none' },
                      '没有可填的参数（该策略不需要注入；或没找到该策略的回测参数）')
                    : Object.keys(paramDraft).map((key) => h('label', {
                      className: 'adc-paramrow', key, 'data-monitor-param-key': key,
                    }, [
                      h('span', { className: 'adc-paramkey', key: 'k' }, key),
                      h('input', {
                        className: 'adc-input', key: 'v',
                        'data-monitor-param-input': key,
                        value: String(paramDraft[key] ?? ''),
                        onChange: (event) => setParamDraft((prev) => ({ ...prev, [key]: event.target.value })),
                      }),
                    ])))
                : null,
            ]),
          ])
          : null,
        /* 提示 / 错误 / 结果：折叠时也必须看得见（否则改完下拉就不知道结果） */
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

      /* ── 监测实例：卡片制（老板 2026-12-04：「一个策略一个卡片」）────────────────
         一张卡 = 一个实例；主界面只放 策略名 / 模式 / 轮数 / 关键数 / 状态徽章（只出现一次）/ 按钮，
         技术细节（隔离目录、jsonl 大小、rc/耗时、逐轮记录、怎么买怎么卖）全部进「详情」抽屉。 */
      const modeChip = (md, inferred) => {
        const isVirtual = String(md ?? 'signal') === 'virtual'
        /* 旧实例的 mode 是 null：页面按「信号扫描」展示，但必须**标明这是推断**，
           不许让人以为它当初就是按信号扫描建的（Leader 2026-12-04）。 */
        if (inferred === true) {
          return h('span', {
            className: 'adc-chip unknown',
            'data-monitor-mode-chip': 'signal',
            'data-monitor-mode-inferred': 'true',
            title: '该实例创建时没有记录运行方式（旧版本创建的），页面按「信号扫描」展示 —— '
              + '不代表当初就是按信号扫描建的；它没有账本，所以也读不到虚拟账户数据。',
          }, '信号扫描·未记录')
        }
        return h('span', {
          className: 'adc-modechip',
          'data-monitor-mode-chip': isVirtual ? 'virtual' : 'signal',
          title: isVirtual
            ? '虚拟账户：按目标模拟成交并记账（不接交易所账户、不下单）'
            : '信号扫描：只算目标权重与操作单，不记账',
        }, isVirtual ? '虚拟账户' : '信号扫描')
      }
      /* 单轮耗时分级（相对节奏 + 绝对阈值）：
         · 慢（橙）：≥ 节奏 80%（一轮跑不完一个节奏，会被压轮）或 ≥2 分钟
         · 偏慢（灰黄）：≥ 节奏 25% 或 ≥1 分钟 —— 1m 策略 15.7s/60s = 26% 属于这一档 */
      const slowInfoOf = (run) => {
        const ms = Number(run?.lastMs)
        if (!Number.isFinite(ms) || ms <= 0) return null
        const intervalSec = Number(run?.interval)
        const ratio = Number.isFinite(intervalSec) && intervalSec > 0 ? ms / (intervalSec * 1000) : null
        let tier = null
        if ((ratio !== null && ratio >= 0.8) || ms >= 120_000) tier = 'slow'
        else if ((ratio !== null && ratio >= 0.25) || ms >= 60_000) tier = 'lag'
        if (tier === null) return null
        const seconds = ms >= 60_000 ? Math.round(ms / 1000) + 's' : (ms / 1000).toFixed(0) + 's'
        const label = (tier === 'slow' ? '慢 ' : '偏慢 ') + seconds
        const title = '本轮耗时 ' + (ms / 1000).toFixed(1) + 's'
          + (ratio === null ? '' : '（节奏 ' + String(intervalSec) + 's 的 ' + (ratio * 100).toFixed(0) + '%）')
          + (tier === 'slow' ? '；一轮跑不完一个节奏，会被压轮/顺延' : '；单轮吃掉的节奏比例偏高')
          + '。常见原因：策略频率高、预热根数多、标的数多、数据量大 —— 点「详情」看 rc 与逐轮耗时。'
        return { label, title, ms, ratio, tier }
      }
      const slowNoteOf = (run) => {
        const info = slowInfoOf(run)
        if (info === null) return null
        return h('div', {
          className: 'adc-banner warn', key: 'slownote', 'data-monitor-slow-note': info.tier,
        }, (info.tier === 'slow' ? '慢：' : '偏慢：') + '本轮耗时 ' + (info.ms / 1000).toFixed(1) + 's'
          + (info.ratio === null ? '' : '（节奏 ' + String(run.interval) + 's 的 ' + (info.ratio * 100).toFixed(0) + '%）')
          + (info.tier === 'slow' ? ' —— 一轮跑不完一个节奏，会被压轮/顺延。' : ' —— 单轮吃掉的节奏比例偏高。')
          + '常见原因：策略频率高、预热根数多、标的数多、数据量大。')
      }
      /** 详情里「本次用的是哪份参数」。后端还没写就如实说未记录，不编。 */
      const paramsLineOf = (run) => {
        const source = run?.paramsSource ?? null
        const file = typeof run?.signalPath === 'string' && run.signalPath !== ''
          ? String(run.signalPath).replace(/\\/g, '/').split('/').pop()
          : null
        const rows = run?.signalRows ? '（' + run.signalRows + ' 行）' : ''
        if (file === null && source === null) {
          return h('div', { className: 'adc-note', key: 'pl', 'data-monitor-params-line': 'none' },
            '本次参数：未记录（后端还没写 params_source / signal_path —— 该能力在 wt/live 分支）')
        }
        const sourceText = source === 'last_run'
          ? '取自最近回测'
          : (source === 'console_start' ? '控制台启动时填的' : String(source ?? '来源未标注'))
        if (file === null) {
          return h('div', {
            className: 'adc-note adc-paramline', key: 'pl', 'data-monitor-params-line': source ?? 'unknown',
          }, '本次参数：来源『' + sourceText + '』；signal_path 未记录（后端还没把信号表路径写进状态 —— 该能力在 wt/live 分支）')
        }
        return h('div', {
          className: 'adc-note adc-paramline', key: 'pl', 'data-monitor-params-line': source ?? 'unknown',
        }, '本次参数：signal_path = ' + file + rows + ' · ' + sourceText)
      }
      /** 失败要能指导操作：缺什么 + 去哪填 + 该策略最近回测用的是什么（老板 2026-12-04）。 */
      const failureHintOf = (rec) => {
        if (rec === null || rec === undefined) return null
        const text = String(rec.reason ?? '') + ' ' + String(rec.code ?? '')
        if (!/(signal_path|params_missing|bad_args|params)/i.test(text)) return null
        const same = paramInfo !== null && selectedRun !== null && paramInfo.strategy === selectedRun.strategy
        return h('div', {
          className: 'adc-banner warn', key: 'gh', 'data-monitor-failure-hint': String(rec.code ?? 'params'),
        }, [
          h('div', { key: 'a' }, '怎么修：展开「＋ 新建监测实例」→「参数」→ 填 signal_path（或点「用最近回测的值」），再启动。'),
          h('div', { key: 'b', className: 'adc-note' },
            same && paramInfo.found === true
              ? '该策略最近回测 ' + String(paramInfo.run) + ' 用的是 ' + String(paramInfo.signalPath ?? '—')
                + (paramInfo.signalRows ? '（' + paramInfo.signalRows + ' 行）' : '')
              : '在策略下拉里选「' + String(selectedRun?.strategy ?? '该策略') + '」，参数会自动带出它最近一次回测的值。'),
        ])
      }
      /* 迷你权益曲线（虚拟账户卡）：points 来自账本 equity_curve，SVG 折线，不做插值 */
      const sparkOf = (points) => {
        const nums = (Array.isArray(points) ? points : []).map((row) => {
          if (Array.isArray(row)) return Number(row[1] ?? row[0])
          if (row !== null && typeof row === 'object') return Number(row.equity ?? row.value ?? row.y ?? NaN)
          return Number(row)
        }).filter((v) => Number.isFinite(v))
        if (nums.length < 2) return null
        const min = Math.min(...nums)
        const max = Math.max(...nums)
        const span = max - min || 1
        const w = 100
        const hgt = 26
        const d = nums.map((v, i) => (i === 0 ? 'M' : 'L')
          + (i / (nums.length - 1) * w).toFixed(1) + ' ' + (hgt - (v - min) / span * hgt).toFixed(1)).join(' ')
        const up = nums[nums.length - 1] >= nums[0]
        return h('svg', { className: 'adc-spark', viewBox: '0 0 ' + w + ' ' + hgt, 'aria-hidden': true },
          h('path', { d, fill: 'none', stroke: up ? '#3fb950' : '#ff7b72', strokeWidth: '1.4' }))
      }
      const cardOf = (run) => {
        const key = String(run.slug ?? '')
        const running = run.running === true
        const virtual = run.virtual ?? null
        const modeRecorded = run.mode === 'virtual' || run.mode === 'signal'
        const isVirtual = run.mode === 'virtual' || virtual !== null
        /* 推断：mode 没记录、也没有账本 ⇒ 页面按信号扫描展示，但要标明是推断 */
        const modeInferred = !modeRecorded && virtual === null
        const slow = slowInfoOf(run)
        /* 本次用的是哪份信号表（老板 2026-12-04：同一策略不同参数必须能分辨） */
        const signalName = typeof run.signalPath === 'string' && run.signalPath !== ''
          ? String(run.signalPath).replace(/\\/g, '/').split('/').pop()
          : null
        const hlt = run.health ?? null
        const showHealth = hlt !== null && hlt.level !== undefined && ['bad', 'warn'].includes(String(hlt.level))
        const rounds = Number(run.rounds ?? 0)
        const nums = isVirtual && virtual !== null
          ? [
            ['权益 (USDT)', fmtNum(virtual.equity, 2)],
            ['收益率', virtual.ret_pct === null || virtual.ret_pct === undefined
              ? '—' : (Number(virtual.ret_pct) >= 0 ? '+' : '') + Number(virtual.ret_pct).toFixed(2) + '%'],
            ['敞口', virtual.exposure === null || virtual.exposure === undefined ? '—' : Number(virtual.exposure).toFixed(2) + 'x'],
            ['现金', fmtNum(virtual.cash, 2)],
            ['持仓', String(virtual.positions_n ?? 0) + ' 只'],
          ]
          : (isVirtual
            ? [
              ['虚拟账户', '账本未生成'],
              ['轮数', String(rounds)],
              ['本轮目标', (run.targetsN === null || run.targetsN === undefined) ? '—' : String(run.targetsN) + ' 只'],
              ['本轮要下', (run.ordersN === null || run.ordersN === undefined) ? '—'
                : (run.ordersN === 0 ? '无' : String(run.ordersN) + ' 笔')],
            ]
            : [
            ['本轮目标', (run.targetsN === null || run.targetsN === undefined) ? '—' : String(run.targetsN) + ' 只'],
            ['总敞口 gross', (run.gross === null || run.gross === undefined) ? '—' : Number(run.gross).toFixed(2)],
            ['本轮要下', (run.ordersN === null || run.ordersN === undefined) ? '—'
              : (run.ordersN === 0 ? '无' : String(run.ordersN) + ' 笔')],
            ['轮数', String(rounds)],
          ])
        return h('div', {
          className: 'adc-mcard' + (running ? ' is-running' : ''),
          key: 'card:' + key,
          'data-monitor-card': 'true',
          'data-monitor-run': key,
          'data-monitor-run-status': running ? 'running' : 'stopped',
          'data-monitor-mode': isVirtual ? 'virtual' : 'signal',
        }, [
          h('div', { className: 'adc-mcardhead', key: 'h' }, [
            h('span', { className: 'adc-dot', key: 'd', 'data-run-dot': running ? 'on' : 'off' }),
            h('span', { className: 'adc-mcardname', key: 'n', title: key }, String(run.strategy ?? '') || '(旧单策略根)'),
            modeChip(isVirtual ? 'virtual' : 'signal', modeInferred),
            h('span', { className: 'adc-chip ' + (running ? 'ok' : 'unknown'), key: 's' },
              running ? '在跑' : '已停止'),
            showHealth
              ? h('span', { className: 'adc-chip ' + (String(hlt.level) === 'bad' ? 'bad' : 'dormant'), key: 'hl', 'data-monitor-health': String(hlt.level) },
                String(hlt.level) === 'bad' ? '健康异常' : '健康注意')
              : null,
            h('span', { className: 'adc-spacer', key: 'sp' }),
            h('button', {
              type: 'button', className: 'adc-btn adc-basisbtn', key: 'i',
              'data-monitor-basis': key,
              title: '口径说明（成交价 / 成本 / 计价）',
              onClick: () => setBasisOpen(basisOpen === key ? null : key),
            }, 'ⓘ'),
          ]),
          h('div', { className: 'adc-mcardmeta', key: 'm', 'data-monitor-card-meta': signalName ?? '' },
            [String(run.engine ?? '—'),
              (run.interval === null || run.interval === undefined ? '—' : String(run.interval) + 's'),
              String(rounds) + ' 轮',
              isVirtual ? '虚拟账户' : (modeInferred ? '信号扫描（未记录模式）' : '信号扫描'),
              signalName === null ? null : 'signal ' + signalName].filter((part) => part !== null).join(' · ')),
          h('div', { className: 'adc-mcardnums', key: 'num' },
            nums.map(([label, value], i) => h('div', { className: 'adc-mcardnum', key: i }, [
              h('span', { className: 'adc-mlabel', key: 'l' }, label),
              h('b', { key: 'v' }, value),
            ]))),
          isVirtual
            ? h('div', { className: 'adc-mcardspark', key: 'spk' },
              sparkOf(virtual?.spark) ?? h('span', { className: 'adc-note' }, '还没有权益曲线（跑够两轮才有）'))
            : null,
          h('div', { className: 'adc-mcardfoot', key: 'f' }, [
            h('span', { className: 'adc-note', key: 't' },
              '上轮 ' + (run.lastTs === null || run.lastTs === undefined
                ? '—' : String(run.lastTs).slice(5, 16).replace('T', ' ')) + '（北京）'
              + (run.lastMs === null || run.lastMs === undefined ? '' : ' · ' + String(run.lastMs) + 'ms')),
            slow === null
              ? null
              : h('span', {
                className: 'adc-chip ' + (slow.tier === 'slow' ? 'slow' : 'lag'), key: 'slow',
                'data-monitor-slow': slow.tier,
                'data-monitor-slow-slug': key,
                title: slow.title,
              }, slow.label),
            h('span', { className: 'adc-spacer', key: 'sp' }),
            running
              ? h('button', {
                type: 'button', className: 'adc-btn', key: 'restart',
                'data-monitor-restart': key, disabled: busy !== null,
                onClick: () => act('restart', run),
              }, '重启')
              : h('button', {
                type: 'button', className: 'adc-btn', key: 'resume',
                'data-monitor-resume': key, disabled: busy !== null,
                onClick: () => act('resume', run),
              }, '继续'),
            h('button', {
              type: 'button', className: 'adc-btn', key: 'once',
              'data-monitor-once-card': key, disabled: busy !== null,
              onClick: () => act('once', { slug: key, strategy: run.strategy, engine: run.engine }),
            }, '跑一轮'),
            running
              ? null
              : (removeArmed === key
                ? h('button', {
                  type: 'button', className: 'adc-btn adc-danger', key: 'rm2',
                  'data-monitor-remove-confirm': key, disabled: busy !== null,
                  onClick: () => act('remove', { slug: key }),
                }, '确认删除')
                : h('button', {
                  type: 'button', className: 'adc-btn', key: 'rm',
                  'data-monitor-remove': key, disabled: busy !== null,
                  onClick: () => setRemoveArmed(key),
                }, '删除')),
            h('button', {
              type: 'button', className: 'adc-btn', key: 'detail',
              'data-monitor-detail': key,
              'aria-pressed': openSlug === key ? 'true' : 'false',
              onClick: () => {
                setPick(key)
                setOpenSlug(openSlug === key ? null : key)
              },
            }, openSlug === key ? '收起' : '详情'),
          ]),
          basisOpen === key
            ? h('div', { className: 'adc-basisbox', key: 'basis', 'data-monitor-basis-box': key },
              virtual?.basis ?? (isVirtual
                ? '虚拟账本还没写出 basis（口径说明不可用）'
                : '信号扫描：只算目标权重与操作单，不记账、不模拟成交。'
                  + (modeInferred
                    ? '\n⚠ 这个实例创建时没有记录运行方式（旧版本），页面按「信号扫描」展示 —— 不代表当初就是按信号扫描建的。'
                    : '')))
            : null,
        ])
      }
      const runsBlock = h('div', { className: 'adc-cards-wrap', key: 'runs', 'data-monitor-runs': market }, [
        h('div', { className: 'adc-colhead', key: 'h', 'data-monitor-runs-head': 'true' }, [
          h('span', { key: 't' }, '监测实例'),
          h('span', { className: 'adc-chip ' + (runningRuns.length > 0 ? 'ok' : 'unknown'), key: 'c' },
            '运行中 ' + String(runningRuns.length) + ' / ' + String(runList.length)),
          h('span', { className: 'adc-spacer', key: 'sp' }),
          h('span', { className: 'adc-note', key: 'n' }, '点「详情」看技术细节、逐轮记录与怎么买怎么卖'),
        ]),
        runList.length === 0
          ? h('div', { className: 'adc-empty', key: 'e', 'data-monitor-runs-empty': 'true' },
            '还没有监测实例 —— 在上面选好策略点「启动监测」')
          : h('div', { className: 'adc-cards', key: 'cards' }, runList.map(cardOf)),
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
        lastComputed ? null : failureHintOf(last),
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
      /* 详情抽屉：技术细节只在这里出现（隔离目录 / jsonl / rc·耗时 / 逐轮 / 怎么买怎么卖） */
      const drawer = openSlug === null
        ? null
        : h('div', { className: 'adc-drawer', key: 'drawer', 'data-monitor-drawer': openSlug }, [
          h('div', { className: 'adc-drawerhead', key: 'h' }, [
            h('span', { className: 'adc-title', key: 't', style: { fontSize: '13px' } }, '实例详情：' + selectedTitle),
            h('span', { className: 'adc-spacer', key: 'sp' }),
            h('button', {
              type: 'button', className: 'adc-btn', key: 'x', 'data-monitor-drawer-close': 'true',
              onClick: () => setOpenSlug(null),
            }, '收起详情'),
          ]),
          selectedRun === null ? h('div', { className: 'adc-empty', key: 'e' }, '这个实例已经不在列表里') : statusBar,
          selectedRun === null ? null : slowNoteOf(selectedRun),
          selectedRun === null ? null : paramsLineOf(selectedRun),
          selectedRun !== null && lastComputed ? renderOrders(last, 'orders-last') : null,
          selectedRun === null ? null : targetBlock,
          selectedRun === null ? null : flow,
          selectedRun === null ? null : whyBlock,
        ])

      return h('div', { className: 'adc-section', 'data-section': 'live', 'data-live-market': market }, [
        rule,
        marketTabs,
        newBar,
        runsBlock,
        drawer,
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
      /* 家族树：展开集合（**默认空 = 全部收起**，老板 12-03 口径）+ 置顶（localStorage）
         + 精确分类覆盖表（Javes 产出 group_overrides.json ⇒ /api/groups） */
      const [expandedFamilies, setExpandedFamilies] = useState(() => new Set())
      const [pinnedFamilies, setPinnedFamilies] = useState(() => {
        try {
          const raw = window.localStorage.getItem('adata-console:family-pins')
          const parsed = raw === null ? [] : JSON.parse(raw)
          return Array.isArray(parsed) ? parsed.filter((row) => typeof row === 'string') : []
        } catch {
          return []
        }
      })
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
          let lastActive = ''
          for (const name of members) {
            const row = rowByName.get(name)
            runs += Number(row?.runs ?? 0)
            const when = String(row?.latest?.when ?? '')
            if (when > lastActive) lastActive = when
          }
          out.push({ key, label: single ? members[0] : key, members, runs, single, lastActive })
        }
        /* 排序（老板 12-03）：置顶家族最前，其余按**家族最新活跃时间**倒序（不是 run 数） */
        out.sort((a, b) => {
          const pinA = pinnedFamilies.indexOf(a.key)
          const pinB = pinnedFamilies.indexOf(b.key)
          const hasA = pinA >= 0
          const hasB = pinB >= 0
          if (hasA !== hasB) return hasA ? -1 : 1
          if (hasA && hasB) return pinA - pinB
          if (a.lastActive !== b.lastActive) return a.lastActive < b.lastActive ? 1 : -1
          if (a.single !== b.single) return a.single ? 1 : -1
          return a.label.localeCompare(b.label)
        })
        return out
      }, [strategyRows, overrides, rowByName, pinnedFamilies])

      /* 选中策略所在家族自动展开，别让选中项藏在折叠里 */
      useEffect(() => {
        if (selected === null || familyGroups.length === 0) return
        const hit = familyGroups.find((group) => !group.single && group.members.includes(selected))
        if (hit === undefined) return
        setExpandedFamilies((prev) => {
          if (prev.has(hit.key)) return prev
          const next = new Set(prev)
          next.add(hit.key)
          return next
        })
      }, [selected, familyGroups])

      const toggleFamily = useCallback((groupKey) => {
        setExpandedFamilies((prev) => {
          const next = new Set(prev)
          if (next.has(groupKey)) next.delete(groupKey)
          else next.add(groupKey)
          return next
        })
      }, [])

      /** 置顶/取消置顶（写 localStorage，刷新后还在）。 */
      const togglePinFamily = useCallback((groupKey) => {
        setPinnedFamilies((prev) => {
          const next = prev.includes(groupKey) ? prev.filter((row) => row !== groupKey) : [...prev, groupKey]
          try {
            window.localStorage.setItem('adata-console:family-pins', JSON.stringify(next))
          } catch {
            /* 隐私模式下写不了 localStorage 就算了，不影响本次会话 */
          }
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
          /* 默认全部收起（老板 12-03）；搜索时自动展开命中家族 */
          const expanded = searching || expandedFamilies.has(group.key)
          out.push({
            key: 'f:' + group.key,
            kind: 'family',
            groupKey: group.key,
            label: group.label,
            count: group.members.length,
            runs: group.runs,
            lastActive: group.lastActive,
            pinned: pinnedFamilies.includes(group.key),
            expanded,
          })
          if (!expanded) continue
          for (const name of group.members) {
            const row = rowByName.get(name)
            if (row !== undefined) out.push({ key: 'x:' + group.key + ':' + name, kind: 'strategy', row, selected })
          }
        }
        return out
      }, [familyGroups, expandedFamilies, pinnedFamilies, rowByName, selected, query])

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
                onPin: togglePinFamily,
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
