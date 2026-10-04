# -*- coding: utf-8 -*-
"""serve 双实现 HTTP 互验黄金生成器（S2）：用 Python serve 采集固定请求集 -> expect/web_http.json。
Rust 侧 tests/web_contract.rs 回放同一请求集、按同一规则归一后逐条比对。
归一：字符串内 ISO 时间 -> ""；时间类字段 -> ""；waited_s -> 0.0；JSON 体按键序整体归一；非 JSON 体原样存文本。
用法：E:/A-data/.venv/Scripts/python.exe tests/gen_web_cases.py
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

FX = Path("E:/A-data/apps/sim_train_rs/tests/fixtures")
SEED = FX / "seed"
WORK = FX / "work"
EXPECT = FX / "expect"
APPS = Path("E:/A-data/apps")
PY = sys.executable
TOKEN = "0123456789abcdef0123456789abcdef"
TS_RE = re.compile("r\"\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}\"")
TIME_KEYS = {"updated_at", "created_at", "finished_at", "ts"}


def C(name, method, path, body=None, headers=()):
    return {"name": name, "method": method, "path": path,
            "body": body, "headers": [list(h) for h in headers]}


H_TOKEN = (("X-Sim-Token", TOKEN),)
H_BEARER = (("Authorization", "Bearer " + TOKEN),)

# 阶段 1（--no-auth）：静态页 / 状态 / 台账 / 命令 / 冲突 / 错误 全路由覆盖
PHASE1 = [
    C("page_root", "GET", "/"),
    C("page_index", "GET", "/index.html"),
    C("favicon", "GET", "/favicon.ico"),
    C("state_current", "GET", "/api/state"),
    C("state_named", "GET", "/api/state?session=seed_eng"),
    C("state_missing", "GET", "/api/state?session=nope"),
    C("journal_limit", "GET", "/api/journal?limit=3"),
    C("journal_since_seq", "GET", "/api/journal?since_seq=0&limit=2"),
    C("whoami", "GET", "/api/whoami"),
    C("cmd_status", "POST", "/api/cmd", json.dumps({"cmd": "st", "session": "seed_eng"})),
    C("cmd_next", "POST", "/api/cmd", json.dumps({"cmd": "n", "session": "seed_eng"})),
    C("cmd_conflict", "POST", "/api/cmd", json.dumps({"cmd": "st", "session": "seed_eng", "rev": 1})),
    C("cmd_bad", "POST", "/api/cmd", json.dumps({"cmd": "zzz", "session": "seed_eng"})),
    C("cmd_no_session", "POST", "/api/cmd", json.dumps({"cmd": "st"})),
    C("select_ok", "POST", "/api/select", json.dumps({"name": "seed_eng"})),
    C("state_after_select", "GET", "/api/state"),
    C("select_missing", "POST", "/api/select", json.dumps({"name": "nope"})),
    # select_no_name 见 KNOWN_PY_DEFECT：Python 侧直接断连，不进黄金
    C("not_found_path", "GET", "/nope"),
    C("options_preflight", "OPTIONS", "/api/state"),
    C("journal_actor", "GET", "/api/journal?actor=user&limit=2"),
]

# 阶段 2（鉴权开）：三候选令牌 + 401 + whoami
PHASE2 = [
    C("auth_missing", "GET", "/api/state"),
    C("auth_query_ok", "GET", "/api/state?token=" + TOKEN),
    C("auth_header_ok", "GET", "/api/state", None, H_TOKEN),
    C("auth_bearer_ok", "GET", "/api/journal?limit=1", None, H_BEARER),
    C("auth_bad", "GET", "/api/state?token=deadbeefdeadbeef"),
    C("auth_whoami", "GET", "/api/whoami", None, H_TOKEN),
    C("auth_cmd_ok", "POST", "/api/cmd", json.dumps({"cmd": "st"}), H_TOKEN),
]


# 已知 Python 侧缺陷（不进黄金）：POST /api/select {} -> do_POST 未判空 ->
#   session._safe(None) AttributeError -> 连接被直接关闭、无任何响应体。
# Rust 侧行为 = 200 + {"ok":false,"error":{"code":"bad_args","message":"select 缺少 name"}}，
# 由 tests/web_contract.rs 单列断言「必须给出可解析错误信封」（比 Python 更稳，保留）。
KNOWN_PY_DEFECT = ["POST /api/select {}"]


def norm(o):
    if isinstance(o, dict):
        out = {}
        for k, v in o.items():
            if k == "waited_s":
                out[k] = 0.0
            elif k in TIME_KEYS:
                out[k] = ""
            elif isinstance(v, str):
                out[k] = "" if TS_RE.fullmatch(v) else v
            else:
                out[k] = norm(v)
        return out
    if isinstance(o, list):
        return [norm(x) for x in o]
    if isinstance(o, str):
        return "" if TS_RE.fullmatch(o) else o
    return o


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def wait_port(port, timeout=25.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with socket.create_connection(("127.0.0.1", port), 0.5):
                return True
        except OSError:
            time.sleep(0.15)
    raise SystemExit("port %d not listening in %.0fs" % (port, timeout))


def start(data, port, extra, logpath):
    env = dict(os.environ)
    env["SIM_TRAIN_DATA"] = str(data)
    env["PYTHONIOENCODING"] = "utf-8"
    log = open(str(logpath), "wb")
    cmd = [PY, "-X", "utf8", "-u", "-m", "sim_train", "serve", "--port", str(port), *extra]
    proc = subprocess.Popen(cmd, cwd=str(APPS), env=env, stdout=log, stderr=subprocess.STDOUT)
    wait_port(port)
    return proc


def one(port, case):
    req = urllib.request.Request("http://127.0.0.1:%d%s" % (port, case["path"]), method=case["method"])
    if case["body"] is not None:
        req.data = case["body"].encode("utf-8")
        req.add_header("Content-Type", "application/json")
    for k, v in case["headers"]:
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception:  # Python 未捕获异常 -> 直接断连：记 closed，不中断采集
        return 0, b""


def record(case, status, raw):
    rec = {"name": case["name"], "method": case["method"], "path": case["path"],
           "body": case["body"], "headers": case["headers"], "status": status,
           "closed": status == 0}
    text = raw.decode("utf-8", "replace")
    try:
        rec["json"] = norm(json.loads(text))
        rec["text"] = None
    except ValueError:
        rec["json"] = None
        rec["text"] = text
    return rec


def run_phase(tag, cases, use_auth):
    data = WORK / ("web_" + tag)
    shutil.rmtree(str(data), ignore_errors=True)
    shutil.copytree(str(SEED), str(data))
    # 两侧都预写令牌：no-auth 阶段 whoami 掩码才可比
    (data / "web_token.txt").write_text(TOKEN, encoding="utf-8")
    port = free_port()
    proc = start(data, port, [] if use_auth else ["--no-auth"], WORK / ("web_%s.log" % tag))
    recs = []
    try:
        for case in cases:
            status, raw = one(port, case)
            recs.append(record(case, status, raw))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
    print("phase %s: %d cases" % (tag, len(recs)))
    return recs


def main():
    WORK.mkdir(parents=True, exist_ok=True)
    EXPECT.mkdir(parents=True, exist_ok=True)
    out = {"token": TOKEN,
           "phases": [{"tag": "noauth", "use_auth": False, "cases": run_phase("noauth", PHASE1, False)},
                      {"tag": "auth", "use_auth": True, "cases": run_phase("auth", PHASE2, True)}]}
    p = EXPECT / "web_http.json"
    p.write_text(json.dumps(out, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
                 encoding="utf-8", newline="\n")
    print("golden:", p, p.stat().st_size, "bytes")


if __name__ == "__main__":
    main()