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

🔴 内存硬闸（2026-11-24 整机崩溃事故后加，见 mem_guard.py docstring）：
   serve 进程一起来就套 Windows Job Object 提交内存上限（默认单进程 4 GB / 整个 job 8 GB），
   **agent 派生的所有脚本自动继承** ⇒ 谁再写个 12 GB 的探索脚本，是脚本自己 MemoryError，
   机器活着。另在 `wait()` 里每 5 秒采样 commit（页文件）使用率，连续 3 次越界就 interrupt
   该轮、返回 `memkill` 状态（不杀 serve、不毁整批）。
   实测对照：2026-11-24 11:16 的 `_fast_r5.py` 要 9.22 GiB、15:46 的 `_explore.py` 吃到
   提交 21.7 GB —— 两次都超出物理内存，若当时有这道闸，脚本会被拦住而不会拖垮整机。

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
DEFAULT_EXE = str(Path.home() / "AppData" / "Roaming" / "npm" / "opencode.cmd")
DONE_TYPES = ("session.execution.succeeded", "session.execution.failed",
              "session.execution.interrupted")
_SRV = None                                                # 模块级常驻单例

# ---------------------------------------------------------------- 内存硬闸参数
# 2026-11-24 整机崩溃事故（commit 耗尽）后加的防线，口径见 mem_guard.py。
MEM_PER_PROCESS_MB = int(os.environ.get("ADATA_RESEARCH_MEM_PER_PROC_MB", "4096"))
MEM_JOB_MB = int(os.environ.get("ADATA_RESEARCH_MEM_JOB_MB", "8192"))
MEM_PROBE_SEC = float(os.environ.get("ADATA_RESEARCH_MEM_PROBE_SEC", "5"))
MEM_KILL_STREAK = int(os.environ.get("ADATA_RESEARCH_MEM_KILL_STREAK", "3"))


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
        self.mem_log: list[dict] = []                     # 内存软闸采样历史（归因用）
        self.mem_guard: object | None = None
        self.mem_guard_info = ""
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
        # 🔴 内存硬闸：serve 一落地就套 Job Object（子孙继承），赶在 agent 干活之前。
        self.mem_guard: object | None = None
        self.mem_guard_info = ""
        try:
            import mem_guard as _mg
            g = _mg.JobGuard(per_process_mb=MEM_PER_PROCESS_MB, job_mb=MEM_JOB_MB,
                             name=f"adata_research_serve_{self.pid}")
            attached, why = g.attach(self.pid)
            if attached:
                self.mem_guard = g
                self.mem_guard_info = why
            else:
                g.close()
                self.mem_guard_info = f"⚠️ 硬闸未生效：{why}"
        except Exception as e:                             # noqa: BLE001
            self.mem_guard_info = f"⚠️ 硬闸未生效：{type(e).__name__}: {e}"
        print(f"[serve_bridge] {self.mem_guard_info}", flush=True)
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
        """等本 session 的 execution 完成事件；超时返回 (None, 已收集片段)。

        🔴 内存软闸（2026-11-24 崩溃事故后加）：每 `MEM_PROBE_SEC` 秒采样一次 commit
        （页文件）使用率，连续 `MEM_KILL_STREAK` 次越界 ⇒ interrupt 该轮并返回
        `memkill:<原因>`。只 interrupt session、**不杀 serve**（保住复用），也不毁整批
        —— 已交的 factor_rN.py 仍由主循环照评。采样历史留在 `self.mem_log` 供事后归因。
        """
        deadline = time.time() + timeout
        next_probe = time.time() + MEM_PROBE_SEC
        streak = 0
        while time.time() < deadline:
            with self._lock:
                seg = self.events[start:]
            for ev in seg:
                if (ev.get("data", {}).get("sessionID") == sid
                        and ev.get("type") in DONE_TYPES):
                    return ev["type"], seg
            if self._sse_err:
                return "sse_error:" + self._sse_err, seg
            now = time.time()
            if now >= next_probe:
                next_probe = now + MEM_PROBE_SEC
                ok, why, snap = True, "", {}
                try:
                    import mem_guard as _mg
                    snap = _mg.commit_snapshot()
                    ok, why = _mg.runtime_ok(snap)
                except Exception as e:                     # noqa: BLE001
                    why = f"采样失败 {type(e).__name__}: {e}"
                self.mem_log.append({"ts": round(now, 1), "ok": ok, "why": why,
                                     **{k: round(v, 2) for k, v in snap.items()}})
                if not ok and snap:
                    streak += 1
                    if streak >= MEM_KILL_STREAK:
                        print(f"[serve_bridge] ⚠️ 内存软闸触发（连续 {streak} 次）：{why}"
                              f" ⇒ interrupt 该轮（不杀 serve）", flush=True)
                        self.interrupt(sid)
                        return f"memkill:{why}", seg
                elif ok:
                    streak = 0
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
        elif done.startswith("memkill:"):
            # 内存软闸：机器快被撑爆 ⇒ 停这一轮（不杀 serve）。已交的 factor 仍会被照评。
            status, error, rc = "memkill", f"内存软闸中断：{done[len('memkill:'):]}", 137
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
    # 内存账：硬闸配置 + 本轮采样历史，落 run 目录供事后归因（崩溃复盘就靠这个）。
    try:
        rec = {"round": r, "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
               "hard_guard": srv.mem_guard_info if srv else "",
               "hard_guard_active": bool(srv and srv.mem_guard),
               "per_process_mb": MEM_PER_PROCESS_MB, "job_mb": MEM_JOB_MB,
               "samples": (srv.mem_log if srv else [])}
        with (run / "mem_guard.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:                                      # noqa: BLE001
        pass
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

    # 5) 内存软闸判据（注入假快照，能变红）：剩余 commit / 使用率越界必须判 False
    import mem_guard as _mg
    cases = [
        ("commit 快用完（剩余 1 GB）", {"commit_avail_gb": 1.0, "commit_used_pct": 97.0,
                                        "commit_limit_gb": 34.9}, False),
        ("commit 使用率超 85%", {"commit_avail_gb": 8.0, "commit_used_pct": 86.0,
                                 "commit_limit_gb": 34.9}, False),
        ("健康（剩余 16 GB / 52%）", {"commit_avail_gb": 16.0, "commit_used_pct": 52.0,
                                      "commit_limit_gb": 34.9}, True),
        ("恰好等于阈值 4.0 GB / 85%", {"commit_avail_gb": 4.0, "commit_used_pct": 85.0,
                                       "commit_limit_gb": 34.9}, True),
    ]
    for label, snap, want in cases:
        got, why = _mg.runtime_ok(snap)
        assert got == want, f"内存软闸[{label}] 判成 {got}（应 {want}，原因 {why or '无'}）"
        print(f"  [mem] {label} ⇒ {'放行' if got else '拦下 ✓'}")
    print("SELFTEST OK: serve→legacy 协议对拍 + 内存软闸判据全绿"
          "（两栈判据零改、读数逐位一致）")
    return 0


def probe_guard() -> int:
    """起一次真 serve，验证 Job Object 硬闸**真的套上了**（不调 LLM、不花钱）。

    这是唯一能证明硬限生效的判据：`mem_guard_info` 必须含「已套提交内存上限」且
    `mem_guard` 非空。若报「硬闸未生效」（多半是当前进程已在别人的 job 里、系统不支持
    嵌套），必须当场看见 —— 不能等到出事才发现闸没关。
    """
    srv = get_server()
    try:
        active = bool(srv.mem_guard)
        print(f"serve pid={srv.pid}")
        print(f"硬闸：{'✓ 生效' if active else '✗ 未生效'} — {srv.mem_guard_info}")
        if not active:
            print("   处置：① 确认本机 Windows 8+（嵌套 job 支持）② 或把 driver 直接跑在"
                  "非 job 环境（计划任务/裸 cmd）③ 软闸与 TASK_TMPL 纪律仍在，但不是硬限")
        return 0 if active else 1
    finally:
        close_server()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="OpenCode 常驻 serve 桥接自检")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--probe-guard", action="store_true",
                    help="起一次真 serve 验证 Job Object 硬闸真套上了（不调 LLM、不花钱）")
    a = ap.parse_args()
    sys.exit(probe_guard() if a.probe_guard else self_test())
