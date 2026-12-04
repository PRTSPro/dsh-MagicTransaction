# -*- coding: utf-8 -*-
"""时序多空栈 · 原生多轮 driver（OpenCode 驱动，与横截面栈完全隔离）。

四层（对齐 apps/research_lab/native_driver.py，但评测/守门全走时序栈自身）：
  认知层 = OpenCode agent（每轮一次，轮间传 dev-only feedback）
  执行层 = agent 自写 factor_rN.py（单标的时序多空因子）
  评价层 = ts_oracle.py（agent 自验 dev-only）+ ts_verify.py（driver 终验全窗口 + ts_gate 四门）
  记账层 = llm_calls.jsonl + rounds.jsonl + verdicts.jsonl

🔴 信息隔离：agent 工作目录 = run 目录，只放 dev_panel.parquet（2023-01-01~2025-06-30）；
   held-out（oos_h2 2025H2 + y2026）由 driver 从全窗口 --panel 独占，agent 看不到。
🔴 口径一致：自验/终验都用 ts_core_eval.evaluate_factor（同函数、同 cost、同持有逻辑）；
   不存在横截面栈的 h 分层分歧（自验 dev 的 TS_ann == 终验全窗口 is_all 段 TS_ann，见 --self-test）。

用法：
  python ts_native_driver.py --self-test --panel <全窗口面板.parquet>   # 本地自检，不烧钱
  python ts_native_driver.py --rounds 6 --panel <全窗口面板.parquet>    # >5min，后台跑

PERM_N 全量 = 30（ts_core_eval 默认，置换检验强度与历史正本一致）。
不写生产台账、不改 apps/、不 import 横截面 eval。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent


def _find_repo_root() -> Path:
    """向上找含 scripts/v2/内存守卫.py 的祖先目录（不依赖固定 parents[N]）。

    本工作区在 E:\\A-data\\工作区\\研究工场_时序栈_20261123\\，仓库根是 E:\\A-data。
    用存在性探测代替写死层级数，目录挪位也不会把守卫路径拼成 E:\\scripts\\…。
    """
    for p in (HERE, *HERE.parents):
        if (p / "scripts" / "v2" / "内存守卫.py").exists():
            return p
    # 找不到就 fail-closed：让内存守卫那步拒绝启动，而不是静默跳过红线。
    return HERE.parents[1] if len(HERE.parents) > 1 else HERE


ROOT = _find_repo_root()
# 模型解析（免费优先 + 探活 + fail-closed）：`model_select.py` 在上级 research_lab/
sys.path.insert(0, str(HERE.parent))
import model_select  # noqa: E402
# 🔴 归位 apps 后必须把 run 产物落到工作区（临时产物不许留系统本体）。
# 代码在 apps\research_lab\ts\，运行产物在 工作区\研究工场_时序栈\；HERE 只用于找 oracle/模板。
WORK = Path(os.environ.get("ADATA_TS_WORK", str(ROOT / "工作区" / "研究工场_时序栈")))
RUNS = WORK / "runs"
OPENCODE = os.environ.get("ADATA_OPENCODE_CMD",
                          r"C:\Users/<user>\AppData\Roaming\npm\opencode.cmd")
# 🔴 2026-12-04 缺省模型失效修复：不再写死 `hy4-flash-free`（已不在 OpenCode Go 套餐）。
#   空串 = 启动时用 `model_select.resolve()` 逐候选探活挑一个**免费**模型；
#   显式 `--model` / `ADATA_TS_MODEL` 优先且不探活；全不可用 ⇒ fail-closed（rc=2），不回落付费。
MODEL = os.environ.get("ADATA_TS_MODEL", "")
# 🔴 2026-11-24 驱动形态切换（对齐横截面）：serve（默认）= 常驻 serve 多轮复用；
#   legacy = 旧每轮冷启（供可证伪对拍/回滚）。签名与返回结构两路径一致，判据零改。
DRIVER = os.environ.get("ADATA_TS_DRIVER", "serve").strip().lower()
PY = sys.executable
PROD_WINDOWS = ((8, 25, 8, 55), (11, 10, 11, 25), (15, 10, 15, 25))
# dev 段 = SCORE_SEGMENTS is_all 上界；held-out 2025-07-01 起，agent 看不到
DEV_START, DEV_END = "2023-01-01", "2025-06-30"

TASK_TMPL = ""

# 🔴 缺陷9 同源加固（2026-11-23）：时序栈自验 METRICS 必含 key。
# 缺这些 key ⇒ 多半被 research-lab skill 带偏、跨目录跑了横截面 _oracle.py
# （输出 IC/net_ann/days 系列，无 TS_*），必须判该轮自验无效，不能静默当成功。
TS_ORACLE_KEYS = {"TS_score", "TS_ann", "TS_pass_seg"}

sys.path.insert(0, str(HERE))
import ts_core_eval as T  # noqa: E402

T.PERM_N = 30  # 置换检验全量（自检可临时下调）


def _load_tmpl() -> str:
    return (HERE / "TASK_TMPL_TS").read_text(encoding="utf-8")


def _fill_tmpl(r: int, cols_str: str, n_cols: int, feedback: str) -> str:
    s = _load_tmpl()
    repl = {"@@R@@": str(r), "@@PY@@": PY, "@@HERE@@": str(HERE),
            "@@NCOLS@@": str(n_cols), "@@COLS@@": cols_str,
            "@@BARLABEL@@": "1h", "@@FEEDBACK@@": feedback}
    for k, v in repl.items():
        s = s.replace(k, v)
    return s


# ---------------------------------------------------------------- 反馈环 / 重复检测（2026-12-04 修）
# 背景（第一轮实测）：R1 与 R2 的 factor 文件 **sha256 完全相同** —— 原反馈只带 metrics、
# 不带机制名与源码，每轮又是全新 agent，于是它把上一轮代码原样再交一次。修法三条：
#   ① 反馈带上轮**机制名/假设 + 源码全文（截断到 6000 字符）+ sha**；
#   ② 带上**已探索机制清单**（逐轮 mechanism + sha 前 16 位）；
#   ③ 加**硬约束**「必须换经济机制」，并在 driver 侧做 sha 重复检测（重复 ⇒ 重试一次，仍重复则停）。
SRC_EXCERPT_LIMIT = 6000


def _sha256_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _meta_of(p: Path, key: str) -> str:
    """读模块级 `MECHANISM = "…"` / `HYPOTHESIS = "…"`；MECHANISM 缺失时回落 docstring 首行。"""
    try:
        src = p.read_text(encoding="utf-8", errors="replace")
    except Exception:                                        # noqa: BLE001
        return "(读不到源码)"
    m = re.search(rf"^{key}\s*=\s*[\"'](.+?)[\"']", src, re.M)
    if m:
        return m.group(1).strip()[:160]
    if key == "MECHANISM":
        m = re.search(r'^\s*"""(.*?)"""', src, re.M | re.S)
        if m:
            return m.group(1).strip().splitlines()[0].strip()[:160]
    return "(未声明)"


def _source_excerpt(p: Path, limit: int = SRC_EXCERPT_LIMIT) -> tuple[str, int]:
    src = p.read_text(encoding="utf-8", errors="replace")
    if len(src) <= limit:
        return src, len(src)
    return src[:limit] + "\n# …（已截断）", len(src)


def _is_duplicate(sha: str, seen: dict) -> int | None:
    """sha 命中历史轮次则返回那一轮的轮号，否则 None。"""
    return seen.get(sha)


def _feedback_block(r: int, prev: dict | None, history: list,
                    dup_of: int | None = None, dup_sha: str = "") -> str:
    """第 r 轮反馈段：上轮机制/源码 + 已探索清单 + 硬约束「必须换机制」。"""
    if prev is None:
        head = "（首轮，无上轮反馈）"
    else:
        src, total = _source_excerpt(Path(prev["path"]))
        head = "\n".join([
            f"## 上轮（r{prev['round']}）机制与代码 —— **本轮必须换掉**",
            f"- 机制名：{prev['mechanism']}",
            f"- 假设：{prev['hypothesis']}",
            f"- 源码 sha256：`{prev['sha']}`",
            f"- dev 读数：{json.dumps(prev.get('metrics') or {}, ensure_ascii=False)}",
            f"- 上轮源码（{len(src)}/{total} 字符）：",
            "```python",
            src,
            "```",
        ])
    lines = ["## 已探索机制（禁止重复）"]
    if history:
        for h in history:
            lines.append(f"- r{h['round']}: {h['mechanism']} · sha `{h['sha'][:16]}…`")
    else:
        lines.append("- （无：首轮）")
    dup_line = ""
    if dup_of is not None:
        dup_line = (f"\n🔴 上一次提交与 r{dup_of} **字节相同**（sha `{dup_sha[:16]}…`），"
                    f"已判 duplicate 并作废。本轮必须换一个**经济机制**，不要再交同一份代码。\n")
    hard = "\n".join([
        "## 🔴 本轮硬约束（违反即判 duplicate，不计产出）",
        "1. **必须换经济机制**：不得提交与上面任一轮**相同或近似**的代码。",
        "   「近似」= 只改常数 / 窗口长度 / 阈值 / 变量名 / 等价重排 —— 这些不算换机制。",
        f"2. 提交前自检：`sha256(factor_r{r}.py)` 必须不等于上面列出的任一轮 sha。",
        "3. 若上轮不过：先写清「这个机制为什么不行」，再说明本轮换成哪一类机制；不要在同一个机制上调参。",
        "4. 文件顶部必须写两行元数据：`MECHANISM = \"<一句话机制名>\"` 与 "
        "`HYPOTHESIS = \"<一句话假设>\"`（供下一轮去重）。",
    ])
    return head + "\n" + dup_line + "\n".join(lines) + "\n\n" + hard


def _one_round_call(r: int, run: Path, prompt: str, model: str, timeout: int,
                    ledger: Path, log: Path, factor_file: Path, label: str = "") -> tuple:
    """跑一轮 agent + 记 llm_calls + 判本轮是否产出（主调用与重复重试共用）。"""
    info = _call_agent(prompt, run, r, model, timeout=timeout)
    usage = _summarize_events(info["out"])
    _emit(log, f"R{r}{label} agent status={info['status']} rc={info['exit_code']} "
               f"pid={info['pid']} elapsed={info['elapsed']:.1f}s "
               f"usage={json.dumps(usage, ensure_ascii=False)}")
    with ledger.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"round": r, "label": label.strip() or "main", "model": model,
                             "elapsed_s": round(info["elapsed"], 1),
                             "status": info["status"], "exit_code": info["exit_code"],
                             "pid": info["pid"], **usage}, ensure_ascii=False) + "\n")
    ok, reason = _round_outcome(info, factor_file)
    return info, ok, reason


def _memory_gate(ignore: bool) -> int:
    if ignore or os.environ.get("ADATA_TS_IGNORE_MEMORY") == "1":
        print("⚠️ 已跳过内存红线自检（留痕用，别当默认）")
        return 0
    guard = ROOT / "scripts" / "v2" / "内存守卫.py"
    cp = subprocess.run([PY, str(guard), "--check"], capture_output=True, text=True,
                        encoding="utf-8", errors="replace")
    tail = (cp.stdout or cp.stderr or "").strip().splitlines()[-1:] or [""]
    if cp.returncode != 0:
        print(f"✗ 内存红线：占用已超 85%（{tail[0]}）⇒ 不启动时序研究轮次")
        return 3
    print(f"✓ 内存自检：{tail[0]}")
    return 0


def _warn_prod_window() -> None:
    now = datetime.now()
    for h1, m1, h2, m2 in PROD_WINDOWS:
        if (h1, m1) <= (now.hour, now.minute) <= (h2, m2):
            print(f"⚠️ 当前 {now:%H:%M} 落在生产加密日更窗口 "
                  f"{h1:02d}:{m1:02d}~{h2:02d}:{m2:02d}（不阻断）")


def _kill_tree(pid: int | None) -> None:
    """尽力杀掉进程树（含 opencode 派生的孙进程），避免超时/失败留孤儿。

    🔴 2026-11-23 缺陷（对齐横截面 native_driver.py:109）：单轮超时/失败必须
    清理子进程树，否则 opencode 派生进程变孤儿继续抢免费后端。
    """
    if not pid:
        return
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        except Exception:                               # noqa: BLE001
            pass
    else:
        import signal as _signal
        try:
            os.killpg(pid, _signal.SIGKILL)
        except Exception:                               # noqa: BLE001
            pass


def _call_agent(prompt: str, run: Path, r: int, model: str,
                timeout: int = 1200) -> dict:
    """跑一轮 agent。单轮超时/失败不抛出，返回结构化状态供主循环跳过容错。

    🔴 2026-11-23 缺陷修复（对齐横截面 native_driver.py:127 缺陷3）：
    原先 subprocess.run(timeout=1200) 抛 TimeoutExpired 未捕获，一次 R1 超时
    即整批 rc=1、driver_log 只有 `--- ROUND 1 start ---`、R2~R5 零产出
    （2026-11-23 时序 5 轮真跑实测踩到）。现在失败只标记本轮、继续下一轮。

    🔴 2026-11-24 驱动形态分派：serve（默认）= 常驻 serve 多轮复用；legacy = 旧每轮冷启。
    两条路径都返回 {status,exit_code,elapsed,out,err,error,pid}，主循环/判据零改。
    """
    if DRIVER == "serve":
        sys.path.insert(0, str(HERE.parent))         # serve_bridge.py 在上级 research_lab/
        from serve_bridge import serve_round
        return serve_round(prompt, run, r, model, timeout, OPENCODE)
    if DRIVER != "legacy":
        raise ValueError(f"ADATA_TS_DRIVER 只接受 serve|legacy，收到 {DRIVER!r}")
    events = run / "events"
    events.mkdir(exist_ok=True)
    out, err = events / f"r{r}_stdout.jsonl", events / f"r{r}_stderr.txt"
    t0 = time.time()
    status, error, rc, proc = "completed", None, -1, None
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0
    with out.open("wb") as fo, err.open("wb") as fe:
        try:
            proc = subprocess.Popen([OPENCODE, "run", "-m", model, "--format", "json", prompt],
                                    cwd=run, stdout=fo, stderr=fe, creationflags=flags)
            rc = proc.wait(timeout=timeout)
            if rc != 0:
                status, error = "failed", f"agent rc={rc}"
        except subprocess.TimeoutExpired:
            status, error, rc = "timeout", f"agent timeout after {timeout}s", 124
            _kill_tree(proc.pid if proc else None)
            if proc is not None:
                try:
                    proc.wait(timeout=10)
                except Exception:                       # noqa: BLE001
                    pass
        except Exception as e:                          # noqa: BLE001
            status, error = "error", f"{type(e).__name__}: {e}"
            _kill_tree(proc.pid if proc else None)
    return {"status": status, "exit_code": rc, "elapsed": time.time() - t0,
            "out": out, "err": err, "error": error,
            "pid": proc.pid if proc else None}


def _round_outcome(info: dict, factor_file: Path) -> tuple[bool, str]:
    """单轮是否产出合法因子（纯函数，供主循环跳过 + self-test 变红回归）。

    🔴 超时/失败轮必须被识别为 not ok ⇒ 主循环跳过它继续下一轮，绝不毁整批。
    """
    if info["status"] != "completed":
        return False, info.get("error") or f"status={info['status']}"
    if not factor_file.exists():
        return False, f"no {factor_file.name} produced"
    return True, ""


def _summarize_events(path: Path) -> dict:
    tot = {"input": 0, "output": 0, "reasoning": 0, "cache_read": 0, "cost": 0.0}
    nsteps = ntools = rate = 0
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            ev = json.loads(line)
        except Exception:                                   # noqa: BLE001
            continue
        t, part = ev.get("type"), ev.get("part", {})
        if t == "step_finish":
            nsteps += 1
            tk = part.get("tokens", {}) or {}
            tot["input"] += tk.get("input", 0) or 0
            tot["output"] += tk.get("output", 0) or 0
            tot["reasoning"] += tk.get("reasoning", 0) or 0
            tot["cache_read"] += (tk.get("cache", {}) or {}).get("read", 0) or 0
            tot["cost"] += part.get("cost", 0) or 0
        elif t == "tool_use":
            ntools += 1
        if '"status":"error"' in line.lower() and "rate" in line.lower():
            rate += 1
    tot.update(steps=nsteps, tools=ntools, rate=rate)
    return tot


def _oracle_verify(factor: str, run: Path) -> dict | None:
    # 🔴 oracle 按本栈绝对路径注入（HERE = apps/research_lab/ts），不靠 cwd 找，
    #    杜绝被 research-lab skill 带偏跨栈跑横截面 _oracle.py。
    cp = subprocess.run([PY, str(HERE / "ts_oracle.py"), factor], cwd=run,
                        capture_output=True, text=True, encoding="utf-8", errors="replace")
    m = re.search(r"METRICS=(\{.*?\})", cp.stdout)
    if not m:
        return None
    try:
        met = json.loads(m.group(1))
    except json.JSONDecodeError:
        return None
    # 🔴 缺陷9：key 集不匹配（如误跑横截面 oracle 的 IC/days 系列）⇒ 自验无效。
    if not isinstance(met, dict) or not TS_ORACLE_KEYS.issubset(met.keys()):
        return None
    return met


def _emit(log: Path, msg: str) -> None:
    print(msg, flush=True)
    with log.open("a", encoding="utf-8") as fh:
        fh.write(msg + "\n")


def _self_test(panel_path: Path) -> int:
    """本地自检（不烧 OpenCode）：dev 切分 / 模板占位符 / 自验终验口径一致。"""
    print("=== ts driver self-test（不起 OpenCode）===")
    ok = True
    full = T.load_panel(str(panel_path))
    dev = full.loc[(slice(None), slice(DEV_START, DEV_END)), :]
    dev_end = dev.index.get_level_values(1).max()
    full_end = full.index.get_level_values(1).max()
    print(f"full={full.shape} end={full_end}  dev={dev.shape} end={dev_end}")
    c1 = not dev.empty and dev_end < full_end
    print(f"  {'PASS' if c1 else 'FAIL'}  dev 段严格早于 full 末尾（信息隔离）")
    ok &= c1

    # 回归：内存守卫路径探测必须指向含 scripts/v2/内存守卫.py 的仓库根
    # （2026-11-23 踩过：parents[2] 在此工作区层级=E:\，守卫拼成 E:\scripts\v2\… fail-closed）
    c0 = (ROOT / "scripts" / "v2" / "内存守卫.py").exists()
    print(f"  {'PASS' if c0 else 'FAIL'}  内存守卫路径探测（ROOT={ROOT}）")
    ok &= c0

    tmpl = _fill_tmpl(1, " ".join(str(c) for c in full.columns), len(full.columns), "test")
    leftover = re.findall(r"@@[A-Z]+@@", tmpl)
    c2 = not leftover
    print(f"  {'PASS' if c2 else 'FAIL'}  模板占位符全部填充（残留={leftover}）")
    ok &= c2

    # 口径一致性：小面板上，同一因子在 dev（oracle 段）与 full（终验 is_all 段）TS_ann 逐位一致
    old_perm = T.PERM_N
    T.PERM_N = 3  # 自检求快；TS_ann 与 perm 无关
    syms = list(full.index.get_level_values(0).unique())[:5]
    small = full[full.index.get_level_values(0).isin(syms)].copy()
    dsmall = small.loc[(slice(None), slice(DEV_START, DEV_END)), :]
    # 简单动量因子（无前视：shift(1) 起）
    c = T.to_wide(dsmall, "$close")
    mom = (c / c.shift(24) - 1.0)
    e = np.clip(mom, -1, 1)
    s = mom.abs()
    df = pd.DataFrame({"exposure": e.stack(), "score": s.stack()})
    df.index.names = ["datetime", "instrument"]
    df = df.swaplevel().sort_index().reindex(dsmall.index)
    m_dev, _ = T.evaluate_factor(df, dsmall)
    # 全窗口同因子
    cf = T.to_wide(small, "$close")
    momf = (cf / cf.shift(24) - 1.0)
    ef = np.clip(momf, -1, 1)
    sf = momf.abs()
    dff = pd.DataFrame({"exposure": ef.stack(), "score": sf.stack()})
    dff.index.names = ["datetime", "instrument"]
    dff = dff.swaplevel().sort_index().reindex(small.index)
    m_full, _ = T.evaluate_factor(dff, small)
    diff = abs(float(m_dev["TS_ann"]) - float(m_full["TS_ann"]))
    c3 = diff < 1e-9 and np.isfinite(diff)
    print(f"  {'PASS' if c3 else 'FAIL'}  自验dev TS_ann == 终验full(is_all) TS_ann "
          f"（diff={diff:.2e}; dev={m_dev['TS_ann']:+.6f} full={m_full['TS_ann']:+.6f}）")
    ok &= c3
    T.PERM_N = old_perm

    # ts_oracle / ts_verify 可 import
    try:
        import ts_oracle  # noqa: F401
        import ts_verify  # noqa: F401
        import ts_gate  # noqa: F401
        c4 = True
    except Exception as e:  # noqa: BLE001
        print(f"  import 失败: {e}")
        c4 = False
    print(f"  {'PASS' if c4 else 'FAIL'}  ts_oracle/ts_verify/ts_gate 可 import")
    ok &= c4

    # 缺陷9 回归：TS_ORACLE_KEYS 校验器必须能判红「横截面 oracle 的 METRICS」。
    # 用 monkeypatch subprocess.run 注入一份 IC/days 系列的假 METRICS，确认被拒。
    import unittest.mock as _mock
    _fake_wrong = _mock.Mock(returncode=0,
                             stdout='METRICS={"IC":0.1,"net_ann":0.2,"days":100}')
    with _mock.patch.object(subprocess, "run", return_value=_fake_wrong):
        c5 = _oracle_verify("factor_fake.py",HERE) is None
    # 再验一份 key 齐全的真序列应通过（TS_* 三键）
    _fake_right = _mock.Mock(returncode=0, stdout='METRICS={"TS_score":1.0,"TS_ann":0.1,"TS_pass_seg":2}')
    with _mock.patch.object(subprocess, "run", return_value=_fake_right):
        c5 = c5 and (_oracle_verify("factor_fake.py", HERE) is not None)
    print(f"  {'PASS' if c5 else 'FAIL'}  缺陷9 key 校验：横截面 METRICS 被拒 / TS_* 通过")
    ok &= c5

    # 🔴 超时容错回归（2026-11-23）：_call_agent 必须捕获 TimeoutExpired 不抛出，
    #    _round_outcome 必须把 timeout 判为不可产出 ⇒ 主循环跳过、不毁整批。
    # 用 monkeypatch 让 Popen().wait() 抛 TimeoutExpired，验 _call_agent 返回 timeout 状态。
    def _fake_timeout(*_a, **_kw):
        raise subprocess.TimeoutExpired(cmd="opencode", timeout=1)
    # 🔴 2026-11-24：超时容错回归针对 legacy 冷启路径（serve 路径走 serve_round，
    #   其超时由 serve_bridge 自己保证；此处只验旧路径未被破坏，可回滚对拍）。
    _drv_old = DRIVER
    globals()["DRIVER"] = "legacy"
    try:
        with _mock.patch.object(subprocess, "Popen") as _pop:
            _pop.return_value.wait.side_effect = _fake_timeout
            _pop.return_value.pid = 12345
            with _mock.patch.object(sys.modules[__name__], "_kill_tree"):
                info = _call_agent("prompt", HERE, 99, "fake-model", timeout=1)
            c6 = (info["status"] == "timeout" and info["exit_code"] == 124)
    finally:
        globals()["DRIVER"] = _drv_old
    print(f"  {'PASS' if c6 else 'FAIL'}  超时容错·_call_agent 捕获 TimeoutExpired 不抛栈 "
          f"（status={info['status']}）")
    ok &= c6

    # _round_outcome 对 timeout / 失败 / 缺因子 判 False，对 completed+有因子判 True（能变红）
    import tempfile as _tf
    with _tf.TemporaryDirectory() as _td:
        _ff = Path(_td) / "factor_r1.py"
        c7 = (
            not _round_outcome({"status": "timeout", "error": "agent timeout"}, _ff)[0]
            and not _round_outcome({"status": "failed", "error": "rc=1"}, _ff)[0]
            and not _round_outcome({"status": "completed"}, _ff)[0]
        )
        _ff.write_text("# fake factor\n", encoding="utf-8")
        c7 = c7 and _round_outcome({"status": "completed"}, _ff)[0]
    print(f"  {'PASS' if c7 else 'FAIL'}  超时容错·_round_outcome 失败轮判跳过/成功轮判产出")
    ok &= c7

    print(f"SELFTEST: {'ALL PASS' if ok else 'FAILED'}")
    return 0 if ok else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="时序多空栈 · 原生多轮 driver")
    ap.add_argument("--rounds", type=int, default=6)
    ap.add_argument("--panel", required=True, help="全窗口面板 parquet（dev+held-out）")
    ap.add_argument("--ignore-memory", action="store_true")
    ap.add_argument("--model", default=MODEL,
                    help="OpenCode 模型；留空 = 启动时探活自动选**免费**模型"
                         "（model_select.resolve；全不可用则 fail-closed，不回落付费）")
    ap.add_argument("--timeout", type=int, default=1200,
                    help="单轮 agent 超时秒数（超时只跳本轮，不毁整批）")
    ap.add_argument("--self-test", action="store_true", help="本地自检，不烧 OpenCode")
    a = ap.parse_args(argv)

    panel = Path(a.panel)
    if not panel.exists():
        print(f"缺全窗口面板：{panel}")
        return 2
    if a.self_test:
        return _self_test(panel)

    rc = _memory_gate(a.ignore_memory)
    if rc != 0:
        return rc
    _warn_prod_window()

    # 🔴 2026-12-04 缺省模型失效修复：启动时探活（fail-closed：无免费可用就退出，绝不回落付费）
    try:
        a.model = model_select.resolve(a.model or None, log=lambda m: print(m))
    except model_select.ModelUnavailable as e:
        print(f"✗ 无可用免费模型，拒绝启动（不回落付费模型）：\n{e}")
        return 2

    full = T.load_panel(str(panel))
    dev = full.loc[(slice(None), slice(DEV_START, DEV_END)), :]
    if dev.empty:
        print("全窗口面板无 dev 段数据")
        return 2

    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    run = RUNS / ("ts-" + ts)
    run.mkdir(parents=True, exist_ok=True)
    dev.to_parquet(run / "dev_panel.parquet")
    cols_str = " ".join(str(c) for c in full.columns)
    log = run / "driver_log.txt"
    ledger = run / "llm_calls.jsonl"
    rounds_f = run / "rounds.jsonl"
    status_f = run / "round_status.jsonl"       # 缺陷修复：逐轮状态账（含失败轮）

    _emit(log, f"=== ts native driver start rounds={a.rounds} model={a.model} timeout={a.timeout}s ===")
    _emit(log, f"run={run} panel={panel} full={full.shape} dev={dev.shape} "
               f"dev_end={dev.index.get_level_values(1).max()} PERM_N={T.PERM_N}")
    feedback = _feedback_block(1, None, [])
    ok_rounds = 0
    stop_reason = ""                       # 非空 = 因重复而提前停（老板 §4 停下规则）
    seen: dict = {}                        # sha256 -> 轮号
    history: list = []                     # [{round, sha, mechanism, hypothesis, path, metrics}]
    for r in range(1, a.rounds + 1):
        _emit(log, f"--- ROUND {r} start ---")
        prompt = _fill_tmpl(r, cols_str, len(full.columns), feedback)
        factor_file = run / f"factor_r{r}.py"
        info, ok, reason = _one_round_call(r, run, prompt, a.model, a.timeout,
                                           ledger, log, factor_file)

        # 🔴 2026-12-04 重复检测：与本轮之前的任一 factor 字节相同 ⇒ 不算产出，重试一次
        sha = _sha256_file(factor_file) if ok else ""
        dup_of = _is_duplicate(sha, seen) if ok else None
        if ok and dup_of is not None:
            archive = run / f"dup_r{r}_{sha[:8]}.py"
            shutil.copy2(factor_file, archive)
            _emit(log, f"R{r} DUPLICATE（与 r{dup_of} 字节相同 sha={sha[:16]}）"
                       f"⇒ 存档 {archive.name}，带「必须换机制」重试一次")
            with status_f.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"round": r, "status": "duplicate", "ok": False,
                                     "dup_of": dup_of, "sha256": sha,
                                     "elapsed_s": round(info["elapsed"], 1)},
                                    ensure_ascii=False) + "\n")
            retry_feedback = _feedback_block(
                r, history[-1] if history else None, history, dup_of=dup_of, dup_sha=sha)
            info, ok, reason = _one_round_call(
                r, run, _fill_tmpl(r, cols_str, len(full.columns), retry_feedback),
                a.model, a.timeout, ledger, log, factor_file, label=" retry")
            if ok:
                sha = _sha256_file(factor_file)
                dup_of = _is_duplicate(sha, seen)

        if not ok:
            with status_f.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"round": r, "status": info["status"], "ok": False,
                                     "error": reason, "pid": info["pid"],
                                     "elapsed_s": round(info["elapsed"], 1)}, ensure_ascii=False) + "\n")
            _emit(log, f"R{r} SKIP（{info['status']}: {reason}）→ 继续下一轮，不毁整批")
            feedback = f"上轮(r{r})失败（{reason}），本轮先保证可执行、index 对齐。"
            continue

        if dup_of is not None:
            # 重试后仍与历史字节相同 ⇒ 按老板 §4 停下规则立即停，不烧后面的轮次
            stop_reason = f"r{r} 与 r{dup_of} 字节相同（sha={sha[:16]}），重试后仍重复"
            with status_f.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"round": r, "status": "duplicate_stop", "ok": False,
                                     "dup_of": dup_of, "sha256": sha,
                                     "elapsed_s": round(info["elapsed"], 1)},
                                    ensure_ascii=False) + "\n")
            _emit(log, f"R{r} DUPLICATE-STOP：{stop_reason} ⇒ 停止后续轮次")
            break

        metrics = _oracle_verify(factor_file.name, run)
        _emit(log, f"R{r} oracle_dev={json.dumps(metrics, ensure_ascii=False)}")
        mech = _meta_of(factor_file, "MECHANISM")
        hyp = _meta_of(factor_file, "HYPOTHESIS")
        with status_f.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"round": r, "status": "completed", "ok": True,
                                 "has_metrics": bool(metrics), "sha256": sha,
                                 "mechanism": mech,
                                 "elapsed_s": round(info["elapsed"], 1)}, ensure_ascii=False) + "\n")
        with rounds_f.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"round": r, "dev_metrics": metrics,
                                 "status": info["status"], "exit_code": info["exit_code"],
                                 "sha256": sha, "mechanism": mech, "hypothesis": hyp,
                                 "elapsed_s": round(info["elapsed"], 1)}, ensure_ascii=False) + "\n")
        seen[sha] = r
        history.append({"round": r, "sha": sha, "mechanism": mech, "hypothesis": hyp,
                        "path": str(factor_file), "metrics": metrics})
        feedback = _feedback_block(r + 1, history[-1], history)
        ok_rounds += 1
        _emit(log, f"--- ROUND {r} done ---（sha={sha[:16]} mechanism={mech}）")

    _emit(log, f"=== 各轮完成 {ok_rounds}/{a.rounds}；进入终验 ===")

    # 🔴 缺陷修复：全轮失败（一个因子都没产出）才 rc=1；部分失败照常终验收口。
    if ok_rounds == 0:
        _emit(log, "✗ 全部轮次失败（无合法因子产出）⇒ 无需终验，rc=1")
        print(f"\nrun={run}\n✗ 全部 {a.rounds} 轮均失败，无因子可验（失败轮见 {status_f}）")
        return 1

    _emit(log, "=== 终验：全窗口 + OOS 四门守门（agent 看不到）===")
    v = subprocess.run([PY, str(HERE / "ts_verify.py"), str(run), "--panel", str(panel)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    _emit(log, v.stdout[-4000:])
    verdicts = run / "verdicts.jsonl"
    # fail-closed：终验失败或 verdicts 空 ⇒ 绝不报成功
    if v.returncode != 0:
        _emit(log, f"✗ 终验 rc={v.returncode}: {v.stderr[-500:]}")
        print(f"\nrun={run}\n✗ 终验失败 rc={v.returncode}，OOS 守门未产出，禁止当成功交付")
        return v.returncode if v.returncode > 0 else 1
    if not verdicts.exists() or verdicts.stat().st_size == 0:
        _emit(log, "✗ 终验 rc=0 但 verdicts.jsonl 缺失/空 ⇒ fail-closed")
        print(f"\nrun={run}\n✗ verdicts.jsonl 缺失/空，禁止当成功交付")
        return 1
    _emit(log, "=== ts native driver done ===")
    if stop_reason:
        _emit(log, f"⚠ 因重复提前停止：{stop_reason}（后续轮次未跑）")
    print(f"\nrun={run}\n判档见 {verdicts}")
    if stop_reason:
        print(f"⚠ 因重复提前停止：{stop_reason}（rc=3；已跑轮次的终验读数仍有效）")
    if DRIVER == "serve":
        sys.path.insert(0, str(HERE.parent))
        from serve_bridge import close_server
        close_server()
    return 3 if stop_reason else 0


if __name__ == "__main__":
    sys.exit(main())
