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
    remote deploy --version V [--no-upload] [--dry-run] [--role crypto|ashare|both]
                                       # 镜像推送 + compose up -d + **首轮成功闸**
                                       # 首轮闸：容器换过 + 新 rc=0 + 新轮明细（≤--round-timeout），
                                       # 否则**自动回滚**到部署前 tag + 报红（DEF-20261101-06 §5③）
    remote deploy-strategy --file X.py [--apply] [--build] [--force] [--skip-parity]
                                       # 换策略一条命令（--build 连镜像一起更新）
                                       # 换策略一条命令（缺省只跑闸门=计划模式；--apply 才上传+切指针）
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


# ──────────────────── 部署后「首轮成功」闸（DEF-20261101-06 §5③）────────────────────
#
# 判据逻辑（纯函数）在 `apps/live_crypto/deploy.py::first_round_gate`；这里只负责**取证据**。
# 事故背景：2026-11-01 05:22 部署后容器 healthy、health 绿，**但 magic 每轮 0.2s rc=1**，
# 9 分钟一轮没跑成，而部署工具报"成功" ⇒ 部署的最后一道判据必须是**业务轮次**。

def _probe_script(cfg: dict) -> str:
    """远端只读探针：回 `state/rounds_n/rounds_md5/started/last_rc` 五行 `k=v`。

    🔴 `/state` 的**宿主目录从 docker inspect 读**，不写死 `compose_dir/state/crypto`
    （compose 用 `${ADATA_STATE_DIR:-…}`，服务器一改就漂；读错目录 ⇒ 判据永远"没有轮明细"）。
    """
    return f"""set -u
state=$(docker inspect -f '{{{{range .Mounts}}}}{{{{if eq .Destination "/state"}}}}{{{{.Source}}}}{{{{end}}}}{{{{end}}}}' adata-crypto 2>/dev/null || true)
[ -n "$state" ] || state={shlex.quote(cfg["compose_dir"])}/state/crypto
f="$state/magic_rounds.jsonl"
log="$state/scheduler.log"
n=-
m=-
if [ -f "$f" ]; then
  n=$(wc -l < "$f" 2>/dev/null || echo -)
  m=$(tail -n 1 "$f" 2>/dev/null | md5sum | cut -d' ' -f1)
  [ -n "$m" ] || m=-
fi
s=$(docker inspect -f '{{{{.State.StartedAt}}}}' adata-crypto 2>/dev/null || echo -)
rc=$(grep -h '\\[crypto\\.' "$log" 2>/dev/null | grep ' rc=' | tail -n 1 || true)
echo "state=$state"
echo "rounds_n=$n"
echo "rounds_md5=$m"
echo "started=$s"
echo "last_rc=$rc"
"""


def _probe_rounds(cfg: dict, dep) -> dict:
    """跑一次探针 → `dep.parse_round_probe()` 口径的证据 dict（只读，不动任何状态）。"""
    p = _ssh(cfg, _probe_script(cfg), timeout=90)
    return dep.parse_round_probe((p.stdout or ""))


def _up_cmd(cfg: dict, roles: list[str], version: str) -> list[str]:
    """`docker compose up -d <roles>` 的 ssh 命令（部署与回滚**共用同一条**，防两处口径漂）。"""
    return ["ssh", "-p", str(cfg["port"]),
            *(["-i", str(cfg["key"])] if cfg.get("key") else []),
            f"{cfg['user']}@{cfg['host']}",
            f"cd {shlex.quote(cfg['compose_dir'])} && ADATA_VERSION={version} "
            f"docker compose up -d {' '.join(roles)} && docker compose ps"]


def _round_gate(cfg: dict, dep, *, baseline: dict | None = None, timeout_s: float,
                expect_restart: bool = True, require_rows: bool = True,
                poll_s: float = 15.0) -> dict:
    """轮询直到「首轮成功」/ 超时。返回 `first_round_gate` 的结果 + 耗时。

    🔴 `baseline` **必须取在 `docker compose up` 之前**（2026-11-01 首版实测踩到）：
       若在 up 之后再取基线，`State.StartedAt` 两边天然相同 ⇒ `restarted` 恒 False
       ⇒ 判据**永远判不绿**，等满 timeout 就自动回滚（比没闸更糟：健康部署被回滚）。
       ⇒ 缺省 `None` 时才现取（只适合"只关心 rc、不关心换没换"的调用方）。
    """
    base = baseline if baseline is not None else _probe_rounds(cfg, dep)
    t0 = time.time()
    ev: dict = {}
    while True:
        cur = _probe_rounds(cfg, dep)
        ev = dep.first_round_gate(base, cur, timeout_s=timeout_s,
                                  elapsed_s=time.time() - t0,
                                  expect_restart=expect_restart,
                                  require_rows=require_rows)
        print(f"  [round-gate] {ev['state']}：{ev['detail']}", flush=True)
        if ev["state"] != "wait":
            return {**ev, "elapsed_s": round(time.time() - t0, 1)}
        time.sleep(poll_s)


def _prev_crypto_tag(cfg: dict) -> str:
    """当前 crypto 容器跑的镜像 tag（**回滚目标**）。取不到 ⇒ 空串（那就不自动回滚）。"""
    p = _ssh(cfg, "docker inspect -f '{{.Config.Image}}' adata-crypto 2>/dev/null || true",
             timeout=60)
    img = (p.stdout or "").strip()
    return img.rsplit(":", 1)[1] if ":" in img else ""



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
    # 🔴 缺口账本副本（2026-11-04，DEF-20261103-22 §10）：把正本
    #    `_state\缺口账本\实盘对账.json` 导出成扁平副本并推到 `<state>/accepted_gaps.json`。
    #    为什么必须在 **up 之前**：C3/P4/H5 三个判据都读这个副本；副本落后于正本 ⇒
    #    已登记的缺口在容器里"不算数" ⇒ P4 BLOCKED / 容器 unhealthy，而**没人能看出来**
    #    （正是"缺了自动化 ⇒ 静默腐烂"那条）。只在 crypto 角色下做（crypto 才有对账账本）。
    if "crypto" in roles and not getattr(a, "no_gaps", False):
        gaps_out = os.path.join(tempfile.gettempdir(), "accepted_gaps.json")
        steps.append(("gaps-export",
                      [sys.executable, str(ROOT / "scripts" / "v2" / "质检" / "缺口账本导出.py"),
                       "--out", gaps_out]))
        steps.append(("gaps-put",
                      ["scp", "-P", str(cfg["port"]),
                       *(["-i", str(cfg["key"])] if cfg.get("key") else []),
                       gaps_out, f"{cfg['user']}@{cfg['host']}:{d}/state/crypto/accepted_gaps.json"]))
    # 🔴 只 up 指定的 service（原先 `up -d` 会把另一个容器一起重启）
    # 🔴 回滚目标与**轮次基线**都必须在 up **之前**读：
    #    · 回滚目标：up 之后读到的就是新镜像，回滚目标就丢了；
    #    · 轮次基线：`State.StartedAt` 只有在**部署前**取才有对比意义
    #      （2026-11-01 实测：基线取在 up 之后 ⇒ `restarted` 恒 False ⇒ 健康的部署被判失败并自动回滚）。
    dep = _live(["deploy"]) if "crypto" in roles else None
    prev_tag = _prev_crypto_tag(cfg) if ("crypto" in roles and not a.dry_run) else ""
    pre_probe = (_probe_rounds(cfg, dep)
                 if (dep is not None and not a.dry_run) else None)
    steps.append(("up", _up_cmd(cfg, roles, a.version)))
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

    # ── 部署后「首轮成功」闸（DEF-20261101-06 §5③）：容器起来 ≠ 业务跑得动 ──
    #    2026-11-01 05:22 那次就是：healthy + health rc=0，但 magic 每轮 0.2s rc=1，9 分钟全停。
    gate: dict | None = None
    rollback: dict | None = None
    if a.no_round_gate:
        gate = {"state": "skipped", "detail": "按 --no-round-gate 显式跳过（**未验证业务轮次**）"}
        print("  [round-gate] skipped（--no-round-gate）", flush=True)
    elif "crypto" not in roles:
        gate = {"state": "n/a", "detail": "只在 crypto 角色上判业务轮次"}
    else:
        print(f"  [round-gate] 等首轮成功（≤{a.round_timeout:.0f}s）：容器换过 + 新 rc=0 + 新轮明细",
              flush=True)
        print(f"  [round-gate] 基线（部署前）：started={pre_probe.get('started')} "
              f"轮明细={pre_probe.get('rounds_n')} 末行md5={str(pre_probe.get('rounds_md5'))[:8]}",
              flush=True)
        gate = _round_gate(cfg, dep, baseline=pre_probe, timeout_s=a.round_timeout)
        if gate["state"] == "unknown":
            # 基线不可用 ⇒ 判不了（不许据此回滚，但必须报红，不许当成功）
            _audit("deploy", {"version": a.version, "roles": roles,
                              "round_gate": "unknown", "reasons": gate.get("reasons")}, 1)
            _emit("remote deploy", {"ok": False, "version": a.version, "steps": log,
                                    "round_gate": gate}, a.json,
                  f"✗ 部署**未验证**：{gate.get('detail')}"
                  f"（镜像已切到 {a.version}，**未自动回滚**）")
            return 1
        if gate["state"] == "fail":
            # 自动回滚的**前提**（少一条就不自动回滚，只报红）：
            #   · 没显式 --no-auto-rollback；
            #   · 不是 `--no-upload`（那是"镜像已在服务器上、只重建容器"，典型用于**回滚**；
            #     此时 prev_tag 往往正是"坏的那版"，自动回滚会把它放回来 ⇒ 反而更糟）；
            #   · 读到了 prev_tag，且它与本次版本不同（相同就没什么可回滚的）。
            if a.no_auto_rollback:
                print("  [round-gate] 失败但不自动回滚（--no-auto-rollback）", flush=True)
            elif a.no_upload:
                print("  [round-gate] 失败但不自动回滚（--no-upload：本次可能就是回滚操作）",
                      flush=True)
            elif not prev_tag or prev_tag == a.version:
                print(f"  [round-gate] 失败但无可回滚目标（prev_tag={prev_tag!r}）", flush=True)
            else:
                print(f"  [round-gate] ⇒ 自动回滚到 {prev_tag}", flush=True)
                # 回滚前也先取基线（同样：StartedAt 要在 up 之前量）
                pre_rb = _probe_rounds(cfg, dep)
                rp = subprocess.run(_up_cmd(cfg, ["crypto"], prev_tag),
                                    capture_output=True, text=True,
                                    encoding="utf-8", errors="replace")
                # 回滚后**再看一眼活没活**（只看 rc=0，不要求新轮明细 —— 回滚不该再等一根 5m bar）
                back = _round_gate(cfg, dep, baseline=pre_rb,
                                   timeout_s=min(180.0, a.round_timeout),
                                   require_rows=False, poll_s=10.0)
                rollback = {"to": prev_tag, "rc": rp.returncode,
                            "out": ((rp.stdout or "") + (rp.stderr or ""))[-800:],
                            "alive": back.get("state"),
                            "detail": back.get("detail"),
                            "last_rc": back.get("last_rc")}
            _audit("deploy", {"version": a.version, "roles": roles,
                              "round_gate": "fail", "reasons": gate.get("reasons"),
                              "rollback": rollback}, 1)
            if not a.no_upload:
                try:
                    os.unlink(tar)
                except OSError:
                    pass
            rb_txt = ("｜已自动回滚到 " + str(rollback.get("to"))
                      + f"（存活判据 {rollback.get('alive')}）") if rollback else \
                     ("｜**未自动回滚**（见上）")
            _emit("remote deploy", {"ok": False, "version": a.version, "steps": log,
                                    "round_gate": gate, "rollback": rollback}, a.json,
                  f"✗ 部署**未成功**：首轮没跑通（{gate.get('detail')}）{rb_txt}")
            return 1

    # 🔴 旧镜像清理（2026-10-28）：每部署一次就在服务器留一个 1.24GB 标签，
    #    实测 3 小时 12 个（4.6GB）。盘是 40G ⇒ 几天就满，而**盘满的表现是容器写台账失败**。
    #    保留：本次 `<ver>`、上一版（回滚要用）、`dev`；其余同仓库标签删掉。
    #    ⚠️ 必须在「首轮成功」之后跑（否则回滚目标可能已被删掉）。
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

    _audit("deploy", {"version": a.version, "roles": roles,
                      "round_gate": (gate or {}).get("state")}, 0)
    if not a.no_upload:
        try:
            os.unlink(tar)                       # 上传完就删，别在磁盘上留 1.2GB
        except OSError:
            pass
    _emit("remote deploy", {"ok": True, "version": a.version, "steps": log,
                            "round_gate": gate}, a.json,
          f"✓ 已部署 {a.version}（{len(log)} 步全绿）"
          + (f"｜首轮成功：{gate.get('last_rc')}" if (gate or {}).get("state") == "ok"
             else f"｜轮次闸 {gate.get('state') if gate else '?'}"))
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


def _live(path_parts: list[str]):
    """把仓库 `apps/` 放进 sys.path 再导入 `live_crypto.*`（本脚本只做控制面，不复制口径）。"""
    apps = str(ROOT / "apps")
    if apps not in sys.path:
        sys.path.insert(0, apps)
    import importlib
    return importlib.import_module(".".join(["live_crypto", *path_parts]))


def cmd_deploy_strategy(a) -> int:
    """**一条命令换策略**：本地闸门 G1~G4 → 上传 → 写活跃指针 → 容器内验证（不过就回滚指针）。

    🔴 默认是**计划模式**（只跑本地闸门并打印将要做的事）；真动手必须显式 `--apply`。
    理由：这是"改生产形态"的动作（策略外置 + 指针），先看清楚再按一次回车。
    """
    cmd = "remote deploy-strategy"
    dep = _live(["deploy"])
    bc = _live(["bars_cache"])
    strat = Path(a.file).resolve()
    if not strat.is_file():
        return _fail(cmd, "bad_args", f"策略文件不存在：{strat}", a.json, 2)

    # ── 本地闸门（不需要服务器）──
    g1 = dep.gate_contract(strat)
    spec = (g1.get("spec") or {}) if g1.get("ok") else {}
    need = (g1.get("need") or {}) if g1.get("ok") else {}
    bars_df, why = (None, "未取研究侧数据")
    if g1.get("ok") and not a.skip_parity:
        n_bars = int(a.long_bars or max(int(bc.KEEP_DAYS) *
                                        int(bc.bars_per_day(int(need["bar_ms"]))) * 3, 600))
        bars_df, why = dep.load_research_bars(spec.get("symbols") or [], spec.get("interval"),
                                              n_bars)
    plan = dep.build_plan(strat, force=bool(a.force), skip_parity=bool(a.skip_parity),
                          bars_df=bars_df, long_bars=a.long_bars,
                          report_root=Path(a.report_root) if a.report_root else None)
    plan["research_bars"] = why
    plan["strategy_file"] = str(strat)
    human = dep.render(plan, target=("container" if a.apply else ""))
    if bars_df is not None:
        human += f"\n  研究侧数据：{why}"

    if not plan["allowed"]:
        _emit(cmd, {"ok": False, "plan": _jsonable(plan)}, a.json, human)
        return 1
    if not a.apply:                                     # 计划模式：到此为止
        _emit(cmd, {"ok": True, "apply": False, "plan": _jsonable(plan)}, a.json,
              human + "\n  ⇒ 计划模式（未动服务器）。确认无误后加 `--apply` 执行。")
        return 0

    # ── 真动手：上传 → 指针 → 验证 ──
    cfg = _need_cfg(cmd, a.json)
    if cfg is None:
        return 2
    name = str(spec.get("name") or strat.stem)
    remote_state = f"{cfg['compose_dir']}/state/crypto"
    remote_dir = f"{remote_state}/strategies"
    remote_py = f"{remote_dir}/{name}.py"
    ctr_py = f"/state/strategies/{name}.py"
    steps: list[dict] = []

    def run_put(local: Path, rdir: str) -> dict:
        p = subprocess.run([sys.executable, str(ROOT / "scripts" / "v2" / "远端部署.py"),
                            "put", str(local), "--remote-dir", rdir,
                            *(["--json"] if a.json else [])],
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           env={**os.environ, "MSYS_NO_PATHCONV": "1"})
        return {"rc": p.returncode, "out": ((p.stdout or "") + (p.stderr or ""))[-1200:]}

    # ── （可选）先把**镜像**更新上去：`--build` 让"一条命令"真的只有一条 ──
    # 老板 2026-10-28 口令：「做成可以一键执行的命令，就是方便你来做」⇒ 部署不再让老板手工敲。
    # 顺序：本机构建 → **本机冒烟**（不传 1.2GB 才发现镜像坏了）→ 推上去 → 等健康。
    if a.build:
        ver = (os.environ.get("ADATA_VERSION") or "").strip()
        if not ver:
            sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=str(ROOT),
                                 capture_output=True, text=True, encoding="utf-8",
                                 errors="replace").stdout.strip() or "nogit"
            # 🔴 工作树脏就打 `-dirty`：否则"镜像里是哪份代码"无从追溯
            #    （2026-10-28 实测：修了 magic.py 但没提交就重建 ⇒ 两次构建同 tag，看着像没变）
            _st = subprocess.run(["git", "status", "--porcelain"], cwd=str(ROOT),
                                 capture_output=True, text=True, encoding="utf-8",
                                 errors="replace").stdout.strip()
            ver = f"{sha}{'-dirty' if _st else ''}-{time.strftime('%m%d')}"
        img = f"{ROLE_IMAGE['crypto']}:{ver}"
        steps.append({"step": "build", **_srun(subprocess.run(
            ["docker", "build", "-f", "docker/Dockerfile.crypto", "-t", img, "."],
            cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace"))})
        if steps[-1]["rc"] != 0:
            _emit(cmd, {"ok": False, "steps": steps}, a.json, human + "\n✗ 镜像构建失败（未上传）")
            return 1
        smoke = subprocess.run(
            # 🔴 `--entrypoint python`：镜像的 ENTRYPOINT 是调度器，不覆盖就会把我们的 argv
            #    喂给调度器（实测报 `unrecognized arguments: python -m live_crypto.active`）
            ["docker", "run", "--rm", "--entrypoint", "python",
             "-e", "ADATA_ROOT=/opt/adata",
             "-e", "ADATA_STATE_DIR=/tmp/smoke", "-e",
             "ADATA_CRYPTO_STRATEGY_FILE=apps/strategy/examples/crypto/crypto_magic_r1_b.py",
             img, "-m", "live_crypto.active", "engine", "--json"],
            cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace")
        steps.append({"step": "smoke", **_srun(smoke)})
        if smoke.returncode != 0:
            _emit(cmd, {"ok": False, "steps": steps}, a.json,
                  human + "\n✗ 新镜像本机冒烟失败（`active engine` 跑不通）⇒ 未上传，线上无变化")
            return 1
        dp = subprocess.run([sys.executable, str(ROOT / "scripts" / "v2" / "远端实盘.py"),
                             "deploy", "--version", ver, "--role", "crypto",
                             *(["--json"] if a.json else [])],
                            capture_output=True, text=True, encoding="utf-8", errors="replace")
        steps.append({"step": "deploy", **_srun(dp)})
        if dp.returncode != 0:
            # 🔴 这里失败**最常见的原因**已经不是"镜像推不上去"，而是「首轮成功闸」没过
            #    （DEF-20261101-06：容器起来了但 magic 每轮 rc=1，9 分钟全停）。
            #    子进程的输出被捕获 ⇒ 把闸门那几行原样打出来，别只给一句"失败"。
            _gate_lines = [ln for ln in ((dp.stdout or "") + (dp.stderr or "")).splitlines()
                           if "round-gate" in ln or "首轮" in ln or "回滚" in ln]
            _emit(cmd, {"ok": False, "steps": steps}, a.json,
                  human + f"\n✗ 镜像部署失败（{ver}）。"
                          f"{'⤷ ' + ' ⤷ '.join(_gate_lines[-4:]) if _gate_lines else ''}"
                          f"\n  回滚：`remote deploy --version <上一版> --role crypto --no-upload`")
            return 1
        hb = _ssh(cfg, f"timeout 120 docker exec {CONTAINERS['crypto']} "
                       f"python -m live_core.health --role crypto", timeout=150)
        steps.append({"step": "health", **_srun(hb)})
        if hb.returncode != 0:
            _emit(cmd, {"ok": False, "steps": steps}, a.json,
                  human + f"\n✗ 新镜像起来了但健康检查不过（{ver}）⇒ 请回滚镜像")
            return 1

    prev_pointer: str | None = None
    r0 = _ssh(cfg, f"cat {remote_state}/active_strategy.json 2>/dev/null || true", timeout=60)
    if (r0.stdout or "").strip():
        prev_pointer = r0.stdout

    steps.append({"step": "mkdir", **_srun(_ssh(cfg, f"mkdir -p {remote_dir} && echo OK", timeout=60))})
    if steps[-1]["rc"] != 0:
        _emit(cmd, {"ok": False, "steps": steps, "detail": steps[-1].get("out")},
              a.json, human + "\n✗ 远端建目录失败：" + (steps[-1].get("out") or "")[-300:])
        return 1
    steps.append({"step": "upload", **run_put(strat, remote_dir)})
    if steps[-1]["rc"] != 0:
        _emit(cmd, {"ok": False, "steps": steps, "detail": steps[-1].get("out")},
              a.json, human + "\n✗ 上传失败：" + (steps[-1].get("out") or "")[-300:])
        return 1
    local_sha = dep.sha256_of(strat)
    rr = _ssh(cfg, f"sha256sum {remote_py} | cut -d' ' -f1", timeout=60)
    remote_sha = (rr.stdout or "").strip()
    steps.append({"step": "sha", "rc": 0 if remote_sha == local_sha else 1,
                  "local": local_sha[:16], "remote": remote_sha[:16]})
    if remote_sha != local_sha:
        _emit(cmd, {"ok": False, "steps": steps}, a.json, human + "\n✗ 远端 sha 与本地不符（传坏了）")
        return 1

    act = _live(["active"])
    doc = {"name": name, "path": ctr_py, "sha256": local_sha,
           "sha8": local_sha[:8], "interval": spec.get("interval"), "mode": spec.get("mode"),
           "by": f"远端实盘.py deploy-strategy @ {os.environ.get('USERNAME') or '?'}",
           "source_file": str(strat),
           "gates": {g["id"]: {k: v for k, v in g.items() if k not in ("spec", "raw")}
                     for g in plan["gates"]},
           "waiver": next((g.get("waiver") for g in plan["gates"] if g.get("waiver")), None)}
    # 🔴 指针**必须按 `active.write_pointer` 的契约生成**（schema/deployed_at 是必填）——
    #    2026-10-28 实测：手拼 doc 漏了这两个字段 ⇒ 引擎侧 `load_pointer` 直接抛 ⇒ 部署判失败。
    #    这里先写进本地临时 state 目录（同一个校验器），再上传那份文件，保证"写的"和"读的"同一套规则。
    tmp_state = Path(tempfile.gettempdir()) / f"deploy_pointer_{name}"
    tmp_state.mkdir(parents=True, exist_ok=True)
    try:
        act.write_pointer(doc, state_dir=tmp_state)
        loaded = act.load_pointer(tmp_state)            # 自检：写完能读回、字段齐
        assert loaded and str(loaded.get("sha256")) == local_sha, "指针自检失败"
    except Exception as e:                                  # noqa: BLE001
        _emit(cmd, {"ok": False, "steps": steps,
                    "error": f"{type(e).__name__}: {e}"}, a.json,
              human + f"\n✗ 指针文档不合契约（未上传）：{type(e).__name__}: {e}")
        return 1
    tmp_pointer = tmp_state / act.POINTER_NAME
    # 🔴 先传到**中间名**再 mv：同名上传后 `mv a a` 在 Linux 上是
    #    `mv: '…' and '…' are the same file` rc=1（2026-10-28 实测：部署卡在最后一步，
    #    而文件其实已经传上去了 —— 报错还长得像"没传"）
    up_name = act.POINTER_NAME + ".new"
    tmp_up = tmp_state / up_name
    tmp_up.write_bytes(tmp_pointer.read_bytes())
    steps.append({"step": "pointer.put", **run_put(tmp_up, remote_state)})
    if steps[-1]["rc"] == 0:      # 原子替换（写 .new 再 mv，别让引擎读到半个文件）
        steps.append({"step": "pointer.mv",
                      **_srun(_ssh(cfg, f"mv -f {remote_state}/{up_name} "
                                        f"{remote_state}/active_strategy.json", timeout=60))})
    if steps[-1]["rc"] != 0:
        _emit(cmd, {"ok": False, "steps": steps, "detail": steps[-1].get("out")},
              a.json, human + "\n✗ 写活跃指针失败：" + (steps[-1].get("out") or "")[-400:])
        return 1

    # 容器内验：**引擎视角**解析 + 预检 TRADABLE
    #   🔴 必须验 `active engine`（= intraday.load_spec(None) 的真实结果），不能只验 `active show`
    #   （指针状态）。2026-10-28 验收 D2 就是只验了 show：指针生效、但引擎那条路把 env 当显式参数 ⇒
    #   报"已切换"而引擎仍跑 .env 那支。engine 视角带 name/source/sha8，能一眼看穿。
    ver = _ssh(cfg, f"docker exec {CONTAINERS['crypto']} python -m live_crypto.active engine --json",
               timeout=90)
    steps.append({"step": "verify.engine", **_srun(ver)})
    pf = _ssh(cfg, f"docker exec {CONTAINERS['crypto']} python -m live_crypto.preflight --json",
              timeout=180)
    steps.append({"step": "verify.preflight", **_srun(pf)})
    verdict = ""
    try:
        verdict = str(json.loads((pf.stdout or "").strip().splitlines()[-1]).get("verdict") or "")
    except (ValueError, IndexError):
        verdict = ""
    eng: dict = {}
    try:
        eng = json.loads((ver.stdout or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        eng = {}
    eng_ok = (ver.returncode == 0 and eng.get("ok") is True
              and str(eng.get("name")) == name and str(eng.get("sha8")) == local_sha[:8]
              and str(eng.get("source")) == "pointer")
    ok = bool(eng_ok and verdict.upper() == "TRADABLE")

    if not ok:                                            # 回滚指针
        if prev_pointer:
            back = Path(tempfile.gettempdir()) / f"active_strategy_rollback_{name}.json"
            back.write_text(prev_pointer, encoding="utf-8")
            run_put(back, remote_state)
            _ssh(cfg, f"mv -f {remote_state}/active_strategy_rollback_{name}.json "
                      f"{remote_state}/active_strategy.json", timeout=60)
            steps.append({"step": "rollback", "rc": 0, "detail": "已恢复上一份指针"})
        else:
            _ssh(cfg, f"rm -f {remote_state}/active_strategy.json", timeout=60)
            steps.append({"step": "rollback", "rc": 0,
                          "detail": "原本无指针 ⇒ 已删除（引擎回落 env / 内置缺省）"})
        if ver.returncode != 0:
            why_not = (f"容器里 `live_crypto.active engine` 跑不通（rc={ver.returncode}）："
                       f"{((ver.stdout or '') + (ver.stderr or '')).strip()[-300:] or '无输出'}"
                       f"｜若报 ModuleNotFound ⇒ 镜像还没带指针支持（需 `--build` 一次）")
        elif not eng_ok:
            why_not = (f"引擎实际解析 {eng.get('name')}（来源 {eng.get('source')}，sha8 "
                       f"{eng.get('sha8')}）≠ 指针 {name}（{local_sha[:8]}）"
                       f" ⇒ 指针没生效（多半是 env 抢了，见验收 D2）")
        else:
            why_not = f"预检结论 {verdict or '?'}（非 TRADABLE）"
        _audit("deploy_strategy", {"name": name, "sha8": local_sha[:8], "ok": False,
                                   "why": why_not}, 1)
        _emit(cmd, {"ok": False, "steps": steps, "verdict": verdict, "engine": eng}, a.json,
              human + f"\n✗ 部署未通过：{why_not}\n  已回滚指针。")
        return 1

    _audit("deploy_strategy", {"name": name, "sha8": local_sha[:8], "ok": True,
                               "interval": spec.get("interval")}, 0)
    _emit(cmd, {"ok": True, "apply": True, "name": name, "sha8": local_sha[:8],
                "interval": spec.get("interval"), "verdict": verdict, "plan": _jsonable(plan),
                "steps": steps}, a.json,
          human + f"\n✓ 已切换到 {name}（sha {local_sha[:8]}｜{spec.get('interval')}）"
                  f"｜预检 {verdict}｜容器每轮自动重读策略（**不用重启**）")
    return 0


def _srun(p: subprocess.CompletedProcess) -> dict:
    return {"rc": p.returncode, "out": ((p.stdout or "") + (p.stderr or ""))[-800:]}


def _jsonable(o):
    """把 plan 里的 DataFrame / Path / 异常等降级成可 JSON 的形态。"""
    import dataclasses
    if isinstance(o, dict):
        return {str(k): _jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_jsonable(v) for v in o]
    if isinstance(o, (str, int, float, bool)) or o is None:
        return o
    if dataclasses.is_dataclass(o):
        return _jsonable(dataclasses.asdict(o))
    return str(o)[:300]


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

    p = sub.add_parser("deploy", help="镜像推送 + compose up -d + **首轮成功闸**")
    p.add_argument("--version", required=True)
    p.add_argument("--role", required=True, choices=["crypto", "ashare", "both"],
                   help="要更新哪个容器（**必填**：防止顺手重启另一个实盘容器）")
    p.add_argument("--dry-run", action="store_true",
                   help="只打印将要执行的命令，不执行、不上传")
    p.add_argument("--no-upload", action="store_true", help="镜像已在服务器上，只重建容器")
    p.add_argument("--round-timeout", type=float,
                   default=480.0,
                   help="等「首轮成功」的上限秒数（缺省 480 = 一个 5m bar + 调度余量）；"
                        "超时 ⇒ 报红，能自动回滚就自动回滚")
    p.add_argument("--no-round-gate", action="store_true",
                   help="跳过「首轮成功」闸（**显式**跳过，会写进审计与输出；不建议）")
    p.add_argument("--no-auto-rollback", action="store_true",
                   help="首轮失败时只报红、不自动回滚（默认会回滚到部署前的 tag）")
    p.add_argument("--no-gaps", action="store_true",
                   help="**不同步缺口账本副本**（默认会把正本导出并推到 "
                        "<state>/accepted_gaps.json；跳过后 C3/P4/H5 可能按\"未登记\"判红）")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_deploy)

    p = sub.add_parser("rollback", help="查看/切回上一版")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_rollback)

    p = sub.add_parser("deploy-strategy",
                       help="一条命令换策略：本地闸门 → 上传 → 活跃指针 → 容器内验证")
    p.add_argument("--file", required=True, help="策略文件（本地路径）")
    p.add_argument("--apply", action="store_true",
                   help="真动手（缺省只跑闸门并打印计划）")
    p.add_argument("--build", action="store_true",
                   help="顺带更新镜像（本机构建 → 本机冒烟 → 推送 → 等健康），"
                        "让『改完代码再上线』也只有一条命令")
    p.add_argument("--force", action="store_true",
                   help="越过准入门 G2（写 waiver 留痕；不越过 G1/G3/G4）")
    p.add_argument("--skip-parity", action="store_true",
                   help="显式跳过 G4 窗口对拍（结果记 skipped，不伪装成 ok）")
    p.add_argument("--long-bars", type=int, default=None, help="G4 长窗口根数（缺省自动）")
    p.add_argument("--report-root", default=None, help="回测报告根（缺省 报告\回测）")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_deploy_strategy)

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
