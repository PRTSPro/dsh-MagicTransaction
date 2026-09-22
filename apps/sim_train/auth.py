"""本地 Web 控制台的访问令牌（安全加固）

只监听回环地址 ≠ 安全：本机任何进程、以及本机浏览器里被打开的任意页面，
都可能往 127.0.0.1:8770 发请求。故 **API 一律要求令牌**：
- 32 位十六进制随机令牌，落在 DATA_DIR/web_token.txt（首次启动自动生成）；
- 候选令牌取三处：X-Sim-Token 头 / Authorization: Bearer / 查询参数 token=；
- hmac.compare_digest 常量时间比较，失败递增延迟（本地暴力破解无性价比）；
- 支持 rotate（须重启服务生效：运行中的服务仍持旧令牌）。

页面本身（GET /）不含任何数据，可无令牌加载；数据全在 /api/* 后面。
"""
import hmac
import os
import secrets
import threading
import time

from .config import DATA_DIR

TOKEN_FILE = DATA_DIR / "web_token.txt"
_LOCK = threading.Lock()
_FAILS = {"n": 0}


def path():
    return TOKEN_FILE


def load_token():
    try:
        t = TOKEN_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return t or None


def ensure_token(rotate=False):
    """取现有令牌；缺失（或 rotate=True）则生成新的并落盘"""
    with _LOCK:
        token = None if rotate else load_token()
        if token:
            return token
        token = secrets.token_hex(16)
        TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = TOKEN_FILE.with_name(TOKEN_FILE.name + ".tmp")
        tmp.write_text(token, encoding="utf-8")
        os.replace(tmp, TOKEN_FILE)
        try:
            os.chmod(TOKEN_FILE, 0o600)
        except OSError:
            pass
        return token


def mask(token):
    if not token:
        return "-"
    return token[:4] + "****" + token[-4:]


def candidate(headers, query_token=None):
    """从请求头 / 查询参数里取候选令牌"""
    if headers:
        v = headers.get("X-Sim-Token")
        if v:
            return v.strip()
        auth = headers.get("Authorization") or ""
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
    return (query_token or "").strip()


def verify(cand, token=None):
    token = token or load_token()
    if not token or not cand:
        return False
    return hmac.compare_digest(str(cand), str(token))


def check(headers, query_token=None, token=None):
    """一次请求的鉴权；失败计数并递增延迟"""
    tok = token or load_token()
    if verify(candidate(headers, query_token), tok):
        _FAILS["n"] = 0
        return True
    with _LOCK:
        _FAILS["n"] += 1
        delay = min(0.05 * _FAILS["n"], 1.0)
    if delay:
        time.sleep(delay)
    return False


# failures() 已摘除（2026-09-22）：无调用者


def url_with_token(host, port, token=None, path="/"):
    tok = token or load_token() or ""
    return "http://%s:%d%s?token=%s" % (host, port, path, tok)
