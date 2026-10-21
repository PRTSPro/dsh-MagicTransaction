# -*- coding: utf-8 -*-
r"""六道闸 checklist 体检（2026-10-11，P3.2；方法正本 .agents\docs\因子系统.md §18）。

为什么需要：六道闸（池先行 → 全库筛选 → 诊断 → 组合 → 策略化 → 验证 → 上线）是本仓
"因子→策略"的**方法论判据**，但它此前只以**散文**形式存在 —— 每轮研究都要靠人记得逐条对照，
漏一条没有任何反馈（本轮 ETF 研究的教训：闸 1/2 的证据其实都在，只是没进台账 ⇒ 下一个人看不见）。

本工具把**能机械核的部分**钉死，把**不能机械核的部分**显式列为"需人工证据"：
  · 台账行存在性（\`报告\回测\<策略>\NOTES.md\` 的六道闸表，闸 0~6）
  · "实测"列非空（不许写"待补/TBD/—"）
  · 闸 0：\`CONFIG.universe\` 真引用池 + 该池能在池资产台账里找到
  · 闸 5：报告区 ≥2 个**不同窗口**的 run + 台账含子窗/滚动/样本外/邻域字样
  · 闸 6：最新 run 的 benchmarks 含同池等权且策略**跑赢** + 成交笔数 ≥100
⚠️ 它**不判断**策略好坏、不替代人看证据 —— 只回答"每道闸有没有留痕、机械判据过没过"。

用法：
    python -m strategy gates --strategy <策略文件> [--report-root 报告/回测] [--json] [--self-test]
r"""
from __future__ import annotations

import json
import re
from pathlib import Path

GATE_NAMES = {
    "0": "池先行（筛选池 = 策略池）",
    "1": "全库筛选（不手挑）",
    "2": "因子诊断（衰减 h* / 相关性 / 拥挤度 / 容量）",
    "3": "组合构建（尾部 / 权重 / 成本）",
    "4": "策略化（口径对齐清单）",
    "5": "验证（邻域 + 子窗 + 滚动）",
    "6": "上线（跑赢池等权 + 笔数 + 容量 + 实盘折扣）",
}
_EMPTY = ("", "-", "—", "待补", "tbd", "todo", "?")


def parse_gate_table(text: str) -> dict[str, dict]:
    """从台账里抽六道闸表：行形如 | **0 池先行** | 判据 | 实测 |（闸号取行首数字）。"""
    out: dict[str, dict] = {}
    for ln in text.splitlines():
        if not ln.strip().startswith("|"):
            continue
        # ⚠️ 表内单元格里可能有**转义竖线** `\|`（实测 etf_asset_trend 的闸 2 行：
        #    `h* = argmax\|t\|(h)`）——按裸 `|` split 会把一行切碎、实测列变成垃圾 ⇒ 只切未转义的。
        cells = [c.strip().replace(r"\|", "|")
                 for c in re.split(r"(?<!\\)\|", ln.strip().strip("|"))]
        if len(cells) < 3:
            continue
        m = re.search(r"(\d)\s*[\.、]?\s*\S", cells[0].replace("*", ""))
        if not m or m.group(1) not in GATE_NAMES:
            continue
        g = m.group(1)
        if g in out:
            continue
        out[g] = {"judge": cells[1], "measured": cells[2], "raw": ln.strip()[:200]}
    return out


def _runs(report_dir: Path) -> list[dict]:
    """报告区里的 run（含 metrics.json 的目录），解析窗口、绩效与**实际池**。"""
    rows: list[dict] = []
    if not report_dir.is_dir():
        return rows
    for d in sorted(report_dir.iterdir()):
        m = d / "metrics.json"
        if not d.is_dir() or not m.exists():
            continue
        try:
            md = json.loads(m.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        rows.append({"dir": str(d), "name": d.name, "metrics": md,
                     "pool": _run_pool(d)})
    return rows


def _run_pool(d: Path) -> str | None:
    """该 run **实际**用的池（`run.json.pool.members[0].source`，形如 `pool:csi800_real`）。

    ⚠️ 取不到就返回 None（老 run 没有 pool 块 / 文件坏了）——**不许**拿"目录名"或
    "CONFIG 现在的池"顶替：那正是闸 6 会挑错 run 的成因（2026-10-21 审查 E1）。
    """
    rj = d / "run.json"
    if not rj.exists():
        return None
    try:
        j = json.loads(rj.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    mem = ((j.get("pool") or {}).get("members") or [])
    if not mem:
        return None
    src = str(mem[0].get("source") or "").strip()
    return src or None


def _windows(rows: list[dict]) -> set[str]:
    """run 目录名里的区间（..._YYYYMMDD-YYYYMMDD_full）——用于判"≥2 个不同窗口"。"""
    w = set()
    for r in rows:
        m = re.search(r"(\d{8})-(\d{8})", r["name"])
        if m:
            w.add(m.group(0))
    return w


_REPO = Path(__file__).resolve().parents[2]        # E:\A-data（策略层在 apps\strategy 下）
_DEFAULT_LEDGER = _REPO / ".agents" / "skills" / "pool-cli" / "references" / "池资产台账.md"


def gates(strategy_file: str, report_root: str | None = None,
          pool_ledger: str | None = None) -> dict:
    r"""⚠️ 缺省路径**一律绝对**：策略层 CLI 约定在 `E:\A-data\apps` 下运行，
    相对路径 `报告\回测` 会解析成 `apps\报告\回测`（实测踩到：台账判成"不存在"）。"""
    if report_root is None:
        from .reports import DEFAULT_ROOT
        report_root = DEFAULT_ROOT
    if pool_ledger is None:
        pool_ledger = str(_DEFAULT_LEDGER)
    from .loader import load
    st = load(strategy_file)
    cfg = st.config or {}
    name = str(cfg.get("name") or Path(strategy_file).stem)
    rep = Path(report_root) / name
    notes = rep / "NOTES.md"
    text = notes.read_text(encoding="utf-8") if notes.exists() else ""
    rows = _runs(rep)
    table = parse_gate_table(text)
    uni = cfg.get("universe") or []
    pools = [str(u).split(":", 1)[1] for u in uni if str(u).startswith("pool:")]
    ledger = Path(pool_ledger)
    ltext = ledger.read_text(encoding="utf-8") if ledger.exists() else ""

    res: dict[str, dict] = {}

    def put(g: str, status: str, evidence: str, action: str = "") -> None:
        res[g] = {"gate": g, "name": GATE_NAMES[g], "status": status,
                  "evidence": evidence, "action": action}

    for g in GATE_NAMES:
        row = table.get(g)
        if row is None:
            put(g, "missing", "台账无该闸的行",
                f"在 {notes} 的六道闸表里补「{GATE_NAMES[g]}」行（判据 + 实测）")
            continue
        measured = row["measured"].strip().strip("*").lower()
        thin = measured in _EMPTY or len(measured) < 4
        put(g, "thin" if thin else "ok", row["measured"][:120],
            "「实测」列是空的/占位 ⇒ 补上数字与证据指针" if thin else "")

    # 闸 0：池引用 + 池台账
    if pools:
        miss = [p for p in pools if ltext and p not in ltext]
        res["0"]["pool_ref"] = pools
        if miss:
            # 机械判据失败 ⇒ 一律 fail（与"台账行是否填了"无关：状态优先级 fail > thin > ok）
            res["0"]["status"] = "fail"
            res["0"]["action"] = (res["0"]["action"] + " " if res["0"]["action"] else "") + \
                f"池 {miss} 不在池资产台账里 ⇒ 先建池/登记（pool-cli 新增池指南）"
    else:
        # 裸代码列表 = 手挑 ⇒ 闸 0 硬性不成立（与台账行是否存在无关）
        res["0"]["status"] = "fail"
        res["0"]["action"] = "CONFIG.universe 没有 pool: 引用 ⇒ 闸 0「筛选池=策略池」不成立（裸代码列表=手挑）"

    # 闸 5：≥2 个不同窗口 + 子窗字样
    ws = _windows(rows)
    kw = any(k in text for k in ("子窗", "滚动", "样本外", "walk", "邻域"))
    res["5"]["runs"] = len(rows)
    res["5"]["windows"] = sorted(ws)
    if len(ws) < 2 or not kw:
        _why = ("报告区只有 %d 个不同窗口的 run（需 ≥2：全期 + 分段/滚动）" % len(ws)
                if len(ws) < 2 else "台账缺子窗/滚动/样本外/邻域字样")
        # 状态优先级：**台账缺行 ⇒ missing**（更可执行：先留痕）；行在 ⇒ 机械判据失败升 fail
        if res["5"]["status"] != "missing":
            res["5"]["status"] = "fail"
        res["5"]["action"] = _why

    # 闸 6：以**窗口最宽的 run**（= 官方全期）为准 —— 用"最新一个"会误取到分段 run
    #（实测踩到：报告区最后落的是 1 年窗 run，22 笔 ⇒ 闸 6 假红）。
    def _span(r: dict) -> int:
        m = re.search(r"(\d{8})-(\d{8})", r["name"])
        if not m:
            return -1
        from datetime import date
        try:
            a = date(int(m.group(1)[:4]), int(m.group(1)[4:6]), int(m.group(1)[6:8]))
            b = date(int(m.group(2)[:4]), int(m.group(2)[4:6]), int(m.group(2)[6:8]))
            return (b - a).days
        except ValueError:
            return -1
    if rows:
        # 🔴 2026-10-21 审查 **E1**（high）：**先按本策略口径池过滤**，再在池内挑"窗口最宽 + 最新"。
        #    修前只看窗口宽度 ⇒ 报告区一旦混池（实测 10/32 个策略目录、最多 8 种池），
        #    挑到的 run 属于哪个池是**偶然**：b2_lowvol 被挑中 `pool:csi800_real`（静态前视池）
        #    的那个 run，判「未跑赢（119.50% vs 144.97%）」；而同窗**官方池** b2_lowvol_800 的
        #    run 是 72.44% vs 9.08%（大幅跑赢）。**同一机制也可能假绿**（旧池恰好跑赢时）。
        cand, pool_note = rows, ""
        if pools:
            want = {f"pool:{p}" for p in pools}
            same = [r for r in rows if r.get("pool") in want]
            unknown = [r for r in rows if not r.get("pool")]
            if same:
                cand = same
                pool_note = f"同池 run {len(same)}/{len(rows)}（{sorted(want)}）"
            elif unknown:
                cand = unknown
                pool_note = (f"⚠ 报告区没有与 CONFIG.universe 同池的 run（要求 {sorted(want)}），"
                             f"{len(unknown)} 个老 run 无池信息 ⇒ 按未知池评估，建议重跑官方池全窗")
            else:
                cand = []
                if res["6"]["status"] != "missing":
                    res["6"]["status"] = "fail"
                res["6"]["action"] = (
                    f"报告区 {len(rows)} 个 run **没有一个**用的是 CONFIG.universe 的池 "
                    f"{sorted(want)}（现有：{sorted({str(r.get('pool')) for r in rows})}）"
                    f" ⇒ 闸 6「跑赢同池等权」无从判定；先跑一次官方池全窗回测")
        if cand:
            # 同级（同窗口宽度）取**最新**（目录名以时间戳开头）—— 否则会误取到修复前的旧 run
            # （实测踩到：取到 CA 修复前的 +36.27% run，而官方口径已是 +158.13%）。
            main = (max(cand, key=lambda r: (_span(r), r["name"]))
                    if any(_span(r) >= 0 for r in cand) else cand[-1])
            _same = [r["name"] for r in cand if _span(r) == _span(main) and r is not main]
            md = main["metrics"]
            bm = (md.get("benchmarks") or {})
            ew = (bm.get("pool_equal_weight") or {}).get("return")
            ret = ((md.get("perf") or {}).get("total_return"))
            trades = (md.get("stats") or {}).get("trades")
            if _same:
                res["6"]["action"] = (f"报告区另有 {len(_same)} 个同窗 run（{_same[-2:]}）—— 取最新 "
                                      f"{main['name']}；旧的可能已被修复取代，建议归档/标注。")
            res["6"].update({"run": main["name"], "total_return": ret,
                             "pool_equal_weight": ew, "trades": trades,
                             "pool": main.get("pool"), "pool_filter": pool_note})
            bad = []
            if ew is None:
                bad.append("产物无同池等权基准（benchmarks.pool_equal_weight）")
            elif ret is not None and ret <= ew:
                bad.append(f"未跑赢同池等权（{ret:.2%} vs {ew:.2%}）")
            if isinstance(trades, int) and trades < 100:
                bad.append(f"成交 {trades} 笔 <100（笔数不足，容量/统计意义存疑）")
            if bad:
                if res["6"]["status"] != "missing":
                    res["6"]["status"] = "fail"
                res["6"]["action"] = "；".join(bad) + (
                    " " + res["6"]["action"] if res["6"]["action"] else "")

    ok = sum(1 for v in res.values() if v["status"] == "ok")
    return {"strategy": name, "file": str(strategy_file), "notes": str(notes),
            "notes_exists": notes.exists(), "gates": res,
            "summary": {"ok": ok, "total": len(GATE_NAMES),
                        "missing": [g for g, v in res.items() if v["status"] == "missing"],
                        "fail": [g for g, v in res.items() if v["status"] == "fail"],
                        "thin": [g for g, v in res.items() if v["status"] == "thin"]}}


def _self_test() -> int:
    """判据自检：三种台账（齐全 / 缺闸 / 空实测）+ 合成 run ⇒ 分类必须落在已知档。"""
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        sd = root / "s.py"
        sd.write_text('CONFIG = {"name": "t_gate", "universe": ["pool:t_pool"], "freq": "day",'
                      ' "period": ["20260101", "20261231"]}\n'
                      'def signals(ctx):\n    raise NotImplementedError\n', encoding="utf-8")
        led = root / "ledger.md"
        led.write_text("| t_pool | 规则池 |\n", encoding="utf-8")
        rep = root / "报告" / "t_gate"
        rep.mkdir(parents=True)
        full = "\n".join(f"| **{g} {GATE_NAMES[g][:6]}** | 判据{g} | 实测{g}=+10% |" for g in GATE_NAMES)
        (rep / "NOTES.md").write_text("## 三、六道闸证据链\n\n| 闸 | 判据 | 实测 |\n|:--|:--|:--|\n" + full,
                                      encoding="utf-8")
        # run 目录名按**真实约定**（<stamp>_<起>-<止>_<模式>）：区间判据靠中间的连字符
        for stamp in ("20261011_120000_20260101-20261231_full",
                      "20261011_120000_20260101-20260630_h1"):
            d = rep / stamp
            d.mkdir()
            (d / "metrics.json").write_text(json.dumps(
                {"perf": {"total_return": 0.5}, "stats": {"trades": 200},
                 "benchmarks": {"pool_equal_weight": {"return": 0.2}}}), encoding="utf-8")
        r = gates(str(sd), report_root=str(root / "报告"), pool_ledger=str(led))
        s = r["summary"]
        ok1 = s["ok"] == 7 and not s["fail"] and not s["missing"]
        # 缺闸 + 空实测 + 未跑赢
        (rep / "NOTES.md").write_text(
            "| **0 池先行** | 判据 | — |\n| **6 上线** | 判据 | 实测 |\n", encoding="utf-8")
        (rep / "20261011_120000_20260101-20261231_full" / "metrics.json").write_text(json.dumps(
            {"perf": {"total_return": 0.1}, "stats": {"trades": 10},
             "benchmarks": {"pool_equal_weight": {"return": 0.2}}}), encoding="utf-8")
        r2 = gates(str(sd), report_root=str(root / "报告"), pool_ledger=str(led))
        s2 = r2["summary"]
        ok2 = (s2["missing"] == ["1", "2", "3", "4", "5"] and "0" in s2["thin"]
               and "6" in s2["fail"])
        # 无池引用 ⇒ 闸 0 必须 fail（裸代码列表 = 手挑）
        sd2 = root / "s2.py"
        sd2.write_text('CONFIG = {"name": "t_gate2", "universe": ["600000.SH"], "freq": "day",'
                       ' "period": ["20260101", "20261231"]}\n'
                       'def signals(ctx):\n    raise NotImplementedError\n', encoding="utf-8")
        r3 = gates(str(sd2), report_root=str(root / "报告"), pool_ledger=str(led))
        ok3 = r3["gates"]["0"]["status"] == "fail" and "notes_exists" in r3
        # 🔴 2026-10-21 审查 E1：报告区**混池**时闸 6 必须按 `CONFIG.universe` 的池挑 run。
        #    样例照抄真实形态（b2_lowvol）：宽窗 + 最新的是**别的池**（csi800_real，前视池）
        #    且"未跑赢"（1.195 vs 1.4497）；窄窗那个才是**官方池 t_pool** 且跑赢（0.7244 vs 0.0908）。
        #    修前按"窗口最宽 + 最新"挑 ⇒ 判 fail（假红）；修后必须判 ok 且指出用的是 t_pool。
        rep2 = root / "报告" / "t_gate3"
        rep2.mkdir(parents=True)
        (rep2 / "NOTES.md").write_text(
            "## 三、六道闸证据链\n\n| 闸 | 判据 | 实测 |\n|:--|:--|:--|\n" + full,
            encoding="utf-8")

        def _mk(d, ret, ew, pool, trades=200):
            d.mkdir()
            (d / "metrics.json").write_text(json.dumps(
                {"perf": {"total_return": ret}, "stats": {"trades": trades},
                 "benchmarks": {"pool_equal_weight": {"return": ew}}}), encoding="utf-8")
            (d / "run.json").write_text(json.dumps(
                {"pool": {"members": [{"source": pool}]}}), encoding="utf-8")

        _mk(rep2 / "20261011_120000_20250101-20261231_full", 1.195, 1.4497, "pool:csi800_real")
        _mk(rep2 / "20261011_130000_20250101-20260630_full", 0.7244, 0.0908, "pool:t_pool")
        sd3 = root / "s3.py"
        sd3.write_text(
            'CONFIG = {"name": "t_gate3", "universe": ["pool:t_pool"], "freq": "day",'
            ' "period": ["20250101", "20261231"]}\n'
            'def signals(ctx):\n    raise NotImplementedError\n', encoding="utf-8")
        g6 = gates(str(sd3), report_root=str(root / "报告"), pool_ledger=str(led))["gates"]["6"]
        ok4 = (g6["status"] == "ok" and "t_pool" in str(g6.get("pool"))
               and "csi800_real" not in str(g6.get("pool"))
               and "同池 run 1/2" in str(g6.get("pool_filter")))
        # 反向：报告区**没有**同池 run ⇒ 闸 6 必须 fail 并指名（不许静默按别的池判）
        rep3 = root / "报告" / "t_gate4"
        rep3.mkdir(parents=True)
        (rep3 / "NOTES.md").write_text(
            "## 三、六道闸证据链\n\n| 闸 | 判据 | 实测 |\n|:--|:--|:--|\n" + full,
            encoding="utf-8")
        _mk(rep3 / "20261011_120000_20250101-20261231_full", 0.9, 0.1, "pool:t_other")
        sd4 = root / "s4.py"
        sd4.write_text(
            'CONFIG = {"name": "t_gate4", "universe": ["pool:t_pool"], "freq": "day",'
            ' "period": ["20250101", "20261231"]}\n'
            'def signals(ctx):\n    raise NotImplementedError\n', encoding="utf-8")
        g6b = gates(str(sd4), report_root=str(root / "报告"), pool_ledger=str(led))["gates"]["6"]
        ok5 = g6b["status"] == "fail" and "没有一个" in str(g6b.get("action"))
        print("自检：%s（齐全=%s 缺闸=%s 无池=%s 混池选对=%s 无同池必红=%s）" % (
            "通过" if (ok1 and ok2 and ok3 and ok4 and ok5) else "不通过",
            ok1, ok2, ok3, ok4, ok5))
        return 0 if (ok1 and ok2 and ok3 and ok4 and ok5) else 1
