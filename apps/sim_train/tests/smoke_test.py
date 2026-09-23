r"""端到端冒烟测试：建会话 → 推进 → 防前视 → 买入 → T+1 → 卖出 → 结算 → 重练 → 持久化

v0.2 追加：停牌/涨跌停不可成交（含真实样本集成）、finish 终态锁、会话删除、尝试对比报表。
v0.3 追加：渲染原语（显示宽度/表格）、--json 机器接口契约、TUI 面板无头驱动。
v0.5 追加：一致性（rev/CAS/跨进程锁）、安全（Web 令牌鉴权）、Agent 感知（watch 推送）。

运行：F:\A-data\.venv\Scripts\python.exe apps/sim_train/tests/smoke_test.py
（数据目录指向临时目录，不污染真实训练记录）
"""
import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


# 沙箱改为 workspace-write 后，%TEMP% 里无法再建子目录（WinError 5）→ 测试数据放工作区内（data/ 已忽略）
TMP = str(Path(__file__).resolve().parents[1] / "data" / "smoketest")
shutil.rmtree(TMP, ignore_errors=True)
os.makedirs(TMP, exist_ok=True)
os.environ["SIM_TRAIN_DATA"] = TMP
APPS = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(APPS))

import duckdb  # noqa: E402

from sim_train import Session, SimConfig, errors  # noqa: E402
from sim_train import render, views  # noqa: E402
from sim_train.config import DEFAULT_FEES, DEFAULT_RULES  # noqa: E402
from sim_train.rules import bar_flags, block_reason, limit_pct  # noqa: E402

CODE, START, END = "600519.SH", "2024-06-03", "2024-06-28"
checks = []


def ok(name, cond, extra=""):
    checks.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + (f"  [{extra}]" if extra else ""))


def expect_error(name, fn, needle=""):
    try:
        fn()
    except ValueError as e:
        ok(name, needle in str(e), str(e))
        return
    ok(name, False, "未抛 ValueError")


def run_cli(*args, data_dir=None):
    env = {**os.environ, "SIM_TRAIN_DATA": data_dir or TMP, "PYTHONIOENCODING": "utf-8"}
    return subprocess.run([sys.executable, "-m", "sim_train", *args], cwd=str(APPS),
                          env=env, capture_output=True, text=True, encoding="utf-8")


# ================= 一、交易约束纯函数 =================
ok("限幅：主板 10%", limit_pct("600519.SH", "主板") == 0.10)
ok("限幅：创业板 20%", limit_pct("300750.SZ", "创业板") == 0.20)
ok("限幅：科创板 20%（按代码推断）", limit_pct("688981.SH") == 0.20)
ok("限幅：北交所 30%（按代码推断）", limit_pct("920002.BJ") == 0.30)
ok("标签：停牌", bar_flags({"vol": 0, "close": 10.0}) == ["停牌"])
ok("标签：涨停", bar_flags({"vol": 100, "close": 11.0}, prev_close=10.0, limit=0.10) == ["涨停"])
ok("标签：跌停", bar_flags({"vol": 100, "close": 9.0}, prev_close=10.0, limit=0.10) == ["跌停"])
ok("涨停：可卖不可买", bool(block_reason("buy", ["涨停"])) and not block_reason("sell", ["涨停"]))
ok("跌停：可买不可卖", bool(block_reason("sell", ["跌停"])) and not block_reason("buy", ["跌停"]))
ok("停牌：买卖都不可", bool(block_reason("buy", ["停牌"])) and bool(block_reason("sell", ["停牌"])))

# ================= 二、渲染原语（v0.3） =================
ok("显示宽度：中文算 2", render.disp_width("会话") == 4 and render.disp_width("ab") == 2)
ok("补位：中文列补到目标宽", render.disp_width(render.pad("名称", 10)) == 10)
ok("ANSI 不参与测宽", render.disp_width("\033[31m红色\033[0m") == 4)
_t = render.table(["名称", "值"], [["甲", "1"], ["abc", "22"]])
_lines = _t.splitlines()
ok("表格：行数 = 边框3 + 表头1 + 数据2", len(_lines) == 6, str(len(_lines)))
ok("表格：各行显示宽度一致", len({render.disp_width(x) for x in _lines}) == 1,
   str(sorted({render.disp_width(x) for x in _lines})))
ok("截断：按显示宽度不超限", render.disp_width(render.truncate("很长的中文标题内容", 8)) <= 8)
ok("数值格式：千分位/百分号/亿", render.fmt_money(1234567.891) == "1,234,567.89"
   and render.fmt_pct(0.0123) == "+1.23%" and render.fmt_vol(2.5e8) == "2.50亿")

# ================= 三、基准数据与真实样本 =================
con = duckdb.connect(r"F:\A-data\minute_v2.duckdb", read_only=True)
con.execute("PRAGMA preserve_insertion_order=false")
base = con.execute(
    "SELECT CAST(trade_date AS VARCHAR), close FROM day_adj "
    "WHERE ts_code = ? AND trade_date BETWEEN ? AND ? ORDER BY trade_date",
    [CODE, date.fromisoformat(START), date.fromisoformat(END)]).fetchall()
ok("基准数据可用", len(base) >= 7, f"{len(base)} 根")

LIM_SAMPLE = con.execute("""
    WITH t AS (
      SELECT ts_code, trade_date, close, vol,
             lag(close) OVER (PARTITION BY ts_code ORDER BY trade_date) AS pc
      FROM day_adj
      WHERE trade_date BETWEEN DATE '2024-01-01' AND DATE '2024-12-31'
        AND (ts_code LIKE '600%' OR ts_code LIKE '601%' OR ts_code LIKE '603%'
             OR ts_code LIKE '000%' OR ts_code LIKE '001%' OR ts_code LIKE '002%'))
    SELECT ts_code, trade_date FROM t
    WHERE pc IS NOT NULL AND vol > 0 AND close / pc - 1 >= 0.098
    ORDER BY trade_date LIMIT 1""").fetchone()

SUS_SAMPLE = con.execute("""
    WITH t AS (
      SELECT ts_code, trade_date, vol,
             lag(vol) OVER (PARTITION BY ts_code ORDER BY trade_date) AS pv
      FROM day_adj WHERE trade_date BETWEEN DATE '2024-01-01' AND DATE '2024-12-31')
    SELECT ts_code, trade_date FROM t
    WHERE vol = 0 AND pv > 0 ORDER BY trade_date LIMIT 1""").fetchone()
con.close()

# ================= 四、核心链路（原 18 项） =================
CAP = 2_000_000
s = Session.create("smoke", SimConfig(CODE, "day", START, END, CAP))
ok("初始状态", s.state["clock"] is None and s.state["revealed"] == 0)

bars = s.next(5)
ok("推进 5 根", len(bars) == 5 and s.state["revealed"] == 5)
ok("时钟=第 5 根", str(bars[-1]["time"]) == base[4][0],
   f"{bars[-1]['time']} vs {base[4][0]}")

md = s.md
vis = md.bars(CODE, "day", asof=s.clock_dt(), start=START)
ok("防前视：只能看到 5 根", len(vis) == 5, f"{len(vis)}")
ok("防前视：时间不超过时钟", all(str(b["time"]) <= str(s.clock_dt()) for b in vis))
nxt = md.next_bar(CODE, "day", after=s.clock_dt())
ok("下一根严格晚于时钟", nxt is not None and str(nxt["time"]) > str(s.clock_dt()))

close5 = float(base[4][1])
tr = s.buy(100)
exp_eff = close5 * (1 + DEFAULT_FEES["slippage_bp"] / 10000)
comm = max(exp_eff * 100 * DEFAULT_FEES["commission_rate"], DEFAULT_FEES["min_commission"])
ok("买入价 = 收盘×(1+滑点)", abs(tr["price"] - round(exp_eff, 4)) < 1e-9,
   f"{tr['price']} vs {exp_eff}")
ok("现金扣减正确", abs(s._pf().cash - (CAP - exp_eff * 100 - comm)) < 0.01)
ok("T+1 当日不可卖", s._pf().position(CODE).sellable(s.clock_dt()) == 0)
expect_error("当日卖出被拒", lambda: s.sell(100))

s.next(1)
ok("次日可卖", s._pf().position(CODE).sellable(s.clock_dt()) == 100)
close6 = float(base[5][1])
tr2 = s.sell(100)
exp_eff2 = close6 * (1 - DEFAULT_FEES["slippage_bp"] / 10000)
ok("卖出价 = 收盘×(1-滑点)", abs(tr2["price"] - round(exp_eff2, 4)) < 1e-9)
ok("持仓归零", s._pf().position(CODE).qty == 0)

r = s.finish()
ok("结算字段", r["trades"] == 2 and r["round_trips"] == 1 and r["bars"] == 6,
   f"trades={r['trades']}")
ok("结算入历史", len(s.state["history"]) == 1)

s.replay()
ok("重练重置", s.state["attempt"] == 2 and s.state["clock"] is None
   and s._pf().cash == CAP, f"attempt={s.state['attempt']}")

s2 = Session.load("smoke")
ok("持久化 round-trip", s2.state["attempt"] == 2 and s2.cfg.code == CODE)
s2.close()

# ================= 五、finish 终态锁 =================
s3 = Session.create("smoke_lock", SimConfig(CODE, "day", START, END, CAP))
s3.next(3)
r_l = s3.finish()
expect_error("结算后禁止推进", lambda: s3.next(1), "已结算")
expect_error("结算后禁止买入", lambda: s3.buy(100), "已结算")
expect_error("结算后禁止卖出", lambda: s3.sell(100), "已结算")
ok("重复 finish 幂等", s3.finish() == r_l)
s3.replay()
ok("replay 解除终态锁", s3.finished is False and s3.state["attempt"] == 2)
s3.next(1)
ok("重练后可继续推进", s3.state["revealed"] == 1)

# ================= 六、尝试对比报表 =================
rows = s3.report_rows()
ok("报表：已结算 + 进行中两行",
   len(rows) == 2 and rows[0]["attempt"] == 1 and rows[1]["live"] is True,
   f"{[(r['attempt'], r['live']) for r in rows]}")
ok("报表：字段齐全", all(k in rows[0] for k in
   ("return", "buy_hold", "excess", "mdd", "win_rate", "fees", "finished_at")))
ok("报表视图：表头与数据行齐", views.report_view(rows).count("\n") >= 5)

# ================= 七、会话删除与参数校验 =================
ok("列表含 smoke_lock", "smoke_lock" in Session.list_sessions())
Session.create("smoke_del", SimConfig(CODE, "day", START, END, CAP))
ok("新建会话成为当前", Session.current_name() == "smoke_del")
Session.delete("smoke_del")
ok("删除会话", "smoke_del" not in Session.list_sessions())
ok("删除当前会话后 current 清空", Session.current_name() is None)
expect_error("start>end 被拒",
             lambda: Session.create("smoke_bad", SimConfig(CODE, "day", END, START, CAP)),
             "晚于")

# ================= 八、真实样本：停牌 / 涨停 =================
if LIM_SAMPLE:
    c, d = LIM_SAMPLE
    st = (d - timedelta(days=10)).isoformat()
    s_lim = Session.create("smoke_limit", SimConfig(c, "day", st, d.isoformat(), 1e8))
    s_lim.next(30)
    ok("涨停样本推进到目标日", str(s_lim.state["clock"]) == d.isoformat(), f"{c} {d}")
    ok("涨停样本带涨停标签", "涨停" in s_lim.status()["flags"])
    expect_error("涨停封板买入被拒", lambda: s_lim.buy(100), "涨停")
    s_lim2 = Session.create("smoke_limit_off", SimConfig(
        c, "day", st, d.isoformat(), 1e8, rules={**DEFAULT_RULES, "limit": False}))
    s_lim2.next(30)
    tr_lim = s_lim2.buy(100)
    ok("关闭限价约束后可买入", tr_lim["side"] == "buy" and tr_lim["qty"] == 100)
    s_lim.close()
    s_lim2.close()
else:
    ok("涨停样本可用", False, "未找到 2024 年主板涨停样本")

if SUS_SAMPLE:
    c, d = SUS_SAMPLE
    st = (d - timedelta(days=10)).isoformat()
    s_sus = Session.create("smoke_sus", SimConfig(c, "day", st, d.isoformat(), 1e8))
    s_sus.next(30)
    ok("停牌样本推进到目标日", str(s_sus.state["clock"]) == d.isoformat(), f"{c} {d}")
    ok("停牌样本带停牌标签", "停牌" in s_sus.status()["flags"])
    expect_error("零成交（停牌）买入被拒", lambda: s_sus.buy(100), "停牌")
    s_sus_off = Session.create("smoke_sus_off", SimConfig(
        c, "day", st, d.isoformat(), 1e8,
        rules={**DEFAULT_RULES, "zero_vol": False, "limit": False}))
    s_sus_off.next(30)
    tr_sus = s_sus_off.buy(100)
    ok("关闭停牌约束后可买入", tr_sus["side"] == "buy")
    s_sus.close()
    s_sus_off.close()
else:
    ok("停牌样本可用", False, "未找到 2024 年「前一日有量、当日零成交」样本")

# ================= 九、--json 机器接口契约（v0.3） =================
r_list = run_cli("list", "--json")
try:
    p_list = json.loads(r_list.stdout)
    ok("--json：list 契约", p_list["schema"] == 1 and p_list["ok"] is True
       and p_list["command"] == "list" and isinstance(p_list["data"]["sessions"], list))
except Exception as e:
    ok("--json：list 契约", False, f"{type(e).__name__}: {e}")

r_bad = run_cli("status", "--json", "--name", "不存在的会话")
try:
    p_bad = json.loads(r_bad.stdout)
    ok("--json：错误契约（code/exit）",
       p_bad["ok"] is False and p_bad["error"]["code"] == "not_found" and r_bad.returncode == 1,
       f"code={p_bad['error']['code']} exit={r_bad.returncode}")
except Exception as e:
    ok("--json：错误契约（code/exit）", False, f"{type(e).__name__}: {e}")

r_ns = run_cli("status", "--json", data_dir=os.path.join(TMP, "empty_data"))
try:
    p_ns = json.loads(r_ns.stdout)
    ok("--json：无会话错误码", p_ns["error"]["code"] == "no_session", p_ns["error"]["code"])
except Exception as e:
    ok("--json：无会话错误码", False, f"{type(e).__name__}: {e}")

r_ba = run_cli("buy", "--json")
try:
    p_ba = json.loads(r_ba.stdout)
    ok("--json：缺参错误码", p_ba["error"]["code"] == "bad_args", p_ba["error"]["code"])
except Exception as e:
    ok("--json：缺参错误码", False, f"{type(e).__name__}: {e}")

r_txt = run_cli("list")
ok("默认输出为表格（含边框）", "┌" in r_txt.stdout and "简称" in r_txt.stdout)
ok("--json 输出无表格噪声", "┌" not in r_list.stdout)

rev_now = Session.load("smoke").rev
r_ir = run_cli("next", "--json", "--name", "smoke", "--if-rev", str(rev_now + 500), "-n", "1")
try:
    p_ir = json.loads(r_ir.stdout)
    ok("--if-rev：过期 rev → conflict + 退出 1",
       p_ir["ok"] is False and p_ir["error"]["code"] == "conflict" and r_ir.returncode == 1,
       f"code={p_ir['error']['code']} exit={r_ir.returncode}")
except Exception as e:
    ok("--if-rev：过期 rev → conflict + 退出 1", False, f"{type(e).__name__}: {e}")
ok("--if-rev：过期时不写盘", Session.load("smoke").rev == rev_now, "rev 未变")
r_ir2 = run_cli("next", "--json", "--name", "smoke", "--if-rev", str(rev_now), "-n", "1")
p_ir2 = json.loads(r_ir2.stdout)
ok("--if-rev：正确 rev 放行且 rev+1",
   p_ir2["ok"] is True and p_ir2["data"]["status"]["rev"] == rev_now + 1 and r_ir2.returncode == 0,
   f"rev {rev_now} → {p_ir2['data']['status']['rev']}")

# ================= 十、TUI 面板（无头驱动，v0.3） =================
try:
    import textual  # noqa: F401
    from sim_train.tui import SimTrainApp
    HAVE_TUI = True
except ImportError as e:
    HAVE_TUI = False
    TUI_ERR = str(e)

if HAVE_TUI:
    async def tui_run():
        s_t = Session.create("smoke_tui", SimConfig(CODE, "day", START, END, CAP))
        app = SimTrainApp(s_t)
        out = {}
        async with app.run_test(size=(120, 42)) as pilot:
            await pilot.pause()
            app.run_command("n 5")
            await pilot.pause()
            out["bars"] = app.query_one("#bars").row_count
            app.run_command("b 100")
            await pilot.pause()
            out["qty"] = s_t.status()["qty"]
            app.run_command("f")
            await pilot.pause()
            out["finished"] = s_t.finished
            app.run_command("r")
            await pilot.pause()
            out["attempt"] = s_t.state["attempt"]
            app.run_command("zzz")      # 未知命令不应崩
            await pilot.pause()
            app.run_command("b")        # 缺参数不应崩
            await pilot.pause()
            out["survived"] = True
        return out

    res = asyncio.run(tui_run())
    ok("TUI：推进后 K 线面板 5 行", res["bars"] == 5, str(res["bars"]))
    ok("TUI：买入生效", res["qty"] == 100, str(res["qty"]))
    ok("TUI：结算生效", res["finished"] is True)
    ok("TUI：重练后 attempt=2", res["attempt"] == 2, str(res["attempt"]))
    ok("TUI：错误命令不崩", res["survived"] is True)
else:
    ok("TUI：textual 可用", False, TUI_ERR)

# ================= 十一、滚动安全控制台（v0.3.1） =================
from sim_train import console  # noqa: E402

s_c = Session.create("smoke_console", SimConfig(CODE, "day", START, END, CAP))
_p = views.Palette(False)
msg, _extra = console.dispatch(s_c, "n 5", _p)
ok("控制台：n 5 推进", "推进 5 根" in msg, msg)
msg, _extra = console.dispatch(s_c, "b 100", _p)
ok("控制台：b 100 买入", "买入 100 股" in msg, msg)
msg, _extra = console.dispatch(s_c, "f", _p)
ok("控制台：f 结算", "结算（第 1 次）" in msg, msg)
msg, extra = console.dispatch(s_c, "rep", _p)
ok("控制台：rep 报表", extra is not None and "尝试对比" in msg)
try:
    console.dispatch(s_c, "zzz", _p)
    ok("控制台：未知命令被拒", False)
except ValueError as e:
    ok("控制台：未知命令被拒", "未知命令" in str(e), str(e))
try:
    console.dispatch(s_c, "b", _p)
    ok("控制台：缺参被拒", False)
except ValueError as e:
    ok("控制台：缺参被拒", "缺少参数" in str(e), str(e))
_panel = console.panel(s_c, _p)
ok("控制台：面板块自洽（状态 + K 线）", "会话 smoke_console" in _panel and "K 线" in _panel)
ok("控制台：面板 K 线块是蜡烛图", "│" in _panel and ("▓" in _panel or "█" in _panel),
   "面板缺蜡烛图字符")
_cand = console.dispatch(s_c, "k 10", _p)[1]
ok("控制台：k 命令渲染蜡烛图",
   _cand is not None and "K 线蜡烛图" in _cand and "▓" in _cand, str(_cand)[:60])
_cand2 = console.dispatch(s_c, "bars 10", _p)[1]
ok("控制台：bars 仍是表格（数值）", _cand2 is not None and "开" in _cand2 and "高" in _cand2,
   str(_cand2)[:60])
_cv_msg, _cv_txt = console.dispatch(s_c, f"cv {CODE},600593.SH day 20240102", _p)
ok("控制台：cv 净值对比（图 + 对比表 + 相对强弱）",
   "净值曲线对比" in _cv_txt and "相对强弱" in _cv_txt and "最大回撤" in _cv_txt,
   str(_cv_msg))
try:
    console.dispatch(s_c, "cv", _p)
    ok("控制台：cv 缺参被拒", False)
except ValueError as e:
    ok("控制台：cv 缺参被拒", "需要代码" in str(e), str(e))
s_c.close()

# ---------- 净值曲线对比（curve，2026-09-22 新增） ----------
r_cv = run_cli("curve", "-c", f"{CODE},600593.SH", "-s", "20240102", "-e", "20240131",
               "--smooth", "0")
ok("curve：人读含曲线/图例/相对强弱",
   "净值曲线对比" in r_cv.stdout and "相对强弱" in r_cv.stdout and "└" in r_cv.stdout,
   r_cv.stdout[:50])
r_cvj = run_cli("curve", "-c", f"{CODE},600593.SH", "-s", "20240102", "-e", "20240131", "--json")
try:
    p_cvj = json.loads(r_cvj.stdout)
    ok("curve：--json 契约（2 序列 + 点集 + 简称）",
       p_cvj["schema"] == 1 and p_cvj["ok"] and p_cvj["command"] == "curve"
       and len(p_cvj["data"]["series"]) == 2
       and all(s["points"] and s["name"] for s in p_cvj["data"]["series"]),
       str([(s["code"], len(s["points"])) for s in p_cvj["data"]["series"]]))
except Exception as e:
    ok("curve：--json 契约（2 序列 + 点集 + 简称）", False, f"{type(e).__name__}: {e}")
p_dd = json.loads(run_cli("curve", "-c", f"{CODE},{CODE},600593.SH",
                          "-s", "20240102", "--json").stdout)
ok("curve：重复代码去重", len(p_dd["data"]["series"]) == 2, str(len(p_dd["data"]["series"])))
r_bad = run_cli("curve", "-c", "999999.SZ", "-s", "20240102")
ok("curve：无数据区间报错/跳过", r_bad.returncode != 0
   or "无数据" in (r_bad.stdout + r_bad.stderr), f"rc={r_bad.returncode}")

# ================= 十二、结算守卫与 Web 控制台（v0.3.2） =================
s_e = Session.create("smoke_empty", SimConfig(CODE, "day", START, END, CAP))
expect_error("未推进即结算被拒", lambda: s_e.finish(), "尚未推进")
prev_e = s_e.replay()
ok("未推进重练不产生结算记录",
   prev_e.get("settled") is False and len(s_e.state["history"]) == 0
   and s_e.state["attempt"] == 2,
   f"settled={prev_e.get('settled')} attempt={s_e.state['attempt']}")
s_e.next(2)
r_e = s_e.finish()
ok("推进后可正常结算", r_e["bars"] == 2 and len(s_e.state["history"]) == 1)
s_e.close()

# ---------- 一致性：rev / CAS / 跨进程锁（v0.5.0） ----------
s_r = Session.create("smoke_rev", SimConfig(CODE, "day", START, END, CAP))
ok("rev：新建会话为 1", s_r.rev == 1, str(s_r.rev))
s_r.next(2)
ok("rev：每次落盘 +1", s_r.rev == 2, str(s_r.rev))
ok("rev：重新加载读到同一版本", Session.load("smoke_rev").rev == 2)
ok("rev：status 带 rev", s_r.status()["rev"] == 2)

A = Session.load("smoke_rev")
B = Session.load("smoke_rev")
A.next(1)
try:
    B.next(1)
    ok("rev：并发写被 CAS 拒绝", False, "旧句柄竟然写成功（丢失更新）")
except errors.ConflictError as e:
    ok("rev：并发写被 CAS 拒绝", e.code == "conflict", e.code)
ok("rev：盘上未被旧句柄覆盖", Session.load("smoke_rev").rev == A.rev, f"rev={A.rev}")
F = Session.load("smoke_rev")
F.check_rev(F.rev)
ok("rev：前置校验放行正确版本", True)
try:
    F.check_rev(F.rev - 1)
    ok("rev：前置校验拒绝陈旧版本", False, "陈旧 rev 竟然通过")
except errors.ConflictError as e:
    ok("rev：前置校验拒绝陈旧版本", e.code == "conflict", e.code)
D = Session.load("smoke_rev")
Session.delete("smoke_rev")
try:
    D.next(1)
    ok("rev：已删除会话不可复活", False, "删除后旧句柄仍写入")
except errors.ConflictError as e:
    ok("rev：已删除会话不可复活", e.code == "conflict", e.code)

# 同进程双线程：barrier 保证两边都先 load 再写 → 恰好一个成功
import threading  # noqa: E402

Session.create("smoke_conc", SimConfig(CODE, "day", START, END, CAP))
bar = threading.Barrier(2)
conc = {"ok": 0, "conflict": 0}


def _race():
    s = Session.load("smoke_conc")
    bar.wait()
    try:
        s.next(1)
        conc["ok"] += 1
    except errors.ConflictError:
        conc["conflict"] += 1


_th = [threading.Thread(target=_race) for _ in range(2)]
for t in _th:
    t.start()
for t in _th:
    t.join()
ok("并发：两线程同时写恰好一成功一冲突", conc == {"ok": 1, "conflict": 1}, str(conc))
ok("并发：最终 rev 只 +1", Session.load("smoke_conc").rev == 2, str(Session.load("smoke_conc").rev))

# 跨进程：文件锁保证 read-modify-write 不丢（不加锁的对照见工作区记录：8×50 只到 224）
import time  # noqa: E402

CNT = Path(TMP) / "cnt.txt"
CHILD = Path(TMP) / "lock_child.py"
CHILD.write_text(
    "import sys\n"
    "sys.path.insert(0, r'%s')\n"
    "import os\n"
    "os.environ['SIM_TRAIN_DATA'] = sys.argv[2]\n"
    "from sim_train import locking\n"
    "p = sys.argv[1]\n"
    "for _ in range(25):\n"
    "    with locking.exclusive('sessions'):\n"
    "        v = int(open(p).read())\n"
    "        open(p, 'w').write(str(v + 1))\n" % str(APPS).replace("\\", "/"),
    encoding="utf-8")
CNT.write_text("0", encoding="utf-8")
_env_c = {**os.environ, "SIM_TRAIN_DATA": TMP}
_ps = [subprocess.Popen([sys.executable, str(CHILD), str(CNT), TMP], env=_env_c,
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for _ in range(4)]
for p in _ps:
    p.wait()
ok("跨进程锁：4 进程 × 25 次读改写 = 100", CNT.read_text(encoding="utf-8") == "100",
   CNT.read_text(encoding="utf-8"))

# ---------- Web 控制台：令牌 + rev 冲突（v0.5.0） ----------
import urllib.error  # noqa: E402
import urllib.request  # noqa: E402
from sim_train.web import make_server  # noqa: E402

from sim_train import auth  # noqa: E402
from sim_train import journal as journal_mod  # noqa: E402
from sim_train.web import _Handler  # noqa: E402

journal_mod.JOURNAL = Path(TMP) / "journal.jsonl"
TOKEN = auth.ensure_token()
ok("令牌：32 位十六进制", len(TOKEN) == 32 and all(c in "0123456789abcdef" for c in TOKEN))
ok("令牌：掩码不泄露全量", auth.mask(TOKEN) != TOKEN and TOKEN[:4] in auth.mask(TOKEN))
ok("令牌：常量时间比较可用", auth.verify(TOKEN) and not auth.verify(TOKEN[:-1] + "0"))

Session.create("smoke_web", SimConfig(CODE, "day", START, END, CAP))
srv = make_server("127.0.0.1", 0)
srv.sim_auth = True
srv.sim_token = TOKEN
PORT = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{PORT}"


def _req(path, obj=None, token=None):
    data = None if obj is None else json.dumps(obj).encode("utf-8")
    req = urllib.request.Request(BASE + path, data=data)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("X-Sim-Token", token)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def _get(path, token=None):
    return _req(path, None, token)


def _post(path, obj, token=None):
    return _req(path, obj, token)


try:
    st_w, html = _get("/")
    ok("Web：首页可服务（页面本身不含数据）",
       st_w == 200 and "sim_train 控制台" in html, f"{len(html)} 字节")
    st_w, body = _get("/api/state")
    ok("Web：无令牌 → 401",
       st_w == 401 and json.loads(body)["error"]["code"] == "unauthorized", f"HTTP {st_w}")
    st_w, body = _get("/api/state", token="0" * 32)
    ok("Web：错误令牌 → 401", st_w == 401, f"HTTP {st_w}")
    st_w, body = _get("/api/state?token=" + TOKEN)
    ok("Web：查询参数令牌可通（页面首次打开用）",
       st_w == 200 and json.loads(body)["ok"] is True)
    st_w, body = _get("/api/state", token=TOKEN)
    d_w = json.loads(body)["data"]
    rev0 = d_w["status"]["rev"]
    ok("Web：状态带 rev", isinstance(rev0, int) and rev0 > 0, f"rev={rev0}")
    st_w, body = _post("/api/cmd", {"cmd": "n 2", "rev": rev0}, token=TOKEN)
    j_w = json.loads(body)
    ok("Web：命令接口", bool(j_w.get("ok")) and "推进 2 根" in j_w.get("message", ""),
       j_w.get("message"))
    ok("Web：返回新 rev", j_w.get("rev") == rev0 + 1, f"rev {rev0} → {j_w.get('rev')}")
    st_w, body = _post("/api/cmd", {"cmd": "n 1", "rev": rev0}, token=TOKEN)
    j_c = json.loads(body)
    ok("Web：陈旧 rev → 409 conflict + 附最新快照",
       st_w == 409 and j_c["error"]["code"] == "conflict"
       and j_c["data"]["status"]["rev"] == j_w["rev"], f"HTTP {st_w}")
    st_w, body = _post("/api/cmd", {"cmd": "n 1", "rev": None}, token=TOKEN)
    ok("Web：不带 rev 不做前置校验（兼容旧前端）", json.loads(body)["ok"] is True)
    st_w, body = _post("/api/cmd", {"cmd": "n 1"}, token=None)
    ok("Web：无令牌写操作 → 401", st_w == 401)
    st_w, body = _get("/api/journal?limit=5&actor=user", token=TOKEN)
    entries_w = json.loads(body)["data"]["entries"]
    ok("Web：台账记录使用者操作且带 seq/rev",
       bool(entries_w) and all(e.get("seq", 0) > 0 for e in entries_w)
       and entries_w[-1].get("rev") is not None,
       f"{len(entries_w)} 条")
    st_w, body = _get("/api/whoami", token=TOKEN)
    ok("Web：whoami 只回掩码", TOKEN not in body and json.loads(body)["data"]["auth"] is True)
    st_w, body = _post("/api/cmd", {"cmd": "zzz"}, token=TOKEN)
    ok("Web：非法命令 ok=false", json.loads(body)["ok"] is False)
    st_w, body = _post("/api/cmd", {"cmd": "n 1", "rev": rev0, "session": "smoke_web"}, token=TOKEN)
    ok("Web：指定会话 + 陈旧 rev 仍 409", st_w == 409, f"HTTP {st_w}")

    # ---------- Agent 感知：watch 推送（v0.5.0） ----------
    _env_w = {**os.environ, "SIM_TRAIN_DATA": TMP, "PYTHONIOENCODING": "utf-8"}
    proc = subprocess.Popen(
        [sys.executable, "-m", "sim_train", "watch", "--once", "--json",
         "--timeout", "25", "--since-seq", "now", "--actor", "user"],
        cwd=str(APPS), env=_env_w, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8")
    time.sleep(1.5)                       # 等它挂上游标
    _post("/api/cmd", {"cmd": "st"}, token=TOKEN)     # 使用者在网页上的一次操作
    try:
        out_w, err_w = proc.communicate(timeout=25)
    except subprocess.TimeoutExpired:
        proc.kill()
        out_w, err_w = proc.communicate()
    lines_w = [json.loads(x) for x in out_w.strip().splitlines() if x.strip()]
    ok("watch：被使用者操作唤醒并退出 0", proc.returncode == 0,
       f"rc={proc.returncode} err={err_w[:60]}")
    ev_w = lines_w[0]["data"]["event"] if lines_w else {}
    ok("watch：事件内容正确（web/使用者/st）",
       ev_w.get("source") == "web" and ev_w.get("actor") == "user" and ev_w.get("cmd") == "st",
       str(ev_w.get("cmd")))
    t0_w = time.time()
    r_to = run_cli("watch", "--once", "--json", "--timeout", "1", "--since-seq", "now")
    try:
        p_to = json.loads(r_to.stdout)
        ok("watch：超时退出 2 且 code=timeout",
           r_to.returncode == 2 and p_to["error"]["code"] == "timeout",
           f"rc={r_to.returncode} code={p_to['error']['code']}")
    except Exception as e:
        ok("watch：超时退出 2 且 code=timeout", False, f"{type(e).__name__}: {e}")
    r_h = run_cli("journal", "--json", "--since-seq", "0", "--actor", "user", "--limit", "3")
    ok("journal：--since-seq/--actor 过滤可用",
       json.loads(r_h.stdout)["data"]["count"] > 0)
finally:
    srv.shutdown()
    srv.server_close()

# ================= 汇总 =================
print()
fails = [c for c in checks if not c[1]]
print(f"smoke: {len(checks) - len(fails)}/{len(checks)} 通过")
if fails:
    for name, _ in fails:
        print("  FAIL " + name)
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if fails else 0)
