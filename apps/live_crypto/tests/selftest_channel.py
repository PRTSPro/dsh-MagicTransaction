# -*- coding: utf-8 -*-
r"""**离线自测**（禁联网）：签名 / 时间窗 / 幂等 / 错误码 / 限频 / 过滤器 / 对账。

跑法：`E:\A-data\.venv\Scripts\python.exe 工作区\加密实盘通道_20261023\selftest.py`

## 纪律（为什么这么写）

1. **不打真接口**：所有 HTTP 走注入的 `FakeSession`（记录 method/url/body，按脚本回放）。
   唯一的"外部真值"是**官方文档里的已知向量**（写死在常量里，带链接）。
2. **不"调自己验证自己"**：签名有**三路**互验 ——
   ① 生产实现 `binance_um.sign_payload()`（`hmac.new`）；
   ② 自测里另写一份**手搓 ipad/opad + hashlib.sha256** 的独立实现（不用 `hmac` 模块）；
   ③ 官方文档给出的已知向量（`3c66…`、`f9d0…`）。
   三者必须同时一致，否则判 FAIL。
3. **判据必须能变红**：每个用例都断言"差异被逐类判出且不误报"；
   对账的 6 类差异**每类单独一例**，并在同一份"干净基线"上验证零误报。
4. 不触碰全局共享状态：`ban_guard=False`（避免读/写 `_state\加密\weight_ban.json`），
   `throttle=False`（避免真等令牌桶）。**429/418 全局退避路径因此不在本自测覆盖内**，
   见文末「未覆盖」清单。
"""
from __future__ import annotations

import hashlib
import json
import random
import secrets
import string
import sys
import time
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))          # apps/live_crypto（包目录）⇒ import binance_um 成立

import binance_um as um                                # noqa: E402
import reconcile as rc                                 # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:                                      # pragma: no cover
    pass

# ---------------------------------------------------------------- 断言框架

PASS = 0
FAIL = 0
FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"PASS  {name}")
    else:
        FAIL += 1
        FAILED.append(name)
        print(f"FAIL  {name}   {detail}")


def check_eq(name: str, got, want, detail: str = "") -> None:
    check(name, got == want, f"got={got!r} want={want!r} {detail}")


def check_raises(name: str, exc, fn, *, contains: str | None = None) -> BaseException | None:
    try:
        fn()
    except exc as e:
        if contains and contains not in str(e):
            check(name, False, f"异常消息缺 {contains!r}：{e}")
            return e
        check(name, True)
        return e
    except BaseException as e:                          # noqa: BLE001
        check(name, False, f"抛了 {type(e).__name__}（期望 {exc.__name__}）：{e}")
        return e
    check(name, False, f"没有抛异常（期望 {exc.__name__}）")
    return None


# ---------------------------------------------------------------- 假 HTTP

class FakeResp:
    def __init__(self, status: int = 200, body="", headers: dict | None = None):
        self.status_code = status
        self.text = body if isinstance(body, str) else json.dumps(body)
        self.headers = headers or {}

    def json(self):
        return json.loads(self.text)


class FakeSession:
    """按脚本回放；记录每次调用的 method/url/body（幂等与签名断言全靠它）。"""

    def __init__(self, script: list):
        self.script = list(script)
        self.calls: list[dict] = []

    def _pop(self, method: str, url: str, body: str):
        self.calls.append({"method": method, "url": url, "body": body})
        if not self.script:
            raise AssertionError(f"FakeSession 剧本已空，但又收到请求 {method} {url}")
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        if callable(item):
            return item(method, url, body)
        return item

    def get(self, url, timeout=None, headers=None):        # 与 requests.Session.get 同签名
        q = url.split("?", 1)[1] if "?" in url else ""
        return self._pop("GET", url, q)

    def request(self, method, url, data=None, headers=None, timeout=None):
        return self._pop(method.upper(), url, data or "")

    # -- 便捷视图 --
    def posts(self) -> list[dict]:
        return [c for c in self.calls if c["method"] == "POST"]

    def gets(self) -> list[dict]:
        return [c for c in self.calls if c["method"] == "GET"]


# ---------------------------------------------------------------- 官方向量

#: 官方「SIGNED Endpoint Examples for POST /fapi/v1/order - HMAC Keys」例 1/2（全员在 query/body）
DOC_SECRET = "2b5eb11e18796d12d88f13dc27dbbd02c2cc51ff7059765ed9821957d82bb4d9"
DOC_PAYLOAD_1 = ("symbol=BTCUSDT&side=BUY&type=LIMIT&quantity=1&price=9000&timeInForce=GTC"
                 "&recvWindow=5000&timestamp=1591702613943")
DOC_SIG_1 = "3c661234138461fcc7a7d8746c6558c9842d4e10870d2ecbedf7777cad694af9"
#: 官方例 3（query 与 body 拆分 ⇒ 签名 = queryString 直接拼 requestBody，**中间没有 &**）
#: ⚠️ 官方页面这一例的 `timestamp=` 后面**多了一个空格**（文档笔误），而公开的签名正是对
#: **带空格**的那串算的 ⇒ 照抄必须连空格一起抄。这恰好证明"签名必须对**实际发送的字节**算"：
#: 少一个空格，签名就换了一个（见下方用例）。
DOC_PAYLOAD_3 = ("symbol=BTCUSDT&side=BUY&type=LIMIT&timeInForce=GTC"
                 "quantity=1&price=9000&recvWindow=5000&timestamp= 1591702613943")
DOC_PAYLOAD_3_NO_SPACE = ("symbol=BTCUSDT&side=BUY&type=LIMIT&timeInForce=GTC"
                          "quantity=1&price=9000&recvWindow=5000&timestamp=1591702613943")
DOC_SIG_3 = "f9d0ae5e813ef6ccf15c2b5a434047a0181cb5a342b903b367ca6d27a66e36f2"
DOC_URL = "https://developers.binance.com/docs/derivatives/usds-margined-futures/general-info"

FAKE_KEY = "K" * 24 + string.ascii_letters[:8]         # 只用于自测，勿当真
FAKE_SECRET = "S" * 24 + string.ascii_letters[:8]


def hmac_manual(key: bytes, msg: bytes) -> str:
    """**独立实现**：手搓 HMAC（ipad/opad + hashlib.sha256），刻意不用 `hmac` 模块。"""
    block = 64
    if len(key) > block:
        key = hashlib.sha256(key).digest()
    key = key.ljust(block, b"\x00")
    inner = hashlib.sha256(bytes(x ^ 0x36 for x in key) + msg).digest()
    return hashlib.sha256(bytes(x ^ 0x5C for x in key) + inner).hexdigest()


# ---------------------------------------------------------------- 构造客户端

def make_client(script: list, **kw) -> tuple[um.UmClient, FakeSession]:
    c = um.UmClient(env="testnet", api_key=FAKE_KEY, api_secret=FAKE_SECRET,
                    throttle=False, retry=1, backoff=(0.0,), budget_s=30.0,
                    **kw)
    c.ban_guard = False
    fs = FakeSession(script)
    c._s = fs
    return c, fs


def order_json(cid: str = "c1", **over) -> dict:
    d = {"orderId": 1573346959, "symbol": "BTCUSDT", "status": "NEW", "clientOrderId": cid,
         "price": "9000", "avgPrice": "0.00000", "origQty": "0.001", "executedQty": "0",
         "cumQuote": "0", "timeInForce": "GTC", "type": "LIMIT", "reduceOnly": False,
         "side": "BUY", "positionSide": "BOTH", "time": 1579276756075,
         "updateTime": 1579276756075}
    d.update(over)
    return d


def query_pairs(body: str) -> dict:
    return dict(p.split("=", 1) for p in body.split("&") if "=" in p)


# ================================================================ 1. 签名
def t_signature() -> None:
    print("\n== 1. 签名（官方向量 + 独立实现互验）==")
    check_eq("官方向量①（全参数 query/body）", um.sign_payload(DOC_SECRET, DOC_PAYLOAD_1), DOC_SIG_1,
             f"source={DOC_URL}")
    check_eq("官方向量③（query+body 直接拼接、无 &；含文档原文的那个空格）",
             um.sign_payload(DOC_SECRET, DOC_PAYLOAD_3), DOC_SIG_3)
    check("向量③ 去掉空格后签名就变（证明必须对实际字节签名）",
          um.sign_payload(DOC_SECRET, DOC_PAYLOAD_3_NO_SPACE) != DOC_SIG_3)
    # 独立实现 vs 生产实现：随机 120 组
    rnd = random.Random(20261023)
    bad = 0
    for _ in range(120):
        k = "".join(rnd.choice(string.ascii_letters + string.digits) for _ in range(rnd.randint(8, 80)))
        p = "".join(rnd.choice(string.ascii_letters + string.digits + "=&._-")
                    for _ in range(rnd.randint(1, 200)))
        if um.sign_payload(k, p) != hmac_manual(k.encode(), p.encode("ascii")):
            bad += 1
    check("独立实现（手搓 ipad/opad）与生产实现 120 组全等", bad == 0, f"分歧 {bad} 组")
    # 算法本身被外部锚定：sha256("abc") 的已知摘要（FIPS 180-4 标准向量）
    check_eq("hashlib.sha256('abc') 标准向量自检",
             hashlib.sha256(b"abc").hexdigest(),
             "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")
    check_eq("fmt_value(bool True)", um.fmt_value(True), "true")
    check_eq("fmt_value(bool False)", um.fmt_value(False), "false")
    check_eq("fmt_value(Decimal 定点、无科学计数)", um.fmt_value(Decimal("0.000100")), "0.000100")
    check_eq("fmt_value(int)", um.fmt_value(7), "7")
    check_raises("float 参数被拒（避免二进制浮点误差）", um.UmConfigError,
                 lambda: um.fmt_value(0.1))
    check_raises("非 ASCII 载荷 ⇒ 拒绝（fail-closed，不静默按 UTF-8 签）", um.UmConfigError,
                 lambda: um.sign_payload("k", "symbol=比特币"))
    check_eq("encode_payload percent-encode 空格", um.encode_payload([("a", "x y")]), "a=x%20y")
    check_eq("encode_payload percent-encode &", um.encode_payload([("a", "x&y")]), "a=x%26y")
    # 标签里带上期望值，免得"PASS 有中文"被误读成"允许非 ASCII"
    for cid, ok in [("abc", True), ("a" * 36, True), ("a" * 37, False), ("", False),
                    ("order-1_A:b.c", True), ("有中文", False)]:
        check_eq(f"cid {cid[:10] + ('…' if len(cid) > 10 else '')!r} 合法={ok}",
                 um.valid_client_order_id(cid), ok)


# ================================================================ 2. 时间 / recvWindow
def server_accepts(ts: int, server: int, rw: int) -> bool:
    """官方判定逻辑的**照抄**（用于边界用例）：
    `timestamp < serverTime + 1000 && serverTime - timestamp <= recvWindow`。"""
    return ts < server + 1000 and (server - ts) <= rw


def t_time() -> None:
    print("\n== 2. 时间戳 / recvWindow 边界 ==")
    check_eq("recvWindow 缺省 10000ms", um.RECV_WINDOW_DEFAULT_MS, 10_000)
    check_eq("recvWindow 官方上限 60000ms", um.RECV_WINDOW_MAX_MS, 60_000)
    c, fs = make_client([])
    check_raises("recvWindow=60001 → 拒（超过官方上限）", um.UmConfigError,
                 lambda: um.UmClient(env="testnet", api_key=FAKE_KEY, api_secret=FAKE_SECRET,
                                     recv_window_ms=60_001, throttle=False))
    check_raises("recvWindow=999 → 拒（太小）", um.UmConfigError,
                 lambda: um.UmClient(env="testnet", api_key=FAKE_KEY, api_secret=FAKE_SECRET,
                                     recv_window_ms=999, throttle=False))
    check_eq("非法 recvWindow 未发出任何请求", len(fs.calls), 0)

    # 服务端判定边界
    s = 1_700_000_000_000
    rw = 5000
    check("边界：ts = server+999 接受（未来 <1s）", server_accepts(s + 999, s, rw) is True)
    check("边界：ts = server+1000 拒绝（未来 ≥1s）", server_accepts(s + 1000, s, rw) is False)
    check("边界：ts = server-recvWindow 接受", server_accepts(s - rw, s, rw) is True)
    check("边界：ts = server-recvWindow-1 拒绝", server_accepts(s - rw - 1, s, rw) is False)

    # 时间同步：fake /fapi/v1/time 返回固定 serverTime ⇒ offset 应≈该值
    now = int(time.time() * 1000)
    srv = now + 1139                                   # 用实测偏差当剧本
    c2, fs2 = make_client([FakeResp(200, {"serverTime": srv})] * 3)
    ts = c2.sync_time(samples=3)
    check("sync_time 采 3 次且 offset 落在 ±300ms", abs(ts.offset_ms - 1139) <= 300,
          f"offset={ts.offset_ms}")
    check_eq("sync_time 采样次数", ts.samples, 3)
    check_eq("sync_time 只用 /fapi/v1/time", ts.source, "/fapi/v1/time")

    # 签名时间戳必须用 offset 修正（不是裸本地时间）
    c3, fs3 = make_client([FakeResp(200, {"serverTime": srv})], )
    c3.time_sync.offset_ms = 5000
    c3._request("GET", "/fapi/v1/time", signed=False)
    body = fs3.calls[0]["body"]
    check("未签名 GET 的 query 不含 timestamp", "timestamp" not in body)

    c4, fs4 = make_client([FakeResp(200, {"ok": True})])
    c4.time_sync.offset_ms = 5000
    c4._request("GET", "/fapi/v1/time", signed=True)
    sent = query_pairs(fs4.calls[0]["body"])
    expect = int(time.time() * 1000) + 5000
    check("签名请求 timestamp = 本地 + offset(±2s)",
          abs(int(sent["timestamp"]) - expect) <= 2000, f"sent={sent.get('timestamp')}")
    check_eq("签名请求 recvWindow 缺省值", int(sent["recvWindow"]), um.RECV_WINDOW_DEFAULT_MS)


# ================================================================ 3. 幂等
def t_idempotency() -> None:
    print("\n== 3. 幂等（同一 newClientOrderId 重试不产生第二单）==")
    cid = "AD-20261023-0001"

    # (a) 网络失败 + 回查命中 ⇒ 只有 1 次 POST
    c, fs = make_client([ConnectionResetError("proxy reset by peer"),
                         FakeResp(200, order_json(cid))])
    res = c.place_order(symbol="BTCUSDT", side="BUY", order_type="LIMIT", quantity=Decimal("0.001"),
                        price=Decimal("9000"), time_in_force="GTC", new_client_order_id=cid)
    check_eq("(a) POST 只发了 1 次", len(fs.posts()), 1)
    check_eq("(a) dedupe 标记", res.dedupe, "query_after_ambiguous")
    check_eq("(a) 回查走 origClientOrderId", res.recovered_via,
             "/fapi/v1/order?origClientOrderId=")
    check_eq("(a) 返回的是交易所那单的 orderId", res.order.get("orderId"), 1573346959)
    check("(a) 回查 query 里带上了同一个 cid",
          any(f"origClientOrderId={cid}" in g["url"] or f"origClientOrderId={cid}" in g["body"]
              for g in fs.gets()))

    # (b) 网络失败 + 回查 -2013 ⇒ 才允许第二次 POST，且 cid 不变
    c, fs = make_client([ConnectionResetError("reset"),
                         FakeResp(400, {"code": -2013, "msg": "Order does not exist."}),
                         FakeResp(200, order_json(cid))])
    res = c.place_order(symbol="BTCUSDT", side="BUY", order_type="LIMIT", quantity=Decimal("0.001"),
                        price=Decimal("9000"), time_in_force="GTC", new_client_order_id=cid)
    posts = fs.posts()
    check_eq("(b) 明确 -2013 后才重发（POST 2 次）", len(posts), 2)
    cids = [query_pairs(p["body"]).get("newClientOrderId") for p in posts]
    check_eq("(b) 两次 POST 用同一个 cid", cids, [cid, cid])
    check_eq("(b) dedupe 标记", res.dedupe, "retry_after_not_found")

    # (c) -4116 重复 cid ⇒ 视为幂等命中，不抛错、不重发
    c, fs = make_client([FakeResp(400, {"code": -4116, "msg": "ClientOrderId is duplicated."}),
                         FakeResp(200, order_json(cid))])
    res = c.place_order(symbol="BTCUSDT", side="BUY", order_type="LIMIT", quantity=Decimal("0.001"),
                        price=Decimal("9000"), time_in_force="GTC", new_client_order_id=cid)
    check_eq("(c) -4116 后 POST 仍只有 1 次", len(fs.posts()), 1)
    check_eq("(c) dedupe=duplicate_cid", res.dedupe, "duplicate_cid")

    # (d) 两次都不明 ⇒ fail-closed 抛 UmUnknownOutcome（不猜成功）
    c, fs = make_client([ConnectionResetError("reset"),
                         FakeResp(400, {"code": -2013, "msg": "Order does not exist."}),
                         ConnectionResetError("reset again")])
    err = check_raises("(d) 连续不明 ⇒ UmUnknownOutcome", um.UmUnknownOutcome,
                       lambda: c.place_order(symbol="BTCUSDT", side="BUY", order_type="LIMIT",
                                             quantity=Decimal("0.001"), price=Decimal("9000"),
                                             time_in_force="GTC", new_client_order_id=cid),
                       contains=cid)
    check_eq("(d) 没有第三次 POST（2 次封顶）", len(fs.posts()), 2)

    # (e) cid 必填 / 合法
    c, fs = make_client([])
    check_raises("(e) 空 cid ⇒ 拒绝（不自动生成）", um.UmConfigError,
                 lambda: c.place_order(symbol="BTCUSDT", side="BUY", order_type="LIMIT",
                                       quantity=Decimal("1"), new_client_order_id=""))
    check_raises("(e) 37 字符 cid ⇒ 拒绝", um.UmConfigError,
                 lambda: c.place_order(symbol="BTCUSDT", side="BUY", order_type="LIMIT",
                                       quantity=Decimal("1"), new_client_order_id="a" * 37))
    check_eq("(e) 参数非法时一个请求都没发", len(fs.calls), 0)

    # (f) -1008（系统级限流，非幂等）⇒ 直接抛，不重发
    c, fs = make_client([FakeResp(503, {"code": -1008,
                                        "msg": "Request throttled by system-level protection."})])
    check_raises("(f) -1008 ⇒ UmRateLimitError 且不重发", um.UmRateLimitError,
                 lambda: c.place_order(symbol="BTCUSDT", side="BUY", order_type="MARKET",
                                       quantity=Decimal("0.001"), new_client_order_id="c-1008"))
    check_eq("(f) POST 只有 1 次", len(fs.posts()), 1)


# ================================================================ 4. 错误码
def t_errors() -> None:
    print("\n== 4. 错误码映射与 fail-closed ==")
    cases = [
        (-2010, um.UmRejectedError, "order_rejected", False),
        (-2011, um.UmRejectedError, "order_rejected", False),
        (-2019, um.UmRejectedError, "order_rejected", False),
        (-4131, um.UmRejectedError, "order_rejected", False),
        (-4164, um.UmRejectedError, "order_rejected", False),
        (-1021, um.UmTimeSkewError, "time", False),
        (-1022, um.UmAuthError, "auth", False),
        (-2014, um.UmAuthError, "auth", False),
        (-2015, um.UmAuthError, "auth", False),
        (-2013, um.UmNoSuchOrder, "no_such_order", False),
        (-4116, um.UmDuplicateClientOrderId, "duplicate", False),
        (-1003, um.UmRateLimitError, "rate", True),
    ]
    for code, cls, cat, retry in cases:
        e = um.make_api_error(code, "msg")
        check(f"码 {code} → {cls.__name__}", isinstance(e, cls) and e.category == cat
              and e.retryable is retry,
              f"got {type(e).__name__}/{e.category}/retryable={e.retryable}")
        check(f"码 {code} 名称抄自官方表", um.ERROR_NAMES.get(code) is not None
              and um.ERROR_NAMES[code] == e.msg.split("]")[0].split(" ")[-1], e.msg[:60])
    # -1109（BAD_ACCOUNT）落在 param 段：不是业务拒绝，也不可重试
    cat, retry = um.classify(-1109)
    check_eq("-1109 归类为 param（不可重试）", (cat, retry), ("param", False))
    e = um.make_api_error(-1109, "Invalid account.")
    check("-1109 走 UmApiError 且 category=param",
          isinstance(e, um.UmApiError) and e.category == "param")
    # 未知码：fail-closed
    e = um.make_api_error(-9999, "some new code")
    check("未知码 -9999 ⇒ UmUnknownCode", isinstance(e, um.UmUnknownCode))
    check_eq("未知码 category", e.category, "unknown_code")
    check_eq("未知码不可重试", e.retryable, False)
    check("未知码消息含 fail-closed", "fail-closed" in str(e), str(e))
    check_eq("未知码名称标记 UNRECOGNIZED", um.ERROR_NAMES.get(-9999), None)
    check_eq("官方码表条数（207 条全量抄本）", len(um.ERROR_NAMES), 207)

    # 走过 HTTP：200 + code 字段 ⇒ 仍按错误处理（不当成功）
    c, fs = make_client([FakeResp(200, {"code": -2010, "msg": "Order would immediately trigger."})])
    check_raises("HTTP 200 但 body 带 code ⇒ 仍抛错", um.UmRejectedError,
                 lambda: c._request("GET", "/fapi/v1/order"))
    # 非 JSON（WAF HTML）⇒ 协议错 fail-closed
    c, fs = make_client([FakeResp(200, "<!DOCTYPE html><html>blocked</html>")])
    check_raises("200 + HTML ⇒ UmProtocolError", um.UmProtocolError,
                 lambda: c._request("GET", "/fapi/v1/account"))
    # 无码 4xx ⇒ fail-closed
    c, fs = make_client([FakeResp(404, "not json")])
    check_raises("4xx 无码 ⇒ UmProtocolError", um.UmProtocolError,
                 lambda: c._request("GET", "/fapi/v1/leverage"))


# ================================================================ 5. 安全
def t_security() -> None:
    print("\n== 5. 凭据卫生（env-only / 不进日志、异常、--json）==")
    c, _ = make_client([])
    check("repr 不含 secret", FAKE_SECRET not in repr(c), repr(c))
    check("repr 不含 key", FAKE_KEY not in repr(c), repr(c))
    check("repr 打码成 ***", "***" in repr(c))
    check_eq("_redact 抹掉 secret", c._redact(f"x{FAKE_SECRET}y").count(FAKE_SECRET), 0)
    check_eq("_redact 抹掉 key", c._redact(f"x{FAKE_KEY}y").count(FAKE_KEY), 0)
    nested = {"a": [{"b": f"secret={FAKE_SECRET}"}], "k": FAKE_KEY}
    red = um.redact_obj(nested, [FAKE_KEY, FAKE_SECRET])
    s = json.dumps(red, ensure_ascii=False)
    check("redact_obj 递归抹掉凭据", FAKE_SECRET not in s and FAKE_KEY not in s, s)
    # 异常消息不含凭据
    c, _ = make_client([FakeResp(401, {"code": -2015, "msg": "Invalid API-key."})])
    try:
        c._request("GET", "/fapi/v2/account")
    except um.UmError as e:
        msg = str(e)
    else:
        msg = "<no exception>"
    check("异常消息不含 key/secret", FAKE_KEY not in msg and FAKE_SECRET not in msg, msg)
    # 签名/参数里也确实不含 secret 本体（只有 HMAC 结果）
    c, fs = make_client([FakeResp(200, {"ok": True})])
    c._request("GET", "/fapi/v1/time", signed=True)
    body = fs.calls[0]["body"]
    check("请求串里没有 secret 原文", FAKE_SECRET not in body)
    check("请求串里带 signature", "signature=" in body)


# ================================================================ 6. 限频
def t_rate() -> None:
    print("\n== 6. 限频（weight 表 / 订单数 / 响应头校准）==")
    check_eq("openOrders 带 symbol weight=1",
             um.UmClient.weight_of("GET", "/fapi/v1/openOrders", [("symbol", "BTCUSDT")]), 1)
    check_eq("openOrders 不带 symbol weight=40",
             um.UmClient.weight_of("GET", "/fapi/v1/openOrders", []), 40)
    check_eq("positionRisk weight=5", um.UmClient.weight_of("GET", "/fapi/v2/positionRisk"), 5)
    check_eq("account weight=5", um.UmClient.weight_of("GET", "/fapi/v2/account"), 5)
    check_eq("userTrades weight=5", um.UmClient.weight_of("GET", "/fapi/v1/userTrades"), 5)
    check_eq("POST order IP weight=0", um.UmClient.weight_of("POST", "/fapi/v1/order"), 0)
    check_eq("DELETE order weight=1", um.UmClient.weight_of("DELETE", "/fapi/v1/order"), 1)
    check_eq("未知端点按 1 记（靠响应头校准）", um.UmClient.weight_of("GET", "/fapi/v1/whatever"), 1)

    # 响应头校准
    c, _ = make_client([FakeResp(200, {"ok": True},
                                 headers={"X-MBX-ORDER-COUNT-10S": "42",
                                          "X-MBX-ORDER-COUNT-1M": "777",
                                          "X-MBX-USED-WEIGHT-1M": "123"})])
    c._request("GET", "/fapi/v1/openOrders", [("symbol", "BTCUSDT")])
    check_eq("X-MBX-ORDER-COUNT-10S 校准", c.used_order_10s, 42)
    check_eq("X-MBX-ORDER-COUNT-1M 校准", c.used_order_1m, 777)
    check_eq("call_log 记录 weight=1", c.call_log[-1]["weight"], 1)

    # 订单数到顶 ⇒ 下单前就 fail-closed
    c, fs = make_client([])
    c.used_order_10s = um.ORDER_LIMIT_10S
    check_raises("订单数 10s 到顶 ⇒ 拒下单（不发请求）", um.UmRateLimitError,
                 lambda: c.place_order(symbol="BTCUSDT", side="BUY", order_type="MARKET",
                                       quantity=Decimal("0.001"), new_client_order_id="c-limit"))
    check_eq("到顶后 POST 次数", len(fs.posts()), 0)


# ================================================================ 7. 过滤器
def t_filters() -> None:
    print("\n== 7. 下单前离线过滤器校验（用 testnet BTCUSDT 实测过滤器）==")
    # 2026-10-23 实测 /fapi/v1/exchangeInfo（testnet）BTCUSDT.filters 抄本
    info = {"symbol": "BTCUSDT", "filters": [
        {"filterType": "PRICE_FILTER", "minPrice": "261.10", "tickSize": "0.10",
         "maxPrice": "809484"},
        {"filterType": "LOT_SIZE", "minQty": "0.0001", "maxQty": "1000", "stepSize": "0.0001"},
        {"filterType": "MARKET_LOT_SIZE", "minQty": "0.0001", "maxQty": "120",
         "stepSize": "0.0001"},
        {"filterType": "MIN_NOTIONAL", "notional": "50"},
    ]}
    # ⚠️ 实测 BTCUSDT MIN_NOTIONAL=50 ⇒ 0.001 BTC@9000 = 9 USDT 本来就会被交易所拒
    #    （这条正是"本地先挡掉"的价值）：合法单必须让其名义价值 ≥ 50 USDT。
    check_eq("合法单（0.01 BTC@9000=90 USDT）无告警",
             um.check_order_filters(info, price=Decimal("9000.0"), qty=Decimal("0.01"),
                                    notional=Decimal("90")), [])
    check("0.001 BTC@9000=9 USDT 名义价值不足 ⇒ 判出",
          any("MIN_NOTIONAL" in x for x in um.check_order_filters(
              info, qty=Decimal("0.001"), notional=Decimal("9"))))
    p = um.check_order_filters(info, qty=Decimal("0.00015"))
    check("qty 不是 stepSize 整数倍 ⇒ 判出", any("stepSize" in x for x in p), str(p))
    p = um.check_order_filters(info, qty=Decimal("0.00005"))
    check("qty < minQty ⇒ 判出", any("minQty" in x for x in p), str(p))
    p = um.check_order_filters(info, price=Decimal("100.05"))
    check("price 不是 tickSize 整数倍 ⇒ 判出", any("tickSize" in x for x in p), str(p))
    p = um.check_order_filters(info, notional=Decimal("40"))
    check("notional < MIN_NOTIONAL ⇒ 判出", any("MIN_NOTIONAL" in x for x in p), str(p))
    p = um.check_order_filters(info, notional=Decimal("40"), reduce_only=True)
    check("reduceOnly 豁免 MIN_NOTIONAL", p == [], str(p))


# ================================================================ 8. 对账
def base_local() -> dict:
    return {
        "orders": [{"client_order_id": "AD-1", "exchange_order_id": 111, "symbol": "BTCUSDT",
                    "side": "BUY", "type": "LIMIT", "status": "NEW",
                    "qty": "0.001", "price": "9000"}],
        "trades": [{"trade_id": 5001, "exchange_order_id": 111, "symbol": "BTCUSDT",
                    "side": "BUY", "qty": "0.001", "price": "9000", "commission": "0.0005"}],
        "positions": [{"symbol": "BTCUSDT", "position_side": "BOTH", "qty": "0.001",
                       "entry_price": "9000"}],
        "equity": {"total_wallet_balance": "1000.00", "total_margin_balance": "1000.00",
                   "available_balance": "990.00", "as_of_ms": 1_792_732_600_000},
    }


def base_exchange() -> dict:
    return {
        "orders": [{"clientOrderId": "AD-1", "orderId": 111, "symbol": "BTCUSDT",
                    "status": "NEW", "origQty": "0.001", "price": "9000", "side": "BUY"}],
        "trades": [{"id": 5001, "orderId": 111, "symbol": "BTCUSDT", "side": "BUY",
                    "qty": "0.001", "price": "9000", "commission": "0.0005"}],
        "positions": [{"symbol": "BTCUSDT", "positionSide": "BOTH", "positionAmt": "0.001",
                       "entryPrice": "9000"}],
        "account": {"totalWalletBalance": "1000.00", "totalMarginBalance": "1000.00",
                    "availableBalance": "990.00",
                    # R1 夹具：1000 − isolated 10 = 990 = cross
                    "totalCrossWalletBalance": "990.00",
                    "positions": [{"symbol": "BTCUSDT", "positionAmt": "0.001",
                                   "isolatedWallet": "10.00"}]},
    }


def t_reconcile() -> None:
    print("\n== 8. 对账（6 类差异逐类判出 + 零误报）==")
    rep = rc.reconcile(base_local(), base_exchange(), env="testnet")
    check("干净基线 ⇒ zero_anomaly=True", rep.zero_anomaly is True)
    check_eq("干净基线 verdict", rep.verdict, "ZERO_ANOMALY")
    check("干净基线 summary 含 zero-anomaly", "zero-anomaly" in rep.summary(), rep.summary())
    check("干净基线 summary 带核对条数", "orders=" in rep.summary(), rep.summary())
    check("干净基线 checked 覆盖 orders/trades/positions/equity",
          all(k in rep.checked for k in ("orders", "trades", "positions", "equity_fields")),
          str(rep.checked))
    check_eq("干净基线 anomalies 为空", len(rep.anomalies), 0)
    check_eq("clean to_dict zero_anomaly 显式", rep.to_dict()["zero_anomaly"], True)

    def only(kind: str, local: dict, exchange: dict) -> list[str]:
        r = rc.reconcile(local, exchange)
        return [a.kind for a in r.anomalies]

    # ① 缺单（本地独有；交易所侧**没有**任何挂单，否则会同时出现"多单"）
    l = base_local()
    l["orders"][0]["client_order_id"] = "AD-LOCAL-ONLY"
    l["orders"][0]["exchange_order_id"] = 222
    # 🔴 成交两侧的 orderId 必须跟着改（DEF-20261031-06 起 orders 维度多了
    #    「交易所成交的 orderId 必须在本地 orders 里有下单意向」这条判据）：
    #    只改 orders 一侧会造出"成交 111 / 订单 222"的人为不一致，
    #    那条新判据会额外命中 EXTRA_ORDER，与本次要验的 MISSING_ORDER 混在一起。
    l["trades"][0]["exchange_order_id"] = 222
    e = base_exchange()
    e["orders"] = []
    e["trades"][0]["orderId"] = 222
    got = only("MISSING_ORDER", l, e)
    check_eq("① 缺单：只判 MISSING_ORDER", got, [rc.KIND_MISSING_ORDER])

    # ② 多单
    e = base_exchange()
    e["orders"].append({"clientOrderId": "AD-EXCH-ONLY", "orderId": 333, "symbol": "BTCUSDT",
                        "status": "NEW", "origQty": "0.002", "price": "8900", "side": "SELL"})
    got = only("EXTRA_ORDER", base_local(), e)
    check_eq("② 多单：只判 EXTRA_ORDER", got, [rc.KIND_EXTRA_ORDER])

    # ③ 数量不符
    e = base_exchange()
    e["orders"][0]["origQty"] = "0.002"
    got = only("QTY", base_local(), e)
    check_eq("③ 数量不符：只判 QTY_MISMATCH", got, [rc.KIND_QTY_MISMATCH])

    # ④ 价格不符（订单层面）
    e = base_exchange()
    e["orders"][0]["price"] = "9001"
    got = only("PRICE", base_local(), e)
    check_eq("④ 价格不符：只判 PRICE_MISMATCH", got, [rc.KIND_PRICE_MISMATCH])

    # ⑤ 持仓不符
    e = base_exchange()
    e["positions"][0]["positionAmt"] = "-0.001"
    got = only("POSITION", base_local(), e)
    check_eq("⑤ 持仓不符：只判 POSITION_MISMATCH", got, [rc.KIND_POSITION_MISMATCH])

    # ⑥ 权益不符（R1：同步改 available/cross 保持交易所自洽，只留 wallet 差异）
    e = base_exchange()
    e["account"]["totalWalletBalance"] = "999.00"
    e["account"]["availableBalance"] = "989.00"
    e["account"]["totalCrossWalletBalance"] = "989.00"
    got = only("EQUITY", base_local(), e)
    check_eq("⑥ 权益不符：只判 EQUITY_MISMATCH", got, [rc.KIND_EQUITY_MISMATCH])

    # 成交层面：缺一笔 / 价格不符
    l = base_local()
    l["trades"].append({"trade_id": 5002, "exchange_order_id": 112, "symbol": "BTCUSDT",
                        "side": "SELL", "qty": "0.0005", "price": "9100"})
    got = only("trade missing", l, base_exchange())
    check_eq("成交缺一笔 ⇒ MISSING_ORDER", got, [rc.KIND_MISSING_ORDER])
    e = base_exchange()
    e["trades"][0]["price"] = "9000.5"
    got = only("trade price", base_local(), e)
    check_eq("成交价格不符 ⇒ PRICE_MISMATCH", got, [rc.KIND_PRICE_MISMATCH])

    # 容差：权益默认 0.20（2026-11-04 老板批 A；R1 未改）
    e = base_exchange()
    e["account"]["totalWalletBalance"] = "1000.005"
    check_eq("权益差 0.005 ≤ 容差 0.20 ⇒ 不误报", only("tol", base_local(), e), [])
    e["account"]["totalWalletBalance"] = "1000.25"
    e["account"]["totalCrossWalletBalance"] = "990.25"
    e["account"]["availableBalance"] = "990.25"
    check_eq("权益差 0.25 > 容差 0.20 ⇒ 判出", only("tol", base_local(), e),
             [rc.KIND_EQUITY_MISMATCH])

    # 报告结构
    r = rc.reconcile(base_local(), base_exchange())
    d = r.to_dict()
    check("to_dict 含 verdict/zero_anomaly/by_kind/tolerances",
          {"verdict", "zero_anomaly", "by_kind", "tolerances", "checked"} <= set(d), str(d.keys()))
    check_eq("by_kind 六类齐全", sorted(d["by_kind"]), sorted(rc.KINDS))

    # fail-closed：真值缺失必须判红，不能当"零异常"
    r = rc.reconcile(base_local(), {"orders": [], "trades": [], "positions": [], "account": {}})
    kinds = [a.kind for a in r.anomalies]
    check("交易所真值全空 ⇒ 不是 zero_anomaly", r.zero_anomaly is False, str(r.summary()))
    check("真值缺失被判 POSITION_MISMATCH", rc.KIND_POSITION_MISMATCH in kinds, str(kinds))
    check("真值缺失被判 EQUITY_MISMATCH", rc.KIND_EQUITY_MISMATCH in kinds, str(kinds))
    check("真值缺失时 note 说明无法比对",
          any("无法比对" in a.note for a in r.anomalies),
          str([a.note for a in r.anomalies]))

    # 已结束订单不应被当成"缺单"（假红防线，见模块头 §3.1）
    l = base_local()
    l["orders"].append({"client_order_id": "AD-DONE", "exchange_order_id": 999,
                        "symbol": "BTCUSDT", "status": "FILLED", "qty": "0.001",
                        "price": "9000"})
    got = only("filled-not-missing", l, base_exchange())
    check_eq("本地已成交单不在 open 里 ⇒ 不报缺单", got, [])


# ================================================================ 9. 网络调用次数
def t_call_counts() -> None:
    print("\n== 9. 调用次数 / 端点路径 ==")
    c, fs = make_client([FakeResp(200, {"ok": True})])
    c._request("GET", "/fapi/v1/time", signed=False)
    check("未签名请求不带 X-MBX-APIKEY", "X-MBX-APIKEY" not in str(fs.calls[0]))
    c, fs = make_client([FakeResp(200, {"ok": True})])
    c._request("GET", "/fapi/v2/account")
    check("签名 GET 走 query string 拼 URL", "?" in fs.calls[0]["url"] and fs.calls[0]["body"]
          == fs.calls[0]["url"].split("?", 1)[1])
    c, fs = make_client([FakeResp(200, {"orderId": 1})])
    c.cancel_order("BTCUSDT", orig_client_order_id="AD-1")
    check_eq("撤单用 DELETE", fs.calls[0]["method"], "DELETE")
    pairs = query_pairs(fs.calls[0]["body"])
    check("撤单 body 含 symbol/origClientOrderId/signature",
          pairs.get("symbol") == "BTCUSDT" and pairs.get("origClientOrderId") == "AD-1"
          and "signature" in pairs, str(pairs))
    check("签名在参数**最后**（官方要求）", fs.calls[0]["body"].split("&")[-1].startswith("signature="),
          fs.calls[0]["body"][-40:])
    # userTrades 7 天窗口切分
    c, fs = make_client([FakeResp(200, []), FakeResp(200, []), FakeResp(200, [])])
    now = int(time.time() * 1000)
    c.user_trades("BTCUSDT", start_ms=now - 21 * 86_400_000, end_ms=now)
    check_eq("21 天区间自动切成 3 个 ≤7 天窗口", len(fs.calls), 3)
    win = []
    for call in fs.calls:
        p = query_pairs(call["body"])
        win.append(int(p["endTime"]) - int(p["startTime"]))
    check("每个窗口 ≤7 天", all(w <= rc.rc if False else w <= um.USER_TRADES_MAX_WINDOW_MS
                                for w in win), str(win))
    check_raises("userTrades limit > 1000 拒绝", um.UmConfigError,
                 lambda: c.user_trades("BTCUSDT", limit=1001))
    check_raises("userTrades 超过 90 天拒绝", um.UmConfigError,
                 lambda: c.user_trades("BTCUSDT", start_ms=now - 200 * 86_400_000, end_ms=now))
    check_raises("userTrades fromId 与时间窗互斥", um.UmConfigError,
                 lambda: c.user_trades("BTCUSDT", start_ms=now - 1000, end_ms=now, from_id=5))


# ================================================================ 主流程
def main() -> int:
    print("=" * 72)
    print("binance_um / reconcile 离线自测（不联网、不下单；假 HTTP 注入）")
    print("=" * 72)
    t_signature()
    t_time()
    t_idempotency()
    t_errors()
    t_security()
    t_rate()
    t_filters()
    t_reconcile()
    t_call_counts()
    print("\n" + "=" * 72)
    print(f"TOTAL  PASS={PASS}  FAIL={FAIL}")
    if FAILED:
        print("失败用例：")
        for n in FAILED:
            print(f"  - {n}")
    print("未覆盖（明确登记，别当成已验证）：")
    print("  · 429/418 的**全局退避**路径：它会写共享状态文件 _state\\加密\\weight_ban.json，")
    print("    离线自测刻意不触发（避免污染生产退避状态）⇒ 需在 testnet 实测一次。")
    print("  · 真实签名/真实拒单：需要 testnet API key（本任务禁止申请）⇒ 未验证。")
    print("=" * 72)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
