# -*- coding: utf-8 -*-
r"""试跑轮「剥旗标」与 `--cost-provenance` 自述必须**一起改**（DEF-20261130-09）。

跑法：%PY% E:\A-data\apps\strategy\tests\test_trial_flag_strip.py
需要 strategy.exe（`build.py build --release`）；缺失时**判红**（判据未执行 ≠ 通过）。

## 这个缺陷是什么（2026-11-30 实测，Javes 先撞上）

试跑轮（`--capital 1e9` 幻想撮合）必须剥掉 `--maint-tiers`：本金 1e9 下的名义额会撞穿
交易所档位末档 ⇒ `maintenance_margin_progressive` fail-closed ⇒ 整轮回测 rc=3、一条读数都拿不到
（见 `pipeline.py` 试跑段注释）。但 `--cost-provenance` 是**来源自述**，它仍写着
`maint_tiers=Flag`（"显式给定"）—— 引擎 `CostProvenance::validate_against` 会核对
「说 Flag/Config 就必须真有那个旗标」⇒ 当场 `bad_args`：

```
[bad_args] 回测失败 bad_args: --cost-provenance 说 maint_tiers 是 Flag（显式给定），
           但 argv 里没有 --maint-tiers —— 不许把缺省标成显式
```

⇒ **任何「显式给档位表 + manage 策略」的加密回测，只要 `--converge>0`（缺省就是 4）就全废**。
Javes 2026-11-30 只能用 `ADATA_CRYPTO_META_REPO/WS` 把来源改道成 `Table` 才跑起来 —— 那是绕，不是修。

## 修法与边界（没有放宽任何护栏）

* 修的是**自述**：试跑轮剥旗标时，把该项自述降级为 `EngineDefault`（试跑轮确实在跑引擎缺省档位，
  这才是真话）；终跑轮照旧带旗标 + `Flag`，两侧各自自洽。
* **不动**引擎的一致性校验 `validate_against`（那是安全护栏：它保证产物不会"说真话的工具说谎"）。
* 引擎侧"说 Flag 却无旗标必须被拒"由 `test_crypto_cost_provenance.py` ⑤ 独立钉住。

## 判据（每条写清"怎么变红"）

| # | 判据 | 变红条件 |
|:--|:--|:--|
| ① | 本判据的本地镜像规则（Flag/Config ⇒ 旗标必须在；EngineDefault ⇒ 不许在）判**修前argv**为矛盾 | 镜像规则写反/弱化 ⇒ 红（它就不再能复现引擎的拒跑条件） |
| ② | `converge=4` + **显式** `maint_tiers` 的完整管线**跑通**（修前此处抛 BadArgs） | 回退修复 ⇒ 直接抛 `bad_args`（本用例变红） |
| ③ | 产物 `trial_stripped_flags == ["--maint-tiers"]`（"剥了哪面旗"没丢） | 不记/记错 ⇒ 红 |
| ④ | 产物 `crypto.costs.sources.maint_tiers == "Flag"`（**终跑**自述没被一起降级） | 修试跑时顺手把终跑也降级 ⇒ 红（那是把真话改小） |
| ⑤ | 真出成交（不是空转跑通） | 夹具失效/区间空 ⇒ 红 |
| ⑥ | **产物 `maint_tiers_env` 必须填满**（DEF-20261130-10）：`path`/`env=testnet`/`testnet_unverified=True`/`meta_found=True`/`caveat` 从 `_meta.venue_caveat` 取到 | 只给自动装配那条路赋值（本缺陷的形态）⇒ 显式给表时是 `null` ⇒ 红 |
| ⑦ | `crypto_meta.tiers_env` 与 `maint_tiers_env.verdict` **同源**（显式给 testnet 表 ⇒ `testnet_unverified`，不再退成 `unknown`） | 两份记录各行其是 ⇒ 红 |
| ⑧ | **CONFIG 声明**档位表这条来源同样填 `maint_tiers_env`（`sources.maint_tiers=Config`） | 只修 Flag 分支 ⇒ 红 |

**不连真库**：临时 DuckLake（1 只标的 × 60 根 1d，恒定价 100）+ 内联策略；引擎走真实
`strategy.exe`（与 `test_crypto_cost_provenance.py` 同款夹具）。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

_APPS = Path(__file__).resolve().parents[2]                # <仓根>/apps（不写盘符）
sys.path.insert(0, str(_APPS))
sys.path.insert(0, str(_APPS.parent / "scripts" / "v2"))

import duckdb  # noqa: E402

from strategy.errors import BadArgs  # noqa: E402

PASS = FAIL = 0
SYM = "TPUSDT"
NDAYS = 60

KLINE_DDL = """
CREATE TABLE IF NOT EXISTS kline (
    symbol VARCHAR, freq VARCHAR, ts TIMESTAMP,
    open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE,
    volume DOUBLE, quote_volume DOUBLE, trades BIGINT,
    taker_buy_volume DOUBLE, taker_buy_quote_volume DOUBLE,
    source VARCHAR)
"""

STRAT_SRC = r'''
CONFIG = {
    "name": "trial_strip_probe", "market": "crypto", "freq": "day",
    "bars": "crypto:1d", "universe": ["crypto:TPUSDT"],
    "period": ["20260101", "20260401"], "no_funding": True,
}
REQUIRES = {"fields": []}


def signals(ctx):
    return ctx.sql_signal("""
      SELECT ts_code, time,
             CASE WHEN (row_number() OVER (PARTITION BY ts_code ORDER BY time) / 10) % 2 = 0
                  THEN 1 ELSE -1 END AS signal,
             0.5 AS frac
      FROM bars ORDER BY ts_code, time
    """)


def manage(ctx):
    # 本判据只考「试跑 argv 与 provenance 自述是否自洽」，不考 manage 语义 ⇒ 一条决策都不发。
    # 但 `manage` 必须**存在**：只有它存在时管线才走两遍（含试跑轮）路径。
    return None
'''


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {str(detail)[:600]}")


def _prov_of(argv: list[str]) -> dict:
    """取 argv 里的 `--cost-provenance` JSON（没有 ⇒ 空字典）。"""
    if "--cost-provenance" not in argv:
        return {}
    return json.loads(argv[argv.index("--cost-provenance") + 1])


def _prov_conflicts(argv: list[str]) -> list[str]:
    """本地镜像引擎 `CostProvenance::validate_against` 的两条可查规则。

    * `Flag` / `Config` ⇒ 对应旗标**必须出现**
    * `EngineDefault` ⇒ 对应旗标**不许出现**

    为什么要有这条镜像：它让「这份 argv 会不会被引擎拒」在**跑引擎之前**就能判，
    从而给"修前形态"一个能变红的独立读数（引擎侧的真校验由既有 ⑤ 钉住，同源不重复）。
    """
    prov = _prov_of(argv)
    bad: list[str] = []
    for k, v in prov.items():
        flag = "--" + k.replace("_", "-")
        if v in ("Flag", "Config") and flag not in argv:
            bad.append(k)
        elif v == "EngineDefault" and flag in argv:
            bad.append(k)
    return sorted(bad)


def _tmp_root() -> Path:
    """临时根：优先 `<仓根>\\_state\\tmp`（Rust 子进程在 %TEMP% 建状态目录会被拒）。"""
    root = _APPS.parent / "_state" / "tmp"
    try:
        root.mkdir(parents=True, exist_ok=True)
        probe = root / f".w_probe_{os.getpid()}"
        probe.write_bytes(b"x")
        probe.unlink()
        return root
    except OSError:
        return Path(tempfile.gettempdir())


def _mk_lake(root: Path) -> tuple[Path, Path]:
    """1 只标的 × 60 根 1d 恒定价 100（价格不动 ⇒ 只考口径，不考行情）。"""
    import pandas as pd
    import lakedb

    root.mkdir(parents=True, exist_ok=True)
    cat, dat = root / "catalog.db", root / "data"
    rows = []
    for i in range(NDAYS):
        ts = (pd.Timestamp("2026-01-01") + pd.Timedelta(days=i)).strftime("%Y-%m-%d 00:00:00")
        rows.append((SYM, "1d", ts, 100.0, 100.0, 100.0, 100.0,
                     1000.0, 100000.0, 10, 0.0, 0.0, "synthetic"))
    df = pd.DataFrame(rows, columns=[
        "symbol", "freq", "ts", "open", "high", "low", "close", "volume",
        "quote_volume", "trades", "taker_buy_volume", "taker_buy_quote_volume", "source"])
    con = duckdb.connect()
    try:
        lakedb.lake_attach(con, "crypto", ro=False, create=True,
                           catalog_override=cat, data_override=dat)
        con.execute(KLINE_DDL)
        con.register("_df", df)
        try:
            con.execute("INSERT INTO kline SELECT * FROM _df")
        finally:
            con.unregister("_df")
    finally:
        con.close()
    return cat, dat


def main() -> int:
    from strategy import dblink
    from strategy.pipeline import (_strip_flag_pairs, _strip_flag_pairs_with_provenance,
                                   STRATEGY_EXE, run_backtest_pipeline)

    # ─────────────────── ① 本地镜像规则：修前 argv 必须被判矛盾
    print("== ① 修前 argv（只剥旗标、仍报 Flag）必须被判矛盾 ==")
    pre = ["--maint-tiers", "p.json", "--cost-provenance",
           json.dumps({"maint_tiers": "Flag"})]
    ok("修前形态被判矛盾（镜子有牙）",
       _prov_conflicts(_strip_flag_pairs(pre, {"--maint-tiers"})) == ["maint_tiers"],
       _prov_conflicts(_strip_flag_pairs(pre, {"--maint-tiers"})))
    post = _strip_flag_pairs_with_provenance(pre, {"--maint-tiers"})
    ok("修后形态自洽（该项降级 EngineDefault、旗标已剥）",
       _prov_conflicts(post) == [] and "--maint-tiers" not in post
       and _prov_of(post)["maint_tiers"] == "EngineDefault", post)
    ok("只降级原本矛盾的两种值（Table/Auto 原样保留）",
       _prov_of(_strip_flag_pairs_with_provenance(
           ["--maint-tiers", "p.json", "--cost-provenance",
            json.dumps({"maint_tiers": "Table", "symbol_filters": "Auto"})],
           {"--maint-tiers"}))["maint_tiers"] == "Table")

    # ─────────────────── ②~⑤ 端到端
    print("\n== ② 端到端：converge=4 + 显式档位表 ⇒ 必须跑通（修前 bad_args）==")
    if not Path(STRATEGY_EXE).exists():
        ok("strategy.exe 存在（端到端前提）", False,
           f"缺失 {STRATEGY_EXE} —— 先 build.py build --release；这是**判据未执行**")
        print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
        return 1
    base = _tmp_root() / f"_adata_trial_strip_{os.getpid()}"
    try:
        cat, dat = _mk_lake(base / "lake")
        strat_py = base / "probe.py"
        strat_py.write_text(STRAT_SRC, encoding="utf-8")
        mmr = base / "mmr_tiers.json"
        # 夹具表带 `_meta`：专测「环境/出处进产物」。标 testnet ⇒ 必须被认成未核实
        # （`venue_caveat` 是生成器的字段名，`caveat` 是旧字段名 —— 两个都要能读）。
        mmr.write_text(json.dumps({
            "symbols": {SYM: {"tiers": [
                {"notional_cap": 1.0e12, "maintenance_rate": 0.004,
                 "cumulative_maintenance_amount": 0.0}]}},
            "_meta": {"env": "testnet", "source": "fixture_testnet",
                      "generated_at": "2026-11-30T00:00:00+0800",
                      "venue_caveat": "夹具：testnet 档位是否等于 live 未验证"},
        }, ensure_ascii=False), encoding="utf-8")
        real = dblink.attach_crypto

        def _fake(con, alias="crypto", use=False):
            import lakedb

            if not dblink._attached(con, alias):
                lakedb.lake_attach(con, "crypto", alias=alias, ro=True,
                                   catalog_override=cat, data_override=dat)
            if use:
                con.execute(f"USE {alias}")
            return alias

        def _run(strat_file: Path, tag: str, **pl_extra) -> dict:
            pl = {
                "strategy": str(strat_file), "bars": "crypto:1d",
                "out_dir": str(base / f"out_{tag}"),
                "report_root": str(base / "reports"),
                "start": "20260101", "end": "20260131",
                "converge": 4,              # 缺省值，显式写把"两遍路径"钉进判据
                **pl_extra,
            }
            res = run_backtest_pipeline(pl)
            return json.loads((Path(res.get("run_dir") or "") / "metrics.json")
                              .read_text(encoding="utf-8"))

        dblink.attach_crypto = _fake
        try:
            try:
                m = _run(strat_py, "flag", maint_tiers=str(mmr))   # 显式 Flag（修前必 rc=2）
            except BadArgs as e:
                ok("显式档位表 + converge=4 跑通（修前此处就是 bad_args）", False, f"BadArgs: {e}")
                print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
                return 1
            # ⑧ CONFIG 声明这条来源（不传 pl.maint_tiers）
            cfg_py = base / "probe_cfg.py"
            cfg_py.write_text(
                STRAT_SRC.replace('"no_funding": True,',
                                  f'"no_funding": True, "maint_tiers": {json.dumps(str(mmr))},'),
                encoding="utf-8")
            m_cfg = _run(cfg_py, "cfg")
        except Exception as e:                       # noqa: BLE001
            ok("显式档位表 + converge=4 跑通", False, f"{type(e).__name__}: {e}")
            print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
            return 1
        finally:
            dblink.attach_crypto = real
        ok("③ 产物记 trial_stripped_flags == ['--maint-tiers']",
           m.get("trial_stripped_flags") == ["--maint-tiers"], m.get("trial_stripped_flags"))
        src = ((m.get("crypto") or {}).get("costs") or {}).get("sources") or {}
        ok("④ 终跑自述 maint_tiers == Flag（没把终跑一起降级）",
           src.get("maint_tiers") == "Flag", src.get("maint_tiers"))
        ok("⑤ 真出成交（不是空转跑通）",
           (m.get("stats") or {}).get("trades", 0) > 0,
           (m.get("stats") or {}).get("trades"))
        # ⑥ 环境块（DEF-20261130-10）：显式给表也必须填 —— 修前这里是 None
        env = m.get("maint_tiers_env") or {}
        ok("⑥ 显式给表 ⇒ maint_tiers_env 非空", bool(env), m.get("maint_tiers_env"))
        ok("⑥ env == testnet（从该表自己的 _meta 读，不猜）", env.get("env") == "testnet", env)
        ok("⑥ testnet_unverified == True（fail-safe：testnet/未知都算未核实）",
           env.get("testnet_unverified") is True, env.get("testnet_unverified"))
        ok("⑥ meta_found == True 且 caveat 取到 venue_caveat",
           env.get("meta_found") is True and "testnet" in str(env.get("caveat")), env)
        ok("⑥ path 指向实际使用的那份表", Path(str(env.get("path") or "")).name == mmr.name, env.get("path"))
        # ⑦ 两条记录同源
        ok("⑦ crypto_meta.tiers_env 与 maint_tiers_env.verdict 一致（= testnet_unverified）",
           (m.get("crypto_meta") or {}).get("tiers_env") == "testnet_unverified"
           == env.get("verdict"),
           ((m.get("crypto_meta") or {}).get("tiers_env"), env.get("verdict")))
        # ⑧ CONFIG 来源同样填
        src_cfg = ((m_cfg.get("crypto") or {}).get("costs") or {}).get("sources") or {}
        env_cfg = m_cfg.get("maint_tiers_env") or {}
        ok("⑧ CONFIG 声明 ⇒ sources.maint_tiers == Config", src_cfg.get("maint_tiers") == "Config",
           src_cfg.get("maint_tiers"))
        ok("⑧ CONFIG 声明 ⇒ maint_tiers_env 同样填满（env=testnet）",
           env_cfg.get("env") == "testnet" and env_cfg.get("testnet_unverified") is True, env_cfg)
    finally:
        shutil.rmtree(base, ignore_errors=True)

    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    print(f"（夹具目录 {base}，`_adata_` 前缀可整体清理）")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
