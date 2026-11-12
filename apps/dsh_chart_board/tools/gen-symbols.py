# -*- coding: utf-8 -*-
r"""生成 K 线看板的标的清单 `data/symbols.json`（**只读** crypto lake）。

为什么需要它：`md_tools crypto` 目前没有"枚举全部标的"的动词 ——
`crypto status --json` 的 `symbols` 是**计数**（Int64），`crypto overview` 只给
`DEFAULT_SYMBOLS` ∩ 库（约 10~20 个）。看板要能"选标的"，就只能从库里自己取一份快照。

口径（改之前先读 apps/dsh_chart_board/README.md「标的清单」）：
  - 排序 = 最近 3 个交易日的 1d `quote_volume` 之和降序（真实成交额，比市值/名字稳）；
  - 只收最近 3 日里 **有 ≥2 天** 1d K 线的标的（停更/新上架的当日残缺数据不进清单）；
  - `firstTs` = 该标的 1d 的**最早**时刻，Host 用它判断"左边还有没有更早的数据"（翻页下界）；
  - `prec` = 价格精度（按数量级给 1~8 位小数），只影响前端显示。

用法（Windows，必须用仓内 venv，在任意工作目录跑）：
    %PY% apps\dsh_chart_board\tools\gen-symbols.py      # %PY% = <仓根>\.venv\Scripts\python.exe
    # 可选：--out <路径>  --days 3

判据（可复跑）：脚本结束时打印 `written=<n> lastDay=<ts> sha256=<...>`；
`engine.js` 的 `/chart-board/api/health` 会回 `catalog.count/lastDay/generatedAt`，两处必须一致。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from datetime import datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# 仓根由本文件位置推出（不写盘符字面量 —— 门禁「跨盘一致性」D1 判红，口径见 scripts\v2\路径.py）
REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "scripts" / "v2"))

import duckdb  # noqa: E402
from lakedb import lake_attach  # noqa: E402

PACKAGE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_OUT = PACKAGE_DIR / "data" / "symbols.json"


def price_precision(price: float) -> int:
    """按数量级给"够用又不糊"的小数位（与 engine.js::pricePrecisionFor 同规则）。"""
    p = float(price or 0.0)
    if not math.isfinite(p) or p <= 0:
        return 2
    if p >= 1000:
        return 1
    if p >= 100:
        return 2
    if p >= 10:
        return 3
    if p >= 1:
        return 4
    if p >= 0.1:
        return 5
    if p >= 0.01:
        return 6
    if p >= 0.001:
        return 7
    return 8


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--days", type=int, default=3)
    args = ap.parse_args()

    con = duckdb.connect()
    lake_attach(con, "crypto", ro=True, use=False)  # 只读挂载：不可能写坏库

    last_day = con.execute("SELECT max(ts) FROM crypto.kline WHERE freq='1d'").fetchone()[0]
    if last_day is None:
        print("ERROR: crypto.kline 里没有 1d 数据", file=sys.stderr)
        return 1

    recent = con.execute(
        """
        SELECT symbol,
               count(*)                       AS n_days,
               sum(quote_volume)              AS qv,
               arg_max(close, ts)             AS last_close,
               max(ts)                        AS last_ts
        FROM crypto.kline
        WHERE freq = '1d' AND ts > CAST(? AS TIMESTAMP) - INTERVAL (?) DAY
        GROUP BY symbol
        HAVING count(*) >= 2
        ORDER BY qv DESC
        """,
        [str(last_day), int(args.days)],
    ).fetchall()

    earliest = dict(
        con.execute("SELECT symbol, min(ts) FROM crypto.kline WHERE freq='1d' GROUP BY symbol").fetchall()
    )

    symbols = []
    for symbol, n_days, qv, last_close, last_ts in recent:
        symbols.append(
            {
                "s": symbol,
                "qv": round(float(qv or 0.0), 2),
                "p": float(last_close),
                "prec": price_precision(last_close),
                "firstTs": str(earliest.get(symbol, "")),
                "lastTs": str(last_ts),
            }
        )

    payload = {
        "schema": 1,
        "generator": "apps/dsh_chart_board/tools/gen-symbols.py",
        "source": f"ducklake_crypto_v2.kline (freq=1d, 最近 {args.days} 日, quote_volume 降序)",
        "generatedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
        "lastDay": str(last_day),
        "count": len(symbols),
        "symbols": symbols,
    }

    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(out.suffix + ".tmp")
    tmp.write_text(body, encoding="utf-8", newline="\n")
    tmp.replace(out)  # 原子替换，避免半个文件被 Host 读到

    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]
    print(f"written={len(symbols)} lastDay={last_day} out={out} bytes={len(body.encode('utf-8'))} sha256={digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
