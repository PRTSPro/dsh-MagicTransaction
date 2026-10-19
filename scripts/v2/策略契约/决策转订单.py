# -*- coding: utf-8 -*-
r"""P1 · 决策 → OrderIntent 等价映射 + 全量逐位对拍（2026-10-19）。

**这一层不改任何引擎行为**：它把现有 `decisions_final.parquet` 单向读出来，
映射成 P0 契约的 `OrderIntent`，然后用两条判据证明"映射没丢信息、契约盖得住现实"：

1. **契约校验**：每一条 OrderIntent 都要过 `契约校验.py` 的校验（含域语义、数量表达、域专属字段）；
2. **往返逐位对拍**：`decisions → OrderIntent → decisions'` 后，
   引擎真正消费的 9 列（`ts_code/time/action/qty/frac/prio/reduce_only/step/note`）
   必须**逐值全等**（含 null 形态）—— 不一致即说明映射是有损的。

为什么先做这个：P3（真闭环）要拿"全量在役 run"当锚点。没有这一步，
"OrderIntent 改完之后结果一样吗"这个问题没有判据。

**`signal` 列不参与对拍**（它是派生信息，引擎不读 —— `input.rs` 的 `Decision` 只读
`ts_code/time/action/qty/frac/prio/reduce_only`，期货另读 `step`），
但它被显式记录进 `dropped_cols`，不静默丢弃。

用法：
    python 决策转订单.py --self-test
    python 决策转订单.py --decisions D.parquet --domain ashare --strategy X --check --roundtrip
    python 决策转订单.py --sweep "E:\A-data\报告\回测" [--limit N] [--json]

退出码：0 通过 / 1 判据失败 / 2 用法错 / 3 内部错。
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
from pathlib import Path
from typing import Any

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

import duckdb  # noqa: E402
import pandas as pd  # noqa: E402

HERE = Path(__file__).resolve().parent
EDGE_DOMAINS = ("ashare", "etf")
DIRECTIONAL_DOMAINS = ("crypto", "fut")

#: 引擎真正消费的 action（`input.rs::Store::decisions` 的 `WHERE action IN ('buy','sell')`）
ORDER_ACTIONS = ("buy", "sell")
#: 参与往返对拍的列 = 引擎**真正消费**的列（input.rs::Decision + engine_fut::FutDecision）
#: + `note`（映射进 `tag` 且可还原）。缺列一律按 null 参与比较。
ROUNDTRIP_COLS = ("ts_code", "time", "action", "qty", "frac", "weight", "prio",
                  "reduce_only", "step", "note")
#: 明确**不参与**对拍、但会被记录的列（派生信息，引擎不读）
DROPPED_COLS = ("signal",)


def _load_validator() -> Any:
    """同目录导入 `契约校验.py`（中文文件名 ⇒ 只能走 importlib）。"""
    p = HERE / "契约校验.py"
    spec = importlib.util.spec_from_file_location("adata_contract_validator", p)
    if spec is None or spec.loader is None:
        raise SystemExit(f"internal: 无法加载校验器 {p}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_V = _load_validator()


# --------------------------------------------------------------------- 域判定
def infer_domain(run_dir: str | os.PathLike) -> tuple[str, str]:
    """从 run.json 推断域。**判不出就报错**（fail-closed，不瞎猜）。

    返回 `(domain, 依据)`。规则（2026-10-19 实测 `报告\\回测` 全量 2245 个 run.json）：
      · `bars` 名含 `.crypto.` ⇒ crypto；含 `.fut.` ⇒ fut；
      · 其余 ⇒ A 股/ETF 二选一，用策略名前缀 `etf_` 区分（两者同为 `edge` 语义，
        不影响契约校验通过性，但 `domain` 字段要准确）。
    """
    run_dir = Path(run_dir)
    rj = run_dir / "run.json"
    if not rj.exists():
        raise ValueError(f"缺少 run.json：{rj}")
    try:
        meta = json.loads(rj.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise ValueError(f"run.json 不是合法 JSON：{rj}: {e}") from e
    bars = str(meta.get("bars") or "")
    strat = str(meta.get("strategy") or "")
    stem = strat[:-3] if strat.endswith(".py") else strat
    if ".crypto." in bars:
        return "crypto", f"bars={bars}"
    if ".fut." in bars:
        return "fut", f"bars={bars}"
    if not bars:
        raise ValueError(f"run.json 没有 bars 字段，无法判域：{rj}")
    return ("etf" if stem.startswith("etf_") else "ashare"), f"bars={bars}"


# ------------------------------------------------------------------- 前向映射
def _is_na(v: Any) -> bool:
    """None / NaN / NaT / pandas.NA 一律算"未给"（pandas 可空整型给的是 `pd.NA`）。"""
    if v is None:
        return True
    try:
        r = pd.isna(v)
    except (TypeError, ValueError):
        return False
    return bool(r) if isinstance(r, bool) else False


def _get(row: Any, col: str) -> Any:
    """取列值：缺列/NA → None（契约用 null 表达"未给"）。"""
    if col not in row:
        return None
    v = row[col]
    return None if _is_na(v) else v


def decisions_to_intents(df: pd.DataFrame, *, domain: str, strategy_id: str,
                         phase: str | None = None) -> tuple[list[dict[str, Any]], int]:
    """decisions 表 → OrderIntent 列表（顺序保持，不重排 —— 顺序也是信息）。

    🔴 **`action='hold'` 行被过滤**（2026-10-19 全量对拍发现）：加密单遍路径的
    `allow_short` 分支会落 `hold` 行（`runner.py:248-307`），但引擎的
    `Store::decisions` 只读 `WHERE action IN ('buy','sell')`（`input.rs:349`）——
    hold 是**状态标注不是订单**，映射成 OrderIntent 会被契约正确地拒掉。
    返回 `(intents, filtered_rows)`，过滤数**显式回报**（不静默丢）。
    """
    if domain not in EDGE_DOMAINS + DIRECTIONAL_DOMAINS:
        raise ValueError(f"未知域 {domain!r}")
    intent_kind = "edge" if domain in EDGE_DOMAINS else "target"
    out: list[dict[str, Any]] = []
    filtered = 0
    seq = 0
    # 🔴 用 `to_dict("records")` 而不是 `iterrows()`：后者每行构造一个 Series，
    #    在 2245 个 run / 数十万行上实测慢一个数量级（全量扫描曾因此超时 30 分钟）。
    for r in df.to_dict("records"):
        action = str(_get(r, "action"))
        if action not in ORDER_ACTIONS:
            filtered += 1
            continue
        oi: dict[str, Any] = {
            "schema": 1,
            "strategy_id": strategy_id,
            "domain": domain,
            "decision_ts": str(_get(r, "time")),
            "ts_code": str(_get(r, "ts_code")),
            "side": action,
            "intent": intent_kind,
        }
        if phase:
            oi["phase"] = phase
        for src, dst in (("qty", "qty"), ("frac", "frac"), ("weight", "weight"),
                         ("prio", "prio"), ("step", "step")):
            v = _get(r, src)
            if v is not None:
                oi[dst] = float(v) if dst in ("frac", "weight", "prio") else v
        ro = _get(r, "reduce_only")
        if ro is not None:
            oi["reduce_only"] = bool(ro)
        tag = _get(r, "note")
        if tag is not None:
            oi["tag"] = str(tag)
        oi["seq"] = seq
        seq += 1
        out.append(oi)
    return out, filtered


# ------------------------------------------------------------------- 反向映射
def intents_to_decisions(intents: list[dict[str, Any]]) -> pd.DataFrame:
    """OrderIntent 列表 → decisions 表（只还原引擎消费列 + note）。"""
    rows = []
    for oi in intents:
        rows.append({
            "ts_code": oi["ts_code"],
            "time": oi["decision_ts"],
            "action": oi["side"],
            "qty": oi.get("qty"),
            "frac": oi.get("frac"),
            "weight": oi.get("weight"),
            "prio": oi.get("prio"),
            "reduce_only": oi.get("reduce_only"),
            "step": oi.get("step"),
            "note": oi.get("tag"),
        })
    return pd.DataFrame(rows, columns=list(ROUNDTRIP_COLS))


# --------------------------------------------------------------------- 对拍
def _norm(v: Any) -> Any:
    """比较前归一：NA/None 统一成 None；数值统一 float（int 1000 与 1000.0 视为同值）。"""
    if _is_na(v):
        return None
    if isinstance(v, bool):
        return bool(v)
    if isinstance(v, (int, float)):
        return float(v)
    return str(v)


def _col_as_object(df: pd.DataFrame, col: str, n: int) -> pd.Series:
    """取列并统一成 object（NA→None）；缺列返回全 None 列。"""
    if col in df.columns:
        s = df[col]
        return s.astype(object).where(s.notna(), None)
    return pd.Series([None] * n, dtype=object)


def roundtrip_diff(orig: pd.DataFrame, back: pd.DataFrame) -> list[str]:
    """逐值比较 9 列；返回差异描述（空 = 逐位等价）。

    快路径：`Series.equals` 全等即跳过（C 实现）；只在不等时才逐元素定位差异。
    慢路径的下标只取前 10 处，避免异常数据把内存拖爆。
    """
    if len(orig) != len(back):
        return [f"行数不等：原 {len(orig)} vs 往返 {len(back)}"]
    diffs: list[str] = []
    for col in ROUNDTRIP_COLS:
        a = _col_as_object(orig, col, len(orig))
        b = _col_as_object(back, col, len(back))
        # int 1000 与 float 1000.0 语义同值 ⇒ equals 前先做一次"数值归一"快判
        if a.equals(b):
            continue
        av, bv = a.to_numpy(dtype=object), b.to_numpy(dtype=object)
        hit = 0
        for i in range(len(av)):
            x, y = _norm(av[i]), _norm(bv[i])
            if x != y:
                diffs.append(f"第 {i} 行 {col}: 原 {x!r} vs 往返 {y!r}")
                hit += 1
                if hit >= 10:
                    break
        if hit >= 10:
            diffs.append("…（差异过多，已截断）")
            break
    return diffs


def check_decisions(path: str | os.PathLike, *, domain: str, strategy_id: str,
                    phase: str | None = None) -> dict[str, Any]:
    """对单个 decisions 文件跑「映射 → 校验 → 往返对拍」，返回结果字典。"""
    path = Path(path)
    con = duckdb.connect()
    con.execute("SET threads=2; SET memory_limit='2GB'")
    df = con.execute(f"SELECT * FROM read_parquet('{str(path).replace(chr(39), chr(39)*2)}')").df()
    con.close()
    intents, filtered = decisions_to_intents(
        df, domain=domain, strategy_id=strategy_id, phase=phase)
    ok_n, errs = _V.validate_many("order_intent", intents)
    # 往返对拍只针对**引擎会消费的行**（hold 等非订单行不参与 —— 它们在映射时已被过滤，
    # 引擎的 `WHERE action IN ('buy','sell')` 同样不读它们）
    orders_df = df[df["action"].astype(str).isin(ORDER_ACTIONS)].reset_index(drop=True)
    back = intents_to_decisions(intents)
    diffs = roundtrip_diff(orders_df, back)
    dropped = [c for c in DROPPED_COLS if c in df.columns]
    return {
        "path": str(path),
        "rows": int(len(df)),
        "orders": int(len(orders_df)),
        "filtered_rows": int(filtered),
        "domain": domain,
        "contract_passed": ok_n,
        "contract_errors": errs[:10],
        "roundtrip_diffs": diffs,
        "dropped_cols": dropped,
        "src_cols": list(df.columns),
        "ok": (not errs) and (not diffs),
    }


# ------------------------------------------------------------------ 全量扫描
def _pick_files(root: Path, per_strategy_latest: int | None = None) -> list[Path]:
    """收集 decisions_final.parquet；可只取每策略最新的 N 个（快判据档）。"""
    files = sorted(root.glob("**/decisions_final.parquet"))
    if not per_strategy_latest:
        return files
    by: dict[str, list[Path]] = {}
    for p in files:
        try:
            strat = p.relative_to(root).parts[0]
        except ValueError:
            strat = "?"
        by.setdefault(strat, []).append(p)
    out: list[Path] = []
    for k in sorted(by):
        # run 目录名形如 `20261016_161659_...`：字典序即时间序
        out.extend(sorted(by[k], key=lambda x: x.parent.name, reverse=True)[:per_strategy_latest])
    return out


def sweep(root: str | os.PathLike, limit: int | None = None, verbose: bool = False,
          per_strategy_latest: int | None = None) -> dict[str, Any]:
    """遍历产物区的所有 `decisions_final.parquet`，逐 run 判域 → 映射 → 校验 → 对拍。"""
    root = Path(root)
    files = _pick_files(root, per_strategy_latest)
    if limit:
        files = files[:limit]
    total = len(files)
    failed: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    by_domain: dict[str, int] = {}
    rows_total = 0
    for i, p in enumerate(files, 1):
        try:
            dom, why = infer_domain(p.parent)
        except ValueError as e:
            skipped.append({"path": str(p), "reason": str(e)})
            continue
        by_domain[dom] = by_domain.get(dom, 0) + 1
        try:
            r = check_decisions(p, domain=dom, strategy_id=p.parent.parent.name)
        except Exception as e:  # noqa: BLE001 —— 单个 run 失败不中断全局扫描
            failed.append({"path": str(p), "domain": dom, "error": f"{type(e).__name__}: {e}"})
            continue
        rows_total += r["rows"]
        if not r["ok"]:
            failed.append(r)
        if verbose and i % 200 == 0:
            print(f"  … 已扫 {i}/{total}", flush=True)
    return {
        "root": str(root), "files": total, "scanned": total - len(skipped),
        "skipped": len(skipped), "failed": len(failed), "rows": rows_total,
        "by_domain": by_domain,
        "failures": failed[:20], "skips": skipped[:10],
    }


# --------------------------------------------------------------------- 自检
def _mk_df(rows: list[dict[str, Any]]) -> pd.DataFrame:
    return pd.DataFrame(rows)


def self_test() -> int:
    """内建正负例：证明"能变红"（有损映射 / 域错配 / 越界值必须被抓住）。"""
    good = _mk_df([
        {"ts_code": "600000.SH", "time": "2024-01-02", "action": "buy",
         "qty": 1000, "frac": None, "prio": None, "note": ""},
        {"ts_code": "600000.SH", "time": "2024-01-05", "action": "sell",
         "qty": None, "frac": None, "prio": None, "note": "mgr:stop"},
    ])
    bad: list[str] = []

    # ① 正常往返必须逐位等价
    intents, _n = decisions_to_intents(good, domain="ashare", strategy_id="t")
    if _V.validate_many("order_intent", intents)[1]:
        bad.append("正例被契约校验拒了")
    if roundtrip_diff(good, intents_to_decisions(intents)):
        bad.append("正例往返出现差异")

    # ①b `hold` 行必须被过滤掉（引擎不消费），且过滤数可见
    with_hold = pd.concat([good, _mk_df([{"ts_code": "600000.SH", "time": "2024-01-06",
                                          "action": "hold", "qty": None, "frac": None,
                                          "prio": None, "note": ""}])], ignore_index=True)
    hi, hf = decisions_to_intents(with_hold, domain="ashare", strategy_id="t")
    if len(hi) != 2 or hf != 1:
        bad.append(f"hold 行过滤不正确（intents={len(hi)} filtered={hf}）")
    if _V.validate_many("order_intent", hi)[1]:
        bad.append("含 hold 的批次映射后被契约校验拒了")

    # ② 有损映射必须被抓（人为丢 qty）
    broken = [dict(o) for o in intents]
    broken[0].pop("qty")
    if not roundtrip_diff(good, intents_to_decisions(broken)):
        bad.append("丢字段未被往返对拍抓住（判据失效）")

    # ③ 域语义由映射器按 domain 推导，且结果必须自洽（校验器抓的是 domain↔intent 错配，
    #    而不是"这条决策原本属于哪个域"——后者从数据本身无法判定，不能假装能判）
    crypto, _n = decisions_to_intents(good, domain="crypto", strategy_id="t")
    if any(o["intent"] != "target" for o in crypto):
        bad.append("加密域映射未把 intent 设为 target")
    if _V.validate_many("order_intent", crypto)[1]:
        bad.append("加密域映射结果被契约校验拒了（intent 与 domain 不自洽）")
    if _V.validate_many("order_intent", [dict(crypto[0], intent="edge")])[1] == []:
        bad.append("domain↔intent 错配未被契约校验抓住")

    # ④ 期货 step 必须被保留
    fut = _mk_df([{"ts_code": "MA0.CZCE", "time": "2024-01-02 15:00:00", "action": "sell",
                   "qty": 2, "frac": None, "prio": None, "reduce_only": True, "step": 0, "note": ""}])
    fi, _n = decisions_to_intents(fut, domain="fut", strategy_id="t")
    if fi[0].get("step") != 0 or fi[0].get("reduce_only") is not True:
        bad.append("期货 step/reduce_only 未被映射保留")
    if roundtrip_diff(fut, intents_to_decisions(fi)):
        bad.append("期货往返出现差异")

    # ⑤ 域判定 fail-closed：没有 run.json 必须报错
    try:
        infer_domain(Path(os.environ.get("TEMP", ".")) / "_no_such_run_dir_adata")
        bad.append("缺 run.json 时未报错（fail-closed 失效）")
    except ValueError:
        pass

    if bad:
        for b in bad:
            print(f"  ✗ {b}")
        print(f"自检失败：{len(bad)} 项")
        return 1
    print("自检通过：5 组（往返等价 / 有损被抓 / 域错配被抓 / 期货专属列保留 / 判域 fail-closed）")
    return 0


# --------------------------------------------------------------------- CLI
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="P1 决策→OrderIntent 等价映射与对拍")
    ap.add_argument("--decisions", help="单个 decisions_final.parquet")
    ap.add_argument("--domain", choices=EDGE_DOMAINS + DIRECTIONAL_DOMAINS, help="域（不给则从同级 run.json 推断）")
    ap.add_argument("--strategy", default="", help="策略 id（缺省取 run 目录名）")
    ap.add_argument("--out", help="输出 OrderIntent JSONL")
    ap.add_argument("--check", action="store_true", help="跑契约校验")
    ap.add_argument("--roundtrip", action="store_true", help="跑往返逐位对拍")
    ap.add_argument("--sweep", help="遍历产物区全部 decisions_final.parquet")
    ap.add_argument("--limit", type=int, default=0, help="--sweep 时只扫前 N 个（调试用）")
    ap.add_argument("--per-strategy-latest", type=int, default=0,
                    help="--sweep 时每策略只取最新 N 个 run（快判据档；0 = 全量）")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    if a.self_test:
        return self_test()

    if a.sweep:
        res = sweep(a.sweep, limit=a.limit or None, verbose=a.verbose,
                    per_strategy_latest=a.per_strategy_latest or None)
        if a.json:
            print(json.dumps({"schema": 1, "ok": res["failed"] == 0, **res}, ensure_ascii=False))
        if res["failed"]:
            for f in res["failures"][:5]:
                print(f"  ✗ {f.get('path')}: 契约错误 {f.get('contract_errors')} "
                      f"对拍差异 {f.get('roundtrip_diffs')} {f.get('error', '')}", file=sys.stderr)
            print(f"全量对拍失败：{res['failed']}/{res['scanned']} 个 run 不过"
                  f"（跳过 {res['skipped']} 个：缺 run.json）", file=sys.stderr)
            return 1
        if not a.json:
            print(f"全量对拍通过：{res['scanned']} 个 run / {res['rows']} 行决策，"
                  f"契约校验 + 往返逐位等价全过（按域 {res['by_domain']}；"
                  f"跳过 {res['skipped']} 个缺 run.json 的目录）")
        return 0

    if not a.decisions:
        ap.error("需要 --decisions 或 --sweep（或 --self-test）")

    dp = Path(a.decisions)
    if a.domain:
        dom, why = a.domain, "显式指定"
    else:
        dom, why = infer_domain(dp.parent)
    sid = a.strategy or dp.parent.parent.name
    res = check_decisions(dp, domain=dom, strategy_id=sid)
    res["domain_basis"] = why
    if a.out:
        intents_path = Path(a.out)
        con = duckdb.connect()
        df = con.execute(f"SELECT * FROM read_parquet('{str(dp).replace(chr(39), chr(39)*2)}')").df()
        con.close()
        intents, filtered = decisions_to_intents(df, domain=dom, strategy_id=sid)
        intents_path.write_text(
            "\n".join(json.dumps(o, ensure_ascii=False) for o in intents), encoding="utf-8")
        res["out"] = str(intents_path)
    if a.json:
        print(json.dumps({"schema": 1, "ok": res["ok"], **res}, ensure_ascii=False))
    if not res["ok"]:
        for e in res["contract_errors"]:
            print(f"  ✗ 契约：{e}", file=sys.stderr)
        for d in res["roundtrip_diffs"]:
            print(f"  ✗ 对拍：{d}", file=sys.stderr)
        print(f"失败：{dp}（{res['rows']} 行，域 {dom} via {why}）", file=sys.stderr)
        return 1
    if not a.json:
        print(f"通过：{dp}（{res['rows']} 行，域 {dom} via {why}）"
              f"；丢弃列 {res['dropped_cols'] or '无'}")
        if res["out"]:
            print(f"OrderIntent 已写：{res['out']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
