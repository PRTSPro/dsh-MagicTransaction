"""CLI：python -m sim_train <命令>

双接口（AGENTS.md「产品方向」约定一）：
- 人类视图（默认）：显示宽度对齐的表格 + 彩色状态块
- 机器接口（--json）：{"schema":1,"ok":true,"command":"...","data":{...}}
  失败：{"schema":1,"ok":false,"command":"...","error":{"code":"...","message":"..."}}
非交互降级（约定二）：颜色自动关闭（非 tty / NO_COLOR / --no-color）；
tui 在非 tty 下退化为一次性状态输出。
一致性（v0.5.0）：--if-rev 做乐观锁（rev 过期 → conflict，退出码 1，不写盘）；
感知（v0.5.0）：watch 等使用者的下一步操作（人操作 → Agent 被唤醒），见 watch.py。
退出码：0 成功 / 1 业务拒绝 / 2 用法错误或 watch 超时 / 3 内部错误
"""
import argparse
import csv
import json
import re
import sys
from datetime import date
from pathlib import Path

from . import curve, errors, journal, views
from .config import DEFAULT_FEES, DEFAULT_RULES, FREQS
from .market import MarketData, norm_time
from .render import Palette, auto_width, color_enabled, table
from .session import Session, SimConfig
from .training import IndTrainer, save_summary

SCHEMA = 1


def _jsonable(obj):
    if isinstance(obj, dict):
        return {k: _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v) for v in obj]
    if hasattr(obj, "isoformat"):
        return obj.isoformat()
    return obj


class Output:
    """人读文本与 JSON 机器接口的唯一出口"""

    def __init__(self, as_json=False, color=False):
        self.as_json = bool(as_json)
        self.pal = Palette(False if self.as_json else bool(color))
        self.last = None

    def emit(self, command, data, text=""):
        self.last = (command, data)
        if self.as_json:
            print(json.dumps({"schema": SCHEMA, "ok": True, "command": command,
                              "data": _jsonable(data)}, ensure_ascii=False))
        elif text:
            print(text)

    def note(self, text):
        """附注：人类视图走 stdout，JSON 模式走 stderr（不污染 stdout）"""
        print(text, file=sys.stderr if self.as_json else sys.stdout)

    def fail(self, command, code, message):
        if self.as_json:
            print(json.dumps({"schema": SCHEMA, "ok": False, "command": command,
                              "error": {"code": code, "message": message}},
                             ensure_ascii=False))
        else:
            print(message, file=sys.stderr)


def norm_date(s):
    s = s.strip()
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:]}"
    return s[:10]


def pick(name, expect_rev=None):
    name = name or Session.current_name()
    if not name:
        raise errors.NoSessionError("没有当前会话：先 new，或用 --name 指定")
    s = Session.load(name)
    s.check_rev(expect_rev)
    return s


# ---------- 报表导出 ----------
def export_report(path, rows):
    path = Path(path)
    suf = path.suffix.lower()
    if suf == ".csv":
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(views.REPORT_HEADERS)
            for r in rows:
                w.writerow(views.report_cells(r))
    elif suf in (".md", ".markdown", ""):
        lines = ["| " + " | ".join(views.REPORT_HEADERS) + " |",
                 "|" + "---|" * len(views.REPORT_HEADERS)]
        for r in rows:
            lines.append("| " + " | ".join(views.report_cells(r)) + " |")
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    else:
        raise errors.BadArgsError(f"不支持的导出格式：{path.suffix}（用 .csv 或 .md）")
    return path


# ---------- 命令 ----------
def cmd_new(a, out):
    rules = {**DEFAULT_RULES,
             "zero_vol": not a.ignore_suspension,
             "limit": not a.ignore_price_limit,
             "limit_tol": a.limit_tol}
    cfg = SimConfig(code=a.code, freq=a.freq, start=norm_date(a.start), end=norm_date(a.end),
                    capital=a.capital,
                    fees={**DEFAULT_FEES, "commission_rate": a.commission,
                          "slippage_bp": a.slippage},
                    rules=rules, note=a.note)
    name = a.name or f"{cfg.code}_{cfg.freq}_{cfg.start}_{cfg.end}"
    s = Session.create(name, cfg)
    st = s.status()
    warnings = []
    first = s.md.bars(cfg.code, cfg.freq, asof=norm_time(cfg.end, Session._tcol(cfg.freq)),
                      start=norm_time(cfg.start, Session._tcol(cfg.freq)), limit=1)
    if first:
        lot = cfg.fees.get("lot", 100)
        need = first[0]["close"] * (1 + cfg.fees["slippage_bp"] / 10000) * lot
        if cfg.capital < need:
            warnings.append(f"资金 {cfg.capital:,.0f} 不足 1 手（首根收盘约 "
                            f"{first[0]['close']:,.2f}，1 手约需 {need:,.0f}）：买入会失败，建议提高 -k")
    cons = ["停牌不可成交" if rules["zero_vol"] else "停牌可成交（约束已关闭）",
            f"涨跌停不可成交(tol {rules['limit_tol']:.2%})" if rules["limit"]
            else "涨跌停不限制（约束已关闭）"]
    text = [out.pal.bold(f"已创建会话 {name}"),
            f"  {cfg.code}  {cfg.freq}  {cfg.start}~{cfg.end}   资金 {cfg.capital:,.0f}   "
            f"佣金 {a.commission:.5f} / 滑点 {a.slippage}bp",
            f"  约束：{' / '.join(cons)}"]
    text += [out.pal.yellow("  ⚠ " + w) for w in warnings]
    text.append(views.status_view(st, cfg, out.pal))
    out.emit("new", {"session": name, "config": cfg.to_dict(), "status": st,
                     "warnings": warnings}, "\n".join(text))


def cmd_next(a, out):
    s = pick(a.name, getattr(a, "if_rev", ""))
    bars = s.next(a.n)
    st = s.status()
    if bars:
        text = (views.bars_view(bars, flags_of=s.bar_flags, pal=out.pal, limit=5) + "\n"
                + views.status_view(st, s.cfg, out.pal))
    else:
        text = (out.pal.yellow("已到区间末尾，没有新 K 线（可 finish 结算）") + "\n"
                + views.status_view(st, s.cfg, out.pal))
    out.emit("next", {"bars": bars, "status": st}, text)


def cmd_buy(a, out):
    s = pick(a.name, getattr(a, "if_rev", ""))
    if a.amount:
        tr = s.buy_amount(a.amount, a.note or "")
    elif a.qty:
        tr = s.buy(a.qty, a.note or "")
    else:
        raise errors.BadArgsError("买入需给 qty 或 --amount")
    st = s.status()
    text = (out.pal.red(f"买入 {tr['qty']:,} 股 @ {tr['price']:,.4f}") +
            f"   费用 {tr['fee']:,.2f}   于 {tr['time']}\n"
            + views.status_view(st, s.cfg, out.pal))
    out.emit("buy", {"trade": tr, "status": st}, text)


def cmd_sell(a, out):
    s = pick(a.name, getattr(a, "if_rev", ""))
    tr = s.sell(a.qty, a.note or "")
    st = s.status()
    text = (out.pal.green(f"卖出 {tr['qty']:,} 股 @ {tr['price']:,.4f}") +
            f"   费用 {tr['fee']:,.2f}   本笔盈亏 {tr['pnl']:+,.2f}   于 {tr['time']}\n"
            + views.status_view(st, s.cfg, out.pal))
    out.emit("sell", {"trade": tr, "status": st}, text)


def cmd_status(a, out):
    s = pick(a.name)
    st = s.status()
    out.emit("status", {"status": st, "config": s.cfg.to_dict(), "trades": s.trades()},
             views.status_view(st, s.cfg, out.pal))


def cmd_finish(a, out):
    s = pick(a.name, getattr(a, "if_rev", ""))
    r = s.finish()
    out.emit("finish", {"result": r, "status": s.status()}, views.result_view(r, out.pal))


def cmd_replay(a, out):
    s = pick(a.name, getattr(a, "if_rev", ""))
    prev = s.replay()
    st = s.status()
    if prev.get("settled", True):
        head = (f"第 {prev['attempt']} 次结算：收益 {prev['total_return']:+.2%}"
                f"（买入持有 {prev['buy_hold_return']:+.2%}，成交 {prev['trades']} 笔）")
    else:
        head = f"第 {prev['attempt']} 次尝试尚未推进（0 根），未产生结算记录"
    text = head + f"\n已重置为第 {st['attempt']} 次尝试，同一行情重练。next 开始。"
    out.emit("replay", {"previous": prev, "status": st}, text)


def cmd_list(a, out):
    cur = Session.current_name()
    items = []
    for n in Session.list_sessions():
        try:
            s = Session.load(n)
            st = s.status()
            items.append({
                "name": n, "code": s.cfg.code,
                "code_name": st.get("code_name") or "", "freq": s.cfg.freq,
                "attempt": st["attempt"], "revealed": st["revealed"],
                "total_bars": st["total_bars"], "return": st["return"],
                "finished": st["finished"],
                "state": "已结算" if st["finished"] else ("未开始" if not st["clock"] else "进行中"),
                "current": n == cur,
            })
            s.close()
        except Exception as e:
            items.append({"name": n, "error": f"{type(e).__name__}: {e}",
                          "current": n == cur, "state": "读取失败"})
    text = "（暂无会话）" if not items else views.sessions_view(items, cur, out.pal)
    out.emit("list", {"sessions": items, "current": cur}, text)


def cmd_rm(a, out):
    name = a.name or Session.current_name()
    if not name:
        raise errors.BadArgsError("需指定会话名：rm <name>（或用 list 查看）")
    if not a.yes:
        try:
            ans = input(f"确认删除会话 {name}（不可恢复）? [y/N] ").strip().lower()
        except EOFError:
            raise errors.BadArgsError("非交互环境请加 -y/--yes 确认")
        if ans not in ("y", "yes"):
            raise errors.BadArgsError("已取消")
    path = Session.delete(name)
    out.emit("rm", {"name": name, "removed": str(path)}, f"已删除 {path}")


def cmd_report(a, out):
    s = pick(a.name)
    rows = s.report_rows()
    if not rows:
        out.emit("report", {"session": s.name, "rows": []},
                 "尚无记录：先 next 推进、finish 结算，再来看对比")
        return
    text = views.report_view(rows, name=s.name, cfg=s.cfg, pal=out.pal,
                             code_name=s.code_name)
    exported = None
    if a.out:
        exported = str(export_report(a.out, rows))
        text += f"\n已导出 {exported}"
    out.emit("report", {"session": s.name, "rows": rows, "exported": exported}, text)


def cmd_tui(a, out):
    """交互面板：默认「只追加」控制台（滚动安全）；--full 为 textual 全屏版"""
    if out.as_json:
        raise errors.BadArgsError("tui 是人读界面，不支持 --json；机器接口请用具体子命令")
    s = pick(a.name)
    if a.no_tui or not sys.stdout.isatty():
        out.note("（非 tty 或 --no-tui：TUI 降级为一次性状态输出；交互面板请在真实终端运行）")
        print(views.status_view(s.status(), s.cfg, out.pal))
        out.emit("tui", {"session": s.name, "mode": "fallback", "started": False}, "")
        return
    if a.full:
        try:
            from .tui import run_tui
        except ImportError as e:
            raise errors.SimError("缺少 textual 依赖：%s（%s -m pip install textual）"
                                  % (e, sys.executable))
        out.note("（全屏模式：本机终端滚动会出现半截帧，建议用默认控制台模式）")
        run_tui(s)
        mode = "fullscreen"
    else:
        from .console import run_console
        run_console(s, clear_between=a.clear, pal=out.pal)
        mode = "console"
    out.emit("tui", {"session": s.name, "mode": mode, "started": True}, "")
def cmd_serve(a, out):
    """本地 Web 控制台（使用者界面；与 CLI 共用同一份会话状态）

    API 一律要令牌（auth.py）；--token 只打印令牌与带令牌地址后退出（不启服务）。
    """
    from . import auth
    from .web import serve
    if out.as_json:
        raise errors.BadArgsError("serve 是常驻服务，不支持 --json；机器接口请用其他子命令")
    token = auth.ensure_token(rotate=bool(a.rotate_token))
    if a.token:
        out.note(f"访问令牌：{token}")
        out.note(f"带令牌的地址：{auth.url_with_token(a.host, a.port, token)}")
        out.note(f"令牌文件：{auth.path()}")
        out.emit("serve", {"token": token, "url": auth.url_with_token(a.host, a.port, token),
                           "path": str(auth.path()), "started": False}, "")
        return
    if a.name:
        Session.load(a.name).set_current()
    if a.no_auth:
        out.note("⚠ 已关闭令牌鉴权（--no-auth）：本机任何进程都能操作这份会话")
    else:
        out.note(f"（令牌 {auth.mask(token)}；完整令牌：{auth.path()}）")
        out.note(f"（带令牌直接打开：{auth.url_with_token(a.host, a.port, token)}）")
    out.note(f"（服务监听 {a.host}:{a.port}，只对本机可见）")
    serve(host=a.host, port=a.port, use_auth=not a.no_auth,
          token=None if a.no_auth else token)


def cmd_journal(a, out):
    """操作台账：谁（使用者 / Agent）在哪个通道做了什么（可按 seq 增量拉取）"""
    entries = journal.read(since=a.since or None, limit=a.limit, session=a.session or None,
                           since_seq=a.since_seq or None, actor=a.actor or None,
                           source=a.source or None)
    data = {"entries": entries, "path": str(journal.path()), "count": len(entries)}
    if out.as_json:
        out.emit("journal", data)
        return
    if not entries:
        out.emit("journal", data, "（台账为空）")
        return
    rows = []
    for e in entries:
        rows.append([str(e.get("seq", "-")), str(e.get("ts", ""))[11:],
                     "Agent" if e.get("actor") == "agent" else "使用者",
                     str(e.get("source", "")), str(e.get("session", "")), str(e.get("cmd", "")),
                     "-" if e.get("rev") is None else f"rev{e['rev']}",
                     "OK" if e.get("ok") else "FAIL", str(e.get("summary", ""))[:40]])
    text = out.pal.bold(f"操作台账 {journal.path()}") + "\n" + table(
        ["seq", "时间", "操作者", "通道", "会话", "命令", "版本", "结果", "摘要"], rows,
        aligns=["right", "left", "left", "left", "left", "left", "right", "left", "left"])
    out.emit("journal", data, text)



def cmd_watch(a, out):
    """等使用者的下一步操作（Agent 感知的推送通道）

    Agent 用法：把这条命令挂成后台任务，进程结束时后台任务的通知会唤醒 Agent ——
        sim_train watch --once --timeout 900 --json --actor user
    使用者在 Web / 控制台一操作，本命令立即输出该条并退出（0）；超时退出 2。
    """
    from .watch import watch as watch_run
    rc = watch_run(session=a.session or None, since_seq=a.since_seq or None,
                   timeout=a.timeout, follow=a.follow, cursor=a.cursor or "default",
                   actor=a.actor or None, source=a.source or None,
                   as_json=out.as_json, out=lambda s: print(s, flush=True))
    out.last = ("watch", {"exit": rc})
    return rc


# ---------- 台账（CLI 侧记录） ----------
_SKIP_JOURNAL = ("journal", "serve", "tui", "ind", "watch", "status", "list", "report")


def _cmdline(args):
    parts = [str(getattr(args, "cmd", "?"))]
    for key in ("name", "qty", "amount", "n", "code", "freq", "start", "end", "out", "session"):
        v = getattr(args, key, None)
        if v not in (None, "", 0, False):
            parts.append(f"{key}={v}")
    return " ".join(parts)


def _summarize(command, data):
    if not isinstance(data, dict):
        return ""
    if command == "status":
        st = data.get("status") or {}
        return f"收益 {st.get('return', 0):+.2%} 持仓 {st.get('qty', 0)} 股"
    if command == "next":
        st = data.get("status") or {}
        return f"推进 {len(data.get('bars') or [])} 根 → 时钟 {st.get('clock') or '-'}"
    if command in ("buy", "sell"):
        tr = data.get("trade") or {}
        return f"{'买入' if command == 'buy' else '卖出'} {tr.get('qty')} 股 @ {tr.get('price')}"
    if command == "finish":
        r = data.get("result") or {}
        return f"结算：收益 {r.get('total_return', 0):+.2%}"
    if command == "replay":
        st = data.get("status") or {}
        return f"重练 → 第 {st.get('attempt')} 次尝试"
    if command == "new":
        return f"新建会话 {data.get('session')}"
    if command == "rm":
        return f"删除会话 {data.get('name')}"
    if command == "list":
        return f"会话 {len((data.get('sessions') or []))} 个"
    if command == "report":
        return f"报表 {len(data.get('rows') or [])} 行"
    return ""


def _journal_cli(args, out, ok=True, summary=""):
    cmd = str(getattr(args, "cmd", "?"))
    if cmd in _SKIP_JOURNAL:
        return
    try:
        command, data = out.last if out.last else (cmd, {})
        if not summary:
            summary = _summarize(command, data)
        rev = (data.get("status") or {}).get("rev") if isinstance(data, dict) else None
        name = getattr(args, "name", "") or Session.current_name() or ""
        journal.record(name, _cmdline(args), ok=ok, summary=summary, source="cli", rev=rev)
    except Exception:
        pass
def cmd_curve(a, out):
    """净值曲线对比：多标的叠加（起点归一），不依赖训练会话（用户 2026-09-22 需求）"""
    series, meta = curve.build_series(curve.parse_codes(a.codes), freq=a.freq,
                                      start=a.start, end=a.end, smooth=a.smooth,
                                      note=out.note)
    d0, d1 = meta["range"]
    title = (f"净值曲线对比 · {views.FREQ_CN.get(meta['freq'], meta['freq'])}   "
             f"{d0} ~ {d1}   起点=1.000"
             + (f"   {meta['smooth']} 点均线" if meta["smooth"] > 1 else ""))
    width = a.width or auto_width()
    text = views.curve_view(series, pal=out.pal, height=a.height, width=width,
                            title=title, stacked=a.stacked, style=a.style)
    if len(series) > 1:
        text += "\n" + table(curve.SUMMARY_HEADERS, curve.summary_rows(series),
                             aligns=curve.SUMMARY_ALIGNS)
        text += (chr(10) + "  口径：起价/终价 = 后复权收盘价（元）；净值 = 终价 ÷ 起价（起点 1.000）；"
                           "净值高/低 = 区间内净值极值")
        lead = series[0]
        for s in series[1:]:
            diff = lead["total_return"] - s["total_return"]
            who = lead if diff >= 0 else s
            text += (f"\n  相对强弱：{who['code']} 领先 "
                     f"{s['code'] if who is lead else lead['code']} "
                     f"{views.fmt_pct(abs(diff), signed=False)}")
    out.emit("curve", {
        "freq": meta["freq"], "start": meta["start"], "end": meta["end"],
        "range": meta["range"], "base": meta["base"], "smooth": meta["smooth"],
        "series": [{"code": s["code"], "name": s["name"],
                    "base_price": round(s["base_price"], 4),
                    "last": round(s["last"], 6),
                    "total_return": round(s["total_return"], 6),
                    "last_price": round(s["last_price"], 4),
                    "max_drawdown": round(s["max_drawdown"], 6),
                    "high": round(s["high"], 6), "low": round(s["low"], 6),
                    "points": [{"time": str(t), "nav": round(v, 6)}
                               for t, v in s["points"]]} for s in series],
    }, text)


def cmd_ind(a, out):
    if out.as_json:
        raise errors.BadArgsError("ind 是交互式答题训练，不支持 --json")
    md = MarketData()
    try:
        tr = IndTrainer(md, a.code, freq=a.freq, start=a.start, end=a.end,
                        window=a.window, ahead=a.ahead, shuffle=a.shuffle, seed=a.seed)
        print(f"指标形态训练：{a.code} {a.freq}  共 {tr.total()} 题   "
              f"窗口 {a.window} 根 / 前瞻 {a.ahead} 根")
        stats = {"right": 0, "wrong": 0, "flat": 0, "n": 0,
                 "right_up": 0, "n_up": 0, "right_down": 0, "n_down": 0}
        limit = a.limit or tr.total()
        for k in range(min(limit, tr.total())):
            q = tr.question(k)
            ind = "  ".join(f"{c}={q['ind'][c]:.2f}" for c in
                            ("macd_dif", "macd_dea", "kdj_k", "kdj_d", "rsi_6", "atr_14")
                            if q["ind"].get(c) is not None)
            print("-" * 52)
            print(f"[{k + 1}/{min(limit, tr.total())}] {q['time']}  收盘 {q['close']:.2f}")
            print("  近5根: " + "  ".join(f"{c:.2f}" for _, c in q["recent"]))
            print(f"  指标:  {ind}")
            ans = input("  判断 [涨/跌/wait=观望, q=退出]: ").strip().lower()
            if ans in ("q", "quit"):
                break
            direction = {"涨": "涨", "up": "涨", "跌": "跌", "down": "跌", "wait": "观望"}.get(ans)
            if direction is None:
                print("  输入无效，记观望")
                direction = "观望"
            r = tr.answer(k, direction)
            stats["n"] += 1
            if direction == "观望":
                stats["flat"] += 1
            elif r["correct"]:
                stats["right"] += 1
            else:
                stats["wrong"] += 1
            if direction == "涨":
                stats["n_up"] += 1
                stats["right_up"] += int(r["correct"])
            if direction == "跌":
                stats["n_down"] += 1
                stats["right_down"] += int(r["correct"])
            print(f"  → 此后 {a.ahead} 根实际 {r['future_return']:+.2%}   "
                  f"{'✓ 正确' if r['correct'] else '✗ 错误'}")
        judged = stats["right"] + stats["wrong"]
        if judged:
            print("=" * 52)
            print(f"成绩：{stats['right']}/{judged} 正确（{stats['right'] / judged:.0%}）"
                  f"  观望 {stats['flat']} 题")
            if stats["n_up"]:
                print(f"  看涨命中 {stats['right_up']}/{stats['n_up']}")
            if stats["n_down"]:
                print(f"  看跌命中 {stats['right_down']}/{stats['n_down']}")
        save_summary(a.code, a.freq, stats)
        out.emit("ind", {"code": a.code, "freq": a.freq, "stats": stats},
                 f"已记录到 {TRAIN_LOG_NAME()}")
    finally:
        md.close()


def TRAIN_LOG_NAME():
    from .config import TRAIN_LOG
    return TRAIN_LOG


def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", dest="as_json", action="store_true",
                        default=argparse.SUPPRESS, help="机器接口：输出 JSON（schema=1）")
    common.add_argument("--no-color", action="store_true", default=argparse.SUPPRESS,
                        help="禁用 ANSI 颜色")
    common.add_argument("--if-rev", default=argparse.SUPPRESS,
                        help="乐观锁：仅当会话仍是该 rev 时才执行（过期报 conflict 且不写盘）")

    ap = argparse.ArgumentParser(prog="sim_train", description="A-data 交易模拟训练",
                                 parents=[common])
    sub = ap.add_subparsers(dest="cmd", required=True)

    n = sub.add_parser("new", help="新建训练会话", parents=[common])
    n.add_argument("-c", "--code", required=True)
    n.add_argument("-f", "--freq", default="day", choices=FREQS)
    n.add_argument("-s", "--start", required=True, help="YYYYMMDD 或 YYYY-MM-DD")
    n.add_argument("-e", "--end", required=True)
    n.add_argument("-k", "--capital", type=float, default=1_000_000)
    n.add_argument("--commission", type=float, default=DEFAULT_FEES["commission_rate"])
    n.add_argument("--slippage", type=float, default=DEFAULT_FEES["slippage_bp"], help="滑点 bp")
    n.add_argument("--ignore-suspension", action="store_true", help="关闭「停牌不可成交」约束")
    n.add_argument("--ignore-price-limit", action="store_true",
                   help="关闭「涨跌停封板不可成交」约束")
    n.add_argument("--limit-tol", type=float, default=DEFAULT_RULES["limit_tol"],
                   help="限幅判定容差（默认 0.002）")
    n.add_argument("--name", default="")
    n.add_argument("--note", default="")
    n.set_defaults(fn=cmd_new)

    for cmd, fn, help_ in (("next", cmd_next, "推进 K 线"),
                           ("buy", cmd_buy, "买入"),
                           ("sell", cmd_sell, "卖出"),
                           ("status", cmd_status, "当前状态"),
                           ("finish", cmd_finish, "结算（并锁定本尝试）"),
                           ("replay", cmd_replay, "同行情重练"),
                           ("list", cmd_list, "会话列表")):
        sp = sub.add_parser(cmd, help=help_, parents=[common])
        sp.add_argument("--name", default="")
        if cmd == "next":
            sp.add_argument("-n", type=int, default=1)
        if cmd == "buy":
            sp.add_argument("qty", type=int, nargs="?", default=0)
            sp.add_argument("--amount", type=float, default=0, help="按金额买入（自动整手）")
            sp.add_argument("--note", default="")
        if cmd == "sell":
            sp.add_argument("qty", type=int)
            sp.add_argument("--note", default="")
        sp.set_defaults(fn=fn)

    rm = sub.add_parser("rm", help="删除会话", parents=[common])
    rm.add_argument("name", nargs="?", default="", help="会话名（缺省=当前会话）")
    rm.add_argument("-y", "--yes", action="store_true", help="跳过确认")
    rm.set_defaults(fn=cmd_rm)

    rp = sub.add_parser("report", help="尝试对比报表（可导出 csv/md）", parents=[common])
    rp.add_argument("--name", default="")
    rp.add_argument("--out", default="", help="导出路径：.csv 或 .md")
    rp.set_defaults(fn=cmd_report)

    cv = sub.add_parser("curve", parents=[common],
                        help="净值曲线对比（多标的叠加，起点归一）")
    cv.add_argument("-c", "--codes", required=True, help="标的代码，逗号分隔（最多 5 只）")
    cv.add_argument("-f", "--freq", default="day", choices=FREQS)
    cv.add_argument("-s", "--start", default="", help="YYYYMMDD（缺省=当年年初）")
    cv.add_argument("-e", "--end", default="", help="YYYYMMDD（缺省=今天）")
    cv.add_argument("--height", type=int, default=16, help="图高（行）")
    cv.add_argument("--stacked", action="store_true",
                    help="分栏显示：每只一条独立曲线（叠加看不清时用）")
    cv.add_argument("--style", default="braille", choices=views.CURVE_STYLES,
                    help="图形风格：braille(点阵+线宽2) / line(线框) / quarter(实心块)")
    cv.add_argument("--width", type=int, default=0, help="图宽（列；0 = 按终端宽度自动）")
    cv.add_argument("--smooth", type=int, default=5,
                    help="移动平均点数（默认 5，看趋势；0/1=原始日线）")
    cv.set_defaults(fn=cmd_curve)

    tu = sub.add_parser("tui", help="交互面板（默认只追加/滚动安全；--full 全屏）",
                        parents=[common])
    tu.add_argument("--name", default="")
    tu.add_argument("--full", action="store_true",
                    help="textual 全屏模式（需终端支持全屏重绘；本机滚动会花）")
    tu.add_argument("--clear", action="store_true", help="控制台模式每条命令清屏")
    tu.add_argument("--no-tui", action="store_true", help="强制降级为一次性状态输出")
    tu.set_defaults(fn=cmd_tui)
    sv = sub.add_parser("serve", help="启动本地 Web 控制台（使用者界面）", parents=[common])
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8770)
    sv.add_argument("--name", default="")
    sv.add_argument("--token", action="store_true", help="只打印令牌与带令牌地址（不启服务）")
    sv.add_argument("--rotate-token", action="store_true", help="轮换令牌（运行中的服务需重启才用新令牌）")
    sv.add_argument("--no-auth", action="store_true", help="关闭令牌鉴权（不建议）")
    sv.set_defaults(fn=cmd_serve)

    jn = sub.add_parser("journal", help="操作台账：谁在哪个通道做了什么", parents=[common])
    jn.add_argument("--since", default="", help="只取该时间戳之后的记录（ISO）")
    jn.add_argument("--limit", type=int, default=50)
    jn.add_argument("--session", default="")
    jn.add_argument("--since-seq", default="", help="只取 seq 大于它的记录（增量拉取）")
    jn.add_argument("--actor", default="", help="按操作者过滤：user / agent（逗号分隔）")
    jn.add_argument("--source", default="", help="按通道过滤：web / console / cli")
    jn.set_defaults(fn=cmd_journal)

    wt = sub.add_parser("watch", parents=[common],
                        help="等使用者的下一步操作（人操作 → Agent 被唤醒）")
    wt.add_argument("--session", default="", help="只看某个会话")
    wt.add_argument("--since-seq", default="", help="起点序号：整数 / now / last（默认=游标）")
    wt.add_argument("--cursor", default="default", help="游标名（记在 data/cursor.<名>.json）")
    wt.add_argument("--actor", default="", help="按操作者过滤，Agent 建议用 user")
    wt.add_argument("--source", default="", help="按通道过滤：web / console / cli")
    wt.add_argument("--timeout", type=float, default=300.0, help="等待秒数（0=一直等）")
    wt.add_argument("--once", action="store_true",
                    help="等到一条即退出（默认行为；显式写出便于后台任务自解释）")
    wt.add_argument("--follow", action="store_true", help="持续输出（不退出）")
    wt.set_defaults(fn=cmd_watch)
    t = sub.add_parser("ind", help="指标形态训练（不下单，交互答题）", parents=[common])
    t.add_argument("-c", "--code", required=True)
    t.add_argument("-f", "--freq", default="day", choices=("day", "30min"))
    t.add_argument("-s", "--start", default="")
    t.add_argument("-e", "--end", default="2026-09-18")
    t.add_argument("--window", type=int, default=60)
    t.add_argument("--ahead", type=int, default=5)
    t.add_argument("--limit", type=int, default=0, help="题数上限（0=全部）")
    t.add_argument("--shuffle", action="store_true")
    t.add_argument("--seed", type=int, default=None)
    t.set_defaults(fn=cmd_ind)
    return ap


def main(argv=None):
    args = build_parser().parse_args(argv)
    as_json = getattr(args, "as_json", False)
    no_color = getattr(args, "no_color", False)
    out = Output(as_json=as_json, color=color_enabled(force_off=no_color))
    cmd = getattr(args, "cmd", "unknown")
    try:
        rc = args.fn(args, out) or 0
    except errors.SimError as e:
        out.fail(cmd, e.code, str(e))
        _journal_cli(args, out, ok=False, summary=str(e))
        return 1
    except FileNotFoundError as e:
        out.fail(cmd, "not_found", str(e))
        _journal_cli(args, out, ok=False, summary=str(e))
        return 1
    except KeyboardInterrupt:
        out.fail(cmd, "interrupted", "已中断")
        return 130
    except Exception as e:  # noqa: BLE001 —— 兜底：内部错误与业务错误分开报告
        out.fail(cmd, "internal", f"{type(e).__name__}: {e}")
        _journal_cli(args, out, ok=False, summary=f"内部错误 {type(e).__name__}")
        return 3
    _journal_cli(args, out, ok=True)
    return rc
if __name__ == "__main__":
    raise SystemExit(main())
