# -*- coding: utf-8 -*-
"""bootstrap 状态速查"""
import os
import shutil

import psutil

found = [p.info["pid"] for p in psutil.process_iter(["pid", "name"])
         if "md_tools" in (p.info["name"] or "").lower()]
print("md_tools 进程:", found if found else "已退出!")
for pid in found:
    pm = psutil.Process(pid)
    mi = pm.memory_info()
    print(f"  RSS {mi.rss / 1024**3:.2f} GB  CPU {pm.cpu_percent(interval=1.0):.0f}%")

db = r"F:\A-data\minute_v2.duckdb"


def sz(p):
    return os.path.getsize(p) / 1024**3 if os.path.exists(p) else 0.0


print(f"业务库: {sz(db):.2f} GB | wal: {sz(db + '.wal'):.2f} GB")


def du(p):
    n = 0
    for r, _, fs in os.walk(p):
        for f in fs:
            try:
                n += os.path.getsize(os.path.join(r, f))
            except OSError:
                pass
    return n


print(f"_tmp 溢写: {du(r'F:/A-data/_tmp'):.2f} GB")
print(f"F 盘剩余: {shutil.disk_usage('F:/A-data').free / 1024**3:.0f} GB")
