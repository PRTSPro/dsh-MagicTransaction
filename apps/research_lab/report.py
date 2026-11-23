# -*- coding: utf-8 -*-
"""研究工场 · 报告生成（**宿主**跑，只读三份事实，不调 LLM）。

输入（都在 run 目录里）：
- `runner_metrics.jsonl`：runner 写的逐因子读数账本（唯一读数来源）
- `llm_calls.jsonl`：本地代理 shim 写的逐次调用账本（token / 额度 / 按量价）
- `git_ignore_folder/RD-Agent_workspace/*/factor.py`：模型写的因子实现（贴进报告便于复核）

输出：`报告.md` —— 判定分布、逐因子读数表、淘汰理由、源码片段、复现入口。

判定（**可从数字复核，不许"看着像"**）：
- 淘汰：|IC(dev)| < 0.02 或 IC_t(dev) < 3 或 days(dev) < 250 或 cov(dev) < 0.9
- 观察：过上述统计门槛，但 OOS 不同号，或 dev h5 净年化 ≤ 0
- 候选：过统计门槛 **且** OOS 同号且 |IC(oos)| ≥ 0.015 **且** dev h5 净年化 > 0
  （候选 ≠ 可上线：还要走 `strategy backtest` + `verdict` + 六级验证阶梯）

用法（宿主）：
    python apps\\research_lab\\cli.py report --run 工作区\\研究工场\\runs\\<ts>
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

IC_MIN = 0.02
IC_T_MIN = 3.0
MIN_DAYS = 250
MIN_COV = 0.9
OOS_IC_MIN = 0.015


def _load_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


def _f(v, pct: bool = False, nd: int = 4) -> str:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return "—"
    if x != x:
        return "—"
    return f"{x * 100:.2f}%" if pct else f"{x:.{nd}f}"


def classify(m: dict) -> tuple[str, str]:
    """→ (判定, 理由)。理由必须引用具体数字。"""
    ic = float(m.get("IC", float("nan")))
    ict = float(m.get("IC_t(dev)", float("nan")))
    days = int(m.get("days(dev)") or 0)
    cov = float(m.get("cov(dev)", 0) or 0)
    ic_oos = float(m.get("IC(oos)", float("nan")))
    net5 = float(m.get("LS_net_ann(dev,h5)", float("nan")))

    if days < MIN_DAYS:
        return "淘汰", f"dev 只有 {days} 天（<{MIN_DAYS}），样本不足"
    if cov < MIN_COV:
        return "淘汰", f"dev 覆盖面 {cov:.0%}（<{MIN_COV:.0%}），读数不可采信"
    if abs(ic) < IC_MIN:
        return "淘汰", f"|IC|={abs(ic):.4f} < {IC_MIN}"
    if ict < IC_T_MIN:
        return "淘汰", f"IC_t={ict:.2f} < {IC_T_MIN}"
    if ic_oos != ic_oos or (ic_oos > 0) != (ic > 0):
        return "观察", f"dev IC={ic:+.4f} 但 OOS IC={_f(ic_oos)} 不同号（外推失败）"
    if net5 <= 0:
        return "观察", f"h5 净年化 {net5:.2%} ≤ 0（成本吃完）"
    if abs(ic_oos) < OOS_IC_MIN:
        return "观察", f"OOS IC={ic_oos:+.4f} 同号但 < {OOS_IC_MIN}（弱）"
    return "候选", f"dev IC={ic:+.4f} / OOS IC={ic_oos:+.4f} 同号，h5 净年化 {net5:.2%}"


def build_report(run: Path) -> str:
    ledger = _load_jsonl(run / "runner_metrics.jsonl") or _load_jsonl(run / "runner_metrics.jsonl")
    if not ledger:
        cands = sorted(run.rglob("runner_metrics.jsonl"))
        ledger = _load_jsonl(cands[-1]) if cands else []
    calls = _load_jsonl(run / "llm_calls.jsonl")
    if not calls:
        cands = sorted(run.rglob("llm_calls.jsonl"))
        calls = _load_jsonl(cands[-1]) if cands else []

    rows = [r["metrics"] for r in ledger if r.get("metrics")]
    # 同名只留最后一条（后续轮次可能覆盖同名实现）
    seen: dict[str, dict] = {}
    for m in rows:
        seen[str(m.get("factor_name", "?"))] = m
    rows = list(seen.values())

    verdicts = {m["factor_name"]: classify(m) for m in rows}
    dist = Counter(v[0] for v in verdicts.values())

    L = []
    L.append("# 研究工场 · 一轮运行的读数报告\n")
    L.append(f"- run 目录：`{run}`")
    L.append(f"- 因子数：**{len(rows)}**；判定分布：" +
             "、".join(f"{k} {v}" for k, v in sorted(dist.items())) if dist else "")
    L.append("")

    # ---------------- 成本 ----------------
    if calls:
        ok = [c for c in calls if c.get("ok")]
        tin = sum(int((c.get("usage") or {}).get("prompt_tokens") or 0) for c in calls)
        tout = sum(int((c.get("usage") or {}).get("completion_tokens") or 0) for c in calls)
        reason = 0
        allow = cost = 0.0
        streams = 0
        for c in calls:
            u = c.get("usage") or {}
            oc = u.get("opencode") or {}
            allow += float(oc.get("allowance") or 0)
            cost += float(oc.get("list_cost") or 0)
            reason += int((u.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0)
            streams += 1 if c.get("stream") else 0
        L.append("## 1 成本与规模\n")
        L.append(f"| 调用 | 成功 | prompt | completion（其中 reasoning） | Go 额度 | 按量价 |")
        L.append(f"|--:|--:|--:|--:|--:|--:|")
        L.append(f"| {len(calls)} | {len(ok)} | {tin:,} | {tout:,}（{reason:,}） | "
                 f"{allow:.4f} | ${cost:.4f} |")
        L.append(f"\n流式调用 {streams}/{len(calls)}。额度单位见 `.agents\\docs\\研究工场.md` §6。\n")
    else:
        L.append("## 1 成本与规模\n\n⚠️ 没找到 `llm_calls.jsonl`，成本未知（不能写 0）。\n")

    # ---------------- 读数表 ----------------
    L.append("## 2 逐因子读数（dev 2021-01-01~2024-12-31 / oos 2025-01-01~2026-10-31）\n")
    L.append("| 因子 | 判定 | dev IC(h1) | IC_t | dev 毛 h1 | dev 净 h1 | dev 净 h5 | oos IC | 理由 |")
    L.append("|:--|:--|--:|--:|--:|--:|--:|--:|:--|")
    for m in sorted(rows, key=lambda x: -abs(float(x.get("IC", 0) or 0))):
        n = str(m.get("factor_name"))
        v, why = verdicts[n]
        L.append(
            f"| `{n}` | {v} | {_f(m.get('IC'))} | {_f(m.get('IC_t(dev)'), nd=2)} | "
            f"{_f(m.get('LS_gross_ann(dev,h1)'), pct=True)} | {_f(m.get('LS_net_ann(dev,h1)'), pct=True)} | "
            f"{_f(m.get('LS_net_ann(dev,h5)'), pct=True)} | {_f(m.get('IC(oos)'))} | {why} |"
        )
    L.append("")
    L.append("口径：日频横截面；标签 = t 日收盘建仓、t+h 收盘平仓；IC = 每日 Spearman；"
             "组合 = 因子五档等权多 Q5 空 Q1（总敞口 1.0）；成本 taker 5bp/边；"
             "h1 每日全换 ≈18%/年，h5 五天换 ≈3.6%/年（重叠口径，噪声大，不能单独当结论）。\n")

    # ---------------- 假设 ----------------
    hypos = [r.get("hypothesis") for r in ledger if r.get("hypothesis")]
    if hypos:
        L.append("## 3 模型给出的假设（原文）\n")
        for i, h in enumerate(dict.fromkeys(hypos), 1):
            L.append(f"**假设 {i}**\n\n```\n{h}\n```\n")

    # ---------------- 源码 ----------------
    srcs = sorted(run.rglob("RD-Agent_workspace/*/factor.py"))
    if srcs:
        L.append(f"## 4 因子实现源码（{len(srcs)} 份，节选）\n")
        for p in srcs[:8]:
            body = p.read_text(encoding="utf-8", errors="replace").strip().splitlines()
            L.append(f"<details><summary><code>{p.parent.name[:12]}…/factor.py</code>"
                     f"（{len(body)} 行）</summary>\n\n```python\n" + "\n".join(body[:45]) + "\n```\n</details>\n")

    # ---------------- 复现 ----------------
    L.append("## 5 复现入口\n")
    L.append("```powershell")
    L.append("# 1) 面板（宿主，只读 lake）")
    L.append("python apps\\research_lab\\cli.py panel")
    L.append("# 2) 面板转 h5（容器内）")
    L.append("python apps\\research_lab\\cli.py h5")
    L.append("# 3) 跑 N 轮（容器内，要 .env 里的 key）")
    L.append("python apps\\research_lab\\cli.py run --loops 2")
    L.append("# 4) 出报告 + 对拍")
    L.append(f"python apps\\research_lab\\cli.py report --run {run}")
    L.append("```\n")
    L.append("⚠️ 候选 ≠ 可上线：还要 `strategy backtest` + `verdict`，并过策略研发方法论 §7 六级阶梯、")
    L.append("§8.1 上线六条（其中「人显式确认」Agent 不得自签）。\n")

    # ---------------- 诚实例外 ----------------
    L.append("## 6 这份报告不证明什么\n")
    L.append("- 不证明因子能赚钱：只给 dev/oos 的横截面读数，未做 walk-forward、邻域、多重检验、组合增量；")
    L.append("- 不证明 rdagent 有用：样本 = 一轮 N 个因子，且模型产出的多为教科书因子（见 §3）；")
    L.append("- h5 口径是**重叠窗口**，净年化的有效样本远小于天数，只作方向参考；")
    L.append("- 资金费只按 `$funding_sum` 两腿差结算，未建 mark price 逐笔对账。")
    return "\n".join(L)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True)
    ap.add_argument("--out", default=None, help="默认写到 <run>/报告.md")
    args = ap.parse_args()
    run = Path(args.run)
    text = build_report(run)
    out = Path(args.out) if args.out else run / "报告.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(f"写出 {out}  {len(text):,} 字符")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
