# -*- coding: utf-8 -*-
r"""期货日线趋势（futures MA trend）—— **期货域示例策略**（2026-10-13）。

这是 `bars="fut:1d"` 的最小可用样板，同时是**期货域三条硬边界的活文档**：

| 维度 | A 股 | 加密 | **期货（本策略）** |
|:--|:--|:--|:--|
| 时间 | `Asia/Shanghai` 交易日 | UTC naive，7×24 | `Asia/Shanghai`，**夜盘归下一交易日** |
| 复权 | 双视图（后复权信号/原始价撮合） | 恒等（无复权） | **恒等**（无复权） |
| 杠杆/保证金 | 无 | 有（`--leverage`） | **整手 + 品种保证金率**（规格表 `--specs`） |
| 成本 | 佣金+印花税（比例） | taker/maker（比例） | **三档手续费**（开/平昨/平今，按手或按成交额） |
| 双向 | 恒多头 | 目标方向协议 | 目标方向协议（同上） |

🔴 **本域最容易踩的三条**：

1. **按 `trading_day` 聚合，不要按 `ts` 的自然日**。夜盘（21:00 起）属于**次一交易日**，
   装配层已把该列算好；引擎按它记 `equity`。按自然日切会**错一天 = 前视一天**，
   而行数/主键类判据全绿（见 `.agents\docs\期货域.md`）。
2. **成交用「大于决策时刻的下一根 bar」**（`fill_mode=next_open`，管线对期货缺省已设）。
   日线口径下 = 决策日之后**下一个交易日开盘**成交，不存在同日成交。
3. **1 万元本金只做得起有限的品种**：本策略只取 1 万元档**主池**
   （C/CS/SA/FG/RM —— 每手保证金约 2200~2600 元，见 `fut_variety.in_scope`）。
   `capital=10000` + 单仓 55% ⇒ 同时最多约 2~3 手，这是**资金约束决定的**，不是策略偏好。
   `size_fraction` 太大时引擎会按"可用资金买得起几手"自动缩量（成交里会看到 lots 被截）。

⚠️ **`XX0` 是主力连续码，不是可交割的真实合约**：它只用于**研究序列**；
真实撮合/盈亏要用当日主力合约（`fut_main.main_symbol`）。本策略用连续码跑研究是
**知情**的近似（换月点不产生跳空成本），上实盘前必须换成真实合约 + 换月逻辑。

⚠️ **策略文件顶层禁止 `import`**：loader 在**受限命名空间**里执行策略文件，
`from __future__ import annotations` 这种无害语句也会炸成
`ImportError: __import__ not found`（与加密域历史上那次 `KeyError: '__import__'` 同族）。
需要类型标注就直接写，别 import。
"""
CONFIG = {
    "name": "fut_trend_ma",
    # 1 万元档**主池**（≤3000 元/手，公司口径保证金；见 ducklake_fut.fut_variety.in_scope）
    # ⚠️ **主池 5 个品种里现在能跑 4 个**：C / FG / SA / **RM**（RM 参数于 2026-10-13 补齐：
    # CZCE `FutureDataClearParams` 页 + 《菜籽粕期货业务细则》第三/五条 ⇒ 乘数 10 吨/手、
    # tick 1 元/吨、手续费 1.5 元/手、**平今 0**、交易所保证金 7%）。
    # **仍跑不了的是 CS**（手续费未核 —— 乘数/tick 已从 DCE 合约页核到，只差 `tradingParam` 的费率）。
    # 引擎与装配器都 fail-closed：没有手续费率就算不出净收益，按 0 糊会得到一个
    # "能跑、指标自洽、但全错"的回测 ⇒ 想加 CS 必须先把费率抓全（见 docs §8"参数补全"）。
    "universe": ["fut:C0.DCE,FG0.CZCE,SA0.CZCE,RM0.CZCE"],
    # 🔴 **加入 RM 后的实测风险（2026-10-13，务必先读）**：同一策略同区间，只把 RM 加进来：
    #   日波动 **1.02% → 2.93%**、MDD **24.6% → 55.3%**（总收益几乎不变：−14.16% → −14.25%）。
    #   根因 = **`size_fraction` 是"保证金占权益比"，不是名义额占比** ⇒ **保证金率越低的品种，
    #   拿到的名义敞口越大**：RM 保证金率 **7%** vs FG **15%** ⇒ 同样 0.30，RM 名义额 ≈
    #   0.3×10000/0.07 ≈ **42,857 元**，是 FG（≈20,000）的 **2.1 倍**。
    #   ⇒ **1 万元下"低保证金率"不等于"低风险"**，恰恰相反。要控风险必须**按名义额**设仓
    #   （或对不同保证金率的品种用不同的 `size_fraction`），这是**策略设计**该解决的问题。
    # ⚠️ 另注意产物里的两个年化：`annualized_arith +4.77%` 与 `annualized_geom −5.46%`
    #   （同一次跑、同一段权益）—— 差额就是上面那 2.93% 日波动带来的**波动拖累**；
    #   看结论一律用 `window_perf.annualized_geom` 与 `total_return`，别被算术年化误导。
    "bars": "fut:1d",
    "freq": "day",          # 必须与 bars 粒度一致（管线 fail-closed 校验）
    "period": ["20240101", "20261013"],
    "capital": 10000,
    "params": {
        "ma": 20,           # 趋势线：收盘站上 MA20 持多，跌破离场
        "min_rows": 25,     # 预热：不足此根数不出信号（防用不足窗口的均线）
        # 🔴 **期货的 `size_fraction` = 保证金占权益比**（不是名义额占比！）
        # 保证金率约 9~15% ⇒ `0.95` ≈ **9.5 倍名义杠杆**：实测 1 万元本金跑本策略
        # 撞出 **10 次强平**、权益 −77%（每笔都"刚好满仓"，一点回撤就穿保证金线）。
        # ⚠️ **1 万元下这个参数的可行区间很窄**：单手保证金实测 C≈2400 / SA≈2900 /
        # FG≈3600 元 ⇒ 0.20（=2000 元）**一手都买不起**（实测 190 条决策全被拒、
        # 成交 0 笔 —— 这是**资金约束**，不是策略缺陷）。0.30 = 3000 元 ⇒ C/SA 可买、
        # FG 多数时候买不起（它的拒单会如实出现在 rejects 里）。
        "size_fraction": 0.30,
        "max_positions": 2,  # 两仓 × 0.30 = 60% 权益占用保证金，留 40% 抗波动
    },
}


#: 信号只读 `close`（MA），无其它字段依赖；暖机 = MA 窗口 + 预热 5 根
REQUIRES = {"fields": ["close"], "warmup_bars": 25}


def signals(ctx):
    """状态机（全量化 SQL，零 pandas 中转）。

    防前视：只用窗口函数**向后看**（`ROWS BETWEEN n PRECEDING AND CURRENT ROW`）；
    成交错位由引擎承担（`fill_mode=next_open`）。

    状态取值 `{0, 1}` —— **恒多头**（0 = 空仓，1 = 持多）。
    ⚠️ 期货域**支持做空**（值域 `{-1,0,1}`，与加密同协议），但本示例刻意只做多：
    本仓的加密证据四次显示空头侧无 alpha（见 AGENTS.md 加密轮次记录），
    期货是否同理**尚未验证** —— 要试请自己把 `-1` 加进来并做子窗/邻域检验，
    别把"支持"当"建议"。
    """
    p = CONFIG["params"]
    ma, mn = int(p["ma"]), int(p["min_rows"])
    q = f"""
    WITH j AS (
      SELECT b.ts_code, b.time, b.close, b.trading_day,
             avg(b.close) OVER (PARTITION BY b.ts_code
                                ORDER BY b.time
                                ROWS BETWEEN {ma - 1} PRECEDING AND CURRENT ROW) AS ma,
             row_number() OVER (PARTITION BY b.ts_code ORDER BY b.time) AS rn
      FROM bars b
    )
    SELECT ts_code, time,
           CASE WHEN rn >= {mn} AND close > ma THEN 1 ELSE 0 END AS signal
    FROM j
    """
    return ctx.sql_signal(q)
