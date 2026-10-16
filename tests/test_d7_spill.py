# -*- coding: utf-8 -*-
r"""D7 回归判据 —— 策略执行连接的 **DuckDB 溢写堆积**（2026-10-15）

缺陷正本与证据：`E:\A-data\工作区\加密做空策略_20261015\D7_溢写证据.md`

现象：一次回测在 `E:\A-data\apps\.tmp\` 堆了 **19 个 `duckdb_temp_storage_*.tmp` / 47.54 GB**。
根因：`apps\strategy\ctx.py::StrategyContext._open_con()` **没有** `SET temp_directory /
memory_limit / threads` ⇒ 走 DuckDB 默认值（`memory_limit` = 机器内存 80% ≈ 25 GiB、
`threads=12`、`temp_directory` = **相对路径** `.tmp` **按 cwd 解析** ⇒ cwd=`E:\A-data\apps`
时溢写落进仓库内、无容量守卫）。对照：`sources.py` 的**六个物化点都显式设了**同三项
（`threads=4 / memory_limit='4GB' / temp_directory=<dest>/tmp`）—— 只有策略执行连接漏了。

判据三条（**判据必须能红**：2026-10-15 实测「32MB + 300 万行排序」稳定触发溢写，
见 T2 顶注；不许把它写成永真）：
  T1 配置断言：连接建好后 `current_setting` 三项 == 显式设定（temp_directory 归一比较）
  T2 溢写目录行为断言（**主体**）：极小 memory_limit 下真跑会溢写的查询 ⇒
     ① 溢写文件出现在**指定 tmp 目录**；② 仓库内 `apps\.tmp` **新增文件数 = 0**
  T3 负例/回归：不传 `tmp_dir` 时解析结果**不得**是 `apps\.tmp` 或相对 `.tmp`
     （必须是绝对路径且不在 `E:\A-data\apps` 下）

依赖：仅 duckdb / pandas（离线自包含，不连业务库、不读快照）；`--full` 无额外含义。

用法：`E:\A-data\.venv\Scripts\python.exe apps\strategy\tests\test_d7_spill.py` → rc 0/1
（可从任意 cwd 运行；T2 会在收尾**清理自己造的溢写文件**，但**先断言后清理**）
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

# 🔴 stdout/stderr 强制 UTF-8（同 run_all.py 的口径）：管道/重定向下 Windows 默认 GBK，
#    本文件打印 `✓`/`✗`/`⚠` ⇒ 不加这行会 UnicodeEncodeError 变成**假红**。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]                                   # apps\strategy\tests → E:\A-data
sys.path.insert(0, str(REPO / "apps"))                   # `import strategy.*`（同 test_etf_source.py 口径）

import duckdb                                                          # noqa: E402
import pandas as pd                                                    # noqa: E402

from strategy.ctx import StrategyContext                               # noqa: E402
from strategy.errors import BadArgs                                    # noqa: E402

PASS = FAIL = SKIP = 0
APPS_TMP = REPO / "apps" / ".tmp"          # D7 事故现场（仓库内，无容量守卫）
TMP_MARK = "duckdb_temp_storage_"          # DuckDB 溢写文件前缀（实测：duckdb_temp_storage_<SIG>-N.tmp）


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  ✓ {name}" + (f"  {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"  ✗ {name}  {detail}")


def skip(name: str, why: str) -> None:
    """显式 SKIP：**打印原因**、不计 PASS 也不计 FAIL —— 绝不把判据放宽成永真。"""
    global SKIP
    SKIP += 1
    print(f"  ⚠ SKIP {name}\n      原因：{why}")


def _norm(p) -> str:
    """路径归一：反斜杠 → 正斜杠、去尾斜杠、小写（Windows 盘符不敏感）。"""
    return str(p).replace("\\", "/").rstrip("/").lower()


def _count_files(d: Path) -> int:
    """目录内文件数（目录不存在 ⇒ 0）。"""
    try:
        return sum(1 for f in os.listdir(d) if os.path.isfile(os.path.join(d, f)))
    except FileNotFoundError:
        return 0


def _spill_files(d: Path) -> list[Path]:
    try:
        return sorted(Path(d) / f for f in os.listdir(d)
                      if f.startswith(TMP_MARK) and f.endswith(".tmp"))
    except FileNotFoundError:
        return []


def _small_bars(n: int = 12) -> pd.DataFrame:
    ts = pd.Timestamp("2026-01-05 09:30:00")
    return pd.DataFrame({
        "ts_code": ["T.SH"] * n,
        "time": [ts + pd.Timedelta(minutes=15 * i) for i in range(n)],
        "open": [10.0 + i for i in range(n)],
        "high": [10.5 + i for i in range(n)],
        "low": [9.5 + i for i in range(n)],
        "close": [10.2 + i for i in range(n)],
        "vol": [1000.0 + i for i in range(n)],
        "amount": [10200.0 + i for i in range(n)],
    })


def t1_config(tmp: Path) -> None:
    """T1：连接必须显式设 threads=4 / memory_limit 4GB 级 / temp_directory=指定目录。"""
    print("== T1 配置断言：StrategyContext 连接的三项显式设定 ==")
    ctx = StrategyContext(_small_bars(), freq="15m", tmp_dir=tmp)
    con = ctx._open_con()                                                   # noqa: SLF001
    try:
        td = con.execute("SELECT current_setting('temp_directory')").fetchone()[0]
        ml = con.execute("SELECT current_setting('memory_limit')").fetchone()[0]
        th = int(con.execute("SELECT current_setting('threads')").fetchone()[0])
        print(f"    temp_directory={td!r}  memory_limit={ml!r}  threads={th}")
        check("temp_directory == 传入 tmp_dir（归一比较）", _norm(td) == _norm(tmp),
              f"\n        实际 {_norm(td)}\n        期望 {_norm(tmp)}")
        # memory_limit 必须是 4GB 级（≤8GB）：DuckDB 把 '4GB' 回读成 '4.0 GiB'，故按字节比
        n_bytes = con.execute(
            "SELECT current_setting('memory_limit')::VARCHAR").fetchone()[0]
        gib = None
        for unit, mul in (("GiB", 1024 ** 3), ("MiB", 1024 ** 2), ("KiB", 1024), ("B", 1)):
            if n_bytes.strip().endswith(unit):
                try:
                    gib = float(n_bytes.strip()[: -len(unit)]) * mul
                except ValueError:
                    gib = None
                break
        check("memory_limit 为 4GB 级（≤ 8GiB，硬约束 8 禁止抄 14GB 惯例）",
              gib is not None and gib <= 8 * 1024 ** 3,
              f"读出 {ml!r} ⇒ {gib} 字节" if gib is not None else f"读不出字节数：{ml!r}")
        check("threads == 4（与 sources.py 六个物化点同口径）", th == 4, f"实际 {th}")
        # 连接真的可用（不是只设了参数却建不出视图）
        n = con.execute("SELECT count(*) FROM bars").fetchone()[0]
        check("连接可用且 bars 视图已建（SQL 真的能跑）", int(n) == 12, f"行数 {n}")
    finally:
        con.close()


def t2_spill(tmp: Path) -> None:
    """T2（判据主体）：溢写**真的发生**，且**落在指定目录**、仓库内 `apps\\.tmp` 新增 0 个文件。

    触发条件（2026-10-15 实测，见 `工作区\\加密做空策略_20261015\\_probe_d7_spill.py`）：
    `memory_limit='32MB'` + 300 万行自生成表做窗口排序 ⇒ 8 个溢写文件 / ~142 MB。
    ⚠️ 不许放宽成永真：若本机不触发 ⇒ 降一档（8MB）重试，仍不触发则 **SKIP 并打印原因**，
       T1/T3 的硬断言不受影响。
    """
    print("== T2 溢写目录行为断言：溢写必须落在指定 tmp 目录，apps\\.tmp 新增 = 0 ==")
    n0 = _count_files(APPS_TMP)
    print(f"    baseline：{APPS_TMP} 文件数 = {n0}"
          + ("（目录不存在 ⇒ 0）" if not APPS_TMP.exists() else ""))
    tmp.mkdir(parents=True, exist_ok=True)
    # 清掉上一次遗留（只清本目录的溢写文件；不清仓库内任何东西）
    for f in _spill_files(tmp):
        f.unlink()
    ctx = StrategyContext(_small_bars(), freq="15m", tmp_dir=tmp)
    con = ctx._open_con()                                                   # noqa: SLF001
    ok_spill = False
    detail = ""
    hit_mem = ""
    try:
        for mem in ("32MB", "8MB"):
            con.execute(f"SET memory_limit='{mem}'")
            _td = con.execute("SELECT current_setting('temp_directory')").fetchone()[0]
            print(f"    触发档：SET memory_limit='{mem}' + 300 万行窗口排序"
                  f"（temp_directory={_td!r}）")
            try:
                con.execute(
                    "CREATE OR REPLACE TABLE big AS SELECT i AS id, (i*7919)%1000003 AS v, "
                    "sin(i)*1000 AS x FROM range(3000000) t(i)")
                con.execute(
                    "SELECT count(*) FROM (SELECT id, row_number() OVER "
                    "(PARTITION BY v ORDER BY x) AS rn FROM big) q WHERE rn = 1").fetchone()
            except duckdb.Error as e:
                detail = f"档 {mem}：查询失败 {type(e).__name__}: {str(e).splitlines()[0]}"
                print(f"      ✗ {detail}")
                continue
            # ⚠️ **必须就地定格读数**：降档重试时下一轮会清空本目录，且 `con.close()` 会把
            #    还活着的溢写文件删掉 ⇒ 出了这个作用域再数就永远是 0（2026-10-15 首轮
            #    实测踩到：日志里明明"溢写发生 8 个 / 143.7 MB"，断言却读到 0 个）。
            files = _spill_files(tmp)
            size_mb = sum(f.stat().st_size for f in files) / 1e6
            detail = f"档 {mem}：溢写文件 {len(files)} 个 / {size_mb:.1f} MB（{tmp}）"
            print(f"      {'✓ 溢写发生' if files else '✗ 无溢写'}  {detail}")
            if files:
                ok_spill, hit_mem = True, mem
                break
    finally:
        con.close()

    n1 = _count_files(APPS_TMP)
    print(f"    after：{APPS_TMP} 文件数 = {n1}")
    try:
        if not ok_spill:
            skip("T2 溢写落在指定 tmp 目录（本机不触发溢写）", detail or "两档均未产生溢写文件")
        else:
            check("溢写文件出现在指定 tmp 目录（duckdb_temp_storage_*.tmp）", True,
                  f"命中档 {hit_mem}；{detail}")
        # ② 无条件断言：不论有没有溢写，仓库内 `apps\.tmp` 都不许新增文件
        check("仓库内 apps\\.tmp 新增文件数 == 0", n1 == n0, f"{n0} → {n1}")
    finally:
        # 先断言后清理：别把 GB 级临时文件留在地上（D7 教训）
        removed = 0
        for f in _spill_files(tmp):
            try:
                f.unlink()
                removed += 1
            except OSError:
                pass
        print(f"    收尾：已清理本目录溢写文件 {removed} 个（清理前已断言）；"
              f"另确认 {APPS_TMP} 文件数仍为 {_count_files(APPS_TMP)}（D7 事故现场不许有货）")


def t3_default(tmp: Path) -> None:
    """T3 负例/回归：不传 tmp_dir 的解析结果**不得**是 `apps\\.tmp`（含相对 `.tmp` 按 cwd 解析）。"""
    print("== T3 负例/回归：缺省溢写目录不得是 apps\\.tmp 或相对 .tmp ==")
    from strategy.ctx import _resolve_tmp_dir                              # noqa: E402
    d = _resolve_tmp_dir(None)
    print(f"    缺省解析 = {d}")
    check("是绝对路径", Path(d).is_absolute(), f"{d}")
    apps_tmp = (REPO / "apps" / ".tmp").resolve()
    cwd_tmp = (Path(os.getcwd()) / ".tmp").resolve()                       # 相对 `.tmp` 按 cwd 的落点
    check("不是 `.tmp` 相对路径名（Path('.tmp') 这种）", Path(str(d)) != Path(".tmp"), f"{d}")
    check("不等于仓库内 apps\\.tmp", Path(d).resolve() != apps_tmp, f"{d} vs {apps_tmp}")
    try:
        under_apps = Path(d).resolve().is_relative_to((REPO / "apps").resolve())
    except ValueError:
        under_apps = False
    check("不在 E:\\A-data\\apps 目录之下", not under_apps, f"{d} 在 apps/ 之下" if under_apps else "")
    check("不等于 cwd 解析出的 .tmp（防「相对路径按 cwd 落仓库」回归）",
          Path(d).resolve() != cwd_tmp, f"{d} vs {cwd_tmp}")
    check("目录已建出来（DuckDB 不会自建 temp_directory）", Path(d).is_dir(), f"{d}")
    # 环境变量通道（第二优先级）：ADATA_STRATEGY_TMP 必须能覆盖默认
    envdir = tmp / "env_override"
    old = os.environ.get("ADATA_STRATEGY_TMP")
    os.environ["ADATA_STRATEGY_TMP"] = str(envdir)
    try:
        d2 = _resolve_tmp_dir(None)
    finally:
        if old is None:
            os.environ.pop("ADATA_STRATEGY_TMP", None)
        else:
            os.environ["ADATA_STRATEGY_TMP"] = old
    check("环境变量 ADATA_STRATEGY_TMP 可覆盖缺省（第二优先级）",
          _norm(d2) == _norm(envdir) and envdir.is_dir(), f"{d2} vs {envdir}")
    # 显式参数优先级最高（本轮 T1/T2 已在用，这里钉住"参数 > 环境变量"）
    explicit = tmp / "explicit_wins"
    os.environ["ADATA_STRATEGY_TMP"] = str(envdir / "should_not_be_used")
    try:
        d3 = _resolve_tmp_dir(explicit)
    finally:
        if old is None:
            os.environ.pop("ADATA_STRATEGY_TMP", None)
        else:
            os.environ["ADATA_STRATEGY_TMP"] = old
    check("显式参数优先于环境变量", _norm(d3) == _norm(explicit), f"{d3} vs {explicit}")
    # fail-closed：目录建不出来 ⇒ BadArgs（不许静默退回默认）
    #   用「父路径是文件」+「不存在的盘符」两条通道，都不依赖机器上恰好的路径布局
    for label, bogus in (
        ("父路径是文件", HERE / "test_d7_spill.py" / "sub"),
        ("盘符不存在", "Q:\\adata_d7_no_such_drive\\tmp"),
    ):
        try:
            _resolve_tmp_dir(bogus)
            check(f"目录不可创建（{label}）时抛 BadArgs（fail-closed，不静默降级）", False,
                  f"未抛异常：{bogus}")
        except BadArgs as e:
            check(f"目录不可创建（{label}）时抛 BadArgs（fail-closed，不静默降级）", True,
                  f"{type(e).__name__}: {str(e).splitlines()[0][:100]}")
        except Exception as e:  # noqa: BLE001
            check(f"目录不可创建（{label}）时抛 BadArgs（fail-closed，不静默降级）", False,
                  f"抛的是 {type(e).__name__} 而不是 BadArgs：{e}")


def main() -> int:
    print("=" * 78)
    print("D7 · DuckDB 溢写堆积回归（策略执行连接）"
          f"\n仓库根：{REPO}\n事故现场：{APPS_TMP}")
    print("=" * 78)
    root = Path(tempfile.mkdtemp(prefix="d7_spill_"))
    print(f"本用例临时根：{root}\n")
    try:
        t1_config(root / "t1")
        print()
        t2_spill(root / "t2")
        print()
        t3_default(root / "t3")
    finally:
        shutil.rmtree(root, ignore_errors=True)
    print("\n" + "=" * 78)
    print(f"结果：PASS={PASS} FAIL={FAIL} SKIP={SKIP}")
    print("=" * 78)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
