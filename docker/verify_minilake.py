# -*- coding: utf-8 -*-
r"""verify_minilake.py —— **判据 J3：数据子集不改变结论**。

## 这条判据在防什么

A 股伪实盘要用服务器侧的**最小数据集**（510 MB）替代本机生产库（数百 GB）。
最容易出的事故是：子集裁得太多，某天某个截面少了一行 ⇒ 策略排名/闸门变了 ⇒
**操作单与回测/本机不一致**，而表面上"跑通了、有输出"。

所以判据不是"mini lake 能跑"，而是：**同策略、同日、同参数，两个库的结论逐条相同**。

比对项（任一不等即 rc=1）：
| # | 项 | 为什么 |
|:--|:--|:--|
| J3-1 | `materialize.rows` / `codes` | 物化出的 bars 行数与代码数（截面完整性） |
| J3-2 | `scan.rows` / `signal_on` / `buy_edges` | 扫描规模与边沿数 |
| J3-3 | `candidates` 逐条（ts_code + 全字段） | 最终操作单候选清单 |
| J3-4 | `gate.ok` | 水位守门两边都过（否则"一致"是因为都不出单） |

用法：
    %PY% docker\verify_minilake.py --minilake "工作区\...\_minilake" \
         --dates 20260908,20261022
    %PY% docker\verify_minilake.py --minilake ... --dates 20260908 --strategy strategy/examples/ashare/b2_lowvol.py --pool pool:csi800_pit

⚠️ 用**临时 `LIVE_DATA`**（不碰生产台账）。退出码 0 全绿 / 1 有差异。
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APPS = ROOT / "apps"
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

DEF_STRATEGY = "strategy/examples/ashare/b2_lowvol.py"
DEF_POOL = "pool:csi800_pit"


def _run(date: str, lake_root: str, strategy: str, pool: str) -> dict:
    tmp = Path(tempfile.mkdtemp(prefix=f"j3_{date}_"))
    try:
        # ⚠️ 必须**继承完整环境**再覆盖：只传 LIVE_DATA/ADATA_LAKE_ROOT/PATH 会把
        #    HOME/USERPROFILE 丢掉 ⇒ DuckDB 找不到 home 目录装扩展，报
        #    `Can't find the home directory at ''`（实测 2026-10-23）。
        import os
        env = os.environ.copy()
        env.update({"LIVE_DATA": str(tmp), "ADATA_LAKE_ROOT": lake_root,
                    "PYTHONIOENCODING": "utf-8"})
        for k in ("ADATA_ROOT", "ADATA_DB_MODE"):
            env.pop(k, None)                         # 别让外层设的值干扰对拍
        p = subprocess.run(
            [sys.executable, "-m", "live", "run", "--strategy", strategy,
             "--pool", pool, "--date", date, "--json"],
            cwd=str(APPS), env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=1800)
        for ln in reversed((p.stdout or "").strip().splitlines()):
            s = ln.strip()
            if s.startswith("{") and s.endswith("}"):
                js = json.loads(s)
                if not js.get("ok"):
                    raise RuntimeError(f"live run 失败：{js.get('error')}")
                return js["data"]
        raise RuntimeError(f"没找到 JSON（rc={p.returncode}）：{(p.stderr or '')[-400:]}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _cmp(pa: dict, pb: dict) -> list[str]:
    bad: list[str] = []
    ma, mb = pa.get("materialize") or {}, pb.get("materialize") or {}
    if ma.get("rows") != mb.get("rows"):
        bad.append(f"J3-1 materialize.rows: prod={ma.get('rows')} mini={mb.get('rows')}")
    if ma.get("codes") != mb.get("codes"):
        bad.append(f"J3-1 materialize.codes: prod={ma.get('codes')} mini={mb.get('codes')}")
    sa, sb = pa.get("scan") or {}, pb.get("scan") or {}
    for k in ("rows", "signal_on", "buy_edges"):
        if sa.get(k) != sb.get(k):
            bad.append(f"J3-2 scan.{k}: prod={sa.get(k)} mini={sb.get(k)}")
    ca = [(c.get("ts_code"), json.dumps(c, sort_keys=True, ensure_ascii=False, default=str))
          for c in pa.get("candidates") or []]
    cb = [(c.get("ts_code"), json.dumps(c, sort_keys=True, ensure_ascii=False, default=str))
          for c in pb.get("candidates") or []]
    if ca != cb:
        bad.append(f"J3-3 candidates 不一致：prod={[x[0] for x in ca]} mini={[x[0] for x in cb]}")
    ga, gb = (pa.get("gate") or {}).get("ok"), (pb.get("gate") or {}).get("ok")
    if ga != gb or not ga:
        bad.append(f"J3-4 gate.ok: prod={ga} mini={gb}")
    return bad


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="判据 J3：mini lake 不改变结论")
    ap.add_argument("--minilake", required=True, help="mini lake 根目录")
    ap.add_argument("--dates", default="20260908,20261022")
    ap.add_argument("--prod-root", default=str(ROOT))
    ap.add_argument("--strategy", default=DEF_STRATEGY)
    ap.add_argument("--pool", default=DEF_POOL)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    dates = [d.strip() for d in a.dates.split(",") if d.strip()]
    # 🔴 必须**绝对路径**：子进程的 cwd 是 apps/，相对路径会被解析到那儿去
    #    （实测报 `DuckLake catalog 不存在（工作区\...\catalog.db）`）
    mini_root = str(Path(a.minilake).resolve())
    prod_root = str(Path(a.prod_root).resolve())
    fails: list[str] = []
    rows: list[dict] = []
    print(f"=== J3：mini lake vs 生产 lake（{len(dates)} 个日期）===")
    print(f"  strategy={a.strategy}  pool={a.pool}")
    print(f"  mini={mini_root}")
    for d in dates:
        try:
            pa = _run(d, prod_root, a.strategy, a.pool)
            pb = _run(d, mini_root, a.strategy, a.pool)
        except Exception as e:                       # noqa: BLE001
            bad = [f"{d}: 运行失败 {type(e).__name__}: {str(e)[:200]}"]
            pa = pb = {}
        else:
            bad = _cmp(pa, pb)
        rows.append({"date": d, "prod_scan": (pa or {}).get("scan"),
                     "mini_scan": (pb or {}).get("scan"),
                     "n_cand": len((pa or {}).get("candidates") or []), "fails": bad})
        fails += bad
        flag = "✓" if not bad else "✗"
        print(f"  {flag} {d}  prod={rows[-1]['prod_scan']} mini={rows[-1]['mini_scan']} "
              f"cand={rows[-1]['n_cand']}")
        for b in bad:
            print(f"      {b}")

    if a.json:
        print(json.dumps({"schema": 1, "ok": not fails, "rows": rows, "fails": fails},
                         ensure_ascii=False))
    if fails:
        print(f"\n✗ J3 FAIL（{len(fails)} 条差异）—— 最小数据集裁得不对，先修 sync 再上线")
        return 1
    print("\n✓ J3 PASS —— 最小数据集（510MB）与生产库**同策略同日同结论**")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
