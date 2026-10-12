# -*- coding: utf-8 -*-
r"""知识库卡片元数据增强（架构约定·档2，2026-10-10）。

给指定目录下的卡片**就地**补「检索/连接元数据」字段（约定见 `E:\投资知识库\0-索引\KB架构设计.md`），
只动 frontmatter，**不改正文、不改 id / title / tags / level / source**。

补齐字段（缺则写、有则按本脚本口径覆盖 ⇒ 幂等）：
  aliases: [<id>]              唯一链接令牌（Obsidian 用 [[id]] 解析；未来的 kb 图）
  applies_to: [<受控词表>]      语义面，取自 title+tags+子目录的关键词映射
  confidence: high|medium|low  证据强度（本机实测=high；source.kind=report=low；其余=medium）
  answers: "…"                 检索意图锚（用卡片自身标题 + 典型场景，非编造）
  related: [<id>…]             仅当正文**真实存在** `[[id]]` / `[知识: id]` 时才写（当前多为空）

设计取舍：
  · `related` **不按标签自动连边** —— 标签撞名会制造噪声图；本仓 15-量化通识/40-投研
    当前零交叉引用，故 related 基本留空，待人工/引擎消费时再补（KB架构设计.md 已声明）。
  · 这些字段是 kb.rs 窄 YAML 子集允许的 `key: value` / `key: [a, b]`，引擎**当前不消费**
    （unknown key → 忽略），因此对 `kb find` / `kb search` 与 sha256 固定的金题集判据**零影响**；
    改完仍须复跑 `知识库质检.py` 与 `知识库检索验收.py` 证明没动检索面。

⚠️ 本脚本是**幂等后处理器**：卡片（重新）生成后须再跑一次；重复运行结果一致。

用法：
    python 知识库元数据增强.py --dry-run                 # 只出计划，不写盘（先跑它）
    python 知识库元数据增强.py                           # 默认 15-量化通识 + 40-投研
    python 知识库元数据增强.py 15-量化通识 --json
退出码：0 成功；2 写盘异常。
"""
import argparse
import json
import re
import sys
from pathlib import Path

VAULT = Path(r"E:\投资知识库")
DEFAULT_DIRS = ["15-量化通识", "40-投研"]
MANAGED = ("aliases", "applies_to", "confidence", "answers", "related")
# 手工撰写的「精华卡」前缀：由人 / 子代理逐张提炼，元数据是**手写**的，机械增强**禁止覆盖**。
# （LIT- = 文献精华卡，见 investment-desk `references\入库规范.md`。）
SKIP_PREFIXES = ("LIT-",)

VOCAB_ORDER = ["A股", "ETF", "港股", "美股", "日频", "周频", "高频",
               "横截面", "时序", "做多", "做空", "因子", "组合",
               "回测", "风控", "宏观", "数据", "工具"]

# 子目录 → 语义面（15-量化通识 专用；40-投研 无子目录）
SUB_VOCAB = {
    "03-回测绩效": ["回测"],
    "04-风险管理": ["风控"],
    "05-数据获取": ["数据"],
    "06-工具语言": ["工具"],
    "07-系统建设": ["工具"],
    "08-宏观分析": ["宏观"],
}

# 关键词（title + tags，小写匹配）→ 语义面
KEY_VOCAB = [
    (["a股", "沪深", "个股", "上市公司", "股票池"], "A股"),
    (["etf", "指数基金"], "ETF"),
    (["港股", "h股", "恒生"], "港股"),
    (["美股", "标普", "纳斯达克", "纳指"], "美股"),
    (["高频", "tick", "分钟"], "高频"),
    (["日频", "日线", "每日"], "日频"),
    (["周频", "周线", "周报", "每周"], "周频"),
    (["横截面", "选股", "选品", "截面"], "横截面"),
    (["时序", "择时", "动量", "趋势", "均值回归", "时间序列", "情绪", "市场温度"], "时序"),
    (["多空", "做空", "中性", "对冲", "融券", "股指期货", "空头"], "做空"),
    (["只做多", "做多", "多头"], "做多"),
    (["因子", "alpha", "ic", "风险溢价"], "因子"),
    (["组合", "权重", "仓位", "配置", "轮动", "持仓"], "组合"),
    (["回测", "样本外", "过拟合", "前视", "幸存者", "walk-forward", "偏差", "拟合"], "回测"),
    (["风控", "风险", "var", "cvar", "回撤", "止损", "熔断", "敞口", "保证金"], "风控"),
    (["宏观", "利率", "通胀", "流动性", "美林", "regime", "经济", "货币政策", "gdp", "cpi", "政策"], "宏观"),
    (["数据", "行情", "复权", "数据源", "api", "清洗", "对齐", "字段"], "数据"),
    (["工具", "python", "语言", "库", "框架", "工程", "系统建设", "代码", "编程"], "工具"),
]

SECTION_RE = re.compile(r"^##\s*([^\n]*?)\s*$", re.M)


def split_frontmatter(text):
    """返回 (fm_lines, body, nl)。首行必须是 ---；否则返回 (None, ...)。"""
    nl = "\r\n" if "\r\n" in text else "\n"
    t = text.replace("\r\n", "\n")
    m = re.match(r"^---\n(.*?)\n---\n?(.*)$", t, re.S)
    if not m:
        return None, t, nl
    return m.group(1).split("\n"), m.group(2), nl


def unquote(s):
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "'\"":
        return s[1:-1]
    return s


def read_kv(fm_lines):
    """只读本脚本要用的键：id/title/tags/level/source.kind。"""
    got = {"id": "", "title": "", "tags": [], "level": "", "source_kind": ""}
    nest = None
    for ln in fm_lines:
        if not ln.strip() or ln.strip().startswith("#"):
            continue
        if ":" not in ln:
            continue
        k, _, v = ln.partition(":")
        indented = ln[:1] in (" ", "\t")
        k = k.strip()
        v = v.strip()
        if v == "":
            nest = k
            continue
        if indented and nest == "source" and k == "kind":
            got["source_kind"] = unquote(v)
        elif not indented:
            nest = None
            if k == "id":
                got["id"] = unquote(v)
            elif k == "title":
                got["title"] = unquote(v)
            elif k == "level":
                got["level"] = unquote(v)
            elif k == "tags":
                inner = v.strip().strip("[]")
                got["tags"] = [unquote(x) for x in inner.split(",") if x.strip()]
    return got


def section_text(body, *names):
    """取第一个以 names 前缀开头的 ## 小节正文（到下一个 ## 为止）。"""
    for name in names:
        pat = re.compile(r"^##\s*" + re.escape(name) + r"[^\n]*\n(.*?)(?=^##\s|\Z)", re.M | re.S)
        m = pat.search(body)
        if m:
            return m.group(1).strip()
    return ""


def clean_answer(s, limit=140):
    s = re.sub(r"\s+", " ", s).strip()
    s = s.replace('"', "「").replace("'", "「").replace(":", "：")
    s = s.replace("\u3000", " ")
    if len(s) > limit:
        s = s[:limit].rstrip() + "…"
    return s


def compute(rel_dir, info, body):
    cid = info["id"]
    title = info["title"] or cid
    text = (" ".join(info["tags"]) + " " + title).lower()

    vocab = set()
    for kw, v in KEY_VOCAB:
        if any(k in text for k in kw):
            vocab.add(v)
    for sub, vs in SUB_VOCAB.items():
        if sub in rel_dir:
            vocab.update(vs)
    applies = [v for v in VOCAB_ORDER if v in vocab]

    if "[本机实测" in body:
        conf = "high"
    elif info["source_kind"] == "report":
        conf = "low"
    else:
        conf = "medium"

    if "15-量化通识" in rel_dir:
        scenes = section_text(body, "典型场景", "适用范围")
        ans = clean_answer(f"什么是「{title}」？{scenes}" if scenes else f"什么是「{title}」？它适用什么场景、有哪些常见误区？")
    else:
        # 研报卡的检索锚就是标题本身；**不**加合集主题前缀（那是跨卡样板，会污染意图锚）。
        ans = clean_answer(f"「{title}」讲了什么？")

    rel = []
    for m in re.finditer(r"\[\[([A-Za-z][A-Za-z0-9\-]+)\]\]", body):
        rel.append(m.group(1))
    for m in re.finditer(r"\[知识:\s*([A-Za-z][A-Za-z0-9\-]+)", body):
        rel.append(m.group(1))
    rel = [x for x in dict.fromkeys(rel) if x != cid]

    return {"aliases": cid, "applies_to": applies, "confidence": conf,
            "answers": ans, "related": rel}


def render_field(key, val):
    if key == "aliases":
        return f"aliases: [{val}]"
    if key == "applies_to":
        return f"applies_to: [{', '.join(val)}]" if val else None
    if key == "confidence":
        return f"confidence: {val}"
    if key == "answers":
        return f'answers: "{val}"'
    if key == "related":
        return f"related: [{', '.join(val)}]" if val else None
    return None


def process_card(path, rel_dir, dry):
    if path.name.startswith(SKIP_PREFIXES):
        return ("skip", "手工精华卡（LIT-）不机械增强", False)
    raw = path.read_text(encoding="utf-8")
    fm_lines, body, nl = split_frontmatter(raw)
    if fm_lines is None:
        return ("skip", "无 frontmatter")
    info = read_kv(fm_lines)
    if not info["id"]:
        return ("skip", "无 id")
    fields = compute(rel_dir, info, body)

    kept = []
    for ln in fm_lines:
        if ln[:1] in (" ", "\t"):
            kept.append(ln)
            continue
        key = ln.partition(":")[0].strip()
        if key in MANAGED:
            continue
        kept.append(ln)

    new_lines = []
    for k in MANAGED:
        r = render_field(k, fields[k])
        if r:
            new_lines.append(r)
    out_lines = [x for x in kept if x.strip()] + new_lines
    out = "---\n" + "\n".join(out_lines) + "\n---\n" + body
    if nl == "\r\n":
        out = out.replace("\n", "\r\n")

    changed = out != raw
    if not dry and changed:
        path.write_text(out, encoding="utf-8", newline="")
    return ("done", fields, changed)


# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("知识库元数据增强")


def main():
    ap = argparse.ArgumentParser(description="知识库卡片元数据增强（幂等后处理器）")
    ap.add_argument("dirs", nargs="*", default=None, help="相对 vault 的目录（默认 15-量化通识 40-投研）")
    ap.add_argument("--vault", default=str(VAULT))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--json", dest="json_out", action="store_true")
    a = ap.parse_args()

    vault = Path(a.vault)
    dirs = a.dirs or DEFAULT_DIRS
    stats = {"cards": 0, "changed": 0, "skipped": 0}
    samples = []
    for d in dirs:
        root = vault / d
        if not root.is_dir():
            print(f"WARN: 目录不存在 {root}", file=sys.stderr)
            continue
        for p in sorted(root.rglob("*.md")):
            rel_dir = str(p.parent.relative_to(vault)).replace("\\", "/")
            status, payload, changed = process_card(p, rel_dir, a.dry_run)
            stats["cards"] += 1
            if status != "done":
                stats["skipped"] += 1
                continue
            if changed:
                stats["changed"] += 1
            if len(samples) < 5 and (rel_dir.startswith("40-投研") or len(samples) < 2):
                samples.append({"rel": str(p.relative_to(vault)).replace("\\", "/"),
                                "fields": {k: (v if k != "answers" else v[:60]) for k, v in payload.items()}})

    if a.json_out:
        print(json.dumps({"schema": 1, "ok": True, "dry_run": a.dry_run,
                          "dirs": dirs, **stats, "samples": samples}, ensure_ascii=False, indent=2))
    else:
        print(f"知识库元数据增强{'（dry-run）' if a.dry_run else ''}"
              f"｜目录 {', '.join(dirs)}")
        print(f"  扫描 {stats['cards']} 张｜{'将改' if a.dry_run else '已改'} {stats['changed']} 张"
              f"｜跳过 {stats['skipped']} 张")
        for s in samples:
            f = s["fields"]
            print(f"  · {s['rel']}")
            print(f"      aliases={f['aliases']} applies_to={f['applies_to']} confidence={f['confidence']}")
            print(f"      answers={f['answers']} related={f['related']}")
    return 0


if __name__ == "__main__":
    sys.exit(_LOG.run(main))
