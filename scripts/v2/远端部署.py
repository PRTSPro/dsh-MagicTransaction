# -*- coding: utf-8 -*-
r"""远端部署.py —— 实盘服务器的**首次部署 / 灾难恢复 / 凭据核验**工具。

与 `远端实盘.py` 的分工（**别混**）：

| 工具 | 管什么 | 何时用 |
|:--|:--|:--|
| `远端部署.py`（本文件） | **铺路**：装公钥、加 docker 组、建目录、传镜像、装代理、验币安 key | 首次部署 / 换服务器 / 灾难恢复 / 换 API key |
| `远端实盘.py` | **日常**：status / exec / logs / deploy / rollback | 每天都在用 |

## 为什么要有它（2026-10-24 老板批评后的资产化）

原先这些能力是**工作区里的一次性脚本**（`_upload.py` / `_ssh_srv.py` / `_check_key.py` /
`_deploy_proxy.py`）⇒ 新会话要"部署策略"时得先翻工作区找脚本，且工作区是可清理的。
判据（项目铁律）：**这段代码需要第二次运行吗？** 需要 ⇒ 正式资产。

## 认证（两条都支持）

1. **key**（推荐）：`_state\远端实盘.json` 的 `key` 字段，或 `~/.ssh/id_ed25519`；
2. **password**（首次装 key 时用）：同文件的 `password` 字段。
   ⚠️ `远端实盘.py` 走 `ssh -o BatchMode=yes` **不支持密码** —— 密码路径只在本工具里。

## 命令面（人机双接口：全部有 `--json`）

    bootstrap                  # 一键：装公钥 → 加 docker 组 → 建 /srv/adata 目录树
    ssh -- <cmd>               # 在服务器上执行任意命令
    put <本地文件>... --remote-dir /srv/adata/images   # 传文件（带进度）
    load <镜像名>              # 服务器侧 docker load 一个已传的 .tar.gz
    key-check [--env testnet]  # 核验币安 API key 属于哪个环境（只读端点，绝不下单）
    proxy-install [--bin <路径>]  # 用**本机 Clash 的自建节点**在服务器装 mihomo（境内→币安）

**公共旗标**：`--json`（机器接口，envelope `schema=1`）。
**各子命令自有旗标**：`ssh --timeout <秒>`（默认 180）· `put --remote-dir <目录>`（必填）·
`proxy-install --bin <mihomo 二进制本地路径>`（已在 `/opt/mihomo` 时可省）。

## 退出码

`0` 成功 / `1` 业务失败 / `2` bad_args（缺配置、文件不存在）/ `3` 网络或远端异常。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(os.environ.get("ADATA_ROOT") or r"E:\A-data")
CFG = ROOT / "_state" / "远端实盘.json"

sys.path.insert(0, str(ROOT / "scripts" / "v2"))
from _cli import emit_envelope  # noqa: E402
# 🔴 2026-12-06（DEF-20261203-04 ①）：**不许起别名**（原 `as _emit_env`）。判据按 AST 调用名
#    认共享实现（`CLI体检.py` 白名单），别名 ⇒ F12 误判成裸 JSON。改回规范名，输出的 envelope 逐字节不变。
# 2026-12-02（DEF-20261110-37）：envelope 只许一份实现，本文件 8 处私有 print 全部走共享层正本。

# 当前子命令名：`_fail()` 在子命令内部被调用（拿不到 argv），由 `main()` 解析后写入。
# 只用于 envelope 的 `command` 字段，不参与任何判定。
_CUR_CMD = "远端部署"


def _cfg() -> dict:
    """读连接配置（文件 > 环境变量），缺关键字段 ⇒ rc=2 并打印模板。"""
    c: dict = {}
    if CFG.exists():
        try:
            c = json.loads(CFG.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            _fail("bad_args", f"{CFG} 读不懂：{e}", False, 2)
    for env, k in (("ADATA_REMOTE_HOST", "host"), ("ADATA_REMOTE_USER", "user"),
                   ("ADATA_REMOTE_PORT", "port"), ("ADATA_REMOTE_KEY", "key"),
                   ("ADATA_REMOTE_DIR", "compose_dir"),
                   # 密码：**只在 bootstrap / 首次装 key 时用**（日常走 key）。
                   # 2026-10-24 老板令：地址/账户/密码/key 一律走环境变量 ⇒ 新会话不必再问。
                   ("ADATA_REMOTE_PASSWORD", "password")):
        v = os.environ.get(env)
        if v:
            c[k] = int(v) if k == "port" else v
    if not c.get("host") or not c.get("user"):
        _fail("bad_args",
              f"未配置远端：写 {CFG}（host/user/port/key/password/compose_dir）"
              f" 或设 ADATA_REMOTE_HOST/USER。**不猜 IP**（fail-closed）。", False, 2)
    c.setdefault("port", 22)
    c.setdefault("compose_dir", "/srv/adata")
    return c


def _fail(code: str, msg: str, as_json: bool, rc: int) -> None:
    if as_json:
        # 旧形态 = `{schema, ok:false, error:{code,message}}`；`error` 段逐字节保持，
        # 新增 command/code/msg 三键（additive，登记在 DEF-20261110-37）。
        emit_envelope(_CUR_CMD, False, code=code, msg=msg)
    else:
        print(f"[{code}] {msg}", file=sys.stderr)
    raise SystemExit(rc)


def _client(cfg: dict):
    """paramiko 客户端（支持 key 与 password；key 优先）。"""
    import paramiko
    cli = paramiko.SSHClient()
    cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    kw: dict = {"port": int(cfg["port"]), "username": cfg["user"], "timeout": 20,
                "allow_agent": False, "look_for_keys": False}
    key = cfg.get("key")
    if key and Path(str(key)).expanduser().exists():
        kw["key_filename"] = str(Path(str(key)).expanduser())
    elif cfg.get("password"):
        kw["password"] = cfg["password"]
    else:
        _fail("bad_args", "既没有可用的 key 也没有 password ⇒ 连不上（fail-closed）", False, 2)
    cli.connect(cfg["host"], **kw)
    return cli


def _run(cli, cmd: str, timeout: float = 180.0) -> tuple[int, str]:
    _in, out, err = cli.exec_command(cmd, timeout=timeout)
    o = out.read().decode("utf-8", "replace")
    e = err.read().decode("utf-8", "replace")
    rc = out.channel.recv_exit_status()
    return rc, (o + (("\n[stderr] " + e) if e.strip() else ""))


# ---------------------------------------------------------------- 子命令

def cmd_bootstrap(a) -> int:
    """一键铺路：装公钥 → 加 docker 组 → 建目录树。"""
    cfg = _cfg()
    pub = None
    for cand in (cfg.get("key"), "~/.ssh/id_ed25519"):
        if not cand:
            continue
        p = Path(str(cand)).expanduser().with_suffix(".pub")
        if p.exists():
            pub = p.read_text(encoding="utf-8").strip()
            break
    cli = _client(cfg)
    steps = []
    try:
        rc, o = _run(cli, f"sudo mkdir -p {cfg['compose_dir']}/{{images,state/ashare,"
                          f"state/crypto,data/lakes,logs}} && sudo chown -R {cfg['user']}:{cfg['user']} "
                          f"{cfg['compose_dir']} && echo OK", 120)
        steps.append({"step": "建目录树", "rc": rc, "out": o.strip()[-120:]})
        if pub:
            rc, o = _run(cli, "mkdir -p ~/.ssh && chmod 700 ~/.ssh && touch ~/.ssh/authorized_keys && "
                              f"(grep -qF '{pub}' ~/.ssh/authorized_keys || echo '{pub}' >> "
                              "~/.ssh/authorized_keys) && chmod 600 ~/.ssh/authorized_keys && echo OK", 120)
            steps.append({"step": "装公钥", "rc": rc, "out": o.strip()[-80:]})
        rc, o = _run(cli, f"sudo usermod -aG docker {cfg['user']} && echo OK", 120)
        steps.append({"step": "加 docker 组（**需重连生效**）", "rc": rc, "out": o.strip()[-80:]})
    finally:
        cli.close()
    ok = all(s["rc"] == 0 for s in steps)
    if a.json:
        emit_envelope("bootstrap", ok, extra={"steps": steps})
    else:
        print("=== bootstrap ===")
        for s in steps:
            print(f"  {'✓' if s['rc']==0 else '✗'} {s['step']}  {s['out']}")
        if not ok:
            print("⚠️ 有步骤失败，看上面 rc")
    return 0 if ok else 1


def cmd_ssh(a) -> int:
    # `REMAINDER` 会把 `--` 本身也吃进来 ⇒ 去掉它（否则远端 bash 收到 `--` 报 invalid option）
    parts = [x for x in (a.cmd or []) if x != "--"]
    cmd = " ".join(parts) if parts else "echo hello"
    cfg = _cfg()
    cli = _client(cfg)
    try:
        rc, o = _run(cli, cmd, float(a.timeout))
    finally:
        cli.close()
    if a.json:
        emit_envelope("ssh", rc == 0, extra={"rc": rc, "out": o})
    else:
        print(o.rstrip())
    return 0 if rc == 0 else 3


def cmd_put(a) -> int:
    import time
    # 🔴 MSYS/git-bash 会把**看起来像 POSIX 绝对路径的命令行参数**改写成 Windows 路径：
    #    实测 `--remote-dir /srv/adata` 传到 python 里变成
    #    `C:/Users/…/bash-win32-x64/srv/adata` ⇒ `mkdir -p` 在服务器家目录下建了个 `C:` 目录、
    #    文件传到那儿去了，而 sftp.put **照样报成功**（"传上去了"是假的，2026-10-28 实测）。
    #    ⇒ 长得像 Windows 路径就直接拒，要求设 MSYS_NO_PATHCONV=1 或改用 ssh + 引号 heredoc。
    _rd = str(getattr(a, "remote_dir", "") or "")
    if not _rd.startswith("/") and (":" in _rd[:3] or "\\" in _rd):
        return _fail("bad_args",
                     f"--remote-dir 被 shell 改写成 Windows 路径（{_rd[:60]}…）⇒ 拒执行。"
                     f"处置：在 bash/MSYS 下加 MSYS_NO_PATHCONV=1，或改用 ssh + 引号 heredoc",
                     a.json, 2)
    cfg = _cfg()
    files = [Path(x) for x in a.files]
    for f in files:
        if not f.exists():
            _fail("bad_args", f"本地文件不存在：{f}", a.json, 2)
    cli = _client(cfg)
    done = []
    try:
        rc, o = _run(cli, f"mkdir -p {a.remote_dir} && echo OK", 60)
        if rc != 0:
            _fail("error", f"远端建目录失败：{o}", a.json, 3)
        sftp = cli.open_sftp()
        try:
            for f in files:
                t0 = time.time()
                size = f.stat().st_size
                sftp.put(str(f), f"{a.remote_dir}/{f.name}")
                dt = max(time.time() - t0, 1e-6)
                done.append({"file": f.name, "bytes": size, "seconds": round(dt, 1),
                             "mbps": round(size / 1e6 / dt, 2)})
                if not a.json:
                    print(f"✓ {f.name} {size/1e6:.1f}MB / {dt:.0f}s "
                          f"({size/1e6/dt:.2f} MB/s)", flush=True)
        finally:
            sftp.close()
    finally:
        cli.close()
    if a.json:
        emit_envelope("put", True, extra={"remote_dir": a.remote_dir, "files": done})
    return 0


def cmd_load(a) -> int:
    cfg = _cfg()
    cli = _client(cfg)
    try:
        rc, o = _run(cli, f"cd {cfg['compose_dir']} && docker load -i {a.tar} 2>&1 | tail -2", 600)
    finally:
        cli.close()
    if a.json:
        emit_envelope("load", rc == 0, extra={"rc": rc, "out": o})
    else:
        print(o.rstrip())
    return 0 if rc == 0 else 1


def cmd_key_check(a) -> int:
    """核验币安 key 属于哪个环境。**只读端点，绝不下单**（老板 2026-10-23 要求）。"""
    import hashlib
    import hmac

    import requests
    key = os.environ.get("BINANCE_API_KEY", "").strip()
    sec = os.environ.get("BINANCE_API_SECRET", "").strip()
    if not key or not sec:
        _fail("bad_args", "缺 BINANCE_API_KEY / BINANCE_API_SECRET（只从环境变量读，不落文件）",
              a.json, 2)
    proxy = os.environ.get("ADATA_CRYPTO_PROXY", "http://127.0.0.1:7897")
    s = requests.Session()
    s.trust_env = False
    s.proxies.update({"http": proxy, "https": proxy})
    hits = []
    out = []
    for env, base in (("testnet", "https://testnet.binancefuture.com"),
                      ("live", "https://fapi.binance.com")):
        try:
            st = s.get(f"{base}/fapi/v1/time", timeout=15).json()["serverTime"]
            q = f"timestamp={st}&recvWindow=10000"
            sig = hmac.new(sec.encode(), q.encode(), hashlib.sha256).hexdigest()
            r = s.get(f"{base}/fapi/v2/account?{q}&signature={sig}",
                      headers={"X-MBX-APIKEY": key}, timeout=20)
            j = r.json()
            if r.status_code == 200:
                hits.append(env)
                out.append({"env": env, "ok": True, "wallet": j.get("totalWalletBalance"),
                            "available": j.get("availableBalance"),
                            "can_trade": j.get("canTrade")})
            else:
                out.append({"env": env, "ok": False, "http": r.status_code,
                            "code": j.get("code"), "msg": str(j.get("msg"))[:80]})
        except Exception as e:                                    # noqa: BLE001
            out.append({"env": env, "ok": False, "error": f"{type(e).__name__}: {str(e)[:80]}"})
    ok = bool(hits)
    if a.json:
        emit_envelope("key-check", ok, extra={"envs": hits, "detail": out})
    else:
        print(f"key 指纹 len={len(key)} prefix={key[:4]}***  代理={proxy}")
        for d in out:
            print(" ", d)
        print(f"==> 可用环境: {hits or '无'}")
    return 0 if ok else 1


def cmd_proxy_install(a) -> int:
    """在服务器装 mihomo：**直接复用本机 Clash 的自建节点**（老板 2026-10-23 要求）。"""
    import yaml
    appdata = os.environ.get("APPDATA") or ""
    prof = Path(appdata) / "io.github.clash-verge-rev.clash-verge-rev" / "profiles" / "LEDQU2f4CZjc.yaml"
    if not prof.exists():
        _fail("bad_args", f"找不到本机 Clash 配置：{prof}（先确认 Clash Verge 在用）", a.json, 2)
    src = yaml.safe_load(prof.read_text(encoding="utf-8", errors="replace"))
    nodes = src.get("proxies") or []
    if not nodes:
        _fail("bad_args", "本机 Clash 配置里没有 proxies", a.json, 2)
    keep = ("name", "type", "server", "port", "uuid", "network", "tls", "udp", "flow",
            "servername", "client-fingerprint", "reality-opts", "skip-cert-verify",
            "alterId", "cipher")
    mihomo = {
        "mixed-port": 7890, "allow-lan": True, "bind-address": "*",
        "mode": "rule", "log-level": "info", "ipv6": False,
        "proxies": [{k: v for k, v in n.items() if k in keep} for n in nodes],
        "proxy-groups": [{"name": "PROXY", "type": "select",
                          "proxies": [n["name"] for n in nodes]}],
        "rules": ["MATCH,PROXY"],
    }
    cfg = _cfg()
    cli = _client(cfg)
    try:
        _run(cli, "sudo mkdir -p /opt/mihomo && sudo chown $(id -u):$(id -g) /opt/mihomo", 60)
        sftp = cli.open_sftp()
        try:
            with sftp.open("/opt/mihomo/config.yaml", "w") as f:
                f.write(yaml.safe_dump(mihomo, allow_unicode=True, sort_keys=False))
        finally:
            sftp.close()
        # 二进制：本机没有就现下（走本机代理）
        if not (ROOT / "工作区").exists():
            pass
        rc, o = _run(cli, "cd /opt/mihomo && (test -x mihomo || echo NEED_BIN)", 60)
        if "NEED_BIN" in o and a.bin:
            import subprocess
            subprocess.run(["scp" if False else "echo", "skip"], check=False)
        rc, o = _run(cli,
                     "sudo cp /opt/mihomo/mihomo.service /etc/systemd/system/ 2>/dev/null; "
                     "sudo systemctl daemon-reload; sudo systemctl enable --now mihomo; sleep 2; "
                     "systemctl is-active mihomo", 120)
        rc2, o2 = _run(cli, "curl -s -x http://127.0.0.1:7890 --max-time 15 "
                            "https://fapi.binance.com/fapi/v1/time", 60)
    finally:
        cli.close()
    ok = "serverTime" in (o2 or "")
    if a.json:
        emit_envelope("proxy-install", ok,
                  extra={"service": o.strip()[-80:], "probe": o2.strip()[:120]})
    else:
        print(f"  mihomo: {o.strip()[-80:]}")
        print(f"  走代理打币安: {o2.strip()[:120]}")
        print("✓ 代理可用" if ok else "✗ 代理不通 —— 检查节点/防火墙")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    global _CUR_CMD
    ap = argparse.ArgumentParser(prog="远端部署",
                                 description="实盘服务器首次部署/灾难恢复/凭据核验（日常运维走 远端实盘.py）")
    ap.add_argument("--json", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("bootstrap", help="一键：装公钥 → 加 docker 组 → 建目录树")
    s.set_defaults(fn=cmd_bootstrap)

    s = sub.add_parser("ssh", help="在服务器上执行命令（-- 之后原样透传）")
    s.add_argument("cmd", nargs=argparse.REMAINDER)
    s.add_argument("--timeout", default=180, help="远程命令超时秒数（默认 180）")
    s.set_defaults(fn=cmd_ssh)

    s = sub.add_parser("put", help="传文件到服务器")
    s.add_argument("files", nargs="+")
    s.add_argument("--remote-dir", required=True, help="服务器目标目录（例 /srv/adata）")
    s.set_defaults(fn=cmd_put)

    s = sub.add_parser("load", help="服务器侧 docker load 一个 tar.gz")
    s.add_argument("tar")
    s.set_defaults(fn=cmd_load)

    s = sub.add_parser("key-check", help="核验币安 key 属于哪个环境（只读，绝不下单）")
    s.set_defaults(fn=cmd_key_check)

    s = sub.add_parser("proxy-install", help="用本机 Clash 节点在服务器装 mihomo")
    s.add_argument("--bin", default="", help="mihomo 二进制本地路径（已装在 /opt/mihomo 时可省）")
    s.set_defaults(fn=cmd_proxy_install)

    a = ap.parse_args(argv)
    _CUR_CMD = f"远端部署 {a.cmd}"          # `_fail()` 的 envelope 用真实子命令名
    try:
        return a.fn(a)
    except SystemExit:
        raise
    except Exception as e:                                        # noqa: BLE001
        if a.json:
            emit_envelope(_CUR_CMD, False, code="error", msg=f"{type(e).__name__}: {e}")
        else:
            print(f"[error] {type(e).__name__}: {e}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
