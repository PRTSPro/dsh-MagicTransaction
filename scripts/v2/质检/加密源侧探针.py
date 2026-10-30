# -*- coding: utf-8 -*-
r"""加密「源侧就这些」探针 —— 为 C3 的「整天缺失」找**带证据**的豁免依据。

## 为什么需要它（2026-10-30 实测）

C3 报 **40 个「整天缺失·从未尝试」**，一查全是**同一只标的**：
`ICPUSDT` × `2022-09-22 ~ 2022-09-26` × 8 档 = 40 个。
实测 vision 归档：

| 日期 | `data.binance.vision` |
|:--|:--|
| 2022-09-15 / 09-20 / 09-21 | **HTTP 200** |
| **2022-09-22 ~ 09-26** | **HTTP 404** |
| 2022-09-27 | **HTTP 200** |

⇒ 那 5 天是**币安侧真实中断**（合约停摆/维护），**不是我们的缺口**。
C3 现在把它们判 FAIL，等于要求"取到源侧不存在的数据" —— 永远达不到。

## 三条判据（缺一不算"源侧中断"）

对某个 `(标的, 档, 日)`：
1. 该日 vision **HTTP 404**（源侧没有这个文件）；
2. 该 (标的,档) 在**该日之前**最近 N 天内有 **HTTP 200**（证明标的当时已在交易）；
3. 该 (标的,档) 在**该日之后**最近 N 天内有 **HTTP 200**（证明不是永久下架）。
⇒ 三条齐备才登记为「源侧中断」，写入账本；C3 读到账本才豁免。

> ⚠️ **不带证据的豁免不许进账本**：`--apply` 只写通过三条判据的条目；
> 探不到的（网络失败）一律不写 —— 宁可它继续红，也不许拿猜测当事实。

## 用法

    %PY% scripts\v2\质检\加密源侧探针.py --from-c3 --dry-run    # 只看会登记什么
    %PY% scripts\v2\质检\加密源侧探针.py --from-c3 --apply      # 写账本
    %PY% scripts\v2\质检\加密源侧探针.py --self-test            # 离线自检（不联网）

账本：`E:\A-data\_state\质检\加密源侧无数据.json`
"""
from __future__ import annotations

import json
import sys
from datetime import date, timedelta
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, "E:/A-data/scripts/v2")

LEDGER = Path("E:/A-data/_state/质检/加密源侧无数据.json")
#: 前后各探多少天（找"证明标的当时在交易"的锚点）
NEAR_DAYS = 7


def _url(symbol: str, freq: str, day: date) -> str:
    """vision 日度档 URL（与 `_visionsrc.plan_jobs` 同形，别自己另造一套）。"""
    return (f"https://data.binance.vision/data/futures/um/daily/klines/"
            f"{symbol}/{freq}/{symbol}-{freq}-{day.isoformat()}.zip")


def _probe(sess, symbol: str, freq: str, day: date) -> str:
    """返回 `'200'` / `'404'` / `'err'`。**只判存在性，不下载内容**。"""
    try:
        r = sess.get(_url(symbol, freq, day), timeout=20)
    except Exception:                                      # noqa: BLE001
        return "err"
    if r.status_code == 200:
        return "200"
    if r.status_code == 404:
        return "404"
    return "err"


def _judge(gap: str, freq: str, day: str, *, before: str, after: str) -> tuple[bool, dict]:
    """纯函数（`--self-test` 覆盖）：三条判据 → `(是否源侧中断, 证据)`。"""
    ok = (gap == "404" and before == "200" and after == "200")
    return ok, {"gap": gap, "before": before, "after": after}


def _load_ledger() -> dict:
    if LEDGER.is_file():
        try:
            return json.loads(LEDGER.read_bytes().decode("utf-8"))
        except Exception:                                  # noqa: BLE001
            pass
    return {"schema": 1, "note": "C3「源侧就这些」豁免账本（带 vision 探针证据）",
            "probed_at": None, "entries": []}


def _self_test() -> int:
    bad = []

    def ck(n, c, g=""):
        if not c:
            bad.append(f"{n}（{g}）")

    # ① URL 形态
    u = _url("ICPUSDT", "1d", date(2022, 9, 22))
    ck("①url 形态", u.endswith("ICPUSDT-1d-2022-09-22.zip"), u)
    # ② 三条齐备 ⇒ 是中断
    ok, _ = _judge("404", "1d", "2022-09-22", before="200", after="200")
    ck("②中断判定", ok)
    # ③ 缺口日是 200 ⇒ 不是中断（是我们漏了）
    ok, _ = _judge("200", "1d", "2022-09-22", before="200", after="200")
    ck("③缺口日有数据不许豁免", not ok)
    # ④ 前面没数据 ⇒ 可能是上市前，不是中断
    ok, _ = _judge("404", "1d", "2022-09-22", before="404", after="200")
    ck("④上市前不许豁免", not ok)
    # ⑤ 后面没数据 ⇒ 可能是下架后，不是中断
    ok, _ = _judge("404", "1d", "2022-09-22", before="200", after="404")
    ck("⑤下架后不许豁免", not ok)
    if bad:
        print("✗ self-test 失败：")
        for b in bad:
            print("   -", b)
        return 1
    print("✓ self-test 全部通过（5 例：url 形态/中断三条判据/三种反例）")
    return 0


def main() -> int:
    args = sys.argv[1:]
    if "--self-test" in args:
        return _self_test()
    if "--help" in args or "-h" in args:
        print("用法：加密源侧探针.py --from-c3 [--apply] [--self-test]")
        print("  --from-c3  从 C3 的「整天缺失·从未尝试」清单拿输入")
        print("  --apply    写账本（默认只 dry-run）")
        return 0
    if "--from-c3" not in args:
        print("bad_args: 必须给 --from-c3（只支持从 C3 清单探测）")
        return 2

    apply_ = "--apply" in args

    # 拿 C3 的 never 清单（复用质检自己的口径，不另写 SQL）
    sys.path.insert(0, "E:/A-data/scripts/v2/质检")
    import duckdb                                          # noqa: PLC0415
    from lakedb import lake_attach                          # noqa: PLC0415
    import 加密质检 as QC                                   # noqa: PLC0415

    con = duckdb.connect()
    lake_attach(con, "crypto", ro=True, use=True)

    import requests                                        # noqa: PLC0415
    import _visionsrc as VI                                 # noqa: PLC0415

    sess = VI._session()

    # 从 C3 拿 never（用质检自己的函数，口径唯一）
    gaps = QC.c3_never_items(con) if hasattr(QC, "c3_never_items") else None
    if gaps is None:
        print("✗ 加密质检没有 c3_never_items() —— 先把 C3 的 never 清单暴露成函数")
        return 1
    print(f"C3「整天缺失·从未尝试」= {len(gaps)} 个")

    led = _load_ledger()
    have = {(e["symbol"], e["freq"], e["day"]) for e in led["entries"]}
    added, skipped, unprobed = [], 0, 0

    for sym, fq, day_s in gaps:
        if (sym, fq, day_s) in have:
            skipped += 1
            continue
        d = date.fromisoformat(day_s)
        gap = _probe(sess, sym, fq, d)
        if gap == "err":
            unprobed += 1
            print(f"  ? {sym} {fq} {day_s}: 探测失败（不登记）")
            continue
        before = after = "err"
        for k in range(1, NEAR_DAYS + 1):
            if before != "200":
                before = _probe(sess, sym, fq, d - timedelta(days=k))
            if after != "200":
                after = _probe(sess, sym, fq, d + timedelta(days=k))
            if before == "200" and after == "200":
                break
        ok, ev = _judge(gap, fq, day_s, before=before, after=after)
        tag = "✓源侧中断" if ok else "✗不豁免"
        print(f"  {tag} {sym} {fq} {day_s}｜缺口={gap} 前={before} 后={after}")
        if ok:
            added.append({"symbol": sym, "freq": fq, "day": day_s,
                          "evidence": {"url": _url(sym, fq, d), **ev,
                                       "probe_before": f"-{NEAR_DAYS}d",
                                       "probe_after": f"+{NEAR_DAYS}d"},
                          "reason": "vision 该日 404，且前后各有 200 ⇒ 源侧真实中断"})

    print(f"\n可登记 {len(added)}｜已在账本 {skipped}｜探测失败 {unprobed}")
    if not apply_:
        print("【dry-run】要写账本请加 --apply")
        return 0
    if added:
        led["entries"].extend(added)
        led["probed_at"] = date.today().isoformat()
        LEDGER.parent.mkdir(parents=True, exist_ok=True)
        LEDGER.write_bytes(json.dumps(led, ensure_ascii=False, indent=1).encode("utf-8"))
        print(f"✓ 账本已写：{LEDGER}（{len(led['entries'])} 条）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
