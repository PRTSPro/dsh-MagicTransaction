# -*- coding: utf-8 -*-
"""
拉取速率精算（段数归一化 · 自动识别当前轮次）
================================================
为什么不能只看「只/分」: 不同批次标的的段数差异极大 ——
  满历史股约 122 段（139 段上限），次新股仅 43~56 段，工作量差 2.5 倍以上。
  同一批次里混着各种标的时，「只/分」会严重失真。

方法: 按 log 里每只股票的行数反推段数（段 = ceil(行数/241/31)），
      用「段吞吐」反解单段有效延迟 —— 这是判断服务端是否被限速最可靠的单一指标。
      单段有效延迟 = 在途请求数 ÷ 段吞吐(段/秒)

自动轮次识别: run.log 是多轮追加的, 取**最后一条**「待拉 N」头部行作为本轮基准。
"""
import re, math, os
from datetime import datetime, timedelta

LOG = r"F:\A-data\_state\run.log"
DIR = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(DIR, "60_拉取速率精算.txt")

WORKERS = 8

L = []
def w(s=""):
    L.append(str(s))
    print(s, flush=True)
    with open(OUT, "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")

head_pat = re.compile(r"\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\]\s+标的 (\d+) \| 已完成 (\d+) \| 待拉 (\d+)")
row_pat = re.compile(r"\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\]\s+\[(\d+)/(\d+)\]\s+(\S+)\s+([\d,]+)\s+\u884c")

lines = open(LOG, encoding="utf-8", errors="replace").read().splitlines()

last_head_idx = -1
head = None
for i, ln in enumerate(lines):
    m = head_pat.search(ln)
    if m:
        last_head_idx = i
        head = m

w("=" * 90)
w(f"拉取速率精算   {datetime.now():%Y-%m-%d %H:%M:%S}")
w("=" * 90)

if head is None:
    w("未找到轮次头部行")
    raise SystemExit

t_head = datetime.strptime(head.group(1), "%Y-%m-%d %H:%M:%S")
n_total = int(head.group(2))
n_done_at_start = int(head.group(3))
n_todo = int(head.group(4))
w("")
w(f"本轮头部      {t_head:%Y-%m-%d %H:%M:%S}")
w(f"              标的 {n_total} | 起始已完成 {n_done_at_start} | 待拉 {n_todo}")

rows = []
for ln in lines[last_head_idx + 1:]:
    m = row_pat.search(ln)
    if not m:
        continue
    t = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
    n = int(m.group(5).replace(",", ""))
    segs = math.ceil(n / 241 / 31) if n > 0 else 0
    rows.append((t, m.group(4), n, segs))

if not rows:
    w("本轮尚无完成记录（可能刚启动，首只还没跑完）")
    raise SystemExit

t0, t1 = rows[0][0], rows[-1][0]
span = (t1 - t0).total_seconds()
tot_segs = sum(r[3] for r in rows)

w("")
w(f"已完成 {len(rows)} 只  |  {t0:%H:%M:%S} ~ {t1:%H:%M:%S} = {span/3600:.2f} 小时")
w(f"累计行数 {sum(r[2] for r in rows):,}   累计段数 {tot_segs}   平均 {tot_segs/len(rows):.1f} 段/只")

if span > 0 and tot_segs > 0:
    seg_rate = tot_segs / span
    lat = WORKERS / seg_rate
    w("")
    w(f"段吞吐        {seg_rate:.3f} 段/秒 = {seg_rate*60:.1f} 段/分")
    w(f"反推单段延迟  {WORKERS} ÷ {seg_rate:.3f} = {lat:.2f} 秒/段")
    w("")
    w("  参照: 健康 ~3.3s   偏慢 5~7s   被限速 ~10.9s")
    if lat > 7:
        v = "疑似限速 —— 建议联系代理方"
    elif lat > 5:
        v = "偏慢 —— 观察是否持续"
    else:
        v = "正常"
    w(f"  判定: {v}")
    w("")
    w(f"只数吞吐      {len(rows)/span*60:.3f} 只/分 = {len(rows)/span*3600:.1f} 只/时")

    per_stock = span / len(rows)
    n_remain_done = n_done_at_start + len(rows)
    remain = n_total - n_remain_done
    w("")
    w("-" * 90)
    w("[ETA]")
    w("-" * 90)
    w(f"  当前累计完成 {n_remain_done} / {n_total}")
    w(f"  剩余 {remain} 只 × 平均 {per_stock:.1f} 秒/只")
    eta_h = remain * per_stock / 3600
    w(f"  => 约 {eta_h:.1f} 小时")
    w(f"  预计完成 {(datetime.now() + timedelta(hours=eta_h)):%Y-%m-%d %H:%M}")

    w("")
    w("-" * 90)
    w("[分窗口趋势]")
    w("-" * 90)
    for n in (60, 200, 500):
        if len(rows) > n:
            s = rows[-n:]
            sp = (s[-1][0] - s[0][0]).total_seconds()
            if sp <= 0:
                continue
            sg = sum(r[3] for r in s) / sp
            w(f"  近 {n:>3} 只: {sg*60:>6.1f} 段/分   单段 {WORKERS/sg:>5.2f}s   {n/sp*60:>5.2f} 只/分")

w("")
w("逐只明细（最近 20）:")
w(f"  {'时刻':>8}  {'代码':<11} {'行数':>10} {'段数':>4} {'间隔':>6}")
prev = None
for t, c, n, s in rows[-20:]:
    gap = (t - prev).total_seconds() if prev else 0
    w(f"  {t:%H:%M:%S}  {c:<11} {n:>10,} {s:>4} {gap:>5.0f}s")
    prev = t
