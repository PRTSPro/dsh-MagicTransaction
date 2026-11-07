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


# ─────────────────────────── B1/B2：交付**可读性**（2026-11-08 加）───────────────────────────
#: 内部/自定义术语 → 人话名。出现在**交付**里且同一文件**没给过人话定义** ⇒ 判红。
#:
#: 为什么需要（老板 2026-11-07/11-08 的连续追问，`session-0dcb954a` / `session-7949db1a`）：
#: 「你站回入场价什么意思」/「什么叫抬到 1% 后抬到入场价」/「你止盈设的是多大的窗口」/
#: 「有 ~91% 的 panic 持仓在下一根 4h 被调度层平掉这个什么意思」—— 全是**术语没落地**，
#: 而交付本身"数字齐全、格式规整"，A2/A3 一条都抓不到。
#:
#: 🔴 词表**刻意排除** `cap`（市值 / market cap）、`span`（区间）、`leg`（英文单词）：
#: 2026-11-08 实测这三个在真实交付里大量出现且**不是**内部术语，收进来会造成不可控假红
#: （40 个样本里立刻多出 9 条误报）。收敛原则：**宁可漏报，不误报** —— 误报会让判据被删掉。
JARGON: dict[str, str] = {
    "prio": "优先级",
    "weight_rebalance": "权重再平衡（把总敞口按新权重重新分配）",
    "depth_prio": "深度优先级",
    "qty": "下单数量",
    "notional": "名义金额",
    "frac": "仓位比例",
    "槽位": "独立仓位单元",
    "腿": "策略的一条独立方向（多/空各算一条）",
    "gate_ma": "市场闸均线",
    "vol_win": "波动率窗口",
}

#: 「这句话就是在给人话定义」的提示词（同行 ±40 字内命中即算定义过）
_DEF_HINTS = ("人话", "通俗", "也就是", "即", "指的是", "意思是", "口径", "定义", "内部名")

#: 「这句话在解读图表/读数」的提示词（B2 的替代通道之一）
_INTERP_KEYS = ("这张图", "这段数", "上图", "下图", "读数说明", "说明什么", "解读", "意味着")

#: 判定"这是策略/回测类交付"的提示词（B2 只对这类要求图/解读）。
#: ⚠️ 刻意**不含**「敞口」：它是风控/资金管理文档的常用词（实测一句"总敞口按新权重重新分配"
#: 就把纯口径文档判成了"策略交付"⇒ B2 假红）。宁可漏判成"不是策略交付"，不误伤。
_BT_HINTS = ("回测", "策略", "绩效", "夏普", "verdict", "净值曲线")


def _term_re(term: str) -> "re.Pattern[str]":
    """ASCII 术语要词边界（否则 `prio` 会命中 `priority`）；中文术语直接字面匹配。"""
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", term):
        return re.compile(r"(?<![A-Za-z0-9_])" + re.escape(term) + r"(?![A-Za-z0-9_])")
    return re.compile(re.escape(term))


def plain_defined(text: str, term: str) -> bool:
    r"""同一文件里出现过 term 的**人话定义**吗（四类写法任一，纯函数）。

    ① `term（≥6 字说明）`（本仓最常用）；② term 同行 ±40 字内出现「人话/也就是/指的是/口径…」；
    ③ 硬性约定 3b 的写法 `真实口径（内部名 term）`；④ `term：<≥4 字说明>`（词典式一行）。
    ⚠️ 刻意**宽松**（宁可漏报不误报）：判据的目的是"别让老板为听懂去核实我的逻辑"，
    不是"卡死写法"；写清楚了就放过。
    """
    #: ① `term（…）` —— 允许中间夹反引号/引号（交付里常写成 `` `term`（说明） ``，实测漏判过）
    if re.search(re.escape(term) + r"[`』」]?\s*[（(]([^）)\n]{6,})[）)]", text):
        return True
    if re.search(re.escape(term) + r"[`』」]?\s*[：:]\s*\S{4,}", text):
        return True
    for m in _term_re(term).finditer(text):
        seg = text[max(0, m.start() - 40):m.end() + 40]
        if any(h in seg for h in _DEF_HINTS):
            return True
    return bool(re.search(r"真实口径[^\n]{0,24}" + re.escape(term), text))


def _png_exists(ref: str) -> tuple[bool, int]:
    p = Path(ref)
    p = p if p.is_absolute() else (ROOT / p)
    try:
        return (p.is_file(), p.stat().st_size if p.is_file() else 0)
    except OSError:
        return (False, 0)


def check_readable(md: Path) -> "tuple[list[str], dict]":
    r"""B1 术语门 + B2 解读门 → (红清单, 明细)。空清单 = 绿。"""
    fails: list[str] = []
    info: dict = {"jargon_hits": {}, "png_refs": 0, "png_ok": False,
                  "interp_lines": 0, "is_bt": False}
    if not md.is_file():
        return ([f"B0 交付文件不存在：{md}"], info)
    text = md.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()

    # ── B1：术语必须先给人话定义 ──
    for term, plain in JARGON.items():
        if not _term_re(term).search(text):
            continue
        if plain_defined(text, term):
            continue
        ln = next((i + 1 for i, s in enumerate(lines) if _term_re(term).search(s)), 0)
        info["jargon_hits"][term] = ln
        fails.append(
            "B1 「%s」（人话＝%s）出现在第 %d 行，但**同一文件里没给过人话定义** ⇒ 老板读不懂；"
            "补法：`%s（%s：一句话说清）` 或 `真实口径（内部名 %s）`"
            % (term, plain, ln, term, plain, term))

    # ── B2：策略/回测类交付必须给图或解读句 ──
    is_bt = (any(k in str(md) for k in ("回测", "策略"))
             or any(k in text for k in _BT_HINTS))
    info["is_bt"] = is_bt
    if is_bt:
        refs = [a or b for a, b in _PNG_REF.findall(text)]
        info["png_refs"] = len(refs)
        big = [(r, n) for r, n in ((r, _png_exists(r)[1]) for r in refs) if n >= MIN_PNG_BYTES]
        info["png_ok"] = bool(big)
        interp = [s for s in lines
                  if any(k in s for k in _INTERP_KEYS) and len(s.strip()) >= 20 and re.search(r"\d", s)]
        info["interp_lines"] = len(interp)
        if not big and not interp:
            fails.append(
                "B2 策略/回测类交付**既没有可用图**（存在且 ≥%d KB 的 PNG）**也没有一句解读**"
                "（「这张图/这段数说明什么」且 ≥20 字含数字）⇒ 老板看不出结论从哪来；"
                "补法：贴月度热力图，或写一行 `> 这张图说明：<读数> ⇒ <结论>`" % (MIN_PNG_BYTES // 1024))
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

    def chk(ok: bool, msg: str, detail: str = "") -> None:
        # 第三个参数（2026-11-08 加）：失败时把实测值带上 —— 只说"红了"没法判是判据坏了还是夹具坏了
        if not ok:
            errs.append(msg + (f"　[实际] {detail}" if detail else ""))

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

        # ── B1/B2（2026-11-08 加）：交付可读性 6 例 ──────────────────────────────
        # 老板原话（2026-11-07/08）：「你站回入场价什么意思」「什么叫抬到 1% 后抬到入场价」
        # 「你止盈设的是多大的窗口」—— 数字齐全但术语没落地，A2/A3 一条都抓不到。
        md_jargon = d / "md_jargon.md"
        md_jargon.write_text("# 交付\n\n- 本轮把 weight_rebalance 切成 2 档，prio=1 先跑\n",
                             encoding="utf-8")
        f_j, i_j = check_readable(md_jargon)
        chk(len(f_j) >= 2 and any("weight_rebalance" in x and "第 3 行" in x for x in f_j),
            "B1 负例：`weight_rebalance`/`prio` 无定义 ⇒ 必须红且点名术语与行号", str(f_j[:2]))

        md_def = d / "md_def.md"
        md_def.write_text(
            "# 交付\n\n- `weight_rebalance`（权重再平衡：把总敞口按新权重重新分配）切成 2 档\n"
            "- `prio`：优先级，数字越小越先跑\n", encoding="utf-8")
        f_d, _ = check_readable(md_def)
        chk(not any(x.startswith("B1") for x in f_d),
            "B1 正例：同一文件给了人话定义 ⇒ 不红", str(f_d[:2]))

        md_real = d / "md_real.md"
        md_real.write_text("# 交付\n\n- 真实口径（内部名 prio）= 1：先跑这条腿（腿：独立方向之一）\n",
                           encoding="utf-8")
        f_r, _ = check_readable(md_real)
        chk(not any(x.startswith("B1") for x in f_r),
            "B1 正例：硬性约定 3b 的 `真实口径（内部名 X）` 写法也算定义", str(f_r[:2]))

        md_bt = d / "bt_nochart.md"
        md_bt.write_text("# 策略回测交付\n\n- **总收益：+31.2%　+31,204 元**\n- 夏普 1.12\n",
                         encoding="utf-8")
        f_b, i_b = check_readable(md_bt)
        chk(any(x.startswith("B2") for x in f_b),
            "B2 负例：策略/回测类交付**无图无解读** ⇒ 必须红",
            f"{f_b[:1]} is_bt={i_b.get('is_bt')}")

        md_bt2 = d / "bt_chart.md"
        md_bt2.write_text("# 策略回测交付\n\n- **总收益：+31.2%　+31,204 元**\n\n"
                          "> 这段数说明：4 月回撤 −12%，主因是单腿止损触发 71% 的回合。\n",
                          encoding="utf-8")
        f_b2, i_b2 = check_readable(md_bt2)
        chk(not any(x.startswith("B2") for x in f_b2),
            "B2 正例：有一句「这段数说明…」（≥20 字含数字）⇒ 不红",
            f"{f_b2[:1]} interp={i_b2.get('interp_lines')}")

        md_en = d / "md_en.md"
        md_en.write_text("# 交付\n\n- 市值（market cap）排名前 50；时间区间（time span）90 天；leg 三条\n",
                         encoding="utf-8")
        f_e, _ = check_readable(md_en)
        chk(not any(x.startswith("B1") for x in f_e),
            "B1 反误报：`cap`/`span`/`leg` 是英文本义，**不得**判红（词表已排除）", str(f_e[:2]))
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
        # B1/B2（2026-11-08 加）：只对**显式指定的人工交付**判（不宽扫 —— 宽扫会把机器产物
        # 和工作日志当交付判红，实测 40 样本 9/30 条误报）。`--md` 就是"这份是要给人读的"的声明。
        r_fails, r_info = check_readable(p)
        all_fails += [x for x in r_fails]        # 已带 B1/B2 前缀，不再加 [A3]
        detail["readable"] = r_info
        print(f"【B1 术语门】命中未定义的内部术语 {len(r_info.get('jargon_hits') or {})} 个"
              + ("：" + "、".join(r_info["jargon_hits"]) if r_info.get("jargon_hits") else ""))
        print(f"【B2 解读门】策略/回测类={r_info.get('is_bt')} / 图引用 {r_info.get('png_refs', 0)} 个"
              f"（≥{MIN_PNG_BYTES // 1024}KB 的 {'✓' if r_info.get('png_ok') else '✗'}）"
              f" / 解读句 {r_info.get('interp_lines', 0)} 行")

    for f in all_fails:
        print(f"  ✗ {f}")
    verdict = "PASS" if not all_fails else "FAIL"
    print(f"  ==> {verdict}（红 {len(all_fails)} 条）")
    if as_json:
        emit_verdict("交付口径体检", verdict, all_fails, extra={"detail": detail})
    return 0 if verdict == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
