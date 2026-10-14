#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""发现回归 —— 机械核验「历史审查发现」的现状：仍在 / 已改 / 符号消失 / 文件消失。

存在理由（2026-10-14，两路取证）：
  · 深度审查每轮都是「全量重审」：16 域 × 90 分钟 × 124 代理（预算写 ≤60）；
  · 「上轮修复验收」靠**提示词里手抄已知项清单**，没有指纹 ⇒ 修好没修好只能靠人再读一遍；
  · 同一根因反复被重新发现：北交所 343 只跨 4 轮、vol=0 占位 bar 跨 3 轮、加密反手腿跨 3 轮；
  · 报告里的 `_lane_*.json` 是**单轮**产物，轮次之间不继承。
  ⇒ 把发现写成**带机制指纹的台账**，让"回归/仍在/已修"变成一条命令，lane 只在
     「已改/待判」的那几条上花代理。

指纹性质（2026-10-14 实测）：取符号所在代码块 → 去注释/去空行/压空白 → sha256 前 16 位。
  实测：整段挪位 / 改缩进 / 插注释 ⇒ **指纹不变**；改一个常量 ⇒ **指纹变**。
  ⇒ 它判的是「这段机制还在不在」，不是「文件动没动」。

状态语义（**保守**：`--update` 绝不自动写 fixed）：
  · `open`      尚未核实
  · `still`     符号在 + 指纹同 ⇒ 机制原样还在（findings 仍成立）
  · `changed`   符号在 + 指纹变 ⇒ **需人判一次**：修好了 / 改坏了 / 纯重构（三者都长这样）
  · `stale`     符号或文件找不到 ⇒ **同样需人判**（可能真删了，也可能符号名写错）
  · `fixed`     已核实修好（并留回归用例；**只有人能写**）

用法：
  %PY% scripts\v2\质检\发现回归.py --check                 # 全部核一遍（默认动作）
  %PY% scripts\v2\质检\发现回归.py --check --only open      # 只看还没确认的
  %PY% scripts\v2\质检\发现回归.py --check --json
  %PY% scripts\v2\质检\发现回归.py --set ID --state fixed --note "回归用例 xxx（修前 FAILED）"
退出码：0 无「仍在」/ 1 有仍在或待判 / 2 bad_args。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

# stdout/stderr 强制 UTF-8（2026-10-12 起全仓质检脚本同款；与 _common.py 的教训一致）：
# Windows 管道/重定向下默认 locale(cp936) ⇒ 打印 ✓/✗ 会在判据之前 UnicodeEncodeError 崩掉，
# 而 rc=1 会被读成"判据判红"= 假红（2026-10-14 深度审查 DELTA-SCRIPTS-01 / TEST-EFFICACY-01）。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass


ROOT = Path(r"E:\A-data")
LEDGER = ROOT / ".agents" / "state" / "发现台账.jsonl"
STATES = ("open", "still", "changed", "stale", "fixed")
#: 机械核验的结论（与人工维护的 `state` 分开）；`reverify` = 机制仍在但修复在别处，只提示按期复核
NOW_STATES = ("still", "changed", "stale", "reverify")


# ------------------------------------------------------------------ 指纹
def _norm_block(lines: list[str]) -> str:
    keep = []
    for ln in lines:
        s = re.sub(r"\s+", " ", ln).strip()
        if not s or s.startswith(("#", "//", "/*", "*", "--")):
            continue
        keep.append(s)
    return "\n".join(keep)


def block_fingerprint(path: Path, symbol: str, window: int = 400) -> tuple[str | None, str | None]:
    """返回 (指纹, 说明)。symbol 支持 'def foo' / 'fn foo' / 'class Foo' / 纯名字。
    从命中行起，取到下一个同级/更外层定义（或 +window 行）为止。"""
    if not path.is_file():
        return None, "文件不存在"
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    key = symbol.strip()
    # 抽出「名字」：支持 'fn parse(ctx)' / 'fn parse(' / 'LIVE_COND = {' / 纯名字 四种写法
    m_name = re.search(r"(?:fn|def|struct|enum|impl|class|const|static|let|async\s+fn|pub\s+fn)\s+([A-Za-z_][A-Za-z0-9_]*)", key)
    if not m_name:
        m_name = re.match(r"([A-Za-z_\u4e00-\u9fff][A-Za-z0-9_\u4e00-\u9fff]*)", key)
    if not m_name:
        return None, f"符号名无法解析（写法：{key!r}）"
    name = m_name.group(1)
    rx = re.compile(rf"\b{re.escape(name)}\b")
    start = None
    for i, ln in enumerate(lines):
        if rx.search(ln):
            start = i
            break
    if start is None:
        return None, f"符号 {name!r} 找不到（可能改名/删除，也可能符号名写错）"
    indent = len(lines[start]) - len(lines[start].lstrip())
    end = min(len(lines), start + window)
    for j in range(start + 1, min(len(lines), start + window)):
        s = lines[j]
        if not s.strip():
            continue
        ind = len(s) - len(s.lstrip())
        if ind <= indent and re.match(r"^\s*(def|fn|pub fn|async fn|class|struct|enum|impl)\b", s):
            end = j
            break
    return hashlib.sha256(_norm_block(lines[start:end]).encode()).hexdigest()[:16], \
        f"{path.name}:{start + 1}-{end}"


# ------------------------------------------------------------------ 位置解析
#: location 可能带补充说明（如 `apps\strategy\sources.py:865（对照 apps\...）`）——
#: **不要用末尾锚定** `$`：那会让整串被当文件路径 → "文件不存在" → 静默跳过（2026-10-14 实锤：
#: 16 条新发现里 13 条因此补不上基线指纹，而 --baseline 只打印"补 0 条"不报错）。
LOC_RX = re.compile(r"^(.*?):(\d+)")


def split_location(loc: str) -> tuple[str, int | None]:
    """`路径:行号（补充说明…）` → (路径, 行号)。路径统一成反斜杠。"""
    m = LOC_RX.match(loc or "")
    if not m:
        return (loc or "").replace("/", "\\"), None
    return m.group(1).replace("/", "\\"), int(m.group(2))


# ------------------------------------------------------------------ 台账 IO
def load_ledger() -> list[dict]:
    if not LEDGER.exists():
        return []
    rows = []
    # ⚠️ utf-8-sig：带 BOM 的台账若按 utf-8 读，首行 JSON 解析失败会被"跳过坏行"静默吃掉
    # ⇒ 整个台账被当空台账、rc=0 静默行事（2026-10-14 深度审查 TEST-EFFICACY-02 实锤）
    for i, ln in enumerate(LEDGER.read_text(encoding="utf-8-sig").splitlines(), 1):
        ln = ln.strip()
        if not ln or ln.startswith("//"):
            continue
        try:
            d = json.loads(ln)
        except json.JSONDecodeError as e:
            print(f"  ⚠️ 台账第 {i} 行不是合法 JSON（跳过）：{e}")
            continue
        rows.append(d)
    return rows


def save_ledger(rows: list[dict]) -> None:
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    with open(LEDGER, "w", encoding="utf-8", newline="\n") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


# ------------------------------------------------------------------ 核验
def check(rows: list[dict], only: str | None):
    out = []
    for r in rows:
        if only and r.get("state") != only:
            continue
        rec = dict(r)
        rel, _ln = split_location(r.get("location") or "")
        p = ROOT / rel if rel else None
        sym = r.get("symbol") or ""
        if p is None or not sym:
            rec["now"] = r.get("state", "open")
            rec["why"] = "台账缺 location/symbol —— 无法机械核验（补上后重跑）"
            out.append(rec)
            continue
        fp_now, why = block_fingerprint(p, sym)
        rec["now_fingerprint"] = fp_now
        rec["where"] = why
        old = r.get("fingerprint")
        if fp_now is None:
            rec["now"] = "stale"
        elif old and fp_now == old:
            rec["now"] = "still"
        elif not old:
            rec["now"] = "changed"
            rec["why"] = "台账无基线指纹（首次登记）—— 本次实测值即基线"
        else:
            rec["now"] = "changed"
        # 人已签字 fixed 的，机械结论只作旁注，不改状态
        if r.get("state") == "fixed" and rec["now"] == "still":
            if r.get("fix_mechanism"):
                rec["why"] = (f"机制仍在，但修复在**别处**：{r['fix_mechanism']} —— "
                              "本条只作『机制仍在，需按期复核』，不算回归")
                rec["now"] = "reverify"
            else:
                rec["why"] = "台账已签字 fixed，但机械核验仍是原机制 ⇒ **疑似假修/回归，请复核**"
        out.append(rec)
    return out


def report(res: list[dict], as_json: bool) -> int:
    if as_json:
        print(json.dumps({"schema": 1, "n": len(res),
                          "by_state": {s: sum(1 for r in res if r["now"] == s) for s in STATES},
                          "rows": res}, ensure_ascii=False, indent=2))
    else:
        print(f"发现回归核验（台账 {LEDGER}）")
        if not res:
            print("  （台账为空 —— 首轮审查后用 `--import` 或手工登记）")
            return 0
        icon = {"still": "✗", "changed": "▲", "stale": "?", "reverify": "◐", "fixed": "✓", "open": "·"}
        for r in res:
            print(f"  {icon.get(r['now'], '·')} {r['id']} [{r.get('severity','?'):>8}] {r.get('title','')[:56]}")
            print(f"        位置 {r.get('location','?')}  符号 {r.get('symbol','?')}")
            print(f"        台账状态 {r.get('state','open')} → 机械核验 **{r['now']}**   ({r.get('why','')})")
        n_still = sum(1 for r in res if r["now"] == "still")
        n_chg = sum(1 for r in res if r["now"] in ("changed", "stale"))
        n_rev = sum(1 for r in res if r["now"] == "reverify")
        n_fix = sum(1 for r in res if r["now"] == "fixed")
        print(f"\n  合计：仍在 {n_still} / 需人判 {n_chg} / 机制仍在(修在别处) {n_rev} / 已修(签字) {n_fix}")
        print("  判读：`still` = 机制原样还在（findings 仍成立，不必重开 lane）；"
              "`changed`/`stale` = **只有这几条值得花代理**；"
              "`reverify` = 修复在别的层（该符号本就不该变），按期复核即可；`fixed` 由人签字，工具永不自动写。")
    hard = sum(1 for r in res if r["now"] in ("still", "changed", "stale"))
    return 1 if hard else 0


def cmd_set(rows: list[dict], fid: str, state: str, note: str | None, fp: str | None) -> int:
    if state not in STATES:
        raise SystemExit(f"[bad_args] --state 取值：{'/'.join(STATES)}")
    hit = [r for r in rows if r.get("id") == fid]
    if not hit:
        raise SystemExit(f"[bad_args] 台账无此 id：{fid}")
    r = hit[0]
    # 状态机：fixed 必须带证据（回归用例名）—— 防"为了让台账好看而签字"
    if state == "fixed" and not (note and ("用例" in note or "回归" in note or "tests/" in note)):
        raise SystemExit("[bad_args] 置 fixed 必须带 --note，且写明回归用例（含『用例』或『回归』字样）")
    r["state"] = state
    if note:
        r.setdefault("notes", []).append({"date": __import__("datetime").date.today().isoformat(), "text": note})
    if fp:
        r["fingerprint"] = fp
    save_ledger(rows)
    print(f"✓ {fid} → {state}" + (f"（{note}）" if note else ""))
    return 0


def cmd_baseline(rows: list[dict]) -> int:
    """给缺 fingerprint 的记录补基线指纹（**只补空，不覆盖已签字的值**）。"""
    n = 0
    miss = []
    for r in rows:
        if r.get("fingerprint"):
            continue
        rel, _ln = split_location(r.get("location") or "")
        if not rel or not r.get("symbol"):
            miss.append(f"{r.get('id')}: 缺 location/symbol")
            continue
        fp, why = block_fingerprint(ROOT / rel, r["symbol"])
        if fp:
            r["fingerprint"] = fp
            r["fingerprint_at"] = __import__("datetime").date.today().isoformat()
            n += 1
            print(f"  + {r['id']} {fp}  ({why})")
        else:
            miss.append(f"{r.get('id')}: {why}（锚：{rel} / {r['symbol']}）")
    save_ledger(rows)
    print(f"补基线指纹 {n} 条")
    if miss:
        # ⚠️ 静默跳过 = 台账永远补不上基线而没人知道 ⇒ 必须点名（2026-10-14 实锤）
        print(f"⚠️ {len(miss)} 条**没能补上**（要修锚或改 location）：")
        for x in miss:
            print("   -", x)
    return 1 if miss else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="发现回归机械核验（只读，除 --set/--baseline）")
    ap.add_argument("--check", action="store_true", help="核验全部（默认）")
    ap.add_argument("--only", choices=STATES + ("all",), help="只看某状态")
    ap.add_argument("--set", metavar="ID", help="改某条状态（需 --state）")
    ap.add_argument("--state", choices=STATES)
    ap.add_argument("--note", help="说明（置 fixed 时必须写明回归用例）")
    ap.add_argument("--fingerprint", help="手工覆写基线指纹")
    ap.add_argument("--baseline", action="store_true", help="给缺基线的记录补指纹（只补空）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--ledger", help="台账路径")
    a = ap.parse_args(argv)

    global LEDGER
    if a.ledger:
        LEDGER = Path(a.ledger)
    rows = load_ledger()
    if a.set:
        if not a.state:
            ap.error("--set 需要 --state")
        return cmd_set(rows, a.set, a.state, a.note, a.fingerprint)
    if a.baseline:
        return cmd_baseline(rows)
    only = None if (a.only in (None, "all")) else a.only
    return report(check(rows, only), a.json)


if __name__ == "__main__":
    sys.exit(main())
