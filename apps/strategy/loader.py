"""策略文件加载 —— exec 到受限命名空间 + CONFIG/REQUIRES 校验（方案 §5.1）。

采纳 qlib 路线："表达式/策略即 Python"（方案 v2 修订 2），不再自建 DSL：
策略 = Python 文件（CONFIG 声明式参数 + signals(ctx) 向量化信号）。

与 qlib 的两处刻意差异：
1. **不用裸 eval / 不给全量 builtins**：编译后 exec 到白名单命名空间，
   不注入文件系统与 import 能力 —— 策略数据只经 ctx 接口（约定，非沙箱）。
2. **加载期校验**（CONFIG schema / 函数签名），而非 qlib 的运行期 KeyError。

可复现指纹（方案 §5.5）：load 时算文件 SHA256，随每次回测产物落盘。
"""
from __future__ import annotations

import dataclasses
import hashlib
import re
from dataclasses import dataclass, field
from typing import Any, Callable

import numpy as np
import pandas as pd

from .errors import BadArgs
from .universe import validate_universe

# ---------------------------------------------------------------- 受限命名空间指路（D4）
#: 策略代码**不能 import**（`_ALLOWED_BUILTINS` 里没有 `__import__`）。踩过的两种形态：
#: ① `import math` 在顶层 ⇒ 加载期 `ImportError: __import__ not found`；
#: ② 策略函数体内触发库的**惰性 import**（如 `ctx.equity_now()` 后做 pandas str dtype 比较）
#:    ⇒ 运行期 `KeyError: '__import__'`（栈上的 f_builtins 就是白名单 dict）。
#: 两处的原始报错都**不指路**（不知道的人只会去查 pandas 文档）⇒ 统一补这段。
_RESTRICTED_NS_HINT = (
    "⚠️ 策略在**受限命名空间**里执行 —— **不要 import**（白名单 builtins 只有 pd/np 与纯函数/内建类型，"
    "也没有 open/exec/eval）。可用的等价写法："
    "① 开方/幂/绝对值/取整用内置运算：`x ** 0.5`、`x ** 2`、`abs(x)`、`int(x)`、`round(x)`；"
    "② log/exp/floor/where 等用**已注入的** numpy：`np.log(x)` / `np.exp(x)` / `np.floor(x)`；"
    "③ 真需要外部库/文件 ⇒ 在管线外先算好落 parquet，再用 `ctx.field()/ctx.bars()/ctx.sql()` 读。"
)

#: 「受限命名空间」异常的指纹（只在**确实指向 import 能力**时命中，绝不误伤别的错误）
_RESTRICTED_NS_NEEDLES = ("__import__", "__builtins__", "not found")


def restricted_ns_hint(exc: BaseException) -> str:
    """该异常是不是「在受限命名空间里 import」造成的？是 ⇒ 返回指路文案（前带空格），否则 `""`。

    只认三种形状（`ImportError` / `NameError` / `KeyError` 且文案指向 import 能力）——
    其余异常原样返回空串，调用侧照旧只报原始错因（不制造"所有错都像 import 问题"的噪音）。
    """
    if isinstance(exc, ImportError) and "__import__" in (str(exc) or "not found"):
        return " " + _RESTRICTED_NS_HINT
    if isinstance(exc, (NameError, KeyError)):
        s = str(exc)
        if any(n in s for n in _RESTRICTED_NS_NEEDLES):
            return " " + _RESTRICTED_NS_HINT
    return ""


# ---------------------------------------------------------------- 状态反馈型原语（D1/D2）
#: **目标类**原语：按「权益 × 权重 / 目标金额 / 目标股数」折算仓位 ⇒ 差额对着**参考态**算。
#: 参考态不是真实账户（加密/期货的 `trial` 锚点 = `--capital 1e9` 的幻想试跑）时，
#: 目标差额会按**幻想持仓/幻想权益**算 ⇒ 静默算错（DEF-20261022-12）。
TARGET_PRIMITIVES: tuple[str, ...] = ("target_weight", "target_value", "target_qty",
                                     "target_notional")
#: **状态反馈类**原语 = 目标类 + `reduce`（缩仓比例 = f(参考态仓位/权益)）。
#: 它们的决策量是**连续量**，参考态每轮一变就跟着变 ⇒ 两遍管线的「相邻两轮决策集逐位相等」
#: 这条不动点条件通常不成立（DEF-20261022-11 实测 4/4 轮不稳定）。
FEEDBACK_PRIMITIVES: tuple[str, ...] = TARGET_PRIMITIVES + ("reduce",)

#: 源码静态粗筛：`<任意接收者>.target_weight(` 等**调用**（不是参数名/字符串里的同名token
#: —— `examples\ashare\etf_asset_trend.py` 的 `params.sizing="target_qty"` 就绝不能命中）。
_RE_PRIMITIVE_CALL = re.compile(
    r"\.\s*(target_weight|target_value|target_qty|target_notional|reduce)\s*\(")


def feedback_primitive_calls(src: str) -> list[str]:
    """静态扫描策略源码里**显式调用**了哪些状态反馈型原语（升序去重）。

    **只是粗筛**（判据的权威来源是运行期记录 `ManageResult.primitives`：别名
    `f = ctx.target_weight; f(...)` 静态扫不到）。用途 = 装配层在**花掉第一轮真实回测之前**
    就能对「目标类原语 + 非真实参考态」fail-closed（见 `pipeline` 的两遍路径）。
    """
    if not src:
        return []
    return sorted({m.group(1) for m in _RE_PRIMITIVE_CALL.finditer(src)})


# ---------------------------------------------------------------- SQL 前置窗口需求（D5）
#: `ROWS/RANGE [BETWEEN] n PRECEDING` —— 一条 SQL 要**几行的历史**才不是短窗估计。
#: `n PRECEDING AND CURRENT ROW` ⇒ 需要 `n+1` 行；`ROWS n PRECEDING`（单边简写）同理。
#: `FOLLOWING` 不消耗前置历史，**刻意不匹配**（它不会造成"窗口前段估计偏短"）。
_RE_SQL_PRECEDING = re.compile(r"\b(?:ROWS|RANGE)\s+(?:BETWEEN\s+)?(\d+)\s+PRECEDING",
                               re.IGNORECASE)


def _sql_texts(src: str) -> list[str]:
    """把策略源码里的**字符串常量**摊平（用 AST，注释天然不在里面；docstring 剔除）。

    为什么不用裸正则扫全文：策略的说明文字里常写"`ROWS BETWEEN 364 PRECEDING`"这类
    **举例**（本仓多处如此），裸扫会把注释当需求 ⇒ 告警变成噪音，最后没人看。
    解析失败时退回全文（loader 此前已 `compile` 过，正常走不到）。
    """
    import ast

    try:
        tree = ast.parse(src)
    except SyntaxError:
        return [src]
    docs: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = getattr(node, "body", None) or []
            if body and isinstance(body[0], ast.Expr) \
                    and isinstance(body[0].value, ast.Constant) \
                    and isinstance(body[0].value.value, str):
                docs.add(id(body[0].value))
    out: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) \
                and id(node) not in docs:
            out.append(node.value)
    return out


def sql_window_need_bars(src: str) -> dict[str, Any]:
    """策略 SQL 的**前置窗口需求**（D5 / DEF-20261022-15）：`{"need_bars": N, "preceding": [...]}`。

    取策略源码**字符串常量**里所有 `ROWS|RANGE … n PRECEDING` 的最大 `n+1`（无则 0）。
    用途 = 装配层比对「预热前伸根数」：`need_bars > 前伸根数` ⇒ 回测窗口**前段**的窗口函数是
    **短窗估计**（分母/样本不足），信号会与全暖机时不同，而这件事**原来完全不可见**
    （实测：`vol_gate_short` 用 `median(...) OVER (ROWS BETWEEN 249 PRECEDING …)` 需 250 根，
    策略只声明 `bars_warmup_bars: 200` ⇒ 前 ~50 个交易日的做空闸门估偏）。
    """
    vals: list[int] = []
    examples: list[str] = []
    for text in _sql_texts(src or ""):
        for m in _RE_SQL_PRECEDING.finditer(text):
            try:
                vals.append(int(m.group(1)))
            except ValueError:                                  # pragma: no cover
                continue
            if len(examples) < 8:
                examples.append(" ".join(m.group(0).split()))
    if not vals:
        return {"need_bars": 0, "preceding": [], "examples": []}
    vals.sort(reverse=True)
    return {"need_bars": vals[0] + 1, "preceding": sorted(set(vals), reverse=True)[:8],
            "examples": examples}


def strategy_source_text(strat: Any) -> str:
    """取策略源码文本（**优先加载态留存** `strat.source_text`，其次按路径重读）。

    只给**静态检查**（D5 的 SQL 窗口需求扫描）用。三级：
      ① `source_text`（`loader.load/loads` 加载时留下的全文）—— 唯一可靠来源；
      ② 按 `source` 路径重读（老对象/第三方构造的 strat 兜底）；
      ③ 都拿不到且 `source` 看起来是个真实路径 ⇒ **stderr 出声**（"检测不可用"必须可见，
         不许静默按'没有需求声明'处理 —— DEF-20261022-17 的教训）。
    `"<inline>"` 这类虚拟 source 属正规用法（测试/loop），**不出声**。
    """
    txt = getattr(strat, "source_text", "") or ""
    if txt:
        return txt
    src = str(getattr(strat, "source", "") or "")
    if not src or src.startswith("<"):
        return ""
    try:
        with open(src, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError as e:
        import sys as _sys
        print(f"[crypto] ⚠️ 读不到策略源码（{src}：{e}）⇒ **SQL 长窗检测不可用**"
              f"（D5/DEF-20261022-17）；本 run 的 meta 里不会有 sql_window_check。"
              f"传绝对路径或用 loader.load() 加载的策略可避免。",
              file=_sys.stderr)
        return ""

# 合法频率。A 股侧与 sim_train / 指标库口径一致（1min/5min/15min/30min/60min/day）；
# 加密域**额外放行中频族**（2h/4h/6h/8h/12h ⇒ 120min/240min/360min/480min/720min，
# 1d ⇒ day）—— 加密独立成域、引擎没有 freq 概念，`CONFIG.freq` 只是**声明**，
# 但声明必须能表达 bars 粒度（见 sources.CRYPTO_SPAN_MINUTES 的放行规则）。
# 🔴 加密侧新增一项须与 sources.CRYPTO_FREQS / CRYPTO_SPAN_MINUTES / pipeline.CRYPTO_WANT_FREQ
# 同步，判据 = tests\test_crypto_freq_whitelist.py（任一处漏改即红）。
VALID_FREQS = ("1min", "5min", "15min", "30min", "60min",
               "120min", "240min", "360min", "480min", "720min", "day")

#: 分域目录（2026-10-03 用户要求「A 股策略与加密策略的管理要明显分开」）：
#: `examples\ashare\` = A 股策略、`examples\crypto\` = 加密策略、`examples\fut\` = 期货策略。
#: **目录即域**，与 `CONFIG.universe` 推断出的域必须一致（见 `_check_domain_dir`）。
DOMAIN_DIRS = ("ashare", "crypto", "fut")


def _domain_of_universe(universe: Any) -> str:
    """从 `CONFIG.universe` 推断域：`crypto:`/`crypto_roll:` ⇒ crypto、`fut:` ⇒ fut，否则 ashare。

    （与 `universe.resolve` 的判据同源：三域语法刻意不重叠，前缀是唯一入口。
    ⚠️ **不按数据源猜市场** —— 本项目记录过"按数据源推断市场"把全 A 股篮子
    路由到加密引擎的事故。）
    """
    items = universe if isinstance(universe, (list, tuple)) else [universe]
    for x in items:
        s = str(x).strip().lower()
        if s.startswith("crypto:") or s.startswith("crypto_roll:"):
            # `crypto_roll:`（DEF-20261024-08）也是加密域：它是加密符号的规则型成员集，
            # 不认这一条 ⇒ 放在 `examples\crypto\` 下的滚动池策略会被判成"域：ashare"
            # 并报"策略域与目录不符"（错误指向目录，病灶其实在域推断）。
            return "crypto"
        if s.startswith("fut:"):
            return "fut"
    return "ashare"


def _check_domain_dir(source: str, cfg: dict) -> None:
    """策略文件必须放在**分域目录**下，且目录域与 universe 域一致（fail-closed）。

    - `loads()` 的 inline source（`<inline>`）不校验；
    - **不在 `examples\\` 下的路径放行**（工作区临时脚本、loop 生成的副本）；
    - 在 `examples\\` 下但**直接放根**（或放进非域目录）⇒ 报错并给出正确路径。
    """
    if source.startswith("<"):
        return
    s = str(source).replace("/", "\\").lower()
    if "\\examples\\" not in s:
        return
    tail = s.split("\\examples\\", 1)[1]
    if "\\" not in tail:
        raise BadArgs(
            "策略文件必须放在分域目录下：`examples\\ashare\\`（A 股）/ "
            f"`examples\\crypto\\`（加密）/ `examples\\fut\\`（期货）"
            f"—— 当前直接放在 examples 根：{source}")
    sub = tail.split("\\", 1)[0]
    if sub not in DOMAIN_DIRS:
        raise BadArgs(f"examples 下的策略目录须为 {'/'.join(DOMAIN_DIRS)}，"
                      f"得到 {sub!r}：{source}")
    want = _domain_of_universe(cfg.get("universe"))
    if sub != want:
        why = {"crypto": "含 `crypto:`/`crypto_roll:` 前缀",
               "fut": "含 `fut:` 前缀"}.get(
            want, "无 `crypto:`/`fut:` 前缀")
        raise BadArgs(
            f"策略域与目录不符：universe 推断为 **{want}**（{why}），"
            f"但文件位于 `examples\\{sub}\\` ⇒ 请移到 `examples\\{want}\\`"
            f"（各域策略分域管理，禁止混放）：{source}")

# 策略可见的 builtins 白名单：纯函数与字面量，不含 open/__import/exec/eval
_ALLOWED_BUILTINS: dict[str, Any] = {
    "abs": abs, "all": all, "any": any, "bool": bool, "dict": dict, "enumerate": enumerate,
    "filter": filter, "float": float, "frozenset": frozenset, "int": int, "len": len,
    "list": list, "map": map, "max": max, "min": min, "pow": pow, "range": range,
    "reversed": reversed, "round": round, "set": set, "sorted": sorted, "str": str,
    "sum": sum, "tuple": tuple, "zip": zip, "isinstance": isinstance, "issubclass": issubclass,
    "print": print, "abs": abs,
    "ValueError": ValueError, "TypeError": TypeError, "KeyError": KeyError,
    "RuntimeError": RuntimeError, "Exception": Exception, "StopIteration": StopIteration,
    "__build_class__": __build_class__, "__name__": "__strategy__",
    "property": property, "staticmethod": staticmethod, "classmethod": classmethod,
    "min": min, "max": max,
}

_REQUIRED_CONFIG_KEYS = ("name", "freq", "universe", "period")


@dataclass(frozen=True)
class LoadedStrategy:
    """加载完成的策略：指纹 + 声明 + 可调用信号函数。"""

    source: str          # 文件路径或 "<inline>"（loads 时）
    sha256: str          # 可复现指纹（方案 §5.5）
    config: dict         # 声明式参数（JSON 可序列化，进契约/台账）
    requires: dict       # {"fields": [...], "warmup_bars": int}
    signals: Callable    # signals(ctx) -> Series/DataFrame（向量化）
    decide: object | None  # 可选 decide(ctx, sig) -> DataFrame（信号/决策解耦，qlib §3.2）
    manage: object | None = None  # 可选 manage(ctx)：持仓管理（manage 契约 §3，存在即两遍管线）
    #: 加载时的**源码全文**（D5 / DEF-20261022-17）：静态检查（SQL 长窗扫描）只读它，
    #: 不再按 `source` 路径重读 —— 相对路径 + 换 cwd 会让重读失败，而失败若被吞成 ""
    #: 就等于"检测静默失效"（实测：`--strategy ../工作区/…` 那种写法下告警不出现）。
    source_text: str = ""
    #: 正式注册版本的**声明**（sidecar `<name>.spec.json`；2026-11-22 布局规范）。
    #: 只从文件路径加载时填（`loads()` 的内联源码没有 sidecar ⇒ 空 dict）。
    #: 声明放 sidecar 而不是源码里：源码 sha256 是准入证据的绑定键，改一个字节就废证据
    #: （见 `apps/strategy/layout.py` 文档串）。消费方（部署/监控/审计）读 `strat.spec`。
    spec: dict = field(default_factory=dict)

    @property
    def name(self) -> str:
        return str(self.config["name"])

    @property
    def freq(self) -> str:
        return str(self.config["freq"])

    @property
    def params(self) -> dict:
        return dict(self.config.get("params") or {})


def apply_params_override(strat: "LoadedStrategy",
                          overrides: "dict[str, Any] | None") -> dict[str, Any]:
    """参数覆盖（2026-09-27 参数规范正本）：写回 **CONFIG["params"] 本体**（调参不改文件）。

    manage/signals 读的是模块全局 `CONFIG["params"]` 同一 dict（`strat.params` 返回副本，
    改它无效——踩过）；本函数是唯一合法覆盖通道（pipeline / loop payload 共用）。

    校验：
    - overrides 须为 dict（None/空 dict = no-op）；
    - **键必须已存在于 CONFIG["params"]**，未知键 → bad_args（防拼错静默失效）；
      ⇒ 规范要求：所有可调参数（含开关/模式选择）必须在 CONFIG["params"] 给默认值，
        逻辑体内零散可调字面量禁止（新增调参点 = 先加默认值，仅在"新增"时改文件）。
    返回实际生效的覆盖（供产物审计）。
    """
    if not overrides:
        return {}
    if not isinstance(overrides, dict):
        raise BadArgs(f"params_override 须为 dict，得到 {type(overrides).__name__}")
    params = strat.config.setdefault("params", {})
    if not isinstance(params, dict):
        raise BadArgs("CONFIG['params'] 须为 dict")
    unknown = sorted(k for k in overrides if k not in params)
    if unknown:
        raise BadArgs(
            f"params_override 含未声明参数：{unknown}（可用：{sorted(params)}）；"
            "可调参数须先在 CONFIG['params'] 给默认值")
    params.update(dict(overrides))
    return {k: params[k] for k in overrides}


def loads(src: str, source: str = "<inline>") -> LoadedStrategy:
    """从源码字符串加载（测试与内联用）；load(path) 是文件版。"""
    digest = hashlib.sha256(src.encode("utf-8")).hexdigest()

    # 校验 1：语法
    try:
        code = compile(src, source, "exec")
    except SyntaxError as e:
        raise BadArgs(f"策略语法错误 {source}:{e.lineno}: {e.msg}") from e

    ns: dict[str, Any] = {
        "__builtins__": _ALLOWED_BUILTINS,
        "pd": pd,
        "np": np,
    }
    # 校验 2：执行期只能触到白名单（open/__import__ 等 → NameError → bad_args）
    try:
        exec(code, ns)  # noqa: S102 —— 受限命名空间，白名单 builtins
    except BadArgs:
        raise
    except NameError as e:
        raise BadArgs(f"策略引用了不可用的名字（只允许 pd/np/白名单 builtins）：{e}"
                      + restricted_ns_hint(e)) from e
    except ImportError as e:
        # D4（DEF-20261022-14）：`import math` 在受限命名空间里报 `ImportError: __import__ not found`
        # —— 原始文案指不到"不要 import"这条纪律上，必须补指路（否则只有踩过的人看得懂）。
        raise BadArgs(f"策略顶层执行失败（import 不可用）：{type(e).__name__}: {e}"
                      + restricted_ns_hint(e)) from e
    except Exception as e:  # 策略顶层代码自身的错误
        raise BadArgs(f"策略顶层执行失败：{type(e).__name__}: {e}"
                      + restricted_ns_hint(e)) from e

    # 校验 3：CONFIG schema
    cfg = ns.get("CONFIG")
    if not isinstance(cfg, dict):
        raise BadArgs("缺少 CONFIG（dict）：须声明 name/freq/universe/period")
    missing = [k for k in _REQUIRED_CONFIG_KEYS if k not in cfg]
    if missing:
        raise BadArgs(f"CONFIG 缺少必填键：{', '.join(missing)}")
    freq = str(cfg["freq"])
    if freq not in VALID_FREQS:
        raise BadArgs(f"CONFIG.freq 非法：{freq!r}（可选 {'/'.join(VALID_FREQS)}）")
    if not isinstance(cfg.get("period"), (list, tuple)) or len(cfg["period"]) != 2:
        raise BadArgs("CONFIG.period 须为 [start, end]（长度 2）")
    # 校验 3b：universe 语法（方案 §5.7 —— pool:/csv:/裸 ts_code；解析由 resolve() 延后执行）
    validate_universe(cfg["universe"])
    # 校验 3c：**分域目录**（2026-10-03：A 股策略与加密策略的管理要明显分开）
    _check_domain_dir(source, cfg)

    # 校验 4：REQUIRES（可选，但结构必须合法）
    requires = ns.get("REQUIRES") or {}
    if not isinstance(requires, dict):
        raise BadArgs("REQUIRES 须为 dict")
    if "fields" in requires and not isinstance(requires["fields"], (list, tuple)):
        raise BadArgs("REQUIRES.fields 须为列表")
    warm = requires.get("warmup_bars", 0)
    if not isinstance(warm, int) or warm < 0:
        raise BadArgs("REQUIRES.warmup_bars 须为非负整数")

    # 校验 5：信号函数（decide 可选，借 qlib 信号/决策解耦）
    sig = ns.get("signals")
    if not callable(sig):
        raise BadArgs("缺少可调用的 signals(ctx) 函数（向量化：整列/整表，禁止逐 bar 循环）")
    decide = ns.get("decide")
    if decide is not None and not callable(decide):
        raise BadArgs("decide 若存在必须可调用：decide(ctx, signal) -> DataFrame")
    manage = ns.get("manage")
    if manage is not None and not callable(manage):
        raise BadArgs("manage 若存在必须可调用：manage(ctx)（持仓管理，manage 契约 §3）")

    return LoadedStrategy(
        source=source, sha256=digest, config=cfg, requires=dict(requires),
        signals=sig, decide=decide, manage=manage, source_text=src,
    )


def load(path: str) -> LoadedStrategy:
    """从文件加载策略（含 sha256 指纹 + 正式版本声明 sidecar）。"""
    try:
        with open(path, encoding="utf-8") as f:
            src = f.read()
    except OSError as e:
        raise BadArgs(f"读取策略失败 {path}: {e}") from e
    strat = loads(src, source=path)
    # 2026-11-22 布局规范：正式注册版本的**声明**放 sidecar（`<name>.spec.json`），
    # 不写进源码 —— 源码 sha256 是准入证据的绑定键（`admission.find_run` 认
    # `run.json.strategy_sha256`），改一个字节就废掉线上证据；sidecar 零副作用。
    # 惰性 import 防循环（layout 顶层要 import 本模块的 DOMAIN_DIRS）。
    from . import layout

    return dataclasses.replace(strat, spec=layout.load_spec(path) or {})
