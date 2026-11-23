"""研究工场 · LLM 网关垫片（stdlib，无第三方依赖）。

存在理由（实测）：OpenCode Go 端点要求每个请求带 `x-opencode-session` 头，否则
`400 Request is missing x-opencode-session and cannot be routed efficiently`；
而 rdagent → LiteLLM 这条链不提供注入自定义请求头的位置（`LiteLLMSettings` 无 `extra_headers`）。
另外**必须带 UA**：不带时上游会返回劣化输出（实测 `{"ok":#true}`）。

做法：本地 127.0.0.1 起一个最小反向代理，补 `User-Agent` + `x-opencode-session`，
并把每次调用的 usage（含 `opencode.allowance` / `opencode.list_cost`）记成 JSONL ——
这份账本就是「研究工场」的预算闸（J2）原始数据。

环境变量：
  OPENAI_API_KEY   必填（OpenCode Go 订阅 key，运行期注入，不落仓库）
  OC_TARGET_BASE   上游 base，默认 https://opencode.ai/inference/go/v1
  OC_SESSION       会话 id（同一次研究任务共用一个，便于上游做路由/限流）
  OC_SHIM_PORT     监听端口，默认 8791
  OC_LEDGER        JSONL 账本路径，默认 ./llm_calls.jsonl
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TARGET = os.environ.get("OC_TARGET_BASE", "https://opencode.ai/inference/go/v1").rstrip("/")
KEY = os.environ.get("OPENAI_API_KEY", "")
SESSION = os.environ.get("OC_SESSION", "adata-research-lab-" + uuid.uuid4().hex[:12])
PORT = int(os.environ.get("OC_SHIM_PORT", "8791"))
LEDGER = os.environ.get("OC_LEDGER", os.path.join(os.getcwd(), "llm_calls.jsonl"))


def record(rec: dict) -> None:
    rec["ts"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    rec["session"] = SESSION
    with open(LEDGER, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "adata-llm-shim/0.1"

    def log_message(self, fmt: str, *args) -> None:  # 降噪
        sys.stderr.write("[shim] " + fmt % args + "\n")

    def _upstream(self, method: str, raw: bytes | None):
        # 客户端 base 带了 /v1，TARGET 也以 /v1 结尾 ⇒ 去掉重复的一段，否则上游 404
        path = self.path
        if TARGET.endswith("/v1") and path.startswith("/v1"):
            path = path[3:]
        url = TARGET + path
        req = urllib.request.Request(url, data=raw, method=method)
        req.add_header("Content-Type", "application/json")
        req.add_header("Authorization", "Bearer " + KEY)
        req.add_header("User-Agent", "adata-research-lab/0.1")
        req.add_header("x-opencode-session", SESSION)
        return urllib.request.urlopen(req, timeout=900)

    def _relay_error(self, code: int, body: bytes, started: float, path: str) -> None:
        record({"path": path, "http": code, "ok": False, "sec": round(time.time() - started, 2),
                "err": body[:800].decode("utf-8", "replace")})
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self._handle("GET", None)

    def do_POST(self) -> None:
        n = int(self.headers.get("Content-Length") or 0)
        self._handle("POST", self.rfile.read(n) if n else b"")

    def _handle(self, method: str, raw: bytes | None) -> None:
        started = time.time()
        try:
            resp = self._upstream(method, raw)
        except urllib.error.HTTPError as e:
            self._relay_error(e.code, e.read(), started, self.path)
            return
        except Exception as e:  # noqa: BLE001
            self._relay_error(502, json.dumps({"error": repr(e)}).encode(), started, self.path)
            return

        ctype = resp.headers.get("Content-Type", "application/json")
        self.send_response(resp.status)
        self.send_header("Content-Type", ctype)
        if "text/event-stream" in ctype:
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            tail = b""
            total = 0
            while True:
                chunk = resp.read(4096)
                if not chunk:
                    break
                total += len(chunk)
                tail = (tail + chunk)[-8192:]
                self.wfile.write(f"{len(chunk):x}".encode() + b"\r\n" + chunk + b"\r\n")
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
            usage = _extract_usage(tail)
            record({"path": self.path, "http": resp.status, "ok": True, "stream": True,
                    "sec": round(time.time() - started, 2), "bytes": total, "usage": usage})
            return

        body = resp.read()
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        try:
            payload = json.loads(body)
        except Exception:  # noqa: BLE001
            payload = {}
        usage = payload.get("usage") if isinstance(payload, dict) else None
        record({"path": self.path, "http": resp.status, "ok": True, "stream": False,
                "sec": round(time.time() - started, 2), "bytes": len(body), "usage": usage,
                "model": payload.get("model") if isinstance(payload, dict) else None})


def _extract_usage(buf: bytes) -> dict | None:
    for line in reversed(buf.split(b"\n")):
        line = line.strip()
        if line.startswith(b"data: ") and b'"usage"' in line:
            try:
                return json.loads(line[6:]).get("usage")
            except Exception:  # noqa: BLE001
                continue
    return None


def main() -> None:
    if not KEY:
        raise SystemExit("OPENAI_API_KEY 未设置")
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"[shim] listening 127.0.0.1:{PORT} -> {TARGET}  session={SESSION}  ledger={LEDGER}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
