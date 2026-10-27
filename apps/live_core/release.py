# -*- coding: utf-8 -*-
r"""release.py —— **发布判断**：现在这套代码能不能发、发什么版本、怎么回滚。

跑法：
    %PY% -m live_core.release                 # 人读（默认跑快档测试，~60s）
    %PY% -m live_core.release --skip-tests    # 只看静态项（秒级）
    %PY% -m live_core.release --json
    %PY% -m live_core.release --write-manifest 工作区\发布清单.json

## 为什么要有它（2026-10-28）

`preflight` 回答"**已经跑起来的**那套能不能干活"；本模块回答**更早一步**的问题：
"**要不要把它推上线**"。二者混在一起会得出错误结论——
开发机上 `preflight` 常是 `blocked`（没有容器状态目录），但这**不代表**代码不能发。

## 判据（blocking / advisory 分开，别混）

| 项 | 判什么 | 性质 |
|:--|:--|:--|
| R1 工作树干净 | `git status --porcelain` 为空 | blocking |
| R2 快档测试绿 | `apps/live_crypto/tests/run_all.py` rc=0 | blocking |
| R3 加密门禁绿 | `门禁.py --only "加密实盘测试（快档）"` rc=0 | blocking |
| R4 数据面 | `preflight` 的 P5（池 5m 齐整度） | **advisory**（线上走 REST 取行情，不读本地库） |
| R5 发布件齐备 | `docker/Dockerfile.crypto`、`docker/.env`、compose 文件在 | blocking |

**advisory 不过不拦发布**，但会写进清单——因为"数据面差"和"代码不能发"是两件事。
反过来：**blocking 一条不过就 `BLOCKED`**，并在输出里点名是哪条。

## 输出

除了 verdict，还给出**可直接复制**的三条命令：构建 / 部署 / 回滚。
镜像 tag 规则与容器里 `version.json` 的 `image` 字段一致：`<git短sha>-<YYYYMMDD>`。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

REPO = Path(__file__).resolve().parents[2]
PY = str(REPO / ".venv" / "Scripts" / "python.exe")
#: 发布件（缺一个都不能发）
#: ⚠️ 真实文件名是 `compose.yml`（不是 `docker-compose.yml`）——2026-10-28 差点凭印象写死
ARTIFACTS = ("docker/Dockerfile.crypto", "docker/compose.yml")
#: advisory：`docker/.env` 只在**真正部署**那台机器上必需（仓库里是 `.env.example`）
ENV_FILE = "docker/.env"


def _run(cmd: list[str], *, timeout: float = 300.0) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, cwd=str(REPO), capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, f"超时 >{timeout}s"
    return p.returncode, (p.stdout + p.stderr).decode("utf-8", "replace")


def git_info() -> dict:
    rc1, sha = _run(["git", "rev-parse", "--short", "HEAD"], timeout=20)
    rc2, porcelain = _run(["git", "status", "--porcelain"], timeout=20)
    rc3, ahead = _run(["git", "rev-list", "--count", "origin/main..HEAD"], timeout=20)
    rc4, subject = _run(["git", "log", "-1", "--format=%s"], timeout=20)
    dirty = bool(porcelain.strip()) if rc2 == 0 else None
    return {
        "sha": sha.strip() if rc1 == 0 else None,
        "dirty": dirty,
        "dirty_files": [ln for ln in porcelain.strip().splitlines()][:8],
        "ahead_of_origin": int(ahead.strip()) if rc3 == 0 and ahead.strip().isdigit() else None,
        "head_subject": subject.strip() if rc4 == 0 else "",
    }


def image_tag(sha: str | None, when: datetime | None = None) -> str:
    """镜像 tag = `<短sha>-<YYYYMMDD>`（与容器 `version.json` 的 `image` 后缀同构）。"""
    d = (when or datetime.now()).strftime("%Y%m%d")
    return f"{(sha or 'unknown')}-{d}"


def check_git(gi: dict) -> dict:
    if gi.get("dirty"):
        return {"id": "R1 工作树干净", "state": "blocked",
                "detail": f"有 {len(gi['dirty_files'])} 处未提交改动：{gi['dirty_files'][:4]}"
                          f" ⇒ 发出去的镜像与任何 commit 都对不上"}
    if gi.get("sha") is None:
        return {"id": "R1 工作树干净", "state": "unknown", "detail": "读不到 git HEAD（不是 git 仓？）"}
    return {"id": "R1 工作树干净", "state": "ok", "detail": f"HEAD={gi['sha']} 干净"}


def check_tests(*, skip: bool) -> dict:
    if skip:
        return {"id": "R2 快档测试", "state": "unknown", "detail": "已跳过（--skip-tests）：本轮没验"}
    f = REPO / "apps" / "live_crypto" / "tests" / "run_all.py"
    rc, out = _run([PY, str(f)], timeout=300)
    tail = [ln for ln in out.strip().splitlines() if ln.strip()][-1:] or [""]
    if rc != 0:
        return {"id": "R2 快档测试", "state": "blocked", "detail": f"rc={rc}｜{tail[0][:160]}"}
    return {"id": "R2 快档测试", "state": "ok", "detail": tail[0][:160]}


def check_gate() -> dict:
    f = REPO / "scripts" / "v2" / "质检" / "门禁.py"
    rc, out = _run([PY, str(f), "--only", "加密实盘测试（快档）"], timeout=420)
    line = [ln for ln in out.splitlines() if "加密实盘测试" in ln][-1:] or [""]
    if rc != 0:
        return {"id": "R3 加密门禁", "state": "blocked", "detail": f"rc={rc}｜{line[0][:160]}"}
    return {"id": "R3 加密门禁", "state": "ok", "detail": line[0][:160]}


def check_data() -> dict:
    """数据面（advisory）：线上走 REST 取行情，本地库差**不拦发布**。"""
    try:
        sys.path.insert(0, str(REPO / "apps"))
        from live_crypto.preflight import check_pool_data     # noqa: PLC0415

        c = check_pool_data(int(time.time() * 1000))
    except Exception as e:                                    # noqa: BLE001
        return {"id": "R4 数据面", "state": "advisory_unknown",
                "detail": f"判不了（{type(e).__name__}: {str(e)[:60]}）"}
    return {"id": "R4 数据面", "state": "advisory_ok" if c["state"] == "ok" else "advisory_warn",
            "detail": c["detail"]}


def check_artifacts() -> dict:
    miss = [a for a in ARTIFACTS if not (REPO / a).exists()]
    if miss:
        return {"id": "R5 发布件", "state": "blocked", "detail": f"缺：{miss}"}
    env_note = "docker/.env 已就位" if (REPO / ENV_FILE).exists() else \
        "docker/.env 不在本机（部署那台机器必需，见 .env.example）"
    return {"id": "R5 发布件", "state": "ok", "detail": f"{len(ARTIFACTS)} 个发布件齐；{env_note}"}


def check_image(tag: str, *, timeout_s: float = 1800.0) -> dict:
    """R6（可选、blocking）：**真构建镜像 + 在镜像里跑全部用例**。

    为什么值得多花几分钟：宿主绿 ≠ 镜像绿。2026-10-28 实测过一次 ——
    `test_preflight` 在宿主 15/15 全绿，在镜像里 16/1 红（因为没有 lake，P5 恒 unknown）。
    这类"环境依赖"只有**在要发的那份镜像里跑**才抓得到。
    """
    build = ["docker", "build", "-f", "docker/Dockerfile.crypto", "-t",
             f"adata-live-crypto:{tag}", "."]
    rc, out = _run(build, timeout=timeout_s)
    if rc != 0:
        tail = [ln for ln in out.strip().splitlines() if ln.strip()][-2:]
        return {"id": "R6 镜像可构建", "state": "blocked",
                "detail": f"docker build rc={rc}｜{' / '.join(tail)[:200]}"}
    # 两个入口都要跑：交易面（live_crypto）+ 容器健康面（live_core，2026-10-28 起也是门禁域）
    details, bads = [], []
    for runner in ("apps/live_crypto/tests/run_all.py", "apps/live_core/tests/run_all.py"):
        run = ["docker", "run", "--rm", "--entrypoint", "python",
               f"adata-live-crypto:{tag}", runner]
        rc2, out2 = _run(run, timeout=timeout_s)
        tail2 = [ln for ln in out2.strip().splitlines() if ln.strip()][-1:] or [""]
        if rc2 != 0:
            bad = [ln.strip() for ln in out2.splitlines() if ln.strip().startswith("·")]
            bads.append(f"{runner}: rc={rc2}｜{(bad[0] if bad else tail2[0])[:160]}")
        details.append(f"{runner.split('/')[1]}: {tail2[0][:60]}")
    if bads:
        return {"id": "R6 镜像内跑用例", "state": "blocked", "detail": "；".join(bads)[:400]}
    return {"id": "R6 镜像内跑用例", "state": "ok", "detail": "；".join(details)[:400]}


BLOCKING = ("R1", "R2", "R3", "R5", "R6")


def release(*, skip_tests: bool = False, with_image: bool = False) -> dict:
    gi = git_info()
    tag = image_tag(gi.get("sha"))
    checks = [check_git(gi), check_tests(skip=skip_tests), check_gate(),
              check_data(), check_artifacts()]
    if with_image:
        checks.append(check_image(tag))
    blockers = [c for c in checks
                if c["state"] == "blocked" and c["id"][:2] in BLOCKING]
    unknowns = [c for c in checks if c["state"] == "unknown" and c["id"][:2] in BLOCKING]
    verdict = "blocked" if blockers else ("unknown" if unknowns else "ready")
    return {
        "schema": 1, "verdict": verdict, "git": gi, "tag": tag,
        "checks": checks,
        "blockers": [{"id": c["id"], "detail": c["detail"]} for c in blockers],
        "unknown": [{"id": c["id"], "detail": c["detail"]} for c in unknowns],
        "commands": {
            "build": f"docker build -f docker/Dockerfile.crypto -t adata-live-crypto:{tag} .",
            "deploy": f"%PY% scripts\\v2\\远端实盘.py deploy --version {tag}",
            "rollback": "%PY% scripts\\v2\\远端实盘.py rollback",
        },
    }


_ICON = {"ok": "✓", "blocked": "✗", "unknown": "?", "advisory_ok": "·",
         "advisory_warn": "·", "advisory_unknown": "·"}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="live_core.release",
                                 description="发布判断：能不能发 / 发什么版本 / 怎么回滚")
    ap.add_argument("--skip-tests", action="store_true", help="跳过快档测试（只做静态检查）")
    ap.add_argument("--with-image", action="store_true",
                    help="真构建镜像 + 在镜像里跑全部用例（最强判据，几分钟）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--write-manifest", default=None, help="把清单写到这个路径（JSON）")
    a = ap.parse_args(argv)
    res = release(skip_tests=a.skip_tests, with_image=a.with_image)
    if a.write_manifest:
        Path(a.write_manifest).write_text(
            json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    if a.json:
        print(json.dumps(res, ensure_ascii=False))
        return {"ready": 0, "blocked": 1, "unknown": 2}[res["verdict"]]
    print(f"=== 发布判断（{datetime.now():%Y-%m-%d %H:%M}）===")
    for c in res["checks"]:
        print(f"  {_ICON.get(c['state'], '?')} {c['id']:<10} {c['detail']}")
    print(f"\n结论：**{res['verdict'].upper()}**｜镜像 tag = `{res['tag']}`")
    if res["blockers"]:
        for b in res["blockers"]:
            print(f"  ✗ {b['id']}：{b['detail']}")
    if res["unknown"]:
        print("  ⚠ 判不了的项（不等于通过）：")
        for u in res["unknown"]:
            print(f"    ? {u['id']}：{u['detail']}")
    print("\n三条命令：")
    print(f"  构建  {res['commands']['build']}")
    print(f"  部署  {res['commands']['deploy']}")
    print(f"  回滚  {res['commands']['rollback']}")
    return {"ready": 0, "blocked": 1, "unknown": 2}[res["verdict"]]


if __name__ == "__main__":
    raise SystemExit(main())
