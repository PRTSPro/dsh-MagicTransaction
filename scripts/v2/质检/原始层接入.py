# -*- coding: utf-8 -*-
r"""原始层**接入覆盖**判据：取源的落地脚本必须落原始层（AGENTS 3b「任何数据第一步只能落原始层」）。

## 为什么需要这条（2026-10-18 发现）

`scripts\v2\落地\*.py` 里有一批脚本**直接取外部源**，但**没有**调用原始层 —— 它们的数据
写进了事实层/业务层，而 **D 盘两层里没有对应物** ⇒ 那一部分**不可重建**（也就在备份之外，
因为业务层不参与备份、事实层按"可重建"对待）。

实测（2026-10-18）：**取源类 25 个，未落原始层 14 个**，其中两条是**事实层的源头**：
  · `指数日线腾讯.py` ⇒ `fact\index_day`
  · `复权因子xdxr.py`  ⇒ `fact\xdxr`
⇒ **"事实层能从原始层重建"这句话对这两条不成立**；而此前没人问过这个问题
（J3 验收问的是"业务层 vs 原始层"，跳过了"事实层 vs 原始层"）。

## 判据口径（**抓扩大，不抓存量**）

  · **新违规 ⇒ 判红**：一个"取源"脚本没接原始层、又不在登记表里 ⇒ FAIL；
  · **存量 ⇒ 登记**：`_state\原始层\未接原始层登记.json`（每条带 `why` + `fix_by`），
    登记过的只报 WARN —— **不是放宽**：登记表**只减不增**（新脚本一律不许进），
    且表里每一条都是**已知的、要修的**缺口，不是"以后再说"的垃圾桶；
  · 修好一个就**摘一条**（摘除是验收动作，写进报告）。

## 怎么判"取源"（启发式，但**把证据打出来**）

  · 命中 `import requests|tushare|mootdx|tdxpy|akshare|urllib|http|_cryptosrc|_futsrc|…`，或
  · 源码里网络调用特征 ≥3 处（`requests.get` / `Session()` / `http(s)://` / `api.` / `/fapi/` …）。
  · 二者都没有 ⇒ 判"派生"（从上游产物算，**不必自己落原始层**，只要上游可重建）。

⚠️ **误判怎么处理**：跑 `--show-evidence` 打印每个脚本的命中行 —— 判据要**可复核**，
  发现误判就把该脚本加进登记表并写明"它不是取源，因为……"。

用法：
  %PY% scripts\v2\质检\原始层接入.py [--json] [--show-evidence] [--self-test]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                            # noqa: BLE001
        pass

ROOT = Path(r"E:\A-data")
CMD = "原始层接入"
LAND = ROOT / "scripts" / "v2" / "落地"
#: 登记表 = **判据的输入** ⇒ 必须**入 git**（放在 `fixtures/` 而不是 `_state/`）：
#: `_state/` 是运行状态、被 gitignore —— 判据的输入放那儿，一旦换机器/从快照恢复，
#: 14 条存量会**全部变回"未登记违规"**，判据的行为随"有没有恢复过状态"而变（不可复现）。
#: 这与本仓「判据要能被恢复后重放」的要求冲突。2026-10-18 实测踩到（git add 时才发现被 ignore）。
REG = ROOT / "scripts" / "v2" / "质检" / "fixtures" / "原始层未接登记.json"

NET_IMPORT = re.compile(
    r"^\s*(?:import|from)\s+(requests|tushare|mootdx|tdxpy|akshare|urllib\.request|urllib3|http|aiohttp|websocket|"
    r"_cryptosrc|_futsrc|_annsrc|_repsrc|_emsrc)\b", re.M)
#: ⚠️ 2026-11-19：`urllib` 拆成 `urllib.request|urllib3` —— `from urllib.parse import unquote`
#: 只是**解码**（`加密重建.py:2985` 解 `--allow-shrink` 的 URL 参数），不是取源；
#: 裸 `urllib` 会把它判成 `is_source=True has_raw=False` ⇒ 假红（同 2026-10-18 `has_raw` 收严那一类）。
NET_USE = re.compile(r"requests\.(?:get|post|Session)|Session\(\)|urlopen\(|https?://|"
                     r"\.fapi/|push2|fqkline|mkline|/api/")
#: 🔴 2026-10-18 收严（数据层审查包 C 实测）：原口径是**裸词** `原始层|原始层规则|write_raw|raw_write`，
#: 它会被**注释里的"原始层"字样**命中 ⇒ `ETF日更.py` 在**只于注释提过该词**的情况下被判
#: `has_raw=True`（实测 HEAD 版 `is_source=True has_raw=True`）⇒ **本域抓不到「取源却不落原始层」**
#: —— 这正是 A-02（ETF 整链不落原始层）能长期存活的原因之一。
#: 收严后只认**代码形态**；再叠一层 `_code_only()` 剥注释与 docstring。
#: 🔴 2026-10-18 二次修正（收严后误报 3 个实测）：原始层有**三种落盘机制**，正则必须都认 ——
#:   ① 直连 `import 原始层` + `原始层.write(...)`
#:   ② 共享助手 `from _原始层助手 import raw_scope, set_raw`（东财落地 / 期货日更）
#:   ③ 请求层 `HttpClient(raw_domain="crypto")` + `_raw_scope(...)`（加密维持保证金档位 / 加密日更）
#: 只认 ① 会把 ②③ 误判成"取源却不落"（实测 东财落地 / 加密维持保证金档位 / 期货日更 三个假红）。
RAW_USE = re.compile(
    r"(?m)^\s*(?:import\s+(?:原始层|_原始层助手)\b|from\s+(?:原始层|原始层规则|_原始层助手)\s+import\b)"
    r"|原始层\s*\.\s*(?:write|patch)\s*\("
    r"|原始层规则\s*\.\s*\w+"
    r"|\b(?:write_raw|raw_write|raw_scope|_raw_scope|set_raw)\s*\("
    r"|raw_domain\s*="
)


def _code_only(src: str) -> str:
    """剥掉行注释与三引号块，避免「注释里提了原始层/URL」被当成真用了（2026-10-18 收严配套）。

    🔴 2026-11-19 补漏：**单行** docstring（`\"\"\"口径说明…\"\"\"` 同一行开合）此前只处理了
    `count(_q) == 1` 的跨行形态 ⇒ 单行块整段留在"代码"里，`has_raw`/`NET_USE` 都会被它骗到
    （自检新增第 5 例就是抓这个：docstring 里写 URL ⇒ 假红）。现在单行块也整段剥掉。
    """
    out, in_doc, q = [], False, ""
    for line in src.split("\n"):
        s = line
        if in_doc:
            if q in s:
                s = s.split(q, 1)[1]
                in_doc = False
            else:
                out.append("")
                continue
        for _q in ('"""', "'''"):
            if s.count(_q) == 1:
                head, _, _tail = s.partition(_q)
                out.append(head)
                in_doc, q = True, _q
                s = ""
                break
            if s.count(_q) >= 2:                       # 同一行开合的单行块：整段剥掉
                s = s.replace(_q + s.split(_q, 1)[1].split(_q, 1)[0] + _q, "")
        if not s:
            continue
        out.append(s.split("#", 1)[0])
    return "\n".join(out)


def _read(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="replace")
    except Exception:                                            # noqa: BLE001
        return ""


def _evid(src: str) -> list:
    out = []
    for m in NET_IMPORT.finditer(src):
        ln = src[:m.start()].count("\n") + 1
        out.append(f"L{ln}: {m.group(0).strip()}")
    for m in list(NET_USE.finditer(src))[:6]:
        ln = src[:m.start()].count("\n") + 1
        out.append(f"L{ln}: {m.group(0)[:60]}")
    return out


def _classify(src: str) -> tuple[bool, bool, int]:
    """把一段源码判成 `(is_source, has_raw, hits)` —— `scan()` 与 `self_test()` 的**唯一**口径。

    🔴 只认**代码形态**（`_code_only()` 剥注释与三引号块）：本轮三次假红都出自"把文档里的字
    当成行为"（`has_raw` 2026-10-18 一次、`hits`/`NET_IMPORT` 2026-11-19 两次）。
    """
    code = _code_only(src)
    hits = len(NET_USE.findall(code))
    return (bool(NET_IMPORT.search(code)) or hits >= 3, bool(RAW_USE.search(code)), hits)


def scan(land: Path) -> list:
    """返回 [{name, is_source, has_raw, hits, evidence}]。

    🔴 2026-11-19（误报修正）：`hits`/`NET_IMPORT` 原先在**原文**上跑 ⇒ 只要 docstring 里
    提到 `https://…` / `.fapi/` / `/api/` 就算"取源"（实测 `加密重建.py`：它一句网络请求都没有，
    只因口径说明里写了 `.fapi` 与几个 URL 就被判 `is_source=True has_raw=False` ⇒ 假红）。
    现改为与 `RAW_USE` 同口径 —— **都只看代码形态**（`_code_only()` 剥注释与三引号块），
    并且与 `self_test()` 共用 `_classify()`。`evidence` 仍从原文取，便于人读定位。
    判据强度不变：真在代码里取源的脚本照旧命中（自检第 6 例钉住这一点）。
    """
    rows = []
    for p in sorted(land.glob("*.py")):
        if p.name.startswith("_"):
            continue
        src = _read(p)
        is_source, has_raw, hits = _classify(src)
        rows.append({"name": p.name, "is_source": is_source,
                     "has_raw": has_raw, "hits": hits,
                     "evidence": _evid(src) if is_source else []})
    return rows


def _reg() -> dict:
    try:
        j = json.loads(REG.read_text("utf-8"))
        return j if isinstance(j, dict) else {}
    except Exception:                                            # noqa: BLE001
        return {}


def judge(rows: list, reg: dict) -> tuple:
    """⇒ (违规, 存量, 已摘除)。违规 = 取源 ∨ 未落原始层 ∨ 未登记。"""
    bad, legacy = [], []
    for r in rows:
        if not r["is_source"] or r["has_raw"]:
            continue
        (legacy if r["name"] in reg else bad).append(r)
    stale = [k for k in reg if not k.startswith("_")           # `_说明`/`_纪律`… 是文档字段，不是登记项
             and k not in {r["name"] for r in rows}]
    return bad, legacy, stale


def self_test() -> int:
    """判据自证：六份样本，只有"真取源且没落原始层"才该红。

    🔴 2026-11-19：自检与 `scan()` **共用同一个分类器**（此前自检自己抄了一份判定，
    与生产实现各写一遍 ⇒ 改了生产实现自检照样绿，属"判据自检与实现不一致"那一类）。
    新增两例正是本轮修掉的假红形状：
      · `from urllib.parse import unquote`（只解码，不取源）；
      · docstring 里写 URL/`.fapi/`/`/api/`（只认代码形态）。
    """
    cases = [
        ("取源且未落原始层 ⇒ 必须红", "import requests\nrequests.get('https://x')\n", True),
        ("取源且已落原始层 ⇒ 不红", "import requests\nimport 原始层\nrequests.get('https://x')\n", False),
        ("派生（无网络）⇒ 不红", "import pandas as pd\npd.read_parquet('x.parquet')\n", False),
        ("只解码不取源（urllib.parse）⇒ 不红",
         "from urllib.parse import unquote\nprint(unquote('a%20b'))\n", False),
        ("docstring 里提 URL/接口 ⇒ 不红（只认代码形态）",
         '"""口径说明：数据见 https://x.y/z 与 .fapi/v1 和 /api/ 三处；取源另走他处。"""\n'
         "import pandas as pd\n", False),
        ("真取源但只在注释里提原始层 ⇒ 仍红",
         "import requests\n# 以后会 import 原始层\nrequests.get('https://x')\n", True),
    ]
    ok_all = True
    for label, src, want_bad in cases:
        is_source, has_raw, _hits = _classify(src)
        got_bad = is_source and not has_raw
        ok = (got_bad == want_bad)
        ok_all = ok_all and ok
        print(f"  {'✓' if ok else '✗'} {label}：判红={got_bad}（期望 {want_bad}）")
    print(f"自检结论 {'PASS（%d 例）' % len(cases) if ok_all else 'FAIL'}")
    return 0 if ok_all else 1


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=CMD)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--show-evidence", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()

    t0 = time.time()
    if not LAND.is_dir():
        print(f"落地目录不存在：{LAND}", file=sys.stderr)
        return 2
    rows = scan(LAND)
    reg = _reg()
    bad, legacy, stale = judge(rows, reg)
    n_src = sum(1 for r in rows if r["is_source"])

    res = {"schema": 1, "command": CMD, "ok": not bad,
           "data": {"land_dir": str(LAND), "scripts": len(rows), "source_scripts": n_src,
                    "violations": [r["name"] for r in bad],
                    "registered": sorted(k for k in reg),
                    "legacy_open": [r["name"] for r in legacy],
                    "stale_registration": stale,
                    "elapsed_s": round(time.time() - t0, 2)}}

    if a.json:
        print(json.dumps(res, ensure_ascii=False, default=str))
    else:
        print(f"== {CMD} ==")
        print(f"  落地脚本 {len(rows)} 个，其中**取源类** {n_src} 个")
        if bad:
            print(f"\n  ✗ **未登记的违规 {len(bad)} 个**（取源却没落原始层 ⇒ 断裂点，判红）：")
            for r in bad:
                print(f"      - {r['name']}（网络特征 {r['hits']}）")
            if a.show_evidence:
                for r in bad:
                    print(f"        {r['name']}:")
                    for e in r["evidence"][:5]:
                        print(f"          {e}")
        if legacy:
            print(f"\n  ⚠ 已登记存量 {len(legacy)} 个（**只减不增**；补接后摘除）：")
            for r in legacy:
                why = (reg.get(r["name"]) or {}).get("why", "（登记表未写 why —— 要补）")
                print(f"      - {r['name']}：{why[:70]}")
        if stale:
            print(f"\n  ✓ 登记表里有 {len(stale)} 条已失效（脚本没了/已接原始层）⇒ **该摘除**：{stale}")
        print(f"\n  ==> {'PASS' if not bad else 'FAIL'}（{res['data']['elapsed_s']}s）")
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
