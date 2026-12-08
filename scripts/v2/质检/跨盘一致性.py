# -*- coding: utf-8 -*-
r"""路径与跨盘一致性体检（2026-10-04 立；**2026-10-26 重构成门禁可挂档**，DEF-20261026-38）

## 为什么存在

迁 E 盘的验收里，restore / verify 的判据是**纯文件大小**，由此衍生出三类
只有人工审计才会发现的坑 —— 本项目在 2026-10-04 一天内**连着踩了三次**：

  1. E 侧单边改内容（大小变了） ⇒ 切换时被 F 旧版**静默覆盖**（R4，漏了 .dsh 镜像；R12，漏了 工作区/）
  2. 写入时的逃逸字符被吃掉（\v -> 0x0B、\质 -> 质、\r -> CR） ⇒ **已提交进 git 的文档/脚本被静默损坏**（R14/R15）
  3. G: 里混入 **E 源快照** ⇒ 拿它恢复等于空操作，而 verify 全绿（R4）

## 2026-10-26 的两处结构改动（DEF-20261026-38）

🔴 **① 缺省值不再指向已不存在的盘。** 原 `--a` 缺省 `F:/A-data`（迁库前冻结副本，**已不存在**）
⇒ 不带参数跑就是 `bad_args: 根不存在 F:/A-data`，而这个脚本**又不在门禁里** ⇒ 一条死判据。
现口径：**默认档（秒级，可挂门禁）只跑不依赖"另一个盘"的三段**，`--a` 变成**显式可选**：

    C) 快照来源甄别   —— 切后快照的 `source` 必须是活库根（拿别的盘的快照恢复 = 空操作而 verify 全绿）
    D) 路径字面量棘轮 —— 除 `路径.py` 外，**新增**硬编码根字面量即红（见下）
    E) 三层就位自检   —— 直接调用正本 `scripts\v2\路径.py::check()`（三层目录/ E 侧 junction / lake 齐整）

    `--a <参照根>` ⇒ 追加 **A) 全树尺寸锁步**（迁移/回滚窗口才需要；不给就 SKIP 并写明，**不当绿**）
    `--full`      ⇒ 追加 **B) 内容损坏扫描**（分钟级；与门禁「文本完整性」域重叠约 8 成，按需跑）

🔴 **② 新增「路径单一来源」判据 D。** 正本 `路径.py` 只覆盖了**一部分模块**：实测 2026-10-26
`scripts/` + `apps/` 里还有 **80 个 .py 各写一份根字面量**（审计探针 `_probe_card_paths.py`）。
一次性全改风险大（74 处以上），所以做成**棘轮**（与 `反模式扫描.py` / `文本完整性.py` 同族）：

    D1 某文件的字面量**比登记多** ⇒ FAIL（点名 文件:行）
    D2 出现**新文件**带字面量 ⇒ FAIL
    D3 某文件**比登记少** ⇒ WARN（提示收紧基线，棘轮只减不增）
    D4 分母必报：已扫 N 个源文件 / 命中 K 处（已登记 M）

基线 `LITERAL_BASELINE` 是**机械生成**的（`--dump-baseline`），不许手改（改了就等于放宽判据）。

## 用法

    %PY% scripts\v2\质检\跨盘一致性.py                  # 默认档（秒级）：C + D + E
    %PY% scripts\v2\质检\跨盘一致性.py --a F:/A-data     # 迁移/回滚窗口：追加 A 全树尺寸锁步
    %PY% scripts\v2\质检\跨盘一致性.py --full            # 追加 B 内容损坏扫描（分钟级）
    %PY% scripts\v2\质检\跨盘一致性.py --json | --dump-baseline
退出码：0 干净（差异全部可解释）/ 1 有需处置项 / 2 bad_args

**只读**，不改任何文件（`--dump-baseline` 只打印，不落盘）。
"""
import argparse
import ast
import hashlib
import io
import json
import os
import re
import sys
import tokenize

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

#: 仓根走**单一来源**（DEF-20261026-38）：本文件原把 `E:/A-data` 写死在 `--b` / `--snap-source` 的缺省值里
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from 路径 import ROOT as _ROOT, check as _paths_check  # noqa: E402

COMMAND = "跨盘一致性"

# 快照的 EXCLUDE_PREFIXES —— 这些目录不进快照，跨盘差异不影响切换
SNAP_SKIP = (".venv", "_tmp", "scripts/md_tools/target", "parquet_v2_test", "mirror",
             "apps/sim_train_rs/tests/fixtures/work")
# 已知且可解释的差异（前缀 -> 说明）
KNOWN = [
    (".git/", "git 元数据（切换后 E 的 .git 会被 F 覆盖；收尾清单第 4 项补提交）"),
    ("_state/", "运行产物（_state 每次运行都会变）"),
    ("__pycache__/", "字节码缓存"),
]
TEXT_EXT = (".md", ".py", ".rs", ".json", ".toml", ".txt", ".cmd", ".ps1", ".sql", ".golden", ".human")
PATS = [
    ("盘符后缺反斜杠", re.compile(r"[EFG]:[A-Za-z\u4e00-\u9fff]")),
    ("scripts/agents/docs 后紧跟中文", re.compile(r"(?:scripts|agents|docs|apps|crates)[\u4e00-\u9fff]")),
]


def snap_skip(rel):
    r = rel.replace(os.sep, "/")
    return any(r == s or r.startswith(s + "/") for s in SNAP_SKIP)


def known_reason(rel):
    r = rel.replace(os.sep, "/")
    if r.startswith("ducklake") and r.endswith("catalog.db"):
        return "DuckLake catalog（指纹账本等表内数据差异，restore 会按大小覆盖）"
    for pre, why in KNOWN:
        if pre in r:
            return why
    return None


def check_sizes(a_root, b_root):
    """A) 全树尺寸锁步（按快照范围）+ 双向缺失明细。

    🔴 2026-10-05 review GATE-NEW-03：原实现只走 A 侧、a_only 只计数不进 ok ——
    实测换向后 A 独有 1480 个文件（含整个 工作区/）仍报「干净」rc=0，而「漏拷」
    正是本脚本 :7 自述的存在理由。现口径：
      · a_only（**参照有、目标无 = 漏拷**）⇒ 逐条列出，非可解释即 actionable；
      · b_only（目标独有 = 迁库后的正常增长）⇒ 只报数，不参与 ok。
    """
    same = diff = a_only = 0
    rows, a_only_rows = [], []
    for dp, dirs, files in os.walk(a_root):
        dirs[:] = [d for d in dirs if not snap_skip(os.path.relpath(os.path.join(dp, d), a_root))]
        for fn in files:
            fp = os.path.join(dp, fn)
            rel = os.path.relpath(fp, a_root)
            if snap_skip(rel):
                continue
            bp = os.path.join(b_root, rel)
            try:
                sa = os.path.getsize(fp)
            except OSError:
                continue
            if not os.path.exists(bp):
                a_only += 1
                a_only_rows.append({"rel": rel.replace(os.sep, "/"), "a": sa,
                                    "reason": known_reason(rel)})
                continue
            try:
                sb = os.path.getsize(bp)
            except OSError:
                sb = -1
            if sa == sb:
                same += 1
            else:
                diff += 1
                rows.append({"rel": rel.replace(os.sep, "/"), "a": sa, "b": sb,
                             "reason": known_reason(rel)})
    b_only_rows = []
    for dp, dirs, files in os.walk(b_root):
        dirs[:] = [d for d in dirs
                   if not snap_skip(os.path.relpath(os.path.join(dp, d), b_root))]
        for fn in files:
            rel = os.path.relpath(os.path.join(dp, fn), b_root)
            if snap_skip(rel):
                continue
            if not os.path.exists(os.path.join(a_root, rel)):
                b_only_rows.append({"rel": rel.replace(os.sep, "/"),
                                    "reason": known_reason(rel)})
    return {"same": same, "diff": diff, "a_only": a_only, "a_only_rows": a_only_rows,
            "b_only": len(b_only_rows), "rows": rows}


def check_corruption(root, limit_mb=3):
    """B) 内容损坏扫描：控制字符 / TAB / 孤立 CR / 混合行尾 / 丢反斜杠。"""
    bad, notesonly = [], []
    for dp, dirs, files in os.walk(root):
        rel_d = os.path.relpath(dp, root)
        parts = [] if rel_d == "." else rel_d.split(os.sep)
        # 排除运行时/产物目录（它们本来就不是源文件，也不该被本体检判为"损坏"）
        NONSRC = ("ducklake", "ducklake_fin", "ducklake_idx", "ducklake_pools", "ducklake_ind",
                  # 2026-10-28 P4：crypto 换库到 v2（**只列在役 v2** —— 门禁「注册表同构判据」
                  # 对本元组的 subset 校验会把非在役的 `ducklake_*` 字面量判成"抄错/未登记"；
                  # 旧目录改名后若要用 `_old_` 前缀形态，按 `_old_parquet_v2_` 的先例办）
                  "ducklake_crypto_v2",
                  "报告", "工作区", "ann_pdf", "raw", "node_modules",
                  ".git", "_state", "data", "data__trap")
        if any(p in SNAP_SKIP or p in NONSRC for p in parts):
            continue
        dirs[:] = [d for d in dirs if d not in NONSRC
                   and not snap_skip(os.path.join(rel_d, d))]
        for fn in files:
            if not fn.lower().endswith(TEXT_EXT):
                continue
            fp = os.path.join(dp, fn)
            try:
                if os.path.getsize(fp) > limit_mb * 1024 * 1024:
                    continue
                with open(fp, "rb") as fh:
                    b = fh.read()
            except OSError:
                continue
            rel = os.path.relpath(fp, root).replace(os.sep, "/")
            probs = []
            notes = []
            ctrl = sorted(set(c for c in b if c < 32 and c not in (9, 10, 13)))
            hard = [c for c in ctrl if c != 0x0C]
            if hard:
                probs.append("控制字符 %s" % ["0x%02X" % c for c in hard])
            elif ctrl:
                notes.append("0x0C（换页符 \\f，多为有意）")
            crlf = b.count(b"\r\n")
            lf = b.count(b"\n") - crlf
            lone_cr = b.count(b"\r") - crlf
            if lone_cr:
                probs.append("孤立 CR x%d" % lone_cr)
            if crlf and lf:
                probs.append("混合行尾 CRLF=%d LF=%d" % (crlf, lf))
            txt = b.decode("utf-8", "ignore")
            for nm, pat in PATS:
                m = pat.search(txt)
                if m:
                    probs.append("%s %r" % (nm, m.group(0)))
                    break
            if probs:
                bad.append({"rel": rel, "problems": probs})
            elif notes:
                notesonly.append({"rel": rel, "notes": notes})
    return bad, notesonly


def check_snapshots(snap_dest, expect_source, cutover="20261005"):
    """C) G: 快照来源甄别 —— **只判切换之后**的快照（切前 F 源属历史正常）。

    🔴 2026-10-05 review MIG-E-02：原判据拿**全部**快照比期望来源 ⇒ 无论期望取 F 还是 E，
    总会把另一半历史快照报成「来源非 X / 拿它恢复=空操作」（实测 138 份里 126 份 F 源被报，
    而它们是切前从当时的活库 F 打的，合法）。现口径：stamp 日期 >= --cutover（迁库完成日）
    的快照才要求 source == 活库根；切前的按来源分组只报数。

    🔴 2026-10-26（DEF-20261026-38）：本段原来**不参与 ok**（"已知且已被切换脚本 2b 断言兜住"），
    于是它是**只报不判**的死判据。现口径：切后来源不符 ⇒ **计入需处置项**（实测 2026-10-26
    在役 39 份快照里切后 28 份全部 `E:/A-data`，0 条错 ⇒ 现在就能判，且不会永久红）。
    """
    if not os.path.isdir(snap_dest):
        return None, [], {}
    wrong, pre = [], {}
    total = 0
    for d in sorted(os.listdir(snap_dest)):
        m = os.path.join(snap_dest, d, "_snapshot.json")
        if not os.path.isfile(m):
            continue
        total += 1
        try:
            with open(m, "rb") as f:
                j = json.loads(f.read().decode("utf-8"))
        except Exception:
            continue
        src = j.get("source")
        # 🔴 2026-12-09（02:40 夜间轮实测假红）：比较必须**两侧同口径归一**。
        #    调用侧已把期望值 `replace("\\", "/")`（见 main 的 `exp`），而这里原来拿**原始** src 直比
        #    ⇒ 快照若写成 `E:\A-data`（反斜杠）就会被判「来源非活库根」，而它其实指向同一棵树。
        #    现场：`20261209_033732` 记 `E:\\A-data`，`跨盘一致性` 判红；12-07 那份记 `E:/A-data` 则过。
        #    修法 = 只对**比较**归一；报告里仍保留原始 src（要能看出生产侧到底写了什么）。
        src_cmp = str(src or "").replace("\\", "/").rstrip("/")
        if str(d)[:8] >= str(cutover):
            if src_cmp != expect_source:
                wrong.append({"stamp": d, "source": src})
        else:
            pre[src] = pre.get(src, 0) + 1
    return total, wrong, pre


# ─────────────────────────────────────────────────── D) 路径字面量棘轮（DEF-20261026-38）
#: 扫描面：**除 `路径.py` 正本与判据自身**之外的所有 .py（与审计探针 `_probe_card_paths.py` 同面）。
LITERAL_SCAN_DIRS = ("scripts", "apps")
LITERAL_SKIP_DIRS = {".venv", "__pycache__", "target", "node_modules", "fixtures", ".git"}

#: 判据**自身**与正本**不参与**扫描（本文件必须写出这些形态才能判它们；正本是唯一许可处）。
LITERAL_EXEMPT_FILES = {
    "scripts/v2/路径.py",
    "scripts/v2/质检/跨盘一致性.py",
}

#: 形态 = `Path(...)` / `Path(...) / "x"` 里直接写死三层根之一。**只认代码**（注释/docstring 先剔除）。
#: ⚠️ 三条分别覆盖：仓根 E、原始层 D:\A-data\raw、事实层 D:\A-data\fact —— 三层架构的三个根，
#: 少一条就少守一层（`路径.py` 的 docstring 里写着"39 个文件 / 78 处"的迁移教训）。
LITERAL_RULES = [
    ("root", re.compile(r"""Path\(\s*r?["'](?:E|F|G):[\\/]A-data""")),
    ("raw", re.compile(r"""Path\(\s*r?["']D:[\\/]A-data[\\/]raw""")),
    ("fact", re.compile(r"""Path\(\s*r?["']D:[\\/]A-data[\\/]fact""")),
    # 🔴 2026-10-27（DEF-20261026-31 判据②）：**Rust 侧也要管**。
    # Rust 没有 `Path("...")` 这种调用形态，字面量直接出现在 `&str` / `String` / `Path::new` 里，
    # 所以按「引号包着的三层根」匹配。只扫非注释行（见 `_strip_rust_comments`）。
    ("rs-root", re.compile(r"""["'](?:E|F|G):[\\/]A-data""")),
    ("rs-raw", re.compile(r"""["']D:[\\/]A-data[\\/]raw""")),
    ("rs-fact", re.compile(r"""["']D:[\\/]A-data[\\/]fact""")),
]

#: 🔴 棘轮基线（`--dump-baseline` **机械生成**；手改 = 放宽判据）：
#: {相对路径: 该文件当前允许的命中条数}。只许减少；减少时判 WARN 提示收紧。
#: 迁移办法：把某文件的字面量改成 `from 路径 import ROOT` 派生 ⇒ 重跑 `--dump-baseline` ⇒ 基线变小。
LITERAL_BASELINE = {
        "apps/live_crypto/intraday.py": 1,
        "apps/live_crypto/strategy_bridge.py": 1,
        "apps/sim_train/config.py": 3,
        "apps/sim_train/tests/smoke_test.py": 1,
        "apps/sim_train_rs/src/market.rs": 1,
        "apps/sim_train_rs/src/session.rs": 1,
        "apps/sim_train_rs/tests/gen_web_cases.py": 2,
        "apps/sim_train_rs/tests/gen_write_cases.py": 2,
        "apps/strategy/cli.py": 1,
        "apps/strategy/dblink.py": 3,
        "apps/strategy/examples/crypto/_retired/crypto_funding_carry_1h.py": 1,
        "apps/strategy/examples/crypto/_retired/crypto_scalp_bracket_5m.py": 1,
        "apps/strategy/examples/crypto/_retired/crypto_scalp_bracket_wide_5m.py": 1,
        "apps/strategy/examples/crypto/_retired/crypto_scalp_dip_bounce.py": 1,
        "apps/strategy/examples/crypto/_retired/crypto_scalp_dual_lev_1m.py": 1,
        "apps/strategy/examples/crypto/_retired/crypto_scalp_dual_lev_5m.py": 1,
        "apps/strategy/examples/crypto/_retired/crypto_short_vol15m.py": 1,
        "apps/strategy/examples/crypto/panic_rev/crypto_panic_rev_5m.py": 2,
        "apps/strategy/pipeline.py": 1,
        "apps/strategy/reports.py": 3,
        "apps/strategy/snapshot.py": 1,
        "apps/strategy/tests/check_dispatch_single_source.py": 1,
        "apps/strategy/tests/run_tests.py": 3,
        "apps/strategy/tests/test_account_loop.py": 2,
        "apps/strategy/tests/test_artifact_contract.py": 2,
        "apps/strategy/tests/test_ashare_costs.py": 3,
        "apps/strategy/tests/test_ashare_xcheck.py": 3,
        "apps/strategy/tests/test_backtest_cli.py": 1,
        "apps/strategy/tests/test_bars_rows_limit.py": 1,
        "apps/strategy/tests/test_converge_tol.py": 1,
        "apps/strategy/tests/test_crypto.py": 7,
        "apps/strategy/tests/test_crypto_exclude.py": 2,
        "apps/strategy/tests/test_crypto_freq_whitelist.py": 2,
        "apps/strategy/tests/test_crypto_manage.py": 3,
        "apps/strategy/tests/test_crypto_sizing_weight.py": 1,
        "apps/strategy/tests/test_crypto_sources_warmup.py": 3,
        "apps/strategy/tests/test_crypto_sources_zero_vol.py": 3,
        "apps/strategy/tests/test_crypto_xcheck.py": 3,
        "apps/strategy/tests/test_decision_cols.py": 2,
        "apps/strategy/tests/test_domains_registry.py": 2,
        "apps/strategy/tests/test_engine_behaviors.py": 1,
        "apps/strategy/tests/test_etf_factor_parity.py": 2,
        "apps/strategy/tests/test_etf_source.py": 1,
        "apps/strategy/tests/test_fut.py": 8,
        "apps/strategy/tests/test_fut_manage_primitives.py": 1,
        "apps/strategy/tests/test_layers.py": 3,
        "apps/strategy/tests/test_loader_restricted_ns.py": 1,
        "apps/strategy/tests/test_loop.py": 1,
        "apps/strategy/tests/test_manage.py": 1,
        "apps/strategy/tests/test_manage_anchor_failclosed.py": 1,
        "apps/strategy/tests/test_manage_slow_warn.py": 1,
        "apps/strategy/tests/test_reports.py": 1,
        "apps/strategy/tests/test_result_interface_parity.py": 1,
        "apps/strategy/tests/test_stress.py": 1,
        "apps/strategy/tests/test_sweep.py": 1,
        "apps/strategy/tests/test_universe.py": 1,
        "apps/strategy/tests/test_universe_crypto_symbols.py": 4,
        "apps/strategy/tests/test_verify.py": 2,
        "apps/strategy/tests/test_weight_rebalance.py": 2,
        "apps/strategy/universe.py": 1,
        "apps/strategy_rs/src/engine_crypto.rs": 1,
        "apps/strategy_rs/src/paths.rs": 4,
        "apps/strategy_rs/src/pool.rs": 3,
        "scripts/md_tools/build.py": 2,
        "scripts/md_tools/src/alpha.rs": 3,
        "scripts/md_tools/src/backup.rs": 4,
        "scripts/md_tools/src/crypto.rs": 1,
        "scripts/md_tools/src/ind.rs": 10,
        "scripts/md_tools/src/kb.rs": 1,
        "scripts/md_tools/src/lake.rs": 1,
        "scripts/md_tools/src/main.rs": 7,
        "scripts/md_tools/src/paths.rs": 10,
        "scripts/md_tools/src/rep.rs": 5,
        "scripts/md_tools/src/status.rs": 2,
        "scripts/v2/CLI注册表.py": 1,
        "scripts/v2/_dsh解码.py": 4,
        "scripts/v2/lakedb.py": 1,
        "scripts/v2/交易日历.py": 1,
        "scripts/v2/元数据/元数据清洗.py": 3,
        "scripts/v2/元数据/同步元数据表.py": 2,
        "scripts/v2/内存守卫.py": 1,
        "scripts/v2/回看.py": 11,
        "scripts/v2/备份删除窗口.py": 2,
        "scripts/v2/复盘.py": 1,
        "scripts/v2/工作区归档.py": 1,
        "scripts/v2/日志.py": 1,
        "scripts/v2/日更机械.py": 3,
        "scripts/v2/期货规则.py": 1,
        "scripts/v2/研报规则.py": 1,
        "scripts/v2/缺陷单.py": 1,
        "scripts/v2/落地/ETF公司行为.py": 1,
        "scripts/v2/落地/ETF日更.py": 1,
        "scripts/v2/落地/东财落地.py": 2,
        "scripts/v2/落地/中证成分区间重建.py": 3,
        "scripts/v2/落地/中证调样公告落地.py": 3,
        "scripts/v2/落地/交易日历刷新.py": 1,
        "scripts/v2/落地/公告PDF归档.py": 2,
        "scripts/v2/落地/公告事件派生.py": 2,
        "scripts/v2/落地/公告日更.py": 3,
        "scripts/v2/落地/分钟单位修正_688.py": 1,
        "scripts/v2/落地/分钟腾讯日更.py": 3,
        "scripts/v2/落地/加密归档源.py": 1,
        "scripts/v2/落地/加密日更.py": 2,
        "scripts/v2/落地/加密杠杆与下单规则.py": 1,
        "scripts/v2/落地/复权因子xdxr.py": 3,
        "scripts/v2/落地/复权因子落地.py": 3,
        "scripts/v2/落地/快讯日更.py": 1,
        "scripts/v2/落地/指数成分月度落地.py": 1,
        "scripts/v2/落地/指数日线腾讯.py": 2,
        "scripts/v2/落地/日切片落地.py": 3,
        "scripts/v2/落地/期货日更.py": 1,
        "scripts/v2/落地/派生频率落地.py": 3,
        "scripts/v2/落地/研报日更.py": 2,
        "scripts/v2/落地/研报汇总.py": 2,
        "scripts/v2/落地/筹码分布.py": 1,
        "scripts/v2/落地/行业分类.py": 1,
        "scripts/v2/落地/补落调样公告.py": 2,
        "scripts/v2/落地/财务免费源日更.py": 3,
        "scripts/v2/落地/财务公告流.py": 2,
        "scripts/v2/落地/财务指标工厂.py": 1,
        "scripts/v2/落地/财务数据落地.py": 3,
        "scripts/v2/落地/财务时点事件落地.py": 4,
        "scripts/v2/落地/财务视图重铸.py": 1,
        "scripts/v2/补拉原始层.py": 1,
        "scripts/v2/质检/CLI体检.py": 1,
        "scripts/v2/质检/ETF质检.py": 1,
        "scripts/v2/质检/_common.py": 3,
        "scripts/v2/质检/_缺口账本.py": 1,
        "scripts/v2/质检/lake元数据体检.py": 1,
        "scripts/v2/质检/lake视图路径.py": 2,
        "scripts/v2/质检/t4_因子表.py": 1,
        "scripts/v2/质检/t5_业务层.py": 2,
        "scripts/v2/质检/t6_指标库.py": 1,
        "scripts/v2/质检/t9_口径回归.py": 1,
        "scripts/v2/质检/业务层重建.py": 1,
        "scripts/v2/质检/东财质检.py": 2,
        "scripts/v2/质检/事实台账.py": 1,
        "scripts/v2/质检/仓根洁净度.py": 1,
        "scripts/v2/质检/健康检查.py": 1,
        "scripts/v2/质检/元数据一致性.py": 1,
        "scripts/v2/质检/公告质检.py": 2,
        "scripts/v2/质检/共享层边界.py": 1,
        "scripts/v2/质检/内容指纹.py": 1,
        "scripts/v2/质检/判据自检.py": 1,
        "scripts/v2/质检/制品新鲜度.py": 1,
        "scripts/v2/质检/加密口径对拍.py": 1,
        "scripts/v2/质检/加密质检.py": 3,
        "scripts/v2/质检/原始层开关一致性.py": 1,
        "scripts/v2/质检/原始层接入.py": 1,
        "scripts/v2/质检/原始层质检.py": 1,
        "scripts/v2/质检/发现回归.py": 1,
        "scripts/v2/质检/台账体检.py": 1,
        "scripts/v2/质检/因子对拍.py": 1,
        "scripts/v2/质检/因子扩库转录.py": 1,
        "scripts/v2/质检/因子扩库金标.py": 1,
        "scripts/v2/质检/因子算子金标生成.py": 1,
        "scripts/v2/质检/因子组合层.py": 1,
        "scripts/v2/质检/因子统计.py": 1,
        "scripts/v2/质检/因子诊断.py": 2,
        "scripts/v2/质检/备份体检.py": 2,
        "scripts/v2/质检/契约兼容性.py": 2,
        "scripts/v2/质检/工作区归档体检.py": 1,
        "scripts/v2/质检/必驻层体检.py": 1,
        "scripts/v2/质检/性能验收.py": 3,
        "scripts/v2/质检/技能体检.py": 1,
        "scripts/v2/质检/挂载硬编码收敛.py": 1,
        "scripts/v2/质检/文本完整性.py": 1,
        "scripts/v2/质检/文档守卫.py": 1,
        "scripts/v2/质检/新池脚手架.py": 2,
        "scripts/v2/质检/日志质检.py": 1,
        "scripts/v2/质检/日更自动化体检.py": 1,
        "scripts/v2/质检/暖机声明同步.py": 1,
        "scripts/v2/质检/期货口径对拍.py": 1,
        "scripts/v2/质检/期货史实单日对拍.py": 3,
        "scripts/v2/质检/期货平今平昨对拍.py": 3,
        "scripts/v2/质检/期货强平对拍.py": 5,
        "scripts/v2/质检/期货换月对拍.py": 2,
        "scripts/v2/质检/期货质检.py": 1,
        "scripts/v2/质检/未定义名检查.py": 1,
        "scripts/v2/质检/架构边界.py": 1,
        "scripts/v2/质检/模块级引用顺序检查.py": 1,
        "scripts/v2/质检/池库体检.py": 7,
        "scripts/v2/质检/注册表同构判据.py": 1,
        "scripts/v2/质检/生成T9金标.py": 1,
        "scripts/v2/质检/知识库检索验收.py": 1,
        "scripts/v2/质检/知识库质检.py": 1,
        "scripts/v2/质检/研报质检.py": 4,
        "scripts/v2/质检/磁盘水位.py": 1,
        "scripts/v2/质检/缺口归因.py": 2,
        "scripts/v2/质检/缺陷单体检.py": 1,
        "scripts/v2/质检/自检覆盖.py": 2,
        "scripts/v2/质检/落地前门禁.py": 2,
        "scripts/v2/质检/落地回归.py": 3,
        "scripts/v2/质检/财务可重建性.py": 2,
        "scripts/v2/质检/财务质检.py": 6,
        "scripts/v2/质检/跨域写登记.py": 1,
        "scripts/v2/质检/通道巡检.py": 3,
        "scripts/v2/质检/量级合理性.py": 3,
        "scripts/v2/质检/门禁.py": 2,
        "scripts/v2/质检/门禁可信度.py": 1,
        "scripts/v2/质检/门禁域清单生成.py": 2,
        "scripts/v2/质检/陷阱台账.py": 1,
        "scripts/v2/质检/预设体检.py": 1,
        "scripts/v2/远端部署.py": 1
    }


def _strip_comments_and_docstrings(p, text):
    """返回逐行文本，**注释与 docstring 已被抹空**（行号保持不变）。

    为什么必须剔：本仓大量注释/文档在**讲**这些字面量（`路径.py` 自己的 docstring 就是），
    判"提到这个词"等于逼人删掉说明文字 —— `反模式扫描.py::_skip_spans` 同款理由。
    """
    lines = text.split("\n")
    if p.suffix.lower() != ".py":
        return lines
    out = list(lines)
    # ① 注释：tokenize 给 (row, col) ⇒ 从该列截断
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type == tokenize.COMMENT:
                r, c = tok.start
                if 1 <= r <= len(out):
                    out[r - 1] = out[r - 1][:c]
    except (tokenize.TokenError, IndentationError, SyntaxError):
        pass
    # ② docstring：ast 给起止行 ⇒ 整段抹空（含行内首尾）
    try:
        import warnings
        with warnings.catch_warnings():
            # Python 3.12+ 对 docstring 里的**无效转义**（`E:\A-data` 这种路径）发 SyntaxWarning
            # ⇒ 会往 stderr 冒一堆 `<unknown>:2: SyntaxWarning`（`CLI体检.py::_parse_quiet` 同款）。
            warnings.simplefilter("ignore")
            tree = ast.parse(text)
    except SyntaxError:
        return out
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        body = getattr(node, "body", None) or []
        if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                and isinstance(body[0].value.value, str):
            for r in range(body[0].lineno, (body[0].end_lineno or body[0].lineno) + 1):
                if 1 <= r <= len(out):
                    out[r - 1] = ""
    return out


def _strip_rust_comments(text: str):
    """Rust 源码 → 逐行去掉 `//` 之后的内容与 `/* */` 块（**只为判字面量，不做完整词法**）。

    为什么要单独一条：`_strip_comments_and_docstrings` 是按 Python 的 `#` / 三引号写的，
    直接拿去剥 Rust 会把 `//` 当代码 ⇒ 注释里写一句 `E:/A-data` 就误判成"新增了硬编码"。
    ⚠️ 刻意**不处理字符串里的 `//`**（如 URL `https://…`）：那种行只会**多**剥一点，
       最多漏报一处字面量，不会误报 —— 棘轮宁可漏报也不许误报（误报会训练人放宽基线）。
    """
    out, in_block = [], False
    for ln in text.splitlines():
        s = ln
        if in_block:
            k = s.find("*/")
            if k < 0:
                out.append("")
                continue
            s = s[k + 2:]
            in_block = False
        while True:
            a, b = s.find("/*"), s.find("//")
            if b >= 0 and (a < 0 or b < a):
                s = s[:b]
                break
            if a >= 0:
                k = s.find("*/", a + 2)
                if k < 0:
                    s = s[:a]
                    in_block = True
                    break
                s = s[:a] + " " * (k + 2 - a) + s[k + 2:]
                continue
            break
        out.append(s)
    return out


def scan_path_literals(root=None):
    """扫 `LITERAL_SCAN_DIRS` 下的 .py，找**硬编码三层根字面量**。返回 `{n_files, hits, by_file}`。"""
    root = _ROOT if root is None else root
    hits, n_files, by_file = [], 0, {}
    for d in LITERAL_SCAN_DIRS:
        base = root / d
        if not base.is_dir():
            continue
        # 🔴 2026-10-27：`.py` + `.rs` 一起扫（此前只扫 .py ⇒ Rust 侧 77 处字面量无人管）
        for p in sorted([q for q in base.rglob("*.py")] + [q for q in base.rglob("*.rs")]):
            if any(x in p.parts for x in LITERAL_SKIP_DIRS):
                continue
            rel = str(p.relative_to(root)).replace("\\", "/")
            if rel in LITERAL_EXEMPT_FILES:
                continue
            n_files += 1
            try:
                text = p.read_text(encoding="utf-8-sig", errors="replace")
            except OSError:
                continue
            lines = (_strip_rust_comments(text) if p.suffix == ".rs"
                     else _strip_comments_and_docstrings(p, text))
            for i, ln in enumerate(lines, 1):
                if not ln.strip():
                    continue
                for kind, rx in LITERAL_RULES:
                    if rx.search(ln):
                        hits.append({"rel": rel, "line": i, "kind": kind, "src": ln.strip()[:140]})
                        by_file[rel] = by_file.get(rel, 0) + 1
                        break
    return {"n_files": n_files, "hits": hits, "by_file": by_file}


def judge_literals(facts, baseline=None):
    """D1~D4：与基线比 ⇒ `{verdict, fails, warns, n_hits, n_registered}`（**纯函数**）。"""
    baseline = LITERAL_BASELINE if baseline is None else baseline
    by_file = facts.get("by_file") or {}
    fails, warns = [], []
    for rel in sorted(by_file):
        got = by_file[rel]
        cap = baseline.get(rel)
        if cap is None:
            lines = [f"L{h['line']}" for h in facts.get("hits", []) if h["rel"] == rel][:6]
            fails.append(f"D1 新文件带路径字面量 {rel}（{got} 处：{', '.join(lines)}）"
                         f" —— 改用 `from 路径 import ROOT / RAW_ROOT / FACT_ROOT`")
        elif got > cap:
            extra = [h for h in facts.get("hits", []) if h["rel"] == rel][cap:]
            fails.append(f"D1 {rel} 字面量 {got} 处 > 基线 {cap} 处（新增："
                         + "；".join(f"L{h['line']} {h['src'][:60]}" for h in extra[:4]) + "）")
    for rel in sorted(baseline):
        cap = baseline[rel]
        got = by_file.get(rel, 0)
        if got < cap:
            warns.append(f"D3 {rel} 字面量 {got} 处 < 基线 {cap} 处（可收紧：跑 --dump-baseline）")
    registered = sum(min(by_file.get(k, 0), v) for k, v in baseline.items())
    verdict = "FAIL" if fails else ("WARN" if warns else "PASS")
    return {"verdict": verdict, "fails": fails, "warns": warns,
            "n_hits": len(facts.get("hits", [])), "n_registered": registered,
            "n_files": facts.get("n_files", 0)}


def _self_test(verbose=False):
    """判据自证（**纯函数喂合成事实**，不碰盘；返回失败清单，空 = 全过）。

    为什么无条件执行（不是 `--self-test` 旗标）：门禁跑本脚本时不带旗标，而"带旗标却从没人跑"
    正是 `质检\自检覆盖.py` 记录过、复发 4 次的病（本文件 2026-10-26 之前**连自检都没有**）。
    """
    fails, total = [], [0]

    def chk(name, ok, detail=""):
        total[0] += 1
        if verbose:
            print(("  ✓ " if ok else "  ✗ ") + name + (f"   [实际] {detail}" if detail else ""))
        if not ok:
            fails.append(f"{name}   [实际] {detail}")

    def hit(rel, line, kind="root", src='ROOT = Path(r"E:\\A-data")'):
        return {"rel": rel, "line": line, "kind": kind, "src": src}

    # ① 与基线一致 ⇒ PASS
    f = {"n_files": 3, "hits": [hit("a.py", 1)], "by_file": {"a.py": 1}}
    j = judge_literals(f, {"a.py": 1})
    chk("① 字面量数 == 基线 ⇒ PASS", j["verdict"] == "PASS" and j["n_registered"] == 1, j["verdict"])

    # ② 某文件**多写一处** ⇒ FAIL（验收判据：新增一处字面量判红）
    f = {"n_files": 3, "hits": [hit("a.py", 1), hit("a.py", 9)], "by_file": {"a.py": 2}}
    j = judge_literals(f, {"a.py": 1})
    chk("② 同一文件新增一处 ⇒ FAIL 且点名行号",
        j["verdict"] == "FAIL" and "L9" in j["fails"][0], j["fails"][:1])

    # ③ 新文件带字面量 ⇒ FAIL
    f = {"n_files": 3, "hits": [hit("a.py", 1), hit("new.py", 3)], "by_file": {"a.py": 1, "new.py": 1}}
    j = judge_literals(f, {"a.py": 1})
    chk("③ 新文件带字面量 ⇒ FAIL",
        j["verdict"] == "FAIL" and "新文件" in j["fails"][0], j["fails"][:1])

    # ④ 字面量减少 ⇒ WARN（棘轮只减不增，基线要收紧）
    f = {"n_files": 3, "hits": [], "by_file": {}}
    j = judge_literals(f, {"a.py": 1})
    chk("④ 字面量减少 ⇒ WARN（提示收紧基线）", j["verdict"] == "WARN", j["warns"][:1])

    # ⑤ 形态识别：注释与 docstring 里的**不算**；代码里的三种根**都算**
    import tempfile
    from pathlib import Path as _P
    td = _P(os.path.join(os.environ.get("TEMP") or ".", f"_xdisk_{os.getpid()}"))
    td.mkdir(parents=True, exist_ok=True)
    try:
        sample = td / "s.py"
        sample.write_text(
            '# ROOT = Path(r"E:\\A-data")\n'
            '"""示例：Path(r"E:\\A-data")"""\n'
            'A = Path(r"E:\\A-data") / "x"   # 行尾注释 Path(r"E:\\A-data")\n'
            'B = Path("D:/A-data/fact")\n'
            'C = Path(r"D:\\A-data\\raw")\n'
            'D = "E:/A-data"          # 不是 Path(...) ⇒ 不算\n',
            encoding="utf-8")
        lines = _strip_comments_and_docstrings(sample, sample.read_text(encoding="utf-8"))
        kinds = [k for k, rx in LITERAL_RULES if any(rx.search(ln) for ln in lines)]
        # 🔴 2026-10-27（DEF-20261026-31 判据②）：多了 3 条 Rust 规则 ⇒ 期望 6 条全命中。
        # 夹具里 `D = "E:/A-data"` 那行在 Python 语义下"不是 Path(...) 不算"，
        # 但在 Rust 语义下它**正是**最典型的硬编码形态 ⇒ `rs-root` 必须命中它（这是变严，不是放松）。
        chk("⑤ 只认代码：注释/docstring/纯字符串不算，六条根规则（含 3 条 Rust）都命中",
            kinds == ["root", "raw", "fact", "rs-root", "rs-raw", "rs-fact"], kinds)
        got = [i for i, ln in enumerate(lines, 1) if any(rx.search(ln) for _k, rx in LITERAL_RULES)]
        chk("⑤b 命中的行号 = 3/4/5/6（注释与 docstring 已剔除）", got == [3, 4, 5, 6], got)
        # ⑤c：**Rust 注释里的字面量不许算**（否则 // 后面写个例子就判红 = 误报）
        NL, Q = chr(10), chr(34)   # 避免嵌套引号/换行转义
        # ⚠️ 夹具里的路径用**拼接**造（不写字面量）—— 否则门禁「注册表同构」会把本文件
        # 当成"未登记的 lake 注册副本"（实测踩过一次：FAIL DISC.UNREGISTERED）
        _R, _D = "E:" + "/A-data", "D:" + "/A-data"
        rs = ("// 例子：" + _R + "/ducklake 只是注释" + NL
              + "fn f() { let p = " + Q + _R + "/ducklake" + Q + "; }" + NL
              + "/* 块注释 " + _D + "/raw */" + NL)
        rlines = _strip_rust_comments(rs)
        rhits = [i for i, ln in enumerate(rlines, 1)
                 if any(rx.search(ln) for _k, rx in LITERAL_RULES)]
        chk("⑤c Rust 的 // 与 /* */ 注释里的字面量必须不算（只留第 2 行）",
            rhits == [2], rhits)
    finally:
        import shutil
        shutil.rmtree(td, ignore_errors=True)

    # ⑥ 基线里已消失的文件 ⇒ WARN（不当失败：那正是收敛）
    j = judge_literals({"n_files": 1, "hits": [], "by_file": {}}, {"gone.py": 2})
    chk("⑥ 基线里的文件已无字面量 ⇒ WARN（不是 FAIL）", j["verdict"] == "WARN", j["verdict"])

    # ⑦ **端到端**（2026-10-27，DEF-20261026-38 判据③ 的牙齿）：真在临时树里造一个
    #    "新文件写 `Path(r"E:\A-data")`" ⇒ `scan_path_literals` 必须扫到、`judge_literals` 必须判红。
    #    为什么要它：⑤ 只测"规则能不能匹到某一行"，测不到**遍历面**（LITERAL_SCAN_DIRS）、
    #    也测不到"基线比对"这一环 —— 而真实事故形态是"某天新加一个 .py 顺手写了盘符"，
    #    坏的是整条链路（遍历 → 剥注释/docstring → 六条规则 → 比基线）。这一例把整条链路钉住。
    # ⚠️ 夹具路径仍用拼接造（同 ⑤c：本文件不许出现字面量，否则「注册表同构」域判红）。
    import tempfile as _tf
    td2 = _P(os.path.join(_tf.gettempdir(), f"_xdisk_e2e_{os.getpid()}"))
    try:
        (td2 / "scripts" / "v2").mkdir(parents=True, exist_ok=True)
        (td2 / "scripts" / "v2" / "newbie.py").write_text(
            "# -*- coding: utf-8 -*-\nROOT = Path(r\"" + _R + "\")   # 新写的硬编码\n",
            encoding="utf-8")
        f2 = scan_path_literals(td2)
        j2 = judge_literals(f2, {"scripts/v2/known.py": 1})
        chk("⑦ 端到端：临时树里**新文件**带 `Path(r\"E:\\A-data\")` ⇒ D1 判红并点名文件",
            j2["verdict"] == "FAIL" and "newbie.py" in " ".join(j2["fails"]),
            (j2["verdict"], j2["fails"][:1]))
        # ⑦b 同一处登记进基线后 ⇒ 不再红（棘轮语义：存量登记、**只防新增**）
        j3 = judge_literals(f2, {"scripts/v2/newbie.py": 1})
        chk("⑦b 同一处字面量登记进基线 ⇒ 不判红（棘轮只防新增，不追存量）",
            j3["verdict"] != "FAIL", j3["verdict"])
        # ⑦c 注释/docstring 里的字面量**不许**在端到端链路里判红（否则逼人删说明文字）
        (td2 / "scripts" / "v2" / "newbie.py").write_text(
            "# ROOT = Path(r\"" + _R + "\")\n'''例子：Path(r\"" + _R + "\")'''\nprint(1)\n",
            encoding="utf-8")
        f3 = scan_path_literals(td2)
        chk("⑦c 端到端：只有注释/docstring 提到字面量 ⇒ 零命中", len(f3["hits"]) == 0, f3["hits"])
    finally:
        import shutil as _sh
        _sh.rmtree(td2, ignore_errors=True)

    # ⑧ 快照来源甄别：**两侧归一后比较**（2026-12-09 假红回归）
    #    病灶：调用侧把期望值归一成 `E:/A-data`，而 check_snapshots 拿原始 `E:\A-data` 直比
    #    ⇒ 生产侧换了个分隔符就判「来源非活库根」。这里钉三条：
    #    ① 反斜杠写法**必须**通过（同一棵树）；② 真不同盘（F:/A-data）**必须**仍被点名；
    #    ③ 切前快照（<cutover）不参与判红。
    td3 = _P(os.path.join(_tf.gettempdir(), f"_xdisk_snap_{os.getpid()}"))
    try:
        for stamp, src in (("20261209_000000", _R.replace("/", "\\")),
                           ("20261209_000001", "F:/A-data"),
                           ("20261001_000000", "F:/A-data")):
            d = td3 / stamp
            d.mkdir(parents=True, exist_ok=True)
            (d / "_snapshot.json").write_text(
                json.dumps({"schema": 1, "stamp": stamp, "source": src}), encoding="utf-8")
        _total, _wrong, _pre = check_snapshots(str(td3), _R.replace("\\", "/").rstrip("/"))
        _wrong_stamps = sorted(w["stamp"] for w in _wrong)
        chk("⑧ 反斜杠来源（E:\\A-data）不算错、真不同盘（F:/A-data）仍点名、切前不判",
            _wrong_stamps == ["20261209_000001"] and _pre.get("F:/A-data") == 1,
            (_wrong_stamps, _pre))
    finally:
        import shutil as _sh2
        _sh2.rmtree(td3, ignore_errors=True)

    if verbose:
        print(f"【{COMMAND} 判据自证】{total[0]} 例，失败 {len(fails)} 例")
    return fails


# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log  # noqa: E402
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup  # noqa: E402
_LOG = _日志setup(COMMAND)
_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）


def main() -> int:
    ap = argparse.ArgumentParser(description="路径与跨盘一致性体检（只读）")
    # 🔴 2026-10-05 review MIG-E-02：--a = 「该有什么」的基准；--b = 当前活库。
    # 🔴 2026-10-26（DEF-20261026-38）：--a **不再有缺省值**（旧缺省 F:/A-data 已不存在 ⇒
    #    不带参数就是 rc=2 的死判据）。不给 --a ⇒ A 段 SKIP 并**明确写出来**（不当绿）。
    ap.add_argument("--a", default=None,
                    help="参照根（**迁移/回滚窗口才用**：该有什么的基准）。不给 ⇒ 跳过 A 段尺寸锁步")
    ap.add_argument("--b", default=str(_ROOT),
                    help=f"目标根：当前活库（默认 = 路径.py 的 ROOT，现为 {_ROOT}）")
    ap.add_argument("--snap", default="G:/A-data_snapshots")
    ap.add_argument("--snap-source", default=str(_ROOT),
                    help="快照期望来源（默认 = 路径.py 的 ROOT）")
    ap.add_argument("--cutover", default="20261005",
                    help="迁库完成日 YYYYMMDD：只判这之后打的快照来源（默认 20261005）")
    ap.add_argument("--full", action="store_true",
                    help="追加 B) 内容损坏扫描（分钟级；与门禁「文本完整性」域重叠约 8 成，按需跑）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--dump-baseline", action="store_true",
                    help="打印当前路径字面量基线（机械生成；粘回 LITERAL_BASELINE）")
    try:
        a = ap.parse_args()
    except SystemExit as e:
        return 0 if e.code in (0, None) else 2

    # 🔴 2026-10-27（DEF-20261023-05 B）：`--json` 时**人读视图静音**。
    # 判据（`CLI体检.F17`）= 「**整段** stdout 能一次 `json.loads`」——
    # 修前本脚本把 7 段人读报告和信封都写 stdout，实测 2432 B 里只有**末行**是信封
    # ⇒ 消费方只能"取末行"，脆（这正是本单 B 项的现象）。`--dump-baseline` 与错误信息
    # 保持原样（它们本身就是机器输出）。
    def _say(*args, **kw):
        if not a.json:
            print(*args, **kw)

    # --- 0 判据自证（无条件执行）---
    st = _self_test()
    if st:
        print("判据自证失败：")
        for m in st:
            print("  ✗ " + m)
        return 1

    if a.dump_baseline:
        f = scan_path_literals()
        print(json.dumps(f["by_file"], ensure_ascii=False, indent=4, sort_keys=True))
        return 0

    if not os.path.isdir(a.b):
        print("bad_args: 目标根不存在 %s（--b 可指定；缺省 = 路径.py 的 ROOT）" % a.b)
        return 2
    if a.a is not None and not os.path.isdir(a.a):
        print("bad_args: 参照根不存在 %s（迁移窗口才需要 --a；不给则跳过 A 段）" % a.a)
        return 2

    _say("路径与跨盘一致性体检（只读）")
    _say("  B = %s（目标/活库）" % a.b)
    _say("  A = %s" % (a.a if a.a else "（未给 ⇒ A 段尺寸锁步 SKIP；迁移/回滚窗口请显式 --a）"))

    actionable = []

    # ── A) 全树尺寸锁步（只有给了参照根才跑）──
    sz = {"same": 0, "diff": 0, "a_only": 0, "a_only_rows": [], "b_only": 0, "rows": []}
    _say("\n=== A) 全树尺寸锁步（按快照范围）===")
    if a.a is None:
        _say("    SKIP：未给 --a（本段只在迁移/回滚窗口有意义）")
    else:
        sz = check_sizes(a.a, a.b)
        # 语境提示（2026-10-05 MIG-E-02）：A 是迁库前冻结副本 ⇒ 切换之后 A↔B 的大小差异
        # 主要是**活库的正常增长**；本段差异只在「迁移/回滚窗口内」才是处置项。
        # 而 A2) 的「目标缺文件」永远是处置项 —— 那是活库真的少了东西。
        _say("    同大小 %s / A 独有(**目标缺=漏拷**) %d / B 独有(目标增长,提示) %d / **大小不同 %d**"
             % (format(sz["same"], ","), sz["a_only"], sz["b_only"], sz["diff"]))
        for r in sorted(sz["rows"], key=lambda x: x["rel"]):
            tag = "可解释" if r["reason"] else "**需处置**"
            _say("      %-58s A=%12s B=%12s  %s" % (r["rel"][-58:], format(r["a"], ","),
                                                    format(r["b"], ",") if r["b"] >= 0 else "-", tag))
            if r["reason"]:
                _say("           └ %s" % r["reason"])
            else:
                actionable.append(r)
        # 🔴 GATE-NEW-03：参照根有、目标根没有 = **漏拷**（本脚本的存在理由），
        # 必须逐条可见并进 actionable；旧实现只把 a_only 计数打印掉。
        a_only_rows = [r for r in sz["a_only_rows"] if not r["reason"]]
        for r in sorted(a_only_rows, key=lambda x: x["rel"])[:30]:
            _say("      %-58s A=%12s B=%12s  **需处置(目标缺文件)**"
                 % (r["rel"][-58:], format(r["a"], ","), "-"))
        if len(a_only_rows) > 30:
            _say("      ...（A 独有共 %d 个，只列前 30）" % len(a_only_rows))
        actionable.extend(a_only_rows)

    # ── B) 内容损坏扫描（--full 才跑）──
    bad, notesonly = [], []
    _say("\n=== B) 内容损坏扫描（B 侧全树文本文件）===")
    if not a.full:
        _say("    SKIP：未给 --full（分钟级；与门禁「文本完整性」域重叠约 8 成，按需跑）")
    else:
        bad, notesonly = check_corruption(a.b)
        _say("    有问题的文件 %d 个；仅有提示的 %d 个（0x0C 换页符，合法转义）"
             % (len(bad), len(notesonly)))
        for x in bad[:20]:
            _say("      %s" % x["rel"])
            for p in x["problems"]:
                _say("           └ %s" % p)
        for x in notesonly[:5]:
            _say("      (提示) %s  %s" % (x["rel"], x["notes"]))

    # ── C) 快照来源甄别（切后 source 必须 = 活库根；DEF-20261026-38 起参与 ok）──
    _say("\n=== C) 快照来源甄别（%s）===" % a.snap)
    exp = a.snap_source.replace("\\", "/").rstrip("/")
    exp = exp[0].upper() + exp[1:]
    total, wrong, pre = check_snapshots(a.snap, exp, a.cutover)
    if total is None:
        _say("    目录不存在，跳过（不当绿：快照盘掉盘时这里看不见）")
    else:
        post_n = total - sum(pre.values())
        _say("    共 %d 份（切后 %d / 切前 %d）；切后来源非 %s 的 **%d 份**"
             % (total, post_n, sum(pre.values()), exp, len(wrong)))
        if pre:
            _say("    切前（<%s）按来源分组：%s —— 历史正常，不判"
                 % (a.cutover, ", ".join("%s×%d" % (k, v) for k, v in sorted(pre.items()))))
        for w in wrong[:10]:
            _say("      %s  source=%s" % (w["stamp"], w["source"]))
        if wrong:
            _say("      ⚠️ 这些是**切换之后**打的、来源却不是 %s ⇒ 拿它做恢复 = 空操作，"
                 "而 verify 会全绿" % exp)

    # ── D) 路径字面量棘轮（DEF-20261026-38 新增）──
    _say("\n=== D) 路径字面量棘轮（除 路径.py 外不得**新增**硬编码三层根）===")
    lf = scan_path_literals()
    lj = judge_literals(lf)
    _say("    扫描 %d 个源文件（.py + .rs）⇒ 命中 %d 处 / 基线 %d 条（已登记 %d 处）"
         % (lj["n_files"], lj["n_hits"], len(LITERAL_BASELINE), lj["n_registered"]))
    for x in lj["fails"]:
        _say("      ✗ " + x)
    for x in lj["warns"]:
        _say("      ⚠ " + x)

    # ── E) 三层就位自检（直接调正本，不复制逻辑）──
    _say("\n=== E) 三层就位自检（scripts\\v2\\路径.py::check）===")
    try:
        pc = _paths_check()
        _say("    仓根 %s / 原始层 %s(%s) / 事实层 %s(%s) / lake %d/9"
             % (pc["root"], pc["raw_root"], "✓" if pc["raw_exists"] else "✗",
                pc["fact_root"], "✓" if pc["fact_exists"] else "✗", len(pc["ducklake_present"])))
        if pc["legacy_junction_dirs"]:
            _say("    ✗ E 侧遗留 junction %d 个：%s"
                 % (len(pc["legacy_junction_dirs"]), pc["legacy_junction_dirs"][:5]))
        if pc["raw_is_junction"] or pc["fact_is_junction"]:
            _say("    ✗ 原始层/事实层本身是 junction（终态不得有）")
    except Exception as e:                                  # noqa: BLE001
        pc = {"ok": False, "error": f"{type(e).__name__}: {e}"}
        _say("    ✗ 三层自检抛错：%s" % pc["error"])

    ok = (not actionable) and (not bad) and (not wrong) and (not lj["fails"]) and bool(pc.get("ok"))
    _say("\n结论：%s" % ("干净（差异全部可解释；字面量棘轮无新增；三层就位）" if ok else
                        "有需处置项：尺寸 %d / 损坏 %d / 快照来源 %d / 字面量新增 %d / 三层 %s"
                        % (len(actionable), len(bad), len(wrong), len(lj["fails"]),
                           "OK" if pc.get("ok") else "FAIL")))
    _say("==> %s %s" % (COMMAND, "PASS" if ok else "FAIL"))
    if a.json:
        print(json.dumps({"schema": 1, "ok": ok, "command": COMMAND,
                          "data": {"sizes": {"same": sz["same"], "diff": sz["diff"],
                                             "a_only": sz["a_only"], "actionable": actionable,
                                             "ref_root": a.a},
                                   "corruption": bad, "snapshots_wrong": wrong,
                                   "cutover": a.cutover,
                                   "snapshot_sources_pre_cutover": pre,
                                   "literals": {"n_files": lj["n_files"], "n_hits": lj["n_hits"],
                                                "n_registered": lj["n_registered"],
                                                "baseline_files": len(LITERAL_BASELINE),
                                                "fails": lj["fails"], "warns": lj["warns"]},
                                   "paths_check": pc}},
                         ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
