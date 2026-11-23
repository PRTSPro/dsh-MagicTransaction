# -*- coding: utf-8 -*-
r"""加密「事实层落后」自愈 —— 把 C3 归因出的 `fact_stale` 自动重做并重载。

## 为什么要有它（2026-10-30 实测，老板批准）

C3 的四类归因里有一类叫 **`fact_stale`**：该 (标的,档,日) 的**原始层载荷根数 > 库内根数**
⇒ 数据其实取到了，只是**事实层没重做**（AGENTS 踩过的坑④：补完原始层必重做事实层）。

实测规模：`2026-10-18` 一个日子就有 **224 个**这样的单元（原始层三种形态都 6 根、
事实层只 3~5 根）；重做 7 档后立刻 `[(6, 525)]` 全齐。
在此之前 C3 只**指出**哪几天要重做（给命令），**没人跑** ⇒ 缺口一直躺着。

## 它做什么（三步，全部走七步链，不绕过任何一层）

对每个「有 `fact_stale` 的日子」：
  ① `加密事实层.py --from-raw --date <日> --datasets kline --freqs <受影响的档>`
  ② `加密事实层.py --emit-day-source`（七步的 ④；**放在全部重做之后跑一次**，避免 N 倍开销）
  ③ `加密重建.py --load-day <日> --baseline-lake <旧库>`

## 四条安全边界（写死在代码里，不靠调用方自觉）

1. **只处理 `fact_stale`** —— 证据是"原始层载荷根数 > 库内根数"；
   `baseline_only`（原始层无分片）、`raw_missing`、`source_half` **一律不碰**。
2. **重做后必须核对"根数不许变少"** —— 每个单元重做前后各数一次，**任一单元变少 ⇒ 立即停并报红**
   （这条直接防 2026-10-30 那次事故：原始层缺分片时 `--from-raw` 不写、而 `--load-day` 整档 DELETE
   会把基线一起删掉）。
3. **单轮预算**（`--budget`，默认 600s）+ **单轮最多几天**（`--max-days`，默认 3）⇒ 跑不完留下一轮。
4. **默认 `--dry-run`**：不带 `--apply` 只报计划。日更链里显式带 `--apply`。

## 用法

    %PY% scripts\v2\质检\加密事实层自愈.py                  # 只报计划
    %PY% scripts\v2\质检\加密事实层自愈.py --apply          # 真跑
    %PY% scripts\v2\质检\加密事实层自愈.py --self-test      # 离线自检（不联网/不连库）
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# 2026-10-31（门禁「跨盘一致性」D1）：新文件**不许写死盘符** —— 路径唯一来源 = `路径.py`。
_V2 = Path(__file__).resolve().parent.parent                # scripts\v2
sys.path.insert(0, str(_V2))
from 路径 import ROOT                                       # noqa: E402
PY = str(ROOT / ".venv" / "Scripts" / "python.exe")
V2 = _V2
sys.path.insert(0, str(V2 / "质检"))

CMD = "加密事实层自愈"
KNOWN = ("--apply", "--dry-run", "--max-days", "--budget", "--json", "--self-test",
         "--help", "-h")
# 2026-10-31（门禁「CLI 契约」F6）：未知旗标拒绝改走**共享** `_cli.guard_argv` ——
#   本脚本原来手写了一份等价的 unknown 检查，行为正确但 F6 是**静态**判据，只认
#   `_cli.guard_argv` / argparse ⇒ 被判"无拒绝路径"（假红）。改共享实现 = 判据能看见，
#   且与全仓 CLI 口径（--help 可降级 / 拼错旗标 fail-fast rc=2）真正同源。
from _cli import guard_argv                                  # noqa: E402
_VALUE = ("--max-days", "--budget")
_USAGE = ("用法：加密事实层自愈.py [--apply | --dry-run] [--max-days N] [--budget 秒] "
          "[--json] [--self-test] [--help]\n"
          "  --dry-run 显式干跑（只读：不写事实层/业务层）；与 --apply 同时给时 **--dry-run 优先**")


def _log(m: str) -> None:
    print(m, flush=True)


# ---------------------------------------------------------------- 纯函数（自检覆盖）

def group_by_day(items, max_days: int) -> dict:
    """把 `fact_stale` 的 `(sym, freq, day, n, raw_n)` 按 `day` 聚成 `{day: sorted(freqs)}`。

    **按日子从旧到新**（先修老的），最多 `max_days` 天。
    """
    by: dict = {}
    for it in items:
        day, freq = str(it[2]), str(it[1])
        by.setdefault(day, set()).add(freq)
    days = sorted(by)[: max(0, int(max_days))]
    return {d: sorted(by[d]) for d in days}


def verify_no_shrink(before: dict, after: dict, items) -> list:
    """**核心安全判据**（纯函数）：重做后任一 `fact_stale` 单元的根数**不许变少**。

    `before` / `after` = `{(sym, freq, day): 库内根数}`；`items` = `fact_stale` 清单。
    返回违规清单（空 = 通过）。**实测事故**（2026-10-30）：原始层缺分片时 `--from-raw` 不写，
    而 `--load-day` 的「DELETE 整天整档 + INSERT」把基线一起删掉 ⇒ `GRTUSDT 1h` 24 根 → 0 根。
    """
    bad = []
    for it in items:
        key = (it[0], it[1], str(it[2]))
        b = before.get(key)
        a = after.get(key)
        if b is not None and (a is None or int(a) < int(b)):
            bad.append(f"{key[0]}/{key[1]}/{key[2]}: {b} → {a}")
    return bad


def resolve_apply(argv) -> bool:
    """`--apply` 与 `--dry-run` 同时给时 **`--dry-run` 优先**（fail-safe）。纯函数，自检覆盖。

    病灶（2026-11-19，CLI 体检 W11）：本脚本**默认就是干跑**（不带 `--apply` 只报计划），
    快照上却因为没有 `--dry-run` 这个**字面旗标**被判「写数据层却没有 dry-run」。
    补旗标的同时把"两个都给"的口径钉死：**宁可少跑一次，也不许误写**。
    """
    if "--dry-run" in argv:
        return False
    return "--apply" in argv


def _self_test() -> int:
    bad = []

    def ck(n, c, g=""):
        if not c:
            bad.append(f"{n}（{g}）")

    # ① 按日聚合并按从旧到新、受 max_days 截断
    items = [("A", "4h", "2026-10-18", 3, 6), ("B", "4h", "2026-10-18", 5, 6),
             ("C", "8h", "2026-10-18", 2, 3), ("D", "1h", "2026-10-05", 10, 24)]
    g = group_by_day(items, 3)
    ck("①按日聚合", set(g) == {"2026-10-05", "2026-10-18"}, g)
    ck("①同日多档去重升序", g.get("2026-10-18") == ["4h", "8h"], g.get("2026-10-18"))
    ck("①max_days 截断取最旧", list(group_by_day(items, 1)) == ["2026-10-05"])

    # ② 不许变少：相等 OK
    it = [("A", "4h", "2026-10-18", 3, 6)]
    ck("②根数变多 ⇒ 通过", not verify_no_shrink({("A", "4h", "2026-10-18"): 3},
                                                 {("A", "4h", "2026-10-18"): 6}, it))
    ck("②根数不变 ⇒ 通过", not verify_no_shrink({("A", "4h", "2026-10-18"): 3},
                                                 {("A", "4h", "2026-10-18"): 3}, it))
    # ③ **核心负例**：变成 0 ⇒ 必须报违规（这正是 2026-10-30 那次事故的形态）
    v = verify_no_shrink({("A", "4h", "2026-10-18"): 24}, {("A", "4h", "2026-10-18"): 0}, it)
    ck("③根数变 0 ⇒ 必须报违规（事故形态）", len(v) == 1, v)
    # ④ 单元消失（after 里没有）⇒ 也算变少
    v2 = verify_no_shrink({("A", "4h", "2026-10-18"): 24}, {}, it)
    ck("④单元消失 ⇒ 必须报违规", len(v2) == 1, v2)
    # ⑤ 不在 items 里的单元变少 ⇒ 不管（本步只管 fact_stale）
    v3 = verify_no_shrink({("Z", "1h", "2026-10-05"): 24}, {("Z", "1h", "2026-10-05"): 0}, it)
    ck("⑤非 fact_stale 单元不在此步职责内", not v3, v3)

    # ⑥ `--dry-run` / `--apply` 口径（2026-11-19 补 W11 旗标时钉死）
    ck("⑥不带旗标 ⇒ 干跑（默认只读）", resolve_apply([]) is False)
    ck("⑥--apply ⇒ 真跑", resolve_apply(["--apply"]) is True)
    ck("⑥--dry-run ⇒ 干跑", resolve_apply(["--dry-run"]) is False)
    # 负例化身：把 resolve_apply 的 `--dry-run` 判断删掉（改成 `return "--apply" in argv`）
    #   ⇒ 两个都给时会真跑 ⇒ 本条必须红。
    ck("⑥两个都给 ⇒ **--dry-run 优先**（宁可少跑也不误写）",
       resolve_apply(["--apply", "--dry-run"]) is False,
       resolve_apply(["--apply", "--dry-run"]))

    # ⑦ 接线顺序钉：`main()` 的干跑早退必须在**任何子进程写**之前（纯结构断言，不跑真活）
    import inspect as _insp
    _ms = _insp.getsource(main)
    _i_dry = _ms.find("【dry-run】")
    _i_sub = _ms.find("subprocess.run")
    ck("⑦main 里有 resolve_apply 接线", "resolve_apply(argv)" in _ms)
    ck("⑦干跑早退在所有 subprocess.run 之前", 0 < _i_dry < _i_sub, (_i_dry, _i_sub))
    # 负例化身：把 `if not apply_:` 那段删掉（干跑直接往下跑真活）⇒ `_i_dry == -1` ⇒ 必红。

    if bad:
        _log("✗ self-test 失败：")
        for b in bad:
            _log("   - " + b)
        return 1
    _log("✓ self-test 全部通过（15 条：按日聚合/max_days 截断/根数变多·不变·变 0/单元消失/"
         "范围外/--dry-run 与 --apply 口径/干跑早退顺序）")
    return 0


# ---------------------------------------------------------------- 实跑

def _count_lake(con, triples) -> dict:
    """`{(sym,freq,day): 库内根数}`（只查涉及的单元，按分区裁剪）。"""
    out = {}
    for sym, freq, day in triples:
        try:
            n = con.execute(
                "SELECT count(*) FROM kline WHERE symbol=? AND freq=? "
                "AND CAST(ts AS DATE)=CAST(? AS DATE)", [sym, freq, str(day)]).fetchone()[0]
            out[(sym, freq, str(day))] = int(n or 0)
        except Exception:                                  # noqa: BLE001
            out[(sym, freq, str(day))] = None
    return out


def main() -> int:
    argv = guard_argv(known=KNOWN, usage=_USAGE, value_flags=_VALUE,
                      command=CMD, allow_positional=False)
    if "--self-test" in argv:
        return _self_test()
    as_json = "--json" in argv
    apply_ = resolve_apply(argv)
    max_days = 3
    budget = 600
    for i, a in enumerate(argv):
        if a == "--max-days" and i + 1 < len(argv):
            max_days = int(argv[i + 1])
        if a == "--budget" and i + 1 < len(argv):
            budget = int(argv[i + 1])

    import duckdb                                          # noqa: PLC0415
    from lakedb import lake_attach                          # noqa: PLC0415
    import 加密质检 as QC                                   # noqa: PLC0415
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz  # noqa: PLC0415

    t0 = time.time()
    con = duckdb.connect()
    lake_attach(con, "crypto", ro=not apply_, use=True)

    # ① 拿 C3 的「根数不足·账本 ok」清单，再用 C3 自己的归因分出 fact_stale
    graded_end = _dt.now(_tz.utc).date() - _td(days=QC.LATEST_DAY_GRACE_DAYS)
    want_sql = ", ".join(f"('{f}', {int(n)})" for f, n in QC.BARS_PER_DAY.items())
    # ⚠️ 必须**同时**查「根数不足」与「整天缺失」两组 —— 第一版只看前者，
    #    实测造一个"某标的某天整档为 0"的 case（`GALAUSDT 4h 2026-10-18`）就**抓不到**：
    #    0 根的 (标的,档,日) 在 `kd` 里根本不存在 ⇒ 落进"整天缺失"桶，而 `fact_stale`
    #    只在"根数不足"里找 ⇒ 盲区。两组都归因才能覆盖"原始层有、业务层整档没有"。
    rows = con.execute(f"""
        WITH kd AS (SELECT symbol, freq, CAST(ts AS DATE) d, count(*) n FROM kline GROUP BY 1,2,3),
             want(freq, n) AS (VALUES {want_sql}),
             first AS (SELECT symbol, freq, min(d) d0, max(d) d1 FROM kd GROUP BY 1,2),
             span AS (SELECT symbol, freq, min(d) d0, max(d) d1 FROM kd GROUP BY 1,2),
             have_n AS (SELECT symbol, freq, count(*) n FROM kd GROUP BY 1,2),
             cand AS (SELECT s.symbol, s.freq, s.d0, s.d1 FROM span s
                       JOIN have_n h ON h.symbol=s.symbol AND h.freq=s.freq
                      WHERE date_diff('day', s.d0, s.d1)+1 > h.n),
             expect AS (SELECT symbol, freq, CAST(unnest(generate_series(
                          CAST(d0 + INTERVAL 1 DAY AS TIMESTAMP), CAST(d1 AS TIMESTAMP),
                          INTERVAL 1 DAY)) AS DATE) d FROM cand)
        SELECT t.symbol, t.freq, t.d, t.n FROM kd t
          JOIN want w ON w.freq=t.freq
          JOIN first f ON f.symbol=t.symbol AND f.freq=t.freq
         WHERE t.n <> w.n AND t.d < DATE '{graded_end}' AND t.d <> f.d0
        UNION ALL
        SELECT e.symbol, e.freq, e.d, 0 FROM expect e
          LEFT JOIN kd t ON t.symbol=e.symbol AND t.freq=e.freq AND t.d=e.d
         WHERE t.d IS NULL AND e.d < DATE '{graded_end}'
         ORDER BY 1,2,3
    """).fetchall()

    def _norm(x):
        return x if hasattr(x, "isoformat") else __import__("datetime").date.fromisoformat(str(x)[:10])

    led = {(r[0], r[1], _norm(r[2])) for r in con.execute(
        "SELECT symbol, freq, trade_date FROM import_log WHERE dataset='kline'").fetchall()}
    items_all = [(r[0], r[1], str(r[2]), r[3]) for r in rows]
    attr = QC.attribute_short_gaps(
        items_all, QC._raw_day_bars, lambda s, f, d: (s, f, _norm(d)) in led)
    stale = attr.get(QC.SHORT_FACT_STALE) or []
    _log(f"[{CMD}] 根数不足 {len(items_all)}｜其中 **fact_stale {len(stale)}**"
         f"（raw_missing {len(attr.get(QC.SHORT_RAW_MISSING) or [])}"
         f" / baseline_only {len(attr.get(QC.SHORT_BASELINE_ONLY) or [])}"
         f" / source_half {len(attr.get(QC.SHORT_SOURCE_HALF) or [])}）")
    if not stale:
        _log("  ⇒ 没有「事实层落后」的单元，无需动作")
        if as_json:
            print(json.dumps({"schema": 1, "ok": True, "command": CMD,
                              "data": {"fact_stale": 0}}, ensure_ascii=False))
        return 0

    plan = group_by_day(stale, max_days)
    _log(f"  计划重做 {len(plan)} 天：" + "、".join(f"{d}({'/'.join(f)})" for d, f in plan.items()))
    if not apply_:
        _log("【dry-run】要真跑请加 --apply")
        if as_json:
            print(json.dumps({"schema": 1, "ok": True, "command": CMD,
                              "data": {"fact_stale": len(stale), "plan": plan}}, ensure_ascii=False))
        return 0

    con.close()
    before = {}
    c2 = duckdb.connect()
    lake_attach(c2, "crypto", ro=True, use=True)
    before = _count_lake(c2, [(i[0], i[1], i[2]) for i in stale])
    c2.close()

    touched, failed = [], []
    for day, freqs in plan.items():
        if time.time() - t0 > budget:
            _log(f"  ⏸ 预算用尽（{budget}s），剩余 {len(plan) - len(touched) - len(failed)} 天留待下一轮")
            break
        r = subprocess.run([PY, str(V2 / "落地" / "加密事实层.py"), "--from-raw", "--date", day,
                            "--datasets", "kline", "--freqs", ",".join(freqs)],
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=3600)
        _log(f"  {'✓' if r.returncode == 0 else '✗'} {day} --from-raw rc={r.returncode}")
        if r.returncode != 0:
            failed.append((day, "from-raw", r.returncode, (r.stderr or "")[-160:]))
            continue
        touched.append(day)

    if touched:
        # ④ 只跑一次（全量约 1 分钟；放在全部重做之后）
        r = subprocess.run([PY, str(V2 / "落地" / "加密事实层.py"), "--emit-day-source"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=1800)
        _log(f"  {'✓' if r.returncode == 0 else '✗'} --emit-day-source rc={r.returncode}")
        for day in touched:
            r2 = subprocess.run([PY, str(V2 / "落地" / "加密重建.py"), "--load-day", day,
                                 "--baseline-lake", str(ROOT / "_old_ducklake_crypto_20261028")],
                                capture_output=True, text=True, encoding="utf-8", errors="replace",
                                timeout=5400)
            _log(f"  {'✓' if r2.returncode == 0 else '✗'} {day} --load-day rc={r2.returncode}")
            if r2.returncode != 0:
                failed.append((day, "load-day", r2.returncode, (r2.stderr or "")[-160:]))

    # ⑤ **核心安全判据**：重做后根数不许变少
    c3 = duckdb.connect()
    lake_attach(c3, "crypto", ro=True, use=True)
    after = _count_lake(c3, [(i[0], i[1], i[2]) for i in stale])
    c3.close()
    shrink = verify_no_shrink(before, after, stale)
    if shrink:
        _log(f"  🔴 **{len(shrink)} 个单元重做后根数变少**（安全判据触发）—— 前 5：{shrink[:5]}")
        _log("     ⇒ 立即人工介入：`加密重建.py --load-day` 的标的集合守门应已拦住，若没拦住说明守门失效")
    else:
        _log(f"  ✓ 安全判据通过：{len(stale)} 个 fact_stale 单元重做后**无一变少**")

    ok = not failed and not shrink
    if as_json:
        print(json.dumps({"schema": 1, "ok": ok, "command": CMD,
                          "data": {"fact_stale": len(stale), "touched": touched,
                                   "failed": failed, "shrink": shrink[:10],
                                   "elapsed_s": round(time.time() - t0, 1)}},
                         ensure_ascii=False))
    _log(f"[{CMD}] 完成：重做 {len(touched)} 天｜失败 {len(failed)}｜变少 {len(shrink)}"
         f"｜{time.time() - t0:.0f}s")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
