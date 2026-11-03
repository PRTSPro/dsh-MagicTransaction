# -*- coding: utf-8 -*-
r"""组合生成器 `compose.py` 的**头注释 ↔ LEGS 同源**判据（2026-11-03，REQ-20261103-02）。

## 病灶（这条判据钉的就是它）

`compose.py::render()` 的模板里**硬编码**了「缺省组合 = sh + lb + panic（**上轨 v2 在 PIT 58 池上
夏普 0.855 < 1.00 ⇒ 不进组合**）」，而 `LEGS` 从 2026-11-01 轮4 起**含 ub**（budget 0.04）——
生成文件的头注释与文件实际组成**相反**：人照着读会把一个正确的 run 当成"用了不该用的腿"
（2026-11-03 实测：差点据此把 `crypto_magic_r4b` 的正确 run 判废）。

## 判据（三组，全部能变红）

1. **头注释由 LEGS 渲染**：条数/名单 = `LEGS`，且**禁止**出现「不进组合」这类写死的相反句；
   删一条腿（`LEGS[:3]`）⇒ 头注释必须跟着变 3 条（模板若又写死名单 ⇒ 红）。
2. **注释不影响交易逻辑**：给 `LEGS[*]` 换 `note` 文案 ⇒ 重新渲染的 `signals()` SQL
   **逐字节相同**（注释只准落 docstring）。
3. **在册生成物与 LEGS+参数同源**：从 `crypto_magic_r4b.py` 的 `CONFIG`/`生成元数据` 反推
   生成参数 → 重新渲染 → 必须与磁盘**逐字节相同**（= `compose.py --check` 的判据进测试，
   它此前**没有任何门禁在跑**：`grep compose.py scripts\v2\质检` 只命中一条注释）。

## 变红自证（人工跑过，见 `工作区\MagicR4B缺陷修复_20261103\`）

* 把第 1 组那段头注释改回「缺省组合 = sh + lb + panic（… 不进组合）」⇒ 第 1/2/3 组共 5 例红；
* 改 `LEGS`（加/删腿）而不重生成 ⇒ 第 3 组红；
* 往 docstring 里塞一条腿名以外的 SQL 变量 ⇒ 第 2 组红（注释与 SQL 不许互相污染）。

## 跑法

    %PY% E:/A-data/apps/strategy/tests/test_compose.py

不连库、不跑回测（只读腿文件 + 渲染 SQL 文本），秒级。
"""
from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

# 仓根走**单一来源**（门禁「跨盘一致性」D1/D2：新文件里不许再出现硬编码根字面量）——
# 与 `test_etf_source.py` / `test_account_loop.py` 同款：本文件头**自足**，不依赖调用方的 sys.path。
import sys as _sys_p  # noqa: E402
import pathlib as _pl_p  # noqa: E402

_sys_p.path.insert(0, str(_pl_p.Path(__file__).resolve().parents[3] / "scripts" / "v2"))
from 路径 import ROOT  # noqa: E402

sys.path.insert(0, str(ROOT / "apps"))

from strategy.compose import LEGS, main as compose_main, render  # noqa: E402

PASS = FAIL = 0
GEN = ROOT / "apps" / "strategy" / "examples" / "crypto" / "crypto_magic_r4b.py"


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {detail}")


def docstring_of(text: str) -> str:
    """取渲染文本的**模块 docstring**（用 ast，不靠字符串切片 —— 切片会把 CONFIG 一起吞进来）。"""
    return ast.get_docstring(ast.parse(text), clean=False) or ""


def sql_of(text: str) -> str:
    """执行渲染文本，截 `signals()` 产出的 SQL 文本（不连库、不执行 SQL）。"""
    class _Cap:
        sql = None

        def sql_signal(self, sql: str) -> str:
            self.sql = sql
            return sql

    ns: dict = {"__name__": "compose_probe"}
    exec(compile(text, "<rendered>", "exec"), ns)  # noqa: S102 —— 被测物是本仓生成的策略文件
    cap = _Cap()
    ns["signals"](cap)
    assert cap.sql, "signals() 没有产出 SQL"
    return cap.sql


def regen_from_meta(meta: dict, max_positions: int, out: Path) -> tuple[int, str]:
    """按**生成元数据**反推 CLI 参数，跑 `compose.main()` 生成到 `out`，返回 (rc, 文本)。

    为什么走 `main()` 而不是直接 `render()`：`main()` 还负责三件渲染之外的事 ——
    ① `--out` 文件名的 stem 替换（`CONFIG.name` 与 docstring 首行跟文件名走）、
    ② `__POOL__` 注入池清单、③ 参数解析（`--leg-margin/--leg-leverage/--leg-params`）。
    直接比对 `render()` 的输出会把这三件漏掉（= 判据比真链路松）。
    """
    leg_margin = ",".join(f"{r['leg']}={float(r['budget']):g}" for r in meta["legs"])
    leg_lev = ",".join(f"{r['leg']}={int(float(r['leverage']))}" for r in meta["legs"])
    leg_params = ",".join(
        f"{leg}:{k}={v:g}" if isinstance(v, (int, float)) else f"{leg}:{k}={v}"
        for leg, kv in (meta.get("leg_params") or {}).items() for k, v in kv.items())
    argv = ["compose.py", "--out", str(out), "--max-positions", str(max_positions),
            "--leg-margin", leg_margin, "--leg-leverage", leg_lev]
    if leg_params:
        argv += ["--leg-params", leg_params]
    if meta.get("bars_start"):
        # 2026-11-03（REQ-20261103-10）：绝对装载起算点也进「生成元数据」⇒ 反推生成参数时
        # 必须一起带上（否则重新渲染的文本少了 CONFIG.bars_start 那一行 ⇒ 本组的逐字节判据红）。
        argv += ["--bars-start", str(meta["bars_start"])]
    saved, sys.argv = sys.argv, argv
    try:
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            rc = compose_main()
    finally:
        sys.argv = saved
    return rc, out.read_text(encoding="utf-8")


def main() -> int:
    legs = [s["leg"] for s in LEGS]
    names = " + ".join(legs)

    print("== 1. 头注释的「组合组成」由 LEGS 渲染（不许写死名单）==")
    doc = docstring_of(render(LEGS))
    ok(f"头注释写明「组合组成 = {names}」且条数 = {len(LEGS)}",
       f"* 组合组成 = {names}（共 {len(LEGS)} 条腿）" in doc,
       [ln for ln in doc.splitlines() if "组合组成" in ln])
    ok("头注释**不再出现**「不进组合」这类与 LEGS 相反的固定句",
       "不进组合" not in doc, [ln for ln in doc.splitlines() if "不进组合" in ln])
    ok("每条腿都在头注释的腿清单里（`· <腿> ← <文件>` 一行一条）",
       all(re.search(rf"·\s+{re.escape(lg)}\s+←\s+", doc) for lg in legs),
       [lg for lg in legs if not re.search(rf"·\s+{re.escape(lg)}\s+←\s+", doc)])

    print("== 2. 删一条腿 ⇒ 头注释跟着变（模板写死名单就会红）==")
    short = LEGS[:-1]
    doc3 = docstring_of(render(short))
    short_names = " + ".join(s["leg"] for s in short)
    ok(f"LEGS[:-1] ⇒ 头注释写「{short_names}（共 {len(short)} 条腿）」",
       f"（共 {len(short)} 条腿）" in doc3 and f"* 组合组成 = {short_names}" in doc3,
       [ln for ln in doc3.splitlines() if "组合组成" in ln])
    ok(f"被删掉的腿「{LEGS[-1]['leg']}」不再出现在头注释的组成行",
       f"* 组合组成 = {short_names}（共 {len(short)} 条腿）" in doc3,
       [ln for ln in doc3.splitlines() if "组合组成" in ln])

    print("== 3. 注释只落 docstring：改 note 文案不影响 signals() 的 SQL ==")
    base_sql = sql_of(render(LEGS))
    patched = [dict(s, note="（判据自证：换一条 note 文案）") if s.get("note") else dict(s) for s in LEGS]
    patched_sql = sql_of(render(patched))
    ok("改 LEGS[*].note ⇒ SQL 逐字节相同（注释与交易逻辑解耦）",
       base_sql == patched_sql, f"len {len(base_sql)} vs {len(patched_sql)}")
    ok("改 note ⇒ 头注释**确实变了**（否则第 3 组前半是空判据）",
       docstring_of(render(patched)) != docstring_of(render(LEGS)))

    print("== 4. 在册生成物与 LEGS + 生成参数同源（= compose.py --check 进测试）==")
    disk = GEN.read_text(encoding="utf-8")
    m = re.search(r"生成元数据：(\{.*\})\s*$", docstring_of(disk), re.M)
    ok(f"{GEN.name} 头注释里有「生成元数据」JSON（反推参数用）", bool(m),
       "缺失 ⇒ 无法核同源")
    if not m:
        print()
        print(f"结果：PASS={PASS} FAIL={FAIL} SKIP=0")
        return 1
    meta = json.loads(m.group(1))
    ok("生成元数据的腿名单 == LEGS 的腿名单（顺序也一致）",
       [r["leg"] for r in meta["legs"]] == legs, [r["leg"] for r in meta["legs"]])
    cfg = {}
    ns: dict = {"__name__": "gen_probe"}
    exec(compile(disk, str(GEN), "exec"), ns)  # noqa: S102
    cfg = ns.get("CONFIG") or {}
    mp = int((cfg.get("params") or {}).get("max_positions") or 10)
    # 生成到 `_state\tmp`（run_all 已把 TMP 钉在那里）里一个**同名**文件 ⇒ 走 main() 的真链路
    import shutil
    import tempfile
    tmp = Path(tempfile.mkdtemp(prefix="_adata_compose_"))
    try:
        rc, rerender = regen_from_meta(meta, mp, tmp / GEN.name)
        ok("compose.main() 重新生成 rc=0", rc == 0, rc)
        ok(f"按元数据重生成 == 磁盘 {GEN.name}（逐字节；= compose.py --check）",
           rerender == disk,
           f"len {len(rerender)} vs {len(disk)}；首个差异位置 "
           f"{next((i for i, (a, b) in enumerate(zip(rerender, disk)) if a != b), '长度不同')}")
        ok("磁盘文件的 signals() SQL == 重新生成的 SQL（交易逻辑同源）",
           sql_of(disk) == sql_of(rerender))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    ok(f"磁盘文件的头注释写明「组合组成 = {names}」",
       f"* 组合组成 = {names}（共 {len(LEGS)} 条腿）" in docstring_of(disk),
       [ln for ln in docstring_of(disk).splitlines() if "组合组成" in ln])

    print()
    print(f"结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
