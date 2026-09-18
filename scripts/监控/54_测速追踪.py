# -*- coding: utf-8 -*-
"""再次测速: 追踪服务端响应时间变化 (追加写入)"""
import os, time

for k in ["HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"]:
    os.environ.pop(k, None)

DIR = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(DIR, "54_测速追踪.txt")

TOKEN = "***REMOVED_SECRET***"
URL = "https://t.xiaodefa.top/"
import tushare as ts
pro = ts.pro_api(TOKEN)
pro._DataApi__http_url = URL

L = []
def w(s=""):
    L.append(str(s))

t_start = time.strftime("%Y-%m-%d %H:%M:%S")
w("=" * 84)
w(f"测速  {t_start}")
w("=" * 84)

# 轻量接口 3 次
w("")
w("[轻量接口 trade_cal]")
tc = []
for i in range(3):
    t0 = time.perf_counter()
    try:
        d = pro.trade_cal(exchange="SSE", start_date="20260901", end_date="20260913")
        el = time.perf_counter() - t0
        tc.append(el)
        w(f"    #{i+1}  {el:>7.2f}s  {len(d) if d is not None else 0} 行")
    except Exception as e:
        el = time.perf_counter() - t0
        tc.append(el)
        w(f"    #{i+1}  {el:>7.2f}s  [异常] {str(e)[:80]}")
    time.sleep(0.8)

# 分钟接口 3 次 (31 天小段)
w("")
w("[分钟接口 stk_mins 31天段]")
sm = []
for i in range(3):
    t0 = time.perf_counter()
    try:
        d = pro.stk_mins(ts_code="600519.SH", freq="1min",
                        start_date="2026-08-01 09:00:00", end_date="2026-08-31 15:00:00")
        el = time.perf_counter() - t0
        sm.append(el)
        w(f"    #{i+1}  {el:>7.2f}s  {len(d) if d is not None else 0} 行")
    except Exception as e:
        el = time.perf_counter() - t0
        sm.append(el)
        w(f"    #{i+1}  {el:>7.2f}s  [异常] {str(e)[:80]}")
    time.sleep(0.8)

# 分钟接口 (近期小段, 更接近真实单段)
w("")
w("[分钟接口 stk_mins 15天段]")
sm2 = []
for i in range(3):
    t0 = time.perf_counter()
    try:
        d = pro.stk_mins(ts_code="000001.SZ", freq="1min",
                        start_date="2026-08-18 09:00:00", end_date="2026-09-08 15:00:00")
        el = time.perf_counter() - t0
        sm2.append(el)
        w(f"    #{i+1}  {el:>7.2f}s  {len(d) if d is not None else 0} 行")
    except Exception as e:
        el = time.perf_counter() - t0
        sm2.append(el)
        w(f"    #{i+1}  {el:>7.2f}s  [异常] {str(e)[:80]}")
    time.sleep(0.8)

w("")
w("=" * 84)
w("[汇总]")
w("=" * 84)
if tc:
    w(f"  trade_cal   平均 {sum(tc)/len(tc):.2f}s   (min {min(tc):.2f} / max {max(tc):.2f})")
if sm:
    w(f"  stk_mins31d 平均 {sum(sm)/len(sm):.2f}s   (min {min(sm):.2f} / max {max(sm):.2f})")
if sm2:
    w(f"  stk_mins15d 平均 {sum(sm2)/len(sm2):.2f}s   (min {min(sm2):.2f} / max {max(sm2):.2f})")

avg_seg = sum(sm + sm2) / max(len(sm) + len(sm2), 1)
w("")
w(f"  综合单段均耗时 {avg_seg:.2f}s")
w(f"  单只(139段) = {avg_seg*139/60:.1f} 分钟")
w(f"  8并发理想 = {avg_seg*139/8/60:.2f} 分钟/只")
w(f"  剩余 5301 只 -> {5301*(avg_seg*139/8)/86400:.1f} 天")

# 追加到追踪文件
with open(OUT, "a", encoding="utf-8") as f:
    f.write("\n".join(L) + "\n")

print("done")
