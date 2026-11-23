# -*- coding: utf-8 -*-
"""
⑫ 财务质检(ducklake_fin 全链路巡检)
用法：%PY% scripts\v2\质检\财务质检.py [--json] [--self-test]
========================================
检查项:T1 表齐全与行数水位 / **T2 gpcw 当期覆盖率**（相对去年同期行数，fail-closed；
      2026-11-19 收严 —— 旧版只判「期号存在」，2026Q3 只有 4 行空壳仍报 ✓，见 T2 处注释）/
      T3 指标互验抽样
      (ind_calc vs tsh_* 冻结基线,跨源一致性) / T4 公告流新鲜度
      **T6a 财务九视图年集合 ⊇ 事实层年份**（DEF-20261026-39：视图曾是**冻结年列表**，
      唯一重铸入口在链外 + tushare 凭据双死 ⇒ 新一年文件落盘后永远读不到；
      判据 + 重铸入口 = `落地\财务视图重铸.py`）
      **T6b `tsh_*` 冻结基线必须登记**（`_state\财务\冻结基线.json`：库里有未登记的 `tsh_*`
      ⇒ 红；登记水位与表内 `max(end_date)` 不符 ⇒ 红 —— 冻结表不许悄悄与活表并列）
结果写 _state\财务\质检.json 并打印;任何 FAIL 退出码 1。
"""
# ── stdout/stderr 编码兜底（2026-09-30 CLI 审计 P0-1）─────────────────────────
# Windows 下 stdout 为管道/文件时 Python 按 locale(cp936) 编码，打印 ✓/✗/⚠ 会
# UnicodeEncodeError → rc=1 且 --json envelope 丢失（实测 5 例）。统一转 UTF-8。
import sys as _sys_enc
for _stream in (_sys_enc.stdout, _sys_enc.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
_KNOWN_FLAGS = ("--json", "--self-test")   # CLI 参数白名单（2026-09-30 审计 P0-2）

# ── T6 的纯函数（DEF-20261026-39）：放在连接之前，`--self-test` 才能不连库 ----------
import sys as _sys_t6
_sys_t6.path.insert(0, r"E:\A-data\scripts\v2\落地")
FROZEN_REG = r"E:\A-data\_state\财务\冻结基线.json"


def frozen_registry(path=FROZEN_REG) -> dict:
    """读「冻结基线表登记册」（`_state\\财务\\冻结基线.json`）。

    🔴 为什么要这张册（DEF-20261026-39）：`fin.tsh_*` 九表是 tushare 时代的**冻结基线**
    （凭据双死），与**活的** `fin.src_gpcw` 并列暴露在同一库 —— 消费方读到 `tsh_income`
    会以为是当期数据。改表名要写 lake 且会打断 `T3` 的既有对账（它**故意**拿冻结基线当 oracle）
    ⇒ 改由"登记册 + 判据"表达：哪些是冻结的、冻到哪一期、能不能用于当期。
    结构非法 ⇒ 抛（fail-closed，不许当成"没登记"或"全登记"）。
    """
    import json as _j
    doc = _j.loads(open(path, encoding="utf-8").read())
    if not isinstance(doc.get("tables"), list) or not doc["tables"]:
        raise ValueError("冻结基线登记册缺 tables 或为空")
    reg = {}
    for i, it in enumerate(doc["tables"]):
        t = str(it.get("表", "")).strip()
        if not t:
            raise ValueError(f"tables[{i}] 缺『表』")
        if t in reg:
            raise ValueError(f"『表』重复：{t}")
        if not str(it.get("冻结到", "")).strip():
            raise ValueError(f"{t} 缺『冻结到』（没有冻结水位的登记等于没说）")
        reg[t] = it
    return reg


def tsh_marks(reg: dict, live: dict) -> list:
    """**纯函数**：`{表: 登记项}` × `{表: (行数, max(end_date))}` → 逐表判读 `[(表, level, 文案)]`。

    level：`frozen`（登记且水位一致 ⇒ 只在输出里标"冻结 勿用于当期"，**不判红**——
    它是故意的历史基线）/ `drift`（登记水位与表内 max(end_date) 不符 ⇒ FAIL，
    说明有人动过基线或登记过期）/ `unregistered`（库里有 `tsh_*` 却没登记 ⇒ FAIL，
    不许有"没人声明的冻结表"偷偷与活表并列）/ `missing`（登记了但库里没有 ⇒ WARN）。
    另外给出"落后活源"的年份差，供人一眼判断它还有没有当期价值。
    """
    out = []
    for t, (n, mx) in sorted(live.items()):
        it = reg.get(t)
        if it is None:
            out.append((t, "unregistered",
                        f"库内有 {t}（{n:,} 行，max(end_date)={mx}）但**未在冻结基线登记册里登记** "
                        f"—— 冻结表必须显式声明（否则与活表并列、消费方会当当期数据用）"))
            continue
        want = str(it.get("冻结到", "")).replace("-", "")[:8]
        if str(mx or "") != want:
            out.append((t, "drift", f"{t}: 登记『冻结到={want}』但表内 max(end_date)={mx} ⇒ "
                                    f"**基线被动过或登记过期**，先确认再更新登记册"))
        else:
            out.append((t, "frozen", f"{t}: 冻结基线（冻结到 {want}，{n:,} 行）—— "
                                     f"**勿用于当期**，活数据看 src_gpcw/ind_calc"))
    for t in sorted(set(reg) - set(live)):
        out.append((t, "missing", f"{t}: 登记册有、库里读不到（改名/删表 ⇒ 更新登记册）"))
    return out


#: T2 覆盖率阈值（2026-11-19 定）。依据 = `src_gpcw` 全部 121 期实测：**同比同季**（同年
#: 上一季类型，如 20260930 vs 20250930）覆盖率在 2010 年后 116 组里最小 **100.0%**（除本次空壳）、
#: 均值 106.1% —— 季度申报家数逐年只增不减，取 90% 留 10pp 余量，既不误杀正常波动
#: （2010+ 无一例低于 100%），又能把「4 行空壳 / 半批」这类实质缺期钉死（0.1% / 54.8%）。
COVER_MIN_RATIO = 0.90


def _yoy_period(period: str) -> str:
    """去年的同季报告期（`20260930` → `20250930`）。"""
    return str(int(period[:4]) - 1) + period[4:]


def period_coverage(counts: dict, exp, min_ratio: float = COVER_MIN_RATIO):
    """**纯函数**：当期（应到披露期 `exp`）的**行数覆盖率**判读 —— T2 收严后的判据本体。

    为什么不再判「期号存在」（2026-11-19 实测教训）：2026Q3 通达信源侧 `gpcw20260930.zip`
    只发来 4 家公司（源侧空壳，解析没错），`MAX(period) >= EXP` 恒真 ⇒ 财务质检 17 项全绿，
    而 `v_gpcw_core` 当期从 5,568 行掉到 **4 行（-99.9%）**。判据必须看**行数**、要有**锚点**。

    - `counts`：`{period: rows}`（`period` = `YYYYMMDD` 字符串）
    - 锚点 = **去年同季**（`_yoy_period`）；库里没有去年同季 ⇒ 退到 `< exp` 的最近一期；
      两者都没有 ⇒ **判红**（没有锚点就没法证明当期是全的，fail-closed）
    - 判绿条件：`n_exp >= min_ratio * n_anchor`（`n_anchor > 0`）
    - `exp is None`（尚未到任何披露期）⇒ 判绿并说明「无到期期次」（不是"数据没问题"）

    返回 `(ok, detail, meta)`；`meta` 供调用方留痕（`anchor` / `ratio` / `n_exp`）。
    """
    counts = {str(k): int(v) for k, v in counts.items()}
    if exp is None:
        return True, "无到期期次（尚未过披露截止日+30 天宽限）", {"anchor": None}
    n_exp = counts.get(str(exp), 0)
    anchor = _yoy_period(str(exp))
    if anchor not in counts:
        priors = [p for p in counts if p < str(exp)]
        anchor = max(priors) if priors else None
    if anchor is None:
        return False, f"当期 {exp} {n_exp:,} 行，但库内没有任何更早的期可做锚点 ⇒ 判红（fail-closed）", \
            {"anchor": None, "n_exp": n_exp}
    n_anchor = counts[anchor]
    if n_anchor <= 0:
        return False, f"当期 {exp} {n_exp:,} 行 / 锚点 {anchor} 0 行（锚点自身是空的）⇒ 判红", \
            {"anchor": anchor, "n_exp": n_exp}
    ratio = n_exp / n_anchor
    ok = n_exp > 0 and ratio >= min_ratio
    detail = (f"当期 {exp} {n_exp:,} 行 / 锚点 {anchor} {n_anchor:,} 行 = {ratio:.2%}"
              f"（阈值 {min_ratio:.0%}）")
    if not ok:
        detail += " ⇒ **当期实质缺期**（源侧空壳/半批，或落地退化）；补数见 落地\\财务东财补期.py"
    return ok, detail, {"anchor": anchor, "ratio": round(ratio, 6), "n_exp": n_exp}


def t2_verdict(counts: dict, exp, min_ratio: float = COVER_MIN_RATIO):
    """**纯函数**：T2 的综合判读 —— **应到期** 与 **库内最新期** 两处覆盖率都不许塌。

    为什么还要判「库内最新期」（2026-11-19 实测踩到的第二重盲区）：
    `expected_period()` 带 **+30 天宽限**（三季报 10/31 截止 ⇒ 11/30 才"应到"），
    而 `20260930` 的空壳（4 行）在 11-19 就已经躺在库里 —— 只判"应到期"的话，
    一次明确的缺期能光明正大绿到 11-30；等它"应到"之后，只要期号存在也照样绿（旧判据）。
    故：**库里已经有的期**就必须是全的，与披露宽限期无关。

    返回 `(ok, detail, meta)`；`meta` = `{期: period_coverage 的 meta}`。
    """
    counts = {str(k): int(v) for k, v in counts.items()}
    latest = max(counts) if counts else None
    targets = []                                     # [(标签, 期)]
    if exp is not None:
        targets.append(("应到期", str(exp)))
    if latest is not None and (exp is None or str(latest) not in (str(exp),)):
        targets.append(("库内最新", str(latest)))
    if not targets:
        return False, "库内没有任何期次（src_gpcw 空表）", {}
    oks, details, metas = [], [], {}
    for label, p in targets:
        o, d, m = period_coverage(counts, p, min_ratio)
        oks.append(o)
        details.append(f"{label} {d}")
        metas[p] = m
    return all(oks), "；".join(details), metas


def _self_test() -> int:
    """T6 的**能变红**回归（DEF-20261026-39）+ T2 覆盖率回归（2026-11-19 收严）。不连库、不联网。

    负例化身：把 `tsh_marks` 的 `drift` 分支删掉 ⇒ ② 红；把 `unregistered` 分支删掉 ⇒ ③ 红；
    让 `frozen_registry` 不问必填 ⇒ ④ 红。
    """
    import json as _j
    import tempfile
    from pathlib import Path

    ok = True

    def ck(name, cond, extra=""):
        nonlocal ok
        print(("  [OK]   " if cond else "  [FAIL] ") + name + ("" if cond else f"  {extra}"))
        ok = ok and cond

    reg = {"tsh_income": {"表": "tsh_income", "冻结到": "20260630"}}
    live_ok = {"tsh_income": (417258, "20260630")}
    m1 = tsh_marks(reg, live_ok)
    ck("① 登记且水位一致 ⇒ frozen（不判红，只在输出里标『勿用于当期』）",
       len(m1) == 1 and m1[0][1] == "frozen" and "勿用于当期" in m1[0][2], m1)
    m2 = tsh_marks(reg, {"tsh_income": (417258, "20260930")})
    ck("②🔴 表内水位 20260930 而登记 20260630 ⇒ drift（基线被动过/登记过期）",
       m2[0][1] == "drift", m2)
    m3 = tsh_marks(reg, {**live_ok, "tsh_newthing": (10, "20260101")})
    ck("③🔴 库里有未被登记册声明的 tsh_* ⇒ unregistered（不许冻结表偷偷与活表并列）",
       any(x[0] == "tsh_newthing" and x[1] == "unregistered" for x in m3), m3)
    ck("④ 登记册有、库里没有 ⇒ missing（WARN 级，提示更新登记册）",
       tsh_marks({**reg, "tsh_gone": {"表": "tsh_gone", "冻结到": "20260630"}},
                 live_ok)[-1][1] == "missing", "missing")

    def _raises(doc) -> bool:
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "reg.json"
            p.write_text(_j.dumps(doc, ensure_ascii=False), encoding="utf-8")
            try:
                frozen_registry(p)
            except ValueError:
                return True
        return False

    ck("⑤ 坏登记册必须抛：缺 tables / 缺『冻结到』/ 表名重复",
       _raises({"tables": []}) and _raises({"tables": [{"表": "x"}]})
       and _raises({"tables": [{"表": "x", "冻结到": "1"}, {"表": "x", "冻结到": "1"}]}), "bad-reg")
    # ⑥ 现网登记册本身必须可解析（否则 T6b 一上线就红，且分不清是谁的错）
    try:
        _reg = frozen_registry()
        ck(f"⑥ 现网登记册可解析（{len(_reg)} 张冻结表）", len(_reg) >= 8, len(_reg))
    except Exception as e:                                        # noqa: BLE001
        ck("⑥ 现网登记册可解析", False, f"{type(e).__name__}: {e}")

    # ── T2 覆盖率判据（2026-11-19 收严）：每条都是「旧判据『期号存在即绿』会漏掉」的形态 ──
    ok1, d1, _ = period_coverage({"20260630": 5568, "20250630": 5545}, "20260630")
    ck("⑦ 正常期 5,568 / 去年同期 5,545 = 100.4% ⇒ 绿", ok1, d1)
    ok2, d2, _ = period_coverage({"20260930": 4, "20250930": 5470}, "20260930")
    ck("⑧🔴 源侧空壳期（4 行 / 去年同期 5,470 = 0.07%）⇒ 必须红", not ok2 and "0.07%" in d2, d2)
    ok3, d3, _ = period_coverage({"20250630": 5545}, "20260630")
    ck("⑨🔴 当期完全缺失（只有去年期）⇒ 必须红", not ok3, d3)
    ok4, d4, _ = period_coverage({"20260930": 3000, "20250930": 5470}, "20260930")
    ck("⑩🔴 半批（3,000 / 5,470 = 54.84%）⇒ 必须红", not ok4, d4)
    ok5a, _, _ = period_coverage({"20260930": 4900, "20250930": 5470}, "20260930")
    ok5b, _, _ = period_coverage({"20260930": 5000, "20250930": 5470}, "20260930")
    ck("⑪ 阈值位置钉死：89.58% 红 / 91.41% 绿（阈值 90%）", (not ok5a) and ok5b,
       f"{ok5a}/{ok5b}")
    ok6, d6, _ = period_coverage({"20260930": 5809}, "20260930")
    ck("⑫ 无任何锚点（库内无更早期）⇒ 不判绿（fail-closed）", not ok6, d6)
    ok7, d7, _ = period_coverage({"20260630": 5568}, None)
    ck("⑬ 未到期（exp=None）⇒ 绿且说明『无到期期次』", ok7 and "无到期期次" in d7, d7)
    ok8, _, m8 = period_coverage({"20261231": 5500, "20270331": 5600}, "20270331")
    ck("⑭ 缺同比期 ⇒ 退到最近上期当锚点（锚点写进 meta，判据不静默）",
       ok8 and m8["anchor"] == "20261231", f"{ok8}/{m8}")
    # ⑮~⑰：T2 的**第二重盲区**回归（宽限期内已到库的空壳也必须红）
    ok9, d9, _ = t2_verdict({"20250630": 5545, "20260630": 5568, "20260930": 4},
                            "20260630")
    ck("⑮🔴 应到期(20260630)达标、但库内最新期 20260930 只有 4 行 ⇒ 必须红",
       (not ok9) and "20260930" in d9, d9)
    ok10, d10, _ = t2_verdict({"20250630": 5545, "20260630": 5568}, "20260630")
    ck("⑯ 应到期达标且无更新空壳期 ⇒ 绿", ok10, d10)
    ok11, d11, _ = t2_verdict({"20250630": 5545, "20260630": 5000, "20260930": 5500},
                              "20260630")
    ck("⑰ 应到期偏低（5,000/5,545=90.17% 刚过线）且最新期正常 ⇒ 绿（阈值不误杀）",
       ok11, d11)
    print("财务质检自检：%s" % ("通过（17 例）" if ok else "不通过"))
    return 0 if ok else 1


# CLI 守卫（2026-09-30 CLI 审计 P0-2）：-h/--help 打印用法退出 0；未知旗标 bad_args 退出 2
# （此前既不认 --help、也不拦未知参数，传 --help 会直接执行主流程）
import os as _os_cli, sys as _sys_cli
_sys_cli.path.insert(0, _os_cli.path.dirname(_os_cli.path.dirname(_os_cli.path.abspath(__file__))))
from _cli import guard_argv as _guard_argv
_guard_argv(_KNOWN_FLAGS, __doc__, value_flags=(), command='财务质检',
            allow_positional=False)
if "--self-test" in _sys_cli.argv:     # 判据自检：不连库、不联网（DEF-20261026-39）
    _sys_cli.exit(_self_test())

import os, sys, json, time
from datetime import datetime, timedelta
import duckdb

sys.path.insert(0, r"E:\A-data\scripts\v2")
from lakedb import LAKES, lake_attach                    # noqa: E402

# 2026-09-29 DuckLake 化：财务库 = ducklake_fin（catalog.db + parquet 数据）；
# 旧 financial.duckdb 保留作回滚（ADATA_DB_MODE=legacy 可一键切回）
FIN_DIR = LAKES["fin"].catalog.parent
FDB = LAKES["fin"].legacy
OUT = r"E:\A-data\_state\财务\质检.json"
TODAY = time.strftime("%Y%m%d")

checks, failed = {}, 0


# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("财务质检")
_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）


def check(name, ok, detail):
    global failed
    checks[name] = {"ok": bool(ok), "detail": detail}
    if not ok:
        failed += 1
    print(f"  [{'✓' if ok else '✗'}] {name}: {detail}", flush=True)


def note(name, detail):
    """提示项：进 checks 供人读，但**不参与 failed**（披露静默期/外部更新节奏属正常，
    判成 FAIL 只会训练人忽略告警 —— 同 status「落后按更新节奏判」的教训）。"""
    checks[name] = {"ok": True, "detail": detail, "advisory": True}
    print(f"  [i] {name}: {detail}", flush=True)


def expected_period(today, grace_days=30):
    """最近一个「已过披露截止日 + 宽限」的报告期（period 口径 = 季度末 YYYYMMDD）。

    披露截止：Q1→4/30、半年报→8/31、三季报→10/31、年报→次年 4/30。
    宽限 30 天是刻意的：截止日刚过就要求库里有数据会误报（源侧有滞后）。
    """
    y = int(today[:4])
    t = datetime.strptime(today, "%Y%m%d")
    cands = [p for p, dl in ((f"{y}0331", f"{y}0430"), (f"{y}0630", f"{y}0831"),
                             (f"{y}0930", f"{y}1031"), (str(y - 1) + "1231", f"{y}0430"))
             if t >= datetime.strptime(dl, "%Y%m%d") + timedelta(days=grace_days)]
    return max(cands) if cands else None


con = duckdb.connect()
lake_attach(con, "fin", alias="fin2", ro=True, use=True)   # 只读；原代码用无前缀表名
print(f"财务质检 {TODAY}", flush=True)

# T1 表齐全与水位
for t, lo in [("tsh_income", 400_000), ("tsh_fina_indicator", 500_000),
              ("src_gpcw", 300_000), ("ind_calc", 300_000)]:
    n = con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
    check(f"T1.{t}", n >= lo, f"{n:,} 行(水位 {lo:,})")

# T2 gpcw 当期覆盖率（2026-11-19 收严，**取代**「期号存在即绿」）：
# 旧判据（2026-10-03 MINE-02 版）写 `MAX(period) >= EXP` —— 只要该**期号**在表里就恒真。
# 2026-11-19 实测打脸：通达信源侧 `gpcw20260930.zip` 只发来 4 家公司（源侧空壳），
# `MAX(period)=20260930 >= EXP` ⇒ 17 项全绿，而 `v_gpcw_core` 当期 5,568 → **4 行（-99.9%）**，
# 缺口静默挂了 61 天。现判据 = **行数覆盖率**，且同时判两处（`t2_verdict`）：
#   ① **应到期** `EXP`（`expected_period`）相对去年同期同季（无则最近上期）的覆盖率；
#   ② **库内最新期**（`latest` > `EXP` 时）—— 30 天披露宽限让"应到期"落后于库里已有的期，
#      2026-11-19 实测：`EXP=20260630`（Q3 的 10/31 截止 +30 天 = 11/30 才"应到"），
#      而 20260930 的空壳早就躺在库里 ⇒ 只判 ① 会一直绿到 11-30。
# 阈值 `COVER_MIN_RATIO`（依据见该常量注释）；判据本体 = 纯函数 `period_coverage` / `t2_verdict`
# （`--self-test` ⑦~⑰ 钉死「空壳/缺失/半批/无锚点/宽限期内空壳」必须红的形态）。
EXP = expected_period(TODAY)
_counts = {str(_p): int(_n) for _p, _n in con.execute(
    "SELECT period, COUNT(*) FROM src_gpcw GROUP BY 1").fetchall()}
_ok, _detail, _meta = t2_verdict(_counts, EXP)
check("T2.gpcw当期覆盖率", _ok, _detail)
note("T2b.gpcw期集合", f"库内 {len(_counts)} 期，最新 {max(_counts) if _counts else '无'}；"
                      f"应到披露期 {EXP}，锚点 "
                      + "；".join(f"{k}→{v.get('anchor')}" for k, v in _meta.items()))

# T3 指标互验抽样:roe/grossprofit_margin/netprofit_margin 与冻结基线逐值比对
pairs = con.execute("""
    WITH g AS (SELECT code, period, roe, grossprofit_margin, current_ratio FROM ind_calc),
         b AS (SELECT ts_code, end_date, ann_date, update_flag, roe,
                      grossprofit_margin, current_ratio,
                      split_part(ts_code, '.', 1) AS code
               FROM tsh_fina_indicator WHERE end_date >= '20240101')
    SELECT COUNT(*) AS n,
           AVG(CASE WHEN ABS(g.roe - b.roe) <= 0.01 * GREATEST(ABS(b.roe), 1e-9)
                    THEN 1.0 ELSE 0.0 END) AS roe_ok,
           AVG(CASE WHEN ABS(g.grossprofit_margin - b.grossprofit_margin)
                        <= 0.001 * GREATEST(ABS(b.grossprofit_margin), 1e-9)
                    THEN 1.0 ELSE 0.0 END) AS gpm_ok
    FROM g JOIN b ON g.code=b.code AND g.period=b.end_date
    WHERE g.roe IS NOT NULL AND b.roe IS NOT NULL""").fetchone()
check("T3.roe互验", pairs[1] >= 0.90,
      f"n={pairs[0]:,} 一致率 {float(pairs[1]):.1%}(阈值 90%)")
check("T3.毛利率互验", pairs[2] >= 0.95, f"一致率 {float(pairs[2]):.1%}(阈值 95%)")

# T4 公告流新鲜度:ann_* 最新公告日距今天数（静默期属正常 ⇒ **提示项**，不判失败）
# 2026-10-03 review MINE-02：原先写 `check(f"T4.{t}", True, ...)` 恒真 —— 表格里的 ✓ 是假的。
for t in ["ann_forecast", "ann_express", "ann_disclosure"]:
    d = con.execute(f"SELECT MAX(ann_date) FROM {t}").fetchone()[0]
    age = (datetime.strptime(TODAY, "%Y%m%d")
           - datetime.strptime(d, "%Y%m%d")).days if d else 999
    note(f"T4.{t}", f"最新公告 {d}({age} 天前;披露季外空窗属正常)")

# T4b 公告域（ducklake_ann，2026-10-05 新增）：这三张表现在是 ann_master 的**投影**
# ⇒ 真正的水位在 ann_master，逐日账本在 ann_import_log。
# 判据分两档：水位只提示（静默期正常），**账本异常日**列出来（partial/fail 重跑自愈）。
try:
    lake_attach(con, "ann", alias="ann", ro=True, use=False)
    n_ann, last_ann = con.execute(
        "SELECT count(*), max(ann_date) FROM ann.ann_master").fetchone()
    age = (datetime.strptime(TODAY, "%Y%m%d")
           - datetime.strptime(last_ann, "%Y%m%d")).days if last_ann else 999
    note("T4b.ann_master", f"全量公告 {n_ann:,} 行，最新公告日 {last_ann}（{age} 天前）")
    bad = con.execute("""SELECT ann_date, status, n_rows, src_total FROM ann.ann_import_log
                         WHERE status <> 'ok' ORDER BY ann_date DESC LIMIT 5""").fetchall()
    n_bad = con.execute(
        "SELECT count(*) FROM ann.ann_import_log WHERE status <> 'ok'").fetchone()[0]
    if n_bad:
        note("T4b.ann_ledger",
             f"账本异常 {n_bad} 天（最近 {[f'{d}({s}:{n}/{t})' for d, s, n, t in bad]}）"
             f" —— 重跑 落地\\公告日更.py 对应窗口自愈")
    else:
        note("T4b.ann_ledger", "逐日账本全部 ok")
except Exception as e:                                            # noqa: BLE001
    note("T4b.ann", f"公告域不可挂载/未建库：{str(e)[:120]}")

# T5 财务 PIT 事件表守恒（2026-10-03 review C-3）：
# 正本 lag_p/ly 用 ASOF **LEFT** JOIN ⇒ ly 行数必须等于 ttm 行数。
# inner ASOF 会丢掉无匹配的左行（实测 ttm 309,606 → ly 254,774，丢 54,832 = 17.7%），
# 而消费侧 ASOF 会为缺行沿用上一期事件 ⇒ 静默偏差。此判据专抓"LEFT 被改回 inner"。
PV_SQL = r"E:\A-data\apps\strategy\fin_sql\fin_point_views.sql"
try:
    _pv = open(PV_SQL, encoding="utf-8").read()
    _head = _pv[_pv.index("WITH v AS ("):_pv.index("ev1 AS (")].rstrip().rstrip(",")
    n_ttm, n_ly = con.execute(
        _head + "\nSELECT (SELECT COUNT(*) FROM ttm) AS n_ttm, "
                "(SELECT COUNT(*) FROM ly) AS n_ly").fetchone()
    check("T5.PIT事件级守恒(ly==ttm)", n_ttm == n_ly,
          f"ttm={n_ttm:,} ly={n_ly:,} 差 {n_ttm - n_ly:,}（inner ASOF 丢行 ⇒ 必须为 0）")
except Exception as e:                                        # noqa: BLE001
    check("T5.PIT事件级守恒(ly==ttm)", False, f"正本 SQL 重放失败: {str(e)[:120]}")

n_ev = con.execute("SELECT COUNT(*) FROM fin_ttm_ev").fetchone()[0]
try:
    _meta = con.execute("SELECT rows_ttm FROM fin_point_meta").fetchone()[0]
except Exception:                                             # noqa: BLE001
    _meta = None
check("T5.物化表与记账一致", _meta is not None and n_ev == _meta,
      f"fin_ttm_ev={n_ev:,} fin_point_meta.rows_ttm={_meta}（改了正本没重放即在此红）")
n_null_lag = con.execute(
    "SELECT COUNT(*) FROM fin_ttm_ev WHERE ttm_lag IS NULL").fetchone()[0]
note("T5.滞后缺失行", f"{n_null_lag:,} 行 ttm_lag 为 NULL（LEFT 语义下的正常缺期；"
                      f"inner 版本此数恒 0 = 可疑信号）")

# ── T6 九张财务视图：**年集合必须 ⊇ 事实层实际年份**（DEF-20261026-39）───────────
# 病灶：`biz` 里那 9 个视图是**冻结年列表**（`read_parquet(main.list_value('…2026.parquet'))`），
# 而唯一的重铸入口 `落地\财务数据落地.py::register_views()` 在链外 + tushare 凭据双死 ⇒
# 落一个新年的文件进事实层，视图**永远读不到**，且门禁「lake 视图路径」只判"路径是否存在"。
# 判据两半：① 视图是**目录扫描**形态（新文件自动可见）；② 年集合 ⊇ 事实层年份。
try:
    import importlib.util as _ilu
    _fv_p = r"E:\A-data\scripts\v2\落地\财务视图重铸.py"
    _sp = _ilu.spec_from_file_location("_fv_t6", _fv_p)
    _fv = _ilu.module_from_spec(_sp)
    _sp.loader.exec_module(_fv)
    lake_attach(con, "biz", alias="biz2", ro=True, use=False)
    _vsql = {}
    for _d, _sc, _n, _q in con.execute(
            "SELECT database_name, schema_name, view_name, sql FROM duckdb_views() "
            "WHERE database_name='biz2'").fetchall():
        _vsql[_n] = _q
    _gaps = _fv.year_gaps(_vsql)
    _scan = [t for t in _fv.TABLES if _fv.is_dir_scan(_vsql.get(t, ""))]
    check("T6a 财务九视图年集合 ⊇ 事实层年份", not _gaps,
          f"目录扫描 {len(_scan)}/9 个视图"
          + ("；**缺口**：" + "；".join(
              f"{g['view']}[{g['mode']}] 缺 {g['missing'][:5]}" for g in _gaps[:4])
             + f" ⇒ 重铸：`%PY% {_fv_p} --dry-run` 先看，再 `%PY% {_fv_p}`（写 biz lake catalog）"
             if _gaps else ""))
    if len(_scan) < len(_fv.TABLES):
        note("T6a′ 仍用冻结年列表的视图", f"{[t for t in _fv.TABLES if t not in _scan]}"
                                         f"（**今日**年集合齐全，但新一年文件落盘后不会再被读到 ——"
                                         f"缺的这条判据是「年列表是否覆盖未来年」，结构上只能靠"
                                         f"目录扫描消除；重铸命令见 T6a 的 detail）")
except Exception as e:                                            # noqa: BLE001
    check("T6a 财务九视图年集合 ⊇ 事实层年份", False,
          f"判据自身异常（不许静默当通过）：{type(e).__name__}: {str(e)[:140]}")

# ── T6b `tsh_*` 冻结基线必须有登记（DEF-20261026-39 第 2 条）────────────────────
try:
    _reg = frozen_registry()
    _live = {}
    for _t in [r[0] for r in con.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_catalog='fin' "
            "AND table_name LIKE 'tsh_%' ORDER BY 1").fetchall()]:
        try:
            _n, _mx = con.execute(f"SELECT count(*), max(end_date) FROM {_t}").fetchone()
            _live[_t] = (int(_n or 0), str(_mx or ""))
        except Exception:                                         # noqa: BLE001
            _live[_t] = (0, "无 end_date 列")
    _marks = tsh_marks(_reg, _live)
    _bad = [(t, lv, msg) for t, lv, msg in _marks if lv in ("unregistered", "drift")]
    for _t, _lv, _msg in _marks:
        if _lv == "frozen":
            note(f"T6b.{_t}", _msg)
    check("T6b tsh_* 冻结基线已登记且水位一致", not _bad,
          "；".join(m for _t, _lv, m in _bad[:4]) if _bad
          else f"{len(_reg)} 张冻结表全部已登记、水位一致（**勿用于当期**）")
except Exception as e:                                            # noqa: BLE001
    check("T6b tsh_* 冻结基线已登记且水位一致", False,
          f"判据自身异常（不许静默当通过）：{type(e).__name__}: {str(e)[:140]}")

con.close()
os.makedirs(os.path.dirname(OUT), exist_ok=True)
json.dump({"date": TODAY, "failed": failed, "checks": checks},
          open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print(f"完成:{len(checks)} 项,失败 {failed} → {OUT}", flush=True)
if "--json" in sys.argv:
    print(json.dumps({"schema": 1, "ok": not failed, "command": "财务质检",
                      "data": {"date": TODAY, "checks": checks, "failed": failed}}))
sys.exit(1 if failed else 0)
