"""控制台自愈开关：管理 Windows 计划任务 sim_train_console_keeper

为什么会有这个东西：Web 控制台服务会周期性原生崩溃（0xC0000005，见 AGENTS.md），
keeper 计划任务每 5 分钟检查一次端口，没在监听就把它拉起来 —— 属于「死了就复活」的兜底。

但用户不一定一直用 Web，所以本模块给它一个开关：

- keeper off    写标志文件 data/keeper.off + 禁用计划任务（**推荐**：任务留着，随时 on 回来）
- keeper on     删标志 + 启用任务
- keeper remove 删任务 + 删标志（彻底移除；下次跑 /mtw 会重新装）
- keeper status 看现状

标志文件是第二道闸：即使任务被别的东西重新启用，keeper.ps1 见到标志也会直接退出、不拉起服务。
"""
import subprocess
import sys
from pathlib import Path

from .config import APP_DIR, DATA_DIR

TASK = "sim_train_console_keeper"
FLAG = DATA_DIR / "keeper.off"
VBS = APP_DIR / "keeper_hidden.vbs"


def _run(*args):
    try:
        p = subprocess.run(["schtasks", *args], capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except OSError as e:
        return 1, str(e)


def installed():
    rc, _ = _run("/Query", "/TN", TASK)
    return rc == 0


def state():
    """计划任务当前状态字符串（Ready / Disabled / Running / 未安装）"""
    rc, out = _run("/Query", "/TN", TASK, "/FO", "LIST", "/V")
    if rc != 0:
        return "未安装"
    for line in out.splitlines():
        if line.strip().startswith("Status:") or line.strip().startswith("状态:"):
            return line.split(":", 1)[1].strip()
    return "已安装"


def wanted():
    """是否希望服务被自愈（标志文件不存在 = 希望）"""
    return not FLAG.exists()


def status():
    return {"task": TASK, "installed": installed(), "state": state(),
            "wanted": wanted(), "flag": str(FLAG), "flag_exists": FLAG.exists(),
            "launcher": str(VBS), "launcher_exists": VBS.exists()}


def set_wanted(on):
    """on=True 恢复自愈；on=False 停掉自愈（写标志 + 禁用任务）"""
    if on:
        FLAG.unlink(missing_ok=True)
        if installed():
            _run("/Change", "/TN", TASK, "/ENABLE")
    else:
        FLAG.parent.mkdir(parents=True, exist_ok=True)
        FLAG.write_text("off", encoding="utf-8")
        if installed():
            _run("/Change", "/TN", TASK, "/DISABLE")
    return status()


def install():
    """安装/修复计划任务（/mtw 用；幂等）"""
    tr = 'wscript.exe //B "' + str(VBS) + '"'
    rc, out = _run("/Create", "/TN", TASK, "/TR", tr, "/SC", "MINUTE", "/MO", "5", "/F")
    if rc == 0 and wanted() and installed():
        _run("/Change", "/TN", TASK, "/ENABLE")
    return rc, out.strip()


def remove():
    """彻底移除（任务 + 标志）"""
    rc, out = _run("/Delete", "/TN", TASK, "/F")
    FLAG.unlink(missing_ok=True)
    return rc, out.strip()
