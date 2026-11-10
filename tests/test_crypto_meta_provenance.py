# -*- coding: utf-8 -*-
r"""**交易所真值入仓**（B6 · 加密域重构 W0，2026-11-10）的钉子：`meta_source` 三态 + 新鲜度判据。

跑法：%PY% E:\A-data\apps\strategy\tests\test_crypto_meta_provenance.py

## 为什么需要这个文件（PLAN §3.2 S5 / §4-B6）

`报告\元数据\crypto\*.json` 一直被 `.gitignore` 忽略 ⇒ 新 clone / 换目录跑时**静默退回
引擎缺省**（实测两目录 `total_return` 差 ~3%，各自稳定）。B6 把三份真值快照进
`scripts\v2\元数据\crypto\`（进版本控制），并把查找顺序改成
**`pl` 显式 > 仓内快照 > `报告\元数据\` legacy > 缺省**，产物记
`crypto_meta.meta_source ∈ {repo, workspace, default}`。

本文件钉的是**"入库了"不许变成"过期但绿"**，以及**三态语义不许漂**。

## 判据（每条都写清"怎么变红"）

| # | 判据 | 变红条件 |
|:--|:--|:--|
| ① | 仓内快照在、`报告\元数据\` 不在（模拟新 clone）⇒ `meta_source=="repo"`、`used` 三份齐、`roots` 全是 repo | 仍去 `报告\` 找 / 找不到就退缺省 ⇒ 红 |
| ② | 只有 `报告\元数据\` 在 ⇒ `meta_source=="workspace"`（legacy 仍能用） | 顺序反了或直接判 default ⇒ 红 |
| ③ | 两边都没有 ⇒ `meta_source=="default"` 且 `missing` 点名三份 | 缺文件却仍报 repo ⇒ 红（**这条就是 S5 的核心红法**） |
| ④ | ① 与 ② 的 **`perf` 逐位相同**（同一份真值、不同来源根 ⇒ 语义不变） | 换根就改读数 ⇒ 说明路径换了口径 |
| ⑤ | `tiers_env == "testnet_unverified"`（U-3：testnet 档位未验证，不许冒充 live） | 标成 live/空 ⇒ 红 |
| ⑥ | `加密元数据新鲜度.py`：真快照 rc=0；把 `generated_at` 改成 200 天前 ⇒ rc=1 | 判据不会红 ⇒ 它就是假绿工具 |

**不连真库**：临时 DuckLake（1 只标的 × 60 根 1d）+ 内联策略；两个真值目录用
`ADATA_CRYPTO_META_REPO` / `ADATA_CRYPTO_META_WS` 指到临时目录（**只用测试口径，不改
生产路径**，与 `ADATA_RUNS_ROOT` 同款理由）。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

_HERE = Path(__file__).resolve()
_APPS = _HERE.parents[2]                                   # <仓根>/apps（不写盘符）
ROOT = _APPS.parent
sys.path.insert(0, str(_APPS))
sys.path.insert(0, str(ROOT / "scripts" / "v2"))

import duckdb  # noqa: E402

from strategy import dblink  # noqa: E402
from strategy import pipeline as _pl  # noqa: E402

PASS = FAIL = 0
TMP = Path(tempfile.mkdtemp(prefix="_adata_metaprov_"))
NDAYS = 60
SYM = "MPUSDT"
SNAP = ROOT / "scripts" / "v2" / "元数据" / "crypto"   # 仓内快照（B6 新增，进版本控制）
FRESH = ROOT / "scripts" / "v2" / "质检" / "加密元数据新鲜度.py"
META_FILES = ("mmr_tiers_binance.json", "symbol_filters.json", "leverage_brackets.json")

KLINE_DDL = """
CREATE TABLE IF NOT EXISTS kline (
    symbol VARCHAR, freq VARCHAR, ts TIMESTAMP,
    open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE,
    volume DOUBLE, quote_volume DOUBLE, trades BIGINT,
    taker_buy_volume DOUBLE, taker_buy_quote_volume DOUBLE,
    source VARCHAR)
"""

STRAT_SRC = r'''
CONFIG = {
    "name": "meta_prov_probe",
    "market": "crypto",
    "freq": "day",
    "bars": "crypto:1d",
    "universe": ["crypto:MPUSDT"],
    "period": ["20260101", "20260401"],
    "no_funding": True,
}

REQUIRES = {"fields": []}


def signals(ctx):
    sql = """
    SELECT ts_code, time,
           CASE WHEN (row_number() OVER (PARTITION BY ts_code ORDER BY time) / 10) % 2 = 0
                THEN 1 ELSE -1 END AS signal,
           0.5 AS frac
    FROM bars
    ORDER BY ts_code, time
    """
    return ctx.sql_signal(sql)
'''


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {str(detail)[:600]}")


def _make_lake(root: Path):
    import pandas as pd
    import lakedb

    root.mkdir(parents=True, exist_ok=True)
    cat, dat = root / "catalog.db", root / "data"
    for p in (cat,):
        if p.exists():
            p.unlink()
    if dat.exists():
        shutil.rmtree(dat)
    rows = []
    for i in range(NDAYS):
        ts = (pd.Timestamp("2026-01-01") + pd.Timedelta(days=i)).strftime("%Y-%m-%d 00:00:00")
        rows.append((SYM, "1d", ts, 100.0, 100.0, 100.0, 100.0,
                     1000.0, 100000.0, 10, 0.0, 0.0, "synthetic"))
    con = duckdb.connect()
    try:
        lakedb.lake_attach(con, "crypto", ro=False, create=True,
                           catalog_override=cat, data_override=dat)
        con.execute(KLINE_DDL)
        df = pd.DataFrame(rows, columns=[
            "symbol", "freq", "ts", "open", "high", "low", "close", "volume",
            "quote_volume", "trades", "taker_buy_volume", "taker_buy_quote_volume", "source"])
        con.register("_df", df)
        try:
            con.execute("INSERT INTO kline SELECT * FROM _df")
        finally:
            con.unregister("_df")
    finally:
        con.close()
    return cat, dat


def _patch_attach(cat: Path, dat: Path):
    real = dblink.attach_crypto

    def _fake(con, alias: str = "crypto", use: bool = False):
        import lakedb

        if not dblink._attached(con, alias):
            lakedb.lake_attach(con, "crypto", alias=alias, ro=True,
                               catalog_override=cat, data_override=dat)
        if use:
            con.execute(f"USE {alias}")
        return alias

    dblink.attach_crypto = _fake
    return real


def _run(tag: str, strategy: Path) -> dict:
    out = TMP / tag
    res = _pl.run_backtest_pipeline({
        "strategy": str(strategy),
        "out_dir": str(out),
        "report_root": str(TMP / "reports"),
        "period": ("20260101", "20260131"),
    })
    rd = Path(res.get("run_dir") or "")
    m = json.loads((rd / "metrics.json").read_text(encoding="utf-8"))
    return {"metrics": m, "meta": m.get("crypto_meta") or {}, "perf": m.get("perf") or {}}


def _snap_copy(dst: Path) -> Path:
    """把仓内真值快照拷到临时目录（模拟"另一个环境里的仓内快照"）。"""
    dst.mkdir(parents=True, exist_ok=True)
    for n in META_FILES:
        shutil.copy2(SNAP / n, dst / n)
    return dst


def _run_with_env(tag: str, strategy: Path, repo: Path, ws: Path) -> dict:
    old = {k: os.environ.get(k) for k in ("ADATA_CRYPTO_META_REPO", "ADATA_CRYPTO_META_WS")}
    os.environ["ADATA_CRYPTO_META_REPO"] = str(repo)
    os.environ["ADATA_CRYPTO_META_WS"] = str(ws)
    try:
        return _run(tag, strategy)
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def main() -> int:
    if not all((SNAP / n).exists() for n in META_FILES):
        print(f"[FATAL] 仓内真值快照不齐：{SNAP} —— B6 未落地，本判据无从谈起")
        return 2
    cat, dat = _make_lake(TMP / "lake")
    strat = TMP / "mp.py"
    strat.write_text(STRAT_SRC, encoding="utf-8")
    repo_ok = _snap_copy(TMP / "repo_ok")
    empty = TMP / "empty"
    empty.mkdir()
    real = _patch_attach(cat, dat)
    try:
        # ─────────────────── ① 仓内在、报告不在（= 新 clone 现场）
        print("== ① 仓内快照在、报告\\元数据\\ 不在（模拟新 clone）⇒ meta_source=repo ==")
        r_repo = _run_with_env("repo", strat, repo_ok, empty / "nope")
        meta_repo = r_repo["meta"]
        print(f"   crypto_meta = {json.dumps(meta_repo, ensure_ascii=False)}")
        ok("① meta_source == 'repo'", meta_repo.get("meta_source") == "repo",
           meta_repo.get("meta_source"))
        ok("① used == 三份齐", set(meta_repo.get("used") or []) == set(META_FILES),
           meta_repo.get("used"))
        ok("① roots 全是 repo", set((meta_repo.get("roots") or {}).values()) == {"repo"},
           meta_repo.get("roots"))
        ok("① missing 为空（没缺）", not (meta_repo.get("missing") or []),
           meta_repo.get("missing"))
        ok("① tiers_env == 'testnet_unverified'（U-3：testnet 未验证，不许冒充 live）",
           meta_repo.get("tiers_env") == "testnet_unverified", meta_repo.get("tiers_env"))

        # ─────────────────── ② 只有 legacy 在（= 引入 B6 之前的形态）
        print("\n== ② 只有 报告\\元数据\\ 在（legacy）⇒ meta_source=workspace ==")
        r_ws = _run_with_env("ws", strat, empty, repo_ok)
        meta_ws = r_ws["meta"]
        print(f"   crypto_meta = {json.dumps(meta_ws, ensure_ascii=False)}")
        ok("② meta_source == 'workspace'", meta_ws.get("meta_source") == "workspace",
           meta_ws.get("meta_source"))
        ok("② roots 全是 workspace", set((meta_ws.get("roots") or {}).values()) == {"workspace"},
           meta_ws.get("roots"))

        # ─────────────────── ④ 换来源根不改读数（语义不变）
        print("\n== ④ repo 与 workspace 两个根 ⇒ perf 必须逐位相同（语义不变）==")
        d = {k: (r_repo["perf"].get(k), r_ws["perf"].get(k))
             for k in set(r_repo["perf"]) | set(r_ws["perf"])
             if r_repo["perf"].get(k) != r_ws["perf"].get(k)}
        ok("④ perf 逐位相同", not d, d)

        # ─────────────────── ③ 两边都没有 ⇒ default（这条是 S5 的核心红法）
        print("\n== ③ 两边都没有 ⇒ meta_source=default 且 missing 点名三份 ==")
        r_def = _run_with_env("def", strat, empty, empty)
        meta_def = r_def["meta"]
        print(f"   crypto_meta = {json.dumps(meta_def, ensure_ascii=False)}")
        ok("③ meta_source == 'default'（红法：删仓内快照 ⇒ 这里就不该是 repo）",
           meta_def.get("meta_source") == "default", meta_def.get("meta_source"))
        ok("③ missing 点名三份", set(meta_def.get("missing") or []) == set(META_FILES),
           meta_def.get("missing"))
        ok("③ used 为空（一份都没用上）", not (meta_def.get("used") or []),
           meta_def.get("used"))
        ok("③ 与 repo 形态是**不同**的 meta_source（判据能区分「有真值」与「退回缺省」）",
           meta_def.get("meta_source") != meta_repo.get("meta_source"),
           (meta_def.get("meta_source"), meta_repo.get("meta_source")))
        # 读数有没有真的变：如实报告（合成夹具上未必触发强平/取整，不硬断言）
        same = r_def["perf"] == r_repo["perf"]
        print(f"   （参考）default 与 repo 的 perf {'相同' if same else '不同'}"
              f" —— 合成夹具上未必触发强平/取整差异；真实环境下实测差 ~3%（PLAN §3.2 S5）")

        # ─────────────────── ⑥ 新鲜度判据能变红
        print("\n== ⑥ 加密元数据新鲜度.py：真快照 rc=0 / 造 200 天前 ⇒ rc=1 ==")
        r0 = subprocess.run([sys.executable, str(FRESH), "--json"],
                            capture_output=True, text=True, encoding="utf-8",
                            errors="replace")
        ok("⑥ 真快照 rc=0", r0.returncode == 0, (r0.returncode, r0.stdout[-200:]))
        bad = TMP / "stale"
        bad.mkdir(exist_ok=True)
        for n in META_FILES:
            doc = json.loads((SNAP / n).read_text(encoding="utf-8"))
            doc["_meta"]["generated_at"] = "2026-01-01T00:00:00+0800"   # 造 200+ 天前
            (bad / n).write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        r1 = subprocess.run([sys.executable, str(FRESH), "--json", "--dir", str(bad)],
                            capture_output=True, text=True, encoding="utf-8",
                            errors="replace")
        ok("⑥ 造 200 天前 ⇒ rc=1（判据真的会红）", r1.returncode == 1,
           (r1.returncode, r1.stdout[-300:]))
        ok("⑥ 红的时候点名了文件（不是只说「红了」）",
           bool((json.loads(r1.stdout or "{}").get("data") or {}).get("failed")),
           (r1.stdout or "")[-300:])
        r2 = subprocess.run([sys.executable, str(FRESH), "--json", "--dir", str(bad),
                             "--now", "2026-06-01"], capture_output=True, text=True,
                            encoding="utf-8", errors="replace")
        ok("⑥ 把「今天」拨回 2026-06-01 ⇒ 同一份数据 rc=0（年龄是可参数化的，判据不靠天数巧合）",
           r2.returncode == 0, (r2.returncode, r2.stdout[-300:]))
    finally:
        dblink.attach_crypto = real

    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    print(f"（夹具目录 {TMP}，`_adata_` 前缀可整体清理）")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
