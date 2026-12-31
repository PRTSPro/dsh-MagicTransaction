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
#: 横截面 1h 的**默认面板 = 可交易池裁出来的那份**（92 只，`universe.py` 的唯一真相）。
#: 2026-11-25 老板令：研究层必须与策略同池 —— 否则 `rank()/count()` 的分母不同，
#: 同一因子研究层 +34% / 引擎 −77%（`.agents/docs/研究工场.md` §20.1）。
PANEL_1H_FULL = WORK / "_panel_1h" / "daily_pv.parquet"
PANEL_1H_DEFAULT = WORK / "_panel_1h_92" / "daily_pv.parquet"
#: 2026-11-25 老板令「降到 4h」⇒ 窄循环 / 终验的默认面板换成 4h 可交易池（92 只）。
#: 1h 的默认值保留（显式 `--panel` 仍可用它做对照）。
PANEL_4H_DEFAULT = WORK / "_panel_4h_92" / "daily_pv.parquet"
#: 🔴 2026-11-28 点3：rd（评分卡口径）**缺省面板 = 流动性闸门池**；旧 92 只面板留给
#: narrow/serve/legacy 与「换池对照」——两套面板的样本集合不同，读数不可互相比较。
PANEL_LIQ20 = WORK / "_panel_4h_liq20" / "daily_pv.parquet"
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
    # 2026-11-25 老板令「降到 4h」：4h 面板落 _panel_4h（kline 原生有 freq='4h'）
    # 2026-11-28 点2：`--pool liq` ⇒ 流动性闸门池，落 _panel_4h_liq20（旧 _panel_4h_92 保留做换池对照）
    _tag = "" if a.freq == "1d" else f"_{a.freq}"
    pool = getattr(a, "pool", "top")
    liq_min = None
    if pool == "liq":
        liq_min = float(getattr(a, "liq_min", None) or 20e6)
        if getattr(a, "tradable", False):
            # liq 池本身就是产品口径（随行情伸缩），再裁 92 只等于换回旧口径 ⇒ 直接拒，别产出混口径面板
            print("✗ `--pool liq` 与 `--tradable` 互斥：liq 池不裁 92 只")
            return 2
        from panel_crypto import panel_dir_label  # noqa: PLC0415
        out_dir = WORK / panel_dir_label(a.freq, liq_min)
    else:
        out_dir = PANEL_DIR if a.freq == "1d" else (WORK / f"_panel{_tag}")
    out_dir.mkdir(parents=True, exist_ok=True)
    # 全量与 debug 面板写同一个目录（debug 面板默认 = 全窗口，见 panel_crypto.export 的注释）
    rc = export(out_dir, out_dir, a.start, a.end, a.top, a.debug_start,
                freq=a.freq, with_metrics=getattr(a, "with_metrics", False), liq_min=liq_min)
    if rc != 0 or not getattr(a, "tradable", False):
        return rc
    # 🔴 2026-11-25：`--tradable` = 造完全池**立刻裁成可交易池**（研究层与策略共用一份 universe）。
    # 为什么必须裁面板而不是评价时传 tradable：因子用 `rank()/count()` 算横截面分位，
    # 分母是面板里的标的数 —— 面板还是全池就等于「研究层 512 只排名 / 引擎 92 只排名」，
    # 那正是 77pp 偏差的第一来源（`.agents/docs/研究工场.md` §20.1）。
    import json  # noqa: PLC0415

    import pandas as pd  # noqa: PLC0415

    import universe  # noqa: PLC0415

    # 🔴 2026-11-25 修 bug：可交易池的判据窗口是 `universe.DEFAULT_START/DEFAULT_END`
    # （2022-01-01~2026-10-31，「2022 起能交易」），**不是面板窗口**。
    # 早先传 `a.start`（面板从 2021-01-01 起）⇒ 只判出 58 只（要求 2021 年就有数据），
    # 与策略文件的 92 只 universe 不一致，等于研究层与引擎用了两个池。
    umeta = universe.dump()
    uni = set(json.loads(umeta.read_text(encoding="utf-8"))["symbols"])
    src = out_dir / "daily_pv.parquet"
    dst_dir = WORK / f"_panel{_tag}_92"
    dst_dir.mkdir(parents=True, exist_ok=True)
    df = pd.read_parquet(src)
    sub = df[df.index.get_level_values(0).isin(uni)]
    missing = sorted(uni - set(sub.index.get_level_values(0)))
    if missing:
        print(f"✗ 可交易池里有 {len(missing)} 只不在面板：{missing[:8]}")
        return 1
    dst = dst_dir / "daily_pv.parquet"
    sub.to_parquet(dst, compression="zstd")
    print(f"⊙ 可交易面板 {sub.shape[0]:,} 行 × {sub.shape[1]} 列 / {len(uni)} 只"
          f" ⇒ {dst}（{dst.stat().st_size / 2**20:.2f} MB）")
    return 0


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
    oc = os.environ.get("ADATA_OPENCODE_CMD",
                        str(Path.home() / "AppData" / "Roaming" / "npm" / "opencode.cmd"))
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


def _evaluator_of(a: argparse.Namespace) -> str:
    """`--evaluator` 缺省解析（D12）：**显式 > `--resume` 的 state.json > xs**。

    ts 的 run 续跑时漏传 `--evaluator ts` 会拿横截面口径接着跑（频率守门会挡下 1h 面板，
    但报错文案是「频率口径不一致」，容易误判）⇒ 这里按 state.json 自动恢复。
    """
    k = (getattr(a, "evaluator", "") or "").strip().lower()
    if k in ("xs", "ts"):
        return k
    rp = getattr(a, "resume", "") or ""
    if rp:
        p = Path(rp)
        p = p / "state.json" if p.is_dir() else p
        try:
            st = json.loads(p.read_text(encoding="utf-8"))
            k2 = str(st.get("evaluator") or "").strip().lower()
            if k2 in ("xs", "ts"):
                print(f"⊙ --evaluator 留空 ⇒ 按 {p.name} 恢复为 {k2}（D12）")
                return k2
        except Exception:                                      # noqa: BLE001 - 读不到就按缺省
            pass
    return "xs"


def cmd_native_run(a: argparse.Namespace) -> int:
    """挖掘多轮（>5min，必须后台跑）；内存闸 fail-closed。

    🔴 **P0 默认后端 = `rd`（`rd_loop.py`，RD-Agent 骨架）** —— 老板 2026-11-27 定：
    「默认入口设定为 rdagent 骨架那一块，其他的资产保留，但优先级降低并要有明确注释」。
    `narrow`（`narrow_loop.py`）**降级为库/次级入口**（`rd_loop` 仍 import 它的 `_call`/`evaluate`），
    实测 343.6s/轮、带分数反馈，想省时间可显式指定。
    `serve|legacy` = 旧的 OpenCode agent 多轮（`native_driver.py`，**非默认入口·遗留**）。
    缺省面板/评价/闸/产物结构三者共用，只换"怎么问下一题"。
    """
    rc_mem = _memory_gate(getattr(a, "ignore_memory", False))
    if rc_mem != 0:
        return rc_mem
    _warn_prod_window()
    engine = (getattr(a, "engine", "rd") or "rd").strip().lower()
    if engine not in ("narrow", "rd", "serve", "legacy"):
        print(f"✗ --engine 只接受 narrow|rd|serve|legacy，收到 {engine!r}")
        return 2
    # 🔴 缺省面板随引擎走：rd = 评分卡口径的流动性闸门池；其余后端保持旧 92 只面板逐位不变。
    #    2026-12-04：`--evaluator ts` 用多币赛道 1h 面板（时序栈原有面板，列契约不同）。
    _ev = _evaluator_of(a)
    if engine == "rd" and _ev == "ts":
        _def_panel = TS_PANEL_DEFAULT
    else:
        _def_panel = PANEL_LIQ20 if engine == "rd" else PANEL_4H_DEFAULT
    panel = Path(a.panel) if getattr(a, "panel", None) else _def_panel
    if not panel.exists():
        print(f"缺全窗口面板：{panel}"
              f"（rd 用 `cli.py panel --freq 4h --with-metrics --pool liq`；"
              f"其余后端用 --tradable；也可 --panel 指定）")
        return 2

    if engine == "rd":
        # RD-Agent 骨架（2026-11-26 老板令；2026-11-27 定为 P0 默认入口）：
        # 全量 trace + SOTA 演进 + 因子库组合 + 5 字段判词。
        # 与窄循环**共用**面板/评价/闸/产物结构，只换"怎么问下一题"。
        # 🔴 2026-11-27：rd 的**全部**旗标都要透传（此前只转 6 个 ⇒ 双入口能力面分叉）。
        if getattr(a, "no_seed", False) and getattr(a, "seed_file", ""):
            print("✗ --no-seed 与 --seed-file 互斥（要么完全不用种子，要么指定一个）")
            return 2
        cmd = [str(PY), str(APP / "rd_loop.py"),
               "--rounds", str(a.rounds), "--panel", str(panel)]
        _opt_map = (
            ("tasks_per_round", "--tasks-per-round", str),
            ("seed_file", "--seed", str),
            ("model", "--model", str),
            ("long_factor", "--long-factor", str),
            ("l1_start", "--l1-start", str),
            ("l1_end", "--l1-end", str),
            ("payoff_min", "--payoff-min", str),
            ("win_rate_min", "--win-rate-min", str),
            ("objective", "--objective", str),
            ("concurrency", "--concurrency", str),
            ("lineage", "--lineage", str),
            ("resume", "--resume", str),
            ("max_seconds", "--max-seconds", str),
            ("evolving_n", "--evolving-n", str),
            ("out_dir", "--out-dir", str),
            ("template", "--template", str),
            ("direction", "--direction", str),
            ("evaluator", "--evaluator", str),
            ("ts_task_timeout", "--ts-task-timeout", str),
        )
        for _attr, _flag, _cast in _opt_map:
            _v = getattr(a, _attr, None)
            if _v not in (None, "", 0, 0.0):
                cmd.extend([_flag, _cast(_v)])
        # 2026-11-28 老板令：`--no-seed` = 显式关掉 rd_loop 的缺省种子文件（传空串，两边语义合流）
        if getattr(a, "no_seed", False):
            cmd.extend(["--seed", ""])
        if getattr(a, "legacy_gates", False):
            cmd.append("--legacy-gates")
        if getattr(a, "rank_l1", False):
            cmd.append("--rank-l1")
        if getattr(a, "rank_score", False):
            cmd.append("--rank-score")
        if getattr(a, "dry_run", False):
            cmd.append("--dry-run")
        return _sh(cmd, cwd=str(ROOT))

    if engine == "narrow":
        cmd = [str(PY), str(APP / "narrow_loop.py"),
               "--rounds", str(a.rounds), "--panel", str(panel)]
        if getattr(a, "seed_file", ""):
            cmd.extend(["--seed", str(a.seed_file)])
        if getattr(a, "model", ""):
            cmd.extend(["--model", str(a.model)])
        if getattr(a, "long_factor", ""):
            cmd.extend(["--long-factor", str(a.long_factor)])
        if getattr(a, "dry_run", False):
            cmd.append("--dry-run")
        return _sh(cmd, cwd=str(ROOT))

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
    # 终验必须用**跑这一轮时的那个面板**（rd=liq20 / narrow=旧 92 只，样本集合不同 ⇒ 换错面板
    # 会把"面板不匹配"读成"策略退化"）。缺记录才退回旧缺省。
    _rec = None
    try:
        _st = json.loads((run / "state.json").read_text(encoding="utf-8"))
        _rec = _st.get("panel_path") or (_st.get("scorecard") or {}).get("panel")
    except Exception:                                # noqa: BLE001
        _rec = None
    panel = Path(a.panel) if getattr(a, "panel", None) else (Path(_rec) if _rec else PANEL_4H_DEFAULT)
    if not panel.exists():
        print(f"缺全窗口面板：{panel}"
              f"（先 `cli.py panel --freq 4h --with-metrics` 或 --panel 指定）")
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
    # 2026-12-04（W9）：本地 API 赛道的两件新资产 —— 单因子执行器（超时闸载体）+ 无工具版模板
    "ts_task_runner.py", "TASK_TMPL_TS_NOTOOLS",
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
    """时序栈原生多轮 driver（>5min 必须后台跑）；面板默认多币赛道 1h 全窗口。

    🔴 2026-12-04：**已不是默认通道** —— 时序已迁到 rd_loop 骨架 + 本地 API：
    `cli.py native-run --engine rd --evaluator ts`。本命令保留为 **OpenCode 回退通道**，
    跑前会打印提示（老板：「LLM 不是 OpenCode API，是本地 API」）。
    """
    print("⚠ 注意：该命令 = OpenCode 回退通道（非默认）。默认请用 "
          "`cli.py native-run --engine rd --evaluator ts`（rd_loop 骨架 + 本地 API）。")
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
    """把 `--run` 解析成 run 目录：支持 latest / 绝对路径 / ROOT 相对路径 / **裸 run 名**。

    🔴 2026-11-24 修：原来只有 `ROOT / p if (ROOT / p).exists() else p` ⇒ 传裸时间戳
    （如 `20261124-091948`，这是 driver 打印与 run 目录的真实名字）时，`ROOT/<名>` 不存在、
    函数原样返回相对路径，而下游 `_sh(cwd=ROOT)` 再拼一次 ⇒ 指向 `E:\\A-data\\20261124-091948`
    （不存在）⇒ `native_verify` 报“run 目录无 factor_r*.py”，**文件明明就在 runs 目录里**，
    整批 5 个因子白跑。现在补 `RUNS_DIR / p` 这一档。
    """
    if not spec or spec == "latest":
        cands = sorted(p for p in RUNS_DIR.glob("*") if p.is_dir()) if RUNS_DIR.exists() else []
        return cands[-1] if cands else None
    p = Path(spec)
    if p.is_absolute():
        return p
    for cand in (ROOT / p, RUNS_DIR / p):
        if cand.is_dir():
            return cand
    return p


def main() -> int:
    ap = argparse.ArgumentParser(prog="research_lab", description="研究工场 · 假说产能流水线（原生栈 + Docker 回退栈）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    # ---- 原生栈（推荐；OpenCode 运行时，无 Docker/LiteLLM/rdagent）----
    sub.add_parser("native-doctor", help="新栈依赖体检（只读，不花钱）").set_defaults(fn=cmd_native_doctor)
    sub.add_parser("native-parity", help="评价口径逐位对拍（可证伪）").set_defaults(fn=cmd_native_parity)
    p = sub.add_parser("native-run", help="挖掘多轮（**默认后端=rd（RD-Agent 骨架）**，>5min 必须后台跑）")
    p.add_argument("--rounds", type=int, default=2)
    p.add_argument("--panel", default="", help="全窗口面板 parquet；默认 _panel/daily_pv.parquet（日频）")
    p.add_argument("--engine", choices=("narrow", "rd", "serve", "legacy"), default="rd",
                   help="挖掘后端：**rd=RD-Agent 骨架（P0 默认）**（全量 trace + SOTA 演进 + 因子库组合"
                        " + 5 字段判词；老板 2026-11-26 令 `rd_loop.py`，2026-11-27 定为唯一默认入口）"
                        " / narrow=窄循环五步窄任务（343.6s/轮；**非默认入口**，仍可作库调用）"
                        " / serve=常驻 opencode serve（1858s/轮，**非默认入口·遗留**）"
                        " / legacy=冷启 opencode run（**非默认入口·遗留**）")
    p.add_argument("--model", default="",
                   help="narrow 引擎：留空=model_picker 自动选（免费优先）；serve|legacy 引擎："
                        "留空=启动探活自动选免费 OpenCode 模型（model_select，全不可用则 fail-closed）")
    p.add_argument("--timeout", type=int, default=2400,
                   help="单轮 agent 超时秒（仅 serve/legacy 用；默认 2400=40min —— 老板 2026-11-24 令"
                        "「因子挖掘本身就是一个长时间任务」；超时只跳过本轮，不毁整批）")
    p.add_argument("--seed-file", "--seed", dest="seed_file", default="",
                   help="种子文件（已探索机制排除 + 建议方向），首轮即注入；缺省=完全盲评"
                        "（`--seed` 是 rd_loop.py 的同义旗标，2026-11-27 起 cli 也接受）")
    p.add_argument("--mode", choices=("ls", "long"), default="ls",
                   help="评价口径（仅 serve/legacy 用）：ls=多空组合 / long=纯做多超额")
    p.add_argument("--long-factor", default="",
                   help="做法B（仅 --engine narrow）：固定多头因子文件 ⇒ 只挖空头腿，"
                        "每轮按 SHORT_DIRECTIONS 轮转做空侧机制，评价用三组对照"
                        "（独立空头 / 镜像 / 不做空）")
    p.add_argument("--tasks-per-round", dest="tasks_per_round", type=int, default=None,
                   help="仅 --engine rd：一轮出几个因子实现（RD-Agent 原版口径 = 1 个假设 → N 个"
                        "factor task；缺省 rd_loop.TASKS_PER_ROUND=3）")
    # ---- rd 专属旗标（2026-11-27 老板令：缺省入口=rd，这些必须能从 cli 透传）----
    # 缺省 None/False ⇒ **不转发**，老调用（narrow/serve/legacy）的实参逐位不变。
    p.add_argument("--direction", default=None,
                   help="仅 rd：初始探索方向（自由文本，只进提假设的 prompt；与 --seed-file 独立）")
    p.add_argument("--no-seed", action="store_true",
                   help="仅 rd：不用任何种子文件（= 给 rd_loop 传空的 --seed）；2026-11-28 老板令")
    p.add_argument("--template", default=None, choices=("long", "short", "ls"),
                   help="仅 rd：回测模板（缺省 ls=多空；long/short 为单向模板，持仓仍按 10%%/5%%）")
    p.add_argument("--legacy-gates", action="store_true",
                   help="仅 rd：退回旧九闸 + 单指标排序（老 run 逐位比对用；缺省走点3 评分卡三闸）")
    p.add_argument("--evaluator", default="", choices=("xs", "ts"),
                   help="仅 rd：评价器 xs=横截面（缺省，逐位不变）/ ts=时序"
                        "（ts_core_eval + 四门；面板自动切 dev；缺省面板换成多币赛道 1h 面板）。"
                        "留空 + `--resume` 时按 state.json 的 evaluator 自动恢复（D12）")
    p.add_argument("--ts-task-timeout", dest="ts_task_timeout", type=float, default=None,
                   help="仅 rd+ts：**单因子**墙钟秒（因子在独立进程里跑、到点 kill；0=不设闸）；"
                        "缺省 rd_loop.TS_TASK_TIMEOUT=600（env ADATA_TS_TASK_TIMEOUT）")
    p.add_argument("--rank-l1", action="store_true",
                   help="仅 rd：排序/判据用 L1 因子分（factor_metrics），并把 metric 切到「L1分」")
    p.add_argument("--l1-start", default=None, help="仅 rd+--rank-l1：L1/L2 评估窗口起")
    p.add_argument("--l1-end", default=None, help="仅 rd+--rank-l1：L1/L2 评估窗口止")
    p.add_argument("--payoff-min", type=float, default=None,
                   help="仅 rd：盈亏比硬闸下限（缺省 0=不判；2026-11-27 赔率口径实跑传 1.5）")
    p.add_argument("--win-rate-min", type=float, default=None,
                   help="仅 rd：胜率硬闸下限（缺省 0=只报告不判）")
    p.add_argument("--objective", choices=("mix", "price"), default=None,
                   help="仅 rd：评价目标；price=纯价格腿（剔资金费）")
    p.add_argument("--concurrency", type=int, default=None, help="仅 rd：同轮因子实现并发数（缺省 1）")
    p.add_argument("--lineage", choices=("sota", "multi"), default=None,
                   help="仅 rd：谱系口径；multi=多分支谱系")
    p.add_argument("--resume", default=None, help="仅 rd：★2 断点续跑，指向已有 run 目录/state.json")
    p.add_argument("--max-seconds", type=float, default=None,
                   help="仅 rd：整批墙钟上限（0=不限）；到点收尾并写 stopped_by")
    p.add_argument("--evolving-n", dest="evolving_n", type=int, default=None,
                   help="仅 rd：演进对照的轮数（缺省 rd_loop.EVOLVING_N）")
    p.add_argument("--rank-score", action="store_true",
                   help="仅 rd：按排序指标（而非组合指标）挑 SOTA")
    p.add_argument("--out-dir", dest="out_dir", default=None,
                   help="仅 rd：产物目录（缺省 工作区\\研究工场\\runs\\rd-<时间戳>）")
    p.add_argument("--ignore-memory", action="store_true",
                   help="跳过内存红线自检（默认 fail-closed；硬跑留痕用，别当默认）")
    p.add_argument("--dry-run", action="store_true",
                   help="仅 --engine narrow|rd：只生成假设与代码、不评价（验 LLM 链路，不加载面板）")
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
    # ✅ **2026-12-03 已解冻**（老板「按推荐走」）：11-25 冻结令撤销，时序栈恢复在役。
    #    本次同时补齐**资金费口径**（ts_core_eval `bt_lev(..., fund=)`；G4 用含资金费的净年化）。
    #    跑轮必须走本入口（`--timeout` 默认 2400）；单轮超时只跳本轮，不毁整批。
    sub.add_parser("ts-native-doctor", help="时序栈依赖体检（只读，不花钱）").set_defaults(fn=cmd_ts_native_doctor)
    p = sub.add_parser("ts-native-run", help="时序栈原生多轮（OpenCode，>5min 必须后台跑）")
    p.add_argument("--rounds", type=int, default=6)
    p.add_argument("--panel", default="", help="1h 全窗口面板 parquet；默认多币赛道 _panel2")
    p.add_argument("--model", default="", help="OpenCode 模型；留空 = 启动探活自动选免费模型"
                                               "（model_select；全不可用则 fail-closed）")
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
    p = sub.add_parser("panel", help="导加密面板（宿主；--freq 1d|1h|4h）")
    p.add_argument("--start", default="2020-01-01")
    p.add_argument("--end", default="2026-10-31")
    p.add_argument("--top", type=int, default=60, help="每日 universe 宽度（按当日 qv_20d 排名截断）")
    p.add_argument("--freq", default="1d", choices=["1d", "1h", "4h"],
                   help="1d=日频（默认，逐位不变）；1h=小时频；4h=四小时频"
                        "（宇宙仍按日广播到 bar；funding/metrics 用同一 4h 桶对齐）")
    p.add_argument("--with-metrics", action="store_true",
                   help="追加 8 个衍生列（$oi/$lsr/$taker_ls/$oi_value/$top_lsr/$top_cnt 来自 metrics_5m；"
                        "$funding_ann/$funding_period_h 来自 funding_effective；缺覆盖的标的为 NaN，较慢）")
    p.add_argument("--pool", default="top", choices=["top", "liq"],
                   help="选池口径：top=qv_20d 前 --top（默认，旧口径逐位不变）；"
                        "liq=流动性闸门 qv_20d > --liq-min（落 _panel_<freq>_liq<N>）")
    p.add_argument("--liq-min", type=float, default=None,
                   help="流动性闸门阈值（美元；缺省 20e6）。仅 --pool liq 时生效")
    p.add_argument("--tradable", action="store_true",
                   help="造完全池后立刻裁成可交易池（92 只，落 _panel_<freq>_92；研究层与策略共用）")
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
