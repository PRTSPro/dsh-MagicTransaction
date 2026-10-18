# -*- coding: utf-8 -*-
r"""原始层质检 —— 「lake 有数据 ⇒ 原始层必须有源原样字节」的机械判据。

为什么立这条判据（2026-10-13 老板指示）
=========================================
规则：**进 DuckLake 的数据，必须先落原始层（源原样字节）**（见 `scripts\v2\原始层.py`）。
没有判据的规则等于没有规则 —— 本仓踩过的坑都是"约定写了、判据没有、静默失效"。

判据
=====
    RW-1 覆盖      规则表（`原始层规则.py`）里每个域：**lake 有数据的日子 ⇒ 原始层必须有文件**
    RW-2 字节      抽样：`gunzip(文件)` 的 sha256 == `.meta` 登记值（篡改/截断必红）
    RW-3 新鲜度     各域原始层最新日 vs 该域 lake 水位（落后超容差 = WARN）
    RW-4 缺口账本   **已接受缺口**必须显式登记（区分「存量不补」与「真回归」）

⚠️ **两种红的语义不同，不许混**：
   - 「已接受缺口」里的 = 登记在案的存量（如公告历史），**只报数、不判红**；
   - 不在账本里的 = **真缺口** ⇒ FAIL，补拉任务该修。
   账本在 `_state\原始层\已接受缺口.json`，补拉修好后必须**从账本里删掉**
   （否则判据会一直替它遮掩 —— 那就是静默降级）。

跑法
=====
    %PY% scripts\v2\质检\原始层质检.py                # 全判据
    %PY% scripts\v2\质检\原始层质检.py --self-test    # 合成负例自证"能红"
    %PY% scripts\v2\质检\原始层质检.py --json

退出码：0 通过 / 1 有 FAIL / 2 用法错
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(r"E:\A-data")
sys.path.insert(0, str(ROOT / "scripts" / "v2"))

import duckdb  # noqa: E402

import 原始层 as RAW            # noqa: E402
import 原始层规则 as RULES      # noqa: E402
from lakedb import lake_attach  # noqa: E402

LEDGER = ROOT / "_state" / "原始层" / "已接受缺口.json"
SAMPLE_N = 20                   # RW-2 抽样份数
#: `--only <规则名>` 的窄化开关（`main()` 解析后设置；None = 不窄化，行为与旧版逐位相同）。
#: 加它的理由：本域全量 200s+，而"只想核一个新域"（P0-1 的 `idx.day`、P0-2 的 `xdxr`）也得跑全量
#: —— 独立验收那轮甚至跑到 26 分钟零输出（实测吃 1084s CPU，是**慢不是死**）。窄化只是**读数窗口**，
#: **不改任何判据口径**。
_ONLY_RULE: str | None = None
FRESH_TOL_DAYS = 3              # RW-3 容差（自然日）


# ---------------------------------------------------------------- 缺口账本

def load_ledger() -> dict:
    if not LEDGER.exists():
        return {}
    try:
        return json.loads(LEDGER.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ 缺口账本解析失败（{e}）—— 按空账本处理（会把存量算成缺口）")
        return {}


def save_ledger(doc: dict) -> None:
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    tmp = LEDGER.with_name(LEDGER.name + ".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, LEDGER)


def init_date_for(domain: str) -> str:
    """某域的"上线日"（原始层从这天起才要求有文件）—— 从 `原始层规则.INIT_HINT` 取。"""
    return str(RULES.INIT_HINT.get(domain, "2026-10-13"))


def init_ledger(uncovered_by_rule: dict) -> dict:
    """初始化账本：把**当前**的缺口一次性登记为"已接受存量"。

    ⚠️ 只在首次上线时用（把"上线前的历史"与"上线后的回归"分开）。
    每次调用都会**重建**（不追加），并把首登日写进 `init_date`（`@INIT` 的语义来源）。
    """
    doc = {
        "_说明": "原始层已接受缺口账本：这里登记的日子不判 FAIL（存量不补）；"
                 "补拉修好后必须删除对应条目，否则判据会替它遮掩。",
        "init_date": min((init_date_for(r["domain"]) for r in RULES.RULES),
                         default="2026-10-13"),
        "rules": {},
    }
    for k, v in (uncovered_by_rule or {}).items():
        days = sorted({str(x) for x in (v or []) if x})   # ⚠️ 必须是一维日期字符串列表
        if days:
            doc["rules"][k] = {"accepted": days, "n": len(days)}
    return doc


# ---------------------------------------------------------------- lake 侧

def lake_days(con, key: str, table: str, date_col: str) -> list[str]:
    """列出某表"有数据的日子"（YYYY-MM-DD）。date_col 为空时尝试 ts/time。"""
    alias = lake_attach(con, key, ro=True, use=False)
    cols = [r[0] for r in con.execute(
        "select column_name from information_schema.columns "
        f"where table_catalog='{alias}' and table_schema='main' and table_name='{table}'"
    ).fetchall()]
    if not cols:
        return []
    pick = ""
    for cand in ([date_col] if date_col else []) + ["trade_date", "date", "ann_date",
                                                    "pub_date", "ts", "funding_time"]:
        if cand and cand in cols:
            pick = cand
            break
    if not pick:
        return []
    # ⚠️ 日期类型三种：DATE / VARCHAR('YYYYMMDD') / TIMESTAMP —— 统一成 'YYYY-MM-DD'
    # 🔴 2026-10-13 修：**TIMESTAMP 列必须先 CAST 成 DATE 再格式化**。原先只对
    # `ts/funding_time/time` 走 `strftime(CAST(... AS DATE))`，其余一律
    # `replace(CAST(col AS VARCHAR),'-','')` ⇒ 对 `updated_at`（TIMESTAMP）会得到
    # `20261013 15:22:23`（**时间部分没被去掉**）⇒ 与原始层目录名对不上 ⇒
    # 该规则的逐日覆盖**空转**（实测 `fut.contract` 报 "lake 0 天"）。
    # 判据：任何 TIMESTAMP 作 `date_col` 的规则都应正常归一（本条不影响 DATE/VARCHAR 列）。
    _TS_COLS = ("ts", "funding_time", "time", "updated_at")
    expr = (f"CAST(strftime(CAST(\"{pick}\" AS DATE), '%Y-%m-%d') AS VARCHAR)"
            if pick in _TS_COLS
            else f"replace(CAST(\"{pick}\" AS VARCHAR), '-', '')" if pick.endswith("_date") or pick == "date"
            else f"replace(CAST(\"{pick}\" AS VARCHAR), '-', '')")
    rows = con.execute(
        f"select distinct {expr} as d from {alias}.\"{table}\" where \"{pick}\" is not null"
    ).fetchall()
    out = []
    for (d,) in rows:
        d = str(d).replace("-", "")
        if len(d) == 8 and d.isdigit():
            out.append(f"{d[:4]}-{d[4:6]}-{d[6:8]}")
    return sorted(set(out))


def lake_idents_of_day(con, key: str, table: str, date_col: str, day: str,
                       id_col: str) -> list[str]:
    """某一天里 lake 出现过的**标识列取值**（加密的 symbol 等；PRD 用 ident_lag 时）。"""
    alias = lake_attach(con, key, ro=True, use=False)
    cols = [r[0] for r in con.execute(
        "select column_name from information_schema.columns "
        f"where table_catalog='{alias}' and table_schema='main' and table_name='{table}'"
    ).fetchall()]
    if id_col not in cols:
        return []
    pick = date_col if date_col in cols else (
        "ts" if "ts" in cols else ("funding_time" if "funding_time" in cols else ""))
    if not pick:
        return []
    expr = f"strftime(CAST(\"{pick}\" AS DATE), '%Y%m%d')" if pick in ("ts", "funding_time") \
        else f"replace(CAST(\"{pick}\" AS VARCHAR), '-', '')"
    rows = con.execute(
        f"select distinct \"{id_col}\" from {alias}.\"{table}\" "
        f"where {expr} = ? and \"{id_col}\" is not null", [day.replace("-", "")]
    ).fetchall()
    return sorted(str(r[0]) for r in rows)


# ---------------------------------------------------------------- 判据

def raw_days_of(domain: str) -> list[str]:
    d = RAW.RAW_ROOT / domain
    if not d.exists():
        return []
    return sorted(p.name for p in d.iterdir() if p.is_dir() and p.name != "_index")


def check_rw1(con, ledger: dict) -> dict:
    """RW-1 覆盖：逐规则对照 lake 日子与原始层文件。

    `period_keyed=True` 的规则（非日频：pool 规则快照 / gpcw 期文件）**不做逐日对照**
    —— 它们的目录键不是"每天一个"（见 `原始层规则.NON_DAILY_DOMAINS`），
    逐日比对会一片假红；改为只判"该域有没有落过东西"。
    """
    per_rule: dict[str, dict] = {}
    for r in RULES.RULES:
        name = r["name"]
        domain = r["domain"]
        key = r["key"]
        # 🔴 `--only <规则名>` 窄化（2026-10-18 加）：本域全量要 200s+（12 条规则 × lake 查询 +
        #    D 盘目录遍历），并发时更久（独立验收那轮实测 26 分钟零输出、吃 1084s CPU = 慢不是死）
        #    ⇒ 只想核一个新域（如 `idx.day` / `xdxr`）也得跑全量。加窄化后单规则几秒。
        #    ⚠️ 这只是**读数窗口**窄化，不改任何判据口径；不带 `--only` 时行为逐位不变。
        if _ONLY_RULE and name != _ONLY_RULE:
            continue
        if r.get("period_keyed"):
            dom_files = list(RAW.iter_stored(domain))
            per_rule[name] = {
                "domain": domain, "period_keyed": True, "table": r.get("table", ""),
                "since": r.get("lake_since", ""), "lake_days": None,
                "raw_days": len({d for d, _i, _p in dom_files}),
                "raw_files": len(dom_files), "missing_days": 0,
                "accepted_excluded": 0, "missing_detail": [],
                "missing_detail_total": 0, "spec": r.get("spec", ""),
                "note": RULES.NON_DAILY_DOMAINS.get(domain, ""),
            }
            continue
        if not key:
            continue
        try:
            days = lake_days(con, key, r["table"], r.get("date_col", ""))
        except Exception as e:  # noqa: BLE001
            per_rule[name] = {"error": f"lake 查询失败：{type(e).__name__}: {e}"}
            continue
        # lake_since 起点（@INIT ⇒ 用账本首登日）
        since = r.get("lake_since")
        if since == "@INIT":
            since = (ledger.get("init_date") or "1900-01-01")
        want_days = [d for d in days if not since or d >= since]
        have = set(raw_days_of(domain))
        missing_days = [d for d in want_days if d not in have]

        # 粗判（按日）：缺口
        accepted = set((ledger.get("rules", {}).get(name, {}) or {}).get("accepted", []))
        real_missing = [d for d in missing_days if d not in accepted]

        # 细判（按 ident）：仅当 ident_lag 含占位符且规则给了 id_col 才做
        detail_missing: list[dict] = []
        id_col = r.get("id_col", "symbol")
        if r.get("ident_lag") and "{" in r["ident_lag"] and real_missing:
            for d in real_missing[:200]:        # 限量：避免全历史扫描拖死门禁
                try:
                    ids = lake_idents_of_day(con, key, r["table"],
                                             r.get("date_col", ""), d, id_col)
                except Exception:  # noqa: BLE001
                    ids = []
                for i in ids:
                    ident = r["ident_lag"].format(**{id_col: i, "ann_date": d,
                                                     "pub_date": d, "date": d})
                    if "*" in ident:
                        pref = ident.split("*")[0]
                        dd = RAW.RAW_ROOT / domain / d
                        hit = any(f.name.startswith(pref) and f.name.endswith(".gz")
                                  for f in dd.iterdir()) if dd.exists() else False
                    else:
                        hit = RAW.has(domain, d, ident)
                    if not hit:
                        detail_missing.append({"date": d, "ident": ident})

        per_rule[name] = {
            "domain": domain, "table": r["table"], "since": since,
            "lake_days": len(want_days), "raw_days": len(have & set(want_days)),
            "missing_days": len(real_missing),
            "accepted_excluded": len(missing_days) - len(real_missing),
            "missing_detail": detail_missing[:50],
            "missing_detail_total": len(detail_missing),
            "spec": r.get("spec", ""),
        }
    return per_rule


def uncovered_of(con, ledger: dict) -> dict[str, list[str]]:
    """**初始化账本专用**：算出各规则当前缺失的日子（不带细判，快）。"""
    out: dict[str, list[str]] = {}
    for r in RULES.RULES:
        name, domain, key = r["name"], r["domain"], r["key"]
        if not key:
            continue
        try:
            days = lake_days(con, key, r["table"], r.get("date_col", ""))
        except Exception as e:  # noqa: BLE001
            print(f"  ⚠️ {name}：lake 查询失败（{e}）—— 该规则跳过")
            continue
        since = r.get("lake_since")
        if since == "@INIT":
            since = (ledger.get("init_date") or "1900-01-01")
        want = [d for d in days if not since or d >= since]
        have = set(raw_days_of(domain))
        miss = sorted(d for d in want if d not in have)
        if miss:
            out[name] = miss
    return out


def gpcw_check(con) -> dict:
    """gpcw 期文件专用判据（**非日频**）：lake 里有的每个**报告期** ⇒ 原始层该有 zip。

    为什么单独写：gpcw 的目录键是**报告期**（`20260630` → `2026-06-30`），不是交易日
    ⇒ 塞进通用 `check_rw1` 的"逐日比"会一片假红（`NON_DAILY_DOMAINS` 已注明）。
    权威对照源 = `ducklake_fin.fin_import_log` 里 `source='gpcw'` 的实际文件清单。
    """
    out: dict = {"periods_in_lake": 0, "periods_have_raw": 0, "missing": []}
    try:
        alias = lake_attach(con, "fin", ro=True, use=False)
        rows = con.execute(
            f"select distinct period from {alias}.fin_import_log where source = 'gpcw'"
        ).fetchall()
    except Exception as e:  # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {str(e)[:120]}"
        return out
    # period 可能是 DATE 或 VARCHAR('YYYYMMDD') —— 两种都要认
    periods: set[str] = set()
    for (p,) in rows:
        if p is None:
            continue
        s = str(p).replace("-", "").strip()
        if len(s) >= 8 and s[:8].isdigit():
            periods.add(s[:8])
    out["periods_in_lake"] = len(periods)
    # 原始层侧：目录名 `2026-06-30` → 紧凑 `20260630`
    have = {d.replace("-", "") for d, _i, _p in RAW.iter_stored("gpcw")}
    miss = sorted(p for p in periods if p not in have)
    out["periods_have_raw"] = len(periods) - len(miss)
    out["missing"] = miss
    return out


def check_rw2(sample_n: int = SAMPLE_N) -> dict:
    """RW-2 字节：抽样逐字节校验（篡改/截断必红）。"""
    out: dict[str, dict] = {}
    for dom in RAW.DOMAINS:
        stored = list(RAW.iter_stored(dom))
        if not stored:
            out[dom] = {"checked": 0, "bad": [], "skipped": "该域暂无原始层文件"}
            continue
        step = max(1, len(stored) // sample_n)
        picked = stored[::step][:sample_n]
        bad = []
        for date, ident, path in picked:
            import gzip
            import hashlib
            try:
                payload = gzip.decompress(path.read_bytes())
            except Exception as e:  # noqa: BLE001
                bad.append({"date": date, "ident": ident, "why": f"gunzip 失败：{e}"})
                continue
            want = ""
            m = path.with_name(path.name + ".meta")
            if m.exists():
                try:
                    want = json.loads(m.read_text(encoding="utf-8")).get("payload_sha256", "")
                except Exception:  # noqa: BLE001
                    want = ""
            if want and hashlib.sha256(payload).hexdigest() != want:
                bad.append({"date": date, "ident": ident, "why": "sha256 与 .meta 登记不符"})
        out[dom] = {"checked": len(picked), "total": len(stored), "bad": bad}
    return out


def check_rw3(con) -> dict:
    """RW-3 新鲜度：原始层最新日 vs lake 最新日。"""
    out: dict[str, dict] = {}
    for r in RULES.RULES:
        name = r["name"]
        try:
            days = lake_days(con, r["key"], r["table"], r.get("date_col", ""))
        except Exception as e:  # noqa: BLE001
            out[name] = {"error": str(e)[:120]}
            continue
        if not days:
            out[name] = {"lake_last": "", "raw_last": "", "lag_days": None}
            continue
        lake_last = days[-1]
        rawd = raw_days_of(r["domain"])
        raw_last = rawd[-1] if rawd else ""
        lag = None
        if raw_last:
            from datetime import date
            y1, m1, d1 = (int(x) for x in lake_last.split("-"))
            y2, m2, d2 = (int(x) for x in raw_last.split("-"))
            lag = (date(y1, m1, d1) - date(y2, m2, d2)).days
        out[name] = {"lake_last": lake_last, "raw_last": raw_last, "lag_days": lag}
    return out


# ---------------------------------------------------------------- 自检

def _self_test_domains() -> list[str]:
    """自检要"逐域补一天"的域集合 —— **从规则表推导**，不硬编码。

    🔴 为什么要有这个函数（2026-10-13 接续轮）：原自检只写 crypto/ann/rep 三个域，
    而断言遍历 `RULES.RULES` **全表** ⇒ 规则表每登记一个新日频域（先 `eastmoney.*`、
    后 `fut.*`）这两项就**恒 FAIL** —— 是"自检前提与实现漂移"，不是实现缺陷。
    推导式写法让"以后再加域"自动跟上：漏写某个域 ⇒ 下面"每条规则缺口恰降 1"立刻红。
    `period_keyed`（`pool.rules`，按报告期不按日）与无 key 的规则跳过。
    """
    doms: list[str] = []
    for r in RULES.RULES:
        if r.get("period_keyed") or not r.get("key"):
            continue
        if r["domain"] not in doms:
            doms.append(r["domain"])
    return doms


def _self_test_fixture_days() -> tuple[str, str]:
    """自检夹具的两个「缺口日」—— 必须**同时落在每条规则的承诺起点之后**。

    🔴 2026-10-18 修（回归由自检自己抓到）：原先硬编码 `2026-10-11/12`。新增的
    `idx.day` 规则把 `lake_since` 定在接入日之后（`2026-10-19`，因为源侧不提供
    "历史某天的窗口快照"，接入前的日子物理不可再生）⇒ 夹具日 < since ⇒ 该规则
    缺口**恒 0** ⇒ "每条规则恰降 1" 判它 FAIL。
    ⇒ 夹具日改成**从规则表推导**（取所有非 `@INIT` 的 `lake_since` 的最大值，再往后两天）。
    `@INIT` 规则的起点 = 账本 `init_date`，而自检把 `init_date` 设成夹具首日 ⇒ 天然满足。
    """
    from datetime import date as _date, timedelta as _timedelta
    starts: list[str] = []
    for r in RULES.RULES:
        s = r.get("lake_since")
        if isinstance(s, str) and s and s != "@INIT":
            starts.append(s)
    base = _date.fromisoformat(max(starts)) if starts else _date(2026, 10, 11)
    d0 = base + _timedelta(days=1)
    return d0.isoformat(), (d0 + _timedelta(days=1)).isoformat()


def _self_test() -> int:
    """负例自证：构造一个"lake 有、原始层没有"的日子 ⇒ RW-1 必红。"""
    ok = True
    tmp = Path(tempfile.mkdtemp(prefix="rawqc_"))
    saved_root = RAW.RAW_ROOT
    try:
        RAW.RAW_ROOT = tmp

        class _FakeCon:
            pass

        # 造一个假规则 + 假 lake_days：绕过 lake，只验"缺口检测"这段逻辑
        import 原始层质检 as _me

        # 🔴 2026-10-18 修：夹具日**不能硬编码**。新增规则 `idx.day` 的
        #    `lake_since=2026-10-19`（接入日之后才承诺覆盖）会让它的缺口恒 0 ⇒
        #    原先硬编码的 10-11/10-12 落在 since 之前 ⇒ "每条规则恰降 1" 假 FAIL。
        #    判据的**承诺起点是规则的一部分**，夹具必须跟上；否则每加一条"未来起点"
        #    的规则都要改自检，而那正是"判据静默腐烂"的入口。
        d0, d1 = _self_test_fixture_days()

        def fake_lake_days(con, key, table, date_col):
            return [d0, d1]

        real = _me.lake_days
        _me.lake_days = fake_lake_days
        try:
            ledger = {"init_date": d0, "rules": {}}
            r0 = _me.check_rw1(_FakeCon(), ledger)
            n_missing = sum(v.get("missing_days", 0) for v in r0.values())
            print(f"  ① 无原始层文件时 detected 缺口 {n_missing} 个：",
                  "OK" if n_missing > 0 else "FAIL（判据没红！）")
            ok &= n_missing > 0

            # 补齐 10-12（只补一天）⇒ 缺口应只剩 10-11
            # 🔴 **逐域补**（2026-10-13 修）：域集合从规则表推导，漏一个域下面立刻红。
            doms = _self_test_domains()
            for _dom in doms:
                RAW.write(_dom, d1, f"selftest.{_dom}", b'[["selftest"]]')
            r1 = _me.check_rw1(_FakeCon(), ledger)
            detail = {k: v.get("missing_days") for k, v in r1.items()}
            print(f"  ② 补一天后各规则仍缺的天数：{detail}")
            # 断言升级：**每条规则恰降 1**（原写法是"每规则都 <2"，对"规则表多一个域"不敏感
            # —— 没被补到的域停在 2 也照样 <2 之外……实测原写法正是因此假 FAIL/漏判并存）。
            worse = []
            for k, v in r1.items():
                if "error" in v or v.get("period_keyed"):
                    continue
                want = (r0.get(k) or {}).get("missing_days", 0) - 1
                if v.get("missing_days", 0) != want:
                    worse.append(f"{k}: 期望 {want}，实得 {v.get('missing_days')}")
            print(f"     补过的那天不再算缺口（{len(doms)} 个域，每条规则恰降 1）：",
                  "OK" if not worse else "FAIL（没被补到的域会停住不动）")
            for w in worse:
                print("       ✗", w)
            ok &= not worse

            # 把剩下的登记进账本 ⇒ 应变成"不判红"
            r2 = _me.check_rw1(_FakeCon(), {"init_date": d0, "rules": {
                k: {"accepted": [d0], "n": 1} for k in r1}})
            zero = all(v.get("missing_days", 1) == 0 for v in r2.values() if "error" not in v)
            print("  ③ 账本登记后不再判红：", "OK" if zero else "FAIL")
            ok &= zero

            # 篡改一个文件 ⇒ RW-2 必红
            p = next(iter(RAW.iter_stored("crypto")))[2]
            import gzip as _gz
            p.write_bytes(_gz.compress(b'[["TAMPERED"]]'))
            v = _me.check_rw2(sample_n=5)
            bad = [b for d in v.values() for b in d["bad"]]
            print(f"  ④ 篡改后 RW-2 报 {len(bad)} 条：", "OK" if bad else "FAIL（没红！）")
            ok &= bool(bad)
        finally:
            _me.lake_days = real
    finally:
        RAW.RAW_ROOT = saved_root
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
    print("自检：" + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


# ---------------------------------------------------------------- 主流程

def _force_utf8() -> None:
    """输出流切 UTF-8（errors=replace）—— 管道 + GBK 控制台下打印 ✓ 会 UnicodeEncodeError
    （2026-10-15 实测：子代理 C 在计划任务式环境里撞到），那样整条判据会静默消失。"""
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:                                           # noqa: BLE001
            pass


def main(argv: list[str]) -> int:
    global _ONLY_RULE
    _force_utf8()          # 🔴 必须最先：见函数 docstring 的事故注
    if "--self-test" in argv:
        return _self_test()
    as_json = "--json" in argv
    init = "--init-ledger" in argv
    if "--only" in argv:
        i = argv.index("--only")
        _ONLY_RULE = (argv[i + 1] if i + 1 < len(argv) else None) or None
        if _ONLY_RULE:
            names = {r["name"] for r in RULES.RULES}
            if _ONLY_RULE not in names:
                print(f"✗ 未知规则 {_ONLY_RULE!r}；可用：{sorted(names)}")
                return 2
            print(f"（窄化：只跑规则 {_ONLY_RULE}；RW-2/RW-3/gpcw 跳过）")

    ledger = load_ledger()
    con = duckdb.connect()
    rw1_error = ""
    try:
        rw1 = check_rw1(con, ledger)
    except Exception as e:  # noqa: BLE001
        rw1_error = f"{type(e).__name__}: {e}"
        print(f"⚠️ RW-1 执行异常：{rw1_error}")
        rw1 = {}
    # `--only <规则名>` 时只跑该规则的 RW-1；其余三项跳过（窄化 = 读数窗口，不改口径）
    rw2 = check_rw2() if not _ONLY_RULE else {}
    try:
        rw3 = check_rw3(con) if not _ONLY_RULE else {}
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ RW-3 执行异常：{type(e).__name__}: {e}")
        rw3 = {}
    try:
        gpcw = gpcw_check(con) if not _ONLY_RULE else {}
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ gpcw 期判据执行异常：{type(e).__name__}: {e}")
        gpcw = {"error": f"{type(e).__name__}: {e}"}

    if init:
        uncovered = uncovered_of(con, ledger)
        doc = init_ledger(uncovered)
        save_ledger(doc)
        print(f"已初始化缺口账本：{LEDGER}")
        for k, v in doc["rules"].items():
            print(f"  {k}: 接受 {v['n']} 天（{v['accepted'][0]} ~ {v['accepted'][-1]}）")
        return 0

    fails: list[str] = []
    warns: list[str] = []

    # ⚠️ RW-1 整体失败**必须判红**（2026-10-13 实测踩到）：
    #    原先把异常吞成空 dict ⇒ 报告里一条 FAIL 都没有 ⇒ 打 PASS。
    #    那是**假绿**：判据根本没跑，却显示"通过"（本仓最忌讳的一类）。
    if rw1_error:
        fails.append(f"RW-1 未能执行：{rw1_error} —— 判据没跑就不能算通过")
    for name, v in rw1.items():
        if "error" in v:
            warns.append(f"{name}: {v['error']}")
            continue
        if v["missing_days"]:
            fails.append(
                f"RW-1 {name}：{v['missing_days']} 天缺原始层"
                f"（lake {v['lake_days']} 天 / 原始层 {v['raw_days']} 天）"
                + (f"；例：{v['missing_detail'][:3]}" if v["missing_detail"] else ""))
    for dom, v in rw2.items():
        if v.get("bad"):
            fails.append(f"RW-2 {dom}：{len(v['bad'])} 份字节不符（例：{v['bad'][:2]}）")
    # gpcw（非日频）：按**报告期**对照
    if gpcw.get("error"):
        fails.append(f"gpcw 期判据未能执行：{gpcw['error']} —— 判据没跑就不能算通过")
    elif gpcw.get("missing"):
        fails.append(f"RW-1b gpcw：{len(gpcw['missing'])} 个报告期缺原始层 zip"
                     f"（例：{gpcw['missing'][:5]}）")
    for name, v in rw3.items():
        lag = v.get("lag_days")
        if lag is None:
            continue
        # 每规则可显式放宽容差（如东财源侧发布延迟 ⇒ `fresh_tol_days: 5`）。
        # ⚠️ 放宽必须**写在规则里并带理由**，不许在这里悄悄改常数（那是静默降级）。
        tol = FRESH_TOL_DAYS
        for r in RULES.RULES:
            if r["name"] == name and r.get("fresh_tol_days"):
                tol = int(r["fresh_tol_days"])
                break
        if lag > tol:
            warns.append(f"RW-3 {name}：原始层落后 lake {lag} 天（容差 {tol}）"
                         f"（raw {v['raw_last']} / lake {v['lake_last']}）")

    n_bad = sum(len(v.get("bad", [])) for v in rw2.values())
    n_checked = sum(v.get("checked", 0) for v in rw2.values())

    if as_json:
        print(json.dumps({"schema": 1, "ok": not fails,
                          "data": {"rw1": rw1, "rw2": rw2, "rw3": rw3,
                                   "ledger": str(LEDGER)},
                          "error": {"code": "raw_gap", "message": "; ".join(fails)}
                          if fails else None}, ensure_ascii=False, default=str))
        return 0 if not fails else 1

    print("原始层质检（RW-1 覆盖 / RW-2 字节 / RW-3 新鲜度）")
    print(f"  原始层根：{RAW.RAW_ROOT}（开关 {'on' if RAW.stats()['enabled'] else 'off'}）")
    print(f"  RW-2 抽样校验：{n_checked} 份，不符 {n_bad} 份")
    for name, v in rw1.items():
        if "error" in v:
            print(f"  {name:<18} ⚠️ {v['error'][:80]}")
            continue
        if v.get("period_keyed"):
            flag = "✓" if v.get("raw_files") else "✗"
            print(f"  {name:<18} {flag} 非日频：落 {v.get('raw_files', 0)} 份 / "
                  f"{v.get('raw_days', 0)} 个目录（{v.get('note', '')}）")
            continue
        flag = "✓" if not v["missing_days"] else "✗"
        print(f"  {name:<18} {flag} lake {v['lake_days']:>5} 天 / 原始层 {v['raw_days']:>5} 天"
              f" / 缺 {v['missing_days']:>4} 天"
              + (f"（已接受存量 {v['accepted_excluded']} 天）"
                 if v["accepted_excluded"] else ""))
    if _ONLY_RULE:
        pass                    # 窄化模式：gpcw 段没跑，不打印（旧写法会 KeyError）
    elif not gpcw.get("error"):
        flag = "✓" if not gpcw.get("missing") else "✗"
        print(f"  {'gpcw（按期）':<18} {flag} lake {gpcw['periods_in_lake']} 期 / "
              f"原始层 {gpcw['periods_have_raw']} 期 / 缺 {len(gpcw.get('missing', []))} 期")
    else:
        print(f"  {'gpcw（按期）':<18} ⚠️ {gpcw['error'][:70]}")
    for name, v in rw3.items():
        if v.get("error"):
            continue
        lag = v.get("lag_days")
        mark = "✓" if (lag is None or lag <= FRESH_TOL_DAYS) else "⚠"
        print(f"  {name:<18} {mark} 新鲜度：原始层 {v['raw_last'] or '-'} / "
              f"lake {v['lake_last'] or '-'}"
              + (f"（落后 {lag} 天）" if lag is not None else ""))
    print(f"  缺口账本：{LEDGER}"
          + (f"（init {ledger.get('init_date')}）" if ledger else "（不存在）"))
    print()
    if warns:
        print(f"⚠️ {len(warns)} 条提示：")
        for w in warns:
            print("   - " + w)
    if fails:
        print(f"判读：FAIL（{len(fails)} 条）")
        for f in fails:
            print("   ✗ " + f)
        print("\n修法：真缺口 ⇒ 跑 `%PY% scripts\\v2\\补拉原始层.py`（凌晨任务同款）；"
              "确认不补的存量 ⇒ 用 `--init-ledger` 登记进账本并写明理由。")
        return 1
    print("判读：PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
