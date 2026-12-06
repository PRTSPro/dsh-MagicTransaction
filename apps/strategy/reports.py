# -*- coding: utf-8 -*-
"""回测产物存放规范 —— 命名与落盘正本（对齐 CHESHI `backtest_reports` 规则并适配本仓）。

**命名正本 = 本模块 build_run_dir_name / parse_run_dir_name；改命名先改这里。**

产物区（默认）: `E:\\A-data\\报告\\回测\\<策略名>\\<运行时刻>_<区间起>-<区间止>_<模式>\\`
- 运行时刻 = 报告生成时间（`YYYYMMDD_HHMMSS`，字典序即时间序）
- 区间 = **实际交易日首末**（与 metrics.json 的 start/end 一致）
- 模式 ∈ `full` | `rolling` | `signal`

每轮目录固定文件（9 件）:
    metrics.json            机器接口（run 元数据 + perf/stats/manage）
    run.json                run 元数据摘录（检索快取，内容 = metrics.json 的 run 段）
    report.md               人读报告（绩效表 + 参数 + 池指纹 + 数据窗口）
    trades.json             成交明细
    equity_curve.csv        权益曲线
    benchmark_curve.csv     基准曲线（date,equal_weight[,index_<代码>]：同池等权 buy&hold
                            + 指数收盘归一（指数日线库 ducklake_idx，2026-09-29 由
                            index.duckdb 迁入，旧库留作回滚；缺省沪深300；价格指数不含分红），
                            文件头注明）
                            🔴 **列语义（DEF-20261025-05）**：`equal_weight`（无指数库时列名
                            沿用历史兼容名 `return`）是**「区间首日归一的累计收益」**
                            = 该行同池等权净值 − 1，**不是逐行收益、不可连乘**
                            （`(1+列).cumprod()` 会算出 inf / 51 万倍这种假数）。
                            画图/比较直接用该列；算日收益先还原成净值再两两相除
                            （`diagnose.residual` / `verify` 已按此还原）。
                            文件头第 1 行即写明该语义（判据钉在
                            `工作区\\缺陷单清理_20261026\\bench-fix\\判据_基准口径.py`）。
    performance.png         绩效曲线图（策略 vs 基准，区间首日归一；matplotlib 缺失则跳过）
    decisions_final.parquet 决策序列（复核核心；含 qty/frac/note）
    state/                  **终态 manage 状态（真实本金）**：trades/positions/equity
                            + equity_bar（bar 级权益；P3，DEF-20261204-05）
                            + README/state_check（equity↔csv 最大相对差、positions 空年）
                            —— 旧版才回退 out_dir/manage_state 幻想试跑态（README 会标注）

批量/调试产物: `<策略名>\\_debug\\<批次>\\`（下划线机制目录，检索不展示，可整体删）
策略级结论正本: `<策略名>\\NOTES.md`
检索: `python -m strategy runs list [策略名] [--json]`

规范正本（人读）: `.agents\\docs\\回测产物规范.md`（tracked）；产物区 README 由本模块自动写。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

# 域注册表（2026-10-18 task-3 阶段 2）：报告的"按市场分块 / 年化天数兜底"改读表声明，
# 不再在产物层写 `str(market) == "crypto"` 这类字面量（口径单一来源 = sources.DOMAINS）。
from .sources import DEFAULT_DOMAIN, market_spec

__all__ = ["DEFAULT_ROOT", "SAMPLE_ROLES", "build_run_dir_name", "build_sample_block",
           "parse_run_dir_name", "write_run_artifacts", "list_runs", "ensure_root_readme"]

#: `metrics.sample.role` 的**值域**（DEF-20261022-09，2026-10-22）。
#:
#: 为什么必须有这个段：产物层此前**没有任何东西**说明"这段数据是拿来调参的还是拿来验证的"
#: ⇒ 生产模式把 W1（训练）与 W2（**完全落在 W1 内部**的第二窗口）当成"训练+验证"，在同一批
#: 数据上试了 10 个 score_pow × 7 个 short_lev 之后宣布"两窗口同向"，产出"定稿 v2"；
#: 事后用 `strategy sweep` 正规切分才发现 IS 段夏普 0.4762 vs 基线 0.6197 ⇒ 定稿撤回。
#: 若产物层在写报告那一刻就强制标段，这次错误会被它自己的字面标注拦住。
#:
#: - `in_sample`      = 该段读数**参与过**选参（sweep 的 train 组 / walk-forward 的 IS 折）；
#: - `out_of_sample`  = 该段读数**未参与**选参（sweep 的 OOS 组 / walk-forward 的 OOS 折）；
#: - `unsegmented`    = 手工 `strategy backtest` 的**诚实缺省**：管线无从知道使用者的行为
#:   （这段到底有没有被拿去试参数），所以它不给"已验证"的暗示，也不假装知道。
SAMPLE_ROLES: tuple[str, ...] = ("in_sample", "out_of_sample", "unsegmented")

DEFAULT_ROOT = r"E:\A-data\报告\回测"
INDEX_DB = r"E:\A-data\ducklake_idx"     # 指数日线库（2026-09-29 DuckLake 化：catalog.db + parquet 数据）
# 旧单体库 E:\A-data\index.duckdb 保留作回滚（_index_curve 仍认 *.duckdb 路径形态）
DEFAULT_INDEX = "000300.SH"              # 缺省指数基准：沪深300（库内无中证800/000906）
_RUN_RE = re.compile(r"^(\d{8}_\d{6})_(\d{8})-(\d{8})_(full|rolling|signal)$")
_LEGACY_RE = re.compile(r"^(\d{8}_\d{6})_(full|rolling|signal)$")


def _write_text_atomic(path: Path, text: str) -> None:
    """原子落盘（`.tmp` + `os.replace`）—— 2026-10-21 审查 **B8**。

    修前是一路 `Path.write_text(...)` 直写：中途抛错/磁盘满/进程被杀会留下**半截
    JSON / CSV**。产物是复现凭据，读到半截文件的人得到的是"这轮跑过"的错觉
    （JSON 至少会报错，CSV 会静默少行 —— 后者才是真坑）。
    """
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="")
    os.replace(tmp, path)


def build_run_dir_name(when: datetime, start: str, end: str, mode: str) -> str:
    """`<运行时刻>_<区间起>-<区间止>_<模式>`（区间为 YYYYMMDD 实际交易日首末）。"""
    if mode not in ("full", "rolling", "signal"):
        raise ValueError(f"模式须为 full|rolling|signal：{mode}")
    return f"{when:%Y%m%d_%H%M%S}_{start}-{end}_{mode}"


def parse_run_dir_name(name: str) -> dict | None:
    """反解运行目录名；兼容旧式 `<时刻>_<模式>`（CHESHI 同规：旧名不迁移只兼容）。"""
    m = _RUN_RE.match(name)
    if m:
        return {"when": m.group(1), "start": m.group(2), "end": m.group(3), "mode": m.group(4)}
    m = _LEGACY_RE.match(name)
    if m:
        return {"when": m.group(1), "start": None, "end": None, "mode": m.group(2)}
    return None


def _sha256_file(path: str | os.PathLike, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(chunk), b""):
            h.update(b)
    return h.hexdigest()


def _norm_iso(s: str) -> str:
    """YYYYMMDD / YYYY-MM-DD → YYYY-MM-DD（SQL 内与 CAST(time AS VARCHAR) 同格式比较）。

    2026-09-24 review 实测：run_meta 的区间是无横线格式（目录名口径），直接进 SQL
    字符串比较会把 '2024-…' 全滤掉（'-' < '0'）——官方首跑丢过 2024 全年，教训固化在此。
    """
    s = str(s).replace("-", "")
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}" if len(s) == 8 else s


def build_sample_block(sample: dict | None, start: str | None = None,
                       end: str | None = None) -> dict:
    r"""`metrics.json` 的 `sample` 段（**单一来源**：产物层与 sweep/rolling 都走这里）。

    形状（缺陷单 DEF-20261022-09 §5 定的口径，只增不改）::

        {"role": "in_sample" | "out_of_sample" | "unsegmented",
         "segment": {"start": "YYYYMMDD", "end": "YYYYMMDD"},
         "source": "sweep_train" | "sweep_oos" | "rolling_is" | "rolling_oos" | "manual"}

    缺省（`sample=None`）= `unsegmented` + `source=manual` + 区间取本轮产物区间 ——
    这正是"手工 backtest 无法自动知道这段是不是被拿来调参"的诚实缺省：它不解决问题，
    但把"未验证"变成**显式状态**（此前是"什么都没写"，读者默认当验证结果）。

    `role` 越界 ⇒ `ValueError`（不静默降级成 unsegmented：那会把"填错了"伪装成"没分段"）。
    """
    s = dict(sample or {})
    role = str(s.get("role") or "unsegmented")
    if role not in SAMPLE_ROLES:
        raise ValueError(f"sample.role 须 ∈ {list(SAMPLE_ROLES)}，得到 {role!r}")
    seg = dict(s.get("segment") or {})
    _s = seg.get("start") or start
    _e = seg.get("end") or end
    return {
        "role": role,
        "segment": {"start": _norm_iso(_s) if _s else None, "end": _norm_iso(_e) if _e else None},
        "source": str(s.get("source") or "manual"),
    }


def _sample_banner(blk: dict) -> list[str]:
    """报告顶部**一段话**说清"这段读数能不能当验证证据"（人读层，别让读者靠猜）。"""
    role = str(blk.get("role") or "unsegmented")
    seg = blk.get("segment") or {}
    _span = (f"{seg.get('start')} ~ {seg.get('end')}"
             if seg.get("start") and seg.get("end") else "区间未记录")
    src = blk.get("source") or "manual"
    if role == "in_sample":
        return [f"> 📍 **段标注：in_sample（训练段；source={src}）**　{_span} —— "
                "本段读数**参与过**选参，**不是**验证证据（只能说明'拟合得怎样'）。"]
    if role == "out_of_sample":
        return [f"> 📍 **段标注：out_of_sample（样本外；source={src}）**　{_span} —— "
                "本段读数**未参与**选参，可作为验证证据（引用时请写明段来源）。"]
    return [f"> ⚠️ **未分段（sample.role=unsegmented；source={src}）**　{_span} —— "
            "手工回测**不知道**这段数据是否被用于调参 ⇒ 该读数**不得**当作「已验证」的证据；"
            "要 IS/OOS 请用 `python -m strategy sweep`（口径见 `.agents\\docs\\回测产物规范.md`）。"]


def _benchmark_curve(bars_path: str, start: str, end: str) -> tuple[list[tuple[str, float]], str]:
    """同池等权 buy&hold 基准曲线 + 口径标注（不是指数 —— 文件头注记，避免误读）。

    🔴 2026-10-07：`universe_mode="daily"` 的 bars 带 `in_universe` 列时**只算当日成分**
    —— 此前把并集里「当天不在池」的票也等权算进去，基准与策略实际可投范围不一致
    （实测 b2_lowvol 两月窗口：并集口径 -2.44% vs 逐日成分 -2.41%）。无该列 → 全量（既有行为）。
    返回 `(rows, basis)`：rows = [(日期, 累计收益)]；basis = 口径文字（进产物与报告）。
    """
    import duckdb
    start, end = _norm_iso(start), _norm_iso(end)
    bp = bars_path.replace(chr(39), chr(39) * 2)
    con = duckdb.connect(":memory:")
    try:
        cols = [r[0] for r in con.execute(
            f"DESCRIBE SELECT * FROM read_parquet('{bp}')").fetchall()]
        daily = "in_universe" in cols
        flt = "AND in_universe" if daily else ""
        rows = con.execute(
            f"""SELECT CAST(time AS VARCHAR) t, avg(close / first_close) - 1 AS r FROM (
                  SELECT ts_code, time, close,
                         first(close) OVER (PARTITION BY ts_code ORDER BY time) AS first_close
                  FROM read_parquet('{bp}')
                  -- ⚠️ substr(...,1,10)：`time` 是 "YYYY-MM-DD 00:00:00"、end 归一是
                  -- "YYYY-MM-DD" ⇒ 整串 `<=` 会滤掉**最后一天整根**（P0-1b，2026-10-16）
                  WHERE substr(CAST(time AS VARCHAR), 1, 10) >= '{start}'
                    AND substr(CAST(time AS VARCHAR), 1, 10) <= '{end}'
                    {flt}
                ) GROUP BY 1 ORDER BY 1""").fetchall()
    finally:
        con.close()
    basis = "同池等权（逐日成分 in_universe）" if daily else "同池等权（bars 全量/并集）"
    return [(r[0][:10], round(float(r[1]), 6)) for r in rows], basis


def _benchmark_daily_ew(bars_path: str, start: str, end: str,
                        gran: dict | None = None) -> tuple[float | None, str]:
    """**第二基准**：当日成分的**日度等权再平衡**（2026-10-11 新增；与 buy&hold 并列，不是替代）。

    为什么需要（本轮两次踩到）：`_benchmark_curve` 的 buy&hold 口径是"窗口内**首次成为成员时**
    的收盘锚定"⇒ **锚点随窗口变** —— 全窗 run 的曲线**不能截段当子窗基准**（实测同一段：
    全窗截段 +4.2% vs 子窗 run +41.9%），而"日度等权再平衡"是**不随窗口变**的对照口径
    （也是更保守、更接近"随机等权持有池"的基准）。两个都报，避免"换个基准就翻案"。

    口径：逐日取当日成分（bars.in_universe；无该列 = 并集）中**当日与前一日都有价**的标的，
    等权持有当日**后复权**收益 r_i = close[t]/close[t−1] − 1，组合日收益 = mean(r_i)，
    累计 = Π(1+r) − 1。只出标量（不出曲线 —— 曲线语义与 buy&hold 不同，避免误读）。
    """
    import duckdb
    start, end = _norm_iso(start), _norm_iso(end)
    bp = bars_path.replace(chr(39), chr(39) * 2)
    con = duckdb.connect(":memory:")
    try:
        cols = [r[0] for r in con.execute(
            f"DESCRIBE SELECT * FROM read_parquet('{bp}')").fetchall()]
        daily = "in_universe" in cols
        flt_d = "AND in_universe" if daily else ""      # 成员条件用在**取 lag 之后**的聚合里
        _uni_col = "in_universe" if daily else "TRUE AS in_universe"
        v = con.execute(
            f"""WITH x AS (
                    SELECT ts_code, time, close, {_uni_col},
                           lag(close) OVER (PARTITION BY ts_code ORDER BY time) AS p
                    FROM read_parquet('{bp}')      -- 全量：lag 必须跨**连续交易日**算
                ), d AS (   -- 🔴 成员过滤只能在**取 lag 之后**：若先过滤再 lag，"前一日"会跨过
                            --    掉出池的日子 ⇒ 把整段缺席期的涨跌算成**一天**的收益（实测同一 run
                            --    +201.0% vs 正确的 +81.9%）。同"滚动窗跨缺口"缺陷类。
                    SELECT time, avg(close / nullif(p, 0) - 1.0) AS r
                    FROM x WHERE p IS NOT NULL AND close IS NOT NULL {flt_d}
                    GROUP BY 1
                ), w AS (   -- 必须先按窗口过滤**再**累计：bars 文件含预热段（bars_start 早于 start），
                            -- 若把日期过滤放在累计之后，算出的是"从 bars 文件起点起"的累计
                            -- （实测同一 run：+237.8% vs 正确的 +81.9%）
                            -- ⚠️ 用 substr(...,1,10) 比日期（**不是整串比较**）：`time` 是
                            -- "YYYY-MM-DD 00:00:00" 而 end 归一后是 "YYYY-MM-DD"
                            -- ⇒ 整串 `<=` 会把**区间最后一天整根滤掉**（实测合成用例
                            -- −70% 被算成 −40%）。2026-10-16 P0-1b。
                    SELECT time, r FROM d
                    WHERE substr(CAST(time AS VARCHAR), 1, 10) >= '{start}'
                      AND substr(CAST(time AS VARCHAR), 1, 10) <= '{end}'
                ), c AS (
                    SELECT time, exp(sum(ln(greatest(1.0 + r, 0.000001)))
                                     OVER (ORDER BY time)) AS cum FROM w
                )
                -- 🔴 **区间收益 = 曲线末值**（2026-10-16 生产模式验收 P0-1 修）：
                --   原先写 `max(cum) - 1.0`（**区间峰值**），与并列的 buy&hold/指数基准
                --   （`_curve_final` = 末值）**口径不一致**，且峰值常常落在区间开头几天
                --   ⇒ 该字段退化成"区间前几天的表现"，**与区间长度无关、跨 run 完全不可比**。
                --   实测（同一 bars/窗口）：峰值 +10.8766% vs 末值 **−69.9303%**，
                --   差 **80.81pct**，峰值日 = 区间第 3 天（2025-01-06）——足以把策略定性翻案。
                --   要峰值语义请另开字段（如 `pool_equal_weight_daily_peak`），别挤占"区间收益"。
                SELECT cum - 1.0 FROM c ORDER BY time DESC LIMIT 1""").fetchone()
    finally:
        con.close()
    basis = ("当日成分日度等权再平衡（逐日成分 in_universe）" if daily
             else "当日成分日度等权再平衡（bars 全量/并集）")
    # 🔴 DEF-20261023-09（2026-10-26）：**本函数的 lag/GROUP BY 走的是 bar 粒度**，
    #    所以"日度"这三个字只在**日线 bars** 上成立。分钟级 bars 上它等价于
    #    「逐 bar 横截面等权再平衡 × bars/日 次」（实测 5m：−35.48% vs 按日归并 −43.93%，
    #    差 8.45pct）—— 文案必须随粒度变，否则消费方会把它当日度基准直接用。
    #    **读数在本轮一个都没动**（换算法 = 历史结论不可比，须老板拍板）：
    #    这里只改措辞 + 另给按日归并的新字段 `pool_equal_weight_daily_true`。
    if _gran_of(gran, bars_path, start, end)["sub_daily"]:
        _g = _gran_of(gran, bars_path, start, end)
        basis = ("当日成分**逐 bar** 横截面等权再平衡（"
                 + ("逐日成分 in_universe" if daily else "bars 全量/并集")
                 + f"；bars 粒度≈{_g['bars_per_day']:g} 根/标的/日 ⇒ **非日度口径**，"
                 "跨 run 不可与日度基准比较；日度口径见 pool_equal_weight_daily_true）")
    return (round(float(v[0]), 6) if v and v[0] is not None else None), basis


#: 基准表里的**固定标签**（不含粒度的那些）。`pool_equal_weight_daily` 的标签随粒度变，
#: 见 [`_bench_label`]。
_BENCH_LABELS: dict[str, str] = {
    "pool_equal_weight": "同池等权 buy&hold（锚定首日成分）",
    "pool_equal_weight_daily": "同池等权**日度再平衡**",
    # DEF-20261023-09：分钟级 run 上旧字段是**逐 bar**口径，这个才是日度
    "pool_equal_weight_daily_true": "同池等权**日度再平衡（按日归并）**",
}


def _bench_label(key: str, val: dict | None) -> str:
    """基准表的**标签**（报告 `report.md` 的左列）—— 旧字段的标签必须随 bars 粒度变。

    DEF-20261023-09（2026-10-27 补）：`basis` 列早在 10-26 就随粒度如实写了（`_benchmark_daily_ew`
    在 sub-daily bars 上会写"逐 bar … 非日度口径"），但**左列标签写死**「同池等权**日度再平衡**」
    ⇒ 只看左列的人（包括只扫表格的 Agent）仍会把它当日度基准用，等于文案缺陷只修了一半。
    这里让标签读同一个 `basis`：它说"非日度"就换标签，**读数一个都不动**。
    """
    bl = _BENCH_LABELS.get(key, f"指数 {key.replace('index_', '')}")
    if key == "pool_equal_weight_daily" and "非日度" in str((val or {}).get("basis") or ""):
        return "同池等权**逐 bar 再平衡**（⚠️ 非日度口径；日度口径见 *_true）"
    return bl


#: 三域 `stats` 的**分叉键**（DEF-20261026-12，2026-10-27 读侧归一）。
#:
#: 实测（存量 4,000+ run 的 `metrics.stats` 键并集，按生效 bars 分域）：A 股/ETF 写
#: `sells`（卖出笔数），加密（333 份）/期货（8 份）写 `closes` —— **同一个量两个名字**，
#: 而报告层原先按 A 股键名读 ⇒ 非 A 股域一律读到 0/缺键（静默错）。
#: 这里的口径：**只加键、不改义**（老键原样留着，一个比特不动），把规范名与来源一起写进
#: 新块 `stats_norm`，让下游（人读/Rust/Agent）不必猜域。
STATS_ALIASES: dict[str, tuple[str, ...]] = {
    "sells": ("sells", "closes"),
    "holds": ("holds",),                  # 只有期货域有：保持/续持笔数
}

#: `stats.decisions` 在三个域**语义不同**（同一个键名，三种含义）—— 跨域对比前必须知道：
#:   · A 股/ETF：trades + rejects（成交笔数 + 拒单笔数）
#:   · 加密：`decisions_real`（引擎实际收到的决策条数）
#:   · 期货：`decisions_total`（同上，键名不同）
#: 这条**不能在 Python 侧"修好"**：读数在引擎里，改的是 Rust 的装配（DEF-20261026-12 §5.2）。
#: 能做的是**别让它静默**：给 `decisions_semantics` 一句人话，并显式标注"不可跨域比"。
STATS_DECISIONS_SEMANTICS: dict[str, str] = {
    "ashare": "trades + rejects（成交笔数 + 拒单笔数）—— 不可与加密/期货的 decisions 直接比",
    "etf": "trades + rejects（成交笔数 + 拒单笔数）—— 不可与加密/期货的 decisions 直接比",
    "crypto": "decisions_real（引擎实收决策条数）—— 不可与 A 股/ETF 的 decisions 直接比",
    "fut": "decisions_total（引擎实收决策条数）—— 不可与 A 股/ETF 的 decisions 直接比",
}


def normalize_stats(stats: dict | None, domain: str | None) -> dict:
    """把三域 `stats` 的**分叉键**归一到规范名，返回可直接落产物的 `stats_norm` 块。

    - `sells`：取 `sells`（A股/ETF）或 `closes`（加密/期货），并记 `sells_source`；
    - `holds`：期货有、其它域**没有这个量** ⇒ `None`（显式"没有"比缺键可判读）；
    - `decisions`：原值透传；`decisions_semantics` 写明它在**本域**是什么意思。
    - `domain` 未知 ⇒ 语义写"未注册域"，不猜。

    ⚠️ 这是**只读派生块**：`stats` 一个键都不改、不改义（历史 run 的可比性不动）。
    """
    st = stats or {}
    dom = str(domain or "")
    out: dict = {}
    for canon, alias in STATS_ALIASES.items():
        val, src = None, None
        for a in alias:
            if st.get(a) is not None:
                val, src = st.get(a), a
                break
        out[canon] = val
        if src is not None:
            out[f"{canon}_source"] = src
    out["decisions"] = st.get("decisions")
    out["decisions_semantics"] = STATS_DECISIONS_SEMANTICS.get(
        dom, f"未注册域 {dom!r}：语义未知，别跨域比")
    return out


#: 基准「可信度」标注的阈值（DEF-20261023-02，2026-10-26）。
#:
#: 🔴 **只标注、不改算**：基准是结论尺子（老板的三条数值线全靠它），换算法 ⇒ 历史结论不可比。
#: 所以这里只回答两个原本无解的问题：① 曲线的一行是**几个**标的平均出来的？
#: ② 有没有哪一行是**单只/少数标的**把整个等权值拉出来的？读数一行都不动。
BENCH_MIN_SYMBOLS = 5          # 一行参与等权的有效标的数低于它 ⇒ 标「样本不足」
BENCH_STEP_OUTLIER = 0.50      # 相邻两行净值换算出的**真实单行收益**超过它 ⇒ 标异常
BENCH_OUTLIER_MAX = 20         # 明细最多列这么多行（报错是给人定位用的，不是把曲线再印一遍）


def _bars_granularity(bars_path: str, start: str, end: str) -> dict:
    """bars 的**粒度画像**（DEF-20261023-09）：这份 bars 是日线还是"日内多根"。

    为什么需要：`_benchmark_daily_ew`（以及 `_benchmark_curve`）的 SQL 都是"按 `time` 分组"
    —— 在日线 bars 上 `time` 就是"日"，在 5m/1m bars 上 `time` 是"分钟" ⇒ 同一个函数算出
    两个**不同口径**的数，而字段名与文案都写"日度"。判据就是这里：**当日是否出现多种时刻**。

    返回 `{'sub_daily', 'bars_per_day', 'days', 'codes', 'tods', 'rows'}`：
      · `sub_daily`：窗口内 `HH:MM:SS` 去重数 > 1（日线 bars 恒为 1，A 股/加密/期货日线都是）；
      · `bars_per_day`：**每标的**每个交易日的行数（= 行数 / 交易日数 / 标的数）——
        日线 bars = 1，5m = 288，1m = 1440。文案里的"≈N 根/日"直接用它（不拿总行数糊人）。
    """
    import duckdb
    start, end = _norm_iso(start), _norm_iso(end)
    bp = bars_path.replace(chr(39), chr(39) * 2)
    con = duckdb.connect(":memory:")
    try:
        r = con.execute(
            f"""SELECT count(*), count(DISTINCT CAST(time AS DATE)),
                       count(DISTINCT ts_code),
                       count(DISTINCT substr(CAST(time AS VARCHAR), 12, 8))
                FROM read_parquet('{bp}')
                WHERE substr(CAST(time AS VARCHAR), 1, 10) >= '{start}'
                  AND substr(CAST(time AS VARCHAR), 1, 10) <= '{end}'""").fetchone()
    finally:
        con.close()
    n, days, codes, tods = (int(x or 0) for x in r)
    _bpd = (n / days / codes) if (days and codes) else 0.0
    return {"sub_daily": tods > 1, "bars_per_day": _bpd,
            "days": days, "codes": codes, "tods": tods, "rows": n}


def _gran_of(gran: dict | None, bars_path: str, start: str, end: str) -> dict:
    """取粒度画像：调用方已算过就复用（一次 run 只查一次），否则现算（直调/测试路径）。"""
    return gran if gran is not None else _bars_granularity(bars_path, start, end)


def _benchmark_daily_ew_true(bars_path: str, start: str, end: str,
                             gran: dict | None = None) -> tuple[float | None, str]:
    """**按日归并**后的"当日成分日度等权再平衡"（DEF-20261023-09，2026-10-26 新增）。

    与 `_benchmark_daily_ew` 的**唯一**差别：先按 `(ts_code, 自然日)` 归并取**当日末价**，
    再在**日**粒度上做 `lag` / 横截面平均。所以：
      · **日线 bars 上两者逐位相同**（每标的每日只有一行）—— 判据钉住（不许出现"修口径
        把日线 run 也改了"的连坐）；
      · **分钟级 bars 上不同**：旧实现是逐 bar 再平衡（一天 288 次），本函数才是承诺的"日度"。

    ⚠️ 为什么**保留旧字段不动**：基准是结论尺子，换算法 = 历史 run 的读数变了（老板三条
    数值线全靠它）。本轮只**新增**本字段 + 改文案，读数切换须老板拍板（缺陷单 §建议动作
    给的就是"第三字段"这条兼容路径）。
    """
    import duckdb
    start, end = _norm_iso(start), _norm_iso(end)
    bp = bars_path.replace(chr(39), chr(39) * 2)
    con = duckdb.connect(":memory:")
    try:
        cols = [r[0] for r in con.execute(
            f"DESCRIBE SELECT * FROM read_parquet('{bp}')").fetchall()]
        daily = "in_universe" in cols
        # 成员条件同样**只能用在取 lag 之后**（同 `_benchmark_daily_ew` 的教训）：
        # 日内若该列有抖动，按"当日曾经是成员"归并（bool_or）—— 成员是按日定义的量。
        _uni_agg = "bool_or(in_universe) AS u" if daily else "TRUE AS u"
        flt_d = "AND u" if daily else ""
        v = con.execute(
            f"""WITH x AS (
                    SELECT ts_code, CAST(time AS DATE) d,
                           arg_max(close, time) AS c,          -- 当日**末价**（日线 bars 上就=close）
                           {_uni_agg}
                    FROM read_parquet('{bp}')
                    WHERE close IS NOT NULL
                    GROUP BY 1, 2
                ), y AS (
                    SELECT ts_code, d, c, u,
                           lag(c) OVER (PARTITION BY ts_code ORDER BY d) AS p
                    FROM x
                ), z AS (
                    SELECT d, avg(c / nullif(p, 0) - 1.0) AS r
                    FROM y WHERE p IS NOT NULL AND c IS NOT NULL {flt_d}
                    GROUP BY 1
                ), w AS (   -- 先按窗口过滤**再**累计（bars 可能带预热段；同 P0-1b 的教训）
                    SELECT d, r FROM z
                    WHERE d >= CAST('{start}' AS DATE) AND d <= CAST('{end}' AS DATE)
                ), cm AS (
                    SELECT d, exp(sum(ln(greatest(1.0 + r, 0.000001)))
                                  OVER (ORDER BY d)) AS cum FROM w
                )
                -- 区间收益 = 曲线末值（不是峰值；2026-10-16 P0-1 的口径）
                SELECT cum - 1.0 FROM cm ORDER BY d DESC LIMIT 1""").fetchone()
    finally:
        con.close()
    _g = _gran_of(gran, bars_path, start, end)
    _mem = "逐日成分 in_universe" if daily else "bars 全量/并集"
    basis = (f"当日成分日度等权再平衡（**按日归并** bars：取当日末价；"
             f"bars 粒度≈{_g['bars_per_day']:g} 根/标的/日；{_mem}）")
    return (round(float(v[0]), 6) if v and v[0] is not None else None), basis


def _benchmark_curve_quality(bars_path: str, start: str, end: str,
                             rows: list) -> dict | None:
    """基准曲线的**可信度标注**（DEF-20261023-02，2026-10-26）—— 只增字段，不动读数。

    缺陷单的现象描述（"2024-03-13 单日 +100.86%、累计 51 万倍"）实测是**列语义误读**
    （`return` 列是首日归一累计收益，见 DEF-20261025-05）：按净值换算后该 run 的真实单日
    收益最大 **+49.15%**、全段连乘 **−17.65%**（= `metrics.benchmarks` 的末值），并不存在
    "+100%/日"。但缺陷单指出的**信息缺口是真的**：曲线不告诉你"这一行是几个标的平均出来的"
    ⇒ 池很小/标的缺失时单只主导**看不出来**。所以这里补的就是这件事：

      · `n_symbols_*`：每行参与等权的**有效标的数**（`count(close)`，与曲线同窗口同成员过滤）
        的 min / median / p10；
      · `rows_below_threshold` / `single_symbol_rows`：样本不足（<`BENCH_MIN_SYMBOLS`）与
        只有 1 只标的的行数 —— "同池标的极少"的直接判据；
      · `outliers`：相邻两行净值换算出的**真实单行收益** |r| > `BENCH_STEP_OUTLIER` 的行，
        附"该行所在自然日的标的数"与"贡献最大偏离的标的"（当日相对行均值偏离最大的那只）。
        这是缺陷单"单日 |return| > 50% 告警 + 当日标的数与贡献最大的标的"的落地形态 ——
        ⚠️ 阈值作用在**换算后的单行收益**上，不是作用在累计列上（否则每次累计过 100% 都误报）。
        ⚠️ 归因是**按自然日**做的：分钟级曲线的一行没有单独的 time 可用（
        `_benchmark_curve` 输出的键是 `YYYY-MM-DD`，一天 288 行），所以明细里的
        `n_symbols` / `row_avg_cum` / `top_symbol_cum` 都是**当日**口径（日线曲线上两者等价）。

    返回 `None`（rows 为空）或 dict；**任何失败都只体现在返回值的 `error` 键上**，
    绝不阻断产物（这是诊断信息，不是判据）。
    """
    if not rows:
        return None
    import duckdb
    start, end = _norm_iso(start), _norm_iso(end)
    bp = bars_path.replace(chr(39), chr(39) * 2)
    out: dict = {"rows": len(rows), "n_symbols_threshold": BENCH_MIN_SYMBOLS,
                 "step_return_threshold": BENCH_STEP_OUTLIER}
    # ⚠️ **不许把逐行标的数拉回 Python**：分钟级 run 的曲线动辄 70 万行（1m×长窗口可到千万行），
    # 把 `(time, n)` 全量取回就是几百 MB~GB 的内存尖峰（红线 85%）。所以：
    #   ① 样本数指标全在 **SQL 内聚合**（min/median/p10/计数），只回一行；
    #   ② 单行收益的跳变在 Python 里用**已有的** `rows` 算（不新增数据）；
    #   ③ 只对**被标记的少数行**再回查（n_symbols + 逐标的分位），其余一行不取。
    try:
        con = duckdb.connect(":memory:")
        try:
            cols = [r[0] for r in con.execute(
                f"DESCRIBE SELECT * FROM read_parquet('{bp}')").fetchall()]
            flt = "AND in_universe" if "in_universe" in cols else ""
            per = (f"SELECT CAST(time AS VARCHAR) t, count(close) n "
                   f"FROM read_parquet('{bp}') "
                   f"WHERE substr(CAST(time AS VARCHAR), 1, 10) >= '{start}' "
                   f"  AND substr(CAST(time AS VARCHAR), 1, 10) <= '{end}' {flt} "
                   f"GROUP BY 1")
            a = con.execute(
                f"""WITH p AS ({per})
                    SELECT count(*), min(n), median(n), quantile_cont(n, 0.10),
                           count(*) FILTER (WHERE n < {BENCH_MIN_SYMBOLS}),
                           count(*) FILTER (WHERE n = 1),
                           count(*) FILTER (WHERE n IS NULL OR n = 0)
                    FROM p""").fetchone()
            out["rows_with_symbols"] = int(a[0] or 0)
            out["n_symbols_min"] = int(a[1] or 0)
            out["n_symbols_median"] = (float(a[2]) if a[2] is not None else None)
            out["n_symbols_p10"] = (float(a[3]) if a[3] is not None else None)
            out["rows_below_threshold"] = int(a[4] or 0)
            out["single_symbol_rows"] = int(a[5] or 0)
            if int(a[6] or 0):
                out["rows_without_symbols"] = int(a[6])
            # 相邻两行净值（曲线值是**累计收益**，先还原净值再两两相除 —— 直接差减是错的）
            nav = [1.0 + float(r[1]) for r in rows]
            best_i, best_s = None, 0.0
            flags: list[tuple[int, float]] = []
            for i in range(1, len(nav)):
                if not nav[i - 1]:
                    continue
                s = nav[i] / nav[i - 1] - 1.0
                if abs(s) > abs(best_s):
                    best_i, best_s = i, s
                if abs(s) > BENCH_STEP_OUTLIER:
                    flags.append((i, s))
            if best_i is not None:
                out["max_abs_step_return"] = round(best_s, 6)
                out["max_abs_step_return_date"] = str(rows[best_i][0])[:10]
            flags.sort(key=lambda x: -abs(x[1]))
            if flags:
                # 同一自然日里可能有多行被标记（分钟级）⇒ 按日去重后再回查。
                # ⚠️ 日期**按需取**（`rows[i][0][:10]`），不预先把百万行截成字符串列表。
                _days = list(dict.fromkeys(str(rows[i][0])[:10]
                                           for i, _ in flags))[:BENCH_OUTLIER_MAX]
                _detail = _day_dev_symbols(con, bp, _days, start, end, flt)
                out["outlier_rows"] = [
                    {"date": str(rows[i][0])[:10], "step_return": round(s, 6),
                     **_detail.get(str(rows[i][0])[:10], {})}
                    for i, s in flags[:BENCH_OUTLIER_MAX]]
                if len(flags) > BENCH_OUTLIER_MAX:
                    out["outlier_rows_truncated"] = len(flags) - BENCH_OUTLIER_MAX
        finally:
            con.close()
    except Exception as e:                       # noqa: BLE001 —— 诊断块失败不阻断产物
        out["error"] = f"{type(e).__name__}: {e}"
    return out


def _day_dev_symbols(con, bp: str, days: list[str], start: str, end: str,
                     flt: str) -> dict:
    """给定若干自然日，回查每天的**行均值**与"偏离最大"的标的（一次扫描，别一天一查）。

    贡献口径：该标的**自己的**累计收益（首日归一）与当日行均值的差的绝对值最大 ——
    等权平均里，"把行均值拉走"的就是它。口径与 `_benchmark_curve` **逐字同源**：
    同一窗口 + 同一成员过滤 + 同一 `first(close) OVER (PARTITION BY ts_code ORDER BY time)`
    （⚠️ 窗口过滤必须在窗口函数**之前**，否则 first_close 会取到 bars 文件的预热段，
    算出来的"累计"与曲线上的那一行不是一个数）。
    返回 `{day: {'n_symbols':…, 'row_avg_cum':…, 'top_symbol':…, 'top_symbol_cum':…}}`。
    """
    if not days:
        return {}
    _in = ", ".join("'" + str(d).replace("'", "''") + "'" for d in days)
    try:
        r = con.execute(
            f"""WITH s AS (
                    SELECT ts_code, time, close
                    FROM read_parquet('{bp}')
                    WHERE substr(CAST(time AS VARCHAR), 1, 10) >= '{start}'
                      AND substr(CAST(time AS VARCHAR), 1, 10) <= '{end}' {flt}
                ), w AS (
                    SELECT ts_code, time, close,
                           first(close) OVER (PARTITION BY ts_code ORDER BY time) AS fc
                    FROM s
                )
                SELECT substr(CAST(time AS VARCHAR), 1, 10) d, ts_code,
                       close / nullif(fc, 0) - 1.0 AS cum
                FROM w
                WHERE substr(CAST(time AS VARCHAR), 1, 10) IN ({_in})
                  AND close IS NOT NULL""").fetchall()
    except Exception as e:                       # noqa: BLE001
        return {d: {"top_symbol_error": f"{type(e).__name__}: {e}"} for d in days}
    by_day: dict[str, list[tuple[str, float]]] = {}
    for d, sym, cum in r:
        if cum is None:
            continue
        by_day.setdefault(str(d), []).append((sym, float(cum)))
    out: dict = {}
    for d in days:
        arr = by_day.get(d) or []
        if not arr:
            out[d] = {"n_symbols": 0}
            continue
        avg = sum(x[1] for x in arr) / len(arr)
        # 「贡献最大」= 相对行均值偏离**绝对值**最大的那只；**同样偏离时取更极端的那只**
        # （两只标的、一只 +300% 一只 0% 时两者偏离都是 150pp，但"把均值拉上去"的是 +300% 那只
        #  —— 只按 |偏离| 排序会在同分时随行序随机点名，实测就把平淡的那只报成"贡献最大"）。
        sym, cum = max(arr, key=lambda x: (abs(x[1] - avg), abs(x[1])))
        out[d] = {"n_symbols": len(arr), "row_avg_cum": round(avg, 6),
                  "top_symbol": sym, "top_symbol_cum": round(cum, 6)}
    return out


def _bench_quality_warnings(q: dict | None, *, where: str = "基准曲线") -> list[str]:
    """把 `_benchmark_curve_quality` 的结果翻成人读告警（报告顶部 + 章节共用一份措辞）。"""
    if not q:
        return []
    if q.get("error"):
        return [f"> ⚠️ {where}的可信度标注没算出来（{q['error']}）—— "
                "本节缺读数不等于基准没问题。", ""]
    out: list[str] = []
    for o in (q.get("outlier_rows") or []):
        _n = o.get("n_symbols")
        _extra = ""
        if o.get("top_symbol"):
            _extra = (f"；偏离最大的标的 **{o['top_symbol']}**"
                      f"（该行累计 {o['top_symbol_cum']:+.4f} vs 行均值 {o['row_avg_cum']:+.4f}）")
        out.append(f"> ⚠️ {where}在 **{o['date']}** 的真实单行净变化是 "
                   f"**{o['step_return']:+.2%}**，该行（自然日）参与等权的标的数 **n={_n}**{_extra}"
                   " ⇒ **单只主导**风险：这一行不能当「整个池的基准」。")
    if q.get("rows_below_threshold"):
        out.append(f"> ⚠️ {where}有 **{q['rows_below_threshold']}/{q['rows']}** 行参与等权的标的数"
                   f" < {q['n_symbols_threshold']}（最少 n={q.get('n_symbols_min')}）；"
                   "池小/标的缺数据时，等权值会被单只拉走 —— 引用前先看 `n_symbols_*`。")
    elif q.get("single_symbol_rows"):
        out.append(f"> ⚠️ {where}有 **{q['single_symbol_rows']}** 行只由 **1 只**标的构成"
                   "（n=1）—— 那些行不是「池的等权」，是单只的走势。")
    if out:
        out.append("")
    return out


def _render_chart(eq: list, bc: list, out_path: Path, strategy: str,
                  start: str, end: str, ic: list | None = None,
                  index_code: str | None = None) -> None:
    """绩效曲线图 performance.png：三条线同轴可比（均区间首日归一为收益率）。

    策略权益（蓝实线）/ 同池等权 buy&hold（灰虚线）/ 指数（红细实线，可选）。
    Agg 无头后端；eq 为空直接跳过（调用方再兜一层 try，绘图失败永不阻断产物）。
    """
    if not eq:
        return
    import matplotlib
    matplotlib.use("Agg")                    # 无头环境（服务器/自动化）不出窗
    import matplotlib.dates as mdates
    import matplotlib.pyplot as plt
    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "sans-serif"]
    plt.rcParams["axes.unicode_minus"] = False
    from datetime import datetime as _dt

    e0 = float(eq[0][1]) or 1.0
    fig, ax = plt.subplots(figsize=(10, 4.8), dpi=110)
    ax.plot([_dt.strptime(str(d)[:10], "%Y-%m-%d") for d, _ in eq],
            [float(v) / e0 - 1.0 for _, v in eq],
            lw=1.4, color="#1f6feb", label=f"策略权益（{strategy}）")
    if bc:
        ax.plot([_dt.strptime(str(d)[:10], "%Y-%m-%d") for d, _ in bc],
                [float(v) for _, v in bc],
                lw=1.2, color="#9e9e9e", ls="--", label="同池等权 buy&hold")
    if ic:
        ax.plot([_dt.strptime(str(d)[:10], "%Y-%m-%d") for d, _ in ic],
                [float(v) for _, v in ic],
                lw=1.0, color="#d62728", label=f"指数 {index_code or ''}")
    ax.axhline(0.0, lw=0.8, color="#666666")
    ax.set_title(f"{strategy}　{_norm_iso(start)} ~ {_norm_iso(end)}　归一收益")
    ax.yaxis.set_major_formatter(plt.FuncFormatter(lambda v, _: f"{v:+.0%}"))
    ax.xaxis.set_major_locator(mdates.AutoDateLocator())
    ax.xaxis.set_major_formatter(mdates.ConciseDateFormatter(mdates.AutoDateLocator()))
    ax.grid(alpha=0.25)
    ax.legend(loc="upper left", framealpha=0.9)
    fig.tight_layout()
    fig.savefig(out_path)
    plt.close(fig)


def _idx_lake_paths(index_db: str) -> tuple[str, str]:
    """DuckLake 形态的指数库路径 → (catalog, data)：兼容库目录或其 catalog.db。"""
    p = Path(index_db)
    if p.name.lower() == "catalog.db":
        return str(p), str(p.parent / "data")
    return str(p / "catalog.db"), str(p / "data")


def _index_curve(index_db: str, ts_code: str, start: str, end: str) -> list[tuple[str, float]]:
    """指数归一收益曲线（首日收盘归一；缺库/缺指数/缺表 → []，不阻断）。

    index_db 两种形态（2026-09-29 DuckLake 化；测试注入的临时 .duckdb 夹具仍走老路）：
      - `*.duckdb` 路径 → 单体库直连（旧 index.duckdb，回滚形态）
      - 其它 → DuckLake 只读挂载（`ducklake_idx` 目录路径或其 catalog.db 路径均可）
    两种形态一律只读打开（硬约束 1）。

    ⚠️ 指数点位不含分红（价格指数），与等权基准的后复权口径略有差异——文件头注记。
    """
    import duckdb
    if not (index_db and ts_code and os.path.exists(index_db)):
        return []
    start, end = _norm_iso(start), _norm_iso(end)
    path = os.fspath(index_db)
    tbl, con = "idx_day", None
    try:
        if path.lower().endswith(".duckdb"):
            con = duckdb.connect(path, read_only=True)   # 硬约束 1：只读
        else:
            from .dblink import index_attach_sql
            cat, dat = _idx_lake_paths(path)
            if not os.path.exists(cat):
                return []
            con = duckdb.connect()
            con.execute(index_attach_sql("idx", catalog=cat, data=dat))
            tbl = "idx.idx_day"
        rows = con.execute(
            f"SELECT CAST(trade_date AS VARCHAR), close FROM {tbl} "
            "WHERE ts_code = ? AND trade_date BETWEEN CAST(? AS DATE) AND CAST(? AS DATE) "
            "ORDER BY trade_date", [ts_code, start, end]).fetchall()
    except duckdb.Error:                             # 表不存在/挂载失败等 → 视为无指数基准
        return []
    finally:
        if con is not None:
            con.close()
    if not rows:
        return []
    base = float(rows[0][1]) or 1.0
    return [(r[0][:10], round(float(r[1]) / base - 1.0, 6)) for r in rows]


def _curve_final(curve) -> float | None:
    # 曲线末值（_benchmark_curve / _index_curve 给的都是「首日归一后的累计收益」）
    return round(float(curve[-1][1]), 6) if curve else None


def window_equity(eq, start, end) -> list:
    r"""把（含预热余量的）权益曲线**裁剪到下单窗口** [start, end]（YYYYMMDD，可空）。

    🔴 单一来源（2026-10-12）：产物层与 sweep/stress 都必须用**同一套裁剪规则**算窗口口径，
    否则两边给出不同的 window_perf（实测：同一 run 全量曲线算 sharpe 0.66896、
    按窗口裁剪算 0.67563 —— 差别就是区间前那段平坦预热日）。
    """
    s, e = str(start or "").replace("-", ""), str(end or "").replace("-", "")
    # ⚠️ 权益行的**列数随域不同**：A 股/加密是 `(date, equity, …)`（≥2 列），
    # **期货是 5 列** `(trading_day, 权益, 现金, 占用保证金, 浮盈)`。
    # 原先写 `for d, v in eq` ⇒ 期货一跑就 `ValueError: too many values to unpack`，
    # 产物五件套**整批不落盘**（回测结果本身是好的，所以只表现为一条 warn —— 很容易被忽略）。
    # 判据改成"取前两列"，对三域都成立。
    out = []
    for row in (eq or []):
        d, v = row[0], row[1]
        if (not s or s == "00000000" or str(d).replace("-", "") >= s) \
                and (not e or e == "00000000" or str(d).replace("-", "") <= e):
            out.append((d, v))
    return out


def _window_perf(eq, annual_days, engine_obs=None) -> dict:
    r"""**窗口口径**绩效：用裁剪到本区间的净值曲线现算（2026-10-07 产物增强）。

    🔴 为什么必须有：引擎 `perf` 的 annualized / sharpe 是在**整段 bars 文件**的净值序列上算的
    （`perf.obs` = 该序列长度）—— 区间之前没有持仓的日子是平坦的 0 收益，会把年化与夏普**稀释**。
    实测量化（2026-10-07 b2_lowvol 两个月窗口）：引擎报 `年化 -0.54% / 夏普 -0.325`，
    窗口口径实为 `-11.09% / -1.488`；两者满足 `perf.annualized × obs ÷ 窗口日数 ≈ 窗口日收益之和`
    （逐位验证）。`total_return` 与 `max_drawdown` 不受影响（平坦段没有回撤）。
    ⇒ **短窗口回测一律以本块为准**，引擎口径只作对照（报告里两处都给）。
    """
    vals = [float(v) for _, v in (eq or [])]
    n = len(vals)
    out: dict = {
        "days": max(n - 1, 0), "engine_scope_days": engine_obs,
        "diluted_by_engine_scope": bool(engine_obs and n > 1 and engine_obs > n - 1),
    }
    if n < 2 or any(v <= 0 for v in vals):
        # 权益穿零（crypto.bankrupt）/ 样本不足 ⇒ 比值无意义：显式置 None，不给垃圾数
        out.update({k: None for k in ("total_return", "annualized_arith", "annualized_geom",
                                     "sharpe", "max_drawdown", "daily_vol")})
        return out
    rets = [vals[i] / vals[i - 1] - 1.0 for i in range(1, n)]
    days = len(rets)
    mean = sum(rets) / days
    var = sum((x - mean) ** 2 for x in rets) / (days - 1) if days > 1 else 0.0
    std = var ** 0.5
    peak, mdd = vals[0], 0.0
    for v in vals:
        peak = max(peak, v)
        mdd = max(mdd, (peak - v) / peak)
    tot = vals[-1] / vals[0] - 1.0
    out.update({
        "total_return": round(tot, 8),
        "annualized_arith": round(mean * annual_days, 8),     # 与引擎同式（mean×N），便于对照
        "annualized_geom": round((1.0 + tot) ** (annual_days / days) - 1.0, 8),
        "sharpe": round(mean / std * (annual_days ** 0.5), 6) if std > 0 and days > 1 else None,
        "max_drawdown": round(mdd, 8),
        "daily_vol": round(std, 8),
    })
    return out


_REJECT_CLASS_EXEC = "execution"
_REJECT_CLASS_NA = "not_applicable"

#: 拒单归类规则表 —— **正本**（缺省 = `execution`，即"真执行失败"）。
#: 每项 = (类别, 完整 shape 关键词元组)。命中任一关键词 ⇒ 该类；
#: `not_applicable` = **决策不适用**：决策要平的那个仓**不存在**，引擎拒绝是对的，
#: 但它**不是执行失败**（没有资金/规则/撮合被拒），故不得计入执行拒单率 / 决策质量。
#: 关键词一律**从 Rust 引擎源码抄全**（不是推断）：A 股 `engine.rs` / 加密 `engine_crypto.rs`
#: / 期货 `engine_fut.rs`。⚠️ 分类必须用**完整 reason**（`reason[:48]` 只是展示截断，
#: 拿截断串匹配会漏判）。
_REJECT_CLASS_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    # ⚠️ 顺序有意义，且**只放 `当前空仓` 这一条**：
    #    · **不放裸 `reduce_only`**（2026-10-14 Lead 复核时收紧）：`reduce_only` 只是决策的
    #      **意图标记**，它不是"不适用"的证据 —— 唯一的证据是"要平的那个仓**不存在**"（`当前空仓`）。
    #      放裸关键词会让**任何将来新增的** reduce_only 拒因被静默算成 not_applicable
    #      ⇒ 执行拒单率**虚低**（比虚高更危险，且本仓已有"新分支漏判"的先例）。
    #      实测当前全仓 reduce_only 拒因只有 4 条串（engine_fut 空仓/同向、engine_crypto 空仓/已持同向），
    #      其中 2 条含 `当前空仓`、2 条含 `已持同向`/`当前同向持仓` ⇒ 去掉裸关键词**零损失**。
    #    · reduce_only 的另两种情形（已持同向 / 反向仓）是**真执行失败**（决策与持仓冲突）
    #      —— 见 `_REJECT_NA_NEVER` 的反例守卫。
    (_REJECT_CLASS_NA, (
        "当前空仓",              # —— 唯一判据："要平的那个仓不存在"
    )),
    (_REJECT_CLASS_EXEC, ()),    # 兜底：其余一切（含所有未被识别的新拒因）都是执行失败
)

#: `not_applicable` 的**反例守卫**：reason 命中左列任一词 ⇒ **强制**判 execution。
#: 语义（2026-10-14 缺陷单 F-6 第 2 条）：**"当前空仓"是必要条件，不是充分条件的近似** ——
#: reduce_only 的另外两种情形都是「决策与持仓冲突」，即**真执行失败**，不得被
#: 通用 `reduce_only` 关键词吞进 not_applicable：
#:   · 期货「reduce_only 决策只允许平反向仓（**当前同向持仓**）⇒ 拒单」（`engine_fut.rs:918`
#:     的 `cur_dir != 0` 分支 = 同向或反向持仓）
#:   · 加密「reduce_only：**当前已持同向仓位** —— 该决策的本意是平仓，拒单（不反向加仓）」
#:     （`engine_crypto.rs:1069`）
#: 方向词一并收进表（测试 fixture 会写「当前持多 / 当前持空」这种更具体的形态；
#: 漏一个 = 那条拒单被静默算成"不适用" ⇒ 执行拒单率虚低，而这是**更危险**的方向）。
_REJECT_NA_NEVER: tuple[str, ...] = (
    "当前同向持仓",
    "当前持多",
    "当前持空",
    "已持同向仓位",
    "已持同向仓",
)


def classify_reject(reason: object) -> str:
    r"""把一条拒单 reason 归到 `execution` / `not_applicable`（规则见 `_REJECT_CLASS_RULES`）。

    **规则表驱动、缺省 fail-closed 到 `execution`** —— 新出现的 reason 一律先算执行失败，
    而不是被默默放过（拒单率宁可虚高也不许虚低）。
    """
    s = str(reason or "")
    if any(k in s for k in _REJECT_NA_NEVER):
        return _REJECT_CLASS_EXEC
    for cls, keys in _REJECT_CLASS_RULES:
        if any(k in s for k in keys):
            return cls
    return _REJECT_CLASS_EXEC


def _reject_na_hint() -> str:
    """报告里给一成人话解释（只在真有 not_applicable 时打印）。"""
    return ("`not_applicable` = **无反向仓可平**（决策要平的那个仓不存在，属**决策不适用**），"
            "**不是执行失败** —— 引擎拒得对，但它既没有资金/规则被拒，也没有撮合失败。")


def _funnel(result) -> dict:
    r"""信号漏斗：物化码 → 信号边沿 → manage 决策 → 成交 / 拒单 → 期末持仓（2026-10-07）。

    动机：回答「为什么只有 N 笔成交」时，此前每次都要现写脚本去数（2026-10-07 两月窗口实测：
    中证800池 15 条边沿 → 低波动池逐日成分只剩 3 条 → 3 笔成交，读报告的人看不到这条链路）。

    🔴 2026-10-14（缺陷单 F-6）：**拒单分成两类** —— 此前 155 条拒单里 77 条是
    `reduce_only 决策只允许平反向仓（当前空仓）⇒ 拒单`，即"没持仓时的反向信号"，
    被和"资金不足 / 超仓位 / 涨跌停"混在同一个 `rejects` 里 ⇒ **拒单率虚高近一倍**
    （实测 `fut_trend_ma` 1 万元档：155 里 77 条不适用、78 条真执行失败）。
    归类规则见 `_REJECT_CLASS_RULES`（**集中一张表**，不散落 if）。
    """
    stats = result.get("stats") or {}
    mg = result.get("manage") or {}
    sig = result.get("signals") or {}
    src = result.get("bars_source") or {}
    net: dict = {}
    for t in (result.get("trades_all") or []):
        # 🔴 2026-10-08 review L7-01：**两域列名不同** —— A 股 `ts_code/qty`、加密 `symbol/size`
        # （engine 侧 `main.rs` 分派即如此）。修复前只读 `ts_code/qty` ⇒ 加密成交全部落 key=None
        # 且 q=0 ⇒ `open_positions_end` **结构性恒 0**（实测 crypto_momentum：161 笔、真实期末持
        # 12.73 ETH，而产物报 0；全库 72 个带 funnel 的 run 里加密 45 个中 23 个不符，
        # 旗舰 crypto_funding_carry_1h 真实持 7~10 条腿却报 0）。
        c = t.get("ts_code") or t.get("symbol")
        q = float(t.get("qty") or t.get("size") or 0)
        net[c] = net.get(c, 0.0) + (q if t.get("side") == "buy" else -q)
    rej: dict = {}
    cls: dict = {}
    # ⚠️ `by_reason` 的键用**完整 reason**（不是 48 字截断键）：消费方靠它才能按
    # 「完整 reason」判类 —— 截断会切掉靠后的判别词（见 `_REJECT_CLASS_RULES`）。
    by_cls: dict = {}
    for r in (result.get("rejects") or []):
        raw = str(r.get("reason") or r.get("code") or "unknown")
        k = raw[:48]                      # 展示键：**截断**（既有行为，不改）
        rej[k] = rej.get(k, 0) + 1
        c = classify_reject(raw)          # 归类：**必须用完整 reason**（见上）
        cls[c] = cls.get(c, 0) + 1
        by_cls.setdefault(c, {})
        by_cls[c][raw] = by_cls[c].get(raw, 0) + 1
    rej_top = dict(sorted(rej.items(), key=lambda kv: -kv[1])[:6])
    return {
        "codes_materialized": src.get("codes"),
        "entries_rows": sig.get("rows"),   # 信号表在窗口内的行数（含未触发的候选行，口径随策略 SQL）
        "buy_edges": sig.get("buy_edges"),
        "manage_events": mg.get("events"),
        "manage_decisions": mg.get("decisions"),
        "blocks": mg.get("blocks"),
        "trades": stats.get("trades"),
        "rejects": stats.get("rejects"),
        "rejects_manage": mg.get("manage_rejects"),
        "rejects_by_reason": rej_top,
        # ---- 2026-10-14 新增（缺陷单 F-6）：两类拒单读数 ----
        # 既有键（rejects / rejects_by_reason）**语义与结构逐字不变**，下列均为追加。
        "rejects_execution": cls.get(_REJECT_CLASS_EXEC, 0),
        "rejects_not_applicable": cls.get(_REJECT_CLASS_NA, 0),
        "rejects_classified": {
            "execution": {"n": cls.get(_REJECT_CLASS_EXEC, 0),
                          "by_reason": dict(sorted(by_cls.get(_REJECT_CLASS_EXEC, {}).items(),
                                                   key=lambda kv: -kv[1]))},
            "not_applicable": {"n": cls.get(_REJECT_CLASS_NA, 0),
                               "by_reason": dict(sorted(by_cls.get(_REJECT_CLASS_NA, {}).items(),
                                                        key=lambda kv: -kv[1])),
                               "note": "无反向仓可平 ⇒ 决策不适用（不是执行失败）"},
        },
        # ⚠️ 计数用 **|净额| > eps**：加密是双向的，空头净额为**负**
        # （修复前的 `v > 1e-9` 只数多头腿 —— 实测 crypto_funding_carry_1h 某 run
        # 真实 9 条腿 = 5 多 4 空，按 `>1e-9` 只报 5）。
        "open_positions_end": sum(1 for k, v in net.items() if k and abs(v) > 1e-9),
    }

def _costs_meta(result: dict) -> dict:
    r"""成本口径摘要（写进 `run.json` 的 `costs` 段）—— DEF-20261110-99。

    为什么不能只留 `metrics.json`：`run.json` 是**复现五件套**的元数据载体，
    复现/比对时先读它。成本假设会改变结论（加密域实测平仓口径差 3pp 量级），
    而修复前 `run.json` 里一个成本字段都没有 ⇒ "这两条 run 能不能比"只能靠人翻
    `metrics.json` 反推。

    口径：**只搬运、不重算**（引擎回显是唯一真相，避免产物层再算一份而漂移）。
    `recorded` 区分「本 run 记到了」与「这条 run 没有成本块」。
    """
    ep = result.get("effective_params") or {}
    cr = result.get("crypto") or {}
    fu = result.get("fut") or {}
    fees = ep.get("fees")
    c_costs = cr.get("costs")
    f_costs = fu.get("costs")
    return {
        # A 股/ETF 四件套实际生效值（`overridden` = 用户显式覆盖了哪几项）
        "fees": fees,
        # 加密：成本块 + 资金费口径（`funding_mode` 决定年化含义，必须能分辨）
        "crypto": c_costs,
        "crypto_funding_mode": cr.get("funding_mode"),
        # 期货：成本块（换月价差 / 平今档 / 费率依据）
        "fut": f_costs,
        # "记到了"与"产物里没有这一块"必须可区分（旧 run 缺本键 ⇒ 未知；本键为 false ⇒ 跑了但没记到）
        "recorded": bool(fees or c_costs or f_costs),
    }


def _manage_state_dir(result: dict) -> str | None:
    """终态 manage 状态目录（真实本金口径）—— 不是 `out_dir/manage_state` 的幻想试跑态。"""
    mg = result.get("manage") or {}
    sd = mg.get("state_dir")
    if sd and os.path.isdir(str(sd)) and os.path.exists(os.path.join(str(sd), "equity.parquet")):
        return str(sd)
    return None


def _iso_day(s: str) -> str:
    """`20261118` / `2026-11-18` → `2026-11-18`（state 审计的日期谓词用）。"""
    t = str(s).replace("-", "")
    return f"{t[:4]}-{t[4:6]}-{t[6:8]}"


def _state_looks_real(state_dir: str, capital: float | None) -> bool:
    """用首日权益与 run 声明 capital 的比值判断是不是真实本金态（防把 1e9 试跑当真实）。

    H13：只取首日一行（`WHERE` + `LIMIT 1`），不把 state 小表整表读进内存。
    """
    try:
        import duckdb  # noqa: PLC0415
        con = duckdb.connect(":memory:")
        try:
            row = con.execute(
                "SELECT equity FROM read_parquet(?) "
                "WHERE equity IS NOT NULL ORDER BY date LIMIT 1",
                [os.path.join(state_dir, "equity.parquet")],
            ).fetchone()
        finally:
            con.close()
        if not row:
            return False
        eq0 = float(row[0])
    except Exception:  # noqa: BLE001
        return False
    if capital is not None and float(capital) > 0:
        return abs(eq0 / float(capital) - 1.0) <= 0.5
    return True


def _select_state(result: dict, out_dir: str, capital: float | None) -> tuple[str | None, str | None]:
    """优先终态真实 state；旧行为（`out_dir/manage_state` 幻想试跑）只作回退。"""
    mg = _manage_state_dir(result)
    if mg and _state_looks_real(mg, capital):
        return mg, "manage.state_dir"
    trial = os.path.join(str(out_dir), "manage_state")
    if os.path.isdir(trial):
        return trial, "out_dir/manage_state(trial)"
    return None, None


def _bar_perf_from_state(state_dir: str | None, annual_days: float) -> dict | None:
    """从 `equity_bar.parquet` 复算 bar 频夏普；口径与 `sim_core::perf` 一致。

    只认正分母（`w[0] > 0`）、mean/std 用总体标准差、`√annual_days_bar` 年化。
    `annual_days_bar = annual_days × (bar 数 / 日数)`（4h = 365×6 = 2190）。
    """
    if not state_dir:
        return None
    p = os.path.join(state_dir, "equity_bar.parquet")
    if not os.path.exists(p):
        return None
    try:
        import duckdb  # noqa: PLC0415
        import pandas as pd  # noqa: PLC0415
        con = duckdb.connect(":memory:")
        try:
            df = con.execute(
                "SELECT time, equity FROM read_parquet(?) "
                "WHERE time IS NOT NULL AND equity IS NOT NULL",
                [p],
            ).df()
        finally:
            con.close()
        if "time" not in df.columns or "equity" not in df.columns:
            return None
        df = df[["time", "equity"]].copy()
        df["time"] = df["time"].astype(str)
        df = df.drop_duplicates("time", keep="last").sort_values("time")
        vals = [float(x) for x in df["equity"].tolist()]
        rets = [vals[i] / vals[i - 1] - 1.0
                for i in range(1, len(vals)) if vals[i - 1] > 0.0]
        if len(rets) < 2:
            return None
        mean = sum(rets) / len(rets)
        var = sum((r - mean) ** 2 for r in rets) / len(rets)
        std = math.sqrt(var)
        dates = pd.to_datetime(df["time"], errors="coerce").dt.normalize()
        if dates.notna().any():
            n_days = int(dates.nunique())
        else:
            n_days = len({t[:10] for t in df["time"]})
        if n_days <= 0:
            return None
        annual_days_bar = float(annual_days) * len(vals) / n_days
        sharpe_bar = (mean / std * math.sqrt(annual_days_bar)) if std > 0 else 0.0
        return {
            "sharpe_bar": round(sharpe_bar, 6),
            "annual_days_bar": round(annual_days_bar, 6),
            "obs_bar": len(rets),
            "bars_bar": len(vals),
        }
    except Exception:  # noqa: BLE001
        return None


def _state_audit(state_dir: str, eq: list, run_start: str, run_end: str,
                 source: str) -> dict:
    """写后自检（P1 权益同源 <0.01% + P2 持仓无空年），结果进 run.json/metrics。"""
    out: dict = {"source": source, "ok": False, "warnings": []}
    try:
        import duckdb  # noqa: PLC0415
        import pandas as pd  # noqa: PLC0415
        con = duckdb.connect(":memory:")
        try:
            # P1：state 权益与 csv 逐日比 —— 只回读聚合值（1m 长 run 也不整表入内存）。
            eq_df = pd.DataFrame([(str(d)[:10], float(v)) for d, v in eq],
                                 columns=["d", "v"])
            con.register("csv_eq", eq_df)
            rel = con.execute(
                "SELECT max(abs(s.equity - c.v) / abs(s.equity)), count(*) "
                "FROM read_parquet(?) s JOIN csv_eq c "
                "ON substr(CAST(s.date AS VARCHAR), 1, 10) = c.d "
                "WHERE s.equity IS NOT NULL AND s.equity <> 0",
                [os.path.join(state_dir, "equity.parquet")],
            ).fetchone()
            out["equity_vs_csv_max_rel_diff"] = None if rel[0] is None else float(rel[0])
            out["equity_points_compared"] = int(rel[1])
            # P2：只取本 run 区间内的持仓年份/行数（按区间过滤而不是把 positions 全表读成 df）。
            d0, d1 = _iso_day(run_start), _iso_day(run_end)
            pos_path = os.path.join(state_dir, "positions.parquet")
            prow = con.execute(
                "SELECT DISTINCT year(CAST(date AS DATE)) AS y FROM read_parquet(?) "
                "WHERE date IS NOT NULL AND CAST(date AS DATE) >= CAST(? AS DATE) "
                "AND CAST(date AS DATE) <= CAST(? AS DATE) ORDER BY y",
                [pos_path, d0, d1],
            ).fetchall()
            years = sorted({int(r[0]) for r in prow if r[0] is not None})
            n_pos = con.execute(
                "SELECT count(*) FROM read_parquet(?) "
                "WHERE date IS NOT NULL AND CAST(date AS DATE) >= CAST(? AS DATE) "
                "AND CAST(date AS DATE) <= CAST(? AS DATE)",
                [pos_path, d0, d1],
            ).fetchone()[0]
        finally:
            con.close()
        y0, y1 = int(str(run_start)[:4]), int(str(run_end)[:4])
        out["positions_years"] = years
        out["positions_rows"] = int(n_pos)
        out["empty_position_years"] = [y for y in range(y0, y1 + 1) if y not in years]
        out["equity_bar"] = os.path.exists(os.path.join(state_dir, "equity_bar.parquet"))
        if out["equity_vs_csv_max_rel_diff"] is None:
            out["warnings"].append("权益同源自检没找到可比日期")
        elif out["equity_vs_csv_max_rel_diff"] > 1e-4:
            out["warnings"].append(
                f"equity.parquet 与 equity_curve.csv 最大相对差 {out['equity_vs_csv_max_rel_diff']:.3e} > 1e-4")
        if out["empty_position_years"]:
            out["warnings"].append(f"positions 空年 {out['empty_position_years']}")
        out["ok"] = not out["warnings"]
    except Exception as e:  # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {e}"
        out["warnings"].append(f"state 自检失败：{out['error']}")
    return out


def write_run_artifacts(
    result: dict, *, strategy_path: str, strategy_name: str, out_dir: str,
    report_root: str | None = None, bars_path: str | None = None,
    start: str | None = None, end: str | None = None, mode: str = "full",
    params: dict | None = None, pool: dict | None = None,
    pool_error: str | None = None,
    market: str = "ashare",
    fill_mode: str | None = None, sell_fill: str | None = None,
    defer_max: str | int | None = None,
    capital: float | None = None, converge: int | None = None,
    defaults_applied: list | None = None,
    index_code: str | None = DEFAULT_INDEX, index_db: str = INDEX_DB,
    comparison_md: str | None = None,
    sample: dict | None = None,
) -> str:
    """落一轮规范产物，返回运行目录路径。

    `result` = pipeline 返回值（含 perf/stats/manage；trades/equity 从引擎 data 重算 json 由调用方打包）。
    `sample` = in-sample/out-of-sample 段标注（DEF-20261022-09）；`None` ⇒ `unsegmented`（诚实缺省）。
    """
    root = Path(report_root or DEFAULT_ROOT)
    # 🔴 AG-01（2026-10-11 全项目深度review，high）：调用方把 `report_root` 直接指到
    # 「报告/回测/<strategy_name>」（如 macd_csi1000 实测）时，这里再拼一层 strategy_name
    # ⇒ **双嵌套** `报告/回测/macd_csi1000/macd_csi1000/<run>`，runs list 检索不到这批
    # run（实测 4 个）。修法：root 已是策略同名目录时**不再重复拼接**（调用方意图明确
    # = "run 落这里"），其余路径行为不变。
    root = root if root.name == strategy_name else root / strategy_name
    run_start = (start or (result.get("equity") or [["", ""]])[0][0] or "00000000").replace("-", "")
    run_end = (end or (result.get("equity") or [["", ""]])[-1][0] or "00000000").replace("-", "")
    run_dir = root / build_run_dir_name(datetime.now(), run_start, run_end, mode)
    if run_dir.exists():
        run_dir = run_dir.with_name(run_dir.name + "_r2")   # 同秒重跑避让（罕见）
    run_dir.mkdir(parents=True, exist_ok=True)

    # ---- run 元数据（可复现指纹全套）----
    # `market` 判据在此**提前**定义：run.json 的 `bankrupt`（2026-10-03 review CE-CR-02）
    # 与报告的加密专属段共用它；只在报告段定义会让 run_meta 取不到（而 NameError 会被
    # `_emit_report` 的 except 吞成 report_error ⇒ **静默丢产物**，本仓库踩过同款）。
    # ⚠️ 2026-10-18（task-3 阶段 2）：判据从 `str(market) == "crypto"` 改为**查注册表**
    # （`sources.market_spec`）—— "哪个 market 有加密块/年化几天"是**域表的知识**，
    # 不该在产物层再写一遍字面量。未注册的 market ⇒ 回落缺省域（`DEFAULT_DOMAIN`）。
    _md = market_spec(market) or DEFAULT_DOMAIN
    _is_crypto = _md.key == "crypto"
    exe = os.environ.get("STRATEGY_EXE", r"E:\A-data\scripts\md_tools\target\release\strategy.exe")
    # 2026-09-24 review：快照常带预热余量（区间早于 start）→ 曲线按目录声称的区间裁剪
    # 2026-10-12：裁剪规则提为 reports.window_equity（sweep/stress 共用，避免两套窗口口径）
    eq = window_equity(result.get("equity") or [], run_start, run_end)
    slim = {k: v for k, v in (result or {}).items()
            if k not in ("trades_all", "trades_head", "equity")}   # 逐笔/曲线各归其位（见 8 件套）
    # ---- 绩效口径提前到产物落盘之前（2026-10-07）：窗口口径块与人读报告共用同一份定义 ----
    perf = dict(result.get("perf") or {})
    stats = result.get("stats") or {}
    mg = result.get("manage") or {}
    pct = lambda v: f"{v * 100:+.2f}%" if isinstance(v, (int, float)) else "—"  # noqa: E731
    # 年化日数：**引擎自报优先**（唯一权威），取不到按域表推（`DomainSpec.annual_days`：
    # A 股/ETF/期货 244 / 加密 365）。2026-10-18：字面量 `(365 if _is_crypto else 244)`
    # 改为读注册表字段 —— 同一口径只留一处（判据 D3 钉住它与引擎实测值同源）。
    _annual_days = perf.get("annual_days") or _md.annual_days
    if isinstance(_annual_days, float) and _annual_days.is_integer():
        _annual_days = int(_annual_days)
    # DEF-20261204-05：终态 state（真实本金）优先；`out_dir/manage_state` 只是幻想试跑回退。
    _state_src, _state_source = _select_state(result, out_dir, capital)
    # P3：bar 频夏普只从真实终态算；没有 equity_bar（旧 state）就不加这两个字段。
    if _state_src and _state_source == "manage.state_dir":
        _bar_perf = _bar_perf_from_state(_state_src, float(_annual_days))
        if _bar_perf:
            perf.update(_bar_perf)
            slim["perf"] = perf
    window_perf = _window_perf(eq, _annual_days, perf.get("obs"))   # 窗口口径（新增）
    funnel = _funnel(result)                                        # 信号漏斗（新增）
    # 段标注（DEF-20261022-09，2026-10-22）：**只新增一个顶层 `sample` 键**，
    # 既有 perf/stats/run 段逐位不变（判据 = tests\test_reports.py 的 [sample] 段）。
    sample_block = build_sample_block(sample, run_start, run_end)
    run_meta = {
        "strategy": os.path.basename(strategy_path),
        "strategy_sha256": _sha256_file(strategy_path) if os.path.exists(strategy_path) else None,
        "start": run_start, "end": run_end, "mode": mode,
        "bars": os.path.basename(bars_path) if bars_path else None,
        "bars_sha256": _sha256_file(bars_path) if bars_path and os.path.exists(bars_path) else None,
        "engine": os.path.basename(exe),
        "engine_sha256": _sha256_file(exe) if os.path.exists(exe) else None,
        "fill_mode": fill_mode, "sell_fill": sell_fill, "defer_max": defer_max,
        # `capital` 等一律记**引擎实际生效**的值（2026-10-03 review PY-02）：
        # 原先 `capital=null`（调用侧没传）而实跑 1e6 ⇒ 按 run.json 复现得不到同结果。
        "capital": capital, "converge": converge, "index_code": index_code,
        # 哪些键**走了代码缺省**（MINE-01）：漏传不再无声 —— 与文档五件套对照一眼可见。
        "defaults_applied": list(defaults_applied or []),
        "params": params or {}, "pool": pool or {},
        # universe 指纹解析失败时**留痕**（2026-10-02 审查 SP-04）：
        # 原先调用侧 `except Exception: pool_fp = None` 纯吞，产物里只剩 `"pool": {}`
        # ⇒ 复现凭据静默缺失，且真正的 resolve 缺陷被掩盖。
        "pool_error": pool_error,
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        # 🔴 DEF-20261022-15 判据②（2026-10-27 补齐字面字段）：**一步反查正式产物**。
        # 修复前 metrics.json 只有 `out_dir`（指向 `工作区\回测\runs\<策略>_<时刻>\` 这个**临时**
        # 中间目录），要拿到 `benchmark_curve.csv` 得按 `created_at` 反推目录；`artifact_dir`
        # 是 10-23 的回填补丁，而缺陷单字面要的是 `report_dir` + `run_id` —— 这里在**写盘时**
        # 就给全（不依赖事后回填），三者**同值同源**：
        #   `run_id`     = 产物目录名（`<YYYYMMDD>_<HHMMSS>_<起>-<止>_<mode>`，可被
        #                  `parse_run_dir_name` 解析，同秒重跑会带 `_r2` 后缀）；
        #   `report_dir` = 正式产物目录绝对路径（= pipeline 回填的 `artifact_dir`）；
        # `run_id` 进 `metrics.json`/`run.json` 后，"这条 run 叫什么"不再需要人从路径里猜。
        "run_id": run_dir.name,
        "report_dir": str(run_dir),
    }
    # 🔴 **权益穿零标记：三域共有**（DEF-20261110-85，2026-11-30）。
    # 病灶：`bankrupt` 只有加密域写（见下），而 A 股/ETF 与加密**共用同一套** `perf::metrics`
    # ⇒ 穿零后同样产出 `annualized` 天文数 / `max_drawdown > 100%` 的垃圾读数，
    # 报告里却没有任何提示（与 CE-CR-02 修前的加密域同型）。
    # 口径：`equity_negative` 取**引擎 perf 块**的字段（`perf.equity_negative`，唯一装配点
    # `perf_json()` 产出，三域逐字同名）；缺键（旧引擎产物）⇒ None，**不臆造 False** ——
    # "没穿零"与"这个 run 的引擎还没这个字段"必须可区分。
    _pn = (perf or {}).get("equity_negative")
    run_meta["equity_negative"] = (None if _pn is None else bool(_pn))
    if _is_crypto:
        # 🔴 `crypto.bankrupt`（权益**曾穿零**）**写进 run.json**（2026-10-03 review
        # CE-CR-02）：该字段此前**零消费方**（全仓 grep 只有生产者 + 测试名 + 文档）⇒
        # 实测出现过 `annualized −521.08` / `max_drawdown 142.76%` / `sharpe 0.0` 这种
        # **穿零垃圾数**照打进报告与人读视图，读的人拿不到任何提示。A 股 run 无此键
        # （schema 逐字不变）。显式记 `false` 而不是缺键 —— "没穿零"与"没这个字段"必须可区分。
        # ⚠️ 2026-11-30（DEF-20261110-85）：**保留**这个键（历史 run 的消费方仍读它），
        #    新口径看 `equity_negative`（三域同名，来源 = `perf.equity_negative`）。
        run_meta["bankrupt"] = bool((result.get("crypto") or {}).get("bankrupt"))
    # ---- 成本口径进 run.json（DEF-20261110-99，2026-11-11）----
    # 病灶：`run.json` 是**复现五件套的元数据载体**，却只记引擎/行情/策略哈希与参数，
    # **没有任何成本口径字段** ⇒ 无法从产物判定两条 run 是否可比（成本假设会改变结论，
    # 加密域实测平仓口径差 3pp 量级）。成本口径原先只从 `metrics.json.crypto.costs` 反推。
    # 修法：run.json 增 `costs` 段（**只加不改**，`schema` 语义不变）：
    #   · `fees`    = A 股/ETF 成本四件套**实际生效值** + `overridden`（引擎回显）；
    #   · `crypto`  = 引擎 `crypto.costs` 原样（含 `maint_tiers` / `liq_fee_source` /
    #                 `liquidation_fee` / taker/maker/slippage / `unmodeled`）；
    #   · `fut`     = 引擎 `fut.costs` 原样（换月价差/平今档/费率依据）；
    #   · `recorded`= 本 run 是否**真的记到了**成本口径 —— 旧 run（本键缺省）与
    #                 "跑了但没有成本块"的 run 必须可区分（后者 `recorded=false`）。
    # 旧 run 不回填（产物只增不改；要判定旧 run 请读 `metrics.json` 的同名字段）。
    run_meta["costs"] = _costs_meta(result)
    # ⚠️ metrics.json / run.json 的写盘**已挪到基准之后**（2026-10-07 产物增强）：
    # 新块 window_perf / funnel / benchmarks 要在同一份机器接口里一次写全。

    # ---- trades / equity / 基准 ----
    _write_text_atomic(run_dir / "trades.json",
                       json.dumps(result.get("trades_all", []), ensure_ascii=False, indent=1))
    _write_text_atomic(run_dir / "equity_curve.csv",
                       "date,equity\n" + "".join(f"{d},{v}\n" for d, v in eq))
    # ---- 终态 state 审计（DEF-20261204-05）----
    # 🔴 修前复制的是 `out_dir/manage_state` = **幻想试跑**（1e9 本金），与 equity_curve.csv
    #    差 3 万倍；终态真实本金在 `result["manage"]["state_dir"]`。这里优先复制终态，
    #    只有取不到/不像真实本金时才回退旧路径并保留 README 警告。
    state_check = None
    if _state_src:
        dst = run_dir / "state"
        dst.mkdir(exist_ok=True)
        for fn in ("trades.parquet", "positions.parquet", "equity.parquet",
                   "equity_bar.parquet"):
            src_fn = os.path.join(_state_src, fn)
            if os.path.exists(src_fn):
                shutil.copy2(src_fn, dst / fn)
        state_check = _state_audit(_state_src, eq, run_start, run_end, str(_state_source))
        run_meta["state_check"] = state_check
        if _state_source == "manage.state_dir":
            readme = (
                "本目录 = **终态 manage 状态**（真实本金口径；DEF-20261204-05 修）。\n"
                "\n"
                "· equity.parquet 与 equity_curve.csv 同源（日频），首值锚 = run.json 的 capital；\n"
                "· positions.parquet = 持有期逐 bar 快照，覆盖整个回测区间；\n"
                "· equity_bar.parquet = bar 级权益（每根 bar 一行；P3，4h 夏普复算用）。\n"
                "· 写后自检结果见 run.json / metrics.json 的 `state_check`：\n"
                "  equity 与 csv 的最大相对差、positions 的年覆盖/空年。\n"
            )
        else:
            readme = (
                "本目录 = 回退的 `out_dir/manage_state`（**幻想试跑**状态，manage 契约 §2），\n"
                "不是本 run 的真实账本。\n"
                "\n"
                "· 试跑参数：--capital 1e9 + --size-fraction 0.0001 + 不限槽位（见 pipeline.py）；\n"
                "· 因此 equity.parquet 首行 cash≈10 亿、positions.parquet 的 qty 按 1e9 算，\n"
                "  与本 run 的真实资金（run.json 的 capital）不同量级，不要拿它当持仓/权益依据；\n"
                "· 想看真实绩效：metrics.json / equity_curve.csv / trades.json（终跑产物）；\n"
                "· 想看真实持仓：trades.json（终跑成交序列）。\n"
                "· 本次未能取到终态 `manage.state_dir`，自检见 run.json 的 `state_check`。\n"
            )
        (dst / "README.txt").write_text(readme, encoding="utf-8")
        if not state_check.get("ok"):
            print(f"[warn] state 自检未过：{state_check.get('warnings')}", file=sys.stderr)
    bc: list = []
    ic: list = []
    bc_basis = ""
    # 🔴 2026-10-21 审查 **B7**：基准失败**逐项**捕获且必须留痕。
    #    修前：整段一个 `try`，任一基准抛错就 `bc, ic, bc_basis = [], [], ""` ——
    #    ① **把已经算成功的同池等权一起清空**（连坐）；② 没有任何 `benchmark_error` 字段
    #    （对照 `pool_error` 早有先例）⇒ 报告里"没有基准"与"基准算炸了"长得一模一样。
    bench_errors: list[str] = []
    # 粒度画像（DEF-20261023-09）：一次 run 只查一次，`_benchmark_daily_ew` / `_true` 共用。
    # 查询失败不影响产物（`gran=None` 时两个函数会各自现算，仍拿不到就按日线口径处理）。
    _gran: dict | None = None
    if bars_path and os.path.exists(bars_path):
        try:
            _gran = _bars_granularity(bars_path, run_start, run_end)
        except Exception as e:                       # noqa: BLE001
            print(f"[warn] bars 粒度探测失败（按日线口径继续）：{type(e).__name__}: {e}",
                  file=sys.stderr)
    # 基准可信度标注（DEF-20261023-02）：只增 `quality` 子块，读数一行都不动
    bc_quality: dict | None = None
    # 🔴 **加密 run 不挂沪深300基准**（2026-10-02 全项目审查 SP-08/XD-04 修）：
    # 原先无条件 `_index_curve(index_db, "000300.SH", …)` ⇒ 加密回测的报告里出现
    # 「指数 000300.SH」曲线与 `index_000300.SH` 列 —— **A 股基准挂在 7×24 的加密策略上**，
    # 两域时间轴（Asia/Shanghai 交易日 vs UTC 日）还对不齐，读图的人会得出错误结论。
    # 加密的基准用**同池等权 buy&hold**（`_benchmark_curve`，对 BTC/ETH/SOL 等权持有是合理对照）。
    # （`_is_crypto` 定义已提前到 run 元数据之前 —— run.json 的 bankrupt 与报告段共用。）
    if bars_path and os.path.exists(bars_path):
        try:
            bc, bc_basis = _benchmark_curve(bars_path, run_start, run_end)
        except Exception as e:                       # noqa: BLE001 —— 单项失败不连坐
            bench_errors.append(f"pool_equal_weight: {type(e).__name__}: {e}")
            print(f"[warn] 同池等权基准计算失败（不阻断产物）：{type(e).__name__}: {e}",
                  file=sys.stderr)
        if not _is_crypto:
            try:
                ic = _index_curve(index_db, index_code or "", run_start, run_end)
            except Exception as e:                   # noqa: BLE001
                bench_errors.append(f"index_{index_code}: {type(e).__name__}: {e}")
                print(f"[warn] 指数基准计算失败（不阻断产物）：{type(e).__name__}: {e}",
                      file=sys.stderr)
        if bc:
            # 可信度标注（DEF-20261023-02）：诊断块，失败也只在块里留痕（不进 benchmark_error）
            try:
                bc_quality = _benchmark_curve_quality(bars_path, run_start, run_end, bc)
            except Exception as e:                   # noqa: BLE001
                bc_quality = {"error": f"{type(e).__name__}: {e}", "rows": len(bc)}
        if bc or ic:
            try:
                lines = []
                # 表头真行必须有:此前表头只在 # 注释行里,read_csv(comment='#') 会把
                # 首个数据行当表头,静默错位一行(2026-09-26 审查 P0-7)
                # 🔴 DEF-20261025-05（2026-10-26）：文件头**必须**写明"这一列是累计收益"。
                # 缺陷证据：有人把 `return` 列当收益连乘 ⇒ (1+r).cumprod() = inf / 51 万倍，
                # 据此转述成"基准单日 +100%"（同一份数据按净值换算后真实单日最大 +49.15%）。
                # **列名不改**（`return` 是历史兼容名，diagnose/verify 与既有脚本按它取第一列），
                # 只在文件头把语义钉死 —— 这是"接口/文档"缺陷的修法，不动数值。
                _col_note = ("# 🔴 列语义：下面这一列是**区间首日归一的累计收益**（= 当日同池等权"
                             "净值 − 1），\n"
                             "#    **不是逐行收益、不可连乘**（`(1+列).cumprod()` 会算出 inf/天文数字）；\n"
                             "#    画图直接当净值−1 用；算日收益先还原净值再两两相除。\n")
                if _gran and _gran.get("sub_daily"):
                    _col_note += (f"#    粒度：本文件按 **bar** 出行（≈{_gran['bars_per_day']:g} 根"
                                  "/标的/日），不是日频 —— 末值即区间同池等权 buy&hold 收益。\n")
                if ic:
                    lines.append(
                        "# 两列基准：equal_weight=同池等权 buy&hold（首日归一，后复权含分红）；\n"
                        f"# index_{index_code}=指数收盘归一（价格指数，不含分红）\n")
                    lines.append(_col_note)
                    lines.append(f"date,equal_weight,index_{index_code}\n")
                    m = dict(ic)
                    for d, v in bc:
                        lines.append(f"{d},{v},{m.get(d, '')}\n")
                else:
                    lines.append("# 口径：同池等权 buy&hold（池内标的等权、区间首日归一），非指数\n")
                    lines.append(_col_note)
                    lines.append("date,return\n")
                    for d, v in bc:
                        lines.append(f"{d},{v}\n")
                _write_text_atomic(run_dir / "benchmark_curve.csv", "".join(lines))
            except OSError as e:
                bench_errors.append(f"benchmark_curve.csv: {type(e).__name__}: {e}")

    # ---- 基准数值摘要（2026-10-07 产物增强）：曲线末值 = 区间累计收益 ----
    benchmarks: dict = {}
    if bc:
        benchmarks["pool_equal_weight"] = {
            "return": _curve_final(bc), "basis": bc_basis or None,
            "start": bc[0][0], "end": bc[-1][0]}
        # DEF-20261023-02：**只增** `quality` 子块（n_symbols min/median/p10 + 异常行明细）。
        # 位置在 pool_equal_weight 里 = 缺陷单 §5 建议动作 3「metrics.benchmarks 里同时给
        # n_symbols_min/median，让人一眼看出基准可不可信」。读数一个不改。
        if bc_quality:
            benchmarks["pool_equal_weight"]["quality"] = bc_quality
    # 第二基准（2026-10-11）：**当日成分日度等权再平衡** —— 与 buy&hold 并列，防"换基准就翻案"
    try:
        _ew, _ew_basis = _benchmark_daily_ew(bars_path, run_start, run_end, gran=_gran)
        if _ew is not None:
            benchmarks["pool_equal_weight_daily"] = {
                "return": _ew, "basis": _ew_basis, "start": run_start, "end": run_end}
    except Exception as e:  # noqa: BLE001 —— 第二基准失败不阻断产物
        # B7：失败也要留痕（修前是 `pass` —— 报告里"没有日度等权"与"它算炸了"无法区分）
        bench_errors.append(f"pool_equal_weight_daily: {type(e).__name__}: {e}")
        print(f"[warn] 日度等权基准计算失败（不阻断产物）：{type(e).__name__}: {e}",
              file=sys.stderr)
    # 第三基准（DEF-20261023-09，2026-10-26）：**按日归并**后的日度等权再平衡。
    # 🔴 只在 **bars 粒度细于日** 时输出：日线 bars 上它与 `pool_equal_weight_daily`
    #    **逐位相同**（每标的每日只有一行），再输出一遍纯属让 schema 变复杂；
    #    分钟级 bars 上它才是"日度"的真实语义（旧字段是逐 bar 口径，文案已如实标注）。
    # 读数切换（让旧字段改走本算法）**不在本轮**：换算法 = 历史 run 不可比，须老板拍板。
    if bc and _gran and _gran.get("sub_daily"):
        try:
            _ewt, _ewt_basis = _benchmark_daily_ew_true(bars_path, run_start, run_end, gran=_gran)
            if _ewt is not None:
                benchmarks["pool_equal_weight_daily_true"] = {
                    "return": _ewt, "basis": _ewt_basis,
                    "start": run_start, "end": run_end,
                    "note": ("按日归并的真实日度口径；`pool_equal_weight_daily` 在本 run 上是"
                             "逐 bar 口径（见其 basis）⇒ 两者不可混用/不可互相替代。")}
        except Exception as e:  # noqa: BLE001 —— 新基准失败不阻断产物
            bench_errors.append(f"pool_equal_weight_daily_true: {type(e).__name__}: {e}")
            print(f"[warn] 按日归并的日度等权基准计算失败（不阻断产物）：{type(e).__name__}: {e}",
                  file=sys.stderr)
    if ic:
        benchmarks[f"index_{index_code}"] = {
            "return": _curve_final(ic), "basis": "指数收盘（价格指数，不含分红）",
            "start": ic[0][0], "end": ic[-1][0]}
    # B7 留痕：`None` = 全部成功；字符串 = 谁失败了（与 `pool_error` 同族口径）
    run_meta["benchmark_error"] = "；".join(bench_errors) if bench_errors else None

    # ---- 机器接口（**放最后写**：window_perf / funnel / benchmarks 要一次写全）----
    # `stats_norm`（DEF-20261026-12 读侧半边）：三域 `stats` 的分叉键归一（sells/closes、
    # holds、decisions 语义）。**纯新增块** —— `stats` 一动不动，历史 run 的可比性不变。
    stats_norm = normalize_stats(stats, getattr(_md, "key", None))
    metrics = {**slim, "run": run_meta, "window_perf": window_perf,
               "funnel": funnel, "benchmarks": benchmarks, "sample": sample_block,
               "stats_norm": stats_norm}
    _write_text_atomic(run_dir / "metrics.json",
                       json.dumps(metrics, ensure_ascii=False, indent=1))
    _write_text_atomic(run_dir / "run.json",
                       json.dumps(run_meta, ensure_ascii=False, indent=1))
    try:
        _render_chart(eq, bc, run_dir / "performance.png", strategy_name,
                      run_start, run_end, ic=ic, index_code=index_code)
    except Exception:  # noqa: BLE001 —— 绘图失败不阻断产物
        pass

    # ---- 决策序列（state 已在 equity_curve 之后复制并自检）----
    dec = result.get("decisions")
    if dec and os.path.exists(dec):
        shutil.copy2(dec, run_dir / "decisions_final.parquet")

    # ---- 人读报告（perf/stats/mg/pct/_annual_days 已在产物落盘前定义，两处共用同一份）----
    # 🔴 权益曾穿零（`crypto.bankrupt`，2026-10-03 review CE-CR-02）—— **加密 run 专属**：
    # 该字段此前零消费方，实测出现过 `annualized −521.08` / `max_drawdown 142.76%` /
    # `sharpe 0.0` 的穿零垃圾数被照打进报告。现在三处落地：报告顶部告示 +
    # 绩效摘要下方标注 + run.json 的 `bankrupt` 字段；`bankrupt=False` 时**一律不出现**。
    _bankrupt = bool((result.get("crypto") or {}).get("bankrupt")) if _is_crypto else False
    _bankrupt_note = (["> ⚠️ **权益曾穿零（`crypto.bankrupt=true`）**：年化 / 夏普 / 最大回撤"
                       "**不具备统计含义**（穿零后收益点已按非正分母跳过，比值仍无法解释）"
                       "—— 不要与其它 run 比较。", ""] if _bankrupt else [])
    # 🔴 输入并发写告警（DEF-20261022-08）：`inputs_dirty=true` 表示**跑动期间 lake 有提交落地**
    # （实测同一策略两次 run 的 bars 字节 25,238,032 → 25,134,328、entries 行 335,346 → 335,307）
    # ⇒ 本 run 的输入未必是同一份快照，**不要拿它当"策略效果"的干净对照**。
    _inp = result.get("inputs") or {}
    _dirty = bool(result.get("inputs_dirty") or _inp.get("dirty"))
    _dirty_note = (["> ⚠️ **输入在跑动期间被写过（`inputs_dirty=true`）**：lake="
                    f"`{_inp.get('lake')}` 的快照号 {_inp.get('snapshot_before')} → "
                    f"{_inp.get('snapshot_after')} ⇒ 本次 run 的输入可能与其他 run 不是同一份快照，"
                    "**横向对比前先核对 `inputs.bars.sha256`**（`runs list` 里也标了 ⚠输入并发写）。",
                    ""] if _dirty else [])
    # 🔴 基准可信度告警（DEF-20261023-02）：**顶格** —— 它决定"这一列能不能当基准用"。
    # 只有真有问题（异常行 / 样本不足 / 单只成行）才出声，正常的 run 报告**逐字不变**。
    _bench_q_note = _bench_quality_warnings(bc_quality, where="同池等权基准曲线")
    lines = [
        f"# 回测报告：{strategy_name}", "",
        f"> 生成时间: {run_meta['created_at']}　区间: {run_start} ~ {run_end}　模式: {mode}",
        f"> 策略: `{run_meta['strategy']}`（sha256 {str(run_meta['strategy_sha256'])[:12]}…）",
        f"> 数据: `{run_meta['bars']}`（sha256 {str(run_meta['bars_sha256'])[:12]}…）",
        f"> 成交口径: fill={fill_mode} / sell_fill={sell_fill or fill_mode}　"
        f"资金: {capital}　收敛: converge={converge}",
        # 段标注**顶格**（DEF-20261022-09）：读者先看到"这段是不是验证数据"，再看绩效表。
        *_sample_banner(sample_block),
        # 输入并发写告警（DEF-20261022-08）：同样是顶格 —— 它决定"这个读数能不能横向比"。
        *_dirty_note,
        # 基准可信度（DEF-20261023-02）：单只主导/样本不足时，基准列本身就不可引用。
        # 空 ⇒ 补回原来那一个空行（正常 run 的报告**逐字不变**）；非空 ⇒ 告警自带尾空行。
        *(_bench_q_note or [""]),
        # 穿零告示**顶格**（仅 bankrupt=True 时插入）：放在「## 绩效摘要」之前，
        # 让读者**先看到"这些比值不可解释"**，再去看那些垃圾数（CE-CR-02）。
        *_bankrupt_note,
        "## 绩效摘要", "", "| 指标 | 数值 |", "|:--|--:|",
        f"| 总收益 | {pct(perf.get('total_return'))} |",
        # 🔴 年化口径**随市场变**（2026-10-02 全项目审查 SP-08/XD-04 修）：
        # 原先无条件写「年化（244 日）」，而加密域是 **365**（`perf::metrics_with_days`）
        # ⇒ 加密报告的口径标注是**错的**，读者会按 A 股口径理解夏普/年化。
        # 优先用引擎自报的 `perf.annual_days`（它是唯一权威），取不到再按市场推。
        f"| 年化（{_annual_days} 日） | {pct(perf.get('annualized'))} |",
        f"| 最大回撤 | {pct(-(perf.get('max_drawdown') or 0))} |",
        f"| 夏普 | {perf.get('sharpe')} |",
        f"| 成交 / 拒单 | {stats.get('trades')} / {stats.get('rejects')} |",
        # 🔴 DEF-20261026-12（2026-10-27）：**卖出笔数**必须按域取键。
        #    A 股/ETF 写在 `stats.sells`，加密/期货写在 `stats.closes` —— 同一个量两个名字。
        #    人读视图按 A 股键名读 ⇒ 非 A 股域恒显示 0/“—”（看着像"这策略一次都没卖"）。
        #    这里读的是 `stats_norm.sells`（归一块），并在缺失时如实写 `—`（不编 0）。
        (f"| 卖出笔数 | {stats_norm.get('sells')} |" if stats_norm.get("sells") is not None
         else "| 卖出笔数 | —（本域 stats 无该量） |"),
        f"| 胜率（卖出口径） | {pct(stats.get('win_rate'))} |",
        f"| 期末权益 | {stats.get('equity_final')} |",
        f"| 总费用 | {stats.get('total_fees')} |", "",
    ]
    if _bankrupt:
        # 绩效摘要下方的**第二次**标注（顶格那份在表前）：一处容易被快速浏览跳过，
        # 而穿零垃圾数正是在这张表里被读走的（CE-CR-02）。
        # 空行放**标注之后**：`lines` 到上表末尾已有空行，再加一个会出现连续空行
        # （实测报告里表与标注之间空两行），标注之后也必须有空行才能接下一段标题。
        lines += ["> ⚠️ **权益曾穿零**：上表的年化 / 夏普 / 最大回撤**不具备统计含义**"
                  "（`crypto.bankrupt=true`；同一标记也在 run.json / metrics.json）。", ""]
    # ---- 窗口口径绩效 / 基准对照 / 信号漏斗（2026-10-07 产物增强）----
    # 动机：这三块此前每次都要人/Agent 现写脚本去算（2026-10-07 B2 两月窗口就是如此），
    # 属于「代码算数」的范畴 ⇒ 固化进产物，报告一打开就能读到，不必再外挂分析脚本。
    _wp = window_perf or {}
    _wp_sh = _wp.get("sharpe")
    _wp_dd = _wp.get("max_drawdown")
    lines += ["## 窗口口径绩效（本区间）", "", "| 指标 | 数值 |", "|:--|--:|",
              f"| 区间收益 | {pct(_wp.get('total_return'))} |",
              f"| 年化（几何，{_annual_days} 日折算） | {pct(_wp.get('annualized_geom'))} |",
              f"| 年化（算术 mean×{_annual_days}，与引擎同式） | {pct(_wp.get('annualized_arith'))} |",
              f"| 区间夏普 | {'—' if _wp_sh is None else _wp_sh} |",
              f"| 区间最大回撤 | {'—' if _wp_dd is None else pct(-_wp_dd)} |",
              f"| 区间交易日数 | {_wp.get('days')} |", ""]
    if _wp.get("diluted_by_engine_scope"):
        lines += ["\u26a0\ufe0f **口径提醒**：上面「绩效摘要」的 annualized / sharpe 是在**整段 bars 文件**"
                  f"（{_wp.get('engine_scope_days')} 个交易日，含本区间之前的空仓平坦段）上算的 ⇒ "
                  "短窗口下**被稀释、偏小**；短窗口一律以本表为准。`total_return` / `max_drawdown` 两者一致。", ""]
    if benchmarks:
        lines += ["## 基准对照（区间累计收益）", "", "| 基准 | 收益 | 口径 |", "|:--|--:|:--|",
                  f"| **策略（本 run）** | {pct(_wp.get('total_return'))} | 窗口口径 |"]
        for _bk, _bv in benchmarks.items():
            _bl = _bench_label(_bk, _bv)
            lines += [f"| {_bl} | {pct(_bv.get('return'))} | {_bv.get('basis') or '—'} |"]
        # DEF-20261025-05：列语义就地写清（与 benchmark_curve.csv 文件头同一句话）。
        # 空行必须留：表格后紧跟 blockquote 时 GitHub 风味渲染会把引用并进表格。
        lines += ["",
                  "> `benchmark_curve.csv` 的 `equal_weight`/`return` 列是**区间首日归一的"
                  "累计收益**（净值−1），**不是逐行收益、不可连乘**；要日收益请先还原净值再相除。",
                  ""]
    if funnel:
        _fl = funnel
        _sig_n = _fl.get("buy_edges")
        if _sig_n is None:
            _sig_n = _fl.get("entries_rows")
        lines += ["## 信号漏斗", "",
                  f"- 物化码 {_fl.get('codes_materialized')} → 信号边沿 {_sig_n} → "
                  f"manage 决策 {_fl.get('manage_decisions')}（block {_fl.get('blocks')}）→ "
                  f"成交 {_fl.get('trades')} / 拒单 {_fl.get('rejects')}"
                  f"（其中 manage 侧 {_fl.get('rejects_manage')}）→ 期末持仓 {_fl.get('open_positions_end')} 只",
                  ""]
        _rr = _fl.get("rejects_by_reason") or {}
        _rex = _fl.get("rejects_execution")
        _rna = _fl.get("rejects_not_applicable")
        _rn = _fl.get("rejects")
        # ---- 拒单分类（2026-10-14 缺陷单 F-6）----
        # 修复前只有一个 `rejects` 总数 ⇒ 把「无反向仓可平」的**决策不适用**和
        # 「资金不足 / 超仓位 / 涨跌停」的**真执行失败**混成一个数，看起来像"执行质量差"。
        # 实测 fut_trend_ma（1 万元，2024-01-02~2026-10-12）：总拒单 155 里 **77 条不适用**。
        if _rex is not None or _rna is not None:
            _rate = (f"{_rex / (_rex + _rna) * 100:.1f}%" if (_rex or 0) + (_rna or 0) else "—")
            lines += [f"- 拒单分类：**执行拒单率（不含不适用）{_rate}** —— 执行失败 {_rex} /"
                      f" 决策不适用 {_rna}（原始拒单数 {_rn}，供对照）", ""]
            if _rna:      # 只在真有 not_applicable 时解释（A 股多数 run 为 0，别加噪音）
                lines += [f"- ℹ️ {_reject_na_hint()}", ""]
        if _rr:
            # 类别标记取**完整 reason**（键是 48 字截断，直接用键判类会漏「当前同向持仓」
            # 这类靠后的判别词；见 `_REJECT_CLASS_RULES`）。键 → 各完整 reason 的类别计数，
            # 取占比最大的那个（键截断后多条完整 reason 塌进同一键时也稳）。
            _by_key: dict = {}
            for _cl, _grp in (("execution", (_fl.get("rejects_classified") or {})
                               .get("execution", {}).get("by_reason") or {}),
                              ("not_applicable", (_fl.get("rejects_classified") or {})
                               .get("not_applicable", {}).get("by_reason") or {})):
                for _full, _cnt in _grp.items():
                    _d = _by_key.setdefault(str(_full)[:48], {})
                    _d[_cl] = _d.get(_cl, 0) + _cnt

            def _cls_label(_k: str) -> str:
                _d = _by_key.get(_k)
                if not _d:
                    return classify_reject(_k)       # 键对不上（旧产物/异常）⇒ 退回规则表
                return max(_d.items(), key=lambda kv: kv[1])[0]

            lines += ["| 拒单原因（截断 48 字） | 笔数 | 类别 |", "|:--|--:|:--|"] + \
                [f"| {_k} | {_v} | {_cls_label(_k)} |" for _k, _v in _rr.items()] + [""]
    # ---- 资金费摘要（**仅加密**：2026-10-03 review `crypto-funding-hidden-in-report`）----
    # 原先 `report.md` **全文无 funding** —— 实测某 run `funding_paid=17,976` 是交易费
    # `1,109` 的 **16 倍**，而 real/fixed/off 三种口径（`crypto.funding_mode`）在报告里
    # 长得一模一样（该字段零消费方）⇒ 读报告的人会把三种口径当成同一个数比较
    # （年化含义随口径变：real = 实付/平均权益×365/天数；fixed = 配置费率×3×365 的**假设值**；
    # off = 未计资金费）。
    # ⚠️ **只在 market=="crypto" 时出现** —— A 股报告 schema 逐字不变（有回归钉死）。
    if _is_crypto:
        _cr = result.get("crypto") or {}
        _mode = str(_cr.get("funding_mode") or "")
        _paid = _cr.get("funding_paid")
        _fees = stats.get("total_fees")
        _ann = _cr.get("funding_annualized")
        _rate8 = _cr.get("funding_rate_8h")
        _money = lambda v: f"{v:,.2f}" if isinstance(v, (int, float)) else "—"  # noqa: E731
        _mode_txt = {
            "real": "real —— 真实费率表（年化 = 实付 / 平均权益 × 365/天数，**实付口径**）",
            "fixed": f"fixed —— 固定费率 {_rate8}/8h（年化 = 费率 × 3 × 365，**假设值**）",
            "off": "off —— 已关闭（--no-funding：全程不计资金费）",
        }.get(_mode, f"{_mode or '未知'}（引擎未给 funding_mode）")
        _ratio = (f"{float(_paid) / float(_fees):.1f}×"
                  if isinstance(_paid, (int, float)) and isinstance(_fees, (int, float))
                  and float(_fees) else "—")
        lines += ["## 资金费（加密）", "",
                  "| 项 | 值 |", "|:--|--:|",
                  f"| 口径 | {_mode_txt} |",
                  f"| 期间实付 | {_money(_paid)} |",
                  f"| 年化含义 | {pct(_ann)}（{_annual_days} 日口径） |",
                  f"| 交易手续费（对照） | {_money(_fees)} |",
                  f"| 资金费 / 手续费 | {_ratio} |", "",
                  "> ⚠️ 三种口径（`crypto.funding_mode` = real / fixed / off）的**年化含义不同**，"
                  "不可跨口径比较；上表口径取自引擎自报值。", ""]
        # 🆕 **强平口径必须显眼**（2026-10-16 生产模式验收 + 老板批）：实测同一 run
        # `liq_fee_source=default_zero`（强平费按 0 计）与 `maint_tiers.symbols_used=8`
        # （184 只池里只 8 只有真实档位）**藏在 metrics.json 深处** ⇒ 读 report.md 的人
        # 会默认「强平价/强平费是真算过的」。这是「不静默降级」在**人读视图**上的落点。
        # ⚠️ 纯展示层，不动任何字段 schema；A 股/期货报告逐字不变（有回归钉死）。
        _ct = (_cr.get("costs") or {})
        _mt = (_ct.get("maint_tiers") or {})
        _mt_used = _mt.get("symbols_used")
        _mt_unc = _mt.get("symbols_uncovered") or []
        _liq_src = str(_ct.get("liq_fee_source") or "")
        if _mt_used is not None or _liq_src:
            _den = int(_mt_used or 0) + len(_mt_unc)
            _cov = f"{int(_mt_used or 0)}/{_den} 只" if _den else "—"
            _src_txt = {
                "explicit": "显式 --liq-fee-rate（覆盖逐符号值）",
                "maint_tiers_max": "取档位表里的逐符号强平费率",
                "default_zero": "🔴 **按 0 计（未建模）**",
                "liquidation_disabled": "强平检查已关（对拍用）",
            }.get(_liq_src, _liq_src or "未知（引擎未给 liq_fee_source）")
            lines += [f"- **强平口径**：MMR 档位覆盖 **{_cov}** · 强平费来源 = `{_liq_src or chr(63)}`"
                      f" —— {_src_txt}"]
            _warn = []
            if _liq_src == "default_zero":
                _warn.append("强平费**一分未计**")
            if _mt_unc:
                _warn.append(f"{len(_mt_unc)} 只**无**真实 MMR 档位（回落简化全局表）")
            if _warn:
                lines += ["  - ⚠️ **" + "；".join(_warn) + "** —— 强平价/强平费与真实值有系统偏差，"
                          "别当「已建模」用（口径见 `.agents/docs/加密域数据源与完整性.md` §11.3）。"]
            lines += [""]
    # ---- A 股/ETF 未建模清单（DEF-20261110-59，2026-11-11）----
    # 期货侧早有这一节（F-3），A 股/ETF 侧**从来没有**：已知近似只写在源码注释里
    # （`sim_core/src/rules.rs` 开篇就写「ST 5% 未建模」），产物一个字都不说
    # ⇒ 读报告的人会把「ST 股封板判定错」「过户费漏算」当成已精确建模，直接写进投资结论。
    # ⚠️ 只在 A 股/ETF 域出现；加密/期货的报告 schema 不变（各有自己的块）。
    if _md.key in ("ashare", "etf"):
        _unm_a = result.get("unmodeled") or []
        if _unm_a:
            lines += ["## 未建模清单（A 股 / ETF）", "",
                      "> ⚠️ **本回测未建模的部分**（引擎自报，逐条）。读绩效数字前请先读这张清单：",
                      "> **清单里的项都不是「已精确建模」**。正本 = `engine::unmodeled`"
                      "（`apps\\strategy_rs\\src\\engine.rs`）。", ""]
            lines += [f"> - {u}" for u in _unm_a]
            lines += [""]
        else:
            # 引擎没给清单（旧制品）必须说清 —— 空白不等于「全都建模了」
            lines += ["## 未建模清单（A 股 / ETF）", "",
                      "> ⚠️ 引擎未给出未建模清单（`unmodeled` 为空/缺键）—— 这**不等于**"
                      "「全部已建模」，须回读引擎版本与 `--json` 产物契约。", ""]
    # ---- 期货成本与未建模清单（**仅期货**：2026-10-14 缺陷单 F-3「unmodeled 到不了报告」）----
    # 原先 `metrics.json` 有 `crypto` 块却**没有** `fut` 块（pipeline 两条路径都没透传引擎的
    # `fut`），`report.md` 也没有对应章节 ⇒ 读报告的人**看不到**换月价差记了多少、也看不到
    # 「哪些东西我们没建模」（涨跌停/强平盘中穿仓/滑点近似）。
    # 引擎侧一直在报（`main.rs` 的 `"fut"` 块：`costs` 回显 + `unmodeled` 清单），只是被丢了。
    # ⚠️ **只在 market=="fut" 时出现** —— A 股/加密报告 schema 逐字不变（有回归钉死）。
    # 2026-10-18：判据从字面量改为**域表键**（`_md.key`，同一处声明）。
    if _md.key == "fut":
        _fu = result.get("fut") or {}
        _c = _fu.get("costs") or {}
        _rct = _c.get("roll_cost_total")
        _rev = _c.get("roll_events")
        _rch = _c.get("roll_charged")
        _unm = _fu.get("unmodeled") or []
        _roll_txt = (
            "**开**（已记换月价差）" if _c.get("roll_cost") else
            "**关**（`--roll-cost off`：连续码拼接点的假收益**未**扣除）"
        )
        # 🔴 "建了但本次没有换月事件" 与 "没建模" 必须分得开 —— 否则会把"没触发"读成"没实现"
        if _c.get("roll_cost") and not _rev:
            _roll_txt += "　⚠️ 本次 **0 次换月事件**（不是没建模，是本窗口没触发）"
        lines += ["## 期货成本与未建模清单", "",
                  "| 项 | 值 |", "|:--|:--|",
                  f"| 换月价差口径 | {_roll_txt} |",
                  f"| 换月价差已记 | {f'{float(_rct):,.2f}' if isinstance(_rct, (int, float)) else '—'} |",
                  f"| 换月事件 / 实际扣费笔数 | {_rev if _rev is not None else '—'} / "
                  f"{_rch if _rch is not None else '—'} |",
                  f"| 平仓优先 | {_c.get('close_pref') or '—'}（today=平今优先） |",
                  f"| 滑点 | {_c.get('slippage_ticks')} tick（近似） |",
                  f"| 强平建模 | {'开' if _c.get('liquidation_enabled') else '**关**'} |",
                  f"| 费率依据 | {_c.get('fee_basis') or '—'} |", ""]
        if _unm:
            lines += ["> ⚠️ **本期货回测未建模的部分**（引擎自报，逐条）：", ""]
            lines += [f"> - {u}" for u in _unm]
            lines += ["", "> 读绩效数字前请先读这张清单：**清单里的项都不是「已精确建模」**。", ""]
        else:
            lines += ["> ⚠️ 引擎未给出未建模清单（`fut.unmodeled` 为空）—— 这**不等于**"
                      "「全部已建模」，须回读引擎版本与 `--market fut` 的产物契约。", ""]
    if mg:
        lines += ["## manage（两遍管线）", "",
                  f"- 事件 {mg.get('events')}　决策 {mg.get('decisions')}　block {mg.get('blocks')}　scale {mg.get('scales')}",
                  f"- 迭代 {mg.get('rounds')} 轮　收敛 {'✅' if mg.get('converged') else '❌'}　manage_rejects {mg.get('manage_rejects')}",
                  ""]
    if pool:
        lines += ["## 股票池指纹", "", "```json",
                  json.dumps(pool, ensure_ascii=False, indent=1), "```", ""]
    lines += ["## 参数", "", "```json", json.dumps(params or {}, ensure_ascii=False, indent=1), "```", ""]
    if comparison_md:
        lines += ["## 对照", "", comparison_md, ""]
    (run_dir / "report.md").write_text("\n".join(lines), encoding="utf-8", newline="")
    return str(run_dir)


def list_runs(root: str | None = None, strategy: str | None = None) -> list[dict]:
    """扫描产物区（跳过 `_` 机制目录），返回按运行时刻倒序的记录。"""
    root = Path(root or DEFAULT_ROOT)
    out: list[dict] = []
    if not root.is_dir():
        return out
    for sd in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith("_")):
        if strategy and sd.name != strategy:
            continue
        for rd in sd.iterdir():
            if not rd.is_dir() or rd.name.startswith("_"):
                continue
            meta = parse_run_dir_name(rd.name)
            if not meta:
                continue
            rec = {"strategy": sd.name, "run": rd.name, **meta}
            mj = rd / "metrics.json"
            if mj.exists():
                try:
                    m = json.loads(mj.read_text(encoding="utf-8"))
                    rec.update({k: (m.get("perf") or {}).get(k)
                                for k in ("total_return", "annualized", "max_drawdown", "sharpe")})
                    rec["trades"] = (m.get("stats") or {}).get("trades")
                    rec["converged"] = (m.get("manage") or {}).get("converged")
                    # 输入并发写标记（DEF-20261022-08）：真 = 该 run 跑动期间 lake 被写过，
                    # 不能当干净基线。缺失（旧产物）= None，与 false **可区分**。
                    rec["inputs_dirty"] = m.get("inputs_dirty")
                except Exception:  # noqa: BLE001
                    pass
            out.append(rec)
    return sorted(out, key=lambda r: (r["strategy"], r["when"]), reverse=True)


def ensure_root_readme(root: str | None = None) -> str:
    """在产物区写规范说明（README 副本；正本在 .agents/docs/回测产物规范.md）。"""
    root = Path(root or DEFAULT_ROOT)
    root.mkdir(parents=True, exist_ok=True)
    p = root / "README.md"
    p.write_text(
        "# 回测产物存放规范（自动生成副本；正本：.agents/docs/回测产物规范.md）\n\n"
        "```\n报告/回测/<策略名>/<运行时刻>_<区间起>-<区间止>_<模式>/\n"
        "  例: b2_managed/20260925_125738_20240116-20260828_full/\n```\n\n"
        "- 运行时刻 = 报告生成时间（字典序即时间序）；区间 = 实际交易日首末；模式 ∈ full|rolling|signal\n"
        "- 每轮 9 件：metrics.json / run.json / report.md / trades.json / equity_curve.csv /\n"
        "  benchmark_curve.csv / performance.png / decisions_final.parquet / state/（manage 三件套）\n"
        "- 批量调试产物放 `<策略名>/_debug/`（可整体删）；策略级结论正本 `<策略名>/NOTES.md`\n"
        "- 命名正本在代码 `apps/strategy/reports.py`（build_run_dir_name/parse_run_dir_name），改命名先改代码\n"
        "- 检索：`python -m strategy runs list [策略名] [--json]`\n"
        "- 本目录不入 git（体积大），只有结论性文档才有留档价值\n",
        encoding="utf-8", newline="")
    return str(p)
