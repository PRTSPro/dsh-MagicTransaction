# -*- coding: utf-8 -*-
r"""域注册表（`sources.DOMAINS`）一致性判据 —— 2026-10-18 task-3「域分派收成一张表」阶段 1。

**判据不是"表写对了没"，是"查表结果与既有分派路径逐例相等"**（对拍规范 §2.3 oracle 类：
用一条独立实现算同一件事）。既有路径 = `pipeline.py` 的 5 路 `if/elif` 链，本文件把它
**逐行复刻**成参照实现 `_legacy_domain()`；`sources.resolve_domain()` 是被测实现。
两者对同一批 spec 必须给同一个域键 —— 不一致 ⇒ 阶段 2/3 的"改为查表"就是**改行为**。

覆盖（每条都能变红）：

| 判据 | 内容 | 变红方式 |
|:--|:--|:--|
| D1 | **查表 == 既有分支**：20+ 个真实/边界 spec 上 `resolve_domain` ≡ `_legacy_domain` | 改任一 `detect` 的判定范围 |
| D2 | **判域互斥**：任一 spec 至多命中一个域（否则查表结果取决于表内顺序） | 让 `is_etf_spec` 也吃掉 `"lake"` |
| D3 | **声明层同源**：`market` 合法 / `allow_short` 与 `market` 同源 / `annual_days` 与 `reports` 口径同源 / `day_offset_s` 与 `managed` 常量同源 | 单改表里任一字段 |
| D4 | `reject_code_key` 与 **Rust 引擎 rejects 契约**同源（文本钉 `main.rs` 的三处 emit） | 表里把 `symbol` 写成 `code` |
| D5 | `manage_ref` 可解析（真 import 真取函数） | 把 `managed_crypto` 改名 |
| D6 | 退役域 `kline`：判定保留 + `materialize=None` + 两套 fail-fast 文案齐 | 删 `retired_msg` |
| D7 | **真实策略文件**：四个域的示例策略 → 生效 bars → 查表域 == 期望域 | 表里把 `etf` 判给 `ashare` |

🔴 阶段 1 铁律：**本表只加不改分派** —— 本套件绿 + 旧分支原样保留 = 阶段 1 完成；
   阶段 2/3 才允许把 pipeline / live.feeds 改成查表，且以四域逐位对拍为硬判据。

跑法：`%PY% E:\A-data\apps\strategy\tests\test_domains_registry.py`（不连库、不跑回测，秒级）。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, r"E:\A-data\apps")
# 独立跑时必须显式设编码（本机控制台 GBK，文案里的 `⇒`/`✓` 会 UnicodeEncodeError 崩整套）
for _x in (sys.stdout, sys.stderr):
    _x.reconfigure(encoding="utf-8", errors="replace")

from strategy import sources as S  # noqa: E402
from strategy.loader import load  # noqa: E402

PASS = FAIL = 0
HERE = Path(__file__).resolve().parent
APPS = HERE.parents[1]
MAIN_RS = APPS / "strategy_rs" / "src" / "main.rs"


def ok(desc: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✓ {desc}")
    else:
        FAIL += 1
        print(f"  ✗ {desc}    {detail}")


# --------------------------------------------------------------------------
# D1 参照实现：既有分派链的**逐行复刻**（正本 = pipeline.py:535/654/710/723/747）
# --------------------------------------------------------------------------
def _legacy_domain(spec):
    """`bars` 源 spec → 域键；返回 None = 显式 parquet 快照路径（旧链的 `else` 分支）。

    ⚠️ 本函数是**参照实现**，不是"第二份真相"：它复刻的是**改动前** pipeline 的判定顺序与
    判定函数。阶段 2 把 pipeline 改成查表后，本函数仍然有效（它钉的是 `is_*_spec` 的语义）。
    """
    if S.is_crypto_spec(spec):
        return "crypto"
    if S.is_fut_spec(spec):
        return "fut"
    if S.is_etf_spec(spec):
        return "etf"
    if S.is_lake_spec(spec):
        return "ashare"
    if S.is_kline_spec(spec):
        return "kline"
    return None


#: 真值表：四个域各取多个 spec（含示例策略里的真实取值）+ 边界 + 反例。
#: `None` = 期望落到"无域"（显式快照路径透传）。
BATTERY = [
    # A 股（真值：examples/ashare/*.py 用的是缺省 lake）
    ("lake", "ashare"), ("lake2", "ashare"), ("LAKE", "ashare"), ("  lake2  ", "ashare"),
    # 加密（examples/crypto/demo/versions/crypto_momentum.py: "crypto:1h"）
    ("crypto", "crypto"), ("crypto:1h", "crypto"), ("crypto:1d", "crypto"),
    ("crypto:4h", "crypto"), ("Crypto:15m", "crypto"),
    # 期货（examples/fut/fut_trend_ma.py: "fut:1d"）
    ("fut", "fut"), ("fut:1d", "fut"), ("fut:60m", "fut"), ("FUT:5m", "fut"),
    # ETF（examples/ashare/etf_asset_trend.py: "etf"）
    ("etf", "etf"), ("etf:day", "etf"), ("ETF", "etf"),
    # 退役域（判定保留、入口 fail-fast）
    ("kline", "kline"), ("kline:5min", "kline"),
    # 边界 / 反例 —— **不是域**的那些
    ("base.parquet", None), ("E:/A-data/x/bars.day.parquet", None), ("", None),
    ("   ", None), (None, None), (123, None), (["lake"], None),
    # 分钟快照 spec：`is_lake_spec("lake:5min")` 为 False ⇒ 旧链落到"显式快照路径"
    # （既有行为；分钟粒度**不是**资产域 —— 域表不接管它，改动前就是这样）
    ("lake:5min", None),
    # 前缀相近但不同的字符串（防"宽匹配"把别的域吃进来）
    ("crypto_lake", None), ("futures", None), ("etfs", None), ("lakedb", None),
]


def d1_and_d2() -> None:
    print("\n[D1] 查表 == 既有分支（四域各多个 spec 真跑比对）")
    bad = []
    for spec, want in BATTERY:
        got_tbl = S.resolve_domain(spec)
        got_tbl = got_tbl.key if got_tbl is not None else None
        got_leg = _legacy_domain(spec)
        if not (got_tbl == got_leg == want):
            bad.append(f"{spec!r}: 表={got_tbl} 旧链={got_leg} 期望={want}")
    ok(f"真值表 {len(BATTERY)} 例：resolve_domain ≡ _legacy_domain ≡ 期望", not bad,
       "; ".join(bad[:5]))
    # 按域汇总（报告里要能看到"四个域各几例"）
    per = {}
    for spec, want in BATTERY:
        per.setdefault(want or "(无域)", []).append(spec)
    for k, v in per.items():
        print(f"      {k:8s} {len(v)} 例：{', '.join(repr(x) for x in v[:4])}"
              + ("  …" if len(v) > 4 else ""))

    print("\n[D2] 判域互斥（任一 spec 至多命中一个域）")
    hits = []
    for spec, _want in BATTERY:
        n = [d.key for d in S.DOMAINS.values() if d.detect(spec)]
        if len(n) > 1:
            hits.append(f"{spec!r} 同时命中 {n}")
    ok(f"{len(BATTERY)} 例中无一例多命中", not hits, "; ".join(hits[:3]))
    # 顺序无关性：DOMAIN_ORDER 反转后 resolve_domain 结果必须不变（互斥 ⇒ 与顺序无关）
    orig = S.DOMAIN_ORDER
    try:
        S.DOMAIN_ORDER = tuple(reversed(orig))          # type: ignore[misc]
        diff = [spec for spec, want in BATTERY
                if ((S.resolve_domain(spec).key if S.resolve_domain(spec) else None) != want)]
    finally:
        S.DOMAIN_ORDER = orig                            # type: ignore[misc]
    ok("DOMAIN_ORDER 反转后结果不变（查表与顺序无关）", not diff, str(diff[:3]))


def d3_declarations() -> None:
    print("\n[D3] 声明层同源（表字段 ↔ 既有正本）")
    from strategy import reports
    from strategy import managed as M
    assert reports  # 仅为显式声明"本条判据钉的是 reports 的口径"
    for k, d in S.DOMAINS.items():
        ok(f"[{k}] market ∈ {S.DOMAIN_MARKETS}", d.market in S.DOMAIN_MARKETS, d.market)
        # allow_short 正本 = pipeline 的 `market in ("crypto","fut")`
        ok(f"[{k}] allow_short == (market ∈ crypto/fut)（既有表达式）",
           d.allow_short == (d.market in ("crypto", "fut")), f"{d.allow_short}")
        # annual_days 正本 = reports.py:531 的 `365 if market == "crypto" else 244`
        ok(f"[{k}] annual_days == (365 if market==crypto else 244)（reports 口径）",
           d.annual_days == (365 if d.market == "crypto" else 244), f"{d.annual_days}")
    # day_offset_s 正本 = managed 的两个常量
    ok("ashare.day_offset_s == managed.ASHARE_DAY_OFFSET_S",
       S.DOMAINS["ashare"].day_offset_s == M.ASHARE_DAY_OFFSET_S,
       f"{S.DOMAINS['ashare'].day_offset_s} vs {M.ASHARE_DAY_OFFSET_S}")
    ok("etf.day_offset_s == managed.ASHARE_DAY_OFFSET_S（ETF 走 A 股 manage）",
       S.DOMAINS["etf"].day_offset_s == M.ASHARE_DAY_OFFSET_S)
    ok("crypto.day_offset_s == managed.CRYPTO_DAY_OFFSET_S",
       S.DOMAINS["crypto"].day_offset_s == M.CRYPTO_DAY_OFFSET_S,
       f"{S.DOMAINS['crypto'].day_offset_s} vs {M.CRYPTO_DAY_OFFSET_S}")
    ok("fut.require_full_time=True（无固定 offset ⇒ 纯日期决策 fail-closed）",
       S.DOMAINS["fut"].require_full_time is True)
    ok("crypto/ashare/etf 不要求完整时刻",
       not (S.DOMAINS["crypto"].require_full_time or S.DOMAINS["ashare"].require_full_time
            or S.DOMAINS["etf"].require_full_time))
    # 成本模型：三套独立；A 股/ETF 同族，crypto/fut 各自独立且必须带修法提示
    ok("costs_model: ashare/etf 同族", S.DOMAINS["ashare"].costs_model == S.DOMAINS["etf"].costs_model)
    ok("costs_model: crypto/fut 各自独立（三套不通用）",
       len({S.DOMAINS["ashare"].costs_model, S.DOMAINS["crypto"].costs_model,
            S.DOMAINS["fut"].costs_model}) == 3)
    ok("非 A 股族的 costs_hint 非空（错配时报错要给修法）",
       all(S.DOMAINS[k].costs_hint for k in ("crypto", "fut")))


def d4_reject_key_vs_rust() -> None:
    print("\n[D4] reject_code_key ↔ Rust 引擎 rejects 契约（文本钉 main.rs）")
    if not MAIN_RS.exists():
        ok("main.rs 可达", False, str(MAIN_RS))
        return
    txt = MAIN_RS.read_text(encoding="utf-8", errors="replace")
    # 三处 rejects_json emit（A 股 :970 ts_code / 加密 :1196 symbol / 期货 :1500+ symbol）
    for key in ("ts_code", "symbol"):
        n = txt.count(f'"{key}": r.{key}')
        print(f"      main.rs 里 \"{key}\": r.{key} 出现 {n} 次")
    ok('A 股/ETF 的 reject_code_key == "ts_code" 且在 main.rs 的 rejects emit 中',
       S.DOMAINS["ashare"].reject_code_key == "ts_code"
       and '"ts_code": r.ts_code' in txt
       and S.DOMAINS["etf"].reject_code_key == "ts_code")
    ok('加密/期货的 reject_code_key == "symbol" 且在 main.rs 的 rejects emit 中',
       S.DOMAINS["crypto"].reject_code_key == "symbol"
       and S.DOMAINS["fut"].reject_code_key == "symbol"
       and '"symbol": r.symbol' in txt)


def d5_d6_manage_and_retired() -> None:
    print("\n[D5] manage_ref 可解析（真 import 真取函数）")
    for k, d in S.DOMAINS.items():
        if d.retired_msg:
            ok(f"[{k}] 退役域不声明 manage_ref", d.manage_ref is None)
            continue
        try:
            fn = S.domain_manage(d)
            ok(f"[{k}] manage_ref {d.manage_ref!r} → 可调用", callable(fn), repr(fn))
        except Exception as e:                                          # noqa: BLE001
            ok(f"[{k}] manage_ref {d.manage_ref!r} 可解析", False, f"{type(e).__name__}: {e}")
    # 反例：非法 ref 必须给 BadArgs（不是 KeyError/ImportError）
    from strategy.errors import BadArgs
    bad_ok = True
    for ref in ("nosuchmod:fn", "managed", "", "managed:nosuchfn"):
        d = S.DOMAINS["ashare"]
        try:
            S.domain_manage(S.DomainSpec(key="x", detect=lambda _s: False, manage_ref=ref))
            bad_ok = False
        except BadArgs:
            pass
        except Exception:                                               # noqa: BLE001
            bad_ok = False
    ok("非法 manage_ref 一律 BadArgs（fail-closed，不是栈回溯）", bad_ok)

    print("\n[D6] 退役域 kline：判定保留 + 入口 fail-fast")
    k = S.DOMAINS["kline"]
    ok("kline 仍可判定（is_kline_spec('kline:5min') 为真）", S.is_kline_spec("kline:5min"))
    ok("kline.materialize is None（没有装配入口）", k.materialize is None)
    ok("kline 两套 fail-fast 文案齐（日线 + 分钟快照）",
       bool(k.retired_msg and k.retired_intraday_msg))


def d7_real_strategies() -> None:
    print("\n[D7] 真实策略文件 → 生效 bars → 查表域（把声明钉回生产输入）")
    # (策略文件, 生效 bars 的来源, 期望域)
    cases = [
        ("examples/ashare/pe_gap_np_growth2.py", None, "ashare"),   # CONFIG 无 bars → 缺省 lake
        ("examples/crypto/demo/versions/crypto_momentum.py", None, "crypto"),     # CONFIG["bars"]="crypto:1h"
        ("examples/fut/fut_trend_ma.py", None, "fut"),              # CONFIG["bars"]="fut:1d"
        ("examples/ashare/etf_rotation.py", "etf", "etf"),          # CONFIG **无** bars ⇒ 必须显式 --bars etf
    ]
    for rel, cli_bars, want in cases:
        p = HERE.parent / rel
        if not p.exists():
            ok(f"{rel} 存在", False, str(p))
            continue
        strat = load(str(p))
        eff = cli_bars or str(strat.config.get("bars") or "lake")
        d = S.resolve_domain(eff)
        got = d.key if d else None
        ok(f"{Path(rel).name:26s} 生效 bars={eff!r} → 域 {got}", got == want, f"期望 {want}")
        # 策略自己声明了 bars 的，必须自足（CLI 不传 --bars 也对）
        decl = strat.config.get("bars")
        if decl:
            dd = S.resolve_domain(decl)
            ok(f"{Path(rel).name:26s} CONFIG['bars']={decl!r} 自足 → 域 {dd.key if dd else None}",
               dd is not None and dd.key == want)
    # 已知缺口（**如实报告，不豁免**）：etf_rotation.py / etf_multifactor.py 的 CONFIG 没有
    # `bars` 键 ⇒ CLI 缺省落到 lake ⇒ 实测 rc=2「信号未产生任何买入边沿」。
    # 本判据不主张它们是"合格"，只是**不在本套件的判红范围**（要改的是策略文件，不在本次写权内）。
    for rel in ("examples/ashare/etf_rotation.py", "examples/ashare/etf_multifactor.py"):
        p = HERE.parent / rel
        if p.exists():
            decl = load(str(p)).config.get("bars")
            if not decl:
                print(f"      ⚠️ {Path(rel).name}：CONFIG 未声明 bars（CLI 缺省 → lake）；"
                      f"ETF 策略须显式 --bars etf，本套件不把它算作通过项")


def main() -> int:
    print("=" * 78)
    print("域注册表一致性判据（sources.DOMAINS ≡ pipeline 既有分派链）")
    print("=" * 78)
    print(f"表内域：{list(S.DOMAINS)}")
    print(f"分派顺序：{S.DOMAIN_ORDER}")
    d1_and_d2()
    d3_declarations()
    d4_reject_key_vs_rust()
    d5_d6_manage_and_retired()
    d7_real_strategies()
    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
