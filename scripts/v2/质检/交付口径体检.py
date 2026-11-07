# -*- coding: utf-8 -*-
r"""交付口径体检 —— 两条**能变红**的判据：交付读数是否齐全、频率迁移是否按根数。

## 它判什么

### A3 `--md <交付读数.md> --png <热力图.png>` —— 交付必含「总收益」+「月度收益热力图」

正本 `.agents\docs\回测产物规范.md` ★「交付必给」一节。老板 2026-11-05 连问两句
（`session-6b91b276`）：「不是，你这个总收益多少呀？也不给我看一下。」/
「…你再给我出一张图，把它的收益热力图给我一份，以月为单位。」⇒ 缺这两项**不算交付**。

| 编号 | 判据 | 红时说明什么 |
|:--|:--|:--|
| D1 | md 里找不到含「总收益」的行 | 交付漏了老板连问两次的那一项 |
| D2 | 「总收益」行缺**金额**（数字+元/USDT/U）或缺**百分比** | 只给比例答不了"赚了多少"；只给金额答不了"多少比例" |
| D3 | md 找不到「月度热力图」引用，或引用的 PNG 不存在 | 图没给 / 路径写了但文件不在 |
| D4 | PNG 存在但 < `MIN_PNG_BYTES`（20KB） | 空图 / 占位 / 画崩（真图三联实测 200~300KB） |

### A2 `--doc <策略研发方法论.md>` —— 频率迁移必须按 **K 线根数不变**

正本 `.agents\docs\策略研发方法论.md` ★「频率迁移口径」一节。老板 2026-11-05 第 4 次纠正：
「不是，你的换算不应该是按照 K 线根数来算吗? 多窗口变成 15，20，25，30，35 小时，
波动率窗口 30 小时，市场闸 100 小时?」

判据（表由 `<!-- 频率迁移对照表:begin/end -->` 标记围住，解析标记块内的 markdown 表）：

| 编号 | 判据 | 红时说明什么 |
|:--|:--|:--|
| F1 | 找不到标记块，或块内解析不出 ≥1 行 | 口径被删/被改得机器读不出（等于没有可执行口径） |
| F2 | 某行「1h（根）」≠「日线（根）」 | 有人又按**日历时间等价**换算（15 天 → 360 根 1h）—— 老板明确否掉的那条 |
| F3 | 缺 `windows` 的 15/20/25/30/35 任一档，或缺 `vol_win`=30、`gate_ma`=100 | 对照表不完整（老板点名的六个数必须都在） |

## 用法

    %PY% scripts\v2\质检\交付口径体检.py --md <交付读数.md> --png <月度收益热力图.png>
    %PY% scripts\v2\质检\交付口径体检.py --doc .agents\docs\策略研发方法论.md
    %PY% scripts\v2\质检\交付口径体检.py --self-test      # 判据自证：正例绿 / 负例红

退出码（CLI接口规范 §2）：0 全过 / 1 有红（rejected）/ 2 bad_args。
`--json` 追加 envelope schema=1。

## 边界

只读（md / png / doc）—— 不写库、不改产物、不重跑回测。
⚠️ 它判的是**交付物完整性 + 文档口径一致性**，**不判策略合不合格**（那看 `strategy verdict` 的 `data.verdict`）。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")   # type: ignore[union-attr]
    except Exception:                                        # noqa: BLE001
        pass

_HERE = Path(__file__).resolve()
sys.path.insert(0, str(_HERE.parent.parent))                 # scripts\v2 → _cli
sys.path.insert(0, str(_HERE.parent))                        # → _common
from _cli import guard_argv                                  # noqa: E402
from _common import emit_verdict                             # noqa: E402
# 🔴 三层根**单一来源** = `scripts\v2\路径.py`（门禁「跨盘一致性」D1：除 `路径.py` 外不得新增硬编码根）。
#    2026-11-06：原来这里写着 `ROOT = Path(r"E:\A-data")`，被 D1 判红后改成派生 —— 别再写死盘符。
from 路径 import ROOT                                        # noqa: E402

DOC_DEFAULT = ROOT / ".agents" / "docs" / "策略研发方法论.md"
_KNOWN_FLAGS = ("--md", "--png", "--doc", "--self-test", "--json")
_VALUE_FLAGS = ("--md", "--png", "--doc")

#: 真图三联实测 200~300KB；20KB 是"明显不是空图"的下限，不是质量线
MIN_PNG_BYTES = 20 * 1024
MD_BEGIN, MD_END = "<!-- 频率迁移对照表:begin", "<!-- 频率迁移对照表:end"

#: 老板点名的六个参数（2026-11-05）：多窗口 5 档 + 波动率窗 + 市场闸
_REQUIRED = [("windows", x) for x in (15, 20, 25, 30, 35)] + [("vol_win", 30), ("gate_ma", 100)]

_MONEY = re.compile(r"[-+]?\d[\d,]*(?:\.\d+)?\s*(?:元|USDT|USD|U\b|万元)")
_PCT = re.compile(r"[-+]?\d+(?:\.\d+)?\s*%")
_PNG_REF = re.compile(r"`([^`]+\.png)`|([A-Za-z]:\\[^\s`|]*\.png)")


# ─────────────────────────── A3：交付读数 ───────────────────────────
def check_delivery(md: Path, png: Path | None) -> tuple[list[str], dict]:
    """返回 (红色清单, 明细)。空清单 = 绿。"""
    fails: list[str] = []
    info: dict = {"md": str(md), "png": (str(png) if png else None)}
    if not md.is_file():
        return [f"D0 交付读数 md 不存在：{md}"], info
    text = md.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()

    # D1：必须有一行讲「总收益」
    hit = [ln for ln in lines if "总收益" in ln]
    info["totals_lines"] = len(hit)
    if not hit:
        fails.append("D1 交付读数里找不到「总收益」行 ⇒ 老板连问两次的那一项没给")
    else:
        # D2：金额 + 百分比必须同时出现在「总收益」行（允许跨行折断：看该行及其后一行）
        ok_money = ok_pct = False
        for i, ln in enumerate(lines):
            if "总收益" not in ln:
                continue
            seg = ln + " " + (lines[i + 1] if i + 1 < len(lines) else "")
            ok_money = ok_money or bool(_MONEY.search(seg))
            ok_pct = ok_pct or bool(_PCT.search(seg))
        info["has_amount"] = ok_money
        info["has_pct"] = ok_pct
        if not ok_money:
            fails.append("D2 「总收益」行缺**金额**（没找到 数字+元/USDT/U）⇒ 答不了「赚了多少」")
        if not ok_pct:
            fails.append("D2 「总收益」行缺**百分比**（没找到 ±x.xx%）")

    # D3：必须引用月度热力图，且文件真实存在
    refs = [a or b for a, b in _PNG_REF.findall(text)]
    heat = [r for r in refs if ("热力" in r or "heat" in r.lower() or "月度" in r)]
    info["png_refs"] = heat[:5]
    target = png
    if target is None and heat:
        cand = Path(heat[0])
        target = cand if cand.is_absolute() else (ROOT / cand)
    if png is None and not heat:
        fails.append("D3 交付读数里找不到「月度热力图」PNG 引用 ⇒ 老板要的图没给")
    elif target is None or not Path(target).is_file():
        fails.append(f"D3 月度热力图不存在：{target}")

    # D4：图不能是空图/占位
    if target is not None and Path(target).is_file():
        size = Path(target).stat().st_size
        info.update({"png_path": str(target), "png_bytes": size})
        if size < MIN_PNG_BYTES:
            fails.append(f"D4 月度热力图只有 {size} 字节（< {MIN_PNG_BYTES}）⇒ 空图/占位/画崩")
    return fails, info


# ─────────────────────────── A2：频率迁移 ───────────────────────────
def _cells(line: str) -> list[str]:
    return [c.strip().strip("`").strip() for c in line.strip().strip("|").split("|")]


def _int(s: str) -> int | None:
    m = re.search(r"-?\d+", s or "")
    return int(m.group()) if m else None


def _param_key(cell: str) -> str:
    m = re.search(r"[A-Za-z_][A-Za-z_0-9]*", cell or "")
    return m.group() if m else cell


def parse_freq_table(doc: Path) -> tuple[list[dict], list[str]]:
    """解析标记块内的对照表 → (rows, 问题清单)。每行 = {param, daily, hourly}。"""
    problems: list[str] = []
    if not doc.is_file():
        return [], [f"F1 文档不存在：{doc}"]
    text = doc.read_text(encoding="utf-8", errors="replace")
    if MD_BEGIN not in text or MD_END not in text:
        return [], [f"F1 找不到频率迁移对照表标记块（{MD_BEGIN} … {MD_END}）"]
    block = text.split(MD_BEGIN, 1)[1].split(MD_END, 1)[0]
    rows: list[dict] = []
    header: list[str] = []
    for ln in block.splitlines():
        s = ln.strip()
        if not s.startswith("|"):
            continue
        cells = _cells(s)
        if not header:
            header = cells
            continue
        if all(set(c) <= set(":- ") for c in cells if c) and cells:
            continue                                          # 分隔行 |:--|--:|
        if len(cells) < 3:
            continue
        # 列语义按表头定位，不按位置硬编码（表头变了就红在 F1 上，不会静默错列）
        try:
            i_param = next(i for i, h in enumerate(header) if "参数" in h)
            i_daily = next(i for i, h in enumerate(header) if "日线" in h)
            i_h = next(i for i, h in enumerate(header) if "1h" in h.lower() or "小时" in h)
        except StopIteration:
            return [], ["F1 对照表表头缺「参数 / 日线 / 1h」三列（机器读不出口径）"]
        if max(i_param, i_daily, i_h) >= len(cells):
            continue
        d, h = _int(cells[i_daily]), _int(cells[i_h])
        if d is None or h is None:
            continue
        rows.append({"param": _param_key(cells[i_param]), "daily": d, "hourly": h,
                     "raw": cells[i_param]})
    if not rows:
        problems.append("F1 对照表里解析不出任何「参数 / 日线根数 / 1h 根数」行")
    return rows, problems


def check_freq(doc: Path) -> tuple[list[str], dict]:
    rows, fails = parse_freq_table(doc)
    info: dict = {"doc": str(doc), "rows": len(rows)}
    # F2：根数不变（1h 根数 == 日线根数）；1 根 1h = 1 小时 ⇒ 小时数也应等于根数
    bad = [r for r in rows if r["hourly"] != r["daily"]]
    if bad:
        fails.append("F2 有 %d 行「1h 根数 ≠ 日线根数」⇒ 又按日历时间等价换算了：%s"
                     % (len(bad), "；".join(f"{r['param']} {r['daily']}→{r['hourly']}"
                                           for r in bad[:5])))
    # F3：老板点名的六个数必须都在，且都是「根数不变」
    seen = {(r["param"], r["daily"]) for r in rows}
    miss = [f"{p}={v}" for p, v in _REQUIRED if (p, v) not in seen]
    if miss:
        fails.append("F3 对照表缺这些档位（或根数不是老板口径）：" + " / ".join(miss))
    info["params"] = sorted({r["param"] for r in rows})
    return fails, info


# ─────────────────────────── 判据自检（能红证明） ───────────────────────────
_FREQ_DOC_OK = """# 假文档

{begin（由脚本生成） -->
| 参数 | 日线（根） | 1h（根） | 1h 折合小时 |
|:--|--:|--:|--:|
| `windows[0]` | 15 | 15 | 15 |
| `windows[1]` | 20 | 20 | 20 |
| `windows[2]` | 25 | 25 | 25 |
| `windows[3]` | 30 | 30 | 30 |
| `windows[4]` | 35 | 35 | 35 |
| `vol_win` | 30 | 30 | 30 |
| `gate_ma` | 100 | 100 | 100 |
<!-- 频率迁移对照表:end（别删，判据 质检\\交付口径体检.py 依赖它） -->
""".replace("{begin（由脚本生成） -->", MD_BEGIN + "（由脚本生成） -->")


def self_test() -> tuple[bool, list[str]]:
    """正例必须绿、负例必须红 —— 判据自己也得能被证伪。"""
    import tempfile
    errs: list[str] = []

    def chk(ok: bool, msg: str) -> None:
        if not ok:
            errs.append(msg)

    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        # ── A2 正例 / 负例 ──
        doc_ok = d / "doc_ok.md"
        doc_ok.write_text(_FREQ_DOC_OK, encoding="utf-8")
        f_ok, _ = check_freq(doc_ok)
        chk(not f_ok, f"正例（根数不变表）不该红，实得：{f_ok}")

        doc_bad = d / "doc_bad.md"
        doc_bad.write_text(_FREQ_DOC_OK.replace("| `windows[0]` | 15 | 15 | 15 |",
                                                "| `windows[0]` | 15 | 360 | 360 |"),
                           encoding="utf-8")
        f_bad, _ = check_freq(doc_bad)
        chk(any(x.startswith("F2") for x in f_bad), f"负例（15 天→360 根）必须 F2 红，实得：{f_bad}")

        doc_no = d / "doc_no.md"
        doc_no.write_text("# 空文档\n", encoding="utf-8")
        f_no, _ = check_freq(doc_no)
        chk(any(x.startswith("F1") for x in f_no), f"负例（缺对照表）必须 F1 红，实得：{f_no}")

        # ── A3 正例 / 负例 ──
        png = d / "h.png"
        png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * (MIN_PNG_BYTES + 1))
        md_ok = d / "md_ok.md"
        md_ok.write_text(
            "# 交付读数\n\n- **总收益：+47.19%　+47,192.35 元**（本金 100,000 元）\n"
            f"- **月度收益热力图**：`{png}`（三联）\n", encoding="utf-8")
        fails, _ = check_delivery(md_ok, png)
        chk(not fails, f"正例（总收益+热力图齐）不该红，实得：{fails}")

        md_no_total = d / "md_no_total.md"
        md_no_total.write_text(f"# 交付读数\n\n- 夏普 1.26 / MDD −15.02%\n- 热力图：`{png}`\n",
                               encoding="utf-8")
        fails, _ = check_delivery(md_no_total, png)
        chk(any(x.startswith("D1") for x in fails), f"负例（缺总收益）必须 D1 红，实得：{fails}")

        md_no_money = d / "md_no_money.md"
        md_no_money.write_text(f"# 交付读数\n\n- **总收益：+47.19%**\n- 热力图：`{png}`\n",
                               encoding="utf-8")
        fails, _ = check_delivery(md_no_money, png)
        chk(any("D2" in x and "金额" in x for x in fails),
            f"负例（总收益缺金额）必须 D2 红，实得：{fails}")

        md_no_png = d / "md_no_png.md"
        md_no_png.write_text("# 交付读数\n\n- **总收益：+47.19%　+47,192.35 元**\n", encoding="utf-8")
        fails, _ = check_delivery(md_no_png, None)
        chk(any(x.startswith("D3") for x in fails), f"负例（缺热力图）必须 D3 红，实得：{fails}")

        tiny = d / "tiny.png"
        tiny.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 100)
        fails, _ = check_delivery(md_ok, tiny)
        chk(any(x.startswith("D4") for x in fails), f"负例（空图 100B）必须 D4 红，实得：{fails}")
    return (not errs), errs


# ─────────────────────────── 主流程 ───────────────────────────
def main(argv: list) -> int:
    guard_argv(_KNOWN_FLAGS, __doc__, value_flags=_VALUE_FLAGS, command="交付口径体检",
               allow_positional=False,
               examples=("交付口径体检.py --md 工作区\\X\\交付读数.md --png 工作区\\X\\月度收益热力图.png",
                         "交付口径体检.py --doc .agents\\docs\\策略研发方法论.md",
                         "交付口径体检.py --self-test"),
               flag_help={"--md": "交付读数 md（A3 判据）",
                          "--png": "月度热力图 PNG（缺省从 md 的引用里取）",
                          "--doc": "策略研发方法论（A2 判据；缺省读仓内正本）",
                          "--self-test": "只跑判据自证（正例绿/负例红）",
                          "--json": "机器接口 envelope schema=1"})
    as_json = "--json" in argv

    def _val(flag: str) -> str | None:
        if flag in argv:
            i = argv.index(flag)
            return argv[i + 1] if i + 1 < len(argv) else None
        return None

    if "--self-test" in argv:
        ok, errs = self_test()
        for e in errs:
            print(f"  ✗ {e}")
        print("判据自证：" + ("PASS" if ok else "FAIL"))
        if as_json:
            emit_verdict("交付口径体检", "PASS" if ok else "FAIL", errs, extra={"mode": "self-test"})
        return 0 if ok else 1

    md_s, png_s = _val("--md"), _val("--png")
    doc_s = _val("--doc")
    if not md_s and not doc_s:
        print("bad_args: 至少给 --md（交付读数）或 --doc（策略研发方法论）；--help 看用法")
        return 2

    all_fails: list[str] = []
    detail: dict = {}
    if doc_s is not None:
        p = Path(doc_s) if doc_s else DOC_DEFAULT
        fails, info = check_freq(p)
        all_fails += [f"[A2] {x}" for x in fails]
        detail["freq"] = info
        print(f"【A2 频率迁移口径】{p}")
        rows = info.get("rows", 0)
        print(f"  对照表 {rows} 行；参数 {', '.join(info.get('params') or []) or '—'}")
    if md_s:
        p = Path(md_s)
        fails, info = check_delivery(p, Path(png_s) if png_s else None)
        all_fails += [f"[A3] {x}" for x in fails]
        detail["delivery"] = info
        print(f"【A3 交付读数】{p}")
        print(f"  总收益行 {info.get('totals_lines', 0)} 行 / 金额 {'✓' if info.get('has_amount') else '✗'}"
              f" / 百分比 {'✓' if info.get('has_pct') else '✗'}"
              f" / 图 {info.get('png_bytes', 0)} 字节")

    for f in all_fails:
        print(f"  ✗ {f}")
    verdict = "PASS" if not all_fails else "FAIL"
    print(f"  ==> {verdict}（红 {len(all_fails)} 条）")
    if as_json:
        emit_verdict("交付口径体检", verdict, all_fails, extra={"detail": detail})
    return 0 if verdict == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
