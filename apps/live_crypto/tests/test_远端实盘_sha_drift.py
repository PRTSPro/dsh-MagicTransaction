# -*- coding: utf-8 -*-
"""`远端实盘.py` 策略文件漂移判据的回归（DEF-20261113-18 判据侧，2026-12-01）。

## 为什么要这个测试

`cmd_status` 原先**写死**比对 `apps\\strategy\\examples\\crypto\\magic\\crypto_magic_r1_b.py`，
而在产策略是 `crypto_magic_r5e` ⇒ 漂移判据一直在看**一支没在跑的策略**。
2026-12-01 实测三代 sha：线上部署件 `e0615999`（11-09）、仓内 11-17 `20e65f0d`、
今天 `e849759b` ⇒ 真漂移，但旧实现看不出来。

## 锁死什么（每条都能变红）

* `judge_drift` 三态：`True`=不一致 / `False`=一致 / `None`=判不了；**空 sha 绝不当一致**；
* 大小写/空白归一（sha 是十六进制，`E0615999` 与 `e0615999` 不该判漂移）；
* `local_strategy_sha8(name)` 必须解析到**仓内同名文件**，且与 `strategy.layout.find` 一致；
* 解析不到就返回空串（判不了），**不许回落到写死路径**；
* 源码里不许再出现 `crypto_magic_r1_b` 这种写死策略名。

## 负例（去掉三态必须红）

把 `judge_drift` 改回 `bool(a and b and a != b)`（空 sha ⇒ False = 假绿）⇒ 用例 3 立刻红。

跑法：`E:\\A-data\\.venv\\Scripts\\python.exe apps\\live_crypto\\tests\\test_远端实盘_sha_drift.py`

> 放在 `apps/live_crypto/tests/` 而不是 `scripts/v2/tests/` 的原因：这里已有
> `test_deploy_coverage/gate/rollback/round_gate` 这一族**部署控制面**用例，由
> `run_all.py` 统一拉起、再由门禁「加密实盘测试（快档）」域自动跑；
> 另 `scripts/v2` 下新增 py 会撞「分层体检」的未登记棘轮（要改 Builder 的基线文件）。
"""
from __future__ import annotations

import hashlib
import importlib.util
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]

PASS = 0
FAIL = 0


def chk(cond: bool, name: str, got: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  got={got!r}")


def load(path: pathlib.Path, name: str):
    """按文件路径加载模块（本仓文件名带中文，不能 `import`）。"""
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    path = ROOT / "scripts" / "v2" / "远端实盘.py"
    remote = load(path, "_ad_remote")

    print("[1] judge_drift：三代 sha + 一致/不一致")
    for dep, repo, want in [("e0615999", "20e65f0d", True),
                            ("e0615999", "e849759b", True),
                            ("e0615999", "e0615999", False),
                            ("E0615999", " e0615999 ", False)]:
        got = remote.judge_drift(dep, repo)
        chk(got is want, f"judge_drift({dep!r}, {repo!r}) is {want}", got)

    print("[2] 判不了 = None（不是『一致』）")
    for dep, repo in [("", "e0615999"), ("e0615999", ""), ("", ""), (None, None)]:
        got = remote.judge_drift(dep, repo)
        chk(got is None, f"judge_drift({dep!r}, {repo!r}) is None", got)

    print("[3] 解析仓内同名文件（不再写死 r1_b）")
    sha = remote.local_strategy_sha8("crypto_magic_r5e")
    sys.path.insert(0, str(ROOT / "apps"))
    from strategy.layout import find as _find                     # noqa: E402

    p = _find("crypto_magic_r5e", domain="crypto", root=ROOT / "apps" / "strategy" / "examples")
    want = hashlib.sha256(pathlib.Path(p).read_bytes()).hexdigest()[:8]
    chk(sha == want, f"local_strategy_sha8(r5e) == 仓内文件 sha8({want})", sha)
    chk(len(sha) == 8 and all(c in "0123456789abcdef" for c in sha), "sha8 形态合法", sha)

    print("[4] 解析不到 ⇒ 空串（判不了），不回落")
    for bad in ["", "no_such_strategy_xyz_20261201"]:
        got = remote.local_strategy_sha8(bad)
        chk(got == "", f"local_strategy_sha8({bad!r}) == ''", got)

    print("[5] 源码里不许再写死策略名（只查 `cmd_status` 判据体，不查帮助/冒烟示例）")
    src = path.read_text(encoding="utf-8")
    body = src.split("def cmd_status", 1)[1].split("def cmd_exec", 1)[0]
    code = "\n".join(ln for ln in body.splitlines() if not ln.lstrip().startswith("#"))
    chk("crypto_magic_r1_b" not in code, "cmd_status **代码行**不再写死 crypto_magic_r1_b")
    chk("read_bytes()" not in code, "旧的 _local 内联算 sha 已移除（无 read_bytes()）")
    chk("local_strategy_sha8(" in body, "cmd_status 走 local_strategy_sha8（同名解析）")
    chk("deployed_sha" in src and "repo_sha" in src and '"drift"' in src,
        "status 输出字段 deployed_sha/repo_sha/drift 在位")

    print(f"\n==> {'PASS' if FAIL == 0 else 'FAIL'} {PASS} PASS / {FAIL} FAIL")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
