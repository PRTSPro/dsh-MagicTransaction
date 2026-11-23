# -*- coding: utf-8 -*-
r"""策略库布局 + 正式版声明（`apps\strategy\layout.py`）的钉子（2026-11-22）。

## 治什么

老板当日令：策略分「正式注册版本」与「迭代版本」，一类策略一个家族目录（根=正式、
`versions\`=迭代），**正式版必须有声明**（逻辑/入场/出场/参数），必要参数必须可传参。

`layout.py` 是这条口径的**单一真相**（判据 `scripts\v2\质检\策略库布局.py` 与
`loader.load()` 的 `spec=` 字段都出自它）⇒ 它自己坏了，整条链会静默假绿：声明写错
（漏参数 / 默认值漂移 / sha 不绑定）时没人红，部署门就会拿着"看起来有声明"的策略上线。

## 判据（每条能变红）

1. `classify`：位置⇔身份（家族根=FORMAL / `versions\`=VERSION / `_retired\`=RETIRED /
   扁平=LEGACY / 域外=OUTSIDE）。
2. `find`：重名 fail-closed（0 个或多于 1 个都 `BadArgs`）、`_retired` 不参与查找。
3. `load_spec`：缺文件→None；坏 JSON→`BadArgs`（不静默当"没声明"）。
4. `validate_spec`：真实模板必须绿；漏参数/幽灵旋钮/默认值不一致/logic 太短/entry 为空/
   desc 空/类型非法/`registration.strategy` 不符 —— 逐个变异必须红。
5. `sql_literals`：结构窗口（ROWS/INTERVAL/LIMIT/OFFSET）与 `{占位符}`、0/1 必须剔除，
   真阈值（布林 `2 * sd20` 的 2）必须留下。
6. 真实正式版名额：`crypto` 下 FORMAAL≥1、`_retired` 不被当成正式版。

## 跑法

    %PY% E:/A-data/apps/strategy/tests/test_layout.py

只读文件 + 临时目录，不连库、不跑回测（秒级）。
"""
from __future__ import annotations

import json
import sys
import tempfile
import shutil
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

HERE = Path(__file__).resolve()
APPS = HERE.parents[2]            # apps/
sys.path.insert(0, str(APPS))

from strategy import errors, layout, loader  # noqa: E402

PASS = FAIL = 0


def ok(name: str, cond: bool, detail=None) -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print(f"✗ {name}" + (f"  ← {detail}" if detail else ""))


def _expect_badargs(fn, *a, **kw) -> bool:
    try:
        fn(*a, **kw)
    except errors.BadArgs:
        return True
    except Exception as e:  # noqa: BLE001
        print(f"  （期望 BadArgs，实际 {type(e).__name__}: {e}）")
        return False
    return False


# 真实模板（boll_lb：家族根本体 + 声明）
TMPL = APPS / "strategy" / "examples" / "crypto" / "boll" / "crypto_boll_lb_4h"
TMPL_PY = TMPL.with_suffix(".py")
TMPL_SPEC = TMPL.with_suffix(".spec.json")


def t_classify(root: Path) -> None:
    fam = root / "crypto" / "fam"
    (fam / layout.VERSIONS_DIR).mkdir(parents=True)
    (fam / "fam_formal.py").write_text("# x\n", encoding="utf-8")
    (fam / layout.VERSIONS_DIR / "fam_v2.py").write_text("# x\n", encoding="utf-8")
    (root / "crypto" / layout.RETIRED_DIR).mkdir(parents=True)
    (root / "crypto" / layout.RETIRED_DIR / "old.py").write_text("# x\n", encoding="utf-8")
    (root / "crypto" / "flat_legacy.py").write_text("# x\n", encoding="utf-8")

    bak = layout.EXAMPLES
    layout.EXAMPLES = root
    try:
        assert layout.classify(fam / "fam_formal.py").kind == layout.FORMAL, layout.classify(fam / "fam_formal.py")
        assert layout.classify(fam / layout.VERSIONS_DIR / "fam_v2.py").kind == layout.VERSION
        assert layout.classify(root / "crypto" / layout.RETIRED_DIR / "old.py").kind == layout.RETIRED
        assert layout.classify(root / "crypto" / "flat_legacy.py").kind == layout.LEGACY
        p = layout.classify(fam / "fam_formal.py")
        ok("classify：家族根 = FORMAL / versions = VERSION / _retired = RETIRED / 扁平 = LEGACY",
           p.kind == layout.FORMAL and p.family == "fam" and p.domain == "crypto")
        ok("classify：域别与相对路径可读",
           p.name == "fam_formal" and p.rel.endswith("crypto/fam/fam_formal.py"), p.rel)

        # find：唯一命中 / 重名 fail-closed / 退役不参与
        (root / "crypto" / "dup").mkdir()
        (root / "crypto" / "dup" / "fam_v2.py").write_text("# x\n", encoding="utf-8")
        ok("find：名字在家族子目录里能找到（递归）",
           layout.find("fam_formal", domain="crypto").name == "fam_formal.py")
        ok("find：重名（家族 + versions）⇒ BadArgs（fail-closed，不猜）",
           _expect_badargs(layout.find, "fam_v2", domain="crypto"))
        (root / "crypto" / "dup" / "fam_v2.py").unlink()
        ok("find：只命中 retired ⇒ BadArgs（退役不参与解析）",
           _expect_badargs(layout.find, "old", domain="crypto"))
        ok("find：找不到 ⇒ BadArgs", _expect_badargs(layout.find, "nope", domain="crypto"))
        ok("find：显式路径优先（存在即用）",
           layout.find(str(fam / "fam_formal.py"), domain="crypto").name == "fam_formal.py")
    finally:
        layout.EXAMPLES = bak


def t_spec_io(root: Path) -> None:
    py = root / "crypto" / "fam2" / "s.py"
    py.parent.mkdir(parents=True)
    py.write_text("# x\n", encoding="utf-8")
    ok("load_spec：缺声明文件 ⇒ None（不抛）", layout.load_spec(py) is None)
    layout.spec_path(py).write_text("{ 坏 json", encoding="utf-8")
    ok("load_spec：坏 JSON ⇒ BadArgs（fail-closed，不静默当没声明）",
       _expect_badargs(layout.load_spec, py))
    layout.spec_path(py).write_text("[1,2,3]", encoding="utf-8")
    ok("load_spec：JSON 不是对象 ⇒ BadArgs", _expect_badargs(layout.load_spec, py))


def t_validate() -> None:
    spec = json.loads(TMPL_SPEC.read_text(encoding="utf-8-sig"))
    strat = loader.load(str(TMPL_PY))
    cfg = strat.config
    name = TMPL.name
    ok("validate_spec：真实模板（boll_lb）绿", not layout.validate_spec(spec, cfg, name=name),
       layout.validate_spec(spec, cfg, name=name))
    ok("loader.load 挂上了 spec（sidecar 被读进 LoadedStrategy）", strat.spec == spec)

    def mut(fn) -> list[str]:
        s = json.loads(json.dumps(spec))
        fn(s)
        return layout.validate_spec(s, cfg, name=name)

    ok("漏声明一个参数 ⇒ 红", bool(mut(lambda s: s["params"].pop("leverage"))))
    ok("幽灵参数（CONFIG 里没有）⇒ 红", bool(mut(lambda s: s["params"].update(
        {"ghost_knob": {"type": "float", "default": 1.0, "desc": "x"}}))))
    ok("默认值与 CONFIG 不一致 ⇒ 红", bool(mut(lambda s: s["params"]["cap"].update({"default": 99}))))
    ok("logic 太短 ⇒ 红", bool(mut(lambda s: s.update({"logic": "太短"}))))
    ok("entry 为空列表 ⇒ 红", bool(mut(lambda s: s.update({"entry": []}))))
    ok("params.<k>.desc 为空 ⇒ 红", bool(mut(lambda s: s["params"]["cap"].update({"desc": " "}))))
    ok("params.<k>.type 非法 ⇒ 红", bool(mut(lambda s: s["params"]["cap"].update({"type": "number"}))))
    ok("params.<k>.type 与实际值类型不符 ⇒ 红（cap 实际 int，声明 str）",
       bool(mut(lambda s: s["params"]["cap"].update({"type": "str"}))))
    # 反向：类型写对了、默认值也相等，但布尔被当整数（`isinstance(True, int)` 为真）必须判红
    _b = json.loads(json.dumps(spec))
    _b["params"]["cap"] = {"type": "int", "default": True, "desc": "x"}
    ok("bool 值不许声明成 int（CONFIG cap=True ⇒ 红）",
       bool(layout.validate_spec(_b, {"params": {"cap": True}}, name=name)))
    ok("registration.strategy 与文件名不符 ⇒ 红",
       bool(mut(lambda s: s["registration"].update({"strategy": "另一个名字"}))))
    # bool/int 不互认：用合成 CONFIG（不依赖真实参数恰好是整数）
    _s = json.loads(json.dumps(spec))
    _s["params"]["cap"] = {"type": "bool", "default": True, "desc": "x"}
    ok("bool 与 int 不互认（默认 True vs CONFIG 8 ⇒ 红）",
       bool(layout.validate_spec(_s, {"params": {"cap": 8}}, name=name)))
    ok("可选键类型错 ⇒ 红", bool(mut(lambda s: s.update({"data": "不是列表"}))))


def t_sql_numbers() -> None:
    sql = """
        SELECT a, avg(x) OVER (PARTITION BY s ORDER BY t ROWS BETWEEN 19 PRECEDING AND CURRENT ROW),
               2 * sd20 AS width, {thr} AS thr, {w} AS w
        FROM t LIMIT 100 OFFSET 5
        WHERE flag = 1 AND k <> 0
    """
    lit = layout.sql_literals(sql)
    ok("sql_literals：结构窗口（ROWS/LIMIT/OFFSET）/占位符/0/1 被剔除，真阈值留下",
       lit == [2.0], lit)
    real = layout.unparameterized_sql_numbers(TMPL_PY.read_text(encoding="utf-8-sig"))
    ok("真实 boll_lb 的 SQL 裸数字 = [2.0]（布林 σ 倍数，待参数化）", real == [2.0], real)
    ok("非 SQL 文本不产生数字（避免把 Python 常量当旋钮）",
       layout.unparameterized_sql_numbers("X = 42\n") == [])


def t_real_library() -> None:
    formals = [p for p in layout.discover(domain="crypto") if p.kind == layout.FORMAL]
    versions = [p for p in layout.discover(domain="crypto") if p.kind == layout.VERSION]
    retired = [p for p in layout.discover(domain="crypto") if p.kind == layout.RETIRED]
    ok("真实策略库：crypto 有正式版（家族根）", len(formals) >= 16, len(formals))
    # 2026-11-22 策略 review 归档 10 支（26→16）：门槛跟着真库走，但必须 >0 且能反映规模；
    # 判据目的不是"数量达标"，而是"没有把 _retired 混进正式版"（下一条）。
    ok("真实策略库：crypto 有迭代版（versions/）", len(versions) >= 13, len(versions))
    ok("真实策略库：_retired 11 个仍被识别但不参与 find", len(retired) >= 11, len(retired))
    ok("真实策略库：根目录无扁平遗留（迁移后）",
       not [p for p in layout.discover(domain="crypto") if p.kind == layout.LEGACY],
       [p.rel for p in layout.discover(domain="crypto") if p.kind == layout.LEGACY][:4])
    # 正式版声明一致性：除已交付的之外允许缺（逐个在补），但已有声明必须自洽
    bad = []
    for p in formals:
        sp = layout.load_spec(p.path)
        if sp is None:
            continue
        st = loader.load(str(p.path))
        errs = layout.validate_spec(sp, st.config, name=p.name)
        if errs:
            bad.append((p.rel, errs))
    ok("真实策略库：已有声明的正式版全部自洽（缺声明的不算这条）", not bad, bad[:2])


def t_gate_levels() -> None:
    """门禁级 L4/L5 回归（2026-11-22 生产模式验收 D2 点出的缺口）。

    为什么放在这里：`layout.validate_spec` 只判「声明自身自洽」，**判不到 sha 过期**、
    也判不到「迭代版自称正式」—— 那两条在门禁脚本里（L4/L5）。验收时发现：把它们变异掉，
    本文件仍然全绿，只有门禁会红 ⇒ 等于「CI 之外没人知道它坏了」。这里直接 import 门禁脚本
    的函数，用临时策略树打两个变异，让回归自己就能证明那两条判据还在。
    """
    gate_path = APPS.parent / "scripts" / "v2" / "质检" / "策略库布局.py"
    if not gate_path.exists():                         # pragma: no cover - 路径被改名就红
        ok("门禁脚本存在（scripts/v2/质检/策略库布局.py）", False, str(gate_path))
        return
    import importlib.util
    spec_mod = importlib.util.spec_from_file_location("celueku_buju_gate", gate_path)
    if spec_mod is None or spec_mod.loader is None:    # pragma: no cover
        ok("门禁脚本可导入", False, str(gate_path))
        return
    gate = importlib.util.module_from_spec(spec_mod)
    spec_mod.loader.exec_module(gate)                  # type: ignore[union-attr]

    src_py = TMPL.with_suffix(".py").read_text(encoding="utf-8-sig")
    src_spec = json.loads(TMPL.with_suffix(".spec.json").read_text(encoding="utf-8-sig"))

    def build(root: Path, *, bad_sha: bool = False, version_registered: bool = False) -> None:
        fam = root / "crypto" / "boll"
        fam.mkdir(parents=True)
        py = fam / "crypto_boll_lb_4h.py"
        py.write_text(src_py, encoding="utf-8")
        spec = json.loads(json.dumps(src_spec))
        spec["registration"]["code_sha256"] = "0" * 64 if bad_sha else gate._sha(py)
        layout.spec_path(py).write_text(
            json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
        if version_registered:
            v = fam / layout.VERSIONS_DIR
            v.mkdir()
            vpy = v / "crypto_boll_lb_4h_v9.py"
            vpy.write_text(src_py, encoding="utf-8")
            spec2 = json.loads(json.dumps(spec))
            spec2["registration"]["code_sha256"] = gate._sha(vpy)
            layout.spec_path(vpy).write_text(
                json.dumps(spec2, ensure_ascii=False, indent=2), encoding="utf-8")

    def probe(**kw) -> tuple[bool, str]:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            build(root, **kw)
            bak = layout.EXAMPLES
            layout.EXAMPLES = root        # 门禁函数只认 layout.EXAMPLES ⇒ 指向临时树
            try:
                return gate.check_specs(("crypto",), sql_note=False)
            finally:
                layout.EXAMPLES = bak

    ok_ok, msg_ok = probe()
    ok("门禁 check_specs：绿样本（家族根 + 声明齐 + sha 对）⇒ 过", ok_ok is True, msg_ok[:120])
    bad4, msg4 = probe(bad_sha=True)
    ok("门禁 L4：code_sha256 过期 ⇒ 红且点名 code_sha256",
       bad4 is False and "code_sha256" in msg4, msg4[:120])
    bad5, msg5 = probe(version_registered=True)
    ok("门禁 L5：versions 里 status=registered ⇒ 红且点名迭代版",
       bad5 is False and "迭代版" in msg5, msg5[:120])


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="_adata_layout_"))
    try:
        t_classify(tmp)
        t_spec_io(tmp / "second")
        t_validate()
        t_sql_numbers()
        t_gate_levels()
        t_real_library()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print()
    print(f"结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
