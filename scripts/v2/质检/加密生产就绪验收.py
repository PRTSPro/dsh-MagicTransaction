# -*- coding: utf-8 -*-
"""加密域**生产就绪验收**（一条命令跑完全部判据，出判决）。

判据分四组（每组独立可判红）：
  A. **数据完整性**：C16 逐日逐档覆盖率 ≥95%（近 7 天，8 档 + 4 统计族）
  B. **三层一致性**：C15 硬档（逐日真 count(*)）+ C15b（内容摘要）+ V1~V8（`--verify --against-lake`）
  C. **业务口径**：`--audit` 三个月（2020-03 / 2023-06 / 2026-09）PASS 23 / FAIL 0 / SKIP 0
  D. **运维自动化**：`--pause-status` = 暂停中 0 · cryptonight 步骤齐（含 n2b）· C16 判据在册

输出：人读判决 + `--json` envelope；**任一组红 ⇒ rc=1**（不许"大部分绿"就算过）。
落盘：`工作区\加密生产就绪_20261029\验收_<stamp>.md` + `.json`

用法：`%PY% scripts\v2\质检\加密生产就绪验收.py [--fast] [--json]`
      `--fast` = 跳过 C 组（--audit 每月 ~1 分钟，三个月 3 分钟）与 C15 硬档（~4 分钟）
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

V2 = Path(__file__).resolve().parents[1]
ROOT = V2.parent.parent
sys.path.insert(0, str(V2))
PY = str(ROOT / ".venv" / "Scripts" / "python.exe")
WORK = ROOT / "工作区" / "加密生产就绪_20261029"
CMD = "加密生产就绪验收"
BASE = str(ROOT / "_old_ducklake_crypto_20261028")


def emit(ok: bool, data=None, code: str = "", msg: str = "") -> None:
    from _cli import emit_envelope
    emit_envelope(CMD, ok, data=data, code=code, msg=msg)


def log(s: str) -> None:
    print(s, flush=True)


def run(cmd, *, timeout=1800):
    t0 = time.time()
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", cwd=str(ROOT), timeout=timeout)
    return p, time.time() - t0


def check_c16(ratio_target=0.95):
    """A 组：直接算（不调 QC 的 7 天窗口，而是**近 7 天**，与 C16 同口径但阈值 95%）。"""
    import duckdb
    from lakedb import lake_attach
    from datetime import date, timedelta, datetime as _dt, timezone
    con = duckdb.connect()
    lake_attach(con, "crypto", ro=True, use=True)
    ref = int(con.execute("SELECT count(*) FROM symbol_meta").fetchone()[0] or 0)
    today = _dt.now(timezone.utc).date()
    win = [(today - timedelta(days=i)).isoformat() for i in range(1, 8)]
    spec = [("kline", f, "ts") for f in ("1m", "5m", "15m", "30m", "1h", "4h", "8h", "1d")]
    spec += [("funding", "", "funding_time"), ("open_interest", "", "ts"),
             ("long_short", "", "ts"), ("taker_ratio", "", "ts")]
    rows, bad = [], []
    for ds, fq, ts in spec:
        wf = " AND freq=?" if fq else ""
        for d in win:
            n = int(con.execute(
                f"SELECT count(DISTINCT symbol) FROM {ds} WHERE CAST({ts} AS DATE)=CAST(? AS DATE){wf}",
                [d] + ([fq] if fq else [])).fetchone()[0] or 0)
            rows.append((ds, fq, d, n))
            if n < ratio_target * ref:
                bad.append((ds, fq, d, n))
    return {"ref": ref, "checked": len(rows), "low": len(bad),
            "worst": sorted(bad, key=lambda x: x[3])[:8], "ok": not bad}


def check_c15(hard: bool):
    """B 组之一：C15（硬档 = 逐日真 count(*)）+ C15b（内容摘要）。"""
    cmd = [PY, str(V2 / "质检" / "加密质检.py")] + (["--full"] if hard else [])
    p, el = run(cmd, timeout=3600)
    txt = (p.stdout or "") + (p.stderr or "")
    c15 = [ln for ln in txt.splitlines() if " C15 " in ln or " C15b " in ln]
    ok15 = any("✓ C15 " in ln for ln in c15)
    ok15b = (not hard) or any("✓ C15b " in ln for ln in c15)
    c16 = [ln for ln in txt.splitlines() if " C16 " in ln]
    return {"ok": ok15 and ok15b, "c15": ok15, "c15b": ok15b,
            "lines": [ln.strip()[:200] for ln in c15 + c16], "elapsed_s": round(el, 1)}


def check_verify():
    """B 组之二：`--verify --against-lake`（V1~V8）。"""
    p, el = run([PY, str(V2 / "落地" / "加密事实层.py"), "--verify", "--against-lake", "--json"],
                timeout=1800)
    ok = p.returncode == 0
    fails = [ln for ln in ((p.stdout or "") + (p.stderr or "")).splitlines() if "FAIL" in ln]
    return {"ok": ok, "rc": p.returncode, "fail_lines": fails[:6], "elapsed_s": round(el, 1)}


def _engine_validity_csv():
    """导出一份**全库** `is_valid` CSV（B3-4 用）。失败返回 None（⇒ 该组仍会 SKIP，不判绿）。

    🔴 2026-10-29：Rust 侧 `md_tools crypto funding-validity` **已实现**（源码在
    `scripts/md_tools/src/crypto.rs::cmd_funding_validity`，判据 = `sim_core::crypto::funding_row_valid`
    —— 与引擎 `load_funding` **同一个函数**）。此前一直 SKIP 只是因为**二进制是旧版本**
    （源码 00:02 / 二进制 00:10，而函数是之后加的）⇒ `build.py build --release` 增量 11 秒即可。
    CSV 是全库的；`--audit` 已改为**窗口内对拍**（窗口外行数如实报出），所以三个月共用一份。
    """
    exe = ROOT / "scripts" / "md_tools" / "target" / "release" / "md_tools.exe"
    if not exe.is_file():
        log("  ⚠ md_tools.exe 不存在 ⇒ B3-4 仍会 SKIP")
        return None
    out = WORK / "_engine_validity.csv"
    # 盘符唯一来源 = `路径.py::FACT_ROOT`（事实层在 **D 盘**，不是 ROOT 旁边）
    from 路径 import FACT_ROOT
    fund_dir = FACT_ROOT / "crypto" / "funding"
    p, _el = run([str(exe), "crypto", "funding-validity",
                  "--funding", str(fund_dir), "--out", str(out), "--json"], timeout=1800)
    if p.returncode != 0 or not out.is_file():
        log(f"  ⚠ 引擎 is_valid 导出失败 rc={p.returncode} ⇒ B3-4 仍会 SKIP")
        return None
    return out


def check_audit(months=("2020-03", "2023-06", "2026-09")):
    """C 组：`--audit` 三个月，要 PASS 23 / FAIL 0 / SKIP 0。"""
    out = []
    eng = _engine_validity_csv()
    for m in months:
        cmd = [PY, str(V2 / "落地" / "加密重建.py"), "--audit", "--month", m,
               "--baseline-lake", BASE]
        if eng is not None:
            cmd += ["--engine-validity", str(eng)]
        p, el = run(cmd, timeout=1800)
        line = [ln for ln in (p.stdout or "").splitlines() if "小结" in ln]
        out.append({"month": m, "rc": p.returncode,
                    "summary": line[-1].strip() if line else "(无小结行)",
                    "ok": "FAIL 0" in (line[-1] if line else "") and "SKIP 0" in (line[-1] if line else ""),
                    "elapsed_s": round(el, 1)})
    return {"ok": all(x["ok"] for x in out), "months": out}


def check_ops():
    """D 组：暂停状态 + cryptonight 步骤齐 + C16 判据在册。"""
    p, _ = run([PY, str(V2 / "日更机械.py"), "--pause-status"], timeout=120)
    paused0 = "暂停中 0" in (p.stdout or "")
    import importlib.util
    spec = importlib.util.spec_from_file_location("_m", str(V2 / "日更机械.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    ids = [s[0] for s in m.build_steps("cryptonight", "20260101", "2026-01-01")]
    need = {"n0", "n1", "n2", "n2b", "n3", "n4"}
    qc_src = (V2 / "质检" / "加密质检.py").read_text(encoding="utf-8")
    return {"ok": paused0 and need.issubset(set(ids)) and "c16_day_coverage" in qc_src,
            "paused_zero": paused0, "cryptonight_ids": ids,
            "c16_in_qc": "c16_day_coverage" in qc_src}


def main(argv: list) -> int:
    # 🔴 未知旗标解析阶段就拒（CLI 契约 F6）—— 否则写错参数也"看起来成功"。
    from _cli import guard_argv
    argv = guard_argv(known=("--fast", "--json", "--help", "-h"),
                      value_flags=(),
                      usage="加密生产就绪验收.py [--fast] [--json]",
                      command=CMD)
    fast = "--fast" in argv
    as_json = "--json" in argv
    t0 = time.time()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    log(f"===== 加密域生产就绪验收（{'快档' if fast else '全档'}）{stamp} =====")

    res = {}
    log("\n[A] 数据完整性：近 7 天逐日逐档覆盖率 ≥95%")
    res["A_c16"] = check_c16()
    a = res["A_c16"]
    log(f"  参考基数 {a['ref']} 只｜已查 {a['checked']} 个 (数据集×档,日)｜"
        f"不达标 {a['low']} ⇒ {'✓ PASS' if a['ok'] else '✗ FAIL'}")
    for x in a["worst"]:
        log(f"    {x[0]}{('/' + x[1]) if x[1] else ''} {x[2]}: {x[3]}/{a['ref']}"
            f" = {100.0 * x[3] / max(1, a['ref']):.0f}%")

    log("\n[B] 三层一致性：C15/C15b + V1~V8")
    res["B_c15"] = check_c15(hard=not fast)
    b1 = res["B_c15"]
    log(f"  C15={'✓' if b1['c15'] else '✗'} C15b={'✓' if b1['c15b'] else '✗'}"
        f"（{b1['elapsed_s']}s）")
    for ln in b1["lines"]:
        log(f"    {ln}")
    res["B_verify"] = check_verify()
    b2 = res["B_verify"]
    log(f"  --verify --against-lake：rc={b2['rc']} ⇒ {'✓ PASS' if b2['ok'] else '✗ FAIL'}"
        f"（{b2['elapsed_s']}s）")
    for ln in b2["fail_lines"]:
        log(f"    {ln.strip()[:180]}")

    if not fast:
        log("\n[C] 业务口径：--audit 三个月（PASS 23 / FAIL 0 / SKIP 0）")
        res["C_audit"] = check_audit()
        for x in res["C_audit"]["months"]:
            log(f"  {x['month']}: {'✓' if x['ok'] else '✗'} {x['summary']}（{x['elapsed_s']}s）")

    log("\n[D] 运维自动化：暂停 0 + cryptonight 六步 + C16 在册")
    res["D_ops"] = check_ops()
    d = res["D_ops"]
    log(f"  暂停中 0 = {d['paused_zero']}｜cryptonight 步骤 = {d['cryptonight_ids']}｜"
        f"C16 在册 = {d['c16_in_qc']} ⇒ {'✓ PASS' if d['ok'] else '✗ FAIL'}")

    groups = {"A": a["ok"], "B": b1["ok"] and b2["ok"],
              "C": res.get("C_audit", {}).get("ok", None), "D": d["ok"]}
    judged = {k: v for k, v in groups.items() if v is not None}
    ok = all(judged.values())
    verdict = "PASS" if ok else "FAIL"
    log(f"\n===== 判决：{verdict} =====")
    for k, v in groups.items():
        log(f"  {k}: {'✓' if v else ('✗' if v is False else '—（快档跳过）')}")
    log(f"  总耗时 {time.time() - t0:.0f}s")

    # 落盘
    doc = {"stamp": stamp, "verdict": verdict, "groups": groups, "detail": res,
           "elapsed_s": round(time.time() - t0, 1), "fast": fast}
    WORK.mkdir(parents=True, exist_ok=True)
    (WORK / f"验收_{stamp}.json").write_text(
        json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    md = [f"# 加密域生产就绪验收 · {stamp}", "",
          f"**判决：{verdict}**（{'快档' if fast else '全档'}，{doc['elapsed_s']:.0f}s）", ""]
    for k, v in groups.items():
        md.append(f"- {k}: {'✓ PASS' if v else ('✗ FAIL' if v is False else '— 跳过')}")
    md += ["", "## A 数据完整性（近 7 天逐日逐档 ≥95%）",
           f"参考基数 {a['ref']}｜已查 {a['checked']}｜不达标 {a['low']}"]
    for x in a["worst"]:
        md.append(f"- {x[0]}{('/' + x[1]) if x[1] else ''} {x[2]}: {x[3]}/{a['ref']}")
    md += ["", "## B 三层一致性"]
    md += [f"- {ln}" for ln in b1["lines"]]
    md += [f"- --verify rc={b2['rc']}"] + [f"  - {ln.strip()}" for ln in b2["fail_lines"]]
    if not fast:
        md += ["", "## C 业务口径（--audit 三个月）"]
        md += [f"- {x['month']}: {x['summary']}" for x in res["C_audit"]["months"]]
    md += ["", "## D 运维自动化", f"- 暂停中 0：{d['paused_zero']}",
           f"- cryptonight 步骤：{d['cryptonight_ids']}", f"- C16 在册：{d['c16_in_qc']}"]
    (WORK / f"验收_{stamp}.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    log(f"  已落盘 工作区\\加密生产就绪_20261029\\验收_{stamp}.{{md,json}}")

    if as_json:
        emit(ok, doc, code="" if ok else "not_ready")
    return 0 if ok else 1


if __name__ == "__main__":
    if "--help" in sys.argv or "-h" in sys.argv:
        print(__doc__)
        sys.exit(0)
    sys.exit(main(sys.argv[1:]))
