# -*- coding: utf-8 -*-
"""研究工场 · OpenCode 常驻 serve 桥接（native_driver / ts_native_driver 共用）。

背景（2026-11-24 老板令）：原生栈每轮 `opencode run` 冷启独立 CLI（每轮 +320MB、
反复启动），改成**常驻一个 opencode serve 进程、每轮新建 session 复用它的 v2 API**；
认知层形态换了，但 oracle / oos_gate / native_verify / eval_core / 三条合格线**一律不动**。

为何能判据零改（本机探测实证，2026-11-24）：
  - serve 的 token/cost 落在 SSE `session.step.ended` 的 `data.tokens` / `data.cost`
    （`session.usage.updated` 是累计值，不用它）；
  - 本桥接把该事件转写成 legacy 的 `{"type":"step_finish","part":{tokens,cost}}` 行、
    工具事件转写成 `{"type":"tool_use"}` 行，写进 r{r}_stdout.jsonl；
  - 两个 driver 的 `_summarize_events` 一字不改即可读出同样的 usage（self_test 用
    真实探测值做逐位对拍，分别喂给两栈的 summarizer）。

🔴 兼容铁律：
  1. 每行用**紧凑 JSON**（separators=(",", ":")）—— `_summarize_events` 用
     `'"status":"error"' in line.lower()` 字面匹配计 rate，带空格会漏判。
  2. `serve_round()` 返回结构与 legacy `_call_agent` 完全一致
     `{status,exit_code,elapsed,out,err,error,pid}`，主循环零改。
  3. 启动失败 / 上下文拿不到 = fail-closed（抛错或标 error），**绝不静默降级**到冷启。
  4. 常驻单例 + atexit 关闭；单轮超时只 interrupt 该 session、不杀 serve（保住复用），
     不毁整批的既有语义不变。

用法：driver 内 `from serve_bridge import serve_round, close_server`（APP 目录已在 sys.path）。
自检：`python serve_bridge.py --self-test`（纯假事件，不启动 serve、不花钱）。
"""
from __future__ import annotations

import argparse
import atexit
import base64
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

try:
    import requests
except ImportError:                                       # pragma: no cover
    requests = None

SERVE_ARGS = ["serve", "--port", "0", "--hostname", "127.0.0.1"]
DEFAULT_EXE = r"C:\Users/<user>\AppData\Roaming\npm\opencode.cmd"
DONE_TYPES = ("session.execution.succeeded", "session.execution.failed",
              "session.execution.interrupted")
_SRV = None                                                # 模块级常驻单例


def _resolve_exe(exe: str) -> list[str]:
    """Windows .cmd 不能直接 Popen；优先推导底层 exe（探测验证过的路径），否则走 cmd.exe 垫片。"""
    p = Path(exe)
    if p.suffix.lower() == ".cmd":
        real = p.parent / "node_modules" / "@opencode" / "cli" / "bin" / "opencode.exe"
        if real.exists():
            return [str(real), *SERVE_ARGS]
        return ["cmd.exe", "/d", "/v:off", "/s", "/c", f'"{exe}" ' + " ".join(SERVE_ARGS)]
    return [exe, *SERVE_ARGS]


def _split_model(model: str) -> dict:
    """`provider/id` → {providerID,id}；无斜杠时用 opencode-go 默认 provider。"""
    if "/" in model:
        provider, mid = model.split("/", 1)
    else:
        provider, mid = "opencode-go", model
    return {"providerID": provider, "id": mid}


def _compact(row: dict) -> str:
    return json.dumps(row, ensure_ascii=False, separators=(",", ":"))


class ServeServer:
    """常驻 opencode serve 进程 + 单个长连接 SSE 订阅（按 sessionID 分发，无线程泄漏）。"""

    def __init__(self, exe: str, startup_timeout: int = 40):
        if requests is None:
            raise RuntimeError("serve_bridge 需要 requests（用 E:\\A-data\\.venv 解释器）")
        self.exe = exe
        self.headers: dict[str, str] = {}
        self.base = ""
        self.pid: int | None = None
        self.proc: subprocess.Popen | None = None
        self.http = requests.Session()
        self.http.trust_env = False                       # 本机代理环境变量不可用
        self.events: list[dict] = []
        self._lock = threading.Lock()
        self._sse_stop = threading.Event()
        self._sse_err: str | None = None
        self._start(startup_timeout)

    def _start(self, startup_timeout: int) -> None:
        args = _resolve_exe(self.exe)
        self.proc = subprocess.Popen(
            args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        self.pid = self.proc.pid
        deadline = time.time() + startup_timeout
        while time.time() < deadline:
            line = self.proc.stdout.readline().decode("utf-8", "replace").strip()
            if not line:
                time.sleep(0.1)
                continue
            m = re.search(r"(http://127\.0\.0\.1:\d+)", line)
            if m and "listen" in line.lower():
                self.base = m.group(1)
            m2 = re.search(r"server password (\S+)", line)
            if m2:
                token = m2.group(1)
                self.headers = {"authorization": "Basic " + base64.b64encode(
                    f"opencode:{token}".encode()).decode()}
            if self.base and self.headers:
                break
        if not (self.base and self.headers):
            self.close()
            raise RuntimeError(f"opencode serve 启动失败（{startup_timeout}s 内未拿到 url/password）")

        # 订阅一次，全程共享（插件同构）；先确认连上再对外服务。
        t = threading.Thread(target=self._sse_loop, daemon=True)
        t.start()
        deadline = time.time() + 10
        while time.time() < deadline:
            with self._lock:
                if any(e.get("type") == "server.connected" for e in self.events):
                    break
            if self._sse_err:
                self.close()
                raise RuntimeError(f"opencode serve SSE 订阅失败：{self._sse_err}")
            time.sleep(0.1)

    def _sse_loop(self) -> None:
        try:
            resp = self.http.get(self.base + "/api/event",
                                 headers={**self.headers, "accept": "text/event-stream"},
                                 stream=True, timeout=(10, None))
            for chunk in resp.iter_lines():
                if self._sse_stop.is_set():
                    break
                if chunk and chunk.startswith(b"data:"):
                    try:
                        ev = json.loads(chunk[5:].decode("utf-8", "replace").strip())
                    except Exception:                     # noqa: BLE001
                        continue
                    with self._lock:
                        self.events.append(ev)
        except Exception as e:                             # noqa: BLE001
            self._sse_err = repr(e)

    def create_session(self, cwd: Path, model: str) -> str:
        r = self.http.post(self.base + "/api/session", headers=self.headers,
                           json={"title": "research-lab",
                                 "location": {"directory": str(cwd)},
                                 "model": _split_model(model)},
                           timeout=30)
        if r.status_code != 200:
            raise RuntimeError(f"POST /api/session rc={r.status_code}: {r.text[:300]}")
        sid = (r.json().get("data") or {}).get("id")
        if not sid:
            raise RuntimeError(f"POST /api/session 无 session id: {r.text[:300]}")
        return sid

    def prompt(self, sid: str, text: str) -> None:
        r = self.http.post(self.base + f"/api/session/{sid}/prompt", headers=self.headers,
                           json={"text": text}, timeout=60)
        if r.status_code != 200:
            raise RuntimeError(f"POST /api/session/:id/prompt rc={r.status_code}: {r.text[:300]}")

    def interrupt(self, sid: str) -> None:
        try:
            self.http.post(self.base + f"/api/session/{sid}/interrupt",
                           headers=self.headers, timeout=10)
        except Exception:                                  # noqa: BLE001
            pass

    def index(self) -> int:
        with self._lock:
            return len(self.events)

    def wait(self, sid: str, start: int, timeout: int) -> tuple[str | None, list[dict]]:
        """等本 session 的 execution 完成事件；超时返回 (None, 已收集片段)。"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            with self._lock:
                seg = self.events[start:]
            for ev in seg:
                if (ev.get("data", {}).get("sessionID") == sid
                        and ev.get("type") in DONE_TYPES):
                    return ev["type"], seg
            if self._sse_err:
                return "sse_error:" + self._sse_err, seg
            time.sleep(0.2)
        return None, self.events[start:]

    def close(self) -> None:
        self._sse_stop.set()
        if self.proc and self.proc.poll() is None:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(self.pid), "/T", "/F"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                import signal
                try:
                    os.killpg(self.pid, signal.SIGKILL)
                except Exception:                          # noqa: BLE001
                    pass
        self.http.close()


def get_server(exe: str | None = None, startup_timeout: int = 40) -> ServeServer:
    global _SRV
    if _SRV is None:
        _SRV = ServeServer(exe or os.environ.get("ADATA_OPENCODE_CMD", DEFAULT_EXE),
                           startup_timeout)
    return _SRV


def close_server() -> None:
    global _SRV
    if _SRV is not None:
        _SRV.close()
        _SRV = None


atexit.register(close_server)


def _to_legacy(ev: dict) -> list[dict]:
    """serve SSE 事件 → legacy JSONL 行（紧凑格式，判据零改）。"""
    t = ev.get("type", "")
    d = ev.get("data", {}) or {}
    out: list[dict] = []
    if t == "session.step.ended":
        out.append({"type": "step_finish",
                    "part": {"tokens": d.get("tokens", {}) or {},
                             "cost": d.get("cost", 0) or 0}})
    elif t in ("session.tool.input.started", "session.tool.use") or (
            t.startswith("session.tool.") and t.endswith(".started")):
        out.append({"type": "tool_use"})
    elif t in DONE_TYPES and t != "session.execution.succeeded":
        blob = json.dumps(d, ensure_ascii=False).lower()
        # 免费额度/限流：判据靠 `"status":"error"` + "rate" 字面计数，转写必须带全。
        if any(k in blob for k in ("rate", "limit", "额度", "usage")):
            out.append({"type": "step_finish", "status": "error",
                        "part": {"tokens": {}, "cost": 0}, "rate": True})
    return out


def serve_round(prompt: str, run: Path, r: int, model: str,
                timeout: int, exe: str | None = None) -> dict:
    """一轮 agent，返回与 legacy _call_agent 完全一致的结构（主循环零改）。"""
    run = Path(run)
    events_dir = run / "events"
    events_dir.mkdir(exist_ok=True)
    out = events_dir / f"r{r}_stdout.jsonl"
    err = events_dir / f"r{r}_stderr.txt"
    t0 = time.time()
    status, error, rc = "completed", None, 0
    srv = None
    sid = None
    try:
        srv = get_server(exe)
        sid = srv.create_session(run, model)
        start = srv.index()
        srv.prompt(sid, prompt)
        done, seg = srv.wait(sid, start, timeout)
        if done is None:
            status, error, rc = "timeout", f"agent timeout after {timeout}s", 124
            srv.interrupt(sid)
        elif done != "session.execution.succeeded":
            status, error, rc = "failed", f"serve event: {done}", 1
    except Exception as e:                                 # noqa: BLE001
        status, error, rc = "error", f"{type(e).__name__}: {e}", 1

    rows: list[dict] = []
    for ev in (seg if "seg" in locals() else []):
        if (ev.get("data", {}) or {}).get("sessionID") != sid:
            continue
        rows.extend(_to_legacy(ev))
    with out.open("w", encoding="utf-8") as fh:            # 紧凑行，判据字面匹配成立
        for row in rows:
            fh.write(_compact(row) + "\n")
    err.write_text(error or "", encoding="utf-8")
    return {"status": status, "exit_code": rc, "elapsed": time.time() - t0,
            "out": out, "err": err, "error": error,
            "pid": srv.pid if srv else None}


# ---------------------------------------------------------------- self_test
# 可证伪协议对拍：用 2026-11-24 探测的真实 tokens 值，验证转写行喂给
# 两个 driver 未改动的 _summarize_events 后逐位相等。纯假事件，不启动 serve。
_PROBE_TOKENS = {"input": 25440, "output": 5, "reasoning": 18,
                 "cache": {"read": 3328, "write": 0}}
_PROBE_COST = 0


def _summarize_rows(summarizer, rows: list[dict]) -> dict:
    import tempfile
    with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False,
                                     encoding="utf-8") as fh:
        for row in rows:
            fh.write(_compact(row) + "\n")
        p = Path(fh.name)
    try:
        return summarizer(p)
    finally:
        p.unlink(missing_ok=True)


def self_test() -> int:
    root = Path(__file__).resolve().parents[2]
    import importlib.util

    def load(name: str, path: Path):
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    drivers = [
        ("native", load("_sb_nd", root / "apps" / "research_lab" / "native_driver.py")),
        ("ts", load("_sb_ts", root / "apps" / "research_lab" / "ts" / "ts_native_driver.py")),
    ]
    # 1) step.ended 转写 → 两个 summarizer 都读出探测真值，逐键相等
    rows = _to_legacy({"type": "session.step.ended",
                       "data": {"sessionID": "s1", "tokens": _PROBE_TOKENS,
                                "cost": _PROBE_COST}})
    assert rows and rows[0]["type"] == "step_finish", "step.ended 未转写成 step_finish"
    expect = {"input": 25440, "output": 5, "reasoning": 18, "cache_read": 3328,
              "cost": 0.0, "steps": 1}
    for name, mod in drivers:
        got = _summarize_rows(mod._summarize_events, rows)
        for k, v in expect.items():
            assert got.get(k) == v, f"{name} summarizer {k}: {got.get(k)} != {v}"
        print(f"  [{name}] step.ended→step_finish 逐位对拍 OK")

    # 2) 工具事件 → tool_use
    assert _to_legacy({"type": "session.tool.input.started",
                       "data": {"sessionID": "s1"}}) == [{"type": "tool_use"}]
    for name, mod in drivers:
        got = _summarize_rows(mod._summarize_events, [{"type": "tool_use"}])
        assert got["tools"] == 1, f"{name} tool 计数 {got['tools']} != 1"
        print(f"  [{name}] tool.input.started→tool_use OK")

    # 3) rate-limit error 转写 → summmarizer 的 rate 字面匹配命中（紧凑 JSON 关键）
    rate_rows = _to_legacy({"type": "session.execution.failed",
                            "data": {"sessionID": "s1", "error": "Free usage limit reached"}})
    assert rate_rows and rate_rows[0].get("rate"), "limit 事件未转写成 rate 行"
    for name, mod in drivers:
        got = _summarize_rows(mod._summarize_events, rate_rows)
        assert got["rate"] >= 1, f"{name} rate 未命中（检查紧凑 JSON separators）"
        print(f"  [{name}] rate-limit 字面匹配 OK")

    # 4) 成功完成事件不产生伪 error 行
    assert _to_legacy({"type": "session.execution.succeeded",
                       "data": {"sessionID": "s1"}}) == []
    print("SELFTEST OK: serve→legacy 协议对拍全绿（两栈判据零改、读数逐位一致）")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="OpenCode 常驻 serve 桥接自检")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    sys.exit(self_test() if a.self_test else self_test())
