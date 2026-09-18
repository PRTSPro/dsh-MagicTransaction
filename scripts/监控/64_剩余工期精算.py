# -*- coding: utf-8 -*-
"""
剩余工期精算（按段数与「剩余标的真实构成」）
==============================================
为什么不能按「秒/只」外推:
  每只标的的工作量 = ceil(该股可用交易日数 / 31) 段，差异极大 ——
  满历史股(2009起) 约 122~139 段，而 688xxx/301xxx 次新股仅 30~56 段。
  用「全程平均秒/只」外推剩余工期，会因剩余池构成不同而严重失真。

本脚本: 从标的元数据算出**每一只剩余标的的真实段数**，再按实测段吞吐推工期。
"""
import re, json, math, os
from datetime import datetime, timedelta
import pandas as pd

ROOT = r"F:\A-data"
LOG = os.path.join(ROOT, "_state", "run.log")
PROG = os.path.join(ROOT, "_state", "progress.json")
META = os.path.join(ROOT, "元数据", "全量标的_含退市.csv")
CAL = os.path.join(ROOT, "元数据", "交易日历.csv")
PQDIR = os.path.join(ROOT, "parquet", "1min")

DIR = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(DIR, "64_剩余工期精算.txt")

WORKERS = 8
FLOOR = "20090101"
DAYS_PER_CALL = 31

L = []
def w(s=""):
    L.append(str(s))
    print(s, flush=True)
    with open(OUT, "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")

w("=" * 92)
w(f"剩余工期精算   {datetime.now():%Y-%m-%d %H:%M:%S}")
w("=" * 92)

# ---- 交易日池(与拉取器同口径: <= 今天) ----
cal = pd.read_csv(CAL, dtype={"cal_date": str})
today = datetime.now().strftime("%Y%m%d")
days_all = sorted(d for d in cal[cal["is_open"] == 1]["cal_date"].astype(str) if d <= today)

stk = pd.read_csv(META, dtype=str)
stk["list_date"] = stk["list_date"].fillna("").astype(str)
stk["delist_date"] = stk["delist_date"].fillna("").astype(str)

# ---- 已完成集合(以磁盘文件为准, 与脚本一致的兜底口径) ----
done_files = set()
import glob
for p in glob.glob(os.path.join(PQDIR, "?????????.parquet")):
    done_files.add(os.path.basename(p)[:-8].replace("_", "."))
try:
    done_prog = set(json.load(open(PROG, encoding="utf-8")).get("done", []))
except Exception:
    done_prog = set()
done = done_files | done_prog

# ---- 逐只算段数 ----
rows = []
for r in stk.itertuples(index=False):
    code = r.ts_code
    if code in done_files:
        continue
    ld = max(str(r.list_date), FLOOR)
    days = [d for d in days_all if d >= ld]
    segs = math.ceil(len(days) / DAYS_PER_CALL) if days else 0
    # 2009前退市 => 段数为 0 且必然返回空
    pre2009_delist = bool(r.delist_date and r.delist_date < FLOOR)
    rows.append({
        "ts_code": code, "name": r.name,
        "list_date": r.list_date, "delist_date": r.delist_date,
        "days": len(days), "segs": segs,
        "空请求": pre2009_delist,
    })

df = pd.DataFrame(rows)
w("")
w(f"名册 {len(stk)} 只 | 磁盘已完成 {len(done_files)} 只 | 待拉 {len(df)} 只")
w("")

if df.empty:
    w("无待拉标的 —— 全量已完成")
    raise SystemExit

empty = df[df["空请求"]]
real = df[~df["空请求"]]
w(f"其中【2009 年前退市, 必然返回空】{len(empty)} 只 —— 只会浪费请求, 不会产出数据")
w(f"      真正需要拉取的              {len(real)} 只")
w("")

tot_segs = int(real["segs"].sum())
w(f"真实剩余段数合计  {tot_segs:,}")
w(f"  平均 {tot_segs/max(len(real),1):.1f} 段/只")
w("")
# 段数分布
bins = [(1,40),(41,60),(61,80),(81,100),(101,120),(121,140),(141,999)]
w("剩余标段数分布:")
for lo,hi in bins:
    n = int(((real["segs"]>=lo)&(real["segs"]<=hi)).sum())
    if n: w(f"   {lo:>3}~{hi:<3} 段: {n:>4} 只")
w("")
w("剩余标的样本(前 15):")
w(f"  {'代码':<11}{'名称':<12}{'上市':<10}{'退市':<10}{'交易日':>7}{'段数':>6}")
for r in real.head(15).itertuples(index=False):
    w(f"  {r.ts_code:<11}{str(r.name)[:10]:<12}{r.list_date:<10}{r.delist_date or '-':<10}{r.days:>7}{r.segs:>6}")

# ---- 实测段吞吐 ----
# 取本轮最后一条头部之后的成功记录
head_pat = re.compile(r"\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\]\s+标的 (\d+) \| 已完成 (\d+) \| 待拉 (\d+)")
ok_pat = re.compile(r"\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\]\s+\[(\d+)/(\d+)\]\s+(\S+)\s+([\d,]+)\s+\u884c")
lines = open(LOG, encoding="utf-8", errors="replace").read().splitlines()
last_head = -1; head = None
for i, ln in enumerate(lines):
    m = head_pat.search(ln)
    if m:
        last_head = i; head = m

oks = []
for ln in lines[last_head+1:]:
    m = ok_pat.search(ln)
    if m:
        t = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
        n = int(m.group(5).replace(",", ""))
        oks.append((t, math.ceil(n/241/31) if n > 0 else 0))

def rate_of(seq):
    if len(seq) < 2: return None
    sp = (seq[-1][0]-seq[0][0]).total_seconds()
    sg = sum(x[1] for x in seq)
    return sg/sp if sp > 0 and sg > 0 else None

w("")
w("-" * 92)
w("[按段吞吐推工期]")
w("-" * 92)
scenarios = [("全程均速", rate_of(oks)), ("近 200 只", rate_of(oks[-200:])), ("近 60 只", rate_of(oks[-60:]))]
for name, r in scenarios:
    if not r: continue
    mins = tot_segs / r / 60
    w(f"  {name:<10} {r*60:>6.1f} 段/分 -> 剩余 {mins/60:>5.1f} 小时, 预计完成 "
      f"{(datetime.now()+timedelta(minutes=mins)):%Y-%m-%d %H:%M}")
w("")
w("  说明: 全程均速受'标的构成'影响(昨夜多为小标的); 近 60 只更贴近当前 000xxx 老股,")
w("        但含少量空请求污染, 故真实工期落在两者之间。")
