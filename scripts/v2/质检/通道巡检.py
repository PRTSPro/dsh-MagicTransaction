# -*- coding: utf-8 -*-
"""
⑭ 分钟数据通道巡检(保底体系的眼睛)
==================================
每日探活四通道,写 _state\分钟\通道健康.json;主通道(腾讯 m1)失活退出码 1。
用法:python 通道巡检.py          # 建议每日收盘后随日更链路运行
"""
# ── stdout/stderr 编码兜底（2026-09-30 CLI 审计 P0-1）─────────────────────────
# Windows 下 stdout 为管道/文件时 Python 按 locale(cp936) 编码，打印 ✓/✗/⚠ 会
# UnicodeEncodeError → rc=1 且 --json envelope 丢失（实测 5 例）。统一转 UTF-8。
import sys as _sys_enc
for _stream in (_sys_enc.stdout, _sys_enc.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
_KNOWN_FLAGS = ('--json',)   # CLI 参数白名单（2026-09-30 审计 P0-2）

import os, sys, json, time
from datetime import datetime

for k in ["HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"]:
    os.environ.pop(k, None)
sys.path.insert(0, r"E:\A-data\scripts\v2\落地")

OUT = r"E:\A-data\_state\分钟\通道健康.json"
TODAY = datetime.now().strftime("%Y%m%d")


def _last_trade_day():
    import pandas as pd
    # 🔴 2026-10-18（L-01）：改走**正本常量**（原为硬编码盘符；换盘后读不到日历会静默退化）
    _v2 = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    if _v2 not in sys.path:
        sys.path.insert(0, _v2)
    from 交易日历 import DEFAULT_PATH as _CAL
    cal = pd.read_csv(_CAL, dtype={"cal_date": str})
    days = sorted(cal[cal["is_open"] == 1]["cal_date"].astype(str))
    return [d for d in days if d < TODAY][-1]


def probe_tencent():
    from 分钟备用通道 import _tencent_m1
    d = _last_trade_day()
    rows = _tencent_m1("600519.SH", [d])
    return {"ok": len(rows) > 0, "detail": f"{d} {len(rows)} 条"}


def probe_east():
    from 分钟备用通道 import _east_m1
    d = _last_trade_day()
    for _ in range(2):                  # 东财住宅 IP 间歇风控,重试一次
        rows = _east_m1("600519.SH", [d])
        if rows:
            return {"ok": True, "detail": f"{d} {len(rows)} 条"}
        time.sleep(3)
    return {"ok": False, "detail": f"{d} 0 条"}


def probe_tdx_bars():
    from tdxpy.hq import TdxHq_API
    api = TdxHq_API()
    api.connect("119.97.185.59", 7709)
    bars = api.get_security_bars(7, 1, "600519", 0, 10)
    api.disconnect()
    n = len(bars) if bars else 0
    return {"ok": n > 0, "detail": f"{n} 根(2026-09 起协议失效观察中)"}


def probe_xdxr():
    from tdxpy.hq import TdxHq_API
    api = TdxHq_API()
    api.connect("119.97.185.59", 7709)
    d = api.get_xdxr_info(1, "600519")
    api.disconnect()
    return {"ok": bool(d), "detail": f"{len(d) if d else 0} 条事件"}


def probe_factor_proxy():
    """复权因子代理(t.xiaodefa.top)——因子日更唯一通道,此前无人探活
    (2026-09-26 审查 P0-8:代理失活 → 新交易日因子断供 → build-biz 静默丢行)"""
    from pathlib import Path
    import tushare as ts
    tok_p = Path(r"E:\A-data\tushare_token.local")
    tok = tok_p.read_text(encoding="utf-8").strip() if tok_p.exists() else ""
    if not tok:
        return {"ok": False, "detail": "无 token(tushare_token.local)"}
    d = _last_trade_day()
    p = ts.pro_api(tok)
    p._DataApi__http_url = "https://t.xiaodefa.top/"
    df = p.adj_factor(ts_code="600519.SH", trade_date=d)
    n = len(df) if df is not None else 0
    return {"ok": n > 0, "detail": f"{d} {n} 条"}


PROBES = [("tencent_m1", probe_tencent), ("east_m1", probe_east),
          ("tdx_bars", probe_tdx_bars), ("tdx_xdxr", probe_xdxr),
          ("factor_proxy", probe_factor_proxy)]


# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("通道巡检")
_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）


def main():
    result, primary_alive = {}, False
    for name, fn in PROBES:
        try:
            r = fn()
        except Exception as e:
            r = {"ok": False, "detail": str(e)[:80]}
        result[name] = r
        if name == "tencent_m1":
            primary_alive = r["ok"]
        print(f"  {name:12s} {'✓' if r['ok'] else '✗'} {r['detail']}", flush=True)
    result["_meta"] = {"checked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                       "primary_alive": primary_alive}
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump(result, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"主通道({'腾讯 m1'})" + ("存活 ✓" if primary_alive else "失活 ✗ → 启用备用通道,检查巡检详情"))
    if "--json" in sys.argv:
        env = {"schema": 1, "ok": primary_alive, "command": "通道巡检",
               "data": {"probes": {k: v for k, v in result.items() if k != "_meta"},
                        "primary_alive": primary_alive,
                        "checked_at": result["_meta"]["checked_at"]}}
        print(json.dumps(env))
    sys.exit(0 if primary_alive else 1)


if __name__ == "__main__":
    # CLI 守卫（2026-09-30 CLI 审计 P0-2）：-h/--help 打印用法退出 0；未知旗标 bad_args 退出 2
    # （此前既不认 --help、也不拦未知参数，传 --help 会直接执行主流程）
    import os as _os_cli, sys as _sys_cli
    _sys_cli.path.insert(0, _os_cli.path.dirname(_os_cli.path.dirname(_os_cli.path.abspath(__file__))))
    from _cli import guard_argv as _guard_argv
    _guard_argv(_KNOWN_FLAGS, __doc__, value_flags=(), command='通道巡检',
                allow_positional=False)
    _LOG.run(main)