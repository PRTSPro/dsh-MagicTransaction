# -*- coding: utf-8 -*-
r"""知识库信源存档：URL / 本地正本 → 抓存到 E:\投资知识库\95-网页存档 → 输出卡片可用的引用串。

定位（为什么这是 scripts 下的正当新增）：
    入库规范 R11（2026-10-12 用户定）要求「无信源不许写卡」且「信源原文必须抓存 —— 能转 Markdown 的转 Markdown」。
    这是**每次入库都要跑**的拉取+落地动作（判据：需要第二次运行 ⇒ 正式资产 ⇒ scripts\v2\落地\），
    与 知识库入库.py 同族；本脚本**不生成任何卡片内容**，只做抓取/转换/存档/登记。

行为（顺序固定）：
    1. 抓取（--url，带 UA/超时）到临时文件；或直接取本地正本（--file，不联网）。
    2. 判定类型（Content-Type 优先，URL 后缀兜底）：html / pdf / docx / xlsx / pptx / json / 其他。
    3. **转换优先**：markitdown 转 Markdown，成功且正文长度 ≥ --最小字数 ⇒ 清洗站点样板后存 `.md`
       （存档 md **一律带 `kb_index: false` frontmatter** —— vault 里任何 .md 都会被 kb 当卡片解析，
       缺 frontmatter = 解析失败 ⇒ 质检 K2 判红；项目口径是**显式排除**，不许靠解析失败排除）；
       **HTML 转出来丢正文时改走 bs4 正文抽取兜底**（`extract_html_main`：去噪 → 取文本量前几大容器 →
       挑链接密度最低者 → 按块级元素逐段还原；两个解析器都试，取正文量长的那份 ——
       lxml 遇「提前出现的 `</html>`」会整段丢正文）。
       失败 / 太短（扫描件无文本层）/ 类型不支持 ⇒ **原样存档**（保留真实扩展名）。
       转出来的正文行（剔除图片/导航行）少于 8 行 ⇒ 判**噪声重**，`.md` 之外**同时保留原始件**（`.htm`/`.pdf`）。
    4. 落盘 `95-网页存档\<slug>.<ext>`；重名不覆盖，自动加 `-2` / `-3` 后缀。
       `--force` 重抓 ⇒ 落到「旧文件名主干 + **本次应有的**扩展名」（上次原样存档、这次转出正文时
       扩展名会从 `.htm` 变 `.md`），并把因此变陈旧、且索引已不再引用的旧件**回收**（不留孤儿）。
    5. 向 `95-网页存档\README.md` 索引表追加一行（本地文件 / 来源名 / 原始 URL / 状态）。
       **原始 URL 只允许出现在该索引**（卡片正文禁裸链接，质检 K13）。
    6. 打印卡片里该写的引用串：`[外部: <来源名>](95-网页存档/<file>)（抓取 YYYY-MM-DD）`。

幂等：该 URL **已存档** ⇒ 直接 skip（要重抓加 --force）；索引里是**「不可达」行**的 URL **不算已存档** ⇒
每次运行都会重试抓取（付费墙有时会开、站点有时会修），失败则 rc=1、不改索引。
抓取不可达（403 / 付费墙 / 连接失败）⇒ **不存档、rc=1** —— 按 R11 该信源不得用于写卡（只能进 0-索引\待验证.md）。

退出码（.agents\docs\CLI接口规范.md 第 2 节）：
    0 = 成功（含幂等 skip）；转换失败但原样存档成功也记 0（原样存档是允许路径）
    1 = fetch_failed（不可达 / 非 2xx）
    2 = bad_args（缺参数、--url 与 --file 同时给、存档目录不可用）
    3 = 内部错误

用法：
    %PY% 知识库源存档.py --url <URL> --名称 "上交所交易规则"          # 抓网页并转 MD
    %PY% 知识库源存档.py --file D:\x\研报.pdf --名称 "XX研报"          # 本地正本，不联网
    %PY% 知识库源存档.py --url <URL> --dry-run                         # 只探测类型与可转性，不落盘
    %PY% 知识库源存档.py --url <URL> --force --json                    # 重抓 + 机器可读输出
"""
import sys

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                            # noqa: BLE001
        pass

_KNOWN_FLAGS = ("--url", "--file", "--名称", "--slug", "--dry-run", "--force", "--json",
                "--存档目录", "--超时", "--最小字数")
_VALUE_FLAGS = ("--url", "--file", "--名称", "--slug", "--存档目录", "--超时", "--最小字数")

import hashlib                                               # noqa: E402
import json                                                  # noqa: E402
import os                                                    # noqa: E402
import re                                                    # noqa: E402
import sys as _sys                                           # noqa: E402
import tempfile                                              # noqa: E402
import time                                                  # noqa: E402
import unicodedata                                           # noqa: E402
import urllib.error                                          # noqa: E402
import urllib.parse                                          # noqa: E402
import urllib.request                                        # noqa: E402
from datetime import date, datetime                          # noqa: E402
from pathlib import Path                                     # noqa: E402

TODAY = date.today().isoformat()
DEFAULT_VAULT = Path(os.environ.get("ADATA_KB_VAULT") or r"E:\投资知识库")
ARCHIVE_SUBDIR = "95-网页存档"
INDEX_NAME = "README.md"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
DEFAULT_TIMEOUT = 45
MIN_CONVERT_CHARS = 400          # 转出来短于这个数 ⇒ 当"转不动"（扫描件/动态页）原样存档
MIN_CONTENT_LINES = 8            # 正文行（剔除图片/导航行）少于这个数 ⇒ 判"噪声重"，原始件同时保留

#: 扩展名 → 是否 markitdown 能转（不能转的直接原样存档）
CONVERTIBLE = {".pdf", ".docx", ".doc", ".pptx", ".ppt", ".xlsx", ".xls", ".html", ".htm",
               ".txt", ".md", ".csv", ".json", ".xml", ".epub"}
#: Content-Type 片段 → 扩展名
CT_MAP = (("application/pdf", ".pdf"), ("application/json", ".json"),
          ("text/html", ".html"), ("application/xhtml", ".html"),
          ("wordprocessingml", ".docx"), ("presentationml", ".pptx"),
          ("spreadsheetml", ".xlsx"), ("text/plain", ".txt"),
          ("text/csv", ".csv"), ("application/xml", ".xml"))


# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("知识库源存档")


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)
    _LOG.info(msg, quiet=True)   # 只落盘：人读那行仍由上面的 print 出


def _w(s) -> int:
    return sum(2 if unicodedata.east_asian_width(c) in ("W", "F") else 1 for c in str(s))


def _guard_argv() -> dict:
    args = _sys.argv[1:]
    if not args or any(a in ("-h", "--help") for a in args):
        print(__doc__)
        _sys.exit(0)
    for a in args:
        if a.startswith("--") and a not in _KNOWN_FLAGS:
            print(f"unknown flag {a}\n{__doc__}")
            _sys.exit(2)
    out = {"url": None, "file": None, "名称": None, "slug": None, "dry_run": False,
           "force": False, "json": False, "存档目录": None,
           "超时": DEFAULT_TIMEOUT, "最小字数": MIN_CONVERT_CHARS}
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("--dry-run",):
            out["dry_run"] = True
        elif a in ("--force",):
            out["force"] = True
        elif a in ("--json",):
            out["json"] = True
        elif a in _VALUE_FLAGS:
            if i + 1 >= len(args):
                print(f"{a} 需要取值\n{__doc__}")
                _sys.exit(2)
            key = a.lstrip("-")
            val = args[i + 1]
            out[key] = int(val) if key in ("超时", "最小字数") else val
            i += 1
        i += 1
    if bool(out["url"]) == bool(out["file"]):                    # 恰好给一个
        print(f"--url 与 --file 必须且只能给一个\n{__doc__}")
        _sys.exit(2)
    return out


def emit(ok: bool, data: dict, code: str = "", msg: str = "") -> None:
    print(json.dumps({"schema": 1, "ok": ok, "command": "知识库源存档",
                      "code": code, "message": msg, **data},
                     ensure_ascii=False, indent=2), flush=True)


# ---------------------------------------------------------------- 抓取 / 类型判定
def fetch(url: str, timeout: int) -> tuple[Path, str, str]:
    """返回 (临时文件, 扩展名, content-type)。非 2xx / 网络错 ⇒ 抛 RuntimeError。"""
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    suffix = Path(urllib.parse.urlparse(url).path).suffix.lower()
    tmp = Path(tempfile.mkdtemp(prefix="kb_src_")) / ("src" + (suffix or ".bin"))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            ct = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            body = r.read()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}（{e.reason}）") from e
    except Exception as e:                                       # noqa: BLE001
        raise RuntimeError(f"{type(e).__name__}: {e}") from e
    if not body:
        raise RuntimeError("响应体为空")
    tmp.write_bytes(body)
    ext = suffix
    if ext not in CONVERTIBLE:
        for frag, e2 in CT_MAP:
            if frag in ct:
                ext = e2
                break
    if not ext:
        ext = ".html"
    return tmp, ext, ct


def slugify(s: str, fallback: str) -> str:
    s = (s or "").strip().lower()
    s = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "-", s)
    s = re.sub(r"-{2,}", "-", s).strip("-")
    if not s:
        s = fallback
    return s[:60]


def slug_from_url(url: str) -> str:
    p = urllib.parse.urlparse(url)
    stem = Path(p.path).stem
    if not stem or stem in ("index", ""):
        stem = (p.netloc.replace(".", "-") + "-" + str(abs(hash(url)) % 10**8))
    return slugify(stem, "source")


# ---------------------------------------------------------------- 转换
def convert_md(src: Path, min_chars: int) -> tuple[str | None, str]:
    """返回 (markdown 文本 | None, 说明)。转不动返回 (None, 原因)。"""
    try:
        from markitdown import MarkItDown
    except Exception as e:                                       # noqa: BLE001
        return None, f"markitdown 不可用（{type(e).__name__}）"
    try:
        res = MarkItDown().convert(str(src))
        text = (res.text_content or "").strip()
    except Exception as e:                                       # noqa: BLE001
        return None, f"转换异常（{type(e).__name__}: {str(e)[:80]}）"
    if len(text) < min_chars:
        return None, f"转换正文过短（{len(text)} < {min_chars} 字）——判为无文本层/动态页"
    return text, f"markitdown 转出 {len(text)} 字"


# ---------------------------------------------------------------- HTML 正文兜底抽取
#: 非正文标签（脚本/导航/页脚/表单）
_HTML_DROP = ("script", "style", "nav", "footer", "header", "aside", "form",
              "noscript", "iframe", "svg", "button", "select", "option")
#: 段落级标签（各自成行）
_HTML_BLOCK = ("h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "td", "th",
               "blockquote", "pre", "dt", "dd")


def _html_best_text(raw: str, parser: str) -> str:
    """单解析器下的正文抽取：去噪 → 文本量前 5 大容器 → 选链接密度最低者 → 按块级元素逐段还原。"""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(raw, parser)
    for tag in soup(_HTML_DROP):
        tag.decompose()
    best, best_density = "", 2.0
    for el in sorted(soup.find_all(("div", "article", "section", "main", "td")),
                     key=lambda e: len(e.get_text("", strip=True)), reverse=True)[:5]:
        txt = el.get_text("", strip=True)
        if len(txt) < 300:
            continue
        density = sum(len(a.get_text("", strip=True)) for a in el.find_all("a")) / len(txt)
        if density >= min(best_density, 0.5):                    # 链接过半 ⇒ 导航块，不要
            continue
        leaves = [b for b in el.find_all(_HTML_BLOCK) if not b.find(_HTML_BLOCK)]
        seg = [s for s in (b.get_text(" ", strip=True) for b in leaves) if s]
        if seg:
            best, best_density = "\n".join(seg), density
    return best


def extract_html_main(src: Path) -> tuple[str | None, str]:
    """HTML 正文抽取：markitdown 转不出 / 只转出站点框架时的兜底。

    做法：去噪标签 → 按整块文本量取前 5 大容器 → 在其中挑**链接密度最低**的一个 →
    按块级元素逐段还原。**不含任何站点特例**，只看结构与链接密度。

    已知边界（宁缺勿错）：候选容器文本 <300 字直接跳过、抽出的正文 <200 字即判失败 ⇒
    **只有链接导航的极短页面不会被"兜"出一个正文**（那种页面按「转不动」原样存档，反而是对的）。

    ⚠️ 两个解析器都要跑，**按抽出的正文量择优**：
    实测机理（2026-10-12，gov.cn 公报页 content_5750630.htm）：该页在页头后**提前出现一个 `</html>`**，
    正文排在它后面 —— **libxml2（lxml 后端）遇到 `</html>` 就收尾，其后整棵子树全丢**
    （实测该页 lxml 只抽出 99 字，连"佣金"都搜不到；html.parser 抽出 8273 字）。
    所以"解析没抛异常"绝不能当成功，必须拿 html.parser 的结果比对取长。
    """
    try:
        from bs4 import BeautifulSoup                    # noqa: F401
    except Exception as e:                                       # noqa: BLE001
        return None, f"bs4 不可用（{type(e).__name__}）"
    raw = src.read_bytes().decode("utf-8", errors="replace")
    if len(raw) > 3_000_000:
        return None, f"页面过大（{len(raw) // 1024} KB），跳过正文兜底"
    best_txt, best_parser = "", ""
    for parser in ("lxml", "html.parser"):
        try:
            t = _html_best_text(raw, parser)
        except Exception:                                        # noqa: BLE001
            continue
        if len(t) > len(best_txt):
            best_txt, best_parser = t, parser
    if len(best_txt) < 200:
        return None, f"bs4 正文过短（{len(best_txt)} 字）"
    return best_txt, f"bs4 正文抽取 {len(best_txt)} 字（{best_parser}）"


def ensure_md_frontmatter(text: str, title: str, ts: str) -> str:
    """存档 `.md` 必须带 frontmatter + `kb_index: false`。

    为什么（有实测教训）：vault 里任何 `.md` 都会被 kb 当卡片走一遍解析；**缺 frontmatter = 解析失败**
    （kb.rs 只打一行 stderr WARN 就丢）⇒ 质检 K2 判红、门禁红。项目口径是**显式排除**（`kb_index: false`），
    绝不许靠"解析失败"实现排除。原始 URL 不放这里（只留 95-网页存档/README.md 索引）。
    """
    if text.lstrip().startswith("---"):
        return text
    t = (title or "").replace("'", "''")
    fm = ("---\n"
          f"title: '{t}'\n"
          "kb_index: false\n"
          "source:\n"
          "  kind: external\n"
          "  ref: '见 95-网页存档/README.md 索引（原始 URL 只记在该索引）'\n"
          f"  fetched_at: '{ts}'\n"
          "---\n\n")
    return fm + text


def content_lines(text: str) -> int:
    """正文行计数：剔除图片行/超短导航行——用于识别「转出来全是网站框架」的噪声页。

    HTML 页（尤其政府站/门户站）转 MD 会把「微信/视频号/APP下载」之类的框架一起带进来，
    字数够但实质内容为零。这类必须**同时保留原始件**，否则存档不能当证据用。
    """
    return sum(1 for ln in text.splitlines()
               if len(ln.strip()) >= 20 and not ln.strip().startswith(("![", "* [", "- [")))


#: 网页框架行（页头导航 / 页脚备案 / 分享按钮）——保守清单，只删无信息量的站点样板。
#: ⚠️ 只按这些**站点样板特征**删；任何像句子的一律保留（宁多留噪声，不丢正文）。
_CHROME_RE = re.compile(
    r"网站标识码|ICP备|京公网备|沪公网备|公网安备|版权所有|返回主站|当前位置|"
    r"主办单位|技术支持|纠错|营业执照|免责声明|分享到|扫一扫|关注微信|"
    r"^\s*#{2,}\s*\[!\[|^\s*\[!\[.*\]\(.*\)\s*$|^\s*\*?\s*!\[.*\]\(.*\)\s*$|"
    r"^\s*\[[^\]]{0,6}\]\(http[^)]*\)\s*$"
)


def clean_md(text: str) -> tuple[str, int]:
    """保守清洗站点样板行，返回 (清洗后文本, 删除行数)。宁多留噪声，不删句子。"""
    kept, dropped = [], 0
    for ln in text.splitlines():
        s = ln.strip()
        if s and _CHROME_RE.search(s):
            dropped += 1
            continue
        kept.append(ln)
    out = re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()
    return out, dropped


# ---------------------------------------------------------------- 索引
def index_path(archive: Path) -> Path:
    return archive / INDEX_NAME


def index_has_url(idx: Path, url: str) -> bool:
    return index_find_row(idx, url)[2]


def index_find_row(idx: Path, url: str) -> tuple[int | None, str | None, bool]:
    """找该 URL 的索引行：返回 (行号, 本地文件名, 是否已存档)。

    ⚠️ 区分「已存档」与「不可达」两种行：**不可达行里的 URL 不算已存档**，
    再次运行应当**重试抓取**（付费墙有时会开、站点有时会修），不许静默跳过。
    """
    if not url or not idx.exists():
        return None, None, False
    for i, ln in enumerate(idx.read_text(encoding="utf-8", errors="replace").splitlines()):
        if ln.startswith("|") and url in ln:
            cells = [c.strip() for c in ln.strip().strip("|").split("|")]
            fname = cells[0] if cells else None
            archived = bool(fname) and fname not in ("—", "-")
            return i, fname, archived
    return None, None, False


def index_mentions(idx: Path, fname: str) -> bool:
    """索引里是否还有行以该文件名为「本地文件」列（**精确匹配单元格**，不用子串）。

    为什么必须精确：`x.md` 是 `x-raw.md` 的子串，用 `in` 会把「已被回收」误判成「仍被引用」，
    于是陈旧件永远删不掉；反过来 `x-raw.md` 也可能因为行文本里提到过它而误判。
    """
    if not idx.exists():
        return False
    for ln in idx.read_text(encoding="utf-8", errors="replace").splitlines():
        if ln.startswith("|"):
            cells = [c.strip() for c in ln.strip().strip("|").split("|")]
            if cells and cells[0] == fname:
                return True
    return False


def retire_superseded(archive: Path, idx: Path, keep: set, cands: list) -> list:
    """回收 --force 重抓后被取代的旧件（换扩展名必然留下旧文件）。

    只在 `--force` 路径调用。两道保险缺一不可：
      (a) 不是这次写出的新件（`keep`）；
      (b) **索引里已无任何行引用它** —— 否则可能删掉别的 URL 的存档。
    回收失败不抛（留痕即可）：存档目录里多一个文件，比因删不掉而中断重抓轻。
    """
    gone = []
    for c in cands:
        if c is None or c in keep or not c.exists() or index_mentions(idx, c.name):
            continue
        try:
            c.unlink()
            gone.append(c.name)
        except OSError as e:                                     # noqa: BLE001
            log(f"旧件回收失败（{type(e).__name__}）：{c}")
    return gone


def index_write_row(idx: Path, lineno: int | None, row: str) -> None:
    """行号给定 ⇒ 替换该行（--force 重抓，不许留重复行）；否则插到不可达区之前。"""
    text = idx.read_text(encoding="utf-8") if idx.exists() else ""
    lines = text.splitlines()
    if lineno is not None and 0 <= lineno < len(lines):
        lines[lineno] = row
    else:
        insert_at = None
        for i, ln in enumerate(lines):
            if re.match(r"^\|\s*—\s*\|", ln):                    # 不可达行区之前
                insert_at = i
                break
        if insert_at is None:
            last = max([i for i, ln in enumerate(lines) if ln.startswith("|")], default=len(lines) - 1)
            insert_at = last + 1
        lines.insert(insert_at, row)
    idx.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- 主流程
def main() -> int:
    a = _guard_argv()
    vault = Path(a["存档目录"] or DEFAULT_VAULT)
    archive = vault if a["存档目录"] else vault / ARCHIVE_SUBDIR
    if not archive.exists():
        log(f"存档目录不存在：{archive}")
        return 2
    idx = index_path(archive)

    src_label = a["url"] or a["file"]
    prev_lineno, prev_file, prev_archived = (index_find_row(idx, a["url"]) if a["url"]
                                             else (None, None, False))
    if a["url"] and not a["force"] and prev_archived:
        log(f"幂等：该 URL 已存档，跳过（重抓加 --force）\n  {a['url']}")
        return 0

    tmp = None
    if a["url"]:
        log(f"抓取 {a['url']}")
        try:
            tmp, ext, ct = fetch(a["url"], a["超时"])
        except RuntimeError as e:
            log(f"抓取失败：{e}")
            log("按 R11：**不存档、不得据此写卡** —— 只可进 0-索引\\待验证.md")
            emit(False, {"url": a["url"], "archived": None, "reason": str(e)},
                 code="fetch_failed", msg=str(e))
            return 1
        log(f"  类型 {ct or '未知'} → 扩展名 {ext}")
    else:
        p = Path(a["file"])
        if not p.exists():
            log(f"本地正本不存在：{p}")
            return 2
        ext = p.suffix.lower() or ".bin"
        tmp = p
        log(f"本地正本 {p}（{(p.stat().st_size / 1024):.0f} KB）")

    if a["url"]:
        url_path = urllib.parse.urlparse(a["url"]).path
        name = a["名称"] or Path(url_path).name or urllib.parse.urlparse(a["url"]).netloc
        slug_hint = a["slug"] or Path(url_path).stem
        slug_fallback = slug_from_url(a["url"])
    else:
        name = a["名称"] or Path(a["file"]).name
        slug_hint = a["slug"] or Path(a["file"]).stem
        slug_fallback = "source"
    slug = slugify(slug_hint, slug_fallback)

    # 转换优先（转出后做保守的站点样板清洗，再判噪声）
    md_text, why = (None, "类型不支持转换")
    dropped = 0
    if ext in CONVERTIBLE:
        md_text, why = convert_md(tmp, a["最小字数"])
        if ext in (".html", ".htm") and (not md_text or content_lines(md_text) < MIN_CONTENT_LINES):
            lost = not md_text                                   # 先记状态，再覆盖 md_text
            fb, why_fb = extract_html_main(tmp)                  # markitdown 丢正文 ⇒ 自己抽
            if fb and len(fb) > len(md_text or ""):
                md_text = fb
                why = f"markitdown {'失败' if lost else '只转出站点框架'}，改走 {why_fb}"
        if md_text:
            md_text, dropped = clean_md(md_text)
            why += f"；清洗样板 {dropped} 行"
    noisy = bool(md_text) and content_lines(md_text) < MIN_CONTENT_LINES
    log(f"转换判定：{why}" + (f"；正文行仅 {content_lines(md_text)} 行 ⇒ 噪声重，将同时保留原始件"
                              if noisy else ""))

    if a["dry_run"]:
        log(f"[dry-run] 将存为 {slug}.{'md' if md_text else ext.lstrip('.')}"
            f"（{'转 MD' if md_text else '原样存档'}{'＋原始件' if noisy else ''}），索引 {idx}")
        emit(True, {"url": a["url"], "file": a["file"], "ext": ext,
                    "converted": bool(md_text), "noisy": noisy, "reason": why, "dry_run": True},
             code="dry_run")
        return 0

    # 落盘：--force 重抓 ⇒ 落到「原标题主干 + **本次应有的**扩展名」，不许沿用旧扩展名。
    # 实测教训（2026-10-12）：旧写法 `out = archive / prev_file` 在「上次原样存档 .htm、
    # 这次兜底抽出正文 ⇒ out_ext=.md」时会把 Markdown **写进 .htm**，紧接着原始件同存又把同一个
    # 路径覆盖回原始字节 ⇒ 转出的正文**静默丢失**，索引却照记「已存档」。
    out_ext = ".md" if md_text else (ext if ext else ".bin")
    stale = []                                                   # 换扩展名后可能变陈旧的旧件
    if a["force"] and prev_file:
        stem = Path(prev_file).stem
        out = archive / f"{stem}{out_ext}"
        stale = [archive / prev_file, archive / f"{stem}{ext}", archive / f"{stem}-raw{ext}"]
    else:
        out = archive / f"{slug}{out_ext}"
        n = 2
        while out.exists():
            out = archive / f"{slug}-{n}{out_ext}"
            n += 1
    ts = datetime.now().isoformat(timespec="seconds")
    if md_text:
        out.write_text(ensure_md_frontmatter(md_text, name, ts), encoding="utf-8")
    elif out_ext == ".md":                                       # 原样存档的也是 .md ⇒ 同样必须显式排除
        raw_txt = Path(tmp).read_text(encoding="utf-8", errors="replace")
        out.write_text(ensure_md_frontmatter(raw_txt, name, ts), encoding="utf-8")
    else:
        out.write_bytes(Path(tmp).read_bytes())
    log(f"已存档 {out}（{(out.stat().st_size / 1024):.0f} KB）")

    # 原始件同存**只在「转出了正文、但正文行太少（噪声重）」时**做。
    # 转不动（md_text 为空）时 out 本身就是原始件，再"同存"一次只会把 out 覆盖一遍，
    # 日志还会打出「原始件同时保留 <与 out 同一路径>」这种误导行。
    raw = None
    if noisy:
        raw = archive / f"{Path(out.stem)}{ext}"
        if raw == out or raw.exists():
            raw = archive / f"{Path(out.stem)}-raw{ext}"
        raw.write_bytes(Path(tmp).read_bytes())
        log(f"原始件同时保留 {raw}")
    raw_name = raw.name if raw else None

    # 索引登记（原始 URL 只允许出现在这里）
    if md_text:
        status = (f"已存档（{why}；噪声重，原始件 {raw_name} 同存，引用前须核对原文）"
                  if noisy else f"已存档（{why}）")
    else:
        status = f"原样存档（不可转 MD：{why}）"
    if a["url"]:
        row = f"| {out.name} | {name} | {a['url']} | {status} |"
    else:
        sha = hashlib.sha256(Path(tmp).read_bytes()).hexdigest()[:12]
        row = f"| {out.name} | {name}（本地正本，不联网） | —（本地：{Path(tmp)}；sha256:{sha}） | {status} |"
    index_write_row(idx, prev_lineno if a["url"] else None, row)
    gone = retire_superseded(archive, idx, {out} | ({raw} if raw else set()), stale)
    for g in gone:
        log(f"旧件已回收 {archive / g}（重抓换了扩展名，索引已不再引用 ⇒ 不留孤儿）")
    log(f"索引已更新 {idx}")

    cite = f"[外部: {name}](95-网页存档/{out.name})（抓取 {TODAY}）"
    log("卡片里写这一行引用（**禁裸 http(s)://**）：")
    print(f"    {cite}", flush=True)
    emit(True, {"url": a["url"], "file": a["file"], "archived": str(out),
                "raw_kept": raw_name, "retired": gone, "converted": bool(md_text), "noisy": noisy,
                "reason": why, "index": str(idx), "citation": cite}, code="ok")
    return 0


if __name__ == "__main__":
    import os as _os_cli
    _sys.path.insert(0, _os_cli.path.dirname(_os_cli.path.dirname(_os_cli.path.abspath(__file__))))
    try:
        _sys.exit(_LOG.run(main))
    except SystemExit:
        raise
    except BaseException as _e:                                  # noqa: BLE001
        print(json.dumps({"schema": 1, "ok": False, "command": "知识库源存档",
                          "error": {"code": "error", "message": str(_e)[:300]}}), flush=True)
        _sys.exit(3)
