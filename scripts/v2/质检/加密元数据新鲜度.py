# -*- coding: utf-8 -*-
r"""加密元数据新鲜度 —— 仓内**交易所真值快照**的过期判据（B6 · PLAN §4-B6，2026-11-10）。

## 为什么需要（PLAN §3.2 S5 + §4-B6 的风险条）

`报告\元数据\crypto\*.json` 一直被 `.gitignore` 忽略 ⇒ 新 clone / git worktree / 拷目录跑时
**静默退回引擎缺省**（实测两目录 `total_return` 差 ~3%：0.020521 vs 0.021108，各自稳定）。
B6 把三份真值快照进仓（`scripts\v2\元数据\crypto\`）解决"**在不在**"；

**本条判据解决"还准不准"** —— 把真值放进 git 只是把"缺文件"换成"过期但绿"，
如果没有过期判据，那正是本仓反复吃过的"假绿"。所以：

| 年龄（`_meta.generated_at` 起算） | 判定 | 为什么 |
|:--|:--|:--|
| ≤ 90 天 | OK | — |
| > 90 天 | **WARN** | 交易所档位/过滤器会改（`leverageBracket`、`exchangeInfo` 都变过） |
| > 180 天 | **FAIL**（rc=1） | 半年不改几乎必然与交易所脱节 ⇒ 产物里的档位/取整是**旧真值** |
| 文件缺失 / `generated_at` 读不出 | **FAIL** | 判据自己失效 = 最坏的一种绿 |
| `_meta.source_env == "testnet"` | **WARN** + 产物标 `tiers_env="testnet_unverified"` | U-3：testnet 档位**是否等于 live 未验证**，不许冒充 live |

⚠️ `_meta.source_env` 缺失 ⇒ **FAIL**（不是 WARN）：没有它就无法回答"这份是 testnet 还是 live"，
而这正是 U-3 要防的事 —— 判据读不出结论时判红，不判绿。

## 判据自检（每次运行都跑，不靠旗标）

本仓栽过 4 次"判据写了没人跑/跑了不会红"，所以内建 5 例**造红**自检：
200 天 ⇒ FAIL、100 天 ⇒ WARN、10 天 ⇒ OK、testnet ⇒ WARN + 标记、缺文件 ⇒ FAIL。
自检任一不过 ⇒ 本脚本自身 rc=1（判据失效不许静默）。

## 用法

    %PY% scripts\v2\质检\加密元数据新鲜度.py [--json] [--dir <快照目录>] [--now YYYY-MM-DD]

退出码：0 = 全部 OK/WARN（含自检通过）/ 1 = 有 FAIL 或自检不过 / 2 = bad_args。
`--dir` / `--now` 只为判据自证与临时复现（缺省 = 仓内快照 + 今天）。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

# 🔴 路径单一来源（`scripts\v2\路径.py`）：新脚本**不许**写死盘符
# （判据 = 门禁「跨盘一致性」D1，2026-11-10 实测本文件曾被它判红一次）。
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))       # scripts\v2
from 路径 import ROOT                                                 # noqa: E402

#: 仓内真值快照（B6 新增；进版本控制 ⇒ 每个 clone 都有）
SNAP_DIR = ROOT / "scripts" / "v2" / "元数据" / "crypto"
#: legacy 来源（gitignore；只作对照，不参与判定）
WS_DIR = ROOT / "报告" / "元数据" / "crypto"

#: 三份真值与它们各自的**用途**（缺哪份会影响什么，报告里要说清）
FILES = {
    "mmr_tiers_binance.json": "逐符号维持保证金档位 + 强平清算费率（强平判定/强平费）",
    "symbol_filters.json": "逐标的下单过滤器 stepSize/tickSize/minNotional（报单取整/最小名义额）",
    "leverage_brackets.json": "逐标的杠杆档位（杠杆上限校验）",
}

WARN_DAYS = 90
FAIL_DAYS = 180
#: `_meta` 必填字段（B6 契约；`source_env` 缺 = FAIL，见 docstring）
REQUIRED_META = ("generated_at", "source_env", "source_endpoint", "n_symbols")


def _parse_ts(s: str) -> _dt.datetime | None:
    """解析 `_meta.generated_at`（生成器写的是 `2026-10-23T17:18:56+0800` 这种形式）。

    为兼容多种写法，依次试：ISO（含 +0800/无时区/带微秒）/ 常见两种手工格式。
    **认不出就返回 None**（调用方判 FAIL —— 不许"读不出就跳过"）。
    """
    t = str(s or "").strip()
    if not t:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S",
                "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return _dt.datetime.strptime(t, fmt)
        except ValueError:
            continue
    try:                                  # 最后兜底：ISO 无分隔冒号时区（+08:00）
        return _dt.datetime.fromisoformat(t)
    except ValueError:
        return None


def inspect(path: Path, name: str, now: _dt.datetime) -> dict:
    """单份真值的体检结果（**纯函数**：给定目录与"今天"，输出确定 —— 自检直接调它）。"""
    row = {"file": name, "status": "OK", "age_days": None, "generated_at": None,
           "source_env": None, "n_symbols": None, "reasons": [], "warns": [],
           "tiers_env": None}
    if not path.exists():
        row["status"] = "FAIL"
        row["reasons"].append(f"仓内快照缺失：{path}（缺它 ⇒ 管线静默退回引擎缺省）")
        return row
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        row["status"] = "FAIL"
        row["reasons"].append(f"读不出 JSON：{e}")
        return row
    meta = doc.get("_meta")
    if not isinstance(meta, dict):
        row["status"] = "FAIL"
        row["reasons"].append("没有 `_meta` 对象 ⇒ 判不了新鲜度")
        return row
    raw_ts = meta.get("generated_at")
    row["generated_at"] = raw_ts
    row["source_env"] = meta.get("source_env")
    row["n_symbols"] = meta.get("n_symbols")
    missing = [k for k in REQUIRED_META if meta.get(k) in (None, "")]
    if missing:
        # `source_env` 缺失 ⇒ FAIL（判不了 testnet/live）；其余 ⇒ WARN（能判，但契约不全）
        why = f"`_meta` 缺字段 {missing}"
        if "source_env" in missing:
            row["status"] = "FAIL"
            row["reasons"].append(why + " ⇒ 无法判定 testnet/live（U-3）")
        else:
            row["warns"].append(why + "（B6 契约要求 generated_at/source_env/source_endpoint/n_symbols）")
    ts = _parse_ts(raw_ts)
    if ts is None:
        row["status"] = "FAIL"
        row["reasons"].append(f"`_meta.generated_at` 读不出：{raw_ts!r}")
        return row
    # 统一按 **UTC 比较**：`+0800` 与 naive 混用时不能拿本地时区糊过去
    if ts.tzinfo is not None:
        ts_cmp = ts.astimezone(_dt.timezone.utc).replace(tzinfo=None)
    else:
        ts_cmp = ts
    now_cmp = now.astimezone(_dt.timezone.utc).replace(tzinfo=None) \
        if now.tzinfo is not None else now
    age = (now_cmp - ts_cmp).total_seconds() / 86400.0
    row["age_days"] = round(age, 1)
    # 未来时间（时钟错/手改）⇒ 不许当成"很新鲜"
    if age < -1.0:
        row["warns"].append(f"generated_at 在未来（{raw_ts}）—— 时钟或手改，年龄不可信")
    elif age > FAIL_DAYS:
        row["status"] = "FAIL"
        row["reasons"].append(f"{age:.0f} 天 > {FAIL_DAYS} 天 ⇒ 交易所真值几乎必然已变，"
                              f"产物里的档位/取整是旧真值")
    elif age > WARN_DAYS:
        row["warns"].append(f"{age:.0f} 天 > {WARN_DAYS} 天 ⇒ 该重新拉一次真值")
    env = str(row["source_env"] or "").strip().lower()
    if env == "testnet":
        row["tiers_env"] = "testnet_unverified"
        row["warns"].append("source_env=testnet ⇒ 档位是否等于 live **未验证**（U-3）；"
                            "产物会标 tiers_env=testnet_unverified")
    if row["warns"] and row["status"] == "OK":
        row["status"] = "WARN"
    return row


def scan(snap: Path, now: _dt.datetime) -> list[dict]:
    return [inspect(snap / n, n, now) for n in FILES]


# ---------------------------------------------------------------- 判据自检（给判据验牙）
def self_test(now: _dt.datetime) -> list[tuple[str, bool, str]]:
    """造 5 个场景，断言判据**真的会绿、也真的会红**（每次运行都跑）。

    为什么要内建（不靠 `--self-test` 旗标）：本仓实测有判据写了四年没人跑过；
    而"过期判据"这种判据尤其危险 —— 它坏掉时的表现就是**全绿**。
    """
    import tempfile

    cases: list[tuple[str, bool, str]] = []

    def _mk(d: Path, name: str, days_old: float, env: str = "live") -> Path:
        ts = (now - _dt.timedelta(days=days_old)).strftime("%Y-%m-%dT%H:%M:%S+0800")
        p = d / name
        p.write_text(json.dumps({"_meta": {"generated_at": ts, "source_env": env,
                                           "source_endpoint": "x", "n_symbols": 1},
                                 "symbols": {}}, ensure_ascii=False), encoding="utf-8")
        return p

    with tempfile.TemporaryDirectory(prefix="_adata_meta_fresh_") as td:
        d = Path(td)
        r = inspect(_mk(d, "a.json", 10), "a.json", now)
        cases.append(("10 天前 ⇒ OK", r["status"] == "OK", f"实得 {r['status']}"))
        r = inspect(_mk(d, "b.json", 100), "b.json", now)
        cases.append(("100 天前 ⇒ WARN（不是绿）", r["status"] == "WARN",
                      f"实得 {r['status']}"))
        r = inspect(_mk(d, "c.json", 200), "c.json", now)
        cases.append(("200 天前 ⇒ FAIL（能变红）", r["status"] == "FAIL",
                      f"实得 {r['status']}"))
        r = inspect(_mk(d, "d.json", 1, env="testnet"), "d.json", now)
        cases.append(("testnet ⇒ WARN + tiers_env=testnet_unverified",
                      r["status"] == "WARN"
                      and r["tiers_env"] == "testnet_unverified", f"实得 {r}"))
        r = inspect(d / "nope.json", "nope.json", now)
        cases.append(("文件缺失 ⇒ FAIL", r["status"] == "FAIL", f"实得 {r['status']}"))
        p = d / "e.json"
        p.write_text(json.dumps({"_meta": {"generated_at": "不是时间"}}), encoding="utf-8")
        r = inspect(p, "e.json", now)
        cases.append(("generated_at 读不出 ⇒ FAIL", r["status"] == "FAIL",
                      f"实得 {r['status']}"))
    return cases


def main() -> int:
    ap = argparse.ArgumentParser(description="仓内加密交易所真值快照的过期判据（B6）")
    ap.add_argument("--json", action="store_true", help="envelope schema=1 → stdout")
    ap.add_argument("--dir", default=None, help="快照目录（缺省 = 仓内 scripts\\v2\\元数据\\crypto）")
    ap.add_argument("--now", default=None, help="把「今天」钉成某天（YYYY-MM-DD，判据自证用）")
    try:
        a = ap.parse_args()
    except SystemExit as e:
        return 0 if e.code in (0, None) else 2

    snap = Path(a.dir) if a.dir else SNAP_DIR
    if a.now:
        try:
            now = _dt.datetime.strptime(a.now, "%Y-%m-%d")
        except ValueError:
            print(f"bad_args: --now 须为 YYYY-MM-DD，得到 {a.now!r}", file=sys.stderr)
            return 2
    else:
        now = _dt.datetime.now()

    st = self_test(now)
    st_bad = [n for n, ok, _ in st if not ok]
    rows = scan(snap, now)
    fails = [r for r in rows if r["status"] == "FAIL"]
    warns = [r for r in rows if r["status"] == "WARN"]

    if a.json:
        print(json.dumps({"schema": 1, "ok": not fails and not st_bad,
                          "data": {"dir": str(snap), "now": now.strftime("%Y-%m-%d"),
                                   "files": rows,
                                   "failed": [r["file"] for r in fails],
                                   "warned": [r["file"] for r in warns],
                                   "tiers_env": next((r["tiers_env"] for r in rows
                                                      if r["tiers_env"]), None),
                                   "thresholds": {"warn_days": WARN_DAYS,
                                                  "fail_days": FAIL_DAYS},
                                   "self_test": {"total": len(st), "failed": st_bad}}},
                         ensure_ascii=False))
    else:
        print(f"加密元数据新鲜度（仓内真值快照；今天={now:%Y-%m-%d}，"
              f"WARN>{WARN_DAYS}天 / FAIL>{FAIL_DAYS}天）")
        print(f"  目录：{snap}")
        print("-" * 86)
        for r in rows:
            mark = {"OK": "✓", "WARN": "!", "FAIL": "✗"}[r["status"]]
            age = "—" if r["age_days"] is None else f"{r['age_days']:.0f}天"
            print(f"  {mark} {r['file']:<26} {r['status']:<5} 年龄 {age:<8} "
                  f"env={r['source_env']} n={r['n_symbols']}")
            for _w in r["warns"]:
                print(f"      ! {_w}")
            for _f in r["reasons"]:
                print(f"      ✗ {_f}")
        print("  判据自检 %d/%d 通过" % (len(st) - len(st_bad), len(st)))
        if st_bad:
            print("  自检不过 ⇒ 判据本身失效（改判据后必须重跑本自检）：%s" % "；".join(st_bad))
        if WS_DIR.is_dir() and snap == SNAP_DIR:
            print(f"  参考：legacy 目录仍存在（{WS_DIR}；不参与判定，管线优先用仓内快照）")
        if fails:
            print("\n  有 FAIL ⇒ 这几份真值不可信，回测的强平/取整/杠杆校验读的是旧值。")
            print("  修：用生成器重拉 —— apps\\live_crypto\\brackets.py（档位+强平费）、")
            print("      scripts\\v2\\落地\\加密杠杆与下单规则.py（过滤器+杠杆档位），")
            print("      再跑 工作区\\加密域重构_W0\\_gen_meta_snapshot.py 快照进仓。")
        elif not st_bad:
            print("\n  全部在阈值内 ✓" + ("（有 WARN，见上）" if warns else ""))
    return 1 if (fails or st_bad) else 0


if __name__ == "__main__":
    sys.exit(main())
