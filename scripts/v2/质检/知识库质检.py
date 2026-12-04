# -*- coding: utf-8 -*-
r"""
知识库域质检（E:\投资知识库，2026-10-06 新增 —— 门禁第 16 域）
==============================================================
与 A 股 T 系列 / 加密 C 系列 / 公告 A 系列**并列成域**（已挂 `门禁.py`）。契约同源：

    --json -> {"schema":1,"ok":..,"command":"知识库质检",
               "data":{"verdict":"PASS|WARN|FAIL","checks":[..],"failed":N,"warned":N,"notes":[..]}}
    FAIL -> 退出码 1（可作门禁）；WARN -> 退出码 0 但列出

**为什么单列一域**：设计正本（工作区\投资知识库_20261006\设计方案_20261006.md）§7(d)
把"入库门禁"写成知识库**唯一的自动化防线**，而 §9 明确的风险是 **Agent 自判自卷**
（自己出题自己判卷）—— 所以这条门禁必须由 vault 之外的脚本判，且**必须能红**。

**卡片域三分口径（2026-10-06 lead 裁决，本域的核心判据）**：
vault 里每个 `.md` 必须落在且只落在一类 —— **① 纳入检索**（有 frontmatter，`kb_index` 非 false）
/ **② 显式排除**（`kb_index: false`，如 `90-日志\` 的建议台账：运行记录不是知识卡）
/ **③ 解析失败**（首行不是 `---` 等）。
③ **必须 = 0** —— 因为 kb.rs 对解析失败的文件**只打一行 stderr WARN 就丢**：
kb search/stats 里"等于不存在"，而人以为文件在库里（本项目反复踩的"静默丢数据"坑）。
② 不许靠"解析失败"来实现排除 —— 那还是静默；必须**认字段、显式排除、并报数**。

判据（全离线、秒级；只读 vault，本脚本**不写任何文件**、不打网络）：

    K1 vault 可读          E:\投资知识库（--vault 或 ADATA_KB_VAULT 可覆盖）存在且可列举
    K2 卡片三分            vault 下所有 .md（排除 _ 前缀 / .git / .meta / .obsidian / _模板 ——
                           **与 kb.rs::walk 同口径**）必须能解析；**解析失败数 = 0**（能红）；
                           同时报出 纳入 N / 显式排除 M
    K3 来源完整性          ①纳入检索 的卡片 `source.ref` 为空者必须 = 0（§7(a)：无来源不许入库）
                           —— 本条是**能红**的判据：造一张缺 source.ref 的卡即 FAIL
    K4 decide 签字状态     统计 decide 已签字/未签字（DEC-4：未签字只有引用权，**不算失败**）；
                           未签字却标 status=active ⇒ WARN（那是"假装生效"）
    K5 两侧口径一致        `md_tools kb stats --json` 可解析（envelope schema=1、ok=true）且
                           **纳入 / 排除 / 解析失败 三项**与 Python 侧独立扫描逐项相等
                           （CLI 侧暂未提供的项记"未提供"、不判红 —— 口径一旦上线就逐项比）
    K6 保质期              review_by 早于今天：**decide 卡过期 ⇒ WARN**；**inform 卡过期只报数**
                           （§7(b) 的"降权 + 显式标注"是检索侧义务，不是入库缺陷）
    K7 id 唯一性           生效 id（frontmatter id，缺省回落文件名 stem，与 kb.rs 同）全库唯一
                           ⇒ 重复即 FAIL（契约 §3.4；与 DuckLake 无 PK 同一课：唯一性只在上层）
    K8 取代链             **悬挂引用 = 0（FAIL 级）**；不对称 ⇒ WARN、自指 ⇒ FAIL
                           （指针写错一个字符的后果不是报错，是**静默回到旧结论**）
    K9 检索冒烟           拿**真卡的正文串**去 find/search 查它自己，必须捞回且不超预算
                           （K5 验「计数一致」，本条验「检索真的能用」—— 计数对而检索死是可能的）
    K10 惰性知识计数      从未被任何建议引用过的卡数 ⇒ **WARN 不 FAIL**
                           （有闲置卡不是缺陷，它衡量「这库有没有被用起来」；但必须报出来）
    K11 标的卡不抄数据    50-标的/ 下命中金额/财务比率即 **FAIL**（F3 的「只写指针」约定）
                           目录为空 ⇒ SKIP（F3 未完成，不是通过）
    K12 过期标记可见      命中过期卡时输出必须含保质期标记 ⇒ 缺标记即 **FAIL**
                           （M3 的机械判据：该保证此前**没有自动判据**盯着，长期「以为实现了」）
    K13 卡片禁止裸网络链接  任何卡片正文含 `http(s)://` 即 **FAIL**（`95-网页存档\` 索引豁免）；
                           外部内容须抓到 `95-网页存档\` 并改链本地，抓取不可达则只写「来源名 + 不可达」
    K14 未加工原文摘录      正文含**报告样板/抽取噪声**（`[Table_` / `免责声明` / `请务必阅读` /
      （反截断/反样板）      `执业证号` / `投资评级标准` / `本报告仅供` / `资料来源：`）⇒
                           非 `RP-` 卡 **FAIL**（应提炼，不该有样板）；遗留 `RP-` 截断指针卡 **WARN**
                           （R9 存量待重做 backlog；**已被取代者不计**，故随重做递减）。来源：入库规范 R2。

用法：
    python 知识库质检.py                  # 人读（结论 + 逐条判据）
    python 知识库质检.py --json           # 机器接口（envelope schema=1 走 stdout）
    python 知识库质检.py --vault DIR      # 换 vault（隔离测试；也可用 ADATA_KB_VAULT）
退出码：0 全过（含 WARN）/ 1 有硬失败 / 2 bad_args
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

V2 = Path(__file__).resolve().parent.parent            # scripts\v2
sys.path.insert(0, str(V2))

from _cli import guard_argv                            # noqa: E402

ROOT = Path(r"E:\A-data")
EXE = ROOT / "scripts" / "md_tools" / "target" / "release" / "md_tools.exe"
DEFAULT_VAULT = Path(r"E:\投资知识库")
VAULT_ENV = "ADATA_KB_VAULT"
CMD = "知识库质检"
_KNOWN_FLAGS = ("--json", "--help", "--vault")

#: kb.rs::walk 的**目录**排除集。⚠️ 必须与 Rust 侧同口径，否则 K5 会把
#: "CLI 有意不看的目录"判成不一致（那是假红）。`90-日志\` **不在此列**：按 2026-10-06 lead 裁决，
#: 台账 .md 要被 walk 看到、靠 `kb_index: false` **显式排除**（不许静默跳过）。
EXCL_DIRS = {".git", ".meta", ".obsidian", "_模板"}

#: kb.rs::cmd_stats 的 payload 字段名与语义（**已读源码钉死**，2026-10-06 12:0x；不是猜的）：
#:   n_cards        = **纳入检索**张数（kb_index 非 false）—— 与磁盘"纳入"同规则
#:   n_cards_total  = **全部可解析**张数（= n_indexed + n_excluded）
#:   n_indexed      = 纳入检索（与 n_cards 同值，冗余暴露）
#:   n_excluded     = 显式排除（kb_index: false）
#:   n_parse_failed = 解析失败（**必须 = 0**，否则 = 静默丢卡）+ parse_warnings[]
#:   no_source / level.decide / by_dir = **只数纳入检索**（排除项另立字段，避免 N ≠ inform+decide 自相矛盾）
#: ⇒ K5 逐项对账时**同项比同项**：纳入↔n_cards、可解析合计↔n_cards_total、排除↔n_excluded、
#:   解析失败↔n_parse_failed（且恒 0）。量纲不同（147 vs 149）不是"不一致"，是比错了项。


def out(s: str) -> None:
    """诊断走 stderr；envelope 走 stdout（与加密/公告质检同约定）。"""
    print(s, file=sys.stderr, flush=True)


class Report:
    def __init__(self) -> None:
        self.checks: list[dict] = []

    def add(self, cid: str, name: str, status: str, detail: str = "") -> None:
        self.checks.append({"id": cid, "name": name, "status": status, "detail": detail})
        mark = {"PASS": "✓", "WARN": "⚠", "FAIL": "✗", "SKIP": "·"}.get(status, "?")
        out(f"  {mark} {cid} {name}" + (f" —— {detail}" if detail else ""))

    @property
    def failed(self) -> int:
        return sum(1 for c in self.checks if c["status"] == "FAIL")

    @property
    def warned(self) -> int:
        return sum(1 for c in self.checks if c["status"] == "WARN")

    @property
    def verdict(self) -> str:
        if self.failed:
            return "FAIL"
        return "WARN" if self.warned else "PASS"


# ---------------------------------------------------------------- 卡片扫描（与 kb.rs 同口径）
def strip_quotes(s: str) -> str:
    t = s.strip()
    if len(t) >= 2 and t[0] == t[-1] and t[0] in "'\"":
        return t[1:-1]
    return t


def parse_frontmatter(text: str):
    """窄子集 YAML（与 kb.rs::parse_card 同规则）：key: value / 一层嵌套 / key: | 块。

    返回 (kv, err)；err 非空 = 该文件不可解析（K2 判红）。
    口径刻意与 Rust 侧对齐 —— 否则 K5 的两侧计数会对不上，且"哪边对"说不清。
    """
    raw = text.replace("\r\n", "\n")
    lines = raw.split("\n")
    if not lines or lines[0].strip() != "---":
        return {}, "缺 frontmatter（首行必须是 ---）"
    kv: dict = {}
    nest = None
    in_block = None
    block: list = []
    closed = False
    for ln in lines[1:]:
        t = ln.rstrip()
        if t.strip() == "---":
            closed = True
            break
        if in_block is not None:
            if t.startswith("  ") or t.startswith("\t"):
                block.append(t.strip())
                continue
            kv[in_block] = "\n".join(block).strip()
            in_block, block = None, []
        if not t.strip() or t.strip().startswith("#"):
            continue
        if ":" not in t:
            continue
        k, v = t.split(":", 1)
        indented = t.startswith("  ") or t.startswith("\t")
        k, v = k.strip(), v.strip()
        if not v:
            nest = k                                     # 无值行 = 嵌套父键（source: / rule:）
            continue
        if v in ("|", ">"):
            in_block = k
            continue
        key = f"{nest}.{k}" if (nest and indented) else k
        if not indented:
            nest = None
        kv[key] = v
    if in_block is not None:
        kv[in_block] = "\n".join(block).strip()
    if not closed:
        return kv, "frontmatter 未闭合（缺收尾 ---）"
    return kv, None


def walk_cards(root: Path) -> list:
    files: list = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in EXCL_DIRS)
        for fn in sorted(filenames):
            if fn.lower().endswith(".md") and not fn.startswith("_"):
                files.append(Path(dirpath) / fn)
    return sorted(files)


def load_cards(root: Path):
    """-> (indexed, excluded, parse_errors, read_errors)。

    · indexed  = 纳入检索（`kb_index` 非 false）的卡片
    · excluded = `kb_index: false` 的**显式排除**文件（如建议台账；不是知识卡，但也不许静默丢）
    · parse_errors = 解析失败（kb.rs 会只打一行 stderr WARN 就丢 ⇒ 必须为 0）
    """
    indexed, excluded, parse_errors, read_errors = [], [], [], []
    for f in walk_cards(root):
        rel = f.relative_to(root).as_posix()
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            read_errors.append((rel, str(e)[:80]))
            continue
        kv, err = parse_frontmatter(text)
        if err:
            # ③ 解析失败 = **第三类**：既不算"纳入"也不算"显式排除"（kb.rs 同样不计入卡片集）
            #    否则它会被同时算进两个分母，K5 的两侧等式与 K3 的"无来源"都会算错。
            parse_errors.append((rel, err))
            continue
        cid = strip_quotes(kv.get("id", "")) or f.stem
        card = {
            "rel": rel,
            "stem": f.stem,
            "id": cid,
            "title": strip_quotes(kv.get("title", "")) or cid,
            "level": strip_quotes(kv.get("level", "")) or "inform",
            "status": strip_quotes(kv.get("status", "")),
            "source_kind": strip_quotes(kv.get("source.kind", "")),
            "source_ref": strip_quotes(kv.get("source.ref", "")),
            "owner": strip_quotes(kv.get("owner", "")),
            "signed_at": strip_quotes(kv.get("signed_at", "")),
            "review_by": strip_quotes(kv.get("review_by", "")),
            # 取代链（G）：与 kb.rs 同口径取字段。
            "supersedes": strip_quotes(kv.get("supersedes", "")),
            "superseded_by": strip_quotes(kv.get("superseded_by", "")),
            "valid_from": strip_quotes(kv.get("valid_from", "")),
            "valid_to": strip_quotes(kv.get("valid_to", "")),
            "kb_index": strip_quotes(kv.get("kb_index", "")).strip().lower() != "false",
            "fm_ok": err is None,
        }
        (indexed if card["kb_index"] else excluded).append(card)
    return indexed, excluded, parse_errors, read_errors


def signed(c: dict) -> bool:
    """与 kb.rs::Card::is_signed 同口径：level=decide 且 owner/signed_at 都非空。"""
    return c["level"] == "decide" and bool(c["owner"].strip()) and bool(c["signed_at"].strip())


def _brief(items: list, n: int = 6) -> str:
    head = "、".join(items[:n])
    return head + (f" 等 {len(items)} 项" if len(items) > n else "")


# ---------------------------------------------------------------- K1~K7
def k1_vault(root: Path, rep: Report) -> bool:
    if not root.exists():
        rep.add("K1", "vault 可读", "FAIL",
                f"{root} 不存在 —— 知识层未落盘，或 ADATA_KB_VAULT / --vault 指错")
        return False
    if not root.is_dir():
        rep.add("K1", "vault 可读", "FAIL", f"{root} 不是目录")
        return False
    try:
        next(root.iterdir(), None)
    except OSError as e:
        rep.add("K1", "vault 可读", "FAIL", f"{root} 不可列举：{e}")
        return False
    rep.add("K1", "vault 可读", "PASS", str(root))
    return True


def k2_three_way(indexed: list, excluded: list, parse_errors: list, read_errors: list,
                 rep: Report) -> None:
    if read_errors:
        rep.add("K2", "卡片三分（纳入/排除/解析失败）", "FAIL",
                f"{len(read_errors)} 个文件读失败：" + _brief([r for r, _ in read_errors]))
        return
    if not indexed and not excluded:
        rep.add("K2", "卡片三分（纳入/排除/解析失败）", "FAIL",
                "vault 里一张卡片都没有（骨架未落盘，或排除口径把卡片全滤掉了）")
        return
    if not indexed:
        rep.add("K2", "卡片三分（纳入/排除/解析失败）", "FAIL",
                f"**纳入检索 0 张**（全部 {len(excluded)} 张都被 kb_index:false 排除了）—— "
                "库里没有任何可检索知识，检索面是空的")
        return
    if parse_errors:
        rep.add("K2", "卡片三分（纳入/排除/解析失败）", "FAIL",
                f"**解析失败 {len(parse_errors)} 张**（kb.rs 只打一行 stderr WARN 即丢 ⇒ "
                f"kb search/stats 里等于不存在，而文件确实在 vault 里）："
                + _brief([f"{rel}（{err}）" for rel, err in parse_errors]))
        return
    rep.add("K2", "卡片三分（纳入/排除/解析失败）", "PASS",
            f"纳入检索 {len(indexed)} 张｜显式排除（kb_index:false）{len(excluded)} 张｜"
            f"解析失败 0 张"
            + ("；排除项：" + _brief([c["rel"] for c in excluded], 3) if excluded else ""))


def k3_source(indexed: list, rep: Report) -> None:
    """§7(a) 防腐烂机制 a：无来源不许入库 —— 本域**能红**的那条判据（只判纳入检索的卡片）。"""
    no_ref = [c["id"] for c in indexed if not c["source_ref"].strip()]
    no_kind = [c["id"] for c in indexed if c["source_ref"].strip() and not c["source_kind"].strip()]
    if no_ref:
        rep.add("K3", "来源完整性（source.ref 必填）", "FAIL",
                f"{len(no_ref)} 张纳入检索的卡片缺 source.ref（设计正本 §7(a)：无来源不许入库）—— "
                + _brief(no_ref))
        return
    if no_kind:
        rep.add("K3", "来源完整性（source.ref 必填）", "WARN",
                f"source.ref 齐备，但 {len(no_kind)} 张缺 source.kind（来源类型不明）：" + _brief(no_kind))
        return
    rep.add("K3", "来源完整性（source.ref 必填）", "PASS",
            f"{len(indexed)} 张纳入检索的卡片 source.kind + source.ref 齐备，无来源卡片 0 张")


def k4_decide(indexed: list, rep: Report) -> None:
    dec = [c for c in indexed if c["level"] == "decide"]
    sg = [c for c in dec if signed(c)]
    unsigned = [c for c in dec if not signed(c)]
    pretend = [c["id"] for c in unsigned if c["status"] == "active"]
    detail = (f"decide {len(dec)} 张｜已签字 {len(sg)}｜未签字 {len(unsigned)}"
              f"（DEC-4：未签字只有引用权，不构成约束）")
    if unsigned:
        detail += "；未签字：" + _brief([c["id"] for c in unsigned])
    if pretend:
        rep.add("K4", "decide 签字状态", "WARN",
                detail + f"｜⚠️ 未签字却标 status=active：{_brief(pretend)}（假装生效）")
    else:
        rep.add("K4", "decide 签字状态", "PASS", detail)


def k5_cli(root: Path, indexed: list, excluded: list, parse_errors: list, rep: Report) -> None:
    # 与 kb.rs::cmd_stats **同一口径**（读源码钉死，见上方注释）：分级/来源**只数纳入检索**。
    all_cards = indexed + excluded
    n_decide = sum(1 for c in indexed if c["level"] == "decide")
    n_no_source = sum(1 for c in indexed if not c["source_ref"].strip())
    if not EXE.exists():
        rep.add("K5", "两侧口径一致（kb stats --json）", "WARN",
                f"release 二进制不存在：{EXE}（本条未验；制品新鲜度域另有专责）")
        return
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", VAULT_ENV: str(root)}
    try:
        p = subprocess.run([str(EXE), "kb", "stats", "--json"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=120, env=env)
    except Exception as e:
        rep.add("K5", "两侧口径一致（kb stats --json）", "FAIL",
                f"调用 md_tools kb stats --json 失败：{str(e)[:160]}")
        return
    line = ""
    for ln in (p.stdout or "").splitlines():
        if ln.strip().startswith("{"):
            line = ln.strip()                                 # envelope 在最后一行
    if p.returncode != 0 or not line:
        rep.add("K5", "两侧口径一致（kb stats --json）", "FAIL",
                f"rc={p.returncode}，stdout 无可用 envelope：{(p.stdout or p.stderr or '')[:160]}")
        return
    try:
        env_j = json.loads(line)
    except Exception as e:
        rep.add("K5", "两侧口径一致（kb stats --json）", "FAIL",
                f"envelope 不是合法 JSON：{str(e)[:80]}；原文 {line[:120]}")
        return
    data = env_j.get("data") or {}
    if env_j.get("schema") != 1 or env_j.get("ok") is not True:
        rep.add("K5", "两侧口径一致（kb stats --json）", "FAIL",
                "envelope 违反契约（须 schema=1 / ok=true）："
                + json.dumps(env_j, ensure_ascii=False)[:160])
        return
    # 六项逐项相等（2026-10-06 lead 定案：三分数必须都报，K 必须可见）
    pairs = [
        ("n_cards（纳入检索）", data.get("n_cards"), len(indexed)),
        ("n_indexed（纳入检索）", data.get("n_indexed"), len(indexed)),
        ("n_cards_total（全部可解析）", data.get("n_cards_total"), len(all_cards)),
        ("n_excluded（显式排除）", data.get("n_excluded"), len(excluded)),
        ("n_parse_failed（解析失败）", data.get("n_parse_failed"), len(parse_errors)),
        ("no_source（纳入检索）", data.get("no_source"), n_no_source),
        ("level.decide（纳入检索）", (data.get("level") or {}).get("decide"), n_decide),
    ]
    missing = [k for k, a, _ in pairs if not isinstance(a, int)]
    if missing:
        rep.add("K5", "两侧口径一致（kb stats --json）", "WARN",
                "kb stats 未上报 " + "、".join(missing) + " —— 三分数（纳入/排除/解析失败）"
                "未齐备 ⇒ **无法断言「静默丢卡」已消除**（字段名以 kb.rs::cmd_stats 为准）")
        return
    mism = [f"{k}: CLI={a} vs 磁盘={b}" for k, a, b in pairs if a != b]
    if data.get("exists") is not True:
        mism.append(f"CLI 侧的 exists={data.get('exists')!r}")
    if mism:
        rep.add("K5", "两侧口径一致（kb stats --json）", "FAIL",
                "CLI 与磁盘口径不一致（" + "；".join(mism) + "）")
        return
    # 解析失败 = 0 是本域最本质的断言（防静默丢卡）：两侧都必须是 0
    if len(parse_errors) or data.get("n_parse_failed") != 0:
        rep.add("K5", "两侧口径一致（kb stats --json）", "FAIL",
                f"解析失败数不为 0（CLI={data.get('n_parse_failed')} / 磁盘={len(parse_errors)}）"
                "—— kb.rs 会静默丢弃它们")
        return
    rep.add("K5", "两侧口径一致（kb stats --json）", "PASS",
            f"envelope schema=1/ok=true；**纳入 {len(indexed)}（n_cards）｜显式排除 {len(excluded)}｜"
            f"解析失败 0**；全部可解析 {len(all_cards)}（n_cards_total）；"
            f"no_source={n_no_source}、level.decide={n_decide} —— 7 项逐项相等")


def _parse_date(s: str):
    t = s.strip().strip("'\"")
    if len(t) < 10:
        return None
    try:
        return date(int(t[0:4]), int(t[5:7]), int(t[8:10]))
    except ValueError:
        return None


def k6_expiry(indexed: list, rep: Report) -> None:
    """§7(b) 保质期。口径（2026-10-06 定）：

      · **decide 卡过期 ⇒ WARN** —— 纪律规则过了复核期还在生效，必须人来看一眼；
      · **inform 卡过期 ⇒ 只报数** —— §7(b) 要求的"降权 + 显式标注"是**检索侧/引用侧**义务
        （见 investment-desk 技能），不是入库缺陷；且 kb-ingest 按「发布日 + 1 年」设 review_by，
        历史研报卡**必然**常年过期 ⇒ 一律 WARN 就是每跑必红的常驻噪音，
        会训练人忽略告警（本仓已知陷阱同款教训）。
    """
    today = date.today()
    expired_decide, expired_inform, missing = [], [], []
    for c in indexed:
        d = _parse_date(c["review_by"])
        if d is None:
            missing.append(c["id"])
        elif d < today:
            (expired_decide if c["level"] == "decide" else expired_inform).append((c["id"], c["review_by"]))
    if expired_decide:
        rep.add("K6", "保质期（review_by）", "WARN",
                f"{len(expired_decide)} 张 **decide 卡已过期未复核**（过了复核期还在生效，请复核或降级）："
                + _brief([f"{i}（{d}）" for i, d in expired_decide]))
        return
    detail = f"decide 卡无过期（今天 {today.isoformat()}）"
    if expired_inform:
        detail += (f"；inform 卡 {len(expired_inform)} 张已过期 —— 不计 WARN，但"
                   f"**引用时必须标「已过期未复核」**（§7(b) 检索侧义务）："
                   + _brief([i for i, _ in expired_inform], 4))
    if missing:
        detail += f"；{len(missing)} 张未写 review_by：" + _brief(missing, 4)
    rep.add("K6", "保质期（review_by）", "PASS", detail)


def k7_unique_id(indexed: list, rep: Report) -> None:
    seen: dict = {}
    for c in indexed:
        seen.setdefault(c["id"], []).append(c["rel"])
    dup = {k: v for k, v in seen.items() if len(v) > 1}
    prefix_bad = [f"{c['rel']}（id={c['id']}）" for c in indexed
                  if c["id"] != c["stem"] and not c["stem"].startswith(c["id"])]
    if dup:
        rep.add("K7", "id 唯一性", "FAIL",
                "生效 id 重复（契约定：id 全局唯一 = 文件名前缀）："
                + _brief([f"{k} ← " + "、".join(v) for k, v in dup.items()]))
        return
    if prefix_bad:
        rep.add("K7", "id 唯一性", "WARN",
                f"{len(prefix_bad)} 张卡片 id 不是文件名前缀（索引会指错）：" + _brief(prefix_bad))
        return
    rep.add("K7", "id 唯一性", "PASS",
            f"{len(indexed)} 张纳入检索的卡片生效 id 全库唯一且与文件名前缀一致")



def _id_list(v: str) -> list:
    """与 kb.rs::parse_id_list 同口径：逗号/空白分隔，容忍方括号与引号。"""
    out = []
    for part in v.replace(",", " ").split():
        part = part.strip().strip("'").strip('"').strip("[").strip("]")
        if part:
            out.append(part)
    return out


def k8_supersession(cards: list, rep: Report) -> None:
    """取代链（G，2026-10-06）：**悬挂引用必须为 0**（与 kb.rs::audit_supersession 同口径）。

    为什么它是硬判据：取代链靠**人工登记的指针**（不做相似度自动取代 —— 外部证据：
    余弦区分「矛盾/同义改写」的 AUROC 仅 0.59 ≈ 随机）。指针写错一个字符，后果不是报错而是
    **静默回到旧结论** —— 被取代的卡没被滤掉、检索照样把它端出来，而你以为旧结论已下线。
    """
    ids = {c["id"] for c in cards}
    by_id = {c["id"]: c for c in cards}
    dangling, asymmetric, selfref = [], [], []
    n_sup, n_refs = 0, 0
    for c in cards:
        if c["superseded_by"].strip():
            n_sup += 1
        for t in _id_list(c["supersedes"]):
            n_refs += 1
            if t == c["id"]:
                selfref.append(c["id"] + " 取代了自己")
                continue
            if t not in ids:
                dangling.append(c["id"] + " -> " + t)
                continue
            back = by_id[t]["superseded_by"].strip()
            if back != c["id"]:
                asymmetric.append(c["id"] + " 说取代 " + t + "，但 " + t + " 的 superseded_by = " + (back or "(空)"))
        s = c["superseded_by"].strip()
        if s and s not in ids:
            dangling.append(c["id"] + " -> " + s)
    head = "已被取代 %d 张｜取代指针 %d 条" % (n_sup, n_refs)
    if dangling:
        rep.add("K8", "取代链（悬挂引用 = 0）", "FAIL",
                head + "；**悬挂 %d 条**（指向库里不存在的 id ⇒ 取代静默失效）：" % len(dangling)
                + _brief(dangling))
        return
    if selfref:
        rep.add("K8", "取代链（悬挂引用 = 0）", "FAIL", head + "；**自指**：" + _brief(selfref))
        return
    if asymmetric:
        rep.add("K8", "取代链（悬挂引用 = 0）", "WARN",
                head + "；不对称 %d 条（只登记了一个方向）：" % len(asymmetric) + _brief(asymmetric))
        return
    rep.add("K8", "取代链（悬挂引用 = 0）", "PASS",
            head + "；无悬挂、无自指、无不对称（被取代的卡不进检索面，但仍计入纳入检索张数）")


def k9_search_smoke(root: Path, indexed: list, rep: Report) -> None:
    """F1（2026-10-06）：**检索冒烟** —— 拿库里真实存在的卡去检索，必须能捞回来。

    为什么它跟 K5 不重复：K5 验「CLI 与磁盘计数一致」（统计学一致），本条验「检索**真的能用**」
    —— 二进制缺依赖 / 索引构建失败 / 元数据读不出来时，计数可能照样对，而检索已经死了。

    ⚠️ **查询词取自卡的正文，不是标题**：kb find 是**逐行字面匹配 + 空格分词 AND**，
    而标题（frontmatter 的 title）**不保证在正文里逐字出现** —— 第一版拿 INDEX-000 的标题
    「投资知识库 · 总入口」去 find，捞不回它自己就被判红；那是**检查项前提错**，不是检索失效。
    改成「从正文里取一段不含空格的串去查它自己」后，判据才真的在测检索。
    """
    if not EXE.exists():
        rep.add("K9", "检索冒烟（find/search 能捞出真卡）", "WARN",
                "release 二进制不存在 ⇒ 本条未验（制品新鲜度域另有专责）")
        return
    if not indexed:
        rep.add("K9", "检索冒烟（find/search 能捞出真卡）", "SKIP",
                "库里没有纳入检索的卡 ⇒ 无可冒烟（不是通过）")
        return

    # 取证：找一张**正文里有可查询串**的卡。
    pick = None
    needle = ""
    for c in indexed:
        fp = root / c["rel"]
        try:
            raw = fp.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        raw = raw.replace("\r\n", "\n")
        body = raw.split("\n")
        # 跳过 frontmatter，只看正文。
        if body and body[0].strip() == "---":
            try:
                body = body[body.index("---", 1) + 1:]
            except ValueError:
                pass
        for ln in body:
            t = ln.strip().lstrip("#").strip()
            # 取一段**纯中日韩**的连续串，>=10 字。
            # ⚠️ 为什么必须限定 CJK：第一版只要求「不含空格且 >=10 字」，结果抓到了
            # markdown 表格分隔线 |:--|:--|:-- —— 拿它当查询词测的是「表格语法能不能被 grep 到」，
            # 不是在测检索。语料的真实内容就是中文散文，查询词也该是。
            tok = ""
            for ch in t:
                if not ("\u4e00" <= ch <= "\u9fff"):
                    if len(tok) >= 10:
                        break
                    tok = ""
                    continue
                tok += ch
                if len(tok) >= 10:
                    break
            if len(tok) >= 10:
                pick = c
                needle = tok
                break
        if pick is not None:
            break
    if pick is None:
        rep.add("K9", "检索冒烟（find/search 能捞出真卡）", "SKIP",
                "找不到一张正文里含 >=10 字连续串的卡 ⇒ 无可冒烟（不是通过）")
        return

    # ⚠️ **人读输出在 stderr**（CLI接口规范 §21：--json 走 stdout、人读日志恒走 stderr）。
    # 第一版只读 stdout ⇒ 明明捞到了也判「没捞回」，差点报成一个不存在的缺陷。
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", VAULT_ENV: str(root)}
    probes = [
        ("find", [str(EXE), "kb", "find", needle]),
        ("search", [str(EXE), "kb", "search", needle, "--limit", "5"]),
    ]
    timings = {}
    cid = pick["id"]
    for sub, argv in probes:
        t0 = time.time()
        try:
            p = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=60, env=env)
        except Exception as e:
            rep.add("K9", "检索冒烟（find/search 能捞出真卡）", "FAIL",
                    f"kb {sub} 调用失败：{str(e)[:160]}")
            return
        ms = (time.time() - t0) * 1000
        err = (p.stderr or p.stdout or "")[:140]
        if p.returncode != 0:
            rep.add("K9", "检索冒烟（find/search 能捞出真卡）", "FAIL",
                    f"kb {sub} 查「{needle}」rc={p.returncode}：{err}")
            return
        if cid not in ((p.stdout or "") + (p.stderr or "")):
            rep.add("K9", "检索冒烟（find/search 能捞出真卡）", "FAIL",
                    f"kb {sub} 查「{needle}」**没捞回它自己**（{cid}）—— 检索面已失效")
            return
        timings[sub] = ms
    slow = [f"{k} {v:.0f}ms" for k, v in timings.items() if v > 3000]
    if slow:
        rep.add("K9", "检索冒烟（find/search 能捞出真卡）", "WARN",
                "能捞回但**超预算**：" + "、".join(slow) + " > 3000ms")
        return
    rep.add("K9", "检索冒烟（find/search 能捞出真卡）", "PASS",
            f"拿真卡正文串「{needle}」查自己（{cid}）：find {timings['find']:.0f}ms / "
            f"search {timings['search']:.0f}ms，{len(indexed)} 张里都捞回")


def k10_lazy_knowledge(root: Path, indexed: list, rep: Report) -> None:
    """F1（2026-10-06）：**惰性知识计数** —— 从未被任何建议引用过的卡有多少张。

    口径（写死，改口径要两边同改）：读 `90-日志/建议/*.json` 的全部文本，
    卡的 id 一次都没出现过 ⇒ 这张卡**从未参与过任何一次决策**。

    ⚠️ **判 WARN 不判 FAIL**：库里有没被用过的卡**不是缺陷**（新入库的、备用纪律卡都算），
    它衡量的是「**这库有没有被用起来**」。但必须**报出来** —— 一个 148 张卡的库，
    如果 148 张都没被引用过，那它现在还是个摆设，使用者有权知道。
    """
    if not indexed:
        rep.add("K10", "惰性知识计数（从未被引用过的卡）", "SKIP", "库空，无从统计")
        return
    log_dir = root / "90-日志" / "建议"
    blob = ""
    n_log = 0
    if log_dir.is_dir():
        for f in sorted(log_dir.glob("*.json")):
            n_log += 1
            try:
                blob += f.read_text(encoding="utf-8", errors="replace")
            except Exception:
                pass
    lazy = [c["id"] for c in indexed if c["id"] and c["id"] not in blob]
    n, tot = len(lazy), len(indexed)
    if n_log == 0:
        rep.add("K10", "惰性知识计数（从未被引用过的卡）", "WARN",
                f"**建议台账还没有任何记录** ⇒ {tot} 张卡**全部**从未参与过决策（库还没被用起来）；"
                f"这不是缺陷，是「还没开始用」—— 跑一次 kb advise 就会开始积累")
        return
    ratio = n / tot * 100 if tot else 0.0
    if n == 0:
        rep.add("K10", "惰性知识计数（从未被引用过的卡）", "PASS",
                f"{tot} 张卡全部被至少一条建议引用过（台账 {n_log} 条）")
        return
    if ratio >= 50.0:
        rep.add("K10", "惰性知识计数（从未被引用过的卡）", "WARN",
                f"{n}/{tot} 张（{ratio:.0f}%）**从未被任何建议引用过**（台账 {n_log} 条）；"
                f"最大的几张或多是备用/新入库卡 —— 若不是，说明检索没把它们捞出来：" + _brief(lazy))
        return
    rep.add("K10", "惰性知识计数（从未被引用过的卡）", "PASS",
            f"{tot - n}/{tot} 张被引用过；闲置 {n} 张（{ratio:.0f}%，台账 {n_log} 条）：" + _brief(lazy))

def k11_symbol_card_no_copied_data(root: Path, indexed: list, rep: Report) -> None:
    """F3（2026-10-06）：**标的卡不许把可查数据抄进正文**。

    为什么它是硬判据：标的卡一旦把价格/市值/财务数字抄进正文，**源一改库就错**，
    而且错得静默 —— 卡片看起来还是一张"有数据"的卡。正解是**只写指针**：
    写清"查哪张表、哪条命令"，数字现算。

    口径（写死）：只扫 50-标的/ 下的卡；命中两类模式即判红并**列出原文**：
      ① 金额：数字 + 元/万元/亿元/亿（含千分位与小数）
      ② 财务比率：市盈率/市净率/ROE/毛利率/净利率/营收/净利润 后紧跟数字

    目录为空 ⇒ **SKIP**（F3 未完成），不是通过。
    """
    sub = "50-标的"
    cards = [c for c in indexed if str(c.get("rel", "")).replace("\\", "/").startswith(sub + "/")]
    if not cards:
        rep.add("K11", "标的卡不许抄可查数据（只写指针）", "SKIP",
                f"{sub}/ 下还没有卡 ⇒ F3 未完成（这条保证没被检验过，不是通过）")
        return
    money = re.compile(r"\d[\d,]*(?:\.\d+)?\s*(?:亿元|万元|元|亿)")
    ratio = re.compile(r"(?:市盈率|市净率|ROE|毛利率|净利率|营收|净利润)\s*[:：]?\s*[\d.]+")
    bad = []
    for c in cards:
        try:
            raw = (root / c["rel"]).read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        # 只看正文（frontmatter 的 ref 里可能有路径数字，不算抄数据）。
        lines = raw.replace("\r\n", "\n").split("\n")
        if lines and lines[0].strip() == "---":
            try:
                lines = lines[lines.index("---", 1) + 1:]
            except ValueError:
                pass
        for ln in lines:
            for m in money.finditer(ln):
                bad.append(f"{c['id']}：{ln.strip()[:60]}")
                break
            else:
                for m in ratio.finditer(ln):
                    bad.append(f"{c['id']}：{ln.strip()[:60]}")
                    break
    if bad:
        rep.add("K11", "标的卡不许抄可查数据（只写指针）", "FAIL",
                f"{len(cards)} 张标的卡里有 **{len(bad)} 行抄了可查数据**（源一改库就错）："
                + _brief(bad))
        return
    rep.add("K11", "标的卡不许抄可查数据（只写指针）", "PASS",
            f"{len(cards)} 张标的卡正文无可查金额/财务比率（只写指针）")

def k12_expiry_marker_visible(root: Path, indexed: list, rep: Report) -> None:
    """M3（2026-10-06 落地为自动判据）：**命中过期卡时，输出必须有可见的过期标记**。

    为什么单独一条：M3 在计划里是成功判据，但**从来没有自动判据**盯着它 ——
    实测（`git log -S` 查证）它写的字面标记 `[已过期未复核]` **从未在 CLI 里实现过**，
    而实质要求已由 `⏳ ⚠ 已过保质期 N 天` 覆盖（比静态标签多给了"过期多久"）。
    ⇒ 措辞已正式修订（见开发计划 M3），本条把它**钉成机械判据**，防止以后再"以为实现了"。

    做法：从库里挑一张**确实已过期**的卡，用它的标题词去 `kb search`，
    断言输出里出现保质期标记。库里没有过期卡 ⇒ SKIP（不是通过）。
    """
    import datetime as _dt

    if not EXE.exists():
        rep.add("K12", "过期标记可见（命中过期卡必须标出来）", "WARN",
                "release 二进制不存在 ⇒ 本条未验")
        return
    today = _dt.date.today()
    pick = None
    for c in indexed:
        rb = (c.get("review_by") or "").strip().strip("'").strip('"')
        try:
            d = _dt.date.fromisoformat(rb[:10])
        except Exception:
            continue
        if d < today and (c.get("title") or "").strip():
            pick = c
            break
    if pick is None:
        rep.add("K12", "过期标记可见（命中过期卡必须标出来）", "SKIP",
                "库里没有已过期的卡 ⇒ 这条保证没被检验过（不是通过）")
        return
    # 用标题里的一个中文片段当查询词（纯 CJK，避免分词/引号问题）。
    title = pick["title"]
    q = ""
    for ch in title:
        if "\u4e00" <= ch <= "\u9fff":
            q += ch
            if len(q) >= 4:
                break
        else:
            q = ""
    if len(q) < 4:
        rep.add("K12", "过期标记可见（命中过期卡必须标出来）", "SKIP",
                f"取不到合适的查询词（标题 {title[:20]!r}）")
        return
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", VAULT_ENV: str(root)}
    try:
        p = subprocess.run([str(EXE), "kb", "search", q, "--limit", "8"],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=60, env=env)
    except Exception as e:
        rep.add("K12", "过期标记可见（命中过期卡必须标出来）", "FAIL",
                f"调用 kb search 失败：{str(e)[:140]}")
        return
    out_text = (p.stdout or "") + (p.stderr or "")   # 人读走 stderr（CLI接口规范 §21）
    if p.returncode != 0:
        err = out_text[:140]
        rep.add("K12", "过期标记可见（命中过期卡必须标出来）", "FAIL",
                f"kb search {q} rc={p.returncode}：{err}")
        return
    if "保质期" not in out_text:
        rep.add("K12", "过期标记可见（命中过期卡必须标出来）", "FAIL",
                f"查「{q}」命中了已过期的卡（{pick['id']}），但输出里**没有任何保质期标记**"
                " ⇒ 读者会把过期结论当现状")
        return
    rep.add("K12", "过期标记可见（命中过期卡必须标出来）", "PASS",
            f"查「{q}」命中过期卡 {pick['id']}，输出含保质期标记（⏳ ⚠ 已过保质期 N 天）")

# ---------------------------------------------------------------- K13 卡片禁止裸网络链接
def k13_no_naked_links(root: Path, indexed: list, excluded: list, rep: Report) -> None:
    """2026-10-10 新规（investment-desk 铁律 11）：知识库卡片正文**禁止裸 `http(s)://` 链接**。

    动机：裸网络链接随时可能失效（用户实测「很多打不开」），且会让卡片脱离本地 vault 才能读懂。
    正解：要引用外部网页/文档，先把内容 `curl` 抓到 `95-网页存档/` 并存为本地副本
    （PDF/HTML/JSON 均可），卡片内只链接 `95-网页存档/<file>`；原始 URL 仅留在
    `95-网页存档/README.md` 索引供溯源。**抓取不可达**（付费墙/403/连接失败）的来源不存档，
    正文只写「来源名 + 不可达」文字、不放任何链接。

    `95-网页存档/` 目录（存档索引本身）豁免本条 —— 它**有意**保留原始 URL 供溯源，
    不是知识卡。其余所有卡片（纳入检索 + 显式排除）命中 `http(s)://` 即 FAIL。
    """
    arch = "95-网页存档/"
    pat = re.compile(r"https?://")
    bad = []
    for c in indexed + excluded:
        rel = str(c.get("rel", "")).replace("\\", "/")
        if rel.startswith(arch):
            continue  # 存档索引本身允许保留原始 URL 供溯源
        try:
            raw = (root / c["rel"]).read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        for i, ln in enumerate(raw.split("\n"), 1):
            if pat.search(ln):
                bad.append(f"{c['id']}（{rel}:{i}）：{ln.strip()[:60]}")
                break
    if bad:
        rep.add("K13", "卡片禁止裸网络链接（http(s)://）", "FAIL",
                f"{len(bad)} 张卡片含裸网络链接（应抓到 95-网页存档/ 并改链本地）："
                + _brief(bad))
        return
    rep.add("K13", "卡片禁止裸网络链接（http(s)://）", "PASS",
            f"{len(indexed) + len(excluded)} 张卡片（{arch} 索引豁免）均无裸 http(s):// 链接")


# ---------------------------------------------------------------- K14 未加工原文摘录（反截断/反样板）
# 判据来源：investment-desk `references\入库规范.md` R2（精华提取标准：禁整段复制 / 机械截断 / 模板填空）。
# 机器可检的**代理特征** = 报告样板 / PDF 抽取噪声 —— 这些只出现在「未加工的原文摘录」里，
# 任何**提炼卡**都不该有（实测 2026-10-11：124 张命中者**全部**是 RP- 截断卡，LIT- 精华卡 0 命中）。
# 分级（与 K6「inform 过期只报数」同源纪律）：遗留 `RP-` 截断指针卡按 R9 **逐步**重做，
# 命中只判 **WARN** 并报 backlog（避免上百张长期把门禁判红 ⇒ 告警疲劳）；非 `RP-` 卡命中即 **FAIL**。
_RAW_MARKERS = ("[Table_", "===== PAGE", "免责声明", "请务必阅读", "执业证号",
                "投资评级标准", "本报告仅供", "资料来源：")


def k14_raw_excerpt(root: Path, indexed: list, excluded: list, rep: Report) -> None:
    hits_rp, hits_other = [], []
    for c in indexed + excluded:
        cid = str(c.get("id", ""))
        try:
            raw = (root / c["rel"]).read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        fm = raw.split("---", 2)[1] if raw.count("---") >= 2 else ""
        if re.search(r"^superseded_by:\s*['\"]?\S", fm, re.M):
            continue  # 已被取代（退出检索面）⇒ 不算 R9 backlog（否则重做了 backlog 也不减）
        body = raw.split("---", 2)[2] if raw.count("---") >= 2 else raw
        m = next((k for k in _RAW_MARKERS if k in body), None)
        if m:
            (hits_rp if cid.upper().startswith("RP-") else hits_other).append(f"{cid}（「{m}」）")
    if hits_other:
        rep.add("K14", "未加工原文摘录（反截断/反样板）", "FAIL",
                f"{len(hits_other)} 张**非 RP-** 卡片正文含报告样板/抽取噪声（应提炼，不该有）："
                + _brief(hits_other))
        return
    if hits_rp:
        rep.add("K14", "未加工原文摘录（反截断/反样板）", "WARN",
                f"{len(hits_rp)} 张遗留 `RP-` 截断指针卡含报告样板（R9 存量待重做 backlog，"
                f"重做成 LIT- 精华卡后消失）：" + _brief(hits_rp))
        return
    rep.add("K14", "未加工原文摘录（反截断/反样板）", "PASS",
            f"{len(indexed) + len(excluded)} 张卡片正文均无报告样板 / 抽取噪声")


# ---------------------------------------------------------------- main
def resolve_vault(argv: list) -> Path:
    if "--vault" in argv:
        return Path(argv[argv.index("--vault") + 1])
    return Path(os.environ.get(VAULT_ENV) or DEFAULT_VAULT)


# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("知识库质检")
_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）


def main(argv: list) -> int:
    as_json = "--json" in argv
    t0 = time.time()
    root = resolve_vault(argv)
    rep = Report()
    if not k1_vault(root, rep):
        return emit(as_json, rep, t0, root)
    indexed, excluded, parse_errors, read_errors = load_cards(root)
    k2_three_way(indexed, excluded, parse_errors, read_errors, rep)
    if indexed or excluded:
        k3_source(indexed, rep)
        k4_decide(indexed, rep)
        k5_cli(root, indexed, excluded, parse_errors, rep)
        k6_expiry(indexed, rep)
        k7_unique_id(indexed, rep)
        k8_supersession(indexed + excluded, rep)
        k9_search_smoke(root, indexed, rep)
        k10_lazy_knowledge(root, indexed, rep)
        k11_symbol_card_no_copied_data(root, indexed, rep)
        k12_expiry_marker_visible(root, indexed, rep)
        k13_no_naked_links(root, indexed, excluded, rep)
        k14_raw_excerpt(root, indexed, excluded, rep)
    return emit(as_json, rep, t0, root)


def emit(as_json: bool, rep: Report, t0: float, root: Path) -> int:
    rc = 1 if rep.failed else 0
    notes = [f"{c['id']} {c['name']}: {c['detail']}"
             for c in rep.checks if c["status"] in ("FAIL", "WARN")]
    # ⚠️ 判读行**刻意不带** WARN/SKIP 字样（除真出现时）：门禁.py 的 scan_verdict 按
    # 「结论/总体 + 24 字内 WARN」判读，写"WARN 0"会被当成报 WARN（假 WARN 标签）。
    if rep.failed:
        out(f"结论 FAIL（硬失败 {rep.failed} 条 / 提示 {rep.warned} 条）  耗时 {time.time() - t0:.1f}s")
        out("判读：知识库域判红 —— 先修 FAIL；解析失败/无来源的卡片一律补齐 frontmatter 与来源，或显式 kb_index:false")
    elif rep.warned:
        out(f"结论 WARN（提示 {rep.warned} 条，rc=0 按契约不算失败）  耗时 {time.time() - t0:.1f}s")
        out("判读：硬判据全过；提示项见上（decide 卡过期 / 未签字假装生效 / 缺 source.kind / id 非前缀）")
    else:
        out(f"结论 PASS（{len(rep.checks)} 条判据全过）  耗时 {time.time() - t0:.1f}s")
        out("判读：vault 可读 · 三分计数一致（纳入/排除/解析失败 0） · 无来源卡片 0 · "
            "decide 签字状态已统计 · CLI 与磁盘逐项一致 · id 唯一")
    if as_json:
        # 2026-12-01（DEF-20261110-37）：envelope 走共享层正本；`extra=` 保 `elapsed_s` 的
        # 顶层位置 ⇒ 改动前后 stdout 逐字节一致（有对拍）。
        from _cli import emit_envelope                                # noqa: PLC0415
        emit_envelope(CMD, rc == 0,
                      data={"verdict": rep.verdict, "checks": rep.checks,
                            "failed": rep.failed, "warned": rep.warned,
                            "vault": str(root), "notes": notes},
                      extra={"elapsed_s": round(time.time() - t0, 1)})
    return rc


if __name__ == "__main__":
    guard_argv(_KNOWN_FLAGS, __doc__, value_flags=("--vault",), command=CMD,
               allow_positional=False)
    sys.exit(main(sys.argv[1:]))
