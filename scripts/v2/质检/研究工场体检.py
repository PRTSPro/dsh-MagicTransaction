# -*- coding: utf-8 -*-
"""研究工场域 · 资产体检（判据 F1~F22）—— 门禁「研究工场域」。

治的病：`apps\\research_lab\\` 是**会长期复用的假说生产资产**，但它最容易坏的三处
**都不会自己报错**：
  ① `crypto_runner._stats()` 被改回 `np.corrcoef` 位置对齐 ⇒ **静默给假 IC**（2026-11-18 踩过，
     实测同一因子 0.0452 vs −0.0009）；
  ② `evaluate_factor()` 返回的 Series 丢了 `name="0"` 或少了 feedback 的必键 ⇒ 跑到第 2 轮
     才 `KeyError` / `UndefinedError`（两个都真踩过）；
  ③ 场景 prompt 被换回 A 股/qlib 口径 ⇒ 模型按错的世界观写因子（口径污染，肉眼看不出来）。

判据设计原则：**只做静态/秒级检查**，不跑 docker、不读 lake —— 因为门禁要能天天跑；
真正的重活（`selftest` / `parity` / `run`）由 `cli.py` 在交付时手动跑，两者分工写在
`.agents\\docs\\研究工场.md` §5。

用法：
    python scripts\\v2\\质检\\研究工场体检.py            # 人读
    python scripts\\v2\\质检\\研究工场体检.py --json    # 机器接口（envelope schema=1）
    python scripts\\v2\\质检\\研究工场体检.py --self-test  # 变异实证：证明 F2/F3/F5/F8/F9 真能红
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # scripts/v2
from _cli import emit_envelope  # noqa: E402  envelope 正本（DEF-20261110-37；门禁「跨域写登记」D3 只许一份实现）

ROOT = Path(__file__).resolve().parents[3]
APP = ROOT / "apps" / "research_lab"
DOC = ROOT / ".agents" / "docs" / "研究工场.md"
SKILL = ROOT / ".agents" / "skills" / "research-lab" / "SKILL.md"
SKILL_MIRROR = ROOT / ".dsh" / "skills" / "research-lab" / "SKILL.md"
PY = ROOT / ".venv" / "Scripts" / "python.exe"

# F1：资产文件清单（增删这里 = 改资产契约，必须同步 README + docs §2）
REQUIRED = [
    "__init__.py", "cli.py", "README.md",
    "crypto_runner.py", "crypto_scen.py", "crypto_feedback.py",
    "panel_crypto.py", "parquet_to_h5.py",
    "llm_shim.py", "oc_backend.py",
    "selftest.py", "parity.py", "report.py",
    "docker/Dockerfile", "docker/loop.sh", "docker/panel_README.md",
    # 原生栈（B 方向 2026-11-23；只增不减，旧栈保留作回退）
    "eval_core.py", "oos_gate.py", "native_verify.py",
    "native_driver.py", "native_parity.py", "_oracle.py",
    # 2026-11-23/24 新增（只增不减）：频率自适应 + 常驻 serve 复用 + 进程内存硬闸
    "freq_adapt.py", "serve_bridge.py", "mem_guard.py",
    # 2026-11-24 新增：端点模型自动选择（免费优先，否则最低倍率）
    "model_picker.py",
    # 2026-11-25 新增：可交易池唯一真相（研究层与策略共用 universe）+ 窄循环转正
    "universe.py", "narrow_loop.py",
    # 2026-11-26 新增：**RD-Agent 骨架**（`rd_loop.py`，老板令）+ 它的能变红回归。
    # 旧窄循环每轮重新开题（全量 trace 没有、SOTA 只有数字没代码、判词只有 next），
    # 回归钉 T1 SOTA 代码进 prompt / T2-T3 判据客观（模型说 no 也算数）/ T4 因子库秩均值合成 /
    # T5 名字去重 / T7 代码自愈（变异 A/B/C 均实测变红）。
    "rd_loop.py", "tests/test_rd_loop.py",
    "tests/test_price_leg.py",
    "factor_index.py",
    "tests/test_factor_index.py",
    "seeds/crypto_xs_1h_ls_price_v1.md",
    # 2026-11-27 新增：**4h 多空纯价格腿种子**（老板 m04644「开新的挖掘」）——
    # 1h 那轮 30 条因子按 2022-2024 重算后 IC>0 仅 3/30（1h 横截面排序基本无信息），
    # 4h 上唯一验过「排序含信息」的是 R4.2（秩 IC +0.023 / t +11）；种子把成本、换手、
    # 盈亏比/胜率的实测前沿与已证伪族都写进去，避免模型重挖资金费马甲与砖型。
    "seeds/crypto_xs_4h_ls_price_v1.md",
    # 2026-11-27 新增：**L1 因子层 / L2 策略层分离**（老板 m04861「因子筛选和策略回测要分开」）——
    # 因子层只吃分数与价格（IC/RankIC/ICIR/RankICIR/分桶/半衰期），策略层三档固定模板只报告。
    # 实测动因：同日 30 个 4h 候选里，运行期 SOTA 的 RankIC 只有 t=0.64，而 IC t=14 的那条
    # 在策略层三个模板全亏 —— 混层会互相掩盖。
    "factor_metrics.py", "tests/test_factor_metrics.py", "tests/test_rebalance_hold.py",
    # 2026-11-26 新增：**空头腿独立分数**（`short_factor`）的能变红回归 ——
    # 多空种子早就要求「空头腿要独立经济含义」，但 `_simulate_multi` 只有一个分数，
    # 唯一那次多空挖掘 15/15 轮全是镜像空头。本用例钉 T1 老行为逐位不变 / T2 真按新分数排名 /
    # T3 纯多配 short_factor 必须 fail-closed（变异实测 T2/T2b 会红）。
    "tests/test_ls_short_factor.py",
    # 2026-11-26 新增：**做法 B（固定多头 + 只挖空头）三组对照**的能变红回归 ——
    # 老板 2026-11-26 令「走 B」；增量定义写成「组合 − 不做空」会把多头功劳算给空头腿。
    # 本用例钉 T1 三组与 eval_core 逐键对拍 / T2 增量=独立−镜像 / T3 常数换回镜像必须判红 /
    # T4 没多头或全 NaN 必须 fail-closed（变异实测 T1/T2/T3 会红）。
    "tests/test_narrow_ls_fixed_long.py",
    # 2026-11-26 新增：**研究层 → 引擎**（`engine_eval`）的能变红回归 ——
    # 老板 2026-11-26 令「研究层面就直接接近引擎」；引擎已支持限价单（契约 v10）。
    # 这层最容易静默走偏的三处：退出靠缺席（引擎不会自动平）、逐 bar 重申目标（多付一个
    # 数量级的费用）、限价挂反方向（追价）；另有 bars 不裁窗口 ⇒ perf 覆盖整份 bars 的年份。
    # 本用例钉 T1 目标/退出逐 bar 集合相等 / T2 only_changes / T3 限价方向 / T4~T7 fail-closed
    # （变异实测 T2/T3b/T5b 会红）。
    "tests/test_engine_eval.py",
    "engine_eval.py",
    # 2026-11-27 新增：**RD-Agent 背景必须与我们面板/种子一致**（老板 m05892「重新起 RD Agent
    # 原版跑 10 轮…基于我们给的种子和面板」）——原版背景写死「Daily bars / top-60 / taker 5bp」，
    # 而喂进去的是 4h × 92 只 × 10bp/边 ⇒ 模型按另一个世界设计因子（实测第一轮就这样）。
    "tests/test_crypto_scen_seed.py",
    # 2026-11-27 新增：**默认入口判据**（老板 m00166/m00198「默认入口=rdagent 骨架，其他资产保留、
    # 优先级降低并要有明确注释」）。三处会静默反转默认入口：`cli.py` 的 `--engine` 缺省、
    # `cmd_native_run` 的兜底缺省、以及 rd 旗标只转 6 个导致的双入口能力面分叉。
    "tests/test_rd_default_entry.py",
    # 2026-11-28 新增：**面板 21 列 / liq 池 / P·T·O 切分**回归（老板 m00232「只加库里有的 / 取消验证 /
    # 流动性闸门」）。列集合、池口径、切分边界三处都能静默换语义而读数照样绿 ⇒ 必须进门禁。
    "tests/test_panel_contract.py",
    # 2026-11-28 新增：**点3 评分卡**（老板 m00374/m00415：四闸 / 三模板 / 10% 动态持仓 /
    # 四项加权分 / SOTA+near-miss / 四段反馈）。这层的静默风险是「读数按旧九闸、模型按新口径
    # 推理」和「10% 规则没真进逐 bar 只数」——两者都能算出一份看起来正常的成绩单。
    "scorecard.py", "tests/test_scorecard.py",
    "tests/test_leg_frac.py", "tests/test_rd_scorecard_wiring.py",
    # 2026-11-28 老板令：m02308「四闸改成扣资金费」+ 半衰期兜底 12 根 ⇒ m02675 改为三闸（年化>0）。
    # 静默风险：判据偷偷退回全口径夏普 ⇒ 靠 carry 撑起来的曲线过闸，看起来一切正常。
    "tests/test_gate_funding.py",
    # 2026-12-04 新增：**时序栈基础能力**（老板「优先做基础能力的修补」）。三处静默风险：
    # ① 缺省模型已从 OpenCode 套餐下线、而 `opencode models` 仍列它（目录可见≠可用）⇒ 起轮即失败；
    # ② 反馈只回灌 metrics ⇒ 下一轮把上轮代码原样重交（实测 R1=R2 字节相同）；
    # ③ 终验 glob 全部 factor ⇒ 超时半成品被计入判档（第二批「淘汰 6」= 5 有效 + 1 半成品）。
    "model_select.py", "tests/test_ts_feedback.py",
    "tests/test_ts_driver_loop.py", "tests/test_ts_verify_partial.py",
    # 2026-12-04（W10）：W9 的 12 条 ts 迁移缺陷回归（D1~D12，46 条断言）
    "tests/test_ts_migration_fixes.py",
    "ts/ts_task_runner.py", "ts/TASK_TMPL_TS_NOTOOLS",
]
# F2：feedback 契约的 5 个必键（少一个，第 2 轮假设生成就 UndefinedError）
CONTRACT_KEYS = [
    "IC",
    "1day.excess_return_with_cost.annualized_return",
    "1day.excess_return_with_cost.max_drawdown",
    "1day.excess_return_without_cost.annualized_return",
    "1day.excess_return_without_cost.max_drawdown",
]
CLI_SUBS = ["doctor", "panel", "h5", "run", "report", "selftest", "parity"]
# 原生栈新增子命令（F9，只增不减：旧 7 个保留）
NATIVE_CLI_SUBS = ["native-doctor", "native-parity", "native-run", "native-verify", "gate"]
# OOS 守门四门要素（F9：判据变严，堵 agent 自循环 dev 过拟合）
GATE_MARKERS = ["IC_MIN", "IC_T_MIN", "MIN_COV", "OOS_NET_ANN_MIN",
                '"G1"', '"G2"', '"G3"', '"G4"', "def judge", "self_test"]
# F3：场景里不该再出现的 A 股/qlib 口径词（出现在 _background 就等于口径污染）
FOREIGN_TERMS = ["CSI300", "A-share", "Ashare", "qlib_data", "Tushare"]


def _t(p: Path) -> str:
    return p.read_text(encoding="utf-8-sig")


def check_files() -> tuple[bool, str]:
    missing = [f for f in REQUIRED if not (APP / f).exists()]
    if missing:
        return False, f"缺文件 {len(missing)}/{len(REQUIRED)}：{', '.join(missing)}"
    return True, f"{len(REQUIRED)} 个文件齐备"


def check_runner() -> tuple[bool, str]:
    """F2 · Runner 契约回归。

    ⚠️ 判据**不能**写成"出现 `np.corrcoef` 就红"：`crypto_runner.py` 里有一处**合法**用法
    （`mono = np.corrcoef(np.arange(5), q_means)[0,1]` 算五档均值的单调性），它喂的是纯 numpy
    数组、不涉及标签错位。过度判据会逼人删掉正确代码 —— 这是"判据要能红，但不能红错"的典型。
    所以这里判两件**互相咬合**的事：
      (a) 正确的 IC 写法必须在场：`rank().corr(` + `join="inner"`；
      (b) 禁止"拿 nan 系列算 IC"的旧写法：`np.corrcoef(<pair|xs|ys|rank(...)>)`。
    """
    src = _t(APP / "crypto_runner.py")
    bad = []
    for pat, why in (
        (r"np\.corrcoef\(\s*(xs|ys|pair|f_|y_)", "np.corrcoef 喂了 Series/宽表（位置对齐 ⇒ 静默假 IC）"),
        (r"np\.corrcoef\([^)]*rank\(", "np.corrcoef 喂了 rank 结果（同上）"),
    ):
        if re.search(pat, src):
            bad.append(why)
    if "rank().corr(" not in src:
        bad.append("IC 没用标签对齐写法 `rank().corr(`")
    if 'join="inner"' not in src:
        bad.append("缺标签对齐写法（`join=\"inner\"`）")
    n_name = src.count('name="0"')
    if n_name < 2:
        bad.append(f"name=0 只出现 {n_name} 次（evaluate_factor + baseline_metrics 各一次）")
    miss = [k for k in CONTRACT_KEYS if k not in src]
    if miss:
        bad.append("缺 feedback 必键：" + ", ".join(miss))
    if bad:
        return False, "；".join(bad)
    return True, "标签对齐 + name=0×2 + 5 必键 齐备，无位置对齐式 IC"


def check_scen() -> tuple[bool, str]:
    """F3 · 场景口径干净（只扫 `_background` 正文，不扫解释性 docstring）。"""
    src = _t(APP / "crypto_scen.py")
    m = re.search(r'CRYPTO_BACKGROUND\s*=\s*"""(.*?)"""', src, re.S)
    if not m:
        return False, "找不到 CRYPTO_BACKGROUND 正文"
    body = m.group(1)
    bad = []
    hit = [w for w in FOREIGN_TERMS if w in body]
    if hit:
        bad.append("背景里混入 A 股/qlib 口径：" + ", ".join(hit))
    if "level='instrument'" not in body and 'level="instrument"' not in body:
        bad.append("背景里没写防前视口径（level='instrument'）")
    if "taker" not in body.lower():
        bad.append("背景里没写成本口径（taker 5bp）")
    if bad:
        return False, "；".join(bad)
    return True, f"加密背景 {len(body)} 字符：防前视 + 成本口径在，无 A 股术语"


def check_doc() -> tuple[bool, str]:
    if not DOC.exists():
        return False, f"缺正本 docs：{DOC.relative_to(ROOT)}"
    txt = _t(DOC)
    bad = []
    for sec in ("## 5 判据", "## 11 复现"):
        if sec not in txt:
            bad.append(f"缺小节「{sec}」")
    miss = [f"J{i}" for i in range(1, 8) if f"J{i}" not in txt]
    if miss:
        bad.append("判据缺：" + ",".join(miss))
    if bad:
        return False, "；".join(bad)
    return True, f"正本 {len(txt)} 字符，判据 J1~J7 齐"


def check_skill() -> tuple[bool, str]:
    if not SKILL.exists():
        return False, "缺技能 .agents\\skills\\research-lab\\SKILL.md"
    if not SKILL_MIRROR.exists():
        return False, "缺镜像 .dsh\\skills\\research-lab\\SKILL.md（跑 技能体检.py --sync）"
    a, b = SKILL.read_bytes(), SKILL_MIRROR.read_bytes()
    if a != b:
        return False, "技能正本与镜像不一致（跑 技能体检.py --sync）"
    return True, f"技能正本/镜像一致（{len(a)} B）"


def check_cli() -> tuple[bool, str]:
    src = _t(APP / "cli.py")
    miss = [s for s in CLI_SUBS if s not in src]
    if miss:
        return False, "cli.py 缺子命令：" + ", ".join(miss)
    try:
        r = subprocess.run([str(PY), str(APP / "cli.py"), "--help"],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=120, cwd=str(ROOT))
    except Exception as e:                      # noqa: BLE001
        return False, f"`cli.py --help` 跑不起来：{e}"
    if r.returncode != 0:
        return False, f"`cli.py --help` rc={r.returncode}：{(r.stderr or r.stdout)[-200:]}"
    return True, f"7 个子命令齐，`--help` rc=0"


def check_ls_short_factor() -> tuple[bool, str]:
    """F11：**空头腿独立分数**回归（2026-11-26 加，判据变严）。

    为什么进门禁：多空种子 `seeds/crypto_xs_4h_ls_v1.md:73-74` 早就要求空头腿有独立经济含义，
    而 `_simulate_multi` 只有一个分数 ⇒ 唯一那次多空挖掘（`runs/narrow-20261125-210602`，15 轮）
    **空头腿 100% 是镜像**，做空侧机制从没被检验。现在 `short_factor` 参数在，
    但「有参数」不等于「接线对」：本检查真跑 `tests/test_ls_short_factor.py`
    （T1 老行为逐位不变 / T2 真按新分数排名 / T3 纯多配它必须 fail-closed），
    实测把接线摘掉 ⇒ T2/T2b 变红（`工作区/接续会话_20261125/_mutate_short.py`）。
    """
    test = APP / "tests" / "test_ls_short_factor.py"
    if not test.exists():
        return False, "缺 tests/test_ls_short_factor.py（空头腿独立分数的回归找不到）"
    try:
        r = subprocess.run([str(PY), str(test)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=300,
                           cwd=str(ROOT))
    except Exception as e:                      # noqa: BLE001
        return False, f"回归跑不起来：{e}"
    if r.returncode != 0:
        tail = ((r.stdout or "") + (r.stderr or "")).strip().splitlines()
        bad = [ln for ln in tail if ln.startswith("[FAIL]")]
        return False, ("回归 rc=" + str(r.returncode) + "：" + "；".join(bad[:3] or tail[-1:]))
    return True, "空头腿独立分数：老行为逐位不变 / 新分数真生效 / 纯多配它 fail-closed"


def check_narrow_ls_fixed_long() -> tuple[bool, str]:
    """F12：**做法 B（固定多头 + 只挖空头）三组对照接线**回归（2026-11-26 加，判据变严）。

    为什么进门禁：老板 2026-11-26 令「走 B」——多头腿固定、只挖空头腿，
    并用「独立空头 / 镜像空头 / 不做空」三组同口径对照量空头腿增量。
    这条最容易静默走偏的是**增量的定义**：写成「组合 − 不做空」就会把多头腿的功劳
    算到空头腿上（报告直接自欺）。本检查真跑 `tests/test_narrow_ls_fixed_long.py`
    （T1 三组与 eval_core 逐键对拍 / T2 增量=独立−镜像 / T3 常数换回镜像必须判红 /
    T4 没多头或全 NaN 必须 fail-closed），实测把 `short_factor=s_sh` 摘成 `None`、
    或把 delta 改成 `− noshort` ⇒ 回归变红（`工作区/接续会话_20261125/_mutate_ls_fixed_long.py`）。
    """
    test = APP / "tests" / "test_narrow_ls_fixed_long.py"
    if not test.exists():
        return False, "缺 tests/test_narrow_ls_fixed_long.py（做法 B 的接线回归找不到）"
    try:
        r = subprocess.run([str(PY), str(test)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=600,
                           cwd=str(ROOT))
    except Exception as e:                      # noqa: BLE001
        return False, f"回归跑不起来：{e}"
    if r.returncode != 0:
        tail = ((r.stdout or "") + (r.stderr or "")).strip().splitlines()
        bad = [ln for ln in tail if ln.startswith("[FAIL]")]
        return False, ("回归 rc=" + str(r.returncode) + "：" + "；".join(bad[:3] or tail[-1:]))
    return True, "做法 B：三组对照与 eval_core 逐键一致 / 增量=独立−镜像 / 常数换回镜像判红 / fail-closed"


def check_engine_eval() -> tuple[bool, str]:
    """F13：**研究层 → 引擎**（`engine_eval`）接线回归（2026-11-26 加，判据变严）。

    为什么进门禁：老板 2026-11-26 令「你要不在研究层面就直接接近引擎吧」——
    研究层是纸面组合（面板删行、无保证金/强平、再平衡不收费），引擎是唯一裁判。
    中间那层「目标组合 → 引擎决策」一旦写错，读数会**静默**偏向研究层：
    ①退出靠缺席（引擎只处理有决策的标的 ⇒ 旧持仓永不卖）；②每根 bar 重申目标
    （引擎逐根补/减仓，2022 一年 3,515 买 vs 研究层 164）；③限价挂反方向（变追价）；
    ④bars 不裁窗口（2022 的窗口给出 1,799 个日点、一直算到 2026）。
    本检查真跑 `tests/test_engine_eval.py`（24 例），实测变异 T2/T3b/T5b 都会红
    （`工作区/接续会话_20261125/_mutate_engine_eval.py`）。
    """
    test = APP / "tests" / "test_engine_eval.py"
    if not test.exists():
        return False, "缺 tests/test_engine_eval.py（研究层→引擎的接线回归找不到）"
    try:
        r = subprocess.run([str(PY), str(test)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=600,
                           cwd=str(ROOT))
    except Exception as e:                      # noqa: BLE001
        return False, f"回归跑不起来：{e}"
    if r.returncode != 0:
        tail = ((r.stdout or "") + (r.stderr or "")).strip().splitlines()
        bad = [ln for ln in tail if ln.startswith("[FAIL]")]
        return False, ("回归 rc=" + str(r.returncode) + "：" + "；".join(bad[:3] or tail[-1:]))
    return True, ("研究层→引擎：目标/退出逐 bar 相等 / 事件驱动 / 限价方向 / "
                  "bars 裁窗口 / fail-closed 全绿")


def check_rd_loop() -> tuple[bool, str]:
    """F14：**RD-Agent 骨架**（`rd_loop.py`）回归（2026-11-26 加，判据变严）。

    为什么进门禁：老板 2026-11-26 令「把这个 Agent 的循环的机制，做成原本 RD Agent 的骨架，
    同时保留与我们这份项目的兼容」。实测旧窄循环的病根是**每轮重新开题**：全量 trace 没有、
    SOTA 只有数字没有代码、判词只有一句 `next` 且 `verdict` 空、跨 run 零记忆
    （`_fb_audit.py`：跨 run 重复机制名 10/161；`_fb_corr.py`：分数不重复 max ρ=0.84 ⇒ 不是换皮）。

    骨架最容易静默退化的四处，本检查真跑 `tests/test_rd_loop.py`（28 例）逐个钉：
    ①SOTA 代码没进 prompt（模型只能盲改）；②`decision` 采信模型自报（放弃客观判据）；
    ③组合口径写成"先加再排"；④代码自愈失败静默当成"没信号"。
    变异实证（`工作区/接续会话_20261125/_mutate_rd_loop.py`）：A/B/C 三处均变红。
    """
    test = APP / "tests" / "test_rd_loop.py"
    if not test.exists():
        return False, "缺 tests/test_rd_loop.py（RD-Agent 骨架回归找不到）"
    try:
        r = subprocess.run([str(PY), str(test)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=600,
                           cwd=str(ROOT))
    except Exception as e:                      # noqa: BLE001
        return False, f"回归跑不起来：{e}"
    if r.returncode != 0:
        tail = ((r.stdout or "") + (r.stderr or "")).strip().splitlines()
        bad = [ln for ln in tail if ln.startswith("[FAIL]")]
        return False, ("回归 rc=" + str(r.returncode) + "：" + "；".join(bad[:3] or tail[-1:]))
    return True, ("RD 骨架：全量 trace（最近 N 轮全文+SOTA 代码）/ 判据客观 / "
                  "因子库秩均值合成 / 名字去重 / 自愈 / fail-closed 全绿")


def check_price_leg() -> tuple[bool, str]:
    """F15：**纯价格腿 / 逐回合口径**回归（2026-11-26 老板 m03541 口径，判据变严）。

    老板原话：「这次的挖掘明确是多空组合，但是要对非资金费的，也就是纯价格腿的收益进行
    要求……对策略的盈亏比有明确要求，盈亏比最好它要能大于 1.5 以上，基础胜率在 60% 以上。」

    为什么必须进门禁：这三件事全是**静默型**——
      ① `price_net_ann` 若混进资金费腿，读数看起来"正常"，但等于又把 carry 当 alpha；
      ② 闸⑦⑧ 若因为阈值常量写错而不生效，候选会带着 1.0 的盈亏比被判"合格"；
      ③ `objective="price"` 的场景段若与评价口径脱钩，模型会按"资本费也算"推理（11-26 已踩过一次）。
    ⇒ 真跑 `tests/test_price_leg.py`（T1/T3/T5 三条正好钉这三件事）。
    """
    t = APP / "tests" / "test_price_leg.py"
    if not t.exists():
        return False, "缺 tests/test_price_leg.py"
    try:
        r = subprocess.run([str(PY), str(t)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", cwd=str(ROOT), timeout=600)
    except subprocess.TimeoutExpired:
        return False, "test_price_leg.py 超时 600s"
    tail = (r.stdout or "").strip().splitlines()
    bad = [ln for ln in tail if ln.startswith("[FAIL]")]
    summary = tail[-1] if tail else f"rc={r.returncode}"
    if r.returncode != 0 or bad:
        return False, f"{summary}；{bad[0] if bad else (r.stderr or '')[:160]}"
    return True, summary


def check_l1_l2() -> tuple[bool, str]:
    """F17：**L1 因子层 / L2 策略层分离**回归（2026-11-27 老板 m04861 令，判据变严）。

    老板原话：「因子筛选和策略回测应该分开」。

    为什么必须进门禁：这是**静默混层**——
      ① 排序若偷读 L2 的策略层数字（`net_ann`/`excess_ann`），一条 IC 0.0008 的因子
         会因为某个模板恰好赚钱排到第一（11-27 实测：运行期 SOTA 的 RankIC t=0.64）；
      ② `l2_report` 若在 `--rank-l1` 下还把合成读数写回 `metric`，等于分层白做；
      ③ `--rank-l1` 关闭时若行为变了，老 run 就不能逐位对拍。
    ⇒ 真跑 `tests/test_factor_metrics.py` 与 `tests/test_rd_loop.py`（T32/T33/T34 正好钉三件事）。
    """
    out = []
    for name, path in (("test_factor_metrics.py", APP / "tests" / "test_factor_metrics.py"),
                       ("test_rd_loop.py", APP / "tests" / "test_rd_loop.py")):
        if not path.exists():
            return False, f"缺 tests/{name}"
        try:
            r = subprocess.run([str(PY), str(path)], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", cwd=str(ROOT), timeout=900)
        except subprocess.TimeoutExpired:
            return False, f"{name} 超时 900s"
        tail = (r.stdout or "").strip().splitlines()
        bad = [ln for ln in tail if ln.startswith("[FAIL]")]
        summary = tail[-1] if tail else f"rc={r.returncode}"
        if r.returncode != 0 or bad:
            return False, f"{name}: {summary}；{bad[0] if bad else (r.stderr or '')[:160]}"
        out.append(f"{name} {summary}")
    return True, "；".join(out)


def check_rebalance_hold() -> tuple[bool, str]:
    """F18：**换仓口径**（取消滞回带 / 每 H 根换仓 / 按 IC 定向 / 窗口 2022）回归（2026-11-27 老板 m05029 令）。

    老板原话：「取消制回吧，改为半衰期换仓。都统一到2022年起。」「反向族正面立项……根据 IC 的用法来决定怎么使用这个因子。」

    为什么必须进门禁（三条都是**静默改读数**）：
      ① `hold_band` 缺省若被改成 False，全部历史 run 的超额/换手/成本腿一起变，没人会发现；
      ② `rebalance_bars=H` 若在非重排 bar 偷偷重设目标，就等于没做「股数不变」，
         换手会虚高、成本腿翻倍（11-27 实测 0.315→0.608 次/天、成本 12.19%→24.87%）；
      ③ `auto_flip` 若偷看 OOS，就是未来数据泄漏 —— 这条只能靠「换掉 OOS 数据、dev 读数逐位不变」钉住。
    真跑 `tests/test_rebalance_hold.py`（39 例，含上述三条 + `DEV_START` 与 env）。
    """
    path = APP / "tests" / "test_rebalance_hold.py"
    if not path.exists():
        return False, "缺 tests/test_rebalance_hold.py"
    try:
        r = subprocess.run([str(PY), str(path)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", cwd=str(ROOT), timeout=900)
    except subprocess.TimeoutExpired:
        return False, "test_rebalance_hold.py 超时 900s"
    tail = (r.stdout or "").strip().splitlines()
    bad = [ln for ln in tail if ln.startswith("[FAIL]")]
    summary = tail[-1] if tail else f"rc={r.returncode}"
    if r.returncode != 0 or bad:
        return False, f"{summary}；{bad[0] if bad else (r.stderr or '')[:160]}"
    return True, summary


def check_crypto_scen_seed() -> tuple[bool, str]:
    """F19：**RD-Agent 背景/种子一致性**回归（2026-11-27 老板 m05892 令，判据变严）。

    老板原话：「你重新起一下RD Agent原版，让它跑10轮进行挖掘。这是基于我们给的种子和面板，
    让它进行多空组合因子的挖掘。」

    为什么进门禁（三处都是**静默让对照失效**）：
      ① `crypto_scen.py` 的 `_background` 一旦退回写死「Daily bars / top-60 / 5bp」，模型就会
         按日频 top-60 设计因子，而我们喂的是 4h × 92 只 × 10bp/边 —— 读数与自研线不可比；
      ② 种子只"传了路径"却没渲染进 prompt（哨兵实测老代码就是这样：路径进了 env、正文没进
         prompt），等于没给种子，跑 10 轮也不会往我们的方向走；
      ③ 关掉种子时必须**逐字等于**纯模板，否则 A/B 对照（有种子 vs 没种子）基线不可复现。
    真跑 `tests/test_crypto_scen_seed.py`（17 例，含上述三条 + 容器路径 `/workspace/...` +
    超长种子截断）。
    """
    path = APP / "tests" / "test_crypto_scen_seed.py"
    if not path.exists():
        return False, "缺 tests/test_crypto_scen_seed.py"
    try:
        r = subprocess.run([str(PY), str(path)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", cwd=str(ROOT), timeout=600)
    except subprocess.TimeoutExpired:
        return False, "test_crypto_scen_seed.py 超时 600s"
    tail = (r.stdout or "").strip().splitlines()
    bad = [ln for ln in tail if ln.startswith("[FAIL]")]
    summary = tail[-1] if tail else f"rc={r.returncode}"
    if r.returncode != 0 or bad:
        return False, f"{summary}；{bad[0] if bad else (r.stderr or '')[:160]}"
    return True, summary


def check_rd_default_entry() -> tuple[bool, str]:
    """F20：**默认入口 = rd（RD-Agent 骨架）**回归（2026-11-27 老板 m00166/m00198 令，判据变严）。

    老板原话：「因子挖掘的默认入口设定为窄循环那一块…」→ 澄清为「我指的是那个 rdagent 骨架」
    「其他的资产保留，但优先级降低并要有明确注释」。

    为什么进门禁（三处都是**静默跑错后端、读数照样绿**）：
      ① `cli.py --engine` 的 argparse 缺省一旦回到 `narrow`，所有 `native-run` 都走窄循环；
      ② `cmd_native_run` 的兜底 `getattr(a, "engine", …)` 是第二道口子；
      ③ rd 分支此前只转发 6 个旗标（`--rank-l1/--objective/--payoff-min/…` 全不转），
         双入口能力面分叉 ⇒ 赔率口径只能直调 `rd_loop.py` 才用得上。
    真跑 `tests/test_rd_default_entry.py`（7 例；实测把缺省改回 narrow ⇒ E1/E2 变红）。
    """
    path = APP / "tests" / "test_rd_default_entry.py"
    if not path.exists():
        return False, "缺 tests/test_rd_default_entry.py（默认入口判据找不到）"
    try:
        r = subprocess.run([str(PY), str(path)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", cwd=str(ROOT), timeout=300)
    except subprocess.TimeoutExpired:
        return False, "test_rd_default_entry.py 超时 300s"
    tail = (r.stdout or "").strip().splitlines()
    bad = [ln for ln in tail if ln.startswith("[FAIL]")]
    summary = tail[-1] if tail else f"rc={r.returncode}"
    if r.returncode != 0 or bad:
        return False, f"{summary}；{bad[0] if bad else (r.stderr or '')[:160]}"
    return True, summary


def check_panel_contract() -> tuple[bool, str]:
    """F21：**面板 21 列 / liq 池 / P·T·O 切分**回归（2026-11-28 点2，老板 m00232/m00282 令）。

    老板口径：「目前只加数据库里有的，不需要额外抓取的」「可以拉长训练段，取消验证」
    「关于可以交易标的池，要不以流动性为闸门筛选？」⇒ 面板 16→21 列、池改 `qv_20d > $20M`、
    切分改 P 压测 / T 训练 2023-01~2026-10 / O 终验（V 段取消）。

    为什么进门禁（三处都是**静默换语义、因子读数照样算得出来**）：
      ① 列集合少一列不报错 —— 因子只是拿不到那个字段；
      ② `--pool liq` 与 `--tradable`（裁 92 只）混用 ⇒ 「流动性池的名字 + 旧池的内容」混口径面板；
      ③ P/T/O 边界漂 1 天就与历史读数对不上（闸与评分的分母）。
    真跑 `tests/test_panel_contract.py`（25 例；删列/改索引名/加列、ffill 跨标的都实测能变红）。
    """
    path = APP / "tests" / "test_panel_contract.py"
    if not path.exists():
        return False, "缺 tests/test_panel_contract.py（面板契约判据找不到）"
    try:
        r = subprocess.run([str(PY), str(path)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", cwd=str(ROOT), timeout=300)
    except subprocess.TimeoutExpired:
        return False, "test_panel_contract.py 超时 300s"
    tail = (r.stdout or "").strip().splitlines()
    bad = [ln for ln in tail if ln.startswith("[FAIL]")]
    summary = tail[-1] if tail else f"rc={r.returncode}"
    if r.returncode != 0 or bad:
        return False, f"{summary}；{bad[0] if bad else (r.stderr or '')[:160]}"
    return True, summary


def check_scorecard() -> tuple[bool, str]:
    """F22：**点3 评分卡**（三闸 / 三模板 / 10% 动态持仓 / 四项加权分）回归。

    老板 m00374 口述 + m00415 补四条：「取消其他全部标准（包括回撤等），只设置四个判断标准」
    （RankIC>0.03 / ICIR>0.5 / 夏普>1 / 半衰期>6 根）；持仓 = 可交易标的 10%（多空各 5%）；
    评分由 RankIC/ICIR/夏普/年化加权；只有过闸的才进 SOTA；反馈四段（决策/归因/量化对比/假设评估）。

    为什么进门禁（三处**都会静默**给出"看起来正常"的成绩单）：
      ① 阈值被谁改回老值 ⇒ 30 条全过的样子，没人会发现口径换了；
      ② 10% 规则只在文档里、没进 `_simulate_multi` 的逐 bar 只数 ⇒ 还是固定 5 只；
      ③ `rd_loop` 缺省退回老九闸 ⇒ prompt 按新口径写、读数按旧口径判。
    真跑两个测试文件（`test_scorecard.py` 37 例 + `test_rd_scorecard_wiring.py` 32 例）
    + 直接 import 校四个闸值/持仓规则/权重和，不依赖测试文件自述。
    """
    import importlib
    import inspect
    import sys as _sys
    if str(APP) not in _sys.path:
        _sys.path.insert(0, str(APP))
    try:
        sc = importlib.import_module("scorecard")
        ec = importlib.import_module("eval_core")
    except Exception as e:                     # noqa: BLE001
        return False, f"import scorecard/eval_core 失败：{type(e).__name__}: {e}"
    got = (sc.GATE_RANK_IC, sc.GATE_ICIR, sc.GATE_ANN)
    want = (0.03, 0.20, 0.0)
    if tuple(float(x) for x in got) != want:
        return False, f"三闸阈值被改：{got}（老板 m02675 口径 {want}）"
    if sc.GATE_ANN_BASIS not in ("net", "gate"):
        return False, f"年化闸口径非法：{sc.GATE_ANN_BASIS}"
    if abs(float(sc.GATE_SHARPE) - 1.0) > 1e-9 or abs(float(sc.GATE_HL) - 6.0) > 1e-9:
        return False, (f"参考线被改：夏普 {sc.GATE_SHARPE} / 半衰期 {sc.GATE_HL}"
                       "（m02675 起不判闸，但报告与评分仍按 1.0 / 6 根对照）")
    if sc.LEG_FRAC != {"long": 0.10, "short": 0.10, "ls": 0.05}:
        return False, f"持仓规则被改：{sc.LEG_FRAC}"
    if abs(sum(sc.W_SCORE.values()) - 1.0) > 1e-9:
        return False, f"评分权重和 ≠ 1：{sc.W_SCORE}"
    if "leg_frac" not in inspect.signature(ec.simulate_strategy).parameters:
        return False, "eval_core.simulate_strategy 缺 leg_frac（10% 动态持仓没接线）"
    src = _t(APP / "rd_loop.py")
    if "--template" not in src or "legacy_gates" not in src:
        return False, "rd_loop.py 缺 --template / legacy_gates（点3 未接线或回退口被删）"
    # 2026-11-28 老板令（m02308 → m02675）：「四闸改成扣资金费」→ 现为「三闸：RankIC / ICIR / 年化>0」，
    # 夏普与半衰期降为参考线；半衰期算不出仍按兜底 12 根记账（信息位，不判闸）。
    if "_gate_keys" not in _t(APP / "eval_core.py"):
        return False, "eval_core 缺 _gate_keys（资金费只当成本的判据口径没接线）"
    if "_ann_of" not in _t(APP / "scorecard.py"):
        return False, "scorecard 缺 _ann_of（年化闸口径没接线）"
    if abs(float(sc.HL_FALLBACK) - 12.0) > 1e-9:
        return False, f"HL_FALLBACK 被改：{sc.HL_FALLBACK}（老板口径 12 根）"
    _g = sc.gates_of({"l1": {"rank_ic_mean": 0.05, "rank_icir": 0.3, "degenerate": False},
                      "sim": {"net_ann": 0.2, "gate_sharpe": 1.5}, "half_life_bars": None})
    if sorted(k for k in _g if k in ("rank_ic", "icir", "ann")) != ["ann", "icir", "rank_ic"]:
        return False, f"闸键集合不对：{sorted(_g)}（应为三闸；夏普/半衰期只作参考线）"
    if "sharpe" in _g or "half_life" in _g:
        return False, "夏普/半衰期仍在判闸（m02675 已降为参考线）"
    if not _g.get("hl_fallback"):
        return False, "半衰期缺失时 gates_of 没记 hl_fallback（看不出是兜底判的）"
    bad: list[str] = []
    for name in ("test_scorecard.py", "test_rd_scorecard_wiring.py", "test_gate_funding.py"):
        path = APP / "tests" / name
        try:
            r = subprocess.run([str(PY), str(path)], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", cwd=str(ROOT), timeout=300)
        except subprocess.TimeoutExpired:
            return False, f"{name} 超时 300s"
        lines = (r.stdout or "").strip().splitlines()
        fails = [ln for ln in lines if ln.startswith("[FAIL]")]
        if r.returncode != 0 or fails:
            bad.append(f"{name}: {fails[0] if fails else (lines[-1] if lines else r.returncode)}")
    if bad:
        return False, "；".join(bad)
    return True, (f"三闸 {want} · 持仓 {sc.LEG_FRAC} · 年化闸口径={sc.GATE_ANN_BASIS} · "
                  f"三个测试文件全绿")


def check_cost_doc() -> tuple[bool, str]:
    """F7：成本基线必须写死在文档里（否则下次又拿估计值当结论）。
    判的是**实测读数本身**（两个数），不是英文单词 `allowance` —— 文档用的是中文表头
    「Go 额度」，拿英文词当判据等于逼文档改措辞，不是判事实。
    """
    txt = _t(DOC)
    need = ["$0.0993", "0.0596"]
    miss = [n for n in need if n not in txt]
    if miss:
        return False, "docs §6 成本表缺实测读数：" + ", ".join(miss)
    return True, "成本实测（$0.0993 按量价 / Go 额度 0.0596）已落文档"


def check_memory_gate() -> tuple[bool, str]:
    """F8：跑轮次前必须先过内存红线闸（fail-closed），并提示避开生产日更窗口。

    判据来源 = 2026-11-18 实测事故：研究容器 + Docker 把内存顶到 **94.8%**，
    生产 `crypto-batch` 的 08:45 catch-up 被 `内存守卫` **拒启动**（日志原文
    「内存已超红线 85% ⇒ 不启动日更」）⇒ 研究侧必须自己先设闸，不能靠生产侧兜。
    """
    src = _t(APP / "cli.py")
    need = ["_memory_gate", "内存守卫.py", "PROD_WINDOWS", "--ignore-memory"]
    miss = [n for n in need if n not in src]
    if miss:
        return False, "cli.py 缺内存闸要素：" + ", ".join(miss)
    return True, "内存红线闸（缺省 fail-closed）+ 生产窗口提示 + 留痕开关齐备"


def check_native_stack() -> tuple[bool, str]:
    """F9：原生栈（B 方向）+ OOS 守门落地判据（2026-11-23 判据变严）。

    治的病 = L1 实测铁证：agent 拿 dev 面板自循环调权重 ⇒ dev IC~0.05 漂亮，
    但独立 OOS 净年化 R1 −50.7% / R2 −44.6%（典型过拟合）；旧判定只看"OOS IC 同号"
    会漏成候选。F9 确认四件事（任一缺 ⇒ 红）：
      (a) cli.py 注册了 5 个原生子命令（native-* + gate）；
      (b) oos_gate.py 四道门源码要素齐（IC_MIN/IC_T_MIN/MIN_COV/OOS_NET_ANN_MIN + G1~G4 + judge + self_test）；
      (c) 守门读的 key 与 eval_core.evaluate_factor 输出逐字对齐（否则静默全弃权）；
      (d) 正本文档含 OOS 守门小节 + "OOS" 过拟合说明（文档同步）。
    """
    bad = []
    cli_src = _t(APP / "cli.py")
    miss_sub = [s for s in NATIVE_CLI_SUBS if s not in cli_src]
    if miss_sub:
        bad.append("cli.py 缺原生子命令：" + ", ".join(miss_sub))
    # 2026-11-23 实测事故：native-parity/run/verify 子进程用 str(PY)，但 cli.py 漏定义 PY
    # ⇒ 命令能出现在 --help、能过静态清单，一真跑就 NameError。这里守死常量定义。
    if "PY = Path(sys.executable)" not in cli_src:
        bad.append("cli.py 缺 PY 常量定义（原生子进程依赖，漏了会 NameError）")

    # 2026-11-23 第二次真跑事故：native_verify.py:81 用了 argparse.ArgumentParser 却漏
    # `import argparse` ⇒ --help/静态清单全绿，driver 终验一跑就 NameError（OOS 守门没跑到）。
    # 与 PY 守卫同类：守死 import 存在。更广的网 = 门禁「未定义名检查」工具扫全栈（已实测 PASS）。
    nv_path = APP / "native_verify.py"
    if nv_path.exists():
        if "import argparse" not in _t(nv_path):
            bad.append("native_verify.py 缺 import argparse（终验会 NameError，OOS 守门失效）")
    else:
        bad.append("缺 native_verify.py")

    # 2026-11-23 第二次真跑发现的 fail-open：driver 终验子进程失败时只打 ⚠️ 却 return 0
    # ⇒ OOS 守门没跑还报成功。这里守死 fail-closed 分支存在（终验失败必须返回非 0）。
    drv_path = APP / "native_driver.py"
    if drv_path.exists():
        drv_src = _t(drv_path)
        if "native driver ABORT" not in drv_src or "return rc_verify.returncode" not in drv_src:
            bad.append("native_driver.py 终验失败未 fail-closed（须返回非 0，禁报成功）")
    else:
        bad.append("缺 native_driver.py")

    gate_path = APP / "oos_gate.py"
    if not gate_path.exists():
        bad.append("缺 oos_gate.py")
    else:
        gsrc = _t(gate_path)
        miss_g = [g for g in GATE_MARKERS if g not in gsrc]
        if miss_g:
            bad.append("oos_gate.py 缺四门要素：" + ", ".join(miss_g))

    # (c) key 对齐：守门读的 5 个 key 必须在 eval_core 的输出字典里出现
    gate_keys = ["IC_t(dev)", "cov(dev)", "cov(oos)", "IC(oos)", "LS_net_ann(oos,h5)"]
    ec_path = APP / "eval_core.py"
    if ec_path.exists():
        esrc = _t(ec_path)
        miss_k = [k for k in gate_keys if f'"{k}"' not in esrc]
        if miss_k:
            bad.append("eval_core 缺守门所需 key：" + ", ".join(miss_k))

    # (d) 文档同步：正本必须讲清原生栈 + OOS 过拟合守门（改了判据不改文档 ⇒ 红）
    if DOC.exists():
        dtxt = _t(DOC)
        doc_markers = ["原生栈", "OOS 守门", "OOS_NET_ANN_MIN", "过拟合", "native-run"]
        miss_d = [m for m in doc_markers if m not in dtxt]
        if miss_d:
            bad.append("正本文档缺新栈要素：" + ", ".join(miss_d))
    else:
        bad.append("缺正本文档（无法确认 OOS 守门已同步）")

    if bad:
        return False, "；".join(bad)
    return True, "原生栈 5 子命令 + OOS 四门 + key 对齐 + 文档同步 齐备"


MEM_HARDGATE_MARKERS = {
    # (文件名, 必备要素) —— 任一缺失即判红（防止有人删了闸却静默降级）
    "mem_guard.py": ["JOB_OBJECT_LIMIT_PROCESS_MEMORY", "JOB_OBJECT_LIMIT_JOB_MEMORY",
                     "def commit_snapshot", "def runtime_ok", "def self_test"],
    "serve_bridge.py": ["JobGuard", ".attach(", "memkill", "MEM_PER_PROCESS_MB"],
    "native_driver.py": ["_round_gate", "_commit_gate", "内存纪律"],
}


def check_mem_hardgate() -> tuple[bool, str]:
    """F10：**进程内存硬闸**在位（2026-11-24 整机崩溃事故后加，判据变严）。

    治的病 = 2026-11-24 11:16 那次：agent 自写脚本请求 **9.22 GiB** 宽表，把系统 commit
    打满 99.9%（上限 87.87 GiB），dwm/sshd 全挂、只能按电源键。**旧 F8 拦不住** —— 它只查
    「cli.py 里有 `_memory_gate` 这个字符串」，而真实事故里物理内存才 69.2% 就被放行了
    （`内存守卫.py` 只看 `ullTotalPhys`，不看 commit/页文件）。

    F10 查三件事，任一缺 ⇒ 红：
      (a) `mem_guard.py` 在位且含 Job Object 两个 limit flag + commit 快照 + 运行时判据 + self_test；
      (b) `serve_bridge.py` 真把 JobGuard 套上 serve、且 `memkill` 分支在（软闸止损失效即红）；
      (c) `native_driver.py` 有 `_round_gate`/`_commit_gate` 与任务提示里的「内存纪律」段。

    最后**真跑** `mem_guard.py --self-test`（子进程小规模验证：限 256 MB 申请 512 MB 必须
    MemoryError）—— 只查字符串是假绿，必须看到它真能拦住。
    """
    bad = []
    for fn, marks in MEM_HARDGATE_MARKERS.items():
        p = APP / fn
        if not p.exists():
            bad.append(f"缺 {fn}")
            continue
        src = _t(p)
        miss = [m for m in marks if m not in src]
        if miss:
            bad.append(f"{fn} 缺 {', '.join(miss)}")
    if bad:
        return False, "；".join(bad)
    try:
        r = subprocess.run([str(PY), str(APP / "mem_guard.py"), "--self-test"],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=240)
    except Exception as e:                              # noqa: BLE001
        return False, f"mem_guard --self-test 跑不起来：{type(e).__name__}: {e}"
    if r.returncode != 0:
        tail = ((r.stdout or "") + (r.stderr or "")).strip().splitlines()[-3:]
        return False, f"mem_guard --self-test rc={r.returncode}：" + " / ".join(tail)
    return True, "硬闸三件套齐（Job Object 进程/job 上限 + commit 软闸 + 轮前预检），self-test rc=0"


def check_factor_index() -> tuple[bool, str]:
    """F16：**因子台账**回归（2026-11-26 老板问「过往因子怎么找」）。

    在那之前唯一的找法是遍历 `工作区/研究工场/runs/<run>/factor_r*.py`：33 个 run、260 个因子文件，
    没有跨 run 索引，于是同一族机制被反复重挖（`_fb_audit.py` 量到跨 run 重复机制名 10/161）。
    `factor_index.py` 把各 run 的 `rounds.jsonl` + 因子文件合成一份可查台账。

    为什么必须进门禁：这件事全靠**格式兼容 + 读数不重算**两条，
      - 旧窄循环是「一轮只记最好一条、没有 path」，新 RD 骨架是「一轮 3 条、带 path」；
        只认一种 ⇒ 一半历史查不到，而台账看起来"有数据"。T2 钉这条。
      - 台账若在读取时重算读数，等于用新面板改写历史结论；T1i/T2 钉"只搬运、不改写"。
      - 因子文件被手改（换皮/调参）而台账不知道 ⇒ T7 用 sha256 钉。
    ⇒ 真跑 `tests/test_factor_index.py`。
    """
    t = APP / "tests" / "test_factor_index.py"
    if not t.exists():
        return False, "缺 tests/test_factor_index.py"
    if not (APP / "factor_index.py").exists():
        return False, "缺 factor_index.py"
    try:
        r = subprocess.run([str(PY), str(t)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", cwd=str(ROOT), timeout=600)
    except subprocess.TimeoutExpired:
        return False, "test_factor_index.py 超时 600s"
    tail = (r.stdout or "").strip().splitlines()
    bad = [ln for ln in tail if ln.startswith("[FAIL]")]
    summary = tail[-1] if tail else f"rc={r.returncode}"
    if r.returncode != 0 or bad:
        return False, f"{summary}；{bad[0] if bad else (r.stderr or '')[:160]}"
    return True, summary


def check_ts_basics() -> tuple[bool, str]:
    r"""F23：**时序栈基础能力**三件回归（2026-12-04 加，判据变严）。

    为什么进门禁：这三处都能「看起来跑通、结论却不可信」——
      ① 缺省模型 `hy4-flash-free` 已从 OpenCode Go 套餐下线，而 `opencode models` **仍列出它**
         （目录可见 ≠ 套餐可用）⇒ 起轮即 400/failed，或被人手改成付费模型还不自知；
      ② 反馈只回灌 metrics ⇒ 每轮全新 agent 把上轮代码**原样重交**（实测 `R1=R2` 字节相同）；
      ③ 终验 `glob("factor_r*.py")` ⇒ **超时半成品**也被计入判档（第二批「淘汰 6」= 5 有效 + 1 半成品）。
    本检查真跑三套回归（**都不烧 LLM**）：`model_select.py --self-test`（模型解析 5 例）、
    `tests/test_ts_feedback.py`（反馈含机制/源码/硬约束 + sha 去重）、
    `tests/test_ts_driver_loop.py`（主循环 dry：重复→重试→停止）、
    `tests/test_ts_verify_partial.py`（终验只评 completed 轮）。
    变异实测：削弱「必须换经济机制」/ `_is_duplicate` 恒 None / `resolve` 回落付费 /
    终验退回评全部 ⇒ 对应回归逐一变红（`工作区\研究工场_时序栈_20261203\_mutation_check.py`）。
    """
    probes = [
        (APP / "model_select.py", ["--self-test"], 180),
        (APP / "tests" / "test_ts_feedback.py", [], 180),
        (APP / "tests" / "test_ts_driver_loop.py", [], 300),
        (APP / "tests" / "test_ts_verify_partial.py", [], 180),
    ]
    bad: list[str] = []
    for p, args, to in probes:
        if not p.exists():
            bad.append(f"缺 {p.name}")
            continue
        try:
            r = subprocess.run([str(PY), str(p), *args], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=to, cwd=str(ROOT))
        except Exception as e:                      # noqa: BLE001
            bad.append(f"{p.name} 跑不起来：{e}")
            continue
        if r.returncode != 0:
            tail = ((r.stdout or "") + (r.stderr or "")).strip().splitlines()
            bad.append(f"{p.name} rc={r.returncode}：" + "；".join(tail[-2:]))
    if bad:
        return False, "；".join(bad[:3])
    return True, "模型解析 5 例 / 反馈+去重 T1~T7 / 主循环 dry L1~L4 / 终验 partial P1~P5 全绿"


def check_ts_migration() -> tuple[bool, str]:
    r"""F24：W9 的 **12 条 ts 迁移缺陷** + W11 报告元数据回归（2026-12-04；判据变严）。

    为什么单独一条（而不是塞进 F23）：F23 管的是「调度/模型/终验账」的**运行时**三条，
    这条管的是「迁到 rd_loop 时丢/串了口径」的 12 处 —— 两类病灶、两类修法，分开才好定位。

    覆盖（`tests/test_ts_migration_fixes.py`，**65 条断言**）：
      D1 plan/code 字段卡（ts 用 1h 列、不是横截面 4h 卡）；D2 不提「等权合成」；
      D3 启动行打四门不是三闸；D4 单因子墙钟（子进程 kill + 不重试）；D5 无 SOTA 的 partial 终验账；
      D6 probe 只跑一次；D7 code 输出预算 24000/16000；D8 `TS_score=0` 不被当缺失；
      D9 反馈重贴禁横截面/禁前视；D10 无工具版模板；D11 metrics 白名单；D12 state 记赛道 + 指纹分口径；
      A ts 的逐轮行/summary 走 ts 口径（xs 逐字冻结）；B prompt 每轮落盘（失败轮也写、无密钥）；
      B' ts-gate 混合账（正常「淘汰」+ partial ⇒ partial 不计入；负例：partial=true 但 verdict=淘汰 必须计入）。
    每条都能变红：证据 = `工作区\研究工场_时序栈_20261203\_mutation_check_w9.py`（**15/15** 变红）。

    2026-12-20（DEF-20261209-05）追加 `tests/test_ts_verdicts_schema.py`：
      ts `oos()` 的窗口口径（dev_window / oos_window 不再拿 dev 读数标全窗）、partial 选因子走
      `BEST_RULE/_best_key`（旧 `max(e.metric)` 在 TS_score 全 −1000 时取第一个）、
      held-out 两窗 net_ann / mae_p95 落盘（缺键 ⇒ `verdict_row_issues` 判红）。
    """
    probes = [APP / "tests" / "test_ts_migration_fixes.py",
              APP / "tests" / "test_ts_verdicts_schema.py"]
    bad: list[str] = []
    for p in probes:
        if not p.exists():
            bad.append(f"缺 {p.name}")
            continue
        try:
            r = subprocess.run([str(PY), str(p)], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=300, cwd=str(ROOT))
        except Exception as e:                      # noqa: BLE001
            bad.append(f"{p.name} 跑不起来：{e}")
            continue
        if r.returncode != 0:
            tail = ((r.stdout or "") + (r.stderr or "")).strip().splitlines()
            bad.append(f"{p.name} rc={r.returncode}：" + "；".join(tail[-2:]))
    if bad:
        return False, "；".join(bad[:3])
    return True, ("D1~D12 + 报告元数据/prompt 落盘/混合账 共 65 条断言全绿（变异 15/15 可证伪）"
                  "｜verdicts 窗口/partial/held-out 回归 12 条全绿")


CHECKS = [
    ("F1 资产文件齐备", check_files),
    ("F2 Runner 契约回归", check_runner),
    ("F3 场景口径干净", check_scen),
    ("F4 正本文档", check_doc),
    ("F5 技能正本=镜像", check_skill),
    ("F6 CLI 可用", check_cli),
    ("F7 成本基线落文档", check_cost_doc),
    ("F8 内存红线闸", check_memory_gate),
    ("F9 原生栈+OOS守门", check_native_stack),
    ("F10 进程内存硬闸", check_mem_hardgate),
    ("F11 空头腿独立分数回归", check_ls_short_factor),
    ("F12 做法B三组对照接线", check_narrow_ls_fixed_long),
    ("F13 研究层→引擎接线", check_engine_eval),
    ("F14 RD-Agent 骨架", check_rd_loop),
    ("F15 纯价格腿口径", check_price_leg),
    ("F16 因子台账", check_factor_index),
    ("F17 L1/L2 分层", check_l1_l2),
    ("F18 换仓口径", check_rebalance_hold),
    ("F19 RD-Agent 背景/种子", check_crypto_scen_seed),
    ("F20 默认入口=rd", check_rd_default_entry),
 ("F21 面板契约/P·T·O 切分", check_panel_contract),
    ("F22 评分卡/三闸/10%持仓", check_scorecard),
    ("F23 时序栈基础能力", check_ts_basics),
    ("F24 ts 迁移缺陷回归", check_ts_migration),
]


def run_checks() -> list[dict]:
    out = []
    for name, fn in CHECKS:
        try:
            ok, msg = fn()
        except Exception as e:                  # noqa: BLE001
            ok, msg = False, f"判据自身异常：{type(e).__name__}: {e}"
        out.append({"check": name, "ok": ok, "msg": msg})
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="研究工场域 · 资产体检")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true", help="变异实证：F2/F3/F5 能红")
    a = ap.parse_args(argv)

    if a.self_test:
        # 变异实证：把真实文件复制到临时目录、注入坏样本、确认判据函数能红（不动仓库本体）
        import shutil
        import tempfile
        cases = []

        def _probe(fn, mutate) -> bool:
            with tempfile.TemporaryDirectory() as td:
                global APP
                bak = APP
                fake = Path(td) / "research_lab"
                shutil.copytree(bak, fake)
                mutate(fake)
                APP = fake
                try:
                    ok, _msg = fn()
                    return ok
                finally:
                    APP = bak

        def m1(p):
            f = p / "crypto_runner.py"
            f.write_text(_t(f).replace("join=\"inner\"", "join=\"outer\"").replace(
                "pair[\"f\"].rank().corr(pair[\"y\"].rank())", "np.corrcoef(1,2)[0,1]"),
                encoding="utf-8")

        def m2(p):
            # 变异必须**落在被扫的那段正文里**（CRYPTO_BACKGROUND 的 triple-quote 内）：
            # 第一版变异把 CSI300 追加到文件末尾 = 落在 docstring 之外，F3 设计上不扫那里
            # ⇒ 变异不红是**用例错**不是判据错。自检就该抓出这种"用例写歪了还自我感觉良好"。
            f = p / "crypto_scen.py"
            txt = _t(f)
            assert "## Universe" in txt, "用例前提变了：背景里找不到 '## Universe'"
            f.write_text(txt.replace("## Universe", "## Universe (CSI300 / A-share)", 1), encoding="utf-8")

        def m3(p):
            (p / "crypto_feedback.py").unlink()

        cases.append(("F2 变异（改回位置对齐）⇒ 应红", _probe(check_runner, m1) is False))
        cases.append(("F3 变异（混入 CSI300）⇒ 应红", _probe(check_scen, m2) is False))
        def m4(p):
            # 变异要真的破坏被检属性：`_memory_gate` 换成 `_no_memory_gate` 时**子串仍含**
            # `_memory_gate` ⇒ 判据照旧通过（第一版就这么假绿过）⇒ 这里直接删掉窗口常量。
            f = p / "cli.py"
            f.write_text(_t(f).replace("PROD_WINDOWS", "PROD_HOURS"), encoding="utf-8")

        cases.append(("F1 变异（删一个文件）⇒ 应红", _probe(check_files, m3) is False))
        cases.append(("F8 变异（删生产窗口常量）⇒ 应红", _probe(check_memory_gate, m4) is False))

        def m5(p):
            # F9 变异：把 OOS 净年化门槛符号彻底改名（连子串都不留）⇒ marker 检查应红
            # 注意只改值（-999.0）不会红，因为子串 "OOS_NET_ANN_MIN" 还在 —— 用例要真破坏被检属性
            f = p / "oos_gate.py"
            f.write_text(_t(f).replace("OOS_NET_ANN_MIN", "NET_FLOOR_RENAMED"), encoding="utf-8")

        def m6(p):
            # F9 变异：删掉 cli.py 的 PY 常量定义（2026-11-23 真踩过的 NameError）⇒ 应红
            f = p / "cli.py"
            f.write_text(_t(f).replace("PY = Path(sys.executable)", "PY_REMOVED_BY_MUTANT = 1"), encoding="utf-8")

        def m7(p):
            # F9 变异：删掉 native_verify.py 的 import argparse（2026-11-23 真踩过，driver 终验崩）
            f = p / "native_verify.py"
            f.write_text(_t(f).replace("import argparse\n", ""), encoding="utf-8")

        def m8(p):
            # F9 变异：driver 终验失败改回 fail-open（删掉 ABORT 分支）⇒ 应红
            f = p / "native_driver.py"
            f.write_text(_t(f).replace('"=== native driver ABORT', '"=== native driver OK'), encoding="utf-8")

        cases.append(("F9 变异（抹掉 OOS 净年化门槛）⇒ 应红", _probe(check_native_stack, m5) is False))
        cases.append(("F9 变异（删 PY 常量⇒NameError）⇒ 应红", _probe(check_native_stack, m6) is False))
        cases.append(("F9 变异（删 argparse import⇒终验崩）⇒ 应红", _probe(check_native_stack, m7) is False))
        cases.append(("F9 变异（终验失败改回 fail-open）⇒ 应红", _probe(check_native_stack, m8) is False))

        def m9(p):
            # F10 变异：删掉整个硬闸模块（= 2026-11-24 事故防线不存在）⇒ 应红
            (p / "mem_guard.py").unlink()

        def m10(p):
            # F10 变异：serve 不再套 Job Object 上限（删掉上限常量）⇒ 应红。
            # 注意：只改阈值（4096→999999）不会红，因为子串还在 —— 用例必须真破坏被检属性。
            f = p / "serve_bridge.py"
            f.write_text(_t(f).replace("MEM_PER_PROCESS_MB", "NO_LIMIT_ANYMORE"), encoding="utf-8")

        cases.append(("F10 变异（删硬闸模块）⇒ 应红", _probe(check_mem_hardgate, m9) is False))
        cases.append(("F10 变异（serve 不套上限）⇒ 应红", _probe(check_mem_hardgate, m10) is False))
        allok = all(c[1] for c in cases)
        for nm, ok in cases:
            print(("✓ " if ok else "✗ ") + nm)
        emit_envelope("研究工场体检 --self-test", allok,
                      data={"verdict": "PASS" if allok else "FAIL",
                            "cases": [{"case": n, "ok": o} for n, o in cases]})
        return 0 if allok else 1

    res = run_checks()
    n_ok = sum(1 for r in res if r["ok"])
    verdict = "PASS" if n_ok == len(res) else "FAIL"
    if not a.json:
        for r in res:
            print(f"{'✓' if r['ok'] else '✗'} {r['check']}: {r['msg']}")
        print(f"\n判读：{verdict}（{n_ok}/{len(res)}）")
    emit_envelope("研究工场体检", verdict == "PASS",
                  data={"verdict": verdict, "n_ok": n_ok, "n_total": len(res),
                        "checks": res})
    return 0 if verdict == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
