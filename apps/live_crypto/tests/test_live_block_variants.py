# -*- coding: utf-8 -*-
r"""test_live_block_variants.py —— 同骨架策略变体的 `CONFIG.live` 块回归（2026-11-17 事故）。

跑法：`%PY% apps\live_crypto\tests\test_live_block_variants.py`
（`run_all.py` 自动 glob `test_*.py` ⇒ 门禁「加密实盘测试」域自动拉起。）

## 事故经过（老板 2026-11-17 截图）

仪表台「实盘 · 加密」切到当天新建的 2x 定档变体 `crypto_bear_rally_fade_4h_d1_2x`，
每一轮都显示「未计算（UNSUPPORTED_UNIVERSE）」：

    策略 CONFIG.universe='crypto:ALL' 声明了全池 ALL；实盘 magic 引擎不支持全池解析 …

根因：`intraday.load_spec()` 只读**本文件**的 `CONFIG.live`，**不会继承**父策略的 live 块。
1x 父策略 `crypto_bear_rally_fade_4h.py` 2026-11-16 已补 44 只显式清单；
2x 变体（同骨架、只改参数）17:33 新建时没带 ⇒ 实盘按设计 fail-closed 拒绝全池。

这不是"可以被判据放过的显示问题"：monitor 报 UNSUPPORTED_UNIVERSE 是**诚实**的
（`apps\live_crypto\MONITOR.md` §1：全池不可执行、不能自愈），修法只能是**给变体自己补 live 块**，
或做「全池实盘化」专项。本文件锁住前者的结构性前提。

## 判据取向（把哪一处改回去会红）

| 用例 | 把哪一处改回去会红 |
|:--|:--|
| `T0_family_not_empty` | 家族 glob 断/改名 ⇒ 一只都没判（防空扫假绿） |
| `T1_each_variant_parses` | 新变体不带 `live` 块 / 把 `live.symbols` 写回 `crypto:ALL` ⇒ 抛 UnsupportedUniverse |
| `T2_warmup_declared` | `live.warmup_bars` 被删/写小（<2400）⇒ 实盘窗口不够 `rn>=2400` |
| `T3_same_snapshot` | 1x 与 2x 的实盘清单漂移（刷新快照只改了父文件） |
| `T4_symbols_hygiene` | 串里混入通配符 / 重复 / 非 USDT 标的 |
| `T5_mutation_proof` | 删掉 live 块后不再抛 ⇒ 说明 T1 是自指、抓不住事故（变异实证） |
"""
from __future__ import annotations

import re
import sys
import tempfile
from pathlib import Path

_REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_REPO))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from apps.live_crypto.intraday import UnsupportedUniverse, load_spec  # noqa: E402

STRAT_DIR = _REPO / "apps" / "strategy" / "examples" / "crypto"
FAMILY_GLOB = "crypto_bear_rally_fade_4h*.py"
MIN_SYMBOLS = 40
MIN_WARMUP = 2400

PASS = FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}" + (f" —— {detail}" if detail else ""))


def _family() -> list[Path]:
    # 2026-11-22 家族布局：`crypto_bear_rally_fade_4h*.py` 现在可能在家族根或 versions/
    return sorted(STRAT_DIR.rglob(FAMILY_GLOB))


# ────────────────────────── T0 家族非空 ──────────────────────────

def t0_family_not_empty() -> None:
    """T0：家族至少两只（1x 父 + 2x 定档）；否则本文件等于没测东西。"""
    files = _family()
    check("T0.1 家族文件数 >= 2", len(files) >= 2, f"实际 {[p.name for p in files]}")
    for p in files:
        check(f"T0.2 文件存在 {p.name}", p.is_file())


# ────────────────────────── T1/T2/T4 每个变体都自足 ──────────────────────────

def t1_each_variant_parses() -> None:
    """T1：每个变体都能被 `load_spec` 解析成**显式标的清单**（不许落到全池拒绝分支）。"""
    for p in _family():
        try:
            spec = load_spec(str(p))
        except UnsupportedUniverse as e:                          # 事故重现
            check(f"T1 {p.name} 不再报 UNSUPPORTED_UNIVERSE", False, str(e)[:160])
            continue
        except Exception as e:                                    # noqa: BLE001
            check(f"T1 {p.name} load_spec 成功", False, f"{type(e).__name__}: {e}")
            continue
        syms = list(spec.get("symbols") or [])
        check(f"T1 {p.name} symbols 非空且 >= {MIN_SYMBOLS} 只", len(syms) >= MIN_SYMBOLS,
              f"实际 {len(syms)}")
        check(f"T1 {p.name} interval = 4h", spec.get("interval") == "4h", spec.get("interval"))
        check(f"T1 {p.name} 走 target_weight 口径", spec.get("mode") == "target_weight",
              spec.get("mode"))


def t2_warmup_declared() -> None:
    """T2：`live.warmup_bars` 必须 >= 2400（策略 `min_bars=2400` 的实盘窗口前提）。"""
    for p in _family():
        spec = load_spec(str(p))
        wb = int(spec.get("warmup_bars") or 0)
        check(f"T2 {p.name} warmup_bars >= {MIN_WARMUP}", wb >= MIN_WARMUP, f"实际 {wb}")


def t3_same_snapshot() -> None:
    """T3：同骨架变体的实盘清单必须是**同一快照**（否则界面按策略切来切去标的会跳变）。"""
    specs = [load_spec(str(p)) for p in _family()]
    if len(specs) < 2:
        check("T3 至少两只可对比", False, "家族不足 2 只")
        return
    base = set(specs[0]["symbols"])
    for p, s in zip(_family()[1:], specs[1:]):
        cur = set(s["symbols"])
        check(f"T3 {p.name} 与基准同串", cur == base,
              f"仅基准有 {sorted(base - cur)[:5]}；仅本文件有 {sorted(cur - base)[:5]}")
        check(f"T3 {p.name} warmup 同值", s.get("warmup_bars") == specs[0].get("warmup_bars"),
              f"{s.get('warmup_bars')} vs {specs[0].get('warmup_bars')}")


def t4_symbols_hygiene() -> None:
    """T4：清单卫生 —— 无通配符、无重复、全大写 USDT 永续形态。"""
    for p in _family():
        syms = list(load_spec(str(p)).get("symbols") or [])
        wild = [s for s in syms if str(s).upper() in ("ALL", "*")]
        check(f"T4 {p.name} 无通配符", not wild, f"{wild}")
        check(f"T4 {p.name} 无重复", len(syms) == len(set(syms)),
              f"{len(syms)} vs {len(set(syms))}")
        bad = [s for s in syms if not re.fullmatch(r"[A-Z0-9]+USDT", str(s))]
        check(f"T4 {p.name} 形态全为 <BASE>USDT 大写", not bad, f"{bad[:5]}")


# ────────────────────────── T5 变异实证 ──────────────────────────

_LIVE_BLOCK = re.compile(r'\n[ \t]*"live"[ \t]*:[ \t]*\{.*?\n[ \t]*\},', re.S)


def t5_mutation_proof() -> None:
    """T5：把 live 块删掉必须**立刻**回到 UNSUPPORTED_UNIVERSE —— 证明 T1 能变红（变异实证）。

    怎么变红：`load_spec` 的全池检查被删/被绕过 ⇒ 变异样本不再抛，T5 红。
    """
    files = _family()
    txt = files[-1].read_text(encoding="utf-8")
    mut, n = _LIVE_BLOCK.subn("\n", txt, count=1)
    check("T5.1 变异样本确实删掉了 live 块", n == 1, f"替换次数 {n}")
    check("T5.2 变异样本仍声明 crypto:ALL", '"crypto:ALL"' in mut, "universe 被误删")
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "mutant.py"
        p.write_text(mut, encoding="utf-8")
        try:
            spec = load_spec(str(p))
            ok = False
            detail = f"未抛异常，返回 symbols={spec.get('symbols')!r}"
        except UnsupportedUniverse as e:
            ok = getattr(e, "code", None) == "UNSUPPORTED_UNIVERSE"
            detail = f"code={getattr(e, 'code', None)!r}"
        except Exception as e:                                    # noqa: BLE001
            ok = False
            detail = f"{type(e).__name__}: {e}"
    check("T5.3 删掉 live 块 ⇒ 回到 UNSUPPORTED_UNIVERSE", ok, detail)


def main() -> int:
    print("test_live_block_variants —— 同骨架变体的 CONFIG.live 块回归")
    t0_family_not_empty()
    t1_each_variant_parses()
    t2_warmup_declared()
    t3_same_snapshot()
    t4_symbols_hygiene()
    t5_mutation_proof()
    print(f"\n{PASS} passed, {FAIL} failed")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
