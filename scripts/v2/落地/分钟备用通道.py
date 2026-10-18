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

# ── 原始层（2026-10-18 接入，`原始层接入` 清单第 6 条）─────────────────────────
# 主源 `分钟腾讯日更.py` 已接原始层，但**走备用通道的那部分数据此前一行留档都没有**。
# ⚠️ 必须放在上面那行 `sys.path.insert(scripts\v2)` **之后** —— 我第一版放在 `_em_last` 后面，
#    那时 sys.path 还没插、`import 原始层` 直接失败 ⇒ `_RAW_OK=False` ⇒ 而 `_raw_land` 是 fail-open
#    的「静默 return」⇒ **改了代码却一个文件都没落、也不报错**（本轮实测踩到，靠"落盘数为 0"才发现）。
#    所以这里额外：import 失败时**在加载期就打一行警告**，让"没接上"可见，而不是等对拍。
try:
    import 原始层 as _RAW                                   # noqa: E402
    from 原始层 import DOMAINS as _RAW_DOMAINS              # noqa: E402
    # 域没登记 ⇒ 不落（照抄 `指数日线腾讯`/`复权因子xdxr` 的同款防护：防"以为落了、其实抛错被吞"）
    _RAW_OK = "ashare_minute" in _RAW_DOMAINS
except Exception as _e_raw:                                 # noqa: BLE001
    _RAW = None
    _RAW_OK = False
    print(f"[WARN] 原始层未接上：{type(_e_raw).__name__}: {_e_raw}"
          f"（备用通道数据将不留档，但取数继续）", flush=True)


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


def _raw_land(ts_code, content, days, src):
    """把备源响应的**原样字节**落进原始层（域 `ashare_minute`），ident 带 `_bak_<src>` 前缀。

    🔴 为什么必须（2026-10-18，`原始层接入` 清单第 6 条）：主源 `分钟腾讯日更.py` 已接原始层，
    但**走备用通道的那部分数据一行留档都没有** ⇒ 备源解析口径一旦出错，那部分数据无法重放，
    而主源的留档**盖不住**它（那是另一条 URL/另一种 JSON 结构）。
    ident 加 `_bak_<src>` 前缀是为了**不覆盖主源同名文件**（主源 ident = 裸 `ts_code`）。
    fail-open：写失败只告警、不阻断取数（缺口由门禁「原始层质检」与凌晨补拉兜）。
    """
    if not _RAW_OK or content is None or not days:
        return
    for d in sorted(days):
        try:
            _RAW.write("ashare_minute", f"{d[:4]}-{d[4:6]}-{d[6:8]}", f"{ts_code}_bak_{src}", content,
                       url="https://proxy.finance.qq.com/ifzqgtimg/appstock/app/kline/mkline"
                           if src == "tx" else
                           "https://push2his.eastmoney.com/api/qt/stock/kline/get",
                       note=f"分钟备用通道响应（src={src}；主源 = 分钟腾讯日更）")
        except Exception as e:                             # noqa: BLE001
            print(f"  ⚠️ 原始层写失败 {ts_code}@{d}/{src}：{type(e).__name__}: {e}"
                  f"（已继续取数）", flush=True)


def _tencent_m1(ts_code, dates):
    base = ts_code.split(".")[0]
    pfx = "sh" if base.startswith(("6", "9")) else "sz"
    r = _sess().get("https://proxy.finance.qq.com/ifzqgtimg/appstock/app/kline/mkline",
                    params={"param": f"{pfx}{base},m1,,800"}, timeout=20)
    _body = r.content                                       # 原始层：先留源字节再解析
    bars = r.json().get("data", {}).get(f"{pfx}{base}", {}).get("m1") or []
    _raw_land(ts_code, _body, {b[0][:8] for b in bars}, "tx")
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
    _raw_land(ts_code, r.content, {t[0] for t in out}, "em")   # 原始层：只落**该日真有线**的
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
