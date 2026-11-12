# dsh_chart_board — K 线看板（DSH 插件）

站在**现有仪表台**里的看行情面板：选市场 / 标的 / 周期，看 K 线 + 成交量 + 指标副图，
十字光标、缩放拖动、周期切换。**打开仪表台 → 点「K 线看板」分区就能看到**（不是另开一个 tab）。

- 定位：**看行情**（不做画线工具、不做多标的对比、不做多窗口）。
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
  tools/verify-chunk.mjs              chunk/模块加载回归（复刻 dsh-client-modules 语义）
  tools/check-client-plugin-shape.mjs 判据 0a（静态）：每个 dsh.client 包的 factory 返回值必须是 Cordis 插件
  tools/verify-plugin-load.mjs       判据 0b（动态）：按真实 boot graph 逐包 import 一次，形态不符即红
  tools/verify-real-gui.mjs           真 GUI 端到端：headless Chrome 进 3080 仪表台 → 打开看板 → 交互压测（含负例）
  tools/lib/client-loader.mjs        上面三个工具共用的迷你加载器 + 插件形态判据（语义只此一份）
  tools/selftest-host.mjs             Host 路由全量自检（fake ctx + fake req/res，45 项）
  tools/selftest-data.py              判据 2：bar 逐位对拍 lake（只读 SQL）
  tools/selftest-indicators.mjs       判据 3 上半：从 UMD 里取库真实 MACD/KDJ calc
  tools/selftest-indicators.py        判据 3 下半：独立实现对拍（≤1e-6）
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
| POST | `/chart-board/api/cache/clear` | 清缓存；`GET` 该方法 → 405 |

错误一律 `{schema:1, ok:false, error:{code,message,detail?}}`：
`unauthorized(401)` · `forbidden(403)` · `bad_symbol`/`bad_freq`/`bad_limit`/`bad_end`/`unsupported_market(400)` ·
`not_found(404)` · `method_not_allowed(405)` · `md_tools_missing(500)` · `cli_failed(502)` · `cli_timeout(504)` ·
`no_csv`/`bad_csv(502)` · `internal_error(500)`。

**栅栏（照抄 `apps/dsh_adata_console/engine.js` 的模式）**：
`apiAllowed = (req) => tokenMatches(req.headers['x-chart-board-token']) || pageAllowed(req)`，
`pageAllowed = (req) => ctx.connection.requestRejection(req) === undefined`（同源已认证浏览器）。
令牌 = `$DSH_HOME/storages/chart-board/control.token`（`randomBytes(32).hex`，首次启动生成）。
浏览器侧**不带令牌**（同源靠 pageAllowed）；CLI/Agent 侧带 `x-chart-board-token`。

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
# Host 路由全量（45 项：正常/错误码/令牌/缓存/翻页/降级页）
node apps\dsh_chart_board\tools\selftest-host.mjs
# 判据 2：bar 与 lake 逐位对拍（先跑 selftest-host 生成 _evidence\bars_dump.json）
E:\A-data\.venv\Scripts\python.exe apps\dsh_chart_board\tools\selftest-data.py
# 判据 3：MACD/KDJ 与库实现 + 独立实现对拍
node apps\dsh_chart_board\tools\selftest-indicators.mjs
E:\A-data\.venv\Scripts\python.exe apps\dsh_chart_board\tools\selftest-indicators.py
```

前两条 = **插件形态判据**（静态 / 动态），2026-11-12 事故后新增：`verify-chunk.mjs` 只证明
"chunk 能跑 + vendor 导出对"，**不检查 factory 返回的东西是不是 Cordis 插件** —— 事故当天它 17/17 全绿、
看板却让整个客户端白屏。三条一起跑过才算"客户端半可交付"。

证据目录默认 `工作区\K线看板实现_20261112\_evidence\`（换轮次用环境变量 `CHART_BOARD_EVIDENCE` 覆盖）；
Python 工具从**自己文件位置**推仓根，不写盘符字面量（门禁「跨盘一致性」D1）。

浏览器侧（真渲染 + 截图 + 控制台错误/pageerror）**只认可一条路径** —— `tools\verify-real-gui.mjs`：
它用 headless Chrome 进**真实 3080 仪表台**（token 见「已知限制」最后一条）→ 打开会话 → 「仪表台」→
「K 线看板」，然后做交互压测（逐根 hover / 滚轮缩放 / 拖动翻页 / 快切 8 个周期 / 切标的 /
**指标增删（BOLL、MA 先加后删；成交量/MACD/KDJ 逐个删到只剩主图再加回）** / 改窗口尺寸 /
容器压到 0 尺寸再恢复 / 分区离开再切回），每轮断言「页面没白屏 + 看板仍挂着 + 落绘达基线 + 0 console 错误」。

> 指标增删这一步是 2026-11-13 补的：老板 11-12 21:08 报的「删了一下就白屏」，删的正是指标；
> 而旧压测只切周期/标的，没点过指标按钮 —— 补上后它成为**能变红的回归**（修前该路径即 `innerHTML=''`
> 清掉 React 节点、commit 期 `removeChild` 抛错）。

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
- **切指标会重置缩放**：参数一变就 `dispose + 重新 init`（确定性优先）；代价是视图回到最新一段。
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
