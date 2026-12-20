# -*- coding: utf-8 -*-
r"""
加密域质检（ducklake_crypto_v2，2026-10-02 新增；2026-10-28 P4 切库后读 v2）
==============================================
与 A 股质检（`质检\run_all.py` 的 T1~T10）**并列成域**，不混进 T 系列：
加密 7×24、UTC 口径、独立源、独立 lake —— 塞进按交易日历设计的 T 检查里只会互相别扭。
但**契约完全同源**（照 T 系列的既有口径）：

    --json → {"verdict": "PASS|WARN|FAIL", "checks": [...], "failed": N, "notes": [...]}
    FAIL → 退出码 1（可作门禁）；WARN → 退出码 0 但列出

检查项（默认全离线；`--online` 才打网络）：

    C0 判据自检              **恒跑**（不靠旗标）：把 C3/C4/C7/C9/C10/C11/C18e 等判据在**内存夹具**上
                             当场各造一次"该红"的样本 ⇒ 任一条判据失灵立刻在这里红
                             （本仓栽过 4 次「`--self-test` 写了没人带旗标跑」⇒ 判据退化而门禁全绿）
    C1 表齐备与非空          `c1_tables` 的 `want` = **11 张表**（kline/funding/open_interest/long_short/
                             taker_ratio/symbol_meta/import_log/fingerprint_log + **metrics_5m /
                             daily_universe / funding_effective**）都在且**非空**。
                             〔2026-11-10 **B9**：此前写死 **8 张** ⇒ 三张新表可以坏着而全绿
                             （PLAN §3.2 S6 / 已知缺口 R-2）；补进来 = 判据变严〕
    C18 v2 新表（3 张）      **B9 新增**：C18a 唯一键（`metrics_5m(symbol,period,ts)` /
                             `daily_universe(trade_date,symbol)` / `funding_effective(symbol,funding_time)`）·
                             C18b 逐日覆盖（以各表**自身最新一天**为右端取 14 天，单日符号数须
                             ≥ 窗口中位×50% ⇒ 抓"某天只剩几只"；**不判新鲜度**，那是 C7/C11/C12 的事）·
                             C18c `funding_effective.period_h` 合法集 `{1,2,4,8,12,24,NULL}`
                             （周期真值错 ⇒ 资金费收付次数错；同符号多档 = 交易所行为，只报不判）
    C18e 历史薄日台账        **2026-11-10 新增**（判据**假绿**补口，变严）：C18b 的 14 天滚动窗一滑，
                             「曾红过的日子」就再也不被报出（现场：`metrics_5m` 10-19/20/21/23/24
                             = 300/300/347/169/189 只 + 10-22 整天无分片，6 天**已全部滑出窗口**）。
                             本条把塌方日登记成台账（`_state\质检\加密C18b薄日台账.json`）并**逐轮
                             按冻结线复检**：判据线以下（中位×50%）的活红滑出后仍 **FAIL**；只剩历史
                             遗留 ⇒ **WARN + 结论行显式报条数**；判据线以上但**偏薄**（<中位×90%，
                             如 10-19/20/21）⇒ **只登记 + 报条数、不判定**（不许借登记偷抬判据线）；
                             台账坏了 ⇒ FAIL（fail-closed）。首建/口径变更时**回扫 2× 窗口**。
    C19 三表新鲜度          **2026-11-10 新增**（体检报告 P0-3）：`funding_effective` 停更 13 天 /
                             `daily_universe` 停更 10 天 / `symbol_meta` 停更 9 天，而三张表
                             **一条新鲜度判据都没有**（C18b 的窗口右端取各表自身最新一天 ⇒
                             停更表在自己窗口里天天"齐"）。本条按各表**真实产出节奏**判：
                             · C19a/C19b（`funding_effective` / `daily_universe`）= 月度物化
                               （`--build-funding|--build-universe --month`）⇒ **已收线自然月
                               必须满月**（首月与当月豁免）；不满 ⇒ FAIL 并点名缺几天
                             · C19c（`symbol_meta`）= 日更注册表 ⇒ 落后 > 3 天 **WARN**；
                               「库里有 bar 的标的没进注册表」⇒ **FAIL**（那才会产错数）
    C2 K 线唯一键             (symbol, freq, ts) 无重复
    C3 周期连续性             **逐周期**的日完整性（1m/5m/15m/30m/1h/**4h/8h**/1d；当日与各标的自身首日豁免），
                              缺口**分四档归因**（Q12(a)，2026-10-15）：
                                · **整天缺失 / 根数不足** 各自拆成
                                  「**从未尝试**」（账本无此行）与「**取了但缺**」（账本 ok）——
                                  两者**都判 FAIL**（判据没放宽），但报出的修法不同：
                                  未尝试 ⇒ 覆盖问题（加轮转/加预算，即日更的 Q9/Q2）；
                                  取了但缺 ⇒ 丢条问题（查落地写库路径）
                                · 账本 partial/fail ⇒ **已知未落全**，只记 WARN（日更会重取）
                                · 🔴 **退市后零量复制 bar 不计缺口**（2026-11-19 口径说明，
                                  DEF-20261118-12；**阈值与 PASS/FAIL 一字未动**）：标的退市
                                  （`symbol_meta.delivery_date` 已过、`status` 为 SETTLING/CLOSE）后，
                                  源侧仍逐日返回"最后一根 bar 的复制"（价格冻住、`volume` 与
                                  `quote_volume` 全 0）。落地层按 `trim_trailing_zero_bars`
                                  整段拒收 ⇒ 这些 (标的,档,日) **没有行情可落，不是缺口**。
                                  实测反证：3 只退市标的 × 8 档 × 17 天 = 408 个原始层单元
                                  **全部** `volume>0` 根数为 0，而同批 BTCUSDT 同档 = 行数全满。
                              另加 **「缺口在收敛」**（Q10(c)，2026-10-15）：把"整天缺失"个数与
                              **上一轮基线**（`_state\质检\加密C3缺口基线.json`）比 ——
                              **不降反升 ⇒ 判红**（必须比基线：正在补的时候绝对值本来就大）；
                              首轮无基线 ⇒ 只写基线、**不判红**（`--no-baseline` 可整体关闭读写）
    C4 资金费结构             结构层判 FAIL：间隔众数 ∈ {1,2,4,8}h、时间戳整分整秒、间隔整小时；
                              种类>1（周期切换残留）/ 次数异常日 / >24h 空洞 ⇒ 只记 WARN
                              （2026-10-03 重定：旧判据「间隔种类 ≤2」实测是**假阳性**，
                               源站对拍证明那些 3h/6h 间隔与长空洞都是交易所行为，见 funding_structure）
    C5 统计类内部一致         多空比 long+short≈1；主动买卖 ratio≈buy/sell
    C6 import_log 无积压      fail 计数（有 fail 即 WARN，提示重跑自愈）
    C7 水位新鲜度             相对**库内最新 K 线**（不相对"现在"——非整点/停更会误报）
                              + **逐 freq 标的覆盖**（覆盖 X/Y 只；多数标的落后于该 freq
                                水位 ⇒ WARN —— 2026-10-03 review CD-CR-04）
    C8 抽样对拍（--online）   ① 随机抽 1 个标的日，重拉源站逐位比 OHLCV
                              ② **资金费集合对拍**（2026-10-03 新增）：抽 2 只标的的随机
                                30 天窗口，源站 vs 库内按时刻**集合逐位比** —— 离线判据
                                分不清"交易所切换周期"与"我们丢条"，只有这条能发现缺条
    C9 周期契约（产线↔判据）  `落地\加密日更.py::DEFAULT_FREQS` 与本文 `BARS_PER_DAY` 的
                              **键集必须全等**（2026-10-17 新增，**防脱钩**）：任一侧多一档
                              或少一档 ⇒ FAIL 并点名。两个方向都有前科 ——
                              产线有而判据无 = C3 对该档**全盲**（本轮 4h/8h 的病因）；
                              判据有而产线无 = 该档**没人维护**（2026-10-15 的 30m，只有 29 只）。
                              **不连库**（源码 AST 解析；不 import —— 落地脚本模块级会开日志
                              运行段 ⇒ 会撞日志域 L7），故库挂不上时它也照样给结论。
    C11 频段水位/池齐整度     （2026-10-26，DEF-20261024-05）C1~C10 都看不见"同一天入库的各频段
                              水位不齐 + 策略池 5m 逐时刻覆盖不全" ⇒ 40 只取交集只剩 87 根。
                              a) 逐 freq 的 `max(ts)` 与 `1m` 差 ≤ 26h（1d 允许超前）；
                              b) 策略池（策略文件里 `crypto:` 清单的众数，现 40 只）① 逐只 5m 末根
                                 落后该标的 1m ≤ 26h；② 近 20 天池内**全齐**时刻占比 ≥ 99%
    C12 原始层→库 对账     （2026-10-26，DEF-20261026-21）C7/C11 的锚**全在库内** ⇒ 全库一起停更时
                              互相印证为绿（现场：原始层到 10-26、库 1h/4h/8h 停在 10-23）。
                              本条引入**库外锚 = 原始层**：
                              a) **原始层已归档的日子，库里必须有**（容差 1 天，来自 AGENTS 的
                                 「当天最多落后 1 天」）⇒ 逐档统计"漏入库"标的数与最远天数；
                              b) **账本方向**：库内某 (标的×档) 的末根 bar 日 **晚于**
                                 `import_log` 最新 `trade_date` ⇒ **黑户 bar**（写侧绕过账本）判红。
                              ⚠️ 逐档判红线 = `max(3 只, 2% 标的)`；阈值**不许**放宽（自检 ⑤ 钉住）。

    C13 日更 c1 推进量        （2026-10-27，DEF-20261027-08）读**日更机械自己的台账**：
                               连续 3 轮「完成量」（原始层新增文件数 / rows）不增**且仍在 defer**
                               ⇒ FAIL（"下轮续"必须真前进）；单轮墙钟 > 1800s ⇒ FAIL。
    C14 账本↔库 逐日行数对账  （2026-10-27，DEF-20261026-21 判据②）`import_log` 说「这 (标的×档)
                               这日 ok、落了 N 行」，库里就必须是 N 行：短存 / 活跃标的整日全缺
                               ⇒ FAIL；停更标的的"0 行"只报事实（C7 已按逐标的水位管）。
                               ⚠️ 只判 `status='ok'` 的单位 —— partial/fail 日必然不等（未走完）。
    C6b 层次化账本一致        （2026-10-28，P4.3）`import_log` 有**两种粒度**（`granularity`）：
                               `unit` = (dataset,freq,day) 一行（= 一次入库事务）·
                               `symbol` = 逐标的明细（只有 kline 写，供 C3/C12b/C14 按 (symbol,freq,day) 读）。
                               不变量：**对有明细行的每个键**，unit 行必须恰好 1 条，且
                               `unit.rows` == 明细 `rows` 之和；明细 `symbol` 不许为空。
                               ⇒ 防「两套账打架」（unit 说 100 万、明细加起来 99 万而没人发现）。
    C15 事实层↔业务层逐日对账（2026-10-28，P4.3 收尾）**两档，判词里明写档位**：
                               · **轻档（缺省，秒级 +3s）**：两路**都判**
                                 ① `import_log` unit.rows ↔ 事实层 `_meta.json.rows`
                                    —— 验的是**账本记得对不对**；
                                 ② **业务层真 `count(*)`** ↔ 事实层 `_meta.json.rows`，限定 5 张
                                    **无档位表**（funding / open_interest / long_short /
                                    taker_ratio / metrics_5m，合计实测 3.0s）—— 这才是
                                    "库里真的是这么多"。
                                 🔴 ② 是 **2026-11-11（DEF-20261104-09）** 才补的：此前轻档只有 ①，
                                 而账本与事实层恒等 ⇒ "业务层与事实层已经分叉"的日子一路判绿
                                 （`long_short/2026-10-03`：事实层 12,844/181 只 vs 业务层
                                 17,092/240 只，而账本写的正是 12,844）。**kline 不在 ② 内**
                                 （9.5 亿行、GROUP BY 12.2s）⇒ 留给硬档，这是**成本**分工、
                                 不是口径放宽；判词里明写"kline 仍需 --full"。
                               · **硬档（`--full`，分钟级）**：业务层逐 (dataset,freq,day)
                                 **六表真 `count(*)`** ↔ 事实层 `_meta.rows`。
                                 不等**只允许** `day_source.conflict_kind ∈ {raw_fuller, raw_only}`
                                 且差值 == `source_conflicts.json` 的 delta；其余不等 ⇒ FAIL 并点名
                                 （dataset/freq/day/事实层/业务层/差）。
    C15b 事实层↔业务层**内容**一致（**仅 `--full`**，2026-11-10 加）：上一条 C15 硬档只比**行数**，
                                 行数相同而内容被换掉照样绿 ⇒ 本条按 (dataset,freq,day) 比**内容摘要**
                                 （`_meta.sha256` ↔ 业务层重算），不等 ⇒ FAIL 点名。实测 +86s。
    C16 逐日逐档标的覆盖率（近 7 天，2026-10-29 加）：参考基数 = `symbol_meta` 里 `status='TRADING'`
                                 的可交易标的；逐 (数据集×档, 日) 要求覆盖 ≥ 90% 基数
                                 ⇒ 抓"某天只落了少数标的"（DEF-20261029-05）。**不判新鲜度**（C7 管）。
                                 · 🔴 **退市后零量复制 bar 不计缺口**（2026-11-19 口径说明，
                                   DEF-20261118-12；阈值未动）：参考基数只取 `status='TRADING'`，
                                   退市（SETTLING/CLOSE、`delivery_date` 已过）标的本就不在基数内 ——
                                   它们退市后的"最后一根 bar 复制"（`volume`/`quote_volume` 全 0）
                                   被落地层整段拒收是正确的，不构成覆盖率缺口。
    C17 magic 目标↔持仓一致   （2026-11-04 加）读 `ADATA_STATE_DIR` / `LIVE_DATA` 下的
                                 `magic_rounds.jsonl` 与 `magic_last_bar`，核"引擎声称的目标持仓"与
                                 "实际持仓台账"一致；本地无 state ⇒ SKIP 并明说"不适用（不是通过）"
                                 （magic 引擎跑在远端容器 ⇒ 本地恒 SKIP，见 DEF-20261111-05）。

用法：
    python 加密质检.py                 # 离线全检（秒级；含 C1~C15；C15 为**轻档**）
    python 加密质检.py --full          # 同上 + **C15 硬档**（逐日真 count(*)，分钟级）
    python 加密质检.py --online        # 加抽样对拍（需代理可达交易所）
    python 加密质检.py --json          # 机器接口（envelope schema=1）
    python 加密质检.py --symbols BTCUSDT,ETHUSDT   # 限定标的（缺省：库内全部）
    python 加密质检.py --online --funding-xcheck 5 # 资金费对拍抽样只数（缺省 2）
    python 加密质检.py --no-baseline   # 不读不写"缺口收敛"基线**与 C18e 薄日台账**（纯只读跑一次）
    python 加密质检.py --only C17 --c17-input _state\\console_monitor\\crypto\\<策略>\\state
                                       # 人工只跑 C17，并把 magic 台账目录注入给它 —— **C17 本地
                                       # 真跑（非 SKIP）**；缺省不传这两个旗标时行为与旧版逐字相同
                                       # （DEF-20261111-05：出单时 C17 在本地恒 SKIP，从未真跑）
    python 加密质检.py --selftest      # 离线判据自证（C3 缺口分档+收敛 / C7 覆盖 / C4 资金费结构 /
                                       #   C4b 点级完整性 / C9 周期契约 / C10 标记价可用率 + **归因三分支**
                                       #   / C11 齐整度 / C18e 滑窗遗忘，不连库）；`--self-test` 是同义写法
    ⚠️ C10 自 **2026-11-10** 起多一列**归因**（`--json` → `checks[].extra`）：
       `source_absent`（源侧缺，不可愈）/ `pending`（待补，可愈）/ `unknown`（归档读不出）。
       归因证据 = **原始层 `markPriceKlines` 归档**（不是库内 kline 1h —— 两者洞不重合）；
       **阈值一个字没动**（全库 1% / 逐符号 90% / 30 行豁免，仍按全部无效行判）。
"""
from __future__ import annotations

import ast
import os
import sys
import hashlib
import json
import time
import random
from collections import Counter, defaultdict
from datetime import date as _date, datetime, timedelta, timezone

for _k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
    os.environ.pop(_k, None)

from pathlib import Path  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))          # scripts\v2
from _cli import guard_argv                                              # noqa: E402
from lakedb import lake_attach                                           # noqa: E402
# 🔴 TMP 钉扎（2026-10-22 老板批准的第二批；**只改临时根，不动判据/业务逻辑**）：
#    受限会话下 %TEMP% 不可写时 CPython `tempfile` 会静默回落到 **cwd**（stdlib 原话
#    "As a last resort, the current directory."）⇒ `mkdtemp()` 把临时目录建进**仓根**
#    （判据 = 门禁「仓根洁净度」R1；根因/修法/判据 → `.agents\docs\已知陷阱.md` 同名条）。
#    `also_env=True` ⇒ TMP/TEMP/TMPDIR 一起钉（子进程继承），健康时**什么都不做**。
import sys as _sys_pin                                                # noqa: E402
_sys_pin.path.insert(0, str(Path(__file__).resolve().parent.parent))  # scripts\v2
from 路径 import harden_tempfile as _harden_tmp                       # noqa: E402
from 路径 import FACT_ROOT as _FACT_ROOT                              # noqa: E402
from 路径 import RAW_ROOT as _RAW_ROOT                                # noqa: E402  （C18e 原始层佐证）
#   ↑ 盘符唯一来源（门禁「跨盘一致性」D1：除 `路径.py` 外不许出现 `D:/A-data/...` 字面量）
_TMP_ROOT = _harden_tmp(also_env=True)                                # noqa: E402


_KNOWN_FLAGS = ("--online", "--json", "--help", "--symbols", "--seed", "--selftest",
                # 2026-11-10：**别名** `--self-test`（下划线版）。实测有人照技能文档写 `--self-test`
                # ⇒ 被 fail-fast 判 `bad_args: 未知参数`（"自检跑不起来"，很容易被误读成判据坏了）。
                # 纯别名，行为与 `--selftest` 完全相同（只加一个被认的拼法，不放松任何东西）。
                "--self-test",
                "--funding-xcheck", "--no-baseline",
                # 2026-10-28：C15 **硬档**开关（逐日真 count(*)，分钟级）—— 缺省只跑轻档
                "--full",
                # 2026-10-30（B3b）：**轻档**开关 —— 跳过 C2 唯一键（211s / 占本域 81%）。
                # 只由门禁的非全量档传；**必须登记在这里**，否则 fail-fast 会把它当未知参数拒掉
                # （实测：漏登记 ⇒ `bad_args: 未知参数 --no-uniq`，门禁那边表现为"1 秒跑完"）。
                "--no-uniq",
                # 2026-11-30（DEF-20261111-05）：**人工只跑若干 C 项**（`--only C17,C21`）与
                # **C17 本地台账注入**（`--c17-input <state 目录>`）—— 出单时 C17 在本地恒 SKIP，
                # 因为它只读 `ADATA_STATE_DIR` 下的 magic 台账；这两个开关让"本地能真跑 C17"，
                # 不改任何判据。**门禁不传** ⇒ 生产覆盖与口径不变。
                "--only", "--c17-input")
CMD = "加密质检"

#: 交易所只保留最近 30 天的那几张表（其"旧"不是缺陷）
RECENT_ONLY = ("open_interest", "long_short", "taker_ratio")

#: 🔴 **最新一天宽限（老板 2026-10-21 批准）** —— 判据只要求「**到 `今天 - 本值` 为止**」齐全。
#:
#: 为什么必须给：2026-10-20 老板定的节奏是「**小时链只落原始层**（c1 `--raw-only`，完全不碰
#: duckdb）+ **23:00 一次性入库**（`--phase cryptonight` 的 n1），AGENTS.md「定位」节里写死的
#: 代价就是「库里加密数据**当天最多落后 1 天**」。而改动前 C3/C7 的口径是「今天之前的每一天
#: 都齐 / 15m 落后 ≤3h」—— 与已批准的节奏**直接冲突** ⇒ 库里数据完全正常时判据也必然红
#: （红的是判据与节奏不一致，不是数据）。按 UTC 算：UTC 日 D 的 0~15 时之间，库里最新完整日
#: 只能是 D-2 ⇒ 只宽限 1 天仍会在这个时段误红，故取 **2**（= 落后 1 天 + 跨日那半天）。
#: ⚠️ 这**不是**放弃缺漏判定：`D-1`、`D` 之外的所有历史日仍逐日判红，缺口数照样进基线收敛检查。
LATEST_DAY_GRACE_DAYS = 2

#: 「源侧结构缺段」豁免账本（老板 2026-10-21 批准）—— 路径与结构见 `load_source_gaps()`。
SOURCE_GAP_LEDGER = Path(r"E:\A-data\_state\加密\源侧缺段.json")


def load_source_gaps(path=None) -> list:
    """读「源侧结构缺段」豁免账本 → `[{symbol, freqs, lo, hi, reason, evidence}]`。

    🔴 为什么要有这个账本（2026-10-21，老板批准后才加）：C3 的口径是"标的自身跨度内、
    `< 判据日` 的每一天都必须有该周期的行"。但**有些日子源侧本来就没有数据** ——
    实测 `TLMUSDT` 2023-03 整月：REST `/fapi/v1/klines` 返回 **0 根**，归档月度
    `TLMUSDT-1h-2023-03.zip` 全月只有 **36 根 1h**（交易所当时几乎无成交 / 历史被重上架切断）。
    这种段**补不出来**，硬判红就是"判据在要求不存在的数据"，只会训练人忽略告警。

    ⚠️ 三条防滥用红线（写死在代码里，不靠自觉）：
      ① 每条**必须**有非空 `reason` 与 `evidence`，否则 C3 直接判红
         （不许拿它当静音开关）；
      ② 只豁免**指定周期 × 指定日期区间**，不写 `freqs` 就一条都不豁；
      ③ 若豁免区间后来**真的有数据了**，C3 报 WARN 提示摘除（账本要跟着数据走）。
    """
    path = path or SOURCE_GAP_LEDGER
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return []
    except Exception as e:                                      # noqa: BLE001
        raise ValueError(f"源侧缺段账本无法解析：{path}：{e}") from e
    out = []
    for i, e in enumerate(data.get("entries") or []):
        bad = [k for k in ("symbol", "lo", "hi", "reason", "evidence") if not e.get(k)]
        if bad or not e.get("freqs"):
            raise ValueError(f"源侧缺段账本第 {i} 条缺字段 {bad or ['freqs']}（不许当静音开关）")
        out.append(e)
    return out


def gap_exempt(entries, symbol, freq, day) -> bool:
    """该 `(标的, 周期, 日)` 是否落在某条**已核实**的源侧缺段内（纯函数，自检可注入）。"""
    for e in entries or ():
        if e["symbol"] != symbol or freq not in (e.get("freqs") or ()):
            continue
        if str(e["lo"]) <= str(day) <= str(e["hi"]):
            return True
    return False


#: 水位滞后的容忍（小时）—— 按各表自身节奏给，不搞一刀切
LAG_LIMIT = {"kline": 3.0, "funding": 9.0, "open_interest": 3.0,
             "long_short": 3.0, "taker_ratio": 3.0,
             # kline 逐 freq 判据（2026-10-02 交付评估 B3/D4）：阈值按**更新节奏**给
             # （加密在日更里是每日一步 ⇒ 26h，与 `crypto status` 的缺省 cadence 同值），
             # 而不是按数据粒度给 3h —— 后者会在两次日更之间**必然误报**，
             # 长期误报会训练人忽略告警。
             "kline:1h": 26.0, "kline:1d": 26.0, "kline:1m@now": 26.0,
             # 🔴 4h/8h（2026-10-17 与"加进缺省集"同轮）：**必须给专属阈值** —— 缺省 3.0h
             # 对这两档**结构性不可满足**：库里最新一根是**进行中的桶**（4h 桶 UTC
             # 0/4/8/12/16/20；8h 桶 0/8/16），而它的 `ts` 是**桶起点** ⇒ 相对 1m 水位的
             # 滞后天然落在 (0, 桶长) 里，与数据新不新鲜无关。
             # 实测（2026-10-17 11:11 UTC，两档都新鲜到 08:00 = 物理上最新）：
             #   kline:4h = 3.18h、kline:8h = 3.18h ⇒ 双双越过 3.0h ⇒ **假红**；
             #   按桶算：4h 每桶最后 1h、8h 每桶最后 5h 必然如此（每天 25% / 62% 的时间）
             #   ⇒ 长期误报会训练人忽略告警 —— 正是上面 1h/1d 那条注释要避免的事。
             # 取值 = **2 × 桶长**（8.0 / 16.0）：下界必须 > 桶长（否则结构性误报），
             # ×2 留"整轮失败/跳过一次刷新"的余量；"停更半天"照样抓得住
             # （比 1h/1d 的 26h 严得多 —— 那个 26h 是"日更每日一步"时代的遗留值）。
             "kline:4h": 8.0, "kline:8h": 16.0}

# 🔴 **2026-10-21 老板批准：把上面"日更每日一步"的 26h 口径**推广到全部键**。
# 起因：数据入库从"每小时"改成"23:00 一次性"（见 `LATEST_DAY_GRACE_DAYS` 的注释），
# 于是**所有**数据集的水位天然落后 ≤1 天：`funding` 原来 9h、`open_interest`/`long_short`/
# `taker_ratio`/`kline:15m`/`kline:30m` 原来 3h ⇒ 库里完全正常时也天天空半天红。
# 现在统一按 **26h（= 1 天 + 2h 余量）**；比它更大才叫"停更"。
# ⚠️ 只放宽**阈值**，判据结构与"逐 freq 都要看"的覆盖不变 —— 真停更照样抓得住。
LAG_LIMIT_FOLLOW_DAILY = 26.0
for _k in ("kline", "funding", "open_interest", "long_short", "taker_ratio",
           "kline:15m", "kline:30m", "kline:4h", "kline:8h"):
    LAG_LIMIT[_k] = LAG_LIMIT_FOLLOW_DAILY
del _k


#: 「缺口在收敛」判据（Q10(c)）的**上一轮基线**存放处。
#: 为什么必须落盘：判据是"跨轮比较"，而每一轮质检都是**独立进程**（门禁 / 人工 / 日更后各跑一次）
#: ⇒ 基线放不进内存。落 `_state\质检\`（本仓既有的质检状态目录，与 `_state\判据\` 同族）。
BASELINE_PATH = Path(r"E:\A-data\_state\质检\加密C3缺口基线.json")

#: 缺口分档（Q12(a)）—— 三档的**修法完全不同**，所以必须分开报、分开判红：
#:   · NEVER  「从未尝试」：账本里**没有**这个 (标的,周期,日) 的行 ⇒ 压根没去取 ⇒ **覆盖问题**
#:            （修法：加轮转 / 加预算 —— 即日更的 Q9 水位轮转与 Q2 预算 350s）
#:   · BROKEN 「取了但缺」：账本 `ok` 而库里没有（或根数不足）⇒ 取了却丢了 ⇒ **丢条问题**
#:            （修法：查落地写库路径 —— `加密日更` 的 bulk_replace/verify_rows）
#:   · PENDING「已知未落全」：账本 `partial`/`fail` ⇒ 日更本来就会重取（只记 WARN）
NEVER, BROKEN, PENDING = "never", "broken", "pending"


def _as_date(v):
    """`date` / `datetime` / `'YYYY-MM-DD…'` → `date`（查账本用；账本键一律是 DATE）。"""
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, _date):
        return v
    return datetime.strptime(str(v)[:10], "%Y-%m-%d").date()


def gap_bucket(ledger_status) -> str:
    """**纯函数**：账本状态 → 缺口档位（Q12(a) 的核心）。

    ⚠️ 这是"拆成两个数"的**唯一**判据点：`None`（账本无此行）与 `'ok'`（取了）必须落到
    **不同的**档 —— 旧口径把两者合成一个「整天缺失（账本无据/ok）」，于是
    「从未尝试（覆盖问题）」与「取了但缺（丢条问题）」在报告里长得一样，
    而**修法完全不同**（加轮转/加预算 vs 查落地丢条）⇒ 判红也指不到该修哪儿。
    """
    if ledger_status in ("partial", "fail"):
        return PENDING
    if ledger_status == "ok":
        return BROKEN
    return NEVER          # None（账本无据）以及任何未知状态 —— 未知按"没取过"处理，且可见


def split_gaps(ledger: dict, items: list) -> dict:
    """**纯函数**：把缺口项按账本分档 ⇒ `{"never": [...], "broken": [...], "pending": [...]}`。

    `ledger` = `{(symbol, freq, date): status}`（`import_log` 的 kline 部分）；
    `items`  = `[(symbol, freq, day, …), …]`（`day` 允许 date/datetime/str；**元组原样保留**在结果里，
    调用方直接拿去做样例打印）。两个真缺口桶（never/broken）**不许互相算错** —— 自检有专门夹具。
    """
    out_b: dict = {NEVER: [], BROKEN: [], PENDING: []}
    for it in items:
        st = ledger.get((it[0], it[1], _as_date(it[2])))
        out_b[gap_bucket(st)].append(it)
    return out_b


def c3_status(miss_b: dict, bad_b: dict, *, d1_trunc: int = 0) -> str:
    """**纯函数**：C3 的判定（自检用 —— 保证"拆开后两个数都仍能让 C3 判红"）。

    FAIL 条件与拆分**前完全同口径**：`never`/`broken` 任一只桶非空（整天缺失或根数不足）即 FAIL
    —— 拆开变的只是**报数**，不是**松紧**。只有账本自认 partial/fail 的（pending）才降 WARN。
    """
    if (miss_b.get(NEVER) or miss_b.get(BROKEN)
            or bad_b.get(NEVER) or bad_b.get(BROKEN) or d1_trunc):
        return "FAIL"
    if miss_b.get(PENDING) or bad_b.get(PENDING):
        return "WARN"
    return "PASS"


def compare_baseline(cur: int, prev) -> tuple:
    """**纯函数**：Q10(c)「缺口在收敛」⇒ `(state, text)`，state ∈ `skip|pass|warn|fail`。

    判据（工单 §2 Q10(c)）：把"整天缺失"个数**与上一轮比**，**不降反升 ⇒ 判红**。
    ⚠️ 两个刻意选择，写在这里免得后人当成 bug 改掉：
      · `prev is None`（首轮无基线）⇒ **skip，绝不判红** —— 没有可比对象却说"缺口在扩大"就是编；
      · `cur == prev` ⇒ **warn 而不是 fail** —— "不降反升"抓的是**扩大**；持平判红会让
        "同一批缺口被反复质检"每次都红，而本仓对长期误报的定论是「训练人忽略告警」
        （见 `COVER_WARN_FRAC` 的注释）。若要求连"持平"也判红，把这一支改成 fail 即可（一行）。
    """
    if prev is None:
        return ("skip", "首轮无基线：本轮 整天缺失 %d 个（只写基线、不判红）" % cur)
    if cur > prev:
        return ("fail", "缺口**不降反升**：上一轮 %d → 本轮 %d（+%d）—— 补的速度赶不上新增"
                        "（先查 Q9 轮转/预算，再查是否新交易日整批没跑）" % (prev, cur, cur - prev))
    if cur < prev:
        return ("pass", "缺口在收敛：上一轮 %d → 本轮 %d（−%d）" % (prev, cur, prev - cur))
    return ("warn", "缺口持平：上一轮 %d → 本轮 %d（未收敛、也未扩大）" % (prev, cur))


def load_baseline(path=None) -> tuple:
    """读上一轮基线 ⇒ `(missing_total | None, note)`。

    任何异常（文件不存在 / JSON 坏 / 字段缺 / 类型不对）⇒ `(None, 说明)`：
    **宁可当"首轮无基线"（不判红），也不许把读失败伪装成"缺口在扩大"**；
    同时把原因写进 note，不让它静默。
    """
    p = Path(path or BASELINE_PATH)
    try:
        if not p.exists():
            return None, ""
        rec = json.loads(p.read_text(encoding="utf-8"))
        v = rec.get("missing_total")
        if not isinstance(v, int):
            return None, f"基线字段 missing_total 非整数（{v!r}）⇒ 按无基线处理"
        return v, ""
    except Exception as e:                                    # noqa: BLE001
        return None, f"基线不可读（{type(e).__name__}: {e}）⇒ 按无基线处理"


def save_baseline(rec: dict, path=None) -> str:
    """**原子写**基线（`.tmp` → `os.replace`，本仓硬约束 3）⇒ 返回错误串（空 = 成功）。

    写失败**不影响判定**（只在上层记一行说明）—— 质检的职责是判据，不是"必须写成功"。
    """
    p = Path(path or BASELINE_PATH)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(rec, f, ensure_ascii=False, indent=2, default=str)
        os.replace(tmp, p)
        return ""
    except Exception as e:                                    # noqa: BLE001
        return f"{type(e).__name__}: {e}"


def out(s: str) -> None:
    print(s, file=sys.stderr, flush=True)


def peak_rss_mb() -> int:
    """本进程**峰值**常驻内存（MB）。取不到 ⇒ -1（**不许**因为量不到就把质检打挂）。

    🔴 2026-10-25（DEF-20261025-01 第 5 条）：病是"随机内存峰值"，而旧 `--json` 只有
    `elapsed_s` —— **变慢/将 OOM 在机器接口上不可见**，只能靠人翻日志里的 `7.4 GiB/7.4 GiB used`。
    故 envelope 里补 `peak_rss_mb` / `wall_ms`，让"这次离红线还有多远"可被脚本读。
    ⚠️ 不引第三方依赖（本机有 psutil，但那不是本仓的运行前提）：
    Windows 走 `GetProcessMemoryInfo`（`PeakWorkingSetSize`），POSIX 走 `getrusage`。
    ⚠️ 坑（2026-10-25 实测）：直接 `ctypes.windll.psapi.GetProcessMemoryInfo(
    ctypes.windll.kernel32.GetCurrentProcess(), …)` **返回 0** —— 缺省 restype 是 `c_int`
    （32 位）⇒ 64 位进程句柄被截断。正解：声明 `argtypes/restype`，并直接传
    **伪句柄 `(HANDLE)-1`**（`GetCurrentProcess()` 的返回值本来就是它）；`psapi.dll` 在
    新系统上可能只暴露 `K32GetProcessMemoryInfo`（在 kernel32 里），两条都试。
    """
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            class _PMC(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD),
                            ("PageFaultCount", wintypes.DWORD),
                            ("PeakWorkingSetSize", ctypes.c_size_t),
                            ("WorkingSetSize", ctypes.c_size_t),
                            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                            ("PagefileUsage", ctypes.c_size_t),
                            ("PeakPagefileUsage", ctypes.c_size_t)]

            fn = getattr(ctypes.windll.kernel32, "K32GetProcessMemoryInfo", None)
            if fn is None:
                fn = ctypes.windll.psapi.GetProcessMemoryInfo
            fn.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD]
            fn.restype = wintypes.BOOL
            pmc = _PMC()
            pmc.cb = ctypes.sizeof(pmc)
            if not fn(ctypes.c_void_p(-1), ctypes.byref(pmc), pmc.cb):
                return -1
            return int(pmc.PeakWorkingSetSize // (1024 * 1024))
        import resource                                     # noqa: PLC0415
        return int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024)
    except Exception:                                        # noqa: BLE001
        return -1


def connect():
    import duckdb
    con = duckdb.connect()
    con.execute("SET threads=4")
    # 🔴 2026-10-21：4GB → **8GB**（实测 OOM：`c2_unique` 的 `count(DISTINCT symbol,freq,ts)` 在
    # kline 涨到 1,600 万行 1m + 全库后，4GB 上限下抛
    # `OutOfMemory Error: failed to allocate 128 KiB (2.8 GiB/3.7 GiB used)`）。
    # 8GB 仍远低于内存红线（本机 31.9GB × 85% ≈ 27GB），且配 `preserve_insertion_order=false`
    # 让大聚合少占一份缓冲。判据不变，只是别让判据自己先被内存打死。
    # 🔴 **2026-10-25 回落到 4GB（DEF-20261025-01）**：那次抬到 8GB 是拿"内存上限"当补丁用，
    # 而 10-24 夜间 1m 档涨到 **7.07 亿行（kline 全量 9.35 亿行）** 后 8GB 也不够 ——
    # 实测**同一份代码在 8GB 上限下照样抛 `7.4 GiB/7.4 GiB used` 的 OOM**（04:08 门禁档即此形态）。
    # 病因是"单个算子的哈希状态与全表同阶"（C2 的整表 DISTINCT、C3 的 391.9 万行 fetchall），
    # 不是上限太低 ⇒ 本轮把算法改成**分块/单趟台账**（见 c2_unique / c3_minute_continuity），
    # 上限随之回到 AGENTS.md 的「脚本 4GB 级」。4GB 也是**可证伪的护栏**：
    # 谁再把某个判据写成"全表一个哈希表"，它会当场 OOM 而不是慢慢吃掉 7.4GB 把夜里门禁拖死。
    # 🔴 **`'4GB'` 实际是 3.7 GiB，不是 4 GiB**（2026-11-10 实测，别按 4 GiB 算余量）：
    #    DuckDB 的 `GB` = **十进制 10⁹** ⇒ 4 GB = 4,000,000,000 B = **3.725 GiB**；
    #    `SELECT current_setting('memory_limit')` 回读 `3.7 GiB`，而 OOM 报文的
    #    `(3.1 GiB/3.7 GiB used)` 的**分母就是它**（要 4.0 GiB 得写 `'4GiB'`）。
    #    这 7% 的落差正是 10-25 那次"按 4GB 估余量、结果贴脸"的原因之一。
    con.execute("SET memory_limit='4GB'")
    con.execute("SET preserve_insertion_order=false")
    con.execute("SET temp_directory='E:/A-data/_tmp/duck_spill'")
    con.execute("SET autoinstall_known_extensions=false")
    con.execute("SET autoload_known_extensions=false")
    lake_attach(con, "crypto", ro=True, use=True)
    return con


class Report:
    def __init__(self):
        self.checks: list[dict] = []
        #: 逐步骤墙钟（毫秒）—— 2026-10-25 加：C1~C10 各自吃多少时间必须可读
        #: （本次灯的病因就是"没人知道哪一项吃了 320s 里的哪一段"）
        self.step_ms: dict = {}
        #: `--only C17,C21` 的过滤集（2026-11-30，DEF-20261111-05）：空集 = 跑全部。
        #: 只影响 `step()` 派发的 C 项；**门禁/日更调用方不传** ⇒ 生产覆盖不减。
        self.only: set[str] = set()

    def step(self, label: str, fn, *a, cid: str = "", cname: str = "", **kw):
        """跑一步并记账（`--json` 的 `data.step_ms`）；**这一步炸了 ⇒ 记 FAIL，不让整轮崩**。

        🔴 2026-10-25（DEF-20261025-01，**变严不是放宽**）：本轮之前，某个 C 项抛异常
        （典型就是 `OutOfMemory Error`）会让**整个进程崩掉** —— 门禁那一格既不是 PASS 也不是
        FAIL，而是**没有结论**。缺陷单把这件事列成第一号危害（"崩 ≠ 红"：红=有判据结论、
        崩=没有结论，跨天就变成"昨晚没结论"）。
        现在：哪一项没跑完就**当场给这一项记 FAIL 并写上原因**，其余判据照常跑完 —
        `fail-closed`（跑不完就不是通过），且信封与退出码仍然可用。
        ⚠️ 这只是把"崩溃"翻译成"红"，**没有把任何一项的通过条件放松**。
        """
        # 🔴 2026-12-02（Cleaner B，实测踩到）：**必须大小写不敏感** —— `--only` 的入参
        #    在 `main()` 里被 `.upper()` 归一（`C4b` → `C4B`），而本文件的 cid 是**混合大小写**
        #    （`C4b` / `C18c` / `C20b` / `C15b`）。旧写法 `cid not in self.only` ⇒ 这三类 ID
        #    **永远匹配不上、静默不跑**，而结论行照样打 `PASS`（`--only C4b` 实测跑了 C1/C9
        #    却一条 C4b 都没有）= 假绿通道。与 C22 那条"判据存在而看不见"同族。
        if self.only and cid and cid.upper() not in self.only:
            return None                 # `--only` 只是"人工只跑这几项"，不是放宽任何判据
        t = time.perf_counter()
        try:
            return fn(*a, **kw)
        except Exception as e:                                # noqa: BLE001
            self.add(cid or label, cname or label, "FAIL",
                     f"判据未跑完（fail-closed，跑不完 ≠ 通过）：{type(e).__name__}: "
                     f"{str(e).splitlines()[0][:200]}")
            return None
        finally:
            self.step_ms[label] = int((time.perf_counter() - t) * 1000)

    def add(self, cid: str, name: str, status: str, detail: str = "",
            extra: dict | None = None) -> None:
        """登记一条判据结论。

        `extra`（2026-11-10 加，B 轮 C10 归因列）：**结构化附注**，只出现在 `--json` 的
        `checks[]` 里（人读输出不变）。用途 = 「同一句话里既有可愈也有不可愈的量」时
        让消费方拿到**可算的数**（如 C10 的 `source_absent` / `pending`），
        而不是去正则抠 detail。缺省 `None` ⇒ 信封里没有这个键（向后兼容）。
        """
        row = {"id": cid, "name": name, "status": status, "detail": detail}
        if extra:
            row["extra"] = extra
        self.checks.append(row)
        mark = {"PASS": "✓", "WARN": "⚠", "FAIL": "✗", "SKIP": "·"}.get(status, "?")
        out(f"  {mark} {cid} {name}" + (f" —— {detail}" if detail else ""))

    @property
    def failed(self) -> int:
        return sum(1 for c in self.checks if c["status"] == "FAIL")

    @property
    def warned(self) -> int:
        return sum(1 for c in self.checks if c["status"] == "WARN")

    @property
    def verdict(self) -> str:
        if self.failed:
            return "FAIL"
        return "WARN" if self.warned else "PASS"


def only_missing(rep) -> list:
    """`--only` 请求过、却**一条结论都没产出**的 ID（大小写归一后比较）；空集 = 全产出。

    🔴 为什么必须有（2026-12-02，Cleaner B 实测）：`--only C4b` 在修复前跑出的报告里
    **没有 C4b**，结论却是 `PASS（FAIL 0 / WARN 0 / SKIP 1）` —— 人工只跑一项、那一项没跑，
    却拿到绿灯，是最典型的假绿。⇒ 缺项一律当 `bad_args`（`rc=2`）处理并在结论行点名。
    """
    return sorted(getattr(rep, "only", set()) - {str(c["id"]).upper() for c in rep.checks})


def q1(con, sql, params=None):
    return con.execute(sql, params or []).fetchone()


# ---------------------------------------------------------------- C1 表齐备

def c1_tables(con, rep: Report) -> None:
    # 🔴 2026-10-05 review：fingerprint_log（2026-10-04 新增的内容指纹账本）原先不在表齐备判据里
    # 🔴 **B9（2026-11-10）：C1 从 8 张补到 11 张**（加密域重构 PLAN §4 B9 / §3.2 S6 / 已知缺口 R-2）：
    #    `metrics_5m`（2026-10-19 加）/ `daily_universe` / `funding_effective`（2026-10-28 P4 切库时加）
    #    长期**不在 C1 的 `want` 里** ⇒ 新表可以坏着而全绿。补进来 = **判据变严**（不是放宽）。
    #    同时新增 **C18**（`c18_v2_tables`）判这三张表的唯一键 / 逐日覆盖 / `period_h` 合法集。
    want = ["kline", "funding", "open_interest", "long_short", "taker_ratio",
            "symbol_meta", "import_log", "fingerprint_log",
            "metrics_5m", "daily_universe", "funding_effective"]
    have = {r[0] for r in con.execute(
        "SELECT table_name FROM information_schema.tables").fetchall()}
    missing = [t for t in want if t not in have]
    if missing:
        rep.add("C1", "表齐备与非空", "FAIL", f"缺表 {missing}（先跑 落地\\加密日更.py）")
        return
    empty = []
    for t in want:
        n = q1(con, f"SELECT count(*) FROM {t}")[0]
        if n == 0:
            empty.append(t)
    if empty:
        # 🔴 **空表判 FAIL，不判 WARN**（2026-10-02 全项目审查 TE-03 修）：
        # C1 的判据名就是"表齐备**与非空**" —— 表在但一行没有，与"没落地"没有区别，
        # 而 WARN 在门禁里**不使整体 rc≠0** ⇒ 整段数据缺失时门禁照样全绿。
        # 区分"尚未落地该数据集"是调用方的事；质检只该报事实：**这里没有数据**。
        rep.add("C1", "表齐备与非空", "FAIL",
                f"空表 {empty} —— 表在但零行（先跑 落地\\加密日更.py 落该数据集）")
    else:
        rep.add("C1", "表齐备与非空", "PASS", f"{len(want)} 张表均有数据")


# ---------------------------------------------------------------- C18 三张 v2 表（B9，2026-11-10）

#: 2026-10-28 P4 切库后实库 = 11 张，而 C1 的 `want` 长期写死 8 张（`metrics_5m` /
#: `daily_universe` / `funding_effective` 三张**不在判据里**）⇒ 新表可以坏着而全绿
#: （加密域重构 PLAN §3.2 **S6** / 已知缺口 R-2）。B9 把三张补进 C1，并加本判据。
#: 口径：(表, 唯一键列, 时间列, 说明)。
C18_TABLES = (
    ("metrics_5m", ("symbol", "period", "ts"), "ts", "5m 统计族（归档 daily/metrics）"),
    ("daily_universe", ("trade_date", "symbol"), "trade_date", "逐日标的宇宙（PIT 池）"),
    ("funding_effective", ("symbol", "funding_time"), "funding_time", "资金费生效行（带 period_h）"),
)

#: `funding_effective.period_h` 的**合法集合**（真实结算周期）。
#: 2026-11-10 实测分布：1h 73,164 / 2h 559 / 4h 1,386,870 / 8h 771,466 / 24h 310 / NULL 588
#: ⇒ 出现集合外的值（例 `3`）说明周期真值写错了 ⇒ **资金费收付次数就错了**，必须判红。
#: `12` 也在集合里：交易所历史上个别标的用过 12h（保守留档，不放宽"非整小时"的判定）。
PERIOD_H_LEGAL = (1, 2, 4, 8, 12, 24, None)

#: 逐日覆盖窗口（相对**该表自己的最新一天**，不是相对今天）——本判据**不判新鲜度**：
#: "表整体落后"是 C7/C11/C12 的事，这里只看"窗口内有没有某天整片空/只剩几只"。
C18_DAYS = 14
#: 窗口内单日符号数下限 = 窗口内**中位数 × 50%**（相对自身水平，避免把 529 只写死成阈值）
C18_MIN_RATIO = 0.5


def c18_v2_tables(con, rep: Report, *, check_uniq: bool = True,
                  obs: list | None = None) -> None:
    """C18：三张 v2 新表（`metrics_5m` / `daily_universe` / `funding_effective`）的结构与覆盖。

    四件事，各自能红：

    - **C18a 唯一键**（`--no-uniq` 轻档跳过并记 **SKIP**，与 C2 同口径 —— "没验"不许记成 PASS）：
      逐表 `GROUP BY 唯一键 HAVING count(*)>1`，非 0 ⇒ FAIL 并点名首例。
    - **C18b 逐日覆盖**：以该表**自己的最新一天**为右端取 `C18_DAYS` 天，逐日 `count(DISTINCT symbol)`
      必须 ≥ 窗口中位数 × `C18_MIN_RATIO`；某天塌到几只 ⇒ FAIL 并点名日期。
      ⚠️ **不判新鲜度**（整体落后不归本条；那是 C7/C11/C12 的活），否则每天都会假红一次。
      🆕 **2026-11-10（C18e）**：`obs` 非 None 时，把本段**已经算出来的扫描事实**（窗口跨度 / 中位 /
      下限 / 塌方日 / **日期空洞**）抄进 `obs`，供 `c18e_ledger` 登记成台账。
      ⚠️ 这一步**只记账、不参与判定** —— 本段的窗口、中位、50% 口径**一个字没改**（判据仍是本段下文）。
    - **C18c `period_h` 合法集**：值必须 ∈ `{1,2,4,8,12,24,NULL}`，否则 FAIL
      （周期真值错 ⇒ 资金费收付次数错，属"静默改数"那一类）。
      「同符号多档」（周期切换，2026-11-10 实测 420 只）**只报不判** —— 那是交易所行为。
    - **C18d 表缺失 ⇒ FAIL**（C1 已判齐备，这里独立再判一次：让 C18 自己能说清缺哪张，
      而不是"因为 C1 红了所以 C18 没结论"）。
    """
    have = {r[0] for r in con.execute(
        "SELECT table_name FROM information_schema.tables").fetchall()}
    missing = [t for t, *_ in C18_TABLES if t not in have]
    if missing:
        rep.add("C18", "v2 新表（3 张）", "FAIL",
                f"缺表 {missing} —— 这三张是 2026-10-28 P4 切库后的在役表（C1 的 want 已含它们）")
        return
    rep.add("C18", "v2 新表（3 张）", "PASS",
            f"三张表齐备：{', '.join(t for t, *_ in C18_TABLES)}")

    # ── C18a 唯一键
    if not check_uniq:
        rep.add("C18a", "v2 新表唯一键", "SKIP",
                "轻档跳过（--no-uniq）—— 全量档会真跑；别把 SKIP 当 PASS")
    else:
        bad = []
        detail = []
        for t, keys, _tcol, _why in C18_TABLES:
            k = ", ".join(keys)
            n = q1(con, f"SELECT count(*) FROM (SELECT {k}, count(*) c FROM {t} "
                        f"GROUP BY {k} HAVING count(*)>1)")[0]
            detail.append(f"{t} {n}")
            if n:
                sample = con.execute(
                    f"SELECT {k} FROM {t} GROUP BY {k} HAVING count(*)>1 LIMIT 3").fetchall()
                bad.append(f"{t} 重复 {n} 组（首例 {sample[0] if sample else '?'}）")
        if bad:
            rep.add("C18a", "v2 新表唯一键", "FAIL", "；".join(bad))
        else:
            rep.add("C18a", "v2 新表唯一键", "PASS",
                    "三表唯一键无重复（" + " / ".join(detail) + "）")

    # ── C18b 逐日覆盖（相对该表自己的最新一天）
    bad = []
    detail = []
    for t, _keys, tcol, _why in C18_TABLES:
        rows = con.execute(
            f"SELECT CAST({tcol} AS DATE) d, count(DISTINCT symbol) ns FROM {t} "
            f"GROUP BY 1 ORDER BY 1 DESC LIMIT {C18_DAYS}").fetchall()
        # 🆕 2026-11-10（C18e）：把这一次扫描的**事实**抄给台账 —— 含 C18b 自己看不见的「日期空洞」
        #    （它只 GROUP BY 有行的日子 ⇒ 整天没行的那天在它眼里不存在，2026-10-22 就这么漏的）。
        #    ⚠️ 只记账，**不参与判定**：下面的窗口/中位/50% 口径一个字没改。
        if obs is not None:
            obs.append(dict(c18e_scan(rows, days=C18_DAYS), table=t))
        if not rows:
            bad.append(f"{t} 窗口内一行都没有")
            continue
        ns = sorted(int(r[1] or 0) for r in rows)
        med = ns[len(ns) // 2]
        floor = int(med * C18_MIN_RATIO)
        thin = [(str(r[0]), int(r[1] or 0)) for r in rows if int(r[1] or 0) < max(floor, 1)]
        detail.append(f"{t} {len(rows)} 天（{rows[-1][0]}~{rows[0][0]}）中位 {med} 只/天")
        if thin:
            bad.append(f"{t} 有 {len(thin)} 天符号数 < 中位×50%（{floor} 只）：{thin[:3]}")
    if bad:
        rep.add("C18b", "v2 新表逐日覆盖", "FAIL", "；".join(bad) + "｜" + "；".join(detail))
    else:
        rep.add("C18b", "v2 新表逐日覆盖", "PASS",
                f"最近 {C18_DAYS} 天无塌方（相对各表自身水平，**不判新鲜度**）："
                + "；".join(detail))

    # ── C18c period_h 合法集
    rows = con.execute("SELECT period_h, count(*) n FROM funding_effective "
                       "GROUP BY 1 ORDER BY 1").fetchall()
    illegal = [(p, int(n)) for p, n in rows if p not in PERIOD_H_LEGAL]
    dist = " / ".join(f"{p}:{int(n)}" for p, n in rows)
    if illegal:
        rep.add("C18c", "period_h 合法集", "FAIL",
                f"非法周期 {illegal}（合法集 {PERIOD_H_LEGAL}）—— 周期真值错 ⇒ 资金费收付次数错；"
                f"全量分布 {dist}")
    else:
        multi = q1(con, "SELECT count(*) FROM (SELECT symbol FROM funding_effective "
                        "WHERE period_h IS NOT NULL GROUP BY 1 "
                        "HAVING count(DISTINCT period_h)>1)")[0]
        rep.add("C18c", "period_h 合法集", "PASS",
                f"全部落在 {PERIOD_H_LEGAL}（{dist}）；同符号多档（周期切换）{multi} 只"
                f" = 交易所行为，只报不判")


# ---------------------------------------------------------------- C18e 历史薄日台账（2026-11-10）
#
# 由来（本单 = 判据**假绿**口子，改法是**变严**）：C18b 是 **14 天滚动窗**（右端 = 该表自己
# 最新一天），塌方日只在它还留在窗内时报出；**滑出窗口后那盏红就自己消失** ⇒ 缺口被遗忘。
# 现场（2026-11-10 实测，`crypto-qc-oom-1110` 回传 + 本轮复核）：
#   · `metrics_5m` 的 2026-10-19/20/21/23/24 = 300/300/347/169/189 只（窗内中位 524 ⇒ 下限 262）；
#   · **2026-10-22 整天没有任何 `metrics` 分片**（库里那天一行都没有）；
#   · 该表窗口 = 2026-10-26~11-08 ⇒ 这 6 天**全部在窗口左端之外**，C18b 对它们永久失明。
#
# 本判据不是新的"数据判据"，而是**记忆**：把"曾红过的日子"登记成台账，并**逐轮复检**。
# 三条口径，各自可证伪（自检 `_selftest_c18e_cases` ⓵~⓼ 钉住）：
#   ① **只增不删**：C18b 在窗内抓到的塌方日（origin=`live`）与首建台账时的回扫日
#      （origin=`bootstrap`）都写进台账；**没有任何自动删条目的代码路径** —— 删了就回到遗忘。
#   ② **按每条自己的冻结 target 复检**：`ns >= target` 记 `healed`（留档，报"已修复 N 条"），
#      否则 `open`（**仍报**）—— **与它还在不在窗内无关**，这就是本单要堵的那道口子。
#      `target` = 该条目**登记时冻结**的线：`thin`/`missing` ⇒ 判据线（中位×50%）；
#      `under`（偏薄）⇒ 中位×90%。
#   ③ **判定分级**（`kind` 决定"算不算判据"）：
#      · `thin` / `missing`（**判据线以下**）open：origin=`live` ⇒ **FAIL**；只剩 `bootstrap` ⇒
#        **WARN + 结论行显式报条数**；一条都没有 ⇒ PASS。
#      · `under`（**偏薄**，判据线以上、中位×90% 以下，如 10-19/20/21 = 57%~66%）⇒ **只登记、报条数、
#        不判定** —— 把 90% 也做成判红/判 WARN 等于**偷偷把判据线从 50% 抬到 90%**，那是老板该拍板
#        的口径，不该由一个质检脚本顺手改（自检 ⓼ 钉住这个分界）。
#
# ⚠️ 为什么历史遗留（bootstrap）不直接判红（写死理由，免得后人当成漏洞）：这 6 天**原始层当天
#   就只有那么少**（`raw\crypto\2026-10-20\*.metrics.gz` = 300 个分片、`2026-10-22` **一个都没有**，
#   2026-11-10 实测）⇒ 从原始层**补不出来**，要修只能回源重取。把它们判红会让**整个加密域每天
#   恒红**（本仓对长期误报的定论是"训练人忽略告警"，见 `COVER_WARN_FRAC` 注释）。要改成判红
#   **只要改一行**：`C18E_HIST_OPEN_STATUS = "FAIL"`（自检 ⓸ 钉住 WARN；改常量它当场变红 ⇒
#   不是静默开关）。升格路径也不必改代码：某天若被 C18b 在窗内亲手抓到，origin 自动升为 `live` ⇒ 判红。

#: 台账落点（与 C3 缺口基线同目录、同族命名；**唯一真源**，别在别处再写一份）。
C18E_LEDGER = BASELINE_PATH.with_name("加密C18b薄日台账.json")

#: 首建台账时**向前回扫**多少天（= 2× C18b 窗口）。
#: 为什么必须回扫：台账当天才建，只看窗内一定"假绿" —— 窗口左端之外已经躺着的薄日子没人登记
#: （现场就是 10-19~10-24）。为什么只回扫 2× 而不是"全历史"：`daily_universe` / `funding_effective`
#: 有 2,600+ 天历史，而标的数**单调增长**（全历史中位 126 只 vs 现在 528 只）⇒ 拿"相对自身中位×50%"
#: 去量 2019 年，会把整片历史判成塌方（那不是缺陷，是宇宙在长大）。自检 ⓻ 钉住"回扫有边界"。
C18E_BOOTSTRAP_DAYS = 2 * C18_DAYS

#: 历史遗留（origin=`bootstrap`）仍有 open 条目时的判据状态。改 `"FAIL"` = 连历史遗留也判红。
C18E_HIST_OPEN_STATUS = "WARN"

#: 🔴 **登记线（比判据线更严）** = 窗口中位 × 90%：`floor <= ns < med×0.9` 的日子登记为
#: `kind="under"`（**偏薄**），但**不判红、也不判 WARN** —— 只`报条数`。
#:
#: 为什么需要它（2026-11-10 实测驱动）：老板点名的 6 个薄日里，**10-19/20/21 是 300/300/347 只**
#: （= 中位 524 的 57%/57%/66%），**按判据线（50% = 262 只）它们不算薄** ⇒ 只按判据线登记，
#: 台账第一天就会漏掉 3 天（老板的原话："首次建立台账时要把当前窗口外已知的薄日子一并登记进去，
#: 否则新机制第一天就是假绿"）。而 523 vs 524 这种 0.2% 的日间抖动**不许**被登记 ⇒ 必须有条线。
#:
#: ⚠️ 为什么**只登记不判**：把 90% 也做成判红/判 WARN，等于**偷偷把 C18b 的判据线从 50% 抬到 90%**
#: —— 那是"改判据口径"，属于老板拍板的事，不该由一个质检脚本顺手改。所以这里只管"记住"，
#: 判定仍严格按 `C18_MIN_RATIO`（50%）。自检 ⓼ 钉住这个分界（偏薄 ⇒ PASS + 报数）。
C18E_UNDER_RATIO = 0.9

#: 登记口径的**版本串**（写进台账）。改了上面任何一条登记规则就必须改它 —— 台账里存的版本与
#: 当前不一致时会**自动重跑首建回扫**（把新口径能看见的日子补登进来，旧条目按 `c18e_merge`
#: 只增不删地保留）。没有它，口径一改，旧台账就永远停在旧口径上（"机制改了、记忆没跟上"）。
C18E_CRITERION = (f"c18b-window={C18_DAYS}d; thin<med*{C18_MIN_RATIO}; "
                  f"under<med*{C18E_UNDER_RATIO}; bootstrap={C18E_BOOTSTRAP_DAYS}d; +date-holes")

#: 表 → 原始层 dataset 名（**只用来把"原始层当天有几个分片"写进台账**，让下一个人不用重复调研；
#: `daily_universe` 是派生表、没有对应原始 dataset ⇒ None。不参与判定，读不到也不判红）。
C18E_RAW_DATASET = {"metrics_5m": "metrics", "daily_universe": None,
                    "funding_effective": "funding"}


def c18e_scan(rows, *, days: int = C18_DAYS, min_ratio: float = C18_MIN_RATIO,
              under_ratio: float = C18E_UNDER_RATIO) -> dict:
    """**纯函数**：`[(day, ns)]` → 一次窗口扫描的结论（C18b 同口径 **+ 偏薄 + 日期空洞**）。

    与 C18b 的 C18b 段**逐条同源**：同一对常量、同样 `len(ns)//2` 取中位、同样 `max(floor, 1)`
    下限、同样"取最近 `days` 个**有行的日子**"。多出来的只有三件事：
      · **`thin`**：ns < `floor`（判据线 = 中位×`C18_MIN_RATIO`）—— 这是 C18b 会判红的那一档；
      · **`under`**：`floor <= ns < 中位×under_ratio`（偏薄）—— **只登记、不判定**（见 `C18E_UNDER_RATIO`）；
      · **`missing`**：**日期空洞** —— C18b 只 `GROUP BY` 有行的日子，**整天没有行的那天在它眼里
        不存在**（2026-10-22 就是这么漏掉的）。只统计 `lo~hi` **之间**；`hi` 之后属"表整体落后"
        （C7/C11/C12 的事，C18 不判新鲜度）。

    返回 `{"days", "span": (lo, hi), "median", "floor", "under_floor", "thin", "under", "missing"}`
    （day 一律 `datetime.date`；空输入全 0/空）。
    """
    rows = sorted((_as_date(d), int(n or 0)) for d, n in rows)
    if not rows:
        return {"days": 0, "span": (None, None), "median": 0, "floor": 0, "under_floor": 0,
                "thin": [], "under": [], "missing": []}
    rows = rows[-int(days):]
    ns = sorted(n for _, n in rows)
    med = ns[len(ns) // 2]
    floor = int(med * min_ratio)
    under_floor = int(med * under_ratio)
    thin = [(d, n) for d, n in rows if n < max(floor, 1)]
    under = [(d, n) for d, n in rows if max(floor, 1) <= n < max(under_floor, 1)]
    seen = {d for d, _ in rows}
    lo, hi = min(seen), max(seen)
    missing: list = []
    cur = lo
    while cur <= hi:
        if cur not in seen:
            missing.append(cur)
        cur += timedelta(days=1)
    return {"days": len(rows), "span": (lo, hi), "median": med, "floor": floor,
            "under_floor": under_floor, "thin": thin, "under": under, "missing": missing}


def c18e_merge(old, new) -> list:
    """**纯函数**：台账条目合并 —— **只增不删**，且"第一次红"的历史字段不许被覆盖。

    键 = `(table, day)`。已存在 ⇒ 保留 `origin` / `detected_at` / `detected_ns` / `median` /
    `floor` / `first_seen`（"什么时候第一次红、当时几只"是证据），只推进 `last_seen`；
    不存在 ⇒ 追加。origin 冲突（同一天既被首建回扫登记、又被 C18b 在窗内抓到）⇒ **升格为 `live`**
    （严重的一侧赢，判定随之从 WARN 升到 FAIL）。

    ⚠️ 这里**故意没有删除分支**：自动删条目 = 回到"缺口被遗忘"，那正是本判据要堵的东西。
    条目要消掉只能靠"复检 healed"（留档）或**人**改台账文件。
    """
    merged: dict = {}
    for e in old:
        merged[(str(e["table"]), _as_date(e["day"]))] = dict(e)
    for e in new:
        k = (str(e["table"]), _as_date(e["day"]))
        cur = merged.get(k)
        if cur is None:
            merged[k] = dict(e, first_seen=e.get("first_seen") or e.get("detected_at") or "")
            continue
        cur["last_seen"] = e.get("last_seen") or e.get("detected_at") or cur.get("last_seen", "")
        if cur.get("origin") != "live" and e.get("origin") == "live":
            cur["origin"] = "live"
            for f in ("detected_at", "detected_ns", "median", "floor", "under_floor",
                      "kind", "target", "window"):
                if e.get(f) is not None:
                    cur[f] = e[f]
            cur.pop("raw", None)
    return [merged[k] for k in sorted(merged)]


def c18e_load(path=None) -> tuple:
    """读台账 ⇒ `(rec | None, err)`：**文件不存在 = 首建 `(None, "")`；坏文件 = 错误串 ⇒ 判红**。

    🔴 与 C3 基线（`load_baseline`：读失败按"首轮无基线"处理、**不判红**）**故意不同**：
    基线只是"跟上一轮比"的参照物，缺了照样能判；**台账是记忆本身** —— 读不出来就等于"什么都
    没登记过"，若照基线那样静默跳过，坏掉的台账会让本判据**永久假绿**。⇒ fail-closed。
    """
    p = Path(path or C18E_LEDGER)
    try:
        if not p.exists():
            return None, ""
        rec = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:                                    # noqa: BLE001
        return None, f"台账不可读（{type(e).__name__}: {e}）：{p}"
    if not isinstance(rec, dict) or not isinstance(rec.get("entries"), list):
        return None, f"台账结构不对（缺 entries 列表）：{p}"
    bad = []
    for i, e in enumerate(rec["entries"]):
        miss = [k for k in ("table", "day", "kind", "origin", "floor")
                if not isinstance(e, dict) or e.get(k) is None]
        if miss:
            bad.append(f"第 {i} 条缺 {miss}")
    if bad:
        return None, f"台账条目不合规（{bad[:3]}）：{p}"
    return rec, ""


def c18e_raw_probe(table: str, day) -> dict | None:
    """原始层佐证：`raw\\crypto\\<day>\\*.{dataset}.gz` 有几个分片 / 几个标的。

    只写事实、**不参与判定**（读不到就记 `error`，绝不因此判红 —— 对账是 C12 的活）。
    目的：让台账自己说明"这条是**源侧**薄/缺、不是落库丢条"，省掉下一个人一次调研。
    """
    ds = C18E_RAW_DATASET.get(str(table))
    if not ds:
        return None
    d = _as_date(day)
    p = _RAW_ROOT / "crypto" / d.isoformat()
    try:
        if not p.is_dir():
            return {"dataset": ds, "day_dir": str(p), "day_dir_missing": True,
                    "files": 0, "symbols": 0}
        files, syms = 0, set()
        for f in p.glob(f"*.{ds}.gz"):
            files += 1
            syms.add(f.name.split(".")[0])
        return {"dataset": ds, "day_dir": str(p), "files": files, "symbols": len(syms)}
    except Exception as e:                                    # noqa: BLE001
        return {"dataset": ds, "day_dir": str(p), "error": f"{type(e).__name__}: {e}"}


def c18e_recheck(con, entries) -> dict:
    """把台账条目**按当下库内容重新量** ⇒ `{(table, day): ns | None}`（None = 那天一行都没有）。

    按表分组、每表一次 `IN (...)`：条目最多几百条 ⇒ 3 次小查询（实测 < 0.1s）。
    表缺失 / 查询失败 ⇒ 该表的条目**保持 None**（= 仍未修复，宁可报红也不许当成修好）。
    """
    want: dict = defaultdict(set)
    for e in entries:
        want[str(e["table"])].add(_as_date(e["day"]))
    tcol = {t: c for t, _k, c, _w in C18_TABLES}
    got: dict = {}
    for t, days in want.items():
        col = tcol.get(str(t))
        if not col:
            continue
        lst = sorted(days)
        ph = ",".join("?" * len(lst))
        try:
            rows = con.execute(
                f"SELECT CAST({col} AS DATE) d, count(DISTINCT symbol) ns FROM {t} "
                f"WHERE CAST({col} AS DATE) IN ({ph}) GROUP BY 1", lst).fetchall()
        except Exception:                                     # noqa: BLE001
            continue
        for d, n in rows:
            got[(str(t), _as_date(d))] = int(n or 0)
    return got


def _c18e_day_txt(e) -> str:
    """台账条目 → 人读片段：`metrics_5m 2026-10-23(169 只)` / `metrics_5m 2026-10-22(缺日)`。"""
    ns = e.get("last_ns")
    tail = "·偏薄" if e.get("kind") == "under" else ""
    if e.get("kind") == "missing" and ns is None:
        return f"{e.get('table')} {e.get('day')}(缺日)"
    return f"{e.get('table')} {e.get('day')}({'?' if ns is None else int(ns)} 只{tail})"


def c18e_ledger(con, rep: Report, *, obs: list | None = None, write: bool = True,
                path=None) -> None:
    """C18e：把"曾红过的日子"登记成台账并**逐轮复检**（C18b 滑窗遗忘的补口）。

    `obs` = C18b 本轮在窗内看到的扫描事实（`c18e_scan` 的结果 + `table`）。**首建台账**时
    （文件不存在）**无视窗口、回扫 `C18E_BOOTSTRAP_DAYS` 天** —— 否则新机制第一天就是假绿。
    `write=False`（`--no-baseline`）⇒ 只读复检、不落盘，判词里写"本次未写"（不许静默）。
    """
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    # 🔴 落点必须**在这里定一次**再分别传下去（2026-11-10 实测踩过）：`c18e_load()` 的缺省落点是
    # `C18E_LEDGER`，而 `save_baseline()` 的缺省落点是 **`BASELINE_PATH`（C3 缺口基线）**
    # ⇒ 一手 load 台账、一手 save 到 C3 基线：台账永远落不了盘，还把 C3 的 `missing_total` 覆盖成
    # 非整数 ⇒ **C3 的「缺口在收敛」当场静默降级成"无基线、不判"**（一个判据被另一个判据悄悄关掉）。
    # 自检 ⓽ 钉住这条（不传 path 时两边都必须是 C18E_LEDGER）。
    p = Path(path or C18E_LEDGER)
    rec, err = c18e_load(p)
    if err:
        # 台账坏了 = 记忆坏了 ⇒ **fail-closed**：不许当成"没红过"静默通过；也**不覆盖**坏文件（留证据）。
        rep.add("C18e", "历史薄日台账", "FAIL",
                f"{err} —— 台账是「曾红过的日子」的唯一记忆，读不出来就等于什么都没登记过；"
                f"**不许**静默当通过（修好它再跑；删掉 = 下一轮首建回扫重建）")
        rep.c18e_line = "C18e 台账**不可读**（fail-closed）"
        return
    # 🔴 `first` 不只判"文件不存在"：**登记口径变了也必须重跑回扫**（`C18E_CRITERION` 版本串）。
    # 否则口径一改，旧台账就永远停在旧口径上（"机制改了、记忆没跟上"）—— 2026-11-10 实测就踩到：
    # 先按"只登记判据线以下的日"建过一次台账 ⇒ 老板点名的 10-19/20/21（57%~66%）根本没登记。
    first = rec is None or rec.get("criterion") != C18E_CRITERION
    old = list((rec or {}).get("entries") or [])
    # 老条目迁移：补 `target`（修复目标）与 `kind`；判定口径不变（target 缺省 = 冻结下限 floor）
    for e in old:
        e.setdefault("kind", "thin")
        if not e.get("target"):
            e["target"] = e.get("floor") or 0

    # ① C18b 窗内抓到的**活红 / 偏薄 / 缺日**（C18b 的判定口径一字未改，这里只是抄它算出的扫描事实）
    new: list = []
    for sc in (obs or []):
        t = str(sc.get("table") or "")
        span = sc.get("span") or (None, None)
        win = [str(span[0]), str(span[1])] if span[0] else []
        base = {"table": t, "origin": "live", "detected_at": now,
                "median": int(sc.get("median") or 0), "floor": int(sc.get("floor") or 0),
                "under_floor": int(sc.get("under_floor") or 0),
                "window": win, "first_seen": now, "last_seen": now}
        for d, n in (sc.get("thin") or []):
            new.append(dict(base, day=_as_date(d).isoformat(), kind="thin",
                            detected_ns=int(n), target=int(sc.get("floor") or 0)))
        for d, n in (sc.get("under") or []):
            new.append(dict(base, day=_as_date(d).isoformat(), kind="under",
                            detected_ns=int(n), target=int(sc.get("under_floor") or 0)))
        for d in (sc.get("missing") or []):
            new.append(dict(base, day=_as_date(d).isoformat(), kind="missing",
                            detected_ns=None, target=int(sc.get("floor") or 0)))

    # ② 首建 / 口径变更：回扫 2× 窗口（**只看账本自己的行**，与 C18b 的窗口无关）
    boot_meta: dict = {}
    if first:
        for t, _keys, tcol, _why in C18_TABLES:
            try:
                rows = con.execute(
                    f"SELECT CAST({tcol} AS DATE) d, count(DISTINCT symbol) ns FROM {t} "
                    f"GROUP BY 1 ORDER BY 1 DESC LIMIT {C18E_BOOTSTRAP_DAYS}").fetchall()
            except Exception as e:                            # noqa: BLE001
                boot_meta[t] = {"error": f"{type(e).__name__}: {e}"}
                continue
            sc = c18e_scan(rows, days=C18E_BOOTSTRAP_DAYS)
            span = sc["span"]
            boot_meta[t] = {"days": sc["days"],
                            "span": [str(span[0]), str(span[1])] if span[0] else [],
                            "median": sc["median"], "floor": sc["floor"],
                            "under_floor": sc["under_floor"],
                            "thin": len(sc["thin"]), "under": len(sc["under"]),
                            "missing": len(sc["missing"])}
            base = {"table": t, "origin": "bootstrap", "detected_at": now,
                    "median": sc["median"], "floor": sc["floor"],
                    "under_floor": sc["under_floor"],
                    "window": [str(span[0]), str(span[1])] if span[0] else [],
                    "first_seen": now, "last_seen": now}
            for d, n in sc["thin"]:
                new.append(dict(base, day=d.isoformat(), kind="thin", detected_ns=int(n),
                                target=sc["floor"], raw=c18e_raw_probe(t, d)))
            for d, n in sc["under"]:
                new.append(dict(base, day=d.isoformat(), kind="under", detected_ns=int(n),
                                target=sc["under_floor"], raw=c18e_raw_probe(t, d)))
            for d in sc["missing"]:
                new.append(dict(base, day=d.isoformat(), kind="missing", detected_ns=None,
                                target=sc["floor"], raw=c18e_raw_probe(t, d)))

    merged = c18e_merge(old, new)

    # ③ 逐轮复检：**按每条自己的冻结 target** 重新量（与"还在不在窗内"无关）
    now_ns = c18e_recheck(con, merged)
    op, he = [], []
    for e in merged:
        k = (str(e["table"]), _as_date(e["day"]))
        ns = now_ns.get(k)
        tg = max(1, int(e.get("target") or e.get("floor") or 0))
        e["last_check_at"] = now
        e["last_ns"] = ns
        if ns is not None and int(ns) >= tg:
            if e.get("state") != "healed":
                e["healed_at"] = now
            e["state"] = "healed"
            he.append(e)
        else:
            e["state"] = "open"
            op.append(e)
    # 判定只认**判据线以下**的（`thin` / `missing`）；`under`（偏薄）只登记报数、不判定
    op_judge = [e for e in op if e.get("kind") != "under"]
    op_under = [e for e in op if e.get("kind") == "under"]

    # ④ 落盘（原子写；复用 C3 基线的 save_baseline）
    led = {"schema": 1, "kind": "c18b_thin_days",
           "criterion": C18E_CRITERION,
           "written_at": now,
           "first_built_at": (rec or {}).get("first_built_at") or now,
           "bootstrap": {"at": now, "days": C18E_BOOTSTRAP_DAYS, "tables": boot_meta}
                        if first else (rec or {}).get("bootstrap") or {},
           "window_days": C18_DAYS, "min_ratio": C18_MIN_RATIO,
           "under_ratio": C18E_UNDER_RATIO,
           "hist_open_status": C18E_HIST_OPEN_STATUS,
           "entries": merged}
    werr = save_baseline(led, p) if write else ""

    # ⑤ 判定 + 判词（**条数必须显式**：不许"登记了就算完"）
    live_op = [e for e in op_judge if e.get("origin") == "live"]
    hist_op = [e for e in op_judge if e.get("origin") != "live"]
    if live_op:
        status = "FAIL"
        head = f"**活红滑出窗口后仍未修复 {len(live_op)} 条**（origin=live：C18b 在窗内抓到过）"
    elif hist_op:
        status = C18E_HIST_OPEN_STATUS
        head = f"**历史遗留未修复 {len(hist_op)} 条**（origin=bootstrap：机制上线前就已在窗口外）"
    else:
        status, head = "PASS", ""
    txt = [f"台账 {len(merged)} 条：判据线以下未修复 {len(op_judge)} / 偏薄未修复 {len(op_under)}"
           f" / 已修复 {len(he)}"]
    if first:
        txt.append(f"**本次首建/口径变更后重建回扫**（回扫 {C18E_BOOTSTRAP_DAYS} 天 = C18b 的 "
                   f"{C18_DAYS} 天窗 ×2）")
    if head:
        txt.append(head)
    if op_judge:
        txt.append("未修复：" + "、".join(_c18e_day_txt(e) for e in op_judge[:8])
                   + (f" …等 {len(op_judge)} 条" if len(op_judge) > 8 else ""))
    if op_under:
        txt.append(f"偏薄（中位×{C18E_UNDER_RATIO:.0%} 以下，**只登记不判定**）："
                   + "、".join(_c18e_day_txt(e) for e in op_under[:8])
                   + (f" …等 {len(op_under)} 条" if len(op_under) > 8 else ""))
    if he:
        txt.append("已修复：" + "、".join(_c18e_day_txt(e) for e in he[:4])
                   + (f" …等 {len(he)} 条" if len(he) > 4 else ""))
    if op_judge or op_under:
        txt.append(f"这些天**已滑出 {C18_DAYS} 天窗、C18b 看不见**；修法 = 回源重取"
                   f"（原始层佐证见台账 `raw` 字段）")
    if not write:
        txt.append("⚠️ 本次未写台账（--no-baseline）")
    if werr:
        txt.append(f"⚠️ 台账写失败：{werr}")
    rep.add("C18e", "历史薄日台账", status, "｜".join(txt))
    # 结论行（老板的验收口径：**条数必须在这一行上**，否则等于静默）
    _seg = f"C18e 台账：判据线以下 {len(op_judge)} 条"
    if op_judge:
        by = Counter(str(e["table"]) for e in op_judge)
        _seg += "（%s；%s，已滑出 %d 天窗）" % (
            "、".join(f"{k} {v}" for k, v in by.items()),
            "活红" if live_op else "历史遗留", C18_DAYS)
    if op_under:
        _seg += "＋偏薄 %d 条（登记）" % len(op_under)
    if he:
        _seg += "＋已修复 %d 条" % len(he)
    if not merged:
        _seg += "（空台账）"
    rep.c18e_line = _seg


# ---------------------------------------------------------------- C19 三表新鲜度
#
# 由来（2026-11-10，`工作区\加密数据层体检_20261110\数据层体检报告.md` P0-3）：
# `funding_effective` 停更 13 天 / `daily_universe` 停更 10 天 / `symbol_meta` 停更 9 天，
# 而**这三张表一条新鲜度判据都没有**。C18b 的窗口右端取「该表**自己**的最新一天」⇒
# 停更表在自己的窗口里天天"齐" ⇒ **停更永远不红**（C18b 判词里自己写着"不判新鲜度"，
# 那本来就不是它的活）。
#
# 🔴 阈值**不是拍的** —— 按各表**真实产出节奏**定，而且这三张表是**两条不同的节奏**：
#
# ① `funding_effective` / `daily_universe` = `加密重建.py --build-funding|--build-universe
#    --month YYYY-MM` 的产物：**一个月一个事务**，内容是**日粒度**。
#    实测（2026-11-10）：2026-05~09 五个月**全部满月**（31/31、30/30、31/31、31/31、30/30）
#    ⇒「已收线自然月必须满月」是**既有事实**，不是本轮新加的期望值。
#    ⚠️ **当月不算**：月度任务在月界才跑，按自然月给"当月未物化"定罪 = 每月天天假红。
#    ⚠️ **首月豁免**：数据起点在月中（`funding_effective` 起 2019-09-10）⇒ 首月天生不满。
#
# ② `symbol_meta` = 注册表快照：`加密日更.land_symbol_meta()` 每轮把**可交易**标的的
#    `updated_at` 刷成 now。节奏 = 日更批处理**每天一次**（老板 2026-10-31 令）+ 11:15/15:15
#    两次带闸重试 ⇒ 一天最多 **3** 次刷新机会 ⇒ `3 天`（= 9 次机会全落空）才算真故障。
#    🔴 **停更本身不直接产出错数**（它只影响"新上架何时进轮转集"）⇒ 停更记 **WARN**；
#       真正会产错数的形态是「库里有 bar 的标的没进注册表」⇒ 那一条 **FAIL**。
#       （分级依据 = "会不会直接污染数据"，不是"哪个更容易变绿"。）
C19_MONTH_TABLES = (
    # (表, 日列, 补它的命令)
    ("funding_effective", "funding_time", "--build-funding --month <YYYY-MM>"),
    ("daily_universe", "trade_date", "--build-universe --month <YYYY-MM>"),
)
#: `symbol_meta.updated_at` 落后多少天开始 WARN（= 日更每天 3 次机会 × 3 天）
C19_SYMBOL_META_WARN_DAYS = 3
#: 注册表覆盖面回看窗口（近 N 天有 kline bar 的标的必须都在 `symbol_meta` 里）
C19_REGISTRY_LOOKBACK_DAYS = 7


def c19_month_days(y: int, m: int) -> int:
    """该自然月的天数（纯日历）。"""
    import calendar
    return calendar.monthrange(int(y), int(m))[1]


def c19_month_cover(month_days: dict, today) -> tuple[str, str]:
    """**纯函数**（`--selftest` 直接覆盖）：月度物化表的「已收线自然月必须满月」。

    `month_days` = `{'YYYY-MM': distinct 日数}`（**表里出现过的月份**）。
    判据（逐条可复核）：
      · **首月**（最小月）豁免 —— 数据起点可能在月中；
      · **今天所在月**豁免 —— 月度任务在月界才跑；
      · 其余每个月：`distinct 日数 == 该月天数`，否则 FAIL 并点名缺几天；
      · 中间整月没出现（连一行都没有）⇒ FAIL 并标 **整月缺**（"停更"最狠的形态）。
    ⇒ 返回 `(status, detail)`；**判不了就判红**（fail-closed）。
    """
    import datetime as _d
    try:
        t = today if isinstance(today, _d.date) else _d.date.fromisoformat(str(today)[:10])
    except Exception:                                             # noqa: BLE001
        return "FAIL", f"判据日读不出（{today!r}）—— fail-closed：判不了就判红"
    keys = [str(k) for k in (month_days or {})]
    if not keys:
        return "FAIL", "表里一行都没有 —— 水位不成立（**缺表 ≠ 通过**）"
    months = sorted(keys)
    first = months[0]
    cur = f"{t.year:04d}-{t.month:02d}"
    if cur < first:
        return "FAIL", f"最新月 {max(months)} 早于判据月 {cur} —— 表整体倒退（判不了 ⇒ 判红）"
    gen: list[str] = []
    y, m = int(first[:4]), int(first[5:7])
    while len(gen) < 600:
        mo = f"{y:04d}-{m:02d}"
        gen.append(mo)
        if mo >= cur:
            break
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    bad: list[str] = []
    checked = 0
    for mo in gen:
        if mo in (first, cur):
            continue
        want = c19_month_days(int(mo[:4]), int(mo[5:7]))
        got = int(month_days.get(mo) or 0)
        checked += 1
        if got != want:
            bad.append(f"{mo}：{got}/{want} 天" + ("（**整月缺**）" if got == 0 else ""))
    if checked == 0:
        return "FAIL", (f"没有可核的已收线月（表只有 {', '.join(months)}）—— "
                        f"判不了 ⇒ 判红（fail-closed）")
    if bad:
        return "FAIL", (f"{len(bad)} 个已收线自然月不满月：" + "；".join(bad[:4])
                        + (f" …共 {len(bad)} 个" if len(bad) > 4 else "")
                        + f"（已核 {checked} 月）")
    return "PASS", (f"{checked} 个已收线自然月**逐月满月**（首月与当月按口径豁免）；"
                    f"最新月 {max(months)}")


def c19_symbol_meta_verdict(max_updated, today, missing) -> tuple[str, str]:
    """**纯函数**：注册表（`symbol_meta`）的水位 + 覆盖面。

    顺序即优先级（前一条判红就不看后一条）：
      ① `max_updated` 读不出 ⇒ **FAIL**（判据自己失效 = 最坏的一种绿）；
      ② 库里有 bar 的标的**没进注册表** ⇒ **FAIL**（这才是会产错数的形态：
         `--symbols all` 的轮转集取的就是这张表 ⇒ 漏掉的标的**再也不会被取新数据**，
         而且库里没有任何记录说"它该被取"⇒ 自指盲区）；
      ③ 水位落后 `> C19_SYMBOL_META_WARN_DAYS 天` ⇒ **WARN**（可见、但不阻断 ——
         依据见本节抬头 ②：注册表停更只延后"新上架进轮转"，不会改写已有数据）；
      ④ 其余 ⇒ PASS。
    """
    import datetime as _d
    try:
        t = today if isinstance(today, _d.date) else _d.date.fromisoformat(str(today)[:10])
    except Exception:                                             # noqa: BLE001
        return "FAIL", f"判据日读不出（{today!r}）—— fail-closed"
    miss = [str(s) for s in (missing or [])]
    if miss:
        return "FAIL", (f"**{len(miss)} 只标的有 kline bar 但不在 `symbol_meta`**"
                        f"（近 {C19_REGISTRY_LOOKBACK_DAYS} 天）：{miss[:5]}"
                        f" —— 轮转集漏它们 ⇒ 这些标的的新数据再也不会被取")
    if max_updated is None:
        return "FAIL", ("`symbol_meta.updated_at` 读不出 —— 水位不成立"
                        "（判据自己失效 ≠ 通过）")
    try:
        mu = max_updated if isinstance(max_updated, _d.date) else \
            _d.date.fromisoformat(str(max_updated)[:10])
    except Exception:                                             # noqa: BLE001
        return "FAIL", f"`symbol_meta.updated_at` 解析不了（{max_updated!r}）—— fail-closed"
    lag = (t - mu).days
    if lag > C19_SYMBOL_META_WARN_DAYS:
        return "WARN", (f"注册表停更 **{lag} 天**（末次刷新 {mu}；阈值 "
                        f"{C19_SYMBOL_META_WARN_DAYS} 天 = 日更每天 3 次机会 × 3 天）"
                        f" ⇒ 新上架标的会延后进轮转集；覆盖面本身仍完整")
    return "PASS", (f"末次刷新 {mu}（落后 {lag} 天 ≤ {C19_SYMBOL_META_WARN_DAYS} 天）；"
                    f"近 {C19_REGISTRY_LOOKBACK_DAYS} 天有 bar 的标的全部在册")


def c19_freshness(con, rep: Report, today=None) -> None:
    """C19：三张「派生 / 注册」表的水位（**C18b 明确不判新鲜度 ⇒ 本条补它**）。

    三条子判据各自独立可红、互不牵连：`C19a` `funding_effective` / `C19b` `daily_universe`
    （月度物化 ⇒ 已收线月必须满月）、`C19c` `symbol_meta`（日更注册表 ⇒ 水位 + 覆盖面）。
    ⚠️ 本判据**只加判据、不改数据**：红了就按每条 detail 末尾给的命令补物化。
    """
    import datetime as _d
    t = today if today is not None else _d.datetime.now(_d.timezone.utc).date()
    have = {r[0] for r in con.execute(
        "SELECT table_name FROM information_schema.tables").fetchall()}
    for cid, (tbl, col, fix) in zip(("C19a", "C19b"), C19_MONTH_TABLES):
        name = f"{tbl} 新鲜度（月度物化 · 已收线月必须满月）"
        if tbl not in have:
            rep.add(cid, name, "FAIL", "表不存在 —— **缺表 ≠ 通过**")
            continue
        try:
            rows = con.execute(
                f"SELECT strftime(CAST({col} AS DATE), '%Y-%m') m, "
                f"count(DISTINCT CAST({col} AS DATE)) n FROM {tbl} "
                f"GROUP BY 1 ORDER BY 1").fetchall()
        except Exception as e:                                    # noqa: BLE001
            rep.add(cid, name, "FAIL",
                    f"查询失败：{type(e).__name__}: {str(e)[:160]}（fail-closed）")
            continue
        md = {str(m): int(n) for m, n in rows}
        st, de = c19_month_cover(md, t)
        rep.add(cid, name, st, de + f"；修：`加密重建.py {fix}`")
    # ── C19c symbol_meta
    name = "symbol_meta 新鲜度 + 注册表覆盖面"
    if "symbol_meta" not in have:
        rep.add("C19c", name, "FAIL", "表不存在 —— **缺表 ≠ 通过**")
        return
    try:
        mu = q1(con, "SELECT max(CAST(updated_at AS DATE)) FROM symbol_meta")[0]
    except Exception as e:                                        # noqa: BLE001
        rep.add("C19c", name, "FAIL",
                f"读 updated_at 失败：{type(e).__name__}: {str(e)[:160]}（fail-closed）")
        return
    try:
        since = t - _d.timedelta(days=C19_REGISTRY_LOOKBACK_DAYS)
        miss = [r[0] for r in con.execute(
            "SELECT DISTINCT symbol FROM kline WHERE ts >= CAST(? AS TIMESTAMP) "
            "EXCEPT SELECT symbol FROM symbol_meta", [since.isoformat()]).fetchall()]
    except Exception as e:                                        # noqa: BLE001
        rep.add("C19c", name, "FAIL",
                f"覆盖面查询失败：{type(e).__name__}: {str(e)[:160]}（fail-closed）")
        return
    st, de = c19_symbol_meta_verdict(mu, t, miss)
    if st == "WARN":
        de += "；修：`加密日更.py --datasets symbol_meta --symbols all`（1 个 exchangeInfo 请求）"
    rep.add("C19c", name, st, de)


# ---------------------------------------------------------------- C20 funding 出处结构
#
# 🔴 为什么加（DEF-20261118-06 / -05，2026-11-18）：资金费表曾经有 44% 的行
# `src='baseline'`（旧库基线兜底填充），2026 年更高达 89.7% —— 而现役判据
# （C12 水位 / C14 账本对账 / C15 事实层↔业务层 / C15b 内容一致 / C6b 层次账本）
# **全都在核"行数、水位、一致性"，没有一条核"这一行是从源里抓的，还是兜底填的"**
# ⇒ 假值可以在门禁全绿的情况下长期存活、被当成真读数引用（05 单就是这么来的）。
#
# 🔴 判据只读 `funding.src`，**不看数值大小、不做值域像真判断** —— 真伪只由 src 决定
# （老板红线：值落在合理区间 ≠ 真值；`0.00005` 也确实是某些真行，不能靠值区分）。
#
# 阈值出处 = DEF-20261118-05/-06 的验收判据；**只能变严，放宽须老板表态**。

#: 全表 baseline 占比上限（05 单验收 ①「全表 ≤5%」）。
C20_BASELINE_MAX_ALL = 0.05

#: 守卫标的：BTCUSDT 是唯一有 2019-09 起连续历史的标的，单独钉死（其余标的靠全表线）。
C20_GUARD_SYMBOL = "BTCUSDT"

#: 旧窗口（07 单验收 ①）：此段 baseline 必须为 0
#: —— 归档月档从 2020-01 起、2019-09~12 由 REST 深拉（`--funding-backfill`）覆盖。
C20_LEGACY_LO = "2019-09-10"
C20_LEGACY_HI_EXCL = "2025-01-01"          # 半开区间上界（含 2025 起 = 新窗口）
C20_LEGACY_BASELINE_MAX = 0

#: 新窗口（>= 2025-01-01）真实率下限：归档月档 + REST 近窗都在，兜底填充不该再出现。
C20_NEW_LO_YEAR = 2025
C20_NEW_REAL_MIN = 0.95

#: 06 单 A2/A3 的两条窗口线（**阈值照原单，不许改数值**）：
#: · `funding_time < 2026-01-01` 的 baseline 占比 ≤ 0.5%（归档月档 2020-01 起全覆盖 + REST 回放）；
#: · `>= 2026-01-01` 的 baseline 占比 ≤ 5%（近窗 REST 日更在跑，兜底应当极少）。
C20_PRE2026_HI_YEAR = 2026
C20_PRE2026_BASELINE_MAX = 0.005
C20_FROM2026_BASELINE_MAX = 0.05

#: 逐标的可见性：2025+ 行数达到此数才进"最差标的"榜（避免新上架几行的标的刷屏）。
C20_SYMBOL_MIN_ROWS = 100
C20_TOP_N = 6


def _c20_pct(part: int, whole: int) -> str:
    return "—" if not whole else f"{part / whole:.2%}"


def c20_funding_verdict(agg) -> dict:
    """**纯函数**：`[(symbol, year, src, n_rows, min_ts, n_mark_pos)]` → 出处结构与判定。

    输入来自 :data:`C20_SQL`（一条 GROUP BY，不逐行扫表）：

    · `src='raw'`      = 事实层单元 `source_kind='raw'`（真值：REST / 归档 / 回放，均已在
      事实层落成 raw 单元）；
    · `src='baseline'` = 事实层单元 `source_kind='lake_baseline'`（旧库基线兜底，**不可引用**）；
    · `src=''`/NULL    = 没 JOIN 上 `day_source` 的漏网行 —— 只报不判（不因"未知"变红，
      但它一旦出现就说明账本有洞，detail 里必须看得见）。

    返回 `{"status", "detail", "extra"}`；`status ∈ PASS/FAIL/SKIP`，FAIL 的 detail
    **必须点名 symbol 与日期**（05 单验收 ③：负例要能定位到"哪只哪一段"）。
    """
    tot = base = real = nul = other = 0
    btc_legacy = [0, 0, None]                 # baseline 行, 总行, 最早 baseline 时间
    btc_new = [0, 0, 0]                       # baseline, 总, raw 且 mark>0
    per_year: dict = {}
    sym_new: dict = {}
    worst_all: list = []                      # [(baseline 行, symbol)]
    win_pre = [0, 0, []]                      # 2026 前：总 / baseline / [(baseline 行, symbol)]
    win_new = [0, 0, []]                      # 2026 起：总 / baseline / [(baseline 行, symbol)]
    for sym, y, s, n, lo, nm in agg:
        n, y, nm = int(n or 0), int(y), int(nm or 0)
        src = "" if s is None else str(s)
        tot += n
        slot = per_year.setdefault(y, [0, 0, 0, 0])       # 总 / baseline / raw / src 缺失
        slot[0] += n
        win = win_pre if y < C20_PRE2026_HI_YEAR else win_new
        win[0] += n
        if src == "baseline":
            base += n
            slot[1] += n
            worst_all.append((n, str(sym)))
            win[1] += n
            win[2].append((n, str(sym)))
        elif src == "raw":
            real += n
            slot[2] += n
        elif src == "":
            nul += n
            slot[3] += n
        else:
            other += n
        if str(sym) == C20_GUARD_SYMBOL:
            if y < C20_NEW_LO_YEAR:
                btc_legacy[1] += n
                if src == "baseline":
                    btc_legacy[0] += n
                    if lo is not None and (btc_legacy[2] is None or lo < btc_legacy[2]):
                        btc_legacy[2] = lo
            else:
                btc_new[1] += n
                if src == "baseline":
                    btc_new[0] += n
                elif src == "raw":
                    btc_new[2] += nm
        if y >= C20_NEW_LO_YEAR:
            kv = sym_new.setdefault(str(sym), [0, 0])      # 总 / raw
            kv[0] += n
            if src == "raw":
                kv[1] += n
    if not tot:
        return {"status": "SKIP", "detail": "funding 表为空 ⇒ 本次未核（不当通过）", "extra": {}}

    fails: list = []
    if base and base / tot > C20_BASELINE_MAX_ALL:
        top = sorted(worst_all, key=lambda t: (-t[0], t[1]))[:C20_TOP_N]
        fails.append(
            f"全表 baseline {base:,}/{tot:,} = {_c20_pct(base, tot)} > {C20_BASELINE_MAX_ALL:.0%}"
            f"（最差：{'、'.join(f'{s} {n:,}' for n, s in top)}）")
    if btc_legacy[0] > C20_LEGACY_BASELINE_MAX:
        fails.append(
            f"{C20_GUARD_SYMBOL} 旧窗 {C20_LEGACY_LO}~2024-12-31 baseline "
            f"{btc_legacy[0]:,}/{btc_legacy[1]:,}（必须 {C20_LEGACY_BASELINE_MAX}；"
            f"最早 baseline {btc_legacy[2]}）")
    if btc_new[1] and btc_new[2] / btc_new[1] < C20_NEW_REAL_MIN:
        fails.append(
            f"{C20_GUARD_SYMBOL} {C20_NEW_LO_YEAR}+ 真实率(raw 且 mark>0) "
            f"{btc_new[2]:,}/{btc_new[1]:,} = {_c20_pct(btc_new[2], btc_new[1])}"
            f" < {C20_NEW_REAL_MIN:.0%}")

    def _win_txt(w: list) -> str:
        top = sorted(w[2], key=lambda t: (-t[0], t[1]))[:3]
        return "、".join(f"{s} {n:,}" for n, s in top) or "—"

    if win_pre[0] and win_pre[1] / win_pre[0] > C20_PRE2026_BASELINE_MAX:
        fails.append(
            f"2026 前 baseline {win_pre[1]:,}/{win_pre[0]:,} = "
            f"{_c20_pct(win_pre[1], win_pre[0])} > {C20_PRE2026_BASELINE_MAX:.1%}"
            f"（最差：{_win_txt(win_pre)}）")
    if win_new[0] and win_new[1] / win_new[0] > C20_FROM2026_BASELINE_MAX:
        fails.append(
            f"2026 起 baseline {win_new[1]:,}/{win_new[0]:,} = "
            f"{_c20_pct(win_new[1], win_new[0])} > {C20_FROM2026_BASELINE_MAX:.0%}"
            f"（最差：{_win_txt(win_new)}）")

    worst_new = sorted(
        ((v[0] - v[1], s, v) for s, v in sym_new.items() if v[0] >= C20_SYMBOL_MIN_ROWS),
        key=lambda t: (-t[0], t[1]))[:C20_TOP_N]
    worst_txt = "、".join(f"{s} {v[0] - v[1]:,}/{v[0]:,}" for _b, s, v in worst_new) or "—"
    detail = (
        f"全表 baseline {base:,}/{tot:,} = {_c20_pct(base, tot)}"
        f"（线 ≤{C20_BASELINE_MAX_ALL:.0%}）"
        f"｜raw {real:,} / baseline {base:,} / src 缺失 {nul:,} / 其它 {other:,}"
        f"｜{C20_GUARD_SYMBOL} 旧窗({C20_LEGACY_LO}~2024-12-31) baseline {btc_legacy[0]:,}/"
        f"{btc_legacy[1]:,}（线 ={C20_LEGACY_BASELINE_MAX}）"
        f"｜{C20_GUARD_SYMBOL} {C20_NEW_LO_YEAR}+ 真实 {btc_new[2]:,}/{btc_new[1]:,} = "
        f"{_c20_pct(btc_new[2], btc_new[1])}（线 ≥{C20_NEW_REAL_MIN:.0%}）"
        f"｜2026 前 baseline {win_pre[1]:,}/{win_pre[0]:,} = "
        f"{_c20_pct(win_pre[1], win_pre[0])}（线 ≤{C20_PRE2026_BASELINE_MAX:.1%}）"
        f"｜2026 起 baseline {win_new[1]:,}/{win_new[0]:,} = "
        f"{_c20_pct(win_new[1], win_new[0])}（线 ≤{C20_FROM2026_BASELINE_MAX:.0%}）"
        f"｜{C20_NEW_LO_YEAR}+ 最差标的(baseline/总，仅 {C20_SYMBOL_MIN_ROWS}+ 行)：{worst_txt}")
    extra = {
        "rows_total": tot, "rows_raw": real, "rows_baseline": base,
        "rows_src_null": nul, "rows_src_other": other,
        "baseline_share": round(base / tot, 6),
        "pre2026_baseline": win_pre[1], "pre2026_total": win_pre[0],
        "from2026_baseline": win_new[1], "from2026_total": win_new[0],
        "btc_legacy_baseline": btc_legacy[0], "btc_legacy_total": btc_legacy[1],
        "btc_legacy_first_baseline": str(btc_legacy[2]) if btc_legacy[2] else None,
        "btc_new_real": btc_new[2], "btc_new_total": btc_new[1],
        "by_year": {str(k): {"total": v[0], "baseline": v[1], "raw": v[2], "src_null": v[3]}
                    for k, v in sorted(per_year.items())},
        "worst_symbols_2025": [{"symbol": s, "baseline": v[0] - v[1], "total": v[0]}
                              for _b, s, v in worst_new],
    }
    return {"status": "FAIL" if fails else "PASS",
            "detail": ("；".join(fails) + "｜" + detail) if fails else detail,
            "extra": extra}


C20_SQL = """
SELECT symbol,
       strftime(funding_time, '%Y-%m') AS ym,
       CAST(year(funding_time) AS INTEGER) AS y,
       CASE WHEN src IS NULL THEN '' ELSE src END AS s,
       CASE WHEN source IS NULL THEN '' ELSE source END AS so,
       count(*) AS n_rows,
       min(funding_time) AS lo,
       count(*) FILTER (WHERE mark_price > 0) AS n_mark_pos
FROM funding
GROUP BY 1, 2, 3, 4, 5
"""


def _funding_archive_coverage() -> set:
    """原始层「(symbol, 'YYYY-MM') 有归档月档」的集合（只读，C20 判"可证"的依据）。

    🔴 为什么 C20 需要它（2026-11-19 老板批「按行出处判定，不再按天连坐」）：
    `funding.src` 是**日级**的（`day_source.source_kind`）⇒ 一天里只要有一两行保留的
    旧基线行，`_meta.source_kind` 只能是 `lake_baseline` ⇒ **整天几万行被判 baseline**
    （"连坐"）。而 P3 叠加层已把每个有归档月档的符号按归档逐值重写
    （82 月 / 2,449 天 / 2,614,703 行，`rows_dropped=0`、`rate_changed=0`）⇒
    那些行**出处可证**。判"可证"的正确粒度是 **(标的, 月)**：该月有归档档 ⇒ 该标的当月可证。

    语义边界：这是"**有证据**"，不是"值一定来自归档"——
    实测 P3 逐值对拍 434,909/438,442 行 `diff=0`，所以两种来源的值本来就一致。
    本函数**只读**原始层目录名，不读载荷（19,397 个文件 ⇒ 毫秒级）。
    """
    root = _RAW_ROOT / "crypto"
    out = set()
    suffix = ".fundingRate.gz"
    try:
        for d in root.iterdir():
            if not d.is_dir() or len(d.name) != 10 or not d.name.endswith("-01"):
                continue
            mo = d.name[:7]
            for f in d.iterdir():
                if f.name.endswith(suffix):
                    out.add((f.name[: -len(suffix)], mo))
    except OSError:
        return set()
    return out


def c20_funding_verdict(agg, coverage=None) -> dict:
    """**纯函数**：`[(symbol, ym, year, src, source, n_rows, min_ts, n_mark_pos)]` → 出处结构判定。

    🔴 2026-11-19 口径变更（老板批「按行出处判定，不再按天连坐」）：
    **baseline 行 = 该行既不是日级 raw、其 (标的,月) 也没有归档月档**。
    也就是说 `proven = (src == 'raw') or ((symbol, month) in coverage)`；
    `proven` 的行一律算 raw（含 `src` 缺失但归档覆盖的行），否则算 baseline。
    旧口径只看日级 `src` ⇒ 一天里 6~30 行保留旧行就把整天几万行连坐成 baseline。

    `coverage` = `{(symbol, 'YYYY-MM')}`，由 :func:`_funding_archive_coverage` 提供
    （判据侧可注入；`None`/空集 = 无归档证据 ⇒ 全部按不可证，**这是安全侧**）。

    FAIL 的 detail **必须点名 symbol 与日期**（05 单验收 ③）。
    """
    cov = coverage or set()
    tot = base = real = nul = other = 0
    btc_legacy = [0, 0, None]                 # baseline 行, 总行, 最早 baseline 时间
    btc_new = [0, 0, 0]                       # baseline, 总, proven 且 mark>0
    per_year: dict = {}
    sym_new: dict = {}
    worst_all: list = []                      # [(baseline 行, symbol)]
    win_pre = [0, 0, []]                      # 2026 前：总 / baseline / [(baseline 行, symbol)]
    win_new = [0, 0, []]                      # 2026 起：总 / baseline / [(baseline 行, symbol)]
    for row in agg:
        sym, ym, y, s, so, n, lo, nm = row
        n, y, nm = int(n or 0), int(y), int(nm or 0)
        src = "" if s is None else str(s)
        proven = (src == "raw") or ((str(sym), str(ym)) in cov)
        tot += n
        slot = per_year.setdefault(y, [0, 0, 0, 0])       # 总 / baseline / raw / src 缺失
        slot[0] += n
        if src == "":
            nul += n
            slot[3] += n
        elif src not in ("raw", "baseline"):
            other += n
        win = win_pre if y < C20_PRE2026_HI_YEAR else win_new
        win[0] += n
        if proven:
            real += n
            slot[2] += n
        else:
            base += n
            slot[1] += n
            worst_all.append((n, str(sym)))
            win[1] += n
            win[2].append((n, str(sym)))
        if str(sym) == C20_GUARD_SYMBOL:
            if y < C20_NEW_LO_YEAR:
                btc_legacy[1] += n
                if not proven:
                    btc_legacy[0] += n
                    if lo is not None and (btc_legacy[2] is None or lo < btc_legacy[2]):
                        btc_legacy[2] = lo
            else:
                btc_new[1] += n
                if not proven:
                    btc_new[0] += n
                elif nm:
                    btc_new[2] += nm
        if y >= C20_NEW_LO_YEAR:
            kv = sym_new.setdefault(str(sym), [0, 0])      # 总 / proven
            kv[0] += n
            if proven:
                kv[1] += n
    if not tot:
        return {"status": "SKIP", "detail": "funding 表为空 ⇒ 本次未核（不当通过）", "extra": {}}

    fails: list = []
    if base and base / tot > C20_BASELINE_MAX_ALL:
        top = sorted(worst_all, key=lambda t: (-t[0], t[1]))[:C20_TOP_N]
        fails.append(
            f"全表 baseline {base:,}/{tot:,} = {_c20_pct(base, tot)} > {C20_BASELINE_MAX_ALL:.0%}"
            f"（最差：{'、'.join(f'{s} {n:,}' for n, s in top)}）")
    if btc_legacy[0] > C20_LEGACY_BASELINE_MAX:
        fails.append(
            f"{C20_GUARD_SYMBOL} 旧窗 {C20_LEGACY_LO}~2024-12-31 baseline "
            f"{btc_legacy[0]:,}/{btc_legacy[1]:,}（必须 {C20_LEGACY_BASELINE_MAX}；"
            f"最早 baseline {btc_legacy[2]}）")
    if btc_new[1] and btc_new[2] / btc_new[1] < C20_NEW_REAL_MIN:
        fails.append(
            f"{C20_GUARD_SYMBOL} {C20_NEW_LO_YEAR}+ 真实率(可证且 mark>0) "
            f"{btc_new[2]:,}/{btc_new[1]:,} = {_c20_pct(btc_new[2], btc_new[1])}"
            f" < {C20_NEW_REAL_MIN:.0%}")

    def _win_txt(w: list) -> str:
        top = sorted(w[2], key=lambda t: (-t[0], t[1]))[:3]
        return "、".join(f"{s} {n:,}" for n, s in top) or "—"

    if win_pre[0] and win_pre[1] / win_pre[0] > C20_PRE2026_BASELINE_MAX:
        fails.append(
            f"2026 前 baseline {win_pre[1]:,}/{win_pre[0]:,} = "
            f"{_c20_pct(win_pre[1], win_pre[0])} > {C20_PRE2026_BASELINE_MAX:.1%}"
            f"（最差：{_win_txt(win_pre)}）")
    if win_new[0] and win_new[1] / win_new[0] > C20_FROM2026_BASELINE_MAX:
        fails.append(
            f"2026 起 baseline {win_new[1]:,}/{win_new[0]:,} = "
            f"{_c20_pct(win_new[1], win_new[0])} > {C20_FROM2026_BASELINE_MAX:.0%}"
            f"（最差：{_win_txt(win_new)}）")

    worst_new = sorted(
        ((v[0] - v[1], s, v) for s, v in sym_new.items() if v[0] >= C20_SYMBOL_MIN_ROWS),
        key=lambda t: (-t[0], t[1]))[:C20_TOP_N]
    worst_txt = "、".join(f"{s} {v[0] - v[1]:,}/{v[0]:,}" for _b, s, v in worst_new) or "—"
    _cov_txt = (f"归档覆盖 {len(cov):,} 个 (标的,月)（= 判「可证」的依据）" if cov
                else "**原始层无归档月档证据** ⇒ 全部按不可证（安全侧）")
    detail = (
        f"全表 baseline {base:,}/{tot:,} = {_c20_pct(base, tot)}"
        f"（线 ≤{C20_BASELINE_MAX_ALL:.0%}）"
        f"｜可证(=日级 raw 或该月有归档) {real:,} / 不可证 {base:,} / src 缺失 {nul:,} / 其它 {other:,}"
        f"｜{C20_GUARD_SYMBOL} 旧窗({C20_LEGACY_LO}~2024-12-31) baseline {btc_legacy[0]:,}/"
        f"{btc_legacy[1]:,}（线 ={C20_LEGACY_BASELINE_MAX}）"
        f"｜{C20_GUARD_SYMBOL} {C20_NEW_LO_YEAR}+ 真实 {btc_new[2]:,}/{btc_new[1]:,} = "
        f"{_c20_pct(btc_new[2], btc_new[1])}（线 ≥{C20_NEW_REAL_MIN:.0%}）"
        f"｜2026 前 baseline {win_pre[1]:,}/{win_pre[0]:,} = "
        f"{_c20_pct(win_pre[1], win_pre[0])}（线 ≤{C20_PRE2026_BASELINE_MAX:.1%}）"
        f"｜2026 起 baseline {win_new[1]:,}/{win_new[0]:,} = "
        f"{_c20_pct(win_new[1], win_new[0])}（线 ≤{C20_FROM2026_BASELINE_MAX:.0%}）"
        f"｜{_cov_txt}"
        f"｜{C20_NEW_LO_YEAR}+ 最差标的(baseline/总，仅 {C20_SYMBOL_MIN_ROWS}+ 行)：{worst_txt}")
    extra = {
        "rows_total": tot, "rows_proven": real, "rows_baseline": base,
        "rows_src_null": nul, "rows_src_other": other,
        "coverage_pairs": len(cov),
        "baseline_share": round(base / tot, 6),
        "pre2026_baseline": win_pre[1], "pre2026_total": win_pre[0],
        "from2026_baseline": win_new[1], "from2026_total": win_new[0],
        "btc_legacy_baseline": btc_legacy[0], "btc_legacy_total": btc_legacy[1],
        "btc_legacy_first_baseline": str(btc_legacy[2]) if btc_legacy[2] else None,
        "btc_new_real": btc_new[2], "btc_new_total": btc_new[1],
        "by_year": {str(k): {"total": v[0], "baseline": v[1], "proven": v[2], "src_null": v[3]}
                    for k, v in sorted(per_year.items())},
        "worst_symbols_2025": [{"symbol": s, "baseline": v[0] - v[1], "total": v[0]}
                              for _b, s, v in worst_new],
    }
    return {"status": "FAIL" if fails else "PASS",
            "detail": ("；".join(fails) + "｜" + detail) if fails else detail,
            "extra": extra}


def c20_funding_src(con, rep: Report) -> None:
    """C20：funding 的**行级出处结构**（只读）。"""
    name = "funding 出处结构（行级 baseline 占比 / 按年·按标的）"
    try:
        agg = con.execute(C20_SQL).fetchall()
    except Exception as e:                                        # noqa: BLE001
        rep.add("C20", name, "FAIL",
                f"查询失败：{type(e).__name__}: {str(e)[:160]}（fail-closed）")
        return
    cov = _funding_archive_coverage()
    got = c20_funding_verdict(agg, cov)
    rep.add("C20", name, got["status"], got["detail"], extra=got["extra"])


# ---------------------------------------------------------------- C20b 出处必须标注
#
# 🔴 DEF-20261118-05 / -06 的"防假绿"伴生判据（2026-11-19 老板批行级出处时一并加）：
# C20 的分子已经把"该月有归档"的行算成可证 —— 如果有行 `src`/`source` 都是空，
# C20 会把它们按"不可证"算（口径上是安全侧），但**没人保证它们被标过**。
# 于是出现一种假绿路径：某天写库把四列漏写（历史上真发生过：P1 期间 393,908 行
# `src IS NULL`），只要这些行恰好落在有归档的月份，C20 就看不见它们。
# 本判据把"**每一行都必须有出处标注**"变成显式断言：`src` 与 `source` 都不许为空。
# 变严、无豁免；`--relabel-src` 落完之后应当 0。
def c20b_funding_provenance(con, rep: Report) -> None:
    """C20b：`funding` 里**没有任何出处标注**的行必须为 0（只读、变严）。"""
    name = "funding 出处标注完整性（src/source 不许为空）"
    try:
        tot = int(con.execute("SELECT count(*) FROM funding").fetchone()[0] or 0)
    except Exception as e:                                        # noqa: BLE001
        rep.add("C20b", name, "FAIL",
                f"查询失败：{type(e).__name__}: {str(e)[:160]}（fail-closed）")
        return
    if not tot:
        rep.add("C20b", name, "SKIP", "funding 表为空 ⇒ 本次未核（不当通过）")
        return
    try:
        bad = int(con.execute(
            "SELECT count(*) FROM funding WHERE src IS NULL OR source IS NULL "
            "OR trim(CAST(source AS VARCHAR)) = ''").fetchone()[0] or 0)
        n_src_null = int(con.execute(
            "SELECT count(*) FROM funding WHERE src IS NULL").fetchone()[0] or 0)
        n_source_null = int(con.execute(
            "SELECT count(*) FROM funding WHERE source IS NULL "
            "OR trim(CAST(source AS VARCHAR)) = ''").fetchone()[0] or 0)
    except Exception as e:                                        # noqa: BLE001
        rep.add("C20b", name, "FAIL",
                f"查询失败：{type(e).__name__}: {str(e)[:160]}（fail-closed）")
        return
    txt = (f"{tot:,} 行全部有出处标注（src ∈ raw/baseline 且 source 非空）")
    if not bad:
        rep.add("C20b", name, "PASS", txt, extra={"rows_total": tot, "rows_unlabeled": 0})
        return
    try:
        samp = con.execute(
            "SELECT symbol, CAST(min(funding_time) AS VARCHAR), count(*) FROM funding "
            "WHERE src IS NULL OR source IS NULL OR trim(CAST(source AS VARCHAR)) = '' "
            "GROUP BY symbol ORDER BY 3 DESC LIMIT 5").fetchall()
    except Exception:                                             # noqa: BLE001
        samp = []
    ex = "、".join(f"{s}（自 {d} 起 {n:,} 行）" for s, d, n in samp) or "—"
    rep.add("C20b", name, "FAIL",
            f"无出处标注的行 {bad:,}/{tot:,} = {_c20_pct(bad, tot)}（必须 0；"
            f"src 未标 {n_src_null:,} / source 未标 {n_source_null:,}）"
            f"｜样例：{ex}"
            f"｜后果：这些行既拿不到日级 raw 也进不了「该月有归档」的判定 ⇒ "
            f"既可能被 C20 误算成不可证、也可能被错当可证（四列漏写的假绿通道）",
            extra={"rows_total": tot, "rows_unlabeled": bad,
                   "rows_src_null": n_src_null, "rows_source_null": n_source_null})


# ---------------------------------------------------------------- C21 账本 unit 行
#
# 🔴 DEF-20261110-03：`import_log` 里 `granularity='unit'` 的行 = "这个 (dataset,freq,day)
# 的汇总账"；`granularity='symbol'` 才是逐标的明细。2026-11-10 实测 unit 23,162 行
# **100% 是 ok**，但此前**没有任何判据**保证它继续是 ok —— 而消费方
# `scripts\\v2\\质检\\内容指纹.py::_unsettled` 只把 `partial` 判为"未定稿"、
# **明确不排 `fail`** ⇒ unit 行一旦出现 fail，那一天会被静默当成"已定稿"进基线
# （少检而不报错）。本判据把这条隐式假设变成显式断言（**变严**）。
#
# 🔴 作用域声明（DEF-20261101-01 实测，必须写清否则判据恒红然后被无视）：
#   `unit.rows == 明细合计` 只在"同一写方写了该 key 的全部明细"时成立；归档批次只写
#   部分明细、unit 行由另一条链路补 ⇒ 该等式在归档作用域下**不成立**。
#   因此"与明细合计一致"由 **C6b** 在"同一 (dataset,freq,day) + 明细行非空 + 已收线日"
#   的作用域内判；本项**不重复判合计**（一处病不点两盏红），只判 unit 行 status，
#   并把作用域、"无 symbol 明细的 dataset（合计无定义）"的条数写进 detail
#   —— 避免读者误以为"合计已经核过了"。
C21_UNIT_STATUS_OK = ("ok",)


def c21_unit_ledger(con, rep: Report) -> None:
    """C21：`import_log` 的 unit 汇总行状态只允许 `ok`（只读、变严）。"""
    name = "账本 unit 行状态（只许 ok）"
    try:
        rows = con.execute(
            "SELECT granularity, status, count(*) AS n_rows "
            "FROM import_log GROUP BY 1, 2").fetchall()
    except Exception as e:                                        # noqa: BLE001
        rep.add("C21", name, "FAIL",
                f"查询失败：{type(e).__name__}: {str(e)[:160]}（fail-closed）")
        return
    n_unit = sum(int(n or 0) for g, _s, n in rows if str(g) == "unit")
    if not n_unit:
        rep.add("C21", name, "SKIP", "import_log 无 unit 行 ⇒ 本次未核（不当通过）")
        return
    # status 为 NULL 也算"非 ok"（fail-closed：NULL 不许当通过）；显示成 `<NULL>`，
    # 与样例行写法一致，免得 detail 里出现 `None×1` 这种看不懂的串。
    bad = [("<NULL>" if s is None else str(s), int(n or 0)) for g, s, n in rows
           if str(g) == "unit" and (s is None or str(s) not in C21_UNIT_STATUS_OK)]
    try:
        n_nodetail = int(con.execute(
            "SELECT count(*) FROM import_log WHERE granularity = 'unit' AND dataset NOT IN "
            "(SELECT DISTINCT dataset FROM import_log WHERE granularity = 'symbol')"
        ).fetchone()[0] or 0)
        scope = (f"｜合计一致的作用域：同一 (dataset,freq,day)、明细行非空、已收线日"
                 f"（由 C6b 判，本项不重复判）；无 symbol 明细的 dataset 共 {n_nodetail:,} 条 "
                 f"unit 行 —— 其「unit.rows == 明细合计」无定义，只核状态")
    except Exception:                                             # noqa: BLE001
        scope = ("｜合计一致的作用域：同一 (dataset,freq,day)、明细行非空、已收线日"
                 "（由 C6b 判，本项不重复判）；作用域计数查询失败（不影响主判）")
    if not bad:
        rep.add("C21", name, "PASS", f"unit 行 {n_unit:,} 条全部 status=ok" + scope)
        return
    try:
        samp = con.execute(
            "SELECT dataset, freq, coalesce(CAST(trade_date AS VARCHAR), ''), "
            "coalesce(status, '<NULL>') FROM import_log "
            "WHERE granularity = 'unit' AND coalesce(status, '') <> 'ok' "
            "ORDER BY trade_date DESC NULLS LAST LIMIT 5").fetchall()
    except Exception:                                             # noqa: BLE001
        samp = []
    txt = "、".join(f"{d}/{f or '-'}/{t or '-'}:{s}" for d, f, t, s in samp)
    rep.add("C21", name, "FAIL",
            f"unit 行出现非 ok：{'、'.join(f'{s}×{n:,}' for s, n in bad)}"
            f"（共 {n_unit:,} 条 unit 行）；样例(dataset/freq/day:status) {txt or '—'}"
            f"；后果：`内容指纹.py::_unsettled` 只排 partial、不排 fail ⇒ 该日会被当"
            f"「已定稿」进基线（静默少检，DEF-20261110-03）" + scope,
            extra={"unit_total": n_unit, "bad": {s: n for s, n in bad}})


# ---------------------------------------------------------------- C22 taker 桶语义守卫留痕
#
# 🔴 DEF-20261118-09（A 单，2026-11-20 老板签字）：Vision 日档 metrics 的
# `sum_taker_long_short_vol_ratio` **桶语义按日漂移**（实测：2026-11-14 与 REST 同刻 100%、
# 2026-11-16 落后一桶 100%；2021-12-05 也是 +1）⇒ 落地侧一律**不平移**，且"源档覆盖既存值"
# 这件事必须**可见**：`加密归档源.py` 的守卫默认保留既存 taker（`_meta.taker_kept_existing`），
# 显式 `--allow-taker-overwrite` 才覆盖（`_meta.taker_replaced`）。
# 本判据只做一件事：**读这些凭证**，把"发生过语义冲突"点名。
#
# 为什么必须有它：落地侧保留旧值时若不报，就变成"另一种静默"——数据不变、也没人知道
# 源档与库内语义不一致（正是这张单子的病根形态）。所以 kept>0 判 WARN 并点名日/样例。
# 变严方向（不是放宽）：`C22_ATTEST_FROM` 起的日档**必须带凭证**，缺凭证 = FAIL
# （否则守卫哪天被人删掉，判据会因为没有凭证而当"零冲突" ⇒ 假绿）。
C22_DAYS = 14
C22_ATTEST_FROM = "2026-11-20"
C22_KEY_KEPT = "taker_kept_existing"
C22_KEY_REPL = "taker_replaced"
C22_SAMPLE_MAX = 3

# ── C′ 语义可见化（2026-12-01，DEF-20261118-09；Leader 拍板 C′）────────────────────
# 背景：实测 2026-11-16/17/18 三天业务层 taker 行 **100% `source='binance-vision'`**，
#   同刻与 REST 命中率 0.01%、错一桶 24.9% ⇒ 近 30 天该列是 **Vision 语义（尾随一桶）**，
#   与 REST（桶开始）**不等价**。这件事原来只躺在 `source` 列里，没有任何判据/输出说它。
# C′ = **只做可见化、不动任何数值**（A′ 前移 / B′ 重写近 30 天都要老板签字，本轮不做）。
C22_SEM_KEY = "taker_semantics"      # 事实层 `_meta` 里的声明键（归档源写 vision_trailing_1bar）
C22_SEM_REST = "rest_bar_start"
C22_SEM_VISION = "vision_trailing_1bar"
C22_SEM_MIXED = "mixed"
C22_SEM_DAYS = 30                    # 与 REST 端点保留窗同口径（30 天）
C22_SEM_SRC_REST = "binance"
C22_SEM_SRC_VISION = "binance-vision"
#: 支路 (b)：拒绝覆盖的**覆盖表**（`加密归档源.py::log_taker_refusal` 写、本文件读）。
C22_REFUSAL_NAME = "taker_overwrite_refusals.jsonl"


def c22_refusal_verdict(entries: list, *, today=None, window_days: int = C22_SEM_DAYS) -> dict:
    """**覆盖表**（拒绝覆盖台账）判定（纯函数，自检注入；支路 (b) 的第二半）。

    `entries` = `[{"day": "YYYY-MM-DD", "frozen": bool, "kept": int, "replaced": int,
                   "allow_requested": bool, "allow_applied": bool}]`
    （= `加密归档源.py::log_taker_refusal` 每次守卫决策写的一行）

    判定：
      · **冻结窗内的日子出现 `replaced>0`（或 `allow_applied=True`）⇒ FAIL** ——
        这就是"拒绝覆盖被绕过"，也是把 fail-closed 关掉后必然出现的行（负例）；
      · 窗内有 `kept>0` ⇒ WARN 点名（拒绝生效中，正确行为但必须可见）；
      · 窗内**没有任何记录** ⇒ SKIP（"没有覆盖表"不等于"没被覆盖"，不许当通过）；
      · 只有窗口外的老日子有覆盖 ⇒ PASS（窗外的覆盖是设计允许的）。
    """
    _d = datetime.now(timezone.utc).date() if today is None else today
    lo = _d - timedelta(days=window_days)
    win = []
    for e in entries or []:
        try:
            d = _date.fromisoformat(str(e.get("day")))
        except (TypeError, ValueError):
            continue
        if lo <= d <= _d:
            win.append(e)
    if not win:
        return {"status": "SKIP",
                "detail": (f"近 {window_days} 天没有 taker 覆盖表记录（{C22_REFUSAL_NAME} 空或缺）"
                           f"⇒ 本次未核**拒绝覆盖是否生效**（不当通过）"),
                "extra": {"entries": 0, "window_days": window_days}}
    bad = [e for e in win if bool(e.get("frozen")) and (int(e.get("replaced") or 0) > 0
                                                        or bool(e.get("allow_applied")))]
    kept = [e for e in win if int(e.get("kept") or 0) > 0]
    n_kept = sum(int(e.get("kept") or 0) for e in kept)
    if bad:
        return {"status": "FAIL",
                "detail": (f"**冻结窗内 taker 被覆盖**：{len(bad)} 条记录（如 "
                           f"{[e.get('day') for e in bad][:5]}，合计 replaced "
                           f"{sum(int(e.get('replaced') or 0) for e in bad)} 行）⇒ "
                           f"最近 {window_days} 天拒绝覆盖是 fail-closed，窗内出现 replaced>0 "
                           f"说明守卫被绕过或 `--allow-taker-overwrite` 又在窗内生效"
                           f"（DEF-20261118-09 支路 (b)）"),
                "extra": {"bypass": bad[:5], "entries": len(win), "window_days": window_days}}
    if kept:
        return {"status": "WARN",
                "detail": (f"近 {window_days} 天 **拒绝覆盖 {n_kept} 行**（{len(kept)} 天："
                           f"{[e.get('day') for e in kept][:5]}）—— 冻结生效、既存值保留；"
                           f"台账 {C22_REFUSAL_NAME}"),
                "extra": {"refused_rows": n_kept, "entries": len(win),
                          "days_refused": [e.get("day") for e in kept][:10]}}
    return {"status": "PASS",
            "detail": (f"近 {window_days} 天 {len(win)} 条守卫决策，"
                       f"冻结窗内 replaced=0（无覆盖、无越权）"),
            "extra": {"entries": len(win), "window_days": window_days}}


def c22_semantics_verdict(day_rows: list) -> dict:
    """纯函数：**行级 `source` 反推的桶语义** ↔ `_meta.taker_semantics` 声明的一致性判定。

    `day_rows` = `[{"day": "YYYY-MM-DD", "src_mix": {source: n}, "declared": str|None}]`

    判定（**只在"反推语义唯一"时比对**，混合日不判 —— 一天里 REST 与 Vision 都写过是正常现象）：
      · 反推 = REST（全 `binance`）但声明 Vision ⇒ **FAIL**（声明与事实不符）；
      · 反推 = Vision（全 `binance-vision`）但声明 REST ⇒ **FAIL**（"声称与 REST 等价" = 最危险的那种）；
      · 反推 = Vision 且声明 Vision ⇒ **WARN**（正确声明，但必须让读者看见"不承诺与 REST 等价"）；
      · 未声明（历史日档没有该键）⇒ 不判红，只报事实；
      · 反推 = 混合 ⇒ 不判红，只报混合行数。
    """
    if not day_rows:
        return {"status": "SKIP", "detail": "近窗无 metrics_5m 行 ⇒ 语义可见化未核（不当通过）"}

    def _derive(mix: dict) -> str:
        mix = mix or {}
        has_r = any(k == C22_SEM_SRC_REST and int(v) > 0 for k, v in mix.items())
        has_v = any(k == C22_SEM_SRC_VISION and int(v) > 0 for k, v in mix.items())
        if has_r and has_v:
            return C22_SEM_MIXED
        if has_v:
            return C22_SEM_VISION
        if has_r:
            return C22_SEM_REST
        return "unknown"

    bad, vision_days, rest_days, mixed_days = [], [], [], []
    for r in day_rows:
        der = _derive(r.get("src_mix"))
        dec = r.get("declared")
        if der == C22_SEM_VISION:
            vision_days.append(r["day"])
        elif der == C22_SEM_REST:
            rest_days.append(r["day"])
        elif der == C22_SEM_MIXED:
            mixed_days.append(r["day"])
        if dec and der in (C22_SEM_REST, C22_SEM_VISION) and dec != der:
            bad.append({"day": r["day"], "declared": dec, "derived": der})
    vis_rows = sum(int(v) for r in day_rows for k, v in (r.get("src_mix") or {}).items()
                   if k == C22_SEM_SRC_VISION)
    n_rows = sum(int(v) for r in day_rows for v in (r.get("src_mix") or {}).values())
    if bad:
        return {"status": "FAIL",
                "detail": ("`_meta.taker_semantics` 声明与行级 `source` 不符："
                           + "；".join(f"{b['day']} 声明={b['declared']} 实际={b['derived']}"
                                       for b in bad[:5])
                           + "｜声明是消费方判断「能不能拿它跟 REST 比」的唯一依据，写错比不写更危险"
                             "（DEF-20261118-09 C′）"),
                "extra": {"mismatch": bad, "vision_rows": vis_rows, "scanned_rows": n_rows}}
    if not (vision_days or mixed_days):
        # 全 REST：语义就是"桶开始"，与 REST 端点同口径 ⇒ 没有需要警示的东西。
        return {"status": "PASS",
                "detail": (f"近 {C22_SEM_DAYS} 天 taker 全部来自 REST（桶开始语义，"
                           f"{n_rows:,} 行 / {len(rest_days)} 天）"),
                "extra": {"vision_rows": 0, "scanned_rows": n_rows}}
    bits = []
    if vision_days:
        bits.append(f"近 {C22_SEM_DAYS} 天有 {len(vision_days)} 天的 taker 来自 Vision 日档"
                    f"（{vis_rows:,}/{n_rows:,} 行，如 {vision_days[:3]}）⇒ **Vision 语义（尾随一桶），"
                    f"不承诺与 REST 等价**（REST 端点只保留 30 天，跨源比较前先减一桶或用 "
                    f"`_meta.taker_semantics` 判）")
    if rest_days:
        bits.append(f"另有 {len(rest_days)} 天为 REST 语义（桶开始）")
    if mixed_days:
        bits.append(f"{len(mixed_days)} 天为**混合源**（REST 与 Vision 都写过；按行 `source` 分，"
                    f"不按天判）")
    return {"status": "WARN", "detail": "｜".join(bits),
            "extra": {"vision_rows": vis_rows, "scanned_rows": n_rows,
                      "days_vision": vision_days[:10], "days_rest": rest_days[:10],
                      "days_mixed": mixed_days[:10]}}


def c22_taker_guard_verdict(day_rows: list) -> dict:
    """纯函数：把"逐日 taker 守卫凭证"折成一个判定（便于自检注入）。

    `day_rows` = `[{"day": "YYYY-MM-DD", "kept": int, "replaced": int,
                    "attested": bool, "samples": [...], "bad_meta": bool}]`
    判定顺序（先红后黄）：
      1. `C22_ATTEST_FROM` 起缺凭证 / `_meta` 坏 ⇒ **FAIL**（判据看不见 = 假绿通道）；
      2. 有 kept（语义冲突被拒绝覆盖）⇒ **WARN** 点名日与样例（正确行为，但必须可见）；
      3. 有 replaced（显式覆盖）⇒ **WARN** 点名；
      4. 其余 ⇒ **PASS**。
    """
    if not day_rows:
        return {"status": "SKIP", "detail": "无 metrics_5m 日档 ⇒ 本次未核（不当通过）"}
    late = [r for r in day_rows if str(r.get("day")) >= C22_ATTEST_FROM
            and not r.get("attested")]
    bad = [r for r in day_rows if r.get("bad_meta")]
    if late or bad:
        why = []
        if late:
            why.append(f"{C22_ATTEST_FROM} 起的日档缺 taker 守卫凭证：{[r['day'] for r in late][:5]}")
        if bad:
            why.append(f"_meta 不可解析：{[r['day'] for r in bad][:5]}")
        return {"status": "FAIL",
                "detail": ("；".join(why) + f"｜{C22_ATTEST_FROM} 起 metrics_5m 写盘必须带 "
                           f"{C22_KEY_KEPT}/{C22_KEY_REPL}（守卫被绕过就会静默覆盖，"
                           f"DEF-20261118-09）"),
                "extra": {"days_no_attest": [r["day"] for r in late],
                          "days_bad_meta": [r["day"] for r in bad],
                          "scanned": len(day_rows)}}
    kept = [r for r in day_rows if int(r.get("kept") or 0) > 0]
    repl = [r for r in day_rows if int(r.get("replaced") or 0) > 0]
    n_kept = sum(int(r.get("kept") or 0) for r in day_rows)
    n_repl = sum(int(r.get("replaced") or 0) for r in day_rows)
    if kept or repl:
        bits = []
        if kept:
            samp = []
            for r in kept:
                for s in (r.get("samples") or [])[:1]:
                    samp.append(f"{s.get('symbol')}@{s.get('ts')} 源档={s.get('new')} 保留={s.get('old')}")
            bits.append(f"源档与既存 taker 桶语义冲突 {n_kept} 行（{len(kept)} 天："
                        f"{[r['day'] for r in kept][:5]}）⇒ **已保留既存值**（不静默覆盖）；"
                        f"样例 {'；'.join(samp[:C22_SAMPLE_MAX]) or '—'}")
        if repl:
            bits.append(f"显式覆盖 --allow-taker-overwrite {n_repl} 行（{len(repl)} 天："
                        f"{[r['day'] for r in repl][:5]}）")
        return {"status": "WARN", "detail": "｜".join(bits),
                "extra": {"kept_rows": n_kept, "replaced_rows": n_repl,
                          "days_kept": [r["day"] for r in kept],
                          "days_replaced": [r["day"] for r in repl],
                          "scanned": len(day_rows)}}
    return {"status": "PASS",
            "detail": f"核了 {len(day_rows)} 个 metrics_5m 日档：无 taker 语义冲突"
                      f"（kept=0 / replaced=0；凭证齐全）",
            "extra": {"kept_rows": 0, "replaced_rows": 0, "scanned": len(day_rows)}}


# ---------------------------------------------------------------- C23 统计族长表空档
#: 已声明的 legacy-partial 空档（DEF-20261127-01）：源侧 2024-03 起把统计族并进单文件
#: `SYMBOL.metrics.gz`，只落 `metrics_5m`，`long_short` / `taker_ratio` / `open_interest`
#: 三张长表整段没有数据（同源信息没丢，在 `metrics_5m` 里）。本判据把它**显式声明**成 legacy：
#: 只有**恰好这段**可以 WARN；任何其它空档一律 FAIL（合成 2025 年缺口的回归必须红）。
#: 🔴 2026-12-20（DEF-20261209-04）：原先漏了 `open_interest`（同一个 30 个月空档，
#:    却不在循环里 ⇒ **恒静默 PASS**）。补进来后它对同一段走 WARN；其它空档照旧 FAIL。
LEGACY_GAP = {
    "long_short": ("2024-03", "2026-08"),
    "taker_ratio": ("2024-03", "2026-08"),
    "open_interest": ("2024-03", "2026-08"),
}
LEGACY_GAP_DOC = ".agents/docs/加密域数据源与完整性.md（§ 统计族长表 legacy-partial）"


def _month_range(first: str, last: str) -> list:
    """闭区间月份序列（'YYYY-MM'），first <= last。"""
    y0, m0 = (int(x) for x in first.split("-"))
    y1, m1 = (int(x) for x in last.split("-"))
    out = []
    y, m = y0, m0
    while (y, m) <= (y1, m1):
        out.append(f"{y:04d}-{m:02d}")
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return out


def month_gap_verdict(months, first: str, last: str, legacy):
    """纯函数：月度覆盖 → (status, detail)。**legacy 只豁免声明的那一段，别的空档必红。**

    `months` = 有行的月份集合（'YYYY-MM'）；`first`/`last` = 有数据的首末月（闭区间）。
    规则（DEF-20261127-01 ③④）：
      · 无缺月 ⇒ PASS；
      · 缺月集合 **恰好等于** `legacy` 段 ⇒ WARN + 写明「legacy-partial（已声明）」；
      · 其它任何缺月 ⇒ FAIL 并点名（合成 2025 年缺口的回归必须落这一支）。
    """
    got = set(months)
    want = _month_range(first, last)
    missing = [m for m in want if m not in got]
    if not missing:
        return "PASS", f"{first}~{last} 共 {len(want)} 个月连续无缺"
    if legacy:
        lo, hi = legacy
        leg = _month_range(lo, hi)
        if set(missing) == set(leg) and set(leg) <= set(want):
            return "WARN", (f"legacy-partial（已声明，见 {LEGACY_GAP_DOC}）："
                            f"{lo}~{hi} 共 {len(leg)} 个月无数据；同源信息在 metrics_5m")
    head = "、".join(missing[:6]) + ("…" if len(missing) > 6 else "")
    return "FAIL", f"{first}~{last} 有 {len(missing)} 个月无数据：{head}"


# ---------------------------------------------------------------- C24 标记价"值"完整性
# 🔴 2026-12-02（DEF-20261202-05）：RW-1 只判"字节在不在"，**看不见"值没补"** ——
#    实测 5 只退市标的 2026-11-25~30 的 90 行 `mark_price` 常 NULL 而 RW-1 全绿，就是这条静默。
#    本项直接判 **lake 里的值**：`source <> 'binance'` 的行里，`mark_price` 不许为空/非有限/<=0。
#    ⚠️ 窗口 = `@INIT`（2026-10-13）起：更早的存量（2020/2023/2025）是历史缺口，不在本判据范围
#       （由 C10 的不可愈归因分档），否则本项会永久红、失去动作性。
C24_SINCE = "2026-10-13"


def c24_mark_price_values(con, rep: Report) -> None:
    """`source <> 'binance'` 的行必须有**有效** `mark_price`（判值，不判字节）。"""
    bad = q1(con, """
        SELECT count(*) FROM funding
        WHERE CAST(funding_time AS DATE) >= ?
          AND source <> 'binance'
          AND (mark_price IS NULL OR NOT isfinite(mark_price) OR mark_price <= 0)
    """, [C24_SINCE])[0]
    tot = q1(con, """
        SELECT count(*) FROM funding
        WHERE CAST(funding_time AS DATE) >= ? AND source <> 'binance'
    """, [C24_SINCE])[0]
    if bad:
        ex = con.execute("""
            SELECT symbol, CAST(funding_time AS DATE) d, count(*) n FROM funding
            WHERE CAST(funding_time AS DATE) >= ? AND source <> 'binance'
              AND (mark_price IS NULL OR NOT isfinite(mark_price) OR mark_price <= 0)
            GROUP BY 1,2 ORDER BY 1,2 LIMIT 5
        """, [C24_SINCE]).fetchall()
        rep.add("C24", "标记价值完整性（非 REST 行的值）", "FAIL",
                f"**{bad} 行** `mark_price` 为空/无效（非 REST 行共 {tot:,} 行）；"
                f"例：{[(s, str(d), int(n)) for s, d, n in ex]} ⇒ 字节可能在原始层、"
                f"**但值没补回来**（RW-1 只判字节，看不见这一类）——"
                f"修：`加密归档源.py::fill_mark_price_from_raw()`（funding 落库后后置补值）",
                extra={"bad_rows": int(bad), "total_rows": int(tot), "since": C24_SINCE})
        return
    rep.add("C24", "标记价值完整性（非 REST 行的值）", "PASS",
            f"`source <> 'binance'` 的 {tot:,} 行（@INIT 起）`mark_price` 全部有效"
            f"（0 行为空/非有限/<=0）",
            extra={"bad_rows": 0, "total_rows": int(tot), "since": C24_SINCE})


def c23_legacy_gap(con, rep: Report) -> None:
    """C23：`long_short` / `taker_ratio` / `open_interest` 的月度空档 —— legacy 段 WARN、其它空档 FAIL。

    为什么要有（DEF-20261127-01）：C1 只判"表在且非空"，`RECENT_ONLY` 只看近端 ⇒
    2024-03~2026-08 整段 30 个月无数据可以一路全绿（跨段建面板/写因子会静默跨空档）。
    本项按**月度覆盖**判：空档必须被报出（WARN/SKIP 带原因，不许静默 PASS）。
    """
    name = "统计族长表月度空档（legacy-partial 显式声明）"
    verdicts = []
    for tab, legacy in LEGACY_GAP.items():
        try:
            rows = con.execute(
                f"SELECT strftime(ts, '%Y-%m') AS ym, count(*) AS n FROM {tab} "
                "GROUP BY 1 HAVING count(*) > 0 ORDER BY 1").fetchall()
        except Exception as e:                                   # noqa: BLE001
            verdicts.append((tab, "FAIL",
                             f"{tab}：查不到（{type(e).__name__}: {str(e)[:100]}）⇒ fail-closed"))
            continue
        if not rows:
            verdicts.append((tab, "FAIL", f"{tab}：整表无数据（不是 legacy 段，必须红）"))
            continue
        got = [r[0] for r in rows]
        st, det = month_gap_verdict(got, got[0], got[-1], legacy)
        verdicts.append((tab, st, f"{tab}：{det}"))
    if any(v[1] == "FAIL" for v in verdicts):
        st = "FAIL"
    elif any(v[1] == "WARN" for v in verdicts):
        st = "WARN"
    else:
        st = "PASS"
    rep.add("C23", name, st, "｜".join(v[2] for v in verdicts),
            extra={"tables": {v[0]: v[1] for v in verdicts}})


def c22_taker_guard(con, rep: Report) -> None:
    """C22：读事实层 `_meta` 的 taker 守卫凭证（只读；不查湖、不重算）。"""
    name = "Vision taker 桶语义守卫留痕（不静默覆盖）"
    import datetime as _d22                                       # noqa: PLC0415
    import json as _js22                                          # noqa: PLC0415
    import sys as _sys22                                          # noqa: PLC0415
    from pathlib import Path as _P22                              # noqa: PLC0415
    try:
        _sys22.path.insert(0, str(_P22(__file__).resolve().parents[1]))
        from 路径 import FACT_ROOT as _FR22                        # noqa: PLC0415
    except Exception as e:                                        # noqa: BLE001
        rep.add("C22", name, "FAIL",
                f"取不到 FACT_ROOT（{type(e).__name__}: {str(e)[:120]}）⇒ 无法核（fail-closed）")
        return
    root = _P22(_FR22) / "crypto" / "metrics_5m"
    if not root.is_dir():
        rep.add("C22", name, "SKIP", f"事实层目录不存在：{root}（不当通过）")
        return
    today = _d22.datetime.now(_d22.timezone.utc).date()
    lo = today - _d22.timedelta(days=C22_DAYS)
    rows: list = []
    for p in sorted(root.glob("*/*_meta.json")):
        day = p.name[:10]
        try:
            d = _d22.date.fromisoformat(day)
        except ValueError:
            continue
        if not (lo <= d < today):        # UTC 今天还没走完 ⇒ 不判
            continue
        if not (p.parent / f"{day}.parquet").is_file():
            continue
        try:
            m = _js22.loads(p.read_bytes().decode("utf-8"))
        except Exception:                                         # noqa: BLE001
            m = None
        md = m if isinstance(m, dict) else {}
        rows.append({"day": day,
                     "kept": int(md.get(C22_KEY_KEPT) or 0),
                     "replaced": int(md.get(C22_KEY_REPL) or 0),
                     "attested": (C22_KEY_KEPT in md or C22_KEY_REPL in md),
                     "samples": list(md.get("taker_kept_samples") or []),
                     "bad_meta": not isinstance(m, dict)})
    got = c22_taker_guard_verdict(rows)
    # ── C′ 语义可见化（2026-12-01，DEF-20261118-09）──────────────────────────────
    # 为什么放在 C22 里：守卫只管"以后别覆盖"，管不了"库里现在是什么语义"。
    # 这里按**行级 `source`**（唯一事实来源）反推近 30 天的桶语义，与 `_meta.taker_semantics`
    # 声明比对；Vision 语义的日子必须让读者看见"不承诺与 REST 等价"。
    sem_rows: list = []
    try:
        _lo = today - _d22.timedelta(days=C22_SEM_DAYS)
        _mix: dict = {}
        for _d, _s, _n in con.execute(
                "SELECT CAST(ts AS DATE) AS d, source, count(*) AS n FROM metrics_5m "
                "WHERE ts >= CAST(? AS TIMESTAMP) GROUP BY 1, 2",
                [f"{_lo:%Y-%m-%d}"]).fetchall():
            _mix.setdefault(str(_d), {})[str(_s)] = int(_n)
    except Exception as e:                                        # noqa: BLE001
        rep.add("C22", name, "FAIL",
                f"读业务层 metrics_5m 的 `source` 构成失败（{type(e).__name__}: {str(e)[:120]}）"
                f"⇒ 语义可见化判不了（fail-closed，DEF-20261118-09 C′）")
        return
    _declared = {r["day"]: None for r in rows}
    for p in sorted(root.glob("*/*_meta.json")):
        _d = p.name[:10]
        if _d not in _declared:
            continue
        try:
            _m = _js22.loads(p.read_bytes().decode("utf-8"))
        except Exception:                                         # noqa: BLE001
            continue
        if isinstance(_m, dict):
            _declared[_d] = _m.get(C22_SEM_KEY)
    for _d in sorted(_mix):
        sem_rows.append({"day": _d, "src_mix": _mix[_d], "declared": _declared.get(_d)})
    semgot = c22_semantics_verdict(sem_rows)
    # ── 支路 (b)：**覆盖表可验**（近 30 天拒绝覆盖台账）──────────────────────────────
    # 与语义可见化是两件事：语义说"现在是什么"，覆盖表说"我们有没有让源档把它盖掉"。
    _env_sd = os.environ.get("ADATA_STATE_DIR")
    _sd = Path(_env_sd) if _env_sd else (Path(__file__).resolve().parents[3] / "_state")
    _lp = _sd / "crypto" / C22_REFUSAL_NAME
    _entries: list = []
    _bad_lines = 0
    if _lp.is_file():
        try:
            for _line in _lp.read_text(encoding="utf-8", errors="replace").splitlines():
                if not _line.strip():
                    continue
                try:
                    _entries.append(_js22.loads(_line))
                except Exception:                                 # noqa: BLE001
                    _bad_lines += 1
        except OSError as e:                                      # noqa: BLE001
            rep.add("C22", name, "FAIL",
                    f"读覆盖表失败（{_lp}：{type(e).__name__}: {e}）⇒ 拒绝覆盖不可验（fail-closed）")
            return
    refgot = c22_refusal_verdict(_entries, today=today)
    if _bad_lines:
        refgot["detail"] += f"｜⚠ 覆盖表有 {_bad_lines} 行解析失败（已跳过，行数不全）"
    _rank = {"FAIL": 3, "WARN": 2, "PASS": 1, "SKIP": 0}
    _st = max((got, semgot, refgot), key=lambda g: _rank[g["status"]])["status"]
    _parts = [got["detail"]]
    for _label, _g in (("语义", semgot), ("覆盖表", refgot)):
        if _g["status"] != "SKIP":
            _parts.append(f"{_label}：" + _g["detail"])
    _detail = "｜".join(_parts)
    _extra = dict(got.get("extra") or {})
    _extra["semantics"] = semgot.get("extra") or {}
    _extra["refusals"] = refgot.get("extra") or {}
    _extra["refusal_log"] = str(_lp)
    rep.add("C22", name, _st, _detail, extra=_extra)


# ---------------------------------------------------------------- C2 唯一键

#: C2 的**真分批**：两道上限同时生效。
#:   · `C2_ROW_BUDGET` = 每块最多喂 **多少行**（**主上限**，2026-11-10 加）；
#:   · `C2_MAX_SYMBOLS` = 每块最多 **多少只标的**（工程上限，不是内存护栏 —— 见该常量注释）。
#:
#: 🔴 为什么从"按只数"改成"按行数"（2026-11-10，本轮 OOM 定性的直接产物）：
#:    旧口径 `C2_CHUNK = 20 只` 的前提是"20 只 ≈ 2,600 万行"—— 那是**全库平均值**。
#:    实测 `kline`：**行数最多的 20 只 1m 合计 7,142 万行**（单只最多 481 万行/全档），
#:    该块峰值 duckdb 内存 **3,815 MB**，离 `memory_limit=4GB` 只剩 1 步 ——
#:    2026-11-10 10:19 的 b8 就在这个位置抛
#:    `OutOfMemoryException: could not allocate block of size 256.0 KiB (3.1 GiB/3.7 GiB used)`
#:    （**不是**上限太低：同一天同一份代码 13:00 复跑 267.9s 通过 ⇒ 是"贴着天花板 + 块组成不确定"）。
#:    块组成为什么会不确定：旧代码取标的用 `SELECT DISTINCT symbol FROM kline`（**没有 ORDER BY**），
#:    哪 20 只被凑成一块由执行计划决定 ⇒ 相邻两次运行的内存峰值可以差到 OOM 与否。
#:    改成按行数装箱后，块大小**与数据分布无关**：最大块 2,389 万行、实测整轮 c2_unique
#:    **245.4s / 峰值 duckdb 内存 1.82 GiB**（旧写法最坏块 3,815 MB）—— 占 4 GiB 上限的 46%，
#:    余量 ~1.9 GiB，且块组成逐次可复现。
#:    ⚠️ 判据语义一个字没改：仍是"同一键出现两次算一次重复"，只是每块喂多少行有了硬上限。
C2_ROW_BUDGET = 24_000_000

#: 每块最多带多少只标的 —— **纯工程上限**（`IN (...)` 列表长度/绑定开销），**不是内存护栏**；
#: 内存由 `C2_ROW_BUDGET` 兜（所以这里给得宽）。600 = 当前 529 只全塞一块也够，
#: 好处是小表（funding/open_interest/…，合计 2.2M 行以下）从 27 次查询降到 1 次
#: —— 实测省 ~70s；按只数切小表**没有任何内存意义**，只是把 27 次固定开销白付一遍。
C2_MAX_SYMBOLS = 600

#: `C2_ROW_BUDGET` 的**实测上限（棘轮）**：分批预算不许越过它 —— 越过就是"把内存上限当补丁用"
#: 的另一副面孔（**放大分批**去换速度，峰值内存随之回到天花板）。
#:   · 24,000,000 行 @ `memory_limit='4GB'`（= **3.7 GiB**，见 `connect()`）= 实测**安全**：
#:     2026-11-10 隔离复跑 235.2s / 进程峰值 RSS **2,114 MB** / duckdb 侧最大块 23,889,621 行；
#:   · 对照（同一上限、同一份数据）**旧口径**（按 20 只分批、块组成随机）峰值 RSS **4,432 MB**
#:     ⇒ 贴着 3.7 GiB 天花板；08:15 批处理那轮就是在这里抛
#:     `OutOfMemoryException: could not allocate block of size 256.0 KiB (3.1 GiB/3.7 GiB used)`。
#: 🔴 **要抬它必须重测并把读数写进这段注释 + 同步抬 raise（本文件 `c2_unique` 的 preflight）**：
#:    抬预算 = 改内存契约，`--selftest` 有一条用例专门钉住这件事（见 `_selftest_db_cases` C2★）。
#: ⚠️ 它不是**判据阈值**（C2 判的是"同一键有没有出现两次"，与该数值无关）；
#:    动它不改变任何"什么算合格"，只改变"判据自己会不会先被内存打死"。
C2_ROW_BUDGET_MAX = 24_000_000


def c2_pack(sizes, row_budget: int = C2_ROW_BUDGET,
            max_symbols: int = C2_MAX_SYMBOLS) -> list[list[str]]:
    """**纯函数**：把 `[(标的, 行数)]` 按行数预算贪心装成若干块（`--selftest` 直接覆盖）。

    它只决定"一次喂多少行给 SQL"，**不参与判据** —— 但必须保证 **全覆盖 + 不重叠**：
    少装一只就少扫一只的键，那只标的的重复会漏掉（C2 假绿）。
    单只自身就超预算时**独占一块**（宁可一块大，也不许跳过）。

    边界都用例子钉住（`_selftest_db_cases` ㊆/㊇）：
      `c2_pack([("A",5),("B",5),("C",5),("D",5),("E",5),("F",5)], row_budget=10)` ⇒ 3 块；
      `c2_pack([("X",99),("Y",1)], row_budget=10)` ⇒ `[["X"], ["Y"]]`（X 独占，Y 不被吞）。
    """
    out: list[list[str]] = []
    cur: list[str] = []
    acc = 0
    for sym, n in sizes:
        if cur and (acc + int(n) > row_budget or len(cur) >= max_symbols):
            out.append(cur)
            cur, acc = [], 0
        cur.append(sym)
        acc += int(n)
    if cur:
        out.append(cur)
    return out


def c2_unique(con, rep: Report, *, row_budget: int = C2_ROW_BUDGET,
              max_symbols: int = C2_MAX_SYMBOLS) -> None:
    # 🔴 preflight（2026-11-10）：分批预算越过实测上限 ⇒ **当场拒绝**，让它变成一条写明原因的
    #    红（`Report.step` 翻成 fail-closed FAIL），而不是跑到一半 OOM、把整轮判据一起拖成
    #    "判据未跑完"。抬上限的唯一合法路径 = 重测峰值内存 + 同步改 `C2_ROW_BUDGET_MAX`
    #    （见该常量注释）。判据语义零改动：拒绝的是"怎么分批"，不是"判什么"。
    if int(row_budget) > C2_ROW_BUDGET_MAX:
        raise ValueError(
            f"C2 分批预算 {int(row_budget):,} 行 > 实测上限 {C2_ROW_BUDGET_MAX:,} 行"
            f"（memory_limit=4GB=3.7 GiB 下的实测安全值）—— 抬高须重测峰值内存并同步改 "
            f"C2_ROW_BUDGET_MAX；不许用放大分批换速度")
    bad = []
    note = ""                       # kline 的分块实数（写进判词，下一轮一眼看出分块有没有退化）
    # 🔴 2026-10-25 改实现（语义不变）：原写法对**全表**做 `count(DISTINCT (symbol,freq,ts))`，
    #    加密全量补齐后 `kline` 从 2.8 亿涨到 **7.07 亿行** ⇒ 哈希整表直接 OOM
    #    （实测 `OutOfMemoryException … 7.4 GiB/7.4 GiB used`，2026-10-25 07:21）。
    #    改成**按第一个键列分桶**：每组（=一只标的）内算 `count(*) - count(DISTINCT 其余键)`，
    #    再求和。判据语义逐字不变（仍然是"同一键是否出现两次"），只是把不可控的大哈希
    #    拆成 528 个可控的小哈希（1m 单只约 130 万行）。
    for tab, keys in (("kline", ("symbol", "freq", "ts")),
                      ("funding", ("symbol", "funding_time")),
                      ("open_interest", ("symbol", "period", "ts")),
                      ("long_short", ("symbol", "kind", "period", "ts")),
                      ("taker_ratio", ("symbol", "period", "ts"))):
        if len(keys) == 1:
            n = q1(con, f"SELECT count(*) - count(DISTINCT {keys[0]}) FROM {tab}")[0]
        else:
            # ⚠️ 仅仅 `GROUP BY symbol` **不管用**（2026-10-25 实测仍 OOM：DuckDB 的
            #   分组聚合会把所有组的 DISTINCT 中间状态同时留在内存里，7 亿行照样炸）。
            #   必须**真分批**。
            # ⚠️ 分组的第二列必须带上**剩下的键**（`GROUP BY symbol, freq`），让每组的 DISTINCT
            #   只对 `ts` 做 —— 实测同判据下 `count(DISTINCT ts) GROUP BY symbol,freq`
            #   比 `count(DISTINCT (freq,ts)) GROUP BY symbol` **快 13%**（145s vs 166s，
            #   9.35 亿行/chunk=20 @4GB；struct 哈希比 int64 慢）。
            #   两式**逐位等价**：键 = (symbol) × (其余键)，重复数 = Σ各组 (行数 − 组内不同键数)。
            #   这里分组 = **除最后一列外的全部键**（`kline` → `(symbol,freq)`、`funding` → `(symbol)`），
            #   DISTINCT 只对**最后一列**（一律是时间戳 `ts`/`funding_time`）做。
            # 🔴 2026-11-10：分批的**依据换成行数**（旧口径"20 只"把行数当成均匀的 —— 实测
            #   最重的 20 只 1m 有 7,142 万行，是平均值的 2.6 倍，峰值 3,815 MB ⇒ 贴天花板）。
            #   行数从 `count(*) GROUP BY 标的` 取：DuckLake 走元数据作答（实测 kline 9.5 亿行
            #   只要 2.2s / 230 MB），比再扫一遍全表便宜得多。
            sizes = [(r[0], int(r[1])) for r in con.execute(
                f"SELECT {keys[0]} AS s, count(*) AS n FROM {tab} "
                f"WHERE {keys[0]} IS NOT NULL GROUP BY 1 ORDER BY 2 DESC").fetchall()]
            grp = ", ".join(keys[:-1])
            dist = keys[-1]
            parts = c2_pack(sizes, row_budget=row_budget, max_symbols=max_symbols)
            n = 0
            for part in parts:
                ph = ",".join("?" * len(part))
                n += q1(con, f"""
                    SELECT coalesce(sum(dup), 0) FROM (
                      SELECT {grp}, count(*) - count(DISTINCT {dist}) AS dup
                        FROM {tab} WHERE {keys[0]} IN ({ph})
                       GROUP BY {grp})""", part)[0]
            if tab == "kline":
                _sz = dict(sizes)
                note = (f"（kline 分 {len(parts)} 块 / 最大块 "
                        f"{max((sum(_sz[s] for s in p) for p in parts), default=0):,} 行"
                        f"，上限 {row_budget:,} 行·{max_symbols} 只）")
        if n:
            bad.append(f"{tab} 重复 {n}")
    if bad:
        rep.add("C2", "唯一键无重复", "FAIL", "；".join(bad) + note)
    else:
        rep.add("C2", "唯一键无重复", "PASS", "5 张时序表键唯一" + note)


# ---------------------------------------------------------------- C3 周期连续性

#: 各周期**一个完整 UTC 日**应有的根数（7×24，无休市）—— C3 的期望值表。
#:
#: 🔴 **键集必须与 `落地\加密日更.py::DEFAULT_FREQS` 全等**（2026-10-17 起由 **C9** 机械判定）：
#:   · 产线在维护、这里没有 ⇒ 本函数的 `want is None ⇒ continue` 会让**这一档整档不判**
#:     （4h 就是带着这个盲区进来的：库里 224 万行、2023-09-01 起，而 C3 从没看过它一眼）；
#:   · 这里有、产线不维护 ⇒ 判据在看一个没人管的档（2026-10-15 的 30m：只有 29 只、
#:     停在 10-14 20:00，三处看门狗全绿）。
#: 4h/8h 取值 = 24h ÷ 桶长（4 / 8）⇒ 6 / 3；桶对齐实测 = UTC 0/4/8/12/16/20 与 0/8/16
#: （10-17 只读探针，见 `工作区\日更加中频周期_20261017\_证据\探针_4h8h_改前.txt` §2）。
BARS_PER_DAY = {"1m": 1440, "5m": 288, "15m": 96, "30m": 48, "1h": 24,
                "4h": 6, "8h": 3, "1d": 1}


#: 「根数不足」的四类归因（2026-10-30，老板「继续，完善好」）。修法各不相同，不许混报。
SHORT_FACT_STALE = "fact_stale"      # 原始层载荷 > 库 ⇒ 事实层落后，重做即可
SHORT_RAW_MISSING = "raw_missing"    # 原始层无分片 + 账本无据 ⇒ 覆盖问题
SHORT_BASELINE_ONLY = "baseline_only"  # 原始层无分片 + 账本 ok ⇒ 基线数据，不可重建
SHORT_SOURCE_HALF = "source_half"    # 载荷 == 库 ⇒ 源侧就这些（半天/恢复首日）


def attribute_short_gaps(items, probe, ledger_has) -> dict:
    """纯函数：把「根数不足」的 `(sym, freq, day, n)` 归成四类。

    `probe(sym, freq, day) -> int | None`：原始层该日该档的载荷根数（None = 无分片）。
    `ledger_has(sym, freq, day) -> bool`：`import_log` 里有没有该单元的 unit 行。

    分类（顺序即优先级）：
      · `probe is None and not ledger_has` ⇒ **raw_missing**（从没跑过那次取数）
      · `probe is None and ledger_has`     ⇒ **baseline_only**（跑过、但原始层没分片
        ⇒ 数据只能来自旧库基线；物理不可重建，**不是缺口**）
      · `probe > n`                        ⇒ **fact_stale**（原始层更多 ⇒ 事实层落后，可修）
      · `probe <= n`                       ⇒ **source_half**（源侧就这些）
    """
    out = {SHORT_FACT_STALE: [], SHORT_RAW_MISSING: [],
           SHORT_BASELINE_ONLY: [], SHORT_SOURCE_HALF: []}
    for it in items:
        sym, freq, day, n = it[0], it[1], it[2], int(it[3])
        got = probe(sym, freq, day)
        if got is None:
            out[SHORT_RAW_MISSING if not ledger_has(sym, freq, day)
                else SHORT_BASELINE_ONLY].append(tuple(it))
        elif int(got) > n:
            out[SHORT_FACT_STALE].append(tuple(it) + (int(got),))
        else:
            out[SHORT_SOURCE_HALF].append(tuple(it) + (int(got),))
    return out


def delisting_explains_short(day, delivery_date, sym_first, sym_last) -> bool:
    """「根数不足」是否由**退市**解释（Lead 2026-11-11 ①）。True = **不算异常**。

    🔴 起因（实测 2026-11-10）：`1000000BOBUSDT` / `PROMPTUSDT` / `PUMPBTCUSDT` 在
    2026-10-05 09:00 退市，purge 清掉退市后的假零量尾后，该日 1m 只剩 540/541 根
    （全天 1440）⇒ C3 判「根数不足·标了可重建却无原始层」**真异常** —— 但原始层分片在、
    `rebuildable=true` 也是对的，**少的是退市后那段本来就不存在的行情**。

    **三条边界（缺一条就退回判红）**：
      ① `delivery_date` 必须存在；**空 ⇒ False**（负例 B：无退市日 ⇒ 仍判异常）
      ② `day <= delivery_date`（退市日当天或之前；之后的数据本就该没有）
      ③ **首根到 delivery 连续**：`sym_last` 必须 ≥ `delivery_date` 的日期
         （即数据确实覆盖到退市日）⇒ **中间有空洞 / 数据没到退市日 ⇒ False**（负例 A）
    ⚠️ 只豁免「**末段**不足」，**不豁免"中间缺"** —— 中间缺由「整天缺失」那几桶管，
       本函数只管"当天根数没满"。
    """
    if delivery_date is None:
        return False                      # ① 无退市日 ⇒ 不豁免（负例 B）
    try:
        _dd = delivery_date.date() if hasattr(delivery_date, "date") else delivery_date
        _d = day if hasattr(day, "year") else _date.fromisoformat(str(day)[:10])
    except Exception:                                     # noqa: BLE001
        return False
    if _d > _dd:
        return False                      # ② 退市日之后 ⇒ 不豁免（那时本就没有数据）
    if sym_last is None:
        return False                      # ③ 拿不到末根 ⇒ fail-closed
    try:
        _last = sym_last if hasattr(sym_last, "year") else _date.fromisoformat(str(sym_last)[:10])
    except Exception:                                     # noqa: BLE001
        return False
    if _last < _dd:
        return False                      # ③ 数据没覆盖到退市日 ⇒ 可能是真断供（负例 A 的近亲）
    return True


def _sym_delivery(con, sym: str):
    """`symbol_meta.delivery_date`（TIMESTAMP）；读不到/无此列 ⇒ None（fail-closed）。"""
    try:
        r = con.execute("SELECT try_cast(delivery_date AS TIMESTAMP) FROM symbol_meta "
                        "WHERE symbol=?", [sym]).fetchone()
        return r[0] if r else None
    except Exception:                                     # noqa: BLE001
        return None


def _sym_bar_range(con, sym: str, freq: str):
    """该标的该档的 `(首根日, 末根日)`；拿不到 ⇒ (None, None)。"""
    try:
        r = con.execute("SELECT min(CAST(ts AS DATE)), max(CAST(ts AS DATE)) FROM kline "
                        "WHERE symbol=? AND freq=?", [sym, freq]).fetchone()
        return (r[0], r[1]) if r and r[0] else (None, None)
    except Exception:                                     # noqa: BLE001
        return (None, None)


def _meta_rebuildable(sym: str, freq: str, day: str) -> bool | None:
    """事实层该单元的 `_meta.rebuildable`；读不到返回 None（当"未知"⇒ 仍判红，fail-closed）。"""
    import json as _js                                   # noqa: PLC0415
    from pathlib import Path as _P                       # noqa: PLC0415
    try:
        # ⚠️ 必须显式把 `scripts/v2` 加进 sys.path —— 第一版没加，`from 路径 import ...`
        #    抛 ModuleNotFoundError 被 `except` 吞掉 ⇒ 探针恒返回 None ⇒ 20 个"基线不可重建"
        #    被误判成"标了可重建却无原始层"的**真异常**（fail-closed 方向安全，但归因错了）。
        import sys as _sys                               # noqa: PLC0415
        _sys.path.insert(0, str(_P(__file__).resolve().parents[1]))
        from 路径 import FACT_ROOT as _FR                 # noqa: PLC0415
    except Exception:                                    # noqa: BLE001
        return None
    p = _P(_FR) / "crypto" / "kline" / str(freq) / str(day)[:7] / f"{day}.parquet"
    if not p.is_file():
        return None
    try:
        # ⚠️ 事实层的 meta 命名是 `<date>_meta.json`（**不是** `<date>.parquet_meta.json`）——
        #    第一版直接 `str(p) + "_meta.json"` 拼成了后者，永远读不到 ⇒ 探针恒 None。
        m = _js.loads((p.parent / f"{day}_meta.json").read_bytes().decode("utf-8"))
    except Exception:                                    # noqa: BLE001
        return None
    v = m.get("rebuildable")
    return bool(v) if v is not None else None


def _raw_day_bars(sym: str, freq: str, day: str) -> int | None:
    """原始层该 `(标的,档,日)` 能解析出多少根；**None = 无分片**（不解压别人的日子）。

    `_RawStore.read()` 返回**原始字节**（不是解析后的行）⇒ 这里按首字节判格式：
    `[` = JSON（`parse` 后取 `openTime`），否则 = CSV（首列 `openTime`）。
    ⚠️ 分片可能是**宽段**（跨多日）⇒ 必须按当日过滤，否则会把别的日子算进来。
    """
    import json as _js                                   # noqa: PLC0415
    from datetime import datetime as _dt, timezone as _tz  # noqa: PLC0415
    import _cryptosrc as _CS                             # noqa: PLC0415
    try:
        raw = _CS._RawStore("crypto").read(str(day), f"{sym}.klines.{freq}")
    except Exception:                                    # noqa: BLE001
        return None
    if not raw:
        return None
    try:
        txt = raw.decode("utf-8", "replace").lstrip() if isinstance(raw, (bytes, bytearray)) else str(raw).lstrip()
    except Exception:                                    # noqa: BLE001
        return None
    lo = _dt.fromisoformat(str(day)).replace(tzinfo=_tz.utc)
    hi = lo.replace(hour=0) + __import__("datetime").timedelta(days=1)
    n = 0
    try:
        if txt.startswith("["):
            arr = _js.loads(txt)
            for row in arr:
                ms = int(row[0]) if row and str(row[0]).lstrip("-").isdigit() else None
                if ms is None:
                    continue
                t = _dt.fromtimestamp(ms / 1000, _tz.utc)
                if lo <= t < hi:
                    n += 1
        else:
            for ln in txt.splitlines():
                p = ln.split(",")
                if not p or not p[0].strip().lstrip("-").isdigit():
                    continue
                t = _dt.fromtimestamp(int(p[0]) / 1000, _tz.utc)
                if lo <= t < hi:
                    n += 1
    except Exception:                                    # noqa: BLE001
        return None
    return n


def c3_minute_continuity(con, rep: Report, symbols: list, *, use_baseline: bool = True) -> None:
    r"""**逐周期**的日完整性。

    🔴 **为什么从"只查 1m"扩成"逐周期"**（2026-10-04 实盘保真轮）：原判据只看 `freq='1m'`，
    而 1m 当时只有 21 只 —— 于是**528 只的 1h/1d 没有任何日级看门狗**。实测后果：
    `2026-10-03` 有 **484 只 1h 只落了 4 根**（00:00~03:59）、它们的 1d 蜡烛就只覆盖这 4 小时
    （WLDUSDT 的 1d 量比同日 1m 汇总少 **683%**），而当时三处看门狗（C3 只查 1m / C7 只看水位）
    **全都看不见**。1h/1d 恰恰是横截面策略的主力粒度 ⇒ 这个盲区会直接进信号。

    判据分档（与账本对齐，避免"每天 00:00~07:00 UTC 必然假红"）：
      · `partial` / `fail` ⇒ WARN（账本自己说了没落全，日更会重取）
      · `ok` ⇒ FAIL，档位 = **「取了但缺」**（丢条问题：查落地）
      · **账本无此行（None）** ⇒ FAIL，档位 = **「从未尝试」**（覆盖问题：加轮转/加预算）
      · 当日（UTC 未走完）与各标的**首日**豁免

    🔴 **Q12(a)（2026-10-15，工单 §2，老板已批）**：上面后两档**原来合成一个数**
    （"整天缺失（账本无据/ok）"）⇒ 从报告里看不出该"加轮转"还是"查丢条"。现按
    `split_gaps` 拆成两只桶分别报数，**两桶都仍判 FAIL**（拆分只改变报数，不改变松紧）。
    实测依据：本仓 2026-10-14 那 127 个整天缺失，是用**临时探针**才定性成"从未尝试"的
    （`工作区\期货链路修复_20261014\_probe_c3_source_vs_db.py`：源各 97 行、库 0 行）
    —— 判据本身做不到，这就是要拆的理由。

    🔴 **Q10(c)（同日）**：再把"整天缺失"个数与**上一轮基线**比，**不降反升 ⇒ 判红**
    （只能比基线：正在补的时候绝对值本来就大）。基线 = `BASELINE_PATH` 的 JSON，
    由本函数在末尾**原子写**回；首轮无基线只写不判（见 `compare_baseline`）。
    """
    today = datetime.now(timezone.utc).date()
    # 只判到 `今天 - LATEST_DAY_GRACE_DAYS`（老板 2026-10-21 批准；见该常量的注释）
    graded_end = today - timedelta(days=LATEST_DAY_GRACE_DAYS)
    def _norm_day(x):
        """`import_log.trade_date` 可能是 date 也可能是 str ⇒ 统一成 date。"""
        return x if isinstance(x, _date) else _date.fromisoformat(str(x)[:10])

    led = {(r[0], r[1], _norm_day(r[2])): r[3] for r in con.execute(
        "SELECT symbol, freq, trade_date, status FROM import_log "
        "WHERE dataset='kline'").fetchall()}

    # 🔴 **2026-10-25（DEF-20261025-01）改执行方式，判据口径一个字未动**：
    #    原写法把 `GROUP BY symbol,freq,ts::DATE` 的 **391.9 万行** 结果 `fetchall()` 进 Python，
    #    再在 Python 里逐 freq 遍历两遍；紧接着还逐 freq 跑一条 `DISTINCT symbol,ts::DATE` +
    #    `generate_series` 的 LEFT JOIN（**每档一次全表扫描**）。八档 9.35 亿行下实测：
    #    C3 单独跑 **82.8s / 峰值 3.6GB**（其中"取回 391.9 万行"一步 16.1s / 2.2GB，
    #    且这份 Python 列表在后面的 8 次全表扫描期间**一直活着**）。
    #    现改成：**一趟扫描 → 临时表 `_qc_kline_day`（每 (标的,周期,日) 一行 = 391.9 万行留在库里）
    #    → 所有判断（首日豁免/根数不足/整天缺失）都在 SQL 里 join 这张表派生**。
    #    异常项才回 Python（实测 400~1700 行），峰值降到 1GB 以内、墙钟降到 ~30s。
    _t = time.perf_counter()
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE _qc_kline_day AS
        SELECT symbol, freq, ts::DATE AS d, count(*) AS n
          FROM kline
         WHERE (? = [] OR symbol IN (SELECT unnest(?)))
         GROUP BY 1, 2, 3
        """, [symbols, symbols])
    rep.step_ms["c3_台账扫描"] = int((time.perf_counter() - _t) * 1000)
    n_groups = q1(con, "SELECT count(*) FROM _qc_kline_day")[0]
    if not n_groups:
        rep.add("C3", "周期连续性", "SKIP", "无 K 线数据")
        return
    #: 判据表 → SQL VALUES（`BARS_PER_DAY` 是本文自有常量，键值都安全，无注入面）
    _want_sql = ", ".join(f"('{f}', {int(n)})" for f, n in BARS_PER_DAY.items())

    # Q12(a)：**先收原始缺口项，最后统一按账本分档**（不再在循环里就地判 pending/real ——
    # 那样把"账本无据"与"账本 ok"合并成一个 bad_real/miss_real，正是要拆掉的那个混口径）。
    #
    # ① 根数不足 = 该 (标的,周期,日) 的根数 ≠ 该周期应有根数。
    # ⚠️ **首日豁免必须逐标的**（首版写成"全库首日"⇒ 上线日晚于 2024-10-02 的标的
    # 全部被误判成"根数不足"：实测列出 0GUSDT 2025-09-17 只有 9 根 —— 那正是它的上线日，
    # 交易所当天本来就只有半天数据）。判据：该 (标的,周期) 的**自身首日**（`first.d0`）。
    # ⚠️ 排序 `freq, symbol, d` 与原实现（`sorted(by_freq)` + 逐 freq 的 (sym,d)）逐位一致 ——
    #    报告里的"例：[…]"是 `bad_never[:3]`，顺序变了会让人误以为缺口集合变了。
    bad_items = [(r[0], r[1], str(r[2]), r[3]) for r in con.execute(
        f"""
        WITH want(freq, n) AS (VALUES {_want_sql}),
             first AS (SELECT symbol, freq, min(d) AS d0 FROM _qc_kline_day GROUP BY 1, 2)
        SELECT t.symbol, t.freq, t.d, t.n
          FROM _qc_kline_day t
          JOIN want w ON w.freq = t.freq
          JOIN first f ON f.symbol = t.symbol AND f.freq = t.freq
         WHERE t.n <> w.n AND t.d < DATE '{graded_end}' AND t.d <> f.d0
         ORDER BY t.freq, t.symbol, t.d
        """).fetchall()]

    # ② 整天缺失：标的自身跨度内、且 < 判据日的每一天都必须存在。
    # 先用「跨度天数 vs 实有天数」把**没有洞的 (标的,周期)** 整体剪掉（这是**精确等价**的剪枝：
    # 区间 [d0,d1] 内的天数 = date_diff+1，等于实有行数 ⇒ 一天不缺），再只对真有空缺的跨度
    # 展开 `generate_series` —— 与原来"每档全表扫 + 全跨度展开"结果逐项相同，但只生成几万个日期。
    miss_items = [(r[0], r[1], str(r[2])) for r in con.execute(
        f"""
        WITH want(freq, n) AS (VALUES {_want_sql}),
             span AS (SELECT symbol, freq, min(d) AS d0, max(d) AS d1 FROM _qc_kline_day GROUP BY 1, 2),
             have_n AS (SELECT symbol, freq, count(*) AS n FROM _qc_kline_day GROUP BY 1, 2),
             cand AS (
               SELECT s.symbol, s.freq, s.d0, s.d1
                 FROM span s
                 JOIN want w ON w.freq = s.freq
                 JOIN have_n h ON h.symbol = s.symbol AND h.freq = s.freq
                WHERE date_diff('day', s.d0, s.d1) + 1 > h.n
             ), expect AS (
               SELECT symbol, freq, CAST(unnest(generate_series(
                          CAST(d0 + INTERVAL 1 DAY AS TIMESTAMP),
                          CAST(d1 AS TIMESTAMP), INTERVAL 1 DAY)) AS DATE) AS d
                 FROM cand
             )
        SELECT e.symbol, e.freq, e.d
          FROM expect e
          LEFT JOIN _qc_kline_day t
                 ON t.symbol = e.symbol AND t.freq = e.freq AND t.d = e.d
         WHERE t.d IS NULL AND e.d < DATE '{graded_end}'
         ORDER BY e.freq, e.symbol, e.d
        """).fetchall()]
    #: 逐 freq 的 (标的,日) 组数 —— PASS 分支的"f 组/根"事实行要它（原来从 rows 里 len(rs) 数）
    by_freq_n = {r[0]: r[1] for r in con.execute(
        "SELECT freq, count(*) FROM _qc_kline_day GROUP BY 1").fetchall()}

    # 🔴 2026-10-05 review CRYPTO-DATA-03：1d 的 want == 1 ⇒ n == want 恒真，「根数不足」
    # 对 1d 永不触发（被截断成 4 小时的 1d 蜡烛同样是 1 根）。补一条**独立对照**：
    # 某日 1h 满 24 根时，该日 1d 的量必须与 1h 合计一致（容忍 10%）。
    # 阈值实测：0.99 ⇒ 65 例（全为 2024-10-28 的 1%~2% 源侧差，属噪声）；
    #          0.90 ⇒ 2 例（同为该日 0.977/0.983）⇒ 取 0.90 只抓量级性截断。
    #
    # 🔴 2026-10-22：**要先摘掉「源侧结构缺段」账本里的条目再判** —— 实测有一类
    # 源侧自己就不一致的日子（BSVUSDT 2023-11-10：API 1d = 288,503.1，而同日 1h 合计
    # 393,478.5 ⇒ 换着取也一样），那不是我们丢数。账本机制与 C3 的日完整性共用一份。
    _sg_early = load_source_gaps()
    d1_trunc = [r for r in con.execute(
        "WITH h AS (SELECT symbol, ts::DATE d, count(*) n, sum(volume) v FROM kline "
        "WHERE freq='1h' GROUP BY 1,2 HAVING count(*)=24) "
        "SELECT k.symbol, k.ts::DATE d, k.volume, h.v FROM kline k "
        "JOIN h ON h.symbol = k.symbol AND h.d = k.ts::DATE "
        "WHERE k.freq='1d' AND k.volume < h.v * 0.90 ORDER BY 1,2").fetchall()
        if not gap_exempt(_sg_early, r[0], "1d", str(r[1]))]
    try:
        d1_late = con.execute(
            "WITH s AS (SELECT symbol, CAST(min(ts) AS DATE) d0 FROM kline "
            "WHERE freq='1d' GROUP BY 1), "
            "m AS (SELECT symbol, try_cast(onboard_date AS DATE) ob FROM symbol_meta) "
            "SELECT count(*) FROM s JOIN m USING(symbol) "
            "WHERE m.ob IS NOT NULL AND s.d0 > m.ob + INTERVAL 30 DAY").fetchone()[0]
    except Exception:  # noqa: BLE001
        d1_late = 0

    # ── Q12(a)：按账本把缺口分成「从未尝试 / 取了但缺 / 已知未落全」 ────────────────────
    # 🔴 先摘掉「源侧结构缺段」（老板 2026-10-21 批准；账本见 `load_source_gaps`）——
    #    这些段源侧本来没有数据，补不出来；但账本本身有问题（缺 reason/evidence）就判红。
    n_exempt = 0
    try:
        _sg = load_source_gaps()
        if _sg:
            _b0, _m0 = len(bad_items), len(miss_items)
            bad_items = [x for x in bad_items if not gap_exempt(_sg, x[0], x[1], x[2])]
            miss_items = [x for x in miss_items if not gap_exempt(_sg, x[0], x[1], x[2])]
            n_exempt = (_b0 - len(bad_items)) + (_m0 - len(miss_items))
    except ValueError as ex:
        rep.add("C3", "周期连续性", "FAIL", f"源侧缺段账本不合法：{ex}")
        return
    bb = split_gaps(led, bad_items)          # 根数不足
    mb = split_gaps(led, miss_items)         # 整天缺失
    miss_never, miss_broken, miss_pending = mb[NEVER], mb[BROKEN], mb[PENDING]
    bad_never, bad_broken, bad_pending = bb[NEVER], bb[BROKEN], bb[PENDING]
    # 🔴 2026-10-30（老板「继续，完善好」）：**`baseline_only` 按 `_meta.rebuildable` 分流**。
    #    `rebuildable=false` = 已登记"不可重建"（AGENTS：crypto 历史物理不可再生）
    #    ⇒ 记 WARN、**不判红**（判它就等于要求物理做不到的事）；但**必须报出来**，不许静音。
    #    `rebuildable=true` 却找不到原始层 ⇒ **仍判红**（标签与事实矛盾，是真异常）。
    _base_warn, _base_red, _base_delist = [], [], []
    if bad_broken:
        _led2 = {(r[0], r[1], r[2]) for r in led}
        _attr0 = attribute_short_gaps(
            bad_broken, _raw_day_bars,
            lambda s, f, d: (s, f, _date.fromisoformat(d)) in _led2)
        for _it in (_attr0.get(SHORT_BASELINE_ONLY) or []):
            _rb = _meta_rebuildable(_it[0], _it[1], _it[2])
            if _rb is False:
                _base_warn.append(_it)
            else:
                # ★ 2026-11-11（Lead 批 ①）：**退市日能解释的「根数不足」不算异常**。
                _dd = _sym_delivery(con, _it[0])
                _f0, _l0 = _sym_bar_range(con, _it[0], _it[1])
                if delisting_explains_short(_it[2], _dd, _f0, _l0):
                    _base_delist.append(_it)
                else:
                    _base_red.append(_it)
        if _base_warn:
            _keep = set(map(tuple, _base_red))
            bad_broken = [x for x in bad_broken if tuple(x) in _keep]
            bb[BROKEN] = bad_broken
    # 🔴 2026-10-30：`1d 量级截断` 也按 `_meta.rebuildable` 分流 —— 实测 26 例里绝大多数
    #    原始层**一个分片都没有**（`ARBUSDT 2023-09-19` 抽验）⇒ 1d 与 1h 都是基线，
    #    这个矛盾是旧库时代的，不在我们能修的范围内。`rebuildable=false` ⇒ 只 WARN 报数。
    _d1_warn, _d1_red = [], []
    for _it in d1_trunc:
        _rb = _meta_rebuildable(_it[0], "1d", str(_it[1]))
        (_d1_warn if _rb is False else _d1_red).append(_it)
    status = c3_status(mb, bb, d1_trunc=len(_d1_red))
    # 豁免项要**说出口**：判绿的同时必须让人看见"有 N 个单元是靠账本豁免的"（不许静音）
    exempt_note = (f"｜源侧结构缺段豁免 {n_exempt} 个（账本 {SOURCE_GAP_LEDGER}）"
                   if n_exempt else "")

    # ── Q10(c)：「缺口在收敛」—— 整天缺失个数 vs **上一轮基线** ───────────────────────
    # 比的是 `never + broken`（= 旧口径那个"整天缺失（账本无据/ok）"数，可跨版本对照），
    # **不含 pending**：pending 是账本自认没落全的、日更会重取，把它算进来会让数天天跳。
    n_missing = len(miss_never) + len(miss_broken)
    rec = {
        "schema": 1,
        "written_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "missing_total": n_missing, "missing_never": len(miss_never),
        "missing_broken": len(miss_broken), "missing_pending": len(miss_pending),
        "short_total": len(bad_never) + len(bad_broken),
        "by_freq": dict(sorted(Counter(it[1] for it in miss_never + miss_broken).items())),
        "symbols_filtered": bool(symbols), "verdict": status,
    }
    if not use_baseline:
        conv_state, conv_text = "skip", "本轮 --no-baseline：收敛判据本次未验（不读不写基线）"
    elif symbols:
        # 限定标的（--symbols）的跑法基数完全不同 —— 写下去会让下一轮**全量跑假红**。
        conv_state, conv_text = ("skip",
                                 "本轮限定了标的（--symbols）⇒ 缺口基数与全量轮不可比："
                                 "收敛判据本次未验、**也不写基线**")
    else:
        prev, note = load_baseline()
        conv_state, conv_text = compare_baseline(n_missing, prev)
        if note:
            conv_text = f"{note}；{conv_text}"
        err = save_baseline(rec)
        if err:
            conv_text += f"（⚠️ 基线写失败：{err}）"
    if conv_state == "fail":
        status = "FAIL"          # 不降反升 ⇒ 判红（此刻通常已经是 FAIL，属兜底）

    if status == "FAIL":
        det = []
        if miss_never:
            det.append(f"**整天缺失·从未尝试（账本无据）** {len(miss_never)} 个 ⇒ **覆盖问题**："
                       f"加轮转/加预算（日更 Q9 水位轮转 + Q2 预算 350s）—— 例：{miss_never[:3]}")
        if miss_broken:
            det.append(f"**整天缺失·取了但缺（账本 ok）** {len(miss_broken)} 个 ⇒ **丢条问题**："
                       f"查落地写库（加密日更 bulk_replace/verify_rows 写后核对）"
                       f"—— 例：{miss_broken[:3]}")
        if bad_never:
            det.append(f"**根数不足·从未尝试（账本无据）** {len(bad_never)} 个 ⇒ 覆盖问题"
                       f"（同上修法）—— 例：{bad_never[:3]}")
        if bad_broken:
            # 🔴 2026-10-30 四类归因（老板「继续，完善好」）：原来一律报"丢条问题（查落地写库）"，
            #    但实测四类混在一起、修法互相冲突 —— 详见 `attribute_short_gaps` 的 docstring。
            _led = {(r[0], r[1], r[2]) for r in led}

            _attr = attribute_short_gaps(
                bad_broken, _raw_day_bars,
                lambda s, f, d: (s, f, _date.fromisoformat(d)) in _led)
            _st = _attr.get(SHORT_FACT_STALE) or []
            _rm = _attr.get(SHORT_RAW_MISSING) or []
            _bo = _attr.get(SHORT_BASELINE_ONLY) or []
            _sh = _attr.get(SHORT_SOURCE_HALF) or []
            if _st:
                _d = sorted({str(x[2]) for x in _st})
                det.append(f"**根数不足·事实层落后** {len(_st)} 个 ⇒ **可修**：原始层有更多根、"
                           f"事实层没重做 ⇒ `加密事实层.py --from-raw --date <日>` 重做后重载"
                           f"（实测 2026-10-18 重做后 525 只全齐）；涉及日 {_d[:6]}"
                           f"；例：{[x[:3] for x in _st[:3]]}")
            if _rm:
                det.append(f"**根数不足·原始层无分片（账本无据）** {len(_rm)} 个 ⇒ 覆盖问题："
                           f"`加密日更.py --force-days <日>` 补原始层；例：{[x[:3] for x in _rm[:3]]}")
            if _base_warn:
                det.append(f"**根数不足·基线不可重建（已登记豁免）** {len(_base_warn)} 个 ⇒ "
                           f"原始层无分片但库里有基线数据、`_meta.rebuildable=false` ⇒ "
                           f"**不是缺口**（AGENTS：crypto 历史物理不可再生），只报不判红"
                           f"；例：{[x[:3] for x in _base_warn[:3]]}")
            if _base_delist:
                det.append(f"**根数不足·退市日解释（不是异常）** {len(_base_delist)} 个 ⇒ "
                           f"该标的在 `delivery_date` 当天/之前退市，末段根数天然不满"
                           f"（原始层分片在、`rebuildable=true` 也对）⇒ 只报不判红"
                           f"；例：{[x[:3] for x in _base_delist[:3]]}")
            if _base_red:
                det.append(f"**根数不足·标了可重建却无原始层** {len(_base_red)} 个 ⇒ **真异常**"
                           f"（`rebuildable=true` 与「找不到分片」矛盾）⇒ 查原始层或修 `_meta`"
                           f"；例：{[x[:3] for x in _base_red[:3]]}")
            if _sh:
                det.append(f"**根数不足·源侧就这些** {len(_sh)} 个 ⇒ 载荷 == 库内（半天/中断恢复首日）"
                           f"⇒ 登记「源侧结构缺段」账本；例：{[x[:3] for x in _sh[:3]]}")
        if _d1_red:
            det.append(f"**1d 量级截断·可重建单元** {len(_d1_red)} 例（该日 1h 满 24 根而 1d 量 "
                       f"< 90% 1h 合计；`rebuildable` 非 false ⇒ 该能修）；例：{_d1_red[:2]}")
        if _d1_warn:
            det.append(f"**1d 量级截断·基线不可重建** {len(_d1_warn)} 例 ⇒ 原始层无分片、"
                       f"1d 与 1h 都是基线（旧库时代就矛盾）⇒ 只报不判红；例：{_d1_warn[:2]}")
        if bad_pending or miss_pending:
            det.append(f"另有已知未落全 {len(bad_pending) + len(miss_pending)} 个"
                       f"（账本 partial/fail，重跑日更自愈；例：{(bad_pending or miss_pending)[:2]}）")
        det.append(f"收敛：{conv_text}")
        rep.add("C3", "周期连续性", "FAIL", "；".join(det))
    elif status == "WARN":
        rep.add("C3", "周期连续性", "WARN",
                f"已知未落全 {len(bad_pending) + len(miss_pending)} 个(标的,周期,日)"
                f"（账本 partial/fail ⇒ 日更会重取；例：{(bad_pending or miss_pending)[:3]}）；收敛：{conv_text}")
    else:
        detail = "，".join(f"{f} {n} 组/{BARS_PER_DAY[f]} 根"
                          for f, n in sorted(by_freq_n.items()) if f in BARS_PER_DAY)
        rep.add("C3", "周期连续性", "PASS",
                f"逐周期日完整性：{detail}；除首日与当日外均满根、无整天缺失"
                f"（判据日截止 = {graded_end}，最新 {LATEST_DAY_GRACE_DAYS} 天按节奏宽限）"
                + exempt_note
                + (f"；1d 起点晚于上线日>30 天：{d1_late} 只（源侧限制，非丢数，仅信息）"
                   if d1_late else "")
                + f"；收敛：{conv_text}")


# ---------------------------------------------------------------- C4 资金费结构

#: Binance 支持的**合法结算周期**（小时）—— 只判这个集合，不判"种类数"
LEGAL_FUNDING_INTERVALS = (1.0, 2.0, 4.0, 8.0)


def funding_structure(series: list, today) -> dict:
    """纯函数：**单只标的**的资金费结构判定（不连库；C4 与 `--selftest` 共用）。

    `series` = `[(funding_time(datetime), gap_minutes(int|None)), …]`，按时间升序，首条 gap=None。

    **结构层（判 FAIL —— 这两类一定是数据/时钟问题）**
      ① 间隔众数 ∈ {1,2,4,8}h（Binance 的四个合法周期；**不写死 {0,8,16}** —— 2026-10-02
         实测 ENA/MOVR/TAO 是 4h 合约，首版按 {0,8,16} 判出过假阳性）
      ② 所有间隔都是整小时（`gap % 60 == 0`）

    **观测层（只记事实、不判 FAIL —— 实测为交易所行为）**
      ③ 间隔种类 > 1：Binance 在高波动期把合约切成**每小时**结算，之后又切回 4h/8h，
         切换处会留下 **3h / 6h / 2h 一类"残留"间隔**；
      ④ "次数异常日"：该日结算次数与该日间隔众数不自洽（切换日必然如此）；
      ⑤ `>24h` 空洞：合约暂停/摘牌期 —— **源站同为空**。

    🔴 **为什么 ③④⑤ 不能判 FAIL**（2026-10-03 实测，三条证据）：
      · 旧判据是「间隔种类 ≤2（主周期 + 至多 1 次切换残留）」⇒ 实测 3 只 FAIL
        （1000XECUSDT 种类 `[1,3,4,8]`、ACEUSDT `[1,2,4,8]`、ALICEUSDT `[1,4,8]`）；
      · **源站对拍**证明数据没错：1000XECUSDT 2026-07-22 21:00 → 07-23 00:00 那处 3h 间隔，
        `/fapi/v1/fundingRate` **同样没有 22:00 / 23:00 两条**（交易所就没结）；
        另抽 17 个异常窗口（含 BNTUSDT 834 天、RIFUSDT 150 天两处"空洞"）**全部一致**；
        BTC/ETH/1000XEC 三只**全史**逐条对拍 0 差异 —— 缺口只存在于离线判据的想象里；
      · 真"缺条"只能靠 **C8 `--online` 的资金费对拍**（集合逐位比）发现 —— 离线判据
        分不清"缺条"与"切周期"：8h 日程上缺一条表现为 16h 间隔，与切换残留**长得一样**。
    """
    gaps = [gm for _, gm in series[1:] if gm is not None]
    res = {"problems": [], "kinds": [], "mode_h": None, "n": len(series),
           "n_bad_days": 0, "bad_day_samples": [], "holes": []}
    if not gaps:
        return res
    mode_m = Counter(gaps).most_common(1)[0][0]
    res["mode_h"] = mode_m / 60.0
    if mode_m / 60.0 not in LEGAL_FUNDING_INTERVALS:
        res["problems"].append(f"间隔众数 {mode_m / 60:g}h ∉ {{1,2,4,8}}")
    odd = sorted({round(gm / 60.0, 3) for gm in gaps if gm % 60})
    if odd:
        res["problems"].append(f"非整小时间隔 {odd[:3]}")
    res["kinds"] = sorted({round(gm / 60.0, 3) for gm in gaps})
    res["holes"] = [(t, gm) for t, gm in series[1:] if gm is not None and gm > 24 * 60]
    # 次数异常日：期望 = 24/该日间隔众数，容差 max(0.5, 25%)；
    # 跳过「序列首日 / 序列末日（两端天然是半天）/ 当日（UTC 未走完）/
    #       紧邻 >24h 空洞的日子（停牌·摘牌边界）」
    per_day: dict = defaultdict(list)
    for t, gm in series[1:]:
        per_day[t.date()].append(gm)
    n_of_day = Counter(t.date() for t, _ in series)
    first_day, last_day = min(n_of_day), max(n_of_day)
    hole_days = {t.date() for t, _ in res["holes"]}
    for d, gl in sorted(per_day.items()):
        if d >= today or d in (first_day, last_day) or d in hole_days:
            continue
        g = Counter(gl).most_common(1)[0][0] / 60.0
        if g not in LEGAL_FUNDING_INTERVALS:
            continue
        exp = 24.0 / g
        if abs(n_of_day[d] - exp) > max(0.5, 0.25 * exp):
            res["n_bad_days"] += 1
            if len(res["bad_day_samples"]) < 2:
                res["bad_day_samples"].append(f"{d} n={n_of_day[d]}/期望{exp:g}")
    return res


def c4_funding(con, rep: Report) -> None:
    """资金费结构（离线）。判据、以及"为什么观测层不判 FAIL"见 `funding_structure`。"""
    n = q1(con, "SELECT count(*) FROM funding")[0]
    if n == 0:
        rep.add("C4", "资金费结构", "SKIP", "funding 为空")
        return
    ms = q1(con, "SELECT count(*) FROM funding WHERE "
                 "date_part('minute', funding_time) <> 0 "
                 "OR date_part('second', funding_time) <> 0")[0]
    today = datetime.now(timezone.utc).date()
    rows = con.execute("""
        SELECT symbol, funding_time,
               date_diff('minute', lag(funding_time) OVER w, funding_time) AS gap_m
        FROM funding WINDOW w AS (PARTITION BY symbol ORDER BY funding_time)
        ORDER BY symbol, funding_time
    """).fetchall()
    series: dict = defaultdict(list)
    for sym, t, gm in rows:
        series[sym].append((t, gm))
    viol, switch_syms, n_bad, holes, dist = [], [], 0, [], Counter()
    for sym, s in sorted(series.items()):
        r = funding_structure(s, today)
        if r["mode_h"] is not None:
            dist[f"{r['mode_h']:g}"] += 1
        if r["problems"]:
            viol.append(f"{sym} {'；'.join(r['problems'])}")
            continue
        if len(r["kinds"]) > 1:
            switch_syms.append(sym)
        n_bad += r["n_bad_days"]
        holes += [(sym,) + h for h in r["holes"]]
    dist_s = "／".join(f"{k}h 周期 {v} 只"
                      for k, v in sorted(dist.items(), key=lambda x: float(x[0])))
    if ms or viol:
        det = []
        if ms:
            det.append(f"毫秒/秒抖动 {ms} 条")
        if viol:
            det.append(f"结构非法 {len(viol)} 只：{viol[:3]}")
        rep.add("C4", "资金费结构", "FAIL", "；".join(det))
        return
    if switch_syms or n_bad or holes:
        extra = []
        if switch_syms:
            extra.append(f"周期切换残留 {len(switch_syms)} 只（种类>1，如 {switch_syms[:3]}）")
        if n_bad:
            extra.append(f"次数异常日 {n_bad} 天")
        if holes:
            extra.append(">24h 空洞 " + "、".join(
                f"{s} {t.date()}({gm / 1440:.0f} 天)" for s, t, gm in holes))
        rep.add("C4", "资金费结构", "WARN",
                f"{n} 条 / {len(series)} 只；{dist_s}；" + "；".join(extra)
                + " —— **已核实（2026-11-10）**：5 只全史集合对拍零差异"
                  "（「只在源」的 3 条全是当日在飞）、3 个异常日源站时刻逐条相同"
                  " ⇒ **交易所行为，非丢条**（级别保持 WARN：这是事实登记，不是缺陷）")
    else:
        rep.add("C4", "资金费结构", "PASS",
                f"{n} 条 / {len(series)} 只；{dist_s}；整分整秒、间隔自洽、无切换残留")


# ---------------------------------------------------------------- C4b 资金费**点级**完整性

#: C4b 的判据窗口（天）。🔴 **必须与 `落地\加密日更.py::FUNDING_LOOKBACK_DAYS` 相等**：
#: 补漏侧按 30 天扫点级缺口，判据侧若只看 10 天 ⇒ **滑出 10 天的缺口"修好没人验、修不好没人报"**
#: （2026-10-19 对抗式复核抓到的第 1 条；实读那一刻 180 个重取日里 4 个"账本 ok 且已闭合"的
#: 目标**全都已滑出旧 10 天窗**）。两处不许 import（见本文件 C9 段的 L7 理由）⇒
#: 用**源码解析**做机械契约（`parse_module_int`）+ 一条能变红的行为用例（见 `self_test`）。
C4B_WINDOW_DAYS = 30


def funding_boundary_days(con, lo, hi) -> set:
    """`{(symbol, date)}` = 窗口内**标的自身的首/末日**（C4b 的豁免名单；只认**结构事实**）。

    🔴 为什么要有它（2026-10-19，E-07 收口）：C4b 的期望点数是**统计量**（近 14 天日点数的众数），
    而**首/末日**天生不满足统计量，且**永远修不好**：
      · `CTUSDT` 的 `2026-10-01` 只有 4 点（08:00~20:00）—— 它当天 `07:45 UTC` 才上市
        （`symbol_meta.onboard_date`），结算计划从 08:00 才开始；
      · `1000000BOBUSDT` / `PROMPTUSDT` / `PUMPBTCUSDT` 的 `2026-10-05` 只有 3 点（00~08:00）——
        它们当天 `09:00 UTC` **交割**（直连 `exchangeInfo` 实读 `deliveryDate`，`status=SETTLING`）；
        **直连源侧复拉同一天，返回的就是那 3 点**（⇒ 库里那 3 点就是全部，不是我们少取）。
    不豁免 ⇒ 判据每晚红、**任何补漏都修不动** —— 这是判据自身的假阳，
    与 C3 既有的「各标的自身首日豁免」同族（口径一致，别只改一处）。

    判据（两条都要求**结构成立**，不是阈值）：
      · 首日：`CAST(onboard_date AS DATE)` **== 该标的第一个有数据的日**（两者都要对上）；
      · 末日：该日 == 该标的**最后一个有数据的日**。
    两条都只取窗口 `[lo, hi]` 内的日子；`symbol_meta` / `funding` 读不到 ⇒ 返回空集
    （**fail-closed：读不到就不豁免**，宁可多报也不静默放行）。

    ⚠️ **残留（登记，不掩盖）**：若某标的的**取数停更**（不是退市），它的"最后一天"也会被这条
    豁免盖住 —— 那种缺陷该由"逐标的资金费水位"类判据抓，而 C7 目前**只覆盖 kline**。
    ⇒ 待办：给 funding 加逐标的水位判据（见 `工作区/运维自愈_20261019/运维三目标_计划与台账.md`）。
    """
    try:
        rows = con.execute("""
            WITH firsts AS (
              SELECT f.symbol, CAST(f.d0 AS DATE) d
              FROM (SELECT symbol, min(CAST(funding_time AS DATE)) d0 FROM funding GROUP BY 1) f
              JOIN symbol_meta m ON m.symbol = f.symbol
              WHERE m.onboard_date IS NOT NULL
                AND CAST(m.onboard_date AS DATE) = CAST(f.d0 AS DATE)),
            lasts AS (
              SELECT symbol, CAST(max(funding_time) AS DATE) d FROM funding GROUP BY 1)
            SELECT symbol, d FROM firsts WHERE d >= ? AND d <= ?
            UNION
            SELECT symbol, d FROM lasts WHERE d >= ? AND d <= ?
        """, [lo, hi, lo, hi]).fetchall()
    except Exception:                                    # noqa: BLE001
        return set()                                     # fail-closed：读不到就不豁免
    return {(s, d) for s, d in rows}


def _archive_first_day_reason(con, sym: str, day: str) -> str | None:
    """「该日是**源侧序列起点**」的豁免理由串（DEF-20261202-06）；不是 ⇒ None。

    🔴 为什么需要它：退市标的（`DELISTED_ARCHIVED`）已从 `exchangeInfo` 消失 ⇒
    `symbol_meta.onboard_date` 拿不到真值（实测 31 只全 NULL），而 `funding_boundary_days()`
    的首日豁免要求 `onboard_date` 与首个有数据日相等 ⇒ `ANTUSDT@2026-11-17(1/3)`、
    `NUUSDT@2026-11-11(1/3)` 永远豁免不了、C4b 天天红，补数也修不好（源侧当天就 1 个点）。

    🔴 为什么不给 `symbol_meta` 填日期：那是**猜出来的真值污染**，比缺着更坏（老板 12-02 硬约束）。
    本条走 `_src_short_reason` 同族的**源侧字节证据**：读
    `raw\\crypto\\<YYYY-MM-01>\\<SYM>.fundingRate.gz`（vision 月档 ZIP→CSV），取该符号
    **首条结算记录** `min(calc_time)`，要求 ① 其 UTC 日 == 被判那天；② 它**逐值等于**库里
    该符号的首行 `funding_time`。两条都成立才认（只看 ① = 自己说自己是首日 = 自证）。
    负例：抽掉这份月档 ⇒ 这两条必须重新红。
    """
    import gzip as _gz
    import io as _io
    import zipfile as _zf
    from pathlib import Path as _P
    try:
        sys.path.insert(0, str(_P(__file__).resolve().parents[1]))
        from 路径 import RAW_ROOT as _RAW
    except Exception:                                          # noqa: BLE001
        return None
    p = _P(_RAW) / "crypto" / f"{str(day)[:7]}-01" / f"{sym}.fundingRate.gz"
    if not p.exists():
        return None
    try:
        z = _zf.ZipFile(_io.BytesIO(_gz.decompress(p.read_bytes())))
        text = z.read(z.namelist()[0]).decode("utf-8", "replace")
    except Exception:                                          # noqa: BLE001
        return None
    times: list = []
    for ln in text.splitlines()[1:]:
        if not ln.strip():
            continue
        try:
            times.append(int(float(ln.split(",")[0])))
        except Exception:                                      # noqa: BLE001
            continue
    if not times:
        return None
    first = datetime(1970, 1, 1) + timedelta(milliseconds=min(times))
    if first.date() != _date.fromisoformat(str(day)):
        return None
    try:
        db_first = q1(con, "SELECT min(funding_time) FROM funding WHERE symbol = ?", [sym])[0]
    except Exception:                                          # noqa: BLE001
        return None
    if db_first is None or abs((db_first - first).total_seconds()) > 60:
        return None
    return (f"源侧月档首条结算记录 = {first}（与该符号在库首行逐值一致；"
            f"`onboard_date` 为 NULL ⇒ 用源侧字节、不靠自证）")


def _src_short_reason(sym: str, day: str, db_cnt: int,
                       fresh_days: int = 3) -> str | None:
    """`(标的,日)` 点数不足，是不是「**重取后源侧仍只给这些**」⇒ 是则返回理由串，否则 None。

    三条**全部**满足才豁免（缺一即 None，照旧判红）：
      ① 原始层该日分片存在；
      ② `.meta.landed_at` 在近 `fresh_days` 天内（证明**刚重取过**，不是陈年没补）；
      ③ **解压载荷**点数 == 库里点数（证明源侧给的就是这些，不是我们解析丢了）。

    ⚠️ ③ 是核心：只看 `.meta` 不算证据（`cover` 是按字节推的、粒度只到日）；必须真解压数一遍。
       豁免面小（实测个位数），成本可接受。
    实测依据（2026-10-30，全部 `landed_at=2026-10-30` 即刚重取）：
      `ARKUSDT` 10-08 载荷 19（1h 结算该 24）｜`IOSTUSDT` 10-28 载荷 20｜
      `ONEUSDT` 10-02 载荷 18｜`PREDICTUSDT` 10-25 载荷 4（4h 结算该 6）。
    """
    import glob as _g
    import gzip as _gz
    import json as _js
    from datetime import datetime as _dtm, timedelta as _td, timezone as _tz
    from pathlib import Path as _P
    try:
        sys.path.insert(0, str(_P(__file__).resolve().parents[1]))
        from 路径 import RAW_ROOT as _RAW
    except Exception:                                          # noqa: BLE001
        return None
    fs = sorted(_g.glob(str(_RAW / "crypto" / str(day) / f"{sym}.funding*.gz")))
    if not fs:
        return None                                            # ①
    f = fs[0]
    meta = {}
    try:
        meta = _js.loads(_P(f + ".meta").read_bytes().decode("utf-8"))
        _l = str(meta.get("landed_at") or "")
        _when = _dtm.fromisoformat(_l.replace("Z", "+00:00"))
        if _when.tzinfo is None:
            _when = _when.replace(tzinfo=_tz.utc)
        if _dtm.now(_tz.utc) - _when > _td(days=int(fresh_days)):
            return None                                        # ②
    except Exception:                                          # noqa: BLE001
        return None
    try:
        n_src = len(_js.loads(_gz.decompress(_P(f).read_bytes()).decode("utf-8")))
    except Exception:                                          # noqa: BLE001
        return None
    if n_src != int(db_cnt):
        return None                                            # ③
    return (f"载荷 {n_src} 点 == 库内 {int(db_cnt)} 点，"
            f"landed_at={str(meta.get('landed_at'))[:10]}（已重取）")


# ---------------------------------------------------------------- C4b「结构自证」小工具
#
# 🔴 2026-11-17（DEF-20261116-01）：**期望点数不能只看邻居众数** —— 交易所会在**日中**把
#   结算周期从 4h 改成 1h（反之亦然），那一天的"正确点数"是两段之和，不是任何一个众数：
#   · `HOTUSDT@2026-11-08`：源侧 15 点 = 4h 段 00/04/08/12 + 1h 段 13…23（12:00 UTC 触到
#     费率下限后切换），而前后 7 天众数都是 24 ⇒ 旧口径判 15/24「缺 9 点」，只能靠
#     `_src_short_reason` 的 landed_at≤3 天 兜底 ⇒ **每 3 天闪红一次**（判据自身的假阳）。
#   · 同一族还有"整日临时节奏"：`HOTUSDT@2026-11-07` 当天是纯 4h（6 点），被夹在
#     11-06（1h→4h 切换日）与 11-08（4h→1h 切换日）之间 ⇒ 它的正确点数就是 6。
#
# 下面三条只做**结构自证**：拿"当日实际时刻"去比对"按两侧节奏拼出来的候选时刻表"，
# **逐点相等**才算；不做"点数 ≤ 期望就放过"（那样源侧自己少给点也能自证）。
# 任何一处不符（缺中间点 / 段数异常 / 点数不足）⇒ 返回 None ⇒ 调用侧照旧判 FAIL。

def _rhythm_gap_hours(ts: list) -> int | None:
    """相邻间隔**全同**且为整小时 ⇒ 返回间隔（小时）；否则 None（不是单节奏日）。"""
    if len(ts) < 2:
        return None
    gs = {int((b - a).total_seconds() // 60) for a, b in zip(ts, ts[1:])}
    if len(gs) != 1:
        return None
    g = gs.pop()
    return g // 60 if g > 0 and g % 60 == 0 else None


def _clean_rhythm_gap(times: dict, sym: str, day, step: int, *, near: int = 7) -> int | None:
    """从 `day` 往 `step`（-1 前 / +1 后）找最近的**干净单节奏日**，返回其间隔小时数。

    干净 = 相邻间隔全同为 g 小时、点数恰好 `24//g`、首点整点且对齐 g 网格。
    ⚠️ 切换日/缺点的日子天生不满足 ⇒ 会被跳过（继续往更远处找），这是有意的。
    """
    for k in range(1, near + 1):
        dd = day + timedelta(days=step * k)
        ts = times.get((sym, dd))
        if not ts:
            continue
        g = _rhythm_gap_hours(ts)
        if g and len(ts) == 24 // g and ts[0].minute == 0 and ts[0].hour % g == 0:
            return g
    return None


def _switch_segments(times: dict, sym: str, day, *, near: int = 7):
    """该日是否**逐点等于**某个「gp 段 + gn 段」的日中切换候选 ⇒ `(gp, gn, 切点分钟)`，否则 None。

    🔴 2026-12-20（**DEF-20261208-02**）：切点之后的 gn 段是**按 00:00 锚定的网格**，
    不是「从切点起每 gn 小时」——
      实测 `BIGTIMEUSDT@2026-11-29` = 00:00..18:00 逐小时（19 点）+ **20:00**（4h 网格 0/4/8/…/20 的点）。
      旧模型 `range(sm, 1440, gn*60)` 从切点起排 ⇒ 19:00+4h=23:00 ⇒ 对不上 ⇒ 11-29 不算切换日
      ⇒ 后面的 12-01..12-03（整日 4h = 6 点）的「整日临时节奏」链条也断（前无切进 / 后无切出/）⇒ 判 6/24。
      新模型：`{gp 网格点 < sm} ∪ {gn 网格点 ≥ sm}`（两张网格都以 00:00 为原点）。
    ⚠️ 仍是**逐点相等**才认（缺一点/多一点都不等），不是"点数 ≤ 期望就放过"。
    """
    ts = times.get((sym, day)) or []
    if len(ts) < 2:
        return None
    gp = _clean_rhythm_gap(times, sym, day, -1, near=near)
    gn = _clean_rhythm_gap(times, sym, day, +1, near=near)
    if not gp or not gn or gp == gn:
        return None
    actual = [t.hour * 60 + t.minute for t in ts]
    for sm in range(60, 1440, 60):
        pre = list(range(0, sm, gp * 60))
        post = [m for m in range(0, 1440, gn * 60) if m >= sm]
        if pre + post != actual:
            continue
        # 🔴 两侧节奏都要**看得见**，否则"纯单节奏日"会被冒认成 01:00 的切换日：
        #    · gp 更细（1h→4h）：切点前必须真有一个**不在 gn 网格上**的点（60/120/… 分点）；
        #    · gn 更细（4h→1h）：切点前必须**缺**若干 gn 网格点（每分钟都有就不叫 4h 段了）。
        #    实测：纯 4h 日（0/4/8/…/20）若不加这约束，会被判成「1h→4h 切于 01:00」，把上游
        #   `_regime_day_reason` 的「切进」证据认错人（detail 会说「前 11-30 切进」）。
        if gp < gn:
            if not any(p % (gn * 60) for p in pre):
                continue
        else:
            _aset = set(actual)
            if not any(m not in _aset for m in range(0, sm, gn * 60)):
                continue
        return gp, gn, sm
    return None


def _switch_reason(times: dict, sym: str, day, *, near: int = 7) -> str | None:
    """「**日中结算周期切换日**」的豁免理由串（逐点自证）；不是切换日 ⇒ None。"""
    seg = _switch_segments(times, sym, day, near=near)
    if not seg:
        return None
    gp, gn, sm = seg
    ts = times[(sym, day)]
    return (f"{gp}h→{gn}h 日中切换（切点 {sm // 60:02d}:{sm % 60:02d}，"
            f"{len(ts)} 点与两侧节奏**逐点**一致）")


def _regime_day_reason(times: dict, sym: str, day, *, near: int = 7) -> str | None:
    """「**整日临时节奏**」的豁免理由串：当日是完整的 g 节奏，且**前有切进 g、后有切出 g** 的切换日。

    真实现场（`HOTUSDT@2026-11-07`）：11-06 = 1h→4h 切换日、11-07 = 纯 4h（6 点）、
    11-08 = 4h→1h 切换日 ⇒ 11-07 的正确点数就是 6（前后众数都是 24 ⇒ 旧口径判 6/24）。
    证据要求两条切换日都**逐点**匹配（`_switch_segments`），缺一条 ⇒ None ⇒ 照旧判红。
    """
    ts = times.get((sym, day)) or []
    g = _rhythm_gap_hours(ts)
    if not g or len(ts) != 24 // g:
        return None
    before = after = None
    for k in range(1, near + 1):
        bd = day - timedelta(days=k)
        seg = _switch_segments(times, sym, bd, near=near)
        if seg and seg[1] == g:
            before = bd
            break
    for k in range(1, near + 1):
        ad = day + timedelta(days=k)
        seg = _switch_segments(times, sym, ad, near=near)
        if seg and seg[0] == g:
            after = ad
            break
    if before and after:
        return (f"整日 {g}h 临时节奏（前 {before} 切进 {g}h、后 {after} 切出 {g}h，"
                f"两个切换日均逐点自证）")
    return None


def c4b_funding_points(con, rep: Report, *, days: int = C4B_WINDOW_DAYS) -> None:
    """资金费**点级**完整性 —— 抓「日级全有、点级缺条」（2026-10-18 E-07）。

    🔴 为什么必须单列（实测）：任何**按日**的判据都看不见这一类。
    实测 2026-10-16：4h 结算的 **310 只标的当天只有 5 个结算点**（00/04/08/12/16），
    **缺 20:00** —— 而"该标的×该日有 data"为真 ⇒ C3/C4/C7 全绿。
    成因：`per_symbol_todo_days` 只按**日**补，当日一旦"有数据"水位就推进 ⇒ 缺的那一点永远不补。

    判据：期望点数 = 该标的「**该日前后各 7 天**」的日点数众数（2026-10-30 老板批准，
    原口径是"全局近 14 天众数"，会把**结算周期切换前的正常日**判红 —— 见下）；
    实际点数 = 该 (标的×日) 的 `count(*)`；`count < 众数` 即计一处。
    **今天（UTC）不计**（当日未走完，属正常）。

    🔴 2026-10-30 收窄（老板批准）：`RLCUSDT` 09-30~10-04 重取后原始层载荷**只有 3 点、
    间隔精确 8 小时** ⇒ 那几天它就是 8h 结算（一天 3 点正常）；但它后来改成 4h，
    "全局近 14 天众数"变成 6 ⇒ 把 5 个**正常日**判成 3/6。
    换成"该日前后各 7 天"后：切换前的日子按 3 判、切换后按 6 判。
    ⚠️ **不是放宽**：`PREDICTUSDT` 10-25（载荷 4 点、间隔 4h、该日附近众数仍是 6）
    **照旧被判红** —— 它是这条改动的负例自证。
    """
    n = q1(con, "SELECT count(*) FROM funding")[0]
    if n == 0:
        rep.add("C4b", "资金费点级完整性", "SKIP", "funding 为空")
        return
    today = datetime.now(timezone.utc).date()
    lo = today - timedelta(days=int(days))
    # 期望点数 = **该标的近 14 天「日点数」的众数**。
    # 🔴 为什么不用"中位结算间隔推算"（踩过两次）：交易所会改结算频率，实测
    # `COTIUSDT` 近 120 天中位 1h 但近期实际 4h、`ONEUSDT` 14 天窗内仍有 1h 残留
    # ⇒ 用间隔推期望会把它们误判成"每天该有 24 点"的假阳（3 只/天）。
    # **众数**对频率切换鲁棒：一个稳定 4h 的标的，日点数众数就是 6；
    # 而"某天少了一个点"（10-16 的 310 只 4h 标的缺 20:00）仍会被抓出来（5 ≠ 6）。
    # 🔴 2026-10-30（老板批准）：期望 = **该标的该日前后各 NEAR_DAYS 天**的日点数众数。
    #    原口径是"全局近 14 天众数" ⇒ 结算周期一切换（实测 `RLCUSDT` 8h→4h），
    #    切换**之前**的正常日就被判成"3/6 缺 3 点"（5 个假阳）。
    #    ⚠️ 收窄不是放宽：真缺口（`PREDICTUSDT` 10-25，附近众数仍 6）照旧判红。
    NEAR_DAYS = 7
    daily_n = {}          # (sym, date) -> 点数
    for sym, d, cnt in con.execute("""
        SELECT symbol, CAST(funding_time AS DATE) d, count(*)
        FROM funding WHERE CAST(funding_time AS DATE) >= ?
        GROUP BY 1, 2
    """, [lo - timedelta(days=NEAR_DAYS + 1)]).fetchall():
        daily_n[(sym, d)] = int(cnt)

    def _near_mode(sym: str, d) -> int | None:
        vals = [daily_n[(sym, d + timedelta(days=k))]
                for k in range(-NEAR_DAYS, NEAR_DAYS + 1)
                if (sym, d + timedelta(days=k)) in daily_n]
        if not vals:
            return None
        return Counter(vals).most_common(1)[0][0]

    def _side_mode(sym: str, d, lo_k: int, hi_k: int) -> int | None:
        """只取**单侧**（`d+lo_k … d+hi_k`）的日点数众数 —— 用于识别"周期切换日"。"""
        vals = [daily_n[(sym, d + timedelta(days=k))]
                for k in range(lo_k, hi_k + 1)
                if (sym, d + timedelta(days=k)) in daily_n]
        return Counter(vals).most_common(1)[0][0] if vals else None

    def _want_points(sym: str, d) -> int | None:
        """该 (标的×日) 的**期望点数**。

        🔴 2026-11-02 新增「**周期切换日**」分支（DEF-20261102-07）：
        交易所会在**某一天中途**把资金费周期从 1h 改成 4h（实测三例，逐日点数一目了然）：
          · `ARKUSDT`   10-01…10-07 = 24/日，**10-08 = 19**，10-09 起 = 6/日
          · `IOSTUSDT`  10-22…10-27 = 24/日，**10-28 = 20**，10-29 起 = 6/日
          · `IRYSUSDT`  10-24…10-28 = 24/日，**10-29 = 9**， 10-30 起 = 6/日
        旧口径取「前后各 7 天」的**单一众数**：切换日两侧票数接近，众数随机落在 24 或 6
        ⇒ 落在 24 时把**正常日**判成"19/24 缺 5 点"（假阳；重取后原始层载荷也只有 19 点）。
        ⇒ 规则：若**前 7 天众数 ≠ 后 7 天众数**，则期望取二者**较小值**（切换后更稀的节奏），
          只有**低于较小值**才算缺。
        ⚠️ **不是放宽**：真缺口（`PREDICTUSDT` 10-25 载荷 4 点、前后众数都是 6）照旧判红 ——
          两侧众数相同 ⇒ 仍走原口径 `want=6`。
        """
        prev = _side_mode(sym, d, -NEAR_DAYS, -1)
        nxt = _side_mode(sym, d, 1, NEAR_DAYS)
        if prev and nxt and prev != nxt:
            return min(prev, nxt)
        return _near_mode(sym, d)

    short = []
    for (sym, d), cnt in sorted(daily_n.items()):
        if d < lo or d >= today:
            continue
        want = _want_points(sym, d)
        if want and cnt < want:
            short.append((sym, str(d), cnt, want))
    # 🔴 2026-10-19：**首/末日豁免**（只认结构事实；协议见 `funding_boundary_days`）。
    #    为什么必须有它：`10-05 只有 3 点` 这种**不是"我们少取"**而是"交易所当天交割"
    #    （直连源侧实测：`1000000BOBUSDT` 的 `deliveryDate = 2026-10-05 09:00 UTC`、
    #     `binance_funding` 对该日只返回 00/04/08 三点 —— 库里那 3 点就是全部）。
    #    不豁免 ⇒ 判据**每晚红、且永远修不好**（= 判据自身的假阳，与 C3"各标的自身首日豁免"同族）。
    #    ⚠️ 豁免**不覆盖**普通日/中间洞（`10-16 的 310 只缺 20:00` 有前有后 ⇒ 照旧判红，有负例自证）。
    _hope = funding_boundary_days(con, lo, today)
    _exempt = [t for t in short if (t[0], _date.fromisoformat(t[1])) in _hope]
    short = [t for t in short if (t[0], _date.fromisoformat(t[1])) not in _hope]

    # 🔴 2026-12-02（DEF-20261202-06）：**退市标的的首日** —— `onboard_date` 拿不到真值
    #    （`DELISTED_ARCHIVED` 已从 exchangeInfo 消失，实测 31 只全 NULL）⇒ 首日豁免连不上。
    #    改用**源侧月档首条结算记录**作证据（`_archive_first_day_reason`），
    #    **只读不写**：绝不往 `symbol_meta.onboard_date` 填猜出来的日期。
    _arch_first: list = []
    if short:
        try:
            _meta_null = {r[0] for r in con.execute(
                "SELECT symbol FROM symbol_meta WHERE onboard_date IS NULL").fetchall()}
        except Exception:                                      # noqa: BLE001
            _meta_null = set()
        _keep = []
        for _t in short:
            _why = (_archive_first_day_reason(con, _t[0], _t[1])
                    if _t[0] in _meta_null else None)
            if _why:
                _arch_first.append((_t, _why))
            else:
                _keep.append(_t)
        short = _keep

    # 🔴 2026-11-17（DEF-20261116-01）：**结构自证**豁免 —— 日中切换日 / 整日临时节奏。
    #    只对 short 候选取时刻（前后各 7 天，供"找干净单节奏日"），逐点比对候选时刻表；
    #    **不改 want、不降阈值**：匹配不上任何候选 ⇒ 照旧 FAIL（负例见 selftest）。
    #    优先级放在 `_src_short_reason` 之前：结构证据 > "刚重取过"的时间证据。
    _STRUCT_EXEMPT_ENABLED = True
    _switched: list = []
    if _STRUCT_EXEMPT_ENABLED and short:
        _syms = sorted({s for s, _, _, _ in short})
        _ph = ",".join("?" * len(_syms))
        _times: dict = {}
        for _s, _t in con.execute(
                f"SELECT symbol, funding_time FROM funding WHERE symbol IN ({_ph}) "
                "AND CAST(funding_time AS DATE) >= ? AND CAST(funding_time AS DATE) <= ?",
                [*_syms, lo - timedelta(days=NEAR_DAYS + 1), today]).fetchall():
            _dd = (_t.date() if hasattr(_t, "date")
                   else _date.fromisoformat(str(_t)[:10]))
            _times.setdefault((_s, _dd), []).append(_t)
        for _k in _times:
            _times[_k].sort()
        _keep = []
        for _t in short:
            _d = _date.fromisoformat(_t[1])
            _why = (_switch_reason(_times, _t[0], _d)
                    or _regime_day_reason(_times, _t[0], _d))
            if _why:
                _switched.append((_t, _why))
            else:
                _keep.append(_t)
        short = _keep

    # 🔴 2026-10-30（老板批准）：**「源侧就这些」豁免** —— 必须带**载荷证据**，不许靠猜。
    _SRC_EXEMPT_ENABLED = True
    _RETRY_FRESH_DAYS = 3
    _src_exempt: list = []
    if _SRC_EXEMPT_ENABLED and short:
        _keep = []
        for _t in short:
            _why = _src_short_reason(_t[0], _t[1], _t[2], _RETRY_FRESH_DAYS)
            if _why:
                _src_exempt.append((_t, _why))
            else:
                _keep.append(_t)
        short = _keep
    _af_txt = (f"；**源侧序列起点豁免 {len(_arch_first)} 个**（`onboard_date` 为 NULL 的退市标的，"
               f"以源侧月档首条结算记录为证）："
               + ", ".join(f"{t[0]}@{t[1]}({t[2]}/{t[3]}，{why})"
                           for t, why in _arch_first[:3])
               + ("…" if len(_arch_first) > 3 else "")
               if _arch_first else "")
    _ex_txt = (f"；已豁免**首/末日** {len(_exempt)} 个（源侧当天才上市/当天交割，"
               f"库里就是全部：{', '.join(f'{s}@{d}' for s, d, _, _ in _exempt[:3])}）"
               if _exempt else "")
    _sw_txt = (f"；**结构自证豁免 {len(_switched)} 个**（日中切换/整日临时节奏，逐点一致）："
               + ", ".join(f"{t[0]}@{t[1]}({t[2]}/{t[3]}，{why})"
                           for t, why in _switched[:3])
               + ("…" if len(_switched) > 3 else "")
               if _switched else "")
    if not short:
        _src_txt, _lvl = "", "PASS"
        if _src_exempt:
            _lvl = "WARN" if len(_src_exempt) > 20 else "PASS"
            _src_txt = (f"；**源侧就这些（已重取验证）{len(_src_exempt)} 个**："
                        + ", ".join(f"{t[0][0]}@{t[0][1]}({t[0][2]}/{t[0][3]})"
                                    for t in _src_exempt[:6])
                        + ("…" if len(_src_exempt) > 6 else "")
                        + "（判据：载荷点数 == 库里点数 且 landed_at 近 3 天；>20 项降 WARN 防挡箭牌）")
        rep.add("C4b", "资金费点级完整性", _lvl,
                f"近 {days} 天无「点数不足」（期望 = 该标的**该日前后各 7 天**日点数的众数；"
                f"周期切换前的正常日不再误判；**日中切换/整日临时节奏**按逐点结构自证）"
                + _ex_txt + _af_txt + _sw_txt + _src_txt)
        return
    by_day = Counter(d for _, d, _, _ in short)
    ex = ", ".join(f"{s}@{d}({c}/{w})" for s, d, c, w in short[:4])
    _src_txt = (f"；另**源侧就这些（已重取验证）{len(_src_exempt)} 个**已豁免"
                if _src_exempt else "")
    rep.add("C4b", "资金费点级完整性", "FAIL",
            f"**{len(short)} 个 (标的×日) 结算点数不足**（日级判据看不见这类）；"
            f"按日：{dict(sorted(by_day.items()))}；例：[{ex}] ⇒ "
            f"自动修复通道 = `落地\\加密日更.py` 的点级扫描 `funding_short_days()` → "
            f"`land_funding(retry_days=…)` **强制重取**（含账本已记 ok 的日子）——"
            f"前提是**判据窗 ≥ 补漏窗**（见 `C4B_WINDOW_DAYS` 的注释：错位就会"
            f"「修好没人验、修不好没人报」）；若这些日子**长红不退**，先看加密机械的 funding "
            f"预算是否每轮都被别处吃光（`[funding]` 行的 ok/pending 读数）"
            + _ex_txt + _af_txt + _sw_txt + _src_txt)


# ---------------------------------------------------------------- C10 资金费标记价可用率
#
# 2026-10-20 新增（缺陷起因：生产模式回测报「资金费率数据仍然有很大缺漏」）。
#
# 🔴 判的是**引擎视角的可用性**，不是"表里有没有行"：
#   引擎 `sim_core::pf_crypto` 结算资金费要 `payment = size × mark_price × rate`；
#   `load_funding` 用 `r.get::<_, f64>(2/3)?`（**非 Option ⇒ NULL 读取处即 Err**）+ 三条判定
#   ⇒ **整表 fail-closed：一行非法 = 整轮回测被拒**（`rejected: --funding 含非法值…`）。
#   ⚠️ **2026-10-28 更正**（B3 同源轮，lead 读源码复核后认账）：旧文案"fail-closed **丢弃** /
#      那段成本被**静默按 0** 计"是**错的** —— 引擎没有 per-row 丢弃路径；"成本按 0"只在
#      **上游导出时就把无效行筛掉**这条路上成立（`sources.py::materialize_funding_crypto` 只导合法行
#      ⇒ 引擎看不见那几笔 ⇒ 静默不计费）。口径正本 `加密域数据源与完整性.md` §20.1 / §36。
#   ⇒ 本判据的正确读法：这些行是「**喂不进引擎**的行」（= B3 的 `is_valid=false`），
#      不是"引擎会自动跳过并少算成本"。
#   ⇒ 日级（C3/C7）与点级（C4b）判据**全都看不见**它：它们数的是"有没有行"。
#
# 病根两条（2026-10-20 实测，已由 `落地\加密归档源.py --datasets mark_price` 修）：
#   ① 归档 `fundingRate` CSV 只有 3 列、**没有标记价** ⇒ 归档补的行天然 NULL（691,724 行）；
#   ② REST `/fapi/v1/fundingRate` 对 **2023 及更早**返回 `markPrice: ""` ⇒ 落库是 0.0（342,890 行）。
#   修前全库无效占比 **47.2%**、可回测窗内同样 **47.2%**。
#
# 阈值怎么来的（**变严不是放宽**：本条是新增判据，此前该缺陷完全无判据）：
#   · 全库窗内无效占比 > `MARK_BAD_MAX_RATIO` ⇒ FAIL。取 **1%**：修后残差来自
#     "结算时刻早于该符号第一条标记价 K 线 / 归档缺该整点"，实测远低于此；
#   · 逐符号有效率 < `MARK_SYM_MIN_COVER`（且窗内行数 >= `MARK_SYM_MIN_ROWS`）⇒ FAIL：
#     单符号长期缺标记价会让**只跑它的回测**静默少算成本，全局占比看不出来；
#   · 有无效但不越线 ⇒ WARN（如实可见，不许静默当 PASS）。
#   ⇒ 修复入口固定写在 detail 里（判据必须指得出"红了怎么办"，否则就是永久假红）。
MARK_BAD_MAX_RATIO = 0.01
MARK_SYM_MIN_COVER = 0.90
MARK_SYM_MIN_ROWS = 30

#: 标记价**归档起点**（= `落地\加密归档源.py::MARK_PRICE_FLOOR`，本机 S3 列举实测 2026-10-20）。
#: 此前的月份**没有** `markPriceKlines` 月度归档 ⇒ 那些结算行的标记价**物理不可补**（不是"没补"）。
#: ⚠️ 本常量**只做归因边界**，不参与任何阈值判定：`MARK_BAD_MAX_RATIO` / `MARK_SYM_MIN_COVER` /
#:    `MARK_SYM_MIN_ROWS` 一个字都没动（分归因 ≠ 放宽；阈值仍按"全部无效行"算）。
#: 🔴 自检钉住"两处同值"（`_selftest` 里读 `加密归档源.py` 源码比对）——改一处即红。
MARK_PRICE_FLOOR = _date(2020, 1, 1)

#: 🔴 daily 归档的物理起点（= `落地\加密归档源.py::MARK_PRICE_DAILY_START`；自检 ⑦b 钉住同值）。
#: 2026-11-12 DEF-20261112-04：monthly 归档存在**整段缺小时**的洞（2026-06-29 / 2022-10-02 全天），
#: 而同一时刻的 daily 文件是齐的 ⇒ 归因**必须也看 daily**，否则"每天都能补的行"会被报成
#: 「源侧缺（不可愈）」，判据在骗人（运维据此得出"补不动"的错误结论）。
MARK_PRICE_DAILY_START = _date(2019, 12, 23)


def _mp_archive_hours_from_gz(path) -> set:
    """解一个「`.gz` 里装 **zip**、zip 里装 CSV」的标记价归档 → 有标记价的整点毫秒集合。

    ⚠️ 归档 CSV **无表头**、`open_time` 2025 年起可能给**微秒** ⇒ 按数量级归一到毫秒。
    只有 `close > 0` 的行才算"有标记价"（源偶尔给空列）。解析失败**抛异常**（由调用方记
    `unknown`）—— 不许静默当成"源侧缺"，那会低估可补量。
    """
    import gzip
    import io
    import zipfile
    raw = gzip.decompress(path.read_bytes())
    if raw[:2] != b"PK":
        raise RuntimeError(f"{path.name}: gunzip 后不是 zip 容器（前 4 字节 {raw[:4]!r}）")
    zf = zipfile.ZipFile(io.BytesIO(raw))
    names = [n for n in zf.namelist() if n.lower().endswith(".csv")]
    if not names:
        raise RuntimeError(f"{path.name}: zip 内无 csv（{zf.namelist()[:5]}）")
    out = set()
    for ln in zf.read(names[0]).decode("utf-8", "replace").splitlines():
        p = ln.split(",")
        if not p or not p[0].strip().isdigit():
            continue                                 # 表头/空行
        t = int(p[0])
        if t > 10 ** 15:
            t //= 1000                               # 微秒 → 毫秒
        elif t < 10 ** 11:
            t *= 1000                                # 秒 → 毫秒
        try:
            if not (float(p[4]) > 0):                # close 必须可解析且 > 0
                continue
        except (IndexError, ValueError):
            continue
        out.add(t)
    return out


def _mark_price_archive_hours(sym: str, month: str, *, raw_root=None,
                              cache: dict | None = None) -> set | None:
    """→ 该 (符号, 月) **标记价归档**里有标记价的整点集合（毫秒 UTC 整点）；无归档 ⇒ `None`。

    🔴 为什么必须读**原始层**（2026-11-10，C10 归因轮）：判断"源侧到底有没有这一格"只能看源给过什么。
    库内 kline 1h 是个**错的代理**：实测 `1000CHEEMSUSDT` 2026-06 **kline 1h 30 天全 24 根**，
    而 `markPriceKlines` 归档该月只有 **696/720 根、恰缺 06-29 全天**（两种归档的洞不重合）。
    用 kline 当代理会把这一族**全判成"待补"**，让人反复去补一个源侧根本没有的洞。

    🔴 **两档必须取并集**（2026-11-12，DEF-20261112-04）：monthly 归档存在**整段缺小时**的洞
    （06-29 / 2022-10-02 整天），而同一时刻的 **daily 归档是齐的**。只读 monthly 会把
    "每天都能补的行"报成「源侧缺（不可愈）」—— 判据在骗人，运维据此得出"补不动"的错误结论。
    因此：monthly（月首日目录下的 `.gz`）∪ daily（`<YYYY-MM-DD>/<SYM>.markPriceKlines.1h.daily.gz`，
    仅 `>= MARK_PRICE_DAILY_START` 的月份才有）。

    读法（三层口径，`AGENTS.md` 硬约束 3b）：原始层 `.gz` 只是容器，**gunzip 后 = 源字节 = zip**
    ⇒ 必须再解 zip 取包内 CSV。月度路径 `<RAW_ROOT>\\crypto\\<YYYY-MM-01>\\<SYM>.markPriceKlines.1h.gz`
    （实测 588/595 个 (符号,月) 对命中）；daily 路径
    `<RAW_ROOT>\\crypto\\<YYYY-MM-DD>\\<SYM>.markPriceKlines.1h.daily.gz`。

    解析失败**抛异常**（由调用方记 `unknown`），两档任一坏都不许静默当成"源侧缺"。
    """
    from pathlib import Path as _P
    root = _P(raw_root) if raw_root is not None else _RAW_ROOT
    ck = (sym, month)
    if cache is not None and ck in cache:
        return cache[ck]
    crypto = root / "crypto"
    hours: set | None = None
    f = crypto / f"{month}-01" / f"{sym}.markPriceKlines.1h.gz"
    if f.is_file():
        hours = _mp_archive_hours_from_gz(f)
    # ── daily 兜底档（DEF-20261112-04）：只要该月有 daily 物理起点之后的日目录就读 ──
    try:
        _y, _m = int(month[:4]), int(month[5:7])
        _first = _date(_y, _m, 1)
    except (TypeError, ValueError):
        _first = None
    if _first is not None and _first >= MARK_PRICE_DAILY_START:
        import calendar
        for _dd in range(1, calendar.monthrange(_y, _m)[1] + 1):
            p = crypto / f"{month}-{_dd:02d}" / f"{sym}.markPriceKlines.1h.daily.gz"
            if not p.is_file():
                continue
            ds = _mp_archive_hours_from_gz(p)
            hours = ds if hours is None else hours | ds
    if cache is not None:
        cache[ck] = hours
    return hours


def _hour_ms(ts) -> int:
    """时间戳 → 所在**整点**的毫秒（UTC；与归档 `open_time` 同一口径）。

    🔴 **2026-11-12 修（C10 归因假阳性，实测 815 行）**：naive `datetime` 一律**当 UTC**
    （`replace(tzinfo=timezone.utc)` 后取 epoch）；**不许**直接 `naive.timestamp()` ——
    它按**本机时区**解释（本机 Asia/Shanghai = +8）⇒ 整点整体 **−8h**：
    `2026-06-29 00:00` 被映射成 `06-28 16:00`，于是在月度归档里"命中"了**别的整点**，
    把「源侧本来就没有这一格」误报成「待补」。带 tzinfo 的输入照原样 `astimezone(utc)`。

    口径依据（实测，`工作区\\数据运维\\20261112\\_probe_tz_truth.py`）：库内**本来有效**的
    `funding.mark_price` 与归档 `open` 在 **t 整点**对得上（142/144），在 t−8h 对不上 ⇒
    `funding_time` 与归档都是 **UTC naive**，正确映射就是 t 本身。
    """
    if isinstance(ts, str):
        ts = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    else:
        ts = ts.astimezone(timezone.utc)
    return int(ts.replace(minute=0, second=0, microsecond=0).timestamp()) * 1000


def mark_price_attribution(bad_rows: list, hours_of, *, floor: _date = MARK_PRICE_FLOOR,
                          listed=None) -> dict:
    """把「无效 `mark_price` 的行」分成 **源侧缺（不可愈）/ 未下载（可愈）/ 待补（可愈）/
    归因未知**（纯函数）。

    `bad_rows` = `[(symbol, funding_time), …]`（`funding_time` 为 datetime 或 ISO 串）；
    `hours_of(symbol, "YYYY-MM")` → 该月归档整点集合 / `None`（无归档）；解析失败让它抛。
    `listed(symbol, "YYYY-MM") -> bool`（2026-11-19 加，**可选**）：该符号那个月**是否在市场里**
    （本平台用「库内 kline 该月有 bar」作证据）。不给 ⇒ 退回旧口径（无档一律算源侧缺）。

    🔴 为什么要这一支（2026-11-19 lead 实测反证）：旧口径的 ② 把「原始层没有该月归档文件」
    直接判成「源侧缺（不可愈）」，可原始层 `*.markPriceKlines.1h.gz` 只有 5,006 个月档、
    **2023-11~2025-11 基本空白** —— 那是**我们没下过**，不是 Binance 没有。把"没下载"
    说成"不可愈"，等于用归因列替自己的漏动作打掩护（判据在骗人）。

    规则（**顺序敏感**）：
      ① `funding_time` 的日期 < `floor` ⇒ **源侧缺**：归档起点之前，物理不可补；
         ——必须先判：这些月份偶尔有零星归档文件，混进"待补"会指错修复动作；
      ② 该 (符号,月) **无归档文件** 且 `listed` 说该月**未上市/无 kline** ⇒ 源侧缺（真没有）；
      ②b 该 (符号,月) **无归档文件** 但 `listed` 说该月**有 kline** ⇒ **未下载**（可愈：
         先跑归档下载，`--datasets mark_price`）；错判成 ② 就是本条要防的"归因骗人"；
      ③ 归档**有**该整点 ⇒ **待补**（源侧给过，库内坏值可以补）；
      ④ 归档**没有**该整点 ⇒ 源侧缺（整月/整天缺段，如 06-29 那种）；
      ⑤ 归档解析失败 ⇒ **归因未知**（`unknown`）—— 不许默认成"源侧缺"（会低估可补量），
         也不许默认成"待补"（会派错修复动作）。

    🔴 不变量：`source_absent + undownloaded + pending + unknown == len(bad_rows)`
       （自检钉住；任一支被写歪都会在自检里立刻红 —— 这是"归因列不许吞行"的牙齿）。
    🔴 本函数**不改任何阈值**：`status` 仍由 `mark_usable_stats` 按**全部无效行**判。
    """
    n_abs = n_pend = n_unk = n_und = 0
    ex_abs: list = []
    ex_pend: list = []
    ex_und: list = []
    unreadable: list = []
    for sym, ts in bad_rows:
        t = ts if not isinstance(ts, str) else datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if t.date() < floor:
            n_abs += 1
            if len(ex_abs) < 5:
                ex_abs.append((sym, str(t)[:16]))
            continue
        try:
            hrs = hours_of(sym, str(t)[:7])
        except Exception as e:                            # noqa: BLE001
            n_unk += 1
            if len(unreadable) < 5:
                unreadable.append(f"{sym}@{str(t)[:7]}: {type(e).__name__}")
            continue
        if hrs is None:
            _is_listed = False
            if listed is not None:
                try:
                    _is_listed = bool(listed(sym, str(t)[:7]))
                except Exception as e:                    # noqa: BLE001
                    # 「有没有上市」查不清 ⇒ 不许替自己开脱成"源侧缺"，记 unknown
                    n_unk += 1
                    if len(unreadable) < 5:
                        unreadable.append(f"{sym}@{str(t)[:7]} listed?: {type(e).__name__}")
                    continue
            if _is_listed:
                n_und += 1
                if len(ex_und) < 5:
                    ex_und.append((sym, str(t)[:16]))
            else:
                n_abs += 1
                if len(ex_abs) < 5:
                    ex_abs.append((sym, str(t)[:16]))
        elif _hour_ms(t) in hrs:
            n_pend += 1
            if len(ex_pend) < 5:
                ex_pend.append((sym, str(t)[:16]))
        else:
            n_abs += 1
            if len(ex_abs) < 5:
                ex_abs.append((sym, str(t)[:16]))
    total = n_abs + n_und + n_pend + n_unk
    if total != len(bad_rows):                            # 防御：分支写漏一条就当场炸，不许静默吞行
        raise RuntimeError(f"归因丢行：{total} != {len(bad_rows)}")
    return {"rows": len(bad_rows), "source_absent": n_abs, "undownloaded": n_und,
            "pending": n_pend, "unknown": n_unk, "floor": floor.isoformat(),
            "listable": listed is not None,
            "absent_examples": ex_abs, "undownloaded_examples": ex_und,
            "pending_examples": ex_pend, "unreadable_examples": unreadable}


def exclude_incurable_bad(rows: list, absent_by_sym: dict) -> list:
    """把「**源侧缺（不可愈）**」的行从无效行里扣掉（**纯函数**，DEF-20261120-02）。

    老板 2026-12-02 08:25 批：「批准把 500 行 `source_absent` 登记为不可愈（不补数、不填充）」。
    口径（写死，别放宽）：
      · **只扣 `source_absent`**（源侧物理不存在）；`pending` / `undownloaded` / `unknown`
        是**可愈**的，照旧计入无效行 —— 它们不在 `absent_by_sym` 里，本函数自然碰不到；
      · 三个阈值（1% / 90% / 30 行）一个字不动 —— 这里只改"喂给阈值的分子"；
      · 扣掉 ≠ 看不见：调用方必须把 `source_absent` 的原始行数写进 detail。
    `rows = [(sym, n, bad)]`、`absent_by_sym = {sym: n_absent}` ⇒ 返回新 `[(sym, n, bad_eff)]`。
    """
    return [(s, n, max(0, int(b) - int(absent_by_sym.get(str(s), 0))))
            for s, n, b in rows]


def _selftest_c10_incurable_cases() -> list:
    """C10 不可愈扣除（DEF-20261120-02，老板 2026-12-02 批）的自证 —— 三条都能变红。"""
    cases = []
    # ① 逐符号有效率 80% 本该 FAIL；这 200 行全是"源侧缺"⇒ 扣除后 PASS
    _rows = [("A", 1000, 200)]
    _abs = {"A": 200}
    _eff = exclude_incurable_bad(_rows, _abs)
    cases.append(("C10-不可愈① 200/1000 全为源侧缺 ⇒ 扣除后逐符号 100% ⇒ PASS（扣除真在工作）",
                  (mark_usable_stats(_eff)["status"], _eff[0][2]),
                  ("PASS", 0)))
    # ② 负例：把同一批行**重新计入**（= 退回旧口径）⇒ 必须回到 FAIL
    cases.append(("C10-不可愈② **负例**：同一批行不扣（退回旧口径）⇒ FAIL（扣错/没扣立刻红）",
                  mark_usable_stats(_rows)["status"], "FAIL"))
    # ③ 只扣源侧缺：同样的 200 行若不可愈为 0（= 全是可愈的 pending/undownloaded）⇒ 仍 FAIL
    cases.append(("C10-不可愈③ 可愈行**不被豁免**（absent_by_sym 为空 ⇒ 仍然 FAIL，不许一起放过）",
                  mark_usable_stats(exclude_incurable_bad(_rows, {}))["status"], "FAIL"))
    return cases


def _selftest_c10_attrib_cases() -> list:
    """C10 归因列（2026-11-10，数据侧三件套 ①）的自证：**每条分支都要能变红**。

    反证（改哪个 ⇒ 哪条红）：
      · 把「归档有该整点」也判成源侧缺 ⇒ ①红；
      · 把 floor 判断挪到归档判断之后（或删掉）⇒ ②红；
      · 把「无归档文件」判成待补 ⇒ ③红；
      · 把解析失败吞成"源侧缺"⇒ ④红（会**低估**可补量，指错修复动作）；
      · 分支漏写一支（丢行）⇒ ⑤红（函数内不变量 raise，这里也复核）；
      · `_mark_price_archive_hours` 少解一层（只 gunzip 不解 zip）⇒ ⑥红（现场 `.gz` 里是 zip）；
      · 删掉 daily 档（只读 monthly）⇒ ⑥b/⑩红（monthly 缺、daily 有 ⇒ 可补行被误报成源侧缺）；
      · 归档起点与 `加密归档源.py` 分叉 ⇒ ⑦红；daily 起点分叉 ⇒ ⑦b 红。
    """
    import gzip as _gz
    import io as _io
    import re as _re
    import tempfile as _tf
    import zipfile as _zf
    from pathlib import Path as _P

    MONTH = "2026-06"
    H_OK = datetime(2026, 6, 28, 20, 0)      # 归档里**有**
    H_HOLE = datetime(2026, 6, 29, 8, 0)     # 归档里**没有**（06-29 整天缺那一族）
    H_OLD = datetime(2019, 9, 10, 8, 0)      # floor 之前
    H_SHIFT = datetime(2026, 6, 29, 4, 0)    # 与 H_OK 差 **8h**：时区一偏就会被错判成"待补"
    # 🔴 夹具**不调用被测函数**（拿 `_hour_ms(H_OK)` 造夹具 = 自指 ⇒ 时区偏移永远绿，
    #    这正是 2026-11-12 那 815 行假阳性能活过 183 例自检的原因）。
    #    下面两个 ms 是 `datetime(…, tzinfo=utc).timestamp()*1000` **独立算出的字面量**。
    H_OK_MS = 1782676800000                  # 2026-06-28 20:00Z
    H_SHIFT_MS = 1782705600000               # 2026-06-29 04:00Z（= H_OK + 8h）
    hrs = {H_OK_MS}                          # 该月归档只有这一个整点

    def hours_of(sym, month):
        if (sym, month) == ("A", MONTH):
            return set(hrs)
        if (sym, month) == ("BOOM", MONTH):
            raise RuntimeError("归档坏了")
        return None                          # 无归档文件

    rows = [("A", H_OK), ("A", H_HOLE), ("BOOM", H_OK), ("A", H_OLD), ("NOARC", H_OK),
            ("A", H_SHIFT), ("LISTED", H_OK), ("BOOML", H_OK)]

    # 🔴 2026-11-19 加：`listed()` —— 该 (符号,月) 那个月**在市场里**吗。
    #    LISTED = 已上市但原始层没下过该月归档 ⇒ 必须落「未下载（可愈）」；
    #    NOARC  = 未上市 ⇒ 才是「源侧缺（不可愈）」；BOOML = 查不清 ⇒ 归因未知。
    def listed(sym, month):
        if sym == "BOOML":
            raise RuntimeError("上市状态查不清")
        return (sym, month) == ("LISTED", MONTH) or (sym, month) == ("A", MONTH)

    got = mark_price_attribution(rows, hours_of, listed=listed)
    got_nolisted = mark_price_attribution([("NOARC", H_OK)], hours_of)
    cases = [
        ("C10归因① 归档**有**该整点 ⇒ 待补；归档**没有**该整点 ⇒ 源侧缺（两条分支各自成立）",
         got["pending"] == 1 and ("A", str(H_OK)[:16]) in got["pending_examples"]
         and any(s == "A" and str(H_HOLE)[:10] in t for s, t in got["absent_examples"]),
         f"pending={got['pending']} absent={got['source_absent']} "
         f"pend_ex={got['pending_examples']}"),
        ("C10归因② floor（归档起点）之前的结算行**一律**源侧缺 —— 即便归档里恰好有该整点"
         "（顺序敏感：先判 floor，否则会指错修复动作）",
         not any(str(H_OLD)[:10] in t for _s, t in got["pending_examples"])
         and any(s == "A" and str(H_OLD)[:4] == t[:4] for s, t in got["absent_examples"]),
         f"floor={got['floor']} abs_ex={got['absent_examples']}"),
        ("C10归因③ 该 (符号,月) **无归档文件** ⇒ 源侧缺（不是「待补」：补也补不出来）",
         any(s == "NOARC" for s, _t in got["absent_examples"]), f"{got['absent_examples']}"),
        # 🔴 2026-11-19：`unknown` 现在有**两个**来源 —— ① 归档载荷读不出（`hours_of` 抛 ⇒ BOOM）；
        #    ② 上市状态查不清（`listed` 抛 ⇒ BOOML）。两条都属"不知道"，不许替自己开脱成源侧缺。
        #    改前这里只数 BOOM（==1）；加了 listed 通道后仍写 ==1 就是**判据在新通道上失明**
        #    ⇒ 自检当场红（实测 unknown=2）。故改成逐条点名，两个符号都必须出现在 unreadable 里。
        ("C10归因④ 归档**解析失败**/上市状态**查不清** ⇒ 记 `unknown`，**不许**算成源侧缺"
         "（会低估可补量）也不许算成待补（会派错工）",
         got["unknown"] == 2 and got["unreadable_examples"]
         and any("BOOM" in x for x in got["unreadable_examples"])
         and any("BOOML" in x for x in got["unreadable_examples"]),
         f"unknown={got['unknown']} unreadable={got['unreadable_examples']}"),
        ("C10归因⑤ 不变量：`源侧缺 + 未下载 + 待补 + 未知 == 无效行数`（归因列不许吞行）",
         (got["source_absent"] + got["undownloaded"] + got["pending"] + got["unknown"]
          == len(rows) == got["rows"]),
         f"{got['source_absent']}+{got['undownloaded']}+{got['pending']}+{got['unknown']}"
         f" vs {len(rows)}"),
        # 🔴 2026-11-19（lead 实测反证）：**未下载 ≠ 源侧缺**。原始层没有该月归档有两种原因：
        #    ① 那月没上市（源侧本来就没有）⇒ 不可愈；② 我们没下过（源侧有）⇒ 可愈、先下载。
        #    夹具：LISTED 有 kline（listed 真）却无档 ⇒ 必须落 undownloaded；NOARC 未上市 ⇒ 源侧缺。
        #    负例化身：把 listed 分支删掉（或 `hrs is None` 一律算源侧缺）⇒ 本条立刻红。
        ("C10归因⑪ **已上市但原始层无该月归档** ⇒ 落 `未下载`（可愈），不许算成源侧缺",
         got["undownloaded"] == 1
         and any(s == "LISTED" for s, _t in got["undownloaded_examples"])
         and not any(s == "LISTED" for s, _t in got["absent_examples"]),
         f"und={got['undownloaded']} und_ex={got['undownloaded_examples']}"),
        ("C10归因⑫ **未上市**的月份无归档 ⇒ 仍是源侧缺（不可愈，不是「未下载」）",
         any(s == "NOARC" for s, _t in got["absent_examples"])
         and not any(s == "NOARC" for s, _t in got["undownloaded_examples"]),
         f"und_ex={got['undownloaded_examples']} abs_ex={got['absent_examples']}"),
        ("C10归因⑬ `listed` 查不清 ⇒ 记 `unknown`（不许默认成源侧缺替自己开脱）",
         got["unknown"] == 2 and any("BOOML" in x for x in got["unreadable_examples"]),
         f"unknown={got['unknown']} unreadable={got['unreadable_examples']}"),
        ("C10归因⑭ 不给 `listed`（旧调用方）⇒ 口径不变：无档一律源侧缺、`未下载` 恒 0",
         got_nolisted["undownloaded"] == 0 and got_nolisted["source_absent"] == 1
         and got_nolisted["listable"] is False,
         f"{got_nolisted}"),
    ]

    # ⑥ 真实读盘：临时 raw_root 造 `<root>\crypto\2026-06-01\A.markPriceKlines.1h.gz`
    #    （**gzip 容器里装 zip**，与现场一致），只有 close>0 的行才算数。
    with _tf.TemporaryDirectory() as d:
        base = _P(d) / "crypto" / f"{MONTH}-01"
        base.mkdir(parents=True)
        csv = ("1719532800000,1,2,0.5,123.5,9,1719536399999,0,0,0,0,0\n"
               "1719536400000,1,2,0.5,0,9,1719539999999,0,0,0,0,0\n")  # close=0 ⇒ 不算
        buf = _io.BytesIO()
        with _zf.ZipFile(buf, "w") as z:
            z.writestr("A-1h-2026-06.csv", csv)
        (base / "A.markPriceKlines.1h.gz").write_bytes(_gz.compress(buf.getvalue()))
        # ⑥b 的 daily 夹具（DEF-20261112-04）：monthly **没有** H_HOLE 那一格，daily 有 ⇒ 并集里必须有它。
        #    H_HOLE = 2026-06-29 08:00Z ⇒ 1782720000000（同样独立算出的字面量）。
        H_HOLE_MS = 1782720000000
        dbase = _P(d) / "crypto" / "2026-06-29"
        dbase.mkdir(parents=True)
        dcsv = (f"{H_HOLE_MS},1,2,0.5,123.5,9,{H_HOLE_MS + 3599999},0,0,0,0,0\n")
        dbuf = _io.BytesIO()
        with _zf.ZipFile(dbuf, "w") as z:
            z.writestr("A-1h-2026-06-29.csv", dcsv)
        (dbase / "A.markPriceKlines.1h.daily.gz").write_bytes(_gz.compress(dbuf.getvalue()))
        (dbase / "D.markPriceKlines.1h.daily.gz").write_bytes(_gz.compress(dbuf.getvalue()))
        cache: dict = {}
        got6 = _mark_price_archive_hours("A", MONTH, raw_root=_P(d), cache=cache)
        got6b = _mark_price_archive_hours("NOPE", MONTH, raw_root=_P(d), cache=cache)
        got6c = _mark_price_archive_hours("A", MONTH, raw_root=_P(d), cache=cache)  # 命中缓存
        got6d = _mark_price_archive_hours("D", MONTH, raw_root=_P(d))
        cases.append((
            "C10归因⑥ 真读原始层：gz 里是 **zip**（gunzip 后须再解 zip）；`close<=0` 的行不算；"
            "无归档 ⇒ None；缓存复用一致",
            got6 == {1719532800000, H_HOLE_MS} and got6b is None and got6c == got6,
            f"hours={got6} noarc={got6b}"))
        cases.append((
            "C10归因⑥b monthly **缺**该整点、daily **有** ⇒ 两档取并集；只有 daily 的符号也**不是** None"
            "（只读 monthly 会把可补行报成「源侧缺」，判据在骗人 —— DEF-20261112-04）",
            H_HOLE_MS in (got6 or set()) and got6d == {H_HOLE_MS},
            f"union={got6} daily_only={got6d}"))
        # ⑩ 归因联动：真实读盘时，只在 daily 里的那一格必须落 `pending`（不是 `source_absent`）
        got10 = mark_price_attribution(
            [("A", H_HOLE)], lambda s, m: _mark_price_archive_hours(s, m, raw_root=_P(d)))
        cases.append((
            "C10归因⑩ 只在 daily 归档里的整点 ⇒ 归因落 `待补`、**不落** `源侧缺`"
            "（修前：monthly-only ⇒ absent+1，正是 2021-07 那 717 行被误报的机制）",
            got10["pending"] == 1 and got10["source_absent"] == 0,
            f"pending={got10['pending']} absent={got10['source_absent']}"))

    # ⑦ 归档起点与「加密归档源.py」同值（两处必须一个数，改一处就红）
    try:
        src = (Path(__file__).resolve().parents[1] / "落地" / "加密归档源.py").read_text(
            encoding="utf-8")
        m = _re.search(r"^MARK_PRICE_FLOOR\s*=\s*_date\((\d+),\s*(\d+),\s*(\d+)\)", src, _re.M)
        same = bool(m) and _date(int(m.group(1)), int(m.group(2)), int(m.group(3))) == \
            MARK_PRICE_FLOOR
        # ⑦b daily 起点也必须同值（DEF-20261112-04：monthly∪daily 的边界由它决定）
        m2 = _re.search(r"^MARK_PRICE_DAILY_START\s*=\s*_date\((\d+),\s*(\d+),\s*(\d+)\)",
                        src, _re.M)
        same2 = bool(m2) and _date(int(m2.group(1)), int(m2.group(2)), int(m2.group(3))) == \
            MARK_PRICE_DAILY_START
    except OSError:
        same = same2 = False
    cases.append(("C10归因⑦ 归档起点 `MARK_PRICE_FLOOR` 与 `落地\\加密归档源.py` **同值**"
                  "（分叉 ⇒ 归因边界与补齐脚本不一致，本条红）",
                  same, f"{MARK_PRICE_FLOOR}"))
    cases.append(("C10归因⑦b daily 起点 `MARK_PRICE_DAILY_START` 与 `落地\\加密归档源.py` **同值**"
                  "（分叉 ⇒ 两档并集边界与补齐脚本不一致，本条红）",
                  same2, f"{MARK_PRICE_DAILY_START}"))
    # ⑧ 阈值一个字都没动（分归因不是放宽）
    cases.append(("C10归因⑧ 分归因**没有**放宽阈值：全库 1% / 逐符号 90% / 30 行豁免 仍是原值",
                  (MARK_BAD_MAX_RATIO, MARK_SYM_MIN_COVER, MARK_SYM_MIN_ROWS) == (0.01, 0.90, 30),
                  f"{MARK_BAD_MAX_RATIO}/{MARK_SYM_MIN_COVER}/{MARK_SYM_MIN_ROWS}"))
    # ⑨ 时区钉子（2026-11-12 修的那条）：naive 输入按 **UTC** 解释。
    #    反证：把 `_hour_ms` 改回 `naive.timestamp()`（本机 TZ=+8 ⇒ 整体 −8h）⇒
    #    H_SHIFT(06-29 04:00) 被映射到 06-28 20:00（归档里恰好有）⇒ 待补 +1 ⇒ 本条红。
    got9 = mark_price_attribution([("A", H_SHIFT)], hours_of)
    cases.append((
        "C10归因⑨ 整点换算按 **UTC**：`2026-06-29 04:00` 不得被映射成 `06-28 20:00`"
        "（本机 TZ=+8 时 naive `.timestamp()` 整体 −8h ⇒ 源侧缺误报成待补；实测 815 行受害）",
        _hour_ms(H_SHIFT) == H_SHIFT_MS
        and _hour_ms("2026-06-29T04:00:00") == H_SHIFT_MS
        and _hour_ms(H_OK) == H_OK_MS
        and got9["pending"] == 0 and got9["source_absent"] == 1,
        f"hour_ms(04:00)={_hour_ms(H_SHIFT)} want={H_SHIFT_MS}｜"
        f"str={_hour_ms('2026-06-29T04:00:00')}｜pend={got9['pending']}"))
    return cases


def mark_usable_stats(rows: list, *, max_bad_ratio: float = MARK_BAD_MAX_RATIO,
                      sym_min_cover: float = MARK_SYM_MIN_COVER,
                      sym_min_rows: int = MARK_SYM_MIN_ROWS) -> dict:
    """`[(symbol, n_rows, n_bad), …]` → 判读结果（**纯函数**，离线可自证）。

    `n_bad` = 该符号在**可回测窗内**（1d bars 首根→末根）`mark_price` 无效的行数。
    """
    tot = sum(r[1] for r in rows)
    bad = sum(r[2] for r in rows)
    ratio = (bad / tot) if tot else 0.0
    worst = []
    for sym, n, b in rows:
        if n < sym_min_rows or not n:
            continue
        cover = (n - b) / n
        if cover < sym_min_cover:
            worst.append((sym, n, b, cover))
    worst.sort(key=lambda x: (x[3], -x[2]))
    status = "PASS"
    if tot == 0:
        status = "WARN"
    elif ratio > max_bad_ratio or worst:
        status = "FAIL"
    elif bad:
        status = "WARN"
    return {"rows": tot, "bad": bad, "ratio": ratio, "worst": worst, "status": status,
            "max_bad_ratio": max_bad_ratio, "sym_min_cover": sym_min_cover,
            "sym_min_rows": sym_min_rows}


def c10_funding_mark_price(con, rep: Report) -> None:
    """C10：资金费**标记价可用率**（引擎视角；窗 = `1h`∪`1d` bars 的并集首末之间）。

    🔴 **窗为什么是 1h ∪ 1d 的并集**（2026-10-20 对抗式复核指出，修前只看 `1d`）：
    实测 **9 只符号的 1d 起点晚于 1h**（最多 1087 天），其中 4 只在"1d 窗外、1h 窗内"的盲区里
    有 546 行坏值 —— **1h 策略会真的丢这些费，而只看 1d 的判据一条都看不见**。
    取并集 = 只把判据看得更宽（更严），不放宽任何阈值。
    ⚠️ 已知边界（`PASS ≠ 零缺漏`）：① 1% 阈值对全库 ≈ 2.2 万行；② 逐符号 <90% 才红、<30 行豁免；
    ③ **"funding 整段没有行"不进本判据的分母**（那类由 C3/C4b 的日/点级判据管，但两者都不判
    "中途整段缺失"；现库实测该形态几乎不存在：bars 窗内应有 16,279 个 (符号,月)、实际 16,278）。
    """
    try:
        rows = con.execute("""
            WITH k AS (SELECT symbol, min(ts) AS kmin, max(ts) AS kmax
                       FROM kline WHERE freq IN ('1h', '1d') GROUP BY symbol)
            SELECT f.symbol, count(*) AS n,
                   count(*) FILTER (WHERE f.mark_price IS NULL
                                      OR NOT isfinite(f.mark_price)
                                      OR f.mark_price <= 0) AS n_bad
            FROM funding f JOIN k ON k.symbol = f.symbol
            WHERE f.funding_time >= k.kmin AND f.funding_time <= k.kmax
            GROUP BY 1
        """).fetchall()
    except Exception as e:                                        # noqa: BLE001
        rep.add("C10", "资金费标记价可用率", "FAIL",
                f"查询失败：{type(e).__name__}: {str(e)[:160]}（fail-closed：判不了就判红）")
        return
    got = mark_usable_stats([tuple(r) for r in rows])
    # 🔴 2026-11-10（数据侧三件套 ①）：**分归因** —— 同样一句"3,534 行无效"，其中
    #    「源侧缺」再补也补不出来、「待补」才值得派工。归因证据 = **原始层 markPriceKlines 归档**
    #    （不是库内 kline 1h —— 实测两者洞不重合，用错的代理会把 06-29 那族全判成"待补"）。
    #    ⚠️ 阈值一个字没改：`got["status"]` 仍由 `mark_usable_stats` 按**全部无效行**定。
    attr = None
    if got["bad"]:
        try:
            bad_rows = con.execute("""
                WITH k AS (SELECT symbol, min(ts) AS kmin, max(ts) AS kmax
                           FROM kline WHERE freq IN ('1h', '1d') GROUP BY symbol)
                SELECT f.symbol, f.funding_time
                FROM funding f JOIN k ON k.symbol = f.symbol
                WHERE f.funding_time >= k.kmin AND f.funding_time <= k.kmax
                  AND (f.mark_price IS NULL OR NOT isfinite(f.mark_price)
                       OR f.mark_price <= 0)
            """).fetchall()
            _cache: dict = {}
            # 🔴 2026-11-19 加：`listed(symbol, 月)` —— 该月**库内 kline 有 bar** 才算"在市场里"。
            #    用来把「原始层没下过该月归档」与「那月根本没上市」分开：
            #    前者是**未下载（可愈）**，后者才是源侧缺（不可愈）。证据来源 = 业务层 kline，
            #    与 `funding` 同库、同一份标的宇宙，不需要额外数据。
            _listed_pair = set()
            for _s, _m in con.execute(
                    "SELECT DISTINCT symbol, strftime(ts, '%Y-%m') FROM kline "
                    "WHERE freq IN ('1h','1d')").fetchall():
                if _s and _m:
                    _listed_pair.add((str(_s), str(_m)))

            def _listed(sym, month, _pairs=_listed_pair) -> bool:
                return (str(sym), str(month)) in _pairs

            attr = mark_price_attribution(
                [tuple(r) for r in bad_rows],
                lambda s, m: _mark_price_archive_hours(s, m, cache=_cache),
                listed=_listed)
        except Exception as e:                                    # noqa: BLE001
            # 归因失败**不许**把判据降级：`got` 已经算出来了，照常按它判红/绿；
            # 归因只是"指向修复动作"的附加信息 ⇒ 记进 detail 让它是可见的失败，而不是静默。
            attr = {"error": f"{type(e).__name__}: {str(e)[:120]}"}
    _attr_txt = ""
    _attr_col: dict = {}
    if attr and "error" not in attr:
        # 三桶分开写（2026-11-19）：**未下载**必须与**源侧缺**分开 —— 前者是我们的漏动作、可愈；
        # 混成一桶等于用归因列替漏动作打掩护（lead 实测反证：2023-11~2025-11 原始层 markPrice
        # 月档基本空白，而那段 Binance 明明有归档）。
        _attr_txt = (f"｜归因：**源侧缺 {attr['source_absent']:,} 行（不可愈**：归档起点 "
                     f"{attr['floor']} 之前，或该月未上市/源侧确无该整点）**"
                     f"/ 未下载 {attr['undownloaded']:,} 行（可愈：先跑归档下载）**"
                     f"/ 待补 {attr['pending']:,} 行（可愈：归档有该整点，直接补）**")
        if attr["unknown"]:
            _attr_txt += f" / 归因未知 {attr['unknown']:,} 行（归档解析失败/上市状态查不清，见 --json）"
        _attr_col = {"source_absent": attr["source_absent"],
                     "undownloaded": attr["undownloaded"], "pending": attr["pending"],
                     "unknown": attr["unknown"], "floor": attr["floor"],
                     "listable": attr.get("listable"),
                     "absent_examples": attr["absent_examples"],
                     "undownloaded_examples": attr.get("undownloaded_examples", []),
                     "pending_examples": attr["pending_examples"]}
    elif attr:
        _attr_txt = f"｜归因失败（{attr['error']}）—— 判据不受影响，仅缺归因"
    # 🔴 DEF-20261120-02（老板 2026-12-02 08:25 批）：**源侧缺（不可愈）不计入无效行**。
    #    判定在 `mark_usable_stats` 里定型、而归因是**汇总不是逐符号** ⇒ 必须先按符号重算一次
    #    不可愈行数，再用 `exclude_incurable_bad` 扣掉后**重新判一次**；阈值一个字不动。
    #    只扣 `source_absent`：pending/undownloaded/unknown 不在 `_absent_by_sym` 里 ⇒ 照旧计入。
    got_eff = got
    _absent_by_sym: dict = {}
    if attr and "error" not in attr and int(attr.get("source_absent") or 0) > 0:
        try:
            _by_sym: dict = {}
            for _sym, _ft in bad_rows:
                _by_sym.setdefault(str(_sym), []).append((_sym, _ft))
            for _sym, _rs in _by_sym.items():
                _a = mark_price_attribution(
                    [tuple(x) for x in _rs],
                    lambda s, m: _mark_price_archive_hours(s, m, cache=_cache),
                    listed=_listed)
                if int(_a.get("source_absent") or 0) > 0:
                    _absent_by_sym[_sym] = int(_a["source_absent"])
            if _absent_by_sym:
                got_eff = mark_usable_stats(exclude_incurable_bad(rows, _absent_by_sym))
                _attr_txt += (f"｜🔴 口径（老板 2026-12-02 08:25 批）：**源侧缺 "
                              f"{sum(_absent_by_sym.values()):,} 行按不可愈处理、不计入无效行**"
                              f"（上面仍可见）；pending/undownloaded/unknown 照旧计入 ⇒ "
                              f"判读用 {sum(r[2] for r in exclude_incurable_bad(rows, _absent_by_sym)):,} 行"
                              f"（原 {got['bad']:,}）")
        except Exception as e:                                    # noqa: BLE001
            _absent_by_sym = {}
            _attr_txt += (f"｜⚠ 逐符号不可愈扣除失败（{type(e).__name__}: {str(e)[:80]}）"
                          f"⇒ 按原口径判（不放宽）")
    fix = ("修：① **未下载**那部分先跑 `%PY% scripts\\v2\\落地\\加密归档源.py "
           "--datasets mark_price --start <月> --end <月>` 把 markPriceKlines 月档下到原始层；"
           "② **待补**那部分同一条命令就会只补无效行；"
           "③ **源侧缺**那部分补不出来（归档起点之前或源侧确无该整点）")
    if got_eff["status"] == "PASS":
        # 🔴 两条措辞**必须分开**（自检 `C10 全可用 ⇒ PASS 且给出可判读的行数` 钉的是前者）：
        #    · 无不可愈扣除 ⇒ "引擎**全部**可用 / 无效 0 行"（真·零无效）
        #    · 有扣除      ⇒ 只能说"引擎可用"，且必须点明扣了多少（否则把"扣出来的 PASS"说成"全都好"）
        _ptxt = (f"可回测窗内 {got['rows']:,} 行资金费**引擎可用**（mark_price 无效 "
                 f"{got['bad']:,} 行**全部为源侧缺（不可愈）**、已按老板 2026-12-02 批扣除"
                 f"；判红线 {got['max_bad_ratio']:.0%} 未动）"
                 if _absent_by_sym else
                 f"可回测窗内 {got['rows']:,} 行资金费**引擎全部可用**（mark_price 无效 0 行；"
                 f"判红线 {got['max_bad_ratio']:.0%} 未动）")
        rep.add("C10", "资金费标记价可用率", "PASS", _ptxt + _attr_txt,
                extra=_attr_col or None)
        return
    detail = (f"可回测窗内 {got['rows']:,} 行里 **{got['bad']:,} 行 mark_price 无效**"
              f"（{got['ratio']:.1%}；这些行**喂不进引擎**——引擎整表 fail-closed 会因此拒跑整轮，"
              f"上游导出时须先按 B3 `is_valid` 筛掉）；"
              f"判红线 = 全库 {got['max_bad_ratio']:.0%} / 逐符号有效率 "
              f"{got['sym_min_cover']:.0%}（行数 >= {got['sym_min_rows']}）")
    if got_eff["worst"]:
        ex = ", ".join(f"{s}({n - b}/{n}={c:.0%})" for s, n, b, c in got_eff["worst"][:4])
        detail += f"；不达标符号 {len(got['worst'])} 只，例：{ex}"
    rep.add("C10", "资金费标记价可用率", got_eff["status"], detail + _attr_txt + "；" + fix,
            extra=_attr_col or None)


# ---------------------------------------------------------------- C11 频段水位 / 5m 齐整度
#
# 🔴 2026-10-26 新增（缺陷单 DEF-20261024-05）：C1~C10 全绿过，而**同一天入库的各频段水位差 1~2 天**、
#   40 只策略池的 5m 逐时刻覆盖率只有 82.7%（20 天窗口 4418/5345），下游 `replay_parity.py`
#   取 40 只交集只剩 **87 根** ⇒ "分钟级多标的"策略在库内根本跑不出正确读数，而**没有任何判据看见**。
#   两条子判据（都按"**当日同源**"口径，不与自然日/墙体时间纠缠）：
#     C11a 频段水位：每个 freq 的 `max(ts)` 与 `1m` 的 `max(ts)` 差 ≤ 26h（逐个 freq 报，1d 允许超前）
#     C11b 策略池齐整度：① **逐只** 5m 末根落后该标的 1m 末根 ≤ 26h；
#                        ② 池内**全齐**时刻占"池内出现过的时刻" ≥ 99%
#                        ③ 该**全齐时刻的绝对根数** ≥ 5000（2026-10-27 加，见 `C11_POOL_MIN_BARS`：
#                           占比的分母会被缺口缩小 ⇒ 只有占比一条时"窗里只剩 5 天"也能全绿）
#   ⚠️ 阈值 26h / 99% / 5000 根来自缺陷单验收，**不许为了变绿下调**（要先补数据，见 detail 里的补数命令）。

C11_FREQ_LAG_H = 26.0          # 频段水位 vs 1m 的容差（小时）
C11_COVER_MIN = 0.99           # 策略池"全齐时刻"占比下限
C11_WINDOW_DAYS = 20           # 齐整度回看窗口（与缺陷单验收同窗）
#: 🔴 池内**交集根数**的绝对下限（2026-10-27 新增，DEF-20261024-05 验收 ② 的原话
#: 「策略池 40 只在最近 20 天内的 5m 时间集交集 ≥ 5000 根」）。
#: 为什么在"占比 ≥ 99%"之外**还要**一条绝对数：占比的分母是"池内出现过的时刻"，而
#: **那个分母本身会被缺口缩小** —— 若 20 天窗里其实只有 5 天有数据，`union` 就只有 1440，
#: 40 只全齐时占比 = **100%** 却只有 1440 根（下游取交集直接没用）。实测 2026-10-24 现场
#: 就是这种"占比口径还能绿、绝对根数已废"的形态（4418/5345 = 82.7%，交集 4418 根）。
#: 20 天 × 288 根 = **5760** 是窗内上限 ⇒ 5000 根 ≈ 追平到 87%（与缺陷单同值，**不许下调**）。
C11_POOL_MIN_BARS = 5000


def strategy_pool(limit: int = 40, root=None) -> list:
    """**策略池** = `apps\\strategy\\examples\\crypto\\**\\*.py` 里出现**次数最多**的 `crypto:` 清单。

    为什么要从策略文件里取（而不是在判据里写死一份 40 只）：缺陷单的原话是"**策略池** 40 只"，
    写死一份就是又造一个会漂的第二事实源（策略换池 ⇒ 判据还在核旧池，静默假绿）。
    取"众数"是机械口径：当前 8 个加密策略里 7 个共用同一份 40 只清单，众数 = 它。
    🔴 2026-11-22 起策略库按**家族分目录**（`<家族>/<name>.py`，迭代在 `versions/`）⇒ 必须
    **递归**扫；`_retired`（退役）不参与众数。只扫扁平 `*.py` 会扫到 0 个 ⇒ 静默假绿。
    读不到（目录/正则变了）⇒ 返回 `[]`，C11b 记 **SKIP 并说明**（不当通过）。
    """
    import re                                                       # noqa: PLC0415
    from pathlib import Path as _P                                  # noqa: PLC0415
    base = _P(root or (_P(__file__).resolve().parents[3] / "apps" / "strategy"
                       / "examples" / "crypto"))
    cnt: dict = {}
    for p in sorted(q for q in base.rglob("*.py") if "_retired" not in q.parts):
        try:
            txt = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for m in re.finditer(r'"universe"\s*:\s*\[(.*?)\]\s*,', txt, re.S):
            mm = re.search(r"crypto:([^\"']+)", m.group(1))
            if not mm:
                continue
            syms = tuple(s.strip() for s in mm.group(1).split(",") if s.strip())
            if len(syms) >= 10:                      # 忽略"只有 1~3 只"的 demo/最小例
                cnt[syms] = cnt.get(syms, 0) + 1
    if not cnt:
        return []
    best = max(cnt.items(), key=lambda kv: (kv[1], len(kv[0])))[0]
    return list(best)[:limit]


def c11_freq_coverage(con, rep: Report, *, pool=None) -> None:
    """C11：频段水位（a）+ 策略池 5m 齐整度（b）。见上方常量区的来由。"""
    wm = kline_watermarks(con)              # {(symbol, freq): max(ts)}
    per_freq: dict = {}
    for (_s, _f), _t in wm.items():
        if _t and (_f not in per_freq or _t > per_freq[_f]):
            per_freq[_f] = _t
    base = per_freq.get("1m")
    if not base:
        rep.add("C11a", "频段水位（vs 1m）", "SKIP", "库里没有 1m 数据 ⇒ 无从对表")
        return
    lag, bad = {}, []
    for f, mx in sorted(per_freq.items()):
        h = (base - mx).total_seconds() / 3600.0      # >0 = 落后于 1m；1d 常超前 ⇒ 负值
        lag[f] = round(h, 1)
        if h > C11_FREQ_LAG_H:
            bad.append(f"{f} 落后 {h:.1f}h")
    det = f"1m={base}；逐频段滞后(h) " + " ".join(f"{k}:{v}" for k, v in lag.items())
    fix = ("补数：`%PY% scripts\\v2\\落地\\加密日更.py --symbols all --freqs \"<落后档>\" "
           f"--start <该档末根+1天> --from-raw`（原始层若在；否则先 --raw-only 同窗口）")
    rep.add("C11a", "频段水位（vs 1m）", "FAIL" if bad else "PASS",
            (det + "；超容差：" + "、".join(bad) + f"（容差 {C11_FREQ_LAG_H:.0f}h）；" + fix)
            if bad else det)

    pool = [s.upper() for s in (pool or strategy_pool())]
    if not pool:
        rep.add("C11b", "策略池 5m 齐整度", "SKIP",
                "读不到策略池（`apps\\strategy\\examples\\crypto\\**\\*.py` 的 `crypto:` 清单）"
                "⇒ 本判据本次未核（不当通过）")
        return
    # ① 逐只：5m 末根 vs 该标的**自己的** 1m 末根（同源同标的，不用全局水位）
    stale = []
    for sym in pool:
        m5 = wm.get((sym, "5m"))
        m1 = wm.get((sym, "1m"))
        if m1 is None:
            continue                     # 该标的没有 1m ⇒ 由 C7 覆盖判据管，这里不重复报
        if m5 is None:
            stale.append(f"{sym}(无5m)")
        elif (m1 - m5).total_seconds() / 3600.0 > C11_FREQ_LAG_H:
            stale.append(f"{sym}(5m 落后 {(m1 - m5).total_seconds() / 3600.0:.0f}h)")
    # ② 逐时刻：池内**全齐**的时刻占比（窗口 = 1m 水位往回 C11_WINDOW_DAYS 天）
    lit = ",".join("'" + s.replace("'", "''") + "'" for s in pool)
    lo = base - __import__("datetime").timedelta(days=C11_WINDOW_DAYS)
    full = con.execute(f"""
        select count(*) from (select ts from kline where freq='5m' and symbol in ({lit})
                              and ts >= ? group by ts having count(distinct symbol) = ?)
    """, [lo, len(pool)]).fetchone()[0]
    union = con.execute(f"""
        select count(distinct ts) from kline where freq='5m' and symbol in ({lit}) and ts >= ?
    """, [lo]).fetchone()[0]
    cov = (full / union) if union else 0.0
    bad2 = (cov < C11_COVER_MIN) or bool(stale) or (full < C11_POOL_MIN_BARS)
    det = (f"池 {len(pool)} 只（策略 `crypto:` 众数清单）；近 {C11_WINDOW_DAYS} 天"
           f"全齐时刻 {full:,}/{union:,} = {cov:.1%}（下限 {C11_COVER_MIN:.0%}；"
           f"**交集根数下限 {C11_POOL_MIN_BARS:,}**）；"
           f"末根落后 >{C11_FREQ_LAG_H:.0f}h 的 {len(stale)} 只")
    if stale:
        det += "，例：" + "、".join(stale[:6])
    if bad2:
        det += (f"；下游后果：池内取交集后序列被削（{full:,} 根 / 下限 {C11_POOL_MIN_BARS:,}）。"
                "补数：`%PY% scripts\\v2\\落地\\加密日更.py --symbols all --freqs \"5m\" "
                f"--start <池内最早缺日> --from-raw`")
    rep.add("C11b", "策略池 5m 齐整度", "FAIL" if bad2 else "PASS", det)


# ---------------------------------------------------------------- C12 原始层→库 对账
#
# 🔴 2026-10-26 新增（缺陷单 DEF-20261026-21）：**「拉了没入库」在判据里是盲区**。
#   现场：原始层 `raw\crypto\2026-10-26` 有 2,579 份 `.gz`、10-25 有 4,799 份，
#   而 `crypto.kline` 的 1h/4h/8h 停在 **2026-10-23 16:00**、`import_log` 10-26 只有 1 行。
#   为什么既有判据全绿（三处**自指**）：
#     · C11a 的锚是**库里 1m 的 max(ts)** —— 全库一起停 ⇒ 各档滞后相同 ⇒ 绿；
#     · C7 覆盖 / 新鲜度的锚也是**库内水位**；· `md_tools status` 的 crypto 行**只报不判**。
#   ⇒ 必须引入一个**库外锚**：**原始层**（源已经取到、字节就在盘上）。
#   两条子判据，方向相反、合起来才是闭环：
#     C12a 原始层有、库里没有 ⇒ **漏入库**（本单现场）
#     C12b 库里有、账本没记   ⇒ **黑户 bar**（账实不符，写侧不读回的另一半风险）
#   ⚠️ 口径说明（不许悄悄放宽）：容差 `C12_TOL_DAYS=1` 来自 AGENTS 的既有承诺
#   「库里加密数据当天最多落后 1 天」—— **不是**为了让当下的红变绿而设的；
#   一旦库里落后超过 1 天，本条就判 FAIL（现场 1h/4h/8h 落后 2~3 天 ⇒ 必然红）。

C12_TOL_DAYS = 1          # 允许「原始层已到 D、库还停在 D-1」（见上）
C12_SCAN_DAYS = 15        # 原始层回看多少个日目录（10-25 一天 4,799 份 ⇒ 15 天 ≈ 7 万条目，秒级）
C12_MIN_ABS = 3           # 逐档"落后标的数"的绝对下限：≤2 只算零星（新股/退市边缘）
C12_MAX_FRAC = 0.02       # 逐档"落后标的占比"上限：>2% 才判红（避免单只噪声天天红）
#: C12b 的**存量/增量分界**：本判据上线日 = 2026-10-26。此前 `--from-raw` 历史回补的账本行
#: 书写口径没有留档 ⇒ 存量只报数（WARN）；**等于或晚于这一天的"黑户 bar"一律 FAIL**。
C12B_SINCE = "2026-10-26"


def raw_latest_by_pair(raw_root=None, scan_days: int = C12_SCAN_DAYS) -> dict:
    """扫原始层 `raw\\crypto\\<YYYY-MM-DD>\\<SYMBOL>.klines.<freq>.gz` → `{(sym,freq): 最新归档日}`。

    只读**文件名**（不读字节）：日更请求的 `endTime` 是"现在"，所以"某 (标的,档) 在 D 日
    有归档" ⇒ **源侧至少供到了 D 日** —— 这就是"库里应该到哪儿"的**外部下界**。
    目录不存在 / 空 ⇒ 返回 `{}`（调用方必须据此判 SKIP/FAIL，不许当"全齐"）。
    """
    from pathlib import Path as _P                                  # noqa: PLC0415
    if raw_root:
        root = _P(raw_root)
    else:
        try:
            from 路径 import RAW_ROOT                               # noqa: PLC0415
            root = _P(RAW_ROOT) / "crypto"
        except Exception:                                          # noqa: BLE001
            root = _P(__file__).resolve().parents[3] / "raw" / "crypto"
    if not root.is_dir():
        return {}
    days = sorted(p.name for p in root.iterdir() if p.is_dir() and p.name[:1].isdigit())[-scan_days:]
    out_map: dict = {}
    for d in days:
        try:
            names = [f.name for f in (root / d).iterdir() if f.name.endswith(".gz")]
        except OSError:
            continue
        for n in names:
            parts = n[:-3].split(".")
            if len(parts) != 3 or parts[1] != "klines":
                continue
            key = (parts[0].upper(), parts[2])
            if out_map.get(key, "") < d:
                out_map[key] = d
    return out_map


def raw_lake_gaps(raw_latest: dict, lake_last: dict, *, tol_days: int = C12_TOL_DAYS) -> dict:
    """**纯函数**（`--selftest` 直接覆盖）：逐档统计"原始层已到、库里没到"的标的。

    参数：`raw_latest={(sym,freq): 'YYYY-MM-DD'}`、`lake_last={(sym,freq): date|None}`。
    返回：`{freq: {"pairs": n, "behind": [(sym, raw_day, lake_day_text)], "worst": 落后天数}}`。
    `lake_last` 里没有该 (标的,档) ⇒ 记 `lake_day=None`（**库里一根都没有**，是最严重的一档）。
    """
    from datetime import date as _d, datetime as _dt, timezone as _tz   # noqa: PLC0415
    # 🔴 2026-10-30（老板批准，单 = DEF-20261030-04）：**"今天"的原始层不参与判据**。
    #    c1 每小时落原始层，而入库只在 23:00 的 cryptonight 做 ⇒ 白天库里必然没有今天，
    #    拿它去判"漏入库"是判据自身的假阳（实测 2026-10-30 白天报 55 只落后，全是这一条）。
    #    ⚠️ 不是放宽：真欠账（原始层 10-28 / 库 10-25，差 3 天）照旧判红。
    _today_utc = _dt.now(_tz.utc).date()
    # 🔴 DEF-20261201-02（2026-12-01，**变严**）：容差只许覆盖「该档**最新一天**还没入库」。
    #    旧口径 `(rd - ll).days <= tol_days` 对**任何**落后 1 天都放过 ⇒ 出现"中间整天缺、
    #    后面那几天又补上了"也被容差吃掉（单里的病灶）。现在先算每档的 raw 最新日，
    #    `rd < 该档 raw_max`（= 后面已有更新的原始层意味着这天本该入过）且仍有落后 ⇒ 不看容差。
    _freq_raw_max: dict = {}
    for (_s0, _f0), _d0 in raw_latest.items():
        try:
            _rd0 = _dt.strptime(str(_d0)[:10].replace("-", ""), "%Y%m%d").date()
        except ValueError:
            continue
        if _rd0 >= _today_utc:
            continue
        if _f0 not in _freq_raw_max or _rd0 > _freq_raw_max[_f0]:
            _freq_raw_max[_f0] = _rd0
    per: dict = {}
    for (sym, freq), day in raw_latest.items():
        ll = lake_last.get((sym, freq))
        if isinstance(ll, _dt):
            ll = ll.date()
        elif isinstance(ll, str):
            ll = _dt.strptime(ll[:10].replace("-", ""), "%Y%m%d").date()
        try:
            rd = _dt.strptime(str(day)[:10].replace("-", ""), "%Y%m%d").date()
        except ValueError:
            continue
        if rd >= _today_utc:
            continue                       # 还没到入库时点（23:00 cryptonight）⇒ 不判
        # 🔴 DEF-20261201-02（acceptance 负例）：**整天缺日一律判**，不吃日级容差。
        #    豁免只剩一条 = `rd >= 今天(UTC)`（上面已 continue，入库窗口没到）。
        #    旧口径 `(rd - ll).days <= tol_days` 会把"raw 有 D、库里 D 整天 0 行"当成容差内放过。
        if ll is not None and ll >= rd:
            continue                       # 库已追平该标的的原始层最新日
        st = per.setdefault(freq, {"pairs": 0, "behind": [], "worst": 0})
        st["pairs"] += 1
        dd = (rd - ll).days if ll is not None else 9999
        st["worst"] = max(st["worst"], dd)
        st["behind"].append((sym, str(rd), "无" if ll is None else str(ll)))
    # `pairs` 要算**全量**（含已齐的），否则占比会被"只数落后的"放大
    for freq in {f for (_s, f) in raw_latest}:
        st = per.setdefault(freq, {"pairs": 0, "behind": [], "worst": 0})
        st["pairs"] = sum(1 for (_s, f) in raw_latest if f == freq)
    for st in per.values():
        st["behind"].sort()
    return per


def c12_raw_lake(con, rep: Report, *, wmax: dict | None = None, raw_root=None) -> None:
    """C12：**原始层（库外锚）→ 库** 的对账。见上方常量区的来由与口径。"""
    if not wmax:
        wmax = kline_watermarks(con)
    lake_last = {k: (v.date() if v is not None else None) for k, v in (wmax or {}).items()}
    raw = raw_latest_by_pair(raw_root)
    if not raw:
        rep.add("C12a", "原始层→库 覆盖对账", "SKIP",
                "原始层 crypto 域读不到任何 klines 归档 ⇒ 外部锚不可用（本判据本次未核，"
                "不当通过；查 `D:\\A-data\\raw\\crypto`）")
    else:
        per = raw_lake_gaps(raw, lake_last)
        bad, det = [], []
        for f, st in sorted(per.items()):
            nb, n = len(st["behind"]), st["pairs"]
            det.append(f"{f}:{nb}/{n}")
            if nb and nb >= max(C12_MIN_ABS, int(n * C12_MAX_FRAC)) and nb > 0:
                bad.append(f"{f} 落后 {nb}/{n} 只（最远 {st['worst']} 天，例 "
                           + "、".join(f"{s}→原始层{rd}/库{ld}" for s, rd, ld in st["behind"][:3])
                           + "）")
        fix = ("补数：`%PY% scripts\\v2\\落地\\加密日更.py --symbols all --freqs \"<档>\" "
               "--start <该档库内末根+1天> --from-raw`（原始层已在盘上，无需重新拉源）")
        rep.add("C12a", "原始层→库 覆盖对账", "FAIL" if bad else "PASS",
                ("逐档 落后/总数 " + " ".join(det) + f"（容差 {C12_TOL_DAYS} 天）；**漏入库**："
                 + "；".join(bad[:4]) + ("；" + fix if bad else "")) if bad
                else ("逐档 落后/总数 " + " ".join(det)
                      + f"（容差 {C12_TOL_DAYS} 天；原始层最新归档 "
                      + (max(raw.values()) if raw else "-") + "）"))
    # ── C12b 账本方向：**库里有、账本没记** ⇒ 账实不符 ────────────────────────
    #   `import_log.trade_date` 对 `dataset='kline'` 就是 **bar 所属日**（实测：1d 的
    #   PREDICTUSDT 记 10-25/10-26 两行，与库里 1d 末根 10-25 对得上）。
    #   所以不变量是「库内某 (标的,档) 的最后一根 bar 日 ≤ 该 (标的,档) 账本最新 trade_date」；
    #   违反 ⇒ 有 bar **没经过账本**（写侧跳过/直写），正是"账实不符"的可判形态。
    #   ⚠️ 反向（账本有、库里无）**不**在这里判：那是 C3 的活（它已按 未尝试/断了/未落全 三桶判）。
    #   🔴 2026-11-18（DEF-20261113-06 ②）：**水位只认"真落了行"的账本行** —— `status='ok' AND rows>0`。
    #   原来取 `max(trade_date)`（不过滤），现场形状是：**未来日的一批 `status='fail', rows=0` 行
    #   把水位顶到未来**（2026-11-13 实测 47 只标的有 2026-11-12 的 1h/1d bar，而账本里有 47 个
    #   `trade_date=2026-11-13, rows=0, status='fail'` 行，created_at 2026-11-12 19:46:21–19:52:27）
    #   ⇒ 46/47 个黑户被"伪水位"遮住，只报出 KSMUSDT/1h 1 个。
    #   ⚠️ 这是**收紧**（能判出原来判不出的黑户），不是放宽：fail 行不构成"数据已落"的证据。
    rows = con.execute("""SELECT symbol, freq, max(trade_date) FROM import_log
                          WHERE dataset='kline' AND status='ok' AND rows > 0
                          GROUP BY 1,2""").fetchall()
    led = {(str(s).upper(), str(f)): d for s, f, d in rows if d is not None}
    ghost, fresh = [], []
    for k, ll in lake_last.items():
        if ll is None:
            continue
        ld = led.get(k)
        if ld is None or ll > ld:
            rec = (f"{k[0]}/{k[1]}", str(ll), "无账本行" if ld is None else f"账本到 {ld}")
            ghost.append(rec)
            # 🔴 **存量 / 增量分界**（与 `原始层规则.lake_since=@INIT` 同一精神）：
            # 本判据 2026-10-26 才上线，此前 `--from-raw` 历史回补（2026-10-20 那次 1.587 亿行）
            # 的账本行书写口径**没有记录在案**（实测 676 个 (标的×档) 库内有 bar、账本无行，
            # 集中在 10-18~10-19）⇒ 存量只报数；**生效日之后**再出现 ⇒ 真回归 ⇒ FAIL。
            if str(ll) >= C12B_SINCE:
                fresh.append(rec)
    if not led:
        rep.add("C12b", "账本→库 对账（黑户 bar）", "SKIP",
                "import_log 里没有 kline 记录 ⇒ 无法对账（本判据本次未核）")
    else:
        det = (f"库内有 {len(ghost)} 个 (标的×档) 的末根 bar 日**晚于**账本最新 trade_date"
               f"（账实不符；账本水位只认 `status='ok' AND rows>0` 的行，"
               f"`rows=0/fail` 不构成「已落」证据）；其中**生效日 {C12B_SINCE} 之后**的 {len(fresh)} 个")
        if ghost:
            det += "；存量例：" + "、".join(f"{a} 库{b} {c}" for a, b, c in ghost[:4])
        if fresh:
            det += ("；🔴 **新发**（写侧绕过账本，查落地 `bulk_replace`/账本写入顺序）："
                    + "、".join(f"{a} 库{b} {c}" for a, b, c in fresh[:4]))
        if ghost and not fresh:
            det += ("；存量成因待定：`--from-raw` 历史回补（2026-10-20，1.587 亿行）的账本行"
                    "书写口径未留档 —— **先查清口径再决定是否升 FAIL**，本判据先只报数。"
                    "核对：`%PY% scripts\\v2\\落地\\加密日更.py --from-raw`")
        rep.add("C12b", "账本→库 对账（黑户 bar）",
                "FAIL" if fresh else ("WARN" if ghost else "PASS"), det)


# ---------------------------------------------------------------- C13 日更 c1 推进量
#
# 🔴 2026-10-27 新增（缺陷单 DEF-20261027-08）：**「永远未跑完」在判据里是盲区**。
#   现场：小时链 `--phase crypto` 每轮 1442s / 3054 请求，结论写「未跑完（下轮续，非失败）」，
#   连续 ≥24 小时 rc=1 而日志里 **0 条 ERROR** ⇒ 计划任务红、日志绿，谁看谁糊涂；
#   而 `ducklake_crypto` 的 1h/4h/8h 停在 4 天前 —— **"一直在续"和"根本没动"读数上不可区分**。
#   ⇒ 本条读**日更机械自己的台账**（`_state\日更\机械_crypto_*.json`），看 c1 的**完成量**有没有前进。
#   ⚠️ 它不是"再看一眼库内水位"（那是 C11，锚在库里，全库一起停时会互相印证为绿）。
#
#   2026-10-27 二次加固（本单验收 ①③）：
#    · 完成量取 **原始层新增文件数**（`原始层 N 份文件`）为主、`rows=` 为备 —— 文件数只有
#      **真取到**才会写（跳过已有不算），所以"连续 3 轮文件数 = 0 且仍在 defer" = 空转；
#    · 单轮墙钟 > `C13_ROUND_MAX_S`(1800s) ⇒ FAIL（本单验收 ③；账本里 `elapsed_s` 一直有，
#      但**从来没有判据看它** —— 2026-10-27 实测跑到 1696s / 撞锁那轮 2412s）。
#      ⚠️ 存量 / 增量分界 = `C13_ROUND_MAX_SINCE`：该时刻**之前**的轮次是在旧口径下跑的
#      （锁等待预算 2400s），只报 WARN；**该时刻之后**超 1800s ⇒ FAIL。这条分界**不许往后挪**。

C13_ROUNDS = 6          # 回看最近 N 轮小时链（**显示 + 墙钟**窗口；形态判定另见 C13_SCAN）
C13_STALL = 3           # 连续 N 轮完成量不增 ⇒ FAIL（"续跑"必须真前进）
C13_ROUND_MAX_S = 1800.0        # 小时链单轮墙钟上限（本单验收 ③）
C13_ROUND_MAX_SINCE = "2026-10-27T13:30"   # 超时判据的存量/增量分界（= 收紧锁等待的落地时刻）

# 🔴 2026-12-06（DEF-20261203-01）：**按步集分类量墙钟**，不是按 phase 名字。
#    现场：`机械_crypto_20261201-151504`（phase=crypto、11 步 b0..b9、2779.3s）与
#    `20261203-151505`（同形、2370.5s）是**闸开重试轮**（跑的是批处理步集），
#    旧实现只按 `phase != "cryptobatch"` 过滤 ⇒ 它们被 1800s 的小时链上限量 ⇒ 恒红（假红）。
#    ⇒ 判据：**步集覆盖全部批处理步**（或 phase 就是 cryptobatch）⇒ 归「批处理类」，
#      上限 = `C13_BATCH_ROUND_MAX_S`（= `tasks.json` 的 crypto-batch `timeoutSec` 9000）；
#      其余（小时链 c1 轮 / b5 独立补跑轮）仍按 1800s。
#    ⚠️ 这是**修正分类口径**、不是放宽：上限值仍分别写在两条常量里，谁都没被调大；
#      且「步集少一半的轮按 1800s 判」是负例（见自检 ㉞b），防止用"贴个批处理标签"洗白。
C13_BATCH_ROUND_MAX_S = 9000.0
C13_BATCH_STEPS = frozenset({"b0", "b0b", "b0c", "b0d", "b1", "b2", "b3", "b4",
                             "b7", "b8", "b9"})


def c13_is_batch_class(round_: dict) -> bool:
    """这一轮是不是**批处理类**（跑的是 b0..b9 全步集，或 phase 就是 cryptobatch）。"""
    if (round_.get("phase") or "") == "cryptobatch":
        return True
    return C13_BATCH_STEPS.issubset(set(round_.get("step_ids") or []))


# 🔴 2026-12-07（**DEF-20261207-01**，Leader 定口径）：**b5 通道轮**（步集 ⊆ `CRYPTO_B5_CHANNEL`）
#    的上限 = **该轮实际步集内各步 `timeout` 之和**，真值取 `日更机械.py::_crypto_steps_all` 的步表。
#    病灶：1800s 是给**小时链单步轮**的尺子；b5 通道轮（b5/b5b/b6/b8）结构上就是 4 步串行，
#    每步各有自己的预算（1900 / 700 / 1200 / 600），用 1800s 量它等于**用错尺子** ⇒ 恒红
#    （2026-12-05T11:15 实测 2618.4s = b5 1211.3 + b5b 208.5 + b6 770.9 + b8 427.6）。
#    这与 `DEF-20261203-01`（批处理轮被按 1800s 量）是同一个病，那次只修了全批处理集，漏了这一档。
#    ⚠️ **不是放宽**：小时链仍 1800s、批处理仍 9000s（两个原值一字未动）；多步轮的上限**按结构算**
#      （步集里真有几步就加几步的钱）⇒ 步数变多上限才变多，且**超过步集预算和仍判红**
#      （自检 ㉞e 5 步 9100s、㉞f 4 步 9100s）。
C13_B5_STEP_BUDGETS_FALLBACK = {"b5": 1900.0, "b5b": 700.0, "b6": 1200.0, "b8": 600.0}


def _ast_crypto_step_timeouts(text: str) -> dict:
    """从 `日更机械.py` 源码 AST 取 `_crypto_steps_all` 步表的 `id -> timeout_s`。

    **不 import**：import `日更机械.py` 会触发模块级 `_日志setup().tee()`（撞日志域 L7）——
    与 `crypto_b5_channel`（`:4909`）同一个理由。
    🔴 只扫 `_crypto_steps_all` 的**函数体**：全局扫会撞上 A 股/其它相位的同名 id，
    实测 `b1`/`b2`/`b3` 各有两个取值（3600/1800、1200/900、300/600），混进来就把预算算错。
    """
    import ast                                                     # noqa: PLC0415
    tree = ast.parse(text)
    fn = next((n for n in ast.walk(tree)
               if isinstance(n, ast.FunctionDef) and n.name == "_crypto_steps_all"), None)
    if fn is None:
        return {}
    out: dict = {}
    for node in ast.walk(fn):
        if not isinstance(node, ast.List):
            continue
        for el in node.elts:
            if not isinstance(el, ast.Tuple) or len(el.elts) < 6:
                continue
            first, last = el.elts[0], el.elts[-1]
            if (isinstance(first, ast.Constant) and isinstance(first.value, str)
                    and isinstance(last, ast.Constant)
                    and isinstance(last.value, (int, float))
                    and not isinstance(last.value, bool)):
                out[first.value] = float(last.value)
    return out


def c13_step_budgets(root=None) -> tuple:
    """`({步 id: 步超时秒}, 来源说明)` —— 解析失败回落兜底常量，**来源写进 detail**（漂移可见）。

    `root` 只给测试指向另一份 `scripts\\v2`（缺省 = 本文件同级 `../日更机械.py`）。
    """
    mech = ((Path(root) / "日更机械.py") if root
            else Path(__file__).resolve().parents[1] / "日更机械.py")
    try:
        got = _ast_crypto_step_timeouts(mech.read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError, ValueError):
        got = {}
    if got:
        return got, "日更机械.py::_crypto_steps_all 步表（AST）"
    return dict(C13_B5_STEP_BUDGETS_FALLBACK), "兜底常量（未解析到 日更机械.py 步表）"


def c13_is_b5_channel_class(round_: dict, *, channel=None, budgets=None) -> bool:
    """这一轮是不是 **b5 补跑通道轮**：步集非空、⊆ `日更机械.CRYPTO_B5_CHANNEL`、且每步都有预算真值。

    · **空步集不算**（0 步轮 = 批处理闸关/让路，不是"跑了很久的通道轮"）；
    · 步集里只要有一步取不到 timeout 就**不归这类**（宁可回落到 1800s 那档，
      也不许"少算一步的钱"把上限压小 —— 压小是变严但会造假红）；
    `channel` / `budgets` 仅供自检注入，缺省 = 真读源码（唯一真相在 `日更机械.py`）。
    """
    sids = set(round_.get("step_ids") or [])
    if not sids:
        return False
    ch = set(channel) if channel is not None else crypto_b5_channel()[0]
    bud = dict(budgets) if budgets is not None else c13_step_budgets()[0]
    return bool(sids <= ch) and all(s in bud for s in sids)


def c13_b5_round_max_s(round_: dict, *, budgets=None):
    """b5 通道轮的墙钟上限 = 该轮**实际步集**内各步 `timeout` 之和（取不到 ⇒ None = 判不了）。"""
    sids = set(round_.get("step_ids") or [])
    bud = dict(budgets) if budgets is not None else c13_step_budgets()[0]
    if not sids or not all(s in bud for s in sids):
        return None
    return float(sum(bud[s] for s in sids))


def c13_wall_over(rounds: list, *, max_hourly: float = C13_ROUND_MAX_S,
                  max_batch: float = C13_BATCH_ROUND_MAX_S,
                  channel=None, budgets=None) -> tuple:
    """按类分派上限，返回 `(小时链超线轮, 批处理类超线轮, b5 通道类超线轮)`（纯函数，自检直接调）。

    三类上限各归各的（见上面两段口径注释）：
      · **批处理类**（步集 ⊇ b0..b9，或 phase=cryptobatch）⇒ `max_batch`(9000)；
      · **b5 通道类**（步集 ⊆ `CRYPTO_B5_CHANNEL`）⇒ `c13_b5_round_max_s` = 步集内各步 timeout 之和；
      · **其余**（小时链单步轮）⇒ `max_hourly`(1800)。
    """
    over_h: list = []
    over_b: list = []
    over_c: list = []
    for r in rounds:
        el = r.get("elapsed_s")
        if el is None:
            continue
        if c13_is_batch_class(r):
            if el > max_batch:
                over_b.append(r)
        elif c13_is_b5_channel_class(r, channel=channel, budgets=budgets):
            lim = c13_b5_round_max_s(r, budgets=budgets)
            if lim is not None and el > lim:
                over_c.append(r)
        elif el > max_hourly:
            over_h.append(r)
    return over_h, over_b, over_c

# 🔴 2026-11-22（**C13 假绿**修复，判据变严）：形态判定的**深扫窗口**（份台账）。
#   假绿现场：11-21T15:15 的 11 步全量批处理轮 `verdict=FAIL`（b1 事实层失败、b2/b3/b4/b7 全 skipped），
#   随后 11-21T15:37 / 11-22T11:29 / 11:40 三个 0 步轮把它挤出 `allr[-stall:]` ⇒ 前置分支
#   「最近 3 轮都没有 c1 步」成立 ⇒ 改判「库内该日齐不齐」（那天 11-22 早上已被补跑补齐）⇒ **PASS**。
#   ⇒ 铁律：**0 步轮 / 让路轮 / b5 通道轮都不构成推进证据**，不许占形态窗口的位置；
#     形态看的是「**最近一次真正的推进轮**」的成败。浅窗（`C13_ROUNDS`=6 份）里经常一个批处理轮
#     都没有 ⇒ 必须往前深扫，否则"最近一次推进轮"读不到 ⇒ 假绿复发。
#   成本：台账每份 ~1.6KB，240 份解析实测 **0.045s**（远小于本判据其它开销，不是性能问题）。
C13_SCAN = 240

# 判「批处理轮推进没推进」时**不看**的步 —— 都不是数据步，且它们的红/黄与推进无关：
#   · `b8` = 离线质检（就是 `加密质检.py` 自己）—— **拿它当推进证据 = 自指**：
#     C13 红 ⇒ b8 rc=1 ⇒ 整轮 verdict=FAIL ⇒ C13 更红（2026-11-22 实测：11-22T11:18 那轮
#     数据步全 ok、只有 b8 红，`verdict=FAIL` —— 用 verdict 判成败就会永久红）；
#   · `b9` = lake 维护（expire/cleanup）—— 受锁优先级影响，常见 rc=3 让路，不搬数据。
C13_NON_DATA_STEPS = frozenset({"b8", "b9"})


def c1_progress(rounds: int = C13_ROUNDS, root=None) -> dict:
    """从日更台账取最近 `rounds` 轮 ⇒ `{"rounds":[{…}], "dir":str}`（另留旧键 `rows`）。

    🔴 **必须读两类台账**（2026-11-24 修 C13 假红，本单）：台账文件名前缀 = `日更机械.py`
    写盘时的 **phase 名**（`机械_{a.phase}_{stamp}.json`，见 `日更机械.py` 里那行
    `(STATE / f"机械_{a.phase}_{stamp}.json").write_text(…)`）⇒ 同一套 step 结构散在：
      · `机械_crypto_*.json`      —— `--phase crypto`：**带闸小时轮**（闸开才会跑整步集）；
      · `机械_cryptobatch_*.json` —— `--phase cryptobatch`：**每日集中批处理**（步集的正常载体；
        08:30 主跑 + 中断后的 catchup 都落这一类）。
    漏读第二类 ⇒ 最近一次**真推进轮**根本不在窗口里 ⇒ C13 只能锚在上一个 `--phase crypto`
    的全量轮上 ⇒ 判「链没在推进」（2026-11-24 现场：11-23T09:21 的 cryptobatch 轮 b0~b7/b9
    全 rc=0、库内 11-22 已齐 522 只，但 C13 仍报 11-21T15:15 没推进）。
    ⚠️ 两类**按台账时间戳混排**，不许按文件名排序：`机械_crypto_` 的 `_`(0x5F) <
    `机械_cryptobatch_` 的 `b`(0x62) ⇒ 直接 `sorted()` 会把整类 cryptobatch 排到另一侧，
    `files[-rounds:]` 取错窗口（窗口一错，形态判定就跟着错）。

    每轮的字段（**取不到就给 None，不编数**）：
      `ts`（started）· `rows`（`rows=`）· `files`（`原始层 N 份文件`）·
      `deferred`（`未跑(预算) N`）· `failed`（`失败 N`）· `elapsed_s`（**整轮**墙钟）·
      `has_c1`（这一轮到底跑没跑 c1 —— `SKIP(busy)`/让路失败的台账没有 c1 步）·
      `verdict`（台账结论）· `phase`（台账 phase 名）·
      `manual`（这轮是**人工只跑部分步**：任一 step `state == "skipped(人工)"` ——
        `--only`/`--skip` 的产物；它的"没 ok 的步"是**人没让跑**，不是失败，见 `c13_shape`）。
    读不到台账目录（路径变了）⇒ 空表，调用侧记 SKIP 并说明 —— **不当通过**。
    """
    import glob                                                    # noqa: PLC0415
    import re                                                      # noqa: PLC0415
    from pathlib import Path as _P                                 # noqa: PLC0415
    base = root or (_P(__file__).resolve().parents[3] / "_state" / "日更")
    # 台账类 = phase 名；新增 phase 若也承载批处理步集，必须加进这里（否则又是一类看不见的轮）
    _pats = ("机械_crypto_*.json", "机械_cryptobatch_*.json")
    # 时间戳 = 台账文件名里的 `YYYYMMDD-HHMMSS`（真台账用 `-`；自检写盘沿用 `T` 分隔，两种都认）
    pat_stamp = re.compile(r"机械_crypto(?:batch)?_(\d{8})[T-](\d{6})")

    def _sort_key(pth: str):
        m = pat_stamp.search(_P(pth).name)
        # 时间戳优先；认不出时间戳的文件（理论上没有）退回文件名，且排在同类最前
        return ((f"{m.group(1)}{m.group(2)}" if m else ""), _P(pth).name)

    files = sorted({p for pat in _pats for p in glob.glob(str(_P(base) / pat))},
                   key=_sort_key)
    pat_rows = re.compile(r"rows=(\d+)")
    pat_files = re.compile(r"原始层\s*(\d+)\s*份文件")
    pat_defer = re.compile(r"未跑\(预算\)\s*(\d+)")
    pat_fail = re.compile(r"失败\s*(\d+)")
    got: list = []
    for f in files[-rounds:]:
        try:
            import json                                            # noqa: PLC0415
            d = json.loads(_P(f).read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            continue
        steps_all = d.get("steps") or []
        step = next((s for s in steps_all if s.get("id") == "c1"), None)
        tail = " ".join((step or {}).get("tail") or [])
        m_rows, m_files = pat_rows.search(tail), pat_files.search(tail)
        m_def, m_fail = pat_defer.search(tail), pat_fail.search(tail)
        try:
            el = float(d.get("elapsed_s"))
        except (TypeError, ValueError):
            el = None
        got.append({"ts": str(d.get("started") or "")[:19],
                    "verdict": str(d.get("verdict") or ""),
                    # 🆕 2026-11-24：台账 phase 名（crypto / cryptobatch）—— 墙钟判据按类作用域
                    #    （批处理轮的正常墙钟 1396~9130s，见 `c13_c1_progress` ②）
                    "phase": str(d.get("phase") or ""),
                    # 🆕 2026-11-24：**人工只跑部分步**（`--only`/`--skip` ⇒ `skipped(人工)`）——
                    #    这类轮既不是推进证据（步没让跑完）、也不是停滞证据（不是失败）
                    "manual": any(str(x.get("state") or "") == "skipped(人工)"
                                  for x in steps_all),
                    "has_c1": step is not None,
                    # 🆕 2026-11-01：这一轮**一共跑了几步** —— 0 步 = 批处理闸关（新架构的正常形态）
                    "steps_n": len(d.get("steps") or []),
                    # 🆕 2026-11-11（Lead 批）：**步 id 列表** —— 判"是不是 b5 独立补跑"要用。
                    #    `_mode=="b5"` 时只跑 b5+b8 是设计（DEF-20261105-01），c1 只在 cryptobatch 的 b0。
                    "step_ids": sorted(str(x.get("id")) for x in (d.get("steps") or [])
                                       if x.get("id")),
                    # 🆕 2026-11-22：**这一轮里哪些步没 ok**（含 `skipped(...)`；`critical=False`
                    #   的步不算 —— 它们是非数据步）。批处理轮的成败用它判，**不用整轮 verdict**：
                    #   verdict 会被 b8（离线质检 = 本文件）的结论带红 ⇒ 自指永久红。
                    "bad_steps": sorted(str(x.get("id")) for x in (d.get("steps") or [])
                                        if x.get("id")
                                        and str(x.get("state") or "") != "ok"
                                        and x.get("critical") is not False),
                    "rows": int(m_rows.group(1)) if m_rows else None,
                    "files": int(m_files.group(1)) if m_files else None,
                    "deferred": int(m_def.group(1)) if m_def else None,
                    "failed": int(m_fail.group(1)) if m_fail else None,
                    "elapsed_s": el})
    return {"rounds": got, "dir": str(base),
            # 旧接口（0.1 版 C13 用元组表；留一路兼容，别让外部读的人突然炸）
            "rows": [(r["ts"], r["rows"], r["files"]) for r in got]}


def round_progress(r: dict):
    """单轮**完成量**：原始层新增文件数优先，没有就退回 rows；两者都取不到 ⇒ None。"""
    if r.get("files") is not None:
        return int(r["files"])
    if r.get("rows") is not None:
        return int(r["rows"])
    return None


def c1_stall(rounds_in: list, *, stall: int = C13_STALL) -> dict:
    """**纯函数**：判"续跑有没有真的前进" ⇒ `{"kind": "none"|"stall"|"same"|"ok", "detail":str}`。

    三条口径（都不许放宽）：
      ① **stall（空转）**：最近 `stall` 轮的完成量**全为 0**，且这些轮里至少有一轮
         `deferred>0`（还有待办）或**根本没跑 c1**（撞锁 busy / 让路失败 —— 也是"没前进"）。
         ⇒ 这正是缺陷现场的形态："每轮都说下轮续，但原始层/库里都不动"。
         ⚠️ 若全为 0 **且** `deferred=0`、`failed=0`，那是"已经追平、无事可做"的正常稳态 ⇒ 不判红
         （判它红就是给一个会永久红的假判据）。
      ② **same（同一批反复做）**：最近 `stall` 轮 rows **完全相同且 > 0** —— 2026-10-27 首版口径，
         原样保留（不许放宽）。
      ③ 其余 ⇒ ok。
    """
    rs = list(rounds_in or [])[-stall:]
    if len(rs) < 2:
        return {"kind": "none", "detail": f"只有 {len(rs)} 轮可用（<2）⇒ 判不了"}
    prog = [round_progress(r) for r in rs]
    known = [p for p in prog if p is not None]
    if not known:
        # 三轮都取不到完成量 ⇒ 要么台账格式变了，要么**根本没跑 c1**（撞锁 busy / 让路失败）。
        # 后者是"链没在推进"的硬事实 ⇒ 必须判红（缺陷现场就是"每轮都在等锁、什么都没做"）。
        if all(not r.get("has_c1") for r in rs):
            return {"kind": "stall",
                    "detail": f"连续 {len(rs)} 轮**根本没跑 c1**（撞锁/让路失败，台账里没有 c1 步）"
                              f" ⇒ 小时链没在推进"}
        return {"kind": "none", "detail": f"{len(rs)} 轮都取不到完成量 ⇒ 判不了"}
    # ① 空转
    if len(known) == len(rs) and all(p == 0 for p in prog):
        still = any((r.get("deferred") or 0) > 0 or not r.get("has_c1") for r in rs)
        if still:
            return {"kind": "stall",
                    "detail": f"连续 {len(rs)} 轮完成量**全为 0**，而仍有"
                              f"{'待办(defer)' if any((r.get('deferred') or 0) > 0 for r in rs) else ''}"
                              f"{'/没跑 c1' if any(not r.get('has_c1') for r in rs) else ''}"
                              f" ⇒ 「下轮续」没有前进"}
        return {"kind": "ok", "detail": f"连续 {len(rs)} 轮完成量 0 且无待办（已追平的稳态）"}
    # ② 同一批反复做（首版口径，保留）
    rows = [r.get("rows") for r in rs]
    if len(rows) >= 2 and None not in rows and len(set(rows)) == 1 and rows[0] > 0:
        return {"kind": "same",
                "detail": f"连续 {len(rows)} 轮 rows **完全相同**（rows={rows[0]}）⇒ 同一批被反复重做"}
    return {"kind": "ok", "detail": "完成量在变"}


def _round_benign_b5(r: dict, b5_channel) -> bool:
    """这一轮是不是「设计内无 c1」：**b5 补跑通道轮**（步集 ⊆ 通道、且没有 c1 步）。

    这种轮**不算推进证据，也不算停滞证据**（`_mode=b5` 只跑通道内的步，见 DEF-20261105-01；
    通道真相 = `日更机械.CRYPTO_B5_CHANNEL`，由 :func:`crypto_b5_channel` 读源码）。
    """
    return (not r.get("has_c1")) and set(r.get("step_ids") or []) <= set(b5_channel or ())


def _round_advanced(r: dict, non_data: frozenset = C13_NON_DATA_STEPS) -> bool:
    """这一轮**推进了**没有 —— 判据 = 该轮「数据步」一个都没失败/跳过。

    🔴 **不许用整轮 `verdict`**：`verdict` 里含 b8（离线质检 = 本文件）的结论 ⇒ 自指
    （C13 红 ⇒ b8 rc=1 ⇒ verdict=FAIL ⇒ C13 更红 ⇒ 永久红）。非数据步 = `C13_NON_DATA_STEPS`。
    """
    return not [s for s in (r.get("bad_steps") or []) if s not in non_data]


def crypto_known_step_ids(root=None) -> tuple[set, str]:
    """`日更机械.py` 里出现过的**步 id 全集** —— 判"台账里的步 id 有没有漂移"（fail-closed）。

    为什么需要：C13 现在按「数据步」判批处理轮成败（`bad_steps` + `C13_NON_DATA_STEPS`）。
    一旦 `日更机械.py` 改/加步 id（例如把 b8 改名、新增一个质检类步），这个排除集就失效 ⇒
    用**源码里出现过的步 id 字面量**做一次粗校验：台账里出现源码里没有的 id ⇒ 两边口径已经
    不同步 ⇒ 判红让人看（不许静默当成"普通数据步"或"设计内无 c1"）。

    口径 = 正则取 `"字母+数字(+可选字母)"` 形态的字面量（步 id 都是这种；实测 36 个，
    含 b0~b9/b0b/b5b/c1/n0~n4…，**只做超集校验、不做语义推断**）。
    `root` 只用于**注入测试**（临时目录里放一份假 `日更机械.py`）；指定目录里没有该文件时
    **回落到本仓真源码** —— 步 id 全集是「在役编排器」的属性，不是台账目录的属性
    （自检就是在临时台账目录里跑真判据，不许因此把漂移判据关掉）。
    两处都读不到 ⇒ 空集 + 说明，调用侧**跳过**漂移判据（不因此判红）。
    """
    import re as _re                                                # noqa: PLC0415
    cands = ([Path(root) / "日更机械.py"] if root else []) + [
        Path(__file__).resolve().parents[1] / "日更机械.py"]
    src = None
    for mech in cands:
        try:
            src = mech.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        break
    if src is None:
        return set(), "兜底：读不到 日更机械.py ⇒ 本次跳过步 id 漂移判据"
    ids = set(_re.findall(r'"([a-z][0-9][0-9a-z]?)"', src))
    return ids, f"日更机械.py 内步 id 字面量 {len(ids)} 个"


def c13_shape(rounds_in: list, *, stall: int = C13_STALL,
              b5_channel=None, known_ids=None) -> dict:
    """**纯函数**：C13 的**形态判定** —— 0 步轮/让路轮不占位，只看"最近一次真正的推进轮"。

    ⇒ `{"kind", "detail", "anchor", "win", "bad"}`；`kind`：
      · `idle`       —— 深扫窗口里**一个实质轮都没有**（全是 0 步：闸关/让路）⇒ 调用侧判库侧「该日齐不齐」；
      · `benign_b5`  —— 有实质轮，但**全是 b5 补跑通道轮**（设计内无 c1）⇒ 同样判库侧；
      · `drift`      —— 锚点轮的步 id 里有 **`日更机械.py` 根本没出现过**的步 ⇒ 口径漂移 ⇒ FAIL（fail-closed）；
      · `stalled`    —— 最近一次**批处理形态轮**没推进（数据步失败/跳过）⇒ FAIL；
      · `c1_stalled` —— 老架构（有 c1 步）且 `c1_stall` 判 stall/same ⇒ FAIL；
      · `ok`         —— 最近一次推进轮推进了（或老架构完成量在变）⇒ 调用侧继续判墙钟。

    🔴 为什么**不能**拿"最近 N 份台账"当形态窗口（2026-11-22 假绿，本单）：0 步轮（闸关/让路）
    与 b5 通道轮都会**占位**，几个空转轮就把前面那轮 FAIL 挤出窗口 ⇒ 分支改问"库内齐不齐" ⇒
    库那天早上刚补齐 ⇒ **PASS（假绿）**。⇒ 这里先挑出**实质轮**（`steps_n>0`），再在**整个
    深扫窗口**（`C13_SCAN` 份）里找最近的批处理形态轮 —— 它之后的 0 步轮 / 让路轮 / b5 通道轮
    **一律不能洗白**它。

    🔴 2026-11-24（本单，**C13 假红**）：台账有**两类**（phase 名进文件名，见 `c1_progress`）——
    批处理步集的正常载体是 `机械_cryptobatch_*.json`。只读 `机械_crypto_*` ⇒ 最近的真推进轮
    不进窗口 ⇒ 冤枉判红。同时新出现的第三类"无证据轮"：**人工只跑部分步**
    （`--only`/`--skip` ⇒ `skipped(人工)`，2026-11-13/11-17/11-18/11-19 各有实测）——
    它**不占位**（否则锚点落在它身上 ⇒ 假红），也**不洗白**（整轮排除 ⇒ 更早的真 FAIL 仍是锚点）。
    """
    ch = set(b5_channel or ())
    allr = list(rounds_in or [])
    # 🆕 2026-11-24：**人工只跑部分步**的轮（`--only`/`--skip` ⇒ `skipped(人工)`）**不占位** ——
    #   它的"没 ok 的步"是**人没让跑**（`skipped(人工)` 的步连 `critical` 键都没有），
    #   既不是推进证据、也不是停滞证据。若让它占位：锚点会落在它身上 ⇒ 冤枉判红"链没在推进"；
    #   若把它当 0 步轮：又会让更早的真 FAIL 被挤掉 ⇒ 也不行 ⇒ 只能**整轮排除**（不占位、不洗白）。
    mann = [r for r in allr if r.get("manual")]
    subs = [r for r in allr
            if (r.get("steps_n") or 0) > 0 and not r.get("manual")]  # 实质轮：0 步/人工轮不占位
    if not subs:
        _why = ("全是 0 步：闸关/让路" if not mann else
                f"全是 0 步或人工只跑部分步的轮（后者 {len(mann)} 份，`skipped(人工)` 不计证据）")
        _win = ([r for r in allr if not r.get("manual")] or allr)[-stall:]
        return {"kind": "idle",
                "detail": f"深扫 {len(allr)} 份台账里**一个实质轮都没有**（{_why}）",
                # win 仍给尾 `stall` 份（都是 0 步轮）—— 调用侧要用它数"让路 N 轮"进 detail
                "anchor": None, "win": _win, "bad": []}
    batch = [r for r in subs if not r.get("has_c1") and not _round_benign_b5(r, ch)]
    c1s = [r for r in subs if r.get("has_c1")]
    # 老架构（c1）与批处理架构取**较近**的那一类：c1 已于 2026-10-31 停用，两代不同窗；
    # 台账跨两代时不许"老形态压新形态"。
    anchor, family = None, ""
    for fam, pool in (("batch", batch), ("c1", c1s)):
        if pool and (anchor is None
                     or str(pool[-1].get("ts") or "") >= str(anchor.get("ts") or "")):
            anchor, family = pool[-1], fam
    win = subs[-stall:]
    if anchor is None:                                   # 实质轮里只有 b5 通道轮
        return {"kind": "benign_b5",
                "detail": (f"深扫 {len(allr)} 份台账里最近的 {len(win)} 个实质轮**全是 b5 补跑通道轮**"
                           f"（步集 ⊆ 通道 = 设计内无 c1）"),
                "anchor": win[-1] if win else None, "win": win, "bad": []}
    if family == "c1":
        st = c1_stall(subs, stall=stall)
        return {"kind": ("c1_stalled" if st["kind"] in ("stall", "same") else "ok"),
                "detail": st["detail"], "anchor": anchor, "win": win, "bad": []}
    # ── 批处理形态 ───────────────────────────────────────────────────────────────
    # ① 口径漂移：锚点步集里有 日更机械.py 根本没出现过的步 id ⇒ 无法确认推进 ⇒ fail-closed
    if known_ids:
        unknown = sorted(set(anchor.get("step_ids") or []) - set(known_ids))
        if unknown:
            return {"kind": "drift",
                    "detail": (f"最近一次推进轮 {str(anchor.get('ts'))[5:16]} 的步 id 里有"
                               f"`日更机械.py` 里**不存在的步**：{','.join(unknown)}"
                               f"（该轮步集 {'/'.join(anchor.get('step_ids') or [])}）"
                               f"⇒ 步表口径漂移，既不能当推进证据、也不能当「设计内无 c1」"),
                    "anchor": anchor, "win": win, "bad": []}
    # ② 最近的批处理形态轮推进没有（**它的成败就是链的成败**；后面再有 b5/空转轮也不算洗白）
    bad = [s for s in (anchor.get("bad_steps") or []) if s not in C13_NON_DATA_STEPS]
    _ats = str(anchor.get("ts") or "")
    after = [r for r in subs if str(r.get("ts") or "") > _ats]
    idle_after = [r for r in allr
                  if (r.get("steps_n") or 0) == 0 and str(r.get("ts") or "") > _ats]
    _bits = []
    if idle_after:
        _bits.append(f"{len(idle_after)} 个 0 步轮（闸关/让路）")
    if mann:
        _man_after = [r for r in mann if str(r.get("ts") or "") > _ats]
        if _man_after:
            _bits.append(f"{len(_man_after)} 个人工只跑部分步的轮（`--only`/`--skip`）")
    if after:
        _bits.append(f"{len(after)} 个实质轮（"
                     + "、".join(f"{str(r.get('ts'))[5:16]}"
                                 f"{'/'.join(r.get('step_ids') or []) or '实测0步'}"
                                 f"｛{r.get('verdict')}｝" for r in after[-3:])
                     + "）")
    _after_txt = (("；其后另有 " + "、".join(_bits) + "**都不构成批处理推进证据**")
                  if _bits else "")
    if bad:
        return {"kind": "stalled",
                "detail": (f"最近一次**批处理形态轮** {str(anchor.get('ts'))[5:16]} **没有推进**："
                           f"步集 {'/'.join(anchor.get('step_ids') or [])}，其中 "
                           f"**{','.join(bad)} 没 ok**（非数据步 "
                           f"{'/'.join(sorted(C13_NON_DATA_STEPS))} 不计）"
                           f" ⇒ 链没在推进；0 步轮（闸关/让路）/b5 通道轮**不能洗白**它"
                           f"{_after_txt}"),
                "anchor": anchor, "win": win, "bad": bad}
    return {"kind": "ok",
            "detail": (f"最近一次批处理轮 {str(anchor.get('ts'))[5:16]} 推进了"
                       f"（步集 {'/'.join(anchor.get('step_ids') or [])}，数据步全 ok）"
                       f"{_after_txt}"),
            "anchor": anchor, "win": win, "bad": []}


def crypto_batch_state(now_utc=None, root=None) -> dict:
    """**批处理闸的库侧读数**：`(day, n, min, ok)` —— 库内「批处理日（UTC 昨天）」的 1h 标的数。

    为什么放在质检里（2026-11-01 加）：老板 2026-10-31 令之后，`--phase crypto` 是**带闸入口**，
    闸关时台账就是 0 步 —— C13 不能再拿"有没有 c1 步"当推进证据（那会每晚恒红），
    必须换成"**库内该日齐不齐**"这个库侧硬事实。

    ⚠️ **阈值与日期口径只从 `日更机械.py` 取/对齐，不另写一套**（防两处漂移）：
      · `day` 公式 = `日更机械.crypto_batch_day(lag_days=1)`（UTC 昨天，刚收线那天）；
      · `min` = `日更机械.CRYPTO_BATCH_MIN_SYMBOLS`（源码正则读取；读不到回落 500 并在 why 注明）。
    读不到库 ⇒ `ok=None`（**判不了**，调用侧不许当通过）。
    """
    import datetime as _dt                                         # noqa: PLC0415
    import re as _re                                               # noqa: PLC0415
    day = ((now_utc or _dt.datetime.now(_dt.timezone.utc)).date()
           - _dt.timedelta(days=1)).isoformat()
    thr, thr_src = 500, "回落 500（没读到日更机械.py）"
    try:
        src = (Path(root) if root else Path(__file__)).resolve()
        mech = src.parents[1] / "日更机械.py"        # 质检/ → v2/日更机械.py
        m = _re.search(r"^CRYPTO_BATCH_MIN_SYMBOLS\s*=\s*(\d+)",
                       mech.read_text(encoding="utf-8", errors="replace"), _re.M)
        if m:
            thr, thr_src = int(m.group(1)), "日更机械.CRYPTO_BATCH_MIN_SYMBOLS"
    except OSError:
        pass
    try:
        con = connect()
        try:
            n = int(con.execute(
                "select count(distinct symbol) from kline "
                "where freq='1h' and cast(ts as date) = cast(? as date)", [day]).fetchone()[0])
        finally:
            con.close()
    except Exception as e:                                         # noqa: BLE001
        return {"day": day, "n": None, "min": thr, "ok": None, "thr_src": thr_src,
                "why": f"读库失败（{type(e).__name__}: {str(e)[:80]}）⇒ 判不了"}
    return {"day": day, "n": n, "min": thr, "ok": n >= thr, "thr_src": thr_src,
            "why": f"{day} 1h {n} 只（阈值 {thr}，来源 {thr_src}）"}


def crypto_b5_channel(root=None) -> tuple[set[str], str]:
    """b5 补跑通道的步集 —— 「设计内无 c1」的**唯一真相 = `日更机械.CRYPTO_B5_CHANNEL`**。

    🔴 2026-11-17（C13 假红，连续 3 轮 FAIL）：本判据曾把步集写死成 `{"b5","b8"}`。
    11-16 `日更机械.py` 把通道扩到 `("b5","b5b","b6","b8")`（b6 进通道：08:30 轮被 deadline
    饿到 142s）⇒ 11-16T11:15 / 15:15 两轮（墙钟 1472s/1534s、步集 = 新通道）**不再满足子集**
    ⇒ 掉进 `c1_stall`，和"小时链没推进"混为一谈（两轮 verdict 本来就是 FAIL，被当成形态证据）。
    口径不该两处各写一份：这里**AST 解析源码常量**（`parse_module_literal`，不 import ——
    import `日更机械.py` 会触发模块级 `_日志setup().tee()`，撞日志域 L7）；解析失败才回落到
    与源码同步的兜底值，并把来源写进 detail —— 漂移可见（自检 ⑭ 就是这条回归）。

    `root` 仅供测试指向**另一份 `scripts\v2` 目录**（缺省 = 本文件同级 `../日更机械.py`）；
    **不要传台账目录**。
    """
    mech = ((Path(root) / "日更机械.py") if root
            else Path(__file__).resolve().parents[1] / "日更机械.py")
    try:
        val = parse_module_literal(mech.read_text(encoding="utf-8", errors="replace"),
                                   "CRYPTO_B5_CHANNEL")
    except OSError:
        val = None
    if val:
        return set(val), f"日更机械.CRYPTO_B5_CHANNEL={'/'.join(val)}"
    return {"b5", "b5b", "b6", "b8"}, "兜底常量（未解析到 日更机械.CRYPTO_B5_CHANNEL）"


def c13_c1_progress(rep: Report, *, rounds: int = C13_ROUNDS, stall: int = C13_STALL,
                    max_round_s: float = C13_ROUND_MAX_S, since: str = C13_ROUND_MAX_SINCE,
                    root=None, gate_state: dict | None = None) -> None:
    """C13：①新架构下判「批处理闸关时库内该日齐不齐」/ 老架构下判「下轮续必须真前进」；
    ②单轮墙钟 ≤ `max_round_s`（**作用域 = 小时链轮** `机械_crypto_*`；批处理轮另有步预算，
    见 ② 那段注释 —— 2026-11-24）。

    🔴 **2026-11-01 口径对齐（口径不符 ⇒ 改判据，不是放宽）**：老板 2026-10-31 令把加密日更
    从"每小时只落原始层（c1 滚动取数）"改成"**每天一次集中批处理**"，`--phase crypto` 退化为
    **带闸入口** —— 闸关时台账就是 **0 步、rc=0、没有 c1 步**。旧 C13 把这读成"连续 3 轮没跑 c1
    ⇒ 小时链没在推进"⇒ **每晚恒红**（2026-11-01 02:20 实测：11-01 的 00/01/02 三轮全是 0 步 PASS，
    C13 判 FAIL）。恒红的判据＝会被无视的判据。
    ⇒ 补一条前置分支：最近 `stall` 轮**全是 0 步**（= 闸关）时，改判**库内批处理日（UTC 昨天）齐不齐**
      （阈值与 `日更机械.py` 的 `CRYPTO_BATCH_MIN_SYMBOLS` 同源，不另写一套）：
      · 齐 ⇒ PASS（架构内的正常跳过，附读数）；
      · 不齐 ⇒ **FAIL**（闸关着却没数据 = 闸的判据坏了）—— 比旧口径更准，不是更松。

    🔴 **2026-11-22（C13 假绿，判据变严）**：上面那条前置分支的**形态窗口只有"最近 `stall` 轮"**，
    而 0 步轮（闸关/让路）与 b5 补跑轮都**占位** ⇒ 现场（11-21T15:15 的 11 步批处理轮
    `verdict=FAIL`：b1 事实层失败、b2/b3/b4/b7 all skipped）被其后三个 0 步轮挤出窗口 ⇒
    分支成立 ⇒ 改问"库内该日齐不齐"（那天早上刚补跑补齐）⇒ **PASS，假绿**。
    ⇒ 形态判定改由 :func:`c13_shape` 在**深扫窗口**（`C13_SCAN`=240 份）里做：
      · `idle` / `benign_b5`（深扫里根本没有批处理形态轮）⇒ 才走库侧分支（保留合理内核）；
      · `drift` / `stalled` / `c1_stalled` ⇒ **FAIL**（后面再有 0 步/b5 轮都不能洗白它）；
      · `ok` ⇒ 继续判墙钟。
    另：批处理轮"推进没推进"按**数据步**判（`bad_steps` 减 `C13_NON_DATA_STEPS`），
    **不用整轮 `verdict`** —— verdict 含 b8（离线质检 = 本文件）⇒ 自指永久红。

    🔴 **2026-11-24（本单，C13 假红）**：台账按 **phase 名**分文件（`机械_crypto_*` /
    `机械_cryptobatch_*`），而每日集中批处理落的是**后者**。只读前者 ⇒ 08:30 主跑与 catchup
    的批处理轮**整类不可见** ⇒ "最近一次推进轮"只能是上一个 `--phase crypto` 全量轮 ⇒
    误报「链没在推进」。⇒ `c1_progress` 现在按**台账时间戳混排**读两类（不用文件名排序，
    因为 `机械_crypto_` 的 `_` < `机械_cryptobatch_` 的 `b`）；人工 `--only`/`--skip` 的轮
    （`skipped(人工)`）不占位、也不洗白（见 `c13_shape`）。
    """
    prog = c1_progress(rounds=rounds, root=root)
    allr = prog["rounds"]
    if len(allr) < 2:
        rep.add("C13", "日更 c1 推进量", "SKIP",
                f"读不到足够的日更台账（{prog['dir']}，取到 {len(allr)} 份）—— 不当通过")
        return
    det = "最近 " + " / ".join(
        f"{r['ts'][5:16]}"
        f"{'' if r['has_c1'] else '(无c1:' + (r['verdict'] or '?') + ')'}"
        f" files={r['files']} rows={r['rows']} defer={r['deferred']} "
        f"{(r['elapsed_s'] if r['elapsed_s'] is not None else -1.0):.0f}s"
        for r in allr[-4:])
    # ── 🆕 新架构前置分支：**最近 N 轮一个 c1 步都没有** ⇒ 判「库内该日齐不齐」──────────
    #    ⚠️ 0 步有**两种**来源，新架构下**都**不能当"没推进"的证据：
    #      · **闸关** = `verdict=PASS` + `steps=[]`（`--phase crypto` 三道闸不过 ⇒ 0 步 rc=0）；
    #      · **让路** = `verdict=SKIP(busy)` —— 批处理正持 crypto 锁时，小时任务**必然**让路。
    #        🔴 2026-11-02 实测（DEF-20261102-06）：11:19–13:08 的 `--phase cryptobatch` 让 12:04 那轮
    #        记成 `SKIP(busy)`，旧前置分支要求"全是 0 步 PASS" ⇒ 条件不成立 ⇒ 掉进旧分支判
    #        「连续 3 轮根本没跑 c1 ⇒ 小时链没在推进」——而那一刻 11-01 的 K 线 522 只**已经齐了**。
    #        ⇒ 判据改成问**真问题**（库内该日齐不齐），而不是"c1 跑没跑"这种形态代理。
    #    ⚠️ 这不放宽：只要该日不齐，照样 FAIL（下一支）；只有"真的跑过 c1"的轮次才回到推进量判据。
    # 🔴 2026-11-11（Lead 批 · **修正"什么算没跑 c1"的定义**，不是放宽判据）：
    #    原口径只认 `steps_n == 0`（闸关）⇒ `_mode=="b5"` 的轮次（`steps=['b5','b8']`）
    #    **绕过了本分支**、掉进 `c1_stall` 被判「连续 3 轮根本没跑 c1」。
    #    但 **`_mode=="b5"` 只跑 b5+b8 是设计**（DEF-20261105-01）—— `c1` 只在 `cryptobatch`
    #    的 b0 步里跑，b5 独立补跑**本来就不该有 c1**。
    #    铁证（2026-11-11 实测）：**同一份数据、同一轮**，11:15 这轮自己的 b8 里写着
    #    「C13 … 最近 3 轮都没有 c1 步 + 库内该日已齐 ⇒ 正常形态」（那时它自己还没落盘），
    #    12 分钟后同一轮落盘后 C13 判 FAIL —— **12 分钟内 PASS→FAIL，是判据形态假红**。
    #    ⇒ 定义改成「**最近 N 轮都没有 c1 步，且步集 ⊆ b5 补跑通道**」；之后**照旧判
    #    `crypto_batch_state()`** —— **库内不齐照样 FAIL，不放宽"库内齐不齐"这条**。
    # 🔴 2026-11-17（DEF 级假红）：通道**不再写死 `{b5,b8}`**，改读 `日更机械.CRYPTO_B5_CHANNEL`
    #    （11-16 扩到 b5/b5b/b6/b8）。
    _b5_ch, _b5_src = crypto_b5_channel()
    known_ids, known_src = crypto_known_step_ids()
    # 🆕 2026-11-22（**C13 假绿**，本单）：上面的前置分支只看「**最近 `stall` 轮**有没有 c1 步」，
    #    而 0 步轮（闸关/让路）与 b5 补跑轮**都会占位** ⇒ 11-21T15:15 那轮 11 步批处理 FAIL
    #    （b1 事实层失败、b2/b3/b4/b7 全 skipped）被其后的 0 步轮挤出窗口 ⇒ 分支成立 ⇒
    #    改问「库内该日齐不齐」（那天早上刚被补跑补齐）⇒ **PASS（假绿）**。
    #    ⇒ 形态判定改由 :func:`c13_shape` 做，且用**深扫窗口**（`C13_SCAN` 份）：
    #      · `idle` / `benign_b5`（深扫里**根本没有**批处理形态轮）⇒ 才走库侧分支（保留合理内核）；
    #      · `drift` / `stalled` / `c1_stalled` ⇒ FAIL（0 步轮、b5 通道轮**不能洗白**更早的 FAIL 轮）；
    #      · `ok` ⇒ 继续判墙钟。
    #    ⚠️ 判据是**变严**：改前"库已齐"能洗掉一轮批处理 FAIL，改后不能。
    deep = (c1_progress(rounds=C13_SCAN, root=root)["rounds"] if C13_SCAN > rounds else allr)
    shape = c13_shape(deep, stall=stall, b5_channel=_b5_ch, known_ids=known_ids)
    if shape["kind"] in ("idle", "benign_b5"):
        _win = list(shape["win"] or [])
        _n_busy = sum(1 for r in _win if (r.get("verdict") or "") != "PASS")
        _n_b5 = sum(1 for r in _win if r.get("steps_n") and not r.get("has_c1"))
        _kind = (f"闸关/让路（其中让路 {_n_busy} 轮）" if _n_busy
                 else "批处理闸关（0 步 PASS）")
        if _n_b5:
            _kind += (f"，其中 {_n_b5} 轮是 b5 独立补跑"
                      f"（`_mode=b5` 只跑 {'/'.join(sorted(_b5_ch))}，设计如此）")
        _kind += f"；通道={_b5_src}"
        _what = (f"深扫 {len(deep)} 份台账里**一个实质轮都没有**（全是 0 步）"
                 if shape["kind"] == "idle"
                 else f"深扫 {len(deep)} 份台账里最近的 {len(_win)} 个实质轮**都没有 c1 步**")
        gs = gate_state if gate_state is not None else crypto_batch_state()
        if gs.get("ok"):
            rep.add("C13", "日更 c1 推进量", "PASS",
                    f"{_what}（{_kind}），且库内该日已齐"
                    f"（{gs.get('day')} 1h {gs.get('n')} 只 ≥ {gs.get('min')}）"
                    f"⇒ 新架构内的正常形态｜{det}")
        else:
            rep.add("C13", "日更 c1 推进量", "FAIL",
                    f"{_what}（{_kind}），但**库内该日不齐**"
                    f"（{gs.get('day')} 1h {gs.get('n')} 只 < {gs.get('min')}）"
                    f"⇒ 闸的数据判据坏了（该开不开），批处理日永远补不上｜{det}"
                    f"｜处置：核对 `日更机械.py::crypto_batch_gate` 的数据闸读的库/字段")
        return
    if shape["kind"] in ("drift", "stalled", "c1_stalled"):
        _hint = {
            "drift": ("处置：`日更机械.py` 的步骤表改过名/加过步（台账出现源码里没有的步 id）"
                      "⇒ 先同步 C13 的排除集/通道口径；在此之前**不许**把该轮当推进证据"),
            "stalled": ("处置：看该轮失败步的 tail（数据步为什么没 ok）、库内该日齐不齐、"
                        "源侧/锁是否挡着 —— 0 步轮与 b5 补跑轮**不会**替它洗白"),
            "c1_stalled": ("处置：看 c1 的 `--budget`/步骤超时/锁等待是否错配"
                           "（`日更机械.py` 的 crypto phase），或源侧是否在限流"),
        }[shape["kind"]]
        _src = f"（{known_src}）" if shape["kind"] == "drift" else ""
        rep.add("C13", "日更 c1 推进量", "FAIL",
                f"{shape['detail']}{_src}｜{det}｜{_hint}")
        return
    # ② 单轮墙钟（存量/增量分界见 `C13_ROUND_MAX_SINCE`）
    #    🔴 2026-11-24（本单）：**只看小时链轮**（`机械_crypto_*` = `--phase crypto`）。
    #    `C13_ROUND_MAX_S=1800` 写的是「**小时链**单轮墙钟上限」，而批处理轮（`--phase cryptobatch`）
    #    实测墙钟 **1396~9130s（24 轮，中位 ≈8000s）** —— 光 b0 一步就 `--budget 7320`（见
    #    `日更机械.py` 的 b0 argv）。拿小时链上限去量批处理轮 ⇒ **每个批处理日必红** ⇒ 会被无视的判据。
    #    ⚠️ 本轮**不改阈值**：这条判据自 2026-10-27 落地起，窗口里就只有 `机械_crypto_*`
    #    （批处理台账当时根本不进窗口）⇒ 这里只是**保住原来就有的作用域**，不是放宽。
    # 2026-12-06（DEF-20261203-01）：按步集分类（见 `c13_is_batch_class`）——
    #   批处理类的轮按 `C13_BATCH_ROUND_MAX_S` 量，小时链轮仍按 `max_round_s`（1800s）。
    # 2026-12-07（DEF-20261207-01）：**b5 通道类**再单列一档（步集 ⊆ `CRYPTO_B5_CHANNEL`）——
    #   上限 = 该轮步集内各步 timeout 之和（真读 `日更机械.py::_crypto_steps_all`），见 `c13_wall_over`。
    _oh, _ob, _oc = c13_wall_over(allr, max_hourly=max_round_s)
    _wall = [r for r in allr if not c13_is_batch_class(r)]
    over_new = [r for r in _oh if r["ts"] >= since]
    over_old = [r for r in _oh if r["ts"] < since]
    over_batch = _ob
    over_ch = _oc
    _ch_n = sum(1 for r in allr if c13_is_b5_channel_class(r))
    if over_batch:
        rep.add("C13", "日更 c1 推进量", "FAIL",
                f"{len(over_batch)} 轮**批处理类**墙钟超 {C13_BATCH_ROUND_MAX_S:.0f}s"
                f"（= crypto-batch 超时上限）："
                + "、".join(f"{r['ts'][5:16]} {r['elapsed_s']:.0f}s" for r in over_batch[:4])
                + f"｜{det}")
        return
    if over_ch:
        rep.add("C13", "日更 c1 推进量", "FAIL",
                f"{len(over_ch)} 轮**b5 通道类**墙钟超各自步预算之和（= 该轮步集内各步 timeout 相加）："
                + "、".join(f"{r['ts'][5:16]} {r['elapsed_s']:.0f}s"
                            f">{c13_b5_round_max_s(r):.0f}s" for r in over_ch[:4])
                + f"｜{det}｜处置：查该轮各步是否真跑到自己的预算（步超时被调大 / 某步在等外部源）")
        return
    if over_new:
        rep.add("C13", "日更 c1 推进量", "FAIL",
                f"{len(over_new)} 轮墙钟超 {max_round_s:.0f}s（分界 {since} 之后 ⇒ 真回归）："
                + "、".join(f"{r['ts'][5:16]} {r['elapsed_s']:.0f}s" for r in over_new[:4])
                + f"｜{det}｜处置：查锁等待预算/步超时是否被调大，或某步在等外部源")
        return
    if over_old:
        rep.add("C13", "日更 c1 推进量", "WARN",
                f"{shape['detail']}；另有 {len(over_old)} 轮墙钟超 {max_round_s:.0f}s 但**在分界 {since} "
                f"之前**（旧口径存量，只报不判）："
                + "、".join(f"{r['ts'][5:16]} {r['elapsed_s']:.0f}s" for r in over_old[:3])
                + f"｜{det}")
        return
    _ch_note = (f"；b5 通道类 {_ch_n} 轮按各自步预算和量（不是 1800s）" if _ch_n else "")
    rep.add("C13", "日更 c1 推进量", "PASS", f"{shape['detail']}；{det}{_ch_note}")


# ---------------------------------------------------------------- C14 账本↔库 逐日行数对账
#
# 🔴 2026-10-27 新增（缺陷单 DEF-20261026-21 判据 ②）：C12 只看**末根 bar 日**
#   （"库内某 (标的×档) 的最后一根 ≤ 账本最新 trade_date"），**不是逐日行数对账** ——
#   所以"账本说某日 ok 落了 1440 行，库里只有 900 行"这种**半截落库**它看不见。
#   本条的判据形态（逐 (标的×档×日) 单位，只判 `status='ok'` —— partial/fail 日必然不等，
#   判它们等于把"未走完"当缺陷）：
#     ① **短存**：`0 < 库里行数 < 账本 rows` ⇒ **写侧吞行** ⇒ FAIL（现场实测 0 例）；
#     ② **整日全缺**：库里 0 行，而该 (标的×档) 在本窗内**还有别的日子有数据**（=标的活跃）
#        ⇒ 那一日凭空消失 ⇒ FAIL（实测 0 例）；
#     ③ 停更标的的"0 行"（标的本窗内一条都没有）只报事实 —— 那是 C7 逐标的水位判据的活；
#     ④ 账本 `ok` 但 `rows=0` 也只报事实 —— 那是 C3 的「断了」桶的活（账本 ok 库里无行）。
#   另加一条 (档,日) 汇总口径（缺陷单建议的原话）：`sum(账本 rows)` 与 `count(*) 实存`
#   差 > 0 **且** > `C14_MAX_DIFF_FRAC`(1%) ⇒ FAIL（兜"许多单位各差一点"的形态）。
#   ⚠️ 阈值不许放宽：① 是零容忍（实测基线就是 0 例），④ 的 1% 是缺陷单给的口径。

C14_WINDOW_DAYS = 15           # 回看天数（与 C12_SCAN_DAYS 同窗，便于两处对照读）
C14_MAX_DIFF_FRAC = 0.01       # (档,日) 汇总差占比上限（缺陷单原话：>0 且 >1% 判 FAIL）


def import_log_reconcile(agg: list, *, max_diff_frac: float = C14_MAX_DIFF_FRAC) -> dict:
    """**纯函数**：把逐 (freq, day) 的账本/实存汇总判成 PASS/FAIL（`--selftest` 直接覆盖）。

    `agg` 每项 = dict：
      `freq` / `day` / `units`（该 (档,日) 的 ok 单位数）/ `pos_units`（其中 rows>0）/…
      `led_rows` / `lake_rows`（**同一批"仍在取数的标的"**的账本行数与实存行数；
      停更标的的 0 行不进汇总 —— 那类是 C7/C3 的活，见 `c14_ledger_lake` 的 SQL 注释）/
      `short_units`（0<lake<led）/ `zero_active`（lake=0 且标的活跃）/
      `zero_stale`（lake=0 且标的本窗无数据）/ `led_zero`（账本 ok 但 rows=0）/ `over_units`。
    返回 `{"status": "PASS"|"FAIL", "detail": str, "bad": [...]}`
    """
    bad: list = []
    short_u = zero_a = 0
    led_all = lake_all = 0
    zero_s = led_z = over_u = 0
    for a in agg or ():
        led, lak = int(a.get("led_rows") or 0), int(a.get("lake_rows") or 0)
        led_all += led
        lake_all += lak
        short_u += int(a.get("short_units") or 0)
        zero_a += int(a.get("zero_active") or 0)
        zero_s += int(a.get("zero_stale") or 0)
        led_z += int(a.get("led_zero") or 0)
        over_u += int(a.get("over_units") or 0)
        if int(a.get("short_units") or 0) > 0:
            bad.append(f"{a['freq']} {a['day']}：{a['short_units']} 个单位**短存**"
                       f"（账本 {led} 行 / 库里 {lak} 行）")
        if int(a.get("zero_active") or 0) > 0:
            bad.append(f"{a['freq']} {a['day']}：{a['zero_active']} 个**活跃标的整日全缺**"
                       f"（账本记 ok）")
        diff = led - lak
        if diff > 0 and led and diff / led > max_diff_frac:
            bad.append(f"{a['freq']} {a['day']}：汇总差 {diff:,}/{led:,} 行 = "
                       f"{diff / led:.1%} > {max_diff_frac:.0%}")
    n_units = sum(int(a.get("pos_units") or 0) for a in agg or ())
    det = (f"{len(agg or ())} 个 (档,日)、{n_units:,} 个 ok 单位；账本 {led_all:,} 行 vs 实存 "
           f"{lake_all:,} 行（差 {led_all - lake_all:,}）")
    if zero_s or led_z or over_u:
        det += (f"；只报事实：停更标的的 0 行 {zero_s} 个单位（C7 管）、"
                f"账本 ok 但 rows=0 {led_z} 个（C3「断了」桶管）、库里多于账本 {over_u} 个（C12b 管）")
    if bad:
        return {"status": "FAIL", "bad": bad,
                "detail": det + "｜**账实不符**：" + "；".join(bad[:4])
                          + "｜处置：`加密日更.py --from-raw` 重放该日（原始层若在），"
                            "并查落地 `bulk_replace` 的写后读回（`verify_rows`）"}
    return {"status": "PASS", "bad": [], "detail": det}


def c14_ledger_lake(con, rep: Report, *, days: int = C14_WINDOW_DAYS) -> None:
    """C14：`import_log` 逐日行数 ↔ 库里实存的**逐单位**对账。见上方口径段。"""
    from datetime import date as _d, timedelta as _td                 # noqa: PLC0415
    lo = datetime.now(timezone.utc).date() - _td(days=days)
    rows = con.execute(r"""
        WITH led AS (
          SELECT symbol, freq, trade_date, rows, status,
                 row_number() OVER (PARTITION BY symbol, freq, trade_date
                                    ORDER BY created_at DESC) rk
          FROM import_log WHERE dataset = 'kline' AND trade_date >= ?
        ), u AS (SELECT symbol, freq, trade_date, rows FROM led WHERE rk = 1 AND status = 'ok'),
        lac AS (SELECT symbol, freq, CAST(ts AS DATE) d, count(*) n
                FROM kline WHERE ts >= CAST(? AS TIMESTAMP) GROUP BY 1, 2, 3),
        act AS (SELECT DISTINCT symbol, freq FROM lac),
        j AS (SELECT u.freq f, u.trade_date d, u.rows led_rows, coalesce(l.n, 0) lake_rows,
                     (a.symbol IS NOT NULL) active
              FROM u LEFT JOIN lac l
                ON l.symbol = u.symbol AND l.freq = u.freq AND l.d = u.trade_date
              LEFT JOIN act a ON a.symbol = u.symbol AND a.freq = u.freq)
        SELECT f, d, count(*) units,
               count(*) FILTER (WHERE led_rows > 0) pos_units,
               -- 汇总口径**只含"仍在取数的标的"**（`active`）：
               --   停更/下架标的（如 1000000BOBUSDT / PUMPBTCUSDT / PROMPTUSDT）的账本 ok 行
               --   库里必然没有行 —— 那是 C7 逐标的水位 + C3「账本 ok 但库里无行」桶的活；
               --   混进汇总会把这两类已知形态重复判红（实测 2026-10-27：3 只 × 96~288 行
               --   ⇒ 15m 1.6% / 1h 5.9%，与"写侧吞行"长得一样，真缺陷反而被噪声盖住）。
               --   ⚠️ 这不是放宽：**活跃标的**一行都不许少（`zero_active` 零容忍），
               --   停更标的的 0 行仍逐个数出来打进 detail。
               sum(led_rows) FILTER (WHERE led_rows > 0 AND (lake_rows > 0 OR active)) led_rows,
               sum(lake_rows) FILTER (WHERE led_rows > 0 AND (lake_rows > 0 OR active)) lake_rows,
               count(*) FILTER (WHERE led_rows > 0 AND lake_rows > 0 AND lake_rows < led_rows)
                 short_units,
               count(*) FILTER (WHERE led_rows > 0 AND lake_rows = 0 AND active) zero_active,
               count(*) FILTER (WHERE led_rows > 0 AND lake_rows = 0 AND NOT active) zero_stale,
               count(*) FILTER (WHERE led_rows = 0) led_zero,
               count(*) FILTER (WHERE lake_rows > led_rows) over_units
        FROM j GROUP BY 1, 2 ORDER BY 1, 2
    """, [lo, datetime(lo.year, lo.month, lo.day)]).fetchall()
    agg = [{"freq": r[0], "day": str(r[1]), "units": r[2], "pos_units": r[3],
            "led_rows": r[4], "lake_rows": r[5], "short_units": r[6],
            "zero_active": r[7], "zero_stale": r[8], "led_zero": r[9],
            "over_units": r[10]} for r in rows]
    if not agg:
        rep.add("C14", "账本↔库 逐日行数对账", "SKIP",
                f"`import_log` 近 {days} 天没有 kline 的 ok 单位 ⇒ 无从对账（本次未核，不当通过）")
        return
    got = import_log_reconcile(agg)
    rep.add("C14", "账本↔库 逐日行数对账", got["status"],
            got["detail"] + f"｜窗口 = 近 {days} 天（{lo} 起）")


# ---------------------------------------------------------------- C5 统计类内部一致

def c5_internal(con, rep: Report) -> None:
    msgs, fails = [], []
    if q1(con, "SELECT count(*) FROM long_short")[0]:
        d = q1(con, "SELECT max(abs(long_account + short_account - 1)) FROM long_short")[0] or 0
        msgs.append(f"多空比偏离 {d:.2e}")
        # 阈值 2e-4：交易所给的是 **4 位小数**（实测 long=0.5173 / short=0.4828 → 和=1.0001），
        # 舍入本身就带 1e-4 量级误差。首版用 1e-6 判，把源的正常舍入当成了错（假阳性）。
        if d > 2e-4:
            fails.append(f"long+short 偏离 {d}（超 4 位小数舍入量级）")
    if q1(con, "SELECT count(*) FROM taker_ratio")[0]:
        d = q1(con, "SELECT max(abs(buy_sell_ratio - buy_vol/nullif(sell_vol,0))) "
                    "FROM taker_ratio")[0] or 0
        msgs.append(f"主动买卖偏离 {d:.2e}")
        if d > 1e-3:
            fails.append(f"ratio 与 buy/sell 偏离 {d}")
    if not msgs:
        rep.add("C5", "统计类内部一致", "SKIP", "无统计类数据")
    elif fails:
        rep.add("C5", "统计类内部一致", "FAIL", "；".join(fails))
    else:
        rep.add("C5", "统计类内部一致", "PASS", "；".join(msgs))


# ---------------------------------------------------------------- C6 import_log

def c6_import_log(con, rep: Report) -> None:
    """import_log 积压判读。

    ⚠️ **`partial` 是正常的、不算积压**：它是「未走完的当日」的标记
    （2026-10-02 审查修：原先当日记 ok ⇒ 尾段永不重取）。下次运行仍在 todo 里，
    做 tail-refresh —— 所以它必须显示出来，但不能判 WARN。
    """
    ok, fail, part = q1(con, "SELECT count(*) FILTER (WHERE status='ok'), "
                            "count(*) FILTER (WHERE status='fail'), "
                            "count(*) FILTER (WHERE status='partial') FROM import_log")
    # 🔴 2026-10-28（P4.3，lead 拍板「两层账本」）：账本有**两种粒度**，别让读者以为有两个来源。
    #    `unit` = (dataset,freq,day) 一行（= 一次入库事务；v2 回填 + 新 n1 都写）；
    #    `symbol` = 逐标的明细（只有 kline 有，供 C3/C12b/C14 按 (symbol,freq,day) 读）。
    #    两层的一致性由 **C6b** 硬判（unit.rows 必须 == 明细 rows 之和）。
    try:
        n_unit, n_sym = q1(con,
                           "SELECT count(*) FILTER (WHERE granularity='unit'), "
                           "count(*) FILTER (WHERE granularity='symbol') FROM import_log")
        gran = f"｜粒度：unit {n_unit:,} / symbol 明细 {n_sym:,}"
    except Exception:                                     # noqa: BLE001
        gran = ""
    tail = f"ok={ok} fail={fail} partial={part}{gran}"
    if fail:
        # 🔴 2026-10-05 review CRYPTO-DATA-01：原文案称「重跑日更会自愈补做失败项」，
        # 而 todo 只在 --start/--end 窗口内（缺省 [今天-2,今天] × 10 只缺省标的 × 8 缺省周期；
        # 8 = 2026-10-17 起 DEFAULT_FREQS 的档数，此前 6，更早 3）
        # ⇒ 实测 906,684 条 fail 里只有 351 条落在窗口内、且与缺省标的交集为 0 ⇒ 缺省日更可
        # 重取 0 条；另 735,706 条（81%）在 symbol_meta.onboard_date 之前 ⇒ 结构性不可愈。
        try:
            pre = q1(con, "SELECT count(*) FROM import_log i JOIN symbol_meta m USING(symbol) "
                          "WHERE i.status='fail' AND m.onboard_date IS NOT NULL "
                          "AND i.trade_date < CAST(m.onboard_date AS DATE)")[0]
        except Exception:  # noqa: BLE001
            pre = 0
        rep.add("C6", "import_log 无积压", "WARN",
                f"{tail} —— fail 中 **{pre} 条在上市日之前（结构性不可愈）**；缺省日更只覆盖"
                f"[今天-2,今天]×10 只×8 周期 ⇒ 窗口外的 fail 不会被自动重取，要重取须显式"
                f" --start/--end / --force-days / --full；partial = 未走完的当日，下次自动 tail-refresh")
    else:
        rep.add("C6", "import_log 无积压", "PASS",
                f"{tail}（partial = 未走完的当日，下次运行自动 tail-refresh）")


# ---------------------------------------------------------------- C6b 层次化账本一致

#: 🔴 **C6b 的"在飞日"豁免（2026-11-04 02:10 质检轮，误报机理实测）**：
#:   `unit` 行**只在单元跑完时写**（见 P4.3 的七步入库顺序），而 08:15 批处理的 b5 归档源会对
#:   **当天（UTC 未收线）**做 tail-refresh ⇒ 当日会先出现 `symbol` 明细（`status='partial'`）而
#:   **没有 unit 行**。旧 C6b 不看日期 ⇒ 从 ~09:00(UTC) 到次日 08:15 之间**每天都判红**
#:   （实测 2026-11-04 02:40：`open_interest/2026-11-03(unit=-1,明细=118,318,unit_row_missing)`、
#:   `funding/2026-11-03(unit=-1,明细=22)`，而 **11-02 那天 unit+明细双层齐全**）。
#:   口径：**只对"已收线日"（`trade_date < UTC 今天`）验不变量**；在飞日的键**不参与**但必须
#:   **报数**（不静默），见 `c6b_check` 的读数尾巴。
#:   ⚠️ 这不是放宽：在飞日**只到"次日 08:15 之前"**不判，一旦那天收线就必须两层齐全，
#:   缺 unit 行照样红（自检 C6b-② 用"昨天"的夹具钉死）。
C6B_INFLIGHT_EXEMPT = True


def c6b_ledger_hierarchy(con, utc_today=None) -> list[tuple]:
    """**层次化账本完整性**（2026-10-28 P4.3，lead 拍板的硬判据）。

    `import_log` 有两种粒度（`granularity`）：`unit` = (dataset,freq,day) 一行（= 一次入库事务）、
    `symbol` = 逐标的明细。**必须钉住它们的关系**，否则以后会出现「unit 说 100 万行、明细加起来 99 万」
    而没人发现 —— 那就是第二份真相。

    不变量（对**有明细行的**每个 (dataset,freq,day)）：
      ① unit 行**恰好 1 条**；
      ② `unit.rows` == 该键下所有明细行 `rows` 的 **SUM**；
      ③ 明细行的 `granularity='symbol'` 且 `symbol` 非空（不许用空 symbol 冒充明细）。
      ④ **只对已收线日**（`trade_date < utc_today`）判 —— 在飞日的 unit 行本来就还没写。
    没有明细行的 dataset（funding / 统计类）**不参与**（它们本来就只有 unit 层，见 B 方案理由）。

    返回违反清单 `[(dataset, freq, trade_date, unit_rows, detail_sum, kind)]`；空 = 通过。
    """
    if utc_today is None:
        from datetime import datetime as _dt2, timezone as _tz2
        utc_today = _dt2.now(_tz2.utc).date()
    return con.execute("""
        WITH d AS (
            -- 🔴 2026-10-30（C6b 精度修正，**第二次**）：
            --    要排除的是「`fail` 且 `rows=0` 的**失败留痕**」（实测 10-30 那 11 行写于
            --    10-29 19:44，旧库最后一次写入时 10-30 还没到 ⇒ 必然失败；失败明细不贡献
            --    行数，要求它配 unit 行是错的）。
            --    ⚠️ 但**不能写成"只算 ok"** —— 第一版就是这么写的，当场造出 8 个假不一致：
            --    unit 行表达"这次事务入了 N 行"，**含 partial 的部分行**；
            --    实测 `mark_price_archive/2023-02-01`：unit=74,432 而 ok-only 只有 690。
            --    ⇒ 正确形式 = `NOT (status='fail' AND rows=0)`：partial 参与、失败留痕不参与。
            SELECT dataset, freq, trade_date, sum(rows) AS s, count(*) AS n,
                   count(*) FILTER (WHERE symbol IS NULL OR symbol='') AS n_bad
            FROM import_log
            WHERE granularity='symbol'
              -- 最终形式：**`rows=0` 的明细一律不参与**（它不贡献任何行数，也就无从要求 unit 行）。
              --   实测 10-30 那批是 `status='fail'/'partial'` 且 `rows=0` 两种都有；
              --   只排除 fail 会漏掉 partial/rows=0 ⇒ C6b 仍报 2 个假红。
              AND coalesce(rows, 0) > 0
              -- 🔴 2026-11-04：**在飞日豁免**（见 C6B_INFLIGHT_EXEMPT 的注释）——
              --    unit 行只在单元跑完时写；UTC 当天还没收线，要求它配 unit 行是错的。
              AND trade_date < CAST(? AS DATE)
            GROUP BY 1, 2, 3
        ), u AS (
            SELECT dataset, freq, trade_date, sum(rows) AS rows_u, count(*) AS n_u
            FROM import_log
            WHERE granularity='unit'
            GROUP BY 1, 2, 3
        )
        SELECT coalesce(d.dataset, u.dataset) AS dataset,
               coalesce(d.freq, u.freq)       AS freq,
               coalesce(d.trade_date, u.trade_date) AS trade_date,
               coalesce(u.rows_u, -1)         AS unit_rows,
               coalesce(d.s, 0)               AS detail_sum,
               CASE WHEN d.n_bad > 0 THEN 'detail_symbol_empty'
                    WHEN coalesce(u.n_u, 0) = 0 THEN 'unit_row_missing'
                    WHEN coalesce(u.n_u, 0) > 1 THEN 'unit_row_duplicated'
                    ELSE 'rows_mismatch' END  AS kind
        FROM d FULL OUTER JOIN u USING (dataset, freq, trade_date)
        -- ⚠️ 只判「**有明细行**的键」：funding / 统计类本来就只有 unit 层（B 方案刻意不写明细），
        --    把它们算进来会变成"unit=50 vs 明细=0"的永久假红。
        WHERE d.n IS NOT NULL
          AND (d.n_bad > 0
               OR coalesce(u.n_u, 0) <> 1
               OR coalesce(u.rows_u, -1) <> coalesce(d.s, 0))
    """, [utc_today]).fetchall()


def c6b_check(con, rep: Report) -> None:
    """C6b 判读（把 `c6b_ledger_hierarchy` 的违反清单摊成 PASS/FAIL）。

    🔴 2026-11-04：**在飞日**（`trade_date >= UTC 今天`）的键按口径不参与不变量，但**必须报数**
    —— 否则"豁免"就变成"静默不检查"（本轮实测 11-03 有 2 个键：funding 22 行 / open_interest 118,318 行）。
    """
    from datetime import datetime as _dt3, timezone as _tz3
    _today = _dt3.now(_tz3.utc).date()
    bad = c6b_ledger_hierarchy(con, _today)
    n_keys = q1(con, "SELECT count(DISTINCT (dataset, freq, trade_date)) FROM import_log "
                     "WHERE granularity='symbol' AND cast(trade_date AS DATE) < CAST(? AS DATE)",
                     [_today])[0]
    n_inflight = q1(con, "SELECT count(DISTINCT (dataset, freq, trade_date)) FROM import_log "
                         "WHERE granularity='symbol' AND cast(trade_date AS DATE) >= CAST(? AS DATE)",
                         [_today])[0]
    _tail = (f"；另有 **{n_inflight:,} 个** (dataset,freq,day) 属**在飞日**"
             f"（≥ UTC 今天 {_today}，unit 行要等单元跑完才写）⇒ 按口径不参与不变量"
             if n_inflight else "")
    if not bad:
        rep.add("C6b", "层次化账本一致", "PASS",
                f"已收线日里带明细的 {n_keys:,} 个 (dataset,freq,day) 全部对得上："
                f"unit.rows == 明细 rows 之和（unit 行唯一、明细 symbol 非空）{_tail}")
        return
    ex = "; ".join(f"{d}/{f or '-'}/{t}(unit={ur},明细={ds},{k})" for d, f, t, ur, ds, k in bad[:4])
    rep.add("C6b", "层次化账本一致", "FAIL",
            f"**{len(bad):,} 个已收线 (dataset,freq,day) 两层对不上**（unit.rows ≠ 明细 rows 之和，"
            f"或 unit 行缺失/重复、明细 symbol 为空）—— 这是账本内部矛盾，不是数据缺；例：{ex}；"
            f"修：重跑 `加密日更.py` 对应单元（会同时重写两层）或按 P4.3 回填脚本重建该单元的两层{_tail}")


# ---------------------------------------------------------------- C15 事实层↔业务层逐日对账
#
# 🔴 2026-10-28（P4.3 收尾，lead 点名）：事实层是「业务层可重建」的唯一承接点，
# 所以**事实层说 N 行、业务层就该有 N 行**。这条链路此前只有间接证据（C14 账本↔库），
# 账本本身也可能是错的 ⇒ 必须有**直接**对账判据。
#
# 两档，判词里**明写档位**（不许让人把轻档当硬证据）：
#   轻档（缺省，秒级）：`import_log` unit 行 rows  vs  事实层 `_meta.json.rows`
#                       —— 验的是"账本记得对不对"，**不是**"库里真的是这么多"。
#   重档（`--full`，分钟级）：业务层逐 (dataset,freq,day) 真 `count(*)`  vs  事实层 `_meta.rows`
#                       —— 这才是硬证据。942M 行分组一次 ≈2~4 分钟 ⇒ 只挂 `--full`。
#
# 允许的不等（**只有这两种**，且必须与差异台账对得上）：
#   `day_source.conflict_kind` ∈ {raw_fuller, raw_only} ⇒ 业务层比事实层**多**行（raw 更全），
#   差值必须等于 `_state/source_conflicts.json` 里该单元的 delta；其余任何不等 ⇒ FAIL 并点名。
FACT_CRYPTO = _FACT_ROOT / "crypto"                                  # 盘符唯一来源 = 路径.py（门禁 D1）
DAY_SOURCE = FACT_CRYPTO / "_state" / "day_source.parquet"
CONFLICTS = FACT_CRYPTO / "_state" / "source_conflicts.json"


def _fact_meta_rows() -> dict:
    """扫事实层全部 `_meta.json` → {(dataset, freq, day): rows}（只读元数据，不读 parquet）。"""
    out = {}
    for mp in FACT_CRYPTO.rglob("*_meta.json"):
        try:
            j = json.loads(mp.read_text(encoding="utf-8"))
            rows = int(j.get("rows", -1))
        except Exception:                                     # noqa: BLE001
            continue
        day = mp.name[:10]
        parts = mp.relative_to(FACT_CRYPTO).parts[:-2]
        ds = parts[0]
        freq = parts[1] if len(parts) > 1 and ds == "kline" else ""
        out[(ds, freq, day)] = rows
    return out


def _lake_day_counts(con, *, include_kline: bool = True) -> dict:
    """业务层逐 (dataset,freq,day) 真行数（6 个 GROUP BY；重档专用）。

    `include_kline=False` ⇒ 跳过 `kline`（9.5 亿行、GROUP BY 实测 12.2s）只算 5 张
    无档位表（合计实测 3.0s）—— 供**轻档**（默认档）做真行数对账用（DEF-20261104-09）。
    """
    out = {}
    q = [("kline", "SELECT freq, CAST(ts AS DATE) AS d, count(*) FROM kline GROUP BY 1,2"),
         ("funding", "SELECT '', CAST(funding_time AS DATE), count(*) FROM funding GROUP BY 1,2"),
         ("open_interest", "SELECT '', CAST(ts AS DATE), count(*) FROM open_interest GROUP BY 1,2"),
         ("long_short", "SELECT '', CAST(ts AS DATE), count(*) FROM long_short GROUP BY 1,2"),
         ("taker_ratio", "SELECT '', CAST(ts AS DATE), count(*) FROM taker_ratio GROUP BY 1,2"),
         ("metrics_5m", "SELECT '', CAST(ts AS DATE), count(*) FROM metrics_5m GROUP BY 1,2")]
    if not include_kline:
        q = q[1:]
    for ds, sql in q:
        for freq, d, n in con.execute(sql).fetchall():
            out[(ds, freq or "", str(d))] = int(n)
    return out


def _allowed_deltas() -> dict:
    """从差异台账取"允许业务层多于事实层"的单元 → {(ds,freq,day): delta}。"""
    allowed = {}
    try:
        import pyarrow.parquet as pq                     # noqa: PLC0415
        t = pq.read_table(DAY_SOURCE, columns=["dataset", "freq", "day", "conflict_kind"]).to_pydict()
        for ds, fr, d, ck in zip(t["dataset"], t["freq"], t["day"], t["conflict_kind"]):
            if ck in ("raw_fuller", "raw_only"):
                allowed[(ds, fr or "", str(d))] = None   # delta 下面从 conflicts 补齐
    except Exception:                                     # noqa: BLE001
        return {}
    try:
        j = json.loads(CONFLICTS.read_text(encoding="utf-8"))
        for it in j.get("items", j if isinstance(j, list) else []):
            key = (it.get("dataset"), it.get("freq") or "", str(it.get("day")))
            if key in allowed:
                allowed[key] = int(it.get("delta") or 0)
    except Exception:                                     # noqa: BLE001
        pass
    return {k: v for k, v in allowed.items() if v is not None}


def _fact_meta_flags() -> dict:
    """事实层各单元的 `_meta.rebuildable` → {(ds,freq,day): True/False/None}。

    与 `_fact_meta_rows()` 同一套路径口径（`_meta.json` 命名、freq 只对 kline 有）。
    **None = 读不到/没标** ⇒ 调用方必须当"未知"处理（fail-closed，不许当豁免）。
    """
    out = {}
    for mp in FACT_CRYPTO.rglob("*_meta.json"):
        try:
            j = json.loads(mp.read_text(encoding="utf-8"))
        except Exception:                                     # noqa: BLE001
            continue
        day = mp.name[:10]
        parts = mp.relative_to(FACT_CRYPTO).parts[:-2]
        ds = parts[0]
        freq = parts[1] if len(parts) > 1 and ds == "kline" else ""
        v = j.get("rebuildable")
        out[(ds, freq, day)] = bool(v) if v is not None else None
    return out


def _day_source_conflicts() -> dict:
    """`day_source.parquet` 各单元的 `conflict_kind` → {(ds,freq,day): kind}；读不到 = 空表。"""
    out = {}
    try:
        import pyarrow.parquet as pq                        # noqa: PLC0415
        t = pq.read_table(DAY_SOURCE, columns=["dataset", "freq", "day", "conflict_kind"]).to_pydict()
    except Exception:                                         # noqa: BLE001
        return {}
    for ds, fr, d, ck in zip(t["dataset"], t["freq"], t["day"], t["conflict_kind"]):
        out[(ds, fr or "", str(d))] = ck
    return out


# ---------------------------------------------------------------- C15 符号级「不可再生」登记
#
# 🔴 2026-11-11（DEF-20261110-91；老板当日明确拍板 **B：登记为不可再生差异、不删数据**）：
#
# 实测事实（本轮逐层验过，不是推测）：
#   · `EOSUSDT` / `FRONTUSDT` / `MATICUSDT` 三只标的已退市/改名，业务层 `symbol_meta` 仍记 PERPETUAL；
#   · 它们在**业务层** `funding` 里各有 183 行（2026-09-01 ~ 2026-10-31，合计 549 行）；
#   · **事实层 0 行**（`fact/crypto/funding/**` 全历史都查过）、**原始层 0 份**
#     （`raw/crypto` 下这 3 只的 `<SYM>.funding.gz` 一份都没有，对照 BTCUSDT 有 45 份）；
#   ⇒ 这 549 行**物理不可再生**（源侧已无此标的）。老板选 B = **登记、不删行、不改库**。
#
# 判据形态（**不是放宽阈值，是给"已登记且可核对的差异"一个归属**）：
#   单元不等时，若 `比对方行数 - 事实层行数` **恰好等于**该日这些登记符号在业务层里的行数
#   ⇒ 归入 `symbol_exempt` 桶并**逐符号点名**；否则照旧判红。
#   ⇒ 任何**别的**分叉（多一行、少一行、别的标的、别的表）都仍然红。
SYMBOL_CONFLICT_KINDS = ("symbol_not_rebuildable",)

#: 符号级登记**单独一个文件**，不塞进 `source_conflicts.json`（2026-11-11 实测的硬理由）：
#:   · `加密事实层质检.py::f5_raw_short` 对 `source_conflicts.json` 的**每一条**都要求
#:     `(dataset,freq,day)` 在事实层里存在且 `source_kind/rows` 核得出来，`day=None` 的
#:     符号级条目会被判成"账本有差异、事实层没有这个单元" ⇒ **F5 直接判红**；
#:   · `F9` 要求 `day_source.conflict_kind` 与 `source_conflicts.json` **逐条相等**；
#:   · 门禁「加密账本新鲜度」要求 `day_source.emitted_at ≥ source_conflicts.generated_at`
#:     ⇒ 改动后者会让它变红，直到 day_source 重新发出（**假红**）。
#: ⇒ 三类台账（日级差异 / 符号级差异 / 缺口）**各归各的文件**，谁也不用为别人的形状负责。
SYMBOL_CONFLICTS = FACT_CRYPTO / "_state" / "symbol_conflicts.json"

#: 各表的"日"列（与 `_lake_day_counts()` 的写法保持一致）。
_DAY_COL = {"kline": "ts", "funding": "funding_time", "open_interest": "ts",
            "long_short": "ts", "taker_ratio": "ts", "metrics_5m": "ts"}


def _symbol_conflicts() -> dict:
    """台账里的**符号级**不可再生登记 → {(ds, freq): {symbol: detail}}；读不到 = 空。"""
    out: dict = {}
    try:
        j = json.loads(CONFLICTS.read_text(encoding="utf-8"))
    except Exception:                                         # noqa: BLE001
        return out
    items = j.get("items", j if isinstance(j, list) else [])
    for it in items:
        if it.get("kind") not in SYMBOL_CONFLICT_KINDS:
            continue
        sym = it.get("symbol")
        if not sym:
            continue
        out.setdefault((it.get("dataset"), it.get("freq") or ""), {})[str(sym)] = (
            it.get("detail") or "")
    return out


def _symbol_exempt_rows(con, key: tuple, day: str, syms) -> int | None:
    """登记符号在该单元业务层里的行数；`None` = 查不了（调用方**不许**当豁免）。"""
    ds, freq = key
    col = _DAY_COL.get(ds)
    if not col or not syms:
        return None
    inlist = ", ".join("'" + str(s).replace("'", "''") + "'" for s in syms)
    where = f"CAST({col} AS DATE) = CAST(? AS DATE) AND symbol IN ({inlist})"
    if ds == "kline":
        where += " AND freq = '" + str(freq).replace("'", "''") + "'"
    try:
        # ⚠️ 必须写 `CAST(? AS DATE)`：DuckDB 里 `... = DATE ?` 直接 ParserException（实测）。
        return int(con.execute(
            f'SELECT count(*) FROM "{ds}" WHERE {where}', [day]).fetchone()[0])
    except Exception:                                         # noqa: BLE001
        return None


def c15_symbol_exempt(bad: list, symcon: dict, counter) -> tuple:
    """把能被**符号级登记**完全解释的红单元挑出来（**纯函数**，`--selftest` 覆盖）。

    → `(still_bad, exempt)`：`exempt` 元素 = `(k, 事实层, 比对方, 登记行数, 符号 dict)`。

    `counter(key, day, syms) -> int | None`（调用方传 `_symbol_exempt_rows` 的闭包；自检传假函数）。
    判据 = **恰好解释**：`比对方 - 事实层 == 登记行数` 且 `登记行数 > 0`；否则留在 `still_bad`。
    """
    still, exempt = [], []
    for (k, f, l) in bad:
        syms = symcon.get((k[0], k[1] or ""))
        if not syms or l is None:
            still.append((k, f, l))
            continue
        n = counter((k[0], k[1] or ""), k[2], syms)
        if n and (l - f) == n:
            exempt.append((k, f, l, int(n), syms))
            continue
        still.append((k, f, l))
    return still, exempt


def _c15_symbol_split(exempt: list, side: str = "业务层") -> str:
    """把 `symbol_exempt` 桶渲染成判词片段（轻/硬两档共用 ⇒ 措辞不会漂）。"""
    if not exempt:
        return ""
    syms: set = set()
    tot = 0
    for _k, _f, _l, n, sd in exempt:
        syms |= set(sd)
        tot += n
    return (f"；**另有 {len(exempt):,} 个单元按「符号级不可再生」登记豁免**"
            f"（业务层多出 {tot:,} 行，全部来自 {len(syms)} 只已退市/改名标的："
            f"{'、'.join(sorted(syms))}；事实层 0 行、原始层 0 份 ⇒ 物理不可再生，"
            f"老板 2026-11-11 拍板 B「登记不删数据」；差值与登记行数**逐单元核对相等**"
            f"（比对方 − 事实层 == 登记符号行数），其余任何分叉仍判红）")


#: 台账里认可"事实层基线是**有损**baseline、业务层更全"的 `conflict_kind` 取值。
C15_LOSSY_KINDS = ("source_skipped", "raw_fuller", "raw_only")

#: ★ **2026-11-10（Lead 拍板①）：不可重建单元改判「业务层 ⊇ 事实层」，不再判 `==`。**
#:
#: 起因（本轮实测）：C15 的 30 个红单元里 **26 个是 `rebuildable=False`** —— 它们的事实层是
#: `--from-lake` 从**冻结旧库**（`_old_ducklake_crypto_20261028`）导出的存量基线，而旧库冻结后
#: v2 又经 10-29~11-08 多轮补数把统计族补得更全（实测 `long_short` 10-10：fact 12,840 vs v2 37,512）。
#: ⇒ 「事实层 < 业务层」在这类单元上是**合理的历史**，不是账实分叉；继续判 `==` 会让这 26 格
#: **永久红且修不掉**（源侧 30 天墙已过、raw 侧从来没有那些字节），只会训练人忽略告警。
#:
#: 🔴 **边界三条（缺一条就变成放水）**：
#:   ① 只对 `_meta.rebuildable is False` 生效；`True`（有原始字节）与 `None`（读不到）**一律严格 `==`**；
#:   ② 必须 `业务层 >= 事实层`；**业务层更少照样判红**（那说明基线本身过期/被删，是真缺陷）；
#:   ③ 命中后进 `base_superset` 桶并**在判词里逐类点名条数**，不许静默计入"通过"。
#: ⇒ 这是**修正判据的适用范围**（对不同性质的单元用不同关系），不是放宽阈值。
C15_BASELINE_SUPERSET = True


def c15_classify(meta: dict, have: dict, flags: dict, confs: dict, deltas: dict | None = None):
    """C15 归因（**纯函数**，轻/硬两档共用 ⇒ 两个档位口径不可能漂）。

    → `(bad, lossy, ok_allowed)`
      · `bad`        = 必须判红的单元（(k, 事实层行数, 比对方行数)）；
      · `lossy`      = 已登记的有损基线单元（(k, 事实层, 比对方, conflict_kind)）⇒ 只 WARN；
      · `ok_allowed` = 命中了**逐单元允许差异台账**的单元数（只有硬档会传 `deltas`）。

    为什么要有 `lossy` 这一桶（2026-11-03 实测，不是设想）：
      `metrics_5m/2026-10-25` 的事实层是**旧库基线 dump**（`_meta.source_kind=lake_baseline`，
      `rebuildable=false`，只 150 只 / 43,200 行），而业务层该日后来被 `n2 归档源`按 **524 只
      逐 symbol** 重灌（`import_log.granularity='symbol'`，149,091 行）⇒ 事实层永久落后 105,891 行。
      这时"事实层 ≠ 业务层"**不是账本分叉**，而是"事实层本来就是有损基线"。旧判据对它判 FAIL，
      结论是"先修账本（重跑对应单元）"—— 而重跑不可能让它对齐（源侧物理不可复算），
      于是这条红**永远修不掉**，只会训练人忽略告警。

    边界（**不许当成通用逃生门**）：
      · 必须 `_meta.rebuildable is False`（**显式标了不可重建**）；`None`/`True` 一律判红；
      · 且必须 `day_source.conflict_kind ∈ C15_LOSSY_KINDS`（**台账里有登记**）；
      · 且**账本里必须有这个单元**（只缺账本 ⇒ 照旧判红，那是"根本没入过库"）。
      三条缺一 ⇒ 进 `bad`，照旧 FAIL。
    """
    bad, lossy, ok_allowed, base_superset = [], [], 0, []
    for k in sorted(meta):
        f = meta[k]
        l = have.get(k)
        if l == f:
            ok_allowed += 1
            continue
        if deltas is not None:
            d = deltas.get(k)
            if d is not None and l is not None and l - f == d:
                ok_allowed += 1
                continue
        if l is not None and flags.get(k) is False and confs.get(k) in C15_LOSSY_KINDS:
            lossy.append((k, f, l, confs.get(k)))
            continue
        # ★ 2026-11-10（Lead 拍板①）：**不可重建基线** ⇒ 判「业务层 ⊇ 事实层」，不判 `==`。
        #    依据：这类单元的事实层是冻结旧库导出的存量基线，旧库冻结后 v2 又经多轮补数变得更全
        #    ⇒ "事实层 < 业务层"是**合理的历史**，不是账实分叉（26/30 个 C15 红单元都是这一族）。
        #    ⚠️ 边界三条（缺一条就是放水）：① 只对 `rebuildable is False`；`True`/`None` 严格 `==`
        #    ② 必须 `业务层 >= 事实层`（业务层更少 ⇒ 落到下面的 `bad`）
        #    ③ 命中后进 `base_superset` 桶，**判词里逐类点名条数**（不许静默计入"通过"）
        if l is not None and flags.get(k) is False and l >= f:
            base_superset.append((k, f, l, confs.get(k) or ""))
            continue
        bad.append((k, f, l))
    return bad, lossy, ok_allowed, base_superset


#: 轻档（**默认档**，= 日更 b8 跑的那一档）做**真行数**对账的表（2026-11-11，DEF-20261104-09）。
#:
#: 为什么是这 5 张：它们**没有档位维度**（`freq` 恒空），一天一次 GROUP BY 实测
#: 合计 **3.0s**（funding 0.75 / open_interest 0.64 / long_short 0.55 / taker_ratio 0.85 /
#: metrics_5m 0.22）⇒ 放进默认档不心疼。
#: ⚠️ `kline` **不在内**：9.5 亿行、GROUP BY 实测 **12.2s**，且它的行数已由 C14（账本↔库逐日）
#:    与 C3/C12 侧面覆盖 ⇒ 留给硬档 `--full`（这一条是**成本**分工，不是口径放宽）。
C15_LIGHT_DATASETS = ("funding", "open_interest", "long_short", "taker_ratio", "metrics_5m")


def c15_light_cmp(meta: dict, led: dict, lake5: dict, flags: dict, confs: dict,
                  deltas: dict | None = None):
    """**轻档（默认档）的两条对账**（纯函数，`--selftest` 覆盖；DEF-20261104-09 的正身）。

    2026-11-11 前，轻档只做 ①（`import_log` 账本 ↔ 事实层 `_meta.rows`）⇒ 实测三条口径缝隙
    让"业务层与事实层已分叉"的日子一路判绿（`long_short/2026-10-03`：事实层 12,844/181 只
    vs 业务层 17,092/240 只，而账本写的正是 12,844 ⇒ 轻档 PASS）。现在补 ②：

      ① `bad_led`：账本 ↔ 事实层（原口径，一字未改 —— 它验的是"账记得对不对"）；
      ② `bad_cnt`：**这 5 张表业务层真 `count(*)` ↔ 事实层 `_meta.rows`**（`lake5` 由
         `_lake_day_counts(con, include_kline=False)` 现算）⇒ 验的是"库里真的是这么多"。

    → `(bad_led, bad_cnt, lossy, ok_allowed, base_led, base_cnt)`；两个 `bad` 桶**分开返回**，
      判词里必须**分两句点名**（哪个是账本分叉、哪个是库实分叉），不许混成一句；
      `base_superset` 也**按来源分成两桶**返回 —— 两路比的是不同对象（账本 / 业务层），
      合并成一张表就得给它们贴同一个标签 ⇒ 必然把一侧的行数标成另一侧（2026-11-11 修）。

    🔴 归因仍走**同一个** `c15_classify()`（轻/硬两档共用 ⇒ 口径不可能漂）：
      `deltas` 必须一并传（缺了会让"逐单元允许差异台账"里的单元在轻档变红、硬档却绿
      ⇒ 恰好制造验收禁止的"默认红 / 全量绿"）。
    """
    bad_led, lossy, ok_allowed, base_led = c15_classify(meta, led, flags, confs, deltas=deltas)
    m5 = {k: v for k, v in meta.items() if k[0] in C15_LIGHT_DATASETS}
    bad_cnt, _l5, ok_cnt, base_cnt = c15_classify(m5, lake5, flags, confs, deltas=deltas)
    return bad_led, bad_cnt, lossy, ok_allowed + ok_cnt, base_led, base_cnt


def _c15_base_split(base_sup: list, side: str = "账本") -> str:

    """把 `base_superset` 桶渲染成判词片段（**轻/硬两档共用** ⇒ 措辞不会漂）。

    `side` = 被比较那一侧的名字：硬档比的是**业务层真行数**（真 `count(*)`）、轻档第 ① 路比**账本**、
    第 ② 路比**业务层真行数**。⚠️ 2026-11-11（DEF-20261104-09）：此前没有这个参数、
    措辞里写死"账本" ⇒ 硬档与轻档第 ② 路（比的都是业务层）**把业务层行数标成了账本行数**；
    数字本身没错，但标签错会让人去查错地方。

    🔴 2026-11-10（Lead 授权；拍板① 边界③ 的落地）：原**轻档**把 `c15_classify` 的第 4 个
    返回值丢成 `_base` ⇒ "不可重建基线按 ⊇ 容忍"的单元被**静默计入"逐个对得上"**。
    实测（`工作区/加密域重构_W5/_probe_c15_cause.py`，2026-10-06）：
      `_fact_meta_rows()=525` / `_lake_day_counts()=528` / `_fact_meta_flags()=False`
      ⇒ 命中 `base_superset`（不判红，这是对的）⇒ 但轻档判词写的是
      "23,119 个单元**逐个对得上**" ⇒ **报告失真**，让人看不见"回填在基线日一行没落"。
    本函数**只补报告**：`c15_classify()` 的判定逻辑（⊇ 规则 / 四桶 / 边界三条）**一个字没动**。
    """
    if not base_sup:
        return ""
    bk: dict = {}
    per: dict = {}
    for k, f, l, ck in base_sup:
        _c = ck or "(账本无差异条目)"
        bk[_c] = bk.get(_c, 0) + 1
        per.setdefault(f"{k[0]}|{k[1] or '-'}", []).append((k[2], f, l))
    parts = []
    for g, items in sorted(per.items()):
        items = sorted(items, key=lambda x: x[0])
        days = [d for d, _f, _l in items]
        f0, l0 = items[0][1], items[0][2]
        _l0 = "None" if l0 is None else f"{l0:,}"
        _d0 = 0 if l0 is None else l0 - f0
        seg = (f"{g} {days[0]}..{days[-1]}（{len(days)} 天，事实层 {f0:,} vs {side} "
               f"{_l0}，差 {_d0:+d}")
        # 🔴 2026-11-11（DEF-20261104-09 验收②「点名 dataset/**日**/两侧行数」）：多天组只给
        #    首日行数 ⇒ 验收点名的 `taker_ratio/2026-10-12`（组内**末日**，7,680 vs 12,536）
        #    在判词里对不上号。补**末日**一条（同组首末各一条，中间日仍看完整台账）。
        #    ⚠️ 只是报告：判定逻辑（`c15_classify` / ⊇ 边界三条）一字未动。
        if len(items) > 1:
            dl, fl, ll = items[-1]
            seg += (f"；末日 {dl}：事实层 {fl:,} vs {side} "
                    f"{'None' if ll is None else f'{ll:,}'}，差 {0 if ll is None else ll - fl:+d}")
        parts.append(seg + "）")
    return (f" / **{len(base_sup):,} 个「不可重建基线」单元按 `{side} ⊇ 事实层` 容忍**"
            f"（**共 {len(per)} 组**；不按 `==` 判：它们的事实层是冻结旧库导出的存量基线，"
            f"旧库冻结后 v2 又经多轮"
            f"补数变得更全；按台账归类：" + "、".join(f"{k} {v}" for k, v in sorted(bk.items()))
            # 🔴 2026-11-11（DEF-20261104-09 验收②「默认档必须点名 dataset/日/两侧行数」）：
            #    原来只点名前 3 组，而实测 base_cnt 恰好是 **4 组**（funding 45 天 /
            #    long_short 12 天 / open_interest 2 天 / taker_ratio 12 天）⇒ 第 4 组
            #    `taker_ratio/2026-10-12`（7,680 vs 12,536）被折进"另 1 组见完整台账"，
            #    **验收点名的两条只看见一条**。上限 3→8：现有 4 组全点名，再多也仍留余量计数。
            #    ⚠️ 只改点名上限，`c15_classify()` 的判定与 ⊇ 边界三条一字未动。
            + "；点名：" + "；".join(parts[:8])
            + (f"…（另 {len(parts) - 8} 组见完整台账）" if len(parts) > 8 else "") + "）")


def _c15_side(v) -> str:
    r"""C15 判词里渲染"另一侧行数"：**`None` 不是 0，也不许让判词崩**。

    🔴 2026-11-18 实测（DEF-20261118-06 现场）：事实层 funding 叠加层把 **2,449 天**的
    日档重写成 `source_kind=raw`，而业务层还没重建 ⇒ `_lake_day_counts()` 里**没有**这些
    (dataset,freq,day) 键 ⇒ `lake5.get(key) = None` ⇒ `f"{l:,}"` 抛
    `TypeError: unsupported format string passed to NoneType.__format__` ⇒
    整个 C15 **没跑完**（fail-closed 记 FAIL）⇒ 真正的分叉条数**一个字都看不到**。
    ⇒ 格式化必须容 `None`：`None` = **业务层该日一行都没有**（这与"0 行"不同：
    0 行是"查了、确实是 0"），判词写 `无行`。**判定逻辑一个字没动**（`None` 仍计分叉）。
    """
    return "无行" if v is None else f"{int(v):,}"


C15_INFLIGHT_S = 600.0


def _fact_meta_generated() -> dict:
    """扫事实层 `_meta.json` → {(dataset, freq, day): `generated_at` 原字符串}（C15 报因用）。

    只读元数据、不读 parquet；与 `_fact_meta_rows()` 同一条路径口径（同一份 `_meta.json`）。
    """
    out = {}
    for mp in FACT_CRYPTO.rglob("*_meta.json"):
        try:
            j = json.loads(mp.read_text(encoding="utf-8"))
            g = j.get("generated_at")
        except Exception:                                     # noqa: BLE001
            continue
        if not g:
            continue
        day = mp.name[:10]
        parts = mp.relative_to(FACT_CRYPTO).parts[:-2]
        ds = parts[0]
        freq = parts[1] if len(parts) > 1 and ds == "kline" else ""
        out[(ds, freq, day)] = str(g)
    return out


def _c15_gen_ts(v):
    """`generated_at` → naive datetime；解析不出 ⇒ None（**不许因此改变判定**）。"""
    if not v:
        return None
    s = str(v).strip().replace("Z", "+00:00")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(s).replace(tzinfo=None)
    except ValueError:
        return None


def c15_bad_rows(bad_led: list, bad_cnt: list, gen: dict, *, now=None) -> tuple[list, int]:
    """把两路分叉拼成 `--json.extra.bad` 的**全量**清单 + "回填进行中"计数（DEF-20261110-05）。

    🔴 **只加可读性/可审计性，判定一个字不动**：本函数既不删行、也不改状态；
       调用方仍按 `bad_led or bad_cnt` 判 FAIL（`C15_INFLIGHT_S` 只影响判词，不影响结论）。

    行字段：`dataset/freq/day/bucket(ledger|business)/fact_rows/ledger_rows/lake_rows/
    meta_generated_at/inflight`；`inflight` = 该单元事实层 `generated_at` 距 `now` ≤ 600s
    （= 写方 ② 步刚写、③ 步未完成的典型窗口）。
    """
    now = now or datetime.now()
    rows: list = []
    inflight = 0
    for bucket, items, other_key in (("ledger", bad_led, "ledger_rows"),
                                     ("business", bad_cnt, "lake_rows")):
        for k, fact, other in (items or []):
            g = gen.get(tuple(k)) if gen else None
            ts = _c15_gen_ts(g)
            _lag = (now - ts).total_seconds() if ts is not None else None
            _if = _lag is not None and 0 <= _lag <= C15_INFLIGHT_S
            if _if:
                inflight += 1
            row = {"dataset": k[0], "freq": k[1] or "", "day": k[2], "bucket": bucket,
                   "fact_rows": int(fact), "meta_generated_at": g,
                   "inflight": bool(_if)}
            if bucket == "ledger":
                row["ledger_rows"] = None if other is None else int(other)
                row["lake_rows"] = None
            else:
                row["ledger_rows"] = None
                row["lake_rows"] = None if other is None else int(other)
            rows.append(row)
    return rows, inflight


def c15_bad_text(rows: list, inflight: int, *, limit: int = 20) -> str:
    """人读判词：**全量条数 + 逐单元最多 20 条**（超限明示余量）+ 进行中处置。

    与 `c15_bad_rows()` 共用同一份 rows ⇒ 判词与 `--json.extra.bad` 不可能对不上。
    """
    if not rows:
        return ""
    def _side(r):
        if r["bucket"] == "ledger":
            return f"账本 {_c15_side(r['ledger_rows'])}"
        return f"业务层真 count(*) {_c15_side(r['lake_rows'])}"
    segs = []
    for r in rows[:limit]:
        segs.append(f"{r['dataset']}/{r['freq'] or '-'}/{r['day']}: 事实层 {r['fact_rows']:,} vs "
                    f"{_side(r)}" + (f"（meta {r['meta_generated_at']}）"
                                     if r["meta_generated_at"] else ""))
    more = f"；…另 {len(rows) - limit} 个单元见 --json.extra.bad" if len(rows) > limit else ""
    txt = f"全量 {len(rows):,} 个分叉单元（逐条见 --json.extra.bad）：" + "；".join(segs) + more
    if inflight:
        txt += (f"；⚠️ **回填/重建进行中**（{inflight} 个单元的事实层 `_meta.generated_at` "
                f"落在最近 {int(C15_INFLIGHT_S)}s 内 = 写方第③步未完成，事实层已写、账本/业务层未写）"
                f" —— **等写方完成后再跑，勿手工抢写同一个 catalog**")
    return txt


def c15_fail_payload(bad_led: list, bad_cnt: list, gen: dict | None = None, *,
                     now=None) -> tuple[str, dict]:
    """FAIL 分支的**判词 + `--json.extra`**（同一份 rows 派生 ⇒ 两边不可能对不上）。

    判定仍由调用方按 `bad_led or bad_cnt` 决定（本函数不看、也不改状态）。
    """
    rows, inflight = c15_bad_rows(bad_led, bad_cnt, gen or {}, now=now)
    return c15_bad_text(rows, inflight), {"bad": rows, "bad_total": len(rows),
                                          "inflight": inflight}


def _selftest_c15_cases() -> list:
    """C15 归因（2026-11-03，metrics_5m 10-25 账实分叉）的**离线**回归 —— 九例。

    判据本体已抽成纯函数 `c15_classify()`，故这里只喂构造数据；每条都能变红：
      · ① 已登记有损基线（`rebuildable=False` + `source_skipped`）⇒ **WARN 桶**，不许判红；
      · ② `rebuildable=True` 却同台账 ⇒ **判红**（标签与事实矛盾）；
      · ③ `rebuildable=None`（读不到/没标）⇒ **判红**（fail-closed，不许当豁免）；
      · ④ 台账里没登记（`conflict_kind` 不在白名单）⇒ **判红**；
      · ⑤ 账本里整个单元都没有（不是"行数不等"）⇒ **判红**（那是根本没入过库）；
      · ⑥ 硬档逐单元允许差异（`deltas` 命中）⇒ 计 ok_allowed、不判红（旧口径必须保留）；
      · ⑦（2026-11-10 Lead 拍板①）`rebuildable=False` + 业务层更全 ⇒ **⊇ 判通过**（新口径）；
      · ⑧ **反向不许豁免**：`rebuildable=False` 但**业务层更少** ⇒ **判红**（新口径不是逃生门）；
      · ⑨ `rebuildable=True` + 业务层更全 ⇒ **仍判红**（拍板① 明文：有原始字节就严格 `==`）；
      · ⑩（与拍板① 同源的 C15b 口径）`c15b_should_compare`：`False` ⇒ **不比内容**、
        `True`/`None` ⇒ **照旧比**（`None` 是 fail-closed，不许当豁免）；
      · ⑪ 把开关 `C15B_SKIP_BASELINE` 关掉 ⇒ ⑩ 的判定立刻回到"一律比"（证明它不是静默开关）。
    """
    K = ("metrics_5m", "", "2026-10-25")
    meta = {K: 43200}
    led = {K: 149091}
    cases = []
    bad, lossy, ok, base = c15_classify(meta, led, {K: False}, {K: "source_skipped"})
    cases.append(("C15① 已登记有损基线（rebuildable=false + source_skipped）⇒ WARN 桶，不判红",
                  bad == [] and len(lossy) == 1 and ok == 0,
                  f"bad={len(bad)} lossy={len(lossy)} base_superset={len(base)}"))
    bad2, lossy2, _, base2 = c15_classify(meta, led, {K: True}, {K: "source_skipped"})
    cases.append(("C15② `rebuildable=True` 却有台账 ⇒ 判红（标签与事实矛盾）",
                  len(bad2) == 1 and lossy2 == [], f"bad={len(bad2)} lossy={len(lossy2)}"))
    bad3, lossy3, _, _b3 = c15_classify(meta, led, {K: None}, {K: "source_skipped"})
    cases.append(("C15③ `rebuildable` 读不到（None）⇒ 判红（fail-closed，不许当豁免）",
                  len(bad3) == 1 and lossy3 == [], f"bad={len(bad3)} lossy={len(lossy3)}"))
    bad4, lossy4, _, base4 = c15_classify(meta, led, {K: False}, {K: ""})
    cases.append(("C15④ 不可重建基线 + 台账无差异条目 + 业务层更全 ⇒ **⊇ 判通过**"
                  "（拍板①：`source_never_had`/`source_window_expired` 不在有损白名单，"
                  "但同属「源侧没有」这一族）",
                  bad4 == [] and lossy4 == [] and len(base4) == 1,
                  f"bad={len(bad4)} lossy={len(lossy4)} base_superset={len(base4)}"))
    bad5, lossy5, _, _b5 = c15_classify({K: 43200}, {}, {K: False}, {K: "source_skipped"})
    cases.append(("C15⑤ 账本里整个单元都没有 ⇒ 判红（不是「行数不等」，是根本没入过库）",
                  len(bad5) == 1 and lossy5 == [], f"bad={len(bad5)} lossy={len(lossy5)}"))
    bad6, lossy6, ok6, _b6 = c15_classify(meta, led, {K: True}, {K: "raw_fuller"},
                                          deltas={K: 105891})
    cases.append(("C15⑥ 硬档逐单元允许差异（deltas 命中）⇒ 计 ok_allowed、不判红（旧口径保留）",
                  bad6 == [] and lossy6 == [] and ok6 == 1, f"bad={len(bad6)} ok={ok6}"))
    # ⑦ 新口径的正例：不可重建 + 业务层更全 ⇒ ⊇ 通过（且**明确不判红**）
    bad7, lossy7, ok7, base7 = c15_classify(meta, {K: 149091}, {K: False}, {K: "source_never_had"})
    cases.append(("C15⑦（拍板①）`rebuildable=False` + 业务层更全（149,091 > 43,200）⇒ "
                  "**⊇ 判通过**并进 base_superset",
                  bad7 == [] and len(base7) == 1
                  and base7[0][1:] == (43200, 149091, "source_never_had"),
                  f"bad={len(bad7)} base_superset={base7}"))
    # ⑧ 反向：不可重建但业务层**更少** ⇒ 必须判红（否则新口径就成了万能逃生门）
    bad8, lossy8, _, base8 = c15_classify(meta, {K: 37512}, {K: False},
                                          {K: "source_never_had"})
    cases.append(("C15⑧（拍板①边界②）`rebuildable=False` 但**业务层更少**（37,512 < 43,200）"
                  " ⇒ 必 **FAIL**（新口径不许当逃生门）",
                  len(bad8) == 1 and base8 == [], f"bad={len(bad8)} base_superset={len(base8)}"))
    # ⑨ 有原始字节的单元：业务层更全也**仍然严格 ==**（拍板① 明文）
    bad9, lossy9, _, base9 = c15_classify(meta, {K: 149091}, {K: True}, {K: ""})
    cases.append(("C15⑨（拍板①边界①）`rebuildable=True` + 业务层更全 ⇒ **仍 FAIL**（严格 `==`）",
                  len(bad9) == 1 and base9 == [], f"bad={len(bad9)} base_superset={len(base9)}"))
    # ⑩ C15b 的配对口径（与拍板① 同源）：基线单元不比内容，其余照旧比
    cases.append(("C15⑩（拍板①，C15b 配对口径）`rebuildable=False` ⇒ 不比内容；"
                  "`True`/`None` ⇒ 照旧比（None 是 fail-closed）",
                  (not c15b_should_compare(False)) and c15b_should_compare(True)
                  and c15b_should_compare(None),
                  f"False→{c15b_should_compare(False)} True→{c15b_should_compare(True)} "
                  f"None→{c15b_should_compare(None)}"))
    # ⑪ 开关可回滚：关掉它 ⇒ 立刻回到"一律比"（证明 ⑩ 不是写死的静默开关）
    global C15B_SKIP_BASELINE
    _keep = C15B_SKIP_BASELINE
    try:
        C15B_SKIP_BASELINE = False
        _off = c15b_should_compare(False) is True
    finally:
        C15B_SKIP_BASELINE = _keep
    cases.append(("C15⑪ 开关 `C15B_SKIP_BASELINE=False` ⇒ 立即回到「一律比」（可一键回滚，不是静默开关）",
                  _off, f"关掉后 False→{_off}；复原={C15B_SKIP_BASELINE}"))
    # ⑫ 拍板① 边界③ 的**报告侧**回归（2026-11-10）：轻档判词必须**点名** base_superset，
    #    不许把它静默计入"逐个对得上"。这条能变红：把 `_c15_base_split` 改成 return "" 就红。
    _b12 = [(("kline", "1d", "2026-10-06"), 525, 528, "")]
    _t12 = _c15_base_split(_b12)
    cases.append(("C15⑫（拍板①边界③）轻档判词必须**点名**「不可重建基线按 ⊇ 容忍」"
                  "（含事实层/账本行数与差），空桶时**必须一个字都不产生**（否则正常单元也会被写脏）",
                  ("容忍" in _t12 and "525" in _t12 and "528" in _t12 and "+3" in _t12
                   and _c15_base_split([]) == ""),
                  f"非空桶→{_t12[:70]}…；空桶→{_c15_base_split([])!r}"))
    # ⑬ 多组同时命中（2026-11-11 Lead 要求 + **DEF-20261104-09 验收②**）：点名**不许吞组**。
    #    ① 4 组命中 ⇒ **4 组全点名**（上限 8）。旧实现 `parts[:3]` 把第 4 组折进"另 1 组见
    #       完整台账"—— 而实测 `base_cnt` 恰好是 4 组（funding/long_short/open_interest/
    #       taker_ratio）⇒ 验收点名的 `taker_ratio/2026-10-12` 在判词里看不见。
    #    ② 9 组命中 ⇒ 点名 8 组 + **仍明示"另 1 组见完整台账"**（超上限时余量必须有计数，
    #       不许静默吞掉 —— 这条是①的负例化身：把上限改成"全点"或"吞掉余量"都必须红）。
    _b13 = [(("kline", "1d", "2026-10-06"), 525, 528, ""),
            (("kline", "5m", "2026-10-07"), 100, 120, ""),
            (("funding", "", "2026-10-08"), 3, 4, ""),
            (("open_interest", "", "2026-10-09"), 7, 9, ""),
            # 同组第二天（DEF-20261104-09 验收②）：多天组必须补**末日**一条行数，
            # 否则"点名 dataset/日/两侧行数"里的"日"对不上号（taker_ratio/2026-10-12 形态）。
            (("open_interest", "", "2026-10-10"), 8, 12, "")]
    _t13 = _c15_base_split(_b13)
    _b13b = [(("kline", f"{i}d", "2026-10-06"), 100 + i, 120 + i, "") for i in range(1, 10)]
    _t13b = _c15_base_split(_b13b)
    chk13 = ("共 4 组" in _t13
             and all(g in _t13 for g in ("kline|1d", "kline|5m", "funding|-", "open_interest|-"))
             and "另" not in _t13
             and "末日 2026-10-10" in _t13 and "事实层 8 vs 账本 12" in _t13
             and "共 9 组" in _t13b and "kline|8d" in _t13b
             and "kline|9d" not in _t13b and "另 1 组见完整台账" in _t13b)
    # ⑭ C3 退市感知（Lead 2026-11-11 ①）—— 三条边界，缺一条就必须退回判红。
    import datetime as _dtx
    _pos = delisting_explains_short("2026-10-05", _dtx.datetime(2026, 10, 5, 9, 0),
                                    _dtx.date(2026, 9, 1), _dtx.date(2026, 10, 5))
    cases.append(("C3⑭a 正例：`delivery_date=2026-10-05` 且数据覆盖到该日 ⇒ "
                  "「根数不足」由退市解释、**不算异常**（那 3 只 10-05 退市标的的形态）",
                  _pos is True, f"得到 {_pos}"))
    _negA = delisting_explains_short("2026-10-05", _dtx.datetime(2026, 10, 5, 9, 0),
                                     _dtx.date(2026, 9, 1), _dtx.date(2026, 9, 20))
    cases.append(("C3⑭b 负例A：有 `delivery_date` 但**数据没覆盖到退市日**（末根 09-20 < 退市日）"
                  " ⇒ **仍判异常**（退市只豁免『末段不足』，不豁免『中间断供』）",
                  _negA is False, f"得到 {_negA}"))
    _negB = delisting_explains_short("2026-10-05", None,
                                     _dtx.date(2026, 9, 1), _dtx.date(2026, 10, 5))
    cases.append(("C3⑭c 负例B：`delivery_date` 为空但根数不足 ⇒ **仍判异常**"
                  "（没有退市日就不许拿退市当理由）",
                  _negB is False, f"得到 {_negB}"))
    cases.append(("C15⑬ 多组同时命中 ⇒ 判词**不许吞组**：4 组 ⇒ 4 组全点名（上限 8，"
                  "旧 `parts[:3]` 会让第 4 组 `taker_ratio/2026-10-12` 看不见）；多天组 ⇒ "
                  "**补末日行数**（验收②的「日」对得上号）；9 组 ⇒ 点名 8 组 + 明示"
                  "「另 1 组见完整台账」（超上限余量必须有计数）",
                  chk13, f"共4组={'共 4 组' in _t13} 4组全点名="
                         f"{all(g in _t13 for g in ('kline|1d', 'kline|5m', 'funding|-', 'open_interest|-'))} "
                         f"无省略={'另' not in _t13} 末日={'末日 2026-10-10' in _t13} 9组截断="
                         f"{'共 9 组' in _t13b and 'kline|9d' not in _t13b and '另 1 组见完整台账' in _t13b}"))
    # ⑮ DEF-20261104-09：轻档（默认档）必须能看见"业务层与事实层已分叉"。
    #    负例化身 = 把 ② 的真行数换成传 `led`（退回"只比账本"）⇒ ⑮ 必须立刻变红（⑮b 反向证）。
    _MK = ("long_short", "", "2026-10-03")
    _meta15 = {_MK: 1000}
    _led15 = {_MK: 1000}          # 账本与事实层一致（原口径的假绿现场）
    _lake15 = {_MK: 999}          # 业务层真 count(*) 少 1 行
    _bl, _bc, _ls, _ok, _bsl, _bsc = c15_light_cmp(
        _meta15, _led15, _lake15, {_MK: True}, {_MK: ""})
    cases.append(("C15⑮ 轻档必须对「事实层 1,000 / 业务层 999」判红（账本一致也不行）"
                  "—— 这就是 DEF-20261104-09 的假绿现场",
                  _bl == [] and len(_bc) == 1 and _bc[0][0] == _MK and _bc[0][1] == 1000
                  and _bc[0][2] == 999,
                  f"bad_led={len(_bl)} bad_cnt={_bc}"))
    _bl2, _bc2, _ls2, _ok2, _bsl2, _bsc2 = c15_light_cmp(
        _meta15, _led15, _led15, {_MK: True}, {_MK: ""})
    cases.append(("C15⑮b 负例化身：把真行数对账**退回成比账本**（`lake5=led`）⇒ 同一单元**不红**"
                  "（证明⑮真能区分口径，不是恒红的死用例）",
                  _bl2 == [] and _bc2 == [], f"bad_led={len(_bl2)} bad_cnt={len(_bc2)}"))
    _MK2 = ("funding", "", "2026-09-29")
    _bl3, _bc3, _ls3, _ok3, _bsl3, _bsc3 = c15_light_cmp(
        {_MK2: 2859}, {_MK2: 2859}, {_MK2: 2842}, {_MK2: True}, {_MK2: ""})
    cases.append(("C15⑮c 反向也要红：**业务层比事实层少**（2,842 < 2,859）⇒ 判红并给两侧行数"
                  "（⊇ 容忍只对 `rebuildable=False` 的基线族生效，见拍板①边界②）",
                  len(_bc3) == 1 and _bc3[0][1] == 2859 and _bc3[0][2] == 2842,
                  f"bad_cnt={_bc3}"))
    _bl4, _bc4, _ls4, _ok4, _bsl4, _bsc4 = c15_light_cmp(
        {_MK2: 2859}, {_MK2: 2859}, {_MK2: 2868}, {_MK2: False}, {_MK2: "source_window_expired"})
    _t4 = _c15_base_split(_bsc4, side="业务层")
    cases.append(("C15⑮d 拍板①兼容：`rebuildable=False` + 台账 `source_window_expired` + 业务层更全"
                  " ⇒ 不判红、进 base_superset 桶（轻/硬两档共用同一纯函数，口径不可能漂）；"
                  "且**标签必须是「业务层」不是「账本」**（数字同一个、标签错会查错地方）",
                  _bc4 == [] and len(_bsl4) == 0 and len(_bsc4) == 1
                  and _bsc4[0][0] == _MK2 and "vs 业务层 2,868" in _t4
                  and "业务层 ⊇ 事实层" in _t4 and "账本" not in _t4,
                  f"bad_cnt={len(_bc4)} base_cnt={_bsc4} 片段={_t4[:96]}"))
    # ⑯ DEF-20261110-91（老板 2026-11-11 拍板 B）：符号级「不可再生」登记。
    #    正例 = 差值**恰好等于**登记符号在该日的业务层行数 ⇒ 豁免并点名；
    #    两条负例（差 8 ≠ 登记 9 / 查不到 = None）⇒ **仍判红**（证明它不是逃生门）。
    _S = ("funding", "", "2026-09-29")
    _sym = {("funding", ""): {"EOSUSDT": "", "FRONTUSDT": "", "MATICUSDT": ""}}
    _still, _ex = c15_symbol_exempt([(_S, 2859, 2868)], _sym, lambda k, d, s: 9)
    _txt = _c15_symbol_split(_ex)
    cases.append(("C15⑯（拍板 B）符号级登记：差值 9 == 登记符号当日行数 ⇒ 豁免、不判红，"
                  "且判词**逐符号点名**并写清「事实层 0 行 / 原始层 0 份 / 物理不可再生」",
                  _still == [] and len(_ex) == 1 and _ex[0][3] == 9
                  and "符号级不可再生" in _txt and "EOSUSDT" in _txt and "FRONTUSDT" in _txt
                  and "MATICUSDT" in _txt and "物理不可再生" in _txt,
                  f"still={len(_still)} exempt={len(_ex)} 片段={_txt[:80]}…"))
    _still2, _ex2 = c15_symbol_exempt([(_S, 2859, 2868)], _sym, lambda k, d, s: 8)
    cases.append(("C15⑯b 负例：差 9 但登记符号当日只有 8 行 ⇒ **仍判红**（不是「差一点也算」）",
                  len(_still2) == 1 and _ex2 == [],
                  f"still={len(_still2)} exempt={len(_ex2)}"))
    _still3, _ex3 = c15_symbol_exempt([(_S, 2859, 2868)], _sym, lambda k, d, s: None)
    cases.append(("C15⑯c 负例：符号行数**查不到**（None）⇒ **仍判红**（fail-closed，不许当豁免）",
                  len(_still3) == 1 and _ex3 == [],
                  f"still={len(_still3)} exempt={len(_ex3)}"))
    _still4, _ex4 = c15_symbol_exempt([(("kline", "1m", "2026-09-29"), 100, 999)], _sym,
                                      lambda k, d, s: 9)
    cases.append(("C15⑯d 负例：登记只管 funding ⇒ 别的表分叉**不受影响**（仍红）",
                  len(_still4) == 1 and _ex4 == [],
                  f"still={len(_still4)} exempt={len(_ex4)}"))
    # ⑰ 2026-11-18（DEF-20261118-06 现场）：判词渲染必须容 `None`（业务层该日**无行**）。
    #    原实现 `f"{l:,}"` 撞 None ⇒ TypeError ⇒ 整个 C15 没跑完（FAIL），
    #    真正的分叉条数一个字都看不到。负例化身：把 `_c15_side` 改回 `f"{v:,}"` ⇒ 本项红。
    _s17a, _s17b, _s17c = _c15_side(None), _c15_side(0), _c15_side(12345)
    cases.append(("C15⑰ 判词渲染容 `None`：None⇒『无行』/ 0⇒『0』/ 12345⇒『12,345』"
                  "（原 `f\"{l:,}\"` 会 TypeError 把整项判成 FAIL）",
                  _s17a == "无行" and _s17b == "0" and _s17c == "12,345",
                  f"{_s17a!r}/{_s17b!r}/{_s17c!r}"))
    # ⑱ 2026-11-30（DEF-20261110-05）：并发②→③窗口的**可读/可审计**回归。
    #    判定仍 FAIL（本单不许放宽）；变的是 extra.bad 全量 + 判词指向真因。
    _now18 = datetime(2026, 11, 30, 14, 0, 0)
    _gen18 = {("kline", "1d", "2024-05-01"): "2026-11-30 13:59:30",
              ("kline", "1d", "2024-05-02"): "2026-10-31 13:00:00"}
    _rows18, _if18 = c15_bad_rows([(("kline", "1d", "2024-05-01"), 266, 194)],
                                  [(("kline", "1d", "2024-05-02"), 100, 120)],
                                  _gen18, now=_now18)
    _txt18 = c15_bad_text(_rows18, _if18)
    _txt18p, _ex18 = c15_fail_payload([(("kline", "1d", "2024-05-01"), 266, 194)],
                                      [], _gen18, now=_now18)
    cases.append(("C15⑱a 夹具（内存 dict）：事实层 266 / 账本 194 / generated_at=now ⇒ "
                  "仍**全量**列出（2 条不裁）、判词含「回填/重建进行中」、"
                  "`--json.extra.bad` 逐条可读且含 meta_generated_at（判定侧不放宽）",
                  len(_rows18) == 2 and _if18 == 1 and "进行中" in _txt18
                  and "266" in _txt18 and "194" in _txt18
                  and all(k in _rows18[0] for k in ("dataset", "freq", "day", "fact_rows",
                                                    "ledger_rows", "meta_generated_at"))
                  and _ex18["bad_total"] == 1 and len(_ex18["bad"]) == 1
                  and _ex18["bad"][0]["meta_generated_at"] == "2026-11-30 13:59:30"
                  and _ex18["bad"][0]["ledger_rows"] == 194 and "进行中" in _txt18p
                  and "status" not in _ex18,
                  f"rows={len(_rows18)} inflight={_if18} extra={_ex18['bad'][0]}"))
    _gen18b = {("kline", "1d", "2024-05-01"): "2026-10-31 13:00:00"}
    _rows18b, _if18b = c15_bad_rows([(("kline", "1d", "2024-05-01"), 266, 194)],
                                    [], _gen18b, now=_now18)
    _txt18b = c15_bad_text(_rows18b, _if18b)
    cases.append(("C15⑱b 负例：generated_at 改 30 天前 ⇒ **不含**「进行中」（防把常红洗成噪声），"
                  "但仍判红（rows 仍 1 条、状态由调用方按 bad 非空决定）",
                  len(_rows18b) == 1 and _if18b == 0 and "进行中" not in _txt18b,
                  f"rows={len(_rows18b)} inflight={_if18b}"))
    _bl18 = [(("funding", "", f"2026-10-{i:02d}"), 10 + i, 11 + i) for i in range(1, 18)]
    _rows18c, _if18c = c15_bad_rows(_bl18, [], {}, now=_now18)
    _txt18c = c15_bad_text(_rows18c, _if18c)
    cases.append(("C15⑱c 全量 ≠ 4 例：17 个账本分叉单元 ⇒ extra.bad 17 条、判词明写「全量 17」，"
                  "人读档最多 20 条（超限明示余量）",
                  len(_rows18c) == 17 and "全量 17" in _txt18c and "另" not in _txt18c,
                  f"rows={len(_rows18c)} txt={_txt18c[:60]}…"))
    return cases


def c15_fact_vs_lake(con, rep: Report, full: bool) -> None:
    meta = _fact_meta_rows()
    if not meta:
        rep.add("C15", "事实层↔业务层逐日对账", "SKIP",
                f"事实层 `_meta.json` 一个都读不到（{FACT_CRYPTO}）⇒ 本判据无对象（缺事实层≠通过）")
        return
    flags = _fact_meta_flags()
    confs = _day_source_conflicts()
    if not full:
        led = {}
        for ds, freq, d, n in con.execute(
                "SELECT dataset, freq, CAST(trade_date AS DATE), rows FROM import_log "
                "WHERE granularity='unit' AND status='ok'").fetchall():
            led[(ds, freq or "", str(d))] = int(n)
        lake5 = _lake_day_counts(con, include_kline=False)
        _deltas = _allowed_deltas()
        bad_led, bad_cnt, lossy, _ok, base_led, base_cnt = c15_light_cmp(
            meta, led, lake5, flags, confs, _deltas)
        # ★ 2026-11-11（DEF-20261110-91）：符号级「不可再生」登记的归属（老板拍板 B：
        #    登记不删数据）。只对**库实分叉**（bad_cnt）生效 —— 账本分叉（bad_led）与符号无关。
        _symcon = _symbol_conflicts()
        if _symcon and bad_cnt:
            bad_cnt, _symex = c15_symbol_exempt(
                bad_cnt, _symcon,
                lambda key, day, syms: _symbol_exempt_rows(con, key, day, syms))
        else:
            _symex = []
        _symsp = _c15_symbol_split(_symex)
        # ★ 2026-11-10（Lead 授权）：**轻档也必须点名 `base_superset`** —— 拍板① 边界③ 明写
        #    "命中后进 `base_superset` 桶并在判词里逐类点名条数，**不许静默计入通过**"，
        #    而原轻档把第 4 个返回值丢成 `_base` ⇒ 26 个单元被静默算进"逐个对得上"（实测失真）。
        #    ⚠️ 只补报告：`c15_classify()` 的判定逻辑一个字没动。
        # ⚠️ 2026-11-11：两路 base 桶**各带各的标签**（账本 / 业务层）—— 合并渲染会给
        #    业务层行数贴上"账本"标签（同一个数字，查错地方）。
        _sp = _c15_base_split(base_led, side="账本") + _c15_base_split(base_cnt, side="业务层")
        _nbase = len({*(k for k, *_ in base_led), *(k for k, *_ in base_cnt)})
        _n5 = sum(1 for k in meta if k[0] in C15_LIGHT_DATASETS)
        if bad_led or bad_cnt:
            # ★ 2026-11-30（DEF-20261110-05）：全量清单 + 「回填进行中」判词。
            #   **判定口径一个字不动**（仍 FAIL）；只让 --json 能逐条审计、判词指向真因
            #   （事实层已写 / 账本+业务层未写的 ②→③ 窗口，别照旧建议去抢写）。
            _bad_txt, _bad_extra = c15_fail_payload(bad_led, bad_cnt, _fact_meta_generated())
            seg = []
            if bad_led:
                ex = "; ".join(f"{k[0]}/{k[1] or '-'}/{k[2]}: 事实层 {m:,} vs 账本 {l}"
                               for k, m, l in bad_led[:3])
                seg.append(f"**{len(bad_led):,} 个单元账本分叉**（事实层 _meta.rows ≠ "
                           f"import_log unit.rows）：{ex}")
            if bad_cnt:
                # 🔴 2026-11-11（DEF-20261104-09 验收②）：原实现 `bad_cnt[:4]` 只印前 4 条，
                #    而实测 16 条**全是 `funding`**（每个 +9 行）⇒ 同批被验收点名的
                #    `taker_ratio/2026-10-12` 之类**在判词里完全看不见**（数字对、可读性不达标）。
                #    改成**按数据集分组点名**：每个数据集至少 2 个单元 + 同数据集余量计数，
                #    保证"任何一张表分叉都点名"。⚠️ 判定逻辑（`c15_classify`）一字未动。
                _per_ds: dict = {}
                for _k, _m, _l in bad_cnt:
                    _per_ds.setdefault(_k[0], []).append((_k, _m, _l))
                _parts_bad = []
                for _ds, _items in sorted(_per_ds.items()):
                    _items.sort(key=lambda x: x[0][2])
                    _shown = _items[:2]
                    _ex = "; ".join(
                        f"{k[0]}/{k[1] or '-'}/{k[2]}: 事实层 {m:,} vs 业务层 {_c15_side(l)}"
                        f"（差 {0 if l is None else l - m:+d}）" for k, m, l in _shown)
                    _more = (f"（同数据集另 {len(_items) - len(_shown)} 个单元）"
                             if len(_items) > len(_shown) else "")
                    _parts_bad.append(_ex + _more)
                seg.append(f"**{len(bad_cnt):,} 个单元库实分叉**（{len(C15_LIGHT_DATASETS)} 张无档位表"
                           f"业务层真 count(*) ≠ 事实层 _meta.rows；按 {len(_per_ds)} 个数据集点名）："
                           + "；".join(_parts_bad))
            seg.append(_bad_txt)
            rep.add("C15", "事实层↔业务层逐日对账（**轻档**：账本 + 真 count(*)）", "FAIL",
                    "；".join(seg) + _sp + _symsp, extra=_bad_extra)
        elif lossy:
            ex = "; ".join(f"{k[0]}/{k[1] or '-'}/{k[2]}: 事实层 {m:,} vs 账本 {_c15_side(l)}（{w}）"
                           for k, m, l, w in lossy[:3])
            rep.add("C15", "事实层↔业务层逐日对账（**轻档**：账本 + 真 count(*)）", "WARN",
                    f"{len(meta):,} 个单元中 **{len(lossy):,} 个是已登记的有损基线**"
                    f"（`_meta.rebuildable=false` + 台账 `source_skipped/raw_fuller/raw_only` ⇒ "
                    f"业务层比事实层更全，**重跑修不回来**、不是账本分叉）：{ex}{_sp}{_symsp}；"
                    f"⚠️ `kline` 的真行数仍需 `--full`")
        else:
            rep.add("C15", "事实层↔业务层逐日对账（**轻档**：账本 + 真 count(*)）", "PASS",
                    f"{len(meta) - _nbase - len(_symex):,} 个单元逐个对得上"
                    f"（事实层 _meta.rows == import_log unit.rows == "
                    f"业务层真 count(*)，后者仅核 {_n5:,} 个 {len(C15_LIGHT_DATASETS)} 张无档位表单元）"
                    f"{_sp}{_symsp}；⚠️ `kline` 的真行数仍需 `--full`（9.5 亿行、GROUP BY 12.2s）")
        return
    lake = _lake_day_counts(con)
    bad, lossy, ok_allowed, base_sup = c15_classify(meta, lake, flags, confs,
                                                    deltas=_allowed_deltas())
    # ★ 2026-11-11（DEF-20261110-91）：符号级「不可再生」登记（老板拍板 B）—— 硬档同款归属。
    _symcon = _symbol_conflicts()
    if _symcon and bad:
        bad, _symex = c15_symbol_exempt(
            bad, _symcon, lambda key, day, syms: _symbol_exempt_rows(con, key, day, syms))
    else:
        _symex = []
    _symsp = _c15_symbol_split(_symex)
    # ★ 判词必须让读的人**一眼看出两类单元是分开判的**（Lead 拍板① 明令）
    _split = ""
    if base_sup:
        _bk = {}
        for _k, _f, _l, _ck in base_sup:
            _bk[_ck or "(账本无差异条目)"] = _bk.get(_ck or "(账本无差异条目)", 0) + 1
        _split = (f"；**另有 {len(base_sup):,} 个「不可重建基线」单元按 `业务层 ⊇ 事实层` 判通过**"
                  f"（不按 `==` 判 —— 它们的事实层是冻结旧库导出的存量基线，旧库冻结后 v2 又经多轮"
                  f"补数变得更全；按台账归类：" +
                  "、".join(f"{k} {v}" for k, v in sorted(_bk.items())) + "）")
    if bad:
        ex = "; ".join(f"{k[0]}/{k[1] or '-'}/{k[2]}: 事实层 {f:,} vs 业务层 {l}（差 {0 if l is None else l - f:+d}）"
                       for k, f, l in bad[:4])
        rep.add("C15", "事实层↔业务层逐日对账（**硬档 --full**：真 count(*)）", "FAIL",
                f"**{len(bad):,} 个单元**对不上（`rebuildable=True` ⇒ 严格要求 `==`；"
                f"既非相等、也不在允许差异台账内）；例：{ex}{_split}{_symsp}")
    else:
        _ls = f"；另有 {len(lossy):,} 个已登记有损基线单元（WARN，见轻档）" if lossy else ""
        rep.add("C15", "事实层↔业务层逐日对账（**硬档 --full**：真 count(*)）", "PASS",
                f"{len(meta):,} 个单元：逐日 count(*) 全对上"
                f"（`rebuildable=True` 严格相等 {ok_allowed:,}{_ls}）{_split}{_symsp}")



# ---------------------------------------------------------------- C15b 事实层↔业务层内容一致
#
# 🔴 2026-10-29（lead 批准）：**C15 是数量判据，抓不到「行数不变、内容被换」**。
#    实测反例：`funding` 10-18/19/20 被 dev-fact 从 raw 版换成 lake_baseline 版，
#    行数 **8,556 → 8,556 恰好相同** ⇒ 纯口径与 C15 全绿，`--verify`（v2↔旧库）也绿。
#    ⇒ 需要一条**内容**判据：同一 (dataset,freq,day) 在**事实层**与**业务层**各算一次
#      **顺序无关的整数摘要**，不等即红。
#
# 摘要式（**必须顺序无关**：并行求和顺序不定会让 `sum(double)` 抖动 ⇒ 假阳性，见 `内容指纹.py` 的实测）：
#     count(*) 与每个数值列 `sum(CAST(round(col*1e4) AS BIGINT))`、`min`、`max`（同样 round 后取整）。
#   金额/价格先转整数再求和 ⇒ 与线程数无关。列清单**从业务层 DESCRIBE 动态取**（事实层与业务层契约同列），
#   这样新增列不会静默漏掉（漏列 = 判据失明，而失明的判据比没有更危险）。
#
# 窗口：近 `C15B_DAYS` 天（缺省 30）。**窗口必须显式打印**，别让人以为全库都验过了。
C15B_DAYS = 30
#: ★ **2026-11-10（与 C15 拍板① 同源）：`rebuildable=False` 的单元不参与 C15b 的**内容**比对。**
#:
#: 理由与 C15 的「⊇」完全同源：这类单元的事实层是**冻结旧库的快照**（内容必为业务层的一个子集），
#: 拿"顺序无关摘要"去要求它与业务层**逐值相等**是同一类范畴错误 —— 而且**永远修不掉**
#: （源侧 30 天墙已过、raw 侧从来没有那些字节）。实测：C15 转绿后 C15b 剩下 7 个红单元
#: **全部**是 `rebuildable=False`（`open_interest` 10-11 · `long_short` 10-11/12/13/14 ·
#: `taker_ratio` 10-11/12），与 C15 的 26 个基线单元同族。
#:
#: 🔴 **边界三条**（与 C15 同款，缺一条就变放水）：
#:   ① 只对 `_meta.rebuildable is False` 生效；`True`（有原始字节）与 `None`（读不到）**照旧严格比对**；
#:   ② 不参与比对的单元**必须逐类点名计数**写进判词，不许静默；
#:   ③ 开关是一个常量（`C15B_SKIP_BASELINE`），关掉即恢复旧口径 ⇒ 可一键回滚。
C15B_SKIP_BASELINE = True


def c15b_should_compare(rebuildable) -> bool:
    """**纯函数**（`--selftest` 覆盖）：该单元是否要参与 C15b 的**内容**比对。

    `False`（显式标了不可重建）⇒ 不比对（见 `C15B_SKIP_BASELINE` 的三条边界）；
    `True` / `None`（读不到 = fail-closed）⇒ **照旧比对**。
    """
    return not (C15B_SKIP_BASELINE and rebuildable is False)
_CONTENT_SKIP = {"symbol", "freq", "period", "kind", "ts", "funding_time", "trade_date",
                 "src", "rebuildable", "is_gap", "src_diff"}


def _content_cols(con, table: str) -> list:
    """该表的数值列（用于内容摘要）。从 DESCRIBE 动态取 ⇒ 新增列自动纳入。"""
    out = []
    for name, typ, *_ in con.execute(f"DESCRIBE {table}").fetchall():
        if name in _CONTENT_SKIP:
            continue
        t = str(typ).upper()
        if any(k in t for k in ("DOUBLE", "FLOAT", "INT", "DECIMAL", "BIGINT", "HUGEINT")):
            out.append(name)
    return out


def content_digest(agg: tuple) -> str:
    """把聚合元组折成 16 位摘要（顺序无关：调用方保证聚合本身与顺序无关）。"""
    s = "|".join("%d" % int(round(x or 0)) for x in agg)
    return hashlib.sha1(s.encode("utf-8")).hexdigest()[:16]


def _agg_sql(cols: list, src: str) -> str:
    """构造 `count + 每列 sum/min/max` 的聚合 SELECT（整数化，防浮点求和抖动）。"""
    parts = ["count(*)"]
    for c in cols:
        parts += [f"sum(CAST(round(CAST({c} AS DOUBLE) * 10000) AS BIGINT))",
                  f"min(CAST(round(CAST({c} AS DOUBLE) * 10000) AS BIGINT))",
                  f"max(CAST(round(CAST({c} AS DOUBLE) * 10000) AS BIGINT))"]
    return f"SELECT {', '.join(parts)} FROM {src}"


def _fact_unit_file(dataset: str, freq: str, day: str):
    """事实层单元 parquet 路径（目录契约见 `加密事实层.py`：kline 带档、其余不带）。"""
    base = FACT_CRYPTO / dataset
    if freq:
        base = base / freq
    p = base / day[:7] / f"{day}.parquet"
    return p if p.is_file() else None


def c15b_content(con, rep: Report, *, days: int = C15B_DAYS) -> None:
    """C15b：事实层 ↔ 业务层 **内容** 一致（逐 (dataset,freq,day)）。"""
    import datetime as _dt
    since = (_dt.date.today() - _dt.timedelta(days=days)).isoformat()
    meta = _fact_meta_rows()
    flags = _fact_meta_flags()          # ★ 2026-11-10：区分"有原始字节"与"存量基线"
    bad, checked, skipped_base = [], 0, []
    for ds in ("kline", "funding", "open_interest", "long_short", "taker_ratio", "metrics_5m"):
        cols = _content_cols(con, ds)
        if not cols:
            continue
        freqs = sorted({(k[1] or "") for k in meta if k[0] == ds})
        for fr in sorted(set(freqs)):
            ts = "funding_time" if ds == "funding" else "ts"
            where_extra = " AND freq=?" if fr else ""
            for day in sorted({k[2] for k in meta if k[0] == ds and (k[1] or "") == fr and k[2] >= since}):
                fp = _fact_unit_file(ds, fr, day)
                if fp is None or not fp.is_file():
                    continue
                try:
                    f_agg = con.execute(_agg_sql(cols, f"read_parquet('{fp.as_posix()}')")).fetchone()
                    params = [day] + ([fr] if fr else [])
                    l_agg = con.execute(
                        _agg_sql(cols, f"{ds} WHERE CAST({ts} AS DATE)=CAST(? AS DATE){where_extra}"),
                        params).fetchone()
                except Exception as exc:                       # noqa: BLE001
                    bad.append((ds, fr, day, "查不动", str(exc)[:60], ""))
                    continue
                checked += 1
                if f_agg != l_agg:
                    # ★ 2026-11-10（与 C15 ⊆/⊇ 同源）：不可重建基线单元不参与**内容**比对
                    if not c15b_should_compare(flags.get((ds, fr, day))):
                        skipped_base.append(f"{ds}/{fr or '-'}/{day}")
                        continue
                    fd = content_digest(f_agg)
                    ld = content_digest(l_agg)
                    # 首个差异列（点名用）
                    diff = ""
                    if f_agg and l_agg and int(f_agg[0]) == int(l_agg[0]):
                        for i, c in enumerate(cols):
                            if f_agg[1 + 3 * i:4 + 3 * i] != l_agg[1 + 3 * i:4 + 3 * i]:
                                diff = f"列 {c}"
                                break
                    if fd != ld:
                        bad.append((ds, fr, day, fd, ld, diff or "行数不同"))
    _sb = ""
    if skipped_base:
        _sb = (f"；**另有 {len(skipped_base):,} 个「不可重建基线」单元不参与内容比对**"
               f"（`rebuildable=False`：事实层是冻结旧库的快照，内容必为业务层子集，"
               f"要求逐值相等属范畴错误，且源侧 30 天墙已过 ⇒ 永远修不掉。"
               f"开关 `C15B_SKIP_BASELINE`）：{skipped_base[:5]}")
    if checked == 0:
        rep.add("C15b", "事实层↔业务层内容一致", "SKIP",
                f"窗口近 {days} 天里没有可比单元（**不是通过**）{_sb}")
        return
    if bad:
        ex = "; ".join(f"{ds}/{fr or '-'}/{day}: 事实层 {fd} vs 业务层 {ld}（{why}）"
                       for ds, fr, day, fd, ld, why in bad[:4])
        rep.add("C15b", f"事实层↔业务层内容一致（窗口近 {days} 天）", "FAIL",
                f"**{len(bad):,} 个单元内容不一致**（行数可能相同 —— 这正是数量判据抓不到的形态）；"
                f"已验 {checked:,} 个单元；例：{ex}；修：`加密重建.py --load-day <该日>` 重做{_sb}")
    else:
        rep.add("C15b", f"事实层↔业务层内容一致（窗口近 {days} 天）", "PASS",
                f"{checked:,} 个单元逐日内容摘要全一致（顺序无关整数摘要；"
                f"**窗口 = 近 {days} 天，不是全库**）。⚠️ 语义边界（lead 2026-10-29 要求写死）："
                f"**本判据只证明「此刻没有内容漂移」，不证明「过去没被改写过」** —— "
                f"要追历史只能看 `内容指纹.py` 的基线链（它是唯一记录历史摘要的地方）{_sb}")


# ---------------------------------------------------------------- C16 逐日逐档标的覆盖率
#
# 🔴 2026-10-29（DEF-20261029-05，运维复查）：**C1~C15b 全都看不出"某天只覆盖了 60% 标的"**。
#    实测（v2）：10-27 的 1m 只有 292/522、1h 333/522；10-23 的 1h/4h/8h 只有 11/8/4；
#    统计族 10-23 `open_interest` 98/525。而既有判据全绿：
#      · C7/C12a 看**末根 bar 时间戳**（水位），几十只缺标的也能"新鲜"；
#      · C3 看「整天缺失·从未尝试」的**存量条数**（13,055 已 accepted，且口径让它持平）；
#      · C15/C15b 比**两层一致**——两边一起缺时天然全绿（一致地缺 = 假绿）。
#    ⇒ 必须有一条判据直接问："这一天、这一档，究竟有多少只标的？"
#
# 口径（写死，别改）：
#   · **参考基数 = `symbol_meta` 里 `status='TRADING'` 的标的数**（2026-11-10 修正，见下）；
#   · **逐 (dataset, freq, day)** 数 `distinct symbol`，day ∈ 近 `C16_DAYS` 天且 **< UTC 今天**
#     （当天永远不完整 ⇒ 判它没有意义，也会制造噪音）；
#   · 任一 (档,日) 低于 `C16_MIN_RATIO` ⇒ 红（**宽限期内先 WARN**，见 `C16_GRACE_UNTIL`）。
#   · 统计族（funding/open_interest/long_short/taker_ratio）**同等对待** —— 它们有 30 天墙，
#     漏一天就永久不可再生，比 kline 更急。
#
# 🔴 **2026-11-10：分母改成「可交易标的」**（lead 追加，期限 2026-11-12；B10 之后必改，否则转 FAIL）：
#   B10 给 `symbol_meta` 加了 `status` / `delivery_date` 并登记退市标的 ⇒ 行数 529 → **658**
#   （实测现库 522 TRADING + 136 SETTLING + 31 DELISTED_ARCHIVED = 689）。
#   旧口径 `count(*) FROM symbol_meta` 隐含"symbol_meta = 可交易集"，现在退市标的也在表里 ⇒
#   分母 522 → 658 而实际有 bar 的仍 522 ⇒ 79% < 90% ⇒ 宽限期(2026-11-12)后**每天 FAIL**。
#   ⚠️ 这是**判据适用范围修正，不是放宽**：退市/已交割标的**本来就不该被要求有近 7 天的 bar**，
#      分母必须是"真正该有数据的集合"。分子（`count(DISTINCT symbol)`）**没动** —— 实测近 8 天
#      **没有任何非 TRADING 标的留下 bar**（7 个 (数据集×档) 全是 0），故今天不存在"退市标的的旧
#      bar 把分子撑高、掩盖真缺口"的形态；若将来出现，那要另开一条（分子按 status 过滤）——
#      已在 docs 登记为**已知残差**。
C16_DAYS = 7
C16_MIN_RATIO = 0.90
#: 宽限期（IMP-20261029-13 的做法：新判据先 WARN 两周，免得一上线就把门禁打红到没人看）。
#: 到期后同一条件转 **FAIL**。改这个日期 = 推迟一条判据生效，要有理由。
C16_GRACE_UNTIL = "2026-11-12"
#: **待补口径**（DEF-20261120-09 / -12 统一，lead 2026-11-20 批）：某 (档,日) **整天 0 只**、
#: 且该日距今 ≤ 这个天数 ⇒ 记 WARN「待补」（源侧尚未发布/正在补），超过这个天数仍 0 只 ⇒ FAIL。
#: 为什么需要它：`metrics_5m` 是**日粒度归档**，Vision 发布滞后 1~2 天（`TAIL_LAG_DAYS=2`），
#: 昨天整天没有不是缺陷；但「一周前整天没有」一定是缺陷。两件事不能共用一个红。
C16_PENDING_DAYS = 3

#: C16 逐日逐档覆盖率的 **(数据集, freq, ts 列)** 全清单 —— 12 个原始档 + 4 个统计族 + `metrics_5m`。
#: 🔴 提成模块级常量（2026-11-20，DEF-20261120-12 收口）：原先它在函数体里内联，自检**没法做
#:    "把 `metrics_5m` 拿掉 ⇒ 同一夹具变 PASS" 的反向控制。现在 spec 是可注入的：
#:    生产只走缺省值，自检/红例用 `spec=` 传变体 —— 判据内容仍然只有这一份。
C16_SPEC: tuple[tuple[str, str, str], ...] = (
    ("kline", "1m", "ts"), ("kline", "5m", "ts"), ("kline", "15m", "ts"),
    ("kline", "30m", "ts"), ("kline", "1h", "ts"), ("kline", "4h", "ts"),
    ("kline", "8h", "ts"), ("kline", "1d", "ts"),
    ("funding", "", "funding_time"), ("open_interest", "", "ts"),
    ("long_short", "", "ts"), ("taker_ratio", "", "ts"),
    # 🔴 DEF-20261120-12（lead 2026-11-20 批，**变严**）：`metrics_5m` 必须进 spec。
    #    此前 12 个 (数据集×档) 里没有它 ⇒ 该表**整天缺失判据看不见**
    #    （2026-11-19 实测：事实层与湖都没有，C16 却 PASS 84/84）。
    #    分母/阈值**一个字没动**（仍是 TRADING 基数 × 90% × 近 7 天）。
    ("metrics_5m", "", "ts"),
)


def c16_day_coverage(con, rep: Report, *, days: int = C16_DAYS,
                     min_ratio: float = C16_MIN_RATIO,
                     grace_until: str = C16_GRACE_UNTIL,
                     spec: tuple | list | None = None) -> None:
    """C16：**逐日逐档标的覆盖率**（近 N 天，含统计族）。

    🔴 分母口径（2026-11-10 起）= `symbol_meta` 里 **`status='TRADING'`** 的标的数：
    B10 登记退市标的之后，全表行数（689）已经不是"该有数据的集合"。详见上方长注释。
    ⚠️ 旧库/夹具没有 `status` 列 ⇒ 退回全表，**并把这件事写进 detail**（不许静默换口径）。
    """
    import datetime as _d16
    try:
        ref = int(con.execute(
            "SELECT count(*) FROM symbol_meta WHERE status='TRADING'").fetchone()[0] or 0)
        _base_txt = f"参考基数 = 可交易标的 {ref} 只（status='TRADING'）"
    except Exception:                                         # noqa: BLE001
        # 没有 status 列（旧库 / 内存夹具）⇒ 退回旧口径，但**显式标注**（可见的降级，不是静默）。
        try:
            ref = int(con.execute("SELECT count(*) FROM symbol_meta").fetchone()[0] or 0)
            _base_txt = (f"参考基数 = {ref} 只（⚠️ 全表：本库 `symbol_meta` **无 status 列** ⇒ "
                         f"退回旧口径；B10 落库后自动按 TRADING 计）")
        except Exception as exc:                              # noqa: BLE001
            rep.add("C16", "逐日逐档标的覆盖率", "SKIP",
                    f"读不到 symbol_meta（{type(exc).__name__}）—— 参考基数取不到，判据不成立")
            return
    if ref <= 0:
        rep.add("C16", "逐日逐档标的覆盖率", "SKIP",
                "symbol_meta 里该口径的标的数为 0（status='TRADING' 或全表）⇒ 参考基数 0，"
                "判据不成立")
        return
    today = _d16.datetime.now(_d16.timezone.utc).date()
    win = [(today - _d16.timedelta(days=i)).isoformat() for i in range(1, days + 1)]
    # (dataset, freq, ts 列)；统计族 freq 记 ''（与 day_source 口径一致）
    # 清单 = 模块级 `C16_SPEC`（自检/红例可注入变体；生产只用缺省值）。
    spec = list(C16_SPEC if spec is None else spec)
    bad, checked = [], 0
    for ds, fq, ts in spec:
        where_f = " AND freq=?" if fq else ""
        for d in win:
            params = [d] + ([fq] if fq else [])
            try:
                n = int(con.execute(
                    f"SELECT count(DISTINCT symbol) FROM {ds} "
                    f"WHERE CAST({ts} AS DATE)=CAST(? AS DATE){where_f}", params).fetchone()[0] or 0)
            except Exception as exc:                          # noqa: BLE001
                bad.append((ds, fq, d, -1, f"查不动:{type(exc).__name__}"))
                continue
            checked += 1
            if n < min_ratio * ref:
                bad.append((ds, fq, d, n, ""))
    if checked == 0:
        rep.add("C16", "逐日逐档标的覆盖率", "SKIP", "窗口内没有可查的 (档,日) —— 不是通过")
        return
    severe = [b for b in bad if b[3] < 0]
    low = sorted([b for b in bad if b[3] >= 0], key=lambda b: b[3])
    # 待补 vs 真缺（DEF-20261120-09 / -12 统一口径，lead 2026-11-20 批）：
    #   · **整天 0 只**且该日距今 ≤ `C16_PENDING_DAYS` ⇒ 待补（源侧发布滞后/补数在飞）⇒ WARN；
    #   · 其余（少数行、或更早的整天缺）⇒ 真缺 ⇒ 宽限期外 FAIL。
    # ⚠️ 只有"0 只"才可能进待补：`kline/1h` 只到一半这种半成品永远算真缺，
    #    否则"补数正在跑"会变成万能挡箭牌。待补天数 > `C16_PENDING_DAYS` 也并回真缺。
    _pending, _real = [], []
    for b in low:
        try:
            _age = (today - _d16.date.fromisoformat(str(b[2])[:10])).days
        except ValueError:
            _age = 999
        if b[3] == 0 and _age <= C16_PENDING_DAYS:
            _pending.append(b)
        else:
            _real.append(b)
    if len({b[2] for b in _pending}) > C16_PENDING_DAYS:
        _real.extend(_pending)
        _pending = []
    detail_core = (_base_txt + f"｜窗口近 {days} 天（不含 UTC 今天）｜"
                   f"阈值 {min_ratio:.0%}｜已查 {checked} 个 (数据集×档,日)")
    _pend_txt = ("" if not _pending else
                 f"；**待补**（整天 0 只且距今 ≤{C16_PENDING_DAYS} 天 ⇒ 按 DEF-20261120-09 记 WARN）："
                 + "; ".join(f"{ds}{('/' + fq) if fq else ''} {d}"
                             for ds, fq, d, _n, _w in sorted(_pending)[:6]))
    if not bad:
        rep.add("C16", f"逐日逐档标的覆盖率（近 {days} 天）", "PASS",
                detail_core + f"；**全部达标**（最低 {min(b[3] for b in low) if low else ref} 只）")
        return
    if not _real and not severe:
        # 只有"近几天整天缺"⇒ 待补：记 WARN 不记 FAIL（≤3 天 WARN、>3 天 FAIL）
        # ⚠️ 必须带 `and not severe`：查询失败（`n<0`）是**判据看不见**，绝不能降级成 WARN。
        rep.add("C16", f"逐日逐档标的覆盖率（近 {days} 天）", "WARN",
                f"**{len(_pending)} 个 (数据集×档,日) 待补**（>{C16_PENDING_DAYS} 天未补即转 FAIL）；"
                + detail_core + _pend_txt
                + "；修：`加密归档源.py --datasets <档> --start/--end <日> --tail-lag 0 --json` → "
                  "`加密事实层.py --from-raw --datasets <表> --date <日>` → `加密重建.py --load-day <日>`。")
        return
    ex = "; ".join(f"{ds}{('/' + fq) if fq else ''} {d}: {n} 只 = {100.0 * n / ref:.0f}%"
                   for ds, fq, d, n, why in _real[:5])
    if severe:
        ex += "; " + "; ".join(f"{ds}{('/' + fq) if fq else ''} {d}: {why}" for ds, fq, d, _, why in severe[:2])
    overdue = today.isoformat() >= grace_until
    status = "FAIL" if overdue else "WARN"
    rep.add("C16", f"逐日逐档标的覆盖率（近 {days} 天）", status,
            f"**{len(_real)} 个 (数据集×档,日) 低于 {min_ratio:.0%}**；{detail_core}；例：{ex}"
            + _pend_txt + "；"
            f"修：① 先把原始层该日该档取全（`加密日更.py --raw-only --freqs <档> --start/--end`）；"
            f"② 再 `加密事实层.py --from-raw --date <日>` 强制重做该单元（**注意上界预筛会用不完整元数据低估**）；"
            f"③ 最后 `加密重建.py --load-day <日>` 重载。"
            f"根因与优先级见 `工作区\\缺陷单\\20261029-05\\缺陷单.md`。"
            f"⚠️ 语义边界：本判据只证明「近 {days} 天够不够全」，**不证明历史够全**；"
            f"统计族源侧只留 ~30 天 ⇒ 过期不可再生。"
            + ("" if overdue else f"（宽限期内先 WARN，{grace_until} 起转 FAIL）"))


# ---------------------------------------------------------------- C17 magic 目标 ↔ 持仓
#
# 🔴 2026-11-01（DEF-20261031-09 acceptance ①，规格 = `工作区\缺陷单清理_20261101\C2\C4b_规格交接.md`）：
#    **「策略说了什么」 vs 「台账里还有什么」** 的**两侧独立**比对 —— 抓「该平没平 / 超寿命仍持」。
#    为什么必须单列（缺陷单 §1 实测）：`apps\live_crypto\selfcheck.py` 的 C4「无卡仓」只读
#    `intraday_positions`，而 magic 引擎**从不写那张表**（最后一行停在 2026-10-25）⇒ C4 恒绿；
#    同一次运行里 C8 报「持仓 4 只 ✓」⇒ **两条判据自相矛盾**，而当时确有 4 个持仓、
#    其中 1 个早该在 60 分钟内出场。
#
# 🔴 落点异议（照实登记，别糊过去）：缺陷单 §1 原文点的是 `selfcheck.py:221-235`（**C2 的写域**）；
#    C2 交接说"落点是加密质检的 C4"，但**本文件的 C4 是「资金费结构」**，编号会撞 ⇒
#    本判据在本文件里编 **C17**，逻辑做成**纯函数 + 可注入输入**（`magic_position_gap` /
#    `magic_entry_ms`）⇒ selfcheck 的 C4 接线时**照抄同两个函数**（一个口径，别各写一份）。
#    ⚠️ 真正消除「C4 与 C8 自相矛盾」还差 `selfcheck.py` 里一处接线（该文件归 C2）——
#    补丁原文在 `工作区\缺陷单清理_20261101\C4b\DEF-20261031-09_C4_证据.md`。
#
# 判红口径（照抄规格 §1，不许自定义）：
#   ① 持仓 `amt≠0` 的标的，在**最新一轮** `targets_full`（只含非零目标）里**缺失或权重=0**
#      ⇒ 红「目标=0 仍有仓 ⇒ 该平没平」；
#   ② 持仓时长 > 腿寿命 + 宽限 ⇒ 红「超寿命仍持 ⇒ 出场判定死了/被拒」；
#   ③ 「策略**没表态**」（`targets_absent_symbols`）**不算 ①**，单独叙述（WARN，需人工确认）——
#      语义依据：DEF-20261027-22 + `magic.map_targets` 的 `absent` 三分法；
#   ④ 取不到轮明细 / 明细里没有 `targets_full` ⇒ **不许判绿**：判红 + 叙述「无法判定」。
#
# 两处口径选择（写清理由，别当默认常识）：
#   1. **腿寿命 = 权重有效期**（缺省 `MAGIC_LEG_LIFE_MS = 24h` = `magic.DEFAULT_MAX_WEIGHT_AGE_S`）：
#      magic 是**权重再平衡**策略，策略文件里**没有** `layers`/`hold_bars`（那是 intraday 引擎的
#      概念 —— 实测 `hold_bars` 只出现在 `intraday.py` / `ledger.intraday_positions`）⇒
#      规格 §2 的 `hold_bars × bar_ms` 在 magic 侧**无对应字段**。故做成**可覆盖参数**，
#      且实际取用的值**每次打印**在 detail 里（可审计，不许悄悄用某个默认值）。
#   2. **持仓快照只认近 30 分钟**（`MAGIC_POS_STALE_MIN`）：`positions` 表**只在有仓时写行**
#      （`magic` 用 `[p for p in positions if amt≠0]`）⇒ 取全表 `max(ts)` 会把"已平 40 小时"的
#      标的当当前持仓（`selfcheck._check_position_in_whitelist` 踩过：COMPUSDT 迟疑 2467 分钟）。
MAGIC_POS_STALE_MIN = 30
MAGIC_LEG_LIFE_MS = 86_400_000          # 24h：magic 的权重有效期（见上「口径选择 1」）
MAGIC_LEG_GRACE_BARS = 2                # 宽限 1~2 根（规格 §1②）


def _ms_of(iso) -> int | None:
    """`'YYYY-MM-DDTHH:MM:SS'`（UTC naive，台账/明细的统一写法）→ epoch ms。取不到 ⇒ None。"""
    if not iso:
        return None
    try:
        t = datetime.fromisoformat(str(iso)[:19])
    except ValueError:
        return None
    return int(t.replace(tzinfo=timezone.utc).timestamp() * 1000)


def magic_entry_ms(rounds: list) -> dict:
    """从轮明细**尾部连续段**推 `{symbol: 该段起点的 ts(ms)}`（纯函数）。

    为什么这样推：引擎每轮按目标再平衡，`targets_full` 只记**非零**目标 ⇒
    「某标的从某一轮起连续出现在 targets_full」就是它的**持仓区间**，段起点 = 入场时刻（下界）。
    从最后一条往前扫，某标的第一次**不在** `targets_full` 的那轮之后即停（段就断在那里）。

    ⚠️ **怎么读这个返回值**（不猜、也不拿它洗绿）：
      · 段起点落在留存窗口**内部** ⇒ 就是入场时刻；
      · 段起点 = 留存窗口**第一条**（整窗都在）⇒ 真实入场只会更早 ⇒ 这里的 ts 是
        **持仓时长的下界**，detail 里写「≥」。用下界判「超寿命」是**安全方向**：
        下界都超了 ⇒ 一定超了（不会假阳性），只是可能漏报更早的。
    """
    seq = [r for r in (rounds or []) if isinstance(r, dict)
           and isinstance(r.get("targets_full"), dict)]
    if not seq:
        return {}

    def _nz(rec) -> set:
        return {str(k) for k, v in (rec.get("targets_full") or {}).items()
                if abs(float(v or 0)) > 1e-9}

    last_ts = _ms_of(seq[-1].get("ts"))
    entry = {s: last_ts for s in _nz(seq[-1]) if last_ts is not None}
    closed: set = set()
    for rec in reversed(seq[:-1]):
        ts = _ms_of(rec.get("ts"))
        cur = _nz(rec)
        for s in list(entry):
            if s in closed:
                continue
            if s in cur:
                if ts is not None:
                    entry[s] = ts
            else:
                closed.add(s)                 # 段断在这里 ⇒ 起点已定，往后不再更新
    return {k: int(v) for k, v in entry.items() if v is not None}


def magic_position_gap(round_rec, positions, *, now_ms: int | None = None,
                       entry_ms: dict | None = None,
                       leg_life_ms: int = MAGIC_LEG_LIFE_MS,
                       grace_ms: int = 0) -> dict:
    """**纯函数**（C17 的全部逻辑，`--selftest` 离线自证）：一轮明细 + 持仓快照 → 判读。

    `round_rec`：最新一轮 magic 明细（`<state>/magic_rounds.jsonl` 最后一行；缺 `targets_full` ⇒ 无法判定）
    `positions`：`[(symbol, amt), …]`（**只该传已过滤到近 N 分钟**的快照，见 `MAGIC_POS_STALE_MIN`）
    `entry_ms` ：`{symbol: 入场时刻 ms}`（来自 `magic_entry_ms`）；缺 ⇒ 该标的不判 ②
    返回 `{"status", "detail", "held", "no_target", "absent", "over_life", "unknown_entry"}`：
      · `no_target` = ① 命中（目标=0/缺失 却仍有仓）· `over_life` = ② 命中 · `absent` = 未表态（不算 ①）
    """
    if not isinstance(round_rec, dict):
        return {"status": "FAIL", "held": 0, "no_target": [], "absent": [],
                "over_life": [], "unknown_entry": [],
                "detail": "**无法判定：读不到 magic 轮明细**（`magic_rounds.jsonl` 缺失/读不懂）"
                          "—— 判据缺失 ≠ 通过，按红处理"}
    if not isinstance(round_rec.get("targets_full"), dict):
        ks = ",".join(sorted(round_rec)[:8])
        return {"status": "FAIL", "held": 0, "no_target": [], "absent": [],
                "over_life": [], "unknown_entry": [],
                "detail": "**无法判定：明细无 per-symbol 目标**（缺 `targets_full` 字段；"
                          f"本条明细现有字段 `{ks}`）—— 判据缺失 ≠ 通过，按红处理；"
                          "前置修复 = `magic.py::_append_round_log` 落 `targets_full`"
                          "（DEF-20261031-16①，已落盘则看是不是旧明细）"}
    tf = {str(k): float(v or 0) for k, v in round_rec["targets_full"].items()}
    absent = {str(s) for s in (round_rec.get("targets_absent_symbols") or [])}
    zero = {str(k) for k, v in tf.items() if abs(float(v)) <= 1e-9}
    nz = {k for k, v in tf.items() if abs(v) > 1e-9}
    now_ms = int(now_ms if now_ms is not None else time.time() * 1000)

    held = [(str(s), float(a or 0)) for s, a in (positions or []) if abs(float(a or 0)) > 0]
    held_syms = sorted({s for s, _ in held})
    if not held_syms:
        # 空仓期必须在**策略也明确说空仓**时才是真绿（规格 §7③）
        if not nz and not absent:
            return {"status": "PASS", "held": 0, "no_target": [], "absent": [],
                    "over_life": [], "unknown_entry": [],
                    "detail": f"**策略明确空仓**（本轮 targets 非零 0 只）且无持仓快照 ⇒ 无卡仓风险"
                              f"（`targets_zero={round_rec.get('targets_zero')}`）"}
        return {"status": "PASS", "held": 0, "no_target": [], "absent": [],
                "over_life": [], "unknown_entry": [],
                "detail": f"无持仓快照（`positions` 只在有仓时写行）｜本轮目标非零 {len(nz)} 只 ⇒ "
                          f"未开仓/未成交，无卡仓风险"}

    no_target, absent_held, over_life, unknown = [], [], [], []
    for s in held_syms:
        in_absent = s in absent
        if s in nz:
            pass                                    # 目标非零 ⇒ 正常持有
        elif s in zero or s in tf:
            no_target.append(s)                     # 显式 0 权重 ⇒ 该平没平
        elif in_absent:
            absent_held.append(s)                   # 策略没表态 ⇒ 单独叙述，不算 ①
        else:
            no_target.append(s)                     # 目标集合里根本没有它 ⇒ 该平没平
    life = int(leg_life_ms) + max(0, int(grace_ms))
    for s in held_syms:
        e = (entry_ms or {}).get(s)
        if e is None:
            unknown.append(s)
            continue
        age = now_ms - int(e)
        if age > life:
            over_life.append((s, age, life))
    life_h = life / 3_600_000.0
    parts = []
    if no_target:
        parts.append(f"**{len(no_target)} 只目标=0/缺失却仍有仓（该平没平）**：{no_target[:6]}")
    if over_life:
        parts.append("**超寿命仍持**：" + "、".join(
            f"{s} 已持 {a / 3_600_000:.1f}h > 寿命 {l / 3_600_000:.1f}h" for s, a, l in over_life[:4]))
    if absent_held:
        parts.append(f"另 {len(absent_held)} 只持仓**不在策略表态集合内**（未表态 ⇒ 本轮不动，"
                     f"需人工确认，**不算「该平没平」**）：{absent_held[:6]}")
    if unknown:
        parts.append(f"{len(unknown)} 只入口时刻不可知（轮明细留存不够 ⇒ 不判超寿命）：{unknown[:6]}")
    tail = (f"｜持仓 {len(held_syms)} 只｜本轮目标非零 {len(nz)} 只｜腿寿命 {life_h:.1f}h"
            f"（= {int(leg_life_ms) / 3_600_000:.1f}h + 宽限 {max(0, int(grace_ms)) / 60_000:.0f} 分钟）")
    if no_target or over_life:
        return {"status": "FAIL", "held": len(held_syms), "no_target": no_target,
                "absent": absent_held, "over_life": over_life, "unknown_entry": unknown,
                "detail": "；".join(parts) + tail}
    if absent_held:
        return {"status": "WARN", "held": len(held_syms), "no_target": [], "absent": absent_held,
                "over_life": [], "unknown_entry": unknown, "detail": "；".join(parts) + tail}
    extra = ("；" + "；".join(parts)) if parts else ""
    return {"status": "PASS", "held": len(held_syms), "no_target": [], "absent": [],
            "over_life": [], "unknown_entry": unknown,
            "detail": f"持仓 {len(held_syms)} 只**均在目标内、无超寿命**{extra}{tail}"}


def c17_magic_targets(rep: Report, *, state_dir=None) -> None:
    """C17 运行入口：读 `<state>/magic_rounds.jsonl` 最新一轮 + 台账 `positions` 近 30 分钟快照。

    `state_dir` 缺省 = `ADATA_STATE_DIR` / `LIVE_DATA` / `.`（与 `selfcheck._state_dir` 同源）。
    **只读**：台账用 `duckdb.connect(read_only=True)`，不写任何东西。
    """
    import os as _os
    import json as _json
    sd = Path(state_dir or _os.environ.get("ADATA_STATE_DIR")
              or _os.environ.get("LIVE_DATA") or ".")
    rounds_p = sd / "magic_rounds.jsonl"
    if not rounds_p.exists() and not (sd / "magic_last_bar").exists():
        rep.add("C17", "magic 目标↔持仓一致", "SKIP",
                f"未启用 magic 引擎（`{sd}` 下既无 magic_rounds.jsonl 也无 magic_last_bar）"
                f"⇒ 本判据不适用（不是通过）")
        return
    rounds: list = []
    try:
        lines = rounds_p.read_text(encoding="utf-8", errors="replace").splitlines()
        for ln in lines[-600:]:
            ln = ln.strip()
            if not ln:
                continue
            try:
                rounds.append(_json.loads(ln))
            except ValueError:
                continue
    except FileNotFoundError:
        rep.add("C17", "magic 目标↔持仓一致", "FAIL",
                f"**无法判定：magic 引擎在跑（有 magic_last_bar）但缺 magic_rounds.jsonl**"
                f"（`{rounds_p}`）—— 判据缺失 ≠ 通过")
        return
    except Exception as exc:                                  # noqa: BLE001
        rep.add("C17", "magic 目标↔持仓一致", "FAIL",
                f"**无法判定：magic_rounds.jsonl 读不懂**（{type(exc).__name__}: {str(exc)[:100]}）")
        return
    rec = rounds[-1] if rounds else None
    # 台账持仓：只认近 MAGIC_POS_STALE_MIN 分钟的快照，且每标的取最新一条
    # 🔴 **时区口径必须跟写入方一致**（2026-11-01 实测核对两个写入方）：
    #    `positions.ts`   = `ledger._now()` = `time.strftime(...)` = **本地 naive**；
    #    `magic_rounds.ts`= `intraday._iso()` = **UTC**。
    #    过滤台账用**本地 now**：用 UTC 会多圈进 8 小时前的陈旧持仓（把已平的标的当持仓）。
    ledger = sd / "ledger.duckdb"
    since = (datetime.now() - timedelta(minutes=MAGIC_POS_STALE_MIN)
             ).strftime("%Y-%m-%dT%H:%M:%S")
    try:
        import duckdb as _dd
        con = _dd.connect(str(ledger), read_only=True)
        try:
            pos = con.execute("""
                SELECT symbol, amt FROM (
                  SELECT symbol, amt, row_number() OVER (PARTITION BY symbol ORDER BY ts DESC) rn
                  FROM positions WHERE ts >= ? AND abs(amt) > 0) WHERE rn = 1
            """, [since]).fetchall()
        finally:
            con.close()
    except Exception as exc:                                  # noqa: BLE001
        _msg = f"{type(exc).__name__}: {exc}"
        if "positions" in _msg and ("does not exist" in _msg or "Catalog" in _msg):
            # 台账里**还没有 positions 表**（全新部署/从未成交）⇒ 就是"没有持仓"，
            # 不是判据缺失（判 FAIL 会在新环境里造出恒红）。
            pos = []
        else:
            rep.add("C17", "magic 目标↔持仓一致", "FAIL",
                    f"**无法判定：读不到台账 positions**（`{ledger}`：{_msg[:90]}）"
                    f"—— 判据缺失 ≠ 通过（⚠️ 若报 `Could not set lock`：台账正被引擎写，"
                    f"下一轮再判）")
            return
    entry = magic_entry_ms(rounds)
    bars = sorted({_ms_of(r.get("bar")) for r in rounds if _ms_of(r.get("bar"))})
    diffs = [b - a for a, b in zip(bars, bars[1:]) if b > a]
    bar_ms = int(min(diffs)) if diffs else 0
    got = magic_position_gap(rec, pos, entry_ms=entry,
                             grace_ms=MAGIC_LEG_GRACE_BARS * bar_ms)
    rep.add("C17", "magic 目标↔持仓一致", got["status"],
            got["detail"] + f"（轮明细 {len(rounds)} 条｜台账快照窗口 {since}｜"
                            f"bar {bar_ms / 60_000:.0f} 分钟 ⇒ 宽限 {MAGIC_LEG_GRACE_BARS} 根）")


# ---------------------------------------------------------------- C7 标的覆盖
#: 覆盖判据的"同批次"容差（小时）—— 2026-10-03 review CD-CR-04。
#: 取值理由（实测）：日更是一天一步（步长 24h），而**同一批次内**不同标的的最后 ts
#: 散布远小于 6h —— 1h 档实测 322 只停在 07:00、185 只停在 08:00（单次日更跨过了整点
#: 边界），1m 档实测 00:02/00:03/00:04/00:05 四组（散布 3 分钟）。取 6h：
#:   · 远大于批内散布 ⇒ 不把"同批次抖动"误报成落后；
#:   · 远小于一个更新周期（26h）⇒ "整批都没被覆盖"必报（1h/1d 实测落后 16~24h）。
COVER_TOL_H = 6.0
#: 落后标的占比超过这个值即 WARN（"多数标的没跟上"）。
#: 为什么判 WARN 而不是 FAIL：加密日更**缺省只覆盖 10 只**（+ 资金费覆盖的 20 只）
#: ⇒ "多数标的落后"在现况下是**已知设计**，判 FAIL 会让门禁**恒红** —— 长期误报会
#: 训练人忽略告警（AGENTS.md 里加密 status 的 2h/3h 阈值就是反例）。
#: 本判据的职责是"把事实**可见**"（覆盖 X/Y 只）；真正的数据损坏（整档停更 / 缺整日）
#: 由 C3 与 C7① 的 26h 滞后判 FAIL。
COVER_WARN_FRAC = 0.5

#: **逐标的水位落后**容差（天）—— 2026-10-17 新增（缺陷单 DEF-20261017-03）。
#: 取值理由：kline 日更快节奏是"每天一步"，容差 3 天 ⇒ 连续 3 天没轮到才算落后
#: （`加密日更` 每小时一轮、单轮只能跑 ~200/525 只 ⇒ **正常也要 3 小时才轮到一轮**，
#:  取 1~2 天会把"预算排队"误报成缺口）。funding 是 8h 结算但同样按日记账。
SYMBOL_STALE_DAYS = 3


def symbol_staleness(rows, *, limit_days: int = SYMBOL_STALE_DAYS):
    """把 (symbol, 各周期落后天数) 分两桶 —— 纯函数，便于 `--selftest` 离线自证。

    rows = [(symbol, [behind_days, ...])]（该标的**所有** freq 相对全局水位的落后天数）

    返回 (individual, all_stale)：
      · `individual` = **个别周期落后**（该标的至少有一个周期贴近全局水位）
        ⇒ 同一个标的有周期是新的、有周期是旧的 ⇒ **一定是我们漏取**，不是交易所停更 ⇒ FAIL；
      · `all_stale` = **所有周期一起落后** ⇒ 已停更/下架 **或** 裸窗口缺陷。
        离线分不清这两者（实测那 3 只已 SETTLING 但 `symbol_meta` 仍写 TRADING），
        故记 WARN + **点名**，并提示用 `--online` 核实 —— 与 C4 同族
        （C4 那一路已由 `crypto-data-audit` 于 2026-11-10 全史对拍核实为**交易所行为**；
        本条是"停更 vs 窗口缺陷"，仍未核实，别把 C4 的结论套过来）。
        ⚠️ 不许把 `all_stale` 静默算成 PASS：**"已下架"会变成掩盖缺口的后门**
        （本轮那 3 只看门狗全绿的教训）。
    """
    individual, all_stale = [], []
    for sym, behind in rows:
        if not behind:
            continue
        worst = max(behind)
        if worst <= limit_days:
            continue
        (all_stale if min(behind) > limit_days else individual).append((sym, worst))
    return individual, all_stale


def c7_symbol_staleness(con, rep: Report, *, limit_days: int = SYMBOL_STALE_DAYS,
                        wmax: dict | None = None) -> None:
    """**逐标的**水位落后 —— 2026-10-17 新增（DEF-20261017-03 的配套判据）。

    🔴 为什么必须有：`c7_freshness` 看的是**全局** `max(ts)` / `max(funding_time)` ——
    525/528 只新鲜就报"滞后 0.7h"，而**落后 13 天的标的完全不可见**。
    实测（2026-10-17）：`1000000BOBUSDT` / `PUMPBTCUSDT` / `PROMPTUSDT` 的 kline
    停在 **10-04**（交易所侧到 10-17 ⇒ **真缺口 13 天**）、其中一只 funding 还缺 4.5 天，
    而 C7 / `crypto status` / 门禁**三处全绿**（判据只看全局水位）。
    ⇒ **没有判据盯着 = 静默腐烂**：缺口只在"有人恰好要跑长窗口回测"时才暴露。
    """
    wm = kline_watermarks(con) if wmax is None else wmax
    gt = max((t for t in wm.values() if t is not None), default=None)   # = max(ts) FROM kline
    if gt is None:
        rep.add("C7", "逐标的水位落后", "SKIP", "kline 无数据")
        return
    # 逐 (symbol, freq) 的水位 → Python 侧按 symbol 归集（一个标的一行 = 它的各周期落后天数）
    # ⚠️ `date_diff('day', …)` 在 DuckDB 里数的是**日期边界跨越数**（= `日期差`），
    #    不是"满 24 小时" ⇒ 这里必须按 `.date()` 相减，否则阈值语义会悄悄变。
    _gt_d = _as_dt(gt).date()
    by_sym: dict = {}
    for (sym, _f), last_ts in wm.items():
        behind = (_gt_d - _as_dt(last_ts).date()).days if last_ts is not None else 0
        by_sym.setdefault(sym, []).append(float(behind))
    individual, all_stale = symbol_staleness(list(by_sym.items()), limit_days=limit_days)
    # 🔴 2026-10-25：样例列表**排一次序**（`落后天数 desc, 标的 asc`），只改"例：[…]"的展示：
    #    改实现前，同一个库同一天跑两次，`individual[:6]` 的标的也会变（`GROUP BY` 无 ORDER BY
    #    ⇒ 顺序由执行计划/哈希决定）⇒ 报告 diff 里全是噪声，读的人分不清"数据变了"还是"顺序变了"。
    #    排序后：**最落后的排前面**（更该先看的就在前面），且**逐轮可复现**。判据/计数/阈值不动。
    individual.sort(key=lambda x: (-x[1], x[0]))
    all_stale.sort(key=lambda x: (-x[1], x[0]))
    if individual:
        rep.add("C7", "逐标的水位落后", "FAIL",
                f"{len(individual)} 只标的**个别周期**落在全局水位 {gt} 之后 > {limit_days} 天"
                f"（= 我们漏取，不是交易所停更）：{individual[:6]}"
                f" —— 修法：`加密日更.py --symbols <点名> --datasets kline`"
                f"（待补日已按逐标的水位回溯，见 DEF-20261017-03）")
    elif all_stale:
        rep.add("C7", "逐标的水位落后", "WARN",
                f"{len(all_stale)} 只标的**所有周期**一起落后 > {limit_days} 天：{all_stale[:6]}"
                f" —— 多为已下架/停更（离线分不清，`--online` 可核实）；"
                f"若是窗口缺陷造成的漏取，用 `--symbols <点名>` 补")
    else:
        rep.add("C7", "逐标的水位落后", "PASS",
                f"无标的落后超 {limit_days} 天（全局水位 {gt}）")


def _as_dt(v):
    """逐标的最后 ts → datetime（DuckDB 返回 datetime；字符串/日期形态也认）。"""
    if isinstance(v, datetime):
        return v
    s = str(v).replace("T", " ")[:19]
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    raise ValueError(f"无法解析时间戳：{v!r}")


def symbol_coverage(rows, *, total=None, tol_hours: float = COVER_TOL_H,
                    level=None) -> dict:
    """**纯函数**：逐标的覆盖判据（输入 = 逐标的最后 ts，输出 = 结论）。

    2026-10-03 review CD-CR-04：C7 原先只比"全库 max(ts) 相对 now / 1m 的滞后" ——
    实测 528 只里只有 **21 只**有 10-03 数据、其余 **507 只 1h/1d 停在 10-02 07~08:00**
    ⇒ 三处看门狗（`crypto status` / C7 / 门禁）全绿，"只有 21/528 在更新"**不可见**。

    输入 `rows`：`[(symbol, last_ts), …]` 或 DataFrame（列 `symbol,last_ts`）——
    **该 freq 下每个标的的最后 ts**（调用侧一条 `GROUP BY symbol` 的 SQL 即可）。
    输入 `total`：全库标的数（分母，缺省 = len(rows)）；与 len(rows) 分开，是为了让
    "只有 21 只有 1m 数据"这种**覆盖**事实也显示成 `覆盖 21/528 只`。
    输入 `tol_hours`：同批次容差（见 `COVER_TOL_H` 的理由）。

    判据（水位与 C7 其余判据同源 = 该 freq 的 **max(ts)**）：
      · `level`   = 该 freq 的库水位 = max(逐标的最后 ts)；
      · `fresh`   = 最后 ts 距 level ≤ tol_hours 的标的数；
      · `lagging` = 其余；`lag_frac = lagging / n`（n = 该 freq 有数据的标的数）；
      · **lag_frac > COVER_WARN_FRAC ⇒ WARN**（事实照打），否则 PASS。
    ⚠️ 这里刻意**不用**"计数众数"当水位：实测 1h 的计数众数是 `10-02 07:00`（322 只），
    而 185 只停在 `08:00`（比众数**新**）⇒ 按众数判"落后"恒为 0，**判据恒绿 = 假判据**。
    """
    if hasattr(rows, "itertuples"):                       # DataFrame（列序 symbol,last_ts）
        pairs = [(str(r[0]), r[1]) for r in rows.itertuples(index=False, name=None)]
    else:
        pairs = [(str(s), t) for s, t in rows]
    pairs = [(s, _as_dt(t)) for s, t in pairs if t is not None and str(t) != "NaT"]
    n = len(pairs)
    tot = int(total) if total else n
    if not n:
        return {"status": "SKIP", "detail": f"覆盖 0/{tot} 只（该 freq 无数据）",
                "level": None, "n": 0, "total": tot, "fresh": 0, "lagging": 0,
                "lag_frac": 0.0, "tol_hours": tol_hours}
    level = _as_dt(level) if level is not None else max(t for _, t in pairs)
    tol = timedelta(hours=float(tol_hours))
    fresh = sum(1 for _, t in pairs if level - t <= tol)
    lagging = n - fresh
    frac = lagging / n
    status = "WARN" if frac > COVER_WARN_FRAC else "PASS"
    detail = (f"覆盖 {fresh}/{tot} 只（有数据 {n}/{tot} 只；水位 {level}；"
              f"落后 >{float(tol_hours):g}h 的 {lagging} 只 = {frac * 100:.1f}%）")
    return {"status": status, "detail": detail, "level": level, "n": n, "total": tot,
            "fresh": fresh, "lagging": lagging, "lag_frac": frac, "tol_hours": tol_hours}


def kline_watermarks(con) -> dict:
    """**一趟扫描**取 `{(symbol, freq): 该 (标的,周期) 的最后 ts}` —— C7 三条判据共用。

    🔴 2026-10-25（DEF-20261025-01）：原先 C7 的三条判据各自对 kline 反复扫：
      · `c7_coverage`  逐 freq 一条 `SELECT symbol, max(ts) … GROUP BY 1`（8 次全表扫）；
      · `c7_freshness` 再逐 freq 一条 `max(ts)`（又 8 次）+ 1m 基准 1 次；
      · `c7_symbol_staleness` 再一条 `SELECT symbol, freq, max(ts) … GROUP BY 1,2`。
    实测 8.3 亿行下这一段 ~50s。三者要的**本来就是同一个东西**（逐 (标的,周期) 水位）⇒
    在这里算一次，三条判据在自己的口径内各自派生（**判据口径一个字没动**，只是不再重复扫）。
    """
    return {(r[0], r[1]): r[2] for r in con.execute(
        "SELECT symbol, freq, max(ts) FROM kline GROUP BY 1, 2").fetchall()}


def freq_natural_anchor(day, freq: str):
    """`freq` 在给定日**应有的最后一根 bar 时刻**（库外锚用）。DEF-20261030-04 候选 F。

    口径（加密 bar 的 ts = bar 的**开始**时刻，UTC naive）：
    `1d` → 当日 00:00；`1h` → 23:00；`30m` → 23:30；`15m` → 23:45；`5m` → 23:55；`1m` → 23:59。
    认不出的 freq ⇒ 当日 23:59（最宽松，宁可少判红）。
    """
    from datetime import datetime as _dt, timedelta as _td
    base = _dt(day.year, day.month, day.day)
    last = {"1d": 0, "2h": 22, "4h": 20, "8h": 16, "1h": 23, "30m": 23,
            "15m": 23, "5m": 23, "1m": 23}.get(str(freq), 23)
    # 只有子小时档带分；1h/1d 必须是整点（写成 23:59 会把容差偷偷放宽 59 分钟）
    mins = {"30m": 30, "15m": 45, "5m": 55, "1m": 59}.get(str(freq), 0)
    return base + _td(hours=last, minutes=mins)


def c7_anchor_day():
    """**库外锚日** = UTC 昨天（C7 覆盖率/逐标的水位的参照）。

    ## 为什么改（DEF-20261030-04 候选 F，老板 2026-11-01 签字）

    旧口径的覆盖水位是**库内** `max(ts)` —— 自己比自己 ⇒ 库里整体停在 D−1 时永远"100% 覆盖"，
    而每天 08:30 巡线时 UTC 早已跨日、库里 D−1 的 1d bar（00:00）/1h（19:00）相对**库内**水位
    看起来"落后一整天" ⇒ **每晚必红**，读数失真。

    现在参照改成**库外的日历锚**：以 UTC 昨天为"应到齐的最后一天"，按 freq 取该日应有的末根 bar 时刻。
    ⇒ 库里停在 D−1 末位 = 正常（加密 T+2 节奏）；**真倒退到 D−2 才红**。

    ⚠️ 这条改动的**分工**（别指望它抓"我们漏取"）：
      · 本判据只管「库内水位相对日历」—— 锚本身来自日历，**不是**数据事实；
      · 「我们漏取/整天缺失」由 **C3（整板缺口）/ C16（逐日逐档覆盖率 90%）** 负责，
        它们看的是「事实层应有 vs 库内有」。
    """
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    return (_dt.now(_tz.utc).replace(tzinfo=None)).date() - _td(days=1)


def c7_coverage(con, rep: Report, wmax: dict | None = None, *,
                anchor_day=None) -> None:
    """逐 freq 的标的覆盖（CD-CR-04）：把"哪些标的没跟上"打成一行**事实**。

    🔴 2026-11-01（DEF-20261030-04 候选 F，老板签字）：水位从「库内 max(ts)」改成
    **库外日历锚**（`c7_anchor_day()` + `freq_natural_anchor()`）。见 `c7_anchor_day` 的分工说明。
    """
    wm = kline_watermarks(con) if wmax is None else wmax
    total = len({s for s, _ in wm})                     # = count(DISTINCT symbol) FROM kline
    day = anchor_day if anchor_day is not None else c7_anchor_day()
    by_freq: dict = defaultdict(list)
    for (s, f), t in wm.items():
        by_freq[f].append((s, t))
    status, parts = "PASS", []
    for f in sorted(by_freq):
        cv = symbol_coverage(by_freq[f], total=total,
                             level=freq_natural_anchor(day, f))
        if cv["status"] == "SKIP":
            continue
        parts.append(f"[{f}] {cv['detail']}")
        if cv["status"] == "WARN":
            status = "WARN"
    if not parts:
        rep.add("C7", "标的覆盖（逐 freq）", "SKIP", "kline 无任何 freq 数据")
        return
    rep.add("C7", "标的覆盖（逐 freq）", status,
            "；".join(parts) + f"　—— 锚 = 库外日历日 {day}（各 freq 取该日末根 bar）；"
            "落后 = 最后 ts 距锚 > 6h（缺省日更只覆盖少数标的属已知设计，故判 WARN 不判 FAIL）")


# ---------------------------------------------------------------- C7 水位新鲜度

def c7_freshness(con, rep: Report, wmax: dict | None = None) -> None:
    """水位新鲜度。

    🔴 **kline 逐 freq 都要看**（2026-10-02 交付评估 B3/D4）：原判据只用
    `max(ts) WHERE freq='1m'` 当基准、且 **kline 自身不在被检列表** ——
    1h 停更时（实测停在建库日、700+ 天）1d 的当日 bar 仍在推进 ⇒ **全绿**。
    现补两条：
      ① 各 freq 相对 **1m**（日更主力）的滞后 ≤ 26h（`KLINE_CADENCE_H`）——
         抓"某一档停更"；1d 的 bar 时刻是当日 00:00，相对 1m 天然 <24h，不会误报；
      ② 1m 自身相对 **now** 的滞后 ≤ 26h —— 抓"整体停更"（与 `crypto status`
         的 cadence 同值；日更不是连续跑，阈值必须按更新节奏给，否则天天误报）。
    """
    wm = kline_watermarks(con) if wmax is None else wmax
    per_freq_max: dict = {}
    for (s, f), t in wm.items():
        if t is not None and (f not in per_freq_max or t > per_freq_max[f]):
            per_freq_max[f] = t
    base = per_freq_max.get("1m")                        # = max(ts) WHERE freq='1m'
    if base is None:
        rep.add("C7", "水位新鲜度", "FAIL", "kline 无 1m 数据")
        return
    lags = {}
    for tab, col in (("funding", "funding_time"), ("open_interest", "ts"),
                     ("long_short", "ts"), ("taker_ratio", "ts")):
        v = q1(con, f"SELECT date_diff('minute', max({col}), CAST(? AS TIMESTAMP))/60.0 "
                    f"FROM {tab}", [base])[0]
        if v is not None:
            lags[tab] = float(v)
    # ① kline 各 freq 相对 1m 的滞后
    # 🔴 CR-01（2026-10-11 全项目深度review，high）：freq 清单**动态取库** ——
    #    修复前硬编码 ("1h","1d")，对 5m/15m 派生档全盲（实测断更 89h/169h，
    #    三处看门狗无一报红）。库里有什么 freq 就查什么；阈值用缺省 3.0h
    #    （相对 1m 水位，5m/15m 正常滞后只有分钟级，1h/1d 仍有专属 26h 限）。
    for f in sorted(k for k in per_freq_max if k != "1m"):
        lags[f"kline:{f}"] = (base - per_freq_max[f]).total_seconds() / 3600.0
    # ② 1m 自身相对 now（宽松阈值：按日更节奏）
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    lags["kline:1m@now"] = (now - base).total_seconds() / 3600.0
    # 以**库内最新 K 线**为基准，不用"现在"—— 加密虽 7×24，但日更不是连续跑，
    # 拿 now 当基准会在两次日更之间必然误报（② 用单独的宽松阈值处理这一点）
    stale = {k: round(v, 2) for k, v in lags.items() if v > LAG_LIMIT.get(k, 3.0)}
    if stale:
        # ⚠️ 读法提示（2026-10-14 加，**不改判据口径、只给排查方向**）：
        #    "kline 新鲜、而 funding/open_interest/long_short/taker_ratio 一起落后十几小时"
        #    的形态**多半不是源不给**，而是**取数预算把它们饿死了** —— 实测那正是
        #    `加密日更.py` 的整轮共用 deadline 被 kline 烧光所致（已修为"每数据集独立窗口 +
        #    数据集按日轮转"）。看到这条先看当轮日志里的 `[<数据集>] ok=…` 有没有打印出来。
        rep.add("C7", "水位新鲜度", "FAIL",
                f"相对 K 线 {base} 滞后超限：{stale}（限 {LAG_LIMIT}）"
                f"—— 若 kline 新鲜而统计类/资金费成组落后，先查**当轮数据集有没有跑到**"
                f"（`logs\\<日>\\*加密日更*.jsonl` 里的 `[<数据集>] ok=…` 行），"
                f"别默认是源侧不给")
    else:
        rep.add("C7", "水位新鲜度", "PASS",
                f"基准 {base}；滞后 { {k: round(v, 1) for k, v in lags.items()} }")


# ---------------------------------------------------------------- C8 抽样对拍

def c8_online(con, rep: Report, symbols: list, seed: int, funding_n: int = 2) -> None:
    """C8：`--online` 抽样对拍 —— ① K 线逐位 ② **资金费集合**（缺条的唯一判据）。"""
    try:
        import _cryptosrc as CS
    except Exception as e:                                    # noqa: BLE001
        rep.add("C8", "抽样对拍", "SKIP", f"无法导入 _cryptosrc：{e}")
        return
    http = CS.HttpClient(budget_s=180.0, pause=0.1)
    _c8_kline(con, rep, CS, http, symbols, seed)
    _c8_funding(con, rep, CS, http, symbols, seed, funding_n)


def _c8_kline(con, rep: Report, CS, http, symbols: list, seed: int) -> None:
    """C8① 抽一个 (标的, 完整日)，重拉源站逐位比 OHLCV。"""
    # 抽一个(标的, 完整日)组合
    today = datetime.now(timezone.utc).date()
    rows = con.execute(
        "SELECT symbol, ts::DATE d FROM kline WHERE freq='1m' AND ts::DATE < ? "
        "AND (? = [] OR symbol IN (SELECT unnest(?))) GROUP BY 1,2 "
        "HAVING count(*) = 1440 ORDER BY 1,2", [today, symbols, symbols]).fetchall()
    if not rows:
        rep.add("C8", "抽样对拍", "SKIP",
                "没有完整日可抽（库内无 1440 根的 1m 日）—— 该判据本次**未验**")
        return
    sym, day = random.Random(seed).choice(rows)
    s = datetime(day.year, day.month, day.day)
    try:
        api = CS.binance_klines(http, sym, "1m", s, s + timedelta(days=1) - timedelta(seconds=1),
                                market="um", limit=1500)
    except Exception as e:                                    # noqa: BLE001
        rep.add("C8", "抽样对拍", "WARN",
                f"源站不可达（{str(e)[:80]}）—— 检查代理 {CS.DEFAULT_PROXY}")
        return
    got = con.execute(
        "SELECT ts, open, high, low, close, volume, quote_volume, trades, "
        "taker_buy_volume, taker_buy_quote_volume FROM kline "
        "WHERE symbol=? AND freq='1m' AND ts>=? AND ts<? ORDER BY ts",
        [sym, s, s + timedelta(days=1)]).fetchall()
    if len(api) != len(got):
        rep.add("C8", "抽样对拍", "FAIL", f"{sym} {day} 行数不符：API {len(api)} vs 库 {len(got)}")
        return
    diffs = [i for i, (a, g) in enumerate(zip(api, got))
             if a[0] != g[0] or int(a[7]) != int(g[7])
             or any(abs(a[j] - g[j]) > 0 for j in (1, 2, 3, 4, 5, 6, 8, 9))]
    if diffs:
        i = diffs[0]
        rep.add("C8", "抽样对拍", "FAIL",
                f"{sym} {day} {len(diffs)} 行不一致，首处 idx={i}：API={api[i]} 库={got[i]}")
    else:
        rep.add("C8", "抽样对拍", "PASS", f"{sym} {day} {len(api)} 行逐位一致")


def _c8_funding(con, rep: Report, CS, http, symbols: list, seed: int, n_pick: int) -> None:
    """C8② 资金费**集合对拍**（2026-10-03 新增）—— 唯一能发现"缺条"的判据。

    离线判据（C4）分不清"交易所切周期"与"我们丢条"：8h 日程上缺一条 = 16h 间隔，
    与 3h/6h 一类切换残留**长得一样**。这里按时刻**集合逐位比**，多一条少一条都报。

    ⚠️ 端点语义**实测**（2026-10-03，两者都与直觉相反）：
      · `endTime` 是**排他**的 —— `[00:00, 00:00]` 返回 0 条、`[16:00, 00:00]` 只回 16:00
        ⇒ **右端 `+1s` 才是闭区间**（本函数即照此写）；
      · 窗口内记录数 > `limit` 时返回的是**最早**的 `limit` 条（`BTCUSDT` 全窗口首条
        = 库首 2019-09-10 08:00）⇒ **前向游标在本端点是对的**；
        这与 `/futures/data/*`（返回"最近 500 条"、必须倒序分页）**恰好相反**。
    """
    cand = con.execute(
        "SELECT symbol, min(funding_time) lo, max(funding_time) hi FROM funding "
        "WHERE (? = [] OR symbol IN (SELECT unnest(?))) GROUP BY 1 "
        "HAVING count(*) > 8 ORDER BY 1", [symbols, symbols]).fetchall()
    if not cand:
        rep.add("C8", "资金费对拍", "SKIP", "funding 里没有可抽的标的")
        return
    rnd = random.Random(seed + 7)
    for sym, lo, hi in rnd.sample(cand, min(n_pick, len(cand))):
        span = (hi - lo).days
        if span <= 30:
            s, e = lo, hi
        else:
            s = lo + timedelta(days=rnd.randint(0, span - 30))
            e = s + timedelta(days=30)
        try:
            src = CS.binance_funding(http, sym, s, e + timedelta(seconds=1))
        except Exception as ex:                                # noqa: BLE001
            rep.add("C8", "资金费对拍", "WARN",
                    f"源站不可达（{str(ex)[:80]}）—— 检查代理 {CS.DEFAULT_PROXY}")
            return
        db = {r[0] for r in con.execute(
            "SELECT funding_time FROM funding WHERE symbol=? AND funding_time>=? "
            "AND funding_time<=?", [sym, s, e]).fetchall()}
        ss = {r[0] for r in src}
        only_s, only_d = sorted(ss - db), sorted(db - ss)
        if only_s or only_d:
            rep.add("C8", "资金费对拍", "FAIL",
                    f"{sym} {s.date()}~{e.date()}：**源站多 {len(only_s)} / 库多 {len(only_d)}**"
                    f"（源多首例 {only_s[:1]}、库多首例 {only_d[:1]}）")
        else:
            rep.add("C8", "资金费对拍", "PASS",
                    f"{sym} {s.date()}~{e.date()} {len(ss)} 条按时刻集合逐位一致")


# ---------------------------------------------------------------- C9 周期契约（产线 ↔ 判据）

#: 产线（落地脚本）的缺省周期集所在文件 —— C9 从**源码**里读它的 `DEFAULT_FREQS`。
#: ⚠️ 只解析文本，**不 import**（理由见 `parse_module_literal`）。
DAILY_LANDING = Path(__file__).resolve().parent.parent / "落地" / "加密日更.py"


def parse_module_literal(src: str, name: str):
    """**纯函数**：从源码里取模块级字面量赋值 `name = ("…", …)` ⇒ `tuple[str]`；取不到 ⇒ `None`。

    🔴 为什么读**源码**而**不** `import`（2026-10-17 实测的副作用，别改回去）：
    `落地\加密日更.py` 在模块级就 `_日志setup("加密日更").tee()` —— 开一个 logs 运行段。
    判据侧 import 它 = **每轮质检凭空多出一个"加密日更"运行段**，而它永远不会
    `run.finish` ⇒ 直接撞**日志域 L7「未收尾」**（判红），还会污染运行台账。
    AST 解析零副作用，且**同样 fail-closed**：改名 / 换成非字面量 ⇒ `None` ⇒ C9 判红
    （静默返回空集 = 判据假绿，正是要防的）。
    """
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return None
    for node in tree.body:
        targets = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):        # `NAME: tuple = (…)` 也认
            targets = [node.target]
        if not any(isinstance(t, ast.Name) and t.id == name for t in targets):
            continue
        v = node.value
        if not isinstance(v, (ast.Tuple, ast.List)):
            return None
        if not all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in v.elts):
            return None                              # 含非常量元素 ⇒ 认不出 ⇒ fail-closed
        return tuple(e.value for e in v.elts)
    return None


def parse_module_int(src: str, name: str):
    """**纯函数**：从源码里取模块级**整数字面量**赋值 `name = 30` ⇒ `int`；取不到 ⇒ `None`。

    与 `parse_module_literal` 同族（同样解析源码而**不 import**，理由见那一节的 L7 段），
    只是认的是 int —— 用途是把"判据窗 == 产线回溯窗"这种**数字契约**做成机械判据。
    fail-closed：改名 / 换成表达式 ⇒ `None` ⇒ 调用方判红（静默当成"对齐"就是假判据）。
    """
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return None
    for node in tree.body:
        targets = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        if not any(isinstance(t, ast.Name) and t.id == name for t in targets):
            continue
        v = node.value
        if isinstance(v, ast.Constant) and isinstance(v.value, bool):
            return None                              # bool 是 int 的子类，显式挡掉
        if isinstance(v, ast.Constant) and isinstance(v.value, int):
            return int(v.value)
        return None
    return None


def freq_contract(daily_freqs, judge_freqs) -> dict:
    """**纯函数**：产线缺省周期集 ↔ 判据周期集 的契约判定（C9 的核心；不连库）。

    口径 = **键集全等**（**不**取"判据集 ⊆ 缺省集" —— 那个口径放走下面第二个方向）：
      · 只在 `DEFAULT_FREQS` ⇒ **产线在维护、判据全盲**：C3 的逐日根数对这一档恒 `continue`
        （2026-10-17 的 4h/8h：库里 224 万行 4h、2023-09-01 起，C3 从没看过它一眼）；
      · 只在 `BARS_PER_DAY` ⇒ **判据在看产线不管的档**：2026-10-15 的 30m（判据 6 档、
        缺省集 5 档 ⇒ 30m 只有 29 只、停在 10-14 20:00，而三处看门狗全绿）。
    两个方向都判 FAIL；任一集合为空也判 FAIL（fail-closed：把"解析失败"当通过 = 假判据）。
    """
    d, j = set(daily_freqs or ()), set(judge_freqs or ())
    if not d or not j:
        return {"status": "FAIL",
                "detail": f"周期集读空（产线 {sorted(d)} / 判据 {sorted(j)}）"
                          f"—— fail-closed：读不到就判红，不许当通过"}
    only_daily = sorted(d - j)
    only_judge = sorted(j - d)
    if only_daily or only_judge:
        parts = []
        if only_daily:
            parts.append(f"产线维护但**判据全盲**：{only_daily}（`DEFAULT_FREQS` 有、"
                         f"`BARS_PER_DAY` 没有 ⇒ C3 逐日根数对这一档不判）")
        if only_judge:
            parts.append(f"判据在看但**产线不管**：{only_judge}（`BARS_PER_DAY` 有、"
                         f"`DEFAULT_FREQS` 没有 ⇒ 该档没人维护）")
        return {"status": "FAIL", "detail": "；".join(parts)}
    _order = "/".join(daily_freqs)
    return {"status": "PASS",
            "detail": f"键集全等（{len(d)} 档：{_order}）—— 产线维护的每一档都有判据"}


def c9_freq_contract(rep: Report) -> None:
    """C9：把「产线加档、判据没加」变成机械可检（**不连库**，先于连接跑）。

    🔴 为什么必须有它（2026-10-17）：`DEFAULT_FREQS` 加 4h/8h 时，判据侧 `BARS_PER_DAY`
    若不同步，C3 对这两档**全盲**；而三处看门狗里只有 C7（逐 freq 水位）是动态取库的 ⇒
    只靠"记得同步"就是 2026-10-15 那次脱钩（30m）的重演。
    ⚠️ 判据侧另有一处**孪生**要人工记得同步：`LAG_LIMIT` 的逐 freq 滞后阈值
    （缺省 3.0h 对粗粒度档结构性不成立，见那里的注释）—— 它按"档"取阈值、不成集合，
    故不做机械判据；已在 `BARS_PER_DAY` 与 `DEFAULT_FREQS` 两处注释里点名。
    """
    try:
        src = DAILY_LANDING.read_text(encoding="utf-8")
    except OSError as e:                                        # noqa: BLE001
        rep.add("C9", "周期契约（产线↔判据）", "FAIL",
                f"读不到产线脚本 {DAILY_LANDING}：{e}（路径/权限变了 ⇒ fail-closed 判红）")
        return
    daily = parse_module_literal(src, "DEFAULT_FREQS")
    if daily is None:
        rep.add("C9", "周期契约（产线↔判据）", "FAIL",
                f"{DAILY_LANDING.name} 里取不到模块级字面量 DEFAULT_FREQS"
                f"（改名 / 改成非字面量 / 语法错误？）—— fail-closed：取不到就判红，不许静默跳过")
        return
    got = freq_contract(daily, tuple(BARS_PER_DAY))
    rep.add("C9", "周期契约（产线↔判据）", got["status"],
            got["detail"] + f"｜源码 = {DAILY_LANDING.name}")


# ---------------------------------------------------------------- 离线自证

def _selftest_db_cases() -> list:
    """**库上真跑**的离线回归（2026-10-25，DEF-20261025-01 验收 ④）。

    为什么必须"库上跑"：本轮改的是 **SQL 的执行方式**，不是纯函数口径 ——
      · C2：`count(DISTINCT (symbol,freq,ts))` 全表一次 ⇒ **按 symbol 真分块**（行数预算 + 标的只数上限）；
      · C3：`GROUP BY symbol,freq,day` 的 391.9 万行 `fetchall()` 进 Python ⇒ **单趟扫描 +
        临时台账表 + 所有判断在 SQL 里派生**。
    纯函数自证（下面那几百例）**一条都测不到**这两处；而"分块漏了一块"和"SQL 派生写错一个
    join"恰恰是最可能的回归形态。故这里用 **内存 DuckDB**（不连 lake、不联网、秒级）搭
    mini `kline`，直接调 `c2_unique` / `c3_minute_continuity` 看它们**能不能变红**。

    用例（"能变红"= 末列必须失败）：
      ㊀ 干净库 ⇒ C2 PASS；
      ㊁ 重复行落在**最后一块**（25 只 × CHUNK 20 ⇒ 2 块）⇒ C2 必须 FAIL（少扫一块就漏）；
      ㊂ C3 三天齐全 ⇒ PASS；
      ㊃ 中间缺一天（账本无据）⇒ FAIL 且落「从未尝试」桶；
      ㊄ 同一天账本写 `ok` ⇒ FAIL 且落「取了但缺」桶（两桶不许互相算错）；
      ㊅ 某日 8h 档只有 2 根（应 3 根）⇒ FAIL 且落「根数不足」。
      （2026-11-10 追加 ㊆㊇㊈：C2 分批改成"按行数预算"后，纯函数装箱与库上负例各钉一遍，
        见下方 `_pk_*` / `_c2_budget` 段。）
    """
    try:
        import duckdb                                        # noqa: PLC0415
    except Exception as e:                                    # noqa: BLE001
        return [("C2/C3★ 库上回归：内存 DuckDB 起不来 ⇒ **判红**（不许静默跳过）",
                 False, f"{type(e).__name__}: {e}")]

    def _mk(rows=(), ledger=()):
        c = duckdb.connect()
        c.execute("CREATE TABLE kline(symbol VARCHAR, freq VARCHAR, ts TIMESTAMP, volume DOUBLE)")
        for tab, cols in (("funding", "symbol VARCHAR, funding_time TIMESTAMP"),
                          ("open_interest", "symbol VARCHAR, period VARCHAR, ts TIMESTAMP"),
                          ("long_short", "symbol VARCHAR, kind VARCHAR, period VARCHAR, ts TIMESTAMP"),
                          ("taker_ratio", "symbol VARCHAR, period VARCHAR, ts TIMESTAMP"),
                          ("import_log", "symbol VARCHAR, freq VARCHAR, trade_date DATE, "
                                         "status VARCHAR, dataset VARCHAR")):
            c.execute(f"CREATE TABLE {tab}({cols})")
        if rows:
            vals = ",".join("('%s','%s',TIMESTAMP '%s',%r)"
                            % (s, f, ts.strftime("%Y-%m-%d %H:%M:%S"), v) for s, f, ts, v in rows)
            c.execute("INSERT INTO kline VALUES " + vals)     # 单条批量 INSERT（禁 executemany）
        if ledger:
            vals = ",".join("('%s','%s',DATE '%s','%s','kline')" % x for x in ledger)
            c.execute("INSERT INTO import_log VALUES " + vals)
        return c

    def _c2(rows, **kw):
        """⚠️ 2026-11-10：缺省 `max_symbols=600`（够宽），要演示"多块"必须**显式**传 20 ——
        否则 25 只 1 行的库会被装成 1 块，这条回归就退化成"单块也能抓到重复"。"""
        c = _mk(rows)
        rep = Report()
        try:
            c2_unique(c, rep, **kw)
        finally:
            c.close()
        return rep.checks[-1] if rep.checks else {"status": "（无结论）", "detail": ""}

    def _c3(rows, ledger=()):
        c = _mk(rows, ledger)
        rep = Report()
        try:
            c3_minute_continuity(c, rep, [], use_baseline=False)
        finally:
            c.close()
        return rep.checks[-1] if rep.checks else {"status": "（无结论）", "detail": ""}

    def _failclosed() -> tuple:
        """把 kline 拆掉 ⇒ `c2_unique` 必抛；要求 `Report.step` 把它翻成 **FAIL** 而不是崩。"""
        c = _mk()
        c.execute("DROP TABLE kline")
        rep = Report()
        try:
            ret = rep.step("c2_unique", c2_unique, c, rep, cid="C2", cname="唯一键无重复")
        except Exception as e:                                # noqa: BLE001
            return False, f"异常穿透了 step()：{type(e).__name__}"
        finally:
            c.close()
        chk = rep.checks[-1] if rep.checks else {}
        return (ret is None and chk.get("status") == "FAIL"
                and "fail-closed" in chk.get("detail", "")), \
            f"ret={ret} status={chk.get('status')} detail={chk.get('detail', '')[:60]}"

    TS = datetime(2024, 3, 1, 0, 0, 0)
    D = timedelta(days=1)
    clean = [(f"S{b:03d}USDT", "1d", TS, 1.0) for b in range(25)]

    # C2 ㊁：把重复行放在 **zebra**（排序后最后一只）⇒ 只有扫到第 2 块才看得见
    dup = clean + [("S024USDT", "1d", TS, 1.0)]
    _c2_ok, _c2_dup = (_c2(clean, max_symbols=20),
                       _c2(dup, max_symbols=20))

    # C3 ㊂/㊃/㊄：三天齐全 / 缺中间那天 / 同一天账本 ok
    day = [(("AAAUSDT", "1d", TS + D * i, 1.0)) for i in (0, 1, 2)]
    _c3_all = _c3(day)
    _c3_miss = _c3([day[0], day[2]])
    _c3_broken = _c3([day[0], day[2]],
                     [("AAAUSDT", "1d", "2024-03-02", "ok")])
    # ㊅ 根数不足：8h 档一天该 3 根，只给 2 根（且不是首日、不是判据日）
    _c3_short = _c3([
        ("BBBUSDT", "8h", TS, 1.0),
        ("BBBUSDT", "8h", TS + timedelta(hours=8), 1.0),
        ("BBBUSDT", "8h", TS + D, 1.0),
        ("BBBUSDT", "8h", TS + D + timedelta(hours=8), 1.0),
        ("BBBUSDT", "8h", TS + D + timedelta(hours=16), 1.0),
        ("BBBUSDT", "8h", TS + D * 2, 1.0),
        ("BBBUSDT", "8h", TS + D * 2 + timedelta(hours=8), 1.0),
        ("BBBUSDT", "8h", TS + D * 3, 1.0),
        ("BBBUSDT", "8h", TS + D * 3 + timedelta(hours=8), 1.0),
        ("BBBUSDT", "8h", TS + D * 3 + timedelta(hours=16), 1.0),
    ])
    _fc = _failclosed()

    # ── 2026-11-10（本轮 OOM 定性的回归）：C2 分批改成**按行数预算** ──────────────────
    # 病灶：旧口径按"20 只"分批，把行数当均匀的；实测最重的 20 只 1m 有 7,142 万行 ⇒ 峰值
    # 3,815 MB，贴 4GB 天花板；而标的顺序没有 ORDER BY ⇒ 同一份代码有时过、有时 OOM。
    # 三例钉住新写法（"能变红" = 末列必须失败）：
    #   ㊆ 纯函数：覆盖/不重叠/预算 —— 少装一只标的就是少扫一只键（C2 会假绿）；
    #   ㊇ 纯函数：单只自身超预算 ⇒ 独占一块，**不许被吞**（否则那只标的整只漏扫）；
    #   ㊈ 库上：首块被"大标的"独占、重复键分别落在**首块**与**最后一块** ⇒ 必须数到 2 个。
    _pk_sizes = [("A", 5), ("B", 5), ("C", 5), ("D", 5), ("E", 5), ("F", 5)]
    _pk = c2_pack(_pk_sizes, row_budget=10, max_symbols=99)
    _pk_sz = dict(_pk_sizes)
    _pk_ok = (_pk == [["A", "B"], ["C", "D"], ["E", "F"]]
              and all(sum(_pk_sz[s] for s in part) <= 10 for part in _pk))
    _pk_huge = c2_pack([("X", 99), ("Y", 1)], row_budget=10, max_symbols=99)

    def _c2_budget():
        """行数预算下的库上负例：S000 6 行（自身超预算 ⇒ 首块独占）、S001/S002/S003 各 1~2 行。"""
        rows = [("S000USDT", "1d", TS + timedelta(days=i), 1.0) for i in range(5)]
        rows += [("S001USDT", "1d", TS, 1.0), ("S002USDT", "1d", TS, 1.0),
                 ("S003USDT", "1d", TS, 1.0)]
        rows += [("S000USDT", "1d", TS, 1.0)]                 # 重复键落在首块
        rows += [("S003USDT", "1d", TS, 1.0)]                 # 重复键落在最后一块
        c = _mk(rows)
        rep = Report()
        try:
            c2_unique(c, rep, row_budget=5, max_symbols=99)
        finally:
            c.close()
        return rep.checks[-1] if rep.checks else {"status": "（无结论）", "detail": ""}

    _c2_b = _c2_budget()

    # ── B9（2026-11-10）：C1 补到 11 张 + C18 两条负例 ────────────────────────────
    # 为什么必须"库上跑"：C1 与 C18 都是**查表的判据**，纯函数自证一条都测不到它们。
    # 这三例钉住「新判据真的在判」：
    #   ⑧ 只给 8 张（P4 切库前的旧形态）⇒ C1 **必须 FAIL 并点名三张新表**
    #     （负例化身 = 把 `want` 改回 8 张 ⇒ 本例如绿 ⇒ 判据失效）；
    #   ⑨ 11 张齐备 ⇒ C1 PASS（正例，防"恒红也算红"）；
    #   ⑩ `period_h=3` ⇒ C18c 必须 FAIL（周期真值写错的形态）；合法 4/8 ⇒ PASS。
    _WANT11 = ["kline", "funding", "open_interest", "long_short", "taker_ratio",
               "symbol_meta", "import_log", "fingerprint_log",
               "metrics_5m", "daily_universe", "funding_effective"]

    def _mk_c1(tables):
        """建一组**一行的**空壳表（C1 只看"在且非空"）。"""
        c = duckdb.connect()
        for t in tables:
            c.execute(f"CREATE TABLE {t}(x VARCHAR)")
            c.execute(f"INSERT INTO {t} VALUES ('a')")
        return c

    def _c1(tables):
        c = _mk_c1(tables)
        rep = Report()
        try:
            c1_tables(c, rep)
        finally:
            c.close()
        return rep.checks[-1] if rep.checks else {"status": "（无结论）", "detail": ""}

    def _mk_c18(period_hs):
        """三张 v2 表的最小可跑形态：3 天 × 2 只 + 指定周期。"""
        c = duckdb.connect()
        c.execute("CREATE TABLE metrics_5m(symbol VARCHAR, period VARCHAR, ts TIMESTAMP)")
        c.execute("CREATE TABLE daily_universe(trade_date DATE, symbol VARCHAR)")
        c.execute("CREATE TABLE funding_effective(symbol VARCHAR, funding_time TIMESTAMP, "
                  "period_h BIGINT)")
        for d in range(3):
            for s in ("AAAUSDT", "BBBUSDT"):
                c.execute("INSERT INTO metrics_5m VALUES (?, '5m', ?)",
                          [s, datetime(2026, 11, 1 + d, 0, 0)])
                c.execute("INSERT INTO daily_universe VALUES (?, ?)",
                          [datetime(2026, 11, 1 + d).date(), s])
                c.execute("INSERT INTO funding_effective VALUES (?, ?, ?)",
                          [s, datetime(2026, 11, 1 + d, 8, 0), period_hs[d % len(period_hs)]])
        return c

    def _c18(period_hs):
        c = _mk_c18(period_hs)
        rep = Report()
        try:
            c18_v2_tables(c, rep)
        finally:
            c.close()
        rows = {r["id"]: r for r in rep.checks}
        return rows.get("C18c") or {"status": "（无结论）", "detail": "C18c 没产出"}

    _c1_8 = _c1([t for t in _WANT11 if t not in
                 ("metrics_5m", "daily_universe", "funding_effective")])
    _c1_11 = _c1(_WANT11)
    _c18_bad = _c18((3, 4))
    _c18_ok = _c18((4, 8))

    # ── 2026-11-10（b8 OOM 收口）：分批的**内存不变量** + 预算棘轮 ──────────────────
    # 现场：08:15 批处理 b8 在 c2_unique 抛 `OOM … (3.1 GiB/3.7 GiB used)` ⇒ 整步被判
    # "判据未跑完（fail-closed）"。病根**不是"上限太低"**，而是"每块喂多少行没上限 + 块组成
    # 不可复现"（旧口径按 20 只分批，行的多少被当成均匀的）。
    # 上面 ㊆㊈ 钉的是"预算真生效 + 判据牙齿不变"；下面两条补的是**能变红的内存护栏**：
    #   ㊉ 不变量（纯函数）：任意分布下每块行数 ≤ max(预算, 该块单只最大) —— 这正是"峰值内存
    #      与数据分布无关"的数学形式。把 `c2_pack` 的 `>` 写成 `>=`、先 append 再累加、或删掉
    #      "单只自身超预算就独占"那一支 ⇒ 本例红。
    #   ㊉' 棘轮（库上）：`row_budget` 越过 `C2_ROW_BUDGET_MAX` ⇒ **必须拒绝**（写成 fail-closed
    #      FAIL），不许靠放大分批把 OOM 换成"跑得快"。本仓 10-21 抬 8GB、10-25 又回落那段历史
    #      就是"把上限当补丁"，由这一条当场拦住。
    def _pack_invariant() -> tuple:
        import random as _rnd                                # noqa: PLC0415
        cases = [
            [(f"S{i:03d}", 1) for i in range(600)],                        # 全等
            [("BIG", 99_999_999)] + [(f"S{i:03d}", 1) for i in range(30)],  # 一只独大
            [(f"S{i:03d}", 2 ** (i % 12)) for i in range(120)],            # 指数分布
            [],                                                            # 空
            [("ONLY", 7)],                                                 # 单只
            [(f"S{i:03d}", 0) for i in range(5)],                          # 全 0 行
        ]
        rnd = _rnd.Random(20261110)                          # 固定种子 ⇒ 失败可复现
        for _ in range(60):
            n = rnd.randint(1, 80)
            cases.append([(f"R{i:03d}", rnd.randint(0, 40_000_000)) for i in range(n)])
        for budget, maxsym in ((1, 1), (10, 99), (24_000_000, 600), (5, 3)):
            for sizes in cases:
                parts = c2_pack(sizes, row_budget=budget, max_symbols=maxsym)
                flat = [s for p in parts for s in p]
                if flat != [s for s, _ in sizes]:            # **全覆盖 + 不重叠 + 保序**
                    return False, f"覆盖/重叠破了：budget={budget} sizes={sizes[:3]}…"
                sz = dict(sizes)
                for p in parts:
                    cap = max(budget, max(sz[s] for s in p))
                    if sum(sz[s] for s in p) > cap:
                        return False, (f"块超上限：budget={budget} 块={p[:3]}… "
                                       f"{sum(sz[s] for s in p):,} > {cap:,}")
                    if len(p) > max(maxsym, 1):
                        return False, f"块超标只数：{len(p)} > {maxsym}"
        return (True, f"{len(cases)} 种分布 × 4 组预算：覆盖不重叠保序 + "
                      f"每块 ≤ max(预算, 单只最大)")

    def _budget_ratchet() -> tuple:
        """预算越过实测上限 ⇒ 必须被 preflight 拦成 fail-closed FAIL（而不是跑到一半 OOM）。"""
        c = _mk([("AUSDT", "1d", TS, 1.0)])
        rep = Report()
        try:
            ret = rep.step("c2_unique", c2_unique, c, rep,
                           row_budget=C2_ROW_BUDGET_MAX + 1,
                           cid="C2", cname="唯一键无重复")
        except Exception as e:                                # noqa: BLE001
            return False, f"异常穿透了 step()：{type(e).__name__}"
        finally:
            c.close()
        chk = rep.checks[-1] if rep.checks else {}
        ok = (ret is None and chk.get("status") == "FAIL"
              and "实测上限" in chk.get("detail", ""))
        return ok, (f"默认预算={C2_ROW_BUDGET:,} ≤ 上限={C2_ROW_BUDGET_MAX:,}"
                    f"；越界调用 → status={chk.get('status')} "
                    f"detail={chk.get('detail', '')[:70]}")

    _pk_inv = _pack_invariant()
    _pk_ratchet = _budget_ratchet()

    return [
        ("C2★ 分块回归：干净库 ⇒ PASS（25 只 = 2 块都扫过）",
         _c2_ok["status"] == "PASS", f"{_c2_ok['status']} {_c2_ok['detail'][:60]}"),
        ("C2★ 分块回归：重复行在**最后一块** ⇒ 必须 FAIL（少扫一块就漏）",
         _c2_dup["status"] == "FAIL" and "重复 1" in _c2_dup["detail"],
         f"{_c2_dup['status']} {_c2_dup['detail'][:60]}"),
        ("C3★ 台账回归：三天齐全 ⇒ PASS（单趟台账 + SQL 派生没把好日子判红）",
         _c3_all["status"] == "PASS", f"{_c3_all['status']} {_c3_all['detail'][:60]}"),
        ("C3★ 台账回归：中间缺一天且账本无据 ⇒ FAIL + 「整天缺失·从未尝试」",
         _c3_miss["status"] == "FAIL" and "从未尝试" in _c3_miss["detail"],
         f"{_c3_miss['status']} {_c3_miss['detail'][:80]}"),
        ("C3★ 台账回归：同一天账本 ok ⇒ FAIL + 「取了但缺」（两桶不许互相算错）",
         _c3_broken["status"] == "FAIL" and "取了但缺" in _c3_broken["detail"],
         f"{_c3_broken['status']} {_c3_broken['detail'][:80]}"),
        ("C3★ 台账回归：8h 某日 2 根（应 3 根）⇒ FAIL + 「根数不足」",
         _c3_short["status"] == "FAIL" and "根数不足" in _c3_short["detail"],
         f"{_c3_short['status']} {_c3_short['detail'][:80]}"),
        ("C★ fail-closed：判据自己炸了 ⇒ 记 FAIL（含 fail-closed 字样）、**不许崩掉整轮**",
         _fc[0], _fc[1]),
        # ── C2 行数预算（2026-11-10，本轮 OOM 定性）三条 ────────────────────────
        ("C2★ 分块纯函数：6 只各 5 行、预算 10 ⇒ 必是 3 块且**全覆盖/不重叠/不超预算**"
         "（少装一只 = 少扫一只键 ⇒ 假绿）",
         _pk_ok, f"{_pk}"),
        ("C2★ 分块纯函数：单只自身 99 行 > 预算 10 ⇒ **独占一块**，后面的标的不许被吞",
         _pk_huge == [["X"], ["Y"]], f"{_pk_huge}"),
        ("C2★ 行数预算库上负例：重复键落在首块 + 最后一块 ⇒ 必须判「重复 2」"
         "（分块口径变了但判据牙口不变）",
         _c2_b["status"] == "FAIL" and "重复 2" in _c2_b["detail"],
         f"{_c2_b['status']} {_c2_b['detail'][:90]}"),
        ("C2★ 分块内存不变量：任意分布下每块行数 ≤ max(预算, 单只最大)、且覆盖不重叠保序"
         "（这正是「峰值内存与数据分布无关」的数学形式）",
         _pk_inv[0], _pk_inv[1]),
        ("C2★ 预算棘轮：`row_budget` 越过 `C2_ROW_BUDGET_MAX` ⇒ 必被拦成 fail-closed FAIL"
         "（不许靠放大分批换速度）",
         _pk_ratchet[0], _pk_ratchet[1]),
        # ── B9（2026-11-10）三条 ──────────────────────────────────────────────
        ("C1★ B9 负例：只给 8 张（P4 切库前形态）⇒ **必须 FAIL 并点名三张新表**"
         "（把 want 改回 8 张 ⇒ 本例变绿 ⇒ 说明判据没在判）",
         _c1_8["status"] == "FAIL" and "metrics_5m" in _c1_8["detail"]
         and "funding_effective" in _c1_8["detail"], f"{_c1_8['status']} {_c1_8['detail'][:100]}"),
        ("C1★ B9 正例：11 张齐备 ⇒ PASS 且判词写「11 张表均有数据」",
         _c1_11["status"] == "PASS" and "11 张表均有数据" in _c1_11["detail"],
         f"{_c1_11['status']} {_c1_11['detail'][:100]}"),
        ("C18★ B9 负例：`period_h=3`（非法周期）⇒ **必须 FAIL**（周期真值错 ⇒ 资金费次数错）",
         _c18_bad["status"] == "FAIL" and "非法周期" in _c18_bad["detail"],
         f"{_c18_bad['status']} {_c18_bad['detail'][:100]}"),
        ("C18★ B9 正例：`period_h ∈ {4,8}` ⇒ PASS（防'恒红也算红'）",
         _c18_ok["status"] == "PASS", f"{_c18_ok['status']} {_c18_ok['detail'][:100]}"),
    ]


def _selftest_c6b_cases() -> list:
    """C6b 的**在飞日**回归（2026-11-04 02:10 质检轮）：三例，内存 DuckDB。

    病灶：`unit` 行只在单元跑完时写，而 08:15 批处理的 b5 归档源会对**当天（UTC 未收线）**
    做 tail-refresh ⇒ 当日先有 `symbol` 明细、没有 unit 行。旧 C6b 不看日期 ⇒ 每天 ~09:00(UTC)
    到次日 08:15 之间**恒红**（实测 2026-11-04：funding 22 行 / open_interest 118,318 行两键）。

    三例（"能变红"= 末列必须失败）：
      ① 明细在**今天**（在飞）且无 unit 行 ⇒ **不许**进违反清单（旧口径在此假红）；
      ② 同形状但日期在**昨天**（已收线）⇒ **必须**进清单且 kind=unit_row_missing
         （负例化身：把 `trade_date < ?` 删掉/改成 `<=` 都不影响②，但把豁免放宽成"永远豁免"⇒②红）；
      ③ 已收线日 unit 行在、但 rows 对不上 ⇒ **必须**进清单（口径不许被"豁免"顺手改松）。
    """
    import datetime as _dt                                          # noqa: PLC0415
    import duckdb as _dd                                            # noqa: PLC0415
    today = _dt.date(2026, 11, 4)
    cases: list = []

    def _build(days: list[tuple]):
        """days = [(date, detail_rows, unit_rows|None)] → 内存 import_log（None = 没有 unit 行）。"""
        con = _dd.connect()
        con.execute("CREATE TABLE import_log (dataset VARCHAR, symbol VARCHAR, freq VARCHAR, "
                    "trade_date DATE, rows BIGINT, status VARCHAR, granularity VARCHAR)")
        for d, n, u in days:
            con.execute("INSERT INTO import_log VALUES ('open_interest','BTCUSDT','',?,?,'ok','symbol')",
                        [d, n])
            if u is not None:
                con.execute("INSERT INTO import_log VALUES ('open_interest','','',?,?,'ok','unit')",
                            [d, u])
        return con

    for label, days, want_kinds in (
            ("C6b① 明细在**在飞日**（今天）且无 unit 行 ⇒ 不进违反清单（旧口径在这里每天假红）",
             [("2026-11-04", 118318, None)], []),
            ("C6b② 同形状但日期是**昨天**（已收线）⇒ 必须判红、kind=unit_row_missing",
             [("2026-11-03", 118318, None)], ["unit_row_missing"]),
            ("C6b③ 已收线日 unit 行在但 rows 对不上（unit=90 / 明细=100）⇒ 必须判红、kind=rows_mismatch",
             [("2026-11-02", 100, 90)], ["rows_mismatch"])):
        con = _build(days)
        try:
            got = [r[-1] for r in c6b_ledger_hierarchy(con, today)]
        finally:
            con.close()
        cases.append((label, got == want_kinds, f"kinds={got}（期望 {want_kinds}）"))
    return cases


def _selftest_c11_cases() -> list:
    """C11 的**库上能变红**回归（DEF-20261024-05）：内存 DuckDB 里造三种现场。

    ① **齐整**：3 只池标的的 5m / 1m 末根一致、逐时刻全覆盖 ⇒ C11a/C11b 必须 PASS；
    ② **不齐（缺陷单现场）**：某只池标的的 5m 末根比它自己的 1m 落后 ~52h、
       且 5m 有一段整块缺 ⇒ C11b **必须 FAIL 并点名该标的**；另把 15m 水位后退 30h ⇒ C11a **必须 FAIL**；
    ③ **占比绿但根数废**（2026-10-27 加）：窗内只有 5 天数据（1440 根）、3 只全齐 ⇒
       占比 100%，**绝对交集 1440 < 5000** ⇒ C11b **必须 FAIL**（旧口径在这里是绿的 = 假绿）。
    负例化身：把 `C11_FREQ_LAG_H` 调大到 100 / `C11_COVER_MIN` 调低到 0.1 / `C11_POOL_MIN_BARS`
    调到 1000 ⇒ ②③ 各自会变绿 ⇒ 本组判红。
    """
    import datetime as _dt                                           # noqa: PLC0415
    import duckdb as _dd                                             # noqa: PLC0415
    cases: list = []
    base = _dt.datetime(2026, 10, 24, 23, 55)

    def _build(*, broken: bool, span_days: int = 20):
        con = _dd.connect()
        con.execute("CREATE TABLE kline (symbol VARCHAR, freq VARCHAR, ts TIMESTAMP, "
                    "open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume DOUBLE, "
                    "quote_volume DOUBLE, trades BIGINT, taker_buy DOUBLE, taker_sell DOUBLE)")
        ins = []
        pool = ["AAAUSDT", "BBBUSDT", "CCCUSDT"]
        n5 = span_days * 288                        # 每 UTC 日 288 根 5m
        ts5 = [base - _dt.timedelta(minutes=5 * i) for i in range(n5)][::-1]
        for s in pool:
            # 1m：完整（每只都有，末根 = base）
            ts1 = [base - _dt.timedelta(minutes=i) for i in range(300)][::-1]
            for t in ts1:
                ins.append((s, "1m", t))
            use = ts5
            if broken and s == "AAAUSDT":
                # 🔴 缺陷现场：5m 末根落后 ~52h + 其余整块缺
                use = [t - _dt.timedelta(hours=52) for t in ts5 if t <= ts5[-20]]
            for t in use:
                ins.append((s, "5m", t))
        con.executemany("INSERT INTO kline (symbol, freq, ts) VALUES (?,?,?)", ins)
        if broken:      # 15m 水位后退 30h ⇒ C11a 必须红（其余两组不许有这行）
            con.execute("INSERT INTO kline (symbol, freq, ts) VALUES ('AAAUSDT','15m',?)",
                        [base - _dt.timedelta(hours=30)])
        else:
            con.execute("INSERT INTO kline (symbol, freq, ts) VALUES ('AAAUSDT','15m',?)", [base])
        return con

    for label, kw, want_a, want_b in (
            ("C11① 齐整（3 只池标的 5m/1m 末根一致 + 20 天全覆盖 5760 根）⇒ a/b 都 PASS",
             {"broken": False}, "PASS", "PASS"),
            ("C11② 现场（5m 落后 ~52h + 15m 后退 30h）⇒ a/b 都必须 FAIL",
             {"broken": True}, "FAIL", "FAIL"),
            ("C11③ 占比 100% 但交集只有 1440 根（窗内仅 5 天）⇒ b **必须 FAIL**（旧口径此处假绿）",
             {"broken": False, "span_days": 5}, "PASS", "FAIL")):
        con = _build(**kw)
        rep = Report()
        try:
            c11_freq_coverage(con, rep, pool=["AAAUSDT", "BBBUSDT", "CCCUSDT"])
        finally:
            con.close()
        got = {c["id"]: c["status"] for c in rep.checks}
        det = {c["id"]: c["detail"] for c in rep.checks}
        hit = (got.get("C11a") == want_a and got.get("C11b") == want_b
               and (want_b != "FAIL"
                    or "AAAUSDT" in det.get("C11b", "")
                    or "1,440" in det.get("C11b", "") or "1440" in det.get("C11b", "")))
        cases.append((label, hit, f"a={got.get('C11a')} b={got.get('C11b')}｜"
                                  f"{det.get('C11b', '')[:120]}"))
    # 阈值不许被调松（调松 ⇒ ②/③ 会变绿 ⇒ 本项红）
    cases.append(("C11③' 阈值没被放宽（26h / 99% / 交集 ≥5000 根）",
                  C11_FREQ_LAG_H <= 26.0 and C11_COVER_MIN >= 0.99
                  and C11_POOL_MIN_BARS >= 5000,
                  f"lag={C11_FREQ_LAG_H}h cover_min={C11_COVER_MIN:.0%} "
                  f"min_bars={C11_POOL_MIN_BARS}"))
    # 策略池解析（2026-12-06 改严，取代 12-05 的「≥5 只」）：
    #   ① 只数**随策略文件变更**（2026-12-05 实测 10 只 = lsr 4h 10 币；2026-11 曾 40 只）
    #      ⇒ 写死只数 = 自证随策略变更腐烂（2026-12-05 实测 264/265，门禁「判据自检（汇总）」恒红）；
    #   ② 但「≥5 只」是**放宽自证**：解析器退化成"随便给 5 只垃圾"也绿 ⇒ 2026-12-05 02:40 轮已登记为待追认。
    #   正解 = **夹具逐值对等**（合成策略树，期望值固定在测试里 ⇒ 永不过期，且内容不一致就红）+
    #          活库只做**非空 + 形状合法**烟测（逐值对等由夹具守）。
    def _pool_fixture_case():
        """C11④a：合成策略树 ⇒ `strategy_pool()` 必须**逐值**解出预期清单。

        三个面各带一个「破一个就红」的钉子：
          · **众数**：12 只清单在 2 个文件里、15 只清单也在 2 个文件里，但后者在 `_retired/` ⇒ 必须选 12 只；
          · **`_retired` 排除**：若失效 ⇒ 同票数比长度选到 15 只 = 红；
          · **短清单过滤（<10 只）**：3 只清单出现 **3 次**（票数最高）⇒ 若 `>=10` 过滤失效 ⇒ 选到 3 只 = 红。
        """
        import tempfile as _tf                                       # noqa: PLC0415
        from pathlib import Path as _P2                               # noqa: PLC0415
        want = [f"SYM{i:02d}USDT" for i in range(12)]
        retired = [f"OLD{i:02d}USDT" for i in range(15)]
        short = ["AAAUSDT", "BBBUSDT", "CCCUSDT"]

        def _src(syms):
            return 'CONFIG = {\n    "universe": ["crypto:' + ",".join(syms) + '"],\n}\n'

        got = None
        try:
            with _tf.TemporaryDirectory() as td:
                root = _P2(td)
                for sub in ("famA", "famC", "_retired"):
                    (root / sub).mkdir()
                for i in range(2):                        # 众数：12 只 ×2
                    (root / "famA" / f"live{i}.py").write_text(_src(want), encoding="utf-8")
                for i in range(2):                        # 退役：15 只 ×2（票数相同、更长）
                    (root / "_retired" / f"old{i}.py").write_text(_src(retired), encoding="utf-8")
                for i in range(3):                        # 短清单：3 只 ×3（票数最高）
                    (root / "famC" / f"demo{i}.py").write_text(_src(short), encoding="utf-8")
                got = strategy_pool(root=root)
        except OSError as exc:                            # 夹具建树失败 ⇒ 红（不许当绿）
            return ("C11④a 夹具逐值对等（合成策略树）", False, f"夹具建树失败：{exc!r}")
        return ("C11④a 夹具逐值对等（众数 12 只 / `_retired` 排除 / <10 只过滤）",
                got == want,
                f"got={len(got or [])} 只 / want=12；got[:3]={(got or [])[:3]}")

    cases.append(_pool_fixture_case())
    # 活库烟测：真实策略树上不空、且每只都像 USDT 交易对（不做只数断言 —— 只数归策略文件管）
    pool = strategy_pool()
    cases.append(("C11④b 活库策略池非空且形状合法（逐值对等由 C11④a 夹具守）",
                  len(pool) >= 5 and all(
                      s.isalnum() and s.isupper() and s.endswith("USDT") and len(s) > 6
                      for s in pool),
                  f"n={len(pool)}"))
    return cases


def _selftest_c12_cases() -> list:
    """C12 的**能变红**回归（DEF-20261026-21）。全部纯函数 + 内存库，不连 lake、不联网。

    负例化身（改回旧行为的任意一条，本组立刻红）：
      · 把 `C12_TOL_DAYS` 从 1 改大到 3 ⇒ ③④ 的"库里停在 10-23"会变绿 ⇒ ⑵⑶ 红；
      · 让 `raw_lake_gaps` 只统计"落后的"而不算全量 `pairs` ⇒ 占比被放大 ⇒ ⑸ 红；
      · C12b 把 `ll > ld` 写成 `ll >= ld`（或整条不看账本）⇒ ⑹ 的干净态 / 黑户态二者之一必红。
    """
    import datetime as _dt                                       # noqa: PLC0415
    import tempfile as _tf                                       # noqa: PLC0415
    cases: list = []

    # ① 现场形状：原始层各档都到 2026-10-26；库 1m/5m 到 10-24、1h/4h/8h 停在 10-23
    n_sym = 100
    raw = {}
    lake = {}
    for i in range(n_sym):
        s = f"S{i:03d}USDT"
        for f in ("1m", "5m", "15m", "30m", "1h", "4h", "8h"):
            raw[(s, f)] = "2026-10-26"
        lake[(s, "1m")] = _dt.date(2026, 10, 24)
        lake[(s, "5m")] = _dt.date(2026, 10, 24)
        for f in ("15m", "30m", "1h", "4h", "8h"):
            lake[(s, f)] = _dt.date(2026, 10, 23)
    per = raw_lake_gaps(raw, lake)
    _bad = [f for f, st in per.items()
            if len(st["behind"]) >= max(C12_MIN_ABS, int(st["pairs"] * C12_MAX_FRAC))]
    cases.append(("C12① 现场（原始层到 10-26 / 库 1h·4h·8h 停在 10-23、1m·5m 停在 10-24）"
                  "⇒ **7 档全部**判落后（1m/5m 只差 2 天也已超容差）",
                  set(_bad) == {"1m", "5m", "15m", "30m", "1h", "4h", "8h"},
                  f"判落后={sorted(_bad)}"))

    # ②（**2026-12-01 改口径**，DEF-20261201-02）：raw 到 D、库停在 D−1 且 D<今天 ⇒ **判落后**
    #    （这正是单里的病灶：整日 D 在库里 0 行，旧口径用日级容差把它放过）。
    per2 = raw_lake_gaps({("A", "1h"): "2026-10-26"}, {("A", "1h"): _dt.date(2026, 10, 25)})
    cases.append(("C12②（新口径）raw 到 D、库停在 D−1 且 D<今天 ⇒ **判落后**（整天缺不许被容差吃掉）",
                  len(per2.get("1h", {}).get("behind", [])) == 1, str(per2.get("1h"))))

    # ③ 库里一根都没有 ⇒ 记 "无"（最严重档必须点名）
    per3 = raw_lake_gaps({("B", "4h"): "2026-10-26"}, {})
    _h = per3.get("4h", {}).get("behind") or []
    cases.append(("C12③ 库里该 (标的×档) 一根都没有 ⇒ 记 `无` 且计为落后",
                  bool(_h) and _h[0][2] == "无", str(_h[:1])))

    # ④ 占比口径：100 只里只有 1 只落后 ⇒ 不判（零星噪声），但 `pairs` 必须是 100（不是 1）
    raw4 = {(f"S{i:03d}", "1h"): "2026-10-26" for i in range(100)}
    # 其余 99 只**追平**（2026-12-01 改口径后，差 1 天也算整天缺 ⇒ 不能让它们当噪声）
    lake4 = {(f"S{i:03d}", "1h"): _dt.date(2026, 10, 26) for i in range(100)}
    lake4[("S000", "1h")] = _dt.date(2026, 10, 20)
    per4 = raw_lake_gaps(raw4, lake4)
    cases.append(("C12④ 100 只里只 1 只落后 ⇒ 不算判红档；且 `pairs`=100（分母是全量，不是只数落后的）",
                  len(per4["1h"]["behind"]) == 1 and per4["1h"]["pairs"] == 100,
                  f"behind={len(per4['1h']['behind'])} pairs={per4['1h']['pairs']}"))

    # ⑤ 阈值不许被放宽（调大容差 / 调低占比线 ⇒ ① 会变绿）
    cases.append(("C12⑤ 阈值没被放宽（容差 ≤1 天 / 逐档占比线 ≤2%）",
                  C12_TOL_DAYS <= 1 and C12_MAX_FRAC <= 0.02,
                  f"tol={C12_TOL_DAYS}d max_frac={C12_MAX_FRAC:.0%}"))

    # 🔴 2026-12-01（DEF-20261201-02，变严）：容差只覆盖「该档最新一天还没入库」。
    #    ⑧ 中间整天缺（该档已有更新的原始层）⇒ 不看容差，必须判；⑨ 只有最新一天 ⇒ 仍放过（防假红）。
    _raw8 = {("A", "1h"): "2026-10-26", ("B", "1h"): "2026-10-25", ("C", "1h"): "2026-10-26"}
    _lake8 = {("A", "1h"): _dt.date(2026, 10, 25),      # 最新一天未入库 ⇒ 容差内，放过
              ("B", "1h"): _dt.date(2026, 10, 24),      # 中间整天缺（它的 raw 只到 10-25，差 1 天）⇒ 判
              ("C", "1h"): _dt.date(2026, 10, 26)}      # 齐
    _per8 = raw_lake_gaps(_raw8, _lake8)
    _h8 = [x[0] for x in (_per8.get("1h", {}).get("behind") or [])]
    cases.append(("C12⑧ raw 有整天 D、库里该日 0 行（A 与 B 各缺一天）⇒ **两只都判落后**；"
                  "追平的 C 不判（acceptance 负例的现场形态）",
                  _h8 == ["A", "B"], f"behind={_h8}"))
    _per9 = raw_lake_gaps({("A", "1h"): "2026-10-26"},
                          {("A", "1h"): _dt.date(2026, 10, 25)})
    cases.append(("C12⑨ raw 到 D、库停在 D−1（单只、D<今天）⇒ 判落后；"
                  "而「D==今天」那一档由 ⑥ 证明仍豁免（入库窗口没到）",
                  len(_per9.get("1h", {}).get("behind") or []) == 1, str(_per9.get("1h"))))

    # 🔴 2026-11-01（DEF-20261030-04）：**UTC 当日的原始层不参与判据**。
    #    现场：c1 每小时落原始层、入库只在 23:00 ⇒ 白天库里必然没有今天；
    #    拿"原始层已到今天"去判"漏入库"是判据自身的假阳（2026-10-30 08:30 巡线实测 449 条）。
    #    两条用例方向相反，删掉豁免那两行源码 ⇒ ⑥ 红；豁免扩到"连昨天也放过" ⇒ ⑦ 红。
    _now_utc = _dt.datetime.now(_dt.timezone.utc).date()
    _per_today = raw_lake_gaps({("A", "1h"): _now_utc.isoformat()},
                               {("A", "1h"): _now_utc - _dt.timedelta(days=2)})
    _per_yday = raw_lake_gaps({("A", "1h"): (_now_utc - _dt.timedelta(days=1)).isoformat()},
                              {("A", "1h"): _now_utc - _dt.timedelta(days=3)})
    cases.append(("C12⑥ 原始层已到 **UTC 今天**、库停在 D−2 ⇒ **不判**漏入库（今天还没到入库时点）",
                  len(_per_today["1h"]["behind"]) == 0, str(_per_today["1h"])))
    cases.append(("C12⑦ 负例：原始层到 **D−1**、库停在 D−3 ⇒ **照旧**判落后（豁免不许盖真欠账）",
                  len(_per_yday["1h"]["behind"]) == 1, str(_per_yday["1h"])))

    # ⑥ C12b 账本方向：内存库里造「库内有 bar、账本没记」与「账本已覆盖」两种现场
    def _mk12b(ghost: bool, *, extra_led=()):
        """内存库造 C12b 现场。

        `extra_led`：额外写入的账本行 `[(symbol, 'YYYY-MM-DD', status, rows)]` ——
        专门用来造**伪水位**（未来日 / 当日的 `status='fail', rows=0` 行），
        即 DEF-20261113-06 的现场形状（47 个 fail/0 行遮掉 46 个黑户）。
        """
        import duckdb as _dd                                     # noqa: PLC0415
        c = _dd.connect()
        c.execute("CREATE TABLE kline (symbol VARCHAR, freq VARCHAR, ts TIMESTAMP)")
        c.execute("CREATE TABLE import_log (dataset VARCHAR, symbol VARCHAR, freq VARCHAR, "
                  "trade_date DATE, rows BIGINT, status VARCHAR)")
        c.execute("INSERT INTO kline VALUES ('AAAUSDT','1h',TIMESTAMP '2026-10-26 15:00:00')")
        # 账本停在 10-23 ⇒ 库里 10-26 那根是**黑户**；再给 3 只凑数以便过 C12_MIN_ABS
        led = "2026-10-23" if ghost else "2026-10-26"
        c.execute("INSERT INTO import_log VALUES ('kline','AAAUSDT','1h',CAST(? AS DATE),10,'ok')", [led])
        for s in ("BBBUSDT", "CCCUSDT", "DDDUSDT"):
            c.execute("INSERT INTO kline VALUES (?, '1h', TIMESTAMP '2026-10-23 15:00:00')", [s])
            c.execute("INSERT INTO import_log VALUES ('kline',?,'1h',DATE '2026-10-23',10,'ok')", [s])
        if ghost:
            for s in ("BBBUSDT", "CCCUSDT", "DDDUSDT"):
                c.execute("INSERT INTO kline VALUES (?, '1h', TIMESTAMP '2026-10-26 15:00:00')", [s])
        for s, d, st, n in extra_led:
            c.execute("INSERT INTO import_log VALUES ('kline',?,'1h',CAST(? AS DATE),?,?)",
                      [s, d, n, st])
        return c

    def _c12b_status(**kw) -> dict:
        c = _mk12b(**kw)
        r = Report()
        try:
            c12_raw_lake(c, r, wmax=None, raw_root=str(_tf.gettempdir()))
        finally:
            c.close()
        return {x["id"]: x["status"] for x in r.checks}

    for label, kw, want in (
            ("C12b🔴 库内末根 bar 日晚于账本 ⇒ **黑户 bar** 判 FAIL", {"ghost": True}, "FAIL"),
            ("C12b 账本覆盖到库内末根 ⇒ PASS", {"ghost": False}, "PASS"),
            # 🔴 DEF-20261113-06 ②（2026-11-18 加）：**伪水位不许遮黑户**。
            #    旧 SQL 取 `max(trade_date)`（不过滤）⇒ 10-27 那行 fail/0 把水位顶到 10-27
            #    ⇒ 判绿；新 SQL 只认 `status='ok' AND rows>0` ⇒ 水位仍 10-23 ⇒ 判红。
            #    （现场：2026-11-13，47 只标的的 1h/1d bar 落在 11-12，账本被 47 个
            #      `trade_date=2026-11-13, rows=0, status='fail'` 行顶到 11-13，46/47 被遮。）
            ("C12b🔴 账本**次日只有 `status='fail', rows=0` 行**、当日无 ok 行 ⇒ 黑户照样判 FAIL"
             "（伪水位不许遮黑户）",
             {"ghost": True,
              "extra_led": [(s, "2026-10-27", "fail", 0)
                            for s in ("AAAUSDT", "BBBUSDT", "CCCUSDT", "DDDUSDT")]},
             "FAIL"),
            ("C12b🔴 账本**当日只有 `status='fail', rows=0` 行**（bar 已落库）⇒ 判 FAIL"
             "（fail/0 行不构成「已落」证据）",
             {"ghost": True,
              "extra_led": [(s, "2026-10-26", "fail", 0)
                            for s in ("AAAUSDT", "BBBUSDT", "CCCUSDT", "DDDUSDT")]},
             "FAIL"),
            ("C12b 账本次日有 `status='ok', rows>0` 行 ⇒ PASS（这条过滤不许把正常态判红）",
             {"ghost": True,
              "extra_led": [(s, "2026-10-27", "ok", 10)
                            for s in ("AAAUSDT", "BBBUSDT", "CCCUSDT", "DDDUSDT")]},
             "PASS")):
        got = _c12b_status(**kw)
        # C12a 那半在 tmp 里读不到原始层 ⇒ 必 SKIP（不当通过），这本身也是一条契约
        cases.append((label, got.get("C12b") == want
                      and got.get("C12a") == "SKIP", f"{got}"))
    return cases




def _selftest_c13_cases() -> list:
    """C13 的**能变红**回归（DEF-20261027-08 验收 ①③）。全部离线（临时台账目录 + 纯函数）。

    为什么必须做成"读真台账文件"而不是只测纯函数：本条判据的全部价值在于**它能不能从
    `_state\日更\机械_crypto_*.json` 里读出"这轮到底干了多少"** —— 解析口径错了，
    纯函数再对也是假判据。故这里写真的 JSON 台账到临时目录，再调真 `c13_c1_progress`。

    负例化身（改回旧行为 ⇒ 本组红）：
      · 去掉"全 0 且仍在 defer ⇒ stall"这条 ⇒ ①⑦ 会变绿（现场那种"永远下轮续"又回到盲区）；
      · 把"全 0 但无待办"也判红 ⇒ ② 会红（追平后的稳态被当成故障）；
      · 把墙钟判据去掉 / 分界写错 ⇒ ⑤⑥ 之一必红。
    """
    import json as _json                                             # noqa: PLC0415
    import tempfile as _tf                                           # noqa: PLC0415
    from pathlib import Path as _P13                                 # noqa: PLC0415
    cases: list = []
    since = C13_ROUND_MAX_SINCE

    def _ledger(root, stamp, *, files, rows, defer, elapsed, has_c1=True, failed=0,
                verdict="PARTIAL"):
        # 同一 stamp 会被覆盖成同一个文件名 ⇒ 每一轮的 stamp 必须不同（见各用例的时:分）
        seg_files = "" if files is None else f"｜原始层 {files} 份文件/3054 个分片"
        tail = [f"[raw-only] 完成：rows={rows}｜142.2s = **422.0 行/s**｜请求 3054 次"
                f"{seg_files}｜跳过已有 1519 (标的×日)"
                f"｜失败 {failed}｜未跑(预算) {defer}"]
        steps = ([{"id": "c1", "name": "加密取数", "rc": 1, "state": "fail",
                   "critical": False, "pending": True, "elapsed_s": elapsed, "tail": tail}]
                 if has_c1 else [])
        doc = {"schema": 1, "started": stamp, "phase": "crypto", "verdict": verdict,
               "elapsed_s": elapsed, "steps": steps}
        (_P13(root) / f"机械_crypto_{stamp.replace(':', '').replace('-', '')}.json"
         ).write_text(_json.dumps(doc, ensure_ascii=False), encoding="utf-8")

    def _run(builder, gate_state=None):
        with _tf.TemporaryDirectory() as d:
            builder(d)
            rep = Report()
            c13_c1_progress(rep, root=d, gate_state=gate_state)
            c = rep.checks[0]
            return c["status"], c["detail"]

    def _ledger0(root, stamp, *, verdict="PASS", elapsed=1.5):
        """🆕 新架构形态的台账：**0 步**（批处理闸关）—— 与 `_ledger` 的 c1 形态并列。

        ⚠️ `verdict` 缺省 `PASS` = 闸关；撞锁/让路的台账是 `SKIP(busy)` 且 `busy` 非空 ——
        两者都是 0 步，但**必须分开判**（见 `c13_c1_progress` 里那条注释）。
        """
        doc = {"schema": 1, "started": stamp, "phase": "crypto", "verdict": verdict,
               "elapsed_s": elapsed, "steps": [], "busy": []}
        (_P13(root) / f"机械_crypto_{stamp.replace(':', '').replace('-', '')}.json"
         ).write_text(_json.dumps(doc, ensure_ascii=False), encoding="utf-8")

    def _mk0(stamps, verdict="PASS"):
        def b(root):
            for st_ in stamps:
                _ledger0(root, st_, verdict=verdict)
        return b

    def _mk(rows_):
        """`[(时:分, files, rows, defer, elapsed, has_c1)]` → builder（首项固定日期前缀）。"""
        def b(root):
            for hhmm, fi, rw, df, el, hc in rows_:
                _ledger(root, f"2026-10-27T{hhmm}:03", files=fi, rows=rw, defer=df,
                        elapsed=el, has_c1=hc)
        return b

    st_after_hm = since[11:]                             # 分界之后的时:分
    st_before_hm = "11:40"                               # 分界之前（旧口径存量）
    s1, d1 = _run(_mk([("07:00", 0, 0, 1705, 1442.4, True),
                       ("08:00", 0, 0, 1705, 1443.1, True),
                       ("09:00", 0, 0, 1705, 1441.8, True)]))
    cases.append(("C13① 现场：连续 3 轮 files=0/rows=0 **且仍在 defer** ⇒ FAIL（旧口径此处绿）",
                  s1 == "FAIL" and "前进" in d1, f"{s1}｜{d1[:120]}"))
    s2, d2 = _run(_mk([("07:00", 0, 0, 0, 900.0, True),
                       ("08:00", 0, 0, 0, 900.0, True),
                       ("09:00", 0, 0, 0, 900.0, True)]))
    cases.append(("C13② 全 0 但**无待办**（已追平的稳态）⇒ PASS（不许把稳态判红）",
                  s2 == "PASS", f"{s2}｜{d2[:120]}"))
    s3, d3 = _run(_mk([("07:00", None, 1000, 5, 900.0, True),
                       ("08:00", None, 1000, 5, 900.0, True),
                       ("09:00", None, 1000, 5, 900.0, True)]))
    cases.append(("C13③ 首版口径：连续 3 轮 rows 完全相同(>0) ⇒ FAIL（同一批被反复重做）",
                  s3 == "FAIL" and "相同" in d3, f"{s3}｜{d3[:120]}"))
    s4, d4 = _run(_mk([("07:00", 3054, 608574, 1705, 1442.4, True),
                       ("08:00", 3582, 55416, 2173, 1696.1, True),
                       ("09:00", 2383, 83582, 2843, 1544.3, True)]))
    cases.append(("C13④ 真实现场（files 3054→3582→2383，墙钟 1442/1696/1544s）⇒ PASS",
                  s4 == "PASS", f"{s4}｜{d4[:120]}"))
    s5, d5 = _run(_mk([("07:00", 3054, 608574, 100, 2412.8, True),
                       ("08:00", 3582, 55416, 100, 2413.2, True),
                       (st_after_hm, 2383, 83582, 100, 2414.0, True)]))
    cases.append((f"C13⑤ 单轮墙钟 2412s **且分界({since})之后** ⇒ FAIL（本单验收 ③）",
                  s5 == "FAIL" and "墙钟" in d5, f"{s5}｜{d5[:120]}"))
    s6, d6 = _run(_mk([(st_before_hm, 3054, 608574, 100, 2412.8, True),
                       ("11:41", 3582, 55416, 100, 2413.2, True),
                       ("11:42", 2383, 83582, 100, 2414.0, True)]))
    cases.append((f"C13⑥ 同一读数但**分界之前**（旧口径存量）⇒ WARN（只报不判）",
                  s6 == "WARN" and "存量" in d6, f"{s6}｜{d6[:120]}"))
    s7, d7 = _run(_mk([("07:00", 0, 0, 0, 2412.8, False),
                       ("08:00", 0, 0, 0, 2413.2, False),
                       ("09:00", 0, 0, 0, 2414.0, False)]),
                  gate_state={"day": "2026-10-31", "n": 155, "min": 500, "ok": False})
    cases.append(("C13⑦ 连续 3 轮**根本没跑 c1**（撞锁 busy 台账）+ **库内该日不齐** ⇒ FAIL"
                  "（不许当稳态；2026-11-02 改：只看「跑没跑」会误伤批处理窗口内的让路，故改问库内齐不齐）",
                  s7 == "FAIL" and "不齐" in d7, f"{s7}｜{d7[:120]}"))
    # 🔴 2026-12-06（DEF-20261203-01）：**按步集分类**量墙钟 —— 一绿一红一上限。
    #    绿：全批处理步集 + 2779s（真现场 12-01T15:15）⇒ 走 9000s 档，不算小时链超线。
    #    红：步集少一半 + 同一 2779s ⇒ 仍按 1800s 判红（不许贴"批处理"标签洗白）。
    #    上限：批处理类真超 9000s 仍要红（不然等于把闸关掉）。
    _b_steps = sorted(C13_BATCH_STEPS)
    _oh1, _ob1, _oc1 = c13_wall_over([{"ts": "2026-12-01T15:15", "phase": "crypto",
                                       "step_ids": _b_steps, "elapsed_s": 2779.3}])
    cases.append(("C13㉞a 全批处理步集（b0..b9）+ 2779s、phase=crypto ⇒ 按 9000s 档量，**不算**小时链超线",
                  _oh1 == [] and _ob1 == [], f"hourly={len(_oh1)} batch={len(_ob1)}"))
    _oh2, _ob2, _oc2 = c13_wall_over([{"ts": "2026-12-01T15:15", "phase": "crypto",
                                       "step_ids": _b_steps[:5], "elapsed_s": 2779.3}])
    cases.append(("C13㉞b 负例：步集**少一半** + 同一 2779s ⇒ 仍按小时链 1800s 判红（不许贴标签洗白）",
                  len(_oh2) == 1 and _ob2 == [], f"hourly={len(_oh2)} batch={len(_ob2)}"))
    _oh3, _ob3, _oc3 = c13_wall_over([{"ts": "2026-12-06T08:30", "phase": "cryptobatch",
                                       "step_ids": _b_steps, "elapsed_s": 9100.0}])
    cases.append(("C13㉞c 批处理类真超 9000s ⇒ 仍判红（上限不是把闸关掉）",
                  len(_ob3) == 1 and _oh3 == [], f"batch={len(_ob3)} hourly={len(_oh3)}"))
    # 🔴 2026-12-07（DEF-20261207-01）：**b5 通道轮**上限 = 该轮步集内各步 timeout 之和（真值读源码）。
    #    ㉞d 绿 = 真现场（12-05T11:15，4 步 2618.4s）⇒ 上限 1900+700+1200+600=4400 ⇒ 不算超线；
    #    ㉞e 红 = 假设通道扩到 5 步（+b7 900s，和 5300）+ 9100s ⇒ 仍红（上限按结构算 ≠ 关闸）；
    #    ㉞f 红 = 生产缺省（4 步 4400s）+ 9100s ⇒ 仍红（不许拿"通道轮"当免死金牌）；
    #    ㉞g drift = 兜底常量必须与 `日更机械.py` 步表现值一致（有人改步超时没同步 ⇒ 当场红）。
    _ch4 = ("b5", "b5b", "b6", "b8")
    _bud4 = dict(C13_B5_STEP_BUDGETS_FALLBACK)
    _oh4, _ob4, _oc4 = c13_wall_over([{"ts": "2026-12-05T11:15", "phase": "crypto",
                                       "step_ids": list(_ch4), "elapsed_s": 2618.4}],
                                     channel=_ch4, budgets=_bud4)
    cases.append(("C13㉞d b5 通道 4 步（b5/b5b/b6/b8）+ 2618.4s（12-05T11:15 真现场）"
                  "⇒ 上限 4400s，**不算**超线（DEF-20261207-01 的口径）",
                  _oh4 == [] and _ob4 == [] and _oc4 == [],
                  f"hourly={len(_oh4)} batch={len(_ob4)} b5ch={len(_oc4)}"))
    _ch5 = ("b5", "b5b", "b6", "b7", "b8")
    _bud5 = dict(_bud4)
    _bud5["b7"] = 900.0
    _oh5, _ob5, _oc5 = c13_wall_over([{"ts": "2026-12-07T11:15", "phase": "crypto",
                                       "step_ids": list(_ch5), "elapsed_s": 9100.0}],
                                     channel=_ch5, budgets=_bud5)
    cases.append(("C13㉞e 负例：通道若扩到 5 步（b5/b5b/b6/b7/b8，和 5300s）+ 9100s"
                  "⇒ 超过步集预算之和 ⇒ 仍判红（上限按结构算，不是关闸）",
                  len(_oc5) == 1 and _oh5 == [] and _ob5 == [],
                  f"b5ch={len(_oc5)} 上限="
                  f"{c13_b5_round_max_s({'step_ids': list(_ch5)}, budgets=_bud5):.0f}s"))
    _oh6, _ob6, _oc6 = c13_wall_over([{"ts": "2026-12-07T11:15", "phase": "crypto",
                                       "step_ids": list(_ch4), "elapsed_s": 9100.0}],
                                     channel=_ch4, budgets=_bud4)
    cases.append(("C13㉞f 负例：b5 通道 4 步 9100s ⇒ 超 4400s ⇒ 仍判红（通道轮不是免死金牌）",
                  len(_oc6) == 1 and _oh6 == [], f"b5ch={len(_oc6)}"))
    _bud_src, _bud_why = c13_step_budgets()
    _ch_src, _ch_why = crypto_b5_channel()
    _drift = {k: (C13_B5_STEP_BUDGETS_FALLBACK.get(k), _bud_src.get(k))
              for k in _ch_src
              if C13_B5_STEP_BUDGETS_FALLBACK.get(k) != _bud_src.get(k)}
    cases.append(("C13㉞g b5 通道步预算与 `日更机械.py::_crypto_steps_all` **同源**"
                  "（兜底常量漂移即红；改步超时要同步 `C13_B5_STEP_BUDGETS_FALLBACK`）",
                  _drift == {} and _bud_why.startswith("日更机械"),
                  f"drift={_drift or '无'}｜{_bud_why}｜{_ch_why}"))
    cases.append((f"C13⑧ 阈值没被放宽（单轮上限 {C13_ROUND_MAX_S:.0f}s / 连续 {C13_STALL} 轮）",
                  C13_ROUND_MAX_S <= 1800.0 and C13_STALL <= 3,
                  f"max_round={C13_ROUND_MAX_S}s stall={C13_STALL}"))
    # ⑨⑩ 2026-11-01 新架构对齐（老板 2026-10-31 令：`--phase crypto` 退化为批处理带闸入口）：
    #   闸关时台账就是 **0 步**，旧口径会判"连续 3 轮没跑 c1 ⇒ 小时链没在推进"⇒ **每晚恒红**。
    #   负例化身：删掉 `all(steps_n == 0)` 前置分支 ⇒ ⑨ 会变红（FAIL，"根本没跑 c1"）。
    s9, d9 = _run(_mk0(["2026-11-01T00:00:03", "2026-11-01T01:00:03", "2026-11-01T02:00:03"]),
                  gate_state={"day": "2026-10-31", "n": 522, "min": 500, "ok": True})
    cases.append(("C13⑨ **闸关 3 轮（0 步）+ 库内该日已齐 ⇒ PASS**（旧口径此处 FAIL ⇒ 恒红）",
                  s9 == "PASS" and "正常" in d9, f"{s9}｜{d9[:140]}"))
    s10, d10 = _run(_mk0(["2026-11-01T00:00:03", "2026-11-01T01:00:03", "2026-11-01T02:00:03"]),
                    gate_state={"day": "2026-10-31", "n": 155, "min": 500, "ok": False})
    cases.append(("C13⑩ **闸关 3 轮但库内该日不齐 ⇒ FAIL**（闸的数据判据坏了，比旧口径更准）",
                  s10 == "FAIL" and "不齐" in d10, f"{s10}｜{d10[:140]}"))
    # ⑪ **0 步的第二种含义：让路（verdict=SKIP(busy)）** —— 2026-11-02 改判（DEF-20261102-06）。
    #    旧口径（2026-11-01 写）：让路 ⇒ 一律 FAIL（"小时链没在推进"）。那时小时任务**是**数据载体。
    #    新架构（2026-10-31 起）：数据载体是每日 `--phase cryptobatch`，小时任务只是**闸的探针**
    #    ⇒ 批处理持锁期间它**必然**让路（2026-11-02 实测 11:19–13:08 批处理让 12:04 那轮记 SKIP(busy)），
    #    此时判"没推进"是**误报**。⇒ 改问真问题：**库内该日齐不齐**。
    #    负例化身：把分支改成「steps_n==0 ⇒ 一律 PASS（不看库内）」⇒ ⑪b 必红。
    s11, d11 = _run(_mk0(["2026-11-01T00:00:03", "2026-11-01T01:00:03", "2026-11-01T02:00:03"],
                         verdict="SKIP(busy)"),
                    gate_state={"day": "2026-10-31", "n": 522, "min": 500, "ok": True})
    cases.append(("C13⑪ 3 轮都让路（SKIP(busy)）+ **库内该日已齐 ⇒ PASS**"
                  "（批处理持锁期间小时探针必然让路；旧口径此处 FAIL = 误报）",
                  s11 == "PASS" and "让路" in d11, f"{s11}｜{d11[:140]}"))
    s11b, d11b = _run(_mk0(["2026-11-01T00:00:03", "2026-11-01T01:00:03", "2026-11-01T02:00:03"],
                           verdict="SKIP(busy)"),
                      gate_state={"day": "2026-10-31", "n": 155, "min": 500, "ok": False})
    cases.append(("C13⑪b 3 轮都让路但**库内该日不齐 ⇒ FAIL**（真没数据，不许当让路洗绿）",
                  s11b == "FAIL" and "不齐" in d11b, f"{s11b}｜{d11b[:140]}"))

    # ⑫~⑯ 2026-11-17（C13 假红 · 通道口径**只许有一处真相**）：
    #   现场：11-16T11:15 / 15:15 两轮的步集是 `['b5','b5b','b6','b8']`（`日更机械.CRYPTO_B5_CHANNEL`
    #   当天扩了 b5b/b6），而 C13 还写死 `⊆{b5,b8}` ⇒ 掉进 `c1_stall` ⇒ 连续 3 轮 FAIL。
    #   负例化身：把 `crypto_b5_channel()` 换回 `{"b5","b8"}` ⇒ ⑫ 直接红；把通道改成"任意步集都算"
    #   ⇒ ⑭ 红；把源码常量删掉/改名 ⇒ ⑮ 红（回落值能兜住运行，但漂移必须看得见）。
    def _ledger_ids(root, stamp, ids, *, files=0, rows=0, defer=0, elapsed=900.0,
                    verdict="FAIL"):
        """b5 补跑轮（`--phase cryptobatch --only b5`）的台账：**步集可指定、没有 c1 步**。"""
        steps = [{"id": i, "name": f"b5 通道步 {i}", "rc": 0 if i != "b8" else 1,
                  "state": "ok" if i != "b8" else "fail", "critical": False,
                  "pending": False, "elapsed_s": elapsed,
                  "tail": [f"[{i}] 完成：rows={rows}｜原始层 {files} 份文件/0 个分片"
                           f"｜失败 0｜未跑(预算) {defer}"]} for i in ids]
        doc = {"schema": 1, "started": stamp, "phase": "crypto", "verdict": verdict,
               "elapsed_s": elapsed, "steps": steps}
        (_P13(root) / f"机械_crypto_{stamp.replace(':', '').replace('-', '')}.json"
         ).write_text(_json.dumps(doc, ensure_ascii=False), encoding="utf-8")

    def _mk_ids(ids, stamps=("2026-11-16T11:15:05", "2026-11-16T15:15:05",
                             "2026-11-17T00:00:05")):
        def b(root):
            for st_ in stamps:
                _ledger_ids(root, st_, ids, files=0, rows=0, elapsed=1472.1)
        return b

    _ch_src, _ch_why = crypto_b5_channel()
    _ids_new = ["b5", "b5b", "b6", "b8"]
    s12, d12 = _run(_mk_ids(_ids_new),
                    gate_state={"day": "2026-11-15", "n": 522, "min": 500, "ok": True})
    cases.append(("C13⑫ 步集 = 现行 b5 通道（b5/b5b/b6/b8）+ 库内该日已齐 ⇒ **PASS**"
                  "（写死 {b5,b8} 时这里是假红 —— 11-16 现场）",
                  s12 == "PASS" and "正常" in d12 and "b5b" in d12,
                  f"{s12}｜{d12[:160]}"))
    s13, d13 = _run(_mk_ids(_ids_new),
                    gate_state={"day": "2026-11-15", "n": 155, "min": 500, "ok": False})
    cases.append(("C13⑬ 同一步集但**库内该日不齐 ⇒ 照样 FAIL**（形态对齐 ≠ 数据放宽）",
                  s13 == "FAIL" and "不齐" in d13, f"{s13}｜{d13[:160]}"))
    s14, d14 = _run(_mk_ids(["b5", "b5b", "bx"]),
                    gate_state={"day": "2026-11-15", "n": 522, "min": 500, "ok": True})
    cases.append(("C13⑭ 步集含**通道外未知步**（bx）⇒ 不许当「设计内无 c1」⇒ FAIL"
                  "（2026-11-22 起改判「步 id 口径漂移」：指名源码里不存在的步，比 c1_stall 的笼统说法更具体）",
                  s14 == "FAIL" and "不存在的步" in d14 and "bx" in d14,
                  f"{s14}｜{d14[:200]}"))
    cases.append(("C13⑮ 通道**读源码**（不许再在质检里写死）：来源=日更机械 且现值为 b5/b5b/b6/b8",
                  _ch_why.startswith("日更机械.CRYPTO_B5_CHANNEL")
                  and {"b5", "b5b", "b6", "b8"} <= _ch_src, f"{sorted(_ch_src)}｜{_ch_why}"))
    with _tf.TemporaryDirectory() as _d:
        _ch_fb, _fb_why = crypto_b5_channel(root=_d)                  # 无源码 ⇒ 走兜底
    cases.append(("C13⑯ 源码读不到 ⇒ 兜底集仍 = b5/b5b/b6/b8（且 detail 自报「兜底」）",
                  _ch_fb == {"b5", "b5b", "b6", "b8"} and "兜底" in _fb_why,
                  f"{sorted(_ch_fb)}｜{_fb_why}"))

    # ⑰~㉑ 2026-11-22（**C13 假绿** · 判据变严）：0 步轮 / b5 补跑轮**不许洗白**前面那轮 FAIL。
    #   现场（11-21T15:15）：11 步批处理轮 `verdict=FAIL`（b1 事实层失败、b2/b3/b4/b7 全 skipped），
    #   其后 11-21T15:37 / 11-22T11:29 / 11:40 三个 0 步轮把它挤出"最近 `stall` 轮" ⇒ 前置分支成立
    #   ⇒ 改问"库内该日齐不齐"（11-22 早上刚被补跑补齐）⇒ **PASS（假绿）**。
    #   负例化身（改回旧行为 ⇒ 本组必红）：
    #     · 把形态窗口换回 `allr[-stall:]`（"最近 N 轮"口径）⇒ ⑰⑲㉑ 变绿；
    #     · 拿整轮 `verdict` 判批处理轮成败（= 把 b8 移出 `C13_NON_DATA_STEPS`）⇒ ⑱ 变红（自指永久红）；
    #     · 让 0 步轮当"最新形态"覆盖前面的批处理结论 ⇒ ⑲⑳ 判反。
    def _ledger_batch(root, stamp, states, *, elapsed=1375.6, verdict="FAIL", phase="crypto"):
        """批处理轮台账：**逐步指定 state**（照真实现场：`skipped(...)` 的步**不给** `critical` 键）。

        `phase` 决定文件名前缀 —— 真台账的文件名前缀 = `日更机械.py` 写盘时的 **phase 名**
        （`机械_crypto_*` / `机械_cryptobatch_*`），两类**都要能被 `c1_progress` 读到**。
        """
        steps = []
        for sid, stt in states:
            d = {"id": sid, "name": f"批处理步 {sid}",
                 "rc": 0 if stt == "ok" else 1, "state": stt, "pending": False,
                 "elapsed_s": round(elapsed / max(len(states), 1), 1), "tail": []}
            if not str(stt).startswith("skipped"):
                d["critical"] = sid not in ("b0b", "b0c", "b0d", "b8")
            steps.append(d)
        doc = {"schema": 1, "started": stamp, "phase": phase, "verdict": verdict,
               "elapsed_s": elapsed, "steps": steps}
        (_P13(root) / f"机械_{phase}_{stamp.replace(':', '').replace('-', '')}.json"
         ).write_text(_json.dumps(doc, ensure_ascii=False), encoding="utf-8")

    _B11 = ("b0", "b0b", "b0c", "b0d", "b1", "b2", "b3", "b4", "b7", "b8", "b9")
    _ST_OK = [(i, "ok") for i in _B11]
    _ST_FAIL = [("b0", "ok"), ("b0b", "ok"), ("b0c", "ok"), ("b0d", "ok"),
                ("b1", "fail"), ("b2", "skipped(上游失败 b1)"),
                ("b3", "skipped(上游失败 b1)"), ("b4", "skipped(上游失败 b1)"),
                ("b7", "skipped(上游失败 b1)"), ("b8", "fail"), ("b9", "fail")]
    _GATE_OK = {"day": "2026-11-20", "n": 522, "min": 500, "ok": True}

    def _mk_batch_then(states, *, n_idle=3, tail_batch=(), b5_stamps=()):
        """`[批处理轮] + N 个 0 步轮 + (可选)更晚的批处理轮 + (可选)b5 通道轮`（stamp 递增）。"""
        def b(root):
            _ledger_batch(root, "2026-11-21T15:15:03", states)
            for k in range(n_idle):
                _ledger0(root, f"2026-11-22T{k:02d}:37:03", verdict="SKIP(busy)")
            for st_, sts_ in tail_batch:
                _ledger_batch(root, st_, sts_)
            for st_ in b5_stamps:
                _ledger_ids(root, st_, ["b5", "b5b", "b6", "b8"], elapsed=1472.1)
        return b

    s17, d17 = _run(_mk_batch_then(_ST_FAIL), gate_state=_GATE_OK)
    cases.append(("C13⑰ **负例①**：11 步批处理轮 FAIL（b1 失败 / b2b3b4b7 skipped）+ 其后 3 个 0 步轮"
                  " + 库内该日**已齐** ⇒ **仍 FAIL**（改前这里假绿 PASS —— 本单病灶）",
                  s17 == "FAIL" and "没有推进" in d17, f"{s17}｜{d17[:200]}"))
    s18, d18 = _run(_mk_batch_then([(i, ("fail" if i == "b8" else "ok")) for i in _B11]),
                    gate_state=_GATE_OK)
    cases.append(("C13⑱ **防自指**：数据步**全 ok**、只有 b8（离线质检=本文件）红 + 3 个 0 步轮"
                  " ⇒ **PASS**（用整轮 verdict 判成败会永久红）",
                  s18 == "PASS", f"{s18}｜{d18[:200]}"))
    s19, d19 = _run(_mk_batch_then(_ST_FAIL, n_idle=9), gate_state=_GATE_OK)
    cases.append(("C13⑲ 同一 FAIL 轮 + 其后 **9 个** 0 步轮（> C13_ROUNDS=6 份浅窗）⇒ **仍 FAIL**"
                  "（深扫窗口 `C13_SCAN` 份；浅窗里已一个实质轮都没有）",
                  s19 == "FAIL" and "没有推进" in d19, f"{s19}｜{d19[:200]}"))
    s20, d20 = _run(_mk_batch_then(_ST_FAIL, tail_batch=[("2026-11-23T15:15:03", _ST_OK)]),
                    gate_state=_GATE_OK)
    cases.append(("C13⑳ 后来的批处理轮**真推进**（数据步全 ok）⇒ PASS（新证据可以翻案，旧的 FAIL 不再算）",
                  s20 == "PASS", f"{s20}｜{d20[:200]}"))
    s21, d21 = _run(_mk_batch_then(_ST_FAIL, b5_stamps=("2026-11-22T11:15:05",
                                                        "2026-11-22T15:15:05",
                                                        "2026-11-23T00:00:05")),
                    gate_state=_GATE_OK)
    cases.append(("C13㉑ FAIL 轮 + 其后 3 个 **b5 补跑通道轮**（设计内无 c1）+ 库内已齐 ⇒ **仍 FAIL**"
                  "（通道轮是另一条链，不是批处理推进证据）",
                  s21 == "FAIL" and "没有推进" in d21, f"{s21}｜{d21[:200]}"))
    cases.append(("C13㉒ 形态窗口没被放宽（深扫窗口 ≥ 240 份 > 浅窗 6 份；stall 仍 ≤ 3）",
                  C13_SCAN >= 240 and C13_SCAN > C13_ROUNDS and C13_STALL <= 3,
                  f"scan={C13_SCAN} rounds={C13_ROUNDS} stall={C13_STALL}"))

    # ㉓~㉖ 2026-11-24（**C13 假红** · 台账分两类）：批处理步集的**正常载体**是
    #   `机械_cryptobatch_*.json`（文件名前缀 = `日更机械.py` 写盘时的 phase 名；08:30 主跑与
    #   中断后的 catchup 都落这一类），`机械_crypto_*` 只有"闸开的全量小时轮"才是批处理形态。
    #   现场（11-24 02:4x 离线全档）：11-23T09:21 的 cryptobatch 轮 b0~b7/b9 全 rc=0、库内 11-22
    #   已齐 522 只，但 C13 因**整类不可见**而锚在 11-21T15:15 ⇒ 报「链没在推进」。
    #   负例化身（任一条回退 ⇒ 本组必红）：
    #     · glob 改回只 `机械_crypto_*.json` ⇒ ㉓ 红（假红）、㉕ 绿（假绿）；
    #     · 混排改回 `sorted()` 文件名 ⇒ ㉔ 红（窗口取错）；
    #     · 去掉 `manual` 排除 ⇒ ㉖ 红（锚点落到人工轮上）；
    #     · 把批处理轮也塞进 1800s 墙钟 ⇒ ㉓ 红（该轮实测 4314s）。
    _ST_OK8 = [(i, ("fail" if i == "b8" else "ok")) for i in _B11]   # 真实 09:21 形态：只 b8 红

    def _mk_merge():
        """`[11-21T15:15 --phase crypto 全量轮 FAIL] + 3 个 0 步轮 + [11-23T09:21 cryptobatch 轮 数据步全 ok]`。"""
        def b(root):
            _ledger_batch(root, "2026-11-21T15:15:03", _ST_FAIL)
            for k in range(3):
                _ledger0(root, f"2026-11-22T{k:02d}:37:03", verdict="SKIP(busy)")
            _ledger_batch(root, "2026-11-23T09:21:50", _ST_OK8, phase="cryptobatch",
                          elapsed=4314.1)          # 真实现场墙钟（> 1800s）
        return b

    s23, d23 = _run(_mk_merge(), gate_state=_GATE_OK)
    cases.append(("C13㉓ **本单病灶**：最近一次真推进轮在 `机械_cryptobatch_*`（11-23T09:21，数据步全 ok）"
                  " ⇒ **PASS**（改前该类整类不可见 ⇒ 锚在 11-21 的全量轮 ⇒ 假红 FAIL）；"
                  "该轮墙钟 4314s **不触发**小时链的 1800s 判据",
                  s23 == "PASS" and "最近一次批处理轮 11-23T09:21" in d23, f"{s23}｜{d23[:240]}"))

    def _mk_order():
        """5 份台账**两类交错**（crypto 与 cryptobatch 交替），用于验"按时间戳混排"取窗口。"""
        def b(root):
            _ledger_batch(root, "2026-11-22T11:00:03", _ST_OK)
            _ledger_batch(root, "2026-11-22T15:15:03", _ST_OK, phase="cryptobatch")
            _ledger_batch(root, "2026-11-23T09:21:50", _ST_OK, phase="cryptobatch")
            _ledger_batch(root, "2026-11-23T11:15:03", _ST_OK)
            _ledger_batch(root, "2026-11-23T15:15:03", _ST_OK)
        return b

    with _tf.TemporaryDirectory() as _dord:
        _mk_order()(_dord)
        _got3 = [r["ts"][5:16] for r in c1_progress(rounds=3, root=_dord)["rounds"]]
    cases.append(("C13㉔ 两类台账**按时间戳混排**取窗口（`rounds=3` ⇒ 末 3 轮 = 11-23T09:21/11:15/15:15）。"
                  "按文件名 `sorted()` 会把 `机械_crypto_` 整类排在前面（`_`0x5F < `b`0x62）"
                  "⇒ 取到 11-22T11:00 并漏掉 11-23T09:21",
                  _got3 == ["11-23T09:21", "11-23T11:15", "11-23T15:15"], f"{_got3}"))

    def _mk_cb_fail():
        """深扫里**只有** `机械_cryptobatch_*` 且该轮数据步失败（b1 fail / b2b3b4b7 skipped）。"""
        def b(root):
            _ledger0(root, "2026-11-22T15:15:03", verdict="SKIP(busy)")
            _ledger_batch(root, "2026-11-23T09:21:50", _ST_FAIL, phase="cryptobatch",
                          elapsed=4314.1)
        return b

    s25, d25 = _run(_mk_cb_fail(), gate_state=_GATE_OK)
    cases.append(("C13㉕ **反证不是洗白**：唯一一类可见轮是 `机械_cryptobatch_*` 且它**数据步失败**"
                  " + 库内该日已齐 ⇒ **FAIL**（改前：该类不可见 ⇒ idle ⇒ 改问库内 ⇒ 假绿 PASS）",
                  s25 == "FAIL" and "没有推进" in d25, f"{s25}｜{d25[:240]}"))

    _ST_MANUAL = [(i, ("ok" if i == "b0" else "skipped(人工)")) for i in _B11]

    def _mk_manual_after():
        """11-21 FAIL 全量轮 + 其后一轮**人工 `--only`**（`skipped(人工)`，2026-11-13/17/18/19 有实测）。"""
        def b(root):
            _ledger_batch(root, "2026-11-21T15:15:03", _ST_FAIL)
            _ledger_batch(root, "2026-11-23T03:16:48", _ST_MANUAL, phase="cryptobatch",
                          elapsed=1197.9)
        return b

    s26, d26 = _run(_mk_manual_after(), gate_state=_GATE_OK)
    cases.append(("C13㉖ 人工 `--only` 轮（`skipped(人工)`）**不占位、也不洗白**：锚点仍是 11-21 的真 FAIL "
                  "⇒ **FAIL**（去掉 `manual` 排除 ⇒ 锚点落到人工轮上、`skipped(人工)` 步被当成失败）",
                  s26 == "FAIL" and "批处理形态轮** 11-21T15:15" in d26, f"{s26}｜{d26[:240]}"))
    return cases


def _selftest_c14_cases() -> list:
    """C14 的**能变红**回归（DEF-20261026-21 判据②）。纯函数 + 内存 DuckDB（不连 lake）。

    负例化身：
      · 去掉"短存"这条 ⇒ ① 会变绿；· 把 `zero_active` 也算成"停更只报事实" ⇒ ② 会变绿；
      · 把 `C14_MAX_DIFF_FRAC` 调大到 0.5 ⇒ ④ 会变绿。
    """
    import datetime as _dt                                           # noqa: PLC0415
    cases: list = []

    def _agg(**kw):
        base = {"freq": "1h", "day": "2026-10-26", "units": 3, "pos_units": 3,
                "led_rows": 72, "lake_rows": 72, "short_units": 0, "zero_active": 0,
                "zero_stale": 0, "led_zero": 0, "over_units": 0}
        base.update(kw)
        return base

    g1 = import_log_reconcile([_agg(short_units=1, lake_rows=48)])
    cases.append(("C14① 账本说 72 行、库里只有 48 行（**短存**）⇒ FAIL 且点名档×日",
                  g1["status"] == "FAIL" and "短存" in g1["detail"], g1["detail"][:130]))
    g2 = import_log_reconcile([_agg(zero_active=1, lake_rows=48)])
    cases.append(("C14② 活跃标的**整日全缺**（账本记 ok）⇒ FAIL",
                  g2["status"] == "FAIL" and "整日全缺" in g2["detail"], g2["detail"][:130]))
    g3 = import_log_reconcile([_agg(zero_stale=27, led_zero=9, over_units=3)])
    cases.append(("C14③ 停更标的的 0 行 / 账本 ok 但 rows=0 / 库里多于账本 ⇒ **只报事实**不判红",
                  g3["status"] == "PASS" and "C7 管" in g3["detail"], g3["detail"][:150]))
    g4 = import_log_reconcile([_agg(led_rows=1000, lake_rows=970)])
    cases.append(("C14④ (档,日) 汇总差 30/1000 = 3% > 1% ⇒ FAIL（缺陷单建议的汇总口径）",
                  g4["status"] == "FAIL" and "汇总差" in g4["detail"], g4["detail"][:130]))
    g5 = import_log_reconcile([_agg(led_rows=1000, lake_rows=995)])
    cases.append(("C14⑤ 汇总差 0.5% ≤ 1% 且无短存单位 ⇒ PASS（不误报）",
                  g5["status"] == "PASS", g5["detail"][:130]))
    cases.append((f"C14⑥ 阈值没被放宽（汇总差线 ≤ {C14_MAX_DIFF_FRAC:.0%}、窗口 {C14_WINDOW_DAYS} 天）",
                  C14_MAX_DIFF_FRAC <= 0.01, f"max_diff_frac={C14_MAX_DIFF_FRAC}"))

    # ⑦ 真 SQL 路径：内存库里造 3 只 × 2 日 1h，账本都记 ok；**删掉某只某日** ⇒ 必须 FAIL；
    #    补回 ⇒ 必须 PASS。这条同时钉住"窗口/活跃标的判定"这两处 SQL 口径。
    import duckdb as _dd                                             # noqa: PLC0415
    d_hi = datetime.now(timezone.utc).date() - timedelta(days=1)
    d_lo = d_hi - timedelta(days=1)

    def _mk14(drop=False):
        c = _dd.connect()
        c.execute("CREATE TABLE kline (symbol VARCHAR, freq VARCHAR, ts TIMESTAMP)")
        c.execute("CREATE TABLE import_log (dataset VARCHAR, symbol VARCHAR, freq VARCHAR, "
                  "trade_date DATE, rows BIGINT, status VARCHAR, created_at TIMESTAMP)")
        ins, led = [], []
        for s in ("AAAUSDT", "BBBUSDT", "CCCUSDT"):
            for d in (d_lo, d_hi):
                led.append(("kline", s, "1h", d, 24, "ok",
                            _dt.datetime.combine(d, _dt.time(1, 0))))
                if drop and s == "CCCUSDT" and d == d_hi:
                    continue                                     # 🔴 整日凭空消失
                for h in range(24):
                    ins.append((s, "1h", _dt.datetime.combine(d, _dt.time(h, 0))))
        if ins:
            c.executemany("INSERT INTO kline VALUES (?,?,?)", ins)
        c.executemany("INSERT INTO import_log VALUES (?,?,?,?,?,?,?)", led)
        return c

    for label, drop, want in (
            ("C14⑦ 库里少了一只标的的一整天（账本仍记 ok 24 行）⇒ **真 SQL** 判据必须 FAIL",
             True, "FAIL"),
            ("C14⑦' 数据齐 ⇒ 真 SQL 判据 PASS（不误报）", False, "PASS")):
        con = _mk14(drop)
        rep = Report()
        try:
            c14_ledger_lake(con, rep)
        finally:
            con.close()
        got = rep.checks[0]
        cases.append((label, got["status"] == want, f"{got['status']}｜{got['detail'][:130]}"))
    return cases


def _selftest_c17_cases() -> list:
    """C17 的**能变红**回归（DEF-20261031-09 acceptance ①，规格见 `工作区/缺陷单清理_20261101/C2/C4b_规格交接.md` §4）。

    为什么必须是"两侧独立比对"：既有 `selfcheck` C4 只读 `intraday_positions`（magic 不写）
    ⇒ **恒绿**，而同轮 C8 报"持仓 4 只 ✓" ⇒ 自相矛盾。本组用例把
    「策略说了什么（targets_full）」与「台账里还有什么（持仓快照）」分开喂进去。

    负例化身（任一条回退，下面就有用例变红）：
      · 把 ① 的比对换成"只看事件仓有没有 `planned_exit_ms`"（= 旧 selfcheck C4 口径）
        ⇒ ①⑤ 变绿 ⇒ 红；
      · 把 `targets_full` 缺失当成"没有持仓 ⇒ 绿"⇒ ④ 红；
      · 把"策略没表态"直接算进 ① ⇒ ⑤ 红（会误报）；
      · 把腿寿命判定删掉 ⇒ ② 红；把空仓期判红 ⇒ ⑥ 红。
    """
    import datetime as _d17                                        # noqa: PLC0415
    now_ms = 1_790_000_000_000                                     # 固定时刻（用例可复现）
    iso = lambda ms: _d17.datetime.fromtimestamp(  # noqa: E731
        ms / 1000, tz=_d17.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    life = MAGIC_LEG_LIFE_MS                                       # 24h
    cases: list = []

    def _rec(tf, *, absent=(), age_min=0):
        return {"ts": iso(now_ms - int(age_min * 60_000)),
                "targets": len(tf), "gross": 0.5, "planned": 0, "placed": 0,
                "exec_on": True, "dry": False,
                "targets_full": {k: float(v) for k, v in tf.items()},
                "targets_zero": sum(1 for v in tf.values() if abs(float(v)) <= 1e-9),
                "targets_absent_symbols": list(absent)}

    # ① 目标=0/缺失 却仍有仓 ⇒ 红「该平没平」
    g1 = magic_position_gap(_rec({"AAAUSDT": 0.2}), [("BTCUSDT", 0.05)],
                            now_ms=now_ms, entry_ms={"BTCUSDT": now_ms}, leg_life_ms=life)
    cases.append(("C17① 🔴 持仓 BTCUSDT 而本轮 targets_full 里没有它 ⇒ **FAIL 且点名**"
                  "「目标=0 仍有仓（该平没平）」",
                  g1["status"] == "FAIL" and "BTCUSDT" in g1["detail"]
                  and "该平没平" in g1["detail"], f"{g1['status']}｜{g1['detail'][:120]}"))
    # ①' 显式 0 权重（防御：万一 targets_full 落了 0）
    g1b = magic_position_gap(_rec({"BTCUSDT": 0.0}), [("BTCUSDT", 0.05)],
                             now_ms=now_ms, entry_ms={"BTCUSDT": now_ms}, leg_life_ms=life)
    cases.append(("C17①' 目标权重显式 0.0 仍有仓 ⇒ 同样 FAIL（0 ≠ 持有）",
                  g1b["status"] == "FAIL" and "该平没平" in g1b["detail"],
                  f"{g1b['status']}｜{g1b['detail'][:110]}"))
    # ② 超腿寿命 ⇒ 红「超寿命」，叙述含已持时长
    g2 = magic_position_gap(_rec({"BTCUSDT": 0.2}), [("BTCUSDT", 0.05)],
                            now_ms=now_ms, entry_ms={"BTCUSDT": now_ms - 3 * life},
                            leg_life_ms=life)
    cases.append(("C17② 🔴 持仓时长 3×腿寿命（目标正常）⇒ **FAIL 且叙述「超寿命」+ 已持时长**",
                  g2["status"] == "FAIL" and "超寿命" in g2["detail"] and "72.0h" in g2["detail"],
                  f"{g2['status']}｜{g2['detail'][:130]}"))
    # ②' 宽限生效：刚过寿命但在宽限内 ⇒ 不判（防误报）
    g2b = magic_position_gap(_rec({"BTCUSDT": 0.2}), [("BTCUSDT", 0.05)],
                             now_ms=now_ms, entry_ms={"BTCUSDT": now_ms - life - 60_000},
                             leg_life_ms=life, grace_ms=4 * 3_600_000)
    cases.append(("C17②' 刚过寿命但仍在**宽限**内（+4h）⇒ PASS（不误报）",
                  g2b["status"] == "PASS", f"{g2b['status']}｜{g2b['detail'][:110]}"))
    # ③ 正常（防"永远红"）：2 只持仓都在目标内、刚入场
    g3 = magic_position_gap(_rec({"AAAUSDT": 0.2, "BBBUSDT": 0.3}),
                            [("AAAUSDT", 0.1), ("BBBUSDT", 0.2)],
                            now_ms=now_ms,
                            entry_ms={"AAAUSDT": now_ms - 60_000, "BBBUSDT": now_ms - 120_000},
                            leg_life_ms=life)
    cases.append(("C17③ 持仓 2 只均在目标内且未超寿命 ⇒ **PASS** 且叙述写清"
                  "「均在目标内、无超寿命」（防判据永远红）",
                  g3["status"] == "PASS" and "均在目标内" in g3["detail"]
                  and "无超寿命" in g3["detail"], f"{g3['status']}｜{g3['detail'][:120]}"))
    # ④ 判据缺失（明细无 targets_full）⇒ 必须红，不许静默放过
    g4 = magic_position_gap({"ts": iso(now_ms), "targets": 40, "gross": 0.9},
                            [("BTCUSDT", 0.05)], now_ms=now_ms, leg_life_ms=life)
    cases.append(("C17④ 🔴 明细**没有 targets_full**（现场旧形状）⇒ **FAIL**「无法判定」"
                  "（不许判绿含糊过去）",
                  g4["status"] == "FAIL" and "无法判定" in g4["detail"]
                  and "targets_full" in g4["detail"], f"{g4['status']}｜{g4['detail'][:120]}"))
    # ④' 连轮明细都读不到 ⇒ 红
    g4b = magic_position_gap(None, [("BTCUSDT", 0.05)], now_ms=now_ms, leg_life_ms=life)
    cases.append(("C17④' 读不到轮明细 ⇒ FAIL（判据缺失 ≠ 通过）",
                  g4b["status"] == "FAIL" and "无法判定" in g4b["detail"],
                  f"{g4b['status']}｜{g4b['detail'][:100]}"))
    # ⑤ 「策略没表态」不算 ①：单独叙述 + WARN（不误报成"该平没平"）
    g5 = magic_position_gap(_rec({"AAAUSDT": 0.2}, absent=["CCCUSDT"]),
                            [("CCCUSDT", 0.05)], now_ms=now_ms,
                            entry_ms={"CCCUSDT": now_ms}, leg_life_ms=life)
    cases.append(("C17⑤ 持仓标的不在策略表态集合（`targets_absent_symbols`）⇒ **WARN** 且"
                  "叙述「未表态/需人工确认」，**不算①（目标=0 仍有仓）**（不误报）",
                  g5["status"] == "WARN" and "未表态" in g5["detail"]
                  and g5["no_target"] == [] and g5["absent"] == ["CCCUSDT"],
                  f"{g5['status']}｜no_target={g5['no_target']} absent={g5['absent']}"))
    # ⑥ 空仓期（策略明确全 0 目标）⇒ 绿，且叙述写明"策略明确空仓"
    g6 = magic_position_gap(_rec({}), [], now_ms=now_ms, leg_life_ms=life)
    cases.append(("C17⑥ 空仓期（targets 非零 0 只 + 无持仓快照）⇒ **PASS** 且叙述"
                  "「策略明确空仓」（不许常红）",
                  g6["status"] == "PASS" and "策略明确空仓" in g6["detail"],
                  f"{g6['status']}｜{g6['detail'][:110]}"))
    # ⑦ `magic_entry_ms`：连续段起点 = 入场时刻；段一断就停（别把旧持仓算进来）
    rr = [{"ts": iso(now_ms - 3_600_000 * 5), "targets_full": {"AAAUSDT": 0.2}},
          {"ts": iso(now_ms - 3_600_000 * 4), "targets_full": {"AAAUSDT": 0.2}},
          {"ts": iso(now_ms - 3_600_000 * 3), "targets_full": {"AAAUSDT": 0.2, "BBBUSDT": 0.1}},
          {"ts": iso(now_ms - 3_600_000 * 2), "targets_full": {"BBBUSDT": 0.1}},
          {"ts": iso(now_ms - 3_600_000 * 1), "targets_full": {"BBBUSDT": 0.1}}]
    em = magic_entry_ms(rr)
    cases.append(("C17⑦ `magic_entry_ms`：BBBUSDT 段起点 = 3 小时前；AAAUSDT 中途出场 ⇒ **不在**返回值里"
                  "（段断了就不再更新/不残留）",
                  em.get("BBBUSDT") == now_ms - 3_600_000 * 3 and "AAAUSDT" not in em,
                  f"{ {k: iso(v) for k, v in em.items()} }"))
    return cases


def _selftest_c16_cases() -> list:
    """C16 的**能变红**回归（DEF-20261029-05 验收："删掉某天某档 20% 行必须报红"）。

    为什么必须做成"内存库里真跑判据"而不是只测常量：C16 的全部价值在于
    **它能不能看见「这一天这一档只剩多少只标的」** —— 口径错了（参考基数取错、把 UTC 今天
    也算进去、漏掉统计族、阈值形同虚设）时，纯函数再对也是假判据。

    负例化身（任一条回退，下面就有用例变红）：
      · 把 `n < min_ratio * ref` 改成 `if False`（或把阈值从 90% 放宽到 50%）⇒ ②③ 红；
      · 把统计族（funding/open_interest/long_short/taker_ratio）从 `spec` 里删掉 ⇒ ③ 红；
      · 把窗口从「近 N 天且 < UTC 今天」改回"含今天" ⇒ ④ 红（今天只有 1 只 ⇒ 0.2% 必然红）；
      · 把 `C16_GRACE_UNTIL` 往后推 / 把 `C16_DAYS` 调小 ⇒ ⑤ 红。
    """
    import datetime as _d16                                        # noqa: PLC0415
    import duckdb as _dd16                                         # noqa: PLC0415

    FREQS = ("1m", "5m", "15m", "30m", "1h", "4h", "8h", "1d")
    STATS = (("funding", "funding_time"), ("open_interest", "ts"),
             ("long_short", "ts"), ("taker_ratio", "ts"))
    N_SYM, N_DAYS = 500, 7

    def _mk_c16(*, drop=None, stat_drop=None, today_syms=0, empty_meta=False,
                m5_drop=None):
        """造一份"近 N 天 × 8 档 + 4 统计族"的内存库；`drop=(freq, 距今天数, 比例)` 删行。"""
        c = _dd16.connect()
        c.execute("CREATE TABLE symbol_meta (symbol VARCHAR, onboard_date TIMESTAMP)")
        c.execute("CREATE TABLE kline (symbol VARCHAR, freq VARCHAR, ts TIMESTAMP)")
        for t, col in STATS:
            c.execute(f"CREATE TABLE {t} (symbol VARCHAR, {col} TIMESTAMP)")
        # DEF-20261120-12：`metrics_5m` 进了 spec ⇒ 夹具必须有这张表（否则 C16 会报「查不动」）。
        # 表形与生产一致的关键点：`period` 是**列**（同一天多粒度共存），键 (symbol, period, ts)。
        c.execute("CREATE TABLE metrics_5m (symbol VARCHAR, period VARCHAR, ts TIMESTAMP)")
        today = _d16.datetime.now(_d16.timezone.utc).date()
        syms = [f"S{i:04d}USDT" for i in range(N_SYM)]
        if not empty_meta:
            c.executemany("INSERT INTO symbol_meta VALUES (?, NULL)", [(s,) for s in syms])
        days = [today - _d16.timedelta(days=i) for i in range(1, N_DAYS + 1)]
        # 全量铺满：8 档 × 7 天 × 500 只 = 28,000 行；4 张统计族同量 ⇒ 内存库秒级
        st = ",".join(f"('{s}')" for s in syms)
        ds = ",".join(f"(DATE '{d}')" for d in days)
        fq = ",".join(f"('{f}')" for f in FREQS)
        c.execute(f"INSERT INTO kline SELECT s.sym, f.freq, CAST(d.d AS TIMESTAMP) "
                  f"FROM (VALUES {st}) s(sym), (VALUES {fq}) f(freq), (VALUES {ds}) d(d)")
        for t, _col in STATS:
            c.execute(f"INSERT INTO {t} SELECT s.sym, CAST(d.d AS TIMESTAMP) "
                      f"FROM (VALUES {st}) s(sym), (VALUES {ds}) d(d)")
        # `metrics_5m` 铺满（整天缺的用例在后面按天删）
        c.execute(f"INSERT INTO metrics_5m SELECT s.sym, '5m', CAST(d.d AS TIMESTAMP) "
                  f"FROM (VALUES {st}) s(sym), (VALUES {ds}) d(d)")
        if m5_drop is not None:
            # DEF-20261120-12 回归：整张 metrics_5m 某日缺整天（不是少几行 —— 是 0 只）
            _d5 = today - _d16.timedelta(days=m5_drop)
            c.execute("DELETE FROM metrics_5m WHERE CAST(ts AS DATE)=CAST(? AS DATE)", [_d5])
        for _freq, _back, _frac in ([drop] if drop else []):
            _d = today - _d16.timedelta(days=_back)
            _n = int(round(N_SYM * _frac))
            c.execute("DELETE FROM kline WHERE freq=? AND CAST(ts AS DATE)=CAST(? AS DATE) "
                      "AND symbol IN (SELECT symbol FROM symbol_meta ORDER BY symbol LIMIT ?)",
                      [_freq, _d, _n])
        for _tab, _back, _frac in ([stat_drop] if stat_drop else []):
            _d = today - _d16.timedelta(days=_back)
            _col = dict(STATS)[_tab]
            _n = int(round(N_SYM * _frac))
            c.execute(f"DELETE FROM {_tab} WHERE CAST({_col} AS DATE)=CAST(? AS DATE) "
                      f"AND symbol IN (SELECT symbol FROM symbol_meta ORDER BY symbol LIMIT ?)",
                      [_d, _n])
        if today_syms:                       # UTC **今天**只有 today_syms 只 ⇒ 判据必须不看今天
            for f in FREQS:
                c.execute("INSERT INTO kline SELECT symbol, ?, CAST(? AS TIMESTAMP) "
                          "FROM symbol_meta ORDER BY symbol LIMIT ?",
                          [f, today, today_syms])
        return c, today

    def _run16(con, **kw):
        r = Report()
        c16_day_coverage(con, r, **kw)
        return r.checks[0]

    cases: list = []
    # ① 数据齐 ⇒ PASS（同时证明参考基数取的是 symbol_meta 的 500 只）
    c, today = _mk_c16(today_syms=1)
    ok = _run16(c)
    cases.append(("C16① 全覆盖 + UTC 今天只有 1 只 ⇒ PASS（今天永远不完整，判它没意义）",
                  ok["status"] == "PASS" and "参考基数 = 500 只" in ok["detail"],
                  f"{ok['status']}｜{ok['detail'][:120]}"))
    c.close()

    # ② **验收本体**：删掉某天某档 20% 行（500→400 = 80% < 90%）⇒ 必须报红（宽限期外 ⇒ FAIL）
    c, today = _mk_c16(drop=("1h", 2, 0.20))
    bad = _run16(c, grace_until="2026-01-01")           # 宽限期已过 ⇒ 转 FAIL
    cases.append(("C16② 🔴 删掉某天 1h 档 20% 标的（400/500 = 80% < 90%）⇒ **FAIL 且点名 kline/1h**",
                  bad["status"] == "FAIL" and "kline/1h" in bad["detail"] and "80%" in bad["detail"],
                  f"{bad['status']}｜{bad['detail'][:160]}"))
    c.close()

    # ③ 统计族同等对待（30 天墙，漏一天永久不可再生 ⇒ 比 kline 更急）
    c, today = _mk_c16(stat_drop=("open_interest", 1, 0.20))
    bad3 = _run16(c, grace_until="2026-01-01")
    cases.append(("C16③ 统计族 `open_interest` 某天少 20% ⇒ 同样 FAIL 且点名（4 族必须在判据里）",
                  bad3["status"] == "FAIL" and "open_interest" in bad3["detail"],
                  f"{bad3['status']}｜{bad3['detail'][:160]}"))
    c.close()

    # ④ 窗口口径：今天只有 1 只 ≠ 缺口（若把今天算进来，500 只里 1 只 = 0.2% 必然红）
    c, today = _mk_c16(drop=("1h", 2, 0.20), today_syms=1)
    bad4 = _run16(c, grace_until="2026-01-01")
    cases.append(("C16④ 判据**不含 UTC 今天**：今天只有 1 只不是缺口（否则本条会多报 12 个单元）",
                  "1 个" in bad4["detail"] and bad4["detail"].count("低于") == 1,
                  f"{bad4['status']}｜{bad4['detail'][:160]}"))
    c.close()

    # ⑤ 宽限期内外：同一读数在宽限期内是 WARN（≠ PASS），过期转 FAIL
    c, today = _mk_c16(drop=("8h", 3, 0.20))
    warn = _run16(c)                                     # 缺省宽限期（2026-11-12 起转 FAIL）
    cases.append(("C16⑤ 同一缺口在**宽限期内**记 WARN（不是 PASS）、过期 FAIL，且 detail 写清转红日",
                  warn["status"] in ("WARN", "FAIL")
                  and (warn["status"] == "FAIL" or C16_GRACE_UNTIL in warn["detail"]),
                  f"{warn['status']}｜{warn['detail'][-90:]}"))
    c.close()

    # ⑧⑨⑩ DEF-20261120-12：`metrics_5m` 必须在 spec 里 —— **整天缺失必须看得见**。
    #    事故形状（2026-11-20）：11-19 的 metrics_5m 事实层/湖都没有，而 C16 只查 12 个
    #    (数据集×档) ⇒ PASS 84/84。现在加进 spec 后，本组用例就是"能不能看见它"的钉子。
    c, today = _mk_c16()
    _d_cut = today - _d16.timedelta(days=5)          # 距今 5 天 > C16_PENDING_DAYS ⇒ 真缺
    c.execute("DELETE FROM metrics_5m WHERE CAST(ts AS DATE)=CAST(? AS DATE)", [_d_cut])
    m5_bad = _run16(c, grace_until="2026-01-01")
    cases.append(("C16⑫ 🔴 `metrics_5m` 整天缺（距今 5 天 > 待补窗）⇒ **FAIL 且点名 metrics_5m**"
                  "（此前 spec 里没有它 ⇒ 恒绿）",
                  m5_bad["status"] == "FAIL" and "metrics_5m" in m5_bad["detail"],
                  f"{m5_bad['status']}｜{m5_bad['detail'][:160]}"))
    c.close()

    c, today = _mk_c16()
    _d1 = today - _d16.timedelta(days=1)             # 距今 1 天 ≤ 3 ⇒ 待补
    c.execute("DELETE FROM metrics_5m WHERE CAST(ts AS DATE)=CAST(? AS DATE)", [_d1])
    m5_pend = _run16(c, grace_until="2026-01-01")
    cases.append(("C16⑬ `metrics_5m` 只缺**昨天**（≤3 天待补窗）⇒ WARN「待补」而**不是** FAIL"
                  "（源侧发布滞后 ≠ 缺陷，DEF-20261120-09 口径）",
                  m5_pend["status"] == "WARN" and "待补" in m5_pend["detail"]
                  and "metrics_5m" in m5_pend["detail"],
                  f"{m5_pend['status']}｜{m5_pend['detail'][:160]}"))
    c.close()

    c, today = _mk_c16()
    _ok_m5 = _run16(c, grace_until="2026-01-01")
    cases.append(("C16⑭ 补上（metrics_5m 齐全）⇒ PASS（证明⑧⑨不是恒红，是**看得见**）",
                  _ok_m5["status"] == "PASS", f"{_ok_m5['status']}｜{_ok_m5['detail'][:120]}"))
    c.close()

    # ⑮ **反向控制（lead 2026-11-20 要的那条）**：同一份"metrics_5m 整天缺 5 天前"夹具，
    #    把 spec 里的 `metrics_5m` 拿掉 ⇒ 必须变 PASS。证明确实是 spec 那一条在抓，
    #    而不是别的数据集/别的分支顺手把它碰红了（不然 ⑫ 的"红"没有归因）。
    c, today = _mk_c16()
    _d_cut2 = today - _d16.timedelta(days=5)
    c.execute("DELETE FROM metrics_5m WHERE CAST(ts AS DATE)=CAST(? AS DATE)", [_d_cut2])
    _spec_wo_m5 = [x for x in C16_SPEC if x[0] != "metrics_5m"]
    _c16_wo = _run16(c, grace_until="2026-01-01", spec=_spec_wo_m5)
    cases.append(("C16⑮ 🔴 同一夹具把 spec 里的 `metrics_5m` 拿掉 ⇒ **PASS**"
                  "（证明⑫的红是这条 spec 抓的，不是别的东西在抓）",
                  _c16_wo["status"] == "PASS" and "metrics_5m" not in _c16_wo["detail"],
                  f"{_c16_wo['status']}｜{_c16_wo['detail'][:160]}"))
    c.close()

    # ⑥ 阈值/窗口/宽限期**不许被放宽**（任一被松 ⇒ ②③ 的形状就绿了）
    cases.append(("C16⑥ 阈值没被放宽（≥90% 覆盖、≥7 天窗、宽限期不晚于 2026-11-12）",
                  C16_MIN_RATIO >= 0.90 and C16_DAYS >= 7 and C16_GRACE_UNTIL <= "2026-11-12",
                  f"ratio={C16_MIN_RATIO:.0%} days={C16_DAYS} grace={C16_GRACE_UNTIL}"))

    # ⑦ 参考基数取不到 ⇒ SKIP（**不许当通过**）
    c, today = _mk_c16(empty_meta=True)
    skip = _run16(c)
    cases.append(("C16⑦ symbol_meta 为空 ⇒ SKIP（参考基数不成立 ⇒ 不许当 PASS）",
                  skip["status"] == "SKIP", skip["detail"]))
    c.close()

    # ── 2026-11-10（lead 追加，期限 2026-11-12）：分母改成 `status='TRADING'` ────────────
    # B10 把退市标的也登记进 symbol_meta（522 TRADING + 136 SETTLING + 31 DELISTED_ARCHIVED）
    # ⇒ 旧口径 `count(*)` 隐含的"symbol_meta = 可交易集"不再成立。
    # 下面三条是**这次修正的正/负证据**（改回 `count(*)` ⇒ ⑧ 立刻红）。
    N_TR, N_SE = 7, 3

    def _mk_c16_status(*, settle_has_data=False, drop_trading=0, no_status_col=False):
        """造 10 只（7 TRADING + 3 SETTLING）的小库：TRADING 铺满 bar，退市标的默认**没有** bar。"""
        c = _dd16.connect()
        if no_status_col:
            c.execute("CREATE TABLE symbol_meta (symbol VARCHAR, onboard_date TIMESTAMP)")
        else:
            c.execute("CREATE TABLE symbol_meta (symbol VARCHAR, onboard_date TIMESTAMP, "
                      "status VARCHAR)")
        c.execute("CREATE TABLE kline (symbol VARCHAR, freq VARCHAR, ts TIMESTAMP)")
        for t, col in STATS:
            c.execute(f"CREATE TABLE {t} (symbol VARCHAR, {col} TIMESTAMP)")
        # DEF-20261120-12：`metrics_5m` 已在 C16 spec 里 ⇒ 本夹具也必须建表铺数
        # （否则判据报 `查不动:CatalogException` 升 severe —— 那是**对的**，
        #   但本组用例考的是分母口径，不该被"夹具缺表"污染）。
        c.execute("CREATE TABLE metrics_5m (symbol VARCHAR, period VARCHAR, ts TIMESTAMP)")
        today = _d16.datetime.now(_d16.timezone.utc).date()
        tr = [f"T{i}USDT" for i in range(N_TR)]
        se = [f"X{i}USDT" for i in range(N_SE)]
        # 🔴 批量 `INSERT ... SELECT`（**禁 executemany**：DuckLake 上 4320 行 157s vs 批量 0.04s，
        #    且可能静默不落库 —— 纪律见 `反模式扫描.py` 与 AGENTS「已知陷阱」5）。本处虽只是
        #    **内存夹具**（`_dd16.connect()`，不碰任何 lake），也照样改成批量写法：判据代码里不留
        #    "只有内存库才安全"的形态，免得被拷进写路径。改前 2 处 executemany 曾被
        #    「反模式扫描」判红（2026-11-12 夜，n_hits 20 / n_registered 18 ⇒ 这 2 处未登记）。
        if no_status_col:
            st = ",".join(f"('{s}')" for s in tr + se)
            c.execute(f"INSERT INTO symbol_meta SELECT s.sym, CAST(NULL AS TIMESTAMP) "
                      f"FROM (VALUES {st}) s(sym)")
        else:
            st = ",".join([f"('{s}','TRADING')" for s in tr]
                          + [f"('{s}','SETTLING')" for s in se])
            c.execute(f"INSERT INTO symbol_meta SELECT s.sym, CAST(NULL AS TIMESTAMP), s.st "
                      f"FROM (VALUES {st}) s(sym, st)")
        days = [today - _d16.timedelta(days=i) for i in range(1, N_DAYS + 1)]
        have = tr + (se if settle_has_data else [])
        st = ",".join(f"('{s}')" for s in have)
        ds = ",".join(f"(DATE '{d}')" for d in days)
        fq = ",".join(f"('{f}')" for f in FREQS)
        c.execute(f"INSERT INTO kline SELECT s.sym, f.freq, CAST(d.d AS TIMESTAMP) "
                  f"FROM (VALUES {st}) s(sym), (VALUES {fq}) f(freq), (VALUES {ds}) d(d)")
        for t, _col in STATS:
            c.execute(f"INSERT INTO {t} SELECT s.sym, CAST(d.d AS TIMESTAMP) "
                      f"FROM (VALUES {st}) s(sym), (VALUES {ds}) d(d)")
        c.execute(f"INSERT INTO metrics_5m SELECT s.sym, '5m', CAST(d.d AS TIMESTAMP) "
                  f"FROM (VALUES {st}) s(sym), (VALUES {ds}) d(d)")
        if drop_trading:                       # 让 N 只 TRADING 标的**整段没有 bar**
            gone = ",".join(f"'{s}'" for s in tr[:drop_trading])
            c.execute(f"DELETE FROM kline WHERE symbol IN ({gone})")
            for t, _col in STATS:
                c.execute(f"DELETE FROM {t} WHERE symbol IN ({gone})")
        return c, today

    # ⑧ **正向证据**：退市标的（SETTLING）**没有**近 7 天 bar 不该判缺 ——
    #    分母=7（TRADING）⇒ 7/7=100% PASS；改回 `count(*)`=10 ⇒ 7/10=70% ⇒ 假红。
    c, today = _mk_c16_status()
    ok8 = _run16(c, grace_until="2026-01-01")
    cases.append(("C16⑧ 🔴 分母 = `status='TRADING'`：退市标的(SETTLING)**没有**近 7 天 bar "
                  "**不判缺**（改回 `count(*)` ⇒ 7/10=70% ⇒ 本条红）",
                  ok8["status"] == "PASS" and "可交易标的 7 只" in ok8["detail"],
                  f"{ok8['status']}｜{ok8['detail'][:150]}"))
    c.close()

    # ⑨ **负向证据**：`status='TRADING'` 但**整段没数据** ⇒ 必须判缺（修正不许漏抓真缺）
    c, today = _mk_c16_status(drop_trading=1)      # 6/7 = 86% < 90%
    bad9 = _run16(c, grace_until="2026-01-01")
    cases.append(("C16⑨ 🔴 `status='TRADING'` 但某只**整段没有 bar** ⇒ 必须判缺"
                  "（6/7=86% < 90%，点名 kline 等；修正后不许漏抓）",
                  bad9["status"] == "FAIL" and "86%" in bad9["detail"]
                  and "kline" in bad9["detail"],
                  f"{bad9['status']}｜{bad9['detail'][:150]}"))
    c.close()

    # ⑩ 退市标的**有**数据也不影响判定（多算进分子只会更宽松；今天实测 0 例，见 C16 长注释）
    c, today = _mk_c16_status(settle_has_data=True)
    ok10 = _run16(c, grace_until="2026-01-01")
    cases.append(("C16⑩ 退市标的**有** bar 时照数（分母仍是 7 ⇒ 10/7 不负向），"
                  "且判词与 ⑧ 同口径",
                  ok10["status"] == "PASS" and "可交易标的 7 只" in ok10["detail"],
                  f"{ok10['status']}｜{ok10['detail'][:130]}"))
    c.close()

    # ⑪ 没有 status 列（旧库/夹具）⇒ 退回全表**且必须在判词里点名**（可见的降级，不是静默换口径）
    c, today = _mk_c16_status(no_status_col=True)
    ok11 = _run16(c, grace_until="2026-01-01")
    cases.append(("C16⑪ 旧库无 `status` 列 ⇒ 退回旧口径但**判词点名**「无 status 列」"
                  "（静默换口径 = 下一个人无从判断分母是什么）",
                  "无 status 列" in ok11["detail"] and ok11["status"] in ("PASS", "WARN",
                                                                         "FAIL"),
                  f"{ok11['status']}｜{ok11['detail'][:130]}"))
    c.close()
    # ⑫ DEF-20261120-12（2026-11-30 补的能变红回归）：spec 里**必须**含 metrics_5m。
    #    ① 某日整天 0 只且 >3 天 ⇒ 真缺 FAIL 并点名；
    #    ② ≤3 天 ⇒ 按 DEF-20261120-09 记 WARN「待补」并点名（不是跳过）；
    #    ③ 反向控制：把 metrics_5m 从 spec 拿掉 = 同一夹具变 PASS ⇒ 证明红确实来自它。
    _spec_no_m5 = tuple(x for x in C16_SPEC if x[0] != "metrics_5m")
    c, today = _mk_c16(m5_drop=5)
    bad12 = _run16(c, grace_until="2026-01-01")
    cases.append(("C16⑫a 🔴 `metrics_5m` 某日**整张表 0 只**（>3 天）⇒ C16 必须 FAIL 并点名 "
                  "metrics_5m（11-19 源侧 404 那天的形态；从 spec 里漏掉它 ⇒ 本条红）",
                  bad12["status"] == "FAIL" and "metrics_5m" in bad12["detail"]
                  and "0 只" in bad12["detail"],
                  f"{bad12['status']}｜{bad12['detail'][:160]}"))
    c.close()
    c, today = _mk_c16(m5_drop=2)
    warn12 = _run16(c, grace_until="2026-01-01")
    cases.append(("C16⑫b `metrics_5m` 某日整天 0 只但距今 ≤3 天 ⇒ 按 DEF-20261120-09 记 "
                  "**WARN「待补」并点名**（不许静默跳过/当 PASS）",
                  warn12["status"] == "WARN" and "metrics_5m" in warn12["detail"]
                  and "待补" in warn12["detail"],
                  f"{warn12['status']}｜{warn12['detail'][:160]}"))
    c.close()
    c, today = _mk_c16(m5_drop=5)
    ok12 = _run16(c, grace_until="2026-01-01", spec=_spec_no_m5)
    cases.append(("C16⑫c 反向控制：同一夹具把 `metrics_5m` 从 spec 拿掉 ⇒ 立刻 PASS"
                  "（证明 ⑫a 的红是它带来的，不是别的缺口）",
                  ok12["status"] == "PASS",
                  f"{ok12['status']}｜{ok12['detail'][:140]}"))
    c.close()
    return cases


# ---------------------------------------------------------------- C19 自证用例

def _selftest_c19_cases() -> list:
    """C19 的**纯函数**负例（2026-11-10）：**造旧水位 ⇒ 必红**，且不许误报。

    九例，每条都钉住一个具体的失败形态（标题即判据）：
      ① 满月 ⇒ PASS（基线：别把正常态判红）
      ② **造旧水位**：2026-10 只 27/31 天（= 体检当天的真实现状）⇒ 必 FAIL 且点名 10 月
      ③ **整月丢失**（中间某月一行没有）⇒ 必 FAIL 且打「整月缺」
      ④ 首月不满**豁免**（数据起点在月中：`funding_effective` 的 2019-09 只 21 天）⇒ PASS
      ⑤ 当月未物化**不算缺口**（月度任务在月界才跑）⇒ PASS
      ⑥ `symbol_meta` **造旧水位**（停在 40 天前）⇒ 必 **WARN**（不许 PASS）
      ⑦ 注册表漏标的（有 bar 但不在册）⇒ 必 **FAIL** 且点名那只标的
      ⑧ `updated_at` 读不出 ⇒ FAIL（fail-closed：判不了就判红）
      ⑨ 阈值/回看窗**没被放宽**（把 WARN 阈值抬到 >3 天就等于把"停更 9 天"重新洗绿）
    """
    import datetime as _d
    T = _d.date(2026, 11, 10)             # 体检当天（判据日）
    cases: list = []

    ok = {"2026-08": 31, "2026-09": 30, "2026-10": 31}
    st, de = c19_month_cover(ok, T)
    cases.append(("C19① 已收线月逐月满月 ⇒ PASS（基线：不误报）",
                  st == "PASS", f"{st}｜{de[:90]}"))

    cur = {"2026-08": 31, "2026-09": 30, "2026-10": 27}
    st, de = c19_month_cover(cur, T)
    cases.append(("C19② **造旧水位**：2026-10 只 27/31 天 ⇒ **必 FAIL** 且点名 2026-10",
                  st == "FAIL" and "2026-10" in de, f"{st}｜{de[:110]}"))

    hole = {"2026-08": 31, "2026-10": 31}          # 2026-09 整月没有
    st, de = c19_month_cover(hole, T)
    cases.append(("C19③ **整月丢失**（2026-09 一行没有）⇒ FAIL 且打「整月缺」",
                  st == "FAIL" and "整月缺" in de, f"{st}｜{de[:110]}"))

    st, de = c19_month_cover({"2019-09": 21, "2019-10": 31, "2019-11": 30},
                             _d.date(2019, 12, 5))
    cases.append(("C19④ 首月不满**豁免**（数据起点在月中：2019-09 只 21 天）⇒ PASS",
                  st == "PASS", f"{st}｜{de[:90]}"))

    st, de = c19_month_cover({"2026-09": 30, "2026-10": 31, "2026-11": 5}, T)
    cases.append(("C19⑤ 当月未物化**不算缺口**（11 月才 5 天）⇒ PASS",
                  st == "PASS", f"{st}｜{de[:90]}"))

    st, de = c19_symbol_meta_verdict(_d.date(2026, 10, 1), T, [])
    cases.append(("C19⑥ **造旧水位**：symbol_meta 停在 40 天前 ⇒ 必 **WARN**（不许 PASS）",
                  st == "WARN" and "40" in de, f"{st}｜{de[:110]}"))

    st, de = c19_symbol_meta_verdict(T, T, ["NEWUSDT"])
    cases.append(("C19⑦ 有 bar 但不在注册表 ⇒ 必 **FAIL** 且点名该标的",
                  st == "FAIL" and "NEWUSDT" in de, f"{st}｜{de[:110]}"))

    st, de = c19_symbol_meta_verdict(None, T, [])
    cases.append(("C19⑧ `updated_at` 读不出 ⇒ FAIL（fail-closed）",
                  st == "FAIL", f"{st}｜{de[:90]}"))

    cases.append(("C19⑨ 阈值未被放宽（symbol_meta WARN ≤3 天、注册表回看 ≥7 天）",
                  C19_SYMBOL_META_WARN_DAYS <= 3 and C19_REGISTRY_LOOKBACK_DAYS >= 7,
                  f"warn={C19_SYMBOL_META_WARN_DAYS}d lookback={C19_REGISTRY_LOOKBACK_DAYS}d"))
    return cases


def _selftest_c18e_cases() -> list:
    """C18e 的**滑窗遗忘**回归（2026-11-10）：七例，内存 DuckDB + 临时台账文件。

    病灶：C18b 是 14 天滚动窗 ⇒ 塌方日滑出窗口后**那盏红自己消失**（现场 6 天已全部滑出）。
    这一组钉住"记忆"的两件事：**记得住**（滑出去仍报）与**不静默**（条数进结论行 / 坏台账判红）。

    ⓵ 同一份数据跑两次：塌方日还在 14 天窗内 ⇒ C18b FAIL；再加 14 天把它挤出窗口 ⇒
       **C18b 变 PASS（这就是假绿）**，而 C18e 从台账复检 ⇒ **必须仍 FAIL 且点名那一天**；
    ⓶ 把那天的标的补回去 ⇒ C18e **PASS**，且台账条目**留着**（state=healed —— 掉历史不算遗忘）；
    ⓷ **整天没有行**（2026-10-22 形态）⇒ C18b **看不见**（它只 GROUP BY 有行的日子）⇒ C18e 必须报；
    ⓸ 首建回扫捡到的**历史遗留**（origin=bootstrap）⇒ 只 **WARN**，但**结论行必须带条数**；
       把 `C18E_HIST_OPEN_STATUS` 改成 FAIL ⇒ 本例变红 ⇒ 它不是静默开关；
    ⓹ 台账坏了 ⇒ **FAIL（fail-closed）**，不许当成"没红过"通过；
    ⓺ 合并**只增不删** + origin 升格 + `first_seen` 不被覆盖（纯函数）；
    ⓻ 首建回扫**有边界**（只 2× 窗口）：40 天前的薄日**不许**被登记（否则 2019 年整片会假红）；
    ⓼ **偏薄只登记不判定**（10-19/20/21 形态：判据线以上、中位×90% 以下）⇒ 登记进台账 +
       结论行报条数，但**不改判定**（否则等于把判据线偷偷从 50% 抬到 90%）。
    """
    import datetime as _dt                                          # noqa: PLC0415
    import duckdb as _dd                                            # noqa: PLC0415
    import tempfile as _tf                                          # noqa: PLC0415

    D0 = _dt.date(2026, 10, 1)

    def _mk(days: int, thin: dict | None = None, hole: set | None = None, ns: int = 20):
        """mini 三表库：从 `D0` 起 `days` 天、每天 `ns` 只。

        `thin` = {第几天: 几只} 指定薄日（只对 `metrics_5m`）；`hole` = {第几天} 整天无行。
        另两张表**恒定满**（`ns` 只/天）⇒ 不干扰 metrics 的判定。
        """
        c = _dd.connect()
        c.execute("CREATE TABLE metrics_5m(symbol VARCHAR, period VARCHAR, ts TIMESTAMP)")
        c.execute("CREATE TABLE daily_universe(trade_date DATE, symbol VARCHAR)")
        c.execute("CREATE TABLE funding_effective(symbol VARCHAR, funding_time TIMESTAMP, "
                  "period_h BIGINT)")
        thin = thin or {}
        hole = hole or set()
        for i in range(days):
            d = D0 + _dt.timedelta(days=i)
            n = int(thin.get(i, ns))
            if i not in hole:
                for k in range(n):
                    c.execute("INSERT INTO metrics_5m VALUES (?, '5m', ?)",
                              [f"M{k:04d}USDT", _dt.datetime.combine(d, _dt.time(0, 0))])
            for k in range(ns):
                c.execute("INSERT INTO daily_universe VALUES (?, ?)", [d, f"U{k:04d}USDT"])
                c.execute("INSERT INTO funding_effective VALUES (?, ?, 4)",
                          [f"U{k:04d}USDT", _dt.datetime.combine(d, _dt.time(8, 0))])
        return c

    def _rows(rep, cid):
        for r in rep.checks:
            if r["id"] == cid:
                return r
        return {"status": "（无结论）", "detail": f"{cid} 没产出"}

    def _run(con, path, *, write=True):
        """跑 C18（拿 obs）+ C18e（落/读台账）⇒ `(C18b 行, C18e 行, Report)`。"""
        rep = Report()
        obs: list = []
        c18_v2_tables(con, rep, obs=obs)
        c18e_ledger(con, rep, obs=obs, write=write, path=path)
        return _rows(rep, "C18b"), _rows(rep, "C18e"), rep

    cases: list = []

    # ── ⓵⓶ 核心：塌方日**滑出 14 天窗**后仍判红；补好后转绿且留档 ─────────────────────
    with _tf.TemporaryDirectory() as td:
        led = Path(td) / "加密C18b薄日台账.json"
        c_a = _mk(14, thin={1: 3})                  # D0..D0+13，2026-10-02 只有 3 只
        b_a, e_a, _ = _run(c_a, led)
        c_a.close()
        c_b = _mk(28, thin={1: 3})                  # 多 14 天 ⇒ 2026-10-02 滑出窗口
        b_b, e_b, _ = _run(c_b, led)
        # ⓵ 同一份"薄"事实：窗内 FAIL，滑出后 C18b 变 PASS —— C18e 必须接住
        cases.append((
            "C18e⓵ 薄日滑出 14 天窗后**仍判红**（同一份数据 C18b 已变 PASS = 那个假绿）",
            b_a["status"] == "FAIL" and b_b["status"] == "PASS"
            and e_b["status"] == "FAIL" and "2026-10-02" in e_b["detail"]
            and "活红" in e_b["detail"],
            f"C18b 窗内={b_a['status']} / 滑出后={b_b['status']}；"
            f"C18e 滑出后={e_b['status']}｜{e_b['detail'][:90]}"))
        # ⓶ 把 20 只补回去 ⇒ 复检 healed ⇒ PASS；条目**必须留着**
        c_c = _mk(28, thin={})
        _, e_c, _ = _run(c_c, led)
        c_c.close()
        kept = json.loads(led.read_text(encoding="utf-8"))["entries"]
        cases.append((
            "C18e⓶ 补齐后转 **PASS** 且台账条目**留着**（state=healed，不许靠删条目变绿）",
            e_c["status"] == "PASS" and len(kept) == 1
            and kept[0].get("state") == "healed" and kept[0].get("healed_at"),
            f"补后={e_c['status']}；台账 {len(kept)} 条 state={kept[0].get('state') if kept else '?'}"))
        c_b.close()

    # ── ⓷ 缺日（2026-10-22 形态）：C18b 结构上看不见，C18e 必须报 ─────────────────────
    with _tf.TemporaryDirectory() as td:
        led = Path(td) / "led.json"
        c = _mk(14, hole={4})                       # 2026-10-05 整天没有 metrics 行
        b, e, _ = _run(c, led)
        c.close()
        cases.append((
            "C18e⓷ **整天没有行**（10-22 形态）：C18b 看不见（只 GROUP BY 有行的日子）⇒ C18e 必须判红点名",
            b["status"] == "PASS" and e["status"] == "FAIL" and "2026-10-05" in e["detail"],
            f"C18b={b['status']}；C18e={e['status']}｜{e['detail'][:90]}"))

    # ── ⓸ 历史遗留（首建回扫）⇒ WARN + 结论行报条数；⓹ 台账坏了 ⇒ FAIL ────────────────
    with _tf.TemporaryDirectory() as td:
        led = Path(td) / "led.json"
        c = _mk(28, thin={2: 3})                    # 2026-10-03 薄，且已在 C18b 窗口外
        b, e, rep = _run(c, led)
        cases.append((
            "C18e⓸ 首建回扫捡到的**历史遗留**（origin=bootstrap）⇒ WARN，且结论行**显式带条数**"
            "（改 C18E_HIST_OPEN_STATUS=FAIL ⇒ 本例变红）",
            b["status"] == "PASS" and e["status"] == "WARN"
            and "历史遗留" in e["detail"] and "2026-10-03" in e["detail"]
            and "判据线以下未修复 1" in e["detail"]
            and "判据线以下 1 条" in getattr(rep, "c18e_line", ""),
            f"C18b={b['status']}；C18e={e['status']}；结论行片段=「{getattr(rep, 'c18e_line', '')}」"))
        led.write_text("{ 这不是 json", encoding="utf-8")
        _, e5, rep5 = _run(c, led)
        c.close()
        cases.append((
            "C18e⓹ 台账**不可读** ⇒ FAIL（fail-closed；坏台账不许当成'没红过'静默通过）",
            e5["status"] == "FAIL" and "台账不可读" in e5["detail"]
            and "不可读" in getattr(rep5, "c18e_line", ""),
            f"{e5['status']}｜{e5['detail'][:90]}"))

    # ── ⓺ 合并纯函数：只增不删 / origin 升格 / first_seen 不被覆盖 ────────────────────
    _old = [{"table": "metrics_5m", "day": "2026-10-02", "kind": "thin", "origin": "bootstrap",
             "floor": 10, "detected_ns": 3, "detected_at": "T0", "first_seen": "T0"}]
    _new = [{"table": "metrics_5m", "day": "2026-10-02", "kind": "thin", "origin": "live",
             "floor": 10, "detected_ns": 3, "detected_at": "T1", "last_seen": "T1"},
            {"table": "metrics_5m", "day": "2026-10-09", "kind": "missing", "origin": "live",
             "floor": 10, "detected_at": "T1", "last_seen": "T1"}]
    _m = c18e_merge(_old, _new)
    _e02 = next((e for e in _m if str(e["day"]) == "2026-10-02"), {})
    cases.append((
        "C18e⓺ 合并**只增不删**：新日子进来、老日子不被丢、origin 升格 live、first_seen 不被覆盖",
        len(_m) == 2 and _e02.get("origin") == "live" and _e02.get("first_seen") == "T0"
        and len(c18e_merge(_old, [])) == 1 and len(c18e_merge(_m, [])) == 2,
        f"合并后 {len(_m)} 条（{_e02.get('day')} origin={_e02.get('origin')} "
        f"first_seen={_e02.get('first_seen')}）"))

    # ── ⓻ 首建回扫**有边界**：40 天前的薄日不许被登记（否则 2019 年整片历史会假红）────────
    with _tf.TemporaryDirectory() as td:
        led = Path(td) / "led.json"
        c = _mk(40, thin={1: 2})                    # D0+1 只有 2 只，但在 28 天回扫范围**之外**
        b, e, _ = _run(c, led)
        rec = json.loads(led.read_text(encoding="utf-8"))
        c.close()
        cases.append((
            "C18e❼ 首建回扫**有边界**（2× 窗口）：窗口外 40 天～12 天前的薄日**不许**登记"
            "（否则全历史中位 126 只 ⇒ 2019 年整片假红）",
            b["status"] == "PASS" and e["status"] == "PASS" and rec["entries"] == []
            and rec["bootstrap"]["days"] == C18E_BOOTSTRAP_DAYS,
            f"C18b={b['status']}；C18e={e['status']}；台账 {len(rec['entries'])} 条"
            f"（回扫 {rec['bootstrap']['days']} 天）"))

    # ── ⓼ 偏薄（10-19/20/21 形态：判据线以上、中位×90% 以下）⇒ **登记 + 报数，但不判定** ────
    with _tf.TemporaryDirectory() as td:
        led = Path(td) / "led.json"
        c = _mk(28, thin={2: 11})                   # 11/20 = 55%：过判据线（10 只），但在 90%（18）以下
        b, e, rep = _run(c, led)
        rec = json.loads(led.read_text(encoding="utf-8"))
        c.close()
        _kinds = {x["day"]: x["kind"] for x in rec["entries"]}
        cases.append((
            "C18e⓼ **偏薄只登记不判定**（10-19/20/21 形态）：C18b PASS、C18e **PASS**，"
            "但台账里有这条且结论行带「偏薄」条数（把 90% 也判红 = 偷抬判据线 50%→90%）",
            b["status"] == "PASS" and e["status"] == "PASS"
            and _kinds.get("2026-10-03") == "under"
            and "偏薄未修复 1" in e["detail"]
            and "偏薄 1 条" in getattr(rep, "c18e_line", ""),
            f"C18b={b['status']}；C18e={e['status']}；kind={_kinds}；"
            f"结论行片段=「{getattr(rep, 'c18e_line', '')}」"))

    # ── ⓽ 缺省落点：不传 path 时台账必须写进 `C18E_LEDGER`（写错落点会污染 C3 缺口基线）──────
    # 真踩过（2026-11-10）：`c18e_load` 的缺省是台账、`save_baseline` 的缺省是 C3 基线 ⇒
    # 台账永远落不了盘，还把 C3 的 `missing_total` 覆盖成非整数 ⇒ **C3「缺口在收敛」静默降级成
    # "无基线、不判"**（一个判据把另一个判据悄悄关掉 —— 正是本单要防的那类假绿）。
    with _tf.TemporaryDirectory() as td:
        _saved = globals()["C18E_LEDGER"]
        _tmp = Path(td) / "默认台账.json"
        globals()["C18E_LEDGER"] = _tmp
        try:
            c = _mk(14, thin={1: 3})
            rep = Report()
            obs: list = []
            c18_v2_tables(c, rep, obs=obs)
            c18e_ledger(c, rep, obs=obs)               # **不传 path** = 走缺省落点
            c.close()
            _ok = _tmp.exists() and bool(
                json.loads(_tmp.read_text(encoding="utf-8")).get("entries"))
        finally:
            globals()["C18E_LEDGER"] = _saved
    cases.append((
        "C18e⓽ 不传 path 时台账落 **C18E_LEDGER**（≠ C3 缺口基线）：写错落点会把另一个判据"
        "（C3「缺口在收敛」）悄悄降级成'无基线、不判'",
        _ok and Path(C18E_LEDGER) != Path(BASELINE_PATH)
        and Path(C18E_LEDGER).name == "加密C18b薄日台账.json",
        f"缺省落点={Path(C18E_LEDGER).name}，落盘={_ok}"))
    return cases


def _selftest_c20_cases() -> list:
    """C20 自证（**纯函数，不连库**）：正例 2 + 负例 4 + 「只报不判」1 + 空表 1 + 防假绿 1。

    负例都要求 **detail 里点名 symbol 与日期**（DEF-20261118-05 验收③：判据变红时必须能
    定位到"哪只标的、哪一段"），只判 `status == FAIL` 不够 —— 那只能证明"红了"，
    证明不了"红得可行動"。

    2026-11-19 口径变更后，元组形状 = `(symbol, ym, year, src, source, n_rows, min_ts, n_mark_pos)`；
    `coverage` = `{(symbol, 'YYYY-MM')}`（= 该月有归档月档 ⇒ 该行可证）。
    """
    cases = []
    _dt = __import__("datetime")

    def _g(sym, ym, y, s, so, n, lo=None, nm=None):
        return (sym, ym, y, s, so, n, lo, (n if nm is None else nm))

    _COV = {("BTCUSDT", "2023-01"), ("BTCUSDT", "2026-01"), ("ETHUSDT", "2026-01")}

    # ① 正例：全部可证（日级 raw + 归档覆盖），BTC 旧窗 0 baseline、2025+ 真实率 100% ⇒ PASS
    v = c20_funding_verdict(
        [_g("BTCUSDT", "2023-01", 2023, "raw", "binance", 1000, None, 900),
         _g("BTCUSDT", "2026-01", 2026, "baseline", "binance", 1000, None, 950),
         _g("ETHUSDT", "2026-01", 2026, "baseline", "binance-vision", 500, None, 500)],
        _COV)
    cases.append(("C20① 归档覆盖的行算可证 ⇒ PASS（不因'日级 baseline'就红）",
                  v["status"] == "PASS" and v["extra"]["rows_baseline"] == 0,
                  v["detail"][:200]))

    # ② 负例：全表不可证超 5% ⇒ FAIL，且点名最差标的与占比
    v = c20_funding_verdict(
        [_g("BTCUSDT", "2023-01", 2023, "raw", "binance", 1000, None, 900),
         _g("BTCUSDT", "2026-01", 2026, "baseline", "binance", 9000, None, 9000),
         _g("ETHUSDT", "2026-01", 2026, "raw", "binance", 100, None, 100)], set())
    cases.append(("C20② 无归档证据 + 日级 baseline 超 5% ⇒ FAIL 且点名 symbol + 占比",
                  v["status"] == "FAIL" and "baseline 9,000/10,100" in v["detail"]
                  and "BTCUSDT 9,000" in v["detail"],
                  v["detail"][:220]))

    # ③ 负例：BTC 旧窗混进不可证行 ⇒ FAIL，且点名 symbol + 最早日期
    v = c20_funding_verdict(
        [_g("BTCUSDT", "2020-01", 2020, "baseline", "binance", 300,
            _dt.datetime(2020, 1, 15), 300),
         _g("BTCUSDT", "2026-01", 2026, "raw", "binance", 1000, None, 1000),
         _g("ETHUSDT", "2026-01", 2026, "raw", "binance", 1000, None, 1000)], set())
    cases.append(("C20③ BTC 旧窗不可证 ⇒ FAIL 且点名最早日期 2020-01-15",
                  v["status"] == "FAIL" and "2020-01-15 00:00:00" in v["detail"]
                  and "旧窗" in v["detail"],
                  v["detail"][:240]))

    # ④ 负例：BTC 2025+ 可证但 mark 全非正 ⇒ 真实率 0% ⇒ FAIL（引擎 funding_row_valid 会整轮拒）
    v = c20_funding_verdict([_g("BTCUSDT", "2026-01", 2026, "raw", "binance", 1000, None, 0)],
                            _COV)
    cases.append(("C20④ BTC 2025+ mark 全非正 ⇒ 真实率 0% ⇒ FAIL",
                  v["status"] == "FAIL" and "真实率" in v["detail"],
                  v["detail"][:220]))

    # ⑤ src 缺失但该月有归档 ⇒ 算可证（C20 不红），且 detail 里 src 缺失数仍可见
    v = c20_funding_verdict(
        [_g("BTCUSDT", "2026-01", 2026, "raw", "binance", 1000, None, 1000),
         _g("ETHUSDT", "2026-01", 2026, "", "binance-vision", 50, None, 50)], _COV)
    cases.append(("C20⑤ src 缺失但归档覆盖 ⇒ 算可证（可见 `src 缺失 50` 但不红）",
                  v["status"] == "PASS" and "src 缺失 50" in v["detail"],
                  v["detail"][:200]))

    # ⑥ 空表 ⇒ SKIP（"没验" ≠ "验过"）
    v = c20_funding_verdict([])
    cases.append(("C20⑥ 空表 ⇒ SKIP（不当通过）", v["status"] == "SKIP", v["detail"]))

    # ⑦ 负例（06 单 A2）：2026 **前** 不可证超 0.5% ⇒ FAIL，点名 window 与最差标的
    v = c20_funding_verdict(
        [_g("LTCUSDT", "2021-03", 2021, "baseline", "binance", 20,
            _dt.datetime(2021, 3, 1), 20),
         _g("LTCUSDT", "2021-03", 2021, "raw", "binance", 980, None, 980),
         _g("BTCUSDT", "2026-01", 2026, "raw", "binance", 1000, None, 1000)], _COV)
    cases.append(("C20⑦ 2026 前 baseline 2% > 0.5% ⇒ FAIL 且点名 LTCUSDT",
                  v["status"] == "FAIL" and "2026 前 baseline 20/1,000" in v["detail"]
                  and "LTCUSDT" in v["detail"],
                  v["detail"][:240]))

    # ⑧ 负例（06 单 A3）：2026 起不可证超 5% ⇒ FAIL，点名区间与最差标的
    v = c20_funding_verdict(
        [_g("BTCUSDT", "2023-01", 2023, "raw", "binance", 1000, None, 900),
         _g("BTCUSDT", "2026-01", 2026, "raw", "binance", 900, None, 900),
         _g("XRPUSDT", "2026-02", 2026, "baseline", "binance", 100,
            _dt.datetime(2026, 2, 2), 100)], _COV)
    cases.append(("C20⑧ 2026 起 baseline 10% > 5% ⇒ FAIL 且点名 XRPUSDT",
                  v["status"] == "FAIL" and "2026 起 baseline 100/1,000" in v["detail"]
                  and "XRPUSDT" in v["detail"],
                  v["detail"][:240]))

    # ⑨ 正例：两条窗口线都在线内（2026 前 0%、2026 起 1%）⇒ 不因窗口线变红
    v = c20_funding_verdict(
        [_g("BTCUSDT", "2022-01", 2022, "raw", "binance", 1000, None, 900),
         _g("BTCUSDT", "2026-01", 2026, "raw", "binance", 990, None, 990),
         _g("BTCUSDT", "2026-02", 2026, "baseline", "binance", 10, None, 10)], _COV)
    cases.append(("C20⑨ 窗口线内（前 0% / 起 1%）⇒ 不红",
                  v["status"] == "PASS"
                  and "2026 前 baseline 0/1,000 = 0.00%" in v["detail"]
                  and "2026 起 baseline 10/1,000 = 1.00%" in v["detail"],
                  v["detail"][:200]))

    # ⑩ 防假绿（lead 点名）：同一份"看起来没问题"的样本，把归档证据清空 ⇒ 必须变红
    #    证明 C20 不是"恒绿"：它的绿是**靠 coverage 撑起来的**，coverage 一没就得红。
    _agg10 = [_g("BTCUSDT", "2026-01", 2026, "baseline", "binance-vision", 2000, None, 2000),
              _g("ETHUSDT", "2026-01", 2026, "baseline", "binance-vision", 1000, None, 1000)]
    _ok = c20_funding_verdict(_agg10, {("BTCUSDT", "2026-01"), ("ETHUSDT", "2026-01")})
    _red = c20_funding_verdict(_agg10, set())
    cases.append(("C20⑩ 归档证据清空 ⇒ 同一批行从 PASS 变 FAIL（防恒绿）",
                  _ok["status"] == "PASS" and _red["status"] == "FAIL"
                  and "3,000/3,000" in _red["detail"],
                  f"{_ok['status']} → {_red['status']}｜{_red['detail'][:160]}"))
    return cases


def _selftest_c20b_cases() -> list:
    """C20b 自证（内存 duckdb，**不连生产库**）：PASS / 负例（src 置空、source 置空）/ 空表 SKIP。

    负例即 lead 的验收要求：**某天把 100 行的 `src` 置空 ⇒ C20b 必红**，
    且必须点名标的名与行数（不能只报一个总数）。
    """
    cases = []
    import duckdb as _dd20b
    _dt20b = __import__("datetime").datetime

    def _mk(rows) -> object:
        c = _dd20b.connect(":memory:")
        c.execute("CREATE TABLE funding(symbol VARCHAR, funding_time TIMESTAMP, "
                  "funding_rate DOUBLE, mark_price DOUBLE, source VARCHAR, src VARCHAR)")
        # ⚠️ DuckDB 的 `executemany(..., [])` 会抛 `InvalidInputException: executemany requires
        #    a non-empty list`（2026-11-19 实测）⇒ 空夹具必须跳过插入，不能靠"空列表无事发生"。
        if rows:
            c.executemany("INSERT INTO funding VALUES (?,?,?,?,?,?)", rows)
        return c

    _base = [("BTCUSDT", _dt20b(2026, 1, 1), 0.0001, 90000.0, "binance", "raw"),
             ("ETHUSDT", _dt20b(2026, 1, 1), 0.0002, 3000.0, "binance-vision", "baseline")]

    c = _mk(_base)
    rep = Report()
    c20b_funding_provenance(c, rep)
    got = rep.checks[-1]
    cases.append(("C20b① 全部有出处标注 ⇒ PASS", got["status"] == "PASS", got["detail"][:160]))

    c = _mk(_base + [("XRPUSDT", _dt20b(2026, 1, 2), 0.0001, 2.0, "binance", None)] * 100)
    rep = Report()
    c20b_funding_provenance(c, rep)
    got = rep.checks[-1]
    cases.append(("C20b② 100 行 src 置空 ⇒ FAIL 且点名 XRPUSDT + 行数",
                  got["status"] == "FAIL" and "XRPUSDT" in got["detail"]
                  and "100" in got["detail"] and "102" in got["detail"],
                  got["detail"][:200]))

    c = _mk(_base + [("SOLUSDT", _dt20b(2026, 1, 3), 0.0001, 100.0, "", "raw")] * 7)
    rep = Report()
    c20b_funding_provenance(c, rep)
    got = rep.checks[-1]
    cases.append(("C20b③ source 为空串 ⇒ FAIL 且点名 SOLUSDT",
                  got["status"] == "FAIL" and "SOLUSDT" in got["detail"],
                  got["detail"][:200]))

    c = _mk([])
    rep = Report()
    c20b_funding_provenance(c, rep)
    got = rep.checks[-1]
    cases.append(("C20b④ 空表 ⇒ SKIP（不当通过）", got["status"] == "SKIP", got["detail"]))
    return cases


def _selftest_c23_cases() -> list:
    """C23 自证（内存 duckdb，不连生产库）：legacy 段 WARN / 其它空档 FAIL / 无缺 PASS。

    负例即 DEF-20261127-01 验收 ④：合成一张「2025 年缺 long_short」的库 ⇒ 必须报出该空档
    （不是 PASS）；而**恰好**声明的 2024-03~2026-08 段 ⇒ WARN（带原因，不是静默 PASS）。
    """
    cases = []
    import duckdb as _dd23                                          # noqa: PLC0415

    def _mk(tables):
        c = _dd23.connect()
        for t, months in tables.items():
            c.execute(f"CREATE TABLE {t}(symbol VARCHAR, period VARCHAR, ts TIMESTAMP)")
            vals = ",".join("('X','5m',TIMESTAMP '%s-01 00:00:00')" % m for m in months)
            if vals:
                c.execute(f"INSERT INTO {t} VALUES " + vals)
        return c

    # ① 纯函数：恰好 legacy 段 ⇒ WARN（带原因）
    months_leg = [m for m in _month_range("2021-12", "2026-11")
                  if not ("2024-03" <= m <= "2026-08")]
    st, det = month_gap_verdict(months_leg, "2021-12", "2026-11", ("2024-03", "2026-08"))
    cases.append(("C23 纯函数：缺月恰好等于已声明 legacy 段 ⇒ WARN（带原因，不是 PASS）",
                  st == "WARN" and "legacy-partial" in det, f"{st}｜{det[:100]}"))
    # ② 纯函数：2025 年缺 1 个月（不在声明段）⇒ FAIL 且点名
    months_gap = [m for m in _month_range("2024-01", "2026-01") if m != "2025-06"]
    st2, det2 = month_gap_verdict(months_gap, "2024-01", "2026-01", ("2024-03", "2026-08"))
    cases.append(("C23 纯函数：2025 年缺 1 个月（不在声明段）⇒ FAIL 且点名 2025-06",
                  st2 == "FAIL" and "2025-06" in det2, f"{st2}｜{det2[:100]}"))
    # ③ 纯函数：无缺月 ⇒ PASS
    months_ok = _month_range("2024-01", "2026-01")
    st3, det3 = month_gap_verdict(months_ok, "2024-01", "2026-01", ("2024-03", "2026-08"))
    cases.append(("C23 纯函数：月度连续 ⇒ PASS", st3 == "PASS", f"{st3}｜{det3[:80]}"))

    # ④ 内存库：合成「2025 年缺 long_short」⇒ C23 必须 FAIL（验收 ④ 的负例）
    gap_months = [m for m in _month_range("2024-01", "2026-01") if m != "2025-06"]
    c = _mk({"long_short": gap_months, "taker_ratio": _month_range("2024-01", "2026-01"),
             "open_interest": _month_range("2024-01", "2026-01")})
    rep = Report()
    try:
        c23_legacy_gap(c, rep)
    finally:
        c.close()
    row = rep.checks[-1]
    cases.append(("C23 库上负例：合成 2025 年缺 long_short ⇒ FAIL 且点名该空档（不是 PASS）",
                  row["status"] == "FAIL" and "2025-06" in row["detail"],
                  f"{row['status']}｜{row['detail'][:120]}"))
    # ⑤ 内存库：三表都恰好是 legacy 段 ⇒ WARN（不静默 PASS、也不误判红）
    leg_months = ([m for m in _month_range("2024-01", "2024-02")]
                  + [m for m in _month_range("2026-09", "2026-10")])
    c = _mk({"long_short": leg_months, "taker_ratio": leg_months, "open_interest": leg_months})
    rep2 = Report()
    try:
        c23_legacy_gap(c, rep2)
    finally:
        c.close()
    row2 = rep2.checks[-1]
    cases.append(("C23 库上正例：三表恰好是已声明 legacy 段 ⇒ WARN（带原因）",
                  row2["status"] == "WARN" and "legacy-partial" in row2["detail"],
                  f"{row2['status']}｜{row2['detail'][:120]}"))
    # ⑥ 2026-12-20（DEF-20261209-04）：`open_interest` 必须在 C23 的循环里 ——
    #    三表同形（都是 legacy 段）时 detail 必须**点名 open_interest**（旧代码它压根不出现在 detail 里）。
    #    变异：把 LEGACY_GAP 里的 open_interest 删掉 ⇒ 本 case 必红（detail 没有它）。
    cases.append(("C23 库上：三表同形 ⇒ detail 点名 `open_interest`（漏进 LEGACY_GAP 时它恒静默 PASS）",
                  row2["status"] == "WARN" and "open_interest：legacy-partial" in row2["detail"],
                  f"{row2['status']}｜open_interest 在 detail？"
                  f"{'open_interest：' in row2['detail']}"))
    # ⑦ 负例：合成「2025 年缺 open_interest」⇒ 必须 FAIL 且点名 2025-06（不许被 legacy 段吞掉）
    oi_gap = [m for m in _month_range("2024-01", "2026-01") if m != "2025-06"]
    c = _mk({"long_short": _month_range("2024-01", "2026-01"),
             "taker_ratio": _month_range("2024-01", "2026-01"),
             "open_interest": oi_gap})
    rep3 = Report()
    try:
        c23_legacy_gap(c, rep3)
    finally:
        c.close()
    row3 = rep3.checks[-1]
    cases.append(("C23 库上负例：合成 2025 年缺 open_interest ⇒ FAIL 且点名该空档"
                  "（把 open_interest 踢出 LEGACY_GAP ⇒ 不查它 ⇒ 本 case 红）",
                  row3["status"] == "FAIL" and "open_interest" in row3["detail"]
                  and "2025-06" in row3["detail"],
                  f"{row3['status']}｜{row3['detail'][:140]}"))
    return cases


def _selftest_c21_cases() -> list:
    """C21 自证（内存 duckdb，**不连生产库**）：PASS / 负例 FAIL（partial 与 fail）/ 空表 SKIP。

    负例即 DEF-20261110-03 的验收②：造一条 `granularity='unit', status='partial'` 的账本行
    ⇒ 判据必须红且点名 (dataset,freq,day)。
    """
    cases = []
    import duckdb as _dd21                                          # noqa: PLC0415
    _ddl = ("CREATE TABLE import_log (dataset VARCHAR, symbol VARCHAR, freq VARCHAR, "
            "period VARCHAR, kind VARCHAR, trade_date DATE, rows BIGINT, status VARCHAR, "
            "elapsed_ms BIGINT, created_at TIMESTAMP, granularity VARCHAR)")

    def _mk(bad_status=None, null_status=False):
        c = _dd21.connect()
        c.execute(_ddl)
        _ins = ("INSERT INTO import_log VALUES (?, ?, ?, '', '', CAST(? AS DATE), ?, ?, 1, "
                "CAST(? AS TIMESTAMP), ?)")
        c.execute(_ins, ["kline", "BTCUSDT", "1m", "2026-01-01", 100, "ok",
                         "2026-01-01 00:00:00", "unit"])
        c.execute(_ins, ["kline", "BTCUSDT", "1m", "2026-01-01", 100, "ok",
                         "2026-01-01 00:00:00", "symbol"])
        c.execute(_ins, ["funding", "", "", "2026-01-01", 7, "ok",
                         "2026-01-01 00:00:00", "unit"])
        if bad_status:
            c.execute(_ins, ["funding", "", "", "2026-01-02", 7, bad_status,
                             "2026-01-02 00:00:00", "unit"])
        if null_status:
            c.execute(_ins, ["funding", "", "", "2026-01-03", 0, None,
                             "2026-01-03 00:00:00", "unit"])
        return c

    _c = _mk()
    _r = Report()
    c21_unit_ledger(_c, _r)
    _c.close()
    cases.append(("C21① unit 全 ok ⇒ PASS，且 detail 写明合计的作用域（C6b 判）与"
                  "无明细 dataset 条数（避免读者以为合计已核）",
                  _r.checks[0]["status"] == "PASS" and "由 C6b 判" in _r.checks[0]["detail"]
                  and "无 symbol 明细的 dataset 共 1" in _r.checks[0]["detail"],
                  _r.checks[0]["detail"][:260]))

    for _st in ("partial", "fail"):
        _c = _mk(bad_status=_st)
        _r = Report()
        c21_unit_ledger(_c, _r)
        _c.close()
        cases.append((f"C21② unit status={_st} ⇒ FAIL 且点名 (dataset/freq/day)",
                      _r.checks[0]["status"] == "FAIL"
                      and f"{_st}×1" in _r.checks[0]["detail"]
                      and "funding/-/2026-01-02" in _r.checks[0]["detail"],
                      _r.checks[0]["detail"][:240]))

    _c = _mk(null_status=True)
    _r = Report()
    c21_unit_ledger(_c, _r)
    _c.close()
    cases.append(("C21③ unit status=NULL ⇒ 也算非 ok（fail-closed：NULL 不许当通过）",
                  _r.checks[0]["status"] == "FAIL"
                  and "<NULL>×1" in _r.checks[0]["detail"],
                  _r.checks[0]["detail"][:220]))

    _c = _dd21.connect()
    _c.execute(_ddl)
    _r = Report()
    c21_unit_ledger(_c, _r)
    _c.close()
    cases.append(("C21④ 无 unit 行 ⇒ SKIP（不当通过）",
                  _r.checks[0]["status"] == "SKIP", _r.checks[0]["detail"]))
    return cases


def _selftest_c22_cases() -> list:
    """C22 的 C′ 语义可见化自证（纯函数，不连库）：声明↔行级 source 不一致必须红。

    DEF-20261118-09 的 C′ 交付：**只做可见化、不动数值**。可红性靠这五例钉住 ——
    ③④ 就是 Leader 要的"造假一份源与声明不符 ⇒ 判红"，①② 是真实数据方向的对照。
    """
    cases = []

    def _g(rows):
        return c22_semantics_verdict(rows)

    g = _g([{"day": "2026-11-30", "src_mix": {C22_SEM_SRC_REST: 10}, "declared": C22_SEM_REST}])
    cases.append(("C22-C′① 全 REST 且声明 rest ⇒ PASS，且**不**出现『不承诺与 REST 等价』",
                  g["status"] == "PASS" and "不承诺与 REST 等价" not in g["detail"],
                  g["detail"][:200]))
    g = _g([{"day": "2026-11-30", "src_mix": {C22_SEM_SRC_VISION: 10}, "declared": C22_SEM_VISION}])
    cases.append(("C22-C′② 全 Vision 且声明 vision ⇒ WARN，detail 必须明写『不承诺与 REST 等价』",
                  g["status"] == "WARN" and "不承诺与 REST 等价" in g["detail"],
                  g["detail"][:200]))
    g = _g([{"day": "2026-11-30", "src_mix": {C22_SEM_SRC_REST: 10}, "declared": C22_SEM_VISION}])
    cases.append(("C22-C′③ **负例**：源是 REST 却声明 Vision ⇒ FAIL（声明与事实不符）",
                  g["status"] == "FAIL", g["detail"][:200]))
    g = _g([{"day": "2026-11-30", "src_mix": {C22_SEM_SRC_VISION: 10}, "declared": C22_SEM_REST}])
    cases.append(("C22-C′④ **负例**：Vision 却声明 REST 等价（最危险的那种）⇒ FAIL",
                  g["status"] == "FAIL", g["detail"][:200]))
    g = _g([{"day": "2026-11-30",
             "src_mix": {C22_SEM_SRC_REST: 5, C22_SEM_SRC_VISION: 5}, "declared": None}])
    cases.append(("C22-C′⑤ 同日混合源且**未声明** ⇒ 只报事实不判红（混合是正常现象，不按天定罪）",
                  g["status"] in ("WARN", "PASS") and "混合源" in g["detail"],
                  g["detail"][:200]))
    # ── C22-(b)：覆盖表 / 拒绝覆盖（DEF-20261118-09 支路 (b)）──────────────────────
    _t = _date(2026, 12, 1)

    def _r(entries):
        return c22_refusal_verdict(entries, today=_t)

    g = _r([{"day": "2026-11-30", "frozen": True, "kept": 3, "replaced": 0,
             "allow_requested": True, "allow_applied": False}])
    cases.append(("C22-(b)① 冻结日拒绝覆盖 3 行、replaced=0 ⇒ WARN 且点名拒绝行数（拒绝生效可见）",
                  g["status"] == "WARN" and "拒绝覆盖 3 行" in g["detail"], g["detail"][:200]))
    g = _r([{"day": "2026-11-30", "frozen": True, "kept": 0, "replaced": 2,
             "allow_requested": True, "allow_applied": True}])
    cases.append(("C22-(b)② **负例**：冻结窗内出现 replaced>0（= fail-closed 被绕过 / 旗标又在窗内生效）"
                  " ⇒ FAIL", g["status"] == "FAIL", g["detail"][:200]))
    g = _r([])
    cases.append(("C22-(b)③ 覆盖表空 ⇒ SKIP（没有记录 ≠ 没被覆盖，不当通过）",
                  g["status"] == "SKIP", g["detail"][:200]))
    g = _r([{"day": "2026-10-01", "frozen": False, "kept": 0, "replaced": 5,
             "allow_requested": True, "allow_applied": True},
            {"day": "2026-11-29", "frozen": True, "kept": 0, "replaced": 0,
             "allow_requested": False, "allow_applied": False}])
    cases.append(("C22-(b)④ 窗口外老日子允许覆盖 + 窗内冻结日 replaced=0 ⇒ PASS（不误伤窗外的显式覆盖）",
                  g["status"] == "PASS", g["detail"][:200]))
    return cases


def selftest() -> int:
    """离线判据自证（**不连库、不联网、秒级**）：C7 覆盖 + C4 资金费结构。

    为什么放在本文件内：`落地回归.py` 在本轮修复期间**有并发写方**（B1-residual 那条线
    的未提交改动在里面）—— 往里塞用例会把别人的未提交改动一起卷进提交、或把它回退。
    判据已做成纯函数（`symbol_coverage` / `funding_structure`），故自证只需喂**离线构造**
    的序列。跑法：`python 加密质检.py --selftest`（rc=0 通过 / 1 有红）。

    C7 四例（前两例是修前的**真实现状**，后两例防误报）：
      ① 现状：507 只落后 24h、21 只贴住水位 ⇒ 必须 WARN（修前"三处看门狗全绿"）
      ② 事实必须打出 `覆盖 21/528 只`（不可见的正是这个数）
      ③ 同批次抖动（≤6h；实测 1h 的 07:00 / 08:00 两簇）⇒ 不得误报
      ④ 1m 现状（只 21 只有数据、且都贴住水位）⇒ PASS，但覆盖事实照样可见

    C4 五例（2026-10-03 重定）：
      ⑤ 周期切换残留（种类 `[1,3,4,8]`，1000XECUSDT 的真实形状）⇒ **不得 FAIL**（旧判据在此假阳性）
      ⑥ 干净 8h 全史 ⇒ 无观测项（走 PASS 分支）
      ⑦ 间隔众数 12h ⇒ FAIL（非法周期仍抓得住）
      ⑧ 非整小时间隔 90min ⇒ FAIL（时钟/乱序仍抓得住）
      ⑨ `>24h` 空洞 ⇒ 记成观测项（不 FAIL）且事实可见

    Q12(a) 六例（2026-10-15）：C3 把「从未尝试（账本无据）」与「取了但缺（账本 ok）」拆成两个数，
    每个数**各自**必须都能让 C3 判红（拆分 ≠ 放宽），且**两者不许互相算错**：
      ⑩ 「账本无据 + 库里无行」⇒ 计到 未尝试（不是 断了）
      ⑪ 「账本 ok + 库里无行」⇒ 计到 断了（不是 未尝试）
      ⑫ 账本 partial/fail ⇒ 已知未落全（不算进上面两只真缺口桶）
      ⑬ 只有「未尝试」⇒ C3 仍判 FAIL      ⑭ 只有「断了」⇒ C3 仍判 FAIL
      ⑮ 只有「已知未落全」⇒ WARN（不许升成 FAIL，也不许降成 PASS）

    Q10(c) 五例（2026-10-15）：缺口收敛与**上一轮基线**比
      ⑯ 100 → 120 ⇒ 红    ⑰ 100 → 80 ⇒ 绿    ⑱ 无基线 ⇒ 不判红（skip）
      ⑲ 100 → 100 ⇒ warn（刻意：持平判红会让"同批缺口被反复质检"次次红）
      ⑳ 基线往返（原子写→读回）+ 坏基线 ⇒ 视作无基线（**不许**把读失败判成"缺口在扩大"）

    C9 六例（2026-10-17，本轮 4h/8h 的**本体产物**：防"产线加档、判据没加"）：
      ㉑ 键集全等 ⇒ PASS（含 4h/8h）
      ㉒ 产线有 4h/8h 而判据没有 ⇒ FAIL 且**点名**这两档（C3 对该档全盲 = 本轮病因）
      ㉓ 判据有 30m 而产线没有 ⇒ FAIL（2026-10-15 那次的形态：判据在看没人管的档）
      ㉔ 任一侧读空 ⇒ FAIL（fail-closed）
      ㉕ 源码解析 fail-closed：常量改名 / 非字面量 ⇒ None（不是静默跳过）
      ㉖ **真文件**（落地/加密日更.py）与本文 BARS_PER_DAY **键集全等** —— 4h/8h 同步的机械留痕
    """
    from datetime import date, datetime, timedelta

    base = datetime(2026, 10, 3, 0, 0, 0)
    rows_now = [(f"S{i:03d}", base - timedelta(days=1)) for i in range(507)]
    rows_now += [(f"F{i:03d}", base) for i in range(21)]
    cv_now = symbol_coverage(rows_now, total=528)
    rows_jit = [(f"A{i:03d}", base - timedelta(hours=1)) for i in range(322)]
    rows_jit += [(f"B{i:03d}", base) for i in range(206)]
    cv_jit = symbol_coverage(rows_jit, total=528)
    rows_1m = [(f"M{i:02d}", base - timedelta(minutes=3)) for i in range(21)]
    cv_1m = symbol_coverage(rows_1m, total=528)
    cases = [
        ("CD-CR-04 多数标的落后 ⇒ WARN（修前该场景三处看门狗全绿）",
         cv_now["status"] == "WARN" and cv_now["lagging"] == 507,
         f"status={cv_now['status']} lagging={cv_now['lagging']}"),
        ("CD-CR-04 事实必须打出「覆盖 21/528 只」",
         "覆盖 21/528 只" in cv_now["detail"], cv_now["detail"]),
        ("CD-CR-04 同批次抖动（≤6h）不误报", cv_jit["status"] == "PASS", cv_jit["detail"]),
        ("CD-CR-04 1m 现状：21 只、贴住水位 ⇒ PASS 且覆盖事实可见",
         cv_1m["status"] == "PASS" and "覆盖 21/528 只" in cv_1m["detail"],
         cv_1m["detail"]),
    ]

    # ---- C7 **库外锚**（DEF-20261030-04 候选 F，老板 2026-11-01 签字）
    # 旧口径的覆盖水位是库内 max(ts) —— 自己比自己 ⇒ 库里整体停在 D−1 时永远"100% 覆盖"，
    # 而每天 08:30 巡线时 UTC 已跨日 ⇒ 每晚必红、读数失真。改成库外日历锚后：
    #   库内停在前一日末位 = 正常；**倒退到 D−2 才红**（反向不许恒绿，③ 就是钉这一条）。
    _ad = date(2026, 10, 31)
    _anch_h = freq_natural_anchor(_ad, "1h")
    cases += [
        ("C7-F① 末根 bar 口径：1d = 当日 00:00、1h = 23:00（各 freq 的锚由它派生）",
         freq_natural_anchor(_ad, "1d") == datetime(2026, 10, 31, 0, 0)
         and _anch_h == datetime(2026, 10, 31, 23, 0),
         f"1d={freq_natural_anchor(_ad, '1d')} 1h={_anch_h}"),
        ("C7-F② 库内停在前一日 19:00、锚 = 该日 23:00（差 4h ≤ 6h 容差）⇒ **PASS**"
         "（旧口径拿库内 max 自比 ⇒ 看不见「整体停一天」）",
         symbol_coverage([(f"X{i}", datetime(2026, 10, 31, 19)) for i in range(10)],
                         total=10, level=_anch_h)["status"] == "PASS",
         symbol_coverage([(f"X{i}", datetime(2026, 10, 31, 19)) for i in range(10)],
                         total=10, level=_anch_h)["detail"]),
        ("C7-F③ 反向不许恒绿：库内倒退到 D−2（10-29 19:00 vs 锚 10-31 23:00 = 52h）⇒ 仍必须 **WARN**",
         symbol_coverage([(f"X{i}", datetime(2026, 10, 29, 19)) for i in range(10)],
                         total=10, level=_anch_h)["status"] == "WARN",
         symbol_coverage([(f"X{i}", datetime(2026, 10, 29, 19)) for i in range(10)],
                         total=10, level=_anch_h)["detail"]),
    ]

    # ---- C4（2026-10-03 重定）：结构层判 FAIL、观测层只记事实
    def mk(start, spec):
        """`spec = [(条数, 间隔分钟), …]` → `series`（首条 gap=None）。"""
        t, s = start, [(start, None)]
        for cnt, gm in spec:
            for _ in range(cnt):
                t = t + timedelta(minutes=gm)
                s.append((t, gm))
        return s

    _d = date(2026, 10, 3)
    # ⑤ 1000XECUSDT 的真实形状：8h → 每小时一段 → 3h 残留 → 4h → 8h
    f_switch = funding_structure(
        mk(datetime(2026, 7, 1), [(20, 480), (10, 60), (1, 180), (10, 240), (10, 480)]), _d)
    f_clean = funding_structure(mk(datetime(2026, 1, 1), [(60, 480)]), _d)          # ⑥
    f_badmode = funding_structure(mk(datetime(2026, 1, 1), [(60, 720)]), _d)        # ⑦ 12h
    f_odd = funding_structure(mk(datetime(2026, 1, 1), [(60, 90)]), _d)             # ⑧ 90min
    f_hole = funding_structure(                                                     # ⑨ 60 天空洞
        mk(datetime(2026, 1, 1), [(10, 480), (1, 60 * 24 * 60), (10, 480)]), _d)
    cases += [
        ("C4 周期切换残留（种类 [1,3,4,8]）不再 FAIL —— 旧判据在此假阳性",
         not f_switch["problems"] and f_switch["kinds"] == [1.0, 3.0, 4.0, 8.0],
         f"problems={f_switch['problems']} kinds={f_switch['kinds']}"),
        ("C4 干净 8h 全史 ⇒ 无观测项（走 PASS 分支）",
         not f_clean["problems"] and f_clean["kinds"] == [8.0]
         and f_clean["n_bad_days"] == 0 and not f_clean["holes"],
         f"kinds={f_clean['kinds']} bad_days={f_clean['n_bad_days']}"),
        ("C4 间隔众数 12h ⇒ FAIL（非法周期仍抓得住）",
         bool(f_badmode["problems"]), f"problems={f_badmode['problems']}"),
        ("C4 非整小时间隔 90min ⇒ FAIL（时钟/乱序仍抓得住）",
         bool(f_odd["problems"]), f"problems={f_odd['problems']}"),
        ("C4 >24h 空洞 ⇒ 记成观测项（不 FAIL）且事实可见",
         not f_hole["problems"] and len(f_hole["holes"]) == 1 and f_hole["mode_h"] == 8.0,
         f"holes={[(str(t.date()), f'{gm / 1440:.0f}天') for t, gm in f_hole['holes']]}"),
    ]

    # ---- Q12(a)：C3 缺口分档（工单 §2）------------------------------------------------
    # 夹具按工单原文造：「账本无据 + 库里无行」⇒ 未尝试；「账本 ok + 库里无行」⇒ 断了。
    # 库里有没有行由"这条缺口项存不存在"体现（本函数只吃缺口项），账本由 `_led` 给。
    _led = {("A", "1h", date(2026, 10, 5)): "ok",
            ("B", "1h", date(2026, 10, 5)): "partial",
            ("C", "1h", date(2026, 10, 5)): "fail"}
    _items = [("A", "1h", "2026-10-05"),      # 账本 ok 而库里没行 ⇒ 取了但缺
              ("N", "1h", "2026-10-05"),      # 账本无此行而库里没行 ⇒ 从未尝试
              ("B", "1h", "2026-10-05"),      # partial ⇒ 已知未落全
              ("C", "1h", "2026-10-05")]      # fail ⇒ 已知未落全
    _sp = split_gaps(_led, _items)
    _names = {k: [x[0] for x in v] for k, v in _sp.items()}
    _none = {NEVER: [], BROKEN: [], PENDING: []}
    cases += [
        ("Q12(a) 账本无据 + 库里无行 ⇒ 计到「未尝试」，且**不许**算进「断了」",
         _names[NEVER] == ["N"] and _names[BROKEN] == ["A"], f"{_names}"),
        ("Q12(a) 账本 ok + 库里无行 ⇒ 计到「断了」，且**不许**算进「未尝试」",
         _names[BROKEN] == ["A"] and "A" not in _names[NEVER], f"{_names}"),
        ("Q12(a) 账本 partial/fail ⇒ 计到「已知未落全」（不许窜进两只真缺口桶）",
         _names[PENDING] == ["B", "C"]
         and not {"B", "C"} & set(_names[NEVER] + _names[BROKEN]), f"{_names}"),
        ("Q12(a) 只有「未尝试」⇒ C3 仍判 FAIL（拆开不许把这一桶放走）",
         c3_status({NEVER: [1], BROKEN: [], PENDING: []}, _none) == "FAIL",
         c3_status({NEVER: [1], BROKEN: [], PENDING: []}, _none)),
        ("Q12(a) 只有「断了」⇒ C3 仍判 FAIL（同上）",
         c3_status(_none, {NEVER: [], BROKEN: [1], PENDING: []}) == "FAIL",
         c3_status(_none, {NEVER: [], BROKEN: [1], PENDING: []})),
        ("Q12(a) 只有「已知未落全」⇒ WARN（不许升成 FAIL、也不许降成 PASS）",
         c3_status(_none, {NEVER: [], BROKEN: [], PENDING: [1]}) == "WARN",
         c3_status(_none, {NEVER: [], BROKEN: [], PENDING: [1]})),
    ]

    # ---- Q10(c)：「缺口在收敛」判据（工单 §2）------------------------------------------
    cases += [
        ("Q10(c) 上一轮 100 → 本轮 120 ⇒ 判红（不降反升）",
         compare_baseline(120, 100)[0] == "fail", compare_baseline(120, 100)[1]),
        ("Q10(c) 上一轮 100 → 本轮 80 ⇒ 绿（在收敛）",
         compare_baseline(80, 100)[0] == "pass", compare_baseline(80, 100)[1]),
        ("Q10(c) 无基线 ⇒ 不判红（skip；首轮只写基线）",
         compare_baseline(147, None)[0] == "skip", compare_baseline(147, None)[1]),
        ("Q10(c) 持平 ⇒ warn 不 fail（持平判红会让同批缺口被反复质检时次次红）",
         compare_baseline(100, 100)[0] == "warn", compare_baseline(100, 100)[1]),
    ]
    # 基线读写往返（原子写 `.tmp` → `os.replace`）+ 坏基线处置（**不许**判成"在扩大"）
    import shutil
    import tempfile
    _td = tempfile.mkdtemp(prefix="crypto_qc_base_")
    try:
        _bp = os.path.join(_td, "b.json")
        _e1 = save_baseline({"schema": 1, "missing_total": 7}, _bp)
        _p1, _n1 = load_baseline(_bp)
        with open(_bp, "w", encoding="utf-8") as _f:          # 故意写坏
            _f.write("{ not json")
        _p2, _n2 = load_baseline(_bp)
        _p3, _n3 = load_baseline(os.path.join(_td, "不存在.json"))
        cases += [
            ("Q10(c) 基线往返：原子写 → 读回 = 7",
             not _e1 and _p1 == 7, f"err={_e1!r} prev={_p1!r}"),
            ("Q10(c) 坏基线 ⇒ 视作无基线（不判红）+ 原因可见",
             _p2 is None and bool(_n2) and compare_baseline(147, _p2)[0] == "skip",
             f"prev={_p2!r} note={_n2}"),
            ("Q10(c) 基线文件不存在 ⇒ 无基线（不判红、无告警噪音）",
             _p3 is None and _n3 == "", f"prev={_p3!r} note={_n3!r}"),
        ]
    finally:
        shutil.rmtree(_td, ignore_errors=True)

    # ---- C7⑤：**逐标的**水位落后（2026-10-17，DEF-20261017-03 的配套判据）---------------
    # 真实形状（10-17 实测，修前）：3 只标的 kline 停在 10-04 / 全局水位 10-17 ⇒ behind=13，
    # 而三处看门狗全绿（判据只看全局水位）。下面第 1 例就是那个形状的回归。
    _ind, _all = symbol_staleness([
        ("1000000BOBUSDT", [13.0]),          # 所有周期一起落后 ⇒ all_stale
        ("PUMPBTCUSDT", [13.0]),
        ("PROMPTUSDT", [13.0]),
        ("FRESHUSDT", [0.0, 1.0]),           # 新鲜 ⇒ 两桶都不进
        ("MIXEDUSDT", [0.5, 9.0]),           # 有周期新、有周期旧 ⇒ **一定是我们漏取** ⇒ individual
    ])
    cases += [
        ("C7⑤ 全周期一起落后 3 只 ⇒ 进 all_stale 且**点名报出**（不许静默）",
         len(_all) == 3 and {s for s, _ in _all} == {"1000000BOBUSDT", "PUMPBTCUSDT", "PROMPTUSDT"},
         f"all_stale={_all}"),
        ("C7⑤ 个别周期落后 ⇒ 进 individual（判 FAIL：同一标的有新有旧 = 我们漏取）",
         len(_ind) == 1 and _ind[0][0] == "MIXEDUSDT", f"individual={_ind}"),
        ("C7⑤ 新鲜标的（≤容差）⇒ 两桶都不进（不误报）",
         all(s not in {x[0] for x in _ind + _all} for s in ("FRESHUSDT",)), "FRESHUSDT"),
        ("C7⑤ 空输入 ⇒ 两桶都空（不炸）",
         symbol_staleness([]) == ([], []), "vacuous"),
        ("C7⑤ 容差可调：把 limit 放到 20 天 ⇒ 同批全不报（证明确实按阈值判）",
         symbol_staleness([("X", [13.0])], limit_days=20) == ([], []), "limit=20"),
    ]

    # ---- C9：产线缺省周期集 ↔ 判据周期集（防脱钩；2026-10-17 4h/8h 轮的**本体产物**）-------
    # 判据：**键集全等** ⇒ 绿；两个方向**各自**必须能红；解析不出来也必须红（fail-closed）。
    _c_same = freq_contract(("1m", "1h", "4h", "8h", "1d"), ("1m", "1h", "4h", "8h", "1d"))
    _c_daily_more = freq_contract(("1m", "1h", "4h", "8h", "1d"), ("1m", "1h", "1d"))
    _c_judge_more = freq_contract(("1m", "1h", "1d"), ("1m", "30m", "1h", "1d"))
    _c_vac = (freq_contract((), ("1m",))["status"], freq_contract(("1m",), ())["status"])
    _c_real = parse_module_literal(DAILY_LANDING.read_text(encoding="utf-8"), "DEFAULT_FREQS")
    cases += [
        ("C9 键集全等 ⇒ PASS（含 4h/8h）", _c_same["status"] == "PASS", _c_same["detail"]),
        ("C9 产线有 4h/8h 而判据没有 ⇒ FAIL 且**点名**这两档（本轮要防的方向：C3 全盲）",
         _c_daily_more["status"] == "FAIL" and "4h" in _c_daily_more["detail"]
         and "8h" in _c_daily_more["detail"], _c_daily_more["detail"]),
        ("C9 判据有 30m 而产线没有 ⇒ FAIL（2026-10-15 那次的形态：判据在看没人管的档）",
         _c_judge_more["status"] == "FAIL" and "30m" in _c_judge_more["detail"],
         _c_judge_more["detail"]),
        ("C9 任一侧读空 ⇒ FAIL（fail-closed：读不到不许当通过）",
         _c_vac == ("FAIL", "FAIL"), str(_c_vac)),
        ("C9 源码解析 fail-closed：常量改名 / 非字面量 ⇒ None（不是静默跳过）",
         parse_module_literal('DEFAULT_FREQS_X = ("1m",)', "DEFAULT_FREQS") is None
         and parse_module_literal("DEFAULT_FREQS = list(_X)", "DEFAULT_FREQS") is None,
         "renamed/non-literal"),
        ("C9★ 真文件（落地/加密日更.py）+ 本文 BARS_PER_DAY：**键集全等**（本轮 4h/8h 同步的机械留痕）",
         _c_real is not None and freq_contract(_c_real, tuple(BARS_PER_DAY))["status"] == "PASS",
         f"daily={_c_real} judge={tuple(BARS_PER_DAY)}"),
    ]

    # ---- C4b：资金费**点级**完整性（2026-10-19，IMP-20261018-11 的验收判据）---------------
    # 真实形状（实测 2026-10-16）：310 只 4h 标的当天只有 **5/6** 个结算点，而日级判据
    # （C1/C3/C4/C7）全绿 —— 这一类只能在**点级**抓。用**内存库**造同形（不连生产 lake）：
    # 14 天满点 + 目标日少一点 ⇒ 必须 FAIL 且点名；全满 ⇒ PASS；空表 ⇒ SKIP（fail-open 到 SKIP）。
    def _mk_funding(days_: dict, win=None, meta=None):
        """{距今天数(-n): 当日点数} → Report.checks[0]；`win=None` ⇒ 用判据的**缺省**窗口。

        `meta=[(symbol, 距今天数 n)]` ⇒ 造 `symbol_meta` 的 `onboard_date`（首日豁免用例要用）。
        """
        import duckdb as _dk
        _c = _dk.connect()
        _c.execute("CREATE TABLE funding (symbol VARCHAR, funding_time TIMESTAMP)")
        _c.execute("CREATE TABLE symbol_meta (symbol VARCHAR, onboard_date TIMESTAMP)")
        _today = datetime.now(timezone.utc).date()
        for _s, _off in (meta or []):
            _c.execute("INSERT INTO symbol_meta VALUES (?,?)",
                       [_s, datetime.combine(_today + timedelta(days=_off),
                                             datetime.min.time()) + timedelta(hours=7, minutes=45)])
        _rows = []
        for _off, _cnt in days_.items():
            _d = _today + timedelta(days=_off)
            _step = 24 // _cnt if _cnt else 24
            for _k in range(_cnt):
                _rows.append(("AAUSDT", datetime.combine(_d, datetime.min.time())
                              + timedelta(hours=_step * _k)))
        if _rows:
            _c.executemany("INSERT INTO funding VALUES (?,?)", _rows)
        _r = Report()
        if win is None:
            c4b_funding_points(_c, _r)
        else:
            c4b_funding_points(_c, _r, days=win)
        _c.close()
        return _r.checks[0]

    _full = {-i: 6 for i in range(1, 16)}           # 14+ 天全满（众数 6）
    _hole = dict(_full); _hole[-2] = 5              # 某天少一个结算点（10-16 的真实形状）
    _c4b_hole = _mk_funding(_hole)
    _c4b_ok = _mk_funding(_full)
    _c4b_skip = _mk_funding({})
    # 🔴 2026-10-19 新增：**窗口对齐**（对抗式复核的第 1 条——老缺口滑出判据窗 ⇒ 没人验也没人报）
    #    真库形状：`1000000BOBUSDT` 10-05 3/6、账本 `ok`，而 C4b 旧窗 10 天 ⇒ 永远看不到它。
    _old = dict(_full); _old[-20] = 5               # 20 天前少一个点（已滑出旧 10 天窗）
    _c4b_old = _mk_funding(_old)                    # 缺省窗（30 天）⇒ 必须 FAIL
    _c4b_old_w10 = _mk_funding(_old, win=10)        # 旧窗 10 天 ⇒ **必然漏报**（负例自证）
    # 🔴 2026-10-19 新增：**首/末日豁免**（真库形状：交割日当天 3 点、上市日当天 4 点）
    _tail = dict(_full); _tail[-1] = 3              # 序列**最后一天**少点（= 交割日）
    _c4b_tail = _mk_funding(_tail)
    _first = {-i: 6 for i in range(1, 6)}; _first[-5] = 3   # 上市当天只 3 点，且那天就是首日
    _c4b_first = _mk_funding(_first, meta=[("AAUSDT", -5)])
    _nf = dict(_first); _nf[-6] = 6                 # 再往前一天也有数据 ⇒ -5 **不是**首日 ⇒ 不许豁免
    _c4b_not_first = _mk_funding(_nf, meta=[("AAUSDT", -5)])
    _fb_land = parse_module_int(
        DAILY_LANDING.read_text(encoding="utf-8", errors="replace"), "FUNDING_LOOKBACK_DAYS")
    cases += [
        ("C4b 日级全有、点级缺 1 个（5/6，10-16 的真实形状）⇒ FAIL 且点名标的×日",
         _c4b_hole["status"] == "FAIL" and "AAUSDT" in _c4b_hole["detail"],
         f"{_c4b_hole['status']}｜{_c4b_hole['detail'][:110]}"),
        ("C4b 每天点数都等于众数 ⇒ PASS（不误报）",
         _c4b_ok["status"] == "PASS", _c4b_ok["detail"][:110]),
        ("C4b funding 为空 ⇒ SKIP（不许当通过）",
         _c4b_skip["status"] == "SKIP", _c4b_skip["detail"]),
        ("C4b★ 窗口契约：判据窗 == 产线 `FUNDING_LOOKBACK_DAYS`（错位 ⇒ 老缺口"
         "「修好没人验、修不好没人报」）",
         _fb_land is not None and C4B_WINDOW_DAYS == _fb_land,
         f"判据窗={C4B_WINDOW_DAYS} 产线回溯窗={_fb_land}（解析失败=None ⇒ 判红）"),
        ("C4b★ 20 天前的点级缺口仍点名（缺省窗），而**旧 10 天窗必然漏报**（负例自证）",
         _c4b_old["status"] == "FAIL" and _c4b_old_w10["status"] == "PASS",
         f"缺省窗={_c4b_old['status']}｜旧 10 天窗={_c4b_old_w10['status']}"),
        ("C4b★ 序列**末日**少点（交割日：源侧就这么多）⇒ 豁免且**可见**（PASS 里点名）",
         _c4b_tail["status"] == "PASS" and "已豁免" in _c4b_tail["detail"],
         f"{_c4b_tail['status']}｜{_c4b_tail['detail'][:130]}"),
        ("C4b★ 上市当天少点且那天**就是首日** ⇒ 豁免",
         _c4b_first["status"] == "PASS", f"{_c4b_first['status']}｜{_c4b_first['detail'][:130]}"),
        ("C4b★ 负例：`onboard_date` 那天**不是**首日（前面还有数据）⇒ **不许**豁免、必须 FAIL",
         _c4b_not_first["status"] == "FAIL",
         f"{_c4b_not_first['status']}｜{_c4b_not_first['detail'][:130]}"),
    ]

    # 🔴 2026-11-01（DEF-20261029-06 验收 A1/A2 的**能变红**回归）：**点数按标的自身结算周期判**。
    #    真实现场：2026-10-29 的 C4b 报 318 条、其中 311 条集中在 2026-10-23 且全是 `1/6` 形态
    #    （分母恒 6 = 把"8h 一天 3 点"当成"缺 3 点"），混在一起后**真缺口分不出来**。
    #    三条判据（任一条回退，下面就有用例变红）：
    #      ① 同一库里 8h/4h/1h/24h 四种周期（3/6/24/1 点）各自达标 ⇒ PASS
    #         （回退成"全局常数 6"⇒ 3 点与 1 点的标的被判红 ⇒ ① 红）；
    #      ② 结算周期**切换**（8h→4h）：切换**之前**的正常日不许判成 `3/6`
    #         （回退成"该标的整个窗口一个众数"⇒ 旧日被判红 ⇒ ② 红）；
    #      ③ 切换**之后**某天只剩 5 点 / 1h 标的某天只剩 23 点 ⇒ **照旧判红**
    #         （证明 ② 是"把口径调准"不是"放宽":该红的还红）。
    def _mk_funding_multi(spec: dict):
        """`{symbol: {距今天数(-n): 当日点数}}` → Report.checks[0]（内存库，不连生产 lake）。"""
        import duckdb as _dk
        _c = _dk.connect()
        _c.execute("CREATE TABLE funding (symbol VARCHAR, funding_time TIMESTAMP)")
        _c.execute("CREATE TABLE symbol_meta (symbol VARCHAR, onboard_date TIMESTAMP)")
        _td0 = datetime.now(timezone.utc).date()
        _rows = []
        for _s, _days in spec.items():
            for _off, _cnt in _days.items():
                _d = _td0 + timedelta(days=_off)
                _step = 24 // _cnt if _cnt else 24
                for _k in range(_cnt):
                    _rows.append((_s, datetime.combine(_d, datetime.min.time())
                                  + timedelta(hours=_step * _k)))
        if _rows:
            _c.executemany("INSERT INTO funding VALUES (?,?)", _rows)
        _r = Report()
        c4b_funding_points(_c, _r)
        _c.close()
        return _r.checks[0]

    _mix = {}
    for _sym, _cnt in (("H8USDT", 3), ("H4USDT", 6), ("H1USDT", 24), ("D1USDT", 1)):
        _mix[_sym] = {-i: _cnt for i in range(1, 16)}
    _c4b_mix = _mk_funding_multi(_mix)
    # 8h→4h 切换：近 10 天 6 点（4h），再往前 8 天 3 点（8h）—— 全局众数 6，逐日近邻众数各自正确
    _sw = {"SWUSDT": {**{-i: 6 for i in range(1, 11)}, **{-i: 3 for i in range(11, 19)}}}
    _c4b_switch = _mk_funding_multi(_sw)
    _sw_hole = {"SWUSDT": {**_sw["SWUSDT"], -3: 5}}          # 切换**之后**某天只剩 5 点 = 真缺口
    _c4b_switch_hole = _mk_funding_multi(_sw_hole)
    _h1_hole = {"H1USDT": {**{-i: 24 for i in range(1, 16)}, -4: 23}}   # 1h 标的少一点
    _c4b_h1_hole = _mk_funding_multi(_h1_hole)
    cases += [
        ("C4b★ 同一库 8h/4h/1h/24h 四种结算周期（3/6/24/1 点）各自达标 ⇒ PASS"
         "（期望点数按标的自身周期；若回退成一个**全局常数分母**（如 6）⇒ 3 点与 1 点的标的被判红 ⇒ 本条红）",
         _c4b_mix["status"] == "PASS", f"{_c4b_mix['status']}｜{_c4b_mix['detail'][:120]}"),
        ("C4b★ 结算周期切换（8h→4h）：切换**前**的正常日不再判成 `3/6` ⇒ PASS"
         "（回退成'该标的整窗一个众数'⇒ 8 个旧日被判红 ⇒ 本条红）",
         _c4b_switch["status"] == "PASS", f"{_c4b_switch['status']}｜{_c4b_switch['detail'][:120]}"),
        ("C4b★ 负例①：切换**之后**某天只剩 5 点 ⇒ 仍判 FAIL 且点名（收窄不是放宽）",
         _c4b_switch_hole["status"] == "FAIL" and "SWUSDT" in _c4b_switch_hole["detail"],
         f"{_c4b_switch_hole['status']}｜{_c4b_switch_hole['detail'][:120]}"),
        ("C4b★ 负例②：1h 结算标的某天只剩 23 点 ⇒ FAIL（按 24 判，不是按 6 判）",
         _c4b_h1_hole["status"] == "FAIL" and "H1USDT" in _c4b_h1_hole["detail"],
         f"{_c4b_h1_hole['status']}｜{_c4b_h1_hole['detail'][:120]}"),
    ]

    # 🔴 2026-11-17（DEF-20261116-01 验收 ①③）：**日中结算周期切换**的往返用例 ——
    #    构造「4h 段 → 日中切 1h → 4h 段」：切换日 = 4 个 4h 点(00/04/08/12) + 11 个 1h 点(13…23)。
    #    改前（只按前后众数 24 判）⇒ 15/24 必红；改后（逐点结构自证）⇒ 绿。
    #    负例：同形但切换日只给 6 点（少 9 点）⇒ 不许被"结构"洗绿，仍须 FAIL。
    def _mk_funding_times(spec: dict):
        """`{symbol: {距今天数(-n): [小时,...]}}` → Report.checks[0]（**显式时刻**，内存库）。

        与 `_mk_funding_multi` 的区别：那个按"点数均匀铺满"造，**造不出** `[00,04,08,12,13…23]`
        这种日中切换日；本 helper 直接给逐点时刻（UTC 整点），切换口径才测得到。
        """
        import duckdb as _dk
        _c = _dk.connect()
        _c.execute("CREATE TABLE funding (symbol VARCHAR, funding_time TIMESTAMP)")
        _c.execute("CREATE TABLE symbol_meta (symbol VARCHAR, onboard_date TIMESTAMP)")
        _td0 = datetime.now(timezone.utc).date()
        _rows = []
        for _s, _days in spec.items():
            for _off, _hrs in _days.items():
                _d = _td0 + timedelta(days=_off)
                for _h in _hrs:
                    _rows.append((_s, datetime.combine(_d, datetime.min.time())
                                  + timedelta(hours=_h)))
        if _rows:
            _c.executemany("INSERT INTO funding VALUES (?,?)", _rows)
        _r = Report()
        c4b_funding_points(_c, _r)
        _c.close()
        return _r.checks[0]

    _h24 = list(range(24))
    _h4 = [0, 4, 8, 12, 16, 20]
    _h1to4 = [0, 1, 2, 3, 4, 8, 12, 16, 20]              # 1h → 4h（切点 04:00）
    _h4to1 = [0, 4, 8, 12] + list(range(13, 24))          # 4h → 1h（切点 12:00）

    def _switch_spec(last4h: list) -> dict:
        d = {**_h24_offs(-1, -7), -8: last4h, -9: _h4, -10: _h1to4}
        d.update({_o: _h24 for _o in range(-11, -18, -1)})
        return {"SW1USDT": d}

    def _h24_offs(a: int, b: int) -> dict:
        return {o: _h24 for o in range(a, b - 1, -1)}

    _c4b_switch_day = _mk_funding_times(_switch_spec(_h4to1))
    _c4b_switch_bad = _mk_funding_times(_switch_spec([0, 4, 8, 12, 13, 14]))
    # 整日临时节奏：-10 切进 4h、-9/-8 是纯 4h、-7 切回 1h ⇒ -8 的正确点数就是 6
    _regime = {**_h24_offs(-1, -6), -7: _h4to1, -8: _h4, -9: _h4, -10: _h1to4}
    _regime.update({o: _h24 for o in range(-11, -18, -1)})
    _c4b_regime = _mk_funding_times({"SW2USDT": _regime})
    _regime_bad = dict(_regime)
    _regime_bad[-8] = [0, 4, 8, 12, 16]                   # 少 20:00 ⇒ 不是完整 4h 日
    _c4b_regime_bad = _mk_funding_times({"SW3USDT": _regime_bad})
    cases += [
        ("C4b★ 日中 4h→1h 切换日（00/04/08/12 + 13…23 = 15 点）⇒ PASS（DEF-20261116-01 验收①；"
         "改前按众数 24 判 ⇒ 15/24 必红）",
         _c4b_switch_day["status"] == "PASS" and "逐点" in _c4b_switch_day["detail"],
         f"{_c4b_switch_day['status']}｜{_c4b_switch_day['detail'][:160]}"),
        ("C4b★ 负例：同形切换日只给 6 点（真少取 9 点）⇒ **仍 FAIL**（结构自证不是放宽）",
         _c4b_switch_bad["status"] == "FAIL" and "SW1USDT" in _c4b_switch_bad["detail"],
         f"{_c4b_switch_bad['status']}｜{_c4b_switch_bad['detail'][:140]}"),
        ("C4b★ 整日临时 4h 节奏（前有 1h→4h、后有 4h→1h，两个切换日逐点自证）⇒ PASS",
         _c4b_regime["status"] == "PASS" and "临时节奏" in _c4b_regime["detail"],
         f"{_c4b_regime['status']}｜{_c4b_regime['detail'][:160]}"),
        ("C4b★ 负例：临时节奏日**少一个点**（5 点而非 6）⇒ **仍 FAIL**（'整日临时节奏'不洗掉真缺口）",
         _c4b_regime_bad["status"] == "FAIL" and "SW3USDT" in _c4b_regime_bad["detail"],
         f"{_c4b_regime_bad['status']}｜{_c4b_regime_bad['detail'][:140]}"),
    ]

    # 🔴 2026-12-20（DEF-20261208-02 / DEF-20261210-02）：**切进**更稀节奏（1h→4h）的日中切换日，
    #    切点后的点是**零点锚定的 4h 网格**（00/04/08/…/20），不是「切点 + 4h」。
    #    真实现场 BIGTIMEUSDT：11-29 = 00..18 逐小时 + 20:00；11-30~12-03 整日 4h（6 点）；
    #    12-04 = 00/04/08 + 09..23（4h→1h）；两侧 24 点。旧模型把 11-29 判成「不是切换日」⇒
    #    12-01..12-03 判 6/24 ⇒ 必红（b8 由此长红 9 天）。
    _h1to4_mis = list(range(0, 19)) + [20]                 # 19 点：0..18 逐小时 + 20:00（4h 网格点）
    _h4to1_real = [0, 4, 8] + list(range(9, 24))           # 18 点：00/04/08 后切回 1h

    def _bt_spec(bad_day=None, bad_hours=None, bad_switch=False):
        d = {**_h24_offs(-1, -6), -7: list(_h4to1_real),
             -8: _h4, -9: _h4, -10: _h4, -11: _h4,
             -12: list(_h1to4_mis)}
        d.update({o: _h24 for o in range(-13, -19, -1)})
        if bad_switch:
            # 破坏结构：逐小时到 19:00、没有 20:00（4h 网格点）⇒ 不对应任何 gp→gn 网格拼接
            d[-12] = list(range(0, 20))
        if bad_day is not None:
            d[bad_day] = bad_hours
        return {"BTUSDT": d}

    _c4b_bt = _mk_funding_times(_bt_spec())
    _c4b_bt_bad = _mk_funding_times(_bt_spec(bad_day=-9, bad_hours=[0, 4]))
    _c4b_bt_swbad = _mk_funding_times(_bt_spec(bad_switch=True))
    cases += [
        ("C4b★ 1h→4h 跨日切换（切点 19:00 不在 4h 网格上）：11-29=0..18+20:00、11-30~12-03 整日 4h、"
         "12-04=00/04/08+09..23 ⇒ PASS（旧模型切点后按『切点+4h』排 ⇒ 12-01..03 判 6/24 必红）",
         _c4b_bt["status"] == "PASS" and "临时节奏" in _c4b_bt["detail"],
         f"{_c4b_bt['status']}｜{_c4b_bt['detail'][:200]}"),
        ("C4b★ 负例：同一形态里 4h 日只剩 00/04 两点（真缺 4 点）⇒ **仍 FAIL** 且点名",
         _c4b_bt_bad["status"] == "FAIL" and "BTUSDT" in _c4b_bt_bad["detail"],
         f"{_c4b_bt_bad['status']}｜{_c4b_bt_bad['detail'][:160]}"),
        ("C4b★ 负例：切换日不成网格拼接（逐小时到 19:00、没有 20:00）⇒ 整日 4h 的『有证链』断 ⇒ **仍 FAIL**",
         _c4b_bt_swbad["status"] == "FAIL" and "BTUSDT" in _c4b_bt_swbad["detail"],
         f"{_c4b_bt_swbad['status']}｜{_c4b_bt_swbad['detail'][:160]}"),
    ]

    # 负例（DEF-20261208-02 验收 ①）：**孤立** 6 点日（前后都是 24、无任何切换证据）⇒ 仍判 6/24。
    # 这是"真缺 18 点（当日其余 3h 缺失）"的形态：不许被"4h 网格"当借口放过。
    _iso = {**_h24_offs(-1, -6), -7: _h4, **{o: _h24 for o in range(-8, -19, -1)}}
    _c4b_iso6 = _mk_funding_times({"ISOUSDT": _iso})
    cases.append(("C4b★ 负例：孤立 6 点日（前后都是 24 点、无切换证据）⇒ 仍 FAIL 6/24（真缺 18 点不放过）",
                  _c4b_iso6["status"] == "FAIL" and "ISOUSDT" in _c4b_iso6["detail"]
                  and "(6/24)" in _c4b_iso6["detail"],
                  f"{_c4b_iso6['status']}｜{_c4b_iso6['detail'][:160]}"))

    # ---- C10：资金费**标记价可用率**（2026-10-20，生产模式"资金费仍有很大缺漏"的本体判据）----
    # 为什么必须有它：C1/C3/C4b/C7 数的都是"**有没有行**"，而引擎 fail-closed 丢的是
    # "**行在但 mark_price 无效**" —— 修前全库 47.2% 的行属于这一类，所有日级/点级判据全绿。
    # 用**内存库**造同形（不连生产 lake）：走真 SQL + 真判据，不是只测纯函数。
    def _mk_mark(bad_ratio: float, *, syms=("AAUSDT",), n_days=40, nuid=None, n_bad=None):
        """造 `n_days` 天 × 3 点的 funding（每符号一份）+ 1d kline 覆盖；按比例把 mark_price 置 NULL。"""
        import duckdb as _dk
        _c = _dk.connect()
        _c.execute("CREATE TABLE kline (symbol VARCHAR, freq VARCHAR, ts TIMESTAMP)")
        _c.execute("CREATE TABLE funding (symbol VARCHAR, funding_time TIMESTAMP, "
                   "funding_rate DOUBLE, mark_price DOUBLE)")
        _t0 = datetime(2026, 8, 1)
        _rows, _krows = [], []
        for s in syms:
            _krows.append((s, "1d", _t0))
            _krows.append((s, "1d", _t0 + timedelta(days=n_days)))
            _n = n_days * 3
            _nb = int(round(_n * bad_ratio)) if n_bad is None else int(n_bad)
            for i in range(_n):
                _t = _t0 + timedelta(hours=8 * i)
                _rows.append((s, _t, 0.0001, None if i < _nb else 100.0 + i))
        _c.executemany("INSERT INTO kline VALUES (?,?,?)", _krows)
        _c.executemany("INSERT INTO funding VALUES (?,?,?,?)", _rows)
        _r = Report()
        c10_funding_mark_price(_c, _r)
        _c.close()
        return _r.checks[0]

    _c10_ok = _mk_mark(0.0)
    _c10_all = _mk_mark(1.0)
    _c10_half = _mk_mark(0.472)      # 真库修前的实测形状
    _c10_tiny = _mk_mark(0.0, n_bad=1)   # 1/120 = 0.8%：有无效但低于 1% 线 ⇒ WARN（不许静默 PASS）
    _c10_one = _mk_mark(0.5, syms=("AAUSDT", "BBUSDT", "CCUSDT"))   # 三只都 50% ⇒ 全局 50%
    cases += [
        ("C10 全可用 ⇒ PASS 且给出可判读的行数",
         _c10_ok["status"] == "PASS" and "引擎全部可用" in _c10_ok["detail"],
         f"{_c10_ok['status']}｜{_c10_ok['detail'][:110]}"),
        # 2026-10-28 更正（B3 同源轮）：判词由「引擎丢行 ⇒ 成本静默按 0 计」改为
        # 「这些行**喂不进引擎**（引擎整表 fail-closed 会拒跑整轮）」⇒ 本断言跟着改，
        # 并**同时**要求新措辞出现（旧措辞若回归，这里也会红）。
        ("C10🔴 全无效 ⇒ FAIL（这些行喂不进引擎，整轮会因 fail-closed 被拒）",
         _c10_all["status"] == "FAIL" and "喂不进引擎" in _c10_all["detail"]
         and "静默按 0 计" not in _c10_all["detail"],
         f"{_c10_all['status']}｜{_c10_all['detail'][:120]}"),
        ("C10🔴 47.2% 无效（修前真库形状）⇒ FAIL",
         _c10_half["status"] == "FAIL", f"{_c10_half['status']}｜{_c10_half['detail'][:120]}"),
        ("C10 有少量无效但远低于 1% 线 ⇒ **WARN**（如实可见，不许当 PASS）",
         _c10_tiny["status"] == "WARN", f"{_c10_tiny['status']}｜{_c10_tiny['detail'][:120]}"),
        ("C10 判据带**修复入口**（红了怎么办必须写出来，否则就是永久假红）",
         "加密归档源.py --datasets mark_price" in _c10_half["detail"], "fix-hint"),
        ("C10 纯函数：行数不足 `sym_min_rows` 的符号不进「逐符号不达标」桶（防小样本噪声）",
         mark_usable_stats([("X", 5, 5)], sym_min_rows=30)["worst"] == []
         and mark_usable_stats([("Y", 300, 300)], sym_min_rows=30)["worst"] != [],
         "small-sample"),
        ("C10 纯函数：空输入 ⇒ WARN（不是 PASS —— 判不了就别说过关）",
         mark_usable_stats([])["status"] == "WARN", "vacuous"),
    ]
    # C10 归因列（2026-11-10，数据侧三件套 ①）：源侧缺 / 待补 / 未知 三分支 + 真读原始层 + 起点同值。
    cases += _selftest_c10_attrib_cases()
    # C10-不可愈（2026-12-02，DEF-20261120-02，老板 08:25 批）：源侧缺不计入无效行，
    #   可愈的 pending/undownloaded/unknown 照旧计入 ⇒ 三例（①扣生效 ②不扣回 FAIL ③可愈不豁免）。
    cases += _selftest_c10_incurable_cases()

    # ── 2026-12-02（Cleaner B，实测事故）：`--only` 的**大小写 + 缺项**两件必红 ────────────
    #    事故形态：`--only C4b` 跑了 C1/C9、**一条 C4b 都没有**，结论却打 `PASS`
    #    （入参 `.upper()` 归一 vs cid 混合大小写 `C4b`/`C20b`/`C18c`）。
    def _only_probe() -> tuple:
        _r = Report(); _r.only = {"C4B"}
        _hit = {"n": 0}

        def _fn():
            _hit["n"] += 1
        _r.step("probe_b", _fn, cid="C4b", cname="probe")     # 混合大小写 ⇒ 必须跑
        _r.step("probe_other", _fn, cid="C10", cname="probe")  # 未请求 ⇒ 必须被过滤
        _m = Report(); _m.only = {"C4B", "C99"}
        _m.add("C4b", "x", "PASS", "")
        _ok1 = Report(); _ok1.only = {"C4B"}          # 请求的项**确实产出了** ⇒ 缺项集必须为空
        _ok1.add("C4b", "x", "PASS", "")
        return _hit["n"], only_missing(_m), only_missing(_ok1)
    _n_probe, _miss_probe, _miss_empty = _only_probe()
    cases += [
        ("--only🔴 大小写不敏感：请求 `C4B` 时 cid=`C4b` 的项**必须真跑**，未请求的必须被过滤",
         _n_probe == 1, f"实际被调用 {_n_probe} 次（期望 1：只跑 C4b）"),
        ("--only🔴 请求了却没产出的 ID ⇒ 必须被点名（不许拿空报告冒充通过）",
         _miss_probe == ["C99"], f"missing={_miss_probe}（期望 ['C99']）"),
        ("--only 全部产出 ⇒ 缺项集为空（不误报）", _miss_empty == [], f"missing={_miss_empty}"),
    ]

    # ── 2026-10-21（老板批准的三个口径）各配一条能变红的回归 ─────────────────────────
    import json as _json
    import tempfile as _tf

    def _ledger_rejects() -> bool:
        """三条坏账本各自必须抛 ValueError；一条好账本必须读得出且豁免生效。"""
        ok = {"schema": 1, "entries": [
            {"symbol": "TLMUSDT", "freqs": ["1h"], "lo": "2023-03-01", "hi": "2023-03-29",
             "reason": "源侧 0 根", "evidence": {"rest_rows": 0}}]}
        bads = [{"entries": [{"symbol": "T", "freqs": ["1h"], "lo": "2023-03-01",
                              "hi": "2023-03-02", "evidence": {"x": 1}}]},          # 缺 reason
                {"entries": [{"symbol": "T", "freqs": ["1h"], "lo": "2023-03-01",
                              "hi": "2023-03-02", "reason": "r"}]},                 # 缺 evidence
                {"entries": [{"symbol": "T", "lo": "2023-03-01", "hi": "2023-03-02",
                              "reason": "r", "evidence": {"x": 1}}]}]               # 缺 freqs
        with _tf.TemporaryDirectory() as d:
            p = Path(d) / "ok.json"
            p.write_text(_json.dumps(ok, ensure_ascii=False), encoding="utf-8")
            got = load_source_gaps(p)
            if not got or not gap_exempt(got, "TLMUSDT", "1h", "2023-03-10"):
                return False
            for i, b in enumerate(bads):
                pb = Path(d) / f"bad{i}.json"
                pb.write_text(_json.dumps(b, ensure_ascii=False), encoding="utf-8")
                try:
                    load_source_gaps(pb)
                except ValueError:
                    continue
                return False
        return True

    _sg_entries = [{"symbol": "TLMUSDT", "freqs": ["1h", "8h"], "lo": "2023-03-01",
                    "hi": "2023-03-29", "reason": "源侧 0 根", "evidence": {"rest_rows": 0}}]
    cases += [
        # ① 源侧结构缺段豁免：几何正确（周期×日期区间都要对上）
        ("C3★ 源侧缺段豁免：命中区间内 ⇒ 豁免；周期不符 / 区间外 ⇒ **不**豁免（不许放宽成一刀切）",
         gap_exempt(_sg_entries, "TLMUSDT", "1h", "2023-03-15")
         and gap_exempt(_sg_entries, "TLMUSDT", "1h", "2023-03-29")
         and not gap_exempt(_sg_entries, "TLMUSDT", "1h", "2023-03-30")
         and not gap_exempt(_sg_entries, "TLMUSDT", "15m", "2023-03-15")
         and not gap_exempt(_sg_entries, "BTCUSDT", "1h", "2023-03-15"),
         "命中/周期不符/区间外/标的不符 四态"),
        # ② 账本防滥用：缺 reason 或 evidence 必须抛（不许当静音开关）
        ("C3★ 源侧缺段账本：缺 `reason`/`evidence`/`freqs` 一律**抛错**（判据随即判红）",
         _ledger_rejects(),
         "缺字段三条各抛一次 + 好账本读得出"),
        # ③ 阈值按"1 天节奏"对齐：任一键 < 26h 就说明又漂回"按粒度给阈值"
        ("C7★ 滞后阈值全部 ≥ 26h（= 数据入库改 23:00 一次性后的节奏；漂回 3h/9h 即红）",
         all(v >= 26.0 for v in LAG_LIMIT.values()),
         f"min={min(LAG_LIMIT.values())} 键数={len(LAG_LIMIT)}"),
        # ④ C3 判据日必须真的用上 graded_end（源码级：改回 today 就红）
        ("C3★ 源码里整天缺失的 SQL 用的是 `graded_end`（宽限常量真接进去了，不是摆设）",
         "e.d < DATE '{graded_end}'" in open(__file__, encoding="utf-8").read()
         and LATEST_DAY_GRACE_DAYS >= 1,
         f"LATEST_DAY_GRACE_DAYS={LATEST_DAY_GRACE_DAYS}"),
    ]

    # ── 2026-10-25（DEF-20261025-01 验收 ④）：**库上真跑**的离线回归 ───────────────────
    # 前面几百例都是"纯函数 + 源码级"自证，而本轮改的恰恰是 **SQL 执行方式**
    # （C2 的按标的分块、C3 的单趟台账 + SQL 派生）—— 纯函数测不到。
    # 这里在**内存 DuckDB** 里搭一张 mini `kline`（不连 lake、不联网、秒级），
    # 直接调 `c2_unique` / `c3_minute_continuity` 看它们**能不能变红**：
    #   · 重复行出现在**最后一块**（25 只 × max_symbols=20 ⇒ 2 块）⇒ 少扫一块就漏 ⇒ 必须 FAIL；
    #   · 缺一天 / 根数不足 / 账本 ok 的缺口 ⇒ 三个桶各自必须判红（口径不许放宽）。
    cases += _selftest_db_cases()
    # C11（2026-10-26，DEF-20261024-05）：频段水位 + 策略池齐整度 —— 内存库里搭一份
    # "5m 逐标的不齐"的现场，判据**必须变红**（这是本单唯一能反复证明"判据有牙口"的方式）。
    cases += _selftest_c11_cases()
    # C12（2026-10-26，DEF-20261026-21）：原始层→库 对账 —— 现场形状（原始层到 10-26、
    # 库 1h/4h/8h 停在 10-23）必须红；"只差 1 天"与"零星 1 只"必须绿。
    cases += _selftest_c12_cases()
    # C13（2026-10-27，DEF-20261027-08）：读**真台账文件**判「续跑有没有前进」+ 单轮墙钟。
    cases += _selftest_c13_cases()
    # C14（2026-10-27，DEF-20261026-21 判据②）：账本逐日行数 ↔ 库里实存（纯函数 + 内存库真 SQL）。
    cases += _selftest_c14_cases()
    # C16（2026-10-29，DEF-20261029-05）：**逐日逐档标的覆盖率** —— 内存库里删掉某天某档 20% 行，
    # 判据（宽限期过后）必须 FAIL 且点名那个 (档,日)；统计族同等对待；UTC 今天不算缺口。
    cases += _selftest_c16_cases()
    # C17（2026-11-01，DEF-20261031-09 ①）：**magic 目标 ↔ 持仓**两侧独立比对 ——
    # 「目标=0 仍有仓」「超腿寿命」「明细无 targets_full」都必须能判红；空仓期必须绿。
    cases += _selftest_c17_cases()
    # C15（2026-11-03，metrics_5m 10-25 账实分叉）：有损基线归因 —— 六例，见该函数 docstring。
    cases += _selftest_c15_cases()
    # C6b（2026-11-04，在飞日误报）：层次化账本 —— 内存库里造「在飞日只有明细、没有 unit 行」
    # 的真实现场（08:15 批处理的 b5 tail-refresh 就会造出来）⇒ 旧判据每天红，新口径只豁免在飞日。
    cases += _selftest_c6b_cases()
    # C19（2026-11-10，体检报告 P0-3）：三张表**没有新鲜度判据** ⇒ 停更 9~13 天全绿。
    # 九例纯函数负例（造旧水位 / 整月丢失 / 首月豁免 / 当月不算 / 注册表漏标的 / 阈值没放宽）。
    cases += _selftest_c19_cases()
    # C18e（2026-11-10，**判据假绿口子**）：C18b 是 14 天滚动窗 ⇒ 塌方日滑出窗口后那盏红
    # 自己消失（缺口被遗忘）。七例：滑出窗口仍判红 / 修好后转绿且留档 / 缺日仍可见 /
    # 历史遗留只 WARN 但结论行报条数 / 台账坏了 fail-closed / 合并只增不删 / 首建回扫有边界。
    cases += _selftest_c18e_cases()
    # C20（2026-11-18 立，2026-11-19 改行级出处口径）：funding 出处结构 ——
    #   归档覆盖的行算可证；负例必须点名 symbol + 日期；⑩ 是"防恒绿"（清空归档证据必红）。
    cases += _selftest_c20_cases()
    # C20b（2026-11-19，DEF-20261118-05/-06 的防假绿伴生判据）：`funding` 每行都必须有
    #   出处标注（src + source 都不许空）—— 四例：全标注通过 / src 置空点名 / source 空串 / 空表 SKIP。
    cases += _selftest_c20b_cases()
    # C21（2026-11-18，DEF-20261110-03）：账本 unit 行 status 只许 ok —— 四例：全 ok 通过 /
    #   partial、fail 各点名 / status=NULL 也算非 ok（fail-closed）/ 无 unit 行 SKIP。
    cases += _selftest_c21_cases()
    # C22-C′（2026-12-01，DEF-20261118-09）：taker 桶语义**可见化** —— 声明↔行级 source
    #   不符必须红（③④ 两向负例），真实数据方向 ①② 对照；混合源不按天定罪（⑤）。
    cases += _selftest_c22_cases()
    # C23（2026-11-30，DEF-20261127-01）：统计族长表月度空档 —— legacy 段 WARN、其它空档 FAIL；
    # 内存库合成「2025 年缺 long_short」必须红（不许静默 PASS）。
    cases += _selftest_c23_cases()

    bad = 0
    out("【离线判据自证（C3 缺口分档+收敛 / C7 覆盖+逐标的水位 / C4 资金费结构 / C9 周期契约）】")
    for label, cond, detail in cases:
        out(f"  {'✓' if cond else '✗'} {label} —— {detail}")
        bad += 0 if cond else 1
    out(f"  自证 {len(cases) - bad}/{len(cases)} 通过 ==> {'PASS' if not bad else 'FAIL'}")
    return 1 if bad else 0


# ---------------------------------------------------------------- main

# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("加密质检")
_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）


def main(argv: list) -> int:
    if "--selftest" in argv or "--self-test" in argv:
        return selftest()             # 离线判据自证（CD-CR-04，不连库；见该函数 docstring）
    full = "--full" in argv          # C15 重档（逐日 count(*) 对账，分钟级）；缺省只跑轻档
    as_json = "--json" in argv
    online = "--online" in argv
    use_baseline = "--no-baseline" not in argv      # Q10(c)：不读不写"缺口收敛"基线
    # 🆕 B3b（2026-10-30）：**轻档** —— 跳过 C2 唯一键（211s，占本域 262s 的 81%，且几乎恒绿）。
    #    只由门禁的非全量档（`--sec/--dev/--affect`）传；**全量/交付档不传 ⇒ 覆盖不减**。
    #    跳过时判据记 **SKIP**（不是 PASS）—— "没验"必须与"验过"区分开。
    no_uniq = "--no-uniq" in argv
    # 🆕 2026-11-30（DEF-20261111-05）：`--only C17,c21` 人工只跑若干项；
    #    `--c17-input <dir>` 给 C17 注入本地台账目录（等价于临时设 `ADATA_STATE_DIR`）。
    #    两者都**只影响本进程**：门禁/日更不传 ⇒ 生产覆盖与判据口径不变。
    only_ids: set[str] = set()
    c17_input = ""
    i = 0
    while i < len(argv):
        if argv[i] == "--only" and i + 1 < len(argv):
            only_ids = {x.strip().upper() for x in argv[i + 1].split(",") if x.strip()}
            i += 2
            continue
        if argv[i] == "--c17-input" and i + 1 < len(argv):
            c17_input = argv[i + 1]
            i += 2
            continue
        i += 1
    if c17_input:
        if not Path(c17_input).is_dir():
            print(f"bad_args: `--c17-input` 不是目录：{c17_input}", flush=True)
            return 2
        os.environ["ADATA_STATE_DIR"] = str(Path(c17_input).resolve())
        print(f"（C17 本地台账注入：ADATA_STATE_DIR={os.environ['ADATA_STATE_DIR']}）", flush=True)
    symbols: list = []
    seed = 20261002
    funding_n = 2                     # C8② 资金费对拍抽样只数（--funding-xcheck 覆盖）
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--symbols":
            symbols = [x.strip().upper() for x in argv[i + 1].split(",") if x.strip()]
            i += 2
            continue
        if a == "--seed":
            seed = int(argv[i + 1])
            i += 2
            continue
        if a == "--funding-xcheck":
            funding_n = max(0, int(argv[i + 1]))
            i += 2
            continue
        i += 1

    t0 = time.time()
    rep = Report()
    rep.only = only_ids
    if only_ids:
        print(f"（人工只跑 {','.join(sorted(only_ids))} —— 其余项不跑、不计入本轮结论）", flush=True)
    out("加密域质检（ducklake_crypto，UTC 口径）")
    # 🔴 C9 **先于连接**跑（2026-10-17）：它判的是**代码契约**（产线缺省周期集 ↔ 本文判据集），
    # 与库/网络全无关 ⇒ 库挂不上时也必须给结论（否则"库坏了"会把契约盲区一起藏掉）。
    c9_freq_contract(rep)
    try:
        con = connect()
    except Exception as e:                                    # noqa: BLE001
        rep.add("C0", "库可挂载", "FAIL", str(e)[:200])
        emit(as_json, rep, t0)
        return 1
    c1_tables(con, rep)
    # C18（2026-11-10，B9）：三张 v2 新表的结构与覆盖 —— C1 只判"在且非空"，
    # 判不了"唯一键有没有重复 / 某天是不是只剩几只 / period_h 写没写错"。
    # `obs` 只接收 C18b 的**扫描事实**（不参与 C18 自己的判定），交给下面的 C18e 记账。
    _c18_obs: list = []
    rep.step("c18_v2_tables", c18_v2_tables, con, rep, check_uniq=not no_uniq,
             obs=_c18_obs, cid="C18", cname="v2 新表（3 张）")
    # C18e（2026-11-10）：**C18b 的滑窗遗忘补口** —— C18b 的 14 天窗一滑，「曾红过的日子」
    # 就再也不被报出（10-19~10-24 那 6 天已全部滑出）。本条把它们登记成台账并**逐轮复检**：
    # 活红（C18b 在窗内抓到过）滑出窗口后仍判 **FAIL**；只登记历史遗留时 **WARN + 结论行报条数**。
    # ⚠️ 判据是**变严**：不放宽任何既有口径（C18b 的 14 天/50% 一个字没改）。
    rep.step("c18e_ledger", c18e_ledger, con, rep, obs=_c18_obs, write=use_baseline,
             cid="C18e", cname="历史薄日台账")
    # C19（2026-11-10，体检报告 P0-3）：`funding_effective` 停更 13 天 / `daily_universe` 停更
    # 10 天 / `symbol_meta` 停更 9 天，而三张表**一条新鲜度判据都没有**（C18b 的窗口右端取
    # 各表自身最新一天 ⇒ 停更表在自己窗口里天天"齐"）。本条按各表**真实产出节奏**判水位：
    # 月度物化两张 ⇒ 已收线月必须满月；注册表 ⇒ 水位 WARN + 覆盖面 FAIL。
    rep.step("c19_freshness", c19_freshness, con, rep,
             cid="C19", cname="三表新鲜度（月度物化 / 注册表）")
    if no_uniq:
        rep.add("C2", "唯一键无重复", "SKIP", "轻档跳过（--no-uniq）—— 全量档会真跑；别把 SKIP 当 PASS")
    else:
        rep.step("c2_unique", c2_unique, con, rep, cid="C2", cname="唯一键无重复")
    rep.step("c3_continuity", c3_minute_continuity, con, rep, symbols, use_baseline=use_baseline,
             cid="C3", cname="周期连续性")
    rep.step("c4_funding", c4_funding, con, rep, cid="C4", cname="资金费结构")
    rep.step("c4b_funding_points", c4b_funding_points, con, rep,
             cid="C4b", cname="资金费点级完整性")   # 2026-10-18 E-07：日级判据看不见「点级缺条」
    rep.step("c10_funding_mark_price", c10_funding_mark_price, con, rep,
             cid="C10", cname="资金费标记价可用率")   # 2026-10-20：日级/点级都看不见「有行但标记价无效」
    rep.step("c5_internal", c5_internal, con, rep, cid="C5", cname="统计类内部一致")
    rep.step("c6_import_log", c6_import_log, con, rep, cid="C6", cname="import_log 无积压")
    # 2026-10-28 P4.3（lead 拍板）：两层账本（unit / symbol）的内部一致性 —— 防"两套账打架"
    rep.step("c6b_check", c6b_check, con, rep, cid="C6b", cname="层次化账本一致")
    # 2026-10-28 P4.3 收尾（lead 点名）：事实层↔业务层逐日对账（轻档缺省 / 硬档 --full）
    rep.step("c15_fact_vs_lake", c15_fact_vs_lake, con, rep, full,
             cid="C15", cname="事实层↔业务层逐日对账")
    # C15b 只在 --full：内容摘要要读两侧全量（~2-4 分钟）
    if full:
        rep.step("c15b_content", c15b_content, con, rep,
                 cid="C15b", cname="事实层↔业务层内容一致")
    # C7 三条判据共用**一次** kline 水位扫描（2026-10-25 DEF-20261025-01）：
    # 原先三条各扫各的（8+8+1 次全表扫，实测 ~50s @9.35 亿行）；三者要的是同一个
    # {(标的,周期) → 最后 ts}。**扫描次数变了，三条判据的口径一个字没变**。
    _wm = rep.step("c7_watermarks", kline_watermarks, con,
                   cid="C7", cname="kline 水位扫描（C7 三条共用）")
    if _wm is not None:
        rep.step("c7_coverage", c7_coverage, con, rep, wmax=_wm,
                 cid="C7", cname="标的覆盖（逐 freq）")   # CD-CR-04：逐 freq 的标的覆盖（事实必须可见）
        rep.step("c7_freshness", c7_freshness, con, rep, wmax=_wm,
                 cid="C7", cname="水位新鲜度")
        rep.step("c7_symbol_staleness", c7_symbol_staleness, con, rep, wmax=_wm,
                 cid="C7", cname="逐标的水位落后")  # DEF-20261017-03：**逐标的**水位（全局水位看不见落后标的）
    # C11（2026-10-26，DEF-20261024-05）：频段间水位差 + 策略池 5m 逐时刻齐整度 ——
    # C1~C10 全绿过而"40 只取交集只剩 87 根"，因为**没有任何判据看过这件事**。
    rep.step("c11_freq_coverage", c11_freq_coverage, con, rep,
             cid="C11", cname="频段水位 / 策略池齐整度")
    # C12（2026-10-26，DEF-20261026-21）：**库外锚** —— 原始层已取到的日子，库里必须有。
    # C11 与 C7 的锚都在库内（库整体停更时互相印证为绿），本条是唯一的外部锚。
    rep.step("c12_raw_lake", c12_raw_lake, con, rep, wmax=_wm,
             cid="C12", cname="原始层→库 对账")
    # C13（2026-10-27，DEF-20261027-08）：**读日更台账**看 c1 有没有真在推进 ——
    # C11/C12 的锚都在"数据在哪"，本条看"任务在不在动"（"永远未跑完"是判据盲区）。
    rep.step("c13_c1_progress", c13_c1_progress, rep,
             cid="C13", cname="日更 c1 推进量")
    # C14（2026-10-27，DEF-20261026-21 判据②）：**账本逐日行数 ↔ 库里实存**的逐单位对账 ——
    # C12b 只看"末根 bar 日 vs 账本最新 trade_date"，看不见"账本说落了 N 行、库里只有 M 行"。
    rep.step("c14_ledger_lake", c14_ledger_lake, con, rep,
             cid="C14", cname="账本↔库 逐日行数对账")
    # C16（2026-10-29，DEF-20261029-05）：**逐日逐档标的覆盖率** —— C1~C15b 全部看不见
    #   "某天只覆盖 60% 标的"（C7 看水位、C3 看整天存量、C15 比两层一致 ⇒ 一致地缺 = 全绿）。
    rep.step("c16_day_coverage", c16_day_coverage, con, rep,
             cid="C16", cname="逐日逐档标的覆盖率")
    # C17（2026-11-01，DEF-20261031-09 acceptance ①）：**magic 目标 ↔ 持仓** 两侧独立比对 ——
    #   既有 selfcheck C4「无卡仓」只读 `intraday_positions`（magic 从不写它）⇒ 恒绿，
    #   而同一轮 C8 报「持仓 N 只」⇒ 两条判据自相矛盾。本条读 `<state>/`（无 state 则 SKIP，
    #   不是通过）。见本文件 C17 段的「落点异议」。
    rep.step("c17_magic_targets", c17_magic_targets, rep,
             cid="C17", cname="magic 目标↔持仓一致")
    # C20（2026-11-18，DEF-20261118-06/-05）：**funding 出处结构** —— C1~C19 全在核
    #   "行数/水位/一致性"，没有一条核"这一行是源里抓的、还是兜底填的" ⇒ 44%（2026 年 89.7%）
    #   baseline 假值能在门禁全绿下长期存活。本条只读 `funding.src`（不判值域），按
    #   标的×年×src 聚合；红线 = 全表 ≤5% / BTC 旧窗 =0 / BTC 2025+ 真实 ≥95%。
    rep.step("c20_funding_src", c20_funding_src, con, rep,
             cid="C20", cname="funding 出处结构（baseline 占比）")
    # C21（2026-11-18，DEF-20261110-03）：**import_log unit 行状态只许 ok** —— 消费方
    #   `内容指纹.py::_unsettled` 只排 partial、不排 fail，unit 出现非 ok 会静默进基线
    #   （少检而非报错）。"unit.rows == 明细合计"的作用域由 C6b 判，本项不重复判。
    rep.step("c21_unit_ledger", c21_unit_ledger, con, rep,
             cid="C21", cname="账本 unit 行状态（只许 ok）")
    # 🔴 C22 接线（2026-12-01，DEF-20261118-09 收口）：判据本体 `c22_taker_guard` 与
    #   `c22_taker_guard_verdict` 早就写好了，但**从来没被 `rep.step` 注册过** ⇒ 实测
    #   `--only C22` 一条 C22 都不打（判据存在而看不见 = 它自己 docstring 里警告的
    #   "假绿通道"）。DEF-20261118-09 的 B 方案（拒绝覆盖 + 覆盖表可验）**全靠这条**才可证
    #   ⇒ 补上注册，与 C21/C20b/C23 同档跑。
    rep.step("c22_taker_guard", c22_taker_guard, con, rep,
             cid="C22", cname="Vision taker 桶语义守卫留痕（不静默覆盖）")
    # C20b（2026-11-19）：**防假绿伴生判据** —— C20 把"该月有归档"的行算可证；若有行
    # `src`/`source` 都没标（历史上 P1 期间 393,908 行 `src IS NULL`），C20 要么把它算成
    # 不可证（安全侧）、要么在覆盖月份里错当可证（假绿通道）。本项直接钉死"每行都必须有标注"，
    # 变严、无豁免；`--relabel-src` 落完后应为 0。
    rep.step("c20b_funding_provenance", c20b_funding_provenance, con, rep,
             cid="C20b", cname="funding 出处标注完整性（src/source 不许为空）")
    # C23（2026-11-30，DEF-20261127-01）：**统计族长表月度空档** —— C1 只判"表在非空"、
    #   RECENT_ONLY 只看近端 ⇒ 2024-03~2026-08 整段 30 个月空可以全绿。本项按月度覆盖判：
    #   已声明的 legacy 段 ⇒ WARN（带原因）；任何其它空档 ⇒ FAIL（合成 2025 年缺口的回归）。
    rep.step("c24_mark_price_values", c24_mark_price_values, con, rep,
             cid="C24", cname="标记价值完整性（非 REST 行的值）")
    rep.step("c23_legacy_gap", c23_legacy_gap, con, rep,
             cid="C23", cname="统计族长表月度空档（legacy-partial）")
    if online:
        rep.step("c8_online", c8_online, con, rep, symbols, seed, funding_n,
                 cid="C8", cname="抽样对拍")
    else:
        rep.add("C8", "抽样对拍", "SKIP", "未加 --online（离线模式不打网络）")
    con.close()
    return emit(as_json, rep, t0)


def emit(as_json: bool, rep: Report, t0: float) -> int:
    rc = 1 if rep.failed else 0
    # 🔴 2026-12-02（Cleaner B）：`--only` 请求了却没产出的 ID ⇒ rc=2（bad_args），
    #    不许用"其余项没跑"的空报告冒充通过（见 `only_missing` 的说明）。
    _only_missing = only_missing(rep)
    if _only_missing:
        rc = 2
    wall_ms = int(round((time.time() - t0) * 1000))
    rss = peak_rss_mb()
    notes = [f"{c['id']} {c['name']}: {c['detail']}"
             for c in rep.checks if c["status"] in ("FAIL", "WARN")]
    # 🔴 **把 SKIP 数摆出来**（2026-10-02 全项目审查 TE-03 修）：
    # `C8`（唯一能与交易所真值对拍的判据）在**门禁里恒 SKIP** —— 门禁不传 `--online`
    # （离线是设计）。原先汇总行只报 FAIL/WARN，读者会以为 8 条判据**都验过了**。
    # 显式报 SKIP 数 + 提示，让"没验"与"验过且通过"在输出里长得不一样。
    _skip = sum(1 for c in rep.checks if c["status"] == "SKIP")
    # 🆕 2026-11-10（C18e）：把**历史薄日台账**的条数**挂在结论行上**（与 verdict 同一行）。
    # 为什么必须挂这里：台账里"已登记但未修复"的日子按设计多数只判 WARN，而 WARN 在门禁里
    # 不使 rc≠0 ⇒ 只写在明细里 = 迟早没人看见。老板的验收口径原话是"要么仍 FAIL，要么进台账并
    # **在结论行显式报出条数**（'没验/已登记'不许静默）"。
    _led = getattr(rep, "c18e_line", "")
    out(f"结论 {rep.verdict}（FAIL {rep.failed} / WARN {rep.warned} / SKIP {_skip}）"
        + (f"｜⛔ `--only` 未产出：{','.join(_only_missing)}"
           f"（ID 拼错、或该项需要前置旗标如 --full/--online）**本轮不算通过**（rc=2）"
           if _only_missing else "")
        + (f"｜{_led}" if _led else "")
        + f" 耗时 {wall_ms / 1000:.1f}s｜峰值 RSS {rss}MB")
    if rep.step_ms:
        # 给"哪一项吃了多少"一个**常显**的事实行（2026-10-25 DEF-20261025-01）：
        # 这一轮之前没人量得出"320s 里 C2 占了 166s"，只能靠大概猜。
        _slow = sorted(rep.step_ms.items(), key=lambda kv: -kv[1])
        out("  逐项耗时："
            + "，".join(f"{k} {v / 1000:.1f}s" for k, v in _slow if v >= 200))
    if _skip:
        out(f"  ⚠️ {_skip} 条判据**本次未验**（多为需 --online 的抽样对拍）—— "
            f"离线通过 ≠ 全验通过")
    if as_json:
        # 照 T 系列契约：{verdict, notes}；额外给 checks 便于逐项判读
        # 🔴 2026-10-25（DEF-20261025-01 第 5 条）：新增 `wall_ms` / `peak_rss_mb` / `step_ms`
        #    —— **只加字段不改既有字段**（契约冻结清单 §"只许加不许改"）。
        print(json.dumps({"schema": 1, "ok": rc == 0, "command": CMD,
                          "data": {"verdict": rep.verdict, "checks": rep.checks,
                                   "failed": rep.failed, "warned": rep.warned,
                                   "notes": notes,
                                   "only_missing": _only_missing,
                                   "wall_ms": wall_ms, "peak_rss_mb": rss,
                                   "step_ms": dict(sorted(rep.step_ms.items(),
                                                          key=lambda kv: -kv[1]))},
                          "elapsed_s": round(wall_ms / 1000.0, 1)}, default=str), flush=True)
    return rc


if __name__ == "__main__":
    guard_argv(_KNOWN_FLAGS, __doc__,
               value_flags=("--symbols", "--seed", "--funding-xcheck",
                           "--only", "--c17-input"),
               command=CMD, allow_positional=False)
    sys.exit(main(sys.argv[1:]))
