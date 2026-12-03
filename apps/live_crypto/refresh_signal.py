# -*- coding: utf-8 -*-
"""信号表刷新（一策略一容器的数据面）：按库里**可得的最新** 4h 桶重算 LSR 信号表。

## 为什么要有它（2026-12-03）

`crypto_lsr_acd_4h` 的信号表是**外置 parquet**，不是引擎现算的。镜像里烘一份进去
只能保证"能起"，不能保证"看到的是今天"——冻在旧日期上，观察期就是空转（12-03 实测：
镜像里的表上界 2026-11-30 20:00，而墙钟已 12-03）。

所以在容器里给它一条**自己更新**的路：读只读挂进来的 crypto lake，按
`metrics_5m` 的 `max(ts)` 截断（缺少 metrics 的 4h 桶算 lsr/oi 就是编数），
调**原生成器**重算，校验后原子替换。

## 边界（不许越）

* **生成器一字不改**：本模块只调 `importlib` 加载它、注入 `W` / `T_END` 两个外部变量；
  生成器逻辑属策略研发，改它要另一条流程。
* **不写 lake**：`lake_attach(..., ro=True)`，只读。
* **原子替换**：先写到临时目录，校验通过才 `os.replace` 到目标 —— 引擎任何时刻读到的
  都是**完整的** parquet，不会是写了一半的。
* **fail-closed**：生成器 rc≠0 / 输出缺文件 / 行数为 0 / 币数不符 / 时间上界越过
  `T_END` ⇒ 不替换、rc=1。旧的表**保持原样**（宁可停在上一次的好表，也不装一张坏表）。

## 用法

```bash
# 容器内（lake 只读挂在 /data）
python -m live_crypto.refresh_signal \
    --generator /opt/adata/gen/_多周期_生成.py \
    --out /state/signal.parquet --expect-coins 10 --json
```

返回 envelope（`schema=1`）：`ok` / `t_end` / `rows` / `coins` / `t_min` / `t_max` /
`seconds` / `out` / `replaced`。
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

#: 生成器里被注入的两个模块级变量（见 `工作区\多周期_20261129\_多周期_生成.py` 的 `W` / `T_END`）
GEN_OUT_NAME = "signal_H_T_w095.parquet"


def _attach_source_db(source_db: str):
    """把 `lakedb.lake_attach` 换成"挂本地最小缓存库"的版本（2026-12-03 老板令）。

    运行期**不再碰 lake**：数据来自容器卷里的 `market.duckdb`（构建期离线播种 + 交易所 API
    增量）。`ro=True`/`use=True` 的语义保持不变 ⇒ 生成器 `load()` 的 SQL 一行都不用改。
    """
    import sys as _sys                                     # noqa: PLC0415
    _sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "v2"))
    import lakedb                                          # noqa: PLC0415

    src = Path(source_db)
    if not src.exists():
        raise RuntimeError(f"本地行情缓存不存在：{src}（先跑 live_crypto.market_cache）")
    orig = lakedb.lake_attach

    def _patched(con, key, *, ro=True, use=False, catalog_override=None,
                 data_override=None):                       # noqa: ANN001
        if str(key) == "crypto":
            con.execute(f"ATTACH '{src.as_posix()}' AS crypto (READ_ONLY)")
            if use:
                con.execute("USE crypto")
            return str(src)
        return orig(con, key, ro=ro, use=use,
                    catalog_override=catalog_override, data_override=data_override)

    lakedb.lake_attach = _patched                          # 生成器 import 时即绑定
    return src


def lake_metrics_max_ts() -> "Any":
    """只读查 crypto lake 最后一条可用的 metrics_5m 时间戳（= 诚实的数据上界）。

    为什么不用 kline 的上界：`metrics_5m` 与 `kline` 更新节奏不同（12-03 实测
    kline 4h 到 12-02 20:00、metrics 只到 11-30 23:55）。缺 metrics 的桶算 lsr/oi
    等于编数 ⇒ 上界必须取**两者更保守的那个**，而 metrics 恒为瓶颈。
    """
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "v2"))
    from lakedb import lake_attach                            # noqa: PLC0415
    import duckdb                                             # noqa: PLC0415

    con = duckdb.connect()
    try:
        lake_attach(con, "crypto", ro=True, use=True)
        row = con.execute("SELECT max(ts) FROM metrics_5m").fetchone()
    finally:
        con.close()
    return row[0] if row else None


def run_generator(generator: Path, out_dir: Path, t_end: Any, only: str) -> None:
    """加载**原生成器**、注入 `W`/`T_END`、跑 `main()`。生成器本体一字节不改。"""
    spec = importlib.util.spec_from_file_location("_lsr_gen", str(generator))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"生成器加载失败：{generator}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if not hasattr(mod, "W") or not hasattr(mod, "T_END"):
        raise RuntimeError(f"生成器缺 W/T_END 注入点：{generator}")
    mod.W = out_dir
    mod.T_END = t_end
    argv_bak = sys.argv
    sys.argv = [generator.name, "--only", only]
    try:
        rc = mod.main()
    finally:
        sys.argv = argv_bak
    if rc not in (0, None):
        raise RuntimeError(f"生成器 rc={rc}")


def validate(fp: Path, t_end: Any, expect_coins: int | None) -> dict:
    """校验新表能不能用（fail-closed）。返回读数。"""
    import pandas as pd                                     # noqa: PLC0415

    d = pd.read_parquet(fp)
    for col in ("ts_code", "time", "signal"):
        if col not in d.columns:
            raise RuntimeError(f"输出缺列 {col}（实际 {list(d.columns)}）")
    if len(d) == 0:
        raise RuntimeError("输出行数为 0")
    n_coins = int(d["ts_code"].nunique())
    if expect_coins is not None and n_coins != int(expect_coins):
        raise RuntimeError(f"币数 {n_coins} != 期望 {expect_coins}（缺币会静默少腿）")
    t_max = pd.Timestamp(d["time"].max())
    t_min = pd.Timestamp(d["time"].min())
    if pd.Timestamp(t_end) is not None and t_max > pd.Timestamp(t_end):
        raise RuntimeError(f"时间上界 {t_max} 越过 T_END {t_end}（未来数据）")
    bad = sorted(set(d["signal"].dropna().unique()) - {-1, 0, 1})
    if bad:
        raise RuntimeError(f"signal 取值超出 {{-1,0,1}}: {bad}")
    return {"rows": int(len(d)), "coins": n_coins,
            "t_min": str(t_min), "t_max": str(t_max)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="live_crypto.refresh_signal",
                                 description="按 lake 可得的最新 4h 桶重算 LSR 信号表（原子替换）")
    ap.add_argument("--generator", required=True, help="原生成器路径（只加载、不修改）")
    ap.add_argument("--out", required=True, help="目标 parquet 路径（原子替换）")
    ap.add_argument("--only", default="H_T_w095", help="生成器 --only 的组名（默认 H_T_w095）")
    ap.add_argument("--expect-coins", type=int, default=None, help="期望币数（不符 ⇒ 拒替换）")
    ap.add_argument("--check-only", action="store_true",
                    help="只报 lake 上界与现有表的新鲜度，不重算")
    ap.add_argument("--source-db", default="/state/market.duckdb",
                    help="本地最小行情缓存（构建期播种 + API 增量）；运行期不读 lake")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    t0 = time.time()
    out_path = Path(a.out)
    out: dict[str, Any] = {"schema": 1, "ok": False, "out": str(out_path),
                           "generator": str(a.generator)}

    try:
        if a.source_db:
            _attach_source_db(a.source_db)
            out["source_db"] = a.source_db
        t_end = lake_metrics_max_ts()
        if t_end is None:
            raise RuntimeError("metrics_5m 没有数据 ⇒ 无法确定数据上界")
        out["t_end"] = str(pd_ts(t_end))
        import pandas as pd                                 # noqa: PLC0415

        t_end = pd.Timestamp(t_end)

        if a.check_only:
            cur = None
            if out_path.exists():
                d = pd.read_parquet(out_path)
                cur = str(pd.Timestamp(d["time"].max()))
            out.update(ok=True, current_max=cur,
                       stale_h=round((pd.Timestamp.utcnow().tz_localize(None)
                                      - pd.Timestamp(cur)).total_seconds() / 3600, 1) if cur else None)
            out["seconds"] = round(time.time() - t0, 2)
            _emit(out, a.json)
            return 0

        gen = Path(a.generator)
        if not gen.exists():
            raise RuntimeError(f"生成器不存在：{gen}")

        with tempfile.TemporaryDirectory(prefix="_refresh_sig_") as td:
            td_p = Path(td)
            run_generator(gen, td_p, t_end, a.only)
            src = td_p / GEN_OUT_NAME
            if not src.exists():
                # 生成器若改了输出名，这里必须显式红（不许"没找到就当成功"）
                raise RuntimeError(f"生成器没产出 {GEN_OUT_NAME}（目录内容：{sorted(p.name for p in td_p.iterdir())[:6]}）")
            info = validate(src, t_end, a.expect_coins)
            out.update(info)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            # 原子替换：同盘临时文件 + os.replace（引擎读到的永远是完整文件）
            tmp_dst = out_path.with_suffix(out_path.suffix + ".tmp")
            shutil.copyfile(src, tmp_dst)
            os.replace(tmp_dst, out_path)
            out["replaced"] = True

        out["ok"] = True
        out["seconds"] = round(time.time() - t0, 2)
        _emit(out, a.json)
        return 0
    except Exception as e:                                   # noqa: BLE001
        out["reason"] = f"{type(e).__name__}: {str(e)[:400]}"
        out["seconds"] = round(time.time() - t0, 2)
        _emit(out, a.json)
        print(f"[fail] 信号表刷新被拒（旧表保持原样）：{out['reason']}", file=sys.stderr)
        return 1


def pd_ts(x) -> Any:
    import pandas as pd                                     # noqa: PLC0415
    return pd.Timestamp(x)


def _emit(out: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(out, ensure_ascii=False, default=str))
        return
    if out.get("ok"):
        print(f"信号表刷新 OK｜T_END {out.get('t_end')}｜{out.get('rows')} 行｜"
              f"{out.get('coins')} 币｜{out.get('t_min')} → {out.get('t_max')}｜"
              f"{out.get('seconds')}s")
    else:
        print(f"信号表刷新 FAIL｜{out.get('reason')}")


if __name__ == "__main__":
    sys.exit(main())
