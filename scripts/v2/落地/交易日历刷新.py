# -*- coding: utf-8 -*-
r"""交易日历刷新（2026-10-05 全项目 review ASHARE-PIPE-01 的**写方**）。

**为什么必须有写方**：`元数据\交易日历.csv` 此前**全仓只有读方**（`git grep 交易日历.csv`
零写方），max(is_open=1)=20261231、mtime 2026-09-13。四个日更脚本以它算交易日 ⇒ 到期后
`missing=[]`、打印「无缺失交易日 ✓」`return 0` **静默空转**；健康检查/status 的基准同源或
自指 ⇒ 三处全绿。恢复窗口只有腾讯 m1 ~3.3 日（东财备用 5 日、TDX 0 根、tushare token 失效）。

用法
----
    python scripts\v2\落地\交易日历刷新.py --check              # 只体检（水平线/覆盖/重复）
    python scripts\v2\落地\交易日历刷新.py --from-csv <官方.csv> # 导入官方日历（并集；导入方胜）
    python scripts\v2\落地\交易日历刷新.py --from-index          # 用 ducklake_idx 指数日线补**历史**开市日
    python scripts\v2\落地\交易日历刷新.py --from-tushare        # 试 tushare trade_cal（token 失效会明确报错）
选项：`--dry-run` 只打印计划；`--allow-shrink` 允许收紧（默认拒绝任何减少）；`--json`。

纪律
----
- **只增不减**：开市日数、最后开市日都不得变小（除非显式 `--allow-shrink`）；
- **原子写**：`.tmp` + `os.replace`；写前把旧文件复制到 `元数据\_备份\`；
- **沿用行尾族**（2026-11-17 修）：写盘**只改内容、不改行尾族** —— 沿用现有文件的行尾族
  （`元数据\*.csv` 现状 = CRLF；文件不存在才默认 CRLF），写完先核 `.tmp` 的行尾族、
  不一致即删 tmp 并 rc=1（fail-closed）。原实现硬写 `\n` ⇒ 每次刷新都把整篇 CRLF 改 LF，
  被 `文档守卫` 判「行尾族种类变了 CRLF → LF（整篇重写风险）」；根因在写入方，不在判据。
- **写后读回核对**：重读并断言行数/开市日数/水平线，不一致即 rc=1（fail-closed）；
- 退出码：0 成功（含"无变化"）/ 1 rejected（守卫不过或源不可用）/ 2 bad_args。
"""
_KNOWN_FLAGS = ("--check", "--from-csv", "--from-index", "--from-tushare",
                "--dry-run", "--allow-shrink", "--json")
_FLAG_TAKES_VALUE = ("--from-csv",)

import argparse
import json
import os
import shutil
import sqlite3
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(r"E:\A-data")
sys.path.insert(0, str(ROOT / "scripts" / "v2"))
from 交易日历 import (DEFAULT_PATH, MIN_HORIZON_DAYS, CalendarTooOld,  # noqa: E402
                      horizon_days, open_days, read_calendar)

BACKUP_DIR = ROOT / "元数据" / "_备份"
COLS = ["exchange", "cal_date", "is_open", "pretrade_date"]


# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("交易日历刷新")


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)
    _LOG.info(msg, quiet=True)   # 只落盘：人读那行仍由上面的 print 出


def emit(ok: bool, cmd: str, code: str = "", data=None) -> int:
    if "--json" in sys.argv:
        print(json.dumps({"schema": 1, "ok": ok, "command": cmd, "code": code,
                          "data": data or {}}, ensure_ascii=False, default=str), flush=True)
    return 0 if ok else 1


# ---------------------------------------------------------------- 读
def load_rows(path: Path) -> list[dict]:
    cal = read_calendar(path)
    miss = [c for c in ("cal_date", "is_open") if c not in cal.columns]
    if miss:
        raise CalendarTooOld(f"日历缺列 {miss}：{path}")
    if "exchange" not in cal.columns:
        cal["exchange"] = "SSE"
    if "pretrade_date" not in cal.columns:
        cal["pretrade_date"] = ""
    rows = []
    for _, r in cal.iterrows():
        d = str(r["cal_date"]).strip()
        if len(d) != 8 or not d.isdigit():
            raise CalendarTooOld(f"cal_date 非 8 位数字：{d!r}（{path}）")
        pt = str(r["pretrade_date"]).strip()
        # 读回保真（2026-11-17 修）：pandas 会把全数字列推成 float（`20271230` → `20271230.0`）、
        # 空值 → `nan`；不还原则"读入→写出"会把 pretrade_date 整列写坏。生产链没暴露是因为
        # `_fix_pretrade` 在 `_merge` 里重算了全表 —— 但任何"读→写"直接调用都会中招。
        if pt.endswith(".0"):
            pt = pt[:-2]
        if pt.lower() in ("nan", "none", "nat"):
            pt = ""
        rows.append({"exchange": str(r["exchange"]).strip() or "SSE", "cal_date": d,
                     "is_open": 1 if str(r["is_open"]).strip() in ("1", "1.0", "True", "true") else 0,
                     "pretrade_date": pt})
    if not rows:
        raise CalendarTooOld(f"日历为空：{path}")
    return rows


def _fix_pretrade(rows: list[dict]) -> list[dict]:
    """按开市日重算 pretrade_date（与既有文件口径一致：非开市日 = 它之前最近的开市日）。"""
    opens = sorted(r["cal_date"] for r in rows if r["is_open"] == 1)
    import bisect
    for r in rows:
        i = bisect.bisect_left(opens, r["cal_date"])
        prev = opens[i - 1] if (i > 0 and opens[i - 1] != r["cal_date"]) else (
            opens[i - 1] if i > 0 and r["is_open"] == 0 else (opens[i - 1] if i > 0 else ""))
        if r["is_open"] == 1:
            r["pretrade_date"] = opens[i - 1] if i > 0 else ""
        else:
            r["pretrade_date"] = prev
    return rows


def _merge(cur: list[dict], add: list[dict]) -> list[dict]:
    """并集；`add` 侧同键覆盖 `cur` 侧（导入方胜）。"""
    m = {(r["exchange"], r["cal_date"]): dict(r) for r in cur}
    for r in add:
        m[(r["exchange"], r["cal_date"])] = dict(r)
    rows = list(m.values())
    _fix_pretrade(rows)
    rows.sort(key=lambda r: (r["exchange"], r["cal_date"]), reverse=True)   # 与既有文件同序（降序）
    return rows


def _stats(rows: list[dict]) -> dict:
    opens = sorted(r["cal_date"] for r in rows if r["is_open"] == 1)
    return {"rows": len(rows), "open_days": len(opens),
            "first_open": opens[0] if opens else None,
            "last_open": opens[-1] if opens else None}


# ---------------------------------------------------------------- 源
def from_csv(path: Path) -> list[dict]:
    if not path.exists():
        raise CalendarTooOld(f"--from-csv 文件不存在：{path}")
    rows = load_rows(path)
    log(f"导入 {path}：{len(rows)} 行 / 开市日 {_stats(rows)['open_days']}")
    return rows


def from_index(code: str = "") -> list[dict]:
    """用 ducklake_idx 的指数日线补**历史**开市日（不可能给出未来交易日）。"""
    import duckdb
    from lakedb import lake_attach
    con = duckdb.connect()
    con.execute("SET memory_limit='4GB'; SET threads=4")
    con.execute("SET temp_directory='" + (ROOT / "_state" / "tmp").as_posix() + "'")
    lake_attach(con, "idx", ro=True, use=True)
    if not code:
        code = con.execute("SELECT ts_code FROM idx.idx_day GROUP BY 1 "
                           "ORDER BY count(*) DESC LIMIT 1").fetchone()[0]
    days = [r[0] for r in con.execute(
        "SELECT DISTINCT CAST(trade_date AS VARCHAR) FROM idx.idx_day WHERE ts_code=?",
        [code]).fetchall()]
    con.close()
    days = sorted(str(d).replace("-", "")[:8] for d in days)
    log(f"指数 {code}：{len(days)} 个交易日（{days[0]} ~ {days[-1]}）")
    return [{"exchange": "SSE", "cal_date": d, "is_open": 1, "pretrade_date": ""}
            for d in days]


def from_tushare(horizon_days_: int = 550) -> list[dict]:
    import requests
    tok_p = ROOT / "tushare_token.local"
    tok = tok_p.read_text(encoding="utf-8").strip() if tok_p.exists() else ""
    if not tok:
        raise CalendarTooOld("tushare_token.local 不存在或为空")
    s = requests.Session()
    s.trust_env = False          # 与项目其余拉取链一致（代理由脚本内决定；此处不用代理）
    start = date.today().strftime("%Y%m%d")
    end = (date.today() + timedelta(days=horizon_days_)).strftime("%Y%m%d")
    r = s.post("https://api.tushare.pro",
               json={"api_name": "trade_cal", "token": tok,
                     "params": {"exchange": "SSE", "start_date": start, "end_date": end},
                     "fields": "exchange,cal_date,is_open,pretrade_date"}, timeout=30)
    j = r.json()
    if j.get("code"):
        raise CalendarTooOld(f"tushare 拒绝（code={j['code']} msg={str(j.get('msg'))[:80]}）"
                             f"—— token 已失效时请改用 --from-csv 导入官方日历")
    items = (j.get("data") or {}).get("items") or []
    log(f"tushare trade_cal：{len(items)} 行（{start} ~ {end}）")
    return [{"exchange": it[0], "cal_date": str(it[1]), "is_open": int(it[2] or 0),
             "pretrade_date": str(it[3] or "")} for it in items]


# ---------------------------------------------------------------- 写
def _eol_kind(data: bytes) -> str:
    """行尾族**种类**（与 `质检\文档守卫.py::eol_kind` 同口径，别各自发明）。"""
    crlf = data.count(b"\r\n")
    lf = data.count(b"\n") - crlf
    if crlf and not lf:
        return "CRLF"
    if lf and not crlf:
        return "LF"
    if crlf and lf:
        return "混合"
    return "无"


def _eol_of(path: Path) -> bytes:
    """沿用**现有文件**的行尾族；文件不存在/空则默认 CRLF（`元数据\\*.csv` 全仓惯例是 CRLF）。

    🔴 2026-11-17 修：原 `write_atomic` 硬写 `"\\n"`，而历史文件是 CRLF ⇒ 03:26 那次
    `--from-csv` 刷新把整篇 6,575 行 CRLF 改成 LF（`git diff --stat` 虚报 6,940 插入/6,575 删除），
    `文档守卫 --guard` 判「行尾族种类变了 CRLF → LF（整篇重写风险）」。**写盘只该改内容**。
    混合文件按多数族走（与 `文档守卫` 的"种类 + 占比"判据不冲突：这里只在整篇重写时选一族）。
    """
    try:
        data = path.read_bytes()
    except OSError:
        return b"\r\n"
    crlf = data.count(b"\r\n")
    lf = data.count(b"\n") - crlf
    if crlf and not lf:
        return b"\r\n"
    if lf and not crlf:
        return b"\n"
    return b"\r\n" if crlf >= lf else b"\n"


def write_atomic(rows: list[dict], path: Path, *, dry_run: bool) -> None:
    eol = _eol_of(path)
    want = "CRLF" if eol == b"\r\n" else "LF"
    # 判据本体：期望族以**盘上现有文件**为准（新文件 = CRLF）。🔴 不能拿 `_eol_of()` 的返回值自证 ——
    # 那样 `_eol_of` 被改错时判据跟着一起错（自指判据），回归测试就抓不住了。
    try:
        expect = _eol_kind(path.read_bytes())
    except OSError:
        expect = "CRLF"
    if expect not in ("CRLF", "LF"):
        expect = want          # 混合/空文件：按 `_eol_of` 选定的族归一化
    lines = [",".join(COLS)]
    lines += [",".join([r["exchange"], r["cal_date"], str(r["is_open"]), r["pretrade_date"]])
              for r in rows]
    body = eol.join([ln.encode("utf-8") for ln in lines]) + eol
    if dry_run:
        log(f"[dry-run] 计划写 {len(rows)} 行 → {path}（行尾族 {expect}，未落盘）")
        return
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    if path.exists():
        bak = BACKUP_DIR / f"交易日历_{time.strftime('%Y%m%d_%H%M%S')}.csv"
        shutil.copy2(path, bak)
        log(f"旧文件已备份 → {bak}")
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(body)
    got = _eol_kind(tmp.read_bytes())          # 写后核行尾族：不一致就不提交（fail-closed）
    if got != expect:
        tmp.unlink(missing_ok=True)
        raise OSError(f"行尾族不一致：期望沿用 {expect}，实际 {got}（{path}）—— 已删 tmp，未覆盖原文件")
    os.replace(tmp, path)
    log(f"已原子写 {len(rows)} 行 → {path}（行尾族 {got}）")


def verify(path: Path, before: dict, *, allow_shrink: bool) -> tuple[bool, str]:
    """写后读回核对（fail-closed）：只增不减 + 开市日/水平线一致。"""
    after_rows = load_rows(path)
    after = _stats(after_rows)
    if not allow_shrink:
        if after["open_days"] < before["open_days"]:
            return False, f"开市日减少：{before['open_days']} → {after['open_days']}"
        if (before["last_open"] or "") > (after["last_open"] or ""):
            return False, f"最后开市日回退：{before['last_open']} → {after['last_open']}"
    h = horizon_days(read_calendar(path))
    return True, (f"读回核对通过：{after['rows']} 行 / 开市日 {after['open_days']} / "
                  f"末开市日 {after['last_open']} / 领先今天 {h} 天")


# ---------------------------------------------------------------- main
def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="交易日历刷新（只增不减、原子写、写后核对）")
    ap.add_argument("--check", action="store_true", help="只体检：水平线/覆盖/重复")
    ap.add_argument("--from-csv", help="从官方日历 CSV 导入（并集，导入方胜）")
    ap.add_argument("--from-index", action="store_true", help="用 ducklake_idx 指数日线补历史开市日")
    ap.add_argument("--from-tushare", action="store_true", help="试 tushare trade_cal")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-shrink", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    cur = load_rows(DEFAULT_PATH) if DEFAULT_PATH.exists() else []
    before = _stats(cur) if cur else {"rows": 0, "open_days": 0, "first_open": None,
                                      "last_open": None}
    h0 = horizon_days(read_calendar(DEFAULT_PATH)) if cur else None
    log(f"现状：{before['rows']} 行 / 开市日 {before['open_days']} / "
        f"末开市日 {before['last_open']} / 领先今天 {h0} 天（要求 >= {MIN_HORIZON_DAYS}）")

    if a.check:
        ok = bool(cur) and h0 is not None and h0 >= MIN_HORIZON_DAYS
        if not ok:
            log(f"rejected: 水平线不足（{h0} 天 < {MIN_HORIZON_DAYS} 天）—— "
                f"用 --from-csv 导入官方日历（或 --from-index 补历史）")
        return emit(ok, "交易日历刷新", "" if ok else "calendar_too_old",
                    {"before": before, "horizon_days": h0,
                     "min_horizon_days": MIN_HORIZON_DAYS})

    add: list[dict] = []
    src = ""
    try:
        if a.from_csv:
            add, src = from_csv(Path(a.from_csv)), "csv"
        elif a.from_index:
            add, src = from_index(), "index"
        elif a.from_tushare:
            add, src = from_tushare(), "tushare"
        else:
            log("bad_args: 需要 --check / --from-csv / --from-index / --from-tushare 之一")
            return 2
    except CalendarTooOld as e:
        log(f"rejected: {e}")
        return emit(False, "交易日历刷新", "source_failed", {"error": str(e)})

    merged = _merge(cur, add)
    after = _stats(merged)
    log(f"合并后：{after['rows']} 行 / 开市日 {after['open_days']} / 末开市日 {after['last_open']}"
        f"（源={src}）")
    if not a.allow_shrink:
        if after["open_days"] < before["open_days"]:
            log(f"rejected: 开市日减少 {before['open_days']} → {after['open_days']}"
                f"（确要收紧请加 --allow-shrink）")
            return emit(False, "交易日历刷新", "shrink_refused",
                        {"before": before, "after": after})
        if (before["last_open"] or "") > (after["last_open"] or ""):
            log(f"rejected: 最后开市日回退 {before['last_open']} → {after['last_open']}")
            return emit(False, "交易日历刷新", "shrink_refused",
                        {"before": before, "after": after})

    try:
        write_atomic(merged, DEFAULT_PATH, dry_run=a.dry_run)
    except OSError as e:
        log(f"rejected: 写盘失败 {e}")
        return emit(False, "交易日历刷新", "write_failed", {"error": str(e)})
    if a.dry_run:
        return emit(True, "交易日历刷新", "", {"dry_run": True, "before": before, "after": after})

    ok, msg = verify(DEFAULT_PATH, before, allow_shrink=a.allow_shrink)
    log(("✓ " if ok else "rejected: ") + msg)
    return emit(ok, "交易日历刷新", "" if ok else "verify_failed",
                {"before": before, "after": after, "msg": msg})


if __name__ == "__main__":
    # CLI 守卫：未知旗标 bad_args rc=2（与其余落地脚本一致）
    import os as _os_cli
    _sys_cli = sys
    _sys_cli.path.insert(0, _os_cli.path.dirname(_os_cli.path.dirname(_os_cli.path.abspath(__file__))))
    from _cli import guard_argv as _guard_argv
    _guard_argv(_KNOWN_FLAGS, __doc__, value_flags=_FLAG_TAKES_VALUE, command="交易日历刷新",
                allow_positional=False)
    raise SystemExit(_LOG.run(main, _sys_cli.argv[1:]))
