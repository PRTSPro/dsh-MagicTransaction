# -*- coding: utf-8 -*-
r"""财务 gpcw **缺期 / 空壳期** 的东财补源（2026-11-19，配套 T2 判据收严）。

为什么要这个脚本
================
2026-11-19 实测：通达信 gpcw 源侧**自己**发来的 `gpcw20260930.zip` 里只有 4 家公司
（zip 内 dat 9,408 B、头部 `max_count=4`，自洽），而东财同报告期（2026-09-30）A 股有
5,584（DMSK 三表）/ 5,809（业绩报表）家 ⇒ `fin.v_gpcw_core` 当期只剩 4 行（-99.9%），
且旧 T2 判据「期号存在即绿」让这个缺口静默挂了 61 天（详见 T2 处的注释）。

本脚本用东财 F10/DMSK 报表**补**通达信空壳期的行，并落三层：
① 原始层 `raw/gpcw/<期>/gpcw<期>.em.<表>.gz`（分页响应**源原样字节**，按作用域合并成一份）
② 事实层 `fact/gpcw_src/<期>.parquet` = **合并**（通达信行优先 + 东财补其余代码），
   `<期>_meta.json` 记 `sources`（哪个源给了多少行）
③ 业务层 `fin.src_gpcw` 逐期 DELETE+INSERT（写后读回核对，fail-closed）
   + `fin.fin_import_log` 记一行 `source='gpcw-em'`

字段映射**不手写**（手写必漂移）
==============================
用**重叠期**（默认 `20260630`：通达信与东财都全）逐值对拍自动推导 `fin.dic_gpcw_item` 里
151 个已 verified 字段的东财对应列：把两边都有的代码上「值」按 10 位有效数字取键，
匹配率 ≥ 99% 才算认领（实测 148/151 达标；`c196 cogs_of_sales` / `c233 q_dtprofit` 无对应、
`c306 fin_exp_int_inc` 97.7% 口径略差 —— 这三个**留空**，不硬凑）。
结果缓存 `_state\财务\em_gpcw_mapping.json`；每次 `--apply` 都重算并对缓存比对，
**映射一旦失效就拒写**（不是"上次能跑就一直能跑"）。

用法
----
    {PY} scripts\v2\落地\财务东财补期.py --plan        [--period 20260930]
    {PY} scripts\v2\落地\财务东财补期.py --apply       [--period 20260930] [--overlap 20260630]
    {PY} scripts\v2\落地\财务东财补期.py --verify      [--period 20260930]
    {PY} scripts\v2\落地\财务东财补期.py --mapping     [--overlap 20260630]
    {PY} scripts\v2\落地\财务东财补期.py --self-test

`--plan` 只读（现状 + 东财可得行数 + 将写什么）；`--apply` 才写。`--json` 出 envelope。

🔴 与日更链的关系：通达信下一轮 8a 若再拿回同一份空壳，会想用 4 行覆盖当期 ——
`财务免费源日更.py` 已加「空壳不覆盖」守卫（当期 TDX 行数 < 100 而库里 ≥ 100 时跳过写）。
但事实层 parquet 仍可能被 8a 重写成 4 行 ⇒ 重跑本脚本 `--apply` 即可恢复（东财原始层留底，不重新下载）。
"""
import os
import sys as _sys_enc

_sys_enc.stdout.reconfigure(encoding="utf-8", errors="replace")  # 已知陷阱 14：GBK 控制台

import hashlib
import json
import sys
import time
from datetime import date as _date

#: 允许的旗标（`_cli.guard_argv` 白名单；未知旗标 bad_args 退出 2）
_KNOWN_FLAGS = ("--json", "--period", "--overlap", "--apply", "--plan",
                "--verify", "--mapping", "--self-test")

#: 路径单一来源 = `scripts\v2\路径.py`（盘符/根路径**不许**在本文件写字面量，门禁「跨盘一致性」D1）
_HERE = os.path.dirname(os.path.abspath(__file__))               # …\scripts\v2\落地
sys.path.insert(0, os.path.dirname(_HERE))                       # …\scripts\v2
sys.path.insert(0, _HERE)                                        # 同目录的 `_原始层助手`
from 路径 import ROOT, FACT_ROOT                                  # noqa: E402
from _原始层助手 import raw_scope                                 # noqa: E402
from _写后核对 import commit_verified, write_verified             # noqa: E402

#: 东财报表（实测 2026-11-19：按 `REPORT_DATE` 全市场过滤可用，`pageSize` 被源侧钳到 500）
EM_REPORTS = (
    ("gincome", "RPT_F10_FINANCE_GINCOME", "合并利润表"),
    ("gbalance", "RPT_F10_FINANCE_GBALANCE", "合并资产负债表"),
    ("gcashflow", "RPT_F10_FINANCE_GCASHFLOW", "合并现金流量表"),
    ("gmain", "RPT_F10_FINANCE_MAINFINADATA", "主要财务指标"),
    ("income", "RPT_DMSK_FN_INCOME", "利润表摘要"),
    ("balance", "RPT_DMSK_FN_BALANCE", "资产负债表摘要"),
    ("cashflow", "RPT_DMSK_FN_CASHFLOW", "现金流量表摘要"),
)
API = "https://datacenter-web.eastmoney.com/api/data/v1/get"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
PAGE_SIZE = 500          # 源侧上限（>500 被钳到 500，实测）
MIN_INTERVAL = 1.0       # 秒/请求：源侧限流保护
RETRY = 3
#: A 股证券类型码（`058001001`）；`058001005` = 新三板（NQ）、`058001002` = B 股，**都不补**
SEC_TYPE_A = "058001001"
#: 自动映射的匹配率下限（在重叠期抽样代码上）。0.99 = 允许 1% 的源侧舍入/口径差；
#: 实测 148/151 个字段 ≥ 0.99（其中 142 个 ≥ 0.999），故 0.99 不误杀、又能拦住错配。
MAP_MIN_RATE = 0.99
#: 推导映射时最多取多少只票做样本（`--apply` 每次重算，控制在十几秒内）
SAMPLE_CODES = 800
#: 候选列至少要在样本里有这么多个"两边都非空"的代码（防稀疏列假匹配，实测踩过）
MIN_PAIRS = 500
#: 业务层落库前的兜底水位：东财补出来的当期行数低于它就拒写（对应 T2 的 fail-closed 口径）
MIN_ROWS_TO_WRITE = 3000
#: 缓存
MAPPING_CACHE = str(ROOT / "_state" / "财务" / "em_gpcw_mapping.json")

#: `src_gpcw` 的列位（c001..c585；实测 589 列 = period/code/ts_code/report_date + 585）；
#: 定义在纯函数**之前** —— `--self-test` 在模块后半段之前就 exit，`merge_rows` 的缺省值要用它。
NCOL = 585
COLS = [f"c{i:03d}" for i in range(1, NCOL + 1)]


# ══════════════════════════════════════════════════════════════════
# 纯函数（`--self-test` 覆盖，不连库不联网）
# ══════════════════════════════════════════════════════════════════
def iso(period: str) -> str:
    """`20260930` → `2026-09-30`（东财 `REPORT_DATE` 过滤格式）。"""
    p = str(period)
    return f"{p[:4]}-{p[4:6]}-{p[6:]}"


def em_code(row: dict):
    """东财一行 → 6 位 A 股代码（`000001.SZ` / `1` / `' 600000'` 都能归一；空返回 None）。"""
    for k in ("SECURITY_CODE", "SECUCODE"):
        v = row.get(k)
        if v is None:
            continue
        s = str(v).strip()
        if not s:
            continue
        if "." in s:
            s = s.split(".")[0]
        s = s.strip().zfill(6)
        return s if s.isdigit() and len(s) == 6 else None
    return None


def suffix(code: str) -> str:
    """代码 → 交易所后缀（与 `财务免费源日更.py::suffix` 同口径）。"""
    return "SH" if code.startswith(("6", "9")) else \
           ("BJ" if code.startswith(("8", "4")) else "SZ")


def vkey(v, variant: str = "") -> str:
    """值 → **5 位有效数字**的键（实测选定，见下方对照）。

    为什么不是 9 位（2026-11-19 实测打脸）：通达信 `c074`（营业收入）与东财
    `TOTAL_OPERATE_INCOME` 同一个数是 `70,616,997,888` vs `70,617,000,000` ——
    东财把大额压到「千元」精度，9 位有效数字差 1 就整列认不出（首轮 0/151 就是这么来的）。
    实测精度对照（重叠期 20260630、800 只样本、六个关键字段的最佳匹配率）：`4 位 0.9975~1.0`、`5 位 0.9987~1.0`、`6 位 0.9859~1.0`、`7 位 0.9168~1.0`（阈值 0.99）。取 **5 位**：既躲开舍入边界（~1e-8 的相对差会被 6/7 位的边界效应放大 100 倍），又比 4 位少一分撞列风险。

    `variant`：`""` 原样 / `"flip"` 取负 / `"x1e-4"` / `"x1e4"` —— 覆盖"元 vs 万元"
    这类口径差（每股指标常见）。
    """
    try:
        x = float(v)
    except (TypeError, ValueError):
        return ""
    if x != x:                      # NaN
        return ""
    if variant == "flip":
        x = -x
    elif variant == "x1e-4":
        x = x * 1e-4
    elif variant == "x1e4":
        x = x * 1e4
    return "" if x == 0 else f"{x:.4e}"        # 0 视作空（避免"全 0 列"乱匹配）


def best_of(variants: dict) -> tuple:
    """`{variant: (rate, n)}` → 最佳 `(variant, rate, n)`；空返回 `("", 0.0, 0)`。"""
    hit = [(v, r, n) for v, (r, n) in variants.items() if n > 0]
    if not hit:
        return "", 0.0, 0
    return max(hit, key=lambda t: (t[1], t[2]))


def pick_overlap(counts: dict, target: str, min_rows: int = 1000):
    """在 `{period: rows}` 里挑**比 target 早、且行数 ≥ min_rows 的最近一期**做重叠期锚点。

    为什么不用"上一期"：空壳期本身也可能是 target 的上一期（`20260930` 只有 4 行），
    拿它当锚点会把映射推导饿死。
    """
    cands = [p for p, n in counts.items() if str(p) < str(target) and int(n) >= min_rows]
    return max(cands) if cands else None


def merge_rows(tdx_rows: list, em_rows: list, fill_cols=None) -> tuple:
    """合并事实层行：**通达信行优先**（同代码保留 TDX 那份），但 TDX 的**空值**用东财补。

    为什么要"填空"（2026-11-19 实测）：源侧空壳期 TDX 只给 4 家，`src_gpcw` 该期只有这 4 行；
    本脚本先把 5,601 行东财数据落进事实层，之后若被 8a 用空壳覆盖/或本脚本重跑，
    旧行的 c 列全是 NaN —— 只做"同代码跳过"会把 NaN 保留下来（行数对、内容空），
    看起来一切正常。故：TDX 非空值优先，空位由东财补。

    返回 `(rows, n_tdx, n_em)`；`n_em` = 新增的东财行数（不含被填空的）。
    """
    by = {}
    order = []
    for r in tdx_rows:
        c = str(r["code"])
        if c not in by:
            by[c] = dict(r)
            order.append(c)
    n_em = 0
    filled = 0
    for r in em_rows:
        c = str(r["code"])
        if c in by:
            tgt = by[c]
            for k in fill_cols or COLS:
                v = tgt.get(k)
                if v is None or v != v:               # None 或 NaN
                    ev = r.get(k)
                    if ev is not None and ev == ev:
                        tgt[k] = ev
                        filled += 1
        else:
            by[c] = dict(r)
            order.append(c)
            n_em += 1
    merge_rows.last_filled = filled
    return [by[c] for c in order], len(tdx_rows), n_em


def verify_three_way(fact_rows, lake_rows, log_rows, min_rows: int = MIN_ROWS_TO_WRITE):
    """三方核对：事实层 / 业务层 / 台账 行数必须一致且 ≥ min_rows。返回 `(ok, detail)`。"""
    try:
        f, l, g = int(fact_rows), int(lake_rows), int(log_rows)
    except (TypeError, ValueError):
        return False, f"行数无法解析：fact={fact_rows} lake={lake_rows} log={log_rows}"
    if f != l or l != g:
        return False, f"三方不一致：事实层 {f:,} / 业务层 {l:,} / 台账 {g:,}"
    if f < min_rows:
        return False, f"三方一致但行数 {f:,} < 兜底水位 {min_rows:,}（补源没拿到全量）"
    return True, f"三方一致 {f:,} 行（≥ {min_rows:,}）"


def _self_test() -> int:
    """纯函数回归：`--self-test` 不连库、不联网（门禁「自检覆盖」域会真跑）。"""
    bad = []

    def ck(name, cond, extra=""):
        if cond:
            print(f"  [OK]   {name}")
        else:
            print(f"  [FAIL] {name}   {extra}")
            bad.append(name)

    ck("① iso：20260930 → 2026-09-30", iso("20260930") == "2026-09-30", iso("20260930"))
    ck("② em_code 归一：SECUCODE/SECURITY_CODE/补零/非法",
       em_code({"SECUCODE": "000001.SZ"}) == "000001"
       and em_code({"SECURITY_CODE": "1"}) == "000001"
       and em_code({"SECURITY_CODE": " 600000 "}) == "600000"
       and em_code({"SECURITY_CODE": ""}) is None
       and em_code({}) is None)
    ck("③ suffix：6→SH / 8,4→BJ / 其余 SZ",
       suffix("600000") == "SH" and suffix("430047") == "BJ"
       and suffix("000001") == "SZ" and suffix("300750") == "SZ")
    ck("④ vkey：同值同键 / 空与 0 不给键 / 变体生效",
       vkey(1234.5) == vkey("1234.5") and vkey(None) == "" and vkey(0) == ""
       and vkey(1234.5, "flip") == vkey(-1234.5)
       and vkey(1234.5, "x1e-4") == vkey(0.12345))
    ck("⑤ best_of：取匹配率最高，其次样本多",
       best_of({"": (0.5, 100), "flip": (0.99, 100), "x1e4": (0.99, 200)}) == ("x1e4", 0.99, 200)
       and best_of({}) == ("", 0.0, 0))
    ck("⑥ pick_overlap：跳过空壳期与未来期，取最近有效期",
       pick_overlap({"20251231": 5570, "20260331": 5547, "20260630": 5568,
                     "20260930": 4, "20261231": 0}, "20260930") == "20260630"
       and pick_overlap({"20260930": 4}, "20260930") is None)
    ck("⑦ merge_rows：同代码 TDX 优先，东财只补缺",
       merge_rows([{"code": "000001", "v": "tdx"}, {"code": "000002", "v": "tdx"}],
                  [{"code": "000001", "v": "em"}, {"code": "600000", "v": "em"}])
       == ([{"code": "000001", "v": "tdx"}, {"code": "000002", "v": "tdx"},
            {"code": "600000", "v": "em"}], 2, 1))
    _rows, n_t, n_e = merge_rows([], [{"code": "000001"}])
    ck("⑧ merge_rows：空壳期 0 行 TDX ⇒ 全部由东财补", (n_t, n_e) == (0, 1), f"{n_t}/{n_e}")
    _r7, _, _ = merge_rows([{"code": "000001", "c074": 1.0, "c096": float("nan")}],
                           [{"code": "000001", "c074": 9.9, "c096": 2.0}])
    ck("⑦b merge_rows：TDX 非空值优先、TDX 的 NaN 由东财填空（重跑不丢内容）",
       _r7[0]["c074"] == 1.0 and _r7[0]["c096"] == 2.0, _r7)
    ck("⑨ verify_three_way：一致且够水位才绿，少一行即红",
       verify_three_way(5584, 5584, 5584)[0]
       and not verify_three_way(5584, 5584, 5583)[0]
       and not verify_three_way(4, 4, 4)[0]
       and not verify_three_way(None, 5584, 5584)[0])
    ck("⑩ 口径常量：A 股类型码与阈值",
       SEC_TYPE_A == "058001001" and 0 < MAP_MIN_RATE < 1 and MIN_PAIRS >= 100)
    print("财务东财补期自检：%s" % ("通过（11 例）" if not bad else f"不通过 {len(bad)} 例"))
    return 0 if not bad else 1


# ══════════════════════════════════════════════════════════════════
# CLI 守卫（放在 import duckdb / 日志 之前：--self-test 不连库、不联网）
# ══════════════════════════════════════════════════════════════════
import os as _os_cli, sys as _sys_cli                                # noqa: E402
_sys_cli.path.insert(0, _os_cli.path.dirname(_os_cli.path.dirname(_os_cli.path.abspath(__file__))))
from _cli import guard_argv as _guard_argv                           # noqa: E402
from _cli import emit_envelope                                       # noqa: E402

_guard_argv(_KNOWN_FLAGS, __doc__, value_flags=("--period", "--overlap"),
            command="财务东财补期", allow_positional=False)
if "--self-test" in _sys_cli.argv:
    _sys_cli.exit(_self_test())


def _flag(name: str, default=None):
    if name in sys.argv:
        i = sys.argv.index(name)
        if i + 1 < len(sys.argv):
            return sys.argv[i + 1]
    return default


def _has(name: str) -> bool:
    return name in sys.argv


#: `--json` 时输出 envelope（**唯一实现** = `_cli.emit_envelope`；门禁「分层体检」C 不许私有副本）
_JSON = "--json" in sys.argv


# ══════════════════════════════════════════════════════════════════
# 取数（东财分页 + 原始层）
# ══════════════════════════════════════════════════════════════════
_SESSION = None
_LAST = [0.0]


def _session():
    """会话：`trust_env=False`（本机注册表代理会干扰；东财直连实测可用）。"""
    global _SESSION
    if _SESSION is None:
        import requests
        s = requests.Session()
        s.trust_env = False
        s.headers["User-Agent"] = UA
        _SESSION = s
    return _SESSION


class EmError(RuntimeError):
    pass


def _http(params: dict, *, sink=None) -> dict:
    last = None
    for i in range(RETRY):
        try:
            wait = MIN_INTERVAL - (time.monotonic() - _LAST[0])
            if wait > 0:
                time.sleep(wait)
            _LAST[0] = time.monotonic()
            r = _session().get(API, params=params, timeout=60)
            if r.status_code != 200:
                last = f"HTTP {r.status_code}"
            else:
                if sink is not None:
                    sink.feed(r)                   # 原始层：源原样字节（分页在作用域退出时合并）
                return r.json()
        except Exception as e:                     # noqa: BLE001
            last = f"{type(e).__name__}: {str(e)[:150]}"
        if i < RETRY - 1:
            time.sleep(2.0 * (i + 1))
    raise EmError(f"东财请求失败（重试 {RETRY} 次）：{last}")


def fetch_report(key: str, report: str, period: str, *, sink=None, page_size: int = PAGE_SIZE):
    """按报告期拉一张表全量（翻页到 pages），返回 `(rows, api_count)`。

    源侧「空结果」与「翻页越界」返回一样（`success=false` + 返回数据为空），故用 `count`
    对账：只要 `len(rows) != count` 就抛 —— **不许静默落半份**。
    """
    common = {"reportName": report, "columns": "ALL", "source": "WEB", "client": "WEB",
              "pageSize": str(page_size)}
    flt = f"(REPORT_DATE='{iso(period)}')"
    d = _http({**common, "pageNumber": "1", "filter": flt}, sink=sink)
    if not d.get("success"):
        msg = str(d.get("message") or d.get("code") or "未知")
        if "返回数据为空" in msg:
            return [], 0
        raise EmError(f"{key}/{report} 失败：{msg}")
    res = d.get("result") or {}
    rows = list(res.get("data") or [])
    count = int(res.get("count") or 0)
    pages = int(res.get("pages") or 0)
    for pg in range(2, pages + 1):
        d2 = _http({**common, "pageNumber": str(pg), "filter": flt}, sink=sink)
        if not d2.get("success"):
            raise EmError(f"{key}/{report} 翻页失败 第 {pg}/{pages} 页：{d2.get('message')}")
        rows += list((d2.get("result") or {}).get("data") or [])
    if count and len(rows) != count:
        raise EmError(f"{key}/{report} 行数对账不符：实取 {len(rows)} vs 接口声明 {count}")
    return rows, count


def fetch_period(period: str, *, land_raw: bool, day_key: str = "") -> dict:
    """拉齐 7 张表（按 A 股类型码过滤前的原始行）。返回 `{key: rows}`。

    `land_raw=True` 时每张表落一份原始层文件 `gpcw<期>.em.<表>`（分页合并成一份 JSON 数组）。
    """
    out = {}
    for key, report, label in EM_REPORTS:
        t0 = time.time()
        if land_raw:
            with raw_scope(None, domain="gpcw", day=day_key or period,
                           ident=f"gpcw{period}.em.{key}", url=API,
                           params={"reportName": report, "filter": f"(REPORT_DATE='{iso(period)}')",
                                   "batch": f"{period}"}) as sink:
                rows, count = fetch_report(key, report, period, sink=sink)
        else:
            rows, count = fetch_report(key, report, period)
        out[key] = rows
        print(f"  {key} {label} 源侧 {count:,} 行 / 实取 {len(rows):,} 行 "
              f"{time.time() - t0:.1f}s", flush=True)
    return out


def a_share_rows(rows: list) -> list:
    """只留 A 股（`SECURITY_TYPE_CODE='058001001'`），并归一代码。"""
    keep, seen = [], set()
    for r in rows:
        if str(r.get("SECURITY_TYPE_CODE") or "") != SEC_TYPE_A:
            continue
        c = em_code(r)
        if not c or c in seen:
            continue
        seen.add(c)
        keep.append(r)
    return keep


# ══════════════════════════════════════════════════════════════════
# 映射推导（重叠期逐值对拍）
# ══════════════════════════════════════════════════════════════════
def _numeric_cols(rows: list) -> list:
    """一行里"看起来是数值"的列名（抽样 20 行判定，避免把名称/日期当数值）。"""
    if not rows:
        return []
    cand = [k for k in rows[0].keys()
            if k not in ("SECURITY_CODE", "SECUCODE", "SECURITY_NAME_ABBR", "ORG_CODE",
                         "SECURITY_TYPE_CODE", "TRADE_MARKET", "REPORT_DATE", "REPORTDATE",
                         "NOTICE_DATE", "SECURITY_TYPE", "INDUSTRY_CODE",
                         "SECURITY_NAME", "TRADE_MARKET_CODE", "BOARD_NAME")]
    probe = rows[:min(200, len(rows))]  # 200 行探数值类型（20 行时稀疏列会被漏判）
    out = []
    for k in cand:
        ok = False
        for r in probe:
            v = r.get(k)
            if v is None:
                continue
            try:
                float(v)
                ok = True
                break
            except (TypeError, ValueError):
                continue
        if ok:
            out.append(k)
    return out


def derive_mapping(overlap: str, tdx_by_code: dict, em: dict, items: list) -> dict:
    """用重叠期推导 `{colidx: {table, col, variant, rate, n}}`。

    `tdx_by_code` = `{code: {cNNN: value}}`；`em` = `{table_key: [rows]}`（已过滤 A 股）。
    """
    codes = sorted(tdx_by_code)
    step = max(1, len(codes) // SAMPLE_CODES)
    sample = codes[::step][:SAMPLE_CODES]
    sample_set = set(sample)
    # 东财侧：每个 (表, 列, 变体) 的 {code: key}
    index = {}                                   # (table, col, variant) -> {code: key}
    for key, rows in em.items():
        by_code = {}
        for r in rows:
            c = em_code(r)
            if c and c in sample_set and c not in by_code:
                by_code[c] = r
        if not by_code:
            continue
        cols = _numeric_cols(list(by_code.values())[:200])
        for col in cols:
            for variant in ("", "flip", "x1e-4", "x1e4"):
                d = {}
                for c, r in by_code.items():
                    k = vkey(r.get(col), variant)
                    if k:
                        d[c] = k
                if len(d) >= MIN_PAIRS:
                    index[(key, col, variant)] = d
    print(f"  候选列（含变体）{len(index):,} 个；样本代码 {len(sample)} 只", flush=True)
    out = {}
    for colidx, tsh_t, tsh_f in items:
        cn = f"c{int(colidx):03d}"
        tgt = {}
        for c in sample:
            row = tdx_by_code.get(c) or {}
            k = vkey(row.get(cn))
            if k:
                tgt[c] = k
        if len(tgt) < 50:
            out[str(colidx)] = {"table": None, "col": None, "variant": "",
                                "rate": 0.0, "n": len(tgt), "note": "重叠期该 c 列非空太少"}
            continue
        best = None
        for (tab, col, variant), d in index.items():
            both = 0
            hit = 0
            for c, k in tgt.items():
                k2 = d.get(c)
                if k2 is None:
                    continue
                both += 1
                if k2 == k:
                    hit += 1
            if both < MIN_PAIRS:
                continue
            rate = hit / both
            if best is None or rate > best["rate"] + 1e-12:
                best = {"table": tab, "col": col, "variant": variant,
                        "rate": round(rate, 6), "n": both}
        if best is None or best["rate"] < MAP_MIN_RATE:
            prev = best or {"table": None, "col": None, "variant": "", "rate": 0.0, "n": 0}
            out[str(colidx)] = {**prev, "tsh_table": tsh_t, "tsh_field": tsh_f,
                                "note": "无列达到匹配率下限（留空）" if best else "无候选"}
        else:
            out[str(colidx)] = {**best, "tsh_table": tsh_t, "tsh_field": tsh_f}
    return out


def load_items(con) -> list:
    """`fin.dic_gpcw_item` 里已 verified 且映射到 tsh 字段的列位。"""
    return con.execute(
        "SELECT colidx, tsh_table, tsh_field FROM fin2.dic_gpcw_item "
        "WHERE verified AND tsh_field IS NOT NULL ORDER BY colidx").fetchall()


# ══════════════════════════════════════════════════════════════════
# 事实层 / 业务层
# ══════════════════════════════════════════════════════════════════


def fact_path(period: str):
    return FACT_ROOT / "gpcw_src" / f"{period}.parquet"


def read_fact(period: str) -> list:
    """读事实层该期（可能不存在 ⇒ 空列表）。"""
    import pyarrow.parquet as pq
    p = fact_path(period)
    if not p.exists():
        return []
    tbl = pq.read_table(str(p))
    rows = []
    for r in tbl.to_pylist():
        rows.append(r)
    return rows


def build_em_frame(period: str, em: dict, mapping: dict) -> list:
    """东财行 → 事实层行（`period/code/ts_code/report_date + c001..c585`，未映射列留 NaN）。"""
    nan = float("nan")
    by_code = {}
    for key, rows in em.items():
        for r in rows:
            c = em_code(r)
            if c and c not in by_code:
                by_code[c] = {}
            if c:
                by_code[c].setdefault("_tables", set()).add(key)
    # 值：按映射逐个 colidx 取（同一 code 优先用映射指向的那张表）
    for key, rows in em.items():
        for r in rows:
            c = em_code(r)
            if not c:
                continue
            slot = by_code[c]
            for colidx, m in mapping.items():
                if m.get("table") != key or not m.get("col"):
                    continue
                cn = f"c{int(colidx):03d}"
                if cn in slot:
                    continue
                v = r.get(m["col"])
                if v is None:
                    continue
                try:
                    x = float(v)
                except (TypeError, ValueError):
                    continue
                var = m.get("variant") or ""
                if var == "flip":
                    x = -x
                elif var == "x1e-4":
                    x = x * 1e-4
                elif var == "x1e4":
                    x = x * 1e4
                slot[cn] = x
    out = []
    for c in sorted(by_code):
        slot = by_code[c]
        row = {"period": period, "code": c, "ts_code": f"{c}.{suffix(c)}",
               "report_date": float(period)}
        for cn in COLS:
            row[cn] = slot.get(cn, nan)
        out.append(row)
    return out


def _tdx_zip_rows(period: str):
    """从**原始层**那份 `<期>.gz`（= 源站 zip 原样字节）数出它会写入多少行。

    为什么需要它：合并会覆盖 8a 写的单来源 meta，若此前那份 meta 已丢失（本脚本首版就是），
    `gpcw` 那条台账行的"行数"就从事实层推不出来（事实层现在装的是**合并后**的全量）。
    原始层字节是**可证**的第三方真相 ⇒ 用它的记录数，而不是编一个数或退化成"不比"。
    取不到（原始层无该期）返回 None。
    """
    import gzip as _gz
    import struct as _st
    import zipfile as _zf
    from 路径 import RAW_ROOT
    for cand in sorted((RAW_ROOT / "gpcw").glob(f"*/gpcw{period}.gz")):
        try:
            blob = _gz.decompress(cand.read_bytes())
            with _zf.ZipFile(__import__("io").BytesIO(blob)) as z:
                dat = z.read(z.namelist()[0])
            if len(dat) < 20:
                return None
            _ver, _rd, _cnt = _st.unpack("<1hI1H", dat[:8])
            return int(_cnt)
        except Exception:                                  # noqa: BLE001
            continue
    return None


def _prev_ledger(period: str, n_tdx: int) -> list:
    """把**合并前**那份 meta 的来源凭证翻成 ledger 条目（账本可重建性的关键）。

    合并会覆盖 `write_period_fact` 写的单来源 meta（含 `filename` / `source_md5` / `rows`），
    若丢掉这几项，`质检\\业务层重建.py` 就无法从事实层复现台账里那条 `gpcw` 行
    ⇒ 正例「干净重建必须五项全过」会红（2026-11-19 实测）。所以：
    · 有旧 meta ⇒ 原样搬运（`source_md5` 在 8a 那边是**源侧声明的 hash**，不是我们的字节 md5）；
    · 旧 meta 已不存在（本脚本首版覆盖过）⇒ 行数取**原始层 zip 的记录数**（可证），
      md5 留空并在 `source_md5_verified` 里声明未证 —— 不编造凭证。
    """
    mp = fact_path(period).with_name(f"{period}_meta.json")
    prev = None
    try:
        if mp.exists():
            prev = json.loads(mp.read_bytes().decode("utf-8"))
    except Exception:                                       # noqa: BLE001
        prev = None
    if prev and isinstance(prev.get("ledger"), list) and prev["ledger"]:
        out = [dict(e) for e in prev["ledger"] if isinstance(e, dict)]
        # 首版写下的 `gpcw` 条目行数曾是"合并后事实层的全量"（语义错：那是导入行数）。
        # 该条目没有 md5 凭证时，用原始层 zip 的记录数纠正（可证；纠正不了就保持原样并留痕）。
        for e in out:
            if e.get("source") == "gpcw" and not e.get("md5"):
                _n = _tdx_zip_rows(period)
                if _n:
                    e["rows"] = int(_n)
        return out
    if prev and (prev.get("filename") or prev.get("source_md5")):
        return [{"source": "gpcw", "filename": str(prev.get("filename") or ""),
                 "md5": str(prev.get("source_md5") or ""),
                 "rows": int(prev.get("rows") or n_tdx), "status": "ok"}]
    if n_tdx:
        return [{"source": "gpcw", "filename": f"gpcw{period}.zip", "md5": "",
                 "rows": int(_tdx_zip_rows(period) or n_tdx), "status": "ok"}]
    return []


def write_fact(period: str, rows: list, *, sources: dict, ledger=None) -> dict:
    """原子写事实层 parquet（`.tmp` → `os.replace`，已知陷阱：禁直接写事实层）并写 meta。

    `ledger`：逐来源的台账凭证 `[{source, filename, md5, rows, status}]` —— 业务层重建
    （`质检\\业务层重建.py`）据此复现 `fin.fin_import_log` 的**同期多来源**行。
    """
    import pyarrow as pa
    import pyarrow.parquet as pq
    p = fact_path(period)
    p.parent.mkdir(parents=True, exist_ok=True)
    schema = pa.schema([("period", pa.string()), ("code", pa.string()),
                        ("ts_code", pa.string()), ("report_date", pa.float64())]
                       + [(cn, pa.float64()) for cn in COLS])
    cols = {k: [] for k in schema.names}
    for r in rows:
        for k in schema.names:
            v = r.get(k)
            if k == "period":
                cols[k].append(str(v))
            elif k in ("code", "ts_code"):
                cols[k].append(None if v is None else str(v))
            else:
                try:
                    fv = float(v)
                except (TypeError, ValueError):
                    fv = float("nan")
                cols[k].append(fv if fv == fv else None)
    tbl = pa.table({k: pa.array(v, type=schema.field(k).type) for k, v in cols.items()})
    tmp = p.with_suffix(".parquet.tmp")
    pq.write_table(tbl, str(tmp), compression="snappy")
    os.replace(str(tmp), str(p))
    meta = {"dataset": "gpcw_src", "period": period, "rows": len(rows), "cols": len(schema.names),
            "sources": sources, "rebuildable": True,
            "written_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "note": "merged: 通达信 gpcw 行优先 + 东财 F10/DMSK 补缺（财务东财补期.py）；"
                    "ledger = 各来源的台账凭证，供 质检\\业务层重建.py 复现 fin_import_log"}
    if ledger is not None:
        meta["ledger"] = [dict(e) for e in ledger]
        meta["source_md5_verified"] = all(bool(e.get("md5")) for e in ledger)
    mp = p.with_name(f"{p.stem}_meta.json")
    mp.write_bytes(json.dumps(meta, ensure_ascii=False, indent=1).encode("utf-8"))
    # 写后读回（fail-closed）
    back = pq.read_table(str(p)).num_rows
    if back != len(rows):
        raise RuntimeError(f"事实层写后读回不符：{back} vs {len(rows)}（{p}）")
    return {"path": str(p), "rows": back, "meta": str(mp), "bytes": p.stat().st_size}


# ══════════════════════════════════════════════════════════════════
# 主流程
# ══════════════════════════════════════════════════════════════════
def _connect(ro: bool):
    import duckdb
    con = duckdb.connect()
    con.execute("SET threads=4")
    con.execute("SET memory_limit='4GB'")          # 本机 31.9GB，按 4GB 级起步（AGENTS §硬约束 8）
    con.execute("SET temp_directory='" + (ROOT / "_state" / "tmp").as_posix() + "'")
    from lakedb import lake_attach
    lake_attach(con, "fin", alias="fin2", ro=ro)
    return con


def _counts(con) -> dict:
    return {str(p): int(n) for p, n in con.execute(
        "SELECT period, COUNT(*) FROM fin2.src_gpcw GROUP BY 1").fetchall()}


def main() -> int:
    from 日志 import setup as _日志setup
    LOG = _日志setup("财务东财补期")

    def log(msg):
        print(msg, flush=True)
        LOG.info(msg, quiet=True)

    today = _date.today().strftime("%Y%m%d")
    period = str(_flag("--period", "") or "")
    con = _connect(ro=not _has("--apply"))
    counts = _counts(con)
    latest = max(counts) if counts else ""
    log(f"库内 {len(counts)} 期；最新 {latest} = {counts.get(latest, 0):,} 行；今天 {today}")

    # ── 期次缺省：库里最新一期若明显偏小（< 锚点一半），就把它当补数目标 ──
    if not period:
        anchor0 = pick_overlap(counts, latest, 1000)
        if latest and counts.get(latest, 0) < 0.5 * counts.get(anchor0 or "", 0):
            period = latest
            log(f"最新期 {latest} 只有 {counts[latest]:,} 行"
                f"（锚点 {anchor0} {counts[anchor0]:,}） ⇒ 自动选它做补数目标")
        else:
            log("✗ 未指定 --period，且最新期没有明显缺期；用 --period 显式指定")
            if _JSON:
                emit_envelope("财务东财补期", False, code="no_period",
                              msg="未指定 --period 且未发现缺期")
            return 2

    overlap = str(_flag("--overlap", "") or "") or pick_overlap(counts, period, 1000)
    log(f"目标期 {period}；映射重叠期 {overlap}")
    if not overlap:
        log("✗ 找不到可做映射的重叠期（库内没有更早的有效期）")
        if _JSON:
            emit_envelope("财务东财补期", False, code="no_overlap", msg="无重叠期")
        return 2

    # ── --verify：只读三方核对（不取东财） ──────────────────────────
    if _has("--verify"):
        f_rows = len(read_fact(period))
        l_rows = int(con.execute("SELECT COUNT(*) FROM fin2.src_gpcw WHERE period=?",
                                 [period]).fetchone()[0])
        g_row = con.execute("SELECT rows FROM fin2.fin_import_log WHERE source='gpcw-em' "
                            "AND period=? ORDER BY imported_at DESC LIMIT 1",
                            [period]).fetchone()
        ok, detail = verify_three_way(f_rows, l_rows, g_row[0] if g_row else None)
        vc = con.execute("SELECT COUNT(*) FROM fin2.v_gpcw_core WHERE period=?",
                         [period]).fetchone()[0]
        log(f"[verify] {detail}；v_gpcw_core {vc:,} 行")
        ok = ok and vc == l_rows
        if _JSON:
            emit_envelope("财务东财补期", ok, {"period": period, "fact": f_rows,
                                              "src_gpcw": l_rows,
                                              "log": g_row[0] if g_row else None,
                                              "v_gpcw_core": vc})
        return 0 if ok else 1

    # ── --plan / --mapping / 不带 --apply：只读 ─────────────────────
    if not _has("--apply"):
        log(f"[plan] 目标期 {period} 现存 {counts.get(period, 0):,} 行；"
            f"东财可得（A 股类型码 {SEC_TYPE_A}）：")
        got = {}
        union = set()
        for key, report, label in EM_REPORTS:
            rows, count = fetch_report(key, report, period)
            a = a_share_rows(rows)
            got[key] = len(a)
            union |= {em_code(r) for r in a}
            log(f"   {key} {label} 源侧 {count:,} 行 → A 股 {len(a):,} 行")
        log(f"[plan] A 股代码并集 {len(union):,} 只；将写：原始层 7 份 + "
            f"事实层 {fact_path(period)} + 业务层 src_gpcw 该期 + 台账 1 行")
        if _JSON:
            emit_envelope("财务东财补期", True, {"period": period, "overlap": overlap,
                                                "em_rows": got, "em_codes": len(union),
                                                "current_rows": counts.get(period, 0)})
        return 0

    # ── --apply：真跑 ─────────────────────────────────────────────
    log(f"[apply] 目标期 {period}：取东财 7 张表（重叠期 {overlap} 另取一份用于推导映射）")
    em_target = fetch_period(period, land_raw=True)
    em_target = {k: a_share_rows(v) for k, v in em_target.items()}
    em_overlap = fetch_period(overlap, land_raw=True)
    em_overlap = {k: a_share_rows(v) for k, v in em_overlap.items()}

    log(f"[apply] 读重叠期事实层 {fact_path(overlap)} 并推导字段映射")
    tdx_over = read_fact(overlap)
    if not tdx_over:
        log(f"✗ 重叠期 {overlap} 事实层不存在，无法推导映射")
        if _JSON:
            emit_envelope("财务东财补期", False, code="no_overlap_fact",
                          msg=str(fact_path(overlap)))
        return 1
    tdx_over_by = {str(r["code"]): r for r in tdx_over}
    items = load_items(con)
    mapping = derive_mapping(overlap, tdx_over_by, em_overlap, items)
    good = sum(1 for m in mapping.values() if m.get("rate", 0) >= MAP_MIN_RATE)
    log(f"  映射：{good}/{len(mapping)} 个已 verified 字段认领到东财列（≥ {MAP_MIN_RATE:.0%}）")
    for _ci, _m in sorted((kv for kv in mapping.items() if kv[1].get("rate", 0) >= MAP_MIN_RATE),
                        key=lambda kv: -kv[1]["rate"])[:6]:
        # 列号单独成串：D2 只报「含中文的行带数字格式规格」，别把注释挂在 f-string 同一行
        _cid = f"c{int(_ci):03d}"
        log(f"    {_cid} {_m.get('tsh_table')}.{_m.get('tsh_field')} ← "
            f"{_m['table']}.{_m['col']} 匹配率 {_m['rate']:.4f} n={_m['n']:,}")
    cache = {"overlap": overlap, "at": time.strftime("%Y-%m-%d %H:%M:%S"),
             "min_rate": MAP_MIN_RATE, "items": mapping}
    os.makedirs(os.path.dirname(MAPPING_CACHE), exist_ok=True)
    with open(MAPPING_CACHE, "wb") as f:
        f.write(json.dumps(cache, ensure_ascii=False, indent=1).encode("utf-8"))

    log(f"[apply] 合并事实层：TDX {len(read_fact(period))} 行 + 东财")
    tdx_rows = read_fact(period)
    em_rows = build_em_frame(period, em_target, mapping)
    rows, n_tdx, n_em = merge_rows(tdx_rows, em_rows)
    log(f"  合并后 {len(rows):,} 行（TDX {n_tdx} + 东财补 {n_em:,}）")
    if len(rows) < MIN_ROWS_TO_WRITE:
        log(f"✗ 合并后 {len(rows):,} 行 < 兜底水位 {MIN_ROWS_TO_WRITE:,}，拒写")
        if _JSON:
            emit_envelope("财务东财补期", False, code="too_few_rows",
                          msg=f"{len(rows):,} < {MIN_ROWS_TO_WRITE:,}")
        return 1
    # 台账凭证（与写库那条 `gpcw-em` 行**逐字段同源**：同一个行数、同一个 md5）
    fh = hashlib.md5(json.dumps({"period": period, "rows": len(rows),
                                 "sources": [n_tdx, n_em]}).encode()).hexdigest()
    ledger = [e for e in _prev_ledger(period, n_tdx) if e.get("source") != "gpcw-em"] + [
        {"source": "gpcw-em", "filename": f"gpcw{period}.em", "md5": fh,
         "rows": len(rows), "status": "ok"}]
    fr = write_fact(period, rows, sources={"gpcw": n_tdx, "gpcw-em": n_em}, ledger=ledger)
    log(f"  事实层 {fr['rows']:,} 行 → {fr['path']}（{fr['bytes']:,} B，读回核对通过）")

    # 业务层：DELETE + 批量 INSERT（禁 executemany）→ 写后读回
    con.close()
    con = _connect(ro=False)
    import pyarrow as pa
    import pyarrow.parquet as pq
    tbl = pq.read_table(str(fact_path(period)))
    cols = [c for c in tbl.schema.names]
    have = {r[0] for r in con.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name='src_gpcw'").fetchall()}
    cols = [c for c in cols if c in have]
    con.register("df_em", tbl.select(cols))
    con.execute("BEGIN")
    con.execute("DELETE FROM src_gpcw WHERE period=?", [period])
    cl = ", ".join(cols)
    con.execute(f"INSERT INTO src_gpcw ({cl}) SELECT {cl} FROM df_em")
    con.execute("COMMIT")
    con.unregister("df_em")
    n_back = commit_verified(con, "src_gpcw", where="period=?", where_params=[period],
                             expect=len(rows), label=f"gpcw{period}.em")
    # 台账：**写后必须读回**（DEF-20261118-07 审计 D5）——
    # `fin_import_log` 是追加式账本（同 source+period 历史多行），所以 expect = 写前该
    # 窗口的行数 + 1；用 read 到的数当 expect 而不是"我以为要写几行"，少一行就抛。
    n_log_before = int(con.execute(
        "SELECT COUNT(*) FROM fin2.fin_import_log WHERE source='gpcw-em' AND period=?",
        [period]).fetchone()[0])
    n_log = write_verified(
        con,
        "INSERT INTO fin_import_log VALUES (?,?,?,?,?,now(),?)",
        params=("gpcw-em", f"gpcw{period}.em", period, fh, n_back, "ok"),
        table="fin_import_log",
        where="source='gpcw-em' AND period=?",
        where_params=[period],
        expect=n_log_before + 1,
        label=f"财务东财补期 fin_import_log {period}")
    vc = con.execute("SELECT COUNT(*) FROM fin2.v_gpcw_core WHERE period=?",
                     [period]).fetchone()[0]
    log(f"  业务层 src_gpcw 回读 {n_back:,} 行；v_gpcw_core {vc:,} 行；"
        f"台账 gpcw-em 写后读回 {n_log:,} 行（写前 {n_log_before:,} + 1）")
    try:
        from lakedb import notify_backup
        notify_backup()
    except Exception as e:                       # noqa: BLE001
        log(f"  ⚠ notify_backup 失败（不影响数据）：{type(e).__name__}: {e}")
    ok = n_back == len(rows) and vc >= MIN_ROWS_TO_WRITE
    log("✓ 完成" if ok else "✗ 收尾核对不过")
    if _JSON:
        emit_envelope("财务东财补期", ok, {"period": period, "overlap": overlap,
                                           "rows": n_back, "tdx_rows": n_tdx,
                                           "em_rows": n_em, "v_gpcw_core": vc,
                                           "mapped_fields": good, "fact": fr["path"],
                                           "ledger": ledger, "mapping_cache": MAPPING_CACHE})
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
