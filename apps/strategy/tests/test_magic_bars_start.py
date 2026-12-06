# -*- coding: utf-8 -*-
r"""组合策略「装载窗口内行号年龄门槛」必须声明绝对起算点 `bars_start`（r5 漏项的根因回归）。

跑法：`%PY% E:\A-data\apps\strategy\tests\test_magic_bars_start.py`

## 病灶（本文件钉的就是它）

`crypto_magic_r5.py` 曾**缺** `CONFIG["bars_start"]`（2026-11-04 实测：grep 0 处）⇒
`[2026-01-01, 2026-10-30]` 子窗里 **sh 腿 `signal=-1` = 0 行 / 0 天**（补上后 720 行 / 64 天），
而 sh 腿占约 40% 净额 ⇒ **子窗里整条腿不存在**。当时**三道关全绿**：

* `test_sh_age_gate_window.py` 7/7 PASS —— 因为它 `GEN = …/crypto_magic_r4b.py`，**只钉一个文件**；
* 门禁「策略层测试」绿（跑的就是上面那 7 例）；
* 注册验收绿（只核锚点读数的**全窗**复现，不含子窗）。

⇒ 判据必须从「钉单个文件」升级成「**扫全部组合策略**」，否则新派生的组合（r6 / 候选J…）会再漏。

## 判据（五组，全部能变红）

1. 🔴 **全员声明扫描（主判据）**：扫 `apps/strategy/examples/crypto/magic/crypto_magic_*.py` 全部组合文件（家族目录，2026-11-22 布局）。
   「装载窗口内行号年龄门槛」的机械定义（两条同时成立）：
   ① 存在别名 `<a>` 由 `row_number() OVER (PARTITION BY <标的> ORDER BY time) AS <a>` 定义
      —— 它数的是**本次装载窗口内**的 bar 序号（`ctx.sql_signal` 把物化 parquet 建成 `bars` 视图）；
   ② SQL 里出现 `<a> >= <整数>`（右值必须是**数字字面量**；`p.rn >= s.ev_rn` 这类比较不算门槛）。
   命中 ⇒ `CONFIG["bars_start"]` 必须：非空、`^\d{8}$` 且可解析成真日期、**不晚于 `CONFIG.period[0]`**
   （晚于它 ⇒ 该窗口的装载起点仍由窗口推，门槛又变回相对量，等于没修）。
2. **例外只有一种，且机械可验**：组合文件的 `生成元数据` 里腿 sha 与**当前**腿文件不一致
   ⇒ 该文件是**历史留档**（`compose.py` 已无法复现它，legs 早就不在了）⇒ 允许缺，但**列 SKIP 并点名**，
   且断言它**确实**过期（"过期"不成立 ⇒ 判红，防止把豁免扩大）。
   **手写文件（无生成元数据，如 r5）一律按在役判** —— 手写更得自己声明，没人替它生成。
3. **判据自证（表驱动，纯函数）**：7 组合成输入各自的归属，含"有门槛 + 无 bars_start ⇒ FAIL"。
4. **端到端变红**：在**临时目录**造 3 个样例文件，跑**同一套扫描代码**，断言三态齐备
   （`FAIL` 在役缺 / `SKIP` 留档缺 / `PASS` 已声明）且 FAIL 点名正确文件。
   ⇒ 这就是"新派生组合漏了会被抓"的实证。
5. **覆盖面自证**：扫描文件数 == rglob 数（家族目录递归）；命中门槛的集合必须**包含** `crypto_magic_r4b.py` 与
   `crypto_magic_r5.py`（防"glob 断了 / 正则失效 ⇒ 空扫假绿"）；命中数 > 0。

## 不判什么（分工，别混）

* **不判门槛数值合不合理**（`2400` 根 vs `age_bars` 口径属策略决策 / 生产模式）；
* **不判语义等价**：子窗 ≡ 全窗的**逐位**证明在 `test_sh_age_gate_window.py`（以 r4b 为样例做深证）；
  本文件只管"**每个**组合都钉了绝对锚点"这一条**结构**判据 —— 两者是不同层，都要有。
* 不判 `age_bars` 路线（`crypto_magic_r3` 用装配层绝对量 `age_bars`，本身**不需要** `bars_start`）：
  它没有 `ORDER BY time` 的 bar 序别名，因此不在命中集里 —— 这是设计如此，不是漏判。

## 变红自证（人工跑过，见第 4 组）

* 把一个在役组合的 `bars_start` 删掉 ⇒ 该文件 FAIL、rc=1；
* 把 `bars_start` 写成 `"2024-02-01"` / 空串 / `"20240201"`（== period[0]，不早于）⇒ FAIL；
* 把某文件的 `生成元数据` 腿 sha 改成过期值 ⇒ 从 FAIL 降为 SKIP（**并点名**），且扫描数变化可观测；
* 把 `row_number()` 的 `ORDER BY time` 改成 `ORDER BY trig_time` ⇒ 不再命中（r1/r1_b/r2 就是这种：
  它们的 `rn` 是**事件序号**，不是 bar 序号）。
"""
from __future__ import annotations

import ast
import json
import re
import sys
import tempfile
from datetime import datetime
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

# 仓根走**单一来源**（门禁「跨盘一致性」D1：新文件里不许出现硬编码根字面量）
import pathlib as _pl_p  # noqa: E402
import sys as _sys_p  # noqa: E402

_sys_p.path.insert(0, str(_pl_p.Path(__file__).resolve().parents[3] / "scripts" / "v2"))
from 路径 import ROOT  # noqa: E402

CRYPTO = ROOT / "apps" / "strategy" / "examples" / "crypto"
GLOB = "crypto_magic_*.py"

PASS = FAIL = SKIP = 0

#: 「装载窗口内行号」别名：`row_number() OVER (PARTITION BY <sym> ORDER BY time) AS <alias>`
#: ⚠️ 必须钉住 `ORDER BY time`（bar 时间序）：`ORDER BY trig_time` 那类是**事件序号**，不是年龄门槛
#:   （`crypto_magic_r1` / `r1_b` / `r2` 就是这种，别误判）。
BAR_RN_ALIAS = re.compile(
    r"row_number\s*\(\s*\)\s*OVER\s*\(\s*PARTITION\s+BY\s+\w+\s+ORDER\s+BY\s+time\s*\)"
    r"\s*AS\s+(\w+)", re.I | re.S)

#: 策略文件里 `signals()` 可能用到的白名单内建（与 `compose.py::load_leg` 同款受限执行）
_ALLOWED = {"abs": abs, "min": min, "max": max, "len": len, "range": range, "int": int,
            "float": float, "str": str, "bool": bool, "round": round, "list": list,
            "dict": dict, "set": set, "tuple": tuple, "enumerate": enumerate, "zip": zip,
            "sorted": sorted, "sum": sum, "any": any, "all": all, "isinstance": isinstance,
            "print": print, "ValueError": ValueError}

META_TAG = "生成元数据："


# ─────────────────────────── 计数与输出 ───────────────────────────
def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {detail}")


def skip(desc: str, why: str) -> None:
    global SKIP
    SKIP += 1
    print(f"  [SKIP] {desc}  —— {why}")


# ─────────────────────────── 判据（纯函数） ───────────────────────────
def detect_age_gates(sql: str) -> tuple[list[str], list[tuple[str, int]]]:
    """返回 (bar 序别名列表, 门槛列表[(别名, 整数)])。纯函数，供判据自证复用。"""
    text = sql or ""
    aliases = sorted(set(BAR_RN_ALIAS.findall(text)))
    gates: list[tuple[str, int]] = []
    for a in aliases:
        for n in re.findall(rf"\b{re.escape(a)}\s*>=\s*(\d+)", text):
            gates.append((a, int(n)))
    return aliases, gates


def judge(*, sql: str, config: dict, stale_legs: bool) -> tuple[str, str]:
    """纯函数 → (verdict ∈ PASS/FAIL/SKIP, detail)。

    `stale_legs=True` 只对"生成元数据的腿 sha 已过期（compose 无法复现）"的历史留档成立；
    手写文件调用方必须传 False（= 按在役判）。
    """
    cfg = config or {}
    aliases, gates = detect_age_gates(sql)
    if not gates:
        return "PASS", (f"无装载窗口内行号门槛（bar 序别名 {aliases or '—'}；"
                        f"若用装配层绝对量 age_bars 则本判据不适用）")
    gates_desc = ", ".join(f"{a}>={n}" for a, n in gates)
    period = [str(x) for x in (cfg.get("period") or [])]
    problems: list[str] = []
    bs = cfg.get("bars_start")
    bs_s = str(bs).strip() if isinstance(bs, str) else ""
    if not bs_s:
        problems.append("CONFIG.bars_start 缺失/空 —— 门槛会随装载窗口漂移（子窗里整段失效）")
    else:
        if not re.fullmatch(r"\d{8}", bs_s):
            problems.append(f"bars_start={bs_s!r} 不是 8 位日期（YYYYMMDD）")
        else:
            try:
                datetime.strptime(bs_s, "%Y%m%d")
            except ValueError:
                problems.append(f"bars_start={bs_s!r} 不是合法日期")
            if period and re.fullmatch(r"\d{8}", period[0]) and bs_s > period[0]:
                problems.append(f"bars_start={bs_s} 晚于 period[0]={period[0]}"
                                " ⇒ 该窗口的装载起点仍由窗口推，门槛又变回相对量")
    if not problems:
        tail = f"（≤ period[0]={period[0]}）" if period else ""
        return "PASS", f"门槛 {gates_desc} + bars_start={bs_s}{tail}"
    detail = "；".join(problems) + f"｜门槛 {gates_desc}"
    if stale_legs:
        return "SKIP", "历史留档（生成元数据里的腿 sha 已过期 ⇒ compose 已无法复现本文件）：" + detail
    return "FAIL", detail


# ─────────────────────────── 读文件 ───────────────────────────
class _NoSqlPanel(Exception):
    """Python 计算型策略调 `ctx.sql(...)` 取面板时抛这个：静态采集**不提供数据**。

    为什么用它区分两类策略（DEF-20261206-02）：
    · **SQL 装配型**（r5e/r4b 及合成样例）：`signals(ctx)` 通过 `ctx.sql_signal(...)` **返回 SQL 文本**
      ⇒ 我们能截到 SQL、照旧判行号门槛；
    · **Python 计算型**（crypto_magic_isoI_v1 / _momo_v1）：`signals(ctx)` 调 `ctx.sql(...)` 取面板
      再用 pandas 算 ⇒ 没有 SQL 文本可采。以前给它一个 `sql=None` 的 cap，会在 `ctx.sql()`
      上 `TypeError: 'NoneType' object is not callable`，被误判成"策略坏了"。
    ⚠️ 只吞这一个异常：其它异常一律照旧 FAIL（fail-closed，真坏了不许读成"不适用"）。
    """


class _Cap:
    """截 `signals()` 产出的 SQL 文本（不执行 SQL、不连库）。"""

    sql_text: str | None = None

    def sql_signal(self, sql: str) -> str:
        self.sql_text = sql
        return sql

    def sql(self, *_a, **_k):
        raise _NoSqlPanel()


def load_composite(path: Path) -> tuple[str, dict, str]:
    """按 compose/loader 同款**受限执行**取 (SQL 文本, CONFIG, docstring)。

    为什么不走 `strategy.loader.load()`：本判据是**静态声明判据**，不该因为某个历史留档文件
    过不了 loader 的其它守卫（域/池/必需字段）而"判不了"——判不了就没人知道它缺 bars_start。
    """
    import numpy as np
    import pandas as pd

    raw = path.read_text(encoding="utf-8")
    ns: dict = {"__builtins__": _ALLOWED, "__name__": "magic_bars_start_probe",
                "pd": pd, "np": np}
    exec(compile(raw, str(path), "exec"), ns)  # noqa: S102 —— 本仓策略文件的既定执行方式
    cap = _Cap()
    # 🔴 DEF-20261206-02（2026-12-06）：两类策略分开采集（详见 `_NoSqlPanel` 的 docstring）——
    #    SQL 装配型照旧截 SQL；Python 计算型在 `ctx.sql(...)` 上抛 `_NoSqlPanel` ⇒ sql=""（无可判门槛）。
    #    ⚠️ 只吞这一个异常：别的异常照旧往上抛 ⇒ scan_dir 判 FAIL（fail-closed）。
    try:
        ns["signals"](cap)
        sql = cap.sql_text or ""
    except _NoSqlPanel:
        sql = ""
    doc = ast.get_docstring(ast.parse(raw), clean=False) or ""
    return sql, (ns.get("CONFIG") or {}), doc


def meta_legs(doc: str) -> list | None:
    """从 docstring 的 `生成元数据：{...}` 取 legs；无该行 ⇒ None（= 手写文件）。"""
    i = (doc or "").find(META_TAG)
    if i < 0:
        return None
    line = doc[i + len(META_TAG):].split("\n")[0].strip()
    try:
        return json.loads(line).get("legs")
    except Exception:  # noqa: BLE001
        return None


def current_leg_shas() -> dict:
    """当前腿文件 sha256[:16]（= compose 写进生成元数据的那种指纹）。"""
    import hashlib
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest()[:16]
            for p in sorted(CRYPTO.rglob("*.py")) if "_retired" not in p.parts}


def scan_dir(d: Path, leg_shas: dict) -> list[dict]:
    """扫一个目录下的 `crypto_magic_*.py` → 每文件一行 {name, verdict, detail, gates}。"""
    rows: list[dict] = []
    for f in sorted(d.rglob(GLOB)):
        row = {"name": f.name}
        try:
            sql, cfg, doc = load_composite(f)
        except Exception as e:  # noqa: BLE001
            # fail-closed：解析不了 = 判不了 = 红（本仓反复踩过"缺字段被读成没问题"）
            rows.append({**row, "verdict": "FAIL",
                         "detail": f"无法解析（取不到 signals() 的 SQL）：{type(e).__name__}: {e}",
                         "gates": []})
            continue
        legs = meta_legs(doc)
        if legs is None:
            stale, why = False, "手写文件（无生成元数据）⇒ 按在役判"
        else:
            mism = [l.get("file") for l in legs if leg_shas.get(str(l.get("file"))) != l.get("sha256")]
            stale = bool(mism)
            why = (f"腿 sha 已过期 {mism[:2]}{'…' if len(mism) > 2 else ''} ⇒ 历史留档"
                   if stale else "腿 sha 全当前 ⇒ 在役")
        verdict, detail = judge(sql=sql, config=cfg, stale_legs=stale)
        rows.append({**row, "verdict": verdict, "detail": f"{detail}｜{why}",
                     "gates": detect_age_gates(sql)[1]})
    return rows


def active_composites(leg_shas: dict) -> list[Path]:
    """真目录里「**在役**（生成元数据腿 sha 全当前）+ 含可删 `bars_start` 行」的生成组合。

    为什么需要它（2026-11-17）：负例原先**写死** `crypto_magic_r4b.py`。一旦该文件的腿 sha 过期
    （= compose 已无法复现 ⇒ 判据按「历史留档」判 SKIP），负例就永远等不到 FAIL —— 实测正是这样
    静默退化成 SKIP（2026-11-17 live 块 +13 行把 r4b 的腿 sha 顶过期）。⇒ 负例必须**从元数据挑在役
    组合**；一个都挑不到时由调用处**明确判红**，不许拿 SKIP 冒充绿。
    """
    out: list[Path] = []
    for f in sorted(CRYPTO.rglob(GLOB)):
        try:
            _sql, _cfg, doc = load_composite(f)
        except Exception:  # noqa: BLE001
            continue  # 解析不了的由 scan_dir 判红，负例素材不重复计
        legs = meta_legs(doc)
        if legs is None:
            continue  # 手写文件没有"腿 sha 过期"这回事；本负例要的是"可复现的在役生成物"
        if any(leg_shas.get(str(l.get("file"))) != l.get("sha256") for l in legs):
            continue  # 历史留档
        if re.search(r'\n[ \t]*"bars_start":[ \t]*"[^"]*",', f.read_text(encoding="utf-8")):
            out.append(f)
    return out


# ─────────────────────────── 合成源码（自证用） ───────────────────────────
_SYNTH = '''# -*- coding: utf-8 -*-
"""合成样例（判据自证用，不落系统目录）。

__META_LINE__
"""

CONFIG = {
    "name": "__NAME__",
    "market": "crypto",
    "bars": "crypto:4h",
    "period": ["20240201", "20261030"],
__BARS_START_LINE__    "params": {"bars_warmup_bars": 800},
}


def signals(ctx):
    return ctx.sql_signal("""
        WITH b AS (SELECT ts_code, time, close,
                          row_number() OVER (PARTITION BY ts_code ORDER BY time) AS rn
                   FROM bars)
        SELECT ts_code, time, CAST(CASE WHEN __GATE__ THEN -1 ELSE 0 END AS INTEGER) AS signal
        FROM b ORDER BY time, ts_code
    """)
'''

_CUR_SHA = "deadbeefdeadbeef"          # 占位：真值在 main 里替换成"当前腿 sha"
_STALE_SHA = "0000000000000000"

#: 🔴 DEF-20261206-02 夹具：**Python 计算型**策略（无 `SQL_TEMPLATE`）。
#: `signals()` 故意写成"一被调用就炸"——静态采集器本就不该调它。
#: 把 `load_composite` 改回"一律调 signals()"⇒ 扫出来的判读变 FAIL ⇒ 本用例立刻红。
_PY_SYNTH = '''# -*- coding: utf-8 -*-
"""合成：Python 计算型（`signals` 调 `ctx.sql(...)` 取面板，无 SQL 文本可采）。"""

CONFIG = {
    "name": "crypto_magic_zz_pycalc",
    "market": "crypto",
    "bars": "crypto:5m",
    "period": ["20240201", "20261030"],
}


def signals(ctx):
    b = ctx.sql("SELECT ts_code, time, close FROM bars ORDER BY ts_code, time")
    return b[["ts_code", "time"]]
'''


def synth(name: str, *, gate: str = "rn >= 2400", bars_start: str | None = None,
          meta_sha: str | None = None, meta_file: str = "crypto_bear_rally_fade_4h.py") -> str:
    """生成一个合成组合文件文本。`meta_sha=None` ⇒ 无生成元数据（手写）。"""
    meta = "" if meta_sha is None else (
        META_TAG + json.dumps({"legs": [{"leg": "sh", "file": meta_file, "sha256": meta_sha}]},
                              ensure_ascii=False))
    return (_SYNTH.replace("__NAME__", name)
                  .replace("__META_LINE__", meta)
                  .replace("__GATE__", gate)
                  .replace("__BARS_START_LINE__",
                           "" if bars_start is None else f'    "bars_start": "{bars_start}",\n'))


def main() -> int:  # noqa: PLR0915
    print("== 组合策略「装载窗口内行号年龄门槛 ⇒ 必须声明 bars_start」（r5 漏项根因）==")
    leg_shas = current_leg_shas()

    # ── 组 1：判据自证（纯函数表驱动）──
    print("== 1. 判据自证：7 组合成的归属（含「有门槛+无 bars_start ⇒ FAIL」）==")
    cases = [
        ("在役 + 有门槛 + 无 bars_start  ⇒ FAIL",
         dict(sql="row_number() OVER (PARTITION BY ts_code ORDER BY time) AS rn ... rn >= 2400",
              config={"period": ["20240201", "20261030"]}, stale_legs=False), "FAIL"),
        ("留档 + 有门槛 + 无 bars_start  ⇒ SKIP（点名，不冒充通过）",
         dict(sql="row_number() OVER (PARTITION BY ts_code ORDER BY time) AS rn ... rn >= 2400",
              config={"period": ["20240201", "20261030"]}, stale_legs=True), "SKIP"),
        ("在役 + 有门槛 + bars_start 合法 ⇒ PASS",
         dict(sql="row_number() OVER (PARTITION BY ts_code ORDER BY time) AS rn ... rn >= 2400",
              config={"period": ["20240201", "20261030"], "bars_start": "20230920"},
              stale_legs=False), "PASS"),
        ("在役 + 有门槛 + bars_start 晚于 period[0] ⇒ FAIL（等于没修）",
         dict(sql="row_number() OVER (PARTITION BY ts_code ORDER BY time) AS rn ... rn >= 2400",
              config={"period": ["20260101", "20261030"], "bars_start": "20261030"},
              stale_legs=False), "FAIL"),
        ("在役 + 有门槛 + bars_start 非 8 位日期 ⇒ FAIL",
         dict(sql="row_number() OVER (PARTITION BY ts_code ORDER BY time) AS rn ... rn >= 2400",
              config={"period": ["20240201", "20261030"], "bars_start": "2024-02-01"},
              stale_legs=False), "FAIL"),
        ("在役 + 无 bar 序门槛（age_bars 路线 / 事件序号 rn）⇒ PASS 不适用",
         dict(sql="row_number() OVER (PARTITION BY ts_code ORDER BY trig_time) AS rn "
                  "... rn >= 2400 ... age_bars >= 115200",
              config={"period": ["20240201", "20261030"]}, stale_legs=False), "PASS"),
        ("在役 + 门槛右值是列名（p.rn >= s.ev_rn）⇒ 不是门槛，PASS 不适用",
         dict(sql="JOIN g p ON p.rn >= s.ev_rn",
              config={"period": ["20240201", "20261030"]}, stale_legs=False), "PASS"),
    ]
    for desc, kw, want in cases:
        got, detail = judge(**kw)
        ok(f"{desc}（实测 {got}）", got == want, f"期望 {want}，得 {got}：{detail}")

    # ── 组 2：端到端变红（临时目录 + 同一套扫描代码）──
    print("== 2. 端到端变红：临时目录里的样例必须被判 FAIL 并点名 ==")
    tmp = Path(tempfile.mkdtemp(prefix="_adata_magic_bs_"))
    try:
        cur = leg_shas.get("crypto_bear_rally_fade_4h.py", _CUR_SHA)
        (tmp / "crypto_magic_zz_bad_current.py").write_text(
            synth("crypto_magic_zz_bad_current", meta_sha=cur), encoding="utf-8")
        (tmp / "crypto_magic_zz_bad_stale.py").write_text(
            synth("crypto_magic_zz_bad_stale", meta_sha=_STALE_SHA), encoding="utf-8")
        (tmp / "crypto_magic_zz_good.py").write_text(
            synth("crypto_magic_zz_good", bars_start="20230920", meta_sha=cur), encoding="utf-8")
        (tmp / "crypto_magic_zz_handwritten_bad.py").write_text(
            synth("crypto_magic_zz_handwritten_bad", meta_sha=None), encoding="utf-8")
        rows = {r["name"]: r for r in scan_dir(tmp, leg_shas)}

        ok("扫到全部 4 个样例（防 glob/命名漂移导致空扫）", len(rows) == 4, sorted(rows))
        bad = rows.get("crypto_magic_zz_bad_current.py", {})
        ok("『在役 + 有门槛 + 无 bars_start』⇒ **FAIL**（这是 r6/候选J 漏了就会红的那一条）",
           bad.get("verdict") == "FAIL", bad.get("detail"))
        stale = rows.get("crypto_magic_zz_bad_stale.py", {})
        ok("『留档（腿 sha 过期）+ 无 bars_start』⇒ SKIP 且点名该文件",
           stale.get("verdict") == "SKIP", stale.get("detail"))
        good = rows.get("crypto_magic_zz_good.py", {})
        ok("『在役 + 有 bars_start』⇒ PASS", good.get("verdict") == "PASS", good.get("detail"))
        hw = rows.get("crypto_magic_zz_handwritten_bad.py", {})
        ok("『手写（无生成元数据）+ 无 bars_start』⇒ FAIL（手写不享受留档豁免）",
           hw.get("verdict") == "FAIL", hw.get("detail"))
        n_fail = sum(1 for r in rows.values() if r["verdict"] == "FAIL")
        ok("FAIL 计数 == 2（= bad_current + handwritten_bad），不是\"扫了个寂寞\"",
           n_fail == 2, n_fail)

        # 2b. **真实在役文件的副本**：把它的 `bars_start` 那行删掉 ⇒ 必须 FAIL。
        #     为什么用副本：装备文件不在本单写权内（禁止改）；
        #     而"删掉就红"才是这条判据的真值表 —— 副本走的是**同一个** scan_dir。
        #     🔴 2026-11-17：**不再写死 r4b** —— 从生成元数据里挑在役组合；挑不到就判红（fail-closed），
        #     因为此时负例什么也没证明（旧写法在 r4b 腿 sha 过期后静默退化成 SKIP，2026-11-17 实测）。
        act = active_composites(leg_shas)
        ok("负例素材：真目录里挑得到「在役 + 含 bars_start」的生成组合（挑不到 ⇒ 负例失效 = 判红）",
           bool(act),
           "在役生成组合 0 个：先把某条组合重生成到与腿文件一致，否则「删 bars_start ⇒ FAIL」证明不了任何事")
        if act:
            src_f = act[0]
            print(f"  负例素材：{src_f.name}（在役生成组合 {len(act)} 个：{', '.join(p.name for p in act)}）")
            real_src = src_f.read_text(encoding="utf-8")
            stripped = re.sub(r'\n[ \t]*"bars_start":[ \t]*"[^"]*",', "", real_src, count=1)
            ok(f"夹具：从 {src_f.name} 副本里确实删掉了 CONFIG 的 bars_start 行",
               stripped != real_src
               and not re.search(r'\n[ \t]*"bars_start":[ \t]*"[^"]*",', stripped),
               "正则没命中 ⇒ 下面的红不自证")
            (tmp2 := tmp / "mut").mkdir(exist_ok=True)
            dst = tmp2 / f"crypto_magic_zz_{src_f.stem}_no_bars_start.py"
            dst.write_text(stripped, encoding="utf-8")
            mrows = {r["name"]: r for r in scan_dir(tmp2, leg_shas)}
            m = mrows.get(dst.name, {})
            ok(f"真实在役组合 {src_f.name} 的『删掉 bars_start』副本 ⇒ **FAIL**（r5 当时就是这个状态）",
               m.get("verdict") == "FAIL", m.get("detail"))

        # 2c. **Python 计算型**（无 SQL_TEMPLATE）：采集器不许去调 signals()，判据判「不适用」。
        #     改了这里就等于把两类策略混为一谈 —— 真那两类文件会重新变红。
        pyd = tmp / "pycalc"
        pyd.mkdir(exist_ok=True)
        (pyd / "crypto_magic_zz_pycalc.py").write_text(_PY_SYNTH, encoding="utf-8")
        prow = {r["name"]: r for r in scan_dir(pyd, leg_shas)}
        p = prow.get("crypto_magic_zz_pycalc.py", {})
        ok("Python 计算型（无 SQL_TEMPLATE）⇒ 采集器不调 signals()，判 PASS/不适用",
           p.get("verdict") == "PASS" and "无装载窗口内行号门槛" in str(p.get("detail")), p)
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)

    # ── 组 3：真目录全员扫描 ──
    print(f"== 3. 真目录扫描：{CRYPTO.name}\\{GLOB} ==")
    rows = scan_dir(CRYPTO, leg_shas)
    n_glob = len(list(CRYPTO.rglob(GLOB)))
    ok(f"扫描文件数 == rglob 数（家族目录递归）（{len(rows)} == {n_glob}）", len(rows) == n_glob,
       f"rows={len(rows)} glob={n_glob}")
    hits = [r for r in rows if r["gates"]]
    print(f"  {'文件':34s}{'门槛':28s}判读")
    for r in rows:
        g = ", ".join(f"{a}>={n}" for a, n in r["gates"]) or "—"
        print(f"  {r['name']:34s}{g:28s}{r['verdict']}  {r['detail']}")
    ok("命中「装载窗口内行号门槛」的组合数 > 0（>0 才说明判据真的在扫东西）",
       len(hits) > 0, len(hits))
    hit_names = {r["name"] for r in hits}
    for must in ("crypto_magic_r4b.py", "crypto_magic_r5.py"):
        ok(f"覆盖面：{must} 在命中集里（防正则失效/文件改名造成的假绿）",
           must in hit_names, sorted(hit_names))
    fails = [r for r in rows if r["verdict"] == "FAIL"]
    ok("真目录里没有『在役却缺 bars_start』的组合（FAIL 数 == 0）",
       not fails, [(r["name"], r["detail"]) for r in fails])
    skips = [r for r in rows if r["verdict"] == "SKIP"]
    ok("缺 bars_start 但判 SKIP 的，全部是『腿 sha 已过期』的历史留档（豁免不外溢）",
       all("历史留档" in r["detail"] for r in skips),
       [(r["name"], r["detail"]) for r in skips])
    for r in skips:
        skip(f"{r['name']} 缺 bars_start（不在本单写权内：只报不改）", r["detail"])

    # ── 组 4：结构判据不能替代语义判据（防止有人只留本文件就宣布"够了"）──
    print("== 4. 分工护栏：语义深证套件必须仍在且在册 ==")
    deep = ROOT / "apps" / "strategy" / "tests" / "test_sh_age_gate_window.py"
    reg = (ROOT / "apps" / "strategy" / "tests" / "run_all.py").read_text(encoding="utf-8")
    ok("test_sh_age_gate_window.py（子窗≡全窗的逐位深证）仍存在", deep.is_file(), deep)
    ok("且已在 run_all.py 的 SUITES 注册（否则门禁跑不到它）",
       "test_sh_age_gate_window.py" in reg, "SUITES 里找不到该文件名")

    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP={SKIP}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
