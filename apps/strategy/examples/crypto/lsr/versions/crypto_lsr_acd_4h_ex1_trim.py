# -*- coding: utf-8 -*-
"""crypto_lsr_acd_4h_ex1_trim —— ex1 + manage() 高位减档（初始 target weight 0.15，浮盈到 trim_at 减到 trim_to）。

与 ex1 的差异只有两处：CONFIG.params 多了 trim_at / trim_to 与 weight=0.15；新增 manage()。
信号侧完全不动（同一张表、同一套边沿规则）。
"""
CONFIG = {
    "name": "crypto_lsr_acd_4h_ex1_trim",
    "market": "crypto",
    "desc": "ex1 + 高位减档实验（0.15 进场，浮盈达 trim_at 减到 trim_to）",
    "bars": "crypto:4h",
    "freq": "240min",
    "period": ["20220101", "20261118"],
    "funding": "live",
    "universe": ["crypto:BTCUSDT,ETHUSDT,SOLUSDT,BNBUSDT,XRPUSDT,DOGEUSDT,ADAUSDT,LINKUSDT,NEARUSDT,ZECUSDT"],
    "params": {
        "weight": 0.15,
        "leverage": 2.0,
        "trim_at": 0.0217,
        "trim_to": 0.10,
        "signal_path": "",
        "signal_rows": 0,
        "strict_coverage": True,
    },
}
REQUIRES = {"fields": [], "warmup_bars": 0}
DEFAULT_SIGNAL = ""


def _universe_symbols():
    out = []
    for item in CONFIG.get("universe") or []:
        s = str(item)
        if ":" in s:
            s = s.split(":", 1)[1]
        out.extend([x.strip() for x in s.split(",") if x.strip()])
    return out


def signals(ctx):
    fp = str(CONFIG["params"].get("signal_path") or "").replace("\\", "/") or DEFAULT_SIGNAL
    if not fp:
        raise ValueError("bad_args: params.signal_path 未提供")
    w0 = float(CONFIG["params"]["weight"])
    lev = float(CONFIG["params"]["leverage"])
    if bool(CONFIG["params"].get("strict_coverage", True)):
        chk = ctx.sql("SELECT count(*) AS n_rows, count(DISTINCT ts_code) AS n_sym,"
                      " min(time) AS t0, max(time) AS t1, count(DISTINCT signal) AS n_val"
                      " FROM read_parquet('%s')" % (fp.replace("'", "''"),))
        r = chk.iloc[0]
        p0, p1 = str(CONFIG["period"][0]), str(CONFIG["period"][1])
        d8 = lambda d: "-".join([d[0:4], d[4:6], d[6:8]])
        if int(r["n_sym"]) != len(_universe_symbols()):
            raise ValueError("bad_args: 信号表币数不符")
        if str(r["t0"])[:10] > d8(p0) or str(r["t1"])[:10] < d8(p1):
            raise ValueError("bad_args: 信号表区间未覆盖 period")
        if int(r["n_val"]) > 3:
            raise ValueError("bad_args: 信号取值越界")
        wr = int(CONFIG["params"].get("signal_rows") or 0)
        if wr > 0 and int(r["n_rows"]) != wr:
            raise ValueError("bad_args: 信号表行数不符")
    fp = fp.replace("'", "''")
    return ctx.sql_signal("""
    WITH s AS (
      SELECT ts_code, time, CAST(signal AS INTEGER) AS sig
      FROM read_parquet('%s')
      WHERE ts_code IS NOT NULL AND time IS NOT NULL
    ), seq AS (
      SELECT ts_code, time, sig, lag(sig) OVER (PARTITION BY ts_code ORDER BY time) AS prev FROM s
    ), edges AS (
      SELECT ts_code, time,
             CASE WHEN sig <> 0 AND (prev IS NULL OR prev = 0 OR sign(sig) <> sign(prev)) THEN sig
                  WHEN sig =  0 AND prev IS NOT NULL AND prev <> 0 THEN 0
                  ELSE NULL END AS signal
      FROM seq
    )
    SELECT ts_code, time, signal, %s AS weight, %s AS leverage, 100 AS prio
    FROM edges WHERE signal IS NOT NULL
    UNION ALL
    SELECT ts_code, min(time), 0, %s, %s, 100 FROM bars GROUP BY ts_code
    """ % (fp, w0, lev, w0, lev))


def manage(ctx):
    """浮盈达 trim_at 就一次性减掉常数比例 F（F = 1 - trim_to/weight）。

    🔴 必须用**常数比例 + 一次性标记**：比例若按当前权重反推（1 - tgt/cur）就是连续量，
    参考态每轮微变 => 相邻两轮决策集不可能逐位相同 => converge 不收敛、引擎 fail-closed 拒跑
    （DEF 提示见 manage 收敛诊断）。
    """
    ta = float(CONFIG["params"].get("trim_at") or 0.0)
    tw = float(CONFIG["params"].get("trim_to") or 0.0)
    w0 = float(CONFIG["params"]["weight"])
    if ta <= 0 or tw <= 0 or w0 <= tw:
        return None
    F = 1.0 - tw / w0
    st = ctx.st if isinstance(ctx.st, dict) else None
    done = st.setdefault("trimmed", set()) if st is not None else set()
    for s in ctx.held:
        p = ctx.pos(s)
        if p is None:
            continue
        key = (str(s), str(p.get("entry_time")))
        if key in done:
            continue
        ep = float(p["entry_price"]); mp = float(p["mark_price"])
        if ep <= 0 or mp <= 0:
            continue
        ret = (mp / ep - 1.0) if p["direction"] == "long" else (ep / mp - 1.0)
        if ret < ta:
            continue
        ctx.reduce(s, F, reason="减档 %.4f" % F)
        done.add(key)
    return None
