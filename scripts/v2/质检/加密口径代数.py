# -*- coding: utf-8 -*-
r"""加密口径代数 —— 「改口径 = 换代号 = 跨代不可比」的机器判据（加密域重构 PLAN §4 B0）。

## 为什么需要它（S3）

`报告\回测\crypto_*\<run>\metrics.json` 里躺着 **1,977 个标准 run**（2026-11-10 实测；口径 =
`crypto_*/*/metrics.json` 恰好两层），它们**口径各不相同**（平仓 fill / 强平成交价 / 资金费路径
在同一年里换过好几轮），却混在同一个目录里**可以被人直接横向排进一张表**。
2026-11-09 的建模核实轮（`工作区\加密域建模核实_20261109\`）把这条列为 S3：**没有任何判据**
知道"这两个 run 能不能比"。

本脚本把这件事变成能红的断言：**给每一代口径发一个代号（`g1` / `g2` …），把"某个 run 属于哪一代"
做成 `costs` 字段组合 → 世代的**全量映射**；任何未登记的字段组合 ⇒ 红**。
⇒ 于是"改了口径却还拿旧代号对外引用"与"跨代比较"都不再是文字纪律，而是门禁红。

## 判据（任一 FAIL ⇒ rc=1）

- **J1 台账可读**：`.agents\docs\加密口径代数登记.md` 里的 ```json 代码块必须能解析；
  它的 `sig_fields` 必须与本脚本 `SIG_FIELDS` **逐字相等**（世代判定字段表只有一处真相：
  代码里这份常量与台账里那份——任一侧单方面改动即红，而不是静默用旧的判）。
- **J2 分区无歧义**：同一世代内变体不得重复；**两个世代不得认领同一个变体**
  （否则同一个 run 有两个答案 ⇒ "它属于哪一代"这件事就不可判了）。
- **J3 全量归代**：每个 run 必须**恰好**命中一个已登记变体。
  命中 0 个 ⇒ 「未登记的世代组合」判红并点名（**新口径必须先登记再跑**：这正是本判据存在的意义）。
  缺 `costs.exit_fill` 这类关键字段 ⇒ 同样落到"未登记组合"，但错误文案单独标注「缺字段」
  （本仓实证：`liquidation_trigger` 是 2026-10-23 才加的字段，**老产物没有 ≠ 另一种口径**）。
- **J4 世代声明一致**：策略目录的 `NOTES.md` 里若写了 `口径世代：<代号>`，该目录下**所有** run
  的世代集合必须与**声明集合完全相等**；声明了就必须一致 —— 这是"跨期不可比"落到纸面后的核对。
  **多代目录**（同一策略目录里既有 g1 又有 g2）必须**逐一列出**：`口径世代：g1,g2`
  （分隔符 `,` / `，` / `、` / `/` 均可）—— 声明集合 ≠ 实际集合（多写、少写、写错都算）⇒ 判红。
  ⚠️ 这条 2026-11-18 由老板批准扩展（原实现只认单个代号 ⇒ 跨代目录**无法**如实声明，恒红；
  扩展后判据**更严**：过去"写一个就算数"，现在必须**写全**）。删声明行**不是**解法
  （未声明不判红 ⇒ 删行等于关掉该目录的核对）。
  ⚠️ **未声明不判红**（只计数并在判词里点出来）：补标归 §6.2 的 T1/T2 重认证批，
  本判据只管"声明了就必须自洽"；把它判红会变成天天红的噪音（实测 23 个 NOTES 目前 0 个声明）。
- **J5 权威字段核对（为 B1 预留）**：`metrics.crypto.generation` 存在时以它为准；
  与推导值不一致 ⇒ 判红（`generation` 由 B1 写入产物，届时本推导降级为交叉核对）。

## 自证（**恒跑，不靠旗标**）

本仓复发 4 次的病是「判据写了 `--self-test`，但没人带那个旗标跑」⇒ 判据可以长期烂掉而无人知。
所以下面 7 例**每次运行都真跑一遍**（纯内存夹具，不连库、不写盘）：

| # | 夹具 | 必须的结果 |
|:--|:--|:--|
| A | 一条 run 缺 `costs.exit_fill` | **红**（J3 缺字段分支） |
| B | 一条 run 的组合不在台账里 | **红**（J3 未知组合，点名 run） |
| C | 同一目录两条 run 分属两代，`NOTES.md` 只声明了一个 | **红**（J4，少写） |
| C2 | 同一目录两代混存，`NOTES.md` **两代都写了** | **绿**（J4 多代声明，正向控制） |
| C3 | `NOTES.md` 写了 `g1,gTEST`，目录里实际只有 g1 | **红**（J4，多写 = 声明与事实不一致） |
| D | 全部命中已登记变体（正向控制） | **绿**（防"恒红也算红"） |
| E | 台账里两代认领同一个变体 | **红**（J2 分区有歧义） |

任一条不自证 ⇒ 本域 rc=1（**判据自己不准 ⇒ 它给的绿也不可信**）。

## 用法

    %PY% scripts\v2\质检\加密口径代数.py            # 人读
    %PY% scripts\v2\质检\加密口径代数.py --json     # envelope schema=1

退出码：0 全过 / 1 有红 / 2 bad_args。
成本实测（2026-11-10 本机）：1,977 份 `metrics.json` / **613.4 MB** / `json.loads` 约 **10s**
⇒ 全量扫描（**不抽样**：抽样就抓不到"那 3 个老产物）。
"""
from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))       # scripts\v2
from _cli import emit_envelope, guard_argv                            # noqa: E402
# 🔴 路径单一来源（门禁「跨盘一致性」D1：**新文件不许写盘符字面量**）⇒ 用共享层 `路径.py`。
from 路径 import ROOT                                                 # noqa: E402

DOC = ROOT / ".agents" / "docs" / "加密口径代数登记.md"
RUNS_ROOT = ROOT / "报告" / "回测"
CMD = "加密口径代数"

_KNOWN_FLAGS = ("--json", "--help")

#: 世代判定字段（**只这一份真值**；台账 JSON 的 `sig_fields` 必须与它逐字相等，否则 J1 判红）。
#:
#: 口径：只取"**换默认值就会换世代**"的那几个字段。**刻意不取**：
#: · `costs.maker_rate` / `taker_rate` / `slippage` / `liq_fee_rate` —— 它们是**每 run 的显式取值**
#:   （`--maker-rate` 之类），不是引擎默认；把它们放进签名会把 1,977 个 run 碎成 39 个"伪世代"，
#:   而真正要防的是"默认口径换了却看不出来"。费率异常值由 `costs` 原样回显 + 报告层核对。
#: · `costs.unmodeled` —— 它是**能力清单**（随功能增加而变短），不是口径选择；放进签名同理会把
#:   同一个世代切碎。它的事实由 `costs` 原样回显承担。
SIG_FIELDS = (
    "crypto.costs.exit_fill",
    "crypto.liquidation_trigger.mode",
    "crypto.funding_mode",
    "crypto.liq_order.mode",
)

#: 「缺字段」的哨兵（与 JSON `null` 区分：`null` 是"显式写了空"，缺字段是"这个字段当时还不存在"）。
ABSENT = "<absent>"

#: 必须被登记为"关键字段"的字段：缺了就一定归不了代（`liquidation_trigger` 这类**可选**字段
#: 缺了要按世代变体登记，不许当"未知组合"糊过去，也不许当"没事"）。
REQUIRED_FIELDS = ("crypto.costs.exit_fill",)


def _get(d, dotted: str):
    """按点路径取值；缺字段返回 `ABSENT`（**不是 None** —— 两者语义不同，见模块头 J3）。"""
    cur = d
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return ABSENT
        cur = cur[part]
    return cur


def _sig_of(metrics: dict) -> dict:
    """run 的口径签名（未登记的字段值原样保留字符串，便于点名）。"""
    return {f: _get(metrics, f) for f in SIG_FIELDS}


def parse_ledger(text: str) -> dict:
    """从台账 md 里抽 ```json 块并解析 → `{schema, sig_fields, generations{...}}`。

    **fail-closed**：没有 json 块 / 解析失败 / 缺键 ⇒ 返回 `{"error": ...}`（由 J1 判红，不静默跳过）。
    """
    if "```json" not in text:
        return {"error": "台账里没有 ```json 机器可读块（判据没有可读的字组合表）"}
    body = text.split("```json", 1)[1].split("```", 1)[0]
    try:
        d = json.loads(body)
    except json.JSONDecodeError as e:
        return {"error": f"台账 json 块解析失败：{e}"}
    if not isinstance(d, dict):
        return {"error": "台账 json 块顶层必须是对象"}
    for k in ("schema", "sig_fields", "generations"):
        if k not in d:
            return {"error": f"台账 json 缺键 `{k}`"}
    if not isinstance(d.get("generations"), dict) or not d["generations"]:
        return {"error": "台账 `generations` 必须是非空对象"}
    return d


def validate_ledger(led: dict) -> list:
    """J1/J2：字段表一致 + 分区无歧义 → 错误清单。"""
    errs = []
    if "error" in led:
        return [led["error"]]
    if int(led.get("schema") or 0) != 1:
        errs.append(f"台账 schema={led.get('schema')!r}（本脚本只认 1）")
    if tuple(led.get("sig_fields") or ()) != SIG_FIELDS:
        errs.append("台账 `sig_fields` 与脚本 `SIG_FIELDS` 不一致（世代判定字段表必须一处真相）："
                    f"台账={list(led.get('sig_fields') or ())} 脚本={list(SIG_FIELDS)}")
        return errs                                    # 字段表都不一样，后面的比对没有意义
    owner: dict = {}
    for gen, spec in led["generations"].items():
        if not isinstance(spec, dict):
            errs.append(f"世代 {gen} 的定义不是对象")
            continue
        variants = spec.get("variants")
        if not isinstance(variants, list) or not variants:
            errs.append(f"世代 {gen} 没有登记任何变体（variants 必须非空列表）")
            continue
        for i, v in enumerate(variants):
            if not isinstance(v, dict):
                errs.append(f"世代 {gen} 的变体 #{i} 不是对象")
                continue
            extra = set(v) - set(SIG_FIELDS)
            if extra:
                errs.append(f"世代 {gen} 的变体 #{i} 含未声明字段 {sorted(extra)}（只许 SIG_FIELDS 里的）")
                continue
            key = tuple(v.get(f, ABSENT) for f in SIG_FIELDS)
            if key in owner and owner[key] != gen:
                errs.append(f"分区有歧义：变体 {dict(zip(SIG_FIELDS, key))} 同时被 "
                            f"`{owner[key]}` 与 `{gen}` 认领（同一 run 会得到两个世代）")
            owner.setdefault(key, gen)
    return errs


def build_owner_map(led: dict) -> dict:
    """`{变体元组: 世代}` —— 由 `validate_ledger` 通过后的台账派生。"""
    out: dict = {}
    for gen, spec in (led.get("generations") or {}).items():
        for v in spec.get("variants") or []:
            out[tuple(v.get(f, ABSENT) for f in SIG_FIELDS)] = gen
    return out


def _is_absent(v) -> bool:
    """`ABSENT` 哨兵 / `None` / 空串都算"这个字段不在产物里"（`null` 与缺键在本域同义）。"""
    return v is None or v == ABSENT or v == ""


def classify(sig: dict, owner: dict) -> tuple:
    """→ `(世代, 错误说明)`；错误非空 ⇒ 归不了代（J3）。

    ⚠️ **缺字段优先判**：键根本不存在时"未登记组合"的文案会误导（看着像"新口径"），
    实际是**产物不完整**（本仓实证：`liquidation_trigger` 2026-10-23 才加）。
    """
    missing = [f for f in REQUIRED_FIELDS if _is_absent(sig.get(f, ABSENT))]
    if missing:
        return "", f"缺关键字段 {missing}（该字段不是'另一种口径'，而是产物本身不完整）"
    key = tuple(sig.get(f, ABSENT) for f in SIG_FIELDS)
    gen = owner.get(key)
    if gen:
        return gen, ""
    return "", (f"未登记的世代组合 {dict(zip(SIG_FIELDS, key))} —— "
                f"新口径必须先登记进 `.agents\\docs\\加密口径代数登记.md` 的 json 块再跑")


_NOTE_GEN = None


def declared_generations(notes_text: str) -> list:
    """从 NOTES.md 文本里抽 `口径世代：gN[,gM…]`；没写返回 `[]`。

    返回**去重升序**列表（多代目录 = 逐个列出的结果）。判据（`judge`）拿它与该目录下
    run 的实际世代集合做**集合相等**比较 —— 少写一个、多写一个都算"声明与事实不一致"。

    ⚠️ 只认**行首/列表项**形态（`口径世代：g1` / `- 口径世代：g1,g2`），不接受散文中间提到的
    代号 —— 那会把"讨论 g2 计划"误读成"本目录声明 g2"。
    """
    global _NOTE_GEN
    import re

    if _NOTE_GEN is None:
        # 一个或多个代号，用 , ， 、 / 分隔（允许两侧空白）；整行只允许这一个声明。
        _NOTE_GEN = re.compile(
            r"^\s*(?:[-*]\s*)?口径世代\s*[:：]\s*"
            r"(g[0-9A-Za-z_]+(?:\s*[,，、/]\s*g[0-9A-Za-z_]+)*)\s*$", re.M)
    m = _NOTE_GEN.search(notes_text or "")
    if not m:
        return []
    out = []
    for part in re.split(r"\s*[,，、/]\s*", m.group(1)):
        if part and part not in out:
            out.append(part)
    return sorted(out)


def declared_generation(notes_text: str):
    """兼容旧接口：只声明了**一个**代号时返回它，否则（没写 / 写了多个）返回 None。"""
    gens = declared_generations(notes_text)
    return gens[0] if len(gens) == 1 else None


def judge(runs: list, led: dict, notes: dict) -> dict:
    """纯函数：`runs=[{id, sig, gen_field}]` · `notes={目录名: NOTES 文本}` → 判读。

    `runs[i]["gen_field"]` = 产物里的 `crypto.generation`（B1 之后才存在，今天恒 None）。
    """
    errs = list(validate_ledger(led))
    warns: list = []
    gens: Counter = Counter()
    variants: Counter = Counter()
    # 🔴 台账本身坏了（字段表不一致 / 分区有歧义）⇒ **不再逐个 run 报**（否则 1,977 条噪音把
    #    真原因淹掉）；但**不许**因此提前 return —— 仍然要把 by_dir/notes 数出来，供判词交代事实。
    ledger_broken = bool(errs)
    owner: dict = {} if ledger_broken else build_owner_map(led)
    declared_n = 0
    by_dir: dict = defaultdict(list)
    for r in runs:
        by_dir[r["dir"]].append(r)
        if ledger_broken:
            continue
        gen, why = classify(r["sig"], owner)
        if gen:
            gens[gen] += 1
            variants[tuple(r["sig"].get(f, ABSENT) for f in SIG_FIELDS)] += 1
        else:
            errs.append(f"{r['id']}: {why}")
            continue
        gfield = r.get("gen_field")
        if not _is_absent(gfield) and gfield != gen:
            errs.append(f"{r['id']}: 产物 `crypto.generation`={gfield!r} 与推导世代 {gen!r} 不一致"
                        f"（J5：B1 之后以产物为准，不一致就是写错了）")
    # J4：声明了就必须一致（**集合相等**：少写、多写都算不一致）
    for d, rs in sorted(by_dir.items()):
        decl = declared_generations(notes.get(d, ""))
        if not decl:
            continue
        declared_n += 1
        gs = {owner.get(tuple(r["sig"].get(f, ABSENT) for f in SIG_FIELDS)) for r in rs}
        gs.discard(None)
        if decl != sorted(gs):
            errs.append(f"{d}: NOTES.md 声明「口径世代：{','.join(decl)}」，但该目录下的 run 实际是 "
                        f"{sorted(gs) or ['<未归代>']}（{len(rs)} 个 run）—— 声明与事实不一致"
                        f"（多代目录必须把每个世代都列出来；少写/多写/写错都算）")
    # J4 的**事实行**（不判 WARN/FAIL）：全库都没声明时，J4 对真库是"空跑"—— 这件事必须
    # **每轮打印出来**（否则判据看着绿、其实一条都没核对过），但**不判红也不判 WARN**：
    # 补标是 §6.2 的 T1/T2 重认证批的活，判红就是"恒红噪音"（本仓的老教训：恒红会训练人忽略红灯）。
    info = ""
    if by_dir:
        info = (f"世代声明：{len(notes)} 个目录有 NOTES.md"
                f"（其中有标准 run 的 {len([d for d in by_dir if notes.get(d)])} 个）、"
                f"**{declared_n} 个**写了「口径世代：」"
                + ("⇒ J4 已对全部声明逐条核对" if declared_n
                   else "⇒ **J4 本轮对全库是空跑**（补标归 §6.2 的 T1/T2 重认证批；"
                        "本判据只管'声明了就必须自洽'）"))
    return {"errors": errs, "warns": warns, "generations": dict(gens),
            "variants": variants, "n_runs": len(runs), "n_dirs": len(by_dir),
            "declared_dirs": declared_n, "info": info}


# ─────────────────────────────────────────────────────────── 自证（恒跑 5 例）
_FIX_LEDGER = {
    "schema": 1,
    "sig_fields": list(SIG_FIELDS),
    "generations": {
        "g1": {"variants": [
            {"crypto.costs.exit_fill": "maker", "crypto.liquidation_trigger.mode": "extreme",
             "crypto.funding_mode": "real", "crypto.liq_order.mode": "fill_first"},
        ]},
        "gTEST": {"variants": [
            {"crypto.costs.exit_fill": "taker", "crypto.liquidation_trigger.mode": "liqprice",
             "crypto.funding_mode": "real", "crypto.liq_order.mode": "fill_first"},
        ]},
    },
}


def _run(sig: dict, dirname: str = "t", rid: str = "t/run1", gen_field=None) -> dict:
    return {"id": rid, "dir": dirname, "sig": sig, "gen_field": gen_field}


def _sig(exit_fill="maker", liq="extreme", funding="real", liqorder="fill_first") -> dict:
    return {"crypto.costs.exit_fill": exit_fill,
            "crypto.liquidation_trigger.mode": liq,
            "crypto.funding_mode": funding,
            "crypto.liq_order.mode": liqorder}


def self_test() -> list:
    """恒跑自证 → `[(标签, OK?, 读数)]`（纯内存，不写盘）。"""
    out = []

    def rec(label: str, ok: bool, detail: str) -> None:
        out.append((label, bool(ok), detail))

    # A 缺 costs.exit_fill ⇒ 必红
    sig_a = _sig()
    del sig_a["crypto.costs.exit_fill"]
    r = judge([_run(sig_a)], _FIX_LEDGER, {})
    rec("A 缺 `costs.exit_fill` ⇒ 判红（缺字段，不当'另一种口径'）",
        bool(r["errors"]) and "缺关键字段" in r["errors"][0], (r["errors"] or ["<没红>"])[0][:120])

    # B 未登记组合 ⇒ 必红并点名 run
    r = judge([_run(_sig(exit_fill="maker_no_slip"))], _FIX_LEDGER, {})
    rec("B 未登记的世代组合 ⇒ 判红并点名 run",
        bool(r["errors"]) and "未登记的世代组合" in r["errors"][0] and "t/run1" in r["errors"][0],
        (r["errors"] or ["<没红>"])[0][:120])

    # C 两代混在一个目录、NOTES 只声明一个 ⇒ 必红（少写）
    r = judge([_run(_sig(), dirname="d", rid="d/a"),
               _run(_sig(exit_fill="taker", liq="liqprice"), dirname="d", rid="d/b")],
              _FIX_LEDGER, {"d": "口径世代：g1\n"})
    rec("C 目录内两代混存而 NOTES 只声明一个 ⇒ 判红（J4 少写）",
        any("声明与事实不一致" in e for e in r["errors"]),
        (( [e for e in r["errors"] if "声明" in e] or ["<没红>"])[0])[:120])

    # C2 两代混在一个目录、NOTES **都写了** ⇒ 必绿（2026-11-18 扩的多代声明语法）
    r = judge([_run(_sig(), dirname="d", rid="d/a"),
               _run(_sig(exit_fill="taker", liq="liqprice"), dirname="d", rid="d/b")],
              _FIX_LEDGER, {"d": "- 口径世代：g1,gTEST\n"})
    rec("C2 两代混存且 NOTES 两代都声明 ⇒ 判绿（J4 多代声明）",
        not r["errors"], f"errors={r['errors'][:2]}")

    # C3 声明了两代、目录里只有一代 ⇒ 必红（多写 = 声明与事实不一致；防"多写就放行"）
    r = judge([_run(_sig(), dirname="d", rid="d/a")],
              _FIX_LEDGER, {"d": "口径世代：g1,gTEST\n"})
    rec("C3 声明 g1,gTEST 但目录里只有 g1 ⇒ 判红（J4 多写）",
        any("声明与事实不一致" in e for e in r["errors"]),
        (( [e for e in r["errors"] if "声明" in e] or ["<没红>"])[0])[:120])

    # D 正向控制：全命中 ⇒ 必绿（防"恒红也算红"）
    r = judge([_run(_sig(), rid="d/a"), _run(_sig(exit_fill="taker", liq="liqprice"), rid="d/b")],
              _FIX_LEDGER, {})
    rec("D 正向控制：全部命中已登记变体 ⇒ 判绿（2 个 run 分别落 g1/gTEST）",
        not r["errors"] and r["generations"] == {"g1": 1, "gTEST": 1},
        f"errors={r['errors'][:2]} gens={r['generations']}")

    # E 分区有歧义（两代认领同一变体）⇒ 必红
    bad = json.loads(json.dumps(_FIX_LEDGER))
    bad["generations"]["gTEST"]["variants"].append(dict(_FIX_LEDGER["generations"]["g1"]["variants"][0]))
    r = judge([_run(_sig())], bad, {})
    rec("E 两代认领同一变体 ⇒ 判红（分区必须无歧义）",
        any("分区有歧义" in e for e in r["errors"]), (r["errors"] or ["<没红>"])[0][:120])
    return out


# ─────────────────────────────────────────────────────────── 主流程
def load_runs(root: Path) -> tuple:
    """扫 `crypto_*/*/metrics.json`（**恰好两层**）→ `(runs, bad)`。

    ⚠️ **不递归**：`crypto_*/_sweep/<ts>/runs/<variant>/metrics.json`（15 份老产物、缺 `costs`）
    与 `_stress` / `_runs` 这类非 run 目录**都不计入**（PLAN §2 第 5 条的分母口径）。
    """
    runs, bad = [], []
    if not root.is_dir():
        return runs, [(str(root), "目录不存在")]
    for d in sorted(p for p in root.glob("crypto_*/") if p.is_dir()):
        for mf in sorted(d.glob("*/metrics.json")):
            rel = str(mf.relative_to(root)).replace("\\", "/")
            try:
                m = json.loads(mf.read_text(encoding="utf-8"))
            except Exception as e:                          # noqa: BLE001
                bad.append((rel, f"metrics.json 解析失败：{type(e).__name__}: {e}"))
                continue
            if not isinstance(m, dict):
                bad.append((rel, "metrics.json 顶层不是对象"))
                continue
            runs.append({"id": rel, "dir": d.name, "sig": _sig_of(m),
                         "gen_field": _get(m, "crypto.generation")})
    return runs, bad


def _top_dirs(root: Path) -> int:
    """`crypto_*` 顶层目录数（分母口径的交代用：含只有 `_sweep`/`_runs` 产物的那几个）。"""
    if not root.is_dir():
        return 0
    return len([p for p in root.glob("crypto_*/") if p.is_dir()])


def load_notes(root: Path) -> dict:
    """`{策略目录名: NOTES.md 文本}`（只读存在的那些）。"""
    out = {}
    if not root.is_dir():
        return out
    for d in sorted(p for p in root.glob("crypto_*/") if p.is_dir()):
        p = d / "NOTES.md"
        if p.is_file():
            try:
                out[d.name] = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                out[d.name] = ""
    return out


def main(argv: list) -> int:
    as_json = "--json" in argv
    if DOC.is_file():
        led = parse_ledger(DOC.read_text(encoding="utf-8", errors="replace"))
    else:
        led = {"error": f"台账不存在：{DOC}"}

    runs, bad = load_runs(RUNS_ROOT)
    notes = load_notes(RUNS_ROOT)
    res = judge(runs, led, notes)
    errors = list(res["errors"]) + [f"{rid}: {why}" for rid, why in bad]

    st = self_test()
    st_bad = [x for x in st if not x[1]]

    print(f"{CMD}（口径世代判据 · PLAN §4 B0）")
    print(f"  台账：{DOC.relative_to(ROOT).as_posix()}"
          + (f"（世代 {len(led.get('generations') or {})} 个："
             f"{', '.join((led.get('generations') or {}))}）" if "error" not in led else ""))
    if "error" in led:
        print(f"  ✗ 台账：{led['error']}")
    print(f"  扫描：报告\\回测\\crypto_*\\<run>\\metrics.json（恰好两层）⇒ "
          f"{res['n_runs']} 个 run / {res['n_dirs']} 个有标准 run 的策略目录"
          f"（`crypto_*` 顶层共 {_top_dirs(RUNS_ROOT)} 个目录，余下的只有 `_sweep`/`_runs` 产物，不计入）")
    if res["generations"]:
        print("  ✓ 归代：" + " / ".join(f"{g}={n}" for g, n in sorted(res["generations"].items())))
        top = res["variants"].most_common(12)
        print(f"  变体分布（{len(res['variants'])} 种）：")
        for sig, n in top:
            print(f"    n={n:<5d} " + " | ".join(
                f"{f.split('.')[-1]}={v}" for f, v in zip(SIG_FIELDS, sig)))
        if len(res["variants"]) > len(top):
            print(f"    … 其余 {len(res['variants']) - len(top)} 种见 --json")
    for w in res["warns"]:
        print(f"  ⚠ {w}")
    if res.get("info"):
        print(f"  ℹ {res['info']}")
    print(f"  自证（恒跑 {len(st)} 例）："
          + ("全部自证 ✓" if not st_bad else f"**{len(st_bad)} 例不自证** ⇒ 判据本身不可信"))
    for label, ok, detail in st:
        if not ok:
            print(f"    ✗ {label} :: {detail}")
    if errors:
        print(f"  ✗ 失败 {len(errors)} 条（列前 8）：")
        for e in errors[:8]:
            print(f"    ✗ {e}")
        if len(errors) > 8:
            print(f"    … 其余 {len(errors) - 8} 条见 --json")
    n_fail = len(errors) + len(st_bad)
    print(f"结论 {'PASS' if not n_fail else 'FAIL'}"
          f"（FAIL {n_fail} / WARN {len(res['warns'])} / SKIP 0）")

    if as_json:
        emit_envelope(CMD, ok=not n_fail, data={
            "n_runs": res["n_runs"], "n_dirs": res["n_dirs"],
            "generations": {g: n for g, n in sorted(res["generations"].items())},
            "n_variants": len(res["variants"]),
            "declared_dirs": res["declared_dirs"],
            "errors": errors, "warns": res["warns"],
            "selftest": [{"case": a, "ok": b, "detail": c} for a, b, c in st],
        })
    return 1 if n_fail else 0


if __name__ == "__main__":
    guard_argv(_KNOWN_FLAGS, __doc__, command=CMD, allow_positional=False)
    sys.exit(main(sys.argv[1:]))
