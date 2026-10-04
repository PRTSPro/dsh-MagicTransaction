"""strategy CLI —— 策略层人机双接口（方案 §6.3：终端优先，--json 走 envelope schema=1）。

一期覆盖研发循环（loop）命令组；回测执行由 loop step backtest 自动接通完整管线：
  策略文件 → loader.load → runner.run_to_parquet → strategy.exe backtest（阶段 3 撮合）
结果只摘"窄指标"（perf/stats —— 方案 §6.4：**代码算数，Agent 解读**）。

退出码对齐 sim_train：0 成功 / 1 业务拒绝 / 2 用法错误 / 3 内部错误。
"""
from __future__ import annotations

import json
import os
import sys
from typing import Any

from .errors import BadArgs, StrategyError
from .loop import REVIEW_POINTS, STEPS, Loop
from .pipeline import STRATEGY_EXE

SCHEMA = 1
USAGE = r"""\
strategy —— A-data 策略层 CLI（阶段 5：研发循环）

⚠ 运行位置：须在 E:\A-data\apps 目录下执行（或设 PYTHONPATH=E:\A-data\apps），
   否则报 "No module named strategy"（2026-09-30 CLI 审计 P2-4 登记）。

用法：
  python -m strategy loop init    --work <dir> --name <n> [--baseline-id ID] [--json]
  python -m strategy loop status  --work <dir> [--json]
  python -m strategy loop resume  --work <dir> [--json]
  python -m strategy loop step    --work <dir> <step> [--payload JSON | --payload-file F]
  python -m strategy loop iterate --work <dir>   # 审阅B 回应后开下一轮（round+1）
                                  [--ttl MIN] [--json]
  python -m strategy loop review  --work <dir> --action confirm|rewrite|reject [--note TEXT] [--json]
  python -m strategy loop journal --work <dir> [--since-seq N] [--json]

步序（线性，含审阅门）：
  hypothesis →[审阅A]→ code → backtest → feedback → conclusion →[审阅B]→ done | iterate

审阅点超时默认（非交互可降级）：
  hypothesis=confirm（放行假设）  conclusion=iterate（再迭代）  candidate=reject（上线须人显式确认）

step backtest 自动管线（payload 带 strategy/bars 时）：
  loader → run_to_parquet → strategy.exe backtest（close 模式 + defer0）→ 摘 perf/stats 存快照/台账

回测产物（规范正本 apps/strategy/reports.py；产物区 E:\A-data\报告\回测）：
  python -m strategy runs list [策略名] [--root DIR] [--json]
                                列出运行记录（名称/模式/区间/收益/回撤/夏普/成交）

快照导出（2026-09-25 固化；基础层=行情定格 / 衍生层=fin-sql 插件，两件套成对）：
  python -m strategy snapshot --pool pool:csi800_mainboard
                              --start 20220101 --end 20260828 --out base.parquet
                              [--ind-out ind.parquet --fin-sql f.sql]
                              [--limit N] [--manifest m.json] [--json]
  fin-sql 占位符：{codes} / {start} / {end} / {bars}（显式 replace，SQL 内 {} 不受影响）；
  运行时挂财务库 AS fin2（ducklake_fin，2026-09-29 迁 lake）；内置配方见 apps\strategy\fin_sql\

研究统计（2026-09-26 固化；代码算数，Agent 解读）：
  python -m strategy study events --bars base.parquet --ind ind.parquet
                                  --start 20240116 --end 20260828
                                  [--windows 21,63] [--yoy-min 0] [--diff-q 0]
                                  [--index 000300.SH] [--out events.csv] [--json]
      事件=衍生层 ttm_yoy 跳变首日且>--yoy-min；T+1开盘买入→T+N收盘；超额=同期指数；
      --diff-q 0.1 = 事件日 diff ≤ 该股近250日 10% 分位才入选（0=关闭）
  python -m strategy study trades --run <run目录> [--bars base.parquet] [--out x.csv] [--json]
      run 产物 trades.json → FIFO 买卖对（持有时间/盈亏清单/胜率）

验收 oracle（收益率路径；2026-09-30 CLI 审计 P2-7 补 CLI——此前只能 import）：
  python -m strategy returns --bars base.parquet --weights w.parquet
                             [--price-col close] [--initial 1.0] [--annual-days 365]
                             [--out nav.csv] [--json]
      weights parquet 需含 time/ts_code/weight（同日同票一行）；t 日权重赚 t+1 日收益（无前视）。
      无约束场景下净值应与 strategy.exe backtest 一致 —— 这是「两侧互验」的基准。
      ⚠️ **`--annual-days` 必须与市场匹配**：A 股 244（缺省）/ **加密 365**。
         加密不传会让夏普差 √(365/244) ≈ 22%（2026-10-02 审查 SP-05 修）。
"""


def _ok(cmd: str, data: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps({"schema": SCHEMA, "ok": True, "command": cmd, "data": data},
                         ensure_ascii=False))
    else:
        _print_human(cmd, data)


def _err(cmd: str, code: str, msg: str, as_json: bool, exit_code: int) -> int:
    if as_json:
        print(json.dumps({"schema": SCHEMA, "ok": False, "command": cmd,
                          "error": {"code": code, "message": msg}}, ensure_ascii=False))
    else:
        print(f"[{code}] {msg}", file=sys.stderr)
    return exit_code


def _print_human(cmd: str, data: dict[str, Any]) -> None:
    if cmd == "loop status" or cmd == "loop resume":
        print(f"循环 {data.get('name')}  第 {data.get('round')} 轮  "
              f"最后步={data.get('last_step') or '—'}  下一步={data.get('next_step') or '—'}  "
              f"{'✅ 已完成' if data.get('finished') else '进行中'}")
        b = data.get("baseline") or {}
        print(f"  基线：{b.get('id')}（{b.get('kind', '')}）  台账 seq={data.get('seq')}")
        if data.get("last_snapshot"):
            print(f"  最近快照：{data['last_snapshot']}")
        pr = data.get("pending_review")
        if pr:
            mark = "（已超时，按默认处理）" if pr.get("expired") else ""
            print(f"  ⏳ 待审阅 #{pr['id']} 点={pr['point']} 到期={pr['expires']}{mark}")
            print(f"     回应：python -m strategy loop review --work <dir> --action confirm|rewrite|reject")
    elif cmd == "loop step":
        print(f"步完成：第 {data.get('round')} 轮 {data.get('step')}（seq={data.get('seq')}）")
        rv = data.get("review")
        if rv:
            print(f"  ⏳ 审阅点已提交 #{rv['id']} 点={rv['point']} 到期={rv['expires']}"
                  f"（超时默认 {rv['default_on_timeout']}）")
            print(f"     回应：python -m strategy loop review --work <dir> --action confirm|rewrite|reject")
        if data.get("finished"):
            print("  ✅ 本轮闭环完成")
        bt = data.get("backtest")
        if bt:
            p = bt.get("perf", {})
            s = bt.get("stats", {})
            print(f"  📊 回测（代码算数）：总收益 {p.get('total_return', 0) * 100:+.2f}%"
                  f"  年化 {p.get('annualized', 0) * 100:+.2f}%"
                  f"  回撤 {-(p.get('max_drawdown') or 0) * 100:.2f}%"
                  f"  夏普 {p.get('sharpe')}")
            print(f"     成交 {s.get('trades')} 拒单 {s.get('rejects')}  期末 {s.get('equity_final')}"
                  f"  费用 {s.get('total_fees')}  决策 {s.get('decisions')}")
    elif cmd == "loop init":
        b = data.get("baseline") or {}
        print(f"循环已创建：{data.get('name')} @ {data.get('work')}")
        print(f"  基线：{b.get('id')}（{b.get('kind', '')}）")
    elif cmd == "loop review":
        print(f"审阅已回应：#{data.get('id')} 点={data.get('point')} → {data.get('action')}"
              + (f"  备注：{data.get('note')}" if data.get("note") else ""))
    elif cmd.startswith("study"):
        for key, label in (("abs", "绝对"), ("excess", "超额")):
            for k, v in data.items():
                if k.startswith(f"{key}_") and isinstance(v, dict):
                    w = k.split("_")[1]
                    print(f"  {label} {w}: 均值 {v['mean']:+.2f}%  中位 {v['median']:+.2f}%  "
                          f"胜率 {v['win_rate']*100:.1f}%  25~75分位 "
                          f"[{v['p25']:+.2f}%, {v['p75']:+.2f}%]  n={v['n']}")
        g = data.get("by_yoy_bucket") or {}
        if g:
            print("  按 TTM 同比分组（超额口径）:")
            for name, gv in g.items():
                ex = next(iter(gv.values()))
                print(f"    {name:8s} n={ex['n']:4d}  均值 {ex['mean']:+.2f}%  "
                      f"胜率 {ex['win_rate']*100:.1f}%")
        if data.get("ret_pct"):
            r = data["ret_pct"]
            print(f"  已平仓 {data['closed']} 笔：盈亏 均值 {r['mean']:+.2f}%  "
                  f"中位 {r['median']:+.2f}%  胜率 {r['win_rate']*100:.1f}%")
        if data.get("hold_days"):
            h = data["hold_days"]
            print(f"  持有交易日：均值 {h['mean']}  中位 {h['median']}  "
                  f"最短 {h['min']}  最长 {h['max']}")
        if data.get("out_csv"):
            print(f"  明细 {data['out_csv']}")
    elif cmd == "snapshot":
        b = data.get("base") or {}
        print(f"基础层 {b.get('path')}  {b.get('rows'):,} 行 × {b.get('codes')} 码  "
              f"sha256={str(b.get('sha256'))[:16]}…")
        ind = data.get("ind")
        if ind:
            print(f"衍生层 {ind.get('path')}  {ind.get('rows'):,} 行 × {ind.get('codes')} 码  "
                  f"列 {','.join(ind.get('columns') or [])}")
        print(f"区间 {data.get('period')}  耗时 {data.get('seconds')}s  "
              f"manifest {data.get('manifest')}")
    elif cmd == "returns":
        m = data.get("metrics") or {}
        ann = m.get("annual_return", m.get("annualized"))
        sh = m.get("sharpe")
        print(f"收益率路径 {data.get('start')}~{data.get('end')}  {m.get('days')} 个交易日"
              f"（初始净值 {data.get('initial')}）")
        print(f"  期末净值 {data.get('nav_final')}  总收益 {(m.get('total_return') or 0) * 100:+.2f}%  "
              f"年化 {(ann or 0) * 100:+.2f}%  "
              f"夏普 {'—' if sh is None else f'{sh:.2f}'}  "
              f"回撤 {-(m.get('max_drawdown') or 0) * 100:.2f}%")
        if data.get("out_csv"):
            print(f"  明细 {data['out_csv']}")
    elif cmd == "runs list":
        rows = data.get("runs") or []
        print(f"产物区 {data.get('root')}"
              f"{('（策略 ' + data['strategy'] + '）') if data.get('strategy') else ''}：{data.get('count')} 条")
        for r in rows:
            def _p(k, _r=r):
                v = _r.get(k)
                return f"{v * 100:+.2f}%" if isinstance(v, (int, float)) else "—"

            def _dd(_r=r):
                v = _r.get("max_drawdown")
                return f"-{v * 100:.2f}%" if isinstance(v, (int, float)) else "—"

            print(f"  {r['strategy']:<16} {r['when']} {r['mode']:<7} "
                  f"{r.get('start') or '?'}-{r.get('end') or '?'} "
                  f"收益 {_p('total_return'):>9} 回撤 {_dd():>9} "
                  f"夏普 {r.get('sharpe') if r.get('sharpe') is not None else '—':>6} "
                  f"成交 {r.get('trades') if r.get('trades') is not None else '—':>5}")
    elif cmd == "loop journal":
        rows = data.get("entries") or []
        print(f"台账 {len(rows)} 条（自 seq {data.get('since_seq')}，最新 {data.get('seq')}）")
        for r in rows:
            print(f"  #{r['seq']:>4} r{r.get('round')} {r.get('actor')}/{r.get('source'):<6} "
                  f"{r.get('kind'):<20} {_short(r.get('payload'))}")
    else:
        print(json.dumps(data, ensure_ascii=False, indent=1))


def _short(v: Any) -> str:
    s = json.dumps(v, ensure_ascii=False) if not isinstance(v, str) else v
    return s if len(s) <= 90 else s[:87] + "..."


def _get(data: list[str], key: str, i: int) -> str:
    if i + 1 >= len(data):
        raise BadArgs(f"{key} 缺少值")
    return data[i + 1]


def _setup_stdio() -> None:
    """人机双接口的编码兜底（2026-10-01，全项目 review 发现）。

    本机 `chcp=936`（GBK）时，打印 ⚠/⏳/✅ 等符号会 `UnicodeEncodeError` ——
    实测 `python -m strategy --help` rc=1（traceback 直接冒到用户面前）、
    `loop status`/`loop step` 在状态已落盘后 rc=3，调用方会误判步骤失败并可能重跑。
    处置按"非交互可降级"（AGENTS.md 硬性约定 2）分场景：
      · **管道/文件**（Agent 调用为主）→ UTF-8：调用方按 UTF-8 读，符号与中文都正确；
      · **交互终端**（本机 GBK）→ 保持 locale 编码、只把不可编码字符降级为 `?`：
        中文正常显示，不会因一个符号整条输出崩掉。
    """
    for s in (sys.stdout, sys.stderr):
        try:
            if getattr(s, "isatty", lambda: False)():
                s.reconfigure(errors="replace")
            else:
                s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:                       # noqa: BLE001 —— 环境不支持 reconfigure 时静默跳过
            pass


def main(argv: list[str] | None = None) -> int:
    _setup_stdio()
    argv = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in argv
    argv = [a for a in argv if a != "--json"]

    if not argv or argv[0] in {"-h", "--help", "help"}:
        print(USAGE)
        return 0 if argv else 2

    cmd = (" ".join(argv[:2]) if len(argv) >= 2 and argv[0] in ("loop", "runs", "study")
           else (argv[0] if argv else ""))
    try:
        if len(argv) >= 2 and argv[0] == "loop":
            return _loop(argv[1:], cmd, as_json)
        if len(argv) >= 2 and argv[0] == "runs":
            return _runs(argv[1:], cmd, as_json)
        if len(argv) >= 2 and argv[0] == "study":
            return _study(argv[1:], cmd, as_json)
        if argv and argv[0] == "snapshot":
            return _snapshot(argv[1:], cmd, as_json)
        if argv and argv[0] == "returns":
            return _returns(argv[1:], cmd, as_json)
        raise BadArgs(f"未知命令 {argv[0]}（python -m strategy --help）")
    except BadArgs as e:
        return _err(cmd or "strategy", e.code, e.message, as_json, 2)
    except StrategyError as e:
        return _err(cmd or "strategy", e.code, e.message, as_json, 1)
    except Exception as e:  # noqa: BLE001 —— 兜底对齐退出码 3
        return _err(cmd or "strategy", "error", f"{type(e).__name__}: {e}", as_json, 3)


def _returns(args: list[str], cmd: str, as_json: bool) -> int:
    """returns 子命令：验收 oracle（收益率路径净值）—— 2026-09-30 CLI 审计 P2-7 补 CLI。

    🔴 `--annual-days`（2026-10-02 全项目审查 SP-05 修）：原先**写死走 `metrics(rows)` 的
    缺省 244**，而加密域的口径是 **365**（`sim_core::perf::metrics_with_days`；
    加密引擎 `--json` 报的 `perf.annual_days` 就是 365）。同一份数据用这个 CLI 验收
    加密策略，夏普会差 **√(365/244) ≈ 22%** —— 且报出来的 `annual_days` 字段是 244，
    看上去"有口径标注"，实际是错的。缺省仍是 244（A 股口径不变）。
    """
    opts = {"--bars": "", "--weights": "", "--price-col": "close", "--out": ""}
    initial = 1.0
    annual_days = 244.0                     # A 股缺省；加密传 --annual-days 365
    i = 0
    while i < len(args):
        k = args[i]
        if k in opts:
            opts[k] = _get(args, k, i)
            i += 2
        elif k == "--initial":
            initial = float(_get(args, "--initial", i))
            i += 2
        elif k == "--annual-days":
            annual_days = float(_get(args, "--annual-days", i))
            if not (annual_days > 0):
                raise BadArgs(f"--annual-days 须为正，实际 {annual_days}")
            i += 2
        elif k.startswith("-"):
            raise BadArgs(f"未知参数 {k}")
        else:
            raise BadArgs(f"多余的位置参数 {k!r}")
    missing = [k for k in ("--bars", "--weights") if not opts[k]]
    if missing:
        raise BadArgs("returns 缺少 " + "、".join(missing))
    from .returns_oracle import metrics, nav_from_weights

    rows = nav_from_weights(opts["--bars"], opts["--weights"],
                            price_col=opts["--price-col"], initial=initial)
    if not rows:
        return _err(cmd, "no_data",
                    "收益率路径为空（检查 bars/weights 的 time·ts_code 是否对得上）", as_json, 1)
    m = metrics(rows, annual_days=annual_days)
    out_csv = opts["--out"]
    if out_csv:
        import csv
        os.makedirs(os.path.dirname(out_csv) or ".", exist_ok=True)
        tmp = out_csv + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(["time", "ret", "nav"])
            w.writerows(rows)
        os.replace(tmp, out_csv)
    data = {
        "bars": opts["--bars"], "weights": opts["--weights"],
        "price_col": opts["--price-col"], "initial": initial,
        "rows": len(rows), "start": rows[0][0], "end": rows[-1][0],
        "nav_final": round(rows[-1][2], 6), "metrics": m,
        "out_csv": out_csv or None,
    }
    _ok(cmd, data, as_json)
    return 0


def _snapshot(args: list[str], cmd: str, as_json: bool) -> int:
    """snapshot 命令组：基础层（行情定格）+ 衍生层（fin-sql 插件）两件套导出。

    ⚠️ **已退役（2026-09-28 直连改造）** —— 三处文档（backtest-cli / strategy-dev /
    已知陷阱）都把它写成"退役机制"，但 CLI 仍作为正常功能暴露，且它造的**前复权**
    基础层与双视图消费侧（后复权信号 + 原始价撮合）口径不一致；直连 `fin_sql` 配方在
    它的连接下也必然失败（视图在另一条连接里）。**新回测请直接用 `bars="lake"`**。
    2026-10-01（全项目 review）保留入口但加显式弃用警告（人读走 stderr，`--json` 走
    `deprecated` 字段），避免"文档说退役、命令照跑"的认知分裂。
    """
    import sys as _sys
    _dep = ("snapshot 已退役（2026-09-28 直连改造）：回测数据源请直接用 bars=\"lake\" 双视图。"
            "本命令仅用于复现历史快照产物，其基础层是**前复权**、与双视图口径不一致。")
    if not as_json:
        print(f"[deprecated] {_dep}", file=_sys.stderr)
    opts = {"--pool": "", "--start": "", "--end": "", "--out": "",
            "--ind-out": "", "--fin-sql": "", "--manifest": ""}
    limit = 0
    i = 0
    while i < len(args):
        k = args[i]
        if k in opts:
            opts[k] = _get(args, k, i)
            i += 2
        elif k == "--limit":
            limit = int(_get(args, "--limit", i))
            i += 2
        elif k.startswith("-"):
            raise BadArgs(f"未知参数 {k}")
        else:
            raise BadArgs(f"多余的位置参数 {k!r}")
    missing = [k for k in ("--pool", "--start", "--end", "--out") if not opts[k]]
    if missing:
        raise BadArgs(f"snapshot 缺少参数：{', '.join(missing)}")
    from .snapshot import run_snapshot
    data = run_snapshot(
        spec=[s.strip() for s in opts["--pool"].split(",") if s.strip()],
        start=opts["--start"], end=opts["--end"], out=opts["--out"],
        ind_out=opts["--ind-out"] or None, fin_sql=opts["--fin-sql"] or None,
        limit=limit, manifest_path=opts["--manifest"] or None)
    if isinstance(data, dict):          # 机器接口同步标注退役（见函数 docstring）
        data.setdefault("deprecated", _dep)
    _ok(cmd, data, as_json)
    return 0


def _study(args: list[str], cmd: str, as_json: bool) -> int:
    """study 命令组：events（事件研究）/ trades（成交配对）——口径正本 study.py。"""
    if not args:
        raise BadArgs("study 缺少子命令（events/trades）")
    act, rest = args[0], args[1:]
    opts: dict[str, str] = {}
    i = 0
    while i < len(rest):
        k = rest[i]
        if k in ("--bars", "--ind", "--start", "--end", "--windows", "--yoy-min",
                 "--diff-q", "--index", "--out", "--run"):
            opts[k] = _get(rest, k, i)
            i += 2
        elif k.startswith("-"):
            raise BadArgs(f"未知参数 {k}")
        else:
            raise BadArgs(f"多余的位置参数 {k!r}")

    from . import study as S
    if act == "events":
        for need in ("--bars", "--ind", "--start", "--end"):
            if not opts.get(need):
                raise BadArgs(f"study events 缺少 {need}")
        data = S.study_events(
            bars=opts["--bars"], ind=opts["--ind"], start=opts["--start"], end=opts["--end"],
            windows=S._windows_arg(opts.get("--windows", "21,63")),
            yoy_min=float(opts.get("--yoy-min", "0")),
            diff_q=float(opts.get("--diff-q", "0")),
            index_code=opts.get("--index", "000300.SH"),
            out_csv=opts.get("--out"))
    elif act == "trades":
        if not opts.get("--run"):
            raise BadArgs("study trades 缺少 --run <run目录>")
        data = S.study_trades(run_dir=opts["--run"], bars=opts.get("--bars") or None,
                              out_csv=opts.get("--out"))
        data.pop("pairs", None)          # 人读/JSON 不带全量明细（CSV 里有）
    else:
        raise BadArgs(f"未知 study 子命令 {act}（events/trades）")
    _ok(cmd, data, as_json)
    return 0


def _runs(args: list[str], cmd: str, as_json: bool) -> int:
    """runs 命令组：list（产物区检索；命名与落盘正本见 apps/strategy/reports.py）。"""
    if not args or args[0] != "list":
        raise BadArgs("runs 缺少子命令（list）")
    name, root = "", ""
    i = 1
    while i < len(args):
        k = args[i]
        if k == "--root":
            root = _get(args, "--root", i)
            i += 2
        elif k.startswith("-"):
            raise BadArgs(f"未知参数 {k}")
        else:
            name = k
            i += 1
    from .reports import DEFAULT_ROOT, list_runs
    rows = list_runs(root or None, name or None)
    _ok(cmd, {"root": root or DEFAULT_ROOT, "strategy": name or None,
              "count": len(rows), "runs": rows}, as_json)
    return 0


def _loop(args: list[str], cmd: str, as_json: bool) -> int:
    if not args:
        raise BadArgs("loop 缺少子命令（init/status/step/review/journal/resume）")
    act = args[0]
    rest = args[1:]

    # 参数解析（手写，项目惯例）
    work = name = action = note = payload_json = payload_file = ""
    baseline_id = ""
    ttl = 30
    since_seq = 0
    step_name = ""
    pos: list[str] = []
    i = 0
    while i < len(rest):
        k = rest[i]
        if k == "--work":
            work = _get(rest, "--work", i)
            i += 2
        elif k == "--name":
            name = _get(rest, "--name", i)
            i += 2
        elif k == "--baseline-id":
            baseline_id = _get(rest, "--baseline-id", i)
            i += 2
        elif k == "--action":
            action = _get(rest, "--action", i)
            i += 2
        elif k == "--note":
            note = _get(rest, "--note", i)
            i += 2
        elif k == "--payload":
            payload_json = _get(rest, "--payload", i)
            i += 2
        elif k == "--payload-file":
            payload_file = _get(rest, "--payload-file", i)
            i += 2
        elif k == "--ttl":
            ttl = int(_get(rest, "--ttl", i))
            i += 2
        elif k == "--since-seq":
            since_seq = int(_get(rest, "--since-seq", i))
            i += 2
        elif k.startswith("-"):
            raise BadArgs(f"未知参数 {k}")
        else:
            pos.append(k)
            i += 1

    if not work:
        raise BadArgs("缺少 --work <目录>")

    def payload() -> dict[str, Any]:
        if payload_file:
            with open(payload_file, encoding="utf-8") as f:
                return json.load(f)
        if payload_json:
            try:
                return json.loads(payload_json)
            except json.JSONDecodeError as e:
                raise BadArgs(f"--payload 不是合法 JSON: {e}") from e
        return {}

    if act == "init":
        loop = Loop.init(work, name, {"id": baseline_id or "buy_and_hold", "kind": "买入持有"})
        _ok(cmd, {"name": loop.state.name, "work": str(loop.work),
                  "baseline": loop.state.baseline}, as_json)
        return 0

    loop = Loop.load(work)

    if act == "status":
        _ok(cmd, loop.resume_info(), as_json)
        return 0
    if act == "resume":
        info = loop.resume_info()
        _ok(cmd, info, as_json)
        return 0
    if act == "journal":
        entries = loop.journal(since_seq)
        _ok(cmd, {"since_seq": since_seq, "seq": loop.state.seq, "entries": entries}, as_json)
        return 0
    if act == "review":
        if not action:
            raise BadArgs("缺少 --action confirm|rewrite|reject")
        rv = loop.respond(action, note=note)
        _ok(cmd, {"id": rv.id, "point": rv.point, "status": rv.status,
                  "action": (rv.response or {}).get("action"), "note": note}, as_json)
        return 0
    if act == "step":
        if not pos:
            raise BadArgs(f"step 缺少步名（顺序：{' → '.join(STEPS)}）")
        step_name = pos[0]
        pl = payload()
        # —— backtest 步自动管线（payload 带 strategy+bars 时）——
        out = loop.step(step_name, pl, ttl_minutes=ttl)
        _ok(cmd, out, as_json)
        return 0

    if act == "iterate":
        # 2026-09-29 补缺：loop.iterate() 一直存在但 CLI 未接（round3 实战踩到）
        out = loop.iterate()
        _ok(cmd, out, as_json)
        return 0

    raise BadArgs(f"未知 loop 子命令 {act}")


if __name__ == "__main__":
    sys.exit(main())
