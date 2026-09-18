# -*- coding: utf-8 -*-
"""
限速趋势分析
==============
从 54_测速追踪.txt 的历史记录中提取每次测速的三项读数, 看随时间的变化趋势。

判据参照(来自 2026-09-14 的确证记录):
  trade_cal   健康 ~1.05~1.49s   |  被限速 ~6.87s
  stk_mins31d 健康 ~2.82s        |  被限速 ~9.18s

★ trade_cal 是区分「账号级限速」与「单接口定向限速」的关键探针:
    - trade_cal 也慢  -> 账号级(整体)限速
    - trade_cal 正常而 stk_mins 慢 -> stk_mins 定向限速/拥塞
"""
import re, os
from datetime import datetime

DIR = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(DIR, "54_测速追踪.txt")
OUT = os.path.join(DIR, "65_限速趋势.txt")

L = []
def w(s=""):
    L.append(str(s))
    print(s, flush=True)
    with open(OUT, "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")

text = open(SRC, encoding="utf-8", errors="replace").read()
blocks = re.split(r"测速\s+(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)", text)

runs = []
for i in range(1, len(blocks) - 1, 2):
    ts = blocks[i]
    body = blocks[i + 1]
    def grab(section):
        m = re.search(re.escape(section) + r"\](.*?)(?=\n\[|\Z)", body, re.S)
        if not m:
            return []
        return [float(x) for x in re.findall(r"#\d+\s+([\d.]+)s", m.group(1))]
    runs.append({
        "t": ts,
        "tc": grab("[轻量接口 trade_cal"),
        "s31": grab("[分钟接口 stk_mins 31天段"),
        "s15": grab("[分钟接口 stk_mins 15天段"),
    })

w("=" * 94)
w(f"限速趋势分析   {datetime.now():%Y-%m-%d %H:%M:%S}")
w("=" * 94)
w("")
w("参照: trade_cal 健康 1.05~1.49s / 被限速 6.87s")
w("      stk_mins31d 健康 2.82s / 被限速 9.18s")
w("")
w(f"{'时刻':<17}{'trade_cal':>18}{'stk_mins31d':>20}{'stk_mins15d':>18}  判定")
w("-" * 94)

def avg(x):
    return sum(x) / len(x) if x else None

for r in runs:
    tc, s31, s15 = avg(r["tc"]), avg(r["s31"]), avg(r["s15"])
    def fmt(v, n=3):
        return "-" if v is None else f"{v:.2f}"
    # 判定
    if tc is None:
        v = "-"
    elif tc < 2.0 and (s31 is None or s31 < 4.5):
        v = "正常"
    elif tc < 2.5 and s31 is not None and s31 >= 4.5:
        v = "stk_mins 定向偏慢"
    elif tc >= 4.0:
        v = "★ 账号级限速(轻量接口也慢)"
    else:
        v = "偏慢"
    w(f"{r['t']:<17}{fmt(tc):>18}{fmt(s31):>20}{fmt(s15):>18}  {v}")

w("")
w("-" * 94)
w("[最近 5 次明细(看离散度 —— 真限速窄幅稳定, 排队宽幅抖动)]")
w("-" * 94)
for r in runs[-5:]:
    w(f"  {r['t']}")
    w(f"     trade_cal   {[round(x,2) for x in r['tc']]}")
    w(f"     stk_mins31d {[round(x,2) for x in r['s31']]}")
    w(f"     stk_mins15d {[round(x,2) for x in r['s15']]}")
