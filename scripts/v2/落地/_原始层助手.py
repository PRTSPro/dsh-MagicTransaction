# -*- coding: utf-8 -*-
r"""原始层接入助手（A 股侧取数脚本共用）—— 「分页缓冲 → 退出时合并成一份」。

为什么单独成文件
================
`scripts\v2\_cryptosrc.py` 里已有一套**实测验证过**的实现（`_RAW_BUF` / `_raw_land` /
`_raw_flush` / `_join_chunks` / `_raw_scope`），但它绑在加密域的 `HttpClient` 类上。
东财 / 中证 / 财务 gpcw 各有自己的 `requests.Session`，不该为了复用一个缓冲器把
加密域客户端 import 进来（跨域耦合 + 无谓拉起整个加密模块）。

本模块把那套语义**原样搬成与 HTTP 客户端无关的形态**，行为逐条对齐：

| 语义 | 出处 |
|:--|:--|
| 缓冲而不是即刻写 | `_cryptosrc.py:157-161`：**分页同键会互相覆盖，丢的是第一页**（195,862 B 被 183,599 B 顶掉），而文件看起来完全正常 |
| 退出作用域才落盘、同键多分片拼成 JSON 数组 | `_cryptosrc.py:326-390`（`_raw_flush` / `_join_chunks` / `_raw_scope`） |
| 优先 `r.content`（源原样字节），拿不到才重序列化并在 `note` 标 `reserialized` | `_cryptosrc.py:307-313` ＋ 铁律「原始层 = 源返回的原样字节」 |
| 落盘失败**不阻断取数**，计数 + 告警不抛 | 设计正本 §5「写原始层失败不得静默」＋ 不拖垮生产链路 |
| 开关 `ADATA_RAW_LAYER=0` / `--no-raw` | `scripts\v2\原始层.py` 的 `ENV_SWITCH` |

用法
====
    from _原始层助手 import raw_scope, set_raw

    set_raw(None)                              # 只读状态；True/False 覆盖
    with raw_scope(http, domain="eastmoney", day=日期, ident="lhb_2026-10-09",
                   url=API, params=params) as w:
        for pg in range(1, pages + 1):         # 分页循环
            r = http.get(...)
            w.feed(r)                          # 只看 r.content，不做任何加工

⚠️ 一个作用域 = **一份**原始层文件。同作用域内多次 `feed()` ⇒ 合并成一个 JSON 数组
（`[<页1原文>,<页2原文>,…]`，逐片可还原）；单次 `feed()` ⇒ 逐字节等于源响应。
"""
from __future__ import annotations

import json
import os
import sys
from contextlib import contextmanager
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

#: 进程内开关；`None` = 不干预（只看环境变量 `ADATA_RAW_LAYER`）。
_ENABLED: bool | None = None


def set_raw(enabled: bool | None = None) -> dict:
    """开/关原始层落盘；`None` = 只读状态（不改）。返回当前状态。"""
    global _ENABLED
    if enabled is not None:
        _ENABLED = bool(enabled)
    return raw_state()


def raw_state() -> dict:
    return {"enabled": _on(), "env": os.environ.get("ADATA_RAW_LAYER", "1"),
            "override": _ENABLED}


def _on() -> bool:
    if _ENABLED is False:
        return False
    return os.environ.get("ADATA_RAW_LAYER", "1").strip().lower() not in (
        "0", "false", "no", "off")


def join_chunks(parts: list[bytes]) -> bytes:
    """同键的多份响应拼成**一个 JSON 数组**（保留每片原始字节，逐片可还原）。"""
    return b"[" + b",".join(parts) + b"]"


class RawWriter:
    """一个作用域的写入器：`feed(r)` 攒响应原始字节，退出时合并落盘。"""

    def __init__(self, *, domain: str, day: str, ident: str,
                 url: str = "", params: dict | None = None):
        self.domain = str(domain or "")
        self.day = str(day or "")
        self.ident = str(ident or "")
        self.url = url
        self.params = dict(params or {})
        self.chunks: list[bytes] = []
        self.reserialized = 0
        self.failed = 0

    # -- 攒 --
    def feed(self, r: Any) -> None:
        """把**源返回的原样字节**记进缓冲（优先 `r.content`）。"""
        if not self.domain or not self.ident or not _on():
            return
        try:
            payload = None
            try:
                payload = r.content                      # 真·源原样
            except Exception:                            # noqa: BLE001
                payload = None
            if payload is None:                          # 退化：重序列化（留痕）
                payload = json.dumps(r.json(), ensure_ascii=False,
                                     separators=(",", ":")).encode("utf-8")
                self.reserialized += 1
            self.chunks.append(bytes(payload))
        except Exception as e:                           # noqa: BLE001
            self.failed += 1
            if self.failed <= 3:
                print(f"  ⚠️ 原始层暂存失败（{type(e).__name__}: {e}）", flush=True)

    # -- 落 --
    def flush(self) -> dict:
        empty = {"files": 0, "chunks": 0, "failed": self.failed}
        if not self.domain or not self.ident or not self.chunks:
            return empty
        parts = self.chunks
        payload = parts[0] if len(parts) == 1 else join_chunks(parts)
        note = ("reserialized" if self.reserialized else "http-bytes")
        if len(parts) > 1:
            note += f" x{len(parts)}chunks"
        try:
            import 原始层 as _R
            res = _R.write(self.domain, self.day, self.ident, payload,
                           url=self.url, params=self.params, note=note)
            if res.get("error") or res.get("skipped"):
                return {"files": 0, "chunks": len(parts), "failed": self.failed + 1,
                        "detail": res, "path": res.get("path", "")}
            return {"files": 1, "chunks": len(parts), "failed": self.failed,
                    "bytes": len(payload), "path": res.get("path", ""),
                    "new": bool(res.get("new")), "changed": bool(res.get("changed"))}
        except Exception as e:                           # noqa: BLE001
            self.failed += 1
            print(f"  ⚠️ 原始层写失败（{type(e).__name__}: {e}）—— 已继续取数", flush=True)
            return {"files": 0, "chunks": len(parts), "failed": self.failed}


@contextmanager
def raw_scope(http: Any, *, domain: str, day: str, ident: str,
              url: str = "", params: dict | None = None):
    """作用域：把本段请求的响应攒起来，**退出时**合并落盘成一份。

    用作用域而不是"每次请求写一次"，是因为**分页会把前页覆盖掉**（见模块头）。
    `http` 仅用于挂本次统计（`raw_written` / `raw_files` / `raw_failed`）；
    也可传 `None`（不统计）。开关关闭时 `with ... as w` 拿到的仍是可用对象
    （`feed()` 空转、`flush()` 返回 0），调用方无需判空分支。
    """
    w = RawWriter(domain=domain if _on() else "", day=day, ident=ident,
                  url=url, params=params)
    if not _on():
        w.domain = ""                    # 开关关：连缓冲都不建
    try:
        yield w
    finally:
        st = w.flush()
        for attr, inc in (("raw_written", st["chunks"]), ("raw_files", st["files"]),
                          ("raw_failed", st.get("failed", 0))):
            if http is not None and hasattr(http, attr):
                try:
                    setattr(http, attr, getattr(http, attr) + int(inc))
                except Exception:                    # noqa: BLE001
                    pass


def read_back(domain: str, day: str, ident: str) -> bytes | None:
    """读回源原样字节（薄封装，便于对拍脚本少 import 一次）。"""
    import 原始层 as _R
    return _R.read(domain, day, ident)
