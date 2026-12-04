# 本机仪表台·加密监测（`live_crypto.monitor`）的 code 语义（2026-11-12）

> 适用：老板本机仪表台「实盘·加密」的监测轮（`python -m live_crypto.monitor ...`），不是服务器容器。
> 记录落在 `<root>\monitor.jsonl` + `monitor_status.json`；一轮 `record` 的 `ok / computed / code / cache_ok` 是判读入口。

## 1. 四个 code 的语义（别混）

| code | 含义 | 能不能等它自己变绿 | 判读 |
|:--|:--|:--|:--|
| `null`（code 为空） | 本轮真算完：引擎 `ok=true`、`computed=true` | — | `targets` 才是可信目标；`cache_ok=true` 表示缓存窗口过 `need` |
| `SEEDING` | 缓存不足，**但本轮确实补进了数据**（`pages/bars>0`，或 `min_after > min_before`） | 能：下一轮继续补，补够即转 `null` | 看 `seed.pages/bars/min_after`；连续多轮 `SEEDING` 且 `bars` 递增属正常 |
| `SEED_FAILED` | 缓存不足且**零进展**（`pages=0 && bars=0 && min_after<=min_before`；`min_after` 只等于补前值**不算**进展），或补完仍不达标 | 不能：查 `reason` 的首个错误（常见 `-1121 BAD_SYMBOL`、网络/代理、权限） | `seed.errors` 会带原始错误；`blocked` 与 `why.summary` 都写 `SEED_FAILED` |
| `UNSUPPORTED_UNIVERSE` | 策略声明全池（`crypto:ALL` / `crypto:*`），实盘 magic 引擎没有可执行的全池解析 | 不能：必须改策略或做「全池实盘化」专项 | `reason` 会点名 `CONFIG.universe='crypto:ALL'`；`monitor` 与 `magic --json` 都返回这个 code（`rc=1`） |

补充：`BARS_UNAVAILABLE` 是引擎侧（`magic.run_round`）自己的 fail-closed code，表示缓存窗口没通过 `read_window`（缺标的 / 根数不足 / 水位落后）；监测层会原样透传。

## 2. `live.symbols` 覆盖口（策略侧显式列表）

`apps/live_crypto/intraday.py::load_spec` 的解析顺序：

1. `CONFIG.live.symbols` 非空 ⇒ 用它（**必须是 `"crypto:SYM1,SYM2,..."` 形式**，与 `CONFIG.universe` 同语法）；
2. 否则用 `CONFIG.universe`（此时 `crypto:ALL` 会触发 `UNSUPPORTED_UNIVERSE`）。

`live.warmup_bars`（可选，整数）会进 `load_spec()["warmup_bars"]`，再传给 `bars_cache.need_for_live`：**它精确决定每标的至少多少根缓存**（1d 缺省 10；写了 210 就必须有 210 根，否则 `read_window` fail-closed）。缓存保留期由 `merge/seed` 按 need 自动扩，不需要另配 `KEEP_DAYS`。

🔴 **窗口会自动加「持仓余量」（2026-11-19 修，AKEUSDT 实测）**：策略里的 `rn >= min_bars` 是**窗口相对**判据。
窗口只给 `min_bars` 根时，只有最新一根的 `rn` 刚好够线；下一根到来、最老一根被挤掉后，事件 bar 的 `rn`
就掉到 `min_bars` 以下 ⇒ 整段 span 从决策表消失 ⇒ **已开仓位被凭空平掉**（实测 11-18 08:00 还报持有、
11-18 20:00 目标变 0，锚点也跟着从「持有 32 根」缩成「持有 1 根」）。
所以 `bars_cache.warmup_with_hold()` 把有效窗口取成 `max(live.warmup_bars, min_bars + hold_bars + 2)`：
事件从出生到满 `hold_bars` 都留在 `rn >= min_bars` 区间内。声明了 `min_bars` 的策略自动享受，不用改策略文件；
引擎（`magic.live_need`）与监测预 seed（`monitor.ensure_cache_ready`）走同一函数，两边不会打架。

示例（`crypto_trend_daily_v3.py`）：`CONFIG.universe` 保持 `"crypto:ALL"`（回测当窗展开语义不变），只加：

```python
"live": {"symbols": "crypto:BTCUSDT,ETHUSDT,...", "warmup_bars": 210},
```

⚠️ 清单不会自动跟新上架/下架同步；维护 = 重跑 `工作区\仪表台_实盘启动_20261112\_gen_live_symbols.py` 后替换字符串。

### 2.1 预 seed 与引擎必须用同一个 universe（2026-11-12 D1）

`monitor.ensure_cache_ready()` 在 seed 前会按**执行 env**（通常 `testnet`）的 `exchangeInfo` 过滤标的（`magic._filter_tradable` 同源）；本交易所不存在/非 TRADING 的标的**不补缓存**，只在返回的 `n_dropped / dropped_symbols` 里记账。

原因：`magic.run_round` 会把不可交易标的从 `spec["symbols"]` 剔除，随后 `bars_cache.merge(..., symbols=...)` 又把该标的从缓存裁掉。若 monitor 先补了它，下一轮又从 0 根重拉 —— 实测 `ICPUSDT`（主网 `TRADING`、测试网 `exchangeInfo` 无此标的）每轮白拉 38,400 根 15m，`min_before` 恒 0。修复后缓存保持 57 只，连续 3 轮 `needed=false`，轮耗时 40~47s。

### 2.2 同骨架变体必须各自带 `live` 块（2026-11-17 事故）

`load_spec` 只读**当前策略文件**的 `CONFIG.live`，**不继承**父策略 —— 用「复制父文件改参数」的方式新建变体时，`live` 块最容易被漏掉。实测：`crypto_bear_rally_fade_4h_d1_2x.py`（2x 定档，2026-11-17 17:33 新建）只声明了 `universe=["crypto:ALL"]`，没带 1x 父策略 2026-11-16 补的 44 只清单 ⇒ 仪表台每轮「未计算（UNSUPPORTED_UNIVERSE）」，老板截图时已连续两轮（20:12 / 20:17）。

修法 = 变体自己补一份**与父文件同串**的 `live.symbols` + `warmup_bars`（本次补后 20:22 那轮 `computed=true`、bar=`2026-11-17T08:00`、42 只目标、`gross=0.2`）。判据 = `apps/live_crypto/tests/test_live_block_variants.py`（家族 glob + 同串 + warmup + 变异实证，22 例）：新增 4h 熊市反弹变体而不带 live 块 ⇒ 该测试直接红，不必等老板截图。

⚠️ 广度闸（`breadth_min`）在实盘按清单内（42 只）聚合，与回测全池口径有差异 —— 「全池实盘化」未做前的已知偏差；读数只作监测，不作 2x 上线放行依据。

## 3. 监测靠什么活着（本机）

- 唯一内建管理器 = `apps/dsh_adata_console/engine.js::startMonitor`：DSH 控制台把 `python -m live_crypto.monitor ...` 作为**子进程**拉起，`stopMonitor` 用 `taskkill /T /F` 杀整树。
- **没有** monitor 的 Windows 计划任务；`A-data *` 计划任务全 Disabled 是预期态。⇒ 机器重启 / DSH 控制台重启后**不会自动恢复**；要长期在跑必须加一个计划任务或外部 supervisor（属另行拍板的系统改动）。
  🔴 **2026-11-19 补：宿主重启自动接回** —— DSH 控制台（node 宿主）重启会把它拉起的监测子进程一起带走（12:30 升级窗口实测：最后一轮 12:25 后无输出）。现在 `engine.js::autoResumeMonitors()` 在插件启动时扫各实例 `monitor_status.json`：`running === true` 且 `pid` 已死 ⇒ 按原 `strategy/engine/interval` 拉回**同一个 slug**（轮次续上，不新建）。用户主动停止（`running === false`）**不会**被拉起；`ADATA_MONITOR_AUTO_RESUME=0` 可关。机器重启仍不覆盖（宿主自己都没起）。
- 直接 `Start-Process` 起也能跑，但同样没有自动重启；`monitor_status.json` 的 `running/pid` 是判断它在不在的唯一依据（`monitor.lock` 只做单例，陈旧锁会自动接管）。
- **多实例（2026-11-18）**：一个市场可同时跑多个策略实例，每个实例一个 slug 目录（见 §7）；`startMonitor` 的护栏 = 同 slug 不重开、**同一策略不许开两份**、总实例数上限 `ADATA_MONITOR_MAX_RUNS`（缺省 4）。`stopMonitor` 只传 market 时，唯一在跑才允许停；多个在跑必须带 `slug`（否则 `bad_args` 并列出可选 slug）。
- **继续已停止的实例（2026-11-19）**：页面在「已停止」行给「继续」按钮（`data-monitor-resume`）＝ `POST /monitor/start` 带原 `slug`；**沿用同一目录与缓存，轮次从 `rounds` 接着算**（不是新建）。主按钮在该策略有已停止实例时也变「继续该实例」。旧口径「停了只能重新开始新的实例」已废。
- **试跑一轮不改实例状态（2026-11-19 修）**：`monitor.py --once` 现在是**纯预览** —— 不写 `monitor.jsonl` / `monitor_prev.json` / `monitor_status.json`。此前实例已停时点「试跑一轮」会把该轮写进历史、并把 `status` 改成 `running:false`（pid 指向试跑进程），页面看起来像「自己停了」。
- **删除实例（2026-11-18）**：不想要的实例用 `removeMonitor`（API `POST /monitor/remove`，页面在「已停止」行给「删除」按钮，需点两次确认）连目录一起删；**在跑的一律拒删（409 busy）——先 stop**，因为删的是它正在写的 jsonl/缓存。slug 走白名单正则且必须落在 `monitorBase(market)` 内（`../` 之类直接 `bad_args`）；目录已不在时返回 `removed:false` 幂等。

## 4. magic 的尺寸口径自动判定（2026-11-16，DEF-20261116-03）

| 信号 SQL 列 | `weight_rebalance` | 结果 |
|:--|:--|:--|
| 有 `weight` | `True` | 与旧行为完全一致（weight 口径每根 bar 出目标） |
| 无 `weight`、有 `frac` | `False` | runner 仍输出**全部 bar×symbol 行**（不再额外产 `wgt:rebalance`）；magic 按 frac×leverage 定目标 |
| 两者都没有 | `True` | runner 守卫照旧抛 `BadArgs`（fail-closed，不放宽） |
| 探测本身失败 | `True` | stderr 打印原因，退回旧行为 |

- 判定实现：`magic._signal_cols(strat, bars_pq)` 用 `StrategyContext` 编译信号 SQL 后 `DESCRIBE` 取列（**不执行数据**），`targets_from_bars` 据此传 `weight_rebalance`，并把本次判定放进返回的 `weight_rebalance`。
- 每根 bar 都出决策：fade_4h（4h、42 只×2400 根）⇒ decisions **99,540 行 / 约 0.4s**；`note` 会随开关不同，但 magic 只读 `signal/frac|weight/leverage/stop_px`，目标不受影响。
- 实测记录见 `工作区\仪表台_实盘_universe_20261116\_dev_证据_20261116.md`。

## 5. frac 口径的新鲜度标记（不许静默置 0）

frac 策略若**只在开仓行**给 frac，持仓超过新鲜度闸（`ADATA_MAGIC_MAX_WEIGHT_AGE_S`，缺省 86,400s）后目标会被置 0。现在这条路径**可见**：

- `targets_from_decisions` 的 `expired[*].reason` 以 `frac_stale：` 开头，并带 `sizing="frac_x_lev"`；
- 轮记录 `targets_expired` 增加 `"sizing"` 字段；
- monitor 的 `STALE_TARGET.why` 追加「frac 口径：仅开仓行给 frac 会在持仓超新鲜度闸后被置 0」。

⚠️ 只是**标记**，闸本身没放宽。fade_4h 每行都给 frac ⇒ 不会触发；r5e 开仓腿行给 frac，若持仓行不给则会在这里看见。

## 6. `bars_cache.stats(symbols=)` 白名单（DEF-20261116-04）

- `stats(..., symbols=[...])` 只对**白名单内**标的判覆盖/水位；缓存里旧策略残留的标的（例如 79 只里的 37 只）不再把 `ok` 拖红。
- 返回增加 `symbols_requested / n_symbols_absent / symbols_absent`；**请求的标的不在缓存 ⇒ `ok=False`**（不静默跳过）。
- 不传 `symbols` ⇒ 保持旧语义（对缓存里全部标的判，selfcheck C9 用）。
- `monitor.ensure_cache_ready` 的两处 stats 都传 `spec` 标的；`_seed_made_progress` 的「有进展」判据同步改成 `min_after > min_before`（见 §1 表）。
- ⚠️ **复制 bars 缓存做实验时必须连 `.source.json` 一起复制**：`merge` 在标记缺失/异源时会按换源规则**整份丢弃旧行**（2026-11-16 实测：只复制 `.parquet` ⇒ 下一轮 seed 把 100,800 行清成 54,760 行）。

## 7. 多实例目录布局（2026-11-18）

```
<monitorRoot>/<market>/                      ← 旧单策略根（只读兼容 + 可停，slug = ""）
<monitorRoot>/<market>/<slug>/               ← 新实例根；slug = 策略文件名去 .py，非法字符换 _
    monitor.jsonl        每轮一行 record
    monitor_prev.json    上一轮 record（判「开/平/加/减」的参照，重启不丢）
    monitor_status.json  存活与最近一轮摘要（running/pid/rounds/rounds_base/last_ok/...）
    monitor.lock         单实例锁（pid 死锁自动接管）
    monitor.stdout.log   引擎子进程 stdout/stderr
    archive/             轮转归档（见 §10）
    state/               ADATA_STATE_DIR：magic_work/、ledger.duckdb、funding_cache...
    virtual/             mode=virtual 的虚拟账本（见 §12；signal 模式不创建）
```

- `slug` 只允许 `[A-Za-z0-9_.-]`（其余换 `_`，截 80 字符）；空 slug 视为非法。
- **删除实例 = 删掉 `<slug>/` 整个目录**（`removeMonitor`；含 jsonl/prev/status/archive/state）。先 stop 再删；目录里没有需要长期保留的东西（历史轮次想留就先把 `monitor.jsonl` 拷走）。
- **新建实例不要复用旧根**：旧根里可能留着上一个策略的 `targets`，虽然 `one_round` 已按 `strategy` 名核对（不同就不拿它当「上轮目标」，见 §9），但缓存/账本混在一起仍会让读数难解释。
- 换策略 = 新建一个 slug 实例，确认新实例 `computed=true` 后再停旧的；不要停一个再起一个地「原地换」，否则中间那段没有监测。

## 8. 持仓锚点（`orders.anchor`，2026-11-18）

目标持仓表每行多一个 `anchor`，回答「这仓从哪来、拿了多久、还剩多久」：

| 字段 | 含义 |
|:--|:--|
| `entry_bar` / `entry_px` | 开仓 bar（信号 bar 的**下一根**）与该 bar 的 `open`（引擎口径：次根开盘进场） |
| `signal_bar` | 触发信号的那根 bar |
| `held_bars` / `remaining_bars` | 已持有根数（入场 bar 到最新 bar **跨过**的根数，入场当根 = 0；2026-11-20 修掉 +1 偏差）/ 按 `params.hold_bars` 距到期还剩几根（= `hold_bars − 1 − held_bars`；声明 `exit_semantics=span_union` 的策略见 `expiry_bar` 一行） |
| `expiry_bar` | 时间止损 bar = `signal_bar + hold_bars` 根。🔴 声明 `exit_semantics=span_union` 的策略（如 `crypto_bear_rally_fade_4h_d1_2x`）这里是**真实兜底到期** `cover_end_bar` = 覆盖最新 bar 的存活 span 的最远 `end_rn`（`= max(ev_rn + hold_bars)`，来自策略自己的 `exit_state(bars, params)` 钩子，可能远晚于本式）；不带钩子的口径下 `signal_bar + hold_bars` 只是「若此后不再触发」的首段到期（`first_span_expiry_bar`），**不是持仓上限**；钩子算不出 ⇒ 两者都给 `null`（`exit_state_ok=false`），不回落成硬上限（DEF-20261103-19） |
| `latest_bar` / `latest_close` / `pnl_pct` | 最新已收盘 bar、收盘价、按开仓价算的浮动盈亏（做空取反） |
| `state` | `pending_entry`（信号已出、还没到下一根）/ `held` / `held_truncated`（锚点超出缓存窗口，`held_bars` 是下界） |
| `truncated` | `true` = 事件起点在缓存窗口之外，读数只能当下界用 |

### 8.1 `positions[].exit_state` —— 真实出场点（2026-11-20，DEF-20261103-19）

**为什么加**：`hold_bars` 只是「每段新触发各自最多扛 N 根」，连续触发会让覆盖终点一路后推
⇒ 把它当成持仓上限展示是错的。真实出场点由**策略自己的** `exit_state(bars, params)` 钩子算
（与信号 SQL 共用同一份 span/cover CTE，不是第二套实现；策略不导出该钩子 ⇒ 老口径照旧）。

| 字段 | 含义 |
|:--|:--|
| `trigger_px` | 🔴 **整仓平仓触发价**（最该看的那个数）：做空 = 存活段止盈线 `entry×(1−tp)` 的**最低**那条 —— 收盘 ≤ 它才**所有**段都离场 ⇒ `signal` 翻 0 ⇒ 次根开盘平仓；做多取反（最高那条） |
| `first_breach_px` | 只是「最先被跌破、只平掉**部分**存活段」的提示价，**不是**整仓离场价（别当平仓价用） |
| `alive_spans` | 覆盖最新 bar 的存活段数（还有几段没作废） |
| `cover_end_bar` | **兜底到期** = 存活段最远 `end_rn` = `max(ev_rn + hold_bars)`；不触发止盈时的最后期限，与 `anchor.expiry_bar` 同值 |
| `remaining_bars` | 距兜底到期根数（= `cover_end_rn − last_rn`），页面写「距兜底到期 N 根」 |
| `ok` / `error` | 🔴 **fail-closed**：钩子抛异常 / 返回非表 / 缺列 / 空表 / 该标的没有存活段 / 单段策略却做多（语义反了）⇒ `ok=false` + `error` 写原因；页面显示「真实出场点未计算出：<error>」，**绝不回退成「最长持有 N 根」的假上限**，也不填 0 或默认价。⚠️ `per_leg`（多腿合一）**不算失败**，见下条 |
| `not_applicable` / `reason` | 🔴 2026-11-22（老板拍板「magic 不做单一平仓触发价」）：声明 `exit_semantics="per_leg"` 的策略，本块 `available=false` 但 `not_applicable=true` + `reason="per_leg"`，`why` 明写「多腿合一…没有单一平仓触发价、也没有单一持仓上限或单一到期时间 —— 这是设计，不是算不出来」；`positions[].exit_state` 原样透传这四个字段（**不写 `error`**，避免假故障文案）；`ok` 字段契约不变（仍 `false`，前端先看 `anchor.hold_limit_scope`） |

- 多腿合一策略（`crypto_magic_r3/r5/r5c/r5d/r5e/r5f`）声明的是 `exit_semantics="per_leg"`：每腿各自持有上限
  （`params` 里的 `<leg>_hold_bars`，`0` = 该腿不设上限）、合并仓位**没有**单一持仓上限、单一到期时间与单一平仓触发价
  ⇒ `exit_rules.text` 写「多腿合一：各腿独立止盈/止损/持有上限，无单一平仓触发价 · 单腿持有上限 lb 不设上限 / pn 1 根 / sh 40 根 / ub 4 根」
  （**不再出现「最长持有 N 根」**）；`anchor.remaining_bars`/`expiry_bar` 一律 `null` + `cover_end_note="各腿兜底不可知"`；
  页面锚点格渲染中性三行（`多腿合一 · 无单一平仓触发价` / `各腿上限 …` / `各腿兜底不可知`）+ `data-anchor-exit-state="per_leg"`，
  ③ 说明改写为「③ 各腿各走各的…没有单一到期时间」。**只有真失败**（加载失败/异常/缺列/缺 bars）才用 ⚠️ 文案。
- 出口速度：钩子是**全池一次查询**（对 `state/magic_work/bars_magic.parquet` 执行，与引擎同一份 bars），
  实测 0.14~0.19s / 轮，整轮 `orders_block` 增量 ≈ 0.15s（`per_leg` 更省：不加载策略、不读 bars，直接返回不适用）。


口径与边界：
- 锚点从 `state/magic_work/dec_magic.parquet` 的 `signal` 序列反推（同向连续段的起点），开仓价从 `bars_cache_<interval>.parquet` 的 `open` 取；**不依赖账户**（本机 keyless 也能显示）。
- `interval` 支持 `4h`/`240min` 等别名（内部收敛到 bars 缓存标签）；认不出时整块 `available=false` 并给 `why`，不猜。
- `hold_bars` 缺失或 `0` ⇒ 不给 `remaining_bars/expiry_bar`（策略没有时间止损）；声明 `exit_semantics=span_union` 的策略即使 `hold_bars>0`，`remaining_bars`/`expiry_bar` 也只在 `exit_state` 钩子算出真实存活段时才给（否则 `None` + `exit_state_ok=false` + `exit_state_error`）。
- 锚点是**模拟口径**（按策略规则反推），不是交易所成交价；真实持仓仍以 `live.duckdb` 台账为准（铁律：信号=建议、持仓=事实）。
- 🔴 **浮盈按每轮现价算**（2026-11-19 老板要求「按频率算浮盈」）：`pnl_px`/`pnl_src`/`pnl_ts` 标明用的是
  **公开 ticker 现价**（每轮取一次 `/fapi/v1/ticker/price`，keyless，`live.ok=true`）还是退回 `bar_close`；
  页面显示「浮动 −1.08%（现价 10:35）」或「（bar 收盘）」。取不到现价不阻断本轮，`anchor.live.why` 记原因。
  实测（2026-11-19 10:35）：AKEUSDT 4h 收盘 0.010382 时浮盈 +0.02%，现价 0.010496 ⇒ 实际 −1.08% —— 旧口径最长会冻 4 小时。
  页面用 `bjTime()` 转成北京时间并标「（北京）」。实测 AKEUSDT 锚点 `11-13 16:00 UTC` = `11-14 00:00 北京`，该 bar 开盘价 0.010384；
  老板看到的 0.004564 是 `11-13 16:00 北京`（=08:00 UTC）那根 bar 的开盘价 —— 两根 bar 差 8 小时。
- 🔴 **锚点准不准，先看窗口够不够**（2026-11-19 教训）：窗口若只给 `min_bars` 根，`rn >= min_bars` 的 span 会随窗口滑动被截断，
  锚点会把「持有 32 根」误报成「持有 1 根」（实测 AKEUSDT）。修法见 §2 的 `warmup_with_hold`；判据 = `test_monitor_anchor.py::T12`。

## 9. 漏轮检测（`gap`）与「上轮参照」

- 每轮 record 带 `gap`：`prev_bar` / `cur_bar` / `missed_bars = (cur-prev)/bar_ms - 1`；`missed_bars>0` ⇒ 两次轮之间跨过了 bar（监测停机/电脑睡眠/引擎超时）。
- 若 `missed_bars>0`，`gap.missed_entries` 列出这段时间内 `signal` 从 0/反向变成 ±1 的标的（即**没被监测捕获的开仓信号**）——只报告，不补单、不改目标；要不要人工补看由老板决定。
- `prev.strategy` 与当前策略不同 ⇒ `gap.prev_reset=true`，且 `one_round` **不拿旧策略的 targets 当参照**（否则切策略瞬间会凭空生成一批平仓单）。
- 上轮参照优先读 `monitor_prev.json`（每轮原子覆盖），文件不存在才回退读 `monitor.jsonl` 最后一行；这样即使日志轮转/被清空，重启后仍能正确判开平。
- ⚠️ 已知限制（**未修**）：窗口 = `min_bars`（fade_4h 为 2,400 根）+ 缓存整段，策略只看最新 bar 的 signal ⇒ 停机超过约 2 根 bar 的开仓事件不会自动回补；`gap` 只负责让这件事**可见**。要回补需另做「按 bar 重放」专项。

## 10. 健康度与日志轮转（2026-11-18）

- `engine.js::monitorHealth` 给每个实例算 `health`：`level = idle | bad | warn | ok`、`stale`、`ageSec`、`consecutiveFailures`、`missedBars`、`summary`。
  - `idle` = 进程不在跑（**不再显示「正常」**；旧版把已停实例报 ok 是缺陷）；
  - `bad` = 进程在但超过 `interval*2+120s` 没有新轮（或从未有轮）；
  - `warn` = 有连续失败或上一轮漏 bar；`ok` = 其余。
- `monitor.jsonl` 超过 `JSONL_MAX_BYTES`（64 MiB）自动轮转到 `archive/monitor-YYYYmmdd_HHMMSS.jsonl`，只留最近 `JSONL_KEEP`（3）份；轮转不重置轮数。
- `monitor_status.json` 的 `rounds` 从上次的 `rounds`（不小于 `rounds_base`）续，重启/继续都不清零（2026-11-19 修：此前写成 `rounds=_base`，重启一次 1329 会掉回 1305）；`last_ok/last_computed/last_round_ts/last_bar/last_code/consecutive_failures/last_gap_*` 供仪表台直接读。
- **宿主重启接回**：`autoResumeMonitors()` 只在插件启动时跑一次；接回失败（策略文件被删/端口冲突）会打 `warn` 日志，不阻塞控制台。判断依据只看 `status.running===true && pid 已死`，**不猜**；要人工确认时看实例表「状态/健康」两列。
- 仪表台实例总览的「轮数」取 `status.rounds`；`monitor.jsonl` 只保留最近一段（尾部读，见 engine.js `readTail`），所以「落盘 X 轮」与「文件字节数」不再随历史无限增长。

## 11. 回归（改动必跑）

- `%PY% apps\live_crypto\tests\test_monitor_anchor.py`：12 例（开仓 bar/价、做空盈亏符号、pending_entry、truncated、`240min` 别名、零目标、漏 bar/漏开仓、切策略 prev_reset、日志轮转、行数统计、orders_block 带 anchor、窗口持仓余量）。
- `%PY% apps\live_crypto\tests\test_virtual_account.py`：**65 例**（虚拟账户：下一根 open 成交 / 10bp 双边 / 权重变化才下单 / 拿不到 open 挂起不用 close / 倒序拒绝 / 删根重建 / signal 历史不参与建账 / `computed=false` 不推进 / 同根换策略 `STRATEGY_MISMATCH` / 读数与换手费用拖累）。
- `%PY% apps\live_crypto\tests\test_monitor_params.py`：**25 例**（参数注入：last_run 三态 / `ADATA_ROOT` 双根 / bad_args 分类 / 显式注入进命令行 / 兜底重跑 / `params_missing` fail-closed / 别的 bad_args 不许改写 / `--params` 非 JSON 对象拒绝）。
- `%PY% apps\live_crypto\tests\run_all.py`：实盘侧全量（2026-12-03 实测 **70 个文件全绿，103.1s**）。
- 改了 `engine.js` / `ui/client.js` 后：`node --check` 两个文件；插件停用→启用即热更新（`index.js` 用 `?v=<ts>` 重新 import），**不用重启 DSH**。
- 页面回归：`node apps\dsh_adata_console\tools\verify-monitor-ui.mjs --json`（15 判据 A1~A12；A10 = 已停止实例有「删除」入口而在跑实例没有，A11 = 删除第一下只上膛、Host runs 数不变，A12 = 已停止实例有「继续」入口而在跑实例没有）。**零副作用**：只点导航/改下拉，不点启动/停止/重启/继续/跑一轮。

## 12. 两种运行方式：`mode=signal` / `mode=virtual`（2026-12-03）

老板 2026-12-03：「**一个策略一个卡片，有两种运行方式**，一种是和实盘部署的类似，只是不接入模拟账户，自己虚拟账户运行；一种就是信号扫描。」

| | `mode=signal`（缺省） | `mode=virtual` |
|:--|:--|:--|
| 干什么 | 只算目标权重/信号，不持仓、不记账 | 按 `targets` 模拟成交，维护虚拟持仓/现金/权益 |
| 落什么 | `monitor.jsonl` / `monitor_prev.json` / `monitor_status.json` | 上面这些 + `<root>/virtual/` 账本 |
| 状态 | 无状态（只留轮记录） | 有状态（**可删可重建**） |
| 用途 | 这策略此刻想干什么 | 这策略真跑下去会怎样 |

```powershell
python -m live_crypto.monitor --strategy <名> --engine magic --mode virtual --root <隔离根>
python -m live_crypto.monitor --strategy <名> --mode signal      # 缺省，行为与改造前一致
```

### 12.1 成交口径（与回测对齐；改这里 = 改判据，先问老板）

| 项 | 口径 | 为什么 |
|:--|:--|:--|
| 成交价 | **下一根 bar 的开盘价**（`fill_mode=next_open`） | 与回测同口径；决策只看已收盘 bar，不许拿当根 close 当成交价 |
| 成本 | **手续费 10bp / 边**（买、卖各按名义额收） | 回测实际是 taker 5bp + 滑点 5bp（成交价 = open×(1±0.05%)，实测 NEAR +0.0527%）⇒ 每边也是 10bp；这里用 10bp 手续费等效，不另加滑点 |
| 计价 | 持仓按最后一根**已收盘** bar 的 `close` 标记 | 与回测逐 bar 收盘计价一致 |
| 数量 | 小数、不按交易所 `stepSize` 量化 | 简化。⚠️ **回测实际会按 `stepSize` 量化**（NEAR 实测 488 vs 小数 488.65）⇒ 已知偏差；5 年累计实测 **−0.35%**（见 §12.6） |
| 杠杆 | **不放大名义**：目标名义 = 权重 × 权益 | 项目口径里杠杆只管保证金（见 `.agents\docs\交易口径统一.md`） |

⚠️ 下一根 bar 的 `open` 要等它**收盘**才拿得到（交易所 K 线只回已收盘 bar）⇒ 账本里的成交**时点** = 那根 bar 的 `open_ms`，**记账时刻** = 它收盘后的第一轮。拿不到就**挂起**（`pending`），超过 `MAX_WAIT_BARS=20` 根仍未成交 ⇒ 作废并记 `expired_no_next_bar`，**绝不用 close 冒充 open**。

### 12.2 只有「权重变化」才下单（边沿语义）

虚拟账户比的是 **本轮 `targets` vs 上一轮决策权重**，不是 vs 持仓市值。理由：

- magic / lsr 都是**边沿型**策略（信号变了才动作），回测也只在信号变化时换仓；
- 若每根 bar 按价格漂移再平衡，10bp/边会被磨死（5m 策略一天 288 根）。

持仓后的价格漂移**不**触发再平衡；`weight=0` 才是平仓。持仓里有、本轮 `targets` 没提到的标的 ⇒ **持有不动**（与引擎 `absent="skip"` 同语义，绝不擅自平仓）。

### 12.3 账本布局（全部在隔离根内）

```
<root>/virtual/
    account.json     现金 / 持仓 / 累计费用 / 已实现盈亏 / 待成交意图 / 上一轮决策权重 / 口径自述
    equity.jsonl     权益曲线：每根新 bar 一行（bar / equity / cash / gross / net / positions_n / ret_pct）
    fills.jsonl      每笔模拟成交（决策 bar、成交 bar、价、量、名义、费用、方向、原因、滞后根数）
    readout.json     给前端的快照（与 CLI 输出同源）
```

- **删掉 = 从零重建**：`python -m live_crypto.virtual_account --root <根> --reset --yes`（只删 `<root>/virtual`，不丢任何生产数据）。
- **两种模式不串数据**：`mode=signal` 的历史轮次**不**参与建账；同一个根先 signal 后改 virtual，账本从初始现金空仓开始。

### 12.4 读数接口（给 Host 半 / 卡片）

```powershell
python -m live_crypto.virtual_account --root <根> --json     # envelope {schema, ok, data}
```

`data` 关键字段：`exists` / `spec` + `basis`（**口径自述**，卡片要原样展示）/ `account`（cash / equity / realized_pnl / unrealized_pnl / fees_paid / turnover_usdt / n_fills / n_rounds）/ `positions[]`（qty / avg_entry / mark_px / notional / upnl / weight_pct / opened_bar）/ `pending[]` / `metrics`（total_return_pct / max_drawdown_pct / turnover_x / fee_drag_pct）/ `equity_curve[]`（默认最多 600 点，等距下采样）/ `fills_tail[]`（最近 20 笔）。

- `monitor_status.json` 增加 `mode` 与 `virtual{ok,equity,ret_pct,positions_n,cash,fills,pending,code}`；
- 每轮 record 增加 `mode`；virtual 轮再带 `virtual{...}`（成功：`equity/cash/fills/pending/created/at_target/held_absent`；失败：`ok=false + code + why`）；
- **试跑（`--once`）默认只预览虚拟账户**（不落盘），`--virtual-commit` 才推进 —— 与「试跑不写监测历史」同一条纪律；
- `monitor/start` 若要支持模式，Host 半需把 `mode` 透传成 `--mode`（`apps\dsh_adata_console` 不归实盘车道，本模块只保证 **CLI + 账本契约**）。

### 12.5 已知边界（别当成交易所仿真）

- 只读本实例 `state/magic_work/bars_cache*.parquet`；**不**读 lake、**不**读账户、**不**下单（`EXEC` 恒 off）。
- **不含**资金费 / 借币利息 / 强平模拟 —— 它回答"按策略目标跑下去权益怎么走"，不是撮合级仿真。
- 5m 缓存文件名固定 `bars_cache.parquet`，其它周期 `bars_cache_<iv>.parquet`（`bars_cache.cache_path` 既有约定）。

### 12.6 与回测的实测对照（2026-12-03，判据②）

同一份回测 run（`报告\回测\crypto_lsr_acd_4h_ex1_lev\20261203_143533_20220101-20261118_full`，
lsr4h 10 币、4h、`fill_mode=next_open`、capital 100k、2912 条决策），用**同一批 4h 库 K 线**逐步喂虚拟账户：

| | 回测 | 虚拟账户（重放） | 差异 |
|:--|--:|--:|--:|
| 末期权益 | 1,937,537.18 | 1,930,708.62 | **−6,828.56（−0.35%）** |
| 累计收益 | +1837.54% | +1830.71% | −6.83pp |
| 换手 | 2042.9x | 2024.6x | −0.9% |
| 费用 | 102,144（taker 5bp） | 202,463（10bp/边） | 见下 |

- **成本口径其实一致**：回测成交价 = 原始 open ×（1±0.05%），实测 NEAR +0.0527% / ETH −0.05%
  ⇒ taker 5bp + 滑点 5bp = **每边 10bp**，与虚拟账户的 10bp 手续费同量级。
- **−0.35% 的来源（未逐项拆开）**：① 回测计入**资金费**（`crypto_funding_mode=real`），虚拟账户不计；
  ② 回测按 **stepSize 量化**数量，虚拟账户用小数；③ 虚拟账户权益只在决策点标记（回测逐 bar），
  资金费的中间结算点因此不同。方向一致、量级一致 ⇒ 判据②成立。
- **踩过的坑（第一版重放 −85%）**：`decisions_final` 里 `action` 是**方向**（buy=做多方向 / sell=做空方向），
  `note=sig:close` 才是平仓 —— 第一版把 `frac×leverage` 一律当正权重，空腿被算成多腿、
  成交数只有 995（决策行 2912）。修正成带符号权重后 2884 笔成交、差异 −0.35%。
  任何读 `decisions*.parquet` 做重放的脚本都必须按这个语义取符号。
- 重放脚本（工作区过程件，可整体清理）：`工作区\监测虚拟账户_20261203\_parity_replay.py`。

## 13. 参数注入（`--params`，2026-12-04）

老板截图：新建实例 `crypto_lsr_acd_4h_ex1_trim` 连续 2 轮
`未计算（bad_args）· signals(ctx) 执行失败: params.signal_path 未提供`。
根因：该策略把 `params` 当**硬性必填**（`signal_path` 缺省为空，L41-43），而 monitor 之前**没有注入入口**
（只有 `_load_params()` 读策略自带 CONFIG）⇒ 监测实例永远拿不到 `signal_path`。

### 13.1 用法

```powershell
python -m live_crypto.monitor --strategy <名> --params '{"signal_path":"E:/.../signal.parquet","weight":0.15}' ...
```

- 逐键覆盖策略 `CONFIG.params`（透传 magic 的 `--params` → `strategy.loader.apply_params_override`），
  **未传的键保持策略自带值**；
- `--params` 必须是 JSON **对象**；非法 JSON / 数组当场拒绝（不静默）。

### 13.2 不传参数时：最近一次回测兜底（可追溯）

- 引擎回 `bad_args` 且错误**像缺参数**（含 `param` / `signal_path`）⇒ 读
  `<数据根>\报告\回测\<策略名>\*\run.json` 里**最近一次**的 `params`，重跑一次；
- 轮记录写：`params_source="last_run"`、`params_run_dir=<哪次 run>`、
  `params_retry={first_code, first_reason, params_run_dir}`；
- **数据根 = `ADATA_ROOT`**（worktree 双根：跑工作树代码、读主仓 `报告\回测`），没设才退回仓根。

### 13.3 取不到 ⇒ fail-closed `params_missing`

- 不传参数 + 没有历史 run + 引擎仍缺参数 ⇒ `code="params_missing"`、`computed=false`，
  `params_missing={why, searched}` 写明**查过哪里**；
- **绝不自己发明路径**，也不静默跑出空目标；`--no-params-fallback` 可显式关掉兜底（排查/测试用）。

### 13.4 记录与状态字段

`monitor.jsonl` 每轮 + `monitor_status.json` 都有：
`params_source`（`null`=策略自带 / `"cli"` / `"last_run"`）、`params_applied`（注入的 dict）、
`params_run_dir`、`params_retry`、`params_missing`。

### 13.5 已知边界（2026-12-04 实测，别误判成"注入没生效"）

- `crypto_lsr_acd_4h_ex1_trim` 注入后 **rc=0 / computed=true / params_source 正确**，但**目标仍为 0**：
  它的信号表 `signal_4h_fix.parquet` 只到 **2026-11-18**，最后一条边沿是 **11-17 平仓**（策略空仓）；
- 且 magic 的新鲜度闸 `DEFAULT_MAX_WEIGHT_AGE_S=86400`（1 天）⇒ **只出边沿、不逐 bar 重发状态**的
  信号表在实盘监测里超过 1 天就过期。要让这类策略真出目标，必须像 lsr4h 那样**每轮重算信号表**
  （`refresh_signal.py` 模式）—— 属策略/数据管线，**不在 monitor 里造边沿**。
