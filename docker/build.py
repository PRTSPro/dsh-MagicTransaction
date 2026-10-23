# -*- coding: utf-8 -*-
r"""build.py —— 实盘镜像的**唯一构建入口**（更新通道的第一段：本机 → 制品）。

为什么要一个入口而不是散着敲 docker 命令（2026-10-23 立）：
老板要求「**保留、预留更新的系统和更新的通道**」。更新通道分三层，本脚本只管第一层：

| 层 | 内容 | 通道 | 本脚本 |
|:--|:--|:--|:--:|
| **制品** | Linux Rust 二进制 | 镜像（build → save → ssh load） | ✅ |
| 代码/策略 | Python / 策略文件 | git 或镜像重建 | 镜像内已含 |
| 数据 | 最小数据集 | 服务器自日更 | 不归这里 |

做的事（顺序固定，任一步失败即停）：

1. **版本号**：`git describe --always --dirty` + 日期 ⇒ `ADATA_VERSION`（可用环境变量覆盖）。
2. **构建** `adata-rust:<版本>` + `adata-rust:linux`（后者是 compose/对拍引用的稳定别名）。
3. **J1 对拍**：`docker/verify_parity.py` —— Linux 制品必须与 Windows 制品**逐位一致**。
   ⚠️ 本机没有 Windows 制品时**跳过并显式标注**（在服务器上构建就是这种情形）。
4. **导出**（可选 `--save`）：`docker save` 成 tar，供 `docker/build.py --ship` 或手工 scp。
5. **打印版本清单**：镜像 tag / 构建时间 / git sha，写进 `_state/实盘/版本.json`。

用法：
    %PY% docker\build.py                     # 构建 + 对拍
    %PY% docker\build.py --save              # 另外导出 tar（dist/）
    %PY% docker\build.py --no-parity         # 只构建（服务器侧/无 Windows 制品时）
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

IMAGE = "adata-rust"
STATE = ROOT / "_state" / "实盘" / "版本.json"


def run(cmd: list[str], *, check: bool = True, cwd: Path | None = None) -> subprocess.CompletedProcess:
    print(f"  $ {' '.join(cmd)}")
    p = subprocess.run(cmd, cwd=str(cwd or ROOT), text=True, encoding="utf-8",
                       errors="replace", capture_output=False)
    if check and p.returncode != 0:
        raise SystemExit(f"命令失败 rc={p.returncode}：{' '.join(cmd)}")
    return p


def version() -> str:
    v = os.environ.get("ADATA_VERSION", "").strip()
    if v:
        return v
    try:
        sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=str(ROOT),
                             capture_output=True, text=True).stdout.strip() or "nogit"
        dirty = subprocess.run(["git", "status", "--porcelain"], cwd=str(ROOT),
                               capture_output=True, text=True).stdout.strip()
        return f"{sha}{'-dirty' if dirty else ''}-{time.strftime('%Y%m%d')}"
    except Exception:                                   # noqa: BLE001
        return f"local-{time.strftime('%Y%m%d-%H%M')}"


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="实盘镜像构建入口")
    ap.add_argument("--save", action="store_true", help="docker save 到 docker/dist/")
    ap.add_argument("--no-parity", action="store_true", help="跳过 J1 对拍")
    ap.add_argument("--image", default=IMAGE)
    a = ap.parse_args(argv)

    ver = version()
    print(f"=== 实盘镜像构建：版本 {ver} ===")

    print("[1/4] 构建 Linux 制品镜像（DuckDB C++ 首次 ~8min，之后走 cache）")
    run(["docker", "build", "--pull=false", "-f", "docker/Dockerfile.rust",
         "-t", f"{a.image}:linux", "-t", f"{a.image}:{ver}", "."])

    print("[2/4] 冒烟：两个二进制在 Linux 下能跑")
    run(["docker", "run", "--rm", f"{a.image}:linux", "sh", "-c",
         "/out/strategy --help > /dev/null && /out/md_tools --help > /dev/null && echo SMOKE_OK"])

    parity = "skipped"
    if not a.no_parity:
        win = ROOT / "scripts" / "md_tools" / "target" / "release" / "strategy.exe"
        if win.exists():
            print("[3/4] J1 对拍（Linux vs Windows 逐位）")
            p = run([sys.executable, str(ROOT / "docker" / "verify_parity.py"),
                     "--image", f"{a.image}:linux"], check=False)
            parity = "pass" if p.returncode == 0 else "FAIL"
            if p.returncode != 0:
                raise SystemExit("✗ J1 对拍失败 —— 拒绝产出（两侧口径不一致的制品不许发布）")
        else:
            print("[3/4] 跳过 J1 对拍：本机无 Windows 制品（服务器侧构建的正常情形）")
    else:
        print("[3/4] 跳过 J1 对拍（--no-parity）")

    if a.save:
        dist = ROOT / "docker" / "dist"
        dist.mkdir(parents=True, exist_ok=True)
        tar = dist / f"{a.image}-{ver}.tar"
        print(f"[4/4] 导出镜像 → {tar}")
        run(["docker", "save", "-o", str(tar), f"{a.image}:{ver}"])

    STATE.parent.mkdir(parents=True, exist_ok=True)
    rec = {"version": ver, "image": f"{a.image}:{ver}", "alias": f"{a.image}:linux",
           "built_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "parity": parity}
    STATE.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n✓ 完成：{rec['image']}（对拍={parity}）")
    print(f"  版本清单已写入 {STATE.relative_to(ROOT)}")
    print("  下一步（服务器）：docker save | ssh <host> docker load → docker compose up -d")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
