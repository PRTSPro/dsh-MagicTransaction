# -*- coding: utf-8 -*-
r"""落地前门禁 —— 批次**写入之前**的通用判据（移植 CHESHI staging/checker.py 的判据集，按本仓口径本地化）。

## 为什么要有（2026-10-12）

CHESHI 的做法是「staging 检查不过就不 publish」；本仓的 T1~T10 是**入库之后**的巡检
（且跳变类只 WARN + 记台账）⇒ 坏批次照样先落盘、由事后发现。本模块把「写入前拒绝」补回来，
**不搬它的 staging 状态机**（本仓的记账/幂等由 import_log 与各落地脚本自理）。

## 判据集（CHESHI 有 → 本仓保留 / 本地化改造）

| 判据 | 来源 | 本仓口径 |
|:--|:--|:--|
| complete（拉取完整性旗标） | 原版 | 保留：调用侧显式声明，缺省 False ⇒ 不传即拒（fail-closed） |
| required_columns | 原版 | 保留（本仓列契约见 backtest-cli 双视图与 data-cli） |
| 主键重复 / 主键空值 | 原版 | 保留 |
| min_rows / min_symbols | 原版 | 保留（CHESHI 的 4000 是全市场单日，本仓按数据集给） |
| null_ratio（列级上限） | 原版 2% | 保留：**报出具体列与比例**，且可配只查关键列 |
| 声明区间 ⊇ 实际区间 | 原版 check_date_bounds | 保留 |
| OHLC 合法性 / 非正量 | 原版 | 保留（可选，见 spec） |
| **跳变哨兵** | 原版 close_vs_prev_day（±40% 容差 + 50 只 / 2% 聚合） | 本地化重写：① **板块感知**阈值（主板 10% / 创业板·科创板 20% / 北交所 30%）；② 豁免项按本仓数据形态定：**停牌复牌**（本仓停牌日**有行**且 vol=0 ⇒ 不能用"日历间隔"判复牌，原版正是那么判的）、长间隔、除权除息事件（原始价模式）、新股前 5 根 |

本模块**不修改数据**，只给判读；处置（重拉/剔除/登记例外）由调用侧决定。

## 实测（2026-10-12，本仓库）

- 后复权日线 T10 的跳变阈值恒 **30.5%**（北交所边界）：全库超限 1,048 条，
  其中 220 条是停牌复牌、200 条是长间隔、1 条落在除权日 ⇒ **627 条"无解释"**；
- 按板块阈值重算（主板 10.5% / 创业板·科创板 20.5% / 北交所 30.5%）后，
  **T10 完全看不见的区间（板块阈, 30.5%] 有 58,277 条**；
- **因子链一致性**（--factor-scan，本模块自报口径）：相邻交易日因子阶跃 >5%、**无**除权除息事件、
  且原始价变动在该**板块涨跌停**内 ⇒ **55 例假跳变**（后复权跳变 ×1.02~×1.61），
  其中 **仅 5 例 >30.5%（T10 看得见）**、**50 例是 T10 盲区**；2026 年 15 例，
  且 **2026-07-02 一天 5 例集群**（000908.SZ / 600165.SH / 300506.SZ / 000691.SZ / 300125.SZ，
  特征与「重整转增不除权而外部 adj_factor 记了事件」一致 —— 见 工作区\落地前门禁_20261012\）。

跑法::

    %PY% scripts\v2\质检\落地前门禁.py --self-test                      # 判据自检（含正反例）
    %PY% scripts\v2\质检\落地前门禁.py --parquet F --spec spec.json [--json]
    %PY% scripts\v2\质检\落地前门禁.py --factor-scan [--json]            # 全库因子链一致性扫描
    %PY% scripts\v2\质检\落地前门禁.py --xdxr-reconcile [--days 10] [--json]   # ★ 因子 × 事件逐日对账

## ★ `--xdxr-reconcile`：因子跳变 × 事件表 逐日对账（2026-10-18 包 A 新增）

**为什么必须新开这条**（A-01，critical）：`fact/xdxr` 缺 2026-10-14/15/16 共 **66 起**除权除息
事件（跳变 6/14/46 vs 事件 14/7/0），而源侧 66/66 全有。原有两条判据都看不见：

| 判据 | 为何失明 |
|:--|:--|
| `--factor-scan`（`fake_jumps`） | 要求**原始价侧也"不像除权"**（真的除权日原始价会跌）⇒ 对 A-01 **命中 0/66**（实测，不是 2/56） |
| T10 跳变哨兵 | 阈值 30.5%（后复权日线）⇒ 只有 +45% 那种量级可见，且方向相反 |

本判据口径 = **逐日对账**：某交易日 `|adj_factor_t / adj_factor_{t-1} - 1| > min_step`
（缺省 **0.05%**）⇒ 事件表里**必须有**该 (ts_code, ex_date) 行；窗口内**零容忍**、rc 可红。

- **阈值为什么是 0.05%**：实测噪声底**平坦** —— 2026 全年"跳变但无事件"在 0.05% / 0.02% / 0.01% /
  0.005% / 0.001% 五档下**同为 100 起**（**回补前**读数）；**回补后**同口径降到 **34 起**，
  五档**仍然同值** ⇒ 平坦性不变、"再降不再增"的结论不变。原 5% 档：回补前 23 起 / 回补后 21 起
  ⇒ 阈值越高漏得越多，而 A-01 那 66 起在 5% 档下 **0/66 全盲**（实测交集为空）。
  真实案例最小的是 **0.05%**（002131.SZ 每股分红 0.005 元）。
  ⚠️ 这两个数（100 / 34）是**同一口径在不同时点**的读数，改判据前请重测，别互相替代。
- **窗口**：缺省**最近 10 个交易日**，`--all-history` 扫全史。窗口是**显式打印**的
  （元审查病根 ③「判据只覆盖已声明范围」）—— 窗口外是**未覆盖**，不是"已检查且干净"。
  10 日窗口的取舍：它覆盖"日更链每天要维护的那一段"，而 12 天以前的历史残留属**另一类**
  （源侧根本没有该事件：实测 2026-09-23 的 6 起与 07-02 的 15 起，源侧 `xdxr` 无 cat∈{1,2,3}
  对应行）⇒ 那是因子侧的**假跳变**，归 `--factor-scan` 与 T10，不混进本条（混进来会让判据
  长期恒红 ⇒ 训练人忽略它）。
- **反向也纳入**（事件在、因子不跳 = 除权没被处理）：逐条点名分类；**北交所单列一桶**
  （事实层 BJ 分钟自 2026-09-21 断更 ⇒ 前收不可得、因子常量携带，属**已登记限制**，
  见 `复权因子xdxr.py` 的 F-XD-02 注释与 已知陷阱），桶内条数**照报**、不静默；
  非 BJ 的反向项一律判红。
- **台账**：另读 `_state\xdxr\取数台账.json` 的**最近一次全量取数**——若该轮 rc≠0 或有点名失败，
  判红。为什么必须有这条：**取数失败对数据级对账是不可见的**（失败 ⇒ 因子不跳、事件也没有 ⇒
  两个方向都看不到），只有"取数轮次的失败计数"能暴露它。

实测读数（2026-10-18，回补前后）::

    回补前（窗口=最近 10 个交易日）: 窗口内有除权跳变但无事件 66 起 → **FAIL rc=1**
      2026-10-14: 跳变 20 / 事件 14 / 缺 6
      2026-10-15: 跳变 21 / 事件  7 / 缺 14
      2026-10-16: 跳变 46 / 事件  0 / 缺 46
    回补后: 0 起 → PASS rc=0（同一窗口）

⚠️ **窗口外的历史残留（同一个 `--all-history` 一并数出来，别当它不存在）**：回补只清掉了
"源侧有、我们没写"的那一类；`--all-history` 下仍有 **2,592 起**「因子跳了、事件表里没有」，
集中在 2009~2026 的若干天（最大簇 `20230601` 177 起 / `20220530` 37 起 / `20260702` 15 起 /
`20260923` 6 起，其余多为 1~8 起）。**抽样复核的结论是：这些 (票, 日) 在通达信 xdxr 里
根本没有 cat∈{1,2,3} 的事件**（逐只直连验过 300176.SZ@20260907、002713.SZ@20260923 等）
⇒ 属**因子侧的另一类缺陷**（外部因子源记了事件而 xdxr 没有 / 重整转增不除权），
归 `--factor-scan` 与 T10 那条线，不在本条的口径内 —— 本条缺省窗口取"日更链每天维护的那一段"，
就是为了不把这两类混成一个长期恒红的数字（恒红 = 训练人忽略判据，见总纲 §7）。
⚠️ **窗口是显式打印的**：`window=[lo, hi]` 出现在每条输出里，"窗口外"永远是**未覆盖**，
不是"已检查且干净"—— 要全量口径就给 `--all-history`。
"""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any

# --- 2026-10-17 三层架构迁移：事实层(D:\A-data\fact)/原始层(D:\A-data\raw) 单一来源 ---
# ⚠️ 这个头**自足**（不依赖本文件已导入什么）：早期版本用裸 `sys`/`Path`，
#    碰上 `import sys as _sys_enc` 或只有 `pathlib.Path` 的文件就没绑定 ⇒ NameError，
#    而它只在**真跑/被 import 时**才炸（实测 t5_业务层 拖垮 run_all ⇒ T1~T10 全不可用）。
import sys as _sys_p
import pathlib as _pl_p
_sys_p.path.insert(0, str(_pl_p.Path(__file__).resolve().parents[3] / "scripts" / "v2"))
from 路径 import ROOT, RAW_ROOT, FACT_ROOT  # noqa: E402

sys.path.insert(0, r"E:\A-data\scripts\v2")

SCHEMA = 1
# 板块涨跌停（小数；ST/新股/复牌另有规则 —— 见豁免项）
BOARD_LIMIT = {"MAIN": 0.10, "CYB": 0.20, "KCB": 0.20, "BJ": 0.30}
LIMIT_TOL = 0.005          # 容差：交易所四舍五入 + 浮点边界
DEFAULT_NULL_RATIO = 0.02
MIN_ROW_GUARD = 10         # 低于这个行数一律判 fail（防"空批次也算过"）

# ── `--xdxr-reconcile` 口径常量（2026-10-18 包 A；正本依据见模块头 §★）──────────
RECONCILE_MIN_STEP = 0.0005      # 0.05%：实测噪声底平坦（1e-5 同为同一批），再降不再增
RECONCILE_DAYS = 10              # 缺省窗口 = 最近 N 个交易日（显式打印，窗口外=未覆盖）
RECONCILE_SCAN_MARGIN = 45       # 窗口前多扫的日历天：窗口首日的"前一交易日"因子 + rn 基线
#: 反向判据的"纹丝不动"判等（**不是阈值，是判等**）：实测窗口内比值是**双峰**的
#: —— `=1.0`（9 起）或 `<5%`（155 起），中间 (0, 5e-4) **一条都没有** ⇒ 用 1e-9 表达
#: "因子与前一交易日逐位相同"。**且必须叠加"事件带实质调整"**：实测 002490.SZ(09-28) 与
#: 000536.SZ(09-30) 的事件三个字段全为 0（源侧的占位/其他类事件）⇒ 本就不该跳，
#: 只看比值会把它们误判成"除权未处理"（首版即假阳 2 起，证据见留痕 _wp_A.md）。
RECONCILE_REVERSE_EPS = 1e-9
#: 取数台账正本 = `scripts\v2\落地\复权因子xdxr.py::LEDGER_PATH`（**改一处必须改两处**；
#: 自检里有一条断言钉住两者相等，漂移即 FAIL）。读它是因为"取数失败对数据级对账不可见"。
XDXR_LEDGER_FALLBACK = _pl_p.Path(r"E:\A-data") / "_state" / "xdxr" / "取数台账.json"

SPEC_DEFAULTS: dict[str, dict] = {
    "daily_kline": {
        "keys": ["ts_code", "trade_date"], "date_column": "trade_date",
        "price_columns": ["open", "high", "low", "close"], "volume_column": "vol",
        "required_columns": ["ts_code", "trade_date", "open", "high", "low", "close", "vol", "amount"],
        "min_rows": 4000, "min_symbols": 4000, "code_column": "ts_code", "mode": "adj",
    },
    "etf_day": {
        "keys": ["ts_code", "trade_date"], "date_column": "trade_date",
        "price_columns": ["open", "high", "low", "close"], "volume_column": "vol",
        "required_columns": ["ts_code", "trade_date", "open", "high", "low", "close", "vol", "amount"],
        "min_rows": 500, "min_symbols": 500, "code_column": "ts_code", "mode": "adj",
    },
    "generic": {"keys": [], "date_column": None, "required_columns": [], "min_rows": 1,
                "min_symbols": 0, "code_column": "ts_code", "mode": "adj"},
}


def board_of(code: str) -> str:
    """板块判定（与 T10 同口径：代码前缀 + 交易所后缀）。"""
    c = str(code)
    if c.endswith(".BJ"):
        return "BJ"
    if c.startswith(("30", "301")):
        return "CYB"
    if c.startswith(("68", "689")):
        return "KCB"
    return "MAIN"


def load_spec(path: str | None, dataset: str = "generic") -> dict:
    """读 spec（缺省用 SPEC_DEFAULTS[dataset]）；未知键 fail loudly（防拼错静默失效）。"""
    base = dict(SPEC_DEFAULTS.get(dataset, SPEC_DEFAULTS["generic"]))
    if not path:
        return base
    raw = json.loads(open(path, encoding="utf-8").read())
    if not isinstance(raw, dict):
        raise ValueError("spec 顶层须是对象")
    unknown = sorted(set(raw) - set(base) - {"dataset"})
    if unknown:
        raise ValueError(f"spec 含未知键 {unknown}；可用：{sorted(set(base) | {'dataset'})}")
    base.update(raw)
    return base


class Report:
    """判读结果（ok 全通过才算过；每项都带机器可读 name/details）。"""

    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []

    def add(self, name: str, ok: bool, message: str, **details: Any) -> None:
        self.items.append({"name": name, "ok": bool(ok), "message": message, "details": details})

    @property
    def ok(self) -> bool:
        return all(i["ok"] for i in self.items)

    @property
    def failures(self) -> list[str]:
        return [i["name"] for i in self.items if not i["ok"]]

    def to_dict(self) -> dict:
        return {"ok": self.ok, "checked": len(self.items), "failures": self.failures,
                "items": self.items}


def _jump_sentinel(df, spec: dict, prev_close: dict[str, float], events: set,
                   new_stock_bars: int) -> tuple:
    """跳变哨兵：逐标的算 close/prev_close，按**板块**阈值判，豁免可解释的跳变。

    豁免项（本仓数据形态）：
      · **停牌复牌**：本仓停牌日**有行**（vol=0）⇒ 判"该标的在本批次内出现 vol=0"即视为复牌首日
        （原版用"日历间隔 >20 天"，在本仓**永不触发** —— 停牌不是缺行而是 vol=0 行）；
      · **除权除息事件**（仅**原始价模式**：后复权序列在事件日应当连续，事件日跳变本身就是问题）；
      · **长间隔**：批次内首末日期差 > 20 天（缺行型停牌）；
      · **新股**：批次内该标的 bar 数 <= new_stock_bars（上市首期无涨跌幅）。
    """
    code_col = spec.get("code_column") or "ts_code"
    date_col = spec.get("date_column")
    vol_col = spec.get("volume_column")
    mode = spec.get("mode") or "adj"
    cur: dict[str, float] = {}
    susp: set = set()
    bars_seen: dict[str, int] = {}
    for code, c, v in zip(df[code_col].astype(str), df["close"].astype(float),
                          df[vol_col].astype(float) if vol_col in df.columns else [None] * len(df)):
        cur[code] = float(c)
        bars_seen[code] = bars_seen.get(code, 0) + 1
        if v is not None and float(v) <= 0:
            susp.add(code)
    gaps: dict[str, int] = {}
    try:
        from datetime import date as _date

        def _cal_days(d8: str) -> int:       # YYYYMMDD → 儒略日序（**日历差**，不是数值相减）
            return _date(int(d8[:4]), int(d8[4:6]), int(d8[6:8])).toordinal()

        tmp = df[[code_col, date_col]].copy()
        tmp["_d"] = tmp[date_col].astype(str).str.replace("-", "", regex=False)
        tmp = tmp.sort_values([code_col, "_d"])
        # 🔴 2026-10-12 review L6-03：原先 `int(末) - int(首)` 是**数值相减** —— 跨月批次会算出
        #    20261009-20260924=85 ⇒ 所有标的被判「长间隔」而整体豁免（实测 300/300 超限仍 bad=0）。
        #    改为日历日差（等价语义：>20 天）。
        gaps = {str(k): _cal_days(str(g["_d"].iloc[-1])) - _cal_days(str(g["_d"].iloc[0]))
                for k, g in tmp.groupby(code_col)}
    except Exception:                    # noqa: BLE001 —— 间隔算不出来不阻断判据
        gaps = {}
    dates_by_code: dict[str, set] = {}
    for code, d in zip(df[code_col].astype(str), df[date_col].astype(str)):
        dates_by_code.setdefault(code, set()).add(str(d).replace("-", ""))

    # 🔴 L6-03：prev_close 与批内 close **必须同空间**（都后复权或都原始价）。实测按文档口径
    # 传「原始价 prev_close」而批内是后复权 close 时，比值 = 复权因子 ⇒ 4192/5206 只误报
    # （比值均值 10.09、最大 10055）。用**批内中位比值**判定空间是否自洽：偏离 1 太远即判口径问题，
    # 而不是把 4000 多只都报成跳变（那会训练人忽略哨兵）。
    ratios_pre = [cur[k] / float(prev_close[k]) for k in cur
                  if prev_close.get(k) and float(prev_close.get(k, 0)) > 0 and cur[k] > 0]
    # 只在**足够大**的批次上用中位比值判空间（小夹具里"中位比值"就是被检的那个跳变本身）
    if len(ratios_pre) >= 50:
        ratios_pre.sort()
        med_ratio = ratios_pre[len(ratios_pre) // 2]
        if not (0.9 <= med_ratio <= 1.1):
            return ("jump_sentinel", False,
                    f"口径不一致：批内 close 与 prev_close 不在同一空间（中位比值 {med_ratio:.4f}）"
                    f"—— 请统一为后复权或原始价（本仓缺省双视图：信号用后复权、撮合用 raw_*）",
                    {"median_ratio": round(med_ratio, 4), "checked": len(cur),
                     "hint": "prev_close 原始价 vs close 后复权 是典型误配（比值=复权因子）"})
    bad = []
    for code, c in cur.items():
        p = prev_close.get(code)
        if not p or float(p) <= 0 or c <= 0:
            continue
        ratio = c / float(p)
        lim = BOARD_LIMIT[board_of(code)] + LIMIT_TOL
        if abs(ratio - 1.0) <= lim:
            continue
        reason = None
        if code in susp:
            reason = "停牌复牌"
        elif gaps.get(code, 0) > 20:
            reason = "长间隔(>20 天缺行)"
        elif mode == "raw" and any((code, d) in events for d in dates_by_code.get(code, ())):
            reason = "除权除息事件(原始价模式)"
        elif bars_seen.get(code, 0) <= new_stock_bars and not prev_close.get(code):
            # 🔴 L6-03：原先只看「批次内 bar 数 ≤ 5」⇒ **单日全市场批次**里每只都满足，
            #    全部被判"新股首期"而豁免（实测注入 50 只 close×3 仍然 10 项全过 rc=0）。
            #    新股的定义必须是"**上一交易日没有它**"：给了 prev_close 就不是新股。
            reason = "新股首期"
        if reason is None:
            bad.append((code, round(float(p), 4), round(c, 4), round(ratio, 4), board_of(code)))
    n = len(cur)
    # 容忍度 = **纯相对**（0.2%，上限 20 只），**小批次零容忍**：
    # CHESHI 原版用「>50 只 或 >2%」且只对全市场批次成立；本仓批次规模差几个数量级
    # （单标的样本 / 300 只池批次 / 5400 只全市场都要能用），写死绝对值会出现
    # "1 只标的的批次容忍 3 只坏 ⇒ 500% 跳变照样过"这种荒唐结果（本仓自检第一版就踩了）。
    tol_n = min(20, int(n * 0.002))
    return ("jump_sentinel", len(bad) <= tol_n,
            f"超板块阈值 {len(bad)} 只（容忍 {tol_n}）" + (f"：{bad[:5]}" if bad else ""),
            {"bad": bad[:50], "bad_count": len(bad), "tolerance": tol_n, "checked": n})


def gate_batch(df, spec: dict, *, complete: bool = False, declared: tuple | None = None,
               prev_close: dict | None = None, events: set | None = None,
               new_stock_bars: int = 5) -> Report:
    """批次级门禁（**写入前**调用）。df 需含 spec 声明的列。

    complete 缺省 False ⇒ 拒（fail-closed）；prev_close 给**原始价**上一交易日收盘价。
    """
    r = Report()
    cols = list(getattr(df, "columns", []))
    keys = [k for k in (spec.get("keys") or [])]
    date_col = spec.get("date_column")
    code_col = spec.get("code_column") or "ts_code"
    mode = spec.get("mode") or "adj"
    n = int(len(df))

    r.add("complete", bool(complete), f"complete={complete}", complete=bool(complete))
    need = list(spec.get("required_columns") or [])
    missing = [c for c in need if c not in cols]
    r.add("required_columns", not missing, f"缺失列 {missing or '无'}", missing=missing)

    min_rows = int(spec.get("min_rows") or 0)
    r.add("min_rows", n >= max(min_rows, MIN_ROW_GUARD),
          f"行数 {n} >= {max(min_rows, MIN_ROW_GUARD)}", rows=n, min_rows=min_rows)

    min_sym = int(spec.get("min_symbols") or 0)
    nsym = int(df[code_col].nunique()) if (code_col in cols and min_sym) else 0
    r.add("min_symbols", (not min_sym) or nsym >= min_sym,
          f"标的数 {nsym} >= {min_sym}" if min_sym else "未要求", symbols=nsym, min_symbols=min_sym)

    if keys and all(k in cols for k in keys):
        dup = int(df.duplicated(subset=keys).sum())
        r.add("duplicate_keys", dup == 0, f"重复主键 {dup} 行", duplicates=dup, keys=keys)
        knull = int(df[keys].isna().any(axis=1).sum())
        r.add("key_nulls", knull == 0, f"主键空值 {knull} 行", null_rows=knull)
    else:
        r.add("duplicate_keys", True, "无主键列可查（spec.keys 未配或缺列）")
        r.add("key_nulls", True, "无主键列可查")

    thr = float(spec.get("null_ratio", DEFAULT_NULL_RATIO))
    check_cols = spec.get("null_check_columns")
    if check_cols is None:
        check_cols = [c for c in cols if c not in set(keys) | {date_col, "ts_code", "trade_date"}]
    bad = {c: round(float(df[c].isna().mean()), 4) for c in check_cols
           if c in cols and n and float(df[c].isna().mean()) > thr}
    r.add("null_ratio", not bad, f"超阈值列 {bad or '无'}（阈值 {thr:.0%}）",
          bad_columns=bad, threshold=thr)

    if declared and date_col and date_col in cols and n:
        d = df[date_col].astype(str).str.replace("-", "", regex=False)
        lo, hi = str(d.min()), str(d.max())
        s, e = str(declared[0]), str(declared[1])
        r.add("date_bounds", (lo >= s and hi <= e), f"实际 [{lo}, {hi}] ∈ 声明 [{s}, {e}]",
              data_min=lo, data_max=hi, declared=[s, e])
    else:
        r.add("date_bounds", True, "无声明区间/日期列，跳过")

    pc = spec.get("price_columns") or []
    if len(pc) == 4 and all(c in cols for c in pc):
        o, h, low_, c_ = (df[x].astype(float) for x in pc)
        badn = int(((h < o) | (h < c_) | (low_ > o) | (low_ > c_) | (h < low_)).sum())
        vcol = spec.get("volume_column")
        badv = int((df[vcol].astype(float) <= 0).sum()) if vcol in cols else 0
        r.add("ohlc_consistency", badn == 0 and badv == 0,
              f"OHLC 越界 {badn} 行 / 非正量 {badv} 行", ohlc_bad=badn, vol_bad=badv)

    if prev_close and date_col and code_col in cols and "close" in cols:
        _n, _ok, _msg, _det = _jump_sentinel(df, spec, prev_close, events or set(), new_stock_bars)
        r.add(_n, _ok, _msg, **_det)
    else:
        r.add("jump_sentinel", True, "未给 prev_close（或列缺失），跳过")
    return r


def fake_jumps(con=None, *, min_factor_step: float = 0.05) -> list[dict]:
    """**因子链一致性**扫描：相邻交易日因子阶跃 > min_step、**无**除权除息事件、
    且**原始价变动在该板块涨跌停内** ⇒ 后复权序列假跳变（因子链与原始价不一致）。

    为什么不只看"因子阶跃无事件"：实测 39,463 次 >0.5% 阶跃里 1,971 次无事件，
    但绝大多数是**跨缺口/代码迁移/上市前占位行**的产物 ⇒ 必须加"相邻交易日 + 原始价侧不成立"
    两个条件，命中才收敛到 58 例（可人工逐条看）。
    """
    import duckdb
    own = con is None
    if own:
        from lakedb import lake_attach
        con = duckdb.connect()
        con.execute("SET memory_limit='4GB'")
        con.execute(f"SET temp_directory='{(ROOT / '_tmp' / 'duck_spill').as_posix()}'")  # H79：内存超限时溢写到盘（防 OOM，AGENTS 硬约束 8）
        lake_attach(con, "biz", ro=True, use=True)
    con.execute(f"""CREATE OR REPLACE TEMP VIEW ev AS
                   SELECT ts_code, ex_date FROM read_parquet('{FACT_ROOT.as_posix()}/xdxr/*.parquet')""")
    con.execute("""CREATE OR REPLACE TEMP TABLE px AS
        SELECT d.ts_code, strftime(d.trade_date,'%Y%m%d') AS d8, d.close AS adj,
               f.adj_factor AS fac, d.close / NULLIF(f.adj_factor, 0) AS raw
          FROM day_adj d JOIN raw_adj_factor f
            ON f.ts_code = d.ts_code AND f.trade_date = strftime(d.trade_date,'%Y%m%d')""")
    steps = [1.05, 0.95]
    q = f"""
    WITH s AS (
      SELECT ts_code, d8, raw, adj, fac, LAG(raw) OVER w AS praw, LAG(adj) OVER w AS padj,
             LAG(fac) OVER w AS pfac, LAG(d8) OVER w AS pd8, ROW_NUMBER() OVER w AS rn,
             CASE WHEN ts_code LIKE '%.BJ' THEN 0.305
                  WHEN ts_code LIKE '30%' OR ts_code LIKE '68%' THEN 0.205
                  ELSE 0.105 END AS lim
        FROM px WINDOW w AS (PARTITION BY ts_code ORDER BY d8))
    SELECT ts_code, pd8, d8, pfac, fac, fac/pfac AS factor_ratio, raw/praw AS raw_ratio,
           adj/padj AS adj_ratio
      FROM s
     WHERE rn > 5 AND pfac > 0 AND praw > 0 AND pd8 IS NOT NULL
       AND (fac/pfac > {steps[0]} OR fac/pfac < {steps[1]})
       AND (CAST(d8 AS INT) - CAST(pd8 AS INT) <= 3)
       AND abs(raw/praw - 1) < lim
       AND NOT EXISTS (SELECT 1 FROM ev WHERE ev.ts_code = s.ts_code AND ev.ex_date = s.d8)
     ORDER BY abs(fac/pfac - 1) DESC"""
    rows = con.execute(q).fetchall()
    if own:
        con.close()
    out = []
    for r in rows:
        out.append({"ts_code": r[0], "prev_date": r[1], "date": r[2],
                    "factor_before": r[3], "factor_after": r[4],
                    "factor_ratio": round(float(r[5]), 6), "raw_ratio": round(float(r[6]), 6),
                    "adj_ratio": round(float(r[7]), 6),
                    "t10_visible": abs(float(r[7]) - 1.0) > 0.305})
    return out


# ══════════════════════════════════════════════════════════════════
# ★ 因子跳变 × 事件表 逐日对账（2026-10-18 包 A）
# ══════════════════════════════════════════════════════════════════

def _xdxr_ledger_path():
    """取数台账路径（**懒** import 正本，避免 import 期副作用；取不到则用字面量）。"""
    try:
        import sys as _s, pathlib as _p
        _s.path.insert(0, str(_p.Path(__file__).resolve().parents[1] / "落地"))
        from 复权因子xdxr import LEDGER_PATH as _LP
        return _LP
    except Exception:                                    # noqa: BLE001
        return XDXR_LEDGER_FALLBACK


def _read_last_full_run(path=None) -> dict:
    """读台账里**最近一次全量取数**（`limited=False`）的记录；读不到 ⇒ checked=False。

    ⚠️ 只认全量轮：`--限 N` 是有人在做抽样验证，不能拿它当"事件表最新状态"的证据
    （2026-10-18 实测踩过：09:09 的一次 `--限 3` 重写了一整年的 parquet，
    把 mtime 刷成"刚跑过"，让人误判事件表是新的 —— 所以台账必须记 `limited` 并在这里排除）。
    """
    p = path or _xdxr_ledger_path()
    try:
        doc = json.loads(open(p, encoding="utf-8").read())
    except Exception as e:                               # noqa: BLE001
        return {"checked": False, "why": f"{type(e).__name__}: {str(e)[:120]}", "path": str(p)}
    full = [r for r in (doc.get("runs") or []) if not r.get("limited")]
    if not full:
        return {"checked": False, "why": "台账里没有全量取数记录", "path": str(p)}
    r = full[-1]
    return {"checked": True, "path": str(p), "ts": r.get("ts"), "mode": r.get("mode"),
            "rc": int(r.get("rc", 0)), "failed": int(r.get("failed", 0)),
            "codes": r.get("codes"), "failed_codes": r.get("failed_codes") or [],
            "events_written": r.get("events_written")}


#: 「事件带实质调整」的判定 —— **不再只看"字段非零"**（2026-10-23 修假阳）。
#:
#: 机理（实测 `300215.SZ@20261023`）：A 股报价精度 = 0.01 元，而除权参考价按**交易所口径
#: 保留 2 位小数**（`复权因子xdxr.py:461` 的 `round(ex_ref, 2)`）。当前收是整分（必为 0.01
#: 的整数倍）而**每股派息 < 0.005 元**时，`round(P - div, 2) == P` ⇒ 参考价根本没变
#: ⇒ 复权因子"纹丝不动"是**正确行为**，不是"除权未被处理"。
#: 实例：300215.SZ 派 0.0035 元 @ 前收 6.01 → 6.0065 → round 回 6.01（因子 18.8482 不变）。
#: ⇒ 反向判据必须排除这一类，否则每个"派息不足半分钱"的日子都会假红，且红得莫名其妙。
#: ⚠️ 这是**修正判据逻辑**（原判据少了一个维度），**不是放宽阈值**：
#:    · `RECONCILE_MIN_STEP`（0.05%）一个字没动；
#:    · 被排除的每一起都进 `zero_adjust_events` 桶**显式打印**（不静默吞掉）；
#:    · 送股/转增/配股一律仍算"实质调整"（它们必然改参考价，与小数无关）。
_MATERIAL_MIN_DIV = 0.005       # 元/股；低于它 ⇒ 2 位小数圆整后参考价不变


def _material_adjust(div, send, pei) -> bool:
    """事件是否**必然**产生价格跳变（= 该不该进"反向"判据）。"""
    try:
        d = float(div or 0.0)
        s = float(send or 0.0)
        p = float(pei or 0.0)
    except (TypeError, ValueError):
        return True                     # 读不懂 ⇒ 宁可判红（fail-loud），不静默放过
    if s > 0 or p > 0:                  # 送股/转增/配股：必然改参考价
        return True
    return d >= _MATERIAL_MIN_DIV


def judge_reconcile(day_rows: list, reverse: list, ledger: dict, *,
                    min_step: float, window: list, scope: str) -> dict:
    """**纯函数**判读（不连库、不读盘）：窗口内零容忍，逐条点名。

    入参都是普通 dict/list ⇒ 自检可以喂合成行（含 2026-10-16 那种 46:0 的负例）而不碰库。
    """
    unexp = [r for d in day_rows for r in d["jumps_no_event"]]
    rev_other = [r for r in reverse if not r.get("bj")]
    rev_bj = [r for r in reverse if r.get("bj")]
    failures = []
    if unexp:
        failures.append("jumps_without_event")
    if rev_other:
        failures.append("events_without_jump")
    if ledger.get("checked") and (ledger.get("failed") or ledger.get("rc")):
        failures.append("last_full_run_fetch_failed")
    return {
        "ok": not failures, "failures": failures, "scope": scope, "window": list(window),
        "min_step": min_step,
        "days_checked": len(day_rows),
        "day_rows": day_rows,
        "jumps_total": sum(d["jumps"] for d in day_rows),
        "events_total": sum(d["events"] for d in day_rows),
        "unexplained_total": len(unexp), "unexplained": unexp,
        "reverse_total": len(reverse), "reverse_bj": rev_bj, "reverse_other": rev_other,
        "ledger": ledger,
        "bj_note": ("北交所反向项 %d 起：事实层 BJ 分钟自 2026-09-21 断更 ⇒ 前收不可得、"
                    "因子常量携带（已登记限制，见 `复权因子xdxr.py` F-XD-02 与 已知陷阱）。"
                    "⚠️ 若某天 BJ 分钟恢复而本桶仍非空 ⇒ 故障换了形态，应改判红。" % len(rev_bj))
        if rev_bj else "",
    }


def xdxr_reconcile(*, days: int = RECONCILE_DAYS, min_step: float = RECONCILE_MIN_STEP,
                   all_history: bool = False, con=None) -> dict:
    """因子跳变 × 事件表 **逐日对账**（A-01 的检测器；口径见模块头 §★）。"""
    import duckdb
    own = con is None
    if own:
        from lakedb import lake_attach
        con = duckdb.connect()
        con.execute("SET memory_limit='4GB'")
        con.execute(f"SET temp_directory='{(ROOT / '_tmp' / 'duck_spill').as_posix()}'")  # H79：内存超限时溢写到盘（防 OOM，AGENTS 硬约束 8）
        lake_attach(con, "biz", ro=True, use=True)
    con.execute(f"""CREATE OR REPLACE TEMP VIEW ev AS
        SELECT ts_code, ex_date, div_per_share, send_per_share, pei_per_share
          FROM read_parquet('{FACT_ROOT.as_posix()}/xdxr/*.parquet')""")

    # 窗口 = raw_adj_factor 里最近 N 个**有因子数据的交易日**（数据驱动，不依赖日历）
    hi = con.execute("SELECT max(trade_date) FROM raw_adj_factor").fetchone()[0]
    if all_history:
        lo = con.execute("SELECT min(trade_date) FROM raw_adj_factor").fetchone()[0]
        win_days = con.execute(
            "SELECT DISTINCT trade_date FROM raw_adj_factor ORDER BY 1").fetchall()
    else:
        win_days = con.execute(
            "SELECT DISTINCT trade_date FROM raw_adj_factor ORDER BY 1 DESC LIMIT ?",
            [int(days)]).fetchall()
        lo = win_days[-1][0]
    window = [str(lo), str(hi)]
    win_set = {str(r[0]) for r in win_days}
    # 往前多扫一段：① 窗口首日要拿到"前一交易日"因子；② rn>5 的基线
    from datetime import date as _date, timedelta as _td
    back = (_date(int(str(lo)[:4]), int(str(lo)[4:6]), int(str(lo)[6:8]))
            - _td(days=RECONCILE_SCAN_MARGIN)).strftime("%Y%m%d")
    scan_lo = con.execute(
        "SELECT min(trade_date) FROM raw_adj_factor WHERE trade_date <= ?",
        [back]).fetchone()[0] or lo

    cand = con.execute("""
      WITH f AS (
        SELECT ts_code, trade_date, adj_factor,
               LAG(adj_factor) OVER w AS pf, LAG(trade_date) OVER w AS pd,
               ROW_NUMBER() OVER w AS rn
          FROM raw_adj_factor WHERE trade_date >= ?
        WINDOW w AS (PARTITION BY ts_code ORDER BY trade_date))
      SELECT f.trade_date, f.ts_code, f.adj_factor / f.pf AS ratio,
             (ev.ts_code IS NOT NULL) AS has_ev
        FROM f LEFT JOIN ev ON ev.ts_code = f.ts_code AND ev.ex_date = f.trade_date
       WHERE f.pf > 0 AND f.pd IS NOT NULL AND f.rn > 5
         AND abs(f.adj_factor / f.pf - 1) > ?
       ORDER BY f.trade_date, f.ts_code""", [str(scan_lo), float(min_step)]).fetchall()

    ev_cnt = dict(con.execute(
        "SELECT ex_date, count(*) FROM ev WHERE ex_date >= ? AND ex_date <= ? GROUP BY 1",
        [window[0], window[1]]).fetchall())
    rev = con.execute("""
      WITH f AS (
        SELECT ts_code, trade_date, adj_factor, LAG(adj_factor) OVER w AS pf
          FROM raw_adj_factor WHERE trade_date >= ?
        WINDOW w AS (PARTITION BY ts_code ORDER BY trade_date))
      SELECT e.ts_code, e.ex_date, f.adj_factor / f.pf AS ratio,
             e.div_per_share, e.send_per_share, e.pei_per_share
        FROM (SELECT * FROM ev WHERE ex_date >= ? AND ex_date <= ?) e
        JOIN f ON f.ts_code = e.ts_code AND f.trade_date = e.ex_date
       WHERE f.pf > 0
         AND abs(f.adj_factor / f.pf - 1) < ?
       ORDER BY e.ex_date, e.ts_code""",
        [str(scan_lo), window[0], window[1], RECONCILE_REVERSE_EPS]).fetchall()
    if own:
        con.close()

    per_day: dict[str, dict] = {d: {"date": d, "jumps": 0, "events": int(ev_cnt.get(d, 0)),
                                    "jumps_no_event": []} for d in sorted(win_set)}
    for d, code, ratio, has_ev in cand:
        d = str(d)
        if d not in per_day:
            continue                                     # 扫描余量里的日子不算窗口
        per_day[d]["jumps"] += 1
        if not has_ev:
            per_day[d]["jumps_no_event"].append(
                {"ts_code": code, "date": d, "factor_ratio": round(float(ratio), 6)})
    day_rows = [per_day[d] for d in sorted(per_day)]
    reverse, zero_ev = [], []
    for c, d, r, _div, _send, _pei in rev:
        item = {"ts_code": c, "date": str(d), "factor_ratio": round(float(r), 6),
                "bj": str(c).endswith(".BJ")}
        (reverse if _material_adjust(_div, _send, _pei) else zero_ev).append(item)
    out = judge_reconcile(day_rows, reverse, _read_last_full_run(),
                          min_step=min_step, window=window,
                          scope="all" if all_history else f"recent:{days}")
    #: 「本就不该跳」桶（只报不判）：事件三项皆 0，**或**每股派息小到被 2 位小数圆整吃掉。
    out["zero_adjust_events"] = zero_ev
    return out


# ══════════════════════════════════════════════════════════════════
# CLI
# ══════════════════════════════════════════════════════════════════

def _mk_df(n_codes: int = 8, rows_per: int = 6, *, dup: bool = False, nulls: float = 0.0,
           ohlc_bad: bool = False, vol_zero: bool = False, date: str = "20261009"):
    """合成批次（自检用；不依赖数据库）。"""
    import pandas as pd
    codes = [f"{600000 + i}.SH" for i in range(n_codes)]
    rows = []
    for ci, c in enumerate(codes):
        for k in range(rows_per):
            p = 10.0 + ci + k * 0.1
            # ⚠️ 每行日期必须不同：主键 = (ts_code, trade_date)，同日期会让「主键重复」判据
            # 在合格批次上误报（本仓自检第一版就这么错过）
            d = f"{date[:6]}{int(date[6:]) + k:02d}"
            rows.append({"ts_code": c, "trade_date": d,
                         "open": p, "high": p + (0.2 if not (ohlc_bad and ci == 0) else -1.0),
                         "low": p - 0.1, "close": p + 0.05,
                         "vol": 0.0 if vol_zero else 1e6, "amount": 1e7,
                         "turnover": None if (nulls and ci == 0) else 1.0})
    if dup:
        rows.append(dict(rows[0]))
    df = pd.DataFrame(rows)
    if nulls:
        # 让 turnover 在 1 只标的上全空（null 比例 = 1/n_codes）
        m = df["ts_code"] == codes[0]
        df.loc[m, "turnover"] = None
    return df


def _self_test() -> int:
    ok = True

    def chk(name: str, cond: bool, extra: object = "") -> None:
        nonlocal ok
        print(("  [OK] " if cond else "  [FAIL] ") + name + ("" if cond else "  " + str(extra)))
        ok = ok and cond

    print("落地前门禁 自检：")
    spec = dict(SPEC_DEFAULTS["generic"])
    spec.update({"keys": ["ts_code", "trade_date"], "date_column": "trade_date",
                 "required_columns": ["ts_code", "trade_date", "open", "high", "low", "close",
                                      "vol", "amount"],
                 "price_columns": ["open", "high", "low", "close"], "volume_column": "vol",
                 "min_rows": 10, "min_symbols": 5, "code_column": "ts_code", "mode": "adj"})
    good = _mk_df()
    r = gate_batch(good, spec, complete=True, declared=("20261001", "20261031"))
    chk("合格批次全过（10 项判据）", r.ok and len(r.items) == 10, r.to_dict())

    # 逐条负例：每条都必须能红
    cases = [
        ("complete=False ⇒ 拒", dict(complete=False), "complete"),
        ("缺必需列 ⇒ 拒", dict(), "required_columns"),
        ("行数不足 ⇒ 拒", dict(), "min_rows"),
        ("标的数不足 ⇒ 拒", dict(), "min_symbols"),
        ("主键重复 ⇒ 拒", dict(), "duplicate_keys"),
        ("NULL 超阈 ⇒ 拒", dict(), "null_ratio"),
        ("声明区间不含实际 ⇒ 拒", dict(declared=("20261001", "20261005")), "date_bounds"),
    ]
    for name, kw, want in cases:
        df, sp = good, dict(spec)
        if want == "required_columns":
            df = good.drop(columns=["amount"])
        elif want == "min_rows":
            sp["min_rows"] = 10_000
        elif want == "min_symbols":
            sp["min_symbols"] = 10_000
        elif want == "duplicate_keys":
            df = _mk_df(dup=True)
        elif want == "null_ratio":
            df = _mk_df(n_codes=4, nulls=1.0)   # turnover 1/4 空 = 25% > 2%
        kw2 = {"complete": True, "declared": ("20261001", "20261031")}
        kw2.update({k: v for k, v in kw.items()})
        rr = gate_batch(df, sp, **kw2)
        chk(name, (not rr.ok) and want in rr.failures, rr.failures)

    # 跳变哨兵：阈值边界 + 豁免
    def jump_case(ratio: float, *, vol: float = 1e6, mode: str = "adj",
                  events: set | None = None, bars: int = 6, code: str = "600000.SH"):
        import pandas as pd
        rows = []
        for k in range(bars):
            rows.append({"ts_code": code, "trade_date": f"2026100{min(k + 1, 9)}",
                         "open": 10.0, "high": 10.5, "low": 9.5, "close": 10.0 * (ratio if k == bars - 1 else 1.0),
                         "vol": vol, "amount": 1e7})
        return pd.DataFrame(rows)

    sp2 = dict(spec)
    sp2["mode"] = "adj"
    base_prev = {"600000.SH": 10.0}
    rr = gate_batch(jump_case(1.10), sp2, complete=True, prev_close=base_prev)
    chk("主板 +10% 不报（涨跌停内）", "jump_sentinel" not in rr.failures, rr.to_dict()["items"][-1])
    rr = gate_batch(jump_case(1.20), sp2, complete=True, prev_close=base_prev)
    chk("主板 +20% 报（超 10% 限）", "jump_sentinel" in rr.failures, rr.to_dict()["items"][-1])
    rr = gate_batch(jump_case(1.25, code="300001.SZ"), sp2, complete=True, prev_close={"300001.SZ": 10.0})
    chk("创业板 +25% 报（超 20% 限）", "jump_sentinel" in rr.failures, rr.to_dict()["items"][-1])
    rr = gate_batch(jump_case(1.25, code="300001.SZ"), sp2, complete=True, prev_close={"300001.SZ": 10.0})
    rr2 = gate_batch(jump_case(1.25, code="920001.BJ"), sp2, complete=True, prev_close={"920001.BJ": 10.0})
    chk("北交所 +25% **不**报（30% 限内）", "jump_sentinel" not in rr2.failures, rr2.to_dict()["items"][-1])
    rr = gate_batch(jump_case(5.0, vol=0.0), sp2, complete=True, prev_close=base_prev)
    chk("停牌复牌（批次内 vol=0）⇒ 豁免", "jump_sentinel" not in rr.failures, rr.to_dict()["items"][-1])
    # 🔴 L6-03：新股的**定义**是「上一交易日没有它」= 不在 prev_close 里；
    #    原先只看「批次内 bar 数 ≤5」⇒ 单日全市场批次里每只都"是"新股、哨兵恒过（实测注入 50 只
    #    close×3 仍 10 项全过 rc=0）。下面两条夹具互为反面，钉住新语义。
    rr = gate_batch(jump_case(5.0, bars=3), sp2, complete=True, prev_close={})
    chk("真·新股（不在 prev_close 里）⇒ 豁免", "jump_sentinel" not in rr.failures,
        rr.to_dict()["items"][-1])
    rr = gate_batch(jump_case(5.0, bars=3), sp2, complete=True, prev_close=base_prev)
    chk("**有 prev_close 时不再豁免**（bar 数少 ≠ 新股；单日全市场批次的假绿根源）",
        "jump_sentinel" in rr.failures, rr.to_dict()["items"][-1])
    sp_raw = {**sp2, "mode": "raw"}
    ev = {("600000.SH", "20261006")}
    rr = gate_batch(jump_case(5.0), sp_raw, complete=True, prev_close=base_prev, events=ev)
    chk("原始价模式 + 除权日 ⇒ 豁免", "jump_sentinel" not in rr.failures, rr.to_dict()["items"][-1])
    rr = gate_batch(jump_case(5.0), sp_raw, complete=True, prev_close=base_prev, events=set())
    chk("原始价模式 + 非除权日 ⇒ 报", "jump_sentinel" in rr.failures, rr.to_dict()["items"][-1])

    # OHLC 越界
    rr = gate_batch(_mk_df(ohlc_bad=True), spec, complete=True)
    chk("OHLC 越界 ⇒ 拒", (not rr.ok) and "ohlc_consistency" in rr.failures, rr.failures)

    # 板块判定
    chk("板块判定（主板/创业板/科创板/北交所）",
        [board_of(c) for c in ("600000.SH", "000001.SZ", "300750.SZ", "688111.SH", "920001.BJ")]
        == ["MAIN", "MAIN", "CYB", "KCB", "BJ"])

    # ── ★ `--xdxr-reconcile` 判读（纯函数；含 A-01 的真实负例）───────────────────
    # 🔴 为什么必须自检：A-01 的失败模式是「**什么都没发生**」（取数失败被折叠成空集 ⇒
    #    无异常、无日志、rc=0、数据看起来正常），只有带已知答案的合成行能钉住它。
    def day(d: str, jumps: int, events: int, missing: int = 0) -> dict:
        return {"date": d, "jumps": jumps, "events": events,
                "jumps_no_event": [{"ts_code": f"6000{i:02d}.SH", "date": d,
                                    "factor_ratio": 1.0114} for i in range(missing)]}

    _L0 = {"checked": True, "ts": "2026-10-18T21:00:00", "mode": "extend", "rc": 0,
           "failed": 0, "codes": 5563}
    good_days = [day("20261012", 16, 16), day("20261013", 17, 17)]
    d = judge_reconcile(good_days, [], _L0, min_step=0.0005,
                        window=["20261012", "20261013"], scope="recent:10")
    chk("★1 逐日跳变==事件 + 台账干净 ⇒ PASS（正例）", d["ok"], d["failures"])

    # 负例 = A-01 的真实读数（10-14/15/16 = 6/14/46 起）
    bad_days = good_days + [day("20261014", 20, 14, 6), day("20261015", 21, 7, 14),
                            day("20261016", 46, 0, 46)]
    d = judge_reconcile(bad_days, [], _L0, min_step=0.0005,
                        window=["20261012", "20261016"], scope="recent:10")
    chk("★2 A-01 真实负例（10-16 = 46 跳变 / 0 事件）⇒ FAIL 且点名 66 起",
        (not d["ok"]) and "jumps_without_event" in d["failures"]
        and d["unexplained_total"] == 66, f"{d['failures']} n={d['unexplained_total']}")
    chk("★2b 逐日起被点名（不是只给一个总数）",
        [r["date"] for r in d["unexplained"]].count("20261016") == 46)

    d = judge_reconcile(good_days, [{"ts_code": "600001.SH", "date": "20261012",
                                     "factor_ratio": 1.0, "bj": False}], _L0,
                        min_step=0.0005, window=["20261012", "20261013"], scope="recent:10")
    chk("★3 反向（有事件却不跳变、非北交所）⇒ FAIL",
        (not d["ok"]) and "events_without_jump" in d["failures"], d["failures"])

    d = judge_reconcile(good_days, [{"ts_code": "920112.BJ", "date": "20261013",
                                     "factor_ratio": 1.0, "bj": True}], _L0,
                        min_step=0.0005, window=["20261012", "20261013"], scope="recent:10")
    chk("★4 反向的北交所项 ⇒ 单列一桶、**不**计入 failures，但条数与理由照报",
        d["ok"] and len(d["reverse_bj"]) == 1 and "北交所反向项 1 起" in d["bj_note"],
        d["bj_note"][:60])

    # ★4b（2026-10-23 修假阳的回归）：每股派息 < 0.005 元在整分价上被 2 位小数圆整吃掉
    #      ⇒ 参考价不变 ⇒ 因子不跳是**正确行为**，不许再判"除权未被处理"。
    #      实例 300215.SZ@20261023（派 0.0035 @ 前收 6.01 → 6.0065 → 6.01）。
    chk("★4b 实质调整判定：派息 < 0.005 元不算实质调整；≥0.005 或带送/配 ⇒ 仍算",
        _material_adjust(0.0035, 0, 0) is False
        and _material_adjust(0.005, 0, 0) is True
        and _material_adjust(0.0100, 0, 0) is True
        and _material_adjust(0.0, 0.4, 0.0) is True
        and _material_adjust(0.0, 0.0, 3.0) is True,
        (_material_adjust(0.0035, 0, 0), _material_adjust(0.005, 0, 0)))

    d = judge_reconcile(good_days, [], {**_L0, "rc": 1, "failed": 3,
                                        "failed_codes": ["600000.SH"]},
                        min_step=0.0005, window=["20261012", "20261013"], scope="recent:10")
    chk("★5 台账最近一次全量取数有失败 ⇒ FAIL（取数失败对数据级对账不可见）",
        (not d["ok"]) and "last_full_run_fetch_failed" in d["failures"], d["failures"])

    d = judge_reconcile(good_days, [], {"checked": False, "why": "无台账"},
                        min_step=0.0005, window=["20261012", "20261013"], scope="recent:10")
    chk("★5b 台账读不到 ⇒ 不因此判红（但 stopped=未核，会打印出来）",
        d["ok"] and d["ledger"]["checked"] is False, d["failures"])

    # 台账路径正本漂移守卫（两处各写一份 = 元审查病根 ⑦，用断言钉住）
    try:
        import sys as _s2, pathlib as _p2
        _s2.path.insert(0, str(_p2.Path(__file__).resolve().parents[1] / "落地"))
        from 复权因子xdxr import LEDGER_PATH as _LP
        chk("★6 台账路径与正本（复权因子xdxr.LEDGER_PATH）一致",
            _p2.Path(XDXR_LEDGER_FALLBACK) == _p2.Path(_LP),
            f"{XDXR_LEDGER_FALLBACK} vs {_LP}")
    except Exception as e:                                   # noqa: BLE001
        chk("★6 台账路径与正本一致", False, f"import 正本失败：{type(e).__name__}: {e}")
    chk("★7 阈值口径：0.05%（覆盖最小真实案例；原 5% 档对 66 起全盲、全年只看得见 23/100）",
        abs(RECONCILE_MIN_STEP - 0.0005) < 1e-12)

    print("落地前门禁 自检：" + ("全部通过" if ok else "有 FAIL"))
    return 0 if ok else 1


# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("落地前门禁")
_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）


def _print_reconcile(d: dict) -> None:
    print(f"xdxr 因子 × 事件 逐日对账：{'PASS' if d['ok'] else 'FAIL'}  "
          f"（窗口 {d['window'][0]} ~ {d['window'][1]}，scope={d['scope']}，"
          f"阈值 {d['min_step']:.4%}，{d['days_checked']} 个交易日）")
    print(f"  跳变合计 {d['jumps_total']} / 事件合计 {d['events_total']} / "
          f"**跳变无事件 {d['unexplained_total']}** / 反向 {d['reverse_total']}"
          f"（其中北交所 {len(d['reverse_bj'])}）")
    for row in d.get("day_rows") or []:
        if row["jumps"] or row["events"]:
            print(f"    {row['date']}  跳变 {row['jumps']:>4}  事件 {row['events']:>4}  "
                  f"缺 {len(row['jumps_no_event']):>3}")
    for x in d["unexplained"][:40]:
        print(f"    ✗ {x['date']} {x['ts_code']:<11} 因子×{x['factor_ratio']}（事件表无此日事件）")
    if len(d["unexplained"]) > 40:
        print(f"    … 另有 {len(d['unexplained'])-40} 起（--json 取全量）")
    for x in d["reverse_other"][:20]:
        print(f"    ✗ 反向 {x['date']} {x['ts_code']:<11} 因子×{x['factor_ratio']}"
              f"（有事件却不跳变 ⇒ 除权未被处理）")
    if d["bj_note"]:
        print("    · " + d["bj_note"])
    if d.get("zero_adjust_events"):
        print(f"    · 无实质调整事件（三项皆 0，**或**每股派息 < {_MATERIAL_MIN_DIV} 元被 2 位小数"
              f"圆整吃掉 ⇒ 本就不该跳变，只报不判）"
              f" {len(d['zero_adjust_events'])} 起："
              f"{[x['ts_code'] + '@' + x['date'] for x in d['zero_adjust_events'][:6]]}")
    lg = d["ledger"]
    print(f"  取数台账：{'已核' if lg.get('checked') else '未核'}"
          + (f"（{lg.get('ts')} {lg.get('mode')} rc={lg.get('rc')} 失败={lg.get('failed')}）"
             if lg.get("checked") else f"（{lg.get('why')}）"))
    if d["failures"]:
        print(f"  判红项：{d['failures']}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(add_help=True, description="落地前门禁（批次写入前的通用判据）")
    ap.add_argument("--self-test", action="store_true", help="判据自检（含正反例，不连库）")
    ap.add_argument("--parquet", help="待判读的批次 parquet")
    ap.add_argument("--spec", help="spec json（未知键即拒）")
    ap.add_argument("--dataset", default="generic", choices=sorted(SPEC_DEFAULTS))
    ap.add_argument("--complete", action="store_true", help="声明本次拉取完整（不传即拒）")
    ap.add_argument("--declared", help="声明区间 start,end（YYYYMMDD）")
    ap.add_argument("--prev-close", help="上一交易日收盘价 json 文件 {code: close}（原始价）")
    ap.add_argument("--events", help="除权除息事件 json 文件 [[code, YYYYMMDD], ...]（原始价模式豁免）")
    ap.add_argument("--factor-scan", action="store_true", help="全库因子链一致性扫描（需 lake）")
    ap.add_argument("--xdxr-reconcile", action="store_true",
                    help="★ 因子跳变 × 事件表逐日对账（需 lake；窗口内零容忍，rc 可红）")
    ap.add_argument("--days", type=int, default=RECONCILE_DAYS,
                    help=f"对账窗口 = 最近 N 个交易日（缺省 {RECONCILE_DAYS}）")
    ap.add_argument("--min-step", type=float, default=RECONCILE_MIN_STEP,
                    # ⚠️ argparse 会把 help 文本再走一遍 `% params`，**最终字符串**里必须是 `%%`；
                    # 所以在 f-string 里直接写 `%%`（f-string 不处理 %），别用 `"%.4f%%" % x`
                    # —— 那会先塌成单个 `%` 再被 argparse 当格式符（2026-10-20 F5 抓到两轮）。
                    help=f"因子跳变阈值（缺省 {RECONCILE_MIN_STEP * 100:.4f}%%）")
    ap.add_argument("--all-history", action="store_true", help="对账扫全史（慢；默认只扫窗口）")
    ap.add_argument("--json", action="store_true", help="机器接口（envelope schema=1）")
    args = ap.parse_args(argv)
    cmd = "gate"

    # `--self-test` 与真判据可**同时**给（`门禁.py` 一行就能把两者挂进同一域）：
    # 自检不过先返 1；两条都跑完取"有红即红"。
    rc_self = None
    if args.self_test:
        rc_self = _self_test()
    if args.xdxr_reconcile:
        try:
            d = xdxr_reconcile(days=args.days, min_step=args.min_step,
                               all_history=args.all_history)
        except Exception as e:                                        # noqa: BLE001
            print(json.dumps({"schema": SCHEMA, "ok": False, "command": "xdxr-reconcile",
                              "error": {"code": "error", "message": str(e)[:400]}},
                             ensure_ascii=False) if args.json else f"error: {e}")
            return 3
        if args.json:
            print(json.dumps({"schema": SCHEMA, "ok": d["ok"], "command": "xdxr-reconcile",
                              "data": d}, ensure_ascii=False))
        else:
            _print_reconcile(d)
        return 0 if (d["ok"] and rc_self in (None, 0)) else 1
    if rc_self is not None:
        return rc_self

    if args.factor_scan:
        try:
            hits = fake_jumps()
        except Exception as e:                                        # noqa: BLE001
            print(json.dumps({"schema": SCHEMA, "ok": False, "command": "factor-scan",
                              "error": {"code": "error", "message": str(e)[:400]}},
                             ensure_ascii=False) if args.json else f"error: {e}")
            return 3
        t10 = [h for h in hits if h["t10_visible"]]
        data = {"schema": SCHEMA, "command": "factor-scan", "hits": hits,
                "count": len(hits), "t10_visible": len(t10), "blind_spot": len(hits) - len(t10)}
        if args.json:
            print(json.dumps({"schema": SCHEMA, "ok": True, "command": cmd, "data": data},
                             ensure_ascii=False))
        else:
            print(f"因子链一致性：假跳变 {len(hits)} 例（T10 看得见 {len(t10)} / 盲区 {len(hits)-len(t10)}）")
            for h in hits[:20]:
                print(f"  {h['ts_code']:<11} {h['prev_date']}→{h['date']}  因子×{h['factor_ratio']:.4f}"
                      f"  原始价×{h['raw_ratio']:.4f}  后复权×{h['adj_ratio']:.4f}"
                      f"{'  [T10 可见]' if h['t10_visible'] else ''}")
        return 0

    if not args.parquet:
        msg = "缺少 --parquet（或 --self-test / --factor-scan）"
        if args.json:
            print(json.dumps({"schema": SCHEMA, "ok": False, "command": cmd,
                              "error": {"code": "bad_args", "message": msg}}, ensure_ascii=False))
        else:
            print("bad_args: " + msg)
        return 2

    try:
        import pandas as pd
        df = pd.read_parquet(args.parquet)
    except Exception as e:                                            # noqa: BLE001
        print(("bad_args: " if isinstance(e, (FileNotFoundError, ValueError)) else "error: ") + str(e)[:300])
        return 2 if isinstance(e, (FileNotFoundError, ValueError)) else 3
    try:
        spec = load_spec(args.spec, args.dataset)
    except Exception as e:                                            # noqa: BLE001
        print("bad_args: " + str(e)[:300])
        return 2
    declared = None
    if args.declared:
        parts = [s.strip() for s in args.declared.split(",")]
        if len(parts) != 2:
            print("bad_args: --declared 须为 start,end")
            return 2
        declared = (parts[0], parts[1])
    prev = json.loads(open(args.prev_close, encoding="utf-8").read()) if args.prev_close else None
    ev = {tuple(x) for x in json.loads(open(args.events, encoding="utf-8").read())} if args.events else set()
    rep = gate_batch(df, spec, complete=args.complete, declared=declared, prev_close=prev, events=ev)
    if args.json:
        print(json.dumps({"schema": SCHEMA, "ok": rep.ok, "command": cmd,
                          "data": rep.to_dict()}, ensure_ascii=False))
    else:
        print(f"落地前门禁 [{args.parquet}]  {'PASS' if rep.ok else 'FAIL'}  "
              f"（{len(rep.items)} 项判据，失败 {len(rep.failures)}）")
        for i in rep.items:
            print(("  ✓ " if i["ok"] else "  ✗ ") + f"{i['name']:<20}{i['message']}")
    return 0 if rep.ok else 1


if __name__ == "__main__":
    sys.exit(main())
