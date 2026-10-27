# -*- coding: utf-8 -*-
r"""health.py —— **容器级**健康检查（`docker healthcheck` 的载体）。

## 只判"这个容器还活着、状态卷没坏"，**不判"今天该不该出单"**

两个问题的判据必须分开，否则会出这种循环：
数据还没日更完 → 业务判据不满足 → 容器被判 unhealthy → docker 重启 → 数据还是没到 → ...
健康检查应该回答的是「**进程/卷/版本**是不是好的」，业务守门归各自 CLI（`live daily` 会 rc=1 停手）。

## 判据（全绿才算 healthy，任一红即 unhealthy）

| # | 判据 | 为什么 |
|:--|:--|:--|
| H1 | `<state>/version.json` 存在且 `role` 与本次 `--role` 一致 | 版本不清 = 没法回滚（也说明启动脚本没跑） |
| H2 | `<state>` 可写（能建/删探针文件） | 只读卷会让台账静默写不进去 |
| H3 | 台账文件可**只读打开**并 `SELECT 1` | 文件在但库坏了 = 最危险的"假活" |
| H4 | 心跳 `<state>/heartbeat.json` 新鲜（调度器在跑；`--max-beat-age` 内） | 进程活着但调度线程死了，Docker 看不见 |
| H5（仅 crypto） | 最近一次对账文件存在且**不是** `anomalies` 状态 | 对不上账还报 healthy = 骗人 |
| H6 | **业务面可查且非空**（ashare=`biz.day_adj`，crypto=`crypto.kline`） | 2026-10-27 实测事故：服务器 biz 湖的 `ducklake_data_file` **0 行**（catalog 里还硬绑着 Windows 路径 `E:/A-data/工作区/实盘容器化_20261023/_cryptolake/ducklake/data/`）⇒ `biz.day_adj` 查不到、`live daily` 每天崩，而 H1~H5 全绿 ⇒ 容器报 healthy（DEF-20261027-05）|

### H6 判什么、不判什么（别又变成"数据恢复靠重启"）

* **判**：业务湖**能不能查** + 目标表**有没有行** —— 这是**结构性**故障，日更延迟不会让它变红，
  所以不会出现「数据没到 ⇒ unhealthy ⇒ docker 重启 ⇒ 数据还是没到」的循环。
* **不判**：数据新鲜度/水位（"今天该不该出单"归 `live daily` 的守门 rc=1）。
* 无湖环境（构建期冒烟、单元测试）用 `--no-business` 关掉。

## 退出码（docker healthcheck 只认 0/1）

    0 = healthy；1 = unhealthy（stdout 写清哪条判据红了，便于 `docker inspect` 读到）

## 明确不做

* 不联网（不加 H6 "币安可达"）—— 网络抖动不该重启交易容器；
  通道不可达由 `live_crypto` 自己在**下单前** fail-closed（`binance_um` 抛错即不下单）。
* 不判数据水位 —— 那是 `live daily` 的守门（rc=1 停手），见模块头。
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROLES = ("ashare", "crypto")


def _fail(msgs: list[str]) -> int:
    for m in msgs:
        print(f"✗ {m}")
    return 1


def _ok(msgs: list[str]) -> int:
    for m in msgs:
        print(f"✓ {m}")
    print("healthy")
    return 0


def _check_writable(d: Path) -> str | None:
    try:
        d.mkdir(parents=True, exist_ok=True)
        probe = d / f".health_probe_{os.getpid()}"
        probe.write_bytes(b"x")
        probe.unlink()
        return None
    except OSError as e:
        return f"H2 状态目录不可写：{d}（{e}）"


def _check_ledger(path: Path) -> str | None:
    """台账可读性。

    ⚠️ 台账是 **DuckDB** 不是 sqlite —— 不能用 `sqlite3.connect` 去开（会报 "file is not a database"，
    把好库判成坏库）。这里用 duckdb 只读连接；**被写者持有锁时不算红**（那是正常现象：
    调度器正在写台账，`docker healthcheck` 不该因此重启容器）。
    """
    if not path.exists():
        return f"H3 台账不存在：{path}（首次部署请先 init）"
    try:
        import duckdb
    except ImportError:                                      # pragma: no cover
        return None                                          # 没装 duckdb ⇒ 跳过本判据
    try:
        con = duckdb.connect(str(path), read_only=True)
        try:
            con.execute("SELECT 1").fetchone()
            n = con.execute("SELECT count(*) FROM duckdb_tables()").fetchone()[0]
        finally:
            con.close()
    except Exception as e:                                   # noqa: BLE001
        msg = f"{type(e).__name__}: {e}"
        low = msg.lower()
        if "lock" in low or "being used" in low or "conflicting" in low:
            return None                                      # 写者持锁：跳过，不判红
        return f"H3 台账打不开或已损坏：{path}（{msg[:200]}）"
    if not n:
        return f"H3 台账里一张表都没有：{path}（像是空文件/建库没跑完）"
    return None


def _check_heartbeat(st: Path, max_age_s: float) -> str | None:
    hb = st / "heartbeat.json"
    if not hb.exists():
        return (f"H4 心跳文件不存在：{hb} —— 调度器没启动过"
                f"（若该 role 用外部触发而非常驻调度，用 --no-heartbeat 关闭本判据）")
    try:
        ts = float(json.loads(hb.read_text(encoding="utf-8")).get("ts", 0))
    except (OSError, ValueError, TypeError) as e:
        return f"H4 心跳文件读不懂：{hb}（{type(e).__name__}: {e}）"
    age = time.time() - ts
    if age > max_age_s:
        return f"H4 心跳过期 {age / 60:.1f} 分钟 > {max_age_s / 60:.0f} 分钟：调度器可能已死"
    return None


def reconcile_age_s(rec: dict | None, *, now: float | None = None) -> float | None:
    """`reconcile.json` 里的 `ts` 距今多少秒（**纯函数**，读不懂就给 None）。

    🔴 为什么单独抽出来（DEF-20261027-18，2026-10-27）：
    对账是**唯一**能发现「台账 ≠ 交易所」的判据，而 H5 / selfcheck C3 都只看
    `zero_anomaly` 的**内容**、不看**新鲜度** —— 引擎一旦不再写这个文件，
    它就会永远停在最后一次成功值上，而两边都报绿（`reconcile.json` 的 `ts`
    其实一直是写着的，只是没有消费者）。

    这里是"时限"的**唯一定义点**：`health`（H5，可选）与 `selfcheck`（C3，默认开）
    都调它，避免又出现"两个地方各判一个阈值"。

    ⚠️ **时区口径**：`ts` 由写入方用 `time.strftime("%Y-%m-%dT%H:%M:%S")` 写，是**写入方本地时间**；
    这里按**读者本地时间**解释。容器内（`TZ=UTC`，读写同容器）自洽；跨时区读别人的 state
    会凭空偏几小时 ⇒ **偏大只会判红**（不会静默判绿），可接受但有据可查。
    """
    if not isinstance(rec, dict):
        return None
    ts = rec.get("ts")
    if not ts:
        return None
    try:
        t = time.mktime(time.strptime(str(ts)[:19], "%Y-%m-%dT%H:%M:%S"))
    except (ValueError, OverflowError):
        return None
    return max(0.0, (time.time() if now is None else float(now)) - t)


def _check_reconcile(st: Path, *, stale_s: float = 0.0) -> str | None:
    f = st / "reconcile.json"
    if not f.exists():
        return f"H5 尚未跑过对账：{f}（加密实盘上线前必须有对账记录）"
    try:
        rec = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return f"H5 对账文件读不懂：{e}"
    # 内容判据（原有口径，不动）
    if rec.get("zero_anomaly") is not True and rec.get("verdict") != "ZERO_ANOMALY":
        return (f"H5 最近一次对账**有异常**：verdict={rec.get('verdict')!r} "
                f"n_anomalies={rec.get('n_anomalies')!r} —— 对不上账不许报 healthy")
    # 新鲜度判据（DEF-20261027-18）：**默认关闭**（stale_s=0），只显式开启时生效。
    # 为什么不默认开：`docker healthcheck` 一红就重启容器，而冷启动/种子期本来就不出对账,
    # 会变成「数据没到 ⇒ unhealthy ⇒ 重启 ⇒ 还是没到」的死循环（health.py:6-8 的老坑）。
    # 日常靠 `selfcheck` C3（默认开）+ `magic` 轮内的陈旧告警来抓，不拿容器健康当探针。
    if stale_s and stale_s > 0:
        age = reconcile_age_s(rec)
        if age is None:
            return "H5 对账文件缺 ts ⇒ 无法判新鲜度（不许当绿的）"
        if age > stale_s:
            return (f"H5 对账**不再更新**：{age / 60:.1f} 分钟 > {stale_s / 60:.0f} 分钟 —— "
                    f"引擎可能已停写对账（文件停在旧值，内容仍是 zero_anomaly）")
    return None


def judge_business(role: str, *, n_rows: int | None, err: str | None) -> str | None:
    """H6 的**纯函数**判据（便于单测；不碰湖、不碰网络）。

    `n_rows=None` + `err=None` ⇒ 未取到（缺依赖）⇒ 不判红（与 H3 的"没装 duckdb 就跳过"同口径）。
    返回 None = 绿；返回字符串 = 红（写清是"查不了"还是"空表"）。
    """
    table = "biz.day_adj" if role == "ashare" else "crypto.kline"
    if err:
        return (f"H6 业务面**查不了**：{table} —— {err}"
                f"（不是数据延迟，是湖/catalog/挂载的结构性故障）")
    if n_rows is None:
        return None
    if n_rows <= 0:
        return f"H6 业务表是**空表**：{table} = 0 行 ⇒ 业务 CLI 必然崩（部署最小数据集没进去）"
    return None


def _check_business(role: str) -> str | None:
    """H6：业务湖能 attach + 目标表有行（DEF-20261027-05）。"""
    try:
        import duckdb
    except ImportError:                                       # pragma: no cover
        return judge_business(role, n_rows=None, err=None)     # 没装 duckdb ⇒ 不判红
    lake = "biz" if role == "ashare" else "crypto"
    table = "day_adj" if role == "ashare" else "kline"
    err: str | None = None
    n: int | None = None
    try:
        import lakedb                                       # 容器内 PYTHONPATH 已含 scripts/v2
        con = duckdb.connect()
        try:
            con.execute("SET autoinstall_known_extensions=false;"
                        " SET autoload_known_extensions=false")
            lakedb.lake_attach(con, lake, ro=True, use=True)
            n = int(con.execute(f"SELECT count(*) FROM {table}").fetchone()[0])
        finally:
            con.close()
    except Exception as e:                                    # noqa: BLE001
        msg = f"{type(e).__name__}: {e}"
        low = msg.lower()
        if "lock" in low or "being used" in low or "conflicting" in low:
            return None                                       # 写者持锁：不判红（与 H3 同口径）
        err = msg[:240]
    return judge_business(role, n_rows=n, err=err)


def check(role: str, state: Path | None = None, *, max_beat_age_s: float = 3600.0,
          no_heartbeat: bool = False, no_business: bool = False,
          reconcile_stale_s: float = 0.0) -> int:
    st = state or Path(os.environ.get("ADATA_STATE_DIR") or "/state")
    errs: list[str] = []
    ok: list[str] = []

    # H1 版本清单
    vf = st / "version.json"
    if not vf.exists():
        errs.append(f"H1 版本清单不存在：{vf}（启动脚本没跑过 ⇒ 无法回答'跑的是哪版'）")
    else:
        try:
            ver = json.loads(vf.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            ver = None
            errs.append(f"H1 版本清单读不懂：{e}")
        if ver is not None:
            if ver.get("role") != role:
                errs.append(f"H1 版本清单 role={ver.get('role')!r} 与本次 --role={role!r} 不符"
                            f"（两个实盘的状态卷混用了？）")
            else:
                ok.append(f"H1 版本 {ver.get('image')} / role {role}")

    # H2 状态目录可写
    e = _check_writable(st)
    (errs if e else ok).append(e or f"H2 状态目录可写：{st}")

    # H3 台账可读（两个实盘各自的文件名）
    ledger = st / ("live.duckdb" if role == "ashare" else "ledger.duckdb")
    e = _check_ledger(ledger)
    (errs if e else ok).append(e or f"H3 台账可读：{ledger.name}")

    # H4 心跳
    if not no_heartbeat:
        e = _check_heartbeat(st, max_beat_age_s)
        (errs if e else ok).append(e or "H4 心跳新鲜")

    # H5 对账（仅加密）
    if role == "crypto":
        e = _check_reconcile(st, stale_s=reconcile_stale_s)
        (errs if e else ok).append(e or "H5 最近对账零异常")

    # H6 业务面（结构性：湖可查 + 目标表非空；新鲜度不归这里）
    if not no_business:
        e = _check_business(role)
        (errs if e else ok).append(e or f"H6 业务面可查且非空（role={role}）")

    if errs:
        print(f"[{role}] 健康检查 FAIL（{len(errs)} 条）")
        return _fail(errs)
    print(f"[{role}] 健康检查 PASS（{len(ok)} 条）")
    return _ok(ok)


def beat(state: Path | None = None, note: str = "") -> None:
    """调度器每轮调一次 —— 写心跳（原子替换）。"""
    st = state or Path(os.environ.get("ADATA_STATE_DIR") or "/state")
    st.mkdir(parents=True, exist_ok=True)
    f = st / "heartbeat.json"
    tmp = f.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"ts": time.time(), "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                               "pid": os.getpid(), "note": note}, ensure_ascii=False),
                   encoding="utf-8")
    os.replace(tmp, f)


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="实盘容器健康检查（容器级）")
    ap.add_argument("--role", required=True, choices=ROLES)
    ap.add_argument("--state", default=None)
    ap.add_argument("--max-beat-age", type=float, default=3600.0, help="心跳过期阈值（秒）")
    ap.add_argument("--no-heartbeat", action="store_true", help="不判 H4（外部触发型角色）")
    ap.add_argument("--no-business", action="store_true",
                    help="不判 H6 业务面（无业务湖的环境：构建期冒烟/单测）")
    ap.add_argument("--reconcile-stale-s", type=float, default=0.0,
                    help="H5 新鲜度阈值（秒；**0 = 关闭**，见 _check_reconcile 的注释："
                         "容器 healthcheck 一红就重启，冷启动期会死循环）")
    a = ap.parse_args(argv)
    st = Path(a.state) if a.state else None
    return check(a.role, st, max_beat_age_s=a.max_beat_age, no_heartbeat=a.no_heartbeat,
                 no_business=a.no_business, reconcile_stale_s=a.reconcile_stale_s)


if __name__ == "__main__":
    sys.exit(main())
