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
  加密页五段：① 监测状态条（是否在跑 / 引擎 / 节奏 / 上次 bar / rc / 耗时 / 隔离目录与目录内容）
  ② 选择器（策略下拉 + 引擎 magic|intraday + 节奏 60/300/900/1800s + 启动/停止/跑一轮）
  ③ **怎么买 / 怎么卖**（操作单，`data-monitor-orders`）—— 见下条
  ④ 信号流（每轮一行：时间 · bar · 策略 · 目标数 · 触发数 · 单 · 被挡原因码 · 耗时；点开看该轮完整 JSON + 该轮操作单）
  ⑤ 最近一轮目标（symbol→权重，按 |w| 排序）+ 被挡原因统计 + **「为什么没触发」**
  （`why`：一句话摘要 + 策略参数原样 + 最近一次信号 bar；策略没暴露触发距离时**明写"未暴露"**，不编）。
  A 股页同骨架（信号来自 `python -m live signals`，含水位落后判红）；期货页 = 「暂无期货实盘（占位）」。
  后端：`GET /api/monitor/status|strategies`、`POST /api/monitor/start|stop|once`；
  隔离根 `_state\console_monitor\<market>\`（独立锁 / 独立 bars_cache / 独立 monitor.jsonl），与生产 state 零共享。

  🔴 **操作单（怎么买 / 怎么卖）的语义（2026-11-17 老板需求，别再改回去）**：
  - 数据来自记录里的 `orders`（`schema=2`）：`buy[]` / `sell[]` 按**真实下单方向**分组（做空开仓 = SELL），
    `positions[]` = 本轮目标持仓（只列 |目标|>0 的），`hold_n` / `skip[]` / `exit` / `summary` / `basis`。
  - **本金可改**：`data-monitor-notional`（默认 1000 USDT，落 `localStorage['adc.monitor.notional']`），
    名义/数量/保证金按「页面本金 ÷ 记录 `notional_base`」等比缩放；记录里只存权重 + 参考价，不写死金额。
  - **目标持仓表的"动作"不带下单方向括号**（旧实现显示「做空·持有中（SELL）」会被读成"现在就卖"），
    方向只放 tooltip；每行备注直接写「平仓要 BUY / SELL」= 这一只怎么退出。
  - **出场规则只报幅度、不报价位**：`exit` 原样取策略 `tp/sl/hold_bars/bars_per_day`，
    价位取决于实际入场价（本机无账户）⇒ 明写「不代算价位」。**不许按当前参考价推算止盈止损价。**
  - 旧记录（无 `orders`）显示「旧格式 ⇒ 不编操作单」，**不许拿缺字段的记录脑补单子**。

  🔴 **切换策略的语义（2026-11-17 事故后定死，别再改回去）**：
  - **运行态只认 Host**：状态栏 chip `data-monitor-running-strategy` 显示 `status.runningStrategy`
    （`monitor_status.json.strategy` 派生；前端留 `status.status.strategy` 回退 ⇒ 不重启 DSH 也生效），
    信号流表也有「策略」列。**下拉框只表示"下一次要启动谁"** —— 它绑的是本地 state，拿它当运行态就是事故根源。
  - **主按钮按状态变形**（`data-monitor-primary` / `data-monitor-start=start|switch`）：
    未运行「启动监测」/ 跑的就是所选「重启监测」/ 跑的是别的「切换策略」（= 先 `stop` 成功再 `start`，两步分别报错）。
    提示行 `data-monitor-switch-hint` 给 `differs|same|idle` 三态中文说明。
    **不许因为"在跑"就禁用启动按钮** —— 旧实现那样做，且 `.adc-btn` 没有 `:disabled` 样式，点下去**静默无反应**。
  - **选择活过重挂载**：`localStorage['adc.monitor.strategy.<market>']`（`ConsoleView` 切分区会卸载重挂本组件）。
  - **尺寸列口径**：decisions 里 `weight` 有就用，没有回退 `frac`，两者都没有就明说；
    表头显示真实列名 `尺寸(<size_col>)`，**frac 不许冒充 weight**（`frac×leverage` 才是目标权重）。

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

**离线渲染验收（2026-11-20 加，改这里的渲染代码必跑）**：

```powershell
node apps\dsh_adata_console\tools\verify-monitor-ui.mjs --offline <monitor.jsonl 里的一条 record.json> --out <输出目录>
```

它在 `node:vm` 里加载**本文件**（`client.js`），经 `globalThis.__ADATA_CONSOLE_TEST_HOOKS__`
（生产环境无该全局 ⇒ 空转）取到真实的 `anchorCell` / `orderTable` / `renderOrders`，
把真实 record 渲成文本/HTML 并出图（判据 B0~B9：平仓触发价 / 存活段数 / 兜底到期 /
fail-closed 不撒谎 / 旧格式向后兼容）。不需要 dsh web，也不碰运行中实例。

**多腿合一（`per_leg`）也要验（2026-11-22 加）**：同目录放一份 `record_per_leg.json`
（真 `crypto_magic_r5e` 参数 + 真后端函数产出；造法见 `工作区\出场语义per_leg_20261122\_make_per_leg_record.py`），
脚本会自动多跑 `B10`（中性说明：`多腿合一 · 无单一平仓触发价` + 各腿上限 + 各腿兜底不可知，**不许 ⚠️**）、
`B11`（`data-anchor-exit-state="per_leg"` / `data-monitor-exit-how-kind="per-leg"`）与两个**变异反证**
（`M1` 把 per_leg 当算失败、`M2` 文案退回「最长持有 N 根」⇒ 两者都必须判红，否则说明判据失效）。

## 卸载

```powershell
plugin_manager action=set_bundle target=@local/dsh-adata-console-ui enabled=false   # tab 立刻消失（刷新页面后）
plugin_manager action=remove_bundle target=@local/dsh-adata-console-ui             # 连包一起删
```
