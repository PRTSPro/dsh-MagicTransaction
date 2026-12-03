# -*- coding: utf-8 -*-
"""信号表刷新（`live_crypto.refresh_signal`）的回归：校验 fail-closed + 原子替换。

## 锁死什么（每条都能变红）

* R1 合法表 ⇒ 校验通过、目标文件被替换、读数正确；
* R2 缺列 ⇒ 拒；
* R3 行数 0 ⇒ 拒；
* R4 币数不符 ⇒ 拒；
* R5 时间上界越过 T_END（未来数据）⇒ 拒；
* R6 signal 取值超出 {-1,0,1} ⇒ 拒；
* R7 **旧表必须原样保留**：新表不合格时目标 parquet 的字节与替换前逐字节相同；
* R8 生成器 rc≠0 ⇒ 拒（不替换）；
* R9 生成器没产出约定文件名 ⇒ 拒（不许"没找到当成功"）。

负例自证（R7）：把 `validate` 里的币数检查删掉 ⇒ R4/R7 红。

跑法：`E:\\A-data\\.venv\\Scripts\\python.exe apps\\live_crypto\\tests\\test_refresh_signal.py`
"""
from __future__ import annotations

import hashlib
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pandas as pd  # noqa: E402

import live_crypto.refresh_signal as RS  # noqa: E402

PASS = FAIL = 0
T_END = pd.Timestamp("2026-11-30 23:55:00")


def chk(cond: bool, label: str, got: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {label}")
    else:
        FAIL += 1
        print(f"  FAIL {label}  got={got!r}")


def _table(tmp: Path, *, coins=("BTCUSDT", "ETHUSDT"), n=3, t_max=None,
           drop_col=None, signals=(0, 1, -1)) -> Path:
    t_max = pd.Timestamp(t_max or "2026-11-30 20:00:00")
    rows = []
    for i in range(n):
        for c, s in zip(coins, signals):
            rows.append({"ts_code": c, "time": t_max - pd.Timedelta(hours=4 * i),
                         "signal": s})
    d = pd.DataFrame(rows, columns=["ts_code", "time", "signal"])
    if drop_col:
        d = d.drop(columns=[drop_col])
    p = tmp / f"t_{abs(hash((str(coins), n, str(t_max), drop_col)))%99999}.parquet"
    d.to_parquet(p, index=False)
    return p


GEN_OK = '''import pandas as pd
W = None
T_END = None


def main():
    d = pd.DataFrame({"ts_code": ["BTCUSDT", "ETHUSDT"], "time": [T_END, T_END - pd.Timedelta(hours=4)],
                      "signal": [1, 0]})
    d.to_parquet(W / "signal_H_T_w095.parquet", index=False)
    return 0
'''

GEN_RC = GEN_OK.replace("return 0", "return 3")
GEN_NOFILE = '''W = None
T_END = None


def main():
    return 0
'''


def _run(tmp: Path, gen_src: str, out: Path, *, expect=2) -> int:
    g = tmp / f"gen_{abs(hash(gen_src))%9999}.py"
    g.write_text(gen_src, encoding="utf-8")
    return RS.main(["--generator", str(g), "--out", str(out),
                    "--expect-coins", str(expect), "--json", "--source-db", ""])


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="_refresh_sig_t_"))
    RS.lake_metrics_max_ts = lambda: T_END          # 不连 lake：本测只判校验与替换语义

    # ── 纯校验函数（R1~R6） ──
    good = _table(tmp)
    info = RS.validate(good, T_END, 2)
    chk(info["coins"] == 2 and info["rows"] > 0, "R1 合法表通过校验", info)

    try:
        RS.validate(_table(tmp, drop_col="signal"), T_END, 2)
        chk(False, "R2 缺列必须拒", "没拒")
    except RuntimeError as e:
        chk("缺列" in str(e), "R2 缺列拒", str(e)[:80])

    try:
        RS.validate(_table(tmp, n=0), T_END, 2)
        chk(False, "R3 行数 0 必须拒", "没拒")
    except RuntimeError as e:
        chk("行数为 0" in str(e), "R3 行数 0 拒", str(e)[:80])

    try:
        RS.validate(good, T_END, 11)
        chk(False, "R4 币数不符必须拒", "没拒")
    except RuntimeError as e:
        chk("币数" in str(e), "R4 币数不符拒", str(e)[:80])

    try:
        RS.validate(_table(tmp, t_max="2026-12-02 00:00:00"), T_END, 2)
        chk(False, "R5 越过 T_END 必须拒", "没拒")
    except RuntimeError as e:
        chk("越过 T_END" in str(e), "R5 未来数据拒", str(e)[:80])

    try:
        RS.validate(_table(tmp, signals=(0, 7)), T_END, 2)
        chk(False, "R6 非法 signal 取值必须拒", "没拒")
    except RuntimeError as e:
        chk("{-1,0,1}" in str(e), "R6 非法取值拒", str(e)[:80])

    # ── 端到端（R1' 替换成功 / R7 坏表不替换 / R8 生成器 rc≠0 / R9 没产出） ──
    out = tmp / "live.parquet"
    out.write_bytes(b"OLD_TABLE_BYTES")
    before = hashlib.sha256(out.read_bytes()).hexdigest()
    rc = _run(tmp, GEN_OK, out)
    chk(rc == 0 and out.stat().st_size != len(b"OLD_TABLE_BYTES"),
        "R1' 生成器正常 ⇒ rc=0 且目标被替换", f"rc={rc}")
    after = hashlib.sha256(out.read_bytes()).hexdigest()
    chk(after != before, "R1'' 替换后字节确实变了", after[:12])

    out2 = tmp / "live2.parquet"
    out2.write_bytes(b"KEEP_ME")
    h2 = hashlib.sha256(out2.read_bytes()).hexdigest()
    rc7 = _run(tmp, GEN_OK, out2, expect=11)
    h2b = hashlib.sha256(out2.read_bytes()).hexdigest()
    chk(rc7 == 1 and h2b == h2, "R7 新表不合格 ⇒ 旧表逐字节原样保留",
        f"rc={rc7} same={h2b == h2}")

    rc8 = _run(tmp, GEN_RC, out2)
    chk(rc8 == 1, "R8 生成器 rc≠0 ⇒ 拒", rc8)

    rc9 = _run(tmp, GEN_NOFILE, out2)
    chk(rc9 == 1, "R9 生成器没产出约定文件 ⇒ 拒", rc9)
    chk(hashlib.sha256(out2.read_bytes()).hexdigest() == h2, "R9' 旧表仍原样", "")

    print(f"\n==> {'PASS' if FAIL == 0 else 'FAIL'} {PASS} PASS / {FAIL} FAIL")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
