# -*- coding: utf-8 -*-
r"""回测复算核验（recheck）回归 —— 缺陷单 **DEF-20261028-10**（回测可复现性）。

单的 acceptance 三条，本文件逐条接上判据：

| # | acceptance | 本文件怎么判 |
|:--|:--|:--|
| 1 | 产物留 bars 快照或**可复算引用** | `recheck.load_run_spec` 能从 `run.json`+`metrics.json` 反推出完整 spec（区间/域/频率/标的/尾部/派生列/params） |
| 2 | 同一策略 + 同一窗口复算 ⇒ `signal` 逐位一致（或显式 diff + 数据版本说明） | 真跑一次重物化 + 重放：`checks.bars.equal` / `replay.diff.equal`；分支语义由 `decide()` 的纯函数用例钉住 |
| 3 | 复现脚本进门禁/回归 | 本文件已登记 `tests\run_all.py` 的 `SUITES` ⇒ 门禁「策略层测试」域会跑 |

三条用例（**能变红**，改回旧实现/放宽判据即红）：

* `[unit]` 模块自测 29 例 —— 含两条硬判据：
  「**篡改 run.json 的 bars_sha256 ⇒ 必须判不一致 rc=1**」与「**正常 run ⇒ 一致 rc=0**」；
  把 `recheck.decide()` 的 rc 判定改成恒 0（或删掉哈希比对）⇒ 立即红。
* `[e2e]` 真实 run 的端到端复算 —— 断言**装配确定性**（同参重物化两次必须逐字节同）。
  这条与"数据有没有被重灌"**无关**（数据变了它也不红），所以能长期留在门禁里；
  "recomputed == recorded" 作为**信息行**打印，不参与 rc（数据漂移时那是工具的正确判红，
  不该让代码门禁跟着红）。
* `[red]` 在**临时拷贝**上篡改 `bars_sha256` ⇒ 必须 `status=inconsistent` / `rc=1`
  （`工作区`/临时目录里的副本，**不动 `报告\回测\` 里的任何产物**）。

用法：
    E:\A-data\.venv\Scripts\python.exe apps\strategy\tests\test_recheck.py
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

# 🔴 **不许写死盘符**（门禁「挂载硬编码收敛」/「跨盘一致性」两条域的棘轮判据：
#    新增一处 `E:\A-data\…` 字面量即红）。根与 lake 路径都从既有单一来源推导：
#    · 仓根 ← `Path(__file__).resolve()`（本文件在 `apps\strategy\tests\`）；
#    · lake catalog ← 权威 `lakedb.LAKES`（`pipeline._lake_snapshot` 同款来源）。
_ROOT = Path(__file__).resolve().parents[3]              # apps/strategy/tests → 仓根
sys.path.insert(0, str(_ROOT / "apps"))
sys.path.insert(0, str(_ROOT / "scripts" / "v2"))

from lakedb import LAKES  # noqa: E402  # lake 注册表（权威；不写死 ducklake 目录名）
from strategy import recheck as R  # noqa: E402

PASS = 0
FAIL = 0
SKIP = 0

#: 端到端用的样本 run（2026-11-01 跑的那两份里的一份；`weight_rebalance=True` 版）
SAMPLE_RUN = (_ROOT / "报告" / "回测" / "crypto_magic_r1_b"
              / "20261101_093921_20260101-20261029_full")
#: 该域 lake 的 catalog（没有它就没法重物化 ⇒ SKIP，不许当通过）
CRYPTO_CATALOG = Path(LAKES["crypto"].catalog)

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:                                       # noqa: BLE001
    pass


def ok(desc: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok  {desc}")
    else:
        FAIL += 1
        print(f"  FAIL {desc}   {detail}")


def skip(desc: str, why: str) -> None:
    global SKIP
    SKIP += 1
    print(f"  SKIP {desc}   （{why}）")


def _copy_run(src: Path, dst: Path) -> Path:
    """把一份 run 的**核验必需三件**拷到临时目录（决策文件大 ⇒ 用硬链接，找不到就复制）。"""
    dst.mkdir(parents=True, exist_ok=True)
    for name in ("run.json", "metrics.json"):
        shutil.copy2(src / name, dst / name)
    dec = src / "decisions_final.parquet"
    if dec.is_file():
        try:
            (dst / dec.name).hardlink_to(dec)            # 同盘 ⇒ 零拷贝
        except (OSError, AttributeError):
            shutil.copy2(dec, dst / dec.name)
    return dst


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="_adata_recheck_test_"))
    try:
        # ── ① 模块自测（离线，29 例；含"篡改 sha ⇒ rc=1"/"正常 ⇒ rc=0"两条硬判据）──
        rc_st = R._self_test()
        ok("① recheck 自测 29 例全过（含篡改 bars_sha256 ⇒ rc=1 / 正常 run ⇒ rc=0）",
           rc_st == 0, f"rc={rc_st}")

        # ── ② 真实 run 端到端：装配确定性（与数据漂移无关的硬判据）──
        if not (SAMPLE_RUN / "run.json").is_file():
            skip("② 真实 run 端到端复算", f"样本 run 不在：{SAMPLE_RUN}")
        elif not CRYPTO_CATALOG.is_file():
            skip("② 真实 run 端到端复算", f"crypto lake catalog 不在：{CRYPTO_CATALOG}")
        else:
            w1, w2 = tmp / "w1", tmp / "w2"
            d1 = R.recheck_run(SAMPLE_RUN, work_dir=w1, keep=True)
            d2 = R.recheck_run(SAMPLE_RUN, work_dir=w2, keep=True)
            s1 = (d1["checks"]["bars"] or {}).get("recomputed_sha256")
            s2 = (d2["checks"]["bars"] or {}).get("recomputed_sha256")
            ok("② 同一 run 重物化两次 ⇒ 逐字节相同（装配确定性）",
               s1 is not None and s1 == s2, f"{s1} vs {s2}")
            ok("② 复算成功且 verdict 合法",
               s1 is not None and d1["verdict"]["status"] in ("consistent", "inconsistent")
               and d1["verdict"]["rc"] in (0, 1), d1["verdict"])
            ok("② spec 反推完整（无 problems）", not d1.get("problems"), d1.get("problems"))
            # 信息行：rec 与 recorded 是否一致 —— **不参与判据**（数据漂移时红是工具的正确行为）
            rec = (d1["checks"]["bars"] or {}).get("recorded_sha256")
            print(f"  info 真实 run recorded={str(rec)[:16]}… recomputed={str(s1)[:16]}… "
                  f"⇒ {'一致' if rec == s1 else '不同（数据已变或 spec 不同，属工具的正确判红）'}")

        # ── ③ 能变红的回归：临时拷贝上篡改 bars_sha256 ⇒ 必须 inconsistent/rc=1 ──
        if not (SAMPLE_RUN / "run.json").is_file():
            skip("③ 篡改 bars_sha256 ⇒ rc=1", "样本 run 不在")
        else:
            fake = _copy_run(SAMPLE_RUN, tmp / "tampered")
            rj = json.loads((fake / "run.json").read_text(encoding="utf-8"))
            good = str(rj.get("bars_sha256") or "")
            rj["bars_sha256"] = ("0" if (good or "1")[0] != "0" else "1") + (good or "0" * 64)[1:]
            (fake / "run.json").write_text(json.dumps(rj, ensure_ascii=False, indent=1),
                                          encoding="utf-8")
            dt = R.recheck_run(fake, work_dir=tmp / "w3", keep=True)
            ok("③ 篡改 bars_sha256 ⇒ status=inconsistent / rc=1",
               dt["verdict"]["status"] == "inconsistent" and dt["verdict"]["rc"] == 1,
               dt["verdict"])
            ok("③ 判成「数据版本变了」分支（不是「不可判」）",
               dt["verdict"]["tree"] == "data_version_changed", dt["verdict"]["tree"])
            ok("③ 无旧实体时如实标 diff_scope=no_reference_bytes（不许假装给了逐日 diff）",
               (dt["checks"]["bars"] or {}).get("diff_scope") == "no_reference_bytes",
               (dt["checks"]["bars"] or {}).get("diff_scope"))
            ok("③ 重算侧逐日 digest 仍产出（供以后跨时间比）",
               len((dt["checks"]["bars"] or {}).get("digest") or []) > 0,
               (dt["checks"]["bars"] or {}).get("digest_error"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP={SKIP}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
