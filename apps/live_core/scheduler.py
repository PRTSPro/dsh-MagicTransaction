# -*- coding: utf-8 -*-
r"""scheduler.py —— 实盘容器的**常驻调度器**（容器的主进程）。

## 为什么调度器在容器里，而不是宿主 cron

老板要求「**容器可重建**」：宿主 cron 会让"容器的运行时刻"变成宿主机的配置 —
换机器、重建容器、回滚版本时都要同步改宿主，且**看不见**（不在 git 里）。
调度器在容器内 ⇒ 调度规则随镜像走，`docker compose up -d` 即可复现全部行为。

## 时间口径（**两个容器不同，写死别改**）

| role | 时区 | 触发 | 为什么 |
|:--|:--|:--|:--|
| `ashare` | **Asia/Shanghai** | 每交易日 `ADATA_ASHARE_RUN_AT`（缺省 17:40） | A 股按北京时间；🔴 容器**必须** `TZ=Asia/Shanghai` —— Docker 默认 UTC 会让"日历应到日"错一天 = **前视一天** |
| `crypto` | **UTC** | 每 UTC 日 `ADATA_CRYPTO_RUN_AT`（缺省 00:05）+ 每 N 分钟对账 | 加密按 UTC；资金费 00/08/16 UTC |

## 安全动作

* **单飞**：同一 role 只允许一个实例（`<state>/scheduler.lock`，pid + 启动时间；陈旧即回收）
* **心跳**：每轮写 `<state>/heartbeat.json`（`live_core.health` H4 判它）
* **优雅退出**：SIGTERM/SIGINT ⇒ 收尾后退出（docker stop 默认给 10s）
* **失败不自杀**：一次任务失败只记 `<state>/scheduler.log`，下轮重试 ——
  容器重启解决不了"数据还没日更完"，重启循环只会掩盖问题

## 本轮的边界（诚实标注）

`crypto` 的执行层（下单/对账）**尚未接线**：`_crypto_tick` 目前只做"通道探活 + 写心跳"，
真正的调仓逻辑等 `apps/live_crypto` 的执行层落地后接进来（P4）。**不许**在没接线的状态下
让容器看起来"在交易"—— 所以它现在明确打印 `[crypto] 执行层未接线`。
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from live_core import health, version  # noqa: E402

ROLES = ("ashare", "crypto")
_STOP = threading.Event()


def _now(tz_name: str) -> datetime:
    if tz_name == "UTC":
        return datetime.now(timezone.utc)
    # Asia/Shanghai = UTC+8（无夏令时）—— 不引 zoneinfo，避免容器缺 tzdata 时静默退化成 UTC
    return datetime.now(timezone(timedelta(hours=8)))


def _log(st: Path, msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {msg}"
    print(line, flush=True)
    try:
        st.mkdir(parents=True, exist_ok=True)
        with open(st / "scheduler.log", "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass                                        # 日志写不进去不该拖垮调度


def _acquire_lock(st: Path) -> Path:
    """单飞：同 role 只允许一个调度器。陈旧锁（pid 不活）直接回收。"""
    st.mkdir(parents=True, exist_ok=True)
    lock = st / "scheduler.lock"
    if lock.exists():
        try:
            old = int(lock.read_text(encoding="utf-8").split()[0])
        except (OSError, ValueError, IndexError):
            old = -1
        if old > 0 and old != os.getpid() and _pid_alive(old):
            raise SystemExit(f"已有调度器在跑（pid={old}，锁 {lock}）—— 拒绝起第二个")
        _log(st, f"[warn] 回收陈旧锁（pid={old}）")
    lock.write_text(f"{os.getpid()} {time.strftime('%Y-%m-%dT%H:%M:%S')}\n", encoding="utf-8")
    return lock


def _pid_alive(pid: int) -> bool:
    if sys.platform.startswith("win"):
        try:
            import ctypes
            h = ctypes.windll.kernel32.OpenProcess(0x1000, 0, pid)  # QUERY_LIMITED
            if not h:
                return False
            code = ctypes.c_ulong()
            ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
            ctypes.windll.kernel32.CloseHandle(h)
            return code.value == 259                                # STILL_ACTIVE
        except Exception:                                           # noqa: BLE001
            return False
    return Path(f"/proc/{pid}").exists()


def _run(cmd: list[str], st: Path, label: str, timeout: float) -> int:
    _log(st, f"[{label}] 开始：{' '.join(cmd)}")
    t0 = time.time()
    # 🔴 子进程必须**显式**继承本次实际用的 state 目录（2026-10-28）：
    #    调度器用 `--state X` 启动时，子进程只看环境变量会落到 `/state`（或 `.`）
    #    ⇒ 写到另一个目录，父进程读不到、bar 闸也对不上。
    env = dict(os.environ)
    env["ADATA_STATE_DIR"] = str(st)
    try:
        p = subprocess.run(cmd, timeout=timeout, capture_output=True, env=env,
                           text=True, encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        _log(st, f"[{label}] 超时（>{timeout:.0f}s）—— 不重试本轮，等下个周期")
        return 124
    dt = time.time() - t0
    tail = (p.stdout or "").strip().splitlines()[-6:]
    _log(st, f"[{label}] rc={p.returncode} 用时 {dt:.1f}s")
    for ln in tail:
        _log(st, f"[{label}]   {ln}")
    if p.returncode != 0 and (p.stderr or "").strip():
        for ln in (p.stderr or "").strip().splitlines()[-6:]:
            _log(st, f"[{label}] ! {ln}")
    return p.returncode


#: `--once` 的退出码判据：每个 tick 函数把本轮结果写进这里
#: （`ok=True/False` + 可选的 `reason`）。**不写** ⇒ 该 role 没有 ok 判据，`--once` 打日志后返回 0。
_LAST_ROUND: dict = {}


# ────────────────────────────── 角色任务 ──────────────────────────────

# ──────────────────── 运行体检驱动（DEF-20261031-09，2026-11-01）────────────────────
#
# ## 为什么需要"驱动"
#
# `python -m live_crypto.selfcheck --healthcheck` 已有**单行 + rc 语义**的出口（C2 交付），
# 但它**没有调用者** ⇒ 判据存在却永不运行（"写好了、不会自动跑"是这套系统反复踩的形态，
# DEF-20261027-19 同族）。本段把它挂到调度器上：每 N 轮跑一次，失败即
#  ① 让 `--once-strict` 判红（`_LAST_ROUND.ok=False`）；
#  ② 落 `<state>/selfcheck_alert.json`（给 `docker exec` 看、给 preflight/告警脚本消费）。
#
# ## 为什么"每 N 轮"而不是每轮
#
# selfcheck 要读台账 + 状态文件（秒级），每 60 秒跑一次是纯浪费；而且它判的是**趋势性**问题
# （对账停更、bar 闸落后），不需要秒级响应。缺省 N=10 ⇒ 60s 轮询下约 10 分钟一次，
# 每轮耗时 ~1s ⇒ 开销 <0.2%。`ADATA_SELFCHECK_EVERY_N=0` 可关闭（不推荐）。

def _selfcheck_every_n() -> int:
    try:
        return max(0, int(os.environ.get("ADATA_SELFCHECK_EVERY_N", "10") or 10))
    except (TypeError, ValueError):
        return 10


def _selfcheck_tick(st: Path) -> dict | None:
    """跑一次 `selfcheck --healthcheck`，把结论落盘并反映到 `_LAST_ROUND`。

    返回 `{"ok", "rc", "line", "ts"}`；**永不自杀**（异常只记日志）。
    """
    py = os.environ.get("ADATA_PY") or sys.executable
    cmd = [py, "-m", "live_crypto.selfcheck", "--healthcheck", "--state-dir", str(st)]
    env = dict(os.environ)
    env["ADATA_STATE_DIR"] = str(st)
    # 🔴 不依赖"外部恰好设了 PYTHONPATH"：容器里由 Dockerfile 给
    #    （`PYTHONPATH=/opt/adata/apps:/opt/adata/scripts/v2`），但**宿主/冒烟/测试**环境没有
    #    ⇒ `python -m live_crypto.*` 会直接 ImportError（rc=1、stdout 空），
    #    而调度器只看 rc ⇒ 会把它当成"体检红了"，看起来像业务问题。
    #    `parents[1]` = `apps/`（本文件在 `apps/live_core/`）。
    _apps = str(Path(__file__).resolve().parents[1])
    _pp = env.get("PYTHONPATH") or ""
    if _apps not in _pp.split(os.pathsep):
        env["PYTHONPATH"] = _apps + (os.pathsep + _pp if _pp else "")
    try:
        p = subprocess.run(cmd, timeout=120.0, capture_output=True, env=env,
                           text=True, encoding="utf-8", errors="replace")
        rc = p.returncode
        # stdout 优先；空了就看 stderr（ImportError/argparse 错误都在那儿）——
        # **别把空行当"没问题"**（告警文件里留一条空 line 等于没有信息）。
        line = ((p.stdout or "").strip().splitlines() or [""])[-1]
        if not line:
            line = ((p.stderr or "").strip().splitlines() or [""])[-1]
    except subprocess.TimeoutExpired:
        rc, line = 124, f"超时 >120s（{' '.join(cmd)}）"
    except Exception as e:                                    # noqa: BLE001
        rc, line = 3, f"{type(e).__name__}: {str(e)[:160]}"
    res = {"ok": rc == 0, "rc": rc, "line": line[:400],
           "ts": time.strftime("%Y-%m-%dT%H:%M:%S")}
    try:                                                      # 告警文件：原子写
        f = st / "selfcheck_alert.json"
        tmp = f.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, f)
    except OSError as e:
        _log(st, f"[selfcheck] 告警文件写入失败：{type(e).__name__}: {e}")
    _log(st, f"[selfcheck] rc={rc} {line}")
    if rc != 0:
        # 反映到本轮结论：`--once-strict` 会因此 rc=3；长跑模式下只是日志 + 告警文件
        _LAST_ROUND.update(ok=False, reason=f"selfcheck rc={rc}：{line[:120]}")
    return res


def _ashare_tick(st: Path, dry: bool) -> None:
    """A 股伪实盘：**只出操作单，永不自动下单**（铁律）。"""
    at = os.environ.get("ADATA_ASHARE_RUN_AT", "17:40")
    if not dry and _now("Asia/Shanghai").strftime("%H:%M") != at:
        return
    py = os.environ.get("ADATA_PY") or sys.executable
    cmd = [py, "-m", "live", "daily", "--json"]
    _run(cmd, st, "ashare.daily", timeout=3600.0)


def _guarded(st: Path, key: str, fn):
    """在**引擎级单飞锁**里跑一轮（DEF-20261031-13 第 ③ 条）。

    ⚠️ **只用于"本进程内真的跑那一轮"的任务**。如果 `fn` 起的是**子进程**、而子进程自己又去抢
    **同一把** `<state>/<key>.lock`（`live_crypto.magic` 就是这种），那就构成
    **父子抢同一把锁**：父进程持锁 ⇒ 子进程必然 `LockHeld` ⇒ 每轮 0.2s rc=1。
    2026-11-01 05:22 就是这么全停 9 分钟的（DEF-20261101-06，锁文件实证 pid=1 = 调度器自己）。
    ⇒ 那种引擎（magic）**不要**在这里包一层，见 `_crypto_magic_tick` 的注释。

    为什么需要（2026-10-31 实测）：`/state/crypto/magic_rounds.jsonl` 里 15:36:46 有一条
    `dry=true`，而同一 state 的 `scheduler.log` 里 `dry-run` 出现 **0 次**
    ⇒ 有**外部进程**在 `ADATA_CRYPTO_EXEC=on` 的环境里对同一 `/state` 跑过 magic 轮。
    这次是 dry，**非 dry 就会真下单**（cid 幂等只挡"同一根 bar 重复"，挡不住"两个进程各算各的"）。

    `_acquire_lock`（调度器自身单飞）管不到"有人 `docker exec` 手工再起一轮"，
    所以引擎级要再加一道：抢不到锁 ⇒ **本轮不跑**（不是排队等 —— 等待会让容器看起来像停了）。

    返回 `fn()` 的结果；抢不到锁返回 `None` 并把原因写进 `_LAST_ROUND`。
    """
    from live_core.state_lock import LockHeld, single_flight   # noqa: PLC0415

    try:
        with single_flight(st, key=key, tag=f"{key}-round"):
            return fn()
    except LockHeld as e:
        _log(st, f"[{key}] 单飞锁拒绝本轮：{e}")
        _LAST_ROUND.update(ok=False, reason=f"单飞锁：{str(e)[:120]}")
        return None


def _crypto_intraday_tick(st: Path, dry: bool) -> None:
    """**5m 事件策略**一轮（`ADATA_CRYPTO_MODE=intraday`，2026-10-24 新增）。

    与日频口径的区别：日频是"每天一次、目标权重"，事件策略是"每根 5m bar 一次、
    自带生命周期"。所以这里**不做** `crypto_last_exec` 的"每天只许一次"闸 ——
    取而代之的是引擎自己的**幂等闸**（`<state>/intraday_last_bar`：同一根 bar 只处理一次），
    加上引擎内的快路径（未到新 bar 边界时直接返回，不拉行情）。

    安全边界：
    1. `ADATA_CRYPTO_EXEC != on` ⇒ 引擎只算不下单（`exec_on` 在引擎里读同一个变量）；
    2. 风控档 `intraday` 由 `risk.guard_profile()` 卡成 **testnet-only**（live 直接 raise）；
    3. 子进程 + 超时：一轮异常/卡死不拖垮调度器（下次敲门重试）；
    4. **引擎级单飞锁**（`_guarded`）：同一 `/state` 只允许一轮在跑。

    🔴 **magic 与 intraday 在这一点上不对称，别"对称修"**（DEF-20261101-06）：
       * `intraday` 的子进程**自己不自抢锁** ⇒ 这里这层 `_guarded(st,"intraday",…)` 是**唯一**一道，
         必须留着（它挡的是"同一 state 里两个 intraday 轮"）；
       * `magic` 的子进程**自己会抢 `key="magic"`**（`magic._single_flight_magic`）⇒ 这里**不许**
         再抢同一把，否则父子必然互斥（生产事故 2026-11-01 05:22，见 `_crypto_magic_tick`）。
    """
    py = os.environ.get("ADATA_PY") or sys.executable
    cmd = [py, "-m", "live_crypto.intraday",
           "--env", os.environ.get("BINANCE_ENV", "testnet")]
    if dry:
        cmd.append("--dry-run")
    _guarded(st, "intraday", lambda: _run(cmd, st, "crypto.intraday", timeout=240.0))


def _crypto_magic_tick(st: Path, dry: bool) -> None:
    """**5m 目标权重**一轮（`ADATA_CRYPTO_MODE=magic`，2026-10-27 新增）。

    给 `crypto_magic_r1_b` 这类**多腿 5m 目标权重**策略用（恐慌反转 + 布林上/下轨）。
    与 `intraday` 的分工：
    * `intraday` = **事件制**（每笔自带生命周期，`sl/trail/expiry`）；
    * `magic`    = **目标权重制**（每根 bar 算一次目标，与持仓比差额下单）。
    两者都是 5m、都用引擎自己的 `<state>/*_last_bar` 幂等闸。

    安全边界与 intraday 同款：`ADATA_CRYPTO_EXEC != on` ⇒ 只算不下单；
    风控档由 `risk.RiskLimits.from_env()` + `risk.guard_profile()` 卡（`intraday` 档 testnet-only）。
    """
    py = os.environ.get("ADATA_PY") or sys.executable
    cmd = [py, "-m", "live_crypto.magic",
           "--env", os.environ.get("BINANCE_ENV", "testnet"),
           "--limit", os.environ.get("ADATA_CRYPTO_MAGIC_LIMIT", "1500")]
    # 🔴 **不要把 env 提升成 `--strategy`**（2026-10-28 验收 D2）：`load_spec(None)` 的解析顺序是
    #    「活跃指针 > `ADATA_CRYPTO_STRATEGY_FILE` > 内置缺省」；这里若再传 `--strategy <env>`，
    #    env 就变成"显式参数"⇒ **指针被架空**，`deploy-strategy` 报"已切换"而引擎仍跑 .env 那支。
    #    引擎自己解析即可（子进程继承同一份 env 与 state 目录）。
    if dry:
        cmd.append("--dry-run")
    # 🔴 **这里不许再包 `_guarded(st, "magic", …)`**（DEF-20261101-06，2026-11-01 生产事故）：
    #    magic 是**子进程**，而子进程里的 `magic._single_flight_magic` 会再抢**同一个**
    #    `<state>/magic.lock` ⇒ 父进程持锁、子进程必然 `LockHeld` ⇒ 每轮 0.2s rc=1，
    #    2026-11-01 05:22 部署后 9 分钟一轮都没成（实证：锁文件里 pid=1 = 调度器自己）。
    #    谁保护什么（改之前先读这张表，别凭直觉加回去）：
    #      · 「容器外手工 `docker exec … live_crypto.magic` 并发跑」→ **引擎级锁**（子进程自抢）；
    #        —— 这是单飞锁的**原始目的**，它没有因为去掉外层而变弱（反例见 tests/test_magic_lock.py T1/T2）。
    #      · 「两个调度器实例」→ `_acquire_lock` 的 `<state>/scheduler.lock`（启动时抢，`main()` 里）；
    #      · 「上一轮没跑完又起一轮」→ 不可能：`_run` 是**同步阻塞**的（含 300s 超时）。
    #    判据（能变红）：`apps/live_crypto/tests/test_magic_lock.py` 的 S1/S2（把 `_guarded` 加回来就红）。
    rc = _run(cmd, st, "crypto.magic", timeout=300.0)
    # 子进程的 rc 必须进 `_LAST_ROUND`，否则 `--once-strict` 在 magic 模式下永远"没有 ok 判据"
    # （那会看起来像通过 —— 比红更坏）。
    _LAST_ROUND.update(ok=(rc == 0), reason=(f"magic rc={rc}" if rc else ""))


def _crypto_tick(st: Path, dry: bool) -> None:
    """加密实盘：**每 N 分钟一轮**（对账为主），**下单只在 UTC 日首次**（日频调仓）。

    三条口径：
    1. `ADATA_CRYPTO_EXEC` 不是 on ⇒ 只读账户 + 对账，**绝不下单**（默认 off）；
    2. 对账频率 `ADATA_CRYPTO_RECONCILE_MIN`（缺省 15 分钟）—— 币安 weight 按 IP 计，
       60 秒一轮会把共享出口 IP 的额度烧光；
    3. 下单**每天最多一轮**（`<state>/crypto_last_exec` 记 UTC 日期）—— 日频策略不需要更频繁，
       也是 `ADATA_RISK_MAX_ORDERS_PER_DAY` 之外的第二道闸。
    """
    mode = (os.environ.get("ADATA_CRYPTO_MODE") or "daily").strip().lower()
    if mode == "intraday":
        _crypto_intraday_tick(st, dry)
        return
    if mode == "magic":
        _crypto_magic_tick(st, dry)
        return
    if mode != "daily":
        _log(st, f"[crypto] 未知 ADATA_CRYPTO_MODE={mode!r}"
                 f"（daily|intraday|magic）⇒ 本轮不跑")
        return
    interval_min = float(os.environ.get("ADATA_CRYPTO_RECONCILE_MIN", "15") or 15)
    stamp = st / "crypto_last_tick"
    last = 0.0
    try:
        last = float(stamp.read_text(encoding="utf-8").strip() or 0)
    except (OSError, ValueError):
        pass
    if not dry and (time.time() - last) < interval_min * 60:
        return

    from live_crypto import tick as crypto_tick          # 延迟导入：ashare 容器里没有它

    env = os.environ.get("BINANCE_ENV", "testnet")
    exec_on = os.environ.get("ADATA_CRYPTO_EXEC", "off").strip().lower() in ("1", "true", "on", "yes")
    utc_date = _now("UTC").strftime("%Y%m%d")
    flag = st / "crypto_last_exec"
    did_exec_today = False
    try:
        did_exec_today = flag.exists() and flag.read_text(encoding="utf-8").strip() == utc_date
    except OSError:
        pass
    if not exec_on:
        _log(st, "[crypto] ADATA_CRYPTO_EXEC != on ⇒ 本轮只读账户+对账，不下单")
    elif did_exec_today:
        _log(st, f"[crypto] {utc_date} 已完成调仓（日频，不重复下单）")
    try:
        # 🔴 引擎级单飞锁（DEF-20261031-13）：`run_tick` 是**进程内**跑的，
        #    锁在 try 之外就无法覆盖整轮；这里用上下文管理器包住整个调仓动作。
        from live_core.state_lock import LockHeld, single_flight   # noqa: PLC0415

        with single_flight(st, key="daily", tag="daily-round"):
            res = crypto_tick.run_tick(env=env, dry_run=(dry or not exec_on or did_exec_today))
    except LockHeld as e:
        _log(st, f"[crypto] 单飞锁拒绝本轮：{e}")
        _LAST_ROUND.update(ok=False, reason=f"单飞锁：{str(e)[:120]}")
        return
    except Exception as e:                                  # noqa: BLE001 —— 不许杀调度器
        _LAST_ROUND.update(ok=False, reason=f"{type(e).__name__}: {str(e)[:120]}")
        _log(st, f"[crypto] tick 异常 {type(e).__name__}: {str(e)[:200]}")
        return
    finally:
        try:
            stamp.write_text(str(time.time()), encoding="utf-8")
        except OSError:
            pass
    _LAST_ROUND.update(ok=bool(res.get("ok")), reason=str(res.get("reason") or "")[:120])
    acct = res.get("account") or {}
    rc = res.get("reconcile") or {}
    _log(st, f"[crypto] tick ok={res.get('ok')} 权益={acct.get('equity')} "
             f"执行={(res.get('exec') or {}).get('summary')} "
             f"对账={rc.get('verdict')}({rc.get('n_anomalies')})")
    if exec_on and not did_exec_today and (res.get("exec") or {}).get("summary", {}).get("placed"):
        try:
            flag.write_text(utc_date, encoding="utf-8")
        except OSError:
            pass


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="实盘容器调度器")
    ap.add_argument("--role", required=True, choices=ROLES)
    ap.add_argument("--state", default=None, help="状态目录（缺省 ADATA_STATE_DIR 或 /state）")
    ap.add_argument("--interval", type=float, default=60.0, help="轮询间隔秒（缺省 60）")
    ap.add_argument("--once", action="store_true", help="只跑一轮就退出（冒烟/测试用）")
    ap.add_argument("--once-strict", action="store_true",
                    help="只跑一轮，且**把本轮结论带进退出码**（失败 rc=3；冒烟/发布判据用）")
    ap.add_argument("--dry-run", action="store_true", help="忽略时间条件，立刻跑一次任务")
    return ap


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    st = Path(a.state) if a.state else Path(os.environ.get("ADATA_STATE_DIR") or "/state")
    lock = _acquire_lock(st)
    # 🔴 `--state` 必须传给 record_start：缺省它走 ADATA_STATE_DIR/`/state`，
    #    与本进程实际用的 st 不是一回事（测试 `test_scheduler.py` 抓到过：
    #    版本清单写到了别处，`--state <临目录>` 下看不到 version.json）。
    version.record_start(a.role, state=st)
    _log(st, f"[{a.role}] 调度器启动 pid={os.getpid()} state={st} "
              f"tz={'UTC' if a.role == 'crypto' else 'Asia/Shanghai'} interval={a.interval}s")
    if a.role == "crypto":
        # 🔴 **一眼看出这容器在跑哪支**（2026-10-28）：compose 里没设 ADATA_CRYPTO_MODE 时
        #    缺省是 daily，而大家以为在跑的可能是 magic/intraday —— 这种"跑的不是那支"
        #    必须能从日志第一屏读出来，不能靠猜。
        # 🔴 策略那一格要说**引擎真会跑哪支**（指针 > env > 缺省），不是 env 的字面值：
        #    指针生效时打 env 会说错（2026-10-28 复验 R2），而这一行的立项目的正是"一眼看出跑哪支"。
        _who = "(内置缺省)"
        try:
            from live_crypto.active import peek as _peek_active   # noqa: PLC0415
            _pk = _peek_active(st)
            if _pk.get("present") and _pk.get("ok"):
                _who = f"指针:{(_pk.get('doc') or {}).get('name')}"
            elif _pk.get("present"):
                _who = f"指针坏了({str(_pk.get('error'))[:60]})"
            else:
                _who = (os.environ.get("ADATA_CRYPTO_STRATEGY_FILE")
                        or os.environ.get("ADATA_CRYPTO_STRATEGY") or "(内置缺省)")
        except Exception:                                     # noqa: BLE001
            pass
        _log(st, f"[crypto] mode={(os.environ.get('ADATA_CRYPTO_MODE') or 'daily').strip().lower()}"
                 f"｜strategy={_who}"
                 f"｜exec={os.environ.get('ADATA_CRYPTO_EXEC', 'off')}"
                 f"｜risk_profile={(os.environ.get('ADATA_RISK_PROFILE') or 'conservative')}"
                 f"｜env={os.environ.get('BINANCE_ENV', 'testnet')}")

    def _stop(_sig, _frm):
        _STOP.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, _stop)
        except (ValueError, OSError):               # 非主线程/不支持
            pass

    tick = _ashare_tick if a.role == "ashare" else _crypto_tick
    every_n = _selfcheck_every_n()
    n = 0
    try:
        while not _STOP.is_set():
            n += 1
            health.beat(st, f"{a.role}#{n}")
            try:
                tick(st, a.dry_run)
            except Exception as e:                  # noqa: BLE001 —— 任务异常不许杀调度器
                _LAST_ROUND.update(ok=False, reason=f"{type(e).__name__}: {str(e)[:120]}")
                _log(st, f"[{a.role}] 本轮异常 {type(e).__name__}: {e}（继续下一轮）")
            # 运行体检驱动（DEF-20261031-09）：每 N 轮一次；`--once*` 时**必跑一次**
            # （冒烟/发布判据要能在一条命令里看到体检结论，不然它永远"没跑过"）。
            if every_n and (n % every_n == 0 or a.once or a.once_strict):
                try:
                    _selfcheck_tick(st)
                except Exception as e:              # noqa: BLE001
                    _log(st, f"[selfcheck] 本轮异常 {type(e).__name__}: {e}（继续）")
            if a.once or a.once_strict:
                break
            _STOP.wait(a.interval)
    finally:
        _log(st, f"[{a.role}] 调度器退出（跑过 {n} 轮）")
        try:
            lock.unlink()
        except OSError:
            pass
    # 长跑模式：优雅退出恒 0（行为一位不变）
    # `--once`：**也恒 0** —— 既有契约「调度器不自杀」（`test_scheduler.py` 钉住）：
    #   一次交易所抖动不该让容器进入重启循环。
    if not a.once_strict:
        return 0
    # `--once-strict`：冒烟/发布判据专用 —— **把本轮结论带进退出码**
    if not _LAST_ROUND:
        _log(st, f"[{a.role}] --once-strict：本 role 没有 ok 判据 ⇒ 无法判断本轮成败，按 0 返回"
                 f"（**这不等于通过**）")
        return 0
    if _LAST_ROUND.get("ok"):
        return 0
    _log(st, f"[{a.role}] --once-strict：本轮失败 ⇒ rc=3"
             f"（reason={_LAST_ROUND.get('reason') or '未给出'}）")
    return 3


if __name__ == "__main__":
    sys.exit(main())
