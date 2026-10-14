#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""台账体检 —— 防「台账自己漂移」（只读）。

存在理由（2026-10-14）：
  两个技能刚装上「事实台账 / 发现台账」，而**台账本身也是文档**：字段写错、指针写歪、
  声明模式宽到恒真、发现条目没有基线指纹 —— 都会让机械判据**假绿**。
  本脚本是这两个台账的结构判据（不是业务判据），所以**不挂门禁**、只做技能与收尾自检用。

它抓的正是历次实锤的失效形态：
  · 事实台账：`value` 与 `authority` 不一致 / 缺 `measured` / 声明模式无锚点（宽到恒真）/
    `claims.file` 指向不存在的文件（**假归零的经典成因**——扫描面为空却报"0 命中"）；
  · 发现台账：重复 id / 缺 `symbol` 或 `location`（机械核验会直接跳过）/
    有 `symbol` 却无 `fingerprint`（首次必须 `--baseline` 补基线）/ `state` 取值越界 /
    `location` 的文件或行号不存在（**指针腐烂**）。

用法：
  %PY% scripts\v2\质检\台账体检.py            # 两个台账都体检
  %PY% scripts\v2\质检\台账体检.py --json
退出码：0 通过 / 1 有硬违规 / 2 bad_args。
"""
from __future__ import annotations

import argparse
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
FACTS = ROOT / ".agents" / "state" / "事实台账.json"
FINDINGS = ROOT / ".agents" / "state" / "发现台账.jsonl"
STATES = ("open", "still", "changed", "stale", "fixed")

#: 声明模式必须含有的「上下文锚」——纯数字类贪婪模式会到处误命中
ANCHORS = ("在役", "在册", "个", "条", "篇", "行", "域", "池", "库", "技能", "lake", "池数")


def check_facts() -> list[str]:
    bad: list[str] = []
    if not FACTS.exists():
        return [f"事实台账不存在：{FACTS}"]
    try:
        d = json.loads(FACTS.read_text(encoding="utf-8-sig"))   # 带 BOM 也认（同 TEST-EFFICACY-02）
    except json.JSONDecodeError as e:
        return [f"事实台账不是合法 JSON：{e}"]
    if int(d.get("_schema", 0)) != 1:
        bad.append("_schema 必须为 1")
    facts = d.get("facts") or {}
    if not facts:
        bad.append("facts 为空")
    for k, s in facts.items():
        pre = f"facts[{k}]"
        if "authority" not in s or not s["authority"]:
            bad.append(f"{pre}: 缺 authority（值必须能回到权威命令）")
        if "measured" not in s or not re.match(r"^\d{4}-\d{2}-\d{2}$", str(s.get("measured", ""))):
            bad.append(f"{pre}: measured 必须是 YYYY-MM-DD（实测日期戳）")
        if s.get("value") is None and not s.get("authority_note"):
            bad.append(f"{pre}: value 为 None（动态）必须给 authority_note 说明取法")
        for i, c in enumerate(s.get("claims") or []):
            cp = f"{pre}.claims[{i}]"
            if not c.get("pattern"):
                bad.append(f"{cp}: 缺 pattern")
                continue
            if not any(a in c["pattern"] for a in ANCHORS) and c["pattern"].count("|") < 1:
                bad.append(f"{cp}: 模式无上下文锚（{c['pattern']!r}）—— 会到处误命中")
            try:
                re.compile(c["pattern"])
            except re.error as e:
                bad.append(f"{cp}: 模式不合法：{e}")
            f = c.get("file")
            if f and not (ROOT / f.replace("/", "\\")).exists():
                bad.append(f"{cp}: file 不存在 → **扫描面为空 = 假归零**：{f}")
    return bad


def check_findings() -> list[str]:
    bad: list[str] = []
    if not FINDINGS.exists():
        return [f"发现台账不存在：{FINDINGS}"]
    seen: dict[str, int] = {}
    rows = []
    for i, ln in enumerate(FINDINGS.read_text(encoding="utf-8").splitlines(), 1):
        if not ln.strip() or ln.lstrip().startswith("//"):
            continue
        try:
            rows.append((i, json.loads(ln)))
        except json.JSONDecodeError as e:
            bad.append(f"发现台账第 {i} 行不是合法 JSON：{e}")
    for i, r in rows:
        pre = f"发现台账[{i}] {r.get('id', '?')}"
        rid = r.get("id")
        if not rid:
            bad.append(f"{pre}: 缺 id")
        elif rid in seen:
            bad.append(f"{pre}: id 与第 {seen[rid]} 行重复")
        else:
            seen[rid] = i
        if r.get("state") not in STATES:
            bad.append(f"{pre}: state={r.get('state')!r} 越界（{'/'.join(STATES)}）")
        if not r.get("symbol"):
            bad.append(f"{pre}: 缺 symbol → 机械核验会跳过（等于没登）")
        if r.get("symbol") and not r.get("fingerprint"):
            bad.append(f"{pre}: 有 symbol 却无 fingerprint → 先跑 `发现回归.py --baseline` 补基线")
        loc = r.get("location") or ""
        if not loc:
            bad.append(f"{pre}: 缺 location")
        else:
            # ⚠️ 不要末尾锚定：location 允许带补充说明（`file.py:12（对照 …）`）——
            # 末尾锚定会让整串被当路径 → 假报"指针腐烂"（2026-10-14 实锤）
            m = re.match(r"^(.*?):(\d+)", loc)
            rel = (m.group(1) if m else loc).replace("/", "\\")
            p = ROOT / rel
            if not p.exists():
                bad.append(f"{pre}: location 指向不存在的文件（指针腐烂）：{rel}")
            elif m:
                n = sum(1 for _ in p.read_text(encoding="utf-8", errors="replace").splitlines())
                if int(m.group(2)) > n:
                    bad.append(f"{pre}: location 行号 {m.group(2)} > 文件行数 {n}（指针腐烂）")
    return bad


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="台账体检（只读）")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    f_bad, d_bad = check_facts(), check_findings()
    if a.json:
        print(json.dumps({"schema": 1, "facts_bad": f_bad, "findings_bad": d_bad,
                          "ok": not (f_bad or d_bad)}, ensure_ascii=False, indent=2))
    else:
        print("台账体检（两个台账的结构判据）")
        for name, bad in (("事实台账", f_bad), ("发现台账", d_bad)):
            if not bad:
                print(f"  ✓ {name}：结构全过")
            else:
                print(f"  ✗ {name}：{len(bad)} 条硬违规")
                for x in bad:
                    print(f"      {x}")
        print("\n判读：硬违规 = 台账会在**该红的时候不红**（扫描面为空 / 指针腐烂 / 缺基线）。"
              "本判据只管结构，不判事实对不对 —— 事实对不对由 `事实台账.py --drift` 与 `发现回归.py` 判。")
    return 1 if (f_bad or d_bad) else 0


if __name__ == "__main__":
    sys.exit(main())
