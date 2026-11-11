# -*- coding: utf-8 -*-
# 测试夹具（test_backtest_cli.py）：**权益反馈轮**（sizing_ref）的最小可判据策略。
#
# 用途：钉死三件事 ——
#   ① 声明 CONFIG["sizing_ref"]="equity" 后，管线真的跑两轮并把 sizing_ref 落进产物；
#   ② 反馈**真的改变了 qty**（两轮决策指纹不同）—— 防「注入写进 strat.params 副本」这类
#      **惰性注入**（2026-10-11 实测踩到：机制"跑了"、轮次与指纹都记了，qty 却逐值不变）；
#   ③ 未声明 / --sizing-ref-rounds 1 时机制完全不介入（既有 run 逐位不变）。
#
# qty = 基准权益 × 0.5 / 收盘价（lot=100）。基准权益优先取管线注入的**实际权益**，
# 未注入时退回常数 12345（**故意与真实权益明显不同**：判据要能看见反馈生效，
# 否则「代理恰好≈权益」时两轮 qty 相同、用例会变成空转）。
CONFIG = {"name": "t_cli_sizing_ref", "freq": "day",
          "universe": ["600000.SH", "000001.SZ"],
          "fin_sql": "b2_ind.sql",
          "sizing_ref": "equity",
          "period": ["20260701", "20260930"],
          "params": {"equity_ref": "", "top_n": 2, "haircut": 0.5}}


def signals(ctx):
    p = CONFIG["params"]
    ref = str(p.get("equity_ref") or "")
    ref_cte = ("ref AS (SELECT time, equity FROM read_parquet('%s')),"
               % ref.replace("'", "''")) if ref else ""
    base = ("coalesce((SELECT r.equity FROM ref r WHERE r.time <= b.time "
            "ORDER BY r.time DESC LIMIT 1), 12345.0)" if ref else "12345.0")
    q = ("WITH __REF__ b AS (SELECT ts_code, time, close_raw FROM bars), "
         "t0 AS (SELECT ts_code, min(time) AS t0 FROM b GROUP BY 1) "
         "SELECT b.ts_code, b.time, "
         "  CASE WHEN b.time = t.t0 THEN 1 ELSE 0 END AS signal, "
         "  CASE WHEN b.time = t.t0 THEN "
         "    CAST(floor(%s * %f / %d.0 / nullif(b.close_raw, 0) / 100.0) * 100 AS BIGINT) "
         "  END AS qty "
         "FROM b JOIN t0 t ON t.ts_code = b.ts_code"
         % (base, float(p["haircut"]), int(p["top_n"]))).replace("__REF__", ref_cte)
    return ctx.sql_signal(q)