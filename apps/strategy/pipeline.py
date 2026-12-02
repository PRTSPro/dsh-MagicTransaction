"""回测管线：策略文件 → run_to_parquet → strategy.exe 撮合 → 摘窄指标。

独立成模块（不放 cli/loop 内）以免相互循环依赖：loop.step 的 backtest 步内建调用它，
cli 只是薄壳。结果只留 perf/stats 等窄指标 —— 方案 §6.4：**代码算数，Agent 解读**。

两条路径（manage 契约 §4）：
- 无 `manage(ctx)`：单遍（entries → 撮合），与既有行为零差异；
- 有 `manage(ctx)`：**两遍** —— 试跑（--trial --emit-state）→ manage 逐事件 → merge →
  终跑；`converge`（默认 1）>1 时按 manage 决策被拒情况迭代收敛。
"""


from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from .errors import BadArgs, Rejected
from .sources import (INTRADAY_KLINE_RETIRED_MSG, KLINE_RETIRED_MSG,  # noqa: F401
                      DEFAULT_DOMAIN, DEFAULT_DOMAIN_KEY, DOMAINS, domain_manage,
                      market_spec, resolve_domain)


#: 🔴 DEF-20261026-14：`converge` 的**唯一**缺省定义点。
#: 此前 `pipeline.py` 两处各写一遍 `pl.get("converge", 4)`，而模块 docstring 写"默认 1"、
#: 另一处注释写"默认 3 轮" —— 三种说法。改这里 ⇒ CLI（`--converge`）与 pipeline 同步变。
MANAGE_CONVERGE_DEFAULT = 4


def close_confirm_offset_s(domain_key: str = "") -> float:
    """日线信号 → **收盘确认时刻**的位移秒数（`bars_intraday` 双快照路径用）。

    🔴 DEF-20261026-14（2026-10-27）：原实现是**三处硬编码 `pd.Timedelta(hours=15)`**。
    对 A 股/ETF 是对的（15:00 收盘），但 **crypto 域是 7×24 无收盘** —— 域表 `day_offset_s`
    早就写了 `23*3600+59*60+59`，三处硬编码把它绕过去了。crypto 若走这条路径，补 15h 会让
    决策时刻落在 T 15:00 而真实可交易决策应在 T 23:59:59 ⇒ **前视 ≤8h59m**。

    未注册域 / 空 key ⇒ **15h**（既有行为逐位不变）。
    """
    key = domain_key or "ashare"
    # ⚠️ `DOMAINS` 是 **dict**（key → DomainSpec），不是 list —— 直接 `for d in DOMAINS`
    # 会遍历字符串 key，`getattr("crypto", "key", None)` 恒 None ⇒ 悄悄退回 15h（实测踩过）。
    d = DOMAINS.get(key) if isinstance(DOMAINS, dict) else None
    if d is None:
        return 15 * 3600.0
    off = getattr(d, "day_offset_s", None)
    return float(off) if off is not None else 15 * 3600.0

# --- 2026-10-17 三层架构迁移：事实层(D:\A-data\fact)/原始层(D:\A-data\raw) 单一来源 ---
# ⚠️ 这个头**自足**（不依赖本文件已导入什么）：早期版本用裸 `sys`/`Path`，
#    碰上 `import sys as _sys_enc` 或只有 `pathlib.Path` 的文件就没绑定 ⇒ NameError，
#    而它只在**真跑/被 import 时**才炸（实测 t5_业务层 拖垮 run_all ⇒ T1~T10 全不可用）。
import sys as _sys_p
import pathlib as _pl_p
_sys_p.path.insert(0, str(_pl_p.Path(__file__).resolve().parents[2] / "scripts" / "v2"))
from 路径 import RAW_ROOT, FACT_ROOT  # noqa: E402


#: 🔴 DEF-20261026-14：`converge` 的**唯一**缺省定义点。
#: 此前 `pipeline.py` 两处各写一遍 `pl.get("converge", 4)`（L491/L1962），
#: 而模块 docstring 还写着'默认 1'、L1711 注释写'默认 3 轮' —— 三种说法。
#: 改这里 ⇒ CLI（`--converge`）与 pipeline 同步变；别在别处再写数字。
MANAGE_CONVERGE_DEFAULT = 4


#: 仓库根（`apps\strategy\pipeline.py` → `E:\A-data`）—— 只用于定位**产物型资产**
#: （如 `报告\元数据\crypto\mmr_tiers.json`：逐符号维持保证金档位，D-MMR 的输入）。
REPO_ROOT = Path(__file__).resolve().parents[2]

STRATEGY_EXE = os.environ.get(
    "STRATEGY_EXE",
    r"E:\A-data\scripts\md_tools\target\release\strategy.exe",
)

# ETF 公司行为事件表：**真值只在 `sources.DOMAINS["etf"].ca_events`**（2026-11-11 收敛）。
# 原处曾有一个 `ETF_CA_EVENTS = FACT_ROOT / "etf" / "etf_ca.parquet"` 常量，**全仓零引用**
# （真正被消费的是 DomainSpec 字段，`pipeline` 读 `_rd.ca_events`）—— 两个"真值"必然漂移
# （DEF-20261110-84）。删常量、注释搬去 sources.py 的 ca_events 字段说明。

#: 加密 bars 周期 → `CONFIG.freq`（守卫②的比对基准）。
#: **必须与 `sources.CRYPTO_SPAN_MINUTES` / `loader.VALID_FREQS` 逐键同步** ——
#: 派生规则见 `sources.crypto_config_freq`（`day` ⇔ 1440 分钟，其余 `<跨度>min`），
#: 判据 = `tests\test_crypto_freq_whitelist.py`（任一处漏改即红）。提到模块级是为了让
#: **声明层判据**能在不连库的情况下单测（缺陷单 DEF-20261017-04 判据①）。
CRYPTO_WANT_FREQ = {
    "1m": "1min", "5m": "5min", "15m": "15min", "30m": "30min",
    "1h": "60min", "2h": "120min", "4h": "240min", "6h": "360min",
    "8h": "480min", "12h": "720min", "1d": "day",
}

#: manage 段的**慢/大告警阈值**（DEF-20261026-13 A，2026-10-26）。
#: 依据 = 2026-10-25 对 2,380 个历史 manage run 的分布实测：`manage.seconds`
#: 中位 0.2s / p90 2.1s / **max 284.1s**，>60s 只有 6 个；而 `manage.events`
#: 是 bars 全段的事件轴（2 个月窗口也有 790 个）。⇒ 取 >60s 或 >20000 事件为"该看一眼"。
#: ⚠️ 提阈值 = **放宽**告警口径（红线），本文件里不许自行调大。
_MANAGE_SLOW_EVENTS = 20000
_MANAGE_SLOW_SECS = 60.0


def check_target_portfolio_domain(domain_key: str, on: bool) -> None:
    """域守卫（**纯函数**，便于单测）：`target_portfolio`（DEF-20261023-03 主体）只有加密域实现。

    为什么抽成纯函数：A 股/期货的端到端夹具很贵（要造 `ducklake_biz` / `ducklake_fut`），
    而这条守卫是**纯声明判断** —— 把它抽出来，判据就能在不连库的情况下跑（秒级），
    且 `run_backtest_pipeline` 里的调用点与判据**共用同一份实现**（不会"测试绿、生产分叉"）。

    为什么不用 `_rd.supports_weight_rebalance`：那是**另一个**能力位（目标口径再平衡），
    混用会让"哪天加密支持了 A 却写着 B"变成静默错。
    """
    if on and domain_key != "crypto":
        raise BadArgs(
            f"target_portfolio 目前只支持加密域（--market crypto），本轮回测是 "
            f"{domain_key!r}；A 股/期货/ETF 的「账本口径目标组合重设」尚未实现"
            f"（别让它静默失效）")

def check_crypto_freq_guard(bars_freq: str, config_freq: Any) -> str:
    """守卫②：`CONFIG.freq` 与 `bars="crypto:<freq>"` 的粒度必须一致（纯函数，便于单测）。

    不一致时 ctx 会按错的粒度推断时间类型，症状是"能跑但时间对不上"，比直接报错难查得多。
    返回值 = 该 bars 周期**应有**的 `CONFIG.freq` 名。

    ⚠️ 映射表里查不到 ⇒ `BadArgs`（**不是 KeyError**）：`bars_freq` 在上游已过
    `crypto_freq()` 白名单，查不到只可能是 `CRYPTO_WANT_FREQ` 与 `CRYPTO_SPAN_MINUTES`
    漂移 —— 那是**声明层缺陷**，要给可执行的报错而不是栈回溯。
    """
    want = CRYPTO_WANT_FREQ.get(str(bars_freq))
    if want is None:
        raise BadArgs(f"加密 bars 周期 {bars_freq!r} 没有 CONFIG.freq 映射"
                      f"（pipeline.CRYPTO_WANT_FREQ 与 sources.CRYPTO_SPAN_MINUTES 漂移）")
    if str(config_freq) != want:
        raise BadArgs(f'CONFIG.freq 与 bars 粒度不一致：bars="crypto:{bars_freq}" 要求 '
                      f'freq="{want}"，得到 {config_freq!r}')
    return want


def _strip_flag_pairs(extra: list[str], flags: set[str]) -> list[str]:
    """按「旗标 + 一个值」成对剥离（`--flag value`）。

    用于**试跑轮**去掉实盘约束注入（见 `_run_manage_two_pass` 里 `--maint-tiers` 的注释：
    幻想本金 1e9 下的名义额会越过交易所档位末档 ⇒ `maintenance_margin_progressive` fail-closed
    ⇒ 整个回测 rc=3）。只剥显式列出的旗标，其余参数原样透传。
    """
    out: list[str] = []
    i = 0
    while i < len(extra):
        if extra[i] in flags:
            i += 2          # 跳过旗标与它的值（这些旗标都是 `--flag <path>` 形式）
            continue
        out.append(extra[i])
        i += 1
    return out


def _strip_flag_pairs_with_provenance(extra: list[str], flags: set[str]) -> list[str]:
    """试跑轮：剥掉实盘约束旗标，**同时**把 `--cost-provenance` 里对应的自述降级。

    为什么必须一起改（DEF-20261130-09，2026-11-30 实测）：`--cost-provenance` 是**来源自述**，
    引擎 `CostProvenance::validate_against` 会核对「说 Flag/Config 就必须真有那个旗标」。
    此前试跑轮只剥 `--maint-tiers`（幻想本金 1e9 会撞穿档位末档 ⇒ 引擎 fail-closed 整轮 rc=3，
    见下方 call site 注释）、**不动自述** ⇒ 任何「显式给档位表 + manage 策略」的加密回测，
    只要 `--converge>0`（缺省就是 4）就必然
    `bad_args: --cost-provenance 说 maint_tiers 是 Flag（显式给定），但 argv 里没有 --maint-tiers`
    ⇒ rc=2、一条读数都拿不到（Javes 2026-11-30 只能靠 `ADATA_CRYPTO_META_REPO/WS`
    改道成 `Table` 来源才跑起来 —— 那不是修，是绕）。

    修法边界：**只改自述，不放宽引擎校验**。试跑轮确实在跑引擎缺省档位 ⇒ 把它标成
    `EngineDefault` 才是真话；终跑轮照旧带旗标 + `Flag`，两侧各自自洽。
    只降级「原本会被判矛盾」的两种值（Flag/Config），`Table`/`Auto`/`EngineDefault` 原样保留
    （`Table` 本就由管线自动装配，引擎不查它）。
    """
    out: list[str] = []
    #: 被剥旗标 → provenance 键名（`--maint-tiers` → `maint_tiers`）；与 `_cost_src` 的键同源
    _downgrade = {f.lstrip("-").replace("-", "_") for f in flags}
    i = 0
    while i < len(extra):
        tok = extra[i]
        if tok in flags:
            i += 2          # 同 `_strip_flag_pairs`：这些旗标都是 `--flag <value>` 形式
            continue
        if tok == "--cost-provenance" and i + 1 < len(extra):
            try:
                prov = json.loads(extra[i + 1])
            except (TypeError, ValueError):
                prov = None           # 坏 JSON 原样透传：让引擎自己报"不是合法 JSON"
            if isinstance(prov, dict):
                changed = False
                for k in _downgrade:
                    if prov.get(k) in ("Flag", "Config"):
                        prov[k] = "EngineDefault"
                        changed = True
                if changed:
                    out += [tok, json.dumps(prov, ensure_ascii=False, sort_keys=True)]
                    i += 2
                    continue
        out.append(tok)
        i += 1
    return out


def _bool_flag(v: Any, name: str) -> bool:
    """把开关值解析成 bool —— **不许猜**（false-value trap：`"0"` / `"false"` 曾被当成真）。

    本仓踩过的形态：`frac` 的 `0.0` 被 `or` 吞掉（commit d90c349）。开关更危险：
    `--params '{"manage_once":"0"}'` 若按"非空即真"解释 ⇒ **静默开启**"跳过收敛迭代"，
    而它恰恰会把 `converged` 变成构造性 False。⇒ 认得的拼法才认，其余 fail-closed 点名。
    """
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return bool(v)
    s = str(v).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("", "0", "false", "no", "off", "none", "null"):
        return False
    raise BadArgs(f"{name} 取值无法解释为开关：{v!r}"
                  f"（认得：true/false/1/0/yes/no/on/off）")


def manage_once_requested(pl: dict[str, Any] | None,
                          params: dict[str, Any] | None) -> bool:
    r"""**单轮 manage 模式**是否启用（DEF-20261023-04 ②，2026-10-27）。

    两个等价入口（`pl` 优先 = CLI `--manage-once`；`params` = `--params '{"manage_once":true}'`
    或策略 CONFIG 声明）—— 后者让这个开关**在 CLI 接线前就能用**（判据/实测都不必等合并）。

    单轮模式 = **只跑真实本金的两遍**：把幻想试跑锚点遍（`--capital 1e9 / --size-fraction 1e-4`）
    换成"真实本金 + 只买一遍"，并**跳过 converge 迭代**（`converge` 强制 1）。
    ⚠️ 不是"一遍都不跑"：manage 的全部决策来自 `ctx.held` / `ctx.pos`（止损 = 比对
    `mark_price`/`entry_price`），没有持仓表 ⇒ 0 条决策。实测 `crypto_funding_xs`
    （`stop_pct=0.08`、OOS 351 天）：去掉锚点遍后 manage 决策 **690 → 0**、止损一条都不发。
    """
    if pl and pl.get("manage_once") is not None:
        return _bool_flag(pl.get("manage_once"), "manage_once")
    if params and params.get("manage_once") is not None:
        return _bool_flag(params.get("manage_once"), "manage_once")
    return False


def manage_once_guard(stage: str, prims: list[str]) -> None:
    """单轮模式的**准入判据**（fail-closed，比两遍版更严）。

    为什么必须拦：单轮模式按设计不做收敛迭代，而**状态反馈型原语**
    （`target_weight/value/qty/notional`、`reduce`）的决策量是"参考态"的连续函数 ——
    两遍管线靠"相邻两轮决策集逐位相等"把参考态缺陷暴露出来，单轮模式下这个检查
    根本不存在（`converged` 恒 False 是**构造性**的，不是证据）。
    ⇒ 这类 manage 用单轮模式 = 拿一个没有收敛证据的读数冒充结论。
    本函数把它变成 rc=2（点名原语 + 指路两遍版），而**不是**去放宽 D1 那条守卫。

    `stage="source"`：花掉第一遍回测之前的静态粗筛（`loader.feedback_primitive_calls`）；
    `stage="runtime"`：`ManageResult.primitives` 的运行期兜底（别名/动态调用只有运行期可见）。
    """
    if not prims:
        return
    if stage == "source":
        raise BadArgs(
            f"`--manage-once`（单轮模式）不支持**状态反馈型原语**：策略 manage 里出现了 "
            f"{list(prims)}。这些原语的决策量是参考态的连续函数（目标权重的差额、"
            f"`reduce(1-tgt/cur)` 的比例），单轮模式不做收敛迭代 ⇒ 拿不到"
            f"「决策集与账户一致」的证据，读数不可用。"
            f"处置：① 止损/止盈类只管**减仓/清仓**的 manage 用 `ctx.close(sym)` 就不会命中本判据；"
            f"② 必须用目标类原语 ⇒ 去掉 `--manage-once`，走两遍管线"
            f"（`--crypto-anchor prev` / `--manage-state-mode prev` + `--converge`）。")
    raise BadArgs(
        f"`--manage-once`（单轮模式）运行期发现 manage 调用了**状态反馈型原语** {list(prims)}"
        f"（静态扫描看不见别名/动态调用）⇒ 与静态判据同口径拒跑：单轮模式无法给出收敛证据。"
        f"去掉 `--manage-once` 走两遍管线，或把该原语换成 `ctx.close()` 这类离散减仓。")


def _run_exe(exe: str, bars: str, decisions: str, fill_mode: str, defer_max: str,
             extra: list[str] | None = None) -> dict[str, Any]:
    """调 strategy.exe backtest，返回 envelope data（失败 → BadArgs）。"""
    extra = list(extra or [])
    cmd = [exe, "backtest", "--bars", bars, "--decisions", decisions,
           "--fill-mode", fill_mode]
    # 🔴 `--defer-max` **只在支持的域注入**（2026-10-02 全项目审查 rust-strategy-02）：
    # 它是 A 股专属（"推迟成交上限"，配合涨跌停/停牌），加密 7×24 无此概念，期货无涨跌停停牌
    # 撮合推迟概念。引擎侧对异域旗标 **fail-closed**（bad_args）。
    # ⚠️ 2026-10-13：判据原先是 `"crypto" not in extra`（**对列表做子串匹配**）—— 期货域
    # 加进来后它命中"非 crypto"分支 ⇒ 注入空值 `--defer-max ""` ⇒ 引擎报"非整数"而回测
    # 一条都跑不起来。改成读 `--market` 的实际取值。
    # ⚠️ 2026-10-18（task-3 阶段 2）：**取值域改由注册表声明** —— `--market` 值 → `DOMAINS`
    # 的 `supports_defer_max`（域表里 crypto/fut = False）。新增域**不必再改这里**；
    # 未注册的 market（表里没有）按"支持"处理 = 旧行为（旧代码也只排除 crypto/fut 两个字面量）。
    _mkt = (extra[extra.index("--market") + 1] if "--market" in extra
            else DOMAINS[DEFAULT_DOMAIN_KEY].market)
    _md = market_spec(_mkt)
    if _md is None or _md.supports_defer_max:
        cmd += ["--defer-max", defer_max]
    cmd += extra + ["--json"]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    # 🔴 **引擎的 WARN 不许吞掉**（2026-10-24）：`_run_exe` 原先只在失败时用 `r.stderr`，
    #    成功路径上引擎的 `WARN: ...` 全部消失（实测 `--liq-order legacy_liq_first` 的
    #    废弃警告、`--leverage-brackets` 的档位警告都到不了调用者）。只转发以 `WARN:`
    #    开头的行（引擎自己的告警约定），其余静默 —— 不把无关噪声倒进调用方 stderr。
    for _ln in (r.stderr or "").splitlines():
        if _ln.startswith("WARN:"):
            print(_ln, file=sys.stderr)
    if not r.stdout.strip():
        raise BadArgs(f"回测无输出 rc={r.returncode}: {r.stderr[:400]}")
    out = json.loads(r.stdout)
    if not out.get("ok"):
        e = out.get("error") or {}
        code = str(e.get("code") or "error")
        msg = f"回测失败 {code}: {e.get('message')}"
        # 🔴 XD-03（2026-10-11）：引擎已分好的错误类**不许压平** —— 修复前一律 raise
        # BadArgs ⇒ rejected/db_locked（rc=1）与内部错（rc=3）全变 bad_args(rc=2)，
        # 上层（loop/CLI/技能）无法分流处置。按引擎 error.code 同类重抛：
        # bad_args→BadArgs(2)；rejected/db_locked→Rejected(1，同引擎退出码)；
        # 其余→RuntimeError（cli 兕底 rc=3）。
        if code == "bad_args":
            raise BadArgs(msg)
        if code in ("rejected", "db_locked"):
            raise Rejected(msg)
        raise RuntimeError(msg)
    return out["data"]


def _tstr(times: "Any", t_ty: str) -> "Any":
    """决策时间列 → 与引擎 CAST(time AS VARCHAR) 同格式（日频=YYYY-MM-DD，含时=全时间戳）。"""
    from .managed import fmt_times
    return fmt_times(times, t_ty)


def _mgr_time_keys(mgr_decisions, t_ty: str, is_ts: bool | None = None,
                   day_offset_s: float | None = None):
    """manage 决策的 (time, code, side) 键集合（time 与引擎 decision_time 同格式）。

    `is_ts`（决策是否含时刻）**必须与 managed.merge 同源** —— 2026-10-01（全项目 review）
    修：原先由 `t_ty`（bars 时间类型）推断，在「bars 为 TIMESTAMP 但 entries 值全为 00:00:00」
    时与 merge 分歧（merge 不补 15:00、这里补），键对不上引擎回传的 decision_time →
    **剪枝与 manage_rejects 计数静默为 0**（tests/test_manage.py 的 pruned 用例因此 FAIL）。
    缺省仍按 t_ty 推断（向后兼容），调用侧应显式传 `entries_have_clock(entries_df)`。

    `day_offset_s` 同理**必须与 merge 同源**（2026-10-02 交付评估 B5）：
    A 股 15:00 / 加密 23:59:59；不一致会让加密侧的剪枝与拒单计数再次静默归零。
    """
    return set(_mgr_row_keys(mgr_decisions, t_ty, is_ts, day_offset_s))


def _mgr_row_keys(mgr_decisions, t_ty: str, is_ts: bool | None = None,
                  day_offset_s: float | None = None) -> list:
    """manage 决策的**逐行** (time, code, action) 键 —— 口径与 _mgr_time_keys 完全同源，
    只是**保留行序**（剪枝要按下标过滤，集合不够用；2026-10-05 review）。

    ⚠️ 2026-10-18（task-3 阶段 2）：`_to_td_scalar` → **公开别名** `to_td_scalar`
    （见 `managed.py` 同名注释）：跨模块调私有名是审查列的 4 个地雷之一，同一函数对象、行为不变。
    """
    from .managed import ASHARE_DAY_OFFSET_S, to_td_scalar
    if is_ts is None:
        is_ts = "DATE" != t_ty.upper()
    off = ASHARE_DAY_OFFSET_S if day_offset_s is None else day_offset_s
    t = mgr_decisions["time"].map(lambda s: to_td_scalar(str(s), is_ts, day_offset_s=off))
    return list(zip(_tstr(t, t_ty), mgr_decisions["ts_code"], mgr_decisions["action"]))


#: 拒单行的标的键**候选**（按注册表声明顺序推导，不写字面量）：
#: A 股/ETF 引擎写 `ts_code`，加密/期货引擎写 `symbol`。`_rej_code` 在未显式给域键时用它兜底。
_REJECT_CODE_KEYS: tuple[str, ...] = tuple(
    dict.fromkeys(d.reject_code_key for d in DOMAINS.values()))


def _rej_code(r: dict[str, Any], key: str | None = None) -> Any:
    """拒单行里的标的键 —— **列名逐域不同**（正本 = `DomainSpec.reject_code_key`：
    A 股/ETF 引擎写 `ts_code`，加密/期货引擎写 `symbol`）。

    `key` 给了就按该域声明的列名取（2026-10-18 task-3 阶段 2 起管线显式传域键）；
    没给则按注册表候选顺序取第一个存在的键（**与改动前的 `r.get("ts_code", r.get("symbol"))`
    逐位同语义**：`reject_code_key` 的候选顺序就是 DOMAINS 的行序）。
    取不到返回 None（该行自然不匹配任何键）。
    """
    if key is not None:
        return r.get(key)
    for _cand in _REJECT_CODE_KEYS:
        if _cand in r:
            return r[_cand]
    return None


def _rejected_manage_keys(data: dict[str, Any], mgr_decisions, t_ty: str,
                          is_ts: bool | None = None,
                          day_offset_s: float | None = None,
                          reject_key: str | None = None) -> set:
    """本轮被拒的 manage 决策键集合（(time, code, side)）——剪枝用。

    `reject_key` = 本域声明的拒单列名（`DomainSpec.reject_code_key`）；None 时按候选兜底。
    """
    if mgr_decisions is None or len(mgr_decisions) == 0:
        return set()
    keys = _mgr_time_keys(mgr_decisions, t_ty, is_ts, day_offset_s)
    return {(r["decision_time"], _rej_code(r, reject_key), r["side"]) for r in data.get("rejects", [])
            if (r["decision_time"], _rej_code(r, reject_key), r["side"]) in keys}


def check_sizing_columns(dec_path: str, enabled: bool) -> None:
    """**加密域**：定仓列只许给一列（老板 2026-11-02 裁决：策略层负责说清按哪个算）。

    边界（老板原话：「引擎应该是不受影响的，它可以接受多种方式」）：
    · **引擎**照收 `qty` / `weight` / `frac`（都归一到"标的 + 数量"，和交易所一样）；
    · **策略层**必须只产出一列 —— 同一行既给 `weight` 又给 `frac`，说明作者自己没说清
      是"目标名义"还是"保证金×杠杆"，引擎只能静默挑一个，报数时谁也解释不清。

    ⇒ 本函数是**策略层**的 fail-closed：多列 ⇒ `BadArgs` 点名行数、列名与样例。
    由域表 `DomainSpec.single_sizing_column` 决定（只有加密 True；A 股/期货是独立系统，行为不动）。
    """
    if not enabled:
        return
    import duckdb                                                    # noqa: PLC0415

    cols_present = ("qty", "weight", "frac")
    con = duckdb.connect()
    try:
        cols = {r[0] for r in con.execute(
            "DESCRIBE SELECT * FROM read_parquet(?)", [dec_path]).fetchall()}
    finally:
        con.close()
    present = [c for c in cols_present if c in cols]
    if len(present) < 2:
        return
    expr = " + ".join(f"(CASE WHEN {c} IS NOT NULL THEN 1 ELSE 0 END)" for c in present)
    con = duckdb.connect()
    try:
        n = con.execute(
            f"SELECT count(*) FROM read_parquet(?) WHERE {expr} > 1", [dec_path]
        ).fetchone()[0]
        if not n:
            return
        sample = con.execute(
            f"SELECT ts_code, time, {', '.join(present)} FROM read_parquet(?) "
            f"WHERE {expr} > 1 ORDER BY time LIMIT 3", [dec_path]
        ).fetchall()
    finally:
        con.close()
    raise BadArgs(
        f"定仓列冲突：**{n} 行**同时给了 {present} 中的多列 —— 策略必须只产出一列。"
        f"加密域的写法是 `frac`（保证金 = 权益 × frac）+ `leverage`（整数）⇒ 名义 = 保证金 × 杠杆；"
        f"要按比例配就用 `weight`；要精确数量就用 `qty`。样例（time 最早的 3 行）：{sample}")


def _n_sig_rows(df) -> int:
    """信号腿行数（note 以 sig: 开头）—— 剪枝守门用（2026-10-05 review）。"""
    if df is None or len(df) == 0 or "note" not in getattr(df, "columns", []):
        return 0
    return int(df["note"].astype(str).str.startswith("sig:").sum())


def _prune_mgr_decisions(mgr, keys: set, t_ty: str, is_ts: bool | None = None,
                         day_offset_s: float | None = None):
    """**只从 manage 侧**剪掉被拒决策，返回新的 ManageResult（信号腿一行不动）。

    🔴 2026-10-05 review 复核修正（原结论 low 的依据不成立）：原实现 _drop_manage_decisions
    从**合并后的 final** 按 (time, code, action) 删行，而该键**不区分来源** —— 加密双向路径下
    manage 的止损/平仓与信号腿同刻、同标的、同 action 时，**信号腿被一起删掉**。
    实测产物 run_cost_ab_5m_263089：entries = 679 个 sig:open + 703 个 sig:close，
    而 decisions_final 只有 640 + 601（+321 manage）= 1562 ⇒ **39 个开仓腿、102 个平仓腿
    在终跑里根本不存在**（终跑 trades 679 笔，141 个丢失键同刻命中 0 ⇒ 确实没执行），
    与已修的 critical 同族（信号 != 执行）。现口径：manage 侧剪枝后重新 merge ——
    拒单照样清零、信号腿不再受损；守门断言见 _n_sig_rows（pipeline 调用处）。
    """
    if not keys or mgr is None or len(getattr(mgr, "decisions", [])) == 0:
        return mgr
    rk = _mgr_row_keys(mgr.decisions, t_ty, is_ts, day_offset_s)
    keep = [i for i, kk in enumerate(rk) if kk not in keys]
    if len(keep) == len(rk):
        return mgr
    import dataclasses
    return dataclasses.replace(mgr, decisions=mgr.decisions.iloc[keep].reset_index(drop=True))


def _count_manage_rejects(data: dict[str, Any], mgr_decisions, t_ty: str,
                          is_ts: bool | None = None,
                          day_offset_s: float | None = None,
                          reject_key: str | None = None) -> int:
    """终跑拒单中归属 manage 决策的数量（按 (time, code, side) 匹配，契约 §4 上报口径）。

    `reject_key` 同 `_rejected_manage_keys`：本域声明的拒单列名。
    """
    if mgr_decisions is None or len(mgr_decisions) == 0:
        return 0
    keys = _mgr_time_keys(mgr_decisions, t_ty, is_ts, day_offset_s)
    return sum(1 for r in data.get("rejects", [])
               if (r["decision_time"], _rej_code(r, reject_key), r["side"]) in keys)


def _is_all_syms(x: Any) -> bool:
    """标的声明是不是「全池」标记（`all` / `ALL` / `*`，str 或单元素列表）—— 与
    `sources.materialize_bars_crypto` 的 `all_mode` 判定**同一口径**（两处别各写一套）。"""
    if x is None:
        return False
    xs = [x] if isinstance(x, str) else list(x) if isinstance(x, (list, tuple)) else []
    xs = [str(s).strip().upper() for s in xs if str(s).strip()]
    return len(xs) == 1 and xs[0] in ("ALL", "*")


def _universe_mode(pl: dict, strat) -> str:
    """universe_mode 解析（2026-09-30 池资产化）：pl 覆盖 > CONFIG > 缺省 "union"。

    - "union"（默认，既有行为）：universe 解析为**区间重叠并集**代码集，池区间不下推引擎；
    - "daily"：数据源期额外物化 **in_universe** 列（当日是否在池）——
      把"逐日成分"从每个策略自己 join 池区间表，上提为框架能力。
    """
    m = str(pl.get("universe_mode")
            or (strat.config or {}).get("universe_mode") or "union").strip()
    if m not in ("union", "daily"):
        raise BadArgs(f'universe_mode 须为 "union" 或 "daily"，得到 {m!r}')
    return m


def _eff_params(engine_json: dict, fill_mode: str, defer_max: str, sell_fill,
                defaults_applied: list, rounds) -> dict:
    """生效口径（引擎自报优先）+ 缺省清单 —— 落进 run.json（MINE-01 / PY-02）。

    ⚠️ `defer_max` 对**不吃该旗标的域记 None**（表声明的 `supports_defer_max`：加密/期货）：
    该参数是 A 股专属（推迟成交上限，配合涨跌停/停牌），`_run_exe` 明确不对这些域注入
    （引擎侧对异域旗标 fail-closed）—— 记成 3 会是"假生效值"。
    """
    _cfg = (engine_json or {}).get("config") or {}
    # 2026-10-18（task-3 阶段 2）：判据从 `== "crypto"` 改为**查注册表**
    # （`market_spec(引擎回显的 market)`）；未注册的 market ⇒ None ⇒ 按"支持"记（旧行为）。
    _md = market_spec(_cfg.get("market"))
    _no_defer = _md is not None and not _md.supports_defer_max
    # 🔴 2026-10-21 审查 B2（另一半）：`defaults_applied` 同样不许谎报 —— 对"根本不适用
    # 该旗标"的域，缺省清单里出现 `defer_max` 会让人以为"跑了引擎缺省"，可引擎连旗标都没收到。
    _defaults = [x for x in (defaults_applied or [])
                 if not (_no_defer and x == "defer_max")]
    # 🔴 风控关闭开关的**交付判据**（DEF-20261110-96，2026-11-30）：引擎在 `--json` 顶层给
    # `risk_switches`（两个开关各自的 `given`/`enabled` + `caliber`/`deliverable`）；A 股/期货
    # 不返回该键 ⇒ 两个都记 None（"引擎没报" ≠ "风控关着"）。
    # 为什么放在 `effective_params` 里（而不是另开顶层键）：本块就是"这一轮**实际生效**的口径"，
    # 而"风控开没开"正是交付读数的前提；让它与 fill_mode/capital 同处一格，读报告的人不会漏看。
    _sw = (engine_json or {}).get("risk_switches") or {}
    return {
        "fill_mode": fill_mode,
        "sell_fill": sell_fill,
        "defer_max": None if _no_defer else defer_max,
        "capital": _capital_effective(engine_json),
        # A 股成本四件套的**实际生效值**（引擎回显，含 overridden 清单）—— 加密域无此键 ⇒ None。
        # 成本假设必须进产物：看不见"按什么费率算的"就无法复现（2026-10-12）。
        "fees": _cfg.get("fees"),
        "converge_rounds": rounds,
        "defaults_applied": _defaults,
        # 🔴 DEF-20261110-96：**两个风控开关的 enabled 回显**（缺键 ⇒ None，不臆造 True）
        "no_margin_check": _sw.get("no_margin_check"),
        "no_liquidation": _sw.get("no_liquidation"),
        "risk_caliber": _sw.get("caliber"),
        "deliverable": _sw.get("deliverable"),
    }


def _build_result(*, keep: dict, bars_intraday, decisions, decision_rows, signals,
                  signal_seconds, bars_source, d: dict, fill_mode: str, defer_max,
                  sell_fill, defaults_applied, rounds=None,
                  extra: dict | None = None) -> dict:
    r"""**两种路径共用的返回 interface**（DEF-20261026-10 的落点）。

    修复前：单遍路径（L1604-1640）与两遍路径（L1984-2038）**各手写一份 `res` 字典**，
    共同键 17 个靠人肉同步 ⇒ `corporate_actions` 只在单遍侧存在，两遍侧
    （= 所有 manage 型 run）**静默缺这一段**，且没有任何判据会红。历史上同一形态已踩三次
    （`crypto` 块、`fut` 块、拒单明细，见两遍路径处的注释）。

    现口径：**一个 builder + 一个 `extra`**。
    - `extra` 只放**路径专属块**：单遍 = 无；两遍 = `{"entries", "manage"}`。
    - 其余键（含 `corporate_actions`）**两边都有**，加密/期货引擎不返回该键时值为 `None`
      —— 显式带上"没有"比"键不存在"可判读：前者能区分"没有事件"与"没传上来"。
    - 键序沿用单遍路径的原顺序 ⇒ 单遍 `metrics.json` 逐字节不变（两遍侧多一个键，属本次修复）。

    判据：`tests\test_result_interface_parity.py`（两遍键集 ⊇ 单遍键集 + 负例自证）。
    """
    res = {
        **keep,
        "bars_intraday": bars_intraday,       # 物化后的实际路径（来源 spec 在 keep 里已被覆盖）
        "decisions": decisions,
        "decision_rows": decision_rows,
        # 信号漏斗原始计数（2026-10-07）：产物层据此 + stats/manage 装配 funnel
        "signals": signals,
        "signal_seconds": round(signal_seconds, 3),
        "bars_source": bars_source,
        "perf": d["perf"],
        "stats": d["stats"],
        # 除权除息会计层可观测账（引擎 --json 的 corporate_actions；事件表关闭 / 异域引擎
        # 不返回该键 ⇒ None）。🔴 **两遍路径也必须带**（修复前漏传 ⇒ manage 型 run 到不了产物）。
        "corporate_actions": d.get("corporate_actions"),
        # 加密专属摘要（引擎 --json 的 crypto；A 股路径下引擎不返回该键 → None）。
        # 含 funding_mode/funding_paid/liquidations —— **资金费口径必须看得见**：
        # real 与 fixed 的年化含义不同，藏起来就会把两种口径的结果当同一个数比较。
        "crypto": d.get("crypto"),
        # 期货专属摘要（引擎 `--json` 的 `fut`；A 股/加密路径下引擎不返回该键 → None）。
        # 🔴 **不透传 = 报告里看不到期货的成本与未建模清单**（2026-10-14 实测：`metrics.json`
        # 有 `crypto` 块却**没有** `fut` 块 ⇒ `roll_cost_total` / `unmodeled`（含本轮的换月
        # 价差、涨跌停建不了模、滑点近似）**到不了产物**，看报告的人会以为期货成本已全建模）。
        # 与 `crypto` 同权：**口径必须看得见**，藏起来就会把"记了"与"没记"当同一个数比较。
        "fut": d.get("fut"),
        # 观测项**必须透传**（DEF-20261024-02，老板 2026-10-24「三域都能生成」）：
        # 引擎 `--json` 顶层 `fill_slippage_exposure` = 未建模滑点暴露度（加密域
        # 另有 `crypto.fill_slippage_exposure`；A 股/期货是 `applicable=false` 占位块）。
        # 漏传 ⇒ 产物里 `null`，判据④"三域都能生成"在产物层就断了（实测踩过一次）。
        "fill_slippage_exposure": d.get("fill_slippage_exposure"),
        # **未建模清单**（DEF-20261110-59，2026-11-11）：引擎 `--json` 顶层 `unmodeled`
        # （A 股/ETF 从无到有；期货/加密的清单在各自的 `fut` / `crypto.costs` 块里）。
        # 不透传 = 引擎报了也到不了产物 ⇒ 读报告的人照样把「ST 封板判定错」「过户费漏算」
        # 当成已精确建模（这正是本项目最怕的 silent 失效形态）。
        # 只加一个顶层键：A 股/ETF 从此有；缺键（旧引擎）⇒ None。
        "unmodeled": d.get("unmodeled"),
        # 🔴 **拒单明细必须透传**（2026-10-02 交付评估）：原先只留 `stats.rejects` 计数，
        # 实测 manage run 有 **103 笔**"资金不足：可用 −41.81"被拒单却**看不到原因**
        # （要绕过 pipeline 手搓 `strategy.exe backtest` 才能拿到明细）。
        # 拒单是"策略被资金/规则挡住"的唯一可见信号，藏起来等于静默。
        "rejects": d.get("rejects", []),
        "trades_head": d["trades"][:5],
        "trades_all": d["trades"],
        "equity": d["equity"],
        # 生效口径与缺省清单（MINE-01/PY-02）：产物记"实际生效"而非"传入"。
        "effective_params": _eff_params(d, fill_mode, defer_max, sell_fill,
                                        defaults_applied, rounds),
    }
    if extra:
        # ⚠️ 只许放**路径专属**键（单遍 = 无；两遍 = entries / manage）。
        # 往这里塞"两边都该有"的键 = 又回到"两份字典靠人同步"的老路。
        res.update(extra)
    return res


def _manage_slow_warn(events: int, seconds: float) -> dict | None:
    r"""manage 段的**慢/大**判据（DEF-20261026-13 A：可观测，**不改行为**）。

    为什么需要它（2026-10-25 实测）：历史 2,380 个带 manage 的 run 里，`manage.seconds`
    中位 0.2s / p90 2.1s / **max 284.1s**，>60s 的有 6 个 —— 而框架**没有任何超时或事件数
    告警**：分钟级 + 重 manage 的策略会**静默**跑几分钟，人以为卡死；事后也只能从
    `metrics.json` 的 `manage.seconds` 反查。

    口径（刻意与产物字段同源，免得"告警说的数"与"产物记的数"是两个东西）：
    - `events` = `FutManageResult/CryptoManageResult/ManageResult.events`（事件轴条数；
      注意它按 **bars 全段** 而非回测窗口，2 个月窗口也有 790 个事件）；
    - `seconds` = **末轮** manage 的墙钟（= 产物 `manage.seconds` 的同一个值）。
    ⚠️ **rc 不动**：让慢 run 变红属口径变更（会红一批存量 run），须老板表态。
    """
    why: list[str] = []
    if int(events) > _MANAGE_SLOW_EVENTS:
        why.append(f"events={int(events)} > {_MANAGE_SLOW_EVENTS}")
    if float(seconds) > _MANAGE_SLOW_SECS:
        why.append(f"seconds={float(seconds):.1f} > {_MANAGE_SLOW_SECS:g}")
    if not why:
        return None
    print(f"[warn] manage 段偏慢：{'；'.join(why)}（末轮）—— 事件轴按 bars 全段而非回测窗口，"
          f"重 manage 的策略会静默跑很久。本告警**不改任何决策与绩效**（rc 仍 0），"
          f"产物见 `manage.slow_warn`。", file=sys.stderr)
    return {"events": int(events), "seconds": round(float(seconds), 3), "why": why,
            "thresholds": {"events": _MANAGE_SLOW_EVENTS, "seconds": _MANAGE_SLOW_SECS}}


def _emit_report(res: dict, *, strat, strategy_path: str, bars: str, out_dir, pl: dict,
                 start, end, fill_mode: str) -> None:
    r"""按规范落盘回测产物（正本 apps/strategy/reports.py）；`report_root=None` 显式跳过。

    默认写入 E:\A-data\报告\回测\<策略名>\<时刻>_<区间>_<模式>\；
    测试传 report_root=None 避免污染产物区。
    """
    if "report_root" in pl and pl["report_root"] is None:
        return
    from . import reports as _reports
    pool_fp = None
    _pool_err = None
    try:
        from .universe import resolve as _uresolve
        spec = strat.config.get("universe") or []
        if spec:
            s0 = start or str(strat.config["period"][0])
            e0 = end or str(strat.config["period"][1])
            _um = _universe_mode(pl, strat)
            pool_fp = _uresolve(spec, s0, e0, daily=(_um == "daily"))
            pool_fp.pop("codes", None)          # 指纹不存全量代码
            _iv = pool_fp.pop("intervals", None)
            pool_fp["universe_mode"] = _um      # 逐日模式的口径留痕（2026-09-30）
            if _iv is not None:
                pool_fp["intervals_n"] = len(_iv)
                pool_fp["intervals_sha256"] = hashlib.sha256(
                    "\n".join(f"{c}|{a}|{b}" for c, a, b in _iv).encode("utf-8")
                ).hexdigest()
    except Exception as e:                       # noqa: BLE001 —— 池指纹失败不阻断
        # 🔴 **错误必须留痕，不能纯吞**（2026-10-02 全项目审查 SP-04 修）：
        # 原先 `except Exception: pool_fp = None` 把**所有**错误（含代码缺陷导致的
        # AttributeError）都静默降级成"没有池指纹" ⇒ 加密 run 的产物/manifest
        # 静默缺 universe 指纹（A 股有），复现凭据只剩策略文件；
        # 真正的 resolve 缺陷也被一并掩盖，没人会去修。
        # 语义不变（仍不阻断回测），但把异常类型与消息带进产物与 stderr。
        pool_fp = None
        _pool_err = f"{type(e).__name__}: {e}"
        print(f"[warn] universe 指纹解析失败（不阻断回测）：{_pool_err}",
              file=sys.stderr)
    try:
        # `market` 从**装配元数据**取（`materialize_bars_crypto` 会写 `"market": "crypto"`），
        # 而不是当参数传 —— `_emit_report` 的签名里没有它，写 `market=market` 会抛
        # NameError 并被下面的 `except Exception` **静默吞成 report_error**
        # （2026-10-02 本会话实测踩到：报告没落盘、测试里"未找到 report.md"）。
        # ⚠️ 2026-10-18：缺省值取**注册表的缺省域 market**（元数据缺失时不再写字面量）。
        _market = str((res.get("bars_source") or {}).get("market")
                      or DOMAINS[DEFAULT_DOMAIN_KEY].market)
        run_dir = _reports.write_run_artifacts(
            res, strategy_path=strategy_path, strategy_name=strat.name, out_dir=str(out_dir),
            report_root=pl.get("report_root"), bars_path=bars,
            start=start, end=end, mode=str(pl.get("mode", "full")),
            params=strat.params, pool=pool_fp, pool_error=_pool_err,
            market=_market,
            fill_mode=(res.get("effective_params") or {}).get("fill_mode") or fill_mode,
            sell_fill=(res.get("effective_params") or {}).get("sell_fill"),
            # 🔴 2026-10-21 审查 B2：**不许 `or 3`**。`_eff_params` 对 crypto/fut 已把
            # defer_max 记成 None（"引擎不吃该旗标"），这里再 `or 3` 就把假生效值写回 run.json：
            # 同一 run 的 `run.json.defer_max="3"` 与 `metrics.effective_params.defer_max=null`
            # **自相矛盾**（3 份真实 crypto/fut run 复现），而 run.json 是复现凭据 ⇒
            # 后人无法分辨"真用了 3"与"根本不适用"。缺省要落 **null**，别落一个假数字。
            defer_max=(res.get("effective_params") or {}).get("defer_max"),
            index_code=pl.get("index_code", "000300.SH"),
            capital=(res.get("effective_params") or {}).get("capital"),
            defaults_applied=(res.get("effective_params") or {}).get("defaults_applied"),
            converge=int(pl.get("converge", MANAGE_CONVERGE_DEFAULT)) if strat.manage is not None else None,
            comparison_md=pl.get("comparison_md"),
            # 段标注（DEF-20261022-09）：sweep 传 in_sample/out_of_sample，手工 backtest 缺省
            # `unsegmented`（= "管线不知道这段有没有被拿去调参"的诚实缺省）。
            sample=pl.get("sample"))
        res["run_dir"] = run_dir
        # ---- 溯源回填（DEF-20261022-15 / DEF-20261023-01，2026-10-23）----
        # 落盘之后才知道 artifact_dir；`strategy_file`/`strategy_name` 一并在这里补进
        # run.json（原 run.json 只有 `strategy` 的 **basename**，变体与基线不可区分）。
        _tr = _patch_artifact_trace(
            run_dir, _trace_identity(strategy_path, strat.name))
        _patch_report_note(run_dir, _tr)
        res.update(_tr)                  # 同一条 trace 进 CLI `--json`，口径不二写
    except Exception as e:                       # noqa: BLE001 —— 产物失败不阻断回测结果
        # 🔴 2026-10-13：`{type}: {msg}` 对"元组解包失败"这类错误**完全不够定位**
        # （实测只得到 `ValueError: too many values to unpack (expected 2)`，
        #  连是哪个函数、哪一行都没有）。`ADATA_DEBUG=1` 时打印完整栈。
        if os.environ.get("ADATA_DEBUG"):
            import traceback
            traceback.print_exc()
        res["report_error"] = f"{type(e).__name__}: {e}"
        # ⚠️ 静默吞掉产物错误会让"报告没生成"变成无声事件（本会话就踩了）——
        # 至少打到 stderr，别让人对着空目录猜。
        print(f"[warn] 回测产物落盘失败（不阻断回测结果）：{res['report_error']}",
              file=sys.stderr)


def _patch_extra_cols(run_dir: "str | None", *audits: "dict | None") -> dict:
    r"""把 **decisions 列审计**（DEF-20261026-20）补进 `run.json` / `metrics.json`。

    为什么必须进产物，而不是只打一行 stderr：本单的病根是**静默** —— 策略作者以为
    `AS stop_loss` 设了风控，而该列在 Python 写入侧就被丢掉（引擎白名单看不到它）。
    警告只在跑的那一刻出现在终端里，事后看产物的人（含 Agent）仍会以为它生效过。
    ⇒ 落到产物（`extra_cols` / `extra_cols_sites`），让"这个 run 写过但没生效的列"可事后核。

    **只写非空项**（`merge_audits` 的语义）⇒ 干净 run 的 `run.json` / `metrics.json`
    key 集与改动前**完全一致**（既有 run 的可比性不受影响）。
    回填机制沿用 `_patch_sizing_ref` / `_patch_artifact_trace`（读 → 合 → `.tmp` → `os.replace`）。
    """
    from .decision_cols import merge_audits
    info = merge_audits(*audits)
    if not info or not run_dir:
        return info
    for name in ("run.json", "metrics.json"):
        p = Path(run_dir) / name
        if not p.exists():
            continue
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            d.update(info)
            tmp = p.with_suffix(p.suffix + ".tmp")
            tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, p)
        except Exception as e:                       # noqa: BLE001 —— 回填失败不阻断回测
            print(f"[warn] decisions 列审计回填 {name} 失败：{type(e).__name__}: {e}",
                  file=sys.stderr)
    return info


def _patch_sizing_ref(run_dir: "str | None", meta: dict) -> None:
    """把「权益反馈轮」信息补进产物（run.json / metrics.json）。

    产物由**最后一轮**写出，而反馈轮次信息在它之后才知道 ⇒ 显式回填（原子写）。
    复现凭据必须自证"这次的目标金额是按哪一轮的权益算的"——否则事后无法分辨
    某次 run 用的是 NAV 代理（近似）还是实际权益（精确）。
    """
    if not run_dir:
        return
    import json
    import os
    for name in ("run.json", "metrics.json"):
        p = Path(run_dir) / name
        if not p.exists():
            continue
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            d["sizing_ref"] = meta
            tmp = p.with_suffix(p.suffix + ".tmp")
            tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, p)
        except Exception as e:                       # noqa: BLE001 —— 回填失败不阻断
            print(f"[warn] sizing_ref 回填 {name} 失败：{type(e).__name__}: {e}",
                  file=sys.stderr)


#: 溯源字段（DEF-20261022-15 / DEF-20261023-01）—— 产物里"这条 run 是哪个文件跑的、交在哪"。
#: **纯新增**：不参与任何绩效计算，`perf` / `stats` / `window_perf` 逐位不变（判据见缺陷单清理轮）。
TRACE_KEYS: tuple[str, ...] = ("strategy_file", "strategy_name", "strategy_stem",
                               "strategy_name_mismatch", "artifact_dir")


def _trace_identity(strategy_path: str, strategy_name: str) -> dict[str, Any]:
    r"""源策略文件 × `CONFIG.name` 的溯源指纹（**只记不拦**）。

    两个缺陷单的共同病灶是"产物不知道自己是谁跑出来的"：

    - DEF-20261022-15：`metrics.json` 只有指向**临时**中间目录的 `out_dir`，事后要按
      `run.created_at` 反推正式产物目录才能拿到 `benchmark_curve.csv`；
    - DEF-20261023-01：策略变体复制时沿用 `CONFIG["name"]` ⇒ 产物落进**原策略**的同名目录，
      而 `run.json` 只记 `strategy` 的**basename**、`metrics` 只记调用侧传来的路径串
      ⇒ 分不清是哪个文件跑的（实测 `crypto_trend_daily_sw.py` 与基线同名同目录）。

    ⚠️ **刻意不 fail-closed**：单子里写明了反方考量 —— 强制 `name == 文件名` 会禁掉
    "一个文件多种配置"（`--params` 切变体）的合法用法。所以这里只把两者记进产物，
    并在 report.md 顶部提示；拦不拦留给策略作者。

    `strategy_stem` / `strategy_name_mismatch` 是**派生字段**：让"名字是否漂移"成为
    机器可判的布尔，而不是让人每次都重新算 stem 去比。
    """
    sf = os.path.abspath(str(strategy_path))
    stem = os.path.splitext(os.path.basename(sf))[0]
    name = str(strategy_name)
    return {"strategy_file": sf, "strategy_name": name, "strategy_stem": stem,
            "strategy_name_mismatch": stem != name}


def _patch_artifact_trace(run_dir: str | None, trace: dict) -> dict:
    r"""把溯源字段补进 `run.json` / `metrics.json`（原子写），返回**完整** trace。

    为什么要"回填"而不是让 `reports.write_run_artifacts` 直接写：`artifact_dir` 就是产物
    目录本身，**落盘之后才知道**；而且 `reports.py` 不在本轮写域内。回填沿用
    `_patch_sizing_ref` 的同款机制（读 → 合 → `.tmp` → `os.replace`），三份字段由
    **同一个 dict** 写入 ⇒ 两处产物不会出现两种口径。
    """
    full = {**trace, "artifact_dir": os.path.abspath(str(run_dir)) if run_dir else None}
    if not run_dir:
        return full
    for name in ("run.json", "metrics.json"):
        p = Path(run_dir) / name
        if not p.exists():
            continue
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            d.update(full)
            tmp = p.with_suffix(p.suffix + ".tmp")
            tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, p)
        except Exception as e:                       # noqa: BLE001 —— 回填失败不阻断回测
            print(f"[warn] 溯源字段回填 {name} 失败：{type(e).__name__}: {e}", file=sys.stderr)
    return full


#: report.md 顶部提示的幂等标记（缺陷单号即可，别再加隐藏注释 —— 读报告的人也要能搜到）
_REPORT_NOTE_MARK = "DEF-20261023-01"


def _patch_report_note(run_dir: str | None, trace: dict) -> bool:
    r"""`report.md` **顶部**加一条"源文件名 ≠ `CONFIG.name`"的提示（DEF-20261023-01）。

    - 插在 H1（`# 回测报告：…`）之后：首行保持不动（既有读者/测试按首行识别报告）；
    - **幂等**：已含标记即跳过（重复回填/重跑补丁不会叠字）；
    - **保持行尾族**：按原文件的 CRLF/LF 族写回（本仓踩过"改一处把整份文件行尾换了"的坑，
      见 AGENTS 已知陷阱 7）；
    - 只做纯文本插入，不动其它任何行/段。
    """
    if not run_dir or not trace.get("strategy_name_mismatch"):
        return False
    p = Path(run_dir) / "report.md"
    if not p.exists():
        return False
    try:
        raw = p.read_bytes()
        text = raw.decode("utf-8")
        if _REPORT_NOTE_MARK in text:
            return True
        crlf = "\r\n" in text
        norm = text.replace("\r\n", "\n")
        lines = norm.splitlines(keepends=True)
        note = [
            "\n",
            "> ⚠️ **源策略文件名与 `CONFIG.name` 不一致**（" + _REPORT_NOTE_MARK
            + "，只记不拦）：`strategy_file` = `" + str(trace.get("strategy_file")) + "`"
            + "（文件名 `" + str(trace.get("strategy_stem")) + "`），`CONFIG.name` = `"
            + str(trace.get("strategy_name")) + "` ⇒ 本 run 产物落 "
            + "`报告/回测/" + str(trace.get("strategy_name")) + "/`，"
            + "与**同名策略的其它变体共用同一目录** ⇒ \"按目录取最新 run\"的脚本可能取到别的变体。\n",
            "> 溯源一律以 `metrics.json` / `run.json` 的 `strategy_file`（绝对路径）为准。\n",
        ]
        idx = 0
        for i, ln in enumerate(lines[:5]):
            if ln.lstrip().startswith("# 回测报告"):
                idx = i + 1
                break
        out = "".join(lines[:idx] + note + lines[idx:])
        if crlf:
            out = out.replace("\n", "\r\n")
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_bytes(out.encode("utf-8"))
        os.replace(tmp, p)
        return True
    except Exception as e:                           # noqa: BLE001 —— 提示失败不阻断产物
        print(f"[warn] report.md 溯源提示写入失败：{type(e).__name__}: {e}", file=sys.stderr)
        return False


#: run 目录里**可重建的大中间件**前缀（basename 前缀匹配）—— 与 `sweep._clean_inputs` 同口径。
_INPUT_BIG_PREFIXES = ("bars", "ind", "entries")


def _prune_run_inputs(out_dir: str, pl: dict[str, Any], run_dir: str | None) -> dict[str, Any]:
    r"""DEF-20261026-17（P1）：**成功** run 落盘后删可重建的大中间件。

    为什么要有它
    ------------
    单 run 的 `inputs/` 占 99%（A 股日线 2 个月 89.9 MB；加密 1m 单次可达 4.66 GB），
    而它**可从 lake 重新物化**（同 spec 重跑即得）。重放对拍（backtest-cli 铁律 5）需要的是
    `decisions*` + `manage_state*`，**不是 bars** —— 所以删它是安全的、且不损可复现性。

    三条纪律（缺一条就是事故）
    ------------------------
    1. **只在成功路径调用**（调用点保证）：失败 run 要留原始件供复盘；
    2. `pl["keep_inputs"]`（CLI `--keep-inputs`）⇒ 一件不删（研究/归档场景）；
    3. 只删 `bars*/ind*/entries*` 前缀的 `*.parquet`；`.source.json` 等小件**保留**（溯源用）。

    顺序：必须在 `_emit_report` **之后**调用 —— 报告里要 `_sha256_file(bars)`，
    先删就没法算 sha 了。

    结果回填 `metrics.json` 的 `inputs_pruned`（**只增不改义**），让"这份 run 为什么没有 bars"
    在产物里自解释，而不是让人去猜。
    """
    info: dict[str, Any] = {"removed_n": 0, "removed": [], "kept_n": 0, "reason": ""}
    if pl.get("keep_inputs"):
        info["reason"] = "keep-inputs"
        return info

    victims: list[tuple[str, int]] = []
    kept: list[str] = []
    for root, _dirs, files in os.walk(out_dir):
        for name in files:
            low = name.lower()
            p = os.path.join(root, name)
            rel = os.path.relpath(p, out_dir)
            if low.endswith(".parquet") and low.startswith(_INPUT_BIG_PREFIXES):
                try:
                    victims.append((p, os.path.getsize(p)))
                except OSError:
                    kept.append(rel)
            else:
                kept.append(rel)

    removed: list[str] = []
    freed = 0
    for p, size in victims:
        try:
            os.remove(p)
            removed.append(os.path.relpath(p, out_dir))
            freed += size
        except OSError as e:                                 # noqa: BLE001 —— 删不掉不阻断交付
            kept.append(os.path.relpath(p, out_dir))
            print(f"[warn] 中间件删除失败（{type(e).__name__}）：{p}", file=sys.stderr)

    info.update(removed=removed, removed_n=len(removed), kept_n=len(kept),
                freed_mb=round(freed / 1024 / 1024, 1), reason="success")

    if run_dir:
        mp = Path(run_dir) / "metrics.json"
        if mp.exists():
            try:
                d = json.loads(mp.read_text(encoding="utf-8"))
                d["inputs_pruned"] = info
                tmp = mp.with_suffix(mp.suffix + ".tmp")
                tmp.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(tmp, mp)
            except Exception as e:                           # noqa: BLE001 —— 回填失败不阻断
                print(f"[warn] inputs_pruned 回填失败：{type(e).__name__}: {e}", file=sys.stderr)
    return info


def _capital_effective(engine_json: dict) -> float | None:
    """引擎**自报的生效 capital**（`config.capital`）。

    2026-10-03 review PY-02：产物原先只记"传入值"，`capital=null` 实跑 1e6
    ⇒ 按 run.json 复现得不到同结果（引擎自报的生效 config 被整个丢弃）。
    """
    try:
        return float(((engine_json or {}).get("config") or {}).get("capital"))
    except (TypeError, ValueError):
        return None


def _decisions_digest(final) -> str:
    """最终决策集指纹（收敛判据：相邻两轮决策集一致 → 不动点）。"""
    import hashlib
    import pandas as pd
    d = final.copy()
    d["_t"] = pd.to_datetime(d["time"]).astype(str)
    sub = d[["_t", "action", "ts_code", "qty"]]
    lines = ["|".join(str(v) for v in row) for row in sub.itertuples(index=False, name=None)]
    return hashlib.sha1("\n".join(sorted(lines)).encode("utf-8")).hexdigest()


#: `--converge-tol` 允许的**键列**（必须逐位相同的列；数值列才走容差）。
#: 键列漏一个 ⇒ 两轮"看起来稳"但决策集其实换了行 ⇒ 假收敛，所以这里宁多勿少。
_CONVERGE_KEY_COLS: tuple[str, ...] = ("ts_code", "action", "note")
#: 走**相对容差**比较的数值列（决策量本身）。
_CONVERGE_NUM_COLS: tuple[str, ...] = ("qty", "frac", "weight", "leverage",
                                       "close_frac", "prio")


def _decisions_close(a, b, tol: float) -> bool:
    """两轮决策集是否**在容差内**等价（`--converge-tol` 非 0 时的稳判据）。

    为什么需要它（DEF-20261022-19 的病灶）：原判据是"相邻两轮决策集**逐位相同**"。
    只要 manage 里有**连续量**（`reduce(1 - tgt/cur)` 的比例、目标权重的差额），这条不动点
    条件基本不可能成立 ⇒ 实测 `btc_ts_momentum2.py` prev 锚点 **4/4 轮不收敛**
    （pruned 146→158→8→70），研究侧被卡死。

    口径（刻意保守，且在 `tol=0` 时与 `_decisions_digest` **等价**）：
      ① **行数相同**、② 键列（`ts_code/action/note`）+ 时间列**逐位相同**、
      ③ 数值列的**相对差** ≤ tol（`|x−y| ≤ tol × max(|x|,|y|)`；两端都空算相等）。
    ⇒ `tol=0` 就退化成"逐位相同"（浮点 `x==y`），因此**默认路径一个比特都不变**
    （负对照：既有 run 的 `decisions_final.parquet` sha256 不变）。
    """
    import numpy as np
    import pandas as pd
    if a is None or b is None:
        return False
    if len(a) != len(b):
        return False
    if len(a) == 0:
        return True
    x = a.reset_index(drop=True)
    y = b.reset_index(drop=True)
    xt = pd.to_datetime(x["time"]).astype("int64").to_numpy()
    yt = pd.to_datetime(y["time"]).astype("int64").to_numpy()
    if not np.array_equal(xt, yt):
        return False
    for c in _CONVERGE_KEY_COLS:
        xa = x[c].astype(str).to_numpy() if c in x.columns else np.array([""] * len(x))
        ya = y[c].astype(str).to_numpy() if c in y.columns else np.array([""] * len(y))
        if not np.array_equal(xa, ya):
            return False
    for c in _CONVERGE_NUM_COLS:
        if c not in x.columns and c not in y.columns:
            continue
        xa = (pd.to_numeric(x[c], errors="coerce").to_numpy(dtype="float64")
              if c in x.columns else np.full(len(x), np.nan))
        ya = (pd.to_numeric(y[c], errors="coerce").to_numpy(dtype="float64")
              if c in y.columns else np.full(len(y), np.nan))
        both_nan = np.isnan(xa) & np.isnan(ya)
        if bool(np.any(np.isnan(xa) ^ np.isnan(ya))):
            return False                       # 一侧有值一侧空 = 语义变了，不是精度差
        if tol <= 0.0:
            same = (xa[~both_nan].view(np.uint64) == ya[~both_nan].view(np.uint64))
            if not bool(np.all(same)):
                return False
            continue
        diff = np.abs(xa - ya)
        scale = np.maximum(np.abs(xa), np.abs(ya))
        ok = both_nan | (diff <= tol * np.maximum(scale, 1e-12))
        if not bool(np.all(ok)):
            return False
    return True


def _run_account_loop(
    *, strat, bars: str, entries_buy: str, out_dir: Path, extra: list[str],
    fill_mode: str, defer_max: str, exe: str, t_ty: str | None,
    capital: float, manage_fn, ind_path: str | None, segments: int,
    max_pos: int, reject_key: str | None = None,
) -> dict[str, Any]:
    r"""**P3 段间编排**（2026-10-19）：把长区间切成 N 段，段间用**真实账户**推进。

    与既有两遍路径的区别（这也是做它的理由）：
      · 两遍路径：manage 的参考态 = **幻想试跑态**（capital=1e9 / size_fraction=1e-4）+ 冻结
        + converge 迭代 ⇒ 目标仓位原语的差额按幻想持仓算（实测只用 24% 资金）；
      · 本函数：第 k 段跑完，引擎把**全精度账户**（`--emit-account`）与**含段初持仓的
        state 三件套**（`--emit-state`）交给第 k+1 段 ⇒ 每段的 manage 看到的是**真账户**。
        **不做全局迭代**（实测 `prev` 模式在目标仓位类策略上不收敛，见策略层契约 §3.2）。

    段边界语义（写死）：
      · 切段按**开仓决策的 time** 去重后均分（`pl["account_loop_segments"]`，缺省 4）；
      · 每段只喂落在 `[lo, hi)` 内的开仓决策 + 该段 manage 出的出场决策；
      · 跨段挂单（决策在段末、成交在段首）**不被接续** —— 这是分段的已知代价，
        所以段数越多越偏离一次跑；它是"真账户反馈"换来的。

    仅 A 股/ETF（续跑快照是 `Pf` 格式；加密/期货账本独立，引擎侧 fail-closed）。
    """
    import pandas as pd

    from .managed import ManageResult, bars_time_type, merge, write_decisions

    eb = pd.read_parquet(entries_buy)
    times = sorted(eb["time"].astype(str).unique().tolist())
    n = max(1, min(int(segments), len(times)))
    cuts = [times[i * len(times) // n] for i in range(n)] + ["9999-12-31 23:59:59"]
    if t_ty is None:
        t_ty = bars_time_type(bars)

    state_dir: Path | None = None
    account: Path | None = None
    trades_all: list[dict] = []
    equity_map: dict[str, float] = {}
    seg_log: list[dict] = []
    mgr_rejects_n = 0
    for k in range(n):
        lo, hi = cuts[k], cuts[k + 1]
        mask = (eb["time"].astype(str) >= lo) & (eb["time"].astype(str) < hi)
        buy_k = eb.loc[mask]
        buy_p = out_dir / f"seg{k:02d}_buy.parquet"
        write_decisions(buy_k, bars, str(buy_p), t_ty=t_ty)
        # 🔴 2026-10-21 审查 X1（P0）：每段都必须告诉引擎**本段窗口上界**。
        #    不给 `--as-of` 时引擎把整个 bars 窗口的交易日都算进权益横轴 ⇒ 段 k 的曲线
        #    覆盖 2023-07~2026-09 全区间（而现金/持仓只是段 k 的），合并后后段整段覆盖前段。
        #    实测现存产物：三段各 790 行、全从 1,000,000 起步，复算总收益 −70.17%。
        _hi_day = str(hi)[:10]
        _seg_asof = ["--as-of", _hi_day]
        # 🔴 第一段必须先"只买跑一遍"拿到 state，否则 manage 没得跑 ⇒ 段内完全没有出场逻辑
        #    （2026-10-19 实测：段0 manage 决策 0 条，最终权益只有一次跑的 24%）。
        #    与既有两遍路径的区别只在**资金口径**：这里用**真实 capital** 跑只买（不是 1e9 幻想态），
        #    所以 manage 看到的持仓规模与真实一致。
        if state_dir is None:
            trial_state = out_dir / "seg00_trial_state"
            _run_exe(exe, bars, str(buy_p), fill_mode, defer_max,
                     list(extra) + _seg_asof + ["--emit-state", str(trial_state)])
            state_dir = trial_state
        mgr_dec = None
        if state_dir is not None:
            mgr = manage_fn(strat, str(state_dir), bars_path=bars,
                            anchors_dir=str(state_dir), capital=capital,
                            ind_path=ind_path)
            if not mgr.decisions.empty:
                m = (mgr.decisions["time"].astype(str) >= lo) & \
                    (mgr.decisions["time"].astype(str) < hi)
                mgr_dec = mgr.decisions.loc[m].reset_index(drop=True)
        if mgr_dec is not None and not mgr_dec.empty:
            dec_df = merge(buy_k, ManageResult(decisions=mgr_dec, blocks=[], scales=[],
                                               events=0, seconds=0.0))
        else:
            dec_df = buy_k
        dec_p = out_dir / f"seg{k:02d}_decisions.parquet"
        write_decisions(dec_df, bars, str(dec_p), t_ty=t_ty)

        acc_k = out_dir / f"seg{k:02d}_account.json"
        st_k = out_dir / f"seg{k:02d}_state"
        seg_extra = list(extra) + _seg_asof + ["--emit-account", str(acc_k), "--emit-state", str(st_k)]
        if account is not None:
            seg_extra += ["--resume-from", str(account)]
        _prev_state = state_dir          # manage 用的上一段 state（段0 时是试跑态）
        d = _run_exe(exe, bars, str(dec_p), fill_mode, defer_max, seg_extra)
        trades_all.extend(d.get("trades") or [])
        # 🔴 X1：**按段拼接**（修前是 `equity_map[日期] = 值` 的无条件覆盖 ⇒ 后段吃掉前段）。
        #    重复日期 = 段边界没切干净 ⇒ fail-closed（宁可报错，不许再产出一条伪曲线）。
        for row in d.get("equity") or []:
            _dt = str(row[0])
            if _dt in equity_map:
                raise BadArgs(
                    f"account_loop: 段 {k} 与前序段重复产出权益日 {_dt} —— 段边界不清，"
                    f"合并曲线会重复计账（请检查 cuts / --as-of 上界）")
            equity_map[_dt] = float(row[1])
        # 🔴 X1：让 manage 看到**累计**权益曲线（不是只有本段那几十行）。
        #    `state/equity.parquet` 由引擎按段产出（段界 = 续跑点）；回撤类风控若只有段内
        #    窗口，`.max()` 的分母就被缩到一段里。合并后与"一次跑"同形。
        _new_eq = st_k / "equity.parquet"
        _prev_eq = (_prev_state / "equity.parquet") if _prev_state is not None else None
        if _new_eq.exists() and _prev_eq is not None and _prev_eq.exists() \
                and _prev_eq.parent != _new_eq.parent:
            try:
                _a = pd.read_parquet(_prev_eq)
                _b = pd.read_parquet(_new_eq)
                _c = pd.concat([_a, _b], ignore_index=True) \
                    .drop_duplicates(subset=["date"], keep="last") \
                    .sort_values("date").reset_index(drop=True)
                # 🔴 原子 + 读回（DEF-20261110-83，2026-11-11）：`state/equity.parquet` 是
                # **段间续跑**的状态载体 —— 下一段的 manage 用它算回撤；直写会在中途抛错/
                # 磁盘满/进程被杀时留下半截文件，而下一段无人报错。正本 = managed.write_parquet_atomic。
                from .managed import write_parquet_atomic as _wpq
                _wpq(_c, _new_eq)
            except Exception as _e:  # noqa: BLE001
                raise BadArgs(
                    f"account_loop: 累计权益合并失败（state/equity.parquet 契约须含 date 列）：{_e}")
        import collections as _coll

        _eq_rows = d.get("equity") or []
        seg_log.append({
            "segment": k, "lo": lo, "hi": hi,
            "decisions": int(len(dec_df)),
            "manage_decisions": 0 if mgr_dec is None else int(len(mgr_dec)),
            "trades": len(d.get("trades") or []),
            "rejects": len(d.get("rejects") or []),
            # 拒单原因 top3：真账户口径会把"策略想卖但 T+1 卖不掉"这类**可执行性问题**
            # 直接暴露出来（2026-10-19 实测 b2_lowvol 段 0：46/61 决策是「T+1 可卖不足」）。
            # 这是本模式的**产出**而不是噪声，必须可见。
            "reject_top": _coll.Counter(
                str(r.get("reason", ""))[:40] for r in (d.get("rejects") or [])
            ).most_common(3),
            "cash_final": (d.get("stats") or {}).get("cash_final"),
            "resumed": account is not None,
            # 🔴 X1 可观测：本段权益**首末读数**（段间连续性就靠这两列判；
            #    修前每段首行恒 = capital ⇒ 一眼能看出"伪曲线"）。
            "eq_first_day": str(_eq_rows[0][0]) if _eq_rows else None,
            "eq_first": float(_eq_rows[0][1]) if _eq_rows else None,
            "eq_last_day": str(_eq_rows[-1][0]) if _eq_rows else None,
            "eq_last": float(_eq_rows[-1][1]) if _eq_rows else None,
        })
        # 🔴 2026-10-21 审查 **B5**：`manage_rejects` 修前是**常量 0**（只初始化、从不累加）⇒
        #    汇总里"入场信号被 manage 拒掉多少"永远显示 0（真实 46/61 那种量级的可执行性问题
        #    在汇总层被抹平）。按 (决策时刻, 代码, 方向) 与 manage 本段决策集匹配统计。
        if mgr_dec is not None and not mgr_dec.empty:
            # 🔴 2026-10-21 23:00 质检（门禁「未定义名检查」抓到的真缺陷）：原先写的是
            #    `getattr(_rd, "reject_key", None)` —— `_rd` 只在 `run()` 里有，本函数是**另一个
            #    作用域** ⇒ 一旦走到这条分支就 **NameError**（`account_loop` + manage 有决策时必炸）；
            #    且属性名也写错了（DomainSpec 的正本是 `reject_code_key`，见 `_rej_code` docstring）。
            #    修法：由调用方把**本域声明的列名**当参数传进来（`reject_code_key`），本函数不再猜。
            mgr_rejects_n += _count_manage_rejects(
                d, mgr_dec, t_ty, reject_key=reject_key)
        state_dir, account = st_k, acc_k

    # ---------- 拼接（X1 修复后：**按段拼接**，段界对齐续跑点；成交按段序） ----------
    # 段间连续性自检（能红）：后段首行权益 vs 前段末行权益，相对跳变 > 20% ⇒ fail-closed。
    # 正常形态下两者应≈相等（同一天/相邻交易日的 mark），跳变只可能来自"段界口径破了"。
    for _i in range(1, len(seg_log)):
        _pf, _pl = seg_log[_i - 1].get("eq_last"), seg_log[_i].get("eq_first")
        if _pf and _pl and _pf > 0:
            _jump = abs(_pl / _pf - 1.0)
            if _jump > 0.20:
                raise BadArgs(
                    f"account_loop: 段 {_i - 1}→{_i} 权益断崖 {_jump:.2%}"
                    f"（{_pf:.2f} → {_pl:.2f}；段界 {seg_log[_i]['lo']}）—— "
                    f"段边界口径不一致，合并曲线不可信")
    eq_sorted = sorted(equity_map.items())
    nav_rows: list[tuple[str, float, float]] = []
    prev = None
    for dt, v in eq_sorted:
        ret = 0.0 if prev is None or prev == 0 else v / prev - 1.0
        nav_rows.append((dt, ret, v))
        prev = v
    from .returns_oracle import metrics as _metrics
    perf = _metrics(nav_rows, annual_days=244.0)
    cash_final = seg_log[-1]["cash_final"] if seg_log else None
    return {
        "start": eq_sorted[0][0] if eq_sorted else None,
        "end": eq_sorted[-1][0] if eq_sorted else None,
        "perf": perf,
        "stats": {
            "trades": len(trades_all),
            "sells": sum(1 for t in trades_all if t.get("side") == "sell"),
            "rejects": sum(int(x.get("rejects") or 0) for x in seg_log),
            "cash_final": cash_final,
            "equity_final": eq_sorted[-1][1] if eq_sorted else None,
        },
        "trades_all": trades_all,
        "equity": [[dt, v] for dt, v in eq_sorted],
        "account_loop": {
            "segments": n,
            "log": seg_log,
            "resume": "engine-account (Pf.snapshot_full)",
            "manage_rejects": mgr_rejects_n,
        },
    }


#: `pl["sample"]["role"]` 的值域 —— 与 `reports.SAMPLE_ROLES` **逐值相同**（判据见
#: `tests\test_reports.py` 的 `[sample]` 段：两处漂移即红）。
_SAMPLE_ROLES = ("in_sample", "out_of_sample", "unsegmented")


def _sample_of(pl: dict) -> dict | None:
    r"""校验 `pl["sample"]`（in-sample / out-of-sample 段标注，DEF-20261022-09）。

    **只做校验与归一，不猜**：`role` 写错 ⇒ `BadArgs`（不是静默降级成 `unsegmented`）——
    降级会把"填错了"伪装成"没分段"，而本缺陷单要治的正是"状态不可见"。

    形状（产物里落在 `metrics.sample`，正本 = `reports.build_sample_block`）::

        {"role": "in_sample"|"out_of_sample"|"unsegmented",
         "segment": {"start": "YYYYMMDD", "end": "YYYYMMDD"},
         "source": "sweep_train"|"sweep_oos"|"manual"|...}
    """
    s = pl.get("sample")
    if s is None:
        return None
    if not isinstance(s, dict):
        raise BadArgs('pl["sample"] 须为对象：{"role": …, "segment": {start,end}, "source": …}')
    role = str(s.get("role") or "unsegmented")
    if role not in _SAMPLE_ROLES:
        raise BadArgs(f'pl["sample"]["role"] 须 ∈ {list(_SAMPLE_ROLES)}，得到 {role!r}')
    seg = s.get("segment")
    if seg is not None and not isinstance(seg, dict):
        raise BadArgs('pl["sample"]["segment"] 须为对象 {"start": …, "end": …}')
    return {"role": role, "segment": dict(seg or {}), "source": str(s.get("source") or "manual")}


def _lake_snapshot(lake: str | None) -> dict[str, Any]:
    r"""读该 lake 的 DuckLake **当前快照号**（已提交写事务的序号）—— 输入并发写探测（O(1)）。

    为什么用它（缺陷单 DEF-20261022-08）：跑回测期间日更链路在写 lake，实测同一策略两次 run
    的输入快照不同（bars 字节 25,238,032 → 25,134,328、entries 行 335,346 → 335,307），而产物
    里**没有任何字段**说明"本次 run 的输入在跑动过程中变过" ⇒ 跨 run 对比会把"策略变了"与
    "输入变了"当成同一件事。

    为什么不用"重算 bars 全表指纹"：那要重读几十 MB parquet × 两次。DuckLake 每次提交都会在
    `catalog.db` 的 `ducklake_snapshot` 表加一行（实测 crypto 当前 max(snapshot_id)=407437），
    读它**只走 SQLite、不碰 parquet** ⇒ 装配窗口再长也几乎零成本（缺陷单"反方考量"要的就是这个）。
    语义上它严格更敏感（同 lake 的任何提交都会让窗口"脏"），所以宁可见到 `inputs_dirty=true`
    的提示、也不漏；**不据此拒跑**（否则日更时段什么都干不了）。

    `lake=None`（ETF 事实层 parquet / 显式 parquet 快照路径）⇒ 无 lake 可探，返回
    `snapshot_id=None, probe="none"`（**不许**假装"干净"：`probe`/`verified` 把这件事说出来）。
    """
    out: dict[str, Any] = {"lake": lake, "snapshot_id": None, "error": None, "probe": "none"}
    if not lake:
        return out
    try:
        import sqlite3

        from lakedb import LAKES          # scripts\v2 已在模块头进 sys.path（路径单一来源）
        cat = LAKES[lake].catalog
        con = sqlite3.connect(f"file:{cat.as_posix()}?mode=ro", uri=True, timeout=2.0)
        try:
            row = con.execute("SELECT max(snapshot_id) FROM ducklake_snapshot").fetchone()
        finally:
            con.close()
        out.update({"snapshot_id": (int(row[0]) if row and row[0] is not None else None),
                    "probe": "ducklake_snapshot"})
    except Exception as e:                 # noqa: BLE001 —— 探测失败**不阻断回测**，但必须留痕
        out["error"] = f"{type(e).__name__}: {e}"
    return out


def _inputs_block(before: dict[str, Any] | None, after: dict[str, Any] | None,
                  bars_meta: dict[str, Any] | None,
                  funding_meta: dict[str, Any] | None) -> dict[str, Any]:
    r"""装配前后两次探测 → `metrics.inputs` 块 + `inputs_dirty`（缺陷单 DEF-20261022-08 §5）。

    判据（能红，见 `tests\test_artifact_contract.py`）：
      · 无写入时跑一次 ⇒ `dirty=false`；
      · 装配窗口内制造一次写入（或注入桩）⇒ `dirty=true`。
    `verified=false` 表示**探测没做成**（无 lake / 读不到 catalog）——它与"脏=false"是两回事，
    这正是本缺陷单的教训："没有字段"与"字段说干净"必须可区分。
    """
    b_sid = (before or {}).get("snapshot_id")
    a_sid = (after or {}).get("snapshot_id")
    verified = b_sid is not None and a_sid is not None
    bm = bars_meta or {}
    fm = funding_meta or {}
    return {
        "lake": (before or {}).get("lake") or (after or {}).get("lake"),
        "probe": ((after or {}).get("probe") or (before or {}).get("probe") or "none"),
        # 探测失败的原因（两条都记，便于判断是锁 / 缺失 / 权限）
        "probe_error": (after or {}).get("error") or (before or {}).get("error"),
        "snapshot_before": b_sid, "snapshot_after": a_sid,
        "verified": verified,
        "dirty": bool(verified and b_sid != a_sid),
        # 输入指纹（与 run.json 同口径：sha256 + 行数）—— 跨 run 对比前先看这两个是不是同一份输入
        "bars": {"rows": bm.get("rows"), "sha256": bm.get("sha256"),
                 "time_min": bm.get("time_min"), "time_max": bm.get("time_max")},
        "funding": ({"rows": fm.get("rows"), "sha256": fm.get("sha256")} if fm else None),
        "note": ("窗口 = 装配起点 → 终跑结束；`dirty=true` 表示该 lake 在窗口内有提交落地 ⇒ "
                 "本 run 的输入未必与其他 run 是同一份快照，**跨 run 比读数前先核对**"),
    }


def _tiers_env_of(used: list[str], repo: Path, ws: Path) -> str:
    """读**实际使用的**档位文件 `_meta` 里的环境标记（B6 · 2026-11-10）。

    为什么必须有：`mmr_tiers_binance.json` 的 `_meta.env = "testnet"`，而它自述
    "testnet 档位是否等于 live **未验证**"（U-3 未验证项）⇒ 用了它就必须在产物里
    **标明这是未验证的 testnet 档位**，不许让 testnet 值冒充 live。

    返回：`testnet_unverified` / `live` / `unknown`（读不到文件或缺字段）。
    """
    for _nm in ("mmr_tiers_binance.json", "mmr_tiers.json"):
        if _nm not in used:
            continue
        for _root in (repo, ws):
            _p = _root / _nm
            if not _p.exists():
                continue
            try:
                _m = json.loads(_p.read_text(encoding="utf-8")).get("_meta") or {}
            except (OSError, json.JSONDecodeError):
                return "unknown"
            # `source_env`（B6 新增字段）优先，兼容旧文件的 `env`（mmr_tiers_binance.json 用它）
            _env = str(_m.get("source_env") or _m.get("env") or "").strip().lower()
            if _env == "testnet":
                return "testnet_unverified"
            return _env or "unknown"
    return "unknown"


def _maint_tiers_env_of(path: str) -> dict[str, Any]:
    """把「**实际使用的**档位表」的环境/出处搬进产物（DEF-20261130-10，2026-11-30）。

    与 `_tiers_env_of` 的分工：那个只认仓内两份**固定文件名**（B6 自动装配用）；
    这个读**调用方实际给的那条路径**（`--maint-tiers` 指到哪就读哪），三种来源
    （Flag / Config / Table）共用 ⇒ "显式指定"不再是无环境记录的盲区。

    取值规则（都从表自己的 `_meta` 来，不猜）：
    * `env`：`source_env` > `env` > 若 `_meta.sources.bapi.covered>0` 则 `live_bapi` > `unknown`
      （生成器 2026-11-30 起把 bapi 覆盖数写进 `sources`；旧 testnet 表用 `env=testnet`）
    * `caveat`：`venue_caveat` > `caveat` —— 生成器把跨所 caveat 写在前者，
      此前只读 `caveat` ⇒ live 表的 caveat **一个字段都没透传**（同一条 DEF-20261110-81 的残留）
    * `testnet_unverified`：**只有** env 明确以 `live` 开头才算已核实；testnet / unknown 都算未核实
      （fail-safe 方向：宁可多标一条"未核实"，也不许让未知来源冒充 live）
    * `verdict`：机器可判读的三值 `testnet_unverified` / `live` / `unknown`，
      与 `crypto_meta.tiers_env` 同源（后者直接取它，避免两份记录打架）
    """
    p = Path(str(path))
    meta: dict[str, Any] = {}
    try:
        meta = (json.loads(p.read_text(encoding="utf-8")) or {}).get("_meta") or {}
    except (OSError, ValueError):
        meta = {}
    env = str(meta.get("source_env") or meta.get("env") or "").strip().lower()
    if not env:
        _bapi = ((meta.get("sources") or {}).get("bapi") or {})
        env = "live_bapi" if int(_bapi.get("covered") or 0) > 0 else "unknown"
    return {
        "path": str(path),
        "env": env,
        "source": meta.get("source") or "unknown",
        "generated_at": meta.get("generated_at"),
        "caveat": meta.get("venue_caveat") or meta.get("caveat"),
        "meta_found": bool(meta),
        "testnet_unverified": not env.startswith("live"),
        "verdict": ("testnet_unverified" if env == "testnet"
                    else "live" if env.startswith("live") else "unknown"),
    }


def run_backtest_pipeline(pl: dict[str, Any]) -> dict[str, Any]:
    """pl 需含 strategy（策略文件）与 bars（快照）；可选 out_dir/fill_mode/defer_max/exe/
    converge（manage 迭代上限）/max_positions（缺省读策略 params）。"""
    import pandas as pd

    from .loader import apply_params_override, load
    from .runner import run_to_parquet

    strategy_path = str(pl["strategy"])
    # 段标注（DEF-20261022-09）**fail fast**：写错 role 不许一路跑到产物层才炸
    # （那是 `_emit_report` 的 except 吞成 `report_error`，产物里就**没有** sample 段了）。
    pl["sample"] = _sample_of(pl)
    # 🔴 2026-10-21 审查 **B8**：不给 `out_dir` 时**不许**落到策略源码目录。
    #    修前 `Path(pl.get("out_dir") or Path(strategy_path).parent)` —— API 调用方漏传
    #    就把 decisions/state/tmp/entries 一大堆中间产物写进 `examples/ashare/`，
    #    混在策略文件里（既脏仓库又会被下一次"策略目录扫描"当成产物）。
    #    修后：落到**仓内受控暂存区**（`_state/tmp/<策略名>_<pid>_<ts>`），成功与否都能一眼分离。
    if pl.get("out_dir"):
        out_dir = Path(str(pl["out_dir"]))
        out_dir_explicit = True
    else:
        import time as _time
        _repo = Path(__file__).resolve().parents[2]          # E:\A-data（apps\strategy\pipeline.py）
        out_dir = (_repo / "_state" / "tmp"
                   / f"{Path(strategy_path).stem}_{os.getpid()}_{int(_time.time())}")
        out_dir_explicit = False
    out_dir.mkdir(parents=True, exist_ok=True)
    if not out_dir_explicit:
        print(f"[warn] 未给 out_dir ⇒ 中间产物落 {out_dir}"
              f"（2026-10-21 审查 B8：不再写进策略源码目录）", file=sys.stderr)

    strat = load(strategy_path)
    if pl.get("params_override"):
        # 参数覆盖（对照实验/寻优/调参用）：写回 **CONFIG["params"] 本体**；
        # 键未在 params 声明 → bad_args（2026-09-27 参数规范，防拼错静默失效）
        apply_params_override(strat, pl["params_override"])
    if pl.get("universe"):
        # 池覆盖（2026-09-27）：换池 = 调用侧一行参数（kline 源按此解析成分；快照源不受影响）
        strat.config["universe"] = list(pl["universe"])
    # 目标金额口径的**权益反馈通道**（2026-10-11）：管线把上一轮的**实际权益**（parquet 路径）
    # 注入 params，策略侧 `p.get("equity_ref")` 读取；未注入时策略用自己的近似口径（NAV 代理）。
    # 🔴 必须写 `strat.config["params"]`（= 模块级 `CONFIG["params"]` 本体）：
    #   `strat.params` 是**副本**（loader L114 `return dict(...)`），而策略读的是
    #   `p = CONFIG["params"]` ⇒ 写副本是**惰性注入**（实测：机制"跑了"、轮次与指纹都记了，
    #   但 qty 逐值不变、结果与关闭时逐位相同 —— 与本仓"惰性参数"是同一类静默失效）。
    if pl.get("equity_ref"):
        strat.config.setdefault("params", {})["equity_ref"] = str(pl["equity_ref"])

    # ---- 目标金额口径：**权益反馈轮**（2026-10-11 新增，opt-in） ----
    # 问题：引擎买入口径 = 「可用现金 × 比例」**逐笔顺序扣减** ⇒ 表达不了目标权重/等权组合
    # （实测 8 只组合 top1 权重 0.80、top3 0.95；同一份信号换 prio 从 −12% 摆到 +107%）。
    # 正解是策略侧输出 `qty`（显式股数，引擎支持），但**单遍路径没有账户态** ⇒ 目标金额
    # 只能估（NAV 代理）—— 实测残留 7 笔"资金不足"拒单、权重偏离（top1 0.14 vs 目标 0.125）。
    # 本机制：策略声明 `CONFIG["sizing_ref"]="equity"` ⇒ 管线先跑一轮（近似），把该轮引擎
    # 返回的逐日权益写成 parquet，注入 `params["equity_ref"]` 再跑一轮 ⇒ **每个调仓日的
    # 目标金额按实际权益算**（代理误差归零）。中间轮 `report_root=None`（只做反馈、不污染
    # 产物区），最后一轮正常落盘；轮次与决策指纹进产物 `sizing_ref`（可自证收敛与否）。
    # ⚠️ 缺省不启用（策略未声明即不走这里）⇒ 既有 run 逐位不变。
    _sr = strat.config.get("sizing_ref")
    _n_sr = int(pl.get("sizing_ref_rounds") or 2)
    if _sr and pl.get("equity_ref") is None and not pl.get("_sizing_inner") and _n_sr >= 2:
        _scratch = Path(out_dir) / "_sizing_ref"
        _scratch.mkdir(parents=True, exist_ok=True)
        _log: list[dict[str, Any]] = []
        _ref: str | None = None
        _res: dict[str, Any] | None = None
        for _r in range(1, _n_sr + 1):
            _inner = dict(pl)
            _inner["_sizing_inner"] = True
            _inner["sizing_ref_rounds"] = 1
            if _ref:
                _inner["equity_ref"] = _ref
            if _r < _n_sr:
                _inner["out_dir"] = str(_scratch)
                _inner["report_root"] = None        # 中间轮不落产物区（只做反馈）
            _res = run_backtest_pipeline(_inner)
            _dig = _decisions_digest(pd.read_parquet(_res["decisions"]))
            _log.append({"round": _r, "digest": _dig[:16],
                         "equity_rows": len(_res.get("equity") or []),
                         "rejects": int((_res.get("stats") or {}).get("rejects") or 0)})
            if _r >= _n_sr:
                break
            _eq = _res.get("equity") or []
            if len(_eq) < 2:
                raise BadArgs(f"sizing_ref={_sr!r}：引擎未返回权益序列（无法反馈目标金额口径）")
            _ref = str(_scratch / f"equity_ref_r{_r}.parquet")
            pd.DataFrame({"time": pd.to_datetime([e[0] for e in _eq]),
                          "equity": [float(e[1]) for e in _eq]}).to_parquet(_ref, index=False)
        assert _res is not None
        _meta = {"declared": str(_sr), "rounds": len(_log), "log": _log, "ref": _ref,
                 "converged": len(_log) >= 2 and _log[-1]["digest"] == _log[-2]["digest"]}
        _res["sizing_ref"] = _meta
        _patch_sizing_ref(_res.get("run_dir"), _meta)
        return _res
    # 🔴 **代码缺省必须等于《契约速查》的五件套**（2026-10-03 review MINE-01）：
    # 旧实现写死 `pl.get("fill_mode","close")` / `pl.get("defer_max",0)` —— 与文档口径
    # （`next_open` / `3`）**相反**，而产物又只记"传入值" ⇒ 漏传即静默换口径。
    # 实测（同策略 pe_gap_np_growth2 / 同区间 20220104-20260828，每次只改一个键）：
    # 文档口径 23.43%（年化 5.12%、夏普 0.483）→ 三键全缺省 55.29%（10.26%、0.851）
    # = **+31.86pp**（见 工作区\深度review_20261003\_ab_wujiantao.json / _ab_fillmode.json）。
    # ⚠️ `capital` **故意不改成 1e5**（改了会让全部历史 run 失去可比性）：改为显式留痕 +
    #    run.json 记生效值 —— 实测 capital 单独一项就影响 +12.75pp，值得一次提示。
    _defaults_applied: list[str] = []
    if pl.get("fill_mode") is None:
        _defaults_applied.append("fill_mode")
    if pl.get("defer_max") is None:
        _defaults_applied.append("defer_max")
    # 🔴 2026-10-08 review L7-04：**CLI 门面把五件套显式注入**（不让引擎缺省接管）⇒ 上面两条永远
    # 不成立、产物 `defaults_applied` 恒 `[]`，而 run.json 是复现凭据 ⇒ 事后无法分辨
    # "显式传了 next_open/close/3/1e5/converge=4" 与"全走缺省"（二者实测差 +31.86pp 量级）。
    # 现口径：CLI 把自己的 `cli_defaulted` 传下来，与上面合并记账（去重、保序）。
    for _k in (pl.get("cli_defaulted") or []):
        if _k not in _defaults_applied:
            _defaults_applied.append(str(_k))
    fill_mode = str(pl.get("fill_mode") or "next_open")
    defer_max = str(pl["defer_max"] if pl.get("defer_max") is not None else 3)
    exe = str(pl.get("exe") or STRATEGY_EXE)
    if not Path(exe).exists():
        raise BadArgs(f"strategy 可执行不存在：{exe}（先 build.py build --release）")

    keep = {k: v for k, v in pl.items()
            if k in ("strategy", "bars", "ind", "bars_intraday", "out_dir", "fill_mode",
                     "defer_max", "params_override", "universe", "fees")}
    # 回测区间过滤（可选）：快照可向前多备预热余量（指标预热），下单窗口用 start/end 界定
    start, end = pl.get("start"), pl.get("end")

    # ---- 数据源解析（业务层直连；kline/冻结库入口已 fail fast —— 2026-09-29 退役中）：
    # bars="lake"（= 历史别名 "lake2"）→ 业务层 day_adj×raw_adj_factor 双视图装配 + fin_sql 衍生视图现算；
    # bars_intraday="lake[:5min|:15min|:30min]" → 推迟到决策产生后物化（白名单依赖决策日），
    #   数据源 = biz.minute_*_adj（双视图）；"kline…" → bad_args（退役提示）；
    #   其它字符串仍按**显式 parquet 快照路径**透传（既有行为，供测试/手工快照用）。
    from .sources import (crypto_exclude_symbols, crypto_freq, fut_freq,   # noqa: F401
                        funding_periods_crypto,
                        is_intraday_lake_spec,
                        lake_ind_sql, materialize_bars_crypto, materialize_bars_etf,
                        materialize_bars_fut, materialize_bars_lake, materialize_funding_crypto,
                        materialize_intraday)
    # 🔴 数据源缺省：`pl["bars"]` > **策略 CONFIG["bars"]** > 表声明的域缺省 spec（A 股 "lake"）。
    # 此前 API 路径 hard-require `pl["bars"]`（KeyError），而 CLI 又只认命令行 `--bars`
    # ⇒ 「策略在 CONFIG 里声明数据源」这条**根本没有落点**：交付的策略文件
    # 不带 `--bars` 跑不起来（CLI 报 A 股 lake 的 fin_sql / API 直接 KeyError）。
    # 单一来源：缺省在这里解析（CLI 也读同一处逻辑，见 cli.py 的 _eff_bars_for_domain）。
    # ⚠️ 2026-10-18（task-3 阶段 2）：末尾的字面量 "lake" → `DEFAULT_DOMAIN.spec_default`
    #（缺省域与其缺省源名都是**表里的声明**）。
    bars_in = (pl.get("bars") or strat.config.get("bars")
               or DEFAULT_DOMAIN.spec_default)

    # ---- 域解析（**域知识的唯一入口**，2026-10-18 task-3 阶段 2）----
    # 旧写法是本函数里 5 路 `is_*_spec` 字面链（crypto→fut→etf→lake→kline）+ 9 处
    # `market ==` 比较 + 3 处 `market = "<域>"` 赋值（机器计数 30 处分派点，见
    # `tests\check_dispatch_single_source.py`）。现在：
    #   · 判域 = `resolve_domain(bars_in)` 一次查表（表 = `sources.DOMAINS`）；
    #   · 域专属口径（market / 日结偏移 / 成交缺省 / 抵单列名 / 成本模型 / ind 快照 /
    #     公司行为表 / 试跑开仓口径 / manage 入口 …）= 读表字段；
    #   · 退役域（kline）= 表里带 `retired_msg` 的行 ⇒ 判定与处置分离（本处 fail fast）。
    _dom = resolve_domain(bars_in)
    if _dom is not None and _dom.retired_msg:
        raise BadArgs(_dom.retired_msg)    # 入口在 sources.materialize_bars 内同样兜底
    # 「生效域声明」：**显式 parquet 快照路径**（`_dom is None`）按**缺省域**口径 ——
    # 与旧代码逐位一致（旧代码的 `market` 初值就是 ashare、`_day_off_s` 初值就是 15:00）。
    _rd = _dom if _dom is not None else DEFAULT_DOMAIN
    # ---- 输入并发写探测（DEF-20261022-08，2026-10-22）：**装配之前**取一次 lake 快照号 ----
    # 显式 parquet 快照路径（`_dom is None`）不读任何 lake ⇒ 不探（探 biz 只会误报）。
    _probe_lake = _rd.lake if _dom is not None else None
    _probe_before = _lake_snapshot(_probe_lake)

    def _attach_inputs(_res: dict[str, Any]) -> dict[str, Any]:
        """把「输入指纹 + 跑动期间该 lake 是否被写」落进结果（三条返回路径共用）。

        ⚠️ 必须在 `_emit_report(...)` **之前**调用 —— 否则 metrics.json 里没有 `inputs_dirty`。
        """
        _bm = dict(bars_src_meta or {})
        # bars 快照的 sha256：加密/期货的装配元数据自带；A 股/ETF 没有 ⇒ 这里补算一次
        # （与 run.json 的 `bars_sha256` **同函数同口径**，来源留痕在 `sha256_source`）。
        if not _bm.get("sha256") and bars and Path(bars).exists():
            try:
                from .reports import _sha256_file
                _bm["sha256"] = _sha256_file(bars)
                _bm["sha256_source"] = "pipeline(补齐)"
            except OSError as e:               # noqa: BLE001 —— 指纹算不出不阻断，但留痕
                _bm["sha256_error"] = f"{type(e).__name__}: {e}"
        _blk = _inputs_block(_probe_before, _lake_snapshot(_probe_lake),
                             _bm, keep.get("funding_src"))
        _res["inputs_dirty"] = _blk["dirty"]
        _res["inputs"] = _blk
        # 溯源身份（DEF-20261022-15 / DEF-20261023-01）：**三条返回路径共用**，且在
        # `_emit_report` **之前** ⇒ `--no-report` / API 直调也拿得到"这轮是哪个文件跑的"。
        # `artifact_dir` 由 `_emit_report` 在落盘后补（那时才知道目录）。
        _res.update(_trace_identity(strategy_path, strat.name))
        return _res

    bars_src_meta = None
    ind_sql = None
    market = _rd.market                   # 市场域：由表声明（ashare | crypto | fut）
    # 日结决策的偏移秒数（2026-10-02 交付评估 B5）：A 股/ETF 15:00（收盘确认）/
    # 加密 23:59:59（当日末刻）—— 加密 7×24 没有收盘时刻，照抄 15:00 会让
    # 1h 网格上的日结决策在 **D 16:00** 成交，而依据的 `equity[D]` 是当日末根
    # 收盘（D 24:00 才可知）⇒ **前视 ≤8h**。必须与 `merge`/拒单键三处同源。
    # ⚠️ 2026-10-18：取值从 `managed` 常量改读**表字段**（`DomainSpec.day_offset_s`，
    # 由判据 D3 与 managed 常量同源钉住）。
    _day_off_s: float = _rd.day_offset_s
    # 成交口径缺省（**表声明**）：加密/期货 = `next_open`（7×24 无收盘竞价 / 无集合竞价）。
    # 调用侧显式给 `fill_mode` 时**不覆盖**（尊重显式意图）—— 既有语义逐字不变。
    if "fill_mode" not in pl and _rd.default_fill_mode:
        fill_mode = _rd.default_fill_mode
    crypto_extra: list[str] = []          # 引擎侧的非 A 股参数（--market/资金费/杠杆/期货规格）
    # 状态三件套（`--emit-state`，manage 契约）：**三域通用**的引擎旗标 —— 放在这里
    # （数据源分派**之前**）保证 A 股/加密/期货三条路都带上，不会出现"某一域静默忽略"
    # （加密域 2026-10-02 已吃过「旗标静默互串」的亏：旗标被接受、什么都不发生、rc=0）。
    _es = pl.get("emit_state") or strat.config.get("emit_state")
    if _es:
        crypto_extra += ["--emit-state", str(_es)]
    universe_mode = _universe_mode(pl, strat)     # union（默认）| daily（逐日成分列）
    # 🔴 A 股成本覆盖的守卫必须**在数据源解析之前**（2026-10-12 自测抓到）：原先放在
    # size_extra 组装处（数据源之后）⇒ 加密 run 会先撞上「加密 bars 源要求显式声明标的」
    # 这种**次要**错误，用户拿到的是错误的修法方向。守卫要 fail fast 且指对问题。
    _FEE_FLAGS = {"commission_rate": "--commission-rate", "min_commission": "--min-commission",
                  "stamp_tax": "--stamp-tax", "slippage_bp": "--slippage-bp"}
    _fees = pl.get("fees")
    if _fees:
        # 成本模型族由表声明（`costs_model` / `costs_hint`）：非 A 股族一律拒（报错文案 = 表字段）
        if _rd.costs_model != DEFAULT_DOMAIN.costs_model:
            raise BadArgs(_rd.costs_hint)
        if not isinstance(_fees, dict):
            raise BadArgs('pl["fees"] 须为对象：{commission_rate, min_commission, stamp_tax, slippage_bp}')
        _bad = sorted(set(map(str, _fees)) - set(_FEE_FLAGS))
        if _bad:
            raise BadArgs(f'pl["fees"] 含未知键 {_bad}；可用：{sorted(_FEE_FLAGS)}')
    # 🔴 **域级成本缺省**（DEF-20261110-58，2026-11-11 老板批「按法规修正」）：
    # ETF 场内二级市场买卖**依法免印花税**（证券交易印花税只对股票出让方按 0.05% 征），
    # 而 ETF 复用 A 股成本模型且无豁免 ⇒ 每笔卖出多扣 `gross × 0.0005`、全部 ETF 回测
    # 成本系统性偏高，且产物里看不出来（`effective_params.fees` 只回显"按什么费率算"，
    # 不回显"这个费率对不对"）。正本 = `DomainSpec.default_fees`（表字段，一处声明）。
    # 优先级：`pl["fees"]` 显式给到的键 > 域缺省 > 引擎 `defaults`；补过的键进
    # `defaults_applied`（run.json 可见），**A 股/加密/期货域缺省为空 ⇒ 逐位不变**。
    if _rd.default_fees:
        if _rd.costs_model != DEFAULT_DOMAIN.costs_model:
            # 只有 A 股成本族才有这四个键；别的族配上就是表写错了 ⇒ fail-closed（不静默丢）
            raise BadArgs(f"域 {_rd.key} 声明了 default_fees 但 costs_model={_rd.costs_model!r}"
                          f"（只支持 {DEFAULT_DOMAIN.costs_model!r} 族的四件套）")
        _bad_dflt = sorted(set(_rd.default_fees) - set(_FEE_FLAGS))
        if _bad_dflt:
            raise BadArgs(f"域 {_rd.key} 的 default_fees 含未知键 {_bad_dflt}；"
                          f"可用：{sorted(_FEE_FLAGS)}")
        _fees = dict(_fees or {})
        for _k, _v in _rd.default_fees.items():
            if _fees.get(_k) is None:
                _fees[_k] = float(_v)
                _defaults_applied.append(f"fees.{_k}")
    # ⚠️ 2026-10-18（task-3 阶段 2）：**这一段比较的是注册表键（域键），不是 spec 判定** ——
    # "这个 bars 源属于哪个域"已经全部收敛到 `sources.resolve_domain(bars_in)`（见上）；
    # 这里只回答"哪一段域专属接线代码该跑"。新增域若忘了接线 ⇒ 末尾 `else` **fail-closed**
    # （旧行为是静默按 A 股跑，那会拿错数据却不报错）。彻底"加一行表就完事"需要把下面四段
    # 接线也搬进注册表（hook 协议）—— 那是后续阶段，本轮不做（见任务分阶段说明）。
    # 🔴 DEF-20261022-22：`exclude_symbols` 目前**只对加密域**有意义（剔除的是加密符号），
    # 其它域声明它 ⇒ **fail-closed 报错**而不是静默忽略 —— "旗标被接受、什么都不发生、rc=0"
    # 是本项目记录在案的坑（加密域 2026-10-02 吃过「旗标静默互串」的亏）。
    # ⚠️ **域判定必须排在符号校验之前**：A 股写 `exclude_symbols: ["000001.SZ"]` 时，
    #    先拿它去撞加密符号规则会报"非法符号"——那是**指错方向**的报错（真正的问题是
    #    "这个域还不支持排除"）。守卫要 fail fast 且指出正确病灶。
    _excl_raw = (pl.get("exclude_symbols") or strat.config.get("exclude_symbols")
                 or (strat.params or {}).get("exclude_symbols"))
    # ⚠️ 2026-10-26（DEF-20261026-11）：判据从 `_rd.key != "crypto"` 改为**读表字段**
    # （`DomainSpec.supports_exclude_symbols`）—— 域能力是**声明**，不该写在函数体里；
    # 而且 `_rd.key` 比较对当时的判据（只认 `market|mkt` 变量）**完全盲**。
    if _excl_raw and not _rd.supports_exclude_symbols:
        raise BadArgs(
            f"exclude_symbols 目前只支持加密域（--market crypto），本轮回测是 "
            f"{_rd.key!r}；A 股/期货/ETF 的标的排除尚未实现（别让它静默失效）")
    _excl_decl = crypto_exclude_symbols(
        pl.get("exclude_symbols"),
        config=strat.config.get("exclude_symbols"),
        params=(strat.params or {}).get("exclude_symbols"))
    # 🔴 **杠杆/强平口径加固（2026-10-23）的键只对加密域有意义**：异域声明即 fail-closed。
    #    （与 `exclude_symbols` 同规矩：参数被接受、什么都不发生、rc=0 是本项目记录在案的坑。）
    _LEV_KEYS = ("notional_lev", "liq_fee_fallback", "liq_partial", "liq_partial_buffer",
                 "leverage_brackets", "symbol_filters", "liq_trigger",
                 # DEF-20261024-02（2026-10-24）：bar 内「强平 vs 开盘撮合」次序
                 # + 未建模滑点暴露度的阈值（观测项，不影响成交）
                 "liq_order", "violent_bar_threshold",
                 # B4c（加密域重构 W1，2026-11-10）：资金费结算周期的显式覆盖
                 "funding_interval_h")
    if not _rd.supports_leverage_keys:          # 读表（DEF-20261026-11；原 `_rd.key != "crypto"`）
        _lev_hit = [k for k in _LEV_KEYS
                    if pl.get(k) is not None or strat.config.get(k) is not None
                    or (strat.params or {}).get(k) is not None]
        if _lev_hit:
            raise BadArgs(
                f"{_lev_hit} 目前只支持加密域（--market crypto），本轮回测是 {_rd.key!r}；"
                f"A 股/期货/ETF 没有逐标的杠杆档位与保险清算费（别让它静默失效）")
    # 规则型滚动成员（DEF-20261024-08）的解析结果：非加密域 / 非 roll 时恒为 None。
    # ⚠️ 必须在数据源分派**之前**声明 —— 下面的 `universe_mode="daily"` 守卫要读它。
    _roll_res: dict | None = None
    if _dom is None:
        # 显式 parquet 快照路径：不做任何域装配（旧链的 `else`，既有行为）
        bars = str(bars_in)
    elif _rd.key == "crypto":
        # 加密域（2026-10-02）：独立成域，**不走** A 股任何环节（池/fin_sql/xdxr/指标）。
        # 时间 UTC naive、无复权（恒等双视图）、7×24 无停牌涨跌停 —— 见 sources 段注释。
        # 成交口径缺省（`next_open`）已在上方按**表声明**统一处理（`default_fill_mode`）。
        _cf = crypto_freq(bars_in)
        # ══════════════════════════════════════════════════════════════════════════
        # B1（加密域重构 W0，2026-11-10）：**成本/资金费来源回显**（PLAN §3.2 S2）
        # ══════════════════════════════════════════════════════════════════════════
        # 问题：产物 `crypto.costs` 此前只有**值**，没有"这个值是谁选的"。D1（平仓按 maker、
        # 实盘 100% MARKET = taker 5bp）与 D3（资金费按 8h 槽位、库里 4h 占 62.1%）的共同
        # 根因之一就是：**没人知道自己用的是缺省**。
        #
        # 做法：本段把每一项的来源算出来，用**一个**透传旗标 `--cost-provenance <json>`
        # 交给引擎；引擎只把它写进产物（`crypto.costs.sources` / `crypto.costs_incomplete`
        # / `crypto.generation`），**不改任何计算**（缺省不给 ⇒ 引擎侧全 `Unknown`）。
        # 来源判定：`pl`（CLI）显式 → `Flag`；策略 `CONFIG`/`CONFIG.params` 声明 → `Config`；
        # 交易所真值表 → `Table`；管线自动装配/本轮不适用 → `Auto`；都没人给 → `EngineDefault`。
        _cost_src: dict[str, str] = {}

        def _pick(_key):
            """取值**并记来源**：`pl` > `CONFIG` 顶层 > `CONFIG.params`；都没有 ⇒ (None, EngineDefault)。

            ⚠️ 与既有口径对齐：本段几个加密键（`liq_trigger` / `leverage_brackets` /
            `symbol_filters` / 账户级闸…）本来就是"pl > CONFIG > params"三级，
            这里把成本键并对齐 —— 代价：**策略在 CONFIG 里声明的成本键此前被静默忽略**
            （文档还写着"成本只能走 CLI"），现在首次生效。仓内 0 个策略声明这些键
            （`grep` 实测，2026-11-10），故**存量读数逐位不变**（零回归判据已实测）。
            为什么必须这样：`Config` 这个来源若不能真生效，产物就会说"这是策略选的"
            而实际用的是引擎缺省 —— 那比没有这个字段更坏。
            """
            if pl.get(_key) is not None:
                _cost_src[_key] = "Flag"
                return pl[_key]
            if strat.config.get(_key) is not None:
                _cost_src[_key] = "Config"
                return strat.config[_key]
            if (strat.params or {}).get(_key) is not None:
                _cost_src[_key] = "Config"
                return (strat.params or {})[_key]
            _cost_src.setdefault(_key, "EngineDefault")
            return None

        # 🔴 **交易所真值文件的查找顺序**（B6，2026-11-10）：`pl` 显式 > **仓内快照**
        # （`scripts\v2\元数据\crypto\`，进版本控制）> `报告\元数据\crypto\`（legacy，
        # gitignore —— 新 clone / 换目录就没有）> 引擎缺省。
        # 两个目录都可用环境变量改道（**只给测试/临时复现用**，缺省行为不变；
        # 与 `ADATA_RUNS_ROOT` 同款理由：让"没有 `报告\元数据\` 的目录"这种真实场景
        # 能被一条判据钉住，而不是靠人手改盘符）。
        _meta_repo = Path(os.environ.get("ADATA_CRYPTO_META_REPO")
                          or (Path(REPO_ROOT) / "scripts" / "v2" / "元数据" / "crypto"))
        _meta_ws = Path(os.environ.get("ADATA_CRYPTO_META_WS")
                        or (Path(REPO_ROOT) / "报告" / "元数据" / "crypto"))
        _meta_used: list[str] = []
        _meta_missing: list[str] = []
        #: 文件名 → 实际用的**根**（`repo` / `workspace`）—— `meta_source` 与事后对账都靠它
        _meta_roots: dict[str, str] = {}

        def _meta_lookup_desc(_nm: str) -> str:
            """告警文案用：把查找顺序写成一行（两个根相同时去重，别打印同一个路径两遍）。"""
            _seen: list[str] = []
            for _r in (_meta_repo, _meta_ws):
                _p = _r / _nm
                if str(_p) not in _seen:
                    _seen.append(str(_p))
            return " 与 ".join(_seen)

        def _meta_find(*_names):
            """按 仓内 > legacy 顺序找真值文件；返回 `Path | None`，并记账来源。"""
            for _root, _label in ((_meta_repo, "repo"), (_meta_ws, "workspace")):
                for _nm in _names:
                    _p = _root / _nm
                    if _p.exists():
                        _meta_used.append(_nm)
                        _meta_roots[_nm] = _label
                        return _p
            _meta_missing.append(_names[0])
            return None

        # 🔴 **成本/成交口径透传（2026-10-04 实盘保真轮）**：此前策略层**从不传**
        # `--taker-rate/--maker-rate/--slippage`（只有 xcheck 测试手搓 exe 时传），
        # 于是所有人的回测都跑在"开仓 taker、平仓 maker、两侧各吃 5bp 滑点"这一套
        # **未文档化也没人选择过**的假设上。实测敏感度（5m 双向 1337 笔）：
        # 平仓改 taker ⇒ 总收益 −3.02pp；滑点关掉 ⇒ −21.73% → −10.75%（10.98pp）。
        # ⇒ 让调用侧能显式指定，并把这些值**回显进产物**（引擎 `crypto.costs`）。
        #   缺省仍走引擎缺省（参考实现口径）—— 不改历史 run 的语义，但可一键贴近实盘。
        # 🔴 B1（2026-11-10）：取值改走 `_pick`（多了来源记账 + **策略 CONFIG 声明首次生效**；
        #    仓内 0 个策略声明这些键 ⇒ 存量读数逐位不变，理由见 `_pick` 的 docstring）。
        for _k, _flag in (("taker_rate", "--taker-rate"), ("maker_rate", "--maker-rate"),
                          ("slippage", "--slippage"), ("exit_fill", "--exit-fill"),
                          ("liq_fee_rate", "--liq-fee-rate")):
            _v = _pick(_k)
            if _v is not None:
                crypto_extra += [_flag, str(_v)]
        # ⚠️ 布尔开关没有"关"的旗标形态：值 falsey ⇒ **不传旗标** ⇒ 来源必须回到
        # `EngineDefault`（"声明成与缺省同值"在引擎眼里就是没给）。若在这里写 `Flag`，
        # 引擎的一致性校验会当场 bad_args（2026-11-10 实测踩过 `funding_rate` 同款）。
        _lfm = _pick("liq_forfeit_margin")
        if _lfm:
            crypto_extra.append("--liq-forfeit-margin")
        else:
            _cost_src["liq_forfeit_margin"] = "EngineDefault"
        # 🔴 **逐符号维持保证金档位 + 强平清算费**（2026-10-15 缺陷单 D-MMR / D-LIQFEE）：
        # 档位是**逐标的**的（BTC 首档 0.4% / DOGE 1.0% / PEPE 2%），简化表是一张全局表
        # ⇒ 大仓位下差 2~7 倍，而强平距离对 mmr 线性敏感。产物 `报告\元数据\crypto\mmr_tiers.json`
        # 由 `工作区\缺陷清算_20261015\_gen_mmr_tiers.py` 从交易所档位页生成（逐符号 + 累进式）。
        # 优先级：`pl["maint_tiers"]`（显式，含显式关闭 `""`）> 真值文件存在即自动启用 > 不用。
        # ⚠️ 自动启用会**改加密回测的强平判定**（收紧方向、产物里 `costs.maint_tiers` 可见）
        #    —— 这是 D-MMR 的修复本体，不是静默漂移。
        # 🔴 DEF-20261027-12（2026-10-27）：把"真值用了哪一份 / 缺了哪几份"记进产物
        #    （`keep["crypto_meta"]`），让"在新目录跑 ⇒ 静默退回引擎缺省"这件事**可被检索/判据抓**，
        #    而不是只靠 stderr 告警（告警会被日志淹没）。这是**加字段**（契约只许加不许改）。
        # 🔴 B6（2026-11-10）：查找顺序改为 **`pl` 显式 > 仓内快照 > `报告\元数据\` legacy > 缺省**
        #    —— 仓内快照进版本控制 ⇒ 新 clone / 换目录跑不再"静默退回缺省"（S5）。
        # 🔴 DEF-20261130-10（2026-11-30）：**环境块对三种来源都记**，不只自动装配那条。
        #    此前 `keep["maint_tiers_env"]` 只在"自动找到真值文件"分支里赋值 ⇒ 只要用户
        #    **显式**给了 `--maint-tiers`（或策略 CONFIG 声明），产物里这一项就是 null ——
        #    而"显式指定的表是 testnet 还是 live"恰恰是最该被审计的那一种（Javes 3x 重跑实测：
        #    `costs.maint_tiers.path` 有值、`sources.maint_tiers="Flag"`，但 env 块空）。
        #    现在三条来源走同一个收口：拼旗标 + 记自述 + 读该文件的 `_meta` 记环境。
        _mt_path: str | None = None
        if "maint_tiers" in pl:
            if pl.get("maint_tiers"):
                _mt_path = str(pl["maint_tiers"])
                _cost_src["maint_tiers"] = "Flag"
            else:
                # 显式传空串 = **显式关闭档位**：没有旗标可传 ⇒ 记 `Auto`（"本轮不适用"），
                # 不许记 `Flag`（否则引擎的一致性校验会判"说显式却没旗标"= bad_args）。
                _cost_src["maint_tiers"] = "Auto"
        elif _pick("maint_tiers") is not None:
            # 策略 CONFIG/params 声明的路径（已在 `_pick` 里记成 Config）
            _mt_path = str(_pick("maint_tiers"))
        else:
            # 🔴 **2026-10-23 修：优先用币安真值**。此前只找 `mmr_tiers.json`，而那份文件的
            #    档位 `source = "okx_public_position_tiers_archived"` —— **档位来自 OKX**、
            #    我们在**币安**交易。实测差异：BTCUSDT 档1 上限 816,494 vs 币安 **50,000**（16×）、
            #    DOGEUSDT 48×、XRPUSDT 66×；SOLUSDT 维持保证金率 0.40% vs 币安 **1.00%**。
            #    ⇒ 中大规模仓位被判进错误的低档（低 MMR）⇒ 强平价系统性偏乐观。
            #    口径正确性 > 读数可比性：引擎只对**真实交易规则**负责（老板 2026-10-23 明示）。
            _mt = _meta_find("mmr_tiers_binance.json", "mmr_tiers.json")
            if _mt is not None:
                _mt_path = str(_mt)
                _cost_src["maint_tiers"] = "Table"
            else:
                # 🔴 DEF-20261027-12（2026-10-27）：**缺真值表必须出声**（此前是静默跳过）。
                # 仓内快照与 legacy 都没有 ⇒ 档位静默退回引擎缺省 ⇒ 同一份代码两个环境读数
                # 差 ~3%（实测 total_return 0.020521 vs 0.021108，各自稳定）。只告警、不改行为。
                print(f"[crypto] ⚠️ 缺维持保证金真值表：{_meta_lookup_desc('mmr_tiers_binance.json')} "
                      f"都不存在 ⇒ 档位退回**引擎缺省**，本 run 的强平/费用读数与其他环境的 run "
                      f"**不可直接比**", file=sys.stderr)
        if _mt_path is not None:
            crypto_extra += ["--maint-tiers", _mt_path]
            # 🔴 **档位表的环境与 caveat 必须进产物**（DEF-20261110-81，2026-11-11 起只覆盖自动装配）：
            # `mmr_tiers_binance.json._meta` 自己写着 `source=binance_fapi(testnet)` / `env=testnet` /
            # caveat「testnet 档位是否等于 live **未验证**」—— 一个字段都不透传 ⇒ 读产物的人会以为
            # 档位就是 live 真值。现在把 env / source / generated_at / caveat 全搬进
            # `crypto.maint_tiers_env`，消费侧 `rg testnet` 就能把「testnet 未验证」的 run 挑出来。
            keep["maint_tiers_env"] = _maint_tiers_env_of(_mt_path)
        # 🔴 **杠杆/强平口径加固（2026-10-23，杠杆体系 P0/P1/P2）**：全部 **opt-in**。
        # 优先级与其它加密键一致：`pl`（CLI/API）> `CONFIG` 顶层 > `CONFIG.params`。
        # 缺省一个都不传 ⇒ 引擎行为与引入前逐位一致（零回归）。
        def _crypto_opt(_key):
            if pl.get(_key) is not None:
                return pl[_key]
            if strat.config.get(_key) is not None:
                return strat.config[_key]
            return (strat.params or {}).get(_key)

        _nl_raw = _crypto_opt("notional_lev")
        if _nl_raw is not None:
            # 🔴 2026-11-02 移除（老板裁决 A）：`notional_lev` 不是杠杆，是 `weight` 的乘数
            #    —— 正是「杠杆」这个词被搞混的第二来源。**fail-closed**（不静默忽略、也不静默折叠），
            #    否则策略作者以为自己设了杠杆/放大了敞口，实际什么都没发生。
            raise BadArgs(
                f"CONFIG.params.notional_lev={_nl_raw!r} 已于 2026-11-02 **移除**：它不是杠杆，"
                f"是 `weight` 的乘数。要放大名义有两条路："
                f"① `weight` 直接写目标倍数（名义 = 权益 × weight）；"
                f"② 或 `frac` + `leverage`（保证金 = 权益 × frac，名义 = 保证金 × 杠杆）。")

        # **账户级闸**（2026-11-02 交易口径统一 P3）：策略在 CONFIG.params 里声明上限，
        # 回测与实盘用同一根轴（总名义÷净值 / Σ保证金÷净值）。未声明 = 不拦（存量行为不变）。
        for _k, _flag in (("max_gross_ratio", "--max-gross-ratio"),
                          ("max_margin_ratio", "--max-margin-ratio")):
            _cap = _crypto_opt(_k)
            if _cap is None:
                continue
            try:
                _capf = float(_cap)
            except (TypeError, ValueError):
                raise BadArgs(f"{_k} 须为数值，得到 {_cap!r}") from None
            if not (_capf > 0):
                raise BadArgs(f"{_k} 须为正数（倍数），得到 {_capf:g}")
            crypto_extra += [_flag, str(_capf)]
        _lff = _crypto_opt("liq_fee_fallback")
        if _lff is not None:
            # 取值合法性交给引擎（off / exchange_worst / 数值），这里只做透传
            crypto_extra += ["--liq-fee-fallback", str(_lff)]
        if _crypto_opt("liq_partial"):
            crypto_extra.append("--liq-partial")
        _lpb = _crypto_opt("liq_partial_buffer")
        if _lpb is not None:
            crypto_extra += ["--liq-partial-buffer", str(float(_lpb))]
        # 强平判定价口径（2026-10-23）：extreme（缺省，现行为）/ close（乐观，用于 A/B 对拍）
        _lt = _crypto_opt("liq_trigger")
        if _lt is not None:
            crypto_extra += ["--liq-trigger", str(_lt)]
        # bar 内「强平 vs 开盘撮合」次序（DEF-20261024-02，2026-10-24）：
        # **缺省 fill_first = 正确语义**（老板 2026-10-24 裁决）；
        # `legacy_liq_first` 只用于复现 2026-10-24 之前的 run（引擎会 stderr 警告）。
        # **不传就不传** —— 缺省由引擎给（显式传 "fill_first" 也等价，但没有必要）。
        _lo = _crypto_opt("liq_order")
        if _lo is not None:
            # 打标**最早一次**：不管它是从 CLI 还是策略 CONFIG 来的，只要选的是旧口径就先出声
            # （引擎自己也会再警告一次 —— 两层都要，因为调用方可能只截其中一层）。
            if str(_lo).strip().lower().replace("-", "_") in (
                    "legacy_liq_first", "legacyliqfirst", "liq_first", "liqfirst"):
                print("[warn] liq_order=legacy_liq_first 是**已废弃的历史口径**（强平抢在当根"
                      "开盘撮合之前，实测单笔差 23~26pp）；只为复现 2026-10-24 之前的 run 保留，"
                      "**不得用于新结论**。新回测请去掉该键（缺省 fill_first = 正确语义）。",
                      file=sys.stderr)
            crypto_extra += ["--liq-order", str(_lo)]
        # **bar 内 4 腿路径**（B5 · 加密域重构 W3，2026-11-10；老板拍板 A）：
        # `CONFIG["bar_path"] ∈ {off, h_first, l_first}`（pipeline 只**透传、不自动开**）。
        # 不传 ⇒ 引擎缺省 off ⇒ 与引入前逐字节相同（判据 `bar_path_*` + 金标 476）。
        # ⚠️ 只有它非 off 时策略才允许在 signals SQL 里输出 `stop_px` / `tp_px` 列；
        #    off + 带价位列 ⇒ 引擎 `bad_args`（不许装饰列），这里的文案与引擎一致。
        _bp = _crypto_opt("bar_path")
        if _bp is not None:
            _bpv = str(_bp).strip().lower()
            if _bpv in ("off", "h_first", "l_first", "on"):
                crypto_extra += ["--bar-path", _bpv]
            else:
                raise BadArgs(
                    f"CONFIG['bar_path'] 只认 off | h_first | l_first（on = h_first），"
                    f"收到 {_bp!r}。"
                )
        # 未建模滑点暴露度的阈值（观测项，不影响成交）
        _vbt = _crypto_opt("violent_bar_threshold")
        if _vbt is not None:
            crypto_extra += ["--violent-bar-threshold", str(float(_vbt))]
        for _k, _flag in (("leverage_brackets", "--leverage-brackets"),
                          ("symbol_filters", "--symbol-filters")):
            _v = _crypto_opt(_k)
            if _v:
                _p = Path(str(_v))
                if not _p.exists():
                    raise BadArgs(f"{_k} 指向的文件不存在：{_v}")
                crypto_extra += [_flag, str(_p)]
                # 来源按**谁给的**记（pl=Flag / CONFIG=Config）—— 与 `_pick` 同口径
                _cost_src[_k] = ("Flag" if pl.get(_k) is not None else "Config")
            elif _v == "":
                # 显式空串 = **显式关闭真值**（保留关闭能力）：没有旗标可传 ⇒ `Auto`（本轮不适用）
                _cost_src[_k] = "Auto"
            elif _v is None:
                # 🔴 **2026-10-23 修：缺省自动加载真值**。此前这两个键**只在显式传参时**注入
                #    ⇒ 真值文件明明存在却完全不生效，回测里能下 5 USDT 的单、数量也不量化
                #    —— 而实盘 `MIN_NOTIONAL=50`、`stepSize` 卡着。
                #    **引擎只对真实交易规则负责**：有真值就必须用。
                #    （显式传 `""` ⇒ `_v == ""` 不是 None ⇒ 走上面的 `if _v` 不成立、也不进本分支
                #      = 显式关闭，保留关闭能力。）
                # 🔴 B6（2026-11-10）：查找顺序 = 仓内快照 > `报告\元数据\` legacy（见 `_meta_find`）。
                _cand = _meta_find(f"{_k}.json")
                if _cand is not None:
                    crypto_extra += [_flag, str(_cand)]
                    _cost_src[_k] = "Table"
                else:
                    # 🔴 DEF-20261027-12（2026-10-27）：缺真值文件要出声（同 mmr_tiers 那条）。
                    # 缺 `symbol_filters.json` ⇒ 下单不量化、MIN_NOTIONAL 不生效 ⇒ 成交/费用全变。
                    print(f"[crypto] ⚠️ 缺交易规则真值：{_meta_lookup_desc(_k + '.json')} 都不存在 ⇒ "
                          f"{_flag} 退回**引擎缺省**（报单不按 stepSize/minNotional 卡），本 run 的"
                          f"成交/费用读数与其他环境的 run **不可直接比**", file=sys.stderr)
        # 🔴 B6（2026-11-10）：`meta_source` 语义**改了三态**（PLAN §4-B6）——
        #    `repo`      = 全部真值来自**仓内快照**（`scripts\v2\元数据\crypto\`，进版本控制）
        #    `workspace` = 至少一份来自 `报告\元数据\crypto\`（legacy/gitignore 那份，含混合形态）
        #    `default`   = 一份都没找到 ⇒ 引擎缺省（同一份代码两个读数，跨目录不可比）
        #    ⚠️ 旧口径的 `partial` 已并入 `workspace`；逐文件的真实根另给 `roots`（不藏信息）。
        #    判据可据此对"拿缺省读数当结论"判红（`加密元数据新鲜度.py` + B6 的跑测判据）。
        if _meta_missing:
            _mstat = "workspace" if _meta_used else "default"
        elif _meta_roots and all(v == "repo" for v in _meta_roots.values()):
            _mstat = "repo"
        elif _meta_used:
            _mstat = "workspace"
        else:
            _mstat = "default"
        # `.agents\docs\加密域数据源与完整性.md` §28 / 回测产物规范.md 都按这三个值读
        # 🔴 DEF-20261130-10：`tiers_env` 与 `maint_tiers_env.verdict` **同源** —— 显式给了表
        #     就按那条路的 `_meta` 判，别再回头只看仓内两份固定文件名（那会让"显式给 live 表"
        #     的 run 标成 `unknown`，读起来像"出处不明"，其实引擎已经把 path 记在 `costs.maint_tiers`）。
        _mte = keep.get("maint_tiers_env") or {}
        keep["crypto_meta"] = {
            "meta_source": _mstat,
            "used": sorted(set(_meta_used)),
            "missing": sorted(set(_meta_missing)),
            "roots": dict(_meta_roots),
            # 🔴 **真值环境标记**（B6 · PLAN §4-B6 风险条）：`mmr_tiers_binance.json` 的
            # `_meta.env = "testnet"` ⇒ 档位**是否等于 live 未验证**（U-3）。不许让 testnet 值
            # 冒充 live：用了 testnet 档位就在产物里标 `tiers_env="testnet_unverified"`。
            "tiers_env": _mte.get("verdict") or _tiers_env_of(_meta_used, _meta_repo, _meta_ws),
            "note": "meta_source=repo ⇒ 仓内真值快照（可复现）；workspace ⇒ 用了 报告\\元数据\\ "
                    "那份（不在版本控制里，读数不可跨环境比）；default ⇒ 两份都没找到、引擎缺省",
        }
        # 守卫①：**两域不混跑**。universe 里同时出现 crypto: 与 pool:/裸代码 = 配置矛盾
        # （一个回测只能属于一个市场），fail-closed 而不是"忽略另一边的项"。
        from .universe import crypto_symbols_of
        _uni = strat.config.get("universe") or []
        _cs = crypto_symbols_of(_uni)
        # ── 规则型滚动成员（DEF-20261024-08，2026-10-27）──────────────────────────
        # `CONFIG["universe"] = ["crypto_roll:top40:6M"]` ⇒ 成员**随日期变化**：
        # 装配成区间制成员 + 强制 `universe_mode="daily"`（**不给**用户选 union 的机会 ——
        # union 等于把三年的成员并成一份，那正是本缺陷要修的"幸存者清单"）。
        # 规则的解析/计算/审计全在 `crypto_pool.py`，这里只接线（口径不双写）。
        from .crypto_pool import resolve_roll_universe, require_in_universe
        from .loader import strategy_source_text
        _roll_res = resolve_roll_universe(_uni, start, end)
        if _roll_res is not None:
            if pl.get("codes"):
                raise BadArgs(
                    "crypto_roll 与 pl['codes'] 不能同时给：滚动池的成员集只由规则决定"
                    "（两套来源并存 ⇒ 产物里说不清这一轮跑的到底是哪一份池子）")
            universe_mode = "daily"
            pl["universe_mode"] = "daily"   # 让产物/池指纹侧（`_emit_report`）读到同一口径
            # 🔴 **守卫 A（静态早失败，DEF-20261024-08 · 2026-10-27 实测）**：
            # `universe_mode="daily"` 在 A股/加密域只是**给策略一列** —— 引擎**不读**
            # `in_universe`（全仓只有 `engine_fut.rs` 读，且只用于换月平仓）。策略 SQL 不写
            # `WHERE in_universe` 时，滚动池**对决策完全无效**（只决定读进哪些标的 = 并集）。
            # 实测反例：一份没写这列的滚动池回测，459 条开仓里 **85 条（18.5%）落在当日非成员**，
            # 而产物指纹（`members_sha256` 两侧一致）**全绿** ⇒ 判据全绿、结论无效。
            # 放在装配与引擎之前：成本 ≈ 0，一条"忘了过滤"的策略不用跑二十分钟才知道。
            require_in_universe(strategy_source_text(strat), _roll_res["rule"])
        _other = [u for u in ([_uni] if isinstance(_uni, str) else _uni)
                  if not str(u).startswith("crypto:")]
        if _cs and _other:
            raise BadArgs(f'CONFIG.universe 混了两个市场：加密项 {_cs} 与 A 股项 {_other}。'
                          '加密回测的 universe 只能有 crypto: 项（A 股池/代码在加密域无意义）')
        # 守卫②：CONFIG.freq 与 bars 粒度必须一致 —— 不一致时 ctx 会按错的粒度推断时间类型，
        # 症状是"能跑但时间对不上"，比直接报错难查得多。
        # 比对基准 = 模块级 `CRYPTO_WANT_FREQ`（原先写死在函数里，声明层判据够不着）。
        check_crypto_freq_guard(_cf, strat.config.get("freq"))
        bars, bars_src_meta = materialize_bars_crypto(
            strat, out_dir, period=(start, end), freq=_cf,
            # 滚动池：标的 = 全期并集（多读一些不影响决策，逐日约束由 in_universe 列表达）
            codes=(list(_roll_res["codes"]) if _roll_res else pl.get("codes")),
            intervals=(_roll_res["intervals"] if _roll_res else None),
            universe_mode=("daily" if _roll_res else "union"),
            universe_roll=(_roll_res["meta"] if _roll_res else None),
            # 默认排除"未走完的 UTC 当日"（2026-10-02 交付评估 D2）：
            # 库里的当日 bar 是日更时刻的残缺快照，进回测会让末根 close 失真且不可复现。
            allow_partial_day=bool(pl.get("allow_partial_day")),
            # 派生列（2026-10-16，缺陷单 CRYPTO-SRC-FUNDING-01）：pl 显式 > CONFIG。
            # 缺省 None = 不开 ⇒ 走原 SQL 分支（既有 run 逐位不变）。
            cols=pl.get("crypto_columns"),
            # 标的排除（DEF-20261022-22）：装配处剔除 ⇒ 不进决策/不进资金费表/
            # 也就不进资金费覆盖校验（守卫本身不放宽）。
            excl=pl.get("exclude_symbols"))
        crypto_extra += ["--market", _rd.market]     # 表声明的市场名（引擎 `--market` 契约）
        # 杠杆：**调用侧 pl 优先，其次 CONFIG.params**（2026-10-02 全项目审查 SP-06 修）。
        #
        # 原先只读 `pl["leverage"]` ⇒ 把杠杆写在 `CONFIG.params["leverage"]` 的策略
        # （两个加密示例都这么写：crypto_momentum.py:66 / crypto_manage_demo.py）**静默失效**，
        # 引擎退回缺省 1.0；`params_override` 覆盖同样无效；而 `run.json` 还会把
        # "实际未生效的值"写进产物 —— 读报告的人以为用了杠杆。
        # ⚠️ 资金费那三项（`funding`/`funding_rate`/`no_funding`）**本来就有**
        #    `or strat.config.get(...)` 兜底，只有 leverage 漏了。
        _lev = pl.get("leverage") or (strat.params or {}).get("leverage")
        if _lev:
            crypto_extra += ["--leverage", str(float(_lev))]
        # ── 风控关闭开关：**透传 + 对照口径留痕**（DEF-20261110-96，2026-11-30）──────────
        # 病灶：`--no-margin-check`（关掉「初始保证金 ≥ 维持保证金」校验）与 `--no-liquidation`
        # （关掉强平）在引擎侧注册了、产物也回显 `enabled`，但 **pipeline 全文 0 处引用** ⇒
        # 只能在手搓 `strategy.exe backtest` 时用；而两者产物与交付 run **同形** ⇒
        # 一份"关掉风控"的漂亮读数事后无法从 run 目录区分 —— 那正是"把已知缺陷登记成豁免"的入口。
        #
        # 口径（**只加透传与留痕，不动任何阈值/规则**）：
        #   · 只在调用方**显式**声明时透传（同名键：`no_margin_check` / `no_liquidation`），
        #     **不给缺省**（缺省仍然是风控开着 —— 开关只能显式打开）；
        #   · 任一打开 ⇒ `keep["control_caliber"]` 记 `caliber="control"` + `deliverable=False`
        #     + 引擎侧 `effective_params`（产物顶层）同口径回显；
        #   · stderr 出声一次（交付读数前先看它）。
        _ctl_sw = [k for k in ("no_margin_check", "no_liquidation")
                   if (pl.get(k) if pl.get(k) is not None else strat.config.get(k))]
        for _k in _ctl_sw:
            crypto_extra.append("--" + _k.replace("_", "-"))
        if _ctl_sw:
            keep["control_caliber"] = {
                "switches": _ctl_sw, "caliber": "control", "deliverable": False,
                "note": ("对照口径：显式关掉了风控校验/强平 ⇒ 读数只用于敏感性/对照，"
                         "**不得作为交付依据**（交付读数须两个 enabled 均为 true）"),
            }
            print(f"[crypto] ⚠️ 对照口径：{','.join(_ctl_sw)} ⇒ 产物 control_caliber=control，"
                  f"不得作为交付依据", file=sys.stderr)
        # 资金费三选一（真实费率表 > 固定费率 > 关闭）；优先级与引擎侧一致
        _fund = pl.get("funding") or strat.config.get("funding")
        # 🆕 `CONFIG["funding"] = "live"`（2026-10-16，CRYPTO-SRC-FUNDING-01 附带）：
        # **库内**真实费率表 → 本轮 inputs 的 parquet，交给引擎逐笔结算。
        # 此前这条通路只能靠手工导出的工作区文件（写死在策略里），换机/清理即断；
        # 现在策略只需说"用库里的真实费率"。口径：列契约 symbol/funding_time/funding_rate/
        # mark_price（引擎 load_funding 的硬契约），非法行丢弃并计数（meta.dropped_bad_rows）。
        # B1：这一支 = **管线自动从库里物化** ⇒ 产物来源记 `Auto`（不是交易所原样表、
        #     也不是人选的路径）。
        if isinstance(_fund, str) and _fund.strip().lower() in ("live", "library"):
            _fcodes = ((_roll_res or {}).get("codes")
                       or pl.get("codes") or strat.config.get("crypto_symbols"))
            if _is_all_syms(_fcodes):
                _fcodes = (bars_src_meta or {}).get("symbols_resolved")
            else:
                _fcodes = _fcodes or crypto_symbols_of(strat.config.get("universe"))
                if _is_all_syms(_fcodes):
                    _fcodes = (bars_src_meta or {}).get("symbols_resolved")
            if not _fcodes:
                raise BadArgs(
                    'CONFIG["funding"]="live" 但**解析不出标的集**：'
                    "既没有 pl['codes']/CONFIG.crypto_symbols，也没能从头解析（crypto:ALL）"
                    "—— 资金费表按标的导出，标的为空就无从导出")
            # DEF-20261022-22：被排除的标的**不许进资金费表**（否则它仍会被引擎的
            # 覆盖性检查扫到 —— 那条守卫是按 decisions 的标的查的，但表里留着它们
            # 会让"排除了谁"与"表里有什么"对不上，事后无法自证）。
            if _excl_decl["symbols"]:
                _ex_set = set(_excl_decl["symbols"])
                _fcodes = [c for c in _fcodes if str(c).strip() not in _ex_set]
            _fp, _fmeta = materialize_funding_crypto(out_dir, list(_fcodes), freq=_cf)
            keep["funding_src"] = _fmeta
            _fund = _fp
        # 🔴 显式 `funding_rate=0.0` 必须生效（2026-10-03 review
        # `crypto-funding-rate-zero-dropped`）：原先写 `pl.get("funding_rate") or
        # strat.config.get("funding_rate")` —— `0.0` 是**假值**，被吞掉后回退 CONFIG
        # （示例策略没声明）⇒ 连 `--funding-rate` 都不传 ⇒ 引擎落回缺省
        # `0.0001/8h`（≈ **10.95%/年**）且**无任何提示**：想跑"零资金费敏感性"的人
        # 会拿到与 `--no-funding` 近似却不同的结论（引擎仍按 8h 记 0 费率结算）。
        # 上面 `leverage` 与本行下面 `no_funding` 本就是 `is not None` 语义，这里对齐；
        # 优先级不变：pl 显式给了（含 0.0）就不再看 CONFIG（负值由引擎侧非负校验兜底）。
        _frate = (pl["funding_rate"] if pl.get("funding_rate") is not None
                  else strat.config.get("funding_rate"))
        if _fund:
            crypto_extra += ["--funding", str(_fund)]
            # B1：资金费走**真实费率表** ⇒ 本轮 `funding_rate`（固定费率）**不适用**
            # ⇒ `Auto`。⚠️ 这里**绝不能**记 `Flag`：没有传 `--funding-rate`，引擎的一致性
            # 校验会判"说显式却没旗标" = bad_args（2026-11-10 实测：真策略
            # `crypto_short_vol15m` 与 `crypto_b2_reversal` 正是走这条支，当场 rc=2）。
            _cost_src["funding_rate"] = "Auto"
        elif _frate is not None:
            crypto_extra += ["--funding-rate", str(float(_frate))]
            _cost_src["funding_rate"] = ("Flag" if pl.get("funding_rate") is not None
                                         else "Config")
            # ══════════════════════════════════════════════════════════════════════
            # B4c（加密域重构 W1，2026-11-10）：**结算周期自动读库**（PLAN §4 B4c / S2）
            # ══════════════════════════════════════════════════════════════════════
            # 为什么是"自动"而不是"手填旗标"：手填的失败模式是"人忘了填/填错档"，而库里
            # `funding_effective.period_h` 是**现成真值**（2,245,991 行，实测 4h 62.3% /
            # 8h 34.4% / 1h 3.3%）—— 只在显式旗标时才读库等于把"必须记得填"这个坑留在原地。
            # 零回归边界：`--funding <parquet>` 那条路径**一行行为都不变**（按真实结算时刻
            # 逐笔结，与周期无关）；变的只有 `--funding-rate`，而它此前对 4h 符号少收一半。
            # 旧值仍可复现：`funding_interval_h = 8`（或 CLI `--funding-interval-h 8`）。
            _ivh = _crypto_opt("funding_interval_h")
            if _ivh is not None:
                crypto_extra += ["--funding-interval-h", str(float(_ivh))]
                keep["funding_period_src"] = {
                    "source": "override",
                    "interval_h": float(_ivh),
                    "note": "显式覆盖（pl/CONFIG 的 funding_interval_h）⇒ 不读库内周期",
                }
            else:
                # 本轮标的集（与 `funding:"live"` 支同一套解析顺序）
                _pcodes = ((_roll_res or {}).get("codes")
                           or pl.get("codes") or strat.config.get("crypto_symbols"))
                if _is_all_syms(_pcodes):
                    _pcodes = (bars_src_meta or {}).get("symbols_resolved")
                else:
                    _pcodes = _pcodes or crypto_symbols_of(strat.config.get("universe"))
                    if _is_all_syms(_pcodes):
                        _pcodes = (bars_src_meta or {}).get("symbols_resolved")
                if _excl_decl["symbols"]:
                    _ex_set = set(_excl_decl["symbols"])
                    _pcodes = [c for c in (_pcodes or [])
                               if str(c).strip() not in _ex_set]
                _pmap, _pmeta = funding_periods_crypto(list(_pcodes or []),
                                                       period=(start, end))
                if _pmap:
                    _pf = Path(out_dir) / "inputs" / "funding_periods.json"
                    _pf.parent.mkdir(parents=True, exist_ok=True)
                    _pf.write_text(json.dumps({"_meta": _pmeta, "symbols": _pmap},
                                              ensure_ascii=False, indent=1,
                                              sort_keys=True), encoding="utf-8")
                    crypto_extra += ["--funding-periods", str(_pf)]
                    keep["funding_period_src"] = dict(_pmeta, path=str(_pf),
                                                     source=("observed"
                                                             if not _pmeta.get("missing_symbols")
                                                             else "observed_partial"))
                else:
                    # 一个符号都没取到周期 ⇒ 引擎按 8h 假设结（产物 `assumed_8h_symbols` 会点名）
                    keep["funding_period_src"] = dict(_pmeta, source="assumed_8h")
                    print(f"[crypto] ⚠️ 固定费率路径取不到结算周期（{len(_pcodes or [])} 个标的"
                          f"在 crypto.funding_effective 无 period_h 记录）⇒ 按 8h 假设结；"
                          f"产物 funding_period.source=assumed_8h", file=sys.stderr)
        elif pl.get("no_funding") or strat.config.get("no_funding"):
            crypto_extra += ["--no-funding"]
            # 资金费整轮关掉 ⇒ `funding_rate` 本轮**不适用**（不是"用了缺省"）
            _cost_src["funding_rate"] = "Auto"
        else:
            # ══════════════════════════════════════════════════════════════════════
            # B4a（加密域重构 W1，2026-11-10；老板授权 P-3）：**资金费 fail-closed**
            # ══════════════════════════════════════════════════════════════════════
            # 此前 crypto 策略不声明资金费口径 ⇒ 静默落引擎缺省 `0.0001/8h`
            # （≈ 10.95%/年），而库里真实周期 4h 占 62.3% ⇒ 那个缺省比真实**约高一倍**
            # （实测 `real/fixed = 0.494`）。"没人选择过的假设"不许冒充成本口径 ——
            # 与 nautilus「无数据即不收费」相反：我们选**拒跑**，因为静默的错成本比缺数据更贵。
            raise BadArgs(
                "未声明资金费口径：crypto 回测本轮会用到资金费，请在三者中**显式选一条** —— "
                '① CONFIG["funding"] = "live"（用库内真实费率表，最准；按真实结算时刻逐笔结）；'
                "② CONFIG[\"funding_rate\"] = <每次结算的费率，如 0.0001>"
                "（固定费率敏感性分析；结算周期自动从 funding_effective.period_h 读）；"
                "③ CONFIG[\"no_funding\"] = True（整轮不计资金费，只测价格）。"
                "为什么不给缺省：旧行为是不声明就静默按 0.0001/8h 计，而库内实测 4h 周期占 "
                "62.3% ⇒ 那个数比真实成本约高一倍，且没人知道自己用的是它（B4a，2026-11-10）")
        if pl.get("no_liquidation") or strat.config.get("no_liquidation"):
            crypto_extra += ["--no-liquidation"]
        # 🔴 B1（2026-11-10）收口：把**来源**交给引擎（一个旗标，只进产物、不改计算）。
        #    10 项全标注（引擎侧 `CostSource` 枚举），缺省项显式写 EngineDefault
        #    —— 这样 `costs_incomplete` 才有意义（"没人选过它"）。顺序固定便于对拍。
        _cost_prov = {k: _cost_src.get(k, "EngineDefault")
                      for k in ("taker_rate", "maker_rate", "slippage", "exit_fill",
                                "liq_fee_rate", "liq_forfeit_margin", "funding_rate",
                                "maint_tiers", "symbol_filters", "leverage_brackets")}
        crypto_extra += ["--cost-provenance",
                         json.dumps(_cost_prov, ensure_ascii=False, sort_keys=True)]
    elif _rd.key == "fut":
        # 期货域（2026-10-13）：与加密同构，但**多一张规格表**（乘数/tick/保证金率/三档手续费）
        # —— 期货没有这些参数就算不出任何结论，引擎对缺规格 fail-closed（不按 0 糊）。
        # 三条与加密同源的硬边界：① 时间 Asia/Shanghai 且**夜盘归下一交易日**（装配层已算好
        # `trading_day`，引擎按它聚合；按 `ts` 自然日切 = 错一天 = 前视一天）；② 无复权
        # （恒等双视图）；③ 目标方向协议（`buy`=目标持多 / `sell`=目标持空，反手要两条决策）。
        # `market` / `fill_mode` 缺省均来自表声明（`market` / `default_fill_mode`），此处不再赋值。
        _ff = fut_freq(bars_in)
        # 守卫①：**三域不混跑**（一个回测只能属于一个市场）
        from .universe import fut_symbols_of
        _uni = strat.config.get("universe") or []
        _fs = fut_symbols_of(_uni)
        _other = [u for u in ([_uni] if isinstance(_uni, str) else _uni)
                  if not str(u).startswith("fut:")]
        if _fs and _other:
            raise BadArgs(f'CONFIG.universe 混了两个市场：期货项 {_fs} 与其它项 {_other}。'
                          '期货回测的 universe 只能有 fut: 项（A 股池/代码与加密符号在期货域无意义）')
        # 守卫②：CONFIG.freq 与 bars 粒度必须一致（不一致时"能跑但时间对不上"，比报错难查）
        _want = {"1m": "1min", "5m": "5min", "15m": "15min",
                 "30m": "30min", "60m": "60min", "1d": "day"}[_ff]
        if str(strat.config.get("freq")) != _want:
            raise BadArgs(f'CONFIG.freq 与 bars 粒度不一致：bars="fut:{_ff}" 要求 '
                          f'freq="{_want}"，得到 {strat.config.get("freq")!r}')
        bars, bars_src_meta = materialize_bars_fut(
            strat, out_dir, period=(start, end), freq=_ff, codes=pl.get("codes"))
        _specs = str((bars_src_meta or {}).get("specs") or "")
        if not _specs:
            raise BadArgs("期货装配没产出规格表（specs）—— 引擎 `--specs` 必填，"
                          "缺它就没有保证金/手续费可言；检查 ducklake_fut.fut_variety")
        crypto_extra += ["--market", _rd.market, "--specs", _specs]   # 市场名 = 表声明
        # 期货专属可覆盖项（缺省走引擎缺省：滑点 1 跳 / 平仓优先平昨 / 换月平仓开）
        if pl.get("slippage_ticks") is not None:
            crypto_extra += ["--slippage-ticks", str(float(pl["slippage_ticks"]))]
        _cp = pl.get("close_pref") or strat.config.get("close_pref")
        if _cp:
            crypto_extra += ["--close-pref", str(_cp)]
        if pl.get("no_roll") or strat.config.get("no_roll"):
            crypto_extra.append("--no-roll")
        # 换月价差（展期价差）记账开关（F-3，2026-10-14）：缺省由引擎取 **on**，
        # 这里只在策略显式声明时透传 —— **通路必须端到端**（否则"功能只能直调 exe 用" = 没交付）。
        # 声明方式与 `no_roll`/`close_pref` 同规矩：`CONFIG.roll_cost = "off"`，或
        # `--params '{"roll_cost":"off"}'`（该键需在策略 CONFIG 里先声明）。
        _rc = pl.get("roll_cost")
        if _rc is None:
            _rc = strat.config.get("roll_cost")
        if _rc is not None and str(_rc).strip() != "":
            _rcs = str(_rc).strip().lower()
            if _rcs not in ("on", "off"):
                raise BadArgs(f'roll_cost 须为 "on"|"off"，得到 {_rc!r}')
            crypto_extra += ["--roll-cost", _rcs]
        # `--defer-max`（推迟成交上限，配合涨跌停/停牌）是 **A 股专属** —— 期货引擎对
        # 异域旗标 fail-closed。置 `None` 即不进命令行（`_run_exe` 按 `--market` 取值判），
        # 同时让产物 `effective_params.defer_max` 如实记 None（不谎报 3）。
        defer_max = None
    elif _rd.key == "etf":
        # ETF 事实层（parquet_v2/etf，2026-10-10 新增）：双视图列契约与 lake2 逐列相同，
        # 数据源换成本仓 ETF 域（CHESHI 库迁移 + 腾讯日更）。ind 快照走同一条
        # materialize_ind_lake（fin_sql 里用 bars + 需要时 join idx.idx_day）。
        bars, bars_src_meta = materialize_bars_etf(
            strat, out_dir, period=(start, end), universe_mode=universe_mode)
        if not pl.get("ind") and strat.manage is not None and _rd.ind_snapshot:
            from .sources import materialize_ind_lake
            _ind_auto = materialize_ind_lake(strat, bars, out_dir)
            pl["ind"] = _ind_auto
            keep["ind"] = _ind_auto
        elif not pl.get("ind"):
            ind_sql = lake_ind_sql(strat)
    elif _rd.key == "ashare":
        # 双视图（2026-09-29 定稿）：后复权做信号 + 原始价做撮合；引擎按 raw_* 列走真实价。
        # "lake2" 保留为等价别名（历史写法），语义与 "lake" 完全相同。
        bars, bars_src_meta = materialize_bars_lake(
            strat, out_dir, period=(start, end), universe_mode=universe_mode)
        if not pl.get("ind") and strat.manage is not None and _rd.ind_snapshot:
            # 🔴 **manage 的 ind 快照内建**（2026-10-07）：`managed.py::_ensure_bars` 只认
            # 独立连接里 read_parquet 的 ind parquet，而下面 `ind_sql` 建的只是**视图**
            # （活在 ctx 自己的连接里，跨连接不可见）⇒ 直连 + manage 的调用侧此前都得
            # 复刻一遍 prep_ind（`工作区\\B2专用池_20260930\\_14_backtest.py` 的临时绕行，
            # 见 `报告\\回测\\b2_lowvol\\NOTES.md` §六.2）。现在由管线自己物化：
            # 调用侧一行 `run_backtest_pipeline({"strategy":…, "bars":"lake", …})` 即可，
            # 不必知道 ind 快照这回事（CLI `strategy backtest` 也吃这条路径）。
            # 仅在**两遍（manage）路径**生效：单遍路径继续用视图，逐位不变（零回归）。
            from .sources import materialize_ind_lake
            _ind_auto = materialize_ind_lake(strat, bars, out_dir)
            pl["ind"] = _ind_auto
            keep["ind"] = _ind_auto          # 产物留痕（metrics.json 的 ind 路径）
        elif not pl.get("ind"):
            ind_sql = lake_ind_sql(strat)
        # ctx 里 ind（快照）与 ind_sql（fin_sql 视图）**互斥**（构造期校验）：
        #   · 单遍路径 / 非 manage → ind_sql 视图（既有行为，逐位不变）；
        #   · 两遍（manage）路径 → 上面内建的 ind 快照（pl["ind"] 非空 → 这里不再读视图）；
        #   · 调用侧显式传 pl["ind"] → 尊重调用侧（研究/对拍可自带快照）。
    else:
        # 新增域**必须在管线里接线**：不许静默按 A 股口径跑（拿错数据却不报错 = 最坏的一类）。
        # 退役域（kline）更早被 `_dom.retired_msg` 拦下，走不到这里。
        raise BadArgs(
            f"域 {_rd.key!r}（bars={bars_in!r}）在回测管线里**没有装配接线**："
            "新增资产域必须在本函数里加一段接线（守卫 + 物化 + 引擎旗标），"
            "或先按显式 parquet 快照路径传 `bars=<文件路径>`。禁止静默按缺省域跑。")
    # 分钟快照来源：pl 显式优先，其次策略 CONFIG["bars_intraday"]（2026-10-11 新增，
    # 让"日线信号 + 分钟出场"的策略自足可跑，不必每个调用侧都补 pl 键）。
    intraday_in = pl.get("bars_intraday") or strat.config.get("bars_intraday")
    # 🔴 2026-10-11 放宽：**daily 与分钟快照可以共存**。
    # 原先这里硬拒（"daily 只覆盖日线"），理由不成立：逐日成分列 in_universe 物化在**日线**
    # bars 上，而信号 SQL 查的就是日线 bars；分钟快照只承担**出场/成交时点**（manage 用
    # ctx.intraday() 推演 touch、引擎按分钟撮合）。两者作用对象不同，无口径冲突。
    # 实测（csi800_payoff_short）：daily + lake:5min 正常跑通，日线侧 in_universe 语义不变。
    # ⚠️ 需要分钟级退出精度的策略**不必**再退到 union + 自建成分过滤。
    if intraday_in is None:
        bars_intraday = None
    elif (_i_dom := resolve_domain(intraday_in)) is not None and _i_dom.retired_msg:
        # 退役源的**分钟**入口文案与日线不同（表里两套文案，`retired_intraday_msg`）
        raise BadArgs(_i_dom.retired_intraday_msg or _i_dom.retired_msg)
    elif is_intraday_lake_spec(intraday_in):
        bars_intraday = None                   # 业务层分钟：推迟到决策产生后物化（白名单依赖决策日）
    else:
        bars_intraday = str(intraday_in)       # 显式 parquet 快照路径（既有行为）
    # 域与 A 股专属机制的**互斥**守卫（fail-closed，不静默忽略）—— 文案 = 表字段
    # （2026-10-18：判据从 `market == "crypto"` 改为读 `forbids_*_msg`，空串 = 本域允许）。
    if bars_intraday is not None and _rd.forbids_intraday_msg:
        raise BadArgs(_rd.forbids_intraday_msg)
    if universe_mode == "daily" and _rd.forbids_universe_daily_msg and _roll_res is None:
        # 加密域的 `daily` **只对 `crypto_roll:` 开放**（区间来自规则计算、可审计、
        # 有成员指纹），其余情形保持原样 fail-closed —— 守卫**不放松**，只是多了一个
        # 受控且可自证的来源（DEF-20261024-08）。
        raise BadArgs(_rd.forbids_universe_daily_msg)

    def _clip(df):
        if not start and not end:
            return df
        # 日期格式归一（YYYYMMDD / YYYY-MM-DD 均可）：去横线后比较，
        # 防止 '2024-…' 与 '20240116' 字典序失配把全区间滤空（2026-09-24 review 加固）
        ts = df["time"].astype(str).str[:10].str.replace("-", "", regex=False)
        m = pd.Series(True, index=df.index)
        if start:
            m &= ts >= str(start).replace("-", "")
        if end:
            m &= ts <= str(end).replace("-", "")
        return df.loc[m].reset_index(drop=True)
    # 仓位口径（policy 在策略 CONFIG）：params.size_fraction / params.pct_per_position → 引擎
    _sf = (strat.params or {}).get("size_fraction") or (strat.params or {}).get("pct_per_position")
    size_extra = ["--size-fraction", str(float(_sf))] if _sf else []
    # 公司行为事件表缺省（2026-10-11 ETF 域）：ETF run 缺省挂 ETF 专用除权除息事件表 ——
    # 实测未挂时 8 只 ETF 组合 10.7 年**少算约 130pct 累计收益**（588200.SH 2026-07-21
    # 原始价一天 −61.9% 而真实 +14.3%；513100.SH 2022-01-14 k=5.0）。A 股路径逐位不变
    # （A 股 = 引擎自己缺省目录 fact\xdxr ⇒ 表里 `ca_events=None`）。
    # pl["no_xdxr"] 关闭；pl["xdxr"] 显式给路径时尊重调用侧（与引擎旗标同名同义）。
    # ⚠️ 2026-10-18：判据从 `is_etf_spec(bars_in)` 改为读**表字段 `ca_events`**。
    if _rd.ca_events is not None:
        if pl.get("no_xdxr"):
            size_extra += ["--no-xdxr"]
        else:
            _ca = pl.get("xdxr") or _rd.ca_events
            if Path(_ca).exists():
                size_extra += ["--xdxr", str(_ca)]
                keep["xdxr"] = str(_ca)
    if pl.get("capital"):                    # 同资金对照用（lot 取整粒度受资金规模影响）
        size_extra += ["--capital", str(float(pl["capital"]))]
    else:
        _defaults_applied.append("capital")  # 不传 = 引擎缺省 1e6（文档推荐 1e5）
    # 分侧成交时点（对齐 CHESHI：买 T+1 开盘 / 卖触发日收盘）：文档五件套写
    # `sell_fill=close`，而**引擎缺省是"跟随 fill_mode"**（engine.rs:
    # `cfg.sell_fill.unwrap_or(cfg.fill_mode)`）—— 2026-10-03 review MINE-01 把缺省对齐文档。
    # ⚠️ 只对**声明了该缺省的域**设（表字段 `default_sell_fill`；加密/期货 = None，
    # 因为引擎不吃该旗标、注入即 fail-closed）。
    _sell_fill = pl.get("sell_fill")
    if _sell_fill is None and _rd.default_sell_fill:
        _sell_fill = _rd.default_sell_fill
        _defaults_applied.append("sell_fill")
    if _sell_fill:
        size_extra += ["--sell-fill", str(_sell_fill)]
    # 优先级：pl 覆盖 > 策略 CONFIG.params（2026-10-01 全项目 review 修复）—— 原顺序反了，
    # 使文档承诺的「pl["max_positions"] 覆盖」在策略已声明该参数时**静默失效**。
    # A 股成本覆盖（2026-10-12）：pl["fees"] 已在上方校验过；这里只透传为引擎旗标。
    # ⚠️ 只传**给到的键**：没给的键由引擎 pf_of 回落 defaults（缺省值不会因为传了别的键而变）。
    if _fees:
        for _k, _flag in _FEE_FLAGS.items():
            if _fees.get(_k) is not None:
                size_extra += [_flag, repr(float(_fees[_k]))]
    _mp = int(pl.get("max_positions") or (strat.params or {}).get("max_positions") or 0)
    if _mp:                                  # 单/两遍路径都必须带上（2026-09-25 修复：单遍漏传
        size_extra += ["--max-positions", str(_mp)]   #   致仓位上限静默失效，重放同决策集结果不一致）
    # 风控（P2，2026-10-19）：pl["risk"] = 风控配置 dict（键见 engine::RiskCfg：
    # max_symbol_exposure_pct / max_total_exposure_pct / max_drawdown_stop_pct / max_entries_per_day）。
    # **不给就不传旗标** ⇒ 引擎内全部风控检查短路 ⇒ 旧 run 逐位不变。
    # ⚠️ 只做了 A 股/ETF：加密/期货传了会被引擎 fail-closed 拒跑（不静默忽略）。
    if pl.get("risk"):
        size_extra += ["--risk-config", json.dumps(pl["risk"], ensure_ascii=False, sort_keys=True)]
        keep["risk"] = pl["risk"]

    # ---------- 目标权重日频再平衡（DEF-20261022-18，2026-10-23，**opt-in**） ----------
    # 三档优先级（与 bars_warmup / exclude_symbols 同一套）：调用侧 pl > CONFIG 顶层 > CONFIG.params。
    # 缺省关 ⇒ 既有 run 的 decisions **逐行不变**、引擎旗标一个都不加。
    _wr_raw = (pl.get("weight_rebalance") if pl.get("weight_rebalance") is not None
               else (strat.config.get("weight_rebalance")
                     if strat.config.get("weight_rebalance") is not None
                     else (strat.params or {}).get("weight_rebalance")))
    _wr_on = bool(_wr_raw) if _wr_raw is not None else False
    _rt_raw = (pl.get("rebalance_tol") if pl.get("rebalance_tol") is not None
               else (strat.config.get("rebalance_tol")
                     if strat.config.get("rebalance_tol") is not None
                     else (strat.params or {}).get("rebalance_tol")))
    _rt = float(_rt_raw) if _rt_raw is not None else 0.0
    if _wr_on:
        if not _rd.supports_weight_rebalance:   # 读表（DEF-20261026-11；原 `_rd.key != "crypto"`）
            raise BadArgs(
                f"weight_rebalance 目前只支持加密域（--market crypto），本轮回测是 "
                f"{_rd.key!r}；A 股/期货/ETF 的日频目标权重再平衡尚未实现（别让它静默失效）")
        if not (0.0 <= _rt < 1.0):
            raise BadArgs(f"rebalance_tol 须在 [0,1)（占权益比例），得到 {_rt}")
        crypto_extra += ["--weight-rebalance"]
        if _rt > 0.0:
            crypto_extra += ["--rebalance-tol", str(_rt)]
        keep["weight_rebalance"] = {"enabled": True, "tol": _rt}

    # ---------- 目标组合重设（DEF-20261023-03 主体，2026-10-27，**opt-in**） ----------
    # 与上一条的 `weight_rebalance` 是**两件事**（口径见 `docs\策略层契约.md` §2.7）：
    #   · weight_rebalance = **目标**口径：目标下移就减，但决策只在策略给出的那几根 bar 上发生；
    #   · target_portfolio = **账本**口径：每根有决策的 bar 把账本调向目标组合，且同一成交时刻
    #     的一批决策**先净减、后净增**（腾出的槽位当根复用）、`reduce_only` 在空仓上 = 无操作。
    # 三档优先级与 weight_rebalance 同一套：调用侧 pl > CONFIG 顶层 > CONFIG.params。
    # 🔴 缺省（不带这个键）⇒ 引擎旗标一个都不加、runner 行为不变 ⇒ **既有 run 逐位不变**
    #    （判据：本文件对应的 tests\test_target_portfolio_wiring.py 判据① + 引擎侧
    #     `engine_crypto::tests::target_portfolio_off_is_bit_identical`）。
    _tp_raw = (pl.get("target_portfolio") if pl.get("target_portfolio") is not None
               else (strat.config.get("target_portfolio")
                     if strat.config.get("target_portfolio") is not None
                     else (strat.params or {}).get("target_portfolio")))
    _tp_on = bool(_tp_raw) if _tp_raw is not None else False
    if _tp_on:
        # 域守卫：目前只有加密引擎实现了本模式（引擎侧 FLAG_SPECS 同样是 crypto-only，
        # 异域传 `--target-portfolio` 会 rc=2）。抽成**纯函数** [`check_target_portfolio_domain`]
        # 是为了能在不连库的情况下单测（A 股/期货夹具很贵，而这条守卫是纯声明判断）。
        # ⚠️ 没复用 `_rd.supports_weight_rebalance`：那是**另一个**能力位（目标口径再平衡），
        #    混用会让"哪天加密支持了 A 却写着 B"变成静默错；新增注册表字段超出本次写权。
        check_target_portfolio_domain(_rd.key, True)
        if not (0.0 <= _rt < 1.0):      # 与 weight_rebalance 共用同一个死区参数
            raise BadArgs(f"rebalance_tol 须在 [0,1)（占权益比例），得到 {_rt}")
        crypto_extra += ["--target-portfolio"]
        # 死区旗标**只加一次**：两条能力共用 `--rebalance-tol`，同时开会重复传参
        if _rt > 0.0 and not _wr_on:
            crypto_extra += ["--rebalance-tol", str(_rt)]
        keep["target_portfolio"] = {"enabled": True, "tol": _rt}
    # runner 侧：本模式要求**每根 bar 都出决策**（否则"账本调向目标"没有决策可执行）——
    # 与 `weight_rebalance=True` 走同一条 `wgt:rebalance` 生成路径。缺省（两者都关）⇒ False。
    _rb_emit = _wr_on or _tp_on

    # ---------- 单遍路径（无 manage：零回归） ----------
    # 🔴 **守卫 B 的实现（DEF-20261024-08）**：两条路径（单遍 / 两遍）各有一份"喂给引擎的
    # 决策文件"，口径必须**同一处**判 —— 否则迟早只改一边（本仓的 `_build_result` 就是
    # 为"两份字典靠人同步"这个病而建的）。所以抽成闭包，两处都调它。
    def _check_roll_opens(dec_path, s0, e0) -> None:
        if _roll_res is None:
            return
        from .crypto_pool import check_opens_in_members
        _ck = check_opens_in_members(dec_path, _roll_res["intervals"], s0, e0)
        if _ck["ok"]:
            return
        _v = "、".join(f"{x['symbol']}@{x['day']}" for x in _ck["violations"])
        raise BadArgs(
            f"滚动池的逐日成员约束**被绕过**：{_ck['n_violations']}/{_ck['n_opens']} 条开仓"
            f"落在当日非成员上（前 {len(_ck['violations'])} 条：{_v}）。\n"
            f"  规则 {_roll_res['rule']}  区间 {_ck['rule_window'][0]}~{_ck['rule_window'][1]}\n"
            f"  可能原因：① 策略 SQL 里 `in_universe` 写了但条件写反/被 OR 掉；"
            f"② 只对某个子查询生效；③ 用了 `ctx.bars()`/pandas 绕过了该列。\n"
            f"  正确口径：开仓必须 ⊆ 当日成员（平仓腿允许在池外：本轮 "
            f"{_ck['closes_outside']}/{_ck['n_closes']} 条，属正常）。")
    if strat.manage is None:
        dec = str(out_dir / "decisions.parquet")
        # 🔴 **加密单遍也必须走目标方向协议**（2026-10-07 修，实测踩到）：
        # 此前单遍路径恒 `allow_short=False`（A 股边沿语义：1→0 = 'sell'），而加密引擎里
        # `sell` = **目标持空**（空仓 sell = 开空）⇒ 只要有一笔买入被引擎拒单
        # （实测 `max-positions` 满仓 37 笔拒单），它配对的那条 'sell' 就**变成开空**：
        # 实测 4 个月 run：open 记录 **64 笔 sell / 48 笔 buy**，平空那侧均值 −160.5
        # （策略从"急跌接多"被静默改成"追跌做空"）。带 `allow_short=True` 后，
        # 平仓类决策全部带 `reduce_only`（见 runner 的同名注释），空仓/同向一律**拒单**
        # 而不是反向开仓 —— 与两遍路径（2026-10-03 C-2 修复）口径一致。
        # A 股传 False ⇒ SQL 与输出 schema **逐位不变**。
        info = run_to_parquet(strat, bars, dec, ind=pl.get("ind"), ind_sql=ind_sql,
                              allow_short=_rd.allow_short,
                              # 🔴 D7（2026-10-15）：策略执行连接的溢写目录必须显式给 ——
                              # 不给则走 DuckDB 默认**相对路径** `.tmp`（按 cwd 解析）⇒ 落进
                              # `E:\A-data\apps\.tmp`，实测堆过 19 文件 / 47.54GB（D7_溢写证据.md）。
                              # 口径与 `sources.py` 的 `<dest>/tmp` 一致：产物目录内的 tmp/。
                              tmp_dir=Path(out_dir) / "tmp",
                              # DEF-20261022-18 / DEF-20261023-03：目标权重日频再平衡
                              # **或**目标组合重设 ⇒ 每根 bar 都出决策（缺省两者都关 ⇒ 逐行不变）
                              weight_rebalance=_rb_emit)
        if start or end:
            # 单遍路径决策裁剪（2026-09-25 补齐，对齐两遍 _clip 语义）：信号 SQL 仍可
            # 全量算（含预热状态演化），窗外决策不进引擎；冷启动语义由策略信号自己声明
            # （如 pe_gap 的 ev 窗外置 NULL → 起点重置）。裁剪是幂等 no-op 当快照=窗口。
            import pandas as pd
            d0 = pd.read_parquet(dec)
            _clip(d0).to_parquet(dec)
            info["rows"] = int(len(_clip(d0)))
        # 信号漏斗（2026-10-07 产物增强）：单遍路径的"信号数" = 裁剪后决策行数
        signals_info = {"rows": int(info.get("rows") or 0)}
        if is_intraday_lake_spec(intraday_in):   # 分钟快照：种子=决策行 (码, 日) 对（业务层双视图）
            import pandas as pd
            _d = pd.read_parquet(dec)
            bars_intraday, _m = materialize_intraday(
                _d[["ts_code", "time"]], str(intraday_in), out_dir)
            if bars_intraday:
                # 双快照模式下 decisions 的 time 类型须与 **intraday** 一致（引擎 time_ty 守门）；
                # ⚠ 2026-10-01 修复（全项目 review）：还须与两遍路径同口径**补 +15h 收盘确认位移**。
                # 原实现只把类型从 DATE 重写成 "YYYY-MM-DD 00:00:00"，引擎 NextOpen 取
                # 「当根之后的下一根 5min 桶」= **决策日当日 09:35** —— 而该决策正是用当日收盘价
                # 算出的信号 → **前视**（两遍路径用 T 15:00 规避，这里漏了）。
                # 补 15h 后决策时刻 = T 15:00 → 次根 = T+1 09:35，与两遍路径语义一致。
                from .managed import bars_time_type, write_decisions
                _d = _d.copy()
                _d["time"] = pd.to_datetime(_d["time"]) + pd.Timedelta(seconds=close_confirm_offset_s(getattr(_dom, "key", "") or ""))
                write_decisions(_d, bars, dec, t_ty=bars_time_type(bars_intraday))
        if bars_intraday and not is_intraday_lake_spec(intraday_in):
            # 显式 parquet 分钟快照路径的类型统一（2026-10-01 全项目 review 修复 #26）：
            # 此前只有 lake 分支重写 decisions 的 time 类型，照注释/文档走手工快照的人
            # 在「日线 DATE + 分钟 TIMESTAMP」这一标准组合下必然撞
            # `bad_args: time 类型不一致 — decisions=DATE, intraday=TIMESTAMP`（fail fast
            # 不静默，但文档承诺的"既有行为可用"并不成立）。现两条分支同口径处理：
            # 类型 CAST 到 intraday 快照类型 + 补 15h 收盘确认位移（同上文 lake 分支的理由）。
            import pandas as pd
            from .managed import bars_time_type, write_decisions
            _t = bars_time_type(bars_intraday)
            _d = pd.read_parquet(dec).copy()
            if "DATE" not in _t.upper():
                _d["time"] = pd.to_datetime(_d["time"]) + pd.Timedelta(seconds=close_confirm_offset_s(getattr(_dom, "key", "") or ""))
            write_decisions(_d, bars, dec, t_ty=_t)
        if bars_intraday:                    # 双快照模式：成交 bar 查找走分钟快照
            size_extra = size_extra + ["--bars-intraday", bars_intraday]
        d = _run_exe(exe, bars, dec, fill_mode, defer_max, size_extra + crypto_extra)
        # 🔴 **守卫 B（单遍路径，DEF-20261024-08）**：引擎真吃的那份决策里，开仓腿必须 ⊆ 当日成员。
        # 放在 `_build_result/_emit_report` 之前 —— 违规的 run 不该装成"一份结果"落进 `报告\回测`。
        _check_roll_opens(dec, start, end)
        # 单遍路径：`extra=None`（没有 `entries`/`manage` 块）。共同键全部由 `_build_result`
        # 一处产出 —— 见该函数的 docstring（DEF-20261026-10）。
        res = _build_result(
            keep=keep, bars_intraday=bars_intraday, decisions=dec,
            decision_rows=info["rows"], signals=signals_info,
            signal_seconds=info["seconds"], bars_source=bars_src_meta, d=d,
            fill_mode=fill_mode, defer_max=defer_max, sell_fill=_sell_fill,
            defaults_applied=_defaults_applied)
        _attach_inputs(res)          # DEF-20261022-08：必须在落盘**之前**（要进 metrics.json）
        _emit_report(res, strat=strat, strategy_path=strategy_path, bars=bars, out_dir=out_dir,
                     pl=pl, start=start, end=end, fill_mode=fill_mode)
        res["inputs_pruned"] = _prune_run_inputs(str(out_dir), pl, res.get("run_dir"))
        # DEF-20261026-20：信号 SQL 里"写了但引擎不读"的列 ⇒ 进产物（`extra_cols`）
        res.update(_patch_extra_cols(res.get("run_dir"), info.get("cols_audit")))
        return res

    # ---------- 两遍路径（manage 契约 §4） ----------
    # 加密走**单开的** `managed_crypto`（2026-10-02）：状态三件套的列契约不同
    # （`symbol`/`size f64`/`direction`/无复权），A 股 ctx 会把小数仓位按整手截断、
    # 把空头当多头算止损方向 —— 静默错判。**决策文件契约两域相同**（引擎 `input.rs`：
    # `ts_code,time,action`+`qty`/`frac`），故 `merge`/`write_decisions` 原样复用。
    # ⚠️ 2026-10-18（task-3 阶段 2）：`run_manage` / `run_manage_crypto` 不再在这里 import ——
    # manage 入口由**注册表**按域解析（`sources.domain_manage(_rd)`，`manage_ref` 字符串延迟
    # import，导入时机与原先一致：仍在两遍路径进入后才 import）。
    from .managed import bars_time_type, entries_have_clock, merge, write_decisions

    entries = str(out_dir / "entries.parquet")
    # allow_short：**目标方向协议的域专属**（2026-10-03）—— 信号值域扩为 {-1,0,1}（目标方向），
    # 反手发两条同刻决策（step=0 平旧 + reduce_only / step=1 开新）。A 股/ETF 传 False ⇒
    # SQL 与输出 schema 逐位不变。取值 = 表字段 `DomainSpec.allow_short`（2026-10-18）。
    info = run_to_parquet(strat, bars, entries, ind=pl.get("ind"), ind_sql=ind_sql,
                          allow_short=_rd.allow_short,
                          # D7（2026-10-15）：同单遍路径 —— 溢写落 `<out_dir>/tmp`，不落 apps\.tmp
                          tmp_dir=Path(out_dir) / "tmp",
                          # DEF-20261022-18 / DEF-20261023-03：同上（缺省两者都关 ⇒ 逐行不变）
                          weight_rebalance=_rb_emit)
    entries_df = _clip(pd.read_parquet(entries))
    if is_intraday_lake_spec(intraday_in):   # 分钟快照：种子=buy 边沿 (码,日) 对（出场/重试/defer 由 41 日窗覆盖）
        bars_intraday, _m = materialize_intraday(
            entries_df.loc[entries_df["action"] == "buy", ["ts_code", "time"]],
            str(intraday_in), out_dir)
    # 双快照模式下决策 time 的 CAST 基准 = intraday 快照类型（TIMESTAMP）——
    # 引擎的类型一致性检查按「有 intraday 时 decisions↔intraday」执行
    t_ty = bars_time_type(bars_intraday) if bars_intraday else None
    if bars_intraday:
        # 双快照语义：日线信号在 T 收盘确认 → 决策时刻标 **T 日 15:00**（收盘确认时刻），
        # 5min 撮合层 NextOpen 找 > 15:00 的首根 = T+1 09:35 桶 —— T+1 开盘语义在分钟层保持。
        # entries.time 带时刻后 merge 的 _to_td 不再 normalize，manage 的分钟卖出决策可直达引擎。
        entries_df["time"] = (pd.to_datetime(entries_df["time"])
                              + pd.Timedelta(seconds=close_confirm_offset_s(getattr(_dom, "key", "") or "")))
    # 试跑只喂**开仓类**决策（manage 接管出场：平仓类不进试跑，否则试跑持仓被信号平掉）。
    # - A 股/ETF/期货（单向或既有口径）：开仓类 == `action=='buy'` —— **既有行为逐位不变**
    # - 加密（双向，2026-10-03）：开仓类由 runner 标 `note='sig:open'`。⚠️ 只按
    #   `action=='buy'` 会**漏掉全部空头**（开空是 sell）⇒ 锚点态没有空头持仓
    #   ⇒ 空头出场决策缺失 = 孤儿空头仓位（与 §11.1 同类失效）。
    # ⚠️ 2026-10-18：判据从 `market == "crypto"` 改为读**表字段 `trial_entry_by_note`**。
    #   期货**刻意保持 False**（走 buy 分支）—— 期货虽同为目标方向协议，但这是既有行为，
    #   改成 True 属语义变更（试跑锚点集会变 ⇒ 决策集变），须单独走对拍（表里已写明）。
    if _rd.trial_entry_by_note:
        # DEF-20261022-18 / DEF-20261023-03：日频再平衡行（`wgt:rebalance`）在试跑里也算"开仓类"——
        # 否则目标权重 / 目标组合策略的锚点态会**没有持仓**（manage 的出场决策全落空）。
        # 缺省（两条能力都关）时集合只有 `sig:open` ⇒ 既有行为逐位不变。
        _entry_notes = ("sig:open", "wgt:rebalance") if _rb_emit else ("sig:open",)
        buys = entries_df.loc[entries_df["note"].astype(str).isin(_entry_notes)]
        _no_entry_msg = ("信号未产生任何开仓边沿（note='sig:open' 行）—— 检查 signals 的"
                         "目标方向取值（1=持多 / -1=持空）与预热门槛")
    else:
        buys = entries_df.loc[entries_df["action"] == "buy"]
        _no_entry_msg = "信号未产生任何买入边沿（entries 无 buy 行）"
    if buys.empty:
        raise BadArgs(_no_entry_msg)
    # 信号漏斗（2026-10-07 产物增强）：entries_df = 窗口内边沿（买卖都算），buys = 开仓边沿
    signals_info = {"rows": int(len(entries_df)), "buy_edges": int(len(buys))}
    entries_buy = str(out_dir / "entries_buy.parquet")
    write_decisions(buys, bars, entries_buy, t_ty=t_ty)
    if t_ty is None:
        t_ty = bars_time_type(bars)

    # 同单遍路径：pl 覆盖优先于 CONFIG.params（2026-10-01 review 修复）
    max_pos = int(pl.get("max_positions")
                  or (strat.params or {}).get("max_positions") or 0)
    # 收敛默认 3 轮（契约 §4 修订）：试跑无出场 → manage 首轮决策基于"未出场"状态，
    # 需至少两轮才到不动点（相邻两轮决策集一致 + manage_rejects=0）
    converge = max(1, int(pl.get("converge", MANAGE_CONVERGE_DEFAULT)))
    # ---------- 单轮 manage 模式（DEF-20261023-04 ②，2026-10-27）----------
    # `converge` **强制 1**：单轮模式按设计不做收敛迭代（第 2 轮起才有"决策集是否稳定"可谈）。
    # 注意：这不是把 D1（不收敛 + 状态反馈型原语 ⇒ 拒跑）放宽 —— 单轮模式在**花掉第一遍
    # 回测之前**就把那类原语拒了（`manage_once_guard`，比两遍版更严，见下方锚点段）。
    _manage_once = manage_once_requested(pl, strat.params)
    if _manage_once and converge != 1:
        print(f"[info] --manage-once（单轮模式）：跳过 converge 迭代（{converge} → 1 轮）；"
              f"止损/止盈类纯减仓 manage 不依赖收敛", file=sys.stderr, flush=True)
        converge = 1
    extra = size_extra + (["--bars-intraday", bars_intraday] if bars_intraday else []) \
        + (["--max-positions", str(max_pos)] if max_pos else [])

    # ---------- P3 段间编排（account_loop，2026-10-19） ----------
    # opt-in：**不给 `account_loop` ⇒ 走下面既有的两遍路径，行为逐位不变**。
    # 只支持 A 股/ETF：续跑快照是 `Pf` 格式，加密/期货的账本是独立实现（引擎侧已 fail-closed）。
    if pl.get("account_loop"):
        # 读表（DEF-20261026-11；原 `_rd.key not in ("ashare","etf")`）：
        # `DomainSpec.supports_account_loop` 声明"这个域的续跑快照是 A 股 Pf 格式"。
        if not _rd.supports_account_loop:
            raise BadArgs(
                f"account_loop 目前只支持 A 股/ETF（当前域 {_rd.key}）：续跑快照是 Pf 格式，"
                f"加密/期货的账本（PfCrypto/PfFut）是独立实现，快照不通用")
        _res = _run_account_loop(
            strat=strat, bars=bars, entries_buy=entries_buy, out_dir=out_dir,
            extra=extra, fill_mode=fill_mode, defer_max=defer_max, exe=exe,
            t_ty=t_ty, capital=float(pl.get("capital") or 1_000_000.0),
            manage_fn=domain_manage(_rd), ind_path=pl.get("ind"),
            segments=int(pl.get("account_loop_segments", 4)), max_pos=max_pos,
            # 本域声明的拒单标的列名（正本 = DomainSpec.reject_code_key）—— 见 _run_account_loop 内的注释
            reject_key=getattr(_rd, "reject_code_key", None),
        )
        _res["signals"] = signals_info
        _attach_inputs(_res)         # DEF-20261022-08（段间编排路径返回 early，与其他两条同口径）
        return _res

    # 试跑（pass 1）= **幻想撮合**（契约 §4 修订）：巨大资金 + 极小仓位 + 不限槽位 →
    # 每笔入场决策都得到"若成交"事实（价格/日期与终跑同规则），且权益近乎平坦（风控自然惰性，
    # 由后续轮次用真实权益接管）；只喂买入（出场由 manage 接管）
    state_dir = out_dir / "manage_state"
    trial_extra = (["--bars-intraday", bars_intraday]
                   if bars_intraday else [])
    # 🔴 2026-10-23（开发模式实测，`crypto_trend_daily_v3` 接实盘线时撞出来）：
    #    **幻想试跑会被「逐符号维持保证金档位表」打死** —— 试跑本金 `--capital 1e9`，
    #    而按 `frac`/`weight` 成比例建仓的加密策略在这个本金下名义额轻松越过币安末档
    #    （实测：DOGE 名义 **4,191 万** > 末档 3,000 万；SUI **8,677 万** > 500 万；
    #    XRP 7,980 万 > 5,000 万），`maintenance_margin_progressive` **fail-closed**
    #    ⇒ 整个回测 rc=3、一条读数都拿不到。**这不是策略的错**：试跑轮的任务是
    #    "每笔入场决策都得到若成交的价格/日期事实"，它不该被真实交易所的档位上限卡住
    #    （真实档位校验在**终跑**轮照旧全开，那里才是要出读数的地方）。
    #    ⇒ 试跑轮剥离 `--maint-tiers`（只剥这一个：`--leverage-brackets`/`--symbol-filters`
    #    是"拒单"而非"报错"，留着还能暴露"幻想态下会被拒多少单"）。
    # 🔴 DEF-20261130-09（2026-11-30）：剥旗标**必须连 `--cost-provenance` 的自述一起改**
    #    —— 只剥 argv 不改自述 ⇒ 引擎一致性校验判「说 Flag 却没旗标」⇒ 显式 `--maint-tiers`
    #    + `--converge>0`（缺省 4）的加密回测**全废 rc=2**。
    _trial_crypto_extra = _strip_flag_pairs_with_provenance(crypto_extra, {"--maint-tiers"})
    #: 单轮模式的锚点块（进产物 `manage.anchor`；两遍版不写这个键 ⇒ 既有 run 的 key 集不变）
    _once_anchor: dict[str, Any] | None = None
    if _manage_once:
        # ---------- 单轮模式：锚点遍改用**真实本金**（DEF-20261023-04 ②）----------
        # ① 准入判据先去前：状态反馈型原语（target_*/reduce）在单轮模式下拿不到收敛证据
        #    ⇒ 花掉任何回测之前就 rc=2（比两遍版更严，不放宽 D1）。
        from .loader import feedback_primitive_calls as _fb_calls0
        try:
            _mo_src = Path(strategy_path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            _mo_src = ""
        manage_once_guard("source", _fb_calls0(_mo_src))
        # ② 锚点遍 = 真实本金 + 只买一遍（**不带** `--capital 1e9 / --size-fraction 1e-4`）。
        #    幻想态的唯一来源就是这两个旗标（引擎的 `--trial` 只是回显标记）；真实本金下
        #    名义额 ~5000 USD/笔，档位表/过滤器/杠杆上限**都可以照常全开**（更接近终跑）。
        #    副产品：锚点持仓的 `entry_price` 是**真实成交价**（幻想态是 1e9 规模下的价格事实，
        #    对止损类 manage 的比对更贴题）。
        _anchor_dir = out_dir / "manage_anchor"
        _run_exe(exe, bars, entries_buy, fill_mode, defer_max,
                 extra + crypto_extra + ["--emit-state", str(_anchor_dir)])
        state_dir = _anchor_dir
        _once_anchor = {"kind": "real_entries_only", "capital": pl.get("capital"),
                        "trial_flags": False, "crypto_flags": True,
                        "dir": str(state_dir)}
    else:
        _run_exe(exe, bars, entries_buy, fill_mode, defer_max,
                 ["--capital", "1000000000", "--size-fraction", "0.0001",
                  "--trial", "--emit-state", str(state_dir)]
                 + trial_extra + _trial_crypto_extra)
        if len(_trial_crypto_extra) != len(crypto_extra):
            keep["trial_stripped_flags"] = ["--maint-tiers"]

    mgr = None
    rounds: list[dict[str, Any]] = []
    cur_state = str(state_dir)
    d: dict[str, Any] = {}
    final_path = str(out_dir / "decisions_final.parquet")
    prev_sig = None
    converged = False
    #: decisions 列审计（DEF-20261026-20）：merge/落盘两段的发现回填到这两个 dict，
    #: 与 `info["cols_audit"]`（信号 SQL 段）一起进 run.json / metrics.json 的 `extra_cols`。
    _audit_m: dict[str, Any] = {}
    _audit_w: dict[str, Any] = {}
    #: **收敛判据的容差**（DEF-20261022-19 推荐 A，2026-10-27）：缺省 0 = 逐位不变
    #: （`_decisions_digest` 原口径，一个比特都不动）；>0 时改判「行数 + 键列逐位 + 数值列
    #: 相对差 ≤ tol」⇒ 连续量型 manage（`reduce(1-tgt/cur)` 之类）终于能判稳。
    #: 只影响**显式传 `--converge-tol` 的 run**；tol 会写进产物（`manage.converge_tol`）。
    _ctol = float(pl.get("converge_tol") or 0.0)
    #: **方案 A（DEF-20261108-04 §7）**：`--keep-hold` ⇒ 两遍产物保留 `action='hold'` 行，
    #: 并把单遍产物有的 `signal`/`step` 一并落盘 + 对齐 `ORDER BY ... , step`，
    #: 使两遍产物与单遍产物的**行集 + 列集 + 行序**一致 ⇒ `sha256` 重新可作等价性判据。
    #: 🔴 **缺省 False = 既有产物逐字节不变**（hold 行照旧被丢、sel/ORDER BY 一个字不动）。
    _keep_hold = bool(pl.get("keep_hold"))
    _prev_final = None
    if _ctol:
        print(f"[info] converge_tol={_ctol:g}：收敛判据改为「行数+键列逐位 + 数值列相对差 ≤ tol」"
              f"（缺省 0 = 逐位不变；本 run 的判据与历史 run **不严格可比**）",
              file=sys.stderr, flush=True)
    #: 本次 run 里 manage **实际调用过**的状态反馈型原语（跨轮并集；判据见 DEF-20261022-11/-12）
    used_primitives: set[str] = set()
    # 管理输入状态（契约 §4 修订）：**首轮用幻想试跑（风控惰性），此后固定为第一轮产物**
    # —— 即"无风控覆盖的真实路径"参考状态。风控决策由它计算后不再随轮次反馈，
    # 决策集按构造确定 → 迭代必然收敛（否则"风控→状态→风控"相互反馈会持续震荡）。
    ref_state: str | None = None
    mgr_intraday_cache: dict = {}            # 分钟 df 跨轮共享（与轮次/持仓无关，2026-09-27 性能优化）
    # 🔴 A 股参考态模式（2026-10-11，manage 契约 v5 配套）：
    #   目标仓位原语（`target_qty/target_value/target_weight`）的差额必须对着**当前轮状态**算，
    #   而缺省"冻结首轮幻想态"会让差额按**幻想持仓**算（实测：目标权重变体只用了 24% 资金 ——
    #   首轮试跑按信号 entries 用现金比例建仓 ⇒ 幻想持仓是 1e9 规模 ⇒ 差额全是"卖" ⇒
    #   真实账户一股也买不进）。与加密 `crypto_anchor` 同构，命名保持一致：
    #     · `"trial"`（**缺省，既有行为逐位不变**）：恒用首轮产物（风控惰性、决策集按构造确定）；
    #     · `"prev"`：此后用**上一轮产物**（参考态随轮次推进、迭代趋向不动点）。
    _st_mode = str(pl.get("manage_state_mode") or "trial")
    # manage 入口：**由表声明**（`DomainSpec.manage_ref`，字符串延迟解析 → 保留既有导入时机）。
    # 2026-10-18（task-3 阶段 2）：原先三处 `if market == "crypto" / elif market == "fut" /
    # else` 内联字面链 ⇒ 现在只分**两族**（锚点式 = 表里声明了 `anchor_pl_keys`；直连式 = A 股/ETF），
    # 且加密/期货两段**同构的锚点逻辑合并**（它们本来就只有"参数键名"与"完整时刻校验"两处差异，
    # 均已进表）。行为由四域逐位对拍钉住（见任务书硬判据）。
    _manage_fn = domain_manage(_rd)
    _anchor_keys = _rd.anchor_pl_keys
    # ---------- P3 可观测告警（2026-10-19）：参考态是不是"真实账户" ----------
    # `target_weight/target_value/target_qty` 的**差额**对着**参考态持仓**算；缺省 `trial`
    # 模式给的是**幻想试跑态**（capital=1e9 / size_fraction=1e-4）⇒ 差额按幻想持仓算，
    # 实测后果：目标权重变体只用了 24% 资金（见上方 `_st_mode` 注释与 manage 契约 v5）。
    # 这里**不改行为**，只把"该策略用了 target_* 但参考态不是 prev"写成产物字段——
    # 静默失效是本项目反复踩的坑，至少要让它可见。
    if _anchor_keys:
        _ref_is_real = _manage_once or any(str(pl.get(_k)) == "prev" for _k in _anchor_keys)
        _ref_mode = ("once(real)" if _manage_once
                     else next((str(pl.get(_k)) for _k in _anchor_keys if pl.get(_k)), "trial"))
    else:
        _ref_is_real = _manage_once or (_rd.manage_state_mode_applies and _st_mode == "prev")
        _ref_mode = "once(real)" if _manage_once else _st_mode
    _ref_warn = None
    try:
        _src_txt = Path(strategy_path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        _src_txt = ""
    if any(_k in _src_txt for _k in ("target_weight", "target_value", "target_qty")) \
            and not _ref_is_real:
        _ref_warn = (
            f"策略使用 target_weight/target_value/target_qty，但 manage 参考态是「{_ref_mode}」"
            "（= 幻想试跑态 capital=1e9 / size_fraction=1e-4）⇒ 目标差额按**幻想持仓**算，"
            "可能静默错（实测：目标权重变体只用 24% 资金）。"
            "核对口径请改用 `manage_state_mode=prev`（A股/ETF）或 `crypto_anchor=prev`（加密）/"
            "`fut_anchor=prev`（期货）后重跑，再与本次读数对照。"
        )
    # ---------- D2（DEF-20261022-12）：目标类原语 + 非真实参考态 ⇒ **fail-closed 拒跑** ----------
    # 修前这里只写 `reference_warning`（产物字段）而**照跑** ⇒ 用户拿到一个 rc=0、指标齐全、
    # 但仓位按**幻想权益/幻想持仓**算出来的读数（实测：同一策略 trial 锚点下资金费只付 57.67，
    # prev 锚点是 6584.74 —— 差 100 倍，肉眼完全看不出）。本项目铁律是"宁可不跑，不给假读数"。
    # 作用域刻意**只限锚点式域**（加密/期货，`anchor_pl_keys` 非空）：
    #   · 锚点式的参考态**权益**直接来自 `--capital 1e9` 的试跑表 ⇒ `ctx.equity_now()` 返回 1e9；
    #   · A 股/ETF 的直连式 `equity_now()` 已按 `capital / 试跑首行权益` 缩放到真实本金
    #     （`managed.py::equity_now`），且既有 run（如 etf_asset_trend 的 converged=false 那批）
    #     依赖现行为 ⇒ 那边**保持 warning**（见下方 `reference_warning`）。
    from .loader import TARGET_PRIMITIVES as _TGT_PRIMS
    from .loader import FEEDBACK_PRIMITIVES as _FB_PRIMS
    from .loader import feedback_primitive_calls as _fb_calls
    _prim_src = _fb_calls(_src_txt)
    _tgt_src = [p for p in _prim_src if p in _TGT_PRIMS]
    _d2_msg = (
        "manage 用了**目标仓位原语** {prims}，但参考态是「{mode}」—— 即**幻想试跑态**"
        "（`--capital 1000000000` / `size_fraction=1e-4`）：`ctx.equity_now()` 返回 1e9 量级的"
        "**假权益**、持仓也是幻想持仓 ⇒ 目标差额按假数据算，而 rc 仍 0（实测：同策略 trial 锚点下"
        "资金费只付 57.67，prev 锚点 6584.74）。请改用**真实参考态**后重跑："
        "`--crypto-anchor prev`（加密；期货域把该键作为次优先的锚点声明，同样认）；"
        "或把仓位改在 `signals()` 里用 weight/frac 表达（纯信号策略不依赖参考态）。"
        "（fail-closed：宁可拒跑，也不给一个'看起来正常但仓位是错的'的读数）")
    if _anchor_keys and _tgt_src and _ref_mode != "prev":
        raise BadArgs(_d2_msg.format(prims=_tgt_src, mode=_ref_mode))

    for i in range(converge):
        state_in = (cur_state if (_rd.manage_state_mode_applies and _st_mode == "prev")
                    else (ref_state if ref_state is not None else cur_state))
        if _anchor_keys:
            # ---- 锚点式（加密 / 期货）：单开的状态读取与 ctx ----
            # 🔴 **持仓锚点恒用首轮幻想态 `state_dir`，权益用当前轮 `state_in`**
            # （2026-10-03 修的结构性缺陷，与 A 股 `run_manage(..., anchors_dir=state_dir)`
            # 同构）：原先两者都用随轮次变化的 `state_in` ⇒ 第 2 轮起 manage 看到的持仓
            # 是"上一轮决策已平掉的" ⇒ 对已平标的**不再发出场决策**，而终跑里它们又被买入
            # ⇒ 孤儿仓位永不平仓（实测 BEAMXUSDT −86% 持有 696 天、最大回撤 69.6%）。
            #
            # ⚠️ **但"恒用幻想态"本身在细粒度上有代价**（2026-10-03 5m 轮实测）：
            # 首轮试跑**只喂买入**⇒ 幻想态仓位**永不主动平仓**，实测 5m 下 BTC 持有 **28 天**、
            # ETH 3 天，而真实态只持有 **1 小时** ⇒ manage 的出场判断退化成"接手即平掉"
            # （改止损阈值 0.45%→2% 后决策**逐位相同**，因为接手时大多已亏 >2%）。
            # ⇒ 开关在**表**里声明（加密 `crypto_anchor`；期货两个键都认，顺序即优先级）：
            #   - `"trial"`（**缺省，既有行为**）：恒用首轮幻想态 —— 决策集按构造确定、
            #     必然收敛；A 股与既有 run 行为逐位不变。
            #   - `"prev"`：第 1 轮用幻想态，此后用**上一轮真实态** ⇒ 迭代趋向不动点
            #     （参考态 ≈ 终态），出场判断基于真实持仓；孤儿仓位的出场单由
            #     **`reduce_only` 拒单**守门（不会误开仓），收敛性由 `stable` 判定可观测。
            _anchor_mode = "trial"
            for _ak in _anchor_keys:
                if pl.get(_ak):
                    _anchor_mode = str(pl[_ak])
                    break
            _anchor = str(state_dir) if (i == 0 or _anchor_mode != "prev") else cur_state
            mgr = _manage_fn(strat, _anchor, bars_path=bars, equity_state_dir=state_in)
            if _rd.require_full_time:
                # 🔴 **决策时刻必须是完整时刻**（`YYYY-MM-DD HH:MM:SS`）：期货的收市时刻随品种与
                # 日/夜盘变化（15:00 / 23:00 / 次日 02:30…）⇒ **没有固定 offset** 能把"交易日"
                # 变成可执行时刻，`merge` 的 `day_offset_s` 那套在期货上必错。`ctx` 一律给完整
                # 时刻；这里对纯日期决策 **fail-closed**，绝不让它被静默挪到某个错误的时刻。
                # 判据来自表字段（`DomainSpec.require_full_time`）。
                _bad_t = [t for t in mgr.decisions["time"].astype(str) if " " not in t]
                if _bad_t:
                    raise BadArgs(
                        f"{_rd.key} manage 的决策时刻必须是完整时刻（含时钟），实测有 {len(_bad_t)} 条是"
                        f"纯日期/异常值，例：{_bad_t[:3]}。期货收市时刻随品种与日/夜盘变化 ⇒ "
                        f"没有固定 offset 可用；请用 ctx 的方法（它自动带**该交易日末根 bar 时刻**）")
        else:
            # ---- 直连式（A 股 / ETF）：manage 直接看**真实账户状态** ----
            # 真实本金（2026-10-11）：manage 的 target_weight 需要**真实权益分母**；
            # 缺省 = 引擎缺省 capital 1e6（与 `_eff_params` 的口径一致）。
            _capital = float(pl["capital"]) if pl.get("capital") is not None else 1_000_000.0
            mgr = _manage_fn(strat, state_in, bars_path=bars, anchors_dir=str(state_dir),
                             capital=_capital,
                             bars_intraday_path=bars_intraday,
                             intraday_cache=mgr_intraday_cache,
                             ind_path=pl.get("ind"))
        # ---- 运行期兜底（DEF-20261022-11/-12）：静态扫描看不见**别名/动态**调用 ----
        # 每轮把 manage 实际调用的原语并进 `used_primitives`；若暴露出"目标类原语 + 非真实
        # 参考态"，在这里再 fail-closed 一次（此时还没有任何真实回测读数落盘）。
        used_primitives |= set(getattr(mgr, "primitives", ()) or ())
        _tgt_run = sorted(used_primitives & set(_TGT_PRIMS))
        # 单轮模式的运行期兜底（DEF-20261023-04 ②）：**先于** D2 判，因为 D2 的文案说的是
        # "幻想参考态"，而单轮模式的参考态是真实本金 —— 撞上别名/动态调用时给对的指路。
        if _manage_once and (used_primitives & set(_FB_PRIMS)):
            manage_once_guard("runtime", sorted(used_primitives & set(_FB_PRIMS)))
        if _anchor_keys and _tgt_run and _ref_mode != "prev":
            raise BadArgs(_d2_msg.format(prims=_tgt_run, mode=_ref_mode))
        final = merge(entries_df, mgr, day_offset_s=_day_off_s, out_diag=_audit_m,
                      keep_hold=_keep_hold)
        # 拒单键的 time 变换必须与 merge 同源（2026-10-01 修复，见 _mgr_time_keys 注释；
        # 2026-10-02 交付评估 B5：`_day_off_s` 也一并同源，否则加密侧剪枝静默归零）
        _is_ts = entries_have_clock(entries_df)
        # `more_first` = "还会有下一轮" ⇒ 才需要 `--emit-state` 与 `--trial`。
        # 单轮模式**恒无下一轮** ⇒ 终跑轮不再被标 `--trial`、也不再白写一份 state
        # （产物 `manage.state_dir` 指向真实本金的锚点目录）。
        more_first = (i == 0 or (i + 1 < converge)) and not _manage_once
        nxt_state = str(out_dir / f"manage_state_r{i + 1}")
        run_extra = extra + (["--trial", "--emit-state", nxt_state] if more_first else [])
        write_decisions(final, bars, final_path, t_ty=t_ty, out_diag=_audit_w,
                            keep_hold=_keep_hold)
        # 策略层 fail-closed（2026-11-02 老板裁决）：加密域多列定仓 ⇒ 报错（引擎接受面不动）
        check_sizing_columns(final_path, _rd.single_sizing_column)
        d = _run_exe(exe, bars, final_path, fill_mode, defer_max, run_extra + crypto_extra)
        # 剪枝：被拒的 manage 决策（未成交锚点/已被风控先行卖出）是空操作 → 删除后重跑
        keys = _rejected_manage_keys(d, mgr.decisions, t_ty, _is_ts, _day_off_s,
                                     _rd.reject_code_key)
        if keys:
            # 🔴 2026-10-05：**从 manage 侧剪**（原实现从合并后的 final 按键删行 ⇒ 同刻同标的
            # 同 action 的信号腿被一起删；实测该轮 39 个 sig:open / 102 个 sig:close 从未执行）
            _n_sig0 = _n_sig_rows(final)
            mgr = _prune_mgr_decisions(mgr, keys, t_ty, _is_ts, _day_off_s)
            final = merge(entries_df, mgr, day_offset_s=_day_off_s, out_diag=_audit_m,
                      keep_hold=_keep_hold)
            if _n_sig_rows(final) != _n_sig0:   # fail-closed：剪枝不得动信号腿
                raise BadArgs(f"manage 剪枝误删信号腿：{_n_sig0} → {_n_sig_rows(final)}")
            write_decisions(final, bars, final_path, t_ty=t_ty, out_diag=_audit_w,
                            keep_hold=_keep_hold)
            d = _run_exe(exe, bars, final_path, fill_mode, defer_max, run_extra + crypto_extra)
        sig = _decisions_digest(final)
        # 收敛判据（DEF-20261022-19）：tol=0（缺省）= 原样逐位比较；>0 才走容差比较。
        stable = (_decisions_close(_prev_final, final, _ctol) if _ctol > 0.0
                  else sig == prev_sig)
        mr = _count_manage_rejects(d, mgr.decisions, t_ty, _is_ts, _day_off_s,
                                   _rd.reject_code_key)
        _rnd = {"round": i + 1, "manage_rejects": mr, "pruned": len(keys),
                "stable": bool(stable)}
        if _ctol > 0.0:
            _rnd["converge_tol"] = _ctol
        rounds.append(_rnd)
        prev_sig = sig
        _prev_final = final
        if ref_state is None and more_first and _st_mode != "prev":
            ref_state = nxt_state          # 第一轮产物 = 参考状态（无风控覆盖的真实路径）
            # ⚠️ `prev` 模式下**不冻结**参考态：state_in 随轮次推进（见循环开头）
        more = (i + 1 < converge) and not stable
        if stable and mr == 0:
            converged = True
            break
        # 2026-10-01 全项目 review #41：只在**真的发出了** --emit-state 时才推进 cur_state，
        # 否则末轮（more_first=false → 没传 --emit-state）会把 state_dir 指向一个
        # **从未创建**的目录（未收敛的 run 按图索骥找不到证据）。
        if more_first:
            cur_state = nxt_state

    mr = rounds[-1]["manage_rejects"]
    # 🔴 2026-10-21 审查 **B6**：跑满上限仍未收敛时**必须出声**。
    #    修前：`converged=False` 只体现在产物字段里（`reports.py` 的人读视图会印 ✅/❌），
    #    但 **stderr 一句没有、rc 仍 0** ⇒ 脚本/CI 驱动时完全看不见"决策集与账户不一致"。
    #    这里补两件事：① stderr 告警；② 把**未收敛的原因**二分开（打满上限 / 稳定但拒单未清零）
    #    —— 两者处置完全不同，混成一句"未收敛"等于没说。
    #    ⚠️ rc 不动（既有绿 run 不得因为这条变红：那是口径变更，须老板拍板）。
    if not converged and _manage_once:
        # 单轮模式：`converged=False` 是**构造性**的（没有第 2 轮可比），不是"跑满了还没稳定"
        # ⇒ 不出"未收敛"告警（那会把每次单轮 run 都说成可疑），但**也不谎报 True**：
        # 产物里 `manage.mode="once"` + 这条 note 一起说明"本次没有收敛证据"。
        # ⚠️ 这不是放宽 D1：单轮模式的准入判据（`manage_once_guard`）在**花掉第一遍回测之前**
        #    就把状态反馈型原语拒了，触发 D1 的那类 manage 根本进不来。
        res_converge_note = ("manage_once（单轮模式）：按设计不做收敛迭代 ⇒ "
                             "`converged` 恒 false，本次**没有**收敛证据；"
                             "止损/止盈类纯减仓 manage 不依赖收敛（准入已拒状态反馈型原语）")
        print(f"[info] manage 单轮模式：跑了 1 轮（无收敛迭代）—— 产物 `manage.mode=once`；"
              f"与两遍版的决策差异请用 decisions_final.parquet 对比", file=sys.stderr)
    elif not converged:
        _last = rounds[-1] if rounds else {}
        _why = ("达上限仍未稳定（相邻两轮决策集不同）"
                if not _last.get("stable")
                else f"决策集已稳定但 manage 拒单未清零（{_last.get('manage_rejects')} 条）")
        print(f"[warn] manage 两遍管線**未收敛**：跑了 {len(rounds)}/{converge} 轮，原因={_why}"
              f" —— 决策集与账户状态可能不一致，结论请按 `manage.converged=false` 判读",
              file=sys.stderr)
        res_converge_note = _why
        # ---------- D1（DEF-20261022-11）：不收敛 + 状态反馈型 manage ⇒ fail-closed ----------
        # 为什么不能只告警：`converged=false` 只是产物里的一个布尔，脚本/CI 驱动时 rc 仍是 0，
        # 而**指标全部照出**（实测 btc_ts_momentum2 策略 prev 锚点：4/4 轮不收敛、pruned
        # 146→158→8→70 反复震荡，读数却照出 MDD/夏普）。
        # 判据作用域（刻意收窄，不改既有绿 run）：**锚点式域**（加密/期货）且 manage **实际用过**
        # 状态反馈型原语（目标类 / `reduce` / `equity_now`）。A 股/ETF 的直连式 manage 保持原行为
        # （stderr 告警 + 产物字段）—— 那边既有 run（etf_asset_trend 等 converged=false）依赖现语义，
        # 改它属口径变更，须老板拍板（见缺陷单 DEF-20261022-11「未修部分」）。
        _fb_used = sorted(used_primitives & set(_FB_PRIMS))
        if _anchor_keys and _fb_used:
            raise BadArgs(
                f"manage 两遍管線**未收敛**，而该策略的 manage 用了**状态反馈型原语** {_fb_used}"
                f" ⇒ 决策集与账户状态不一致，本次读数**不可用**（fail-closed，不出结论）。"
                f"实测：{len(rounds)}/{converge} 轮，末轮 stable={_last.get('stable')}、"
                f"pruned={_last.get('pruned')}、manage_rejects={_last.get('manage_rejects')}；"
                f"原因={_why}；中间产物在 {out_dir}（无 run.json，`runs list` 不会登记）。"
                f"可执行的改法（按代价从低到高）："
                f"① 把这些原语从 manage 挪到 `signals()`，用 weight/frac 表达目标仓位"
                f"（纯信号策略按构造收敛，同窗口实测 2 轮 converged=true）；"
                f"② 去掉决策量里的**连续量**（如 `reduce(1 - tgt/cur)` 的比例）：改离散档位"
                f"（清仓/半仓）+ 拉宽容差带 —— 连续量随参考态每轮微变，"
                f"「相邻两轮决策集逐位相等」这条不动点条件基本不可能成立；"
                f"③ 调大 `--converge`（治标，不保证收敛）。"
                f"⚠️ 退回缺省 trial 锚点不是出路：目标类原语在幻想权益下会被 "
                f"DEF-20261022-12 直接拒跑。")
    else:
        res_converge_note = None
    # ---------- DEF-20261026-13 A（2026-10-26）：manage 段偏慢 ⇒ 出声（不改行为）----------
    # 位置在收敛循环**之后**：`mgr` 是**末轮**的 manage 结果，`manage.seconds` 记的也是它 ⇒
    # 告警说的数与该 run 产物里的数是**同一个**（免得读完告警还要换算）。
    _slow_warn = _manage_slow_warn(mgr.events, mgr.seconds)
    # ---------- 返回 interface（DEF-20261026-10）----------
    # 共同键由 `_build_result` **一处**产出（单遍路径同一函数）；两遍路径只把自己的
    # **路径专属块**（`entries` / `manage`）放进 `extra`。
    # 🔴 修复前这里是第二份手写字典（17 键 vs 单遍 18 键）⇒ `corporate_actions`（除权除息
    #    会计账）**只在单遍侧存在**，所有 manage 型 run 静默缺这一段，且没有判据会红。
    #    同一形态历史上已踩三次（`crypto` 块 / `fut` 块 / 拒单明细）—— 现在结构上不会再分裂。
    _manage_block = {
        "events": mgr.events,
        "decisions": int(len(mgr.decisions)),
        "blocks": len(mgr.blocks),
        "scales": len(mgr.scales),
        "rounds": len(rounds),
        "rounds_detail": rounds,
        "converged": converged,
        # B6：未收敛的**原因**（打满上限 / 稳定但拒单未清零）；收敛时为 None
        "converge_note": res_converge_note,
        "manage_rejects": mr,
        "state_dir": cur_state,
        "seconds": round(mgr.seconds, 3),
        # DEF-20261026-13 A（2026-10-26）：manage 段偏慢/事件轴过大 ⇒ 非空 + stderr 一行
        # WARN。**只出声不改行为**（rc 与全部决策/绩效逐位不变）；阈值的依据见模块常量
        # `_MANAGE_SLOW_EVENTS` / `_MANAGE_SLOW_SECS`。
        "slow_warn": _slow_warn,
        # P3（2026-10-19）：参考态是不是真实账户 + 目标仓位原语的静默风险告警
        "reference_state": "real" if _ref_is_real else _ref_mode,
        "reference_warning": _ref_warn,
        #: 本 run 里 manage **实际调用过**的状态反馈型原语（DEF-20261022-11/-12 的判据来源）：
        #: 事后判读"这条读数有没有被参考态/收敛性污染"时先看它是否为空。
        "primitives_used": sorted(used_primitives),
    }
    if _ctol > 0.0:
        # DEF-20261022-19（推荐 A）：**只有显式传了容差才写这个键** ⇒ 缺省 run 的
        # metrics.json key 集与改动前完全一致（既有 run 重放可逐字节对拍）。
        _manage_block["converge_tol"] = _ctol
    if _manage_once:
        # DEF-20261023-04 ②：单轮模式的**口径留痕**（只在启用时写，两遍版 key 集不变）。
        # `mode=once` 是判读"这条读数能不能当结论"的第一眼依据；`anchor` 说明参考态来源
        # （真实本金 / 只买一遍），`converge_skipped` 说明没跑第 2 轮。
        _manage_block["mode"] = "once"
        _manage_block["anchor"] = dict(_once_anchor or {})
        _manage_block["converge_skipped"] = True
    # 🔴 **守卫 B（决策后兜底，DEF-20261024-08 · 2026-10-27 实测）**：
    # 静态扫描只能证明"列名出现过"，证不了"条件写对了"（`OR in_universe` / `NOT in_universe` /
    # 只对某个子查询生效 都骗得过守卫 A）。这里用**真正交给引擎的那份决策**做兜底：
    # 开仓腿必须落在**当日成员**内，否则报错点名（平仓腿放行 —— 标的掉出池仍须能平）。
    # 只对滚动池生效（`_roll_res` 非空）；A 股池 / A 股既有 run 一个字节都不受影响。
    _check_roll_opens(final_path, start, end)
    res = _build_result(
        keep=keep, bars_intraday=bars_intraday, decisions=final_path,
        decision_rows=info["rows"], signals=signals_info,
        signal_seconds=info["seconds"], bars_source=bars_src_meta, d=d,
        fill_mode=fill_mode, defer_max=defer_max, sell_fill=_sell_fill,
        defaults_applied=_defaults_applied, rounds=len(rounds),
        extra={"entries": entries, "manage": _manage_block})
    _attach_inputs(res)              # DEF-20261022-08：必须在落盘**之前**（要进 metrics.json）
    _emit_report(res, strat=strat, strategy_path=strategy_path, bars=bars, out_dir=out_dir,
                 pl=pl, start=start, end=end, fill_mode=fill_mode)
    res["inputs_pruned"] = _prune_run_inputs(str(out_dir), pl, res.get("run_dir"))
    # DEF-20261026-20：三段（信号 SQL / 两遍合并 / 落盘前）的列审计合一进产物。
    # 信号段的审计由 `run_to_parquet` 回传（`info["cols_audit"]`），另两段由 `_audit_m/_audit_w`。
    res.update(_patch_extra_cols(res.get("run_dir"), info.get("cols_audit"),
                                 _audit_m, _audit_w))
    return res
