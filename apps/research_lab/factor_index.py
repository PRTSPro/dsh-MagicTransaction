"""因子索引：把历次挖掘（窄循环 / RD 骨架）产出的因子收成一张可检索的台账。

## 为什么需要它（2026-11-26 老板问「过往因子怎么找」）

在那之前，唯一的找法是**遍历工作区目录** `工作区/研究工场/runs/<run>/factor_r*.py`：
33 个 run、260 个因子文件，没有跨 run 的名字/读数索引，也没有"这个机制是不是挖过"
的统一答案 —— 于是同一族机制被反复重挖（`_fb_audit.py` 实测跨 run 重复机制名 10/161）。

本模块把每个 run 的 `rounds.jsonl`（机器可读，含 factors[] 的读数与闸）与 `factor_r*.py`
文件合成 **一份 JSONL 台账** `工作区/研究工场/factor_index.jsonl`，并提供查询：

    python apps/research_lab/factor_index.py rebuild            # 重建台账
    python apps/research_lab/factor_index.py stats              # 规模/覆盖率
    python apps/research_lab/factor_index.py top --n 15         # 按纯价格腿排序
    python apps/research_lab/factor_index.py grep 动量          # 机制/假设/因子名里搜
    python apps/research_lab/factor_index.py show <因子名|路径>  # 单条全部读数
    python apps/research_lab/factor_index.py list --kind rd --since 20261126

口径（写死，别改语义）：
- **读数是历史现场**：台账里 `metric` 与 `metrics` 都是当时那次 run 的评价结果，**不重算**
  （重算会换面板/换频率/换闸，等于伪造历史）。要重算请拿 `path` 自己跑 `eval_core`。
- `sha256` 是因子文件的**字节指纹**：文件被改过就能看出来（`verify` 子命令核）。
- 排序缺省用 `price_net_ann`（纯价格腿年化，剔除资金费）—— 老板 2026-11-26 的口径；
  该字段缺失（老 run 没有逐回合统计）时该条排在最后并标 `—`。
- 台账是**派生数据**，可随时 `rebuild`；`.gitignore` 已经忽略 `工作区/`，不进版本库。
  唯一真相永远是各 run 目录本身的 `rounds.jsonl` + 因子文件。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "v2"))
from 路径 import ROOT  # noqa: E402  跨盘一致性 D1：不许在消费点写死盘符
RUNS = ROOT / "工作区" / "研究工场" / "runs"
INDEX = ROOT / "工作区" / "研究工场" / "factor_index.jsonl"

# 读数键（rounds.jsonl 的 metrics 用的是中文键；缺就记 None，不编数）
K_NET = "净年化"
K_PRICE = "纯价格腿年化(dev)"
K_TURN = "换手/天"
K_PAYOFF = "盈亏比(纯价格腿)"
K_WIN = "胜率(纯价格腿)"
K_RT = "回合数"
K_SCORE = "评分(score)"
K_MDD = "MDD(可交易,dev)"
K_SHARPE = "夏普(可交易,dev)"


@dataclass
class Rec:
    """一条因子台账记录（一条 = 一个因子文件在某次 run 里的那次评价）。"""

    run: str
    run_kind: str
    round: int | None
    factor: str
    path: str
    hypothesis: str = ""
    mechanism: str = ""
    side: str = ""
    objective: str = ""
    parent: str = ""
    ok: bool | None = None
    dup_of: str = ""
    dup_corr: float | None = None
    metric: float | None = None
    net_ann: float | None = None
    price_net_ann: float | None = None
    turnover_per_day: float | None = None
    payoff_price: float | None = None
    win_rate_price: float | None = None
    rt_n: int | None = None
    score: float | None = None
    mdd: float | None = None
    sharpe: float | None = None
    gates_pass: int | None = None
    gates_total: int | None = None
    gates_fail: list[str] = field(default_factory=list)
    sha256: str = ""
    bytes: int | None = None
    mtime: float | None = None
    source: str = "rounds"  # rounds|file（file = 只有文件、没有评价记录，例如 dry-run）
    ts: str = ""

    def sort_key(self) -> tuple:
        v = self.price_net_ann
        return (0, v) if isinstance(v, (int, float)) else (1, 0.0)


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _num(d: dict, k: str) -> float | None:
    v = d.get(k)
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _rel(p: Path) -> str:
    try:
        return p.relative_to(ROOT).as_posix()
    except ValueError:
        return p.as_posix()


def _gates(g: dict | None) -> tuple[int | None, int | None, list[str]]:
    if not isinstance(g, dict) or not g:
        return None, None, []
    fail = [k for k, v in g.items() if not v]
    return len(g) - len(fail), len(g), fail


def build(runs: Path = RUNS, *, keep_sha: bool = True) -> list[Rec]:
    """扫所有 run 目录，产出记录列表（纯函数式：不写盘，调用方决定）。

    两套 `rounds.jsonl` 格式都要认（历史现场不能改写）：
    - **新格式**（RD 骨架 / 做法 B，2026-11-26 起）：一轮多条 `factors[]`，每条带 `path`。
    - **旧格式**（窄循环，一轮只记最好那一条）：顶层 `metrics`/`gates`/`hyp_idx`，没有 `path`；
      文件按 `factor_r{round}_h{hyp_idx+1}.py` 推出，推不出就留空（不猜）。
    """
    out: list[Rec] = []
    if not runs.exists():
        return out
    for d in sorted(p for p in runs.iterdir() if p.is_dir()):
        kind = "rd" if d.name.startswith("rd-") else ("narrow" if d.name.startswith("narrow-") else "other")
        seen_paths: set[str] = set()
        rj = d / "rounds.jsonl"
        if rj.exists():
            for line in rj.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue  # 半行（进程被杀）不致命：文件级记录仍会被补进来
                for rec in _recs_from_row(d, kind, row):
                    if rec.path and (ROOT / rec.path).exists():
                        fp = ROOT / rec.path
                        rec.bytes = fp.stat().st_size
                        rec.mtime = fp.stat().st_mtime
                        rec.sha256 = _sha256(fp) if keep_sha else ""
                        seen_paths.add(rec.path)
                    out.append(rec)
        # 兜底：run 目录里存在、但 rounds.jsonl 没记到的因子（dry-run / 半途被杀 / 非最优的两个）
        for fp in sorted(d.glob("factor_r*.py")):
            rel = _rel(fp)
            if rel in seen_paths:
                continue
            out.append(Rec(
                run=d.name, run_kind=kind, round=_round_of(fp.stem), factor=fp.stem,
                path=rel, bytes=fp.stat().st_size, mtime=fp.stat().st_mtime,
                sha256=_sha256(fp) if keep_sha else "", source="file",
            ))
    return out


def _recs_from_row(d: Path, kind: str, row: dict) -> list[Rec]:
    """把一行 `rounds.jsonl` 变成 1..N 条记录（兼容新/旧两种格式）。"""
    hyp = row.get("hyp") or {}
    base = dict(
        run=d.name, run_kind=kind, round=row.get("round"),
        hypothesis=str(hyp.get("hypothesis") or ""),
        mechanism=str(hyp.get("mechanism") or ""),
        side=str(row.get("side") or hyp.get("side") or ""),
        objective=str(row.get("objective") or ""),
        parent=str(hyp.get("parent") or ""),
        ts=str(row.get("ts") or ""),
    )
    facs = row.get("factors")
    if isinstance(facs, list) and facs:
        recs = []
        for f in facs:
            if not isinstance(f, dict):
                continue
            met = f.get("metrics") or {}
            gp, gt, gf = _gates(f.get("gates") if isinstance(f.get("gates"), dict) else None)
            p = ROOT / str(f.get("path") or "")
            b2 = dict(base)
            b2["mechanism"] = str(f.get("mechanism") or base["mechanism"])
            recs.append(Rec(
                **b2,
                factor=str(f.get("factor") or p.stem),
                path=_rel(p) if f.get("path") else "",
                ok=f.get("ok"),
                dup_of=str(f.get("dup_of") or ""),
                dup_corr=_num(f, "dup_corr"),
                metric=_num(f, "metric"),
                net_ann=_num(met, K_NET) if K_NET in met else _num(met, "净年化(可交易,dev)"),
                price_net_ann=_num(met, K_PRICE),
                turnover_per_day=_num(met, K_TURN),
                payoff_price=_num(met, K_PAYOFF),
                win_rate_price=_num(met, K_WIN),
                rt_n=int(met[K_RT]) if isinstance(met.get(K_RT), (int, float)) else None,
                score=_num(met, K_SCORE),
                mdd=_num(met, K_MDD),
                sharpe=_num(met, K_SHARPE),
                gates_pass=gp, gates_total=gt, gates_fail=gf,
            ))
        return recs

    met = row.get("metrics") or {}
    gp, gt, gf = _gates(row.get("gates") if isinstance(row.get("gates"), dict) else None)
    rnd = row.get("round")
    hi = row.get("hyp_idx")
    path = ""
    name = f"factor_r{rnd}" if rnd is not None else "factor"
    if rnd is not None and isinstance(hi, (int, float)):
        cand = d / f"factor_r{int(rnd)}_h{int(hi) + 1}.py"
        if cand.exists():
            path = _rel(cand)
            name = cand.stem
    excess = met.get("超额(同池,dev)")
    return [Rec(
        **base, factor=name, path=path,
        ok=row.get("ok"), metric=_num(met, "超额(同池,dev)"),
        net_ann=_num(met, "净年化(可交易,dev)"),
        price_net_ann=_num(met, K_PRICE),
        turnover_per_day=_num(met, K_TURN),
        payoff_price=_num(met, K_PAYOFF), win_rate_price=_num(met, K_WIN),
        rt_n=int(met[K_RT]) if isinstance(met.get(K_RT), (int, float)) else None,
        score=_num(met, K_SCORE), mdd=_num(met, K_MDD), sharpe=_num(met, K_SHARPE),
        gates_pass=gp, gates_total=gt, gates_fail=gf,
    ) if excess is not None or met else Rec(**base, factor=name, path=path)]


def _round_of(stem: str) -> int | None:
    """`factor_r3_h2_xxx` ⇒ 3；认不出 ⇒ None（不猜）。"""
    parts = stem.split("_")
    if len(parts) >= 2 and parts[0] == "factor" and parts[1].startswith("r") and parts[1][1:].isdigit():
        return int(parts[1][1:])
    return None


def write_index(recs: list[Rec], out: Path = INDEX) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(out.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as f:
        for r in recs:
            f.write(json.dumps(asdict(r), ensure_ascii=False) + "\n")
    tmp.replace(out)
    return out


def load_index(path: Path = INDEX) -> list[Rec]:
    if not path.exists():
        raise SystemExit(f"台账不存在：{path}（先跑 `factor_index.py rebuild`）")
    recs = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            d = json.loads(line)
            recs.append(Rec(**{k: v for k, v in d.items() if k in Rec.__dataclass_fields__}))
    return recs


# ---------------- 查询 ----------------

def query(recs: list[Rec], *, grep: str | None = None, kind: str | None = None,
          since: str | None = None, only_ok: bool = False,
          min_price: float | None = None, min_payoff: float | None = None,
          min_win: float | None = None, sort_by: str = "price") -> list[Rec]:
    sel = list(recs)
    if kind:
        sel = [r for r in sel if r.run_kind == kind]
    if since:
        # run 名自带 YYYYMMDD-HHMMSS（narrow-/rd- 前缀），直接比字符串前缀
        sel = [r for r in sel if r.run.split("-", 1)[-1][:len(since)] >= since]
    if grep:
        g = grep.lower()
        sel = [r for r in sel if g in (r.factor + " " + r.mechanism + " " + r.hypothesis + " " + r.path).lower()]
    if only_ok:
        sel = [r for r in sel if r.ok is not False]
    if min_price is not None:
        sel = [r for r in sel if (r.price_net_ann or -9e9) >= min_price]
    if min_payoff is not None:
        sel = [r for r in sel if (r.payoff_price or 0) >= min_payoff]
    if min_win is not None:
        sel = [r for r in sel if (r.win_rate_price or 0) >= min_win]
    keys = {
        "price": lambda r: (r.price_net_ann if r.price_net_ann is not None else float("-inf")),
        "net": lambda r: (r.net_ann if r.net_ann is not None else float("-inf")),
        "score": lambda r: (r.score if r.score is not None else float("-inf")),
        "payoff": lambda r: (r.payoff_price if r.payoff_price is not None else float("-inf")),
        "win": lambda r: (r.win_rate_price if r.win_rate_price is not None else float("-inf")),
        "turnover": lambda r: ((0, -(r.turnover_per_day or 9e9))),
        "run": lambda r: (r.run, r.round or 0, r.factor),
    }
    if sort_by not in keys:
        raise SystemExit(f"未知排序键 {sort_by}（可选 {', '.join(keys)}）")
    return sorted(sel, key=keys[sort_by], reverse=sort_by != "run")


def _pct(x: float | None) -> str:
    return "—" if x is None else f"{x * 100:+.2f}%"


def _f(x: float | None, nd: int = 3) -> str:
    return "—" if x is None else f"{x:.{nd}f}"


def _row(r: Rec) -> str:
    g = "—" if r.gates_total is None else f"{r.gates_pass}/{r.gates_total}"
    return (f"{r.run:<26} R{str(r.round or '-'):<3} {r.factor[:34]:<34} "
            f"价格腿 {_pct(r.price_net_ann):>9} 换手 {_f(r.turnover_per_day, 2):>4} "
            f"盈亏比 {_f(r.payoff_price, 2):>4} 胜率 {_f(r.win_rate_price, 3):>5} 闸 {g:>5}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="研究工场因子台账（盘点历次挖掘产出的因子）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("rebuild", help="重建台账（扫所有 run 的 rounds.jsonl + 因子文件）")
    b.add_argument("--out", default=str(INDEX))
    b.add_argument("--no-sha", action="store_true", help="不算 sha256（大库快一些，但失去改动检测）")

    s = sub.add_parser("stats", help="规模与覆盖率")
    s.add_argument("--index", default=str(INDEX))

    t = sub.add_parser("top", help="按读数排序取前 N")
    t.add_argument("--n", type=int, default=15)
    t.add_argument("--by", default="price", choices=("price", "net", "score", "payoff", "win", "turnover"))
    t.add_argument("--kind", choices=("rd", "narrow", "other"))
    t.add_argument("--index", default=str(INDEX))

    g = sub.add_parser("grep", help="在因子名/机制/假设里搜关键词")
    g.add_argument("kw")
    g.add_argument("--n", type=int, default=30)
    g.add_argument("--index", default=str(INDEX))

    l = sub.add_parser("list", help="列表（可过滤）")
    l.add_argument("--kind", choices=("rd", "narrow", "other"))
    l.add_argument("--since", help="run 名的日期前缀，如 20261126")
    l.add_argument("--min-price", type=float)
    l.add_argument("--min-payoff", type=float)
    l.add_argument("--min-win", type=float)
    l.add_argument("--by", default="price", choices=("price", "net", "score", "payoff", "win", "turnover", "run"))
    l.add_argument("--n", type=int, default=40)
    l.add_argument("--index", default=str(INDEX))

    sh = sub.add_parser("show", help="看单条（因子名或路径片段）")
    sh.add_argument("q")
    sh.add_argument("--index", default=str(INDEX))

    v = sub.add_parser("verify", help="核对磁盘文件与台账 sha256（查谁手改过因子）")
    v.add_argument("--index", default=str(INDEX))

    a = ap.parse_args(argv)

    if a.cmd == "rebuild":
        recs = build(keep_sha=not a.no_sha)
        p = write_index(recs, Path(a.out))
        n_eval = sum(1 for r in recs if r.source == "rounds")
        print(f"✓ 台账 {p}：{len(recs)} 条（有评价 {n_eval} / 仅文件 {len(recs) - n_eval}），"
              f"run {len({r.run for r in recs})} 个")
        return 0

    recs = load_index(Path(getattr(a, "index", INDEX)))

    if a.cmd == "stats":
        runs = {r.run for r in recs}
        kinds: dict[str, int] = {}
        for r in recs:
            kinds[r.run_kind] = kinds.get(r.run_kind, 0) + 1
        have_price = sum(1 for r in recs if r.price_net_ann is not None)
        hit_pay = sum(1 for r in recs if (r.payoff_price or 0) >= 1.5 and (r.win_rate_price or 0) >= 0.6)
        print(f"run {len(runs)} 个 / 因子 {len(recs)} 条（{kinds}）")
        print(f"有纯价格腿读数 {have_price} 条（{(have_price / max(len(recs), 1)):.0%}）；"
              f"同时过「盈亏比≥1.5 且 胜率≥60%」{hit_pay} 条")
        best = query(recs, sort_by="price")[:3]
        if best:
            print("按纯价格腿 Top3：")
            for r in best:
                print("  " + _row(r))
        return 0

    if a.cmd == "top":
        sel = query(recs, kind=a.kind, sort_by=a.by)[: a.n]
        for r in sel:
            print(_row(r))
        return 0

    if a.cmd == "grep":
        sel = query(recs, grep=a.kw)[: a.n]
        print(f"命中 {len(sel)} 条（关键词 {a.kw!r}）")
        for r in sel:
            print("  " + _row(r))
        return 0 if sel else 1

    if a.cmd == "list":
        sel = query(recs, kind=a.kind, since=a.since, min_price=a.min_price,
                    min_payoff=a.min_payoff, min_win=a.min_win, sort_by=a.by)[: a.n]
        print(f"{'run':<26} {'轮':<4} {'因子':<34} 读数")
        for r in sel:
            print(_row(r))
        print(f"— 共 {len(sel)} 条（台账 {len(recs)} 条）")
        return 0

    if a.cmd == "show":
        hit = [r for r in recs if a.q in r.factor or a.q in r.path]
        if not hit:
            print(f"没找到：{a.q}")
            return 1
        for r in hit:
            print(json.dumps(asdict(r), ensure_ascii=False, indent=2))
        return 0

    if a.cmd == "verify":
        bad = []
        for r in recs:
            if not r.path or not r.sha256:
                continue
            p = ROOT / r.path
            if not p.exists():
                bad.append((r.run, r.factor, "文件不存在"))
            elif _sha256(p) != r.sha256:
                bad.append((r.run, r.factor, "sha256 变了（文件被改过）"))
        if bad:
            print(f"✗ {len(bad)} 条与台账不一致：")
            for run, fac, why in bad[:20]:
                print(f"  {run} {fac}：{why}")
            return 1
        print(f"✓ {len(recs)} 条全部与磁盘一致（sha256 未变）")
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
