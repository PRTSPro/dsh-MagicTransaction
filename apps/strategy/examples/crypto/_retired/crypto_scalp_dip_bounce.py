# -*- coding: utf-8 -*-
r"""加密 5m **急跌反弹剥头皮**（crypto_scalp_dip_bounce，2026-10-07）。

## 一句话
在流动性最好的 USDT 永续上，**单根 5m 急跌 ≥2%**（爆仓/插针型 bar）后**次根开盘市价买入**，
**固定持有 1 小时（12 根）**后开盘卖出；只做多、1x、单仓 10%、最多同时 6 个标的。

## 为什么是它（证据，全部本机实测，脚本与报告见
`工作区\加密剥头皮_20261007\`）
研究把**能想到的短周期信号族全测了一遍**，结论是"分钟级剥头皮只在**入场延迟极小**时才有净 edge"：

| 口径（成本 = 开 taker5bp+滑点5bp / 平 maker2bp = **12bp 往返**） | 结果 |
|:--|:--|
| 5m × 13 只 × 2.75 年：`5m 跌 2% → 持 30 分钟`（= 本轮默认形态的短持版） | 全样本 **+32.0bp**（t_day 3.92）/ 前半 +52.2 / 后半 **+12.9**，77% 标的为正 |
| 5m × 13 只 × 2.75 年：`5m 跌 2.5% → 持 1 小时` | 全样本 **+74.2bp**（t_day **4.49**）/ 前半 +75.8 / 后半 **+72.6**，**92% 标的为正** |
| 1m × 21 只 × 3 个月：同形态（1m 粒度，入场更及时） | `15 分钟跌 2% → 持 30 分钟`：全样本 +18.5bp（前半 +14.5 / 后半 +22.6），82% 标的为正 |
| 1h × 150 只 × 2 年：同形态（**入场晚 ≥1 小时**） | 训练段 +20~+100bp 的参数在**样本外一律转负** ⇒ 反弹在 1h 内衰减殆尽 |
| 5m/1h 动量突破、资金费因子、横截面多空、波动归一化超跌、**空头侧全族** | **训练与样本外均为负**（各上万笔；空头 1101 组里 0 组两段同号为正） |

> 🔴 **勘误（2026-10-07 晚，由空头研究子代理发现并已修）**：本文件早期引用的研究数字来自
> `_research2~12.py`，其取价下标有一处偏移（`on/of` 已是 `shift` 后的序列，循环里却又用 `i+1` 取），
> 实际是 **`entry=open[i+2]`、`exit=open[i+2+2N]`** —— **入场晚一根、持有期被放大一倍**。
> 上表已换成**修正后**的数字（修正后 w=1 档反而更好：入场早一根 = 吃到更多反弹）。
> **本策略本身的绩效不受影响**：引擎口径经两道独立自证 ——
> ① 837 笔成交的「决策→成交」间隔**全部恰好 5 分钟**、「入场→出场」**全部恰好 60 分钟**（hold=12）；
> ② 引擎矩阵（hold=3/6/12/24 与 1x/2x/3x）全部由引擎直出。见 `_verify_engine_timing.py` / `_matrix_hold.csv`。

⇒ **edge 的来源是"入场延迟"而不是"信号更聪明"**：同样的超跌，5 分钟内入场能吃到反弹，
1 小时后入场就只剩成本。这也是本策略坚持 5m（可换 1m）而不用 1h 的原因。

## 关键参数与实测（`_research11.out.txt` / `_research12`）
| w_bars | drop_thr | hold_bars | confirm | 笔数 | 全样本净 | 前半 | 后半 | 日聚类 t | 正标的 |
|--:|--:|--:|:--|--:|--:|--:|--:|--:|--:|
| 1 | 2.0% | 6 | none | 1005 | +34.1 | +29.4 | +38.5 | 3.65 | 92% |
| **1** | **2.0%** | **12** | none | ~900 | **+53** | +44 | +61 | — | — |
| 1 | 2.5% | 12 | none | 493 | +84.4 | +78.0 | +90.9 | 3.96 | 100% |
| 3 | 2.0% | 6 | none | 3212 | +17.8 | +19.9 | +15.7 | 4.25 | 85% |
| 3 | 2.0% | 6 | yang | 773 | +26.9 | +20.9 | +32.8 | 3.25 | 69% |

**参数是平原不是刀锋**（w=1~5、thr=1.5~3%、hold=3~48 在两段都为正）；成本加到 **25bp** 仍为正。
默认取 `w=1 / 2% / hold=12`（1 小时）：单笔 edge 高于 hold=6，且**三段（全样本/前段/样本外）全为正**。

## 引擎实测（`_run_bt.py`；成本 = 引擎缺省 17bp 往返，真实资金费，1x，单仓 10%，最多 6 仓）
| 区间 | 总收益 | 夏普 | 最大回撤 | 笔数 | 胜率 |
|:--|--:|--:|--:|--:|--:|
| 2024-01-01 ~ 2026-10-04（13 只，1007 天） | **+38.3%** | **1.42** | 7.0% | 1,674 | 61.4% |
| 2025-10-01 ~ 2026-10-04（13 只，样本外） | **+22.3%** | **1.71** | 7.0% | 814 | 64.4% |
| 2024-01-01 ~ 2025-09-30（6 只） | **+13.0%** | 1.07 | 7.0% | 860 | 58.6% |
| 同池等权 buy&hold（基准，同窗） | **−5.3%** | — | — | — | — |

逐笔对账（修正口径，`_recon.py`）：引擎已成交 837 笔 gross **+50.4bp**，扣 17bp ⇒ 净 **+33.4bp/笔**；
研究口径（含被拒单）948 笔 gross +68.0bp；交集 826 笔内**逐笔最大差 12.0bp**。
🔴 **容量约束是最大的未兑现收益**：`max_positions=6` 挡掉 122 笔，其中 111 笔未成交的
gross 均值 **+124.5bp**（全是"多标的同时崩盘"时刻 = 最好的接刀点）。
⚠️ 但实测把 `max_positions` 放到 13、单仓降到 7% **反而更差**（+10.9%）——`frac` 是
"**可用现金**的比例"，持仓越满新仓越小，加槽位不等于加收益。
⚠️ 杠杆是纯放大器：2x ⇒ 总收益 +6.4%、回撤 **46.3%**、**5 次强平** ⇒ **默认 1x，不建议加**。
成本敏感（hold=12）：17bp（引擎缺省）**+38.29%** / 夏普 1.42；12bp（`exit_fill=maker_no_slip`）
**+43.74%** / 夏普 1.58；8bp（滑点按 2bp，乐观上限）会更高 —— **不以调低滑点作结论**。

## 机制与实现要点（照抄会踩坑的地方）
1. **纯信号单遍路径**（无 `manage`）：`signals` 直接产出**稀疏边沿行**（每笔两条：触发 bar 置 1、
   出场 bar 置 0）。框架的 `lag(signal)` 边沿判定只需"信号变化点"，故**不必逐 bar 填 0/1** ——
   且这样**天然没有"保持窗被新触发续期"的缺陷**（旧版 5m 策略正是因此把仓位拖成整段下跌）。
2. **持仓打包在策略内做**（每标的持仓期间不重复开仓）：同一时刻并发信号很多（实测 1.27% 的时刻有触发、
   最多 13 只同时触发），不做打包会在同一下跌段里反复接刀。
3. **出场用 `lead(time, hold)` 取第 hold 根后的时刻**，引擎 `fill_mode=next_open` ⇒ 精确持有 hold 根。
4. **不做止损**：研究实测紧止损会吃掉大部分收益（这类信号入场后波动大，止损频繁被扫）。
   风控靠 **1x + 单仓 10% + 最多 6 仓 + 时间出场**，而不是止损单。
5. **真实资金费**：`CONFIG["funding"]` 指向真实费率表（列契约 `symbol,funding_time,funding_rate,mark_price`）；
   表里缺标的会**拒单**（fail-closed）。该文件需用下面的命令重建（工作区可能被清理）：
   ⚠️ **必须过滤 `mark_price > 0`** —— 源侧 2023-10 之前的 `markPrice` 全是 0，
   而引擎对"非正标记价"**整表拒跑**（2026-10-07 实测踩过）。
   ```powershell
   %PY% -c "import sys;sys.path.insert(0,r'E:\A-data\scripts\v2');import duckdb;from lakedb import lake_attach;con=duckdb.connect();lake_attach(con,'crypto',ro=True,use=True);con.execute(\"COPY (SELECT symbol,funding_time,funding_rate,mark_price FROM funding WHERE mark_price IS NOT NULL AND mark_price>0 AND symbol IN ('BTCUSDT','ETHUSDT','SOLUSDT','XRPUSDT','DOGEUSDT','ZECUSDT','SUIUSDT','1000PEPEUSDT','LTCUSDT','AVAXUSDT','ADAUSDT','LINKUSDT','BNBUSDT') ORDER BY symbol,funding_time) TO 'E:/A-data/工作区/加密剥头皮_20261007/funding_13.parquet' (FORMAT PARQUET)\")"
   ```

## 跑法
```powershell
cd E:\A-data\apps
& E:\A-data\.venv\Scripts\python.exe -m strategy backtest `
    --strategy E:\A-data\apps\strategy\examples\crypto\crypto_scalp_dip_bounce.py --bars crypto:5m
# 成本/杠杆/资金费口径走 Python API（CLI 未暴露这些键）：
#   pl["exit_fill"]="maker_no_slip"（平仓不计滑点 = 12bp 往返，本文件研究口径）
#   pl["slippage"]=0.0002 / pl["leverage"]=1.0 / pl["funding"]=...
```

## ⚠️ 未建模 / 已知偏差（实盘前必读）
- **挂单成交假设**：本策略是**吃单进场**（引擎 `next_open`），成本按 taker 计；若改用挂单接刀
  （maker 2bp），成本可再降 ~6bp/笔 —— 但**挂单未必成交**，本框架无法建模"挂单成交概率"。
- **滑点 5bp/侧是保守值**：主流永续小额市价单实际滑点约 0.5~2bp；调到 2bp 结果会更好看
  （全样本 +27.5% / 夏普 0.88，hold=6 口径），但**不要**用调低滑点的方式美化结论。
- 🔴 **容量约束 = 最大的未兑现收益**：`max_positions=6` 挡掉 122 笔，**未成交的 110 笔
  gross 均值 +200.1bp**（"多标的同时崩盘"时刻，即最好的接刀点）⇒ 实际拿到的是打了折的分布。
  真实资金越大/槽位越多，越接近研究口径（但实测单纯加槽位 + 降单仓反而更差，见上文）。
- **5m 数据只落了 13 只**（1m 只落 21 只）⇒ 标的扩展要先扩数据（`加密日更.py --freqs 5m --symbols ...`）。
- **样本局限**：13 只 × 2.75 年 / 21 只 × 3 个月；2025-10 起的后半段是熊市仍为正，但**只有两段**，
  不等于经过多轮牛熊验证。
- **无逐 bar 风控**：没有止损/回撤熔断（研究实测紧止损会吃掉大部分 edge）；靠 1x + 小仓位 +
  最多 6 仓 + 固定时间出场控制风险 ⇒ **不适合放大杠杆**（2x 实测回撤 46.3%、5 次强平）。
"""

CONFIG = {
    "name": "crypto_scalp_dip_bounce",
    "freq": "5min",                      # 必须与 bars 粒度一致（crypto:5m → 5min）
    "bars": "crypto:5m",
    "universe": [
        "crypto:BTCUSDT,ETHUSDT,SOLUSDT,XRPUSDT,DOGEUSDT,ZECUSDT,SUIUSDT,"
        "1000PEPEUSDT,LTCUSDT,AVAXUSDT,ADAUSDT,LINKUSDT,BNBUSDT",
    ],
    "period": ["20240101", "20261004"],
    # 真实资金费表（引擎按表内实际结算时刻计费；缺表标的 fail-closed 拒单）
    "funding": r"E:\A-data\工作区\加密剥头皮_20261007\funding_13.parquet",
    "params": {
        # ---- 信号 ----
        "w_bars": 1,            # 回看根数（5m ⇒ 1=5 分钟、3=15 分钟、6=30 分钟）
        "drop_thr": 0.02,       # 跌幅门槛（0.02 = 2%）
        "confirm": "none",      # none | yang（触发 bar 收绿）| yang_top（收绿且收在上半部）
        "hold_bars": 12,        # 持有根数（5m ⇒ 12=1 小时；6=30 分钟、24=2 小时）
        "trade_start": "2024-01-01",   # 只在此后交易（预热/试跑用）
        # ---- 仓位（引擎口径）----
        "size_fraction": 0.10,  # 单仓保证金 = 可用现金 × 10%（1x ⇒ 名义 = 10%）
        "max_positions": 6,     # 最多同时持仓标的数
        "leverage": 1.0,        # 不加杠杆：单笔 edge 只有几十 bp，杠杆只放大方差
    },
}

REQUIRES = {"fields": [], "warmup_bars": 0}


def signals(ctx):
    r"""急跌反弹信号 → **稀疏边沿行**（每笔两条：触发 bar=1、出场 bar=0），**全 SQL**。

    🔴 为什么必须全 SQL、不能回 pandas 做打包：策略函数在**受限命名空间**里执行
    （白名单 builtins，无 `__import__`），而 `pd.Timestamp(...).strftime()` 这类调用会触发
    pandas 内部懒加载 ⇒ `KeyError: '__import__'`（2026-10-07 实测踩过，AGENTS.md 有同类记录）。

    打包规则（等价于"每标的持仓期间不重复开仓"的贪心打包，**用窗口函数精确表达**）：
    `raw AND (前 hold 根内无任何 raw)` —— 前 hold 根无触发 ⟺ 上一笔已出场（出场决策在
    `time + hold` 那根，入场成交在其后一根），两者等价，故不必逐笔循环。

    防前视：`r` 只用 `lag(close, w)`（过去价格）；`lead(time, hold)` 只取**未来时刻**（不是价格）
    —— 入场/出场价都由引擎按 `next_open` 从原始价撮合，本函数不碰任何未来价格。
    """
    p = CONFIG["params"]
    w = int(p["w_bars"])
    hold = int(p["hold_bars"])
    thr = float(p["drop_thr"])
    conf = str(p["confirm"]).lower()
    start = str(p["trade_start"])
    if w < 1 or hold < 1:
        raise ValueError(f"w_bars/hold_bars 须 ≥1，得到 {w}/{hold}")
    if thr <= 0:
        raise ValueError(f"drop_thr 须 >0，得到 {thr}")
    conf_sql = {
        "none": "TRUE",
        "yang": "(close > open)",
        "yang_top": "(close > open AND (close - low) >= 0.5 * nullif(high - low, 0))",
    }.get(conf)
    if conf_sql is None:
        raise ValueError(f"confirm 只认 none/yang/yang_top，得到 {conf!r}")

    q = f"""
    WITH a AS (
      SELECT ts_code, time, open, high, low, close,
             close / lag(close, {w}) OVER w - 1.0 AS r,
             lead(time, {hold}) OVER w AS exit_time
      FROM bars
      WINDOW w AS (PARTITION BY ts_code ORDER BY time)
    ), b AS (
      SELECT *, (r <= -{thr} AND {conf_sql}) AS raw FROM a
    ), c AS (
      SELECT *,
             coalesce(sum(raw::INT) OVER (
                 PARTITION BY ts_code ORDER BY time
                 ROWS BETWEEN {hold} PRECEDING AND 1 PRECEDING), 0) AS prev_raw
      FROM b
    ), sel AS (
      SELECT ts_code, time, exit_time FROM c
      WHERE raw AND prev_raw = 0 AND exit_time IS NOT NULL
        AND time >= TIMESTAMP '{start}'
    )
    -- 稀疏边沿：开仓行（触发 bar）与平仓行（第 hold 根后的 bar）各一条
    SELECT ts_code, time, 1 AS signal FROM sel
    UNION ALL
    SELECT ts_code, exit_time AS time, 0 AS signal FROM sel
    UNION ALL
    -- 🔴 **每标的必须补一条起始 0 行**：框架的边沿是 `lag(signal) OVER (PARTITION BY ts_code)`
    -- ⇒ 首行 prev=NULL，而 `signal=1 AND prev=0` 遇 NULL 不成立 ⇒ 该标的**第一笔会退化成
    -- `hold` 并被引擎过滤掉**（实测：合成样本 2 只标的都丢首笔）。补一条 t=首根 的 0 行
    -- 即可让首笔的 prev=0（`hold` 行本身被 `input.rs` 过滤，无副作用）。
    SELECT ts_code, min(time) AS time, 0 AS signal FROM bars GROUP BY ts_code
    """
    return ctx.sql_signal(q)
