# -*- coding: utf-8 -*-
r"""加密频率**声明层**一致性判据（缺陷单 DEF-20261017-04，2026-10-17 新增）。

四个必须同步的声明点（漏一处 = 声明层漂移）：

  | # | 位置 | 语义 |
  |---|---|---|
  | ① | sources.CRYPTO_FREQS | 合法 bars 周期集（crypto:<freq>） |
  | ② | sources.CRYPTO_SPAN_MINUTES | 周期 → 一根 bar 的分钟跨度（cut / 派生资金费列的唯一正本） |
  | ③ | loader.VALID_FREQS | CONFIG.freq 词表 |
  | ④ | pipeline.CRYPTO_WANT_FREQ | 周期 → CONFIG.freq 名（守卫②的比对基准） |

外加**源侧常量链**：scripts/v2/_cryptosrc.py 的 BINANCE_INTERVALS / INTERVAL_MS
—— 合法值与跨度必须来自**同一个源侧事实**，不是四处手抄。本套件用 ast **静态解析**该文件
（不 import：源模块会拖 requests，且策略层不该依赖取数脚本的运行时）。

## 为什么要有这个套件

本仓有「产线改口径、判据只改一半」的前科（见 .agents/docs/已知陷阱.md 的「判据/自检类」）。
漏改的后果分两档 —— 挡住合法周期（本次 4h 的形状：报错清楚，但功能就是没有），
或更糟：**守卫②查不到映射而崩在 KeyError** 上（报错点离人很远，且「崩溃」长得像「引擎问题」）。
本套件对四处**逐点钉住**：删掉任意一处的 4h 项 ⇒ 立刻红
（四例变异自证 + 还原后逐字节一致：工作区/验收_4h白名单_20261017/_mutate_4h_whitelist.py）。

## 跑法

    %PY% E:/A-data/apps/strategy/tests/test_crypto_freq_whitelist.py

**不连任何数据库**（纯声明层判据），因此可在任何机器上跑。
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

# 强制 UTF-8（与 test_crypto.py 同款）：单独跑时 Windows 管道默认 GBK，
# 而本文件的判据描述含非 GBK 字符 ⇒ 会在打印上崩（测试真绿却 rc=1）。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, "E:/A-data/apps")

from strategy.errors import BadArgs  # noqa: E402
from strategy.loader import VALID_FREQS, loads  # noqa: E402
from strategy.pipeline import CRYPTO_WANT_FREQ, check_crypto_freq_guard  # noqa: E402
from strategy.sources import (  # noqa: E402
    CRYPTO_DEFAULT_FREQ,
    CRYPTO_FREQS,
    CRYPTO_SPAN_MINUTES,
    CRYPTO_SPEC_MSG,
    crypto_config_freq,
    crypto_freq,
)

PASS = FAIL = 0
CRYPTOSRC = Path("E:/A-data/scripts/v2/_cryptosrc.py")

#: 既有六条周期路径的**冻结基线**（(跨度分钟, CONFIG.freq 名)）—— 逐位不变判据
FROZEN = {
    "1d": (1440, "day"), "1h": (60, "60min"), "1m": (1, "1min"),
    "5m": (5, "5min"), "15m": (15, "15min"), "30m": (30, "30min"),
}

#: 极简内联策略（只为过 loader 校验；不连库、不跑管线）
_STRAT = """
CONFIG = {"name": "freq_probe", "freq": %r,
          "universe": ["crypto:BTCUSDT"], "period": ["20250101", "20251231"]}
REQUIRES = {"fields": ["close"]}
def signals(ctx):
    return None
"""


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {detail}")


def safe(fn, default=None):
    """取值助手：**判据里不许靠"崩"报红** —— 声明漂移时要打出 FAIL 行（可读、可定位），
    而不是让整条判据在异常处中断（那样汇总行都没有，看起来像工具坏了）。"""
    try:
        return fn()
    except Exception:  # noqa: BLE001
        return default


def expect_bad(desc: str, fn, needle: str) -> None:
    try:
        fn()
    except BadArgs as e:
        ok(desc, needle in str(e), f"文案未含 {needle!r}：{e}")
        return
    except Exception as e:  # noqa: BLE001
        ok(desc, False, f"抛了非 BadArgs：{type(e).__name__}: {e}")
        return
    ok(desc, False, "没有报错（应 fail-closed）")


def _src_consts() -> dict:
    """静态解析 _cryptosrc.py 的两个周期常量（不 import、不执行源模块）。"""
    tree = ast.parse(CRYPTOSRC.read_text(encoding="utf-8"))
    want, out = {"BINANCE_INTERVALS", "INTERVAL_MS"}, {}
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        for tgt in node.targets:
            if isinstance(tgt, ast.Name) and tgt.id in want:
                out[tgt.id] = ast.literal_eval(node.value)
    return out


def main() -> int:
    print("== 1. 四张声明表互一致（漏一处即红）==")
    ok("① 无重复项", len(CRYPTO_FREQS) == len(set(CRYPTO_FREQS)), CRYPTO_FREQS)
    ok("①==② 键集相等（CRYPTO_FREQS ↔ CRYPTO_SPAN_MINUTES）",
       set(CRYPTO_FREQS) == set(CRYPTO_SPAN_MINUTES),
       (sorted(set(CRYPTO_FREQS) - set(CRYPTO_SPAN_MINUTES)),
        sorted(set(CRYPTO_SPAN_MINUTES) - set(CRYPTO_FREQS))))
    ok("①==④ 键集相等（CRYPTO_FREQS ↔ pipeline.CRYPTO_WANT_FREQ）",
       set(CRYPTO_FREQS) == set(CRYPTO_WANT_FREQ),
       (sorted(set(CRYPTO_FREQS) - set(CRYPTO_WANT_FREQ)),
        sorted(set(CRYPTO_WANT_FREQ) - set(CRYPTO_FREQS))))
    _derive = safe(lambda: {f: crypto_config_freq(f) for f in CRYPTO_FREQS})
    # ⚠️ detail 参数是**急切求值**的：漂移时它自己也会崩（判据挂掉就没有汇总行了）。
    # 所以"差异清单"必须先判空再构造 —— 判据的两个参数都不能抛。
    _ddiff = ("（派生失败：②缺键，crypto_config_freq 抛错）" if _derive is None else
              [k for k in set(_derive) | set(CRYPTO_WANT_FREQ)
               if _derive.get(k) != CRYPTO_WANT_FREQ.get(k)])
    ok("④ 逐键 == 由②跨度派生（不手抄，规则单一来源）",
       _derive is not None and _derive == dict(CRYPTO_WANT_FREQ), _ddiff)
    ok("④ 的值 ⊆ ③ loader.VALID_FREQS",
       set(CRYPTO_WANT_FREQ.values()) <= set(VALID_FREQS),
       sorted(set(CRYPTO_WANT_FREQ.values()) - set(VALID_FREQS)))
    ok("② 每个跨度都是正整数分钟",
       all(isinstance(v, int) and v > 0 for v in CRYPTO_SPAN_MINUTES.values()),
       CRYPTO_SPAN_MINUTES)
    _h_bad = [f for f in CRYPTO_SPAN_MINUTES
              if f.endswith("h") and f[:-1].isdigit()
              and CRYPTO_SPAN_MINUTES[f] != int(f[:-1]) * 60]
    ok("② 周期名与跨度自洽（<N>h ⇒ N×60 分钟）", not _h_bad, _h_bad)
    ok("② 缺省周期 1d ⇒ CONFIG.freq='day'",
       CRYPTO_DEFAULT_FREQ == "1d" and CRYPTO_WANT_FREQ["1d"] == "day")

    print("== 2. 目标点 4h（本轮缺陷单的正例，逐处点名）==")
    ok("① crypto_freq('crypto:4h') == '4h'",
       safe(lambda: crypto_freq("crypto:4h")) == "4h")
    ok("② CRYPTO_SPAN_MINUTES['4h'] == 240", CRYPTO_SPAN_MINUTES.get("4h") == 240,
       CRYPTO_SPAN_MINUTES.get("4h"))
    ok("④ CRYPTO_WANT_FREQ['4h'] == '240min'", CRYPTO_WANT_FREQ.get("4h") == "240min",
       CRYPTO_WANT_FREQ.get("4h"))
    ok("③ loader.VALID_FREQS 含 '240min'", "240min" in VALID_FREQS)
    ok("④ 守卫②：4h + CONFIG.freq='240min' 放行",
       safe(lambda: check_crypto_freq_guard("4h", "240min")) == "240min")
    try:
        _st = loads(_STRAT % "240min")
        ok("③ loader.loads 真加载 freq='240min' 的加密策略",
           _st.freq == "240min" and _st.config["universe"] == ["crypto:BTCUSDT"])
    except Exception as e:  # noqa: BLE001
        ok("③ loader.loads 真加载 freq='240min' 的加密策略", False,
           f"{type(e).__name__}: {e}")
    ok("① CRYPTO_SPEC_MSG 里带出了 4h（错误文案与白名单同源）", "4h" in CRYPTO_SPEC_MSG)

    print("== 3. 负例（白名单没被放成'源侧全集'，也没变成任意值）==")
    expect_bad("crypto:7h 仍拒（拼错周期名报'不支持'而非'数据为空'）",
               lambda: crypto_freq("crypto:7h"), "不支持")
    _native_only = {"3m", "3d", "1w", "1M"}
    ok("源侧原生但**刻意不放行**的周期一个都不在（3m/3d/1w/1M）",
       not (_native_only & set(CRYPTO_FREQS)), sorted(_native_only & set(CRYPTO_FREQS)))
    expect_bad("守卫②：4h 配 freq='day' ⇒ 拒（粒度不一致）",
               lambda: check_crypto_freq_guard("4h", "day"), "不一致")
    expect_bad("守卫②：1d 配 freq='240min' ⇒ 拒",
               lambda: check_crypto_freq_guard("1d", "240min"), "不一致")
    expect_bad("守卫②：映射表漂移 ⇒ 明确报错（不是 KeyError/栈回溯）",
               lambda: check_crypto_freq_guard("9h", "540min"), "漂移")
    expect_bad("loader 只认词表内的名字（'240' 这种半截写法仍拒）",
               lambda: loads(_STRAT % "240"), "CONFIG.freq 非法")

    print("== 4. 源侧常量链（_cryptosrc.py，ast 静态解析）==")
    try:
        c = _src_consts()
        ok("解析出 BINANCE_INTERVALS + INTERVAL_MS",
           set(c) == {"BINANCE_INTERVALS", "INTERVAL_MS"}, sorted(c))
        ok("① ⊆ 源侧 BINANCE_INTERVALS（合法值来自同一个源侧事实）",
           set(CRYPTO_FREQS) <= set(c.get("BINANCE_INTERVALS", {})),
           sorted(set(CRYPTO_FREQS) - set(c.get("BINANCE_INTERVALS", {}))))
        _ms = c.get("INTERVAL_MS", {})
        _diff = [(f, CRYPTO_SPAN_MINUTES[f], _ms.get(f)) for f in CRYPTO_FREQS
                 if _ms.get(f) != CRYPTO_SPAN_MINUTES[f] * 60000]
        ok("② 每个跨度 × 60000 == 源侧 INTERVAL_MS（4h ⇒ 14400000）", not _diff, _diff)
    except Exception as e:  # noqa: BLE001
        ok("源侧常量链可核（ast 解析 _cryptosrc.py）", False,
           f"{type(e).__name__}: {e}（路径：{CRYPTOSRC}）")

    print("== 5. 既有六条周期路径冻结（逐位不变）==")
    _now = {f: (CRYPTO_SPAN_MINUTES.get(f), CRYPTO_WANT_FREQ.get(f)) for f in FROZEN}
    ok("1d/1h/1m/5m/15m/30m 的 (跨度, CONFIG.freq) == 冻结基线",
       _now == FROZEN, {k: (FROZEN[k], _now[k]) for k in FROZEN if _now[k] != FROZEN[k]})

    print()
    print(f"结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
