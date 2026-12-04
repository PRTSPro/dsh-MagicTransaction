# -*- coding: utf-8 -*-
r"""`crypto:` 清单的「逐符号点名」判据（缺陷单 DEF-20261016-06）。

跑法：%PY% E:\A-data\apps\strategy\tests\test_universe_crypto_symbols.py
退出码 0 全过 / 1 有失败（可直接作门禁）。

## 缺陷本体（为什么要有这个判据）
`universe._CRYPTO_RE` 用 `^…$` **整体匹配** ⇒ `crypto:<254 只，含 1 个中文符号>` **整串失配**；
而那个中文符号在库内**真实存在**（实测 `symbol_meta` 里共 **5 个**：币安人生USDT / 哈基米USDT /
我踏马来了USDT / 牛来USDT / 龙虾USDT，都有日线）⇒「按库内符号自动建池」会**随机踩雷**：
同一份脚本换个时段，结果从"跑通"变"整段拒跑"。

## 🔴 旧文案的**假绿陷阱**（本判据的立身之本）
旧文案是 `CONFIG.universe 语法非法：'<整串>'` —— **符号名确实出现在报错里**
（整串回显，254 只清单实测 **2374 字符**），于是 `"币安人生USDT" in str(e)` 这类朴素断言
**恒真**、测不到任何东西（本套件写第一版时就踩了：见 §0 负对照）。
所以三条牙必须同时成立：
  ① **结构化点名**：报错含 `非法符号 ['币安人生USDT']`（是"点名"，不是"碰巧子串"）；
  ② **不回显整串** + 长度上界 ⇒ 这条把旧行为**判红**（显示层一截断就什么都看不出来）；
  ③ **逐符号计数**：`N 个非法符号` + `其余 M 个合法`（调用方据此判断"剔一个还是整串写错"）。

## 边界（刻意保守，别顺手放宽）
- **不放宽字符集**：仍 `[A-Z0-9]{2,20}` —— 符号名会被用于拼路径/文件名（缺陷单 §5 反方考量 3）；
  要放宽是**另一个决策**（§4 的"决策钉子"会在有人悄悄放宽时判红）。
- **fail-closed 不变**：非法符号一个都不放过，**不静默丢弃**（§0 的负对照②钉死）。

## 收尾轮（2026-10-16 · R1/R2/R3，同一缺陷单的**文案与边界**，不动判据）
- **R2**：空项的下一步动作是「删掉多余逗号」（空串没法"剔除"）；空项按**出现处数**计 —— §5b；
- **R1**：单个名字超长 ⇒ 掐头留尾截断 + 长度提示 ⇒ 报错长度**与清单规模解耦**
  （实测：5000 字单 token 旧版 5130 字符 → 现 196；10×5000 字 ⇒ 611，输入却 49926）—— §5b；
- **R3**：计数口径统一为「**符号去重后的个数**、空项按出现处数」，并在文案里**明写** —— §5b。
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

# 🔴 stdout/stderr 强制 UTF-8：本文件判据描述与报错里都有非 GBK 字符（币安人生USDT 等），
# 单独跑时 Windows 管道默认 GBK ⇒ UnicodeEncodeError 会让"真绿"变 rc=1（与 run_all.py 同款处理）。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, r"E:\A-data\apps")

from strategy.errors import BadArgs  # noqa: E402
from strategy.universe import (  # noqa: E402
    _CRYPTO_RE,
    _CRYPTO_SYM_RE,
    crypto_symbols_of,
    resolve,
    validate_universe,
)

PASS = FAIL = 0
SYM = "币安人生USDT"                       # 缺陷单点名的那个（币安真实可交易合约）
CRYPTO_CATALOG = Path(r"E:\A-data\ducklake_crypto_v2\catalog.db")
POOL_254 = Path(r"E:\A-data\工作区\加密知识补齐_20261015\_accept_pool\per_2026H1.py")
OUT = Path(r"E:\A-data\工作区\DEV_symbol修复_20261016\_out")
# 独立 oracle：**故意不复用** universe 的常量与正则（自己写一份字面量），
# 否则"实现改了、判据跟着改"就测不出漂移。
ORACLE = re.compile(r"[A-Z0-9]{2,20}")

#: 报错长度上界（254 只清单）。旧行为 2374 字符 ⇒ 远超；点名后约 150 字符。
MAXLEN = 400


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {detail}")


def _depfail(msg: str) -> int:
    """依赖缺失 = 判据**未执行**（2026-10-21 D2：同 test_ashare_xcheck / test_crypto_xcheck 口径）。

    修复前：§6 前打印 `[SKIP] ducklake_crypto 不存在 —— §6 的库内核对未执行` +
    `return 1 if FAIL else 0` ⇒ 语法段全绿时 **rc=0**，而「5 个非 ASCII 符号在库里真实存在、
    且 `crypto:ALL` 装配路真的收它们」这条**本缺陷单的落点判据**整段消失。
    现口径：默认 **rc=1**；确无该环境的机器须显式置 `ADATA_XCHECK_SKIP=1` 才降级为 SKIP(rc=0)。
    """
    if os.environ.get("ADATA_XCHECK_SKIP") == "1":
        print(f"SKIP（ADATA_XCHECK_SKIP=1 显式降级）：{msg}")
        print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=1")
        return 0
    print(f"FAIL：{msg}")
    print("  这是**判据未执行**，不是通过 —— 修依赖，或显式置 ADATA_XCHECK_SKIP=1")
    print(f"\n结果：PASS={PASS} FAIL={FAIL + 1} SKIP=0")
    return 1


def msg_of(fn) -> str:
    """跑 fn 并把 BadArgs 文案取出来（非 BadArgs = 判据本身有问题，原样暴露）。"""
    try:
        fn()
    except BadArgs as e:
        return str(e)
    except Exception as e:  # noqa: BLE001
        return f"<{type(e).__name__}: {e}>"
    return "<没有抛错>"


def teeth(msg: str, spec: str, bad: list[str], n_ok: int,
          maxlen: int = MAXLEN) -> tuple[bool, bool, bool, bool]:
    """四条牙 → (结构化点名, 逐符号计数, 不回显整串, 长度上界)。

    ⚠️ 点名不能写成 `f"非法符号 [{b!r}]"`（括号紧跟）：多非法时只有**最后一个**名字后面是 `]`，
    那样会把"实现正确"误判成红（本套件首跑踩过）。要求 = **点名标记出现** + 每个名字都出现。
    """
    named = ("非法符号 [" in msg) and bool(bad) and all(f"{b!r}" in msg for b in bad[:10])
    counted = f"{len(bad)} 个非法符号" in msg and f"其余 {n_ok} 个合法" in msg
    not_dumped = spec not in msg
    short = len(msg) <= maxlen
    return named, counted, not_dumped, short


def _syms_254() -> list[str]:
    """缺陷单 §2 那份 254 只池清单（池文件不在时合成同形态：253 ASCII + 1 中文）。"""
    if POOL_254.exists():
        base = POOL_254.read_text(encoding="utf-8")
        head = base.split('"universe": ["crypto:')
        if len(head) >= 2:
            syms = head[1].split('"]')[0].split(",")
            if SYM in syms:
                return syms
    ascii_253 = [f"SYM{i:03d}USDT" for i in range(253)]
    return ascii_253 + [SYM]                                        # 254 = 253 ASCII + 1 中文


def main() -> int:
    print("== 0. 判据自证能红（负对照：旧文案 / 静默丢弃）==")
    syms254 = _syms_254()
    spec254 = "crypto:" + ",".join(syms254)
    bad254 = [s for s in syms254 if not ORACLE.fullmatch(s)]
    ok("负对照前提：清单确实是 254 只、其中 1 个非法",
       len(syms254) == 254 and bad254 == [SYM], (len(syms254), bad254))
    old_msg = (f"CONFIG.universe 语法非法：{spec254!r}"
               "（须 pool:<名> | csv:<路径> | 裸 ts_code 600000.SH | "
               "crypto:BTCUSDT,ETHUSDT | fut:MA2701.CZCE,RB0.SHFE）")
    n, c, d, s = teeth(old_msg, spec254, bad254, len(syms254) - len(bad254))
    ok("负对照①：旧文案（整串回显）必须判红 —— 结构化点名", not n)
    ok("负对照②：旧文案必须判红 —— 不回显整串 + 长度上界", (not d) and (not s),
       f"len={len(old_msg)}")
    ok("负对照③：朴素的 `符号名 in msg` 断言**恒真**（这就是当初的假绿）",
       SYM in old_msg, "若这条不成立，说明负对照本身需要重写")
    ok("负对照④：实现没走「静默丢弃」—— 非法清单必须抛错、不得返回过滤后的集合",
       msg_of(lambda: validate_universe([spec254])).startswith("CONFIG.universe 语法非法"),
       msg_of(lambda: validate_universe([spec254]))[:80])

    print("== 1. 点名（最小合成清单）==")
    spec3 = f"crypto:BTCUSDT,{SYM},ETHUSDT"
    m = msg_of(lambda: validate_universe([spec3]))
    n, c, d, s = teeth(m, spec3, [SYM], 2)
    ok("结构化点名：`非法符号 ['币安人生USDT']`", n, m)
    ok("逐符号计数：`1 个非法符号` + `其余 2 个合法`", c, m)
    ok("不回显整串（spec 不出现在报错里）", d, m)
    ok("报错含既有锚词「语法非法」（不破坏调用方既有匹配）", "语法非法" in m, m)
    ok("报错给出可执行下一步（剔除/ALL 逃生门）", "剔除" in m and "crypto:ALL" in m, m)

    print("== 2. 点名的公开入口：loader / resolve 第一道闸 ==")
    src = ('CONFIG = {"name": "t", "freq": "60min", "period": ["20260101", "20261001"],\n'
           '          "universe": ["crypto:BTCUSDT,%s"]}\n\n'
           'def signals(ctx):\n    return None\n') % SYM
    from strategy.loader import loads  # noqa: PLC0415

    m_l = msg_of(lambda: loads(src, "<inline>"))
    ok("loader（策略加载期）就点名 —— 生产侧遇到的就是这道闸",
       f"非法符号 [{SYM!r}]" in m_l, m_l)
    m_r = msg_of(lambda: resolve([f"crypto:BTCUSDT,{SYM}"], "20260101", "20261001"))
    ok("resolve（回测前解析）也点名（且**在开库之前**抛错）",
       f"非法符号 [{SYM!r}]" in m_r, m_r)

    print("== 3. 真库清单（254 只 × 1 个中文符号）==")
    m = msg_of(lambda: validate_universe([spec254]))
    n, c, d, s = teeth(m, spec254, bad254, 253)
    ok("结构化点名", n, m[:200])
    ok("计数：`1 个非法符号` + `其余 253 个合法`", c, m[:200])
    ok(f"不回显整串且 ≤{MAXLEN} 字符", d and s, f"len={len(m)}")

    print("== 4. 不误伤：全 ASCII 行为逐位不变 + 不放宽字符集（决策钉子）==")
    ok("清单正则原文冻结（未放宽字符集）",
       _CRYPTO_RE.pattern == r"^crypto:([A-Z0-9]{2,20}(?:,[A-Z0-9]{2,20})*)$"
       and _CRYPTO_SYM_RE.pattern == r"^[A-Z0-9]{2,20}$",
       (_CRYPTO_RE.pattern, _CRYPTO_SYM_RE.pattern))
    ascii_specs = ["crypto:BTCUSDT", "crypto:BTCUSDT,ETHUSDT", "crypto:ALL",
                   "crypto:1000PEPEUSDT,1INCHUSDT,0GUSDT", "crypto:A1,B22,CCC333"]
    ok("既有合法规格原样通过（含 crypto:ALL）",
       all(validate_universe([x]) == [x] for x in ascii_specs), ascii_specs)
    ascii253 = [s for s in syms254 if s != SYM]
    specA = "crypto:" + ",".join(ascii253)
    ok("253 只纯 ASCII 清单原样通过（逐位相同）", validate_universe([specA]) == [specA])
    got = crypto_symbols_of([specA])
    ok("提取逐位不变（顺序/内容与输入一致）", got == ascii253, (len(got), got[:3]))
    ok("crypto:ALL 的提取语义不变（= ['ALL']，由数据源现场展开）",
       crypto_symbols_of(["crypto:ALL"]) == ["ALL"])
    ok("其它三类规格不受影响（A 股/期货）",
       validate_universe(["pool:csi300_pit", "600519.SH", "csv:C:/x.csv",
                          "fut:MA2701.CZCE,RB0.SHFE"]) ==
       ["pool:csi300_pit", "600519.SH", "csv:C:/x.csv", "fut:MA2701.CZCE,RB0.SHFE"])
    bad_spec = f"crypto:{SYM}"
    ok("决策钉子：库内中文符号仍被拒（本轮**只做点名、不放宽字符集**）",
       f"非法符号 [{SYM!r}]" in msg_of(lambda: validate_universe([bad_spec])),
       "若将来决定采纳「放宽正则」的更强做法，请**显式**改这条与 §4 的正则冻结")

    print("== 5. 边界：空 / 尾逗号 / 空白 / 多非法（截断显示）/ 去重 ==")
    m = msg_of(lambda: validate_universe(["crypto:"]))
    ok("`crypto:`（空）报「声明为空」且仍含「语法非法」",
       "声明为空" in m and "语法非法" in m, m)
    m = msg_of(lambda: validate_universe(["crypto:BTCUSDT,"]))
    ok("尾逗号 ⇒ 报「空项」+ 动作「删掉多余逗号」（R2：不再点名 ['']、不再说「剔除该符号」）",
       "1 处空项" in m and "删掉多余逗号后重试" in m and "非法符号" not in m
       and "其余 1 个合法" in m, m)
    m = msg_of(lambda: validate_universe(["crypto: BTCUSDT"]))
    ok("前导空格 ⇒ 点名为 ' BTCUSDT'（不做隐式 trim，判定与受理一致）",
       "非法符号 [' BTCUSDT']" in m, m)
    many = [f"坏{i}" for i in range(12)] + ["BTCUSDT"]
    spec_many = "crypto:" + ",".join(many)
    m = msg_of(lambda: validate_universe([spec_many]))
    ok("12 个非法 ⇒ 计数说 12、显示截到 10 并注明「另 2 个未列出」",
       "12 个非法符号" in m and "另 2 个未列出" in m and m.count("'坏") == 10, m)
    ok("多非法时仍不回显整串", spec_many not in m, m)
    m = msg_of(lambda: validate_universe([f"crypto:{SYM},{SYM},BTCUSDT"]))
    ok("同一非法符号重复 ⇒ 点名去重（1 个）", "1 个非法符号" in m and m.count(f"'{SYM}'") == 1, m)

    print("== 5b. 收尾轮 R1/R2/R3（空项动作 / 单名字上限 / 计数口径）==")
    # R2：空项的下一步动作是「删逗号」，不是「剔除该符号」（空串没法剔）
    m = msg_of(lambda: validate_universe(["crypto:BTCUSDT,,ETHUSDT"]))
    ok("R2 连续逗号 ⇒ 1 处空项、合法 2 个", "1 处空项" in m and "其余 2 个合法" in m, m)
    m = msg_of(lambda: validate_universe(["crypto:,BTCUSDT,,,"]))
    ok("R2 空项按**出现处数**计：',BTCUSDT,,,' = 4 处",
       "4 处空项" in m and "其余 1 个合法" in m, m)
    m = msg_of(lambda: validate_universe([f"crypto:BTCUSDT,,{SYM}"]))
    ok("R2 空项与非法符号并存 ⇒ 两件都说 + 动作 =「删逗号 + 剔除」",
       "1 处空项" in m and f"1 个非法符号 ['{SYM}']" in m
       and "删掉多余逗号、剔除上述符号后重试" in m, m)
    # R1：单个名字有上限（旧版 5000 字单 token ⇒ 报错 5130 字符）
    m = msg_of(lambda: validate_universe(["crypto:" + "A" * 5000]))
    ok("R1 5000 字单 token ⇒ 报错 ≤400 字符 + 长度提示 + 掐头留尾",
       len(m) <= 400 and "长 5000 字" in m and "…" in m, f"len={len(m)}")
    worst = "crypto:" + ",".join("B" * 4990 + str(i) for i in range(10))
    m = msg_of(lambda: validate_universe([worst]))
    ok("R1 10 个不同的 5000 字 token（输入 49926 字符）⇒ 报错 ≤700 字符（与输入规模解耦）",
       len(m) <= 700 and "10 个非法符号" in m, f"len={len(m)}")
    ok("R1 短名字不受影响（不截断、不加长度提示）",
       f"非法符号 ['{SYM}']" in msg_of(lambda: validate_universe([f"crypto:{SYM}"])))
    # R3：两种计数同口径（都去重）+ 文案里写明口径
    m = msg_of(lambda: validate_universe([f"crypto:BTCUSDT,BTCUSDT,BTCUSDT,{SYM}"]))
    ok("R3 `BTCUSDT×3 + 1 非法` ⇒ 合法按**去重**计（1 个），不再报 3",
       "1 个非法符号" in m and "其余 1 个合法" in m, m)
    ok("R3 文案写明计数口径（读的人不用猜）", "计数口径 = 符号去重后的个数" in m, m)

    print("== 6. 真库交叉核对（非 ASCII 符号是真的；ALL 路显式跳过并记账，DEF-20261117-05）==")
    if not CRYPTO_CATALOG.exists():
        # 2026-10-21（D2）：原为 `[SKIP] … 库内核对未执行` + `return 1 if FAIL else 0`
        # ⇒ rc=0，本缺陷单最关键的落点判据（真符号存在 + ALL 路装配）静默消失。
        return _depfail(
            f"缺 {CRYPTO_CATALOG} —— §6（非 ASCII 符号真实性 + `crypto:ALL` 装配路）无法执行；"
            f"建库先跑加密日更（`md_tools crypto …` / `scripts\\v2\\落地\\加密日更.py`）")
    _library_check()

    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 1 if FAIL else 0


def _library_check() -> None:
    """库内真实符号集 ⇒ ① 缺陷不是脏数据（5 个真合约）；② `crypto:ALL` 装配路真的收它们。"""
    import duckdb  # noqa: PLC0415

    from strategy import dblink  # noqa: PLC0415
    from strategy.sources import materialize_bars_crypto  # noqa: PLC0415

    con = duckdb.connect(":memory:")
    con.execute("SET threads=2; SET memory_limit='2GB'")
    try:
        dblink.attach_crypto(con)
        all_syms = [r[0] for r in con.execute(
            "SELECT symbol FROM crypto.symbol_meta ORDER BY 1").fetchall()]
    finally:
        con.close()
    bad = [s for s in all_syms if not ORACLE.fullmatch(s)]
    ok("库内确有非 ASCII 符号（不是脏数据，是真合约）",
       SYM in bad and len(bad) >= 1, f"共 {len(bad)} 个：{bad}")
    m = msg_of(lambda: validate_universe(["crypto:" + ",".join(all_syms)]))
    n, c, d, s = teeth(m, "crypto:" + ",".join(all_syms), bad,
                       len(all_syms) - len(bad))
    ok(f"全池 {len(all_syms)} 只 ⇒ 点名全部非法符号并逐个报出名字",
       n and c and s, m[:240])

    # `crypto:ALL` = 全池逃生门：由 sources 现场展开（不经字符集正则）
    class _S:
        config = {"period": ["20261001", "20261015"], "universe": ["crypto:ALL"]}

    bars, meta = materialize_bars_crypto(_S(), OUT, freq="1d")
    import pandas as pd  # noqa: PLC0415

    df = pd.read_parquet(bars)
    got = set(df["ts_code"].unique())
    # 🔴 DEF-20261117-05（2026-11-30，老板批「A全按推荐」第①步）：这 5 只非 ASCII 标的
    # **不再进 ALL 装配**（它们没有 D-MMR 档位覆盖，进池会把整轮打停 rc=3）——但**必须显式记账**：
    # meta 里点名 + 计数，且 bars 里真的没有它们。⚠️ 这是"多一条可见的跳过"，不是放宽：
    # D-MMR 的 fail-closed 一字未改（跳过 = 不进本轮，不是"未覆盖也硬算"）。
    _sk = meta.get("symbol_charset_skipped") or {}
    ok("crypto:ALL 装配把非 ASCII 符号**显式跳过并记账**（D-MMR 一字未改）",
       sorted(_sk.get("symbols") or []) == sorted(set(bad))
       and _sk.get("reason") == "symbol_charset_unsupported"
       and not (set(bad) & got),
       f"skip={_sk.get('symbols')}；进 bars 的={sorted(set(bad) & got)}；装配 {meta.get('codes')} 只")
    ok("装配 meta 自报符号数一致", meta["codes"] == len(got), (meta["codes"], len(got)))


if __name__ == "__main__":
    sys.exit(main())
