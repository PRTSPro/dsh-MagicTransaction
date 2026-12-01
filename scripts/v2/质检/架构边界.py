# -*- coding: utf-8 -*-
r"""架构边界 —— 门禁域「架构边界」/「架构边界（自检）」

（2026-10-18 由架构审查探针 `工作区\架构审查_20261018\_probe\架构边界探针.py` 正式化：
 判据逻辑与探针逐位一致，只改名 + 补 docstring / 联动段 / 退出码说明。）

**它回答一个问题**：这份代码库的"宣称分层"和"实际依赖方向"是否一致？
本项目已有的事实：`scripts\v2\质检\未定义名检查.py` 抓"名字没定义"、
`契约兼容性.py` 抓"冻结接口变形"，但**没有任何判据抓依赖方向** ——
于是"共享层不许依赖域逻辑""数据层不许依赖 apps"这类口径，全靠人的记性
（与 2026-10-04 契约冻结前的处境同型：口径靠记性，破功时门禁全绿）。

判据（每条都能红）：
  A1 共享层（日志/lakedb/路径/原始层/交易日历/内存守卫/_cli/_common/_原始层助手）
     不得 import 任何非共享的 scripts\v2 模块。
  A2 scripts\v2 不得 import apps 侧模块（strategy / live / sim_train），
     白名单 = 对拍脚本（跨实现对拍**必须**消费另一侧的实现，这是设计而非泄漏），
     且白名单条目**必须逐条登记理由**（登记缺失 ⇒ 红，防止白名单静默膨胀）。
  A3 各资产域目录（落地\）不得 import 另一个域的域模块 —— 跨域复用只能经共享层。
  A4 被依赖数 ≥ 40 的共享模块必须出现在 FROZEN_INFRA 名单里（高扇入 = 事实上的公共契约，
     改它等于改公共接口；新出现的高扇入模块未登记 ⇒ 红，提示"它已是公共契约"）。

判据联动（门禁域「架构边界」/「架构边界（自检）」，2026-10-18 接入）
==================================================================
- **主检查**：`门禁.py::GATES` 的「架构边界」行 —— ⚠️ **必须带 `--check`**：不带时是"报告模式"
  （有违规也 rc=0，只打印），带 `--check` 才把违规变成 rc=1（门禁看 rc）。实测约 1s。
- **自检**：同一脚本的「架构边界（自检）」行（`--self-test`，**10 例**：临时目录注入违规再真跑）；实测约 1s。
  ⚠️ 为什么门禁里**必须两行**（主检查 + 自检）：`门禁可信度.py` 的 **G2 空转档**判据 ——
     同一脚本在 GATES 里**只**以 `--self-test` 出现 ⇒ 报「它守的是『自己不会坏』，不是
     『数据对不对』」；反之，只跑真判据而自检从不执行，就是本仓栽过四次的
     「判据事实上从不执行」（原始层质检自检 / 因子域 --full / 日志自检 / 日更机械自检）。

- ⚠️ **A1 与门禁「共享层边界」域重叠**（已知且有意保留，取严者为准）：「共享层边界」是**逐模块
  允许集**（更严，能抓共享层内部互依），本域 A1 是**目标分类**（共享层不得 import 非共享模块）。
  两条都上 ⇒ 同一个"共享层 → 域模块"违规报两次；A1 是本域 10 例自证之一，摘它要同时改自证，
  不在本次接线范围内（是否去重由 老板/Lead 拍板）。
- A3 登记表（`CROSS_LAYER_REGISTRY`）与 A2 白名单（`APPS_CONSUMERS`）是**棘轮**：
  已登记的边**不判红**，**新边不登记 ⇒ 红**；登记了却已消失 ⇒ 提示收紧（**不计硬失败**）。

用法：
    python 架构边界探针.py            # 报告（人读）
    python 架构边界探针.py --json     # 机器 envelope（schema=1 风格）
    python 架构边界探针.py --check    # 有违规 rc=1
    python 架构边界探针.py --self-test # 判据自证：临时注入违规 ⇒ 必须红；干净 ⇒ 必须绿
退出码：0 通过 / 1 违规 / 2 bad_args
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
import tempfile
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

ROOT = Path(r"E:\A-data")
V2 = ROOT / "scripts" / "v2"

# ---------------------------------------------------------------- 判定集合（解析层，勿写死路径）
APP_TOPS = ("strategy", "live", "sim_train")

#: 共享层（零内部依赖，被所有域消费）。**加入这里 = 宣称"它对域一无所知"**。
SHARED = {
    "日志", "lakedb", "路径", "原始层", "交易日历", "内存守卫",
    "_cli", "_common", "_原始层助手",
    # 2026-10-18 探针首跑暴露的两个漏登（它们**事实上**是共享层，只是目录在落地\ 下）：
    #   `_原始层助手`：被 东财落地 / 中证调样公告落地 / 期货日更 / 财务免费源日更 4 个**不同域** import
    #                  —— 跨域复用经共享层是设计，被误报成"跨域互引"是判定集的错，不是代码的错。
    #   `分钟备用通道`：被 分钟腾讯日更 / 通道巡检 import（A 股行情域的两个单元）。
    # ⚠️ 把模块列进 SHARED = **宣称"它对域一无所知"**；这张表就是"事实耦合面"的登记处，改它要写理由。
    "_原始层助手", "分钟备用通道",
    # 2026-10-26（DEF-20261026-32）：`_写后核对`（write_verified / replace_verified /
    # commit_verified）是**写库护栏的共享层** —— 它对"哪个域、哪张表"一无所知（入参只有
    # `table`/`where`/`expect`），却被 5 个**不同域**的落地脚本 import：财务免费源日更 /
    # 公告日更 / 派生频率落地 / 中证成分区间重建 / 指数成分月度落地。
    # 列在 SHARED 成立（零域知识）；而且**必须共用一份** —— 各脚本自己抄一遍读回核对
    # 就又造了第二真相，那正是本单要修的"各家自己决定读不读回"。
    "_写后核对",
    # 2026-11-12（门禁 [65] A1）：`宽度` = B3 抽出的显示宽度正本（`disp_width/trunc/pad` + 金标表），
    # 零域知识、被 日志 / 原始层 / _cli 三个共享层 import ⇒ 属共享层；此前未登记被误判成
    # 「共享层反向依赖普通模块」。与 `共享层边界.py::SHARED` 同步（两张表口径一致）。
    "宽度",
}

#: A2 白名单：数据层侧脚本消费 apps 侧实现的**正当**场景。
#: 每个条目必须写理由；新条目 = 一次设计决策，不是顺手加一行。
APPS_CONSUMERS: dict[str, str] = {
    "因子对拍": "跨实现对拍：因子面板装配逐列值 vs apps\\strategy\\sources.py（门禁「因子域」第 28 域）",
    "期货史实单日对拍": "跨实现对拍：Python 参考实现 vs Rust 引擎逐例对拍（期货域 D3 验收）",
    "期货平今平昨对拍": "跨实现对拍：平今/平昨手续费口径两实现逐例对拍",
    "期货换月对拍": "跨实现对拍：主力换月映射两实现逐例对拍",
    # 2026-12-01（门禁「架构边界」A2 首红）：这是**判据**而非对拍 —— L3 要判"声明与代码一致"，
    # 判的就是 `apps\\strategy\\layout.py::validate_spec` 那份实现（自抄一份校验逻辑 = 两套口径，
    # 正是本域要防的形态）；同 `落地前门禁→复权因子xdxr`（A3 登记）的先例。
    # ⚠️ 仍限定在质检脚本、只读调用，不改 apps 侧行为、不进日更执行路径。
    "策略库布局": "L3/L4 判据要判的就是 apps\\strategy\\layout.py 的 validate_spec/code_sha256 实现"
                  "（策略库布局.py:54；自抄校验 = 两套口径）",
    # 2026-12-02（门禁「架构边界」A2 红，承接 DEF-20261113-18 判据侧）：`远端实盘.local_strategy_sha8()`
    # 要判"仓内同名策略文件"的 sha8，**解析口径必须与 monitor / 部署同源** = `strategy.layout.find`
    # （写死路径的旧实现判的是 `crypto_magic_r1_b.py`，而在产是 `r5e` ⇒ 判了一支没在跑的策略）。
    # ⚠️ 只读调用、只在 `cmd_status`/`judge_drift` 判据路径、不改 apps 侧行为、不进日更链；
    # 同 `策略库布局` 的先例（判据对象本身就是那份实现，自抄一份 = 两套路径解析口径）。
    "远端实盘": "判据要判的就是 strategy.layout.find 的解析口径（远端实盘.py:109；"
                "自抄 = 两套路径解析，DEF-20261113-18 判据侧）",
}

#: A3 判定对象扩宽后**实测抓到的跨层依赖**（非共享层 → `落地\` 下的域脚本，逐条登记）。
#: 这些不是"违规"，而是**设计上的复用**（判据要与落地脚本对同一个实现，才对得上账）；
#: 但它们是**跨层**的（判据层依赖落地层），所以必须**逐条登记**、且只许减少：
#:   · 落地脚本改名/搬家 ⇒ 判据当场 import 失败（这正是我们要它可见的理由）。
#: ⚠️ 这里只登记"已知且可接受"的边；**新出现一条未登记的 ⇒ 判红**（ratchet）。
CROSS_LAYER_REGISTRY: dict[tuple[str, str], str] = {
    ("公告质检", "公告事件派生"): "A5/A6 要与派生结果对账 ⇒ 必须用同一派生实现（公告质检.py:208）",
    ("研报质检", "研报汇总"): "R5 派生 vs 重算 ⇒ 必须调同一份汇总实现（研报质检.py:53）",
    ("研报质检", "研报日更"): "R 组逐日账本要与日更同口径（研报质检.py:318）",
    ("落地前门禁", "复权因子xdxr"): "取 xdxr 记账路径常量 LEDGER_PATH 的正本（落地前门禁.py:432/765）",
    ("落地回归", "研报汇总"): "落地回归要跑同一份汇总逻辑做离线回归（落地回归.py:2198）",
    # 2026-10-20：`--from-raw` 按 cover 切窗 / `rows=` envelope 是**落地层的行为**，
    # 回归要判的就是那份实现本身（自己抄一份"期望行为"= 两套口径，正是本域要防的）。
    ("加密取数回归", "加密日更"): "R1/R3 直接跑落地的 `raw_replay_units`/`land_kline`/`main` 判行为"
                                  "（加密取数回归.py:46；同 公告质检→公告事件派生 的先例）",
    # 2026-11-01（DEF-20261031-01 的防线④）：`news` 域挂上 8f 步后，**载体判据的开关状态有两份读法**
    # （正本 `快讯日更.gate_state()` / 编排侧副本 `日更机械.news_gate_open()`）—— 自己抄一份
    # "期望行为"就是两套口径，正是本域要防的；自检 ⑳l 交叉核对两者必须一致。
    # ⚠️ 只在**自检/判据**路径里 import（不是日更执行路径），且带 sys.path 临时插入+回收。
    ("日更机械", "快讯日更"): "载体判据要交叉核对开关状态的两份读法（日更机械.py:4021；"
                              "同 加密取数回归→加密日更 的先例）",
    # 2026-11-19（DEF-20261118-02 余波）：`加密metrics补史.py` 补的是**同一批 Vision 归档字节**，
    # 取数/解析/落原始层必须与 `加密归档源.py` 同一套实现（自抄一份 = 两套原始层写口径，
    # 正是本域要防的）。只 import 取数与落盘助手，不复制 envelope。见 加密metrics补史.py:97。
    ("加密metrics补史", "加密归档源"): "补史与归档源必须共用同一套 Vision 取数/解析实现（加密metrics补史.py:97）",
    # 2026-11-19（DEF-20261110-06）：crypto lake 的写锁助手从 `加密重建.py` 抽成
    # `落地\_crypto_lock.py`（本域 A3 把同目录不同脚本算作互引边），重建只 re-export。
    # 抽出的理由：让 `加密归档源.py` 等其它写方也能取同一把锁（此前它完全无锁）。
    ("加密重建", "_crypto_lock"): "写锁助手抽出后由重建 re-export（加密重建.py:339/343/344/345；DEF-20261110-06）",
    # 2026-11-19（DEF-20261118-02 / m00990 补史）：三张新脚本都要**经同一个事实层写口**落盘
    # （`加密事实层.archive_fact_upsert`：合并 + 缩水守卫 + `_meta.rows` 重算）。
    # 自抄一份写盘 = 两套 `_meta` 口径 ⇒ C15/F5/RW-1 必然对不上 —— 正是本域要防的形态。
    ("加密mark补史", "加密归档源"): "补 mark 与归档源共用 Vision 取数/解析（加密mark补史.py:152；同 加密metrics补史 先例）",
    ("加密mark补史", "加密事实层"): "写入只走官方事实层写口 archive_fact_upsert（加密mark补史.py:153）",
    ("加密归档源", "加密事实层"): "funding 归档叠加层/mark 补写都调 archive_fact_upsert（加密归档源.py:1474/1611）",
    ("加密统计族派生", "加密事实层"): "派生三表经 archive_fact_upsert 合并写并重算 _meta.rows（加密统计族派生.py:386）",
    # 2026-12-01（门禁「架构边界」A3 首红）：`日更机械.py --self-test` ⑮ 组要验证
    # 「父确持同键锁 ⇒ 子步沿用」的重入语义，夹具直接调 `_crypto_lock` 的 acquire/release
    # 与 `_external_blockers` 注入（日更机械.py:5807，**只在自检路径**，带 sys.path 临时插入+回收）。
    # 登记的是"自检夹具也要用同一把锁的实现"，不触碰日更执行路径。
    ("日更机械", "_crypto_lock"): "自检 ⑮ 组要注入同一把 crypto 锁的重入语义（日更机械.py:5807；只在自检路径）",
    # 2026-12-01（门禁「架构边界」A3 首红）：`probe_archive_day` 探"源侧 metrics 是否已发布"，
    # 必须与归档源共用同一套 Vision 取数与 URL 构造（加密事实层.py:614，函数内 lazy import）。
    # 自抄一份 = 两套取数口径，探针结论与真实归档会不一致（同 加密metrics补史→加密归档源 的先例）。
    ("加密事实层", "加密归档源"): "探源侧发布状态须用同一套 Vision 取数/URL 构造（加密事实层.py:614）",
    # 2026-12-02（门禁「架构边界」A3 红，DEF-20261201-12 ②/④）：T+1 未发布窗口的 lag 必须与
    # 归档源是**同一个值**（`TAIL_LAG_DAYS = 2`）；验收 ④ 明写「不复制常量、不改默认值」⇒ import 正本。
    # 自抄一份 = 两套 lag 口径：归档源放宽/收紧后自愈仍按旧窗排链（复刻 11-30 只落 176 只那一类）。
    # ⚠️ 只在 `_run()` 与自检比对处 import（加密覆盖自愈.py:96/776），只读常量、不写数据、不进写链。
    ("加密覆盖自愈", "加密归档源"): "T+1 lag 单一真相 = 归档源 TAIL_LAG_DAYS（加密覆盖自愈.py:96/776；"
                                    "自抄 = 两套窗口口径，DEF-20261201-12 ②/④）",
}

#: A4 高扇入阈值 + 已登记的公共契约模块
FANIN_REDLINE = 40
#: 🔴 2026-10-23 新增 `路径`（实测 fanin 42）：它本就是**写死的"单一来源"**（`ROOT`/`RAW_ROOT`/
#: `FACT_ROOT` 三常量 + `tempdir()`/`harden_tempfile()`，AGENTS 硬约束 3b 明写"不许在任何消费点
#: 再写死盘符"）⇒ 它越是被广泛依赖，越说明机制在生效。10-22 的 TMP 钉扎批量把它从 ~27 个依赖方
#: 推到 42 ⇒ 越过 A4 阈值。**登记不是放宽**：判据强度不变（≥40 仍要求登记），只是把"它已是公共契约"
#: 这个事实记下来 —— 这也正是本判据 docstring 说的用途。
#: 🔴 2026-11-12 新增 `原始层`（实测 fanin 40，刚好越线）：它是**三层架构的原始层正本**
#: （`write/read/verify/missing/patch/stats`，AGENTS 硬约束 3b 规定"任何数据第一步只能落这里"）
#: ⇒ 越是被广泛依赖越说明机制在生效。越线由 B3 的三处新增导入造成（`财务免费源日更.py` 两处
#: `import 原始层 as RAW` + 归档源一处 `import 原始层 as _R`，都是"从原始层字节真重建事实层"的路径），
#: 94cfd62 时是 37 ⇒ 属本轮引入的**真实耦合上升**，按本判据的设计登记为公共契约。
#: **登记不是放宽**：阈值 40 不变，新出现的高扇入模块未登记照样红。
FROZEN_INFRA = {"日志", "lakedb", "_cli", "路径", "原始层"}


def _mods(root: Path, *, skip_dirs: tuple[str, ...] = ()) -> dict[str, Path]:
    """目录 → {模块名: 文件路径}（模块名取文件名去 .py；v2 是扁平命名空间）。"""
    out: dict[str, Path] = {}
    for dp, dn, fn in os.walk(root):
        # `fixtures` = 判据自检用的**故意坏掉**的样例（解析失败是它的设计），不是在役代码 ⇒ 必须排除。
        # 2026-10-18 探针首跑：没排除它 ⇒ 反射出 4 个"解析失败"，差点把我的判据自证搞成假红。
        dn[:] = [d for d in dn
                 if d not in ("__pycache__", ".git", "target", "node_modules", "fixtures", *skip_dirs)]
        for f in fn:
            # ⚠️ 模块名一律 `f[:-3]`（去**一个** `.py`）；形如 `x.py.py` 的夹具残渣跳过 ——
            #    扁平命名空间里"同名只留第一份"（setdefault）会让残渣冒充真模块名（2026-10-18 踩过）。
            if f.endswith(".py") and ".py" not in f[:-3]:
                out.setdefault(f[:-3], Path(dp) / f)
    return out


def _deps(path: Path) -> list[tuple[int, str]]:
    """返回 [(行号, 顶层依赖名)]；解析失败抛 SyntaxError（由调用方判红 —— 解析不了就不能说它干净）。"""
    src = path.read_text(encoding="utf-8-sig")
    tree = ast.parse(src)
    out: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                out.append((node.lineno, a.name.split(".")[0]))
        elif isinstance(node, ast.ImportFrom):
            if node.level:  # 相对导入：本仓 v2 是扁平命名空间，相对导入一律判红由 A1/A2 覆盖不到，单独报
                out.append((node.lineno, "<relative>"))
            elif node.module:
                out.append((node.lineno, node.module.split(".")[0]))
    return out


def scan(v2_root: Path = V2, apps_root: Path | None = None) -> dict:
    apps_root = apps_root or (ROOT / "apps")
    v2 = _mods(v2_root)
    apps = _mods(apps_root)
    app_tops = {p.split(".")[0] for p in apps} & set(APP_TOPS) or set(APP_TOPS)
    v2_tops = set(v2)

    parse_fail: list[dict] = []
    deps_of: dict[str, list[tuple[int, str]]] = {}
    for m, p in v2.items():
        try:
            deps_of[m] = _deps(p)
        except SyntaxError as e:
            parse_fail.append({"module": m, "file": str(p), "error": str(e)})
            deps_of[m] = []

    fanin: dict[str, int] = {}
    for m, ds in deps_of.items():
        for _, d in ds:
            if d in v2_tops and d != m:
                fanin[d] = fanin.get(d, 0) + 1

    a1: list[dict] = []
    a2: list[dict] = []
    for m, ds in deps_of.items():
        for ln, d in ds:
            if m in SHARED and d in v2_tops and d not in SHARED and d != m:
                a1.append({"module": m, "imports": d, "line": ln})
            if d in app_tops and m not in APPS_CONSUMERS:
                a2.append({"module": m, "imports": d, "line": ln, "why": "未登记的对 apps 依赖"})
    # 登记了理由但实际没有该 import ⇒ 白名单陈旧（也要报，防止"加了白名单就能进"）
    stale = []
    for m in APPS_CONSUMERS:
        hit = any(d in app_tops for _, d in deps_of.get(m, []))
        if not hit or m not in v2:
            stale.append(m)

    # A3 跨域：落地\ 下的域模块互引
    # 🔴 2026-10-18 首跑的两次假红都出在这一行，教训记两条：
    #   ① 判定集要按**事实归属**定（`_原始层助手` 被 4 个不同域 import ⇒ 它就是共享层），
    #      不能按**目录**定（它放在 `落地\` 下只是历史位置）；
    #   ② 光改判定集不够 —— 判定式本身必须显式排除 SHARED，否则"加进 SHARED"对这条判据**毫无作用**
    #      （第一次我以为改 SHARED 就够了，结果 A3 仍报 5 条；这次是真修 + 补自证）。
    landing = {m: p for m, p in v2.items() if p.parent.name == "落地"}
    a3: list[dict] = []
    for m, ds in deps_of.items():
        # 判定对象 = **任何非共享层模块**（不限于 `落地\`）：把"目录位置"当成"是不是域脚本"
        # 会漏掉放在 v2 根的消费方（2026-10-18 第六次踩坑实录）。要抓的关系是
        # 「非共享层 → 落地\ 下的域脚本」，与源方在哪个目录无关。
        if m in SHARED:
            continue
        for ln, d in ds:
            if d in landing and d != m and d not in SHARED:
                if (m, d) in CROSS_LAYER_REGISTRY:
                    continue          # 已知且可接受（理由见登记表）
                a3.append({"module": m, "imports": d, "line": ln})
    # 登记了却已经不存在这条边 ⇒ 提示收紧（不判红）；不这么做，登记表会慢慢变成"永久豁免"
    stale_edges = [f"{a}→{b}" for (a, b) in CROSS_LAYER_REGISTRY
                   if not any(d == b for _, d in deps_of.get(a, []))]
    if os.environ.get("PROBE_DEBUG_A3"):
        _probe_rows = []
        for m, ds in deps_of.items():
            if m in landing and m not in SHARED:
                for ln, d in ds:
                    if d in landing and d != m:
                        _probe_rows.append((m, d, ln, d in SHARED))
        print(f"[dbg] landing={sorted(landing)} SHARED={sorted(SHARED)} "
              f"域专用A在landing={'_域专用A' in landing} deps_of专用A={deps_of.get('_域专用A')} "
              f"候选={_probe_rows}", file=sys.stderr)

    a4 = [{"module": m, "fanin": n} for m, n in sorted(fanin.items(), key=lambda kv: -kv[1])
          if n >= FANIN_REDLINE and m not in FROZEN_INFRA]

    viol = {
        "A1_共享层反向依赖": a1,
        "A2_数据层依赖apps未登记": a2,
        "A2_白名单陈旧无对应import": stale,
        "A3_跨域互引": a3,
        "A3_登记边已消失（提示收紧，不判红）": stale_edges,
        "A4_高扇入未登记": a4,
    }
    # 硬失败**只数真违规**：`stale_edges`/`stale` 是"提示项"（登记/白名单该收紧），不是缺陷。
    # 把它们算进 hard_fail 会让一条提示把整份报告打成 FAIL（首版自证就因此假红）。
    hard = sum(len(v) for k, v in viol.items() if "提示收紧" not in k)
    return {
        "modules": len(v2),
        "edges": sum(1 for ds in deps_of.values() for _, d in ds if d in v2_tops),
        "violations": viol,
        "hard_fail": hard,
        "parse_fail": parse_fail,
        "top_fanin": sorted(fanin.items(), key=lambda kv: -kv[1])[:15],
    }


# ---------------------------------------------------------------- 判据自证（负例必红）
def _run_self_cases() -> int:
    """用例体（登记表已由 `_self_test` 腾空，用例按需自行登记）。"""
    checks: list[tuple[str, bool, str]] = []
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        v2dir = tmp / "v2"
        appsdir = tmp / "apps"
        (v2dir / "落地").mkdir(parents=True)
        (appsdir / "strategy").mkdir(parents=True)
        (appsdir / "strategy" / "__init__.py").write_text("", encoding="utf-8")

        def write(name: str, body: str, sub: str = "") -> None:
            """写夹具文件；**同名文件只允许存在一份**。

            ⚠️ `name` 传**模块名**（不带 `.py`）；带了也无害（下面统一去尾，防出 `x.py.py`）。

            🔴 2026-10-18 第四/第五个自证坑（"自证自己骗自己"的又两种形态，都真踩过）：
            ① 本夹具是**扁平命名空间**（`_mods` 用 `setdefault`：同名只留**先被走到的**那一份），
               而 `os.walk` 先走根、再走 `落地\\` —— 于是"根下写过一次、又想在 `落地\\` 下写一份"时，
               留下的反而是**根下那份**，`p.parent.name == "落地"` 判假 ⇒ 用例 3c 永远不会红；
            ② `name` 里带 `.py` 时被拼成 `x.py.py`，于是键名变成 `x.py` —— 判据里凡是按
               **模块名**比对的（白名单、landing、SHARED）全部对不上，且**看起来"判据坏了"**，
               实际是夹具坏了。修法：写前统一 `removesuffix('.py')`，并把两个位置的同名文件都清掉。
            """
            name = name[:-3] if name.endswith(".py") else name
            for old in (v2dir / f"{name}.py", v2dir / "落地" / f"{name}.py"):
                old.unlink(missing_ok=True)
            p = v2dir / sub / f"{name}.py" if sub else v2dir / f"{name}.py"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body, encoding="utf-8")

        # 干净基线
        # ⚠️ 夹具必须"自洽"：APPS_CONSUMERS 里登记的每个模块都得在夹具里**真的存在且真的 import 了 app**
        #    —— 否则扫描会判「白名单陈旧」，基线就不再是干净基线（2026-10-18 首跑就踩了这条：
        #    hard_fail=4 全是这里来的，**是夹具的错，不是检测器的错**）。
        write("日志.py", "import os\n")
        write("lakedb.py", "import os\n")
        write("域A.py", "import 日志\n")
        write("域B.py", "import 日志\n", sub="落地")
        for _m in APPS_CONSUMERS:
            write(_m[:-3] if _m.endswith(".py") else _m, "import 日志\nfrom strategy import loader\n")
        # 夹具里所有 `落地→落地` 边都登记进（空的）登记表 —— 否则它们会被判「登记边已消失」（提示项）
        for _m, _p in _mods(v2dir).items():
            if _p.parent.name != "落地":
                continue
            for _ln, _d in _deps(_p):
                _dp = v2dir / "落地" / f"{_d}.py"
                if _dp.exists() and _d != _m:
                    CROSS_LAYER_REGISTRY[(_m, _d)] = "自证夹具"
        base = scan(v2dir, appsdir)
        checks.append(("干净基线必绿", base["hard_fail"] == 0 and not base["parse_fail"],
                       f"hard_fail={base['hard_fail']} parse_fail={len(base['parse_fail'])} "
                       f"viol={json.dumps(base['violations'], ensure_ascii=False)}"))

        # 负例0：登记了白名单却没有对应 import ⇒ 必须报「白名单陈旧」
        # （注意：夹具是扁平命名空间，这里也必须走 `write()` —— 它保证同名文件只有一份）
        _m0 = sorted(APPS_CONSUMERS)[0]
        write(_m0, "import 日志\n")
        _r0 = scan(v2dir, appsdir)
        checks.append(("白名单陈旧（登记了却没人这么用）⇒ 必红",
                       len(_r0["violations"]["A2_白名单陈旧无对应import"]) >= 1 and _r0["hard_fail"] >= 1,
                       json.dumps(_r0["violations"]["A2_白名单陈旧无对应import"], ensure_ascii=False)))
        write(_m0, "import 日志\nfrom strategy import loader\n")

        # 负例1：共享层反向依赖域逻辑 ⇒ A1 红
        write("lakedb.py", "import os\nimport 域A\n")
        r = scan(v2dir, appsdir)
        checks.append(("共享层反向依赖 ⇒ A1 红", len(r["violations"]["A1_共享层反向依赖"]) == 1,
                       json.dumps(r["violations"]["A1_共享层反向依赖"], ensure_ascii=False)))
        write("lakedb.py", "import os\n")

        # 负例2：未登记地 import apps ⇒ A2 红
        write("域A.py", "import 日志\nfrom strategy import loader\n")
        r = scan(v2dir, appsdir)
        checks.append(("未登记依赖 apps ⇒ A2 红", len(r["violations"]["A2_数据层依赖apps未登记"]) == 1,
                       json.dumps(r["violations"]["A2_数据层依赖apps未登记"], ensure_ascii=False)))
        write("域A.py", "import 日志\n")

        # 负例3：跨域互引 ⇒ A3 红
        write("域C.py", "import 域B\n", sub="落地")
        r = scan(v2dir, appsdir)
        checks.append(("跨域互引 ⇒ A3 红", len(r["violations"]["A3_跨域互引"]) == 1,
                       json.dumps(r["violations"]["A3_跨域互引"], ensure_ascii=False)))
        write("域C.py", "import 日志\n", sub="落地")     # 退回"自成一体"，不再是跨域边

        # 负例3b：最小盘面上，「共享层位于 落地\ 下」不得被判成跨域（用**未登记**的名字，避免撞登记表）
        _sub = tmp / "mini"
        (_sub / "v2" / "落地").mkdir(parents=True)
        (_sub / "apps" / "strategy").mkdir(parents=True)
        (_sub / "v2" / "落地" / "_迷你共享.py").write_text("import os\n", encoding="utf-8")
        (_sub / "v2" / "_迷你消费.py").write_text("import _迷你共享\n", encoding="utf-8")
        _was_shared = "_迷你共享" in SHARED
        SHARED.add("_迷你共享")                     # 登记成共享层 ⇒ A3 不得报
        r = scan(_sub / "v2", _sub / "apps")
        checks.append(("共享层位于 落地\\ 下 ⇒ A3 不得报（最小盘面）",
                       len(r["violations"]["A3_跨域互引"]) == 0,
                       json.dumps(r["violations"]["A3_跨域互引"], ensure_ascii=False)))
        # 负例3c：同一盘面**只改 SHARED**（模拟"其实不是共享层"）⇒ 必须报
        SHARED.discard("_迷你共享")
        r = scan(_sub / "v2", _sub / "apps")
        checks.append(("未登记为共享层 ⇒ A3 必报（同盘面，只改 SHARED）",
                       len(r["violations"]["A3_跨域互引"]) == 1,
                       json.dumps(r["violations"]["A3_跨域互引"], ensure_ascii=False)))
        # 负例3d：登记表命中 ⇒ 不报（ratchet 生效）
        CROSS_LAYER_REGISTRY[("_迷你消费", "_迷你共享")] = "自证用"
        SHARED.add("_迷你共享")
        r = scan(_sub / "v2", _sub / "apps")
        checks.append(("已登记跨层边 ⇒ A3 不报（ratchet 生效）",
                       len(r["violations"]["A3_跨域互引"]) == 0,
                       json.dumps(r["violations"]["A3_跨域互引"], ensure_ascii=False)))
        # 负例3e：登记表里放一条"盘面上根本不存在"的边 ⇒ 必须出现在『登记边已消失』提示里。
        #   先**腾空**登记表再只放这条：否则别的登记边会一起进列表，断言就退化成"数了几条"
        #   而不是"这套机制到底生不生效"（自证最忌讳这个）。
        _saved_reg = dict(CROSS_LAYER_REGISTRY)
        CROSS_LAYER_REGISTRY.clear()
        CROSS_LAYER_REGISTRY[("_不存在的消费方", "_不存在的目标")] = "自证用（必然已消失）"
        r = scan(_sub / "v2", _sub / "apps")
        _stale = r["violations"]["A3_登记边已消失（提示收紧，不判红）"]
        checks.append(("登记了却没这条边 ⇒ 报『登记边已消失』（提示项，不计硬失败）",
                       _stale == ["_不存在的消费方→_不存在的目标"],
                       json.dumps(_stale, ensure_ascii=False) + f" | hard_fail={r['hard_fail']}"))
        CROSS_LAYER_REGISTRY.clear()
        CROSS_LAYER_REGISTRY.update(_saved_reg)
        CROSS_LAYER_REGISTRY.pop(("_迷你消费", "_迷你共享"), None)
        if not _was_shared:
            SHARED.discard("_迷你共享")

        # 负例4：解析失败必须报出来（不许静默当干净）
        write("坏文件.py", "def (\n")
        r = scan(v2dir, appsdir)
        checks.append(("语法坏文件 ⇒ parse_fail 非空", len(r["parse_fail"]) == 1,
                       json.dumps(r["parse_fail"], ensure_ascii=False)))
        (v2dir / "坏文件.py").unlink(missing_ok=True)

    ok = 0
    for name, passed, detail in checks:
        print(("  ✓ " if passed else "  ✗ ") + name + ("" if passed else f"  <-- {detail}"))
        ok += bool(passed)
    print(f"自检：{ok}/{len(checks)} 通过")
    return 0 if ok == len(checks) else 1


def _self_test() -> int:
    """把违规**注入到临时副本**，验证四条判据真的会红。

    🔴 夹具与**真仓登记表**必须解耦：主夹具里那几条 `落地→落地` 边会被 `CROSS_LAYER_REGISTRY`
    判成"登记了却已消失"（登记表描述的是**真仓**的边，不是夹具的边）⇒ 首版自证因此假红 5 条。
    做法：自证开始时把登记表腾空（由用例自己按需登记），结束时还原。
    """
    _reg_backup = dict(CROSS_LAYER_REGISTRY)
    CROSS_LAYER_REGISTRY.clear()
    try:
        return _run_self_cases()
    finally:
        CROSS_LAYER_REGISTRY.clear()
        CROSS_LAYER_REGISTRY.update(_reg_backup)


def main() -> int:
    ap = argparse.ArgumentParser(description="架构边界（依赖方向判据）")
    ap.add_argument("--json", action="store_true", help="机器输出 envelope")
    ap.add_argument("--check", action="store_true", help="有违规 rc=1")
    ap.add_argument("--self-test", action="store_true", help="判据自证（负例必红）")
    a = ap.parse_args()
    if a.self_test:
        return _self_test()

    r = scan()
    if a.json:
        print(json.dumps({"schema": 1, "ok": r["hard_fail"] == 0 and not r["parse_fail"],
                          "command": "架构边界", "data": r}, ensure_ascii=False))
        return 0 if (r["hard_fail"] == 0 and not r["parse_fail"]) else 1

    print(f"扫描：{r['modules']} 个 v2 模块 / {r['edges']} 条内部依赖边")
    print(f"高扇入 top：{', '.join(f'{m}({n})' for m, n in r['top_fanin'][:8])}")
    print()
    for k, v in r["violations"].items():
        mark = "✗" if v else "✓"
        print(f"{mark} {k}: {len(v)}")
        for item in v[:10]:
            print(f"    {item}")
    if r["parse_fail"]:
        print(f"✗ 解析失败 {len(r['parse_fail'])} 个（解析不了 ≠ 干净）：")
        for p in r["parse_fail"]:
            print(f"    {p['module']}: {p['error']}")
    print()
    print(f"结论：{'PASS' if (r['hard_fail'] == 0 and not r['parse_fail']) else 'FAIL'}"
          f"（硬违规 {r['hard_fail']} 条）")
    return 1 if (a.check and (r["hard_fail"] or r["parse_fail"])) else 0


if __name__ == "__main__":
    raise SystemExit(main())
