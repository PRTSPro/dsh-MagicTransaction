# -*- coding: utf-8 -*-
r"""策略层契约校验器（P0 · 2026-10-19）。

职责：校验三份跨层凭证 —— `OrderIntent` / `Fill` / `AccountSnapshot`。
契约声明是**数据**（`schemas.json`），本文件是**逻辑**；两者必须同源，
所以 `--self-test` 每条负例都同时证明"schema 声明了"与"校验器抓得住"。

为什么 P0 先做校验器而不是先改引擎：
  P1（decisions → OrderIntent 等价映射）要拿**全量在役 run 逐位对拍**当锚点；
  没有校验器，就无法证明"映射前后是同一批订单"，逐位对拍也就没有判据。

设计约束（来自 `.agents/docs/投资系统总纲.md` §1 与评估报告 §4.5）：
  · **fail-closed**：任何"判不了"的字段一律报错，不按默认值糊过去；
  · **不合并三域**：`domain` 决定字段语义（A股 frac=现金比例 / 加密=保证金比例 /
    期货=可用资金比例），校验器只查"该域必须成立的不变量"，不替引擎解释语义；
  · **零副作用**：只读文件、不连任何库、不写盘。

退出码：0 通过 / 1 校验失败 / 2 用法错 / 3 内部错。
用法：
    python 契约校验.py --self-test
    python 契约校验.py --kind order_intent --json-file 某文件.json
    python 契约校验.py --kind fill --json-lines 某文件.jsonl
    python 契约校验.py --kind account_snapshot --json-file x.json --json
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path
from typing import Any

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001 —— 非 tty / 已重定向时无此属性，忽略
        pass

HERE = Path(__file__).resolve().parent
SCHEMAS_PATH = HERE / "schemas.json"

KINDS = ("order_intent", "fill", "account_snapshot")
DOMAINS = ("ashare", "etf", "crypto", "fut")
DIRECTIONAL_DOMAINS = ("crypto", "fut")   # 目标方向协议域
EDGE_DOMAINS = ("ashare", "etf")          # 买卖边沿域

# ────────────── decisions 决策列白名单（DEF-20261026-20，2026-10-26）──────────────
# 🔴 起因：策略可以在 `signals(ctx)` 的 SQL 里多输出一列（实测
#   `apps/strategy/examples/crypto/boll/crypto_boll_ub_4h.py` 的 `{sl} AS stop_loss`），
#   而 **全链路无人读它**（Rust 三引擎 grep 全 0、runner/pipeline 无处理）⇒
#   "我设了 15% 止损" 实际不存在，**不报错、不告警、产物里还留着该字段**。
#   决定性证据（出单时实测）：`sl=0.15 / 0.01 / 0.0` 三次回测**逐位相同**。
#   根因不在某一行代码，在**决策列没有白名单** ⇒ "写错列名"与"写对列名"运行时不可区分。
#
# 白名单口径 = **契约文档声明的列集合**，不是"引擎恰好读的那些"：
#   `ts_code` 标的 · `time` 决策时刻 · `action` 买/卖 · `qty` 数量 · `prio` 同刻排序 ·
#   `frac` 现金/保证金比例 · `weight` 目标权重 · `leverage` 杠杆 · `close_frac` 平仓比例 ·
#   `reduce_only` 只减仓 · `note` 备注（`sig:open` 等）· `signal` 信号原值 · `step` 网格步长 ·
#   `leg` 腿标签（契约 v8，2026-11-08 / DEF-20261108-03，仅加密消费）
# 实测依据（2026-10-26 全仓 5,857 份 `decisions_final.parquet` 的列集合 UNION）：
#   **13 列全覆盖 + 仅 11 份带 `c0NN_*` 诊断列**（`c000_hold_days` / `c001_top_n` …）。
#   ⇒ `c<三位数字>_*` 是既有的人工诊断列家族，**登记放行但计数可见**（见 `DIAG_COL_RE`），
#     其余未声明列一律判错。这样 `stop_loss` 必红，而历史诊断列不误伤。
#   ⚠️ 2026-11-08 追加第 14 列 `leg`：**只许加列**（契约冻结清单 §1）—— 存量决策文件
#     全都没有该列 ⇒ 对它们的校验结论逐字不变；`stop_loss` 这类"引擎不读的伪风控列"
#     仍必红（本条只放行一个**引擎真的消费**的新契约列，不是放宽白名单口径）。
#   ⚠️ 2026-11-10 追加第 15/16 列 `stop_px` / `tp_px`（加密域重构 W3 的 B5，老板拍板 A）：
#     价格触发型出场价位，**只有加密引擎消费**且必须配 `--bar-path h_first|l_first`；
#     带列但 `--bar-path off` ⇒ 引擎 `bad_args`（不许装饰列）。存量决策文件都没有这两列
#     ⇒ 校验结论逐字不变。⚠️ 它们**不是** `stop_loss` 的翻版：`stop_loss` 是"写进 SQL
#     却无人读"，这两个是"引擎按腿内价位真的改成交价"（判据 `bar_path_*`）。
#     🔴 元组里**只许放字符串字面量**：Rust 侧
#     `input::tests::decision_allowlist_matches_python_contract` 按逗号切分本元组逐项对拍，
#     "不以逗号结尾的行内注释"会把紧随其后的元素一起吞掉（本次就踩过：`"leg"` 被吃掉）。
#   ⚠️ 2026-11-25 追加第 17~20 列 `order_type` / `limit_px` / `trigger_px` / `tif`（契约 v10）：
#     **订单类型与成交价建模**（限价单 / 条件单，对齐币安 USDⓈ-M 口径），只有加密引擎消费，
#     且**由引擎真的改成交价与费率类**（maker/taker）—— 不是装饰列；缺列/NULL 全落回市价单，
#     存量决策文件逐位不变（判据 `order_columns_absent_keeps_behavior_identical`）。
#     带 `limit_px`/`trigger_px`/`tif` 却不带 `order_type` ⇒ 引擎 `bad_args`（拒绝猜类型）。
DECISION_COLUMNS: tuple[str, ...] = (
    "ts_code", "time", "action", "qty", "prio", "frac", "weight", "leverage",
    "close_frac", "reduce_only", "note", "signal", "step",
    "leg",
    "stop_px", "tp_px",
    "order_type", "limit_px", "trigger_px", "tif",
)
#: 诊断列家族（策略自用的中间量，引擎不读、也**不得**冒充风控字段）
DIAG_COL_RE = re.compile(r"^c\d{3}_")


def check_decision_columns(cols, allow_extra=()) -> tuple[list[str], list[str]]:
    """decisions 列集合校验 → `(errors, notes)`。**纯函数**（自检直接喂列名）。

    - 未声明列且不在 `allow_extra` 里 ⇒ `errors` 点名（**这正是 `stop_loss` 变红的地方**）；
    - `c<三位数字>_*` ⇒ 放行，但计入 `notes`（诊断列不是契约列，读产物的人要知道）；
    - `allow_extra` = 逃生门（显式白名单）。⚠️ 用它**必须在调用侧留痕**（写进 run.json），
      否则等于把"静默失效"换成"静默放行"。
    """
    errors: list[str] = []
    notes: list[str] = []
    known = set(DECISION_COLUMNS)
    allow = {str(c) for c in allow_extra}
    diag: list[str] = []
    missing = [c for c in ("ts_code", "time", "action") if c not in set(map(str, cols))]
    if missing:
        errors.append(f"decisions 缺必需列：{missing}（没有它引擎读不到决策）")
    for c in map(str, cols):
        if c in known or c in allow:
            continue
        if DIAG_COL_RE.match(c):
            diag.append(c)
            continue
        errors.append(
            f"decisions 列 `{c}` **不是契约列**（引擎不读它，写了等于失效）"
            f" ⇒ 契约列 = {list(DECISION_COLUMNS)}；"
            f"若确为策略诊断列请用 `c<三位数字>_` 前缀或显式 --allow-extra-cols")
    if diag:
        notes.append(f"诊断列 {len(diag)} 个（引擎不读，仅供人看）：{diag[:6]}"
                     + (" …" if len(diag) > 6 else ""))
    return errors, notes



# ---------------------------------------------------------------- schema 装载
def load_schemas(path: str | Path | None = None) -> dict[str, Any]:
    p = Path(path) if path else SCHEMAS_PATH
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError as e:
        raise SystemExit(f"bad_args: 找不到契约声明 {p}") from e
    except json.JSONDecodeError as e:
        raise SystemExit(f"bad_args: 契约声明不是合法 JSON {p}: {e}") from e
    missing = [k for k in KINDS if k not in raw]
    if missing:
        raise SystemExit(f"bad_args: 契约声明缺少 {missing}（正本 {p}）")
    return raw


# ------------------------------------------------------- 迷你 JSON Schema 子集
def _type_ok(v: Any, t: str) -> bool:
    """JSON Schema 基础类型判定（严格：bool 不算 integer，NaN/Inf 不算 number）。"""
    if t == "null":
        return v is None
    if t == "boolean":
        return isinstance(v, bool)
    if t == "integer":
        return isinstance(v, int) and not isinstance(v, bool)
    if t == "number":
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return False
        return math.isfinite(float(v))
    if t == "string":
        return isinstance(v, str)
    if t == "array":
        return isinstance(v, list)
    if t == "object":
        return isinstance(v, dict)
    raise ValueError(f"schema 里的未知类型 {t!r}")


def _match_type(v: Any, spec: Any) -> bool:
    types = spec if isinstance(spec, list) else [spec]
    return any(_type_ok(v, t) for t in types)


def _walk(node: Any, schema: dict[str, Any], path: str, errs: list[str]) -> None:
    """递归校验一个节点（只实现本仓用到的子集：type/const/enum/required/
    additionalProperties/minLength/minimum/items/properties）。"""
    if "type" in schema and not _match_type(node, schema["type"]):
        errs.append(f"{path}: 类型应为 {schema['type']}，实际 {type(node).__name__}={node!r}")
        return  # 类型错就不再往下查（避免连锁噪声）
    if "const" in schema and node != schema["const"]:
        errs.append(f"{path}: 必须等于 {schema['const']!r}，实际 {node!r}")
    if "enum" in schema and node not in schema["enum"]:
        errs.append(f"{path}: 取值必须是 {schema['enum']} 之一，实际 {node!r}")
    if isinstance(node, str) and "minLength" in schema and len(node) < schema["minLength"]:
        errs.append(f"{path}: 长度不得小于 {schema['minLength']}，实际 {len(node)}")
    if isinstance(node, (int, float)) and not isinstance(node, bool) and "minimum" in schema:
        if node < schema["minimum"]:
            errs.append(f"{path}: 不得小于 {schema['minimum']}，实际 {node}")
    if isinstance(node, dict):
        for key in schema.get("required", []):
            if key not in node:
                errs.append(f"{path}: 缺少必填字段 {key!r}")
        props = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            for key in node:
                if key not in props:
                    errs.append(f"{path}: 出现未声明字段 {key!r}（additionalProperties=false）")
        for key, sub in props.items():
            if key in node:
                _walk(node[key], sub, f"{path}.{key}", errs)
    if isinstance(node, list) and "items" in schema:
        for i, item in enumerate(node):
            _walk(item, schema["items"], f"{path}[{i}]", errs)


# ------------------------------------------------------------- 业务不变量
def _nonempty(*vals: Any) -> int:
    return sum(1 for v in vals if v is not None)


def _rules_order_intent(o: dict[str, Any], errs: list[str]) -> None:
    dom, intent = o.get("domain"), o.get("intent")
    # ① 数量表达：qty / notional / frac **可以**三者全空 ——
    #    🔴 2026-10-19 由 P1 全量对拍证伪并修正：原规则要求"至少给一个"，但真实决策里
    #    A 股卖出普遍不给数量（= 卖出全部可卖，`engine.rs` 的既有语义），
    #    A 股买入不给数量 = 按 `cfg.size_fraction`（`engine.rs:408`），
    #    加密/期货不给 = 用域缺省。三者全空 = **引擎缺省 sizing**，是合法订单，不是错误。
    #    （这条当初是我凭直觉定的，2245 个在役 run 的 P1 对拍把它证伪了。）
    qty, frac = o.get("qty"), o.get("frac")
    if qty is not None and not (isinstance(qty, (int, float)) and qty >= 0):
        # `qty=0` 在真实决策里存在（`macd_csi1000` 等 3 个在役 run 实测）：它是"空订单"，
        # 引擎会按 `qty 非法（须为正整数）` 记进 rejects（`engine.rs:371-380`），
        # 但**决策文件里有它是合法事实** ⇒ 契约允许 0，只拒负数。
        errs.append(f"order_intent.qty: 必须 >= 0，实际 {qty!r}")
    if frac is not None:
        # frac=0 是**合法且有意义**的：加密域契约 v5（2026-10-16）里 `frac=0` = **显式不开仓**
        #（不成交、不进 rejects，但计进 `stats.frac_zero_n`）。值域因此是 [0,1] 而不是 (0,1]。
        # ⚠️ A 股引擎会对 frac=0 报"frac 非法"拒单 —— 那是**引擎侧**的域规则，不是契约规则，
        #    契约只查值域合法性（域差异由 `domain` 字段决定，不在这里替引擎判）。
        if not (isinstance(frac, (int, float)) and 0.0 <= float(frac) <= 1.0):
            errs.append(f"order_intent.frac: 必须落在 [0,1]，实际 {frac!r}")
    # ①b 目标权重（契约 v6 / P4）：给了就必须落在 [0,1]
    #     （引擎按「权益×weight − 已有市值」补买；0 = 目标空仓，不买）
    w = o.get("weight")
    if w is not None and not (isinstance(w, (int, float)) and 0.0 <= float(w) <= 1.0):
        errs.append(f"order_intent.weight: 必须落在 [0,1]，实际 {w!r}")
    # ①c **值域守门**（2026-10-21 审查 D5 修复）。修前 schemas.json 对这些字段只有
    #     `type: number`、没有任何界 ⇒ 实测 9 条荒谬负例里 8 条全部通过
    #     （`qty=1.5` / `notional=-999999` / `equity=-100` / `cash=1e18+equity=0` …）
    #     ⇒ 校验器成了摆设（"能红"的判据退化成恒绿）。
    #     口径：只判**语义上不可能**的值，不替引擎判域规则（域差异仍在下面 ②/④ 与引擎）。
    if dom in EDGE_DOMAINS and qty is not None:
        # A股/ETF 的 qty = 整手股数；引擎按 i64 读取（`input.rs`），小数会被**静默截断**
        if not float(qty).is_integer():
            errs.append(f"order_intent.qty: {dom} 必须是整数股（引擎按 i64 读取会静默截断），实际 {qty!r}")
    nt = o.get("notional")
    if nt is not None and not (isinstance(nt, (int, float)) and float(nt) > 0):
        # notional = 目标金额；方向由 side 表达，**负数是不可能的**（修前该字段从不被读）
        errs.append(f"order_intent.notional: 给了就必须 > 0（方向由 side 表达），实际 {nt!r}")
    # ② 域语义：A股/ETF 是买卖边沿，加密/期货是目标方向（见 input.rs / engine_crypto.rs:19-31）
    if dom in EDGE_DOMAINS and intent != "edge":
        errs.append(f"order_intent.intent: domain={dom} 只支持 intent='edge'，实际 {intent!r}")
    if dom in DIRECTIONAL_DOMAINS and intent != "target":
        errs.append(f"order_intent.intent: domain={dom} 只支持 intent='target'，实际 {intent!r}")
    # ③ reduce_only 是出场/风控语义，不能出现在入场
    if o.get("reduce_only") is True and o.get("phase") == "entry":
        errs.append("order_intent: reduce_only=true 与 phase='entry' 矛盾（只减仓不可能是入场）")
    # ④ 期货域没有 prio（engine_fut.rs 的 FutDecision 无该字段）
    if dom == "fut" and o.get("prio") is not None:
        errs.append("order_intent.prio: 期货域无排序字段（FutDecision 不含 prio），必须为 null")


def _rules_fill(f: dict[str, Any], errs: list[str]) -> None:
    st = f.get("status")
    if st == "filled":
        for k in ("qty", "price"):
            v = f.get(k)
            if not (isinstance(v, (int, float)) and v > 0):
                errs.append(f"fill.{k}: status='filled' 时必须 > 0，实际 {v!r}")
        if not f.get("fill_ts"):
            errs.append("fill.fill_ts: status='filled' 时必须给成交时刻")
        # 值域守门（2026-10-21 审查 D5）：成交金额恒 > 0（方向由 side 表达），费用恒 ≥ 0
        g = f.get("gross")
        if g is not None and not (isinstance(g, (int, float)) and float(g) > 0):
            errs.append(f"fill.gross: status='filled' 时必须 > 0（方向由 side 表达），实际 {g!r}")
        fe = f.get("fee")
        if fe is not None and not (isinstance(fe, (int, float)) and float(fe) >= 0):
            errs.append(f"fill.fee: 必须 >= 0（费用是成本，不是收入），实际 {fe!r}")
    elif st == "rejected":
        if not f.get("reject_reason"):
            errs.append("fill.reject_reason: status='rejected' 时必须给拒单原因（否则无法复盘）")
    elif st == "deferred":
        d = f.get("defers")
        if not (isinstance(d, int) and d >= 1):
            errs.append(f"fill.defers: status='deferred' 时必须 >=1，实际 {d!r}")


def _rules_account_snapshot(s: dict[str, Any], errs: list[str]) -> None:
    dom = s.get("domain")
    pos = s.get("positions")
    if not isinstance(pos, list):
        return  # 类型错已在 schema 层报过
    # 值域守门（2026-10-21 审查 D5）：A股/ETF 无透支、无负权益；持仓股数为整数
    # （修前这些字段只有 `type: number`，实测 `equity=-100` / `qty=1.5` 全部通过）
    cash, eq = s.get("cash"), s.get("equity")
    if dom in EDGE_DOMAINS:
        if isinstance(cash, (int, float)) and float(cash) < 0:
            errs.append(f"account_snapshot.cash: {dom} 无透支，禁止负数 {cash}")
        if isinstance(eq, (int, float)) and float(eq) < 0:
            errs.append(f"account_snapshot.equity: {dom} 无负权益，禁止负数 {eq}")
        # 空仓恒等式：没有持仓时权益必须等于现金（修前 `cash=1e18 + equity=0` 能过）
        if not pos and isinstance(cash, (int, float)) and isinstance(eq, (int, float)):
            tol = max(1.0, abs(float(cash))) * 1e-9
            if abs(float(eq) - float(cash)) > tol:
                errs.append(
                    f"account_snapshot: positions 为空时 equity 必须等于 cash"
                    f"（实际 equity={eq!r} cash={cash!r}）")
    seen: set[str] = set()
    for i, p in enumerate(pos):
        if not isinstance(p, dict):
            continue
        code = p.get("ts_code")
        if code in seen:
            errs.append(f"account_snapshot.positions[{i}]: 标的 {code!r} 重复（快照必须唯一）")
        seen.add(code)
        q = p.get("qty")
        if dom in EDGE_DOMAINS:
            if isinstance(q, (int, float)) and q < 0:
                errs.append(f"account_snapshot.positions[{i}].qty: {dom} 无空头，禁止负数 {q}")
            if isinstance(q, (int, float)) and not float(q).is_integer():
                errs.append(
                    f"account_snapshot.positions[{i}].qty: {dom} 必须是整数股，实际 {q!r}")
            if p.get("direction") is not None:
                errs.append(f"account_snapshot.positions[{i}].direction: {dom} 无方向字段，必须为 null")
        if dom in DIRECTIONAL_DOMAINS:
            if p.get("direction") not in ("long", "short"):
                errs.append(
                    f"account_snapshot.positions[{i}].direction: {dom} 必填 long/short，实际 {p.get('direction')!r}")
    if dom in DIRECTIONAL_DOMAINS and s.get("margin_used") is None:
        errs.append(f"account_snapshot.margin_used: {dom} 必须给保证金占用（否则风控无法算可用资金）")


RULE_FUNCS = {
    "order_intent": _rules_order_intent,
    "fill": _rules_fill,
    "account_snapshot": _rules_account_snapshot,
}


# ------------------------------------------------------------------ 对外接口
def validate(kind: str, obj: Any, schemas: dict[str, Any] | None = None) -> list[str]:
    """校验一条对象，返回错误列表（空 = 通过）。"""
    if kind not in KINDS:
        raise ValueError(f"未知契约类型 {kind!r}（可选 {KINDS}）")
    schemas = schemas or load_schemas()
    errs: list[str] = []
    if not isinstance(obj, dict):
        return [f"{kind}: 顶层必须是 object，实际 {type(obj).__name__}"]
    _walk(obj, schemas[kind], kind, errs)
    if not errs:                      # schema 层就错时不再跑业务规则（减少噪声）
        RULE_FUNCS[kind](obj, errs)
    return errs


def validate_many(kind: str, objs: list[Any]) -> tuple[int, list[str]]:
    """批量校验：返回 (通过条数, 错误列表)。"""
    schemas = load_schemas()
    ok, errs = 0, []
    for i, o in enumerate(objs):
        e = validate(kind, o, schemas)
        if e:
            errs.extend(f"[#{i}] {x}" for x in e)
        else:
            ok += 1
    return ok, errs


# ------------------------------------------------------------------- 自检
def _oi(**kw: Any) -> dict[str, Any]:
    base = {
        "schema": 1, "strategy_id": "t_strat", "domain": "ashare",
        "decision_ts": "2026-01-05", "ts_code": "600000.SH", "side": "buy",
        "intent": "edge", "qty": 1000,
    }
    base.update(kw)
    return base


def _fill(**kw: Any) -> dict[str, Any]:
    base = {
        "schema": 1, "order_id": "t:2026-01-05:600000.SH:buy:0",
        "decision_ts": "2026-01-05", "ts_code": "600000.SH", "side": "buy",
        "status": "filled", "fill_ts": "2026-01-06 09:30:00",
        "qty": 1000, "price": 10.0, "gross": 10000.0, "fee": 5.0,
    }
    base.update(kw)
    return base


def _acc(**kw: Any) -> dict[str, Any]:
    base = {
        "schema": 1, "as_of": "2026-01-05 15:00:00", "domain": "ashare",
        "source": "engine", "cash": 100000.0, "equity": 200000.0,
        "positions": [{"ts_code": "600000.SH", "qty": 1000, "sellable": 0,
                       "avg_cost": 10.0, "mark": 10.5, "direction": None}],
    }
    base.update(kw)
    return base


SELF_TEST_CASES: list[tuple[str, str, dict[str, Any], bool]] = [
    # (kind, 用例名, 对象, 期望通过?)
    ("order_intent", "正例·A股边沿买入", _oi(), True),
    ("order_intent", "正例·加密目标方向", _oi(domain="crypto", intent="target", qty=0.5,
                                          reduce_only=True, phase="exit"), True),
    ("order_intent", "正例·期货无 prio", _oi(domain="fut", intent="target", qty=2, step=1), True),
    ("order_intent", "负例·schema 版本错", _oi(schema=2), False),
    ("order_intent", "负例·side 非法", _oi(side="hold"), False),
    ("order_intent", "负例·缺必填 ts_code", {k: v for k, v in _oi().items() if k != "ts_code"}, False),
    ("order_intent", "负例·qty 非法（字符串）", _oi(qty="一千"), False),
    ("order_intent", "负例·qty 为负", _oi(qty=-100), False),
    ("order_intent", "正例·qty=0 空订单", _oi(qty=0), True),
    # ⚠️ 原「负例·qty=0」已删除（2026-10-19 P1 全量对拍证伪）：qty=0 是真实存在的空订单，
    #    引擎会记 reject，但它在决策文件里合法 ⇒ 契约允许 0，只拒负数（见 `_rules_order_intent`）。
    ("order_intent", "正例·frac=0 显式不开仓", _oi(domain="crypto", intent="target", qty=None, frac=0.0), True),
    ("order_intent", "负例·frac 超界", _oi(qty=None, frac=1.5), False),
    ("order_intent", "正例·weight 目标权重", _oi(qty=None, weight=0.2), True),
    # 🔴 D6（2026-10-21）：**sizing 四字段全空**必须有正例 —— 这是 P1 全量对拍证伪
    #    "sizing 至少给一个"时唯一缺的那条钉子。修前 32 条里 0 条覆盖"四字段全空"，
    #    于是把规则写成「qty/notional/frac/weight 至少给一个」装回去，自检**照样全绿**
    #    （自证式期望值）。注释保留原委：A股卖出普遍不给数量（= 全部可卖）、
    #    A股买入不给数量 = 用 cfg.size_fraction ⇒ 四字段全空是**引擎缺省 sizing**，合法。
    ("order_intent", "正例·sizing 四字段全空（qty/notional/frac/weight 都没给）",
     _oi(qty=None), True),
    # 🔴 D5（2026-10-21）：值域负例 —— 下面每一条在修前**都能通过**（校验器空转）
    ("order_intent", "负例·qty 小数（引擎按 i64 静默截断）",
     _oi(qty=1.5), False),
    ("order_intent", "负例·notional 为负（方向由 side 表达）",
     _oi(qty=None, notional=-999999), False),
    ("order_intent", "负例·weight 越界", _oi(qty=None, weight=1.5), False),
    ("order_intent", "负例·A股用 target", _oi(intent="target"), False),
    ("order_intent", "负例·加密用 edge", _oi(domain="crypto", intent="edge", qty=1), False),
    ("order_intent", "负例·reduce_only 入场", _oi(reduce_only=True, phase="entry"), False),
    ("order_intent", "负例·期货带 prio", _oi(domain="fut", intent="target", qty=1, prio=1.0), False),
    ("order_intent", "负例·未声明字段", _oi(unknown_field=1), False),
    ("fill", "正例·成交", _fill(), True),
    ("fill", "正例·拒单", _fill(status="rejected", qty=None, price=None,
                               fill_ts=None, reject_reason="T+1 可卖不足"), True),
    ("fill", "负例·成交但 qty=0", _fill(qty=0), False),
    # D5 值域负例（修前全过）
    ("fill", "负例·成交金额为负（方向由 side 表达）", _fill(gross=-1e9), False),
    ("fill", "负例·费用为负（费用是成本不是收入）", _fill(fee=-5.0), False),
    ("fill", "负例·成交缺时刻", _fill(fill_ts=None), False),
    ("fill", "负例·拒单无原因", _fill(status="rejected", qty=None, price=None,
                                  fill_ts=None), False),
    ("fill", "负例·顺延但 defers=0", _fill(status="deferred", defers=0), False),
    ("account_snapshot", "正例·A股快照", _acc(), True),
    ("account_snapshot", "正例·加密快照", _acc(
        domain="crypto", margin_used=5000.0,
        positions=[{"ts_code": "BTCUSDT", "qty": 0.1, "direction": "long", "margin": 500.0}]), True),
    ("account_snapshot", "负例·标的重复", _acc(
        positions=[{"ts_code": "600000.SH", "qty": 100}, {"ts_code": "600000.SH", "qty": 200}]), False),
    ("account_snapshot", "负例·A股负持仓", _acc(
        positions=[{"ts_code": "600000.SH", "qty": -100}]), False),
    ("account_snapshot", "负例·A股带方向", _acc(
        positions=[{"ts_code": "600000.SH", "qty": 100, "direction": "long"}]), False),
    ("account_snapshot", "负例·加密缺方向", _acc(
        domain="crypto", margin_used=1.0,
        positions=[{"ts_code": "BTCUSDT", "qty": 0.1}]), False),
    ("account_snapshot", "负例·加密缺保证金", _acc(
        domain="crypto", positions=[{"ts_code": "BTCUSDT", "qty": 0.1, "direction": "long"}]), False),
    ("account_snapshot", "负例·equity 为 NaN", _acc(equity=float("nan")), False),
    # D5 值域负例（修前全过：schemas 只有 type:number，没有任何界）
    ("account_snapshot", "负例·equity 为负", _acc(equity=-100.0), False),
    ("account_snapshot", "负例·cash 为负（A股无透支）", _acc(cash=-1.0), False),
    ("account_snapshot", "负例·空仓时 equity≠cash（cash=1e18/equity=0）",
     _acc(cash=1e18, equity=0.0, positions=[]), False),
    ("account_snapshot", "负例·持仓 qty 非整数", _acc(
        positions=[{"ts_code": "600000.SH", "qty": 1.5}]), False),
    # 正例对照：空仓且 equity==cash 必须**通过**（别把空仓快照一刀切判死）
    ("account_snapshot", "正例·空仓且 equity==cash", _acc(cash=1000.0, equity=1000.0,
                                                      positions=[]), True),
]


#: decisions 列契约自检夹具：`(用例名, 列集合, allow_extra, 期望通过?)`
#: 🔴 负例里 `stop_loss` 那条**就是 DEF-20261026-20 的钉子**：它必须被点名判错；
#:    把白名单改成"不过滤未知列"，这条会立刻从"失败"变"通过" ⇒ 自检红。
DECISION_COL_CASES: list[tuple[str, tuple[str, ...], tuple[str, ...], bool]] = [
    ("正例·契约全集（20 列，含 v8 `leg` / v9 价位 / v10 订单）", DECISION_COLUMNS, (), True),
    # 契约 v8（2026-11-08）：`leg` 必须**单独**也放行（不是"只有全列才放行"）
    ("正例·带 `leg` 的 4 列", ("action", "leg", "time", "ts_code"), (), True),
    # 契约 v10（2026-11-25）：订单四列各自单独也要放行
    ("正例·带 `order_type` 的 5 列",
     ("action", "order_type", "qty", "time", "ts_code"), (), True),
    ("正例·带 `tif` 的 5 列", ("action", "qty", "tif", "time", "ts_code"), (), True),
    # 订单列**拼错**（`orderType` 驼峰 / `limit_price`）仍必红：白名单不猜别名
    ("负例·`orderType` 驼峰写法（引擎只认蛇形契约列）",
     ("action", "orderType", "qty", "time", "ts_code"), (), False),
    ("负例·`limit_price`（真名是 `limit_px`）",
     ("action", "limit_price", "order_type", "qty", "time", "ts_code"), (), False),
    ("正例·实测最常见组合（7 列）",
     ("action", "frac", "note", "prio", "qty", "time", "ts_code"), (), True),
    # 决定性负例：策略以为自己设了止损（crypto_boll_ub_4h.py 的 `{sl} AS stop_loss`）
    ("负例·多一列 `stop_loss`（引擎不读 ⇒ 静默失效）",
     ("action", "note", "prio", "qty", "stop_loss", "time", "ts_code"), (), False),
    ("负例·`stop_loss` 大小写变体（`Stop_Loss` 同样不算契约列）",
     ("action", "qty", "Stop_Loss", "time", "ts_code"), (), False),
    ("负例·缺必需列 ts_code", ("action", "qty", "time"), (), False),
    ("负例·空列集合", (), (), False),
    # 既有诊断列家族：实测 11/5857 份 decisions 带它 ⇒ 放行但不静默（计入 notes）
    ("正例·`c000_hold_days` 诊断列放行（计入 notes）",
     ("action", "c000_hold_days", "frac", "note", "prio", "qty", "time", "ts_code"), (), True),
    ("正例·--allow-extra-cols 逃生门显式放行",
     ("action", "my_own_col", "qty", "time", "ts_code"), ("my_own_col",), True),
]


def self_test(verbose: bool = False) -> int:
    """跑全部正负例；任何一条与期望不符即返回 1（证明判据**能红**）。"""
    schemas = load_schemas()
    bad = 0
    for kind, name, obj, expect_ok in SELF_TEST_CASES:
        errs = validate(kind, obj, schemas)
        got_ok = not errs
        if got_ok != expect_ok:
            bad += 1
            print(f"  ✗ {kind} · {name}: 期望{'通过' if expect_ok else '失败'}，"
                  f"实际{'通过' if got_ok else '失败'}（{errs[:2]}）")
        elif verbose:
            print(f"  ✓ {kind} · {name}（{'通过' if got_ok else f'{len(errs)} 条错误'}）")
    # decisions 列契约（DEF-20261026-20）：与三凭证同一把尺（期望 vs 实际），**换一组夹具**
    for name, cols, allow, expect_ok in DECISION_COL_CASES:
        errs, _notes = check_decision_columns(cols, allow_extra=allow)
        got_ok = not errs
        if got_ok != expect_ok:
            bad += 1
            print(f"  ✗ decisions · {name}: 期望{'通过' if expect_ok else '失败'}，"
                  f"实际{'通过' if got_ok else '失败'}（{errs[:2]}）")
        elif verbose:
            print(f"  ✓ decisions · {name}（{'通过' if got_ok else f'{len(errs)} 条错误'}）")
    total = len(SELF_TEST_CASES) + len(DECISION_COL_CASES)
    neg = (sum(1 for *_, ok in SELF_TEST_CASES if not ok)
           + sum(1 for *_, ok in DECISION_COL_CASES if not ok))
    if bad:
        print(f"自检失败：{bad}/{total} 条与期望不符（负例 {neg} 条，正例 {total - neg} 条）")
        return 1
    print(f"自检通过：{total} 条（负例 {neg} 条全部被抓住，正例 {total - neg} 条零误报）")
    return 0


# --------------------------------------------------------------------- CLI
def _read_json(path: str) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _read_jsonl(path: str) -> list[Any]:
    out = []
    for ln, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError as e:
            raise SystemExit(f"bad_args: {path}:{ln} 不是合法 JSON: {e}") from e
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="策略层契约校验（P0）")
    ap.add_argument("--kind", choices=KINDS, help="要校验的契约类型")
    ap.add_argument("--json-file", help="单个 JSON 对象文件")
    ap.add_argument("--json-lines", help="JSONL：每行一个对象")
    ap.add_argument("--self-test", action="store_true", help="跑正负例自检（判据能红）")
    ap.add_argument("--verbose", action="store_true", help="自检逐条打印")
    ap.add_argument("--json", action="store_true", help="机器可读输出（末行 schema=1）")
    ap.add_argument("--decision-cols",
                    help="校验一份 decisions 的**列集合**（逗号分隔）：未声明列 ⇒ rc=2 点名"
                         "（DEF-20261026-20：`stop_loss` 这类引擎不读的列会静默失效）")
    ap.add_argument("--allow-extra-cols", default="",
                    help="配合 --decision-cols：显式放行的额外列（逗号分隔，**调用侧必须留痕**）")
    a = ap.parse_args(argv)

    if a.self_test:
        return self_test(verbose=a.verbose)

    if a.decision_cols is not None:
        cols = tuple(c.strip() for c in a.decision_cols.split(",") if c.strip())
        allow = tuple(c.strip() for c in (a.allow_extra_cols or "").split(",") if c.strip())
        errs, notes = check_decision_columns(cols, allow_extra=allow)
        if a.json:
            print(json.dumps({"schema": 1, "ok": not errs, "command": "decisions列契约",
                              "columns": list(cols), "unknown": list(errs), "notes": notes},
                             ensure_ascii=False))
        if errs:
            for e in errs:
                print(f"  ✗ {e}", file=sys.stderr)
            print(f"decisions 列契约失败：{len(errs)} 条（rc=2 = 参数/契约错，不是内部错）",
                  file=sys.stderr)
            return 2
        for n in notes:
            print(f"  ⚠ {n}")
        if not a.json:
            print(f"decisions 列契约通过：{len(cols)} 列全在契约内")
        return 0

    if not a.kind or not (a.json_file or a.json_lines):
        ap.error("需要 --kind 与 --json-file/--json-lines（或 --self-test）")

    if a.json_file:
        objs = [_read_json(a.json_file)]
    else:
        objs = _read_jsonl(a.json_lines)

    try:
        ok, errs = validate_many(a.kind, objs)
    except ValueError as e:
        print(f"bad_args: {e}", file=sys.stderr)
        return 2
    if a.json:
        print(json.dumps({"schema": 1, "ok": not errs, "kind": a.kind,
                          "checked": len(objs), "passed": ok, "errors": errs},
                         ensure_ascii=False))
    if errs:
        for e in errs[:50]:
            print(f"  ✗ {e}", file=sys.stderr)
        print(f"契约校验失败：{len(errs)} 条错误（{ok}/{len(objs)} 通过）", file=sys.stderr)
        return 1
    if not a.json:
        print(f"契约校验通过：{ok}/{len(objs)} 条（{a.kind}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
