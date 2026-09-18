# -*- coding: utf-8 -*-
"""bootstrap 阶段判定:表增长速率 / CPU 利用率 / 溢写文件消耗"""
import os
import time

import psutil

db = r"F:\A-data\minute_v2.duckdb"
tmp = r"F:\A-data\_tmp"


def sz(p):
    return os.path.getsize(p) / 1024**3 if os.path.exists(p) else 0.0


def tmp_stat():
    n, b = 0, 0
    for r, _, fs in os.walk(tmp):
        for f in fs:
            n += 1
            try:
                b += os.path.getsize(os.path.join(r, f))
            except OSError:
                pass
    return n, b / 1024**3


pids = [p.info["pid"] for p in psutil.process_iter(["pid", "name"])
        if "md_tools" in (p.info["name"] or "").lower()]
pm = psutil.Process(pids[0]) if pids else None

t0 = time.time()
a0, (n0, b0) = sz(db), tmp_stat()
if pm:
    pm.cpu_percent(interval=None)   # 重置
time.sleep(60)
a1, (n1, b1) = sz(db), tmp_stat()
dt = time.time() - t0
cpu = pm.cpu_percent(interval=None) if pm else 0

print(f"业务库: {a0:.2f} -> {a1:.2f} GB  (+{a1-a0:.2f} GB / {dt:.0f}s = {(a1-a0)/dt*60:.2f} GB/min)")
print(f"溢写: {n0} 文件 {b0:.0f} GB -> {n1} 文件 {b1:.0f} GB  (消耗 {(b0-b1)/dt*60:.0f} GB/min)")
print(f"CPU(60s 均值): {cpu:.0f}%  ({cpu/100:.2f} 核 / 6 核)")
print(f"RSS: {pm.memory_info().rss/1024**3:.2f} GB" if pm else "进程已退出")
