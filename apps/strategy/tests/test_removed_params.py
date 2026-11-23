# -*- coding: utf-8 -*-
r"""已移除的**定仓参数键** —— 策略文件里再写就判红（REQ-20261105-24）。

跑法：`%PY% E:\A-data\apps\strategy\tests\test_removed_params.py`

## 缺陷原形（一句话）

2026-11-02 `812d6ed` 从引擎删掉 `notional_lev`（老板裁决 A：它名字里有 "lev" 却**不是杠杆**，
是 `weight` 的乘数），Python 侧同步 **fail-closed**（`pipeline.py` + `runner.check_sizing_params`）。
但仓里 **4 个加密策略文件**仍写着 `notional_lev` ⇒ 它们从那天起**一次都跑不起来**（`[bad_args]`），
直到 2026-11-05 一个生产任务撞上才发现（`crypto_trend_daily_v3` 1h 迁移）。
潜伏 3 天，损失的是一条业务任务的时间，而不是一次红。

## 为什么此前没有任何判据会红（三个口子，逐条实测）

1. `scripts\v2\质检\策略死参数.py` 的 `ENGINE_READ` 白名单里**登记着** `"notional_lev"`（"引擎会读"）
   ⇒ 即使某个策略只剩声明一处，也被当成"引擎会消费"而**不算死参数**；
2. 门禁「策略契约」域的四段（契约自检 / 决策转订单抽样 / converge 单一来源 / 自包含）
   **一段都不看 `CONFIG["params"]` 的键是否还存在**；
3. `apps\strategy\tests\` 连一个"扫 examples 的静态用例"都没有 —— 唯一的拦截点是
   **跑起来那一刻**的 fail-closed ⇒ **发现成本 = 一条业务任务被卡住**。

## 本文件钉住的判据（每条都带"能变红"的自证）

① **扫面**：`examples\**\*.py` 的 `CONFIG["params"]` 键 ∩ `REMOVED` **必须为空**
   （`CONFIG = {... "params": {...}}` 与 `CONFIG["params"] = {...}` 两种写法都扫）；
② **反证①会红**：合成源码里写回该键 ⇒ 扫描器必须点名（不点名 = 判据失灵）；
③ **负对照**：合法键（`weight` / `leverage` / `frac`）**不许**被误判（一刀切比没有判据更坏）；
④ **守卫仍在**：对每个登记键，`runner.check_sizing_params` 必须 `BadArgs` 且文案含「移除」
   —— 反向兜底：哪天引擎把能力加回来而这条登记没摘，本用例就红，逼人回来改登记；
⑤ **管线守卫仍在**（静态钉）：`pipeline.py` 里仍有 `_crypto_opt("<键>")` 且那一段在 `raise BadArgs`；
⑥ **白名单不再撒谎**：`策略死参数.py` 的 `ENGINE_READ` 里**不许**再出现已移除的键
   （它就是当年把这条缺陷藏起来的口子之一）。
"""
from __future__ import annotations

import ast
import importlib.util
import sys
import types
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

_ROOT = Path(__file__).resolve().parents[3]            # E:\A-data
sys.path.insert(0, str(_ROOT / "apps"))

from strategy.errors import BadArgs                    # noqa: E402
from strategy.runner import check_sizing_params        # noqa: E402

PASS = FAIL = SKIP = 0

EXAMPLES = _ROOT / "apps" / "strategy" / "examples"
PIPELINE = _ROOT / "apps" / "strategy" / "pipeline.py"
DEAD_PARAMS = _ROOT / "scripts" / "v2" / "质检" / "策略死参数.py"

#: ★★ **单一来源**：已移除的定仓键 →（移除日, 它到底是什么, 迁移怎么走）。
#: 新增一条登记之前，先确认 `pipeline.py` / `runner.py` 的 fail-closed 真的拒它（④ 会替你把关）。
REMOVED: dict[str, tuple[str, str, str]] = {
    "notional_lev": (
        "2026-11-02",
        "不是杠杆，是 `weight` 的乘数（老板裁决 A）",
        "① `weight` 直接写目标名义倍数；② 或 `frac` + `leverage`",
    ),
}


# ───────────────────────────── 扫描器（① 的实现） ─────────────────────────────
def params_keys(tree: ast.AST) -> list[str]:
    """取 `CONFIG["params"]` 的键名：`CONFIG = {…"params": {…}}` 与 `CONFIG["params"] = {…}` 两种写法。"""
    keys: list[str] = []

    def from_dict(node: ast.AST) -> None:
        if not isinstance(node, ast.Dict):
            return
        for kk in node.keys:
            if isinstance(kk, ast.Constant) and isinstance(kk.value, str):
                keys.append(kk.value)

    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Subscript):
                    sl = t.slice
                    if isinstance(sl, ast.Constant) and sl.value == "params":
                        from_dict(node.value)
                elif isinstance(t, ast.Name) and t.id == "CONFIG":
                    if isinstance(node.value, ast.Dict):
                        for k, v in zip(node.value.keys, node.value.values):
                            if isinstance(k, ast.Constant) and k.value == "params":
                                from_dict(v)
    return keys


def scan(src_by_name: dict[str, str], removed: dict[str, tuple[str, str, str]] | None = None
         ) -> list[str]:
    """返回 `["文件名:键", …]` —— 空列表 = 干净。语法错误也点名（别静默跳过）。"""
    removed = REMOVED if removed is None else removed
    out: list[str] = []
    for name, src in sorted(src_by_name.items()):
        try:
            tree = ast.parse(src)
        except SyntaxError as e:                       # 语法错也是问题，别当"没问题"
            out.append(f"{name}:<SyntaxError {e.msg}>")
            continue
        for k in params_keys(tree):
            if k in removed:
                out.append(f"{name}:{k}")
    return out


def read_examples() -> dict[str, str]:
    """真实扫面：`examples/**/*.py`（含分域目录；排除 `__pycache__`）。"""
    if not EXAMPLES.exists():                          # pragma: no cover - 结构被改名就红
        return {}
    return {str(p.relative_to(EXAMPLES)).replace("\\", "/"): p.read_text(encoding="utf-8")
            for p in sorted(EXAMPLES.rglob("*.py")) if "__pycache__" not in p.parts}


# ───────────────────────────── 断言小工具 ─────────────────────────────
def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}" + (f"  —— {detail}" if detail != "" else ""))


def main() -> int:
    # ── ① 真实扫面：策略文件里不许再出现已移除的键 ─────────────────────────
    srcs = read_examples()
    ok("① 扫面非空（examples 下确实有策略文件；空扫=假绿）", len(srcs) > 0, len(srcs))
    findings = scan(srcs)
    ok("① `examples/**/*.py` 的 CONFIG.params 里**没有**已移除的键", not findings, findings)

    # 4 个曾被卡住的加密策略必须在扫面里（防止"目录改名 ⇒ 扫了个寂寞"）。
    # 2026-11-22：策略库改成家族目录（`crypto/<家族>/<name>.py`），所以按**文件名**匹配 ——
    # 别再写死 `crypto/<name>.py`：那样一迁目录就假红（迁移当天实测 4 条 FAIL），
    # 而且下次再分目录还会红。判据要的是"这个策略确实被扫到了"，不是"它躺在哪一层"。
    for stem in ("crypto_panic_rev_1m_2layer", "crypto_panic_rev_5m",
                 "crypto_panic_rev_5m_2layer", "crypto_trend_daily_v3"):
        hit = [k for k in srcs if k.rsplit("/", 1)[-1] == f"{stem}.py"]
        ok(f"① 扫面覆盖 {stem}（按文件名匹配，家族目录迁移不失效）", len(hit) == 1, hit)

    # ── ② 反证①：写回该键必须被点名（不自证 = 判据可能已失灵）──────────────
    bad_src = ('CONFIG = {\n    "name": "x",\n    "params": {\n'
               '        "weight": 0.1875,\n        "notional_lev": 1.0,\n    },\n}\n')
    ok('② 反证：`CONFIG = {…"params": {"notional_lev": 1.0}}` 必须被抓',
       scan({"syn_bad.py": bad_src}) == ["syn_bad.py:notional_lev"],
       scan({"syn_bad.py": bad_src}))
    bad_src2 = 'CONFIG = {}\nCONFIG["params"] = {"notional_lev": 1.25}\n'
    ok("② 反证：`CONFIG[\"params\"] = {…}` 写法同样被抓",
       scan({"syn_bad2.py": bad_src2}) == ["syn_bad2.py:notional_lev"],
       scan({"syn_bad2.py": bad_src2}))
    ok("② 反证：语法坏文件必须点名（不许静默跳过）",
       bool(scan({"syn_syntax.py": "CONFIG = {oops\n"})),
       scan({"syn_syntax.py": "CONFIG = {oops\n"}))

    # ── ③ 负对照：合法键不许被误判 ────────────────────────────────────────
    good_src = ('CONFIG = {"params": {"weight": 0.1875, "leverage": 2, "frac": 0.09,\n'
                '                       "max_positions": 6, "leverage_brackets": "x.json"}}\n')
    ok("③ 负对照：合法键（weight/leverage/frac/…）不被误判", not scan({"syn_ok.py": good_src}),
       scan({"syn_ok.py": good_src}))

    # ── ④ 守卫仍在：登记键必须真的被 runner 拒跑（防"登记腐坏"）──────────────
    def _cfg(**params: object) -> object:
        c = types.SimpleNamespace()
        c.config = {"universe": ["crypto:BTCUSDT"], "params": params}
        return c

    for key, (day, what, mig) in REMOVED.items():
        try:
            check_sizing_params(_cfg(**{key: 1.25}))
        except BadArgs as e:
            msg = str(e)
            ok(f"④ `{key}` 仍被 fail-closed 拒跑，且文案含「移除」+ 日期 {day}",
               ("移除" in msg) and (day in msg), msg[:120])
            ok(f"④ `{key}` 的拒跑文案给出迁移指引", "weight" in msg and "frac" in msg, msg[:160])
        except Exception as e:                          # noqa: BLE001
            ok(f"④ `{key}` 必须抛 BadArgs（得到 {type(e).__name__}）", False, str(e)[:120])
        else:
            ok(f"④ `{key}` 必须被拒跑（没抛异常 = 引擎已偷偷接受它）", False)

    # 负对照：干净配置不许被拒（否则④是自证式通过）
    try:
        check_sizing_params(_cfg(weight=0.1875, leverage=2))
        ok("④ 负对照：合法定仓配置不被拒跑", True)
    except Exception as e:                              # noqa: BLE001
        ok("④ 负对照：合法定仓配置不被拒跑", False, str(e)[:120])

    # ── ⑤ 管线守卫仍在（静态钉）：fail-closed 的两处都在 ─────────────────────
    pl = PIPELINE.read_text(encoding="utf-8")
    for key, (day, _what, _mig) in REMOVED.items():
        opt = f'_crypto_opt("{key}")'
        ok(f"⑤ `pipeline.py` 仍有 `{opt}` 读取点（否则 CONFIG 声明就绕过去了）", opt in pl)
        ok(f"⑤ `pipeline.py` 的 `{key}` 分支仍在 `raise BadArgs` 里",
           opt in pl and "raise BadArgs" in pl.split(opt, 1)[1][:1200])

    # ── ⑥ 白名单不再撒谎：`策略死参数.py` 的 ENGINE_READ 不许登记已移除键 ────
    if DEAD_PARAMS.exists():
        spec = importlib.util.spec_from_file_location("_adata_dead_params", DEAD_PARAMS)
        mod = importlib.util.module_from_spec(spec)      # type: ignore[arg-type]
        spec.loader.exec_module(mod)                     # type: ignore[union-attr]
        engine_read = set(getattr(mod, "ENGINE_READ", ()))
        stale = sorted(engine_read & set(REMOVED))
        ok("⑥ `策略死参数.py::ENGINE_READ` 不再登记已移除的键（当年就藏在这里）",
           not stale, stale)
    else:                                               # pragma: no cover
        ok("⑥ `策略死参数.py` 存在（判据载体没了就红，别静默跳过）", False)

    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP={SKIP}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
