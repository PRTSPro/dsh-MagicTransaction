# -*- coding: utf-8 -*-
r"""知识入库：库外资料（研报 PDF / md / txt）→ E:\投资知识库\40-投研 摘要卡。

定位（为什么这是 scripts 下的正当新增）：
    本仓分层判据 = 长期重复运行的计算走 Rust，拉取/落地走 Python。
    知识入库 = 拉取 + 落地（把库外的孤本资料落成卡片），不是长期重复运行的计算，
    故按 scripts\v2\落地\ 的既有形态实现（与 公告日更.py 同族）。

设计判据（工作区\投资知识库_20261006\设计方案_20261006.md 第 3.2 节，勿自作主张）：
    研报 = 孤本外部资料 → 正本入库，但**不复制 PDF**。本脚本只落
    「元数据 + 原文片段（前 N 字）+ source.ref 指向原 PDF 绝对路径」；
    **PDF 二进制与全文永不写进知识库**（正本留在源目录，库只做指针）。
    本脚本**不做摘要生成**（不引入 LLM）：所谓摘要卡 = 元数据 + 截断片段 + 留痕，
    不是"读懂后写的一句话结论"——卡片正文里对此有显式声明，别把截断当摘要引用。

防腐烂机制（设计方案第 7 节）在本脚本的落点：
    (a) 来源强制：source.kind / source.ref / source.fetched_at 必填；读不到源、
        抽不出文本 → 判 failed 不写卡（无来源不许入库）；
    (b) 保质期：review_by = 发布日 + 12 个月（周报/日报类 volatile → +3 个月）；
        发布日缺失 → 入库日 + 6 个月，并在卡内显式标注依据；
    (c)(d)(e) 不在本脚本（检索降权 / 门禁第 16 域 / 规则冻结分别在 kb.rs、门禁、规则台账）。

幂等（硬要求）：
    键 = (来源绝对路径, 源文件 sha256)。**二次运行 skipped 必须等于首次 written**。
    判定只看台账键、不看卡片内容（卡片里的 fetched_at 每次都变，但它不参与判定）。
    台账 = 40-投研\.入库台账.json（非 .md 文件；md_tools kb 的 walk 只收 .md，不污染检索）。

只增不删：脚本**只写卡、不删卡**。源文件改名 = 新来源（新路径）→ 新卡，旧卡留待人工清理。

退出码（.agents\docs\CLI接口规范.md 第 2 节）：
    0 = 成功（含幂等 skip；无文本层的扫描件仍写卡，计入 written）
    1 = partial_fail（有 failed / 源变更 changed / 卡片被外部改动 edited / 台账外已有卡 exists）
        或 db_locked（另一实例在跑）
    2 = bad_args（未知参数由 _cli.guard_argv 拦；取值非法由本脚本拦）
    3 = 内部错误

用法：
    python 知识库入库.py --dry-run                  # 只出计划，不写盘（先跑它）
    python 知识库入库.py --limit 3                  # 只处理排序后的前 3 个（验收用）
    python 知识库入库.py                            # 全量
    python 知识库入库.py --源 D:\x --目标 E:\投资知识库\40-投研 --json
    python 知识库入库.py --更新                      # 源文件变了时重写对应卡片

单写方纪律：同一时刻只跑一个实例（.入库.lock 互斥）。这里**没有** DuckLake 那套纪律
（知识库是普通 markdown 文件，不涉及 catalog.db / executemany / notify_backup）。
干跑不取锁、不写盘、不碰台账。
"""
import sys

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                            # noqa: BLE001
        pass

_KNOWN_FLAGS = ("--源", "--目标", "--dry-run", "--json", "--limit", "--摘要字数",
                "--更新", "--引擎", "--排除", "--忽略锁")
_VALUE_FLAGS = ("--源", "--目标", "--limit", "--摘要字数", "--引擎", "--排除")

import fnmatch                                               # noqa: E402
import hashlib                                               # noqa: E402
import json                                                  # noqa: E402
import os                                                    # noqa: E402
import re                                                    # noqa: E402
import time                                                  # noqa: E402
import unicodedata                                           # noqa: E402
from datetime import datetime                                # noqa: E402
from pathlib import Path                                     # noqa: E402

DEFAULT_SRC = Path(r"C:\Users/<user>\Desktop\择时研报合集")
DEFAULT_DST = Path(r"E:\投资知识库\40-投研")
LEDGER_NAME = ".入库台账.json"
LOCK_NAME = ".入库.lock"
EXTS = (".pdf", ".md", ".txt")
#: 默认排除：合集自身的目录说明（135 条清单）不是研报正本，当研报卡入库会成为噪声。
#: 要收进来就传 --排除 ""（空串）。
DEFAULT_EXCLUDE = "合集说明.txt"
EXCERPT_CHARS = 2000                 # 摘要片段默认字数（--摘要字数 可覆盖）

#: **抽取口径版本**。改 pick_excerpt_start / 片段规则必须 +1。
#: 否则库里的旧卡会永远留着旧口径的片段，而台账以为一切正常 ——
#: 门禁有「制品新鲜度」域，这里是同一条纪律在知识库侧的落点。
#: v2（2026-10-06）：封面跳过 + 连续实质文本规则，替代只找要点标记的 v1。
_EXTRACT_VERSION = 2
MIN_EXCERPT = 100                    # 小于它就没法当检索面，判 bad_args
MIN_BODY_CHARS = 50                  # 全文归一到这个量以下 ⇒ 判无文本层（扫描件）
REVIEW_MONTHS = 12                   # 研报保质期（月）
REVIEW_MONTHS_VOLATILE = 3           # 周报/日报类（volatile）保质期（月）
REVIEW_MONTHS_NO_DATE = 6            # 发布日未知时：入库日 + 6 个月
LOCK_STALE_HOURS = 6                 # 锁超过这么久视为崩溃残留，可自动接管
MAX_TITLE_WIDTH = 40                 # 卡片文件名里的标题显示宽度上限
THEME_FILE = "合集说明.txt"

#: 摘要起点标记：优先从研报自己的要点小节起，别让封面/免责声明占满片段位。
_MARKERS = ("投资要点", "核心观点", "报告摘要", "主要观点", "摘要")
#: 时效性内容判据（决定 volatile 与保质期长短）——标题关键词，规则写死、可复现。
_VOLATILE_RE = re.compile(r"周报|日报|月报|每日|每周|周度|月度|双周|晨报|早报|晚报")
_STEM_RE = re.compile(r"^(\d{8})_([^_]+)_(.+)$")
_THEME_RE = re.compile(r"^【(.+?)】")
_TAG_KWS = ("择时", "情绪", "仓位", "风格", "配置", "宏观", "量化", "轮动", "择股", "技术")
_TAG_MAX = 5


# ---------------------------------------------------------------- 显示与 YAML 小工具
# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("知识库入库")


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)
    _LOG.info(msg, quiet=True)   # 只落盘：人读那行仍由上面的 print 出


def _w(s) -> int:
    """显示宽度（硬性约定三：中文按显示宽度对齐，不能用 len() 补位）。"""
    return sum(2 if unicodedata.east_asian_width(c) in ("W", "F") else 1 for c in str(s))


def pad_r(s, w: int) -> str:
    s = str(s)
    return s + " " * max(0, w - _w(s))


def pad_l(s, w: int) -> str:
    s = str(s)
    return " " * max(0, w - _w(s)) + s


def trunc(s, w: int) -> str:
    s = str(s)
    if _w(s) <= w:
        return s
    out, acc = "", 0
    for c in s:
        cw = 2 if unicodedata.east_asian_width(c) in ("W", "F") else 1
        if acc + cw > max(0, w - 1):
            break
        acc += cw
        out += c
    return out + "…"


def yq(s) -> str:
    r"""YAML 标量：一律**单引号**包裹，内部单引号翻倍、换行压成空格。

    为什么必须（AGENTS.md 技能资产化段的实测教训，同样适用于本库）：双引号标量里的
    Windows 反斜杠会被 YAML 当转义（unknown escape sequence），frontmatter 解析直接失败；
    单引号里除单引号外一切字符都是字面量。source.ref 全是 C:\... 这样的路径，必须走这里。
    """
    t = "" if s is None else str(s)
    t = t.replace("\r", " ").replace("\n", " ").replace("'", "''").strip()
    return "'" + t + "'"


def now_iso() -> str:
    """本地时区的 ISO 时刻（template 口径：2026-10-06T00:00:00+08:00）。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def add_months(d, n: int):
    y, m = divmod(d.month - 1 + n, 12)
    y += d.year
    m += 1
    leap = (y % 4 == 0 and y % 100 != 0) or y % 400 == 0
    last = [31, 29 if leap else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1]
    return d.replace(year=y, month=m, day=min(d.day, last))


# ---------------------------------------------------------------- 源侧解析
def parse_stem(stem: str) -> tuple:
    """文件名 YYYYMMDD_券商_标题 → (发布日期, 券商, 标题)；不匹配则只有标题。"""
    m = _STEM_RE.match(stem)
    if m:
        return m.group(1), m.group(2).strip(), m.group(3).strip()
    return "", "", stem


def make_id(pub_date: str, stem: str) -> str:
    """卡片 ID：RP-<发布日>-<文件名 sha8>。

    为什么用文件名哈希而不是序号：序号会随"扫描顺序里插进一个新文件"整体漂移
    ⇒ 已入库的卡会被判成新卡重复写。哈希只跟这一个文件名有关，**与批次无关**。
    """
    h = hashlib.sha256(stem.encode("utf-8")).hexdigest()[:8]
    return f"RP-{pub_date}-{h}" if pub_date else f"RP-{h}"


def _norm_key(s: str) -> str:
    """归一：只留中英数字符，去掉空白与中英标点（用于与合集说明.txt 对标题）。"""
    return re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "", s or "")


def load_themes(src: Path) -> dict:
    """合集说明.txt → {(发布日, 券商, 标题): 主题}（附 (日,券商) 与 标题 两个降级键）。

    格式实测：小节行 【核心择时】49 篇，下面每行 "2026-07-17  国信证券  标题"。
    文件不在 / 解析不出 → 返回空表（主题退回标题关键词，不影响主流程）。
    """
    f = src / THEME_FILE
    if not f.exists():
        return {}
    themes, by_db, by_title = {}, {}, {}
    cur = ""
    for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
        s = line.strip()
        m = _THEME_RE.match(s)
        if m:
            cur = m.group(1).strip()
            continue
        parts = s.split(None, 2)
        if cur and len(parts) == 3 and re.match(r"^\d{4}-\d{2}-\d{2}$", parts[0]):
            d, broker, title = parts[0], parts[1].strip(), parts[2].strip()
            themes[(_norm_key(d), _norm_key(broker), _norm_key(title))] = cur
            by_db.setdefault((_norm_key(d), _norm_key(broker)), cur)
            by_title.setdefault(_norm_key(title), cur)
    themes["__by_db__"] = by_db
    themes["__by_title__"] = by_title
    return themes


def theme_of(themes: dict, pub: str, broker: str, title: str) -> str:
    if not themes:
        return ""
    k3 = (_norm_key(pub), _norm_key(broker), _norm_key(title))
    if k3 in themes:
        return themes[k3]
    k2 = (_norm_key(pub), _norm_key(broker))
    if k2 in themes.get("__by_db__", {}):
        return themes["__by_db__"][k2]
    return themes.get("__by_title__", {}).get(_norm_key(title), "")


def tags_for(title: str, theme: str) -> list:
    ts = ["研报"]
    if theme:
        ts.append(theme)
    for kw in _TAG_KWS:
        if kw in title and kw not in ts:
            ts.append(kw)
    return ts[:_TAG_MAX]


def is_volatile(title: str) -> bool:
    return bool(_VOLATILE_RE.search(title))


def review_by_for(volatile: bool, pub: str, ingest_day) -> tuple:
    try:
        base = datetime.strptime(pub, "%Y%m%d").date() if re.match(r"^\d{8}$", pub or "") else None
    except ValueError:
        base = None
    if base is None:
        return add_months(ingest_day, REVIEW_MONTHS_NO_DATE).isoformat(), "发布日未知 → 入库日 + 6 个月"
    n = REVIEW_MONTHS_VOLATILE if volatile else REVIEW_MONTHS
    return add_months(base, n).isoformat(), f"发布日 + {n} 个月" + ("（时效性内容）" if volatile else "")


def safe_name(title: str) -> str:
    """标题 → Windows 合法文件名片段（截断到显示宽度上限）。

    截断处先把尾部的标点剃掉再接省略号：文件名以全角冒号结尾那种"半句话"很难看，
    而完整标题就在 frontmatter 的 title 里，不缺信息。
    """
    s = re.sub(r'[\\/:*?"<>|\r\n\t]+', "-", title or "")
    s = re.sub(r"-{2,}", "-", s).strip(" -.…")
    if not s:
        return "无标题"
    cut = trunc(s, MAX_TITLE_WIDTH)
    if cut.endswith("…"):
        cut = cut[:-1].rstrip(" ：:，,。、；;！!？?-—_·") + "…"
    return cut.rstrip(" .-") or "无标题"


# ---------------------------------------------------------------- 抽取
def normalize_text(t: str) -> str:
    """归一化：CRLF → LF、压缩空白、折叠空行。

    pypdfium2 输出的是 CRLF（本仓 2026-10-06 公告域实测教训），不归一会在 markdown 里混行尾。
    """
    t = (t or "").replace("\r\n", "\n").replace("\r", "\n")
    t = re.sub(r"[ \t\u00a0\u3000]+", " ", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def _pages_pdfium(data: bytes) -> list:
    """pypdfium2（PDFium）逐页抽文本 —— 本仓 2026-10-06 实测选定的引擎。

    公告域半年报实测：0.47s/篇、比 pypdf 快 15 倍、去空白内容量相等或更多、许可 Apache-2.0/BSD-3。
    """
    import pypdfium2 as pdfium
    pdf = pdfium.PdfDocument(data)
    try:
        out = []
        for i in range(len(pdf)):
            try:
                out.append(pdf[i].get_textpage().get_text_range() or "")
            except Exception:                                    # noqa: BLE001
                out.append("")
        return out
    finally:
        pdf.close()


def _pages_pypdf(data: bytes) -> list:
    import io
    from pypdf import PdfReader
    rd = PdfReader(io.BytesIO(data))
    out = []
    for pg in rd.pages:
        try:
            out.append(pg.extract_text() or "")
        except Exception:                                        # noqa: BLE001
            out.append("")
    return out


def extract_pdf(data: bytes, engine: str) -> tuple:
    """PDF → (文本, 页数, 实际引擎名)。engine ∈ auto|pdfium|pypdf。

    回落也**留痕**：引擎名写进卡片与台账，否则「某天开始正文变少」查不出是引擎换了。

    🔴 2026-10-06 实测修正（**错误信息掩盖真因**，单独留痕）：
      原实现把 pdfium 的异常只记成 type(e).__name__ 然后回落 pypdf ⇒ 真因（pdfium 抛了什么）
      **完全丢失**；实测效果是最终报出 `No module named 'pypdf'`，于是一批 pdfium 的瞬时失败
      被误读成「缺 pypdf 包」，白查了很久。现在：
        ① err 里带**异常消息**（不只类名）；
        ② pypdf 也失败时抛出的错误**同时带上 pdfium 的真因**，不让下游 ImportError 顶替上游真因。
    """
    err = ""
    if engine in ("auto", "pdfium"):
        # 重试 2 次：2026-10-06 实测 pdfium 抽取**偶发**失败（同文件同命令，一次失败一次成功，
        # 无稳定复现），批量场景下会整批报错。瞬时故障用重试兜住，而不是改判据掩盖。
        for _attempt in (1, 2):
            try:
                pages = _pages_pdfium(data)
                return "\n\n".join(pages), len(pages), "pdfium"
            except Exception as e:                               # noqa: BLE001
                if engine == "pdfium" and _attempt == 2:
                    raise
                # 带消息，不只类名 —— 类名对定位毫无帮助（本次教训）
                err = f"{type(e).__name__}: {e}"
    try:
        pages = _pages_pypdf(data)
    except Exception as e2:                                      # noqa: BLE001
        raise RuntimeError(
            f"两个引擎都失败：pdfium[{err or '未尝试'}] / pypdf[{type(e2).__name__}: {e2}]"
        ) from e2
    return "\n\n".join(pages), len(pages), ("pypdf" if not err else f"pypdf(回落:{err})")


def extract_text_file(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gbk"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    raise RuntimeError("文本编码无法识别（utf-8-sig / utf-8 / gbk 均失败）")


#: 封面/免责声明噪音行特征（命中即视为"非正文"）。写死、可复现；改动必须留痕。
_NOISE_PATTERNS = (
    "免责声明", "版权", "分析师", "执业证书", "证书编号", "电话", "邮箱", "地址",
    "邮编", "网址", "请阅读最后一页", "请务必参阅正文后面", "重要事项", "证券研究报告",
    "研究发展部", "未经", "公开资料", "准确性和完整性", "本报告", "投资评级说明",
)
#: 图表标题/目录等**低价值但不算噪音**的行 —— 它们会污染片段（实测过冲到"图表 8 …"）。
_CAPTION_RE = re.compile(r"^(图表|图|表|资料来源|数据来源|注[:：]|单位[:：])")
_TOC_RE = re.compile(r"\.{5,}|^目录$")
#: 一行算"实质文本"的最少字符数（低于它的多是栏目名/页眉/数字）。
_MIN_PROSE_LEN = 25


def _is_prose_line(s: str) -> bool:
    """这一行像不像**正文**？（不是"没有噪音"，而是"是内容"）"""
    if len(s) < _MIN_PROSE_LEN:
        return False
    if any(p in s for p in _NOISE_PATTERNS):
        return False
    if _CAPTION_RE.match(s) or _TOC_RE.search(s):
        return False
    # 数字/符号占比过高 ⇒ 表格行，不是句子
    digits = sum(1 for c in s if c.isdigit() or c in "%.-")
    if digits > len(s) * 0.35:
        return False
    return True


def _line_offsets(text: str) -> list:
    offs, off = [], 0
    for ln in text.split("\n"):
        offs.append(off)
        off += len(ln) + 1
    return offs


def pick_excerpt_start(text: str) -> tuple:
    """摘要起点：(偏移, 规则说明)。

    🔴 2026-10-06 重做（C1）—— **旧规则实测几乎无效**：
      旧实现只在**前 50%** 找要点标记（投资要点/核心观点/报告摘要/主要观点/摘要），
      找不到就 `return 0` 从头开始。实测 133 篇可抽文本的研报里，
      **只有 16.5% 的片段开头不是封面噪音**，片段首行是实质文本的仅 **3.0%**；
      典型症状：片段被"规范、专业、创新 请阅读最后一页重要免责声明" + 分析师/电话/
      邮箱/地址/邮编占满（华鑫证券周报尤其严重）。

      新规则（两条并用，实测口径见卡片留痕表）：
        ① **要点标记优先**：标记命中且**该处首行是实质文本**就用它（保住"摘要/投资要点"这类
           天然的好起点）；
        ② 否则退到「**连续 ≥2 行实质文本**」的第一处 —— 封面/目录/图表标题都会被跳过。
      实测（133 篇）：首行是实质文本 **0.030 → 0.992**，前 12 行实质占比 **0.237 → 0.711**；
      另有 10 篇人工判读复核对齐。
      起点是启发式 ⇒ **必须写进卡片的留痕表**，让读者知道片段从哪来（本函数返回值即留痕）。
    """
    if not text:
        return 0, "空文本"
    head = max(0, int(len(text) * 0.5))
    # ① 要点标记：命中且首行是实质文本
    for mk in _MARKERS:
        i = text.find(mk, 0, head)
        if i < 0:
            continue
        j = text.rfind("\n", 0, i)
        j = 0 if j < 0 else j + 1
        first = text[j:].split("\n")[0].strip()
        if _is_prose_line(first):
            return j, f"命中「{mk}」小节且首行为实质文本（偏移 {j}）"
    # ② 连续 ≥2 行实质文本
    lines = text.split("\n")
    offs = _line_offsets(text)
    run = 0
    for i, ln in enumerate(lines):
        if _is_prose_line(ln.strip()):
            run += 1
            if run >= 2:
                return offs[i - 1], f"跳过封面：连续实质文本自第 {i} 行起（偏移 {offs[i - 1]}）"
        else:
            run = 0
    return 0, "从头开始（未找到连续实质文本，疑似扫描件或结构异常）"


# ---------------------------------------------------------------- 卡片
def build_card(m: dict) -> str:
    r"""按 E:\投资知识库\_模板\卡片模板.md 的字段集生成研报卡。

    字段顺序与模板一致；level 固定 inform（研报只有引用权，DEC-2）；
    verifiable 固定 false 且 rule.expr 留空 —— 研报观点没有被登记为可机器求值的规则，
    写 true 等于谎报"这条能被数据证伪"。
    """
    exc = m["excerpt"]
    L = []
    A = L.append
    A("---")
    A(f"id: {yq(m['id'])}")
    A(f"title: {yq(m['title'])}")
    A("level: inform")
    A("tags: [" + ", ".join(m["tags"]) + "]")
    A("source:")
    A("  kind: report")
    A(f"  ref: {yq(m['ref'])}")
    A(f"  fetched_at: {m['fetched_at']}")
    A("owner:")
    A("signed_at:")
    A(f"review_by: {m['review_by']}")
    A(f"volatile: {str(bool(m['volatile'])).lower()}")
    A("verifiable: false")
    A("rule:")
    A("  expr:")
    A("status: candidate")
    A("variants_tried: 0")
    A("---")
    A("")
    A(f"# {m['title']}")
    A("")
    A("## 命题 / 事实")
    A("")
    A("> 本卡是**研报摘要卡**（inform 级）：命题由研报原文自身表述，本脚本**不做摘要生成**"
      "（不引入 LLM），只做「元数据 + 原文片段 + 指向原件的指针」。")
    A("> 要引用观点请回原文（下方 source.ref）；**片段是截断，不是结论**。")
    A("> 研报属他人叙事：**只有引用权，不构成买卖理由**（设计方案 DEC-2）。")
    A("")
    A(f"来源：{m['broker'] or '机构未知'}｜发布日：{m['pub_date'] or '未知'}"
      + (f"｜合集主题：{m['theme']}" if m["theme"] else ""))
    A("")
    if exc:
        A(f"### 原文片段（{m['excerpt_chars']:,} 字预算内实取 {len(exc):,} 字；全文 {m['chars']:,} 字）")
    else:
        A("### 原文片段（无）")
    A("")
    A(exc if exc else
      "（**无文本层**：该 PDF 抽取不到文本，疑为扫描件，需要 OCR 才能补全正文 —— "
      "frontmatter 与元数据仍然有效。）")
    A("")
    A("## 依据")
    A("")
    A("| 项 | 值 |")
    A("|:--|:--|")
    A(f"| 原文（正本，**未复制进库**） | {m['ref']} |")
    A(f"| 源文件 sha256 | {m['sha256']} |")
    A(f"| 源文件大小 | {m['bytes']:,} 字节 |")
    A(f"| 抽取引擎 | {m['engine']} |")
    A(f"| 抽取规模 | {m['pages']:,} 页 / {m['chars']:,} 字（归一化后） |")
    A(f"| 片段口径 | 前 {m['excerpt_chars']:,} 字；起点：{m['excerpt_rule']} |")
    A(f"| 保质期依据 | {m['review_note']} |")
    A(f"| 入库时刻 | {m['fetched_at']} |")
    A("")
    A("抽取说明：pypdfium2 输出的 CRLF 已归一为 LF；引擎回落时上面已标明。PDF 文本层与排版"
      "可能有差异，**引用请回原件**。本库不存 PDF 二进制、不存全文。")
    A("")
    A("## 判据（怎么知道它是错的）")
    A("")
    A("本卡**未登记可机器求值的判据**（verifiable: false）：研报观点要证伪，须先把命题写成"
      "策略文件（apps\\strategy\\examples\\）跑 strategy backtest，或走 md_tools kb advise 的"
      "事件基率。在此之前本卡只有引用权 —— 不得作为仓位结论的依据。")
    A("")
    A("## 适用边界")
    A("")
    A(f"- 时效性：发布日 {m['pub_date'] or '未知'}，review_by {m['review_by']}"
      + ("（**已过期**：检索降权、需复核）" if m["expired"] else ""))
    A("- 研报样本区间/参数未必可复现；本库只做「哪里说过什么」的索引，不背书其结论。")
    A("- 本卡 level=inform：**不改变任何仓位结论**。")
    A("")
    return "\n".join(L)


# ---------------------------------------------------------------- 台账与锁
def ledger_load(p: Path) -> dict:
    if not p.exists():
        return {"schema": 1, "entries": {}}
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:                                       # noqa: BLE001
        raise RuntimeError(f"台账损坏（{p}）: {e}；请人工处置（**不自动重建** —— "
                           f"空台账会把已入库的卡全部重写一遍）") from e
    if not isinstance(d, dict) or not isinstance(d.get("entries"), dict):
        raise RuntimeError(f"台账结构不认识（{p}）: 缺 entries 字典；请人工处置")
    return d


def ledger_save(p: Path, d: dict) -> None:
    d["schema"] = 1
    d["updated_at"] = now_iso()
    tmp = Path(str(p) + ".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def lock_acquire(dst: Path, ignore: bool) -> Path:
    """单写方互斥（O_EXCL 建锁）。返回锁路径，调用方负责 in finally 释放。"""
    lp = dst / LOCK_NAME
    if ignore and lp.exists():
        log(f"--忽略锁：接管已存在的锁 {lp.name}（内容 {lp.read_text(encoding='utf-8', errors='replace')[:60]}）")
        return lp
    try:
        fd = os.open(str(lp), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        age_h = (time.time() - lp.stat().st_mtime) / 3600.0
        if age_h >= LOCK_STALE_HOURS:
            log(f"锁 {lp.name} 已存在 {age_h:.1f} 小时（>{LOCK_STALE_HOURS}h，判崩溃残留）→ 自动接管")
            return lp
        raise RuntimeError(f"db_locked: 另一实例正在跑（锁 {lp}，{age_h * 60:.1f} 分钟前建立）"
                           f"—— 等它结束，或确认无人在跑后传 --忽略锁")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(f"pid={os.getpid()} at={now_iso()}\n")
    return lp


def lock_release(lp: Path) -> None:
    try:
        lp.unlink()
    except Exception:                                            # noqa: BLE001
        pass


# ---------------------------------------------------------------- 主流程
def main() -> int:
    t0 = time.time()
    argv = sys.argv
    as_json = "--json" in argv

    def emit(ok, data=None, code="", msg=""):
        if as_json:
            env = {"schema": 1, "ok": ok, "command": "知识库入库"}
            env["data" if ok else "error"] = data if ok else {"code": code, "message": msg}
            # ⚠️ **不带 ensure_ascii=False**（CLI 接口规范第 1 节）：Windows 管道按 locale 编码，
            # ASCII 转义零编码歧义，json.loads 后中文自动还原。
            print(json.dumps(env, default=str), flush=True)

    def val(flag, default=None):
        return argv[argv.index(flag) + 1] if flag in argv else default

    def bad(msg):
        log(f"bad_args: {msg}")
        emit(False, code="bad_args", msg=msg)
        return 2

    dry = "--dry-run" in argv
    update = "--更新" in argv
    ignore_lock = "--忽略锁" in argv
    src = Path(val("--源", str(DEFAULT_SRC))).expanduser()
    dst = Path(val("--目标", str(DEFAULT_DST))).expanduser()
    engine = val("--引擎", "auto")
    if engine not in ("auto", "pdfium", "pypdf"):
        return bad(f"--引擎 只接受 auto|pdfium|pypdf（收到 {engine!r}）")
    raw_limit = val("--limit")
    limit = 0
    if raw_limit is not None:
        try:
            limit = int(raw_limit)
        except (TypeError, ValueError):
            return bad(f"--limit 需整数（收到 {raw_limit!r}）")
        if limit < 1:
            return bad(f"--limit 需 >=1（收到 {limit}）")
    raw_exc = val("--摘要字数", str(EXCERPT_CHARS))
    try:
        excerpt_chars = int(raw_exc)
    except (TypeError, ValueError):
        return bad(f"--摘要字数 需整数（收到 {raw_exc!r}）")
    if excerpt_chars < MIN_EXCERPT:
        return bad(f"--摘要字数 需 >= {MIN_EXCERPT}（收到 {excerpt_chars}）—— 更短的片段没有检索价值")
    raw_excl = val("--排除", DEFAULT_EXCLUDE)
    exclude = [x.strip() for x in (raw_excl or "").split(",") if x.strip()]
    if not src.is_dir():
        return bad(f"--源 不是目录：{src}")

    log(f"知识入库{'' if not dry else '（--dry-run）'}：源 {src} → 目标 {dst}")
    all_files = []
    for p in sorted(src.rglob("*"), key=lambda x: str(x)):
        if not p.is_file() or p.suffix.lower() not in EXTS:
            continue
        rel = p.relative_to(src)
        if any(part.startswith(".") for part in rel.parts):
            continue
        all_files.append(p)
    n_before = len(all_files)
    files = [p for p in all_files if not any(fnmatch.fnmatch(p.name, pat) for pat in exclude)]
    n_excl = n_before - len(files)
    total = len(files)
    if limit:
        files = files[:limit]
    n_pdf = sum(1 for p in files if p.suffix.lower() == ".pdf")
    log(f"扫描 {n_before} 个 .pdf/.md/.txt；排除 {n_excl} 个（{'、'.join(exclude) if exclude else '无'}）；"
        f"本次处理 {len(files)} 个（PDF {n_pdf}）" + (f"（--limit {limit}）" if limit else ""))

    themes = load_themes(src)
    if themes:
        log(f"合集说明.txt 已载入：{len(themes) - 2} 条主题映射（用于 tags）")
    if not dry and not dst.exists():
        dst.mkdir(parents=True, exist_ok=True)
        log(f"目标目录不存在，已创建：{dst}")

    lp = None
    try:
        # 取锁与读台账是"业务级拒绝"（db_locked / rejected → rc=1），不是内部错误 ——
        # 2026-10-06 实测：旧实现让 RuntimeError 冒到 __main__ 兜底 ⇒ 报成 rc=3 error，
        # 调用方（无人值守链/门禁）会把"另一个实例在跑"当成程序崩溃处理。
        try:
            if not dry:
                lp = lock_acquire(dst, ignore_lock)
            led = ledger_load(dst / LEDGER_NAME)
        except RuntimeError as e:
            m = str(e)
            code = "db_locked" if m.startswith("db_locked:") else "rejected"
            # envelope 的 message 不带分类前缀（CLI 接口规范第 6 节）
            log(m)
            emit(False, code=code,
                 msg=(m.split(":", 1)[1].strip() if code == "db_locked" else m)[:300])
            return 1
        entries = led["entries"]
        ingest_day = datetime.now().date()
        actions = []
        for i, p in enumerate(files, 1):
            try:
                data = p.read_bytes()
            except Exception as e:                               # noqa: BLE001
                actions.append({"ref": str(p), "status": "failed", "error": f"读源失败：{e}"[:200]})
                log(f"  [{i}/{len(files)}] ✗ 读源失败 {p.name}：{e}")
                continue
            sha = sha256_bytes(data)
            key = f"{p.resolve()}|{sha}"
            ent = entries.get(key)
            same_ref = [e for e in entries.values() if e.get("ref") == str(p.resolve())]
            pub, broker, title = parse_stem(p.stem)
            cid = make_id(pub, p.stem)
            card = dst / f"{cid}-{safe_name(title)}.md"
            card_exists = card.exists()
            if ent and card_exists:
                if ent.get("extract_version") != _EXTRACT_VERSION:
                    # 抽取口径变了 ⇒ 旧卡是**陈旧制品**，必须重写。
                    # 与源变更分开立状态：口径变了却报「源变更」是错的文案。
                    status = "update" if update else "rule_stale"
                elif sha256_file(card) == ent.get("card_sha256"):
                    status = "skip"
                else:
                    status = "edited"
            elif ent:
                status = "rewrite"
            elif same_ref:
                status = "update" if update else "changed"
            elif card_exists:
                status = "exists"
            else:
                status = "new"
            act = {"ref": str(p.resolve()), "id": cid, "card": card.name, "status": status,
                   "chars": 0, "pages": 0, "engine": "", "empty": False, "written": False,
                   "error": "", "sha256": sha, "bytes": len(data)}
            if status in ("skip", "edited", "exists", "changed", "rule_stale"):
                if status == "skip":
                    act.update(chars=ent.get("chars", 0), pages=ent.get("pages", 0),
                               engine=ent.get("engine", ""), empty=bool(ent.get("empty")))
                actions.append(act)
                log(f"  [{i}/{len(files)}] {_STATUS_LOG[status]:<6} {card.name}")
                continue
            # ---- 需要抽取（new / rewrite / update）
            try:
                if p.suffix.lower() == ".pdf":
                    text_raw, pages, eng = extract_pdf(data, engine)
                else:
                    text_raw, pages, eng = extract_text_file(data), 0, "text"
                text = normalize_text(text_raw)
            except Exception as e:                               # noqa: BLE001
                act.update(status="failed", error=str(e)[:200])
                actions.append(act)
                log(f"  [{i}/{len(files)}] ✗ 抽取失败 {p.name}：{e}")
                continue
            # 🔴 抽不到文本**不是失败**（2026-10-06 实测修正）：巨潮/券商 PDF 里确有**扫描件**
            # （公告域实测 66 MB / 129 页半年报逐页 0 字符且不抛错）。旧实现把它记 failed
            # ⇒ 那张卡永远不会落盘，"无文本层"这一类在台账里无从统计（判据在骗自己）。
            # 现按公告域同口径**仍写卡**（frontmatter 与指针有效，正文位写明需 OCR），
            # 只是把 empty 标志置位、在计划与汇总里显式报数。
            off, rule = pick_excerpt_start(text)
            exc = text[off:off + excerpt_chars]
            vol = is_volatile(title) or is_volatile(p.stem)
            rb, rb_note = review_by_for(vol, pub, ingest_day)
            theme = theme_of(themes, pub, broker, title)
            meta = {
                "id": cid, "title": title, "tags": tags_for(title, theme),
                "ref": str(p.resolve()), "fetched_at": now_iso(),
                "review_by": rb, "review_note": rb_note, "volatile": vol,
                "broker": broker, "pub_date": pub, "theme": theme,
                "excerpt": exc, "excerpt_chars": excerpt_chars, "excerpt_rule": rule,
                "chars": len(text), "pages": pages, "engine": eng,
                "sha256": sha, "bytes": len(data),
                "expired": rb < ingest_day.isoformat(),
            }
            content = build_card(meta)
            act.update(chars=len(text), pages=pages, engine=eng, empty=len(text) < MIN_BODY_CHARS,
                       written=True, content=content, meta=meta)
            actions.append(act)
            log(f"  [{i}/{len(files)}] {_STATUS_LOG[status]:<6} {card.name}"
                f"（{pages} 页 / {len(text):,} 字 / 片段 {len(exc):,} 字 / {eng}）"
                + ("  ← **无文本层（疑扫描件，需 OCR）**" if len(text) < MIN_BODY_CHARS else ""))

        # ---- 计划（**任何写盘之前**）
        cnt = {k: sum(1 for a in actions if a["status"] == k)
               for k in ("new", "rewrite", "update", "skip", "changed", "edited", "exists", "rule_stale", "failed")}
        n_written = sum(1 for a in actions if a["written"])
        n_empty = sum(1 for a in actions if a["written"] and a["empty"])
        log("== 计划（" + ("--dry-run：不写盘、不碰台账" if dry else "即将写盘") + "）==")
        print("  " + pad_r("状态", 10) + pad_r("卡片 ID", 22) + pad_l("页", 5) + pad_l("全文字数", 11)
              + pad_l("片段", 9) + "  目标文件")
        for a in actions:
            print("  " + pad_r(_STATUS_LOG[a["status"]], 10) + pad_r(a.get("id", "-"), 22)
                  + pad_l(a.get("pages", 0), 5) + pad_l(f"{a.get('chars', 0):,}", 11)
                  + pad_l((len(a.get("meta", {}).get("excerpt", "")) if a.get("meta") else 0), 9)
                  + "  " + a.get("card", "-")
                  + ("  ← 扫描件（无文本层）" if a.get("empty") else "")
                  + (f"  ← {a['error']}" if a.get("error") else ""))
        log(f"计划汇总：写入 {n_written}（其中无文本层 {n_empty}）｜跳过 {cnt['skip']}｜"
            f"源变更 {cnt['changed']}｜卡被改 {cnt['edited']}｜台账外 {cnt['exists']}｜"
            f"口径陈旧 {cnt['rule_stale']}（加 --更新 重写）｜失败 {cnt['failed']}")

        # ---- 写盘
        if not dry:
            for a in actions:
                if not a["written"]:
                    continue
                path = dst / a["card"]
                tmp = Path(str(path) + ".tmp")
                try:
                    data_out = a["content"].encode("utf-8")
                    tmp.write_bytes(data_out)
                    os.replace(tmp, path)                        # 原子：.tmp → os.replace
                except Exception as e:                           # noqa: BLE001
                    a.update(status="failed", written=False, error=f"写卡失败：{e}"[:200])
                    log(f"  ✗ 写卡失败 {path}：{e}")
                    continue
                entries[f"{a['ref']}|{a['sha256']}"] = {
                    "ref": a["ref"], "sha256": a["sha256"], "card": a["card"],
                    "card_sha256": sha256_bytes(data_out), "chars": a["chars"],
                    "pages": a["pages"], "engine": a["engine"], "empty": a["empty"],
                    # 🔴 必须写：读侧靠它判「口径陈旧」。曾只改读侧漏写侧 ⇒
                    # 台账永远缺这个键，于是每次运行都重写全部卡片（幂等性破）。
                    "extract_version": _EXTRACT_VERSION,
                    "first_seen": a["meta"]["fetched_at"], "last_seen": a["meta"]["fetched_at"],
                }
            cnt = {k: sum(1 for a in actions if a["status"] == k)
                   for k in ("new", "rewrite", "update", "skip", "changed", "edited", "exists", "rule_stale", "failed")}
            n_written = sum(1 for a in actions if a["written"])
            n_empty = sum(1 for a in actions if a["written"] and a["empty"])
            # 只在**真有写卡**时落台账：空跑不重写（否则 updated_at 每次都变、还会把
            # "台账丢失 + 卡都在（exists）"那种情形固化成一份 0 条目的空台账）。
            if n_written:
                ledger_save(dst / LEDGER_NAME, led)
                log(f"台账已更新：{dst / LEDGER_NAME}（条目 {len(entries)}）")
            else:
                log("台账未变更（本次未写卡）")

        bad_n = cnt["failed"] + cnt["changed"] + cnt["edited"] + cnt["exists"]
        msg = (f"failed={cnt['failed']} changed={cnt['changed']} "
               f"edited={cnt['edited']} exists={cnt['exists']}")
        log(f"完成{'（dry-run，未写盘）' if dry else ''}：写入 {n_written} / 跳过 {cnt['skip']} / "
            f"源变更 {cnt['changed']} / 卡被改 {cnt['edited']} / 台账外 {cnt['exists']} / "
            f"失败 {cnt['failed']}（耗时 {time.time() - t0:.1f}s）")
        if not dry:
            if n_written:
                log(f"幂等判据：同一命令二次运行 skipped 应 = 本次 written = {n_written}")
            elif cnt["skip"]:
                log(f"幂等：本次全部命中台账（skipped {cnt['skip']}），未写盘")
        if cnt["changed"]:
            log("提示：源变更 = 同一路径的源文件内容变了（台账里没有这个 sha256）。"
                "确认要重写卡片就加 --更新。")
        data = {
            "src": str(src), "dst": str(dst), "dry_run": dry, "update": update,
            "engine": engine, "excerpt_chars": excerpt_chars,
            "scanned": n_before, "excluded": n_excl, "selected": len(actions),
            "written": n_written, "empty": n_empty, "skipped": cnt["skip"],
            "changed": cnt["changed"], "edited": cnt["edited"], "exists": cnt["exists"],
            "failed": cnt["failed"], "ledger": str(dst / LEDGER_NAME),
            "ledger_entries": len(entries), "elapsed_ms": int((time.time() - t0) * 1000),
            "cards": [{k: a.get(k) for k in ("ref", "id", "card", "status", "chars", "pages",
                                             "engine", "empty", "written", "error")}
                      for a in actions],
        }
        emit(not bad_n, data, code="partial_fail", msg=msg)
        return 1 if bad_n else 0
    finally:
        if lp is not None:
            lock_release(lp)


_STATUS_LOG = {"new": "写入", "rewrite": "重建", "update": "更新", "skip": "跳过",
               "changed": "源变更", "rule_stale": "口径陈旧", "edited": "卡被改", "exists": "台账外", "failed": "失败"}


if __name__ == "__main__":
    import os as _os_cli
    import sys as _sys_cli
    _sys_cli.path.insert(0, _os_cli.path.dirname(_os_cli.path.dirname(_os_cli.path.abspath(__file__))))
    from _cli import guard_argv as _guard_argv
    _guard_argv(_KNOWN_FLAGS, __doc__, value_flags=_VALUE_FLAGS, command="知识库入库",
                allow_positional=False)
    try:
        _sys_cli.exit(_LOG.run(main))
    except SystemExit:
        raise
    except BaseException as _e:                                  # noqa: BLE001
        print(json.dumps({"schema": 1, "ok": False, "command": "知识库入库",
                          "error": {"code": "error", "message": str(_e)[:300]}}), flush=True)
        _sys_cli.exit(3)
