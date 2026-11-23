# dsh_chart_board — K 线看板（DSH 插件）

站在**现有仪表台**里的看行情面板：选市场 / 标的 / 周期，看 K 线 + 成交量 + 指标副图，
十字光标、缩放拖动、周期切换。**打开仪表台 → 点「K 线看板」分区就能看到**（不是另开一个 tab）。

**v1.2.0（2026-11-14）起 = 可配置指标库**：指标不再硬编码 6 个，而是按市场（当前 `crypto`）
一族一个文件夹、变体同放的**指标库**（`indicators/`），全部参数可调；工具栏「指标库…」弹窗按族选加，
主图/每个副图**左侧标题行内有「⚙ 设置」**（调参、加/删横向边界线、移除指标）；回测的**开平仓点可一键导入** K 线。
**v1.2.1（同日）= 交互修正**：指标库与回测选择改成居中弹窗+卡片；导入回测自动**跳到该时段**并可「回到最新」；
弹窗内可**一键清除成交点**；主图高度预算 + 副图上限 6，加指标不再把 K 线挤成 0 高。
**v1.2.2（同日）= 年度截取**：工具栏「年度」下拉可**只看某个 UTC 年**（选年 = 自动切日线并把窗口右端收到次年
1/1，选「全部」回到最新并恢复原周期/根数）；年度内换周期会自动按该年根数收缩/提示上限。
**v1.2.3 / v1.2.4（同日）= 参数与读数**：参数与边界线改**纯手输文本框**（无 number 滚轮，浮点 0.001、整数只收整数）；
主图标题行右侧常驻**涨跌幅 / 振幅**并随十字光标换一根（v1.2.4 修掉「公开 chart 没有 getCrosshair」导致的静默不更新）。
**v1.2.5（同日）= 界面收纳**：顶部黄色「只接通加密」说明可隐藏（工具栏「仅加密说明」恢复），
设置栏可收起成一行摘要（`标的 · 周期 · 根数`），偏好存 `cb.ui.v1`。
**v1.2.6（2026-11-15）= 逐根演练（Replay）**：填开始日期后只揭示到该日第一根，每根必须选 开多/开空/平仓/略过；
100 USDT 起步、固定 10 USDT 保证金 × 10 倍、次根开盘成交、当根收盘结算、含影线强平；结束出绩效，图上 B/S 标注。
**v1.2.8（2026-11-15）= 演练续跑加固**：未来 K 线改为**按需分段加载**（不再固定 750 根就走到头），
到数据末端明确提示；结束弹窗加「再来一次」（同日期重置到开始根）；强平标记按实际强平价画。
**v1.2.9（2026-11-15）= 强平价不再误读**：HUD 由「强平 X」改「强平价 X（±10.0%）」，持仓时主图叠加
红色虚线标注强平价；真触发强平时弹提示条（方向/开仓价→强平价/亏损额）。
**v1.2.7（2026-11-15）= 演练（Replay）完善**：逐根揭示（未来 K 线不下发、指标只算到当前根），
每根必须选 开多/开空/平仓/略过 才看下一根；100 USDT 起步、固定 10 USDT 保证金 × 10 倍、0.05%/边手续费、
**次根开盘成交、当根收盘结算、含影线强平**；结束弹窗出绩效并可导出 CSV，图上可用 **B/S** 标出开平仓；
刷新页面可从上次那根继续，支持 `1/2/3/空格` 快捷键。
**v1.3.0（2026-11-16）= 价格相关系数**：新增 `corr/price_corr`（CTI，N 根收盘价与时间序号的 Pearson
相关，−1..+1），指标库 11 族 / 13 变体；窗口含当前根、前 N−1 根为空，与 ER/VHF 互补。
**v1.4.0（2026-11-17）= VWAP 成交量加权均价**：新增 `vwap/vwap` —— **一个指标、三根不同周期**
的滚动 VWAP（参数 `p1/p2/p3`，默认 20/60/120，三条线各自可调）；PV 优先用 `turnover`
（= 报价币成交额 `quote_volume`），缺失时回退 `(H+L+C)/3×V`；指标库 12 族 / 14 变体、7 个自研 cb 指标。

- 定位：**看行情 + 验证信号**（不做自由画线工具、不做多标的对比、不做多窗口）。
- 范围：**加密域已通**（`ducklake_crypto_v2.kline`，时间轴 **UTC naive**）；
  A 股 / 期货**未接**——这两个域目前没有 K 线查询 CLI，看板把它们在 `/markets` 里标
  `enabled:false` + `reason`，架构留位，补通道后只需在 `engine.js` 的 `MARKETS` 里改一行。
- 形态 = **新包 + 仪表台极小挂载点**：看板代码全在本包（含第三方 240 KB），
  仪表台 `ui/client.js` 只加 ~60 行（第五个分区按钮 + 容器 + `require.async` 懒加载 + 缺包提示）。

## 目录

```
apps/dsh_chart_board/                 Host 半（Node ESM，ctx.webServer 路由）
  engine.js                           /chart-board 与 /chart-board/api/*；md_tools 调用 + LRU 缓存 + 令牌栅栏
  index.js                            Cordis 插件入口（inject: webServer/connection；engine 带 ?v= cache-buster）
  cordis.patch.yml                    顶层数组 patch（insert id: chart-board + config）
  data/symbols.json                   标的清单快照（522 个，由 tools/gen-symbols.py 生成）
  tools/gen-symbols.py                清单生成器（只读 lake；可复跑）
  tools/build-vendor-chunk.mjs        第三方 UMD → 包内 chunk（带外壳；可复跑）
  tools/build-indicator-chunk.mjs     **指标库 → ui\\client.indicators.js**（schema/README 覆盖/sourceHash；`--check` 给门禁）
  tools/lib/library-hash.mjs          指标库指纹（Host `/api/indicators` 与构建器共用，只此一份）
  tools/selftest-indicators-lib.mjs   指标库自检：chunk 可执行 + meta 齐全 + 7 个 cb 指标逐点对拍
  tools/verify-chunk.mjs              chunk/模块加载回归（复刻 dsh-client-modules 语义）
  tools/check-client-plugin-shape.mjs 判据 0a（静态）：每个 dsh.client 包的 factory 返回值必须是 Cordis 插件
  tools/verify-plugin-load.mjs       判据 0b（动态）：按真实 boot graph 逐包 import 一次，形态不符即红
  tools/verify-real-gui.mjs           真 GUI 端到端：headless Chrome 进 3080 仪表台 → 打开看板 → 交互压测（含新 UI 四组功能 + 负例）
  tools/lib/client-loader.mjs        上面三个工具共用的迷你加载器 + 插件形态判据（语义只此一份）
  tools/selftest-host.mjs             Host 路由全量自检（fake ctx + fake req/res，**58 项**）
  tools/selftest-data.py              判据 2：bar 逐位对拍 lake（只读 SQL）
  tools/selftest-indicators.mjs       判据 3 上半：从 UMD 里取库真实 MACD/KDJ calc
  tools/selftest-indicators.py        判据 3 下半：独立实现对拍（≤1e-6）
  indicators/                         **指标库源码（按市场分目录；一族一文件夹，变体同放）**
    README.md                         契约：JSON 字段表 / 参数 schema / 新增 4 步 / 为什么构建
    crypto/README.md                  市场清单（当前 12 族）
    crypto/<family>/README.md         族说明（口径 + 参数语义 + 变体差异）
    crypto/<family>/<id>.json         变体声明（参数范围/默认值/图形/默认边界线）
    crypto/<family>/<id>.calc.mjs     自研算法（仅 engine:"cb"；纯函数、零 import）
  ui/client.indicators.js             **构建产物（勿手改）**：库 + 算法 + `sourceHash`，页面懒加载
  LICENSE-klinecharts.txt             随包分发的 Apache-2.0 全文（上游原样）
  NOTICE-klinecharts.txt              上游 NOTICE 原文（Apache-2.0 §4(d) 义务）
  THIRD-PARTY-NOTICES.md              第三方清单与义务、升级/回滚
  ui/                                 Client 半（浏览器）
    client.js                         看板 React 组件（导出 ChartBoardPanel=错误边界 / ChartBoardInner / loadVendor）
    client.vendor-klinecharts.js      ⚠️ 第三方 UMD 原文 + 3 行 __ModuleLoader__ 外壳（240,643 B）
    cordis.patch.yml                  insert id: chart-board-ui（必须进 boot graph，否则 importChunk 被拒）
    index.js                          空 apply（只为让包 id 进图）
    package.json                      dsh.client{platform:'web', immediately:false}
```

## 安装前自检（先跑判据，再装）

**装之前必须跑这两条**（各 <1 秒，实测 0.08s / 0.07s；纯 Node，不需要 DSH 在跑、不碰 profile）。它们查的是
**客户端插件形态**：声明 `dsh.client` 的包会被 DSH 当作 **Cordis 插件**加载，模块 `factory` 的返回值
必须是「**函数**」或「**对象且带 `apply(ctx)`**」。**返回普通对象但没有 `apply` ⇒ 整个客户端插件树
加载失败 ⇒ 仪表台白屏**（2026-11-12 事故；来回经过见 `工作区\K线看板实现_20261112\交付报告.md` §6）。

| 判据 | 类型 | 命令 | 期望读数 |
|:--|:--|:--|:--|
| 插件形态（逐包隔离） | **静态** | `node apps\dsh_chart_board\tools\check-client-plugin-shape.mjs` | `SELFTEST PASS 7/7` + `RESULT PASS 3/3 个包通过，0 项失败（包侧）`，rc=0 |
| 插件形态（真实 boot graph） | **动态** | `node apps\dsh_chart_board\tools\verify-plugin-load.mjs` | `SELFTEST PASS 3/3` + `RESULT PASS 3/3 个包通过，0 项失败`，rc=0 |

判红时长这样（**点名包 + 文件 + 实际形态**，rc=1）：

```
FAIL   @local/xxx-ui
       文件：…\ui\client.js
       形态：object{Panel,version} · apply=undefined
       理由：不是合法 Cordis 插件：invalid plugin, expect function or object with an "apply" method, received object
```

- **静态**：每个包各在一个干净 vm 里跑，互不污染、定位准 —— 提交前/CI 用这条。
- **动态**：把所有 web 包组进**同一张模块表**（等同宿主 boot graph），逐包 `import`（等同宿主
  `modules.import(id)`），再验跨包 `require.async('@local/dsh-chart-board-ui')` —— 交付前用这条。
- `undefined` **不算过**：真实 runner 对"factory 没 return"有专门报错
  （``client half returned `undefined` — did you forget `return`?``），两个工具都按更严的这条判。
- 想证明"判据真的会红"：`--fixture object-no-apply`（静态，rc=1），或 `--root <一份故意写坏的树>`
  （静态/动态都支持；样例在 `工作区\K线看板实现_20261112\_evidence\fault-injection\`）。
- 判据源 = 本机 DSH 的 `dsh-cordis-client-runner\lib\client.js::isDynamicCordisPlugin` +
  `cordis\lib\index.js::resolve`；DSH 升级后要按 `tools\lib\client-loader.mjs` 顶部行号复核一遍。

## 安装（两半都要装）

```powershell
# 1) Host 半
plugin_manager action=install_bundle target=E:\A-data\apps\dsh_chart_board
# 2) Client 半
plugin_manager action=install_bundle target=E:\A-data\apps\dsh_chart_board\ui
```

装完 `list_bundles` 应出现 `@local/dsh-chart-board`、`@local/dsh-chart-board-ui`，且
`list_plugins` 里两者 `enabled` + `fiberPhase: active`。**bundle 是 junction，不是拷贝**
（改仓内文件即改运行中的插件）。

改代码后热更：Host 半 `index.js` 用 `?v=<ts>` cache-buster 重新 import `engine.js`，
**停用→启用**即生效（`set_bundle target=@local/dsh-chart-board enabled=false` 再 `true`）；
Client 半同理（`@local/dsh-chart-board-ui`）。**无需重启 DSH**。

## 卸载 / 回滚

```powershell
plugin_manager action=remove_bundle target=@local/dsh-chart-board-ui
plugin_manager action=remove_bundle target=@local/dsh-chart-board
# 仪表台第五分区（可选，卸干净时做）：还原挂载点
git -C E:\A-data checkout -- apps/dsh_adata_console/ui/client.js
```

只卸 UI 半：仪表台会显示「看板插件未安装/未加载 + 安装命令」，**其余四个分区不受影响**（懒加载 + try/catch 兜住）。

## 数据通路（只读，不碰写入链）

```
浏览器 → GET /chart-board/api/kline?market=crypto&symbol=BTCUSDT&freq=1h&limit=500
       → engine.fetchKline → spawn md_tools.exe crypto query --symbol .. --freq .. --start .. --limit ..
         --out <临时 CSV> --json → 解析 12 列 CSV → 裁上界/去重/排序/取尾 limit → JSON
       → 浏览器侧 toKLineBars() 映射成 KLineChart 的 {timestamp,open,high,low,close,volume,turnover}
```

- **唯一取数通道**：`md_tools crypto query`（只读 lake `crypto`）；本包不直连 DuckDB、不写任何数据。
- **窗口算法**：`[endRef − (limit + lagBars) × barMs, endRef)`，`lagBars = ceil(48h / barMs)`，
  只传 `--start` + `--limit spanBars`，**不传 `--end`**，上界与"取最新"由 JS 侧裁。原因（两条实测坑）：
  1. `--end` 是**日粒度含当日**（`crypto.rs:1509-1514`：`ts < CAST(? AS TIMESTAMP) + INTERVAL 1 DAY`）⇒ 传 `--end` 会多拿一天；
  2. `--limit` 是"从最早开始取 n 行"⇒ 直接用它拿不到最新，必须先给 `--start` 再取尾部。
- **缓存**：LRU，`cacheTtlMs=60000`、`cacheMax=64`，同 key 并发请求合并（`pending`）；
  `POST /chart-board/api/cache/clear` 手动清。命中时 `meta.cached=true` + `cachedAgeMs`。
- **上限**：`defaultBars=500`、`maxBars=1500`（超出 → `bad_limit`）；`spanBars` 硬顶 20000 行，防无界取数。
- **时区**：加密是 **UTC naive**，看板 `timezone:'UTC'` 且界面显式标 UTC（不偷偷按本地时间显示）。
- **空数据不是错**：合法但库里没有的标的（如 `ZZZUSDT`）→ `200` + `meta.count=0` + `emptyReason`。

### 标的清单为什么是快照

CLI **没有全量标的枚举动词**：`crypto status --json` 的 `data.symbols` 是计数（Int64 689）；
`crypto overview` 只给 `DEFAULT_SYMBOLS ∩ 库`（10~20 个）。所以清单做成**可复跑的快照**：

```powershell
E:\A-data\.venv\Scripts\python.exe apps\dsh_chart_board\tools\gen-symbols.py   # 写 data\symbols.json
```

口径：最近 3 天 1d 的 `sum(quote_volume)` 降序、`HAVING count(*)>=2`，附 `firstTs/lastTs/precision`。
清单会过期（新上架标的进不来）——**输入框手输任何合法符号不受清单限制**（`SYMBOL_RE=/^[A-Z0-9]{2,24}$/`）。

## HTTP 契约（全部 `{schema:1, ok}`）

| 方法 | 路径 | 说明 |
|:--|:--|:--|
| GET | `/chart-board` | 纯 HTML 降级页（无 JS 也能看懂 API 与市场表） |
| GET | `/chart-board/api/health` | `{ok, catalog:{count,lastDay,generatedAt}, mdTools:{path,exists}, cache:{size,max,ttlMs}, freqs, markets}` |
| GET | `/chart-board/api/markets` | 3 个市场；未接的带 `enabled:false` + `reason` |
| GET | `/chart-board/api/symbols?limit=1000` | 清单（`s,qv,p,prec,firstTs,lastTs`） |
| GET | `/chart-board/api/kline?market=crypto&symbol=..&freq=..&limit=..[&end=YYYY-MM-DD HH:MM:SS]` | `data.bars[{t,o,h,l,c,v,qv}]` + `meta{count,requestedLimit,window,firstTs,lastTs,rowsRead,trimmed,csvBytes,cliMs,more,precision,cached,cachedAgeMs,timezone,source,via,emptyReason}` |
| GET | `/chart-board/api/indicators` | 指标库指纹：`data{source{hash,files,variants,builtAt},built{hash,exists,mtime},stale,buildCommand}`；`stale=true` ⇒ 页面红条提示重建 |
| GET | `/chart-board/api/runs?market=crypto&limit=100` | 可导入的回测 run：`data{market,total,root,runs[{strategy,runId,market,createdAt,start,end,bars,mode,symbols,trades{exists,bytes,mtime}}]}`（按 `created_at` 倒序；坏 `run.json` 跳过） |
| GET | `/chart-board/api/trades?strategy=..&run=..` | 成交腿 + 汇总：`data{meta,trades[{action,side,time,price,size,pnl,symbol,fee}],summary{legs,opens,closes,roundTrips,win,loss,winRate,pnlSum}}`；`404 trades_missing` |
| POST | `/chart-board/api/cache/clear` | 清缓存；`GET` 该方法 → 405 |

错误一律 `{schema:1, ok:false, error:{code,message,detail?}}`：
`unauthorized(401)` · `forbidden(403)` · `bad_symbol`/`bad_freq`/`bad_limit`/`bad_end`/`bad_market`/`unsupported_market(400)` ·
`bad_path`/`bad_json`/`bad_trades`/`too_large(400)` · `trades_missing(404)` · `not_found(404)` · `method_not_allowed(405)` ·
`md_tools_missing(500)` · `cli_failed(502)` · `cli_timeout(504)` · `no_csv`/`bad_csv(502)` · `internal_error(500)`。

**栅栏（照抄 `apps/dsh_adata_console/engine.js` 的模式）**：
`apiAllowed = (req) => tokenMatches(req.headers['x-chart-board-token']) || pageAllowed(req)`，
`pageAllowed = (req) => ctx.connection.requestRejection(req) === undefined`（同源已认证浏览器）。
令牌 = `$DSH_HOME/storages/chart-board/control.token`（`randomBytes(32).hex`，首次启动生成）。
浏览器侧**不带令牌**（同源靠 pageAllowed）；CLI/Agent 侧带 `x-chart-board-token`。

## 指标库（v1.2.0，2026-11-14）

指标**不是**写死在 `ui/client.js` 里的按钮，而是 `indicators/` 下的数据 + 算法，构建成客户端 chunk：

```
indicators/
  README.md                    契约（JSON 字段表 / 参数 schema / 新增 4 步 / 为什么构建）
  crypto/README.md             市场清单（每族一行；新增族必须在这里列出）
  crypto/<family>/README.md    族说明：口径、参数语义、变体差异、默认边界线
  crypto/<family>/<id>.json    变体声明
  crypto/<family>/<id>.calc.mjs  engine:"cb" 的算法（纯函数，零 import、零 IO）
        ↓ node tools/build-indicator-chunk.mjs
ui/client.indicators.js        {meta:{markets:{crypto:{families:[…]}}}, calc:{id:fn}, sourceHash}
```

- **变体（variant）**= 指标栏里可添加的一项；**族（family）**= 一个文件夹，放同一指标的原版与变体
  （例：`er/` 下 `er.json` + `er_signed.json`；`ma/` 下 `ma.json` + `ema.json`）。
- **全部参数可调**：`<id>.json` 的 `params[]` 声明 `key/label/min/max/step/default`，设置抽屉按它生成**纯手输文本框**
  （`type="text"`，不用 number 输入 ⇒ **滚轮/上下箭头不会误改值**；输入过程中合法且界内即生效，失焦/回车再夹取并规范化）；
  浮点精度 **0.001**（`type:"float"`），窗口类参数 `type:"int"` 只收整数；
  改参数走 `chart.overrideIndicator`（**不 dispose、不重置缩放**）。
- **引擎两类**：`engine:"cb"`（自研，`calc.mjs` 计算，注册成 `CB_<ID>`）与 `engine:"kc"`（复用 KLineChart
  内置指标，`kcName` + `kcParams` 映射；参数长度必须与声明一致）。
- **主图叠加 vs 独立副图**：`kind:"overlay"` 挂 `candle_pane`（`isStack=true`），`kind:"pane"` 每个实例一个
  `cbp_<iid>` 副图；副图高度由布局预算分配，⚙ 在 pane 标题行左侧。
- **边界线**：每个指标实例可加任意条横向线（`cbHLine` 覆盖物，值/标签/颜色/虚实可改）；变体 JSON 可带
  `lines` 默认线（CMO 0、VHF 0.3、er_signed 0）。
- **持久化**：实例参数、边界线、上次导入的 run 存 `localStorage['cb.indicators.v1']`；换会话仍在。
- **构建过期 = 红条而不是静默旧算法**：chunk 头写 `sourceHash`；页面启动请求 `/api/indicators` 比对实时指纹，
  不一致就显示「指标库已更新，请重建」+ 构建命令。构建器 `--check` / 指标库自检 / 门禁域「看板指标库」三处同判。

**新增一个指标**（详细契约见 `indicators/README.md`）：

1. 在 `indicators/crypto/<family>/` 建 `<id>.json`（`engine:"cb"` 时再建 `<id>.calc.mjs`）；
2. 在族 `README.md` 里写清口径与参数（**构建器会检查每个变体 id 被提到**）；
3. 若是新族，在 `crypto/README.md` 加一行（**构建器同样检查**）；
4. `node tools/build-indicator-chunk.mjs` → 停用/启用 UI 包（或用页面红条提示的命令重建）。

**搬到币安网页端自定义指标**（把库里的口径贴成币安图表公式）：币安用**自有语法**，不是 Pine Script ——
函数签名、参数、示例见 `.agents\docs\币安自定义指标语法.md`（取历史是 `prev(x,n)`，求幂是 `**`，没有 `ref()`；
原文自带 16 处笔误已列在 §14）。换算时先过三条口径坑：`stdev` 是**总体**分母（与本库若用样本口径差 `sqrt(n/(n-1))`）、
指标值**没有上下界**（别拿 1 当阈值）、窗口不满时前导为 `na`（要连续值用 `nz()` / `fixnan()`）。

## 图表布局与设置键（v1.2.0 UX，2026-11-14）

- **弹窗**：指标库、回测 run 选择都是**居中遮罩弹窗**（`.cb-mask` + `.cb-modal`），内容用卡片流
  （`.cb-card`）而不是密排行；卡片里直接给描述与默认参数，已加进图的变体按钮变成「去调参」。
- **设置键**：画布左侧留 54 px 檐，每个 pane 的标题/数值行左边有一个「⚙ 设置」（`data-cb-gear=<iid>`，
  主图是 `main`）；点开是该 pane 的抽屉：参数、恢复默认、移除、边界线（主图另有成交点导入/清除）。
- **主图涨跌幅 / 振幅（v1.2.3）**：主图标题行右侧（`BTCUSDT · 1小时` 之后、OHLC 行上方）常驻
  `涨跌幅 ±x.xx%`（红涨绿跌）与 `振幅 x.xx%`，底色跟随深浅主题；基准优先取**前一根收盘**（首根用开盘），
  随十字光标移动更新，移出画布回最后一根；纯前端计算，不改数据。
- **主副图**：主图 `candle_pane` 固定高度预算 `max(180, 可用×45%)`，副图均分剩余并 `clamp(52..120)`，
  **副图最多 6 个**；同一变体只保留一个实例（重复添加会打开它的设置，不再叠加第二个 VOL）。
  这样加指标不会把 K 线压成 0 高（旧版就是被挤成 0，不是被删）。
- 指标增删/调参/边界线/成交点走独立同步 effect，**不重建图**；切标的/周期/根数才重建。
- **年度截取（v1.2.2）**：工具栏「年度」= `全部` + 2019…今年；选年 ⇒ 自动切**日线**、`limit` = 该年根数、
  窗口右端 = 次年 1/1（UTC），只显示该年；再换周期会按该年根数重算 `limit`，超出单屏上限 1500 时提示
  「只显示年末一段」；选「全部」恢复年度前的周期/根数并回到最新。年度视图是**纯客户端窗口**，不删数据、不改库。
- **当年度**同样可选：窗口右端取次年 1/1，但数据只到最新一根，因此显示 1/1 → 最新。
- **工具栏收起 / 黄色说明可隐藏（v1.2.5）**：工具栏首按钮「收起 ▴ / 展开 ▾」把整条设置栏收成一行摘要
  （`标的 · 周期 · 根数`，年度/跳时段时带后缀），分组仍在 DOM 里但 `display:none`、不占位；
  顶部黄色「本版只接通加密」说明右侧有「隐藏」，隐藏后工具栏出现「仅加密说明」可恢复。
  两者存 `localStorage` 的 `cb.ui.v1`（与指标实例的 `cb.indicators.v1` 分开），刷新/换会话仍生效；
  判据 = GUI ⑫⑬（`debug.ui.barCollapsed` / `hideMarketNotice` + `.cb-group` 计算样式 + 黄框文案出现/消失）。

## 演练（Replay，v1.2.9）

「演练」按钮 → 填开始日期（UTC，`YYYY-MM-DD`）→ 图表跳到该日**第一根**并只揭示到这一根；之后每根必须做一次
选择（开多 / 开空 / 平仓 / 略过）才揭示下一根。**未来 K 线不在页面里**：取数只给到断点，`getBars` 在演练中拒绝
forward/backward，指标也自然只算到当前根（不是靠遮罩）。

- **账户**：100 USDT 起步；每次开仓**固定 10 USDT 保证金**、**10 倍**（名义 100 USDT）；手续费 **0.05%/边**。
  开仓时**不预扣**手续费，平仓时一次结清双边 ⇒ **单笔 pnl = 价差 − 开仓费 − 平仓费**，
  且满足不变量 **现金 = 100 + Σ单笔净盈亏**（GUI 断言会核对）。
- **成交 / 结算**：动作按**当前根收盘**判断，**下一根开盘成交**；持仓按**当前根收盘** mark-to-market；
  权益 = 现金 + 浮动（浮动已扣预估平仓费）。
- **强平**：逐仓，价格反向 10% 打光保证金；**用当根 high/low 判**（含上下影线），触发则按 `pos.liq`
  记一笔 `reason='liquidated'`，损失 = 保证金 + 已付开仓费（现金 99.95 → 89.95 这类读数）。
  持仓时 HUD 写**「强平价 X（±10.0%）」并在主图画红色虚线**；这只是价格、不是已发生事件；
  真触发时弹提示条「强平：多/空 开仓价 → 强平价（±10.0%），亏损 X USDT」。
- **结束**：现金不足以再开一手（< 保证金 + 手续费）或权益 ≤ 0 ⇒「完全爆仓」；也可点「结束」主动结束
  （有仓先按当前根收盘结掉，记 `reason='close'`）。结束弹窗给 15 个绩效项（笔数/胜率/总盈利/收益率/
  最终权益/爆仓次数/最大单笔盈亏/平均每笔/盈亏比/总手续费/最大回撤/多空笔数/平均持仓）+ 最近 15 笔成交，
  并可**导出全部成交 CSV**（UTF-8 BOM，Excel 直接开）。
- **刷新续跑**：进行中的演练写入 `localStorage['cb.replay.v1']`（暂停/结束/退出即清），刷新或重开页面后
  自动恢复到上次那根，并提示「已恢复上次演练」；演练数据都在本地，不重新请求未来。
- **按需加载 / 数据末端**：开始只预取约 750 根未来；剩余不足 60 根时自动再取一段（只进内存、不揭示），
  HUD 显示「加载中…」；到库的最新一根时显示「已到数据末端」，再前进即按「数据到头」结束。
- **再来一次**：结束弹窗可一键用同一起始日期重置（回到开始根、100 USDT、0 笔），不必退出重开。
- **快捷键**：`1` 开多 / `2` 开空 / `3` 平仓 / `空格`或`回车` 略过（输入框内不抢键）。
- **B/S 标注**：开仓 B（多：所在根低点；空：高点）、平仓 S（多：高点；空：低点），自绘指标 `CB_REPLAY`；
  结束弹窗「图上标出 B/S：开/关」可隐藏。强平也记一笔（多记 S、空记 B，价 = 强平价）。
- **锁定**：演练期间 标的/周期/年度/根数/指标库/成交点/刷新 全部禁用；退出演练回到正常图并恢复原成交点。
- **判据**：`verify-real-gui.mjs` 的演练 7 条断言（只揭示当前根 / 开平仓入账 / 手续费只计一次 /
  强平价文案与红线 / localStorage 续跑与退出清理 / 绩效弹窗 + B/S / 再来一次 / 退出恢复正常图），整轮 29/29。单次强平另有任务工作区探针
  `工作区\看板指标库_20261114\_dbg_replay_liq.mjs`：2025-10-10 BTC 1h 开多（entry 121,682.2、liq 109,513.98），
  20 根内触发，`cash 99.95 → 89.95`（损失恰 10 USDT）、`marks=2`、`trades=1`，截图 `_dbg-out\26_replay_liq.png`。
  续跑/快捷键另有 `_dbg_replay_resume.mjs`（刷新后 idx 753 恢复、空格键推进、退出后 storage 为 null）。
  ⚠️ **完全爆仓路径未实测**：需要连续 9 次「开仓→10% 反向→强平」（约 60% 单边行情），本窗口构造不出。

## 成交点导入（v1.2.0）

工具栏「成交点…」→ 列出 `报告\回测\<strategy>\<run_id>\run.json`（按 `created_at` 倒序，市场默认 `crypto`）→
点一行即把该 run 的 `trades.json` 叠到主图：

- 标记：▲ 开多（绿，低点下方）、▼ 开空（红，高点上方）、● 平仓（金=盈利 / 灰=亏损）；
- **点一行 = 导入成交点 + 把图跳到该回测时段**（`run.end` 次日 0 点作为窗口右端，`end` 8 位日期也认）；
  工具栏出现「已跳到 …」chip 与「回到最新」；回测弹窗 footer 有**一键清除成交点**；
- 腿字段 `{action,side,time,price,size,pnl,symbol,fee}`，`time` 是 **UTC naive**（与 kline 同轴）；
- 服务端汇总 `legs/opens/closes/roundTrips/win/loss/winRate/pnlSum`，页面显示；`trades.json` 缺失 → `404 trades_missing`；
- 只读：本包不写台账、不碰 `apps/live/data/live.duckdb`。
- ⚠️ **标记为什么要自绘**：KLineChart 指标 figure 的 y 由数值经 `yAxis.convertToPixel` 映射，text figure 的
  value 直接当字形 ⇒ 字符串 value 拿不到 y、标记静默不画。所以 `CB_TRADES.calc` 返回**数值价**
  （openLong=low / openShort=high / close=close），再由指标级 `draw({ctx,indicator,xAxis,yAxis})` 自绘字形；
  `/api` 调试缝里的 `tradeMarks`（数值价个数）与 `tradeDraw` 就是这条回归的判据。

## 第三方：KLineChart 10.1.0（Apache-2.0）

| 项 | 值 |
|:--|:--|
| 包 | `klinecharts@10.1.0`（https://github.com/klinecharts/KLineChart · https://www.npmjs.com/package/klinecharts） |
| 分发文件 | `dist/umd/klinecharts.min.js`（239,687 B，sha256 `428b7c3bff6a74e121b4da8093bd0187d1c81b9fae8826f1143097280667a8a1`） |
| 许可证 | Apache-2.0（全文 `LICENSE-klinecharts.txt`；NOTICE `NOTICE-klinecharts.txt`，含 TradingView Lightweight Charts 版权行） |
| 我们的改动 | **无**：UMD 原文逐字节不变，只在外面套 `window.__ModuleLoader__.load({id, chunk, factory})`（956 B 外壳） |
| 产物 | `ui/client.vendor-klinecharts.js`（240,643 B，sha256 `15a6df21955feedf…`） |

为什么必须套外壳：DSH 客户端模块加载器只发 `/plugins/<pkg>/client.<name>.js`（`CLIENT_CHUNK` 正则），
`.js` 不在资产白名单里；UMD 原文不能直接当 chunk，必须走 `__ModuleLoader__.load`。

**升级**：换 UMD 源文件 → `node tools/build-vendor-chunk.mjs --src <新 umd> --pkg @local/dsh-chart-board-ui`
→ `node tools/verify-chunk.mjs` → 停用/启用 UI 包 → 浏览器复验（见下）。

## 自检 / 复验（判据 → 命令）

```powershell
# 判据 0a（静态）：所有声明 dsh.client 的包，factory 返回值必须是 Cordis 插件（含 7 例内存夹具自检）
node apps\dsh_chart_board\tools\check-client-plugin-shape.mjs
# 判据 0b（动态）：组真实 boot graph，逐包 import 一次 + 跨包 require.async（含 3 例内存变异体自检）
node apps\dsh_chart_board\tools\verify-plugin-load.mjs
# 模块加载 + vendor 导出 + 跨包 require.async 契约（17 项，含 1 条反证）
node apps\dsh_chart_board\tools\verify-chunk.mjs
# Host 路由全量（58 项：正常/错误码/令牌/缓存/翻页/降级页 + indicators/runs/trades）
node apps\dsh_chart_board\tools\selftest-host.mjs
# 指标库：schema/README 覆盖/chunk 是否过期（--check 不写盘）
node apps\dsh_chart_board\tools\build-indicator-chunk.mjs --check
# 指标库自检：chunk 可执行 + meta 齐全 + 7 个自研指标与朴素 oracle 逐点对拍（≤1e-9）
node apps\dsh_chart_board\tools\selftest-indicators-lib.mjs
# 判据 2：bar 与 lake 逐位对拍（先跑 selftest-host 生成 _evidence\bars_dump.json）
E:\A-data\.venv\Scripts\python.exe apps\dsh_chart_board\tools\selftest-data.py
# 判据 3：MACD/KDJ 与库实现 + 独立实现对拍
node apps\dsh_chart_board\tools\selftest-indicators.mjs
E:\A-data\.venv\Scripts\python.exe apps\dsh_chart_board\tools\selftest-indicators.py
# 门禁域（适配层；含「临时副本 3 红 1 绿」自证 —— 判据接线断了它自己会红）
E:\A-data\.venv\Scripts\python.exe scripts\v2\质检\看板指标库.py
```

前两条 = **插件形态判据**（静态 / 动态），2026-11-12 事故后新增：`verify-chunk.mjs` 只证明
"chunk 能跑 + vendor 导出对"，**不检查 factory 返回的东西是不是 Cordis 插件** —— 事故当天它 17/17 全绿、
看板却让整个客户端白屏。三条一起跑过才算"客户端半可交付"。

证据目录默认 `工作区\K线看板实现_20261112\_evidence\`（换轮次用环境变量 `CHART_BOARD_EVIDENCE` 覆盖）；
Python 工具从**自己文件位置**推仓根，不写盘符字面量（门禁「跨盘一致性」D1）。

浏览器侧（真渲染 + 截图 + 控制台错误/pageerror）**只认可一条路径** —— `tools\verify-real-gui.mjs`：
它用 headless Chrome 进**真实 3080 仪表台**（token 见「已知限制」最后一条）→ 打开会话 → 「仪表台」→
「K 线看板」，然后做交互压测（逐根 hover / 滚轮缩放 / 拖动翻页 / 快切 8 个周期 / 切标的 / 改窗口尺寸 /
容器压到 0 尺寸再恢复 / 分区离开再切回），**并在末尾跑 v1.2.0~v1.2.6 的功能断言**：
① 指标库弹窗可开（卡片数 ≥10，当前 15 张）、加自研 ER 后副图真建出、加 CORR 后 `CB_PRICE_CORR` 挂载并新建副图；② 副图 ⚙ 能开设置、改参数后 `CB_ER.calcParams` 真变（override 不重建）；
③ 边界线加一条 `cbHLine` 出现、删掉消失；④ 成交点能列出回测 run、导入后 `legs>0`、`CB_TRADES` 挂上主图，
**且 `tradeMarks>0`（数值价）+ `tradeDraw=true`（自绘）**；⑤ 选 run 后自动跳时段；⑥ 一键清除成交点 + 回到最新；
⑦ 年度选 2025 ⇒ 日线 365 根、窗口右端 2026-01-01；⑧ 选「全部」⇒ 恢复原周期/根数并回到最新；
⑨ 参数输入是纯文本框（非 number）、边界线接受三位小数；⑩ 主图左上角涨跌幅/振幅有值；
⑪ 十字光标移到三个不同 x ⇒ `barStat.index` 至少出现两个不同值（涨跌幅/振幅真的换了一根）；
⑫ 设置栏收起/展开（`debug.ui.barCollapsed` 翻转 + 所有 `.cb-group` 计算样式 `display:none`）；
⑬ 黄色「只接通加密」说明可隐藏（`debug.ui.hideMarketNotice=true`，页面无该文案）并可再打开；
⑭ 演练开始后只揭示到开始日第一根（`meta.count === replay.idx+1`，`startIdx>0`）；
⑮ 演练开多（成交价 = 下一根开盘）、略过两根推进、平仓入账（`trades≥1`）；
⑯ 手续费只计一次（`cash === 100 + Σ单笔净盈亏`，且 `fees>0`）；
⑰ 演练开始即写 `localStorage['cb.replay.v1']`、退出后清空（刷新可续）；
⑱ 主动结束出绩效弹窗（笔数/胜率/总盈利 + 15 项）且 B/S 可关；⑲ 结束弹窗「再来一次」回到开始根、0 笔；
⑳ 退出演练（`replay=null`、`phase=ready`）；㉑ 新指标 CORR 能从指标库加入并建出副图（`CB_PRICE_CORR` 挂载 + 新建 `cbp_` 副图）。
每轮断言「页面没白屏 + 看板仍挂着 + 落绘达基线 + 看板范围内 0 console 错误」；**29/29 PASS**（2026-11-16 `--tag corr2` 实测，
`marks=642`、`painted=50722`、`density=4.72%`、`CORR=true`、`year=true/true(limit=365)`、`first=2025-01-01 00:00:00`、
`paramType=text`、`lineOk=true`、`stats="涨跌幅 +0.97% 振幅 1.40%"`、
`seen=[{"i":417,"chg":"-0.109"},{"i":448,"chg":"-0.336"},{"i":478,"chg":"-0.885"}]`、
`收起栏=true/true/true`、`黄框=true/true`、`演练=true/true/true(idx=750,noFuture=true,trades=1)`、
`cash=100.3600683108806 net=0.3600683108806103 fees=0.10`、`saved={"idx":750,"active":true,"bars":1500}`、
`结束=true/true`、`B/S=true/true`、`再来一次=true`、`退出=true`）。
⚠️ 年度断言必须等 `meta.firstIso`（异步取数后才 setState）；只等 `year/freq/viewEnd` 会读到上一段窗口的 meta，
v13b 就是这样假红一次（`first=2025-12-11 04:00:00`）。
⚠️ **10.1.0 的公开 chart 实例没有 `getCrosshair()`**（只有内部 ChartStore 有）——v1.2.3 就是在这里踩坑：
`try { chart.getCrosshair() } catch {}` 把 TypeError 静默吞掉，`cross` 恒 null ⇒ 涨跌幅永远停在最后一根。
现版本用 `onCrosshairChange` 回调收到的原始 crosshair（含 `x`）→ `chart.convertFromPixel({x}, {paneId})`
换 `dataIndex`；上面第 ⑪ 条就是给这个 bug 加的**能变红**的回归。

> 指标这一组是 2026-11-14 从旧的「按文本点 BOLL/MA/成交量」改成按 `data-*` 找新 UI（指标库/⚙/边界线/成交点）——
> 旧按钮已随 v1.2.0 删除，脚本若仍按文本找会假绿（找不到就等于没测）。`errors` 现在拆 `board` / `shell`
> 两桶：只有看板范围内的错误判红，仪表台外壳其它插件（如 `/api/changes.summary` 404）单列不判红。

```powershell
node apps\dsh_chart_board\tools\verify-real-gui.mjs --rounds 5 --tag fix5      # 主路径 5 轮
node apps\dsh_chart_board\tools\verify-real-gui.mjs --mode negative-fault      # 负例：render 故意抛错 → 边界兜住
node apps\dsh_chart_board\tools\verify-real-gui.mjs --mode negative-api        # 负例：取数接口失败 → 可见错误态
node apps\dsh_chart_board\tools\verify-real-gui.mjs --mode negative-size       # 负例：容器 0 尺寸 → 恢复后重画
```

⚠️ **旧 harness 为什么没抓到白屏**：`工作区\K线看板实现_20261112\_probe\harness\run-browser-check.mjs`
手工重放了 `init → setDataLoader → setSymbol → setPeriod → createIndicator` 建图序列，**绕开了 React 渲染、
effect 清理与槽位挂载** —— 而事故正好发生在 React commit 期。教训：**验"插件在宿主里能用"，必须走宿主真实渲染路径。**

证据目录默认 `工作区\看板白屏_20261112\_evidence\`（`--out` 可改；该任务目录是一次性过程还原文）；

## 已知限制 / 陷阱

- **A 股 / 期货未接**：没有 K 线查询 CLI（`adata.py help` 全表里无），本包不补通道；`/markets` 明示原因。
- **时间轴是 UTC**：加密数据本身是 UTC naive，界面标 `UTC`；别按本地时间读。
- **切标的 / 切周期 / 改根数会重建图**（缩放回到最新一段）；**指标增删/调参/边界线不重建**（v1.2.0 起
  走独立同步 effect + `overrideIndicator`，缩放保持）。
- **指标库改了必须重建 chunk**：`indicators/` 是源码，页面读 `ui/client.indicators.js`；不重建 ⇒ 页面用旧算法
  （页面会用 `/api/indicators` 的 `stale` 红条提示，但别指望它替你重建）。
- **成交点依赖回测产物结构**：`报告\回测\<strategy>\<run_id>/{run.json,trades.json}`；`run.json` **没有 market 字段**，
  市场靠 `pool.members[].source` 前缀或策略名推断，都没有就归 `unknown`（不会出现在 `market=crypto` 列表里）。
- **清单会过期**：新增标的要重跑 `gen-symbols.py`（或手输符号，不受限）。
- **`--end` / `--limit` 两个 CLI 语义坑**：本包已用「只给 `--start` + JS 侧取尾」绕过；
  谁要改取数逻辑，先读上一节，别把坑踩回来。
- **Host 侧 `timezone` 在 `data` 层**，不在 `meta` 层（写断言别找错地方）。
- **仪表台窄高度下 K 线 tooltip 换行会重叠**（2026-11-12 观察，**未修**，缺陷单 DEF-20261112-18 §5 观察项）：
  仪表台把图表区压到约 570 px（主图 1221×156），KLineChart v10 自带的 standard tooltip 第二行
  把「时间/开/高/低/收/成交量」全画在同一个 y 上，文字互相压住（`工作区\看板白屏_20261112\_evidence\final\final_r1.png`）。
  与本次白屏修复无关（本包只设颜色、不设 tooltip 布局）；校验：把容器调高到 ≥320 px 的主图再 hover，
  若重叠消失即为库的窄高度布局问题；修法方向 = 关掉内置 tooltip、用 `subscribeAction('crosshairChange')`
  自绘 DOM tooltip（改动面大，未做）。
- **浏览器验收怎么进**：DSH Web 的 `GET /` 对无 cookie 请求一律 401。`dsh web --no-open` 的 launch token
  不落盘，但**代理会把它打到运行日志**：`$env:USERPROFILE\.dsh\logs\lan-proxy-runtime.log` 里
  `dsh web: http://127.0.0.1:3080/?token=<43 字符>` 的**最后一条**（该日志时间戳是 UTC）。headless Chrome
  用 `GET /?token=<t>` 铸 cookie 即可进真实仪表台 —— 现成工具 `tools\verify-real-gui.mjs`。
  老板本机验收仍建议他本人点一遍（人眼判读）。

## 故障速查（按现象查）

### ① 装了看板之后，整个仪表台/客户端**白屏**（2026-11-12 真实事故）

**现象原文**（浏览器控制台 / 插件加载器）：

```
Failed to load plugins
invalid plugin, expect function or object with an "apply" method, received object
```

**根因（一句话）**：`ui\package.json` 声明了 `dsh.client`，DSH 就把 `ui\client.js` 的模块 exports
**当作 Cordis 插件**去 mount；事故版本的 `factory` 返回的是 `{ ChartBoardPanel, version, … }` ——
**普通对象、没有 `apply`** ⇒ Cordis `plugin()` 解析失败 ⇒ **整个客户端插件树**被拖垮 ⇒ 白屏
（不是 DSH 本身崩了，Host 半仍在跑）。

**自查（30 秒，不改任何东西）**：

```powershell
node apps\dsh_chart_board\tools\check-client-plugin-shape.mjs      # 静态：点名包+文件+形态
node apps\dsh_chart_board\tools\verify-plugin-load.mjs             # 动态：真实 boot graph 复现
```

判绿 = 不是形态问题，往 `## 排障` 的其它行查；判红 = 按它点名的文件去补 `apply`。

**修法（二选一，都在 `ui\client.js` 的 `return` 上）**：

```js
return { ChartBoardPanel, version: '1.0.0', loadVendor, apply() {} }   // 模块 + 空插件（本包现在的形态）
// 或
return (ctx) => { /* 纯插件，不导出组件 */ }
```

**回滚（应急，先让界面活过来再查）**：

```powershell
plugin_manager action=set_plugin target=include:adata-console-ui enabled=false   # 关掉仪表台挂载点（若它也被拖累；id 以 list_plugins 里的 include: 行为准）
plugin_manager action=remove_bundle target=@local/dsh-chart-board-ui              # 卸掉出问题的 UI 半（Host 半可留）
# 两者都卸：
plugin_manager action=remove_bundle target=@local/dsh-chart-board
```

卸完 `list_bundles` 里不该再有这两个包；仪表台第五分区会显示「未安装/未加载 + 安装命令」，其余四个分区不受影响。

### ② 打开看板后「闪一下即整块空白」（2026-11-12 真实事故 · 主区被卸载）

**现象**：点「K 线看板」→ 图表闪一下 → **会话主区整块变空白**（左侧栏还在、`dsh` 进程没崩、其它页面/会话都正常）。
浏览器控制台原文：

```
NotFoundError: Failed to execute 'removeChild' on 'Node': The node to be removed is not a child of this node.
slot entry crashed in 'conversation.view': NotFoundError: Failed to execute 'removeChild' on 'Node': …
```

**根因（一句话）**：React 在图表容器里管着一个 loading 子节点（`.cb-loading`），旧 teardown 却用
`el.innerHTML = ''` 清容器（KLineChart 又往**同一个** div `append` canvas）⇒ React 的节点被绕过框架从 DOM 摘掉；
`phase` 从 `loading` → `ready` 时 React commit 期要 `removeChild` 那个节点，找不到 ⇒ 异常冒出
`conversation.view` 槽位 ⇒ **整个主区被卸载**成空白。（`ui\client.js` 全文没有删除入口 —— 是渲染期异常，
不是"点了删除"；老板看到"删了一下就白屏"就是这个 commit 崩溃。）

**自查（不改任何东西）**：

```powershell
node apps\dsh_chart_board\tools\verify-chunk.mjs                      # 结构/导出/接线 17 项
node apps\dsh_chart_board\tools\verify-real-gui.mjs --rounds 1        # 真 GUI：打开看板 + 交互压测 + 抓 console/pageerror
```

判绿 = 控制台 0 错误 + `canvas ≥ 8` + 落绘密度 ≥ 3.59%（旧基线 75,917 px / 画布 2,116,064 px）；
判红会打印报错原文、每轮读数与截图路径。

**修法（当前形态，**别改回去**）**：

- React **只**渲染一个空 div `.cb-canvas`（图表独占，**永远不放 React 子节点**）+ 兄弟节点 `.cb-status`（状态层）；
- 清容器一律 `kc.dispose(node)` + `clearOwned(node)`（逐个子节点删自己的）；**禁止** `innerHTML=''` /
  `replaceChildren` 去清 React 管辖的节点 —— 这就是本事故的根因；
- 包内 `ChartBoardErrorBoundary` 兜渲染异常（错误摘要 + 重试按钮），0 尺寸 / 取数失败 / 超时 / 空数据
  各有可见状态，一律不冒泡到槽位；宿主只保留它自己的 `require.async` 加载失败兜底。

**回滚（应急，先让界面活过来再查）**：

```powershell
plugin_manager action=remove_bundle target=@local/dsh-chart-board-ui   # 卸 UI 半；分区显示「未安装」，其余分区照常
# 或退回旧版本后再装（旧版会再次白屏，仅用于取证）：
git checkout -- apps\dsh_chart_board\ui\client.js
```

### ③ 判据工具红了但看不懂

| 判红文案 | 意思 | 修法 |
|:--|:--|:--|
| `apply=undefined` / `object{…} · apply=undefined` | 对象缺 `apply` | 见 ① 的修法 |
| `undefined（factory 没 return…）` | `factory` 没写 `return` | 补 `return {…, apply(){}}` |
| `apply=number` 等 | `apply` 不是函数 | 写成 `apply(ctx) {}` |
| `bundle 执行完没有用 window.__ModuleLoader__.load 注册入口` | 外壳丢了 / `id` 写错 | 对照 `ui\client.js` 的 `window.__ModuleLoader__.load({id, factory})` |
| `declares dsh.client but exports no "./client" bundle` | `package.json` 的 `exports` 缺 `./client` | 补 `"./client": "./client.js"` |
| `执行/物化抛错：…` | 模块体在求值期就炸（`require` 不到、读文件失败） | 看冒号后的原始错误 |

## 排障

| 症状 | 判读 |
|:--|:--|
| 仪表台点「K 线看板」显示"未安装/未加载" | 看 `list_bundles` 有没有 `@local/dsh-chart-board-ui`；`require.async` 需要该包在 boot graph（`ui/cordis.patch.yml` 不能删） |
| `/chart-board/api/*` 401 | 正常：浏览器同源请求靠 pageAllowed，带 `x-chart-board-token` 才能用 curl 打 |
| `md_tools_missing` | `config.mdTools` 路径不对（默认 `E:\A-data\scripts\md_tools\target\release\md_tools.exe`） |
| `cli_timeout` (504) | lake 慢/锁；`detail.args` 有实参，`detail.stderrTail` 有尾部 |
| 图有副图但全是 NaN | bar 字段没映射（`{t,o,h,l,c,v,qv}` → KLineChart 的 `{timestamp,…}`）；见 `toKLineBars` |
