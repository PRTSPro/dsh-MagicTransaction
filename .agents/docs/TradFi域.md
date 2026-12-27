# TradFi 域（币安 TradFi 永续：美股 / 港股 / 商品 / 外汇）

> 2026-12-05 新增（`DEF-20261205-01`，阶段 A）｜独立域 `tradfi`｜在役第 10 个 lake
> **阶段 A 只攒历史，不接回测引擎**：不建 4h/1h、不加 `--market tradfi`、不动 strategy 侧任何东西。

## 1. 为什么独立成域，不塞 crypto

币安 `fapi/v1/exchangeInfo` 里 `contractType='TRADIFI_PERPETUAL'` 与加密 `PERPETUAL` 是**两类**标的。
塞进 `crypto` 的后果不是"多几张表"，而是**判据基数被污染**：

- `加密质检.py` 的 **C16** 以 `crypto.symbol_meta` 里 `status='TRADING'` 的 symbol 集合为参考基数
  ⇒ 251 只股票/商品会被当成"应该覆盖的加密标的"，成批假红；C4b（funding 点级）/ C20（baseline 占比）
  同样按库内 symbol 集合算。
- 资产语义不同：`underlyingType` = EQUITY / HK_EQUITY / KR_EQUITY / TW_EQUITY / CN_EQUITY /
  COMMODITY / FX / PREMARKET；加密横截面没有这些维度。
- `PREMARKET`（挂牌未开盘）在 crypto 的 `status` 口径里没有对应档。

⇒ 新原始层域 + 新事实层 + 新 lake；**crypto 侧一个字节不改**（排除逻辑 `加密日更.py::NON_CRYPTO_CONTRACT_TYPES`
本来就是对的，它缺的是另一条承接腿）。

## 2. 三层落点与表

| 层 | 落点 | 内容 |
|:--|:--|:--|
| 原始层 | `D:\A-data\raw\tradfi\<UTC日>\exchangeInfo.gz` | 每日 exchangeInfo 全量快照（源原样字节） |
| 原始层 | `D:\A-data\raw\tradfi\<请求起点UTC日>\<SYM>.klines.1d.gz` | 逐标的日线响应（请求起点日归档） |
| 事实层 | `D:\A-data\fact\tradfi\symbol_meta\<YYYY-MM>\<UTC日>.parquet` | 当日 252 行全量快照 |
| 事实层 | `D:\A-data\fact\tradfi\kline_1d\<YYYY-MM>\<UTC日>.parquet` | 逐数据日，一行 = 一标的 |
| 业务层 | `E:\A-data\ducklake_tradfi\` | `tradfi_symbol_meta` / `tradfi_kline_1d` / `tradfi_import_log` |

口径：**UTC naive**（与 crypto 同口径；`date` = UTC 日）。阶段 A 只有 1d。

### `tradfi_symbol_meta`（当前快照，全替换）
`symbol / base_asset / quote_asset / contract_type / underlying_type / status / onboard_date /
listed_ts / margin_asset / src / fetched_at / snapshot_date`

- 收 **全部** `TRADIFI_PERPETUAL`（含 `SETTLING`），不按 status 过滤 —— 非 TRADING 行也必须可见。
- 判据 ① 按 `status='TRADING'` 子集比（不写死 251）；同时全量集合双向差集 = 0（更严）。

### `tradfi_kline_1d`
`symbol / date / open / high / low / close / volume / quote_volume / trades / src /
session_marker / fetched_at`

### `tradfi_import_log`（证据账本）
`run_id / dataset / day_from / day_to / rows / status / note / logged_at`
（账本不可重建 ⇒ 业务层重建判据里显式豁免；阶段 A 的 `rebuild_tradfi` 尚未实现，见 §7。）

## 3. `session_marker`：零成交不是"没数据"

币安 TradFi 永续是 **24/7 连续报价**（实测周末也有成交额，只有工作日的 8%~30%）。因此：

| 值 | 含义 | 判据 |
|:--|:--|:--|
| `normal` | `quote_volume > 0` 且 `volume > 0` | 有成交 |
| `no_trade_flat` | 零成交 + OHLC 全相等（有报价、价格未动） | 典型 = 挂牌未开盘 / 结算中（实测 `ANTHROPICUSDT`） |
| `no_trade_moved` | 零成交 + `high != low`（有做市报价波动） | 交易所休市 / 停牌时段 |
| `inconsistent` | 量价矛盾（qv>0 而 vol=0 或反之） | **硬失败** |
| **无数据** | **整行缺失** | 质检按缺口报出（`no_data`），**不写合成行**（那是造数据） |

实测（2026-12-06）：36,521 行里 normal 36,502 / `no_trade_flat` 19（全是 `ANTHROPICUSDT`
2026-11-19~12-06 的平盘零量行）/ `no_trade_moved` 0。

## 4. 质检 `质检\TradFi质检.py`（硬失败，不是 WARN）

| 项 | 判据 | 2026-12-06 实测 |
|:--|:--|:--|
| T1 | 库内 `tradfi_symbol_meta` vs **当日**原始层 exchangeInfo：全量 252 双向差集 0；TRADING 251 双向差集 0；**快照日按交易日历对齐**（交易日 ⇒ 必须 == today；非交易日 ⇒ 落 [最近交易日, today]；更旧/超前都红） | 252/252、251/251，差集 0 |
| T2 | 每 symbol `min(date)` = 原始层字节里的首根日线（**逐只对，不抽样**；14 只单列） | 252/252 一致 |
| T3 | TRADING 标的自源侧首根到**全局末日**的每个周六/日都有行且 `quote_volume>0`；内部缺口 = `no_data` 报出 | 10,506 个周末行 0 坏、0 缺口 |
| T4 | 逐行重算 `session_marker`，必须与 OHLCV 一致；零成交行写 `normal` 即红 | 19 条零成交全部 `no_trade_flat` |
| T5 | `crypto.symbol_meta.contract_type` 集合仍只有 `{PERPETUAL}`；**在役加密行**与 TradFi 标的名交集 = 0 | 689 行 / 交集 0 |
| T6 | 三表存在；`session_marker`/`src` 无 NULL（快照日口径见 T1） | 全部通过 |

**T1 快照日口径（2026-12-27 修，**误红修、不是放宽**）**：旧判据写死「快照日 == 今天」⇒ 非交易日必误红
（实测 2026-12-27 02:41 全量门禁：快照 `2026-12-25`（周五）vs `utc_today()` `2026-12-26`（周六）⇒ 红）。
现在 `expected_meta_day(today, 交易日历开市日)` 取 **≤ today 的最后一个交易日**：
· today 是交易日 ⇒ 快照必须 == today（**交易日仍严判**，旧快照冒充当日照样红）；
· today 非交易日 ⇒ 快照须落在 `[最近交易日, today]`（6e 的 cron 周一至周五、节假日也跑 ⇒
  当日快照同样新鲜）；更旧/超前 ⇒ 红；
· 交易日历不可用 ⇒ **fail-closed 判红**（不许静默放行）。
自检 21 例含 7 条 T1 新用例（周六/周日+周五快照 ⇒ 绿；交易日+前一日 ⇒ 红；更旧 ⇒ 红；日历不可用 ⇒ 红）。

**T5 的口径细节（2026-12-06 实测）**：crypto 的 `symbol_meta` 是**全历史**表，保留
`DELISTED_ARCHIVED` 行；币安会把退市加密币 ticker 复用给 TradFi（实测 `ANTUSDT` / `NUUSDT`：
crypto 侧 `DELISTED_ARCHIVED`，源侧 `TRADIFI_PERPETUAL/EQUITY/TRADING`）。同名归档行不是污染，
单独计入 `archived_reuse`（可见、不判红）；判红的是**在役行**交集。

### 能变红（2026-12-06 实测，均在临时副本上做，不碰生产）
- **ⓑ 零成交 marker 强制写 `normal`**：19 行改坏 ⇒ T4 报 19 条
  `marker='normal' 期望 'no_trade_flat'`，rc=1。
- **ⓐ 抽掉当日 `tradfi_symbol_meta` 一只（模拟新增标的没进库）**：删 `XAUUSDT` ⇒
  T1 报 `库内缺 1 只：['XAUUSDT']` + `TRADING 子集差集非空`，rc=1。

`--self-test` 21 例（纯函数，不联网/不写盘），含上两条的同口径负例 + 7 条 T1 快照日日历对齐用例。

## 5. 落地 `落地\TradFi日更.py`

```powershell
%PY% scripts\v2\落地\TradFi日更.py --plan          # 只读计划（不写盘）
%PY% scripts\v2\落地\TradFi日更.py                 # 日更：元数据 + 最近 7 天日线
%PY% scripts\v2\落地\TradFi日更.py --backfill      # 全历史回补（逐标的从 onboardDate 的 UTC 日零点）
%PY% scripts\v2\落地\TradFi日更.py --from-fact     # 不联网：从事实层重载业务层
%PY% scripts\v2\落地\TradFi日更.py --status        # 只读状态
%PY% scripts\v2\落地\TradFi日更.py --self-test     # 纯函数自检
```

- **`onboardDate` 含时分**：直接把 ms 当 `startTime` 会漏掉上市当天（实测第一次基线 252/252 全部晚一天）；
  必须先 floor 到 UTC 日零点。`day_floor_ms()` 是唯一实现，`--self-test` 钉住。
- 写后读回：事实层 `COPY` 后回读行数；业务层 `DELETE+INSERT` 后回读区间行数，不一致即抛错。
- 回补用 `limit=500`（TradFi 全史最多 ~360 根日线；分页仍兜底），避免 `limit=1500` 的 weight=10 慢跑。
- `--backfill` 之后**要再跑一次默认命令**：历史响应归档在 onboard 日，当日最近窗口的原始层覆盖
  需另一份"请求起点日"的响应（`原始层规则.tradfi.kline` 的 `lake_since=2026-12-05` +
  `cover_back_days=60`）。

## 6. 注册点（新增第 10 个 lake 必须一次改齐）

| # | 文件 | 改了什么 |
|:--|:--|:--|
| 1 | `scripts\v2\路径.py` | `LAKE_KEYS` 加 `tradfi`；自检 9→10 |
| 2 | `scripts\v2\lakedb.py` | `LAKES` 加 `tradfi`（目录 `ducklake_tradfi`，无 legacy） |
| 3 | `scripts\v2\原始层.py` | `DOMAINS` 加 `tradfi` |
| 4 | `scripts\v2\原始层规则.py` | `tradfi.kline` + `tradfi.symbol_meta` 两条 + `INIT_HINT` |
| 5 | `scripts\md_tools\src\main.rs` | `LAKES` 加 `LakeSpec` + 同构测试 `want` 数组 |
| 6 | `scripts\md_tools\src\backup.rs` | `LAKE_DIRS` + `EXCLUDE_PREFIXES` 加 `ducklake_tradfi`（**业务层不进任何档**） |
| 7 | `scripts\v2\质检\契约兼容性.py` | `FROZEN_LAKE_KEYS` 加 `tradfi`（只加不减） |
| 8 | `scripts\v2\质检\业务层重建.py` | `DOMAIN_VERDICTS` 加 `tradfi`（当前"明确不做（未实现）"） |
| 9 | `scripts\v2\质检\lake元数据体检.py` | 在役 lake 列表加 `tradfi` |
| 10 | `scripts\v2\质检\跨域写登记.py` | `DOMAIN_OF_MODULE["TradFi质检"]="tradfi"` + `LAKE_DOMAIN["tradfi"]` |
| 11 | `scripts\v2\CLI注册表.py` | `land/TradFi日更` + `qc/TradFi质检` |

⚠️ `backup.rs` 是 Rust 族：改完走 `build.py`，**build 期间谁都不许 build**（共享 `CARGO_TARGET_DIR`）。
⚠️ `EXCLUDE_PREFIXES` 变更有 B13 指纹棘轮：合入 main 后需
`%PY% scripts\v2\质检\备份体检.py --seal-exclude --why "新增第 10 个 lake ducklake_tradfi"` 重封。

## 7. 已知边界 / 未验证（阶段 A 不做，不装懂）

1. **资金费口径未查证**：TradFi 永续是否有资金费、间隔是否 8h、基准是否含股息调整 —— 未查证（单里已列）。
2. **币安版价格 ≠ 真实现货**：股票现货休市时段由做市商报价，可能与真实市场脱锚；我们没有美股现货源。
3. **4h/1h 与回测引擎未建**：阶段 A 明确不做；等样本满 1 年再按 fut 域模式建。
4. **`rebuild_tradfi` 未实现**：事实层 parquet 可逐值重建，但业务层重建判据还没接；
   `业务层重建.py` 里登记为"明确不做（未实现）"（不是通过）。
5. **历史短**：最早 `XAUUSDT` 2025-12-11，全池中位数上线约 2026-06；按 IS 2 年 + OOS 1 年，
   2028 年前做不了严格回测。
6. **没有挂进 `日更机械.py`**：挂链 patch 由 Leader 转 Cleaner A；当前只能手动/外部调度。
7. **`TradFi日更.py` 未进 `跨域写登记.DOMAIN_OF_MODULE`**：它复用 `_cryptosrc` 的 HTTP 骨架，
   一旦把脚本归到 `tradfi` 域，D1 会判"tradfi→crypto 跨域 import"。阶段 B 把取数骨架抽到共享层后再登记；
   D1/D2 当前跳过它，写入目标只有本域 `tradfi`，**无跨域写**。

## 8. 实测读数（2026-12-06）

- 源侧：`TRADIFI_PERPETUAL` **252** / 其中 `TRADING` **251** / `SETTLING` 1（`ANTHROPICUSDT`）。
- 分布：EQUITY 209 / HK_EQUITY 17 / KR_EQUITY 8 / COMMODITY 8 / PREMARKET 4 / TW_EQUITY 3 /
  CN_EQUITY 2 / FX 1。
- 库内：`tradfi_symbol_meta` **252** 行；`tradfi_kline_1d` **36,521** 行（2025-12-11 ~ 2026-12-06）。
- 全历史回补：252 只 / 36,269 行 / 0 错误（`weight=505`）；日更：252 只 / 1,755 行 / 0 错误。
- 首根 14 只抽样全部与缺陷单 §5.1 一致：XAU 2025-12-11 / NVDA 2026-03-26 / XAG 2026-01-07 /
  QQQ 2026-04-06 / CL 2026-04-01 / SPY 2026-04-06 / TSLA 2026-01-28 / AAPL 2026-04-06 /
  NATGAS 2026-04-01 / MSFT 2026-04-20 / COPPER 2026-03-06 / OPENAI 2026-05-26 /
  TENCENT 2026-07-22 / ANTHROPIC 2026-06-02。

## 9. 2026-12-08 新标的与 `-1122` 事件（2026-12-10 记）

- 源侧 2026-12-08 新增/转 `TRADING` 四只：`ANDDUSDT` / `ANUUUSDT` / `DAMDUSDT` / `NVDUSDT`，
  `onboard_date=2026-12-08`，当前 `status=TRADING`（`tradfi_symbol_meta`，snapshot 2026-12-09）。
- 2026-12-08 17:00 ingest ⑥e 曾因 `ANDDUSDT` / `ANUUUSDT` 返回
  `HTTP 400 {"code":-1122,"msg":"Invalid symbol status."}` 整步 rc=1（`DEF-20261209-01`：
  `if errs: return 1` 把任意单只错误判死 ⇒ 整域停更一天）。
- 2026-12-09 17:00 起源侧已恢复：四只均落 12-08/12-09 两日日线；`TradFi质检` 2026-12-10 02:50 复跑
  T1/T3 `errors=[]`、T2 首根 256 只全过 ⇒ **数据侧自愈**。
- ⚠️ **代码加固仍未做**：单只 `-1122` 与网络超时仍不可区分、仍会整步 rc=1（`DEF-20261209-01` 继续 open）；
  源侧再出现同类标的会复现「整域停更」。
- 读数（2026-12-10 02:50）：`tradfi_symbol_meta` 256 行（TRADING 255）；四只 `tradfi_kline_1d`
  各 2 行（2026-12-08~09）。
