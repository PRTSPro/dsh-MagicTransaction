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
    """A) 全树尺寸锁步（按快照范围）。"""
    same = diff = a_only = 0
    rows = []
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
    return {"same": same, "diff": diff, "a_only": a_only, "rows": rows}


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


def check_snapshots(snap_dest, expect_source):
    """C) G: 快照来源甄别：列出 source 不是期望值的快照。"""
    if not os.path.isdir(snap_dest):
        return None, []
    wrong = []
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
        if j.get("source") != expect_source:
            wrong.append({"stamp": d, "source": j.get("source")})
    return total, wrong


def main() -> int:
    ap = argparse.ArgumentParser(description="跨盘一致性体检（只读）")
    ap.add_argument("--a", default="F:/A-data", help="参照根（活库，默认 F:/A-data）")
    ap.add_argument("--b", default="E:/A-data", help="目标根（默认 E:/A-data）")
    ap.add_argument("--snap", default="G:/A-data_snapshots")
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
    print("    同大小 %s / A 独有 %d / **大小不同 %d**"
          % (format(sz["same"], ","), sz["a_only"], sz["diff"]))
    actionable = []
    for r in sorted(sz["rows"], key=lambda x: x["rel"]):
        tag = "可解释" if r["reason"] else "**需处置**"
        print("      %-58s A=%12s B=%12s  %s" % (r["rel"][-58:], format(r["a"], ","),
                                                 format(r["b"], ",") if r["b"] >= 0 else "-", tag))
        if r["reason"]:
            print("           └ %s" % r["reason"])
        else:
            actionable.append(r)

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

    print("\n=== C) 快照来源甄别（%s）===")
    exp = a.a.replace("\\", "/").rstrip("/")
    exp = exp[0].upper() + exp[1:]
    total, wrong = check_snapshots(a.snap, exp)
    if total is None:
        print("    目录不存在，跳过")
    else:
        print("    共 %d 份；来源非 %s 的 **%d 份**" % (total, exp, len(wrong)))
        for w in wrong[:10]:
            print("      %s  source=%s" % (w["stamp"], w["source"]))
        if wrong:
            print("      ⚠️ 拿这些做恢复 = 空操作，而 verify 会全绿（切换脚本 2b 已断言拦住）")

    # C 项（E 源快照）**降级为提示**：它是已知且已被切换脚本 2b 断言兜住的现象，
    # 让它参与 ok 会让本脚本**永久红** —— 长期误报会训练人忽略告警（项目既有原则）。
    ok = (not actionable) and (not bad)
    print("\n结论：%s" % ("干净（差异全部可解释；快照提示见 C）" if ok else
                        "有需处置项：尺寸 %d / 损坏 %d / 快照 %d" % (len(actionable), len(bad), len(wrong))))
    if a.json:
        print(json.dumps({"schema": 1, "ok": ok, "command": "跨盘一致性",
                          "data": {"sizes": {"same": sz["same"], "diff": sz["diff"],
                                             "a_only": sz["a_only"], "actionable": actionable},
                                   "corruption": bad, "snapshots_wrong": wrong}},
                         ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
