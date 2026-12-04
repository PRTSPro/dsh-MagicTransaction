# -*- coding: utf-8 -*-
"""研究工场 · 原生多轮 driver（B 方向：OpenCode 运行时驱动，无需 Docker/LiteLLM/rdagent）。

> ⚠️ **非默认入口·遗留通道**（2026-11-27 老板令）：P0 默认入口 = `rd_loop.py`（RD-Agent 骨架）。
> 本文件只在 `cli.py native-run --engine serve|legacy` 时被显式调用，用于保留 OpenCode 通道；
> 它的 LLM 走 OpenCode 命名空间（缺省**空**= 启动时 `model_select.resolve()` 探活挑一个免费模型；
> 2026-12-04 之前写死的 `opencode-go/hy4-flash-free` 已不在 OpenCode Go 套餐），
> 与 rd 主链的本地 API（`model_picker.BASE`）**不是同一条**。

四层架构：
  认知层 = OpenCode agent（本 driver 每轮调一次，轮间传 dev-only feedback）
  执行层 = agent 自写的 factor_rN.py
  评价层 = _oracle.py（agent 自验，dev-only）+ native_verify.py（driver 终验，全窗口 + OOS 守门）
  记账层 = llm_calls.jsonl（事件流 tokens/cost）+ rounds.jsonl + verdicts.jsonl

🔴 信息隔离（本次核心）：agent 工作目录 = run 目录，只放 dev_panel.parquet；
   全窗口面板（含 OOS）由 driver 从 --panel 独占持有，只在终验 native_verify 时用，agent 看不到。

内存闸：起手跑 scripts\v2\内存守卫.py --check（>85% fail-closed），复用旧栈 PROD_WINDOWS 提示。

用法（>5min，必须后台跑）：
  python native_driver.py --rounds 2 --panel <全窗口面板.parquet>
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import model_select  # noqa: E402  （同目录；免费优先 + 探活 + fail-closed）

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "apps" / "research_lab"
WORK = Path(os.environ.get("ADATA_RESEARCH_WORK", str(ROOT / "工作区" / "研究工场")))
RUNS = WORK / "runs"
OPENCODE = os.environ.get("ADATA_OPENCODE_CMD",
                          r"C:\Users/<user>\AppData\Roaming\npm\opencode.cmd")
# 🔴 2026-12-04 缺省模型失效修复：不再写死 `hy4-flash-free`（已不在 OpenCode Go 套餐）。
#   空串 = main() 里用 `model_select.resolve()` 探活挑一个**免费**模型；全不可用 ⇒ fail-closed。
MODEL = os.environ.get("ADATA_RESEARCH_MODEL", "")
# 🔴 2026-11-24 驱动形态切换（老板令：常驻 serve 多轮复用，去每轮冷启）：
#   ADATA_RESEARCH_DRIVER=serve（默认）→ 常驻一个 opencode serve，每轮新建 session；
#   =legacy → 旧 `opencode run` 每轮冷启子进程（完整保留，供可证伪对拍/回滚）。
# 两条路径的返回结构与判据完全一致（serve_bridge.self_test 已逐位对拍）。
DRIVER = os.environ.get("ADATA_RESEARCH_DRIVER", "serve").strip().lower()
PY = sys.executable
# 生产日更窗口（沿用旧栈 cli.py 的口径，研究轮次撞上只 WARN 不阻断）
PROD_WINDOWS = ((8, 25, 8, 55), (11, 10, 11, 25), (15, 10, 15, 25))
MIN_DEV_DAYS = 250
# 🔴 自验 oracle 必需 key（横截面栈）：agent 若跑错 oracle（如误用时序栈 TS_*），
# key 集必然对不上。判据变严——缺键即标记本轮自验无效，绝不静默当成功。
ORACLE_KEYS = {"IC", "ICIR", "net_ann", "mdd", "days", "coverage"}

TASK_TMPL = """你是量化研究员，为 USDT 永续{freq_label}横截面写因子。

## 本轮任务
写一个文件 `factor_r{r}.py`，内含 `calculate_factor(panel)` → 与 panel 同 index 的 float Series。
panel: DataFrame, index=MultiIndex(instrument,datetime)，列名如下（{n_cols} 列）:
{cols}
只用当前 bar（{bar_label}）及之前数据；时序算子先 groupby(level='instrument')；向量化 pandas/numpy，禁止前视。

## 探索方向（盲评，2026-11-23）
目标是发现**新的、经济上有意义的稳健 alpha**，不是把读数调到某个数字。
- 我不会告诉你任何评分公式、阈值或合格线；**不要针对任何具体阈值/分数调参或优化**。
- 请用你的领域知识提出有经济逻辑的机制，关注信号在不同时间段的稳健性，而不是把单一指标做高。
- 若发现自己只是在给同一个已知机制换参数/换皮，请换一个完全不同的机制再试。

## 🔴 内存纪律（硬要求，违反会拖垮整台机器）
面板有 **{n_rows} 行 × {n_cols} 列**（dev 段），一列 float64 就占 {mb_per_col:.0f} MB。
2026-11-24 两次事故都是探索脚本吃掉 9~12 GB 提交内存、把整机 commit 打穿导致死机：
- **单脚本提交内存必须 < {mem_cap_mb} MB**。超了会被进程级硬闸拦成 MemoryError（不影响机器，但你这轮白干）。
- **一次只算一个候选因子**。禁止把 N 个候选因子全部算出来存进 list/dict 再比（事故脚本就是这么爆的：
  17 个候选全驻留）。
- **禁止 `groupby(level='instrument')[col].transform(lambda x: x.rolling(w).mean())`** ——
  groupby.transform 配 lambda 在 500 多个标的上产生巨量中间副本。改用**宽表**：
  `close.unstack('instrument').rolling(w).mean().stack()`（或先 `unstack()` 再整表 rolling）。
- 算完立刻 `del` 大对象、必要时 `gc.collect()`；不要保留中间宽表。
- 分块扫描（按 instrument 或按时间切片）而不是一次把全表拉成宽表。

## 自验闭环
写完后，**必须**运行（dev 面板已放在当前目录 dev_panel.parquet）:
  & "{py}" "{app}\\_oracle.py" factor_r{r}.py
读它输出的 METRICS={{...}}，用它定性判断因子是否有稳定预测力与经济意义（最多试 3 次）。
最后输出一行: FINAL_METRICS={{...}} 和一句因子逻辑中文说明。

## 已探索的机制（round 1 无；避免重复劳动）
{feedback}

## 硬要求
- 只写 factor_r{r}.py（可写临时探针但要清理），不碰其它文件、不联网、不 pip install。
- 目录里只有 dev_panel.parquet（dev 段），**不要去找什么 OOS/全窗口面板——没有，也别问**。
- 输出中文说明。
"""


def _freq_labels(bars_year: int) -> tuple[str, str]:
    """按一年 bar 数返回 (freq_label, bar_label)。日频(365)→'日频'/'t 日'，逐位不变。"""
    if bars_year > 365:
        hours_per_bar = 8760 // bars_year if bars_year <= 8760 else 0
        return ((f"{hours_per_bar}小时", f"当前 {hours_per_bar}h bar") if hours_per_bar >= 1
                else (f"{bars_year}bar/年", "当前 bar"))
    return "日频", "t 日"


def _memory_gate(ignore: bool) -> int:
    """启动前自检：物理 85% 红线（原有）+ **commit/页文件红线**（2026-11-24 崩溃事故后加）。

    🔴 为什么加第二道：2026-11-24 11:16 那轮物理内存自检 **69.2% 就放行**了，90 秒后整机
    commit 打满 99.9%、dwm/sshd 全挂、只能按电源键。物理占用看不到 commit 天花板，必须分开判。
    """
    if ignore or os.environ.get("ADATA_RESEARCH_LAB_IGNORE_MEMORY") == "1":
        print("⚠️ 已跳过内存红线自检（留痕用，别当默认）")
        return 0
    guard = ROOT / "scripts" / "v2" / "内存守卫.py"
    cp = subprocess.run([PY, str(guard), "--check"], capture_output=True, text=True,
                        encoding="utf-8", errors="replace")
    tail = (cp.stdout or cp.stderr or "").strip().splitlines()[-1:] or [""]
    if cp.returncode != 0:
        print(f"✗ 内存红线：占用已超 85%（{tail[0]}）⇒ 不启动研究轮次")
        return 3
    print(f"✓ 内存自检：{tail[0]}")
    ok, msg = _commit_gate()
    print(("✓ " if ok else "✗ ") + msg)
    if not ok:
        print("✗ commit 红线 ⇒ 不启动研究轮次（先等内存回落，或加页文件）")
        return 3
    return 0


def _commit_gate() -> tuple[bool, str]:
    """commit（页文件）红线：剩余可提交 < 4 GB 或使用率 > 85% ⇒ 不安全。"""
    if str(APP) not in sys.path:
        sys.path.insert(0, str(APP))
    try:
        import mem_guard as _mg
        snap = _mg.commit_snapshot()
        ok, why = _mg.runtime_ok(snap)
        return ok, _mg.describe(snap) + ("" if ok else f" ⇒ {why}")
    except Exception as e:                                 # noqa: BLE001
        # 采样本身失败不能当"安全"，但也不能因此永久卡死：明确 WARN 并放行（留痕）
        return True, f"commit 自检不可用（{type(e).__name__}: {e}）⇒ 仅凭物理红线放行"


def _warn_prod_window() -> None:
    now = datetime.now()
    for h1, m1, h2, m2 in PROD_WINDOWS:
        if (h1, m1) <= (now.hour, now.minute) <= (h2, m2):
            print(f"⚠️ 当前 {now:%H:%M} 落在生产加密日更窗口 {h1:02d}:{m1:02d}~{h2:02d}:{m2:02d}（不阻断）")


def _kill_tree(pid: int | None) -> None:
    """尽力杀掉进程树（含 opencode 派生的孙进程），避免超时/失败留孤儿。"""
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


def _call_agent(prompt: str, run: Path, r: int, timeout: int = 1200) -> dict:
    """跑一轮 agent。单轮超时/失败不抛出，返回结构化状态供主循环跳过容错。

    🔴 2026-11-23 缺陷3：原先 subprocess.run(timeout=1200) 抛 TimeoutExpired 未捕获，
    一次 R4 超时即整批 rc=1、R1–R3 成果不收口。现在失败只标记本轮、继续下一轮。

    🔴 2026-11-24 驱动形态分派：serve（默认）= 常驻 serve 多轮复用；legacy = 旧每轮冷启。
    两条路径都返回 {status,exit_code,elapsed,out,err,error,pid}，主循环/判据零改。
    """
    if DRIVER == "serve":
        from serve_bridge import serve_round
        return serve_round(prompt, run, r, MODEL, timeout, OPENCODE)
    if DRIVER != "legacy":
        raise ValueError(f"ADATA_RESEARCH_DRIVER 只接受 serve|legacy，收到 {DRIVER!r}")
    events = run / "events"
    events.mkdir(exist_ok=True)
    out = events / f"r{r}_stdout.jsonl"
    err = events / f"r{r}_stderr.txt"
    t0 = time.time()
    status, error, rc, proc = "completed", None, -1, None
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0
    with out.open("wb") as fo, err.open("wb") as fe:
        try:
            proc = subprocess.Popen([OPENCODE, "run", "-m", MODEL, "--format", "json", prompt],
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


def _summarize_events(path: Path) -> dict:
    tot = {"input": 0, "output": 0, "reasoning": 0, "cache_read": 0, "cost": 0.0}
    nsteps = ntools = rate = 0
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            ev = json.loads(line)
        except Exception:                               # noqa: BLE001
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


def _oracle_verify(factor: str, run: Path, mode: str = "ls") -> dict | None:
    cp = subprocess.run([PY, str(APP / "_oracle.py"), factor, "--mode", mode], cwd=run,
                        capture_output=True, text=True, encoding="utf-8", errors="replace")
    import re
    m = re.search(r"METRICS=(\{.*?\})", cp.stdout)
    if not m:
        return None
    try:
        met = json.loads(m.group(1))
    except Exception:                                  # noqa: BLE001
        return None
    # 🔴 缺陷9（同源加固）：key 集不匹配 ⇒ agent 跑错 oracle 或格式错误，
    # 返回 None 让主循环把该轮标为自验无效（不静默收口）。
    if not isinstance(met, dict) or not ORACLE_KEYS.issubset(met.keys()):
        return None
    return met


def _factor_signature(factor_file: Path) -> dict:
    """从因子源码提取『机制签名』：AST 用到的 numpy/pandas 算子 + 源码哈希。

    缺陷5：反馈只给『已探索机制清单』（盲评），不再回灌具体读数让 agent 优化分数。
    """
    sig = {"file": factor_file.name, "hash": None, "ops": []}
    try:
        src = factor_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return sig
    sig["hash"] = hashlib.sha256(src.encode("utf-8")).hexdigest()[:16]
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return sig
    ops = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            if node.value.id in ("np", "pd"):
                ops.add(f"{node.value.id}.{node.attr}")
    sig["ops"] = sorted(ops)
    return sig


def _feedback_from_signatures(signatures: list[dict]) -> str:
    if not signatures:
        return "（首轮，无已探索机制）"
    lines = ["已探索过的机制（避免重复换皮，请走不同方向）："]
    for i, s in enumerate(signatures, 1):
        lines.append(f"- 机制{i} [{s['file']}] 算子={','.join(s['ops']) or '自定义'} hash={s['hash']}")
    return "\n".join(lines)


def _emit(log: Path, msg: str) -> None:
    print(msg, flush=True)
    with log.open("a", encoding="utf-8") as fh:
        fh.write(msg + "\n")


def _mem_cap_mb() -> int:
    """agent 单脚本的提交内存上限（与 serve_bridge 的硬闸同源，只读不回写）。"""
    return int(os.environ.get("ADATA_RESEARCH_MEM_PER_PROC_MB", "4096"))


def _round_gate(r: int, log: Path) -> bool:
    """每轮开工前查一次 commit；越界就等（最多 5 次 × 60s），仍越界则跳过本轮。

    不在危险状态下继续加压 —— 这是 2026-11-24 事故的直接教训（当时无人值守地继续跑，
    物理 69.2% 放行、commit 已逼近上限，90 秒后整机死）。
    """
    for attempt in range(6):
        ok, msg = _commit_gate()
        if ok:
            if attempt:
                _emit(log, f"R{r} 内存已回落（等了 {attempt * 60}s）：{msg}")
            return True
        if attempt == 5:
            _emit(log, f"✗ R{r} 跳过：commit 仍越界（等满 300s）：{msg}")
            return False
        _emit(log, f"⚠️ R{r} commit 越界，等 60s 再查：{msg}")
        time.sleep(60)
    return False


def main(argv=None) -> int:
    global MODEL                     # 缺省模型在下面探活解析后回写（_call_agent 读模块级 MODEL）
    ap = argparse.ArgumentParser(description="研究工场 · 原生多轮 driver")
    ap.add_argument("--rounds", type=int, default=2)
    ap.add_argument("--panel", required=True, help="全窗口面板 parquet（dev+OOS）")
    ap.add_argument("--ignore-memory", action="store_true")
    ap.add_argument("--model", default=MODEL,
                    help="OpenCode 模型；留空 = 启动时探活自动选**免费**模型"
                         "（model_select.resolve；全不可用则 fail-closed，不回落付费）")
    ap.add_argument("--seed-file", default="",
                    help="种子文件（已探索机制排除清单 + 建议方向），首轮即注入；"
                         "缺省 = 完全盲评（旧行为）。文件会复制进 run 目录留痕")
    ap.add_argument("--timeout", type=int, default=2400,
                    help="单轮 agent 超时秒数（默认 2400s=40min —— 老板 2026-11-24 令"
                         "「因子挖掘本身就是一个长时间任务」；超时只标记本轮失败，不毁整批）")
    ap.add_argument("--mode", choices=("ls", "long"), default="ls",
                    help="评价口径：ls=多空组合（历史默认） / long=纯做多超额"
                         "（2026-11-24 老板令「切换方向，纯做多」）")
    a = ap.parse_args(argv)

    panel = Path(a.panel)
    if not panel.exists():
        print(f"缺全窗口面板：{panel}")
        return 2

    # 🔴 2026-12-04 缺省模型失效修复：启动探活（fail-closed，绝不回落付费模型）
    try:
        a.model = model_select.resolve(a.model or None, log=lambda m: print(m))
    except model_select.ModelUnavailable as e:
        print(f"✗ 无可用免费模型，拒绝启动（不回落付费模型）：\n{e}")
        return 2
    MODEL = a.model
    seed_text = ""
    seed_path = Path(a.seed_file) if a.seed_file else None
    if seed_path is not None:
        if not seed_path.exists():
            print(f"缺种子文件：{seed_path}")
            return 2
        seed_text = seed_path.read_text(encoding="utf-8", errors="replace").strip()
        if not seed_text:
            print(f"种子文件为空：{seed_path}")
            return 2
    rc = _memory_gate(a.ignore_memory)
    if rc != 0:
        return rc
    _warn_prod_window()

    import pandas as pd
    sys.path.insert(0, str(APP))
    # 🔴 频率自适应：必须在 import eval_core 之前（BARS_YEAR/H/H5 在导入时求值）。
    # 1h 面板不设 ⇒ 年化按 365 根/年算、放大 24 倍（2026-11-23 前靠人手 export，无判据守）。
    import freq_adapt
    freq_adapt.apply_env(panel)
    import eval_core
    full = eval_core.load_panel(panel)
    # 切 dev 段（agent 只看这段）
    dev = full.loc[(slice(None), slice(eval_core.DEV_START, eval_core.DEV_END)), :]
    if dev.empty:
        print("全窗口面板无 dev 段数据")
        return 2

    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    run = RUNS / ts
    run.mkdir(parents=True, exist_ok=True)
    dev.to_parquet(run / "dev_panel.parquet")
    # 频率自适应：把面板真实列清单与频率标签喂给 TASK_TMPL（默认日频，不改旧行为语义）。
    cols_str = " ".join(str(c) for c in full.columns)
    freq_label, bar_label = _freq_labels(eval_core.BARS_YEAR)
    log = run / "driver_log.txt"
    ledger = run / "llm_calls.jsonl"
    rounds_f = run / "rounds.jsonl"
    status_f = run / "round_status.jsonl"       # 缺陷3：逐轮状态账（含失败轮）
    progress_f = run / "driver_progress.jsonl"  # 缺陷2：父会话/守候 job 可追踪的进度台账
    sig_f = run / "discovered_signatures.json"  # 缺陷5：机制签名（盲评反馈源）

    _emit(log, f"=== native driver start rounds={a.rounds} model={a.model} timeout={a.timeout}s "
               f"mode={a.mode} ===")
    _emit(log, f"run={run} panel={panel} full={full.shape} dev={dev.shape}")
    if seed_text:
        (run / "seed.md").write_text(seed_text + "\n", encoding="utf-8")
        _emit(log, f"种子：{seed_path}（{len(seed_text)} 字符，已复制为 {run / 'seed.md'}）")
    signatures: list[dict] = []
    ok_rounds = 0
    for r in range(1, a.rounds + 1):
        _emit(log, f"--- ROUND {r} start ---")
        if not _round_gate(r, log):
            with status_f.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"round": r, "status": "mem_blocked", "ok": False,
                                     "error": "commit 越界，等 300s 仍不安全 ⇒ 跳过本轮"},
                                    ensure_ascii=False) + "\n")
            continue
        feedback = _feedback_from_signatures(signatures)
        if seed_text:
            # 种子常驻（不因轮次退出反馈）；已探索清单追加在后
            feedback = (seed_text + "\n\n" + feedback) if signatures else seed_text
        prompt = TASK_TMPL.format(r=r, py=PY, app=APP, min_days=MIN_DEV_DAYS,
                                  freq_label=freq_label, bar_label=bar_label,
                                  n_cols=len(full.columns), cols=cols_str,
                                  n_rows=len(dev),
                                  mb_per_col=len(dev) * 8 / 2**20,
                                  mem_cap_mb=_mem_cap_mb(),
                                  feedback=feedback)
        info = _call_agent(prompt, run, r, timeout=a.timeout)
        usage = _summarize_events(info["out"])
        _emit(log, f"R{r} agent status={info['status']} rc={info['exit_code']} "
                   f"pid={info['pid']} elapsed={info['elapsed']:.1f}s "
                   f"usage={json.dumps(usage, ensure_ascii=False)}")
        # 进度台账（缺陷2）：每轮起/止都记一条，父会话守候 job 可读
        with progress_f.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"round": r, "phase": "agent_done", "pid": info["pid"],
                                 "status": info["status"], "elapsed_s": round(info["elapsed"], 1),
                                 "ts": datetime.now().isoformat(timespec="seconds")},
                                ensure_ascii=False) + "\n")
        with ledger.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"round": r, "model": a.model, "elapsed_s": round(info["elapsed"], 1),
                                 "status": info["status"], "exit_code": info["exit_code"],
                                 "pid": info["pid"], **usage}, ensure_ascii=False) + "\n")
        # 🔴 缺陷3：单轮失败只标记、跳过，不毁整批（R1–R3 成果照常收口）
        # 🔴 2026-11-24 修：原条件是 `status != "completed" or not factor_file.exists()` ⇒ **超时轮
        #   即使 agent 已把 factor_rN.py 写完也整轮 SKIP**（实测 R1 09:52 交文件、10:00 超时被丢）。
        #   而终验 `native_verify.eval_all` 是扫目录里所有 factor_r*.py 的 ⇒ 两处口径打架：
        #   预验跳过、终验又评，feedback 也没进下一轮。现在改成：**只要文件在，就照评**，
        #   仅"没交文件"才 SKIP；超时轮标 partial 留痕。
        factor_file = run / f"factor_r{r}.py"
        if not factor_file.exists():
            reason = info.get("error") or f"no factor_r{r}.py produced"
            with status_f.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"round": r, "status": info["status"], "ok": False,
                                     "error": reason, "pid": info["pid"],
                                     "elapsed_s": round(info["elapsed"], 1)}, ensure_ascii=False) + "\n")
            _emit(log, f"R{r} SKIP（{info['status']}: {reason}）→ 继续下一轮，不毁整批")
            continue
        partial = info["status"] != "completed"
        if partial:
            _emit(log, f"⚠️ R{r} agent {info['status']}（{info.get('error') or ''}）"
                       f"但已交出 {factor_file.name} ⇒ 照评（标 partial）")
        metrics = _oracle_verify(factor_file.name, run, a.mode)
        _emit(log, f"R{r} oracle_dev_verify={json.dumps(metrics, ensure_ascii=False)}")
        if metrics is None:
            # 缺陷9：自验 METRICS 缺失或 key 集不符（疑似跑错 oracle/输出异常）。
            # 不静默：明确 WARN；因子不丢——终验 native_verify 是 fail-closed 权威。
            _emit(log, f"⚠️ R{r} 自验无效（METRICS 缺键/解析失败）；该轮 agent 反馈失真，"
                       f"因子保留交终验裁决")
        sig = _factor_signature(factor_file)
        signatures.append(sig)
        with status_f.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"round": r, "status": "partial" if partial else "completed",
                                 "ok": True, "has_metrics": bool(metrics), "signature": sig,
                                 "agent_status": info["status"],
                                 "elapsed_s": round(info["elapsed"], 1)}, ensure_ascii=False) + "\n")
        with rounds_f.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"round": r, "dev_metrics": metrics,
                                 "status": info["status"], "exit_code": info["exit_code"],
                                 "elapsed_s": round(info["elapsed"], 1),
                                 "signature": sig}, ensure_ascii=False) + "\n")
        ok_rounds += 1
        _emit(log, f"--- ROUND {r} done ---")
    sig_f.write_text(json.dumps(signatures, ensure_ascii=False, indent=2), encoding="utf-8")
    _emit(log, f"=== 各轮完成 {ok_rounds}/{a.rounds}；进入终验 ===")

    # 🔴 缺陷3：全轮失败（一个因子都没产出）才 rc=1；部分失败照常终验收口。
    if ok_rounds == 0:
        _emit(log, "✗ 全部轮次失败（无合法因子产出）⇒ 无需终验，rc=1")
        print(f"\nrun={run}\n✗ 全部 {a.rounds} 轮均失败，无因子可验（失败轮见 {status_f}）")
        return 1
    _emit(log, "=== 终验：全窗口 OOS 守门（agent 看不到这一步）===")
    rc_verify = subprocess.run([PY, str(APP / "native_verify.py"), str(run), "--panel", str(panel),
                                "--mode", a.mode],
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
    _emit(log, rc_verify.stdout[-4000:])
    verdicts = run / "verdicts.jsonl"
    # 🔴 fail-closed（2026-11-23）：终验子进程失败 ⇒ 不能当成功交付。
    # 真踩过：native_verify 漏 import argparse，终验 rc=1、OOS 守门根本没跑，
    # 旧代码只打 ⚠️ 却 return 0 ⇒ 没守门还报成功。这里必须返回非 0，并明说不可信。
    if rc_verify.returncode != 0:
        _emit(log, f"✗ 终验 rc={rc_verify.returncode}: {rc_verify.stderr[-500:]}")
        _emit(log, "=== native driver ABORT（终验失败，fail-closed；OOS 守门未产出）===")
        print(f"\nrun={run}\n✗ 终验失败 rc={rc_verify.returncode}，OOS 守门未产出，禁止当成功交付")
        return rc_verify.returncode if rc_verify.returncode > 0 else 1
    # 写后读回：rc=0 也要确认 verdicts.jsonl 真的落了非空文件（防静默不落库）
    if not verdicts.exists() or verdicts.stat().st_size == 0:
        _emit(log, "✗ 终验 rc=0 但 verdicts.jsonl 缺失/空 ⇒ fail-closed")
        print(f"\nrun={run}\n✗ verdicts.jsonl 缺失/空，禁止当成功交付")
        return 1
    # 部分失败：交付成功但明确列出失败轮（透明披露，不静默吞）
    failed = [json.loads(x) for x in status_f.read_text(encoding="utf-8").splitlines()
              if x.strip() and not json.loads(x).get("ok", True)]
    if failed:
        note = "部分轮失败：" + ", ".join(f"R{f['round']}({f['status']})" for f in failed)
        _emit(log, f"⚠️ {note}；已对 {ok_rounds} 个成功轮完成终验")
        print(f"⚠️ {note}（失败轮见 {status_f}）")
    _emit(log, "=== native driver done ===")
    print(f"\nrun={run}\n完成 {ok_rounds}/{a.rounds} 轮；判档见 {verdicts}")
    if DRIVER == "serve":
        from serve_bridge import close_server
        close_server()
    return 0


if __name__ == "__main__":
    sys.exit(main())
