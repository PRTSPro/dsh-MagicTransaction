# -*- coding: utf-8 -*-
r"""全项目统一门禁（2026-10-01 全项目 review #28 新增）

**问题**：项目原有门禁只覆盖数据层（`质检\run_all.py` 的 T1~T10），而策略层 / 池层 /
技能体系 / 挂载层各有自己的体检脚本，**没有统一入口、也没有调用方** —— 跑不跑全靠记性，
"体检 0 硬失败"这种判据容易被漏掉（本轮 review 就发现测试入口长期只跑 1/5 个文件）。

**本脚本**：把各域的门禁串成**一条命令**，逐域给结论与退出码，任一硬失败即整体 rc=1。
判据全部复用既有脚本（不重造口径），只是补齐"统一入口 + 退出码"。

用法（🔴 **2026-11-03 起：无旗标不再等于全量**，老板令「改到哪个就跑哪个」）：
    python scripts\v2\质检\门禁.py --affect <改动路径> [更多路径...]   # ★ 默认档（≈1 min）
    python scripts\v2\质检\门禁.py --sec                    # 只改文档/技能/预设（秒级~1min）
    python scripts\v2\质检\门禁.py --dev                    # 改了代码（结构+代码档）
    python scripts\v2\质检\门禁.py --only <域名子串>          # 只跑某个域（如 --only 复盘域）
    python scripts\v2\质检\门禁.py --full --yes             # 全量（交付/验收唯一有效档，**必须显式确认**）
    python scripts\v2\质检\门禁.py --dry-run --full         # 只看计划与预估耗时，一个域都不跑
    python scripts\v2\质检\门禁.py --status                 # 只看各域上次真跑台账（不跑域）
    python scripts\v2\质检\门禁.py --json ...               # 机器接口（envelope schema=1）
  · **无档位 ⇒ 拒绝执行（rc=2）**：打印中文警告 + 正确用法，**不启动任何域**，
    **不许静默降级成 --dev/--sec**（降级 = 该跑的域没跑 = 假绿，比浪费更糟）。
  · **全量必须显式**：`--full` + 确认凭据（`--yes`，或 tty 下交互输入 yes）；
    **非 tty 且没有 --yes ⇒ fail-closed 拒绝**（"问不出来就当同意"是事故）。
  · `--fast` 是**历史旗标**（只跳 T1~T10 ≈ 全量），单独给同样被拒；只能跟档位一起用
    （日更配方 ⑩d = `--full --yes --fast`，因为 ⑩a 已单独跑过 T1~T10）。
退出码：0 全过 / 1 有域失败 / 2 bad_args（含「没给档位」「--full 未确认」「--affect 路径无效」）
         / **4 有域「未跑完」（rc=4 PARTIAL，不是失败）**
         —— 4 是 2026-10-27 新增的一档（DEF-20261026-23 ②）：把「没跑完」与「失败」分开，
         **不返回 0**（只做三成不许报成功），也**不把失败降级成 4**（失败仍 1）。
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
#: 仓根：`ADATA_ROOT` 可覆盖（2026-11-11 加，与 `路径.py` / `自检覆盖.py` / `判据自检.py` 同款约定）。
#:
#: 为什么：GATES 的每条命令、`cwd`、`--affect` 的路径校验都从 ROOT 派生。写死 `E:\A-data` ⇒
#: 在 git worktree（并行缺陷单清理）里跑 `--affect scripts/v2/宽度.py` 会 fail-closed 报
#: 「路径不存在」（它去主仓找），于是工作树里的改动**一条域都验不了**。
#: ⚠️ 注意：本脚本的 ROOT 只管「选哪些域 / 路径存不存在」；域子进程里的脚本多数**自己**
#: 写死 `E:\A-data` ⇒ 工作树里跑出的域判词仍可能读主仓数据，读数要按「环境」解释（见报告）。
ROOT = Path(os.environ.get("ADATA_ROOT") or r"E:\A-data")


#: **代码根**（跑哪一份脚本）：`ADATA_CODE_ROOT` 可覆盖，缺省 = `ROOT`（向后兼容）。
#: 2026-12-02（worktree 并行，老板令）：把「跑哪份代码」与「台账/数据/锁在哪」拆开 ——
#: `ADATA_CODE_ROOT=E:\A-data-wt\<lane>` + `ADATA_ROOT=E:\A-data`
#: ⇒ GATES 的 argv/cwd 指向工作树，数据/台账/`_LOCK` 仍在主仓。
#: fail-closed：设了但不是目录 ⇒ **拒绝启动**，绝不静默退回主仓（否则验的是别的代码却报绿）。
_CODE_ROOT_ENV = os.environ.get("ADATA_CODE_ROOT")
if _CODE_ROOT_ENV:
    CODE_ROOT = Path(_CODE_ROOT_ENV)
    if not CODE_ROOT.is_dir():
        raise SystemExit(
            "ADATA_CODE_ROOT=%r 不是已存在的目录 —— 拒绝启动（fail-closed，见 scripts\\v2\\路径.py）"
            % _CODE_ROOT_ENV
        )
else:
    CODE_ROOT = ROOT


def _safe_tmp_root() -> str:
    """给本进程与**全部域子进程**钉一个可用临时根（2026-10-22）。

    起因：本机受限会话下 `%TEMP%` 不可写 ⇒ CPython `tempfile` 的候选表最后一项是 cwd
    ⇒ `mkdtemp()` 把临时目录建进仓根（实测 3 天积累 44 个 `tmp*/j1_empty_*/j2_empty_*/…`）。
    门禁是这些自检的**唯一集中入口**，所以在这里一次性钉住：子进程继承 env + 本进程
    `tempfile.tempdir` 也改钉（`TemporaryFile()` 捕获输出同受益）。
    判据 = 门禁「仓根洁净度」域（`质检\\仓根洁净度.py`）。
    """
    d = ROOT / "_state" / "tmp"
    try:
        d.mkdir(parents=True, exist_ok=True)
        p = d / f".w_probe_{os.getpid()}"
        p.write_bytes(b"x")
        p.unlink()
        return str(d)
    except OSError:
        return tempfile.gettempdir()


_SAFE_TMP = _safe_tmp_root()
os.environ["TMP"] = os.environ["TEMP"] = os.environ["TMPDIR"] = _SAFE_TMP
tempfile.tempdir = _SAFE_TMP


def _is_reparse(p: Path) -> bool:
    """junction / symlink 判定（`os.path.islink` 对 junction 返回 False，见「仓根洁净度」的教训）。

    ⚠️ `_state\\tmp` 里理论上不该有 junction，但**一次误落就能让 `rmtree` 穿透到链接目标**
    （`工作区\\回测runs` ⇒ `G:\\A-data_archive\\...` 的实体）。所以这里宁可不删，也不穿透。
    """
    try:
        if os.path.islink(p):
            return True
        return bool(getattr(os.lstat(p), "st_reparse_tag", 0))
    except OSError:
        return False


def _rm_entry(p: Path) -> None:
    """删一个条目；**失败就抛**（🔴 DEF-20261103-15：`ignore_errors=True` 吞掉异常 + 照样 `n += 1`
    就是"报已回收 29 个、一个都没删"的根因）。"""
    import shutil

    if p.is_dir() and not _is_reparse(p):
        shutil.rmtree(p)                      # 逐层真删；失败抛 PermissionError / OSError
    else:
        p.unlink()


def _err_kind(e: BaseException) -> str:
    """失败归因（DEF-20261103-15 反方考量 ①：**"被占用"与"ACL 拒绝"要分开**）。

    🔴 **顺序有意义**：Windows 的共享冲突（`WinError 32`）在本机实测也是 `PermissionError`
    （`PermissionError: [WinError 32] 另一个程序正在使用此文件`）⇒ 必须先看 `winerror`，
    否则"下次再清"会被误报成"要人管"，反之亦然。
    """
    if getattr(e, "winerror", None) in (32, 33):
        return "in_use"                       # 别的进程还持着 ⇒ 下次再清，不需要人管
    if isinstance(e, PermissionError):
        return "acl_denied"                   # ACL 拒绝（实测 `_state\\tmp` 306 个 DIR 是这种）⇒ 要人管
    return "other"


def _sweep_tree(d: Path, days: float, *, deleter=None, now: float | None = None) -> dict:
    """按年龄回收 `d` 的**一层**条目，并**如实记账**（DEF-20261103-15 的修复本体）。

    三条口径（每条都对应一次事故）：

    1. **只统计真删掉的**：删完**回读** `p.exists() is False` 才 `reclaimed += 1`；
       `shutil.rmtree(ignore_errors=True)` **一律不用**（它让"删失败"与"删成功"长得一样）。
    2. **失败要分因**：`in_use`（WinError 32，下次再清）/ `acl_denied`（PermissionError，要人管）
       / `other`。计数与首个错误原因一起返回 ⇒ 调用方**必须**把失败数打出来。
    3. **junction/symlink 不碰**：记 `skipped_reparse`（穿透会删掉链接目标的真身）。

    `deleter` 是**自检注入点**（`_self_test` ⑪ 用它造一个"必然删不掉"的条目，
    证明"删不掉 ⇒ 不计入已回收"）；生产路径恒为 `_rm_entry`。

    返回：`{root, exists, scanned, young, older, reclaimed, failed, skipped_reparse,
            reasons{in_use/acl_denied/other/stat_failed}, first_error}`。
    `scanned == young + older`；`older == reclaimed + failed + skipped_reparse`
    —— 这两个恒等式就是"账要平"的判据（自检 ⑪ 逐条断言）。
    """
    out: dict = {"root": str(d), "exists": d.is_dir(), "scanned": 0, "young": 0,
                 "older": 0, "reclaimed": 0, "failed": 0, "skipped_reparse": 0,
                 "reasons": {}, "first_error": None, "error": None}
    if not out["exists"]:
        return out
    try:
        entries = list(d.iterdir())
    except OSError as e:
        out["error"] = f"{type(e).__name__}: {e}"      # 读不到 ≠ 没残留（调用方要当失败报）
        return out

    def _bump(kind: str, p: Path, e: BaseException) -> None:
        out["failed"] += 1
        out["reasons"][kind] = out["reasons"].get(kind, 0) + 1
        if out["first_error"] is None:
            out["first_error"] = f"{kind}: {type(e).__name__}: {e}"[:300]

    cutoff = (time.time() if now is None else now) - float(days) * 86400
    for p in entries:
        out["scanned"] += 1
        try:
            if p.stat().st_mtime > cutoff:
                out["young"] += 1
                continue
        except OSError as e:                            # stat 都读不到：那是"旧不旧都不知道"
            out["older"] += 1
            _bump("stat_failed", p, e)
            continue
        out["older"] += 1
        if _is_reparse(p):
            out["skipped_reparse"] += 1
            continue
        try:
            (deleter or _rm_entry)(p)
            if p.exists():                              # 🔴 回读：没真删掉就**不许**算已回收
                raise OSError(f"删除后仍存在（被谁挡住了？）：{p}")
        except OSError as e:
            _bump(_err_kind(e), p, e)
            continue
        out["reclaimed"] += 1
    return out


def _sweep_selftest(days: float = 7) -> list:
    """`_sweep_tree` 记账的**可证伪自证**（DEF-20261103-15 ③：「造一个删不掉的目录 ⇒ 不许计入已回收」）。

    为什么放在这里（而不是 `--self-test` 里就完事）：`自检覆盖.py` 用「脚本名 in 命令串」判覆盖，
    而 `门禁.py` 这个名字是 **`契约门禁.py` / `落地前门禁.py` 的子串** ⇒ 它被误判成 C1 已覆盖
    （实测 `--self-test` 50 例**没有任何门禁域在跑**）。所以这里的自证**无条件**跟着
    `_sweep_safe_tmp` 每次真跑，另有一份挂在 `_self_test` ⑪ 供 `--self-test` 手跑
    （`磁盘水位.py --self-test` 会真跑一次 `门禁.py --self-test` 把它绑进聚合器）。

    夹具（全在 `_state\\tmp` 下，跑完自清）：旧目录 / 旧文件 / **删不掉的旧目录** / 新目录。
    注入的 `deleter` 对"删不掉的旧目录"抛 `PermissionError`（模拟 ACL 拒绝/被占用），
    断言：`reclaimed == 2`、`failed == 1`、`reasons == {"acl_denied": 1}`、新目录没被碰、
    那个目录**仍在**。谁能把实现改回"`ignore_errors=True` + 无条件 `n += 1`"，前两条立刻红。
    """
    fails: list = []
    base = Path(_SAFE_TMP) / f"_sweep_selftest_{os.getpid()}"
    old_ts = time.time() - (days + 1) * 86400

    def _mk(name: str, *, is_dir: bool = True, old: bool = True) -> Path:
        p = base / name
        if is_dir:
            p.mkdir(parents=True, exist_ok=True)
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"x")
        if old:
            os.utime(p, (old_ts, old_ts))
        return p

    try:
        base.mkdir(parents=True, exist_ok=True)
        ok_dir = _mk("ok_dir")
        ok_file = _mk("ok_file.bin", is_dir=False)
        bad_dir = _mk("bad_dir")
        young = _mk("young_dir", old=False)

        def _deleter(p: Path) -> None:
            if p.name == "bad_dir":
                raise PermissionError(13, "模拟 ACL 拒绝（Everyone DENY(DC)）", str(p))
            _rm_entry(p)

        st = _sweep_tree(base, days, deleter=_deleter)
        if st["scanned"] != 4:
            fails.append(f"⑪a 扫到 {st['scanned']} 项（期望 4）")
        if st["young"] != 1:
            fails.append(f"⑪b 新目录未受年龄保护：young={st['young']}（期望 1）")
        if st["reclaimed"] != 2:
            fails.append(f"⑪c 真删成功数 {st['reclaimed']}（期望 2：ok_dir + ok_file）"
                         f" —— 改回 ignore_errors=True 会报 3")
        if st["failed"] != 1:
            fails.append(f"⑪d 删失败数 {st['failed']}（期望 1）—— 假绿就是把这里算进 reclaimed")
        if st["reasons"].get("acl_denied") != 1:
            fails.append(f"⑪e 失败归因 {st['reasons']}（期望 acl_denied=1）")
        if st["older"] != st["reclaimed"] + st["failed"] + st["skipped_reparse"]:
            fails.append(f"⑪f 账不平：older={st['older']} ≠ reclaimed+failed+reparse")
        if not bad_dir.exists():
            fails.append("⑪g 删不掉的目录竟然消失了（夹具本身坏了）")
        if not young.exists():
            fails.append("⑪h 7 天内的新目录被删了（年龄保护失效）")
        # ⑪i 真·Windows 失败路径：本进程持有句柄 ⇒ 真删除必抛（不需 ACL，可重复）
        #     `now` 推后 ⇒ cutoff 落在将来 ⇒ 夹具里每一项都算"旧"，与 mtime 无关（不靠 utime 造年龄）
        held = base / "held_dir"
        (held / "sub").mkdir(parents=True, exist_ok=True)
        (held / "sub" / "h.bin").write_bytes(b"x")
        fh = open(str(held / "sub" / "h.bin"), "wb")
        try:
            st2 = _sweep_tree(held, days, now=time.time() + 30 * 86400)   # 真删，不注入
        finally:
            fh.close()
        if st2["reclaimed"] != 0 or st2["failed"] < 1:
            fails.append(f"⑪i 被占用的目录：reclaimed={st2['reclaimed']} / failed={st2['failed']}"
                         f"（期望 0 / ≥1 —— 真删失败**不许**计入已回收）")
        if not held.exists():
            fails.append("⑪j 被占用的目录被强删了（会砸掉正在跑的任务）")
    except Exception as e:                             # noqa: BLE001 —— 自证自身崩了也要说
        fails.append(f"⑪ 自证夹具异常：{type(e).__name__}: {e}")
    finally:
        try:
            import shutil as _sh
            _sh.rmtree(base, ignore_errors=True)
        except Exception:                              # noqa: BLE001
            pass
    return fails


def _sweep_safe_tmp(days: int = 7) -> dict:
    """回收 `_state\\tmp` 里**7 天前**的残留（2026-10-22；**2026-11-04 修假绿**）。

    为什么必须有：TMP 钉到 `_state\\tmp` 只是把"临时目录落仓根"换成"落兜底区"，
    而各域自检的 `mkdtemp()` 依然**只增不删**（实测 28 个脚本在用）⇒ 不回收就是
    把老板看到的那个问题搬个地方。这里在门禁启动时按**年龄**清，只动这一棵目录树，
    且阈值 7 天 ⇒ 不会碰到任何正在跑的任务的临时目录（本机最长任务 <1 天）。
    统计口径交给「仓根洁净度」域 R4（>200 项 / >500MB ⇒ WARN）看趋势。

    🔴 **2026-11-04（DEF-20261103-15）**：旧实现 `shutil.rmtree(p, ignore_errors=True)` 之后
    照样 `n += 1` ⇒ 实测报「已回收 29 个」而**一个都没删**（`_state\\tmp` 的 306 个目录是
    ACL 拒绝 `Everyone:(I)(CI)(DENY)(DC)`，当前用户根本不在 ACL 里）。现改为
    `_sweep_tree()` 记账：**成功才 +1、失败单独计数并归因**，返回 dict（不再是 int）。
    消费方**必须**把 `failed` 打出来（见 `main` 里的"已回收/失败"行），否则失败又变静默。
    """
    out = _sweep_tree(Path(_SAFE_TMP), days)
    try:
        out["selfcheck"] = _sweep_selftest(days)
    except Exception as e:                             # noqa: BLE001 —— 自证不许挡住清理
        out["selfcheck"] = [f"⑪ 自证没跑成：{type(e).__name__}: {e}"]
    return out


_swept = _sweep_safe_tmp()


# 🔴 备忘录（2026-10-16 收尾，门禁 R4）：**域名里不写套件数**。
# 这里曾写死「策略层测试（17 套件）」而 run_all.py::SUITES 早已 19 ⇒ 门禁输出与事实不符
# （2026-10-20 复核：SUITES 已是 **22** 套件 —— 第三次印证「域名里不写套件数」这条纪律：
#   17 → 19 → 22，每次都是靠人发现，而这条注释本身就是"别再写数字"的证据）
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
    ("内存红线（占用 ≤85%）", [str(CODE_ROOT / "scripts" / "v2" / "内存守卫.py"), "--check", "--static", "--json"],
     str(CODE_ROOT / "scripts" / "v2"), "任何操作不得让系统内存 >85%（老板 2026-10-14 定，全系统适用）；"
     "2026-11-11（DEF-20261110-69/-01）起**同域同调再加静态一条**：H12 `memory_limit` >4GB 未登记 ⇒ 红 / "
     "H79 有 limit 无 `temp_directory` ⇒ 只报 / H13 `read_parquet` 无谓词 ⇒ 只报（`--strict-reads` 才红）", True),
    ("数据层质检 T1~T10", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "run_all.py"), "--no-archive"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"), "结构/对账/质量/因子/业务/指标/指数/缺口/口径/统计", False),
    # 🔴 2026-10-27（DEF-20261026-35）：**待处理日全集**。
    #    起因：`md_tools status` 的中段缺日只扫最近 2 个月（改了全历史 ⇒ 实测 29.5s，
    #    秒级面板背不动），而 `build-biz --auto` 的 P 集合是**全历史** ⇒ 同一件事两个口径
    #    （"status 绿、build-biz 还有活"）。本条用**非归档月的全历史日文件** vs `biz.import_log`
    #    对账（0.8s；归档月跳过=已知限制，`--archived` 才读 213 个包、分钟级、一次性用）。
    # 🔴 2026-10-27（DEF-20261027-09）：**策略死参数**（缺省 WARN，--strict 才 FAIL）。
    #    起因：`crypto_magic_r1.py` 声明 `depth_prio` 但 SQL 从不读 ⇒ `=1` 与 `=0` 生成的
    #    signals SQL 逐字节相同、回测 perf 逐位相同 ⇒ "旋钮转不动"却看不出来。
    #    判法保守（字面只出现一次 ⇒ 死参数），已排除 5 类误报（引擎读的参数）；
    #    存量策略的死参数属"看见它"，不卡日更 ⇒ 缺省 WARN。
    ("策略死参数", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "策略死参数.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "CONFIG.params 声明了但文件里没人读的键（缺省 WARN；--strict 判红）", True),
    ("待处理日全集", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "待处理日全集.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "非归档月全历史：事实层日文件 − import_log（与 build-biz --auto 的 P 集合同源）", True),
    ("池库体检", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "池库体检.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"), "pit 真伪/区间守恒/顶段断崖断言", True),
    # 🔴 2026-11-12 新增：**数据水位（九域）**（老板当日原话「所有的数据都更新得正常呀！」）。
    #    为什么必须单列一域：既有判据看的是**代理指标** —— 计划任务跑没跑（`日更载体`）、
    #    台账 rc（`日更机械` 的 json）、文件在不在（`原始层质检`）——这三样可以全绿而
    #    **数据仍停在更早的一天**（2026-11-02 实测：A 股分钟一天没进库、机械层只显示"0 失败"）。
    #    本域改为**直接查库**：每域唯一真相表的时间列 max vs 按该域节奏算出的应有水位，
    #    落后 ⇒ rc=1 并点名该域（biz/crypto/ann/rep/fut/idx/etf/pools/fin）。
    #    ⚠️ fin 只认活路径 `src_gpcw`（`tsh_*` 是 tushare 死表，拿它当水位 = 判据读错路径）；
    #    水位到但当期只开闸（当期行数 < 上一期 10%）⇒ WARN，不判红（覆盖归 C14/C16）。
    #    可证伪：`--stub biz=<前一交易日>` 必须红且点名 biz；去掉 stub 必须绿（两条命令见脚本 docstring）。
    ("数据水位（九域）", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "数据水位.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "九域直接查库：实测水位 vs 应有水位（交易日/UTC日/报告期）· 落后即红并点名 · --stub 可证伪", True),
    ("加密域质检", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "加密质检.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "表齐备/唯一键/分钟连续性/资金费结构/内部一致/水位（**离线**；对拍用 --online）", True,
     # 🆕 B3b：轻档跳过 C2 唯一键（211s / 占本域 262s 的 81%，且几乎恒绿）；全量档仍真跑。
     [str(CODE_ROOT / "scripts" / "v2" / "质检" / "加密质检.py"), "--no-uniq", "--json"],
     # 🆕 2026-11-10（Lead 拍板④，治 P0-4「判据写了没人跑」）：**全量档追加 `--full`**。
     #    起因：门禁命令行一直没有 `--full` ⇒ **C15 硬档（逐日真 `count(*)`）与 C15b（内容摘要）
     #    在门禁里永不执行**，于是"门禁全绿" ≠ "事实层↔业务层一致"（体检报告 §B.5 实测）。
     #    为什么**只加在全量档**：`--full` 实测多花 ~5 分钟（C15 16s + C15b 86s + 因不走轻档
     #    而真跑 C2 ~230s）⇒ 塞进 `--affect/--sec/--dev` 会让每次交付白等。
     #    ⚠️ 这是**变严**（多跑两条判据），不是放宽；「交付档覆盖不减」的老规矩照旧。
     ["--full"]),
    # 2026-10-28 新增（加密业务层重建 P1+P2）：**加密事实层** —— 事实层是「业务层可从
    # 原始层+事实层重建」的**唯一承接点**，它坏了（列序变了 / `_meta` 丢了 / 基线冒充可重建 /
    # 文件被截断）下游 P3 会把坏数据固化进新 lake，而**旧库那边一切照绿**（既有 C1~C18 一句都看不见）。
    # 判据 F1 目录/列契约（含「判据↔落地脚本」AST 契约漂移对拍：任一侧单方面改列即红）·
    #     F2 天数连续（期望集合 = `_state\加密事实层_期望清单.json` 定版；填充中走心跳 WARN，
    #     进程一死 60 分钟自动转红 ⇒ "填到一半"与"填坏了"长得不一样）·
    #     F3 `_meta` 8 键 + `rebuildable == (source_kind=='raw')` + `rows` 与 footer 一致（抽样）·
    #     F4 sha256 可复算（抽样）·
    #     F0 **判据自检 12 例恒跑**（每条判据都要在夹具上当场红一次；判据失灵比数据坏更危险）。
    # ⚠️ 口径：抽样数（F1b/F3-④ 抽 200、F4 抽 30）**恒打印**，`--full` 全量 —— 抽验通过 ≠ 全验通过。
    # 🔴 2026-10-28（P4.3 收尾，lead 点名第 93 个域）：「加密重建对拍」= v2 是不是旧库的**等价重建**。
    #    判据 = 逐 (数据集,档,月) 比**逐日行数 + 内容指纹**；允许"预期正差"（raw_fuller/raw_only/
    #    重标的 baseline_merged_fuller（差值逐单元相符或日总量：业务层==事实层==台账 fact_rows；
    #    台账落后单列 stale_ledger）、事实层背书）；kline 另认零量裁剪证据（业务层==事实层、
    #    旧库多出的行逐行 volume==quote_volume==0）；其余不一致一律红。
    #    它此前只是手工命令 ⇒ 没人跑就永远绿（同族病：脚本写了、没人调用）。
    #    **快档只抽 2 个月**（近 1 + 历史 1），判词里明写档位。
    ("加密重建对拍", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "加密重建对拍.py"), "--fast"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "v2 ↔ 旧库 逐 (数据集,档,月) 对拍：**快档抽样 2 个月**（近 1 + 历史 1），"
     "逐日行数 + 内容指纹；不一致 0 / 未解释 0 / 预期正差逐单元对上。"
     "硬证据 = 不带 `--fast` 的全量（88 个月、实测 1939.8s≈32.3 分钟，2026-12-20）", True),
    ("加密事实层", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "加密事实层质检.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "F1 目录/列契约（含契约漂移 AST 对拍）· F2 天数连续（期望清单定版 + 心跳区分『填充中/填坏了』）· "
     "F3 `_meta` 齐备 + rebuildable↔source_kind + rows==文件行数 · F4 指纹可复算 · "
     "**F0 判据自检 12 例恒跑**（离线，实测 ≈3s）", True),
    # 🔴 2026-11-10 新增（lead 派单）：**加密账本新鲜度** —— `day_source` 是不是比
    #    `source_conflicts` 旧了（判据实现 = 落地\加密事实层.py --check-daysource，commit 1bbff1a）。
    #
    # 为什么要成域（同族病第五例："脚本写了、没人跑"）：那条 `--check-daysource` 之前
    #    **不在任何门禁里** ⇒ 判据存在但不生效。现场实测（2026-11-10）：`day_source` 写于 17:29、
    #    冲突账本 21:17 才更新 ⇒ **27 个单元停在默认归类 `source_never_had`**（其中 19 个其实是
    #    `raw_half_shard`），而"陈旧"这件事**没有任何判据在看**。
    # 判什么：`day_source.emitted_at`（这本账的产出时刻）**必须 ≥** `source_conflicts.generated_at`；
    #    **缺值一律判红**（老文件没有该列 / 冲突账本读不到 ⇒ 无法证明"不陈旧"，fail-closed）。
    # 载体（本域只做包装，**不复制判据**）：`质检\加密账本新鲜度.py` 起子进程跑那一条命令
    #    ⇒ 门禁红就是它红，两边不会分叉；红法 = 换成无 `emitted_at` 列的老快照 ⇒ 必红（自检 A/C/D/E 四例）。
    ("加密账本新鲜度", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "加密账本新鲜度.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "`day_source.emitted_at` ≥ `source_conflicts.generated_at`（账本产出必须晚于它所依据的冲突账本）；"
     "缺值一律红（fail-closed）· 口径唯一实现 = `落地\\加密事实层.py --check-daysource` · "
     "**自证 5 例恒跑**（红/绿/缺列/缺键/缺文件）", True),
    # 🔴 2026-11-10 新增（加密域重构 PLAN §4 **B0**）：**口径世代** —— 把「改口径 = 换代号 =
    #    跨代不可比」做成能红的断言。
    #
    # 为什么必须成域（PLAN §3.2 S3）：`报告\回测\crypto_*\<run>\metrics.json` 里躺着
    #    **1,977 个标准 run**（口径 = `crypto_*/*/metrics.json` 恰好两层），它们的
    #    平仓 fill / 强平成交价 / 资金费路径在半年内换过好几轮，却混在同一个目录里
    #    **可以被人直接横向排进一张表** —— 而"这两个 run 能不能比"此前**没有任何判据**管。
    # 判据：J1 台账 json 可读且 `sig_fields` 与脚本常量逐字相等 · J2 世代分区无歧义（两代不得认领
    #    同一变体）· J3 每个 run **恰好**命中一个已登记变体（未登记组合/缺关键字段 ⇒ 红并点名；
    #    新口径必须先登记再跑）· J4 `NOTES.md` 声明了世代就必须与产物一致 · J5 权威字段
    #    `crypto.generation`（B1 之后才存在）与推导值不一致 ⇒ 红。
    #    **自证 5 例恒跑**（缺字段/未知组合/NOTES 不一致/正向控制/分区歧义，纯内存夹具）
    #    —— 本仓复发 4 次「`--self-test` 写了没人带旗标跑」，所以内建在主路径、不靠旗标。
    # 档位：**code**（实测全量扫描 1,977 份 / 613.4MB / `json.loads` ≈10s ⇒ 不进 `--sec` 秒级档）。
    # ⚠️ **全量不抽样**：抽样正好会漏掉那 3 个 `--liq-trigger close` 变体（2026-11-10 实测 9 种变体）。
    ("加密口径代数", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "加密口径代数.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "口径世代（PLAN §4 B0）：J1 台账 json↔脚本字段表 · J2 世代分区无歧义 · "
     "J3 每个 run 恰好归一个已登记变体（未登记组合/缺字段 ⇒ 红并点名）· J4 NOTES 声明一致 · "
     "J5 权威字段核对；**自证 5 例恒跑**（全量 1,977 run / 613MB / 实测 ≈10s）", True),
    # 🔴 2026-11-10 新增（加密域重构 PLAN §4 **B0b**）：**文档断言** —— 把「文档说'尚未修'、
    #    代码其实早修好了」这类**过期断言**变成能红的判据。
    #
    # 为什么必须成域（PLAN §4 B0b 的 M2）：`表结构与引擎口径.md` §15.2 有 7 条"已确认但尚未修"，
    #    实测其中**第 2/4/5 条早已修好**（逐标的档位 / 部分强平 / 下单精度）——
    #    后果不是"文字不雅"，而是**下一轮任何人照那份清单排期 = 重做已做完的活**
    #    （2026-11-09 两个调查队友都栽在这上面）。
    #    `文本完整性` 抓不到它（只判编码/控制字符/行尾族三件事，不判内容过期）。
    # 判据：台账 json（在 `.agents\docs\加密域数据源与完整性.md` 的「加密域文档断言台账」段）
    #    逐项跑 `proof`（`grep≥N` / `doc 必须已消失` / `命令 rc=0`），任一失败 ⇒ FAIL **并点名 id**；
    #    `status=fixed` 必须给 `claim_fixed`、`partial` 另须 `claim_remaining`；
    #    `item.doc` 必须含文件名（D-11：不许只写 "docs §15.2" —— 仓里有两个 §15.2）。
    #    **自证 4 例恒跑**：① proof 指向不存在的符号 ⇒ 红 ② fixed 但 claim_fixed 空 ⇒ 红
    #    ③ **"错句还在 = 红"**（内置必须已消失的原文片段清单，命中即红）④ doc 无文件名 ⇒ 红。
    # 档位：**struct**（纯 grep + 1 次子进程，实测 <0.2s）⇒ `--sec`/`--dev`/全量都跑。
    ("加密文档断言", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "加密文档断言.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "加密域文档断言台账（PLAN §4 B0b）：逐项 proof（grep≥N / 必须已消失 / 命令 rc=0）· "
     "fixed 须带 claim_fixed、partial 另须 claim_remaining · doc 必须含文件名（D-11）· "
     "**错句还在 = 红**（内置须已消失片段清单）；**自证 4 例恒跑**（实测 <0.2s）", True),
    # 🔴 2026-10-18（包 E 的 L1）：**`_cryptosrc.py --self-test` 必须有人自动跑**。
    #    起因：`binance_funding` 曾缺 `raw_key` ⇒ 回落到 URL 末段 `fundingRate` ⇒
    #    **525 只标的写同一份文件、后写顶掉前写** ⇒ 原始层静默丢 99.8% 资金费字节（13 个日目录
    #    合计只剩 13 个标的·份），而**没有任何判据会红**（原始层质检只能报"缺"，报不出"为什么缺"）。
    #    自检 5 项走**真实的 `get_json → _raw_land → _raw_scope → 原始层.write` 链路**（不联网），
    #    把 `raw_key or …` 还原成事故版 ⇒ ①③ 判红（"文件里读不出它自己的字节"）。
    #    没有这条，下个会话很容易又把它改回 `raw_key=""`。
    ("加密取数回归", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "加密取数回归.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "两阶段回放按 cover 切窗（负例：旧路径必红）· weight 令牌桶（4 路桩源零 418 / 不节流必 418）· "
     "两种模式都有 rows= · 静态站 CSV 入库不误删（**离线内存桩**，实测 ≈2s）", True),
    # 2026-10-05 新增：公告域（第 7 个在役 lake）—— 唯一性/逐日账本/markdown 落地/
    # 派生一致性（ann_master 与 fin 三表）四条是"事实源唯一化"的结构判据，
    # 没有它，公告域会重演"状态文件说成功、库内少一截"的老问题。
    ("公告域质检", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "公告质检.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "表齐备/ann_id 唯一/逐日账本/markdown 落地/派生一致（**离线**，秒级）", True),
    # 2026-10-12 新增：研报域（第 8 个在役 lake）—— 权威性与"零漏篇"分开判：
    # R2 账本核"源声明 vs 实存"、R3 全量核 markdown 落地（含日索引链接数 == 磁盘文件数，
    # 公告域曾整片刷空）、R5 把派生表重算逐值比对（抓"落地成功但派生是旧的"）、
    # R7 三处注册表路径级同构（漏 backup.rs 会让数据层锚点看不见研报库）。
    ("研报域质检", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "研报质检.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "表齐备/rep_id 唯一/逐日账本/markdown 全量落地/派生重算一致/注册表同构（**离线**，秒级）", True),
    # 2026-10-13 新增（第 33 域）：**期货域质检** —— 第 9 个在役 lake 独立成域。
    # 本域最容易错、后果最贵的一条是**夜盘归属**（夜盘 bar 属**下一交易日**）：错一天就是
    # 前视一天，而行数/主键这类结构性判据**全绿**（加密域 equity 用错价那条的同类）。
    # 另有：不可能值过滤的回归守卫（源头：新浪主力连续早年日线 OHLC 自洽违反）、
    # 结算价不可用置 NULL、账本与库内行数**逐日**一致。
    ("期货域质检", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "期货质检.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "表齐备/唯一键/**夜盘归属**/量级与OHLC/账本逐日一致/主力自洽/参数口径/原始层"
     "（**离线**秒级，`--self-test` **13 例**负例自证能红 —— 2026-10-14 由 10 例增至 13："
     "加 `prev_symbol 写成自己 ⇒ F6 红`（FUT-20261014-01 回归）与"
     "周五夜盘周六尾巴的**一正一反**两例（FUT-JUDGE-02））", True),
    # 🔴 2026-12-06 新增（第 87 域，DEF-20261205-01 阶段 A）：**TradFi 域质检** —— 第 10 个在役 lake。
    # 本域抓的是「域边界」而不是行数：T1 源侧↔库内**双向差集**（全量 + TRADING 子集两档，只判行数会漏掉
    # "多出来的那只"）、T5 防 crypto 被污染（`contract_type` 集合 + 在役交集；归档 ticker 复用单列不判红
    # = 纠正假红）、T4 `session_marker` 的**零成交语义**（休市/平盘 ≠ 正常，只靠 volume=0 分不出来）、
    # T2 首根逐只、T3 周末 24-7、T6 结构。
    # ⚠️ 判据脚本只读两库、实测 0.4s ⇒ 快档 True；**不要**给它第 6 项（轻档命令）——
    #    第 6 项会被 `--affect/--sec/--dev` 当成本域的「轻档命令」改跑（见 B3b 注释），
    #    把 T1~T6 顶成自检 = 假绿。
    ("TradFi 域质检",
     [str(CODE_ROOT / "scripts" / "v2" / "质检" / "TradFi质检.py"), "--json"],
     str(CODE_ROOT),
     "TradFi 永续（ducklake_tradfi，阶段 A）：T1 元数据双向差集（全量+TRADING）/ T2 首根日线逐只 / "
     "T3 周末 24-7 / T4 session_marker 零成交语义 / T5 crypto 不被污染 / T6 结构；"
     "**硬失败即红**，不产 WARN（DEF-20261205-01）", True),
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
    ("日志域质检", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "日志质检.py"), "--days", "3", "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "布局/字段 · 完整性(seq/坏行) · 接入覆盖 · 脱敏 · 保留剪枝 · Rust-Python 跨语言同构 · 未收尾 · "
     "**仪器量程 L8**（**判据窗口 = 工具默认 7 天**，与本域命令的 `--days 3` 解耦 —— L1/L2/L4/L7 的覆盖窗口"
     "仍是 3 天，故**本域不因 L8 加时**：默认窗口累计或最大单日 > 上限 ⇒ 判红；cap 非法 ⇒ 「仪器当前拒跑」判红；"
     "默认窗口余量 <20% ⇒ 提前告警 WARN）", True),
    ("技能体检", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "技能体检.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"), "frontmatter/引用/行数/镜像/手工副本一致", True),
    # 2026-10-12 新增（第 31 域）：**预设域** —— 双模式预设（dev 开发模式 / prod 生产模式）。
    # 为什么需要：预设是"声明即真相"的资产，改错了**不会报错** —— Loader 照样 active、
    # 用户照样能选中它，只是静默地少一个工具/多一个能力（典型：生产模式被顺手打开
    # `tool-plugin-manager` ⇒ 生产能改自己的预设）。判据把「两个预设的行集与值只允许差在
    # 声明过的差异上」变成能红的断言；`--self-test` **14 例**（13 条负例 + 1 条反向控制）
    # + **真渲染 2 例**自证能红（含上述越权负例 + 2026-10-16 加的「协作段单边漂移」两条
    # —— 散文段的漂移不会让工具矩阵变化；**2026-10-18 加 `{{cwd}}` 回归**：DSH 升级后
    # 该变量不再注册 ⇒ 两条预设**会话起不来**，而当时硬编码白名单让本判据**假绿**）。
    ("预设域", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "预设体检.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "三模式预设（dev/prod/staff）：结构/逐预设对差异集/值级比对/语义(persona 与能力闸门)/"
     "staff 能力面(tool-fs 只读、无 delegation/planning/goal/plugin-manager)/引用残留/协作段成对"
     "/**persona 真渲染**（**离线**秒级，含 19 例 + 真渲染 2 例自证）", True),
    # 2026-10-16 新增（第 42 域）：**缺陷单域** —— `工作区\缺陷单\<YYYYMMDD>-NN\` 缺陷单库。
    # 为什么需要：缺陷单是**输入台账**，缺判据就会静默腐烂 —— 目录名不合规被列单工具静默跳过、
    # 六段没写完、**验收判据被悄悄改写**（= 把"清理"做成"放宽"）、**证据被覆盖**（实测记录失真）。
    # D6 是其中最要紧的一条：`acceptance:` 行有 sha256 指纹，改动必须由人 `--accept` 签字。
    ("缺陷单域", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "缺陷单体检.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "缺陷单库：目录/命名/必填frontmatter/六段无占位/关单留痕/证据不可改/验收判据指纹（**离线**秒级，含 10 例自检）", True),
    # 2026-10-24 新增（第 76 域）：**工作区归档域** —— `G:\A-data_archive\归档台账.jsonl` ↔ E 盘 junction。
    # 为什么需要：归档后 E 盘只剩 junction，而**工作区不在任何判据的读数范围** ⇒
    # G 盘掉盘 / 归档目录被手工挪走 / 有人 mklink 绕台账，全是**静默失效**：
    # `.agents/docs` 里"证据在 `工作区\xxx\`"的指针打不开，门禁却全绿。
    # 只做 lstat 级（秒级）；逐文件全量比对走 `工作区归档.py --verify`（跨盘分钟级，不进门禁）。
    ("工作区归档域", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "工作区归档体检.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "归档台账 ↔ E 盘 junction 一致（W1 台账可解析 / W2 双向在位 / W3 计数 / W4 无未登记 junction / W5 dst 不越界；"
     "**8 例自检**含 5 条负例）", True),
    ("数据层健康检查", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "健康检查.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"), "磁盘内存/新鲜度/坏文件/挂载层注册表一致", True),
    # 2026-10-09 新增（第 20 域）：**lake 视图路径** —— 迁 E 盘时 catalog 是整目录带过来的，
    # 而**视图 SQL 里的绝对路径不会被迁移改写**：biz 的 raw_adj_factor/raw_1min/财务九表 +
    # idx 的 raw_index_day 共 12 个视图长期仍指 F:/A-data（迁库前冻结副本，止于 09-30）。
    # 后果完全静默：bars="lake" 装配是 JOIN biz.raw_adj_factor（apps\strategy\sources.py:558）
    # ⇒ 因子缺的日子**整日消失** —— 实测 2026-10-08（day_adj 5,205 行）在框架装配里
    # max(d8)=20260930，而 T1~T10 / 健康检查 / 契约兼容性**没有一个域会红**。
    # 判据含自检（能红）：仓外路径 / 不存在的路径 / data_path 与 data_file 绝对路径。
    ("lake 视图路径", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "lake视图路径.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "在役 lake 视图/数据文件路径只许引用本仓（迁库残留 F: 冻结副本即红，含判据自检）", True),
    # 2026-10-03 全项目 review 新增两个域：
    #  · 财务质检：MINE-02 指出它**不在门禁**（跑了没人管），而 C-3 的「PIT 事件级守恒」
    #    判据就落在它里面 —— 不进门禁等于新判据也没人跑；
    #  · 落地脚本回归：`scripts\v2\落地\` 的拉取/落地脚本此前**零自动化用例**
    #    （T1~T10 查的是"库里的数据对不对"，看不到"库里少了一部分而状态文件说成功"）。
    ("财务质检（PIT 事件表）", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "财务质检.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "财务库水位/指标互验/**PIT 事件级守恒（ly==ttm）**/物化与记账一致", True),
    # 2026-10-11 新增（第 22 域）：**ETF 域质检** —— 事实层 + 公司行为事件表。
    # 事件表由 ETF 日更收尾自动重建，但**重建失败/日更没跑时是静默过期**：
    # 回测继续拿旧表算除权，没有任何告警（同 lake 视图路径那类"少一天"）。判据含自检。
    ("ETF 域质检", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "ETF质检.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "事实层水位/公司行为事件表存在与**新鲜度**（侧车水位 vs 事实层）/列契约/唯一键/值域/抽样一致性", True),
    ("落地脚本回归", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "落地回归.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "落地脚本离线回归（离线 mock，秒级）：共写表互删/写后读回核对等", True),
    # 2026-10-09 新增（第 19 域）：**未定义名静态检查** —— 起因是 ③ `复权因子xdxr.py` 在
    # ASHARE-PIPE-02 改口径时留下旧变量名 `new_days`，`NameError` 潜伏 4 天，首次执行即崩链
    # （③ 崩 → ④ build-biz 丢行 100% 被拒 → T5 红）。这类错 `compile()` 查不出（语法合法），
    # T1~T10 也看不到（跑不到那一行），只有真跑到才炸 ⇒ 必须静态拦。
    ("未定义名检查", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "未定义名检查.py"),
                  # 2026-10-21（审查 D7 顺手）：补 `apps\live` —— 此前它只被「模块级引用顺序」覆盖，
                  # 未定义名（`NameError` 潜伏型）在实盘侧是盲区。
                  "--path", r"scripts\v2", "--path", r"apps\strategy", "--path", r"apps\live", "--json"],
     str(CODE_ROOT), "symtable + 模块级绑定集对照（跳过 import */exec；宿主注入 np/pd 按契约放行）", True),
    # 2026-10-18 新增：**第 50 域「模块级引用顺序」** —— 上一域的**顺序盲区**。
    # 起因（当天实发事故）：`apps\live\config.py` 的三层迁移插入块把
    #   `sys.path.insert(0, str(CODE_ROOT / "scripts" / "v2"))` 放在 `ROOT = Path(...)` **之前**
    #   ⇒ 模块级 `NameError` ⇒ **实盘信号台整体不可导入**（`python -m live --help` 直接崩，
    #   run/signals/report/doctor/freeze/reconcile 与 live 侧 34 个用例全跑不了），
    #   而**门禁 48 域全绿**。两个原因叠加：① 顺序盲区（上一域只判"名字定义过没有"，
    #   本形态 ROOT **确实**定义过，只是定义在后）；② 覆盖盲区（上一域的 `--path` 只到
    #   `scripts\v2` + `apps\strategy`，`apps\live` 不在扫描面）。
    # 本域同时补两件事：顺序感知（只判**无条件模块级**语句，分支/函数体/推导式一律不看 ⇒
    # 零假红，实测全仓 247 文件 0 违规）+ 覆盖扩到 `apps\live`、`apps\sim_train`。
    # 同族第一次：`复权因子xdxr.py` 的 `new_days` 潜伏 4 天首次执行即崩链（第 19 域的由来）。
    ("模块级引用顺序（含自检）", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "模块级引用顺序检查.py"),
                      "--path", r"scripts\v2", "--path", r"apps\live",
                      "--path", r"apps\strategy", "--path", r"apps\sim_train",
                      "--with-self-test", "--json"],
     str(CODE_ROOT), "声明/使用**顺序**：模块级执行语句引用了本模块后面才绑定的名字 ⇒ import 期即 NameError（9 例自证：事故形态必红，分支/函数体/推导式不误报）", True),
    # 🔴 2026-11-12 新增：**客户端插件形态** —— 「导出的东西是不是 Cordis 插件」这一类错的唯一判据。
    #    起因（当天 19:11 事故）：`@local/dsh-chart-board-ui` 的 client.js 工厂返回**普通对象**
    #    （只有 ChartBoardPanel/version/vendor/loadVendor、没有 `apply`），宿主交给 Cordis 时抛
    #    `invalid plugin, expect function or object with an "apply" method, received object`
    #    ⇒ **整个客户端插件树初始化失败、仪表台白屏**。当时 17 项 `verify-chunk` 全绿 ——
    #    它只验"chunk 能不能加载"，不验"导出的东西是不是插件"（判据存在但**没人跑** = 本仓老病）。
    #    本域 = 门禁接线（载体只调用两个已交付工具，**判据口径一个字都不复制**，改判据去改工具）：
    #      · 静态 `apps\dsh_chart_board\tools\check-client-plugin-shape.mjs`：逐包隔离真跑入口 bundle
    #        取 exports 判形态（工具内 7 例内存夹具恒跑）；
    #      · 动态 `...\verify-plugin-load.mjs`：真实 boot graph（含跨包 require.async 懒加载链，
    #        抓"两包注册同一 id"这类同处一室才暴露的错；3 例变异体恒跑）。
    #    fail-closed 三条：Node 缺失 / 工具缺失或超时 / 扫描面 0 个包 ⇒ 一律判红
    #      （"判据没跑成"与"RESULT PASS 0/0"都不许当绿）；非 web 平台由工具打 SKIP、不计失败。
    #    可证伪：故障树 `工作区\K线看板实现_20261112\_evidence\fault-injection` 上本域必红并点名
    #      `@local/broken-ui`（缺 apply）与 `@local/no-client-export-ui`（声明了却没有 ./client 导出）。
    ("客户端插件形态", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "客户端插件形态.py")],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "apps 下每个声明 dsh.client 的包：**静态**逐包隔离真跑 bundle + **动态**真实 boot graph"
     "（含跨包 require.async）判 Cordis 插件形态（function 或 object+apply 函数）；红时点名包/文件/"
     "形态/与真实加载器同源的报错语义；**Node 缺失 / 工具缺失 / 0 包扫描面 fail-closed**；"
     "工具内 7+3 例夹具与内置临时树自证恒跑（离线，实测 ~0.6s）", True),
    # 🔴 2026-11-14 新增：**看板指标库** —— K 线看板 v1.2.0 把散落 HTML 的指标固化进
    #    `apps\dsh_chart_board\indicators\`，再编译成 `ui\client.indicators.js`。这条链的
    #    三个腐烂点全是静默的（改了库没重建 / schema 与 help 漂移 / 算法退化），页面只会
    #    "指标没出来"，不会报错。本域 = 门禁接线（只调用两个已交付工具，口径不复制）：
    #      · `build-indicator-chunk.mjs --check`：schema + 参数可调 + 族/市场 README 覆盖
    #        + **chunk sourceHash 与源码不一致即红**（过期就是页面在跑旧算法）；
    #      · `selftest-indicators-lib.mjs`：chunk 可执行 + meta 齐全 + 5 个 cb 指标与朴素
    #        oracle 逐点对拍（≤1e-9）+ er/er_signed 绝对值恒等。
    #    fail-closed：Node 缺失 / 工具起不来 / 超时 / 结论行缺失 / 库为空 ⇒ 一律判红；
    #    适配层**每次**在临时副本上自证三种红（删 chunk / 参数越界 / README 漏 id）与一种绿，
    #    否则"绿"只是接线断了之后的假绿。
    ("看板指标库", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "看板指标库.py")],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "仪表台 K 线看板加密指标库：json schema/参数可调/README 覆盖 + chunk 过期判红"
     " + cb 指标逐点对拍（≤1e-9）；Node/工具/结论缺失与库空 fail-closed；"
     "临时副本自证 3 红 1 绿（删 chunk / 参数越界 / README 漏 id）", True),
    # 2026-10-10 新增（第 21 域）：**因子组合层** —— 组合层能力全是可静默回退的（旗标消失/列丢失/
    # 尾部剔除不生效/中性化没真正交），其它域一个都不会红；本域含正反例（K1~K5）。
    ("因子组合层", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "因子组合层.py")],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "组合层旗标/10 列齐备/尾部剔除生效/中性化自证/越界 fail-closed（正反例，~30s）", True),
    ("策略层测试", [str(CODE_ROOT / "apps" / "strategy" / "tests" / "run_all.py")],
     str(CODE_ROOT / "apps" / "strategy" / "tests"),
     "core/manage/universe/loop/reports/crypto/crypto_xcheck/crypto_manage/ashare_xcheck/backtest", True),
    # 2026-10-21 新增（审查 D1）：**契约的语义判据原先没有任何门禁触发** ——
    # 本文件全文 grep `契约校验|策略契约|schemas.json|OrderIntent` = 0 命中；两个脚本是孤岛，
    # 「CLI 契约」F5 只跑 `--help`（能抓 import/argparse 崩、抓不到语义），`决策转订单.py`
    # **无任何消费方** ⇒ 规则空转（D5：9 条荒谬负例里 8 条通过）与自证式期望值（D6）没人发现。
    # 本域 = 契约 50 条正负例 + 对真实 decisions_final 的等价映射抽样（每策略最新 1 个、前 6 文件，~2s）。
    # 2026-10-26 加第三段 **③ 口径单一来源（静态）**（DEF-20261026-14）：`converge` 缺省在
    # `pipeline.py` 与 `cli.py` 两处必须同值 —— 这个数演进过 1→3→4，"说明对不对"由 docs §9.1 登记，
    # 但**行为分叉**（一边 4 一边 3）会让同一组参数两遍跑出不同轮数，必须当场红。
    # 段③ 自带**无条件负例自证**（合成 4/3 必须判红）—— 本脚本没有 `--self-test` 旗标，
    # 自证不能靠"有人记得带旗标"（本仓复发 4 次的老病）。
    # 2026-10-26 同时把「契约自检」从 42 条扩到 **50 条**：+8 条 decisions 列白名单用例
    # （DEF-20261026-20：`stop_loss` 这类**引擎不读**的列必须点名判错，别让策略以为自己设了止损）。
    ("策略契约", [str(CODE_ROOT / "scripts" / "v2" / "策略契约" / "契约门禁.py")],
     str(CODE_ROOT / "scripts" / "v2" / "策略契约"),
     "契约 **50** 条正负例（值域 D5 / sizing 全空 D6 / 域语义 / 快照恒等式 / **decisions 列白名单**）"
     "+ decisions→OrderIntent 抽样（0 文件按失败）+ **口径单一来源**（converge 缺省跨实现同值，含无条件负例自证）", True),
    # 2026-10-21 新增（审查 D7）：实盘 34 例**没有任何门禁触发器**（门禁对 apps\live 只有静态域），
    # 默认快档跳过的 10 例里还包含**唯一**的 oracle 对拍。本域跑快档（36 例 / 约 7s，
    # `LIVE_DATA` 指向临时目录 ⇒ 不碰生产台账）；`--full`（46 例 / 96s）留给夜间/发布前档。
    ("实盘测试（快档）", [str(CODE_ROOT / "apps" / "live" / "tests" / "run_all.py")],
     str(CODE_ROOT / "apps" / "live" / "tests"),
     "实盘 36 例离线用例（钉版不污染/日历口径时效/逐账本隔离/快照复用/现金约束/回填留痕/as-of 超卖），LIVE_DATA=临时目录", True),
    # 2026-10-27 新增（DEF-20261027-19）：加密实盘 11 个测试文件 / 300+ 例，此前**门禁 0 命中**
    # （`grep live_crypto 门禁.py` = 0），镜像构建只手工跑 3 个 ⇒ 其余 9 个（正是 4 次生产事故的
    # 回归用例，含 `test_order_qty`/`test_decision_exec`/`test_bars_cache`）只能靠人记得跑。
    # 本域跑快档（13.5s / 实测）；`replay_parity` 需要对拍制品，留在 `--with-parity` 手工档。
    ("加密实盘测试（快档）", [str(CODE_ROOT / "apps" / "live_crypto" / "tests" / "run_all.py")],
     str(CODE_ROOT / "apps" / "live_crypto" / "tests"),
     "加密实盘 14 个用例文件 + replay_parity 合成 bars 自测（15 例/~36s）：目标语义/轮级闸/cid/对账窗/soak/selfcheck/bars缓存/流动性/数量量化/全链路下单/preflight/发布判断/引擎vs策略SQL，任一红即域红", True),
    # 🔴 2026-10-28 新增：`apps\live_core\tests\` 原有 3 个文件 43 例，**一条门禁都不指向它**（与 DEF-20261027-19 同族）。
    ("加密容器健康（live_core）",
     [str(CODE_ROOT / "apps" / "live_core" / "tests" / "run_all.py")],
     str(CODE_ROOT / "apps" / "live_core" / "tests"),
     "容器健康面 3 个用例文件 43 例（health H1~H6 / 业务面 H6 / 调度器 --once / --once-strict）：健康检查必须 fail-closed、调度器不许自杀、--once-strict 才带本轮结论，任一红即域红", True),
    ("Rust 四环 test", [str(CODE_ROOT / "scripts" / "md_tools" / "build.py"), "test", "--release"],
     str(CODE_ROOT), "md_tools/sim_train_rs/sim_core/strategy_rs 全量单测", True),
    ("Rust lint 门 clippy", [str(CODE_ROOT / "scripts" / "md_tools" / "build.py"), "clippy", "--release"],
     str(CODE_ROOT), "-D warnings（2026-10-01 起告警即错误）", True),
    ("Rust 格式门 fmt", [str(CODE_ROOT / "scripts" / "md_tools" / "build.py"), "fmt", "--", "--check"],
     str(CODE_ROOT), "rustfmt --check", True),
    # 2026-10-02 全项目审查 TE-01 新增：门禁原先**没有交付环 build**，而 `cargo test`
    # 不重建 bin 产物（apps/strategy_rs 无 tests/）⇒ 改完 .rs 跑门禁全绿，
    # 端到端测试与对拍却驱动**磁盘上的旧 exe**（实测在盘制品不含那笔资金费修复）。
    # 这条判据把"源码 vs 制品"的不一致显式化 —— 比无条件 build 更有信息量：
    # 它告诉你**哪个源文件比产物新**，而不是默默重建。
    ("制品新鲜度", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "制品新鲜度.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "release 二进制必须 >= 它依赖的最新 .rs（否则 e2e/对拍跑的是旧制品）", True),
    # 2026-10-04 新增（Q3/Q11 契约冻结落地）：把「冻结三样」做成机器判据 ——
    # 迁移复盘的教训是：16 天 242 次提交里 49.6% 动了数据库层，而「接口稳定」一直靠人的记性。
    # 判据只许加不许改（冻结项必须存在且语义不变；允许新增）；改语义须三处同改版本号。
        # 2026-10-04 新增（Q5/Q10 落地）：内容指纹 —— 免费源**会静默改历史**（复权因子重算 /
    # 财务修正 / K 线重算），而清洗系统只能洗干净「源这次给的数」。本域比对已存指纹，
    # 历史被改写即红灯。用 --no-write：门禁是只读方，落盘由日更步骤负责（写方互斥）。
    ("内容指纹", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "内容指纹.py"), "--days", "5", "--no-write", "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "已入库 (频,日) 的内容指纹比对：源静默改历史 / 派生重算改值 即报警（只读）", True),
("契约兼容性", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "契约兼容性.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "冻结三样：CLI envelope/退出码 · 挂载层 CONTRACT_VERSION+LAKES · 语义契约列与标记", True),
    # 2026-10-06 新增（知识库 V0.1，设计正本 §7(d) / §8-V2 提前落地）：知识库域 ——
    # vault = E:\投资知识库（与 A 股数据域无关，故自成一域）。它是 §9「Agent 自判自卷」
    # 风险的对策：判据由 vault 之外的脚本判，且**能红**（造一张缺 source.ref 的卡片即 rc=1）。
    # 覆盖：vault 可读 / **卡片三分（纳入·显式排除·解析失败=0）** / 无来源卡片=0 / decide 签字统计 /
    # id 唯一 / **两侧同量纲逐项对账**（kb stats 的 n_cards·n_cards_total·n_excluded·n_parse_failed）。
    ("知识库域", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "知识库质检.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "vault 可读/卡片三分（解析失败=0）/无来源卡片=0/decide 签字统计/id 唯一/kb stats 四项同量纲对账", True),
    # 2026-10-06 新增（B5b）：**知识库检索域** —— 把「检索到底切不切题」变成机械判据。
    # 为何单独成域而不并进知识库域：知识库域考的是**卡片合法性**，本域考的是**检索质量**；
    # 两者失败原因不同（卡片完全合法也可能搜不到），混在一起会让红项无法定位要修哪边。
    # 判据（30 题金题集，16 题同义改写）：kb find recall@1>=0.80 / kb search recall@3>=0.90
    # / 延迟 p95<1s；三口径（自然语言整句·检索词·组合）**并报**，不许只报最好的那个。
    ("知识库检索域", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "知识库检索验收.py")],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "30 题金题集：kb find recall@1>=0.80 / kb search recall@3>=0.90 / 延迟 p95<1s（三口径并报）", True),
    # 2026-10-08 新增（因子子系统 S7）：**第 18 域 —— 因子域**。
    # 为何单独成域：因子子系统的失败模式是"**能跑、能出数、报告也好看，但数值是错的**"
    # （口径分叉 / 单位差 10 倍 / 退化窗口判错），而上述 17 域没一个能看见它 ——
    # Rust 四环只跑单测与金标（合成面板），看不到真数据上的装配与 IC 口径。
    # 三条判据都要"两侧独立实现 + 可逐值比"：① 静态门正向 23/23 rc=0 **且负向夹具 10/10 rc=1**
    # （负向不红=静态门是摆设）② 面板装配 vs 策略层 sources.py（键集双向 0 差 + 逐列值相等）
    # ③ IC 口径 vs pandas（远期收益/可交易性/universe 遮罩全在链上）。--fast 实测 9s。
    ("因子域", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "因子对拍.py"), "--fast", "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "alpha 静态门正/负向 rc 语义 · 面板装配 vs sources.py（键集+逐列值）· IC 口径 vs pandas", True),
    # 2026-10-08 批5（R-15）：**第 19 域 —— 因子域交付档**。
    # 为何单开一域：上一域只跑 `--fast`（小窗口秒级），于是 `--full`（全区间 1140 天 IC 对拍）
    # **事实上从不执行** —— "门禁绿"并不等于"全区间对拍过"。
    # 本域查 `--full` 台账（`报告\因子\_对拍\full\最新结果.json`）的新鲜度：
    # 没跑过 / 跑挂了 / 超过 max-age 天未重跑 ⇒ 判红，并把可复制命令写进提示。
    # 代价 ~0s（只读一个 JSON）；`--full` 实测 47.4s，交付前跑一次完全可承受。
    ("因子域交付档", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "因子对拍.py"),
                  "--status", "--max-age-days", "14", "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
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
    # 🔴 2026-10-30 补：`日更机械.py --self-test` **此前没有任何域在跑**（判据腐烂）。
    #    上面 430 行的注释写着"第 39 域 —— 日更编排（自检）"，但 GATES 里实际没有这个域
    #    （74 个域逐个查过）；`日更自动化体检` 只跑 `日更机械.py --help`，不跑 `--self-test`。
    #    ⇒ 那 20+ 条自检（⑬b / ⑬h / ⑰ …）**写了但从不执行**，正是注释里反复记过的同类坑。
    #    实测 38s、rc=0=通过（rc≠0 = 自检失败，天然能红）。
    ("日更编排（自检）", [str(CODE_ROOT / "scripts" / "v2" / "日更机械.py"), "--self-test", "--json"],
     str(CODE_ROOT / "scripts" / "v2"),
     "日更机械自检 20+ 条：phase 依赖图 / 写锁排他 / 写方分类 / ⑬b「crypto phase 不得含写库步」"
     " / ⑬c n1 全档 / ⑬c' 夜间窗口=已收线 UTC 日 / ⑬e 容量模型 / ⑬h cryptonight 预算求和"
     " / ⑰ --only 空匹配 ⇒ bad_args / ⑬f 调用点↔子脚本参数守卫", True),
    ("日更载体", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "日更自动化体检.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "载体真跑：9 个常驻任务在挂/phase 参数对（⑦）+ **重启也不怕形态**（⑦b）+ 写锁接口（⑧）+ DSH 任务", True),
    ("落地前门禁", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "落地前门禁.py"), "--self-test", "--xdxr-reconcile", "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "批次写入前判据集（complete/列/主键/行数/标的数/NULL/区间/OHLC/板块感知跳变哨兵）+ 28 个正反例"
     " + **xdxr 逐日对账**（因子跳变 × 事件表；阈值 0.05%、窗口 10 交易日、窗口内零容忍、rc 可红；"
     "修前缺 66 起 ⇒ rc=1，回补后缺 0 ⇒ rc=0）", True),
    # 2026-10-12 新增：**第 24 域 —— 东财域质检**（六族：龙虎榜/两融/大宗/解禁/股东户数/分红）。
    # 为何单独成域：这批表是**新落的数据**（落地脚本 scripts\v2落地东财落地.py），
    # 而"新表没人看"是数据层的典型漏检（表建了、行数也在，但账本/接口声明/实存三者
    # 各说各话也无人发现）。判据只连库**不连网**：三向对账（账本==实存==落地时记的接口声明量）
    # / ts_code 格式 / 总额类非负 / 主键重复（大宗无自然键只报组数）/ 新鲜度（按**交易日**判）。
    ("东财域质检", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "东财质检.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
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
    ("原始层质检", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "原始层质检.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "RW-1 覆盖（lake 日子 ⇒ 原始层文件）· RW-2 逐字节 sha256 · RW-3 新鲜度 · RW-4 缺口账本", True),
    # 2026-10-13 接续轮新增：**第 34 域 —— 原始层质检（自检）**。
    # 为何单列一域（同第 27/28 域「量级合理性 自检 / 真跑档」的先例）：该自检**此前从不被执行**
    # （门禁那条命令不带 `--self-test`）⇒ 它在 2026-10-13 已漂移成恒 FAIL 而**无人知道**
    # （自检只硬编码写 crypto/ann/rep 三个域，断言却遍历规则表全表；规则表先加 `eastmoney.*`、
    # 后加 `fut.*` ⇒ 6 条规则永远停在"缺 2 天"）。根因已修（域集合改为**从规则表推导** +
    # 断言升级为"每条规则缺口恰降 1"），本域负责**让它以后真的会响**。
    # 判据：`--self-test` 五项负例全过（① 缺口检出 ② 逐域补一天后每条规则恰降 1 ③ 账本登记后不判红
    # ④ 篡改后 RW-2 报出 ⑤ 结论 PASS）；rc=0 才算过。跑它不连库、秒级。
    ("因子统计", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "因子统计.py"), "--self-test", "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "C1/C2 统计量：NW 自相关校正/NW 白噪声不虚增/半衰期已知答案/换向检出/调仓周期规则/FM 正反例", True),
    # 2026-10-12 新增：**第 26 域 —— 因子诊断**（C3 regime 分层条件诊断 · C5 分组缩尾）。
    # 为何单独成域：这两个东西的失败模式都是"**判据不判别 = 白写**"——
    # 缩尾若跨组泄漏（用全局分位）等于没分组；条件诊断若夹具不判别，检出状态依赖的能力就是空的
    # （本轮自检前两版就是这么错的，被自己的正反例抓住）。另有 PIT 守门：广度 SQL 不许出现前视算子。
    ("因子诊断", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "因子诊断.py"), "--self-test", "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "C3/C5：缩尾镜像 pandas 逐值一致 · 分组缩尾不跨组泄漏 · 状态分档阈值 · 条件诊断检出/不误报 · PIT 无前视算子", True),
    # 2026-10-12 新增：**第 27 域 —— 数据量级合理性**（M1~M4）。
    # 为何要单独成域：26 个域的数据判据**全是结构性的**（行数/主键/NULL/账本/日期边界），
    # 没有一条比对「量级」。2026-09-21 的两条静默损坏（科创板 vol/amount ×100、北交所整块消失）
    # 因此在 T1~T10 / 健康检查 / 内容指纹 / 契约兼容性 / 门禁全绿的情况下存在了 9 个交易日。
    # 判据：M1 成交额/流通市值 ≤100% · M2 单标的成交额日比 >50x · M3 标的总数日降 >3% · M4 量价自洽。
    ("数据量级合理性（真跑档）", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "量级合理性.py"),
                          "--days", "30", "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "M1~M4 真库判据实际执行（非仅自检）：未登记异常即红；已登记例外走 KNOWN 降 WARN", True),
    # 🔴 2026-11-08 新增：**会话异常（零回应）** —— 会话「出口失明」第一次进视野。
    #
    # 为什么必须单独成域：本仓 76 个域**没有一个读会话归档的"回没回"**。
    # 实测（2026-11-08，746 段会话 / 0.7s）：**4 段真零回应**（`d9fc1f17` / `e2ce2d1c` /
    # `session-e2b63909` / `session-eb05880a`，11-05~11-07），原始事件流里
    # `assistant/attempt=6 / llm/retry=5 / provider=opencode-go / inputTokens=0`
    # ⇒ 用户发了 4~5 条消息、模型侧重试 5 次全空、**一个字都没回**，而归档/门禁/复盘全绿。
    # 代价：老板或队友交代的活直接消失（"派了就不管"的另一种形态，且连"派了"都没记录）。
    #
    # 判据 Z1~Z6 + 射程（**定窄射程，不放宽任何现有判据**——这条写进脚本 docstring，别改回去）：
    #   Z1 用户轮≥1 且 助手轮=0 ⇒ 红；Z2 头部无计数 ⇒ 红（归档坏=判据失明）；
    #   Z3 轨迹 0 字节 且 助手轮=0 ⇒ 并入 Z1；
    #   **Z4 轨迹 0 字节但助手轮≥1 ⇒ 只计数不判红**（实测 19 段健康会话"只对话没调工具"，
    #      任务书初稿「或轨迹 0 字节」按字面会造 19 条假红 —— 见脚本 docstring 的原始读数）；
    #   Z5 用户轮0且助手轮0 ⇒ 只计数（派了没给任务，清理线索）；Z6 对话↔轨迹不同步 ⇒ 红。
    #
    # 档位：struct（实测 0.7s）⇒ `--sec`/`--dev`/全量都跑（会话异常是"每天都会有"的形态，
    # 只在交付前全量看不够）。自检 8 例（人造零回应必被抓 / 正常人必过 / 反误伤 / 窗口对拍）
    # 走「判据自检（汇总）」的 TARGETS（C2 通道），不塞进本行 —— 理由同上方第 34 域。
    ("会话异常", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "会话异常体检.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "零回应会话（用户轮≥1 且 助手轮=0）/ 归档坏 / 对话↔轨迹不同步；"
     "轨迹 0 字节但助手有回复**不判红**（反误伤，19 例实测）；8 例判据自证（实测 0.7s）", True),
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
    ("门禁可信度", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "门禁可信度.py"), "--json"],
     str(CODE_ROOT),
     "G1 覆盖度（非 --fast 才算真跑）/G2 空转档/G3 声明≠登记/G4 长期红/G5 已知异常必须指向判据", True),
    # 与第 27/28 域同先例：**自检单列一域**，不把 `--self-test` 塞进真跑那行
    # （塞进去 = 用自检顶掉真判据 = 放宽；见上方第 34 域注释）。
    ("复盘域", [str(CODE_ROOT / "scripts" / "v2" / "复盘.py"), "体检", "--days", "3", "--json"],
     str(CODE_ROOT / "scripts" / "v2"),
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
    ("备份域", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "备份体检.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "B1 计划任务 Last Result（**在挂 ≠ 成功**）· B2 锚点滞后 · B3 中止标记/残骸/锁残 · "
     "**B4 真跑 verify（最快 4 秒）** · B5 空间水位 · B6 快照节奏 · B7 保留是否执行 · B8 raw 档 · "
     "B10 瞬态跳过 · B11 删除窗口 · **B12 堆积**（`_COMPLETE=False` 份数 / 长命(≥120s)写快照进程 / "
     "单份残骸）（**61 例判据自检**自证能红）", True,
     # 🆕 B3b（2026-10-30）：**轻档命令**（GATES 元组第 6 项，可选）。非全量档
     #    （`--sec / --dev / --affect`）用它 ⇒ 跳过 B4 真跑 verify（p50 133s 的大头），
     #    B1~B3 / B5~B12 照旧全跑；**全量/交付档仍用上面的完整命令**（覆盖不减）。
     [str(CODE_ROOT / "scripts" / "v2" / "质检" / "备份体检.py"), "--no-verify", "--json"]),
    # 2026-10-17 新增（第 45 域）：**业务层可重建** —— 老板当日那条硬要求（业务层不参与备份，
    # 因为它**能**从原始层+事实层重建）的**机械化身**。
    # 为什么需要：那条要求此前只有"现场写脚本跑一次"的证据（J3 验收就是这么做的）——
    # 现场能重建 ≠ 系统能重建；真丢库时没有可复现路径，要求就还是纸面的。
    # 口径：D1 对象集合相等 · D2 各表行数相等 · D3 水位相等 · D4 唯一键唯一 ·
    #      **D5 逐值双向 EXCEPT = 0**（唯一能抓"行数对但值错"的判据）· 旧副本未被触碰（防偷读）。
    #      实测 **1.4s**（idx 域：97,304 行对拍逐值差 0/0）⇒ 挂 `--fast` 档成本可忽略。
    # 边界：只支持已实现域（idx / pools）；传未实现域 ⇒ 本域 rc=2 ⇒ **判红**（不静默当"没有这个域"）。
    # 🔴 2026-11-11（DEF-20261110-98 ①）：**pools 域此前从未在本门禁执行过** —— `--domain idx` 单域
    #     跑绿，读的人以为"9 个 lake 都验过了"。现改成两级：
    #     第 1 项（交付/`--full` 档、`--only` 档）= `idx,pools` —— 多域一起跑、各自对拍；
    #     第 6 项（轻档 `--sec/--dev/--affect`）= 只 `idx`（**pools 实测 710s**，逐池 prebuilt 太重）。
    #     ⚠️ 这是**变严**（多跑一个域的真实对拍），不是放宽；轻档留 idx 只为控制收尾耗时。
    # 逐域结论不全域覆盖的那部分由 ② `--list-domains` + 自检「在役 lake 逐个有结论」兜住（不许静默漏域）。
    ("业务层重建", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "业务层重建.py"), "--domain", "idx,pools", "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "业务层可从原始层+事实层重建（J3）：D1 对象集合 · D2 行数 · D3 水位 · D4 唯一键 · "
     "**D5 逐值双向 EXCEPT=0** · 旧副本未被触碰（**7 例判据自证**：干净必过 / 删 1 行必红 / "
     "在役 lake 逐个有结论 / 漏登记负例 / 结论取值合法 / 未知域 rc=2 / 分隔符等价；"
     "实测 idx 1.4s、pools 710s）", True,
     [str(CODE_ROOT / "scripts" / "v2" / "质检" / "业务层重建.py"), "--domain", "idx", "--json"]),
    # 2026-10-18 新增（第 46 域）：**原始层接入** —— 2026-10-18 发现：一批**直接取外部源**的落地脚本
    # **没接原始层**（实测 14 个，其中 `指数日线腾讯.py` 与 `复权因子xdxr.py` 是**事实层的源头**）
    # ⇒ 它们的数据进了业务层，而 D 盘两层里没有来源 ⇒ **那部分不可重建**（也就在备份之外）。
    # 根因：AGENTS 3b「任何数据第一步只能落原始层」是 **2026-10-13 才定的**，此前的脚本多数没接；
    #      而**没有任何判据盯着"新脚本有没有接"** ⇒ 同一类缺口会继续长。
    # 口径（**抓扩大，不抓存量**）：新违规（取源 + 未落原始层 + 未登记）⇒ **判红**；
    #      存量进 `_state\原始层\未接原始层登记.json`（**只减不增**，每条带 why/prio/fix_by）⇒ 只 WARN。
    #      3 例判据自证（取源未落必红 / 取源已落不红 / 派生不红）。
    ("原始层接入", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "原始层接入.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "取源的落地脚本必须落原始层（AGENTS 3b）：**新违规判红** / 存量登记（只减不增）→ WARN / "
     "登记表失效项提示摘除（**3 例判据自证**；实测 0.03s）", True),
    # 2026-10-18 新增：**原始层开关一致性**（`ADATA_RAW_LAYER`）—— 落盘骨架收敛的配套判据。
    #   判定式逐字相同地存在于 **5 处**（四份实现的开关谓词 + `原始层.py::_enabled()`），
    #   漏改一处 ⇒ 两种**都不报错**的故障：开关关了某域还在写 / 没关某域静默不落盘。
    #   ⚠️ 本域**只调谓词、绝不落盘**：第一版是"真跑四份实现数落盘文件"，必须重定向原始层根才安全，
    #   而根是模块全局常量 ⇒ 一旦某实现提前缓存了根，重定向静默失效、把测试产物写进真原始层
    #   （实测发生过：每跑一次就往 ann/2026-10-13 与 rep/2026-10-12 重写同名文件；
    #   内容相同所以没损坏，但那是运气）⇒ 改成纯谓词比对，物理上不可能写盘。
    ("原始层开关一致性", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "原始层开关一致性.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "`ADATA_RAW_LAYER` 五处谓词（四份实现 + 存储层）在关/开两档下行为一致；"
     "**只问谓词、不落盘**（2 例判据自证；实测 <1s）", True),
    # 2026-10-18 新增（第 48 域）：**必驻层** —— 回答"AGENTS.md 有没有重新膨胀"。
    #
    # 🔴 为什么需要：`AGENTS.md` 是**项目级指令**，随每个会话注入 ⇒ 它的每个字节都是**固定上下文成本**。
    #    它曾涨到 **836 行 / 122 KB**，根源是"每轮交付顺手补一句实测/踩坑/修复"—— 单条都合理，
    #    累积起来就把必驻层变成了第二个 docs。2026-10-18 做了一次彻底下沉（→ 377 行 / 38 KB），
    #    但**瘦身是一次性动作、膨胀是持续过程** ⇒ 没有判据必然复发（与「日志域」当年同一个道理）。
    # 判据：A1 预算（行/字节超限即红）· A2 铁律锚点字面在场（**瘦身不许删铁律**，比膨胀更严重）·
    #      A3 索引无反死链（下沉的前提是指针有效）· A4 下沉承接无孤儿（搬出来却没人找得到）·
    #      A5 门禁域清单覆盖 GATES 全部域名（**新增域忘了登记 ⇒ 红**，靠记性做不到）·
    #      A6 易漂移序号引用 WARN · A7 超长行 WARN。
    # 自检：`--self-test` **14 例**夹具负例（超预算/缺锚点/死链/孤儿/缺域 各自必红）。
    ("必驻层", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "必驻层体检.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "AGENTS.md 防膨胀：预算（行/字节）· 铁律锚点在场 · 索引无反死链 · 下沉无孤儿 · "
     "门禁域清单覆盖 GATES（新增域忘了登记 ⇒ 红）；**14 例判据自证**（离线秒级）", True),
    # 2026-10-18 新增（架构审查批次的接线轮）：**五条架构判据 = GATES 第 51~60 行**。
    # 补的是本仓此前的**结构性盲区**：lake 注册表副本、盘符写死、共享层出边、跨域写、
    # 依赖方向与重复实现 —— **一条判据都没有**（"口径靠记性"，与 2026-10-04 契约冻结前同型：
    # 破功时门禁全绿）。五条都来自同一批**已自证能变红**的草案
    # （`工作区\架构审查_20261018\`，19/11/11/12/10 例负例各自自证），判据逻辑与草案逐位一致，
    # 只补 docstring / 退出码说明 / envelope / 门禁联动段。
    #
    # 🔴 **每条判据下两行**（主检查 + 自检），照「原始层质检 / 原始层质检（自检）」
    #    与「日更载体 / 日更载体（自检）」的先例，理由是一条**双向**的老坑：
    #      · 只下主检查那一行 ⇒ 自检**永不执行**（本仓栽过四次：原始层质检自检 / 因子域 --full /
    #        日志自检 / 日更机械自检 —— 判据随产线改动漂移而无人知）；
    #      · 只下自检那一行 ⇒ `门禁可信度.py` 的 **G2 空转档**判 WARN（"它守的是『自己不会坏』，
    #        不是『数据对不对』"）。
    #    两行是这对判据的唯一正确形态（本批 5 条脚本的 docstring 里各写了一遍）。
    # 成本实测（2026-10-19 本机）：五条主检查 ≈ 10s（注册表同构 1.5s / 挂载 4s / 共享层 2s /
    #    跨域写 2s / 架构边界 1s）；五条自检 ≈ 43s（注册表同构 40s，其余秒级）。
    #
    # ⚠️ 口径重叠（**有意保留，取严者为准，不是放宽**）：
    #    · 「架构边界」A1（共享层不得 import 非共享模块）⊂ 「共享层边界」B1（逐模块允许集，更严）
    #      —— 同一个"共享层 → 域模块"违规会报两次；A1 是探针 10 例自证之一，摘它要同时改自证。
    #    · 「挂载硬编码收敛」比 `健康检查.py:213-230` 的弱重复判据严（条目级白名单 + 全仓 + 任意域），
    #      后者**未动**（是否退役见接线轮报告的建议，属老板/Lead 拍板）。
    # ⚠️ 跨判据假红（2026-10-19 接线时**实跑发现并修掉两条**，记在这里防复发）：
    #    · 「注册表同构判据.py::BASELINE」里的裸目录字面量被本批的发现器当成"目录清单式注册副本"；
    #    · 该脚本的自证夹具里的盘符 lake 路径字面量被「挂载硬编码收敛」当成"新增硬编码挂载"。
    #    两条都按**判据自己的机制**修（`exempt` 登记 + 夹具改拼串），判据口径一字未改。
    ("注册表同构", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "注册表同构判据.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "lake 注册表的**同构**：58 条登记源（权威 `lakedb.py::LAKES` 1 条 + 副本/常量 57 条，"
     "后者含 exempt 3 条 —— 权威 + Rust `LAKES`/`LAKE_DIRS` + "
     "路径常量 + 目录枚举）逐键+逐字段双向比对，**发现器**防『第 9 处未登记副本』；"
     "判据自身异常（解析不出/符号找不到）一律 FAIL **不降级**；实测 ~1.5s", True),
    ("挂载硬编码收敛", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "挂载硬编码收敛.py"), "--check", "--json"],
     str(CODE_ROOT),
     "全仓（`scripts\\` + `apps\\`）盘符写死的 lake 路径：**条目级白名单**（相对路径 + "
     "行内容 sha256[:12] + 掩码字面量），**新增即红**（含净 0 / 同文件再抄一遍），"
     "条目消失提示收紧白名单；解析失败/根缺失/白名单非法 ⇒ FAIL；实测 ~4s", True),
    ("跨盘一致性", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "跨盘一致性.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "缺省档 C+D+E（**秒级**）：快照 `source` 必须是活库根 · 路径字面量棘轮（除 `路径.py` 外"
     "**新增**硬编码根字面量即红、新文件带字面量即红、减少只提示收紧基线）· 三层就位自检"
     "（直接调 `路径.py::check()`）；`--a`/`--full` 属迁移窗口档（不给就 SKIP 并写明，**不当绿**）", True),
    ("共享层边界", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "共享层边界.py"), "--check", "--json"],
     str(CODE_ROOT),
     "共享层（日志/lakedb/路径/原始层/交易日历/内存守卫/_cli/_common/_原始层助手/分钟备用通道）的"
     "**逐模块允许集**：出边越界即红（含共享层→共享层）；动态 import / 自 import / 重名三类豁免"
     "**各自计数可见**，`sys.modules` 软依赖只报告；实测 ~2s", True),
    ("跨域写登记", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "跨域写登记.py"), "--check", "--json"],
     str(CODE_ROOT),
     "**D1** 域脚本不得 import 别的域的域模块；**D2** 跨 lake 写（`lake_attach(..., ro=False)`）"
     "必须登记（存量 4 条带理由，**新增未登记即红**）；**D3** 私有副本**棘轮**（2026-11-01 起"
     "按 **AST 行为**识别：信封 dict 必须真的进输出/被 return 才算 —— 存量 **160 处 / 121 文件**"
     "（JSON envelope 153 处 / raw_scope 骨架 7 处），而旧口径（函数名白名单）只看得见 9 处；"
     "**新增文件或同文件多抄即红**，减少则提示收紧基线；夹具 `_d3_probe.py` **必须被看见**，"
     "看不见 ⇒ 判红）；解析失败判红；实测 ~5.2s", True),
    ("架构边界", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "架构边界.py"), "--check", "--json"],
     str(CODE_ROOT),
     "**依赖方向**：A1 共享层不得 import 非共享模块 · A2 数据层不得 import apps（对拍白名单"
     "逐条登记理由，陈旧也报）· A3 跨域互引（登记的边只减不增）· A4 高扇入 ≥40 未登记即红；"
     "提示项（登记边已消失）不计硬失败；⚠️ 必须带 `--check` 才 rc=1；实测 ~1s", True),
    ("CLI 契约", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "CLI体检.py"), "--check", "--jobs", "8",
                  "--check-doc", "--json"],
     str(CODE_ROOT),
     "CLI 接口规范落地判据：help 路径/编码兜底/未知旗标 fail-fast/`--help` 真跑通/"
     "调用点旗标⊆白名单/md_tools usage 与登记表一致/`help --json`；**动态探测只在静态通过时执行**；"
     "实测 静态 ~28s + 动态 120~200s（受负载影响）", True),
    # 2026-10-20 CLI 升级轮批 A：**命令注册表**是命令面的唯一真相（`adata` 靠它分派、文档靠它生成），
    # 单独一域是为了"改脚本忘了登记"能秒级暴露（0.2s），不用等整轮 CLI 契约（~3min）。
    ("CLI 注册表", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "CLI体检.py"), "--registry-only", "--json"],
     str(CODE_ROOT),
     "F11 命令注册表 ↔ 实际入口**双向**一致：新脚本没登记（`adata help` 调不到）红 / "
     "登记了不存在的（死条目）红 / md_tools 子命令与注册表一一对应；实测 ~0.2s", True),
    # 2026-10-26 新增（DEF-20261026-22）：**CLI 统一入口** —— 回答「`adata help` 到底跑不跑得起来」。
    #
    # 🔴 为什么必须单独成域：本仓的门面命令 **崩了 3 天没人知道**。实测 2026-10-26：
    #    `%PY% scripts\v2\adata.py help` → rc=1，栈顶 `adata.py:113`
    #    `REG.STABILITIES.index(c["stability"])` → `ValueError: tuple.index(x): x not in tuple`；
    #    `--json` 同崩；`help qc`（过滤分支）rc=0 但头行写「共 162 条（99/54/6）」= **159**，静默少 3 条。
    #    根因：`CLI注册表.py::STABILITIES` 少一档「实验」，而注册表有 3 条 `stability="实验"`
    #    （远端实盘/远端部署/实盘数据面，2026-10-23 实盘容器化那批加进来的）。
    #    为什么全绿：**没有任何判据执行过 `adata help`** —— 「CLI 契约」只探每个脚本自己的
    #    `--help`、「契约兼容性」只探 Rust `md_tools`、「CLI 注册表」只比注册表 ↔ 文件；
    #    于是 F11 那句提示语「脚本没登记 ⇒ `adata help` 看不到它们」的前提整体崩了却没人红。
    #
    # 判据：这条命令 rc=0（`adata help` 自己 fail-closed：① 注册表导入期校验
    #    `stability ∈ STABILITIES`；② 头行/`--json` 的 `n` == 分档求和 == 域求和 == 条目数，
    #    不自洽即 rc=1 并点名差在哪）。**故意不带旗标**：`--json` 也是同一条代码路径，
    #    而带旗标会让「CLI 契约」F7 多一条"调用点传了未声明旗标"的 WARN（噪音，不是判据）。
    # 回归：把 `STABILITIES` 里的「实验」删掉 ⇒ 本域 rc=1（负例自证
    #    `工作区\缺陷单清理_20261026\gov-gate\_DEF22_负例自证.py` 8/8）。
    ("CLI 统一入口", [str(CODE_ROOT / "scripts" / "v2" / "adata.py"), "help"],
     str(CODE_ROOT / "scripts" / "v2"),
     "统一入口可发现性：`adata help` rc=0 且条数自洽（n == 分档求和 == 域求和 == 注册表条目）；"
     "注册表 stability 越界 ⇒ 导入期 fail-closed（DEF-20261026-22，含 8 例负例自证）", True),
    ("仓根洁净度", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "仓根洁净度.py"), "--json"],
     str(CODE_ROOT),
     "仓根（+scripts/v2/质检+apps 一层）不得有瞬时产物家族 `tmp*/j1_empty_*/j2_empty_*/"
     "mg_scale_*/verify_live*/_adata_*` 等 ⇒ FAIL · 条目不可读 ⇒ FAIL（ACL 锁死须管理员清）· "
     "未知新条目 ⇒ WARN · `_state\\tmp` 膨胀 ⇒ WARN；6 例自证能红（实测 ~0.2s）", True),
    # 2026-10-22 新增：**文本完整性** —— 起因是"用非 raw 字符串拼 Windows 路径"那条陷阱
    # （`\v` → 0x0B / `\f` → 0x0C / `\r` → CR：文件写成功、py_compile 通过、`--help` 正常，
    # 只有内容被静默改坏；`git diff` 常看不出）。建域当天**扫出 3 处真损坏**：
    # `test_crypto_xcheck.py`（`\fmt::`）、`engine_crypto.rs`（`\frac/`）、本仓 `已知陷阱.md`
    # （`target\release` 的 `\r`）—— 全部修好；另有 1 个 `\r\r\n` 双 CR 的证据文件一并清干净。
    # 口径：控制字符/非法 UTF-8 一律判红；孤立 CR 对**代码/配置**判红、对**文档**只 WARN
    # （`报告\复盘\` 的证据包含贴入的控制台输出，一刀红会天天假红 ⇒ 铁律：假红与漏报一样伤）。
    ("文本完整性", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "文本完整性.py"), "--json"],
     str(CODE_ROOT),
     "控制字符 0x00-0x08/0x0B/0x0C/0x0E-0x1F · 非法 UTF-8 · 代码/配置类孤立 CR ⇒ FAIL；"
     "文档类孤立 CR ⇒ 只 WARN（多为贴入的控制台输出）；棘轮 `ALLOW`（新增即红 / 扫不到提示收紧）；"
     "分母必报（已扫 N / 跳过 >3MB / 非文本）；8 例自证能红（实测 ~3s，4,224 个文本文件）", True),
    # 2026-10-22 新增：**自检覆盖** —— 治的是本仓复发 4 次的那类病：
    # 「判据脚本写了 `--self-test`，而门禁跑它时不带该旗标 ⇒ 那几条自检从来没执行过」。
    # 首跑点名 **9 个**（`t5/t6/t9`、`缺陷单体检`、`预设体检`、`研报质检`、`决策转订单`…），
    # 其中 `预设体检 --self-test` **实测就是红的**（协作段锚点过期 ⇒ AssertionError）——
    # 它恒红至今没人知道，正因为这条命令从没人跑。现全部收进「判据自检（汇总）」域。
    ("自检覆盖", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "自检覆盖.py"), "--json"],
     str(CODE_ROOT),
     "有自检旗标的判据脚本必须真有人跑：门禁带旗标 / 收进「判据自检（汇总）」的 TARGETS / "
     "显式 EXEMPT（带理由）/ 主路径无条件执行（带行号）；四处都没有 ⇒ FAIL；"
     "豁免指向已消失的脚本 ⇒ WARN（可收紧）；7 例自证（纯函数喂合成事实，~0.1s）", True),
    # 2026-10-22 新增：**判据自检（汇总）** —— 把"写了没人跑"的自检真正跑起来（建域时 19 个目标，
    # 2026-11-11 实测 `TARGETS` 已 59 行：数字别写死，以 `判据自检.py` 的 `len(TARGETS)` 为准）。
    # 为什么是一个汇总域而不是 19 个「（自检）」域：域数会翻倍，而自检本身只要"被执行"。
    # 与「自检覆盖」互锁：那边保证"没有漏网的自检"，这边保证"已登记的自检真的跑绿"。
    ("判据自检（汇总）", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "判据自检.py"), "--json"],
     str(CODE_ROOT),
     "**59 个**「门禁不带旗标」的判据自检逐个跑 `--self-test`：任一 rc≠0 / 超时 / 脚本不存在 ⇒ FAIL；"
     "逐个报 rc 与耗时；聚合器自身 3 例自证（rc=0 判过 / rc=1 判红 / 缺脚本判红）；实测 ~8s", True),
    # 2026-10-22 新增：**财务可重建性** —— 把"fin 不可重建"这句**信念**变成一条判据。
    # 起因：`备份体系.md` 长期写"`tsh_*` 九表 ≈311 万行不可重建"+"fin 不进任何档" ⇒
    # 同一份数据"不可重建"且"零备份"。实测（本域原型脚本）**推翻后半句**：九表键集
    # **100% 被事实层覆盖**（`tsh − fact = 0` 键，fact 行数还更多）⇒ 缺的不是数据，
    # 是 `业务层重建.py` 的 fin ① 步。本域守住"事实层没有哪天丢这几列/几天"：
    # 丢了 ⇒ 下一轮门禁红，而不是等谁想起"不可重建"这句话。
    ("财务可重建性", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "财务可重建性.py"), "--json"],
     str(CODE_ROOT),
     "9 张 `tsh_*` 表的 DISTINCT 键集必须 ⊆ 事实层同表：缺键 ⇒ FAIL（点名缺多少）· "
     "事实层目录/parquet 缺失 ⇒ FAIL（读不到 ≠ 没丢）· 行数只报数不判档（`tsh_express` 实测少 58 行属正常）；"
     "5 例自证；实测 **2.3s**（2026-10-22 真库读数：九表 `lake 独有键` 全部 = 0）", True),
    # 2026-11-18 新增：**分层体检**（DEF-20261111-02/40/37/77/78/54 的载体）——
    # 把"同一个知识在两处各写一遍 / 写法在退化的路上没人拦"做成结构棘轮：
    #   A 新增 py 必须登记（含 A2「新增 py 里出现 groupby/rolling/np.* 等计算特征」⇒ 该进 Rust）；
    #   B 财务九表清单只有一处正本；C·C2 私有 envelope 只在正本里（apps 面单列）；
    #   D1 中文宽度写法逐文件只许减；E 人读分支不许另算一遍数据（AST 口径，旧 3000 字符窗口口径
    #   实测 5 处全假阳性）；F 质检目录索引必须与目录逐一对齐。
    # 实测（2026-11-18）：全扫 200 个 py **0.4s**；实埋负例（新增 py / 新增宽度写法 / 索引漏列）
    # 逐项确认会红；`--self-test` 29 例。棘轮基线 = `scripts/v2/质检/分层体检基线.json`。
    ("分层体检", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "分层体检.py"), "--json"],
     str(CODE_ROOT),
     "结构棘轮七项（A 新增 py 必须登记 + A2 新增 py 里的计算特征 / B 财务九表清单唯一正本 / "
     "C·C2 envelope 唯一正本（apps 面另计）/ D1 中文宽度写法逐文件只许减 / E 人读分支另算数据 / "
     "F 质检目录索引与目录一致）⇒ 新增或增长即 FAIL，减少只 WARN；基线 "
     "`scripts/v2/质检/分层体检基线.json`（`--dump-baseline` 重铸，重铸≠批准）；索引 "
     "`--write-index` 机械生成；29 例自证；200 文件 0.4s", True),
    # 2026-10-22 新增：**反模式扫描** —— 把"文档写着禁用、却没人守"的写法钉成棘轮。
    # 实测依据：`executemany` 当时还有 **3 处真违规**（`指数日线腾讯.py`，已随本域一并修掉：
    # 改注册 Arrow + `INSERT … SELECT`，再按同一交易日重跑，行数与逐列 hash **与改前逐位一致**）。
    # 同时收口：`INSERT OR IGNORE/REPLACE`/`ON CONFLICT` · `DATE ?` · `count(*) rows`（保留字）·
    # `LEFT ASOF JOIN` · `FROM (read_parquet(` · `CREATE VIEW … *.parquet`。
    # 只认**代码**：注释与 docstring 先剔除（首跑 29 处命中里 19 处是"说明文字"），
    # 内存库/临时表/单测夹具的 5 处登记进 ALLOW（带理由，扫不到会提示收紧）。
    ("反模式扫描", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "反模式扫描.py"), "--json"],
     str(CODE_ROOT),
     "7 类禁用写法（executemany / INSERT OR IGNORE·REPLACE·ON CONFLICT / `DATE ?` / "
     "`count(*) rows` / `LEFT ASOF JOIN` / 表函数带括号 / 视图 `*.parquet` glob）⇒ 未登记即 FAIL；"
     "注释与 docstring 剔除后再判；ALLOW 棘轮（新增即红、扫不到提示收紧）；"
     "判据自身排除扫描（自检夹具必须写出坏样本）；7 例自证；实测 302 文件 ~1s", True),
    # 2026-10-22 新增：**lake 元数据体检** —— 把"9 个 lake 都是 WAL / data_path 都指在本仓"
    # 这两件**从来没被跨库断言过**的事变成判据。`journal_mode` 全仓只有 `lakedb.py::ensure_catalog_wal`
    # （建库那一刻跑一次）在管；而 catalog 记的是**绝对路径**，迁盘（10-09 迁 E / 10-17 迁 D）
    # 不会自动改写 —— 已知陷阱「视图/文件里的绝对路径不会随迁移自动改写」正是这一族，
    # 而老判据 `lake视图路径.py` 只看**视图 SQL**，不看 catalog 自己的 data_path。
    # 另抽 5 个 data_file 落盘核对：catalog 说有、盘上没有 ⇒ 读的时候才炸（最狠的一种）。
    ("lake 元数据体检", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "lake元数据体检.py"), "--json"],
     str(CODE_ROOT),
     "9 个在役 lake：catalog `journal_mode` 必须 wal · `data_path` 必须等于该 lake 的 `data\\` "
     "（迁盘残留即红）· 列注册表不得为空 · 抽样 5 个 data_file 必须在盘上 · "
     "退役 `bt` 目录不存在 ⇒ SKIP 不判红；7 例自证；实测 **0.5s**（2026-10-22 读数：九湖全 wal、"
     "data_path 全对、抽样文件全在）", True),
    # 2026-10-26 新增（DEF-20261026-26）：**台账体检** —— 回答「事实台账自己会不会漂」。
    #
    # 🔴 为什么必须进门前判：`台账体检.py` 与 `发现回归.py` **此前都不在 81 域内**
    #    （`grep -c "台账体检\|发现回归" 门禁.py` = 0）⇒ 台账可以一直烂而没有任何红灯。
    #    实测 2026-10-26：`台账体检.py --json` → `ok:false`，两条 hard：
    #    ① `facts[在役lake数].claims[1]` / `facts[池数].claims[1]` 指向**已删文档**
    #       `.agents/docs/关键路径与数据规格.md`（2026-10-22 并入投资系统总纲）⇒ **扫描面为空 =
    #       假归零**（"0 命中"看起来像"没有漂移"）；
    #    ② `facts.门禁域数.value = 61`（2026-10-19 的读数）而门禁实测 **81 域**，且它的
    #       `authority` 命令本身 rc=1（`%PY% -c …` 的引号在 shell 下被打散）——**判据先过期**。
    #    台账是 00:30/03:00 复盘与 doc-sync 的**基线**，基线错了后面全错。
    #
    # 口径：本域跑 `台账体检.py`（**不带 `--json`**，避免 CLI 契约 F7 多一条"调用点旗标"噪音），
    #    rc=0 即结构全过。**只挂结构版**：`发现回归.py --check` 要给 10+ 条历史发现逐条人判，
    #    进快档会变成"天天红的噪音"（而噪音会训练人忽略红灯 —— DEF-20261026-23 的根因），
    #    它该进夜间/复盘档，由专项批次处理（见缺陷单 §5⑤ 的反方考量）。
    # 与「门禁自身完整性 I4」互锁：I4 判**值**（事实台账的门禁域数 == len(GATES)），本域判**结构**。
    ("台账体检", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "台账体检.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "事实台账/发现台账的**结构**判据：value↔authority 必须都在 · measured 日期戳 · 声明模式有上下文锚 · "
     "`claims.file` 必须存在（指向已删文档 ⇒ 扫描面为空 = **假归零** ⇒ 红）· 发现台账 id/state/"
     "fingerprint/location 指针（DEF-20261026-26；实测 ~0.1s）", True),
    # 2026-10-22 新增：**陷阱台账** —— 治老板那句"有的已经过时、过期，有的确实存在"的**根**。
    # 台账当时是散文：2,351 行 / 230 条里只有 22 条带"已修"、3 条带"未修"、**0 条有过期机制**
    # ⇒ 读的人分不清"还活着"和"早修了"。本域把"每条必须交代四件事"变成可判事实：
    # **状态 / 载体 / 判据指针 / 复核日**（索引放 sidecar `_state\陷阱台账\台账.json`，
    # 不给文档塞标记 —— 那份文档刚减量 11%，塞标记会重新膨胀且没人记得改）。
    # 棘轮：文档新增条目没登记 ⇒ 红；`FIXED` 必须给**能解析**的判据指针（门禁域名或 `文件::用例`）；
    # 复核日过期 ⇒ WARN（"过期"从此看得见，而不是等下次有人通读）。
    ("陷阱台账", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "陷阱台账.py"), "--json"],
     str(CODE_ROOT),
     "`已知陷阱.md` 每条必须登记 status/载体/judge/review_due：未登记 ⇒ FAIL · "
     "status 非法 ⇒ FAIL · status=FIXED 的 judge 指针解析不了 ⇒ FAIL · 复核日过期 ⇒ WARN · "
     "索引里多出的行 ⇒ WARN（提示刷新）；7 例自证；实测 ~0.1s（2026-10-22 首播 245 条，"
     "其中 16 条 FIXED / 6 条 KNOW 带判据指针，其余 UNVERIFIED 待分类）", True),
    # 2026-10-26 新增（IMP-20261024-06 / DEF-20261026-06）：**实盘容器** —— 容器里的 Linux 制品
    # **是不是当前源码编出来的**。为什么必须成域：容器里的 `strategy` 是**另一份制品**，
    # 与 Windows 侧 exe 完全独立 —— 实测 2026-10-23 14:13 之后引擎改了 4 轮（强平/撮合次序/
    # 名义杠杆/内存阀），镜像里那份一直停在旧版本，而 76 个域**没有一条**看得见它
    # （"制品新鲜度"只盯 exe）。同一批还发现 `.dockerignore` 已把 `apps/sim_train_rs` 排除
    # ⇒ 基础镜像自 10-23 16:26 起**根本重建不出来**（DEF-20261026-06，已修）。
    # 口径（能力可观测，不猜 mtime）：C1/C2 镜像与二进制在 · C3 镜像内 `strategy backtest --help`
    # 必含 `REQUIRED_BACKTEST_FLAGS`（现 `--liq-order`；**新增引擎参数要加进该表**，旧镜像即红）·
    # C4/C5/C6 两个运行时镜像存在 + 同样认得参数 + 不早于基础镜像。
    # docker 不可用 ⇒ **SKIP**（不判红，但判读行会写 SKIP = "它没验"）；实测 3.0s。
    # 红线自证：`--base-image adata-rust:2108809-dirty-20261023`（10-23 旧镜像）⇒ C3 FAIL、rc=1。
    ("实盘容器", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "实盘容器体检.py"), "--json"],
     str(CODE_ROOT),
     "容器制品新鲜度：镜像在 · 镜像内 `strategy backtest --help` 必含当日参数 · 运行时镜像不早于基础镜像 · "
     "docker 不可用 ⇒ SKIP（**能对 10-23 旧镜像判红**；实测 3.0s）", True),
    ("磁盘水位", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "磁盘水位.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "工作区/回测中间件/缓存/盘可用：runs 目录数 · **两个桶**的 run inputs 体积"
     "（已完成 run 用**最大**、未完成 run 用**个数/总量**，DEF-20261027-02）"
     "（`_cache\\mat` 未落地 ⇒ SKIP）· 盘可用 · 工作区误落点名（junction = 已归档不告警）；"
     "**枚举全部 run、只限量体积**（不再抽 20 个算均值 ⇒ 同一现状不再红绿交替）；**只读元数据**，"
     "实测 50 ms；WARN 只标注、FAIL 判红", True),
    ("孤儿进程", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "孤儿进程.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "跑了很多小时却什么都没在干的本仓进程：年龄 ≥6h + 工作区空闲 ≥2h ⇒ 卡死嫌疑；父进程已死 ⇒ 孤儿；"
     "看不出工作区只记 unknown（防误报服务进程）；**只报不杀**；缺省 WARN / --strict 才 FAIL（毫秒级）",
     True),
    # 🔴 2026-11-18 新增（第 84 域）：**研究工场域** —— `apps\research_lab\`（假说产能流水线）的
    #    资产体检。为什么必须有：这个资产的三处坏法**都不会自己报错**（静默假 IC / feedback 契约缺键
    #    / prompt 口径污染），2026-11-18 一天之内全踩过，靠人记笔记防不住。
    #    判据 F1~F7 全是**静态 + 一次 `cli.py --help`**（实测 ~1s）：不跑 docker、不读 lake ——
    #    重活（selftest/parity/run）留在 `cli.py` 的交付流程里，两者分工写进 docs §5。
    #    `--self-test` 3 例变异实证（F2 改回位置对齐 / F3 背景混入 CSI300 / F1 删文件）
    #    —— 自检本身也抓到过一次"用例写歪了"（变异落在被扫正文之外）。
    ("研究工场域", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "研究工场体检.py"), "--json"],
     str(CODE_ROOT),
     "研究工场资产（apps\\research_lab）契约回归：F1 文件齐备 · **F2 Runner 契约**（禁 np.corrcoef "
     "喂 Series/rank、`rank().corr(`+`join=\"inner\"` 必须在场、name=0×2、feedback 5 必键）· "
     "F3 场景背景无 A 股/qlib 术语且带防前视/成本口径 · F4 正本 docs · F5 技能正本=镜像 · "
     "F6 `cli.py --help` rc=0 + 7 子命令 · F7 成本实测读数落文档；`--self-test` 3 例变异实证（~1s）",
     True),
    # 🔴 2026-11-22 新增（第 86 域）：**策略库布局** —— 老板当日令：策略要分「正式注册版本」与
    #    「迭代版本」，一类策略一个家族目录（根=正式、`versions\`=迭代），**正式版必须有声明**
    #    （逻辑/入场/出场/参数），必要参数必须可传参。此前 39 个策略平铺、谁正式谁研究只写在
    #    README（且缺 15 行）⇒ 部署/监控/准入三处各解析一遍，2026-11-17 已因"复制父文件漏 live 块"
    #    出过事故。本域只判**结构合规 + 声明齐备 + 声明指向那一版代码**（静态、~1s），
    #    **不判策略好坏**（那是准入 + 老板三条线的活）。
    #    L1 布局（扁平遗留：crypto 红 / ashare·fut 待迁移 WARN）· L2 声明齐备 ·
    #    L3 声明与 CONFIG.params 一一对应（含默认值）· L4 code_sha256 绑定当前文件 ·
    #    L5 迭代版不许自称 registered。SQL 裸数字只作 WARN 列出（结构窗口已在 sql_literals 剔除）。
    #    `--self-test` 7 例变异实证（删声明/漏参数/默认值错/sha 错/扁平文件/迭代自称正式/绿样本）。
    ("策略库布局", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "策略库布局.py"), "--json"],
     str(CODE_ROOT),
     "策略库正式/迭代分离 + 正式版声明：L1 布局（家族根=正式 / versions=迭代 / 扁平遗留判红；"
     "ashare·fut 待迁移 WARN）· L2 spec.json 齐备 · L3 声明与 CONFIG.params 一一对应（含默认值）· "
     "L4 registration.code_sha256 绑定当前 .py · L5 迭代版不许自称 registered；"
     "SQL 裸数字只列 WARN；`--self-test` 7 例变异实证（~1s）",
     True),
    # 🔴 2026-12-20 新增（DEF-20261220-01）：**调度引擎存活** —— data-daily 调度引擎 12-16 02:36
    #    启动后即死、5 天没人拉起，而所有既有判据都跑在链内（链停判据也停）⇒ 没有任何判据看它。
    #    本域**独立于调度**：只读引擎自己的三份账（runs.jsonl 末条 endedAt / engine.lock pid /
    #    scheduler.log 末行）。runs 连续 >24h 无记录 ⇒ 红；engine.lock 内 pid 已死或缺锁 ⇒ 红；
    #    `--self-test` 含三红 + 2 边界（23.9h 过 / 24.1h 红）+ fail-closed（缺 runs 文件必红）。
    ("调度引擎存活", [str(CODE_ROOT / "scripts" / "v2" / "质检" / "调度引擎存活.py"), "--json"],
     str(CODE_ROOT / "scripts" / "v2" / "质检"),
     "data-daily 调度引擎独立探活：runs.jsonl 最近一条 >24h ⇒ 红 · engine.lock 内 pid 已死/缺锁 ⇒ 红 · "
     "scheduler.log 末行只报（归因）；只读、不依赖链内步骤；`--self-test` 三红 2 边界（~0.1s）",
     True),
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


#: 认「结论行」—— 失败域的**可归因摘要**（不是末行）。
#: 🔴 2026-10-20 新增（门禁体系评估轮，实测驱动）：原实现把「最后一行」当结论
#:   （`tail[-1]`），而末行往往是**补充说明**而不是结论。两个实锤（都对归因产生过误导）：
#:   · `加密域质检`：509 次运行里 477 次 rc=1，末行**全部**是
#:     `⚠️ 1 条判据本次未验（多为需 --online 的抽样对拍）` ⇒ 按末行归因会得出
#:     「它是个恒红的无信息域」的**错误结论**；真因是 `✗ C3 周期连续性 —— 整天缺失 62065 个`。
#:   · `备份域`：末行是 `修：看 备份体系.md §3.3` 这类**处置提示**，不是本次判据结论。
#:   ⇒ 失败域优先取**结论行**（`结论`/`判读`/`==> ... FAIL|WARN`，取最靠后一个）；
#:   找不到再退回含 `FAIL` 的行；都没有才用末行。
#:   **只改归因展示（人读「结论」列 + 日志 gate.domain.conclusion），不改 rc、不改任何判据。**
_CONCL_PAT = re.compile(r'(?:结论|判读|verdict|==>)[^\n]{0,120}', re.I)
_FAIL_PAT = re.compile(r'FAIL[^\n]{0,120}')


def scan_conclusion(text: str) -> str:
    """失败域的可归因摘要（结论行 > 含 FAIL 的行 > 末行）。"""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return "（无输出）"
    for pat in (_CONCL_PAT, _FAIL_PAT):
        hits = [m.group(0).strip() for ln in lines[-60:] for m in [pat.search(ln)] if m]
        if hits:
            return hits[-1]
    return lines[-1]


#: JSON verdict 的**权威优先级**（B2，2026-10-30）：域自报比"从 rc 猜"更细。
#: 为什么不干脆全信 JSON：rc 是硬信号 —— `rc≠0` 一定是失败/超时，不许被 JSON 洗白（只允许**反向**加严）。
_JD_VERDICTS = ("PASS", "WARN", "FAIL", "ERROR", "SKIP")


def scan_envelope(text: str) -> dict:
    """从域输出里找**最后一条** envelope（`{"schema":1,...,"data":{...}}`），返回**整个 dict**；找不到给 `{}`。

    为什么要"从后往前找"而不是只看末行：Python 侧 envelope 追加在 **stdout 最后一行**，但门禁把
    stdout/stderr 拼在一起看（`out_all`），stderr 的尾巴可能排在它后面；只看末行会漏。
    只看尾部 40 个非空行（域输出可能有几万行，全扫是浪费）。
    """
    tail = [ln.strip() for ln in text.splitlines() if ln.strip()][-40:]
    for ln in reversed(tail):
        if not ln.startswith("{"):
            continue
        try:
            e = json.loads(ln)
        except Exception:                            # noqa: BLE001 —— 不是 envelope 的 JSON：跳过
            continue
        if isinstance(e, dict) and e.get("schema") == 1 and isinstance(e.get("data"), dict):
            return e
    return {}


def scan_json_verdict(text: str) -> dict:
    """→ 最后一条 envelope 的 `data`（`scan_envelope` 的薄封装，保留旧签名）。"""
    return scan_envelope(text).get("data") or {}


def decide_verdict(rc, jd, has_warn: bool, has_skip: bool, env_ok=None):
    """→ `(rc_effective, verdict, has_warn, has_skip, note)` —— **JSON 优先，只许加严**（B2）。

    规则（为什么不是"全信 JSON"）：
      · `rc≠0` ⇒ 永远保持失败/超时（rc 是硬信号，**不许被 JSON 洗白**）；
      · `rc=0` 而 JSON 说 `FAIL/ERROR` ⇒ **判红**（域自己说失败，比出口码更细）；
      · `rc=0` 而 JSON 说 `WARN/SKIP` ⇒ 标出来（文本里可能没打，判读列要能看见）；
      · **没有 `verdict` 字段、但 envelope 顶层 `ok=false` 且 rc=0** ⇒ 标 **WARN**（不是 FAIL）：
        `rc=0` 是域在明说"我不拦人"（例：`策略死参数` 缺省 WARN、`--strict` 才拦），
        `ok=false` 是"判据不干净"；两者并存 = WARN 级事实，**判读列必须看得见**
        （2026-10-30 实测：这条规则之前，4 个死参数被静默判 PASS）；
      · 找不到 envelope ⇒ 完全退回原文本判读（零行为变化）。
    抽成纯函数是为了自检能直接喂各种组合（主循环里那段逻辑改一处漏一处的风险最高）。
    """
    jv = str((jd or {}).get("verdict") or "").strip().upper()
    vd = verdict_of_rc(rc)
    note = ""
    if jv in ("FAIL", "ERROR") and rc == 0:
        return 1, "FAIL", has_warn, has_skip, f"JSON verdict={jv} 而 rc=0 ⇒ 取 JSON 判红"
    if jv == "WARN" and rc == 0 and not has_warn:
        has_warn = True
        note = "JSON verdict=WARN（文本里没标出来）"
    if jv == "SKIP" and rc == 0 and not has_skip:
        has_skip = True
        note = note or "JSON verdict=SKIP（文本里没标出来）"
    if not jv and env_ok is False and rc == 0 and not has_warn:
        has_warn = True
        note = "envelope ok=false 而 rc=0 ⇒ 标 WARN（域选择不拦人，但判据不干净）"
    return rc, vd, has_warn, has_skip, note


# ── 门禁自身完整性（2026-10-26 新增；DEF-20261026-34）────────────────────────────
# 🔴 **为什么要它**：门禁的每个域都靠「载体脚本路径」跑判据，而这些路径**没有版本控制的约束**。
#   实测事故（2026-10-26 审计）：`磁盘水位` 域与其注册表条目一起加进来，但载体
#   `scripts\v2\质检\磁盘水位.py` **是 untracked**（`git ls-files` 查无）⇒ 提交/克隆/回滚之后
#   门禁会因缺文件而红（更糟：域被静默跳过），而**当时没有任何判据看得见**（"注册表同构"
#   只看 lake 注册表、"CLI 注册表"只看注册表 ↔ 文件在场）。
#   同族教训：`门禁域清单与演进.md` 的 A5 只判"域名有没有登记"，判不到"载体在不在库里"。
#
# 判据（任一 FAIL ⇒ 整体 rc=1，且在跑任何域**之前**就停 —— 载体的洞会让后面的结论都不可信）：
#   I1 每个域的载体文件在盘上（仓外路径也算 FAIL）；
#   I2 每个域的载体在 **git 索引**里（`git ls-files`，一次调用比 81 次 `--error-unmatch` 快得多）；
#   I3 域名不重复（重复会让 `--only` 命中两条、也让「上次全量绿」台账串号）。
# ⚠️ I2 的**降级口径**：`git` 不可用 / 不是仓库 ⇒ 只 WARN 并**明说这条判据没跑**（zip 导出的
#   副本没有 .git，此时"不在索引里"不是缺陷）；git 可用而载体真不在索引 ⇒ **FAIL 不降级**。

_GIT_TRACKED: dict[str, 'tuple[set[str] | None, str]'] = {}


def _enclosing_repo(p: Path) -> Path | None:
    """最近的自包含 git 仓根（`p` 或其祖先里有 `.git`；不越过仓根 E:\\A-data）。

    🔴 **为什么不是"只要主仓索引"**：本仓有**已定稿的 Git 边界**（AGENTS.md「Git 与远端边界」）——
    `apps\\strategy\\` / `apps\\live\\` / `apps\\sim_train\\` / `apps\\dsh_modes_preset\\` 是
    **独立本地仓、永不入远端**（`.gitignore` 显式忽略整目录）。首版判据只查主仓索引，
    一跑就把那两个 `run_all.py` 判红 —— 那是**假红**（它们在自己的仓里是被跟踪的），
    而假红与漏报一样伤。所以口径是：**载体必须在"它所属的那个仓"的索引里**。
    """
    d = p if p.is_dir() else p.parent
    while True:
        if (d / ".git").exists():
            return d
        if d in (ROOT, CODE_ROOT) or d.parent == d:
            return None
        d = d.parent


def _git_tracked(repo: Path) -> 'tuple[set[str] | None, str]':
    """某个仓里全部被跟踪文件的相对路径集合（`/` 分隔）；不可用时给原因。按仓缓存。"""
    key = str(repo).lower()
    if key in _GIT_TRACKED:
        return _GIT_TRACKED[key]
    try:
        r = subprocess.run(["git", "-c", "core.quotePath=false", "ls-files", "-z"],
                           cwd=str(repo), capture_output=True, timeout=180)
    except (FileNotFoundError, OSError, subprocess.SubprocessError) as e:
        _GIT_TRACKED[key] = (None, f"git 不可用（{type(e).__name__}）")
        return _GIT_TRACKED[key]
    if r.returncode != 0:
        err = (r.stderr or b"").decode("utf-8", "replace").strip().splitlines()
        _GIT_TRACKED[key] = (None, f"git ls-files 在 {repo} 下 rc={r.returncode}"
                                  f"（{err[0][:100] if err else '无 stderr'}）")
        return _GIT_TRACKED[key]
    items = [x.replace("\\", "/") for x in r.stdout.decode("utf-8", "replace").split("\0") if x]
    _GIT_TRACKED[key] = (set(items), "")
    return _GIT_TRACKED[key]


def check_carriers(gates_gates=None) -> 'tuple[list[str], list[str]]':
    """门禁自身完整性：返回 (FAIL 清单, WARN 清单)。纯只读，实测 ~0.15s（含 2~3 个仓的 git 调用）。"""
    gates_gates = GATES if gates_gates is None else gates_gates
    fails: list[str] = []
    warns: list[str] = []

    names = [g[0] for g in gates_gates]
    dup = sorted({n for n in names if names.count(n) > 1})
    if dup:
        fails.append(f"I3 域名重复 {len(dup)} 个：{', '.join(dup)}")

    untracked: list[str] = []
    for g in gates_gates:
        p = Path(g[1][0])
        try:
            r = str(p.resolve().relative_to(CODE_ROOT)).replace("\\", "/")
        except ValueError:
            fails.append(f"I1 域载体在仓外：{g[0]} → {p}")
            continue
        if not p.is_file():
            fails.append(f"I1 域载体不存在：{g[0]} → {r}")
            continue
        repo = _enclosing_repo(p.resolve())
        if repo is None:
            fails.append(f"I2 域载体不在任何 git 仓内：{g[0]} → {r}")
            continue
        tracked, why = _git_tracked(repo)
        if tracked is None:
            warns.append(f"I2 **本次没跑**（{why}）—— {r} 的索引核对没过，别当它过了")
            continue
        try:
            rp = str(p.resolve().relative_to(repo)).replace("\\", "/")
        except ValueError:
            rp = r
        if rp not in tracked:
            untracked.append(f"{g[0]}→{r}")
    if untracked:
        fails.append(f"I2 域载体不在**所属仓**的 git 索引内 {len(untracked)} 个"
                     f"（提交/克隆/回滚后会缺文件，门禁在那时会坏）：" + "; ".join(untracked[:8])
                     + ("…" if len(untracked) > 8 else "")
                     + "（修：`git add` 载体脚本；或先把该域从 GATES 撤下）")

    # I4 事实台账的「门禁域数」必须 == GATES 实际域数（DEF-20261026-26 的"自漂"根治）。
    # 为什么放在这里而不是台账体检里：台账体检只判**结构**（字段在不在、模式合不合法），
    # 判不到"这个数是不是真的"；而域数是**门禁自己产出的**（len(GATES)）⇒ 唯一能自动比的
    # 地方就是门禁本体。2026-10-26 实测：台账写 61、门禁 81，差 20 个域，而**没有任何红灯**。
    try:
        _led = json.loads((ROOT / ".agents" / "state" / "事实台账.json")
                          .read_text(encoding="utf-8-sig"))
        _v = ((_led.get("facts") or {}).get("门禁域数") or {}).get("value")
        if _v is None:
            warns.append("I4 事实台账里没有「门禁域数」这一条 —— 本次没核对域数")
        elif int(_v) != len(gates_gates):
            fails.append(f"I4 事实台账 `门禁域数` = {_v} 而门禁实测 {len(gates_gates)} 域"
                         f"（台账是复盘/doc-sync 的基线，值不对 ⇒ 全仓文档都在按旧值校验。"
                         f"修：改 .agents\\state\\事实台账.json 的 value/measured，再跑 "
                         f"`事实台账.py --check`）")
    except Exception as _e:                       # noqa: BLE001 —— 读不到 ≠ 对得上
        warns.append(f"I4 事实台账读不到（{type(_e).__name__}）—— 本次没核对域数")

    # I5 域分档（B1，2026-10-30）：每个域必须能被归到 `CLASSES` 里的某一类。
    # 为什么缺一即 FAIL：分档是 `--sec/--dev/--affect` 的地基，**没分档的域会被静默跳过**
    # ⇒ "没跑"伪装成"通过"（本仓最忌讳的假绿）。不加"按名字猜"是因为猜错了没人发现。
    _unknown_cls = [n for n in names if _class_of(n) not in CLASSES]
    if _unknown_cls:
        fails.append(
            f"I5 {len(_unknown_cls)} 个域没有合法分档（class ∈ {list(CLASSES)}）："
            + "; ".join(f"{n}→{_class_of(n)}" for n in _unknown_cls[:8])
            + "（修：在 门禁.py::DOMAIN_CLASS 里登记）")
    _stale_cls = sorted(set(DOMAIN_CLASS) - set(names))
    if _stale_cls:
        warns.append(f"I5 DOMAIN_CLASS 里 {len(_stale_cls)} 条对应的域已不在 GATES"
                     f"（删掉或改名，否则分档表会漂）：{_stale_cls[:6]}")
    return fails, warns


def _carrier_of(argv: list[str]) -> str:
    """域载体（判据 id）：argv[0] 相对仓根的路径（`/` 分隔）；仓外则原样。"""
    if not argv:
        return ""
    p = Path(argv[0])
    try:
        return str(p.resolve().relative_to(CODE_ROOT)).replace("\\", "/")
    except (ValueError, OSError):
        return str(argv[0])


def _repro_cmd(argv: list[str]) -> str:
    """可复制的**复现命令**（`%PY% <域载体> <其余参数…>`，仓内路径用相对形式）。

    DEF-20261026-23 的 ③：台账原先只有 `rc` + 结论行 —— 事后要复现某条红，得自己回去翻
    `门禁.py::GATES` 拼命令（而这一步最容易拼错）。现在每条 `gate.domain` 事件自带可粘贴命令。
    """
    parts = []
    for i, x in enumerate(argv):
        s = _carrier_of([x]) if i == 0 else x
        parts.append(f'"{s}"' if " " in s else s)
    return " ".join(["%PY%"] + parts)


# ── 各域「上次真跑」台账（2026-10-20 新增，--status）───────────────────────────────
# 🔴 **为什么需要它**（老板 2026-10-20 提问："不涉及数据域的开发交付也要跑数据域质检吗"）：
#   答案是不需要 —— **数据域质检已经由每日全量门禁覆盖**（23:00 DSH 质检任务 + 03:30
#   `日更机械` 的 b4「全项目门禁（收尾判据）」；实测 9 天 12 次全量档）。
#   开发交付时**重复跑同一批数据域 = 零信息量**，而且它占全量成本的 63%。
#   缺的那一环是：交付时**怎么确认"数据域昨天/今天真的验过且是绿的"** ——
#   以前只能"再跑一遍"，这才是 480 次运行里大量重复的根因。
#   ⇒ `--status` 读 `logs\`（每域每次运行都有 `gate.domain` 事件）回答这个问题，**秒级、不跑任何域**。
#
# ⚠️ 它**不是判据**：rc 恒 0，只报事实。强制力留给「门禁可信度」的 G1/G4 与将来的 G6(max-age)。
_DATA_DOMAINS = {
    "数据层质检 T1~T10", "原始层质检", "加密域质检", "池库体检", "财务质检（PIT 事件表）",
    "东财域质检", "公告域质检", "研报域质检", "期货域质检", "ETF 域质检", "加密事实层", "TradFi 域质检",
    "数据量级合理性（真跑档）", "内容指纹", "数据层健康检查", "业务层重建", "lake 视图路径",
}
_DATA_FRESH_H = 48      # 数据类：48h 内必须有一次**全量档且全绿**（每天 1~2 次全量 ⇒ 留一天余量）
_STRUCT_FRESH_H = 168   # 结构/代码类：7 天内有一次全量档全绿即可


# ── 域 rc → 判读四态（DEF-20261026-23 ②；2026-10-27）────────────────────────────
# 退出码语义沿用 `.agents\docs\CLI接口规范.md` §2，并**只加不改**地补一档 4：
#   0=PASS · 1=FAIL · 2=bad_args · 3=让路失败/内部错 · **4=PARTIAL（未跑完；既不是成功也不是失败）**
# 为什么要有它：`日更机械 --phase crypto` 每小时那轮的正常形态是「预算用尽、下轮续」，
# 历史上与真失败共用 rc=1 ⇒ 一天 24 条「失败」噪声把真红淹掉（DEF-20261026-23 现象②）。
# 🔴 分开的**唯一**目的：让「未跑完」不再冒充「失败」。反向不成立 —— 真失败(1)/撞锁(1)/
#    让路失败(3) **一律不降级**，判定发生地是 `日更机械.py::main` 末段，带正负例自证。
RC_PARTIAL = 4


def verdict_of_rc(rc) -> str:
    """域退出码 → 判读（**只按 rc 判**，不猜输出文本）。"""
    if rc == 0:
        return "PASS"
    if rc == RC_PARTIAL:
        return "PARTIAL"
    if rc == 2:
        return "bad_args"
    if rc == 124:
        return "TIMEOUT"
    return "FAIL"


# ── 「这条红是谁造成的」归因表（DEF-20261026-23 ①；2026-10-27）──────────────────
# 老板 2026-10-27 定：池库体检这类红必须能区分「**数据未补**」与「**判据失效**」——
# 前者等补数、后者要改判据，处置完全相反；而 `--status` 以前只说"红了"，人得自己翻 logs。
# 🔴 口径：每条 = (类别, 指纹正则, 下一步命令)，**指纹必须当场在台账文本里命中才算数**；
#    命中不了 ⇒ 归「未知」并要求人工复核（**不猜、不按记忆登记**）。
_KIND_DATA_GAP = "数据未补"
_KIND_PARTIAL = "未跑完"
#: 🆕 2026-11-07：**已知异常未签字**（源侧脏值 / 台账 KE 状态不是 accepted·known）。
#: 与「数据未补」处置相反：补数补不回来，要么老板在台账签字，要么改判据口径。
_KIND_PENDING_SIGN = "待签字（已知异常未登记）"
#: 每条 = (类别, 指纹正则, 下一步命令)。**一个域可登记多条**，按顺序**首命中生效**
#: （2026-11-07 起：同一个域可能有两类红，旧结构只允许一条 ⇒ 只能写宽泛指纹 ⇒ 误归因）。
_RED_ATTRIBUTION: dict[str, list[tuple[str, "re.Pattern[str]", str]]] = {
    # 池库体检：原始层缺 17 份中证调样公告详情 + 8 份附件（2026-10-27 实测 errors 原文）
    "池库体检": [(_KIND_DATA_GAP, re.compile(r"原始层只有|补落调样公告|缺 \d+ 份"),
                  "%PY% scripts\\v2\\落地\\补落调样公告.py")],
    # 加密域质检：C11*/C12* 库内落后（补数中）
    "加密域质检": [(_KIND_DATA_GAP, re.compile(r"C11[ab]?|C12[ab]?|库内落后|落后|缺口"),
                    "%PY% scripts\\v2\\落地\\加密日更.py --from-raw")],
    # ETF 域质检：E6（源侧封禁期补不了）
    "ETF 域质检": [(_KIND_DATA_GAP, re.compile(r"E6|塌方|封禁"),
                    "%PY% scripts\\v2\\质检\\ETF质检.py")],
    # 东财域质检：**两类红必须分开归因**（2026-11-07 修，见 §③e/③f 回归）
    "东财域质检": [
        # ① A4 非负红 = 源侧脏值 / 已知异常台账未签字。真形态（2026-11-07 实测 errors 原文）：
        #    `em_margin.非负  负值列 {'rzche': 1}｜台账 A4 条目未生效：KE-006（状态=open…）`
        #    🔴 旧指纹 `re.compile("空批")` 会先命中**通过**的 A7 行
        #       `em_margin.台账连续空批 … 均不足连续 2 个交易日` ⇒ 把签字问题报成"数据未补"（假归因）。
        #    指纹只认**负值非空**的形态：通过时 message 是「负值列 无」⇒ 不命中。
        (_KIND_PENDING_SIGN, re.compile(r"负值列\s*\{\s*['\"]"),
         "请老板在 _state\\判据\\已知异常.json 把对应 KE 条目改成 accepted/known"
         "（本域不代签）；若是口径问题则改 A4 非负清单"),
        # ② A7 连续空批**真红**（源侧未发布）才是「数据未补」。指纹必须命中 FAIL 分支独有措辞
        #    `连续空批 N 个交易日`；PASS 分支是「均不足连续 2 个交易日」⇒ 不命中。
        (_KIND_DATA_GAP, re.compile(r"连续空批\s*\d+\s*个交易日"),
         "%PY% scripts\\v2\\落地\\东财落地.py"),
    ],
}
# 「未跑完 / 不是失败」的文本指纹（与 `日更机械.py` 的人读串一致；**只在 rc≠0 时**用来区分
# 「没跑完」与「真失败」—— 与 `日更机械.classify_pending` 同族，但这里只做归因展示，不判 rc）。
_PARTIAL_PAT = re.compile(r"未跑完|PARTIAL|撞上别的写方|database is locked|让路失败")


def classify_red(name: str, rc, text: str) -> dict:
    """给一条红归因：`{kind, evidence, next}`。**文本命中才算**，命中不了 = 未知。"""
    text = text or ""
    if rc == RC_PARTIAL or (rc != 0 and _PARTIAL_PAT.search(text)):
        return {"kind": _KIND_PARTIAL,
                "evidence": "该域报「未跑完/撞锁/让路失败」—— 不是失败，等下一轮续",
                "next": ""}
    rules = _RED_ATTRIBUTION.get(name)
    if rules:
        for kind, rx, nxt in rules:            # 多规则 ⇒ **首命中生效**（顺序即优先级）
            m = rx.search(text)
            if m:
                return {"kind": kind, "evidence": f"台账文本命中指纹 {m.group(0)!r}", "next": nxt}
        kinds = "/".join(dict.fromkeys(r[0] for r in rules))
        return {"kind": "未知",
                "evidence": f"登记为「{kinds}」但台账文本**没命中任何指纹** "
                            f"{[r[1].pattern for r in rules]} ⇒ 判据可能已失效或形态变了，人工复核",
                "next": ""}
    return {"kind": "未知", "evidence": "无归因登记（先复跑该域看 errors 全文）", "next": ""}


def exit_code_of(failed, partial, warned, fail_on_warn: bool = False) -> int:
    """门禁**整体退出码**（纯函数；`--self-test` ⑬ 钉死 —— DEF-20261026-23 ②）。

    | 情形 | rc | 为什么 |
    |:--|:--|:--|
    | 有域失败（或 `--fail-on-warn` 且有 WARN） | **1** | 真失败一律不降级 |
    | 只有「未跑完」(rc=4) | **4** | 不是失败、**也不是成功**（不返回 0） |
    | 全绿 | 0 | — |

    🔴 写死成纯函数的原因：这三个分支以前散在两处（JSON 出口 / 人读出口），
    改一处漏一处就变成"人读说 4、机器读 0"。自检直接断言四个组合。
    """
    if failed or (fail_on_warn and warned):
        return 1
    if partial:
        return RC_PARTIAL
    return 0


# ── 收尾结论落盘（2026-11-12，DEF-20261112-06）────────────────────────────────
# 🔴 为什么：2026-11-12 03:29 那份全量门禁跑完 80 个域，打印收尾表时 stdout 写失败
#    （`日志.py` tee 的 `self._s.write` 抛 `OSError: [Errno 22]`，终端句柄在 69 分钟里失效），
#    `main()` 没兜 ⇒ 整轮以 rc=3 收场 —— **69 分钟的体检结论只存在于 stdout，终端一挂就没了**，
#    而且 rc=3 把"域红"与"工具崩"混成一个，下游按 rc 分档的处置全部失效。
#    修法 = 单 §5-A + §5-C：**先把域级结论落盘、再打人读表**；打印失败改走 `sys.__stderr__`
#    直写一句"结果见 <路径>"，退出码仍按域结果返回 0/1/4（rc=3 只留给"门禁自己真崩了"）。
#    共享件 `日志.py` 的 tee 降级（单 §5-B）**不在这里做**：它是全线共享，要单独立项对拍。
def _summary_dir() -> Path:
    """结论落盘目录：缺省 `_state/门禁`；自检用 `ADATA_GATE_SUMMARY_DIR` 指到临时目录。"""
    env = os.environ.get("ADATA_GATE_SUMMARY_DIR")
    return Path(env) if env else (ROOT / "_state" / "门禁")


# ── 失败域「完整内层 stdout」落盘（2026-11-19，Lead 立项）──────────────────────────
# 🔴 **为什么**：门禁对失败域只在人读表里留**末 15 行**、结论留 160 字、`gate.domain.errors` 留
#    8000 字 —— 而"哪个目标红了"这类信息往往不在末尾。实锤（2026-11-19 11:35）：
#    `判据自检（汇总）` 65 个目标里 1 个红，日志里只剩 envelope 开头那截 ⇒ 看不出是哪个目标
#    ⇒ 每次门禁红都退化成"重跑 8 分钟内层命令去猜"。修法 = **失败域的完整内层 stdout 原样落盘**，
#    人读摘要与 `--json` 各给一条路径。
# 口径（**只加这一条捕获路径**）：不改判据/阈值/域清单/`--affect`/锁/`--dry-run`；
#    落盘失败一律**静默跳过**（日志写不下去不许把域结果变成崩）；只在 `rc != 0` 时写（全绿轮零文件）。
_FAIL_LOGS: dict = {}
#: 复用域里"没有可指的上一次日志"的域名（人读写「复用，无本轮输出」；**不新造空文件**）
_REUSED_NO_LOG: set = set()


def _current_run_id() -> str:
    """本轮 runId（**单一实现**）：结论落盘与失败域日志共用同一个 id。"""
    return str(getattr(_LOG, "run_id", "") or
               (time.strftime("%Y%m%d-%H%M%S") + f"-{os.getpid()}"))


def _domain_slug(name: str) -> str:
    """域名 → 安全文件名（保留中英文/数字/`._-`，其余折成 `_`；截 80 字符）。"""
    s = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff._-]+", "_", str(name or "")).strip("._-")
    return (s or "domain")[:80]


def _persist_domain_log(run_id: str, name: str, text: str) -> "Path | None":
    """把某域**完整**内层 stdout 原子落到 `<结论目录>/<runId>/<域slug>.log`；失败返回 None（绝不抛）。

    🔴 三条口径（Lead 2026-11-19 定）：
      1. **落盘只是诊断增强，不是判据本体** —— 写不进去（磁盘满 / ACL 拒绝 / 目录不可建）
         一律**静默跳过**：返回 `None`、`log_path=None`、人读里就不打那行，**绝不改 rc**；
      2. 只在 `rc != 0` 时调用 ⇒ **全绿轮一个文件都不产生**（不制造"看起来跑过"的噪声）；
      3. 原子写（`.tmp` → `os.replace`）：半截文件不会以正式名出现。
    """
    try:
        d = _summary_dir() / str(run_id)
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"{_domain_slug(name)}.log"
        tmp = p.parent / (p.name + ".tmp")
        tmp.write_text(text, encoding="utf-8", errors="replace")
        os.replace(tmp, p)
        return p
    except Exception:                                     # noqa: BLE001
        return None


def _reuse_log_path(run_id: str, name: str) -> "str | None":
    """复用域（`--reuse-today`）**上一次真跑**的日志路径；拿不到就给 None。

    🔴 口径（Lead 2026-11-19 定）：复用域本轮**没有**内层输出 ⇒ 只能指"它上一次真跑"的那份；
    取不到（上一次也是复用 / 文件被清 / 老版本没有这机制）就返回 `None`，人读写「复用，无本轮输出」。
    **绝不新造空文件**：空文件看起来像"跑过且没输出"，比缺更糟。
    """
    if not run_id:
        return None
    try:
        p = _summary_dir() / str(run_id) / f"{_domain_slug(name)}.log"
        return str(p) if p.is_file() else None
    except Exception:                                     # noqa: BLE001
        return None


def build_summary(rows, failed, partial, warned, *, tier: str, argv, exit_code: int,
                  run_id: str, reuse=None) -> dict:
    """把一轮门禁的**域级结论**做成可落盘的字典（纯函数；落盘后才是"记录"，stdout 只是视图）。"""
    return {
        "schema": 1,
        "run_id": run_id,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "argv": list(argv),
        "tier": tier,
        "exit": int(exit_code),
        "counts": {"domains": len(rows), "failed": len(failed),
                   "partial": len(partial), "warned": len(warned)},
        "domains": [{"name": n, "rc": rc, "seconds": s, "warn": bool(hw), "skip": bool(hs),
                     "conclusion": cd, "why": w}
                    for n, rc, s, w, t, hw, hs, cd in rows],
        "failed": [n for n, _, _ in failed],
        "partial": [n for n, _, _ in partial],
        "warned": list(warned),
        "reused": reuse,
    }


def write_summary(rec: dict) -> Path:
    """原子落盘（`.tmp` → `os.replace`），返回文件路径；失败照常抛（由 `persist_summary` 兜）。"""
    d = _summary_dir()
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{rec['run_id']}.json"
    tmp = p.parent / (p.name + ".tmp")
    tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)
    return p


def _stdout_dead(exc: BaseException, path: "Path | None", err: "str | None") -> None:
    """stdout 写失败时的最后出路：**只写 `sys.__stderr__`**，绝不回头碰已被污染的 stdout。"""
    tail = (f"结论已落盘：{path}" if path is not None
            else f"结论**未能落盘**（{err}）")
    try:
        sys.__stderr__.write(f"[门禁] stdout 写失败（{type(exc).__name__}: {exc}）—— {tail}\n")
        sys.__stderr__.flush()
    except Exception:                                     # noqa: BLE001
        pass


# ══════════════════════════════════════════════════════════════════════════════
# 可观测性：stdout 自检 / abort 记录 / 逐域进度文件 / 心跳（DEF-20261113-02 + DEF-20261130-11）
# ══════════════════════════════════════════════════════════════════════════════
#
# 病灶（13-02，2026-11-13）：包装器（pwsh `Tee-Object` 指到不存在的目录）先退出，门禁变成孤儿
#   继续跑**完整轮全量 61 分钟**，stdout **0 字节**（Windows 管道下块缓冲），外部无法判断它在跑
#   还是挂了；结尾 flush 若抛 OSError，结论还可能一起丢。
# 病灶（30-11，2026-11-30）：全量 47min 时日志停在 `[32/86] ▶ 策略层测试` 不再刷新（实际已进入
#   原始层质检 12min+）⇒ 被判"挂死"终止；且**没有任何分域耗时基线**能回答"该等多久"。
# 口径（**只加可观测性**，一个字不放宽判据）：
#   ① stdout 包一层：写失败 ⇒ `_StdoutDead` ⇒ abort 记录 + rc=3（≤ 30s），不再带死管道跑到底；
#   ② `_state/门禁/<run_id>.progress.json`：每域一行 + 心跳更新时间 —— 外部**看文件就够**；
#   ③ 心跳：域内每 N 秒打一行「仍在跑 + 已用时」（慢域不再被当成挂死）；
#   ④ 全量档落 `<...>/域耗时基线.json`（逐域耗时 + 总耗时 + Top5），慢于基线 2× 的域告警。
# 全部 **fail-soft**：进度/基线写不下去不影响任何 rc（13-02 的教训是"结论必须落盘"，不是"多一个崩点"）。

_PROGRESS_ENV = "ADATA_GATE_PROGRESS"          # "0" ⇒ 关掉逐域进度文件（自检/演练用）
_HEARTBEAT_ENV = "ADATA_GATE_HEARTBEAT_S"      # 心跳间隔（秒），缺省 30
_SLOW_MIN_ENV = "ADATA_GATE_SLOW_MIN_S"        # 慢域告警的最小绝对秒数，缺省 20
_BASELINE_ENV = "ADATA_GATE_BASELINE_FILE"     # 基线文件覆盖（负例用）
#: 已知慢域（**只用于打标签/心跳提示，不参与任何判据**）—— 来源 = `_state/门禁/域耗时基线.json`
#: 的实测（2026-11-30 全量：加密重建对拍 908.8s / 业务层重建 621.6s / 加密域质检 472.8s /
#: 判据自检 413.0s / 原始层质检 352.0s / 数据层质检 321.4s / 策略层测试 260.9s）。
SLOW_DOMAINS = frozenset({
    "加密重建对拍", "业务层重建", "加密域质检", "判据自检（汇总）", "原始层质检",
    "数据层质检 T1~T10", "策略层测试", "落地脚本回归", "财务质检（PIT 事件表）",
    "数据量级合理性（真跑档）",
})


class _StdoutDead(OSError):
    """stdout 对端已不可写（断管/句柄失效）—— 必须收口成 abort，不许静默继续。"""


class _SafeStdout:
    """stdout 代理：任何 `write`/`flush` 的 OSError/ValueError 都转成 `_StdoutDead`。

    包这一层而不是在每个 print 前后 try：门禁有 200+ 处打印，漏一处就回到"带死管道跑 61 分钟"。
    """

    def __init__(self, inner):
        self._inner = inner

    def write(self, s):
        try:
            return self._inner.write(s)
        except (OSError, ValueError) as e:
            raise _StdoutDead(str(e)) from e

    def flush(self):
        try:
            return self._inner.flush()
        except (OSError, ValueError) as e:
            raise _StdoutDead(str(e)) from e

    def __getattr__(self, name):          # isatty/encoding/fileno/reconfigure… 透传
        return getattr(self._inner, name)


def _write_abort(run_id: str, reason: str, phase: str, detail: str, argv: list) -> "Path | None":
    """abort 记录（`_state/门禁/<run_id>.abort.json`）—— 13-02 的"留证据再退出"。"""
    try:
        d = _summary_dir()
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"{run_id}.abort.json"
        rec = {"schema": 1, "run_id": run_id, "pid": os.getpid(),
               "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "phase": phase,
               "reason": reason, "detail": str(detail)[:2000], "argv": list(argv)}
        tmp = p.parent / (p.name + ".tmp")
        tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, p)
        return p
    except Exception:                                     # noqa: BLE001 —— abort 记录本身也不许崩
        return None


def _bootstrap_stdout(run_id: str, argv: list) -> bool:
    """启动即验 stdout：能写 ⇒ True；不能写 ⇒ 写 abort 记录 + False（调用方 rc=3）。

    ⚠️ 只能覆盖"对端**已关闭**"；"对端不读但管道缓冲还收"（Windows 语义）覆盖不了 ——
    那条由**逐域进度文件**兜底（外部看文件，不看 stdout）。
    """
    try:
        sys.stdout.reconfigure(line_buffering=True)       # 每行即刷 ⇒ 断管能立刻暴露
    except Exception:                                     # noqa: BLE001 —— 老/怪 stream 上不支持
        pass
    sys.stdout = _SafeStdout(sys.stdout)                  # 之后所有 print 都受保护
    try:
        sys.stdout.write("")
        sys.stdout.flush()
        return True
    except _StdoutDead as e:
        p = _write_abort(run_id, "stdout_dead", "bootstrap", str(e), argv)
        try:
            sys.__stderr__.write(
                f"[门禁] stdout 不可写（启动自检失败：{e}）—— 已写 abort 记录 {p}"
                f"；本轮不执行任何域，rc=3\n")
            sys.__stderr__.flush()
        except Exception:                                 # noqa: BLE001
            pass
        return False


def _run_guarded(fn=None, *, _write=None, quiet: bool = False) -> int:
    """把「stdout 断管」在**日志记账层之前**收口：写 abort + 一行提示 + rc=3。

    🔴 为什么需要（2026-12-07 复盘实测）：`_LOG.run(main)` 会把任何异常记成
    `未捕获异常` + 全栈 **ERROR**，且**不写 run.finish** ⇒ 12-06 一天 7 条假 ERROR、
    3 条「未收尾」，全是消费方提前关管道（`| Select-Object -First N` / `| head`）导致的。
    断管是**消费方行为**、不是门禁缺陷，必须与真崩点分开记账；**判据一个字不放宽**：
    返回码仍是 3（既不是 0 也不是「跑完」），abort 记录照写。
    """
    _w = _write or _write_abort
    try:
        return (fn or main)()
    except _StdoutDead as e:
        ap = _w(_current_run_id(), "stdout_dead", "runtime", str(e), sys.argv[1:])
        if not quiet:
            try:
                sys.__stderr__.write(
                    f"[门禁] 运行中 stdout 断管（{e}）—— abort 记录 {ap}；rc=3。\n"
                    "        常见原因：消费方提前关闭管道（Windows 上 `| Select-Object -First N`"
                    " / `| head` 会杀写端）⇒ 这个 rc **不是门禁结论**；要结论就别截断输出。\n")
                sys.__stderr__.flush()
            except Exception:                          # noqa: BLE001
                pass
        return 3


def _progress_path(run_id: str) -> "Path | None":
    if os.environ.get(_PROGRESS_ENV) == "0":
        return None
    try:
        d = _summary_dir()
        d.mkdir(parents=True, exist_ok=True)
        return d / f"{run_id}.progress.json"
    except Exception:                                     # noqa: BLE001
        return None


def _progress_write(path, state: dict) -> None:
    """原子写逐域进度（`.tmp` + `os.replace`）；**fail-soft**（写不下去不动 rc）。"""
    if path is None:
        return
    try:
        state["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        tmp = path.parent / (path.name + ".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:                                     # noqa: BLE001
        pass


def _heartbeat_start(i: int, n: int, name: str, started: float, path, state: dict):
    """域内心跳线程：每 N 秒打一行（+刷进度文件）。**只读**；daemon ⇒ 不会拖住进程退出。"""
    import threading

    try:
        interval = float(os.environ.get(_HEARTBEAT_ENV) or 30)
    except ValueError:
        interval = 30.0
    interval = max(5.0, interval)
    stop = threading.Event()

    def _beat():
        while not stop.wait(interval):
            el = time.time() - started
            if state.get("current") is not None:
                state["current"]["elapsed_s"] = round(el, 1)
            _progress_write(path, state)
            try:
                print(f"⏳ [{i}/{n}] 仍在跑「{name}」：已用时 {el:.0f}s"
                      f"（慢域会这样持续刷；域内没输出 ≠ 挂死）", flush=True)
            except _StdoutDead:
                return                                    # 主线程会先撞上同一个死管道并收口

    t = threading.Thread(target=_beat, name="gate-heartbeat", daemon=True)
    t.start()
    return stop


def _baseline_path() -> Path:
    env = os.environ.get(_BASELINE_ENV)
    return Path(env) if env else (_summary_dir() / "域耗时基线.json")


def _load_baseline() -> dict:
    try:
        return json.loads(_baseline_path().read_text(encoding="utf-8"))
    except Exception:                                     # noqa: BLE001 —— 没有基线不是错误
        return {}


def _write_baseline(rows, run_id: str, tier: str, total_s: float) -> "Path | None":
    """全量档落分域耗时基线（30-11 ①）：逐域 + 总耗时 + Top5。非全量档**不覆盖**。"""
    if tier != "full" or len(rows) < 80:
        return None
    try:
        p = _baseline_path()
        rec = {"schema": 1, "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
               "run_id": run_id, "tier": tier, "n_domains": len(rows),
               "total_seconds": round(total_s, 1),
               "domains": [{"name": n, "seconds": float(s), "rc": rc,
                            "slow_tagged": n in SLOW_DOMAINS}
                           for n, rc, s, *_ in rows],
               "top5_slow": [{"name": n, "seconds": float(s)}
                             for n, rc, s, *_ in sorted(rows, key=lambda x: -float(x[2]))[:5]]}
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.parent / (p.name + ".tmp")
        tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, p)
        return p
    except Exception:                                     # noqa: BLE001
        return None


def _slow_vs_baseline(rows, base: dict) -> list:
    """慢于基线 2× 的域（30-11 ④ 的**可判读**形态）—— 纯函数，负例直接喂合成数据。

    只标"本次 ≥2× 历史基线 **且** 绝对秒数 ≥ 阈值"的域：小域噪声（0.5s→1.1s）不算慢。
    """
    try:
        min_s = float(os.environ.get(_SLOW_MIN_ENV) or 20)
    except ValueError:
        min_s = 20.0
    bmap = {d.get("name"): float(d.get("seconds") or 0)
            for d in (base.get("domains") or []) if d.get("name")}
    out = []
    for n, rc, s, *_ in rows:
        b = bmap.get(n)
        s = float(s)
        if b and b > 0 and s >= min_s and s > 2.0 * b:
            out.append({"name": n, "seconds": round(s, 1), "baseline_s": round(b, 1),
                        "ratio": round(s / b, 2)})
    return out


def persist_summary(rows, failed, partial, warned, *, tier, argv, exit_code, reuse=None):
    """落盘 + 台账事件；返回 `(path, err)`。**永不抛**（落盘失败不许把结论变成 rc=3）。"""
    rid = _current_run_id()        # 2026-11-19：抽成 `_current_run_id()`，失败域日志与结论共用同一个 id
    rec = build_summary(rows, failed, partial, warned, tier=tier, argv=argv,
                        exit_code=exit_code, run_id=rid, reuse=reuse)
    path, err = None, None
    try:
        path = write_summary(rec)
    except Exception as e:                                # noqa: BLE001
        err = f"{type(e).__name__}: {e}"
    try:
        _LOG.event("gate.summary", f"结论落盘：{path or '失败'}", quiet=True,
                   path=(str(path) if path else None), err=err,
                   exit=int(exit_code), domains=len(rows))
    except Exception:                                     # noqa: BLE001
        pass
    return path, err


def _print_human_summary(rows, failed, partial, warned, *, fast: bool, fail_on_warn: bool,
                         tier: str) -> None:
    """人读收尾表（**单一视图**；结论已由 `persist_summary` 落盘，这里只负责显示）。"""
    print("=" * 96)
    print(f"{_ljust('域', 24)} {_ljust('退出码', 7)} {_ljust('判读', 9)} {_ljust('耗时', 8)} 结论")
    print("-" * 96)
    for n, rc, s, w, t, hw, hs, cd in rows:
        mark = "✓" if rc == 0 else ("⋯" if rc == RC_PARTIAL else "✗")
        tag = ("WARN" if hw else "") + ("+SKIP" if hs else "")
        print(f"{_ljust(n, 24)} {mark} {_ljust(str(rc), 5)} {_ljust(tag, 9)} "
              f"{_rjust(f'{s:.1f}s', 7)}  {(cd if rc != 0 else t)}")
    print("=" * 96)
    print(f"覆盖：{len(rows)} 个域（档位={tier}）"
          + ("（--fast 已跳过 T1~T10）" if fast else ""))
    if warned:
        print(f"\n⚠️ {len(warned)} 个域报 WARN（rc=0，按契约不算失败）：{', '.join(warned)}")
        print("   —— 判读行含 WARN/SKIP，请逐条看明细；要让它变红加 --fail-on-warn")
    if partial:
        # 2026-10-27（DEF-20261026-23 ②）：**未跑完 ≠ 失败**，但**也不是成功**（不返回 0）。
        print(f"\n⋯ {len(partial)} 个域**未跑完**（rc=4 PARTIAL，不是失败）："
              f"{', '.join(n for n, _, _ in partial)}")
        print("   —— 处置：等下一轮续跑即可；门禁整体返回 **4**（不是 0：没跑完不许报成功）")
    if failed:
        print(f"\n失败 {len(failed)} 个域 —— 输出尾部：")
        for n, rc, out in failed:
            print(f"\n--- {n} (rc={rc}) ---")
            # 2026-11-19（Lead）：**完整内层 stdout 的落盘路径**（上面只是末 15 行，定位要全文）
            _lp = _FAIL_LOGS.get(n)
            if _lp:
                print(f"完整输出：{_lp}")
            elif n in _REUSED_NO_LOG:
                print("复用，无本轮输出")
            print("\n".join(out.splitlines()[-15:]))
        return
    if fail_on_warn and warned:
        print(f"\n--fail-on-warn：{len(warned)} 个域报 WARN ⇒ 判失败")
        return
    if not partial:
        print("全部门禁通过 ✓" + (f"（其中 {len(warned)} 个域 WARN，见上）" if warned else ""))


def emit_summary(rows, failed, partial, warned, *, tier, argv, exit_code, reuse=None,
                 as_json: bool = False, payload: "dict | None" = None,
                 fast: bool = False, fail_on_warn: bool = False) -> int:
    """**先落盘、再打印**；stdout 挂掉也只丢人读视图，不丢结论（DEF-20261112-06）。

    返回退出码 = 域结果（0/1/4）。**只有 `main()` 自己真崩了才是 rc=3** ——
    这条边界是单 §3-3 的核心：体检发现红（1）／体检没跑完（4）／工具崩了（3）不许混。
    """
    path, err = persist_summary(rows, failed, partial, warned, tier=tier, argv=argv,
                                exit_code=exit_code, reuse=reuse)
    try:
        if as_json:
            print(json.dumps(payload or {}, ensure_ascii=False))
        else:
            _print_human_summary(rows, failed, partial, warned,
                                 fast=fast, fail_on_warn=fail_on_warn, tier=tier)
    except OSError as e:
        _stdout_dead(e, path, err)
    return int(exit_code)


# ── 单例锁：同一时刻只允许一个门禁在跑（2026-10-30，B0）──────────────────────────
# 🔴 **为什么**（老板 2026-10-30 报的现场）：他同时开了 **3 个并行开发会话**，每个开发完都跑
#   一次 `门禁.py --fast` ⇒ 实测 **3 组进程同时存在**，各自把 91/92 个域算一遍（原始层质检被
#   算 2 遍、加密质检 1 遍；三者 p50 270~350s），CPU 顶 100%、可用内存掉到 19GB，而且三份在
#   抢同一批 lake 读与同一批文件 I/O ⇒ **每个都变慢**。三组的父 shell 都已退出（孤儿）——
#   没人等结果，纯白烧。
#
# 口径（**不放宽任何判据**：锁只决定"这一轮跑不跑"，不改任何域的命令、rc 与判据）：
#   · 拿到锁 ⇒ 照常跑已选域；
#   · 已有**活着的**持有者 ⇒ 本轮**不执行**，返回 **rc=4（PARTIAL 家族：非失败、非成功）**，
#     打印持有者 pid/argv/已跑时长 + 三条处置；**绝不返回 0**（没跑报绿是本仓最忌讳的假绿）；
#   · 持有者已死（强杀/断电留下的陈旧锁）⇒ **自动清理并接管**（2026-10-30 当天刚强杀过 3 组，
#     这类残留必然出现，不许要求人工删文件）。
#
# 用 atexit 释放而不是 try/finally 包住整个 main：main 有 6 个 return 出口，包起来要整体缩进
# （改坏风险高）；atexit 在 return / sys.exit / 未捕获异常下都会执行。
#: 锁根覆盖（**只给自检/演练**，缺省 = 生产路径 —— 不设时行为逐字不变）。
#: 为什么需要：并发语义要在"生产锁被别人占着"时也能演练；
#: 与 `ADATA_GATE_SUMMARY_DIR`（结论落盘目录）同款约定。
_LOCK_DIR = Path(os.environ.get("ADATA_GATE_LOCK_DIR") or (ROOT / "_state"))
_LOCK = _LOCK_DIR / "门禁.lock"

# ── `--wait-lock S`：被占时最多等 S 秒（2026-11-08，DEF 现场：夜间 b4 被挡 ⇒ 整晚门禁等于没跑）
# 🔴 **为什么加**（老板 2026-11-08 05:4x 实测）：`rawbackfill` 的 `b4`（全项目门禁）在 03:30 起跑，
#    03:3x 恰有别的会话在跑 `门禁.py --affect`（03:39 一次、03:5x 一次、还有一次持锁 4 分钟以上）
#    ⇒ b4 **0.3 秒**返回 rc=4「未执行任何域」。而 rc=4 在夜间编排里被记成 `state=fail`、
#    `failed=['b1','b4']` ⇒ **读的人以为"门禁跑过且红了"**，实际那晚 77 个域**一个都没跑**。
#    rc=4 的语义本来是"没跑，也不是失败"（不返回 0，不冒充绿），问题在**没人等它**。
#
# 口径（**不改变单写者语义、不放宽任何判据**）：
#   · 等待期间**不持锁、不跑任何域** ⇒ 任何时刻仍只有一个门禁在跑域（B0 的互斥原样保留）；
#   · 退避计划 60 / 120 / 240 / 480 / 900s（累计到预算为止），总等待 ≤ `LOCK_WAIT_MAX_S`；
#     超上限一律**截断**（不许 `--wait-lock 99999` 把一架门禁挂一整天）；
#   · 等不到 ⇒ **行为与今天逐字相同**：rc=4（未执行，非失败）+ 打印持有者；只多一句"等锁超时"；
#   · 缺省 `--wait-lock 0` = **完全旧行为**（立即 rc=4），无人值守/手工调用都不受影响。
# 🔴 2026-11-12（老板拍板 B：**只做"门禁让路"，不许绕质检阻断**；Lead 转述）：
#   原上限 480s 不够 —— 现场 `机械_rawbackfill_20261112-033003.json` 里 b4 等 420s 仍撞着
#   02:10 那轮全量门禁（已跑 61 分钟）⇒ `skipped_locked`、整晚 0 域。把上限抬到 **1800s**，
#   让 b4 在"数据/别的门禁还在跑"时**等着**而不是放弃。
#   ⚠️ 这只是**等待上限**（时间），不是判据：等不到仍 rc=4、绝不返回 0；等待期间仍不持锁、
#   不跑任何域（单写者语义不变）。谁把 `--wait-lock` 拿去当"跑完"（返回 0）⇒ 自检 ④e~④k 红。
# 🔴 2026-11-30（DEF-20261112-05 收尾）：上限与 `日更机械.py::GATE_LOCK_WAIT_S` **对齐到 4800s**。
#   现场：机械侧 b4 自 11-12 起按 4800s 传 `--wait-lock`，但本常量仍是 1800 ⇒
#   `lock_wait_plan` 把 4800 **静默截断成 1800**，台账外看不出 b4 只等了一半预算（归因字段也对不上）。
#   计划补 1200/1800 两档（60+120+240+480+900+1200+1800 = 4800），仍是有界等待、不持锁、不跑域。
LOCK_WAIT_PLAN = (60.0, 120.0, 240.0, 480.0, 900.0, 1200.0, 1800.0)
LOCK_WAIT_MAX_S = 4800.0         # 80 分钟（2026-11-30 由 1800 抬到 4800，与 b4 预算对齐）
#: 等待计划的**缩短倍率**（自检/演练用；**只许 < 1**，>1 一律按 1 —— 没人能把门禁挂得更久）
LOCK_WAIT_SCALE_ENV = "ADATA_GATE_LOCK_WAIT_SCALE"

#: 探测型调用的 token（CLI体检 拿它们逐脚本探活）—— 这类调用**不写台账、不 tee**
#: （2026-10-24~30 实测 301 次落进 logs，占全部 run 的 31%，把 gate.domain 稀释成噪声）。
_PROBE_TOKENS = ("--help", "-h", "--bogus-flag-cli-check")


# ── 域分档（B1，2026-10-30）：决定"某一档跑哪些域" ────────────────────────────────
# 五类语义（**每类都对应一个真实问题，不是按目录分的**）：
#   struct   结构/静态/契约判据 —— 秒级、判"仓库自身合规"；改文档/技能/预设只需它（`--sec`）
#   code     代码/实现/构建     —— 判"我改的东西有没有坏"；`--dev` 与 `--affect` 的主战场
#   data     生产数据现状        —— **随时间漂移、与代码改动无因果**；只在全量档跑
#   external 资源/容器/计划任务  —— 依赖机器与外部服务，按时间/按需，不在开发档
#   meta     判据自检与元判据    —— 判"判据自己还对不对"；慢的（门禁可信度/自检汇总）不进 `--sec`
#
# 🔴 **每个 GATES 域名必须在这里有值**（`check_carriers` 的 I5 判据：缺一或值非法 ⇒ 整体 rc=1）。
#    不加"名字规则猜"是因为猜错了没人发现 —— 显式表 + 覆盖判据才能保证新增域必须被分类。
DOMAIN_CLASS: dict[str, str] = {
    # ── struct（28）
    "策略死参数": "struct", "技能体检": "struct", "预设域": "struct", "缺陷单域": "struct", "工作区归档域": "struct",
    "lake 视图路径": "struct", "未定义名检查": "struct", "模块级引用顺序（含自检）": "struct", "制品新鲜度": "struct",
    "原始层接入": "struct", "原始层开关一致性": "struct", "必驻层": "struct", "注册表同构": "struct", "挂载硬编码收敛": "struct",
    "跨盘一致性": "struct", "共享层边界": "struct", "跨域写登记": "struct", "架构边界": "struct", "CLI 注册表": "struct",
    "CLI 统一入口": "struct", "仓根洁净度": "struct", "文本完整性": "struct", "自检覆盖": "struct", "反模式扫描": "struct",
    # 2026-11-18：结构棘轮（扫 scripts/v2 + apps 的文件树，0.4s）⇒ struct 档，进 --sec/--dev。
    "分层体检": "struct",
    "台账体检": "struct", "陷阱台账": "struct", "lake 元数据体检": "struct",
    # 🔴 2026-11-10（加密域重构 B0b）：文档断言 = 纯 grep + 1 次子进程（实测 <0.2s）⇒ struct。
    #    它判的是**文档内容过期**（`文本完整性` 只判编码/控制字符/行尾族，判不到内容）。
    "加密文档断言": "struct",
    # 2026-11-08：会话异常（零回应）。实测 0.7s ⇒ struct；它判的是"每天都会发生"的形态
    # （会话出口失明），只在交付前全量看不够 ⇒ 进 --sec/--dev 档。
    "会话异常": "struct",
    # ── code（18）
    "加密取数回归": "code", "落地脚本回归": "code", "因子组合层": "code", "策略层测试": "code", "策略契约": "code", "实盘测试（快档）": "code",
    "加密实盘测试（快档）": "code", "加密容器健康（live_core）": "code", "Rust 四环 test": "code", "Rust lint 门 clippy": "code",
    "Rust 格式门 fmt": "code", "契约兼容性": "code", "知识库检索域": "code", "因子域": "code", "落地前门禁": "code",
    "因子统计": "code", "因子诊断": "code", "CLI 契约": "code",
    # 🔴 2026-10-30 新增（第 76 域）：`日更机械 --self-test` 此前**没有任何域在跑**（判据腐烂）。
    #    实测 38s ⇒ code 档（不进 struct 快档）。
    "日更编排（自检）": "code",
    # 🔴 2026-11-10（加密域重构 B0）：口径世代 = 全量扫 1,977 份 metrics.json（613MB / ≈10s）
    #    ⇒ code 档（`--dev`/`--affect` 跑，不进 `--sec` 的秒级档）。**不许改成抽样**换速度。
    "加密口径代数": "code",
    # 🔴 2026-11-12 新增：**客户端插件形态** —— 它**真执行** JS bundle（逐包隔离跑入口 + 组真实
    #    boot graph 再 import），属"跑代码"语义 ⇒ code 档：`--dev`/`--affect`/`--only` 覆盖，
    #    `--sec`（改文档/技能/预设的秒级档）不跑。不进 struct 的理由：它判"实现产物的形态"，
    #    不判"仓库自身合不合规"；而 0.6s 的代价对 `--dev` 无感（不设"code 档要慢"的暗示，
    #    只因语义归位 —— 若哪天它涨到 8s 级，档位不变、仍属 code）。
    "客户端插件形态": "code",
    # 🔴 2026-11-14 新增（第 83 域）：**看板指标库** —— 它**真跑两个 Node 工具**（构建校验 +
    #    指标实现自检），并在临时副本上自证 3 红 1 绿 ⇒ 与「客户端插件形态」同语义，归 code。
    #    实测 ~1.6s（含自证），`--dev`/`--affect`/`--only` 覆盖，`--sec` 不跑。
    "看板指标库": "code",
    # 🔴 2026-11-18 新增（第 84 域）：**研究工场域** —— 静态判据 + 一次 `cli.py --help` 子进程，
    #    实测 ~1s；判的是"实现产物的形态与契约"（Runner 契约 / 场景口径 / 资产清单），
    #    与「客户端插件形态」「看板指标库」同语义 ⇒ code 档（`--dev`/`--affect`/`--only` 覆盖）。
    "研究工场域": "code",
    # 🔴 2026-11-22 新增（第 86 域）：**策略库布局** —— 纯静态（扫目录 + 读 spec + 校验 sha，
    #    26 个正式版约 1s）⇒ struct 档：`--sec`/`--dev`/`--affect` 都跑。
    #    它判"仓库里的策略库结构合不合规"，与「策略死参数」同语义（结构棘轮），不是"跑策略"。
    "策略库布局": "struct",
    # ── data（21）
    "数据层质检 T1~T10": "data", "待处理日全集": "data", "池库体检": "data", "加密域质检": "data", "加密重建对拍": "data",
    "加密事实层": "data",
    # 2026-11-10：判**数据层账本的新鲜度**（读 parquet + json，秒级）⇒ data 类：
    # `--full` / `--affect` / `--only` 都跑；`--sec`/`--dev` 不跑（它不判代码/结构）。
    "加密账本新鲜度": "data", "公告域质检": "data", "研报域质检": "data", "期货域质检": "data", "日志域质检": "data", "数据层健康检查": "data",
    # 🔴 2026-12-06（DEF-20261205-01 阶段 A）：TradFi 永续独立成域（第 10 个在役 lake）。
    #    判据只读 `ducklake_tradfi` + `ducklake_crypto_v2`（ro=True）、实测 0.4s ⇒ data 档：
    #    `--full/--affect/--only` 跑，`--sec/--dev` 不跑（它不判代码/结构）。
    "TradFi 域质检": "data",
    "财务质检（PIT 事件表）": "data", "ETF 域质检": "data", "内容指纹": "data", "知识库域": "data", "东财域质检": "data",
    "原始层质检": "data", "数据量级合理性（真跑档）": "data", "复盘域": "data", "业务层重建": "data", "财务可重建性": "data",
    # 2026-11-12：数据水位是**生产数据现状**判据（查库，与代码改动无因果）⇒ data；
    # 8s 级、不拖 `--sec/--dev`，只在 `--full/--affect/--only` 跑。
    "数据水位（九域）": "data",
    # 🔴 2026-12-20（DEF-20261220-01）：调度引擎存活 = 生产运行现状（随时间漂移、与代码改动无因果）
    #    ⇒ data 档：`--full/--affect/--only` 跑；10:00 轮首屏直接调同一脚本（不依赖门禁）。~0.1s。
    "调度引擎存活": "data",
    # ── external（5）
    "内存红线（占用 ≤85%）": "external", "日更载体": "external", "备份域": "external", "实盘容器": "external",
    "磁盘水位": "external",
    # 🔴 2026-11-07 从 `external` **挪进 `code`**（变严）：`--dev` 档只含 struct+code，
    #    放在 external ⇒ **开发收尾永远看不到僵尸进程**。实证代价：2026-11-06 一个僵尸
    #    `grep` 活了 **7.6 小时**没人发现，就是因为夜间轮次跑的是 `--dev`。
    #    成本实测 3s（`孤儿进程.py --json`）⇒ 放 code 档不拖慢收尾。
    #    判据 = `--self-test`「⑤e `--dev` 档必须包含孤儿进程」。
    "孤儿进程": "code",
    # ── meta（3）
    "因子域交付档": "meta", "门禁可信度": "meta", "判据自检（汇总）": "meta"
}

#: 合法分档（`_validate_classes` 用；**新增档位必须同时改分档选择器与文档**）
CLASSES = ("struct", "code", "data", "external", "meta")

#: 各档的"跑什么"（**唯一真相**：`--sec` / `--dev` / 全量 都从这里派生）
CLASS_SETS = {
    "sec": ("struct",),                    # 改文档/技能/预设：秒级
    "dev": ("struct", "code"),             # 开发收尾：判"我改的有没有坏"
    "full": CLASSES,                       # 交付档：全部（含 data/external/meta）
}


# ── 入口档位（2026-11-03 老板令：「改到哪个就跑哪个」，无旗标**不再默认全量**）───────────
# 老板原话（2026-11-03）：「把全量门禁给我拆了，或者把它的流程藏深一点。以后想跑全量门禁时，
#   先给一个警告，询问是否确定要跑全量门禁。正常情况下工作流想要跑门禁，就得给我改到哪个，
#   就跑哪个门禁。莫名其妙的跑全量门禁，浪费性能，浪费时间。」
#
# 旧口径（2026-10-30 B1 分档之后仍留着）：**无旗标 = 全量 76 域 / ~33 分钟** ⇒ 随手一条
#   `门禁.py` 就把全仓算一遍（实测 7 天 61 次真跑里绝大多数与本次改动无因果关系）。
# 新口径（**只改入口与摩擦，一个域的判据、一个档的域集都不许变**）：
#   · 无档位 ⇒ 拒绝（rc=2）+ 中文警告 + 正确用法；**不启动任何域**；
#   · 全量 ⇒ 必须 `--full`，且要确认凭据（`--yes` 或 tty 交互）；**非 tty 无 --yes ⇒ fail-closed**；
#   · `--affect` / `--sec` / `--dev` / `--only` 语义与域集不变（域数一律现算，不写死）。
#   · 逃生阀 `ADATA_GATE_ALLOW_FULL=1`：只在「`--full`/`--yes` 入口本身坏了」时用来跑全量
#     （判据/域集不变，仍然显式）；平时不许用，也不许写进任何自动化。
def _class_of(name: str) -> str:
    """域名 → 分档；未登记返回 `"unknown"`（由 I5 判红，不静默当成某一类）。"""
    return DOMAIN_CLASS.get(name, "unknown")


def resolve_tier(*, sec: bool = False, dev: bool = False, full: bool = False,
                 affect=None, only=None) -> 'tuple[str | None, str]':
    """入口 → `(档位, 错误说明)`；错误非空 ⇒ bad_args（rc=2）。**纯函数，自检直接喂 argv 形态。**

    🔴 这条函数就是「无旗标不再默认全量」的唯一实现点（自检 ⑨ 钉住它）：
    旧实现把「没有档位」当成「全量」（`_kinds = None` ⇒ 一个域都不筛），现在**必须报错**。
    """
    groups = [g for g in (affect or ()) if g]
    if sec and dev:
        return None, "--sec 与 --dev 互斥（--sec = 结构档；--dev = 结构+代码档）"
    if groups and (sec or dev or full):
        return None, "--affect 与 --sec/--dev/--full 互斥（--affect 自己就决定了跑哪些域）"
    if full and (sec or dev):
        return None, "--full 与 --sec/--dev 互斥（--full = 全部域；要窄档请只给一个）"
    if groups:
        return "affect", ""
    if sec:
        return "sec", ""
    if dev:
        return "dev", ""
    if full:
        return "full", ""
    if only is not None and str(only).strip():
        return "only", ""
    return None, "没给档位"


def flatten_affect(groups) -> 'list[str]':
    r"""`--affect a b c` 与 `--affect a --affect b` 都压成一条列表（2026-11-03 修）。

    🔴 修的现场（前几单队友实测）：旧写法 `nargs="+"` 下**重复给 `--affect` 只保留最后一组** ——
    `--affect A --affect B` 打印「影响面：1 条路径」，A 的改动被静默漏跑。
    修法 = `action="append"` + 本函数压平（两种写法都支持，自检 ⑩ 钉住）。
    """
    out: list[str] = []
    for g in groups or ():
        for x in (g if isinstance(g, (list, tuple)) else [g]):
            out.append(str(x))
    return out


def affect_path_errors(paths) -> 'list[str]':
    """`--affect` 的路径必须**非空且真实存在** —— 否则 fail-closed（2026-11-03）。

    为什么不许放行：不存在的路径既可能是拼错（影响面算错却照样"绿"），
    也可能被当成「没有影响」直接放行 —— 两种都是假绿。已删除/未跟踪的文件请显式 `--only`。
    """
    errs: list[str] = []
    for p in paths:
        s = str(p or "").strip()
        if not s:
            errs.append("（空路径）")
            continue
        ap = Path(s)
        if not ap.is_absolute():
            # 🔴 2026-12-02（worktree 双根缺口，Magic 实测报单）：相对路径**同时认**
            #   `CODE_ROOT`（跑哪份代码）与 `ROOT`（台账/数据在哪）——
            #   · 车道里**新加**的文件只在 CODE_ROOT；
            #   · 主仓里**老**的文件只在 ROOT（worktree 可能没检出/在后面）。
            #   只认其中一个 ⇒ 另一边一律判「不存在」⇒ 那个车道的每一条改动都验不了
            #   （现场：传相对路径报不存在、传工作树绝对路径报"没有任何域登记输入面"）。
            cand = [CODE_ROOT / s] + ([ROOT / s] if ROOT != CODE_ROOT else [])
            if not any(c.exists() for c in cand):
                errs.append(f"{s}（不存在：CODE_ROOT 与 ROOT 都找不到）")
            continue
        if not ap.exists():
            errs.append(f"{s}（不存在）")
    return errs


def confirm_full(yes: bool, ask=None, tty=None) -> 'tuple[bool, str]':
    """全量档的确认凭据 → `(通过?, 凭据说明)`。**非 tty 且没有 --yes ⇒ 拒绝**（fail-closed）。

    "问不出来就当同意"是本仓最忌讳的形态（无人值守脚本会静默跑全量）——
    所以 tty 判定用 stdin **与** stdout 同时为 tty，且输入必须明确是 yes。
    `tty` 形参只给自检用（显式注入，免得自检在交互终端里真去 `input()` 挂住）。
    """
    if yes or os.environ.get("ADATA_GATE_ALLOW_FULL") == "1":
        return True, ("--yes" if yes else "ADATA_GATE_ALLOW_FULL=1（逃生阀）")
    if tty is None:
        try:
            tty = bool(sys.stdin.isatty()) and bool(sys.stdout.isatty())
        except Exception:                               # noqa: BLE001
            tty = False
    if not tty:
        return False, "非 tty（问不出来）且没给 --yes"
    _ask = ask or input
    try:
        ans = _ask(f"⚠️ 即将跑**全量**门禁（全部 {len(GATES)} 个域）。确定要跑？输入 yes 继续：")
    except (EOFError, KeyboardInterrupt):
        return False, "交互确认被中断/无输入"
    if str(ans).strip().lower() in ("yes", "y", "是"):
        return True, "tty 交互确认"
    return False, f"tty 交互确认被拒（输入 {str(ans).strip()[:20]!r}）"


def _domains_by_class(kinds) -> 'list[str]':
    """给定档位（如 `("struct",)`）→ 该档要跑的域名集合（按 GATES 顺序）。"""
    want = set(kinds)
    return [g[0] for g in GATES if _class_of(g[0]) in want]


def pick_argv(gate, light_tier: bool, full_tier: bool = False) -> 'list[str]':
    """→ 该域本轮实际执行的 argv（B3b，2026-10-30）。

    规则（两条，互不替代）：
      · **只有非全量档**（`--sec/--dev/--affect`）且该域声明了第 6 项（轻档命令）才用轻档；
        **全量/交付档一律用完整命令**（交付档覆盖不减是硬要求）。
      · 🆕 2026-11-10（Lead 拍板④）：第 7 项 = **全量档追加参数**（只加不减、永不替换），
        **只在 `tier == "full"` 时**拼到末尾（`full_tier` 显式传，**不从 `light_tier` 反推** ——
        `--only` 也是"非轻档"，但老板的原话是"**只在 --full 档跑**"，故 `--only` 不加）。用途 = 某域有一条「只在交付档值得跑」的重判据
        （如「加密域质检」的 `--full` = C15 硬档 + C15b，实测 +5 分钟）—— 用第 7 项表达，
        别另开第三条路（那会让「什么时候跑什么」变成两处真相）。
    抽成纯函数是为了自检能直接喂多种组合（这条逻辑改错会让交付档悄悄少判据）。
    """
    full = list(gate[1])
    quick = list(gate[5]) if len(gate) >= 6 and gate[5] else None
    extra = list(gate[6]) if len(gate) >= 7 and gate[6] else None
    if full_tier and extra:
        full = full + extra
    return quick if (light_tier and quick) else full


#: 🔴 **共享层文件**（B1）：改了其中任何一个 ⇒ `--affect` 判定"全部域"。
#: 理由是判据口径都建立在这些模块上（路径/挂载/日志/原样字节/交易日历/内存守卫/公共库），
#: **宁可全跑，不许少跑**。与 `共享层边界.py::SHARED` 同源（那边是模块名，这里是相对路径）。
SHARED_FILES = (
    "scripts/v2/路径.py", "scripts/v2/lakedb.py", "scripts/v2/日志.py",
    "scripts/v2/原始层.py", "scripts/v2/原始层规则.py", "scripts/v2/交易日历.py",
    "scripts/v2/内存守卫.py", "scripts/v2/_cli.py", "scripts/v2/_原始层助手.py",
    "scripts/v2/质检/_common.py",
)

#: 显式输入面（B1）：**只给"载体推不出来"的域填**。
#: 语义 = 这些路径（或前缀）变了 ⇒ 该域可能受影响（`--affect` 的 R3）。
#: 未列出的域 = 只受自己的载体脚本影响（R2 已覆盖）。
#: ⚠️ 新增数据链路脚本时**必须**在对应域的 inputs 里登记，否则 `--affect` 会把它判成
#:    "未登记路径"rc=4 —— 那是**故意的**（fail-closed），不是缺陷。
# 三层路径单一来源（`scripts/v2/路径.py`）：DOMAIN_INPUTS 里的库/事实层路径**必须**由它拼，
# **不许写盘符字面量**（判据 = 门禁「跨盘一致性」D1 棘轮；2026-10-30 第一版就因此判红）。
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from 路径 import FACT_ROOT as _FACT_ROOT, RAW_ROOT as _RAW_ROOT  # noqa: E402

# 🔴 DEF-20261110-37（2026-12-02 收口）：`--json` 出口**只走**共享层 `_cli.emit_envelope` —— 本文件
#    原有 3 个作用域自拼 envelope（`main()` 9 处 + `_print_status` 1 处 + `_print_plan` 1 处），
#    D3「JSON envelope」计 3 份；收敛后 0 份（判据一个字没改）。模块级直接引用、不留包装函数。
from _cli import emit_envelope as _emit_env      # noqa: E402
try:                                                            # 进程树收尾（2026-11-19 孤儿事故）
    import 进程树 as _进程树                                     # noqa: E402
except Exception:                                               # noqa: BLE001
    _进程树 = None                  # 缺件不阻断门禁：退化成旧行为（只杀直接子进程）

_F = _FACT_ROOT.as_posix()      # 事实层根（D:/A-data/fact）
_D = _RAW_ROOT.as_posix()       # 原始层根（D:/A-data/raw）
_E = ROOT.as_posix()            # 仓根（E:/A-data）

DOMAIN_INPUTS: dict = {
    # ── code：源码树 / 契约文档
    # 🔴 2026-10-30：`日更机械.py` 此前**没有任何域登记输入面** ⇒ 改编排器（改 phase / 改步 /
    #    改窗口 / 改预算）不触发任何判据，`--affect` 直接 rc=4 拒绝。
    # 🔴 2026-11-17（本次修，判据**变严**）：**`元数据/交易日历.csv` 此前没有任何域登记输入面** ——
    #    改完日历跑 `--affect 元数据/交易日历.csv` 直接 rc=4 `没有任何域登记输入面（fail-closed，不猜）`
    #    （实测原文）。可日历是**下游判据的外部锚**：`交易日历.DEFAULT_PATH` 就指向它，
    #    下面这些域的载体脚本**真的读它**（2026-11-17 逐个 grep 实测，不是推的）：
    #      · 数据层健康检查（`健康检查.py:141` `from 交易日历 import DEFAULT_PATH as CALENDAR`）
    #      · 数据水位（九域）、原始层质检、期货域质检、东财域质检、ETF 域质检
    #      · 日更编排（自检）/日更载体（`日更机械.py` 用日历算待跑日）
    #    ⚠️ 登记输入面 **只让这些域在改日历后被跑到**，不改任何判据逻辑、不放宽任何阈值
    #    （与 2026-11-05 仪表台/跨域 ledger 那两笔同形）。
    "日更编排（自检）": ["scripts/v2/日更机械.py", "元数据/交易日历.csv"],
    # 🔴 2026-12-20（DEF-20261220-01）：**调度引擎存活**域没有"载体推得出"的输入面 ——
    #    判据脚本自身 + data-daily 插件（引擎代码 tasks.json）+ 10:00 轮任务书（首屏调本判据）。
    #    不登记 ⇒ 改引擎/任务书后 `--affect` 不会跑到本域（fail-closed 或静默不验）。
    "调度引擎存活": ["scripts/v2/质检/调度引擎存活.py", "apps/dsh_data_daily",
                 ".agents/prompts/每日运维_1000.md"],
    # 🔴 2026-10-30：夜间任务搬回 DSH schedule 后，**口径正本落 `.agents/prompts/*.md`**，
    #    判据（日更自动化体检 ④c/④d）读它、`schedule.json` 只是载体 ⇒ 这两类输入必须能触发本域，
    #    否则"改了任务书/判据却不跑该域 = 静默不验"（实测：--affect 对它们直接 rc=4 拒绝）。
    "日更载体": ["scripts/v2/日更机械.py", "scripts/v2/质检/日更自动化体检.py", ".agents/prompts",
              # 🔴 2026-11-04：`.agents/docs/日更编排.md` 是本域的**口径正本**（任务登记表 §2.1 被 ⑪ 直接解析，
              #    ④c/④d/④e/④f 的判据说明也写在它里面），此前没登记输入面 ⇒ 改它之后
              #    `--affect .agents/docs/日更编排.md` 直接 fail-closed（rc=4），只能靠人记得手跑 `--only`。
              #    （实测：2026-11-04 幕僚化改造，改完任务书 + 该文档后 `--affect` 被拒。）
              ".agents/docs/日更编排.md",
              # 🔴 2026-11-17：日历是「日更机械算待跑日」的外部锚（`日更机械.py:1271` 真读
              #    `交易日历.…`，`DEFAULT_PATH` = 该 CSV）⇒ 改日历必须能触发本域。
              "元数据/交易日历.csv"],
    # 🔴 2026-10-30：**技能库是「技能体检」的输入面**，载体（技能体检.py）推不出来 ⇒
    #    改技能后 `--affect .agents/skills/xxx/SKILL.md` 此前直接 rc=4（未登记），只能改用 `--sec`。
    #    登记后：改任何技能 ⇒ 命中「技能体检」域（外加 `--sec` 里的文本完整性/必驻层等仍要自己跑）。
    "技能体检": [".agents/skills"],
    # 🔴 2026-11-18（新增域）：**研究工场域** —— 资产在 `apps\research_lab\`，口径正本在
    #    `.agents\docs\研究工场.md`，判据脚本是 `质检\研究工场体检.py`。
    #    不登记会怎样（实测原文）：`--affect .agents/docs/研究工场.md` ⇒
    #    `1 条改动路径没有任何域登记输入面（fail-closed，不猜）` rc=4 ⇒ 资产化当晚就被挡住一次。
    #    登记的是**输入面**：改资产代码 / 改正本 / 改判据脚本本身 ⇒ 三个都必须能触发本域
    #    （改判据脚本尤其重要：它自己坏了没人验，就是"判据腐烂"的标准形态）。
    "研究工场域": ["apps/research_lab", ".agents/docs/研究工场.md",
                "scripts/v2/质检/研究工场体检.py", ".agents/skills/research-lab"],
    # 🔴 2026-11-22（新增域）：**策略库布局** —— 判据扫 `apps/strategy/examples`（家族目录 + 声明），
    #    规则实现在 `apps/strategy/layout.py`，口径正本在 `.agents/docs/策略研发方法论.md` §9。
    #    登记输入面（不登记会让改策略库后 `--affect` 直接 rc=4 fail-closed）：
    #      · 改任何策略文件 / 声明 / 家族目录 ⇒ 本域必须重跑（它是唯一看布局的判据）；
    #      · 改 `layout.py`（规则本体）⇒ 更要跑（判据自己坏了没人验 = 判据腐烂）；
    #      · 改正本文档 / 技能 ⇒ 文档与判据容易漂（本次就发现 strategy-dev 仍称独立仓）。
    "策略库布局": ["apps/strategy/examples", "apps/strategy/layout.py",
                "scripts/v2/质检/策略库布局.py", ".agents/docs/策略研发方法论.md",
                ".agents/skills/strategy-dev"],
    # 🔴 2026-11-18（新增域）：**分层体检** 判的是**整棵 `scripts/v2` 的结构**（新增 py 是否登记、
    #    中文宽度写法是否增长、人读分支是否另算数据…）⇒ 任何 `scripts/v2/**` 改动都可能让它红。
    #    不登记会怎样：改 `scripts/v2/质检/新判据.py` 后 `--affect` 只跑该文件自身登记的域，
    #    本域不跑 ⇒ "刚加的文件没人拦"正是本域存在的理由（fail-open）。故登记整棵 `scripts/v2`。
    #    ⚠️ 变严（多跑一个 0.4s 静态域），不放宽任何判据。索引/基线也是它的输入面。
    "分层体检": ["scripts/v2", "scripts/v2/质检/README.md",
              "scripts/v2/质检/分层体检基线.json"],
    # 🔴 2026-11-05（P1-3，老板批准「你自己提的那笔账」）：**仪表台插件此前没有任何域登记输入面** ——
    #    `apps/dsh_adata_console/**`（DSH 仪表台的 Host/Client 两个包）与
    #    `报告/仪表台/**`（画布：自定义图表/报告的投递目录）改完后 `--affect` 直接 fail-closed（rc=4）。
    #    为什么该命中这两个域（**只登记输入面，不改任何判据逻辑**）：
    #      · 「文本完整性」：它扫全仓文本（SCAN_EXT 含 `.js/.json/.md`），`报告` 下按 `DIR_EXT_LIMIT`
    #        只扫 `.md` —— 仪表台的 `client.js`/`engine.js`/`package.json`/README 与画布契约 md
    #        本来就在它的扫描面里 ⇒ 改了必须重跑（否则"改了没人验编码/控制字符/行尾族"）。
    #      · 「仓根洁净度」：`EXTRA_SCAN = ("scripts/v2/质检", "apps")` 会扫 `apps` **一层**目录名，
    #        `apps/dsh_adata_console` 正在其中 ⇒ 该插件目录里若落 `tmp*/_adata_*` 这类瞬时产物家族，
    #        正是这个域要抓的（判据 R1）。
    #    ⚠️ 这是**变严**（多跑两个秒级静态域），不放宽任何判据；也不新增域（新增判据要另开单）。
    # 🔴 2026-11-05（REQ-20261105-24）：两份**跨域 ledger 类 md** 此前没有输入面 ⇒ `--affect` 改它们
    #    直接 fail-closed（rc=4，"没有任何域登记输入面"）。它们不归任何单一判据，但**「文本完整性」
    #    真的逐字扫它们**（`SCAN_EXT` 含 `.md`：编码 / 控制字符 / 行尾族三件事）⇒ 登记到本域，
    #    与上面仪表台「只登记输入面、不改判据」同形。⚠️ 变严（多跑一个秒级静态域）。
    #    · `history/域演进与审查记录.md` = 各域历次审查/结论数字的**总 ledger**（改它必须验文本完整性；
    #      它没有判据语义，所以不该塞进任何一个判据域去假装"复核过了"）。
    #      2026-11-23 文档重构：整份移入 `.agents/docs/history/`（历史档），输入面随迁、判据不变。
    #    · `加密域数据源与完整性.md` = 加密域源协议 + **§29 策略侧定仓口径** 的正本 ⇒ 另见 `策略契约` 行。
    "文本完整性": ["apps/dsh_adata_console", "报告/仪表台",
                ".agents/docs/history/域演进与审查记录.md", ".agents/docs/加密域数据源与完整性.md",
                # 🔴 2026-11-14（看板 v1.2.0 收尾）：**总纲 / 高频任务配方**此前没有输入面 ⇒
                #    `--affect .agents/docs/投资系统总纲.md` / `高频任务配方.md` 直接 fail-closed（rc=4）。
                #    两份都是跨域总纲/配方，不归任何单一判据；但「文本完整性」真的逐字扫它们
                #    （SCAN_EXT 含 .md：编码 / 控制字符 / 行尾族）⇒ 登记到本域，与
                #    history/域演进与审查记录.md 同形。⚠️ 变严（多跑一个秒级静态域），不改任何判据。
                ".agents/docs/投资系统总纲.md", ".agents/docs/高频任务配方.md",
                # 🔴 2026-11-16：`币安自定义指标语法.md`（币安网页端自定义指标的语法整理件，
                #    看板指标搬运的参考正本）新建后 `--affect` 直接 rc=4（没有任何域登记输入面）。
                #    它不归任何单一判据，但「文本完整性」真的逐字扫 `.agents/docs` 下的 md
                #    （SCAN_EXT 含 `.md`：编码 / 控制字符 / 行尾族）⇒ 登记到本域，
                #    与上面几份跨域 md 同形。⚠️ 变严（多跑一个秒级静态域），不改任何判据。
                ".agents/docs/币安自定义指标语法.md"],
    "仓根洁净度": ["apps/dsh_adata_console"],
    "策略层测试": ["apps/strategy", "apps/strategy_rs/src", "crates"],
    # 🔴 2026-11-03（判据变严，Lead 授权）：**新增源码文件写死盘符在 `--affect` 档完全看不见** ——
    #    实测 `门禁.py --affect apps/strategy/trade_review.py` 只命中「策略层测试」+「策略契约」，
    #    「跨盘一致性」（D1/D2 判"除 路径.py 外新增硬编码根字面量即红"）**没被扫到**，
    #    只有全量/`--dev` 才抓得到。该域的扫描面本来就是 `LITERAL_SCAN_DIRS = ("scripts","apps")`
    #    （含 .py 与 .rs）⇒ 输入面必须与扫描面**同宽**，否则"改了没人复核"。
    #    ⚠️ 这是**变严**（多跑一个秒级静态域），不放宽任何判据；`scripts/md_tools`、`apps/*` 的 .rs
    #    与 .py 一律命中。
    "跨盘一致性": ["apps", "scripts"],
    # 🔴 2026-11-12：**客户端插件形态**的输入面 = 整个 `apps` 树。任何 `apps/<x>/ui/client.js`
    #    或 `apps/<x>/package.json`（加包 / 改 `exports["./client"]` / 改 `dsh.client` 声明 /
    #    改 `platform`）都是本域的判据对象，而 `--affect` 的 R3 只按**显式前缀**推
    #    （载体是 `scripts/v2/质检/客户端插件形态.py`，推不出 apps）⇒ 不登记就 rc=4 拒绝。
    #    登记后：改 apps 下任何文件都会重跑本域（实测 0.6s，对 `--affect` 无感）。
    #    ⚠️ 这是**变严**（多跑一个秒级域），不放宽任何判据。
    "客户端插件形态": ["apps"],
    # 🔴 2026-11-14（看板 v1.2.0）：**指标库自身没有输入面** —— 实测改
    #    `apps/dsh_chart_board/indicators/crypto/er/er.json` 时 `--dry-run --affect` 只命中
    #    「跨盘一致性 + 客户端插件形态」两个域，**不跑「看板指标库」** ⇒ 改了库不重建 chunk、
    #    参数越界、README 漏 id 全都静默（页面只是"指标没出来"）。输入面必须同宽于
    #    构建器的读取面：指示库树 + 构建器 + hash 库 + 生成物 + 库自检。
    #    ⚠️ 变严（多跑一个 ~0.7s 域），不改任何判据。
    "看板指标库": ["apps/dsh_chart_board/indicators",
                "apps/dsh_chart_board/tools/build-indicator-chunk.mjs",
                "apps/dsh_chart_board/tools/lib/library-hash.mjs",
                "apps/dsh_chart_board/tools/selftest-indicators-lib.mjs",
                "apps/dsh_chart_board/ui/client.indicators.js"],
    # 🔴 2026-11-01：`.agents/docs/策略层契约.md` 是「策略契约」域的**口径正本**，此前没登记输入面
    #    ⇒ `--affect` 改它直接 rc=4（fail-closed 拒绝，不猜）。现场：本晚在 §10 落「分配资金/场口口径」
    #    （老板 2026-10-31 令）却跑不到该域 —— 与 2026-10-31 给「复盘域」补登记同一形态的病。
    "策略契约": ["scripts/v2/策略契约", "apps/strategy", ".agents/docs/策略层契约.md",
              # 🔴 2026-11-02（交易口径统一 P1）：`.agents/docs/交易口径统一.md` 是**术语与公式的
              #    唯一正本**（老板令"全部统一到交易所口径"），引擎里 `BookSeries` 的口径、报告四行读数、
              #    以及后续 P2~P5 的迁移都以它为准 ⇒ 改它必须触发「策略契约」域，否则"改了正本没人复核"。
              ".agents/docs/交易口径统一.md",
              # 🔴 2026-11-03（REQ-20261103-04 第 2 波）：**产物口径与回合层口径的两份正本也没有输入面** ——
              #    实测 `--affect .agents/docs/回测产物规范.md` / `交易复盘口径.md` 直接 fail-closed
              #    （"3 条改动路径没有任何域登记输入面"）。这两份文档规定 run 产物怎么读、回合层怎么算，
              #    改它们等于改契约 ⇒ 登记到本域（同 交易口径统一.md 的理由）。
              ".agents/docs/回测产物规范.md", ".agents/docs/交易复盘口径.md",
              # 🔴 2026-11-04（REQ-20261104-02）：`.agents/docs/策略研发方法论.md` 是**研发口径正本**
              #    （§4.5「杠杆与仓位实验的默认框架」= 老板 2026-11-04 定的「保证金→杠杆→名义」顺序，
              #    以及"禁止把名义不变当默认探索框架"）⇒ 改它等于改研发契约，必须触发本域复核。
              #    实测：未登记时 `--affect .agents/docs/策略研发方法论.md` 直接 fail-closed（rc=4）。
              ".agents/docs/策略研发方法论.md",
              # 🔴 2026-11-05（REQ-20261105-24）：`加密域数据源与完整性.md` §29 是**加密策略侧的
              #    定仓口径正本**（weight / weight_rebalance / target_portfolio / 已移除的 notional_lev）
              #    ⇒ 改它等于改策略契约。未登记时 `--affect` 直接 rc=4。
              ".agents/docs/加密域数据源与完整性.md"],
    "实盘测试（快档）": ["apps/live"],
    "加密实盘测试（快档）": ["apps/live_crypto"],
    "加密容器健康（live_core）": ["apps/live_core"],
    # 🔴 2026-11-01（DEF-20261101-06 热修轮）：**部署控制面与镜像定义此前没有输入面登记** ——
    #    实测改了 `scripts/v2/远端实盘.py`（新增「首轮成功」闸）与 `docker/Dockerfile.crypto`
    #    （新测试焊进构建）后，`--affect` 直接 fail-closed：「2 条改动路径没有任何域登记输入面」。
    #    ⇒ 登记到「实盘容器」域（`实盘容器体检.py`，它正是判容器/部署形态的那一个）。
    #    **部署工具被改了就没人复核**是这套系统反复踩的形态（同 `复盘域`/`陷阱台账` 的补登记）。
    "实盘容器": ["scripts/v2/质检/实盘容器体检.py", "scripts/v2/远端实盘.py",
              "scripts/v2/远端部署.py", "docker", ".agents/docs/实盘容器化.md"],
    "Rust 四环 test": ["apps/strategy_rs", "apps/sim_train_rs", "crates",
                     "scripts/md_tools/src", "Cargo.toml"],
    "Rust lint 门 clippy": ["apps/strategy_rs", "apps/sim_train_rs", "crates",
                           "scripts/md_tools/src", "Cargo.toml"],
    "Rust 格式门 fmt": ["apps/strategy_rs", "apps/sim_train_rs", "crates",
                       "scripts/md_tools/src", "Cargo.toml"],
    "契约兼容性": ["scripts/md_tools/src/main.rs", "scripts/v2/lakedb.py",
                ".agents/docs/CLI接口规范.md", ".agents/docs/契约冻结清单.md"],
    # 🔴 2026-11-02（幕僚预设轮）：**「预设域」此前没有任何输入面登记** —— 改三个预设的
    #    源码正本 `apps/dsh_modes_preset/*`、设计正本总纲 §6、或四个岗位/协作技能后，
    #    `--affect` 直接 fail-closed：「5 条改动路径没有任何域登记输入面」。
    #    预设体检.py 的 `check_refs` 真正读的就是这三类资产 ⇒ 登记后"改了预设/岗位手册/设计正本"
    #    必跑「预设域」。⚠️ 这是与 `复盘域`/`陷阱台账`/`策略契约` 同一形态的补登记（改正本没人复核）。
    "预设域": ["apps/dsh_modes_preset", ".agents/docs/投资系统总纲.md",
             ".agents/skills/staff-mode", ".agents/skills/dev-mode",
             ".agents/skills/prod-mode", ".agents/skills/mode-preset",
             ".agents/skills/team-collab"],
    # 🔴 2026-11-02：新增 `scripts/v2/沟通台账.py`（幕僚唯一写操作载体）——
    #    它由 `CLI注册表.py` 登记为 data 域命令，故必须进「CLI 契约」输入面（改它要跑 CLI 契约域）。
    #    `CLI 注册表` 域判"注册表 ↔ 文件双向一致" ⇒ 新增脚本 + 注册行同样要能触发它。
    "CLI 契约": ["scripts/v2/adata.py", "scripts/v2/CLI注册表.py",
               "scripts/v2/沟通台账.py",
               # 🔴 2026-12-06（DEF-20261203-04 ① 收尾）：`实盘数据面.py` 是 app 域 CLI（`--json` 走
               #    `_cli.emit_envelope`），但此前**不在任何输入面** ⇒ 白天只跑 `--affect` 时，改它
               #    （哪怕把别名 `as _emit_env` 加回去）根本触发不到本域，F12 判据等于不设防。
               #    实测（修前）：`--affect scripts/v2/实盘数据面.py` 只命中「跨盘一致性 / 分层体检」。
               #    ⚠️ 只加这一个文件（方案 a）；把 189 个 CLI 入口全加进来会让每次改动 +137s。
               "scripts/v2/实盘数据面.py", ".agents/docs/CLI接口规范.md",
               # 🔴 2026-11-03：`CLI清单.md` 是 `CLI体检.py --write-doc` 的**产物**，也是 F1~F15/W-Rule
               #    的对外解释面（`--check-doc` 逐字节比对它）⇒ 它变了必须重跑本域，否则"清单改了没人验"。
               ".agents/docs/CLI清单.md"],
    "CLI 注册表": ["scripts/v2/CLI注册表.py", "scripts/v2/沟通台账.py"],
    # 🔴 2026-11-16（WAIT-20261115-07 取证）：**注册表是「谁读它谁就该被触发」
    #    的数据面** —— 除上面两个域外，还有两个判据**直接读** `CLI注册表.py` 才下结论：
    #      · 「跨域写登记」D3：`load_registry_entries()` 静态 AST 读注册表，判"自带 envelope 但
    #        未登记 / machine=False 却带 envelope" ⇒ 改注册行会翻 D3 的结论；
    #      · 「CLI 统一入口」：`adata help` 逐条遍历注册表（n == 分档求和 == 域求和 == 注册表条目），
    #        注册表 `stability` 越界会让 help 在导入期崩（DEF-20261026-22 就是这么红的）。
    #    此前两者只靠载体（跨域写登记.py / adata.py）触发 ⇒ 单改注册表不会重跑它们（"改了没人复核"）。
    #    ⚠️ 这是**变严**（多跑两个秒级 struct 域），不改任何判据。
    "跨域写登记": ["scripts/v2/CLI注册表.py"],
    "CLI 统一入口": ["scripts/v2/CLI注册表.py"],
    "因子域": ["scripts/md_tools/src/alpha", "apps/strategy/examples"],
    "因子统计": ["scripts/md_tools/src/alpha"],
    "因子诊断": ["scripts/md_tools/src/alpha"],
    "因子组合层": ["scripts/md_tools/src/alpha"],
    "落地脚本回归": ["scripts/v2/落地"],
    "落地前门禁": ["scripts/v2/落地"],
    # 🔴 2026-11-05：`_visionsrc.py`（加密 vision 取数助手，`加密日更.py`/`加密静态站补数.py`
    #    共用）此前没登记 ⇒ 改它不触发任何加密域。与 `_cryptosrc.py` 同一类，一起补。
    "加密取数回归": ["scripts/v2/_cryptosrc.py", "scripts/v2/_visionsrc.py",
                "scripts/v2/落地/加密日更.py"],
    "知识库检索域": [str(ROOT.parent / "投资知识库")],
    # ── meta/struct：读「门禁.py 自身」的元判据（编排器变了 ⇒ 它们必须复核）
    "门禁可信度": ["scripts/v2/质检/门禁.py"],
    "自检覆盖": ["scripts/v2/质检/门禁.py", "scripts/v2/质检/判据自检.py"],
    # 2026-11-11（批次3 · DEF-20261110-67）：**宽度的单一实现**也是它的输入面 ——
    # 改 `scripts/v2/宽度.py` 或 `crates/sim_core/src/width*.rs` 而不重跑对拍，等于让"单一实现"
    # 静默分叉。三条都点进来（目录登记只覆盖 `scripts/v2/质检`，够不到它们）。
    "判据自检（汇总）": ["scripts/v2/质检", "scripts/v2/宽度.py",
                     "crates/sim_core/src/width.rs", "crates/sim_core/src/width_tables.rs"],
    "必驻层": ["AGENTS.md", "scripts/v2/质检/门禁.py",
             # 🔴 2026-11-08：`门禁域清单与演进.md` 是 A5「门禁域清单覆盖 GATES 全部域名」的**判据载体**
             #    （`必驻层体检.py` 直接读它）。此前没登记输入面 ⇒ 本轮加「会话异常」域、重生成该文档后
             #    `--affect` 直接 fail-closed rc=4（「没有任何域登记输入面」），只能手工 --only。
             #    登记后：改域清单/加域 ⇒ 必跑「必驻层」（防"加域忘了登记"再退化）。
             ".agents/docs/门禁域清单与演进.md"],
    # 🔴 2026-11-08：`.agents/docs/日志系统.md` 是「日志域质检」的**口径正本**（L1~L10 + O1/O2 的
    #    判据说明与落盘位置都在里面）。同样此前没登记 ⇒ 本轮补「`--dispatch` 落点纠正」后
    #    `--affect` fail-closed。登记后：改日志口径正本 ⇒ 必跑「日志域质检」。
    "日志域质检": [".agents/docs/日志系统.md"],
    # 🔴 2026-10-31：**复盘域此前没有任何输入面登记** ⇒ 改 `复盘.py` / 改口径正本 `复盘日报.md`
    #    时 `--affect` 要么 rc=4 拒绝（fail-closed，正确）要么落到别的域（错配）——
    #    现场：本轮改了 `复盘.py` + `.agents/docs/复盘日报.md` + `daily-review` 技能，
    #    `--affect` 只报「复盘日报.md 没有登记输入面」。登记后：改这三类 ⇒ 必跑「复盘域」。
    "复盘域": ["scripts/v2/复盘.py", ".agents/docs/复盘日报.md", ".agents/skills/daily-review",
             # 🔴 2026-11-03：`回看.py` 是复盘 ② 会话阅读的**唯一入口**（`show <sid>` 读原文），
             #    此前没登记输入面 ⇒ 本轮修它的短 id 匹配时 `--affect` 直接 fail-closed
             #    （「1 条改动路径没有任何域登记输入面」），只能手工指定 --only。
             #    登记后：改 回看.py ⇒ 必跑「复盘域」（与 10-31 给 复盘域 补登记同一形态）。
             # 🔴 2026-11-05：`_dsh解码.py` 是 `回看.py` 的依赖（DSH 会话原文解码）——
             #    改它同样必须重跑「复盘域」，否则"回看能不能读原文"这件事没人验。
             "scripts/v2/回看.py", "scripts/v2/_dsh解码.py"],
    # 🔴 2026-11-08：**「会话异常」的输入面** —— 它读的是 `dsh_sessions\` 归档（对话 md + 轨迹 jsonl），
    #    产出这些归档的是 `回看.py` / `_dsh解码.py`（`ingest` 每 30 分钟一次）。三件缺一不可：
    #    改判据 / 改归档生成器 / 改归档口径说明 ⇒ 都必须重跑本域，否则"回没回"这件事没人验。
    #    （不登记 ⇒ `--affect dsh_sessions/README.md` 会 fail-closed rc=4，只能靠人记得手跑。）
    "会话异常": ["scripts/v2/质检/会话异常体检.py", "scripts/v2/回看.py",
              "scripts/v2/_dsh解码.py", "dsh_sessions/README.md"],
    # 🔴 2026-11-01：**「陷阱台账」此前没有输入面登记** —— 实测改陷阱全集正本
    #    `.agents/docs/已知陷阱.md` 后 `--affect` 直接 fail-closed：「1 条改动路径没有任何域登记输入面」。
    #    登记后：改陷阱文档 / 侧车索引 ⇒ 必跑「陷阱台账」域（与上面 `复盘域` 同一类补登记）。
    "陷阱台账": [".agents/docs/已知陷阱.md", ".agents/docs/陷阱台账.json"],
    # 🔴 2026-11-07（`REQ-20261107-09` 文档同步轮；**Lead 明确批准**）：**「台账体检」域此前
    #    一条输入面都没登记** ⇒ 实测 `门禁.py --affect README.md` 直接 fail-closed（rc=4
    #    「1 条改动路径**没有任何域登记输入面**」）；而 `README.md` / `AGENTS.md` 正是
    #    **事实台账的声明面**（`claims[].file` 里 4 条指向 README、多条指向 AGENTS）——
    #    ⇒ 改这两份人读正本**不触发任何域**，声明值被写错也没人验（判据静默漏检）。
    #    登记后：改台账本体 / 载体 / 两份人读正本 ⇒ 必跑「台账体检」。
    #    **只加输入面（变严），不改任何域的判据与档位**；对照面 = `--affect README.md` 由 rc=4 变 rc=0。
    "台账体检": ["scripts/v2/质检/台账体检.py", "scripts/v2/质检/事实台账.py",
              ".agents/state/事实台账.json", "AGENTS.md", "README.md",
              # 🔴 2026-11-18（研究工场资产化）：`.agents/README.md` 是**事实台账「技能数」的声明面**
              #    （`facts.技能数.claims[].file` = 该文件，模式 `共 (\d+) 个技能`）。新增
              #    `research-lab` 技能后它从 24 改 25，`--affect` 直接 fail-closed（rc=4，原文
              #    「.agents/README.md 没有任何域登记输入面」）—— 与 2026-11-07 给 README/AGENTS
              #    补登记同一类漏。**只加输入面，不改任何判据/档位**。
              ".agents/README.md"],
    # 2026-11-07：`预设装配.json` 是「预设域」的新登记载体（源 yml 的 sha + 期望串）——
    # 改它等于动"装配是否已重载"的判据依据 ⇒ 必须重跑「预设域」（不登记 ⇒ `--affect` fail-closed）。
    "预设域": ["scripts/v2/质检/预设体检.py", "apps/dsh_modes_preset",
             ".agents/state/预设装配.json"],
    # 🔴 2026-11-03：`缺陷单.py` 是「缺陷单域」的**载体**，此前没登记输入面 ⇒ 本轮给它加
    #    `_write_with_bak()`（写前留 .bak）时 `--affect` 直接 fail-closed（"没有任何域登记输入面"）。
    #    登记后：改缺陷单库载体 ⇒ 必跑「缺陷单域」（D1~D7）。
    "缺陷单域": ["scripts/v2/缺陷单.py", "工作区/缺陷单"],
    # ── data：落地脚本 + 三层目录（库/事实层/原始层）
    # 🔴 2026-11-05（Lead 授权；根因 = 本单 DEF-20261103-08 的"死前缀"）：
    #    下面这些输入面原来写的是 `scripts/v2/落地/研报` 这类**"文件名前缀"**，而
    #    `影响面.domains_for` 的前缀语义要求**目录边界**（`p == pre or p.startswith(pre + "/")`）
    #    —— 而 `scripts/v2/落地/` 下**没有任何子目录**（`ls` 实证，见
    #    `工作区\编排重整_20261105\修复报告.md` §6.3）⇒ 这 8 条**恒不命中**：
    #    改"落地脚本本体"（最常见的改动）**不会触发**该域质检 = 判据静默失效。
    #    ⇒ 改成**通配**（`影响面.input_matches` 2026-11-05 新增的第三条语义：目录部分逐字相等、
    #      文件名部分 fnmatch，`*` **不许跨目录**）—— 新加 `落地/研报xxx.py` 自动覆盖，不必手抄清单。
    #    判据 = `影响面.py --self-test` ⑤⑥⑦（打回"只认目录边界" ⇒ ⑤ 当场红）
    #      + 修前/修后命中域对照（`工作区\编排重整_20261105\_对照_影响面补漏.py --diff`）。
    "加密域质检": ["scripts/v2/落地/加密*.py", f"{_F}/crypto",
                f"{_E}/ducklake_crypto_v2"],
    # 🔴 2026-11-10（加密域重构 B0）：**口径世代的输入面** —— 台账（世代表）与产物根都在它的
    #    判据范围里：改世代表 = 改判据（必须重跑）；**新增一份 run 产物**也要复核它能不能归代。
    #    不登记 ⇒ `--affect .agents\docs\加密口径代数登记.md` / `--affect 报告\回测\...` 直接
    #    fail-closed（rc=4，"没有任何域登记输入面"），只能靠人记得手跑。
    "加密口径代数": ["scripts/v2/质检/加密口径代数.py", ".agents/docs/加密口径代数登记.md",
                "报告/回测"],
    # 🔴 2026-11-10（加密域重构 B0b）：**加密文档断言的输入面** —— 台账本体（在
    #    `加密域数据源与完整性.md` 里）、两份被判定的文档正本、加上判据脚本自身。
    #    其中技能 references 今天**没有** `--affect` 输入面（PLAN §4 B0b 判据 4 实测：
    #    `--affect .agents\skills\crypto-cli\references\表结构与引擎口径.md` 会直接 rc=4）。
    "加密文档断言": ["scripts/v2/质检/加密文档断言.py",
                ".agents/skills/crypto-cli/references/表结构与引擎口径.md",
                ".agents/docs/加密域数据源与完整性.md"],
    "加密事实层": ["scripts/v2/落地/加密事实层.py", f"{_F}/crypto"],
    # 2026-11-10：判据本体在 `落地\加密事实层.py`（`--check-daysource`）；数据面 = 那个 `_state`
    # 目录里的 `day_source.parquet` + `source_conflicts.json` ⇒ 任一处变都必须命中本域。
    "加密账本新鲜度": ["scripts/v2/质检/加密账本新鲜度.py", "scripts/v2/落地/加密事实层.py",
                     f"{_F}/crypto/_state"],
    "加密重建对拍": ["scripts/v2/落地/加密重建.py", f"{_E}/ducklake_crypto_v2"],
    # 🔴 2026-11-17：`原始层质检.py:870` 用日历算「该到哪天/缺哪些日」⇒ 改日历必须能触发本域。
    "原始层质检": ["scripts/v2/原始层*.py", _D, "元数据/交易日历.csv"],
    # 🔴 2026-11-05：`公告规则.py` 是**共用规则源**（`公告日更.py` / `公告事件派生.py` /
    #    `公告质检.py` 三处 import）⇒ 与研报同一种病，一起补登记。
    # 🔴 2026-11-18（本次补登记，判据变严）：`.agents/docs/公告域.md` 是本域的**口径正本**
    #    （A1~A8 判据逐条说明、A5「当日待派生」四条规则、派生链 `derive-0130/1830` 的
    #    时点约定都写在这里）⇒ 改它却跑不到本域就是"改了判据口径没人验"。
    #    实测原文（未登记前）：`--affect .agents/docs/公告域.md` ⇒
    #    `1 条改动路径没有任何域登记输入面（fail-closed，不猜）` rc=4。
    #    ⚠️ 只登记输入面，不改任何判据逻辑/阈值。
    "公告域质检": ["scripts/v2/落地/公告*.py", "scripts/v2/公告规则.py", f"{_E}/ducklake_ann",
                ".agents/docs/公告域.md"],
    # 🔴 2026-11-05（Lead 转来，研报单 DEF-20261103-08 挖出）：`研报规则.py` 是**共用规则源**
    #    （`研报日更.py` / `研报汇总.py` / `研报质检.py` 三处 import 同一份），此前**没登记**
    #    ⇒ 改规则源时 `--affect` 只命中 4 个域、**不含「研报域质检」** = 改了判据却没人验。
    #    对照组「期货域质检」是**包含** `期货规则.py` 的（同一模式一边实现一边漏）。
    #    判据：`--dry-run --affect scripts/v2/研报规则.py` 必须命中「研报域质检」。
    "研报域质检": ["scripts/v2/落地/研报*.py", "scripts/v2/研报规则.py", f"{_E}/ducklake_rep"],
    # 🔴 2026-11-05：`_futsrc.py`（期货取数助手，`期货日更.py`/`期货规则.py` 共用）此前没登记。
    # 🔴 2026-11-17：`期货质检.py:51` 用日历判 F1~F9 的「该到哪天」⇒ 改日历必须能触发本域。
    "期货域质检": ["scripts/v2/落地/期货*.py", "scripts/v2/期货规则.py",
               "scripts/v2/_futsrc.py", f"{_E}/ducklake_fut", "元数据/交易日历.csv"],
    # 🔴 2026-12-06（DEF-20261205-01 合入时实测发现）：`备份域` **此前没有任何 DOMAIN_INPUTS 键** ——
    #    改判据脚本 / `backup.rs` / 口径正本《备份体系.md》时，`--affect` 要么命中别的域，
    #    要么对文档直接 fail-closed（实测原文：「没有任何域登记输入面（fail-closed，不猜）」rc=4）。
    #    备份是「业务层不参与备份」这条铁律的**唯一执行点**（B13 指纹 + EXCLUDE_PREFIXES 互锁），
    #    它坏了没人验 = 新 lake 会被静默打进快照 ⇒ 三面都登记（只加输入面，不改判据）。
    "备份域": ["scripts/v2/质检/备份体检.py", "scripts/md_tools/src/backup.rs",
              ".agents/docs/备份体系.md"],
    # 🔴 2026-12-06（DEF-20261205-01 阶段 A）：新域登记输入面 —— 三层各一面 + 落地/判据脚本 + 规则表 + 口径正本。
    #    为什么不登记会出事（实测形态）：`--affect` 对没有域登记输入面的路径 **fail-closed rc=4**
    #    （"没有任何域登记输入面（fail-closed，不猜）"）⇒ 改 tradfi 任一环都不会跑到本域 = 静默不验。
    #    登记的是**输入面**，不改任何判据逻辑、不放宽阈值。
    "TradFi 域质检": [f"{_D}/tradfi", f"{_F}/tradfi", f"{_E}/ducklake_tradfi",
                      "scripts/v2/落地/TradFi日更.py",
                      "scripts/v2/质检/TradFi质检.py",
                      "scripts/v2/原始层规则.py",
                      ".agents/docs/TradFi域.md",
                      # 🔴 2026-12-27（W46）：T1 判「应有快照日」改读交易日历（expected_meta_day）⇒
                      #    改日历/日历模块必须能触发本域（同 ETF 域质检 / 东财域质检 2026-11-17 那条）。
                      "元数据/交易日历.csv", "scripts/v2/交易日历.py"],
    # 🔴 2026-11-17：`ETF质检.py:15` 读日历（ETF 年度事实层的期望日）⇒ 改日历必须能触发本域。
    # 2026-12-27（W46）：ETF 域口径正本（ETF域迁移与池子系统.md）此前无任何域登记输入面 ⇒
    #   `--affect` 对它 fail-closed rc=4（同 2026-11-16 文本完整性域的先例）⇒ 登记到本域。
    "ETF 域质检": ["scripts/v2/落地/ETF*.py", f"{_F}/etf", "元数据/交易日历.csv",
                   ".agents/docs/ETF域迁移与池子系统.md"],
    # 🔴 2026-11-17：`东财质检.py:173` 读日历（东财域期望日）⇒ 改日历必须能触发本域。
    "东财域质检": ["scripts/v2/落地/东财落地.py", f"{_E}/ducklake_fin", "元数据/交易日历.csv"],
    "池库体检": ["scripts/v2/落地/中证*.py", f"{_E}/ducklake_pools"],
    # 🔴 2026-11-17：`健康检查.py:141` 是 `from 交易日历 import DEFAULT_PATH as CALENDAR` —— **真读该 CSV**：
    #    它的「① 外部锚：一切水位判据的基准 = 交易日历换算出"今天该到哪天"」直接吃这份日历。
    #    此前本域**根本没有 DOMAIN_INPUTS 键** ⇒ 改日历后 `--affect` 对该域不可见（fail-closed rc=4）。
    "数据层健康检查": ["元数据/交易日历.csv"],
    # 2026-11-12：数据水位的输入面 = 判据脚本自身 + 挂载层 + 交易日历（改它们会改判据口径）
    # + ETF 年度事实层（唯一走 fact 而非 lake 的域）。不登记 ⇒ 改判据时 `--affect` 命中不到本域。
    # 🔴 2026-11-17：补上**日历数据本身**（`数据水位.py:140` 真读；原先只登记了 `交易日历.py` 模块）。
    "数据水位（九域）": ["scripts/v2/质检/数据水位.py", "scripts/v2/lakedb.py",
                   "scripts/v2/交易日历.py", f"{_F}/etf", "元数据/交易日历.csv"],
    "财务质检（PIT 事件表）": ["scripts/v2/落地/财务*.py", f"{_E}/ducklake_fin"],
    "财务可重建性": ["scripts/v2/落地/财务*.py", f"{_E}/ducklake_fin"],
    "业务层重建": ["scripts/v2/落地", f"{_E}/ducklake"],
    "数据层质检 T1~T10": [_F, f"{_E}/ducklake"],
    "内容指纹": [_F, f"{_E}/ducklake"],
    "待处理日全集": ["scripts/md_tools/src/build"],
    "知识库域": [str(ROOT.parent / "投资知识库")],
    "数据量级合理性（真跑档）": [_F, f"{_E}/ducklake"],
    "lake 元数据体检": [f"{_E}/ducklake"],
    "lake 视图路径": [f"{_E}/ducklake"],
}




def _pid_alive(pid: int) -> bool:
    """pid 是否还活着（只问"在不在"，不问在干什么）。

    ⚠️ 已知限制：Windows 下 OpenProcess 对**无权限查询的进程**会失败 ⇒ 会被判成"已死"而清掉
    它的锁。门禁都是同一用户的 python 进程，实际不会碰到；若将来门禁能以其他用户身份运行，
    这里要改成"两个判据都失败才判死"。
    """
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            k32 = ctypes.windll.kernel32
            h = k32.OpenProcess(0x1000, False, pid)      # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return False
            try:
                code = ctypes.c_ulong()
                k32.GetExitCodeProcess(h, ctypes.byref(code))
                return code.value == 259                 # STILL_ACTIVE
            finally:
                k32.CloseHandle(h)
        except Exception:                                # noqa: BLE001
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


# ── 并发控制层（2026-12-02，老板批 B 方案）────────────────────────────────────
# 只改「锁与并发」：**86 个域的判据、阈值、域清单一个字没动**。
# 口径（老板 2026-12-02 14:17 批）：
#   · `--full` 仍走**全局单例**（`_LOCK`，夜间 00:00–07:00 窗口不变）；
#   · 其余档（`--affect` / `--sec` / `--dev` / `--only`）走**域级分片锁**：
#     不同域可并发、同域互斥（后到者**立即拒绝**，不排队、不静默降级）；
#   · **6 个重域**（单域 >300s）额外要 `heavy.lock` ⇒ 全局同一时刻只许 1 个重域在跑；
#   · 并发额度 **N=2**（`--concurrency`，>2 直接 rc=2：老板没批过 N>2）；
#   · 每轮并发前**必须**过内存闸（`used_pct < 85%` 且 `avail_gb ≥ 4`），
#     读数/峰值落 `_state\质检\并发读数.jsonl`（连测 3 天后才谈 N=3）。
# 为什么 N=2：基线 51.5%、单轮 --affect 峰值 67.8%（实测）⇒ N=2 = 84.1%（贴红线可行）、
#   N=3 = 100.4%（必爆）。数字与推导见 `工作区\缺陷单清理_20261130\worktree并行v2_诊断.md`。
SHARD_LOCK_DIR = _LOCK_DIR / "质检" / "locks"
CONC_READINGS = ROOT / "_state" / "质检" / "并发读数.jsonl"
HEAVY_DOMAINS = ("加密重建对拍", "业务层重建", "原始层质检", "加密域质检", "备份域",
                 "数据层质检 T1~T10")
CONC_SLOTS_MAX = 2                 # N=2 起步（老板批准值；>2 需重新评估内存红线）
MEM_LINE_PCT = 85.0                # 老板 2026-10-14 定的红线，一字不动
MEM_REQUIRE_GB = 4.0               # 每轮并发前的**可用**内存下限


def _mem_snapshot():
    """内存快照（复用 `内存守卫.mem()`，不起子进程）→ dict | None。

    读不到 ⇒ `None`（调用方 **fail-closed**：没有读数就不放行并发）。
    """
    try:
        for _r in (CODE_ROOT / "scripts" / "v2", ROOT / "scripts" / "v2"):
            _s = str(_r)
            if _s not in sys.path:
                sys.path.insert(0, _s)
        from 内存守卫 import mem as _mem_fn          # noqa: PLC0415
        m = _mem_fn()
        return {"used_pct": float(m["used_pct"]), "avail_gb": float(m["avail_gb"]),
                "total_gb": float(m["total_gb"])}
    except Exception:                                   # noqa: BLE001
        return None


def mem_gate(require_gb: float = MEM_REQUIRE_GB, snap=None) -> 'tuple[bool, str, dict | None]':
    """内存前置闸 → `(放行?, 原因, 快照)`。**fail-closed**（读不到就不放行）。"""
    m = snap if snap is not None else _mem_snapshot()
    if m is None:
        return False, "读不到内存读数（fail-closed：没有读数就不放行并发）", None
    if m["used_pct"] >= MEM_LINE_PCT:
        return False, (f"内存占用 {m['used_pct']:.1f}% ≥ 红线 {MEM_LINE_PCT:.0f}%"
                       f"（可用 {m['avail_gb']:.1f} GB）"), m
    if m["avail_gb"] < require_gb:
        return False, (f"可用 {m['avail_gb']:.1f} GB < 并发轮要求 {require_gb:.1f} GB"), m
    return True, "", m


def _shard_key(name: str) -> str:
    """域名 → 锁文件名（域名含 `≤`/`~`/空格等，直接做文件名不可靠 ⇒ 取哈希，名字进 payload）。"""
    import hashlib                                   # noqa: PLC0415
    return hashlib.sha1(name.encode("utf-8")).hexdigest()[:12]


class _ConcBudget:
    """本轮持有的**全部**并发相关锁 + 峰值采样（`acquire`/`release_all` 对称，atexit 兜底）。"""

    def __init__(self, mode: str, domains: 'list[str]', slots: int):
        self.mode = mode
        self.domains = list(domains or [])
        self.slots = slots
        self.paths: list = []
        self.baseline = None
        self.peak = None
        self._stop = None
        self._th = None
        self.started = time.strftime("%Y-%m-%dT%H:%M:%S")

    # —— 取锁（每个都是独立文件，原子 O_EXCL；陈旧锁复用 `_lock_acquire` 的回收语义）
    def _take(self, path: Path, tag: str) -> 'tuple[bool, dict]':
        ok, holder = _lock_acquire(["--conc", tag], lock_path=path)
        if ok:
            self.paths.append(Path(path))
        return ok, holder

    def release_all(self) -> None:
        self._stop_sampler()
        for path in reversed(self.paths):
            try:
                _lock_release(lock_path=path)
            except Exception:                            # noqa: BLE001
                pass
        self.paths = []

    # —— 峰值采样（2s 一次；并发期间的用户可见读数）
    def start_sampler(self, interval: float = 2.0) -> None:
        import threading                             # noqa: PLC0415
        m = _mem_snapshot()
        self.baseline = (round(m["used_pct"], 2) if m else None)
        self.peak = self.baseline
        self._stop = threading.Event()

        def _loop():
            while not self._stop.is_set():
                try:
                    s = _mem_snapshot()
                    if s and (self.peak is None or s["used_pct"] > self.peak):
                        self.peak = round(s["used_pct"], 2)
                except Exception:                    # noqa: BLE001
                    pass
                self._stop.wait(interval)

        self._th = threading.Thread(target=_loop, name="gate-mem", daemon=True)
        self._th.start()

    def _stop_sampler(self) -> None:
        if self._stop is not None:
            self._stop.set()
        if self._th is not None:
            try:
                self._th.join(timeout=1.0)
            except Exception:                        # noqa: BLE001
                pass
        self._th = None

    # —— 落盘并发读数（append jsonl，失败不影响判据）
    def write_reading(self, rc=None) -> None:
        try:
            CONC_READINGS.parent.mkdir(parents=True, exist_ok=True)
            rec = {"ts": self.started, "end": time.strftime("%Y-%m-%dT%H:%M:%S"),
                   "pid": os.getpid(), "mode": self.mode,
                   "domains": self.domains, "n_domains": len(self.domains),
                   "heavy": [d for d in self.domains if d in HEAVY_DOMAINS],
                   "slots": self.slots, "locks": [str(x) for x in self.paths],
                   "baseline_pct": self.baseline, "peak_pct": self.peak,
                   "mem_line_pct": MEM_LINE_PCT, "rc": rc}
            with open(CONC_READINGS, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception:                                # noqa: BLE001
            pass


def _global_lock_probe(argv) -> 'tuple[bool, dict]':
    """**只读**探一下全局锁有没有活人 → `(空闲?, holder)`。

    不能"取了再放"：两个分片轮同时探测会互相看到对方的瞬时全局锁 ⇒ 双双误判"全量在跑"。
    这里只读锁文件 + 判 `_pid_alive`（与 `_lock_acquire` 的陈旧锁语义一致：死 pid 视为空闲）。
    竞态窗口（探完之后恰好有人取全局锁）由"全量档取锁后再扫分片锁"那一侧兜住。
    """
    try:
        if not _LOCK.is_file():
            return True, {}
        holder = json.loads(_LOCK.read_text(encoding="utf-8"))
    except Exception:                                    # noqa: BLE001 —— 半写/删了：当空闲
        return True, {}
    if _pid_alive(int(holder.get("pid") or -1)):
        return False, holder
    return True, {}


def acquire_conc_locks(argv, a, picked_domains) -> 'tuple[bool, dict, _ConcBudget | None]':
    """按档位取锁 → `(ok, info, budget)`。

    · `--full`：原样走全局单例（`_lock_acquire_wait`，逐字未改）；**取到后再探一次**
      分片锁 —— 有分片在跑就不许开全量（否则"全量"与"并发轮"会同时跑）。
    · 其余档：先探全局锁（全量在跑 ⇒ 拒绝），再过内存闸，再取 slot / heavy / 逐域锁；
      任一冲突 ⇒ **立即释放已取到的锁并拒绝**（rc=4，不排队）。
    """
    if os.environ.get("ADATA_GATE_NO_LOCK") == "1":
        return True, {"mode": "no-lock"}, None

    mode = "full" if getattr(a, "full", False) else "shard"
    if mode == "full":
        ok, holder, waited = _lock_acquire_wait(argv, getattr(a, "wait_lock", 0))
        if not ok:
            return False, {"mode": "full", "holder": holder, "waited": waited}, None
        # 全量独占：分片锁有活人 ⇒ 放弃（刚取到的全局锁由调用方 atexit 释放）
        busy = []
        for f in sorted(SHARD_LOCK_DIR.glob("*.lock")) if SHARD_LOCK_DIR.is_dir() else []:
            try:
                doc = json.loads(f.read_text(encoding="utf-8"))
            except Exception:                            # noqa: BLE001
                continue
            if _pid_alive(int(doc.get("pid") or -1)):
                busy.append({"file": f.name, "pid": doc.get("pid"),
                             "argv": doc.get("argv")})
        if busy:
            _lock_release(lock_path=_LOCK)
            return False, {"mode": "full", "holder": {},
                           "reason": "有域级分片轮在跑", "busy": busy}, None
        return True, {"mode": "full", "holder": {}, "waited": waited}, None

    # —— 分片档
    free, gholder = _global_lock_probe(argv)
    if not free:
        return False, {"mode": "shard", "reason": "全量档在跑", "holder": gholder}, None

    ok_mem, why_mem, snap = mem_gate()
    if not ok_mem:
        return False, {"mode": "shard", "reason": why_mem, "mem": snap}, None

    budget = _ConcBudget("shard", sorted(set(picked_domains or [])),
                         int(getattr(a, "concurrency", CONC_SLOTS_MAX) or CONC_SLOTS_MAX))
    budget.baseline = round(snap["used_pct"], 2) if snap else None
    budget.peak = budget.baseline

    # ① 并发额度（slot）
    slots = max(1, min(int(budget.slots), CONC_SLOTS_MAX))
    got_slot = None
    for i in range(1, slots + 1):
        ok, _h = budget._take(SHARD_LOCK_DIR / f"slot-{i}.lock", f"slot-{i}")
        if ok:
            got_slot = i
            break
    if got_slot is None:
        budget.release_all()
        return False, {"mode": "shard",
                       "reason": f"并发额度已满（N={slots}）：%d 个 slot 都被占" % slots}, None

    # ② 重域全局独占
    heavy_hit = [d for d in budget.domains if d in HEAVY_DOMAINS]
    if heavy_hit:
        ok, holder = budget._take(SHARD_LOCK_DIR / "heavy.lock", "heavy")
        if not ok:
            budget.release_all()
            return False, {"mode": "shard", "reason": "重域已被占（重域全局独占）",
                           "holder": holder, "heavy_domains": heavy_hit}, None

    # ③ 逐域互斥
    for name in budget.domains:
        ok, holder = budget._take(SHARD_LOCK_DIR / (_shard_key(name) + ".lock"), f"domain:{name}")
        if not ok:
            busy = holder.get("argv") or []
            budget.release_all()
            return False, {"mode": "shard", "reason": f"同域在跑：{name}",
                           "holder": holder, "domain": name, "busy": busy}, None

    return True, {"mode": "shard", "slot": got_slot, "heavy": heavy_hit,
                  "domains": budget.domains, "mem": snap}, budget


def _lock_acquire(argv, lock_path=None) -> 'tuple[bool, dict]':
    """取单例锁 → `(got, holder)`；被挡时 holder = 现有锁内容（给用户看是谁在跑）。

    `lock_path` 只给自检注入临时路径用（真实调用一律缺省 = `_LOCK`）。

    🔴 2026-11-30（DEF-20261112-05）：锁里必须写 **run_id** —— 只写 pid/ts/argv 时，
    被挡方拿到的归因无法与 logs 里的 `run.start`/`run.finish` 对齐（`PID` 会被系统复用），
    夜间台账只能回答"被哪个 pid 挡的"，回答不了"是哪一轮、跑了多久"。
    """
    path = Path(lock_path) if lock_path else _LOCK
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"pid": os.getpid(),
                          "run_id": _current_run_id(),
                          "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                          "argv": list(argv)}, ensure_ascii=False)
    for _ in range(2):                                   # 最多 2 轮：第 2 轮用于"清陈旧锁后重取"
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                holder = json.loads(path.read_text(encoding="utf-8"))
            except Exception:                            # noqa: BLE001 —— 半写/空文件：当死锁处理
                holder = {"pid": -1, "ts": "?", "argv": []}
            if _pid_alive(int(holder.get("pid") or -1)):
                return False, holder
            try:
                path.unlink()
            except OSError:
                pass
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
        return True, {}
    return False, {"pid": -1, "ts": "?", "argv": []}


def _lock_release(lock_path=None) -> None:
    """释放锁（**只删自己持有的那把**，避免误删别人的）。"""
    path = Path(lock_path) if lock_path else _LOCK
    try:
        cur = json.loads(path.read_text(encoding="utf-8"))
        if int(cur.get("pid") or -1) == os.getpid():
            path.unlink()
    except Exception:                                    # noqa: BLE001
        pass


def _lock_age_min(holder: dict) -> str:
    try:
        t = time.mktime(time.strptime(str(holder.get("ts")), "%Y-%m-%dT%H:%M:%S"))
        return f"已跑 {max(0, int((time.time() - t) / 60))} 分钟"
    except Exception:                                    # noqa: BLE001
        return "已跑 ?"


def lock_wait_plan(wait_s, scale=None) -> list:
    """把「最多等 S 秒」摊成**指数退避**等待序列（秒）—— 纯函数，自检 ④e 钉死。

    口径（`LOCK_WAIT_PLAN` / `LOCK_WAIT_MAX_S` 是唯一真相）：
      · `wait_s <= 0` ⇒ `[]`（**缺省零等待**，行为与 2026-11-08 之前逐字相同）；
      · 顺序走 60 / 120 / 240，累计到 `wait_s` 为止（不足则取剩余，如 `S=100` ⇒ `[60, 40]`）；
      · `wait_s > LOCK_WAIT_MAX_S` ⇒ **先截断到 1800s**（不许无限等：它是"让路",不是"挂起"）。

    `scale`（**只许把它变短**）：自检/演练用（真等 60/120/240 秒没法写进秒级自检），
    取 `ADATA_GATE_LOCK_WAIT_SCALE`；`> 1` 一律按 1 处理 —— **没有任何办法让门禁等得比
    `LOCK_WAIT_PLAN` 更久**（等待不是判据，但也不许被环境变量拿去无限挂）。
    ⚠️ 返回值是**每次等待的秒数**，第 0 次尝试不在里面（拿锁的第一发永不等待）。
    """
    try:
        s = float(wait_s or 0)
    except (TypeError, ValueError):
        s = 0.0
    if s <= 0:
        return []
    s = min(s, LOCK_WAIT_MAX_S)
    plan, total = [], 0.0
    for w in LOCK_WAIT_PLAN:
        if total >= s - 1e-9:
            break
        step = min(float(w), round(s - total, 3))
        if step <= 0:
            break
        plan.append(step)
        total += step
    if scale is None:
        try:
            scale = float(os.environ.get(LOCK_WAIT_SCALE_ENV) or 1)
        except (TypeError, ValueError):
            scale = 1.0
    try:
        scale = float(scale)
    except (TypeError, ValueError):
        scale = 1.0
    scale = min(max(scale, 0.0), 1.0)          # **只许更短**：>1 按 1 处理
    if scale < 1.0:
        plan = [round(w * scale, 3) for w in plan]
    return plan


def _lock_acquire_wait(argv, wait_s, lock_path=None, plan=None, sleep=None,
                       log=None) -> 'tuple[bool, dict, float]':
    """带**有界等待**地取单例锁 → `(got, holder, waited_s)`（`_lock_acquire` 的等待版）。

    · 第一发**不等待**（锁空 ⇒ 立刻拿到，与旧行为零差异）；
    · 被挡 ⇒ 按 `lock_wait_plan(wait_s)` 退避重试（每次重试前打印持有者与进度）；
    · 每次重试都调 `_lock_acquire`（⇒ **陈旧锁自动回收**的语义原样继承）；
    · 等不到 ⇒ 返回 `(False, 最后一个 holder, 实际等待秒数)`，**调用方照旧 rc=4**。

    `plan` / `sleep` / `log` 只给自检注入（真实调用一律缺省）：自检用毫秒级计划验"等了再试、
    等到了就真跑"，不必真等 60/120/240 秒。
    """
    t0 = time.time()
    ok, holder = _lock_acquire(argv, lock_path=lock_path)
    if ok:
        return True, {}, 0.0
    steps = list(lock_wait_plan(wait_s) if plan is None else plan)
    if not steps:
        return False, holder, 0.0
    _lp = log if log is not None else (lambda m: print(m, flush=True))
    _sl = sleep if sleep is not None else time.sleep
    budget = sum(steps)
    for i, w in enumerate(steps, 1):
        _lp(f"⋯ 单例锁仍被占：PID {holder.get('pid')}（{_lock_age_min(holder)}）"
            f" ⇒ 等 {w:.0f}s 后第 {i}/{len(steps)} 次重试"
            f"（累计上限 {budget:.0f}s；**等待期间本进程不持锁、不跑任何域**）")
        _sl(w)
        ok, holder = _lock_acquire(argv, lock_path=lock_path)
        if ok:
            _lp(f"✓ 等到锁（等了 {time.time() - t0:.0f}s）⇒ 本轮开始跑已选域")
            return True, {}, round(time.time() - t0, 1)
    return False, holder, round(time.time() - t0, 1)


# ── `--data-wait S`：门禁启动时**先给数据写方让路**（2026-11-12，老板拍 B：只做"门禁让路"）──
# 🔴 为什么：日更机械有**自己的**锁（`_state\日更\.mech.lock*`，按域键），门禁只认
#   `_state\门禁.lock` —— 两把锁互不相识 ⇒ 02:10 的门禁可以在数据还在写时开跑，整轮读到的
#   是"写到一半"的库；而 b4 又要等门禁 ⇒ 数据/验收互相挤。这里只做**时间上的让路**：
#   · 有活跃写方 ⇒ **等**（有界），不抢、不打断、不改任何判据；
#   · 等待期间同样**不持门禁锁、不跑任何域**；
#   · 等不到 ⇒ **照常继续**（验收不能无限推迟；此时仍只持门禁锁，数据写方不受影响）。
#   ⚠️ 缺省 `--data-wait 0` = 完全旧行为（手工/交互调用不被拖住）；
#      无人值守载体（02:10 / b4）要显式传 `--data-wait`。
#   ⚠️ 排除自己、**自己的父进程**、以及 env `ADATA_MECH_PID` 指定的编排器 pid：
#      b4 由 `日更机械.py` 拉起，父进程正持有 `global` 写锁 —— 那是"我们自己"，不算外部写方。
#      （venv 的 python.exe 是重定向 stub，`os.getppid()` 只到 stub ⇒ 必须靠 env 传 pid。）
MECH_STATE = ROOT / "_state" / "日更"
MECH_LOCK_GLOB = ".mech.lock*"


def mech_lock_holders(exclude_pids=()) -> 'list[dict]':
    """扫 `_state\\日更\\.mech.lock*`，只返回 **pid 还活着** 的持有者（纯读，不改锁）。"""
    out: list = []
    try:
        paths = sorted(MECH_STATE.glob(MECH_LOCK_GLOB))
    except OSError:
        return out
    for p in paths:
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except Exception:                                    # noqa: BLE001
            continue
        try:
            pid = int(doc.get("pid") or 0)
        except (TypeError, ValueError):
            continue
        if pid <= 0 or pid in exclude_pids or not _pid_alive(pid):
            continue
        key = p.name[len(".mech.lock."):] if p.name.startswith(".mech.lock.") else "global"
        out.append({"pid": pid, "key": key,
                    "name": doc.get("name") or doc.get("phase") or "?"})
    return out


def _yield_to_writers(wait_s, *, sleep=None, log=None, holders=None) -> 'tuple[float, list]':
    """给数据写方让路：有活跃写锁就**有界等待**，返回 `(waited_s, 最后看到的 holders)`。

    `holders` / `sleep` / `log` 只给自检注入（真调用一律缺省）。
    """
    try:
        s = float(wait_s or 0)
    except (TypeError, ValueError):
        s = 0.0
    if s <= 0:
        return 0.0, []
    me, parent = os.getpid(), os.getppid()
    # 🆕 2026-11-12：父进程 pid 从 env 拿 —— venv 的 python.exe 是**重定向 stub**，
    # 实测链 = mech-stub → mech-real(持锁) → gate-stub → gate-real，`os.getppid()` 只到 stub，
    # 认不出真正持锁的编排器 ⇒ `日更机械.py` 在每个步骤 env 里传 `ADATA_MECH_PID`。
    try:
        _env_pid = int(os.environ.get("ADATA_MECH_PID") or 0)
    except (TypeError, ValueError):
        _env_pid = 0
    _excl = {me, parent, _env_pid} - {0}
    hs = holders() if holders is not None else mech_lock_holders(_excl)
    if not hs:
        return 0.0, []
    _lp = log if log is not None else (lambda m: print(m, file=sys.stderr, flush=True))
    _sl = sleep if sleep is not None else time.sleep
    t0 = time.time()
    who = ", ".join("PID %d 写锁[%s] %s" % (h["pid"], h["key"], h["name"]) for h in hs)
    _lp(f"⋯ 数据写入进行中：{who} ⇒ 门禁让路，最多等 {s:.0f}s（等待期间不持锁、不跑任何域；"
        f"等不到仍照常继续）")
    while True:
        left = s - (time.time() - t0)
        if left <= 0:
            _lp(f"⋯ 让路等待 {s:.0f}s 用尽，数据仍在写 ⇒ 门禁继续（只持门禁锁，不碰数据写锁）")
            return round(time.time() - t0, 1), hs
        _sl(min(15.0, left))
        hs = holders() if holders is not None else mech_lock_holders(_excl)
        if not hs:
            _lp(f"✓ 数据写方已放锁（让路等了 {time.time() - t0:.0f}s）⇒ 本轮开始跑已选域")
            return round(time.time() - t0, 1), []


def _with_data_yield(data: dict, waited: float, seen: list) -> dict:
    """把「让路读数」并进 envelope 的 `data` —— **只在真让路过时**加两键（DEF-20261112-10 ④）。

    为什么是 5b（不是无条件加）：门禁 `--json` 有既有消费方（编排器/复盘），
    **「不传 `--data-wait` ⇒ 输出逐字节不变」**是更硬的契约；没让路时这两键也没有信息量
    （`0.0`/`[]` 只增噪声）。让路过时消费者能看见「等了多久、最后被谁挡」。
    """
    if waited or seen:
        data["data_waited_s"] = round(float(waited), 1)
        data["data_seen"] = seen
    return data


def _self_test(verbose: bool = False) -> list:
    """门禁侧判据自证（DEF-20261026-23 ②/①）：rc 四态映射、PARTIAL 不冒充失败、红归因。

    为什么门禁也要自检：这一轮改的是**判据的判据**（"什么算失败""这条红是谁造成的"），
    改错会让**所有域**的结论一起错，而且错法很隐蔽（`0 次全绿`照样打得出来）。
    """
    fails, total = [], [0]

    def chk(name, ok, detail=""):
        total[0] += 1
        if verbose:
            print(("  ✓ " if ok else "  ✗ ") + name + (f"   [实际] {detail}" if detail else ""))
        if not ok:
            fails.append(f"{name}   [实际] {detail}")

    # ① 退出码映射（5 例）
    for rc, want in ((0, "PASS"), (RC_PARTIAL, "PARTIAL"), (1, "FAIL"), (2, "bad_args"),
                     (124, "TIMEOUT")):
        chk(f"① verdict_of_rc({rc}) == {want}", verdict_of_rc(rc) == want, verdict_of_rc(rc))

    # ② 整体退出码（4 例；核心：**只有 PARTIAL ⇒ 4，绝不能 0**，失败优先于 PARTIAL）
    cases = [
        ("全绿 ⇒ 0", exit_code_of([], [], []), 0),
        ("只有未跑完 ⇒ 4（不是 0、不是 1）", exit_code_of([], ["x"], []), RC_PARTIAL),
        ("有真失败 ⇒ 1（不许被 4 盖掉）", exit_code_of(["x"], ["y"], []), 1),
        ("--fail-on-warn + WARN ⇒ 1", exit_code_of([], [], ["w"], True), 1),
    ]
    for name, got, want in cases:
        chk("② " + name, got == want, got)

    # ③ 红归因（4 例）：指纹命中才算；命中不了必须落「未知」而不是猜成数据缺口
    _r = classify_red("池库体检", 1, "中证调样公告·详情：本地 389 份，**原始层只有 372 份**")
    chk("③ 池库体检 + 原始层缺口文本 ⇒ 数据未补（并给下一步命令）",
        _r["kind"] == _KIND_DATA_GAP and "补落调样公告" in _r["next"], (_r["kind"], _r["next"]))
    _r = classify_red("池库体检", 1, "Traceback ... KeyError: 'weight'")
    chk("③b 池库体检 + **不是**数据缺口的文本 ⇒ 未知（判据可能失效）",
        _r["kind"] == "未知", _r["kind"])
    _r = classify_red("策略层测试", 1, "FAIL test_x")
    chk("③c 未登记的域 ⇒ 未知（不猜）", _r["kind"] == "未知", _r["kind"])
    _r = classify_red("某域", RC_PARTIAL, "")
    chk("③d rc=4 ⇒ 未跑完（不论文本）", _r["kind"] == _KIND_PARTIAL, _r["kind"])

    # ③e/③f 🔴 2026-11-07 回归（东财归因误判）：**同一个域可以同时有"通过的空批行"与"非负红"**。
    #   事故：`errors` 是东财质检的**整份 JSON**（含全部 45 条，通过的行也在里面），而 A7 通过行的
    #   name 就叫 `em_margin.台账连续空批` ⇒ 旧指纹 `re.compile("空批")` 先命中它，
    #   把 KE-006 签字问题报成「数据未补」，把人指去跑 `东财落地.py`（补不回来的东西）。
    _txt_em = ('{"items": [{"name": "em_margin.台账连续空批", "ok": true, "message": '
               '"台账 27 批（0 行 7 批，均不足连续 2 个交易日）｜阈值：连续 ≥2 交易日空批即红"}, '
               '{"name": "em_margin.非负", "ok": false, "message": '
               "\"负值列 {'rzche': 1}｜台账 A4 条目未生效：KE-006（状态=open）\"}]}")
    _r = classify_red("东财域质检", 1, _txt_em)
    chk("③e 通过的 A7 空批行 + 非负红 ⇒ 归因必须指向**非负**（旧指纹 '空批' 会误报数据未补）",
        _r["kind"] == _KIND_PENDING_SIGN and "负值列" in _r["evidence"]
        and "东财落地" not in _r["next"], (_r["kind"], _r["evidence"][:60], _r["next"][:30]))
    # ③f 反方向：A7 **真红**的措辞（`连续空批 N 个交易日`）仍必须归「数据未补」——
    #    收紧指纹不许把真缺口放走（这条是 ③e 的对照组，缺它就成了"把判据改到永远绿"）。
    _r = classify_red("东财域质检", 1,
                      '{"name": "em_margin.台账连续空批", "ok": false, "message": '
                      '"连续空批 3 个交易日（2026-10-30~2026-11-03）｜台账 27 批中 0 行的 3 批"}')
    chk("③f A7 连续空批**真红** ⇒ 仍归「数据未补」（收紧指纹没把真缺口放走）",
        _r["kind"] == _KIND_DATA_GAP and "东财落地" in _r["next"], (_r["kind"], _r["next"][:40]))

    # ④ 单例锁（2026-10-30，B0）：**用临时锁路径**，不碰真 `_state\门禁.lock`
    #    （否则自检会与正在跑的门禁抢同一把锁，变成"自检随机红"）。
    import tempfile as _tf

    _td = _tf.mkdtemp(prefix="_gate_lock_st_", dir=_SAFE_TMP)
    _lp = Path(_td) / "gate.lock"
    try:
        _ok1, _h1 = _lock_acquire(["probe-1"], lock_path=_lp)
        chk("④ 空锁可获取", _ok1 and _h1 == {}, (_ok1, _h1))
        _ok2, _h2 = _lock_acquire(["probe-2"], lock_path=_lp)
        chk("④b 同进程再取 ⇒ 被挡（活 pid 持有者，单例生效）",
            (not _ok2) and int(_h2.get("pid") or -1) == os.getpid(), _h2)
        chk("④b' 锁内容带 run_id（DEF-20261112-05：被挡方要能对齐是哪一轮）+ ts/argv 仍在",
            bool(_h2.get("run_id")) and str(_h2.get("run_id")) == _current_run_id()
            and bool(_h2.get("ts")) and bool(_h2.get("argv")), _h2)
        _lock_release(lock_path=_lp)
        chk("④c 释放后锁文件消失", not _lp.exists(), _lp.exists())
        # 陈旧锁：写一个**肯定不存在**的 pid，必须能抢占（强杀/断电残留的自愈）
        _lp.write_text(json.dumps({"pid": 999999, "ts": "2000-01-01T00:00:00",
                                   "argv": ["dead"]}, ensure_ascii=False), encoding="utf-8")
        _ok3, _h3 = _lock_acquire(["probe-3"], lock_path=_lp)
        chk("④d 陈旧锁（pid 已死）⇒ 自动清理并接管", _ok3 and _h3 == {}, (_ok3, _h3))
        _lock_release(lock_path=_lp)

        # ── ④e~④k `--wait-lock`：**"没跑"不许静默**（2026-11-08，DEF：夜间 b4 被挡 ⇒ 整晚 0 域）──
        #   要求（老板任务书）：遇锁 ⇒ 退避重试（最多 3 次 / 总等待 ≤8 分钟）；等不到 ⇒ 仍 rc=4
        #   且**明说"未执行任何域"**；等到 ⇒ 真跑。等待期间**不持锁** ⇒ 单写者语义不变。
        #   这里用毫秒级注入计划（`plan`/`sleep`）验机制；**真 60/120/240 秒的现场**由
        #   任务书负例①②在产线路径上实测（见 `工作区\判据整改_20261108\锁重试_20261108.md`）。
        chk("④e `--wait-lock 0`（缺省）⇒ 计划为空 = **与旧行为逐字相同**（立刻放弃）",
            lock_wait_plan(0) == [] and lock_wait_plan(None) == [] and lock_wait_plan(-5) == [],
            (lock_wait_plan(0), lock_wait_plan(None), lock_wait_plan(-5)))
        chk("④f 缺省计划 = 60/120/240（`S=420` 恰好 3 次重试、总等待 420s）",
            lock_wait_plan(420) == [60.0, 120.0, 240.0] and sum(lock_wait_plan(420)) <= LOCK_WAIT_MAX_S,
            lock_wait_plan(420))
        chk(f"④g 计划**有界**：给 5800s 也只到 {LOCK_WAIT_MAX_S:.0f}s 上限（不许无限挂）",
            sum(lock_wait_plan(5800)) <= LOCK_WAIT_MAX_S + 1e-6
            and lock_wait_plan(5800) == lock_wait_plan(LOCK_WAIT_MAX_S),
            (lock_wait_plan(5800), LOCK_WAIT_MAX_S))
        chk("④g' 4800s 预算**不被静默截断**（DEF-20261112-05：b4 传 4800 ⇒ 计划必须凑满 4800；"
            "3600 ⇒ 3600，不是 1800）",
            sum(lock_wait_plan(4800)) == 4800.0 and sum(lock_wait_plan(3600)) == 3600.0,
            (sum(lock_wait_plan(4800)), sum(lock_wait_plan(3600))))
        chk("④h 不足一次的预算照给（`S=30` ⇒ [30]；`S=100` ⇒ [60,40]，不是空计划）",
            lock_wait_plan(30) == [30.0] and lock_wait_plan(100) == [60.0, 40.0],
            (lock_wait_plan(30), lock_wait_plan(100)))
        # ④h' 缩短倍率**只许更短**（自检/演练用；同样一条也不许把门禁挂得更久）
        chk("④h' 倍率只能缩短：scale=2 按 1 处理（不许变长）；scale=0.01 ⇒ 0.6/1.2/2.4",
            lock_wait_plan(420, scale=2) == [60.0, 120.0, 240.0]
            and lock_wait_plan(420, scale=0.01) == [0.6, 1.2, 2.4]
            and lock_wait_plan(420, scale=-1) == [0.0, 0.0, 0.0],
            (lock_wait_plan(420, scale=2), lock_wait_plan(420, scale=0.01)))
        # ④i **等不到 ⇒ 不执行、且如实报等待时长与持有者**（不是"以为跑过了"）
        _lp.write_text(json.dumps({"pid": os.getpid(), "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                                   "argv": ["holder"]}, ensure_ascii=False), encoding="utf-8")
        _seen = []
        _okw, _hw, _ww = _lock_acquire_wait(
            ["probe-w1"], 0.3, lock_path=_lp, plan=[0.05, 0.05], sleep=lambda s: None,
            log=_seen.append)
        chk("④i 等锁超时 ⇒ got=False + 报持有者 + 真等待时长（调用方据此 rc=4 且说'未执行任何域'）",
            _okw is False and int(_hw.get("pid") or -1) == os.getpid()
            and len(_seen) == 2 and any("不跑任何域" in m for m in _seen),
            (_okw, _hw.get("pid"), len(_seen)))
        # ④j **等到就真跑**：持锁进程到点放锁（真子进程删锁文件）⇒ 第 2 次重试拿到锁
        _lp.write_text(json.dumps({"pid": os.getpid(), "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                                   "argv": ["holder"]}, ensure_ascii=False), encoding="utf-8")
        import subprocess as _spw
        _releaser = _spw.Popen([sys.executable, "-c",
                                "import time,sys;time.sleep(0.4);"
                                "import pathlib;pathlib.Path(sys.argv[1]).unlink(missing_ok=True)",
                                str(_lp)])
        _okw2, _hw2, _ww2 = _lock_acquire_wait(["probe-w2"], 5, lock_path=_lp, plan=[1.2],
                                               sleep=time.sleep, log=lambda _m: None)
        _releaser.wait(timeout=30)
        chk("④j 锁被释放后重试**成功** ⇒ got=True（负例②：等到锁就得真跑，不是空转）",
            _okw2 is True and _hw2 == {} and _ww2 >= 0.4, (_okw2, _ww2))
        # ④l~④o 数据让路（2026-11-12，老板拍 B：**只做门禁让路**，门禁与数据写锁互不相识）
        _h1 = {"pid": os.getpid(), "key": "ashare", "name": "ingest"}
        _logs = []
        _w0, _s0 = _yield_to_writers(0, holders=lambda: [_h1], log=_logs.append)
        chk("④l `--data-wait 0`（缺省）⇒ **零等待** = 手工调用不被数据锁拖住",
            _w0 == 0.0 and _s0 == [] and _logs == [], (_w0, _s0, _logs))
        _calls = {"n": 0}

        def _hold():
            _calls["n"] += 1
            return [_h1] if _calls["n"] <= 2 else []

        _w1, _s1 = _yield_to_writers(5, holders=_hold, sleep=lambda _s: None, log=_logs.append)
        chk("④m 数据写方放锁后 ⇒ 让路结束并真跑（等到就返回、不空转）",
            _s1 == [] and _calls["n"] >= 3 and any("数据写入进行中" in m for m in _logs),
            (_w1, _calls["n"]))
        _w2, _s2 = _yield_to_writers(0.05, holders=lambda: [_h1], sleep=time.sleep,
                                     log=_logs.append)
        chk("④n 数据写方一直在 ⇒ **有界**返回（等不到也照常继续，不无限挂）",
            0.04 <= _w2 <= 1.0 and _s2 == [_h1], (_w2, _s2))
        # ④o 真读锁文件：自己 pid 的锁**必须排除**（否则 b4 会被它爹的 global 锁挡住）；
        #    不排除时能解析出域键（证明 glob/JSON 解析没坏）。
        _md = Path(_td) / "mech"
        _md.mkdir()
        (_md / ".mech.lock.ashare").write_text(
            json.dumps({"pid": os.getpid(), "name": "probe"}, ensure_ascii=False), encoding="utf-8")
        _orig_state = globals().get("MECH_STATE")
        try:
            globals()["MECH_STATE"] = _md
            _ex = mech_lock_holders({os.getpid(), os.getppid()})
            _all = mech_lock_holders(set())
        finally:
            globals()["MECH_STATE"] = _orig_state
        chk("④o 扫 `.mech.lock*`：自己/父进程**排除**（b4 不被自己爹挡）· 别人的锁能认出域键",
            _ex == [] and len(_all) == 1 and _all[0]["key"] == "ashare"
            and _all[0]["name"] == "probe", (_ex, _all))
        # ④p env 豁免的真实形态：b4 的爹持 global 锁、pid 经 `ADATA_MECH_PID` 传进来 ⇒ 不算外部写方；
        #     不设 env ⇒ 同一个锁必须被认成外部写方（否则 b4 会一直让路到预算用尽）。
        _fake_pid = 424242
        (_md / ".mech.lock.global").write_text(
            json.dumps({"pid": _fake_pid, "name": "mech-self"}, ensure_ascii=False), encoding="utf-8")
        _orig_alive = globals()["_pid_alive"]
        _orig_env = os.environ.get("ADATA_MECH_PID")
        _logs2 = []
        try:
            globals()["_pid_alive"] = lambda pid: int(pid) == _fake_pid
            globals()["MECH_STATE"] = _md
            os.environ.pop("ADATA_MECH_PID", None)
            _w3, _s3 = _yield_to_writers(0.05, sleep=lambda _s: None, log=_logs2.append)
            os.environ["ADATA_MECH_PID"] = str(_fake_pid)
            _w4, _s4 = _yield_to_writers(0.05, sleep=lambda _s: None, log=_logs2.append)
        finally:
            globals()["_pid_alive"] = _orig_alive
            globals()["MECH_STATE"] = _orig_state
            if _orig_env is None:
                os.environ.pop("ADATA_MECH_PID", None)
            else:
                os.environ["ADATA_MECH_PID"] = _orig_env
        chk("④p env `ADATA_MECH_PID` = 持锁编排器 ⇒ **不算外部写方**（b4 不被自己爹挡）；"
            "不设 env ⇒ 认成外部写方",
            _s3 and _s3[0]["pid"] == _fake_pid and _s4 == [], (_s3, _s4, _w3, _w4))
        # ④q（2026-12-02，DEF-20261112-10 ④）：让路读数**只在真让路过时**进 envelope（5b）——
        #     不传 `--data-wait` 时输出必须逐字节不变；真让路过时要能看见"等了多久、被谁挡"。
        _d_no = _with_data_yield({"x": 1}, 0.0, [])
        _d_yes = _with_data_yield({"x": 1}, 2.5, [{"pid": 42, "key": "crypto", "name": "n"}])
        chk("④q 让路读数 5b：没让路 ⇒ **不加键**（输出逐字节不变）；让路过 ⇒ "
            "data_waited_s/data_seen 两键齐、原键不动",
            _d_no == {"x": 1} and _d_yes["data_waited_s"] == 2.5
            and _d_yes["data_seen"][0]["pid"] == 42 and _d_yes["x"] == 1,
            (_d_no, _d_yes))
        _lock_release(lock_path=_lp)
    finally:
        import shutil as _sh

        _sh.rmtree(_td, ignore_errors=True)

    # ⑤ 域分档（B1，2026-10-30）：分档缺一 = 该域**永远被静默跳过**（"没跑"伪装成"通过"），
    #    所以这些断言是"防假绿"的一部分，不是配置检查。
    _miss = [g[0] for g in GATES if g[0] not in DOMAIN_CLASS]
    chk("⑤ 每个 GATES 域都有分档（缺一 ⇒ I5 判红）", not _miss, _miss[:5])
    _badval = {n: c for n, c in DOMAIN_CLASS.items() if c not in CLASSES}
    chk("⑤b 分档值都在合法集里", not _badval, list(_badval.items())[:3])
    chk("⑤c 未登记域名 ⇒ 'unknown'（不猜成某一类）",
        _class_of("__no_such_domain__") == "unknown", _class_of("__no_such_domain__"))
    _sec_domains = _domains_by_class(CLASS_SETS["sec"])
    chk("⑤d `--sec` 派生 == 全部 struct 域（档位唯一真相在 CLASS_SETS）",
        _sec_domains == [g[0] for g in GATES if _class_of(g[0]) == "struct"],
        len(_sec_domains))
    chk("⑤e `--dev` 是 `--sec` 的超集（改代码不许比改文档跑得更少）",
        set(_domains_by_class(CLASS_SETS["sec"])) <= set(_domains_by_class(CLASS_SETS["dev"])),
        (len(_sec_domains), len(_domains_by_class(CLASS_SETS["dev"]))))
    # ⑤f 🔴 2026-11-07（变严）：**僵尸进程必须在开发收尾档里**。
    #    「进程泄漏」是开发/夜间轮次最该抓的自我污染形态，而 `--dev` 只跑 struct+code；
    #    它原先挂在 `external`（只 `--full` 跑）⇒ 2026-11-06 一个僵尸 grep 存活 7.6h 才被发现。
    chk("⑤f `--dev` 档必须包含「孤儿进程」（否则开发收尾看不见僵尸进程）",
        "孤儿进程" in _domains_by_class(CLASS_SETS["dev"]), _class_of("孤儿进程"))

    # ⑥ JSON 优先（B2，2026-10-30）：**只许加严、不许洗白**。这四条钉住四个方向。
    _rc, _v, _w, _s, _n = decide_verdict(0, {"verdict": "FAIL"}, False, False)
    chk("⑥ rc=0 但 JSON 说 FAIL ⇒ 判红（域自报比 rc 细）", _rc == 1 and _v == "FAIL", (_rc, _v, _n))
    _rc, _v, _w, _s, _n = decide_verdict(1, {"verdict": "PASS"}, False, False)
    chk("⑥b rc=1 但 JSON 说 PASS ⇒ **仍判失败**（rc 是硬信号，不许被洗白）",
        _rc == 1 and _v == "FAIL", (_rc, _v))
    _rc, _v, _w, _s, _n = decide_verdict(0, {"verdict": "WARN"}, False, False)
    chk("⑥c rc=0 + JSON WARN ⇒ 标 WARN（判读列要看得见）", _w is True and _v == "PASS", (_w, _v))
    _rc, _v, _w, _s, _n = decide_verdict(0, {}, False, False)
    chk("⑥d 没有 envelope ⇒ 零行为变化（退回文本判读）",
        (_rc, _v, _w, _s, _n) == (0, "PASS", False, False, ""), (_rc, _v, _w, _s, _n))
    _j = scan_json_verdict('人读一行\n{"schema": 1, "ok": true, "data": {"verdict": "PASS"}}\nstderr 尾巴')
    chk("⑥e envelope 不在末行（stderr 排在后面）也找得到", _j.get("verdict") == "PASS", _j)

    # ⑦ 轻档命令（B3b，2026-10-30）：四条钉死"什么时候用轻档、什么时候绝不许用"
    _g5 = ("X域", ["full"], ".", "x", True)
    _g6 = ("Y域", ["full"], ".", "y", True, ["quick"])
    chk("⑦ 全量档 ⇒ 用完整 argv", pick_argv(_g5, False) == ["full"], pick_argv(_g5, False))
    chk("⑦b 开发档 + 声明轻档 ⇒ 用 quick argv", pick_argv(_g6, True) == ["quick"], pick_argv(_g6, True))
    chk("⑦c 开发档 + 未声明轻档 ⇒ 仍用完整 argv", pick_argv(_g5, True) == ["full"], pick_argv(_g5, True))
    # 🆕 2026-11-10（拍板④）：第 7 项「全量档追加参数」的两条边界
    _g7 = ("D", ["x.py", "--json"], "cwd", "why", True, ["x.py", "--no-uniq", "--json"],
           ["--full"])
    chk("⑦e **全量档 + 第 7 项（全量追加）⇒ argv 末尾带 `--full`**（P0-4 的接线判据）",
        pick_argv(_g7, False, True) == ["x.py", "--json", "--full"],
        pick_argv(_g7, False, True))
    chk("⑦f **快档（sec/dev/affect）+ 第 7 项 ⇒ 不许追加**（否则每次交付白等 5 分钟）",
        pick_argv(_g7, True, False) == ["x.py", "--no-uniq", "--json"],
        pick_argv(_g7, True, False))
    chk("⑦g `--only` 档（非轻档但也不是 --full）⇒ **不许追加**（老板原话：只在 `--full` 档跑）",
        pick_argv(_g7, False, False) == ["x.py", "--json"],
        pick_argv(_g7, False, False))
    chk("⑦d **全量档 + 声明轻档 ⇒ 仍用完整**（交付档覆盖不减）",
        pick_argv(_g6, False) == ["full"], pick_argv(_g6, False))

    # ⑨ 入口档位（2026-11-03 老板令：「改到哪个就跑哪个」）—— **无旗标不再等于全量**。
    #    🔴 这组就是"能变红的自证"：谁把 `main` 的默认改回全量（或把 `_tier is None` 当 full），
    #       ⑨ 立刻红；谁把 `--affect` 的多路径改回单组，⑩b 立刻红。
    _t, _e = resolve_tier()
    chk("⑨ 无档位 ⇒ 拒绝（不许默认跑全量）", _t is None and "没给档位" in _e, (_t, _e))
    _t, _e = resolve_tier(full=True)
    chk("⑨b `--full` ⇒ full（全量仍可跑，只是必须显式）", _t == "full" and not _e, (_t, _e))
    _t, _e = resolve_tier(sec=True, dev=True)
    chk("⑨c `--sec` 与 `--dev` 互斥", _t is None and "互斥" in _e, (_t, _e))
    _t, _e = resolve_tier(full=True, dev=True)
    chk("⑨d `--full` 与 `--dev` 互斥", _t is None and "互斥" in _e, (_t, _e))
    _t, _e = resolve_tier(full=True, affect=[["scripts/v2/质检/门禁.py"]])
    chk("⑨e `--affect` 与 `--full` 互斥（影响面自己就决定跑哪些域）",
        _t is None and "互斥" in _e, (_t, _e))
    _t, _e = resolve_tier(affect=[["scripts/v2/质检/门禁.py"]])
    chk("⑨f `--affect` ⇒ affect（★ 默认档）", _t == "affect" and not _e, (_t, _e))
    _t, _e = resolve_tier(only="复盘域")
    chk("⑨g `--only` ⇒ only（单域仍需可用：03:00 复盘任务靠它）", _t == "only" and not _e, (_t, _e))

    # ⑩ `--affect` 多路径（2026-11-03 修）：**每条都要进影响面**，空/不存在路径 fail-closed。
    _ap = _build_parser()
    _pa = _ap.parse_args(["--affect", "a.py", "b.py", "c.py"])
    chk("⑩ `--affect a b c` ⇒ 3 条路径", len(flatten_affect(_pa.affect)) == 3, flatten_affect(_pa.affect))
    _pa = _ap.parse_args(["--affect", "a.py", "--affect", "b.py", "c.py"])
    chk("⑩b 重复给 `--affect` ⇒ 两组都生效（旧写法只留最后一组 = 静默漏跑）",
        flatten_affect(_pa.affect) == ["a.py", "b.py", "c.py"], flatten_affect(_pa.affect))
    _pa = _ap.parse_args(["--full", "--yes"])
    chk("⑩c `--full --yes` ⇒ 解析成功且 full/yes 都为真", _pa.full and _pa.yes, (_pa.full, _pa.yes))
    _pa = _ap.parse_args(["--fast"])
    _t, _e = resolve_tier(sec=_pa.sec, dev=_pa.dev, full=_pa.full, affect=_pa.affect, only=_pa.only)
    chk("⑩d `--fast` 单独给 ⇒ 仍算无档位（历史旗标 ≈ 全量，必须被拒）", _t is None, (_t, _e))
    _bad = affect_path_errors(["", "  ", "_state/__no_such_affect_path__.py"])
    chk("⑩e `--affect` 空路径/不存在路径 ⇒ 一律报错（fail-closed，不当'没有影响'）",
        len(_bad) == 3, _bad)
    chk("⑩f `--affect` 真实存在路径 ⇒ 不报错",
        affect_path_errors([str(Path(__file__).resolve())]) == [], "")
    # ⑩g（2026-12-02，worktree 双根缺口）：相对路径必须**同时认 CODE_ROOT 与 ROOT**。
    #   病灶：只认 CODE_ROOT ⇒ 主仓老文件在车道里被判「不存在」；只认 ROOT ⇒ 车道新文件验不了。
    #   负例 = 把候选缩回单个根 ⇒ 对应那条**必红**（下面两个断言各自钉一边）。
    import tempfile as _tf2

    _td2 = Path(_tf2.mkdtemp(prefix="gate_droot_"))
    try:
        (_td2 / "scripts" / "v2" / "质检").mkdir(parents=True)
        (_td2 / "scripts" / "v2" / "质检" / "_probe_new_in_code_root.py").write_text("x\n", encoding="utf-8")
        _orig_cr, _orig_root = globals()["CODE_ROOT"], globals()["ROOT"]
        try:
            globals()["CODE_ROOT"] = _td2            # 模拟"车道"（只在这里有那个新文件）
            globals()["ROOT"] = ROOT                 # 数据根仍是主仓
            _e_new = affect_path_errors(["scripts/v2/质检/_probe_new_in_code_root.py"])
            _e_main = affect_path_errors(["scripts/v2/质检/门禁.py"])   # 只在主仓有的老文件
            globals()["CODE_ROOT"] = _orig_root      # 缩回单根 ⇒ 车道新文件必须判不存在
            _e_red = affect_path_errors(["scripts/v2/质检/_probe_new_in_code_root.py"])
        finally:
            globals()["CODE_ROOT"], globals()["ROOT"] = _orig_cr, _orig_root
            import shutil as _sh2
            _sh2.rmtree(_td2, ignore_errors=True)
        chk("⑩g 双根：车道新文件（只在 CODE_ROOT）与主仓老文件（只在 ROOT）**都**能过；"
            "缩回只认 ROOT ⇒ 车道新文件必须红（负例）",
            _e_new == [] and _e_main == [] and len(_e_red) == 1, (_e_new, _e_main, _e_red))
    except Exception as _e2:                        # noqa: BLE001 —— 自检不许因夹具异常崩
        chk("⑩g 双根：夹具可建（否则上面的断言无效）", False, repr(_e2))
    # ⚠️ 逃生阀 `ADATA_GATE_ALLOW_FULL=1` 会让 `confirm_full` 一律通过 ⇒ 自检期间先摘掉它，
    #    否则"开着逃生阀跑自检"会得到假红（自检不许被环境变量污染）。
    _env_full = os.environ.pop("ADATA_GATE_ALLOW_FULL", None)
    try:
        chk("⑩g 非 tty 且无 `--yes` ⇒ 拒绝（问不出来不当同意）",
            confirm_full(False, tty=False) == (False, "非 tty（问不出来）且没给 --yes"),
            confirm_full(False, tty=False))
        chk("⑩h tty 下答 no ⇒ 拒绝；答 yes ⇒ 通过",
            confirm_full(False, ask=lambda _q: "no", tty=True)[0] is False
            and confirm_full(False, ask=lambda _q: "yes", tty=True)[0] is True,
            (confirm_full(False, ask=lambda _q: "no", tty=True),
             confirm_full(False, ask=lambda _q: "yes", tty=True)))
        chk("⑩i `--yes` ⇒ 直接通过（无人值守脚本的唯一合法全量入口）",
            confirm_full(True)[0] is True, confirm_full(True))
    finally:
        if _env_full is not None:
            os.environ["ADATA_GATE_ALLOW_FULL"] = _env_full

    # ⑧ `ok=false` 但 `rc=0`（域自报"判据不干净、但我选择不拦人"）⇒ 标 WARN，**不判红**（B2 补）
    _r, _v, _w, _s, _n = decide_verdict(0, {}, False, False, env_ok=False)
    chk("⑧ rc=0 + ok=false + 无 verdict ⇒ 标 WARN（判读列必须看得见）",
        _w is True and _v == "PASS" and _r == 0, (_r, _v, _w))
    _r, _v, _w, _s, _n = decide_verdict(1, {}, False, False, env_ok=False)
    chk("⑧b rc=1 + ok=false ⇒ 仍是 FAIL（不重复判 WARN）",
        _r == 1 and _v == "FAIL" and _w is False, (_r, _v, _w))
    _r, _v, _w, _s, _n = decide_verdict(0, {}, False, False, env_ok=True)
    chk("⑧c rc=0 + ok=true ⇒ 不标 WARN（零变化）", _w is False and _v == "PASS", (_r, _v, _w))

    # ⑪ `_state\tmp` 回收**记账**（2026-11-04，DEF-20261103-15）——
    #    这组就是"能变红的回归"：谁能把 `_sweep_tree` 改回
    #    `shutil.rmtree(ignore_errors=True)` + 无条件 `reclaimed += 1`，
    #    ⑪c/⑪d（真删成功数 / 删失败数）立刻红；谁能把 junction 保护摘掉，⑪k 红。
    #    ⚠️ 为什么不用真 ACL 夹具造"删不掉"：**本机实测**（2026-11-04）
    #    对自己名下目录 `icacls /deny <user>:(DC)` 之后 `rmtree` 仍能删成功（DC 只拦子项），
    #    真正删不掉的是 `Everyone:(I)(CI)(DENY)(DC)` + 非属主的 306 个历史目录 ——
    #    那种夹具不可重复造 ⇒ 用**注入 deleter**（确定性）+ **本进程持句柄**（真 Windows 失败路径）。
    _sf = _sweep_selftest()
    for _msg in _sf:
        chk("⑪ " + _msg, False, _msg)
    chk("⑪ 回收记账自证（真删成功才计数 / 失败归因 / 账要平 / 被占用的不强删 / junction 不穿透）",
        not _sf, "见上 ⚠️ 明细")
    # ⑪k junction 保护：junction 一律不删（穿透会删掉 G 盘归档实体）
    #     夹具：`sweep_zone\link` → `target\`（目标在**扫描区外**）。
    #     `now` 推后 ⇒ 两个条目都算"旧" ⇒ junction 若被穿透，`target\keep.bin` 会消失。
    _jbase = Path(_SAFE_TMP) / f"_sweep_junction_{os.getpid()}"
    try:
        _zone = _jbase / "sweep_zone"
        _tgt = _jbase / "target"
        _zone.mkdir(parents=True, exist_ok=True)
        _tgt.mkdir(parents=True, exist_ok=True)
        (_tgt / "keep.bin").write_bytes(b"x")
        _link = _zone / "link"
        _made = False
        try:                                        # Windows 建 junction；失败就跳过（不算红）
            import _winapi                          # noqa: PLC0415
            _winapi.CreateJunction(str(_tgt), str(_link))
            _made = True
        except Exception:                           # noqa: BLE001
            _made = False
        if _made:
            _st = _sweep_tree(_zone, 7, now=time.time() + 30 * 86400)
            chk("⑪k junction 不计入回收、也没被穿透（`skipped_reparse`，目标文件仍在）",
                _st["skipped_reparse"] == 1 and _st["reclaimed"] == 0 and _st["failed"] == 0
                and (_tgt / "keep.bin").is_file(),
                (_st["skipped_reparse"], _st["reclaimed"], _st["failed"],
                 (_tgt / "keep.bin").is_file()))
        else:
            chk("⑪k junction 保护（本机建不出 junction ⇒ 本项未验，不是通过）", True,
                "SKIP：CreateJunction 不可用")
    except Exception as _e:                         # noqa: BLE001
        chk("⑪k junction 保护夹具异常", False, f"{type(_e).__name__}: {_e}")
    finally:
        try:
            import shutil as _shj
            _shj.rmtree(_jbase, ignore_errors=True)
        except Exception:                           # noqa: BLE001
            pass
    # ⑫ 逐域进度行（2026-11-08 加，`IMP-20261102-15`）—— 三例：开始/通过/失败各一形态，
    #    **符号必须与末尾结果表同一套**（✓/✗/⋯），否则人读会以为进度和结果对不上。
    chk("⑫ 进度行·开始 = `[i/N] ▶ 域名`",
        _progress_line(3, 77, "会话异常", "start") == "[3/77] ▶ 会话异常",
        _progress_line(3, 77, "会话异常", "start"))
    chk("⑫b 进度行·通过 = `[i/N] ✓ 域名 12.3s`",
        _progress_line(3, 77, "会话异常", "ok", 12.34) == "[3/77] ✓ 会话异常 12.3s",
        _progress_line(3, 77, "会话异常", "ok", 12.34))
    chk("⑫c 进度行·失败/未跑完 = ✗ / ⋯（与结果表同符号）",
        _progress_line(1, 2, "x", "fail", 0.4).startswith("[1/2] ✗ x")
        and _progress_line(1, 2, "x", "partial", 0.4).startswith("[1/2] ⋯ x"),
        (_progress_line(1, 2, "x", "fail", 0.4), _progress_line(1, 2, "x", "partial", 0.4)))
    # ⑬ 复用当日已跑（2026-11-12，老板拍 C + 加强一）：**三种形态各一条**，
    #    并且第一条必须证明"不是恒真"（第二个用例同一份 run 只因 start 早于数据写就不复用）。
    _day = "2026-11-12"
    _w = WATER_DOMAIN
    _base = {"argv": ["--full", "--yes"], "finish_rc": 1,
             "start_ts": "2026-11-12T02:13:09+08:00", "finish_ts": "2026-11-12T03:29:01+08:00",
             "doms": {_w: (0, "ts"), "域A": (0, "ts"), "域B": (1, "ts"),
                      **{f"域{i}": (0, "ts") for i in range(40)}},
             "concl": {"域A": "PASS", "域B": "FAIL 某事", _w: "全部 PASS｜WARN：fin"},
             "secs": {"域A": 1.0, "域B": 2.0, _w: 9.8}, "errors": {}, "repro": {},
             "blocked": 0, "blocked_ts": None, "dur_ms": 4552500}
    _rid1, _why1 = _reuse_candidate({"R1": _base}, _day, 0.0, _w)
    chk("⑬a 复用·命中：今天 + 已 finish + ≥40 域 + 含「数据水位（九域）」+ start 晚于数据写 ⇒ 复用",
        _rid1 == "R1", (_rid1, _why1))
    _rid2, _why2 = _reuse_candidate({"R1": _base}, _day,
                                    _iso_epoch("2026-11-12T03:00:00+08:00"), _w)
    chk("⑬b 复用·**不复用**（负例）：同一份 run，只因 start 早于最后一次数据写 ⇒ 不复用"
        "（否则增量数据没被这轮门禁验过）",
        _rid2 is None and "start 早于" in _why2, (_rid2, _why2))
    _no_water = dict(_base)
    _no_water["doms"] = {"域A": (0, "ts"), **{f"域{i}": (0, "ts") for i in range(45)}}
    _rid3, _why3 = _reuse_candidate({"R3": _no_water}, _day, 0.0, _w)
    chk("⑬c 复用·**不复用**（负例）：全量但**不含数据水位域** ⇒ 不复用（加强一：水位必须当场重跑）",
        _rid3 is None and "不含" in _why3, (_rid3, _why3))
    _half = dict(_base)
    _half["doms"] = {f"域{i}": (0, "ts") for i in range(20)}
    _half["doms"][_w] = (0, "ts")
    _rid4, _why4 = _reuse_candidate({"R4": _half}, _day, 0.0, _w)
    chk("⑬d 复用·**不复用**（负例）：域数 20 < 40 ⇒ 不算全量档（半轮 rc 不可信）",
        _rid4 is None and "域数" in _why4, (_rid4, _why4))

    # ⑬e/⑬f 收尾结论落盘（2026-11-12，DEF-20261112-06）：**stdout 挂了也不许丢 69 分钟的结论**。
    #   现状（修前）现场：80 个域跑完 ⇒ 打印收尾表时 `OSError(22)` 冒出 ⇒ 整轮 rc=3、无任何文件。
    #   这里用同一把"坏 stdout"夹具把两条出口（人读 / --json）都钉死。
    import shutil as _shutil
    import tempfile as _tempfile

    class _BadOut:
        encoding = "utf-8"

        def write(self, _t):
            raise OSError(22, "Invalid argument")

        def flush(self):
            pass

        def isatty(self):
            return False

    _sd_old = os.environ.get("ADATA_GATE_SUMMARY_DIR")
    _sd = Path(_tempfile.mkdtemp(prefix="gate-sum-"))
    os.environ["ADATA_GATE_SUMMARY_DIR"] = str(_sd)
    _rows_fix = [("假域A", 0, 1.2, "夹具", "tail-a", False, False, "PASS"),
                 ("假域B", 1, 2.3, "夹具", "tail-b", False, False, "FAIL")]
    _old_out = sys.stdout
    _rc_e, _exc_e, _dom_e, _file_e = None, "", None, False
    try:
        sys.stdout = _BadOut()
        _rc_e = emit_summary(_rows_fix, [("假域B", 1, "traceback")], [], [], tier="only",
                             argv=["门禁.py", "--only", "夹具"], exit_code=1,
                             as_json=False)
    except BaseException as _ex:                          # noqa: BLE001
        _exc_e = f"{type(_ex).__name__}: {_ex}"
    finally:
        sys.stdout = _old_out
    _files = sorted(_sd.glob("*.json"))
    if _files:
        _file_e = True
        try:
            _dom_e = len(json.loads(_files[0].read_text(encoding="utf-8")).get("domains") or [])
        except Exception:                                 # noqa: BLE001
            _dom_e = -1
    chk("⑬e stdout 写失败（OSError 22）⇒ 不抛、rc∉{3}、结论仍落盘且域数=2（DEF-20261112-06）",
        _exc_e == "" and _rc_e == 1 and _file_e and _dom_e == 2,
        (_exc_e, _rc_e, [f.name for f in _files], _dom_e))
    _rc_j, _exc_j = None, ""
    try:
        sys.stdout = _BadOut()
        _rc_j = emit_summary(_rows_fix, [], [], [], tier="only",
                             argv=["门禁.py", "--json"], exit_code=0,
                             as_json=True, payload={"schema": 1, "ok": True})
    except BaseException as _ex:                          # noqa: BLE001
        _exc_j = f"{type(_ex).__name__}: {_ex}"
    finally:
        sys.stdout = _old_out
    _j = sorted(_sd.glob("*.json"))
    chk("⑬f `--json` 分支同样先落盘（stdout 挂掉仍有文件；单 §3-1 两条路都不写文件）",
        _exc_j == "" and _rc_j == 0 and bool(_j),
        (_exc_j, _rc_j, [f.name for f in _j]))
    if _sd_old is None:
        os.environ.pop("ADATA_GATE_SUMMARY_DIR", None)
    else:
        os.environ["ADATA_GATE_SUMMARY_DIR"] = _sd_old
    _shutil.rmtree(_sd, ignore_errors=True)

    # ⑭ 失败域「完整内层 stdout」落盘（2026-11-19，Lead 立项）：
    #   钉三件事 —— ① rc≠0 的域确实留了**全文**（不是末 15 行）；② 人读摘要给出路径；
    #   ③ **反向控制**：全绿轮不产生任何 .log（别把目录堆满）。撤掉落盘逻辑 ⇒ ⑭ 必须红。
    _dlg_old = os.environ.get("ADATA_GATE_SUMMARY_DIR")
    _dlg = Path(_tempfile.mkdtemp(prefix="gate-dlog-"))
    os.environ["ADATA_GATE_SUMMARY_DIR"] = str(_dlg)
    _dlg_txt = "".join(f"行{i:04d} ⇒ 目标「judge#{i}」rc=1\n" for i in range(200))   # ≈ 6KB
    _dlg_name = "判据自检（汇总）/带 空格"
    _dlg_p = _persist_domain_log("20260101-000000-1", _dlg_name, _dlg_txt)
    _dlg_ok = bool(_dlg_p) and _dlg_p.exists() and len(_dlg_p.read_text(encoding="utf-8")) > 500
    _dlg_slug = _dlg_p.name if _dlg_p else ""
    chk("⑭a 失败域全文落盘：`<结论目录>/<runId>/<域slug>.log` 存在且 >500 字符（不是末 15 行）",
        _dlg_ok and bool(_dlg_p) and _dlg_p.parent.name == "20260101-000000-1"
        and "/" not in _dlg_slug and " " not in _dlg_slug and _dlg_slug.endswith(".log"),
        (_dlg_ok, _dlg_slug))
    _old_out14 = sys.stdout

    class _Cap:
        encoding = "utf-8"

        def __init__(self):
            self.buf = []

        def write(self, t):
            self.buf.append(t)

        def flush(self):
            pass

        def isatty(self):
            return False

    _cap14 = _Cap()
    _dlg_out, _dlg_n0 = "", 0
    try:
        _FAIL_LOGS.clear()
        _FAIL_LOGS[_dlg_name] = str(_dlg_p)
        sys.stdout = _cap14
        _print_human_summary([(_dlg_name, 1, 1.0, "夹具", "tail", False, False, "FAIL")],
                             [(_dlg_name, 1, "traceback")], [], [],
                             fast=False, fail_on_warn=False, tier="only")
        _dlg_out = "".join(_cap14.buf)
        _dlg_n0 = len(list(_dlg.glob("*/*.log")))          # 绿轮前的 .log 计数
    finally:
        sys.stdout = _old_out14
    chk("⑭b 人读摘要给出落盘路径（`完整输出：<路径>` 且路径与文件一致）",
        ("完整输出：" in _dlg_out) and (str(_dlg_p) in _dlg_out), _dlg_out[-160:])
    _cap14b = _Cap()
    _dlg_n1 = _dlg_n0
    _dlg_green = ""
    try:
        _FAIL_LOGS.clear()
        sys.stdout = _cap14b
        _print_human_summary([("假绿域", 0, 0.4, "夹具", "PASS", False, False, "PASS")],
                             [], [], [], fast=False, fail_on_warn=False, tier="only")
        _dlg_green = "".join(_cap14b.buf)
        _dlg_n1 = len(list(_dlg.glob("*/*.log")))
    finally:
        sys.stdout = _old_out14
    chk("⑭c 反向控制：全绿轮不打路径行、也**不产生**任何 .log（.log 数不变）",
        ("完整输出：" not in _dlg_green) and ("全部门禁通过" in _dlg_green) and _dlg_n1 == _dlg_n0,
        (_dlg_n0, _dlg_n1, _dlg_green[-80:]))
    # ⑭d/⑭e 复用域（`--reuse-today`）的 `log_path` 语义（2026-11-19，Lead 定）：
    #   复用域本轮**没有**内层输出 ⇒ 只能指"它上一次真跑"的那份；取不到 ⇒ None + 人读写
    #   「复用，无本轮输出」。**绝不新造空文件**（空文件看起来像"跑过且没输出"，比缺更糟）。
    _rrid = "20260101-000000-9"
    _rname = "复用域A"
    _rp = _dlg / _rrid / f"{_domain_slug(_rname)}.log"
    _rp.parent.mkdir(parents=True, exist_ok=True)
    _rp.write_text("复用域A 上一次的输出\n", encoding="utf-8")
    _n_before14 = len(list(_dlg.rglob("*.log")))
    _got_hit = _reuse_log_path(_rrid, _rname)
    _got_miss = _reuse_log_path("19990101-000000-0", _rname)
    _n_after14 = len(list(_dlg.rglob("*.log")))
    chk("⑭d 复用域 log_path：有 ⇒ 指向真实文件；无 ⇒ None（**且不新造任何文件/目录**）",
        _got_hit == str(_rp) and _rp.is_file() and _got_miss is None
        and _n_after14 == _n_before14 and not (_dlg / "19990101-000000-0").exists(),
        (_got_hit, _got_miss, _n_before14, _n_after14))
    _cap14c = _Cap()
    _rout = ""
    try:
        _FAIL_LOGS.clear()
        _REUSED_NO_LOG.clear()
        _REUSED_NO_LOG.add(_rname)
        sys.stdout = _cap14c
        _print_human_summary([(_rname, 1, 9.9, f"复用 {_rrid}", "tail", False, False, "FAIL")],
                             [(_rname, 1, f"复用 {_rrid}：FAIL")], [], [],
                             fast=False, fail_on_warn=False, tier="only")
        _rout = "".join(_cap14c.buf)
    finally:
        sys.stdout = _old_out14
    chk("⑭e 复用域拿不到上一次日志 ⇒ 人读写「复用，无本轮输出」（不打路径行、也不编路径）",
        ("复用，无本轮输出" in _rout) and ("完整输出：" not in _rout), _rout[-140:])

    # ⑮ stdout 断管收口（2026-12-07 复盘实测）：断管必须在**进日志记账层之前**变 rc=3。
    #    事故：12-06 有 7 条 `门禁` ERROR「未捕获异常」+ 3 条「未收尾」，全是消费方
    #    （`| Select-Object -First N`）提前关管道 ⇒ `日志.run` 把 `_StdoutDead` 当崩溃记全栈。
    #    判据不变：rc 仍是 3（不是 0、不是绿），abort 记录照写。
    _calls15 = []

    def _boom_dead():
        raise _StdoutDead("[Errno 22] Invalid argument")

    def _boom_real():
        raise RuntimeError("real bug")

    def _fake_abort(run_id, reason, phase, detail, argv):
        _calls15.append((reason, phase))
        return None

    _rc15 = _run_guarded(_boom_dead, _write=_fake_abort, quiet=True)
    chk("⑮ stdout 断管 ⇒ 收口为 rc=3（不冒泡、写 abort=stdout_dead/runtime）",
        _rc15 == 3 and _calls15 == [("stdout_dead", "runtime")], (_rc15, _calls15))
    try:
        _run_guarded(_boom_real, _write=_fake_abort, quiet=True)
        _swallowed = True
    except RuntimeError:
        _swallowed = False
    chk("⑮b 普通异常仍必须冒泡（不许把真崩点也吞成 rc=3）", _swallowed is False, _swallowed)

    _FAIL_LOGS.clear()
    _REUSED_NO_LOG.clear()
    if _dlg_old is None:
        os.environ.pop("ADATA_GATE_SUMMARY_DIR", None)
    else:
        os.environ["ADATA_GATE_SUMMARY_DIR"] = _dlg_old
    _shutil.rmtree(_dlg, ignore_errors=True)

    if verbose:
        print(f"【门禁 判据自证】{total[0]} 例，失败 {len(fails)} 例")
    return fails


from 宽度 import (disp_width as _disp_width, ljust as _ljust,  # noqa: E402  （scripts/v2 已在 :1763 注入）
                 rjust as _rjust)   # DEF-20261110-78：表格列宽走显示宽度，不用 len()
def _dw(s: str) -> int:
    """显示宽度（薄壳 → `宽度.disp_width`；DEF-20261110-67 单一实现）。"""
    return _disp_width(s)


def _pad(s: str, width: int) -> str:
    return s + " " * max(0, width - _dw(s))


def _cost_hints(days: int = 3) -> dict:
    """从 `logs/` 估每域 p50 秒数（`--dry-run` 的预估用）。

    ⚠️ 读不到就给空表 —— **不编数字**（预估栏会显示"无历史读数"）。
    ⚠️ 必须 glob `*.jsonl*`（含 `.tmp`）：分段写盘时正在写的那段叫 `seg-*.jsonl.tmp`，
    只 glob `.jsonl` 会漏掉最近的一次（2026-10-30 实测过的假读数）。
    """
    import glob as _g
    import statistics as _st
    from datetime import date as _date, timedelta as _td

    per: dict = {}
    for i in range(max(1, days)):
        d = ROOT / "logs" / (_date.today() - _td(days=i)).isoformat()
        if not d.is_dir():
            continue
        for f in _g.glob(str(d / "*.jsonl*")):
            try:
                fh = open(f, "r", encoding="utf-8", errors="replace")
            except OSError:
                continue
            with fh:
                for ln in fh:
                    if '"gate.domain"' not in ln:
                        continue
                    try:
                        e = json.loads(ln)
                    except Exception:            # noqa: BLE001 —— 半行/坏行：跳过
                        continue
                    if not (e.get("run_id") or "").endswith("-门禁"):
                        continue
                    sec = (e.get("data") or {}).get("seconds")
                    if isinstance(sec, (int, float)):
                        per.setdefault((e.get("msg") or "").rsplit(" rc=", 1)[0],
                                       []).append(float(sec))
    return {k: _st.median(v) for k, v in per.items() if v}


def _progress_line(i: int, n: int, name: str, tag: str, el: float = 0.0) -> str:
    r"""逐域进度行（纯函数，`_self_test` 钉死格式）。

    🔴 2026-11-08 加（`IMP-20261102-15`；老板原话「不用跑门禁了十几分钟都没有结果」）：
    域循环此前**零输出**，结果表要到全部跑完才打 ⇒ 外部无法区分"在跑慢域"与"挂死了"
    （历史事故：Rust 四环 test 那一域 12.4 分钟一字不写，实际只是慢 32.3s 的域被并发争 I/O 拖长）。
    **只加可见性**：不改判据、不改 rc、不改域集 —— 所以 tag 用的是与末尾结果表**同一套符号**。
    """
    sym = {"start": "▶", "ok": "✓", "fail": "✗", "partial": "⋯"}.get(tag, "?")
    head = f"[{i}/{n}] {sym} {name}"
    return head if tag == "start" else f"{head} {el:.1f}s"


def _print_plan(picked, skipped: dict, as_json: bool = False, tier: str = "") -> int:
    """`--dry-run`：只打印「这一档会跑什么 + 预估耗时」，**一个域都不跑**（B1，2026-10-30）。

    `tier` 只用于**显示**（`--dry-run --full` / `--dry-run --affect P` 一眼看清是哪一档）；
    它不参与选域 —— 选域在 `main` 里由 `resolve_tier` 决定（唯一真相）。
    """
    days = 3
    hints = _cost_hints(days)
    names_run = {p[0] for p in picked}
    rows, tot = [], 0.0
    for name, argv, cwd, why in picked:
        s = hints.get(name)
        tot += s or 0.0
        _g = next((g for g in GATES if g[0] == name), None)
        # 2026-11-10（拍板④）：把「全量档追加参数」显出来 —— 否则 `--dry-run` 看不出
        # `--full` 到底有没有接进去（判据看不见 = 等于没接）。
        _fo = list(_g[6]) if (_g is not None and len(_g) >= 7 and _g[6]) else None
        rows.append({"domain": name, "class": _class_of(name),
                     "cost_p50_s": (round(s, 1) if s is not None else None),
                     "full_only_args": _fo})
    n_unk = sum(1 for r in rows if r["cost_p50_s"] is None)
    by_cls: dict = {}
    for g in GATES:
        v = by_cls.setdefault(_class_of(g[0]), [0, 0])
        v[0 if g[0] in names_run else 1] += 1
    if as_json:
        _emit_env("门禁 --dry-run", True, data={
            "tier": tier or None,
            "will_run": len(picked),
            "est_seconds": round(tot, 1),
            "est_minutes": round(tot / 60, 1),
            "cost_unknown": n_unk,
            "cost_window_days": days,
            "by_class": {k: {"run": v[0], "skip": v[1]} for k, v in by_cls.items()},
            "skipped": skipped, "domains": rows,
        })
        return 0
    print(f"计划（--dry-run，档位={tier or '（无）'}，**不跑任何域**）：将跑 {len(picked)} 个域，"
          f"按最近 {days} 天 p50 预估约 {tot / 60:.1f} 分钟"
          + (f"（{n_unk} 个域无历史读数，未计入）" if n_unk else ""))
    print(f"{_ljust('档', 10)}{_rjust('跑', 4)}{_rjust('跳过', 6)}")
    for k in CLASSES:
        v = by_cls.get(k)
        if v:
            print(f"{_ljust(k, 10)}{_rjust(str(v[0]), 4)}{_rjust(str(v[1]), 6)}")
    if skipped:
        print("跳过原因：" + "；".join(f"{k} {v} 个" for k, v in sorted(skipped.items())))
    _fo_rows = [r for r in rows if r.get("full_only_args")]
    if _fo_rows:
        _eff = "**已生效**" if tier == "full" else "**不生效**（只有 `--full` 档才加）"
        print("全量档追加参数（本档" + _eff + "）："
              + "；".join(f"{r['domain']} → {' '.join(r['full_only_args'])}" for r in _fo_rows))
    for k in CLASSES:
        names = [r["domain"] for r in rows if r["class"] == k]
        if names:
            print(f"  [{k}] " + "、".join(names))
    print("确认要跑就去掉 --dry-run；只想看「上次真跑」用 --status（~10s）。")
    return 0


def _load_runs(days: int) -> dict:
    """读 logs 里门禁的 `run.start` / `gate.domain` / `gate.lock_blocked` / `run.finish`。

    返回 `{run_id: {argv, doms{name:(rc,ts)}, concl, repro, errors, secs{name:秒},
                    blocked, blocked_ts, start_ts, finish_ts, finish_rc, dur_ms}}`。

    `_print_status`（人看台账）与 `--reuse-today`（机器判"今天跑过没有"）**共用这一份扫描器**
    —— 两处各写一份必然漂移（此前就是内联在 `_print_status` 里）。
    """
    import datetime as _dt
    import glob as _glob
    dirs = []
    for i in range(max(1, days)):
        d = (_dt.date.today() - _dt.timedelta(days=i)).isoformat()
        p = ROOT / "logs" / d
        if p.is_dir():
            dirs.append(p)
    runs = {}
    for d in dirs:
        # 🔴 必须覆盖 `.jsonl.tmp`（2026-10-30 实测）：日志是**分段写盘** —— 写入中的段叫
        # `seg-*.jsonl.tmp`，封口后才重命名成 `.jsonl`。只 glob `*.jsonl` ⇒ **正在写的那一段
        # 看不见** ⇒ 刚跑完的门禁在 `--status` 里"不存在"（B0 去噪验证时因此得出过一次**假结论**：
        # 明明写了台账，却读成"没写"）。`.tmp` 的尾行可能不完整，下面的 `json.loads` 有兜底。
        for f in _glob.glob(str(d / "*.jsonl*")):
            try:
                fh = open(f, "r", encoding="utf-8", errors="replace")
            except OSError:
                continue
            with fh:
                for ln in fh:
                    if "门禁" not in ln:
                        continue
                    if '"gate.domain"' in ln:
                        pass
                    elif '"run.start"' in ln:
                        pass
                    elif '"run.finish"' in ln:
                        pass
                    elif '"gate.lock_blocked"' in ln:   # 2026-10-30（B0）：单例锁挡下的运行
                        pass
                    else:
                        continue
                    try:
                        e = json.loads(ln)
                    except Exception:
                        continue
                    rid = e.get("run_id") or ""
                    if not rid.endswith("-门禁"):
                        continue
                    rec = runs.setdefault(rid, {"argv": [], "doms": {}, "concl": {},
                                                "repro": {}, "errors": {}, "secs": {},
                                                "blocked": 0, "blocked_ts": None,
                                                "start_ts": "", "finish_ts": None,
                                                "finish_rc": None, "dur_ms": None})
                    ev = e.get("event")
                    if ev == "run.start":
                        rec["argv"] = (e.get("data") or {}).get("argv") or []
                        rec["start_ts"] = e.get("ts") or ""
                    elif ev == "run.finish":
                        rec["finish_rc"] = e.get("rc")
                        rec["finish_ts"] = e.get("ts") or ""
                        rec["dur_ms"] = (e.get("data") or {}).get("dur_ms")
                    elif ev == "gate.lock_blocked":
                        rec["blocked"] = int(rec.get("blocked") or 0) + 1
                        rec["blocked_ts"] = e.get("ts") or rec.get("blocked_ts")
                    elif ev == "gate.domain":
                        name = (e.get("msg") or "").rsplit(" rc=", 1)[0]
                        rec["doms"][name] = (e.get("rc"), e.get("ts") or "")
                        _d = e.get("data") or {}
                        rec["concl"][name] = _d.get("conclusion") or ""
                        if _d.get("seconds") is not None:
                            rec["secs"][name] = _d.get("seconds")
                        if _d.get("repro"):
                            rec["repro"][name] = _d["repro"]
                        # 2026-10-27（DEF-20261026-23 ①）：失败域的输出全文（门禁落 8000 字）
                        # 是**归因的证据源** —— 没有它，"数据未补 vs 判据失效"只能靠人翻日志。
                        if _d.get("errors"):
                            rec["errors"][name] = _d["errors"]
    return runs


#: 「不是全量档」的子集旗标（`_print_status` 与 `--reuse-today` **同一口径**）
_SUBSET_FLAGS = ("--fast", "--only", "--affect", "--sec",
                 # 🔴 2026-11-03：`--dev`（46 域）**不是全量档** ——
                 #    旧口径漏了它 ⇒ 一条 `--dev` 运行会被记成
                 #    "上次全量绿"（46≥40 且无子集旗标），
                 #    而它跳过的正是 data/external/meta 那 30 个域。
                 #    与「门禁可信度」G1 的 `run_tier()` 同口径。
                 "--dev")
#: 数据水位域的门禁名（`--reuse-today` 必须强制重跑它；名字漂移 ⇒ 自检红）
WATER_DOMAIN = "数据水位（九域）"


def _last_data_write_ts() -> float:
    """最后一次 ingest|derive 数据写的落账时刻（epoch 秒）；无台账 ⇒ 0.0。

    口径（老板 2026-11-12 拍 C 的加强一）：`_state\\日更\\机械_{ingest,derive}_*.json`
    是"数据步骤跑完才落盘"的台账 ⇒ 其 mtime 是"最后一个数据写动作完成"的下界。
    刻意只算 ingest|derive（不含 crypto/fut 族）：本判据服务 b4（收尾门禁），
    加密/期货有各自的批处理与质检；把"任何写"都算进来会让复用几乎永不命中。
    """
    best = 0.0
    for pat in ("机械_ingest_*.json", "机械_derive_*.json"):
        for p in (ROOT / "_state" / "日更").glob(pat):
            try:
                best = max(best, p.stat().st_mtime)
            except OSError:
                pass
    return best


def _reuse_candidate(runs: dict, today: str, last_write_ts: float,
                     water_name: str = WATER_DOMAIN,
                     min_domains: int = 40) -> "tuple[str | None, str]":
    """判定「今天是否已有一轮可复用的全量门禁」。**纯函数**（无 IO、无时钟）⇒ 自检直接喂。

    复用条件（老板 2026-11-12 拍 C + 加强一，缺一不可）：
      ① 该 run **已 `run.finish`**（半轮的 rc 不可信）；
      ② run 的 start 是**今天**（本地日期）；
      ③ **全量档**：域数 ≥ `min_domains` 且 argv 无子集旗标（与 `_print_status` 同口径）；
      ④ **含数据水位域**（否则无法证明"水位新鲜"—— 加强一）；
      ⑤ start **晚于最后一次 ingest|derive 数据写**（否则数据是在门禁之后才落的）。

    → `(run_id, "命中 …")` / `(None, "原因")`。原因必须能直接打到人读输出（不许静默）。
    """
    best: "tuple[str, dict] | None" = None
    reasons = []
    for rid, rec in runs.items():
        if rec.get("finish_rc") is None:
            reasons.append("未 run.finish")
            continue
        if (rec.get("start_ts") or "")[:10] != today:
            reasons.append("不是今天")
            continue
        if len(rec.get("doms") or {}) < min_domains:
            reasons.append(f"域数 {len(rec.get('doms') or {})} < {min_domains}")
            continue
        if any(x in (rec.get("argv") or []) for x in _SUBSET_FLAGS):
            reasons.append("argv 带子集旗标")
            continue
        if water_name not in (rec.get("doms") or {}):
            reasons.append(f"不含「{water_name}」")
            continue
        if last_write_ts and _iso_epoch(rec.get("start_ts")) and \
                _iso_epoch(rec.get("start_ts")) < last_write_ts:
            reasons.append("start 早于最后一次数据写")
            continue
        if best is None or _iso_epoch(rec.get("finish_ts")) > _iso_epoch(best[1].get("finish_ts")):
            best = (rid, rec)
    if best:
        _rid, _rec = best
        return _rid, (f"命中：{_rid}（{len(_rec['doms'])} 域，finish rc={_rec.get('finish_rc')}，"
                      f"{_rec.get('finish_ts')}）")
    return None, "；".join(sorted(set(reasons))) or "今天没有已完成的门禁 run"


def _iso_epoch(ts: str) -> float:
    """ISO 时间戳 → epoch 秒；解析不了 ⇒ 0.0（**不编时间**）。"""
    if not ts:
        return 0.0
    try:
        import datetime as _dtm
        return _dtm.datetime.fromisoformat(ts).timestamp()
    except Exception:                                  # noqa: BLE001
        return 0.0


def _status_print_baseline_and_live() -> None:
    """`--status` 附两段（30-11 ①③）：分域耗时基线 Top5 + 正在跑的那轮（读进度文件）。

    为什么在这里：`--status` 是**唯一**"不跑域、秒级"的观测面 —— 让它在全量跑着的时候
    也能回答"跑到第几域、卡多久了"，比让人读 stdout/CPU 猜可靠（13-02 的教训）。
    """
    try:
        base = _load_baseline()
        if base:
            print(f"\n【分域耗时基线】上次全量 {base.get('run_id')}："
                  f"{base.get('n_domains')} 域 / 合计 {base.get('total_seconds')}s"
                  f"（{base.get('updated_at')}）  Top5 慢域：")
            for d in (base.get("top5_slow") or []):
                print(f"   · {d.get('name')}：{d.get('seconds')}s"
                      + ("（已知慢域）" if d.get("name") in SLOW_DOMAINS else ""))
        else:
            print("\n【分域耗时基线】还没有（跑一次 `--full --yes` 后生成 "
                  "`_state\\门禁\\域耗时基线.json`）")
    except Exception:                                     # noqa: BLE001 —— status 永不因为附段变红
        pass
    try:
        d = _summary_dir()
        live = []
        for p in sorted(d.glob("*.progress.json"), key=lambda x: x.stat().st_mtime,
                        reverse=True)[:5]:
            try:
                st = json.loads(p.read_text(encoding="utf-8"))
            except Exception:                             # noqa: BLE001
                continue
            if st.get("state") != "running":
                continue
            age = time.time() - p.stat().st_mtime
            if age > 6 * 3600:                            # 半天的"running"= 崩溃残留，不追认
                continue
            cur = st.get("current") or {}
            live.append((st, age, cur))
        if live:
            st, age, cur = live[0]
            el = (time.time() - _iso_epoch((cur or {}).get("started_at"))) if cur else 0
            print(f"\n⏳ 正在跑：run_id={st.get('run_id')} pid={st.get('pid')} "
                  f"档位={st.get('tier')} 已完成 {st.get('done')}/{st.get('total')}")
            if cur:
                print(f"   当前域「{cur.get('name')}」已用时 {el:.0f}s"
                      f"（进度文件 {age:.0f}s 前更新；域内无 stdout 也不等于挂死）")
            print(f"   进度文件：{d / (str(st.get('run_id')) + '.progress.json')}")
    except Exception:                                     # noqa: BLE001
        pass


def _print_status(days: int, as_json: bool) -> int:
    """读 logs 里的 gate.domain / run.start，逐域报「上次真跑 / 上次全量绿 / 距今」。"""
    import datetime as _dt
    now = _dt.datetime.now(_dt.timezone.utc)
    runs = _load_runs(days)
    if not as_json:
        _status_print_baseline_and_live()
    # 「全量档」= argv 里没有子集旗标 **且 实际跑到的域数 ≥ 40**。
    # 🔴 第二个条件不可省（2026-10-20 实测踩到）：一个被中途杀掉、只跑了 16 个域且恰好都绿的 run，
    #    argv 是干净的 `[]` ⇒ 单看 argv 会把它判成"全量档全绿"，从而给那 16 个域记上一条**假绿**。
    #    这正是本仓反复踩的"假绿比漏报更伤"。阈值取 40（实测完整档 45~64 域，卡在中间留余量）。
    full_ids = {rid for rid, r in runs.items()
                if len(r["doms"]) >= 40
                and not any(x in r["argv"] for x in ("--fast", "--only", "--affect", "--sec",
                                                     # 🔴 2026-11-03：`--dev`（46 域）**不是全量档** ——
                                                     #    旧口径漏了它 ⇒ 一条 `--dev` 运行会被记成
                                                     #    "上次全量绿"（46≥40 且无子集旗标），
                                                     #    而它跳过的正是 data/external/meta 那 30 个域。
                                                     #    与「门禁可信度」G1 的 `run_tier()` 同口径。
                                                     "--dev"))}
    green_full = {rid for rid in full_ids
                  if all(rc == 0 for rc, _ in runs[rid]["doms"].values())}
    # 「不是全绿，但**没有真失败**」= 有域报 4(PARTIAL 未跑完)。单列出来是为了让
    # 「未跑完」不再和「失败」挤在同一个 `0 次全绿` 里（DEF-20261026-23 现象②）。
    partial_full = {rid for rid in full_ids
                    if rid not in green_full
                    and all(rc in (0, RC_PARTIAL) for rc, _ in runs[rid]["doms"].values())}

    # 🔴 归因（DEF-20261026-23 ③）：**「不全绿」必须能一步归到具体域 + 具体命令**。
    # 原实现只报 green_full 的计数 —— 14 天 19 次全量 0 次全绿，人看到的只有"0"，
    # 要查"是哪条造成的"得自己翻 logs 逐 run 找。现在直接报最近一次全量档的逐域 rc≠0
    # （带结论行 + 可粘贴的复现命令；`repro` 只有 2026-10-26 之后的事件才有）。
    last_full_id = None
    if full_ids:
        last_full_id = max(full_ids, key=lambda rid: max(
            [ts for _, ts in runs[rid]["doms"].values() if ts] or [""]))
    reds: list[dict] = []
    if last_full_id:
        for name, (rc, ts) in runs[last_full_id]["doms"].items():
            if rc != 0:
                _txt = " ".join([
                    runs[last_full_id]["concl"].get(name) or "",
                    runs[last_full_id]["errors"].get(name) or "",
                ])
                _att = classify_red(name, rc, _txt)
                reds.append({"domain": name, "rc": rc, "ts": ts,
                             "verdict": verdict_of_rc(rc),
                             "kind": _att["kind"], "kind_evidence": _att["evidence"],
                             "next": _att["next"],
                             "conclusion": runs[last_full_id]["concl"].get(name, ""),
                             "repro": runs[last_full_id]["repro"].get(name, "")})
        reds.sort(key=lambda r: r["domain"])

    # 🔴 「全绿不可达」的**量化归因**（2026-10-27 加，DEF-20261026-23 的验收判据 ①）：
    #   14 天 21 次全量档 0 次全绿 —— 只说"0"没有信息量，必须回答三个问题：
    #     ① 每次全量档差几条？（`timeline[].reds` + `min_reds`）
    #     ② 差的那几条是**稳定红**（真缺陷，得修）还是**抖动**（时序/抽样/排期，得修判据/排期）？
    #     ③ 抖动域是谁？—— **G4 只看"连续 3 次红"，看不到"红绿交替"**，而红绿交替才是判据
    #        腐烂的早期形态（DEF-20261027-02 磁盘水位就是这种病：同一现状 26 分钟内 FAIL→WARN）。
    #   本段**只加读数**：不改任何域的 rc、不改 green 的定义（`all(rc == 0)` 照旧）。
    def _run_ts(rid: str) -> str:
        return max([ts for _, ts in runs[rid]["doms"].values() if ts] or [""])

    full_seq = sorted(full_ids, key=_run_ts)
    timeline = [{"run_id": _rid, "ts": _run_ts(_rid), "domains": len(runs[_rid]["doms"]),
                 "reds": sum(1 for rc, _ in runs[_rid]["doms"].values() if rc != 0),
                 "partials": sum(1 for rc, _ in runs[_rid]["doms"].values() if rc == RC_PARTIAL),
                 "green": _rid in green_full}
                for _rid in full_seq]
    hist: dict[str, list[int]] = {}
    for _rid in full_seq:
        for _nm, (_rc, _ts) in runs[_rid]["doms"].items():
            hist.setdefault(_nm, []).append(1 if _rc else 0)
    flap = {n: v for n, v in hist.items() if v and 0 in v and 1 in v}
    steady_red = {n: v for n, v in hist.items() if v and all(v)}
    _red_counts = [t["reds"] for t in timeline]
    min_reds = min(_red_counts) if _red_counts else None

    # 🔴 验收判据落地（DEF-20261026-23 ⑥.1，2026-10-27）：「**连续 3 天**全量档出现
    #    ≥1 次全绿」—— 这是出单时就写下的验收判据，此前**没有任何命令能直接回答**
    #    （人只能自己翻 logs 数全量档）。这里做成机械读数：按**本地日期**归日，
    #    逐日数「全量档次数 / 其中全绿次数」。
    # ⚠️ 它不参与任何 rc（`--status` 恒 rc=0）：「达成/未达成」是**显示**，不是判据 ——
    #    要让它变绿只能把真红修掉，不许靠改这条捷径（否则正是"放宽判据"）。
    ac_days = 3
    ac_per_day = []
    for _i in range(ac_days):
        _d = (_dt.date.today() - _dt.timedelta(days=_i)).isoformat()
        _ids = [rid for rid in full_ids if _run_ts(rid)[:10] == _d]
        ac_per_day.append({"date": _d, "full_runs": len(_ids),
                           "green_runs": sum(1 for rid in _ids if rid in green_full)})
    _dwg = sum(1 for x in ac_per_day if x["green_runs"] >= 1)
    acceptance = {"criterion": "连续 3 天全量档 ≥1 次全绿（DEF-20261026-23 ⑥.1）",
                  "window_days": ac_days, "per_day": ac_per_day,
                  "days_with_green": _dwg, "ok": _dwg == ac_days}

    rows = []
    for gate in GATES:
        name = gate[0]
        last_any = last_full = last_green = None
        for rid, r in runs.items():
            hit = r["doms"].get(name)
            if not hit or not hit[1]:
                continue
            rc, ts = hit
            if last_any is None or ts > last_any[0]:
                last_any = (ts, rc)
            if rid in full_ids:
                if last_full is None or ts > last_full[0]:
                    last_full = (ts, rc)
                if rc == 0 and (last_green is None or ts > last_green[0]):
                    last_green = (ts, rc)

        def _age(t):
            try:
                return (now - _dt.datetime.fromisoformat(t)).total_seconds() / 3600
            except Exception:
                return None
        a_any, a_green = (_age(last_any[0]) if last_any else None), (_age(last_green[0]) if last_green else None)
        is_data = name in _DATA_DOMAINS
        limit = _DATA_FRESH_H if is_data else _STRUCT_FRESH_H
        if a_green is not None and a_green <= limit:
            verdict = "✓"
        elif last_green is None:
            verdict = "✗ 无全量绿" if is_data else "· 无全量绿"
        else:
            verdict = "⚠️ 超期"
        rows.append({"domain": name, "data": is_data, "verdict": verdict,
                     "age_any_h": round(a_any, 1) if a_any is not None else None,
                     "age_green_h": round(a_green, 1) if a_green is not None else None,
                     "last_green_ts": (last_green[0][:19] if last_green else None),
                     "last_rc": (last_full[1] if last_full else None), "limit_h": limit})

    n_over = sum(1 for r in rows if r["verdict"].startswith(("⚠️", "✗")))
    # 2026-10-30（B0）：被单例锁挡下的运行 —— 它们**没执行任何域**（rc=4，非失败），
    # 既不该算进"全量档"，也不该混进"红"里。
    _blk = [r for r in runs.values() if r.get("blocked")]
    n_blocked = sum(int(r["blocked"]) for r in _blk)
    last_blocked_ts = max((r.get("blocked_ts") or "" for r in _blk), default="")
    if as_json:
        _emit_env("门禁 --status", True, data={
            "window_days": days, "runs": len(runs), "full_runs": len(full_ids),
            "green_full_runs": len(green_full),
            # 2026-10-27（DEF-20261026-23 ②）：**不是全绿但没有真失败**
            # 的全量档数（含 rc=4 PARTIAL）。恒 ≤ full_runs - green_full_runs。
            "partial_full_runs": len(partial_full),
            "domains": rows,
            "last_full": ({"run_id": last_full_id, "n_red": len(reds),
                           "reds": reds} if last_full_id else None),
            # 2026-10-27（DEF-20261026-23 ①）：全绿可达性的量化读数
            "timeline": timeline, "min_reds": min_reds,
            "flap": {n: {"red": sum(v), "green": len(v) - sum(v),
                         "n": len(v)} for n, v in sorted(flap.items())},
            "steady_red": {n: {"red": sum(v), "n": len(v)}
                           for n, v in sorted(steady_red.items())},
            # 2026-10-27（DEF-20261026-23 ⑥.1）：本单验收判据的机械读数
            "acceptance_3d": acceptance,
            # 2026-10-30（B0）：单例锁挡下的运行（未执行任何域，rc=4）
            "lock_blocked": {"runs_blocked": len(_blk),
                             "total": n_blocked,
                             "last_ts": last_blocked_ts or None},
            "overdue": n_over,
        })
        return 0
    print(f"窗口 {days} 天：门禁 run {len(runs)} 次；全量档 {len(full_ids)} 次（全绿 {len(green_full)} 次"
          + (f"；另有 {len(partial_full)} 次「无真失败但有未跑完」" if partial_full else "") + "）")
    print(f"验收判据（DEF-20261026-23 ⑥.1）：连续 {ac_days} 天全量档 ≥1 次全绿 —— "
          f"{_dwg}/{ac_days} 天" + ("（达成 ✓）" if acceptance["ok"] else "（**未达成**）")
          + "｜" + "；".join(f"{x['date'][5:]} 全量 {x['full_runs']} 次/绿 {x['green_runs']} 次"
                            for x in ac_per_day))
    if timeline:
        _seq = [t["reds"] for t in timeline]
        print(f"全量档逐次红域数（时间序）：{', '.join(str(x) for x in _seq)}"
              + (f" —— **最少差 {min_reds} 条**才能全绿" if min_reds is not None else ""))
        if steady_red:
            print("  稳定红（窗口内每次全量档都红 = 真缺陷，得修）："
                  + "；".join(f"{n}({sum(v)}/{len(v)})" for n, v in
                              sorted(steady_red.items(), key=lambda kv: -len(kv[1]))[:8]))
        if flap:
            print("  抖动（同一域既有红又有绿 = **判据读数不稳**，G4 的『连续 3 次红』看不见它）："
                  + "；".join(f"{n}(红 {sum(v)}/绿 {len(v) - sum(v)})" for n, v in
                              sorted(flap.items(), key=lambda kv: -len(kv[1]))[:8]))
        if not steady_red and not flap:
            print("  （窗口内没有域在红绿之间摆动 —— 每条红都是稳定的）")
    if last_full_id:
        print(f"最近一次全量档：{last_full_id} —— 逐域 rc≠0 {len(reds)} 个"
              + ("（这就是「不全绿」的归因；下面每条都带复现命令）" if reds else "（= 全绿）"))
        for r in reds[:12]:
            print(f"    ✗ {_pad(r['domain'], 24)} rc={r['rc']}  {(r['conclusion'] or '（无结论行）')[:70]}")
            # 2026-10-27（DEF-20261026-23 ①）：**先回答"这条红要不要我动手"**，再给复现命令。
            print(f"        归因：{r['kind']} —— {r['kind_evidence']}")
            if r["next"]:
                print(f"        下一步：{r['next']}")
            if r["repro"]:
                print(f"        复现：{r['repro']}")
    print("≡" * 62)
    print(f"{_pad('域', 26)}{_pad('上次全量绿', 18)}{_pad('距今', 9)}{_pad('上次任意', 9)}判定")
    print("-" * 78)
    for r in rows:
        g = r["last_green_ts"][5:16] if r["last_green_ts"] else "—"
        ag = f"{r['age_green_h']:.1f}h" if r["age_green_h"] is not None else "—"
        aa = f"{r['age_any_h']:.1f}h" if r["age_any_h"] is not None else "—"
        lim = f"{r['limit_h']}h"
        print(f"{_pad(r['domain'], 26)}{_pad(g, 18)}{_pad(ag, 9)}{_pad(aa, 9)}{r['verdict']}"
              f"{('   (阈值 ' + lim + ')') if r['verdict'].startswith(('⚠️', '✗')) else ''}")
    print("=" * 78)
    print(f"超期/无全量绿：{n_over} / {len(rows)} 个域")
    if n_over:
        print("⚠️ 数据类域（'✗ 无全量绿' / 24~48h 内无绿）表示**库里的数据最近没被验过**；"
              "结构类超期表示**该判据很久没真跑**。两者都说明「交付前该补跑这些域」，"
              "而不是把整个门禁再跑一遍。")
    if n_blocked:
        print(f"单例锁：窗口内被挡下 {n_blocked} 次（{len(_blk)} 个 run）—— 这些 run **没执行任何域**"
              f"（rc=4，非失败）；最近一次 {last_blocked_ts[:19]}")
    else:
        print("单例锁：窗口内没有被挡下的运行（无并发门禁）。")
    print("提示：交付前 = 本表无超期 + 本次改动影响的域全部跑过（--only / --affect）。")
    return 0


# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup

# 🔴 探测型调用（`--help` / `--bogus-flag-cli-check`）**不建 run、不 tee、不落盘**（2026-10-30，B0 去噪）：
#    `CLI体检.py` 拿这两个 token 逐脚本探活，2026-10-24~30 实测 **301 次**落进门禁的 logs
#    （占全部 run 的 31%），把 `gate.domain` 台账稀释成噪声、也让"全量档"统计更难读。
#    ⚠️ **必须在 `_日志setup()` 之前判断**：`setup()` 自身就会写 `run.start`（2026-10-30 实测：
#    原先把判断放在 setup 之后，`_IS_PROBE` 明明为 True，台账里仍多出两条 `['--help']`）。
#    口径：**人读输出一字不变**，只是不落盘；真实的参数错（如 `--only` 打错）仍照常留痕。
_IS_PROBE = any(x in _PROBE_TOKENS for x in sys.argv[1:])


class _NullLog:
    """探测型调用的空日志：任何方法都是 no-op（`run` 也直接吞掉 —— 探针不跑 main 的落账）。"""

    def __getattr__(self, _name):
        return lambda *a, **k: None


_LOG = _NullLog() if _IS_PROBE else _日志setup("门禁")
if not _IS_PROBE:
    _LOG.tee()      # 人读输出字节不变；逐行落盘（上限 20000 行）
# 本脚本退出码统一由 _LOG.run(main) 落账（见文件末），逐域结构化事件见下方 gate.domain


def _est_minutes(names) -> 'float | None':
    """按最近 3 天 p50 估这些域的耗时（分钟）；一个读数都没有 ⇒ None（**不编数字**）。"""
    try:
        hints = _cost_hints(3)
    except Exception:                                   # noqa: BLE001
        return None
    got = [hints[n] for n in names if n in hints]
    return (sum(got) / 60.0) if got else None


def _refuse(reason: str, *, as_json: bool = False) -> int:
    r"""入口拒绝（rc=2）：**中文警告 + 正确用法**，一个域都不启动（2026-11-03 老板令）。

    为什么拒而不是"降级成 --dev/--sec"：降级 = 该跑的域没跑 = 假绿，比浪费更糟
    （`影响面.py` 头部的两条理由同理）。所以宁可让人多打一个旗标，也不替人猜。
    """
    _n_full = len(GATES)
    _n_sec = len(_domains_by_class(CLASS_SETS["sec"]))
    _n_dev = len(_domains_by_class(CLASS_SETS["dev"]))
    _est = _est_minutes([g[0] for g in GATES])
    _est_s = f"约 {_est:.0f} 分钟" if _est else "约 30 分钟级（无历史读数，现值用 --dry-run --full 看）"
    print("=" * 96)
    print(f"✗ 拒绝执行：{reason}")
    print("  本命令**不再默认跑全量**（2026-11-03 老板令：「改到哪个就跑哪个」）。")
    print(f"  为什么贵：全量 = **{_n_full} 个域** / {_est_s}（按最近 3 天 p50 估），"
          "其中 data/external 类域**与本次改动无因果关系**。")
    print("  正确用法（挑一条）：")
    print("    %PY% scripts\\v2\\质检\\门禁.py --affect <改动路径> [更多路径...]   "
          "★ 默认档：改了哪个就跑哪个（≈1 min）")
    print(f"    %PY% scripts\\v2\\质检\\门禁.py --sec        # 只改文档/技能/预设（{_n_sec} 域，秒级~1min）")
    print(f"    %PY% scripts\\v2\\质检\\门禁.py --dev        # 改了代码（{_n_dev} 域，结构+代码）")
    print("    %PY% scripts\\v2\\质检\\门禁.py --only <域名子串>   # 只跑某个域（如 --only 复盘域）")
    print("    %PY% scripts\\v2\\质检\\门禁.py --dry-run --full    # 只看全量会跑什么 + 预估耗时（不跑域）")
    print("  真要跑全量（交付/验收唯一有效档）—— **必须显式确认**：")
    print("    %PY% scripts\\v2\\质检\\门禁.py --full --yes      "
          "# 非 tty 下没有 --yes 一律拒绝；tty 下会问一次")
    print("  ⚠️ `--fast` 是**历史旗标**（只跳 T1~T10 ≈ 全量），单独给同样被拒；只能跟档位一起用")
    print("     （日更配方 ⑩d = `--full --yes --fast`，因为 ⑩a 已单独跑过 T1~T10）。")
    print("  只看「各域上次真跑」不跑域：`--status`（~10s）")
    print("=" * 96)
    try:
        _LOG.event("gate.refused", reason, rc=2, quiet=True)
    except Exception:                                   # noqa: BLE001 —— 台账失败不影响拒绝
        pass
    if as_json:
        # ⚠️ 必须走**共享层** `_cli.emit_envelope`（本文件模块级 `_emit_env`），不许在本文件里
        #    自造私有 envelope 实现 —— 门禁「跨域写登记」D3（私有副本棘轮，只减不增）会判红。
        _emit_env("全项目门禁", False,
                  data={"gates": [], "failed": [], "warned": [], "skipped_marked": [],
                        "refused": reason})
    return 2


def _build_parser() -> argparse.ArgumentParser:
    """门禁入口参数（抽成函数：`--self-test` 要直接喂 argv 验"无旗标被拒/多路径生效"）。"""
    ap = argparse.ArgumentParser(
        description="全项目统一门禁（复用各域既有体检脚本）。"
                    "🔴 **无档位 = 拒绝执行**（rc=2）：默认档是 `--affect <改动路径>`，"
                    "全量必须显式 `--full --yes`。",
        epilog="单例锁：同一时刻只允许一个门禁实例（_state\\门禁.lock）—— 被占时本轮**不执行**、"
               "返回 rc=4（未执行，非失败）并打印持有者；陈旧锁（持有进程已死）自动清理。"
               "无人值守链路用 `--wait-lock S`（退避 60/120/240/480/900，总等待 ≤1800s；等待期间不持锁、"
               "不跑任何域 ⇒ 单写者语义不变），等不到仍是 rc=4。"
               "逃生阀 ADATA_GATE_NO_LOCK=1（只用于排查锁本身）。"
               "全量入口逃生阀 ADATA_GATE_ALLOW_FULL=1（只用于 --full/--yes 入口本身坏了时）。")
    ap.add_argument("--fast", action="store_true",
                    help="历史旗标：跳过 T1~T10（省 3~5 分钟）。⚠️ 单独给**会被拒**"
                         "（≈ 全量）；只能跟档位一起用，如 `--full --yes --fast`")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--fail-on-warn", action="store_true",
                    help="把「有域报 WARN」也当失败（默认只标注不红）")
    ap.add_argument("--only", help="只跑名字含该子串的域（如 --only 复盘域）；可与其他档位叠加")
    ap.add_argument("--status", action="store_true",
                    help="只看「各域上次真跑」台账（读 logs，秒级，不跑任何域；rc 恒 0）")
    ap.add_argument("--self-test", action="store_true",
                    help="判据自证（rc 四态映射 / PARTIAL 不冒充失败 / 红归因 / 入口档位，"
                         "秒级；不跑任何域）")
    ap.add_argument("--status-days", type=int, default=7, metavar="N",
                    help="--status 的回看窗口天数（缺省 7）")
    ap.add_argument("--timeout", type=int, default=1800, metavar="SEC",
                    help="单个域的超时秒数（缺省 1800；超时判 rc=124，不再无限等）")
    # ── 等锁（2026-11-08）：**只影响"要不要等锁"，不改任何域的判据** ─────────────────
    ap.add_argument("--concurrency", type=int, default=CONC_SLOTS_MAX, metavar="N",
                    help="并发额度（缺省 %d；只许 1..%d —— N>2 未获批，见 2026-12-02 老板批 B 方案）"
                         % (CONC_SLOTS_MAX, CONC_SLOTS_MAX))
    ap.add_argument("--wait-lock", type=float, default=0.0, metavar="S",
                    help="单例锁被占时**最多等 S 秒**（退避 60/120/240/480/900，总等待硬上限 1800s）；"
                         "等不到仍返回 rc=4（未执行、非失败）并打印持有者。缺省 0 = 立即放弃"
                         "（旧行为）。无人值守的夜间链路应显式给它（如 `--wait-lock 1800`）——"
                         "否则竞态下一整轮门禁会**一个域都不跑**却只在台账留一行 rc=4")
    # ── 数据让路（2026-11-12，老板拍 B）：启动时先看 `_state\日更\.mech.lock*` ──────────
    ap.add_argument("--data-wait", type=float, default=0.0, metavar="S",
                    help="启动时若检测到**活跃的日更数据写锁**（`.mech.lock*`，排除自己/父进程）"
                         "则最多等 S 秒再跑（有界；等待期间不持锁、不跑域）；等不到照常继续。"
                         "缺省 0 = 不让路（手工/交互调用不被拖住）；无人值守载体应显式传"
                         "（如 `--full --yes --wait-lock 1800 --data-wait 1800`）")
    # ── 复用当日已跑（2026-11-12，老板拍 C + 加强一）：**只认显式旗标** ──────────────
    ap.add_argument("--reuse-today", action="store_true",
                    help="若**今天**已有一轮**全量档**门禁（≥%d 域、已 run.finish、含「数据水位（九域）」域）"
                         "且其 start 晚于最后一次 ingest|derive 数据写，则**不再跑全量**："
                         "只重跑「数据水位（九域）」一个域（13s），其余域复用那一轮的 rc/结论。"
                         "缺省关：人手跑不加就不复用（不给「忘了跑」开后门）。" % 40)
    # ── 慢域档（DEF-20261130-11 ④）：**只做显式选择，不改判据阈值** ──────────────
    ap.add_argument("--exclude-slow", action="store_true",
                    help="从本轮移出已知慢域（原始层质检/策略层测试/加密重建对拍…，清单见 "
                         "`门禁.SLOW_DOMAINS`，来源=域耗时基线）。**本轮不是全量覆盖**，"
                         "横幅与 JSON 都会出声；慢域请另跑 `--slow-only`。缺省关。")
    ap.add_argument("--slow-only", action="store_true",
                    help="只跑已知慢域（与 --exclude-slow 互斥）—— 让慢域有独立的触发档，"
                         "不必为了它们跑一整轮全量。")
    # ── 分档（B1，2026-10-30；入口收紧 2026-11-03）──────────────────────────────
    ap.add_argument("--sec", action="store_true",
                    help="只跑结构/静态/契约档（%s；改文档/技能/预设/小脚本用它，秒级）"
                         % "/".join(CLASS_SETS["sec"]))
    ap.add_argument("--dev", action="store_true",
                    help="跑结构+代码档（%s；跳过 data/external/meta —— 开发收尾用它）"
                         % "+".join(CLASS_SETS["dev"]))
    ap.add_argument("--full", action="store_true",
                    help="全量档（%d 域；交付/验收唯一有效档）。**必须**配 --yes，"
                         "或在 tty 下交互确认；非 tty 无 --yes ⇒ 拒绝" % len(GATES))
    ap.add_argument("--yes", action="store_true",
                    help="确认跑全量（`--full` 的确认凭据；无它且非 tty ⇒ fail-closed 拒绝）")
    ap.add_argument("--dry-run", action="store_true",
                    help="只打印「这一档会跑什么 + 按历史 p50 预估耗时」，**一个域都不跑**"
                         "（无档位时同样拒绝：请写 `--dry-run --full`）")
    ap.add_argument("--affect", action="append", nargs="+", metavar="PATH",
                    help="只跑受这些改动路径影响的域（★ 默认档）。可给多条，也可重复给 "
                         "`--affect`；未登记路径 ⇒ rc=4 点名，**绝不静默退化**")
    return ap


def main() -> int:
    # 🔴 2026-11-19（原始层质检孤儿事故）：把自己放进 Job Object（KILL_ON_JOB_CLOSE）——
    # 门禁被任何方式打死时，内核连带收掉在跑的域子进程与孙辈；**正常退出**由 atexit 先摘旗标，
    # 故意 fire-and-forget 的后台件（如落地脚本拉起的 `backup auto`）照旧存活，语义不变。
    if _进程树 is not None:
        _进程树.self_guard("门禁")
    ap = _build_parser()
    try:
        a = ap.parse_args()
    except SystemExit as e:
        return 0 if e.code in (0, None) else 2

    # 🔴 DEF-20261113-02：**任何输出之前**先验 stdout。写不进去 ⇒ 立刻 abort（rc=3，≤30s），
    #    绝不带着断掉的管道跑完整轮（现场：孤儿跑 61 分钟、stdout 0 字节）。
    if not _bootstrap_stdout(_current_run_id(), sys.argv[1:]):
        return 3

    if a.status:                       # 2026-10-20：交付前"看台账"而不是"重跑一遍"
        return _print_status(a.status_days, a.json)

    if a.self_test:                    # 2026-10-27（DEF-20261026-23 ②）：判据的判据也要能自证
        _st = _self_test(verbose=not a.json)
        if a.json:
            _emit_env("门禁 --self-test", not _st, data={"fails": _st})
        return 0 if not _st else 1

    # ── 档位解析（2026-11-03 老板令）：**无档位 ⇒ 拒绝**；全量必须 `--full` + 确认 ─────────
    #    ⚠️ 这里**不许**改成"没给就按 --dev/--sec 跑"：降级 = 该跑的域没跑 = 假绿。
    if a.only is not None and not a.only.strip():
        return _refuse("`--only` 需要非空子串（空串会匹配全部域 = 偷偷跑全量）", as_json=a.json)
    _tier, _tier_err = resolve_tier(sec=a.sec, dev=a.dev, full=a.full,
                                    affect=a.affect, only=a.only)
    if _tier is None:
        return _refuse(_tier_err, as_json=a.json)
    _affect_paths = flatten_affect(a.affect)

    _affect_names = None
    if _tier == "affect":
        _perrs = affect_path_errors(_affect_paths)
        if _perrs:
            print(f"✗ --affect 的 {len(_perrs)} 条路径无效（fail-closed：不许当成「没有影响」直接绿）：")
            for _p in _perrs:
                print(f"    {_p}")
            print("  处置：传**真实存在**的改动路径（相对仓根或绝对路径均可）；"
                  "已删除的文件请显式 `--only <域名>`。")
            if a.json:
                _emit_env("全项目门禁 --affect", False,
                           data={"failed": [], "warned": [], "skipped_marked": [],
                                 "invalid_paths": _perrs})
            return 2
        try:
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            from 影响面 import domains_for as _domains_for
        except Exception as _e:                      # noqa: BLE001
            print(f"error: 影响面模块不可用（{type(_e).__name__}: {_e}）")
            return 3
        _hit, _unmatched = _domains_for(_affect_paths, GATES, DOMAIN_INPUTS, SHARED_FILES)
        if _unmatched:
            print(f"✗ {len(_unmatched)} 条改动路径**没有任何域登记输入面**（fail-closed，不猜）：")
            for _p in _unmatched:
                print(f"    {_p}")
            print("  处置：① 在 门禁.py::DOMAIN_INPUTS 给相关域登记该输入面；"
                  "② 或显式 `--only <域名>` 指定要跑的域。")
            if a.json:
                _emit_env("全项目门禁 --affect", False,
                           data={"failed": [], "warned": [], "skipped_marked": [],
                                 "unmatched": _unmatched})
            return RC_PARTIAL
        if not _hit:                    # 命中 0 域 ⇒ **显式说明**，绝不静默绿
            print(f"✗ --affect 的 {len(_affect_paths)} 条路径**一条都没命中任何域**（rc=4，不当成通过）：")
            for _p in _affect_paths:
                print(f"    {_p}")
            print("  处置：确认路径拼对；或用 `--only <域名>` 显式指定要跑的域。")
            if a.json:
                _emit_env("全项目门禁 --affect", False,
                           data={"failed": [], "warned": [], "skipped_marked": [],
                                 "hit_zero": _affect_paths})
            return RC_PARTIAL
        _affect_names = _hit
        # 逐条列出每条路径各自命中的域 —— 证明**每条都进了影响面**（旧写法重复 --affect 只留最后一组）
        print(f"影响面：{len(_affect_paths)} 条路径 → 命中 {len(_hit)} 个域（并集）")
        for _p in _affect_paths:
            _one, _u = _domains_for([_p], GATES, DOMAIN_INPUTS, SHARED_FILES)
            print(f"    · {_p} → {len(_one)} 个域" + ("" if _one else "（⚠️ 该路径未命中任何域）"))
    elif _tier == "full" and not a.dry_run:
        _okc, _whyc = confirm_full(a.yes)
        if not _okc:
            print(f"✗ 拒绝执行：`--full` 需要确认，但{_whyc}。")
            print("  处置：① 脚本/非 tty 里跑 ⇒ 加 `--yes`（`--full --yes`）；"
                  "② 交互终端 ⇒ 直接在 tty 里跑（会问一次 yes）。")
            print("  ⚠️「问不出来就当同意」是本仓最忌讳的形态 ⇒ 这里一律拒绝，绝不静默跑全量。")
            try:
                _LOG.event("gate.refused", f"--full 未确认：{_whyc}", rc=2, quiet=True)
            except Exception:                       # noqa: BLE001
                pass
            if a.json:
                _emit_env("全项目门禁 --full", False,
                           data={"failed": [], "warned": [], "skipped_marked": [],
                                 "refused": f"--full 未确认：{_whyc}"})
            return 2
        print(f"全量档：已确认（{_whyc}）")

    _kinds = CLASS_SETS[_tier] if _tier in CLASS_SETS else None

    #: 🆕 B3b（2026-10-30）：**非全量档**（`--sec/--dev/--affect`）用"轻档命令"（GATES 第 6 项）。
    #: 全量/交付档一律用完整命令 —— 拆档只影响日常档，**交付档覆盖不减**。
    #: ⚠️ 必须按**档位名**判，不许写成 `_kinds is not None`（--full 也是非 None，会把交付档降成轻档）。
    _light_tier = _tier in ("sec", "dev", "affect")

    picked, _skipped = [], {}
    for g in GATES:                      # 元组可能是 5 项或 6 项 ⇒ 不许 unpack，用索引
        name, argv, cwd, why, fast = g[0], g[1], g[2], g[3], g[4]
        quick = g[5] if len(g) >= 6 else None
        _why_skip = None
        if _kinds is not None and _class_of(name) not in _kinds:
            _why_skip = f"档位跳过（{_class_of(name)}）"
        elif _affect_names is not None and name not in _affect_names:
            _why_skip = "影响面未命中"
        elif a.fast and not fast:
            _why_skip = "--fast 跳过"
        elif a.only and a.only not in name:
            _why_skip = "--only 不匹配"
        if _why_skip:
            _skipped[_why_skip] = _skipped.get(_why_skip, 0) + 1
            continue
        picked.append((name, pick_argv(g, _light_tier, _tier == "full"), cwd, why))
    # ── 慢域档（DEF-20261130-11 ④）：**默认不动**（全量仍含慢域）；只有显式旗标才移出/单跑。
    #    为什么不一刀切移出：移出后"全量绿"就名不副实 ⇒ 必须是**显式选择**，且横幅+JSON 都出声，
    #    慢域另有 `--slow-only` 档可跑（判据阈值一个字不放宽）。
    _excluded_slow: list = []
    _all_names = {x[0] for x in picked}
    if a.exclude_slow and a.slow_only:
        print("✗ --exclude-slow 与 --slow-only 互斥（一个排除、一个只跑）")
        return 2
    if a.exclude_slow:
        _excluded_slow = sorted(n for n in _all_names if n in SLOW_DOMAINS)
        picked = [x for x in picked if x[0] not in SLOW_DOMAINS]
        print(f"⚠️ --exclude-slow：从本轮移出 {len(_excluded_slow)} 个慢域"
              f"（{'、'.join(_excluded_slow) or '无命中'}）—— **本轮不是全量覆盖**；"
              f"慢域请另跑 `--slow-only`。")
    elif a.slow_only:
        picked = [x for x in picked if x[0] in SLOW_DOMAINS]
        print(f"⏳ --slow-only：只跑 {len(picked)} 个慢域（其余域不在本轮结论里）")
    if a.dry_run:                      # B1：先看计划与预估，再决定跑不跑（dry-run 不跑域 ⇒ 不用确认）
        return _print_plan(picked, _skipped, as_json=a.json, tier=_tier)
    if not picked:
        print(f"bad_args: --only {a.only!r} 未匹配任何域")
        return 2
    # 显式选择**恰好等于全量** ⇒ 同样要确认（2026-11-03）：`--only` 宽子串、`--affect` 命中共享层
    # 都会落到这里 —— 那是"偷偷跑全量"的最后一条缝，必须堵死（仍然不降级、不静默）。
    if len(picked) == len(GATES) and _tier != "full" and not a.yes:
        print(f"✗ 拒绝执行：本次选择等于**全量**（{len(picked)}/{len(GATES)} 个域，档位={_tier}）"
              "—— 全量必须显式确认。")
        print("  处置：① 确认要跑全量 ⇒ 加 `--yes`（或改 `--full --yes`）；"
              "② 只想跑一部分 ⇒ 收窄选择（`--affect` 给更具体的路径 / `--only` 给更长的子串）。")
        try:
            _LOG.event("gate.refused", f"选择等于全量但未确认（{_tier}）", rc=2, quiet=True)
        except Exception:                           # noqa: BLE001
            pass
        if a.json:
            _emit_env("全项目门禁", False,
                       data={"failed": [], "warned": [], "skipped_marked": [],
                             "refused": "选择等于全量但未确认"})
        return 2

    # ------------------------------------------------------------------ 单例锁（2026-10-30，B0）
    # 同一时刻只允许一个门禁在跑。逃生阀 `ADATA_GATE_NO_LOCK=1`（只在排查"锁本身有问题"时用，
    # 不改变任何域的判据；用了它就要自己承担三份重复跑）。
    # 🆕 2026-11-08：`--wait-lock S` ⇒ 被占时**有界等待**（60/120/240 退避，总等待 ≤480s）。
    # 🔴 2026-11-12：上限抬到 1800s（老板拍 B：门禁让路；见 `LOCK_WAIT_MAX_S` 段注释）。
    #    等待期间不持锁、不跑域 ⇒ 单写者语义不变；等不到 ⇒ 与旧行为**逐字相同**（rc=4）。
    # 数据让路（2026-11-12）：**先看日更写锁**，有活跃写方就等（有界），不抢数据写窗口。
    # 与门禁单例锁是**两把不同的锁**：这里只等、不持有任何东西；等不到照常继续。
    _data_waited, _data_seen = (0.0, [])
    if os.environ.get("ADATA_GATE_NO_LOCK") != "1" and getattr(a, "data_wait", 0):
        _data_waited, _data_seen = _yield_to_writers(getattr(a, "data_wait", 0))
    # 🔴 2026-12-02（DEF-20261112-10 ④）：让路的**结果**必须看得见 —— `_yield_to_writers` 以前
    #   只在"开始等"时打一行 stderr，等完却没人说（`_data_waited`/`_data_seen` 赋值后**全仓无消费点**）。
    #   这里补三件：① 人读一行；② 台账事件 `gate.data_yield`；③ 三个能跑到的 envelope 出口加两键。
    #   ⚠️ 只在**真让路过**时才出声/加键（5b）⇒ 不传 `--data-wait` 时 stdout 与 `--json` 逐字节不变。
    if _data_waited or _data_seen:
        _who = "; ".join("PID %s [%s] %s" % (h.get("pid"), h.get("key"), h.get("name"))
                         for h in _data_seen) or "（已释放）"
        print(f"⋯ 数据让路完成：等了 {_data_waited:.0f}s / 预算 {getattr(a, 'data_wait', 0)}s"
              f"｜最后看到的写方：{_who}")
        try:
            _LOG.event("gate.data_yield", f"数据让路 {_data_waited:.0f}s", quiet=True,
                       waited_s=round(_data_waited, 1),
                       budget_s=getattr(a, "data_wait", 0),
                       holders=[{k: h.get(k) for k in ("pid", "key", "name", "ts")}
                                for h in _data_seen])
        except Exception:                       # noqa: BLE001 —— 台账失败不影响判据
            pass
    # 2026-12-02（老板批 B 方案）：按档位取锁 —— 全量走全局单例，其余走域级分片。
    _conc_n = int(getattr(a, "concurrency", CONC_SLOTS_MAX) or CONC_SLOTS_MAX)
    if not (1 <= _conc_n <= CONC_SLOTS_MAX):
        print(f"✗ --concurrency {_conc_n} 未获批：并发上限 N={CONC_SLOTS_MAX}"
              f"（老板 2026-12-02 批；N>2 需重新评估内存红线 85%）—— 一个域都没跑。")
        return 2
    _lock_ok, _lock_info, _conc = acquire_conc_locks(
        sys.argv[1:], a, [x[0] for x in picked])
    _holder = (_lock_info or {}).get("holder") or {}
    _lock_waited = (_lock_info or {}).get("waited") or 0.0
    if not _lock_ok and (_lock_info or {}).get("mode") == "shard":
        _why = (_lock_info or {}).get("reason") or "域级锁冲突"
        print(f"⋯ 本轮**不执行**（rc=4）：{_why}")
        if (_lock_info or {}).get("holder"):
            _h = (_lock_info or {})["holder"]
            print(f"   持有者：PID {_h.get('pid')}（{_lock_age_min(_h)}）"
                  f" argv={' '.join(_h.get('argv') or [])}")
        for _b in ((_lock_info or {}).get("busy") or []):
            print(f"   占用中的分片锁：{_b}")
        print("   处置：① 等它结束（并发额度 N=%d，同时只许 %d 轮）；"
              % (CONC_SLOTS_MAX, CONC_SLOTS_MAX))
        print("         ② 换一个**不重叠**的域（`--only <别的域>`）；"
              "③ 或等重域独占窗口空出来（6 个重域全局独占）。")
        print("   口径：同域/重域冲突**立即拒绝、不排队**（不静默降级成「等锁」）。")
        try:
            _LOG.event("gate.conc_blocked", _why, quiet=True,
                       mode="shard", reason=_why,
                       holder_pid=((_lock_info or {}).get("holder") or {}).get("pid"))
        except Exception:                       # noqa: BLE001
            pass
        if a.json:
            print(json.dumps({"schema": 1, "ok": False, "command": "全项目门禁",
                              "data": {"gates": [], "failed": [], "warned": [],
                                       "skipped_marked": [], "conc": _lock_info}},
                             ensure_ascii=False))
        return RC_PARTIAL
    if not _lock_ok:
        # 2026-12-02（B 方案）：全量档也可能因为**分片轮在跑**被拒 —— 必须说清是哪一种，
        # 否则会打印成「已有门禁在跑：PID None」（holder 为空），让人以为是锁坏了。
        if (_lock_info or {}).get("reason"):
            print(f"⋯ 本轮**不执行**（rc=4）：{(_lock_info or {})['reason']}")
            for _b in ((_lock_info or {}).get("busy") or []):
                print(f"   分片锁占用：{_b}")
            print("   —— 全量档与任何域级分片轮**互斥**（不并存）："
                  "分片轮跑完再跑全量，或先 `--status` 看谁在跑。")
        else:
            print(f"⋯ 已有门禁在跑：PID {_holder.get('pid')}"
                  + (f" run_id={_holder.get('run_id')}" if _holder.get("run_id") else "")
                  + (f" started={_holder.get('ts')}" if _holder.get("ts") else "")
                  + f" （{_lock_age_min(_holder)}）"              f" argv={' '.join(_holder.get('argv') or [])}")
            print("   —— 本轮**不执行**（rc=4：不是失败，也不是成功）。")
        if _lock_waited:
            print(f"   —— **等锁超时**：等了 {_lock_waited:.0f}s（预算 --wait-lock "
                  f"{getattr(a, 'wait_lock', 0)}s）仍被占 ⇒ 本轮**未执行任何域**。")
        print("   —— 三个并行会话同时跑门禁会把同一批域算 3 遍"
              "（2026-10-30 实测：3 组 × 91 域，CPU 顶 100%、内存掉到 19GB）。")
        print("   —— 处置：① 等它结束再跑（无人值守场景给 `--wait-lock S`，最多等 80 分钟）；"
              "② 先看台账 `--status`（~10s，不跑任何域）；"
              "③ 只跑本次改动影响的域（`--only`）。")
        try:
            _LOG.event("gate.lock_blocked", f"被 {_holder.get('pid')} 挡住", quiet=True,
                       holder_pid=_holder.get("pid"), holder_argv=_holder.get("argv"),
                       holder_run_id=_holder.get("run_id"),
                       holder_ts=_holder.get("ts"), waited_s=_lock_waited,
                       wait_lock_s=getattr(a, "wait_lock", 0))
            if _lock_waited:
                # 单列一条：**"等过但没等到"**与"没等就放弃"是两种现场，仪表台/复盘要能分开数
                _LOG.event("gate.lock_wait_timeout",
                           f"等锁 {_lock_waited:.0f}s 仍被 {_holder.get('pid')} 占 ⇒ 未执行任何域",
                           quiet=True, holder_pid=_holder.get("pid"), waited_s=_lock_waited,
                           wait_lock_s=getattr(a, "wait_lock", 0))
        except Exception:                       # noqa: BLE001 —— 台账失败不影响判据
            pass
        if a.json:
            _emit_env("全项目门禁", False,
                      data=_with_data_yield(
                          {"gates": [], "failed": [], "warned": [],
                           "skipped_marked": [], "lock_holder": _holder,
                           "lock_waited_s": _lock_waited}, _data_waited, _data_seen))
        return RC_PARTIAL
    import atexit as _atexit
    if _conc is not None:
        _conc.start_sampler()
        _atexit.register(_conc.release_all)
        _atexit.register(_conc.write_reading)
    else:
        _atexit.register(_lock_release)

    # ---------------------------------------------------------------- 门禁自身完整性（2026-10-26，DEF-20261026-34）
    # **在跑任何域之前**：载体的洞（缺文件 / 不在 git 索引）会让后面 10 分钟的结论全部不可信，
    # 而且这类红长得像"某个域坏了"，实际是"门禁自己坏了"。见 `check_carriers()` 的注释。
    _ci_fail, _ci_warn = check_carriers()
    for _w in _ci_warn:
        print(f"⚠️ 门禁自身完整性：{_w}")
    if _ci_fail:
        print("=" * 96)
        print(f"✗ 门禁自身完整性 FAIL {len(_ci_fail)} 条 —— 不在错误的前提下继续跑域：")
        for _x in _ci_fail:
            print(f"   ✗ {_x}")
        try:
            _LOG.event("gate.integrity", f"FAIL {len(_ci_fail)} 条", rc=1, fails=_ci_fail, warns=_ci_warn)
        except Exception:                       # noqa: BLE001 —— 台账失败不影响判据
            pass
        if a.json:
            _emit_env("全项目门禁", False,
                      data=_with_data_yield(
                          {"gates": [], "failed": ["门禁自身完整性"],
                           "warned": [], "skipped_marked": [],
                           "integrity": {"fails": _ci_fail, "warns": _ci_warn}},
                          _data_waited, _data_seen))
        return 1
    try:
        _LOG.event("gate.integrity", "PASS", rc=0, domains=len(GATES), warns=_ci_warn, quiet=True)
    except Exception:                           # noqa: BLE001
        pass

    # ---------------------------------------------------------------- 并发写方前置提示（2026-10-18 新增）
    # **为什么加**：本门禁一次跑几分钟到十几分钟，而机械层（Windows 计划任务：日更 17:00 /
    # 加密每小时 / 研报 22:40 / 补拉 03:30）随时可能在这段窗口里写库写盘。今晚实测踩过：
    # 门禁 `--fast` 跑在「研报 22:40 那一轮」的窗口内 ⇒ `研报域质检` 报 R3/R5 红（两次复跑数字还在变），
    # `日志域质检` 报 L9 孤儿 `.tmp` 红（sweep 收完就绿）—— 都是**时序假象**，
    # 但它们在报告里与真红长得一模一样。**判据要在正确的时机跑，否则量的是噪声。**
    # 这条只做"提示 + 记录"，不判 rc（它不改变任何域的判据；写方是谁、该不该等，仍由人/Agent 判）。
    _busy = []
    try:
        sys.path.insert(0, str(CODE_ROOT / "scripts" / "v2"))
        import 日更机械 as _mech            # noqa: PLC0415 —— 只读它的锁接口，不启动任何东西
        for _h in _mech.lockfile_holders(exclude_key=""):
            _busy.append(str(_h))
    except Exception as _e:                 # noqa: BLE001 —— 前置提示失败绝不影响门禁本体
        _busy.append(f"（锁状态读不到：{type(_e).__name__}）")
    if _busy:
        print("⚠️ 并发写方提示：机械层有活着的写者 —— 某些域的红可能是**时序假象**，"
              "请先复跑该域再下结论（写方：%s）" % "；".join(_busy[:5]))
    # 🔴 2026-11-04（DEF-20261103-15）：这行是"回收计数"的唯一出口 ⇒ **失败必须同屏**。
    #    旧文案「已回收 N 个」在 29 个全删不掉的时候照样打 ⇒ 人以为清干净了（假绿模板）。
    if _swept.get("error"):
        print(f"⚠️ `_state\\tmp` 回收**没跑成**：{_swept['error']} —— 读不到 ≠ 没残留"
              f"（见 `_sweep_safe_tmp`）")
    elif _swept.get("reclaimed") or _swept.get("failed") or _swept.get("skipped_reparse"):
        _r = _swept
        print(f"（`_state\\tmp` 7 天前残留 {_r['older']} 个：**回收 {_r['reclaimed']} 个** / "
              f"**失败 {_r['failed']} 个**{('：' + '、'.join(f'{k}={v}' for k, v in sorted(_r['reasons'].items()))) if _r['reasons'] else ''}"
              f"{(' / 跳过 junction ' + str(_r['skipped_reparse']) + ' 个') if _r.get('skipped_reparse') else ''}"
              f" —— 见 `_sweep_safe_tmp`）")
        if _r["failed"]:
            print(f"  ⚠ 删不掉的 {_r['failed']} 个留在 `_state\\tmp`（首个原因：{_r['first_error']}）"
                  f" ⇒ 空间**不可审计也不可回收**，处置见 `磁盘水位.py` 的 `_state\\tmp` 行（需人清 ACL）")
    for _sc in (_swept.get("selfcheck") or []):
        print(f"  ✗ **清理计数自证失败**：{_sc}")

    # ---------------------------------------------------------------- 复用当日已跑（2026-11-12，老板拍 C）
    # 为什么（老板 2026-11-12 实测）：一天 **4 轮**全量门禁 / 4.8h，其中 3 轮是会话自己加的，
    # 与数据更新抢同一台机器 —— **减轮次比抬预算杠杆大**。本旗标**只认显式**（不加就不复用，
    # 不给"忘了跑"开后门）；命中时**强制重跑「数据水位（九域）」**（加强一：b1~b3 的原始层增量
    # 不在"晚于最后一次数据写"的条件里），其余域复用那一轮的 rc / 结论（红照红、4 照 4）。
    _reuse_rid, _reuse_rec, _reuse_note = None, None, ""
    if a.reuse_today:
        if _tier != "full":
            _reuse_note = f"⚠️ --reuse-today 只在 --full 档生效（当前档位={_tier}）⇒ 未复用"
            print(_reuse_note)
        else:
            _runs_today = _load_runs(1)
            _rid, _why = _reuse_candidate(_runs_today, time.strftime("%Y-%m-%d"),
                                          _last_data_write_ts())
            if _rid:
                _reuse_rid, _reuse_rec = _rid, _runs_today[_rid]
                print(f"♻️ --reuse-today 命中：{_why}")
                print(f"   ⇒ 本轮只重跑「{WATER_DOMAIN}」（强制），其余 {len(_reuse_rec['doms']) - 1} 个域"
                      f"复用该轮 rc/结论（红照红、未跑完照 4）。")
                _water_pick = [x for x in picked if x[0] == WATER_DOMAIN]
                if _water_pick:
                    picked = _water_pick
                else:
                    # 名字漂移 = 门禁自己的洞 ⇒ **不复用**（fail-closed：宁可多跑一轮，不许假绿）
                    print(f"   ⚠️ GATES 里找不到「{WATER_DOMAIN}」⇒ 放弃复用、按全量跑（fail-closed）")
                    _reuse_rid, _reuse_rec = None, None
            else:
                _reuse_note = f"（--reuse-today 未命中：{_why}）⇒ 按全量跑"
                print(_reuse_note)

    rows, warned, failed = [], [], []
    partial: list = []
    _FAIL_LOGS.clear()             # 2026-11-19：失败域日志索引按轮清空（视图只反映本轮）
    _REUSED_NO_LOG.clear()         # 同上：复用域的"无日志"标记也按轮清空
    _n_total = len(picked)
    # ── 逐域进度文件（13-02 ② / 30-11 ③）：外部**看文件**就能回答"跑到第几域、多久没动"，
    #    不再依赖 stdout（stdout 可能被包装器/管道吞掉）。fail-soft：写不下去不影响任何 rc。
    _prog_path = _progress_path(_current_run_id())
    _prog = {"schema": 1, "kind": "gate_progress", "run_id": _current_run_id(),
             "pid": os.getpid(), "state": "running",
             "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
             "argv": sys.argv[1:], "tier": _tier, "total": _n_total, "done": 0,
             "current": None, "domains": []}
    _progress_write(_prog_path, _prog)
    for _i, (name, argv, cwd, why) in enumerate(picked, 1):
        t0 = time.time()
        _slow_tag = "（慢域）" if name in SLOW_DOMAINS else ""
        _prog["current"] = {"i": _i, "name": name, "slow": name in SLOW_DOMAINS,
                            "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                            "elapsed_s": 0.0}
        _prog["domains"].append({"i": _i, "name": name, "state": "running",
                                 "started_at": _prog["current"]["started_at"],
                                 "seconds": None, "rc": None})
        _progress_write(_prog_path, _prog)
        _hb_stop = _heartbeat_start(_i, _n_total, name, t0, _prog_path, _prog)
        # 🔴 2026-11-08 加：**逐域进度行**（`IMP-20261102-15` / 老板原话「不用跑门禁了十几分钟
        # 都没有结果」）。此前域循环**零输出**，结果表要到全部跑完才打 ⇒ 外部无法区分
        # 「在跑慢域」与「挂死了」（历史事故：12.4 分钟一字不写，实际只是慢）。
        # 只加 stdout 行：**不改任何判据、不改 rc、不改域集**；`flush=True` 是重点（不然被缓冲掉）。
        print(_progress_line(_i, _n_total, name + _slow_tag, "start"), flush=True)
        # 🔴 2026-10-14 加超时（起因：实测门禁在「Rust 四环 test」卡死 22 分钟、
        # CPU 零增长，而我当时误判成"卡死"并 kill 掉 —— 复盘发现真相是**慢**（策略层套件
        # 120s + 机械任务在并发争 I/O）。但"卡住无输出且无退出"这种形态必须能被区分出来：
        # 现在超时即判 rc=124（与 Unix timeout 同约定）+ 显式文案，**不再无限等**。
        # 缺省 1800s：够覆盖实测最慢的域（原始层质检 ~495s（2026-11-20 夜链实测，
        # 来源 `工作区\夜链_20261120`；旧注释写 ~180s 是修复前的读数）、期货质检 184s→3.3s、策略层 120s），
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
                # 🔴 2026-11-19（原始层质检孤儿事故）：`subprocess.run` 换成 `进程树.run` ——
                # 语义逐字相同（超时仍抛 `TimeoutExpired` ⇒ 下面照旧 rc=124），唯一区别是超时时
                # **先 `taskkill /F /T` 收子树、再杀父**。旧写法只杀直接子进程，孙辈（域脚本
                # fire-and-forget 拉起的 `backup auto` 等）会带着管道句柄活下来（同一夜实测：
                # 4 个 1800s 超时的 `原始层质检.py` 里有活到 07:41、烧了 113,572 CPU 秒的）。
                _run = _进程树.run if _进程树 is not None else subprocess.run
                r = _run([PY] + argv, stdout=_fo, stderr=_fe, cwd=cwd, timeout=a.timeout,
                                   # 子进程也钉 UTF-8（2026-10-02 交付评估）：`tests/run_all.py`
                                   # 汇总行同样打印 `✓`，默认 GBK 下会崩 ⇒ 本域**假红**
                                   # （实测门禁同款调用 rc=1 + UnicodeEncodeError，而套件本身全绿）。
                                   # TMP/TEMP/TMPDIR（2026-10-22）：域脚本的 mkdtemp 不许落仓根
                                   # —— 见 `_safe_tmp_root()` 与「仓根洁净度」域。
                                   env={**os.environ, "PYTHONIOENCODING": "utf-8",
                                        "TMP": _SAFE_TMP, "TEMP": _SAFE_TMP, "TMPDIR": _SAFE_TMP,
                                         "ADATA_CODE_ROOT": str(CODE_ROOT),
                                         "ADATA_ROOT": str(ROOT)})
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
        # 域结束：停心跳 + 进度文件记 rc/耗时（13-02 的"文件级可观测"就是这一行行堆出来的）
        try:
            _hb_stop.set()
        except Exception:                                 # noqa: BLE001
            pass
        _prog["current"] = None
        _prog["done"] = _i
        try:
            _prog["domains"][-1].update({"state": "done", "seconds": round(el, 1), "rc": rc})
        except (IndexError, KeyError):
            pass
        _progress_write(_prog_path, _prog)
        tail = [ln.strip() for ln in out_all.splitlines() if ln.strip()][-1:] or ["（无输出）"]
        concl = scan_conclusion(out_all)      # 2026-10-20：可归因摘要（结论行优先，见 scan_conclusion）
        has_warn, has_skip = scan_verdict(out_all)
        # ── JSON 优先（B2，2026-10-30）：域自报的 verdict 比"从 rc 猜"更细，但**只许加严**
        #    （rc≠0 仍是失败；rc=0 而 JSON 说 FAIL ⇒ 判红）。找不到 envelope ⇒ 零行为变化。
        _env = scan_envelope(out_all)
        _jd = _env.get("data") or {}
        rc, _vd, has_warn, has_skip, _json_note = decide_verdict(
            rc, _jd, has_warn, has_skip, env_ok=_env.get("ok") if _env else None)
        # 逐域收尾进度行（2026-11-08）：与开头那行配对，一眼看出"这一域跑完了、用了多久"。
        # tag：✓ 通过 / ✗ 失败 / ⋯ 未跑完（rc=4）—— 与末尾结果表的符号同一套。
        _tag = "ok" if rc == 0 else ("partial" if rc == RC_PARTIAL else "fail")
        print(_progress_line(_i, _n_total, name, _tag, el), flush=True)
        rows.append((name, rc, round(el, 1), why, tail[0][:90], has_warn, has_skip, concl[:160]))
        # 🔴 2026-11-19：失败域**完整内层 stdout** 落盘（见 `_persist_domain_log` 的注释）。
        #    只在 rc≠0 时写 ⇒ 全绿轮一个文件都不产生；写不下去就跳过，**不动 rc、不动任何判据**。
        if rc != 0:
            _lp = _persist_domain_log(_current_run_id(), name, out_all)
            if _lp is not None:
                _FAIL_LOGS[name] = str(_lp)
        # 统一日志：逐域一条结构化事件（谁跑多久、rc 几、WARN/SKIP 判读、尾行）
        # —— 人读表已由 tee 收进日志，这条让它能被 日志.py stats/grep 按域直接筛（域级耗时对比）
        # quiet=True：人读表已由 tee 收进日志，这条只为机器侧按域筛（别污染门禁的人读表格）
        # 🔴 2026-10-26（DEF-20261026-23 ③）：补**归因三元组** —— 判据 id（`carrier`）/
        #    `repro` 复现命令 / `errors`（失败域的输出全文，截 8000 字）。起因：老板问
        #    「20:59 那次 derive 无法归属」，同一形态在门禁台账上是"只知道某个域 rc=1、
        #    不知道该跑哪条命令去复现"。**只加字段，不改 rc、不改任何判据。**
        # 🆕 B2（2026-10-30）：再加**域自报**的归因 —— checks 条数 / kind / next_step / JSON 覆盖说明。
        # ⚠️ 各域 envelope 的 `data` 结构**不统一**：有的域自己就有 `checks` 字段且是**数字**
        #    （2026-10-30 实测：批量加 `--json` 后第 20 个域把它当 list 做 `len()` ⇒ TypeError 崩了整轮）。
        #    ⇒ 一律当"可能不是序列"来取，**不许假设它是数组**。
        _cks = _jd.get("checks")
        _LOG.event("gate.domain", f"{name} rc={rc}", quiet=True,
                   rc=rc, verdict=_vd, seconds=round(el, 1), warn=has_warn, skip=has_skip, why=why,
                   tail=tail[0][:200], conclusion=concl[:200],
                   carrier=_carrier_of(argv), repro=_repro_cmd(argv),
                   checks_n=(len(_cks) if isinstance(_cks, (list, tuple)) else 0),
                   json_kind=_jd.get("kind"),
                   json_next=_jd.get("next_step"),
                   json_override=(_json_note or None),
                   errors=(out_all[:8000] if rc != 0 else None))
        # 🔴 rc=4(PARTIAL) **不进 failed**：那是"没跑完"，与"失败了"处置完全不同
        #    （等下一轮续 vs 立刻查）。它会单列进 `partial`，并让门禁整体返回 4 ——
        #    **不返回 0**：只做了三成却报成功，正是 2026-10-14 刻意防掉的静默降级。
        if rc == RC_PARTIAL:
            partial.append((name, rc, out_all))
        elif rc != 0:
            failed.append((name, rc, out_all))
        elif has_warn:
            warned.append(name)

    if _reuse_rec:
        # 复用域**合成 rows**：与真跑的行同构（name/rc/秒/why/tail/warn/skip/concl），
        # 因此 JSON、人读表、`failed/partial/warned` 三条归并路径**一个字都不用改**。
        _reused_ok = 0
        for _n, (_rc, _ts) in _reuse_rec["doms"].items():
            if _n == WATER_DOMAIN:
                continue                    # 水位域本轮已重跑，用新读数（加强一）
            _cd = _reuse_rec["concl"].get(_n, "")
            _hw = "WARN" in _cd
            _hs = "SKIP" in _cd
            _sec = _reuse_rec["secs"].get(_n)
            rows.append((_n, _rc, float(_sec or 0.0), f"复用 {_reuse_rid}",
                         (_cd[:90] or "（复用该轮结论）"), _hw, _hs, _cd[:160]))
            # 2026-11-19（Lead）：复用域**本轮没有内层输出** ⇒ 只指"上一次真跑"的那份日志；
            # 取不到就登记到 `_REUSED_NO_LOG`（人读写「复用，无本轮输出」），**绝不新造空文件**。
            _rlp = _reuse_log_path(_reuse_rid, _n)
            if _rlp:
                _FAIL_LOGS[_n] = _rlp
            elif _rc != 0:
                _REUSED_NO_LOG.add(_n)
            if _rc == RC_PARTIAL:
                partial.append((_n, _rc, f"复用 {_reuse_rid}：{_cd}"))
            elif _rc != 0:
                failed.append((_n, _rc, f"复用 {_reuse_rid}：{_cd}"))
            elif _hw:
                warned.append(_n)
            else:
                _reused_ok += 1
        print(f"♻️ 已复用 {len(_reuse_rec['doms']) - 1} 个域（绿 {_reused_ok}）"
              f"｜本轮实跑 1 个域「{WATER_DOMAIN}」")

    # ── 分域耗时基线 + 慢域判读（30-11 ①④；只加读数/提示，**不动任何判据与 rc**）──────
    _total_s = sum(float(r[2]) for r in rows)
    _base = _load_baseline()
    _slow = _slow_vs_baseline(rows, _base)
    _base_path = _write_baseline(rows, _current_run_id(), _tier, _total_s)
    _prog["state"] = "done"
    _prog["total_seconds"] = round(_total_s, 1)
    _prog["slow_vs_baseline"] = _slow
    _progress_write(_prog_path, _prog)
    if _slow:
        print(f"\n⚠️ {len(_slow)} 个域慢于基线 2×（基线 = 上次全量："
              f"{(_base.get('run_id') or '无')} / {_base.get('total_seconds')}s）：")
        for _x in sorted(_slow, key=lambda d: -d["ratio"]):
            print(f"   · {_x['name']}：本次 {_x['seconds']}s vs 基线 {_x['baseline_s']}s"
                  f"（{_x['ratio']}×）")
        print("   —— 判读：先看该域内层输出/进度文件，再决定是数据变大还是真退化；"
              "**不改判据阈值**。")

    # 退出码语义只在**一处**算（2026-10-26 DEF-20261026-23 ②）。
    # 🆕 2026-11-12（DEF-20261112-06）：**先把域级结论落盘，再走人读/JSON 两个视图** ——
    #    `--json` 与表格都是"视图"，视图挂掉不许把结论一起带走（rc=3 只留给 main 自己崩）。
    _exit = exit_code_of(failed, partial, warned, a.fail_on_warn)
    _reuse_info = ({"run_id": _reuse_rid, "domains": len(_reuse_rec["doms"]),
                    "finished_at": _reuse_rec.get("finish_ts"),
                    "forced_rerun": WATER_DOMAIN} if _reuse_rec else None)
    if a.json:
        _pdata = {
            "gates": [{"name": n, "rc": rc, "seconds": s, "why": w,
                       "tail": t, "conclusion": cd,
                       "verdict": verdict_of_rc(rc),
                       "warn": hw, "skip": hs}
                      for n, rc, s, w, t, hw, hs, cd in rows],
            "failed": [n for n, _, _ in failed],
            # 2026-11-19（Lead）：失败域的**完整内层 stdout** 落盘路径
            # （`_state/门禁/<runId>/<域slug>.log`；未写成 ⇒ log_path 为 None）。
            # 只增字段，不动 `failed` 原有形态（下游按名字取用不受影响）。
            "failed_domains": [{"name": n, "rc": rc,
                                "log_path": _FAIL_LOGS.get(n)}
                               for n, rc, _ in failed],
            # 2026-10-27（DEF-20261026-23 ②）：rc=4「未跑完」单列
            "partial": [n for n, _, _ in partial],
            "warned": warned,
            "skipped_marked": [n for n, _, _, _, _, _, hs, _ in rows if hs],
            # 2026-11-12（老板拍 C）：复用当日已跑的可机器核对读数
            "reused": _reuse_info,
            "reuse_note": (_reuse_note or None),
            # 2026-11-12（DEF-20261112-06）：落盘路径（stdout 挂了也能找到）
            # 2026-12-01（DEF-20261130-11 ①）：分域耗时基线 + 慢域判读
            "total_seconds": round(_total_s, 1),
            "domain_timings": {n: float(s) for n, rc, s, *_ in rows},
            "slow_vs_baseline": _slow,
            "excluded_slow": _excluded_slow,
            "baseline_path": (str(_base_path) if _base_path else None),
            "progress_path": (str(_prog_path) if _prog_path else None),
            "summary_path": None,
        }
        # summary 路径由 emit_summary 写盘后补进 payload（先落盘、后打印）
        _sp, _serr = persist_summary(rows, failed, partial, warned, tier=_tier,
                                     argv=sys.argv, exit_code=_exit, reuse=_reuse_info)
        _pdata["summary_path"] = (str(_sp) if _sp else None)
        _pdata["summary_error"] = _serr
        try:
            _emit_env("全项目门禁", _exit == 0,
                      data=_with_data_yield(_pdata, _data_waited, _data_seen))
        except OSError as _e:                          # noqa: F841
            _stdout_dead(_e, _sp, _serr)
        return int(_exit)
    return emit_summary(rows, failed, partial, warned, tier=_tier, argv=sys.argv,
                        exit_code=_exit, reuse=_reuse_info, fast=a.fast,
                        fail_on_warn=a.fail_on_warn)


if __name__ == "__main__":
    # 🔴 DEF-20261113-02：运行中 stdout 断管 ⇒ 收口成 abort 记录 + rc=3（**不再带死管道跑到底**）。
    #    为什么放在最外层：断管可能发生在任意一次 print（域进度、收尾表、JSON 信封）。
    try:
        if _IS_PROBE:                     # 探测型：不写 run.start / run.finish（见 _PROBE_TOKENS 注释）
            sys.exit(main())
        # rc 落账（run.finish）；断管由 `_run_guarded` 在记账层**内**收口成 rc=3
        #（2026-12-07：放在记账层之外会让 日志.run 记成「未捕获异常」+ 无 finish）
        sys.exit(_LOG.run(_run_guarded))
    except _StdoutDead as _e:
        _ap = _write_abort(_current_run_id(), "stdout_dead", "runtime", str(_e), sys.argv[1:])
        try:
            sys.__stderr__.write(f"[门禁] 运行中 stdout 断管（{_e}）—— "
                                 f"abort 记录 {_ap}；结论/进度见 _state\\门禁；rc=3\n")
            sys.__stderr__.flush()
        except Exception:                                 # noqa: BLE001
            pass
        sys.exit(3)
