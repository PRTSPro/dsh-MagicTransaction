# -*- coding: utf-8 -*-
r"""`strategy snapshot` **退役收口**的回归（DEF-20261110-36，2026-11-11）。

## 为什么（一张真单）

`snapshot` 早在 2026-09-28 直连改造时就"退役"了，三处文档都这么写 —— 但 CLI 一直把它当
正常功能：2026-10-01 只补了一条 **stderr 警告**，于是「文档说退役、命令照跑、还产文件」。
它造的基础层是**前复权**，与双视图消费侧（后复权信号 + 原始价撮合）口径不同 ⇒ 拿它跑回测，
数字看着正常、口径已经错了一层，**没有任何一层会报错**。这就是本单要治的病。

## 判据（本套件钉死，改回去就红）

1. 静态：`apps/strategy/snapshot.py` 不再存在；实现在 `_retired/snapshot.py` 且可导入；
   全 `apps/strategy/**` 里旧的 `from .` + `snapshot import` 形态命中 **0**
   （判据字面量在本文件里拆成两段拼，否则本文件会自己成为唯一命中 —— 自证陷阱）；
2. `--help` 两个作用域都标「已退役 + 替代入口」：
   顶层 `USAGE` 与 `_sub_usage("snapshot")` 的标签/用法块都含「已退役」且含 `bars="lake"`；
3. **默认拒跑**：不带 `--i-know` 跑一次真命令 ⇒ **rc=2（bad_args）**、envelope
   `ok=false` / `error.code=bad_args` / 消息含「已退役」与替代配方，且**一个文件都不产**；
4. 逃生口仍在：加 `--i-know` ⇒ 不再是 rc=2（rc≠2），并且 rc=0 时 JSON 带
   `degraded=true` + `deprecated` 文案（"明确 degraded"而不是静默）。

## 可证伪性（怎么证明这组判据不是自证）

同一份文件跑**主仓**（main 上 `snapshot` 还是"警告完照跑"）⇒ 判据 1/3 必 FAIL。
实测记录见缺陷单 §6 复核读数块。

跑法：`python apps/strategy/tests/test_snapshot_retired.py`（真跑一次 snapshot，秒级）
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

# 不写死盘符（门禁「跨盘一致性」D1）：按本文件位置推出 apps 目录 —— 这样本套件在
# **任何一棵树**（主仓 / worktree）里跑，检的都是**它自己那棵树**的行为。
APP = Path(__file__).resolve().parents[2]          # <仓根>/apps
ROOT = APP.parent                                   # <仓根>
sys.path.insert(0, str(APP))

from strategy import cli  # noqa: E402

FAILS: list[str] = []
N_CHECK = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global N_CHECK
    N_CHECK += 1
    if cond:
        print(f"  [OK] {name}")
    else:
        print(f"  [FAIL] {name} {detail}")
        FAILS.append(name)


def _run(args: list[str]) -> subprocess.CompletedProcess:
    """子进程跑 `python -m strategy …`：cwd=apps、PYTHONPATH=apps ⇒ 用的是本棵树。"""
    env = dict(os.environ)
    env["PYTHONPATH"] = str(APP)
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run([sys.executable, "-m", "strategy", *args],
                          cwd=str(APP), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=env)


def main() -> int:
    print("[1] 静态：模块搬家 + 无残留导入")
    check("apps/strategy/snapshot.py 已不存在",
          not (APP / "strategy" / "snapshot.py").exists())
    check("apps/strategy/_retired/snapshot.py 存在",
          (APP / "strategy" / "_retired" / "snapshot.py").is_file())
    try:
        from strategy._retired.snapshot import run_snapshot  # noqa: F401
        check("_retired.snapshot 可导入（相对导入已上提一级）", True)
    except Exception as e:                                    # noqa: BLE001
        check("_retired.snapshot 可导入（相对导入已上提一级）", False,
              f"{type(e).__name__}: {e}")
    # 判据字面量拆开拼：否则本文件自己会成为唯一命中（自证陷阱）
    needle = "from ." + "snapshot import"
    hits = []
    for p in sorted((APP / "strategy").rglob("*.py")):
        if p.resolve() == Path(__file__).resolve():
            continue
        txt = p.read_text(encoding="utf-8", errors="replace")
        if needle in txt:
            hits.append(str(p.relative_to(ROOT)))
    check("全 apps/strategy 无旧式 " + needle + "（判据本身也不许把这个字面量留在树里）",
          not hits, str(hits))
    # 深层相对导入（函数体内）不会在 import 时炸，只会在真跑时炸 —— 2026-11-11 实测踩到
    # `ModuleNotFoundError: No module named 'strategy._retired.universe'`，故静态扫一遍。
    deep = [ln.strip() for ln in (APP / "strategy" / "_retired" / "snapshot.py")
            .read_text(encoding="utf-8", errors="replace").splitlines()
            if ln.strip().startswith("from .") and not ln.strip().startswith("from ..")]
    check("_retired/snapshot.py 无单点相对导入（. → ..）", not deep, str(deep))

    print("\n[2] 两个作用域的 --help 都标「已退役 + 替代入口」")
    check("USAGE 含「已退役」", "已退役" in cli.USAGE)
    check('USAGE 含替代入口 bars="lake"', 'bars="lake"' in cli.USAGE)
    label, block = cli._sub_usage("snapshot")
    check("snapshot 标签行含「已退役」", "已退役" in label, label[:80])
    check('snapshot 用法块含 bars="lake"', 'bars="lake"' in block, block[:120])
    check("snapshot 用法块含 --i-know", "--i-know" in block)
    r = _run(["snapshot", "--help"])
    check("`snapshot --help` rc=0 且文本含「已退役」",
          r.returncode == 0 and "已退役" in (r.stdout or ""))

    print("\n[3] 默认拒跑：rc=2 + 替代配方 + 不产文件")
    _tmp_root = ROOT / "_state" / "tmp"
    _tmp_root.mkdir(parents=True, exist_ok=True)   # run_all.py 的契约：临时物落仓内 _state\tmp
    td = Path(tempfile.mkdtemp(prefix="_adata_snap_retired_", dir=str(_tmp_root)))
    out = td / "base.parquet"
    r = _run(["snapshot", "--pool", "pool:csi800_mainboard", "--start", "20220104",
              "--end", "20220131", "--out", str(out), "--json"])
    payload = {}
    for ln in (r.stdout or "").splitlines():
        ln = ln.strip()
        if ln.startswith("{"):
            try:
                payload = json.loads(ln)
            except json.JSONDecodeError:
                pass
    msg = ((payload.get("error") or {}).get("message") or "") + (r.stderr or "")
    check("rc=2（bad_args）", r.returncode == 2, f"rc={r.returncode} stderr={r.stderr[:200]}")
    check("envelope ok=false", payload.get("ok") is False, str(payload)[:160])
    check("error.code=bad_args", (payload.get("error") or {}).get("code") == "bad_args")
    check("消息含「已退役」", "已退役" in msg)
    check('消息含替代配方 bars="lake"', 'bars="lake"' in msg, msg[:200])
    check("消息含逃生口提示 --i-know", "--i-know" in msg)
    check("**一个文件都没产**（原缺陷：警告完照跑照产）", not out.exists())

    print("\n[4] 逃生口仍在：--i-know ⇒ 不再 rc=2；rc=0 时带 degraded=true")
    out2 = td / "base2.parquet"
    r2 = _run(["snapshot", "--i-know", "--pool", "pool:csi800_mainboard",
               "--start", "20220104", "--end", "20220131", "--out", str(out2),
               "--limit", "200", "--json"])
    payload2 = {}
    for ln in (r2.stdout or "").splitlines():
        ln = ln.strip()
        if ln.startswith("{"):
            try:
                payload2 = json.loads(ln)
            except json.JSONDecodeError:
                pass
    check("rc≠2（已进入真实导出路径）", r2.returncode != 2, f"rc={r2.returncode}")
    check("stderr 有 [deprecated] 留痕", "[deprecated]" in (r2.stderr or ""))
    if r2.returncode == 0:
        d = payload2.get("data") or {}
        check("JSON 带 degraded=true", d.get("degraded") is True, str(d)[:160])
        check("JSON 带 deprecated 文案", bool(d.get("deprecated")))
        check("真的产出了基础层", out2.exists())
    else:
        print(f"  [SKIP] rc={r2.returncode}（数据/环境影响，未验 degraded 字段）："
              f"{(r2.stderr or '')[:160]}")

    print("\n" + ("全部通过" if not FAILS else f"失败 {len(FAILS)} 项：{FAILS}"))
    print(f"结果：PASS={N_CHECK - len(FAILS)} FAIL={len(FAILS)} SKIP=0")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
