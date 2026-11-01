# -*- coding: utf-8 -*-
r"""test_deploy_round_gate.py —— 部署「首轮成功」闸的变红回归（DEF-20261101-06 §5③）。

跑法：`%PY% apps\live_crypto\tests\test_deploy_round_gate.py`（rc=0 全绿）

## 为什么要这道闸

2026-11-01 05:22:50 部署后：容器 **healthy**、`live_core.health` rc=0、`docker compose ps` 正常，
**但 magic 每轮 0.2 秒 rc=1**，9 分钟一轮没跑成。部署工具当时报"已切换/成功" ⇒
部署的**最后一道判据必须是业务轮次**，不是"容器起来了"。

## 判据（每条都能"放宽闸门就变红"）

| 用例 | 判什么 | 怎么让它红 |
|:--|:--|:--|
| P1 | 探针解析：五项齐全 | 解析丢字段 ⇒ 红 |
| P2 | 探针缺文件（`rounds_n=-`）⇒ `None`（判不了 ≠ 0 条） | 把 `-` 当 0 ⇒ 红 |
| P3 | 三条齐（换过容器 + 新 rc=0 + 新轮明细）⇒ `ok` | — |
| P4 | **rc=0 但轮明细没变** ⇒ 不通过（wait/fail） | 去掉轮明细判据 ⇒ 红 |
| P5 | **新轮明细但没有 rc=0**（或 rc≠0）⇒ 不通过且点名 rc | 只看轮明细 ⇒ 红 |
| P6 | 容器 StartedAt 没变 ⇒ 不通过（部署没生效） | 去掉 started 判据 ⇒ 红 |
| P7 | `require_rows=False`（非 magic / 回滚后只看活没活）⇒ 只判 rc + started | 仍要求轮明细 ⇒ 红 |
| P8 | `expect_restart=False` ⇒ 不要求 StartedAt 变 | 仍要求 ⇒ 红 |
| P9 | wait/fail 的分界 = `elapsed_s` vs `timeout_s` | 到点仍 wait（永不回滚）⇒ 红 |
| P10 | `fail` 时叙述里**逐条**列出没满足的条件 | 只给一句"失败" ⇒ 红 |
"""
from __future__ import annotations

import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_REPO))
sys.path.insert(0, str(_REPO / "apps"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from apps.live_crypto import deploy as dep                   # noqa: E402

PASS = FAIL = 0

#: 远端探针的**真实**输出格式（`远端实盘.py::_probe_script` 产出，五行 k=v）
PROBE_OK = """state=/srv/adata/state/crypto
rounds_n=312
rounds_md5=9a1b2c3d4e5f60718293a4b5c6d7e8f9
started=2026-11-01T05:31:39.123456789Z
last_rc=[crypto.magic] rc=0 用时 66.2s
"""

PROBE_NO_ROUNDS_FILE = """state=/srv/adata/state/crypto
rounds_n=-
rounds_md5=-
started=2026-11-01T05:31:39.123456789Z
last_rc=[crypto.magic] rc=0 用时 66.2s
"""

PROBE_NOTHING = """state=/srv/adata/state/crypto
rounds_n=-
rounds_md5=-
started=-
last_rc=
"""


def _check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  {detail}")


def _ev(**over) -> dict:
    """造一份"基线"，再用关键字覆盖出"现在"。"""
    base = {"state": "/srv/adata/state/crypto", "rounds_n": 300,
            "rounds_md5": "aaa", "started": "T0",
            "last_rc": "[crypto.magic] rc=0 用时 66.2s", "engine": "magic", "rc": 0}
    base.update(over)
    return base


def main() -> int:
    print(f"=== 部署首轮成功闸 · python {sys.version.split()[0]} ===\n")

    # ── P1/P2 探针解析 ──
    a = dep.parse_round_probe(PROBE_OK)
    _check("P1 探针解析出 state/rounds_n/rounds_md5/started/last_rc/rc",
           (a["state"] == "/srv/adata/state/crypto" and a["rounds_n"] == 312
            and a["rounds_md5"] == "9a1b2c3d4e5f60718293a4b5c6d7e8f9"
            and a["started"] == "2026-11-01T05:31:39.123456789Z"
            and a["rc"] == 0 and a["engine"] == "magic"), str(a))
    b = dep.parse_round_probe(PROBE_NO_ROUNDS_FILE)
    _check("P2 没有轮明细文件 ⇒ rounds_n/rounds_md5 = None（判不了 ≠ 0 条）",
           b["rounds_n"] is None and b["rounds_md5"] is None, str(b))
    c = dep.parse_round_probe(PROBE_NOTHING)
    _check("P2b 全空探针 ⇒ 不抛、字段全 None",
           c["started"] is None and c["last_rc"] is None and c["rc"] is None, str(c))

    # ── P3 三条齐 ⇒ ok ──
    cur = _ev(rounds_n=301, rounds_md5="bbb", started="T1",
              last_rc="[crypto.magic] rc=0 用时 12.0s")
    g = dep.first_round_gate(_ev(), cur, timeout_s=480, elapsed_s=30)
    _check("P3 换过容器 + 新 rc=0 + 新轮明细 ⇒ ok",
           g["state"] == "ok" and g["restarted"] and g["rc_ok"] and g["rows_ok"] is True,
           f"{g['state']} {g['reasons']}")

    # ── P4 轮明细没变 ⇒ 不通过（**这条最容易被"放宽"掉**）──
    cur4 = _ev(rounds_n=300, rounds_md5="aaa", started="T1",
               last_rc="[crypto.magic] rc=0 用时 12.0s")
    g4 = dep.first_round_gate(_ev(), cur4, timeout_s=480, elapsed_s=30)
    _check("P4 rc=0 但**轮明细末行未变** ⇒ 不算成功（还有时间 ⇒ wait）",
           g4["state"] == "wait" and g4["rows_ok"] is False, f"{g4['state']} {g4}")
    g4b = dep.first_round_gate(_ev(), cur4, timeout_s=480, elapsed_s=481)
    # ⚠️ 这里必须写成 `== "..."` 而不是把期望值当 `cond` 传进来：`_check(name, "wait", "fail")`
    #    的 `cond` 是**非空字符串** ⇒ 永远真 ⇒ 假绿（本文件自查时抓到过一次）。
    _check("P4b 等够时间仍没有新轮明细 ⇒ fail（要回滚）", g4b["state"] == "fail", g4b["state"])

    # ── P5 rc 不符 ⇒ 不通过且点名 rc ──
    cur5 = _ev(rounds_n=301, rounds_md5="bbb", started="T1",
               last_rc="[crypto.magic] rc=1 用时 0.2s", rc=1)
    g5 = dep.first_round_gate(_ev(), cur5, timeout_s=480, elapsed_s=30)
    _check("P5 新轮次但 rc=1 ⇒ 不通过", g5["state"] == "wait" and g5["rc_ok"] is False,
           f"{g5['state']} {g5}")
    _check("P5b 叙述里点名 rc=1（事故形态：每轮 0.2s rc=1）",
           any("rc=1" in r for r in g5["reasons"]), str(g5["reasons"]))
    # 既有 rc=0 行又**没有新行**（部署后一轮没跑）⇒ 也不算成功
    cur5c = _ev(rounds_n=301, rounds_md5="bbb", started="T1")
    g5c = dep.first_round_gate(_ev(), cur5c, timeout_s=480, elapsed_s=30)
    _check("P5c 没有新轮次结论行（还是部署前那条）⇒ 不通过",
           g5c["rc_ok"] is False and g5c["state"] == "wait", f"{g5c['state']} {g5c['reasons']}")

    # ── P6 容器没换 ⇒ 不通过 ──
    cur6 = _ev(rounds_n=301, rounds_md5="bbb", started="T0",
               last_rc="[crypto.magic] rc=0 用时 12.0s")
    g6 = dep.first_round_gate(_ev(), cur6, timeout_s=480, elapsed_s=30)
    _check("P6 StartedAt 没变 ⇒ 不通过（部署没生效）",
           g6["state"] == "wait" and g6["restarted"] is False, f"{g6['state']} {g6['reasons']}")

    # ── P7 require_rows=False：非 magic 引擎 / 回滚后只看活没活 ──
    cur7 = _ev(rounds_n=300, rounds_md5="aaa", started="T1",
               last_rc="[crypto.intraday] rc=0 用时 30.0s", engine="intraday")
    g7 = dep.first_round_gate(_ev(), cur7, timeout_s=180, elapsed_s=30, require_rows=False)
    _check("P7 require_rows=False ⇒ 只判 rc + started 即可 ok",
           g7["state"] == "ok" and g7["rows_ok"] is None, f"{g7['state']} {g7['reasons']}")

    # ── P8 expect_restart=False ──
    cur8 = _ev(rounds_n=301, rounds_md5="bbb", started="T0",
               last_rc="[crypto.magic] rc=0 用时 12.0s")
    g8 = dep.first_round_gate(_ev(), cur8, timeout_s=480, elapsed_s=30, expect_restart=False)
    _check("P8 expect_restart=False ⇒ 不要求 StartedAt 变",
           g8["state"] == "ok" and g8["restarted"] is None, f"{g8['state']} {g8['reasons']}")

    # ── P9 wait/fail 分界 ──
    _g9 = dep.first_round_gate(_ev(), _ev(started="T0"), timeout_s=480, elapsed_s=479)
    _check("P9 elapsed<timeout ⇒ wait", _g9["state"] == "wait", _g9["state"])
    _g9b = dep.first_round_gate(_ev(), _ev(started="T0"), timeout_s=480, elapsed_s=480)
    _check("P9b elapsed>=timeout ⇒ fail（到点必须回滚，不许永远等）",
           _g9b["state"] == "fail", _g9b["state"])

    # ── P10 fail 时逐条给原因 ──
    g10 = dep.first_round_gate(_ev(), _ev(started="T0"), timeout_s=10, elapsed_s=99)
    _check("P10 fail 的叙述逐条列出未满足条件（至少 3 条：started/rc/轮明细）",
           g10["state"] == "fail" and len(g10["reasons"]) >= 3
           and "StartedAt" in g10["detail"], f"{g10['reasons']}")

    # ── P11 **基线不可用 ⇒ unknown（判不了），不是 fail ──
    #    2026-11-01 首版实测事故：基线若在 `up` 之后取，StartedAt 两边天然相同
    #    ⇒ restarted 恒 False ⇒ 判据永远判不绿 ⇒ 等满 timeout 把**健康部署自动回滚**。
    #    所以"基线缺失"必须走 unknown（不许据此回滚），而不是 fail。
    g11 = dep.first_round_gate(_ev(started=None), _ev(started="T1"), timeout_s=10,
                              elapsed_s=9999)
    _check("P11 基线缺 StartedAt ⇒ unknown（不许据此自动回滚）",
           g11["state"] == "unknown", f"{g11['state']} {g11['detail']}")
    _check("P11b unknown 明确写「不许据此自动回滚」",
           "不许据此自动回滚" in g11["detail"], g11["detail"])

    print(f"\n=== {PASS} PASS / {FAIL} FAIL ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
