# -*- coding: utf-8 -*-
"""刷新角色健康判据（2026-12-03「一个策略一个容器」的配套）。

## 为什么需要它

合并成一个容器后，**healthcheck 若只看决策轮，刷新死了没人知道**——
容器会一直"健康"，而信号表永远停在旧日期（正是 12-03 早上那种"在跑但空转"）。
所以 healthcheck = `live_core.health`（决策侧）`&&` 本模块（刷新侧）。

## 三条判据（任一不满足 ⇒ rc=1）

1. **心跳新鲜**：`<state>/refresh_heartbeat.json` 的 `ts` 距今 ≤ `--max-age-s`（默认为
   2×刷新间隔 + 600s 容差）。缺失/读不懂/超期 ⇒ 红（守护进程死了或卡住）。
2. **上一轮成功**：心跳里 `rc == 0`。持续失败（比如 lake 读不到）⇒ 红 ——
   "刷新在跑但一直在失败"与"刷新没跑"一样不能用。
3. **信号表新鲜**：目标 parquet 的 **mtime** 距今 ≤ `--max-age-s`。
   注意判的是 mtime 不是内容时间：内容上界受上游数据限制（日更没落库时 t_max 就不动），
   而"这一轮有没有真的重算过"只有 mtime 记得住。

输出：一行人类可读 + `--json` 给 envelope；rc 0/1。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path


def _age_s(ts_iso: str) -> float | None:
    try:
        t = datetime.fromisoformat(ts_iso)
    except (TypeError, ValueError):
        return None
    return (datetime.now(tz=None) - t).total_seconds()


def _find_proc(token: str) -> bool:
    """扫 `/proc/*/cmdline` 找含 token 的进程（容器内可见 PID 1 的子进程）。

    非 Linux / 无 /proc（本机 Windows 跑单测）⇒ 返回 True（不把"没法查"判成红）。
    """
    base = Path("/proc")
    if not base.exists():
        return True
    try:
        for d in base.iterdir():
            if not d.name.isdigit():
                continue
            try:
                cmd = (d / "cmdline").read_bytes().replace(b"\x00", b" ").decode(
                    "utf-8", "replace")
            except OSError:
                continue
            if token in cmd and "refresh_health" not in cmd:
                return True
    except OSError:
        return True
    return False


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="live_crypto.refresh_health",
                                 description="刷新角色健康判据（心跳 + 上一轮结果 + 表 mtime）")
    ap.add_argument("--heartbeat", default="/state/refresh_heartbeat.json")
    ap.add_argument("--signal", default="/state/signal.parquet")
    ap.add_argument("--max-age-s", type=float,
                    default=float(2400))      # 2×900s 刷新间隔 + 600s 容差 = 40min
    ap.add_argument("--proc-match", default="refresh_daemon",
                    help="要求在 /proc 里能找到一个 cmdline 含该串的进程（空串 = 不检查）")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    problems: list[str] = []
    info: dict = {"schema": 1, "ok": False, "heartbeat": a.heartbeat,
                  "signal": a.signal, "max_age_s": a.max_age_s}

    # ① 进程存活（最快的一条）：守护被 kill / 崩掉 ⇒ 立刻红，不必等心跳超期
    if a.proc_match:
        alive = _find_proc(a.proc_match)
        info["proc_alive"] = alive
        if not alive:
            problems.append(f"刷新守护进程不在（/proc 里找不到 {a.proc_match}）")

    hb = Path(a.heartbeat)
    if not hb.exists():
        problems.append("心跳文件缺失（刷新守护没跑过）")
    else:
        try:
            rec = json.loads(hb.read_text(encoding="utf-8"))
        except Exception as e:                          # noqa: BLE001
            problems.append(f"心跳读不懂：{type(e).__name__}")
            rec = {}
        age = _age_s(str(rec.get("ts") or ""))
        info["heartbeat_age_s"] = None if age is None else round(age, 1)
        info["heartbeat_rc"] = rec.get("rc")
        if age is None:
            problems.append("心跳缺 ts / ts 读不懂")
        elif age > a.max_age_s:
            problems.append(f"心跳超期：{age/60:.1f} 分钟 > 上限 {a.max_age_s/60:.1f} 分钟"
                            "（刷新守护死了或卡住）")
        if rec.get("rc") not in (0, None) and int(rec.get("rc") or 1) != 0:
            problems.append(f"上一轮刷新失败 rc={rec.get('rc')}（旧表仍可用，但要看得见）")

    sp = Path(a.signal)
    if not sp.exists():
        problems.append(f"信号表不存在：{sp}")
    else:
        m_age = time.time() - sp.stat().st_mtime
        info["signal_mtime_age_s"] = round(m_age, 1)
        if m_age > a.max_age_s:
            problems.append(f"信号表 {m_age/60:.1f} 分钟没被重算过 > 上限 "
                            f"{a.max_age_s/60:.1f} 分钟")

    info["ok"] = not problems
    info["problems"] = problems
    if a.json:
        print(json.dumps(info, ensure_ascii=False))
    else:
        print(("刷新角色 OK" if not problems else "刷新角色 RED：") +
              ("" if not problems else "；".join(problems)))
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
