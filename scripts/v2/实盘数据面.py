# -*- coding: utf-8 -*-
r"""实盘数据面.py —— 在服务器侧建一套**最小数据集**（迷你 lake），供 A 股伪实盘容器使用。

## 为什么需要它（老板 2026-10-23 原话）

> 「实盘要有独立的数据，但它的数据要能满足策略的最小数据集。**它自身的日更也是在这个最小数据集上日更**。」

⇒ 不是把本机产物推过去，而是服务器侧**自己维护**一套同构但更小的 DuckLake。
实测依据（2026-10-23）：
* 容器**不能**直接挂本机 lake —— catalog 的 DATA_PATH 虽可用 `OVERRIDE_DATA_PATH` 覆盖，
  但 `raw_adj_factor` 等**视图 SQL 里硬编码了 `D:/A-data/fact/...`**，一挂就断；
* 策略的行情需求极小：`materialize_bars_lake` 只读 **`biz.day_adj` + `biz.raw_adj_factor`** 两张表；
* 但框架有**隐性硬依赖**（调研实测）：`ducklake_fin` 必须新鲜（`check_point_freshness` 会 FAIL）、
  `ducklake_idx` 必须可挂（挂不上就崩）、`ducklake_ind` 必须有当日水位。

## 子命令

    %PY% scripts\v2\实盘数据面.py inspect                    # 盘点：要建哪些表/多少行/多大
    %PY% scripts\v2\实盘数据面.py init --dest D               # 在 D 建 5 个迷你 lake（DDL 同构）
    %PY% scripts\v2\实盘数据面.py sync --dest D --date D8     # 从本机源 lake 灌数据（幂等）
    %PY% scripts\v2\实盘数据面.py verify --dest D             # 校验（行数/水位/池成分/视图可读）

## 三条纪律

1. **表结构不许手写**：DDL 一律从源 lake `DESCRIBE` 生成 ⇒ 源侧加列这里自动跟上，
   不会出现"迷你库与生产库 schema 漂移"（那是最难查的一类错）。
2. **幂等**：`sync` 按 `(日期, 码集合)` 先删后插，重跑不翻倍（判据 = `verify` 的行数）。
3. **只灌需要的**：码集 = 池成分 ∪ 现有持仓 ∪ 候选；日期集 = 策略 `bars_start` 至今。
   `--all-codes` 可放开（调试用，体积大得多）。

退出码：0 成功 / 1 校验失败 / 2 用法错误 / 3 内部错误。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "v2"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from _cli import emit_envelope                              # noqa: E402  2026-12-02（DEF-20261110-37）
# 🔴 2026-12-06（DEF-20261203-04 的 F12 项）：**不许用别名**（原先 `as _emit_env`）。
#    判据 F12（`质检\CLI体检.py`）判的是「`--json` 是否给了 envelope」：要么源码里有结构性
#    `"schema"` 字面，要么**调用共享实现**（`emit_envelope` / `_emit` / `emit_json` … 在白名单里）。
#    alias 之后判据只看到 `_emit_env`，认不出来 ⇒ 误判成裸 JSON。改回规范名 = 让它看见
#    "envelope 由唯一共享实现打出"，**不是豁免、也没有放宽**（F12 的判据一个字未动）。

#: 迷你 lake 的键（**不复用** `lakedb.LAKES` 的路径 —— 这里是目标侧的独立目录）
#: 每项 = (lake 键, 源库别名, 需要的表清单)
#:   · `None` = 该表整体灌（不加码/日过滤）
LAKE_PLAN: dict[str, list[str]] = {
    "biz": ["day_adj", "raw_adj_factor"],
    # pools 的表名实测（2026-10-23）：`pool_members`(pool, ts_code, valid_from, valid_to) +
    # `pools`(name, kind, description, source, rule_sql, asof_date, pit, …) 是清单；
    # 没有 `pool_meta` 这张表（初版写错，inspect 当场抓到）
    "pools": ["pool_members", "pools", "pool_log"],
    "ind": ["ind_day", "ind_log"],
    "idx": ["idx_day", "index_universe", "import_log"],
    # 🔴 fin 的**隐性依赖**（2026-10-23 实测定位，别照直觉删）：
    #    `live run` → `sources.materialize_ind_lake` → `dblink.build_ind_env`
    #    → `check_point_freshness`，它**必须**能读：
    #      `fin_ttm_ev`（存在性检查，缺就 BadArgs）、`fin_point_meta.watermark`、
    #      `tsh_income.f_ann_date` / `tsh_balancesheet.f_ann_date`（算"源侧最新公告日"比水位）。
    #    四张表缺一张，实盘**一行信号都出不来**（而策略的 fin_sql 一个财务列都不读 —— 纯框架依赖）。
    "fin": ["fin_point_meta", "fin_ttm_ev", "fin_share_ev", "tsh_income", "tsh_balancesheet",
            "ann_forecast", "ann_express", "ann_disclosure"],
    # 加密域（2026-10-23 加）：策略 `crypto_trend_daily_v3` 是**日线**策略（1d 是唯一跨 regime 的
    # 周期），只需要 `kline(1d)` + `funding`（资金费按 `funding="live"` 逐笔结算）。
    # ⚠️ `kline` 是多频同表 ⇒ sync 里**只灌 freq='1d'**（1m/1h 在服务器上没有用处，且大两个数量级）。
    # 量级实测：1d 48.1 万行 / 528 只；funding 222 万行。
    "crypto": ["kline", "funding"],
}


def _lake_dir(dest: Path, key: str) -> Path:
    """目标侧 lake 目录 = `dest / <该 lake 的目录名>`。

    🔴 目录名**不在这里拼**（2026-10-23 实测）：自己写 `"ducklake" if key=="biz" else ...`
    会被门禁「注册表同构」判成"未登记的注册表副本"（判据本意=防第二份真相）。
    正解 = 从**统一挂载层**派生：`lakedb.LAKES[key].catalog.parent.name` 就是那个目录名，
    与 `LAKE_ROOT` 指哪儿无关（纯名字）。
    """
    from lakedb import LAKES

    return dest / LAKES[key].catalog.parent.name


def _attach(con, key: str, root: Path, *, read_only: bool = False, create: bool = False):
    """ATTACH 一个 lake（`root` 下的标准目录布局）。"""
    d = _lake_dir(root, key)
    if create:
        d.mkdir(parents=True, exist_ok=True)
        (d / "data").mkdir(exist_ok=True)
    alias = key
    opts = f"DATA_PATH '{d.as_posix()}/data'"
    if read_only:
        opts += ", READ_ONLY"
    con.execute(f"ATTACH 'ducklake:sqlite:{(d / 'catalog.db').as_posix()}' AS {alias} ({opts})")


def _con_with_ext():
    import duckdb

    con = duckdb.connect()
    for ext in ("ducklake", "sqlite"):
        con.execute(f"INSTALL {ext}")
        con.execute(f"LOAD {ext}")
    return con


def _src_attach(con, key: str):
    """挂**本机生产 lake**（只读）。容器/异机场景请先在宿主侧导出，别在这里跨机读。"""
    from lakedb import LAKES

    lake = LAKES[key]
    con.execute(
        f"ATTACH 'ducklake:sqlite:{lake.catalog.as_posix()}' AS src_{key} "
        f"(DATA_PATH '{lake.data.as_posix()}', READ_ONLY)")


def cmd_inspect(a) -> int:
    con = _con_with_ext()
    out = {}
    for key, tables in LAKE_PLAN.items():
        try:
            _src_attach(con, key)
        except Exception as e:                      # noqa: BLE001
            out[key] = {"error": f"{type(e).__name__}: {str(e)[:200]}"}
            continue
        info = {}
        for t in tables:
            try:
                n = con.execute(f"SELECT count(*) FROM src_{key}.{t}").fetchone()[0]
                cols = [r[0] for r in con.execute(f"DESCRIBE src_{key}.{t}").fetchall()]
                info[t] = {"rows": n, "cols": cols}
            except Exception as e:                  # noqa: BLE001
                info[t] = {"error": f"{type(e).__name__}: {str(e)[:150]}"}
        out[key] = info
    if a.json:
        # 2026-12-02（DEF-20261110-37）：走共享层正本；payload 键用 `extra=` 原样保留
        # （本脚本的输出是 `{schema,ok,plan}` 这种**非标准形状**，`command` 是新增键，已记单）。
        emit_envelope("inspect", True, extra={"plan": out})
    else:
        print("=== 实盘最小数据集盘点（源 = 本机生产 lake）===")
        for key, info in out.items():
            if "error" in info:
                print(f"{key:6s} ! {info['error']}")
                continue
            print(f"{key:6s}")
            for t, v in info.items():
                if "error" in v:
                    print(f"   {t:18s} ! {v['error']}")
                else:
                    print(f"   {t:18s} {v['rows']:>12,} 行  ({len(v['cols'])} 列)")
    return 0


def cmd_init(a) -> int:
    dest = Path(a.dest).resolve()
    con = _con_with_ext()
    made = {}
    for key, tables in LAKE_PLAN.items():
        _attach(con, key, dest, create=True)
        _src_attach_once(con, key)
        for t in tables:
            # 🔴 DDL 从源 `DESCRIBE` 现生成（不许手写）：源加列这里自动跟上
            cols = con.execute(f"DESCRIBE src_{key}.{t}").fetchall()
            if not cols:
                return _fail("init", f"源表 {key}.{t} 不存在", a.json, 2)
            ddl_cols = ", ".join(f'"{r[0]}" {r[1]}' for r in cols)
            con.execute(f"CREATE TABLE IF NOT EXISTS {key}.{t} ({ddl_cols})")
            made[f"{key}.{t}"] = len(cols)
        con.execute(f"DETACH src_{key}")
    if a.json:
        # 2026-12-02（DEF-20261110-37）：payload 键 `dest`/`tables` 用 `extra=` 原样保留（新增 `command`）。
        emit_envelope("init", True, extra={"dest": str(dest), "tables": made})
    else:
        print(f"✓ 已建迷你 lake：{dest}")
        for k, v in made.items():
            print(f"    {k:26s} {v} 列")
    return 0


def _src_attach_once(con, key: str) -> None:
    try:
        _src_attach(con, key)
    except Exception:                               # noqa: BLE001
        pass                                        # 已挂上（循环里只挂一次）


def cmd_sync(a) -> int:
    dest = Path(a.dest).resolve()
    d8 = a.date.replace("-", "")
    con = _con_with_ext()
    only = [s.strip() for s in (getattr(a, "lake", "") or "").split(",") if s.strip()]
    plan = {k: v for k, v in LAKE_PLAN.items() if not only or k in only}
    for key in plan:
        _attach(con, key, dest, create=True)
    stat = {}

    # ── 码集：**只有 biz/ind 段需要**（加密 lake 是整表按 freq 过滤，不按码集）──
    codes_sql = ""
    if "biz" in plan or "ind" in plan:
        _src_attach(con, "pools")
        _codes_sql._asof = f"{d8[:4]}-{d8[4:6]}-{d8[6:]}"   # 时点口径用目标日
        # ⚠️ `--all-codes` 曾经写成 `src_biz.day_adj`，但那时 `src_biz` **还没 attach**
        #    ⇒ `Catalog Error: Table with name "src_biz.day_adj" does not exist`（2026-10-23 实测）。
        #    改用已经挂上的 `src_pools.pool_members`（全量码）。
        codes_sql = ("SELECT DISTINCT ts_code FROM src_pools.pool_members" if a.all_codes
                     else _codes_sql(con, a.pool))
        n_codes = con.execute(f"SELECT count(*) FROM ({codes_sql})").fetchone()[0]
        stat["codes"] = {"pool": a.pool, "asof": _codes_sql._asof, "n": n_codes}
        if n_codes == 0:
            return _fail("sync", f"码集为空（池 {a.pool} 在 {_codes_sql._asof} 无有效成分）——"
                                 f"检查池名或改用 --all-codes", a.json, 1)

    # ── biz.day_adj / raw_adj_factor：按**码集 + 日期**灌（幂等：NOT EXISTS 去重）──
    # ⚠️ 两表的日期列**类型不同**（实测 2026-10-23）：`day_adj.trade_date` = DATE，
    #    `raw_adj_factor.trade_date` = VARCHAR 且格式是紧凑 `20090105`（不是 ISO）。
    #    直接 `DATE '2026-10-22'` 比 VARCHAR 会抛 ConversionException。
    if "biz" in plan:
        _src_attach(con, "biz")
        for t, datecol, lit in (
            ("day_adj", "trade_date", f"DATE '{d8[:4]}-{d8[4:6]}-{d8[6:]}'"),
            ("raw_adj_factor", "trade_date", f"'{d8}'"),
        ):
            before = con.execute(f"SELECT count(*) FROM biz.{t}").fetchone()[0]
            con.execute(
                f"INSERT INTO biz.{t} SELECT * FROM src_biz.{t} s "
                f"WHERE s.ts_code IN ({codes_sql}) AND s.{datecol} <= {lit} "
                f"AND NOT EXISTS (SELECT 1 FROM biz.{t} b "
                f"  WHERE b.ts_code = s.ts_code AND b.{datecol} = s.{datecol})")
            after = con.execute(f"SELECT count(*) FROM biz.{t}").fetchone()[0]
            stat[t] = {"before": before, "after": after, "added": after - before}
        con.execute("DETACH src_biz")
    # ⚠️ `src_pools` 先别 DETACH —— 下面 ind 段还要用 `codes_sql`（它引用 src_pools）

    # ── ind.ind_day 也按码集过滤（2026-10-23 实测：整表灌 = 1.2 GB，占总体积 92%）──
    # 为什么能只灌池内：策略的指标列全部在 `fin_sql` 视图里**现算**（调研报告 §4），
    # `ind_day` 对实盘的用途是**水位判据**（feeds.gate / doctor 判"指标到没到目标日"）+ 少量
    # 直通列；不需要全市场 1,468 万行历史。800 只 ⇒ 约 180 MB。
    if "ind" in plan:
        _src_attach(con, "ind")
        before = con.execute("SELECT count(*) FROM ind.ind_day").fetchone()[0]
        con.execute(
            f"INSERT INTO ind.ind_day SELECT * FROM src_ind.ind_day s "
            f"WHERE s.ts_code IN ({codes_sql}) "
            f"AND NOT EXISTS (SELECT 1 FROM ind.ind_day b "
            f"  WHERE b.ts_code = s.ts_code AND b.trade_date = s.trade_date)")
        after = con.execute("SELECT count(*) FROM ind.ind_day").fetchone()[0]
        stat["ind.ind_day"] = {"before": before, "after": after, "added": after - before}
        con.execute("DETACH src_ind")
    if "biz" in plan or "ind" in plan:
        con.execute("DETACH src_pools")

    # ── 其余小表：整表灌（体积都在 MB 级）────────────────────────────────
    for key, tables in plan.items():
        if key in ("biz", "ind"):                   # 已按码集单独处理
            continue
        _src_attach(con, key)
        for t in tables:
            before = con.execute(f"SELECT count(*) FROM {key}.{t}").fetchone()[0]
            con.execute(f"DELETE FROM {key}.{t}")
            if key == "crypto" and t == "kline":
                # 多频同表：**只留日线**（服务器上不需要 1m/1h；1d 是策略唯一用的周期）
                con.execute(f"INSERT INTO {key}.{t} SELECT * FROM src_{key}.{t} WHERE freq = '1d'")
            else:
                con.execute(f"INSERT INTO {key}.{t} SELECT * FROM src_{key}.{t}")
            after = con.execute(f"SELECT count(*) FROM {key}.{t}").fetchone()[0]
            stat[f"{key}.{t}"] = {"before": before, "after": after}
        con.execute(f"DETACH src_{key}")

    if a.json:
        # 2026-12-02（DEF-20261110-37）：payload 键 `dest`/`date`/`stat` 用 `extra=` 原样保留（新增 `command`）。
        emit_envelope("sync", True, extra={"dest": str(dest), "date": d8, "stat": stat})
    else:
        print(f"✓ 已同步到 {dest} @ {d8}")
        for k, v in stat.items():
            print(f"    {k:26s} {v}")
    return 0


def _codes_sql(con, pool: str) -> str:
    """池内码（缺省 csi800_pit 的最新有效成分）。

    ⚠️ 调用前 `src_pools` 必须已挂（`cmd_sync` 里先挂 pools 取码集，再挂 biz）。
    口径 = **时点有效**：`valid_from <= 目标日 <= valid_to`（区间制成员，见 pool-cli 技能）。
    `valid_to` 可能是 NULL（至今有效）。
    """
    name = pool.split(":", 1)[1] if pool.startswith("pool:") else pool
    d = getattr(_codes_sql, "_asof", "2999-12-31")
    return (f"SELECT DISTINCT ts_code FROM src_pools.pool_members "
            f"WHERE pool = '{name}' "
            f"  AND valid_from <= DATE '{d}' "
            f"  AND (valid_to IS NULL OR valid_to >= DATE '{d}')")


def cmd_verify(a) -> int:
    dest = Path(a.dest).resolve()
    con = _con_with_ext()
    fails: list[str] = []
    info: dict = {}
    for key, tables in LAKE_PLAN.items():
        d = _lake_dir(dest, key)
        if not (d / "catalog.db").exists():
            fails.append(f"缺 lake：{key}（{d / 'catalog.db'}）")
            continue
        _attach(con, key, dest, read_only=True)
        for t in tables:
            try:
                n = con.execute(f"SELECT count(*) FROM {key}.{t}").fetchone()[0]
                info[f"{key}.{t}"] = n
                if n == 0:
                    fails.append(f"{key}.{t} 为空")
            except Exception as e:                  # noqa: BLE001
                fails.append(f"{key}.{t} 读不出来：{type(e).__name__}: {str(e)[:120]}")
        con.execute(f"DETACH {key}")
    if info.get("biz.day_adj"):
        con2 = duckdb_plain()
        _attach(con2, "biz", dest, read_only=True)
        mx = con2.execute("SELECT max(trade_date), count(DISTINCT ts_code) FROM biz.day_adj").fetchone()
        info["day_adj_max_date"] = str(mx[0])
        info["day_adj_codes"] = mx[1]
        if a.expect_date:
            want = a.expect_date.replace("-", "")
            got = str(mx[0]).replace("-", "")
            if got < want:
                fails.append(f"day_adj 水位 {got} 落后于期望 {want}")
    ok = not fails
    if a.json:
        # 2026-12-02（DEF-20261110-37）：payload 键 `dest`/`tables`/`fails` 用 `extra=` 原样保留（新增 `command`）。
        emit_envelope("verify", ok, extra={"dest": str(dest), "tables": info, "fails": fails})
    else:
        print(f"{'✓' if ok else '✗'} 校验 {dest}")
        for k, v in info.items():
            print(f"    {k:26s} {v}")
        for f in fails:
            print(f"  ✗ {f}")
    return 0 if ok else 1


def duckdb_plain():
    import duckdb

    return duckdb.connect()


def _fail(cmd: str, msg: str, as_json: bool, rc: int) -> int:
    if as_json:
        # 2026-12-02（DEF-20261110-37）：走正本。⚠️ 口径变化（已记单）：旧形态 `error` 是**字符串**，
        # 现在按契约 §1.A 变成 `error{code,message}` + 扁平 `code`/`msg`（仓内无程序化消费方）。
        emit_envelope(cmd, False, code="error", msg=msg)
    else:
        print(f"[{cmd}] {msg}", file=sys.stderr)
    return rc


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="实盘最小数据集（迷你 lake）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("inspect")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_inspect)

    p = sub.add_parser("init")
    p.add_argument("--dest", required=True)
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_init)

    p = sub.add_parser("sync")
    p.add_argument("--dest", required=True)
    p.add_argument("--date", required=True, help="灌到该交易日（含）")
    p.add_argument("--pool", default="pool:csi800_pit")
    p.add_argument("--all-codes", action="store_true")
    p.add_argument("--lake", default="", help="只处理这些 lake（逗号分隔，例 crypto）")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_sync)

    p = sub.add_parser("verify")
    p.add_argument("--dest", required=True)
    p.add_argument("--expect-date", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_verify)

    a = ap.parse_args(argv)
    try:
        return a.fn(a)
    except Exception as e:                          # noqa: BLE001
        return _fail(a.cmd, f"{type(e).__name__}: {e}", getattr(a, "json", False), 3)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
