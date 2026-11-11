# -*- coding: utf-8 -*-
r"""monitor.py —— **本机隔离的 A 股信号监测会话**（P3，2026-11-06；骨架版）。

老板口径（2026-11-06）：「实盘不是账本台账，而是实盘信号监测……A股、加密和期货最好做成三个单独的界面」。
加密是**完整版**（`apps/live_crypto/monitor.py`：真·实时 K 线 + 引擎 dry 路径）；A 股这里**只做骨架**：

* 复用**既有**信号口径 `python -m live signals --strategy X --json`（不重写信号逻辑、不改引擎）；
* 只读：不记成交、不改台账、不下单；
* 每轮落一行 JSONL（字段与加密监测同构，页面共用一套渲染）；
* 隔离根 `E:\A-data\_state\console_monitor\ashare\`（只放本模块自己的 `monitor.jsonl` / `monitor_status.json`；
  A 股信号口径本身读 lake 与 `apps\live\data` 台账，**只读**，不写）。

⚠️ 与加密的差别（诚实登记）：A 股**没有**"实时 K 线 dry 引擎"这条路 —— 信号由日更后的
`live run` 产出，盘中要看只能用 `live run --realtime`（预演口径）。所以本骨架的"一轮" =
**读一次信号清单 + 时效判定**，节奏默认 300s 只是"多久刷一次"。

用法：
```powershell
python -m live.monitor --strategy b2_lowvol --once --json
python -m live.monitor --strategy b2_lowvol --interval 300
```
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

# 🔴 铁律 14：GBK 控制台/管道下打印 `⇒`、emoji 会 UnicodeEncodeError 崩（2026-11-09 lead 实测同类）。
#    入口一律 reconfigure，不依赖外部 PYTHONIOENCODING。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

APPS_DIR = Path(__file__).resolve().parent.parent


def _repo_root() -> Path:
    """仓根 —— **唯一来源是 `scripts\\v2\\路径.py::ROOT`**（AGENTS 硬约束 3b：不许在消费点写死盘符）。"""
    try:
        sys.path.insert(0, str(APPS_DIR.parent / "scripts" / "v2"))
        from 路径 import ROOT as root        # noqa: PLC0415
        return Path(root)
    except Exception:                        # noqa: BLE001
        return APPS_DIR.parent


ROOT_DEFAULT = Path(os.environ.get("ADATA_CONSOLE_MONITOR_ROOT") or (_repo_root() / "_state" / "console_monitor"))
ROUND_TIMEOUT_S = 180


def _iso_local() -> str:
    return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S%z")


def isolated_paths(root: Path) -> dict[str, Path]:
    return {"root": root, "jsonl": root / "monitor.jsonl",
            "status": root / "monitor_status.json", "lock": root / "monitor.lock"}


def run_round(*, strategy: str | None, timeout_s: int = ROUND_TIMEOUT_S) -> dict[str, Any]:
    """跑一轮：调 `python -m live signals --json`（只读）→ 组装 record。"""
    py = sys.executable
    cmd = [py, "-m", "live", "signals", "--json"]
    if strategy:
        cmd += ["--strategy", strategy]
    t0 = time.time()
    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    try:
        proc = subprocess.run(cmd, cwd=str(APPS_DIR), env=env, capture_output=True, timeout=timeout_s)
        stdout = proc.stdout.decode("utf-8", "replace")
        stderr = proc.stderr.decode("utf-8", "replace")
        rc = proc.returncode
    except subprocess.TimeoutExpired:
        stdout, stderr, rc = "", "timeout", -9
    ms = int((time.time() - t0) * 1000)
    env_obj = None
    for line in reversed([ln for ln in stdout.splitlines() if ln.strip()]):
        if line.strip().startswith("{"):
            try:
                env_obj = json.loads(line)
                break
            except json.JSONDecodeError:
                continue
    data = (env_obj or {}).get("data") or {}
    valid = data.get("valid") or []
    blocked: list[dict[str, Any]] = []
    if data.get("waterline_ok") is False:
        blocked.append({"code": "WATERLINE_LAG",
                        "why": f"数据水位落后应到日 {data.get('due')} 共 {data.get('waterline_lag_days')} 个交易日"
                               "（日更没跑完）⇒ 有效信号按日历判，水位本身已过期",
                        "symbols": []})
    if rc != 0 or (env_obj or {}).get("ok") is not True:
        blocked.insert(0, {"code": str((env_obj or {}).get("error", {}).get("code") or "SIGNALS_FAILED"),
                           "why": str((env_obj or {}).get("error", {}).get("message")
                                      or stderr.strip().splitlines()[-1:] or "signals 命令失败")[:300],
                           "symbols": []})
    return {
        "schema": 1,
        "ts": _iso_local(),
        "ts_ms": int(time.time() * 1000),
        "engine": "live-signals",
        "market": "ashare",
        "strategy": strategy or "（全部账本）",
        "strategy_arg": strategy,
        "interval": "1d",
        "bar": data.get("due"),
        "ok": bool(rc == 0 and (env_obj or {}).get("ok") is True),
        "code": (env_obj or {}).get("error", {}).get("code"),
        "reason": (env_obj or {}).get("error", {}).get("message"),
        # 目标分组：A 股信号是「标的 + 方向 + 当时建议」，没有权重口径 ⇒ 用 kind 表达
        "targets": {row.get("ts_code"): (row.get("kind") or "signal") for row in valid if row.get("ts_code")},
        "signals": [{"ts_code": row.get("ts_code"), "kind": row.get("kind_cn") or row.get("kind"),
                     "brief": row.get("brief"), "status": row.get("status"), "date": row.get("date"),
                     "book": row.get("strategy")} for row in valid],
        "triggered": len(valid),
        "gross": None,
        "blocked": blocked,
        "due": data.get("due"),
        "latest": data.get("target_latest"),
        "today": data.get("today"),
        "waterline_ok": data.get("waterline_ok"),
        "waterline_lag_days": data.get("waterline_lag_days"),
        "n_valid": data.get("n_valid"),
        "n_stale": data.get("n_stale"),
        "pos_diff": None,
        "pos_diff_why": "骨架版只读信号清单，不做目标↔持仓差额（A 股持仓是台账事实，不在监测里改）",
        "rc": rc,
        "ms": ms,
        "timed_out": rc == -9,
    }


def append_jsonl(path: Path, rec: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")


def write_json_atomic(path: Path, obj: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    os.replace(tmp, path)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="live.monitor",
                                 description="本机 A 股信号监测会话（骨架：只读信号清单 + 时效判定）")
    ap.add_argument("--strategy", default=None, help="账本/策略名（缺省 = 全部账本）")
    ap.add_argument("--interval", type=int, default=300)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--root", default=str(ROOT_DEFAULT / "ashare"))
    ap.add_argument("--timeout", type=int, default=ROUND_TIMEOUT_S)
    a = ap.parse_args(argv)
    paths = isolated_paths(Path(a.root))

    def one() -> dict[str, Any]:
        rec = run_round(strategy=a.strategy, timeout_s=a.timeout)
        append_jsonl(paths["jsonl"], rec)
        status = {}
        try:
            status = json.loads(paths["status"].read_text(encoding="utf-8"))
        except (OSError, ValueError):
            status = {}
        status.update({"schema": 1, "running": not a.once, "pid": os.getpid(), "market": "ashare",
                       "strategy": rec["strategy"], "engine": rec["engine"], "interval": a.interval,
                       "root": a.root, "last_round": {k: rec.get(k) for k in
                                                      ("ts", "bar", "ok", "triggered", "rc", "ms")},
                       "rounds": int(status.get("rounds") or 0) + 1})
        write_json_atomic(paths["status"], status)
        return rec

    if a.once:
        rec = one()
        status = json.loads(paths["status"].read_text(encoding="utf-8"))
        status["running"] = False
        write_json_atomic(paths["status"], status)
        if a.json:
            # 🔴 **envelope 键名**（DEF-20261110-71，2026-11-11）：冻结清单 §1.A 的顶层形态是
            # `{schema, ok, command, data}`。此前发的是 `{schema, ok, record}` —— **既缺
            # `command` 又自造 `record` 顶替 `data`**，通用解析器 `env.get("command")` 拿不到
            # 命令名 ⇒ 日志/回看/复盘按命令名聚合时这条归不了类。
            # `record` 保留为**兼容别名**（同一对象，三个月后删）—— 只加不改，旧消费者不破。
            print(json.dumps({"schema": 1, "ok": rec["ok"], "command": "live monitor",
                              "data": rec, "record": rec}, ensure_ascii=False, default=str))
        else:
            print(f"=== {rec['strategy']} · A股信号 · 应到日 {rec['bar']} · "
                  f"有效 {rec['n_valid']} 条 · {rec['ms']}ms ===")
        return 0 if rec["ok"] else 1

    stop = {"flag": False}

    def _sig(_s, _f):
        stop["flag"] = True

    try:
        import signal
        signal.signal(signal.SIGINT, _sig)
        signal.signal(signal.SIGTERM, _sig)
    except (ValueError, AttributeError):
        pass
    print(f"[monitor] A股监测启动：{a.strategy or '全部账本'} · 每 {a.interval}s", flush=True)
    try:
        while not stop["flag"]:
            t0 = time.time()
            rec = one()
            print(f"[{rec['ts']}] 应到日={rec['bar']} ok={rec['ok']} 有效={rec['n_valid']} "
                  f"rc={rec['rc']} {rec['ms']}ms", flush=True)
            deadline = time.time() + max(0.0, a.interval - (time.time() - t0))
            while not stop["flag"]:
                remain = deadline - time.time()
                if remain <= 0:
                    break
                time.sleep(min(0.5, remain))
    finally:
        status = {}
        try:
            status = json.loads(paths["status"].read_text(encoding="utf-8"))
        except (OSError, ValueError):
            status = {}
        status.update({"running": False, "stopped_at": _iso_local()})
        write_json_atomic(paths["status"], status)
        print("[monitor] 已停止", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
