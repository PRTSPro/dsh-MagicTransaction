# -*- coding: utf-8 -*-
r"""**判域探针 + 加密旗标守卫**的失败模式钉子（缺陷单 DEF-20261025-06）。

跑法：%PY% E:\A-data\apps\strategy\tests\test_domain_probe_gate.py
退出码 0 全过 / 1 有失败（可直接作门禁）。

## 病灶（一句话）

`strategy backtest` 在**判域之前**要定下"本轮生效数据源"，而策略 CONFIG 是现读的 ——
原实现 `except Exception: _eff_bars_for_domain = "lake"` **把策略自身的校验错一起吞了**：

    universe 里混了库内真实存在的非 ASCII 合约（`牛来USDT`；老板 2026-10-25 口径：中文命名正常）
      → loader 本会点名「非法符号 ['牛来USDT']」
      → 探针吞掉 → 数据源判成 "lake"（域=ashare）
      → 加密旗标守卫报「['--taker-rate'] 只对加密域生效 …（域=ashare）」
      → **排查方向被带到 --market/--taker-rate，真实原因一个字没提**（出单现场为此多花两轮）

## 四条牙（缺一条这个套件就白写）

- **§0 负对照**：旧写法（全吞）必须**真的**产出那条误导性文案 —— 否则 §1/§3 测不到东西；
- **§1** `probe_bars_for_domain`：`BadArgs` 上抛、其余异常回落 `"lake"`、显式 `--bars` 优先且不读策略；
- **§2** `crypto_flags_domain_error`：`market=="crypto"` 时文案指向**数据源配错**（并明说与 universe 无关），
  其余情形保持原口径（不误伤"确实不是加密策略"的用法）；
- **§3 端到端**：真跑一次 `python -m strategy backtest`，断言 rc=2 + 点名 `牛来USDT` + **不含「域=ashare」**；
  反例（去掉那个符号）不得再出「非法符号」—— 证明这条拒跑是**因为那个标的**，不是因为解析器爱报错；
- **§4 回退钉子**：`cli.py` 的判域探针块里 `except BadArgs: raise` 必须存在且**先于**
  `except Exception`（这就是本单的修复本体，源码级钉住防回退）。

⚠️ **本套件不校验"标的合法性"**：中文命名在加密域是正常现象，按字符集判非法会误杀库里
真实合约 —— 那半边由 `test_universe_crypto_symbols.py` 钉（它钉的是「逐符号点名」，不是「只许 ASCII」）。
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

APP = Path(__file__).resolve().parents[2]   # <仓根>/apps（不写死盘符：门禁「跨盘一致性」D1）
sys.path.insert(0, str(APP))

from strategy.errors import BadArgs  # noqa: E402
from strategy.sources import (  # noqa: E402
    crypto_flags_domain_error,
    probe_bars_for_domain,
)

PASS = FAIL = 0
SYM = "牛来USDT"          # 库内真实存在的非 ASCII 合约（crypto.symbol_meta 实测 5 个之一）
CLI = APP / "strategy" / "cli.py"
FLAGS = ["--taker-rate", "--slippage"]

#: 策略源码模板：可变部分是 universe。`signals()` 写一条最朴素的目标方向 SQL，
#: 让"能过 universe 闸"的那一支真的走到后面的环节（而不是靠"更早的别的错"蒙混过关）。
STRAT_TMPL = '''# -*- coding: utf-8 -*-
"""判域探针夹具（由 tests/test_domain_probe_gate.py 生成，勿手工编辑）。"""
CONFIG = {{
    "name": "probe_gate_fixture",
    "market": "crypto",
    "freq": "day",
    "bars": "crypto:1d",
    "universe": ["crypto:{universe}"],
    "period": ["20240201", "20240210"],
    "params": {{"warmup": 1}},
}}

REQUIRES = {{"bars": "crypto:1d", "warmup_bars": 1}}


def signals(ctx):
    return """
    SELECT ts_code, time, 1 AS signal, 1.0 AS leverage
    FROM bars
    """


def manage(ctx):
    return None
'''


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {detail}")


def _old_probe(bars_arg: str, config_getter) -> str:
    """**修前实现**（原样复刻 cli.py 的旧代码）—— §0 的负对照基准。

    ⚠️ 故意**不 import** 生产实现：这份副本就是"旧写法"的判据本体，两边不许共享代码，
    否则"实现改了、负对照跟着改"就测不出退化。
    """
    b = (bars_arg or "").strip()
    if not b:
        try:
            b = str((config_getter().config or {}).get("bars") or "lake")
        except Exception:                    # noqa: BLE001 —— 旧写法：什么都吞
            b = "lake"
    return b


#: 修前那句误导性文案（照抄缺陷单 §1，用于证明"旧路径真的会这么说"）
def _old_guard_msg(bars_spec: str) -> str:
    return (f"{FLAGS} 只对加密域（--market crypto）生效；本轮生效数据源是 {bars_spec!r}"
            f"（域=ashare） ⇒ 传了也不会被读（拒绝静默忽略）。")


class _Strat:
    """最小 LoadedStrategy 替身（只有 `.config`）。"""

    def __init__(self, cfg: dict) -> None:
        self.config = cfg


def _bad_universe_getter():
    """模拟 `loader.load(strategy)`：**读策略文件这一步**就抛 BadArgs（universe 有非法符号）。

    ⚠️ 抛点在 getter **内部**（与生产实现一致：`_load_probe0(strategy)` 本身就是抛点），
    不是"返回一个再抛的对象" —— 否则测的就不是"吞异常"这条路径了（第一版就写成那样，
    被 §0 自己的『旧实现吞成 lake』咬出来：吞的是 TypeError 而非 BadArgs）。
    """
    def _g():
        raise BadArgs(f"CONFIG.universe 语法非法（crypto 清单）：1 个非法符号 ['{SYM}'] "
                      f"；其余 1 个合法（计数口径 = 符号去重后的个数）。"
                      f"处置：…… 或改用 `crypto:ALL`")
    return _g


def _run_backtest(strategy: Path, extra: list[str]) -> subprocess.CompletedProcess:
    """真跑一次 CLI（这就是用户手上那条命令）。"""
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    cmd = [sys.executable, "-m", "strategy", "backtest", "--strategy", str(strategy),
           "--start", "20240201", "--end", "20240210", "--json", "--no-report"] + extra
    return subprocess.run(cmd, cwd=str(APP), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=env, timeout=600)


def main() -> int:
    print("== 0. 负对照：旧写法（except Exception 全吞）必须判红 ==")
    old_bars = _old_probe("", _bad_universe_getter())
    ok("旧写法把策略自身的 BadArgs 吞成 'lake'（这就是退化成 ashare 的那一步）",
       old_bars == "lake", old_bars)
    old_msg = _old_guard_msg(old_bars)
    ok("负对照①：旧路径的文案确实说「域=ashare」（白纸黑字，不是推断）",
       "域=ashare" in old_msg, old_msg[:120])
    ok("负对照②：旧路径的文案**一个字节都没提**那个非法标的",
       SYM not in old_msg and "非法符号" not in old_msg, old_msg[:120])
    # 同一输入喂新实现 ⇒ 必须抛（这一条是 §3 端到端能红的根）
    try:
        probe_bars_for_domain("", _bad_universe_getter())
        ok("新实现面对同一输入抛 BadArgs", False, "没有抛（说明修复被回退了）")
    except BadArgs as e:
        ok("新实现面对同一输入抛 BadArgs（点名非法符号）", SYM in str(e), str(e)[:120])
    except Exception as e:                   # noqa: BLE001
        ok("新实现抛的是 BadArgs（不是别的异常类型）", False, f"{type(e).__name__}: {e}")

    print("== 1. probe_bars_for_domain：优先级 / 上抛 / 兜底 ==")
    ok("显式 --bars 优先（且**不读**策略文件：getter 一次都没被调）",
       probe_bars_for_domain("crypto:5m", _bad_universe_getter()) == "crypto:5m")
    ok("CONFIG.bars 生效（裸 bars 名不在这里改写）",
       probe_bars_for_domain("", lambda: {"bars": "crypto:1d"}) == "crypto:1d")
    ok("CONFIG 没有 bars ⇒ 'lake'（缺省域声明同源）",
       probe_bars_for_domain("", lambda: {}) == "lake")
    ok("CONFIG.bars 为空串 ⇒ 'lake'（空值不当数据源）",
       probe_bars_for_domain("", lambda: {"bars": ""}) == "lake")

    def _boom() -> dict:
        raise RuntimeError("策略文件读不了（模拟 IO 故障）")

    ok("**非** BadArgs 的异常仍回落 'lake'（既有兜底不变）",
       probe_bars_for_domain("", _boom) == "lake")

    print("== 2. crypto_flags_domain_error：按真因分叉（不改判域结果） ==")
    ok("真加密域 ⇒ 无措（None）", crypto_flags_domain_error("crypto:1d", "crypto", FLAGS) is None)
    ok("非加密域 + market=crypto ⇒ 明确「**数据源配错**」并指路 --bars crypto",
       (lambda m: m is not None and "数据源配错" in m and "--bars crypto" in m)(
           crypto_flags_domain_error("lake", "crypto", FLAGS)),
       crypto_flags_domain_error("lake", "crypto", FLAGS))
    ok("同一条文案明说「与 universe 里的标的名无关」（本单的原始误判点）",
       "无关" in (crypto_flags_domain_error("lake", "crypto", FLAGS) or ""))
    ok("非加密域 + market 不是 crypto ⇒ 保持原口径（不误伤：确实不是加密策略）",
       (lambda m: m is not None and "只对加密域" in m and "数据源配错" not in m)(
           crypto_flags_domain_error("lake", "ashare", FLAGS)),
       crypto_flags_domain_error("lake", "ashare", FLAGS))
    ok("market 大小写/空白不影响分叉",
       "数据源配错" in (crypto_flags_domain_error("lake", " CRYPTO ", FLAGS) or ""))

    print("== 3. 端到端：universe 含非 ASCII 标的 ⇒ 点名，不许退化到 ashare ==")
    with tempfile.TemporaryDirectory(prefix="_adata_probe_gate_") as td:
        bad = Path(td) / "bad_universe.py"
        bad.write_text(STRAT_TMPL.format(universe=f"BTCUSDT,{SYM}"), encoding="utf-8")
        r = _run_backtest(bad, FLAGS)
        blob = (r.stdout or "") + (r.stderr or "")
        ok("rc=2（参数/输入错，不是内部错 3）", r.returncode == 2, f"rc={r.returncode}")
        ok(f"message 点名非法标的 {SYM}", SYM in blob, blob[-400:])
        ok("message 含「非法符号」（结构化点名，不是碰巧回显整串）", "非法符号" in blob, blob[-400:])
        ok("🔴 **不再出现**「域=ashare」这类误导性限定", "域=ashare" not in blob, blob[-400:])
        ok("也不再把锅甩给加密旗标（不出现「只对加密域」）", "只对加密域" not in blob, blob[-400:])

        good = Path(td) / "good_universe.py"
        good.write_text(STRAT_TMPL.format(universe="BTCUSDT,ETHUSDT"), encoding="utf-8")
        r2 = _run_backtest(good, FLAGS)
        blob2 = (r2.stdout or "") + (r2.stderr or "")
        ok("反例：同一策略只把该标的换成合法符号 ⇒ **不再**报「非法符号」（证明 rc=2 起因确实是它）",
           "非法符号" not in blob2 and SYM not in blob2, blob2[-300:])

    print("== 4. 回退钉子：判域探针必须上抛 BadArgs（形态可迁移，语义不许回退） ==")
    # 2026-10-27（Lead 合并 `cli_补丁` ①②后）：判据从 cli 的**内联写法**搬到了**单一来源**
    # `sources.probe_bars_for_domain`。⇒ 本节按"两种合法形态"判，**只判语义**：
    #   · 新形态：cli 调 `probe_bars_for_domain(...)` ⇒ 顺序钉子落在 sources 那个函数里；
    #   · 旧形态：cli 内联 try/except ⇒ 顺序钉子落在 cli 的探针块里。
    # 两种都不许出现"只有 `except Exception` 全吞"的那一种（那就是本单的病灶）。
    src = CLI.read_text(encoding="utf-8", errors="replace")
    _uses_helper = "probe_bars_for_domain" in src
    ok("cli 的判域走**单一来源**（`sources.probe_bars_for_domain` 或内联上抛，二选一）",
       _uses_helper or "except BadArgs:" in src, "既没调 helper 也没有 except BadArgs")
    if _uses_helper:
        _src2 = (APP / "strategy" / "sources.py").read_text(
            encoding="utf-8", errors="replace")
        # 只看**代码**：函数 docstring 里为了讲清病灶，原文引过旧的 `except Exception` 写法，
        # 不剥掉会让"顺序钉子"读到 docstring 的那一处（第一版就踩了：bad=111867 > all=110947）。
        _mfn = re.search(r"def probe_bars_for_domain\(.*?(?=\ndef |\Z)", _src2, re.S)
        _blk = re.sub(r'r?""".*?"""', "", _mfn.group(0), flags=re.S) if _mfn else ""
        ok("能定位 `sources.probe_bars_for_domain` 的代码体", bool(_blk), _mfn is None)
        _i_bad = _blk.find("except BadArgs:")
        _i_all = _blk.find("except Exception:")
        ok("单一来源里 `except BadArgs: raise` 在（本单的修复本体）", _i_bad > 0, _blk[-260:])
        ok("且它**先于** `except Exception`（顺序反了 = 又被全吞）",
           0 < _i_bad < _i_all, (_i_bad, _i_all))
        ok("cli 不再自带第二份探针实现（同一策略两处实现 = 漂移源）",
           "_eff_bars_for_domain = (strs[\"--bars\"] or \"\").strip()" not in src)
    else:
        m = re.search(r"_eff_bars_for_domain = \(strs\[\"--bars\"\].*?\n(?=    fill_mode = )",
                      src, re.S)
        ok("能定位到判域探针块（源码结构没大改）", m is not None)
        blk = m.group(0) if m else ""
        _i_bad = blk.find("except BadArgs:")
        _i_all = blk.find("except Exception:")
        ok("探针块里有 `except BadArgs: raise`（本单的修复本体）", _i_bad >= 0, blk[:200])
        ok("且它**先于** `except Exception`（顺序反了 = 又被全吞）",
           0 <= _i_bad < _i_all if _i_all >= 0 else _i_bad >= 0, (_i_bad, _i_all))
    ok("🔴 那条**确切的**病灶写法不在树上（`except Exception` 之后直接 `_eff_bars_for_domain = \"lake\"`）",
       not re.search(r"except Exception:[^\n]*\n\s+_eff_bars_for_domain = \"lake\"", src),
       "有人在 cli 里把它改回去了")

    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
