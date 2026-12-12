# -*- coding: utf-8 -*-
r"""test_health_business.py —— H6「业务面可查且非空」的离线自测（DEF-20261027-05）。

跑法：`%PY% apps\live_core\tests\test_health_business.py`（rc=0 全绿）

## 这条判据在防什么（2026-10-27 现场）

服务器 `adata-ashare` 容器：H1~H5 全绿、`docker ps` 显示 `Up (healthy)`，而
`biz.day_adj` **查不到**（biz 湖的 `ducklake_data_file` 0 行，catalog 里还硬绑着
Windows 路径）⇒ `live daily` 每天崩。**基础设施绿 + 业务面空** 这种组合必须判红。

## 三个能变红的负例

| # | 造什么现场 | 期望 |
|:--|:--|:--|
| N1 | 湖根指到空目录（attach 必然失败） | H6 红 + 文案含「查不了」（不是「数据延迟」） |
| N2 | 表存在但 0 行 | H6 红 + 文案含「空表」 |
| N3 | 把 `judge_business` 改回 `return None`（假绿） | 本文件必须红 |

⚠️ 本文件**不碰**生产湖：N1 用 `ADATA_LAKE_ROOT` 指到临时空目录；N2 直接测纯函数。
"""
from __future__ import annotations

import io
import os
import shutil
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP.parent))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from live_core import health  # noqa: E402

_fail = 0
_pass = 0


def chk(name: str, cond: bool, detail: str = "") -> None:
    global _fail, _pass
    if cond:
        _pass += 1
    else:
        _fail += 1
        print(f"  [FAIL] {name} {detail}")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="live_core_h6_"))
    print("=== H6 业务面自测（DEF-20261027-05）===")
    try:
        # ── 纯函数：四种输入 ───────────────────────────────────────
        chk("P1 有行 ⇒ 绿", health.judge_business("ashare", n_rows=1, err=None) is None)
        e = health.judge_business("ashare", n_rows=0, err=None)
        chk("P2 空表 ⇒ 红且点名空表", bool(e) and "空表" in e, repr(e))
        chk("P2b 空表红文案带表名", bool(e) and "biz.day_adj" in e, repr(e))
        e = health.judge_business("ashare", n_rows=None, err="DATA_PATH 不匹配")
        chk("P3 attach 失败 ⇒ 红且点名「查不了」", bool(e) and "查不了" in e, repr(e))
        chk("P3b 查不了 ≠ 数据延迟（文案必须点出结构性）",
            bool(e) and "结构性" in e, repr(e))
        chk("P4 缺依赖（None+无错）⇒ 不判红",
            health.judge_business("crypto", n_rows=None, err=None, plane="crypto 数据面 x") is None)
        e = health.judge_business("crypto", n_rows=0, err=None, plane="crypto 数据面 bars_magic.parquet")
        chk("P5 crypto 判的是**容器数据面**（不是 lake 的 crypto.kline）",
            bool(e) and "crypto 数据面" in e and "crypto.kline" not in e, repr(e))

        # ── crypto 数据面（2026-12-12 H6 修正）三态 ─────────────────
        # 为什么改：容器运行期不依赖 lake（设计文档），原 H6 去 attach crypto.kline 必然
        # `RuntimeError: DuckLake catalog 不存在` ⇒ 容器永远 unhealthy（实测 FailingStreak 340 里的一条）。
        import duckdb as _dd
        st_c = tmp / "state_crypto"
        (st_c / "magic_work").mkdir(parents=True)
        plane = st_c / "magic_work" / "bars_magic.parquet"
        e = health._check_business("crypto", st_c)
        chk("N4 数据面文件缺失 ⇒ H6 判红", bool(e) and "查不了" in e, repr(e))
        _dd.connect().execute(
            f"COPY (SELECT 1 AS a WHERE 1=0) TO '{plane.as_posix()}' (FORMAT PARQUET)")
        e = health._check_business("crypto", st_c)
        chk("N5 数据面是空表 ⇒ H6 判红且点名空表", bool(e) and "空表" in e, repr(e))
        _dd.connect().execute(
            f"COPY (SELECT 1 AS a UNION ALL SELECT 2) TO '{plane.as_posix()}' (FORMAT PARQUET)")
        e = health._check_business("crypto", st_c)
        chk("P7 数据面有行 ⇒ H6 绿", e is None, repr(e))

        # ── N1 端到端负例：湖根不存在 ⇒ H6 红 ─────────────────────
        st = tmp / "state"
        st.mkdir()
        empty_lake = tmp / "no_such_lake"
        empty_lake.mkdir()
        old = os.environ.get("ADATA_LAKE_ROOT")
        os.environ["ADATA_LAKE_ROOT"] = str(empty_lake)
        try:
            buf = io.StringIO()
            with redirect_stdout(buf):
                e6 = health._check_business("ashare")
            out = buf.getvalue()
        finally:
            if old is None:
                os.environ.pop("ADATA_LAKE_ROOT", None)
            else:
                os.environ["ADATA_LAKE_ROOT"] = old
        chk("N1 空湖根 ⇒ H6 判红", bool(e6), repr(e6))
        chk("N1b 文案区分「查不了」而非「空表」",
            bool(e6) and "查不了" in e6, repr(e6))

        # ── --no-business 能关掉（无湖环境：构建期冒烟/单测）──────
        rc = health.check("ashare", st, no_heartbeat=True, no_business=True)
        buf = io.StringIO()
        with redirect_stdout(buf):
            health.check("ashare", st, no_heartbeat=True, no_business=True)
        chk("P6 --no-business 不出现 H6 行", "H6" not in buf.getvalue(),
            buf.getvalue()[:200])
        chk("P6b --no-business 下 rc 由其余判据决定（此处 H1/H2 缺失 ⇒ 1）", rc, 1)

        print(f"=== {_pass} PASS / {_fail} FAIL ===")
        return 1 if _fail else 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
