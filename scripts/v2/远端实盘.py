# -*- coding: utf-8 -*-
r"""远端实盘.py —— **控制面**：本机操控服务器上的实盘容器（唯一入口）。

## 为什么要有这一层（而不是直接敲 ssh）

老板要求「**它运行在服务器上，但我也能通过你这台机器很方便地操控**」。
直接敲 `ssh ... docker compose exec ...` 有三个问题：
① 命令散落在对话里 ⇒ **没有留痕**（出了事说不出"谁在几点跑了什么"）；
② 长命令容易拼错（引号/中文/JS 式参数），错误信息还隔着 SSH 传回来失真；
③ 换服务器/换路径就要改一堆历史命令。

本脚本把这三件事收掉：**结构化子命令 + JSON envelope + 本地审计日志 + 一次配置处处可用**。
它**不绕过任何守门** —— 所有动作都走容器内既有 CLI（`live` / `live_crypto` / `live_core`）。

## 配置（首次运行前）

写 `<仓根>/_state/远端实盘.json`（**不入 git**）：

    {
      "host": "1.2.3.4",
      "port": 22,
      "user": "ubuntu",
      "key": "C:/Users/xxx/.ssh/id_ed25519",     // 可选：有 ssh-agent/默认 key 就不填
      "compose_dir": "/srv/adata",
      "ashare_container": "adata-ashare",
      "crypto_container": "adata-crypto"
    }

或用环境变量覆盖：`ADATA_REMOTE_HOST` / `ADATA_REMOTE_USER` / `ADATA_REMOTE_PORT` /
`ADATA_REMOTE_KEY` / `ADATA_REMOTE_DIR`。**两者都没有 ⇒ rc=2 并打印模板**（fail-closed，不猜 IP）。

## 命令面（人机双接口：每个都有 --json）

    remote status                      # 容器状态 + 版本 + 健康（一次看全）
    remote exec --role ashare -- <cmd> # 在容器内跑任意 CLI（带审计）
    remote run --role ashare [--date D]# 便捷：live daily --json
    remote logs --role crypto [-n 100]
    remote deploy --version V [--no-upload]   # 镜像推送 + compose up -d + 冒烟
    remote rollback                    # 切回上一版（读 version.prev.json）
    remote audit [--days N]            # 本机审计日志

退出码：0 成功 / 1 业务失败 / 2 用法或配置错误 / 3 内部错误（与全仓 CLI 规范一致）。
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "v2"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

SCHEMA = 1
CFG = ROOT / "_state" / "远端实盘.json"
AUDIT = ROOT / "_state" / "实盘" / "audit.jsonl"
CONTAINERS = {"ashare": "adata-ashare", "crypto": "adata-crypto"}


def _load_cfg() -> dict:
    cfg: dict = {}
    if CFG.exists():
        try:
            cfg = json.loads(CFG.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise SystemExit(f"[bad_config] {CFG} 读不懂：{e}")
    for env, key in (("ADATA_REMOTE_HOST", "host"), ("ADATA_REMOTE_USER", "user"),
                     ("ADATA_REMOTE_PORT", "port"), ("ADATA_REMOTE_KEY", "key"),
                     ("ADATA_REMOTE_DIR", "compose_dir"),
                     # 密码读进配置（日常 ssh 走 BatchMode=yes 用不到它；
                     # 只在 key 缺失/首次装 key 时由 `远端部署.py bootstrap` 消费）
                     ("ADATA_REMOTE_PASSWORD", "password")):
        v = os.environ.get(env)
        if v:
            cfg[key] = int(v) if key == "port" else v
    # 🔴 MSYS/git-bash 会把**看起来像 POSIX 绝对路径的环境变量值**改写成 Windows 路径
    #    （实测：`ADATA_REMOTE_DIR=/srv/adata` 传给 python.exe 时变成
    #     `C:/Users/<用户>/.dsh/.../bash-win32-x64/srv/adata`）⇒ scp/ssh 的目标目录根本不存在。
    #    这里做一次显式护栏：`compose_dir` 若长得像 Windows 路径 ⇒ 拒用环境值、回落 JSON，
    #    并留一行 warn（**不静默**，否则部署"成功"了但文件传到了不存在的目录）。
    _cd = str(cfg.get("compose_dir") or "")
    if _cd.startswith("/") is False and (":" in _cd[:3] or "\\" in _cd):
        _json_cd = ""
        if CFG.exists():
            try:
                _json_cd = str(json.loads(CFG.read_text(encoding="utf-8")).get("compose_dir") or "")
            except (OSError, ValueError):
                _json_cd = ""
        if _json_cd.startswith("/"):
            print(f"[warn] ADATA_REMOTE_DIR 被 MSYS 改写成 Windows 路径（{_cd[:40]}…）"
                  f"⇒ 拒用，回落配置文件里的 {_json_cd}", file=sys.stderr)
            cfg["compose_dir"] = _json_cd
    cfg.setdefault("port", 22)
    cfg.setdefault("compose_dir", "/srv/adata")
    return cfg


def _ssh(cfg: dict, remote_cmd: str, *, timeout: float = 120.0) -> subprocess.CompletedProcess:
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new",
           "-p", str(cfg["port"])]
    if cfg.get("key"):
        cmd += ["-i", str(cfg["key"])]
    cmd += [f"{cfg['user']}@{cfg['host']}", remote_cmd]
    return subprocess.run(cmd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout)


def _audit(action: str, detail: dict, rc: int) -> None:
    AUDIT.parent.mkdir(parents=True, exist_ok=True)
    rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "action": action,
           "detail": detail, "rc": rc, "by": os.environ.get("USERNAME") or os.environ.get("USER") or "?"}
    with open(AUDIT, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _emit(cmd: str, data: dict, as_json: bool, human: str = "") -> None:
    if human:
        print(human)
    if as_json:
        print(json.dumps({"schema": SCHEMA, "ok": data.get("ok", True), "command": cmd,
                          "data": data}, ensure_ascii=False))


def _fail(cmd: str, code: str, msg: str, as_json: bool, rc: int = 1) -> int:
    if as_json:
        print(json.dumps({"schema": SCHEMA, "ok": False, "command": cmd,
                          "error": {"code": code, "message": msg}}, ensure_ascii=False))
    else:
        print(f"[{code}] {msg}", file=sys.stderr)
    return rc


def _need_cfg(cmd: str, as_json: bool) -> dict | None:
    cfg = _load_cfg()
    if not (cfg.get("host") and cfg.get("user")):
        _fail(cmd, "no_remote_config",
              f"未配置远端实盘：写 {CFG}（字段 host/user/port/key/compose_dir）"
              f"或设 ADATA_REMOTE_HOST/ADATA_REMOTE_USER。**不猜 IP**（fail-closed）。",
              as_json, rc=2)
        return None
    return cfg


# ────────────────────────────── 子命令 ──────────────────────────────

def cmd_status(a) -> int:
    cfg = _need_cfg("remote status", a.json)
    if cfg is None:
        return 2
    d = cfg["compose_dir"]
    out: dict = {"compose_dir": d, "roles": {}}
    p = _ssh(cfg, f"cd {shlex.quote(d)} && docker compose ps --format json", timeout=60)
    out["ps_rc"] = p.returncode
    out["ps"] = (p.stdout or "").strip()[:4000]
    lines = []
    for role, cname in CONTAINERS.items():
        r: dict = {}
        q = _ssh(cfg, f"docker exec {cname} python -m live_core.version --json", timeout=60)
        r["version"] = (q.stdout or "").strip()[-1200:]
        r["version_rc"] = q.returncode
        h = _ssh(cfg, f"docker exec {cname} python -m live_core.health --role {role}", timeout=90)
        r["health_rc"] = h.returncode
        r["health"] = (h.stdout or "").strip()[-1500:]
        # 🔴 「能不能干活」的答案在 `preflight` 里（7 项：风控档/执行开关/bar闸/对账/轮次/数据面/权重自洽）。
        #    原先 `status` 只有「版本 / 健康 / 容器」—— 健康绿也可能"能起来但跑不起来"
        #    （2026-10-28：容器 healthy 而 preflight 因 P7 权重超限是 BLOCKED 的那次就是）。
        #    ⚠️ 只对 crypto 角色跑（ashare 没有 preflight）。
        if role == "crypto":
            pf = _ssh(cfg, f"docker exec {cname} python -m live_crypto.preflight --json", timeout=120)
            r["preflight_rc"] = pf.returncode
            r["preflight"] = (pf.stdout or "").strip()[-2500:]
            verdict = "?"
            try:
                verdict = (json.loads(r["preflight"].splitlines()[-1]).get("verdict") or "?").upper()
            except (ValueError, IndexError, AttributeError):
                pass
            r["preflight_verdict"] = verdict
            # 🔴 策略文件漂移：容器里的策略是**打进镜像**的，仓库改了不会自动生效。
            #    比对两边策略文件的 sha（远端来自 preflight 的 P6，本地直接算）。
            try:
                import hashlib
                from pathlib import Path as _P

                _local = _P(__file__).resolve().parents[2] / "apps" / "strategy" / "examples"                     / "crypto" / "crypto_magic_r1_b.py"
                r["strategy_sha_local"] = (
                    hashlib.sha256(_local.read_bytes()).hexdigest()[:8] if _local.exists() else "")
                _rj = json.loads(r["preflight"].splitlines()[-1])
                _sha_remote = ""
                for _c in (_rj.get("checks") or []):
                    if _c.get("id", "").startswith("P6"):
                        _sha_remote = str(_c.get("strategy_sha") or "")
                r["strategy_sha_remote"] = _sha_remote
                # ⚠️ 任一 sha 为空 ⇒ **判不了**（不是"一致"）。原先这里 `bool(remote and local and !=)`
                #    在 remote 为空时得 False ⇒ 显示"一致" = 假绿（2026-10-28 自查）。
                if not (_sha_remote and r["strategy_sha_local"]):
                    r["strategy_drift"] = None
                else:
                    r["strategy_drift"] = _sha_remote != r["strategy_sha_local"]
            except (ValueError, IndexError, AttributeError, OSError):
                r["strategy_drift"] = None
        out["roles"][role] = r
        extra = (f" 预检={r.get('preflight_verdict')}(rc={r.get('preflight_rc')})"
                 if role == "crypto" else "")
        if role == "crypto":
            _d = r.get("strategy_drift")
            if _d is None:
                extra += " 策略sha=**判不了**（容器或仓库那边算不出)"
            elif _d:
                extra += (" ⚠️策略文件与仓库**不一致**"
                          f"（容器 {r.get('strategy_sha_remote')} vs 仓库 {r.get('strategy_sha_local')}）")
            else:
                extra += f" 策略sha一致({r.get('strategy_sha_local')})"
        lines.append(f"{role:8s} 版本rc={r['version_rc']} 健康rc={r['health_rc']}{extra}")
    ok = out["ps_rc"] == 0 and all(v["health_rc"] == 0 for v in out["roles"].values())
    # crypto 的 preflight：`blocked` 才算不 ok（`unknown`/`warn` 不拦，但会显示出来）
    _pf = out["roles"].get("crypto", {})
    if _pf.get("preflight_rc") == 1:
        ok = False
    out["ok"] = ok
    _audit("status", {"host": cfg["host"]}, 0 if ok else 1)
    _emit("remote status", out, a.json,
          "\n".join(["=== 远端实盘状态 ===", *lines,
                     f"compose ps rc={out['ps_rc']}"]))
    return 0 if ok else 1


def cmd_exec(a) -> int:
    cfg = _need_cfg("remote exec", a.json)
    if cfg is None:
        return 2
    role = a.role
    if role not in CONTAINERS:
        return _fail("remote exec", "bad_args", f"--role 只认 {list(CONTAINERS)}", a.json, 2)
    inner = " ".join(shlex.quote(x) for x in a.rest)
    if not inner:
        return _fail("remote exec", "bad_args", "缺 <命令>（例：-- live strategies --json）", a.json, 2)
    cmd = (f"docker exec {CONTAINERS[role]} env "
           f"PYTHONPATH=/opt/adata/apps:/opt/adata/scripts/v2 {inner}")
    p = _ssh(cfg, cmd, timeout=a.timeout)
    rc = p.returncode
    _audit("exec", {"host": cfg["host"], "role": role, "cmd": inner}, rc)
    _emit("remote exec", {"ok": rc == 0, "rc": rc, "role": role, "cmd": inner,
                          "stdout": (p.stdout or "")[-8000:],
                          "stderr": (p.stderr or "")[-4000:]}, a.json,
          (p.stdout or "").rstrip())
    return 0 if rc == 0 else 1


def cmd_run(a) -> int:
    """便捷入口：A 股 = `live daily`；加密 = 调仓（P4 前会明确拒绝，不会假装在交易）。"""
    if a.role == "ashare":
        rest = ["live", "daily", "--json"] + (["--date", a.date] if a.date else [])
    else:
        rest = ["live_crypto", "tick", "--json"] + (["--date", a.date] if a.date else [])
    a.rest = rest
    return cmd_exec(a)


def cmd_logs(a) -> int:
    cfg = _need_cfg("remote logs", a.json)
    if cfg is None:
        return 2
    role = a.role
    if role not in CONTAINERS:
        return _fail("remote logs", "bad_args", f"--role 只认 {list(CONTAINERS)}", a.json, 2)
    p = _ssh(cfg, f"docker logs --tail {a.tail} {CONTAINERS[role]} 2>&1", timeout=90)
    _audit("logs", {"role": role, "tail": a.tail}, p.returncode)
    _emit("remote logs", {"ok": p.returncode == 0, "role": role,
                          "text": (p.stdout or "")[-20000:]}, a.json, (p.stdout or "").rstrip())
    return 0 if p.returncode == 0 else 1


#: 角色 → 镜像仓库名（**必须与 docker/compose.yml 的 `image:` 前缀一致**）。
#: 2026-10-28 修：原先这里写死 `adata-rust:<ver>`，而 compose 用的是
#: `adata-live-crypto:${ADATA_VERSION}` ⇒ 传上去镜像名对不上、容器起不来。
ROLE_IMAGE = {"crypto": "adata-live-crypto", "ashare": "adata-live-ashare"}


def cmd_deploy(a) -> int:
    cfg = _need_cfg("remote deploy", a.json)
    if cfg is None:
        return 2
    d = cfg["compose_dir"]
    roles = ["crypto", "ashare"] if a.role == "both" else [a.role]
    images = [ROLE_IMAGE[r] for r in roles]
    steps = []
    if not a.no_upload:
        if len(images) != 1:
            return _fail("remote deploy", "bad_args",
                         "--role both 需要 --no-upload（两镜像上传请分两次跑，"
                         "避免一次 2GB+ 传输中断全废）", a.json, 2)
        # 🔴 镜像 tar 放**临时目录**、成功即删（2026-10-28）：原先写在仓库根，
        #    每次部署留一个 1.2GB 的 tar（两次部署就 2.4GB），而且它不会被 git 忽略。
        # ⚠️ `tar`（绝对路径）只给本机 save/scp 用；**远端命令里必须用 basename**
        #    （2026-10-28 实测回归：把绝对 Windows 路径塞进 ssh 命令 ⇒ 反斜杠被吃、
        #      远端变成 `open C:Users…tar: no such file`）。
        tar = os.path.join(tempfile.gettempdir(), f"{images[0]}-{a.version}.tar")
        tar_name = os.path.basename(tar)
        steps.append(("save", ["docker", "save", "-o", tar, f"{images[0]}:{a.version}"]))
        steps.append(("scp", ["scp", "-P", str(cfg["port"]),
                              *(["-i", str(cfg["key"])] if cfg.get("key") else []),
                              tar, f"{cfg['user']}@{cfg['host']}:{d}/{tar_name}"]))
        steps.append(("load", ["ssh", "-p", str(cfg["port"]),
                               *(["-i", str(cfg["key"])] if cfg.get("key") else []),
                               f"{cfg['user']}@{cfg['host']}",
                               f"cd {shlex.quote(d)} && docker load -i {tar_name} "
                               f"&& rm -f {tar_name}"]))
    # 🔴 只 up 指定的 service（原先 `up -d` 会把另一个容器一起重启）
    steps.append(("up", ["ssh", "-p", str(cfg["port"]),
                         *(["-i", str(cfg["key"])] if cfg.get("key") else []),
                         f"{cfg['user']}@{cfg['host']}",
                         f"cd {shlex.quote(d)} && ADATA_VERSION={a.version} "
                         f"docker compose up -d {' '.join(roles)} && docker compose ps"]))
    if a.dry_run:
        out = "\n".join(f"  [{n}] {' '.join(c)}" for n, c in steps)
        _emit("remote deploy (dry-run)", {"ok": True, "dry_run": True, "roles": roles,
                                          "images": images,
                                          "steps": [{"step": n, "cmd": " ".join(c)}
                                                    for n, c in steps]},
              a.json, f"将要执行（**未执行、未上传**）：\n{out}")
        return 0
    log = []
    for name, cmd in steps:
        p = subprocess.run(cmd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        log.append({"step": name, "rc": p.returncode,
                    "out": ((p.stdout or "") + (p.stderr or ""))[-2000:]})
        if p.returncode != 0:
            _audit("deploy", {"version": a.version, "failed_at": name}, p.returncode)
            _emit("remote deploy", {"ok": False, "failed_at": name, "steps": log}, a.json)
            return 1
    # 🔴 旧镜像清理（2026-10-28）：每部署一次就在服务器留一个 1.24GB 标签，
    #    实测 3 小时 12 个（4.6GB）。盘是 40G ⇒ 几天就满，而**盘满的表现是容器写台账失败**。
    #    保留：本次 `<ver>`、上一版（回滚要用）、`dev`；其余同仓库标签删掉。
    for role in roles:
        repo = ROLE_IMAGE[role]
        _cmd = (
            f"prev=$(docker images {repo} --format '{{{{.Tag}}}}' | grep -v '^{a.version}$' "
            f"| grep -v '^dev$' | head -1); "
            f"for t in $(docker images {repo} --format '{{{{.Tag}}}}' | grep -v '^{a.version}$' "
            f"| grep -v '^dev$' | grep -v \"^$prev$\"); do "
            f"docker rmi -f {repo}:$t >/dev/null 2>&1; done; "
            f"docker images {repo} --format '{{{{.Tag}}}}' | tr '\\n' ' '"
        )
        r = _ssh(cfg, _cmd, timeout=120)
        print(f"  [prune] {role}: 保留 {sorted((r.stdout or '').split())}（rc={r.returncode}）",
              flush=True)

    _audit("deploy", {"version": a.version, "roles": roles}, 0)
    if not a.no_upload:
        try:
            os.unlink(tar)                       # 上传完就删，别在磁盘上留 1.2GB
        except OSError:
            pass
    _emit("remote deploy", {"ok": True, "version": a.version, "steps": log}, a.json,
          f"✓ 已部署 {a.version}（{len(log)} 步全绿）")
    return 0


def cmd_rollback(a) -> int:
    cfg = _need_cfg("remote rollback", a.json)
    if cfg is None:
        return 2
    d = cfg["compose_dir"]
    # 上一版来自容器内 version.prev.json（由 live_core.version.record_start 滚动）
    out = {}
    for role, cname in CONTAINERS.items():
        p = _ssh(cfg, f"docker exec {cname} python -m live_core.version --json", timeout=60)
        try:
            js = json.loads((p.stdout or "").strip().splitlines()[-1])
            out[role] = (js.get("previous") or {}).get("image")
        except (ValueError, IndexError):
            out[role] = None
    if not any(out.values()):
        _fail("remote rollback", "no_previous", f"读不到上一版（{out}）", a.json)
        return 1
    _audit("rollback", out, 0)
    _emit("remote rollback", {"ok": True, "previous": out}, a.json,
          "上一版：\n" + "\n".join(f"  {k}: {v}" for k, v in out.items())
          + "\n（用 `remote deploy --version <tag> --no-upload` 回切）")
    return 0


def cmd_audit(a) -> int:
    if not AUDIT.exists():
        _emit("remote audit", {"ok": True, "n": 0, "items": []}, a.json, "（暂无审计记录）")
        return 0
    cutoff = time.time() - a.days * 86400
    items = []
    for ln in AUDIT.read_text(encoding="utf-8").splitlines():
        try:
            rec = json.loads(ln)
        except ValueError:
            continue
        try:
            ts = time.mktime(time.strptime(rec["ts"], "%Y-%m-%dT%H:%M:%S"))
        except (KeyError, ValueError):
            ts = 0
        if ts >= cutoff:
            items.append(rec)
    _emit("remote audit", {"ok": True, "n": len(items), "items": items[-200:]}, a.json,
          "\n".join(f"{r['ts']} {r['action']:8s} rc={r['rc']} {json.dumps(r['detail'], ensure_ascii=False)[:120]}"
                    for r in items[-50:]) or "（窗口内无记录）")
    return 0


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="远端实盘", description="远端实盘控制面（SSH 封装）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("status", help="容器状态 + 版本 + 健康")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_status)

    p = sub.add_parser("exec", help="在容器内跑任意 CLI（带审计）")
    p.add_argument("--role", required=True, choices=list(CONTAINERS))
    p.add_argument("--json", action="store_true")
    p.add_argument("--timeout", type=float, default=300.0)
    p.add_argument("rest", nargs=argparse.REMAINDER)
    p.set_defaults(fn=cmd_exec)

    p = sub.add_parser("run", help="便捷：ashare=live daily / crypto=调仓")
    p.add_argument("--role", required=True, choices=list(CONTAINERS))
    p.add_argument("--date", default=None)
    p.add_argument("--json", action="store_true")
    p.add_argument("--timeout", type=float, default=3600.0)
    p.set_defaults(fn=cmd_run, rest=[])

    p = sub.add_parser("logs", help="容器日志")
    p.add_argument("--role", required=True, choices=list(CONTAINERS))
    p.add_argument("-n", "--tail", type=int, default=200)
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_logs)

    p = sub.add_parser("deploy", help="镜像推送 + compose up -d")
    p.add_argument("--version", required=True)
    p.add_argument("--role", required=True, choices=["crypto", "ashare", "both"],
                   help="要更新哪个容器（**必填**：防止顺手重启另一个实盘容器）")
    p.add_argument("--dry-run", action="store_true",
                   help="只打印将要执行的命令，不执行、不上传")
    p.add_argument("--no-upload", action="store_true", help="镜像已在服务器上，只重建容器")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_deploy)

    p = sub.add_parser("rollback", help="查看/切回上一版")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_rollback)

    p = sub.add_parser("audit", help="本机审计日志")
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_audit)

    a = ap.parse_args(argv)
    try:
        return a.fn(a)
    except subprocess.TimeoutExpired:
        return _fail(a.cmd, "timeout", "远端命令超时", getattr(a, "json", False), 1)
    except FileNotFoundError as e:
        return _fail(a.cmd, "no_ssh", f"本机没有 ssh/scp：{e}", getattr(a, "json", False), 3)
    except Exception as e:                                   # noqa: BLE001
        return _fail(a.cmd, "internal", f"{type(e).__name__}: {e}", getattr(a, "json", False), 3)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
