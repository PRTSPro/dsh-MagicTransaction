#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""实盘容器体检 —— 容器里的 Linux 制品**是不是当前源码编出来的**。

判据（rc=0 全过 / 1 有 FAIL / 2 bad_args / 3 内部错）：

  C0 docker 可用性：`docker version` 跑不通 ⇒ **SKIP**（rc=0，判读行写 SKIP）
  C1 基础镜像 `adata-rust:linux` 存在
  C2 基础镜像内 `/out/strategy` 与 `/out/md_tools` 都在
  C3 基础镜像内 `strategy backtest --help` 必含 `REQUIRED_BACKTEST_FLAGS`（现 `liq-order` 一项）
  C4 运行时镜像 `adata-live-crypto:dev` / `adata-live-ashare:dev` 存在
  C5 运行时镜像内 `strategy backtest --help` 同样必含 `REQUIRED_BACKTEST_FLAGS`
  C6 运行时镜像 CreatedAt ≥ 基础镜像 CreatedAt（旧 base 构建的运行时镜像必红）

🔴 **为什么必须有这一域**（IMP-20261024-06 / DEF-20261026-06）：
容器里的引擎是**另一份制品**，它和 Windows 侧 exe 完全独立 —— 2026-10-23 14:13 之后
引擎改了 4 轮（强平/撮合次序/名义杠杆/内存阀），**镜像里的 `strategy` 一直停在旧版本**，
而门禁 76 个域**没有一条**看得见"容器里跑的不是当前代码"。这就是"制品新鲜度"的容器版：
数据判据全绿，而线上跑的引擎是两天前的。实测旧镜像 `--liq-order` 命中 **0**，重建后 **1**。

⚠️ **本域只认「能力可观测」的东西**：不比对文件 mtime（容器内是 UTC、宿主是本地时区，
且 docker 导出时间戳受缓存影响），只比对**`--help` 里能不能认出参数** + **镜像创建先后**。
参数表是**显式列**：新增 CLI 参数后要把它加进本文件的 `REQUIRED_BACKTEST_FLAGS`
（旧镜像就会自动判红）—— 这是**故意**的：判据要跟着"线上该有什么"走，而不是跟着"源码有什么"自动变。
  ⇒ 正因如此本文件带 `--self-test`（纯函数、不碰 docker）：改阈值/改比对方向必须先让用例红。

用法：
    %PY% scripts\\v2\\质检\\实盘容器体检.py [--json] [--self-test]
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

#: 线上引擎**必须**认得的 `strategy backtest` 参数（能力可观测面）。
#: 新增当日引擎参数 ⇒ 加到这里（旧镜像立刻判红）；**只加不改**。
REQUIRED_BACKTEST_FLAGS = ("--liq-order",)

#: 基础镜像与两个运行时镜像（前者被后两者 `COPY --from`）
BASE_IMAGE = "adata-rust:linux"
RUNTIME_IMAGES = ("adata-live-crypto:dev", "adata-live-ashare:dev")
BASE_BINARIES = ("/out/strategy", "/out/md_tools")
RUNTIME_STRATEGY = "/usr/local/bin/strategy"


def classify_flags(found, required=REQUIRED_BACKTEST_FLAGS) -> tuple[bool, list[str]]:
    """纯函数：`found`（实际认得的参数集）是否覆盖 `required` → `(ok, 缺哪些)`。

    缺任意一个即 False（fail-closed）；`required` 为空 = 没有要求（True）。
    """
    miss = [f for f in required if f not in set(found)]
    return (not miss), miss


def classify_order(runtime_created: float | None, base_created: float | None) -> tuple[bool, str]:
    """纯函数：运行时镜像必须**不早于**基础镜像 → `(ok, 说明)`。

    任一未知 ⇒ False（"不知道谁新"不能当通过）；相等放行（同一次构建导出的多标签）。
    """
    if runtime_created is None or base_created is None:
        return False, "镜像创建时间缺失（无法自证新鲜度）"
    if runtime_created + 1e-6 < base_created:
        return False, f"运行时镜像比基础镜像旧 {-1e-6 + base_created - runtime_created:.0f}s"
    return True, "运行时镜像不早于基础镜像"


def _run(cmd: list[str], timeout: int = 120) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except FileNotFoundError:
        return 127, "docker 命令不存在"
    except subprocess.TimeoutExpired:
        return 124, f"超时 {timeout}s"


def docker_available() -> tuple[bool, str]:
    rc, out = _run(["docker", "version", "--format", "{{.Server.Version}}"], timeout=30)
    return (rc == 0 and out.strip() != ""), out.strip()[:120]


def image_created(img: str) -> float | None:
    rc, out = _run(["docker", "image", "inspect", "-f", "{{.Created}}", img], timeout=60)
    if rc != 0:
        return None
    import datetime as _dt
    txt = out.strip().splitlines()[-1] if out.strip() else ""
    try:                                        # RFC3339 + 纳秒
        main = txt.split(".")[0].replace("Z", "")
        return _dt.datetime.fromisoformat(main).replace(tzinfo=_dt.timezone.utc).timestamp()
    except Exception:  # noqa: BLE001
        return None


def parse_flags(text: str) -> set[str]:
    """从 `--help` 文本里抽 `--xxx` 参数集。

    `--foo=BAR` 只取 `--foo`（`=` 与 `,` 当分隔）；行尾句号剥掉（`-h, --help.` 这种）。
    纯函数，`--self-test` 直接覆盖它。
    """
    flags = set()
    for tok in text.replace("=", " ").replace(",", " ").split():
        tok = tok.strip()
        if tok.startswith("--") and len(tok) > 2:
            flags.add(tok.rstrip("."))
    return flags


def help_flags(img: str, cmd: str = "/out/strategy backtest --help") -> set[str]:
    """在镜像里跑一条命令，返回它认得的 `--xxx` 参数集（跑不通 ⇒ 空集 = 判红方向）。"""
    rc, out = _run(["docker", "run", "--rm", "--entrypoint", "sh", img, "-lc", cmd], timeout=180)
    return parse_flags(out) if rc == 0 else set()


def probe(base_image: str = BASE_IMAGE) -> dict:
    out = {"checks": [], "skipped": False, "flags_base": [], "flags_runtime": {}}

    def chk(name, ok, detail, warn=False):
        out["checks"].append({"name": name, "ok": bool(ok), "warn": bool(warn),
                              "detail": str(detail)})

    ok_docker, detail = docker_available()
    chk("C0 docker 可用", ok_docker, detail or "docker version 无输出（Docker Desktop 没起？）")
    if not ok_docker:
        out["skipped"] = True
        return out

    created_base = image_created(base_image)
    chk(f"C1 基础镜像存在（{base_image}）", created_base is not None,
        "在" if created_base is not None else "不存在 ⇒ `docker build -f docker/Dockerfile.rust -t adata-rust:linux .`")

    rc, ls = _run(["docker", "run", "--rm", "--entrypoint", "sh", base_image, "-lc",
                   "ls -1 /out 2>/dev/null"], timeout=120)
    have = set(ls.split()) if rc == 0 else set()
    miss_bin = [b for b in BASE_BINARIES if b.split("/")[-1] not in have]
    chk("C2 基础镜像内两个二进制都在", not miss_bin, f"缺 {miss_bin}" if miss_bin else f"/out={sorted(have)}")

    flags_base = help_flags(base_image)
    out["flags_base"] = sorted(flags_base)
    ok_f, miss = classify_flags(flags_base)
    chk("C3 基础镜像引擎认得当日参数", ok_f,
        f"缺 {miss}（旧镜像 ⇒ 重建 Dockerfile.rust）" if miss else f"{list(REQUIRED_BACKTEST_FLAGS)} 全在")

    for img in RUNTIME_IMAGES:
        c_rt = image_created(img)
        chk(f"C4 运行时镜像存在（{img}）", c_rt is not None, "在" if c_rt is not None else "不存在 ⇒ 重建运行时镜像")
        if c_rt is None:
            continue
        flags_rt = help_flags(img, f"{RUNTIME_STRATEGY} backtest --help 2>&1")
        out["flags_runtime"][img] = sorted(flags_rt)
        ok_rt, miss_rt = classify_flags(flags_rt)
        chk(f"C5 {img} 内引擎认得当日参数", ok_rt,
            f"缺 {miss_rt}（该镜像用的是旧 base ⇒ 重建它）" if miss_rt else "全在")
        ok_o, why = classify_order(c_rt, created_base)
        chk(f"C6 {img} 不早于基础镜像", ok_o, why)
    return out


def _self_test() -> int:
    ok = True

    def chk(name, cond, detail=""):
        nonlocal ok
        print(f"  {'OK ' if cond else 'FAIL'} {name} {detail}")
        ok &= bool(cond)

    # ① 参数覆盖：全在 ⇒ 过
    good, miss = classify_flags({"--liq-order", "--market"})
    chk("① 参数全在 ⇒ 放行", good and not miss, f"(miss={miss})")
    # ② 负例：旧镜像（一个都没有）⇒ 必红（这条就是 2026-10-23 的真实状态）
    good, miss = classify_flags({"--market"}, ("--liq-order",))
    chk("② 缺当日参数（旧镜像）⇒ 判红", (not good) and miss == ["--liq-order"], f"(miss={miss})")
    # ③ 空要求 ⇒ 放行（required 为空不许永远红）
    chk("③ required 为空 ⇒ 放行", classify_flags({"x"}, ()) == (True, []))
    # ④ 先后：运行时更新 ⇒ 过
    chk("④ 运行时比基础新 ⇒ 放行", classify_order(200.0, 100.0)[0])
    # ⑤ 负例：运行时比基础旧 ⇒ 必红（换了 base 没重建运行时）
    chk("⑤ 运行时比基础旧 ⇒ 判红", not classify_order(100.0, 200.0)[0])
    # ⑥ 未知创建时间 ⇒ 判红（不许"不知道"当通过）
    chk("⑥ 创建时间缺失 ⇒ 判红", not classify_order(None, 200.0)[0])
    # ⑦ 相等 ⇒ 放行
    chk("⑦ 同批导出（相等）⇒ 放行", classify_order(100.0, 100.0)[0])
    # ⑧ 参数解析：`--help` 文本里的 `--foo=BAR` 也要认出来（去掉 = 后面）
    toks = parse_flags("--liq-order=first --market crypto -h, --help.")
    chk("⑧ `--foo=BAR` / `-h, --help.` 形态能解析",
        {"--liq-order", "--market", "--help"} <= toks, f"(toks={sorted(toks)})")

    print("自检：" + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="实盘容器体检：容器里的 Linux 制品是不是当前源码编出来的")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--base-image", default=BASE_IMAGE,
                    help=f"覆盖基础镜像名（**只为验证判据能红**，例：指到旧镜像 "
                         f"adata-rust:2108809-dirty-20261023 看 C3 是否变红）；缺省 {BASE_IMAGE}")
    a = ap.parse_args(argv)
    if a.self_test:
        return _self_test()

    out = probe(a.base_image)
    n_fail = sum(1 for c in out["checks"] if not c["ok"])
    warn = sum(1 for c in out["checks"] if c["ok"] and c["warn"])
    if out["skipped"]:
        verdict = "SKIP"
    elif n_fail:
        verdict = "FAIL"
    elif warn:
        verdict = "WARN"
    else:
        verdict = "PASS"

    if a.json:
        print(json.dumps({"schema": 1, "command": "实盘容器体检", "ok": verdict != "FAIL",
                          "verdict": verdict, "fail": n_fail, "warn": warn, **out},
                         ensure_ascii=False))
    else:
        print("实盘容器体检 —— 容器里的 Linux 制品 vs 当前源码（能力可观测面）")
        for c in out["checks"]:
            print(f"  {'✓' if c['ok'] else '✗'} {c['name']}  {c['detail']}")
        print(f"==> 实盘容器 {verdict}（FAIL {n_fail} / WARN {warn}）"
              + ("｜docker 不可用 ⇒ SKIP（本域不判红，但要记得它没验）" if out["skipped"] else ""))
    return 0 if verdict in ("PASS", "WARN", "SKIP") else 1


if __name__ == "__main__":
    sys.exit(main())
