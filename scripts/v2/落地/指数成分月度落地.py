# -*- coding: utf-8 -*-
"""
指数成分月度快照落地(tushare index_weight → ducklake_pools)
=============================================================
拉中证系列指数的**月末成分快照**(每月约 800 行),落 ducklake_pools.index_weight_monthly。

⚠ 定位(2026-09-26):tushare 月租 2026-09 底到期,本表按「冻结基线作 oracle」家法拉满
   一次作为**历史对账基准**(校准 csindex 调样公告免费链的重建结果);
   池层正式资产(index_cons_events/index_cons_history)以免费公告链为源,
   **不依赖本表**,本表仅在订阅有效期内可重拉(脚本保留,过期后只读)。

用法:
    python 指数成分月度落地.py                          # 增量:只拉库内最大月之后
    python 指数成分月度落地.py --index 000906.SH 000300.SH
    python 指数成分月度落地.py --index 000906.SH --full # 全量重拉(替换该指数全部月份)
注:
  - limit/offset 翻页(6000 行/页,服务端上限),从最新往回翻,单页 ~4.5s;
  - 同 token 拉取任务不并行(AGENTS 硬约束 7),本脚本单线程;
  - ducklake_pools 被占用时直接报错退出,不重试不杀进程。
"""
import os, sys, time, argparse
from datetime import date
from pathlib import Path

import pandas as pd

for k in ["HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"]:
    os.environ.pop(k, None)

ROOT = Path(r"E:\A-data")
sys.path.insert(0, str(ROOT / "scripts" / "v2"))
from lakedb import LAKES, lake_attach, notify_backup                    # noqa: E402
from _写后核对 import WriteVerifyError, commit_verified   # noqa: E402  DEF-20261026-32

# 2026-09-29 DuckLake 化：池库 = ducklake_pools（catalog.db + parquet）；旧 pools.duckdb 留作回滚
POOL_DIR = LAKES["pools"].catalog.parent
POOL_DB = LAKES["pools"].legacy
URL = "https://t.xiaodefa.top/"
PAGE = 6000
RETRY = 3


def _token():
    """tushare token(与 日切片落地.py 同款出库约定):本地 *.local 优先,其次环境变量"""
    p = ROOT / "tushare_token.local"
    if p.exists():
        return p.read_text(encoding="utf-8").strip()
    t = os.environ.get("TUSHARE_TOKEN", "").strip()
    if t:
        return t
    raise SystemExit("缺少 tushare token:写 E:/A-data/tushare_token.local 或设 TUSHARE_TOKEN")


def yyyymm(s):
    return int(str(s)[:6])


def _insert_batch(con, index_code, df, dmin, dmax):
    """批量落地:先删区间再 Arrow 批插(逐行 executemany + PK 索引曾卡 40 分钟,禁用);
    读侧用 SELECT DISTINCT 去重,表不设主键。"""
    ins = df[["con_code", "trade_date", "weight"]].copy()
    ins.insert(0, "index_code", index_code)
    ins["trade_date"] = ins["trade_date"].astype(str)
    ins["weight"] = pd.to_numeric(ins["weight"], errors="coerce")
    ins = ins.drop_duplicates(["index_code", "con_code", "trade_date"])
    con.execute("BEGIN TRANSACTION")
    try:
        con.execute("DELETE FROM index_weight_monthly WHERE index_code=? AND trade_date>=? AND trade_date<=?",
                    [index_code, str(dmin), str(dmax)])
        con.register("ins_df", ins)
        con.execute("INSERT INTO index_weight_monthly SELECT * FROM ins_df")
        # 🔴 写后读回（DEF-20261026-32）：原先 COMMIT 后**没有 count**，调用方/报告用的都是
        # **入参行数** `len(ins)` —— 部分落库时"报告说写了 N 行"，实际库里少一截。
        # 这里按 (指数, 区间) 回读实存行数并与入参对账（不符即 ROLLBACK + 抛，fail-closed）。
        commit_verified(con, "index_weight_monthly",
                        where="index_code=? AND trade_date>=? AND trade_date<=?",
                        where_params=[index_code, str(dmin), str(dmax)],
                        expect=len(ins), label=f"指数成分月度/{index_code} {dmin}~{dmax}")
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise


def _chunk_fetch(pro, index_code, start, end):
    """日期区间单块拉取(服务端 6000 行上限,半年块≈4800 行安全);≥6000 自动减半。"""
    df = pro.index_weight(index_code=index_code, start_date=str(start), end_date=str(end))
    if len(df) < PAGE:
        return df
    if start == end:
        raise SystemExit(f"单日 {start} 返回 {len(df)} 行 ≥{PAGE},数据异常,停止")
    y, m = divmod(int(str(start)[:6]), 100)
    import calendar
    half = f"{y}{m:02d}{calendar.monthrange(y, m)[1]:02d}"
    a = _chunk_fetch(pro, index_code, start, int(half))
    b = _chunk_fetch(pro, index_code, int(half) + 1, int(end))
    return pd.concat([x for x in (a, b) if not x.empty], ignore_index=True)


def _chunk_fill_gap(pro, con, index_code):
    """分页 offset 有服务端上限(~10 万行),历史中段的缺失月份按其所在半年块用
    日期区间拉取补齐(拉整块,INSERT OR IGNORE 与已有月份去重)。"""
    import calendar
    row = con.execute("SELECT min(trade_date), max(trade_date) FROM index_weight_monthly "
                      "WHERE index_code=?", [index_code]).fetchone()
    if not row or not row[1]:
        return
    have = {yyyymm(m) for (m,) in con.execute(
        "SELECT DISTINCT trade_date FROM index_weight_monthly WHERE index_code=?", [index_code]).fetchall()}
    y_max, m_max = divmod(yyyymm(row[1]), 100)
    all_months = []
    y, m = 2005, 1
    while (y, m) <= (y_max, m_max):
        all_months.append(y * 100 + m)
        m += 1
        if m > 12:
            y, m = y + 1, 1
    missing = [mm for mm in all_months if mm not in have]
    if not missing:
        return
    print(f"[{index_code}] 缺失 {len(missing)} 个月:{missing[0]} ~ {missing[-1]},分块补齐")
    chunks = []
    for mm in missing:
        y, m = divmod(mm, 100)
        he = (y, 6) if m <= 6 else (y, 12)
        ck = (y * 100 + m,
              f"{he[0]}{he[1]:02d}{calendar.monthrange(he[0], he[1])[1]:02d}")
        if ck not in chunks:
            chunks.append(ck)
    for cm_start, end in chunks:
        start = f"{cm_start}01"
        for attempt in range(1, RETRY + 1):
            try:
                df = _chunk_fetch(pro, index_code, int(start), int(end))
                break
            except SystemExit:
                raise
            except Exception as e:
                if attempt == RETRY:
                    raise SystemExit(f"[{index_code}] 块 {start}~{end} 连续 {RETRY} 次失败:{e}")
                print(f"[{index_code}] 块 {start}~{end} 第{attempt}次失败({e}),重试")
                time.sleep(5 * attempt)
        time.sleep(0.5)
        if df is None or df.empty:
            print(f"[{index_code}] 块 {start[:6]}~{end[:6]}: 空")
            continue
        _insert_batch(con, index_code, df, start, end)
        print(f"[{index_code}] 块 {start[:6]}~{end[:6]}: {len(df)} 行", flush=True)


def pull_index(pro, con, index_code, full):
    """分页拉一只指数:--full 全量替换;增量只留库内最大月之后的行。"""
    last_month = None
    if not full:
        row = con.execute("SELECT max(trade_date) FROM index_weight_monthly WHERE index_code=?",
                          [index_code]).fetchone()
        last_month = yyyymm(row[0]) if row and row[0] else None
        if last_month and last_month >= date.today().year * 100 + date.today().month:
            print(f"[{index_code}] 已是最新(库内至 {row[0]}),无待拉月份")
            return

    frames, offset, offset_capped = [], 0, False
    while True:
        ok = False
        for attempt in range(1, 7):
            try:
                df = pro.index_weight(index_code=index_code, limit=PAGE, offset=offset)
                ok = True
                break
            except SystemExit:
                raise
            except Exception as e:
                if "offset" in str(e) and ("校验" in str(e) or "invalid" in str(e).lower()):
                    offset_capped = True          # 服务端 offset 上限,深历史转分块补齐
                    break
                wait = 15 * attempt
                print(f"[{index_code}] offset={offset} 第{attempt}次失败"
                      f"({type(e).__name__}),{wait}s 后重试", flush=True)
                time.sleep(wait)
        if offset_capped:
            print(f"[{index_code}] offset 触及服务端上限({offset}),已翻 {len(frames)} 页,"
                  f"更早历史转分块补齐")
            break
        if not ok:
            print(f"[{index_code}] offset={offset} 连续 6 次失败,先落地已拉部分后退出"
                  f"(重跑可续)", flush=True)
            break
        if df is None or df.empty:
            break
        frames.append(df)
        print(f"[{index_code}] offset={offset}: +{len(df)} 行"
              f"({df.trade_date.min()}~{df.trade_date.max()})", flush=True)
        if len(frames) % 4 == 0:               # 边拉边落库,崩溃最多丢 4 页
            _insert_batch(con, index_code, pd.concat(frames, ignore_index=True),
                          int(pd.concat(frames).trade_date.min()),
                          int(pd.concat(frames).trade_date.max()))
            print(f"[{index_code}] 已落库 {sum(len(x) for x in frames)} 行(中途提交)", flush=True)
        min_m = yyyymm(df.trade_date.min())
        if last_month and min_m <= last_month:
            break                                  # 已翻进库内已有月份,增量到此为止
        if len(df) < PAGE:
            break                                  # 最后一页
        offset += PAGE
        time.sleep(0.5)
        if offset > 60 * PAGE:
            raise SystemExit(f"[{index_code}] 翻页超过 60 页未到末尾,疑似 offset 失效,停止")

    if not frames:
        print(f"[{index_code}] 无新数据")
        return
    all_df = pd.concat(frames, ignore_index=True)
    if last_month:
        all_df = all_df[all_df.trade_date.map(yyyymm) > last_month]
        if all_df.empty:
            print(f"[{index_code}] 新页均在库内,无增量")
            return
    _insert_batch(con, index_code, all_df,
                  int(all_df.trade_date.min()), int(all_df.trade_date.max()))
    print(f"[{index_code}] 本轮落地 {len(all_df)} 行")

    n = con.execute("SELECT count(*), count(DISTINCT trade_date), min(trade_date), max(trade_date) "
                    "FROM index_weight_monthly WHERE index_code=?", [index_code]).fetchone()
    print(f"[{index_code}] 库内现状: {n[0]} 行 / {n[1]} 月 / {n[2]} ~ {n[3]}")
    # 分页 offset 到不了的部分(历史中段缺失月份)用日期区间块补齐
    _chunk_fill_gap(pro, con, index_code)
    n = con.execute("SELECT count(*), count(DISTINCT trade_date), min(trade_date), max(trade_date) "
                    "FROM index_weight_monthly WHERE index_code=?", [index_code]).fetchone()
    print(f"[{index_code}] 补块后: {n[0]} 行 / {n[1]} 月 / {n[2]} ~ {n[3]}")


# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("指数成分月度落地")


def main():
    # 🔴 **退役守卫（2026-10-19，缺陷单 DEF-20261019-04 收尾批）**
    #    ① 它是 **tushare 死通道**（官方 40101 / 自建代理 token 已过期）⇒ 一行也取不到；
    #    ② 它**不在任何执行链**（`日更机械.py` 步骤表零命中；月度成分由
    #       `中证成分区间重建.py` / `中证调样公告落地.py` 走免费源维护）；
    #    ③ 缺口在**判据层面是隐形的**：它直接写 `ducklake_pools.index_weight_monthly`（149,998 行）
    #       却**零源字节**，而 `原始层规则.RULES` 里根本没有 `pools.*` 规则 ⇒ 门禁/原始层质检
    #       结构上看不见它（与 2026-10-14「声明了域、规则表全空 ⇒ 一路 PASS」同型假绿）。
    #    ⇒ 默认拒绝执行（rc=2）；确要按旧口径跑加 `--force-legacy`。
    #    ⚠️ `-h/--help` 放行（CLI 契约：--help 必须 rc=0）。
    if "--force-legacy" not in sys.argv and not any(x in sys.argv for x in ("-h", "--help")):
        print("bad_args: 本脚本已退役（2026-10-19）—— tushare 死通道 + 直接写 pools lake 却零原始层。"
              "替代入口：落地\\中证成分区间重建.py / 落地\\中证调样公告落地.py；"
              "风险警告：直写 pools lake 无原始层承接 ⇒ 不可重建，且门禁结构上看不见（同型假绿）；"
              "确要按旧口径跑，加 --force-legacy", flush=True)
        return 2
    ap = argparse.ArgumentParser()
    ap.add_argument("--index", nargs="+", default=["000906.SH"], help="指数代码(缺省中证800)")
    ap.add_argument("--full", action="store_true", help="全量重拉(替换该指数全部月份)")
    ap.add_argument("--chunks-only", action="store_true",
                    help="跳过分页段,只用日期分块补历史缺失月份(分页段已落库/中继不稳时用)")
    args = ap.parse_args()

    import duckdb
    import tushare as ts

    con = duckdb.connect()                   # DuckLake：MVCC 并发，无"被占用"独占
    con.execute("SET threads=4")
    con.execute("SET memory_limit='4GB'")
    con.execute("SET temp_directory='" + (ROOT / "_state" / "tmp").as_posix() + "'")
    lake_attach(con, "pools", ro=False)      # 写方：自动 USE pool
    con.execute("CREATE TABLE IF NOT EXISTS index_weight_monthly ("
                "index_code VARCHAR NOT NULL, con_code VARCHAR NOT NULL, "
                "trade_date VARCHAR NOT NULL, weight DOUBLE)")

    pro = ts.pro_api(_token())
    pro._DataApi__http_url = URL
    try:
        for idx in args.index:
            if args.chunks_only:
                _chunk_fill_gap(pro, con, idx)
                n = con.execute("SELECT count(*), count(DISTINCT trade_date), min(trade_date), "
                                "max(trade_date) FROM index_weight_monthly WHERE index_code=?",
                                [idx]).fetchone()
                print(f"[{idx}] 补块后库内: {n[0]} 行 / {n[1]} 月 / {n[2]} ~ {n[3]}")
            else:
                pull_index(pro, con, idx, args.full)
    finally:
        con.close()
    # 数据写方钩子：让 backup auto 判断要不要打快照（锚点变了才打）
    notify_backup()


if __name__ == "__main__":
    # 🔴 `sys.exit(...)` 不能省（2026-10-19 实测）：原写法 `_LOG.run(main)` **丢掉 main 的返回值**
    #    ⇒ 退出码恒 0（含退役守卫的 rc=2 与真失败的 rc=1），调用方看不见结论。
    sys.exit(_LOG.run(main))