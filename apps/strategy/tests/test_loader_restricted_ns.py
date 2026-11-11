# -*- coding: utf-8 -*-
r"""受限命名空间：**import 报错指路**（缺陷单 DEF-20261022-14 / D4 的回归）。

跑法：%PY% E:\A-data\apps\strategy\tests\test_loader_restricted_ns.py

背景（缺陷单 §1，可原样复现）：策略文件的顶层写 `import math` ⇒ 加载期抛
`BadArgs: 策略顶层执行失败：ImportError: __import__ not found` —— **文案不指路**：
它既不说"策略在受限命名空间里执行"，也不说"不要 import"，更不给等价写法。
（同一形状还在运行期出现：策略函数体内触发库的惰性 import ⇒ `KeyError: '__import__'`。）

本文件钉住的三件事（都能变红）：
  ① `import` ⇒ BadArgs 且**必须**含「受限命名空间」「不要 import」「**0.5」三处指路信息；
  ② **负对照**（不许把好策略也判红）：不 import、用 `** 0.5` / `np.log` 的等价写法能正常加载；
  ③ 运行期形态：`restricted_ns_hint()` 只对"指向 import 能力"的异常给提示，
     别的错误（普通 NameError/ValueError）**一个字都不多加** —— 否则错误信息会被噪音淹掉；
  ④ `sql_window_need_bars`（D5 / DEF-20261022-15）的静态扫描：**docstring/注释里的举例不算需求**，
     只认真实字符串常量里的 `ROWS/RANGE n PRECEDING`（这一条同时是 D5 的判据底座）。

不连库、不跑回测（秒级）。
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, r"E:\A-data\apps")

from strategy.errors import BadArgs  # noqa: E402
from strategy.loader import (  # noqa: E402
    feedback_primitive_calls,
    restricted_ns_hint,
    sql_window_need_bars,
    loads,
)

PASS = FAIL = 0

HEAD = ('CONFIG = {"name": "t", "freq": "day", "universe": ["crypto:BTCUSDT"], '
        '"period": ["20240101", "20240201"]}\n')


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {detail}")


def _bad(src: str) -> str:
    """加载失败时返回文案；成功则返回 "<loaded>"（负例用）。"""
    try:
        loads(src, source="<inline>")
    except BadArgs as e:
        return str(e)
    except Exception as e:  # noqa: BLE001
        return f"<{type(e).__name__}: {e}>"
    return "<loaded>"


def main() -> int:
    print("== 1. 顶层 import ⇒ BadArgs 且指路（D4 的主判据）==")
    msg = _bad("import math\n" + HEAD + "def signals(ctx):\n    return None\n")
    ok("① 抛 BadArgs（不再是裸 ImportError 一路冒泡）", msg != "<loaded>", msg[:120])
    ok("① 文案含「受限命名空间」", "受限命名空间" in msg, msg[:200])
    ok("① 文案含「不要 import」", "不要 import" in msg, msg[:200])
    ok("① 文案给出开方等价写法「** 0.5」", "** 0.5" in msg, msg[:200])
    ok("① 仍保留原始错因（排查要用，不能只说'不许 import'）",
       "ImportError" in msg and "__import__" in msg, msg[:200])

    print("\n== 2. 各种 import 写法都必须命中同一指路 ==")
    for label, src in (
        ("import math", "import math\n"),
        ("from os import path", "from os import path\n"),
        ("import numpy as np（已注入，别再 import）", "import numpy as np\n"),
    ):
        m = _bad(src + HEAD + "def signals(ctx):\n    return None\n")
        ok(f"② {label} ⇒ 有指路", "受限命名空间" in m, m[:160])

    print("\n== 3. 负对照：不 import 的等价写法必须能加载（不许误伤）==")
    ok("③ 用 ** 0.5 代替 sqrt", _bad(
        HEAD + "def signals(ctx):\n    return (9.0) ** 0.5\n") == "<loaded>")
    ok("③ 用 np.log / pd（已注入）", _bad(
        HEAD + "def signals(ctx):\n    return float(np.log(2.0)) + float(pd.Series([1]).sum())\n")
       == "<loaded>")
    ok("③ 白名单内建（abs/int/round/min/max）", _bad(
        HEAD + "def signals(ctx):\n    return abs(-1) + int(2.6) + round(1.4) + min(1, 2)\n")
       == "<loaded>")

    print("\n== 4. restricted_ns_hint：只对 import 形状开口（否则噪音）==")
    ok("④ ImportError: __import__ not found ⇒ 有指路",
       "受限命名空间" in restricted_ns_hint(ImportError("__import__ not found")))
    ok("④ KeyError('__import__')（运行期库惰性 import）⇒ 有指路",
       "受限命名空间" in restricted_ns_hint(KeyError("__import__")))
    ok("④ NameError('__import__') ⇒ 有指路",
       "受限命名空间" in restricted_ns_hint(NameError("name '__import__' is not defined")))
    ok("🔴 ④ 负对照：普通 ValueError / NameError 拼错变量 ⇒ **不加**提示",
       restricted_ns_hint(ValueError("bad")) == ""
       and restricted_ns_hint(NameError("name 'scoer' is not defined")) == "",
       [restricted_ns_hint(ValueError("bad")),
        restricted_ns_hint(NameError("name 'scoer' is not defined"))])
    ok("④ 负对照：ImportError 但文案与 __import__ 无关（真缺包）⇒ 不加提示",
       restricted_ns_hint(ImportError("No module named 'xxx'")) == "",
       restricted_ns_hint(ImportError("No module named 'xxx'")))

    print("\n== 5. sql_window_need_bars（D5 的静态底座）==")
    ok("⑤ 无窗口函数 ⇒ need_bars=0", sql_window_need_bars(HEAD)["need_bars"] == 0)
    src_ok = HEAD + (
        'def signals(ctx):\n'
        '    q = "SELECT median(sd) OVER (ORDER BY time ROWS BETWEEN 249 PRECEDING '
        'AND CURRENT ROW) AS m FROM bars"\n'
        '    return ctx.sql_signal(q)\n')
    d = sql_window_need_bars(src_ok)
    ok("⑤ `ROWS BETWEEN 249 PRECEDING` ⇒ 需要 250 根（n+1）", d["need_bars"] == 250, d)
    ok("⑤ 同时回报 precedding 原值与命中片段（报告里要点名）",
       d["preceding"] == [249] and d["examples"] and "249 PRECEDING" in d["examples"][0], d)
    ok("⑤ RANGE / 单边简写 / 多窗口取最大",
       sql_window_need_bars(HEAD + 'def signals(ctx):\n    return ctx.sql_signal("'
                            'SELECT 1 OVER (RANGE BETWEEN 9 PRECEDING AND CURRENT ROW),'
                            ' 2 OVER (ROWS 364 PRECEDING) FROM bars")\n')["need_bars"] == 365)
    ok("🔴 ⑤ 负对照：**docstring / 注释里的举例**不算需求（否则告警全是噪音）",
       sql_window_need_bars(
           '"""示例写法：ROWS BETWEEN 364 PRECEDING。"""\n'
           '# 注释里也写一句 ROWS BETWEEN 999 PRECEDING\n' + HEAD)["need_bars"] == 0)
    ok("⑤ 负对照：FOLLOWING 不消耗前置历史 ⇒ 不计", sql_window_need_bars(
        HEAD + 'def signals(ctx):\n    return ctx.sql_signal("'
        'SELECT 1 OVER (ROWS BETWEEN CURRENT ROW AND 5 FOLLOWING) FROM bars")\n')["need_bars"] == 0)

    print("\n== 5b. D5 验收复跑：**相对路径**加载的策略也必须扫得到长窗 ==")
    # 2026-10-22 现场事故（Lead 复核 DEF-20261022-17 时打红）：修前 `strategy_source_text`
    # 按 `strat.source` **重读文件** ⇒ `--strategy ../工作区/xxx.py` 这类相对路径一旦 cwd 变了
    # 就读不到，读失败被吞成 "" ⇒ **检测静默失效**（真跑既不告警也没有 meta）。
    # 修法 = 加载时留存全文（`LoadedStrategy.source_text`）；本段钉住它（可复现变红）。
    import os as _os
    import tempfile as _tf

    from strategy.loader import load as _load
    from strategy.loader import strategy_source_text as _sst

    with _tf.TemporaryDirectory() as _td:
        _sp = Path(_td) / "rel_longwin.py"
        _sp.write_text(src_ok, encoding="utf-8")
        _old = _os.getcwd()
        _os.chdir(_td)
        try:
            st_rel = _load("rel_longwin.py")          # 相对路径加载
        finally:
            _os.chdir(_old)                           # 换回：模拟"加载后 cwd 变了"
        ok("🔴 5b 相对路径加载后仍取得到源码（加载态留存，不靠事后重读）",
           _sst(st_rel) == src_ok, _sst(st_rel)[:60])
        ok("🔴 5b 该策略的 SQL 长窗需求照样扫得出 250（换 cwd 也不丢 —— Lead 复现失败的那条）",
           sql_window_need_bars(_sst(st_rel))["need_bars"] == 250,
           sql_window_need_bars(_sst(st_rel)))

        class _Bare:
            """没有加载态文本、路径也读不到的 strat（第三方构造）。"""
            source = str(Path(_td) / "gone.py")
            source_text = ""
        ok("5b 负对照：真读不到源码时返回空串（调用侧按'无需求'处理，但已 stderr 出声）",
           _sst(_Bare()) == "")

    print("\n== 6. feedback_primitive_calls：认调用、不认同名参数 ==")
    ok("⑥ 认 ctx.target_weight( / ctx.reduce( 调用",
       feedback_primitive_calls("x = 1\nctx.target_weight('A', 0.5)\nctx.reduce('A', 0.2)\n")
       == ["reduce", "target_weight"])
    ok("🔴 ⑥ 负对照：`params: {\"sizing\": \"target_qty\"}` 这种**参数名/字符串**不算调用"
       "（examples\\ashare\\etf_asset_trend.py 就是这种写法，误判会让它被拒跑）",
       feedback_primitive_calls(HEAD + 'P = {"sizing": "target_qty"}\n') == [])

    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
