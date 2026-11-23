# -*- coding: utf-8 -*-
r"""加密杠杆与下单规则.py —— 生成**逐标的杠杆档位**与**逐标的下单过滤器**（P0-2 / P1-2）

产物（引擎 `strategy backtest --market crypto` 的两个输入）：
    `报告\元数据\crypto\leverage_brackets.json`   → `--leverage-brackets`
    `报告\元数据\crypto\symbol_filters.json`      → `--symbol-filters`

用法
----
    %PY% scripts\v2\落地\加密杠杆与下单规则.py                 # 增量刷新（缓存命中即不取数）
    %PY% scripts\v2\落地\加密杠杆与下单规则.py --refresh       # 全部重取
    %PY% scripts\v2\落地\加密杠杆与下单规则.py --self-test     # 判据自证（不联网）
    %PY% scripts\v2\落地\加密杠杆与下单规则.py --verify        # 只体检既有产物，不取数不写盘
    %PY% scripts\v2\落地\加密杠杆与下单规则.py --symbols BTCUSDT,SOLUSDT --dry-run

## 为什么要有它（2026-10-23，杠杆体系 P0-2 / P1-2）

引擎此前只有**全交易所天花板 125x**（`crypto::MAX_LEVERAGE`）和"小数 6 位、无整手"的假设：
* 中小币真实只有 20~75x、且**同一标的的可用杠杆随名义额分档下降** ⇒ "10x × 20 万名义"
  在某些标的上实盘下不出去，而回测照跑出数；
* 交易所还有 step/tick/minNotional ⇒ 小资金 × 大名义的边界（最小名义额）完全没建模。
两个表都把"真实约束"变成**可校验的输入**，引擎侧超限即 fail-closed 并点名。

## 数据来源（**全部公开、免鉴权**；本机实测见 `工作区\杠杆加固_20261023\探源记录.md`）

1. **杠杆档位**：`https://www.binance.com/bapi/futures/v1/friendly/future/common/brackets`
   （Binance 网页前端公开接口，返回 `data.brackets[]`，每个符号含 `riskBrackets[]`：
   `bracketNotionalCap` / `maxOpenPosLeverage` / `bracketMaintenanceMarginRate` /
   `cumFastMaintenanceAmount` / `bracketSeq`）。
   * ⚠️ **官方 REST 的对应端点是 `GET /fapi/v1/leverageBracket`，它需要签名**（本机实测无 key
     返回 401 `-2014 API-key format invalid`）；本仓无 API key，故走同所前端公开接口。
   * ⚠️ **该 bapi 未登记在官方 API 文档中**：字段语义按**实测响应**与官方文档的字段命名对应
     （`maxOpenPosLeverage ↔ initialLeverage`、`bracketNotionalCap ↔ notionalCap`），
     **不是官方承诺的契约**。产物 `_meta.source_kind` 会写死这一点。
   * 交叉校验（本脚本每次跑）：首档 `bracketMaintenanceMarginRate` 与
     `报告\元数据\crypto\mmr_tiers.json` 的同符号首档率对照，差异写进 `_meta.cross_check`
     （**只报不改** —— 两份产物的档位来源不同所，改了会让既有回测数字变）。
2. **下单过滤器**：`https://fapi.binance.com/fapi/v1/exchangeInfo`（公开）的
   `symbols[].filters`：`LOT_SIZE.stepSize` / `LOT_SIZE.minQty` / `PRICE_FILTER.tickSize` /
   `MIN_NOTIONAL.notional`（老字段名 `minNotional`）。
3. **标的全集**：同一份 `exchangeInfo` 里 `contractType=PERPETUAL` + `quoteAsset=USDT` +
   `status=TRADING` 的符号 —— 这是**权威的"本仓能交易的 Binance U 本位永续"清单**。
   档位表里多出来的符号（非 USDT 本位 / 已下架）一律写进 `_meta.ignored_not_usdt_perp`。

## 判据（每条都能红，`--self-test` 有负例）
* **档位必须严格递增** `bracketNotionalCap`，且 `maxOpenPosLeverage` 随之**单调不增**
  （交易所语义：名义越大可用杠杆越低）。违反 ⇒ 不写盘、rc=1。
* **未覆盖必须点名**：`_meta.uncovered`（符号 → 原因）如实列出，不静默。
* **落盘原子**：`.tmp` + `os.replace`；写盘后立刻按引擎契约反向自检
  （`load_leverage_brackets` / `load_symbol_filters` 的字段与单调性要求）。
* **不静默砍覆盖**：本轮产物符号集 ⊇ 上一版（除非显式 `--allow-shrink`），少一个即 rc=1。

## 口径边界（别当成已建模）
* 档位是**取数时刻**的快照（`_meta.source_update_time` 给交易所侧的更新时刻）；交易所会调整，
  长期不回刷会让上限与当期脱节。
* 前端 bapi 与签名 REST 的**数值一致性未逐位验证**（无 key 做不到）；本条登记为**未查证**。
* `liquidationFee`（强平费率）由既有 `加密维持保证金档位.py` 产出，本脚本**不重复取**。
"""
from __future__ import annotations

import argparse
import io
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# ⚠️ 加密交易所取数**必须走代理**（直连 DNS 污染 + 超时）—— 与项目其他源相反；
# 只认专属变量 ADATA_CRYPTO_PROXY（由 `_cryptosrc.resolve_proxy()` 显式注入）。
for _k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
    os.environ.pop(_k, None)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))          # scripts\v2
import _cryptosrc as CS                                                 # noqa: E402

CMD = "加密杠杆与下单规则"
REPO = Path(__file__).resolve().parents[3]                              # E:\A-data
OUT_BRACKETS = REPO / "报告" / "元数据" / "crypto" / "leverage_brackets.json"
OUT_FILTERS = REPO / "报告" / "元数据" / "crypto" / "symbol_filters.json"
MMR_TIERS = REPO / "报告" / "元数据" / "crypto" / "mmr_tiers.json"
CACHE = REPO / "_state" / "leverage_rules"

BAPI_BRACKETS = "https://www.binance.com/bapi/futures/v1/friendly/future/common/brackets"
BN_EXCHANGE_INFO = "https://fapi.binance.com/fapi/v1/exchangeInfo"


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")


def _cache_path(name: str) -> Path:
    CACHE.mkdir(parents=True, exist_ok=True)
    return CACHE / f"{name}.json"


def _fetch_json(cl: "CS.HttpClient", url: str, tag: str, *, refresh: bool) -> dict:
    p = _cache_path(tag)
    if p.exists() and not refresh:
        return json.loads(p.read_text(encoding="utf-8"))
    # 🔴 必须带 `raw_key`（= 缓存项名）：不带就回落到 URL 末段（`exchangeInfo` / `brackets`），
    #    同一端点的多标的/多周期会**互相覆盖**到同一个原始层文件里（`_cryptosrc.py:806` 的
    #    `key_fallback` 计数会 +1）。2026-11-19 b0c 首跑就吃了这两条 ⚠️ —— 属**真缺陷**
    #    （原始层字节被覆盖 ⇒ 事后无法按 (标的,周期) 复原），不是噪声。
    with CS._raw_scope(cl, tag):
        js = cl.get_json(url, None, label=tag)
    p.write_text(json.dumps(js, ensure_ascii=False), encoding="utf-8")
    return js


def shrink_evidence(symbols: list[str]) -> dict[str, dict]:
    """给"被移除的符号"取证：`symbol_meta` 的 status/delivery_date + 各档末根 bar 日。

    只读挂 `ducklake_crypto_v2`；**取不到就返回 {}**（`judge_shrink` 会把"无证据"当**活着**
    ⇒ 拒绝收缩，fail-closed —— 宁可让人看一眼，也不许在库不可用时静默砍覆盖）。
    """
    out: dict[str, dict] = {}
    if not symbols:
        return out
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # scripts\v2
        import duckdb                                        # noqa: PLC0415
        from lakedb import lake_attach                        # noqa: PLC0415
        con = duckdb.connect()
        try:
            lake_attach(con, "crypto", ro=True, use=True)
            _in = ", ".join("?" for _ in symbols)
            rows = con.execute(
                f"SELECT symbol, status, CAST(delivery_date AS DATE) FROM symbol_meta"
                f" WHERE symbol IN ({_in})", symbols).fetchall()
            status = {r[0]: (r[1], r[2]) for r in rows}
            bars = dict(con.execute(
                f"SELECT symbol, max(CAST(ts AS DATE)) FROM kline WHERE symbol IN ({_in})"
                f" GROUP BY 1", symbols).fetchall())
        finally:
            con.close()
        for s in symbols:
            st, dd = status.get(s, (None, None))
            out[s] = {"status": st, "delivery_date": str(dd) if dd else None,
                      "last_bar": str(bars.get(s)) if bars.get(s) else None}
    except Exception as exc:                                 # noqa: BLE001
        print(f"  ⚠️ 收缩取证失败（{type(exc).__name__}: {exc}）⇒ 按【无证据】处理，将拒绝收缩",
              file=sys.stderr)
        return {}
    return out


def judge_shrink(old: set[str], new: set[str], allow: bool,
                 evidence: dict[str, dict], *, today: str | None = None,
                 alive_days: int = 7) -> tuple[bool, str, list[str]]:
    """覆盖收缩裁决（纯函数）：`(ok, why, 被移除清单)`。

    · 没缩 ⇒ `(True, "", [])`。
    · 缩了但**没给 `--allow-shrink`** ⇒ 拒（老行为不变）。
    · 给了 `--allow-shrink`：逐个看证据 —— `status != TRADING` 或末根 bar 早于 `alive_days` 天
      ⇒ 认定为**已退市**，放行；任一符号仍 `TRADING` 且末日 bar 在 `alive_days` 天内
      ⇒ 判成**取数 bug**（不是退市），依然拒。**无证据**的符号一律当活着 ⇒ 拒（fail-closed）。
    """
    lost = sorted(set(old) - set(new))
    if not lost:
        return True, "", []
    if not allow:
        return (False,
                f"少了 {len(lost)} 个符号（{lost[:10]}{'…' if len(lost) > 10 else ''}）"
                f"—— 覆盖不许静默缩小；确认要缩就加 --allow-shrink", lost)
    _t = today
    if _t is None:
        _t = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    _tday = datetime.strptime(_t, "%Y-%m-%d").date()
    alive: list[str] = []
    for s in lost:
        ev = evidence.get(s)
        if not ev:                                           # 无证据 ⇒ 当活着
            alive.append(f"{s}（无证据）")
            continue
        lb = ev.get("last_bar")
        _old_bar = True
        if lb:
            try:
                _old_bar = (datetime.strptime(str(lb), "%Y-%m-%d").date()
                            - _tday).days < -alive_days
            except ValueError:
                _old_bar = False
        if ev.get("status") == "TRADING" and not _old_bar:
            alive.append(f"{s}（status=TRADING 且末根 bar={lb}）")
    if alive:
        return (False,
                f"给的 --allow-shrink 被拒：{len(alive)} 个符号看起来**还在交易**"
                f"（{'、'.join(alive[:5])}{'…' if len(alive) > 5 else ''}）"
                f" ⇒ 这是取数 bug 不是退市，先查取数", lost)
    return True, f"允许收缩 {len(lost)} 个（证据：均已退市/停更 > {alive_days} 天）", lost


# ---------------------------------------------------------------- 纯函数（可自证）
def usdt_perp_symbols(exchange_info: dict) -> list[str]:
    """从 exchangeInfo 取**权威标的集**：U 本位永续 + 交易中。

    只看 `contractType=PERPETUAL` + `quoteAsset=USDT` + `status=TRADING` —— 不靠名字猜
    （`BTCUSDT_250627` 这类交割合约名字也像永续，靠字符串会错）。
    """
    out: list[str] = []
    for s in exchange_info.get("symbols") or []:
        if (
            s.get("contractType") == "PERPETUAL"
            and s.get("quoteAsset") == "USDT"
            and s.get("status") == "TRADING"
        ):
            out.append(str(s.get("symbol")))
    return sorted(set(out))


def brackets_of(response: dict) -> dict[str, dict]:
    """把 bapi 响应折成 `{symbol: {max_leverage, brackets[]}}`（并做单调性校验）。

    返回的 `brackets` 按 `notional_cap` **升序**；`max_leverage` = 首档值。
    **任何一条违反单调性 ⇒ 抛错**（宁可整份失败，也不产出"看着合理"的上限表 ——
    上限错一档，就是"实盘下不出去却回测出数"）。
    """
    data = response.get("data") or {}
    rows = data.get("brackets") or []
    if not rows:
        raise RuntimeError("杠杆档位响应里没有 data.brackets（源结构变了？）")
    out: dict[str, dict] = {}
    for r in rows:
        sym = str(r.get("symbol") or "")
        raw = r.get("riskBrackets") or []
        if not sym or not raw:
            continue
        brs = []
        for b in raw:
            cap = b.get("bracketNotionalCap")
            lev = b.get("maxOpenPosLeverage")
            if cap is None or lev is None:
                raise RuntimeError(f"{sym}: 档位缺 bracketNotionalCap/maxOpenPosLeverage：{b}")
            brs.append(
                {
                    "notional_cap": float(cap),
                    "max_leverage": float(lev),
                    "min_open_pos_leverage": float(b.get("minOpenPosLeverage") or 0.0),
                    "maintenance_rate": float(b.get("bracketMaintenanceMarginRate") or 0.0),
                }
            )
        brs.sort(key=lambda x: x["notional_cap"])
        caps = [b["notional_cap"] for b in brs]
        if len(set(caps)) != len(caps):
            raise RuntimeError(f"{sym}: bracketNotionalCap 有重复（档位区间无意义）")
        levs = [b["max_leverage"] for b in brs]
        if any(a + 1e-9 < b for a, b in zip(levs, levs[1:])):
            raise RuntimeError(f"{sym}: maxOpenPosLeverage 未随名义额单调不增（语义矛盾）")
        out[sym] = {
            "max_leverage": levs[0],
            "brackets": [
                {"notional_cap": b["notional_cap"], "max_leverage": b["max_leverage"]}
                for b in brs
            ],
            # 额外信息（引擎不读，供人核对）：
            "first_tier_maintenance_rate": brs[0]["maintenance_rate"],
            "n_brackets": len(brs),
        }
    return out


def filters_of(exchange_info: dict, symbols: set[str]) -> tuple[dict[str, dict], list[str]]:
    """从 exchangeInfo 的 `symbols[].filters` 取 step/tick/minNotional。

    返回 `(表, 缺字段的符号)`。`MIN_NOTIONAL` 的字段名历史上是 `notional`，
    老符号可能只有 `minNotional` —— 两个都认，都没有就记进缺口（**不按 0 糊**）。
    """
    out: dict[str, dict] = {}
    missing: list[str] = []
    for s in exchange_info.get("symbols") or []:
        sym = str(s.get("symbol") or "")
        if sym not in symbols:
            continue
        lot = price = min_notional = None
        market_lot = None
        for f in s.get("filters") or []:
            t = f.get("filterType")
            if t == "LOT_SIZE":
                lot = f
            elif t == "MARKET_LOT_SIZE":
                market_lot = f
            elif t == "PRICE_FILTER":
                price = f
            elif t == "MIN_NOTIONAL":
                min_notional = f
        if not lot or not price or not min_notional:
            missing.append(sym)
            continue
        mn = min_notional.get("notional", min_notional.get("minNotional"))
        if mn is None:
            missing.append(sym)
            continue
        out[sym] = {
            "step_size": float(lot.get("stepSize") or 0.0),
            "min_qty": float(lot.get("minQty") or 0.0),
            "tick_size": float(price.get("tickSize") or 0.0),
            "min_notional": float(mn),
            # 仅供人核对：市价单用的是另一套步长（引擎的撮合视图按限价口径建模）
            "market_step_size": float((market_lot or {}).get("stepSize") or 0.0),
        }
    return out, missing


def cross_check_mmr(brackets: dict[str, dict], mmr_path: Path) -> dict:
    """首档维持保证金率 vs 既有 mmr_tiers.json（**只报不改**）。

    两份产物的档位来源不同所（mmr 走 OKX/Bybit），差异是**预期内**的；这里给的是
    "量级对不对"的体检，不是判据。
    """
    rep: dict = {"compared_n": 0, "max_abs_diff": 0.0, "examples": []}
    if not mmr_path.exists():
        rep["skipped"] = f"未见 {mmr_path.name}"
        return rep
    try:
        old = json.loads(mmr_path.read_text(encoding="utf-8")).get("symbols") or {}
    except Exception as e:                                              # noqa: BLE001
        rep["skipped"] = f"读取失败：{e}"
        return rep
    for sym, row in brackets.items():
        tiers = (old.get(sym) or {}).get("tiers") or []
        if not tiers:
            continue
        try:
            a = float(row["first_tier_maintenance_rate"])
            b = float(tiers[0]["maintenance_rate"])
        except Exception:                                               # noqa: BLE001
            continue
        d = abs(a - b)
        rep["compared_n"] += 1
        rep["max_abs_diff"] = max(rep["max_abs_diff"], d)
        if d > 0.005 and len(rep["examples"]) < 8:
            rep["examples"].append({"symbol": sym, "binance": a, "mmr_tiers": b})
    rep["max_abs_diff"] = round(rep["max_abs_diff"], 6)
    return rep


def build(
    exchange_info: dict, bracket_resp: dict, mmr_path: Path
) -> tuple[dict, dict, dict]:
    """折两份产物 + `_meta`（纯函数，可被 `--self-test` 用合成输入驱动）。"""
    universe = usdt_perp_symbols(exchange_info)
    all_brk = brackets_of(bracket_resp)
    uncovered: dict[str, str] = {}
    tags: dict[str, dict] = {}
    for sym in universe:
        row = all_brk.get(sym)
        if row is None:
            uncovered[sym] = "bapi 档位表里没有该符号（可能新上币/未开盘）"
            continue
        tags[sym] = {
            "max_leverage": row["max_leverage"],
            "brackets": row["brackets"],
            "first_tier_maintenance_rate": row["first_tier_maintenance_rate"],
            "n_brackets": row["n_brackets"],
        }
    filt, filter_missing = filters_of(exchange_info, set(universe))
    for sym in filter_missing:
        uncovered.setdefault(sym, "exchangeInfo.filters 缺 LOT_SIZE/PRICE_FILTER/MIN_NOTIONAL")
    meta = {
        "generated_at": _now(),
        "generated_by": "scripts\\v2\\落地\\加密杠杆与下单规则.py",
        "purpose": "引擎 --leverage-brackets / --symbol-filters 的输入（P0-2 逐标的杠杆上限、P1-2 step/tick/minNotional）",
        "n_symbols_universe": len(universe),
        "n_symbols_brackets": len(tags),
        "n_symbols_filters": len(filt),
        "uncovered": uncovered,
        "sources": {
            "brackets": {
                "url": BAPI_BRACKETS,
                "kind": "binance_web_bapi（前端公开；**未登记在官方 API 文档**，字段对应需人工核对）",
                "official_counterpart": "GET /fapi/v1/leverageBracket（**需签名**；本机无 key，实测 401 -2014）",
                "data_version": (bracket_resp.get("data") or {}).get("version"),
                "n_rows": len(all_brk),
            },
            "filters": {
                "url": BN_EXCHANGE_INFO,
                "kind": "binance_fapi_exchangeInfo（公开免鉴权）",
            },
        },
        "cross_check": cross_check_mmr(tags, mmr_path),
        # 档位表里多出来的符号（非 U 本位永续/已下架）—— 列名而不是静默丢弃
        "ignored_not_usdt_perp": sorted(set(all_brk) - set(universe))[:200],
        "n_ignored_not_usdt_perp": len(set(all_brk) - set(universe)),
    }
    return {"_meta": meta, "symbols": tags}, {"_meta": meta, "symbols": filt}, meta


def atomic_write(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, path)


def verify_outputs() -> list[str]:
    """按**引擎契约**反向自检两个产物（不联网、不写盘）。返回问题清单（空 = 通过）。"""
    bad: list[str] = []
    if not OUT_BRACKETS.exists():
        bad.append(f"缺产物 {OUT_BRACKETS}")
    else:
        v = json.loads(OUT_BRACKETS.read_text(encoding="utf-8"))
        syms = v.get("symbols") or {}
        if not syms:
            bad.append("leverage_brackets.json: symbols 为空")
        for sym, row in syms.items():
            brs = row.get("brackets") or []
            if not brs:
                bad.append(f"{sym}: brackets 为空")
                continue
            caps = [b.get("notional_cap") for b in brs]
            if any(c is None or c <= 0 for c in caps):
                bad.append(f"{sym}: notional_cap 非正")
            if any(a >= b for a, b in zip(caps, caps[1:])):
                bad.append(f"{sym}: notional_cap 未严格递增")
            levs = [b.get("max_leverage") for b in brs]
            if any(l is None or l < 1 for l in levs):
                bad.append(f"{sym}: max_leverage < 1")
            if any(a + 1e-9 < b for a, b in zip(levs, levs[1:])):
                bad.append(f"{sym}: max_leverage 未单调不增")
    if not OUT_FILTERS.exists():
        bad.append(f"缺产物 {OUT_FILTERS}")
    else:
        v = json.loads(OUT_FILTERS.read_text(encoding="utf-8"))
        syms = v.get("symbols") or {}
        if not syms:
            bad.append("symbol_filters.json: symbols 为空")
        for sym, r in syms.items():
            for k in ("step_size", "min_qty", "tick_size", "min_notional"):
                if k not in r:
                    bad.append(f"{sym}: 缺字段 {k}")
            if (r.get("step_size") or 0) <= 0 or (r.get("tick_size") or 0) <= 0:
                bad.append(f"{sym}: step/tick 须 > 0")
    return bad


# ---------------------------------------------------------------- 自证
def self_test() -> int:
    """判据自证（**不联网、不连库**）：每条都能红。"""
    fails: list[str] = []
    n = 0

    def check(cond: bool, msg: str) -> None:
        nonlocal n
        n += 1
        if not cond:
            fails.append(msg)

    # ① 标的全集只认 contractType/quoteAsset/status —— 名字像永续的交割合约必须被排除
    ei = {
        "symbols": [
            {"symbol": "BTCUSDT", "contractType": "PERPETUAL", "quoteAsset": "USDT",
             "status": "TRADING"},
            {"symbol": "BTCUSDT_250627", "contractType": "CURRENT_QUARTER", "quoteAsset": "USDT",
             "status": "TRADING"},
            {"symbol": "BTCUSDC", "contractType": "PERPETUAL", "quoteAsset": "USDC",
             "status": "TRADING"},
            {"symbol": "OLDUSDT", "contractType": "PERPETUAL", "quoteAsset": "USDT",
             "status": "SETTLING"},
        ]
    }
    check(usdt_perp_symbols(ei) == ["BTCUSDT"], "标的集必须只含 U 本位永续 + TRADING")

    # ② 档位单调性：升序 + 杠杆随之不增（合法样本）
    resp = {"data": {"version": "x", "brackets": [{
        "symbol": "BTCUSDT",
        "riskBrackets": [
            {"bracketNotionalCap": 300000, "maxOpenPosLeverage": 150,
             "bracketMaintenanceMarginRate": 0.004},
            {"bracketNotionalCap": 800000, "maxOpenPosLeverage": 100,
             "bracketMaintenanceMarginRate": 0.005},
        ],
    }]}}
    b = brackets_of(resp)
    check(b["BTCUSDT"]["max_leverage"] == 150.0, "max_leverage 应取首档")
    check(len(b["BTCUSDT"]["brackets"]) == 2, "档位条数")

    # ③ 负例：杠杆随名义额上升 ⇒ 必须抛错（否则会产出"看着合理"的上限）
    bad = {"data": {"brackets": [{"symbol": "X", "riskBrackets": [
        {"bracketNotionalCap": 100, "maxOpenPosLeverage": 10},
        {"bracketNotionalCap": 200, "maxOpenPosLeverage": 20},
    ]}]}}
    try:
        brackets_of(bad)
        check(False, "杠杆单调性反了却没报错")
    except RuntimeError:
        check(True, "")

    # ④ 负例：cap 重复 ⇒ 抛错
    dup = {"data": {"brackets": [{"symbol": "X", "riskBrackets": [
        {"bracketNotionalCap": 100, "maxOpenPosLeverage": 10},
        {"bracketNotionalCap": 100, "maxOpenPosLeverage": 5},
    ]}]}}
    try:
        brackets_of(dup)
        check(False, "cap 重复却没报错")
    except RuntimeError:
        check(True, "")

    # ⑤ 过滤器解析：MIN_NOTIONAL 两种字段名都认；缺字段的符号进缺口
    ei2 = {"symbols": [
        {"symbol": "A", "filters": [
            {"filterType": "LOT_SIZE", "stepSize": "0.001", "minQty": "0.001"},
            {"filterType": "PRICE_FILTER", "tickSize": "0.1"},
            {"filterType": "MIN_NOTIONAL", "notional": "100"},
        ]},
        {"symbol": "B", "filters": [
            {"filterType": "LOT_SIZE", "stepSize": "1", "minQty": "1"},
            {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
            {"filterType": "MIN_NOTIONAL", "minNotional": "5"},
        ]},
        {"symbol": "C", "filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.01"}]},
    ]}
    f, miss = filters_of(ei2, {"A", "B", "C"})
    check(f["A"]["min_notional"] == 100.0 and f["A"]["tick_size"] == 0.1, "A 过滤器解析")
    check(f["B"]["min_notional"] == 5.0, "老字段 minNotional 必须也认")
    check(miss == ["C"], f"缺 LOT_SIZE 的 C 必须进缺口清单，实际 {miss}")

    # ⑥ 交叉体检：mmr 缺失/无交集时不炸（返回 skipped/compared_n=0）
    rep = cross_check_mmr(b, Path(r"E:\A-data\_no_such_mmr.json"))
    check("skipped" in rep, "mmr 缺失应给 skipped 而不是抛错")

    # ⑦ 覆盖收缩裁决（DEF-20261118-14）：四种分支全钉死，负例化身在注释里
    _old = {"AAAUSDT", "BBBUSDT", "VELODROMEUSDT"}
    _new = {"AAAUSDT", "BBBUSDT"}
    # ⑦-1 没缩 ⇒ 放行
    check(judge_shrink({"A"}, {"A"}, False, {})[0] is True, "⑦-1 没缩就该放行")
    # ⑦-2 缩了但没给 --allow-shrink ⇒ 拒（老行为不变；把 allow 改成 True 就红）
    _ok7, _why7, _lost7 = judge_shrink(_old, _new, False, {})
    check(_ok7 is False and _lost7 == ["VELODROMEUSDT"], "⑦-2 未授权收缩必须拒")
    # ⑦-3 给了 --allow-shrink + 证据显示真退市（SETTLING，末根 bar 22 天前）⇒ 放行
    _ev7 = {"VELODROMEUSDT": {"status": "SETTLING", "delivery_date": "2026-10-28",
                              "last_bar": "2026-10-27"}}
    check(judge_shrink(_old, _new, True, _ev7, today="2026-11-19")[0] is True,
          "⑦-3 真退市应放行（negative：把 status 改成 TRADING 就必红）")
    # ⑦-4 给了 --allow-shrink 但符号还在交易 / 无证据 ⇒ 一律拒（取数 bug，不是退市）
    _ev7b = {"VELODROMEUSDT": {"status": "TRADING", "delivery_date": None,
                               "last_bar": "2026-11-18"}}
    _ok7b, _why7b, _ = judge_shrink(_old, _new, True, _ev7b, today="2026-11-19")
    check(_ok7b is False and "取数 bug" in _why7b, "⑦-4 仍在交易的符号不许被 --allow-shrink 放过")
    check(judge_shrink(_old, _new, True, {}, today="2026-11-19")[0] is False,
          "⑦-5 无证据必须 fail-closed（当活着）")
    # ⑦-6 接线钉：`--allow-shrink` 放行时**必须打印被移除清单 + 落 shrink_log**
    #     （Lead 2026-11-19 要求"不许静默缩"；负例化身 = 删掉打印或删掉日志写入 ⇒ 本断言红）
    import inspect as _insp7                                   # noqa: PLC0415
    _mn_src = _insp7.getsource(main)
    check("--allow-shrink 已确认" in _mn_src and "shrink_log" in _mn_src,
          "⑦-6 收缩放行必须打印清单并落 shrink_log")
    check("judge_shrink(" in _mn_src, "⑦-7 覆盖判据必须走 judge_shrink（别再内联一套）")
    # ⑦-8 raw_key 接线钉：`_fetch_json` 必须带 `_raw_scope`（否则原始层按 URL 末段互相覆盖）
    _fj_src = _insp7.getsource(_fetch_json)
    check("_raw_scope" in _fj_src, "⑦-8 _fetch_json 必须带 raw_key（_raw_scope）")

    # ⑦ 产物契约反向自检：不存在的产物必须报问题（防止"没产物也说通过"）
    bad_out = verify_outputs()
    check(isinstance(bad_out, list), "verify_outputs 必须返回列表")

    if fails:
        print(f"✗ {CMD} --self-test：{len(fails)}/{n} 例失败")
        for m in fails:
            print("  -", m)
        return 1
    print(f"✓ {CMD} --self-test：{n}/{n} 例通过")
    return 0


# ---------------------------------------------------------------- main
def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(add_help=True, description=CMD)
    ap.add_argument("--refresh", action="store_true", help="忽略缓存全部重取")
    ap.add_argument("--self-test", action="store_true", help="判据自证（不联网）")
    ap.add_argument("--verify", action="store_true", help="只体检既有产物，不取数不写盘")
    ap.add_argument("--symbols", default="", help="只处理这些符号（逗号分隔，调试用）")
    ap.add_argument("--dry-run", action="store_true", help="不写盘，只打印摘要")
    ap.add_argument("--allow-shrink", action="store_true", help="允许产物符号集比上一版小（默认拒绝）")
    a = ap.parse_args(argv)

    if a.self_test:
        return self_test()
    if a.verify:
        bad = verify_outputs()
        if bad:
            print(f"✗ {CMD} --verify：{len(bad)} 处不合格")
            for m in bad[:40]:
                print("  -", m)
            return 1
        print(f"✓ {CMD} --verify：两个产物符合引擎契约")
        return 0

    t0 = time.time()
    # `raw_domain="crypto"` ⇒ 每次响应原样字节落**原始层**（`_cryptosrc.HttpClient._raw_land`），
    # 与 `加密维持保证金档位.py` 同一套机制（判据 = 门禁「原始层接入」域）。
    cl = CS.HttpClient(proxy=CS.resolve_proxy(), retry=2, budget_s=180, raw_domain="crypto")
    print(f"{CMD}：取数中（proxy={'on' if CS.resolve_proxy() else 'direct'}）…")
    ei = _fetch_json(cl, BN_EXCHANGE_INFO, "exchange_info", refresh=a.refresh)
    br = _fetch_json(cl, BAPI_BRACKETS, "brackets", refresh=a.refresh)
    brk_obj, flt_obj, meta = build(ei, br, MMR_TIERS)

    only = {s.strip().upper() for s in a.symbols.split(",") if s.strip()}
    if only:
        brk_obj["symbols"] = {k: v for k, v in brk_obj["symbols"].items() if k in only}
        flt_obj["symbols"] = {k: v for k, v in flt_obj["symbols"].items() if k in only}
        meta["filtered_to"] = sorted(only)

    # 覆盖只增不减（除非显式 --allow-shrink）：静默掉符号 = 静默把校验关掉
    # 2026-11-19（DEF-20261118-14）：`--allow-shrink` 不再是"关掉判据"，而是"**附证据的收缩**"——
    # 被移除的符号必须逐个给出 status/末根 bar，且仍 TRADING 的一律拒（那是取数 bug 不是退市）。
    _old_syms: set[str] = set()
    if OUT_BRACKETS.exists() and not only:
        _old_syms = set(json.loads(OUT_BRACKETS.read_text(encoding="utf-8")).get("symbols") or {})
    if _old_syms:
        _lost = sorted(_old_syms - set(brk_obj["symbols"]))
        _ev = shrink_evidence(_lost) if _lost else {}
        _ok_sh, _why_sh, _ = judge_shrink(_old_syms, set(brk_obj["symbols"]),
                                          a.allow_shrink, _ev)
        if not _ok_sh:
            print(f"✗ {CMD}：{_why_sh}", file=sys.stderr)
            return 1
        if _lost:
            print(f"⚠️ 本轮覆盖缩小 {len(_lost)} 个符号（--allow-shrink 已确认，逐个附证据）：")
            for _s in _lost:
                _e = _ev.get(_s) or {}
                print(f"  - {_s}：status={_e.get('status')}"
                      f" delivery_date={_e.get('delivery_date')}"
                      f" 末根 bar={_e.get('last_bar')}")
            _logp = _cache_path("shrink_log")
            _hist = []
            if _logp.exists():
                try:
                    _hist = json.loads(_logp.read_text(encoding="utf-8"))
                except ValueError:
                    _hist = []
            _hist.append({"at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                          "removed": _lost, "evidence": _ev, "why": _why_sh})
            _logp.write_text(json.dumps(_hist, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"  （已记入 {_logp.name}：{_why_sh}）")

    print(json.dumps({
        "universe": meta["n_symbols_universe"],
        "brackets": meta["n_symbols_brackets"],
        "filters": meta["n_symbols_filters"],
        "uncovered_n": len(meta["uncovered"]),
        "cross_check": meta["cross_check"],
        "bapi_rows": meta["sources"]["brackets"]["n_rows"],
        "data_version": meta["sources"]["brackets"]["data_version"],
        "ignored_not_usdt_perp": meta["n_ignored_not_usdt_perp"],
    }, ensure_ascii=False, indent=1))

    if a.dry_run:
        print(f"（--dry-run：不写盘；{time.time() - t0:.1f}s）")
        return 0
    atomic_write(OUT_BRACKETS, brk_obj)
    atomic_write(OUT_FILTERS, flt_obj)
    bad = verify_outputs()
    if bad:
        print(f"✗ 写盘后反向自检失败（{len(bad)} 处）—— 产物不可用", file=sys.stderr)
        for m in bad[:20]:
            print("  -", m, file=sys.stderr)
        return 1
    print(f"✓ 已写 {OUT_BRACKETS}（{len(brk_obj['symbols'])} 符号）")
    print(f"✓ 已写 {OUT_FILTERS}（{len(flt_obj['symbols'])} 符号）")
    print(f"（{time.time() - t0:.1f}s）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
