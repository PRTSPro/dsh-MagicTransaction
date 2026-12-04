# -*- coding: utf-8 -*-
r"""ETF 公司行为（分红 / 份额折算）事件表落地 —— 2026-10-11

**为什么需要**：ETF 事实层是「原始价 + 复权因子」双视图，信号走后复权（连续）、撮合走原始价。
但 ETF **没有** A 股那套除权除息事件表（D:/A-data/fact/xdxr 是 A 股域）⇒ 撮合引擎按原始价
mark 持仓时，**份额折算/分红当日持仓市值凭空跳空**（实测 588200.SH 2026-07-21 原始价
3.539 → 1.349，一天 −61.9%，而当日真实收益 +14.3%；513100.SH 2022-01-14 k=5.0）。
实测影响：一个 8 只 ETF 的组合在 10.7 年里因此**少算约 130pct 累计收益**。

**来源**：ETF 事实层的复权因子阶跃（腾讯 qfq/bfq 比例口径，ETF日更.py 维护）。
  k = adj_factor[t] / adj_factor[t-1]      （= 除权调整比例，close_adj = close_raw × adj_factor）
  |k-1| <= 1e-3            → 非事件（舍入/噪声）
  k >= 1.15 或 k < 1-1e-3   → 份额折算：send_per_share = k - 1（k<1 = 反向折算 ⇒ 负值）
      （2026-10-11 修正：**向下跳变一律算折算** —— 原先只认 k<=0.87，使 0.87<k<1 落进分红分支
        产生 1,261 条"负分红"，见 build() 内注释）
  1.001 < k < 1.15         → 现金分红：div_per_share = close_raw[t] × (k-1)/k
      （推导：价值连续 ⇒ (1+send)·raw_ratio + div/prev_close = adj_ratio = k·raw_ratio；
        send=0 时 div = prev_close·raw_ratio·(k-1) = close_raw[t]·(k-1)/k）

**输出**：D:/A-data/fact/etf/etf_ca.parquet，列契约与 D:/A-data/fact/xdxr 同构（引擎 ca.rs 直读）：
  ts_code, ex_date(YYYYMMDD 字符串), category, div_per_share, send_per_share, pei_per_share, pei_price

**自检**：逐事件复算价值连续性误差 |(1+send)·raw_ratio + div/prev_close − adj_ratio|，
中位/最大误差打印（份额折算类应 <= 1e-3 量级）。原子落盘 .tmp → os.replace。
"""
from __future__ import annotations
import argparse
import json
import os
import sys
import time
from pathlib import Path

import duckdb

ROOT = Path(r"E:\A-data")
sys.path.insert(0, str(ROOT / "scripts" / "v2"))
from 路径 import RAW_ROOT, FACT_ROOT  # noqa: E402  (2026-10-17 三层架构迁移)
ETF_DAY = FACT_ROOT / "etf" / "etf_day"
OUT = FACT_ROOT / "etf" / "etf_ca.parquet"
#: 侧车元数据（2026-10-11）：记录**输入水位**（事实层最新交易日）与构建时刻 ——
#: 事件表本身是稀疏的（折算/分红不是天天有），所以"新鲜度"**不能**用 max(ex_date) 判，
#: 只能拿"构建时看到的输入水位"与"当前事实层水位"比。门禁「ETF 域质检」按此判红。
META = FACT_ROOT / "etf" / "etf_ca.meta.json"
TOL = 1e-3          # |k-1| 低于此值不算事件
SPLIT_UP = 1.15     # k >= 此值 ⇒ 份额折算（拆细）
SPLIT_DOWN = 0.87   # k <= 此值 ⇒ 反向折算（合并）

SQL = """
WITH s AS (
  SELECT ts_code, trade_date, close_raw, adj_factor,
         lag(adj_factor) OVER w AS pf, lag(close_raw) OVER w AS pr
  FROM read_parquet('{glob}') WINDOW w AS (PARTITION BY ts_code ORDER BY trade_date)
)
SELECT ts_code, trade_date, close_raw, pr, adj_factor, pf,
       adj_factor / nullif(pf, 0) AS k,
       close_raw / nullif(pr, 0) AS raw_ratio
FROM s
WHERE pf IS NOT NULL AND pr IS NOT NULL AND pr > 0 AND pf > 0
  AND abs(adj_factor / nullif(pf, 0) - 1.0) > {tol}
ORDER BY ts_code, trade_date
"""


def build() -> "duckdb.DuckDBPyRelation":
    con = duckdb.connect()
    con.execute("SET memory_limit='4GB'; SET threads=4")
    con.execute("SET temp_directory='" + (ROOT / "_state" / "tmp").as_posix() + "'")
    df = con.execute(SQL.format(glob=str(ETF_DAY / "*.parquet").replace("\\", "/"), tol=TOL)).fetchdf()
    con.close()
    import pandas as pd
    if df.empty:
        return pd.DataFrame(columns=["ts_code", "ex_date", "category", "div_per_share",
                                     "send_per_share", "pei_per_share", "pei_price"])
    k = df["k"].astype(float)
    # 🔴 2026-10-11 修正（新增的 ETF 域质检 E4 首跑抓到）：**向下跳变一律算份额折算（含反向折算）**。
    #   原判据只认 `k <= 0.87` 为折算 ⇒ `0.87 < k < 1` 这一段落进"分红"分支，
    #   `div = close_raw*(k-1)/k` **为负**（实测 1,261 条"负分红"，如 159333.SZ 2026-08-17
    #   div=−0.0041）—— 负分红在引擎里是**现金流出**，且与价值连续性的解释不符。
    #   按价值连续性：向下跳变 = 反向折算，send = k−1 < 0 ⇒ 引擎 s2 = s0*(1+send) = s0*k，
    #   与因子阶跃**逐位一致**（§自检的误差式同样成立）。向上跳变才分「折算(k≥1.15)」与「分红(1.001~1.15)」。
    is_split = (k >= SPLIT_UP) | (k < 1.0 - TOL)
    is_div = (~is_split) & (k > 1.0 + TOL)
    send = (k - 1.0).where(is_split, 0.0)
    div = (df["close_raw"].astype(float) * (k - 1.0) / k).where(is_div, 0.0)
    # 价值连续性自检：误差 = |(1+send)·raw_ratio + div/prev_close − k·raw_ratio|
    err = ((1.0 + send) * df["raw_ratio"].astype(float)
           + div / df["pr"].astype(float) - k * df["raw_ratio"].astype(float)).abs()
    out = pd.DataFrame({
        "ts_code": df["ts_code"].astype(str),
        "ex_date": df["trade_date"].dt.strftime("%Y%m%d"),
        "category": 1,
        "div_per_share": div.round(8),
        "send_per_share": send.round(8),
        "pei_per_share": 0.0,
        "pei_price": 0.0,
        "_err": err,
    })
    out.attrs["err_median"] = float(err.median())
    out.attrs["err_max"] = float(err.max())
    out.attrs["n_split"] = int(is_split.sum())
    out.attrs["n_div"] = int(is_div.sum())
    return out


# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("ETF公司行为")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="ETF 公司行为事件表落地（分红/份额折算）")
    ap.add_argument("--dry-run", action="store_true", help="只算不写")
    ap.add_argument("--json", action="store_true", help="机器接口")
    a = ap.parse_args(argv)
    df = build()
    err = df.pop("_err") if "_err" in df.columns else None
    meta = {
        "rows": int(len(df)),
        "codes": int(df.ts_code.nunique()) if len(df) else 0,
        "split_events": int((df.send_per_share != 0).sum()) if len(df) else 0,
        "div_events": int((df.div_per_share != 0).sum()) if len(df) else 0,
        "err_median": float(err.median()) if err is not None and len(err) else 0.0,
        "err_max": float(err.max()) if err is not None and len(err) else 0.0,
        "out": str(OUT),
        "dry_run": bool(a.dry_run),
    }
    if not a.dry_run:
        OUT.parent.mkdir(parents=True, exist_ok=True)
        tmp = OUT.with_suffix(".parquet.tmp")
        df.to_parquet(tmp, index=False)
        os.replace(tmp, OUT)
        # 侧车：输入水位 + 构建时刻（新鲜度判据的**唯一**依据，见 META 注释）
        try:
            import duckdb as _dd
            _c = _dd.connect()
            _mx = _c.execute(
                "SELECT max(trade_date) FROM read_parquet('%s')"
                % str(ETF_DAY / "*.parquet").replace("\\", "/")).fetchone()[0]
            _c.close()
            _meta = dict(meta, fact_max_date=str(_mx), built_at=time.strftime("%Y-%m-%dT%H:%M:%S"))
            _mt = META.with_suffix(".json.tmp")
            _mt.write_text(json.dumps(_meta, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(_mt, META)
            meta["fact_max_date"] = str(_mx)
        except Exception as _e:      # noqa: BLE001 —— 侧车失败不阻断落盘，但要看得见
            print("⚠️ 侧车元数据写入失败（门禁新鲜度判据将报缺失）：%s" % _e, file=sys.stderr)
        try:
            sys.path.insert(0, str(ROOT / "scripts" / "v2"))
            from lakedb import notify_backup  # noqa: PLC0415
            notify_backup()
        except Exception:
            pass
    if a.json:
        print(json.dumps({"schema": 1, "ok": True, "command": "etf-ca", "data": meta}, ensure_ascii=False))
    else:
        print("ETF 公司行为事件表：%d 条 / %d 只（份额折算 %d、分红 %d）"
              % (meta["rows"], meta["codes"], meta["split_events"], meta["div_events"]))
        print("  价值连续性误差：中位 %.2e 最大 %.2e" % (meta["err_median"], meta["err_max"]))
        print("  产物：%s%s" % (meta["out"], "（dry-run 未写）" if a.dry_run else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(_LOG.run(main))
