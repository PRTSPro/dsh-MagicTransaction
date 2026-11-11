# -*- coding: utf-8 -*-
"""数据清洗(全做版)
用法：
    %PY% scripts\v2\元数据\元数据清洗.py [--dry-run] [--json]
    `--dry-run` 只算不写（跳过备份 / CSV 写回 / 业务库写入）；未知旗标 rc=2。
1) 备份元数据 → 修正 5 只假上市日(19700101)
2) 生成 元数据/标的可用性.csv(5,904 只:是否有数据/数据区间/是否有因子/无数据原因)
3) 生成 元数据/缺因子清单.csv(退市股等缺口明细)
4) 写入业务库:stock_universe 表 + factor_gap 表
事实层数据一律不动。

口径(2026-09-21 统一):数据区间/行数一律以 **v2 事实层**(parquet_v2\\1min)为准;
原实现读 v1 按标的文件 footer,曾与 v2 口径产物混存(9/17 vs 9/16),且 v1 已冻结。
"""
_KNOWN_FLAGS = ("--dry-run", "--json")   # CLI 参数白名单（2026-09-30 审计 P0-2）

# CLI 守卫（2026-09-30 CLI 审计 P0-2）：-h/--help 打印用法退出 0；未知旗标 bad_args 退出 2
# （此前既不认 --help、也不拦未知参数，传 --help 会直接执行主流程）
import os as _os_cli, sys as _sys_cli
_sys_cli.path.insert(0, _os_cli.path.dirname(_os_cli.path.dirname(_os_cli.path.abspath(__file__))))
from _cli import guard_argv as _guard_argv
_guard_argv(_KNOWN_FLAGS, __doc__, value_flags=(), command='元数据清洗',
            allow_positional=False)
_DRY = "--dry-run" in _sys_cli.argv   # 2026-09-30 CLI 审计 P1-6：只算不写

import shutil
import time
from pathlib import Path

import duckdb
import pandas as pd

# --- 2026-10-17 三层架构迁移：事实层(D:\A-data\fact)/原始层(D:\A-data\raw) 单一来源 ---
# ⚠️ 必须放在**首个使用点之前**（V2_RAW 在下面就用到 FACT_ROOT；晚一行就是 NameError）
import sys
# --- 2026-10-17 三层架构迁移：事实层(D:\A-data\fact)/原始层(D:\A-data\raw) 单一来源 ---
# ⚠️ 这个头**自足**（不依赖本文件已导入什么）：早期版本用裸 `sys`/`Path`，
#    碰上 `import sys as _sys_enc` 或只有 `pathlib.Path` 的文件就没绑定 ⇒ NameError，
#    而它只在**真跑/被 import 时**才炸（实测 t5_业务层 拖垮 run_all ⇒ T1~T10 全不可用）。
import sys as _sys_p
import pathlib as _pl_p
_sys_p.path.insert(0, str(_pl_p.Path(__file__).resolve().parents[3] / "scripts" / "v2"))
from 路径 import RAW_ROOT, FACT_ROOT, ROOT  # noqa: E402
from lakedb import lake_attach  # noqa: E402  (DEF-20261110-68：DSN 单一来源)

META_DIR = ROOT / "元数据"
META = META_DIR / "全量标的_含退市.csv"
V2_RAW = FACT_ROOT.as_posix() + "/1min/**/*.parquet"
#: DuckDB 溢写目录（DEF-20261110-69 / -79）：根跟着 `路径.ROOT`，不再写死 `E:/A-data`。
_SPILL = (ROOT / "_tmp" / "duck_spill").as_posix()
# 2026-09-28 DuckLake 切换:业务层 = ducklake(catalog+data),连接见下方 ATTACH 段
t0 = time.time()


# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup

_LOG = _日志setup("元数据清洗")


def log(m):
    print(f"[{time.strftime('%H:%M:%S')}] {m}", flush=True)
    _LOG.info(m, quiet=True)   # 只落盘：人读那行仍由上面的 print 出


# ---------- 1) 备份 ----------
bak_dir = META_DIR / "_备份"
bak_dir.mkdir(exist_ok=True)
bak = bak_dir / f"全量标的_含退市_{time.strftime('%Y%m%d_%H%M')}.csv"
if _DRY:
    log(f"[dry-run] 跳过备份 {bak.name}")
else:
    shutil.copy2(META, bak)
    log(f"备份: {bak.name}")

meta = pd.read_csv(META, dtype=str).fillna("")

# ---------- 2) 每标的真实数据区间(聚合 v2 事实层,全历史扫) ----------
log("聚合 v2 事实层每标的数据区间(全历史,约 1~2 分钟)…")
con = duckdb.connect()
con.execute("SET threads=6")
# 2026-11-11 · DEF-20261110-69：20GB → **4GB**（本机 31.4GB / 红线 85% ≈ 26.7GB）。
# 全历史扫事实层 + CAST 连接靠 temp_directory 溢写顶住；验收读数见缺陷单（4GB 下跑通、峰值 <3.7GiB）。
con.execute("SET memory_limit='4GB'")
con.execute("SET preserve_insertion_order=false")
# 溢写目录（2026-10-01 全项目 review #52）：本脚本全历史扫事实层并做 CAST 连接；
# 改前注释写着"20GB 顶格却无 temp_directory"—— 硬约束 8 要求长窗口必配溢写（与 _common.py 同口径）。
con.execute(f"SET temp_directory='{_SPILL}'")
data = con.execute(f"""
    SELECT ts_code,
           COUNT(*) AS rows,
           CAST(MIN(trade_time) AS DATE) AS data_first,
           CAST(MAX(trade_time) AS DATE) AS data_last
      FROM read_parquet('{V2_RAW}')
     GROUP BY 1""").fetchdf()
data["data_first"] = data["data_first"].astype(str)
data["data_last"] = data["data_last"].astype(str)
log(f"  完成:{len(data):,} 只,总行数 {data['rows'].sum():,}")

# ---------- 3) 修正 5 只假上市日 ----------
fake = meta[meta["list_date"] == "19700101"]["ts_code"].tolist()
fixed = []
for c in fake:
    row = data[data["ts_code"] == c]
    if len(row):
        real = row.iloc[0]["data_first"].replace("-", "")
        if real:
            meta.loc[meta["ts_code"] == c, "list_date"] = real
            fixed.append((c, real))
log(f"修正假上市日 {len(fixed)} 只: {fixed}")
if _DRY:
    log(f"[dry-run] 跳过写回 {META.name}（将修正 {len(fixed)} 只假上市日）")
else:
    meta.to_csv(META, index=False, encoding="utf-8-sig")
    log(f"已写回 {META.name}")

# ---------- 4) 标的可用性表 ----------
u = meta.merge(data, on="ts_code", how="left")
u["rows"] = u["rows"].fillna(0).astype("int64")
u["has_data"] = u["rows"] > 0
# 因子覆盖:直接从因子 parquet 取全集
fac_codes = set()
for f in (FACT_ROOT / "adj_factor").glob("*.parquet"):
    fac_codes.update(pd.read_parquet(f, columns=["ts_code"])["ts_code"].unique().tolist())
u["has_factor"] = u["ts_code"].isin(fac_codes)
u["is_delisted"] = u["delist_date"] != ""


def reason(r):
    if r["has_data"]:
        return ""
    if r["is_delisted"] and r["delist_date"] < "20090105":
        return "退市早于数据起点(2009-01-05)"
    if not r["has_data"] and r["is_delisted"]:
        return "已退市且库内无数据,待查"
    return "无数据文件,待查"


u["no_data_reason"] = u.apply(reason, axis=1)
cols = ["ts_code", "name", "market", "list_date", "delist_date", "is_delisted",
        "has_data", "has_factor", "data_first", "data_last", "rows", "no_data_reason"]
u = u[cols].sort_values("ts_code")
if not _DRY:
    u.to_csv(META_DIR / "标的可用性.csv", index=False, encoding="utf-8-sig")
else:
    log("[dry-run] 跳过写 标的可用性.csv")
log(f"标的可用性.csv: {len(u):,} 只(有数据 {u['has_data'].sum():,} / "
    f"有因子 {u['has_factor'].sum():,} / 已退市 {u['is_delisted'].sum():,})")
log(f"  无数据 {len(u[~u['has_data']])} 只;无因子(有数据) "
    f"{len(u[u['has_data'] & ~u['has_factor']])} 只")

# ---------- 5) 缺因子清单 ----------
log("统计缺因子明细(约 1 分钟)…")
gap = con.execute(f"""
    WITH fac AS (SELECT DISTINCT ts_code,
                        CAST(strptime(trade_date,'%Y%m%d') AS DATE) AS d
                   FROM read_parquet('{FACT_ROOT.as_posix()}/adj_factor/*.parquet'))
    SELECT m.ts_code, COUNT(*) AS gap_rows,
           MIN(CAST(m.trade_time AS DATE)) AS gap_first,
           MAX(CAST(m.trade_time AS DATE)) AS gap_last
      FROM read_parquet('{FACT_ROOT.as_posix()}/1min/**/*.parquet') m
      LEFT JOIN fac f ON m.ts_code = f.ts_code AND CAST(m.trade_time AS DATE) = f.d
     WHERE m.open IS NOT NULL AND m.close IS NOT NULL AND f.d IS NULL
     GROUP BY 1 ORDER BY gap_rows DESC""").fetchdf()
gap = gap.merge(meta[["ts_code", "name", "delist_date"]], on="ts_code", how="left")
if not _DRY:
    gap.to_csv(META_DIR / "缺因子清单.csv", index=False, encoding="utf-8-sig")
else:
    log("[dry-run] 跳过写 缺因子清单.csv")
log(f"缺因子清单.csv: {len(gap)} 只 / {gap['gap_rows'].sum():,} 行")

# ---------- 6) 写入业务库 ----------
u_path = (META_DIR / "标的可用性.csv").as_posix()
g_path = (META_DIR / "缺因子清单.csv").as_posix()
con.close()
con = duckdb.connect()              # 2026-09-28 DuckLake 切换:业务层 = ducklake
lake_attach(con, "biz", ro=False, use=True)
if not _DRY:
    con.execute(f"CREATE OR REPLACE TABLE stock_universe AS "
                f"SELECT * FROM read_csv_auto('{u_path}')")
    con.execute(f"CREATE OR REPLACE TABLE factor_gap AS "
                f"SELECT * FROM read_csv_auto('{g_path}')")
if _DRY:
    con.close()
    log("[dry-run] 跳过业务库写入（stock_universe / factor_gap）")
else:
    n_u, n_g = (con.execute("SELECT COUNT(*) FROM stock_universe").fetchone()[0],
                con.execute("SELECT COUNT(*) FROM factor_gap").fetchone()[0])
    con.close()
    log(f"业务库已写入: stock_universe {n_u:,} 行 / factor_gap {n_g} 行")
log(f"总耗时 {time.time() - t0:.0f}s")
if "--json" in _sys_cli.argv:
    import json as _json
    print(_json.dumps({"schema": 1, "ok": True, "command": "元数据清洗",
                       "data": {"dry_run": _DRY, "stocks": len(u),
                                "with_data": int(u["has_data"].sum()),
                                "with_factor": int(u["has_factor"].sum()),
                                "delisted": int(u["is_delisted"].sum()),
                                "fixed_list_date": len(fixed), "factor_gap": len(gap),
                                "elapsed_s": round(time.time() - t0, 1)}}))

# 自然结束也要收尾（2026-10-12）：模块级脚本、末尾不调 sys.exit ⇒ 不收尾就被 atexit 记成"未收尾"。
_LOG.done(0)
