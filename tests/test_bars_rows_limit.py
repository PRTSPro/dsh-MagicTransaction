# -*- coding: utf-8 -*-
r"""bars 内存阀的**覆盖口**（DEF-20261025-02，2026-10-25）—— 判据层。

## 为什么要有这个套件

`input.rs` 的 `BAR_ROWS_LIMIT = 15_000_000` 原是**写死的常量**，没有覆盖口；
`main.rs` 的 intraday 载入又另写了一份 `15_000_000`（"同一个阀散落两处"）。
加密 1m 全窗回测（40 只 × 990 天 = 57,024,000 行）因此被 `rejected`，
1m 数据只能分段跑（分段丢了跨段持仓，与 5m 连续基线不可比）。

修法 = **显式 opt-in 的覆盖口** `ADATA_BAR_ROWS_LIMIT`（缺省逐位不变 + 非法值 fail-closed
+ 生效可见）。本套件钉四件事：

1. **缺省 = 15,000,000 且 source=default**（"这一轮没放宽"可判）；
2. **环境变量真的改了阀**（能变红的证明：同一个夹具 1200 行，缺省放行 / 设 1000 被拒，
   且被拒文案里的数字是 **1000** 不是写死的 15000000）；
3. **非法值 fail-closed**（0 / 负数 / 非数字 / 空串 / 超硬上限 ⇒ rc=2 bad_args，
   **不静默回落缺省**）；
4. **intraday 与 bars 共用同一来源**（`main.rs` 那处 15_000_000 已改吃同一解析器）。

## 与传统"自证式期望值"的区别

每条判据都**配对照运行**（同夹具、只改环境变量/不改），所以"断言全部为真"不可能由
"两处都写死 15M"这种退化实现满足：1200 行的夹具在缺省下必须**跑得通**，在 1000 下必须
**被拒**——两者不可能同时为一个写死的常量。

跑法：`%PY% apps\strategy\tests\test_bars_rows_limit.py`（run_all.py 已登记）
依赖：`strategy.exe`（缺 ⇒ FAIL + 修法；`ADATA_XCHECK_SKIP=1` 才允许降级）
夹具：合成 parquet（6~1200 行日线 + 12 行分钟），不连库、秒级。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import duckdb
import pandas as pd

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

EXE = Path(r"E:\A-data\scripts\md_tools\target\release\strategy.exe")
#: **只给「变异自证」用**（本套件能变红的证明）：拿改造前的 `strategy.exe` 跑同一套判据，
#: 期望 `ADATA_BAR_ROWS_LIMIT` 那几组**全部 FAIL**（旧引擎没有覆盖口）。门禁与日常一律不设它
#: —— 不设 = 走上面那个唯一制品路径，没人能悄悄改掉"验的是哪个二进制"。
if os.environ.get("ADATA_STRATEGY_EXE"):
    EXE = Path(os.environ["ADATA_STRATEGY_EXE"])
ENV_NAME = "ADATA_BAR_ROWS_LIMIT"
DEFAULT = 15_000_000
HARD_MAX = 100_000_000
PASS = FAIL = 0


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {detail}")


def _depfail(msg: str) -> int:
    """依赖缺失 = 判据**未执行**（同 test_engine_behaviors / *_xcheck 口径）。"""
    if os.environ.get("ADATA_XCHECK_SKIP") == "1":
        print(f"SKIP（ADATA_XCHECK_SKIP=1 显式降级）：{msg}")
        print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=1")
        return 0
    print(f"FAIL：{msg}")
    print("  这是**判据未执行**，不是通过 —— 修依赖，或显式置 ADATA_XCHECK_SKIP=1")
    print(f"\n结果：PASS={PASS} FAIL={FAIL + 1} SKIP=0")
    return 1


# ---------------------------------------------------------------- 夹具
def _write_bars(tmp: Path, name: str, rows: "list[tuple]") -> str:
    """rows: [(ts_code, time_str, o, h, l, c, vol)] → parquet（引擎必需 8 列）。"""
    df = pd.DataFrame(rows, columns=["ts_code", "time", "open", "high", "low", "close", "vol"])
    df["time"] = df["time"].astype(str)
    df["amount"] = df["close"] * df["vol"]
    p = tmp / name
    con = duckdb.connect(":memory:")
    try:
        con.register("b", df)
        con.execute(f"COPY (SELECT * FROM b ORDER BY ts_code, time) TO "
                    f"'{p.as_posix()}' (FORMAT PARQUET)")
    finally:
        con.close()
    return str(p)


def _write_dec(tmp: Path, name: str, rows: "list[tuple]",
               cols=("ts_code", "time", "action")) -> str:
    p = tmp / name
    pd.DataFrame(rows, columns=list(cols)).to_parquet(p, index=False)
    return str(p)


def _engine(bars: str, dec: str, *extra: str, env: "str | None" = None):
    """跑一次引擎 → (rc, stderr, envelope)；**先抹掉环境里的同名变量**再按需注入，
    否则开发者机器上设过它就会让本套件时绿时红。"""
    e = {k: v for k, v in os.environ.items() if k != ENV_NAME}
    if env is not None:
        e[ENV_NAME] = env
    cmd = [str(EXE), "backtest", "--bars", bars, "--decisions", dec, "--json", *extra]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env=e)
    try:
        out = json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {}
    except json.JSONDecodeError:
        out = {"_raw": r.stdout[:400]}
    return r.returncode, (r.stderr or ""), out


def _data(env_out: dict) -> dict:
    return (env_out or {}).get("data") or {}


def _err(env_out: dict) -> dict:
    return (env_out or {}).get("error") or {}


def _daily_rows(days: "list[str]", codes: "list[str]", base: float = 10.0) -> "list[tuple]":
    rows = []
    for c in codes:
        for i, d in enumerate(days):
            px = base + i * 0.01
            rows.append((c, d, px, px + 0.05, px - 0.05, px, 1000))
    return rows


def _days(n: int) -> "list[str]":
    return [str(x)[:10] for x in pd.date_range("2021-01-04", periods=n, freq="D")]


# ---------------------------------------------------------------- [1] 缺省
def case_default(tmp: Path) -> None:
    print("\n[1] 缺省（不设环境变量）：阀 = 15,000,000，source=default，且**无**放宽播报")
    rows = _daily_rows(_days(6), ["600000.SH"])
    bars = _write_bars(tmp, "d_bars.parquet", rows)
    dec = _write_dec(tmp, "d_dec.parquet", [("600000.SH", rows[1][1], "buy")])
    rc, err, out = _engine(bars, dec)
    d = _data(out)
    br = d.get("bars_rows") or {}
    ok("缺省下 rc=0（小夹具本来就能跑）", rc == 0, (rc, _err(out)))
    ok("缺省也有 bars_rows 块（不是「只在放宽时才写」）", bool(br), d.keys())
    ok(f"缺省 limit == {DEFAULT}", br.get("limit") == DEFAULT, br)
    ok("缺省 source == 'default'（与设成同值的 'env' 可分辨）",
       br.get("source") == "default", br)
    ok("留痕块带 default/max/env 三个锚点",
       br.get("default") == DEFAULT and br.get("max") == HARD_MAX and br.get("env") == ENV_NAME, br)
    ok("缺省 env_raw 为 null（没设过就是没设过）",
       br.get("env_raw", "缺键") is None, br)
    ok("缺省**不许**打放宽播报（没有放宽就别说放宽）",
       ENV_NAME not in err, err[:200])
    # 这一跑确实跑了（不是空跑）
    ok("跑出了绩效（obs>0，证明载入+撮合都发生了）",
       ((d.get("perf") or {}).get("obs") or 0) > 0, d.get("perf"))


# ---------------------------------------------------------------- [2] 阀真的可改
def case_env_changes_valve(tmp: Path) -> None:
    print("\n[2] 环境变量真的改了阀（能变红的对照）：同一 1200 行夹具，缺省放行 / 设 1000 被拒")
    # ⚠️ 阀的计数口径是 `bars WHERE ts_code IN (SELECT DISTINCT ts_code FROM decisions)`
    # （input.rs::load_view_inmem）——**只数决策涉及的标的**。所以"1200 行"必须全部落在
    # 决策的那些标的上：这里 1 只 × 1200 天（第一版写成 6 只 × 200 天，计数只有 200，
    # 1000 的阀根本没被撞到 ⇒ 判据假绿，实测踩过）。
    days = _days(1200)
    rows = _daily_rows(days, ["600000.SH"])
    assert len(rows) == 1200, len(rows)
    bars = _write_bars(tmp, "v_bars.parquet", rows)
    dec = _write_dec(tmp, "v_dec.parquet", [("600000.SH", rows[1][1], "buy")])

    rc0, _, out0 = _engine(bars, dec)
    ok("对照：缺省（15,000,000）下 1200 行**放行** rc=0",
       rc0 == 0 and _data(out0).get("bars_rows", {}).get("limit") == DEFAULT, (rc0, _err(out0)))

    rc1, _, out1 = _engine(bars, dec, env="1000")
    e1 = _err(out1)
    ok("ADATA_BAR_ROWS_LIMIT=1000 ⇒ **rejected**（rc=1，业务拒绝不是用法错误）",
       rc1 == 1 and e1.get("code") == "rejected", (rc1, e1))
    ok("被拒文案点名的上限是 **1000**（不是写死的 15000000）⇒ 阀真的吃了环境变量",
       "超过内存上限 1000" in str(e1.get("message")) and "15000000" not in str(e1.get("message")),
       e1.get("message"))
    ok("被拒文案点名真实行数 1200（判据可见性没退化）",
       "1200" in str(e1.get("message")), e1.get("message"))


# ---------------------------------------------------------------- [3] 放宽路径
def case_env_acceptance_value(tmp: Path) -> None:
    print("\n[3] 验收值 70,000,000：rc=0 + source=env + stderr 一行播报（放宽可见）")
    rows = _daily_rows(_days(6), ["600000.SH"])
    bars = _write_bars(tmp, "a_bars.parquet", rows)
    dec = _write_dec(tmp, "a_dec.parquet", [("600000.SH", rows[1][1], "buy")])
    rc, err, out = _engine(bars, dec, env="70000000")
    br = _data(out).get("bars_rows") or {}
    ok("rc=0（70M 在硬上限内）", rc == 0, (rc, _err(out)))
    ok("limit == 70000000", br.get("limit") == 70_000_000, br)
    ok("source == 'env'", br.get("source") == "env", br)
    ok("env_raw 逐字留痕 '70000000'", br.get("env_raw") == "70000000", br)
    ok("stderr 有 WARN 播报（放宽**可见**，不静默）",
       "WARN: ADATA_BAR_ROWS_LIMIT" in err and "已生效" in err, err[:400])
    ok("播报里带生效值与缺省值（事后能判「放宽到多少」）",
       "70000000" in err and "15000000" in err, err[:400])
    ok("播报带内存提醒（放宽的是内存保护，得先看内存守卫）",
       "内存守卫" in err, err[:400])

    # 验收判据 3 用的 20,000,000 也必须被接受（它只是比缺省大一点）
    rc2, _, out2 = _engine(bars, dec, env="20000000")
    ok("ADATA_BAR_ROWS_LIMIT=20000000 被接受且 limit 生效",
       rc2 == 0 and (_data(out2).get("bars_rows") or {}).get("limit") == 20_000_000,
       (rc2, _data(out2).get("bars_rows")))

    # 与缺省同值：值一样但来源不同 ⇒ 仍必须留痕（"显式指定过"这件事不能丢）
    rc3, _, out3 = _engine(bars, dec, env=str(DEFAULT))
    br3 = _data(out3).get("bars_rows") or {}
    ok("设成与缺省同值时 source 仍为 'env'（只记数值分辨不出「谁放宽过」）",
       rc3 == 0 and br3.get("limit") == DEFAULT and br3.get("source") == "env", br3)


# ---------------------------------------------------------------- [4] fail-closed
def case_bad_values(tmp: Path) -> None:
    print("\n[4] 非法值 fail-closed：rc=2 bad_args，点名变量，**不静默回落缺省**")
    rows = _daily_rows(_days(6), ["600000.SH"])
    bars = _write_bars(tmp, "b_bars.parquet", rows)
    dec = _write_dec(tmp, "b_dec.parquet", [("600000.SH", rows[1][1], "buy")])
    # 注意：这些夹具**本来能跑通**（case [1] 证过）⇒ 失败只可能来自环境变量
    cases = [
        ("0", "0"),                                     # 0 会让任何 run 都被拒
        ("-1", "负数"),                                  # 负数
        ("-70000000", "负数"),
        ("abc", "不是十进制正整数"),                       # 非数字
        ("70M", "不是十进制正整数"),                       # 单位后缀
        ("7_000_000", "不是十进制正整数"),                 # 下划线分隔
        ("70000.5", "不是十进制正整数"),                   # 小数
        ("", "为空"),                                    # 空串 ≠ 未设置
        ("100000001", "硬上限"),                          # 超硬上限
    ]
    for raw, needle in cases:
        rc, _, out = _engine(bars, dec, env=raw)
        e = _err(out)
        msg = str(e.get("message"))
        ok(f"{ENV_NAME}={raw!r} ⇒ rc=2 / bad_args / 点名变量 / 文案含{needle!r}",
           rc == 2 and e.get("code") == "bad_args" and ENV_NAME in msg and needle in msg,
           (rc, e))
        ok(f"{ENV_NAME}={raw!r} ⇒ 没有 data 块（失败就没产物，不许半截输出）",
           not (out.get("data")), list((out.get("data") or {}).keys()))


# ---------------------------------------------------------------- [5] intraday 同源
def case_intraday_same_source(tmp: Path) -> None:
    print("\n[5] intraday 阀与 bars 阀**共用同一来源**（main.rs 那处 15_000_000 已归一）")
    days = _days(3)
    bars = _write_bars(tmp, "i_bars.parquet", _daily_rows(days, ["600000.SH"]))
    min_times = [f"{days[0]} 09:{30 + i:02d}:00" for i in range(12)]
    intra = _write_bars(tmp, "i_intra.parquet",
                        [("600000.SH", t, 10.0, 10.05, 9.95, 10.0, 100) for t in min_times])
    dec = _write_dec(tmp, "i_dec.parquet", [("600000.SH", min_times[0], "buy")])

    rc, _, out = _engine(bars, dec, "--bars-intraday", intra, env="5")
    e = _err(out)
    ok("env=5 + 12 行分钟快照 ⇒ 被拒，且点名的上限是 **5**（若 intraday 仍写死 15M 就不会拒）",
       rc == 1 and "超过内存上限 5" in str(e.get("message")), (rc, e))

    # 对照：同一夹具把阀设到 500 ⇒ 载入通过（不再报内存上限）
    rc2, _, out2 = _engine(bars, dec, "--bars-intraday", intra, env="500")
    ok("对照：env=500 时不再报「超过内存上限」（同一夹具 ⇒ 差异只可能来自阀）",
       "超过内存上限" not in str(_err(out2).get("message")), (rc2, _err(out2)))


def main() -> int:
    print("bars 内存阀覆盖口（DEF-20261025-02）：缺省不变 / 可调 / fail-closed / 留痕")
    if not EXE.exists():
        return _depfail(f"缺 {EXE} —— 五组判据全部无法执行；先 "
                        f"`python scripts\\md_tools\\build.py build --release`")
    with tempfile.TemporaryDirectory(prefix="_adata_barrows_") as td:
        tmp = Path(td)
        case_default(tmp)
        case_env_changes_valve(tmp)
        case_env_acceptance_value(tmp)
        case_bad_values(tmp)
        case_intraday_same_source(tmp)
    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
