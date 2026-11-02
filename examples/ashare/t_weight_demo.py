# -*- coding: utf-8 -*-
r"""**weight 协议样例 + prio 敏感性对照工具**（契约 v6 / P4，2026-10-19）。

两件事：
1. 可运行的最小样例：每天取成交额前 K 名、各给 `weight=1/K`（**目标权重**）；
2. 做「买入顺序敏感性」对照 —— 这是老板图里「策略决定买多少」要根治的那个坑：
   `strategy-dev` 铁律 9 实测：同一份信号换 `prio`（同刻买入的执行顺序），
   用 `size_fraction` 时结果从 **−12% 摆到 +107%**（因为逐笔顺序扣减 ⇒ 权重几何递减）。

跑对照（apps 下，4 次回测）：
    python -m strategy backtest --strategy strategy\examples\ashare\t_weight_demo.py ^
        --start 20260801 --end 20260930 --capital 1000000 --no-report ^
        --params "{\"use_weight\": false, \"prio_mode\": \"asc\"}" --json
    …把 use_weight / prio_mode 两两组合跑完对比 equity_final。

参数：
  · `use_weight`：True = 输出 `weight=1/K`（目标权重协议）；False = 输出 NULL（退回 size_fraction）
  · `prio_mode` ：`none` / `asc`（成交额大的先执行）/ `desc`（小的先执行）
  · `size_fraction`：`use_weight=False` 时引擎用的每笔现金比例（缺省 0.95；可覆盖以贴近真实策略）
"""
CONFIG = {
    "name": "t_weight_demo",
    "freq": "day",
    "universe": ["pool:csi800_pit"],
    "universe_mode": "daily",
    "period": ["20260801", "20260930"],
    "bars_start": "20260601",
    # 直连模式（bars="lake"）要求声明 fin_sql；本策略只用价量列 ⇒ 视图是零计算投影
    "fin_sql": "t_weight_demo_ind.sql",
    "params": {
        "k": 5,                   # 组合只数（目标权重 = 1/k）
        "amt_min": 5.0e7,         # 成交额门槛（元）
        "use_weight": True,       # False ⇒ 退回 size_fraction（做对照用）
        "prio_mode": "none",      # none / asc / desc（同刻买入的执行顺序）
        "size_fraction": 0.95,    # use_weight=False 时生效
        # 目标权重总和的缓冲：K 只各 1/K 时总和 = 1.0，而**手续费**会让最后几笔
        # 买不满（谁买不满取决于执行顺序 ⇒ 残余顺序敏感性）。留 2% 缓冲可消掉它。
        "w_scale": 1.0,
    },
}

REQUIRES = {"fields": []}


def signals(ctx):
    """成交额前 K 名：`signal=1` 是入场边沿；`weight=1/K` 是目标权重（可选）。"""
    p = CONFIG["params"]
    k = int(p["k"])
    amt_min = float(p["amt_min"])
    use_w = bool(p.get("use_weight", True))
    w_scale = float(p.get("w_scale", 1.0))
    pm = str(p.get("prio_mode", "none")).lower()
    if pm not in ("none", "asc", "desc"):
        # 🔴 2026-11-02：原来是 `from .errors import BadArgs`（包内相对导入）。两条理由必须换掉：
        #    ① 老板硬约束「策略必须运行期自包含」—— 部署只往容器传**单个 .py**，相对导入在那种上下文必然失败；
        #    ② loader 的受限命名空间本来就没有 BadArgs（白名单只有 pd/np/builtins）。
        #    ValueError 在 loader 白名单内，语义同样是 bad_args。
        #    判据：门禁「策略契约」域 ④ 策略自包含（`契约门禁.py::judge_selfcontained`）。
        raise ValueError(f"prio_mode 须为 none|asc|desc，得到 {pm!r}")
    prio_sel = {
        "none": "NULL::DOUBLE AS prio",
        "asc": "CAST(rn AS DOUBLE) AS prio",
        "desc": "CAST(-rn AS DOUBLE) AS prio",
    }[pm]
    weight_sel = ("CAST({s} / {k} AS DOUBLE) AS weight".format(s=w_scale, k=k) if use_w
                  else "NULL::DOUBLE AS weight")
    return ctx.sql_signal(f"""
        WITH src AS (
            SELECT ts_code, time, amount FROM bars
        ), cand AS (
            SELECT *, row_number() OVER (PARTITION BY time ORDER BY amount DESC) AS rn
            FROM src WHERE amount >= {amt_min}
        ), s AS (
            SELECT ts_code, time,
                   CASE WHEN rn <= {k} THEN 1 ELSE 0 END AS signal,
                   {weight_sel},
                   {prio_sel}
            FROM cand
        )
        SELECT ts_code, time, signal, weight, prio FROM s ORDER BY time, ts_code
    """)
