# @local/dsh-adata-console — A-data 仪表台（Host 半）

在 DSH 里给整个 A-data 投资系统开一个**仪表台**：Agent 能操控的功能，老板能在界面里查、看、展示。
P0 只做「**策略研发**」这一页（策略清单 / 版本链 / 回测可视化 / 画布）。

本包是 **Host 半**：进程内**只读**扫描 `报告\回测` 产物、建索引缓存、经 `/adata-console` 路由供数。
界面（**左侧栏「仪表台」入口 + 全页面**）在独立包 `@local/dsh-adata-console-ui`（原因见 `ui/README.md`）。

## 实盘页（2026-12-04 卡片制：一个策略一张卡）

老板 2026-12-04：「这个实盘检测部分也要重构，做成卡片制，一个策略一个卡片，有两种运行方式
（虚拟账户运行 / 信号扫描），要向专业性演进，也要兼顾美观排版」。

**主界面**：一条工具条（策略 / 引擎 / 节奏 / **运行方式** + 主按钮 + 试跑一轮）+ **卡片网格**；每张卡只放：

| 位置 | 内容 |
|:--|:--|
| 卡头 | `●` 运行灯 + 策略名 + **模式徽章**（虚拟账户 / 信号扫描）+ **状态徽章（只出现一次）** + 健康徽章（仅异常时出现）+ `ⓘ` |
| 副行 | 引擎 · 节奏 · 轮数 · 模式 |
| 关键数 | 虚拟账户：权益 / 收益率 / 敞口 / 现金 / 持仓数 + **迷你权益曲线**；信号扫描：本轮目标数 / gross / 本轮要下几笔 / 轮数 |
| 卡脚 | 上轮时间（北京）· 耗时 ms + 按钮：继续/重启 · 跑一轮 · 删除（二次确认）· 详情 |
| `ⓘ` | 口径自述 —— 直接取账本 `virtual.basis`（成交价=下一根 bar 开盘、成本 10bp/边、按最后已收盘 close 计价…） |

**技术细节只在「详情」抽屉**：隔离目录、state 目录、`monitor.jsonl` 大小、`rc`/耗时、逐轮信号流、
怎么买/怎么卖长说明、为什么没触发。主界面一条都不出现（回归脚本 A13 判据盯着这条）。

**接口（Host 半）**

- `GET /monitor/runs` 每项新增卡片字段：`mode` / `lastMs` / `lastRc` / `lastComputed` / `targetsN` / `gross` / `ordersN` / `virtual{...}`；
  `virtual` 来自 `<隔离根>/virtual/readout.json`（权益/收益率/敞口/现金/持仓/迷你曲线/basis/口径 spec），读不到就是 `null`（不编数）。
- `GET /monitor/virtual?market=&slug=` 单实例账本读数（同一投影，给详情/排障用）。
- `POST /monitor/start` 新增 `mode: signal|virtual`：**virtual 会先探测后端 `monitor.py` 是否认 `--mode`**，
  不认就明确返回 `backend_outdated`（wt/live 分支未合入时不许起一个静默回落成 signal 的实例）；
  「继续该实例」按**该实例自己的 mode** 重传（否则会静默回落 signal）。

**⚠ 后端依赖与已知缺陷（归 Magic 车道，这里只做读取侧防御）**

1. 虚拟账户的**启动**需要 `apps/live_crypto/monitor.py --mode`（`wt/live` 分支 7 个提交），**未合入 main 前起不来**；
   读账本、看读数不受影响（账本文件已在盘上）。
2. `monitor.jsonl` 里有 `"leverage": NaN`（Python `json.dumps` 默认 `allow_nan=True`）⇒ **整行不是合法 JSON**，
   浏览器 `JSON.parse` 直接失败 ⇒ 页面轮次全空、卡片没有目标数。Host 读取侧已做**最小宽容**：
   只把 `: NaN / : Infinity / -Infinity` 换成 `null` 再解析，并给该行打 `__lenient` 标记；**不改后端文件**。

### 2026-12-04 二改：新建面板收起 + 慢标记 + 模式推断 + 策略清单按库布局扫

老板反馈「新建监测实例后，这里看不到其他实例」。实测**数据没问题**（`/monitor/runs` 4 个、目录 4 个、卡片 4 张），
问题是**排版**：新建面板展开态高 72px、下沿与「监测实例 N/M」标题只隔 6px，标题是灰色小字 ⇒ 看着像被面板压住、实例"没了"。

| 改动 | 判据 / 读数 |
|:--|:--|
| **新建面板默认收起**成一条工具条（`＋ 新建监测实例` + 「将创建：策略·引擎·节奏·模式」）；点开才出四个下拉与两个按钮 | `data-monitor-new-expanded` / `data-monitor-new-body`；面板高 72 → **45px** |
| 展开走**正常文档流**，把列表往下推（不用绝对定位/浮层） | 首卡 top 209 → **265px**，与标题重叠 0px（收起/展开两态都量过） |
| 列表标题与工具条之间加**分隔线 + 加粗 13px** | `data-monitor-runs-head`；`overlapWithHead=0` |
| **单轮耗时分级**：`≥节奏80%` 或 `≥2min` = 「慢」（橙）；`≥节奏25%` 或 `≥1min` = 「偏慢」（灰黄） | 实测 `crypto_hw1m_tp` `慢 302s`（302s/60s=504%）、`crypto_panic_rev_5m_2layer` `偏慢 16s`（26%）；详情抽屉另有 `data-monitor-slow-note` 说明 |
| **mode 推断要说清**：旧实例 `mode=null` ⇒ 徽章 `信号扫描·未记录` + 副行 `信号扫描（未记录模式）` + ⓘ 里写明「不代表当初就是按信号扫描建的」 | `data-monitor-mode-inferred="true"`，实测 2 张卡命中（`crypto_bear_rally_fade_4h_d1_2x`、`crypto_magic_r5e`） |
| **策略清单按策略库布局递归扫**：`<domain>/<家族>/<name>.py`（正式）+ `<家族>/versions/*.py`（迭代）+ 域根 `*.py`（遗留），跳过 `_retired/`；同名取身份最高的一份 | 修前 **0 个**（域根已无 .py，`readdirSync` 只扫顶层）→ 修后 **37 个**（formal 21 / version 16 / 重复 0） |
| 记忆里的策略若已不在库（挪去 `versions/`/`_retired/`），下拉补一条「（不在策略库：已退役或已挪走）」 | 否则 `<select>` 会**显示成第一个选项**，显示的策略 ≠ 真会启动的策略 |
| **失败提示不再被轮询清掉**：`refreshRuns()` 成功时不再 `setError(null)`（`act()` 的 finally 会调它，原来提示只在 set 后几毫秒内可见） | 实测虚拟账户启动失败会稳定显示：`启动失败：后端 monitor.py 还不认 --mode（wt/live 分支未合入 main）⇒ 虚拟账户起不来；先合后端或改用 signal` |

**新建链路实测**（本机真跑，非只读）：信号扫描 → `count 4 → 5`，提示「已启动 crypto_lsr_acd_4h_ex1_trim（pid 5808，每 300s）」；
虚拟账户 → `count` 仍是 4，给出上表那句人话失败原因。**验完已 stop + remove 掉测试实例**（10 文件 / 2.1 MB，只删它自己的隔离目录），
列表回到 4 个 —— 没有留下垃圾实例。

### 2026-12-04 三改：参数注入（`signal_path` 这类硬参数）

老板截图：新建的 `crypto_lsr_acd_4h_ex1_trim` 跑挂 `bad_args: params.signal_path 未提供`。
根因不在前端 —— 但**前端要负责"让用户在点启动之前就知道缺什么"**：

| 改动 | 说明 |
|:--|:--|
| 新路由 `GET /monitor/params?market=&strategy=` | 读该策略**最近一次回测** `run.json.params`（可追溯，不猜）；返回 `{found, run, params, paramsSource:'last_run', signalPath, signalFile, signalRows, signalExists, hint}` |
| 新建区新增「参数」区（默认收起，摘要常显） | 摘要形如 `signal_path = signal_4h_fix.parquet（106980 行）· 默认取自最近回测 20261204_124806…`；展开是逐键输入框（weight/leverage/trim_at/… 全部可改） |
| 取不到默认值 | `found:false` + `hint` 原文显示，输入框留空并提示「没找到回测参数」，不拼默认路径 |
| **启动前拦截** | 该策略最近回测用过 `signal_path` ⇒ 视为硬参数；为空时**前端直接拦住**（新建/继续/重启三种动作都拦），把人话写进错误条并自动展开参数区 |
| 参数怎么传 | 新建：总是带（空值不传）；**继续/重启**：只有用户**改过**参数才带（没改就按原样继续，不擅自改变实例的跑法） |
| 后端不认 `--params` | 返 `backend_outdated` + 人话「Magic 正在 wt/live 分支加 ⇒ 硬起会跑成 bad_args…」，**不假装成功** |
| 卡片/详情显示用了哪份信号表 | 卡片副行加 `signal <文件名>`；详情加 `data-monitor-params-line`（来源 + 文件名 + 行数）；后端没写就如实说"未记录" |
| 失败可指导操作 | 「未计算」banner 下加 `data-monitor-failure-hint`：缺什么 + 去哪填 + 该策略最近回测用的是什么 |

实测（8090 真机）：摘要 `signal_path = signal_4h_fix.parquet（106980 行）· 默认取自最近回测 20261204_124806_20220101-20251231_full`；
清空 `signal_path` 后点启动 → 被拦下且 `runs` 数量不变（1 → 1）；
换一个无实例的策略带参启动 → `启动失败：后端 monitor.py 还不认 --params（Magic 正在 wt/live 分支加）⇒ 参数注入不了…`。

### 2026-12-04 四改：权益曲线叠加线可挂**右侧第二纵轴**（含 16:35 口径更正）

老板：「我叠加的是 BTC 标的，它的纵轴坐标默认是以我的权益曲线纵轴坐标来叠加的 … 应该在它右侧做一个和当前权益曲线对齐的纵轴，
这样不会使我要对比的标的因为我的权益过高，被压成处于底下的一条直线。」

**做了什么**

- `InteractiveChart` 支持第二根纵轴：`scales.y`（左）+ `scales.y2`（右，仅在有线挂右轴时出现）；
  两条轴共享同一 X 与同一绘图区高度；右轴**不画第二套横向网格**（否则两套刻度线糊成一片）。
- **每条线自己选轴**：线对象带 `axis: 'left' | 'right'`，图例上每行一个胶囊按钮（`data-axis-toggle`，文案「左轴 / 右轴」，
  紫色=右轴），点一下切换；**主策略线固定左轴**，不给按钮。
- 默认值：标的（instrument）→ **右轴**；本 run 基准 / 其他策略 run → 左轴；策略 → 左轴。
- 切轴会进图表重建签名（`sig` 里带 `L/R`），所以切换后立即按新轴重排刻度。
- 十字光标读数带轴标记；**超额**口径写在图上（`data-role="axis-hint"`）。

**🔴 16:35 老板更正口径（作废本单第一版的「右轴=真实价格」）**

老板看完第一版：「我觉得你左右两边都用归一到一来比较好……你这个样子的话，我就很难去把更多的线叠加上去。」
第一版右轴是 BTC 原始价格（54k~101k），而左轴是权益倍数（0~80）——**一边「多少钱」一边「涨了几倍」，量纲不同，加第二条线就比不了**。

改后（现行）：

| | 口径 | 实测（主策略 + BTC + ETH + SOL） |
|:--|:--|:--|
| 左轴 `y` | 策略/基准：**倍数**（首日=1） | 0.00 ~ 81.00 |
| 右轴 `y2` | 标的：**首日归一到 1 的倍数** | 0.00 ~ 2.90 |
| 三条标的归一末值 | 首日=1 | BTC 1.3214 / ETH 0.4721 / SOL 0.4111（对照：策略 72.1152） |

- 三条标的都从 **1.00** 出发 ⇒ 同一条右轴上能直接比高低（这正是老板「想叠更多线」的诉求），不再互相压平；
- 右轴刻度也按倍数显示（`0.50 / 1.00 / 1.50 …`），与左轴同一量纲语言；
- **超额口径**（图上已写明）：`超额 = 对照线倍数 ÷ 策略倍数 − 1`，括号里同时给**倍数差**（两者都是归一曲线，才成立）；
  读数实测：`2025-01-11　策略 14.9510　return 1.2833　BTCUSDT_1d（右轴） 1.9823　ETHUSDT_1d（右轴） 0.8721　SOLUSDT_1d（右轴） 1.0499　超额(vs SOLUSDT_1d) -92.98%（倍数差 -13.9010）`。
- 🔴 **归一化只发生在画图前**（`alignEquity()` 按本 run 日期轴前值填充、再除以首个可用值）；
  `trades.json` / CSV / 后端接口一律没动；取不到序列照旧显示「缺序列」。
- 读数行原来 `white-space:nowrap` 会被裁成省略号，已改成可换行（4 条线时一行放不下）。

**窄屏（Leader 点名要的数）**：1280 窗口下三方栏把中栏压到 ~330px，双轴 + 4 条线时**绘图区只剩 223px**
（`07-窄屏1280-双轴三标的.png`）—— 能画但基本没法比，建议 ≥1440 做多线对比。

## 独立前端服务（P0，2026-12-03）

同一份代码可以在 **DSH 之外**跑成独立 HTTP 服务（老板 2026-12-03 令：独立端口打开 + DSH 以插件打开同一端口）：

```powershell
# 本机（Windows）：默认 http://127.0.0.1:8787
node apps\dsh_adata_console\standalone.mjs

# 容器（Docker）：docker/ 下有 Dockerfile + compose.yml
cd apps\dsh_adata_console\docker
docker compose -f compose.yml up -d --build
```

- **一份后端**：`standalone.mjs` 给 `engine.js` 一个最小假 ctx（`logger` / `effect` / `webServer.register` /
  `connection.requestRejection`），路由与 API 与 DSH 插件**完全相同** —— 不存在两套后端。
- **一份前端**：`ui/standalone.html` + 平台垫片把 `ui/client.js`（原本走 `window.__ModuleLoader__` + `ctx.slots`）
  原样跑在普通页面里；React 19 由 `ui/vendor/react-dom-bundle.min.js` 自带（esbuild 打包，见 `ui/vendor/` 的 LICENSE）。
- **端口/鉴权**：默认只绑 `127.0.0.1:8787`；设 `ADATA_CONSOLE_TOKEN` 后所有请求要带令牌
  （`x-adata-console-token` 头 / `adata_console_token` cookie / 首次 `?token=` 进门，`/healthz` 永远免鉴权）。
- **访问入口**：compose 单一发布 `0.0.0.0:8787`（访问控制靠 Windows 防火墙 Private 放行，不靠 IP 绑定）——
  本机 `http://127.0.0.1:8787/`、局域网 `http://192.168.1.100:8787/`、tailnet `http://<TAILNET_IP>:8787/`；
  MagicDNS 备用 `http://console.tailnet.example:8788/`（`tailscale serve`，不依赖防火墙）。
  细节与排障见 `docker/README.md` §局域网 / tailnet 访问。
- **DSH 侧（2026-12-03 定稿）**：`ui/client.js` 用 `sidebar.panellist` 注册左侧栏入口（id `adata-console`），
  并用 `main` 槽位挂整页组件 —— **原生渲染、不是 iframe**；顶部 `conversation.view` tab（含旧的「仪表台·独立」）
  **已全部移除**。日常迭代只走这个原生入口；Docker 独立服务定位为**最终产品**，不再被 DSH 引用。
- **数据**：容器里代码烘进镜像（版本化资产）、数据只读挂载（`报告` / `工作区` / `apps\strategy`），
  索引缓存走命名卷 `/data/state`；容器重启后先载缓存、缓存失效自动重建。
- **容器运行时（2026-12-03 补）**：基底换成 `adata-py-probe:1`（Python 3.13 + duckdb/pandas）并拷入 Node，
  数据健康 / 门禁 / 实盘三页在容器内**真出读数**；`md_tools.exe` 是 Windows 二进制、容器里跑不了 ⇒
  走**宿主桥**（宿主跑 `md_tools status --json` 写 `_state/console_hostbridge`，容器读结果）。

## 策略研发页（2026-12-03 改造：家族树 / 交互图 / 绩效图）

老板 2026-12-03 的口径：「这个页面承载的功能就是查看回测和绩效，把它做好」——主动功能（发起回测等）**冻结**，
本轮只强化「看」。全部改动在 `ui/client.js`（DSH 插件与独立服务共用同一份），**不新增后端数据依赖**。

**三栏**（`--adc-col-left` 320 / 中栏弹性 / `--adc-col-right` 356）：

| 栏 | 内容 |
|:--|:--|
| 左 | **家族树**：默认**全部收起**（只列家族行：`▸ 名字 [成员数] N run ☆ ★ 最近活跃日`）、虚拟滚动；排序=**家族最新活跃时间**倒序，**置顶家族排最前**（点 ☆ 置顶，键 `adata-console:family-pins` 存 localStorage，刷新不丢）；搜索时自动展开命中家族 |
| 中 | **关键 6 数**（收益/年化/回撤/夏普/成交/胜率）→ 主图（多线 + 十字光标）→ 回撤三要素 → 月度热力图/收益分布 → 滚动指标 → 报告与产物 |
| 右 | 版本链 + **Run 表（默认只有两列：时间 / 收益 + 对比）**，不横向拖动；**悬停浮窗**给全部字段（年化/夏普/回撤/成交/胜率/区间/mode/sha8/最新·最佳），`position:fixed` 跟随鼠标、不被容器裁切 |

**家族分组**：默认**自动聚类** = 去掉市场前缀（`crypto_`/`btc_`/`etf_`/`fut_`/`ashare_`/`idx_`）后按
**token 对齐的最长公共前缀**聚类，前缀覆盖 ≥2 个成员才算家族，否则算单例
（实测 526 个策略目录 → 158 族 / 27 单例；Javes 用 520 个策略得 156 族 / 27 单例）。
精确分类走覆盖表，**代码里不硬编码任何分组**：

- 路由 `GET /adata-console/api/groups`（只读一个 JSON，返回 `{found, path, source, count, overrides}`）；
- 查找顺序：`ADATA_CONSOLE_GROUP_OVERRIDES` → `工作区/策略家族分类_20261203/group_overrides.json` → `<stateDir>/group_overrides.json`；
- 覆盖值：`策略名 → 家族名` 或 `策略名 → "__single__"`（判为独立）。读不到就 `found:false`，前端用自动聚类。

**交互图**：`ui/client.js` 的 `InteractiveChart`，渲染用 **uPlot 1.6.31**（MIT，见 `ui/vendor/LICENSE-uplot.txt`），
**以内联方式**放在 `client.js` 里（`uplotInline()`，源码来自 `vendor/uPlot.iife.min.js`，只多包一层函数作用域），
样式内联进 CSS。**不再走 `require.async` 的包内 chunk**：DSH 的 client module loader 会把
`<包名>/client.vendor-uplot.js` 当 bundle 拉下来，但要求它用**包全名 id** 经 `__ModuleLoader__.load` 注册，
相对 id 注册不进去 ⇒ 运行时报「loaded without registering …」并退回静态曲线（老板 2026-12-03 截图即此）。
内联后没有第二份文件、没有 id 解析，DSH 与独立服务行为一致。加载失败仍会退回手写 SVG（不白屏）。

- 十字光标：吸附最近 bar，读数行显示「日期 + 每条线数值 + 相对第一条的超额」；
- 缩放/平移/框选：滚轮以光标为锚点缩放、拖拽框选区间，松手显示该区间「收益 / 区间回撤」并可一键复位；
- **图例：👁 = 隐藏（数据还在）／× = 真删除（图例项消失）**；删除可**撤回**（图例里的「撤回删除（Ctrl+Z）」或键盘 Ctrl/⌘+Z，至少最近一次）；策略主线只可隐藏不可删；
- 多线叠加：默认「策略净值 + 第 1 条基准」，可加其它基准线、**其他策略的最新 run**、**任意标的序列（BTC/ETH/SOL…）**；
  一律按本 run 的日期轴**前值填充**、各自归一到 1；取不到就明说缺什么，**不造假线**。

**标的序列（BTC 同时段）**：数据源选**预生成 CSV**（一次生成、运行期零依赖、不动 lake）：

```
报告\仪表台\基准\BTCUSDT_1d.csv / ETHUSDT_1d.csv / SOLUSDT_1d.csv
生成：md_tools crypto query --symbol BTCUSDT --freq 1d --start 2022-01-01 --end 2026-12-31 \
      --out 报告\仪表台\基准\BTCUSDT_1d.csv
```

- 路由 `GET /adata-console/api/benchmarks` 只列目录（文件名/行数/首末日/是否可用），文件内容前端用 `/api/raw` 只读拉；
- 前端解析 `ts` + `close` 两列，按权益曲线日期前值填充、归一到首个可用值；
- 实测：`BTCUSDT_1d` 1796 根（2022-01-01 ~ 2026-12-01），与本 run（322 根）重叠 322 根，末值 2026-11-18 = 63036.8。

**绩效衍生指标（全部前端算，不新增后端字段）**：

| 指标 | 口径 |
|:--|:--|
| 月度收益 | 月内末值 / 上月末值 − 1（首月用月内首值做基） |
| 回撤段 | 连续 `dd<0` 一段 = 一次回撤；深度取段内最小 dd，恢复天数 = 谷底→回到 0 的自然日（未恢复记 null） |
| 平均回撤 / 最长恢复 / 平均恢复 | 对回撤段取均值 / 最大 |
| 滚动夏普 / 滚动波动 | 窗口 20/30/60/120 根 bar，年化 √252 |
| 收益分布 | 21 个等宽箱的逐 bar 收益直方图 + 最好/最差单根 |
| 权益峰值 / 距峰值 | `max(equity)` 与 `末值/峰值 − 1` |
| 最好/最差/平均每笔、最长/平均持仓 | 读同一 run 目录的 `trades.json`（经 `/api/raw` 只读）；持仓用 FIFO 把 buy/sell 按标的配对 |

⚠ `trades.json` 的 `pnl` 有 `null`（未实现）：**不能 `Number(null)`**（= 0，会把未实现盈亏混进平均），
必须跳过 null —— 这个坑是离线对拍（同一 run 独立 Python 复算）抓到的。

### 交易复盘：成交明细 + 点一行看 K 线（2026-12-04 老板需求）

**成交明细表**（中栏权益曲线下方，`data-role="trade-panel"`）

- 列：时间 / 标的 / 动作 / 价格 / 数量 / 名义额 / 手续费 / 盈亏 / 持仓时长；表头 9 列都可排序。
- 筛选：标的、动作（开多/开空/平多/平空）、盈亏正负、日期区间；计数显示「显示 N / 全部 M　配对 K 个持仓」。
- **虚拟滚动**：`TRADE_ROW_H=26`，只渲染可视区 ~21 行（2,500+ 行时内层高度 = 行数×26，不卡）。
- 开平配对：**同标的 FIFO**，`open+buy/close+sell` 与 `open+sell/close+buy` 互配；配不上的平仓单独保留（不硬配）。
  持仓时长 = 平仓时间 − 开仓时间。

⚠ **语义陷阱（做错整张图就废）**：`side` 是**成交方向、不是持仓方向** ——
`open`+`buy`=开多、`open`+`sell`=开空、`close`+`sell`=平多、`close`+`buy`=平空。
按「sell=卖」画，空头会被画成低位卖出的多头，因果全反。

**K 线弹窗**（点任意一行打开，`data-role="trade-kline-modal"`）

- Canvas 手绘蜡烛（不用 uPlot：uPlot 不原生支持蜡烛，标注本来就要自定义绘制）。
- 标注：开仓**三角**（开多向上=蓝 / 开空向下=橙）、平仓**方块**（盈绿/亏红）、开→平**浅蓝底纹 + 两侧虚线**=持仓区间。
- 周期 `1d/4h/1h`（默认取 `run.json` 的 `bars`，如 `bars.crypto.4h.parquet ⇒ 4h`；1m/5m 策略会把自身周期也列出来）。
- 窗口：成交前后各 30/60/120 根（默认 60）；持仓跨度过长时自动收缩 padding，保证 ≤1400 根。
- 逐笔导航：上一笔/下一笔（←/→）、Esc 关闭；标题栏给开/平时间·价·量·费·盈亏·持仓时长。
- 展开「原始 trades.json 记录」= 该笔（或该配对的两笔）**原样 JSON**，便于逐项核对。
- **取不到就明说**：报「缺 K 线」+ 错误原因 + 生成命令，**绝不画假蜡烛**。

**路由** `GET /adata-console/api/kline?symbol=&freq=&start=&end=&limit=`

- 后端 spawn `md_tools crypto query --symbol … --freq … --start … --end … --out <temp.csv>`（DSH 插件跑宿主 Node，
  不需要容器桥；临时 CSV 落系统 temp、读完即删，**不写 `报告\回测`**）。
- 缓存：同参数 10 分钟内直接回（`cached:true`），最多 60 条；同参数并发去重 + 全局并发闸 2。
- `limit` 默认 1500 根；区间超限返 `range_too_large`（防止一次拉全历史）。
- 错误码：`bad_args` / `bad_freq` / `range_too_large` / `md_tools_missing`(503) / `md_tools_timeout` /
  `md_tools_failed` / `empty_range`（附 `symbolSuspected` 表示「md_tools 返回 0 行，标的可能不存在」）。

**成交价 vs K 线开盘价（对拍口径，别当成 bug）**：回测 `run.json` 里记 `slippage=0.0005`，
成交价 = **下一根 bar 开盘价 × (1 ∓ 5bp)**（买 ×1.0005、卖 ×0.9995），手续费另记在 `fee`。
实测两笔逐位吻合：ETHUSDT `2229.59×0.9995=2228.475205`、BTCUSDT `86050.2×1.0005=86093.22510`。
⇒ 标注点与蜡烛开盘价会差 0.05%（图上不可见），**这是成本口径，不是错位**。

**本轮修的两个真 bug（都是实测抓到的）**

1. **十字光标刚出现就被清掉**：`ConsoleView` 每秒轮询 `/status` 会整树重渲染，`InteractiveChart` 的 effect 依赖
   `lines/dates` 数组身份 ⇒ **每秒销毁重建 4 张图**（实测累积 72 个实例、DOM 里只剩 4 个），光标状态每次都被重置。
   修法：effect 只依赖**数据签名**（`点数#每条线 key:长度`），渲染期最新数据放 `viewRef` 给 hooks 读。
2. **胜率进不了 Run 表**：索引 `run` 记录原先不存 `win_rate`，悬停浮窗只能显示 `—`；已给索引加 `win_rate`
   （`rec.win_rate` + `runBrief`）。⚠ 索引有复用逻辑，改字段后要**删掉派生缓存 `<stateDir>/index.json` 再重载 Host 插件**
   才会全量重扫（否则旧记录被原样复用）。

## 它做什么 / 不做什么

| 做 | 不做 |
|:--|:--|
| 扫 `报告\回测\<策略>\<run>\` 的 `run.json` + `metrics.json` 建索引（落 `$DSH_HOME/storages/adata-console/index.json`） | ❌ 不写 `报告\回测` 下任何文件（零写入，实测 sha256 对拍） |
| 提供策略清单 / 版本链 / 单 run 详情 / 曲线 / 画布文件清单的 JSON | ❌ 不跑回测、不改策略文件、不动生产台账 |
| 服务端渲染一份**降级页**（没有 GUI 也能人读，硬性约定「非交互可降级」） | ❌ 不做在线编辑器（P0 画布只读展示） |

## 路由（全部同源、走 `ctx.connection.requestRejection` 栅栏）

| 路由 | 用途 |
|:--|:--|
| `GET /adata-console` | 降级页：最近活跃 60 个策略的 HTML 表（含 run 数 / 最新 run / 五个指标） |
| `GET /adata-console/api/status` | 索引状态 + **建索引进度**（`progress.{building,phase,done,total}`） |
| `GET /adata-console/api/strategies?q=&sort=&limit=` | 策略清单；`sort ∈ active\|name\|runs\|return\|sharpe` |
| `GET /adata-console/api/versions?strategy=` | 版本链：按 `run.json.strategy_sha256` 分组 + **实时**策略文件 sha256 |
| `GET /adata-console/api/run?strategy=&run=` | 单 run 详情：perf/stats/window_perf/benchmarks + 权益 + 基准 + 回撤 + `report.md` + 9 件套存在性 |
| `GET /adata-console/api/compare?strategy=&a=&b=` | **两个 run 并排对比**：六项指标两侧值 + Δ(B−A)、决策/成交/拒单/卖出计数差、`run.json.params` 逐键 diff、两侧权益曲线（各自归一到 1）与基准 |
| `GET /adata-console/api/canvas` | 画布目录文件清单（`svg` / `png` / `md` / `json` / `other`） |
| `GET /adata-console/api/raw?path=` | 受栅栏的只读文件（只允许 `报告\回测` 与 `报告\仪表台` 两个根下的真实文件） |
| `GET /adata-console/api/page.html` | 与降级页**同一个渲染函数**的 HTML（供 CLI/审计存档，令牌可取） |
| `GET /adata-console/api/uigraph` | 自证：Client 半在不在浏览器模块图里 + **真取一次浏览器会拿到的 bundle** 看有没有 tab 注册代码 |
| `POST /adata-console/api/reindex` | 重建索引（增量；签名未变的 run 直接复用） |
| `GET /adata-console/api/monitor/status?market=crypto&slug=&limit=N` | 单个监测实例状态：跑没跑 / pid / **`runningStrategy`（该实例跑的策略名，未跑为空串）** / `health`（idle·ok·warn·bad）/ 最近一轮（含 `orders.anchor` 与 `gap`）/ 落盘轮数；`slug` 省略 = 旧单策略根（兼容只读） |
| `GET /adata-console/api/monitor/runs?market=crypto` | **全部监测实例**（多策略并行）：slug / 策略 / 引擎 / 节奏 / running / pid / lastBar / lastTs / rounds / health；含旧根 `''`，按 lastTs 降序 |
| `GET /adata-console/api/monitor/strategies?market=` | 可监测策略清单（按文件 mtime 降序，**mtime 相同时按 name 兜底**） |
| `POST /adata-console/api/monitor/start` | 启动监测（body `{market,strategy,engine,interval,slug?}`）；`slug` 缺省 = 策略名（去 `.py`）；**同 slug 在跑、或同一策略已在别的 slug 跑 ⇒ fail-closed 返 `busy`**；同时运行上限 `ADATA_MONITOR_MAX_RUNS`（默认 4）。**带已停止实例的原 `slug` = 「继续」**：沿用同一目录/缓存，轮次从 `rounds` 接着算，不是新建 |
| `POST /adata-console/api/monitor/stop` | 停掉一个实例（body `{market,slug}`；`slug` 省略时仅当恰好一个在跑才停，否则报 `bad_args` 并列出候选）；**整棵进程树 kill**（Windows `taskkill /T /F`；POSIX 子进程以 `detached` 启动、`kill(-pid)` 进程组 SIGKILL）+ 复核 pid 消失 |
| `POST /adata-console/api/monitor/once` | 只跑一轮（不常驻；body 同上，`slug` 决定用哪个实例的目录/状态）。**纯预览**：不写 `monitor.jsonl` / `monitor_prev.json` / `monitor_status.json`（2026-11-19 修，旧版会把实例改成 stopped） |
| `POST /adata-console/api/monitor/remove` | **删除一个已停止的实例**（body `{market,slug}`）：连实例目录（缓存/日志/账本）一起删，返回 `{removed,files,bytes}`。**在跑的实例拒删（409 busy，先 stop）**；`slug` 必须非空且不越界（`../` 之类返 `bad_args`）；目录已不在 ⇒ `removed:false` 幂等 |
| `GET /adata-console/api/health` · `gate/domains` · `gate/state` · `live` · `live/report` | 数据健康 / 门禁域清单与状态 / 实盘台账只读视图（`gate/run` 与 `health/refresh` 是显式 POST 动作） |

鉴权：浏览器侧用同源 cookie（与官方插件同一道栅栏）；CLI/Agent 侧用
`$DSH_HOME/storages/adata-console/control.token`（请求头 `x-adata-console-token`），
与 `@local/dsh-data-daily` 同一套做法。**令牌文件不进仓、只在用户目录**。

## 口径（为什么数字能和 CLI 逐值对上）

索引的每个字段都**照抄** `apps\strategy\reports.py::list_runs` 的口径，不做任何二次换算：

- 跳过 `_` 前缀的策略目录与 run 目录（CLI 同规则）；
- run 目录名必须匹配 `^\d{8}_\d{6}_(\d{8})-(\d{8})_(full|rolling|signal)$`（兼容旧式 `<时刻>_<模式>`）；
- 指标 = `metrics.json` 的 `perf.{total_return,annualized,max_drawdown,sharpe}`、`stats.trades`、
  `manage.converged`、`inputs_dirty`。

⇒ 页面显示的「run 数 / 最新 run 总收益 / 年化 / 回撤 / 夏普」与
`python -m strategy runs list <策略> --json` **逐值一致（0 差）**，对拍脚本见
`工作区\仪表台P0_20261105\_c2_c3.py`。

## fail-closed（读不到就是读不到）

`metrics.json` 缺失 / 读不到 / 解析失败 ⇒ `metricsState ∈ {missing,unreadable,invalid}`，
所有数值字段返回 `null`，前端显示「**未验证**」并列出错误原因。
**绝不填 0、绝不复用上一次的值** —— 免得把"没跑成"看成"跑成 0 收益"。

## 性能（实测，见 `工作区\仪表台P0_20261105\_c5_*.mjs`）

- 首屏（有缓存）：`status`+`strategies`+`versions`+`run` 四段合计 **~73 ms**；
- 首建索引：**~4 s**（306 策略 / 5094 run），期间 `/api/status` 照常回话（**每 40 个 run 让出一次事件循环**），
  前端显示「建索引中 N/M」而不是白屏；
- 索引过期（默认 15 分钟）后台增量重建，签名 = 目录 mtime + `run.json` mtime + `metrics.json` mtime。

## 装 / 停 / 卸

```powershell
# 装（bundle 是 junction，不拷贝；挪目录要先 remove_bundle）
plugin_manager action=install_bundle target=E:\A-data\apps\dsh_adata_console
plugin_manager action=install_bundle target=E:\A-data\apps\dsh_adata_console\ui

# 停用 / 恢复（Host 半）
plugin_manager action=set_bundle target=@local/dsh-adata-console    enabled=false
plugin_manager action=set_bundle target=@local/dsh-adata-console    enabled=true

# 停用 / 恢复（Client 半 = 左侧栏那个「仪表台」入口）
plugin_manager action=set_bundle target=@local/dsh-adata-console-ui enabled=false
plugin_manager action=set_bundle target=@local/dsh-adata-console-ui enabled=true

# 卸（连包一起删）
plugin_manager action=remove_bundle target=@local/dsh-adata-console-ui
plugin_manager action=remove_bundle target=@local/dsh-adata-console
```

改完代码**不用重启 DSH**：`index.js` 用 cache-buster（`./engine.js?v=<ts>`）装载 `engine.js`，
「停用→启用」即热更新。⚠️ 但**停用后立刻启用**偶尔会带着上一次的失败状态（`changed:false` + 旧诊断），
再点一次「停用」→「启用」即可。

## 实盘监测页口径（2026-11-17 事故后定死；2026-11-18 多实例改造）

老板报「实盘功能切不了策略，怎么切刷新一下还是跑 R4b」。实测 **Host 与监测进程全程正常、切换链路一直是好的**，
问题全在界面语义（细节与证据 → `.agents\docs\已知陷阱.md`「UI 不该让用户靠猜判断状态」）。现在写死在实现里：

1. **"正在跑哪个策略"只认 Host**：`monitor/runs` / `monitor/status` 返回的 `running` / `runningStrategy`
   （由 `monitor_status.json.strategy` 派生，前端保留 `status.status.strategy` 回退 ⇒ 不重启 `dsh web` 也生效）；
   状态栏 chip `data-monitor-running-strategy` 与信号流「策略」列都显示它。**下拉框只表示"下一次要启动谁"**，绝不拿它当运行态。
2. **多策略并行（2026-11-18）**：一个市场可同时跑多个实例（`<root>/<market>/<slug>/`，`slug` = 策略名去 `.py`）。
   - 「监测实例」表列出全部实例（策略/引擎/节奏/状态/健康/上次 bar/上次轮次/轮数/操作），行内可「停止」「跑一轮」；
     **已停止的行另有「继续」（`data-monitor-resume`）与「删除」**（删除要点两次）。
   - **「继续」= 带原 `slug` 再 `monitor/start`**：沿用同一目录与缓存，轮次接着上次；主按钮在该策略有已停止实例时也变「继续该实例」。
   - **宿主重启自动接回**：`engine.js::autoResumeMonitors()` 在插件启动时把 `running:true` 但 pid 已死的实例按原参数拉回同一 slug；
     用户主动停的不会拉起；`ADATA_MONITOR_AUTO_RESUME=0` 可关。
   - 主按钮 `data-monitor-start=start|restart|resume`：未运行 =「启动监测」、所选已在跑 =「重启监测」、
     选了别的策略 =「启动新实例」（**只新增，不停已运行的**；文案 `data-monitor-switch-hint=differs` 明说）。
   - 同策略只允许一份；同时运行上限 `ADATA_MONITOR_MAX_RUNS`（默认 4）；`stop` 必须带 `slug`（省略时仅当恰好一个在跑才停）。
3. **禁用按钮必须看得出来**：`.adc-btn:disabled { opacity:.42; cursor:not-allowed }`。
4. **选择要活过重挂载**：落 `localStorage['adc.monitor.strategy.<market>']`（`ConsoleView` 切分区会卸载重挂
   `LiveMonitorSection`，纯 React state 必丢）。
5. **持仓锚点（2026-11-18）**：目标持仓表多一列「持有锚点」（`data-monitor-anchor`）——开仓 bar 时间 @ 开仓价、
   持有 N/M 根 · 剩 K 根、到期 bar、按参考价的浮动盈亏。锚点由 `monitor.py::_anchor_block` 从 `dec_magic.parquet`
   的 signal 段反推（开仓价 = 事件 bar 的**下一根 bar 开盘价**，模拟口径、不是成交价）；取不到就明说 `why`，不假装有锚点。
6. **健康度与漏 bar**：`health.level = idle|ok|warn|bad`（停止 = idle「已停止」；超过 `2×interval+120s` 无新轮 = bad；
   有连续失败/漏 bar = warn）。`gap` 报 `missed_bars` 与停机期间**错过的开仓事件**；`prev_reset` 表示上轮参照已重置
   （切策略/首轮），不拿旧策略目标当参照。

⚠️ 前端改动**热生效**（`ui/` 无构建步骤，浏览器跑的就是仓库源码）；`engine.js` / `index.js` 属 Host 半，
「停用→启用」插件即热更新（`index.js` 用 `?v=<ts>` 装载），**不用重启 `dsh web`**。
⚠️ `_why_block` / `_anchor_block` 在**监测子进程**里每轮计算 ⇒ 改完要重启监测进程才生效。

## 「怎么买 / 怎么卖」操作单（2026-11-17 老板需求，监测记录 schema=2）

老板原话：「显示最近信号的时候，应该同步显示该怎么买入以及该怎么卖出」。落地在两处：

1. **记录侧**（`apps\live_crypto\monitor.py::orders_block`）：每轮 `monitor.jsonl` 记录多一个
   `orders`（`schema=2`）——按**真实下单方向**分 `buy[]` / `sell[]` 两组，另有 `positions[]`（本轮目标持仓）、
   `hold_n`、`skip[]`、`exit{...}`、`summary`、`basis`、`notional_base`。
   - 意图 `_intent(w, prev)`：`open` / `add` / `reduce` / `close` / `flip` / `hold`（比对**上一轮目标**，本机无账户）；
     `_order_side`：开多/加多/减多/平空 ⇒ `BUY`，开空/加空/减空/平多 ⇒ `SELL`（**做空开仓 = SELL**）。
   - 名义/数量按 `notional_base`（默认 1000 USDT）折算；`margin = 名义 ÷ 交易所杠杆`；参考价取 bars 缓存最后一根**已收盘** bar 的 close。
   - 出场规则 `exit` 只从策略 `CONFIG.params` 原样取（`tp` / `sl` / `hold_bars` / `bars_per_day`），**不代算价位**
     （真正价位取决于实际入场价，本机无账户）。
   - 引擎没算出目标（`res` 无 targets）⇒ `orders=None`，**不编空操作单**；`_seeding_record` / `_unsupported_record` 给 `_empty_orders(...)`。
2. **页面侧**（`ui\client.js::renderOrders`）：放在状态栏之后、最近一轮目标之前的主位；
   带本金输入（`data-monitor-notional`，落 `localStorage['adc.monitor.notional']`，等比缩放）、
   目标持仓表（`data-table=monitor-positions`）、增量单表（`monitor-orders-buy|sell`）、
   「不动 N 只」、跳过说明、出场规则（`data-monitor-order-exit`）+ 口径（`data-monitor-order-exit-how`）；
   信号流另有「单」列（`data-round-orders` = `B{n}/S{n}` 或 `none`），点开任一轮可见**当时**的操作单。

🔴 三条口径红线（别改回去）：**① frac 不许冒充 weight**（尺寸列按 `decisions` 真实列报）；
**② 不按当前价代算止盈/止损价位**（只报幅度，价位取决于入场价）；**③ 这是建议、页面永不下单**（`EXEC` 恒 off）。

## 已知陷阱（都踩过）

1. **`ctx.clientModules` 不能直接取**：没写进 `inject` 的 Host 服务，任何属性访问都抛
   `cannot get property "clientModules" without inject`（Cordis 反射代理），`ctx.get()` 也救不了 ⇒
   本包**不读**该服务；Client 半是否进浏览器模块图由独立渲染自测证明。
2. **增量签名必须含 `run.json` 的 mtime**：只签目录 mtime + `metrics.json` 时，改写 `run.json`
   （比如补 `strategy_sha256`）在缓存里"看不见"（夹具实测踩到）。
3. **`benchmark_curve.csv` 有两种表头**：`date,equal_weight,index_000300.SH`（2749 个 run）与
   `date,return`（2347 个 run，加密域）；`#` 注释行数不定，且**一行一根 bar（同一日期多行）**⇒
   按表头通用解析 + 按日期取末值，不假设列名。
4. **`perf.max_drawdown` 存正幅值**（0.212028 = 回撤 21.20%），与 CLI 一致；页面按惯例显示负号，
   原值放 `title` 里以便逐值核对。
5. **策略文件定位**：先信 `run.json.strategy_file`（3349/5100 个 run 是 `null`），再按文件名在
   `工作区`（限深 3、跳过 junction）与 `apps\strategy`（限深 6）里搜；都找不到就如实说"未定位"。
6. **中文一律 UTF-8**：`readFileSync(..., 'utf8')` + 去 BOM；CLI 侧一律 `PYTHONIOENCODING=utf-8`。

## 怎么验（不装浏览器也能验）

**验法 A：仓内静态自检（不依赖任何工作区脚本，推荐先跑）**

```powershell
cd E:\A-data\apps\dsh_adata_console
node --check index.js; node --check engine.js; node --check ui\index.js; node --check ui\client.js
python -c "import json;[json.load(open(p,encoding='utf-8')) for p in ('package.json','ui/package.json','locale/zh.json','locale/en.json','ui/locale/zh.json','ui/locale/en.json')];print('json ok')"
```

**验法 B：活体渲染（需要装好的 DSH + 浏览器）**：打开仪表台 →「策略研发」页能列出 `报告\回测` 的 run、点开有曲线与指标；这是 Client 半真渲染的判据。

**验法 D：实盘监测页真浏览器 15 判据（零副作用，正式资产）**

```powershell
node apps\dsh_adata_console\tools\verify-monitor-ui.mjs --json   # rc=0 全绿；需活着的 dsh web + Chrome
```

**验法 D2：离线渲染验收（不需要 dsh web / 不碰运行中实例，2026-11-20 加）**

```powershell
node apps\dsh_adata_console\tools\verify-monitor-ui.mjs --offline <monitor.jsonl 里的一条 record.json> --out <输出目录>
```

把**真实记录**喂给 `ui\client.js` 里真正的渲染函数（经 `globalThis.__ADATA_CONSOLE_TEST_HOOKS__` 取
`anchorCell/orderTable/renderOrders`，生产无该全局 ⇒ 空转），在 `node:vm` 里渲成文本/HTML 并出图，
判据 B0~B9（触发价/存活段数/兜底到期/fail-closed/旧格式向后兼容…）。改动展示层后**先跑它**再动真浏览器。

headless Chrome + **临时 profile**（不碰用户浏览器与 localStorage），Host 真相用控制令牌直连 `/monitor/runs` /
`/monitor/status` 取（不信页面自己的话），**只点导航/改下拉，绝不点启动/停止/重启/继续/跑一轮**。判据 A1~A12 见脚本头注释
（A1 运行态三态、A4 多实例提示、A7 操作单同源、A8 实例表与 Host 同数、A9 持有锚点列有内容、
A10 已停止实例有「删除」入口而在跑实例没有、A11 删除要二次确认（第一下只上膛、Host runs 数不变）、
A12 已停止实例有「继续」入口而在跑实例没有）。
变异实验两批都做红了：① 状态栏恒「策略未运行」+ `readStoredStrategy` 恒空 ⇒ **4/6，rc=1**；
② 目标持仓表清空 + 「单」列改名 + 出场规则标题串删掉 ⇒ **7/10，rc=1**（A1~A6 仍绿 ⇒ 判据互不污染）。

**验法 C：历史工作区脚本（P0 期一次性资产，不随 app 打包、可整体清理）**：
`E:\A-data\工作区\仪表台P0_20261105\` 下有 `_selftest.mjs` / `_c5_cold.mjs` / `_c5_timing.mjs` / `_rendertest.mjs` / `_c2_c3.py` / `_zero_write.py` 等。
运行前提：`node` 可用；`_rendertest.mjs` 需**活着的 DSH**（它打真实服务）；夹具服务由 `_fixture_server.mjs` 起。
这些文件按「需要第二次运行吗？」判据属过程资产 —— **删掉不会让 app 失效**；要长期保留须先迁成正式资产（DEF-20261110-35）。
