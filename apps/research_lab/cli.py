# -*- coding: utf-8 -*-
"""研究工场 · 命令行入口（宿主侧编排）。

两套栈并存（2026-11-23 完全原生融合）：
  【推荐 · 原生栈】OpenCode 运行时驱动，无 Docker / LiteLLM / rdagent：
    cli.py native-doctor                 # 新栈依赖体检（opencode/面板/新资产）
    cli.py native-parity                 # 评价口径逐位对拍（eval_core vs crypto_runner）
    cli.py panel                         # ① 从加密 lake 导全窗口面板 parquet
    cli.py native-run --rounds 2         # ②③ 原生多轮（>5min，必须后台跑）
    cli.py gate --run latest             # ④ OOS 守门判档汇总（dev 过拟合在此暴露）
    cli.py native-verify --run latest    # 对指定 run 重跑全口径终验
  【第二赛道 · 时序多空】代码 apps/research_lab/ts\，口径与横截面完全正交，零耦合：
    cli.py ts-native-doctor              # 时序栈体检（归位资产/面板/零耦合）
    cli.py ts-native-selftest            # 四控+driver 自检（不烧 OpenCode）
    cli.py ts-native-run --rounds 6      # 时序多轮（>5min 后台；1h 面板）
    cli.py ts-native-verify --run latest # 时序终验（全窗口 + ts_gate 四门）
    cli.py ts-gate --run latest          # 时序四门判档汇总
    cli.py ts-parity                     # heldout↔侧账本逐位对拍（可证伪，带 --self-test）
    cli.py ts-perf                       # evaluate_factor 分段计时基线（诊断，不改生产语义）
  【回退 · Docker 栈】旧栈原位保留作证据/回退（不删，判据 F1/F6/F8 依赖）：
    doctor / h5 / run / selftest / parity / report（见各 cmd_ 函数）

数据落在 `工作区\\研究工场\\`（面板 `_panel\\` / 运行 `runs\\<ts>\\`）；仓库里只有代码。
密钥只从旧栈 `--env-file` 注入，**不落仓库**；原生栈用本机 opencode 登录态，无需密钥文件。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY = Path(sys.executable)          # 原生栈子进程用当前解释器（.venv），与旧栈 docker python 区分
APP = ROOT / "apps" / "research_lab"
WORK = Path(os.environ.get("ADATA_RESEARCH_WORK", str(ROOT / "工作区" / "研究工场")))
PANEL_DIR = WORK / "_panel"
H5_DIR = WORK / "_panel_h5"
RUNS_DIR = WORK / "runs"
# 时序多空栈（第二赛道）：代码在 apps/research_lab/ts\，产物落独立工作区目录（两赛道零耦合）
TS_APP = APP / "ts"
TS_WORK = Path(os.environ.get("ADATA_TS_WORK", str(ROOT / "工作区" / "研究工场_时序栈")))
TS_RUNS_DIR = TS_WORK / "runs"
TS_PANEL_DEFAULT = ROOT / "工作区" / "研究工场_多币赛道_20261119" / "_panel2" / "daily_pv.parquet"
IMAGE = os.environ.get("ADATA_RESEARCH_IMAGE", "adata-rdagent:1.0.0")
ENV_FILE = Path(
    os.environ.get("ADATA_RESEARCH_ENV", str(Path.home() / ".dsh" / "storages" / "research-lab" / "opencode.env"))
)

sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def _sh(cmd: list[str], **kw) -> int:
    print("$ " + " ".join(cmd))
    return subprocess.call(cmd, **kw)


def _docker(args: list[str], **kw) -> int:
    return _sh(["docker", *args], **kw)


def _mounts(extra: dict[str, str] | None = None) -> list[str]:
    """统一的挂载：app 只读 / 面板只读 / run 目录读写。"""
    out = ["-v", f"{APP}:/workspace:ro"]
    if H5_DIR.exists():
        out += ["-v", f"{H5_DIR}:/panel_h5:ro"]
    for host, cont in (extra or {}).items():
        out += ["-v", f"{host}:{cont}"]
    return out


# ------------------------------------------------------------------ commands
def cmd_doctor(_: argparse.Namespace) -> int:
    ok = True
    print(f"仓库       : {ROOT}")
    print(f"工作区     : {WORK}")
    print(f"镜像       : {IMAGE}")
    rc = _docker(["image", "inspect", IMAGE, "--format", "{{.Id}} {{.Size}}"], stdout=subprocess.DEVNULL)
    print(f"  镜像存在 : {'✅' if rc == 0 else '❌ 先 docker build -t ' + IMAGE + ' apps/research_lab/docker'}")
    ok &= rc == 0

    if ENV_FILE.exists():
        names = [
            ln.split("=", 1)[0]
            for ln in ENV_FILE.read_text(encoding="utf-8").splitlines()
            if "=" in ln and not ln.strip().startswith("#")
        ]
        print(f"  密钥文件 : ✅ {ENV_FILE}（键名 {names}）")
        ok &= "OPENAI_API_KEY" in names
    else:
        print(f"  密钥文件 : ❌ 缺 {ENV_FILE}（至少要有 OPENAI_API_KEY=...）")
        ok = False

    for label, p, optional in (
        ("面板 parquet", PANEL_DIR / "daily_pv.parquet", True),
        ("面板 h5", H5_DIR / "full" / "daily_pv.h5", True),
    ):
        if p.exists():
            print(f"  {label:<12}: ✅ {p}")
        else:
            # 面板是产出物，不是前置条件 ⇒ 缺了只提示"待生成"，不影响就绪判断
            print(f"  {label:<12}: ⚠️ 待生成 {p}" + ("（先跑 panel/h5）" if optional else ""))
    for mod in ("panel_crypto.py", "crypto_runner.py", "crypto_scen.py", "crypto_feedback.py",
                "llm_shim.py", "oc_backend.py", "selftest.py", "parity.py", "report.py",
                "docker/Dockerfile", "docker/loop.sh", "docker/panel_README.md", "README.md"):
        if not (APP / mod).exists():
            print(f"  ❌ 缺文件 {mod}")
            ok = False
    print("\n结论：" + ("✅ 就绪" if ok else "❌ 有待补项（见上）"))
    return 0 if ok else 1


def cmd_panel(a: argparse.Namespace) -> int:
    sys.path.insert(0, str(APP))
    from panel_crypto import export  # noqa: PLC0415

    # 2026-11-23 扩频：1h 面板落到 _panel_1h（日频仍落 _panel，行为逐位不变）
    out_dir = PANEL_DIR if a.freq == "1d" else (WORK / "_panel_1h")
    out_dir.mkdir(parents=True, exist_ok=True)
    # 全量与 debug 面板写同一个目录（debug 面板默认 = 全窗口，见 panel_crypto.export 的注释）
    return export(out_dir, out_dir, a.start, a.end, a.top, a.debug_start,
                  freq=a.freq, with_metrics=getattr(a, "with_metrics", False))


def cmd_h5(_: argparse.Namespace) -> int:
    """parquet → h5：挂 WORK 整层（容器要往 _panel_h5 写，只读挂载写不进去）。"""
    if not (PANEL_DIR / "daily_pv.parquet").exists():
        print("先跑 cli.py panel")
        return 2
    H5_DIR.mkdir(parents=True, exist_ok=True)
    return _docker(
        ["run", "--rm", "-v", f"{APP}:/workspace:ro", "-v", f"{WORK}:/work",
         IMAGE, "bash", "-lc",
         "python /workspace/parquet_to_h5.py --in /work/_panel --out /work/_panel_h5"],
    )


def cmd_selftest(a: argparse.Namespace) -> int:
    """契约自检：只需要面板 h5，不需要既有 run。"""
    if not (H5_DIR / "full" / "daily_pv.h5").exists():
        print("缺面板 h5：先 cli.py panel 再 cli.py h5")
        return 2
    args = ["run", "--rm", "--workdir", "/runs"]
    run = _resolve_run(a.run)
    if run is not None:
        args += _mounts({str(run): "/runs"})
    else:
        args += _mounts()
    args += [IMAGE, "python", "/workspace/selftest.py", "--panel", "/panel_h5/full/daily_pv.h5"]
    return _docker(args)


def cmd_parity(a: argparse.Namespace) -> int:
    run = _resolve_run(a.run)
    if run is None:
        print("parity 需要 run 目录（含 runner_metrics.jsonl 与 RD-Agent_workspace/*/result.h5）")
        return 2
    return _docker(
        ["run", "--rm", "--workdir", "/runs", *_mounts({str(run): "/runs"}),
         IMAGE, "bash", "-lc",
         f"PYTHONPATH=/workspace python /workspace/parity.py --run /runs {'--panel /runs/git_ignore_folder/factor_implementation_source_data/daily_pv.h5' if (run / 'git_ignore_folder').exists() else ''}"],
    )


#: 生产日更的加密窗口（本地时区）。研究工场跑一轮 ≈16~22 分钟、容器+Docker 会顶内存，
#: 撞上这些窗口会让 `内存守卫` 把生产日更挡在门外（2026-11-18 实测发生：08:45 catch-up 因内存 94.8% 拒启动）。
PROD_WINDOWS = ((8, 25, 8, 55), (11, 10, 11, 25), (15, 10, 15, 25))


def _memory_gate(ignore: bool) -> int:
    """内存红线闸（fail-closed）：占用 > 85% 就不启动，避免把生产日更挤掉。

    判据来源 = AGENTS.md 硬约束 8（内存红 85%，`scripts\\v2\\内存守卫.py --check`）。
    `ADATA_RESEARCH_LAB_IGNORE_MEMORY=1` 或 `--ignore-memory` = 硬跑的留痕口，别当默认。
    """
    if ignore or os.environ.get("ADATA_RESEARCH_LAB_IGNORE_MEMORY") == "1":
        print("⚠️ 已跳过内存红线自检（--ignore-memory / ADATA_RESEARCH_LAB_IGNORE_MEMORY=1）—— 留痕用，别当默认")
        return 0
    guard = ROOT / "scripts" / "v2" / "内存守卫.py"
    if not guard.exists():
        print(f"⚠️ 找不到内存守卫（{guard}）⇒ 不判；请手工确认内存余量")
        return 0
    cp = subprocess.run([sys.executable, str(guard), "--check"], capture_output=True, text=True,
                        encoding="utf-8", errors="replace")
    tail = (cp.stdout or cp.stderr or "").strip().splitlines()[-1:] or [""]
    if cp.returncode != 0:
        print(f"✗ 内存红线：占用已超 85%（{tail[0]}）⇒ 不启动研究轮次")
        print("  处置：①等占用降下来（Docker/子代理/长任务是常见大头）②确需硬跑加 --ignore-memory（留痕）")
        return 3
    print(f"✓ 内存自检：{tail[0]}")
    return 0


def _warn_prod_window() -> None:
    now = datetime.now()
    for h1, m1, h2, m2 in PROD_WINDOWS:
        if (h1, m1) <= (now.hour, now.minute) <= (h2, m2):
            print(f"⚠️ 当前 {now:%H:%M} 落在生产加密日更窗口（{h1:02d}:{m1:02d}~{h2:02d}:{m2:02d}）"
                  "—— 研究轮次会占内存/抢 CPU，建议错开（不阻断）")


def cmd_run(a: argparse.Namespace) -> int:
    if not ENV_FILE.exists():
        print(f"缺密钥文件：{ENV_FILE}")
        return 2
    if not (H5_DIR / "full" / "daily_pv.h5").exists():
        print("缺面板 h5：先 cli.py panel 再 cli.py h5")
        return 2
    rc_mem = _memory_gate(getattr(a, "ignore_memory", False))
    if rc_mem != 0:
        return rc_mem
    _warn_prod_window()
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    run = RUNS_DIR / ts
    run.mkdir(parents=True, exist_ok=True)
    print(f"run 目录：{run}")
    rc = _docker(
        ["run", "--rm", "--workdir", "/runs",
         "--env-file", str(ENV_FILE),
         "-e", "SHIM_PORT=8791",
         *_mounts({str(run): "/runs"}),
         IMAGE, "bash", "-lc",
         # 挂载是只读的 ⇒ 拷到 /tmp 再去 CRLF（Windows 侧文件可能是 CRLF，bash 会报 $'\r' 错）
         "cd /runs && cp /workspace/docker/loop.sh /tmp/loop.sh && sed -i 's/\\r$//' /tmp/loop.sh"
         f" && bash /tmp/loop.sh {a.loops}"],
    )
    print(f"\nrc={rc}；报告：python apps\\research_lab\\cli.py report --run {run}")
    return rc


def cmd_report(a: argparse.Namespace) -> int:
    sys.path.insert(0, str(APP))
    from report import build_report  # noqa: PLC0415

    run = _resolve_run(a.run)
    if run is None:
        print("缺 --run（或 run 目录都在工作区里，用最新一份：--run latest）")
        return 2
    text = build_report(run)
    out = run / "报告.md"
    out.write_text(text, encoding="utf-8")
    print(f"写出 {out}  {len(text):,} 字符")
    return 0


# --------------------------------------------------------------- 原生栈（B 方向）命令
NATIVE_ASSETS = [
    "eval_core.py", "oos_gate.py", "native_verify.py", "native_driver.py",
    "native_parity.py", "_oracle.py", "dedup.py",
]


def cmd_native_doctor(_: argparse.Namespace) -> int:
    """新栈依赖体检：只读，不花钱、不跑 docker。"""
    ok = True
    print(f"仓库       : {ROOT}")
    print(f"工作区     : {WORK}")
    # 新栈资产齐备
    miss = [f for f in NATIVE_ASSETS if not (APP / f).exists()]
    print(f"  新栈资产 : {'✅ 齐备' if not miss else '❌ 缺 ' + ', '.join(miss)}")
    ok &= not miss
    # opencode 入口（本机登录态，无需密钥文件）
    oc = os.environ.get("ADATA_OPENCODE_CMD", r"C:\Users/<user>\AppData\Roaming\npm\opencode.cmd")
    exists = Path(oc).exists()
    print(f"  opencode  : {'✅' if exists else '❌'} {oc}")
    ok &= exists
    rc = subprocess.run([oc, "--version"], capture_output=True, text=True,
                        encoding="utf-8", errors="replace", timeout=60)
    ver = (rc.stdout or rc.stderr or "").strip().splitlines()[-1:] or [""]
    print(f"    版本    : {ver[0]}")
    ok &= rc.returncode == 0
    # 面板（全窗口 parquet，必须含 OOS）
    panel = PANEL_DIR / "daily_pv.parquet"
    print(f"  全窗口面板: {'✅' if panel.exists() else '⚠️ 待生成 ' + str(panel)}" +
          ("（先 cli.py panel）" if not panel.exists() else ""))
    ok &= panel.exists()
    print("\n结论：" + ("✅ 原生栈就绪" if ok else "❌ 有待补项（见上）"))
    return 0 if ok else 1


def cmd_native_parity(_: argparse.Namespace) -> int:
    """评价口径逐位对拍：eval_core vs crypto_runner 原版（可证伪）。"""
    return _sh([str(PY), str(APP / "native_parity.py")], cwd=str(ROOT))


def cmd_native_run(a: argparse.Namespace) -> int:
    """原生多轮 driver（>5min，必须后台跑）；内存闸 fail-closed。"""
    rc_mem = _memory_gate(getattr(a, "ignore_memory", False))
    if rc_mem != 0:
        return rc_mem
    _warn_prod_window()
    panel = Path(a.panel) if getattr(a, "panel", None) else PANEL_DIR / "daily_pv.parquet"
    if not panel.exists():
        print(f"缺全窗口面板：{panel}（先 cli.py panel 或 --panel 指定）")
        return 2
    cmd = [str(PY), str(APP / "native_driver.py"),
           "--rounds", str(a.rounds), "--panel", str(panel)]
    if getattr(a, "ignore_memory", False):
        cmd.append("--ignore-memory")
    if getattr(a, "timeout", None):
        cmd.extend(["--timeout", str(a.timeout)])
    if getattr(a, "seed_file", ""):
        cmd.extend(["--seed-file", str(a.seed_file)])
    if getattr(a, "mode", "ls") != "ls":
        cmd.extend(["--mode", str(a.mode)])
    return _sh(cmd, cwd=str(ROOT))


def cmd_native_verify(a: argparse.Namespace) -> int:
    """对指定 run 重跑全口径终验（含 OOS 守门）。"""
    run = _resolve_run(a.run)
    if run is None:
        print("缺 --run（或 run 目录都在工作区里，用最新一份：--run latest）")
        return 2
    panel = Path(a.panel) if getattr(a, "panel", None) else PANEL_DIR / "daily_pv.parquet"
    if not panel.exists():
        print(f"缺全窗口面板：{panel}（先 cli.py panel 或 --panel 指定）")
        return 2
    cmd = [str(PY), str(APP / "native_verify.py"), str(run), "--panel", str(panel)]
    if getattr(a, "mode", "ls") != "ls":
        cmd.extend(["--mode", str(a.mode)])
    return _sh(cmd, cwd=str(ROOT))


def cmd_gate(a: argparse.Namespace) -> int:
    """OOS 守门判档汇总：读 run/verdicts.jsonl，按 verdict 计数；无则提示先 native-verify。"""
    run = _resolve_run(a.run)
    if run is None:
        print("缺 --run（--run latest 取最新）")
        return 2
    vf = run / "verdicts.jsonl"
    if not vf.exists():
        print(f"缺 {vf}（先 cli.py native-verify --run {run.name}）")
        return 2
    rows = [json.loads(ln) for ln in vf.read_text(encoding="utf-8").splitlines() if ln.strip()]
    import collections
    cnt = collections.Counter(r.get("verdict", {}).get("verdict", "?") for r in rows)
    print(f"run={run.name}  因子数={len(rows)}")
    for v in ("候选", "观察", "淘汰"):
        print(f"  {v}: {cnt.get(v, 0)}")
    # 缺陷4：去重后独立候选数（不是"几个马甲"）。优先读 verdicts 的 representative 标注。
    reps = [r.get("factor") for r in rows
            if r.get("verdict", {}).get("verdict") == "候选" and r.get("is_representative")]
    if any("is_representative" in r for r in rows):
        print(f"  ★ 去重后独立候选: {len(reps)}（{', '.join(str(x) for x in reps) or '无'}）"
              "  ← 这才是『发现了几个机制』")
        print("    马甲归属: " + (", ".join(f"{r['factor']}→{r['dup_of']}" for r in rows if r.get("dup_of")) or "无"))
    for r in rows:
        gd = r.get("verdict", {})
        dup = f" dup_of={r['dup_of']}" if r.get("dup_of") else ""
        print(f"  - {r.get('factor')}: {gd.get('verdict')} gates={gd.get('gates')}{dup}")
    # 候选≠上线；守门只做淘汰，绝不自签上线
    print("\n注：候选 ≠ 可上线，仍须 strategy backtest + verdict + 六级阶梯 + 人显式确认")
    return 0


# --------------------------------------------------------------- 时序多空栈（第二赛道）命令
TS_NATIVE_ASSETS = [
    "ts_core_eval.py", "ts_gate.py", "ts_oracle.py", "ts_verify.py",
    "ts_native_driver.py", "ts_selftest.py", "TASK_TMPL_TS",
]


def cmd_ts_native_doctor(_: argparse.Namespace) -> int:
    """时序栈依赖体检：只读，不花钱（零耦合核验 + 归位资产齐备）。"""
    ok = True
    print(f"时序栈代码 : {TS_APP}")
    print(f"时序栈产物 : {TS_WORK}（run 落工作区，不进 apps）")
    miss = [f for f in TS_NATIVE_ASSETS if not (TS_APP / f).exists()]
    print(f"  归位资产 : {'✅ 齐备' if not miss else '❌ 缺 ' + ', '.join(miss)}")
    ok &= not miss
    panel = TS_PANEL_DEFAULT
    print(f"  全窗口面板: {'✅' if panel.exists() else '⚠️ 缺 ' + str(panel)}")
    ok &= panel.exists()
    # 零耦合：ts_* 源码不得 import 横截面 eval_core/oos_gate/native_verify
    bad = []
    for f in TS_APP.glob("ts_*.py"):
        txt = f.read_text(encoding="utf-8")
        for banned in ("import eval_core", "import oos_gate", "import native_verify"):
            if banned in txt:
                bad.append(f"{f.name}:{banned}")
    print(f"  两赛道零耦合: {'✅' if not bad else '❌ ' + ', '.join(bad)}")
    ok &= not bad
    print("\n结论：" + ("✅ 时序原生栈就绪" if ok else "❌ 有待补项（见上）"))
    return 0 if ok else 1


def cmd_ts_native_run(a: argparse.Namespace) -> int:
    """时序栈原生多轮 driver（>5min 必须后台跑）；面板默认多币赛道 1h 全窗口。"""
    panel = Path(a.panel) if getattr(a, "panel", None) else TS_PANEL_DEFAULT
    if not panel.exists():
        print(f"缺全窗口面板：{panel}（--panel 指定 1h 面板 parquet）")
        return 2
    cmd = [str(PY), str(TS_APP / "ts_native_driver.py"),
           "--rounds", str(a.rounds), "--panel", str(panel)]
    if getattr(a, "ignore_memory", False):
        cmd.append("--ignore-memory")
    if getattr(a, "model", None):
        cmd.extend(["--model", str(a.model)])
    if getattr(a, "timeout", None):
        cmd.extend(["--timeout", str(a.timeout)])
    return _sh(cmd, cwd=str(ROOT))


def cmd_ts_native_verify(a: argparse.Namespace) -> int:
    """时序栈终验：对 run 重跑全窗口 + ts_gate 四门。"""
    run = _resolve_ts_run(a.run)
    if run is None:
        print("缺 --run（--run latest 取最新；--run <绝对路径> 指定）")
        return 2
    panel = Path(a.panel) if getattr(a, "panel", None) else TS_PANEL_DEFAULT
    if not panel.exists():
        print(f"缺全窗口面板：{panel}")
        return 2
    return _sh([str(PY), str(TS_APP / "ts_verify.py"), str(run), "--panel", str(panel)], cwd=str(ROOT))


def cmd_ts_native_selftest(a: argparse.Namespace) -> int:
    """时序栈四控自检 + driver 自检（不烧 OpenCode）。"""
    panel = Path(a.panel) if getattr(a, "panel", None) else TS_PANEL_DEFAULT
    rc1 = _sh([str(PY), str(TS_APP / "ts_native_driver.py"), "--self-test", "--panel", str(panel)], cwd=str(ROOT))
    rc2 = _sh([str(PY), str(TS_APP / "ts_selftest.py"), "--panel", str(panel)], cwd=str(ROOT))
    rc3 = _sh([str(PY), str(TS_APP / "ts_gate.py"), "--self-test"], cwd=str(ROOT))
    return rc1 or rc2 or rc3


def cmd_ts_gate(a: argparse.Namespace) -> int:
    """时序栈四门判档汇总：读 verdicts.jsonl 按 TS_* 判档。"""
    run = _resolve_ts_run(a.run)
    if run is None:
        print("缺 --run（--run latest 取最新）")
        return 2
    vf = run / "verdicts.jsonl"
    if not vf.exists():
        print(f"缺 {vf}（先 cli.py ts-native-verify --run {run.name}）")
        return 2
    rows = [json.loads(ln) for ln in vf.read_text(encoding="utf-8").splitlines() if ln.strip()]
    import collections
    cnt = collections.Counter(r.get("verdict", "?") for r in rows)
    print(f"run={run.name}  TS 因子数={len(rows)}")
    for v in ("候选", "观察", "淘汰"):
        print(f"  {v}: {cnt.get(v, 0)}")
    for r in rows:
        print(f"  - {r.get('factor')}: {r.get('verdict')} TS_score={r.get('TS_score')} "
              f"TS_ann={r.get('TS_ann')} gates={r.get('gates')}")
    print("\n注：候选 ≠ 可上线，仍须 strategy backtest + verdict + 六级阶梯 + 人显式确认")
    return 0


def cmd_ts_parity(a: argparse.Namespace) -> int:
    """时序栈 heldout_metrics↔侧账本逐位对拍（可证伪）。"""
    if getattr(a, "self_test", False):
        return _sh([str(PY), str(TS_APP / "ts_parity.py"), "--self-test"], cwd=str(ROOT))
    panel = Path(a.panel) if getattr(a, "panel", None) else TS_PANEL_DEFAULT
    cmd = [str(PY), str(TS_APP / "ts_parity.py"), "--panel", str(panel)]
    if getattr(a, "syms", None):
        cmd += ["--syms", str(a.syms)]
    return _sh(cmd, cwd=str(ROOT))


def cmd_ts_perf(a: argparse.Namespace) -> int:
    """时序栈 evaluate_factor 分段计时基线（诊断，不改生产语义）。"""
    panel = Path(a.panel) if getattr(a, "panel", None) else TS_PANEL_DEFAULT
    cmd = [str(PY), str(TS_APP / "ts_perf.py"), "--panel", str(panel)]
    if getattr(a, "syms", None):
        cmd += ["--syms", str(a.syms)]
    return _sh(cmd, cwd=str(ROOT))


def _resolve_ts_run(spec: str | None) -> Path | None:
    if not spec or spec == "latest":
        cands = sorted(p for p in TS_RUNS_DIR.glob("*") if p.is_dir()) if TS_RUNS_DIR.exists() else []
        return cands[-1] if cands else None
    p = Path(spec)
    return p if p.is_absolute() else (TS_WORK / p if (TS_WORK / p).exists() else p)


def _resolve_run(spec: str | None) -> Path | None:
    if not spec or spec == "latest":
        cands = sorted(p for p in RUNS_DIR.glob("*") if p.is_dir()) if RUNS_DIR.exists() else []
        return cands[-1] if cands else None
    p = Path(spec)
    return p if p.is_absolute() else (ROOT / p if (ROOT / p).exists() else p)


def main() -> int:
    ap = argparse.ArgumentParser(prog="research_lab", description="研究工场 · 假说产能流水线（原生栈 + Docker 回退栈）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    # ---- 原生栈（推荐；OpenCode 运行时，无 Docker/LiteLLM/rdagent）----
    sub.add_parser("native-doctor", help="新栈依赖体检（只读，不花钱）").set_defaults(fn=cmd_native_doctor)
    sub.add_parser("native-parity", help="评价口径逐位对拍（可证伪）").set_defaults(fn=cmd_native_parity)
    p = sub.add_parser("native-run", help="原生多轮（OpenCode agent，>5min 必须后台跑）")
    p.add_argument("--rounds", type=int, default=2)
    p.add_argument("--panel", default="", help="全窗口面板 parquet；默认 _panel/daily_pv.parquet（日频）")
    p.add_argument("--timeout", type=int, default=2400,
                   help="单轮 agent 超时秒（默认 2400=40min —— 老板 2026-11-24 令"
                        "「因子挖掘本身就是一个长时间任务」；超时只跳过本轮，不毁整批）")
    p.add_argument("--seed-file", default="",
                   help="种子文件（已探索机制排除 + 建议方向），首轮即注入；缺省=完全盲评")
    p.add_argument("--mode", choices=("ls", "long"), default="ls",
                   help="评价口径：ls=多空组合（历史默认）/ long=纯做多超额（2026-11-24 老板令）")
    p.add_argument("--ignore-memory", action="store_true",
                   help="跳过内存红线自检（默认 fail-closed；硬跑留痕用，别当默认）")
    p.set_defaults(fn=cmd_native_run)
    p = sub.add_parser("native-verify", help="对 run 重跑全口径终验（含 OOS 守门）")
    p.add_argument("--run", default="latest")
    p.add_argument("--panel", default="", help="全窗口面板 parquet；默认 _panel/daily_pv.parquet（日频）")
    p.add_argument("--mode", choices=("ls", "long"), default="ls",
                   help="评价口径（须与跑挖掘时一致）：ls=多空 / long=纯做多超额")
    p.set_defaults(fn=cmd_native_verify)
    p = sub.add_parser("gate", help="OOS 守门判档汇总（读 verdicts.jsonl）")
    p.add_argument("--run", default="latest")
    p.set_defaults(fn=cmd_gate)

    # ---- 时序多空栈（第二赛道；代码 apps/research_lab/ts\，产物落工作区）----
    sub.add_parser("ts-native-doctor", help="时序栈依赖体检（只读，不花钱）").set_defaults(fn=cmd_ts_native_doctor)
    p = sub.add_parser("ts-native-run", help="时序栈原生多轮（OpenCode，>5min 必须后台跑）")
    p.add_argument("--rounds", type=int, default=6)
    p.add_argument("--panel", default="", help="1h 全窗口面板 parquet；默认多币赛道 _panel2")
    p.add_argument("--model", default="", help="OpenCode 模型（默认用 driver 内 ADATA_TS_MODEL）")
    p.add_argument("--timeout", type=int, default=2400,
                   help="单轮 agent 超时秒（默认 2400=40min —— 老板 2026-11-24 令；超时只跳过本轮）")
    p.add_argument("--ignore-memory", action="store_true", help="跳过内存红线自检（留痕用，别当默认）")
    p.set_defaults(fn=cmd_ts_native_run)
    p = sub.add_parser("ts-native-verify", help="时序栈终验：全窗口 + ts_gate 四门")
    p.add_argument("--run", default="latest")
    p.add_argument("--panel", default="", help="1h 全窗口面板 parquet")
    p.set_defaults(fn=cmd_ts_native_verify)
    p = sub.add_parser("ts-native-selftest", help="时序栈四控+driver 自检（不烧 OpenCode）")
    p.add_argument("--panel", default="", help="1h 全窗口面板 parquet")
    p.set_defaults(fn=cmd_ts_native_selftest)
    p = sub.add_parser("ts-gate", help="时序栈四门判档汇总（读 verdicts.jsonl）")
    p.add_argument("--run", default="latest")
    p.set_defaults(fn=cmd_ts_gate)
    p = sub.add_parser("ts-parity", help="时序栈 heldout↔侧账本逐位对拍（可证伪）")
    p.add_argument("--panel", default="", help="1h 全窗口面板 parquet")
    p.add_argument("--syms", type=int, default=None, help="只取前 N 标的（快速烟测）")
    p.add_argument("--self-test", action="store_true", help="判据自检（含能变红例，不读面板）")
    p.set_defaults(fn=cmd_ts_parity)
    p = sub.add_parser("ts-perf", help="时序栈 evaluate_factor 分段计时基线（诊断）")
    p.add_argument("--panel", default="", help="1h 全窗口面板 parquet")
    p.add_argument("--syms", type=int, default=None, help="只取前 N 标的（快速烟测）")
    p.set_defaults(fn=cmd_ts_perf)

    # ---- Docker 回退栈（原位保留作证据/回退；判据 F1/F6/F8 依赖，勿删）----
    sub.add_parser("doctor", help="[回退] 体检").set_defaults(fn=cmd_doctor)
    p = sub.add_parser("panel", help="导加密面板（宿主；--freq 1d|1h）")
    p.add_argument("--start", default="2020-01-01")
    p.add_argument("--end", default="2026-10-31")
    p.add_argument("--top", type=int, default=60, help="每日 universe 宽度（按当日 qv_20d 排名截断）")
    p.add_argument("--freq", default="1d", choices=["1d", "1h"],
                   help="1d=日频（默认，逐位不变）；1h=小时频（宇宙仍按日广播到日内 bar）")
    p.add_argument("--with-metrics", action="store_true",
                   help="追加 $oi/$lsr/$taker_ls（metrics_5m；缺覆盖的标的为 NaN，较慢）")
    p.add_argument("--debug-start", default="", help="默认 = --start（debug 面板也全窗口）")
    p.set_defaults(fn=cmd_panel)
    sub.add_parser("h5", help="parquet → h5（容器）").set_defaults(fn=cmd_h5)
    p = sub.add_parser("run", help="跑 N 轮（容器，花钱）")
    p.add_argument("--loops", type=int, default=2)
    p.add_argument("--ignore-memory", action="store_true",
                   help="跳过内存红线自检（默认 fail-closed 不启动；硬跑留痕用，别当默认）")
    p.set_defaults(fn=cmd_run)
    p = sub.add_parser("report", help="生成报告（宿主）")
    p.add_argument("--run", default="latest")
    p.set_defaults(fn=cmd_report)
    p = sub.add_parser("selftest", help="契约自检（容器，不花钱）")
    p.add_argument("--run", default="latest")
    p.set_defaults(fn=cmd_selftest)
    p = sub.add_parser("parity", help="账本 ⇄ result.h5 对拍（容器）")
    p.add_argument("--run", default="latest")
    p.set_defaults(fn=cmd_parity)

    a = ap.parse_args()
    return a.fn(a)


if __name__ == "__main__":
    raise SystemExit(main())
