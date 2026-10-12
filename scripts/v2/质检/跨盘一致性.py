# -*- coding: utf-8 -*-
r"""跨盘一致性体检（2026-10-04 立，整仓迁 E 盘的三轮审计判据固化）

**为什么存在**：迁 E 盘的验收里，restore / verify 的判据是**纯文件大小**，由此衍生出三类
只有人工审计才会发现的坑 —— 本项目在 2026-10-04 一天内**连着踩了三次**：

  1. E 侧单边改内容（大小变了） ⇒ 切换时被 F 旧版**静默覆盖**（R4，漏了 .dsh 镜像；R12，漏了 工作区/）
  2. 写入时的逃逸字符被吃掉（\v -> 0x0B、\质 -> 质、\r -> CR） ⇒ **已提交进 git 的文档/脚本被静默损坏**（R14/R15）
  3. G: 里混入 **E 源快照** ⇒ 拿它恢复等于空操作，而 verify 全绿（R4）

本脚本把这三类判据固化为**一条命令**，供切换前后与将来任何一次跨盘操作复查。
**只读**，不改任何文件。

用法：
    python scripts/v2/质检/跨盘一致性.py
    python scripts/v2/质检/跨盘一致性.py --a F:/A-data --b E:/A-data --json
退出码：0 干净（差异全部可解释）/ 1 有需处置项 / 2 bad_args
"""
import argparse
import hashlib
import json
import os
import re
import sys

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# 快照的 EXCLUDE_PREFIXES —— 这些目录不进快照，跨盘差异不影响切换
SNAP_SKIP = (".venv", "_tmp", "scripts/md_tools/target", "parquet_v2_test", "mirror",
             "apps/sim_train_rs/tests/fixtures/work")
# 已知且可解释的差异（前缀 -> 说明）
KNOWN = [
    (".git/", "git 元数据（切换后 E 的 .git 会被 F 覆盖；收尾清单第 4 项补提交）"),
    ("_state/", "运行产物（_state 每次运行都会变）"),
    ("__pycache__/", "字节码缓存"),
]
TEXT_EXT = (".md", ".py", ".rs", ".json", ".toml", ".txt", ".cmd", ".ps1", ".sql", ".golden", ".human")
PATS = [
    ("盘符后缺反斜杠", re.compile(r"[EFG]:[A-Za-z\u4e00-\u9fff]")),
    ("scripts/agents/docs 后紧跟中文", re.compile(r"(?:scripts|agents|docs|apps|crates)[\u4e00-\u9fff]")),
]


def snap_skip(rel):
    r = rel.replace(os.sep, "/")
    return any(r == s or r.startswith(s + "/") for s in SNAP_SKIP)


def known_reason(rel):
    r = rel.replace(os.sep, "/")
    if r.startswith("ducklake") and r.endswith("catalog.db"):
        return "DuckLake catalog（指纹账本等表内数据差异，restore 会按大小覆盖）"
    for pre, why in KNOWN:
        if pre in r:
            return why
    return None


def check_sizes(a_root, b_root):
    """A) 全树尺寸锁步（按快照范围）+ 双向缺失明细。

    🔴 2026-10-05 review GATE-NEW-03：原实现只走 A 侧、a_only 只计数不进 ok ——
    实测换向后 A 独有 1480 个文件（含整个 工作区/）仍报「干净」rc=0，而「漏拷」
    正是本脚本 :7 自述的存在理由。现口径：
      · a_only（**参照有、目标无 = 漏拷**）⇒ 逐条列出，非可解释即 actionable；
      · b_only（目标独有 = 迁库后的正常增长）⇒ 只报数，不参与 ok。
    """
    same = diff = a_only = 0
    rows, a_only_rows = [], []
    for dp, dirs, files in os.walk(a_root):
        dirs[:] = [d for d in dirs if not snap_skip(os.path.relpath(os.path.join(dp, d), a_root))]
        for fn in files:
            fp = os.path.join(dp, fn)
            rel = os.path.relpath(fp, a_root)
            if snap_skip(rel):
                continue
            bp = os.path.join(b_root, rel)
            try:
                sa = os.path.getsize(fp)
            except OSError:
                continue
            if not os.path.exists(bp):
                a_only += 1
                a_only_rows.append({"rel": rel.replace(os.sep, "/"), "a": sa,
                                    "reason": known_reason(rel)})
                continue
            try:
                sb = os.path.getsize(bp)
            except OSError:
                sb = -1
            if sa == sb:
                same += 1
            else:
                diff += 1
                rows.append({"rel": rel.replace(os.sep, "/"), "a": sa, "b": sb,
                             "reason": known_reason(rel)})
    b_only_rows = []
    for dp, dirs, files in os.walk(b_root):
        dirs[:] = [d for d in dirs
                   if not snap_skip(os.path.relpath(os.path.join(dp, d), b_root))]
        for fn in files:
            rel = os.path.relpath(os.path.join(dp, fn), b_root)
            if snap_skip(rel):
                continue
            if not os.path.exists(os.path.join(a_root, rel)):
                b_only_rows.append({"rel": rel.replace(os.sep, "/"),
                                    "reason": known_reason(rel)})
    return {"same": same, "diff": diff, "a_only": a_only, "a_only_rows": a_only_rows,
            "b_only": len(b_only_rows), "rows": rows}


def check_corruption(root, limit_mb=3):
    """B) 内容损坏扫描：控制字符 / TAB / 孤立 CR / 混合行尾 / 丢反斜杠。"""
    bad, notesonly = [], []
    for dp, dirs, files in os.walk(root):
        rel_d = os.path.relpath(dp, root)
        parts = [] if rel_d == "." else rel_d.split(os.sep)
        # 排除运行时/产物目录（它们本来就不是源文件，也不该被本体检判为"损坏"）
        NONSRC = ("ducklake", "ducklake_fin", "ducklake_idx", "ducklake_pools", "ducklake_ind",
                  "ducklake_crypto", "报告", "工作区", "ann_pdf", "raw", "node_modules",
                  ".git", "_state", "data", "data__trap")
        if any(p in SNAP_SKIP or p in NONSRC for p in parts):
            continue
        dirs[:] = [d for d in dirs if d not in NONSRC
                   and not snap_skip(os.path.join(rel_d, d))]
        for fn in files:
            if not fn.lower().endswith(TEXT_EXT):
                continue
            fp = os.path.join(dp, fn)
            try:
                if os.path.getsize(fp) > limit_mb * 1024 * 1024:
                    continue
                with open(fp, "rb") as fh:
                    b = fh.read()
            except OSError:
                continue
            rel = os.path.relpath(fp, root).replace(os.sep, "/")
            probs = []
            notes = []
            ctrl = sorted(set(c for c in b if c < 32 and c not in (9, 10, 13)))
            hard = [c for c in ctrl if c != 0x0C]
            if hard:
                probs.append("控制字符 %s" % ["0x%02X" % c for c in hard])
            elif ctrl:
                notes.append("0x0C（换页符 \\f，多为有意）")
            crlf = b.count(b"\r\n")
            lf = b.count(b"\n") - crlf
            lone_cr = b.count(b"\r") - crlf
            if lone_cr:
                probs.append("孤立 CR x%d" % lone_cr)
            if crlf and lf:
                probs.append("混合行尾 CRLF=%d LF=%d" % (crlf, lf))
            txt = b.decode("utf-8", "ignore")
            for nm, pat in PATS:
                m = pat.search(txt)
                if m:
                    probs.append("%s %r" % (nm, m.group(0)))
                    break
            if probs:
                bad.append({"rel": rel, "problems": probs})
            elif notes:
                notesonly.append({"rel": rel, "notes": notes})
    return bad, notesonly


def check_snapshots(snap_dest, expect_source, cutover="20261005"):
    """C) G: 快照来源甄别 —— **只判切换之后**的快照（切前 F 源属历史正常）。

    🔴 2026-10-05 review MIG-E-02：原判据拿**全部**快照比期望来源 ⇒ 无论期望取 F 还是 E，
    总会把另一半历史快照报成「来源非 X / 拿它恢复=空操作」（实测 138 份里 126 份 F 源被报，
    而它们是切前从当时的活库 F 打的，合法）。现口径：stamp 日期 >= --cutover（迁库完成日）
    的快照才要求 source == 活库根；切前的按来源分组只报数。
    """
    if not os.path.isdir(snap_dest):
        return None, [], {}
    wrong, pre = [], {}
    total = 0
    for d in sorted(os.listdir(snap_dest)):
        m = os.path.join(snap_dest, d, "_snapshot.json")
        if not os.path.isfile(m):
            continue
        total += 1
        try:
            with open(m, "rb") as f:
                j = json.loads(f.read().decode("utf-8"))
        except Exception:
            continue
        src = j.get("source")
        if str(d)[:8] >= str(cutover):
            if src != expect_source:
                wrong.append({"stamp": d, "source": src})
        else:
            pre[src] = pre.get(src, 0) + 1
    return total, wrong, pre


# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("跨盘一致性")
_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）


def main() -> int:
    ap = argparse.ArgumentParser(description="跨盘一致性体检（只读）")
    # 🔴 2026-10-05 review MIG-E-02：原 help 把 --a（F:/A-data，迁库前**冻结副本**）
    # 写成「参照根（活库）」—— D-Day 后活库是 E，语义正好说反（实测把 10-04/05 之后
    # 12 份**正确的 E 源快照**判成「来源非 F」。现口径：
    #   --a = 「该有什么」的基准（F 冻结副本，漏拷检查靠它）；--b = 当前活库（E）。
    ap.add_argument("--a", default="F:/A-data",
                    help="参照根：该有什么的基准（默认 F:/A-data = 迁库前冻结副本）")
    ap.add_argument("--b", default="E:/A-data",
                    help="目标根：当前活库（默认 E:/A-data）")
    ap.add_argument("--snap", default="G:/A-data_snapshots")
    ap.add_argument("--snap-source", default="E:/A-data",
                    help="快照期望来源（默认当前活库 E:/A-data；不再钉在 --a 上）")
    ap.add_argument("--cutover", default="20261005",
                    help="迁库完成日 YYYYMMDD：只判这之后打的快照来源（默认 20261005）")
    ap.add_argument("--json", action="store_true")
    try:
        a = ap.parse_args()
    except SystemExit as e:
        return 0 if e.code in (0, None) else 2
    if not (os.path.isdir(a.a) and os.path.isdir(a.b)):
        print("bad_args: 根不存在 %s / %s" % (a.a, a.b))
        return 2

    print("跨盘一致性体检（只读）")
    print("  A = %s（参照）" % a.a)
    print("  B = %s（目标）" % a.b)

    print("\n=== A) 全树尺寸锁步（按快照范围）===")
    sz = check_sizes(a.a, a.b)
    # 语境提示（2026-10-05 MIG-E-02）：A 是迁库前冻结副本 ⇒ 切换之后 A↔B 的大小差异
    # 主要是**活库的正常增长**；本段差异只在「迁移/回滚窗口内」才是处置项。
    # 而 A2) 的「目标缺文件」永远是处置项 —— 那是活库真的少了东西。
    print("    同大小 %s / A 独有(**目标缺=漏拷**) %d / B 独有(目标增长,提示) %d / **大小不同 %d**"
          % (format(sz["same"], ","), sz["a_only"], sz["b_only"], sz["diff"]))
    actionable = []
    for r in sorted(sz["rows"], key=lambda x: x["rel"]):
        tag = "可解释" if r["reason"] else "**需处置**"
        print("      %-58s A=%12s B=%12s  %s" % (r["rel"][-58:], format(r["a"], ","),
                                                 format(r["b"], ",") if r["b"] >= 0 else "-", tag))
        if r["reason"]:
            print("           └ %s" % r["reason"])
        else:
            actionable.append(r)
    # 🔴 GATE-NEW-03：参照根有、目标根没有 = **漏拷**（本脚本的存在理由），
    # 必须逐条可见并进 actionable；旧实现只把 a_only 计数打印掉。
    a_only_rows = [r for r in sz["a_only_rows"] if not r["reason"]]
    for r in sorted(a_only_rows, key=lambda x: x["rel"])[:30]:
        print("      %-58s A=%12s B=%12s  **需处置(目标缺文件)**"
              % (r["rel"][-58:], format(r["a"], ","), "-"))
    if len(a_only_rows) > 30:
        print("      ...（A 独有共 %d 个，只列前 30）" % len(a_only_rows))
    actionable.extend(a_only_rows)

    print("\n=== B) 内容损坏扫描（B 侧全树文本文件）===")
    bad, notesonly = check_corruption(a.b)
    print("    有问题的文件 %d 个；仅有提示的 %d 个（0x0C 换页符，合法转义）"
          % (len(bad), len(notesonly)))
    for x in bad[:20]:
        print("      %s" % x["rel"])
        for p in x["problems"]:
            print("           └ %s" % p)
    for x in notesonly[:5]:
        print("      (提示) %s  %s" % (x["rel"], x["notes"]))

    print("\n=== C) 快照来源甄别（%s）===" % a.snap)
    exp = a.snap_source.replace("\\", "/").rstrip("/")
    exp = exp[0].upper() + exp[1:]
    total, wrong, pre = check_snapshots(a.snap, exp, a.cutover)
    if total is None:
        print("    目录不存在，跳过")
    else:
        post_n = total - sum(pre.values())
        print("    共 %d 份（切后 %d / 切前 %d）；切后来源非 %s 的 **%d 份**"
              % (total, post_n, sum(pre.values()), exp, len(wrong)))
        if pre:
            print("    切前（<%s）按来源分组：%s —— 历史正常，不判"
                  % (a.cutover, ", ".join("%s×%d" % (k, v) for k, v in sorted(pre.items()))))
        for w in wrong[:10]:
            print("      %s  source=%s" % (w["stamp"], w["source"]))
        if wrong:
            print("      ⚠️ 这些是**切换之后**打的、来源却不是 %s ⇒ 拿它做恢复 = 空操作，"
                  "而 verify 会全绿（切换脚本 2b 已断言拦住）" % exp)

    # C 项（E 源快照）**降级为提示**：它是已知且已被切换脚本 2b 断言兜住的现象，
    # 让它参与 ok 会让本脚本**永久红** —— 长期误报会训练人忽略告警（项目既有原则）。
    ok = (not actionable) and (not bad)
    print("\n结论：%s" % ("干净（差异全部可解释；快照提示见 C）" if ok else
                        "有需处置项：尺寸 %d / 损坏 %d / 快照 %d" % (len(actionable), len(bad), len(wrong))))
    if a.json:
        print(json.dumps({"schema": 1, "ok": ok, "command": "跨盘一致性",
                          "data": {"sizes": {"same": sz["same"], "diff": sz["diff"],
                                             "a_only": sz["a_only"], "actionable": actionable},
                                   "corruption": bad, "snapshots_wrong": wrong,
                                   "cutover": a.cutover,
                                   "snapshot_sources_pre_cutover": pre}},
                         ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
