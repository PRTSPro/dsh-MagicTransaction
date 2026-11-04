# -*- coding: utf-8 -*-
r"""缺口账本导出.py —— 把缺口账本**正本**导出成容器可读的**扁平副本**（2026-11-04）。

## 为什么需要它
`_state\缺口账本\实盘对账.json` 是**正本**（宿主上、带完整六段理由）；
但容器里 `selfcheck` C3 / `preflight` P4 / `health` H5 只能读一个**扁平 JSON**：
`<state>/accepted_gaps.json`，字段只要 `items[].{键, 状态, 复核日}`。

历史坑（DEF-20261103-22 §10）：正本 `_说明` 写着"由本脚本生成"，可**脚本当初根本不存在**
⇒ 正本改了、容器副本没更新 ⇒ 三处判据仍按"未登记"判红，而**没人能发现**（没有自动化 ⇒ 静默腐烂）。
本脚本就是那个缺失环节，并且挂进了部署链路（`远端实盘.py deploy` = 部署时自动同步一次）。

## 用法
```powershell
# ① 生成扁平副本到默认位置（_state\缺口账本\_导出\accepted_gaps.json）
%PY% scripts\v2\质检\缺口账本导出.py

# ② 生成到任意位置（部署链路就是这么用的，然后 scp 到 <state>/accepted_gaps.json）
%PY% scripts\v2\质检\缺口账本导出.py --out <路径> --json

# ③ **一致性判据**：已有副本 vs 正本，是否还同步（drift ⇒ rc=1）
%PY% scripts\v2\质检\缺口账本导出.py --check --against <已有副本路径>
```

## 判据
* `--check` 比 `(键, 状态, 复核日)` 三元组的**集合**：正本有而副本没有 / 副本有而正本没有 /
  同一键的三元组不同 ⇒ **都算 drift ⇒ rc=1**；
* 只读正本、只写 `--out`；**不碰容器、不碰台账**。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[3]
LEDGER_DIR = ROOT / "_state" / "缺口账本"
DEFAULT_OUT = LEDGER_DIR / "_导出" / "accepted_gaps.json"
#: 容器消费者只认这几个字段（见 `live_core/health.py::sort_accepted_gaps`）
KEEP = ("键", "状态", "复核日")
CMD = "缺口账本导出"


def _emit(ok: bool, *, data: dict | None = None, msg: str = "") -> None:
    """机读输出统一走**共享层正本** `_cli.emit_envelope`（**不许**在本脚本里私造 envelope）。

    🔴 2026-11-05（收口轮）：本文件首版在 `main()` 里 5 处 `json.dumps({"schema": 1, …})`，
       撞门禁「跨域写登记」D3 的私有副本棘轮（"职责 `JSON envelope` 在**基线外的新文件**"）⇒ 该域 rc=1。
       正解 = 调共享层，而不是换名字重抄一份（那是绕判据）。
       ⚠️ 额外字段（`drift` / `n_items` / `error` / `out` / `keys` / …）一律进 `data`
       —— 契约冻结清单 §1：envelope 顶层只许 `schema/ok/command/data/code/msg`。
    """
    sys.path.insert(0, str(ROOT / "scripts" / "v2"))
    from _cli import emit_envelope                                     # noqa: PLC0415
    emit_envelope(CMD, ok, data=data, msg=msg)


def load_principal(domain: str) -> tuple[dict, Path]:
    src = LEDGER_DIR / f"{domain}.json"
    doc = json.loads(src.read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or not isinstance(doc.get("items"), list):
        raise ValueError(f"正本结构不对（需对象 + items 列表）：{src}")
    return doc, src


def flatten(doc: dict, src: Path, *, domain: str) -> dict:
    """正本 → 扁平副本（只留消费者需要的字段 + 一行来源指纹，便于追溯）。"""
    items = []
    for it in doc.get("items") or []:
        if not isinstance(it, dict) or not it.get("键"):
            continue
        row = {k: it.get(k) for k in KEEP}
        row["id"] = it.get("id")
        row["判据"] = it.get("判据")
        items.append(row)
    return {"schema": 1, "domain": domain,
            "source": str(src).replace("\\", "/"),
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "n_items": len(items), "items": items}


def _triples(doc: dict) -> set[tuple]:
    out = set()
    for it in (doc.get("items") or []):
        if isinstance(it, dict):
            out.add((str(it.get("键")), str(it.get("状态")), str(it.get("复核日"))))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="缺口账本导出（正本 → 容器扁平副本）")
    ap.add_argument("--domain", default="实盘对账", help="正本文件名（不含 .json），默认 实盘对账")
    ap.add_argument("--out", default=str(DEFAULT_OUT), help="扁平副本输出路径")
    ap.add_argument("--check", action="store_true",
                    help="只判 drift：正本 vs --against 指定的已有副本，不同 ⇒ rc=1")
    ap.add_argument("--against", default="", help="--check 要比对的已有副本路径")
    ap.add_argument("--json", action="store_true", help="机读输出（envelope schema=1）")
    a = ap.parse_args(argv)

    try:
        doc, src = load_principal(a.domain)
    except Exception as e:                              # noqa: BLE001
        msg = f"读正本失败：{type(e).__name__}: {e}"
        print(msg) if not a.json else _emit(False, data={"error": msg}, msg=msg)
        return 3
    flat = flatten(doc, src, domain=a.domain)

    if a.check:
        tgt = Path(a.against or a.out)
        try:
            cur = json.loads(tgt.read_text(encoding="utf-8"))
        except Exception as e:                          # noqa: BLE001
            msg = f"读副本失败（{tgt}）：{type(e).__name__}: {e} ⇒ drift"
            print(msg) if not a.json else _emit(False, data={"drift": True, "error": msg}, msg=msg)
            return 1
        want, have = _triples(flat), _triples(cur)
        if want == have:
            if a.json:
                _emit(True, data={"drift": False, "n_items": len(want)})
            else:
                print("✓ 副本与正本同步（%d 条）" % len(want))
            return 0
        added = sorted(k for k, _s, _d in (want - have))
        gone = sorted(k for k, _s, _d in (have - want))
        msg = f"✗ 副本与正本**不同步**：正本多 {len(added)} 条 {added[:5]} / 副本多 {len(gone)} 条 {gone[:5]}"
        if a.json:
            _emit(False, data={"drift": True, "missing_in_copy": added,
                               "extra_in_copy": gone}, msg=msg)
        else:
            print(msg)
        return 1

    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(flat, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    body = {"out": str(out), "n_items": flat["n_items"],
            "keys": [it["键"] for it in flat["items"]]}
    if a.json:
        _emit(True, data=body)
    else:
        print(f"✓ 已导出 {flat['n_items']} 条 → {out}")
        for it in flat["items"]:
            print(f"    {str(it.get('id')):<14} {it.get('状态'):<9} 复核日={it.get('复核日')}"
                  f"  {it.get('键')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
