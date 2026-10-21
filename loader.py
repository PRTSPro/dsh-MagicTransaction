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

import hashlib
from dataclasses import dataclass
from typing import Any, Callable

import numpy as np
import pandas as pd

from .errors import BadArgs
from .universe import validate_universe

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
    """从 `CONFIG.universe` 推断域：`crypto:` ⇒ crypto、`fut:` ⇒ fut，否则 ashare。

    （与 `universe.resolve` 的判据同源：三域语法刻意不重叠，前缀是唯一入口。
    ⚠️ **不按数据源猜市场** —— 本项目记录过"按数据源推断市场"把全 A 股篮子
    路由到加密引擎的事故。）
    """
    items = universe if isinstance(universe, (list, tuple)) else [universe]
    for x in items:
        s = str(x).strip().lower()
        if s.startswith("crypto:"):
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
        why = {"crypto": "含 `crypto:` 前缀", "fut": "含 `fut:` 前缀"}.get(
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
        raise BadArgs(f"策略引用了不可用的名字（只允许 pd/np/白名单 builtins）：{e}") from e
    except Exception as e:  # 策略顶层代码自身的错误
        raise BadArgs(f"策略顶层执行失败：{type(e).__name__}: {e}") from e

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
        signals=sig, decide=decide, manage=manage,
    )


def load(path: str) -> LoadedStrategy:
    """从文件加载策略（含 sha256 指纹）。"""
    try:
        with open(path, encoding="utf-8") as f:
            src = f.read()
    except OSError as e:
        raise BadArgs(f"读取策略失败 {path}: {e}") from e
    return loads(src, source=path)
