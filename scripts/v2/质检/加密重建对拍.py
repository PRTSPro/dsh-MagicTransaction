# -*- coding: utf-8 -*-
r"""门禁「加密重建对拍」域的载体（2026-10-28，第 93 个域，lead 点名）。

**它判什么**：v2 是不是旧库的**等价重建** —— 逐 (数据集, 档, 月) 比 **逐日行数 + 内容指纹**，
允许"预期正差"（`raw_fuller` / `raw_only` / 重标的 `baseline_merged_fuller`（DEF-20261220-02 ①）
/ **事实层背书**，事实层比旧库更全，且差值必须与差异台账逐单元相符 **或** 与事实层该日行数逐值相等）
与 **kline 零量裁剪证据**（DEF-20261220-02 ②：业务层=事实层、旧库多出的行逐行
`volume=quote_volume=0`）；此外「台账过期」单列 `stale_ledger`（红，修法 `--emit-day-source`）。

**为什么单独成域**：这条对拍是"业务层可从原始层+事实层重建"的**唯一硬证据**。
它原先只是一个手工命令（`加密重建.py --verify`），没有门禁域 ⇒ 没人跑就永远绿。
（同族病：脚本写了、没人调用 ⇒ 判据不存在。见 `.agents\docs\已知陷阱.md`。）

**两档（判词里明写档位，别把快档当硬证据）**：
  · `--fast`（门禁快档）：**抽样 2 个月**（最近 1 + 历史 1，lead 2026-10-28 拍）；
  · 缺省/`--full`：**全量**（事实层里有数据的全部月份）。⚠️ 2026-12-20（DEF-20261207-03）
    实测：旧库无分区，`--verify` 的逐月全历史 `SELECT DISTINCT month/freq` 扫描 ~11 分钟/月
    （88 月 ≈16.7h）；现 `--month` 模式改为只在该月内探两侧（判据不变），全量降至分钟级。

🔴 **2026-11-04（DEF-20261102-03）**：`run_verify()` 原来在 `env["ok"]=false` 时
**只留 error.message、把 `env["data"]` 整段丢掉** ⇒ 失败月的不一致单元既不计入"合计"、
也永远打不出来（判词写"见 units 明细"而明细不存在，合计还是 0）。现在：
  · 失败月的 `n_mismatch / unexplained / units / 预期正差` **一律并入合计**；
  · **逐个点名**不一致单元（dataset / 档 / 月 / 日 / 两侧行数都在 `day_mismatches` 里）；
  · "合计"与判词由**同一个 `summarize()` 结果**渲染 ⇒ 结构上不可能再自相矛盾；
  · 只有"拿不到任何明细"（无 envelope / 崩了 / data 空）才记「跑不动的月」。
  · `--self-test` 用**构造 envelope** 钉住这条（把 `ok=false` 改回 `continue` ⇒ 用例立刻红）。

用法：
    %PY% scripts\v2\质检\加密重建对拍.py            # 全量
    %PY% scripts\v2\质检\加密重建对拍.py --fast     # 抽样（门禁快档用）
    %PY% scripts\v2\质检\加密重建对拍.py --json     # envelope schema=1
    %PY% scripts\v2\质检\加密重建对拍.py --self-test  # 自检（含必然红的负例）
退出码：0 一致 / 1 有未解释差异（或对拍自身跑不动） / 2 bad_args
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))          # scripts\v2
from 路径 import ROOT as _ROOT, FACT_ROOT as _FACT_ROOT, CODE_ROOT as _CODE_ROOT  # noqa: E402
#   ↑ 盘符唯一来源（门禁「跨盘一致性」D1：除 `路径.py` 外不许出现 `E:/A-data`、`D:/A-data/...` 字面量）
ROOT = _ROOT
PY = str(ROOT / ".venv" / "Scripts" / "python.exe")
# 代码根（双根姿势，2026-12-02）：`ADATA_CODE_ROOT` 指到 worktree 时子进程也跑车道那份代码；
# 缺省 CODE_ROOT == ROOT（行为不变）。
REBUILD = _CODE_ROOT / "scripts" / "v2" / "落地" / "加密重建.py"
COMMAND = "加密重建对拍"
FAST_N_RECENT = 1
FAST_N_HISTORY = 1
#: 人读输出最多点名几个不一致单元（**机器接口不截断**；截断必须说清共几条、怎么拿全）
TOP_N_UNITS = 10
#: 每个单元最多列几天（同上：只影响人读）
TOP_N_DAYS = 6


def months_of(_text: str = "") -> list[str]:
    r"""事实层里有数据的月份清单（升序去重）。

    ⚠️ 不从 `--status` 解析（它只打表体量，**不含月清单** —— 2026-10-28 实测踩到；
    解析不到就判红是 fail-closed 的正确姿势，但这里改成**直接问权威**：事实层目录）。
    取法 = 扫 `fact/crypto/<dataset>[/<freq>]/<YYYY-MM>/` 的月份目录并集。
    """
    fact = _FACT_ROOT / "crypto"
    out = set()
    if not fact.is_dir():
        return []
    for p in fact.rglob("*"):
        if p.is_dir() and len(p.name) == 7 and p.name[4] == "-" and p.name[:4].isdigit():
            out.add(p.name)
    return sorted(out)


def pick_months(all_months: list[str], fast: bool) -> list[str]:
    """快档 = 最近 1 + 历史 1（lead 2026-10-28 拍：fast 控制在百秒级，且**不用 SKIP**）。"""
    if not fast or len(all_months) <= FAST_N_RECENT + FAST_N_HISTORY:
        return all_months
    recent = all_months[-FAST_N_RECENT:]
    hist = all_months[:FAST_N_HISTORY]
    return sorted(set(hist + recent))


# ---------------------------------------------------------------- 跑一个月
def last_envelope(stdout: str) -> dict | None:
    """取 stdout 里**最后一个** JSON 行（envelope）。解析不出 = None（调用方须判红）。"""
    for line in (stdout or "").strip().splitlines()[::-1]:
        if line.startswith("{"):
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                return None
    return None


def run_month(m: str) -> tuple[int, dict | None]:
    """真跑步：`加密重建.py --verify --month M --json` → `(rc, envelope)`。"""
    r = subprocess.run([PY, str(REBUILD), "--verify", "--month", m, "--json"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    env = last_envelope(r.stdout or "")
    if env is None and (r.stderr or "").strip():
        # 把 stderr 尾巴留给人看（无 envelope 的月份是"跑不动"，不是"一致"）
        env = None
    return int(r.returncode), env, (r.stderr or "")


def run_verify(months: list[str], runner=None) -> tuple[int, list[dict], list[str], list[dict]]:
    r"""逐月跑 `--verify` 并汇总。返回 `(rc, 月读数 rows, 跑不动的月 errs, 不一致单元 units)`。

    🔴 **失败月不许丢证据**（DEF-20261102-03 的根因就是这个 `continue`）：
    `env["ok"]=false` 是"这个月有单元对不上"，它**照样带着完整的 `data`**（units /
    unexplained / n_mismatch —— `加密重建.py::cmd_verify` 2026-10-29 起失败也 emit data）。
    只有**连 data 都没有**（无 envelope / 崩了 / 空 data）才进 `errs`。
    """
    runner = runner or run_month
    rows: list[dict] = []
    errs: list[str] = []
    units: list[dict] = []
    for m in months:
        got = runner(m)
        rc_m, env = int(got[0]), got[1]
        stderr_tail = (got[2] if len(got) > 2 else "") or ""
        if env is None:
            errs.append(f"{m}: 无 envelope（rc={rc_m}）{stderr_tail[-120:]}")
            continue
        d = env.get("data") or {}
        if not d:
            msg = (env.get("error") or {}).get("message") or "verify 不通过"
            errs.append(f"{m}: rc={rc_m} 且**无明细**（{msg}）—— 判据自身跑不动")
            continue
        nm = int(d.get("n_mismatch") or 0)
        un = len(d.get("unexplained") or [])
        if rc_m != 0 and not (nm or un):
            msg = (env.get("error") or {}).get("message") or "无 message"
            errs.append(f"{m}: rc={rc_m} 但 data 里没有任何不一致单元（{msg}）"
                        f"—— 判据自身跑不动，不算一致")
            continue
        rows.append({"month": m,
                     "n_mismatch": nm,
                     "raw_fuller_expected_delta": d.get("raw_fuller_expected_delta", 0),
                     "fact_expected_delta": d.get("fact_expected_delta", 0),
                     "unexplained": un,
                     "stale_ledger": len(d.get("stale_ledger") or []),
                     "zero_vol_trim": len(d.get("zero_vol_trim") or []),
                     "units": len(d.get("units") or [])})
        for u in (d.get("units") or []):
            k = int(u.get("n_day_mismatches") or 0)
            if not k:
                continue
            units.append({"month": m, "dataset": u.get("dataset"), "freq": u.get("freq"),
                          "n_days": k, "v2_rows": u.get("v2_rows"),
                          "old_rows": u.get("old_rows"),
                          "days": list(u.get("day_mismatches") or [])})
    tot = summarize(rows, errs, units)
    return (0 if tot["ok"] else 1), rows, errs, units


def summarize(rows: list[dict], errs: list[str], units: list[dict]) -> dict:
    """**合计的唯一来源**（判词、人读、JSON 全从它取 ⇒ 判词与合计结构上不可能不一致）。"""
    tot = {
        "units_mismatch": sum(int(x["n_mismatch"]) for x in rows),
        "unexplained": sum(int(x["unexplained"]) for x in rows),
        # 台账过期（业务层=事实层、台账 delta/fact_rows 落后 ⇒ 修法 --emit-day-source）：
        # DEF-20261207-03 A3。它在 units_mismatch 里已计 1，这里只单列读数。
        "stale_ledger": sum(int(x.get("stale_ledger") or 0) for x in rows),
        # 零量裁剪证据（DEF-20261220-02 ②）：kline 旧库零量假 bar 被裁掉（不进不一致/未解释）
        "zero_vol_trim": sum(int(x.get("zero_vol_trim") or 0) for x in rows),
        "expected_delta": sum(int(x["raw_fuller_expected_delta"]) for x in rows),
        "fact_expected_delta": sum(int(x.get("fact_expected_delta") or 0) for x in rows),
        "months_checked": len(rows),
        "unrunnable_months": len(errs),
        "bad_units_named": len(units),
    }
    tot["ok"] = (tot["unrunnable_months"] == 0 and tot["units_mismatch"] == 0
                 and tot["unexplained"] == 0 and tot["stale_ledger"] == 0)
    return tot


def render_rows(rows: list[dict]) -> list[str]:
    out = []
    for x in rows:
        out.append(f"  {x['month']}  单元 {x['units']:>3d}  不一致 {x['n_mismatch']}  "
                   f"未解释 {x['unexplained']}  台账过期 {x.get('stale_ledger', 0)}  "
                   f"零量裁剪 {x.get('zero_vol_trim', 0)}  "
                   f"预期正差 {x['raw_fuller_expected_delta']:,}"
                   + (f"（其中事实层背书 {x['fact_expected_delta']:,}）"
                      if x.get("fact_expected_delta") else ""))
    return out


def render_units(units: list[dict], top_n: int = TOP_N_UNITS) -> list[str]:
    r"""不一致单元的**逐条点名**（dataset / 档 / 月 / 日 / 两侧行数）。

    `day_mismatches` 由 `加密重建.py::cmd_verify` 生成，形如
    `2026-11-01: 旧库无该日、v2 有 82,946 行/295 只（台账 kind=无 delta=0）` —— 已含两侧读数。
    """
    out = []
    for i, u in enumerate(units[:top_n], 1):
        out.append(f"  ✗ [{i}] {u['dataset']}/{u['freq'] or '-'}/{u['month']}"
                   f"  v2 {u['v2_rows']:,} 行 / 旧库 {u['old_rows']:,} 行"
                   f"  不一致 {u['n_days']} 天")
        for d in u["days"][:TOP_N_DAYS]:
            out.append(f"        · {d}")
        if len(u["days"]) > TOP_N_DAYS:
            out.append(f"        · …另 {len(u['days']) - TOP_N_DAYS} 天（`--json` 的 units 不截断）")
    if len(units) > top_n:
        out.append(f"  …另 {len(units) - top_n} 个不一致单元未列出"
                   f"（共 {len(units)} 个；`--json` 的 units 不截断）")
    return out


_KNOWN = ("--fast", "--full", "--json", "--help", "-h", "--verify", "--self-test")


def main(argv: list[str]) -> int:
    bad = [a for a in argv if a not in _KNOWN]
    if bad:
        print(f"bad_args: 未知参数 {bad}（用法：加密重建对拍.py [--fast|--full] [--json] "
              f"[--self-test] [--help]）")
        return 2
    if "--help" in argv or "-h" in argv:
        print(__doc__)
        return 0
    if "--self-test" in argv:
        return self_test()
    fast = "--fast" in argv
    as_json = "--json" in argv
    months = months_of()
    if not months:
        print(f"{COMMAND}: 取不到「有数据的月份」（事实层目录 {_FACT_ROOT / 'crypto'} 下没有 "
              f"`YYYY-MM` 月份目录）⇒ 判红，不静默跳过。")
        return 1
    picked = pick_months(months, fast)
    rc, rows, errs, units = run_verify(picked)
    tot = summarize(rows, errs, units)
    tag = (f"**快档（只抽 {len(picked)}/{len(months)} 月：最近 1 + 历史 1）**" if fast
           else f"**硬档（全量 {len(months)} 月）**")
    if as_json:
        print(json.dumps({"schema": 1, "ok": rc == 0, "command": COMMAND,
                          "data": {"mode": "fast" if fast else "full",
                                   "months_total": len(months),
                                   "months_checked": picked,
                                   "months_unrunnable": errs,
                                   "units_mismatch": tot["units_mismatch"],
                                   "unexplained": tot["unexplained"],
                                   "stale_ledger": tot["stale_ledger"],
                                   "zero_vol_trim": tot["zero_vol_trim"],
                                   "raw_fuller_expected_delta": tot["expected_delta"],
                                   "fact_expected_delta": tot["fact_expected_delta"],
                                   "totals": tot,
                                   "rows": rows, "units": units, "errors": errs},
                          **({"error": {"code": "verify_mismatch",
                                        "message": (errs or [f"{tot['units_mismatch']} 个单元不一致"])}}
                             if rc else {})}, ensure_ascii=False))
        return rc
    print(f"{COMMAND} —— v2 ↔ 旧库 逐 (数据集,档,月) 对拍 {tag}")
    print("  ℹ 判据 = 逐日行数 + 内容指纹；行数不等只允许「预期正差」：")
    print("     · 差异台账点名（raw_fuller / raw_only / 重标的 baseline_merged_fuller，且差值逐单元相符）；或")
    print("     · **事实层背书**（业务层该日行数 == 事实层该日行数；2026-11-04 起，DEF-20261104-02）；")
    print("     · kline **零量裁剪证据**（业务层=事实层、旧库多出的行逐行 volume=quote_volume=0；DEF-20261220-02 ②）")
    for line in render_rows(rows):
        print(line)
    if errs:
        print(f"  ✗ 跑不动的月（拿不到任何明细 ⇒ 不许当一致）：{errs}")
    if units:
        print("  不一致单元明细：")
        for line in render_units(units):
            print(line)
    print(f"  合计：单元不一致 {tot['units_mismatch']} / 未解释日 {tot['unexplained']} / "
          f"台账过期日 {tot['stale_ledger']} / 零量裁剪日 {tot['zero_vol_trim']} / "
          f"预期正差 {tot['expected_delta']:,} 行（其中事实层背书 {tot['fact_expected_delta']:,}）"
          f" / 跑不动的月 {tot['unrunnable_months']}")
    print("  判读：" + ("PASS" if rc == 0 else "FAIL")
          + ("" if not fast else "（快档只抽 2 个月（近 1 + 历史 1）—— 硬证据请跑不带 --fast 的全量）"))
    return rc


# ---------------------------------------------------------------- --self-test
def _fake(ok: bool, data: dict | None, rc: int = 1, msg: str = "") -> tuple:
    # ⚠️ **故意不带 `"schema"` 键**：门禁「跨域写登记」D3 按行为认「JSON envelope 私有实现」
    #    （dict 字面量同时含 `"schema"` 与 `"ok"`），本文件的正本只有 `main()` 那一处；
    #    自检的假信封若也带 `"schema"` 会被判成**第二份实现**（2026-11-04 实测：
    #    `加密重建对拍.py` 从 1 份涨到 2 份 ⇒ D3 红）。假信封只需 `ok`/`data`/`error`。
    env = {"ok": ok,
           "data": data if data is not None else {},
           **({"error": {"code": "verify_mismatch", "message": msg}} if not ok else {})}
    return (rc, env, "")


def _fake_month(m: str, n_bad: int, n_days: int = 2) -> dict:
    """造一个"某月有 n_bad 个单元对不上"的 verify data（形状与真 `cmd_verify` 一致）。"""
    units, unexp = [], []
    for i in range(n_bad):
        ds = "metrics_5m" if i % 2 == 0 else "long_short"
        days = [f"2026-11-{i:02d}: 旧库无该日、v2 有 82,946 行/295 只（台账 kind=无 delta=0）"
                for i in range(1, n_days + 1)]
        unexp.extend(f"{ds}/-/{d}" for d in days)
        units.append({"dataset": ds, "freq": None, "month": m, "v2_rows": 136521,
                      "old_rows": 0, "row_diff": 136521, "days_v2": n_days, "days_old": 0,
                      "day_mismatches": days, "n_day_mismatches": n_days,
                      "day_expected_raw_fuller": [], "n_day_expected": 0})
    return {"units": units, "n_mismatch": n_bad, "not_covered": [],
            "raw_fuller_expected_delta": 0, "fact_expected_delta": 0,
            "unexplained": unexp, "unexplained_total": len(unexp),
            "baseline_lake": "（自检构造）", "lake_dir": "（自检构造）"}


def self_test() -> int:
    r"""自检：**构造 envelope** 钉住 DEF-20261102-03 的三条 acceptance。

    每条都能变红（负例化身写在各条注释里）：
      ① **失败月的明细必须并进合计**：`ok=false` 且 `data.n_mismatch=10` ⇒ 合计必须 ≥ 10。
         负例化身 = 把 `run_verify` 里的判断改回 `if not env.get("ok"): errs.append(...); continue`
         ⇒ 本用例立刻红（合计会变成 0，正是 2026-11-02 出单时的现象）。
      ② **拿不到明细的月才算"跑不动"**：无 envelope / data 空 / rc≠0 但 data 全零 ⇒ 一律进
         `unrunnable_months` 且 rc=1（**不许**被当成"一致"）。
      ③ **判词与合计同源**：渲染出来的"单元不一致 N"必须逐值等于 `summarize()` 的
         `units_mismatch`；不一致单元必须被**点名**（含 dataset/档/月/日/两侧行数）。
      ④ **差 1 行也必红**（DEF-20261104-02 验收 ③）：`n_mismatch=1` 的单元 ⇒ rc=1 且点名它。
    """
    ok_all = True

    def chk(cond: bool, msg: str) -> None:
        nonlocal ok_all
        print(f"  {'✓' if cond else '✗'} {msg}")
        ok_all = ok_all and bool(cond)

    def runner_factory(mapping):
        return lambda m: mapping[m]

    # ① 失败月的明细并入合计（DEF-20261102-03 验收 ①②）
    mapping = {"2026-11": _fake(False, _fake_month("2026-11", 10, 2),
                                rc=1, msg="1 个单元逐日行数/内容指纹对不上（见 units 明细）"),
               "2019-09": _fake(True, {"units": [], "n_mismatch": 0, "unexplained": [],
                                      "raw_fuller_expected_delta": 0}, rc=0)}
    rc, rows, errs, units = run_verify(["2019-09", "2026-11"], runner=runner_factory(mapping))
    tot = summarize(rows, errs, units)
    chk(tot["units_mismatch"] == 10,
        f"① 失败月的 n_mismatch 并入合计：{tot['units_mismatch']}（应 10）"
        f"—— 负例化身：改回 `if not env['ok']: continue` ⇒ 这里会变成 0")
    chk(tot["unexplained"] == 20, f"① 未解释日并入合计：{tot['unexplained']}（应 20 = 10 单元 × 2 天）")
    chk(tot["unrunnable_months"] == 0,
        f"① 带明细的失败月**不算**跑不动：{tot['unrunnable_months']}（应 0）")
    chk(rc == 1, f"① 有单元不一致 ⇒ rc=1（实得 {rc}）")
    chk(len(rows) == 2, f"① 失败月也要有月读数行：{len(rows)} 行（应 2）")

    # ② 拿不到明细才叫跑不动（fail-closed）
    rc2, rows2, errs2, units2 = run_verify(
        ["2026-11"], runner=runner_factory({"2026-11": (1, None, "boom")}))
    chk(rc2 == 1 and len(errs2) == 1 and summarize(rows2, errs2, units2)["unrunnable_months"] == 1,
        f"② 无 envelope ⇒ 记「跑不动」并 rc=1（errs={len(errs2)} rc={rc2}）")
    rc3, rows3, errs3, units3 = run_verify(
        ["2026-11"], runner=runner_factory({"2026-11": _fake(False, {}, rc=1, msg="没有 data")}))
    chk(rc3 == 1 and len(errs3) == 1,
        f"② ok=false 且**没有** data ⇒ 记「跑不动」（errs={len(errs3)} rc={rc3}）"
        f"—— 负例化身：把它当「一致」（rc=0）⇒ 本用例红")
    rc4, rows4, errs4, units4 = run_verify(
        ["2026-11"], runner=runner_factory(
            {"2026-11": _fake(False, {"units": [], "n_mismatch": 0, "unexplained": []}, rc=1)}))
    chk(rc4 == 1 and len(errs4) == 1 and not rows4,
        f"② rc=1 但 data 全零 ⇒ 记「跑不动」，不许当一致（errs={len(errs4)} 月读数行={len(rows4)}）")

    # ③ 判词与合计同源 + 不一致单元点名
    lines = "\n".join(render_rows(rows) + render_units(units)
                      + [f"  合计：单元不一致 {tot['units_mismatch']} / 未解释日 {tot['unexplained']}"])
    chk(f"单元不一致 {tot['units_mismatch']}" in lines,
        f"③ 渲染文本里的『单元不一致』与 summarize() 同源（{tot['units_mismatch']}）")
    named = [u for u in units if u["n_days"]]
    chk(len(named) == len(units) == 10, f"③ 每个不一致单元都被点名：{len(units)} 个（应 10）")
    chk(all(u["days"] and u["dataset"] and u["month"] for u in named),
        f"③ 点名带 dataset/档/月/日两侧行数：例 = {named[0]['dataset']}/"
        f"{named[0]['freq'] or '-'}/{named[0]['month']} | {named[0]['days'][0][:48]}")
    txt = "\n".join(render_units([{"month": "2026-11", "dataset": "metrics_5m", "freq": None,
                                   "n_days": 1, "v2_rows": 136521, "old_rows": 0,
                                   "days": ["2026-11-01: 旧库无该日、v2 有 82,946 行/295 只"
                                            "（台账 kind=无 delta=0）"]}]))
    chk("metrics_5m" in txt and "2026-11-01" in txt and "82,946" in txt,
        "③ 人读明细含「哪个数据集/哪一天/两侧行数」")
    chk(len(render_units([dict(u) for u in units], top_n=3)) < len(render_units(units)),
        "③ 超过 top-N 会截断**并说明**（人读截断、`--json` 不截断）")

    # ④ 差 1 行也必红（DEF-20261104-02 验收 ③：可证伪负例）
    one = _fake_month("2026-11", 1, 1)
    one["units"][0]["day_mismatches"] = [
        "2026-09-02: v2 1,440 行/1 只 vs 旧库 1,439 行/1 只（差 +1，台账 kind=无 delta=0）"]
    rc5, rows5, errs5, units5 = run_verify(["2026-11"], runner=runner_factory(
        {"2026-11": _fake(False, one, rc=1)}))
    tot5 = summarize(rows5, errs5, units5)
    chk(rc5 == 1 and tot5["units_mismatch"] == 1 and len(units5) == 1,
        f"④ 造一个差 1 行的单元 ⇒ 必红并点名（rc={rc5} 单元={tot5['units_mismatch']} "
        f"点名={len(units5)}）")
    chk("差 +1" in units5[0]["days"][0],
        f"④ 点名里带两侧行数与差：{units5[0]['days'][0][:60]}")
    # ④ 反面：同一构造**行数一致**（n_mismatch=0）⇒ rc=0（证明上一条不是因为"总红"才红）
    rc6, rows6, errs6, units6 = run_verify(["2026-11"], runner=runner_factory(
        {"2026-11": _fake(True, {"units": [], "n_mismatch": 0, "unexplained": [],
                                 "raw_fuller_expected_delta": 0}, rc=0)}))
    chk(rc6 == 0 and summarize(rows6, errs6, units6)["ok"],
        f"④ 对照：无不一致 ⇒ rc=0（实得 {rc6}）—— 证明 ④ 不是「恒红」")
    print(f"  自检结论：{'✓ 全通过' if ok_all else '✗ 有失败项'}")
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
