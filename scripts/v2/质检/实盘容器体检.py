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
  C6b 运行时镜像 `/usr/local/bin/strategy` sha256 == 基础镜像 `/out/strategy` sha256
      （**2026-12-20 加，DEF-20261113-18**：重建 live 镜像只是 `COPY --from` 底座旧文件，
       创建时间比底座新就能骗过 C6 ⇒ 必须逐字节比制品。旧镜像上跑必须 FAIL）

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
from pathlib import Path

#: 仓库根（本文件在 `scripts\v2\质检\`，上溯三级）—— C7 要去 `_state\远端实盘.json` 读配置
ROOT = Path(__file__).resolve().parents[3]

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


def classify_sha(runtime_sha: str | None, base_sha: str | None) -> tuple[bool, str]:
    """纯函数（C6b，DEF-20261113-18）：运行时镜像的 `strategy` 必须与基础镜像**逐字节相同**。

    为什么 C6 不够：live 镜像只是 `COPY --from=<base> /out/strategy /usr/local/bin/strategy`
    —— 重建 live 镜像会让 CreatedAt 变新（C6 过），但带进来的仍是底座里那份旧制品。
    任一侧 sha 取不到 ⇒ False（"不知道"不能当同源）。
    """
    if not runtime_sha or not base_sha:
        return False, f"sha 取不到（runtime={runtime_sha!r}, base={base_sha!r}）⇒ 无法自证同源"
    if runtime_sha != base_sha:
        return False, (f"运行时 {runtime_sha[:12]}… ≠ 基础 {base_sha[:12]}…"
                       f"（重建 live 镜像不会刷新引擎；先重建底座再重建 live）")
    return True, f"{base_sha[:12]}… 同源"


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


def image_file_sha(img: str, path: str, *, timeout: int = 120) -> str | None:
    """`docker run --rm <img> sha256sum <path>` → 64 位 hex；取不到（rc≠0 / 输出坏）⇒ None。"""
    rc, out = _run(["docker", "run", "--rm", "--entrypoint", "sh", img, "-lc",
                    f"sha256sum {path} 2>/dev/null"], timeout=timeout)
    if rc != 0:
        return None
    toks = (out or "").split()
    sha = toks[0].lower() if toks else ""
    return sha if len(sha) == 64 and all(c in "0123456789abcdef" for c in sha) else None


def classify_business(state: str, rows, detail: str = "") -> tuple[bool, str]:
    """C7 的**纯函数**判据：服务器容器里的业务面是不是真的能用（DEF-20261027-05）。

    `state` ∈ {ok, empty, error, skip}；返回 (是否算通过, 判读文案)。
    🔴 `skip` 只在「本机没配置远端」时成立（开发机情形）；**配置了但连不上 = error = 判红**，
    不许把"连不上"当成"没这项能力"。
    """
    if state == "ok":
        return True, detail or f"服务器业务面可查（{rows} 行）"
    if state == "skip":
        return True, f"SKIP：{detail or '本机未配置远端实盘（_state/远端实盘.json 不存在）'}"
    if state == "empty":
        return False, (f"服务器业务表**空**（{rows} 行）—— {detail}"
                       f"；`live daily` 每天会崩，先修数据面再谈容器健康")
    return False, f"服务器业务面**查不了** —— {detail}"


def remote_business(*, timeout: float = 150.0) -> dict:
    """SSH 到服务器，在 A 股容器里查 `biz.day_adj` 的行数（只读）。

    **为什么必须由门禁从外面查**：容器自己的 `docker healthcheck` 在 2026-10-27 那场事故里
    报的是 `Up (healthy)` —— 因为它只看进程/卷，不看业务面。这道判据是外部视角的第二只眼。
    """
    cfg_path = ROOT / "_state" / "远端实盘.json"
    if not cfg_path.exists():
        return {"state": "skip", "rows": None,
                "detail": f"未配置远端实盘（{cfg_path.name} 不存在）"}
    try:
        import importlib.util

        spec = importlib.util.spec_from_file_location("_remote_live", ROOT / "scripts" / "v2" / "远端实盘.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)                      # noqa: SLF001
    except Exception as e:                                # noqa: BLE001
        return {"state": "error", "rows": None, "detail": f"载入远端实盘.py 失败：{e}"}
    try:
        cfg = mod._load_cfg()                             # noqa: SLF001
    except Exception as e:                                # noqa: BLE001
        return {"state": "error", "rows": None, "detail": f"远端配置读不出：{e}"}
    if not (cfg.get("host") and cfg.get("user")):
        return {"state": "skip", "rows": None, "detail": "远端配置缺 host/user（fail-closed 不猜）"}
    cname = cfg.get("ashare_container") or "adata-ashare"
    probe = (
        "import json,sys\n"
        "try:\n"
        " import duckdb\n"
        " sys.path.insert(0,'/opt/adata/scripts/v2')\n"
        " import lakedb\n"
        " c=duckdb.connect()\n"
        " c.execute('SET autoinstall_known_extensions=false; SET autoload_known_extensions=false')\n"
        " lakedb.lake_attach(c,'biz',ro=True,use=True)\n"
        " n=int(c.execute('SELECT count(*) FROM day_adj').fetchone()[0])\n"
        " print(json.dumps({'ok':True,'rows':n}))\n"
        "except Exception as e:\n"
        " print(json.dumps({'ok':False,'err':type(e).__name__+': '+str(e)[:300]}))\n"
    )
    import shlex

    cmd = f"docker exec {shlex.quote(cname)} python -c {shlex.quote(probe)}"
    try:
        p = mod._ssh(cfg, cmd, timeout=timeout)           # noqa: SLF001
    except Exception as e:                                # noqa: BLE001
        return {"state": "error", "rows": None, "detail": f"ssh 探测失败：{e}"}
    out = (p.stdout or "").strip().splitlines()
    if not out:
        return {"state": "error", "rows": None,
                "detail": f"容器内探测无输出（rc={p.returncode}）：{(p.stderr or '')[:200]}"}
    try:
        payload = json.loads(out[-1])
    except Exception:                                     # noqa: BLE001
        return {"state": "error", "rows": None, "detail": f"探测输出不是 JSON：{out[-1][:200]}"}
    if not payload.get("ok"):
        return {"state": "error", "rows": None, "detail": payload.get("err") or "未知错误"}
    rows = int(payload.get("rows") or 0)
    return {"state": "ok" if rows > 0 else "empty", "rows": rows,
            "detail": f"{cname}.biz.day_adj = {rows} 行"}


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
    base_sha = image_file_sha(base_image, "/out/strategy")
    out["sha_base"] = base_sha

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
        # C6b（DEF-20261113-18）：创建时间新 ≠ 引擎新 —— 逐字节比制品
        rt_sha = image_file_sha(img, RUNTIME_STRATEGY)
        out.setdefault("sha_runtime", {})[img] = rt_sha
        ok_s, why_s = classify_sha(rt_sha, base_sha)
        chk(f"C6b {img} 引擎制品 sha == 基础镜像", ok_s, why_s)

    # C7 服务器业务面（DEF-20261027-05）：容器 healthy 但 biz.day_adj 0 行 ⇒ 必须判红
    rb = remote_business()
    ok_b, why_b = classify_business(rb["state"], rb.get("rows"), rb.get("detail", ""))
    chk("C7 服务器业务面可查且非空", ok_b, why_b)
    if rb["state"] == "skip":
        out["remote_skipped"] = True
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
    # ⑬~⑯ C6b：引擎制品 sha 必须与基础镜像逐字节同源（DEF-20261113-18）
    chk("⑬ C6b：sha 相同 ⇒ 放行", classify_sha("a" * 64, "a" * 64)[0])
    ok_d, why_d = classify_sha("b" * 64, "a" * 64)
    chk("⑭ C6b：sha 不同 ⇒ 判红（重建 live 镜像不刷新引擎）",
        (not ok_d) and ("≠" in why_d), f"({why_d[:40]}…)")
    chk("⑮ C6b：运行时 sha 取不到 ⇒ 判红", not classify_sha(None, "a" * 64)[0])
    chk("⑯ C6b：基础 sha 取不到 ⇒ 判红", not classify_sha("a" * 64, None)[0])
    # ⑧ 参数解析：`--help` 文本里的 `--foo=BAR` 也要认出来（去掉 = 后面）
    toks = parse_flags("--liq-order=first --market crypto -h, --help.")
    chk("⑧ `--foo=BAR` / `-h, --help.` 形态能解析",
        {"--liq-order", "--market", "--help"} <= toks, f"(toks={sorted(toks)})")

    # ⑨~⑫ C7 业务面（DEF-20261027-05）：这四条就是 2026-10-27 现场的分类
    chk("⑨ 有行 ⇒ 放行", classify_business("ok", 12345)[0])
    ok_e, why_e = classify_business("empty", 0, "biz.day_adj")
    chk("⑩ **空表 ⇒ 判红**（当日现场：容器 healthy 但 day_adj 0 行）",
        (not ok_e) and ("空" in why_e), f"({why_e[:40]}…)")
    ok_x, why_x = classify_business("error", None, "DATA_PATH 不匹配")
    chk("⑪ **查不了 ⇒ 判红**（catalog 绑死 Windows 路径那类）",
        (not ok_x) and ("查不了" in why_x), f"({why_x[:40]}…)")
    ok_s, why_s = classify_business("skip", None, "未配置")
    chk("⑫ 未配置远端 ⇒ SKIP 不判红（但判读行要写 SKIP）",
        ok_s and why_s.startswith("SKIP"), why_s[:40])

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
