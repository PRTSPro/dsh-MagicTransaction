# -*- coding: utf-8 -*-
r"""三层架构路径 **单一来源**（2026-10-17 老板令：原始层 / 事实层迁 D 盘）。

用法
====
    %PY% scripts\v2\路径.py [--json]
    自检：三层目录缺 / E 侧残留 junction / lake 不齐 ⇒ rc=1（`--json` 给 envelope）

分层与落盘位置（写死）
=======================
    E:\A-data\           仓根 —— 代码 / 文档 / 技能 / 元数据 / **业务层 ducklake\*** /
                         正文存档（ann_md·rep_md）/ 日志 / 报告 / 工作区
    D:\A-data\raw\       **原始层** —— 源返回的原样字节（.gz）。任何数据第一步只能落这里
    D:\A-data\fact\      **事实层** —— 从原始层初步清洗出来的 parquet（1min/etf/xdxr/财务…）
    E:\A-data\ducklake*  **业务层** —— 从事实层进一步清洗/计算，**计算直接取自此处**

为什么要这个模块（而不是各脚本各写一份字面量）
===============================================
2026-10-17 迁移时全仓清点：**39 个源码文件 / 78 处**直接写死了事实层或原始层的路径
（`ROOT / "parquet_v2" / ...`、`Path(r"E:\A-data\parquet_v2\...")`、SQL 里的
`read_parquet('E:/A-data/parquet_v2/...')`）。单一来源之后：改盘只改本文件。
🔴 **上面 39/78 是 2026-10-17 迁移当时的历史读数，不是现役数字** —— 现役读数会漂，别抄。
口径（2026-11-11 实测）：对 `scripts\v2\**\*.py` 全文匹配正则 `[Ee]:[\\/]+A-data`，
按文件去重后 **187 个文件 / 351 处**（绝大多数是注释、文档串、退役脚本里的历史叙述）。
复算：`%PY% -c "import re,pathlib;fs=[f for f in pathlib.Path('scripts/v2').rglob('*.py') if re.search(r'[Ee]:[\\/]+A-data',f.read_text(encoding='utf-8',errors='replace'))];print(len(fs),sum(len(re.findall(r'[Ee]:[\\/]+A-data',f.read_text(encoding='utf-8',errors='replace'))) for f in fs))"`

覆盖（环境变量）
=================
`ADATA_ROOT` / `ADATA_RAW_ROOT` / `ADATA_FACT_ROOT` —— 灾难恢复、恢复演练、异路径加载用
（把仓库或数据放到别处时不必改代码）。**fail-closed**：显式设了环境变量而目标不是目录 ⇒
**立刻抛错**，绝不静默退到默认值（静默退 = 最危险的失败形态：读错数据却不报错）。

判据
=====
`check()` 给门禁与自检用：
  · 三层目录存在；
  · **终态要求：`E:\A-data\parquet_v2` 不得是 junction**（迁移过渡态用过 junction，
    终态是代码直接指向 D —— 留着 junction 就等于"代码没改也能跑"，把漏改藏起来）。
"""
from __future__ import annotations

import os
from pathlib import Path

_DEFAULT_RAW = r"D:\A-data\raw"
_DEFAULT_FACT = r"D:\A-data\fact"


def _resolve(env: str, default: str) -> Path:
    v = os.environ.get(env)
    p = Path(v) if v else Path(default)
    if v and not p.is_dir():
        raise RuntimeError(
            f"{env}={v!r} 不是已存在的目录 —— 拒绝启动（fail-closed，见 scripts\\v2\\路径.py）"
        )
    return p


def _resolve_root() -> Path:
    """仓库根：缺省 = 本文件的上两级（scripts\\v2\\路径.py → E:\\A-data）。
    用推导而非字面量 —— 从快照恢复到别处时推导值自动跟着走；真正写死盘符的只有
    下面的两个数据层常量（D:\\A-data\\raw / fact），它们由环境变量提供逃生通道。
    """
    return _resolve("ADATA_ROOT", str(Path(__file__).resolve().parents[2]))


#: 仓库根（**数据/台账根**：代码 / 文档 / 业务层 / 正文存档 / 日志）
ROOT: Path = _resolve_root()


def _resolve_code_root() -> Path:
    """**代码根**（跑哪一份脚本）：`ADATA_CODE_ROOT` 可覆盖，**缺省 = `ROOT`**（向后兼容）。

    为什么要与 `ADATA_ROOT` 分开（2026-12-02，worktree 并行）：
    `ROOT` 同时决定「跑哪个脚本」和「台账/`_state`/数据在哪」。设 `ADATA_ROOT=<worktree>`
    ⇒ 跑的是工作树代码，但台账全空、多数域直接红；不设 ⇒ 跑的是主仓代码，**改的代码没被测到**。
    拆开后：`ADATA_CODE_ROOT=<worktree>` + `ADATA_ROOT=E:\\A-data`
    ⇒ 跑工作树代码、读主仓台账/数据、锁仍锚主仓。

    **fail-closed**：设了但不是目录 ⇒ 立刻抛错，**绝不静默退回主仓**
    （静默退回 = 最危险的失败形态：验了别的代码却报绿）。
    """
    return _resolve("ADATA_CODE_ROOT", str(ROOT))


#: 代码根（跑哪一份脚本；缺省 = `ROOT`）
CODE_ROOT: Path = _resolve_code_root()


#: 原始层：源原样字节（D 盘）
RAW_ROOT: Path = _resolve("ADATA_RAW_ROOT", _DEFAULT_RAW)
#: 事实层：初步清洗后的 parquet（D 盘）
FACT_ROOT: Path = _resolve("ADATA_FACT_ROOT", _DEFAULT_FACT)

#: 过渡期旧位置（E 侧 junction / 旧目录）—— 只给判据与迁移脚本用，**业务代码不要引用**。
LEGACY_FACT_DIR: Path = ROOT / "parquet_v2"

#: 归档区（机外可回收盘）：工作区冷却条目的去处（`scripts\v2\工作区归档.py`）。
#: 🔴 2026-10-27 加（DEF-20261026-38）：`apps\strategy\runs_lifecycle.py` 的 `--apply` 归档根
#:    原本自带一份 `G:\A-data_archive` 字面量 ⇒ 被门禁「跨盘一致性」D1 判红（新文件带盘符）。
#:    **它不跟 ROOT 走**（归档是独立盘，不是仓库的一部分），所以单独常量 + 环境变量逃生口。
ARCHIVE_ROOT: Path = Path(os.environ.get("ADATA_ARCHIVE_ROOT") or r"G:\A-data_archive")
LEGACY_FACT_DIR_BAK: Path = ROOT / "_old_parquet_v2_20261017"

#: 业务层十个在役 lake 仍在仓根下（**2026-10-17 迁移不动**；catalog.db 里硬绑绝对路径）
LAKE_KEYS = ("biz", "fin", "idx", "pools", "ind", "crypto", "ann", "rep", "fut", "tradfi")


def lake_dir(key: str) -> Path:
    """业务层 lake 目录（**目录名的唯一来源**；`biz` → `ducklake`，其余 `ducklake_<key>`）。

    🔴 **为什么例外表写在函数体内**（2026-10-28 P4）：门禁「注册表同构判据」要**静态求值**
    这个函数（`parse_py_derivation`：`exec` 函数体、命名空间只给 `Path/os/ROOT`）以核对
    "`lakedb.LAKES` 的目录 == 这里声明的目录"。引用模块级常量会让那次求值 `NameError`
    ⇒ 判据判红（实测踩到）。所以例外表**就地内联**，改这里 = 改唯一来源。

    现有例外：`crypto` → `ducklake_crypto_v2`（2026-10-28 P4 加密业务层重建后切库；
    旧库改名 `ducklake_crypto_old_20261028` **只读保留**一个月，**不是**在役 lake）。
    """
    _override = {"crypto": "ducklake_crypto_v2"}
    if key in _override:
        return ROOT / _override[key]
    return ROOT / ("ducklake" if key == "biz" else f"ducklake_{key}")


def tempdir(sub: str = "") -> Path:
    """返回**可用**的临时根（已存在；`sub` 非空时返回并创建其子目录）。

    🔴 为什么不能直接 `tempfile.mkdtemp()`（2026-10-21 实测的坑）：本机
    `%TEMP%` = `C:\\Users\\<用户>\\AppData\\Local\\Temp` 在**受限会话下不可写**
    （`PermissionError`），Python 的 `tempfile` 会**静默回退到 cwd** ⇒ 临时目录被建进
    **仓内**（实测仓根出现 `tmp*/j1_empty_*/j2_empty_*` 一类残留，且被沙箱 ACL 锁死后删不掉）。
    更糟的是 `质检\\注册表同构判据.py --self-test` 会把自己刚建的临时目录**拷进沙箱**
    ⇒ 无限套娃 ⇒ `WinError 206 文件名或扩展名太长` ⇒ 整个门禁域 rc=1。

    候选顺序（**逐个实测可写**，不是看环境变量就走）：
      1. `ADATA_TMP`（显式指定，最高优先）
      2. `%TEMP%` / `%TMP%`
      3. `E:\\A-data\\_state\\tmp`（仓内兜底；**不在** `scripts|apps|crates` 扫描面里，
         所以"自检拷自己"这类套娃在结构上不可能发生；`_state` 也不进备份硬链接）
    任何一个都不可写才抛 `RuntimeError`（fail-closed，不静默退到 cwd）。
    """
    import tempfile as _tf

    cands: list[Path] = []
    for env in ("ADATA_TMP", "TEMP", "TMP"):
        v = os.environ.get(env)
        if v:
            cands.append(Path(v))
    cands.append(ROOT / "_state" / "tmp")

    def _in_root(p: Path) -> bool:
        """候选是否落在**仓根内**（2026-10-22 加固，见 `harden_tempfile` 的 also_env 段）：
        相对路径的 env（如 `TMP=foo`）会按 **cwd** 解析，而质检/自检的 cwd 恰好是仓根
        ⇒ 探针写成功、于是它会被当成"可用临时根"返回，临时目录照样落在仓内。
        本函数的契约就是"不落仓内" ⇒ 这类候选**直接跳过**（判据见
        `工作区\\仓位契约_20261022\\_tmp_pin_judge.py` ②）。"""
        try:
            rp = p.resolve()
        except Exception:                                          # noqa: BLE001
            return True                                            # 解析不了 = 不可信
        rr = ROOT.resolve()
        return rp == rr or rr in rp.parents

    for c in cands:
        if _in_root(c):
            continue
        try:
            c.mkdir(parents=True, exist_ok=True)
            probe = c / f".w_probe_{os.getpid()}"
            probe.write_bytes(b"x")
            probe.unlink()
            return (c / sub) if sub else c
        except Exception:                                          # noqa: BLE001 -- 换下一个候选
            continue
    # 最后兜底：仓内 `_state\tmp`（**不再**交给标准库 —— 它会回退到 cwd，正是本函数的反面）
    fb = ROOT / "_state" / "tmp"
    try:
        fb.mkdir(parents=True, exist_ok=True)
        return (fb / sub) if sub else fb
    except Exception as e:                                         # noqa: BLE001
        raise RuntimeError(
            "找不到可写的临时目录（%TEMP%/%TMP% 都不可写，仓内兜底 _state\\tmp 也失败）"
            f"：{e}"
        ) from e


def harden_tempfile(*, also_env: bool = False) -> str:
    r"""把 Python 全局 `tempfile` 的默认目录钉到**可写且不落仓根**的地方（幂等，健康时零改动）。

    🔴 根因（2026-10-22 复测，stdlib 源码原话）：CPython `tempfile._candidate_tempdir_list()`
    的最后一项是 `_os.getcwd()` —— *"As a last resort, the current directory."*（本机
    `Python313\Lib\tempfile.py`）。所以本机**受限会话**下 `%TEMP%` 不可写时（PermissionError），
    `tempfile.mkdtemp()` 会**静默退到当前工作目录**；而质检/自检的 cwd 恰好是仓根 ⇒
    临时目录被建进 `E:\A-data\`。2026-10-20~22 实测仓根累积 **44 个**：
    `tmp*/`（门禁可信度自检）· `j1_empty_*/`（挂载硬编码收敛⑨）· `j2_empty_*/`（共享层边界⑪）·
    `mg_scale_*/`（apps/strategy test_manage）· `verify_live*/`（实盘只读查证）· `_ap01_*.csv`。
    其中 8 个被创建时的沙箱 ACL 锁死（非管理员读不了也删不掉）—— 见门禁「仓根洁净度」域。

    口径：
      * `gettempdir()` 落点**可写且不在仓根内** ⇒ **什么都不做**（系统默认行为/性能零变化）；
      * 否则改钉到 `tempdir()`（仓外优先，`_state\\tmp` 兜底 —— 后者不在
        `scripts|apps|crates` 扫描面里，也不会被"自检拷自己"套娃）。

    `also_env`（2026-10-22 老板批准的机制修复，**默认 False ⇒ 既有调用方零行为变化**）：
      额外把 `TMP`/`TEMP`/`TMPDIR` 三个环境变量也钉到同一根 —— **只对会 spawn 子进程的
      链入口**需要（子进程继承 env；只改 `tempfile.tempdir` 管不到它们）。
      经批准的调用方：`复盘.py`（03:00 链入口）、`回看.py`（每小时 ingest + 复盘调用）、
      `质检\\量级合理性.py` 与 `质检\\门禁可信度.py`（自检里用**无前缀** `mkdtemp()`，
      实测 2026-10-21 04:11 / 10-22 04:20 各在仓根留下 1 个 `tmpXXXX` = 「仓根洁净度」R1 那两项）。
      ⚠️ 这里**只改临时根**：不动任何判据、不动业务逻辑。

    幂等：可反复调用；返回最终生效的临时根。
    """
    import tempfile as _tf

    try:
        cur = Path(_tf.gettempdir())
    except Exception:                                              # noqa: BLE001 -- 无可用临时目录
        cur = None
    if cur is not None:
        try:
            inside_root = (
                cur.resolve() == ROOT.resolve()
                or ROOT.resolve() in cur.resolve().parents
            )
            probe = cur / f".w_probe_{os.getpid()}"
            probe.write_bytes(b"x")
            probe.unlink()
            if not inside_root:
                if also_env:
                    os.environ["TMP"] = os.environ["TEMP"] = os.environ["TMPDIR"] = str(cur)
                return str(cur)
        except Exception:                                          # noqa: BLE001 -- 换兜底
            pass
    fallback = tempdir()
    if fallback.resolve() == ROOT.resolve() or ROOT.resolve() in fallback.resolve().parents:
        # 理论上不可达（`tempdir()` 已拒收仓内候选）；留着是因为"临时根落仓内"这条
        # 是本函数存在的唯一理由 —— 宁可多一次断言，也不要静默复发。
        fallback = ROOT / "_state" / "tmp"
        fallback.mkdir(parents=True, exist_ok=True)
    _tf.tempdir = str(fallback)
    if also_env:
        os.environ["TMP"] = os.environ["TEMP"] = os.environ["TMPDIR"] = str(fallback)
    return str(fallback)


# 导入即自愈（2026-10-22）：任何 import 了本模块的进程都不会再把临时目录建进仓根。
# 健康时上面那句是"读一次 + 一次探测"，**不改任何行为**；坏了才改钉 —— 所以放在模块级安全。
harden_tempfile()


#: 正文存档（老板 2026-10-17：公告/研报等特殊数据仍留 E 盘、保持高新鲜度）
ANN_MD_ROOT: Path = ROOT / "ann_md"
REP_MD_ROOT: Path = ROOT / "rep_md"


def is_junction(p: Path) -> bool:
    """Windows 目录 junction（reparse point MOUNT_POINT）判定。

    注意 `os.path.islink()` 对 junction 返回 **False**（它不是符号链接），所以必须看
    reparse tag —— 2026-10-17 迁移期用 junction 做过过渡态，判据必须能认出它。
    """
    try:
        st = os.lstat(p)
    except OSError:
        return False
    return getattr(st, "st_reparse_tag", 0) == 0xA0000003  # IO_REPARSE_TAG_MOUNT_POINT


def check() -> dict:
    """三层就位自检（门禁 / 自检用）。返回 dict，`ok` 为总判。"""
    r = {
        "root": str(ROOT),
        "raw_root": str(RAW_ROOT),
        "fact_root": str(FACT_ROOT),
        "raw_exists": RAW_ROOT.is_dir(),
        "fact_exists": FACT_ROOT.is_dir(),
        "raw_is_junction": is_junction(RAW_ROOT),
        "fact_is_junction": is_junction(FACT_ROOT),
        "legacy_junction_dirs": [],
        "ducklake_present": [k for k in LAKE_KEYS if lake_dir(k).is_dir()],
    }
    if LEGACY_FACT_DIR.is_dir():
        for c in sorted(LEGACY_FACT_DIR.iterdir()):
            if is_junction(c):
                r["legacy_junction_dirs"].append(c.name)
    r["ok"] = bool(
        r["raw_exists"]
        and r["fact_exists"]
        and not r["raw_is_junction"]
        and not r["fact_is_junction"]
        and not r["legacy_junction_dirs"]
        and len(r["ducklake_present"]) >= 10
    )
    return r


def _main() -> int:
    import json
    import sys

    # 🔴 GBK 控制台护栏（2026-10-19 修，已知陷阱 14 的同型复发）：人读分支要打印 ✓/✗，
    # 而 Windows 计划任务与管道重定向下 stdout 是 cp936（不带 PYTHONIOENCODING）⇒
    # 直接 UnicodeEncodeError 崩在打印行上，表现为「三层架构唯一自检入口 rc=1 且无结论」。
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    r = check()
    if "--json" in sys.argv:
        print(json.dumps({"schema": 1, "ok": r["ok"], "command": "路径.check", "data": r}, ensure_ascii=False))
    else:
        print("[路径] 三层架构单一来源自检")
        print(f"  仓根     {r['root']}")
        print(f"  原始层   {r['raw_root']}  存在={'✓' if r['raw_exists'] else '✗'}  junction={'是(✗)' if r['raw_is_junction'] else '否(✓)'}")
        print(f"  事实层   {r['fact_root']}  存在={'✓' if r['fact_exists'] else '✗'}  junction={'是(✗)' if r['fact_is_junction'] else '否(✓)'}")
        print(f"  业务层   {len(r['ducklake_present'])}/10 个 lake 在仓根下")
        if r["legacy_junction_dirs"]:
            print(f"  ✗ E 侧遗留 junction {len(r['legacy_junction_dirs'])} 个（终态不得有）：{r['legacy_junction_dirs'][:5]}")
        print(f"  结论 {'OK' if r['ok'] else 'FAIL'}")
    return 0 if r["ok"] else 1


if __name__ == "__main__":
    # ── CLI 守卫（.agents\docs\CLI接口规范.md §6；门禁「CLI 契约」域 F2/F6）──────────
    # -h/--help 打用法退 0；未知旗标 bad_args 退 2。
    # 🔴 本模块是**共享层**（被 30+ 处 import）：不能 import `_cli`
    #    （门禁「共享层边界」B1：`路径` 的允许集是空集）⇒ 守卫就地实现。
    import sys as _sys_q
    # 🔴 先做编码兜底再打印 `__doc__`：本模块的 `reconfigure` 在 `_main()` 里**太晚** ——
    #    `--help` 在它之前就打 docstring，GBK 管道下遇到 ⇒/⚠ 会 UnicodeEncodeError（rc=1，
    #    2026-10-20 门禁「CLI 契约」F5 实测抓到：`路径.py --help` 打出 Traceback）。
    for _s_q in (_sys_q.stdout, _sys_q.stderr):
        try:
            _s_q.reconfigure(encoding="utf-8", errors="replace")
        except Exception:                                              # noqa: BLE001
            pass
    _KNOWN_FLAGS = ('--json',)

    def _guard_argv(argv):
        for _a in argv:
            if _a in ("-h", "--help"):
                print(__doc__)
                raise SystemExit(0)
            if _a.startswith("-") and _a not in _KNOWN_FLAGS:
                print(f"bad_args: 路径 未知参数 {_a}（--help 看用法）", file=_sys_q.stderr)
                raise SystemExit(2)
        return argv

    _guard_argv(_sys_q.argv[1:])
    raise SystemExit(_main())
