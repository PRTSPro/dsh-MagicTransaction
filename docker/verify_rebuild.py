# -*- coding: utf-8 -*-
r"""verify_rebuild.py —— **判据 J2：容器可重建**（容器全删、状态不丢、能续跑）。

## 为什么这条判据不能靠"手动试一下"

Docker 化最容易骗自己的一点：容器起来了、日志好看，但**状态写在了容器层**
（`docker run -v` 漏了、路径写成 `/app/data` 而不是 `/state`）。
这种镜像一旦重建就**静默回到几天前**——比崩掉更危险。

本脚本用**具名卷**模拟"宿主机上的持久卷"，跑完整生命周期：

| 步 | 动作 | 判据 |
|:--|:--|:--|
| S1 | 空卷 + `live_core.version --json` | 无版本清单 ⇒ 证明"没启动过就是没有"（不是凭空造一个） |
| S2 | 起容器跑一轮调度器（`--once`） | `<vol>/version.json` + `heartbeat.json` 落盘 |
| S3 | 在**卷里**建一个空台账（模拟服务器首次 init） | —— |
| S4 | 再起一次（模拟升级/重启） | `version.prev.json` 出现 = **上一版被保留**（回滚依据） |
| S5 | `live_core.health --role <role>` | rc=0（H1~H4 全绿） |
| S6 | **删容器**（不删卷）再起一次 | 版本号仍在、`prev` 内容正确 ⇒ 状态确实在卷里 |
| S7 | 反证：另起一个**空卷**容器 | health 必红（H1 缺版本）⇒ 证明 S5 不是因为检查太松 |

用法：
    %PY% docker\verify_rebuild.py                 # 只验 ashare（快）
    %PY% docker\verify_rebuild.py --role both     # 两个都验
退出码：0 全绿 / 1 有判据红。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

IMAGES = {"ashare": "adata-live-ashare:dev", "crypto": "adata-live-crypto:dev"}
LEDGERS = {"ashare": "live.duckdb", "crypto": "ledger.duckdb"}

_fail = 0
_pass = 0


def chk(name: str, cond: bool, detail: str = "") -> None:
    global _fail, _pass
    if cond:
        _pass += 1
        print(f"  ✓ {name}")
    else:
        _fail += 1
        print(f"  ✗ {name}  {detail}")


def sh(cmd: list[str], timeout: float = 300.0) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout)


def verify(role: str) -> None:
    img = IMAGES[role]
    vol = f"adata_j2_{role}_{uuid.uuid4().hex[:8]}"
    print(f"\n=== J2 容器可重建：{role}（镜像 {img}，卷 {vol}）===")
    sh(["docker", "volume", "create", vol])
    # ⚠️ 镜像的 ENTRYPOINT 是调度器（`python -m live_core.scheduler`）⇒ 想跑别的 python
    #    命令必须用 `--entrypoint python` 覆盖，否则参数会被当作 scheduler 的选项
    #    （实测报 `unrecognized arguments: python -m live_core.version`）。
    base = ["docker", "run", "--rm", "-v", f"{vol}:/state", "-e", "ADATA_STATE_DIR=/state"]
    run = [*base, "--entrypoint", "python", img]
    run_sched = [*base, img]

    def run_json(*args: str) -> tuple[int, dict | None, str]:
        p = sh([*run, *args])
        js = None
        for ln in reversed((p.stdout or "").strip().splitlines()):
            s = ln.strip()
            if s.startswith("{") and s.endswith("}"):
                try:
                    js = json.loads(s)
                    break
                except ValueError:
                    pass
        return p.returncode, js, ((p.stdout or "") + (p.stderr or ""))[-600:]

    try:
        # S1 空卷：没有版本清单
        rc, js, out = run_json("-m", "live_core.version", "--json")
        chk("S1 空卷无版本清单（rc=1）", rc == 1 and js is not None and js.get("current") is None,
            f"rc={rc} out={out[:200]}")

        # S2 起一轮调度器（走镜像 ENTRYPOINT）
        p = sh([*run_sched, "--once", "--interval", "1"])
        chk("S2 调度器 --once rc=0", p.returncode == 0, f"rc={p.returncode} {p.stderr[-300:]}")
        rc, js, out = run_json("-m", "live_core.version", "--json")
        chk("S2 版本清单已落盘", rc == 0 and (js or {}).get("current", {}).get("role") == role,
            f"rc={rc} {out[:250]}")
        first_image = ((js or {}).get("current") or {}).get("image")

        # S3 建空台账（模拟首次 init；用镜像里的 duckdb）
        p = sh([*run, "-c",
                f"import duckdb;c=duckdb.connect('/state/{LEDGERS[role]}');"
                f"c.execute('CREATE TABLE IF NOT EXISTS probe(x INT)');c.close()"])
        chk("S3 台账建好", p.returncode == 0, p.stderr[-300:])

        # S4 再起一次 ⇒ prev 出现
        p = sh([*run_sched, "--once", "--interval", "1"])
        rc, js, out = run_json("-m", "live_core.version", "--json")
        prev = ((js or {}) or {}).get("previous") or {}
        chk("S4 上一版被保留（version.prev.json）", prev.get("image") == first_image,
            f"prev={prev.get('image')!r} first={first_image!r}")

        # S5 健康检查（S4 已写心跳；crypto 需要 reconcile.json，这里只验 ashare 的 H1~H4）
        p = sh([*run, "-m", "live_core.health", "--role", role])
        if role == "crypto":
            # H5 要求对账记录：这里补一条零异常的，再验一次（证明 H5 正常路径也通）
            sh([*run, "-c",
                "import json,pathlib;pathlib.Path('/state/reconcile.json').write_text("
                "json.dumps({'zero_anomaly':True,'verdict':'ZERO_ANOMALY'}),encoding='utf-8')"])
            p = sh([*run, "-m", "live_core.health", "--role", role])
        chk("S5 health rc=0", p.returncode == 0, (p.stdout or "")[-500:])

        # S6 删容器（--rm 已删）再起：状态仍在
        p = sh([*run_sched, "--once", "--interval", "1"])
        rc, js, out = run_json("-m", "live_core.version", "--json")
        chk("S6 重建后版本仍在", rc == 0 and (js or {}).get("current") is not None, out[:250])

        # S7 反证：空卷必红
        vol2 = f"{vol}_empty"
        sh(["docker", "volume", "create", vol2])
        p2 = sh(["docker", "run", "--rm", "-v", f"{vol2}:/state", "-e", "ADATA_STATE_DIR=/state",
                 "--entrypoint", "python", img, "-m", "live_core.health", "--role", role])
        chk("S7 空卷 health 必红（判据不松）", p2.returncode == 1, f"rc={p2.returncode}")
        sh(["docker", "volume", "rm", vol2])
    finally:
        sh(["docker", "volume", "rm", "-f", vol])


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="判据 J2：容器可重建")
    ap.add_argument("--role", default="ashare", choices=["ashare", "crypto", "both"])
    a = ap.parse_args(argv)
    roles = ["ashare", "crypto"] if a.role == "both" else [a.role]
    for r in roles:
        if sh(["docker", "image", "inspect", IMAGES[r]]).returncode != 0:
            print(f"[skip] 镜像不存在：{IMAGES[r]}（先跑 docker/build.py + 两个运行时镜像构建）")
            continue
        verify(r)
    print(f"\n=== J2：{_pass} PASS / {_fail} FAIL ===")
    return 1 if _fail else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
