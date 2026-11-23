# -*- coding: utf-8 -*-
"""策略库布局域 · 正式/迭代分离 + 正式版声明（判据 L1~L5）—— 门禁「策略库布局」。

治的病（老板 2026-11-22 令：策略要分「正式注册版本」与「迭代版本」，正式版必须有明确声明）：
  ① **位置即身份**曾经不存在：`examples\\crypto\\` 下 39 个 .py 平铺，「哪支是正式注册、哪支是
     研究变体」只写在 README 表里（且表缺 15 行）、靠人记 ⇒ 部署/监控/准入三处各自解析，
     2026-11-17 就踩过「同骨架变体复制父文件、漏 live 块 ⇒ 每轮 UNSUPPORTED_UNIVERSE」。
  ② **正式版没有机器可读的声明**：逻辑/入场/出场/参数散布在 docstring、NOTES、SQL 里
     ⇒ 部署门（G1 契约）只能判"能不能加载"，判不到"这版跑的是什么逻辑、失效条件是什么"。
  ③ **参数可调性没有判据**：死参数（声明了没人读）已有「策略死参数」域，但"写在 SQL 里的
     裸阈值（如布林 2σ、窗口 19）"没人看得见 ⇒ 想调参只能改代码 = 改 sha = 废掉准入证据。

判据（**只做静态/秒级检查，不跑回测、不连 lake**）：
  L1 布局合法：家族根 = 正式版；`versions\\` = 迭代版；`_retired\\` 不扫；
     **扁平 `examples\\<域>\\*.py` = 遗留**（crypto 判红；ashare/fut 给迁移窗口只 WARN）。
  L2 正式版声明齐备：每个 FORMAL 必须有同目录 `<name>.spec.json` 且可解析。
  L3 声明与代码一致：`layout.validate_spec` —— logic≥30 字、entry/exit 非空、
     params 与 `CONFIG["params"]` **一一对应**（漏声明/幽灵旋钮都红）+ 默认值必须一致。
  L4 指纹绑定：`registration.code_sha256` 必须等于当前 .py 字节 sha256（缺失/过期都红）
     —— 因为策略 sha 是准入证据绑定键（`apps/live_crypto/admission.py::find_run`），
     声明必须**指向它描述的那一版代码**。
  L5 迭代版不许自称正式：`versions\\` 下的 spec 若 `registration.status == "registered"` ⇒ 红。

不判的（有意留白）：
  · **策略好坏/是否合格** —— 那是「准入 + 老板三条线」的活（本域只判"结构合不合规、声明齐不齐"）。
  · **SQL 裸数字**（如 `2 * sd20`、`ROWS BETWEEN 19 PRECEDING`）只**列出来当 WARN**，不判红：
    结构窗口（ROWS/INTERVAL/LIMIT）与 0/1 已在 `layout.sql_literals` 里剔除，剩下的每个数字
    是否"该参数化"是研究判断，先让人看见、再逐个收编（不制造假红）。

用法：
    python scripts\\v2\\质检\\策略库布局.py                 # 人读（缺省 crypto）
    python scripts\\v2\\质检\\策略库布局.py --json          # 机器接口（envelope schema=1）
    python scripts\\v2\\质检\\策略库布局.py --all-domains   # crypto+ashare+fut
    python scripts\\v2\\质检\\策略库布局.py --self-test     # 变异实证：L2/L3/L4/L5 真能红
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # scripts/v2
from _cli import emit_envelope  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]
APPS = ROOT / "apps"
sys.path.insert(0, str(APPS))

from strategy import layout, loader  # noqa: E402

DOMAINS = ("crypto", "ashare", "fut")
# L1：已迁域（判红）/ 待迁域（判 WARN，给出迁移窗口）。迁移完成一批就往 MIGRATED 里加一个。
MIGRATED = ("crypto",)
PENDING = ("ashare", "fut")


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def check_layout(domains: tuple[str, ...]) -> tuple[bool, str]:
    """L1：扁平遗留 / 家族目录形态。"""
    problems: list[str] = []
    warns: list[str] = []
    for dom in domains:
        base = layout.EXAMPLES / dom
        if not base.is_dir():
            continue
        legacy = sorted(p.name for p in base.glob("*.py") if p.name != "__init__.py")
        if legacy:
            msg = f"{dom} 根目录还有 {len(legacy)} 个扁平遗留策略（{', '.join(legacy[:4])}{'…' if len(legacy) > 4 else ''}）"
            if dom in MIGRATED:
                problems.append(msg)
            else:
                # 待迁域（PENDING）只 WARN，但 WARN 里必须点名"它属于待迁清单"，
                # 否则下一个人会把 WARN 读成"这里就是这样"（PENDING 也因此有消费点，不是死常量）。
                tag = "待迁域，迁移窗口内只 WARN" if dom in PENDING else "未登记迁移状态，请补 MIGRATED/PENDING"
                warns.append(f"{msg}（{tag}）")
        # 家族目录：非空、且不是 _retired/versions 这种保留名
        for d in sorted(p for p in base.iterdir() if p.is_dir()):
            if d.name in (layout.RETIRED_DIR, "__pycache__"):
                continue
            if not any(d.rglob("*.py")):
                warns.append(f"{dom}/{d.name} 是空家族目录（无 .py）")
    if problems:
        return False, "；".join(problems)
    if warns:
        return True, "布局合法（WARN：" + "；".join(warns) + "）"
    return True, f"{'/'.join(domains)} 布局合法（家族根=正式、versions=迭代、无扁平遗留）"


def check_specs(domains: tuple[str, ...], *, sql_note: bool = True) -> tuple[bool, str]:
    """L2/L3/L4/L5：逐正式版校验声明；返回 (ok, msg)。"""
    problems: list[str] = []
    warns: list[str] = []
    n_formal = n_version = 0
    for dom in domains:
        for place in layout.discover(domain=dom):
            if place.kind == layout.RETIRED:
                continue
            if place.kind == layout.LEGACY:
                continue  # 由 L1 管
            if place.kind == layout.VERSION:
                n_version += 1
                try:
                    spec = layout.load_spec(place.path)
                except Exception as e:  # noqa: BLE001
                    problems.append(f"{place.rel}：迭代版声明解析失败 {e}")
                    continue
                if spec and (spec.get("registration") or {}).get("status") == "registered":
                    problems.append(f"{place.rel}：迭代版自称 status=registered（正式版只能放家族根）")
                continue
            if place.kind != layout.FORMAL:
                continue
            n_formal += 1
            try:
                spec = layout.load_spec(place.path)
            except Exception as e:  # noqa: BLE001
                problems.append(f"{place.rel}：声明解析失败 {e}")
                continue
            if spec is None:
                problems.append(f"{place.rel}：缺声明（{layout.spec_path(place.path).name}）")
                continue
            try:
                strat = loader.load(str(place.path))
            except Exception as e:  # noqa: BLE001
                problems.append(f"{place.rel}：策略加载失败 {e}")
                continue
            errs = layout.validate_spec(spec, strat.config, name=place.name)
            sha = _sha(place.path)
            reg = spec.get("registration") or {}
            if not reg.get("code_sha256"):
                errs.append("`registration.code_sha256` 缺失（声明未绑定代码版本）")
            elif reg["code_sha256"] != sha:
                errs.append("`registration.code_sha256` 与当前文件不符（声明已过期，需重签）")
            if errs:
                problems.append(f"{place.rel}：" + "；".join(errs))
            elif sql_note:
                nums = layout.unparameterized_sql_numbers(place.path.read_text(encoding="utf-8-sig"))
                if nums:
                    warns.append(f"{place.name} 有 {len(nums)} 个 SQL 裸数字待评估（{nums}）")
    if not n_formal:
        return False, "/".join(domains) + " 下没有识别到任何正式注册版本（FORMAL）"
    if problems:
        head = f"{n_formal} 个正式版 / {n_version} 个迭代版，红 {len(problems)} 条"
        return False, head + "：" + "；".join(problems[:12]) + ("；…" if len(problems) > 12 else "")
    msg = f"{n_formal} 个正式版声明齐备且与代码一致（迭代版 {n_version}）"
    if warns:
        msg += "；WARN：" + "；".join(warns[:6]) + ("；…" if len(warns) > 6 else "")
    return True, msg


def _self_test() -> int:
    """变异实证：造临时策略树，证明 L2/L3/L4/L5 能红、能绿。不动仓库本体。"""
    cases: list[tuple[str, bool]] = []
    tmpl = ROOT / "apps" / "strategy" / "examples" / "crypto" / "boll" / "crypto_boll_lb_4h"
    src_py = tmpl.with_suffix(".py").read_text(encoding="utf-8-sig")
    src_spec = json.loads(tmpl.with_suffix(".spec.json").read_text(encoding="utf-8-sig"))

    def probe(mutate) -> tuple[bool, str]:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fam = root / "crypto" / "boll"
            fam.mkdir(parents=True)
            py = fam / "crypto_boll_lb_4h.py"
            py.write_text(src_py, encoding="utf-8")
            spec = json.loads(json.dumps(src_spec))
            spec["registration"]["code_sha256"] = _sha(py)
            mutate(root, py, fam, spec)
            bak = layout.EXAMPLES
            layout.EXAMPLES = root          # 判据函数只认这个常量 ⇒ 指向临时树
            try:
                lay_ok, _ = check_layout(("crypto",))
                spec_ok, _ = check_specs(("crypto",), sql_note=False)
            finally:
                layout.EXAMPLES = bak
            return (lay_ok, spec_ok)

    def write_spec(fam: Path, py: Path, spec: dict) -> None:
        layout.spec_path(py).write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")

    # 绿：完整声明的家族根
    cases.append(("绿样本（家族根 + 声明齐备 + sha 对）⇒ 应过",
                  probe(lambda root, py, fam, spec: write_spec(fam, py, spec)) == (True, True)))
    # L2 红：删声明
    cases.append(("L2 变异（删 spec.json）⇒ 应红",
                  probe(lambda root, py, fam, spec: None)[1] is False))
    # L3 红：漏声明一个参数
    def m_l3(root, py, fam, spec):
        spec["params"].pop("leverage")
        write_spec(fam, py, spec)
    cases.append(("L3 变异（漏声明 leverage）⇒ 应红", probe(m_l3)[1] is False))
    # L3 红：默认值改错
    def m_l3b(root, py, fam, spec):
        spec["params"]["cap"]["default"] = 99
        write_spec(fam, py, spec)
    cases.append(("L3 变异（cap 默认值写 99）⇒ 应红", probe(m_l3b)[1] is False))
    # L4 红：sha 过期
    def m_l4(root, py, fam, spec):
        spec["registration"]["code_sha256"] = "0" * 64
        write_spec(fam, py, spec)
    cases.append(("L4 变异（code_sha256 写错）⇒ 应红", probe(m_l4)[1] is False))
    # L1 红：扁平遗留
    def m_l1(root, py, fam, spec):
        write_spec(fam, py, spec)
        (root / "crypto" / "crypto_flat.py").write_text(src_py, encoding="utf-8")
    cases.append(("L1 变异（根目录放扁平 .py）⇒ 应红", probe(m_l1)[0] is False))
    # L5 红：versions 里自称正式
    def m_l5(root, py, fam, spec):
        write_spec(fam, py, spec)
        v = fam / layout.VERSIONS_DIR
        v.mkdir()
        vpy = v / "crypto_boll_lb_4h_v9.py"
        vpy.write_text(src_py, encoding="utf-8")
        spec2 = json.loads(json.dumps(spec))
        spec2["registration"]["code_sha256"] = _sha(vpy)
        write_spec(v, vpy, spec2)
    cases.append(("L5 变异（versions 里 status=registered）⇒ 应红", probe(m_l5)[1] is False))

    allok = all(c[1] for c in cases)
    for nm, ok in cases:
        print(("✓ " if ok else "✗ ") + nm)
    emit_envelope("策略库布局 --self-test", allok,
                  data={"verdict": "PASS" if allok else "FAIL",
                        "cases": [{"case": n, "ok": o} for n, o in cases]})
    return 0 if allok else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="策略库布局域 · 正式/迭代分离 + 正式版声明")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--all-domains", action="store_true", help="crypto+ashare+fut（缺省只判 crypto）")
    ap.add_argument("--self-test", action="store_true", help="变异实证：L1~L5 能红")
    a = ap.parse_args(argv)
    if a.self_test:
        return _self_test()

    domains = DOMAINS if a.all_domains else ("crypto",)
    res = []
    checks = [
        ("L1 布局（家族根=正式 / versions=迭代 / 无扁平遗留）", lambda: check_layout(domains)),
        ("L2-L5 正式版声明与代码一致", lambda: check_specs(domains)),
    ]
    for name, fn in checks:
        try:
            ok, msg = fn()
        except Exception as e:  # noqa: BLE001
            ok, msg = False, f"判据自身异常：{type(e).__name__}: {e}"
        res.append({"check": name, "ok": ok, "msg": msg})
    n_ok = sum(1 for r in res if r["ok"])
    verdict = "PASS" if n_ok == len(res) else "FAIL"
    if not a.json:
        for r in res:
            print(f"{'✓' if r['ok'] else '✗'} {r['check']}: {r['msg']}")
        print(f"\n判读：{verdict}（{n_ok}/{len(res)}）")
    emit_envelope("策略库布局", verdict == "PASS",
                  data={"verdict": verdict, "n_ok": n_ok, "n_total": len(res),
                        "domains": list(domains), "checks": res})
    return 0 if verdict == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
