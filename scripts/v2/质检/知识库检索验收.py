# -*- coding: utf-8 -*-
"""知识库检索验收（B5，2026-10-06）—— 30 题金题集上的机械判据。

为什么需要它：检索质量此前完全没有判据（我只能说「看着还行」）。外部证据
（《Reading More, Finding Less》预注册研究）实测：摘要索引做路由的定位率只有 52.0%，
而这在主观感受上完全察觉不到。

三种口径（不要只报最好的那个，全都要报）：
  A 自然语言整句 -> 直接喂检索命令。这是「把检索当问答系统用」，grep 是字面匹配，预期很差 ——
    报出来是为了量化这个差距，不是为了好看。
  B 检索词（金题集第 4 列，空格分隔）-> Agent 真实用法：先拆词，再多轮检索。
  C 组合：任一口径命中即算命中（模拟 Agent 会试多种检索）。

判据阈值（开发计划 v2 第 2 节，按 B 口径）：
  kb find  recall@1 >= 0.80   （grep + 行窗：金标卡在第一条命中里）
  kb search recall@3 >= 0.90  （bigram + BM25：金标卡在前三条里）
  延迟 p95 < 1s

取代链（2026-10-10）：金标卡若 `superseded_by` 非空（存量重做把它升级了），其后继卡**也计命中** ——
检索侧本就把已被取代的卡排除出检索面，判据必须认得这条链，否则「答案被升级」会被误判成「检索失败」。
（只读 vault frontmatter 的 id / superseded_by 两行；金题集文件与 GOLD_SHA256 均不变。）

退出码：0 达标 / 1 未达标 / 2 参数错 / 3 内部错。
"""
import json
import os
import re
import subprocess
import sys
import time

ROOT = r"E:\A-data"
EXE = os.path.join(ROOT, "scripts", "md_tools", "target", "release", "md_tools.exe")
GOLD = os.path.join(ROOT, "工作区", "投资知识库_20261006", "检索金题集_20261006.md")
# vault 只用来读取代链（superseded_by）；检索仍只经 EXE，判据不读正文。
VAULT = os.environ.get("ADATA_KB_VAULT", r"E:\投资知识库")
TH_FIND_R1 = 0.80
TH_SEARCH_R3 = 0.90
TH_P95_MS = 1000.0
# 🔴 2026-10-08 审查 KB-4：金题集此前**不入 git**（`工作区/` 被忽略）⇒ 判据资产无版本控制，
# 文件被改/丢时阈值与题目会静默漂移（本判据 r3s 恰在阈值上，漂一题就翻红）。
# 现：① `.gitignore` 对该文件定向放行；② 这里记内容指纹，改题必须**显式**更新常量。
GOLD_SHA256 = "f13b558343600ebd69b6372f8a5828a6da9b40bcae20e2d98645508cd403d443"
# 卡 ID：RP-<8位日期>-<8位hex>；缩写（如 RP-20190816-a88da）也要能认。
# ⚠️ 必须先匹配**完整 8 位 hex**，否则缩写会把完整 ID 截断（2026-10-06 实测踩过：30 题只解析出 7 题）。
ID_FULL = re.compile(r"RP-\d{8}-[0-9a-f]{8}")
ID_ANY = re.compile(r"(RP-\d{8}-[0-9a-f]{5,8}|LIT-\d{8}-[0-9a-f]{8}|METHOD-\d+|DISC-\d+|PRAC-\d+)")
# 2026-10-11：清理 RP 截断卡后，研报题金标由 RP- 重指为 LIT- 精华卡（见金题集「变更记录」）；
# 故 ID_ANY 必须认 `LIT-<8位日期>-<8位hex>`，否则 parse_gold 会把研报题全判为无法解析。


def parse_gold(path):
    rows, exempt, in_ex = [], {}, False
    for line in open(path, encoding="utf-8").read().splitlines():
        if "近义命中的显式豁免表" in line:
            in_ex = True
            continue
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 4 or set(cells[0]) <= set("-: "):
            continue
        if in_ex:
            if re.fullmatch(r"\d+", cells[0]):
                exempt[int(cells[0])] = [x for x in cells[2].split("/") if ID_FULL.search(x) or ID_ANY.search(x)]
            continue
        m = re.fullmatch(r"(\d+)\s*(★?)", cells[0])
        if not m:
            continue
        if not (ID_FULL.fullmatch(cells[2]) or ID_ANY.fullmatch(cells[2])):
            continue
        # 列序自适应：本表经历过一次加列（加了「检索词」），旧行把检索词放在末列。
        # 判据**不许依赖位置** —— 它自己就是防漂移用的，自己先漂移就没意义了。
        TYPES = (('研报', '方法论', 'decide', 'explore'))
        if any(t in cells[3] for t in TYPES):
            terms = cells[-1]
        else:
            terms = cells[3]
        if not terms or any(t in terms for t in TYPES):
            print("FATAL: 第 %s 题没有检索词（列序又变了？）" % cells[0])
            return [], {}
        rows.append((int(m.group(1)), cells[1], ID_FULL.search(cells[2]).group(0)
                     if ID_FULL.search(cells[2]) else ID_ANY.fullmatch(cells[2]).group(0),
                     terms, m.group(2) == "★"))
    return rows, exempt


def run(cmd):
    t0 = time.perf_counter()
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    ms = (time.perf_counter() - t0) * 1000.0
    return (p.stdout or "") + (p.stderr or ""), ms


def find_files(term, limit=3):
    out, ms = run([EXE, "kb", "find", term, "--limit", str(limit)])
    files = []
    for line in out.splitlines():
        s = line.strip()
        if "E:/投资知识库/" in s:
            files.append(s[s.index("E:/投资知识库/"):])
    return files, ms


def search_ids(term, limit=3):
    # kb search 的结果ID。必须走 --json：人读输出把 ID 截断（宽度所限），
    # 上次踩了这个，用短 ID 比中导致 search recall 被严重低估（0.200）。
    out, ms = run([EXE, "kb", "search", term, "--limit", str(limit), "--json"])
    ids = []
    for ln in out.splitlines():
        ln = ln.strip()
        if not ln.startswith("{"):
            continue
        try:
            obj = json.loads(ln)
        except Exception:
            continue
        for h in (obj.get("data") or {}).get("hits") or []:
            if h.get("id"):
                ids.append(h["id"])
    return ids, ms

def load_supersede_map(vault):
    """扫 vault frontmatter，得 {id: superseded_by}。

    为什么要读 vault（2026-10-10）：金题集把「正确答案」钉在某张卡的 id 上，而存量重做会用
    supersede 把旧卡换成新卡（**旧卡退出检索面**）—— 判据必须认得这条链，否则「正确答案被升级」
    会被误判成「检索失败」。只读 frontmatter 的 id / superseded_by 两行，确定性、不外联、不改正文。
    """
    smap = {}
    for dirpath, _dirs, files in os.walk(vault):
        for fn in files:
            if not fn.endswith(".md"):
                continue
            try:
                txt = open(os.path.join(dirpath, fn), encoding="utf-8", errors="replace").read()
            except Exception:
                continue
            if not txt.startswith("---"):
                continue
            parts = txt.split("---", 2)
            if len(parts) < 3:
                continue
            cid = succ = ""
            for ln in parts[1].splitlines():
                t = ln.strip()
                if t.startswith("id:"):
                    cid = t[3:].strip().strip("'\"")
                elif t.startswith("superseded_by:"):
                    succ = t[len("superseded_by:"):].strip().strip("'\"")
            if cid and succ:
                smap[cid] = succ
    return smap


def resolve_gold(gold, smap):
    """金标 id（金题集里可能是缩写）→ 可直接判命中的 id 集合（含其取代链后继，可多跳）。"""
    ids = {gold}
    for k in smap:                      # 缩写金标 → 补全为完整 id
        if k.startswith(gold):
            ids.add(k)
    changed = True
    while changed:                      # 跟随取代链
        changed = False
        for i in list(ids):
            nxt = smap.get(i)
            if nxt and nxt not in ids:
                ids.add(nxt)
                changed = True
    return ids


def hit(accepted, hits):
    """accepted = 可判命中的 id 集合（金标 + 其取代链后继 + 近义豁免）。"""
    for i, h in enumerate(hits):
        for a in accepted:
            if a and a in h:
                return True, i
    return False, -1


# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("知识库检索验收")
_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）


def main():
    if not os.path.exists(EXE):
        print("FATAL: 找不到 " + EXE + "（先 build --release）")
        return 3
    # KB-4：金题集内容指纹（改题必须显式改常量，不许静默漂移）
    import hashlib
    raw = open(GOLD, "rb").read()
    got = hashlib.sha256(raw).hexdigest()
    if got != GOLD_SHA256:
        print("FAIL: 金题集内容指纹不符 —— 判据资产被改过")
        print("  期望 %s\n  实得 %s\n  文件 %s（%d 字节）" % (GOLD_SHA256, got, GOLD, len(raw)))
        print("  改题是**显式**动作：复核阈值后同步更新 GOLD_SHA256，别让判据静默漂移")
        return 1
    rows, exempt = parse_gold(GOLD)
    para = sum(1 for r in rows if r[4])
    print("金题集：%d 题（同义改写 %d 题）｜vault E:/投资知识库" % (len(rows), para))
    if len(rows) < 24:
        print("FATAL: 只解析到 %d 题（应 24）—— 表格式变了？不许静默跳过" % len(rows))
        return 3

    stat = {"A": [0, 0, 0], "B": [0, 0, 0], "C": [0, 0, 0]}
    lat = []
    bad_find, bad_search = [], []
    # 🔴 2026-10-08 审查 KB-4：金题集承诺的 **near_miss 计数从未实现** ——
    # 于是 `r3s = 0.900` 恰好压在阈值上这件事看不出"离失守有多近"（3 题未命中里若有 1 题
    # 只是排在第 4 名，下次任何排序抖动就会翻红）。现补上：各口径**差一点就中**的题数与题号。
    near = {"A": [], "B": [], "C": []}
    # 取代链：金标卡被 supersede 后，其后继也计命中（存量重做不再误伤判据）
    smap = load_supersede_map(VAULT)
    succ_used = {}
    for num, q, gold, terms, _ in rows:
        allow = exempt.get(num, [])
        accepted = resolve_gold(gold, smap) | set(allow)
        base = {gold} | set(allow)
        res = {}
        for arm, term in (("A", q), ("B", terms)):
            fh, ms1 = find_files(term, 5)      # 取 5 条 ⇒ 能看到 rank 4~5 的"差一点"
            sh, ms2 = search_ids(term, 5)
            lat += [ms1, ms2]
            # ⚠️ 口径必须**显式切片**：取 5 条只是为了看 near-miss，
            # r1f/r3f/r3s 仍严格按 top-1 / top-3 / top-3 判（否则改 limit 会静默把 @3 变成 @5）
            res[arm] = [hit(accepted, fh[:1])[0], hit(accepted, fh[:3])[0],
                        hit(accepted, sh[:3])[0], fh, sh]
            # 命中是**靠后继**（而非金标本身）时记录，供显式上报
            if res[arm][2] and not hit(base, sh[:3])[0]:
                succ_used[num] = (gold, sorted(accepted - base))
            # near-miss 定义：@1 未中但 @3 中（find）／@3 未中但 @5 中（search）
            if (not res[arm][0]) and res[arm][1]:
                near[arm].append(("find@1", num, terms))
            if (not res[arm][2]) and hit(accepted, sh[:5])[0]:
                near[arm].append(("search@3", num, terms))
        for arm in ("A", "B"):
            for k in range(3):
                stat[arm][k] += 1 if res[arm][k] else 0
        for k in range(3):
            stat["C"][k] += 1 if (res["B"][k] or res["A"][k]) else 0
        if not res["B"][1]:
            bad_find.append((num, q, terms, gold, res["B"][3]))
        if not res["B"][2]:
            bad_search.append((num, q, terms, gold, res["B"][4]))

    n = len(rows)
    lat.sort()
    p95 = lat[min(len(lat) - 1, int(len(lat) * 0.95))]
    print("")
    print("== 三种口径（r1f=find@1, r3f=find@3, r3s=search@3）==")
    for arm, name in (("A", "自然语言整句"), ("B", "检索词(真实用法)"), ("C", "组合")):
        a = stat[arm]
        print("  %s %-16s r1f=%.3f (%d/%d)  r3f=%.3f  r3s=%.3f (%d/%d)" % (
            arm, name, a[0] / n, a[0], n, a[1] / n, a[2] / n, a[2], n))
    print("  延迟 p95 = %.0f ms（阈值 %.0f）" % (p95, TH_P95_MS))
    b = stat["B"]
    r1f, r3s = b[0] / n, b[2] / n
    ok = (r1f >= TH_FIND_R1) and (r3s >= TH_SEARCH_R3) and (p95 < TH_P95_MS)
    print("")
    print("== 判据（B 口径）==")
    print("  kb find   recall@1 %.3f  阈值 %.2f  %s" % (r1f, TH_FIND_R1, "PASS" if r1f >= TH_FIND_R1 else "FAIL"))
    print("  kb search recall@3 %.3f  阈值 %.2f  %s" % (r3s, TH_SEARCH_R3, "PASS" if r3s >= TH_SEARCH_R3 else "FAIL"))
    print("  延迟 p95 %.0fms  阈值 %.0f  %s" % (p95, TH_P95_MS, "PASS" if p95 < TH_P95_MS else "FAIL"))
    if bad_find:
        print("-- kb find 未命中 @3：%d 题 --" % len(bad_find))
        for num, q, terms, gold, got in bad_find:
            print("  #%d 检索词「%s」金标 %s -> 实得 %s" % (num, terms, gold, got[:2] or "（无）"))
    if bad_search:
        print("-- kb search 未命中 @3：%d 题 --" % len(bad_search))
        for num, q, terms, gold, got in bad_search:
            print("  #%d 检索词「%s」金标 %s -> 实得 %s" % (num, terms, gold, got[:3] or "（无）"))
    # KB-4：near-miss 计数（判据贴线时唯一的"离失守多远"读数）
    nb = near["B"]
    print("")
    print("== near-miss（差一点就中；判据贴线时看这个）==")
    print("  B 口径：find@1 差一点 %d 题、search@3 差一点 %d 题（合计 %d）"
          % (sum(1 for k, _, _ in nb if k == "find@1"),
             sum(1 for k, _, _ in nb if k == "search@3"), len(nb)))
    for kind, num, terms in nb[:6]:
        print("    %-9s #%d「%s」" % (kind, num, terms))
    # 取代链命中显式上报（金标卡被升级 ⇒ 后继计命中；**不许静默**）
    if succ_used:
        print("")
        print("== 经取代链命中（金标卡已 superseded，其后继计命中）==")
        for num in sorted(succ_used):
            g, succ = succ_used[num]
            print("  #%d 金标 %s → 后继 %s" % (num, g, "，".join(succ)))
    if r3s < TH_SEARCH_R3 + 1.0 / n and r3s >= TH_SEARCH_R3:
        print("  ⚠️ 判据**贴线**：再错 1 题即翻红（当前 %d/%d，阈值 %.2f）—— 不许当「稳过」读"
              % (b[2], n, TH_SEARCH_R3))
    print("")
    print("结论：" + ("PASS" if ok else "FAIL（不许放宽判据；要么改实现，要么把缺口登记进文档）"))
    return 0 if ok else 1


if __name__ == "__main__":
    # ── CLI 守卫（.agents\docs\CLI接口规范.md §6；门禁「CLI 契约」域 F2/F6）──────────
    # -h/--help 打用法退 0；未知旗标 bad_args 退 2；取值旗标缺值 bad_args。
    # `_cli` 导入即做 stdout/stderr 编码兜底（GBK 管道下打 ⇒/✓ 不再崩，已知陷阱 14）。
    _KNOWN_FLAGS = ()
    _VALUE_FLAGS = ()
    import os as _os_q, sys as _sys_q
    _here_q = _os_q.path.dirname(_os_q.path.abspath(__file__))
    for _d_q in (_here_q, _os_q.path.dirname(_here_q)):
        if _d_q not in _sys_q.path:
            _sys_q.path.insert(0, _d_q)
    from _cli import guard_argv as _guard_q
    _guard_q(_KNOWN_FLAGS, __doc__, value_flags=_VALUE_FLAGS,
              command="知识库检索验收", allow_positional=False)
    sys.exit(main())