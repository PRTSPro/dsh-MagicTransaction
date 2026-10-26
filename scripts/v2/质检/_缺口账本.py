# -*- coding: utf-8 -*-
r"""业务层「已接受缺口」账本（2026-10-26 新增，DEF-20261026-24 / -28 共用载体）。

为什么需要
==========
原始层早就有 `_state\原始层\已接受缺口.json`（RW-4），而**业务层没有**。后果是本轮两张
缺陷单的同一形态：缺口**物理补不回来**（巨潮只留 ~11 天 / ETF 源侧封禁期），判据要么
假装没看见（窗口化到 30 天）、要么永远红（假红最后一定被删掉）。两种结局都叫"看不见"。

本账本就是"**显式承认缺失**"的唯一载体：
  · 判据只对**未登记**的缺口报警；登记过的照报数、不判红；
  · 登记**必须带复核日**，到期自动重新变红（防"登记即永久静音"）；
  · 缺口已经消失而条目还在 ⇒ **陈旧登记**（判据负责报出来并提示摘除）。

铁律（`validate()` 强制，违反 → `ValueError`，调用方必须让它变成判红而不是静默跳过）
--------------------------------------------------------------------------------
1. `状态 ∈ {open, accepted, known}`；**只有 accepted/known 才算"已接受"**，`open` = 已知待处置；
2. accepted/known **必须**填 `理由` / `可回补窗口` / `复核日` / `判据`，缺一项即非法条目；
3. 过期（`复核日 < 今天`）⇒ **不再豁免**，且判定为 `expired`（调用方按 FAIL 处理）；
4. 条目带 `键`（域内唯一，如 `2026-08-28` / `2026-10-20`），供判据逐键匹配；
5. `_说明` 段只是人读文档，不参与判定。

⚠️ **签字权**：把 `open` 改成 accepted/known = 硬边界第③类（把已知缺陷登记成豁免），
**只能由老板签字**。开发者只负责建载体、建判据、把"未登记"变成红。
"""
from __future__ import annotations

import json
import os
from datetime import date, datetime
from pathlib import Path

STATE_DIR = Path(os.environ.get("ADATA_STATE_DIR") or r"E:\A-data\_state")
LEDGER_DIR = STATE_DIR / "缺口账本"

STATUSES = ("open", "accepted", "known")
#: 算"已接受"的状态（open 不豁免 —— 见铁律 1）
ACCEPTED = ("accepted", "known")
#: accepted/known 必填字段
REQUIRED = ("键", "现象", "理由", "可回补窗口", "复核日", "判据")

_SCHEMA_DOC = [
    "业务层已接受缺口账本 —— 判据只对**未登记**的缺口报警（正本模块：scripts\\v2\\质检\\_缺口账本.py）",
    "字段：id / 键 / 现象 / 缺失量 / 可回补窗口 / 理由 / 状态 / 复核日 / 判据 / 登记日 / 依据",
    "状态：open=已知待处置（**不豁免**，判据照红）/ accepted=已复核决定不改 / known=物理不可修",
    "铁律：accepted/known 必填 理由+可回补窗口+复核日+判据；复核日到期 ⇒ 自动重新变红；",
    "      缺口消失而条目仍在 ⇒ 判据报『陈旧登记』并提示摘除（否则账本变成永久静音开关）。",
    "⚠️ 把 open 改成 accepted/known 属硬边界第③类，只能老板签字。",
]


def path_of(domain: str) -> Path:
    return LEDGER_DIR / f"{domain}.json"


def _as_date(v) -> date | None:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v or "").strip()
    if not s:
        return None
    s = s.replace("-", "").replace("/", "")[:8]
    try:
        return datetime.strptime(s, "%Y%m%d").date()
    except ValueError:
        return None


def _k(v) -> str:
    """键归一：去掉 `-` / `/` / 空白 ⇒ `2026-08-28` 与 `20260828` 是**同一个键**。

    ⚠️ 这不是"宽松"，是**防静默失效**：判据侧给的是 lake/账本里的紧凑日期（`20260828`），
    人写账本时习惯写 `2026-08-28` —— 不归一会让"明明登记了却判红"（假红）和
    "登记写错了却没人发现"同时存在。
    """
    return str(v or "").replace("-", "").replace("/", "").strip()


def validate(doc: dict) -> None:
    """结构校验：**任何一条非法条目都抛**（fail-closed：账本坏了不许当成"没登记"或"全登记"）。"""
    if not isinstance(doc, dict):
        raise ValueError("缺口账本顶层必须是对象")
    items = doc.get("items")
    if items is None:
        raise ValueError("缺口账本缺 items")
    if not isinstance(items, list):
        raise ValueError("items 必须是数组")
    seen: set[str] = set()
    for i, it in enumerate(items):
        if not isinstance(it, dict):
            raise ValueError(f"items[{i}] 不是对象")
        st = str(it.get("状态", "")).strip()
        if st not in STATUSES:
            raise ValueError(f"items[{i}] 状态非法：{st!r}（只允许 {STATUSES}）")
        key = str(it.get("键", "")).strip()
        if not key:
            raise ValueError(f"items[{i}] 缺『键』（判据靠它逐键匹配）")
        if _k(key) in seen:
            raise ValueError(f"『键』重复（归一去 -/ 后）：{key}")
        seen.add(_k(key))
        if st in ACCEPTED:
            for f in REQUIRED:
                if not str(it.get(f, "")).strip():
                    raise ValueError(f"items[{i}]（键 {key}）状态={st} 必须填『{f}』")
            if _as_date(it.get("复核日")) is None:
                raise ValueError(f"items[{i}]（键 {key}）『复核日』不是合法日期："
                                 f"{it.get('复核日')!r}")


def load(domain: str, *, path=None) -> dict:
    """读账本（不存在 ⇒ 空账本）。**结构非法一律抛 ValueError**。"""
    p = Path(path) if path else path_of(domain)
    if not p.exists():
        return {"schema": 1, "domain": domain, "_说明": _SCHEMA_DOC, "items": []}
    doc = json.loads(p.read_text(encoding="utf-8"))
    validate(doc)
    doc.setdefault("schema", 1)
    doc.setdefault("domain", domain)
    return doc


def judge(domain: str, keys, *, today=None, path=None) -> dict:
    """**判据侧唯一入口**：把"报告出来的缺口键"分拣成 3 桶。

    参数 `keys` = 判据本次**实测到**的缺口键（字符串列表/集合）。
    返回：
        {
          "unregistered": [...],   # 未登记 —— 判据必须报红
          "accepted":     [...],   # 已登记且在复核期内 —— 只报数
          "expired":      [(键, 复核日)],   # 登记了但**过期** —— 判红（到期重新变红）
          "stale":        [...],   # 登记了但本次**没测到**该缺口 —— 陈旧登记（提示摘除）
          "open":         [...],   # 状态=open（已知待处置）—— 判红
          "error":        str|None  # 账本不可用时的原因（判据据此判红，不许静默）
        }
    """
    today = today or date.today()
    out = {"unregistered": [], "accepted": [], "expired": [], "stale": [],
           "open": [], "error": None}
    try:
        doc = load(domain, path=path)
    except Exception as e:                                       # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {str(e)[:160]}"
        out["unregistered"] = sorted(str(k) for k in keys)
        return out
    items = {_k(it["键"]): it for it in doc.get("items") or []}
    live = {_k(k): str(k) for k in keys}
    for kk in sorted(live):
        it = items.get(kk)
        if it is None:
            out["unregistered"].append(live[kk])
            continue
        st = str(it.get("状态", "")).strip()
        if st == "open":
            out["open"].append(live[kk])
            continue
        rd = _as_date(it.get("复核日"))
        if rd is not None and rd < today:
            out["expired"].append((live[kk], rd.isoformat()))
        else:
            out["accepted"].append(live[kk])
    for kk, it in items.items():
        if kk not in live:
            out["stale"].append(str(it.get("键")))
    return out


def summary(r: dict, *, unit: str = "条") -> str:
    """把 `judge()` 的结果压成一行人读文案（判据 detail 用）。"""
    parts = []
    if r.get("error"):
        parts.append(f"账本不可用（{r['error']}）⇒ 按未登记处理")
    if r["accepted"]:
        parts.append(f"已登记 {len(r['accepted'])} 天")
    if r["open"]:
        parts.append(f"**已知待处置(open) {len(r['open'])} 天** {r['open'][:3]}")
    if r["expired"]:
        parts.append("**登记已过期(复核日已过) " + str(len(r["expired"])) + " 天** "
                     + str([f"{k}@{d}" for k, d in r["expired"][:3]]))
    if r["unregistered"]:
        parts.append(f"**未登记 {len(r['unregistered'])} 天** {r['unregistered'][:3]}")
    if r["stale"]:
        parts.append(f"陈旧登记 {len(r['stale'])} 天（缺口已不在，请摘除）{r['stale'][:3]}")
    return "；".join(parts) if parts else "无缺口"


# ---------------------------------------------------------------- 自检
def self_test() -> int:
    """能变红的回归：结构铁律 5 条 + 三桶分拣 + 过期 + 陈旧。"""
    import tempfile

    ok = True

    def ck(name: str, cond: bool, extra: str = "") -> None:
        nonlocal ok
        print(("  [OK]   " if cond else "  [FAIL] ") + name + ("" if cond else f"  {extra}"))
        ok = ok and cond

    def _raises(fn) -> bool:
        try:
            fn()
        except ValueError:
            return True
        return False

    good = {"items": [
        {"键": "A", "现象": "x", "理由": "r", "可回补窗口": "不可回补",
         "复核日": "2099-01-01", "判据": "T", "状态": "accepted"},
        {"键": "B", "现象": "x", "理由": "r", "可回补窗口": "不可回补",
         "复核日": "2020-01-01", "判据": "T", "状态": "known"},
        {"键": "C", "现象": "x", "状态": "open"},
        {"键": "D", "现象": "x", "理由": "r", "可回补窗口": "不可回补",
         "复核日": "2099-01-01", "判据": "T", "状态": "accepted"},
    ]}
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "t.json"
        p.write_text(json.dumps(good, ensure_ascii=False), encoding="utf-8")
        r = judge("t", ["A", "B", "C", "E"], path=p, today=date(2026, 10, 26))
        ck("三桶分拣：A(有效accepted)=accepted / B(复核日已过)=expired / C(open)=open / "
           "E(未登记)=unregistered / D(本次没测到)=stale",
           r["accepted"] == ["A"] and [k for k, _ in r["expired"]] == ["B"]
           and r["open"] == ["C"] and r["unregistered"] == ["E"] and r["stale"] == ["D"], str(r))
        ck("『复核日到期 ⇒ 重新变红』（B 不进 accepted）", "B" not in r["accepted"], str(r))

        # 5 条结构铁律：每条坏账本都必须抛
        bads = {
            "状态非法": {"items": [{"键": "A", "状态": "waived"}]},
            "缺键": {"items": [{"状态": "accepted"}]},
            "键重复": {"items": [{"键": "A", "状态": "open"}, {"键": "A", "状态": "open"}]},
            "accepted 缺复核日": {"items": [{"键": "A", "现象": "x", "理由": "r",
                                             "可回补窗口": "不可回补", "判据": "T",
                                             "状态": "accepted"}]},
            "复核日非法": {"items": [{"键": "A", "现象": "x", "理由": "r",
                                       "可回补窗口": "不可回补", "判据": "T",
                                       "复核日": "下个月", "状态": "known"}]},
        }
        for label, doc in bads.items():
            pb = Path(d) / "bad.json"
            pb.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
            ck(f"坏账本必须抛 ValueError：{label}", _raises(lambda: load("t", path=pb)))
        # 账本不可用 ⇒ error 且全部按未登记（不许静默当成"全登记"）
        pbad = Path(d) / "bad.json"
        rb = judge("t", ["A"], path=pbad)
        ck("账本不可用 ⇒ error + 全部按未登记（fail-closed，不许静默放过）",
           rb["error"] is not None and rb["unregistered"] == ["A"], str(rb)[:120])
        # 账本不存在 ⇒ 空账本（不是错误）
        rn = judge("t", ["A"], path=Path(d) / "nope.json")
        ck("账本不存在 ⇒ 空账本 + 缺口全部未登记（不是 error）",
           rn["error"] is None and rn["unregistered"] == ["A"], str(rn)[:120])
    print("缺口账本自检：%s" % ("通过" if ok else "不通过"))
    return 0 if ok else 1


if __name__ == "__main__":
    import sys as _sys
    for _s in (_sys.stdout, _sys.stderr):        # 已知陷阱 14：GBK 控制台不许打 ⇒/⚠
        try:
            _s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    raise SystemExit(self_test())
