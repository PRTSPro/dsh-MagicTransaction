# -*- coding: utf-8 -*-
"""
T1d · 分钟备用通道(保底爬虫)
============================
主通道(腾讯网关)失效时的独立备用源,统一接口:
    fetch_m1(ts_code, dates) -> [(date8, HHMM, open, high, low, close, vol_手)]

通道:
    tencent  proxy.finance.qq.com mkline(主通道同款,独立函数便于降级)
    east     东财 push2his kline klt=1(独立第三方;有限速,1s/请求,勿并发)
两通道任一可用即保底成立;都挂 = 通道巡检报警(腾讯/东财全挂概率低)。

⚠️ 东财通道限制:近 5 个交易日 1min 数据(页取上限),覆盖沪深(北交所 secid=0 前缀部分可用)
用法:from 分钟备用通道 import fetch_m1_any
"""
_KNOWN_FLAGS = ()   # CLI 参数白名单（2026-09-30 审计 P0-2）

import os, time, threading

for k in ["HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"]:
    os.environ.pop(k, None)
import requests

_tls = threading.local()
_em_last = [0.0]


# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("分钟备用通道")


def _sess():
    if not hasattr(_tls, "s"):
        s = requests.Session()
        s.trust_env = False                 # 绕开 Windows 系统代理
        s.headers.update({"User-Agent": "Mozilla/5.0"})
        _tls.s = s
    return _tls.s


def _em_throttle():
    wait = 1.0 - (time.time() - _em_last[0])
    if wait > 0:
        time.sleep(wait)


def _tencent_m1(ts_code, dates):
    base = ts_code.split(".")[0]
    pfx = "sh" if base.startswith(("6", "9")) else "sz"
    r = _sess().get("https://proxy.finance.qq.com/ifzqgtimg/appstock/app/kline/mkline",
                    params={"param": f"{pfx}{base},m1,,800"}, timeout=20)
    bars = r.json().get("data", {}).get(f"{pfx}{base}", {}).get("m1") or []
    want = set(dates)
    return [(b[0][:8], b[0][8:], float(b[1]), float(b[3]), float(b[4]),
             float(b[2]), float(b[5])) for b in bars if b[0][:8] in want]


def _east_m1(ts_code, dates):
    """东财 1min:secid=1.600519(沪) / 0.000001(深);klt=1;近 5 日;限速 1s"""
    _em_throttle()
    base = ts_code.split(".")[0]
    secid = ("1." if base.startswith(("6", "9")) else "0.") + base
    r = _sess().get("https://push2his.eastmoney.com/api/qt/stock/kline/get",
                    params={"secid": secid, "klt": "1", "fqt": "0",
                            "fields1": "f1,f2,f3,f4,f5,f6",
                            "fields2": "f51,f52,f53,f54,f55,f56,f57",
                            "lmt": "1200", "end": "20500101"},
                    headers={"Referer": "https://quote.eastmoney.com/"}, timeout=20)
    kl = (r.json().get("data") or {}).get("klines") or []
    want = set(dates)
    out = []
    for line in kl:
        p = line.split(",")               # 时间,开,收,高,低,量(手),额
        d8 = p[0].replace("-", "").replace(" ", "").replace(":", "")[:8]
        hm = p[0][11:16].replace(":", "")
        if d8 in want:
            out.append((d8, hm, float(p[1]), float(p[3]), float(p[4]),
                        float(p[2]), float(p[5])))
    return out


CHANNELS = [("tencent", _tencent_m1), ("east", _east_m1)]


def fetch_m1_any(ts_code, dates):
    """主备依次尝试,返回 (channel, rows);全失败返回 (None, [])"""
    last_err = ""
    for name, fn in CHANNELS:
        for attempt in range(2):
            try:
                rows = fn(ts_code, dates)
                if rows:
                    return name, rows
            except Exception as e:
                last_err = f"{name}: {str(e)[:60]}"
                time.sleep(1)
    return None, []


if __name__ == "__main__":
    # CLI 守卫（2026-09-30 CLI 审计 P0-2）：-h/--help 打印用法退出 0；未知旗标 bad_args 退出 2
    # （此前既不认 --help、也不拦未知参数，传 --help 会直接执行主流程）
    import os as _os_cli, sys as _sys_cli
    _sys_cli.path.insert(0, _os_cli.path.dirname(_os_cli.path.dirname(_os_cli.path.abspath(__file__))))
    from _cli import guard_argv as _guard_argv
    _guard_argv(_KNOWN_FLAGS, __doc__, value_flags=(), command='分钟备用通道',
                allow_positional=True)
    import sys
    code = sys.argv[1] if len(sys.argv) > 1 else "600519.SH"
    day = sys.argv[2] if len(sys.argv) > 2 else "20260918"
    ch, rows = fetch_m1_any(code, [day])
    print(f"通道 {ch}: {len(rows)} 条" + (f", 首条 {rows[0]}" if rows else ""))

# 自然结束也要收尾（2026-10-12）：本脚本是**模块级**结构、末尾不调 sys.exit ⇒ 不收尾的话
# 每次运行都会被 atexit 记成"未收尾"（实测踩过）。rc=0 在正常路径恒成立。
_LOG.done(0)
