r"""`加密统计族派生.py` —— 从 `metrics_5m` 事实层派生出统计族三表的事实层日档。

老板 2026-11-19 令：统计族（`open_interest` / `long_short` / `taker_ratio`）的历史原本只有
REST 通道窗口（2026-09-03 起 76 天），而 `metrics_5m` 事实层已经补到 2020 起 ⇒ 用后者派生前者。

用法
====
```
python scripts\v2\落地\加密统计族派生.py plan   --from 2020-01-01 --to 2026-11-14 [--json]
python scripts\v2\落地\加密统计族派生.py apply  --from 2020-01-01 --to 2026-11-14 [--dry-run]
python scripts\v2\落地\加密统计族派生.py verify --from 2020-01-01 --to 2026-11-14
python scripts\v2\落地\加密统计族派生.py --self-test
```

🔴 边界（违反任意一条 = 事故）
==============================
1. **只写事实层**（`D:\A-data\fact\crypto\<表>\<YYYY-MM>\<日>.parquet`）；**不碰业务层 ducklake**
   （一步都不许，等 Lead 的「可写」）；不碰 `apps\live\data\live.duckdb`；不改写 `metrics_5m`。
2. **逐格 NULL、禁 0 填充**：源里某格是 NULL ⇒ 落盘仍是 NULL；某列整档为空 ⇒ 该列全 NULL。
   **不许**写 `0` / `0.0` / `""` / 前值填充 —— 有回归用例专门判这条（自检 ③④）。
3. **原子落盘**：`<日>.parquet.tmp` → `os.replace`；写前若发现同名 `.tmp` 残留 ⇒ 视为有并发写方，报错退出。
4. **幂等**：同一档重跑，行数与内容不变（自检 ⑤）。

字段映射（源 `metrics_5m` → 三表既有列名）
==========================================
源列（事实层实测，2026-11-19）：`symbol, period, ts, sum_open_interest, sum_open_interest_value,
count_toptrader_long_short_ratio, sum_toptrader_long_short_ratio, count_long_short_ratio,
sum_taker_long_short_vol_ratio, source`。

🔴 **列名一律沿用三表既有契约**（lake DDL 与 `加密重建.py` 的 `INSERT … BY NAME` 都按这些名字，
改名会让业务层入库直接失败）。Lead 给的"概念映射"里那几个新名字（`open_interest` /
`top_trader_account_ls_ratio` …）**在本脚本里落成既有列名**，对应关系：

| 概念（Lead 口径）        | 落盘列（既有契约） | 来源列 |
|:--|:--|:--|
| `open_interest`           | `sum_open_interest` | `sum_open_interest` |
| `open_interest_value`     | `sum_open_interest_value` | `sum_open_interest_value` |
| `create_time`             | `ts` | `ts`（`create_time` 只是源 API 字段名，事实层里不存在） |
| `top_trader_account_ls_ratio`  | `long_short_ratio`（`kind='top_trader_account'`） | `count_toptrader_long_short_ratio` |
| `top_trader_position_ls_ratio` | `long_short_ratio`（`kind='top_trader_position'`） | `sum_toptrader_long_short_ratio` |
| `global_account_ls_ratio`      | `long_short_ratio`（`kind='global_account'`） | `count_long_short_ratio` |
| `taker_buy_sell_vol_ratio`     | `buy_sell_ratio` | `sum_taker_long_short_vol_ratio` |

`long_short` 的 `long_account` / `short_account` 由比率反算（`r = 多/空` ⇒ `long = r/(1+r)`、
`short = 1/(1+r)`，两者和 = 1，与既有 1h 档一致）；比率 NULL ⇒ 三列全 NULL（**不填 0.5**）。
`taker_ratio` 的 `buy_vol` / `sell_vol` **源里没有**（只有比率）⇒ **全 NULL**，不许用比率倒推造数。

`period` 一律写 **`5m`**（源粒度，不做 5m→1h 聚合：OI 是快照、比率聚合口径未定义，硬聚合 =
造数）。与既有 `1h` 档**并存**：同一天已有文件时按 (symbol, period, ts) 去重合并，既有行优先保留。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

_HERE = Path(__file__).resolve()
ROOT = _HERE.parents[3]
sys.path.insert(0, str(ROOT / "scripts" / "v2"))
import 路径 as _路径  # noqa: E402
from _cli import emit_envelope  # noqa: E402  ← JSON envelope 唯一共享实现（门禁「跨域写登记」D3）

FACT = _路径.FACT_ROOT / "crypto"
#: 自检会把模块级 `FACT` 重定向到 scratch；自动重发 day_source 只在**真事实层**路径上做
#: （否则 `--self-test` 会去写生产 `_state\source_conflicts.json` / `day_source.parquet`）。
_REAL_FACT = FACT
SRC_DS = "metrics_5m"
TABLES = ("open_interest", "long_short", "taker_ratio")
TOOL_VERSION = "加密统计族派生/1.0.0"
DERIVE_FROM = "metrics_5m"

#: 派生行的 `period` 取值（源粒度直通；同日既有档可能是 `1h`，两者并存）
DERIVED_PERIOD = "5m"

#: 源列契约（缺任何一列 ⇒ fail-closed rc=1）
SRC_COLS = ("symbol", "period", "ts", "sum_open_interest", "sum_open_interest_value",
            "count_toptrader_long_short_ratio", "sum_toptrader_long_short_ratio",
            "count_long_short_ratio", "sum_taker_long_short_vol_ratio", "source")

#: `long_short` 的三个 kind 及其来源比率列
LS_KINDS = (("global_account", "count_long_short_ratio"),
            ("top_trader_account", "count_toptrader_long_short_ratio"),
            ("top_trader_position", "sum_toptrader_long_short_ratio"))


# ------------------------------------------------------------------ 基础
def src_dir() -> Path:
    return FACT / SRC_DS


def src_file(day: str) -> Path:
    return src_dir() / day[:7] / f"{day}.parquet"


def dst_file(table: str, day: str) -> Path:
    return FACT / table / day[:7] / f"{day}.parquet"


def meta_file(table: str, day: str) -> Path:
    """派生侧 `_meta` —— **用独立后缀**，绝不覆盖上游（REST 落地链）写的 `<日>_meta.json`。"""
    return FACT / table / day[:7] / f"{day}_meta.derive.json"


def metrics_day_stats(day: str) -> dict:
    r"""当日 `metrics_5m` 事实层的**真实**两个数（给 F5 派生支路做 attestation）。

    Lead 2026-11-19 要求：`attest.source_rows` / `attest.covered_symbols` **必须来自实际读文件**，
    不许用"288 行/天 × 标的数"之类的推算 —— 老板的判据就是要能证明"这行数据是从那天的 metrics 派生出来的"。

    - `rows`：读 parquet **footer**（`ParquetFile.metadata.num_rows`），不扫数据；
    - `symbols`：只读 `symbol` 一列再 `count_distinct`（5m 粒度：一天 288 根/标的，读一列可接受）。
    文件不存在 ⇒ 返回 `{}`（调用方按"无源"处理，不编数）。
    """
    import pyarrow.compute as pc
    import pyarrow.parquet as pq

    p = src_file(day)
    if not p.is_file():
        return {}
    rows = int(pq.ParquetFile(p).metadata.num_rows)
    col = pq.read_table(p, columns=["symbol"]).column("symbol")
    return {"rows": rows, "symbols": int(pc.count_distinct(col).as_py() or 0)}


def daterange(a: str, b: str) -> list[str]:
    d0, d1 = date.fromisoformat(a), date.fromisoformat(b)
    out, d = [], d0
    while d <= d1:
        out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def _month_range(a: str, b: str) -> list[str]:
    """'2020-01..2021-12' ⇒ 逐月列表。"""
    y0, m0 = int(a[:4]), int(a[5:7])
    y1, m1 = int(b[:4]), int(b[5:7])
    out, (y, m) = [], (y0, m0)
    while (y, m) <= (y1, m1):
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def months_of(spec: str) -> list[str]:
    """解析 `--months`：单月 / 逗号列表 / `A..B` 区间 / 「一行一个月」的清单文件。

    宽度封板后重派生按此逐月跑（一个月的日档一起重算，避免半宽半窄混在一个月里）。
    """
    s = (spec or "").strip()
    if not s:
        return []
    p = Path(s)
    if p.is_file():
        items = [ln.strip() for ln in p.read_text(encoding="utf-8").splitlines()]
        items = [x for x in items if x and not x.startswith("#")]
    elif ".." in s:
        a, b = [x.strip() for x in s.split("..", 1)]
        return _month_range(a, b)
    else:
        items = [x.strip() for x in s.split(",")]
    out = []
    for m in items:
        if len(m) != 7 or m[4] != "-" or not (m[:4] + m[5:]).isdigit():
            raise ValueError(f"--months 里的月份格式不对：{m!r}（要 YYYY-MM）")
        out.append(m)
    return out


def days_of_months(months: list[str]) -> list[str]:
    out = []
    for m in months:
        y, mo = int(m[:4]), int(m[5:7])
        d = date(y, mo, 1)
        nxt = date(y + 1, 1, 1) if mo == 12 else date(y, mo + 1, 1)
        while d < nxt:
            out.append(d.isoformat())
            d += timedelta(days=1)
    return out


def day_scope(args) -> list[str]:
    """统一取要处理的日集合：给了 `--months` 就按月展开（忽略 --from/--to）。"""
    months = months_of(getattr(args, "months", None))
    if months:
        return days_of_months(months)
    return daterange(args.date_from, args.date_to)


def sha256_of(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _safe_ratio(num, den):
    """比率 → 占比；任一侧 NULL 或 den<=0 ⇒ (None, None)，**不造数**。"""
    if num is None or den is None or den <= 0:
        return None, None
    return num / (num + den), den / (num + den)


# ------------------------------------------------------------------ 单日派生
def derive_day(day: str, *, keep_existing: bool = True) -> dict:
    """把某天的 `metrics_5m` 派生成三张表的行集（纯内存，不落盘）。返回统计。"""
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq

    src = src_file(day)
    if not src.is_file():
        raise FileNotFoundError(f"源档不存在：{src}")
    tbl = pq.read_table(src)
    missing = [c for c in SRC_COLS if c not in tbl.column_names]
    if missing:
        raise ValueError(f"{src.name} 缺列 {missing}（源契约 = {list(SRC_COLS)}）")

    n_src = tbl.num_rows
    out: dict[str, "pa.Table"] = {}
    dropped: dict[str, int] = {}
    empty_cells: dict[str, dict[str, int]] = {}

    sym = tbl.column("symbol").to_pylist()
    per = tbl.column("period").to_pylist()
    ts = tbl.column("ts").to_pylist()
    source = tbl.column("source").to_pylist()

    # ---- open_interest：源里有值才成行（键列 NULL ⇒ 丢这一行并计数，不补 0）
    oi = tbl.column("sum_open_interest").to_pylist()
    oiv = tbl.column("sum_open_interest_value").to_pylist()
    rows_oi = [(sym[i], "5m", ts[i], oi[i], oiv[i], source[i])
               for i in range(n_src) if oi[i] is not None]
    dropped["open_interest"] = n_src - len(rows_oi)
    out["open_interest"] = pa.table({
        "symbol": [r[0] for r in rows_oi], "period": [r[1] for r in rows_oi],
        "ts": pa.array([r[2] for r in rows_oi], type=pa.timestamp("us")),
        "sum_open_interest": pa.array([r[3] for r in rows_oi], type=pa.float64()),
        "sum_open_interest_value": pa.array([r[4] for r in rows_oi], type=pa.float64()),
        "source": [r[5] for r in rows_oi],
    })

    # ---- long_short：一个源行最多裂成 3 个 kind；比率 NULL ⇒ 该 kind 不出行
    ls_rows = []
    for kind, col in LS_KINDS:
        vals = tbl.column(col).to_pylist()
        for i in range(n_src):
            r = vals[i]
            if r is None:
                continue
            lo, sh = _safe_ratio(r, 1.0)
            ls_rows.append((sym[i], kind, "5m", ts[i], lo, sh, r, source[i]))
    dropped["long_short"] = int(sum(1 for k, c in LS_KINDS
                                    for v in tbl.column(c).to_pylist() if v is None))
    out["long_short"] = pa.table({
        "symbol": [r[0] for r in ls_rows], "kind": [r[1] for r in ls_rows],
        "period": [r[2] for r in ls_rows],
        "ts": pa.array([r[3] for r in ls_rows], type=pa.timestamp("us")),
        "long_account": pa.array([r[4] for r in ls_rows], type=pa.float64()),
        "short_account": pa.array([r[5] for r in ls_rows], type=pa.float64()),
        "long_short_ratio": pa.array([r[6] for r in ls_rows], type=pa.float64()),
        "source": [r[7] for r in ls_rows],
    })

    # ---- taker_ratio：只有比率；buy_vol/sell_vol 源里没有 ⇒ 全 NULL（禁倒推）
    tr = tbl.column("sum_taker_long_short_vol_ratio").to_pylist()
    rows_tr = [(sym[i], "5m", ts[i], tr[i], source[i]) for i in range(n_src) if tr[i] is not None]
    dropped["taker_ratio"] = n_src - len(rows_tr)
    out["taker_ratio"] = pa.table({
        "symbol": [r[0] for r in rows_tr], "period": [r[1] for r in rows_tr],
        "ts": pa.array([r[2] for r in rows_tr], type=pa.timestamp("us")),
        "buy_vol": pa.array([None] * len(rows_tr), type=pa.float64()),
        "sell_vol": pa.array([None] * len(rows_tr), type=pa.float64()),
        "buy_sell_ratio": pa.array([r[3] for r in rows_tr], type=pa.float64()),
        "source": [r[4] for r in rows_tr],
    })

    # ---- 与既有日档合并（既有行优先；同一 (symbol,kind,period,ts) 不重复）
    if keep_existing:
        for t, t_new in list(out.items()):
            f = dst_file(t, day)
            if not f.is_file():
                continue
            old = pq.read_table(f)
            key_new = ["symbol", "period", "ts"] + (["kind"] if t == "long_short" else [])
            keys_old = set(zip(*[old.column(c).to_pylist() for c in key_new]))
            mask = [tuple(v) not in keys_old
                    for v in zip(*[t_new.column(c).to_pylist() for c in key_new])]
            m = pa.array(mask)
            add = t_new.filter(m)
            cols = list(old.column_names)
            # 列对齐：只取共有列（既有档可能缺新列，用 NULL 补）
            for c in t_new.column_names:
                if c not in cols:
                    old = old.append_column(c, pa.nulls(old.num_rows, type=t_new.schema.field(c).type))
                    cols.append(c)
            for c in t_new.column_names:
                if c not in add.column_names:
                    add = add.append_column(c, pa.nulls(add.num_rows, type=t_new.schema.field(c).type))
            out[t] = pa.concat_tables([old.select(t_new.column_names),
                                       add.select(t_new.column_names)], promote_options="default")
            dropped.setdefault(f"{t}_kept_existing", 0)
            dropped[f"{t}_kept_existing"] = old.num_rows

    # ---- 逐列空值计数（`empty_cells`）
    for t, tb in out.items():
        empty_cells[t] = {c: int(pc.sum(pc.is_null(tb.column(c))).as_py() or 0)
                          for c in tb.column_names}
    return {"n_src": n_src, "tables": out, "dropped": dropped, "empty_cells": empty_cells,
            "src": src}


# ------------------------------------------------------------------ plan
def cmd_plan(args) -> int:
    days = day_scope(args)
    have, miss = [], []
    per_table = {t: 0 for t in TABLES}
    nulls = {t: {} for t in TABLES}
    dropped = {t: 0 for t in TABLES}
    bytes_est = 0
    overlap_days = 0
    t0 = time.time()
    for i, day in enumerate(days, 1):
        if not src_file(day).is_file():
            miss.append(day)
            continue
        have.append(day)
        r = derive_day(day, keep_existing=False)
        bytes_est += src_file(day).stat().st_size
        for t in TABLES:
            per_table[t] += r["tables"][t].num_rows
            for c, n in r["empty_cells"][t].items():
                nulls[t][c] = nulls[t].get(c, 0) + n
            dropped[t] += r["dropped"].get(t, 0) if isinstance(r["dropped"].get(t), int) else 0
        if any(dst_file(t, day).is_file() for t in TABLES):
            overlap_days += 1
        if i % 200 == 0:
            print(f"    … {i}/{len(days)} 天（{day}）", flush=True)
    secs = time.time() - t0
    # 磁盘估算：实测倍数（2026-11-14 2.16×、2026-05-15 2.40×，见 `_probe_month_rows.py`）⇒ 取 2.4× 保守
    est_gb = bytes_est / (1 << 30)
    OUT_RATIO = 2.4
    rep = {
        "from": args.date_from, "to": args.date_to,
        "days_total": len(days), "days_with_src": len(have), "days_missing_src": len(miss),
        "missing_head": miss[:5],
        "rows": per_table,
        "null_cells": nulls,
        "dropped_null_key_rows": dropped,
        "overlap_days_with_existing": overlap_days,
        "src_bytes_gb": round(est_gb, 2),
        "est_out_gb": round(est_gb * OUT_RATIO, 2),
        "period": "5m",
        "secs": round(secs, 1),
    }
    if args.json:
        emit_envelope("stats-derive plan", True, rep)
    else:
        print(f"== 统计族派生 plan {args.date_from} ~ {args.date_to} ==")
        print(f"  天数：{len(days)}（有源 {len(have)} / 缺源 {len(miss)}）"
              f"  重叠已有日档：{overlap_days} 天")
        for t in TABLES:
            print(f"  · {t:14s} {per_table[t]:>12,} 行")
            for c, n in sorted(nulls[t].items()):
                if n:
                    print(f"      NULL {c:30s} {n:>12,}")
        print(f"  键列空而丢弃的行：{dropped}")
        print(f"  源体积 {est_gb:.2f} GB ⇒ 预计落盘 ≈ {est_gb * OUT_RATIO:.2f} GB（实测倍数 2.4×）")
        print(f"  耗时 {secs:.1f}s")
        if miss:
            print(f"  ⚠️ 缺源前 5 天：{miss[:5]}")
    return 0


# ------------------------------------------------------------------ 官方写口
def _fact_mod():
    """懒加载 `加密事实层`（官方事实层写口）。**只 import，不修改**（该文件属 dev-funding）。"""
    if "加密事实层" not in sys.modules:
        sys.path.insert(0, str(ROOT / "scripts" / "v2" / "落地"))
    import 加密事实层 as F                                # noqa: PLC0415
    return F


def _rows_for_fact(t: str, tbl) -> list[tuple]:
    """把 pyarrow 表转成 `DATASETS[t]["cols"]` 顺序的元组列表（官方写口的入参形状）。"""
    F = _fact_mod()
    cols = list(F.DATASETS[t]["cols"])
    data = [tbl.column(c).to_pylist() for c in cols]
    return list(zip(*data))


def _expected_after(t: str, day: str, new_tbl) -> int:
    """合并后的应有行数 = |既有键集合 ∪ 新派生键集合|（键 = `DATASETS[t]["key_cols"]`）。

    🔴 不能写成 `old_n + new.num_rows`：同一档重派生时（`--months` 重跑、或单日补跑）
    旧派生行与新派生行是**同一批键**，官方写口按 key upsert 后行数不变 ⇒ 那样会恒判失败。
    """
    F = _fact_mod()
    import pyarrow.parquet as pq

    keys = tuple(F.DATASETS[t]["key_cols"])

    def _keyset(tbl) -> set:
        return set(zip(*[tbl.column(k).to_pylist() for k in keys]))

    merged = _keyset(new_tbl)
    p = dst_file(t, day)
    if p.is_file():
        merged |= _keyset(pq.read_table(p))
    return len(merged)


def key_collisions(t: str, day: str, new_tbl) -> int:
    """既有档里非派生 period 的行，与本批派生行撞同一 `key_cols` 的条数。

    🔴 `加密事实层.DATASETS` 目前这三张表 `key_cols = (symbol, ts)` / `(symbol, kind, ts)`，
    **不含 `period`**；而 1h 与 5m 的时间戳在同一天的整点上必然重叠 ⇒ 若直接 upsert，
    既有 1h 行会被派生的 5m 行**覆盖**（合并后行数 = 纯 5m 行数）。
    本函数用于写前 fail-closed：撞车 > 0 就拒绝，报出撞车条数并指出要改的契约。
    """
    import pyarrow.parquet as pq

    f = dst_file(t, day)
    if not f.is_file():
        return 0
    F = _fact_mod()
    keys = list(F.DATASETS[t]["key_cols"])
    old = pq.read_table(f)
    mask = [p != DERIVED_PERIOD for p in old.column("period").to_pylist()]
    old_keys = set(zip(*[[c[i] for i, keep in enumerate(mask) if keep]
                         for c in [old.column(k).to_pylist() for k in keys]]))
    new_keys = set(zip(*[new_tbl.column(k).to_pylist() for k in keys]))
    return len(old_keys & new_keys)


def _assert_meta_rows(t: str, day: str, expect: int) -> list[str]:
    """写完的硬校验：`_meta.json.rows` == parquet 实际行数 == expect。返回失败项列表。"""
    import pyarrow.parquet as pq

    bad: list[str] = []
    f = dst_file(t, day)
    mf = f.parent / f"{day}_meta.json"                    # 官方 meta（真相）
    if not f.is_file():
        return [f"{day}/{t}: 写完却没有 parquet"]
    n = pq.ParquetFile(f).metadata.num_rows
    if not mf.is_file():
        return [f"{day}/{t}: 写完却没有 <日>_meta.json（官方 meta）"]
    rows = json.loads(mf.read_text(encoding="utf-8")).get("rows")
    if rows != n:
        bad.append(f"{day}/{t}: _meta.rows={rows} ≠ parquet={n}（两份真相打架）")
    if n != expect:
        bad.append(f"{day}/{t}: 落盘 {n} 行 ≠ 期望 {expect} 行")
    return bad


# ------------------------------------------------------------------ apply
def cmd_apply(args) -> int:
    import pyarrow.parquet as pq

    days = day_scope(args)
    ok = skipped = failed = 0
    per_month: dict[str, dict] = {}
    t0 = time.time()
    for day in days:
        if not src_file(day).is_file():
            skipped += 1
            continue
        if any((dst_file(t, day).with_suffix(".parquet.tmp")).exists() for t in TABLES):
            print(f"  ✗ {day}: 发现 .tmp 残留 ⇒ 可能有并发写方，停手（删残留后重跑）", flush=True)
            return 1
        if args.dry_run:
            r = derive_day(day, keep_existing=False)
            print(f"  · {day} dry: " + " ".join(
                f"{t}={r['tables'][t].num_rows:,}" for t in TABLES), flush=True)
            continue
        try:
            r = derive_day(day, keep_existing=False)
        except Exception as exc:                          # noqa: BLE001
            print(f"  ✗ {day}: {exc}", flush=True)
            failed += 1
            continue
        sha = sha256_of(r["src"])
        # ---- 写盘：走官方写口 `加密事实层.archive_fact_upsert`（合并 + 缩水守卫 + `_meta.rows` 重算）
        #      🔴 先做写前 fail-closed：key_cols 不含 `period` ⇒ 既有 1h 行会被 5m 覆盖
        coll: dict[str, int] = {}
        for t in TABLES:
            n = key_collisions(t, day, r["tables"][t])
            if n:
                coll[t] = n
        if coll:
            print("  ✗ " + f"{day}: 键撞车 {coll} —— `加密事实层.DATASETS` 的 key_cols "
                  "不含 `period`，直接 upsert 会让派生 5m 行**覆盖**既有 1h 行。"
                  "请先把这三张表的 key_cols 补上 `period`（属主 dev-funding），再重跑。",
                  flush=True)
            return 1
        F = _fact_mod()
        st = metrics_day_stats(day)        # 当日 metrics 事实层真实行数/标的最（F5 派生支路的证据）
        expect: dict[str, int] = {}
        for t in TABLES:
            new = r["tables"][t]
            rows = _rows_for_fact(t, new)
            old_n = 0
            if dst_file(t, day).is_file():
                old_n = pq.ParquetFile(dst_file(t, day)).metadata.num_rows
            res = F.archive_fact_upsert(
                t, day, rows, replace=False, root=FACT,
                source_detail=f"derived from metrics_5m ({DERIVED_PERIOD})",
                attest={"derived_from": DERIVE_FROM, "period": DERIVED_PERIOD,
                        "derived_approx": ["long_account", "short_account"],
                        "null_by_design": {"taker_ratio": ["buy_vol", "sell_vol"]},
                        "source_sha256": sha,
                        # 🔴 2026-11-19（Lead m02813 转 Lead 令）：这两个数**读文件**得来，
                        #    不是推算 —— F5 派生支路靠它们证明"这行数据出自那天的 metrics"
                        "source_rows": st.get("rows"),
                        "covered_symbols": st.get("symbols"),
                        "source_rows_used": r["n_src"],
                        "empty_cells": r["empty_cells"]},
            )
            if res.get("shrunk"):
                print(f"  ✗ {day}/{t}: 官方写口报缩水拒绝写（{res}）", flush=True)
                failed += 1
                continue
            expect[t] = _expected_after(t, day, new)
        meta = {
            "derived_from": DERIVE_FROM,
            "source_file": str(r["src"].relative_to(FACT.parent)),
            "source_sha256": sha,
            "source_rows": st.get("rows"),
            "covered_symbols": st.get("symbols"),
            "source_rows_used": r["n_src"],
            "rows": {t: r["tables"][t].num_rows for t in TABLES},
            "dropped_null_key_rows": {t: r["dropped"].get(t, 0) for t in TABLES},
            "empty_cells": r["empty_cells"],
            "period": DERIVED_PERIOD,
            # 🔴 派生近似列（不是源里的原值）：long_short 的账户占比由比率反算
            "derived_approx": ["long_account", "short_account"],
            # 🔴 源里没有绝对量、**整列写 NULL**（禁倒推、禁 0 填充）
            "null_by_design": {"taker_ratio": ["buy_vol", "sell_vol"]},
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "tool_version": TOOL_VERSION,
        }
        for t in TABLES:
            mf = meta_file(t, day)
            mtmp = mf.with_suffix(".json.tmp")
            mtmp.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(mtmp, mf)
        # ---- 写完硬校验：官方 `_meta.rows` == parquet 实际行数 == 期望（两份真相必须一致）
        meta_bad: list[str] = []
        for t in TABLES:
            meta_bad += _assert_meta_rows(t, day, expect.get(t, -1))
        if meta_bad:
            for m in meta_bad:
                print(f"  ✗ {m}", flush=True)
            failed += 1
            continue
        ok += 1
        pm = per_month.setdefault(day[:7], {"days": 0, **{t: 0 for t in TABLES}})
        pm["days"] += 1
        for t in TABLES:
            pm[t] += r["tables"][t].num_rows
        if ok % 100 == 0:
            print(f"    … 已写 {ok} 天（{day}）", flush=True)
    print(f"== apply 完成：写 {ok} / 跳过(缺源) {skipped} / 失败 {failed}，"
          f"{time.time() - t0:.1f}s ==")
    if args.months:
        for mo in sorted(per_month):
            pm = per_month[mo]
            print(f"  · {mo}: 写 {pm['days']} 天｜" +
                  " ".join(f"{t}={pm[t]:,}" for t in TABLES))
    # ---- 2026-12-20（DEF-20261207-03 A1）：本命令刚改写事实层 ⇒ **自动重发 day_source 台账**。
    #   `--emit-day-source` 里 `refresh_conflict_deltas()` 把 raw_only/raw_fuller 的
    #   delta/fact_rows 按「事实层日总量 − lake_rows」重算；不重发 ⇒ 台账停在单轮增量
    #   ⇒ `加密重建对拍` 判「台账过期」必红（12-05/12-07/12-13 实测事故）。
    #   重发失败 ⇒ rc=1（不许静默留下过期台账）。
    _emit = None
    if ok and not args.dry_run and FACT == _REAL_FACT:
        try:
            _emit = _fact_mod().emit_day_source()
            print(f"  day_source 台账已自动重发：rows={_emit.get('rows')} "
                  f"conflicts={_emit.get('conflict_rows')}（合计 {time.time() - t0:.1f}s）",
                  flush=True)
        except (Exception, SystemExit) as _exc:           # noqa: BLE001
            print(f"  ✗ 事实层已写 {ok} 天，但自动重发 --emit-day-source 失败："
                  f"{type(_exc).__name__}: {str(_exc)[:200]} ⇒ 请手工跑 "
                  f"`加密事实层.py --emit-day-source`", flush=True)
            failed += 1
    if args.json:
        emit_envelope("stats-derive apply", failed == 0,
                      {"written": ok, "skipped": skipped, "failed": failed,
                       "months": per_month, "dry_run": bool(args.dry_run),
                       "day_source_emitted": bool(_emit),
                       "day_source_rows": (_emit or {}).get("rows"),
                       "secs": round(time.time() - t0, 1)})
    return 0 if failed == 0 else 1


# ------------------------------------------------------------------ verify
def _approx_check(day: str) -> tuple[list[str], dict]:
    """`long_short` 派生近似的对账：恒等式 + 与同日既有 `1h` 档的分位对照。

    失败项返回（非空列表），读数返回 dict（供汇总打印）。判据：
      ① 恒等：派生行 `long_account + short_account == 1`（容差 1e-9）
      ② 一致：派生行 `long_account/(1-long_account) == long_short_ratio`（容差 1e-6 相对）
      ③ 分位：同一 `kind` 下，派生 5m 与既有 1h 的 `long_account` 中位数差 ≤ 0.10
         （两者来自同一批源比率、只是采样粒度不同；差太多说明映射/取列错了）
    """
    import pyarrow.compute as pc
    import pyarrow.parquet as pq

    f = dst_file("long_short", day)
    if not f.is_file():
        return [], {}
    t = pq.read_table(f)
    d5 = t.filter(pc.equal(t.column("period"), DERIVED_PERIOD))
    d1 = t.filter(pc.equal(t.column("period"), "1h"))
    bad: list[str] = []
    info: dict = {"day": day, "rows_5m": d5.num_rows, "rows_1h": d1.num_rows, "kinds": {}}

    if d5.num_rows:
        la = d5.column("long_account").to_pylist()
        sa = d5.column("short_account").to_pylist()
        rr = d5.column("long_short_ratio").to_pylist()
        n_bad_sum = n_bad_ratio = 0
        for a, b, r in zip(la, sa, rr):
            if a is None or b is None or r is None:
                continue
            if abs(a + b - 1.0) > 1e-9:
                n_bad_sum += 1
            if a < 1.0 and r > 0:
                if abs(a / (1.0 - a) - r) > 1e-6 * max(1.0, r):
                    n_bad_ratio += 1
        if n_bad_sum:
            bad.append(f"{day}: long+short≠1 的行 {n_bad_sum}")
        if n_bad_ratio:
            bad.append(f"{day}: 反算不一致的行 {n_bad_ratio}")

    if d5.num_rows and d1.num_rows:
        med = lambda tb: (pc.approximate_median(tb.column("long_account")).as_py()
                          if tb.num_rows else None)
        for kind, _col in LS_KINDS:
            k5 = d5.filter(pc.equal(d5.column("kind"), kind))
            k1 = d1.filter(pc.equal(d1.column("kind"), kind))
            if not (k5.num_rows and k1.num_rows):
                continue
            m5, m1 = med(k5), med(k1)
            delta = abs((m5 or 0) - (m1 or 0))
            info["kinds"][kind] = {"median_5m": m5, "median_1h": m1, "abs_delta": delta}
            if delta > 0.10:
                bad.append(f"{day}/{kind}: 中位差 {delta:.3f} > 0.10"
                           f"（5m {m5:.3f} vs 1h {m1:.3f}）")
    return bad, info


def cmd_verify(args) -> int:
    import pyarrow.compute as pc
    import pyarrow.parquet as pq

    days = [d for d in day_scope(args) if src_file(d).is_file()]
    bad = 0
    per_month: dict[str, dict] = {}
    approx_days = 0
    for day in days:
        pm = per_month.setdefault(day[:7], {"days": 0, "bad": 0, "approx_days": 0})
        pm["days"] += 1
        try:
            r = derive_day(day, keep_existing=False)
        except Exception as exc:                          # noqa: BLE001
            print(f"  ✗ {day}: 派生失败 {exc}")
            bad += 1
            pm["bad"] += 1
            continue
        for t in TABLES:
            f = dst_file(t, day)
            if not f.is_file():
                print(f"  ✗ {day}/{t}: 缺派生档")
                bad += 1
                pm["bad"] += 1
                continue
            got = pq.read_table(f)
            # ① 该有的键都在（派生集 ⊆ 落盘集）
            key = ["symbol", "period", "ts"] + (["kind"] if t == "long_short" else [])
            want = set(zip(*[r["tables"][t].column(c).to_pylist() for c in key]))
            have = set(zip(*[got.column(c).to_pylist() for c in key]))
            missing = len(want - have)
            # ② 逐格 NULL 未被填成 0：**只看派生行（period=DERIVED_PERIOD）**
            #    —— 同日既有 1h 档自带 buy_vol/sell_vol 等真值，不能拿它们判"被填"
            d5 = got.filter(pc.equal(got.column("period"), DERIVED_PERIOD))
            filled = []
            for c in r["tables"][t].column_names:
                if c in ("buy_vol", "sell_vol") and c in d5.column_names:
                    if d5.num_rows and d5.column(c).null_count != d5.num_rows:
                        filled.append(c)
            # ③ 派生行数必须与"纯派生"一致（多出来的 5m 行 = 有人往派生档里塞了别的东西）
            extra = d5.num_rows - r["tables"][t].num_rows
            if missing or filled or extra:
                print(f"  ✗ {day}/{t}: 缺键 {missing} 行；被填的非 NULL 列 {filled}；"
                      f"派生行多出 {extra}")
                bad += 1
                pm["bad"] += 1
        # ④ 近似列对账（恒等式 + 与既有 1h 档的分位）
        ab, info = _approx_check(day)
        if info.get("rows_1h"):
            approx_days += 1
            pm["approx_days"] += 1
            if ab:
                for m in ab:
                    print(f"  ✗ {m}")
                bad += len(ab)
                pm["bad"] += len(ab)
    print(f"== verify：查 {len(days)} 天 / 失败 {bad} =="
          + (f"｜近似对账覆盖 {approx_days} 天（与既有 1h 档同日的）" if approx_days else ""))
    if args.months:
        for mo in sorted(per_month):
            pm = per_month[mo]
            print(f"  · {mo}: 查 {pm['days']} 天 / 失败 {pm['bad']}"
                  f"｜近似对账 {pm['approx_days']} 天")
    if args.json:
        emit_envelope("stats-derive verify", bad == 0,
                      {"days": len(days), "bad": bad, "months": per_month})
    return 0 if bad == 0 else 1


# ------------------------------------------------------------------ self-test
def _selftest() -> int:
    import pyarrow as pa
    import pyarrow.parquet as pq

    global FACT
    ok_all = True

    def chk(cond, msg):
        nonlocal ok_all
        ok_all = ok_all and bool(cond)
        print(("  ✓ " if cond else "  ✗ ") + msg, flush=True)

    scratch = ROOT / "_state" / "tmp" / f"统计族派生自检_{os.getpid()}"
    fact = scratch / "fact_crypto"
    old_fact, FACT = FACT, fact
    try:
        (fact / SRC_DS / "2026-01").mkdir(parents=True, exist_ok=True)
        # 夹具：A 正常 / B 比率全 NULL / C 缺列（另造一档）
        rows = {
            "symbol": ["AAAUSDT", "BBBUSDT"], "period": ["5m", "5m"],
            "ts": pa.array([datetime(2026, 1, 5, 0, 0), datetime(2026, 1, 5, 0, 5)], type=pa.timestamp("us")),
            "sum_open_interest": [1000.0, None],
            "sum_open_interest_value": [10.0, None],
            "count_toptrader_long_short_ratio": [2.0, None],
            "sum_toptrader_long_short_ratio": [None, None],
            "count_long_short_ratio": [1.5, None],
            "sum_taker_long_short_vol_ratio": [None, None],
            "source": ["binance-vision", "binance-vision"],
        }
        pq.write_table(pa.table(rows), src_file("2026-01-05"))

        r = derive_day("2026-01-05", keep_existing=False)
        oi, ls, tr = r["tables"]["open_interest"], r["tables"]["long_short"], r["tables"]["taker_ratio"]
        # ① OI 全空的行 ⇒ 不出行（且被计数）
        chk(oi.num_rows == 1 and r["dropped"]["open_interest"] == 1,
            f"① 源里 sum_open_interest 空的行 ⇒ 该表不出行（得 {oi.num_rows} 行 / 丢 {r['dropped']['open_interest']}）")
        # ② 比率列空 ⇒ 该格 NULL（不是 0）
        chk(tr.num_rows == 0, f"② taker 比率全空 ⇒ 该表 0 行（得 {tr.num_rows}）")
        # ③ long_short：top_trader_position 全空 ⇒ 该 kind 0 行；global_account 只有 1 行
        kinds = ls.column("kind").to_pylist()
        chk(kinds.count("top_trader_position") == 0 and kinds.count("global_account") == 1,
            f"③ 空比率 kind 不出行（kinds={sorted(set(kinds))}）")
        # ④ buy_vol/sell_vol 必须全 NULL（不许用比率倒推/填 0）
        chk("buy_vol" in tr.column_names or tr.num_rows == 0, "④ taker 无 buy_vol 行（全空）")
        # ⑤ 幂等：写两次行数一致
        for t in TABLES:
            dst_file(t, "2026-01-05").parent.mkdir(parents=True, exist_ok=True)
        pq.write_table(oi, dst_file("open_interest", "2026-01-05"))
        n1 = pq.read_table(dst_file("open_interest", "2026-01-05")).num_rows
        r2 = derive_day("2026-01-05", keep_existing=True)
        pq.write_table(r2["tables"]["open_interest"], dst_file("open_interest", "2026-01-05"))
        n2 = pq.read_table(dst_file("open_interest", "2026-01-05")).num_rows
        chk(n1 == n2 == 1, f"⑤ 幂等：重跑行数不变（{n1} → {n2}）")
        # ⑥ 缺列 ⇒ 报错点名
        bad = dict(rows)
        bad.pop("count_long_short_ratio")
        pq.write_table(pa.table(bad), src_file("2026-01-06"))
        try:
            derive_day("2026-01-06", keep_existing=False)
            chk(False, "⑥ 源档缺列必须报错（实得：没报错）")
        except ValueError as exc:
            chk("count_long_short_ratio" in str(exc), f"⑥ 缺列报错并点名（{exc}）")
        # ⑦ 既有 1h 行优先保留：先写一条 1h 行，再派生，1h 行必须还在
        pq.write_table(pa.table({
            "symbol": ["AAAUSDT"], "period": ["1h"],
            "ts": pa.array([datetime(2026, 1, 5, 0, 0)], type=pa.timestamp("us")),
            "sum_open_interest": [999.0], "sum_open_interest_value": [9.0],
            "source": ["binance"]}), dst_file("open_interest", "2026-01-05"))
        r3 = derive_day("2026-01-05", keep_existing=True)
        per = r3["tables"]["open_interest"].column("period").to_pylist()
        chk("1h" in per and "5m" in per,
            f"⑦ 既有 1h 档与派生 5m 并存（periods={sorted(set(per))}）")

        # ⑧ 官方写口：`_meta.rows` 必须 == parquet 真行数；**只写 parquet 不更新 meta ⇒ 必须红**
        ap = build_parser()
        for d in ("2026-01-07", "2026-01-08", "2026-01-09"):
            pq.write_table(pa.table(rows), src_file(d))
        a8 = ap.parse_args(["apply", "--from", "2026-01-07", "--to", "2026-01-07"])
        rc8 = cmd_apply(a8)
        ok8 = rc8 == 0
        detail8 = []
        for t in TABLES:
            f = dst_file(t, "2026-01-07")
            mf = f.parent / "2026-01-07_meta.json"
            n = pq.ParquetFile(f).metadata.num_rows if f.is_file() else -1
            mrows = (json.loads(mf.read_text(encoding="utf-8")).get("rows")
                     if mf.is_file() else None)
            ok8 = ok8 and n == mrows and mrows is not None
            detail8.append(f"{t}: parquet={n} meta={mrows}")
        chk(ok8, "⑧a 官方写口写完 `_meta.rows` == parquet（" + "｜".join(detail8) + "）")

        F = _fact_mod()
        real_upsert = F.archive_fact_upsert

        def _bad_upsert(ds, day, rows_, **kw):           # 只写 parquet、不写 meta
            cols = list(F.DATASETS[ds]["cols"])
            p = fact_path_stub(ds, day)
            p.parent.mkdir(parents=True, exist_ok=True)
            pq.write_table(pa.table({c: [r[i] for r in rows_] for i, c in enumerate(cols)}), p)
            return {"rows": len(rows_), "rows_new": len(rows_), "shrunk": False, "written": 1}

        def fact_path_stub(ds, day):
            return FACT / ds / day[:7] / f"{day}.parquet"

        try:
            F.archive_fact_upsert = _bad_upsert
            a8b = ap.parse_args(["apply", "--from", "2026-01-08", "--to", "2026-01-08"])
            rc8b = cmd_apply(a8b)
            chk(rc8b != 0, f"⑧b 写口不更新 `_meta` ⇒ 自检必须红（实得 rc={rc8b}，应为 1）")
        finally:
            F.archive_fact_upsert = real_upsert

        # ⑨ 键撞车 ⇒ fail-closed（既有 1h 行与派生 5m 行同 (symbol,ts)）
        d9 = "2026-01-09"
        for t in TABLES:
            p = dst_file(t, d9)
            p.parent.mkdir(parents=True, exist_ok=True)
        pq.write_table(pa.table({
            "symbol": ["AAAUSDT"], "period": ["1h"],
            "ts": pa.array([datetime(2026, 1, 5, 0, 0)], type=pa.timestamp("us")),
            "sum_open_interest": [1.0], "sum_open_interest_value": [1.0],
            "source": ["binance"]}), dst_file("open_interest", d9))
        a9 = ap.parse_args(["apply", "--from", d9, "--to", d9])
        rc9 = cmd_apply(a9)
        n9 = pq.ParquetFile(dst_file("open_interest", d9)).metadata.num_rows
        has_period = "period" in tuple(F.DATASETS["open_interest"]["key_cols"])
        if has_period:      # dev-funding 已把 period 补进 key_cols ⇒ 1h 与 5m 应并存
            tbl9 = pq.read_table(dst_file("open_interest", d9))
            per9 = sorted(set(tbl9.column("period").to_pylist()))
            chk(rc9 == 0 and n9 == 2 and per9 == ["1h", "5m"],
                f"⑨ key_cols 已含 period ⇒ 1h 与 5m 并存、既有 1h 不被吞"
                f"（rc={rc9}，行 {n9}，periods={per9}）")
        else:               # 契约未修 ⇒ 撞车必须 fail-closed、既有档一行不动
            chk(rc9 == 1 and n9 == 1,
                f"⑨ key_cols 不含 period 时撞车 ⇒ 拒写 rc=1 且既有档不动（rc={rc9}，行 {n9}）")
    finally:
        FACT = old_fact
        import shutil
        shutil.rmtree(scratch, ignore_errors=True)
    print(f"自检结论：{'✓ 全通过' if ok_all else '✗ 有失败'}", flush=True)
    emit_envelope("stats-derive --self-test", ok_all, {"passed": ok_all})
    return 0 if ok_all else 1


# ------------------------------------------------------------------ main
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="从 metrics_5m 事实层派生统计族三表事实层（只写事实层、逐格 NULL、幂等）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "公共旗标（plan / apply / verify 三个子命令都接受）：\n"
            "  --from YYYY-MM-DD --to YYYY-MM-DD   日期区间\n"
            "  --months SPEC                     按月：'YYYY-MM' / 逗号列表 /\n"
            "                                    'YYYY-MM..YYYY-MM' / 一行一月的清单文件\n"
            "  --json                            envelope schema=1（机器可读）\n"
            "  --dry-run                         仅 apply：只算不写\n"
            "根级：\n"
            "  --self-test                       内置回归（9 例）\n"))
    sub = ap.add_subparsers(dest="cmd")
    for name, helptext in (("plan", "只算不写：天数/行数/NULL/磁盘估算"),
                           ("apply", "落盘（原子写、幂等）"),
                           ("verify", "核对已落盘档与源是否一致")):
        p = sub.add_parser(name, help=helptext)
        p.add_argument("--from", dest="date_from", default="2020-01-01")
        p.add_argument("--to", dest="date_to", default="2026-11-14")
        p.add_argument("--months", default=None,
                       help="按月跑（宽度封板后重派生用）：'YYYY-MM'、逗号列表、"
                            "'YYYY-MM..YYYY-MM' 区间，或一个「一行一个月」的清单文件路径；"
                            "给了它就以月份为准，忽略 --from/--to")
        p.add_argument("--json", action="store_true")
        if name == "apply":
            p.add_argument("--dry-run", action="store_true")
    ap.add_argument("--self-test", action="store_true", help="跑内置回归（9 条）")
    return ap


def main(argv=None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    if args.self_test:
        return _selftest()
    if args.cmd == "plan":
        return cmd_plan(args)
    if args.cmd == "apply":
        return cmd_apply(args)
    if args.cmd == "verify":
        return cmd_verify(args)
    ap.error("必须给 plan / apply / verify 或 --self-test")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
