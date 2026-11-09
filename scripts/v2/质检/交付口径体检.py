# -*- coding: utf-8 -*-
r"""交付口径体检 —— 能变红的**交付口径**判据：读数齐全（A3）/ 频率迁移（A2）/ 可读性（B1·B2）/
讲得清（B3·B4·B5）/ **收益率量纲（B6，2026-11-10 加）**。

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

### B6 `--md <交付读数.md>` —— **收益率量纲**（2026-11-10 加）

立单事实（**不是老板原话** —— 他不是提出方）：2026-11-09 23:0x，幕僚长在 staff 会话 `a5fc99d5` 里
向老板汇报加密重构 P-1 的影响，写的是「总收益 **+31.43% → 约 −10.4%**」，并据此建议"紧急派生产模式
核实实盘盈亏"。复核后是**错 100 倍**：`报告\回测\...\report.md:13` 的 `total_return` = **31.42538855
是分数**（= **+3142.54%**），被当成百分数读；反推 `equity_curve.csv` 首行 100,000 → 末行
**3,242,538.86**，`3242538.86/100000 − 1 = 31.425389` 与其一致。正确结论：末值 −4.5%（32.4x→31.0x）、
MDD 19.57%→19.68%（+0.11pp）、**仍合格**。老板**已经看过错的那一版** —— 属"差点拿着错数做决策"。

| 编号 | 判据 | 红时说明什么 |
|:--|:--|:--|
| B6a | 收益类读数的数字**没带量纲标记**（`%` / `％` / `倍` / 「分数」） | 裸数字 = 量纲不明（`total_return: 31.42538855` 就是这一类） |
| B6b | **头条总收益**读数与同文权益反推值**差 ≥8 倍** | 分数当百分数（`+31.43%` 实为 `+3142.54%`），错 100 倍 |
| B6c | **头条总收益**读数同文**既无期末权益也无收益金额** ⇒ 反推不了 | 读数不可核对 ⇒ 老板没法自己验，正是 11-09 那次 |

条件（a）量纲标记 与（b）可反推核对**都要满足，任一不满足即红**；（b）只压**头条**读数
（`总收益`/`累计收益`/`区间收益`/`total_return`），不压月度/季度/基准收益率 —— 那些天然没有
期末权益可配，压全体会把正常交付判成红（**误报会让判据被删掉**，与 B1/B3 同一条收敛原则）。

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


# ═════════════ B3/B4/B5：老板"看不懂"的**三种真实形态**（2026-11-09 加）═════════════
#: 立单证据（老板 2026-11-08 当天原话，`session-cb4b927d` 归档）：
#:   ① 「你归因的的引擎层原因是什么，我没太看懂」
#:   ② 「（减太多 → 释放保证金 → 后续仓位更大）这是为什么，**什么机制**造成的」
#:   ③ 「**规则全关** 这个里面的规则是什么」/ 「引擎层」/ 腿名 lb·sh·ub / bar12
#:   ④ 「讲道理 1.135% 是先亏后赢的亏损峰值中位数吧，**为什么超过 3% 的止损会爆增**」
#: ⇒ B1 只查 10 个生词（prio/frac/腿…），上面四类**一条都抓不到**：①③ 是"用了内部概念没解释"，
#:   ② 是"只给链条不给机制"，④ 是"两个读数互相打架却没人点名"。
#: 判据设计原则（与 B1 同款）：**宁可漏报，不误报** —— 误报会让判据被删掉。

#: B4 词表：**内部概念 / 开关名 / 腿名**（老板点名的那批）。
#: ⚠️ 与 B1 的 `JARGON` 分开维护：这些词里有 2 字母缩写（`lb`/`sh`/`ub`），
#:    必须用**更紧的词边界**（否则 `.sh` 路径、URL、`XXub` 都会假红），而 B1 的边界口径**不许动**（那属放宽）。
JARGON2: dict[str, str] = {
    "lb": "布林下轨做多腿",
    "sh": "下跌后反弹做空腿",
    "ub": "布林上轨做多腿",
    "bar5": "入场后第 5 根 15m K 线（t_fill+75min）",
    "bar12": "入场后第 12 根 15m K 线（t_fill+180min）",
    "bar16": "入场后第 16 根 15m K 线（到期那根）",
    "precise_on": "腿级精确减仓**总开关**",
    "cut5_on": "bar5 减仓开关",
    "cut12_on": "bar12 平仓开关",
    "reduce_only": "只减不增标志（引擎只让平仓/减仓行带 leg）",
    "规则全关": "把本轮新加的规则全部关掉（= 空转基线，与锚点等价性用）",
    "引擎层": "引擎代码实现层（对齐策略层：同一决策在引擎里怎么执行）",
    "MTF": "多周期共振过滤",
    "盯市": "逐 bar 按 mark 价重估持仓（MTM，含未实现盈亏）",
}

#: 2 字母/短 ASCII 词用**紧边界**：前后不许接字母数字，且左边不许是 `. / \ - @`（挡掉 `run.sh`、路径、URL）
_TIGHT_TERMS = {"lb", "sh", "ub"}


def _term_re_tight(term: str) -> "re.Pattern[str]":
    if term in _TIGHT_TERMS:
        return re.compile(r"(?<![A-Za-z0-9_.@/\\-])" + re.escape(term) + r"(?![A-Za-z0-9_])")
    return _term_re(term)


#: 括号里这些内容**不算解释**（是状态值/开关档，不是人话）；2026-11-09 实测：
#: `bar12（无延迟）` / `cut12_on=True` 这种写法在真实交付里大量出现，若都算"定义过"则 B4 形同虚设。
_NOT_DEF = re.compile(r"^(?:true|false|on|off|开|关|开启|关闭|启用|禁用|无延迟|有延迟|"
                      r"[01]|0\.\d+|\d+(?:\.\d+)?%?)$", re.I)


def plain_defined2(text: str, term: str) -> bool:
    """B4 专用"给过人话解释"判定 —— 比 B1 的 `plain_defined` **多认一条**补充通道。

    ⚠️ 这是**新判据自己的**宽松度，不是放宽 B1（B1 仍走 `plain_defined`，一字未改）：
      ⑤ `term（≥2 字）`：把 `盯市（MTM）` / `lb（布林下轨做多）` 这类短注也算落地；
         —— 但**状态值不算**（`bar12（无延迟）`、`cut12_on=True` 都不是解释，见 `_NOT_DEF`）。
    """
    if plain_defined(text, term):
        return True
    for m in re.finditer(re.escape(term) + r"[`』」]?\s*[（(]([^）)\n]{2,})[）)]", text):
        if not _NOT_DEF.match(m.group(1).strip()):
            return True
    return False


#: 因果箭头（`→ ⇒ -> =>`）；数值前后对比也用它，所以还要下面的"叙述型"过滤
_ARROW = re.compile(r"(?:→|⇒|->|=>)")
_DIGIT = re.compile(r"\d")
#: 括号内因果链：`（A ⇒ B ⇒ C）` —— 老板 2026-11-08 引用的正是这种形态
_PAREN_CHAIN = re.compile(r"[（(【「]([^（）()【】「」\n]{4,90}?)[）)】」]")
#: "这条链是被当作解释给出的"的因果连接词（**不含箭头**：`⇒` 是链条分隔符，含它等于不判）
_CAUSAL_WORD = re.compile(r"因为|由于|所以|因此|导致|造成|使得|机制|原因|解释|结果是|带来的|才会")
_DIST_WORD = re.compile(r"分布|分位|p50|p75|p90|中位|中位数|占比|直方图|histogram", re.I)
#: "点名叫落差"的写法（把"中位 X% 远小于止损 Y%，所以…"这类句子认出来）
_GAP_WORD = re.compile(r"远小|小于|低于|以内|之内|这一段|这一档|砍在|落在|介于|覆盖|才|所以|因此|"
                       r"解释|说明|这就是为什么")


def _chain_prose(node: str) -> bool:
    """这一环算不算**中文短语**（= 人话叙述，而不是代码/字段名）。

    2026-11-09 实测（扫 11-08 全部 154 份工作区交付）：不加这条会假红 5 条 ——
    `symbol→leg→份额`、`time→ts_code→action DESC`、`def check_read(...) -> tuple[...]`、
    `"DuckDB 落临时→pandas 读回→to_parquet"` 这些是**数据流/函数签名/流程**，不是"机制没讲"。
    口径：**≥2 个汉字 且 英文字母 ≤4**（允许 `后续按 frac 开的仓更大` 这种夹一个短词的写法）。
    """
    cjk = sum(1 for c in node if "\u4e00" <= c <= "\u9fff")
    ascii_alpha = sum(1 for c in node if c.isascii() and c.isalpha())
    return cjk >= 2 and ascii_alpha <= 4


def _narrative_chains(text: str, lines: list) -> list:
    """挑出**叙述型因果链**：→ (行号, 链原文, 节点表, 链起止字符位置)。

    为什么这些过滤（每条都是实测出来的，别删）：
      · **≥3 节点**：`A → B` 只是对比，`A → B → C` 才是"链"；
      · **每环都得是中文字短语**（`_chain_prose`）：真实交付里 `→` 大量出现在
        **数值对比**（`18.7302% → 18.4671%`）与**代码/数据流**（`symbol→leg→份额`）里，那不是机制链；
      · **整行无数字**（对非括号链）：纯叙述才算；带数字的行多是读数对比；
      · **跳过含 `公式` / `=` 的行**：公式推导链（`决策戳 T ⇒ 成交 bar ⇒ 成交价 = close(T)`）自带定义，
        不是"没讲机制"（2026-11-09 实测在 `MagicR5_精确化腿减仓\\报告.md:75` 假红过一条）。
    """
    out = []

    def _ok(nodes: list, ctx: str) -> bool:
        if len(nodes) < 3 or not all(_chain_prose(x) for x in nodes):
            return False
        # 必须是**被当作解释给出的**链：同一行（括号链取整行）要有因果连接词。
        # ⚠️ 因果词表**不含箭头本身**（`⇒` 是链的分隔符，含它等于不判）；
        #    2026-11-09 实测：不加这条会把流程链当机制链（`理解→派单→验收→汇报`、
        #    `数据→研究→策略→回测`、`观测→判别→派单→记账` 全是工作流，不是"没讲机制"）⇒ 假红 8 条。
        return bool(_CAUSAL_WORD.search(ctx))

    # ① 括号内链：`（A ⇒ B ⇒ C）` —— 老板 2026-11-08 引用的就是这种形态
    for mm in _PAREN_CHAIN.finditer(text):
        inner = mm.group(1)
        nodes = [x.strip() for x in _ARROW.split(inner)]
        ln_s = text.rfind("\n", 0, mm.start()) + 1
        ln_e = text.find("\n", mm.end())
        ctx = text[ln_s:ln_e if ln_e >= 0 else len(text)]
        if _ok(nodes, ctx):
            out.append((text.count("\n", 0, mm.start()) + 1, inner, nodes, mm.start(), mm.end()))
    # ② 行内链（整行无数字、无公式）
    for i, ln in enumerate(lines):
        if "公式" in ln or "=" in ln or _DIGIT.search(ln):
            continue
        nodes = [x.strip() for x in _ARROW.split(ln)]
        if _ok(nodes, ln):
            pos = sum(len(x) + 1 for x in lines[:i])
            out.append((i + 1, ln, nodes, pos, pos + len(ln)))
    return out


def _bigrams(s: str) -> set:
    cs = [c for c in s if "\u4e00" <= c <= "\u9fff"]
    return {"".join(cs[i:i + 2]) for i in range(len(cs) - 1)}


def check_explainable(md: Path) -> "tuple[list[str], dict]":
    r"""B3 机制链 / B4 内部概念 / B5 读数自洽 → (红清单, 明细)。空清单 = 绿。

    只对**显式声明的人工交付**（`--md`）判 —— 与 B1/B2 同一边界，不宽扫机器产物。

    ### B3 机制链门（U36/U42）—— 判据 = **一条因果链不许只出现一次**
    老板 2026-11-08 原话：「（减太多 → 释放保证金 → 后续仓位更大）这是为什么，什么机制造成的」
    —— 箭头链**不是解释**：读者不知道每个箭头凭什么成立。判据落地为：
    **链上 ≥2/3 的节点必须在链行之外各有 ≥2 个中文 bigram 重现**（= 这条链在别处被讲过第二遍）。
    · 为什么是 2/3 而不是全部：节点措辞会换（`释放保证金` vs `保证金释放`），要求 100% 会假红；
    · 为什么每节点要 ≥2 个 bigram：单个 bigram（`触发`/`不同`/`实测`）太容易偶然重现 ⇒ 等于没判。

    ### B4 内部概念门（U55/U36）
    `JARGON2` 里的内部概念/开关名/腿名在交付里出现，且同一文件没给解释 ⇒ 红。

    ### B5 读数不自洽门（U89）
    · B5a：报了"阈值触发 N 笔/暴增"却全无分布/分位依据 ⇒ 读者判不出正常还是异常 ⇒ 红；
    · B5b：同时给了止损线 S 与中位数 M，且 `M < S`（大多数回合按理碰不到止损）却**没有一行点名
      这个落差** ⇒ 红 —— 这正是老板 2026-11-08 自己动手算的那笔账。
    """
    fails: list[str] = []
    info: dict = {"chains": 0, "chain_reds": 0, "jargon2": {}, "threshold_hits": 0,
                  "median_pct": [], "stop_pct": None}
    if not md.is_file():
        return ([f"B0 交付文件不存在：{md}"], info)
    text = md.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()

    # ── B3 机制链门 ──
    chains = _narrative_chains(text, lines)
    info["chains"] = len(chains)
    for ln_no, raw, nodes, s0, s1 in chains:
        rest = text[:max(0, s0)] + "\n" + text[s1:]          # 链自身之外的全部正文
        rbg = _bigrams(rest)
        explained = [n for n in nodes if len(_bigrams(n) & rbg) >= 2]
        need = -(-2 * len(nodes) // 3)                       # ⌈2N/3⌉
        if len(explained) < need:
            info["chain_reds"] += 1
            miss = [n for n in nodes if n not in explained]
            fails.append(
                "B3 第 %d 行的因果链「%s」**只有 %d/%d 环在别处被讲过**（缺：%s）⇒ 箭头不等于解释，"
                "老板只能看到一句没落地的因果（2026-11-08：「这是为什么，什么机制造成的」）；"
                "补法：给每一环写一句「为什么这条成立」（带读数）"
                % (ln_no, "→".join(n[:14] for n in nodes[:4]), len(explained), len(nodes),
                   "、".join(x[:14] for x in miss[:3])))

    # ── B4 内部概念/开关名/腿名 没解释就用了（U55「规则全关」里的"规则"、U36「引擎层」、腿名、bar12）──
    for term, plain in JARGON2.items():
        rex = _term_re_tight(term)
        if not rex.search(text):
            continue
        if plain_defined2(text, term):
            continue
        ln = next((i + 1 for i, s in enumerate(lines) if rex.search(s)), 0)
        info["jargon2"][term] = ln
        fails.append(
            "B4 「%s」（人话＝%s）出现在第 %d 行，但同一文件里没给过解释 ⇒ 老板可能根本不知道这个开关/"
            "腿名/记号是什么（2026-11-08：「规则全关 这个里面的规则是什么」）；补法：`%s（%s）`"
            % (term, plain, ln, term, plain))

    # ── B5 读数逻辑不自洽要**点名**（U89）──
    # B5a：阈值触发率必须带分布依据（说了"触发 N 笔/暴增"就得给分布）
    trig = [(i + 1, s) for i, s in enumerate(lines)
            if re.search(r"(?:触发|命中|被止损|爆仓|止损)[^\n]{0,20}\d+\s*(?:笔|次)", s)
            or re.search(r"(?:暴增|爆增|激增|骤增|翻倍)", s)]
    info["threshold_hits"] = len(trig)
    if trig:
        has_dist = any(_DIST_WORD.search(s) and _DIGIT.search(s) for s in lines)
        if not has_dist:
            fails.append(
                "B5 第 %d 行报了阈值触发读数（「%s」），但全文**没有分布/分位依据** ⇒ 读者无法判断这个"
                "触发量是正常还是异常（2026-11-08：「为什么超过 3%% 的止损会爆增」）"
                % (trig[0][0], trig[0][1].strip()[:60]))
    # B5b：中位 M < 止损线 S ⇒ 大多数回合本来就不该被止损，必须点名这个落差
    #   ⚠️ 取数**只认紧邻**（`止损 3%` / `20% 止损`）：2026-11-09 实测松口径会把表格里的
    #      `| 动态止损 前20根最低 | 163.36% |`（那是收益）和 `止损触发率 24.43%` 当成止损档位
    #      ⇒ 337 份真实交付里假红 2 份。宁可漏报：抓不到 S 就不判。
    stops = [float(x) for x in re.findall(r"止损(?:线|位|档|设|设为|为|在|[=:：])?\s*(\d+(?:\.\d+)?)\s*%", text)]
    stops += [float(x) for x in re.findall(r"(\d+(?:\.\d+)?)\s*%\s*(?:的)?止损", text)]
    stops = [x for x in stops if 0 < x <= 100]           # >100% 不是止损档位（是收益/涨幅）
    meds = [float(x) for x in re.findall(r"(?:中位数?|p50)[^\n]{0,12}?(\d+(?:\.\d+)?)\s*%", text)]
    meds += [float(x) for x in re.findall(r"(\d+(?:\.\d+)?)\s*%[^\n]{0,8}?中位", text)]
    if stops and meds:
        s_min, m_min = min(stops), min(meds)                 # 最紧的那条止损线最该被解释
        info["stop_pct"], info["median_pct"] = s_min, sorted(set(meds))[:4]
        if m_min < s_min:
            def _num_in(x: float, s: str) -> bool:
                return any(t in s for t in ("%g" % x, "%.1f" % x, "%.2f" % x, "%.3f" % x))
            named = [s for s in lines
                     if _GAP_WORD.search(s) and (_num_in(m_min, s) or _num_in(s_min, s))
                     and (_DIST_WORD.search(s) or "触发" in s or "笔" in s)]
            if not named:
                fails.append(
                    "B5 中位数 %.4g%% < 止损线 %.4g%%（大多数回合按理碰不到止损），但交付里**没有一行"
                    "点名这个落差** ⇒ 老板得自己算（2026-11-08 原话：「讲道理 1.135%% 是先亏后赢的亏损"
                    "峰值中位数吧，为什么超过 3%% 的止损会爆增」）；补法：写一行「中位 %.4g%% 远小于 "
                    "止损 %.4g%%，所以 N 笔里 M 笔是被止损线砍掉的」" % (m_min, s_min, m_min, s_min))
    return fails, info


# ═════════════ B6：收益率量纲门（2026-11-10 加）═════════════
#: 立单事实（**不是老板原话** —— 他不是提出方）：2026-11-09 23:0x，幕僚长在 staff 会话 `a5fc99d5`
#: 里向老板汇报加密重构 P-1 的影响，写「总收益 **+31.43% → 约 −10.4%**」并据此建议"紧急派生产模式
#: 核实实盘盈亏"。复核是**错 100 倍**：
#:   · `报告\回测\...\report.md:13` 的 `total_return` = **31.42538855 是分数**（= **+3142.54%**），
#:     被当成百分数读；
#:   · 反推验证：`equity_curve.csv` 首行 100,000 → 末行 **3,242,538.86**，
#:     `3242538.86/100000 − 1 = 31.425389`，与 `total_return` 一致；
#:   · 正确结论：末值 −4.5%（32.4x→31.0x）、MDD 19.57%→19.68%（+0.11pp）、**仍合格**。
#: 老板**已经看过错的那一版** —— 属"差点拿着错数做决策"。
#: 纪律依据（既有铁律，不新造）：`AGENTS.md` 硬性约定 3b「汇报口径 = 真实交易口径……不许把一个
#: 概念说成另一个」+ 技能 `backtest-cli` 的 verdict 交付读数口径。
#:
#: 判据 = **两条件都要满足，任一不满足即红**：
#:   (a) **量纲标记**：收益类读数的数字必须带 `%` / `％` / `倍` / 「分数」之一；
#:   (b) **可反推核对**：**头条总收益**读数还必须在同文里有「期末权益 + 初始权益」（或「收益金额 +
#:       本金」），且反推出的比例与读数**同量纲**（差 ≥8 倍 ⇒ 红，正是"分数当百分数"那一类）。
#: 🔴 (b) 只压**头条**读数（`总收益`/`累计收益`/`区间收益`/`total_return`），不压
#:    `收益率`/`年化收益`/`return` 全体 —— 月度/季度/基准/逐笔收益率天然没有期末权益可配，
#:    压全体会把正常交付判成红（**误报会让判据被删掉**，与 B1/B3 同一条收敛原则）。
_B6_T1 = re.compile(r"(?:总收益率|总收益|累计收益|区间收益|total_return|total\s+return)", re.I)
_B6_T2 = re.compile(r"(?:收益率|年化收益|(?<![A-Za-z0-9_])return(?![A-Za-z0-9_]))", re.I)
_B6_NUM = re.compile(r"[-+−]?\s*(\d[\d,]*(?:\.\d+)?)")
_B6_UNIT = re.compile(r"\s*(%|％|倍)")
_B6_FRAC = re.compile(r"分数")
#: 关键词与数字之间出现这些 ⇒ 是**公式/口径定义**（`总收益率 = 期末权益 ÷ 初始权益 − 1`），不是读数
_B6_FORMULA = ("÷", "×", "/", "期末", "初始", "本金", "权益", "净值", "归一")
#: 数字后面紧跟钱单位 ⇒ 这是**金额**不是收益率（`总收益：+1,005,155 元（+1005.16%）` 的第一个数）
_B6_MONEY_AFTER = re.compile(r"\s*(?:元|USDT|USD|U\b)")
_B6_END = re.compile(
    r"(?:期末(?:权益|净值|资产|资金|余额)|期末|末值|最终(?:权益|净值|资产|资金)|"
    r"ending\s+equity|final\s+equity)[^\n\d]{0,16}?(\d[\d,]*(?:\.\d+)?\s*万?)", re.I)
_B6_START = re.compile(
    r"(?:初始(?:权益|净值|资产|资金|余额)|初始|本金|起始(?:权益|净值|资产|资金)|"
    r"资金\s*[:：]|starting\s+equity|initial\s+(?:equity|capital))[^\n\d]{0,16}?(\d[\d,]*(?:\.\d+)?\s*万?)",
    re.I)
_B6_MONEY = re.compile(r"([-+]?\d[\d,]*(?:\.\d+)?)\s*(?:元|USDT|USD|U\b)")
#: 量纲错的判红带：**只抓"差一个数量级"**（11-09 那条 = 31.43 vs 3142.54 ⇒ 比值 0.01），
#: 不抓口径差（交付口径 vs 曲线口径的差是 pp 级、实测最大 4.15pp，永远进不了这个带）。
_B6_RATIO_LO, _B6_RATIO_HI = 8.0, 1250.0


def _b6_val(raw: str) -> float:
    """`1,005,155` / `10 万` / `−19.64` → float。"""
    s = raw.replace(",", "").replace("−", "-").strip()
    mul = 10000.0 if s.endswith("万") else 1.0
    return float(s.rstrip("万")) * mul


def _b6_mask_fences(text: str) -> str:
    """围栏代码块里的 `return 0.5` 之类不是交付读数 —— 抹成空格，但**保留换行**。

    🔴 必须保留 `\\n`：行号是判红消息的一部分（"第 N 行"），把围栏内的换行也抹掉会让
    后面所有行号整体前移（2026-11-10 实测：`NOTES.md` 的真实行号 476 被报成 457）。
    """
    m = list(text)
    for mm in re.finditer(r"```.*?```", text, re.S):
        for i in range(mm.start(), mm.end()):
            if m[i] not in "\r\n":
                m[i] = " "
    return "".join(m)


def _b6_unit(scan: str, num_start: int, num_end: int) -> "str | None":
    """读数的量纲标记：紧跟的 `%` / `％` / `倍`，或附近出现「分数」。"""
    um = _B6_UNIT.match(scan[num_end:num_end + 4])
    if um:
        return um.group(1)
    if _B6_FRAC.search(scan[max(0, num_start - 8):num_end + 10]):
        return "分数"
    return None


def _b6_table_cell(scan: str, key_end: int) -> "str | None":
    r"""关键词落在 markdown 表**表头**单元格里 ⇒ 取下一行**同一列**的单元格文本。

    为什么要这条：真实交付的主格式是 `| 总收益 | 年化 | 夏普 |` 表头 + 下一行 `| +3142.54% | …`
    （2026-11-10 实测 179 份真实交付里 176 份是这种），只扫关键词后 40 字会**一份都抓不到**。
    """
    ls = scan.rfind("\n", 0, key_end) + 1
    le = scan.find("\n", key_end)
    head = scan[ls: le if le >= 0 else len(scan)]
    if not head.lstrip().startswith("|"):
        return None
    # 单元格序号 = 关键词所在位置**之前**的 `|` 个数 − 1（`| a | b |` 里 a 前面只有 1 个 `|` ⇒ 第 0 列）
    col = max(0, head[: key_end - ls].count("|") - 1)
    i = le + 1
    while 0 < i < len(scan):
        j = scan.find("\n", i)
        row = scan[i: j if j >= 0 else len(scan)]
        if not row.strip().startswith("|"):
            return None
        cells = row.strip().strip("|").split("|")
        if not all(set(c.strip()) <= set(":- ") for c in cells if c.strip()):
            return cells[col].strip() if col < len(cells) else None
        i = j + 1
    return None


def _b6_readings(text: str) -> "list[dict]":
    """抽出全部收益类读数 → [{tier, key, num, unit, line, has_amount}]。"""
    scan = _b6_mask_fences(text)
    out: list[dict] = []
    t1_spans: list[tuple[int, int]] = []
    for tier, pat in ((1, _B6_T1), (2, _B6_T2)):
        for m in pat.finditer(scan):
            if tier == 2 and any(a <= m.start() < b for a, b in t1_spans):
                continue                                  # `总收益率` 已被 1 档认领，别数两遍
            if tier == 1:
                t1_spans.append((m.start(), m.end()))
            tail = scan[m.end():m.end() + 40]
            num, unit = None, None
            has_amount = False          # ← 本行是否还带着**金额**（`总收益：+X%　+Y 元`）
            bare = None
            for c in list(_B6_NUM.finditer(tail))[:3]:
                if c.start() > 24:
                    break
                if any(w in tail[:c.start()] for w in _B6_FORMULA):
                    continue                              # 公式/口径定义，不是读数
                n_end = m.end() + c.end()
                if _B6_MONEY_AFTER.match(scan[n_end:n_end + 8]):
                    has_amount = True                     # 这是金额，继续找真正的收益率
                    continue
                u = _b6_unit(scan, m.end() + c.start(1), n_end)
                if u:
                    num, unit = _b6_val(c.group(1)), u
                    break
                if bare is None:
                    bare = _b6_val(c.group(1))
            if num is None and bare is not None:
                num = bare
            if num is None:                               # 兜底：表头 + 下一行同列
                cell = _b6_table_cell(scan, m.end())
                if cell:
                    cm = _B6_NUM.search(cell)
                    if cm and not _B6_MONEY_AFTER.match(cell[cm.end():]):
                        num = _b6_val(cm.group(1))
                        unit = _b6_unit(cell, cm.start(1), cm.end())
            if num is None:
                continue
            out.append({"tier": tier, "key": m.group(), "num": num, "unit": unit,
                        "line": scan.count("\n", 0, m.start()) + 1,
                        "has_amount": has_amount})
    return out


def _b6_anchor(rx: "re.Pattern[str]", text: str) -> "tuple[float | None, tuple[int, int] | None]":
    """权益锚（`期末权益 X` / `本金 Y`）。两处过滤：
    ① 公式里的裸 `1`（`= 期末权益 ÷ 初始权益 − 1`）不算 —— 位数 <3 且无小数点即跳；
    ② **紧跟 `%` 的不算**：`累计手续费 51891（占初始资金 +51.89%）` 是**比例**不是金额
       （2026-11-10 实测：不过滤会把 51.89 当成初始资金 ⇒ 反推值离谱）。
    """
    for mm in rx.finditer(text):
        raw = mm.group(1)
        if len(raw.replace(",", "").replace(".", "").replace("万", "")) < 3 and "." not in raw:
            continue
        if re.match(r"\s*[%％]", text[mm.end():mm.end() + 3]):
            continue
        try:
            v = _b6_val(raw)
        except ValueError:
            continue
        if v > 0:
            return v, mm.span()
    return None, None


def check_units(md: Path) -> "tuple[list[str], dict]":
    r"""B6 收益率量纲门 → (红清单, 明细)。空清单 = 绿。

    三条红（细则见本段顶部注释）：
      · **B6a** 读数数字没有量纲标记（`%/％/倍/分数`）⇒ 量纲不明；
      · **B6b** 头条读数与同文权益反推值差 ≥8 倍 ⇒ 分数当百分数（11-09 的错 100 倍）；
      · **B6c** 头条读数同文**既无期末权益也无收益金额** ⇒ 反推不了、量纲无从核对。
    """
    fails: list[str] = []
    info: dict = {"tier1": 0, "tier2": 0, "end": None, "start": None,
                  "amount": None, "derived_pct": None}
    if not md.is_file():
        return ([f"B0 交付文件不存在：{md}"], info)
    text = md.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()

    end_v, _end_sp = _b6_anchor(_B6_END, text)
    start_v, start_sp = _b6_anchor(_B6_START, text)
    info["end"], info["start"] = end_v, start_v

    # 收益金额：**含头条关键词的那一行**上的钱（`+390,216.25 元`），排除本金锚本身
    amount = None
    for i, ln in enumerate(lines):
        if not _B6_T1.search(ln):
            continue
        base = sum(len(x) + 1 for x in lines[:i])
        for mm in _B6_MONEY.finditer(ln):
            s0, s1 = base + mm.start(), base + mm.end()
            if start_sp and not (s1 < start_sp[0] or s0 > start_sp[1]):
                continue
            try:
                amount = _b6_val(mm.group(1))
            except ValueError:
                continue
            break
        if amount is not None:
            break
    info["amount"] = amount

    reads = _b6_readings(text)
    info["tier1"] = sum(1 for r in reads if r["tier"] == 1)
    info["tier2"] = sum(1 for r in reads if r["tier"] == 2)
    # 读数明细进 info：① `--json` 能复核判据看到的到底是什么；② `--self-test` 用它断言
    # `has_amount` 等字段**结构完整**（2026-11-10 Lead 抓到过一次"字段被删掉但仍在用"的崩溃，
    # 光靠"跑一遍没崩"是碰运气，得把结构钉进自检）。
    info["readings"] = reads

    for r in reads:
        if r["unit"] is None:
            fails.append(
                "B6a 第 %d 行「%s」的读数 %g **没有量纲标记**（%% / ％ / 倍 / 「分数」）⇒ 量纲不明"
                "（11-09 那次就是把 `total_return` 的分数当百分数读）；补法：写成 `+3142.54%%`"
                " 或 `31.42538855（分数）`" % (r["line"], r["key"], r["num"]))
            continue
        if r["tier"] != 1:
            continue
        derived, src = None, ""
        if end_v and start_v:
            derived = (end_v / start_v - 1.0) * 100.0
            src = "期末权益 %s ÷ 初始权益 %s − 1" % (f"{end_v:,.2f}", f"{start_v:,.2f}")
        elif start_v and amount is not None:
            derived = amount / start_v * 100.0
            src = "收益金额 %s ÷ 本金 %s" % (f"{amount:,.2f}", f"{start_v:,.2f}")
        if derived is None:
            fails.append(
                "B6c 第 %d 行「%s」= %g%s，但同文**既没有期末权益也没有收益金额** ⇒ 反推不了、"
                "量纲无从核对（11-09 老板没法自己验的就是这个）；补法：加一行"
                " `期末权益 X / 初始权益 Y`，或 `+X 元（本金 Y 元）`"
                % (r["line"], r["key"], r["num"], r["unit"]))
            continue
        info["derived_pct"] = derived
        if abs(derived) < 1e-9:
            continue
        ratio = r["num"] / derived
        if _B6_RATIO_LO <= abs(ratio) <= _B6_RATIO_HI or \
                1 / _B6_RATIO_HI <= abs(ratio) <= 1 / _B6_RATIO_LO:
            fac = max(abs(ratio), 1.0 / abs(ratio))       # 报**倍数**（差 100 倍），不报比值 0.01
            fails.append(
                "B6b 第 %d 行「%s」= %g%s，但同文反推（%s）= %.4g%% ⇒ **差 %.0f 倍**"
                "（量纲错：分数当百分数那一类，11-09 就是错 100 倍）；补法：改写成 `+%.2f%%`"
                " 并核 `equity_curve.csv` 末值"
                % (r["line"], r["key"], r["num"], r["unit"], src, derived, fac, derived))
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


def self_test() -> tuple[bool, list[str], int]:
    """正例必须绿、负例必须红 —— 判据自己也得能被证伪。返回 (通过, 失败清单, 例数)。"""
    import tempfile
    errs: list[str] = []
    n = [0]                                  # 例数（2026-11-10 起打印，便于"例数只许增不许减"）

    def chk(ok: bool, msg: str, detail: str = "") -> None:
        # 第三个参数（2026-11-08 加）：失败时把实测值带上 —— 只说"红了"没法判是判据坏了还是夹具坏了
        n[0] += 1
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

        # ── B3/B4/B5（2026-11-09 加）：老板 2026-11-08 说"看不懂"的**三种真实形态** ────────────
        # ① B3 机制链门：负例 = U42 的逐字形态（括号里一条箭头链，别处再没讲过）
        md_bare = d / "bt_bare_chain.md"
        md_bare.write_text("# 交付\n\n- 收益 −17.09%，因为（减太多 → 释放保证金 → 后续仓位更大）。\n"
                           "- **总收益：+37.62%　+3,762.00 USDT**\n", encoding="utf-8")
        f_c, i_c = check_explainable(md_bare)
        chk(any(x.startswith("B3") for x in f_c),
            "B3 负例：括号因果链只有一次、别处没落地 ⇒ 必须红（U42 原话「什么机制造成的」）",
            f"{f_c[:1]} chains={i_c.get('chains')}")
        # 正例 = 逐环起名再解释（这是"能读懂"的写法，也是判据认的形态）
        md_chain_ok = d / "bt_chain_ok.md"
        md_chain_ok.write_text(
            "# 交付\n\n- 收益 −17.09%，因为（减太多 → 释放保证金 → 后续仓位更大）。\n"
            "- **总收益：+37.62%　+3,762.00 USDT**\n\n"
            "### 机制：三环逐一量化\n"
            "1. **减太多**：每笔砍 25% 名义，594 笔里 326 笔砍在盈利单上（放弃 +109.24 价格 pp）。\n"
            "2. **释放保证金**：保证金占用 76.56% → 72.90%，同日同值、逐位相同。\n"
            "3. **后续仓位更大**：按净值 frac 下单，保证金释放后同一 frac 的名额不变（敞口峰值 2.2453 未变）。\n",
            encoding="utf-8")
        f_co, i_co = check_explainable(md_chain_ok)
        chk(not any(x.startswith("B3") for x in f_co),
            "B3 正例：链上三环都在「机制」节里各讲一遍 ⇒ 不红",
            f"{f_co[:1]} chains={i_co.get('chains')}")

        # ② B4 内部概念门：负例 = U55 的形态（"规则全关"、开关名、bar12 都没解释）
        md_j2 = d / "bt_jargon2.md"
        md_j2.write_text("# 交付\n\n- 规则全关 vs 锚点：bar12 触发 54 笔，precise_on=true 时成交 3026 笔\n",
                         encoding="utf-8")
        f_j2, i_j2 = check_explainable(md_j2)
        chk(len([x for x in f_j2 if x.startswith("B4")]) >= 3,
            "B4 负例：`规则全关`/`bar12`/`precise_on` 没解释就用了 ⇒ 必须红（U55 原话）",
            str(sorted(i_j2.get("jargon2") or {})))
        md_j2_ok = d / "bt_jargon2_ok.md"
        md_j2_ok.write_text(
            "# 交付\n\n- 规则全关（把本轮新加的规则全部关掉，用来和锚点做等价性对照）vs 锚点：\n"
            "- bar12（入场后第 12 根 15m K 线的收盘）触发 54 笔；\n"
            "- precise_on（腿级精确减仓的总开关）= true 时成交 3026 笔。\n", encoding="utf-8")
        f_j2o, i_j2o = check_explainable(md_j2_ok)
        chk(not [x for x in f_j2o if x.startswith("B4")],
            "B4 正例：三个词都给了人话解释 ⇒ 不红", f"{[x[:60] for x in f_j2o][:2]}")
        md_path = d / "bt_paths.md"
        md_path.write_text("# 交付\n\n- 跑 `deploy.sh`；subset 与 clublb 里也有一样的子串；"
                           "- 真实口径（内部名 仓位比例 frac）= 0.03\n", encoding="utf-8")
        f_p, _ = check_explainable(md_path)
        chk(not [x for x in f_p if x.startswith("B4")],
            "B4 反误报：`deploy.sh` / `subset` / `clublb` 里的 sh·ub·lb **不得**判红（紧边界）",
            f"{[x[:60] for x in f_p][:2]}")

        # ③ B5 读数自洽门：负例 = U89 的形态（阈值触发量/落差都没被点名）
        md_b5a = d / "bt_b5a.md"
        md_b5a.write_text("# 交付\n\n- 止损 3% 触发 182 笔（暴增），收益从 +4010% 掉到 +1810%。\n",
                          encoding="utf-8")
        f_b5a, _ = check_explainable(md_b5a)
        chk(any(x.startswith("B5") and "分布" in x for x in f_b5a),
            "B5 负例（分布依据）：报了「止损触发 182 笔」却没有分布 ⇒ 必须红", str(f_b5a[:1]))
        md_b5b = d / "bt_b5b.md"
        md_b5b.write_text("# 交付\n\n- MAE 中位 1.135%、p75 2.034%。\n"
                          "- 止损 3% 触发 182 笔，panic 腿已实现 PnL 从 +590,345 掉到 +84,484。\n",
                          encoding="utf-8")
        f_b5b, i_b5b = check_explainable(md_b5b)
        chk(any(x.startswith("B5") and "落差" in x for x in f_b5b),
            "B5 负例（落差点名）：中位 1.135% < 止损 3% 却没一行点名 ⇒ 必须红（U89 原话）",
            f"{f_b5b[:1]} 止损={i_b5b.get('stop_pct')} 中位={i_b5b.get('median_pct')}")
        md_b5ok = d / "bt_b5_ok.md"
        md_b5ok.write_text(
            "# 交付\n\n- MAE 中位 1.135%、p75 2.034%。\n"
            "- 止损 3% 触发 182 笔，panic 腿已实现 PnL 从 +590,345 掉到 +84,484。\n"
            "- **点名叫落差**：MAE 中位 1.135% 远小于止损 3%（p90 才 3.491%），所以 182 笔里绝大部分"
            "是「本来能回本、浮亏不到 3%」的仓位被止损线砍掉 —— 这就是收益腰斩的机制。\n",
            encoding="utf-8")
        f_b5o, _ = check_explainable(md_b5ok)
        chk(not [x for x in f_b5o if x.startswith("B5")],
            "B5 正例：把落差写明白 ⇒ 不红", f"{[x[:60] for x in f_b5o][:2]}")

        # ④ 纯口径文档**不许**被这三条新判据判红（防"把口径说明当交付审"）
        md_kj = d / "口径说明.md"
        md_kj.write_text("# 口径说明\n\n- 敞口倍数 = 持仓市值合计 ÷ 净值\n"
                         "- 保证金占用 = 保证金 ÷ 净值\n- 交易所杠杆只取整数档（逐仓）\n", encoding="utf-8")
        f_kj, i_kj = check_explainable(md_kj)
        chk(not f_kj, "B3/B4/B5 反误报：纯口径文档（无归因/无链/无阈值触发）必须绿",
            f"{f_kj} info={i_kj}")

        # ── B6（2026-11-10 加）：收益率量纲门 —— 11-09 那条"错 100 倍"的三种形态 + 两个正例 ────
        # 真值：`total_return` = 31.42538855（分数）= +3142.54%；equity_curve 末值 3,242,538.86 / 初始 100,000。
        md_b6_1109 = d / "b6_1109.md"                      # ← 任务书那句负例的**逐字形态**
        md_b6_1109.write_text(
            "# 加密重构 P-1 影响\n\n- `total_return`: 31.42538855\n- 总收益 +31.43% → 约 −10.4%\n",
            encoding="utf-8")
        f_09, _ = check_units(md_b6_1109)
        chk(len([x for x in f_09 if x.startswith("B6")]) >= 2,
            "B6 负例0（11-09 原错：`total_return` 31.42538855 被写成 总收益 +31.43%）⇒ 必须红 ≥2 条"
            "（裸分数 B6a + 无锚 B6c）", str([x[:40] for x in f_09[:3]]))
        md_b6a = d / "b6_bare.md"
        md_b6a.write_text("# 交付\n\n- `total_return`: 31.42538855\n", encoding="utf-8")
        f_a, i_a = check_units(md_b6a)
        chk(any(x.startswith("B6a") for x in f_a),
            "B6 负例1（裸分数无量纲）：`total_return: 31.42538855` ⇒ 必须 B6a 红", str(f_a[:1]))
        md_b6c = d / "b6_nocheck.md"
        md_b6c.write_text("# 交付\n\n- 总收益 +31.43%\n", encoding="utf-8")
        f_c, i_c = check_units(md_b6c)
        chk(any(x.startswith("B6c") for x in f_c),
            "B6 负例2（11-09 原错：+31.43% 且无权益可反推）⇒ 必须 B6c 红",
            f"{f_c[:1]} tier1={i_c.get('tier1')}")
        md_b6b = d / "b6_x100.md"
        md_b6b.write_text(
            "# 交付\n\n- 总收益 +31.43%（期末权益 3,242,538.86 / 初始 100,000）\n", encoding="utf-8")
        f_b, i_b = check_units(md_b6b)
        chk(any(x.startswith("B6b") for x in f_b),
            "B6 负例3（分数当百分数 + 有权益锚）：反推 3142.54% 却写 +31.43% ⇒ 必须 B6b 红（差 100 倍）",
            f"{f_b[:1]} derived={i_b.get('derived_pct')}")
        md_b6ok = d / "b6_ok.md"
        md_b6ok.write_text(
            "# 交付\n\n- 总收益 +3142.54%（期末权益 3,242,538.86 / 初始 100,000）\n", encoding="utf-8")
        f_ok6, _ = check_units(md_b6ok)
        chk(not f_ok6, "B6 正例1（任务书原文正例：+3142.54% + 期末/初始权益）⇒ 不红", str(f_ok6[:2]))
        md_b6tab = d / "b6_table.md"
        md_b6tab.write_text(
            "# 交付\n\n| 总收益 | 夏普 |\n|--:|--:|\n| +3142.54% | 2.741 |\n\n"
            "- 本金 100,000 元\n- 总收益金额 +3,142,538.86 元\n", encoding="utf-8")
        f_t, i_t = check_units(md_b6tab)
        chk(not f_t, "B6 正例2（真实主格式：`| 总收益 |` 表头 + 金额 + 本金）⇒ 不红",
            f"{f_t[:2]} tier1={i_t.get('tier1')} amount={i_t.get('amount')}")
        md_b6t2 = d / "b6_tier2.md"                          # 泛收益读数（不要求权益锚，只要求量纲）
        md_b6t2.write_text("# 交付\n\n- 年化收益率 1.26（未标单位）\n", encoding="utf-8")
        f_t2, _ = check_units(md_b6t2)
        chk(any(x.startswith("B6a") for x in f_t2),
            "B6 负例4（泛读数 `年化收益率 1.26` 无量纲）⇒ 必须 B6a 红", str(f_t2[:1]))
        # ⑤ 结构钉死（2026-11-10 Lead 实测：`_b6_readings()` 里删了 `has_amount` 却仍在用它 ⇒
        #    `--md` 直接 NameError 崩，而当时 29 例自检全 PASS）。这一例走**全文入口** `check_units()`：
        #    ① 断言不抛异常；② 断言返回结构里每条读数都带 `has_amount` 键（字段被删/被改名 ⇒ 本例红）。
        md_b6_struct = d / "b6_struct.md"
        md_b6_struct.write_text(
            "# 交付\n\n- 总收益：+3142.54%　+3,142,538.86 元（本金 100,000 元）\n"
            "- 期末权益 3,242,538.86 / 初始权益 100,000\n", encoding="utf-8")
        try:
            f_st, i_st = check_units(md_b6_struct)
            boom = ""
        except Exception as e:                               # noqa: BLE001
            f_st, i_st, boom = [], {}, repr(e)
        rds = (i_st or {}).get("readings") or []
        chk(not boom and bool(rds) and all("has_amount" in r for r in rds),
            "B6 结构钉死：`check_units()` 全文入口**不抛异常**，且每条读数都带 `has_amount` 键",
            f"异常={boom} 读数={rds}")
        chk(not [x for x in f_st if x.startswith("B6")],
            "B6 结构例兼正例：`+3142.54%` + 金额 + 本金 ⇒ 不红", str(f_st[:2]))
    return (not errs), errs, n[0]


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
        ok, errs, n = self_test()
        for e in errs:
            print(f"  ✗ {e}")
        # 2026-11-10 起把**例数**打进末行：例数只许增不许减（判据被悄悄删掉时看得见）
        print(f"判据自证：{n} 例 → " + ("PASS" if ok else "FAIL"))
        if as_json:
            emit_verdict("交付口径体检", "PASS" if ok else "FAIL", errs,
                         extra={"mode": "self-test", "cases": n})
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
        # B3/B4/B5（2026-11-09 加）：老板"看不懂"的三种真实形态
        e_fails, e_info = check_explainable(p)
        all_fails += e_fails
        detail["explainable"] = e_info
        print(f"【B3 机制链门】叙述型因果链 {e_info.get('chains', 0)} 条（其中没落地 {e_info.get('chain_reds', 0)} 条）")
        print(f"【B4 内部概念门】没解释就用的内部词 {len(e_info.get('jargon2') or {})} 个"
              + ("：" + "、".join(e_info["jargon2"]) if e_info.get("jargon2") else ""))
        print(f"【B5 读数自洽门】阈值触发读数 {e_info.get('threshold_hits', 0)} 处 / "
              f"止损线 {e_info.get('stop_pct')} / 中位 {e_info.get('median_pct')}")
        # B6（2026-11-10 加）：收益率量纲 —— 11-09 "总收益 +31.43%" 实为 +3142.54%（错 100 倍）
        u_fails, u_info = check_units(p)
        all_fails += u_fails
        detail["units"] = u_info
        _end, _start, _amt = u_info.get("end"), u_info.get("start"), u_info.get("amount")
        _drv = u_info.get("derived_pct")
        print(f"【B6 收益率量纲门】收益读数 头条 {u_info.get('tier1', 0)} / 泛 {u_info.get('tier2', 0)}；"
              f"权益锚 期末={_end} 初始={_start} 金额={_amt}"
              f" ⇒ 反推 {'—' if _drv is None else format(_drv, '.4g') + '%'}")

    for f in all_fails:
        print(f"  ✗ {f}")
    verdict = "PASS" if not all_fails else "FAIL"
    print(f"  ==> {verdict}（红 {len(all_fails)} 条）")
    if as_json:
        emit_verdict("交付口径体检", verdict, all_fails, extra={"detail": detail})
    return 0 if verdict == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
