# @local/dsh-adata-console-ui — 仪表台（Client 半 / 会话视图 tab）

在 DSH Web GUI 里给「仪表台」一个**与「对话」「轨迹」同一行**的会话视图 tab
（老板明确否决左侧栏入口）：`id=adata-console`，`order=20`，label **仪表台**，点开是整页策略研发界面。

## 槽位与注册方式

```js
ctx.slots.inject('conversation.view', () => ctx.slots.register({
  name: 'conversation.view',   // kind:list / scope:session（由 dsh-client-ui-conversation 声明）
  id: 'adata-console',
  order: 20,                    // 「轨迹」是 10，仪表台排它后面
  locale: NS,
  label: () => t('view.label'), // 「仪表台」
}, ConsoleView))
```

`conversation.view` 的 tab 行由 `dsh-client-ui-conversation` 用
`slots.entries('conversation.view')` 枚举 + `renderSlot('conversation.view', …)` 渲染；
官方「轨迹」插件用的是同一个 API（`dsh-client-ui-trajectory/lib/client.js`）。

## 页面结构（三栏 + 底部抽屉）

```
┌ 头部：标题 · 分区（策略研发/数据健康/门禁/实盘）· 索引状态 · 刷新 · 重建索引 · 画布 ┐
├ 策略清单（280px，可收起→34px）│ 回测详情 + 图表（主位，minmax(0,1fr)）│ 版本链（316px，可收起→34px） ┤
└ 画布抽屉（点「画布」展开：svg/png 直接显示，md 折叠展开）                            ┘
```

> 🔴 2026-11-06 老板定的顺序：**回测详情是主位**，版本链移到最右。
> 两栏各自「收起 / 展开」（`data-collapse` / `data-expand`），收起后只剩一条 34px 窄边（竖排标题），
> 点一下就展开；收起状态**只记在本次会话**（不持久化）。收起时中间栏自动吃掉腾出的宽度。

- **策略清单**：搜索框 + 排序（最近活跃 / 名称 / run 数 / 最新总收益 / 最新夏普）；
  每行 = 策略名 · 状态徽章（在役/休眠/退役/实验）· run 数 · 最新 run 时间 · 最新总收益 · 夏普。
  状态口径写在列表底部（**活跃度，不是投资结论**）。
- **版本链**：顶部卡片 = 「当前工作区策略文件」实时 sha8 + 路径 + mtime + 是否与历史版本一致；
  下面每个版本节点 = `v1..vN` · `strategy_sha256` 前 8 位 · run 数 · 首跑/末跑 · 最佳与最新总收益；
  实时 sha 与**所有**历史节点都不同 ⇒ 末尾多一个**灰色虚线**节点「未回测的新版本」。
  选中版本后列出该版本的 run（点击切换详情）。
  每个版本节点和每条 run 都有「对比」按钮：**选两个**后右栏自动切到**对比面板** ——
  指标表（六项：两侧值 + Δ(B−A)）· 决策/成交/拒单/卖出计数表 · `run.json.params` 逐键 diff
  （变了的展开、没变的折叠成一行）· 两条权益曲线同轴叠加（各自首日归一到 1，可勾「叠加基准」）。
  两侧区间不同时面板会明确警告「不可直接横比」，并说明横轴是各自第 N 个点。
- **回测详情**：10 张指标卡（总收益 / 年化 / 最大回撤 / 夏普 / 成交 / 胜率 / 期末权益 / 总费用 /
  观测数 / 拒单，鼠标悬停显示原值）· 权益曲线（首日归一，叠加同池等权基准）· 回撤曲线 ·
  `performance.png` 原件 · `report.md` 原文（极简 markdown 渲染）· 9 件套存在性。
- **画布**：扫 `报告\仪表台\自定义\`，按类型渲染；契约见该目录的 `README.md`。

## 另外三个分区（同一 tab 内切换，不挤掉策略研发）

- **数据健康**（`md_tools status --json`）：11 个 section 卡片 + summary。
  🔴 2026-11-06 老板反馈「crypto 从没有 ok 过」—— 展示层解法：
  `detail.tables` 里带逐档位水位（`kline:1m` / `1h` / `1d`）的域，卡片展开成
  「档位 / 落后小时 / 新鲜标的 / 覆盖率 / 水位」小表（crypto 卡会跨两列）；
  落后值取 `floor(median_lag_hours)`，与 `md_tools status` 的 note 文案逐值一致
  （`2h / 3h / 26h` 对应 note 的 `1m 2h / 1h 3h / 1d 26h`）。
  `judged=false`（只报不判）的域用**灰色虚线 + 黄点**徽标「只报不判」，并在卡上写
  「数据源判定见 md_tools status，本卡只报不判」—— 与真告警（实心黄/红标）视觉区分。
  卡片右上角固定写 `最新 <latest> · 采集于 hh:mm:ss`（**别把 latest 当实时读数**）。
- **门禁**：域清单（`--dry-run --full --json` 实时读，2026-11-08 实测 77 域）+ 最近一次运行结果。
  **刷新不会跑任何域**：GET 只读缓存，运行只由按钮触发（sec 档 / dev 档 / 跑此域），
  单飞（并发第二次 409）、结果落盘、全量档被拒（只能终端 `--full --yes`）。
- **实盘 = 本机信号监测**（老板 2026-11-06 改方向：「不是一个账本台账，而是实盘信号监测」）。
  🔴 顶部固定横幅「只产出信号 · 不读账户 · 不下单 · 不写事实表」；**没有任何下单/改台账入口**。
  三个界面：**加密（默认，完整版）/ A 股（骨架）/ 期货（占位）**（`data-live-market-tab`）。
  加密页四段：① 监测状态条（是否在跑 / 引擎 / 节奏 / 上次 bar / rc / 耗时 / 隔离目录与目录内容）
  ② 选择器（策略下拉 + 引擎 magic|intraday + 节奏 60/300/900/1800s + 启动/停止/跑一轮）
  ③ 信号流（每轮一行：时间 · bar · 目标数 · 触发数 · 被挡原因码 · 耗时；点开看该轮完整 JSON）
  ④ 最近一轮目标（symbol→权重，按 |w| 排序）+ 被挡原因统计 + **「为什么没触发」**
  （`why`：一句话摘要 + 策略参数原样 + 最近一次信号 bar；策略没暴露触发距离时**明写"未暴露"**，不编）。
  A 股页同骨架（信号来自 `python -m live signals`，含水位落后判红）；期货页 = 「暂无期货实盘（占位）」。
  后端：`GET /api/monitor/status|strategies`、`POST /api/monitor/start|stop|once`；
  隔离根 `_state\console_monitor\<market>\`（独立锁 / 独立 bars_cache / 独立 monitor.jsonl），与生产 state 零共享。

## 零构建、零第三方依赖

手写 `client.js`，用平台的 `window.__ModuleLoader__.load` 注册懒工厂；React 来自平台共享模块表，
**不引任何第三方图表库、不打包、不需要 `pnpm run dev:web`**。曲线是手写 SVG
（`<path>` 折线 + 面积），每张图带 `data-chart-points` 属性 = 实际绘制点数，便于对拍 CSV 行数。

## 为什么单独一个包（而不是给 Host 包加 `dsh.client`）

`dsh-client-modules` 把"某个包是不是客户端包"的判定**按 Loader specifier 缓存到进程重启**
（命中缓存直接返回，不重读 `package.json`）。Host 包 `@local/dsh-adata-console` 在装 UI 之前
已经被扫过一次（当时没有 `dsh.client`），**给同一个包补声明，停用→启用不会生效**，只能重启 DSH。
做成独立包（新 specifier ⇒ 新缓存键）就能**立即进模块图、不用重启**。

`dsh.client.inject` 按「会话视图」的真实依赖写：`dsh-client-locale`（文案）+
`dsh-client-ui-conversation`（声明并渲染 `conversation.view`）+ `dsh-client-ui-renderer`（slots 宿主）。

## 数据从哪来

全部来自 `@local/dsh-adata-console` 的 `/adata-console/api/*` 路由，本包**不含任何后端逻辑**；
同源 `fetch` 自动带 DSH 浏览器 cookie，Host 侧走 `ctx.connection.requestRejection` 栅栏。

## 怎么验（不需要真浏览器）

`工作区\仪表台P0_20261105\_rendertest.mjs` 用假 `window.__ModuleLoader__` + 最小 React shim
跑 `apply(ctx)` 并**真渲染**整页（fetch 打到活着的 DSH），断言：

- 注册的是 `conversation.view` / `id=adata-console` / `order=20` / `label=仪表台`；
- 左栏渲染出全部策略行、版本链渲染出各版本节点、详情面板渲染出指标卡与曲线点数；
- 夹具下「未回测的新版本」灰色节点与「未验证」fail-closed 横幅都能出现。

## 卸载

```powershell
plugin_manager action=set_bundle target=@local/dsh-adata-console-ui enabled=false   # tab 立刻消失（刷新页面后）
plugin_manager action=remove_bundle target=@local/dsh-adata-console-ui             # 连包一起删
```
