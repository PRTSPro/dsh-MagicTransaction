# -*- coding: utf-8 -*-
r"""加密维持保证金档位.py —— 生成**逐符号**维持保证金档位 + 强平清算费率
（引擎 `strategy backtest --market crypto --maint-tiers <本产物>` 的输入；缺陷单 D-MMR / D-LIQFEE）

用法
----
    %PY% scripts\v2\落地\加密维持保证金档位.py                    # 增量刷新（缓存命中即不取数）
    %PY% scripts\v2\落地\加密维持保证金档位.py --refresh          # 全部重取
    %PY% scripts\v2\落地\加密维持保证金档位.py --self-test        # 判据自证（不联网、不连库）
    %PY% scripts\v2\落地\加密维持保证金档位.py --verify           # 只体检既有产物，不取数不写盘
    %PY% scripts\v2\落地\加密维持保证金档位.py --symbols BTCUSDT,SOLUSDT --dry-run

产物
----
    `报告\元数据\crypto\mmr_tiers.json`
    { "_meta": {...},
      "symbols": { "BTCUSDT": { "liq_fee_rate": 0.0125,
                                "tiers": [{"notional_cap": .., "maintenance_rate": ..,
                                           "cumulative_maintenance_amount": 0.0}, ...] } } }
    引擎侧解析契约见 `apps\strategy_rs\src\engine_crypto.rs::load_maint_tiers`（fail-closed：
    cap 必须严格递增、0 ≤ rate < 1）——**本脚本产出的文件必须先通过那份契约的反向自检**。

为什么要有这个脚本（2026-10-16 扩覆盖）
--------------------------------------
上一版（`工作区\缺陷清算_20261015\_gen_mmr_tiers.py`）只覆盖 **9 个符号**，而加密回测池
（`crypto:ALL`）有 **193** 只 ⇒ 产物里 `maint_tiers.symbols_used=8`、
`costs.liq_fee_unmodeled_symbols_n=185`、`liq_fee_source=default_zero`
⇒ **生产侧所有加密收益数字里，强平相关都是未建模的**（强平价走简化表、强平费按 0 计）。
本脚本把它做成**正式资产**（需要第二次运行 ⇒ 进 `scripts\v2\落地\`），并把覆盖面拉到全池。

三个取数源（**全部公开、免鉴权**；本机实测见 `工作区\MMR扩覆盖_20261016\探源记录.md`）
---------------------------------------------------------------------------
1. **档位（主）**：OKX `/api/v5/public/position-tiers?instType=SWAP&tdMode=isolated&instFamily=<F>`
   —— 逐 family 99 档，含 `maxSz`（张）/`mmr`。**必须带 instFamily**（只给 instType 报 50015）。
   Binance 的 `/fapi/v1/leverageBracket` **需签名**（实测 401 `-2014 API-key format invalid`），
   www.bapi 的五个候选路径实测 404 ⇒ **Binance 原生逐符号档位没有公开通路**（本轮复查留痕）。
2. **档位（兜底）**：Bybit `/v5/market/risk-limit?category=linear&symbol=<S>` —— **免签名**，
   逐符号 30~35 档，`riskLimitValue` **直接就是 USDT 名义额**（不需要 ctVal/价格折算），
   且 `maintenanceMargin` + `mmDeduction` 与引擎的**累进式**逐档界等价（见 `tiers_from_bybit` 的
   对拍；实测 200 个符号最大相对误差 **2.9e-16**）。
   **为什么必须要这一级**：OKX 只有 489 个 live USDT 家族，本库 528 个符号里**只对得上 260 个**
   （`1000LUNC/CAKE/XMR/PAXG/VET/…` 这些 Binance 系标的 OKX 根本没上），而 Bybit linear 永续
   798 个里能再补 **212** 个 ⇒ 覆盖率 260 → 460（含既有 9 个沿用）。
3. **价格**（把 OKX 的"张"折成 USDT 名义额）：OKX `/api/v5/public/mark-price?instType=SWAP`
   —— **一次调用拿全 504 个 instId**（不是逐符号请求）。用 OKX 自己的价是为了和 OKX 的
   `ctVal`（每张多少个币）**同源**：
   `notional_cap(USDT) = maxSz(张) × ctVal(币/张) × markPx(USDT/币)`。
   🔴 上一版用**本库该符号**的 1d 收盘价：对 Binance 的 `1000PEPEUSDT`
   （价 ≈ 1000 × PEPE）会与 OKX 的 `ctVal=1e6 PEPE` 组合出**1000 倍偏差** ——
   本轮改用 OKX 本所价，从结构上消灭这类"单位乘数"错误（OKX 家族名无 `1000` 前缀，实测 0 个）。
   ⚠️ Bybit 轨**不需要**这一级（它的档界本来就是 USDT）。
4. **强平清算费**：Binance `/fapi/v1/exchangeInfo`（公开，实测 525/525 个 USDT 永续都带
   `liquidationFee`）⇒ **逐符号**取值，取代上一版手工维护的 12 币常量表。
   实测 12 个手抄值**逐个吻合**（BTC/ETH/XRP/BNB/ADA/LINK/LTC=1.25%、SOL/DOGE/AVAX/
   1000PEPE/SUI=1.50%）—— 换来的是覆盖面 12 → 全池。
   ⚠️ **`liquidationFee` 字段的"何时收、怎么收"未查证**（L2 线 §2.2 已登记存疑）；
   这里只用它的**值**，收取场景仍由引擎的强平判定决定。

判据（每条都能红，`--self-test` 有负例）
--------------------------------------
* **覆盖只增不减**：本轮符号集 ⊇ 上一版符号集；上一版已有的条目**逐位不变**（默认
  `--recompute-existing` 关闭）。少一个 ⇒ 判红（除非显式 `--allow-shrink`）。
* **取数失败 = 明确失败**：任何 family 取数失败 / 档位结构不合格 ⇒ **默认不写盘**、rc=1、
  逐条列出（`--allow-partial` 才落盘，且仍 rc=1 并把失败清单写进 `_meta`）。
  落盘永远是「上一版 ∪ 本轮成功项」⇒ 半份取数**不可能**削掉已有覆盖。
* **未覆盖必须点名**：`_meta.uncovered`（符号 → 原因）如实列出，产物里不静默。
* **落盘原子**：`.tmp` + `os.replace`；写盘后立刻按引擎契约反向自检。

口径边界（**别当成已建模**）
--------------------------
* **跨所近似**：档位来自 OKX、强平费来自 Binance、标的池来自 Binance —— 两所档位结构
  （首档率/档数/档界）不完全相同；本产物是"有官方档位结构"与"简化表"之间的中间档，
  不宣称"逐位等于 Binance"。
* **档界随价漂移**：原文的档界是"张"，折成 USDT 用的是**取数时刻**的价。
  长期不回刷会让档界与当期价脱节 ⇒ `_meta.tiers_fetch_date` 会告诉消费方它多旧。
* `cumulative_maintenance_amount` 恒 0：引擎按**累进式**解释（每档只对该档区间自顾自乘率），
  需要的是 `notional_cap` + `maintenance_rate` 两列；这一列只是契约占位。
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# ⚠️ 加密交易所取数**必须走代理**（直连 DNS 污染 + 超时）——与项目其他源相反。
# 真正的代理由 `_cryptosrc.resolve_proxy()` 显式注入（只认 ADATA_CRYPTO_PROXY）。
for _k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
    os.environ.pop(_k, None)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))          # scripts\v2
from lakedb import lake_attach                                          # noqa: E402
import _cryptosrc as CS                                                 # noqa: E402

CMD = "加密维持保证金档位"
# 本文件在 `scripts\v2\落地\`，仓库根 = parents[3]（parents[2] 是 scripts，写错会造出
# `scripts\报告\` 这种鬼目录 —— 2026-10-16 首跑就踩了一下，产物必须落在 `E:\A-data\报告\`）
REPO = Path(__file__).resolve().parents[3]                              # E:\A-data
OUT_DEFAULT = REPO / "报告" / "元数据" / "crypto" / "mmr_tiers.json"
CACHE_DEFAULT = REPO / "_state" / "mmr_tiers"
#: Binance 前端 bapi 的逐档杠杆/维持保证金缓存（2026-11-30，DEF-20261130-0x）：
#: 结构 = `{"data": {"brackets": [{"symbol":…, "riskBrackets":[{bracketNotionalCap,
#: bracketMaintenanceMarginRate, cumFastMaintenanceAmount, …}]}]}}`。
#: 这是**非官方 API 契约**（页面前端接口，字段可能变），已在
#: `.agents/docs/加密域数据源与完整性.md` §28.1 登记；缺失/解析失败 ⇒ 回退 OKX/Bybit。
BAPI_BRACKETS_DEFAULT = REPO / "_state" / "leverage_rules" / "brackets.json"
#: TTL 内二次跑的耗时上限（秒）。超了就判红：命中缓存还慢说明 TTL 没生效，
#: 而"每天重新拉 200 只 × ~1.5s"会把这步按死在步超时里（2026-11-19 b0d 实测 300.3s）。
CACHE_HIT_BUDGET_S = 30.0


def cache_hit_too_slow(fetched: int, hits: int, elapsed_s: float,
                       budget_s: float = CACHE_HIT_BUDGET_S) -> bool:
    """本轮算不算「TTL 内二次跑却超时」——纯函数，`--self-test` 直接驱动。

    只有**一次真取数都没做**（`fetched == 0`）、且确有缓存命中（`hits > 0`）才算；
    首轮（fetched > 0）本来就慢，不归这条管。
    """
    return fetched == 0 and hits > 0 and elapsed_s > budget_s


OKX = "https://www.okx.com"
BINANCE = "https://fapi.binance.com"
BYBIT = "https://api.bybit.com"
OKX_TIERS = OKX + "/api/v5/public/position-tiers"
OKX_INSTR = OKX + "/api/v5/public/instruments"
OKX_MARK = OKX + "/api/v5/public/mark-price"
BN_INFO_URL = BINANCE + "/fapi/v1/exchangeInfo"        # U 本位合约公开信息（带 liquidationFee）
BYBIT_INSTR = BYBIT + "/v5/market/instruments-info"
BYBIT_RISK = BYBIT + "/v5/market/risk-limit"

#: 末档补齐到的名义额：引擎对"超末档"是 fail-closed，补一个 **率 = 真实末档率** 的档
#: （不低估）免得大仓位撞 fail-closed。
CAP_CEILING = 1e12

#: 只收这种形态的符号（`crypto:ALL` 的装配口径同源：`[A-Z0-9]+USDT`）
SYM_RE = re.compile(r"^[A-Z0-9]{2,}USDT$")

# CLI 参数白名单（未知旗标 fail fast，不静默忽略 —— CLI 接口规范 §2）
_KNOWN_FLAGS = (
    "--json", "--help", "--self-test", "--verify", "--dry-run",
    "--refresh", "--offline", "--allow-partial", "--recompute-existing",
    "--symbols", "--symbols-file", "--out", "--cache-dir",
    "--max-age-days", "--budget", "--min-coverage", "--families", "--tier-sources",
    "--bapi-brackets",
)


# ---------------------------------------------------------------- 纯函数（自检覆盖）

def sym_to_family(symbol: str, fam_index: dict) -> str | None:
    """Binance 风格符号 → OKX instFamily（如 `BTCUSDT`→`BTC-USDT`、`1000PEPEUSDT`→`PEPE-USDT`）。

    规则（**只做名字映射，不做单位换算** —— 单位由 OKX 的 `ctVal` 自带）：
    ① 去掉尾部 `USDT` 得 base；
    ② base 直接在 OKX family 表里 ⇒ 用它；
    ③ base 带数字前缀（`1000`/`1000000`/`1M`）时，去掉前缀再查。
       ⚠️ 这一步**不是**在"乘 1000"：目标家族取它自己的 `ctVal` 与自己的 mark price，
       乘数关系已被这两者吸收（上一版用本库价 × OKX ctVal，正是这里差 1000 倍）。
    """
    if not symbol.endswith("USDT"):
        return None
    base = symbol[: -len("USDT")]
    if not base:
        return None
    if f"{base}-USDT" in fam_index:
        return f"{base}-USDT"
    m = re.match(r"^(?:1000000|1000|1M)(.+)$", base)
    if m and f"{m.group(1)}-USDT" in fam_index:
        return f"{m.group(1)}-USDT"
    return None


def _round_cap(x: float) -> float:
    """档界取整（确定性）：≥1 保留 2 位小数，<1 保留 6 位有效数字。

    低币价符号（如 1000SATS）的首档可能是 0.000x USDT —— 统一 `round(x,2)` 会把它**压成 0**
    （引擎侧 `notional_cap>0` 直接判非法）⇒ 这里对 <1 的值走有效数字。
    """
    if x >= 1.0:
        return round(x, 2)
    return float(f"{x:.6g}")


def tiers_from_okx(rows: list, ctval: float, ctmult: float, mark_px: float) -> tuple[list, str]:
    """OKX position-tiers 原始行 → 引擎档位表。返回 `(tiers, 失败原因)`（原因非空 = 该符号丢弃）。"""
    if not (ctval and ctval > 0):
        return [], "无 ctVal（拿不到每张面值 ⇒ 不猜）"
    if not (mark_px and mark_px > 0):
        return [], "无 mark price（拿不到折算价 ⇒ 不猜）"
    mult = ctmult if (ctmult and ctmult > 0) else 1.0
    out: list[dict] = []
    for row in sorted(rows, key=lambda r: int(r.get("tier") or 0)):
        try:
            max_sz = float(row["maxSz"])
            rate = float(row["mmr"])
        except Exception:                                       # noqa: BLE001
            continue
        if not (max_sz > 0) or not (0.0 <= rate < 1.0):
            continue
        cap = _round_cap(max_sz * ctval * mult * mark_px)
        if cap <= 0:
            continue
        if out and cap <= out[-1]["notional_cap"]:               # 引擎要求**严格递增**
            continue
        out.append({"notional_cap": cap, "maintenance_rate": round(rate, 8),
                    "cumulative_maintenance_amount": 0.0})
    if not out:
        return [], "OKX 档位行全被过滤（maxSz/mmr 不合格）"
    last_real = out[-1]["maintenance_rate"]
    if out[-1]["notional_cap"] < CAP_CEILING:
        out.append({"notional_cap": CAP_CEILING, "maintenance_rate": last_real,
                    "cumulative_maintenance_amount": 0.0})
    return out, ""


def last_real_rate(tiers: list) -> float:
    """最后一个**真实**档的率（末档可能是补出来的 `CAP_CEILING` 占位）。"""
    if len(tiers) >= 2 and tiers[-1]["notional_cap"] >= CAP_CEILING:
        return tiers[-2]["maintenance_rate"]
    return tiers[-1]["maintenance_rate"]


def liq_fee_of(fee, lo: float = 0.0, hi: float = 0.05) -> float | None:
    """强平费率取值（引擎只接受 (0,1)；本脚本另设业务上界 5%）。

    越界/缺失 ⇒ 返回 None ⇒ **不写该字段**（引擎侧把它记进 `costs.unmodeled`，
    不用"没实测的数"冒充已建模 —— 这条是上一版定下的口径，本轮保留）。
    """
    try:
        f = float(fee)
    except Exception:                                            # noqa: BLE001
        return None
    if not (lo < f < hi):
        return None
    return round(f, 8)


def merge_entries(new: dict, prev: dict, recompute_existing: bool) -> tuple[dict, list, list]:
    """把本轮新条目并进上一版。返回 `(合并结果, 逐位沿用清单, 消失清单)`。

    🔴 **覆盖只增不减**：上一版有、本轮没有的符号**保留**（消失清单只是为了报警，
    不是删除依据）—— 取数抖动**不许**静默削掉已建模的符号。
    """
    merged: dict = {}
    carried: list[str] = []
    for sym in sorted(set(new) | set(prev)):
        if sym in prev and (sym not in new or not recompute_existing):
            merged[sym] = prev[sym]                              # 逐位沿用（判据③）
            if sym in new:
                carried.append(sym)
            continue
        merged[sym] = new[sym]
    vanished = sorted(set(prev) - set(new))
    return merged, carried, vanished


def check_payload(payload: dict, prev: dict | None) -> list[str]:
    """按引擎 `load_maint_tiers` 的契约反向自检。返回问题清单（空 = 合格）。"""
    bad: list[str] = []
    syms = payload.get("symbols") or {}
    if not syms:
        bad.append("符号表为空")
    for sym, e in syms.items():
        tiers = (e or {}).get("tiers") or []
        if not tiers:
            bad.append(f"{sym} 无档位")
            continue
        caps = [t.get("notional_cap") for t in tiers]
        rates = [t.get("maintenance_rate") for t in tiers]
        if any(not isinstance(c, (int, float)) or c <= 0 for c in caps):
            bad.append(f"{sym} 存在非正 notional_cap")
            continue
        if any(caps[i] >= caps[i + 1] for i in range(len(caps) - 1)):
            bad.append(f"{sym} notional_cap 非严格递增（引擎会 bad_args）")
        if any(not isinstance(r, (int, float)) or not (0.0 <= r < 1.0) for r in rates):
            bad.append(f"{sym} maintenance_rate 越界 [0,1)")
        if caps[-1] < CAP_CEILING:
            bad.append(f"{sym} 末档未覆盖到 {CAP_CEILING:g}（大仓位会撞引擎 fail-closed）")
        lf = e.get("liq_fee_rate")
        if lf is not None and not (0.0 < lf < 0.05):
            bad.append(f"{sym} liq_fee_rate 越界 (0,5%)：{lf}")
        if not sym.endswith("USDT"):
            bad.append(f"{sym} 不是 USDT 符号")
    if prev is not None:
        gone = sorted(set(prev) - set(syms))
        if gone:
            bad.append(f"覆盖收缩（上一版有、本版没有）：{gone[:8]}{'…' if len(gone) > 8 else ''}")
    return bad


# ---------------------------------------------------------------- 取数（缓存 + 原始响应落盘）

class Cache:
    """原始响应缓存：`_state\\mmr_tiers\\<name>.json`（**源原样字节**，文件名即请求作用域）。

    设计判据：① 命不命中**可复现**（回刷只补缺的，不重取全部）；② 过期（默认 30 天）
    自动重取 —— 交易所改档位是低频事件，30 天足够新；③ `--offline` 只用缓存（不联网）。
    """

    def __init__(self, root: Path, max_age_days: float, refresh: bool, offline: bool,
                 http=None):
        self.root = Path(root)
        self.max_age = float(max_age_days)
        self.refresh = refresh
        self.offline = offline
        # 原始层（2026-10-18 接，`原始层接入` 清单最后一条）：`_cryptosrc.HttpClient` 早在
        # 2026-10-13 就把"源原样字节落盘"挂在**请求层**了（`raw_domain`/`raw_key`），
        # 本脚本只是没传 `raw_domain` ⇒ 一直没落。这里把 http 传进来，`get()` 里用
        # `CS._raw_scope(http, name)` 以**缓存项名**（okx-instruments-SWAP 等）作分组键。
        self.http = http
        self.hits = 0
        self.fetched = 0

    def _path(self, name: str) -> Path:
        return self.root / f"{name}.json"

    def age_days(self, name: str) -> float | None:
        p = self._path(name)
        if not p.exists():
            return None
        return (time.time() - p.stat().st_mtime) / 86400.0

    def get(self, name: str, fetch):
        """返回 `(data, status)`；status ∈ {cache, fresh}。取不到 ⇒ 抛 `CacheMiss`。"""
        age = self.age_days(name)
        usable = age is not None and age <= self.max_age and not self.refresh
        if usable:
            try:
                with io.open(self._path(name), encoding="utf-8") as f:
                    self.hits += 1
                    return json.load(f), "cache"
            except Exception as e:                               # noqa: BLE001
                print(f"  ⚠️ 缓存损坏（将重取）：{name}: {type(e).__name__}: {e}")
                age = None
        if self.offline:
            raise CacheMiss(f"--offline 但缓存缺失/过期/损坏：{self._path(name)}")
        if self.http is not None:                          # 原始层：以缓存项名作分组键
            with CS._raw_scope(self.http, name):
                data = fetch()
        else:
            data = fetch()
        self.fetched += 1
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self._path(name).with_suffix(".json.tmp")
        with io.open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, self._path(name))
        return data, "fresh"


class CacheMiss(RuntimeError):
    pass


def http_client(budget_s: float) -> "CS.HttpClient":
    # `raw_domain="crypto"` ⇒ 请求层自动把**源原样字节**落原始层（2026-10-18 补上；
    # 此前只有这一个加密脚本没传，其余如 加密日更 都传了）。
    return CS.HttpClient(budget_s=budget_s, retry=2, backoff=(1.0, 3.0, 6.0), pause=0.0,
                         raw_domain="crypto")


def okx_json(http, url: str, params: dict, label: str) -> dict:
    """OKX 响应 → `code == "0"` 才算成功（OKX 的 4xx/业务错都走 envelope）。"""
    j = http.get_json(url, params, label=label)
    if not isinstance(j, dict) or str(j.get("code")) != "0":
        raise CS.CryptoSourceError(f"{label}：OKX code={j.get('code') if isinstance(j, dict) else '?'} "
                                   f"msg={str(j.get('msg') if isinstance(j, dict) else j)[:120]}")
    return j


# ---------------------------------------------------------------- 主流程

def target_symbols(con, extra: list[str]) -> list[str]:
    """默认标的集 = 本库有 1d K 线的全部符号 ∪ 上一版产物里的符号 ∪ `--symbols`。"""
    rows = con.execute(
        "SELECT DISTINCT symbol FROM kline WHERE freq='1d'").fetchall()
    syms = {r[0] for r in rows if r[0] and SYM_RE.match(str(r[0]))}
    syms |= {s for s in extra if SYM_RE.match(s)}
    return sorted(syms)


def fetch_all(cache: Cache, syms: list[str], http, families_only: int | None,
              tier_sources: tuple = ("bapi", "okx", "bybit"),
              bapi_path: str | None = None) -> dict:
    """取数并组装本轮条目。返回 dict：`{new, uncovered, fetch_failed, structural, src_meta}`。

    `tier_sources` 顺序 = 优先级：**bapi（Binance live 逐档）→ okx → bybit**。
    bapi 只读本地缓存（`_state/leverage_rules/brackets.json`），不联网；缺失/解析失败 ⇒ 自动降级。
    """
    src_meta: dict = {}
    new: dict = {}
    uncovered: dict = {}
    fetch_failed: list = []
    structural: list = []

    # ── 第 0 遍：Binance bapi 逐档（live 本所；2026-11-30）─────────────────
    # 为什么放最前：OKX/Bybit 是**跨所近似**，档界/档数/费率都可能与本所不同；bapi 的
    # `bracketMaintenanceMarginRate` 是 Binance live 读数（前端接口，非官方 API 契约）。
    bapi_covered = 0
    if "bapi" in tier_sources and bapi_path and Path(bapi_path).is_file():
        p = Path(bapi_path)
        try:
            bj = json.loads(p.read_text(encoding="utf-8"))
            brows = {}
            _raw_rows = (bj.get("data") or {}).get("brackets") or []
            for row in _raw_rows:
                s = str(row.get("symbol") or "")
                if SYM_RE.match(s):
                    brows[s] = row.get("riskBrackets") or []
            for sym in syms:
                if sym not in brows:
                    continue
                tiers, why = tiers_from_bapi(brows[sym])
                if why:
                    structural.append(f"{sym}(bapi): {why}")
                    continue
                entry = {"tiers": tiers, "n_tiers": len(tiers),
                         "first_rate": tiers[0]["maintenance_rate"],
                         "last_real_rate": last_real_rate(tiers),
                         "source": "binance_bapi_leverage_brackets(local_cache)"}
                new[sym] = entry
                bapi_covered += 1
            src_meta["bapi"] = {
                "path": str(p), "mtime": datetime.fromtimestamp(p.stat().st_mtime).strftime(
                    "%Y-%m-%d %H:%M:%S"),
                # 🔴 DEF-20261130-08 复核（2026-11-30）：这两个数**不是一回事**，别混读 ——
                #   `n_entries` = 缓存里的**全部**条目（含 USDC/BUSD 计价与 `XXXUSDT_YYMMDD` 交割合约）；
                #   `n_symbols` = 经 `SYM_RE`（`^[A-Z0-9]{2,}USDT$`）过滤后的 USDT 永续符号数，
                #   也是本表实际可能覆盖的面。实测同日缓存：1094 条 / 1094 唯一 / 912 个 USDT 永续。
                #   此前只写 `n_symbols` 且无标注 ⇒ 读者把 912 当成"缓存符号数"（本单 §1 就写错过）。
                "n_entries": len(_raw_rows),
                "n_symbols": len(brows),
                "symbol_filter": SYM_RE.pattern,
                "covered": bapi_covered,
                "contract": "非官方 API 契约（Binance 前端 bapi 缓存）；字段变更见 "
                            ".agents/docs/加密域数据源与完整性.md §28.1"}
        except Exception as e:                                   # noqa: BLE001
            structural.append(f"bapi: {type(e).__name__}: {str(e)[:160]}")
            src_meta["bapi"] = {"path": str(p), "error": f"{type(e).__name__}: {str(e)[:160]}"}
    else:
        src_meta["bapi"] = {"enabled": False,
                            "why": "不在 --tier-sources 或缓存文件不存在"}

    instr, st = cache.get("okx-instruments-SWAP",
                          lambda: okx_json(http, OKX_INSTR, {"instType": "SWAP"},
                                           "okx instruments"))
    src_meta["instruments"] = {"url": f"{OKX_INSTR}?instType=SWAP", "cache": st}
    fam_index: dict = {}
    for r in (instr.get("data") or []):
        if r.get("state") != "live" or r.get("settleCcy") != "USDT":
            continue
        fam = r.get("instFamily")
        if fam:
            fam_index[fam] = {"instId": r.get("instId"), "ctVal": r.get("ctVal"),
                              "ctMult": r.get("ctMult"), "ctValCcy": r.get("ctValCcy")}
    if not fam_index:
        raise CS.CryptoSourceError("OKX instruments 里没有任何 USDT 永续家族 —— 拒绝继续")

    mark, st = cache.get("okx-mark-price-SWAP",
                         lambda: okx_json(http, OKX_MARK, {"instType": "SWAP"}, "okx mark-price"))
    src_meta["mark_price"] = {"url": f"{OKX_MARK}?instType=SWAP", "cache": st}
    px_by_fam: dict = {}
    for r in (mark.get("data") or []):
        iid = str(r.get("instId") or "")
        if iid.endswith("-SWAP"):
            try:
                px_by_fam[iid[: -len("-SWAP")]] = float(r.get("markPx"))
            except Exception:                                    # noqa: BLE001
                pass
    if not px_by_fam:
        raise CS.CryptoSourceError("OKX mark-price 为空 —— 拒绝继续")

    info, st = cache.get("binance-exchangeInfo",
                         lambda: binance_json(http, BN_INFO_URL, "binance exchangeInfo"))
    src_meta["liq_fee"] = {"url": BN_INFO_URL + " → symbols[].liquidationFee", "cache": st}
    fee_by_sym: dict = {}
    for r in (info.get("symbols") or []):
        f = liq_fee_of(r.get("liquidationFee"))
        if f is not None:
            fee_by_sym[str(r.get("symbol"))] = f
    # bapi 条目在强平费取数之前就建好了 ⇒ 这里统一补（OKX/Bybit 条目各自已补，幂等）
    for _sym, _e in new.items():
        if "liq_fee_rate" not in _e:
            _lf = fee_by_sym.get(_sym)
            if _lf is not None:
                _e["liq_fee_rate"] = _lf

    fams: dict = {}
    for sym in syms:
        if sym in new:                       # bapi 已覆盖 ⇒ 不再走 OKX 档位（避免跨所覆盖 live）
            continue
        fam = sym_to_family(sym, fam_index)
        if fam:
            fams.setdefault(fam, []).append(sym)

    fam_list = sorted(fams)
    if families_only:
        fam_list = fam_list[:families_only]
        for fam in sorted(fams)[families_only:]:
            for s in fams[fam]:
                uncovered[s] = "未取（--families 冒烟限制；正式跑不加该旗标）"
    for i, fam in enumerate(fam_list, 1):
        try:
            rows, st = cache.get(f"okx-tiers-{fam}",
                                 lambda f=fam: okx_json(
                                     http, OKX_TIERS,
                                     {"instType": "SWAP", "tdMode": "isolated", "instFamily": f},
                                     f"okx tiers {f}"))
        except Exception as e:                                   # noqa: BLE001
            fetch_failed.append(f"{fam}: {type(e).__name__}: {str(e)[:140]}")
            for s in fams[fam]:
                uncovered[s] = f"档位取数失败（{type(e).__name__}）"
            continue
        data = rows.get("data") or []
        e = fam_index[fam]
        for sym in fams[fam]:
            tiers, why = tiers_from_okx(data, _f(e.get("ctVal")), _f(e.get("ctMult")),
                                        px_by_fam.get(fam))
            if why:
                structural.append(f"{sym}({fam}): {why}")
                uncovered[sym] = why
                continue
            entry = {"tiers": tiers, "n_tiers": len(tiers),
                     "first_rate": tiers[0]["maintenance_rate"],
                     "last_real_rate": last_real_rate(tiers),
                     "source": f"okx_public_position_tiers({'cache' if st == 'cache' else 'fetch'})"}
            lf = fee_by_sym.get(sym)
            if lf is not None:
                entry["liq_fee_rate"] = lf
            new[sym] = entry
        if i % 25 == 0:
            print(f"  …OKX 档位进度 {i}/{len(fam_list)}（{fam}）", flush=True)
    src_meta["okx"] = {"n_families": len(fam_list), "n_families_requested": len(fams),
                       "covered": sum(1 for v in new.values()
                                      if str(v.get("source", "")).startswith("okx"))}

    # ── 第二遍：OKX 没有的符号 → Bybit 公开 risk-limit（免签名）兜底 ────────────
    # 为什么需要它：OKX live USDT 家族 489 个，本库 528 个符号里只对得上 260 ——
    # 剩下 268 个（Binance 独有/新上市，如 1000LUNC/CAKE/XMR/PAXG/VET）在 OKX 上**根本不存在**，
    # 而 Bybit 的 linear 永续 798 个里能再补 **212** 个（实测）。多覆盖一个符号，
    # 强平价就少一个"走简化表"的。
    bybit_checked = 0
    bybit_mismatch = 0
    bybit_max_rel = 0.0
    rest: list = []
    if "bybit" in tier_sources:
        rest = [s for s in syms if s not in new and s not in uncovered]
        if rest:
            binstr, st = cache.get("bybit-instruments-linear",
                                   lambda: bybit_json(http, BYBIT_INSTR,
                                                      {"category": "linear", "limit": 1000},
                                                      "bybit instruments"))
            src_meta["bybit_instruments"] = {"url": f"{BYBIT_INSTR}?category=linear&limit=1000",
                                             "cache": st, "n_symbols": len(bybit_index(binstr))}
            bidx = bybit_index(binstr)
            rest2 = [s for s in rest if s in bidx]
            for s in rest:
                if s not in bidx:
                    uncovered[s] = ("OKX 与 Bybit 都没有对应 USDT 永续（Binance 独有/已下架/"
                                    "指数合约/新上市）")
            for i, sym in enumerate(rest2, 1):
                try:
                    rows, st = cache.get(f"bybit-risk-limit-{sym}",
                                         lambda x=sym: bybit_json(
                                             http, BYBIT_RISK,
                                             {"category": "linear", "symbol": x},
                                             f"bybit risk-limit {x}"))
                except Exception as e:                           # noqa: BLE001
                    fetch_failed.append(f"bybit {sym}: {type(e).__name__}: {str(e)[:140]}")
                    uncovered[sym] = f"Bybit 取数失败（{type(e).__name__}）"
                    continue
                tiers, why, rel = tiers_from_bybit((rows.get("result") or {}).get("list") or [])
                bybit_checked += 1
                bybit_max_rel = max(bybit_max_rel, rel)
                if why:
                    if "对不上" in why:
                        bybit_mismatch += 1
                    structural.append(f"{sym}(bybit): {why}")
                    uncovered[sym] = why
                    continue
                entry = {"tiers": tiers, "n_tiers": len(tiers),
                         "first_rate": tiers[0]["maintenance_rate"],
                         "last_real_rate": last_real_rate(tiers),
                         "source": f"bybit_public_risk_limit({'cache' if st == 'cache' else 'fetch'})"}
                lf = fee_by_sym.get(sym)
                if lf is not None:
                    entry["liq_fee_rate"] = lf
                new[sym] = entry
                if i % 25 == 0:
                    print(f"  …Bybit 档位进度 {i}/{len(rest2)}（{sym}）", flush=True)
        src_meta["bybit"] = {"n_requested": len(rest), "n_checked": bybit_checked,
                             "n_covered": sum(
                                 1 for v in new.values()
                                 if str(v.get("source", "")).startswith("bybit")),
                             "n_deduction_mismatch": bybit_mismatch,
                             "max_rel_deduction_err": bybit_max_rel}
    return {"new": new, "uncovered": uncovered, "fetch_failed": fetch_failed,
            "structural": structural, "src_meta": src_meta, "fams": fams}


def binance_json(http, url: str, label: str) -> dict:
    j = http.get_json(url, None, label=label)
    if not isinstance(j, dict):
        raise CS.CryptoSourceError(f"{label}：响应不是对象")
    return j


def _f(v) -> float | None:
    try:
        return float(v)
    except Exception:                                            # noqa: BLE001
        return None


# ---------------------------------------------------------------- Bybit 兜底源（OKX 没有的符号）

def bybit_json(http, url: str, params: dict | None, label: str) -> dict:
    """Bybit 响应 → `retCode == 0` 才算成功（Bybit 也走 envelope）。

    ⚠️ `retCode` 是**整数 0**，不能写 `j.get("retCode") or -1` —— `0 or -1` 得 -1，
    会把成功当失败（本脚本首跑就踩了这一下）。
    """
    j = http.get_json(url, params, label=label)
    rc = j.get("retCode") if isinstance(j, dict) else None
    if rc is None or int(rc) != 0:
        raise CS.CryptoSourceError(
            f"{label}：Bybit retCode={rc} "
            f"msg={str(j.get('retMsg') if isinstance(j, dict) else j)[:120]}")
    return j


def bybit_index(instr: dict) -> dict:
    """Bybit linear instruments → `{SYMBOL: row}`（只留 USDT 永续且 Trading）。"""
    out: dict = {}
    for r in ((instr.get("result") or {}).get("list") or []):
        if (r.get("contractType") == "LinearPerpetual" and r.get("quoteCoin") == "USDT"
                and r.get("status") == "Trading" and r.get("symbol")):
            out[str(r["symbol"])] = r
    return out


def tiers_from_bybit(rows: list, rel_tol: float = 1e-3) -> tuple[list, str, float]:
    """Bybit `risk-limit` 行 → 引擎档位表；返回 `(tiers, 失败原因, 档界最大相对误差)`。

    🔴 **口径等价性（本函数的核心判据）**：Bybit 公开的公式是
    `MM(名义) = 名义 × 该档率 − mmDeduction`（阶梯 + 扣减），而本引擎的逐符号轨跑的是
    **累进式**（每档只对该档区间乘自己的率）。两者**等价**当且仅当 Bybit 的 `mmDeduction`
    正好等于"累进式在档界处的积分"。这里**逐个档界对拍**：
        prog = Σ_{k≤j} rate_k × (cap_k − cap_{k−1}) ； ded = rate_j × cap_j − mmDeduction_j
    相对误差超过 `rel_tol` ⇒ **该符号判不合格**（宁可不建模，也不喂一套没对上的口径）。
    不变量（2026-10-16 本机实测）：`1000LUNCUSDT` 第 2 档 prog=1125 = ded=1250−125 ✓；
    `BTCUSDT` 第 2 档 prog=990 = ded=1500−510 ✓ —— 见 `--self-test` 第 ⑨ 组。
    单位：Bybit 的 `riskLimitValue` **直接就是 USDT 名义额**（不需要 ctVal/价格折算）。
    """
    tiers: list = []
    max_rel = 0.0
    for row in rows:
        cap = _f(row.get("riskLimitValue"))
        rate = _f(row.get("maintenanceMargin"))
        if cap is None or rate is None:
            continue
        if not (cap > 0) or not (0.0 <= rate < 1.0):
            continue
        if tiers and cap <= tiers[-1]["notional_cap"]:
            continue
        ded = _f(row.get("mmDeduction")) or 0.0
        # 累进式在档界处的积分（用**已接受**的档位算，与引擎口径一致）
        prog = _progressive_mm(tiers, cap, rate)
        ded_mm = rate * cap - ded
        rel = abs(prog - ded_mm) / max(abs(prog), 1e-9)
        max_rel = max(max_rel, rel)
        if rel > rel_tol:
            return [], (f"Bybit 档位与原表 mmDeduction 对不上（第 {row.get('id')} 档："
                        f"累进 {prog:.6g} vs 扣减式 {ded_mm:.6g}，相对差 {rel:.2e}）"), max_rel
        tiers.append({"notional_cap": round(cap, 2), "maintenance_rate": round(rate, 8),
                      "cumulative_maintenance_amount": 0.0})
    if not tiers:
        return [], "Bybit 档位行全被过滤", max_rel
    last_real = tiers[-1]["maintenance_rate"]
    if tiers[-1]["notional_cap"] < CAP_CEILING:
        tiers.append({"notional_cap": CAP_CEILING, "maintenance_rate": last_real,
                      "cumulative_maintenance_amount": 0.0})
    return tiers, "", max_rel


def tiers_from_bapi(rows: list) -> tuple[list, str]:
    """Binance bapi `riskBrackets` → 引擎档位表（**逐档 live 本所 mmr**）。返回 `(tiers, 失败原因)`。

    bapi 直接给 USDT 名义额档界（无需 ctVal/价格折算），每档带
    `bracketMaintenanceMarginRate`（live）与 `cumFastMaintenanceAmount`。
    引擎契约（`load_maint_tiers`）：cap 严格递增、0 ≤ rate < 1、末档覆盖到 1e12。
    ⚠️ 只吃**连续档**：首档 floor 必须是 0、后续 floor 必须等于上一档 cap（不连续 ⇒ 拒，
    否则 0~cap1 段会被套上错误费率）。
    """
    out: list[dict] = []
    prev_raw = 0.0
    for row in sorted(rows or [], key=lambda r: int(r.get("bracketSeq") or 0)):
        try:
            floor = float(row.get("bracketNotionalFloor") or 0.0)
            cap = float(row["bracketNotionalCap"])
            rate = float(row["bracketMaintenanceMarginRate"])
        except Exception:                                       # noqa: BLE001
            continue
        if not (cap > 0) or not (0.0 <= rate < 1.0):
            continue
        rounded = _round_cap(cap)
        if rounded <= 0:
            continue
        if out and rounded <= out[-1]["notional_cap"]:
            continue
        if abs(floor - prev_raw) > max(1e-9, abs(prev_raw) * 1e-6):
            return [], (f"档位不连续：第 {row.get('bracketSeq')} 档 floor={floor:g} "
                        f"≠ 上档 cap={prev_raw:g}（引擎按连续区间积分）")
        try:
            cum = float(row.get("cumFastMaintenanceAmount") or 0.0)
        except Exception:                                       # noqa: BLE001
            cum = 0.0
        out.append({"notional_cap": rounded, "maintenance_rate": round(rate, 8),
                    "cumulative_maintenance_amount": round(cum, 8)})
        prev_raw = cap
    if not out:
        return [], "bapi 档位行全被过滤（cap/rate 不合格）"
    last_real = out[-1]["maintenance_rate"]
    if out[-1]["notional_cap"] < CAP_CEILING:
        out.append({"notional_cap": CAP_CEILING, "maintenance_rate": last_real,
                    "cumulative_maintenance_amount": 0.0})
    return out, ""


def _progressive_mm(tiers: list, cap: float, rate: float) -> float:
    """累进式 MM：已接受档位逐段积分 + 本档 `(cap − 上档界) × rate`。"""
    total = 0.0
    prev = 0.0
    for t in tiers:
        total += t["maintenance_rate"] * (t["notional_cap"] - prev)
        prev = t["notional_cap"]
    return total + rate * (cap - prev)


def build_payload(merged: dict, carried: list, vanished: list,
                  res: dict, syms: list) -> dict:
    n_fee = sum(1 for v in merged.values() if "liq_fee_rate" in v)
    return {
        "_meta": {
            "generated_by": "scripts\\v2\\落地\\加密维持保证金档位.py",
            "generated_at": datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%dT%H:%M:%S%z"),
            "purpose": "引擎 --maint-tiers 输入：逐符号维持保证金档位（累进式）+ 逐符号强平清算费",
            "defects": ["D-MMR", "D-LIQFEE"],
            "sources": res["src_meta"],
            "unit": "notional_cap = USDT 名义额（取数时刻价折算）；maintenance_rate/liq_fee_rate = 小数",
            "tier_semantics": "progressive（累进）—— 每档只对该档区间乘自己的率",
            "venue_caveat": ("档位**优先**取自 Binance 前端 bapi 逐档（live 本所；"
                             "非官方 API 契约，缓存 `_state\\leverage_rules\\brackets.json`，"
                             "字段变更见 加密域数据源与完整性.md §28.1）；bapi 缺失/解析失败的符号"
                             "回退 OKX 公开 position-tiers，再回退 Bybit risk-limit ⇒ **跨所近似**，"
                             "两所档界/档数不完全相同。强平费取自 Binance 本所 "
                             "/fapi/v1/exchangeInfo 的 liquidationFee"),
            "liq_fee_source": "binance_fapi_exchangeInfo.liquidationFee（逐符号）",
            "price_source": ("bapi 档界直接是 USDT 名义额（无需 mark price）；"
                             "OKX 兜底符号用 okx_public_mark_price 折算"),
            "target_symbols_n": len(syms),
            "n_symbols": len(merged),
            "n_with_liq_fee": n_fee,
            "n_carried_over": len(carried),
            "carried_over": sorted(carried),
            "vanished_but_kept": sorted(vanished),
            "uncovered": dict(sorted(res["uncovered"].items())),
            "fetch_failed": res["fetch_failed"],
            "structural_errors": res["structural"],
        },
        "symbols": {k: merged[k] for k in sorted(merged)},
    }


def emit_json(ok: bool, summary: dict, code: str = "", msg: str = "") -> None:
    """envelope schema=1（stdout，CLI 接口规范）。"""
    print(json.dumps({"schema": 1, "command": CMD, "ok": bool(ok),
                      **({"code": code} if code else {}),
                      **({"msg": msg} if msg else {}),
                      "data": summary}, ensure_ascii=False))


def main(argv: list) -> int:
    ap = argparse.ArgumentParser(prog=CMD, add_help=False)
    ap.add_argument("--symbols", default="")
    ap.add_argument("--symbols-file", default="")
    ap.add_argument("--out", default=str(OUT_DEFAULT))
    ap.add_argument("--cache-dir", default=str(CACHE_DEFAULT))
    ap.add_argument("--max-age-days", type=float, default=30.0)
    ap.add_argument("--budget", type=float, default=3600.0)
    ap.add_argument("--min-coverage", type=int, default=0)
    ap.add_argument("--families", type=int, default=0, help="只取前 N 个 OKX 家族（冒烟用；0=全部）")
    ap.add_argument("--tier-sources", default="bapi,okx,bybit",
                    help="档位来源顺序（缺省 bapi,okx,bybit：Binance live bapi 优先、OKX/Bybit 兜底）")
    ap.add_argument("--bapi-brackets", default=str(BAPI_BRACKETS_DEFAULT),
                    help="Binance 前端 bapi 逐档缓存（JSON；默认 _state\\leverage_rules\\brackets.json）")
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--allow-partial", action="store_true")
    ap.add_argument("--recompute-existing", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    out = Path(a.out)
    prev: dict = {}
    prev_syms: dict = {}
    if out.exists():
        try:
            with io.open(out, encoding="utf-8") as f:
                prev = json.load(f)
            prev_syms = prev.get("symbols") or {}
        except Exception as e:                                   # noqa: BLE001
            print(f"❌ 既有产物读不出（{type(e).__name__}: {e}）—— 拒绝覆盖：{out}")
            return 1

    if a.verify:
        bad = check_payload(prev, None)
        print(f"{'✓' if not bad else '❌'} --verify {out}：{len(prev_syms)} 符号 / "
              f"{sum(1 for v in prev_syms.values() if 'liq_fee_rate' in v)} 带强平费")
        for b in bad[:12]:
            print("   ·", b)
        return 0 if not bad else 1

    extra: list[str] = []
    if a.symbols:
        extra += [s.strip().upper() for s in a.symbols.split(",") if s.strip()]
    if a.symbols_file:
        with io.open(a.symbols_file, encoding="utf-8") as f:
            txt = f.read()
        try:
            j = json.loads(txt)
            extra += [str(s).upper() for s in (j if isinstance(j, list) else j.get("symbols", []))]
        except Exception:                                        # noqa: BLE001
            extra += [s.strip().upper() for s in txt.replace(",", "\n").split("\n") if s.strip()]

    import duckdb                                                         # noqa: E402
    con = duckdb.connect()
    con.execute("SET threads=2; SET memory_limit='2GB'")
    lake_attach(con, "crypto", ro=True, use=True)
    syms = target_symbols(con, extra + list(prev_syms))
    print(f"标的集：{len(syms)} 个（本库 1d 有数据 ∪ 上一版产物 ∪ --symbols）")
    if not syms:
        print("❌ 标的集为空 —— 拒绝写出空文件")
        return 1

    http = http_client(a.budget)
    cache = Cache(Path(a.cache_dir), a.max_age_days, a.refresh, a.offline, http=http)
    t0 = time.time()
    try:
        res = fetch_all(cache, syms, http, a.families or None,
                        tuple(s.strip() for s in a.tier_sources.split(",") if s.strip()),
                        bapi_path=a.bapi_brackets)
    except Exception as e:                                   # noqa: BLE001
        # 全局源（instruments / mark-price / exchangeInfo / bybit instruments）拿不到 ⇒
        # **明确失败、不写盘**（判据④）：宁可产物旧，也不落半份或空文件。
        print(f"❌ 全局取数失败，未写盘：{type(e).__name__}: {str(e)[:200]}")
        if a.json:
            emit_json(False, {"n_symbols": 0, "out": str(out)},
                      code="source_unavailable", msg=f"{type(e).__name__}: {str(e)[:160]}")
        return 1
    dt = time.time() - t0

    merged, carried, vanished = merge_entries(res["new"], prev_syms, a.recompute_existing)
    payload = build_payload(merged, carried, vanished, res, syms)

    # ── 判据（口径写死在这里，别在别处再判一遍）─────────────────────────────
    # ① 取数失败（网络/HTTP/业务错）⇒ **默认不写盘**（"不许写半份文件"）；
    #    半份取数**不可能**削掉已有覆盖 —— 落盘永远是「上一版 ∪ 本轮成功项」。
    # ② 结构不合格 / 无对应家族 ⇒ 是**覆盖事实**（未覆盖必须点名），不是取数失败；
    #    逐个列进 `_meta.uncovered`，产物照常写（否则一个冷门符号就能让全表停更）。
    # ③ 覆盖收缩在结构上不可能（merge 保留旧条目）——仍按契约反向自检，真出现即拒写。
    problems = check_payload(payload, prev_syms)
    hard = bool(problems) or bool(res["fetch_failed"])
    if len(merged) < a.min_coverage:
        problems.append(f"覆盖 {len(merged)} < --min-coverage {a.min_coverage}")
        hard = True

    print(f"\n本轮：新算 {len(res['new'])}｜沿用上一版 {len(carried)}｜合并后 {len(merged)}｜"
          f"带强平费 {sum(1 for v in merged.values() if 'liq_fee_rate' in v)}｜"
          f"未覆盖 {len(res['uncovered'])}｜取数失败 {len(res['fetch_failed'])}｜"
          f"结构不合格 {len(res['structural'])}｜耗时 {dt:.0f}s（缓存命中 {cache.hits} / 取数 {cache.fetched}）")
    for b in problems[:12]:
        print("  ❌", b)
    for f in res["fetch_failed"][:8]:
        print("  ❌ 取数失败:", f)
    for s in res["structural"][:8]:
        print("  ⚠️ 结构不合格（该符号未建模，已在产物 _meta.uncovered 点名）:", s)

    summary = {"n_symbols": len(merged), "n_new": len(res["new"]), "n_carried": len(carried),
               "n_with_liq_fee": payload["_meta"]["n_with_liq_fee"],
               "n_uncovered": len(res["uncovered"]), "n_fetch_failed": len(res["fetch_failed"]),
               "n_structural": len(res["structural"]), "out": str(out),
               "cache_hits": cache.hits, "fetched": cache.fetched, "elapsed_s": round(dt, 1)}

    # 🔴 判据（DEF-20261118-14）：**TTL 内二次跑必须快** —— 否则每天白付一次"首轮 200 只 × ~1.5s"。
    #    2026-11-19 b0d 首跑 300.3s 被步超时（当时 180s）砍掉，就是因为首轮成本按天重复付。
    #    口径：本轮 **一次真取数都没做**（`fetched == 0` 且 `hits > 0`）才算"TTL 内二次跑"；
    #    此时耗时仍超 `CACHE_HIT_BUDGET_S` ⇒ 判红（rc=1），且**干跑也照样判**（不然发现不了）。
    if cache_hit_too_slow(cache.fetched, cache.hits, dt):
        print(f"❌ TTL 内二次跑仍用了 {dt:.1f}s（> {CACHE_HIT_BUDGET_S:.0f}s）："
              f"缓存命中 {cache.hits} 次、真取数 {cache.fetched} 次 —— "
              f"命中缓存却还这么慢，说明 TTL/缓存形同虚设（要么 --refresh、要么缓存没被用上）")
        if a.json:
            emit_json(False, summary, code="cache_hit_too_slow",
                      msg=f"TTL 内二次跑 {dt:.1f}s > {CACHE_HIT_BUDGET_S:.0f}s")
        return 1

    if a.dry_run:
        print("（--dry-run：不写盘）")
        if a.json:
            emit_json(not hard, summary)
        return 0 if not hard else 1

    if res["fetch_failed"] and not a.allow_partial:
        print("❌ 有家族取数失败 ⇒ **默认不写盘**（宁可产物旧，也不落半份；"
              "加 --allow-partial 才落盘，且仍 rc=1 并把失败清单写进 _meta）")
        if a.json:
            emit_json(False, summary, code="fetch_failed",
                      msg=f"{len(res['fetch_failed'])} 个家族取数失败")
        return 1
    if problems:
        print("❌ 自检不过 ⇒ 不写盘")
        if a.json:
            emit_json(False, summary, code="self_check_failed")
        return 1

    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".json.tmp")
    with io.open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, out)
    print(f"写出：{out}（{out.stat().st_size / 1024:.0f} KB）")

    bad_after = check_payload(json.load(io.open(out, encoding="utf-8")), prev_syms)
    if bad_after:
        print("❌ 写盘后自检不过：")
        for b in bad_after[:12]:
            print("   ·", b)
        if a.json:
            emit_json(False, summary, code="post_check_failed")
        return 1
    print("✓ 写盘后自检通过（严格递增 / 率域 [0,1) / 末档覆盖 1e12 / 覆盖不收缩）")
    if a.json:
        emit_json(not hard, summary, code=("partial" if hard else ""),
                  msg=("有失败但已落盘（--allow-partial）" if hard else ""))
    return 0 if not hard else 1


# ---------------------------------------------------------------- 自检（不联网、不连库）

def self_test() -> int:
    """判据自证：每条都对应一类真实畸形，**打回即 rc=1**（落地回归 CRYPTO-05 会跑它）。"""
    n = 0
    fails: list[str] = []

    def ck(label: str, cond: bool) -> None:
        nonlocal n
        n += 1
        if not cond:
            fails.append(label)

    # ① 家族映射：带乘数前缀 / 精确匹配 / 不存在
    idx = {"BTC-USDT": {}, "PEPE-USDT": {}, "SHIB-USDT": {}, "BABYDOGE-USDT": {}}
    ck("① BTCUSDT→BTC-USDT", sym_to_family("BTCUSDT", idx) == "BTC-USDT")
    ck("① 1000PEPEUSDT→PEPE-USDT", sym_to_family("1000PEPEUSDT", idx) == "PEPE-USDT")
    ck("① 1000000BABYDOGEUSDT→BABYDOGE-USDT",
       sym_to_family("1000000BABYDOGEUSDT", idx) == "BABYDOGE-USDT")
    ck("① 1MBABYDOGEUSDT→BABYDOGE-USDT", sym_to_family("1MBABYDOGEUSDT", idx) == "BABYDOGE-USDT")
    ck("① 未知符号→None", sym_to_family("FOOUSDT", idx) is None)
    ck("① 非 USDT→None", sym_to_family("BTCUSDC", idx) is None)

    # ⑨ TTL 内二次跑判据（DEF-20261118-14）：命中缓存却慢 ⇒ 必须判红
    ck("⑨ 首轮慢（有真取数）不算红", cache_hit_too_slow(fetched=200, hits=0, elapsed_s=300.0) is False)
    ck("⑨ TTL 命中且 <30s ⇒ 不算红", cache_hit_too_slow(fetched=0, hits=200, elapsed_s=12.0) is False)
    ck("⑨ TTL 命中但 45s>30s ⇒ 判红", cache_hit_too_slow(fetched=0, hits=200, elapsed_s=45.0) is True)
    ck("⑨ 没有任何缓存命中（也没取数）不算红",
       cache_hit_too_slow(fetched=0, hits=0, elapsed_s=99.0) is False)

    # ② 档位换算：notional = maxSz × ctVal × ctMult × px；末档补到 1e12
    rows = [{"tier": "1", "maxSz": "1000", "mmr": "0.004"},
            {"tier": "2", "maxSz": "5000", "mmr": "0.005"}]
    t, why = tiers_from_okx(rows, ctval=0.01, ctmult=1.0, mark_px=100000.0)
    ck("② 无失败原因", why == "")
    ck("② 首档 = 1000×0.01×100000 = 1e6", t[0]["notional_cap"] == 1_000_000.0)
    ck("② 次档 = 5e6", t[1]["notional_cap"] == 5_000_000.0)
    ck("② 末档补齐 1e12 且率取真实末档", t[-1]["notional_cap"] == CAP_CEILING
       and t[-1]["maintenance_rate"] == 0.005)

    # ③ 低币价符号：首档 <1 USDT 不许被 round(...,2) 压成 0
    t3, why3 = tiers_from_okx([{"tier": "1", "maxSz": "100", "mmr": "0.02"}],
                              ctval=1e-8, ctmult=1.0, mark_px=1.1e-5)
    ck("③ 小档界保留有效数字（>0）", why3 == "" and t3[0]["notional_cap"] > 0)

    # ④ 不猜：无 ctVal / 无价 / 行全废 ⇒ 明确失败原因
    ck("④ 无 ctVal 即拒", tiers_from_okx(rows, None, 1.0, 100.0)[1] != "")
    ck("④ 无价即拒", tiers_from_okx(rows, 0.01, 1.0, 0.0)[1] != "")
    ck("④ 行全废即拒", tiers_from_okx([{"tier": "1", "maxSz": "0", "mmr": "0.004"}],
                                     0.01, 1.0, 100.0)[1] != "")

    # ⑤ 强平费率边界：只接受 (0,5%)
    ck("⑤ 0.0125 收", liq_fee_of("0.012500") == 0.0125)
    ck("⑤ 0 拒（不冒充已建模）", liq_fee_of(0) is None)
    ck("⑤ 缺字段拒", liq_fee_of(None) is None)
    ck("⑤ 越界 0.08 拒", liq_fee_of(0.08) is None)

    # ⑥ 合并：默认沿用上一版条目**逐位不变**；收缩报警但不删
    prev = {"BTCUSDT": {"tiers": [{"notional_cap": 1.0, "maintenance_rate": 0.004,
                                   "cumulative_maintenance_amount": 0.0}], "n_tiers": 1,
                        "source": "old"},
            "SOLUSDT": {"tiers": [{"notional_cap": 2.0, "maintenance_rate": 0.005,
                                   "cumulative_maintenance_amount": 0.0}], "n_tiers": 1,
                        "source": "old"}}
    new = {"BTCUSDT": {"tiers": [{"notional_cap": 9.0, "maintenance_rate": 0.9,
                                  "cumulative_maintenance_amount": 0.0}], "n_tiers": 1,
                       "source": "new"},
           "NEWUSDT": {"tiers": [{"notional_cap": 3.0, "maintenance_rate": 0.01,
                                  "cumulative_maintenance_amount": 0.0}], "n_tiers": 1,
                       "source": "new"}}
    m, carried, vanished = merge_entries(new, prev, recompute_existing=False)
    ck("⑥ 既有条目逐位沿用（不被重算覆盖）",
       m["BTCUSDT"] == prev["BTCUSDT"] and m["BTCUSDT"].get("source") == "old")
    ck("⑥ 沿用清单点名", carried == ["BTCUSDT"])
    ck("⑥ 缺失的老符号仍保留（覆盖不收缩）", "SOLUSDT" in m)
    ck("⑥ 消失清单如实报出", vanished == ["SOLUSDT"])
    m2, _, _ = merge_entries(new, prev, recompute_existing=True)
    ck("⑥ --recompute-existing 才允许重算", m2["BTCUSDT"] == new["BTCUSDT"])

    # ⑦ 契约自检（能红）——好产物过、坏产物逐条判红
    good = {"symbols": {"BTCUSDT": {"tiers": [
        {"notional_cap": 1e6, "maintenance_rate": 0.004, "cumulative_maintenance_amount": 0.0},
        {"notional_cap": CAP_CEILING, "maintenance_rate": 0.5,
         "cumulative_maintenance_amount": 0.0}], "liq_fee_rate": 0.0125}}}
    ck("⑦ 合格产物过自检", check_payload(good, None) == [])
    ck("⑦ 非严格递增判红", any("严格递增" in b for b in check_payload(
        {"symbols": {"AUSDT": {"tiers": [
            {"notional_cap": 5.0, "maintenance_rate": 0.004}, {"notional_cap": 5.0,
                                                               "maintenance_rate": 0.005}]}}}, None)))
    ck("⑦ 末档不到 1e12 判红", any("末档未覆盖" in b for b in check_payload(
        {"symbols": {"AUSDT": {"tiers": [{"notional_cap": 5.0, "maintenance_rate": 0.004}]}}}, None)))
    ck("⑦ 率越界判红", any("越界" in b for b in check_payload(
        {"symbols": {"AUSDT": {"tiers": [{"notional_cap": 1e12, "maintenance_rate": 1.5}]}}}, None)))
    ck("⑦ 覆盖收缩判红（逐条比对上一版）", any("覆盖收缩" in b for b in check_payload(good, prev)))
    ck("⑦ 空表判红", check_payload({"symbols": {}}, None) != [])

    # ⑧ 符号白名单正则收 USDT 符号
    ck("⑧ 符号白名单正则收 USDT 符号", bool(SYM_RE.match("1000PEPEUSDT")) and not SYM_RE.match("btcusdt"))

    # ⑨ Bybit：不是"另抄一份"，而是**逐档界对拍 mmDeduction ≡ 累进式**
    #    真实值（2026-10-16 本机取数）：1000LUNCUSDT 前 3 档 / BTCUSDT 前 2 档
    lunc = [{"id": 1, "riskLimitValue": "25000", "maintenanceMargin": "0.02", "mmDeduction": ""},
            {"id": 2, "riskLimitValue": "50000", "maintenanceMargin": "0.025", "mmDeduction": "125"},
            {"id": 3, "riskLimitValue": "75000", "maintenanceMargin": "0.03", "mmDeduction": "375"}]
    t9, why9, rel9 = tiers_from_bybit(lunc)
    ck("⑨ LUNC 三档全接受", why9 == "" and len(t9) == 4)          # 3 真档 + 末档补齐
    ck("⑨ LUNC 档界 = riskLimitValue 原值（USDT，不折算）",
       [x["notional_cap"] for x in t9[:3]] == [25000.0, 50000.0, 75000.0])
    ck("⑨ LUNC 第 2 档 mmDeduction 对拍相对误差 ~0", rel9 < 1e-9)
    btc = [{"id": 1, "riskLimitValue": "300000", "maintenanceMargin": "0.0033", "mmDeduction": ""},
           {"id": 2, "riskLimitValue": "2000000", "maintenanceMargin": "0.005", "mmDeduction": "510"}]
    t9b, why9b, rel9b = tiers_from_bybit(btc)
    ck("⑨ BTC 两档接受且对拍闭合", why9b == "" and rel9b < 1e-9)
    ck("⑨ BTC 首档率 0.33%", t9b[0]["maintenance_rate"] == 0.0033)
    # 红例：故意把 mmDeduction 改错 ⇒ 必须拒（不许拿没对上的口径当真）
    bad = [dict(lunc[0]), dict(lunc[1], mmDeduction="9999")]
    ck("⑨ mmDeduction 对不上 ⇒ 判该符号不合格（宁可不建模）",
       tiers_from_bybit(bad)[1] != "")
    # 红例：档界非递增 ⇒ 丢重复档（引擎要求严格递增）
    dup = [dict(lunc[0]), dict(lunc[1], riskLimitValue="25000")]
    dt, dw, _drel = tiers_from_bybit(dup)
    ck("⑨ 档界非递增 ⇒ 重复档被丢、结果仍严格递增",
       dw == "" and [x["notional_cap"] for x in dt] == [25000.0, CAP_CEILING])

    # ⑩ Binance bapi（live 逐档）：档界直接是 USDT 名义额；连续性/严格递增/末档补齐
    brows = [
        {"bracketSeq": 1, "bracketNotionalFloor": 0, "bracketNotionalCap": 100000,
         "bracketMaintenanceMarginRate": 0.025, "cumFastMaintenanceAmount": 0},
        {"bracketSeq": 2, "bracketNotionalFloor": 100000, "bracketNotionalCap": 500000,
         "bracketMaintenanceMarginRate": 0.0333, "cumFastMaintenanceAmount": 830},
        {"bracketSeq": 3, "bracketNotionalFloor": 500000, "bracketNotionalCap": 2000000,
         "bracketMaintenanceMarginRate": 0.05, "cumFastMaintenanceAmount": 9180},
    ]
    tb, whyb = tiers_from_bapi(brows)
    ck("⑩ bapi 三档接受 + 末档补 1e12", whyb == "" and [x["notional_cap"] for x in tb]
       == [100000.0, 500000.0, 2000000.0, CAP_CEILING])
    ck("⑩ 逐档 live 率原样保留", [x["maintenance_rate"] for x in tb[:3]] == [0.025, 0.0333, 0.05])
    ck("⑩ cumFastMaintenanceAmount 随档保留（第 2 档 = 830）",
       tb[1]["cumulative_maintenance_amount"] == 830.0)
    # 连续性：首档 floor != 0 / 后档 floor != 上档 cap ⇒ 拒（否则 0~cap 段费率错）
    ck("⑩ 首档 floor>0 ⇒ 拒", tiers_from_bapi([dict(brows[0], bracketNotionalFloor=1)])[1] != "")
    ck("⑩ 档间不连续 ⇒ 拒", tiers_from_bapi(
        [brows[0], dict(brows[1], bracketNotionalFloor=99999)])[1] != "")
    # 过滤：率越界/非递增 ⇒ 丢该档；全丢 ⇒ 明确失败
    ck("⑩ 率越界档被丢", [x["notional_cap"] for x in tiers_from_bapi(
        [brows[0], brows[1], dict(brows[2], bracketMaintenanceMarginRate=1.5)])[0]]
       == [100000.0, 500000.0, CAP_CEILING])
    ck("⑩ 全被过滤 ⇒ 拒", tiers_from_bapi(
        [dict(brows[0], bracketMaintenanceMarginRate=2.0)])[1] != "")
    # 名义 1,362,539 在 5x 单档 10% 表上 = 136,253.9（Javes 的 live 读数口径）
    ck("⑩ 1,362,539 名义按 live 10% ⇒ 136,253.9（不是 26.281%）",
       abs(_progressive_mm([], 1362539.0, 0.10) - 136253.9) < 0.01)

    if fails:
        print(f"❌ 自检失败 {len(fails)}/{n} 例：")
        for f in fails:
            print("   ·", f)
        return 1
    print(f"✓ 自检全部通过（{n} 例：家族映射/换算与末档/小档界/不猜/费率域/合并不收缩/契约能红）")
    return 0


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        sys.exit(self_test())
    from _cli import guard_argv as _guard
    from 日志 import setup as _日志setup                                 # noqa: E402
    _guard(_KNOWN_FLAGS, __doc__,
           value_flags=("--symbols", "--symbols-file", "--out", "--cache-dir",
                        "--max-age-days", "--budget", "--min-coverage", "--families",
                        "--tier-sources"),
           command=CMD, allow_positional=False)
    _LOG = _日志setup(CMD)
    sys.exit(_LOG.run(main, sys.argv[1:]))
