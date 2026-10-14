#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""事实台账驱动器 —— 把「文档里反复出现的结构计数/口径值」变成可机械核验的单一正本。

存在理由（2026-10-14）：
  同一事实散在几十处散文里时，改一处必漏——实测「在役 N 个 lake」全仓 4 种写法、
  「门禁域数」历史上有 6 种说法、doc-sync 自己的「过期类型清单 16 类」曾 13→14→15→16。
  更早的实锤：2026-10-11 报告记「在役 lake 数停在 6，共 26 处，无一处报警」。
  ⇒ 治本不是"改得更仔细"，而是**取消散文作为正本**：值只由权威源给，文档只负责与它同值。

用法：
  %PY% scripts\v2\质检\事实台账.py --list                 # 人读清单（值/来源/实测日/声明方）
  %PY% scripts\v2\质检\事实台账.py --value 在役lake数     # 只取值（给脚本用）
  %PY% scripts\v2\质检\事实台账.py --check                # 重测权威源，台账是否需刷新
  %PY% scripts\v2\质检\事实台账.py --drift                # 扫文档，找与台账不同值的「文案漂移」
  %PY% scripts\v2\质检\事实台账.py --drift --json
退出码：0 干净 / 1 漂移或需刷新 / 2 bad_args。

⚠️ 边界（别指望它全自动）：
  · `--check` 直接执行台账里登记的权威命令（只读命令）—— 命令变了要同步改台账的 `authority`；
  · `--drift` 是**启发式**：靠声明模式的上下文找数，可能漏报（无匹配时明确提示"模式可能已过期"），
    也可能在**合法旧值**（历史说明/禁用说明）处误报 → 用 `note`/`history` 说明，人工判一次即可。
  · 值自然增长的事实（体量/水位/快照份数）标 `"decay": "grows"` ⇒ 不判漂移，只提示。
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(r"E:\A-data")
LEDGER = ROOT / ".agents" / "state" / "事实台账.json"
PY = str(ROOT / ".venv" / "Scripts" / "python.exe")

# 扫描面：三处根各扫一次（ripgrep 默认跳隐藏目录 ⇒ 工具扫描会「假归零」，见 doc-sync 技能铁律 7）
SCAN_ROOTS = [".agents", ".dsh", "."]
# 排除面：过程目录 / 仓库内部 / 产物 / 技能自身的模式清单（命中属预期）
EXCLUDE_PARTS = ("\\工作区\\", "/工作区/", "\\.git\\", "/.git/", "\\报告\\", "/报告/",
                 "\\_state\\", "/_state/", "\\node_modules\\", "/node_modules/",
                 "\\.agents\\skills\\doc-sync\\", "/.agents/skills/doc-sync/",
                 "\\_tmp\\", "/_tmp/")
CJK_DIGITS = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7,
              "八": 8, "九": 9, "十": 10}


# --------------------------------------------------------------------------- 台账 IO
def load(path: Path = LEDGER) -> dict:
    if not path.exists():
        raise SystemExit(f"[bad_args] 台账不存在：{path}")
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    if int(d.get("_schema", 0)) != 1:
        raise SystemExit(f"[bad_args] 台账 _schema 应为 1，实为 {d.get('_schema')!r}")
    if not isinstance(d.get("facts"), dict) or not d["facts"]:
        raise SystemExit("[bad_args] 台账缺 facts 段或为空")
    return d


def fact_value(d: dict, key: str):
    if key not in d["facts"]:
        raise SystemExit(f"[bad_args] 台账无此事实：{key}（--list 看全部键）")
    return d["facts"][key]


# --------------------------------------------------------------------------- 值的解析
def _num_token(txt: str):
    """从一小段文本里取一个整数：优先阿拉伯数字，其次中文数字。"""
    m = re.search(r"-?\d[\d,]*", txt)
    if m:
        return int(m.group(0).replace(",", ""))
    for ch in txt:
        if ch in CJK_DIGITS:
            return CJK_DIGITS[ch]
    return None


def parse_value(text: str, mode: str = "exact"):
    """按 mode 解析文档里写的值。返回 int / str / None。"""
    if mode == "exact":
        return _num_token(text)
    if mode == "count_rows":
        # 「共 N 行 / N 条 / N 个」这类
        return _num_token(text)
    return None


# --------------------------------------------------------------------------- 扫文档找漂移
def iter_docs():
    for rel_root in SCAN_ROOTS:
        base = (ROOT / rel_root) if rel_root != "." else ROOT
        if not base.exists():
            continue
        for p in base.rglob("*.md"):
            s = str(p)
            if any(x in s or x.replace("\\", "/") in s for x in EXCLUDE_PARTS):
                continue
            yield p


def scan_fact(key: str, spec: dict, docs=None):
    """返回 (rows, n_pattern_hit)：rows = [{'file','line','text','parsed','ok'}]"""
    want = spec.get("value")
    claims = spec.get("claims") or []
    rows, n_hit = [], 0
    if want is None:
        return rows, n_hit
    for c in claims:
        cfile = (ROOT / c["file"]).resolve() if c.get("file") else None
        pat = re.compile(c["pattern"])
        mode = c.get("mode", "exact")
        files = [cfile] if (cfile and cfile.exists()) else [p for p in (docs or iter_docs())]
        for p in files:
            if not p or not p.is_file():
                continue
            try:
                lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for i, ln in enumerate(lines, 1):
                for m in pat.finditer(ln):
                    n_hit += 1
                    # 上下文：匹配处前后各 40 字符（数字常写在匹配串前面或紧跟后面）
                    a, b = max(0, m.start() - 40), min(len(ln), m.end() + 40)
                    ctx = ln[a:b]
                    got = parse_value(m.group(0), mode)
                    if got is None:
                        got = _num_token(m.group(0)) or _num_token(ctx)
                    try:
                        rel = str(p.relative_to(ROOT))
                    except ValueError:
                        rel = str(p)
                    rows.append({"file": rel, "line": i, "text": ctx.strip(),
                                 "parsed": got, "ok": (got == want)})
    return rows, n_hit


# --------------------------------------------------------------------------- 重测权威源
def run_authority(spec: dict):
    """执行台账登记的权威命令（只读）。返回 (ok, out) —— 只回显，不自动解析成值。"""
    cmd = spec.get("authority") or ""
    m = re.search(r"(scripts\\md_tools\\target\\release\\[\w.]+\.exe[^\n#]*)", cmd)
    if "%PY%" in cmd or cmd.startswith("python"):
        c = cmd.split("#")[0].strip().replace("%PY%", f'"{PY}"')
    elif m:
        exe = m.group(1).replace("scripts\\md_tools\\target\\release\\",
                                 str(ROOT / "scripts" / "md_tools" / "target" / "release") + "\\")
        c = exe.split("#")[0].strip()
    else:
        return None, "（该事实的权威源需人工实测，见台账 authority 字段）"
    try:
        r = subprocess.run(c, shell=True, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", cwd=str(ROOT), timeout=300)
        return r.returncode, ((r.stdout or "") + (r.stderr or "")).strip()
    except Exception as e:  # noqa: BLE001
        return None, f"（命令执行失败：{type(e).__name__} {e}）"


# --------------------------------------------------------------------------- 子命令
def cmd_list(d: dict) -> int:
    print(f"事实台账  {LEDGER}")
    print(f"  共 {len(d['facts'])} 条事实\n")
    for k, s in d["facts"].items():
        v = s.get("value")
        v = "（动态：以命令输出为准）" if v is None else f"{v} {s.get('unit','')}".strip()
        print(f"● {k}  =  {v}")
        print(f"    权威源   : {(s.get('authority') or '').split('#')[0].strip()[:110]}")
        print(f"    实测日   : {s.get('measured','?')}" + ("   [自然增长，不判漂移]" if s.get("decay") == "grows" else ""))
        cl = [c.get("file", "<全仓扫描>") for c in (s.get("claims") or [])]
        print(f"    声明方   : {', '.join(cl) if cl else '（未登记 → --drift 只能全仓启发式）'}")
        if s.get("history"):
            print(f"    历史     : {s['history'][:150]}")
        print()
    return 0


def cmd_value(d: dict, key: str) -> int:
    s = fact_value(d, key)
    if s.get("value") is None:
        rc, out = run_authority(s)
        print(out)
        return 0 if rc in (0, None) else 1
    print(s["value"])
    return 0


def cmd_check(d: dict) -> int:
    """重测权威源，并与台账比。只读。"""
    bad = 0
    for k, s in d["facts"].items():
        rc, out = run_authority(s)
        if rc is None:
            print(f"[SKIP] {k}: {out}")
            continue
        first = (out.splitlines() or [""])[0][:120]
        print(f"[{'OK  ' if rc == 0 else 'ERR '}] {k}: rc={rc} | {first}")
        if rc != 0:
            bad += 1
    print("\n提示：--check 只回报权威命令是否仍可跑；值是否需刷新请人工比对输出（或看 --drift）。")
    return 1 if bad else 0


def cmd_drift(d: dict, only=None, as_json=False) -> int:
    keys = [only] if only else list(d["facts"])
    report, drift_n, hit_n = {}, 0, 0
    for k in keys:
        s = fact_value(d, k)
        rows, n_hit = scan_fact(k, s)
        hit_n += n_hit
        bad = [r for r in rows if not r["ok"]]
        # 自然增长类：不判漂移，只提示命中数
        if s.get("decay") == "grows":
            report[k] = {"value": s.get("value"), "hits": n_hit, "drift": [],
                         "note": "自然增长类，不判漂移"}
            continue
        drift_n += len(bad)
        report[k] = {"value": s.get("value"), "hits": n_hit, "drift": bad,
                     "no_pattern_hit": n_hit == 0}
    if as_json:
        print(json.dumps({"schema": 1, "ledger": str(LEDGER), "n_drift": drift_n,
                          "n_pattern_hit": hit_n, "facts": report}, ensure_ascii=False, indent=2))
        return 1 if drift_n else 0

    print(f"文案漂移扫描（台账 {LEDGER}）")
    for k, r in report.items():
        if r.get("note"):
            print(f"  ○ {k} = {r['value']}  {r['note']}（命中 {r['hits']} 处）")
            continue
        if r["no_pattern_hit"]:
            print(f"  ? {k} = {r['value']}  ⚠️ 模式未命中任何处 —— 先怀疑声明模式过期，不是『没有漂移』")
            continue
        if not r["drift"]:
            print(f"  ✓ {k} = {r['value']}  命中 {r['hits']} 处，全部同值")
            continue
        print(f"  ✗ {k} = {r['value']}  命中 {r['hits']} 处，其中 **{len(r['drift'])} 处不同值**：")
        seen = set()
        for x in r["drift"]:
            sig = (x["file"], x["line"], x["parsed"])
            if sig in seen:
                continue
            seen.add(sig)
            print(f"       {x['file']}:{x['line']}  写的是 {x['parsed']!r}   ← {x['text'][:90]}")
    print(f"\n判读：{'**有漂移，逐个改到与台账同值**' if drift_n else '无漂移'}"
          "（合法旧值 / 历史说明 的命中请人工判一次，并在台账该条的 history 里说明）")
    return 1 if drift_n else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="事实台账驱动器（只读）")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--list", action="store_true", help="人读清单")
    g.add_argument("--value", metavar="KEY", help="只取某条事实的值")
    g.add_argument("--check", action="store_true", help="重测权威源（只读）")
    g.add_argument("--drift", action="store_true", help="扫文档找与台账不同值的文案漂移")
    ap.add_argument("--key", help="--drift 限定单条事实")
    ap.add_argument("--json", action="store_true", help="envelope schema=1")
    ap.add_argument("--ledger", help="台账路径（缺省 .agents\\state\\事实台账.json）")
    a = ap.parse_args(argv)

    global LEDGER
    if a.ledger:
        LEDGER = Path(a.ledger)
    d = load(LEDGER)
    if a.list:
        return cmd_list(d)
    if a.value:
        return cmd_value(d, a.value)
    if a.check:
        return cmd_check(d)
    if a.drift:
        return cmd_drift(d, a.key, a.json)
    return 2


if __name__ == "__main__":
    sys.exit(main())
