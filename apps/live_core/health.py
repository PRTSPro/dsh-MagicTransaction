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
| H6 | **业务面可查且非空**（ashare=`biz.day_adj`；**crypto=容器自己的数据面** `<state>/magic_work/bars_magic.parquet`，2026-12-12 修正） | 2026-10-27 实测事故：服务器 biz 湖的 `ducklake_data_file` **0 行**（catalog 里还硬绑着 Windows 路径 `E:/A-data/工作区/实盘容器化_20261023/_cryptolake/ducklake/data/`）⇒ `biz.day_adj` 查不到、`live daily` 每天崩，而 H1~H5 全绿 ⇒ 容器报 healthy（DEF-20261027-05）。🔴 **crypto 分支原口径去查 `crypto.kline` 是错的**：容器运行期不依赖 lake（设计见 `实盘系统设计.md`/`实盘容器化.md`），那条判据只会永远红（2026-12-12 实测 FailingStreak 340 里的一条），已改成查容器自己的 parquet 数据面 |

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


def claimed_anomaly_count(rec: dict) -> int | None:
    """`reconcile.json` 自称有几条异常（`n_anomalies` / `anomaly_count`）；读不懂给 `None`。

    🔴 2026-12-02（DEF-20261103-22 方案 B，Leader 走 D6 签字）：`zero_anomaly` **改吃缺口账本**
    之后，它**不再等价于"没有异常"** —— 异常"全部已登记且未过复核日"时它是 `true`，
    而明细里的条目照旧在。所以"有没有异常"这一问只能问**明细条数**，不能问那个聚合字段：
    问字段 ⇒ 整段"按 key 比账本"的比对被跳过 ⇒「已过复核日 / 未登记 key」双双免检（假绿）。
    """
    if not isinstance(rec, dict):
        return None
    for k in ("n_anomalies", "anomaly_count"):
        v = rec.get(k)
        if v is None:
            continue
        try:
            return int(v)
        except (TypeError, ValueError):
            continue
    anoms = rec.get("anomalies")
    return len(anoms) if isinstance(anoms, list) else None


def has_anomalies(rec: dict) -> bool:
    """对账文件**有没有**异常 —— **P4 / C3 / H5 的唯一入口判据**（2026-12-02）。

    取**并集**（只增不减，fail-closed），任一成立即"有"：

    * 自称条数 > 0（`n_anomalies` / `anomaly_count`）；
    * `anomalies` 明细非空；
    * 聚合字段自称不干净（`zero_anomaly` 不是 `true` 且 `verdict != "ZERO_ANOMALY"`）——
      这是**老格式文件**（没有条数、没有明细）的兜底：它说"有异常"，就必须进比对分支让
      `reconcile_anomalies_consistent` 点名"明细缺失"，**不许在入口就被跳过**。

    ⚠️ 三项是并集不是替换：改吃缺口账本只**放行**"已登记且未过期"这一种情形，
    绝不允许任何一路信号把比对分支整个跳过。
    """
    if not isinstance(rec, dict):
        return True
    n = claimed_anomaly_count(rec)
    if n is not None and n > 0:
        return True
    if rec.get("anomalies"):
        return True
    return not (rec.get("zero_anomaly") is True or rec.get("verdict") == "ZERO_ANOMALY")


def reconcile_anomalies_consistent(rec: dict) -> str | None:
    """`reconcile.json` 的 `n_anomalies` 与 `anomalies` 明细是否自洽（**fail-closed 用**）。

    返回 `None` = 自洽；返回字符串 = 原因（调用方必须判红）。

    为什么需要（2026-11-04 实测）：文件被截断/写坏时可能出现
    `zero_anomaly=false, n_anomalies=2` 却**没有** `anomalies` 数组。此时"按 key 比对账本"
    无从下手 —— 若不显式判红，就会因为"没有 key 要豁免"而**蒙混成绿**（fail-open）。

    🔴 2026-12-02（DEF-20261103-22 方案 B）：判断顺序改成**先看自称条数**，
    `zero_anomaly` 不再能免检。它改吃缺口账本后可以与明细共存；若还让它提前 return，
    "`zero_anomaly=true` + `n_anomalies=3` + 明细被截断"就会变成新的假绿形态。
    """
    if not isinstance(rec, dict):
        return "reconcile.json 不是对象"
    anoms = rec.get("anomalies")
    n = rec.get("n_anomalies", rec.get("anomaly_count"))
    n_int = claimed_anomaly_count(rec)
    if n_int is not None and n_int > 0:
        if not isinstance(anoms, list):
            return f"有异常但缺 anomalies 明细（n_anomalies={n!r}）"
        if n_int != len(anoms):
            return f"明细条数 {len(anoms)} ≠ n_anomalies {n_int}（文件可能被截断）"
        return None
    if rec.get("zero_anomaly"):
        return None
    if not isinstance(anoms, list):
        return f"有异常但缺 anomalies 明细（n_anomalies={n!r}）"
    return None


def sort_accepted_gaps(anoms: list[dict], st: Path, *,
                       today: "datetime.date | None" = None) -> dict:
    """按异常 `key` 分拣「已登记缺口」—— **C3 / P4 / H5 的唯一实现**（2026-11-04）。

    ## 为什么必须只有一份
    `selfcheck` C3、`preflight` P4、`health` H5 都在判"账对不上"。2026-11-04 之前只有 C3
    认缺口账本 ⇒ 复现过的分裂：**P4 绿了容器还 unhealthy**、或反过来。语义复制三份必然漂移，
    所以把判据收成这一个纯函数（不联网、不写库、可单测）。

    ## 语义（与 C3 自 2026-11-01 起的既有口径**逐条一致**）
    | 情形 | 结果 |
    |:--|:--|
    | 账本里登记了、状态不是 `open`、`复核日` 未过期 | **豁免**（记账 accepted） |
    | 登记了但 `复核日` < 今天 | **照红**（`expired`，到期自动重判） |
    | 登记了但 `状态 == open` | **照红**（`open` = 已知待处置，不豁免） |
    | 账本里没有这个 key | **照红**（`unregistered`） |
    | 账本文件读不到 / JSON 坏 / 结构不对 | **全部照红**（`error` 非空，**fail-closed**，绝不当"全接受"） |

    🔴 **重判红条件靠"逐个 key 匹配"自动生效**：新出现的异常一定是新 key ⇒ 未登记 ⇒ 照红。
    例：任何**新的**「无 `client_order_id` 的成交」都会产生 `trade-without-order:oid:<新单号>`
    ⇒ 不在账本里 ⇒ 判红（已登记的那几个 oid 才豁免）。

    ## 入参
    * `anoms`：`reconcile.json` 里的 `anomalies`（每项至少 `key`，可带 `kind`/`delta`）；
    * `st`：状态目录（容器内 = `<state>/`，即 `reconcile.json` 的同级）。
      账本文件名固定 `accepted_gaps.json`（**扁平副本**，正本在宿主
      `_state\\缺口账本\\实盘对账.json`，由 `scripts\\v2\\质检\\缺口账本导出.py` 生成）。
    * `today`：可注入的"今天"（默认取本地日期），仅为单测可控。

    ## 返回
    `{"accepted": [keys], "unregistered": [...], "expired": [...], "open": [...],
      "error": None|str, "n_items": int}`
    """
    from datetime import date as _date

    gaps: dict = {"accepted": [], "unregistered": [], "expired": [], "open": [],
                  "error": None, "n_items": 0, "n_seen": 0}
    anoms = list(anoms or [])
    gaps["n_seen"] = len(anoms)
    if not anoms:
        # 🔴 fail-closed（2026-11-04 实测踩到）：`zero_anomaly=false` 却说不出**哪几条**异常
        #    时，无法按 key 比对账本 ⇒ **必须判红**，绝不能因为"没有 key 要豁免"就蒙混过关。
        #    （这正是 `test_preflight.py` B5 的夹具形态：n_anomalies=2 但没写 anomalies 列表。）
        gaps["error"] = "没有 anomalies 明细（无法按 key 比对账本）"
        return gaps
    items: dict = {}
    try:
        doc = json.loads((Path(st) / "accepted_gaps.json").read_text(encoding="utf-8"))
        if not isinstance(doc, dict):
            raise ValueError(f"顶层不是对象（{type(doc).__name__}）")
        raw_items = doc.get("items")
        if not isinstance(raw_items, list):
            raise ValueError("缺 items 列表")
        items = {str(it.get("键")): it for it in raw_items if isinstance(it, dict)}
        gaps["n_items"] = len(items)
    except Exception as e:                                # noqa: BLE001
        # 🔴 fail-closed：读不到就**一条都不豁免**，并把原因带出去（不许静默当"全接受"）
        gaps["error"] = f"{type(e).__name__}: {str(e)[:120]}"
        items = {}
    day = today or _date.today()
    for a in anoms:
        k = str((a or {}).get("key"))
        it = items.get(k)
        if it is None:
            gaps["unregistered"].append(k)
            continue
        if str(it.get("状态", "")).strip().lower() == "open":
            gaps["open"].append(k)
            continue
        try:
            rd = _date.fromisoformat(str(it.get("复核日"))[:10])
        except Exception:                                 # noqa: BLE001
            rd = None
        # 复核日读不懂 ⇒ 当"未过期"处理（与 C3 自 2026-11-01 起的口径一致：
        # 只认"明确过期"，不因为格式问题把已复核的缺口又翻红；格式问题由账本域门禁抓）
        if rd is not None and rd < day:
            gaps["expired"].append(k)
        else:
            gaps["accepted"].append(k)
    return gaps


def gaps_all_accepted(gaps: dict) -> bool:
    """分拣结果是否"**全部**异常都被有效豁免"（= 可以当零异常）。

    ⚠️ 任一条件不满足都**不算**：
    * `error`（账本读不到 / 没有 anomalies 明细）；
    * `unregistered` / `expired` / `open` 任一非空；
    * `n_seen == 0`（连一条异常明细都没看到 ⇒ 无从判断，**不许当绿**）；
    * `accepted` 为空（没有豁免任何东西 ⇒ 说明这条路径根本不该判绿）。
    """
    if not gaps:
        return False
    if gaps.get("error"):
        return False
    if not gaps.get("n_seen"):
        return False
    if gaps.get("unregistered") or gaps.get("expired") or gaps.get("open"):
        return False
    return bool(gaps.get("accepted"))


def gaps_note(gaps: dict) -> str:
    """把分拣结果压成一句人话（写进 P4/H5 的 ok/red 文案；也用于日志）。"""
    n_acc = len(gaps.get("accepted") or [])
    bits = [f"已登记豁免 {n_acc} 条"]
    if gaps.get("error"):
        bits.append(f"账本读不到({gaps['error']}) ⇒ 全部照红")
    for k, label in (("unregistered", "未登记"), ("expired", "已过复核日"),
                     ("open", "状态 open")):
        v = gaps.get(k) or []
        if v:
            bits.append(f"{label} {len(v)} 条：{', '.join(map(str, v[:4]))}"
                        + ("…" if len(v) > 4 else ""))
    return "；".join(bits)


#: 豁免账本「**即将到期**」的提醒提前量（天，2026-11-13 加，DEF-20261113-05）。
#: 只出**黄**（`level="warn"`，不改 rc/healthy）—— 提前一周提醒复核，
#: 避免"到期那一刻直接红"这种没有过渡的断崖。⚠️ 黄必须能被看见（写进 detail），
#: 但**不许把预警做成停机**（本仓 2026-11-10 C11 的教训）。
GAPS_LEDGER_WARN_DAYS = 7


def gaps_ledger_audit(st: Path, *, today=None,
                      warn_days: int = GAPS_LEDGER_WARN_DAYS) -> dict:
    """审计**豁免账本自身**（`accepted_gaps.json`）是否仍然作数 —— 与"当前有几条异常"无关。

    ## 它补的是哪个洞（DEF-20261113-05，2026-11-13 实测）
    `sort_accepted_gaps` 只遍历**当前 `reconcile.json` 里出现的**异常。于是有一个盲区：
    异常一旦**消失**（例：`available_balance` 因为不再有挂单占用而自动对齐），
    登记它的那条记录就**再也不会被任何判据看见** —— C3 绿、H5 绿、selfcheck 全绿，
    而账本里躺着一条**已过复核日**的登记。
    实测：`RECON-EQ-003 available_balance` 复核日 2026-11-08 早已过期，
    但当日 delta 落在 20 USDT 容差内（无异常）⇒ 无人报。老板 2026-11-09 16:02 的签字是
    「先复核再续期到 2026-11-16」，过期即意味着**那份授权已经用完**，必须重新表态。

    ## 语义（**独立于异常明细**，逐条扫全账本）
    | 情形 | 结果 |
    |:--|:--|
    | `复核日` ≥ 今天 + `warn_days` | ok |
    | 今天 ≤ `复核日` < 今天 + `warn_days` | ok + **黄**（即将到期，该排复核了） |
    | `复核日` < 今天 | **红**（关键：**与今天还在不在异常里无关**） |
    | `状态 == open` | **红**（待处置的登记不许当有效豁免） |
    | `复核日` 缺 / 读不懂 / 同一 `键` 出现多次 | **红**（fail-closed：判不了到期就不许当绿） |
    | 账本缺，但 `reconcile.json` 在 | **红**（对账在跑 ⇒ 登记链必须完整） |
    | 账本、`reconcile.json` 都不在 | **不适用**（`level="skip"`，`ok=True`；不制造习惯性红） |

    ## 为什么**不**接进 H5 / 容器 healthcheck
    账本到期是「**治理/文档**」层的失效，不是「服务算错或停了」。接进 H5 会让
    "一条登记过期"直接把容器打成 `unhealthy` —— 那正是本仓反复踩的"习惯性红 ⇒ 判据失效"。
    报警出口 = selfcheck **C13**（`rc=1` + `<state>/selfcheck_alert.json` + scheduler 日志，
    每 ~10 分钟一次），H5 继续只判"账对不对"。

    ## 返回
    `{"ok": bool, "level": "ok"|"warn"|"fail"|"skip", "detail": str,
      "n_items": int, "expired": [键], "soon": [(键, 复核日)], "open": [键],
      "bad": [键], "dup": [键], "error": None|str}`
    """
    from datetime import date as _date
    from datetime import timedelta as _timedelta

    out: dict = {"ok": False, "level": "fail", "detail": "", "n_items": 0,
                 "expired": [], "soon": [], "open": [], "bad": [], "dup": [],
                 "error": None}
    ledger = Path(st) / "accepted_gaps.json"
    rec_file = Path(st) / "reconcile.json"
    if not ledger.exists():
        if not rec_file.exists():
            out.update(ok=True, level="skip",
                       detail=f"未启用对账（{rec_file.name} 与 {ledger.name} 都不在）⇒ 本判据不适用")
            return out
        out["error"] = f"{ledger.name} 不存在"
        out["detail"] = (f"对账在跑（有 {rec_file.name}）但缺豁免账本 {ledger.name}"
                         f" ⇒ 登记链不完整，无法确认哪些差异已被接受（fail-closed）")
        return out
    try:
        doc = json.loads(ledger.read_text(encoding="utf-8"))
        if not isinstance(doc, dict):
            raise ValueError(f"顶层不是对象（{type(doc).__name__}）")
        raw_items = doc.get("items")
        if not isinstance(raw_items, list):
            raise ValueError("缺 items 列表")
    except Exception as e:                                   # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {str(e)[:120]}"
        out["detail"] = f"豁免账本读不懂（{ledger.name}）：{out['error']} ⇒ fail-closed 判红"
        return out

    day = today or _date.today()
    soon_before = day + _timedelta(days=int(warn_days))
    seen: dict = {}
    for it in raw_items:
        if not isinstance(it, dict):
            out["bad"].append("(非对象项)")
            continue
        k = str(it.get("键") or "")
        if not k:
            out["bad"].append("(缺键)")
            continue
        if k in seen:
            out["dup"].append(k)
        seen[k] = it
        if str(it.get("状态", "")).strip().lower() == "open":
            out["open"].append(k)
        try:
            rd = _date.fromisoformat(str(it.get("复核日"))[:10])
        except Exception:                                    # noqa: BLE001
            out["bad"].append(k)                # 判不了到期 ⇒ 不许当绿（fail-closed）
            continue
        if rd < day:
            out["expired"].append(k)
        elif rd < soon_before:
            out["soon"].append((k, rd.isoformat()))
    out["n_items"] = len(seen)

    bits = [f"账本 {out['n_items']} 条"]
    for key, label in (("expired", "已过复核日"), ("open", "状态 open"),
                       ("bad", "复核日不可判"), ("dup", "重复键")):
        v = out.get(key) or []
        if v:
            bits.append(f"{label} {len(v)} 条：{', '.join(map(str, v[:5]))}"
                        + ("…" if len(v) > 5 else ""))
    if out["soon"]:
        bits.append("即将到期 " + ", ".join(f"{k}({d})" for k, d in out["soon"][:5])
                    + ("…" if len(out["soon"]) > 5 else ""))
    hard = bool(out["expired"] or out["open"] or out["bad"] or out["dup"])
    if hard:
        out["ok"], out["level"] = False, "fail"
        bits.append("⇒ 必须复核/续期/摘除（过期登记等于「那份授权已用完」）")
    elif out["soon"]:
        out["ok"], out["level"] = True, "warn"
    else:
        out["ok"], out["level"] = True, "ok"
    out["detail"] = "；".join(bits)
    return out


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
    # 内容判据（原有口径）+ 🔴 2026-11-04（老板批）：**认缺口账本**，与 C3 / P4 同一份语义。
    #    只豁免"登记过、未过期"的 key；未登记 / 过期 / open / 账本读不到 ⇒ 照红（fail-closed）。
    # 🔴 2026-12-02（DEF-20261103-22 方案 B）：**入口判据从聚合字段改成明细条数**
    #    （`has_anomalies`）。`zero_anomaly` 已改吃缺口账本 ⇒ 它可以是 `true` 而明细里仍有
    #    已登记异常；若还按它跳过，「已过复核日 / 未登记 key / 明细被截断」三件事在 H5 就
    #    全被跳过（容器照报 healthy）。
    if has_anomalies(rec):
        # 🔴 先验文件自洽（明细齐不齐）—— 否则"n_anomalies>0 但没明细"会被蒙混成绿（fail-open）
        bad_shape = reconcile_anomalies_consistent(rec)
        if bad_shape:
            return (f"H5 最近一次对账**有异常**且文件不自洽：{bad_shape}"
                    f"（verdict={rec.get('verdict')!r}）⇒ fail-closed 判红")
        gaps = sort_accepted_gaps(rec.get("anomalies") or [], st)
        if not gaps_all_accepted(gaps):
            return (f"H5 最近一次对账**有异常**：verdict={rec.get('verdict')!r} "
                    f"n_anomalies={rec.get('n_anomalies')!r} —— 对不上账不许报 healthy"
                    f"（{gaps_note(gaps)}）")
        # 全部异常都是"登记过且未过期"的既有缺口 ⇒ 不判红，但**把豁免明细打出来**（留痕）
        print(f"[{rec.get('engine') or 'crypto'}] {gaps_note(gaps)} ⇒ H5 不算异常")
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


def judge_business(role: str, *, n_rows: int | None, err: str | None,
                   plane: str | None = None) -> str | None:
    """H6 的**纯函数**判据（便于单测；不碰湖、不碰网络）。

    `n_rows=None` + `err=None` ⇒ 未取到（缺依赖）⇒ 不判红（与 H3 的"没装 duckdb 就跳过"同口径）。
    返回 None = 绿；返回字符串 = 红（写清是"查不了"还是"空表"）。

    🔴 `plane`（2026-12-12）：**crypto 角色不再查 lake**，改为查容器自己的数据面
    （`<state>/magic_work/bars_magic.parquet`，见 `_check_business`）。`plane` 只是给
    文案用的名字；ashare 仍传默认（`biz.day_adj`）。
    """
    table = plane or ("biz.day_adj" if role == "ashare" else "crypto.kline")
    if err:
        return (f"H6 业务面**查不了**：{table} —— {err}"
                f"（不是数据延迟，是湖/catalog/挂载的结构性故障）")
    if n_rows is None:
        return None
    if n_rows <= 0:
        return f"H6 业务表是**空表**：{table} = 0 行 ⇒ 业务 CLI 必然崩（部署最小数据集没进去）"
    return None


#: crypto 容器的**运行期数据面**（相对 `<state>`），按优先级探。
#: 🔴 2026-12-12（H6 修正）：容器**运行期不依赖 lake**（`.agents/docs/实盘系统设计.md` +
#: `实盘容器化.md`：数据面 = 卷里的自包含缓存）。magic 引擎每轮把行情落到
#: `magic_work/bars_magic.parquet`（策略真正吃的那份），`bars_cache_4h.parquet` 是它的上游缓存。
#: 原判据去 attach `crypto.kline` 必然 `RuntimeError: DuckLake catalog 不存在` ⇒ 容器**永远**
#: unhealthy（H6 红 28 小时 / FailingStreak 340 的其中一条），且它判的不是"业务面坏了"，
#: 而是"这容器没装 lake"—— 判据本身错。
CRYPTO_PLANE_CANDIDATES = ("magic_work/bars_magic.parquet", "magic_work/bars_cache_4h.parquet")


def _check_business(role: str, st: Path | None = None) -> str | None:
    """H6：业务面能查 + 非空（DEF-20261027-05）。

    * **ashare**：lake `biz.day_adj`（原口径不变）；
    * **crypto**（2026-12-12 改）：容器自己的数据面 parquet（`CRYPTO_PLANE_CANDIDATES`），
      **只判"在不在 / 能不能读 / 有没有行"**，不判新鲜度（新鲜度归 `live daily` 守门）。
      文件都不在 ⇒ 红（结构性：数据面没落盘）；能读但 0 行 ⇒ 红（空表）。
    """
    if role == "crypto":
        base = Path(st) if st is not None else Path(
            os.environ.get("ADATA_STATE_DIR") or "/state")
        try:
            import pyarrow.parquet as _pq                       # noqa: PLC0415
        except ImportError:                                    # pragma: no cover
            return judge_business("crypto", n_rows=None, err=None)
        found = None
        for rel in CRYPTO_PLANE_CANDIDATES:
            f = base / rel
            if f.exists():
                found = f
                break
        if found is None:
            return judge_business(
                "crypto", n_rows=None,
                err=f"容器数据面文件都不在：{', '.join(str(base / r) for r in CRYPTO_PLANE_CANDIDATES)}",
                plane="crypto 数据面")
        err: str | None = None
        n: int | None = None
        try:
            # 只读 parquet footer 取行数（DEF-20261208-04 H13：原来的
            # `SELECT count(*) FROM read_parquet(?)` 无 WHERE 被 H13 记成无界读；
            # 这里连数据页都不读，比 count(*) 更省，语义相同「能不能读 / 有没有行」）
            n = int(_pq.ParquetFile(str(found)).metadata.num_rows)
        except Exception as e:                                 # noqa: BLE001
            err = f"{type(e).__name__}: {e}"[:240]
        return judge_business("crypto", n_rows=n, err=err, plane=f"crypto 数据面 {found.name}")

    try:
        import duckdb
    except ImportError:                                       # pragma: no cover
        return judge_business(role, n_rows=None, err=None)     # 没装 duckdb ⇒ 不判红
    lake = "biz"
    table = "day_adj"
    err = None
    n = None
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

    # H6 业务面（结构性：湖/数据面可查 + 目标表非空；新鲜度不归这里）
    if not no_business:
        e = _check_business(role, st)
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
