# -*- coding: utf-8 -*-
r"""全项目统一门禁（2026-10-01 全项目 review #28 新增）

**问题**：项目原有门禁只覆盖数据层（`质检\run_all.py` 的 T1~T10），而策略层 / 池层 /
技能体系 / 挂载层各有自己的体检脚本，**没有统一入口、也没有调用方** —— 跑不跑全靠记性，
"体检 0 硬失败"这种判据容易被漏掉（本轮 review 就发现测试入口长期只跑 1/5 个文件）。

**本脚本**：把各域的门禁串成**一条命令**，逐域给结论与退出码，任一硬失败即整体 rc=1。
判据全部复用既有脚本（不重造口径），只是补齐"统一入口 + 退出码"。

用法：
    python scripts\v2\质检\门禁.py              # 全部（数据层 T1~T10 约 3~5 分钟）
    python scripts\v2\质检\门禁.py --fast       # 跳过数据层全量质检（仅结构/契约/测试类，约 1 分钟）
    python scripts\v2\质检\门禁.py --json
退出码：0 全过 / 1 有域失败 / 2 bad_args
"""
import argparse
import json
import os

# 子进程编码自洽（2026-10-12）：门禁各域与其子进程统一按 UTF-8 输出/解码，
# 免得「中文判读串」在 cp936 环境下互相误解（实测落地回归在缺该变量时误报 3 例）。
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# 🔴 **stdout/stderr 强制 UTF-8**（2026-10-02 交付评估）：
# 本脚本打印 `✓`/`✗`，而 Windows 管道/重定向下 Python 的默认 stdout 编码是 **GBK**
# ⇒ `UnicodeEncodeError: 'gbk' codec can't encode character '\u2713'`、rc=1、
# **`--json` 的 envelope 一个字都打不出来**（实测落盘 0 字节 + traceback）。
# 后果是 Agent/CI 用管道采集门禁结果时**拿到崩溃而不是结果** —— 假红比漏报更伤
# （会训练人忽略告警）。子进程的编码由下方 subprocess 的 env 一并钉住。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001 —— 老 Python / 非文本流：忽略即可
        pass

PY = r"E:\A-data\.venv\Scripts\python.exe"
ROOT = Path(r"E:\A-data")

# 🔴 备忘录（2026-10-16 收尾，门禁 R4）：**域名里不写套件数**。
# 这里曾写死「策略层测试（17 套件）」而 run_all.py::SUITES 早已 19 ⇒ 门禁输出与事实不符
# （与 AGENTS.md 那句「12 套件」同一类漂移）。套件数以 apps\strategy\tests\run_all.py 的
# SUITES 为准（run_all.py 自己的汇总行会报套件名与例数）。
# ⚠️ 为什么不改成「读 SUITES 长度再拼标签」：**门禁可信度.py 静态解析本表**
#   （`name = _last_str(el.elts[0]) or "?"`，只认字符串字面量）⇒ 换成变量/表达式它解析出 ?，
#   元判据 G1 立刻判红（2026-10-16 实测）。域名保持**字面量**是跨脚本契约，不是风格问题。

# (域名, 命令 argv 额外部分, cwd, 说明, 是否属"快档")
GATES = [
    # 2026-10-14 新增：**第 37 域「内存红线」**（老板定的顶层约束：任何操作不得让系统内存 >85%）。
    # 为什么进门前判：内存超限时**后续任何域的结果都不可信**（DuckDB 会退化成溢写/被 OOM 杀，
    # 判据可能假绿或假红）—— 所以它必须是**第一个**跑的域，红了就该停在这里查内存，别读后面的结论。
    # ⚠️ 它不是"资源统计"：rc=1 即表示"现在不该跑重活"（fail-fast），处置见脚本自带的三个出路。
    ("内存红线（占用 ≤85%）", [str(ROOT / "scripts" / "v2" / "内存守卫.py"), "--check"],
     str(ROOT / "scripts" / "v2"), "任何操作不得让系统内存 >85%（老板 2026-10-14 定，全系统适用）", True),
    ("数据层质检 T1~T10", [str(ROOT / "scripts" / "v2" / "质检" / "run_all.py"), "--no-archive"],
     str(ROOT / "scripts" / "v2" / "质检"), "结构/对账/质量/因子/业务/指标/指数/缺口/口径/统计", False),
    ("池库体检", [str(ROOT / "scripts" / "v2" / "质检" / "池库体检.py")],
     str(ROOT / "scripts" / "v2" / "质检"), "pit 真伪/区间守恒/顶段断崖断言", True),
    ("加密域质检", [str(ROOT / "scripts" / "v2" / "质检" / "加密质检.py")],
     str(ROOT / "scripts" / "v2" / "质检"),
     "表齐备/唯一键/分钟连续性/资金费结构/内部一致/水位（**离线**；对拍用 --online）", True),
    # 2026-10-05 新增：公告域（第 7 个在役 lake）—— 唯一性/逐日账本/markdown 落地/
    # 派生一致性（ann_master 与 fin 三表）四条是"事实源唯一化"的结构判据，
    # 没有它，公告域会重演"状态文件说成功、库内少一截"的老问题。
    ("公告域质检", [str(ROOT / "scripts" / "v2" / "质检" / "公告质检.py")],
     str(ROOT / "scripts" / "v2" / "质检"),
     "表齐备/ann_id 唯一/逐日账本/markdown 落地/派生一致（**离线**，秒级）", True),
    # 2026-10-12 新增：研报域（第 8 个在役 lake）—— 权威性与"零漏篇"分开判：
    # R2 账本核"源声明 vs 实存"、R3 全量核 markdown 落地（含日索引链接数 == 磁盘文件数，
    # 公告域曾整片刷空）、R5 把派生表重算逐值比对（抓"落地成功但派生是旧的"）、
    # R7 三处注册表路径级同构（漏 backup.rs 会让数据层锚点看不见研报库）。
    ("研报域质检", [str(ROOT / "scripts" / "v2" / "质检" / "研报质检.py")],
     str(ROOT / "scripts" / "v2" / "质检"),
     "表齐备/rep_id 唯一/逐日账本/markdown 全量落地/派生重算一致/注册表同构（**离线**，秒级）", True),
    # 2026-10-13 新增（第 33 域）：**期货域质检** —— 第 9 个在役 lake 独立成域。
    # 本域最容易错、后果最贵的一条是**夜盘归属**（夜盘 bar 属**下一交易日**）：错一天就是
    # 前视一天，而行数/主键这类结构性判据**全绿**（加密域 equity 用错价那条的同类）。
    # 另有：不可能值过滤的回归守卫（源头：新浪主力连续早年日线 OHLC 自洽违反）、
    # 结算价不可用置 NULL、账本与库内行数**逐日**一致。
    ("期货域质检", [str(ROOT / "scripts" / "v2" / "质检" / "期货质检.py")],
     str(ROOT / "scripts" / "v2" / "质检"),
     "表齐备/唯一键/**夜盘归属**/量级与OHLC/账本逐日一致/主力自洽/参数口径/原始层"
     "（**离线**秒级，`--self-test` **13 例**负例自证能红 —— 2026-10-14 由 10 例增至 13："
     "加 `prev_symbol 写成自己 ⇒ F6 红`（FUT-20261014-01 回归）与"
     "周五夜盘周六尾巴的**一正一反**两例（FUT-JUDGE-02））", True),
    # 2026-10-12 新增（第 30 域）：**日志域质检** —— 日志系统最典型的失效是"静默退化成没有"：
    # 脚本照跑、终端照滚，而 logs\ 里什么都没留下（接入被回退 / 目录不可写 / 字段被改残 /
    # 令牌明文进盘 / 无人剪枝撑爆），**T1~T10 与健康检查全都看不见**。判据 L1~L8，每条都有
    # 必然失败的负例（`--self-test` **49 项**自证能红）。
    # ⚠️ 2026-10-17 加 **L8 仪器量程**（缺陷单 DEF-20261017-01）：`日志.py` 读窗口有上限（防内存），
    #    上限一旦低于当日 run 文件数，**stats/grep 的读数就被截断且方向永远少报**
    #    （10-15 真值 6838 run/929 失败，工具只报 4000/405）⇒ 这条判据把"仪器出量程"变成能红的断言。
    # ⚠️ 同日 **DEF-20261017-02** 收严两条（都是"仪器死了/看错窗口，门禁还绿"）：
    #    ① **判据窗口 = 工具默认窗口**（`日志.py::DEFAULT_DAYS`=7 天），**不是**本域命令的 `--days 3` ——
    #       3 天不超不能说"默认读数不会截断"（实测同一时刻：3 日余量 1,936 vs 7 日余量 5,190）；
    #       窗口累计超上限也从 WARN **收严为 FAIL**（默认读数被截断就是本单要防的事）。
    #    ② **仪器拒跑 ⇒ FAIL**：cap 越界（含 `ADATA_LOG_MAX_FILES` 通道）时 `日志.py` 全命令拒跑，
    #       此时判"绿"是假绿 ⇒ L8 明示「仪器当前拒跑」判红。
    # ⚠️ 但那 30 例**原先从不被执行** —— 本域这条命令只带 `--days 3`（不带 `--self-test`），
    #    所以 2026-10-14 该自检真崩过一次而门禁全绿。自检现**单列在第 39 域**（见 GATES 末尾）。
    ("日志域质检", [str(ROOT / "scripts" / "v2" / "质检" / "日志质检.py"), "--days", "3"],
     str(ROOT / "scripts" / "v2" / "质检"),
     "布局/字段 · 完整性(seq/坏行) · 接入覆盖 · 脱敏 · 保留剪枝 · Rust-Python 跨语言同构 · 未收尾 · "
     "**仪器量程 L8**（**判据窗口 = 工具默认 7 天**，与本域命令的 `--days 3` 解耦 —— L1/L2/L4/L7 的覆盖窗口"
     "仍是 3 天，故**本域不因 L8 加时**：默认窗口累计或最大单日 > 上限 ⇒ 判红；cap 非法 ⇒ 「仪器当前拒跑」判红；"
     "默认窗口余量 <20% ⇒ 提前告警 WARN）", True),
    ("技能体检", [str(ROOT / "scripts" / "v2" / "质检" / "技能体检.py")],
     str(ROOT / "scripts" / "v2" / "质检"), "frontmatter/引用/行数/镜像/手工副本一致", True),
    # 2026-10-12 新增（第 31 域）：**预设域** —— 双模式预设（dev 开发模式 / prod 生产模式）。
    # 为什么需要：预设是"声明即真相"的资产，改错了**不会报错** —— Loader 照样 active、
    # 用户照样能选中它，只是静默地少一个工具/多一个能力（典型：生产模式被顺手打开
    # `tool-plugin-manager` ⇒ 生产能改自己的预设）。判据把「两个预设的行集与值只允许差在
    # 声明过的差异上」变成能红的断言；`--self-test` **13 例负例**自证能红（含上述越权负例 +
    # 2026-10-16 加的「协作段单边漂移」两条 —— 散文段的漂移不会让工具矩阵变化）。
    ("预设域", [str(ROOT / "scripts" / "v2" / "质检" / "预设体检.py")],
     str(ROOT / "scripts" / "v2" / "质检"),
     "双模式预设：结构/差异集/值级比对/语义(persona 与能力闸门)/引用残留/协作段成对（**离线**秒级，含 13 例负例自证）", True),
    # 2026-10-16 新增（第 42 域）：**缺陷单域** —— `工作区\缺陷单\<YYYYMMDD>-NN\` 缺陷单库。
    # 为什么需要：缺陷单是**输入台账**，缺判据就会静默腐烂 —— 目录名不合规被列单工具静默跳过、
    # 六段没写完、**验收判据被悄悄改写**（= 把"清理"做成"放宽"）、**证据被覆盖**（实测记录失真）。
    # D6 是其中最要紧的一条：`acceptance:` 行有 sha256 指纹，改动必须由人 `--accept` 签字。
    ("缺陷单域", [str(ROOT / "scripts" / "v2" / "质检" / "缺陷单体检.py")],
     str(ROOT / "scripts" / "v2" / "质检"),
     "缺陷单库：目录/命名/必填frontmatter/六段无占位/关单留痕/证据不可改/验收判据指纹（**离线**秒级，含 10 例自检）", True),
    ("数据层健康检查", [str(ROOT / "scripts" / "v2" / "质检" / "健康检查.py")],
     str(ROOT / "scripts" / "v2" / "质检"), "磁盘内存/新鲜度/坏文件/挂载层注册表一致", True),
    # 2026-10-09 新增（第 20 域）：**lake 视图路径** —— 迁 E 盘时 catalog 是整目录带过来的，
    # 而**视图 SQL 里的绝对路径不会被迁移改写**：biz 的 raw_adj_factor/raw_1min/财务九表 +
    # idx 的 raw_index_day 共 12 个视图长期仍指 F:/A-data（迁库前冻结副本，止于 09-30）。
    # 后果完全静默：bars="lake" 装配是 JOIN biz.raw_adj_factor（apps\strategy\sources.py:558）
    # ⇒ 因子缺的日子**整日消失** —— 实测 2026-10-08（day_adj 5,205 行）在框架装配里
    # max(d8)=20260930，而 T1~T10 / 健康检查 / 契约兼容性**没有一个域会红**。
    # 判据含自检（能红）：仓外路径 / 不存在的路径 / data_path 与 data_file 绝对路径。
    ("lake 视图路径", [str(ROOT / "scripts" / "v2" / "质检" / "lake视图路径.py")],
     str(ROOT / "scripts" / "v2" / "质检"),
     "在役 lake 视图/数据文件路径只许引用本仓（迁库残留 F: 冻结副本即红，含判据自检）", True),
    # 2026-10-03 全项目 review 新增两个域：
    #  · 财务质检：MINE-02 指出它**不在门禁**（跑了没人管），而 C-3 的「PIT 事件级守恒」
    #    判据就落在它里面 —— 不进门禁等于新判据也没人跑；
    #  · 落地脚本回归：`scripts\v2\落地\` 的拉取/落地脚本此前**零自动化用例**
    #    （T1~T10 查的是"库里的数据对不对"，看不到"库里少了一部分而状态文件说成功"）。
    ("财务质检（PIT 事件表）", [str(ROOT / "scripts" / "v2" / "质检" / "财务质检.py")],
     str(ROOT / "scripts" / "v2" / "质检"),
     "财务库水位/指标互验/**PIT 事件级守恒（ly==ttm）**/物化与记账一致", True),
    # 2026-10-11 新增（第 22 域）：**ETF 域质检** —— 事实层 + 公司行为事件表。
    # 事件表由 ETF 日更收尾自动重建，但**重建失败/日更没跑时是静默过期**：
    # 回测继续拿旧表算除权，没有任何告警（同 lake 视图路径那类"少一天"）。判据含自检。
    ("ETF 域质检", [str(ROOT / "scripts" / "v2" / "质检" / "ETF质检.py")],
     str(ROOT / "scripts" / "v2" / "质检"),
     "事实层水位/公司行为事件表存在与**新鲜度**（侧车水位 vs 事实层）/列契约/唯一键/值域/抽样一致性", True),
    ("落地脚本回归", [str(ROOT / "scripts" / "v2" / "质检" / "落地回归.py")],
     str(ROOT / "scripts" / "v2" / "质检"),
     "落地脚本离线回归（离线 mock，秒级）：共写表互删/写后读回核对等", True),
    # 2026-10-09 新增（第 19 域）：**未定义名静态检查** —— 起因是 ③ `复权因子xdxr.py` 在
    # ASHARE-PIPE-02 改口径时留下旧变量名 `new_days`，`NameError` 潜伏 4 天，首次执行即崩链
    # （③ 崩 → ④ build-biz 丢行 100% 被拒 → T5 红）。这类错 `compile()` 查不出（语法合法），
    # T1~T10 也看不到（跑不到那一行），只有真跑到才炸 ⇒ 必须静态拦。
    ("未定义名检查", [str(ROOT / "scripts" / "v2" / "质检" / "未定义名检查.py"),
                  "--path", r"scripts\v2", "--path", r"apps\strategy"],
     str(ROOT), "symtable + 模块级绑定集对照（跳过 import */exec；宿主注入 np/pd 按契约放行）", True),
    # 2026-10-10 新增（第 21 域）：**因子组合层** —— 组合层能力全是可静默回退的（旗标消失/列丢失/
    # 尾部剔除不生效/中性化没真正交），其它域一个都不会红；本域含正反例（K1~K5）。
    ("因子组合层", [str(ROOT / "scripts" / "v2" / "质检" / "因子组合层.py")],
     str(ROOT / "scripts" / "v2" / "质检"),
     "组合层旗标/10 列齐备/尾部剔除生效/中性化自证/越界 fail-closed（正反例，~30s）", True),
    ("策略层测试", [str(ROOT / "apps" / "strategy" / "tests" / "run_all.py")],
     str(ROOT / "apps" / "strategy" / "tests"),
     "core/manage/universe/loop/reports/crypto/crypto_xcheck/crypto_manage/ashare_xcheck/backtest", True),
    ("Rust 四环 test", [str(ROOT / "scripts" / "md_tools" / "build.py"), "test", "--release"],
     str(ROOT), "md_tools/sim_train_rs/sim_core/strategy_rs 全量单测", True),
    ("Rust lint 门 clippy", [str(ROOT / "scripts" / "md_tools" / "build.py"), "clippy", "--release"],
     str(ROOT), "-D warnings（2026-10-01 起告警即错误）", True),
    ("Rust 格式门 fmt", [str(ROOT / "scripts" / "md_tools" / "build.py"), "fmt", "--", "--check"],
     str(ROOT), "rustfmt --check", True),
    # 2026-10-02 全项目审查 TE-01 新增：门禁原先**没有交付环 build**，而 `cargo test`
    # 不重建 bin 产物（apps/strategy_rs 无 tests/）⇒ 改完 .rs 跑门禁全绿，
    # 端到端测试与对拍却驱动**磁盘上的旧 exe**（实测在盘制品不含那笔资金费修复）。
    # 这条判据把"源码 vs 制品"的不一致显式化 —— 比无条件 build 更有信息量：
    # 它告诉你**哪个源文件比产物新**，而不是默默重建。
    ("制品新鲜度", [str(ROOT / "scripts" / "v2" / "质检" / "制品新鲜度.py")],
     str(ROOT / "scripts" / "v2" / "质检"),
     "release 二进制必须 >= 它依赖的最新 .rs（否则 e2e/对拍跑的是旧制品）", True),
    # 2026-10-04 新增（Q3/Q11 契约冻结落地）：把「冻结三样」做成机器判据 ——
    # 迁移复盘的教训是：16 天 242 次提交里 49.6% 动了数据库层，而「接口稳定」一直靠人的记性。
    # 判据只许加不许改（冻结项必须存在且语义不变；允许新增）；改语义须三处同改版本号。
        # 2026-10-04 新增（Q5/Q10 落地）：内容指纹 —— 免费源**会静默改历史**（复权因子重算 /
    # 财务修正 / K 线重算），而清洗系统只能洗干净「源这次给的数」。本域比对已存指纹，
    # 历史被改写即红灯。用 --no-write：门禁是只读方，落盘由日更步骤负责（写方互斥）。
    ("内容指纹", [str(ROOT / "scripts" / "v2" / "质检" / "内容指纹.py"), "--days", "5", "--no-write"],
     str(ROOT / "scripts" / "v2" / "质检"),
     "已入库 (频,日) 的内容指纹比对：源静默改历史 / 派生重算改值 即报警（只读）", True),
("契约兼容性", [str(ROOT / "scripts" / "v2" / "质检" / "契约兼容性.py")],
     str(ROOT / "scripts" / "v2" / "质检"),
     "冻结三样：CLI envelope/退出码 · 挂载层 CONTRACT_VERSION+LAKES · 语义契约列与标记", True),
    # 2026-10-06 新增（知识库 V0.1，设计正本 §7(d) / §8-V2 提前落地）：知识库域 ——
    # vault = E:\投资知识库（与 A 股数据域无关，故自成一域）。它是 §9「Agent 自判自卷」
    # 风险的对策：判据由 vault 之外的脚本判，且**能红**（造一张缺 source.ref 的卡片即 rc=1）。
    # 覆盖：vault 可读 / **卡片三分（纳入·显式排除·解析失败=0）** / 无来源卡片=0 / decide 签字统计 /
    # id 唯一 / **两侧同量纲逐项对账**（kb stats 的 n_cards·n_cards_total·n_excluded·n_parse_failed）。
    ("知识库域", [str(ROOT / "scripts" / "v2" / "质检" / "知识库质检.py")],
     str(ROOT / "scripts" / "v2" / "质检"),
     "vault 可读/卡片三分（解析失败=0）/无来源卡片=0/decide 签字统计/id 唯一/kb stats 四项同量纲对账", True),
    # 2026-10-06 新增（B5b）：**知识库检索域** —— 把「检索到底切不切题」变成机械判据。
    # 为何单独成域而不并进知识库域：知识库域考的是**卡片合法性**，本域考的是**检索质量**；
    # 两者失败原因不同（卡片完全合法也可能搜不到），混在一起会让红项无法定位要修哪边。
    # 判据（30 题金题集，16 题同义改写）：kb find recall@1>=0.80 / kb search recall@3>=0.90
    # / 延迟 p95<1s；三口径（自然语言整句·检索词·组合）**并报**，不许只报最好的那个。
    ("知识库检索域", [str(ROOT / "scripts" / "v2" / "质检" / "知识库检索验收.py")],
     str(ROOT / "scripts" / "v2" / "质检"),
     "30 题金题集：kb find recall@1>=0.80 / kb search recall@3>=0.90 / 延迟 p95<1s（三口径并报）", True),
    # 2026-10-08 新增（因子子系统 S7）：**第 18 域 —— 因子域**。
    # 为何单独成域：因子子系统的失败模式是"**能跑、能出数、报告也好看，但数值是错的**"
    # （口径分叉 / 单位差 10 倍 / 退化窗口判错），而上述 17 域没一个能看见它 ——
    # Rust 四环只跑单测与金标（合成面板），看不到真数据上的装配与 IC 口径。
    # 三条判据都要"两侧独立实现 + 可逐值比"：① 静态门正向 23/23 rc=0 **且负向夹具 10/10 rc=1**
    # （负向不红=静态门是摆设）② 面板装配 vs 策略层 sources.py（键集双向 0 差 + 逐列值相等）
    # ③ IC 口径 vs pandas（远期收益/可交易性/universe 遮罩全在链上）。--fast 实测 9s。
    ("因子域", [str(ROOT / "scripts" / "v2" / "质检" / "因子对拍.py"), "--fast"],
     str(ROOT / "scripts" / "v2" / "质检"),
     "alpha 静态门正/负向 rc 语义 · 面板装配 vs sources.py（键集+逐列值）· IC 口径 vs pandas", True),
    # 2026-10-08 批5（R-15）：**第 19 域 —— 因子域交付档**。
    # 为何单开一域：上一域只跑 `--fast`（小窗口秒级），于是 `--full`（全区间 1140 天 IC 对拍）
    # **事实上从不执行** —— "门禁绿"并不等于"全区间对拍过"。
    # 本域查 `--full` 台账（`报告\因子\_对拍\full\最新结果.json`）的新鲜度：
    # 没跑过 / 跑挂了 / 超过 max-age 天未重跑 ⇒ 判红，并把可复制命令写进提示。
    # 代价 ~0s（只读一个 JSON）；`--full` 实测 47.4s，交付前跑一次完全可承受。
    ("因子域交付档", [str(ROOT / "scripts" / "v2" / "质检" / "因子对拍.py"),
                  "--status", "--max-age-days", "14"],
     str(ROOT / "scripts" / "v2" / "质检"),
     "--full 对拍台账新鲜度（最近一次 PASS 且 ≤14 天）；把「全区间对拍」从可选变成交付要求", True),
    # 2026-10-12 新增：**第 23 域 —— 落地前门禁**。
    # 为何单独成域：CHESHI 的 staging 判据集（complete / 必需列 / 主键 / 行数 / 标的数 / NULL /
    # 声明区间 / OHLC / 跳变哨兵）在本仓**没有对应物** —— T1~T10 都是**入库之后**的巡检，
    # 坏批次照样先落盘、靠事后发现（跳变类还只 WARN+台账）。
    # 本域跑该模块的 --self-test：10 项判据 + 17 个夹具（**每条判据都有必然失败的负例** ⇒ 能红），
    # 秒级、不连库。真库扫描（--factor-scan，约 10s / 1470 万行）**刻意不进 --fast 门禁**，
    # 由 data-cli 的质检配方按日/按需跑。
    # 2026-10-14 新增：**第 39 域 —— 日更编排（自检）**。
    # 为何必须单独成域：`日更机械.py --self-test` **此前没有任何域跑它** ⇒
    # 它里面的判据（写方名单是否在盘上 / 是否排除自身与 venv redirector 父进程 /
    # 5 个 phase 依赖图 / main 关键步齐备 / **写锁排他** / **写方分类**）
    # **事实上从不执行** —— 这与「原始层质检自检」「因子域 --full」是同一个坑（本仓栽过两次）。
    # 起因（2026-10-14 实测事故）：写方名单里混进了 `日更机械.py` 与 `backup`（纯读者）⇒
    # 两条编排器互等、双双跑到 2400s 上限（research 等 88 次 / main 等 76 次，各写 busy 台账 rc=3），
    # 而 17:00 的整日日更因此**从未 finish**（rc=1）。修复 = 删掉这两个名单项 + 守卫改"锁为权威"
    # + ⑥⑦ 两组可单测的判据（变异测试证能红：把 backup 放回名单 ⇒ 立即 3 条 FAIL、rc=1）。
    ("日更编排（自检）", [str(ROOT / "scripts" / "v2" / "日更机械.py"), "--self-test"],
     str(ROOT / "scripts" / "v2"),
     "编排器 18 判据自检（写方分类/写锁排他/依赖图/关键步/汇总口径），含 6 条死锁回归", True),
    # 2026-10-17 新增：**日更载体（自检）** —— `日更自动化体检.py --self-test`。
    # 为何单列成域：体检脚本**不是**门禁域（它由 DSH 23:00 质检第 0 步 + 日更机械 main 第 0 步跑），
    # 而当天给它加了 **⑦b「常驻任务重启也不怕」** 判据（`LogonType=InteractiveToken` ⇒ 判红）——
    # 判据若没有域跑它，就又是一次"判据事实上从不执行"（本仓栽过三次：原始层质检自检 /
    # 因子域 --full / 日更机械自检）。本域只跑纯函数自检：秒级、不碰 schtasks、不联网。
    # 2026-10-17 新增：**日更载体**两域 —— 真跑 + 自检（照「原始层质检 / 数据量级合理性」的先例分列）。
    # 为何必须有：体检脚本**不是**门禁域（它由 DSH 23:00 质检第 0 步 + 日更机械 main 第 0 步跑），
    # 而当天给它加了 **⑦b「常驻任务重启也不怕」** 判据（`LogonType=InteractiveToken` ⇒ 判红）——
    # 判据若没有域跑它，就又是一次"判据事实上从不执行"（本仓栽过三次）。
    # ⚠️ **真跑与自检分列**：第一版只有一个 `--self-test` 的域 ⇒ 立刻被「门禁可信度」G2 判 WARN
    #    （"它守的是『自己不会坏』，不是『数据对不对』"）—— 那条元判据是对的，故按先例拆开。
    ("日更载体", [str(ROOT / "scripts" / "v2" / "质检" / "日更自动化体检.py")],
     str(ROOT / "scripts" / "v2" / "质检"),
     "载体真跑：9 个常驻任务在挂/phase 参数对（⑦）+ **重启也不怕形态**（⑦b）+ 写锁接口（⑧）+ DSH 任务", True),
    ("日更载体（自检）", [str(ROOT / "scripts" / "v2" / "质检" / "日更自动化体检.py"), "--self-test"],
     str(ROOT / "scripts" / "v2" / "质检"),
     "载体判据自检（重启也不怕：LogonType/StartWhenAvailable；5 例含 InteractiveToken 与 fail-closed 负例）", True),
    ("落地前门禁", [str(ROOT / "scripts" / "v2" / "质检" / "落地前门禁.py"), "--self-test"],
     str(ROOT / "scripts" / "v2" / "质检"),
     "批次写入前判据集（complete/列/主键/行数/标的数/NULL/区间/OHLC/板块感知跳变哨兵）+ 17 个正反例", True),
    # 2026-10-12 新增：**第 24 域 —— 东财域质检**（六族：龙虎榜/两融/大宗/解禁/股东户数/分红）。
    # 为何单独成域：这批表是**新落的数据**（落地脚本 scripts2落地东财落地.py），
    # 而"新表没人看"是数据层的典型漏检（表建了、行数也在，但账本/接口声明/实存三者
    # 各说各话也无人发现）。判据只连库**不连网**：三向对账（账本==实存==落地时记的接口声明量）
    # / ts_code 格式 / 总额类非负 / 主键重复（大宗无自然键只报组数）/ 新鲜度（按**交易日**判）。
    ("东财域质检", [str(ROOT / "scripts" / "v2" / "质检" / "东财质检.py")],
     str(ROOT / "scripts" / "v2" / "质检"),
     "东财六族：账本==实存==接口声明 / ts_code 格式 / 非负 / 重复键 / 新鲜度（按交易日）", True),
    # 2026-10-13 新增：**原始层质检**（RW-1 覆盖 · RW-2 字节 · RW-3 新鲜度 · RW-4 缺口账本）。
    # 为何单独成域（老板 2026-10-13 定的规则：「进 DuckLake 的数据，必须先落原始层
    # （源原样字节），经清洗后入库」）：**没有判据的规则等于没有规则** ——
    # 本仓所有踩过的坑都是"约定写了、判据没有、静默失效"（内容指纹/量级合理性都因此补域）。
    # 判据要点：① 按 `原始层规则.py` 逐域对照「lake 有数据的日子 ⇒ 原始层该有文件」；
    # ② 抽样 gunzip 逐字节验 sha256（篡改/截断必红）；③ 新鲜度对比 lake 水位；
    # ④ **「已接受缺口」账本**（`_state\原始层\已接受缺口.json`）区分"存量不补"与"真回归"
    #    —— 不在账本里的缺口 = FAIL（补拉任务该修），账本里的只报数（且修好必须摘除）。
    # ⚠️ 该脚本的 `--self-test` 自带负例（缺一天必红 / 篡改必红）—— 但 **`--self-test` 只跑自检、
    # 不跑全量判据**（`main()` 里是 `if "--self-test" in argv: return _self_test()`）⇒ 直接把它加进
    # 本行会**用自检顶掉真判据 = 放宽**，所以单列下一域跑自检。
    ("原始层质检", [str(ROOT / "scripts" / "v2" / "质检" / "原始层质检.py")],
     str(ROOT / "scripts" / "v2" / "质检"),
     "RW-1 覆盖（lake 日子 ⇒ 原始层文件）· RW-2 逐字节 sha256 · RW-3 新鲜度 · RW-4 缺口账本", True),
    # 2026-10-13 接续轮新增：**第 34 域 —— 原始层质检（自检）**。
    # 为何单列一域（同第 27/28 域「量级合理性 自检 / 真跑档」的先例）：该自检**此前从不被执行**
    # （门禁那条命令不带 `--self-test`）⇒ 它在 2026-10-13 已漂移成恒 FAIL 而**无人知道**
    # （自检只硬编码写 crypto/ann/rep 三个域，断言却遍历规则表全表；规则表先加 `eastmoney.*`、
    # 后加 `fut.*` ⇒ 6 条规则永远停在"缺 2 天"）。根因已修（域集合改为**从规则表推导** +
    # 断言升级为"每条规则缺口恰降 1"），本域负责**让它以后真的会响**。
    # 判据：`--self-test` 五项负例全过（① 缺口检出 ② 逐域补一天后每条规则恰降 1 ③ 账本登记后不判红
    # ④ 篡改后 RW-2 报出 ⑤ 结论 PASS）；rc=0 才算过。跑它不连库、秒级。
    ("原始层质检（自检）", [str(ROOT / "scripts" / "v2" / "质检" / "原始层质检.py"), "--self-test"],
     str(ROOT / "scripts" / "v2" / "质检"),
     "自检五项：缺口检出 · 逐域补一天后每条规则恰降 1（漏一个域即红） · 账本登记后不判红 · 篡改必红", True),
    # 2026-10-12 新增：**第 25 域 —— 因子统计**（C1 IC 半衰期/推荐调仓周期 · C2 Fama-MacBeth+Newey-West）。
    # 为何单独成域：这两个统计量的失败模式是"**给得出数、但口径错了也看不出来**"
    # （scipy 缺失时原版静默返回"未衰减"、换向因子的半衰期无意义、NW 自相关校正没生效），
    # 只有"已知答案的合成数据 + 正反例"能兜住。判据不连库、秒级。
    ("因子统计", [str(ROOT / "scripts" / "v2" / "质检" / "因子统计.py"), "--self-test"],
     str(ROOT / "scripts" / "v2" / "质检"),
     "C1/C2 统计量：NW 自相关校正/NW 白噪声不虚增/半衰期已知答案/换向检出/调仓周期规则/FM 正反例", True),
    # 2026-10-12 新增：**第 26 域 —— 因子诊断**（C3 regime 分层条件诊断 · C5 分组缩尾）。
    # 为何单独成域：这两个东西的失败模式都是"**判据不判别 = 白写**"——
    # 缩尾若跨组泄漏（用全局分位）等于没分组；条件诊断若夹具不判别，检出状态依赖的能力就是空的
    # （本轮自检前两版就是这么错的，被自己的正反例抓住）。另有 PIT 守门：广度 SQL 不许出现前视算子。
    ("因子诊断", [str(ROOT / "scripts" / "v2" / "质检" / "因子诊断.py"), "--self-test"],
     str(ROOT / "scripts" / "v2" / "质检"),
     "C3/C5：缩尾镜像 pandas 逐值一致 · 分组缩尾不跨组泄漏 · 状态分档阈值 · 条件诊断检出/不误报 · PIT 无前视算子", True),
    # 2026-10-12 新增：**第 27 域 —— 数据量级合理性**（M1~M4）。
    # 为何要单独成域：26 个域的数据判据**全是结构性的**（行数/主键/NULL/账本/日期边界），
    # 没有一条比对「量级」。2026-09-21 的两条静默损坏（科创板 vol/amount ×100、北交所整块消失）
    # 因此在 T1~T10 / 健康检查 / 内容指纹 / 契约兼容性 / 门禁全绿的情况下存在了 9 个交易日。
    # 判据：M1 成交额/流通市值 ≤100% · M2 单标的成交额日比 >50x · M3 标的总数日降 >3% · M4 量价自洽。
    ("数据量级合理性", [str(ROOT / "scripts" / "v2" / "质检" / "量级合理性.py"), "--self-test"],
     str(ROOT / "scripts" / "v2" / "质检"),
     "M1 成交额市值比上界 · M2 日比阶跃 · M3 横向覆盖骤减 · M4 量价自洽（每条都带正反例）", True),
    # 2026-10-12 补（L6-01，high）：**数据量级合理性（真跑档）**。
    # 为何要单开：上一域只跑 `--self-test`（纯函数、不连库）⇒ M1~M4 的**真库判据事实上从不执行**，
    # 与「因子域」当年 `--full` 从不执行是同一个坑（见上方第 19 域注释）。
    # 本域真跑 `--days 30`：判据 = rc=0（任何**未登记**异常即 rc=1 ⇒ 门禁变红）+ 输出含判读行
    # （`==> 量级合理性 …`，让 WARN 也进得了「判读」列 —— L6-01 附加发现：原先人读行前缀不被 scan_verdict 认）。
    # 已登记例外（北交所缺口 `M3:2026-09-21`）走脚本内 KNOWN，降 WARN 但仍报出。--fast 实测约 60~90s。
    ("数据量级合理性（真跑档）", [str(ROOT / "scripts" / "v2" / "质检" / "量级合理性.py"),
                          "--days", "30"],
     str(ROOT / "scripts" / "v2" / "质检"),
     "M1~M4 真库判据实际执行（非仅自检）：未登记异常即红；已登记例外走 KNOWN 降 WARN", True),
    # 2026-10-14 新增：**门禁可信度（元判据）** —— 老板当天定的验收标准 ①②③ 的机械载体：
    # ① 每天日更后 T1~T10 与原始层全部在役域都**真跑过**；② 每条红灯都有台账+定性+状态；
    # ③ **不存在"无判据覆盖"的已知异常**。
    # 为何要单独成域：2026-10-13 深度审查证明门禁**既会漏（假绿）也会误（假红）**，而此前
    # **没有任何机制**能回答"某个判据多久没跑了 / 它跑的是真判据还是空转 / 已知异常有没有判据覆盖"。
    # 三个实锤：① `t6_指标库` 近 30 天只被跑 **4 次**（同期其它域 55~93 次）⇒ 它与产线口径脱钩
    # 2 天无人发现；② 原始层域集合**从规则表推导**，而声明要落的 `ashare_minute` 从未登记
    # ⇒ 结构上永远判不到它、一路 PASS；③ 门禁里 7 个域只跑 `--self-test`。
    # 判据：G1 覆盖度（**非 --fast 才算真覆盖**；fast=False 的域只在 --fast 档出现即红）
    # · G2 空转档（同一脚本只有自检档）· G3 声明≠登记（原始层域集合差）· G4 连续红
    # · G5 已知异常闭环（每条必须指向一个**存在于 GATES** 的判据，缺则红）。
    ("门禁可信度", [str(ROOT / "scripts" / "v2" / "质检" / "门禁可信度.py")],
     str(ROOT),
     "G1 覆盖度（非 --fast 才算真跑）/G2 空转档/G3 声明≠登记/G4 长期红/G5 已知异常必须指向判据", True),
    # 与第 27/28 域同先例：**自检单列一域**，不把 `--self-test` 塞进真跑那行
    # （塞进去 = 用自检顶掉真判据 = 放宽；见上方第 34 域注释）。
    ("门禁可信度（自检）", [str(ROOT / "scripts" / "v2" / "质检" / "门禁可信度.py"), "--self-test"],
     str(ROOT),
     "元判据自身 6 条负例（含『不误报』反向断言：fast=True 的域在 --fast 档出现不得判红）", True),
    # 2026-10-14 新增（**第 38 域**）：**复盘域** —— 每日复盘（老板 2026-10-14 要求"每天凌晨复盘
    # 今天一天的所有工作，区分开发/生产模式，找不足、自我迭代"）的判据。
    # ⚠️ 追加在**末尾**（不插在中间）：既有注释里的「第 N 域」是**当时**的编号，
    #    中间插入会让全部历史编号漂移（同族教训见 已知陷阱「产线改口径、判据没跟着改」）。
    # 为什么必须进门前判：这条自动化的失效形态是"**静默变成没发生**"——
    # ① 复盘脚本自己烂了（夹具自检能红）；② **有活动的工作日却没有判断篇**（任务被删/没触发/
    # 会话跑空，而任何数据类判据都看不见"昨晚没人复盘"）；③ 改进台账被写坏（闭环链断裂）。
    # 口径：最新一个**有机器活动**的日子必须有 `报告\复盘\<D>\复盘.md`（机器没开/没人用 ⇒ 不报，
    # 防长期假红）；更早的日子缺只 WARN。自检 36 项负例在脚本内自证能红。
    ("复盘域", [str(ROOT / "scripts" / "v2" / "复盘.py"), "体检", "--days", "3"],
     str(ROOT / "scripts" / "v2"),
     "夹具自检 54 例 · 判断篇新鲜度（最新有活动日必须有 复盘.md，无活动不误报） · 改进台账结构 · **收尾判据**"
     "（kind=approved 且跨天未清 ⇒ 判红 = 「未实施的工单」；blocked 须带理由+触发条件，降 WARN） · "
     "判断篇缺「机制迭代」节 ⇒ WARN", True),
    # 2026-10-15 新增（**第 39 域**）：**日志域质检（自检）** —— 回答"日志域那 30 条判据自己还准不准"。
    #
    # 🔴 为什么单列一域（同一个坑的**第三次**）：`日志质检.py --self-test` 有 **35 例**（正例必过 +
    #    **负例必红**），但门禁那条命令只有 `--days 3`（上面 L89）—— 也就是说这 35 例**从不执行**。
    #    这与第 34 域「原始层质检（自检）」、第 27/28 域「量级合理性（自检/真跑档）」是**同族问题**：
    #    判据会随产线改动而漂移，而"漂移"本身没人测 ⇒ 只能等它某天真的判错才发现。
    #    实证：2026-10-14 09:52 该自检**真的崩过一次**（`run 20261014-095241-26972`：
    #    `dictionary update sequence element #0 has length 6; 2 is required` + 未收尾），
    #    而门禁全程没红（因为门禁根本没跑它）。
    #
    # ⚠️ 为什么不并进上面那条：`--self-test` 是"只跑自检、**不跑**全量判据"（脚本自身约定）。
    #    并进去 = 用自检**顶掉**真判据 = **放宽**。所以按第 27/28、34 域先例**单列一域**，两条都留。
    # 判据：自检 35 例全过 ⇒ 域绿；任一负例不再变红（判据漂移）⇒ 域红。
    ("日志域质检（自检）", [str(ROOT / "scripts" / "v2" / "质检" / "日志质检.py"), "--self-test"],
     str(ROOT / "scripts" / "v2" / "质检"),
     "日志域 L1~L8 判据的**负例自证**（**49 例**：正例必过 / 负例必红；2026-10-15 加 ⑮ force_utf8 —— GBK 流打印 ⇒/⏳ 必崩那条；"
     "2026-10-17 加 L8 量程 + **变异哨兵**（`list --day` 表头改回硬编码 ⇒ 必红，DEF-20261017-01）"
     "+ **窗口口径哨兵**（『3 日不超、7 日超』必须红；判据窗口改回命令窗口 3 天 ⇒ 变绿）"
     "+ **仪器拒跑哨兵**（cap 越界 ⇒ 必红且明示「仪器当前拒跑」，DEF-20261017-02））—— "
     "门禁原先只跑 --days 3，这些负例从不执行", True),
    # 2026-10-16 新增（**第 40 域**）：**备份域** —— 回答"备份到底在不在工作"。
    #
    # 🔴 为什么必须新增：备份此前**一个判据都没有**。门禁 41 个域全是数据/结构/契约类，
    #    `日更自动化体检` 的 ⑦ 只核"Windows 机械任务在挂 + phase 参数对"（**只看挂载、不看结果**）。
    #    于是下面这种状态能长期全绿：`A-data backup auto` 计划任务 **Last Result=1**、当天三次运行
    #    全部 rc=1（990 s / 1321 s / 4842 s）、`.aborted-*` 中止标记连出 3 个、**prune 六天没成功过一次**
    #    （10-09 那 3 份该收成 1 份，一直没删）、`.auto.lock` 残留 —— 而没有任何告警。
    #    这与本仓反复踩的"自动化静默腐烂"是同一族（日志域、原始层自检、复盘域都因此进的笼子）。
    #
    # 口径：B1 计划任务 Last Result（**成功常量 267008/267011 不是失败**，见 WinError.h 表）·
    #      B2 锚点滞后 · B3 中止标记/残骸/锁 · **B4 对最新快照真跑 verify（唯一"能不能恢复"的判据）** ·
    #      B5 空间水位 · B6 快照节奏（抓绕过节流的触发路径）· B7 保留策略是否执行到位 ·
    #      B8 raw 档新鲜度 · B10 瞬态跳过（快照是混合态）。
    #     ⚠️ B4 只对**在役 9 个生产 lake** 判红；`工作区\...\_scratch\` 里的一次性实验库核不过只 WARN
    #     （快照不是原子快照，源在写就会这样；拿它判红 = 假红，而假红会训练人忽略告警）。
    ("备份域", [str(ROOT / "scripts" / "v2" / "质检" / "备份体检.py")],
     str(ROOT / "scripts" / "v2" / "质检"),
     "B1 计划任务 Last Result（**在挂 ≠ 成功**）· B2 锚点滞后 · B3 中止标记/残骸/锁残 · "
     "**B4 真跑 verify（最快 4 秒）** · B5 空间水位 · B6 快照节奏 · B7 保留是否执行 · B8 raw 档 · "
     "B10 瞬态跳过（**28 例判据自检**自证能红）", True),
    # 2026-10-17 新增（第 45 域）：**业务层可重建** —— 老板当日那条硬要求（业务层不参与备份，
    # 因为它**能**从原始层+事实层重建）的**机械化身**。
    # 为什么需要：那条要求此前只有"现场写脚本跑一次"的证据（J3 验收就是这么做的）——
    # 现场能重建 ≠ 系统能重建；真丢库时没有可复现路径，要求就还是纸面的。
    # 口径：D1 对象集合相等 · D2 各表行数相等 · D3 水位相等 · D4 唯一键唯一 ·
    #      **D5 逐值双向 EXCEPT = 0**（唯一能抓"行数对但值错"的判据）· 旧副本未被触碰（防偷读）。
    #      实测 **1.4s**（idx 域：97,304 行对拍逐值差 0/0）⇒ 挂 `--fast` 档成本可忽略。
    # 边界：只支持已实现域（idx）；传未实现域 ⇒ 本域 rc=2 ⇒ **判红**（不静默当"没有这个域"）。
    ("业务层重建", [str(ROOT / "scripts" / "v2" / "质检" / "业务层重建.py"), "--domain", "idx"],
     str(ROOT / "scripts" / "v2" / "质检"),
     "业务层可从原始层+事实层重建（J3）：D1 对象集合 · D2 行数 · D3 水位 · D4 唯一键 · "
     "**D5 逐值双向 EXCEPT=0** · 旧副本未被触碰（**2 例判据自证**：干净必过 / 删 1 行必红；实测 1.4s）", True),
]


#: 认「判读行里的 WARN」—— 只看输出**尾部 12 行**（各域把判读写在末尾），
#: 避免把明细里的 WARN 字样误当总体结论。
#: 🔴 2026-10-05 review TEST-EFFICACY-01 / ASHARE-QUALITY-01：门禁原先只按 rc 判 ✓，
#: 而 `run_all.py:124` 把 WARN 折成 rc=0（`hard=[FAIL,ERROR]`）、`加密质检.py:825` 的 rc
#: 只看 FAIL ⇒ 「总体: WARN」「结论 WARN（FAIL 0 / WARN 4 / SKIP 1）」也打印
#: 「全部门禁通过 ✓」。这里把 WARN/SKIP **显式标出**（默认仍不红，`--fail-on-warn` 才红）——
#: WARN 是否该红取决于域（T3 零量/NULL 价属源固有），所以默认交给人判，但**必须看得见**。
#: 🔴 **2026-10-13 接续轮修**：「零计数」不算告警 —— 原两个模式对
#: `结论 PASS（FAIL 0 / WARN 0 / SKIP 0）` 也命中（`结论` 与 `WARN` 之间只隔 14 字符、
#: `SKIP` 更是裸词匹配）⇒ **任何把「WARN 0 / SKIP 0」写进结论行的域都被误标 WARN**。
#: 实测「公告域质检」明明 PASS（FAIL 0 / WARN 0 / SKIP 0）却进了 WARN 名单，
#: 且 `--fail-on-warn` 会因此**误红** —— 误报会训练人忽略告警（本仓反复记录的失效模式）。
#: 现口径：`WARN` / `SKIP` **后面跟 0**（`0` / `0 条` / `：0`）视为零计数，不算；
#: `未验`/`跳过` 仍一律算（它们是"这条判据没跑"的真实信号）。
#: ⚠️ 判据**没有变松**：非零计数（`WARN 4` / `SKIP 1`）与 `结论 WARN（…）` 照旧命中，
#: 反向自证见 `工作区\期货接续_20261013\_自证判读零计数.py`（加密/知识库**仍被标出**）。
_WARN_PAT = re.compile(r'(?:总体|结论|verdict|==>)[^\n]{0,24}?WARN(?!\s*[:：]?\s*0\b)')
_SKIP_PAT = re.compile(r'(?:SKIP(?!\s*[:：]?\s*0\b)|未验|跳过)')


def scan_verdict(text: str) -> 'tuple[bool, bool]':
    """(有 WARN, 有 SKIP) —— 只看尾部 12 行。"""
    tail = '\n'.join([ln for ln in text.splitlines() if ln.strip()][-12:])
    return bool(_WARN_PAT.search(tail)), bool(_SKIP_PAT.search(tail))


# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("门禁")
_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）
# 本脚本退出码统一由 _LOG.run(main) 落账（见文件末），逐域结构化事件见下方 gate.domain


def main() -> int:
    ap = argparse.ArgumentParser(description="全项目统一门禁（复用各域既有体检脚本）")
    ap.add_argument("--fast", action="store_true", help="跳过数据层全量质检（省 3~5 分钟）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--fail-on-warn", action="store_true",
                    help="把「有域报 WARN」也当失败（默认只标注不红）")
    ap.add_argument("--only", help="只跑名字含该子串的域（如 --only 策略）")
    ap.add_argument("--timeout", type=int, default=1800, metavar="SEC",
                    help="单个域的超时秒数（缺省 1800；超时判 rc=124，不再无限等）")
    try:
        a = ap.parse_args()
    except SystemExit as e:
        return 0 if e.code in (0, None) else 2

    picked = []
    for name, argv, cwd, why, fast in GATES:
        if a.fast and not fast:
            continue
        if a.only and a.only not in name:
            continue
        picked.append((name, argv, cwd, why))
    if not picked:
        print(f"bad_args: --only {a.only!r} 未匹配任何域")
        return 2

    rows, warned, failed = [], [], []
    for name, argv, cwd, why in picked:
        t0 = time.time()
        # 🔴 2026-10-14 加超时（起因：实测门禁在「Rust 四环 test」卡死 22 分钟、
        # CPU 零增长，而我当时误判成"卡死"并 kill 掉 —— 复盘发现真相是**慢**（策略层套件
        # 120s + 机械任务在并发争 I/O）。但"卡住无输出且无退出"这种形态必须能被区分出来：
        # 现在超时即判 rc=124（与 Unix timeout 同约定）+ 显式文案，**不再无限等**。
        # 缺省 1800s：够覆盖实测最慢的域（原始层质检 ~180s、期货质检 184s→3.3s、策略层 120s），
        # 又远小于"挂死到没人管"。可用 --timeout 覆盖。
        # 🔴 **不要用 `capture_output=True`（管道）接域输出**（2026-10-14 实测改掉）。
        # 现场：门禁跑到「Rust 四环 test」后**整整 12.4 分钟一字不写**，而该域**单独计时只要 32.3s**；
        # 卡住期间门禁两个进程 **CPU≈0、无任何子进程**（四次采样一致）；
        # 杀掉一个**父进程已死**的孤儿 `md_tools backup auto` 后 **25 秒内连过 6 个域**。
        # 管道的语义是"**所有**持有写端句柄的进程都退出才 EOF" —— 只要有任何被异步拉起的后裔
        # （本仓确有：写方 hook 会 fire-and-forget 拉 `backup auto`）握着句柄，
        # `subprocess.run` 就会一直等，而它等的对象**根本不在它的进程树里**，`kill` 都找不到。
        # ⇒ 改成**重定向到临时文件**：父进程只等直接子进程，句柄不共享，该类阻塞从机理上消失。
        # 顺带一个副作用是好的：超时也能拿到**部分输出**（旧写法超时后 e.stdout 常为 None ⇒ 丢现场）。
        _fo, _fe = tempfile.TemporaryFile(), tempfile.TemporaryFile()
        try:
            try:
                r = subprocess.run([PY] + argv, stdout=_fo, stderr=_fe, cwd=cwd, timeout=a.timeout,
                                   # 子进程也钉 UTF-8（2026-10-02 交付评估）：`tests/run_all.py`
                                   # 汇总行同样打印 `✓`，默认 GBK 下会崩 ⇒ 本域**假红**
                                   # （实测门禁同款调用 rc=1 + UnicodeEncodeError，而套件本身全绿）。
                                   env={**os.environ, "PYTHONIOENCODING": "utf-8"})
                rc = r.returncode
            except subprocess.TimeoutExpired:
                rc = 124
            _fo.seek(0)
            _fe.seek(0)
            out_all = _fo.read().decode("utf-8", "replace") + _fe.read().decode("utf-8", "replace")
        finally:
            _fo.close()
            _fe.close()
        if rc == 124:
            out_all += (f"\n⏱ 超时 {a.timeout}s 未退出（rc=124）—— 该域**没跑完**，"
                        f"不是通过；查它是不是卡在子进程/网络等待，或 --timeout 放宽")
        el = time.time() - t0
        tail = [ln.strip() for ln in out_all.splitlines() if ln.strip()][-1:] or ["（无输出）"]
        has_warn, has_skip = scan_verdict(out_all)
        rows.append((name, rc, round(el, 1), why, tail[0][:90], has_warn, has_skip))
        # 统一日志：逐域一条结构化事件（谁跑多久、rc 几、WARN/SKIP 判读、尾行）
        # —— 人读表已由 tee 收进日志，这条让它能被 日志.py stats/grep 按域直接筛（域级耗时对比）
        # quiet=True：人读表已由 tee 收进日志，这条只为机器侧按域筛（别污染门禁的人读表格）
        _LOG.event("gate.domain", f"{name} rc={rc}", quiet=True,
                   rc=rc, seconds=round(el, 1), warn=has_warn, skip=has_skip, why=why,
                   tail=tail[0][:200])
        if rc != 0:
            failed.append((name, rc, out_all))
        elif has_warn:
            warned.append(name)

    if a.json:
        print(json.dumps({"schema": 1, "ok": not (failed or (a.fail_on_warn and warned)),
                          "command": "全项目门禁",
                          "data": {"gates": [{"name": n, "rc": rc, "seconds": s, "why": w,
                                              "tail": t, "warn": hw, "skip": hs}
                                             for n, rc, s, w, t, hw, hs in rows],
                                   "failed": [n for n, _, _ in failed],
                                   "warned": warned,
                                   "skipped_marked": [n for n, _, _, _, _, _, hs in rows if hs]}},
                         ensure_ascii=False))
        return 1 if (failed or (a.fail_on_warn and warned)) else 0

    print("=" * 96)
    print(f"{'域':<24} {'退出码':<7} {'判读':<9} {'耗时':<8} 结论")
    print("-" * 96)
    for n, rc, s, w, t, hw, hs in rows:
        mark = "✓" if rc == 0 else "✗"
        tag = ("WARN" if hw else "") + ("+SKIP" if hs else "")
        print(f"{n:<24} {mark} {rc:<5} {tag:<9} {s:>6.1f}s  {t}")
    print("=" * 96)
    print(f"覆盖：{len(rows)} 个域" + ("（--fast 已跳过数据层全量质检）" if a.fast else ""))
    if warned:
        print(f"\n⚠️ {len(warned)} 个域报 WARN（rc=0，按契约不算失败）：{', '.join(warned)}")
        print("   —— 判读行含 WARN/SKIP，请逐条看明细；要让它变红加 --fail-on-warn")
    if failed:
        print(f"\n失败 {len(failed)} 个域 —— 输出尾部：")
        for n, rc, out in failed:
            print(f"\n--- {n} (rc={rc}) ---")
            print("\n".join(out.splitlines()[-15:]))
        return 1
    if a.fail_on_warn and warned:
        print(f"\n--fail-on-warn：{len(warned)} 个域报 WARN ⇒ 判失败")
        return 1
    print("全部门禁通过 ✓" + (f"（其中 {len(warned)} 个域 WARN，见上）" if warned else ""))
    return 0


if __name__ == "__main__":
    sys.exit(_LOG.run(main))          # rc 落账（run.finish）；日志见 logs\<日期>\<run_id>.jsonl
