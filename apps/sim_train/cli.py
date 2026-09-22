"""CLI：python -m sim_train <命令>"""
import argparse
import csv
import sys
from pathlib import Path

from .config import DEFAULT_FEES, DEFAULT_RULES, FREQS
from .market import MarketData, norm_time
from .session import Session, SimConfig
from .training import IndTrainer, save_summary


def p(s=""):
    print(s)


def norm_date(s):
    s = s.strip()
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:]}"
    return s[:10]


def pick(name):
    name = name or Session.current_name()
    if not name:
        raise SystemExit("没有当前会话：先 new，或用 --name 指定")
    return Session.load(name)


def flags_tag(flags):
    return f"  [{'/'.join(flags)}]" if flags else ""


def print_status(s):
    st = s.status()
    p(f"会话 {st['name']}  第 {st['attempt']} 次尝试"
      + ("  【已结算】" if st["finished"] else ""))
    if st["clock"]:
        p(f"  时钟 {st['clock']}  已揭示 {st['revealed']}/{st['total_bars']} 根"
          + flags_tag(st["flags"]))
    else:
        p(f"  未开始（共 {st['total_bars']} 根待揭示）")
    p(f"  现金 {st['cash']:,.2f}   持仓 {st['qty']} 股（可卖 {st['sellable']}，"
      f"均价 {st['avg_cost'] if st['avg_cost'] else '-'}）")
    p(f"  最新价 {st['last_close'] if st['last_close'] else '-'}   "
      f"总资产 {st['equity']:,.2f}   收益 {st['return']:+.2%}   成交 {st['trades']} 笔")


def print_result(r):
    p("=" * 52)
    p(f"结算（第 {r['attempt']} 次尝试）")
    p(f"  区间 {r['period'][0]} ~ {r['period'][1]}   共 {r['bars']} 根")
    p(f"  初始 {r['capital']:,.2f} → 最终 {r['final_equity']:,.2f}   "
      f"收益 {r['total_return']:+.2%}")
    p(f"  同期买入持有 {r['buy_hold_return']:+.2%}   超额 {r['excess']:+.2%}")
    win = f"，胜率 {r['win_rate']:.0%}" if r["win_rate"] is not None else ""
    p(f"  最大回撤 {r['max_drawdown']:.2%}   成交 {r['trades']} 笔"
      f"（往返 {r['round_trips']}{win}）")
    p(f"  已实现盈亏 {r['realized_pnl']:,.2f}   累计费用 {r['total_fees']:,.2f}")
    p("=" * 52)


# ---------- 对比报表 ----------
REPORT_COLS = [("attempt", "尝试"), ("period", "区间"), ("bars", "根数"),
               ("return", "收益"), ("buy_hold", "买入持有"), ("excess", "超额"),
               ("mdd", "最大回撤"), ("trades", "成交"), ("round_trips", "往返"),
               ("win_rate", "胜率"), ("fees", "费用"), ("finished_at", "结算时间")]


def _cell(k, v):
    if k == "period":
        return " ~ ".join(str(x) for x in (v or [])) if v else "-"
    if v is None:
        return "-"
    if k == "mdd":
        return f"{v:.2%}"
    if k in ("return", "buy_hold", "excess"):
        return f"{v:+.2%}"
    if k == "win_rate":
        return f"{v:.0%}"
    if k == "fees":
        return f"{v:,.2f}"
    return str(v)


def print_report(s, rows):
    p(f"尝试对比：{s.name}   {s.cfg.code} {s.cfg.freq} {s.cfg.start}~{s.cfg.end}")
    p(f"  {'次':>3}  {'区间':<24} {'根数':>5} {'收益':>9} {'买入持有':>9} {'超额':>9} "
      f"{'回撤':>7} {'成交':>4} {'胜率':>5} {'费用':>10}  状态")
    for r in rows:
        tag = "进行中" if r["live"] else "已结算"
        p(f"  {r['attempt']:>3}  {_cell('period', r['period']):<24} {r['bars']:>5} "
          f"{_cell('return', r['return']):>9} {_cell('buy_hold', r['buy_hold']):>9} "
          f"{_cell('excess', r['excess']):>9} {_cell('mdd', r['mdd']):>7} "
          f"{r['trades']:>4} {_cell('win_rate', r['win_rate']):>5} "
          f"{_cell('fees', r['fees']):>10}  {tag}")
    done = [r for r in rows if not r["live"] and r["return"] is not None]
    if done:
        rets = [r["return"] for r in done]
        best = max(done, key=lambda r: r["return"])
        worst = min(done, key=lambda r: r["return"])
        p(f"  汇总：已结算 {len(done)} 次，平均 {sum(rets) / len(rets):+.2%}，"
          f"最佳 {best['return']:+.2%}（第 {best['attempt']} 次），"
          f"最差 {worst['return']:+.2%}（第 {worst['attempt']} 次）")


def export_report(path, rows):
    path = Path(path)
    suf = path.suffix.lower()
    if suf == ".csv":
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow([c[1] for c in REPORT_COLS])
            for r in rows:
                w.writerow(["进行中" if (k == "finished_at" and not r.get(k))
                            else _cell(k, r.get(k)) for k, _ in REPORT_COLS])
    elif suf in (".md", ".markdown", ""):
        lines = ["| " + " | ".join(c[1] for c in REPORT_COLS) + " |",
                 "|" + "---|" * len(REPORT_COLS)]
        for r in rows:
            lines.append("| " + " | ".join(
                "进行中" if (k == "finished_at" and not r.get(k)) else _cell(k, r.get(k))
                for k, _ in REPORT_COLS) + " |")
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    else:
        raise SystemExit(f"不支持的导出格式：{path.suffix}（用 .csv 或 .md）")
    return path


# ---------- 命令 ----------
def cmd_new(a):
    rules = {**DEFAULT_RULES,
             "zero_vol": not a.ignore_suspension,
             "limit": not a.ignore_price_limit,
             "limit_tol": a.limit_tol}
    cfg = SimConfig(code=a.code, freq=a.freq, start=norm_date(a.start), end=norm_date(a.end),
                    capital=a.capital,
                    fees={**DEFAULT_FEES,
                          "commission_rate": a.commission,
                          "slippage_bp": a.slippage},
                    rules=rules, note=a.note)
    name = a.name or f"{cfg.code}_{cfg.freq}_{cfg.start}_{cfg.end}"
    s = Session.create(name, cfg)
    cons = []
    cons.append("停牌不可成交" if rules["zero_vol"] else "停牌可成交（约束已关闭）")
    cons.append(f"涨跌停不可成交(tol {rules['limit_tol']:.2%})" if rules["limit"]
                else "涨跌停不限制（约束已关闭）")
    p(f"已创建会话 {name}（{cfg.code} {cfg.freq} {cfg.start}~{cfg.end} "
      f"资金 {cfg.capital:,.0f}，费用 佣金{a.commission:.5f}/滑点{a.slippage}bp）")
    p(f"  约束：{' / '.join(cons)}")
    first = s.md.bars(cfg.code, cfg.freq, asof=norm_time(cfg.end, Session._tcol(cfg.freq)),
                      start=norm_time(cfg.start, Session._tcol(cfg.freq)), limit=1)
    if first:
        lot = cfg.fees.get("lot", 100)
        need = first[0]["close"] * (1 + cfg.fees["slippage_bp"] / 10000) * lot
        if cfg.capital < need:
            p(f"  ⚠ 资金 {cfg.capital:,.0f} 不足 1 手（首根收盘约 {first[0]['close']:,.2f}，"
              f"1 手约需 {need:,.0f}）：买入会失败，建议提高 -k")
    print_status(s)


def cmd_next(a):
    s = pick(a.name)
    try:
        bars = s.next(a.n)
    except ValueError as e:
        raise SystemExit(str(e))
    if not bars:
        p("已到区间末尾，没有新 K 线（可 finish 结算）")
        return
    for b in bars[-5:]:
        p(f"  {b['time']}  O {b['open']:.2f}  H {b['high']:.2f}  L {b['low']:.2f}  "
          f"C {b['close']:.2f}  V {b['vol']:,}{flags_tag(s.bar_flags(b))}")
    print_status(s)


def cmd_buy(a):
    s = pick(a.name)
    try:
        if a.amount:
            tr = s.buy_amount(a.amount, a.note or "")
        else:
            if not a.qty:
                raise SystemExit("买入需给 qty 或 --amount")
            tr = s.buy(a.qty, a.note or "")
    except ValueError as e:
        raise SystemExit(f"买入失败：{e}")
    p(f"买入 {tr['qty']} 股 @ {tr['price']}  费用 {tr['fee']:.2f}  于 {tr['time']}")
    print_status(s)


def cmd_sell(a):
    s = pick(a.name)
    try:
        tr = s.sell(a.qty, a.note or "")
    except ValueError as e:
        raise SystemExit(f"卖出失败：{e}")
    p(f"卖出 {tr['qty']} 股 @ {tr['price']}  费用 {tr['fee']:.2f}  "
      f"本笔盈亏 {tr['pnl']:+,.2f}  于 {tr['time']}")
    print_status(s)


def cmd_status(a):
    print_status(pick(a.name))


def cmd_finish(a):
    s = pick(a.name)
    print_result(s.finish())


def cmd_replay(a):
    s = pick(a.name)
    prev = s.replay()
    p(f"第 {prev['attempt']} 次结算：收益 {prev['total_return']:+.2%} "
      f"（买入持有 {prev['buy_hold_return']:+.2%}，成交 {prev['trades']} 笔）")
    p(f"已重置为第 {s.state['attempt']} 次尝试，同一行情重练。next 开始。")


def cmd_list(a):
    cur = Session.current_name()
    names = Session.list_sessions()
    if not names:
        p("（暂无会话）")
        return
    p(f"  {'名称':<30} {'标的':<11} {'频率':<6} {'次':>3} {'进度':>9} {'收益':>9}  状态")
    for n in names:
        mark = "*" if n == cur else " "
        try:
            s = Session.load(n)
            st = s.status()
            prog = f"{st['revealed']}/{st['total_bars']}"
            state = "已结算" if st["finished"] else ("未开始" if not st["clock"] else "进行中")
            p(f"{mark} {n:<30} {s.cfg.code:<11} {s.cfg.freq:<6} {st['attempt']:>3} "
              f"{prog:>9} {st['return']:>+9.2%}  {state}")
            s.close()
        except Exception as e:
            p(f"{mark} {n:<30} <读取失败：{e}>")


def cmd_rm(a):
    name = a.name or Session.current_name()
    if not name:
        raise SystemExit("需指定会话名：rm <name>（或用 list 查看）")
    if not a.yes:
        try:
            ans = input(f"确认删除会话 {name}（不可恢复）? [y/N] ").strip().lower()
        except EOFError:
            raise SystemExit("非交互环境请加 -y/--yes 确认")
        if ans not in ("y", "yes"):
            raise SystemExit("已取消")
    path = Session.delete(name)
    p(f"已删除 {path}")


def cmd_report(a):
    s = pick(a.name)
    rows = s.report_rows()
    if not rows:
        p("尚无记录：先 next 推进、finish 结算，再来看对比")
        return
    print_report(s, rows)
    if a.out:
        path = export_report(a.out, rows)
        p(f"已导出 {path}")


def cmd_ind(a):
    md = MarketData()
    try:
        tr = IndTrainer(md, a.code, freq=a.freq, start=a.start, end=a.end,
                        window=a.window, ahead=a.ahead, shuffle=a.shuffle, seed=a.seed)
        p(f"指标形态训练：{a.code} {a.freq}  共 {tr.total()} 题   "
          f"窗口 {a.window} 根 / 前瞻 {a.ahead} 根")
        stats = {"right": 0, "wrong": 0, "flat": 0, "n": 0,
                 "right_up": 0, "n_up": 0, "right_down": 0, "n_down": 0}
        limit = a.limit or tr.total()
        for k in range(min(limit, tr.total())):
            q = tr.question(k)
            ind = "  ".join(f"{c}={q['ind'][c]:.2f}" for c in
                            ("macd_dif", "macd_dea", "kdj_k", "kdj_d", "rsi_6", "atr_14")
                            if q["ind"].get(c) is not None)
            p("-" * 52)
            p(f"[{k + 1}/{min(limit, tr.total())}] {q['time']}  收盘 {q['close']:.2f}")
            p(f"  近5根: " + "  ".join(f"{c:.2f}" for _, c in q["recent"]))
            p(f"  指标:  {ind}")
            ans = input("  判断 [涨/跌/wait=观望, q=退出]: ").strip().lower()
            if ans in ("q", "quit"):
                break
            direction = {"涨": "涨", "up": "涨", "跌": "跌", "down": "跌", "wait": "观望"}.get(ans)
            if direction is None:
                p("  输入无效，记观望")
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
            p(f"  → 此后 {a.ahead} 根实际 {r['future_return']:+.2%}   "
              f"{'✓ 正确' if r['correct'] else '✗ 错误'}")
        judged = stats["right"] + stats["wrong"]
        if judged:
            p("=" * 52)
            p(f"成绩：{stats['right']}/{judged} 正确（{stats['right'] / judged:.0%}）"
              f"  观望 {stats['flat']} 题")
            if stats["n_up"]:
                p(f"  看涨命中 {stats['right_up']}/{stats['n_up']}")
            if stats["n_down"]:
                p(f"  看跌命中 {stats['right_down']}/{stats['n_down']}")
        save_summary(a.code, a.freq, stats)
        p(f"已记录到 {TRAIN_LOG_NAME()}")
    finally:
        md.close()


def TRAIN_LOG_NAME():
    from .config import TRAIN_LOG
    return TRAIN_LOG


def build_parser():
    ap = argparse.ArgumentParser(prog="sim_train", description="A-data 交易模拟训练")
    sub = ap.add_subparsers(dest="cmd", required=True)

    n = sub.add_parser("new", help="新建训练会话")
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
        sp = sub.add_parser(cmd, help=help_)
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

    rm = sub.add_parser("rm", help="删除会话")
    rm.add_argument("name", nargs="?", default="", help="会话名（缺省=当前会话）")
    rm.add_argument("-y", "--yes", action="store_true", help="跳过确认")
    rm.set_defaults(fn=cmd_rm)

    rp = sub.add_parser("report", help="尝试对比报表（可导出 csv/md）")
    rp.add_argument("--name", default="")
    rp.add_argument("--out", default="", help="导出路径：.csv 或 .md")
    rp.set_defaults(fn=cmd_report)

    t = sub.add_parser("ind", help="指标形态训练（不下单）")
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
    args.fn(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
