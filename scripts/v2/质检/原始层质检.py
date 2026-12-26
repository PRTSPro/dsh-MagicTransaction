# -*- coding: utf-8 -*-
r"""原始层质检 —— 「lake 有数据 ⇒ 原始层必须有源原样字节」的机械判据。

为什么立这条判据（2026-10-13 老板指示）
=========================================
规则：**进 DuckLake 的数据，必须先落原始层（源原样字节）**（见 `scripts\v2\原始层.py`）。
没有判据的规则等于没有规则 —— 本仓踩过的坑都是"约定写了、判据没有、静默失效"。

判据
=====
    RW-1 覆盖      规则表（`原始层规则.py`）里每个域：**lake 有数据的日子 ⇒ 原始层必须有文件**
      RW-1  粗判（按日）   某日"整个目录都没有正式文件" ⇒ FAIL
      RW-1  细判（按标识） 某日目录**在**、但该日 lake 里某些 (日 × 标识) 没有对应文件 ⇒ FAIL
      RW-1b gpcw          按期（非日频，见 `gpcw_check`）
      RW-1c etf           按交易日（对照 `fact/etf/etf_day` 自身，见 `etf_check`）
    RW-2 字节      抽样：`gunzip(文件)` 的 sha256 == `.meta` 登记值（篡改/截断必红）
    RW-3 新鲜度     各域原始层**「最近一个载荷里真有数据」的日** vs 该域 lake 水位
                    （落后超容差 = WARN；**整域最近 N 天全是空壳 = FAIL** —— 见下面的 2026-10-23 段）
    RW-4 缺口账本   **已接受缺口**必须显式登记（区分「存量不补」与「真回归」）；
                   且**已补好的陈旧条目**必须摘除（`ledger_stale` ⇒ WARN，见下）
    RW-5 重建输入   csi 池（含主力 `csi800_pit`）的重建输入（中证调样公告 详情/附件/锚点）
                   **本地有几份、原始层就得有几份**（DEF-20261104-07②：与 `池库体检.py` 的
                   同一条硬断言**同一实现、两处都红**，不是替代）

🔴 **RW-3 为什么必须读应答体（2026-10-23，DEF-20261021-05；变严，不放宽）**
   旧口径 = `raw_days_of(domain)[-1]`，即「**目录里有文件**就算新鲜」。东财四个族在
   `raw/eastmoney/<今天>/` 里留的是 89 字节的空壳
   `{"version":null,"result":null,"success":false,"message":"返回数据为空","code":9201}`
   ⇒ 判据打印「✓ 新鲜度：原始层 2026-10-20 / lake 2026-10-12（落后 -8 天）」——
   **文件存在被当成了数据进湖**（假绿），而湖里已经空了 8 个交易日。
   现口径 = 最近一个**载荷里真有数据**的日（`raw_last_data_day`；只对**小载荷**读字节判空，
   `payload_shell_reason` 认「零字节 / `success=false` / 数据容器为空」三种形态，
   **认不出结构一律不判空** —— 宁可漏判也不许把真数据判空）。
   判据粒度 = **域**；逐族/逐标的的精确对账归各域判据（东财 = `东财质检.py` 的 A8）。

⚠️ **两种红的语义不同，不许混**：
   - 「已接受缺口」里的 = 登记在案的存量（如公告历史），**只报数、不判红**；
   - 不在账本里的 = **真缺口** ⇒ FAIL，补拉任务该修。
   账本在 `_state\原始层\已接受缺口.json`，补拉修好后必须**从账本里删掉**
   （否则判据会一直替它遮掩 —— 那就是静默降级）。
   🔴 **B-03（2026-10-18）**：上面这句原先只是**没有判据支撑的承诺** —— 账本里实测有
   **219 条「补拉已修好但没摘除」**的陈旧条目（该日原始层文件已在盘上），而没有任何判据
   看得见它。现在 `ledger_stale()` 每次跑都把它们点出来（WARN + 可 `--prune-ledger` 摘除）。
   为什么不用"条目生效超 N 天"作为判据：账本没有逐条时间戳（只有全局 `init_date`），
   按"生效天数"判会**天天报同一批且永远不消**（长期误报训练人忽略告警，总纲 §7 明列此教训）；
   "该缺口现在还需不需要"才是可消解、可动作的判据。

🔴 **细判为什么必须独立触发（B-01，2026-10-18 修）**
   原实现把细判循环**嵌在日级 `real_missing` 里**（`for d in real_missing: …`）⇒ 只有
   "**整日缺失**"时才会跑 —— 而那正是细判唯一无用的情形（整天没文件 ⇒ 每个标识当然都缺，
   日级判据已经报出来了）。真正需要细判的场景「**日目录在、缺部分标识**」**永不执行**。
   实测（只读）：`--only fut.kline --json` 报 `missing_days: 0 / missing_detail_total: 0`（绿），
   同一时刻 fut 有 **12 个 (交易日 × 合约)** 在对应日目录里没有文件（字节躺在**邻日目录**，
   因为落地 `期货日更.py` 的 `daykey=keep_days[-1]` 只写窗口末日一个目录）。
   现在细判的候选日 = `want_days` 里**日目录已存在**且未被账本接受的那些（部分覆盖的唯一现场）。

跑法
=====
    %PY% scripts\v2\质检\原始层质检.py                # 全判据
    %PY% scripts\v2\质检\原始层质检.py --self-test    # 合成负例自证"能红"
    %PY% scripts\v2\质检\原始层质检.py --json
    %PY% scripts\v2\质检\原始层质检.py --only fut.kline        # 窄化（只核一条规则）
    %PY% scripts\v2\质检\原始层质检.py --prune-ledger         # 🔴 **只出计划**（不碰账本）→ `_state\原始层\_prune_plan.json`
    %PY% scripts\v2\质检\原始层质检.py --prune-ledger --prune-rule crypto.funding   # 按规则分批（断点可续）
    %PY% scripts\v2\质检\原始层质检.py --prune-ledger --prune-rule crypto.kline --prune-day 2025-10-18  # 窄口径：只核这一条（30s 级）
    %PY% scripts\v2\质检\原始层质检.py --prune-ledger --apply                       # 真摘（默认 dry，必须显式加 --apply）
    %PY% scripts\v2\质检\原始层质检.py --full-ledger          # RW-4 全扫账本（默认只扫最近 30 天 + 变更日）
    %PY% scripts\v2\质检\原始层质检.py --ledger-window 0      # RW-4 窗口置 0（排障/负例：只剩变更日）

`--prune-ledger` 的三条硬约束（2026-11-19）：①**逐条真核**（与 RW-4 同一判定
`_repaired_days()`，禁止抽样后批量删）；②默认 `dry`，计划落 `_prune_plan.json`
（每条带 via/cover/file 取证），人过目后才 `--apply`；③按规则分批 + 每 40 天落一次
断点（`_prune_checkpoint.json`），且 wall time 落在 **03:20~20:30** 自动停手
（03:30 rawbackfill 要跑；白天会和 cryptobatch/门禁抢 IO）。

RW-4 为什么默认窗口化（2026-11-19，实测不是估计）：账本 accepted = `crypto.kline` 2,364 天 /
`crypto.funding` 2,362 天，其中 **2,028 天/规则**的原始层日目录真的存在；族级直判对每个这样的
日子要查 lake 期望自然键（≈500 标的 × 频）再逐标识取证（miss 还会走 cover 邻日/期日扫描 + ZIP 解包）
⇒ **单日 ≈10~19s、全量 4,000+ 天 ≈11 小时**（11-19 03:30 的 b2 因此 1200s 超时并留下孤儿进程）。
窗口外条目**不静默跳过**：计数 + 最早一天 + 三类原因（无日目录 / 目录未被动过 / 变更日超上限）进
`out_of_window`，主流程写成一行读数。`--full-ledger` 保留全扫能力，判据口径一个字没改。

退出码：0 通过 / 1 有 FAIL / 2 用法错
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

# 🔴 2026-11-19：**不再写死盘符**（AGENTS.md 铁律「路径单一来源」）。原先是
#    `ROOT = Path(r"E:\A-data")` 字面量 ⇒ 两个后果：
#      ① 沙箱/灾备（`ADATA_ROOT`）对它无效 —— 负例脚本把代码复制到临时目录跑，
#         它照样去写**真仓库**的 `_state\原始层\已接受缺口.json`（11-19 实测写穿过
#         一次，4,769 条被覆盖，已从快照恢复）；
#      ② 与 `scripts\v2\路径.py` 的口径分叉（同仓两份 ROOT 定义）。
#    现行：默认由本文件位置推仓根（`<root>\scripts\v2\质检\本文件` ⇒ **parents[3]**），
#    可用 `ADATA_ROOT` 覆盖；显式设了变量却不是目录 ⇒ 立刻抛错（fail-closed，
#    与 `路径._resolve` 同语义：静默退回默认值 = 读错数据却不报错）。
#    ⚠️ 2026-11-19 同一天补的第二刀：初版写成 `parents[2]`（**少一级**，落到 `<root>\scripts`）
#    ⇒ `LEDGER` 指向 `E:\A-data\scripts\_state\原始层\已接受缺口.json`（不存在）⇒
#    `load_ledger()` 静默返回 `{}`、RW-4 一条 accepted 都看不到、`--prune-ledger` 的计划
#    写到了那个假目录。自检 ⑲c 只钉规则表没钉落点，**"路径推错一级"这类错不会变红**；
#    现在由 ⑲d 断言 `LEDGER` 的父目录必须以仓根为界（见自检）。
def _resolve_root() -> Path:
    import os as _os_r
    _v = _os_r.environ.get("ADATA_ROOT")
    if _v:
        _p = Path(_v)
        if not _p.is_dir():
            raise RuntimeError(f"ADATA_ROOT={_v!r} 不是目录（fail-closed，拒绝猜）")
        return _p
    return Path(__file__).resolve().parents[3]


ROOT = _resolve_root()
sys.path.insert(0, str(ROOT / "scripts" / "v2"))
# 🔴 TMP 钉扎（2026-10-22 老板批准的第二批；**只改临时根，不动判据/业务逻辑**）：
#    受限会话下 %TEMP% 不可写时 CPython `tempfile` 会静默回落到 **cwd**（stdlib 原话
#    "As a last resort, the current directory."）⇒ `mkdtemp()` 把临时目录建进**仓根**
#    （判据 = 门禁「仓根洁净度」R1；根因/修法/判据 → `.agents\docs\已知陷阱.md` 同名条）。
#    `also_env=True` ⇒ TMP/TEMP/TMPDIR 一起钉（子进程继承），健康时**什么都不做**。
import sys as _sys_pin                                                # noqa: E402
_sys_pin.path.insert(0, str(Path(__file__).resolve().parent.parent))  # scripts\v2
from 路径 import harden_tempfile as _harden_tmp                       # noqa: E402
_TMP_ROOT = _harden_tmp(also_env=True)                                # noqa: E402


import duckdb  # noqa: E402

from 宽度 import ljust as _ljust  # noqa: E402  （DEF-20261110-78：规则名列按显示宽度补位）

import 原始层 as RAW            # noqa: E402
import 原始层规则 as RULES      # noqa: E402
from lakedb import lake_attach  # noqa: E402
from 路径 import FACT_ROOT as _FACT_ROOT_DEFAULT   # noqa: E402

LEDGER = ROOT / "_state" / "原始层" / "已接受缺口.json"

#: 事实层根 —— 派生单元的证据 sidecar 在这里读：
#: `<FACT_ROOT>/crypto/<table>/<YYYY-MM>/<day>_meta.json`。
#: 🔴 用**模块级常量**而不是每次现调 `路径.FACT_ROOT`：自检/负例要把它指到临时目录
#: （与 `RAW.RAW_ROOT`、`LEDGER`、`PRUNE_PLAN` 同一套路），否则"沙箱跑"照样读真盘
#: —— 2026-11-19 的两次写穿事故就是这么来的。
FACT_ROOT = _FACT_ROOT_DEFAULT

#: 「派生单元」的证据源登记值（规则字段 `derived_evidence`，2026-11-19 老板批的 A 方案）。
#: 语义：当某个 `(dataset, day, 标识)` 在 lake 里**只有 `period='5m'` 的行**
#: （= 那批行从 `metrics_5m` 派生而来，源侧没有对应的逐标的 REST 响应），
#: 再要求它落 `<SYM>.open_interest` / `.long_short.<kind>` / `.taker_ratio` 就是
#: **要求一份不存在的字节** ⇒ 假红。此时证据改为「当日原始层有 `<SYM>.metrics`」——
#: 那才是这几行真正的源字节。
#: ⚠️ 三条硬约束（少了任何一条这条放宽就变成静默降级）：
#:   ① **只在有 5m 派生行的标识上生效**：同一 (日×标的) 里只要有非 5m（1h/REST）行，
#:      那些标识仍按原口径要 `.open_interest` 字节（1h 的源字节不是 metrics 文件）；
#:   ② sidecar 必须自证（`derived_from=='metrics_5m'` ∧ `period=='5m'` ∧
#:      `covered_symbols` 是正整数 ∧ 当日 metrics 档数 ≥ covered_symbols），否则 fail-closed 判红；
#:   ③ 缺 metrics 档的标的**照样判红并点名**（`<SYM>.metrics`），不是"看不见就放过"。
DERIVED_EVIDENCE_METRICS = "metrics"
#: 派生单元的识别口径（与事实层 sidecar 的字段值逐字对应；改口径必须两处一起改）。
DERIVED_FROM_METRICS_5M = "metrics_5m"
DERIVED_PERIOD = "5m"

SAMPLE_N = 20                   # RW-2 抽样份数
#: 细判/etf 判据每天最多回看多少个交易日 —— **限量而非静默截断**：截断会在输出里显式报出。
#: 加它的理由（原实现就有 `[:200]`，只是**不说**）：规则表每加一个域就多一片全历史扫描，
#: 无上限的话门禁会被拖死；而"悄悄少判了"正是本仓最忌讳的静默失效。
DETAIL_DAY_LIMIT = 200
#: etf 逐日判据的回看上限（交易日）。该域的 `lake_since` 是硬起点（2026-10-19）⇒ 窗口
#: 每天长一格；上限只防"多年后一次扫几万天"，截断同样显式报出。
ETF_JUDGE_DAYS = 120
ETF_FACT_GLOB = "etf/etf_day/*.parquet"      # 相对 FACT_ROOT；ETF 事实层不在任何 lake 里
#: `--only <规则名>` 的窄化开关（`main()` 解析后设置；None = 不窄化，行为与旧版逐位相同）。
#: 加它的理由：本域全量 200s+，而"只想核一个新域"（P0-1 的 `idx.day`、P0-2 的 `xdxr`）也得跑全量
#: —— 独立验收那轮甚至跑到 26 分钟零输出（实测吃 1084s CPU，是**慢不是死**）。窄化只是**读数窗口**，
#: **不改任何判据口径**。
_ONLY_RULE: str | None = None
FRESH_TOL_DAYS = 3              # RW-3 容差（自然日）
#: RW-3 判空的**小载荷前置筛**（2026-10-23 加，DEF-20261021-05）：
#: 只对 `payload_bytes <= 该阈值` 的文件读字节判空；更大的载荷一律当成"有数据"。
#: 依据：源返回"无数据"时给的是几十~几百字节的**完整小载荷**（如东财的
#: `{"success":false,...,"code":9201}` = 89 B），不会给几 MB 的空数组。
#: 这是个前置筛、不是结论：代价是"真·大空壳"漏判 —— 方向是**宁可漏判，不许把真数据判空**
#: （判据把合法数据判红 = 训练人忽略告警，本仓明令禁止）。
RW3_SHELL_MAX_BYTES = 2048
#: RW-3 往回找"有数据的日"最多看这么多个日目录（正常情况第一个日目录就命中，几乎零成本）。
RW3_SCAN_DAYS = 10
#: RW-3 每个日目录最多抽检这么多份文件（crypto 一天可能有上千份 ⇒ 要有界）。
RW3_SCAN_FILES = 12


# ---------------------------------------------------------------- 缺口账本

def load_ledger() -> dict:
    if not LEDGER.exists():
        return {}
    try:
        return json.loads(LEDGER.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ 缺口账本解析失败（{e}）—— 按空账本处理（会把存量算成缺口）")
        return {}


def save_ledger(doc: dict, path: Path | None = None) -> Path:
    """原子写缺口账本。

    🔴 2026-11-19 **事故后加固**（教训，别再犯）：本函数默认写**生产账本**
    `_state\\原始层\\已接受缺口.json`，而自检/夹具会拿一份只有两三行的假账本调
    `prune_ledger(dry=False)` ⇒ 曾把 4,769 条真账本写成 184 B（已从快照恢复，
    sha256 `EBA5E0CC…` 逐字节一致）。两道网：
      ① `path=` 显式可传（自检一律传临时路径，见自检 ⑧c'/㉒）；
      ② 写**生产账本**时做结构校验：缺 `init_date` 或 `rules` 不是 dict ⇒ **拒写并抛错**
         （真账本永远带 `init_date`；夹具账本通常没有）。
    """
    target = Path(path) if path else LEDGER
    if path is None:
        if not isinstance(doc, dict) or not doc.get("init_date"):
            raise RuntimeError(
                "拒绝写生产缺口账本：文档缺 init_date（像是夹具账本）"
                "—— 自检/夹具请显式传 path= 到临时目录")
        if not isinstance(doc.get("rules"), dict):
            raise RuntimeError("拒绝写生产缺口账本：rules 不是 dict")
    target.parent.mkdir(parents=True, exist_ok=True)
    # 🔴 2026-11-19（Lead `m01914` 批准）：**写前留 .bak-<时间戳>（保留 5 份）+ 记旧文件 sha256**。
    #    动机：账本是 `_state` 里唯一"决定判据红不红、又不入 git"的文件；今天那种写穿若没有
    #    每日快照就只能靠猜。留备份 + 打印旧 sha ⇒ 回滚后能用 sha 与日志对上（一键核验）。
    if target.exists():
        try:
            _old = target.read_bytes()
            _old_sha = hashlib.sha256(_old).hexdigest()
            _bak = target.with_name(target.name + ".bak-" + time.strftime("%Y%m%d-%H%M%S"))
            _i = 0
            while _bak.exists() and _i < 999:      # 同一秒内多次写 ⇒ 加序号，绝不覆盖旧备份
                _i += 1
                _bak = target.with_name(target.name + ".bak-"
                                        + time.strftime("%Y%m%d-%H%M%S") + f"-{_i}")
            _bak.write_bytes(_old)
            print(f"  [账本] 旧 {len(_old)} B sha256={_old_sha[:16]}… → 备份 {_bak.name}")
            _prune_baks(target)
        except OSError as _e:                                # noqa: BLE001
            print(f"  [账本] ⚠️ 写前备份失败（{_e}）—— 继续写（原子替换仍保证不半截）")
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, target)
    return target


#: 同目录 `.bak-*` 最多保留几份（Lead 2026-11-19 定：5）。
LEDGER_BAK_KEEP = 5
# 🔴 早于 `_bak_protect_before()` 那天的 `.bak-*` 是「历史备份」，`_prune_baks()` 一律不删
#    （2026-11-20 事故：`.bak-20261103-173305` 被当成第 6 份旧的删掉）


def _bak_protect_before():
    """历史备份保护线（`date`）：早于这天的 `.bak-*` 一律不删。"""
    from datetime import date
    return date(2026, 11, 19)


def _bak_is_recent(p: Path) -> bool:
    """这份 `.bak` 是不是「本工具近期产生的」（mtime 不早于保护线才算）。"""
    try:
        from datetime import datetime as _dtm
        return _dtm.fromtimestamp(p.stat().st_mtime).date() >= _bak_protect_before()
    except OSError:
        return False


def _prune_baks(target: Path, keep: int = LEDGER_BAK_KEEP) -> None:
    """只保留最近 `keep` 份 `.bak-<YYYYMMDD-HHMMSS>`（按文件名排序 = 按时间排序）。

    🔴 2026-11-20 修（**真事故**）：首版只按「本格式正则」筛，而历史备份
      `已接受缺口.json.bak-20261103-173305` 恰好也满足 `\\d{8}-\\d{6}` ⇒
      2026-11-20 00:19 那次 funding `--apply` 把它当「第 6 份旧的」删了。
      ⇒ 现在多一道**时间下限**：mtime 早于 `_bak_protect_before()` 的备份
      **一律不删**（那是人工/历史留的，不是本函数产生的）。
    """
    baks = sorted(target.parent.glob(target.name + ".bak-*"))
    baks = [b for b in baks if re.fullmatch(
        re.escape(target.name) + r"\.bak-\d{8}-\d{6}(-\d+)?", b.name)]
    baks = [b for b in baks if _bak_is_recent(b)]
    for b in baks[:-keep]:
        try:
            b.unlink()
        except OSError:
            pass


def init_date_for(domain: str) -> str:
    """某域的"上线日"（原始层从这天起才要求有文件）—— 从 `原始层规则.INIT_HINT` 取。"""
    return str(RULES.INIT_HINT.get(domain, "2026-10-13"))


def init_ledger(uncovered_by_rule: dict) -> dict:
    """初始化账本：把**当前**的缺口一次性登记为"已接受存量"。

    ⚠️ 只在首次上线时用（把"上线前的历史"与"上线后的回归"分开）。
    每次调用都会**重建**（不追加），并把首登日写进 `init_date`（`@INIT` 的语义来源）。
    """
    doc = {
        "_说明": "原始层已接受缺口账本：这里登记的日子不判 FAIL（存量不补）；"
                 "补拉修好后必须删除对应条目，否则判据会替它遮掩。",
        "init_date": min((init_date_for(r["domain"]) for r in RULES.RULES),
                         default="2026-10-13"),
        "rules": {},
    }
    for k, v in (uncovered_by_rule or {}).items():
        days = sorted({str(x) for x in (v or []) if x})   # ⚠️ 必须是一维日期字符串列表
        if days:
            doc["rules"][k] = {"accepted": days, "n": len(days)}
    return doc


# ---------------------------------------------------------------- lake 侧

def _id_where_sql(id_where: str) -> str:
    """规则的 `id_where`（可选行子集谓词）→ 可直接拼进 WHERE 的片段（**唯一实现**）。

    为什么要这个开关（2026-11-18，`DEF-20261112-16`）：同一张表里**不同落地通道**的字节
    需求可能不同 —— `crypto.funding` 的 REST 行自带 `markPrice`（字节在 `.funding` 里），
    而非 REST 行（静态站归档）的标记价**只能**由 `markPriceKlines` 重建。把期望集合锚在
    后者上才不假红（实测锚错误集合会多报 16,432 条"缺"）。

    ⚠️ 谓词由 `原始层规则.py` 的作者书写，**不经命令行输入**；`_is_day` 那类"SQL 字面量
    只从校验过的来源来"的纪律在这里的等价物 = 谓词只许写在该配置文件里。
    ⚠️ 谓词里**不许带表别名**：调用点的 SQL 只有裸列名（`from {alias}."{table}"`）。
    """
    s = (id_where or "").strip()
    return f" and ({s})" if s else ""


def lake_days(con, key: str, table: str, date_col: str,
              since: str | None = None, *, id_where: str = "") -> list[str]:
    """列出某表"有数据的日子"（YYYY-MM-DD）。date_col 为空时尝试 ts/time。

    `since`（可选）= **下推**的起点（`YYYY-MM-DD`）：调用方本来就只关心 `>= since` 的日子，
    把过滤交给 DuckDB 走 zonemap。**语义等价**（`check_rw1`/`uncovered_of` 拿到 days 后
    第一件事就是 `[d for d in days if d >= since]`），但量级差很多：实测
    `biz.minute_1_adj`（35.5 亿行）全表 distinct **180s**，带下推 **0.3s**。
    ⚠️ 只对 DATE/TIMESTAMP 列下推（VARCHAR 列照旧全扫，那些表都很小）。
    `id_where`（可选，见 `_id_where_sql`）= 只看该表的一个**行子集**（按通道/来源分族）。
    """
    alias = lake_attach(con, key, ro=True, use=False)
    cols = {r[0]: str(r[1]).upper() for r in con.execute(
        "select column_name, data_type from information_schema.columns "
        f"where table_catalog='{alias}' and table_schema='main' and table_name='{table}'"
    ).fetchall()}
    if not cols:
        return []
    pick = ""
    for cand in ([date_col] if date_col else []) + ["trade_date", "date", "ann_date",
                                                    "pub_date", "ts", "funding_time"]:
        if cand and cand in cols:
            pick = cand
            break
    if not pick:
        return []
    # 🔴 2026-10-18 修（B-01 连带，**判据空转**）：原先靠**列名**猜类型
    #    （只把 `ts/funding_time/time/updated_at` 当 TIMESTAMP），而
    #    `biz.minute_1_adj.trade_time` 是 TIMESTAMP 却不在名单里 ⇒
    #    `replace(CAST(... AS VARCHAR),'-','')` 得到 `20261016 15:00:00`（19 字符）
    #    ⇒ 下面 `len(d) == 8` 全数丢弃 ⇒ **该规则恒报"lake 0 天"**，RW-1/RW-3 双双空转
    #    （实测：同一个表达式直接跑返回 **4318 天**，经本函数返回 **0 天**；
    #      规则 `biz.minute_1_adj` 因此长期"绿"，而它守的正是 A 股分钟覆盖）。
    #    现在改成**类型驱动**：不再有"漏登记一个列名"的失效姿势。
    expr = _day_expr(cols[pick], pick)
    where = f' where "{pick}" is not null'
    if since and _is_day(since) and ("TIMESTAMP" in cols[pick] or cols[pick] == "DATE"):
        where += f" and \"{pick}\" >= DATE '{since}'"
    where += _id_where_sql(id_where)
    rows = con.execute(
        f"select distinct {expr} as d from {alias}.\"{table}\"{where}"
    ).fetchall()
    return sorted({x for x in (_norm_day(r[0]) for r in rows) if x})


def _is_day(s: str) -> bool:
    """严格的 `YYYY-MM-DD` 判据（下推的 SQL 字面量只从这里来，防注入/防写错）。"""
    import re as _re
    return bool(_re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(s or "")))


def _day_expr(col_type: str, pick: str) -> str:
    """归一化表达式的**唯一来源**：按列类型选（不再按列名猜）。

    DATE / TIMESTAMP* ⇒ `strftime(CAST(col AS DATE),'%Y-%m-%d')`（**先 CAST 成 DATE**，
    否则 TIMESTAMP 会带出 ` 15:00:00`）；其余（VARCHAR 的 `YYYYMMDD`/`YYYY-MM-DD`）
    ⇒ `replace(CAST(col AS VARCHAR),'-','')`。
    """
    t = str(col_type or "").upper()
    if t == "DATE" or t.startswith("TIMESTAMP"):
        return f"CAST(strftime(CAST(\"{pick}\" AS DATE), '%Y-%m-%d') AS VARCHAR)"
    return f"replace(CAST(\"{pick}\" AS VARCHAR), '-', '')"


def _norm_day(raw) -> str:
    """任意归一化输出 → `YYYY-MM-DD`；认不出就返回 ""（由调用方丢弃）。

    ⚠️ 两种输入都要认（2026-10-18 实测踩到）：
      · **SQL 出来的字符串**（`_day_expr` 的输出：`2026-10-16` 或 `20261016`）；
      · **Python 的 `date`/`datetime`**（`lake_last_day` 取的是 `max(列)` **原值**，
        DuckDB 会给出 datetime 对象）。只认字符串时，TIMESTAMP 列会被判成"认不出" ⇒
        RW-3 静默变成 `原始层 - / lake -`（**判据空转**，正是本轮在修的那类缺陷）。
    """
    if raw is None:
        return ""
    if hasattr(raw, "strftime"):                     # date / datetime
        return raw.strftime("%Y-%m-%d")
    d = str(raw).replace("-", "")
    return f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) == 8 and d.isdigit() else ""


#: `lake_last_day` 的**进程内**缓存（2026-11-20 夜链任务 A）。
#:
#: 实测（rest1 分段计时）：`lake_last_day` 19 次调用合计 75.7s，其中 `biz.minute_1_adj`
#: **31.9s（RW-3）+ 24.4s（RW-1d 再问一遍同一个问题）= 56.3s 是同一张表的重复聚合**。
#: 「某表最新一天」在一次只读运行里是常量（本脚本从不写 lake）⇒ 缓存它，判据一个字不变。
_LASTDAY_CACHE: dict = {}      # (key, table, date_col) -> day("" 也是有效结果)
_LASTDAY_MISS = object()


def lake_last_day(con, key: str, table: str, date_col: str) -> str:
    """某表"最新有数据的日子"（缓存版；口径见 `_lake_last_day_impl`）。

    为什么加缓存：RW-3 与 RW-1d 会问同一张表两次，而 `biz.minute_1_adj` 的
    `max(trade_time)` 单次 ≈ 24~32s（35.5 亿行）⇒ 白付一次全表聚合（实测 24.4s）。
    缓存只在**同一进程内**生效；本判据全程只读 lake，不存在"读完又写"的失效问题。
    """
    ck = (key, table, date_col)
    hit = _LASTDAY_CACHE.get(ck, _LASTDAY_MISS)
    if hit is not _LASTDAY_MISS:
        return hit
    val = _lake_last_day_impl(con, key, table, date_col)
    _LASTDAY_CACHE[ck] = val
    return val


def _lake_last_day_impl(con, key: str, table: str, date_col: str) -> str:
    """某表"最新有数据的日子"（`YYYY-MM-DD`，空表/查不到返回 ""）。

    与 `lake_days(...)[-1]` **同语义**（归一化保序 ⇒ max 可交换），但只做一个 `max()`
    聚合而不是全表 `distinct` —— 实测 `biz.minute_1_adj`：distinct 180s / max(strftime) 110s /
    **max(列) 19s**。RW-3 只需要最新一天，没必要为它付 distinct 的钱。
    """
    alias = lake_attach(con, key, ro=True, use=False)
    cols = {r[0]: str(r[1]).upper() for r in con.execute(
        "select column_name, data_type from information_schema.columns "
        f"where table_catalog='{alias}' and table_schema='main' and table_name='{table}'"
    ).fetchall()}
    if not cols:
        return ""
    pick = ""
    for cand in ([date_col] if date_col else []) + ["trade_date", "date", "ann_date",
                                                    "pub_date", "ts", "funding_time"]:
        if cand and cand in cols:
            pick = cand
            break
    if not pick:
        return ""
    row = con.execute(f"select max(\"{pick}\") from {alias}.\"{table}\"").fetchone()
    return _norm_day(row[0]) if row and row[0] is not None else ""


def lake_idents_of_day(con, key: str, table: str, date_col: str, day: str,
                       id_col: str, *, id_where: str = "") -> list[str]:
    """某一天里 lake 出现过的**标识列取值**（加密的 symbol 等；PRD 用 ident_lag 时）。

    `id_where`（可选，见 `_id_where_sql`）= 只取该表的一个**行子集**里的标识
    （如"非 REST 通道"的行）—— 期望集合锚错会让判据假红/假绿两向都错。
    """
    alias = lake_attach(con, key, ro=True, use=False)
    cols = {r[0]: str(r[1]).upper() for r in con.execute(
        "select column_name, data_type from information_schema.columns "
        f"where table_catalog='{alias}' and table_schema='main' and table_name='{table}'"
    ).fetchall()}
    if id_col not in cols:
        return []
    pick = date_col if date_col in cols else (
        "ts" if "ts" in cols else ("funding_time" if "funding_time" in cols else ""))
    if not pick:
        return []
    # ⚠️ 与 `lake_days` **同一套归一化**（同一个 `_day_expr`/`_day_lit`）：
    #    原先这里也按列名猜类型 ⇒ `biz.minute_1_adj.trade_time`(TIMESTAMP) 被当成字符串，
    #    日期字面量 `'20261016'` 永远比不过 `'20261016 15:00:00'` ⇒ **细判恒空**
    #    （B-01 的同族盲区：就算细判可达，这一层也会把它变成空转）。
    expr = _day_expr(cols[pick], pick)
    lit = _day_lit(cols[pick], day)
    rows = con.execute(
        f"select distinct \"{id_col}\" from {alias}.\"{table}\" "
        f"where {expr} = {lit} and \"{id_col}\" is not null" + _id_where_sql(id_where)
    ).fetchall()
    return sorted(str(r[0]) for r in rows)


def _day_lit(col_type: str, day: str) -> str:
    """与 `_day_expr` **配套**的日子字面量（类型决定格式，两处必须成对改）。"""
    t = str(col_type or "").upper()
    if t == "DATE" or t.startswith("TIMESTAMP"):
        return f"'{day}'"
    return f"'{str(day).replace('-', '')}'"


def _day_range_pred(col_type: str, pick: str, day: str) -> str:
    r"""`day` 当天的**区间谓词**（能走 zonemap）—— 与 `_day_expr(...) = _day_lit(...)` **同集合**。

    为什么另给一个：`_day_expr` 是"列上套函数"（`strftime(CAST(col AS DATE))`），谓词化之后
    用不上 row-group 统计 ⇒ 每次都全表扫。实测（2026-11-20 夜链 rest1 分段计时）：
    RW-1d 的 `CAST("trade_time" AS DATE) = CAST(? AS DATE)` 打在 `biz.minute_1_adj`
    （35.5 亿行）上 ≈ 20s；换成半开区间后只读当天那批 row group。

    口径对齐（两处必须成对改）：
      · `DATE` 列 ⇒ 等值（区间谓词的特例，同集合）；
      · `TIMESTAMP`（**不含 WITH TIME ZONE**）⇒ `>= day 00:00:00 AND < day+1 00:00:00`
        —— 与 `CAST(col AS DATE) = day` 的集合逐行相同（`CAST` 截断日期，半开区间取同日）；
      · 其余（VARCHAR 等，如 `ann.ann_date`）⇒ 返回 `""`，调用方继续走 `_day_expr`
        （这些表都小，不值得为速度改口径）。
    """
    t = str(col_type or "").upper()
    if t == "DATE":
        return f"\"{pick}\" = DATE '{day}'"
    if t.startswith("TIMESTAMP") and "WITH TIME ZONE" not in t:
        return (f"\"{pick}\" >= TIMESTAMP '{day} 00:00:00' AND "
                f"\"{pick}\" < TIMESTAMP '{day} 00:00:00' + INTERVAL 1 DAY")
    return ""


_COLTYPE_CACHE: dict = {}


def _col_type(con, alias: str, table: str, name: str) -> str:
    """某表某列的类型（大写）；查不到返回 `""`（调用方据此回退）。进程内缓存。"""
    ck = (alias, table, name)
    if ck in _COLTYPE_CACHE:
        return _COLTYPE_CACHE[ck]
    rows = con.execute(
        "select column_name, data_type from information_schema.columns "
        f"where table_catalog='{alias}' and table_schema='main' and table_name='{table}'"
    ).fetchall()
    got = {r[0]: str(r[1]).upper() for r in rows}.get(name, "")
    _COLTYPE_CACHE[ck] = got
    return got


def lake_pairs_of_day(con, key: str, table: str, date_col: str, day: str,
                      cols: list[str], *, id_where: str = "") -> list[tuple]:
    """某一天里 lake 的**多列组合**去重取值（如 `(symbol, freq)`）—— 逐档细判用（E-04）。

    为什么不能只用 `lake_idents_of_day`：`crypto.kline` 的原始层 ident 现在带**周期**
    （`{symbol}.klines.{freq}`）⇒ 判据必须拿 lake 里真实存在的 (标的 × 周期) 组合去对账。
    只用 `symbol` 会让"8 档里只剩 1 档"的形态**结构上查不出来**（P0 判据失明的老病根）。
    """
    if not cols:
        return []
    alias = lake_attach(con, key, ro=True, use=False)
    coltypes = {r[0]: str(r[1]).upper() for r in con.execute(
        "select column_name, data_type from information_schema.columns "
        f"where table_catalog='{alias}' and table_schema='main' and table_name='{table}'"
    ).fetchall()}
    if any(c not in coltypes for c in cols):
        return []
    pick = date_col if date_col in coltypes else (
        "trade_date" if "trade_date" in coltypes else (
            "ts" if "ts" in coltypes else ("funding_time" if "funding_time" in coltypes else "")))
    if not pick:
        return []
    expr = _day_expr(coltypes[pick], pick)
    lit = _day_lit(coltypes[pick], day)
    sel = ", ".join(f'"{c}"' for c in cols)
    rows = con.execute(
        f"select distinct {sel} from {alias}.\"{table}\" "
        f"where {expr} = {lit} and \"{cols[0]}\" is not null" + _id_where_sql(id_where)
    ).fetchall()
    return sorted(tuple("" if v is None else str(v) for v in r) for r in rows)


# ------------------------------------------------- 派生单元（`derived_evidence`，A 方案）
#
# 现场（2026-11-19 只读实测，这是整条口径的立条依据）：
#   `open_interest` / `long_short` / `taker_ratio` 三张表在 2026-09 之后**同时有**
#   `period='1h'`（REST 逐标的响应 ⇒ 原始层有 `<SYM>.<dataset>[.<kind>]` 字节）与
#   `period='5m'`（从 `metrics_5m` 派生 ⇒ 源侧**没有**逐标的响应，字节只在
#   `<SYM>.metrics` 里）。同一天的两种 `period` 各管一批标识：
#     · `2026-10-13` `long_short`：`global_account`/`top_account`/`top_position` 有 1h 行，
#       而 `top_trader_account`/`top_trader_position` **只有 5m 行**（原始层里根本没有
#       `<SYM>.long_short.top_trader_*` 这种文件，落地脚本也不产）。
#   ⇒ 旧口径对这些"只有 5m 派生行"的标识一律判缺，实测假红 316 / 37,753 / 4 条。
# 现口径：**逐标识**判它当日在 lake 里是不是"只有 5m 行"；是 ⇒ 证据换成当日的
#   `<SYM>.metrics` 字节；否 ⇒ **完全走原口径**（1h 行的源字节不是 metrics 文件）。
_META_CACHE: dict = {}          # (table, day) -> sidecar dict


def fact_unit_meta(table: str, day: str) -> dict:
    """事实层单元的 sidecar：`<FACT_ROOT>/crypto/<table>/<YYYY-MM>/<day>_meta.json`。

    为什么读 sidecar 而不是 parquet 的 key-value metadata：实测
    `schema_arrow.metadata` 为空、派生信息只在同名 `_meta.json` 里
    （`derived_from` / `period` / `covered_symbols` / `source_rows` …）。
    读不到 ⇒ 返回 `{}`（调用方必须当"证明不了"处理，**不许**当成"不是派生单元"之外的东西）。
    """
    key = (table, str(day))
    if key in _META_CACHE:
        return _META_CACHE[key]
    p = Path(FACT_ROOT) / "crypto" / table / str(day)[:7] / f"{day}_meta.json"
    md: dict = {}
    try:
        if p.is_file():
            md = json.loads(p.read_text(encoding="utf-8"))
    except Exception:                                   # noqa: BLE001
        md = {"_read_error": True}
    _META_CACHE[key] = md
    return md


def raw_metrics_symbols(domain: str, day: str) -> set:
    """当日原始层目录里 `<SYM>.metrics` 的**标的集合**（派生单元的真字节）。"""
    return {n[:-len(".metrics")] for n in dir_names(domain, day)
            if n.endswith(".metrics")}


#: 「REST 载荷自带 markPrice」豁免的进程内缓存（2026-12-02，DEF-20261202-04）。
_REST_MP_CACHE: dict = {}


def rest_funding_has_mark_price(domain: str, day: str, sym: str) -> bool:
    """该日 `<SYM>.funding*.gz` 的**载荷里**是否每一行都有非空 `markPrice`。

    判据（fail-closed）：只有"解压 → JSON → **每一行** markPrice 都非空"才算 True；
    解压失败 / 解析失败 / 有一行为空 ⇒ False（⇒ 该 (日×标的) 仍留在期望集合里，照旧要归档字节）。
    为什么要求**每一行**而不是"有一行就算"：本规则的单元是 (日 × 标的)，只要有一行的
    标记价仍得靠归档补，这一天就该有归档。

    ⚠️ **只在"已被判缺"的候选上调用**（lazy）：调用点是 `check_rw1` 的 `detail_missing` 分支，
    所以常态成本 = 缺口的条数 × 一次小文件解压；**不影响**通过的那些日子。
    """
    key = (str(RAW.RAW_ROOT), domain, day, sym)
    if key in _REST_MP_CACHE:
        return _REST_MP_CACHE[key]
    ok = False
    for n in sorted(dir_names(domain, day)):
        # ⚠️ `dir_names()` 返回的是**去掉 `.gz`** 的正式文件名（见其 docstring），
        #    所以这里按"无后缀名"匹配、读盘时自己补 `.gz`（2026-12-02 实测踩到：
        #    误写 `n.endswith(".gz")` ⇒ 永远匹配不到 ⇒ 豁免恒不生效、读数一字不变）。
        if not n.startswith(sym + ".funding"):
            continue
        try:
            payload = gzip.decompress((RAW.RAW_ROOT / domain / day / (n + ".gz")).read_bytes())
            j = json.loads(payload.decode("utf-8", "replace"))
            ok = bool(j) and all(str(x.get("markPrice") or "").strip() not in ("", "0", "0.0")
                                for x in j)
        except Exception:                                    # noqa: BLE001
            ok = False                                       # fail-closed：读不懂就不豁免
        break
    _REST_MP_CACHE[key] = ok
    return ok


def derived_unit_state(rule: dict, day: str, n_metrics: int) -> dict:
    """该日的事实层单元是不是「派生单元」，且它的 sidecar 能不能自证（fail-closed）。

    返回 `{"is_derived": bool, "checked": bool, "err": str|None}`：
      · `is_derived=False` ⇒ 这一天**没有**派生宽容（标识一律按原口径）；
      · `is_derived=True` 且 `err` 非空 ⇒ **判红**（覆盖数对不上 / 元数据缺失 ⇒ 不许放过）；
      · `is_derived=True` 且 `err is None` ⇒ 才允许用 metrics 作证据。
    """
    md = fact_unit_meta(rule["table"], day)
    if not md:
        return {"is_derived": False, "checked": False, "err": None}
    if md.get("_read_error"):
        return {"is_derived": True, "checked": True,
                "err": f"{rule['table']} {day}：sidecar 读不出（fail-closed）"}
    if str(md.get("derived_from") or "") != DERIVED_FROM_METRICS_5M:
        return {"is_derived": False, "checked": True, "err": None}
    if str(md.get("period") or "") != DERIVED_PERIOD:
        return {"is_derived": True, "checked": True,
                "err": f"{rule['table']} {day}：derived_from=metrics_5m 但 "
                       f"period={md.get('period')!r}（≠{DERIVED_PERIOD!r}）⇒ fail-closed"}
    cov = md.get("covered_symbols")
    if not isinstance(cov, int) or isinstance(cov, bool) or cov <= 0:
        return {"is_derived": True, "checked": True,
                "err": f"{rule['table']} {day}：派生单元缺 covered_symbols（{cov!r}）"
                       f"⇒ fail-closed（不许当 0）"}
    if n_metrics < cov:
        # ⚠️ **不当判红**（2026-11-19 定稿口径）：`covered_symbols` 是"派生那一刻覆盖了多少
        #    标的"，而原始层 metrics 档会因晚到补拉 / 归档按窗口清理而**少于**它。
        #    这里每个标识都仍然逐条按 `<SYM>.metrics` 的**字节**判（见 `check_rw1`），
        #    真缺的标的会被**逐个点名**；若把"档数 < covered"整体判红，就会把归档体量差异
        #    误判成判据红，反而看不清缺了哪只。⇒ 只记 `thin`（进 `derived_thin_days`，人读可见）。
        return {"is_derived": True, "checked": True, "err": None,
                "covered_symbols": cov, "thin": cov - n_metrics}
    return {"is_derived": True, "checked": True, "err": None, "covered_symbols": cov}


def _derived_flags_of_day(con, rule: dict, day: str) -> dict:
    """该日每个 `id_cols` 组合在 lake 里是否**只有 `period='5m'` 的行**（True=派生）。

    键 = `id_cols` 取值元组（与 `rule_idents_of_day` 的 kv 一一对应）。
    取不到（无 `period` 列 / 查询失败）⇒ `{}` ⇒ 调用方走**原口径**（宁严不松）。
    """
    id_col = rule.get("id_col") or "symbol"
    id_cols = list(rule.get("id_cols") or ([id_col] if id_col else []))
    if not id_cols:
        return {}
    try:
        alias = lake_attach(con, rule["key"], ro=True, use=False)
        coltypes = {r[0]: str(r[1]).upper() for r in con.execute(
            "select column_name, data_type from information_schema.columns "
            f"where table_catalog='{alias}' and table_schema='main' "
            f"and table_name='{rule['table']}'").fetchall()}
    except Exception:                                   # noqa: BLE001
        return {}
    if "period" not in coltypes or any(c not in coltypes for c in id_cols):
        return {}
    pick = rule.get("date_col") if rule.get("date_col") in coltypes else (
        "trade_date" if "trade_date" in coltypes else (
            "ts" if "ts" in coltypes else (
                "funding_time" if "funding_time" in coltypes else "")))
    if not pick:
        return {}
    expr = _day_expr(coltypes[pick], pick)
    lit = _day_lit(coltypes[pick], day)
    sel = ", ".join(f'"{c}"' for c in id_cols)
    grp = ", ".join(str(i + 1) for i in range(len(id_cols)))
    try:
        rows = con.execute(
            f"select {sel}, bool_and(cast(\"period\" as varchar) = '{DERIVED_PERIOD}') as d5 "
            f"from {alias}.\"{rule['table']}\" "
            f"where {expr} = {lit} and \"{id_cols[0]}\" is not null"
            + _id_where_sql(rule.get("id_where") or "")
            + f" group by {grp}").fetchall()
    except Exception:                                   # noqa: BLE001
        return {}
    out: dict = {}
    for r in rows:
        out[tuple("" if v is None else str(v) for v in r[:-1])] = bool(r[-1])
    return out


# ---------------------------------------------------------------- 覆盖区间（(d) 方案）

#: 从**字节**解析覆盖区间的 prober 注册表（由规则 `cover_probe` 点名）。
#: 为什么要 prober 而不是只信 `.meta.cover`：元数据是可以"撒谎"的（E-05 实测：
#: `fundingRate.gz.meta` 写 `symbol=BTCUSDT`、载荷却是 `FILUSDT`）⇒ **字节 > 元数据**。
#: 这里只做"从载荷读日期"，不写任何东西。
_COVER_PROBE: dict = {}


def probe_binance_json(payload: bytes) -> set | None:
    """Binance 原样 JSON（klines / fundingRate / futures-data）→ 覆盖的 UTC 日集合。

    形状：klines = `[[openTime, o, h, …], …]`；funding = `[{"fundingTime": ms, …}, …]`；
    stats = `[{"timestamp": ms, …}, …]`；多分页合并后 = `[<页1>, <页2>, …]`。
    递归走一遍，只认**带时间语义的毫秒数**（`>1e12` 的整数 / 首元素是 ms 的数组）。
    """
    try:
        js = json.loads(payload.decode("utf-8", "replace"))
    except Exception:                                            # noqa: BLE001
        return None
    from datetime import datetime as _dt, timezone as _tz
    days: set = set()
    _TIME_KEYS = ("openTime", "fundingTime", "timestamp", "time", "ts")

    def _ms_to_day(v) -> str:
        try:
            n = int(v)
        except Exception:                                        # noqa: BLE001
            return ""
        if n < 10 ** 12 or n > 10 ** 14:      # 不在这量级 ⇒ 不是毫秒时间戳（**不猜**）
            return ""
        return _dt.fromtimestamp(n / 1000.0, tz=_tz.utc).strftime("%Y-%m-%d")

    def _walk(node):
        if isinstance(node, dict):
            for k in _TIME_KEYS:
                if k in node:
                    d = _ms_to_day(node[k])
                    if d:
                        days.add(d)
            for v in node.values():
                if isinstance(v, (dict, list)):
                    _walk(v)
        elif isinstance(node, list):
            for x in node:
                if isinstance(x, (dict, list)):
                    _walk(x)
                else:
                    d = _ms_to_day(x)          # klines 行：首元素就是 openTime
                    if d:
                        days.add(d)
                        break                      # 一行只取首元素，别把 o/h/l/v 也当时间
    _walk(js)
    return days or None


def _csv_days_from_text(txt: str) -> set:
    """Binance 归档 CSV **文本** → 覆盖的 UTC 日集合（ZIP 版与裸 CSV 版共用的**唯一实现**）。

    口径与 `covers_day` 一致：只认时间列（表头 `calc_time`/`open_time`/`fundingTime`/`time`，
    认不出取首列），毫秒/秒时间戳按 **UTC** 取日期，ISO 日期取前 10 位；
    无表头时（klines 档）首行也是数据、不能丢；认不出的行跳过（不猜）。
    """
    from datetime import datetime as _dt, timezone as _tz

    def _one(v: str) -> str:
        v = (v or "").strip().strip('"').strip()
        if not v:
            return ""
        if v.isdigit():
            n = int(v)
            if 10 ** 12 <= n <= 10 ** 14:                     # 毫秒
                return _dt.fromtimestamp(n / 1000.0, tz=_tz.utc).strftime("%Y-%m-%d")
            if 10 ** 9 <= n < 10 ** 11:                       # 秒
                return _dt.fromtimestamp(float(n), tz=_tz.utc).strftime("%Y-%m-%d")
            return ""
        if len(v) >= 10 and v[4:5] == "-" and v[7:8] == "-":
            return v[:10]                                     # ISO 日期
        return ""

    days: set = set()
    lines = (txt or "").splitlines()
    if not lines:
        return days
    hdr = [h.strip().strip('"') for h in lines[0].split(",")]
    idx = 0
    body = lines[1:]                                          # 默认首行是表头
    for want in ("calc_time", "open_time", "fundingTime", "time"):
        if want in hdr:
            idx = hdr.index(want)
            break
    else:
        # 无表头（klines 归档就是这样）：首行本身是数据，不能丢
        if _one(hdr[0] if hdr else ""):
            body = lines
    for ln in body:
        parts = ln.split(",")
        if len(parts) <= idx:
            continue
        d = _one(parts[idx])
        if d:
            days.add(d)
    return days


def probe_vision_csv(payload: bytes) -> set | None:
    r"""**裸 CSV**（`<SYM>.klines.<IV>.csv.gz`，静态站通道）→ 覆盖的 UTC 日集合。

    为什么要它（`DEF-20261201-03` 的 A′，2026-12-01）：`crypto.kline` 的 `ident_alts` 里有
    `.csv` / `.d.csv`，而规则只点了 `binance_json`（JSON ⊕ **ZIP**-CSV）⇒ **裸 CSV** 永远取证失败，
    只能退 `.meta.cover` ⇒ 证据档 `cover-weak` ⇒ `--prune-ledger` 判 `held`，RW-4 那条红摘不掉。
    实测（`2025-10-01/0GUSDT.klines.15m.csv.gz`）：字节里**真有** 2025-10-18 的 96 根
    ⇒ 这不是"放宽"，是把**本来就在字节里**的证据读出来（`.meta.cover` 只是旁证）。
    ⚠️ 只解析、不写任何文件；调用方（`_cover_of_file`）仍受 `COVER_PROBE_BUDGET` 限量。
    """
    if not payload:
        return None
    try:
        txt = payload.decode("utf-8", "replace")
    except Exception:                                        # noqa: BLE001
        return None
    return _csv_days_from_text(txt) or None


def probe_vision_zip_csv(payload: bytes) -> set | None:
    """data.binance.vision 的**归档 ZIP**（内含 CSV）→ 覆盖的 UTC 日集合。

    形状（2026-11-11 实测）：`futures/um/monthly/fundingRate/<SYM>/<SYM>-fundingRate-<YYYY-MM>.zip`
    的字节被 gzip 存成 `<SYM>.fundingRate.gz`，`RAW._payload_of` 解开 gzip 后就是 ZIP：
        calc_time,funding_interval_hours,last_funding_rate
        1790812800001,8,0.00010000
    ⚠️ 两种 CSV 形态都要认（2026-11-11 实测）：fundingRate 档**有表头**（`calc_time`），
    klines 档**无表头**、首列直接是 `open_time`（例 `1580457660000`，13 位毫秒）——
    所以"有表头才跳过首行"要按内容判，不能一律当表头（否则丢一行）。
    只认**时间列**（表头 `calc_time`/`open_time`/`fundingTime`/`time`，认不出取首列）且只认
    毫秒/秒/ISO 三种可判定的形态 —— 认不出**不猜**（返回 None），与其它 prober 同口径；
    16 位微秒（部分新归档改用 µs）本函数认不出 ⇒ None，宁可另加通道也不瞎折算。
    ⚠️ 这是"字节 > 元数据"的第三条通道：`<SYM>.fundingRate.gz.meta` 的 `cover` 是 **null**
    （`"note":"zip-bytes"`）⇒ 只有解 ZIP 才拿得到覆盖区间；`cover_probe=binance_json`
    对 ZIP 字节 `json.loads` 必然失败 ⇒ 两条取证路径全空（2026-11-11 f3 假红的机制）。
    """
    if not payload or payload[:2] != b"PK":
        return None
    import io as _io
    import zipfile as _zip

    days: set = set()
    try:
        zf = _zip.ZipFile(_io.BytesIO(payload))
    except Exception:                                        # noqa: BLE001
        return None
    for name in zf.namelist():
        if not name.lower().endswith(".csv"):
            continue
        try:
            txt = zf.read(name).decode("utf-8", "replace")
        except Exception:                                    # noqa: BLE001
            continue
        days |= _csv_days_from_text(txt)
    return days or None


def probe_binance_any(payload: bytes) -> set | None:
    """Binance 的两种归档形态：API JSON（逐页）⊕ 静态站月档 ZIP-CSV。

    为什么要合成一个 prober：**同一条规则的同一天**，源字节可能来自任一通道 ——
    退市标的（2026-11-11 实测 EOSUSDT/FRONTUSDT/MATICUSDT，API 早已不返）只有月档 ZIP，
    在飞的标的只有 API JSON。规则只点一个 `cover_probe` 名字 ⇒ 那个名字背后必须两种都认，
    否则"另一种归档形态"永远取证失败（f3 那 57 条假红的直接原因）。
    """
    got = probe_binance_json(payload)
    if got:
        return got
    return probe_vision_zip_csv(payload)


def probe_fut_jsonp(payload: bytes) -> set | None:
    """新浪 jsonp 合并容器 → 覆盖的**日历日**集合（bar 的 `d` 字段）。

    形状：`[/*…*/var _t=([{"d":"2026-10-14 09:13:00",…}, …]);, …]`（6 个周期合并成一份）。
    ⚠️ 这里是**日历日**，不是"夜盘归下一交易日"后的 `trading_day` —— 夜盘 21:00 之后的 bar
    日历日 = 前一自然日、交易日 = 当日 ⇒ 判据比对时两者都要认（见 `covers_day` 的 fut 分支）。
    """
    import re as _re
    try:
        txt = payload.decode("utf-8", "replace")
    except Exception:                                            # noqa: BLE001
        return None
    days: set = set()
    for m in _re.finditer(r"var\s+_t=\((\[.*?\])\);", txt, _re.S):
        try:
            arr = json.loads(m.group(1))
        except Exception:                                        # noqa: BLE001
            continue
        for bar in arr if isinstance(arr, list) else []:
            if isinstance(bar, dict) and bar.get("d"):
                days.add(str(bar["d"])[:10])
    return days or None


def probe_tencent_day(payload: bytes) -> set | None:
    """腾讯 fqkline day 响应 → 覆盖的交易日集合（`data.<code>.day = [[日, …], …]`）。

    形状：`{"code":0,"data":{"sh510300":{"day":[["2026-10-16","3.9",…], …],"qt":{…}}}}`；
    qfq 响应里的键是 `qfqday`（两种都认）。
    """
    try:
        js = json.loads(payload.decode("utf-8", "replace"))
    except Exception:                                            # noqa: BLE001
        return None
    days: set = set()
    node = js.get("data") if isinstance(js, dict) else None
    if isinstance(node, dict):
        for _code, blk in node.items():
            if not isinstance(blk, dict):
                continue
            for key in ("day", "qfqday", "hfqday"):
                for bar in (blk.get(key) or []):
                    if isinstance(bar, list) and bar and isinstance(bar[0], str) \
                            and len(bar[0]) >= 10:
                        days.add(str(bar[0])[:10])
    elif isinstance(js, list):                    # 退化形态：直接是 [[日,…],…]
        for bar in js:
            if isinstance(bar, list) and bar and isinstance(bar[0], str) \
                    and len(bar[0]) >= 10:
                days.add(str(bar[0])[:10])
    return days or None


_COVER_PROBE = {"binance_json": probe_binance_any,   # JSON ⊕ 月档 ZIP-CSV（2026-11-11 合流）
                "binance_any": probe_binance_any,
                "vision_zip_csv": probe_vision_zip_csv,
                # 裸 CSV（`<SYM>.klines.<IV>.csv.gz`，静态站通道）：`_cover_of_file` 按文件后缀选它
                # （DEF-20261201-03 A′，2026-12-01）。不改成规则默认值：JSON 那份仍走 binance_json。
                "vision_csv": probe_vision_csv,
                "fut_jsonp": probe_fut_jsonp,
                "tencent_day": probe_tencent_day}

#: 覆盖取证一次跑最多解析多少份文件 —— **限量而非静默截断**：截断只影响"能证多少"，
#: 不影响"要求什么"（没证到的仍按缺报红），并且会在读数里显式报 `cover_probe_truncated`。
#: 定 20000 的依据（2026-10-18 实测）：crypto 侧最坏情况要证 (日×标的×周期) ≈ 2.2 万条，
#: 覆盖它们的是 ~4.2 千份**不同**文件（按路径缓存 ⇒ 同一份只解一次）；实测
#: 525 份 funding（0.5KB 级）≈ 3.4s、kline 各档 15KB~950KB，全量解析 ≈ 40~80s，
#: 相对本域基线（~200s）可接受。**调高只影响速度，不影响任何判据口径**。
COVER_PROBE_BUDGET = 20000

_DIR_CACHE: dict = {}          # (domain, day) -> 该日目录下的正式文件名集合（去 .gz）
_COVER_CACHE: dict = {}        # 文件绝对路径 -> (取证方式, 覆盖)；None = 解析不出
_PROBE_STAT: dict = {"parses": 0, "budget_hit": 0}

#: `cover_hit` 的**搜索窗口**缓存（Lead m03680 批的性能优化 2，2026-11-19）。
#:
#: 病灶实测：`cover_hit` 每次调用都要 `raw_days_cached` + 二分 + 列表推导（窗口最多
#: `back+fwd+期日` ≈ 121 个目录名）+ `cand.sort`。crypto.kline 的细判一天 4 千个标识、
#: 36 天 ⇒ 15 万次调用 ⇒ 光是"重建同一个窗口"就是千万级操作。
#: 窗口只由 `(domain, day, back, fwd)` 决定（期日目录由 `day` 推出）⇒ 缓存它。
#: ⚠️ 缓存的是**目录名列表**，不含任何取证结论；`_COVER_CACHE`（按文件路径）照旧独立。
_COVER_WINDOW_CACHE: dict = {}  # (domain, day, back, fwd) -> (window, period)

#: 每份「日目录文件名集合」的**有序副本**（`_has_prefix` 专用，2026-11-20 夜链任务 A）。
#:
#: 病灶（rest1 分段计时实测，并发下偏保守）：`etf_check` 的 `cover_hit` 21897 次里
#: `_has_prefix` 逐次**线性扫**该目录 ~2,500 个文件名 ⇒ `dir_names` 被调 8,604,271 次、
#: 整段 232.7s（占 etf 237.7s 的 98%）；crypto 侧同形（10,911,270 次 / 1873 个窗口目录）。
#: 改为「有序列表 + 二分」后同一判定只做 1 次 `startswith`。
#: ⚠️ 缓存值带**文件名集合对象本身**（`is` 比对）：`_DIR_CACHE.clear()` 重建集合后
#: 旧条目自动失效，不必逐个调用点补清理（自检里"写盘后再判"因此不会读到旧序）。
_DIRSORT_CACHE: dict = {}      # (domain, day) -> (names_set, sorted_list)
#: `_has_prefix` 的显式计数（**给 `--self-test` 能变红的回归用**）：
#: 有序表实现 ⇒ 每次判定只 +1；一旦有人改回线性扫，`scans` 会暴涨 / 或不再被计数 ⇒ 自检红。
_PREFIX_STAT: dict = {"lookups": 0, "scans": 0}


def dir_names(domain: str, day: str) -> set:
    """某日目录里的**正式**文件名（不带 `.gz`）—— 有界列举 + 进程内缓存。

    ⚠️ 缓存是**进程内**的：本判据自己从不写盘，所以一次运行内它总是最新；
    但**同一进程里"写盘后再判"**（如 `--self-test`）必须 `_DIR_CACHE.clear()`，
    否则会读到空目录（自检 ⑨ 实测踩到：清了才 3→2→0）。
    """
    key = (domain, day)
    if key in _DIR_CACHE:
        return _DIR_CACHE[key]
    d = RAW.RAW_ROOT / domain / day
    out: set = set()
    if d.exists():
        try:
            for f in d.iterdir():
                n = f.name
                if n.endswith(".gz") and not n.endswith(".gz.patched"):
                    out.add(n[:-3])
        except OSError:
            pass
    _DIR_CACHE[key] = out
    return out


def _cover_of_file(domain: str, day: str, name: str, probe: str,
                   allow_meta: bool = True):
    """一份文件的覆盖取证 → `("bytes"|"meta", cover)`；取不到 → `None`。

    顺序：① `cover_probe` 从**字节**解析（最硬）→ ② 退到 `.meta.cover`/参数推算（软）。
    两者都有且**不相容**时计 `_PROBE_STAT["meta_conflict"]`（不许静默采信元数据）。
    ⚠️ `cover.partial=True`（这份文件是**半截**的，取数中途失败）⇒ 兜底路径**一律拒绝**
    —— 半截文件的"请求窗口"不是它真正覆盖的范围（实测 4 个 (标的×周期) 因此被漏掉）。

    🔴 `allow_meta=False`（规则 `cover_meta_fallback`）= **只认字节**。为什么需要它：
    有些源的"请求窗口"**不等于**"响应实际覆盖的窗口" —— 腾讯 fqkline 带 `count` 封顶
    （`param=sh510300,day,2026-01-01,2026-10-18,800,bfq` 实际只回最近 800 根）⇒ 拿
    `params` 推出来的区间会**大于**真实覆盖区间 ⇒ 那是一条**假绿**路径。
    fut 同理（params 里压根没有日期，推不出，显式关掉更清楚）。
    """
    path = RAW.RAW_ROOT / domain / day / (name + ".gz")
    # 🔴 按**文件后缀**选探针（`DEF-20261201-03` A′，2026-12-01）：`crypto.kline` 的 `ident_alts`
    #    有 `.csv`/`.d.csv`，规则点的是 `binance_json`（JSON ⊕ **ZIP**-CSV）⇒ 裸 CSV 永远取证失败，
    #    只能退 `.meta.cover` ⇒ `cover-weak` ⇒ `--prune-ledger` held。裸 CSV 用 `vision_csv` 读字节。
    #    ⚠️ 只改"用哪个 prober"，不改任何判定口径（`covers_day` 与预算/缓存照旧）。
    sel = "vision_csv" if name.lower().endswith(".csv") else (probe or "")
    # ⚠️ 缓存键必须**带上探针名**：同一份文件在不同探针下答案不同（`allow_meta` 同理）
    ck = (str(path), bool(allow_meta), sel)
    if ck in _COVER_CACHE:
        return _COVER_CACHE[ck]
    got = None
    fn = _COVER_PROBE.get(sel)
    if fn is not None and _PROBE_STAT["parses"] < COVER_PROBE_BUDGET:
        _PROBE_STAT["parses"] += 1
        try:
            payload = RAW._payload_of(path)
        except Exception:                                        # noqa: BLE001
            payload = None
        if payload is not None:
            try:
                days = fn(payload)
            except Exception:                                    # noqa: BLE001
                days = None
            if days:
                got = ("bytes", {"days": sorted(days)})
    elif fn is not None:
        _PROBE_STAT["budget_hit"] += 1
    meta = RAW.cover_of(domain, day, name)
    if got and meta:
        days = set(got[1].get("days") or [])
        if days and meta.get("start") and meta.get("end"):
            need = {d for d in days if meta["start"] <= d <= meta["end"]}
            if not need:                       # 字节说覆盖、元数据说不覆盖 ⇒ 必须可见
                _PROBE_STAT["meta_conflict"] = _PROBE_STAT.get("meta_conflict", 0) + 1
    # ⚠️ `meta` 在这里是 `RAW.cover_of()` 的返回 = **cover 字典本身**（不是整份 `.meta`）
    #    ⇒ `partial` 标记在它的顶层（自检 ⑩c 抓到过：写成 `meta["cover"]["partial"]` 就永远读不到）。
    if not got and meta and allow_meta and not meta.get("partial"):
        got = ("meta", {"start": meta.get("start", ""), "end": meta.get("end", ""),
                        "days": meta.get("days")})
    _COVER_CACHE[ck] = got
    return got


def covers_day(cover: dict, day: str, *, fut_like: bool = False) -> bool:
    r"""`day` 是否被这份覆盖罩住。

    ⚠️ `fut_like`（期货）：字节里是**日历日**，而判据问的是 `trading_day`；
    夜盘（21:00~次日 02:30）归**下一交易日** ⇒ 日历日 `day-1` 的夜盘 bar 属于交易日 `day`。
    因此期货接受 `{day-1, day}` 两个日历日中的任一个（**这是源侧口径，不是放宽**：
    没有它，凡是"只有夜盘那半天"的合约都会被判成"字节不在"）。

    🔴 **这条宽松被量过了**（2026-10-18，`工作区\数据层修复_20261018\_wpF_fut_cover_audit.py`）：
    实测那 12 条"邻日覆盖"**全部**是「覆盖文件的字节里有**日历日 D 当天**的 bar」这一档
    （A 档 12 / B 档 0 / 无覆盖 0）⇒ 宽松条款**当时一条都没用上**，没有掩盖任何东西。
    留这条注释是为了下次有人怀疑它时**直接跑那个脚本**，而不是重新推演一遍。
    ⚠️ 本 docstring 是 **raw 字符串**（前缀 r）：里面有 Windows 路径的单反斜杠 —— 非 raw 会触发
    `SyntaxWarning: invalid escape sequence`，而门禁把域输出的**最后一行**当「结论」列
    ⇒ 那句警告会**顶掉**真正的结论行（2026-10-18 实测踩到）。
    """
    days = cover.get("days")
    if days:
        want = {day}
        if fut_like:
            # 🔴 2026-12-20（DEF-20261207-02，老板批）：夜盘归**下一个交易日** ⇒ 它的 bar 日历日
            #    是「该交易日的上一个**开市日**」，不是日历日 `day-1`。周五夜盘 bar 的日历日 =
            #    周五、trading_day = 下周一 ⇒ 旧口径 {day, day-1} 把「周五→周一」判成没覆盖
            #    （2026-12-07 V0.DCE 实测）。日历取不到 ⇒ 回落旧口径 day-1（不扩范围，fail-closed）。
            prev = _prev_open_day(day)
            if prev:
                want.add(prev)
            else:
                from datetime import date as _d, timedelta as _t
                y, m, dd = (int(x) for x in day.split("-"))
                want.add((_d(y, m, dd) - _t(days=1)).isoformat())
        return any(d in want for d in days)
    st, en = str(cover.get("start") or ""), str(cover.get("end") or "")
    return bool(st) and st <= day <= (en or st)


def _alts_of(rule: dict, kv: dict) -> list:
    """把规则的 `ident_alts`（**另一种归档形态**的 ident 模板）渲染成本次的候选名。

    例：`crypto.kline` 的 `{symbol}.klines.{freq}.csv` = 静态站 vision 通道落的 CSV 载荷
    （与 API 那份 JSON 是**同一份数据事实**的两种归档形态，见 `_visionsrc` 模块头）。
    """
    out: list = []
    for t in (rule.get("ident_alts") or ()):
        try:
            out.append(t.format(**kv))
        except (KeyError, IndexError):
            continue
    return out


def _cover_window(domain: str, day: str, back: int, fwd: int) -> tuple[list, list]:
    r"""`cover_hit` 的搜索窗口：`[day−back, day+fwd]` 的邻日目录 **∪ 期日目录**。

    🔴 2026-10-19 加**期日目录**（窗口制落地）。回补把"整年窗口"的响应落在
    `<YYYY>-01-01\`（整月窗口 ⇒ `<YYYY-MM>-01\`），而 ±back/fwd 的邻窗够不到 ⇒
    同一批字节被判成"缺"。实测 crypto.kline 36 条（1000000BOBUSDT / PROMPTUSDT /
    PUMPBTCUSDT 的 4h·8h × 6 天）：文件就在 `raw\crypto\2026-01-01\` 里。
    **取证要求不变**（必须解析出覆盖 `day` 的 bar 才算命中）⇒ 这不是放宽，
    是「字节在别处」这条口径补齐了"别处"的定义（邻日 ⊕ 期日）。

    为什么抽成函数 + 缓存（2026-11-19，Lead m03680 批的性能优化 2）：本函数只做
    "目录名定位"，结果**只由 `(domain, day, back, fwd)` 决定**；而 `cover_hit` 是
    **逐标识**调用的（crypto.kline 一天 4 千个、36 天 = 15 万次）⇒ 每次重建同一个
    121 元素窗口 = 千万级白工。缓存的是**目录名列表**，不含任何取证结论
    （取证仍逐文件走 `_COVER_CACHE`，语义一个字没变）。
    """
    days = raw_days_cached(domain)
    # 键里带"当日实际有哪些日目录"的指纹：自检/夹具会先建目录再判，同一 root 内目录集变了
    # 就必须重算窗口（否则读到建目录之前的空窗口 ⇒ ⑩/⑰ 假红，2026-11-19 实测踩到）。
    ck = (str(RAW.RAW_ROOT), domain, day, int(back), int(fwd),
          len(days), days[-1] if days else "")
    if not _env_off("ADATA_NO_COVER_WINDOW_CACHE"):
        hit = _COVER_WINDOW_CACHE.get(ck)
        if hit is not None:
            return hit
    # 搜索窗口 = [day−back, day+fwd]（`days` 有序 ⇒ 二分定位，别逐条比 2,500 个目录名 ——
    # 实测：crypto 2.5 万条待判 × 2,500 个日目录 = 5400 万次比较，是这条判据的主要成本）。
    import bisect as _bisect
    lo_d = _shift(day, -back) if back else ""
    hi_d = _shift(day, fwd) if fwd else ""
    i0 = _bisect.bisect_left(days, lo_d) if lo_d else 0
    i1 = _bisect.bisect_right(days, hi_d) if hi_d else len(days)
    window = [d for d in days[i0:i1] if d != day]
    _y, _m, _dd = day.split("-")
    period: list[str] = []
    for _extra in (f"{_y}-01-01", f"{_y}-{_m}-01"):
        if _extra == day or _extra in window:
            continue
        _j = _bisect.bisect_left(days, _extra)
        if _j < len(days) and days[_j] == _extra:
            period.append(_extra)
    window.extend(period)
    if not _env_off("ADATA_NO_COVER_WINDOW_CACHE"):
        _COVER_WINDOW_CACHE[ck] = (window, period)
    return window, period


def cover_hit(domain: str, day: str, ident: str, rule: dict,
              alt_idents=()) -> dict | None:
    """在**邻日目录**里找一份覆盖 `day` 的响应 → `{"dir","ident","evidence","cover"}`；找不到 None。

    搜索窗口由规则给（`cover_back_days` / `cover_fwd_days`）；命中即返回（最近优先）。
    ⚠️ **必须有取证**：prober 解析不出、`.meta` 也没有覆盖信息 ⇒ 不算命中（否则就是"没查"）。
    """
    if not rule.get("cover_semantics"):
        return None
    back = int(rule.get("cover_back_days") or 0)
    fwd = int(rule.get("cover_fwd_days") or 0)
    probe = str(rule.get("cover_probe") or "")
    fut_like = domain == "fut"
    # 搜索窗口 = [day−back, day+fwd] ∪ 期日目录（缓存，见 `_COVER_WINDOW_CACHE`：
    # 这一段只由 (domain, day, back, fwd) 决定，逐标识重建就是千万级白工）。
    window, period = _cover_window(domain, day, back, fwd)
    cand: list[str] = []
    if "*" in ident:
        pref = ident.split("*")[0]
        for d in window:
            if _has_prefix(domain, d, pref):
                cand.append(d)
    else:
        # 主 ident + `ident_alts`（同一数据事实的另一种归档形态）都算"这个名字在这天有文件"
        names = [ident] + [a for a in (alt_idents or ()) if a and a != ident]
        for d in window:
            have_names = dir_names(domain, d)
            if any(n in have_names for n in names):
                cand.append(d)
    # 近的目录优先（取证成本低、语义上更可能）
    cand.sort(key=lambda d: abs((_ord(d) - _ord(day))))
    for d in cand:
        if "*" not in ident:
            # 主 ident 优先（字节取证最硬），`ident_alts` 跟在后面（CSV 只能走 meta 取证）
            names = [n for n in ([ident] + list(alt_idents or ()))
                     if n and n in dir_names(domain, d)]
        else:
            names = sorted(n for n in dir_names(domain, d)
                           if n.startswith(ident.split("*")[0]))
        for n in names:
            got = _cover_of_file(domain, d, n, probe,
                                 allow_meta=bool(rule.get("cover_meta_fallback", True)))
            if not got:
                continue
            kind, cover = got
            if covers_day(cover, day, fut_like=fut_like):
                return {"dir": d, "ident": n, "evidence": kind,
                        # `scope`：命中的目录是**邻日**还是**期日**（整年/整月落地目录）——
                        # 只用于把两种"字节在别处"分开计数，判据与取证完全一样。
                        "scope": "period" if d in period else "neighbor",
                        "cover": (f"{cover.get('start')}~{cover.get('end')}"
                                  if not cover.get("days") else
                                  f"{min(cover['days'])}~{max(cover['days'])}")}
    return None


#: RW-4 报表里 `repaired` 明细的上限（**超出必须显式标 `repaired_truncated`**）。
#: 🔴 2026-11-12（`DEF-20261112-07` ② / `-14`）：旧实现硬截 `stale[:20]` 且**不标注** ⇒
#:   本轮读数 `repaired_n=62` 而列表 40 行，人/Agent 照报表核对会漏掉 11 个日期。
#:   上限保留是体量考虑，**不许**再让"读数与列表"自相矛盾。
REPAIRED_LIST_MAX = 500

#: RW-4（缺口账本陈旧条目）默认**核验窗口**：只逐日核验「最近 N 天 + 变更日」。
#:
#: 🔴 2026-11-19（性能事实，不是拍脑袋）：`ledger_stale()` 原先对账本里**全部** accepted
#:   条目逐日做族级直判 —— 实测 `crypto.kline` **2,364** 天 / `crypto.funding` **2,362** 天，
#:   其中 **2,028 天/规则**的原始层日目录**真的存在**（2020-09 起的历史归档日），
#:   每个这样的日子要查 lake 该日期望自然键（≈500 标的 × 4 频）再逐标识取证（miss 还会走
#:   `cover_hit` 的邻日/期日扫描 + ZIP 解包）⇒ 实测单日 ≈19s ⇒ **全量 4,000+ 天根本跑不完**
#:   （11-19 03:30 的 rawbackfill b2 因此 1200s 超时，孤儿进程烧了 113,572 CPU 秒）。
#:   ⇒ 默认窗口化；**全扫能力保留**（`--full-ledger`），窗口外条目**不静默跳过**而是汇总报数
#:   （见 `ledger_stale()` 返回的 `out_of_window`）。判据口径一个字没改。
RW4_WINDOW_DAYS = 30

#: 窗口外条目的**汇总示例**上限（`out_of_window` 里不逐条列，只点名最早的几条）。
RW4_OUT_SAMPLE_MAX = 5

#: 「变更日」单次最多核验多少个（按原始层日目录 mtime 由新到旧取）。
#: 为什么必须封顶：实测 2026-11-18 22:31~23:10 有一次整批 touch ⇒ **4,056** 个日目录
#: 的 mtime 全都晚于账本（`已接受缺口.json` 2026-11-12 17:26）⇒ 不封顶就等于全扫。
#: 超出的计入 `out_of_window.capped` 并进汇总行（**报数，不静默丢**）。
#:
#: 🔴 为什么是 8（2026-11-19 实测，不是拍脑袋）：真账本 + 真 lake 端到端跑
#:   `ledger_stale(changed_max=2)` ⇒ 4 个（日×规则）核验 **30.04s**（≈7.5s/次，
#:   含 `crypto.kline` 的 `cover_hit` 期日 ZIP 扫描）；按此比例：
#:   `changed_max=8` ⇒ 两族各 8 天 = 16 次 ≈120s（**对 b2 的 1200s 预算可接受**）；
#:   `changed_max=30` ⇒ 60 次 ≈450s（会把 b2 再次顶穿：RW-1 已吃 700~1000s）。
#:   要更严就调大这个数（`--ledger-window` 只调日期窗口，不调它）。
RW4_CHANGED_MAX = 8

#: `--prune-ledger` 的**计划文件**与**断点文件**（都在账本旁边，便于人看/续跑）。
#: · 计划：`dry` 模式写"将要摘谁 + 凭什么（via/cover/file）"，人过目后才 `--apply`；
#: · 断点：按规则分批处理，每核验 `PRUNE_CHUNK_DAYS` 天落一次，中断可续。
PRUNE_PLAN = ROOT / "_state" / "原始层" / "_prune_plan.json"
PRUNE_CKPT = ROOT / "_state" / "原始层" / "_prune_checkpoint.json"

#: 一段核验多少天落一次账本/断点（实测 ≈5.8s/（日×规则）× 40 ≈ 4 分钟/落盘）。
PRUNE_CHUNK_DAYS = 40
# 🔴 2026-11-19（Lead m04043 批）：--apply **只摘这两档** 证据。
#   cover-weak（只有 .meta 兜底、没有字节解析）一条都不摘 ——
#   宁可少摘，等将来有字节证据再处理（账本多留一天不会伤人，误摘一天会）。
PRUNE_MIN_LEVELS = ("bytes-cover", "dir-file")

#: **禁跑窗口** `[PRUNE_DEADLINE_HHMM, PRUNE_RESUME_HHMM)`：
#: 03:20 之后 rawbackfill（03:30）要跑；白天是 cryptobatch / 门禁的工作时段。
#: 摘账本是长任务（`crypto.kline` 单批实测需 ≈11 小时）⇒ 必须能在半夜**自己停手**。
PRUNE_DEADLINE_HHMM = "03:20"
PRUNE_RESUME_HHMM = "20:30"


#: 规则级"一次查全窗口"缓存（Lead m03680 批的性能优化 1，2026-11-19）。
#:
#: 病灶（实测 `证据_全量分段采样.json`）：RW-1 的 897.3s 里约 **685s** 花在
#: `lake_pairs_of_day`（516.6s）+ `lake_idents_of_day`（168.5s）—— 它们是**按天**各发一条
#: SQL 的，而谓词是 `strftime(CAST(ts AS DATE),'%Y-%m-%d') = '<day>'` 这种"列上套函数"的形态，
#: **用不上 zonemap** ⇒ 每条都在扫全表：`crypto.kline` 36 天 = 36 次全表扫描（521.5s），
#: `biz.minute_1_adj` 27 天同理（212.0s）。这是 f3 在 1200s 预算里撞帽的**主要成本项**。
#:
#: 改法：按规则**一次** `WHERE <day> BETWEEN lo AND hi GROUP BY day, id_cols`，结果按日缓存；
#: `_kv_rows_of_rule_day` 先查缓存。**语义逐位等价**（同样 distinct 集合、同样按
#: `_day_expr`/`_day_lit` 归一化、同样受 `id_where` 约束），差别只在"扫几次表"。
#: 取不到 / 出错 ⇒ 不写缓存 ⇒ 回退逐日查询（宁慢不错）。
_LAKE_ROWS_CACHE: dict = {}

#: 性能优化 1/2 的**对照开关**（2026-11-19 加，只在排障与对拍时用）：
#: ADATA_NO_RANGE_PREFETCH=1 ⇒ 关掉"一次查全窗口"，退回逐日查询；
#: ADATA_NO_COVER_WINDOW_CACHE=1 ⇒ 关掉覆盖窗口缓存。
#: 存在意义：**证明优化前后语义逐位等价** —— 同一份代码、同一份数据，只差"走不走缓存"
#: 两跑一 diff；同时也是线上排障的退路（怀疑缓存有问题时能一键退回去）。
def _env_off(name: str) -> bool:
    return str(os.environ.get(name) or "").strip().lower() in ("1", "true", "yes", "on")



def _rule_rows_key(rule: dict) -> tuple:
    """预取缓存的键：**只由"取数口径"决定**（换表/日期列/标识列/行子集就得换键）。"""
    id_col = rule.get("id_col") or "symbol"
    id_cols = tuple(rule.get("id_cols") or ([id_col] if id_col else []))
    return (str(RAW.RAW_ROOT), rule.get("key"), rule.get("table"),
            rule.get("date_col", ""), id_cols, rule.get("id_where") or "")


def lake_rows_of_rule_range(con, rule: dict, days: list) -> int:
    """一次 SQL 把该规则在这批日子里的取值行查出来并按日缓存；返回缓存到的行数。

    ⚠️ 只做"取数"，不判定任何东西；缓存内容是 `_kv_rows_of_rule_day` 同款的 kv 字典列表
    （已带 `ann_date/pub_date/date` 默认值），因此调用方拿到的**与逐日查询完全一样**。
    列类型/日期列的回退链**逐字照抄**原来那两个按天函数（单列用 `lake_idents_of_day` 的链、
    多列用 `lake_pairs_of_day` 的链）—— 这里少抄一条链就会让某条规则悄悄换成另一列。
    """
    if not days:
        return 0
    id_col = rule.get("id_col") or "symbol"
    id_cols = list(rule.get("id_cols") or ([id_col] if id_col else []))
    table = rule.get("table") or ""
    if not id_cols or not table or not rule.get("key"):
        return 0
    key = _rule_rows_key(rule)
    if key in _LAKE_ROWS_CACHE:
        return 0                      # 已经预取过（同一轮内只做一次）
    alias = lake_attach(con, rule["key"], ro=True, use=False)
    coltypes = {r[0]: str(r[1]).upper() for r in con.execute(
        "select column_name, data_type from information_schema.columns "
        f"where table_catalog='{alias}' and table_schema='main' and table_name='{table}'"
    ).fetchall()}
    if any(c not in coltypes for c in id_cols):
        return 0
    dc = rule.get("date_col", "")
    if len(id_cols) > 1:              # `lake_pairs_of_day` 的回退链
        pick = dc if dc in coltypes else (
            "trade_date" if "trade_date" in coltypes else (
                "ts" if "ts" in coltypes else (
                    "funding_time" if "funding_time" in coltypes else "")))
    else:                             # `lake_idents_of_day` 的回退链
        pick = dc if dc in coltypes else (
            "ts" if "ts" in coltypes else (
                "funding_time" if "funding_time" in coltypes else ""))
    if not pick:
        return 0
    ctype = coltypes[pick]
    expr = _day_expr(ctype, pick)
    lo, hi = min(days), max(days)
    sel = ", ".join(f'"{c}"' for c in id_cols)
    grp = ", ".join(str(i + 2) for i in range(len(id_cols)))
    sql = (f"select {expr} as __d, {sel} from {alias}.\"{table}\" "
           f"where {expr} between {_day_lit(ctype, lo)} and {_day_lit(ctype, hi)} "
           f"and \"{id_cols[0]}\" is not null" + _id_where_sql(rule.get("id_where") or "")
           + f" group by 1, {grp}")
    rows = con.execute(sql).fetchall()
    by_day: dict = {}
    for r in rows:
        d = _norm_day(r[0])
        if not d:
            continue
        vals = tuple("" if v is None else str(v) for v in r[1:])
        by_day.setdefault(d, []).append(vals)
    cache: dict = {}
    for d, vals in by_day.items():
        # 与按天函数**同样的排序**（`lake_idents_of_day`/`lake_pairs_of_day` 都会 sorted）
        kv_list: list[dict] = []
        for tup in sorted(vals):
            kv = dict(zip(id_cols, tup))
            kv.setdefault("ann_date", d)
            kv.setdefault("pub_date", d)
            kv.setdefault("date", d)
            kv_list.append(kv)
        cache[d] = kv_list
    _LAKE_ROWS_CACHE[key] = cache
    return sum(len(v) for v in cache.values())


def _kv_rows_of_rule_day(con, rule: dict, day: str) -> list:
    """该规则在 `day` 的取值行（`id_cols` → 值），**期望自然键与派生归因的唯一来源**。

    抽出来（2026-11-19）的原因：`ident_lag` 的模板展开（`rule_idents_of_day`）与
    「这些标识当日在 lake 里是不是"只有 5m 派生行"」（`_derived_flags_of_day`）必须
    **用同一批行** —— 各写一份 SQL 就是"判 A 批、归因 B 批"的老毛病（本仓已复发多次）。
    """
    id_col = rule.get("id_col") or "symbol"
    id_cols = list(rule.get("id_cols") or ([id_col] if id_col else []))
    # 🔴 `id_where`（可选的"行子集"谓词）必须在这里**也**生效：期望自然键只从本函数取
    #    （RW-1 细判与 RW-4 同源）。漏传 ⇒ 期望集合变成全表 ⇒ 假红（`crypto.mark_price`
    #    实测会多报 16,432 条）。见 `_id_where_sql`。
    idw = rule.get("id_where") or ""
    # 优化 1（Lead m03680 批）：`check_rw1` 会先按规则一次预取整段窗口 ⇒ 这里先查缓存。
    # 缓存未命中（没预取/该日无行/预取失败）⇒ 走下面的逐日查询（行为与旧实现一致）。
    _cache = (None if _env_off("ADATA_NO_RANGE_PREFETCH")
              else _LAKE_ROWS_CACHE.get(_rule_rows_key(rule)))
    if _cache is not None:
        _hit = _cache.get(day)
        if _hit is not None:
            return [dict(x) for x in _hit]
    if len(id_cols) > 1:
        try:
            rows = lake_pairs_of_day(con, rule["key"], rule["table"],
                                     rule.get("date_col", ""), day, id_cols,
                                     id_where=idw)
        except Exception:                                   # noqa: BLE001
            rows = []
        kvs: list[dict] = []
        for tup in rows:
            kv = dict(zip(id_cols, tup))
            kv.setdefault("ann_date", day)
            kv.setdefault("pub_date", day)
            kv.setdefault("date", day)
            kvs.append(kv)
        return kvs
    try:
        ids = lake_idents_of_day(con, rule["key"], rule["table"],
                                 rule.get("date_col", ""), day, id_col,
                                 id_where=idw)
    except Exception:                                       # noqa: BLE001
        ids = []
    return [{id_col: i, "ann_date": day, "pub_date": day, "date": day} for i in ids]


def rule_idents_of_day(con, rule: dict, day: str) -> list:
    """该规则在 `day` 这一天**期望出现在原始层的自然键**：`[(ident, alts), ...]`。

    🔴 **单一实现**（2026-11-12，`DEF-20261112-14` P1 / `DEF-20261112-07` ①）：
    `check_rw1` 的细判与 `ledger_stale` 的「缺口补上了吗」都从**这里**取期望集合。
    两条判据各写一份就是"报的是一批、删的是另一批"的温床（同族缺陷本仓已复发过）。

    取不到（lake 该日没有行 / 模板缺占位符 / 查询失败）⇒ 返回 `[]`；调用方必须把它当
    **"无法证明已修复"**（fail-closed），**不许**当成"没有缺口"。
    """
    tmpl = rule.get("ident_lag") or ""
    if "{" not in tmpl:
        return []
    out: list = []
    for kv in _kv_rows_of_rule_day(con, rule, day):
        try:
            out.append((tmpl.format(**kv), _alts_of(rule, kv)))
        except (KeyError, IndexError):
            continue
    return out


def rule_idents_derived_of_day(con, rule: dict, day: str) -> list:
    """同 `rule_idents_of_day`，但每个标识多带一个「当日是否只有 5m 派生行」：`[(ident, alts, d5)]`。

    只给登记了 `derived_evidence="metrics"` 的规则用（其余规则走 `rule_idents_of_day`，
    行为逐位不变）。`d5` 取不到 ⇒ 一律 `False`（走原口径，宁严不松）。
    """
    tmpl = rule.get("ident_lag") or ""
    if "{" not in tmpl:
        return []
    id_col = rule.get("id_col") or "symbol"
    id_cols = list(rule.get("id_cols") or ([id_col] if id_col else []))
    kvs = _kv_rows_of_rule_day(con, rule, day)
    flags = _derived_flags_of_day(con, rule, day) if kvs else {}
    out: list = []
    for kv in kvs:
        key = tuple(str(kv.get(c) or "") for c in id_cols)
        try:
            out.append((tmpl.format(**kv), _alts_of(rule, kv), bool(flags.get(key))))
        except (KeyError, IndexError):
            continue
    return out


def ident_present(domain: str, day: str, ident: str, rule: dict,
                  alts=()) -> dict:
    """**该自然键在这一天有没有源字节** —— 与 RW-1 细判**逐字同源**的四条路。

    返回 `{"hit": bool, "via": "wildcard"|"has"|"alt"|"cover"|"", "cover": dict|None}`。

    为什么抽出来（2026-11-12，`DEF-20261112-14` P1）：RW-4 的「缺口补上了吗」必须用
    **与 RW-1 相同的取证**。旧实现用"域级任意 `.gz`"，于是
    「RW-1 说某日缺 funding 字节」与「RW-4 说该日已修复」可以**同时成立**
    （同域不同族的 `crypto.kline` 文件替它通过）。
    """
    if "*" in ident:
        pref = ident.split("*")[0]
        dd = RAW.RAW_ROOT / domain / day
        hit = bool(dd.exists()) and any(
            f.name.startswith(pref) and f.name.endswith(".gz") for f in dd.iterdir())
        if hit:
            return {"hit": True, "via": "wildcard", "cover": None}
    else:
        if RAW.has(domain, day, ident):
            return {"hit": True, "via": "has", "cover": None}
        # `ident_alts`：同一份数据事实的另一种归档形态（静态站 CSV / 退市标的月档 ZIP）
        for a in (alts or ()):
            if a and a != ident and RAW.has(domain, day, a):
                return {"hit": True, "via": "alt", "cover": None}
    # 当日目录没有 ⇒ 只有「能从字节/元数据证明覆盖这一天」才算命中（无证不算）
    ch = (cover_hit(domain, day, ident, rule, alt_idents=alts)
          if rule.get("cover_semantics") else None)
    if ch:
        return {"hit": True, "via": "cover", "cover": ch}
    return {"hit": False, "via": "", "cover": None}


def _sorted_names(domain: str, day: str) -> tuple:
    """`(文件名集合, 有序列表)` —— `_has_prefix` 的二分底座（缓存，见 `_DIRSORT_CACHE`）。"""
    names = dir_names(domain, day)
    ent = _DIRSORT_CACHE.get((domain, day))
    if ent is not None and ent[0] is names:
        return ent
    ent = (names, sorted(names))
    _DIRSORT_CACHE[(domain, day)] = ent
    return ent


def _has_prefix(domain: str, day: str, pref: str) -> bool:
    """该日目录里**有没有**以 `pref` 开头的正式文件名。

    语义与 `any(n.startswith(pref) for n in dir_names(...))` **逐位等价**（有序表上
    `bisect_left` 定位到的第一个 ≥ pref 的名字若以 pref 开头，就是最小命中；不存在
    更小的命中 ⇒ 判据完全相同），只是把 O(n) 线性扫换成 O(log n)。
    为什么要改：见 `_DIRSORT_CACHE` 的实测（etf 232.7s / crypto 10.9M 次目录扫）。
    """
    import bisect as _bisect
    _names, lst = _sorted_names(domain, day)
    i = _bisect.bisect_left(lst, pref)
    ok = i < len(lst) and lst[i].startswith(pref)
    _PREFIX_STAT["lookups"] += 1
    _PREFIX_STAT["scans"] += 1
    return ok


def _ord(day: str) -> int:
    return int(day.replace("-", ""))


def _shift(day: str, delta: int) -> str:
    from datetime import date as _d, timedelta as _t
    y, m, dd = (int(x) for x in day.split("-"))
    return (_d(y, m, dd) + _t(days=delta)).isoformat()


# ---------------------------------------------------------------- 判据

def raw_days_of(domain: str) -> list[str]:
    d = RAW.RAW_ROOT / domain
    if not d.exists():
        return []
    return sorted(p.name for p in d.iterdir() if p.is_dir() and p.name != "_index")


_RAWDAYS_CACHE: dict = {}


def _open_days_cal() -> list:
    """交易日历的开市日（`YYYY-MM-DD` 升序）；取不到 ⇒ `[]`（判据侧 fail-closed）。

    **不用** `load_calendar()`：那个带"必须领先今天 ≥45 天"的断言，会为这条判据引入
    与"日历过期"无关的整片失败（本函数只回答"哪些日子开市"，不承担日历新鲜度把关）。
    """
    global _OPENDAYS_CACHE
    if _OPENDAYS_CACHE is None:
        try:
            from 交易日历 import read_calendar, open_days as _odays
            _OPENDAYS_CACHE = [f"{d[:4]}-{d[4:6]}-{d[6:8]}" for d in _odays(read_calendar())]
        except Exception:  # noqa: BLE001 —— 读不到就当作"没有日历"，不摘任何日
            _OPENDAYS_CACHE = []
    return _OPENDAYS_CACHE


_OPENDAYS_CACHE: list | None = None


def _prev_open_day(day: str) -> str | None:
    """`day` 之前**最近的开市日**（`YYYY-MM-DD`）；日历取不到 / 没有更早的开市日 ⇒ None。"""
    cal = _open_days_cal()
    if not cal:
        return None
    import bisect as _b                                              # noqa: PLC0415
    i = _b.bisect_left(cal, day) - 1
    return cal[i] if i >= 0 else None


def split_night_label(missing: list, have, open_days) -> tuple:
    """把「夜盘归属 ⇒ 未来交易日标签」从缺口里摘出来 → `(真缺, 待判日)`。

    **纯函数**（`--self-test` 覆盖）。适用对象：规则带 `night_session_label=True`
    （现值 = `fut.main` / `fut.oi_daily`，见 `原始层规则.py` 同名键）。它们的
    `trading_day` 是**夜盘归属后的标签**：`期货日更.py` 在 T 日凌晨跑完会把 **T+1** 的
    主力映射 / 持仓量**预置**写进 lake（实测 2026-11-14 03:58~03:59 写
    `trading_day=2026-11-16` 共 83 + 856 行），而 T+1 当晚还没有自己的原始层目录
    ⇒ 旧判据「lake 有这天 ⇒ 原始层必须有这天目录」**每天必然红最后一天**
    （2026-11-13/14 连两日：`lake_days 25 / raw_days 24 / missing 1`）。

    摘出条件（三条同时成立，宁严不松）：
      ① `d` 严格晚于已有目录的最大日（未来标签）；
      ② `d` 恰好是 `max(have)` 之后**第一个**开市日；
      ③ `prev_open_day(d)` 已在 `have` 里（证"上一交易日输入真落过"，排除整段没跑）。

    分子是"待判日"：**不进缺口、不写豁免账本**（它不是缺口，是未来标签），读数里单列；
    等它自己的运行日目录出现即自动转绿。真缺（中间某天没落）照旧留在真缺里。
    `open_days` 空/None ⇒ **不摘任何日**（fail-closed：宁可判红）。

    负例化身：把条件 ② 改成"`d` 晚于 max(have) 就摘" ⇒ ⑯b FAIL（中间隔一个开市日的
    未来日会被放过）；删掉条件 ③ ⇒ ⑯c FAIL（上一交易日没落也能被豁免）。
    """
    missing = [d for d in (missing or [])]
    if not missing or not have or not open_days:
        return missing, []
    last_have = max(have)
    future = [d for d in open_days if d > last_have]
    if not future:
        return missing, []
    nxt = future[0]
    prevs = [d for d in open_days if d < nxt]
    if not prevs or prevs[-1] not in have:
        return missing, []
    if nxt not in missing:
        return missing, []
    return [d for d in missing if d != nxt], [nxt]


def raw_days_cached(domain: str) -> list[str]:
    """`raw_days_of` 的进程内缓存版（**覆盖取证**专用）。

    为什么要缓存：`cover_hit` 每处理一个待判条目都要遍历"该域有哪些日目录"，
    而 crypto 有 2,500+ 个日目录 ⇒ 逐条 `iterdir` 会变成 2.5 万次 × 2,500 项（实测口径见
    `_wp_F.md` §④）。与 `dir_names` 同样的约定：**同进程内写盘后要清缓存**。
    """
    if domain not in _RAWDAYS_CACHE:
        _RAWDAYS_CACHE[domain] = raw_days_of(domain)
    return _RAWDAYS_CACHE[domain]


def check_rw1(con, ledger: dict) -> dict:
    """RW-1 覆盖：逐规则对照 lake 日子与原始层文件。

    `period_keyed=True` 的规则（非日频：pool 规则快照 / gpcw 期文件）**不做逐日对照**
    —— 它们的目录键不是"每天一个"（见 `原始层规则.NON_DAILY_DOMAINS`），
    逐日比对会一片假红；改为只判"该域有没有落过东西"。
    """
    per_rule: dict[str, dict] = {}
    for r in RULES.RULES:
        name = r["name"]
        domain = r["domain"]
        key = r["key"]
        # 🔴 `--only <规则名>` 窄化（2026-10-18 加）：本域全量要 200s+（12 条规则 × lake 查询 +
        #    D 盘目录遍历），并发时更久（独立验收那轮实测 26 分钟零输出、吃 1084s CPU = 慢不是死）
        #    ⇒ 只想核一个新域（如 `idx.day` / `xdxr`）也得跑全量。加窄化后单规则几秒。
        #    ⚠️ 这只是**读数窗口**窄化，不改任何判据口径；不带 `--only` 时行为逐位不变。
        if _ONLY_RULE and name != _ONLY_RULE:
            continue
        if r.get("period_keyed"):
            dom_files = list(RAW.iter_stored(domain))
            per_rule[name] = {
                "domain": domain, "period_keyed": True, "table": r.get("table", ""),
                "since": r.get("lake_since", ""), "lake_days": None,
                "raw_days": len({d for d, _i, _p in dom_files}),
                "raw_files": len(dom_files), "missing_days": 0,
                "accepted_excluded": 0, "missing_detail": [],
                "missing_detail_total": 0, "spec": r.get("spec", ""),
                "note": r.get("note") or RULES.NON_DAILY_DOMAINS.get(domain, ""),
            }
            continue
        if not key:
            continue
        # `since` 先算出来（lake_since 起点；@INIT ⇒ 用账本首登日）—— 它既是判据口径，
        # 也是给 `lake_days` 的**下推**提示（只影响速度，不影响结果，见其 docstring）。
        since = r.get("lake_since")
        if since == "@INIT":
            since = (ledger.get("init_date") or "1900-01-01")
        try:
            days = lake_days(con, key, r["table"], r.get("date_col", ""), since,
                             id_where=r.get("id_where") or "")
        except Exception as e:  # noqa: BLE001
            per_rule[name] = {"error": f"lake 查询失败：{type(e).__name__}: {e}"}
            continue
        want_days = [d for d in days if not since or d >= since]
        have = set(raw_days_of(domain))
        missing_days = [d for d in want_days if d not in have]

        # 粗判（按日）：缺口
        accepted = set((ledger.get("rules", {}).get(name, {}) or {}).get("accepted", []))
        real_missing = [d for d in missing_days if d not in accepted]

        # 「夜盘归属 ⇒ 未来交易日标签」不算缺（2026-11-14，仅 `night_session_label` 规则）：
        #   见 `split_night_label` docstring。摘出的日子**单列** `pending_label_days`，
        #   不进缺口、**不写豁免账本**（账本记的是"确认不补"的事实，这里只是"还没到那天"）。
        pending_label: list = []
        if r.get("night_session_label") and real_missing:
            real_missing, pending_label = split_night_label(real_missing, have, _open_days_cal())

        # 细判（按 ident）：**独立触发**（B-01）—— 候选日 = `want_days` 里**日目录已存在**
        # 且未被账本接受的那些。为什么不把 `real_missing`（整日缺）也塞进来：
        #   · 那些日子的每个 ident 当然都缺，日级判据已经 FAIL 了，重复列举只增噪声；
        #   · 更重要的是"部分覆盖"与"整日缺失"这两种缺口的**处置不同**（前者要查落地口径，
        #     后者要跑补拉）—— 混在一个计数里会让读数失去可动作性。
        # ⚠️ 账本接受的日子仍被排除：账本记的是**日级**豁免（没有 ident 粒度），
        #    不放宽也不越权解释它。
        detail_missing: list[dict] = []
        covered_elsewhere: list[dict] = []
        ev_counts: dict = {}          # 取证方式 → 条数（**全量计数**，不受"例最多 50 条"限制）
        n_covered_period = 0          # 其中命中目录是**期日**（整年/整月落地目录）的条数
        n_covered_back = 0            # 其中命中目录**早于**交易日（夜盘归下一交易日，DEF-20261207-02）
        detail_days: list[str] = []
        n_ids_checked = 0
        alt_hits = 0                  # 靠"另一种归档形态"（ident_alts）命中的条数
        # 2026-12-02（DEF-20261202-04）：被判缺、但**该日 REST `.funding` 载荷自带 markPrice**
        # 的条数 —— 不是缺口，必须**可数可见**（静默少报 = 另一种假绿）。
        n_rest_mp_exempt = 0
        rest_mp_examples: list = []
        truncated = False
        # ── 派生单元（`derived_evidence="metrics"`，A 方案 2026-11-19）──────────────
        # 只对登记了该字段的规则生效；其余规则 `use_derived=False` ⇒ 下面每个分支都
        # 与旧实现**逐位等价**（`idents3` 只是多带了一个恒 False 的第三元）。
        use_derived = (r.get("derived_evidence") == DERIVED_EVIDENCE_METRICS)
        n_derived_unit_days = 0       # 当日在 lake 里有"只有 5m 行"的标识 ⇒ 走了派生口径的天数
        n_derived_ok = 0              # 靠 `<SYM>.metrics` 字节证明的标识条数
        derived_meta_errs: list = []  # sidecar 自证失败的天（fail-closed 判红）
        derived_thin_days: list = []  # 档数 < covered_symbols 的天（只可见，不判红）
        if r.get("ident_lag") and "{" in r["ident_lag"]:
            detail_days = [d for d in want_days if d in have and d not in accepted]
            truncated = len(detail_days) > DETAIL_DAY_LIMIT
            # 优化 1（Lead m03680 批，2026-11-19）：**一次查全窗口**，替掉"每天一条全表扫描"。
            # 只预取真正要判的那些日子；失败就静默回退到逐日查询（语义不变，只是慢）。
            try:
                if not _env_off("ADATA_NO_RANGE_PREFETCH"):
                    lake_rows_of_rule_range(con, r, detail_days[:DETAIL_DAY_LIMIT])
            except Exception:                                # noqa: BLE001
                pass
            for d in detail_days[:DETAIL_DAY_LIMIT]:
                # 🔴 期望自然键**只从 `rule_idents_of_day` 取**（2026-11-12，DEF-20261112-14 P1）：
                #    这一段与 RW-4「账本里的缺口补上了吗」必须同源，否则会同时出现
                #    「RW-1 说缺 funding 字节」与「RW-4 说该日已修复」（同域另一族替它通过）。
                if use_derived:
                    idents3 = rule_idents_derived_of_day(con, r, d)
                    du = derived_unit_state(r, d, len(raw_metrics_symbols(domain, d)))
                    if du["checked"]:
                        n_derived_unit_days += 1
                    if du["err"]:
                        # 派生单元但元数据不自证 ⇒ 判红（**不许**因此跳过或放过）
                        derived_meta_errs.append({"date": d, "why": du["err"]})
                        detail_missing.append({"date": d, "ident": "<派生单元元数据>",
                                               "why": du["err"]})
                    if du.get("thin"):
                        # 档数 < 派生时覆盖数：**不判红**（逐个标识仍按字节判），
                        # 只记一笔让 `--json` / 人读看得见归档体量差
                        derived_thin_days.append({"date": d,
                                                  "n_metrics": len(raw_metrics_symbols(domain, d)),
                                                  "covered_symbols": du.get("covered_symbols"),
                                                  "thin": du.get("thin")})
                    allow_metrics = bool(du["is_derived"] and not du["err"])
                else:
                    idents3 = [(i, a, False) for i, a in rule_idents_of_day(con, r, d)]
                    allow_metrics = False
                n_ids_checked += len(idents3)
                ms_syms = raw_metrics_symbols(domain, d) if allow_metrics else set()
                for ident, alts, d5 in idents3:
                    # 取证也同源（`ident_present`）：wildcard / 当日文件 / 别名形态 / 邻日期日覆盖。
                    # 反面样本：旧实现里这一段与 `ledger_stale` 各写一份，口径漂移后互不认账。
                    got = ident_present(domain, d, ident, r, alts)
                    if got["via"] == "alt":
                        alt_hits += 1
                    if got["hit"]:
                        ch = got.get("cover")
                        if ch:
                            ev_counts[ch["evidence"]] = ev_counts.get(ch["evidence"], 0) + 1
                            if ch.get("scope") == "period":
                                n_covered_period += 1
                            if str(ch.get("dir") or "") < d:
                                n_covered_back += 1
                            if len(covered_elsewhere) < 50:
                                covered_elsewhere.append({
                                    "date": d, "ident": ident, "bytes_in": ch["dir"],
                                    "file": ch["ident"], "cover": ch["cover"],
                                    "evidence": ch["evidence"], "scope": ch.get("scope")})
                            else:
                                covered_elsewhere.append({"date": d, "ident": ident,
                                                          "bytes_in": ch["dir"]})
                        continue
                    # 派生单元的替代证据：该标识当日**只有 5m 派生行** ⇒ 源字节其实是
                    # `<SYM>.metrics`（缺这份 metrics 照样判红并点名，不是"看不见就放过"）。
                    if allow_metrics and d5:
                        sym = ident.split(".")[0]
                        if sym in ms_syms:
                            n_derived_ok += 1
                            continue
                        detail_missing.append({
                            "date": d, "ident": f"{sym}.metrics", "lake_ident": ident,
                            "why": "派生单元：该标识当日只有 5m 派生行（metrics_5m），"
                                   "而当日原始层没有该标的 metrics 档"})
                        continue
                    # 🔴 2026-12-02（DEF-20261202-04）：**判缺之前先看 REST 载荷有没有 markPrice**。
                    #    规则的期望集合锚在 `source <> 'binance'`（落库来源标签），而标记价的
                    #    字节可能就在同日 `<SYM>.funding*.gz` 里 ⇒ 那种"缺"是假红（12-02 实测
                    #    3,132 条里绝大多数属此）。这里只做**逐字节豁免**，且计入独立计数
                    #    （`rest_mark_exempt`），绝不静默 —— 豁免数会打在结论里。
                    if r.get("exempt_if_rest_mark_price") and ".markPriceKlines." in ident:
                        _sym = ident.split(".")[0]
                        if rest_funding_has_mark_price(domain, d, _sym):
                            n_rest_mp_exempt += 1
                            if len(rest_mp_examples) < 20:
                                rest_mp_examples.append({"date": d, "ident": ident})
                            continue
                    detail_missing.append({"date": d, "ident": ident})

        per_rule[name] = {
            "domain": domain, "table": r["table"], "since": since,
            "lake_days": len(want_days), "raw_days": len(have & set(want_days)),
            "missing_days": len(real_missing),
            "accepted_excluded": len(missing_days) - len(real_missing) - len(pending_label),
            # 「夜盘归属 ⇒ 未来交易日标签」被摘出的日子（不算缺、不算豁免；见 split_night_label）
            "pending_label_days": pending_label,
            "missing_detail": detail_missing[:50],
            "missing_detail_total": len(detail_missing),
            "detail_days": len(detail_days), "detail_days_truncated": truncated,
            # 覆盖语义（(d)）：当日目录没有、但**有据证明**被邻日响应覆盖的条数。
            # 它与 `missing_detail_total` **分开报**：一个是"真缺"，一个是"字节在别处"。
            "covered_elsewhere": len(covered_elsewhere),
            "covered_period": n_covered_period,
            # 🔴 2026-12-20（DEF-20261207-02）：其中「命中目录**早于**交易日」的条数 ——
            # 期货夜盘归属（周五夜盘 bar 属周一 trading_day，字节在周五目录）的单列读数。
            "covered_back": n_covered_back,
            "covered_elsewhere_examples": covered_elsewhere[:50],
            # 取证方式的全量计数（`bytes` = 真解析过载荷；`meta` = 只有元数据）——
            # ⚠️ 不能从 examples 里数：examples 上限 50 条，会把 2497 条报成 50 条（实测踩到）。
            "covered_evidence": dict(ev_counts),
            "cover_semantics": bool(r.get("cover_semantics")),
            # 细判**实际查了多少个标识**（可观测性）：查 0 个而模板又带占位符 ⇒ 细判是空转的
            # （B-01 那一类"判据结构上跑不到"的早期信号 —— 数字摆在读数里，别靠人记得去查）。
            "detail_idents_checked": n_ids_checked,
            # 靠 `ident_alts`（同一数据事实的另一种归档形态，如静态站 CSV）命中的条数：
            # 它**不是**"缺"，但必须可数可见 —— 否则"判据认不出新通道"会变成静默假红/假绿。
            "detail_alt_hits": alt_hits,
            # 被"REST 载荷自带 markPrice"豁免的条数（2026-12-02，DEF-20261202-04）：
            # **不是缺口**，但必须可见 —— 否则"判据认不出新通道"会变成静默假红/假绿。
            "detail_rest_mark_exempt": n_rest_mp_exempt,
            "detail_rest_mark_examples": rest_mp_examples,
            # 模板里的**非日派生**占位符（{symbol}/{ts_code}/…）：有它才"必须"逐标识核；
            # `{ann_date}`/`{pub_date}`/`{date}` 是"日"本身的占位符（ann/rep 那种），
            # 日级判据已等价覆盖 ⇒ 不算细判空转（否则那两条规则会天天报假 WARN）。
            "detail_placeholders": [p for p in re.findall(r"\{(\w+)\}", r.get("ident_lag") or "")
                                    if p not in ("ann_date", "pub_date", "date")],
            # ── 派生单元读数（`derived_evidence="metrics"`；未登记的规则全 0/空）──────
            # 为什么要报：这条口径把"要一份不存在的字节"改成"要它真正的源字节"，
            # 一旦 metrics 侧也塌了，**必须**能从读数里看出来（否则就是静默放宽）。
            "derived_evidence": r.get("derived_evidence") or "",
            "derived_unit_days": n_derived_unit_days,
            "derived_ok_idents": n_derived_ok,
            "derived_meta_errors": derived_meta_errs[:20],
            "derived_meta_error_total": len(derived_meta_errs),
            "derived_thin_days": derived_thin_days[:20],
            "derived_thin_total": len(derived_thin_days),
            "spec": r.get("spec", ""),
        }
    return per_rule


def uncovered_of(con, ledger: dict) -> dict[str, list[str]]:
    """**初始化账本专用**：算出各规则当前缺失的日子（不带细判，快）。"""
    out: dict[str, list[str]] = {}
    for r in RULES.RULES:
        name, domain, key = r["name"], r["domain"], r["key"]
        if not key:
            continue
        since = r.get("lake_since")
        if since == "@INIT":
            since = (ledger.get("init_date") or "1900-01-01")
        try:
            days = lake_days(con, key, r["table"], r.get("date_col", ""), since,
                             id_where=r.get("id_where") or "")
        except Exception as e:  # noqa: BLE001
            print(f"  ⚠️ {name}：lake 查询失败（{e}）—— 该规则跳过")
            continue
        want = [d for d in days if not since or d >= since]
        have = set(raw_days_of(domain))
        miss = sorted(d for d in want if d not in have)
        if miss:
            out[name] = miss
    return out


def gpcw_check(con) -> dict:
    """gpcw 期文件专用判据（**非日频**）：lake 里有的每个**报告期** ⇒ 原始层该有 zip。

    为什么单独写：gpcw 的目录键是**报告期**（`20260630` → `2026-06-30`），不是交易日
    ⇒ 塞进通用 `check_rw1` 的"逐日比"会一片假红（`NON_DAILY_DOMAINS` 已注明）。
    权威对照源 = `ducklake_fin.fin_import_log` 里 `source='gpcw'` 的实际文件清单。
    """
    out: dict = {"periods_in_lake": 0, "periods_have_raw": 0, "missing": []}
    try:
        alias = lake_attach(con, "fin", ro=True, use=False)
        rows = con.execute(
            f"select distinct period from {alias}.fin_import_log where source = 'gpcw'"
        ).fetchall()
    except Exception as e:  # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {str(e)[:120]}"
        return out
    # period 可能是 DATE 或 VARCHAR('YYYYMMDD') —— 两种都要认
    periods: set[str] = set()
    for (p,) in rows:
        if p is None:
            continue
        s = str(p).replace("-", "").strip()
        if len(s) >= 8 and s[:8].isdigit():
            periods.add(s[:8])
    out["periods_in_lake"] = len(periods)
    # 原始层侧：目录名 `2026-06-30` → 紧凑 `20260630`
    have = {d.replace("-", "") for d, _i, _p in RAW.iter_stored("gpcw")}
    miss = sorted(p for p in periods if p not in have)
    out["periods_have_raw"] = len(periods) - len(miss)
    out["missing"] = miss
    return out


def check_rw2(sample_n: int = SAMPLE_N) -> dict:
    """RW-2 字节：抽样逐字节校验（篡改/截断必红）。"""
    out: dict[str, dict] = {}
    for dom in RAW.DOMAINS:
        stored = list(RAW.iter_stored(dom))
        if not stored:
            out[dom] = {"checked": 0, "bad": [], "skipped": "该域暂无原始层文件"}
            continue
        step = max(1, len(stored) // sample_n)
        picked = stored[::step][:sample_n]
        bad = []
        for date, ident, path in picked:
            import gzip
            import hashlib
            try:
                payload = gzip.decompress(path.read_bytes())
            except Exception as e:  # noqa: BLE001
                bad.append({"date": date, "ident": ident, "why": f"gunzip 失败：{e}"})
                continue
            want = ""
            m = path.with_name(path.name + ".meta")
            if m.exists():
                try:
                    want = json.loads(m.read_text(encoding="utf-8")).get("payload_sha256", "")
                except Exception:  # noqa: BLE001
                    want = ""
            if want and hashlib.sha256(payload).hexdigest() != want:
                bad.append({"date": date, "ident": ident, "why": "sha256 与 .meta 登记不符"})
        out[dom] = {"checked": len(picked), "total": len(stored), "bad": bad}
    return out


#: "数据容器"键名（判空时只看这些顶层键；认不出结构 ⇒ **不判空**）
_DATA_KEYS = ("data", "items", "list", "lists", "records", "result", "klines", "rows",
              "content", "bars", "values", "details")
#: 容器内的**元数据键**（`pages`/`count`/`total` 这类"描述"不是数据本身）——
#: 不排除它们的话，`{"result":{"data":[],"pages":0,"count":0}}` 会被当成"有内容"。
_META_KEYS = {"pages", "count", "total", "totalrecordnum", "totalannouncement",
              "totalsecurities", "version", "code", "msg", "message", "success",
              "has_more", "hasmore", "page", "page_size", "pagesize", "size", "hits",
              "sort", "source", "client", "rt", "traceid", "request_id", "error",
              "status", "timestamp", "ts", "num", "n"}


def _has_data(v, depth: int = 0) -> bool:
    """容器里到底有没有"数据"（保守）→ 列表非空 / 对象里任一非元数据字段有数据。

    ⚠️ 边界（写清楚，别让它成为静默项）：**数据容器是"纯标量对象"**（`{"data":{"a":1}}`，
    没有任何列表）会被判成"没数据"。现实 7 个在判域（腾讯 1m/日线、Binance、期货 JSONP、
    东财、公告、研报）的数据都是列表形态（`data[{…}]` / `m1[[…]]` / `data:{list:[…]}`），
    实测无此类；若将来有源是这种形态，后果是**判红/告警（响声）**，不是静默假绿。
    """
    if depth > 6:
        return False
    if isinstance(v, list):
        return len(v) > 0
    if isinstance(v, dict):
        for k, x in v.items():
            if str(k).lower() in _META_KEYS:
                continue
            if isinstance(x, (list, dict)) and _has_data(x, depth + 1):
                return True
        return False
    return False


def _shell_of_json(v) -> str | None:
    """解析后的 JSON → 空壳理由；不是空壳 ⇒ `None`（`payload_shell_reason` 的纯函数内核）。"""
    if isinstance(v, list):
        if not v:
            return "空数组"
        # 多页合并容器（`[<页1>,<页2>,…]`）或记录数组：任一片"非空"就不算空壳
        for x in v:
            if _shell_of_json(x) is None:
                return None
        return "合并容器的每一片都为空"
    if not isinstance(v, dict):
        return None                                   # 标量/不认识 ⇒ 不判空
    if v.get("success") is False:
        return f"success=false code={v.get('code')} message={v.get('message')}"
    hit = [k for k in _DATA_KEYS if k in v]
    if not hit:
        return None                                   # 没有可识别的数据容器 ⇒ 不判空
    for k in hit:
        val = v[k]
        if isinstance(val, (list, dict)) and _has_data(val):
            return None
    return f"数据容器 {hit} 里没有数据（空列表 / 只有元数据）"


def payload_shell_reason(payload: bytes) -> str | None:
    """载荷是「空壳」⇒ 理由字符串；不是 ⇒ `None`（**保守：只在明确无数据时判空**）。

    三种**可判空**的形态（DEF-20261021-05 的实测形态）：
      ① 零字节 / 全空白；
      ② JSON（含 JSONP/`var _t=([...]);` 包裹）里 `success` 明确为 `false` ——
         东财未发布的日子就是 `{"version":null,"result":null,"success":false,
         "message":"返回数据为空","code":9201}`（89 B）；
      ③ JSON 里**数据容器键存在但记录数为 0**（`{"data":[]}`、`{"result":{"data":[],"count":0}}`…）。
    其余（纯文本 / 二进制 / 结构不认识 / 解析失败）**一律不判空** —— 宁可漏判（留给各域判据），
    也不许把真数据判空：判据把合法数据判红 = 训练人忽略告警（本仓明令禁止）。
    ⚠️ 大载荷由调用方按 `RW3_SHELL_MAX_BYTES` 直接当"有数据"，不进这里。
    """
    b = payload.strip()
    if not b:
        return "零字节"
    doc = b
    if not doc.startswith(b"{") and not doc.startswith(b"["):
        # JSONP / `/*x*/var _t=([...]);` / `cb({...})` —— 取最外层的 JSON 片段
        i, j = doc.find(b"{"), doc.rfind(b"}")
        i2, j2 = doc.find(b"["), doc.rfind(b"]")
        if i2 >= 0 and (i < 0 or i2 < i):
            i, j = i2, j2
        if i < 0 or j <= i:
            return None                               # 认不出结构 ⇒ 不判空
        doc = doc[i:j + 1]
    try:
        v = json.loads(doc.decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001
        return None                                   # 解析不出 ⇒ 不判空（交给域判据）
    return _shell_of_json(v)


def raw_last_data_day(domain: str, *, scan_days: int = RW3_SCAN_DAYS,
                      scan_files: int = RW3_SCAN_FILES) -> tuple[str, str, list[str]]:
    """该域**最近一个"载荷里真有数据"的日目录** → `(day, note, shell_dirs)`。

    · `day` = 最近的非空载荷所在日（找不到 ⇒ `""`）；
    · `note` = 取证说明（哪份文件、多少字节 / 为什么判不出）；
    · `shell_dirs` = 比 `day` **更新**、但抽检到的全是空壳的日目录（升序）；
      一个都没找到时 = 抽检过的全空壳日目录。

    成本：正常情况下**第一个日目录的第一份文件**就命中（`.meta.payload_bytes` 大于阈值 ⇒
    连字节都不用解压），几乎零成本；只有遇到空壳才真的读字节（空壳只有几十~几百字节）。
    """
    days = raw_days_cached(domain)
    if not days:
        return "", "该域没有日目录", []
    newer_shells: list[str] = []
    seen_shell = 0
    last_why = ""
    for day in days[-scan_days:][::-1]:
        names = sorted(dir_names(domain, day))
        if not names:
            continue                                  # 空目录：缺文件由 RW-1 管，不参与判空
        found = ""
        for nm in names[:scan_files]:
            meta = RAW.read_meta(domain, day, nm) or {}
            pb = meta.get("payload_bytes")
            if isinstance(pb, int) and pb > RW3_SHELL_MAX_BYTES:
                found = f"{nm} 载荷 {pb}B（> {RW3_SHELL_MAX_BYTES}B）"
                break
            try:
                payload = RAW.read(domain, day, nm)
            except Exception:  # noqa: BLE001
                payload = None
            if payload is None:
                continue
            why = payload_shell_reason(payload)
            if why is None:
                found = f"{nm} 载荷 {len(payload)}B"
                break
            seen_shell += 1
            last_why = f"{day}/{nm}: {why}"
        if found:
            return day, found, sorted(newer_shells)
        newer_shells.append(day)
    note = (f"最近 {min(scan_days, len(days))} 个日目录里抽检 {seen_shell} 份全为空壳"
            + (f"（例：{last_why}）" if last_why else ""))
    return "", note, sorted(newer_shells)


def check_rw3(con) -> dict:
    """RW-3 新鲜度：原始层**真数据**最新日 vs lake 最新日。

    🔴 2026-10-23 修（DEF-20261021-05，**变严**）：原口径 = `raw_days_of(domain)[-1]`，
    也就是「**目录里有文件**就算新鲜」。而东财四个族在 `raw/eastmoney/<今天>/` 里留的是
    89 字节的空壳 `{"version":null,"result":null,"success":false,"message":"返回数据为空","code":9201}`
    ⇒ 判据打印「✓ 新鲜度：原始层 2026-10-20 / lake 2026-10-12（落后 -8 天）」——
    **文件存在被当成了数据进湖**（假绿）。
    现口径 = 最近一个**载荷里真有数据**的日（`raw_last_data_day` + `payload_shell_reason`）：
      · `lag_days` 用这个非空日算（假绿会变成真落后）；
      · `shell_only=True`（最近 `RW3_SCAN_DAYS` 个日目录里**一份非空载荷都没有**）⇒
        判 **FAIL**（不是 WARN）：那是"整条链在造假绿"，不是"落后几天"；
      · 有非空日、但**更新的日目录是空壳** ⇒ WARN（空壳文件不算新鲜证据）。

    ⚠️ 用 `lake_last_day`（一个 `max()` 聚合）而不是 `lake_days(...)[-1]`：**同语义**，
      但不必为"最新一天"付全表 distinct 的钱（实测 `biz.minute_1_adj` 180s → 19s）。
    """
    out: dict[str, dict] = {}
    for r in RULES.RULES:
        name = r["name"]
        if not r.get("key"):
            # 非 lake 域（xdxr/etf）没有 lake 水位可比 —— 显式说明，别留一个看不懂的 error
            out[name] = {"lake_last": "", "raw_last": "", "lag_days": None,
                         "note": "非 lake 域：新鲜度由各域自己的判据负责（见文档 §判据）"}
            continue
        try:
            lake_last = lake_last_day(con, r["key"], r["table"], r.get("date_col", ""))
        except Exception as e:  # noqa: BLE001
            out[name] = {"error": str(e)[:120]}
            continue
        raw_last, raw_note, shell_dirs = raw_last_data_day(r["domain"])
        if not lake_last:
            out[name] = {"lake_last": "", "raw_last": raw_last, "lag_days": None,
                         "raw_note": raw_note, "shell_dirs": shell_dirs,
                         "shell_only": (not raw_last) and bool(shell_dirs)}
            continue
        lag = None
        if raw_last:
            from datetime import date
            y1, m1, d1 = (int(x) for x in lake_last.split("-"))
            y2, m2, d2 = (int(x) for x in raw_last.split("-"))
            lag = (date(y1, m1, d1) - date(y2, m2, d2)).days
        out[name] = {"lake_last": lake_last, "raw_last": raw_last, "lag_days": lag,
                     "raw_note": raw_note, "shell_dirs": shell_dirs,
                     "shell_only": (not raw_last) and bool(shell_dirs)}
    return out


def etf_check(con) -> dict:
    """etf 域专用判据（RW-1c）：**事实层有的 (交易日 × ts_code) ⇒ 原始层该有那天的窗口响应**。

    为什么单独写（与 `gpcw_check` 同款安排）：ETF 事实层
    （`D:\\A-data\\fact\\etf\\etf_day\\*.parquet`）**不在任何 lake 里** ⇒ 通用 `check_rw1`
    取不到"lake 侧日集合"（规则 `etf.day` 的 `key=""`）。对照源换成**事实层 parquet 自身**。

    口径（窗口制源，与 `etf.day` 的 spec 逐字对应）：
      · 落地：腾讯 fqkline 的**源原样响应**按 `目录日 = 响应里最新的交易日`、
        `ident = <ts_code>.day.<fq>.<请求窗口>` 落盘（见 `ETF日更.py::_raw_land`）；
      · 判据：事实层在交易日 D 有行情的每只 `ts_code`，`raw/etf/D/` 下必须有 `<ts_code>.day.*`。
      ⚠️ 这一口径成立的前提是"**每个交易日都有一次全量拉取**"：某天的响应覆盖 [start, D]，
        所以只有"最新交易日 = D"的那次运行会把 D 的字节落进 `D/`。若某天**没跑**，
        那天的窗口字节**永久拿不到**（源只给最近 260 根）⇒ **必须红**，这正是本判据的价值。

    `lake_since` 走规则的硬起点（`@INIT` 不适用：接入前的窗口不可再生）；
    回看上限 `ETF_JUDGE_DAYS`，**截断会显式报出**（不静默少判）。
    """
    out: dict = {"since": "", "judged_days": 0, "codes_checked": 0, "missing_total": 0,
                 "missing": [], "truncated": False, "skipped": "",
                 "covered_elsewhere": 0, "covered_examples": [],
                 "accepted_excluded": 0}
    # 2026-12-26（老板批准，登记 `已接受缺口.json` 的 etf.day accepted 日）：与通用 RW-1 同口径
    #   —— accepted 日**只报数、不判红**；补拉修好后必须从账本摘除（RW-4 的陈旧检查会抓）。
    accepted = {str(x) for x in ((load_ledger().get("rules", {}).get("etf.day", {}) or {})
                                 .get("accepted", []) or []) if x}
    rule = next((r for r in RULES.RULES if r["name"] == "etf.day"), None)
    since = str((rule or {}).get("lake_since") or "")
    if rule and since == "@INIT":
        since = ""            # 该规则刻意用硬起点；真出现 @INIT 就退化为"全部日子"
    out["since"] = since
    glob = (RAW.FACT_ROOT / ETF_FACT_GLOB).as_posix()
    if not RAW.FACT_ROOT.joinpath("etf", "etf_day").is_dir():
        out["skipped"] = f"事实层目录不存在（{glob}）"
        return out
    try:
        days = [str(r[0]) for r in con.execute(
            f"select distinct trade_date d from read_parquet('{glob}')"
            + (f" where trade_date >= DATE '{since}'" if since else "")
            + " order by 1").fetchall()]
    except Exception as e:  # noqa: BLE001
        out["error"] = f"事实层查询失败：{type(e).__name__}: {str(e)[:140]}"
        return out
    if not days:
        return out
    out["truncated"] = len(days) > ETF_JUDGE_DAYS
    days = days[-ETF_JUDGE_DAYS:]
    out["judged_days"] = len(days)
    try:
        rows = con.execute(
            f"select CAST(trade_date AS VARCHAR) d, ts_code from read_parquet('{glob}') "
            f"where trade_date >= DATE '{days[0]}'").fetchall()
    except Exception as e:  # noqa: BLE001
        out["error"] = f"事实层逐行查询失败：{type(e).__name__}: {str(e)[:140]}"
        return out
    want: dict[str, set] = {}
    for d, c in rows:
        want.setdefault(str(d)[:10], set()).add(str(c))
    for d in days:
        codes = want.get(d) or set()
        if d in accepted:
            out["accepted_excluded"] += len(codes)       # 已接受缺口日：只报数，不判红
            continue
        out["codes_checked"] += len(codes)
        if not codes:
            continue
        for c in sorted(codes):
            if _has_prefix("etf", d, f"{c}.day."):
                continue
            # 覆盖语义（(d)）：当日目录没有 ⇒ 找"覆盖这一天"的那次窗口响应（字节取证）。
            ch = cover_hit("etf", d, f"{c}.day.*", rule or {})
            if ch:
                out["covered_elsewhere"] += 1
                if len(out["covered_examples"]) < 20:
                    out["covered_examples"].append(
                        {"date": d, "ts_code": c, "bytes_in": ch["dir"],
                         "file": ch["ident"], "cover": ch["cover"],
                         "evidence": ch["evidence"]})
                continue
            out["missing_total"] += 1
            if len(out["missing"]) < 50:
                out["missing"].append({"date": d, "ident": f"{c}.day.*"})
    return out


# ---------------------------------------------------------------- RW-1d 板块双向对拍
#
# 🔴 2026-10-27 新增（缺陷单 DEF-20261026-27 ③）：**RW-1 的口径是单向的**
#   ——「lake 有数据的日子／标的 ⇒ 原始层必须有文件」。
#   于是「lake 整块缺一个板块」永远不进候选：现场北交所 347 只自 2026-09-21 起整板消失
#   连续 20 个交易日，RW-1 一次都没报过（它连"这一天应该有 BJ"都不知道）。
#   本条补上**另一半方向**：同一天里两个数据面的**板块集合**必须相等。
#     · 原始层有、lake 没有 ⇒ **漏入库**（BJ 源一旦接上，lake 不入库当天就红 ——
#       这正是本单要求"反向口径"的用处：先有外部锚，才可能发现库里少了）
#     · lake 有、原始层没有 ⇒ 原始层缺该板块（RW-1 细判的板块级汇总，便于一眼定位）
#   ⚠️ **口径边界（别误读成"改好了"）**：本条**发现不了**"raw 与 lake 同时缺 BJ"——
#   两边都空就是相等。那一半由 `t5_业务层.py` 的板块基线判据抓（拿 `stock_universe#   的标称口径判整板塌方）。两个判据方向互补，缺任一半都留着一个盲区。
BOARD_SUFFIX = (("BJ", ".BJ"), ("SH", ".SH"), ("SZ", ".SZ"))


def board_of(text: str) -> str:
    """代码/文件名 → 板块（`SH`/`SZ`/`BJ`）；认不出返回 `""`（**不猜**）。"""
    up = str(text).upper()
    for name, suf in BOARD_SUFFIX:
        if suf in up:
            return name
    return ""


def board_pair_gap(raw_boards: dict, lake_boards: dict) -> dict:
    """**纯函数**（`--self-test` ⑮ 覆盖）：板块集合**双向**对拍。

    → `{"raw_only": [(板块, 原始层数, lake 数)], "lake_only": [...]}`
    「两边都是 0」不算缺口（那说明该板块本来就没有数据，交给别的判据），只有一边为 0
    而另一边有数据才点名 —— 这样不会因为"某板块库内从无数据"天天假红。
    """
    raw_only, lake_only = [], []
    for b in sorted(set(raw_boards) | set(lake_boards)):
        r, l = int(raw_boards.get(b, 0) or 0), int(lake_boards.get(b, 0) or 0)
        if r and not l:
            raw_only.append((b, r, l))
        elif l and not r:
            lake_only.append((b, r, l))
    return {"raw_only": raw_only, "lake_only": lake_only}


def _raw_enabled() -> bool:
    """原始层落盘开关（`ADATA_RAW_LAYER`）—— 与 `原始层._enabled()` **同口径**。

    🔴 为什么要本地判一遍：RW-1d 原写作 `RAW.stats()["enabled"]`，而 `RAW.stats()` 会
    `stat()` **全部约 90 万份文件**去统计字节数（实测 2026-11-20 rest1：**190.0s**，占
    RW-1d 214.8s 的 88%）—— 只为拿一个布尔量。
    等价性不靠"我抄对了"，而靠 `--self-test` ㉕b：拿 `RAW.stats(<不存在的域>)["enabled"]`
    当 oracle（同一实现路径、但不扫全树），两种环境变量取值都对比一次 ⇒ 谁把口径改歪就红。
    """
    return os.environ.get(RAW.ENV_SWITCH, "1").strip().lower() not in ("0", "false", "no", "off")


def board_pair_check(con, day: str | None = None) -> dict:
    """RW-1d：取「原始层与 lake **都有数据**的最近一天」，比对板块集合。

    只查一天（`lake_last_day` 19s + 一天的分组计数）：这是**方向性判据**，不是逐日账本 ——
    逐日缺口已由 RW-1（日级/标识级）覆盖，这里只看"板块这一层有没有整块掉"。
    读不到任何一边 ⇒ `skipped` 如实说明（**不当通过**，也不制造假红）。
    """
    if not _raw_enabled():
        return {"skipped": "原始层开关关闭（RW-1d 需要原始层做外部锚）"}
    rule = next((r for r in RULES.RULES if r["domain"] == "ashare_minute"), None)
    if not rule:
        return {"skipped": "规则表里没有 ashare_minute 域"}
    raw_days = raw_days_of("ashare_minute")
    if not raw_days:
        return {"skipped": "原始层没有 ashare_minute 的日目录"}
    last = day or lake_last_day(con, rule["key"], rule["table"], rule.get("date_col", ""))
    if not last:
        return {"skipped": "lake 的 biz.minute_1_adj 没有数据"}
    cand = [d for d in sorted(raw_days, reverse=True) if d <= last][:5]
    if not cand:
        return {"skipped": f"原始层最新日 {max(raw_days)} 早于 lake 最新日 {last}"}
    alias = lake_attach(con, rule["key"], ro=True, use=False)
    tcol = rule.get("date_col", "trade_date") or "trade_date"
    # 区间谓词（zonemap 可下推）优先；`_day_range_pred` 返回 "" 时回退到原 `_day_expr` 写法。
    _ctype = _col_type(con, alias, rule["table"], tcol)
    _sel = (f'SELECT upper(right("{rule["id_col"]}", 2)) b,'
            f' count(DISTINCT "{rule["id_col"]}")'
            f' FROM {alias}."{rule["table"]}" WHERE ')
    for d in cand:
        raw_b: dict = {}
        for _day, ident, _p in RAW.iter_stored("ashare_minute", since=d, until=d):
            b = board_of(ident)
            if b:
                raw_b[b] = raw_b.get(b, 0) + 1
        if not raw_b:
            continue
        _pred = _day_range_pred(_ctype, tcol, d)
        if _pred:
            rows = con.execute(f"{_sel}{_pred} GROUP BY 1").fetchall()
        else:
            rows = con.execute(f"{_sel}CAST(\"{tcol}\" AS DATE) = CAST(? AS DATE)"
                               " GROUP BY 1", [d]).fetchall()
        lake_b = {str(b): int(n) for b, n in rows if b}
        if not lake_b:
            continue
        out = {"day": d, "raw": raw_b, "lake": lake_b}
        out.update(board_pair_gap(raw_b, lake_b))
        return out
    return {"skipped": f"原始层与 lake 找不到两边都有数据的同一天（原始层最近 {cand[0]}）"}


def _repaired_days(name: str, rule: dict | None, dom: str, acc: list, con,
                   stats: dict | None = None,
                   detail: dict | None = None) -> list:
    """账本里这些「已接受」的日期中，**哪几天现在真能证明补上了**。

    🔴 **单一判定**（2026-11-12，`DEF-20261112-07` ①② + `DEF-20261112-14` P1）：
    `ledger_stale`（只报）与 `prune_ledger`（真删）都调**这一个函数**。旧实现把同一段
    条件抄了两份 —— 改一份就变成"报的是一批、删的是另一批"。

    族级直判（规则带 `ident_lag` 占位符）：
        lake 该日的**期望自然键** → 逐个 `ident_present`（与 RW-1 细判同一取证）
        → **全部有据**才算修复。取不到期望集合（lake 无行 / 查询失败 / 无连接）
        ⇒ 记 `unverifiable`，**不算修复**（fail-closed）。
    日级（`ident_lag` 无占位符，如 `fut.contract`，或孤儿规则）：只能判"该日目录有文件"，
        保留为**代理判据**并记入 `proxy_rules`（判读行会打「代理判据」）。
    """
    if stats is None:
        stats = {}
    stats.setdefault("unverifiable", [])
    stats.setdefault("proxy_rules", [])
    stats.setdefault("checked_days", 0)
    stats.setdefault("dir_missing", 0)
    stats.setdefault("via", {})
    tmpl = (rule or {}).get("ident_lag") or ""
    if not (rule and "{" in tmpl):
        # 无规则（孤儿）/ 无占位符（日级）⇒ 只能看目录有没有文件（代理口径，显式登记）
        if name not in stats["proxy_rules"]:
            stats["proxy_rules"].append(name)
        out = []
        for d in acc:
            dd = RAW.RAW_ROOT / dom / d
            if dd.exists() and any(f.name.endswith(".gz")
                                   and not f.name.endswith(".gz.patched")
                                   for f in dd.iterdir()):
                out.append(d)
        return out
    out = []
    # 优化 1（Lead m03680 批，2026-11-19）：先把"目录真的存在"的那批日子**一次**查完 lake
    # （原先逐日 `rule_idents_of_day` ⇒ 每天一条全表扫描）。失败静默回退逐日查询。
    _have_days = [d for d in acc if (RAW.RAW_ROOT / dom / d).exists()]
    if con is not None and _have_days and not _env_off("ADATA_NO_RANGE_PREFETCH"):
        try:
            lake_rows_of_rule_range(con, rule, _have_days)
        except Exception:                                    # noqa: BLE001
            pass
    for d in acc:
        dd = RAW.RAW_ROOT / dom / d
        if not dd.exists():
            stats["dir_missing"] += 1
            continue
        stats["checked_days"] += 1
        if con is None:
            stats["unverifiable"].append({"rule": name, "date": d, "why": "no_lake_con"})
            continue
        want = rule_idents_of_day(con, rule, d)
        if not want:
            stats["unverifiable"].append({"rule": name, "date": d, "why": "lake_no_idents"})
            continue
        miss: list = []
        vias: dict = {}
        first: dict = {}
        first_cover: dict = {}      # 第一条**走覆盖**取证的命中（判 level 用）
        for ident, alts in want:
            got = ident_present(dom, d, ident, rule, alts)
            if got["hit"]:
                vias[got["via"]] = vias.get(got["via"], 0) + 1
                if not first:
                    first = {"ident": ident, "via": got.get("via"),
                             "file": got.get("file") or got.get("dir"),
                             "cover": got.get("cover"),
                             "evidence": got.get("evidence"),
                             "scope": got.get("scope")}
                if got.get("via") == "cover" and not first_cover:
                    first_cover = {"ident": ident, "via": got.get("via"),
                                   "file": got.get("file") or got.get("dir"),
                                   "cover": got.get("cover"),
                                   "evidence": got.get("evidence"),
                                   "scope": got.get("scope")}
            else:
                miss.append(ident)
                # 🔴 2026-11-19（RW-4 提速，**语义逐位不变**）：只要有一个标识没据就
                #    "这一天没修复"，后面的标识无论如何都改变不了结论 ⇒ **提前收手**。
                #    旧实现把该日剩下几百上千个标识全查一遍（每个 miss 还会走
                #    `cover_hit` 的邻日/期日扫描 + ZIP 解包），实测 4,056 个"有目录的
                #    accepted 日"跑不完（>7.5 分钟仍在算）。
                #    ⚠️ 这不是放宽判据：`out.append` 只在 `miss` 为空时发生，
                #    与"查完再 continue"完全等价；`vias` 旧实现也只在无 miss 时并入。
                break
        if miss:
            continue
        for k, c in vias.items():
            stats["via"][k] = stats["via"].get(k, 0) + c
        if detail is not None:
            # 🔴 2026-11-19（Lead m02760 要求）：每条都要能一眼看出**证据强度**，
            #    不许让「目录在」冒充「字节验过」。`level` 三档：
            #      bytes-cover = 当日目录没有，是**邻日/期日文件的字节**证明覆盖了这一天；
            #      cover-weak  = 走了覆盖语义但**缺 evidence/scope** ⇒ 只有"别处有这份文件"，
            #                    不足以证明它覆盖该日（`_count_evidence` 也把它单列，不并进 cover）；
            #      dir-file    = 当日目录里就有该文件（最强，但只说明"有文件"）。
            _smp = first or {}
            # 🔴 2026-11-19（Lead m04020 质疑后修）：ident_present() 走覆盖路径时
            #   把取证信息放在 **got["cover"] 字典里**（{dir,ident,evidence,scope,cover}），
            #   顶层的 evidence/scope 是 None。旧实现读顶层 ⇒ 所有覆盖日都被误标成
            #   cover-weak（1,725/1,726），而它们实际上都是 **bytes** 取证。
            #   现在：只有 evidence == "bytes" 才算 bytes-cover；靠 .meta 兜底的只能是
            #   cover-weak（它确实比字节弱，不得当强证据用）。
            _cv = _smp.get("cover") if isinstance(_smp.get("cover"), dict) else {}
            _ev = _cv.get("evidence") or _smp.get("evidence")
            _sc = _cv.get("scope") or _smp.get("scope")
            # 🔴 2026-11-19（第二处，Lead m04043 后核）：旧实现只看**第一条命中**就定 level。
            #   实例：2019-12-19 的第一条是 via=has（本就是目录级硬证据），另一条是
            #   via=cover（evidence=bytes）⇒ 旧实现读第一条 ⇒ 整天被归成 cover-weak
            #   ⇒ 按“只摘 bytes-cover/dir-file”的口径被误判成“不摘”。
            #   现在：**只要有一条走覆盖**，level 就看那条的取证（字节⇒bytes-cover，只 meta⇒cover-weak）；
            #   一条覆盖都没有（全是 has/alt）才是 dir-file。sample 也改成那条覆盖记录，
            #   让人看见的就是“到底拿什么证明这一天”。
            if first_cover:
                _smp = first_cover
                _cv = _smp.get("cover") if isinstance(_smp.get("cover"), dict) else {}
                _ev = _cv.get("evidence") or _smp.get("evidence")
                _sc = _cv.get("scope") or _smp.get("scope")
                _lv = ("bytes-cover" if (_ev == "bytes" and _sc) else "cover-weak")
            else:
                _smp = first or {}
                _lv = "dir-file"
            detail[d] = {"n_idents": len(want), "via": sorted(vias), "level": _lv,
                         "sample": _smp}
        out.append(d)
    return out


def _rw4_split(acc_days: list, *, window_days: int, today: str, dom: str,
               ledger_mtime: float,
               changed_max: int = RW4_CHANGED_MAX) -> tuple[list, dict]:
    """把一条规则的 accepted 日子切成「本次核验」与「窗口外」两组（RW-4 窗口化）。

    窗口 = **最近 `window_days` 天** ∪ **变更日**。
    变更日 = 原始层该域日目录的 mtime **晚于账本文件 mtime**（= 记账之后被动过，
    有可能已经把缺口补上）⇒ 按 mtime 由新到旧最多取 `changed_max` 个
    （实测一次整批 touch（2026-11-18 22:31~23:10）会让 **4,056** 个日目录全部"变更"
    ⇒ 无上限就退化成全扫；超出的**显式计数** `changed_capped`，不静默丢）。

    窗口外的每一条都**必须能说清"为什么可以不核验"**（见返回的 `out`）：
      · `no_dir`    原始层没有该日目录 ⇒ 结构上不可能"已修复"（`_repaired_days` 同样先看目录在不在）；
      · `unchanged` 有目录，但 mtime 不晚于账本 ⇒ 自记账以来没被动过；
      · `capped`    是变更日，但超出本次核验上限（只报数）。
    三类的计数与**最早一天**都会进报表（`ledger_stale()` 的 `out_of_window`），
    再由 `main()` 写成一行 —— **不许静默跳过**。
    """
    from datetime import date as _D, timedelta as _TD

    days = [str(d) for d in acc_days]
    out = {"n": 0, "by_rule": {}, "earliest": "", "no_dir": 0, "unchanged": 0,
           "capped": 0, "sample": []}
    if not days:
        return [], out

    def _note(d: str) -> None:
        if not out["earliest"] or d < out["earliest"]:
            out["earliest"] = d
            if len(out["sample"]) < RW4_OUT_SAMPLE_MAX:
                out["sample"].append(d)

    win: set = set()
    if window_days > 0:
        try:
            base = _D.fromisoformat(today)
        except Exception:                 # noqa: BLE001  —— today 不可解析 ⇒ 退化为全扫（宁可慢）
            return days, out
        win = {(base - _TD(days=k)).isoformat() for k in range(window_days)}

    in_win: list = []
    changed: list = []                    # [(mtime, day)]
    for d in days:
        if d in win:
            in_win.append(d)
            continue
        try:
            mt = (RAW.RAW_ROOT / dom / d).stat().st_mtime
        except OSError:
            out["no_dir"] += 1
            _note(d)
            continue
        if ledger_mtime and mt > ledger_mtime:
            changed.append((mt, d))
        else:
            out["unchanged"] += 1
            _note(d)

    changed.sort(reverse=True)            # 最新被动的在前
    keep = [d for _, d in changed[:max(0, changed_max)]]
    dropped = [d for _, d in changed[max(0, changed_max):]]
    out["capped"] = len(dropped)
    for d in dropped:
        _note(d)
    out["n"] += out["no_dir"] + out["unchanged"] + out["capped"]
    return in_win + keep, out


def ledger_stale(ledger: dict, con=None, *, full: bool = False,
                 window_days: int | None = None, today: str | None = None,
                 ledger_mtime: float | None = None,
                 changed_max: int | None = None) -> dict:
    """**已接受缺口的陈旧条目**（B-03）：该缺口现在已经不需要了，条目却还在替它遮掩。

    "已修复"的判据（只读、可复算）：账本里登记的那一天，**原始层现在已有该规则自己那族
    的自然键文件**（或能证明覆盖它的邻日/期日字节）⇒ 补拉（或某次日更）已经把缺口填上了
    ⇒ 条目必须摘除。留着它的静态危害是**再基准化**：
    账本与 `init_date` 由 `--init-ledger` 一次性写入，只要有人重跑它、或把某条规则的
    `lake_since` 从 `@INIT` 换成更早的硬起点，这批条目立刻变成"已接受"豁免 ⇒
    **整段缺口静默消失，而判据还显示 RW-1 全绿**。

    🔴 2026-11-12（`DEF-20261112-07` ①）：判定从"该域目录里有任意 `.gz`"改成
    **按规则族逐标识比对**。旧口径下 `crypto.kline` 的文件能让 `crypto.funding` 的条目
    判成"已修复"，`--prune-ledger` 随即把它**永久删掉** —— 假绿直接变成不可逆的数据丢失。
    必须传 `con`（lake 连接）；没有它的时候族级条目进 `unverifiable`，**不判修复**。

    还检查**孤儿条目**（规则名已不在 `RULES` 里，改名/退役后残留），同样是遮掩源。

    ⚠️ 只报 WARN **不自动删**：`--prune-ledger` 才真摘（显式、留痕），因为"判据自己改状态"
    会让下一次跑看不出"这里刚刚变过"。

    🔴 2026-11-19（**窗口化，性能**，不是放口径）：默认只核验「最近 `RW4_WINDOW_DAYS` 天
    + 变更日（上限 `RW4_CHANGED_MAX`）」，见 `_rw4_split()`。理由见 `RW4_WINDOW_DAYS`
    的实测注释（全量 4,000+ 天 × 单日 ≈10~19s ⇒ 根本跑不完）。窗口外的条目
    **不静默跳过**：计数 + 最早一天 + 三类原因（`no_dir`/`unchanged`/`capped`）进
    `out_of_window`，`main()` 写成一行读数。全扫能力保留：`full=True`（`--full-ledger`）。
    """
    from datetime import date as _D

    if window_days is None:
        window_days = RW4_WINDOW_DAYS
    if changed_max is None:
        changed_max = RW4_CHANGED_MAX
    if today is None:
        today = _D.today().isoformat()
    if ledger_mtime is None:
        try:
            ledger_mtime = LEDGER.stat().st_mtime
        except OSError:
            ledger_mtime = 0.0
    out: dict = {"total": 0, "repaired": [], "repaired_n": 0, "repaired_shown": 0,
                 "repaired_truncated": False, "orphan": [], "by_rule": {},
                 "unverifiable": [], "unverifiable_n": 0, "proxy_rules": [],
                 "checked_days": 0, "dir_missing": 0, "via": {},
                 "full_ledger": bool(full), "window_days": int(window_days),
                 "window_checked": 0,
                 "out_of_window": {"n": 0, "by_rule": {}, "earliest": "",
                                   "no_dir": 0, "unchanged": 0, "capped": 0,
                                   "sample": [], "ledger_mtime": ledger_mtime}}
    known = {r["name"] for r in RULES.RULES}
    for name, v in (ledger.get("rules") or {}).items():
        acc = [str(x) for x in (v or {}).get("accepted", []) if x]
        if not acc:
            continue
        out["total"] += len(acc)
        rule = next((r for r in RULES.RULES if r["name"] == name), None)
        dom = (rule or {}).get("domain") or name.split(".")[0]
        if full:
            in_acc = acc
        else:
            in_acc, oow = _rw4_split(acc, window_days=window_days, today=today,
                                     dom=dom, ledger_mtime=ledger_mtime,
                                     changed_max=changed_max)
            if oow["n"]:
                o = out["out_of_window"]
                o["n"] += oow["n"]
                o["by_rule"][name] = oow["n"]
                o["no_dir"] += oow["no_dir"]
                o["unchanged"] += oow["unchanged"]
                o["capped"] += oow["capped"]
                if oow["earliest"] and (not o["earliest"]
                                        or oow["earliest"] < o["earliest"]):
                    o["earliest"] = oow["earliest"]
                for d in oow["sample"]:
                    if len(o["sample"]) < RW4_OUT_SAMPLE_MAX:
                        o["sample"].append(d)
        if not in_acc:
            if name not in known:
                out["orphan"].append(name)
            continue
        out["window_checked"] += len(in_acc)
        stats = {"unverifiable": out["unverifiable"],
                 "proxy_rules": out["proxy_rules"],
                 "checked_days": out["checked_days"],
                 "dir_missing": out["dir_missing"],
                 "via": out["via"]}
        days = _repaired_days(name, rule, dom, in_acc, con, stats)
        out["checked_days"] = stats["checked_days"]
        out["dir_missing"] = stats["dir_missing"]
        if days:
            out["by_rule"][name] = len(days)
            out["repaired_n"] += len(days)
            out["repaired"].extend({"rule": name, "date": d} for d in days)
        if name not in known:
            out["orphan"].append(name)
    out["unverifiable_n"] = len(out["unverifiable"])
    # 🔴 `DEF-20261112-07` ②：明细上限必须**显式标注**。旧实现硬截 20 条却不标，
    #    报表里 `repaired_n=62` 而列表只有 20 行 ⇒ 照报表核对必然漏掉。
    if len(out["repaired"]) > REPAIRED_LIST_MAX:
        out["repaired"] = out["repaired"][:REPAIRED_LIST_MAX]
        out["repaired_truncated"] = True
    out["repaired_shown"] = len(out["repaired"])
    # `DEF-20261112-14` ⑤：保留的代理判据必须**机器可查**地打标（`proxy=true`），
    # 判读行也会打「代理判据」；没有负例的代理判据不许进 GATES。
    out["proxy"] = bool(out["proxy_rules"])
    out["proxy_reason"] = (
        "部分规则族 `ident_lag` 无占位符 ⇒ 只能判「该日目录有任意 .gz」，"
        "不是该族自己的自然键字节" if out["proxy_rules"] else "")
    return out


def prune_apply_violations(before: dict, after: dict, *, ledger_name: str,
                           plan_name: str, ckpt_name: str) -> dict:
    """`--prune-ledger --apply` 的**越界自证**（纯函数，DEF-20261203-02）。

    🔴 为什么必须修（2026-12-06 实测）：旧实现把**改写**里除账本外的任何文件都算越界
    ⇒ `--apply` 每轮都会写 checkpoint（`_write_json(ckpt_path, …)`）与 `.plan.json`，
    还会轮转自己的 `.bak-<时间戳>`（`save_ledger` 保留 5 份、删最旧）⇒ **永远 rc=1**（假红），
    谁也验不了「只动台账」这条自证。

    ⇒ 可写面（与 `--apply` 语义一致，**不扩大**）：
        · 账本本身 `ledger_name`；
        · 账本备份轮转 `ledger_name.bak-YYYYMMDD-HHMMSS(-N)`（允许改写与删除 = 轮转）；
        · 计划 `plan_name`、断点 `ckpt_name`、`<ckpt stem>.plan.json`（允许新增/改写）；
      其余**新增/改写/删除**一律算越界并列进 `violations`（负例靠它变红）。
    """
    import re as _re
    _led = _re.escape(ledger_name)
    _write_ok = _re.compile(r"^(?:" + _led + r")"
                            r"|(?:" + _led + r"\.bak-\d{8}-\d{6}(?:-\d+)?)$"
                            r"|(?:" + _re.escape(plan_name) + r")"
                            r"|(?:" + _re.escape(ckpt_name) + r")"
                            r"|(?:" + _re.escape(PRUNE_CKPT.stem + ".plan.json") + r")$")
    _bak_ok = _re.compile(r"^(?:" + _led + r"\.bak-\d{8}-\d{6}(?:-\d+)?)$")
    added = sorted(k for k in after if k not in before)
    removed = sorted(k for k in before if k not in after)
    changed = sorted(k for k in before if k in after and before[k] != after[k])
    bad = ([f"新增 {x}" for x in added if not _write_ok.match(x)]
           + [f"删除 {x}" for x in removed if not _bak_ok.match(x)]
           + [f"改写 {x}" for x in changed if not _write_ok.match(x)])
    return {"ok": not bad, "added": added, "removed": removed, "changed": changed,
            "violations": bad}


def prune_ledger(ledger: dict, con=None, *, dry: bool = True,
                 rule: str | None = None, days: list[str] | None = None,
                 plan_path: Path | None = None,
                 ckpt_path: Path | None = None,
                 ledger_path: Path | None = None,
                 chunk_days: int = PRUNE_CHUNK_DAYS,
                 deadline: str = PRUNE_DEADLINE_HHMM,
                 now_fn=None) -> dict:
    """把**已修复**的陈旧条目从账本摘除（`--prune-ledger` 专用）。

    ⚠️ 判定与 `ledger_stale` **同源**（都调 `_repaired_days`），避免"报的是一批、
    删的是另一批"。

    🔴 `con is None` ⇒ **拒绝执行**（fail-closed）：族级判定必须查 lake 的期望自然键。
    没有连接就只剩"该域有任意 `.gz`"，正是 `DEF-20261112-07` 的根因。摘账本是**破坏性**
    操作（`accepted` 删了不会自己回来），宁可一条不摘，也不许按代理口径猜。

    🔴 2026-11-19（Lead 的四条硬约束，`m01692`）——**按条真核、先计划后执行**：
      · `dry=True`（默认）：**只核验、不写账本**，把"将要摘谁、凭据是什么"落
        `_prune_plan.json`（每条带 `via`/`cover`/`file` 取证），供人过目后
        `dry=False`（`--apply`）才真摘。**禁止抽样后批量删** —— 每一行都走过
        `_repaired_days()` 的同一条判定。
      · `rule=`：一次只处理一条规则（分批；`crypto.funding` 约 22 分钟、
        `crypto.kline` 约 11 小时 ⇒ 必须分批 + 断点续跑）。
      · 断点续跑：每核验 `chunk_days` 天落一次账本 + `_prune_checkpoint.json`
        （记该规则已核验到哪一天）；重跑时自动跳过已核验的，中断不会白干。
      · `deadline`（默认 `03:20`）：wall time 落入 `[03:20, 20:30)` 就**停手**
        （rawbackfill 03:30 要跑；白天会和 cryptobatch/门禁抢 IO），返回
        `stopped="forbidden_window"` 且已核验部分照常落盘，下次接着来。
      · `days=`（2026-11-29 新增，`--prune-day`）：**只核验这些日子** —— RW-4 每晚只报
        1~2 条窗口内的陈旧条目，全族扫（`crypto.kline` 约 11 小时）在 40 分钟静默窗口里
        永远做不完，于是判据报了却没人能修（b2 红 ⇒ b3 被跳过 5 晚）。给一个窄口径，
        走**同一条** `_repaired_days()` 判定，仍逐条取证、仍受禁跑窗口约束，只是不再
        重扫全族。**fail-closed**：请求的日子不在账本 `accepted` 里 ⇒ 整单拒绝（防拼错日期
        被误读成"已清干净"）。

    返回：`dry / rule / days / removed / removed_n / by_rule / plan(仅 dry) /
    plan_path / checkpoint / checked / skipped_done / stopped / finished`。
    """
    if con is None:
        return {"error": "prune-ledger 需要 lake 连接（族级判定）：拒绝按「该域有任意 .gz」的代理口径摘账本",
                "removed": {}, "removed_n": 0, "by_rule": {},
                "checked": 0, "skipped_done": 0, "dry": dry, "rule": rule,
                "stopped": "", "finished": False}
    from datetime import datetime as _dt

    # 🔴 2026-11-19 事故（计划被「预算」悄悄截断）：COVER_PROBE_BUDGET 是**进程级**的，
    #   而 main() 在 prune 之前已经跑过 RW-1/RW-4 —— 实测那一轮吃掉了 15,105 次覆盖取证，
    #   于是 prune 只剩 ~4.9k，凡是需要「新解析一份归档文件」的日子一律被当成「没修复」。
    #   20:30 那次因此只报了 711 天，而同一账本在**新进程里整段扫**是 1,726 天。
    #   ⇒ 这里给 prune 单独记账：预算一旦被打满，就显式标 stopped="probe_budget"、
    #     finished=False，并把人读/rc 都指成「计划不完整」，绝不让它静默降级。
    _pb0 = int(_PROBE_STAT.get("budget_hit", 0) or 0)

    if now_fn is None:
        now_fn = _dt.now
    plan_path = Path(plan_path) if plan_path else PRUNE_PLAN
    if ckpt_path:
        ckpt_path = Path(ckpt_path)
    else:
        # 🔴 dry 与 apply 必须用**两份**断点：dry 只是"看看要摘谁"，一旦把它核验过的
        #    日子记进 apply 的断点，随后真摘就会"全部跳过 ⇒ 一条不摘"（静默假成功）。
        ckpt_path = (PRUNE_CKPT if not dry
                     else PRUNE_CKPT.with_name(PRUNE_CKPT.stem + ".plan.json"))

    rules = ledger.get("rules") or {}
    names = [rule] if rule else list(rules.keys())
    unknown = [n for n in names if n not in rules]
    if unknown:
        return {"error": f"账本里没有这些规则：{unknown}（有：{list(rules)}）",
                "removed": {}, "removed_n": 0, "by_rule": {},
                "checked": 0, "skipped_done": 0, "dry": dry, "rule": rule,
                "stopped": "", "finished": False}

    # 🔴 2026-11-29：`days=` 的**日期白名单**必须先对着账本核一遍（fail-closed）。
    #   反例：把 `2025-10-8` 写成 `2025-10-08` ⇒ 全族扫不到 ⇒ removed_n=0 ⇒ 看起来
    #   "已经清干净了"，而真正那条还在账本里，下一晚 b2 照红。宁可整单拒绝。
    days_set = {str(x).strip() for x in (days or []) if str(x).strip()}
    if days_set:
        _bad_fmt = sorted(d for d in days_set
                          if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d))
        if _bad_fmt:
            return {"error": f"--prune-day 日期格式必须是 YYYY-MM-DD：{_bad_fmt}",
                    "removed": {}, "removed_n": 0, "by_rule": {},
                    "checked": 0, "skipped_done": 0, "dry": dry, "rule": rule,
                    "stopped": "", "finished": False}
        _acc_all: set = set()
        for _n in names:
            _acc_all |= {str(x) for x in ((rules.get(_n) or {}).get("accepted") or []) if x}
        _miss = sorted(days_set - _acc_all)
        if _miss:
            return {"error": f"--prune-day 有日子不在账本 accepted 里：{_miss}"
                             f"（当前范围 {names}；拼错日期不会静默变成 0 条）",
                    "removed": {}, "removed_n": 0, "by_rule": {},
                    "checked": 0, "skipped_done": 0, "dry": dry, "rule": rule,
                    "stopped": "", "finished": False}

    # 断点：只认同一批（同一条规则）的旧 checkpoint，别的批次一律不猜
    # 🔴 2026-11-19：断点必须**按规则分组**（`done_by_rule`）。首版用一个共享 set 记
    #   "已核验的日子"，结果 kline 核完把 3 个日期填进 set ⇒ funding 的同样日期被当
    #   "已核验"整批跳过（自检 ⑧c' 当场红：只摘到 kline、funding 一条不摘）。
    ck = {}
    try:
        if ckpt_path.exists():
            ck = json.loads(ckpt_path.read_text(encoding="utf-8"))
    except Exception:                                        # noqa: BLE001
        ck = {}
    done_map: dict[str, set] = {}
    if ck.get("rule") == rule:
        for _k, _v in (ck.get("done_by_rule") or {}).items():
            done_map[str(_k)] = {str(x) for x in (_v or [])}
        if not done_map and ck.get("done"):        # 兼容首版单规则格式
            done_map[str(ck.get("rule"))] = {str(x) for x in (ck.get("done") or [])}

    gone: dict[str, list] = {}
    held_map: dict[str, list] = {}
    plan: dict[str, dict] = {}
    checked = 0
    stopped = ""
    # 🔴 Lead 2026-11-19 要求（E1.3）：`--apply` **只许动台账**，一行数据都不许删。
    #   所以真摘前先给"台账所在目录"拍一张 (名字 → size) 指纹，跑完再拍一次并算差集；
    #   除账本本身 + `.bak-*` / 计划 / 断点这几类**由本函数自己写**的文件外，
    #   其它任何增删改都算越界 ⇒ 结果里 `apply_guard.ok=False`，主流程判红。
    _guard_dir = (Path(ledger_path) if ledger_path else LEDGER).parent
    _sig_before = _dir_sig(_guard_dir) if not dry else {}
    for name in names:
        v = rules.get(name) or {}
        acc = [str(x) for x in v.get("accepted", []) if x]
        dn = done_map.get(name, set())
        todo = [d for d in acc if d not in dn]
        if days_set:
            todo = [d for d in todo if d in days_set]
        if not todo:
            continue
        r = next((x for x in RULES.RULES if x["name"] == name), None)
        dom = (r or {}).get("domain") or name.split(".")[0]
        hit: list = []
        held: list = []            # 取证只到 .meta 档 ⇒ **不摘**（Lead m04043）
        detail: dict = {}
        for i in range(0, len(todo), max(1, int(chunk_days))):
            now = now_fn()
            if _in_forbidden_window(now.strftime("%H:%M"), deadline):
                stopped = "forbidden_window"
                break
            part = todo[i:i + max(1, int(chunk_days))]
            got = _repaired_days(name, r, dom, part, con, detail=detail)
            # 🔴 只把证据到字节/目录档的日子算“可摘”；cover-weak 记进 held，不动账本
            _ok = [d for d in got
                   if str((detail.get(d) or {}).get("level") or "") in PRUNE_MIN_LEVELS]
            held.extend(d for d in got if d not in set(_ok))
            got = _ok
            hit.extend(got)
            checked += len(part)
            dn |= set(part)
            done_map[name] = dn
            if not dry and got:
                # 真摘：就地改内存账本 → 原子落盘 → 记断点（中断可续）
                gs = set(got)
                v["accepted"] = [d for d in acc if d not in gs]
                v["n"] = len(v["accepted"])
                acc = list(v["accepted"])
                # 🔴 传 `ledger_path`：生产默认写真账本；自检必须传临时路径
                #    （2026-11-19 事故：自检没传 ⇒ 把 4,769 条真账本写成 184 B）。
                save_ledger(ledger, ledger_path)
            _write_json(ckpt_path, {"rule": rule,
                                    "done_by_rule": {k: sorted(x) for k, x in done_map.items()},
                                    "at": now.strftime("%Y-%m-%d %H:%M:%S"),
                                    "dry": dry})
            if stopped:
                break
        if held:
            held_map[name] = held
        if hit:
            gone[name] = hit
            _det = [{"date": d, **detail.get(d, {})} for d in sorted(hit)]
            _lv_cnt: dict = {}
            for _r in _det:
                _L = str(_r.get("level") or "")
                _lv_cnt[_L] = _lv_cnt.get(_L, 0) + 1
            plan[name] = {
                "n": len(hit), "earliest": min(hit), "last": max(hit),
                "by_via": _count_via(detail),
                "by_evidence": _count_evidence(_det),
                "by_level": _lv_cnt,          # 按**日**的证据档（apply 只认 bytes-cover/dir-file）
                "detail": _det,
            }
        if stopped:
            break

    _pb = int(_PROBE_STAT.get("budget_hit", 0) or 0) - _pb0
    if _pb > 0:
        stopped = stopped or "probe_budget"
    out = {"dry": dry, "rule": rule,
           "days": sorted(days_set),
           "removed": gone, "removed_n": sum(len(x) for x in gone.values()),
           "held": held_map, "held_n": sum(len(x) for x in held_map.values()),
           "min_levels": list(PRUNE_MIN_LEVELS),
           "by_rule": {k: len(x) for k, x in gone.items()},
           "checked": checked,
           "skipped_done": sum(len(x) for x in done_map.values()) - checked,
           "stopped": stopped,
           "finished": not stopped,
           "budget_hit": _pb,
           "checkpoint": str(ckpt_path)}
    if not dry:
        _sig_after = _dir_sig(_guard_dir)
        _led_name = Path(ledger_path).name if ledger_path else LEDGER.name
        _g = prune_apply_violations(_sig_before, _sig_after, ledger_name=_led_name,
                                    plan_name=Path(plan_path).name,
                                    ckpt_name=Path(ckpt_path).name)
        out["apply_guard"] = {
            "dir": str(_guard_dir), "ok": _g["ok"],
            "ledger": _led_name, "changed": _g["changed"],
            "added": _g["added"], "removed": _g["removed"], "violations": _g["violations"],
            "note": "`--apply` 只动台账：除账本/其 .bak 轮转/计划/断点外，该目录不许有增删改。",
        }
    if dry:
        _write_json(plan_path, {"at": when_iso(now_fn()), "dry": True, "rule": rule,
                                "days": sorted(days_set),
                                "total": sum(len(x) for x in gone.values()),
                                "by_rule": out["by_rule"],
                                "by_evidence": _sum_evidence(plan),
                                "plan": plan,
                                "note": "本文件只是**计划**；`--apply` 才动账本。"
                                        "每条都走过 _repaired_days() 同一条逐条判定。"
                                        "`by_evidence` 分档：`cover` = 邻日/期日归档文件的"
                                        "**字节**覆盖该日（带 evidence/scope）；"
                                        "`dir_file` = 当日目录里有该 ident 的正式文件或 alt 命名。"})
        out["plan"] = plan
        out["plan_path"] = str(plan_path)
        out["by_evidence"] = _sum_evidence(plan)
    return out


def _count_evidence(detail: list) -> dict:
    """把逐条取证分档：`cover`（他日归档字节覆盖，带 window 证明）/ `dir_file`（当日有文件）。

    口径（Lead 2026-11-19 定）：只有"同 ident 在别处有文件"**不算**证据，必须那份文件的
    时间窗真的覆盖该日 —— `_repaired_days()` 里 `ident_present()` 只有在 `cover_hit()` 返回
    `scope` 且 `evidence` 非空时才给 `via="cover"`，所以这里"有 cover 但缺 scope/evidence"
    会被单独记成 `cover_weak`，不许混进 `cover`。

    逐条另带 `level`（写进计划文件的 `detail[]`），供人一眼看证据强度：
    `bytes-cover`（邻日/期日**字节**覆盖该日）/ `cover-weak`（只有"别处有文件"）/ `dir-file`。
    """
    res = {"cover": 0, "dir_file": 0, "cover_weak": 0}
    for d in detail:
        vias = d.get("via") or []
        if not vias:
            continue
        if "cover" in vias:
            c = ((d.get("sample") or {}).get("cover") or {})
            if c.get("evidence") and c.get("scope"):
                res["cover"] += 1
            else:
                res["cover_weak"] += 1
        else:
            res["dir_file"] += 1
    return res


def _sum_evidence(plan: dict) -> dict:
    tot = {"cover": 0, "dir_file": 0, "cover_weak": 0}
    for node in (plan or {}).values():
        for k, v in (node.get("by_evidence") or {}).items():
            tot[k] = tot.get(k, 0) + int(v)
    return tot


def _dir_sig(d: Path) -> dict:
    """目录下的 `名字 → size` 指纹（只一层，不递归）—— `--apply` 越界检测用。"""
    out: dict = {}
    try:
        for p in sorted(Path(d).iterdir()):
            if p.is_file():
                try:
                    out[p.name] = p.stat().st_size
                except OSError:
                    out[p.name] = -1
    except OSError:
        pass
    return out


def _count_via(detail: dict) -> dict:
    """统计计划里"靠什么取到的证"（file/alt/cover 各自的条数）。"""
    res: dict = {}
    for d in detail.values():
        for k in (d.get("via") or []):
            res[k] = res.get(k, 0) + 1
    return res


def when_iso(dt) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _in_forbidden_window(hhmm: str, deadline: str = PRUNE_DEADLINE_HHMM,
                         resume: str = PRUNE_RESUME_HHMM) -> bool:
    """`hhmm` 落在禁跑窗口 `[deadline, resume)` 里吗（默认 03:20~20:30）。

    为什么禁：rawbackfill 03:30 起跑（b1 补拉最重）；白天是 cryptobatch / 门禁的工作时段。
    """
    try:
        return deadline <= hhmm < resume
    except Exception:                                        # noqa: BLE001
        return False


def rw4_verdict(stale: dict) -> tuple[list, list]:
    """把 RW-4 的**判红/告警文案**从 `main()` 里抽出来（纯函数，便于自检断言原文）。

    🔴 为什么要抽（2026-11-19）：窗口化之后，"窗口外的陈旧条目"只可能通过
    **这一行汇总告警**被人看见。若它留在 `main()` 内联，自检只能测
    `ledger_stale()` 的返回值、测不到"人被允许看见的那一行"——
    于是删掉/改坏这一行也不会变红（假绿）。

    返回 `(fails, warns)`：
      · `fails`：`repaired_n>0` ⇒ **判红**（已修复却没摘除的陈旧条目）；
      · `warns`：不可判定 / 代理判据 / 孤儿条目 / **窗口外汇总行**。

    判据口径与 2026-11-03（`DEF-20261103-04`）一致：陈旧条目是 FAIL 不是 WARN。
    """
    fails: list = []
    warns: list = []
    # RW-4 缺口账本：**陈旧条目**（已修复却没摘除）必须被点出（B-03）
    #
    # 🔴 2026-11-03（**DEF-20261103-04**，判据**变严**）：WARN ⇒ **FAIL**。
    #   起因：实测账本里 **131 条**日子"现在原始层已有文件"却仍挂着（crypto.kline 63 /
    #   crypto.funding 63 / ann.master 5），而它只报 WARN ⇒ WARN 不驱动任何流程 ⇒
    #   实测 4 个月没人摘。留着它的静态危害：**再基准化**（重跑 `--init-ledger` 或把
    #   `lake_since` 从 `@INIT` 换成硬起点）时这批条目立刻变成"已接受"豁免 ⇒ 整段缺口
    #   静默消失、RW-1 还显示全绿。摘除通道 = `--prune-ledger`（显式、留痕、只删"已有文件"的）。
    if stale.get("repaired_n"):
        fails.append(
            f"RW-4 缺口账本：{stale['repaired_n']} 条**已修复但没摘除**的陈旧条目"
            f"（总 {stale['total']} 条；判定 = **该规则族**的自然键字节已齐，含邻日/期日覆盖取证）"
            f"—— 留着的风险是「再基准化」时整段缺口静默消失"
            f"；按规则：{stale['by_rule']}"
            f"；例：{[(x['rule'], x['date']) for x in stale['repaired'][:3]]}"
            + ("；🔴 明细已截断（repaired_truncated=true）"
               if stale.get("repaired_truncated") else "")
            + "；摘除：`--prune-ledger`（本判据不自动删：判据自己改状态会让下次跑看不出这里刚变过）")
    if stale.get("unverifiable_n"):
        warns.append(
            f"RW-4 缺口账本：{stale['unverifiable_n']} 条**无法判定是否已修复**"
            f"（lake 该日取不到期望自然键 / 未给连接）—— fail-closed：**不算修复、也不摘**"
            f"；例：{stale['unverifiable'][:3]}")
    if stale.get("proxy_rules"):
        warns.append(
            f"RW-4 缺口账本：规则 {stale['proxy_rules']} 走**代理判据**（proxy=true："
            f"`ident_lag` 无占位符，只能判「该日目录有任意 .gz」，不是该族自己的自然键）"
            f"；族级直判已覆盖 {stale.get('checked_days', 0)} 天（有日目录的 accepted 日）")
    if stale.get("orphan"):
        warns.append(f"RW-4 缺口账本：{len(stale['orphan'])} 条**孤儿条目**"
                     f"（规则名已不在规则表里）：{stale['orphan'][:5]}")
    # 🔴 2026-11-19（窗口化的**配套**：不许静默跳过）。窗口外条目没被逐条核验 ⇒
    #    必须有一行读数说清「多少条、最早哪天、为什么可以不核验」，否则默认窗口
    #    会把「账本里还有没有陈旧条目」这个问题藏起来（等于用性能换假绿）。
    _oow = stale.get("out_of_window") or {}
    if not stale.get("full_ledger") and _oow.get("n"):
        warns.append(
            f"RW-4 缺口账本：另有 {_oow['n']} 条 accepted 条目**未在本次窗口内逐一核验**"
            f"（{stale.get('window_days')} 天窗口内核验 {stale.get('window_checked', 0)} 天；"
            f"最早未核验日 {_oow.get('earliest') or '—'}；按规则 {_oow.get('by_rule')}）"
            f"—— 其中：原始层无该日目录 **{_oow.get('no_dir', 0)}** 条（结构上不可能已修复）、"
            f"日目录 mtime 不晚于账本（自记账以来没动过）**{_oow.get('unchanged', 0)}** 条、"
            f"变更日超出本次上限 **{_oow.get('capped', 0)}** 条"
            f"（上限 `RW4_CHANGED_MAX`；实测一次整批 touch 会让 4,000+ 个日目录全算「变更」）"
            f"；**要逐条核验就跑 `--full-ledger`**（全扫，实测 4,000+ 天 × 单日 10~19s，"
            f"请分次/夜间跑）—— 本条不是「没问题」，是「本次窗口外没查」")
    return fails, warns


# ---------------------------------------------------------------- 自检


#: RW-5 的载体坐标（DEF-20261104-07②）：**同一实现、第二个载体** —— 不复制判据逻辑。
#: 为什么必须搬进来：那条判据原先只在 `池库体检.py` 一处（`csi_rebuild_inputs_check`）⇒
#: 池库体检因故没跑 / 被跳过，"csi 池的重建输入在原始层够不够"就**一条读数都没有**，
#: 而"原始层够不够重建"正是本域（RW-1~RW-4）的归属。两处**都判红、不是替代**
#: （池库体检里那条硬断言原样保留）。
def rebuild_inputs_check(raw_pool: Path | None = None,
                         meta_dir: Path | None = None) -> dict:
    """RW-5：csi 池重建输入（中证调样公告 详情/附件/锚点）必须在原始层有副本。

    返回 `{"errors": [...], "warnings": [...]}` 或 `{"error": "..."}`（判据没跑 = 不能算通过）。
    `raw_pool` / `meta_dir` 可注入（`--self-test` 的合成夹具用）。
    """
    try:
        from 池库体检 import csi_rebuild_inputs_check      # noqa: PLC0415  延迟导入（QUAL: 避免 import 期耦合）
        err, warn = csi_rebuild_inputs_check(raw_pool, meta_dir)
        return {"errors": list(err), "warnings": list(warn)}
    except Exception as e:                                 # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}


def rw5_verdict(rbi: dict) -> tuple[list[str], list[str]]:
    """RW-5 的**判读**（纯函数）：`{errors,warnings,error}` → `(fails, warns)`。

    单独抽成函数是为了让 `--self-test` 能覆盖**判读这一段**（缺陷单要求的是"判据能变红"，
    而不是"函数能算出 errors"）：删掉这里的 FAIL 映射 ⇒ 自检 ⑯ 立刻红。
    **判据没跑（`error`）也判红** —— 本仓口径：没跑不能算通过。
    """
    if rbi.get("error"):
        return [f"RW-5 重建输入未能执行：{rbi['error']} —— 判据没跑就不能算通过"], []
    fails = [f"RW-5 重建输入：{e}" for e in (rbi.get("errors") or [])]
    warns = [f"RW-5 重建输入：{w}" for w in (rbi.get("warnings") or [])]
    return fails, warns


def _self_test_domains() -> list[str]:
    """自检要"逐域补一天"的域集合 —— **从规则表推导**，不硬编码。

    🔴 为什么要有这个函数（2026-10-13 接续轮）：原自检只写 crypto/ann/rep 三个域，
    而断言遍历 `RULES.RULES` **全表** ⇒ 规则表每登记一个新日频域（先 `eastmoney.*`、
    后 `fut.*`）这两项就**恒 FAIL** —— 是"自检前提与实现漂移"，不是实现缺陷。
    推导式写法让"以后再加域"自动跟上：漏写某个域 ⇒ 下面"每条规则缺口恰降 1"立刻红。
    `period_keyed`（`pool.rules`，按报告期不按日）与无 key 的规则跳过。
    """
    doms: list[str] = []
    for r in RULES.RULES:
        if r.get("period_keyed") or not r.get("key"):
            continue
        if r["domain"] not in doms:
            doms.append(r["domain"])
    return doms


def _self_test_fixture_days() -> tuple[str, str]:
    """自检夹具的两个「缺口日」—— 必须**同时落在每条规则的承诺起点之后**。

    🔴 2026-10-18 修（回归由自检自己抓到）：原先硬编码 `2026-10-11/12`。新增的
    `idx.day` 规则把 `lake_since` 定在接入日之后（`2026-10-19`，因为源侧不提供
    "历史某天的窗口快照"，接入前的日子物理不可再生）⇒ 夹具日 < since ⇒ 该规则
    缺口**恒 0** ⇒ "每条规则恰降 1" 判它 FAIL。
    ⇒ 夹具日改成**从规则表推导**（取所有非 `@INIT` 的 `lake_since` 的最大值，再往后两天）。
    `@INIT` 规则的起点 = 账本 `init_date`，而自检把 `init_date` 设成夹具首日 ⇒ 天然满足。
    """
    from datetime import date as _date, timedelta as _timedelta
    starts: list[str] = []
    for r in RULES.RULES:
        s = r.get("lake_since")
        if isinstance(s, str) and s and s != "@INIT":
            starts.append(s)
    base = _date.fromisoformat(max(starts)) if starts else _date(2026, 10, 11)
    d0 = base + _timedelta(days=1)
    return d0.isoformat(), (d0 + _timedelta(days=1)).isoformat()


def _self_test_derived(tmp: Path, d0: str) -> bool:
    """自检 ㉓：「派生单元」证据（A 方案，2026-11-19 老板批）。

    四条**各自都能变红**：a) 派生单元缺一只标的 metrics ⇒ 点名 `<SYM>.metrics`；
    a2) 补齐 ⇒ 转绿；b) 抹掉 `derived_from` ⇒ 退回原口径 ⇒ 红；
    c) 删掉规则 `derived_evidence` 登记 ⇒ 同一现场红；
    d) `covered_symbols` 缺失 ⇒ fail-closed 红。
    """
    import json as _json23
    import 原始层质检 as _me

    class _FakeCon:
        pass

    ok = True
    # ㉓ 「派生单元」证据（A 方案，2026-11-19 老板批）—— 四条，**每条都能变红**：
    #   a) 派生单元删掉一只标的的 metrics 档 ⇒ 判红并**点名** `<SYM>.metrics`；
    #   b) sidecar 的 `derived_from` 被抹掉 ⇒ 退回**原口径** ⇒ 判红（普通单元不给宽容）；
    #   c) 把规则里的 `derived_evidence` 登记删掉 ⇒ a 的现场变红
    #      （= 登记是唯一开关；登记删了自检还绿，就等于"放宽没人拦"）；
    #   d) `covered_symbols` 缺失 ⇒ **fail-closed** 判红（不许当 0 放过）。
    try:
        import json as _json23
        _d23 = d0
        _r23 = {"name": "tst.derived", "domain": "crypto", "key": "crypto",
                "table": "open_interest", "date_col": "ts", "lake_since": None,
                "id_col": "symbol", "ident_lag": "{symbol}.open_interest",
                "derived_evidence": "metrics", "cover_semantics": False,
                "spec": "夹具：派生单元（证据 = 当日 <SYM>.metrics）"}
        _saved_rules23 = list(_me.RULES.RULES)
        _saved_fact23 = _me.FACT_ROOT
        _saved_kv23 = _me._kv_rows_of_rule_day
        _saved_fl23 = _me._derived_flags_of_day
        _saved_ld23 = _me.lake_days
        _fact23 = tmp / "_fact23"
        _mdir23 = _fact23 / "crypto" / "open_interest" / str(_d23)[:7]
        _mdir23.mkdir(parents=True, exist_ok=True)
        _mpath23 = _mdir23 / f"{_d23}_meta.json"
        _rawday23 = RAW.RAW_ROOT / "crypto" / _d23
        _rawday23.mkdir(parents=True, exist_ok=True)
        (_rawday23 / "AAA.metrics.gz").write_bytes(b"x")
        _me._DIR_CACHE.clear(); _me._COVER_CACHE.clear()

        def _meta23(**over):
            doc = {"derived_from": "metrics_5m", "period": "5m",
                   "covered_symbols": 2, "rows": 2}
            doc.update(over)
            doc = {k: v for k, v in doc.items() if v is not None}
            _mpath23.write_text(_json23.dumps(doc), encoding="utf-8")
            _me._META_CACHE.clear()

        def _run23(rule) -> dict:
            _me.RULES.RULES[:] = [rule]
            _me._kv_rows_of_rule_day = (lambda con, rl, day:
                                        [{"symbol": "AAA", "date": day},
                                         {"symbol": "BBB", "date": day}])
            _me._derived_flags_of_day = (lambda con, rl, day:
                                         {("AAA",): True, ("BBB",): True})
            _me.lake_days = lambda *a, **k: [_d23]
            _me._DIR_CACHE.clear(); _me._COVER_CACHE.clear()
            return _me.check_rw1(_FakeCon(),
                                 {"init_date": _d23, "rules": {}})["tst.derived"]

        try:
            _me.FACT_ROOT = _fact23
            globals()["FACT_ROOT"] = _fact23
            # a) 派生单元少一只标的的 metrics
            #    （covered_symbols 要跟着当日档数走：少一只时填 1，否则
            #     "档数 < covered_symbols" 会先撞单元级 fail-closed，测不到标识级）
            _meta23(covered_symbols=1)
            _va = _run23(_r23)
            _ga = (_va["missing_detail_total"] == 1
                   and _va["missing_detail"][0]["ident"] == "BBB.metrics"
                   and _va["derived_ok_idents"] == 1)
            print(f"  ㉓a 派生单元缺 1 只标的 metrics ⇒ 判红并点名 "
                  f"{[m.get('ident') for m in _va['missing_detail']]}"
                  f"（已用 metrics 证明 {_va['derived_ok_idents']} 条）：",
                  "OK" if _ga else "FAIL（没点名 BBB.metrics / 或条数不对）")
            ok &= bool(_ga)
            # a2) 补齐 ⇒ 转绿（口径不是"一律判红"）
            (_rawday23 / "BBB.metrics.gz").write_bytes(b"x")
            _me._DIR_CACHE.clear(); _me._COVER_CACHE.clear()
            _meta23(covered_symbols=2)
            _va2 = _run23(_r23)
            _ga2 = (_va2["missing_detail_total"] == 0
                    and _va2["derived_ok_idents"] == 2)
            print(f"  ㉓a2 补齐 metrics ⇒ 转绿（{_va2['derived_ok_idents']} 条靠 metrics）：",
                  "OK" if _ga2 else "FAIL（补齐后仍判缺 = 判据不认 metrics）")
            ok &= bool(_ga2)
            # b) 抹掉 derived_from ⇒ 退回原口径 ⇒ 红（不许给普通单元宽容）
            _meta23(derived_from=None)
            _vb = _run23(_r23)
            _gb = (_vb["missing_detail_total"] == 2
                   and _vb["derived_ok_idents"] == 0
                   and all(str(m.get("ident", "")).endswith(".open_interest")
                           for m in _vb["missing_detail"]))
            print(f"  ㉓b 抹掉 derived_from ⇒ 退回原口径判红 "
                  f"{[m.get('ident') for m in _vb['missing_detail']]}：",
                  "OK" if _gb else "FAIL（普通单元被顺手放过了）")
            ok &= bool(_gb)
            # c) 删掉规则登记 ⇒ a 的现场必须变红（登记是唯一开关）
            _r23_noreg = {k: v for k, v in _r23.items() if k != "derived_evidence"}
            _vc = _run23(_r23_noreg)
            _gc = (_vc["missing_detail_total"] == 2
                   and _vc["derived_ok_idents"] == 0)
            print(f"  ㉓c 删掉 derived_evidence 登记 ⇒ 同一现场变红"
                  f"（{_vc['missing_detail_total']} 条）：",
                  "OK" if _gc else "FAIL（登记删了还绿 = 放宽没人拦）")
            ok &= bool(_gc)
            # d) covered_symbols 缺失 ⇒ fail-closed
            _meta23(covered_symbols=None)
            _vd = _run23(_r23)
            _gd = (_vd["derived_meta_error_total"] >= 1
                   and _vd["missing_detail_total"] >= 1)
            print(f"  ㉓d covered_symbols 缺失 ⇒ fail-closed 判红 "
                  f"{_vd['derived_meta_error_total']} 天（原文 "
                  f"{(_vd['derived_meta_errors'] or [{}])[0].get('why', '')[:60]}）：",
                  "OK" if _gd else "FAIL（元数据不自证却放过）")
            ok &= bool(_gd)
            # e) 派生薄日（档数 < covered）⇒ **不判红**，但必须记进读数 + 打一行 WARN
            #    （Lead m03625：不许只躺在 `--json` 里）。这一条同时防"薄日被静默当绿"。
            _meta23(covered_symbols=3)
            _ve = _run23(_r23)
            _warns23 = derived_thin_warns({"tst.derived": _ve})
            _ge = (_ve["missing_detail_total"] == 0
                   and _ve["derived_thin_total"] == 1
                   and len(_warns23) == 1
                   and "派生薄日 1 天" in _warns23[0]
                   and "(2026-" not in _warns23[0][:0]      # 占位：不依赖具体日期格式
                   and str(_ve["derived_thin_days"][0].get("covered_symbols")) == "3"
                   and str(_ve["derived_thin_days"][0].get("n_metrics")) == "2")
            print(f"  ㉓e 派生薄日（档数 2 < covered 3）⇒ 不判红但记读数+WARN："
                  f"thin={_ve['derived_thin_total']} 缺={_ve['missing_detail_total']} "
                  f"warn={_warns23[:1]}：",
                  "OK" if _ge else "FAIL（薄日没记录/没 WARN/或把它判红了）")
            ok &= bool(_ge)
        finally:
            _me.RULES.RULES[:] = _saved_rules23
            _me.FACT_ROOT = _saved_fact23
            globals()["FACT_ROOT"] = _saved_fact23
            _me._kv_rows_of_rule_day = _saved_kv23
            _me._derived_flags_of_day = _saved_fl23
            _me.lake_days = _saved_ld23
            _me._META_CACHE.clear()
            _me._DIR_CACHE.clear(); _me._COVER_CACHE.clear()
    except Exception as _e23:                                # noqa: BLE001
        print(f"  ㉓ 派生单元证据：FAIL（异常 {type(_e23).__name__}: {_e23}）")
        ok = False
    return ok


def _self_test() -> int:
    """负例自证：构造一个"lake 有、原始层没有"的日子 ⇒ RW-1 必红。"""
    ok = True
    tmp = Path(tempfile.mkdtemp(prefix="rawqc_"))
    saved_root = RAW.RAW_ROOT
    # 🔴 2026-11-19：自检必须把**缺口账本的落点**也换进临时目录。
    #    事故：`prune_ledger(dry=False)` 内部 `save_ledger(ledger)` 写的是 `LEDGER`
    #    （生产 `_state\原始层\已接受缺口.json`）⇒ 夹具账本把 4,769 条真账本写成 184 B。
    #    这里双保险：①本函数把 `LEDGER` 指到 tmp（下面 finally 还原）；
    #    ②`save_ledger()` 对"生产路径 + 无 init_date 的文档"直接抛错。
    saved_ledger = LEDGER
    try:
        RAW.RAW_ROOT = tmp
        globals()["LEDGER"] = tmp / "_state" / "原始层" / "已接受缺口.json"

        class _FakeCon:
            pass

        # 造一个假规则 + 假 lake_days：绕过 lake，只验"缺口检测"这段逻辑
        import 原始层质检 as _me

        # ⚠️ 打桩必须打在 **`_me` 那一份**上：本文件脚本运行时执行体是 `__main__`，
        #    而 `save_ledger`/`prune_ledger` 都来自 `import 原始层质检 as _me` 的模块对象
        #    ⇒ 只改 `globals()["LEDGER"]` 对它们**无效**（2026-11-19 实测：正因如此
        #    自检把夹具账本写进了生产账本）。两份一起改。
        _saved_me_ledger = _me.LEDGER
        _me.LEDGER = tmp / "_state" / "原始层" / "已接受缺口.json"
        globals()["LEDGER"] = _me.LEDGER

        # 🔴 2026-10-18 修：夹具日**不能硬编码**。新增规则 `idx.day` 的
        #    `lake_since=2026-10-19`（接入日之后才承诺覆盖）会让它的缺口恒 0 ⇒
        #    原先硬编码的 10-11/10-12 落在 since 之前 ⇒ "每条规则恰降 1" 假 FAIL。
        #    判据的**承诺起点是规则的一部分**，夹具必须跟上；否则每加一条"未来起点"
        #    的规则都要改自检，而那正是"判据静默腐烂"的入口。
        d0, d1 = _self_test_fixture_days()

        # ⚠️ `**_kw`：`check_rw1` 会带 `id_where=` 调用（2026-11-18 加，`crypto.mark_price`
        #    的行子集）。打桩函数**必须**收得下它，否则 TypeError 被吞 ⇒ 自检静默变形。
        def fake_lake_days(con, key, table, date_col, since=None, **_kw):
            return [d0, d1]

        real = _me.lake_days
        # ⑲a 用的**真函数**必须在这里抓：本函数内部多处打桩，到 ⑲ 执行时
        # `_me.lake_days` / `_me.lake_idents_of_day` 可能仍是某段的桩
        # （实测：⑱e 之后 `_me.lake_days` 还是 `fake_lake_days`，⑲a 因此拿到假日子）。
        # ⑲a 要验的是**实现**，不是打桩状态 ⇒ 用入口处捕获的引用调用。
        _real_lake_probe = (_me.lake_days, _me.lake_idents_of_day, _me.lake_pairs_of_day)
        _me.lake_days = fake_lake_days
        try:
            ledger = {"init_date": d0, "rules": {}}
            r0 = _me.check_rw1(_FakeCon(), ledger)
            n_missing = sum(v.get("missing_days", 0) for v in r0.values())
            print(f"  ① 无原始层文件时 detected 缺口 {n_missing} 个：",
                  "OK" if n_missing > 0 else "FAIL（判据没红！）")
            ok &= n_missing > 0

            # 补齐 10-12（只补一天）⇒ 缺口应只剩 10-11
            # 🔴 **逐域补**（2026-10-13 修）：域集合从规则表推导，漏一个域下面立刻红。
            doms = _self_test_domains()
            for _dom in doms:
                RAW.write(_dom, d1, f"selftest.{_dom}", b'[["selftest"]]')
            r1 = _me.check_rw1(_FakeCon(), ledger)
            detail = {k: v.get("missing_days") for k, v in r1.items()}
            print(f"  ② 补一天后各规则仍缺的天数：{detail}")
            # 断言升级：**每条规则恰降 1**（原写法是"每规则都 <2"，对"规则表多一个域"不敏感
            # —— 没被补到的域停在 2 也照样 <2 之外……实测原写法正是因此假 FAIL/漏判并存）。
            worse = []
            for k, v in r1.items():
                if "error" in v or v.get("period_keyed"):
                    continue
                want = (r0.get(k) or {}).get("missing_days", 0) - 1
                if v.get("missing_days", 0) != want:
                    worse.append(f"{k}: 期望 {want}，实得 {v.get('missing_days')}")
            print(f"     补过的那天不再算缺口（{len(doms)} 个域，每条规则恰降 1）：",
                  "OK" if not worse else "FAIL（没被补到的域会停住不动）")
            for w in worse:
                print("       ✗", w)
            ok &= not worse

            # 把剩下的登记进账本 ⇒ 应变成"不判红"
            r2 = _me.check_rw1(_FakeCon(), {"init_date": d0, "rules": {
                k: {"accepted": [d0], "n": 1} for k in r1}})
            zero = all(v.get("missing_days", 1) == 0 for v in r2.values() if "error" not in v)
            print("  ③ 账本登记后不再判红：", "OK" if zero else "FAIL")
            ok &= zero

            # 篡改一个文件 ⇒ RW-2 必红
            p = next(iter(RAW.iter_stored("crypto")))[2]
            import gzip as _gz
            p.write_bytes(_gz.compress(b'[["TAMPERED"]]'))
            v = _me.check_rw2(sample_n=5)
            bad = [b for d in v.values() for b in d["bad"]]
            print(f"  ④ 篡改后 RW-2 报 {len(bad)} 条：", "OK" if bad else "FAIL（没红！）")
            ok &= bool(bad)

            # ⑤ **细判独立触发**（B-01 的回归）：日目录**在**、只缺部分 ident ⇒ 必红。
            #    修前：细判嵌在 `real_missing`（整日缺）里 ⇒ 这种情况**永不检查** ⇒
            #    `missing_detail_total` 恒 0、判据全绿（fut 实测 12 处就是这样漏掉的）。
            #    负例化身：把 ⑤ 的候选日改回 `real_missing` ⇒ 本项立刻 FAIL。
            fake_ids = {d1: ["AAA", "BBB"]}

            def fake_idents(con, key, table, date_col, day, id_col, **_kw):
                return fake_ids.get(day, [])

            def fake_pairs(con, key, table, date_col, day, cols, **_kw):
                # 多列细判（`id_cols`，如 crypto.kline 的 symbol+freq）也要被这条负例覆盖 ——
                # 只 fake 单列版会让"逐档对账"那段**结构上跑不到**（正是 B-01 那类失明）。
                return [tuple([x] + ["9900"] * (len(cols) - 1))
                        for x in fake_ids.get(day, [])]

            real_ids = _me.lake_idents_of_day
            real_pairs = _me.lake_pairs_of_day
            _me.lake_idents_of_day = fake_idents
            _me.lake_pairs_of_day = fake_pairs
            try:
                r3 = _me.check_rw1(_FakeCon(), ledger)
                n_detail = sum(v.get("missing_detail_total", 0) for v in r3.values())
                n_day = sum(v.get("missing_days", 0) for v in r3.values())
                # 关键断言：**日级不红（目录在）而细判红** —— 这正是修前看不见的那类缺口。
                det_days = {x["date"] for v in r3.values() for x in v.get("missing_detail", [])}
                print(f"  ⑤ 日目录在、缺部分 ident ⇒ 细判报 {n_detail} 条"
                      f"（日级仍 {n_day} 天/候选日 {sorted(det_days)}）：",
                      "OK" if (n_detail > 0 and d1 in det_days) else "FAIL（细判没红/没独立触发！）")
                ok &= bool(n_detail > 0 and d1 in det_days)

                # 把那两个 ident 按**规则自己的模板**补齐 ⇒ 细判必须转绿（而日级缺口不变）
                for _r in RULES.RULES:
                    tpl = _r.get("ident_lag") or ""
                    if _r.get("period_keyed") or not _r.get("key") or "{" not in tpl:
                        continue
                    cols = list(_r.get("id_cols") or [_r.get("id_col") or "symbol"])
                    for _i in ("AAA", "BBB"):
                        kv = {c: "9900" for c in cols}      # 非日派生列（如 freq）给个占位值
                        kv[cols[0]] = _i
                        kv.update({"ann_date": d1, "pub_date": d1, "date": d1})
                        ident = tpl.format(**kv).replace("*", "9900")
                        RAW.write(_r["domain"], d1, ident, b'[["selftest"]]')
                        # 🔴 2026-11-19（A 方案）：登记了 `derived_evidence="metrics"` 的规则，
                        #    派生单元的证据是**当日 `<SYM>.metrics`**，不是 `<SYM>.open_interest`。
                        #    这里同步把 metrics 档补上 —— 否则 ⑥ 会拿"旧证据口径"要求新判据，
                        #    假红成"补齐了还报缺"。缺了这只 metrics 的场景由 ㉓a 专门覆盖。
                        if _r.get("derived_evidence") == "metrics":
                            RAW.write(_r["domain"], d1, f"{_i}.metrics", b"[[]]")
                r4 = _me.check_rw1(_FakeCon(), ledger)
                n_detail4 = sum(v.get("missing_detail_total", 0) for v in r4.values())
                print(f"  ⑥ 按模板补齐后细判转绿（{n_detail4} 条）：",
                      "OK" if n_detail4 == 0 else "FAIL（补齐了还报缺 ⇒ 模板/匹配口径不一致）")
                ok &= (n_detail4 == 0)
            finally:
                _me.lake_idents_of_day = real_ids
                _me.lake_pairs_of_day = real_pairs

            # ⑦ 日期归一化**按列类型**（B-01 的第二层盲区）：TIMESTAMP 列必须先去时间部分。
            #    负例化身：把 `_day_expr` 改回"按列名猜"（trade_time 不在名单里）⇒ 本项 FAIL。
            tcon = duckdb.connect()
            tcon.execute("create table t(ts TIMESTAMP, d DATE, s VARCHAR)")
            tcon.execute("insert into t values "
                         "(TIMESTAMP '2026-10-16 15:00:00', DATE '2026-10-16', '20261016')")
            got = {}
            for _c, _t in (("ts", "TIMESTAMP"), ("d", "DATE"), ("s", "VARCHAR")):
                raw = tcon.execute(f'select {_me._day_expr(_t, _c)} from t').fetchone()[0]
                got[_c] = _me._norm_day(raw)
            tcon.close()
            same = all(v == "2026-10-16" for v in got.values())
            print(f"  ⑦ 三种列类型都归一成同一天（{got}）：",
                  "OK" if same else "FAIL（TIMESTAMP 会带出时间部分 ⇒ 判据空转）")
            ok &= same

            # ⑧ 缺口账本**陈旧条目**（B-03 + `DEF-20261112-07`/`-14` P1）：判定必须**按规则族
            #    逐标识**，不许再"该域目录里有任意 `.gz`"就算修复。六组一起钉：
            #      ⑧a 只有 kline 族文件 ⇒ funding 的条目**不许**判"已修复"（旧口径判成已修复）；
            #      ⑧b 反向：只有 funding 文件 ⇒ kline 条目**不许**判已修复；
            #      ⑧c 两族都齐 ⇒ 判已修复、`prune_ledger` **只摘这一天**（其余留）；
            #      ⑧d 没有 lake 连接 ⇒ `prune_ledger` **拒绝执行**（摘账本不可回滚，fail-closed）；
            #      ⑧e 明细超上限 ⇒ `repaired_n` 保留全量 + `repaired_truncated=true`（不再自相矛盾）；
            #      ⑧f 无 `ident_lag` 占位的规则只能走**代理判据** ⇒ 记入 `proxy_rules`（proxy=true）。
            real_ids2, real_pairs2 = _me.lake_idents_of_day, _me.lake_pairs_of_day
            saved_max = _me.REPAIRED_LIST_MAX
            try:
                dA, dB, dC = "2026-01-06", "2026-01-07", "2026-01-08"
                _fak = {dA: ["AAA"], dB: ["AAA"], dC: ["AAA"]}
                _me.lake_idents_of_day = (
                    lambda con, key, table, date_col, day, id_col, **_kw:
                    list(_fak.get(day, [])))
                _me.lake_pairs_of_day = (
                    lambda con, key, table, date_col, day, cols, **_kw:
                    [(s, "9900") for s in _fak.get(day, [])])
                _kl = "{symbol}.klines.{freq}".format(symbol="AAA", freq="9900")
                RAW.write("crypto", dA, _kl, b'[["x"]]')          # 只有 kline 族
                RAW.write("crypto", dB, "AAA.funding", b'[["x"]]')  # 只有 funding 族
                RAW.write("crypto", dC, _kl, b'[["x"]]')          # 两族都齐
                RAW.write("crypto", dC, "AAA.funding", b'[["x"]]')
                _me._DIR_CACHE.clear()
                _me._COVER_CACHE.clear()
                _me._RAWDAYS_CACHE.clear()
                _rules8 = {"rules": {"crypto.kline": {"accepted": [dA, dB, dC], "n": 3},
                                     "crypto.funding": {"accepted": [dA, dB, dC], "n": 3},
                                     "fut.contract": {"accepted": ["2026-01-09"], "n": 1}}}
                # ⚠️ 2026-11-19：`ledger_stale` 默认窗口化（最近 30 天 + 变更日），
                #    而 ⑧ 用的夹具日是 2026-01-06~01-12 ⇒ 必须显式 `full=True` 才逐条核验。
                st8 = _me.ledger_stale(_rules8, _FakeCon(), full=True)
                _rep = {(x["rule"], x["date"]) for x in st8["repaired"]}
                g_a = ("crypto.funding", dA) not in _rep
                g_b = ("crypto.kline", dB) not in _rep
                g_c = {("crypto.kline", dC), ("crypto.funding", dC)} <= _rep
                g_f = st8.get("proxy_rules") == ["fut.contract"]
                print(f"  ⑧a 只有 kline 文件时 funding 不算修复（repaired={sorted(_rep)}"
                      f"；checked={st8.get('checked_days')} dir_missing={st8.get('dir_missing')}"
                      f" unver={st8.get('unverifiable_n')} by_rule={st8.get('by_rule')}）：",
                      "OK" if g_a else "FAIL（退回域级任意 .gz 口径就会变绿）")
                print("  ⑧b 反向（只有 funding 文件时 kline 不算修复）：",
                      "OK" if g_b else "FAIL")
                print("  ⑧c 两族都齐才判修复：", "OK" if g_c else "FAIL")
                print("  ⑧f 无占位符规则标记为代理判据：", "OK" if g_f else "FAIL")
                ok &= bool(g_a and g_b and g_c and g_f)
                # 🔴 2026-11-19：`prune_ledger()` 默认 **dry**（只出计划）且受
                #   「03:20~20:30 禁跑窗口」约束 ⇒ 自检必须①显式 `dry=False`（测真摘）
                #   ②把 `now_fn` 钉在 21:00（窗口外）③计划/断点写进临时目录，
                #   否则会读到生产断点文件、在白天直接停手（首版就踩了这个）。
                from datetime import datetime as _dt8
                _now8 = (lambda: _dt8(2026, 1, 6, 21, 0, 0))
                _ck8 = RAW.RAW_ROOT / "_ck8.json"
                _pl8 = RAW.RAW_ROOT / "_plan8.json"
                # 🔴 `ledger_path` 必须传临时路径：不传就会写**生产**账本
                #   （2026-11-19 事故：4,769 条 → 184 B，已从快照恢复）。
                _led8p = RAW.RAW_ROOT / "_led8.json"
                _led8 = {"init_date": "2026-01-01", "rules": {
                    "crypto.kline": {"accepted": [dA, dB, dC], "n": 3},
                    "crypto.funding": {"accepted": [dA, dB, dC], "n": 3}}}
                # 事故回归的**判据本体**：跑 prune 前后，生产账本的 (size, mtime) 不许变；
                # 🔴 2026-11-19 10:32 追加：**生产计划文件**同样不许变（`plan_path` 忘了传
                #   ⇒ 每跑一次自检就往 `_state\原始层\_prune_plan.json` 里丢 236 B 计划）。
                def _prod_sig8():
                    out = []
                    for _p8 in (_me.LEDGER, _me.PRUNE_PLAN):
                        try:
                            _s = _p8.stat()
                            out.append((_s.st_size, _s.st_mtime))
                        except OSError:
                            out.append(None)
                    return tuple(out)
                _sig_before8 = _prod_sig8()
                pr8 = _me.prune_ledger(_led8, _FakeCon(), dry=False, now_fn=_now8,
                                       ckpt_path=_ck8, plan_path=_pl8,
                                       ledger_path=_led8p)
                _sig_after8 = _prod_sig8()
                g_8c = (pr8["removed_n"] == 4
                        and pr8["removed"].get("crypto.kline") == [dA, dC]
                        and pr8["removed"].get("crypto.funding") == [dB, dC]
                        # 事故回归：落盘必须落到**临时**账本，生产账本一个字节都不许动
                        and _led8p.exists()
                        and _sig_before8 == _sig_after8)
                print(f"  ⑧c' 只摘各自族真补齐的天（{pr8['removed']}）：",
                      "OK" if g_8c else "FAIL")
                ok &= bool(g_8c)
                # ⑧d 无连接 ⇒ 拒绝摘（fail-closed）；账本一个字节都不许变
                _led_nc = {"rules": {"crypto.funding": {"accepted": [dA], "n": 1}}}
                pr_nc = _me.prune_ledger(_led_nc, None)
                g_d = (bool(pr_nc.get("error")) and pr_nc["removed_n"] == 0
                       and _led_nc["rules"]["crypto.funding"]["accepted"] == [dA])
                print("  ⑧d 无 lake 连接时拒绝摘账本：", "OK" if g_d else "FAIL")
                ok &= bool(g_d)
                # ⑧e 明细上限：`repaired_n` 报全量，列表截断必须**显式标注**
                _fak.update({"2026-01-10": ["AAA"], "2026-01-11": ["AAA"],
                             "2026-01-12": ["AAA"]})
                for _d in ("2026-01-10", "2026-01-11", "2026-01-12"):
                    RAW.write("crypto", _d, "AAA.funding", b'[["x"]]')
                _me._DIR_CACHE.clear(); _me._COVER_CACHE.clear()
                _me.REPAIRED_LIST_MAX = 2
                st_e = _me.ledger_stale({"rules": {"crypto.funding": {
                    "accepted": ["2026-01-10", "2026-01-11", "2026-01-12"], "n": 3}}},
                    _FakeCon(), full=True)
                g_e = (st_e["repaired_n"] == 3 and len(st_e["repaired"]) == 2
                       and st_e["repaired_truncated"] is True)
                print(f"  ⑧e 截断时显式标注（n={st_e['repaired_n']} / "
                      f"shown={len(st_e['repaired'])} / truncated={st_e['repaired_truncated']}）：",
                      "OK" if g_e else "FAIL")
                ok &= bool(g_e)
            finally:
                _me.lake_idents_of_day = real_ids2
                _me.lake_pairs_of_day = real_pairs2
                _me.REPAIRED_LIST_MAX = saved_max

            # ⑨ **etf 逐日判据**（RW-1c）必须能红：**全合成**（临时 fact 目录 + 临时 raw 根，
            #    不碰真事实层、不联网）。负例化身：把 `etf_check` 摘掉/让它恒 0 ⇒ 本项 FAIL。
            from datetime import date as _dt
            froot = tmp / "fact"
            (froot / "etf" / "etf_day").mkdir(parents=True, exist_ok=True)
            _c = duckdb.connect()
            _c.execute("create table t(trade_date DATE, ts_code VARCHAR)")
            _c.execute("insert into t values (DATE '2026-10-19','AAA.SH'),"
                       "(DATE '2026-10-19','BBB.SH'),(DATE '2026-10-20','AAA.SH')")
            _c.execute(f"copy (select * from t) to '{(froot / 'etf' / 'etf_day' / '2026.parquet').as_posix()}'"
                       f" (FORMAT PARQUET)")
            _c.close()
            saved_fact = RAW.FACT_ROOT
            RAW.FACT_ROOT = froot
            _c2 = duckdb.connect()          # etf_check 要**真连接**（只读 fact parquet）
            try:
                e0 = _me.etf_check(_c2)
                RAW.write("etf", "2026-10-19", "AAA.SH.day.bfq._._260", b'[["x"]]')
                _me._DIR_CACHE.clear()
                _me._RAWDAYS_CACHE.clear()
                e1 = _me.etf_check(_c2)
                RAW.write("etf", "2026-10-19", "BBB.SH.day.bfq._._260", b'[["x"]]')
                RAW.write("etf", "2026-10-20", "AAA.SH.day.bfq._._260", b'[["x"]]')
                _me._DIR_CACHE.clear()
                _me._RAWDAYS_CACHE.clear()
                e2 = _me.etf_check(_c2)
            finally:
                _c2.close()
                RAW.FACT_ROOT = saved_fact
            good9 = (e0.get("judged_days") == 2 and e0.get("missing_total") == 3
                     and e1.get("missing_total") == 2 and e2.get("missing_total") == 0)
            print(f"  ⑨ etf 逐日判据：判 {e0.get('judged_days')} 天 / 缺 "
                  f"{e0.get('missing_total')}→{e1.get('missing_total')}→{e2.get('missing_total')}"
                  f"（逐日补上后必须归零）"
                  + (f"｜{e0['error'][:60]}" if e0.get("error") else "") + "：",
                  "OK" if good9 else "FAIL")
            ok &= bool(good9)

            # ⑨b etf.day 的**已接受缺口豁免**（2026-12-26 老板批准登记缺口账本）：accepted 日只报数不判红；
            #    负例化身：不登记时仍红（missing_total 1）、登记后 missing_total 0 且 accepted_excluded 1。
            _froot2 = tmp / "fact2"
            (_froot2 / "etf" / "etf_day").mkdir(parents=True, exist_ok=True)
            _c3 = duckdb.connect()
            _c3.execute("create table t3(trade_date DATE, ts_code VARCHAR)")
            _c3.execute("insert into t3 values (DATE '2026-10-21','CCC.SH')")
            _c3.execute(f"copy (select * from t3) to '{(_froot2 / 'etf' / 'etf_day' / '2026.parquet').as_posix()}' (FORMAT PARQUET)")
            _c3.close()
            _led = _me.LEDGER
            _led.parent.mkdir(parents=True, exist_ok=True)
            _led_saved = _led.read_text(encoding="utf-8") if _led.exists() else None
            _saved_fact2 = RAW.FACT_ROOT
            RAW.FACT_ROOT = _froot2
            _c4 = duckdb.connect()
            try:
                _led.write_text(json.dumps({"init_date": "2026-10-13", "rules": {}}, ensure_ascii=False), encoding="utf-8")
                _me._DIR_CACHE.clear()
                _me._RAWDAYS_CACHE.clear()
                ea = _me.etf_check(_c4)
                _led.write_text(json.dumps({"init_date": "2026-10-13", "rules": {"etf.day": {"accepted": ["2026-10-21"], "n": 1}}}, ensure_ascii=False), encoding="utf-8")
                eb = _me.etf_check(_c4)
            finally:
                _c4.close()
                RAW.FACT_ROOT = _saved_fact2
                if _led_saved is None:
                    try:
                        _led.unlink()
                    except OSError:
                        pass
                else:
                    _led.write_text(_led_saved, encoding="utf-8")
            good9b = (ea.get("missing_total") == 1 and eb.get("missing_total") == 0
                      and eb.get("accepted_excluded") == 1)
            print("  ⑨b etf.day 已接受缺口豁免：缺 %s→%s（accepted_excluded %s）：%s"
                  % (ea.get("missing_total"), eb.get("missing_total"), eb.get("accepted_excluded"),
                     "OK" if good9b else "FAIL"))
            ok &= bool(good9b)

            # ⑩ **覆盖语义**（(d)，2026-10-18 老板批）：当日目录没有文件、但邻日目录有一份
            #    **字节能证明覆盖这一天**的响应 ⇒ 不算缺（计 `covered_elsewhere`）；
            #    而**字节不能证明**（邻日文件里没有那天的 bar）⇒ 仍然判红。
            #    负例化身：① 把 `cover_hit` 改成"目录里有同名文件就算覆盖"（不看字节）
            #              ⇒ 第二半 FAIL；② 把 `cover_semantics` 摘掉 / prober 恒空
            #              ⇒ 第一半 FAIL。
            _fut_rule = {"name": "SELFTEST.fut", "domain": "fut", "key": "", "table": "",
                         "ident_lag": "{symbol}", "cover_semantics": True,
                         "cover_probe": "fut_jsonp", "cover_fwd_days": 30}
            _dX = _me._shift(d1, +2)                # 响应落在**更晚**的目录（= 期货的归档语义）
            RAW.write("fut", _dX, "SELF0.DCE",
                      ('/*x*/var _t=([{"d":"%s 09:00:00","c":"1"}]);' % d1).encode("utf-8"))
            RAW.write("fut", _dX, "SELF1.DCE",
                      ('/*x*/var _t=([{"d":"%s 09:00:00","c":"1"}]);'
                       % _me._shift(d1, -5)).encode("utf-8"))
            _me._DIR_CACHE.clear()
            _me._RAWDAYS_CACHE.clear()
            _me._COVER_CACHE.clear()
            hit_ok = _me.cover_hit("fut", d1, "SELF0.DCE", _fut_rule)
            hit_no = _me.cover_hit("fut", d1, "SELF1.DCE", _fut_rule)
            good10 = bool(hit_ok) and hit_ok.get("evidence") == "bytes" \
                and hit_ok.get("dir") == _dX and not hit_no
            print(f"  ⑩ 覆盖语义：邻日字节覆盖当日 ⇒ 认得（{bool(hit_ok)}，取证 "
                  f"{(hit_ok or {}).get('evidence')}，在 {_dX}）／邻日字节**不**覆盖 ⇒ 不认"
                  f"（{bool(hit_no)}）：",
                  "OK" if good10 else "FAIL（前者=把「字节在别处」判成缺；后者=没取证就算齐）")
            ok &= bool(good10)

            # ⑩b **只认字节**（`cover_meta_fallback=False`）必须真的挡住"请求窗口 ≠ 实际覆盖"
            #     那条假绿路径：造一份**字节解析不出**（html 错误页）但 `.meta.params` 里
            #     明明写着窗口的文件 ⇒ 允许兜底时认（取证 meta）、禁止兜底时必须**不认**。
            #     负例化身：把 `allow_meta` 写死 True ⇒ 后半 FAIL；写死 False ⇒ 前半 FAIL。
            RAW.write("fut", _dX, "SELF2.DCE", b"<html>502 bad gateway</html>",
                      params={"start": "2026-01-01", "end": _dX})
            _me._DIR_CACHE.clear()
            _me._RAWDAYS_CACHE.clear()
            _me._COVER_CACHE.clear()
            r_meta = dict(_fut_rule, cover_meta_fallback=True)
            r_bytes = dict(_fut_rule, cover_meta_fallback=False)
            h_meta = _me.cover_hit("fut", d1, "SELF2.DCE", r_meta)
            h_bytes = _me.cover_hit("fut", d1, "SELF2.DCE", r_bytes)
            good10b = bool(h_meta) and h_meta.get("evidence") == "meta" and not h_bytes
            print(f"  ⑩b 只认字节：允许兜底时取证 {((h_meta or {}).get('evidence'))}"
                  f"／禁止兜底时 {bool(h_bytes)}（必须 False）：",
                  "OK" if good10b else "FAIL（假绿路径没被挡住）")
            ok &= bool(good10b)

            # ⑩c **半截文件（`partial`）连"允许兜底"也不认**：取数中途失败的文件其"请求窗口"
            #     不是它真正覆盖的范围（实测 4 个 (标的×周期) 因此被漏掉）。
            #     负例化身：`_cover_of_file` 里不检查 `cover.partial` ⇒ 本项 FAIL。
            RAW.write("fut", _dX, "SELF3.DCE", b"<html>502</html>",
                      params={"start": "2026-01-01", "end": _dX}, partial=True)
            _me._DIR_CACHE.clear()
            _me._RAWDAYS_CACHE.clear()
            _me._COVER_CACHE.clear()
            h_part = _me.cover_hit("fut", d1, "SELF3.DCE",
                                   dict(_fut_rule, cover_meta_fallback=True))
            print(f"  ⑩c 半截文件（partial）不作覆盖依据：{bool(h_part)}（必须 False）：",
                  "OK" if not h_part else "FAIL")
            ok &= not h_part

            # ⑩d **期日目录**（2026-10-19 加，窗口制落地）：整年/整月窗口的响应落在
            #     `<YYYY>-01-01` / `<YYYY-MM>-01` 目录里 —— 邻窗（±1 天）够不到，旧口径把
            #     这批**真实存在且覆盖当日**的字节判成"缺"（实测 crypto.kline 36 条）。
            #     负例化身：把 `cover_hit` 里那段 `period` 候选去掉 ⇒ 本项 FAIL（半死在
            #     "字节不覆盖 ⇒ 不认"那一半 ⇒ 说明不是"只要目录在就算"）。
            _y_ = d1[:4]
            _period_d = f"{_y_}-01-01"
            # ⚠️ 必须用**窄邻窗**的规则（back/fwd 各 1 天）来测：`_fut_rule` 的 back=0
            #    ⇒ 它的搜索窗口本来就从最早期目录开始（`i0=0`），期日目录正好落在窗口里
            #    ⇒ 测不出新路径（实测第一版自检就是这么假绿的：命中了但 scope=neighbor）。
            _period_rule = dict(_fut_rule, cover_back_days=1, cover_fwd_days=1)
            RAW.write("fut", _period_d, "SELF4.DCE",
                      ('/*x*/var _t=([{"d":"%s 09:00:00","c":"1"}]);' % d1).encode("utf-8"))
            RAW.write("fut", _period_d, "SELF5.DCE",
                      ('/*x*/var _t=([{"d":"%s 09:00:00","c":"1"}]);'
                       % _me._shift(d1, -400)).encode("utf-8"))
            _me._DIR_CACHE.clear()
            _me._RAWDAYS_CACHE.clear()
            _me._COVER_CACHE.clear()
            h_per = _me.cover_hit("fut", d1, "SELF4.DCE", _period_rule)
            h_per_no = _me.cover_hit("fut", d1, "SELF5.DCE", _period_rule)
            good10d = (bool(h_per) and h_per.get("scope") == "period"
                       and h_per.get("dir") == _period_d and h_per.get("evidence") == "bytes"
                       and not h_per_no)
            print(f"  ⑩d 期日目录覆盖（{_period_d}\\ 的字节罩住当日 ⇒ 认得 "
                  f"{bool(h_per)}，scope={(h_per or {}).get('scope')}／期日字节**不**覆盖 ⇒ 不认 "
                  f"{bool(h_per_no)}）：",
                  "OK" if good10d else "FAIL（前半=窗口制落地被判成缺；后半=没取证就算齐）")
            ok &= bool(good10d)

            # ⑪ prober 三形态各认一种源的原样字节（认不出必须返回 None，**不猜**）
            _b = (b'[[1791849600000,"1","1","1","1","1"],[1792108799000,"2","2","2","2","2"]]')
            _f = ('var _t=([{"d":"2026-10-16","c":"1"},{"d":"2026-10-16 21:30:00","c":"2"}]);'
                  ).encode("utf-8")
            _t = (b'{"code":0,"data":{"sh510300":{"day":[["2026-10-16","3.9","3.9","3.9",'
                  b'"3.9","100"]],"qt":{}}}}')
            pb, pf, pt = (_me.probe_binance_json(_b), _me.probe_fut_jsonp(_f),
                          _me.probe_tencent_day(_t))
            good11 = (pb == {"2026-10-13", "2026-10-15"} and pf == {"2026-10-16"}
                      and pt == {"2026-10-16"}
                      and _me.probe_binance_json(b"not json") is None
                      and _me.probe_fut_jsonp(b"<html>") is None
                      and _me.probe_tencent_day(b"{}") is None)
            print(f"  ⑪ 三个 prober（binance={sorted(pb or [])} / fut={sorted(pf or [])} / "
                  f"tencent={sorted(pt or [])}；认不出=None）：", "OK" if good11 else "FAIL")
            ok &= bool(good11)

            # ⑫ 期货的**夜盘口径**：夜盘 bar 的日历日 = 该交易日的**上一个开市日**
            #    （2026-12-20 DEF-20261207-02 起不再用日历日 day-1 —— 周五夜盘属周一）
            _prev_op = _me._prev_open_day(d1)
            cov_night = {"days": [_prev_op]} if _prev_op else {"days": [_me._shift(d1, -1)]}
            good12 = (bool(_prev_op) and _me.covers_day(cov_night, d1, fut_like=True)
                      and not _me.covers_day(cov_night, d1, fut_like=False))
            print(f"  ⑫ 期货夜盘归下一交易日（上一个开市日 {_prev_op} 罩得住交易日 {d1}）：",
                  "OK" if good12 else "FAIL")
            ok &= bool(good12)
            # ⑫b（DEF-20261207-02）：周五夜盘 → 周一交易日。**不设 cover_back_days**（缺省 0 =
            #    无下界，所有更早目录都在窗口里）就已经能搜到 12-04 目录；改的是 covers_day 的
            #    日历日映射（上一开市日，不是 day-1）。负例：字节日历日与目标无关 ⇒ 仍不认。
            _fr, _mo = "2026-12-04", "2026-12-07"
            RAW.write("fut", _fr, "SELF6.DCE",
                      b'/*x*/var _t=([{"d":"2026-12-04 21:05:00","c":"1"}]);')
            RAW.write("fut", _fr, "SELF7.DCE",
                      b'/*x*/var _t=([{"d":"2026-11-28 21:05:00","c":"1"}]);')
            _me._DIR_CACHE.clear()
            _me._RAWDAYS_CACHE.clear()
            _me._COVER_CACHE.clear()
            _h6 = _me.cover_hit("fut", _mo, "SELF6.DCE", _fut_rule)
            _h7 = _me.cover_hit("fut", _mo, "SELF7.DCE", _fut_rule)
            good12b = (bool(_h6) and _h6.get("dir") == _fr and _h6.get("evidence") == "bytes"
                       and _h7 is None
                       and _me.covers_day({"days": [_fr]}, _mo, fut_like=True)
                       and not _me.covers_day({"days": ["2026-12-06"]}, _mo, fut_like=True))
            print(f"  ⑫b 周五夜盘覆盖周一（{_fr} 字节罩住 {_mo} ⇒ {bool(_h6)}，dir="
                  f"{( _h6 or {}).get('dir')}；旧口径 12-06（周日）⇒ 不认；不含该日 bar ⇒ "
                  f"{bool(_h7)} 必须 False）：",
                  "OK" if good12b else "FAIL")
            ok &= bool(good12b)
            # ⑬ **RW-3 必须读应答体**（2026-10-23 加，DEF-20261021-05）：
            #    旧口径 = `raw_days_of(domain)[-1]`，即"目录里有文件就算新鲜" ⇒ 东财那 89 字节的
            #    `{"version":null,"result":null,"success":false,...,"code":9201}` 空壳，把湖里
            #    **8 个交易日的空洞**判成「✓ 新鲜度：原始层 2026-10-20 / lake 2026-10-12」。
            #    负例化身：把 `raw_last_data_day` 换回 `raw_days_of(domain)[-1]`
            #    ⇒ 下面 ③ 恒为 False（`shell_only` 永不成立）⇒ 本项 FAIL。
            SHELL13 = json.dumps({"version": None, "result": None, "success": False,
                                  "message": "返回数据为空", "code": 9201},
                                 ensure_ascii=False).encode("utf-8")
            good13a = (_me.payload_shell_reason(SHELL13) is not None
                       and _me.payload_shell_reason(b'{"success":true,"result":{"data":[]}}')
                       is not None
                       and _me.payload_shell_reason(b"") is not None
                       and _me.payload_shell_reason(b'{"success":true,"result":{"data":[{"a":1}]}}')
                       is None
                       and _me.payload_shell_reason(b"<html>502 bad gateway</html>") is None
                       and _me.payload_shell_reason(b"2026-10-20,1,2\n") is None)
            _dom13 = "news"          # 已登记域、且**没有任何规则用它**（规则表里没有 news）
            for _d in (d0, d1):      # ⇒ 下面这两天的目录由本项独享，不会被别的用例的夹具污染
                RAW.write(_dom13, _d, "fam", SHELL13)
            _me._DIR_CACHE.clear()
            _me._RAWDAYS_CACHE.clear()
            day13a, _note13a, sh13a = _me.raw_last_data_day(_dom13)
            _rule13 = {"name": "SELFTEST.rw3", "domain": _dom13, "key": "biz",
                       "table": "selftest", "date_col": "d", "ident_lag": "fam"}
            RULES.RULES.append(_rule13)
            real_last_day = _me.lake_last_day
            _me.lake_last_day = lambda *a, **k: d1          # lake 有数据（造假绿的前提）
            try:
                r13a = _me.check_rw3(_FakeCon())["SELFTEST.rw3"]
                RAW.write(_dom13, d1, "fam", b'{"success":true,"result":{"data":[{"a":1}]}}')
                _me._DIR_CACHE.clear()
                _me._RAWDAYS_CACHE.clear()
                r13b = _me.check_rw3(_FakeCon())["SELFTEST.rw3"]
            finally:
                _me.lake_last_day = real_last_day
                RULES.RULES.remove(_rule13)
            good13 = (day13a == "" and len(sh13a) == 2
                      and r13a.get("shell_only") is True and r13a.get("raw_last") == ""
                      and r13b.get("shell_only") is False and r13b.get("raw_last") == d1)
            print(f"  ⑬ RW-3 读应答体：空壳日 {sh13a} ⇒ 非空日 {day13a or '-'}（shell_only="
                  f"{r13a.get('shell_only')}）；补一份真载荷 ⇒ 非空日 {r13b.get('raw_last')}"
                  f"（shell_only={r13b.get('shell_only')}）：",
                  "OK" if (good13 and good13a) else "FAIL（空壳被当成新鲜证据！）")
            ok &= bool(good13 and good13a)

            # ⑭ **「只增不减」只在同一请求作用域内比较**（2026-10-23 加，DEF-20261021-05）：
            #    跨日区间请求（东财 `10-13~10-21` = 54 片）与单日请求（`10-21~10-21` = 9 片）
            #    落在同一 (域,日,标识) 上时，`9 < 54` 是**口径不同**，不是"拿到的更少"。
            #    旧口径一律拒写 ⇒ 该日的单日真字节**永远写不进去**（实测：东财 10-21 目录日
            #    被那晚的区间残骸占住，A8 只能报"跨日区间残留，逐日不可判"）。
            #    负例化身：把 `existing_scope` 的比较去掉（退回只比片数）⇒ 第二半 FAIL；
            #              把"同作用域变少仍拒写"去掉 ⇒ 第三半 FAIL（保护被放宽）。
            # ⚠️ `_原始层助手` 在 `落地\` 下（与落地脚本同目录）⇒ 临时加路径，用完摘掉。
            _land14 = str(Path(__file__).resolve().parent.parent / "落地")
            _added14 = _land14 not in sys.path
            if _added14:
                sys.path.insert(0, _land14)
            try:
                import _原始层助手 as _H
            finally:
                if _added14:
                    sys.path.remove(_land14)

            def _mk14(scope: str, n: int) -> list:
                return [_H.Shard("page", b'[["x"]]', "u",
                                 ({"batch": scope} if scope else {})) for _ in range(n)]

            _id14 = "scope14"
            s14a = _H.merge_and_write(domain=_dom13, day=d1, ident=_id14,
                                      shards=_mk14("2026-10-13~2026-10-21", 54), guard=True)
            s14b = _H.merge_and_write(domain=_dom13, day=d1, ident=_id14,
                                      shards=_mk14("2026-10-21~2026-10-21", 9), guard=True)
            s14c = _H.merge_and_write(domain=_dom13, day=d1, ident=_id14,
                                      shards=_mk14("2026-10-21~2026-10-21", 5), guard=True)
            # 不声明 batch 的写入方（加密/公告/研报/期货）：两边都是 "" ⇒ 变少必须照旧拒写
            s14d = _H.merge_and_write(domain=_dom13, day=d1, ident="scope14b",
                                      shards=_mk14("", 3), guard=True)
            s14e = _H.merge_and_write(domain=_dom13, day=d1, ident="scope14b",
                                      shards=_mk14("", 1), guard=True)
            good14 = (s14a.get("chunks") == 54 and s14b.get("files") == 1
                      and s14b.get("chunks") == 9 and not s14b.get("kept")
                      and s14c.get("files") == 0 and s14c.get("kept") is True
                      and s14d.get("files") == 1 and s14e.get("files") == 0
                      and s14e.get("kept") is True)
            print(f"  ⑭ 只增不减**按作用域**比较：区间 54 片 → 单日 9 片 "
                  f"{'放行' if s14b.get('files') == 1 else '被拒'}"
                  f"／同作用域 9→5 片 {'拒写' if s14c.get('kept') else '放行(!)'}"
                  f"／未声明 batch 3→1 片 {'拒写' if s14e.get('kept') else '放行(!)'}：",
                  "OK" if good14 else "FAIL（跨作用域仍被误拒 or 同作用域保护被放宽）")
            ok &= bool(good14)

            # ⑮ RW-1d 板块**双向**对拍（2026-10-27 加，DEF-20261026-27 ③）─────────────
            #    RW-1 的口径是单向「lake 有 ⇒ 原始层必须有」，于是"lake 整块缺一个板块"
            #    **永远不进候选**：现场北交所 347 只自 2026-09-21 起整板消失 20 个交易日，
            #    RW-1 一次都没报过。本条补的是另一半方向。
            #    负例化身：① 把 `board_pair_gap` 的 `raw_only` 分支删掉 ⇒ ⑮/⑮e FAIL
            #      （"原始层有、库里整块没有"再也看不见 —— 那正是本单要补的那半边）；
            #      ② 把"两边都 0"也报成缺口 ⇒ ⑮d FAIL（该板块库内从无数据 ⇒ 天天假红）。
            g15 = board_pair_gap({"SH": 10, "SZ": 20}, {"SH": 10, "SZ": 20})
            g15b = board_pair_gap({"SH": 10, "SZ": 20, "BJ": 343}, {"SH": 10, "SZ": 20})
            g15c = board_pair_gap({"SH": 10}, {"SH": 10, "SZ": 20})
            g15d = board_pair_gap({"SH": 10, "BJ": 0}, {"SH": 10, "BJ": 0})
            print(f"  ⑮ 板块双向：相等⇒无缺口／原始层有 lake 无 ⇒ "
                  f"{[b for b, _r, _l in g15b['raw_only']]}／lake 有原始层无 ⇒ "
                  f"{[b for b, _r, _l in g15c['lake_only']]}／两边都 0 不报 ⇒ "
                  f"{not g15d['raw_only'] and not g15d['lake_only']}：",
                  "OK" if (not g15["raw_only"] and not g15["lake_only"]
                           and [b for b, _r, _l in g15b["raw_only"]] == ["BJ"]
                           and [b for b, _r, _l in g15c["lake_only"]] == ["SZ"]
                           and not g15d["raw_only"] and not g15d["lake_only"]) else "FAIL")
            ok &= bool(not g15["raw_only"] and not g15["lake_only"]
                       and [b for b, _r, _l in g15b["raw_only"]] == ["BJ"]
                       and [b for b, _r, _l in g15c["lake_only"]] == ["SZ"]
                       and not g15d["raw_only"] and not g15d["lake_only"])

            # ⑮e 集成（**全合成**：临时 raw 根 + 内存 DuckDB）：一天里原始层有 BJ/SH/SZ、
            #     lake 只有 SH/SZ ⇒ 真判据（`board_pair_check`）必须点名 BJ 漏入库。
            #     ⚠️ 只打桩 `lake_attach`/`lake_last_day`（本该连真 lake 的两个入口），
            #        其余（raw 目录扫描 + 板块归一 + 双向比较）走**生产代码本体**。
            import duckdb as _dd15
            _raw15 = tmp / "ashare_minute" / d1
            _raw15.mkdir(parents=True, exist_ok=True)
            for _n in ("600000.SH.min.1m.gz", "000001.SZ.min.1m.gz", "920001.BJ.min.1m.gz"):
                (_raw15 / _n).write_bytes(b"")
            _con15 = _dd15.connect()
            _con15.execute("CREATE SCHEMA biz")
            _con15.execute("CREATE TABLE biz.minute_1_adj (ts_code VARCHAR, trade_time TIMESTAMP)")
            for _c in ("600000.SH", "000001.SZ"):
                _con15.execute("INSERT INTO biz.minute_1_adj VALUES (?, CAST(? AS TIMESTAMP))",
                               [_c, f"{d1} 09:31:00"])
            _sv15 = (globals()["lake_attach"], globals()["lake_last_day"])
            globals()["lake_attach"] = lambda con, key, ro=True, use=False: "biz"
            globals()["lake_last_day"] = lambda *a, **k: d1
            try:
                r15 = board_pair_check(_con15)
            finally:
                globals()["lake_attach"], globals()["lake_last_day"] = _sv15
                _con15.close()
            _bj15 = [b for b, _r, _l in r15.get("raw_only") or []]
            print(f"  ⑮e 集成（合成一天）：原始层 {r15.get('raw')} / lake {r15.get('lake')} "
                  f"⇒ raw_only={_bj15}：", "OK" if _bj15 == ["BJ"] else f"FAIL（{r15}）")
            ok &= bool(_bj15 == ["BJ"])

            # ⑯ RW-5 重建输入（2026-11-05，DEF-20261104-07②）━━━━━━━━━━━━━━━━━━━━━━━━━━
            #   合成夹具：「本地详情 3 份 / 原始层 1 份」⇒ 判据必须红；补齐到 3 份 ⇒ 必须转绿。
            #   负例化身（都是"改回旧行为必判红"）：
            #     ① `rebuild_inputs_check` 不再复用 `池库体检.csi_rebuild_inputs_check`（口径分裂）
            #        或它漏判份数差 ⇒ ⑯ 红；
            #     ② `rw5_verdict` 不再把 errors 映射成 FAIL（判据算出来没人读 = 静默失效）⇒ ⑯ 红；
            #     ③ 把"判据没跑"当通过 ⇒ ⑯d 红。
            _rb = tmp / "rw5_raw"
            (_rb / "d1").mkdir(parents=True, exist_ok=True)
            (_rb / "d1" / "ann_1.json.gz").write_bytes(b"x")
            _rm = tmp / "rw5_meta"
            (_rm / "详情").mkdir(parents=True, exist_ok=True)
            for _i in (1, 2, 3):
                (_rm / "详情" / f"{_i}.json").write_text("{}", encoding="utf-8")
            _r5 = rebuild_inputs_check(raw_pool=_rb, meta_dir=_rm)
            _f5a, _ = rw5_verdict(_r5)
            _red5 = any("原始层只有" in x for x in _f5a)
            print(f"  ⑯ RW-5 本地 3 份 / 原始层 1 份 ⇒ 必须红（点名差 2 份）："
                  f"{_f5a[:1]}", "OK" if _red5 else "FAIL（判据没红！）")
            ok &= bool(_red5)
            for _i in (2, 3):
                (_rb / "d1" / f"ann_{_i}.json.gz").write_bytes(b"x")
            _r5b = rebuild_inputs_check(raw_pool=_rb, meta_dir=_rm)
            _f5b, _ = rw5_verdict(_r5b)
            _green5 = not _f5b
            print(f"     补齐到 3 份 ⇒ 必须转绿（本地 3 / 原始层 3）：",
                  "OK" if _green5 else f"FAIL（{_f5b}）")
            ok &= bool(_green5)
            _f5d, _ = rw5_verdict({"error": "boom"})
            _red5d = any("未能执行" in x for x in _f5d)
            print(f"     判据没跑（error）⇒ 必须红：", "OK" if _red5d else "FAIL（被当通过）")
            ok &= bool(_red5d)
            # ⑯b/⑯c **接线判据**（2026-11-05）：判据再准，缺口的**产生源**没接上就等于没有。
            #   病灶形态 = "声明 ≠ 接线"（本仓栽过多次）：`元数据/` 的写入方只写本地、不落原始层，
            #   而补拉链里只有它一条命令 ⇒ 缺口每晚再生、只能等人看见红再手工补。
            #   负例化身：把 BACKFILL["pool"] 改回单命令（只留落地）⇒ ⑯b 红；
            #   把某条 timeout_s 调大让两者之和 > 400（b1 传的每域预算）⇒ ⑯c 红（补落永远预算用尽）。
            import 原始层规则 as _R5
            _ib = _R5.BACKFILL.get("pool") or {}
            _cmds5 = _ib.get("cmds") or []
            _bins5 = [" ".join(str(x) for x in (c.get("cmd") or [])) if isinstance(c, dict)
                      else " ".join(str(x) for x in c) for c in _cmds5]
            _has5 = any("补落调样公告.py" in b for b in _bins5)
            print(f"  ⑯b BACKFILL['pool'] 里挂了「补落调样公告.py」（{len(_bins5)} 条命令）：",
                  "OK" if _has5 else "FAIL（缺口会每天再生：写入方只写本地）")
            ok &= bool(_has5)
            _sum5 = sum(int((c.get("timeout_s") or 0) if isinstance(c, dict) else 0)
                        for c in _cmds5)
            _ok5c = bool(_cmds5) and 0 < _sum5 <= 400
            print(f"  ⑯c 两条命令 timeout_s 之和 {_sum5}s ≤ b1 的每域预算 400s（否则补落永远跑不到）：",
                  "OK" if _ok5c else "FAIL（预算吃掉补落 = 等于没接线）")
            ok &= bool(_ok5c)

            # ⑰ **静态站月档 ZIP 也算覆盖**（2026-11-11 加：f3 那 57 条假红的根因）─────
            #    现场：`crypto.funding` 报 57 个 (交易日 × 标识) "没有原始层文件"，全是
            #    EOSUSDT/FRONTUSDT/MATICUSDT 在 2026-10-13~10-29 连续每天；那 3 只是退市标的
            #    （`DELISTED_ARCHIVED`，API 早已不返），源字节只有 `data.binance.vision` 的
            #    **月档 ZIP**（`<SYM>.fundingRate.gz`，落在 `<YYYY-MM>-01` 目录、`.meta.cover=null`）
            #    ⇒ ident 名不在 alts、probe 只认 JSON ⇒ 两条取证路径全空 ⇒ 判成缺。
            #    这里钉三件事：① ZIP 的 CSV 时间列能解析出日集合；② alt ident + 期日目录 +
            #    **字节**取证 ⇒ 认得覆盖；③ ZIP 里**没有**那天的行 ⇒ 仍然不认（负例）。
            #    负例化身：把 `probe_vision_zip_csv` 从注册表摘掉 ⇒ ② FAIL；
            #              把 `covers_day` 换成"有 days 就算覆盖" ⇒ ③ FAIL。
            import datetime as _dtm17
            import io as _io17
            import zipfile as _zip17

            def _ms17(day17: str) -> int:
                return int(_dtm17.datetime.fromisoformat(day17)
                           .replace(tzinfo=_dtm17.timezone.utc).timestamp() * 1000)

            def _zip17_of(ident17: str, days17) -> bytes:
                buf = _io17.BytesIO()
                with _zip17.ZipFile(buf, "w") as zf:
                    zf.writestr(
                        f"{ident17.split('.')[0]}-fundingRate-{d1[:7]}.csv",
                        "calc_time,funding_interval_hours,last_funding_rate\n"
                        + "".join(f"{_ms17(x)},8,0.00010000\n" for x in days17))
                return buf.getvalue()

            _zday17 = f"{d1[:7]}-01"            # 月档归档落点 = 当月 1 日目录
            RAW.write("crypto", _zday17, "SELF7USDT.fundingRate", _zip17_of("SELF7USDT", [d1]))
            RAW.write("crypto", _zday17, "SELF8USDT.fundingRate",
                      _zip17_of("SELF8USDT", [_me._shift(d1, -40)]))
            _me._DIR_CACHE.clear()
            _me._RAWDAYS_CACHE.clear()
            _me._COVER_CACHE.clear()
            _zip_rule = {"name": "SELFTEST.zip", "domain": "crypto", "key": "",
                         "table": "", "ident_lag": "{symbol}.funding",
                         "cover_semantics": True, "cover_probe": "binance_json",
                         "cover_back_days": 60}
            _h17 = _me.cover_hit("crypto", d1, "SELF7USDT.funding", _zip_rule,
                                 alt_idents=["SELF7USDT.fundingRate"])
            _h17no = _me.cover_hit("crypto", d1, "SELF8USDT.funding", _zip_rule,
                                   alt_idents=["SELF8USDT.fundingRate"])
            _pd17 = _me.probe_vision_zip_csv(_zip17_of("SELF7USDT", [d1]))
            # 无表头形态（klines 归档的 CSV 就是这样）：首行是数据，不许当表头丢掉
            _buf17nh = _io17.BytesIO()
            with _zip17.ZipFile(_buf17nh, "w") as _zf17nh:
                _zf17nh.writestr(f"SELF9USDT-klines-{d1[:7]}.csv",
                                 f"{_ms17(d1)},0.1,0.2,0.05,0.15,10,0\n")
            _pd17nh = _me.probe_vision_zip_csv(_buf17nh.getvalue())
            good17 = (bool(_h17) and _h17.get("evidence") == "bytes"
                      and _h17.get("dir") == _zday17
                      and _h17.get("ident") == "SELF7USDT.fundingRate"
                      and not _h17no
                      and _pd17 == {d1}
                      and _pd17nh == {d1}
                      and _me.probe_vision_zip_csv(b"not a zip") is None
                      and _me.probe_vision_zip_csv(b"PK\x03\x04garbage") is None)
            print(f"  ⑰ 月档 ZIP 覆盖（{_zday17} 的 ZIP 罩住 {d1} ⇒ 认得覆盖={bool(_h17)}，"
                  f"取证 {(_h17 or {}).get('evidence')}/scope={(_h17 or {}).get('scope')}；"
                  f"ZIP 里**没有**那天的行 ⇒ 认得覆盖={bool(_h17no)}（应 False）；"
                  f"无表头 CSV 首行不丢 ⇒ {_pd17nh == {d1}}）：",
                  "OK" if good17 else "FAIL（前者=把月档字节判成缺；中者=ZIP 在就认；后者=丢首行）")
            ok &= bool(good17)

            # ⑱ 「夜盘归属 ⇒ 未来交易日标签」摘出（2026-11-14，`fut.main`/`fut.oi_daily`
            #    连两日红那次）：`trading_day` 是夜盘归属后的标签，T 日凌晨跑完会把 T+1 的
            #    映射/OI 预置写进 lake，而 T+1 还没有自己的原始层目录 ⇒ 旧判据每天必红最后一天。
            #    负例化身：删条件 ②（"必须是 max(have) 之后**第一个**开市日"）⇒ ⑱b FAIL；
            #              删条件 ③（"上一开市日必须已落"）⇒ ⑱c FAIL；
            #              让"日历取不到"时按"有 future 就摘" ⇒ ⑱d FAIL（必须 fail-closed）。
            _od18 = ["2026-11-10", "2026-11-11", "2026-11-12", "2026-11-13",
                     "2026-11-16", "2026-11-17"]
            _hv18 = {"2026-11-12", "2026-11-13"}
            _r18a, _p18a = _me.split_night_label(["2026-11-16"], _hv18, _od18)
            _g18a = (_r18a == [] and _p18a == ["2026-11-16"])
            _r18b, _p18b = _me.split_night_label(["2026-11-16", "2026-11-17"], _hv18, _od18)
            _g18b = (_r18b == ["2026-11-17"] and _p18b == ["2026-11-16"])
            _r18c, _p18c = _me.split_night_label(["2026-11-16"], {"2026-11-12"}, _od18)
            _g18c = (_r18c == ["2026-11-16"] and _p18c == [])
            _r18d, _p18d = _me.split_night_label(["2026-11-16"], _hv18, [])
            _g18d = (_r18d == ["2026-11-16"] and _p18d == [])
            # ⑱e 端到端：带 `night_session_label` 的规则 ⇒ 缺口 0、待判清单 1、**不算豁免**
            #     （旧实现会把这一天记进 `accepted_excluded`，看起来像"已登记不补"）。
            _rel18 = _me._ONLY_RULE
            _od_real18 = _me._open_days_cal
            _e18: dict = {}
            RULES.RULES.append({"name": "SELFTEST.night", "domain": "crypto", "key": "crypto",
                                "table": "selftest", "date_col": "d", "lake_since": "@INIT",
                                "id_col": None, "ident_lag": None,
                                "night_session_label": True, "spec": "selftest"})
            _real_lake18 = _me.lake_days
            # 🔴 2026-12-06（Builder 定位、Cleaner B 修）：**夹具隔离** —— `check_rw1` 的
            #    `have` 取自 `raw_days_of(domain)`，而同一个自检进程里别的用例也会往
            #    crypto 临时根写目录（⑰ 写 `f"{d1[:7]}-01"`；夹具日又由**真实规则表**的
            #    `lake_since` 推导，2026-12-05 新增的 `tradfi.symbol_meta` 把夹具日推到
            #    12-06/12-07）⇒ `have` 里混进 2026-12-01 / 2026-12-07，`max(have)` 变成
            #    12-07 > 2026-11-16 ⇒ `split_night_label` 条件②（必须是 max(have) 之后
            #    第一个开市日）不成立 ⇒ 该摘的没摘、⑱e 假红。
            #    ⇒ 本用例把 `raw_days_of` 钉死成它自己写的那两天：**自检与生产数据状态解耦**，
            #       判据强度不动（`split_night_label` 本体与 ⑱a~⑱d 一条没改）。
            _real_raw18 = _me.raw_days_of
            try:
                _me._ONLY_RULE = "SELFTEST.night"
                _me._open_days_cal = lambda: _od18
                _me.raw_days_of = lambda _domain: ["2026-11-12", "2026-11-13"]
                _me.lake_days = lambda con, key, table, date_col, since=None, **_kw: [
                    "2026-11-12", "2026-11-13", "2026-11-16"]
                for _d18 in ("2026-11-12", "2026-11-13"):
                    RAW.write("crypto", _d18, "selftest.gz", b'[["x"]]')
                _me._DIR_CACHE.clear()
                _me._RAWDAYS_CACHE.clear()
                _v18e = _me.check_rw1(_FakeCon(), {"init_date": "2026-11-01", "rules": {}})
                _e18 = (_v18e.get("SELFTEST.night") or {})
                _g18e = (_e18.get("missing_days") == 0
                         and _e18.get("pending_label_days") == ["2026-11-16"]
                         and _e18.get("accepted_excluded") == 0)
            finally:
                _me.lake_days = _real_lake18
                _me.raw_days_of = _real_raw18
                _me._ONLY_RULE = _rel18
                _me._open_days_cal = _od_real18
                RULES.RULES.pop()
                _me._DIR_CACHE.clear()
                _me._RAWDAYS_CACHE.clear()
            print(f"  ⑱ 夜盘标签摘出：a) 未来标签日不算缺 {_p18a} ⇒ 真缺 {_r18a}；"
                  f"b) 隔一个开市日的未来日仍算缺 {_r18b}；c) 上一交易日没落 ⇒ 不摘 {_r18c}；"
                  f"d) 日历取不到 ⇒ 不摘 {_r18d}；e) 端到端 缺 {_e18.get('missing_days')} 天 / "
                  f"待判 {_e18.get('pending_label_days')} / 豁免 {_e18.get('accepted_excluded')}：",
                  "OK" if all((_g18a, _g18b, _g18c, _g18d, _g18e)) else
                  "FAIL（摘宽了=真缺被放过；摘不到=每天红最后一天；豁免≠0=被当成已登记）")
            ok &= bool(all((_g18a, _g18b, _g18c, _g18d, _g18e)))

            # ⑲ 规则表结构性回归（2026-11-18，`DEF-20261112-16` 加 `crypto.mark_price` 时补）：
            #    ⑲a `id_where`（行子集谓词）必须**真的**收窄期望集合，而且**粗细两处都生效**：
            #        粗判（`lake_days` 的天）与细判（`lake_idents_of_day` 的标识）。
            #        为什么要真库夹具：漏传/漏括号的失效姿势**都是静默的** —— 判据仍绿，
            #        只是它在对错误的全集判（`crypto.mark_price` 锚错集合会多报 16,432 条）。
            #        负例化身：把任一处 `id_where=` 参数删掉 ⇒ ⑲a FAIL。
            #    ⑲b 每条规则的 `cover_probe` **必须已注册**：`_cover_of_file` 里
            #        `_COVER_PROBE.get(name)` 拿不到就**静默退回"只信 .meta"**
            #        （取证强度悄悄变软、判据仍绿）—— 写错名字（`vision_zip_csv` 写成
            #        函数名 `probe_vision_zip_csv`）正是本单起草时的写法。全表一起钉。
            #    ⑲c 规则里的 `markPriceKlines.<周期>` 与 `落地\加密归档源.py::MARK_PRICE_INTERVAL`
            #        **同值**（两处硬编码同一事实；源侧改周期而规则不改 ⇒ 判据永远找不到文件）。
            con19 = duckdb.connect()
            try:
                con19.execute("create table mp19(funding_time TIMESTAMP, symbol VARCHAR,"
                              " source VARCHAR)")
                con19.execute(
                    "insert into mp19 values "
                    "(TIMESTAMP '2026-10-13 00:00:00','AACUSDT','binance'),"
                    "(TIMESTAMP '2026-10-13 08:00:00','AAVUSDT','binance-vision'),"
                    "(TIMESTAMP '2026-10-14 00:00:00','AACUSDT','binance'),"
                    "(TIMESTAMP '2026-10-15 08:00:00','AAVUSDT','binance-vision')")
                # 🔴 打桩必须打在 `_me`（**被导入的那份模块**）上，不能打 `globals()`：
                #    本文件以脚本方式跑时执行体是 `__main__`，而判据函数全都来自
                #    `import 原始层质检 as _me` 那一份 ⇒ 打 `__main__` 静默无效
                #    （实测：`globals()` 打桩后 `lake_days` 仍走真 lake_attach，
                #      内存夹具表查不到 ⇒ 整条 ⑲a 空转成 `[]→[]`）。
                _sv_attach19 = _me.lake_attach
                _me.lake_attach = lambda con, key, ro=True, use=False: "memory"
                try:
                    _f_days, _f_ids, _f_pairs = _real_lake_probe
                    _d_all = _f_days(con19, "crypto", "mp19", "", "2026-10-13")
                    _d_vis = _f_days(con19, "crypto", "mp19", "", "2026-10-13",
                                     id_where="source <> 'binance'")
                    _i_all = _f_ids(con19, "crypto", "mp19", "",
                                    "2026-10-13", "symbol")
                    _i_vis = _f_ids(con19, "crypto", "mp19", "",
                                    "2026-10-13", "symbol",
                                    id_where="source <> 'binance'")
                    _p_all = _f_pairs(con19, "crypto", "mp19", "",
                                      "2026-10-13", ["symbol", "source"])
                    _p_vis = _f_pairs(con19, "crypto", "mp19", "",
                                      "2026-10-13", ["symbol", "source"],
                                      id_where="source <> 'binance'")
                finally:
                    _me.lake_attach = _sv_attach19
            finally:
                con19.close()
            _g19a = (_d_all == ["2026-10-13", "2026-10-14", "2026-10-15"]
                     and _d_vis == ["2026-10-13", "2026-10-15"]
                     and _i_all == ["AACUSDT", "AAVUSDT"] and _i_vis == ["AAVUSDT"]
                     and _p_all == [("AACUSDT", "binance"), ("AAVUSDT", "binance-vision")]
                     and _p_vis == [("AAVUSDT", "binance-vision")]
                     and _me._id_where_sql("") == ""
                     and _me._id_where_sql("x<>1") == " and (x<>1)")
            _bad19b = [(r.get("name"), r.get("cover_probe")) for r in RULES.RULES
                       if r.get("cover_probe") and r["cover_probe"] not in _me._COVER_PROBE]
            _mp19 = next((r for r in RULES.RULES if r.get("name") == "crypto.mark_price"), None)
            _iv19 = ""
            try:
                _src19 = (Path(RULES.__file__).resolve().parents[0] / "落地"
                          / "加密归档源.py")
                import re as _re19
                _m19 = _re19.search(r'^MARK_PRICE_INTERVAL\s*=\s*"([^"]+)"',
                                    _src19.read_text(encoding="utf-8"), _re19.M)
                _iv19 = _m19.group(1) if _m19 else ""
            except Exception as _e19:                             # noqa: BLE001
                _iv19 = f"<{type(_e19).__name__}>"
            _g19c = bool(_mp19) and (
                (_mp19.get("ident_lag") or "").split(".markPriceKlines.")[-1] == _iv19
                and (_mp19.get("id_where") or "").strip() != ""
                and _mp19.get("lake_since") == "@INIT"
                and any(".daily" in a for a in (_mp19.get("ident_alts") or []))
                and _mp19.get("cover_semantics") is True)
            # ⑲d **仓根/账本落点**（2026-11-19 同一天补）：`_resolve_root()` 初版少推一级
            #    （`parents[2]` ⇒ `<root>\scripts`）⇒ `LEDGER` 指向一个不存在的
            #    `scripts\_state\…` ⇒ `load_ledger()` 静默 `{}`、RW-4 看不到任何 accepted 条目、
            #    `--prune-ledger` 的计划写进假目录 —— **一处路径推错一级，判据全绿**。
            #    判据：仓根下必须有 `scripts\v2\路径.py` 与 `_state\`；且账本父目录名必须叫 `原始层`。
            _root19 = Path(_me.ROOT)
            _g19d = ((_root19 / "scripts" / "v2" / "路径.py").is_file()
                     and (_root19 / "_state").is_dir()
                     and Path(_me.LEDGER).parent.name == "原始层"
                     and Path(_me.LEDGER).parent.parent.name == "_state")
            print(f"  ⑲ 规则表结构：a) `id_where` 收窄 日 {_d_all}→{_d_vis} / 标识 "
                  f"{_i_all}→{_i_vis} / 组合 {len(_p_all)}→{len(_p_vis)}；"
                  f"b) 未注册的 cover_probe {_bad19b or '无'}；"
                  f"c) `crypto.mark_price` 周期与 MARK_PRICE_INTERVAL({_iv19 or '-'}) 同值；"
                  f"d) 仓根/账本落点 {_root19}\\_state\\原始层（存在且是仓根）:",
                  "OK" if all((_g19a, not _bad19b, _g19c, _g19d)) else
                  "FAIL（a=谓词没生效/位数没对 ⇒ 判据在对错误的全集判；"
                  "b=probe 名写错 ⇒ 静默退回 .meta；c=周期漂移 ⇒ 规则永远找不到文件；"
                  "d=仓根推错一级 ⇒ 账本读空、计划写到假目录）")
            ok &= bool(all((_g19a, not _bad19b, _g19c, _g19d)))

            # ⑳ RW-4 **窗口化**回归（2026-11-19）：默认只核验「最近 N 天 + 变更日」，
            #    但**窗口外必须报数、不许静默跳过**；`--full-ledger` 必须把窗口外的
            #    陈旧条目照旧判红（语义不变松）。
            #
            #    负例形态（撤掉窗口化 / 把窗口外的条目当"没问题"就红）：
            #      ⑳a `full=True` ⇒ 两天的条目**都**判红（repaired_n=2）——
            #          谁把 full 打通成窗口化，这里立刻红；
            #      ⑳b 默认窗口 ⇒ 只判红窗口内那天；窗口外那天必须出现在
            #          `out_of_window`（n=1、earliest=点名、sample 含它）——
            #          谁把窗口外静默丢掉，这里红；
            #      ⑳c `window_days=0` ⇒ 窗口内那天也落窗口外（repaired_n=0、n=2）——
            #          这条就是"把窗口置 0，回归必须红"的那一半；
            #      ⑳d 把窗口外那天的日目录 mtime 改成"晚于账本" ⇒ 它按**变更日**
            #          回到窗口内、重新判红（repaired_n=2）—— 证明"变更日"真的生效，
            #          不是只按日期窗口糊过去。
            import os as _os20
            import time as _t20
            _real_ids20 = _me.lake_idents_of_day
            try:
                _d_in = _t20.strftime("%Y-%m-%d")            # 今天 = 窗口内
                _d_out = "2026-01-05"                        # 固定在窗口外（夹具日）
                _me.lake_idents_of_day = (
                    lambda con, key, table, date_col, day, id_col, **_kw:
                    (["AAA"] if day in (_d_in, _d_out) else []))
                for _d in (_d_in, _d_out):
                    RAW.write("crypto", _d, "AAA.funding", b'[["x"]]')
                _me._DIR_CACHE.clear(); _me._COVER_CACHE.clear()
                _led20 = {"rules": {"crypto.funding": {
                    "accepted": [_d_out, _d_in], "n": 2}}}
                _lm20 = _t20.time()
                # 窗口外的日目录必须"自记账以来没被动过"
                _p20 = RAW.RAW_ROOT / "crypto" / _d_out
                _os20.utime(_p20, (_lm20 - 86400, _lm20 - 86400))
                _st20_full = _me.ledger_stale(_led20, _FakeCon(), full=True)
                _rep20_full = {(x["rule"], x["date"]) for x in _st20_full["repaired"]}
                _g20a = (_st20_full["repaired_n"] == 2
                         and ("crypto.funding", _d_out) in _rep20_full)
                _st20_win = _me.ledger_stale(_led20, _FakeCon(), window_days=30,
                                             today=_d_in, ledger_mtime=_lm20)
                _rep20_win = {(x["rule"], x["date"]) for x in _st20_win["repaired"]}
                _oow20 = _st20_win.get("out_of_window") or {}
                _g20b = (_st20_win["repaired_n"] == 1
                         and ("crypto.funding", _d_in) in _rep20_win
                         and _oow20.get("n") == 1
                         and _oow20.get("earliest") == _d_out
                         and _d_out in (_oow20.get("sample") or [])
                         and _st20_win.get("full_ledger") is False)
                _st20_z = _me.ledger_stale(_led20, _FakeCon(), window_days=0,
                                           today=_d_in, ledger_mtime=_lm20)
                _g20c = (_st20_z["repaired_n"] == 0
                         and (_st20_z.get("out_of_window") or {}).get("n") == 2)
                _os20.utime(_p20, (_lm20 + 100, _lm20 + 100))
                _me._DIR_CACHE.clear(); _me._COVER_CACHE.clear()
                _st20_ch = _me.ledger_stale(_led20, _FakeCon(), window_days=30,
                                            today=_d_in, ledger_mtime=_lm20)
                _g20d = _st20_ch["repaired_n"] == 2
                print(f"  ⑳ RW-4 窗口化：a) full 全扫 repaired_n={_st20_full['repaired_n']}"
                      f"（期望 2）；b) 默认窗口 repaired_n={_st20_win['repaired_n']}（期望 1）、"
                      f"窗口外 n={_oow20.get('n')} earliest={_oow20.get('earliest')}"
                      f" sample={_oow20.get('sample')}；c) 窗口置0 repaired_n="
                      f"{_st20_z['repaired_n']}（期望 0）、窗口外 n="
                      f"{(_st20_z.get('out_of_window') or {}).get('n')}（期望 2）；"
                      f"d) 变更日回窗口 repaired_n={_st20_ch['repaired_n']}（期望 2）：",
                      "OK" if all((_g20a, _g20b, _g20c, _g20d)) else
                      "FAIL（a=full 被窗口化吞了；b=窗口外被静默丢掉；"
                      "c=window_days=0 没生效；d=变更日没回窗口）")
                ok &= bool(all((_g20a, _g20b, _g20c, _g20d)))
            finally:
                _me.lake_idents_of_day = _real_ids20

            # ㉑ RW-4 **文案**回归：窗口外的陈旧条目必须被那行汇总告警**点名**。
            #    为什么单开一段：⑳ 测的是 `ledger_stale()` 的**返回值**，而"人真正
            #    能看到的东西"是 `rw4_verdict()` 出来的 fail/warn 文案 ——
            #    把汇总行删掉/改软，⑳ 全绿也照样是假绿。
            #    负例形态：㉑a（窗口内那条必须判红并点名）；
            #              ㉑b（窗口外那条必须在 warns 汇总行里被点名 earliest）；
            #              ㉑c（`full=True` 时它必须升级进 **fails**，且汇总行消失）。
            import os as _os21
            import time as _t21
            _real_ids21 = _me.lake_idents_of_day
            try:
                _d_in = _t21.strftime("%Y-%m-%d")            # 今天 = 窗口内
                _d_out = "2026-01-05"                        # 固定在窗口外（夹具日）
                _me.lake_idents_of_day = (
                    lambda con, key, table, date_col, day, id_col, **_kw:
                    (["AAA"] if day in (_d_in, _d_out) else []))
                for _d in (_d_in, _d_out):
                    RAW.write("crypto", _d, "AAA.funding", b'[["x"]]')
                _me._DIR_CACHE.clear(); _me._COVER_CACHE.clear()
                _led21 = {"rules": {"crypto.funding": {
                    "accepted": [_d_out, _d_in], "n": 2}}}
                _lm21 = _t21.time()
                _p21 = RAW.RAW_ROOT / "crypto" / _d_out
                _os21.utime(_p21, (_lm21 - 86400, _lm21 - 86400))
                _st21w = _me.ledger_stale(_led21, _FakeCon(), window_days=30,
                                          today=_d_in, ledger_mtime=_lm21)
                _f21w, _w21w = _me.rw4_verdict(_st21w)
                _txt21 = " ".join(_w21w)
                _g21a = (len(_f21w) == 1 and "1 条" in _f21w[0] and _d_in in _f21w[0])
                _g21b = (any("未在本次窗口内逐一核验" in x for x in _w21w)
                         and "另有 1 条" in _txt21
                         and f"最早未核验日 {_d_out}" in _txt21)
                _f21f, _w21f = _me.rw4_verdict(
                    _me.ledger_stale(_led21, _FakeCon(), full=True))
                _g21c = (len(_f21f) == 1 and "2 条" in _f21f[0]
                         and _d_out in _f21f[0]
                         and not any("未在本次窗口内逐一核验" in x for x in _w21f))
                print(f"  ㉑ RW-4 文案：a) 窗口内 1 条判红且点名（{len(_f21w)} 条 fail）；"
                      f"b) 窗口外 1 条进汇总告警并点名 earliest={_d_out}；"
                      f"c) `--full-ledger` 下 2 条全部判红（{len(_f21f)} 条 fail）、汇总行消失：",
                      "OK" if all((_g21a, _g21b, _g21c)) else
                      "FAIL（a=窗口内陈旧条目没判红/没点名；b=窗口外被静默丢掉或没点名；"
                      "c=full 没有全扫/汇总行没消）")
                ok &= bool(all((_g21a, _g21b, _g21c)))
            finally:
                _me.lake_idents_of_day = _real_ids21

            # ㉒ `--prune-ledger` 的五条契约（Lead `m01692` 的四条硬约束 + 断点）：
            #    a) 默认 dry：**不写账本**，但计划文件带逐条取证（via/n_idents/sample）；
            #    b) `--apply`（dry=False）+ `--prune-rule`：只动指定那一族，另一族原样；
            #    c) 断点续跑：同一 ckpt 再跑 ⇒ checked=0 / 跳过已核验，且不重复摘；
            #    d) 禁跑窗口（03:20~20:30）：wall time 落在里面 ⇒ 停手、一条不摘；
            #    e) 撤掉任一条护栏 ⇒ 本段当场红（负例见 `_neg_prune_*.py`）。
            import os as _os22
            _real_ids22 = _me.lake_idents_of_day
            _rA = {"name": "tst.fundA", "domain": "crypto", "key": "crypto",
                   "table": "funding", "date_col": "", "lake_since": "@INIT",
                   "id_col": "symbol", "ident_lag": "{symbol}.fundA"}
            _rB = dict(_rA); _rB["name"] = "tst.fundB"
            _rB["ident_lag"] = "{symbol}.fundB"
            _rules_before22 = list(_me.RULES.RULES)
            try:
                _me.RULES.RULES.extend([_rA, _rB])
                _dA22, _dB22, _dC22 = "2026-01-02", "2026-01-03", "2026-01-04"
                _me.lake_idents_of_day = (
                    lambda con, key, table, date_col, day, id_col, **_kw:
                    (["AAA"] if day in (_dA22, _dB22, _dC22) else []))
                for _d in (_dA22, _dB22):
                    RAW.write("crypto", _d, "AAA.fundA", b'[["x"]]')
                for _d in (_dB22, _dC22):
                    RAW.write("crypto", _d, "AAA.fundB", b'[["x"]]')
                _me._DIR_CACHE.clear(); _me._COVER_CACHE.clear()

                def _mk22(acc_a, acc_b):
                    return {"init_date": "2026-01-01", "rules": {
                        "tst.fundA": {"accepted": list(acc_a), "n": len(acc_a)},
                        "tst.fundB": {"accepted": list(acc_b), "n": len(acc_b)}}}

                _now22 = (lambda: _dt8(2026, 1, 6, 21, 0, 0))     # 窗口外
                _now22f = (lambda: _dt8(2026, 1, 6, 10, 0, 0))    # 窗口内
                _p22 = RAW.RAW_ROOT / "p22"
                _p22.mkdir(parents=True, exist_ok=True)
                _led22p = _p22 / "led.json"
                _ck22 = _p22 / "ck.json"
                _pl22 = _p22 / "plan.json"
                # 🔴 2026-11-19 10:32 实测：㉒ 里任何一个 `prune_ledger()` 不传 `plan_path`
                #   ⇒ 都会往**生产** `_state\原始层\_prune_plan.json` 写计划（每跑一次自检
                #   丢一个 236 B 文件）。这里对整个 ㉒ 段做前后指纹断言（㉒h）。
                _sigP22 = _prod_sig8()

                # a) dry：不写账本 + 计划带逐条取证
                #    ⚠️ dry 与 apply 用**两套**断点（否则 dry 把日子记成"已核验" ⇒
                #    随后 apply 全跳过、一条不摘 = 静默假成功）
                _L22 = _mk22([_dA22, _dB22], [_dB22, _dC22])
                _r22a = _me.prune_ledger(_L22, _FakeCon(), dry=True, now_fn=_now22,
                                         ckpt_path=_p22 / "ck_dry.json", plan_path=_pl22,
                                         ledger_path=_led22p)
                _plan22 = json.loads(_pl22.read_text(encoding="utf-8"))
                _det22 = ((_plan22.get("plan") or {}).get("tst.fundA") or {}).get("detail") or [{}]
                _ev22 = (_plan22.get("by_evidence") or {})
                _g22a = (_r22a["removed_n"] == 4
                         and not _led22p.exists()               # dry 不落盘
                         and _L22["rules"]["tst.fundA"]["accepted"] == [_dA22, _dB22]
                         and _plan22.get("total") == 4
                         and "n_idents" in _det22[0] and "via" in _det22[0]
                         and "sample" in _det22[0]
                         # 证据分档必须在**计划文件**里（Lead E1.2）：夹具是当日有文件 ⇒ dir_file=4
                         and _ev22.get("dir_file") == 4 and _ev22.get("cover") == 0
                         and (_plan22.get("plan") or {}).get("tst.fundA", {})
                             .get("by_evidence", {}).get("dir_file") == 2)

                # b) apply + 只动一族
                _r22b = _me.prune_ledger(_L22, _FakeCon(), dry=False,
                                         rule="tst.fundA", now_fn=_now22,
                                         ckpt_path=_ck22, plan_path=_pl22,
                                         ledger_path=_led22p)
                _disk22 = json.loads(_led22p.read_text(encoding="utf-8"))
                _ag22 = (_r22b.get("apply_guard") or {})
                _g22b = (_r22b["removed_n"] == 2
                         and _r22b["removed"].get("tst.fundA") == [_dA22, _dB22]
                         and "tst.fundB" not in (_r22b["by_rule"] or {})
                         and _disk22["rules"]["tst.fundA"]["accepted"] == []
                         and _disk22["rules"]["tst.fundB"]["accepted"] == [_dB22, _dC22]
                         # Lead E1.3：`--apply` 只动台账 —— 越界自证必须 ok，且"改动/新增"里
                         # 只有账本自己（夹具里 led.json 是首次创建 ⇒ 落在 added 而不是 changed）
                         and _ag22.get("ok") is True
                         and {"led.json"} <= (set(_ag22.get("changed") or [])
                                              | set(_ag22.get("added") or []))
                         and _ag22.get("violations") == [])

                # c) 断点续跑：同一 ckpt 再来一次 ⇒ 全部跳过、不重复摘
                _r22c = _me.prune_ledger(_L22, _FakeCon(), dry=False,
                                         rule="tst.fundA", now_fn=_now22,
                                         ckpt_path=_ck22, plan_path=_pl22,
                                         ledger_path=_led22p)
                _g22c = (_r22c["checked"] == 0 and _r22c["skipped_done"] >= 2
                         and _r22c["removed_n"] == 0)

                # d) 禁跑窗口：一条不摘、stopped 明示
                _ck22b = _p22 / "ck_b.json"
                _L22b = _mk22([_dA22, _dB22], [_dB22, _dC22])
                _r22d = _me.prune_ledger(_L22b, _FakeCon(), dry=False,
                                         now_fn=_now22f, ckpt_path=_ck22b,
                                         plan_path=_pl22, ledger_path=_led22p)
                _g22d = (_r22d["stopped"] == "forbidden_window"
                         and _r22d["removed_n"] == 0
                         and not _r22d["finished"])

                # e) 生产账本写保护（save_ledger 结构校验）——事故那一课
                try:
                    _me.save_ledger({"rules": {"x": {"accepted": []}}})
                    _g22e = False                       # 没抛 ⇒ 保护失效
                except RuntimeError:
                    _g22e = True

                # f) dry 与 apply 的**断点文件必须分开**（共用 ⇒ dry 把日子记成
                #    "已核验" ⇒ 随后 apply 全跳过、一条不摘 = 静默假成功）
                _L22e = {"init_date": "2026-01-01",
                         "rules": {"tst.fundA": {"accepted": [], "n": 0}}}
                # 🔴 两个默认落点都必须显式改到临时目录：`plan_path` 不传 ⇒ 写**生产**
                #   `_state\原始层\_prune_plan.json`（2026-11-19 10:32 实测：每跑一次自检
                #   都在生产目录里留下 236 B 的计划文件）；`ckpt_path` 不传是**故意的**
                #   —— 本例断言的就是"默认断点长什么样"，但只**读**它的路径字符串。
                _cd = _me.prune_ledger(_L22e, _FakeCon(), dry=True,
                                       now_fn=_now22,
                                       plan_path=_p22 / "plan_f_dry.json",
                                       ledger_path=_led22p)["checkpoint"]
                _ca = _me.prune_ledger(_L22e, _FakeCon(), dry=False,
                                       now_fn=_now22,
                                       plan_path=_p22 / "plan_f_apply.json",
                                       ledger_path=_led22p)["checkpoint"]
                _g22f = (_cd != _ca and _cd != str(_me.PRUNE_CKPT)
                         and _ca == str(_me.PRUNE_CKPT))

                # g) 写前备份 + 保留 5 份（Lead `m01914` 批准项）：连写 7 次 ⇒
                #    `.bak-<时间戳>` 存在、内容是**上一版**、且只留最近 5 份
                _led22g = _p22 / "led_g.json"
                _g22g = False
                try:
                    for _i22 in range(7):
                        _me.save_ledger({"init_date": "2026-01-01",
                                         "rules": {"tst.fundA": {"accepted": [], "n": _i22}}},
                                        _led22g)
                    _baks22 = sorted(_p22.glob("led_g.json.bak-*"))
                    _prev22 = json.loads(_baks22[-1].read_text(encoding="utf-8"))
                    _g22g = (len(_baks22) == _me.LEDGER_BAK_KEEP
                             and _prev22["rules"]["tst.fundA"]["n"] == 5)  # 倒数第二版 = 第 6 次写前
                except Exception as _e22g:                   # noqa: BLE001
                    print(f"    （㉒g 异常：{_e22g}）")
                    _g22g = False
                # i) 窄口径 `days=`（2026-11-29）：只核点名的那几天，别的 accepted 一条不动；
                #    拼错/不在账本里的日子必须 **整单拒绝**（否则 removed_n=0 会被误读成已清干净）。
                _L22i = _mk22([_dA22, _dB22], [_dB22, _dC22])
                _led22i = _p22 / "led_i.json"
                _r22i = _me.prune_ledger(_L22i, _FakeCon(), dry=False,
                                         rule="tst.fundA", days=[_dB22], now_fn=_now22,
                                         ckpt_path=_p22 / "ck_i.json",
                                         plan_path=_p22 / "plan_i.json",
                                         ledger_path=_led22i)
                _disk22i = json.loads(_led22i.read_text(encoding="utf-8"))
                _r22j = _me.prune_ledger(_mk22([_dA22], [_dB22]), _FakeCon(), dry=False,
                                         rule="tst.fundA", days=["2026-01-09"],
                                         now_fn=_now22, ckpt_path=_p22 / "ck_j.json",
                                         plan_path=_p22 / "plan_j.json",
                                         ledger_path=_p22 / "led_j2.json")
                _r22k = _me.prune_ledger(_mk22([_dA22], [_dB22]), _FakeCon(), dry=True,
                                         rule="tst.fundA", days=["2026-1-2"],
                                         now_fn=_now22, ckpt_path=_p22 / "ck_k.json",
                                         plan_path=_p22 / "plan_k.json",
                                         ledger_path=_p22 / "led_k.json")
                _g22i = bool(
                    _r22i.get("days") == [_dB22]
                    and _r22i["removed_n"] == 1
                    and _r22i["removed"].get("tst.fundA") == [_dB22]
                    and _disk22i["rules"]["tst.fundA"]["accepted"] == [_dA22]   # 未被点名的留着
                    and _disk22i["rules"]["tst.fundB"]["accepted"] == [_dB22, _dC22]
                    and "不在账本 accepted 里" in str(_r22j.get("error") or "")
                    and _r22j["removed_n"] == 0 and not (_p22 / "led_j2.json").exists()
                    and "日期格式" in str(_r22k.get("error") or ""))
                _acc_i = ((_disk22i.get("rules") or {}).get("tst.fundA") or {}).get("accepted")
                print(f"  ㉒i 窄口径 --prune-day：只摘点名日 + 拼错/不在账本整单拒绝：",
                      "OK" if _g22i else
                      f"FAIL（days={_r22i.get('days')} removed={_r22i.get('removed')} "
                      f"file={_acc_i} miss={_r22j.get('error')!r} "
                      f"fmt={_r22k.get('error')!r}）")
                ok &= _g22i
                # h) 整个 ㉒ 段跑完，**生产**账本与**生产**计划文件的 (size, mtime) 都必须
                #    原样（撤掉任一 `plan_path=`/`ledger_path=` ⇒ 这里当场红）
                _g22h = (_sigP22 == _prod_sig8())
                print("  ㉒h 自检不写生产账本/生产计划文件（prune 默认落点全改临时）：",
                      "OK" if _g22h else "FAIL（有 prune_ledger 调用没传 plan_path/ledger_path）")
                ok &= bool(_g22h)
                print(f"  ㉒ prune-ledger 契约：a) dry 不写账本且计划带取证+证据分档"
                      f"（{_r22a['removed_n']} 条/{_plan22.get('total')}；"
                      f"{_ev22}）；"
                      f"b) apply 只动 {list(_r22b['by_rule'])}、越界自证 ok={_ag22.get('ok')}"
                      f"（changed={_ag22.get('changed')} added={_ag22.get('added')}"
                      f" removed={_ag22.get('removed')} 越界={_ag22.get('violations')}）；"
                      f"c) 断点续跑 checked={_r22c['checked']}/跳过 {_r22c['skipped_done']}；"
                      f"d) 禁跑窗口 stopped={_r22d['stopped'] or '-'}；"
                      f"e) 生产账本写保护；f) dry/apply 断点分开；"
                      f"g) 写前备份留 {len(_baks22)} 份/上限 {_me.LEDGER_BAK_KEEP}：",
                      "OK" if all((_g22a, _g22b, _g22c, _g22d, _g22e, _g22f, _g22g)) else
                      "FAIL（逐项 "
                      + str({k: v for k, v in zip("abcdefg",
                                                  (_g22a, _g22b, _g22c, _g22d,
                                                   _g22e, _g22f, _g22g)) if not v})
                      + "；a=dry 写了账本/计划缺取证或证据分档不对；b=越界自证不过或摘了别的族；"
                      "c=断点没生效（重复核验）；d=禁跑窗口没拦住；e=夹具能写生产账本；"
                      "f=dry 与 apply 共用断点 ⇒ 真摘会全跳过；g=写前没备份/份数超上限）")
                # 🔴 ㉒g2（2026-11-20 事故回归）：一份「历史备份」（mtime 早于保护线）
                #    放进目录后连写 8 次，让 `_prune_baks()` 有机会删它 ⇒ **必须还在**。
                import os as _os22
                _hist22 = _p22 / "led_hist.json.bak-20260101-000000"
                _hist22.write_text("{}", encoding="utf-8")
                _os22.utime(_hist22, (1767225600, 1767225600))     # 2026-01-01 00:00:00
                for _k22 in range(8):
                    _me.save_ledger({"init_date": "d", "rules": {}}, _p22 / "led_hist.json")
                _g22g2 = _hist22.exists() and _me._bak_is_recent(_hist22) is False
                print("  ㉒g2 历史备份 .bak-20260101-000000 没被当旧份删掉（保护线生效）：",
                      "OK" if _g22g2 else "FAIL")
                ok &= bool(all((_g22a, _g22b, _g22c, _g22d, _g22e, _g22f, _g22g, _g22g2)))
                # 🔴 ㉒j（2026-12-20，DEF-20261203-02）：**越界自证的可写面**
                #   旧实现把「改写」里除账本外的一切都算越界 ⇒ 只要目录里已有 .bak / checkpoint
                #   ⇒ `--apply` 永远 rc=1（2026-12-03 实测：轮转删 2 份 .bak + 改写 checkpoint）。
                #   这组：① 真跑 apply（目录里先造出 7 份 .bak + 已有 ckpt）⇒ guard 必须 ok；
                #        ② 纯函数负例：目录里多一个无关文件 / 删一个非 .bak / 改一个非白名单 ⇒ 判越界点名。
                _p22j = _p22 / "j"
                _p22j.mkdir(parents=True, exist_ok=True)
                _led22j = _p22j / "led_j.json"
                _ck22j = _p22j / "ck_j.json"
                _pl22j = _p22j / "plan_j.json"
                _ck22j.write_text('{"old": true}', encoding="utf-8")
                # 现场：目录里已有 5 份 .bak（**固定早名**，避免同秒重建同名把差异吃掉）+ 已有 ckpt
                _led22j.write_text(json.dumps(_mk22([_dA22], [_dB22]), ensure_ascii=False),
                                   encoding="utf-8")
                for _k22j in range(5):
                    (_p22j / f"led_j.json.bak-2026010{_k22j + 1}-000000").write_text(
                        "{}", encoding="utf-8")
                _baks_before = sorted(x.name for x in _p22j.glob("led_j.json.bak-*"))
                _r22j = _me.prune_ledger(_mk22([_dA22], [_dB22]), _FakeCon(), dry=False,
                                         rule="tst.fundA", days=[_dA22], now_fn=_now22,
                                         ckpt_path=_ck22j, plan_path=_pl22j,
                                         ledger_path=_led22j)
                _ag22j = _r22j.get("apply_guard") or {}
                _rmv22j = set(_ag22j.get("removed") or [])
                _chg22j = set(_ag22j.get("changed") or [])
                _g22j = bool(_r22j.get("removed_n")
                             and _ag22j.get("ok") is True
                             and (_ag22j.get("violations") or []) == []
                             and bool(_rmv22j & set(_baks_before))     # 轮转真的删了旧 .bak
                             and "ck_j.json" in _chg22j)                # checkpoint 被改写且被认
                _sjA = {"led.json": 10, "led.json.bak-20260101-000000": 5, "ck.json": 7}
                _vj_green = _me.prune_apply_violations(
                    dict(_sjA), {"led.json": 11, "ck.json": 8},
                    ledger_name="led.json", plan_name="plan.json", ckpt_name="ck.json")
                _vj_add = _me.prune_apply_violations(
                    dict(_sjA), {**_sjA, "别人.txt": 1},
                    ledger_name="led.json", plan_name="plan.json", ckpt_name="ck.json")
                _vj_del = _me.prune_apply_violations(
                    {"led.json": 10, "x.dat": 2, "ck.json": 7}, {"led.json": 11, "ck.json": 8},
                    ledger_name="led.json", plan_name="plan.json", ckpt_name="ck.json")
                _vj_chg = _me.prune_apply_violations(
                    {"led.json": 10, "y.dat": 1, "ck.json": 7}, {"led.json": 11, "y.dat": 2, "ck.json": 8},
                    ledger_name="led.json", plan_name="plan.json", ckpt_name="ck.json")
                _g22k = (_vj_green.get("ok") is True and _vj_green.get("violations") == []
                         and _vj_add.get("ok") is False
                         and any("新增 别人.txt" in x for x in _vj_add.get("violations") or [])
                         and _vj_del.get("ok") is False
                         and any("删除 x.dat" in x for x in _vj_del.get("violations") or [])
                         and _vj_chg.get("ok") is False
                         and any("改写 y.dat" in x for x in _vj_chg.get("violations") or []))
                print(f"  ㉒j 越界自证可写面：apply 带 .bak 轮转+ckpt 改写 ⇒ guard ok={_ag22j.get('ok')}"
                      f" violations={_ag22j.get('violations')}（删了 .bak={'是' if _rmv22j & set(_baks_before) else '否'}"
                      f" removed={sorted(_rmv22j)[:4]} changed={sorted(_chg22j)[:4]} n_bak_before={len(_baks_before)}"
                      f" removed_n={_r22j.get('removed_n')}）；"
                      f"纯函数 绿={_vj_green.get('ok')} 新增红={_vj_add.get('violations')} "
                      f"删除红={_vj_del.get('violations')} 改写红={_vj_chg.get('violations')}：",
                      "OK" if (_g22j and _g22k) else "FAIL（可写面没修好或负例不红）")
                ok &= bool(_g22j and _g22k)
            finally:
                _me.RULES.RULES[:] = _rules_before22
                _me.lake_idents_of_day = _real_ids22


            # ㉔ **覆盖取证预算耗尽 ⇒ 计划必须自认不完整**（2026-11-19 事故）：
            #    20:30 那次 dry 报 711 天，整段新进程扫是 1,726 天 —— 差的那 1,015 天全是
            #    「本次没证到」，可计划文件长得像完整的。`COVER_PROBE_BUDGET` 是进程级的，
            #    prune 之前的 RW-1/RW-4 已经吃掉 15,105/20,000。
            #    判据：预算被打满 ⇒ `stopped="probe_budget"`、`ffinished=False`、`budget_hit>0`；
            #          人读还要能看见「本计划不完整」（`main()` 那条 rc=1 的出口）。
            #    负例形态：把 `prune_ledger` 里 `_pb > 0 ⇒ stopped=...` 删掉 ⇒ 本项 FAIL；
            #              把 `_pb0` 快照写成 0（不减去进 prune 前的基线）⇒ 本项也 FAIL。
            _real_cof24 = _me._cover_of_file
            _pb24_before = int(_me._PROBE_STAT.get("budget_hit", 0) or 0)

            def _cof24(*_a, **_k):
                # 模拟「解析预算已耗尽」：这次解析不做、只记一次 budget_hit
                _me._PROBE_STAT["budget_hit"] = int(
                    _me._PROBE_STAT.get("budget_hit", 0) or 0) + 1
                return None

            _rB24 = {"name": "tst.budget", "domain": "crypto", "key": "",
                     "table": "", "ident_lag": "{symbol}.budget",
                     "cover_semantics": True, "cover_probe": "binance_json",
                     "cover_back_days": 3}
            _rules_before24 = list(_me.RULES.RULES)
            _ids24 = _me.lake_idents_of_day
            try:
                _me.RULES.RULES.append(_rB24)
                _d24 = "2026-02-10"
                # 邻日放**同一个 ident** 的文件 ⇒ cover_hit 才会去解它、才会撞预算钩子
                RAW.write("crypto", _d24, "AAA.budget", b'[["neighbor"]]')
                (RAW.RAW_ROOT / "crypto" / "2026-02-11").mkdir(parents=True, exist_ok=True)
                _me._DIR_CACHE.clear(); _me._COVER_CACHE.clear()
                _me.lake_idents_of_day = (
                    lambda con, key, table, date_col, day, id_col, **_kw:
                    (["AAA"] if day == "2026-02-11" else []))
                _me._cover_of_file = _cof24
                _p24 = RAW.RAW_ROOT / "p24"
                _p24.mkdir(parents=True, exist_ok=True)
                _r24 = _me.prune_ledger(
                    {"init_date": "2026-02-01", "rules": {
                        "tst.budget": {"accepted": ["2026-02-11"], "n": 1}}},
                    _FakeCon(), dry=True,
                    now_fn=(lambda: _dt8(2026, 2, 12, 21, 0, 0)),
                    ckpt_path=_p24 / "ck24.json", plan_path=_p24 / "plan24.json",
                    ledger_path=_p24 / "led24.json")
                _g24 = (_r24.get("stopped") == "probe_budget"
                        and _r24.get("finished") is False
                        and int(_r24.get("budget_hit") or 0) >= 1
                        and _r24["removed_n"] == 0)
                # 反向：**没有**预算损耗时不许报 probe_budget（否则天天假"不完整"）
                _me._cover_of_file = _real_cof24
                _me._DIR_CACHE.clear(); _me._COVER_CACHE.clear()
                _pb24_mid = int(_me._PROBE_STAT.get("budget_hit", 0) or 0)
                _r24b = _me.prune_ledger(
                    {"init_date": "2026-02-01", "rules": {
                        "tst.budget": {"accepted": ["2026-02-11"], "n": 1}}},
                    _FakeCon(), dry=True,
                    now_fn=(lambda: _dt8(2026, 2, 12, 21, 0, 0)),
                    ckpt_path=_p24 / "ck24b.json", plan_path=_p24 / "plan24b.json",
                    ledger_path=_p24 / "led24.json")
                _g24b = (_r24b.get("stopped") != "probe_budget"
                         and int(_r24b.get("budget_hit") or 0) == 0
                         and int(_me._PROBE_STAT.get("budget_hit", 0) or 0) == _pb24_mid)
                print(f"  ㉔ 覆盖取证预算耗尽：a) 预算打满 ⇒ stopped="
                      f"{_r24.get('stopped')} finished={_r24.get('finished')} "
                      f"budget_hit={_r24.get('budget_hit')}（期望 probe_budget/False/≥1）；"
                      f"b) 无损耗 ⇒ stopped={_r24b.get('stopped') or '-'} "
                      f"budget_hit={_r24b.get('budget_hit')}（期望都不报）：",
                      "OK" if (_g24 and _g24b) else
                      "FAIL（a=预算打满却报「完整计划」 ⇒ 会拿截断的计划去 apply；"
                      "b=没损耗也报不完整 ⇒ 假红）")
                ok &= bool(_g24 and _g24b)
            finally:
                _me._cover_of_file = _real_cof24
                _me.RULES.RULES[:] = _rules_before24
                _me.lake_idents_of_day = _ids24
                _me._PROBE_STAT["budget_hit"] = _pb24_before
                _me._DIR_CACHE.clear(); _me._COVER_CACHE.clear()

            # ㉓ 派生单元证据（A 方案）：拆成模块级助手，避免打桩泄漏
            ok &= _self_test_derived(tmp, d0)

            # ㉕ 取证提速的两处回归（2026-11-20 夜链任务 A）—— **都能变红**：
            #   ① `_has_prefix` 由"线性扫"改成"有序表 + 二分"：除"同集合"外还钉"只扫 1 次"，
            #      谁改回 `any(n.startswith(...))` ⇒ 计数不再增长（或改坏二分 ⇒ 集合不一致）⇒ 红；
            #   ② RW-1d 不再用 `RAW.stats()["enabled"]`（那要 stat 全部 ~90 万份文件，实测 190.0s）：
            #      口径用 `RAW.stats(<不存在域>)["enabled"]` 当 oracle（同一实现路径、不扫全树），
            #      开关两向各比一次 ⇒ 谁把口径抄歪就红。
            _d25 = "2026-03-02"
            for _nm25 in ("159001.SZ.day.bfq.____42", "159001.SZ.day.qfq.____42",
                          "510300.SH.day.bfq.____42"):
                RAW.write("pool", _d25, _nm25, b'x')
            _me._DIR_CACHE.clear()
            _saved_ps25 = dict(_me._PREFIX_STAT)
            _me._PREFIX_STAT.update({"lookups": 0, "scans": 0})
            _cases25 = [("159001.SZ.day.", True), ("510300.SH.day.", True),
                        ("159001.SZ.day.bfq", True), ("159001.SZ.day.zzz", False),
                        ("000001.SZ.day.", False), ("", True)]
            _bad25: list = []
            for _p25, _want25 in _cases25:
                _naive25 = any(n.startswith(_p25)
                               for n in _me.dir_names("pool", _d25))
                _got25 = _me._has_prefix("pool", _d25, _p25)
                if _got25 != _want25 or _got25 != _naive25:
                    _bad25.append(f"{_p25!r}: 期望 {_want25} 实得 {_got25} 朴素 {_naive25}")
            _scans25 = int(_me._PREFIX_STAT["scans"])
            _g25a = (not _bad25) and _scans25 == len(_cases25)
            print(f"  ㉕a `_has_prefix` 二分≡线性扫（{len(_cases25)} 个前缀），"
                  f"且每次判定只扫 1 个候选（实得 {_scans25}）：",
                  "OK" if _g25a else f"FAIL（{'；'.join(_bad25) or '扫描次数不是每次 1 个'}"
                                     "）")
            ok &= bool(_g25a)
            _me._PREFIX_STAT.update(_saved_ps25)
            _saved_env25 = os.environ.get(RAW.ENV_SWITCH)
            _g25b = True
            try:
                for _v25 in ("1", "0"):
                    os.environ[RAW.ENV_SWITCH] = _v25
                    if not (bool(RAW.stats("selftest25.__none__")["enabled"])
                            == _me._raw_enabled() == (_v25 == "1")):
                        _g25b = False
            finally:
                if _saved_env25 is None:
                    os.environ.pop(RAW.ENV_SWITCH, None)
                else:
                    os.environ[RAW.ENV_SWITCH] = _saved_env25
            print(f"  ㉕b `_raw_enabled()` 与 `RAW.stats()['enabled']` 同口径"
                  f"（{RAW.ENV_SWITCH}=1/0 两向各比一次）：",
                  "OK" if _g25b else "FAIL（开关口径抄歪 ⇒ RW-1d 会在关层时仍去查原始层）")
            ok &= bool(_g25b)
        finally:
            _me.lake_days = real
    finally:
        RAW.RAW_ROOT = saved_root
        globals()["LEDGER"] = saved_ledger
        try:
            _me.LEDGER = _saved_me_ledger          # noqa: F821（在 try 里赋值）
        except NameError:
            pass
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
    print("自检：" + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


# ---------------------------------------------------------------- 主流程

def _force_utf8() -> None:
    """输出流切 UTF-8（errors=replace）—— 管道 + GBK 控制台下打印 ✓ 会 UnicodeEncodeError
    （2026-10-15 实测：子代理 C 在计划任务式环境里撞到），那样整条判据会静默消失。"""
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:                                           # noqa: BLE001
            pass


def derived_thin_warns(rw1: dict) -> list[str]:
    """派生薄日的 WARN 行（`covered_symbols` 只记不判，但**必须让人看见**）。

    Lead m03625：`derived_thin_days` 不许只躺在 `--json` 里 —— 人读要有一行 WARN。
    抽成纯函数是为了能自检（㉓e），而不是把它埋在 `main()` 的 200 行装配里。
    """
    out: list[str] = []
    for name, v in (rw1 or {}).items():
        n = int((v or {}).get("derived_thin_total") or 0)
        if not n:
            continue
        ex = [{"date": x.get("date"), "covered": x.get("covered_symbols"),
               "actual": x.get("n_metrics")}
              for x in ((v or {}).get("derived_thin_days") or [])[:2]]
        out.append(f"⚠ 派生薄日 {n} 天（{name}；档数 < 派生覆盖数；逐标识证据已过）"
                   f"—— 例：{[(x['date'], x['actual'], x['covered']) for x in ex]}")
    return out


def main(argv: list[str]) -> int:
    global _ONLY_RULE
    _force_utf8()          # 🔴 必须最先：见函数 docstring 的事故注
    if "--self-test" in argv:
        return _self_test()
    as_json = "--json" in argv
    init = "--init-ledger" in argv
    prune = "--prune-ledger" in argv
    # RW-4 全扫（2026-11-19）：默认窗口化（最近 N 天 + 变更日），显式旗标才逐条核验全账本。
    full_ledger = "--full-ledger" in argv
    ledger_window = RW4_WINDOW_DAYS
    if "--ledger-window" in argv:
        _i = argv.index("--ledger-window")
        try:
            ledger_window = int(argv[_i + 1])
        except (IndexError, ValueError):
            print("✗ --ledger-window 需要整数天数", file=sys.stderr)
            return 2
    if "--only" in argv:
        i = argv.index("--only")
        _ONLY_RULE = (argv[i + 1] if i + 1 < len(argv) else None) or None
        if _ONLY_RULE:
            names = {r["name"] for r in RULES.RULES}
            if _ONLY_RULE not in names:
                print(f"✗ 未知规则 {_ONLY_RULE!r}；可用：{sorted(names)}")
                return 2
            # 🔴 2026-11-12（`DEF-20261112-08`）：横幅**必须走 stderr** —— 原来无条件 print 到
            #    stdout ⇒ `--only X --json` 的第一行是中文、第二行才是 envelope，
            #    `json.loads(stdout)` 当场 JSONDecodeError。人读照样看得见（stderr 也上屏）。
            print(f"（窄化：只跑规则 {_ONLY_RULE}；RW-2/RW-3/gpcw 跳过）", file=sys.stderr)

    ledger = load_ledger()
    con = duckdb.connect()
    # 🔴 DEF-20261130-11 ② 分段计时：全量门禁里本域是头号慢域（实测 495~900s），
    #    而"到底 RW-1 遍历贵还是 RW-2 抽样贵"以前只能从源码猜 ⇒ 把每段的墙钟打进产物，
    #    **可复算**（同一命令重跑读数 ±10%）。只加读数：不改任何判据、不改 rc。
    _T: dict[str, float] = {}
    _t_all = time.perf_counter()

    def _tm(key: str, fn):
        _t0 = time.perf_counter()
        try:
            return fn()
        finally:
            _T[key] = round(time.perf_counter() - _t0, 1)

    rw1_error = ""
    try:
        # 🔴 2026-11-19：--prune-ledger 不用 RW-1/RW-4 的结果（它自己逐条重验），
        #   而它们会把**进程级**的覆盖取证预算吃掉大头（实测 15,105/20,000）⇒
        #   prune 只剩 ~4.9k，需要新解析归档文件的日子被当成「没修复」。
        #   ⇒ prune 模式下直接跳过这两个判据（不改它们任何行为，只是不在这条路上白跑）。
        rw1 = {} if prune else _tm("rw1", lambda: check_rw1(con, ledger))
    except Exception as e:  # noqa: BLE001
        rw1_error = f"{type(e).__name__}: {e}"
        print(f"⚠️ RW-1 执行异常：{rw1_error}")
        rw1 = {}
    # `--only <规则名>` 时只跑该规则的 RW-1；其余三项跳过（窄化 = 读数窗口，不改口径）
    # 🔴 2026-11-19（预算事故同日修）：--prune-ledger 只需要账本 + con，
    #   其余判据在这条路上一律白跑，**而且同样吃覆盖取证预算**
    #   （实测：光 RW-1/RW-4 后 prune 仍不够用 ⇒ 真凶还包括 etf/RW-1d/RW-5）。
    rw2 = _tm("rw2", check_rw2) if (not _ONLY_RULE and not prune) else {}
    try:
        rw3 = _tm("rw3", lambda: check_rw3(con)) if (not _ONLY_RULE and not prune) else {}
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ RW-3 执行异常：{type(e).__name__}: {e}")
        rw3 = {}
    try:
        gpcw = _tm("gpcw", lambda: gpcw_check(con)) if (not _ONLY_RULE and not prune) else {}
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ gpcw 期判据执行异常：{type(e).__name__}: {e}")
        gpcw = {"error": f"{type(e).__name__}: {e}"}
    try:
        etf = _tm("rw1c_etf", lambda: etf_check(con)) if (not _ONLY_RULE and not prune) else {}
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ etf 逐日判据执行异常：{type(e).__name__}: {e}")
        etf = {"error": f"{type(e).__name__}: {e}"}
    # RW-1d 板块**双向**对拍（DEF-20261026-27 ③）：单向口径看不见"整块板块没入库"
    try:
        bp = _tm("rw1d_boards", lambda: board_pair_check(con)) if (not _ONLY_RULE and not prune) else {}
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ RW-1d 板块双向对拍执行异常：{type(e).__name__}: {e}")
        bp = {"error": f"{type(e).__name__}: {e}"}
    # RW-5 重建输入（DEF-20261104-07②，2026-11-05）：与 池库体检 的**同一实现**（不复制口径）
    rbi = _tm("rw5_rebuild_inputs", rebuild_inputs_check) if (not _ONLY_RULE and not prune) else {}
    stale = ({} if prune else
             _tm("rw4_ledger_stale",
                 lambda: ledger_stale(ledger, con, full=full_ledger, window_days=ledger_window)))
    _T["total"] = round(time.perf_counter() - _t_all, 1)

    if prune:
        # 🔴 2026-11-19：默认 **只出计划**（`dry`），`--apply` 才动账本。
        #    起因（`m01692`）：4,056 条陈旧 accepted 要摘，但摘账本不可逆 ⇒
        #    先落 `_prune_plan.json`（逐条 + 取证），人看过再 apply。
        apply_ = "--apply" in argv
        pr_rule = None
        if "--prune-rule" in argv:
            _j = argv.index("--prune-rule")
            pr_rule = (argv[_j + 1] if _j + 1 < len(argv) else "") or None
            if not pr_rule:
                print("✗ --prune-rule 需要规则名（如 crypto.funding）", file=sys.stderr)
                return 2
        # `--prune-day`（2026-11-29）：窄口径，只核验点名的日子（RW-4 每晚只报 1~2 条，
        # 全族扫 crypto.kline 约 11h 在 40min 静默窗口里做不完 ⇒ 判据报了没人能修）。
        # 支持逗号分隔与重复出现；格式/存在性由 prune_ledger 侧 fail-closed 校验。
        pr_days: list = []
        for _k, _a in enumerate(argv):
            if _a != "--prune-day":
                continue
            _v = (argv[_k + 1] if _k + 1 < len(argv) else "") or ""
            if not _v or _v.startswith("--"):
                print("✗ --prune-day 需要日期（YYYY-MM-DD；逗号分隔可多个）", file=sys.stderr)
                return 2
            pr_days.extend(x.strip() for x in _v.split(",") if x.strip())
        res = prune_ledger(ledger, con, dry=not apply_, rule=pr_rule,
                           days=pr_days or None)
        _scope = (f"范围 days={res.get('days')}" if res.get("days")
                  else "范围 全族")
        if res.get("error"):
            print(f"✗ 拒绝摘账本：{res['error']}")
            return 1
        if res.get("plan"):
            print(f"📋 计划（**没动账本**；{_scope}）：将摘除 {res['removed_n']} 条"
                  f"（按规则 {res['by_rule']}；**证据分档 {res.get('by_evidence')}**）；"
                  f"核验 {res['checked']} 天、"
                  f"跳过已核验 {res['skipped_done']} 天"
                  + (f"；🔴 已停手（原因 {res.get('stopped')}；禁跑窗口 {PRUNE_DEADLINE_HHMM}~{PRUNE_RESUME_HHMM}）"
                     if res.get("stopped") else "")
                  + f" → {res.get('plan_path')}")
            for name, pl in res["plan"].items():
                print(f"  {name}: {pl['n']} 条（{pl['earliest']} ~ {pl['last']}；"
                      f"取证 {pl['by_via']}；按标识 {pl.get('by_evidence')}；"
                      f"**按日 {pl.get('by_level')}**）")
            if res.get("held_n"):
                print(f"  ⚠️ 按你的口径（只摘 {list(PRUNE_MIN_LEVELS)}）：**留下 {res['held_n']} 天不摘**"
                      f"（只有 .meta 兜底的证据）："
                      f"{ {k: len(v) for k, v in (res.get('held') or {}).items()} }")
                for row in pl["detail"][:3]:
                    print(f"    - {row['date']}：{row.get('n_idents')} 个标识，"
                          f"via={row.get('via')}，**证据强度 {row.get('level')}**，"
                          f"例 {row.get('sample')}")
            print("⚠️ 本命令**没有**改账本；确认无误后加 `--apply` 才真摘。")
        else:
            _g = res.get("apply_guard") or {}
            print(f"已摘除缺口账本的**已修复**条目（{_scope}）：{res['removed_n']} 条"
                  f"（按规则 {res['by_rule']}；证据分档 {res.get('by_evidence')}）"
                  f"→ {LEDGER}；核验 {res['checked']} 天"
                  + (f"；🔴 撞禁跑窗口已停手（{PRUNE_DEADLINE_HHMM}~{PRUNE_RESUME_HHMM}），"
                     "下次接着来" if res.get("stopped") else ""))
            print(f"🧷 越界自证（`--apply` 只动台账）：目录 {_g.get('dir')} "
                  f"ok={_g.get('ok')}；改动={_g.get('changed')}；新增={_g.get('added')}；"
                  f"删除={_g.get('removed')}"
                  + (f"；🔴 越界：{_g.get('violations')}" if _g.get("violations") else ""))
            print("⚠️ 只删「该规则族的自然键/覆盖证据已齐」的条目；**没补的缺口一条不动**"
                  "（不许为了让判据变绿而批量删条目）。")
            if not _g.get("ok", True):
                print("✗ --apply 越界自证失败：台账目录出现了**计划外**的增删改 ⇒ 判红",
                      file=sys.stderr)
                return 1
        # 🔴 2026-11-19：计划被「覆盖取证预算」截断时不允许当成功返回。
        #   预算是**进程级**的，prune 之前的 RW-1/RW-4 已经吃掉大头（实测 15,105/20,000）。
        #   一旦打满，需要新解析归档文件的日子会被当成「没修复」——计划不完整，但形式上看起来像成功。
        if res.get("stopped") == "probe_budget":
            _pb = int(res.get("budget_hit", 0) or 0)
            print(f"🔴 覆盖取证预算耗尽（{_pb} 次未取证 / 上限 {COVER_PROBE_BUDGET} 次）⇒ **本计划不完整**："
                  f"部分日子只是「本次没证到」，不等于「没修复」。"
                  f"不要拿这份计划去 --apply；要么分段跑（每段一个新进程）、"
                  f"要么提高覆盖取证预算（需报老板）。", file=sys.stderr)
            return 1
        return 0

    if init:
        uncovered = uncovered_of(con, ledger)
        doc = init_ledger(uncovered)
        save_ledger(doc)
        print(f"已初始化缺口账本：{LEDGER}")
        for k, v in doc["rules"].items():
            print(f"  {k}: 接受 {v['n']} 天（{v['accepted'][0]} ~ {v['accepted'][-1]}）")
        return 0

    fails: list[str] = []
    warns: list[str] = []

    # ⚠️ RW-1 整体失败**必须判红**（2026-10-13 实测踩到）：
    #    原先把异常吞成空 dict ⇒ 报告里一条 FAIL 都没有 ⇒ 打 PASS。
    #    那是**假绿**：判据根本没跑，却显示"通过"（本仓最忌讳的一类）。
    if rw1_error:
        fails.append(f"RW-1 未能执行：{rw1_error} —— 判据没跑就不能算通过")
    for name, v in rw1.items():
        if "error" in v:
            warns.append(f"{name}: {v['error']}")
            continue
        if v["missing_days"]:
            fails.append(
                f"RW-1 {name}：{v['missing_days']} 天缺原始层"
                f"（lake {v['lake_days']} 天 / 原始层 {v['raw_days']} 天）")
        # 细判（按标识）：**独立判红**（B-01）。原先这里只看 `missing_days` ⇒ 细判算出来
        # 也没人读（就算独立触发了也是白算）——"算了不用"与"不跑"是同一种静默。
        if v.get("missing_detail_total"):
            fails.append(
                f"RW-1 {name}：{v['missing_detail_total']} 个 (交易日 × 标识) 在**对应日目录**里"
                f"没有原始层文件（候选 {v.get('detail_days', 0)} 天"
                + ("，**已截断**" if v.get("detail_days_truncated") else "") + "）"
                + f"；例：{v['missing_detail'][:3]}"
                + (f"｜另 **{v['detail_rest_mark_exempt']} 个**已由同日 REST `.funding` 载荷"
                   f"**自带 markPrice** 覆盖（字节确实在，不计缺口；见 DEF-20261202-04，"
                   f"例：{v['detail_rest_mark_examples'][:2]}）"
                   if v.get("detail_rest_mark_exempt") else ""))
        elif v.get("detail_days_truncated"):
            warns.append(f"RW-1 {name}：细判候选日超过 {DETAIL_DAY_LIMIT} 天已截断"
                         f"（detail_days={v.get('detail_days')}）—— 读数只覆盖最近这批")
        # 覆盖语义（(d)）：**被邻日/期日响应有据覆盖**的条数列为提示（不是 FAIL、也不是无声通过）——
        # 老板 2026-10-18 批准："0 的依据必须是「字节就在邻日目录、覆盖区间对得上」"，
        # 所以这条提示必须把**取证方式**（bytes=真解析过字节 / meta=只有元数据）报出来。
        # 2026-10-19 扩：候选目录补上**期日目录**（`<YYYY>-01-01` / `<YYYY-MM>-01`，窗口制落地），
        #   并把命中位置分开计数（`covered_period`）—— 取证要求没变，变的是"别处"的范围。
        if v.get("covered_elsewhere"):
            ev = v.get("covered_evidence") or {}
            warn_ev = ("bytes" if set(ev) == {"bytes"} else
                       "meta" if set(ev) == {"meta"} else str(ev))
            warns.append(
                f"RW-1 {name}：{v['covered_elsewhere']} 个 (交易日 × 标识) 的字节**在邻日/期日目录**、"
                f"覆盖区间对得上（取证 {warn_ev}"
                + (f"；其中 **{v['covered_period']} 个落在期日目录**" if v.get("covered_period") else "")
                + (f"；其中 **{v['covered_back']} 个为『更早目录覆盖』（夜盘归下一交易日）**"
                   if v.get("covered_back") else "")
                + "）—— 不算缺；例："
                f"{[(x.get('date'), x.get('ident'), x.get('bytes_in')) for x in (v.get('covered_elsewhere_examples') or [])[:2]]}")
        # ⚠️ 派生薄日（Lead m03625 定：**必须打一行 WARN**，不能只躺在 `--json` 里）：
        #    `covered_symbols` 是标量，归档晚到补拉/按窗口清理后"当日档数 < 派生覆盖数"
        #    是常态 ⇒ 不判红（逐标识仍按 `<SYM>.metrics` 字节判、真缺的会点名），
        #    但要让"下一个读日志的人"一定看得见 ⇒ 统一在 RW-1 循环之后追加（见下）。
    warns.extend(derived_thin_warns(rw1))
    for dom, v in rw2.items():
        if v.get("bad"):
            fails.append(f"RW-2 {dom}：{len(v['bad'])} 份字节不符（例：{v['bad'][:2]}）")
    # gpcw（非日频）：按**报告期**对照
    if gpcw.get("error"):
        fails.append(f"gpcw 期判据未能执行：{gpcw['error']} —— 判据没跑就不能算通过")
    elif gpcw.get("missing"):
        fails.append(f"RW-1b gpcw：{len(gpcw['missing'])} 个报告期缺原始层 zip"
                     f"（例：{gpcw['missing'][:5]}）")
    # etf（A-02）：**事实层不在 lake** ⇒ 专用判据（对照 fact/etf/etf_day 自身，逐交易日）
    if etf.get("error"):
        fails.append(f"etf 逐日判据未能执行：{etf['error']} —— 判据没跑就不能算通过")
    elif etf.get("missing_total"):
        fails.append(f"RW-1c etf：{etf['missing_total']} 个 (交易日 × ts_code) 缺原始层窗口响应"
                     f"（判 {etf['judged_days']} 天 / 查 {etf['codes_checked']} 个"
                     + ("，**已截断**" if etf.get("truncated") else "") + "）"
                     + f"；例：{etf['missing'][:3]}")
    # RW-1d 板块双向对拍（DEF-20261026-27 ③）
    if bp.get("error"):
        fails.append(f"RW-1d 板块双向对拍未能执行：{bp['error']} —— 判据没跑就不能算通过")
    elif bp.get("raw_only"):
        fails.append(
            f"RW-1d 板块双向（{bp.get('day')}）：原始层有、lake **整块没有** ⇒ 漏入库："
            + "、".join(f"{b}（原始层 {r} 只 / lake {l} 只）" for b, r, l in bp["raw_only"])
            + "；原始层板块 " + str(bp.get("raw")) + " / lake 板块 " + str(bp.get("lake")))
    elif bp.get("lake_only"):
        fails.append(
            f"RW-1d 板块双向（{bp.get('day')}）：lake 有、原始层**整块没有** ⇒ 原始层缺板块："
            + "、".join(f"{b}（原始层 {r} 只 / lake {l} 只）" for b, r, l in bp["lake_only"])
            + "；原始层板块 " + str(bp.get("raw")) + " / lake 板块 " + str(bp.get("lake")))
    # RW-5 重建输入（DEF-20261104-07②）：判据没跑 = 不能算通过（本仓口径）
    _f5, _w5 = rw5_verdict(rbi)
    fails.extend(_f5)
    warns.extend(_w5)
    for name, v in rw3.items():
        lag = v.get("lag_days")
        # 🔴 2026-10-23（DEF-20261021-05）：**整域最近 N 天全是空壳** ⇒ 直接判 FAIL。
        # 这不是"落后几天"，而是"文件存在但没有任何数据字节" —— 旧口径会把它读成 ✓ 新鲜。
        if v.get("shell_only"):
            fails.append(f"RW-3 {name}：原始层最近 {RW3_SCAN_DAYS} 个日目录里**一份非空载荷都没有**"
                         f"（{v.get('raw_note') or '全空壳'}）—— 文件存在不代表数据进湖；"
                         f"lake 已有 {v.get('lake_last') or '-'}"
                         f"（rw3 从 2026-10-23 起读应答体，不再看目录是否存在）")
            continue
        if lag is None:
            continue
        # 每规则可显式放宽容差（如东财源侧发布延迟 ⇒ `fresh_tol_days: 5`）。
        # ⚠️ 放宽必须**写在规则里并带理由**，不许在这里悄悄改常数（那是静默降级）。
        tol = FRESH_TOL_DAYS
        for r in RULES.RULES:
            if r["name"] == name and r.get("fresh_tol_days"):
                tol = int(r["fresh_tol_days"])
                break
        if lag > tol:
            warns.append(f"RW-3 {name}：原始层落后 lake {lag} 天（容差 {tol}）"
                         f"（raw {v['raw_last']} / lake {v['lake_last']}）")
        elif v.get("shell_dirs"):
            # 有真数据，但**更新的日目录是空壳** —— 不算新鲜证据，但也不必判红
            warns.append(f"RW-3 {name}：更新的 {len(v['shell_dirs'])} 个日目录是空壳"
                         f"（{'、'.join(v['shell_dirs'][-3:])}），真实数据止于 {v['raw_last']}"
                         f" —— 空壳文件不计入新鲜度")
    # RW-4 缺口账本：判红/告警文案在 `rw4_verdict()`
    # （纯函数，自检断言原文：删掉那行汇总告警就会变红）
    _rw4_fails, _rw4_warns = rw4_verdict(stale)
    fails.extend(_rw4_fails)
    warns.extend(_rw4_warns)

    n_bad = sum(len(v.get("bad", [])) for v in rw2.values())
    n_checked = sum(v.get("checked", 0) for v in rw2.values())
    n_covered = sum(int(v.get("covered_elsewhere") or 0) for v in rw1.values())
    n_covered_period = sum(int(v.get("covered_period") or 0) for v in rw1.values())
    ev_total: dict = {}
    for v in rw1.values():
        for k, n in (v.get("covered_evidence") or {}).items():
            ev_total[k] = ev_total.get(k, 0) + int(n)
    cover_stat = {"probes": _PROBE_STAT.get("parses", 0),
                  "budget_hit": _PROBE_STAT.get("budget_hit", 0),
                  "budget": COVER_PROBE_BUDGET,
                  "meta_conflict": _PROBE_STAT.get("meta_conflict", 0),
                  "covered_total": n_covered,
                  "evidence_total": dict(ev_total)}
    if cover_stat["budget_hit"]:
        warns.append(
            f"覆盖取证：达到解析上限 {COVER_PROBE_BUDGET} 份"
            f"（还有 {cover_stat['budget_hit']} 次未取证）—— 那只是「没证到」，"
            f"这些条目仍按缺报红，不放宽任何要求（要看完就提高上限重跑）")
    if cover_stat["meta_conflict"]:
        warns.append(f"覆盖取证：{cover_stat['meta_conflict']} 份的**字节与 .meta 说法冲突**"
                     f"（字节能证明覆盖、元数据说不能）—— 以字节为准，但这是个信号："
                     f"该域的 `.meta.cover` 不可信（E-05 那一类）")

    if _ONLY_RULE:
        # `DEF-20261112-08`：窄化信息必须**机器可读**（横幅已改 stderr）——
        # 否则只传来一份 JSON 的人无从知道"RW-2/RW-3/gpcw/etf/RW-5 根本没跑"。
        warns.append(f"窄化运行：只跑规则 {_ONLY_RULE}；RW-2/RW-3/gpcw/etf/RW-5 未跑，"
                     f"结论只覆盖该规则（别当成全量绿）")

    if as_json:
        # `extra.derived_thin`：派生薄日的**结构化**读数（Lead m03625 要求 —— 天数 + 样例 day
        # + covered/actual 两个数，别让人为了这行去翻整个 rw1）。与 WARN 行同源同值。
        _thin: dict = {"days": 0, "by_rule": {}, "sample": []}
        for _n, _v in rw1.items():
            _t = int(_v.get("derived_thin_total") or 0)
            if not _t:
                continue
            _thin["days"] += _t
            _thin["by_rule"][_n] = _t
            for _x in (_v.get("derived_thin_days") or []):
                if len(_thin["sample"]) < 10:
                    _thin["sample"].append({"rule": _n, "date": _x.get("date"),
                                            "covered": _x.get("covered_symbols"),
                                            "actual": _x.get("n_metrics")})
        print(json.dumps({"schema": 1, "ok": not fails,
                          "data": {"rw1": rw1, "rw2": rw2, "rw3": rw3,
                                   "rw1c_etf": etf, "rw1d_boards": bp,
                                   "rw5_rebuild_inputs": rbi, "ledger": str(LEDGER),
                                   "ledger_stale": stale, "cover_probe": cover_stat,
                                   "only_rule": _ONLY_RULE,
                                   # DEF-20261130-11 ②：分段墙钟（秒），热点归因用
                                   "timings": _T,
                                   "extra": {"derived_thin": _thin},
                                   "warns": warns},
                          "error": {"code": "raw_gap", "message": "; ".join(fails)}
                          if fails else None}, ensure_ascii=False, default=str))
        return 0 if not fails else 1

    print("原始层质检（RW-1 覆盖 / RW-1c etf / RW-2 字节 / RW-3 新鲜度 / RW-4 缺口账本"
          " / RW-5 重建输入）")
    if _ONLY_RULE:
        print(f"  窄化：只跑规则 {_ONLY_RULE}；RW-2/RW-3/gpcw/etf/RW-5 跳过（结论只覆盖该规则）")
    print(f"  原始层根：{RAW.RAW_ROOT}（开关 {'on' if RAW.stats()['enabled'] else 'off'}）")
    print(f"  RW-2 抽样校验：{n_checked} 份，不符 {n_bad} 份")
    print("  分段耗时（DEF-20261130-11）："
          + " / ".join(f"{k}={v}s" for k, v in _T.items()))
    for name, v in rw1.items():
        if "error" in v:
            print(f"  {_ljust(name, 18)} ⚠️ {v['error'][:80]}")
            continue
        if v.get("period_keyed"):
            flag = "✓" if v.get("raw_files") else "✗"
            print(f"  {_ljust(name, 18)} {flag} 非日频：落 {v.get('raw_files', 0)} 份 / "
                  f"{v.get('raw_days', 0)} 个目录（{v.get('note', '')}）")
            continue
        n_det = v.get("missing_detail_total", 0)
        flag = "✓" if (not v["missing_days"] and not n_det) else "✗"
        print(f"  {_ljust(name, 18)} {flag} lake {v['lake_days']:>5} 天 / 原始层 {v['raw_days']:>5} 天"
              f" / 缺 {v['missing_days']:>4} 天"
              + (f" / 细判缺 {n_det:>5} 个（{v.get('detail_days', 0)} 天 / "
                 f"查 {v.get('detail_idents_checked', 0):,} 个标识）"
                 if v.get("detail_days") else "")
              + (f" / **邻日有据覆盖 {v['covered_elsewhere']:,} 个**"
                 if v.get("covered_elsewhere") else "")
              + (f"（已接受存量 {v['accepted_excluded']} 天）"
                 if v["accepted_excluded"] else "")
              # 夜盘归属的**未来标签日**：不是缺口（见 split_night_label）—— 单列，等其运行日
              + (f" / 待判标签日 {','.join(v['pending_label_days'])}"
                 f"（夜盘归属下一交易日，尚未到期；不计缺）"
                 if v.get("pending_label_days") else ""))
        if n_det:
            print(f"      ✗ 例：{v['missing_detail'][:3]}")
        # 细判**空转**（= 判据没跑）：模板带非日派生占位符（`{symbol}`/`{ts_code}`）本来就该
        # 逐标识核，却一个标识都没查到 ⇒ id_col/日期归一化与表结构对不上（B-01 那一类
        # "结构上跑不到"的早期信号）。按本仓口径"判据没跑就不能算通过" ⇒ **判红**。
        if (v.get("detail_days") and not v.get("detail_idents_checked")
                and v.get("detail_placeholders")):
            fails.append(f"RW-1 {name}：细判候选 {v['detail_days']} 天却**一个标识都没查到**"
                         f"（占位符 {v['detail_placeholders']} / id_col="
                         f"{next((r.get('id_col') for r in RULES.RULES if r['name'] == name), '')!r}）"
                         f"⇒ 细判未执行，该规则的逐标识承诺**没被验证**")
    if _ONLY_RULE:
        pass                    # 窄化模式：gpcw/etf 段没跑，不打印（旧写法会 KeyError）
    elif not gpcw.get("error"):
        flag = "✓" if not gpcw.get("missing") else "✗"
        print(f"  {_ljust('gpcw（按期）', 18)} {flag} lake {gpcw['periods_in_lake']} 期 / "
              f"原始层 {gpcw['periods_have_raw']} 期 / 缺 {len(gpcw.get('missing', []))} 期")
    else:
        print(f"  {_ljust('gpcw（按期）', 18)} ⚠️ {gpcw['error'][:70]}")
    if _ONLY_RULE:
        pass
    elif etf.get("error"):
        print(f"  {_ljust('etf（逐日）', 18)} ⚠️ {etf['error'][:70]}")
    elif etf.get("skipped"):
        print(f"  {_ljust('etf（逐日）', 18)} – {etf['skipped']}")
    else:
        flag = "✓" if not etf.get("missing_total") else "✗"
        print(f"  {_ljust('etf（逐日）', 18)} {flag} since {etf.get('since') or '-'} / "
              f"判 {etf.get('judged_days', 0)} 天 / 查 {etf.get('codes_checked', 0)} 个"
              f" / 缺 {etf.get('missing_total', 0)} 个"
              + ("（**已截断**）" if etf.get("truncated") else ""))
    if _ONLY_RULE:
        pass
    elif bp.get("error"):
        print(f"  {_ljust('板块双向 RW-1d', 18)} ⚠️ {bp['error'][:70]}")
    elif bp.get("skipped"):
        print(f"  {_ljust('板块双向 RW-1d', 18)} – {bp['skipped']}")
    else:
        flag = "✓" if not (bp.get("raw_only") or bp.get("lake_only")) else "✗"
        _extra = ""
        if bp.get("raw_only"):
            _extra = " ⇒ **原始层有、lake 没有（漏入库）**：" + str(
                [(b, f"原{r}", f"湖{l}") for b, r, l in bp["raw_only"]])
        elif bp.get("lake_only"):
            _extra = " ⇒ **lake 有、原始层没有**：" + str(
                [(b, f"原{r}", f"湖{l}") for b, r, l in bp["lake_only"]])
        print(f"  {_ljust('板块双向 RW-1d', 18)} {flag} {bp.get('day')}：原始层板块 {bp.get('raw')} "
              f"/ lake 板块 {bp.get('lake')}{_extra}")
    if _ONLY_RULE:
        pass
    elif rbi.get("error"):
        print(f"  {_ljust('重建输入 RW-5', 18)} ⚠️ {rbi['error'][:70]}")
    else:
        _e5h = rbi.get("errors") or []
        print(f"  {_ljust('重建输入 RW-5', 18)} {'✗' if _e5h else '✓'} 中证调样公告："
              + (f"**{len(_e5h)} 处份数差**（详情/附件/锚点）" if _e5h
                 else "详情/附件/锚点 三族：本地份数 ≤ 原始层份数")
              + (f"；例：{_e5h[0][:90]}" if _e5h else ""))
    for name, v in rw3.items():
        if v.get("error"):
            continue
        lag = v.get("lag_days")
        if v.get("shell_only"):
            mark = "✗"                                  # 全空壳 ⇒ 判红（见 main 的 FAIL 段）
        else:
            mark = "✓" if (lag is None or lag <= FRESH_TOL_DAYS) else "⚠"
        # ⚠️ 从 2026-10-23 起这里的"原始层"= **最近一个有真数据的日**（读应答体，不看目录在不在），
        #    取证跟着打出来，读的人才不会把"空壳目录"当成数据日。
        print(f"  {_ljust(name, 18)} {mark} 新鲜度：原始层 {v['raw_last'] or '-'} / "
              f"lake {v['lake_last'] or '-'}"
              + (f"（落后 {lag} 天）" if lag is not None else "")
              + (f"｜取证 {v['raw_note']}" if v.get("raw_note") else "")
              + (f"｜空壳日目录 {len(v['shell_dirs'])} 个" if v.get("shell_dirs") else ""))
    print(f"  缺口账本：{LEDGER}"
          + (f"（init {ledger.get('init_date')}；{stale.get('total', 0)} 条"
             + (f"，陈旧 {stale['repaired_n']} 条" if stale.get("repaired_n") else "")
             + "）" if ledger else "（不存在）"))
    # 覆盖语义（(d)）的总读数：**摆在这一行**，让"某个域报 0"这件事自解释
    # （否则只看 `missing_detail_total=0` 的人无法区分"文件都在当日目录"与"字节在邻日"）。
    if n_covered or cover_stat["probes"]:
        print(f"  邻日/期日覆盖（有据）：合计 {n_covered:,} 个"
              + (f"（其中 **期日目录 {n_covered_period} 个**）" if n_covered_period else "")
              + f"｜取证方式 "
              f"{cover_stat['evidence_total'] or '-'}｜解析载荷 {cover_stat['probes']:,} 份"
              + (f"（**达上限未证 {cover_stat['budget_hit']} 次**）"
                 if cover_stat["budget_hit"] else "")
              + (f"｜字节与 .meta 冲突 {cover_stat['meta_conflict']} 处"
                 if cover_stat["meta_conflict"] else ""))
    # 2026-12-02（DEF-20261202-04）：被"REST 载荷自带 markPrice"豁免的条数**常显**。
    # 为什么不能只写在 FAIL 文案里：豁免之后 `missing_detail_total` 变 0 ⇒ 那句永远不会打印，
    # 于是"判据少报了 3,132 条"变成不可见 —— 少报也得看得见。
    _n_rest_mp = sum(int((v or {}).get("detail_rest_mark_exempt") or 0) for v in rw1.values())
    if _n_rest_mp:
        print(f"  REST 自带 markPrice（**不计缺口**）：{_n_rest_mp:,} 个 (交易日 × 标识)"
              f"｜口径：`<SYM>.funding*.gz` 载荷每行都有非空 markPrice ⇒ 字节已在 REST 通道，"
              f"由 `crypto.funding` 守（DEF-20261202-04）")
    print()
    if warns:
        print(f"⚠️ {len(warns)} 条提示：")
        for w in warns:
            print("   - " + w)
    if fails:
        print(f"判读：FAIL（{len(fails)} 条）")
        for f in fails:
            print("   ✗ " + f)
        print("\n修法：真缺口 ⇒ 跑 `%PY% scripts\\v2\\补拉原始层.py`（凌晨任务同款）；"
              "确认不补的存量 ⇒ 用 `--init-ledger` 登记进账本并写明理由。")
        print("   ⚠️ 细判（按标识）报的红**不是补拉能修的那类**：先看字节是否落在**邻日目录/"
              "请求作用域起点**（窗口制源的落地口径），再决定改落地还是登记缺口 —— "
              "登记 = 放宽，需老板批（见 `工作区\\数据层修复_20261018\\_wp_C.md`）。")
        return 1
    print("判读：PASS")
    return 0


if __name__ == "__main__":
    # ── CLI 守卫（.agents\docs\CLI接口规范.md §6；门禁「CLI 契约」域 F2/F6）──────────
    # -h/--help 打用法退 0；未知旗标 bad_args 退 2；取值旗标缺值 bad_args。
    # `_cli` 导入即做 stdout/stderr 编码兜底（GBK 管道下打 ⇒/✓ 不再崩，已知陷阱 14）。
    _KNOWN_FLAGS = ('--apply', '--full-ledger', '--init-ledger', '--json',
                    '--ledger-window', '--only', '--prune-ledger', '--prune-rule',
                    '--prune-day', '--self-test')
    _VALUE_FLAGS = ('--only', '--ledger-window', '--prune-rule', '--prune-day')
    import os as _os_q, sys as _sys_q
    _here_q = _os_q.path.dirname(_os_q.path.abspath(__file__))
    for _d_q in (_here_q, _os_q.path.dirname(_here_q)):
        if _d_q not in _sys_q.path:
            _sys_q.path.insert(0, _d_q)
    from _cli import guard_argv as _guard_q
    _guard_q(_KNOWN_FLAGS, __doc__, value_flags=_VALUE_FLAGS,
              command="原始层质检", allow_positional=False)
    sys.exit(main(sys.argv[1:]))
