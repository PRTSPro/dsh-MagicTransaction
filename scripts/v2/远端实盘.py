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
                                       # 🔴 窗口缺省**按活跃策略周期 + 落库余量推导**（15m ⇒ 1200s，
                                       #    绝不低于旧下限 480s）；显式 `--round-timeout` 仍可覆盖
                                       #    （REQ-20261112-07：写死 480s 装不下一个 15m 周期 ⇒ 必假失败）
    remote deploy-strategy --file X.py [--apply] [--build] [--force] [--skip-parity]
                                       # 换策略一条命令（--build 连镜像一起更新）
                                       # 换策略一条命令（缺省只跑闸门=计划模式；--apply 才上传+切指针）
                                       # 🔴 `--build` 缺省从 **git 提交**导出纯净树构建（工作树未提交
                                       #    内容不进镜像，tag 无 -dirty，构建后逐字节对拍）；
                                       #    `--build-commit <ref>` 换提交、`--build-allow-dirty` 回旧行为
    remote selftest                    # 构建上下文纯净度离线自证（不需 docker；DEF-20261109-04）
    remote rollback                    # 切回上一版（读 version.prev.json）
    remote audit [--days N]            # 本机审计日志

退出码：0 成功 / 1 业务失败 / 2 用法或配置错误 / 3 内部错误（与全仓 CLI 规范一致）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "v2"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

SCHEMA = 1
CFG = ROOT / "_state" / "远端实盘.json"
AUDIT = ROOT / "_state" / "实盘" / "audit.jsonl"
CONTAINERS = {"ashare": "adata-ashare", "crypto": "adata-crypto"}


def judge_drift(deployed_sha: str, repo_sha: str) -> bool | None:
    """部署件 vs 仓内件：`True`=不一致 / `False`=一致 / `None`=**判不了**（任一为空）。

    🔴 `None` 绝不是"一致"（2026-10-28 假绿教训：远端 sha 取不到时旧写法 `bool(a and b and a!=b)`
    得 `False` ⇒ 显示"一致"）。三态才能表达"没读到"。
    """
    a, b = str(deployed_sha or "").strip().lower(), str(repo_sha or "").strip().lower()
    if not a or not b:
        return None
    return a != b


def local_strategy_sha8(name: str) -> str:
    """**仓内同名策略文件**的 sha8；解析口径 = `strategy.layout.find`（与 monitor / 部署同源）。

    解析不到（名字空 / 0 个 / 多个 / 读不了）⇒ 空串（判不了），**不回落到写死路径**。
    2026-12-01 前 `cmd_status` 这里写死 `crypto_magic_r1_b.py`，而在产是 `r5e`
    ⇒ 判的是一支根本没在跑的策略（DEF-20261113-18 判据侧）。
    """
    if not name:
        return ""
    try:
        import hashlib                                      # noqa: PLC0415

        apps = ROOT / "apps"
        if str(apps) not in sys.path:
            sys.path.insert(0, str(apps))
        from strategy.layout import find as _find            # noqa: PLC0415

        p = _find(str(name), domain="crypto", root=apps / "strategy" / "examples")
        return hashlib.sha256(Path(p).read_bytes()).hexdigest()[:8]
    except Exception:                                        # noqa: BLE001
        return ""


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
            # 🔴 策略文件漂移（DEF-20261113-18 判据侧，2026-12-01）：
            #    `deployed_sha` = preflight P6 在**容器内**算的 sha8（P6 走 active 指针解析）；
            #    `repo_sha`     = 仓内**同名**文件的 sha8（`strategy.layout.find`，不再写死 r1_b）。
            #    ⚠️ 旧实现写死 `crypto_magic_r1_b.py`，而在产是 `r5e` ⇒ 判的是另一支策略。
            try:
                _rj = json.loads(r["preflight"].splitlines()[-1])
                _strat, _sha_remote = "", ""
                for _c in (_rj.get("checks") or []):
                    if str(_c.get("id", "")).startswith("P6"):
                        _strat = str(_c.get("strategy") or "")
                        _sha_remote = str(_c.get("strategy_sha") or "")
                r["strategy_name"] = _strat
                r["deployed_sha"] = _sha_remote
                r["repo_sha"] = local_strategy_sha8(_strat)
                r["drift"] = judge_drift(r["deployed_sha"], r["repo_sha"])
                # 兼容旧键（外部若有读取方）
                r["strategy_sha_remote"] = r["deployed_sha"]
                r["strategy_sha_local"] = r["repo_sha"]
                r["strategy_drift"] = r["drift"]
            except (ValueError, IndexError, AttributeError, OSError):
                r["strategy_name"] = ""
                r["deployed_sha"] = ""
                r["repo_sha"] = ""
                r["drift"] = None
        out["roles"][role] = r
        extra = (f" 预检={r.get('preflight_verdict')}(rc={r.get('preflight_rc')})"
                 if role == "crypto" else "")
        if role == "crypto":
            _d = r.get("drift")
            if _d is None:
                extra += " 策略sha=**判不了**（容器或仓库那边算不出)"
            elif _d:
                extra += (" ⚠️策略文件与仓库**不一致**"
                          f"（部署 {r.get('deployed_sha')} vs 仓库 {r.get('repo_sha')}"
                          f"｜{r.get('strategy_name') or '?'}）")
            else:
                extra += f" 策略sha一致({r.get('repo_sha')}｜{r.get('strategy_name') or '?'})"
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
    # 🔴 2026-12-01（DEF-20261111-21，老板拍「B + 收紧」）：**缺省剥离引擎凭据**。
    #    2026-11-11 事故 = 有人用 exec 把探针送进容器，脚本用容器里的引擎 key 直连交易所
    #    ⇒ 14 笔无 client_order_id 的成交进了 fills。剥离之后，脚本进程里根本没有那把 key，
    #    "用引擎账户下单"这条路不存在。确需凭据的运维动作走 `--with-engine-creds`（每次留痕）。
    _pg = _live(["probe_guard"])
    # 🔴 2026-12-02（DEF-20261111-21 A1）：**只读命令白名单**（缺省拒写，fail-closed）。
    #    凭据剥离堵的是"用引擎 key 下单"，堵不住"往 /state 写非白名单产物"（2026-11-11 的 probe/ 就是这么来的，
    #    P12 只能事后点名）。这里在**入口**拒：只放只读 CLI；写动作必须 `--allow-any --purpose`（审计 + 台账）。
    _allow_any = bool(getattr(a, "allow_any", False))
    _gate = _pg.judge_exec_command(inner, allow_any=_allow_any)
    if not _gate["allowed"]:
        _audit("exec-denied", {"host": cfg["host"], "role": role,
                               "cmd": inner[:300], "why": _gate["reason"][:200]}, 2)
        return _fail("remote exec", "bad_args", _gate["reason"], a.json, 2)
    if _gate["decision"] == "allow_any":
        _purpose0 = str(getattr(a, "purpose", "") or "").strip()
        if not _purpose0:
            _audit("exec-allow-any-refused",
                   {"host": cfg["host"], "role": role, "cmd": inner[:300]}, 2)
            return _fail("remote exec", "bad_args",
                         "`--allow-any` **必须**同时给 `--purpose <一句话用途>`："
                         "放开只读白名单等于允许写容器，每一次都必须可追溯",
                         a.json, 2)
        print(f"⚠️ 本次 exec **放开只读白名单**：用途={_purpose0!r}｜cmd={inner[:120]}",
              file=sys.stderr, flush=True)
        _audit("exec-allow-any", {"host": cfg["host"], "role": role,
                                  "cmd": inner[:300], "purpose": _purpose0}, 0)
    try:
        _env_dec = _pg.build_exec_env(
            with_engine_creds=bool(getattr(a, "with_engine_creds", False)),
            purpose=str(getattr(a, "purpose", "") or ""),
            state_dir=ROOT / "_state" / "实盘",
            aux={"host": cfg["host"], "role": role, "cmd": inner[:300]})
    except _pg.ProbeRefused as e:
        _audit("exec-refused", {"host": cfg["host"], "role": role,
                                "cmd": inner[:300], "why": str(e)[:200]}, 2)
        return _fail("remote exec", "bad_args", str(e), a.json, 2)
    if _env_dec["decision"] == "engine_creds":
        # 显式告警（stderr）+ 审计（`_state/实盘/audit.jsonl`）+ 同族台账（engine_creds 那份）
        print(f"⚠️ 本次 exec **带引擎凭据**：用途={_env_dec['record'].get('purpose')!r}"
              f"｜who={_env_dec['record'].get('who')}｜已留痕 {_pg.EXEC_LEDGER_NAME}",
              file=sys.stderr, flush=True)
        _audit("exec-with-engine-creds",
               {"host": cfg["host"], "role": role, "cmd": inner[:300],
                "purpose": _env_dec["record"].get("purpose")}, 0)
    cmd = (f"docker exec {CONTAINERS[role]} env "
           f"{_env_dec['flags'] + ' ' if _env_dec['flags'] else ''}"
           f"PYTHONPATH=/opt/adata/apps:/opt/adata/scripts/v2 {inner}")
    p = _ssh(cfg, cmd, timeout=a.timeout)
    rc = p.returncode
    _audit("exec", {"host": cfg["host"], "role": role, "cmd": inner,
                    "engine_creds": _env_dec["decision"]}, rc)
    _emit("remote exec", {"ok": rc == 0, "rc": rc, "role": role, "cmd": inner,
                          "engine_creds": _env_dec["decision"],
                          "stripped_vars": _env_dec["vars"],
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


# ──────────────────── 部署闸的等待窗口 = 策略周期 + 落库延迟（REQ-20261112-07）────────────────────
#
# 事故（2026-11-12 实测）：`--round-timeout` 默认写死 480s，口径是"一个 5m bar + 调度余量"，
# 但线上策略周期是 **15m** ⇒ 首行新轮明细要等下一个 15m 边界 **+ 约 2 分钟落库**
# ⇒ 480s 窗口连一个完整周期都装不下，**健康部署被判假失败并自动回滚**
# （实测等 482/480s 失败回滚；同一镜像换 `--round-timeout 1200` 一次成功）。
# ⇒ 默认值不再写死：按「活跃/待部署策略的周期 + 落库与首轮计算余量」推导，
#    且**绝不低于旧下限**（更小的窗口只会制造假红，不会更快发现真问题）。
# 显式 `--round-timeout` 仍然原样生效（逃生口；不夹紧、不推导）。

#: 旧默认值 = **下限**。任何推导结果都不许比它更激进。
ROUND_TIMEOUT_FLOOR_S = 480.0
#: 周期之外的余量：落库 ~120s（15m bar 关闭后约 2 分钟才落行）+ 首轮取数/计算 ~130s + 零头。
#: 15m ⇒ 900 + 300 = **1200s**（与 2026-11-12 实测成功值一致）。
ROUND_TIMEOUT_LAG_S = 300.0

#: 周期单位 → 秒（策略文件里 `CONFIG["interval"]` / 指针 `interval` 用的就是这套写法）
_INTERVAL_UNIT_S = {"m": 60, "h": 3600, "d": 86400}


def interval_seconds(interval: Any) -> int | None:
    """`"15m"` / `"4h"` / `"1d"` → 秒；认不出 ⇒ `None`（**不猜**，调用方退回旧下限）。纯函数。"""
    s = str(interval or "").strip().lower()
    m = re.fullmatch(r"(\d+)\s*([mhd])", s)
    if not m:
        return None
    n = int(m.group(1))
    if n <= 0:
        return None
    return n * _INTERVAL_UNIT_S[m.group(2)]


def resolve_round_timeout(interval: Any, explicit: float | None) -> tuple[float, str]:
    """部署闸等待窗口：**显式 > 按周期推导 > 旧下限**。纯函数。

    返回 `(timeout_s, 来源说明)`（说明会原样打进日志/`--json`，让人看得出这个数从哪来）。

    | 输入 | 结果 | 为什么 |
    |:--|:--|:--|
    | `explicit=60` | `60` | 显式传参**原样生效**（逃生口：宁可短、也要可控） |
    | `interval="15m"` | `1200` | 900 + 300（一天一个周期装不下 ⇒ 必假失败） |
    | `interval="1h"` | `3900` | 3600 + 300 |
    | `interval="4h"` | `14700` | 14400 + 300（周期放大 ⇒ 窗口同步放大） |
    | `interval="1m"` / `None` | `480` | 60 + 300 < 480 ⇒ 撞**旧下限**（不更激进） |
    """
    if explicit is not None:
        return float(explicit), f"显式 --round-timeout {float(explicit):.0f}s（不推导、不夹紧）"
    period = interval_seconds(interval)
    if period is None:
        return (ROUND_TIMEOUT_FLOOR_S,
                f"周期未知（interval={interval!r}）⇒ 保守沿用旧下限 "
                f"{ROUND_TIMEOUT_FLOOR_S:.0f}s（显式 --round-timeout 可覆盖）")
    need = float(period) + ROUND_TIMEOUT_LAG_S
    if need < ROUND_TIMEOUT_FLOOR_S:
        return (ROUND_TIMEOUT_FLOOR_S,
                f"按周期推导：{interval} = {period}s + 余量 {ROUND_TIMEOUT_LAG_S:.0f}s "
                f"= {need:.0f}s < 旧下限 ⇒ 取 {ROUND_TIMEOUT_FLOOR_S:.0f}s")
    return (need, f"按策略周期推导：{interval} = {period}s + 落库/计算余量 "
                  f"{ROUND_TIMEOUT_LAG_S:.0f}s ⇒ {need:.0f}s（旧下限 {ROUND_TIMEOUT_FLOOR_S:.0f}s）")


def _pointer_interval(cfg: dict, role: str, dep) -> tuple[Any, str]:
    """读远端**活跃指针**里的 `interval`（**只读**，用于推导等待窗口）。

    返回 `(interval, 来源说明)`；读不到 ⇒ `(None, 原因)` —— 不猜周期，退回旧下限。
    `/state` 的宿主目录走 `_probe_script` 同一份解析（docker inspect + 回落），不另写一套。
    """
    try:
        ev = _probe_rounds(cfg, dep)
    except Exception as e:                              # noqa: BLE001 - 读不到不是错误，只是"推不出"
        return None, f"读不到容器 /state 宿主目录（{type(e).__name__}）"
    state_dir = (ev or {}).get("state")
    if not state_dir:
        return None, "容器 /state 宿主目录未知"
    p = _ssh(cfg, f"cat {shlex.quote(str(state_dir))}/active_strategy.json 2>/dev/null || true",
             timeout=60)
    txt = (p.stdout or "").strip()
    if not txt:
        return None, f"{state_dir}/active_strategy.json 为空或不存在"
    try:
        ptr = json.loads(txt)
    except json.JSONDecodeError:
        return None, f"{state_dir}/active_strategy.json 不是合法 JSON"
    iv = ptr.get("interval")
    return (iv, f"活跃指针 {ptr.get('name') or '?'} 的 interval={iv!r}"
                if iv else f"活跃指针没有 interval 字段（{state_dir}/active_strategy.json）")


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
    # 🔴 等待窗口（REQ-20261112-07）：显式 > 按活跃策略周期推导 > 旧下限 480s。
    #    **必须在 up 之前**推导 —— 用的是"当前活跃策略"的周期，这正是新容器要跑的那支；
    #    推导只做**只读** ssh（读指针 + 容器 /state 宿主目录），不动任何状态。
    if "crypto" in roles:
        iv, iv_why = _pointer_interval(cfg, "crypto", dep)
        rt, rt_why = resolve_round_timeout(iv, a.round_timeout)
        rt_why = f"{rt_why}｜周期来源：{iv_why}"
    else:
        rt, rt_why = resolve_round_timeout(None, a.round_timeout)
        rt_why = f"{rt_why}｜非 crypto 角色（本角色没有业务轮次闸）"
    print(f"  [round-gate] timeout {rt:.0f}s ⇒ {rt_why}", flush=True)
    prev_tag = _prev_crypto_tag(cfg) if ("crypto" in roles and not a.dry_run) else ""
    pre_probe = (_probe_rounds(cfg, dep)
                 if (dep is not None and not a.dry_run) else None)
    steps.append(("up", _up_cmd(cfg, roles, a.version)))
    if a.dry_run:
        out = "\n".join(f"  [{n}] {' '.join(c)}" for n, c in steps)
        _emit("remote deploy (dry-run)", {"ok": True, "dry_run": True, "roles": roles,
                                          "images": images,
                                          "round_timeout": rt,
                                          "round_timeout_why": rt_why,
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
        print(f"  [round-gate] 等首轮成功（≤{rt:.0f}s）：容器换过 + 新 rc=0 + 新轮明细",
              flush=True)
        print(f"  [round-gate] 基线（部署前）：started={pre_probe.get('started')} "
              f"轮明细={pre_probe.get('rounds_n')} 末行md5={str(pre_probe.get('rounds_md5'))[:8]}",
              flush=True)
        gate = _round_gate(cfg, dep, baseline=pre_probe, timeout_s=rt)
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
                                   timeout_s=min(180.0, rt),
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


# ═══════════════ 镜像构建上下文：默认从 git 提交导出纯净树（DEF-20261109-04）═══════════════
# 问题：`docker build ... .` 直接把**工作树**当上下文 ⇒ ① 镜像里是哪份代码无从追溯；
#   ② "改了没提交就重建"会得到内容不同、tag 相同的两次构建（2026-10-28 实测踩过，
#   修了 magic.py 没提交就重建，确看着"没变"）。
# 口径（本单固化）：**默认 `git archive <commit>` 导出纯净树再构建**，工作树里未提交的改动
#   **不进镜像**；要拿工作树构建必须显式 `--build-allow-dirty`，且 tag 带 `-dirty` 留痕。
# 判据（可证伪）：仓里放一个未提交改动，`--build` 出的镜像里该文件仍是**提交版**内容；
#   纯函数部分见 `--self-test`（不需要 docker，只需要 git）。

#: 构建后必须逐字节对拍的镜像内文件（相对仓根）——「镜像里跑的是哪个提交」的最小证据集
IMAGE_PARITY_FILES = ("apps/live_crypto/magic.py", "apps/strategy/cli.py")


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=str(root), capture_output=True)
    # 返回 bytes（stdout），调用方自己 decode —— `git show <sha>:<path>` 是文件内容，不能当文本


def git_bytes(root: Path, *args: str) -> bytes:
    p = _git(root, *args)
    if p.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} 失败 rc={p.returncode}："
                           f"{(p.stderr or b'').decode('utf-8', 'replace')[:500]}")
    return p.stdout or b""


def dirty_paths(root: Path) -> list[str]:
    """工作树里**未提交**的路径（含未跟踪）。`--build` 缺省要让它们**不进镜像**。"""
    out: list[str] = []
    raw = git_bytes(root, "status", "--porcelain").decode("utf-8", "replace")
    for ln in raw.splitlines():
        if not ln.strip():
            continue
        body = ln[3:] if len(ln) > 3 else ""
        if " -> " in body:                      # 重命名：只看落到哪个路径
            body = body.split(" -> ", 1)[1]
        body = body.strip().strip('"')
        if body:
            out.append(body)
    return out


def resolve_build_commit(root: Path, override: str | None = None) -> str:
    """要构建的提交。`--build-commit` 可覆盖（如回滚时复制上一版源码），缺省 = HEAD。"""
    if override:
        sha = git_bytes(root, "rev-parse", "--verify", override).decode().strip()
        if not sha:
            raise RuntimeError(f"--build-commit {override} 解析不出 sha")
        return sha
    return git_bytes(root, "rev-parse", "HEAD").decode().strip()


def context_paths_from_dockerfile(dockerfile: Path) -> list[str]:
    """从 Dockerfile 的 `COPY` 行**反推**构建上下文需要哪些路径（相对仓根）。

    为什么要反推而不是写死一份清单：Dockerfile 加一条 `COPY xxx` 而导出树里没有 xxx 时，
    只会得到 docker 那句难懂的 `failed to compute cache key: "/xxx": not found`
    （2026-11-10 实测踩过）——**不如在导出前就 fail-closed 并说清缺什么**。
    `COPY --from=<stage>` 是镜像内拷贝，不需要上下文，跳过。
    """
    import re
    srcs: list[str] = []
    for ln in dockerfile.read_text(encoding="utf-8", errors="replace").splitlines():
        s = ln.strip()
        if not s.upper().startswith("COPY "):
            continue
        parts = s.split()[1:]
        if parts and parts[0].startswith("--from="):
            continue
        parts = [p for p in parts if not p.startswith("--")]
        srcs.extend(parts[:-1])                      # 最后一个是镜像内目标
    out: list[str] = []
    for p in srcs:
        p = p.strip().strip('"').lstrip("./")
        if p and p not in out:
            out.append(p)
    return out


def export_build_context(root: Path, sha: str, dest: Path,
                         paths: list[str] | None = None) -> Path:
    """把 `sha` 的树（或其中 `paths`）导出到 `dest`，返回 dest。

    🔴 不用 `git worktree add` / `git checkout`：那两者会动仓库状态。
    🔴 用 `--format=zip` + `zipfile` 解包，**不用 tar**：本机 bsdtar 3.8.9 解 git
       archive 的 tar 时，对**中文路径**报 `Invalid empty pathname` 直接失败
       （2026-11-11 实测）。zip 走 UTF-8 标志位，Python 侧解码稳定。
    """
    paths = list(paths or [])
    # 缺路径 ⇒ fail-closed（别让 docker 在几分钟后才用 cache-key 错误告诉你）
    for p in paths:
        if subprocess.run(["git", "cat-file", "-e", f"{sha}:{p}"], cwd=str(root),
                          capture_output=True).returncode != 0:
            raise RuntimeError(f"构建上下文缺路径：{p}（提交 {sha[:12]} 里没有）—— "
                               f"Dockerfile 的 COPY 指向了它，导出树必须包含它")
    dest.mkdir(parents=True, exist_ok=True)
    zf = dest / "_ctx.zip"
    args = ["archive", "--format=zip", sha, "-o", str(zf)]
    if paths:
        args += ["--", *paths]
    git_bytes(root, *args)
    import zipfile
    with zipfile.ZipFile(zf) as z:
        z.extractall(dest)
    zf.unlink(missing_ok=True)
    return dest


def commit_file_sha256(root: Path, sha: str, rel: str) -> str | None:
    """`git show <sha>:<rel>` 的 sha256；该提交里没这个文件 ⇒ None（**不假装对拍通过**）。"""
    import hashlib
    p = _git(root, "show", f"{sha}:{rel}")
    if p.returncode != 0:
        return None
    return hashlib.sha256(p.stdout or b"").hexdigest()


def image_files_sha256(img: str, files: list[str] | None = None) -> tuple[dict[str, str], str]:
    """容器内 `sha256sum` 一批文件 ⇒ ({相对路径: sha256}, 错误串)。"""
    files = list(files or IMAGE_PARITY_FILES)
    p = subprocess.run(["docker", "run", "--rm", "--entrypoint", "sh", img,
                        "-c", " ".join(["sha256sum", *files])],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode != 0:
        return {}, (f"容器内 sha256sum 失败 rc={p.returncode}："
                    f"{((p.stdout or '') + (p.stderr or ''))[-400:]}")
    got: dict[str, str] = {}
    for ln in (p.stdout or "").splitlines():
        parts = ln.split()
        if len(parts) >= 2:
            got[parts[-1].lstrip("/")] = parts[0]
    return got, ""


def _parity_rows(files: list[str], want: dict[str, str | None],
                 got: dict[str, str]) -> list[dict]:
    """纯判定（不碰 docker/git ⇒ 可单测）：镜像 sha vs 提交 sha ⇒ 每行 status。"""
    rows: list[dict] = []
    for rel in files:
        w = want.get(rel)
        h = got.get(rel, "")
        if w is None:
            status = "absent"
        elif not h:
            status = "missing_in_image"
        elif h == w:
            status = "ok"
        else:
            status = "mismatch"
        rows.append({"file": rel, "status": status,
                     "image": h[:16], "commit": (w or "")[:16]})
    return rows


def image_parity(root: Path, sha: str, img: str, files: list[str] | None = None) -> dict:
    """镜像内文件 vs **提交版**逐字节对拍：证据 = 「镜像里跑的是哪个提交」。

    `status`：`ok` / `mismatch`（镜像里是工作树版本、不是提交版）/ `missing_in_image` / `absent`。
    任何一种非 ok ⇒ 整体不通过（fail-closed，不把 absent 当绿）。
    """
    files = list(files or IMAGE_PARITY_FILES)
    got, err = image_files_sha256(img, files)
    if err:
        return {"ok": False, "rows": [], "reason": err}
    want = {rel: commit_file_sha256(root, sha, rel) for rel in files}
    rows = _parity_rows(files, want, got)
    bad = [r for r in rows if r["status"] != "ok"]
    return {"ok": not bad, "rows": rows,
            "reason": "" if not bad else "；".join(f"{r['file']}={r['status']}" for r in bad)}


def _metrics_seed_plan(spec: dict, *, explicit: Any = None) -> dict:
    """策略声明 `lsr_last`/`oi_last` 时，算出要**随部署上传**的 seed 与它的 sha256。

    🔴 为什么必须在部署链里（`DEF-20261129-02`，2026-12-01 授权接线）：容器**没有 lake**，
    而这两个派生列的历史段只能来自 `<state>/metrics_seed.parquet`（币安 REST 只留最近 30 天，
    而 r5e 档窗口是 133 天）。缺它 ⇒ G4b 判 `nodata` ⇒ 拒部署；**传坏了** ⇒ 每轮静默缺输入 ⇒
    所以上传后必须**逐字节对 sha256**，不一致就拒部署（fail-closed，不切指针）。
    """
    cols = spec.get("crypto_columns") or []
    if isinstance(cols, str):
        cols = [cols]
    want = sorted({str(c) for c in cols if str(c) in ("lsr_last", "oi_last")})
    if not want:
        return {"needed_by": [], "path": "", "upload": False}
    dep = _live(["deploy"])
    p = Path(dep.metrics_seed_default(metrics_seed=explicit))
    info: dict = {"needed_by": want, "path": str(p), "upload": True}
    if p.is_file():
        info["sha256"] = dep.sha256_of(p)
        info["sha8"] = info["sha256"][:8]
        info["bytes"] = p.stat().st_size
    else:
        info["sha256"] = ""
        info["why"] = f"seed 不存在：{p}（先生成：python -m live_crypto.metrics_seed export …）"
    return info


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
                          report_root=Path(a.report_root) if a.report_root else None,
                          metrics_seed=getattr(a, "metrics_seed", None))
    plan["research_bars"] = why
    plan["strategy_file"] = str(strat)
    # seed（派生指标列的历史数据面）上传计划：**与 G4b 读的是同一份文件**（同一路径解析器）
    plan["metrics_seed"] = _metrics_seed_plan(spec, explicit=getattr(a, "metrics_seed", None))
    human = dep.render(plan, target=("container" if a.apply else ""))
    _ms = plan.get("metrics_seed") or {}
    if _ms.get("needed_by"):
        if _ms.get("sha256"):
            human += (f"\n  seed（{', '.join(_ms['needed_by'])} 的历史段）：{_ms['path']}"
                      f"（sha256 {_ms['sha8']}，{int(_ms.get('bytes') or 0) / 1024:.0f} KB）"
                      f" → 容器 `<state>/metrics_seed.parquet`")
        else:
            human += f"\n  ✗ seed 缺失：{_ms['path']}（G4b 会判 nodata ⇒ 部署会被拒；先生成）"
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
        # 🔴 DEF-20261109-04：**缺省从 git 提交导出纯净树构建**（不是把工作树当上下文）。
        #   旧行为（`docker build ... .`）会让"改了没提交就重建"得到内容不同、tag 相同的镜像；
        #   要保留旧行为必须显式 `--build-allow-dirty`，且 tag 带 `-dirty` 留痕。
        dirty = dirty_paths(ROOT)
        allow_dirty = bool(getattr(a, "build_allow_dirty", False))
        ctx_dir: Path | None = None
        try:
            if allow_dirty:
                sha = resolve_build_commit(ROOT, getattr(a, "build_commit", None))
                build_ctx = ROOT
                ver = (os.environ.get("ADATA_VERSION") or "").strip() or \
                    f"{sha[:12]}-dirty-{time.strftime('%m%d')}"
            else:
                sha = resolve_build_commit(ROOT, getattr(a, "build_commit", None))
                tmp_root = ROOT / "_state" / "tmp"
                tmp_root.mkdir(parents=True, exist_ok=True)
                ctx_dir = Path(tempfile.mkdtemp(prefix="_build_ctx_", dir=str(tmp_root)))
                dockerfile = ROOT / "docker" / "Dockerfile.crypto"
                ctx_paths = context_paths_from_dockerfile(dockerfile)
                export_build_context(ROOT, sha, ctx_dir, ctx_paths)
                build_ctx = ctx_dir
                ver = (os.environ.get("ADATA_VERSION") or "").strip() or \
                    f"{sha[:12]}-{time.strftime('%m%d')}"
                if dirty:
                    # 不进镜像，但**必须留痕**：否则会以为工作树改动上线了
                    steps.append({"step": "context", "rc": 0,
                                  "out": f"构建上下文 = git {sha[:12]}（纯净树）；"
                                         f"工作树未提交 {len(dirty)} 个路径**未进镜像**："
                                         f"{', '.join(dirty[:5])}{' …' if len(dirty) > 5 else ''}"})
            img = f"{ROLE_IMAGE['crypto']}:{ver}"
            steps.append({"step": "build", **_srun(subprocess.run(
                ["docker", "build", "-f", "docker/Dockerfile.crypto", "-t", img, str(build_ctx)],
                cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8",
                errors="replace"))})
            if steps[-1]["rc"] != 0:
                _emit(cmd, {"ok": False, "steps": steps}, a.json,
                      human + "\n✗ 镜像构建失败（未上传）")
                return 1
            # 🔴 构建后对拍：镜像里的文件必须**逐字节等于该提交的版本**（不是"构建成功就算数"）
            if allow_dirty:
                steps.append({"step": "image-parity", "rc": 0,
                              "out": "skipped（--build-allow-dirty：镜像内容本就刻意不等于提交）"})
            else:
                par = image_parity(ROOT, sha, img)
                steps.append({"step": "image-parity", "rc": 0 if par["ok"] else 1,
                              "out": par["reason"] or "；".join(
                                  f"{r['file']}={r['status']}" for r in par["rows"])})
                if not par["ok"]:
                    _emit(cmd, {"ok": False, "steps": steps, "parity": par}, a.json,
                          human + f"\n✗ 镜像内容 ≠ 提交 {sha[:12]}（{par['reason']}）⇒ 未上传")
                    return 1
        finally:
            # 构建上下文是临时产物，失败也要清（别把上万文件留在 _state\tmp）；
            # 工作树本身（allow_dirty 时）**绝不删**。
            if ctx_dir is not None:
                shutil.rmtree(ctx_dir, ignore_errors=True)
        smoke = subprocess.run(
            # 🔴 `--entrypoint python`：镜像的 ENTRYPOINT 是调度器，不覆盖就会把我们的 argv
            #    喂给调度器（实测报 `unrecognized arguments: python -m live_crypto.active`）
            ["docker", "run", "--rm", "--entrypoint", "python",
             "-e", "ADATA_ROOT=/opt/adata",
             "-e", "ADATA_STATE_DIR=/tmp/smoke", "-e",
             "ADATA_CRYPTO_STRATEGY_FILE=apps/strategy/examples/crypto/magic/crypto_magic_r1_b.py",
             img, "-m", "live_crypto.active", "engine", "--json"],
            cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace")
        steps.append({"step": "smoke", **_srun(smoke)})
        if smoke.returncode != 0:
            _emit(cmd, {"ok": False, "steps": steps}, a.json,
                  human + "\n✗ 新镜像本机冒烟失败（`active engine` 跑不通）⇒ 未上传，线上无变化")
            return 1
        # 🔴 `--round-timeout` 用**待部署策略**的周期推导（REQ-20261112-07）：
        #    此刻容器里还是**旧**策略，指针也没切 ⇒ 让 `deploy` 自己读指针会拿到旧周期
        #    （15m → 4h 这种换法就会把窗口推导小，又变成假失败）。
        _srt, _srt_why = resolve_round_timeout(spec.get("interval"), None)
        dp = subprocess.run([sys.executable, str(ROOT / "scripts" / "v2" / "远端实盘.py"),
                             "deploy", "--version", ver, "--role", "crypto",
                             "--round-timeout", f"{_srt:.0f}",
                             *(["--json"] if a.json else [])],
                            capture_output=True, text=True, encoding="utf-8", errors="replace")
        steps.append({"step": "deploy", "round_timeout_why": _srt_why, **_srun(dp)})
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

    # ── seed 上传（只在策略声明了 `lsr_last`/`oi_last` 时；随部署走、不入日更）──
    # 🔴 顺序刻意在**写活跃指针之前**：seed 没传对 ⇒ 拒部署、旧策略继续跑；
    #    若先切指针再传 seed，新策略会在「缺历史段」的状态下跑第一轮（静默缺输入）。
    _ms = plan.get("metrics_seed") or {}
    if _ms.get("needed_by"):
        seed_p = Path(str(_ms.get("path") or ""))
        if not _ms.get("sha256") or not seed_p.is_file():
            _emit(cmd, {"ok": False, "steps": steps, "metrics_seed": _ms}, a.json,
                  human + f"\n✗ 缺 seed（{seed_p}）⇒ 未切指针"
                          f"（容器会缺 {', '.join(_ms['needed_by'])} 的历史段）")
            return 1
        steps.append({"step": "seed.put", **run_put(seed_p, remote_state)})
        if steps[-1]["rc"] != 0:
            _emit(cmd, {"ok": False, "steps": steps, "detail": steps[-1].get("out"),
                        "metrics_seed": _ms}, a.json,
                  human + "\n✗ seed 上传失败：" + (steps[-1].get("out") or "")[-300:])
            return 1
        rs = _ssh(cfg, f"sha256sum {remote_state}/metrics_seed.parquet | cut -d' ' -f1",
                  timeout=60)
        rsha = (rs.stdout or "").strip()
        steps.append({"step": "seed.sha", "rc": 0 if rsha == _ms["sha256"] else 1,
                      "local": _ms["sha256"][:16], "remote": rsha[:16]})
        if rsha != _ms["sha256"]:
            _emit(cmd, {"ok": False, "steps": steps, "metrics_seed": _ms,
                        "sha_remote": rsha}, a.json,
                  human + "\n✗ seed 远端 sha 与本地不符（传坏了）⇒ 拒部署，指针未切")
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


def cmd_selftest(a) -> int:
    """构建上下文纯净度的**离线**自证（不需要 docker、不碰服务器）。

    钉的是 DEF-20261109-04 的两条不变量：
    ① `git archive <sha>` 导出的树 **逐字节等于该提交**（不是"看起来像"）；
    ② 工作树里**未提交**的文件**不进导出树**（否则 `--build` 又会把工作树打进镜像）。
    可证伪：把 `export_build_context` 改成拷工作树 ⇒ 第 5 组必红。
    """
    import tempfile as _tf
    ok = fail = 0
    rows: list[str] = []

    def chk(name: str, cond: bool, detail: str = "") -> None:
        nonlocal ok, fail
        if cond:
            ok += 1
        else:
            fail += 1
        rows.append(f"  {'[OK]' if cond else '[FAIL]'} {name}{('  ' + detail) if detail else ''}")

    rel = "apps/live_crypto/magic.py"

    # ── 1~3 纯判定（镜像 sha vs 提交 sha）──
    want = {"a.py": "aa", "b.py": "bb", "c.py": None}
    got = {"a.py": "aa", "b.py": "zz"}
    r = _parity_rows(["a.py", "b.py", "c.py"], want, got)
    st = {x["file"]: x["status"] for x in r}
    chk("镜像==提交 ⇒ ok", st["a.py"] == "ok", st["a.py"])
    chk("镜像≠提交（脏树构建）⇒ mismatch", st["b.py"] == "mismatch", st["b.py"])
    chk("提交里没这文件 ⇒ absent（不判绿）", st["c.py"] == "absent", st["c.py"])
    r2 = _parity_rows(["d.py"], {"d.py": "dd"}, {})
    chk("镜像里缺文件 ⇒ missing_in_image", r2[0]["status"] == "missing_in_image", r2[0]["status"])

    # ── 4~7 真导出 ──
    sha = resolve_build_commit(ROOT, None)
    chk("resolve_build_commit(HEAD) 是 40 位 sha", len(sha) == 40 and all(c in "0123456789abcdef" for c in sha),
        sha[:12])
    try:
        resolve_build_commit(ROOT, "no-such-ref-xyz")
        chk("非法 revision ⇒ 抛错（fail-closed）", False, "居然没抛")
    except Exception:                                        # noqa: BLE001
        chk("非法 revision ⇒ 抛错（fail-closed）", True)

    tmp_root = ROOT / "_state" / "tmp"
    tmp_root.mkdir(parents=True, exist_ok=True)
    ctx = Path(_tf.mkdtemp(prefix="_selftest_ctx_", dir=str(tmp_root)))
    marker = ROOT / "apps" / "live_crypto" / "_selftest_ctx_marker.py"
    try:
        marker.write_text("# 只在本自检里存在，绝不进镜像\n", encoding="utf-8")
        try:
            chk("未提交文件确实被 dirty_paths 看到",
                any(p.endswith("_selftest_ctx_marker.py") for p in dirty_paths(ROOT)))
            ctx_paths = context_paths_from_dockerfile(ROOT / "docker" / "Dockerfile.crypto")
            chk("Dockerfile COPY 反推出的上下文路径非空",
                bool(ctx_paths) and "apps/live_crypto" in ctx_paths,
                ",".join(ctx_paths[:6]))
            export_build_context(ROOT, sha, ctx, ctx_paths)
            same = (ctx / rel).read_bytes() == git_bytes(ROOT, "show", f"{sha}:{rel}")
            chk("导出树的文件逐字节 == 该提交", same)
            chk("导出树不含 .git", not (ctx / ".git").exists())
            chk("未提交文件**不在**导出树里（关键不变量）",
                not (ctx / "apps" / "live_crypto" / "_selftest_ctx_marker.py").exists())
            chk("导出树含 Dockerfile 需要的全部路径",
                all((ctx / p).exists() for p in ctx_paths),
                ",".join(p for p in ctx_paths if not (ctx / p).exists()))
            try:
                export_build_context(ROOT, sha, ctx / "_missing", ["no/such/path"])
                chk("上下文缺路径 ⇒ 抛错（fail-closed）", False, "居然没抛")
            except Exception:                                  # noqa: BLE001
                chk("上下文缺路径 ⇒ 抛错（fail-closed）", True)
        finally:
            marker.unlink(missing_ok=True)
    finally:
        shutil.rmtree(ctx, ignore_errors=True)

    print("\n".join(rows))
    print(f"结果：PASS={ok} FAIL={fail} SKIP=0")
    if a.json:
        _emit("remote selftest", {"ok": not fail, "pass": ok, "fail": fail}, True,
              "\n".join(rows))
    return 0 if not fail else 1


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


def build_parser() -> argparse.ArgumentParser:
    """命令面定义。**独立成函数**：回归（`tests\\test_远端实盘_round_timeout.py`）
    要在**不联网、不读配置**的前提下验默认值与参数守卫，不能再靠"跑一遍真命令"。"""
    ap = argparse.ArgumentParser(prog="远端实盘", description="远端实盘控制面（SSH 封装）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("status", help="容器状态 + 版本 + 健康")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_status)

    p = sub.add_parser("exec", help="在容器内跑任意 CLI（带审计；**缺省剥离引擎凭据**、"
                                    "**只读命令白名单**）")
    p.add_argument("--role", required=True, choices=list(CONTAINERS))
    p.add_argument("--json", action="store_true")
    p.add_argument("--timeout", type=float, default=300.0)
    p.add_argument("--with-engine-creds", action="store_true",
                   help="显式把引擎凭据带进容器（**默认剥离**；必须同时给 --purpose，每次留痕）")
    p.add_argument("--allow-any", action="store_true",
                   help="放开**只读命令白名单**（允许写/串联命令；必须同时给 --purpose，每次留痕）。"
                        "默认只放 live/live_crypto/strategies/status/doctor/version 前缀且禁写符号")
    p.add_argument("--purpose", default="",
                   help="与 --with-engine-creds / --allow-any 配套的一句话用途（进审计与台账）")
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
                   default=None,
                   help="等「首轮成功」的上限秒数。**缺省按活跃/待部署策略的周期推导**："
                        "周期 + 落库/计算余量 300s，且绝不低于旧下限 480s"
                        "（15m 策略 ⇒ 1200s；REQ-20261112-07）。显式传值则**原样生效**、不推导；"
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
    p.add_argument("--metrics-seed", default=None,
                   help="派生指标列（lsr_last/oi_last）随部署上传的 seed parquet 路径；"
                        "缺省 <state>/metrics_seed.parquet 或本机 "
                        "_state/cache/parity_funding/metrics_seed.parquet")
    p.add_argument("--build-commit", default=None,
                   help="用哪个提交构建镜像（缺省 HEAD）；`git rev-parse` 认的写法都行")
    p.add_argument("--build-allow-dirty", action="store_true",
                   help="🔴 用**工作树**（含未提交改动）构建：镜像内容不再是任何一个提交，"
                        "tag 带 -dirty。缺省关 —— 缺省从提交导出纯净树（DEF-20261109-04）")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_deploy_strategy)

    p = sub.add_parser("selftest",
                       help="构建上下文纯净度自证（离线，不需 docker；DEF-20261109-04）")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_selftest)

    p = sub.add_parser("audit", help="本机审计日志")
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_audit)

    return ap


def main(argv: list[str]) -> int:
    a = build_parser().parse_args(argv)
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
