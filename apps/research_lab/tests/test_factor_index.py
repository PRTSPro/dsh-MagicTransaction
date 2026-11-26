"""`apps/research_lab/factor_index.py` 的回归：台账必须能盘点历史因子，且读数不许被改。

判据分三类：
1. **两种 rounds.jsonl 格式都要认**（新格式 `factors[]` / 旧格式顶层 `metrics` + `hyp_idx`）——
   历史现场不能因为格式演进就查不到。
2. **读数是现场快照**：`metric`/`price_net_ann` 等只做搬运，不做重算；缺失就是 None（不编 0）。
3. **sha256 能证明文件没被手改**：改了字节 ⇒ `verify` 必须红。

跑法：`E:\\A-data\\.venv\\Scripts\\python.exe apps\\research_lab\\tests\\test_factor_index.py`
"""
from __future__ import annotations

import io
import json
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts" / "v2"))
from 路径 import ROOT  # noqa: E402
sys.path.insert(0, str(ROOT / "apps" / "research_lab"))

import factor_index as FI  # noqa: E402

PASS = 0
FAIL = 0


def ok(name: str, cond: bool, extra: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"[PASS] {name}")
    else:
        FAIL += 1
        print(f"[FAIL] {name}" + (f"  {extra}" if extra else ""))


def eq(name: str, got, want) -> None:
    ok(name, got == want, f"got={got!r} want={want!r}")


def _factor_file(p: Path, body: str = "def calculate_factor(panel):\n    return panel['$close']\n") -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body, encoding="utf-8")  # 夹具用 write_text 无所谓：不进 git（tmp 目录）
    return p


def _new_row(rnd: int, factors: list[dict]) -> dict:
    return {"round": rnd, "side": "long", "objective": "price", "ts": "2026-11-26T10:00:00",
            "hyp": {"mechanism": "机制甲", "hypothesis": "假设甲", "parent": "sota"},
            "factors": factors, "gates": {}, "metrics": {}}


def _m(net=0.1, price=0.12, turn=0.4, payoff=1.3, win=0.46, rt=100, score=None, mdd=-0.3, sharpe=0.7) -> dict:
    d = {"净年化": net, "纯价格腿年化(dev)": price, "换手/天": turn,
         "盈亏比(纯价格腿)": payoff, "胜率(纯价格腿)": win, "回合数": rt,
         "MDD(可交易,dev)": mdd, "夏普(可交易,dev)": sharpe}
    if score is not None:
        d["评分(score)"] = score
    return d


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="fi_"))
    runs = tmp / "runs"
    idx = tmp / "idx.jsonl"
    FI.ROOT = tmp          # 让 _rel / path 解析落在夹具里
    FI.RUNS = runs
    FI.INDEX = idx

    # ---------------- T1 新格式：一轮多因子 ----------------
    d1 = runs / "rd-20261126-100000"
    f1 = _factor_file(d1 / "factor_r1_h1_mom.py")
    f2 = _factor_file(d1 / "factor_r1_h2_rev.py")
    rows1 = [_new_row(1, [
        {"factor": "Mom", "path": str(f1), "mechanism": "动量", "ok": True, "metric": 0.31,
         "metrics": _m(net=0.33, price=0.31, turn=0.5, payoff=1.4, win=0.47, rt=900),
         "gates": {"a": True, "b": False}, "dup_of": "", "dup_corr": None},
        {"factor": "Rev", "path": str(f2), "mechanism": "反转", "ok": True, "metric": 0.10,
         "metrics": _m(net=0.11, price=0.09), "gates": {"a": True}, "dup_of": "Mom", "dup_corr": 0.93},
    ])]
    (d1 / "rounds.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows1) + "\n",
                                     encoding="utf-8")
    recs = FI.build(runs)
    ok("T1 新格式一轮 3 键（factors[]）⇒ 每条一个记录", len(recs) == 2, f"n={len(recs)}")
    r0 = next(r for r in recs if r.factor == "Mom")
    eq("T1b metric 搬运", r0.metric, 0.31)
    eq("T1c 纯价格腿搬运", r0.price_net_ann, 0.31)
    eq("T1d 换手/盈亏比/胜率搬运", (r0.turnover_per_day, r0.payoff_price, r0.win_rate_price), (0.5, 1.4, 0.47))
    eq("T1e 闸统计（1 过 2 总 + 失败名）", (r0.gates_pass, r0.gates_total, r0.gates_fail), (1, 2, ["b"]))
    eq("T1f 机制来自 factors[].mechanism", r0.mechanism, "动量")
    eq("T1g objective/side 透传", (r0.objective, r0.side), ("price", "long"))
    ok("T1h path 相对化 + sha 落库", r0.path.endswith("factor_r1_h1_mom.py") and len(r0.sha256) == 64, r0.path)
    r1 = next(r for r in recs if r.factor == "Rev")
    eq("T1i 换皮标记搬运", (r1.dup_of, r1.dup_corr), ("Mom", 0.93))

    # ---------------- T2 旧格式：一轮只记最好那条，文件名靠 hyp_idx 推 ----------------
    d2 = runs / "narrow-20261125-100000"
    _factor_file(d2 / "factor_r1_h1.py")
    f2b = _factor_file(d2 / "factor_r1_h2.py")
    _factor_file(d2 / "factor_r1_h3.py")
    old_row = {"round": 1, "hyp_idx": 1, "ok": True, "direction": "A",
               "hyp": {"mechanism": "卖压耗竭", "parent": None},
               "metrics": {"超额(同池,dev)": 0.055, "净年化(可交易,dev)": 0.048, "换手/天": 0.44,
                           "MDD(可交易,dev)": -0.38, "夏普(可交易,dev)": 0.6},
               "gates": {"净年化>0": True, "换手≤0.5/天": True, "覆盖≥0.9": False}}
    (d2 / "rounds.jsonl").write_text(json.dumps(old_row, ensure_ascii=False) + "\n", encoding="utf-8")
    recs2 = FI.build(runs)
    old = next(r for r in recs2 if r.run == d2.name)
    eq("T2 旧格式 metric 取超额", old.metric, 0.055)
    eq("T2b 旧格式净年化取『净年化(可交易,dev)』", old.net_ann, 0.048)
    eq("T2c hyp_idx=1 ⇒ 认定 factor_r1_h2.py", old.path, f2b.relative_to(tmp).as_posix())
    ok("T2d 旧格式没有纯价格腿列 ⇒ None（不编 0）", old.price_net_ann is None)
    eq("T2e 闸 2 过 3 总", (old.gates_pass, old.gates_total), (2, 3))

    # ---------------- T3 只有文件、没有评价记录 ----------------
    d3 = runs / "rd-20261126-110000"
    _factor_file(d3 / "factor_r4_h3_orphan.py")
    recs3 = FI.build(runs)
    orphan = next(r for r in recs3 if r.factor == "factor_r4_h3_orphan")
    eq("T3 兜底记录 source=file", orphan.source, "file")
    eq("T3b 轮号从文件名解析", orphan.round, 4)
    ok("T3c 无评价 ⇒ 读数为 None", orphan.metric is None and orphan.price_net_ann is None)

    # ---------------- T4 半行/坏行不致命 ----------------
    d4 = runs / "rd-20261126-120000"
    (d4).mkdir(parents=True, exist_ok=True)
    (d4 / "rounds.jsonl").write_text('{"round": 1, "factors": [', encoding="utf-8")  # 被 kill 的半行
    _factor_file(d4 / "factor_r1_h1_partial.py")
    recs4 = FI.build(runs)
    ok("T4 坏行跳过、文件记录仍在", any(r.factor == "factor_r1_h1_partial" for r in recs4))
    ok("T4b 坏行不产生空记录", all(r.run != d4.name or r.source == "file" for r in recs4))

    # ---------------- T5 写盘/读回 + 排序（缺值排最后） ----------------
    p = FI.write_index(recs4, idx)
    ok("T5 台账落盘", p.exists() and p.read_text(encoding="utf-8").count("\n") >= len(recs4))
    loaded = FI.load_index(idx)
    eq("T5b 读回条数一致", len(loaded), len(recs4))
    top = FI.query(loaded, sort_by="price")
    first_with = next((i for i, r in enumerate(top) if r.price_net_ann is not None), None)
    last_none = max((i for i, r in enumerate(top) if r.price_net_ann is None), default=-1)
    ok("T5c 排序：有读数的在前、缺值在后", first_with is not None and first_with < last_none,
       f"first={first_with} last_none={last_none}")
    eq("T5d Top1 是读数最高的那条", top[0].factor, "Mom")

    # ---------------- T6 过滤 ----------------
    eq("T6 kind 过滤", len(FI.query(loaded, kind="narrow")), sum(1 for r in loaded if r.run_kind == "narrow"))
    ok("T6b min_payoff=1.5 会把全部筛掉（当前没有 ≥1.5 的）", len(FI.query(loaded, min_payoff=1.5)) == 0)
    ok("T6c min_win=0.6 会把全部筛掉", len(FI.query(loaded, min_win=0.6)) == 0)
    ok("T6d grep 命中机制名", len(FI.query(loaded, grep="卖压")) == 1)
    ok("T6e since 过滤 run 名日期", all(r.run >= "rd-20261126" for r in FI.query(loaded, since="20261126")))

    # ---------------- T7 verify：手改文件必须红 ----------------
    eq("T7 未改动时 verify 绿", FI.main(["verify", "--index", str(idx)]), 0)
    f1.write_text("def calculate_factor(panel):\n    return panel['$open']\n", encoding="utf-8")
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = FI.main(["verify", "--index", str(idx)])
    ok("T7b 改了字节 ⇒ verify 红并点名因子", rc == 1 and "Mom" in buf.getvalue(), buf.getvalue()[-120:])

    # ---------------- T8 CLI 冒烟（rebuild→stats→top→show） ----------------
    with redirect_stdout(io.StringIO()) as buf:
        rc = FI.main(["rebuild", "--out", str(idx)])
    ok("T8 rebuild rc=0", rc == 0 and idx.exists())
    with redirect_stdout(io.StringIO()) as buf:
        rc = FI.main(["stats", "--index", str(idx)])
    ok("T8b stats 统计行提到「过盈亏比」", rc == 0 and "盈亏比" in buf.getvalue(), buf.getvalue()[:120])
    with redirect_stdout(io.StringIO()) as buf:
        rc = FI.main(["top", "--n", "3", "--index", str(idx)])
    ok("T8c top 出表", rc == 0 and "价格腿" in buf.getvalue())
    with redirect_stdout(io.StringIO()):
        rc = FI.main(["show", "不存在的因子", "--index", str(idx)])
    ok("T8d show 找不到 ⇒ rc=1", rc == 1)

    print(f"\n=== PASS={PASS} FAIL={FAIL} ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
