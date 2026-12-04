# -*- coding: utf-8 -*-
r"""模拟盘（P6，第三档）—— **逐日推进的连续账户**。

与回测的关系：同一套会计、同一个引擎，唯一差别是**每天只跑一次、账户从磁盘续跑**。
所以「跑 N 天」的终态必须与「一次跑 N 天」等价（判据见 `_P6_逐日重放.py`：
严格档逐位一致 / 接近档 ≤2 笔且现金差 ≤0.5% 初始资金）。

用法（CLI 入口：`python -m strategy paper --strategy … --start … --end … --dir …`；
也可直接调 Python API）：

    from strategy.paper import run_paper
    res = run_paper(
        strategy=r"...\b2_lowvol.py",
        bars=r"...\inputs\bars.day.parquet",   # 全区间快照（缺失的 bar 不会凭空出现）
        start="20260901", end="20260930",
        capital=100_000, account_dir=r"...\工作区\某策略_模拟盘",
        exe=r"E:\A-data\scripts\md_tools\target\release\strategy.exe",
    )

账户目录结构（**这就是"模拟盘状态"**，可直接备份/续跑）：

    <account_dir>/
      cursor.json          # {"last_day": "…", "days_done": N, "capital": …}
      account.json         # 全精度账户（Pf::snapshot_full），下一日 --resume-from
      pending.json         # 未成交挂单（跨日续挂）
      entries.parquet      # 全区间开仓边沿（signals 的产物，一次算好）
      state/               # 最新一日 的 state 三件套（manage 的输入）
      days/<YYYY-MM-DD>/   # 逐日产物：decisions.parquet + result.json
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

import pandas as pd

from .managed import ManageResult, bars_time_type, merge, write_decisions, write_parquet_atomic


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    """原子写 JSON（`.tmp` + `os.replace`）—— 状态载体不许半截（DEF-20261110-73）。"""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _last_completed_day(days_dir: Path, before: str | None = None) -> str | None:
    """`days/<日>/result.json` 存在的那些日子里最大的一个（= 真正做完的最后一天）。

    `before` 给了就只取**严格早于它**的日子 —— 游标指向的那天自己没做完时，回退必须退到它
    **前面**，不能取"全局最大"（那会跨过窟窿：实测 01-05 缺 result.json、01-06/07 有的话，
    取全局最大会退到 01-07 而把 01-05 永久跳过）。
    """
    if not days_dir.exists():
        return None
    done = {p.parent.name for p in days_dir.glob("*/result.json")}
    if before is not None:
        done = {d for d in done if d < before}
    return max(done) if done else None


def _run_exe(exe: str, bars: str, decisions: str, fill_mode: str, defer_max: int,
             extra: list[str]) -> dict[str, Any]:
    """调 `strategy.exe backtest`，返回 envelope data（失败抛 RuntimeError）。"""
    import subprocess

    cmd = [exe, "backtest", "--bars", bars, "--decisions", decisions,
           "--fill-mode", fill_mode, "--defer-max", str(defer_max), *extra, "--json"]
    p = subprocess.run(cmd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    t = p.stdout
    i = t.find("{")
    if i < 0:
        raise RuntimeError(f"引擎无输出 rc={p.returncode}: {t[:200]}{p.stderr[:300]}")
    d = json.loads(t[i:])
    if not d.get("ok"):
        raise RuntimeError(f"引擎拒绝：{d['error']['code']} {d['error']['message'][:300]}")
    return d["data"]


def run_paper(
    *,
    strategy: str,
    bars: str,
    entries_parquet: str,
    start: str,
    end: str,
    capital: float,
    account_dir: str,
    exe: str,
    fill_mode: str = "next_open",
    sell_fill: str = "close",
    defer_max: int = 3,
    manage_fn=None,
    strategy_obj: Any = None,
    t_ty: str | None = None,
    ind_path: str | None = None,
    resume: bool = True,
) -> dict[str, Any]:
    """逐日推进模拟盘。

    `entries_parquet` 由调用方先用 `pipeline.run_to_parquet` 算好（signals 是向量化的，
    一次算全区间最省）；本函数只负责**按交易日推进账户**。
    `resume=True`（缺省）时从 `account_dir` 的 `cursor.json` 接着跑，否则清空重来。
    """
    adir = Path(account_dir)
    adir.mkdir(parents=True, exist_ok=True)
    cursor_p = adir / "cursor.json"
    account_p = adir / "account.json"
    pending_p = adir / "pending.json"
    state_dir = adir / "state"
    days_dir = adir / "days"
    # 累计权益历史（2026-10-21 X1）：跨进程续跑也必须保住 ⇒ 落 adir 根，
    # 不随 `state/` 每日滚动被清掉（`state/equity.parquet` 每天从它重建）。
    eq_hist_p = adir / "equity_hist.parquet"

    if not resume:
        for p in (cursor_p, account_p, pending_p, eq_hist_p):
            if p.exists():
                p.unlink()
        shutil.rmtree(state_dir, ignore_errors=True)

    cur = json.loads(cursor_p.read_text(encoding="utf-8")) if cursor_p.exists() else {}
    done_until = cur.get("last_day")
    # 🔴 DEF-20261110-73（2026-11-30）：cursor 是**续跑的唯一真相** ⇒ 它记的那一天必须真有
    #    "做完"的证据（`days/<日>/result.json`）。中途被杀 / 落盘失败会留下"推进了但没做完"的
    #    游标，重跑就会从那天之后接着走 —— 那一天的账户/持仓是残片，而且**不会有任何一层报错**。
    #    这里回退到最后一天**真的有** result.json 的日子；一天都没有 ⇒ 从头开始。
    if done_until:
        _want = days_dir / str(done_until) / "result.json"
        if not _want.exists():
            _fb = _last_completed_day(days_dir, before=str(done_until))
            print(f"[paper] ⚠️ cursor.last_day={done_until} 但 {_want} 不存在 ⇒ "
                  f"视为**未完成**，回退到 {_fb or '（无）'} 重做该日（DEF-20261110-73）",
                  file=sys.stderr)
            done_until = _fb
            cur = {"last_day": _fb,
                   "days_done": len(list(days_dir.glob("*/result.json"))) if days_dir.exists() else 0,
                   "capital": cur.get("capital")}
            _atomic_write_json(cursor_p, cur)

    eb = pd.read_parquet(entries_parquet)
    eb = eb.loc[eb["action"] == "buy"].copy() if "action" in eb.columns else eb
    if t_ty is None:
        t_ty = bars_time_type(bars)

    import duckdb

    # 🔴 日期一律规范成 `YYYY-MM-DD`：bars 的 `time` 是 DATE ⇒ `CAST(... AS VARCHAR)` 得
    #    `2026-06-01`；调用方传 `20260601` 的话 BETWEEN 恒为假 ⇒ **推进 0 天**（实测踩过）。
    def _iso(s: str) -> str:
        t = str(s).replace("-", "")
        return f"{t[:4]}-{t[4:6]}-{t[6:8]}" if len(t) >= 8 else str(s)

    start, end = _iso(start), _iso(end)
    con = duckdb.connect()
    q = lambda s: str(s).replace("'", "''")
    all_days = [r[0] for r in con.execute(
        # 🔴 必须 `CAST(CAST(time AS DATE) AS VARCHAR)`：bars 的 time 可能是 TIMESTAMP，
        #    直接 `CAST(time AS VARCHAR)` 会带回 `00:00:00` ⇒ 目录名变成
        #    `2026-06-01 00:00:00`（Windows 上非法路径字符，实测报 WinError 123），
        #    而且与决策侧的 `2026-06-01` 永远不相等（匹配全空）。
        f"SELECT DISTINCT CAST(CAST(time AS DATE) AS VARCHAR) d FROM read_parquet('{q(bars)}') "
        f"WHERE CAST(CAST(time AS DATE) AS VARCHAR) BETWEEN '{q(start)}' AND '{q(end)}' "
        f"ORDER BY 1"
    ).fetchall()]
    todo = [d for d in all_days if done_until is None or d > done_until]
    if not todo:
        return {"ok": True, "skipped": True, "reason": f"已推进到 {done_until}", "days": 0}

    # 🔴  必须显式传给引擎（缺省是 1e6）：第一版忘了传 ⇒ 账户从 100 万起步，
    #    与基准（10 万）完全不是一回事，实测 65 天只成交 3 笔 vs 基准 21 笔。
    base_extra = ["--sell-fill", sell_fill, "--capital", str(capital)]

    last_result = None
    n_trades = 0
    _done_n = int(cur.get("days_done") or 0)      # 已确认完成的天数（滚回时已按实际目录数重算）
    for d in todo:
        day_dir = days_dir / d
        day_dir.mkdir(parents=True, exist_ok=True)
        # ① 当日开仓决策（信号边沿）
        # 🔴 用 `strftime` 取日期，不能 `astype(str)`：决策的 time 常是
        #    `Timestamp('2026-06-01 00:00:00')`，`astype(str)` 带时分秒 ⇒ 与 `2026-06-01`
        #    永不相等 ⇒ **每天 0 条开仓决策**（实测：65 天只成交 3 笔 vs 基准 21 笔）。
        buy_d = eb.loc[pd.to_datetime(eb["time"]).dt.strftime("%Y-%m-%d") == d]
        # ② manage 出场（有 state 才有 —— 第一天还没持仓，跳过）
        mgr_dec = None
        if state_dir.exists() and manage_fn is not None:
            mgr = manage_fn(strategy_obj or strategy, str(state_dir), bars_path=bars,
                            anchors_dir=str(state_dir), capital=capital,
                            ind_path=ind_path)
            if not mgr.decisions.empty:
                m = (pd.to_datetime(mgr.decisions["time"]).dt.strftime("%Y-%m-%d") == d)
                if m.any():
                    mgr_dec = mgr.decisions.loc[m].reset_index(drop=True)
        dec = (merge(buy_d, ManageResult(decisions=mgr_dec, blocks=[], scales=[],
                                         events=0, seconds=0.0))
               if mgr_dec is not None and not mgr_dec.empty else buy_d)
        dec_p = day_dir / "decisions.parquet"
        write_decisions(dec, bars, str(dec_p), t_ty=t_ty)

        # ③ 引擎：截断到今日 + 挂单跨日 + 账户续跑
        new_state = day_dir / "state"
        extra = list(base_extra) + [
            "--as-of", d,
            "--pending-in", str(pending_p), "--pending-out", str(pending_p),
            "--emit-account", str(account_p), "--emit-state", str(new_state),
        ]
        if account_p.exists():
            extra += ["--resume-from", str(account_p)]
        r = _run_exe(exe, bars, str(dec_p), fill_mode, defer_max, extra)
        n_trades += len(r.get("trades") or [])
        (day_dir / "result.json").write_text(
            json.dumps({"trades": len(r.get("trades") or []),
                        "rejects": len(r.get("rejects") or []),
                        "cash_final": (r.get("stats") or {}).get("cash_final")},
                       ensure_ascii=False), encoding="utf-8")
        # 🔴 2026-10-21 审查 X1（P0）：state/equity.parquet 必须是**累计**权益曲线。
        #    修前两个错叠加：① 引擎的日级权益现金起点恒为 `capital`、段初持仓不计市值 ⇒
        #    769 行恒 100000（实际 cash 812 + 2 持仓）；② `--as-of` 没截断权益横轴 ⇒
        #    曲线里含**未来日期**（实测只推进到 06-05、权益表排到 08-31）。
        #    后果不止"报告错"：策略 `manage` 用 `ctx.equity()` 算回撤 ⇒ 恒为 0 ⇒ 风控永不触发。
        _new_eq_p = new_state / "equity.parquet"
        if _new_eq_p.exists():
            _b = pd.read_parquet(_new_eq_p)
            if eq_hist_p.exists():
                _a = pd.read_parquet(eq_hist_p)
                _c = pd.concat([_a, _b], ignore_index=True) \
                    .drop_duplicates(subset=["date"], keep="last") \
                    .sort_values("date").reset_index(drop=True)
            else:
                _c = _b.sort_values("date").reset_index(drop=True)
            # 🔴 原子 + 读回（DEF-20261110-83，2026-11-11）：`equity_hist.parquet` 是
            # **跨进程续跑**的状态载体（见文件头 account 目录结构），每天都覆盖写两次；
            # 直写 `to_parquet` 中途抛错/磁盘满/进程被杀 ⇒ 半截 parquet，下一日 manage
            # 拿残缺权益曲线算回撤，**没有任何一层会报错**。
            # 正本 = `managed.write_parquet_atomic`（`.tmp` + 读回行数 + `os.replace`）。
            write_parquet_atomic(_c, eq_hist_p)
            write_parquet_atomic(_c, _new_eq_p)
        # ④ state 滚动：把本日 state 作为下一日 manage 的输入
        shutil.rmtree(state_dir, ignore_errors=True)
        shutil.copytree(new_state, state_dir)
        # ⑤ **提交点 = cursor**（DEF-20261110-73，2026-11-30）：
        #    此前 `cursor_p.write_text(...)` 与 `todo.index(d)` 并用 ⇒ ① 非原子（半截 JSON 让
        #    下次启动直接抛 JSONDecodeError）；② 只要在写游标之后、下一日之前任何一步抛错/被杀，
        #    游标就已经指向"没做完"的那天，重跑跳过它。现在：**先校验本日产物齐**，再**原子写**，
        #    而且一定是循环体最后一步；失败时异常向上抛，游标留在上一个已完成日 ⇒ 重跑会重做该日。
        if not (day_dir / "result.json").exists() or not state_dir.exists():
            raise RuntimeError(
                f"paper 第 {d} 天产物不齐（result.json/state 缺失）⇒ 拒绝推进游标；"
                f"重跑会重做该日")
        _done_n += 1
        _atomic_write_json(cursor_p, {
            "last_day": d, "days_done": _done_n,
            "capital": capital, "strategy": str(strategy)})
        cur = {"last_day": d, "days_done": _done_n, "capital": capital}
        last_result = r

    return {
        "ok": True, "days": len(todo), "first": todo[0], "last": todo[-1],
        "trades": n_trades,
        "cash_final": (last_result or {}).get("stats", {}).get("cash_final"),
        "account_dir": str(adir),
    }
