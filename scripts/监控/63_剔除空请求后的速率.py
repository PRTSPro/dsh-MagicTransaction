# -*- coding: utf-8 -*-
"""
排除「空请求污染」后的真实速率
================================
问题: 2009 年前退市的标的（共 62 只）每次请求都返回空，但仍要发满 ~139 段请求。
      这些空请求占用并发容量却不产生任何行 → 直接按「行数÷时间」算会把速率低估、
      把反推的单段延迟高估。本轮经过 000xxx 区间时尤为严重（老代码集中于此）。

本脚本: 分离统计成功率与失败率，并用**仅成功标的**的时间窗重算速率下界。
        同时给出「空请求占比」以量化污染程度。
"""
import re, math, os
from datetime import datetime

LOG = r"F:\A-data\_state\run.log"
DIR = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(DIR, "63_剔除空请求后的速率.txt")

WORKERS = 8
L = []
def w(s=""):
    L.append(str(s))
    print(s, flush=True)
    with open(OUT, "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")

head_pat = re.compile(r"\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\]\s+标的 (\d+) \| 已完成 (\d+) \| 待拉 (\d+)")
ok_pat = re.compile(r"\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\]\s+\[(\d+)/(\d+)\]\s+(\S+)\s+([\d,]+)\s+\u884c")
fail_pat = re.compile(r"\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\]\s+\[(\d+)/(\d+)\]\s+(\S+)\s+(?:失败|无数据)\s*:?\s*(.*)")

lines = open(LOG, encoding="utf-8", errors="replace").read().splitlines()

last_head = -1
head = None
for i, ln in enumerate(lines):
    m = head_pat.search(ln)
    if m:
        last_head = i
        head = m
if head is None:
    w("未找到轮次头部"); raise SystemExit

n_total = int(head.group(2)); n_start = int(head.group(3)); n_todo = int(head.group(4))
w("=" * 92)
w(f"剔除空请求污染后的速率   {datetime.now():%Y-%m-%d %H:%M:%S}")
w("=" * 92)
w(f"本轮头部 {head.group(1)} | 标的 {n_total} | 起始已完成 {n_start} | 待拉 {n_todo}")
w("")

oks, fails = [], []
for ln in lines[last_head + 1:]:
    m = ok_pat.search(ln)
    if m:
        t = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
        n = int(m.group(5).replace(",", ""))
        oks.append((t, m.group(4), n, math.ceil(n/241/31) if n > 0 else 0))
        continue
    m2 = fail_pat.search(ln)
    if m2:
        t = datetime.strptime(m2.group(1), "%Y-%m-%d %H:%M:%S")
        fails.append((t, m2.group(4), m2.group(5).strip()))

w(f"成功 {len(oks)} 只 | 失败 {len(fails)} 只 | 失败占比 {len(fails)/max(len(oks)+len(fails),1)*100:.1f}%")
w("")

# 失败原因分布
from collections import Counter
c = Counter(f[2][:24] for f in fails)
w("失败原因分布:")
for k, n in c.most_common(10):
    w(f"   {n:>4}  {k if k else '(空)'}")
w("")

# ★ 关键估算: 每只失败标的消耗的请求数
#   2009前退市股: 从 20090101 到今天 → 段数 = ceil(可用交易日数/31)
#   用成功的满历史股(约 122~139 段)近似
ASSUMED_SEGS_PER_FAIL = 139
n_waste = len(fails) * ASSUMED_SEGS_PER_FAIL
tot_ok_segs = sum(o[3] for o in oks)
w(f"成功标的贡献段数        {tot_ok_segs:,}")
w(f"失败标的空请求段数(估)  {n_waste:,}  ({len(fails)} 只 × {ASSUMED_SEGS_PER_FAIL} 段)")
if tot_ok_segs + n_waste > 0:
    w(f"空请求占比              {n_waste/(tot_ok_segs+n_waste)*100:.1f}%")
w("")

# ---- 全程(含污染) ----
if oks:
    t0, t1 = oks[0][0], oks[-1][0]
    span = (t1 - t0).total_seconds()
    w("-" * 92)
    w("[口径A] 全程 — 只用成功标的的行数, 但时间窗含失败标的排队时间(受污染)")
    w("-" * 92)
    w(f"  时间 {t0:%m-%d %H:%M} ~ {t1:%m-%d %H:%M} = {span/3600:.2f}h")
    r = tot_ok_segs/span
    w(f"  段吞吐 {r*60:.1f} 段/分 -> 单段 {WORKERS/r:.2f}s  (此值被高估)")

    # ---- 剔除失败排队时间 ----
    # 估算: 失败标的占用的时间 = 空请求段数 / 全程实际段吞吐
    # 迭代一遍求自洽解
    r_low = tot_ok_segs/span
    for _ in range(30):
        waste_time = n_waste / r_low
        eff_span = span - waste_time
        if eff_span <= 0:
            break
        r_new = tot_ok_segs/eff_span
        if abs(r_new - r_low) < 1e-9:
            break
        r_low = r_new
    w("")
    w("-" * 92)
    w("[口径B] 剔除空请求占用时间后的估计(自洽迭代)")
    w("-" * 92)
    w(f"  估计空请求耗时 {n_waste/r_low/3600:.2f}h")
    w(f"  有效时间       {(span-n_waste/r_low)/3600:.2f}h")
    w(f"  段吞吐 {r_low*60:.1f} 段/分 -> 单段 {WORKERS/r_low:.2f}s")
    w("")
    w("  参照: 健康 ~3.3s   偏慢 5~7s   在途被限速 ~10.9s")
    lat = WORKERS/r_low
    if lat > 8:
        v = "疑似限速"
    elif lat > 5:
        v = "偏慢"
    else:
        v = "正常"
    w(f"  判定: {v}")

# ---- 最近 N 只成功标的 ----
w("")
w("-" * 92)
w("[口径C] 最近 N 只成功标的(同样受同期空请求污染, 但污染比例更贴近当前)")
w("-" * 92)
for N in (30, 60, 120):
    if len(oks) > N:
        s = oks[-N:]
        sp = (s[-1][0] - s[0][0]).total_seconds()
        if sp <= 0:
            continue
        sg = sum(x[3] for x in s)
        # 同窗口内失败数
        nf = sum(1 for f in fails if s[0][0] <= f[0] <= s[-1][0])
        waste = nf * ASSUMED_SEGS_PER_FAIL
        r0 = sg/sp
        r1 = r0
        for _ in range(30):
            et = sp - waste/r1
            if et <= 0:
                break
            rn = sg/et
            if abs(rn-r1) < 1e-9:
                break
            r1 = rn
        w(f"  近{N:>3}只: 成功段 {sg:>6} 失败 {nf:>3} 只 | 含污染 {r0*60:>6.1f} 段/分({WORKERS/r0:>5.2f}s)"
          f" | 剔除后 {r1*60:>6.1f} 段/分({WORKERS/r1:>5.2f}s)")

w("")
w("-" * 92)
w("[ETA]")
w("-" * 92)
done = n_start + len(oks) + len(fails)
remain = n_total - done
if oks:
    per = (oks[-1][0]-oks[0][0]).total_seconds()/len(oks)
    w(f"  累计完成 {done} / {n_total}   剩余 {remain} 只")
    w(f"  平均 {per:.1f} 秒/只(含失败占比) -> 约 {remain*per/3600:.1f} 小时")
    from datetime import timedelta
    w(f"  预计完成 {(datetime.now()+timedelta(hours=remain*per/3600)):%Y-%m-%d %H:%M}")
