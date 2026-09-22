"""sim_train Web 控制台监督器 —— DSH 后台任务形态。

用户决策（2026-09-22）：相关进程以 DSH 后台任务的形式运行，出问题 Agent 第一时间知道。
服务会原生崩溃（0xC0000005，Python 层捕不到）；serve --daemon 的看门狗秒级重启会把崩溃
掩盖掉（60 秒粒度的探针看不见）。本监督器取相反策略：
  子进程一死 → 本进程立即退出 → DSH 后台任务结束 → Agent 收到完成通知；
  同时把「启动 / 退出（退出码 + 存活时长）」追加到 data/crash.log，Agent 不在时也能事后查。

2026-09-22 用户定稿：keeper 计划任务自愈已退役 → 服务跟着 DSH 后台任务走；
崩了不自动重启（--restart 才重启），现场留在本记录 + 任务结束通知里。

用法：python -X utf8 -u supervise.py --port 8770
"""
import argparse
import socket
import subprocess
import sys
import time
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
APPS_DIR = APP_DIR.parent
DATA_DIR = APP_DIR / "data"
CRASH_LOG = DATA_DIR / "crash.log"


def log(line):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with CRASH_LOG.open("a", encoding="utf-8") as f:
        print(line, file=f)
    print("[supervise] " + line, flush=True)


def port_alive(port):
    # 双栈探测：占用者若只监听 IPv6 也会被拦下来，不误判空闲
    for host in ("127.0.0.1", "::1"):
        try:
            fam = socket.AF_INET6 if ":" in host else socket.AF_INET
            with socket.socket(fam) as s:
                s.settimeout(1.0)
                if s.connect_ex((host, port)) == 0:
                    return True
        except OSError:
            continue
    return False


def port_owner(port):
    """netstat -ano 找占用者（Get-NetTCPConnection 在 workspace-write 沙箱下静默失败）。"""
    try:
        out = subprocess.run(["netstat", "-ano"], capture_output=True, text=True, timeout=20).stdout
    except Exception as exc:
        return "netstat 失败: %s" % exc
    pids = []
    for line in out.splitlines():
        p = line.split()
        if len(p) >= 5 and p[0].upper() == "TCP" and p[1].endswith(":" + str(port)) and p[3].upper() == "LISTENING":
            pids.append(p[4])
    return ", ".join(dict.fromkeys(pids)) or "未找到"


def main():
    ap = argparse.ArgumentParser(description="sim_train Web 控制台监督器（DSH 后台任务形态）")
    ap.add_argument("--port", type=int, default=8770)
    ap.add_argument("--restart", action="store_true", help="崩溃后自动重启（会掩盖崩溃，仅调试用）")
    args = ap.parse_args()
    for s in (sys.stdout, sys.stderr):      # GBK 控制台下中文不被打乱（P2-7）
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    if port_alive(args.port):
        print("[supervise] 端口 %d 已被占用（PID %s）——拒绝重复启动。" % (args.port, port_owner(args.port)), flush=True)
        return 3

    cmd = [sys.executable, "-X", "utf8", "-u", "-m", "sim_train", "serve", "--port", str(args.port)]
    while True:
        log("start port=%d cmd=%s" % (args.port, " ".join(cmd)))
        t0 = time.time()
        proc = subprocess.run(cmd, cwd=str(APPS_DIR))
        rc = proc.returncode
        if rc == 0:
            kind = "clean"
        elif rc in (1, 2, 0xC000013A) or rc < 0:   # 1/2=Python 主动退出；Ctrl+C/被杀=中断
            kind = "interrupted"
        else:
            kind = "crash"
        log("exit rc=%d (0x%08X) %s uptime=%ds" % (rc, rc & 0xFFFFFFFF, kind, int(time.time() - t0)))
        if not args.restart or rc == 0:
            return rc
        time.sleep(2.0)                            # 崩溃循环退避，防刷爆 crash.log


if __name__ == "__main__":
    sys.exit(main())
