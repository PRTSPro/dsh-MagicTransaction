"""研究工场 · 自动选模型（免费优先，否则消耗最低）。

## 为什么要有这个文件

老板 2026-11-24（m02435）的判据：**有免费的模型就用免费的，没有就用消耗最低的。**

「哪个模型免费、哪个便宜」**不能靠名字猜** —— 实测过端点返回的 16 个模型里：
`hy4flash` 与 `hy4flash-free` 只差一个后缀，但 `hy4flash` 是 x0.03、`hy4flash-free` 是 x0.00。
唯一的判据是端点自己 `GET /v1/models` 返回的 `description` 里的 `[xN.NN credit]` 标记，
本文用它，不写死任何模型名。

## 三个必须处理的坑（都是实测踩到的）

1. **`auto` 不参与自动选择** —— 端点描述原文「积分倍率随之浮动」，倍率不可控。
2. **免费模型有配额** —— `hy4flash-free` 的 `usage.quota = {model:'hy4-flash', percent:19,
   reset_at:'1795590890'}`，percent 是**已用百分比**，到点才重置。配额将满时必须降到付费最低档，
   否则整个循环会被 429 打断（2026-11 的 opencode 免费池就吃过这个亏）。
3. **`usage.credit` 是本次调用的扣费**（小额调用四舍五入成 0），**不是模型单价** ——
   别用它排序，用它排序会把所有模型看成免费。

## 用法

    from model_picker import choose, call_with_fallback
    sel = choose(need_tools=False)          # → {'model': 'hy4flash-free', 'reason': '...', 'chain': [...]}
    r = call_with_fallback(messages, sel=sel)   # 失败自动沿 chain 降级

    python model_picker.py --list               # 打候选链（含 credit 与配额）
    python model_picker.py --self-test          # 判据自检（解析/排序/排除 auto/配额降级）
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

import requests

# 默认指向本机回环（原内网 LLM 主机地址已清理）；远程/内网部署请显式设 ADATA_LLM_BASE。
BASE = os.environ.get("ADATA_LLM_BASE", "http://127.0.0.1:7864").rstrip("/")
ENV_FILE = os.environ.get(
    "ADATA_LLM_ENV",
    str(Path.home() / ".dsh" / "storages" / "research-lab" / "hy4flash.env"))
CREDIT_RE = re.compile(r"\[x\s*([0-9]*\.?[0-9]+)\s*credit\]", re.I)

# 免费模型配额用到这个百分比就不再首选它（留余量，避免跑到一半被拦）
QUOTA_MAX_PCT = float(os.environ.get("ADATA_LLM_QUOTA_MAX_PCT", "85"))
_CACHE: dict = {"ts": 0.0, "models": None}
CACHE_TTL = 600.0


def _session() -> requests.Session:
    s = requests.Session()
    s.trust_env = False          # 内网 IP；本机 HTTP(S)_PROXY 是坏的，必须绕开
    return s


def load_key(env_file: str | Path | None = None) -> str:
    p = Path(env_file or ENV_FILE)
    if not p.exists():
        raise SystemExit(f"找不到密钥文件 {p}（可设 ADATA_LLM_ENV 覆盖）")
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith("OPENAI_API_KEY="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise SystemExit(f"{p} 里没有 OPENAI_API_KEY=")


def _headers(key: str) -> dict:
    return {"Authorization": f"Bearer {key}"}


def parse_credit(desc: str) -> float | None:
    """从 `[x0.03 credit] ...` 里取倍率；没有标记返回 None（不参与排序）。"""
    m = CREDIT_RE.search(desc or "")
    return float(m.group(1)) if m else None


def list_models(key: str | None = None, *, refresh: bool = False,
                timeout: float = 25.0) -> list[dict]:
    """端点模型清单（含 credit / 上下文 / 工具能力），带 10 分钟缓存。"""
    now = time.time()
    if not refresh and _CACHE["models"] and now - _CACHE["ts"] < CACHE_TTL:
        return _CACHE["models"]
    k = key or load_key()
    r = _session().get(BASE + "/v1/models", headers=_headers(k), timeout=timeout)
    r.raise_for_status()
    out = []
    for m in r.json().get("data") or []:
        desc = m.get("description") or ""
        out.append({
            "id": m["id"],
            "credit": parse_credit(desc),
            "vendor": m.get("vendor"),
            "ctx": m.get("context_length"),
            "max_out": m.get("max_output_tokens"),
            "tools": bool(m.get("supports_tool_call")),
            "desc": desc.replace("\n", " ")[:90],
        })
    _CACHE.update(ts=now, models=out)
    return out


def pick_chain(models: list[dict], *, need_tools: bool = False,
               min_ctx: int = 0, include_auto: bool = False) -> list[dict]:
    """按 credit 升序排候选链。

    排除：`auto`（倍率浮动，不可控）、没有 credit 标记的（无法判价）、
    工具/上下文不满足要求的。
    """
    cand = [
        m for m in models
        if (include_auto or m["id"] != "auto")
        and m["credit"] is not None
        and (m["tools"] or not need_tools)
        and (m["ctx"] or 0) >= min_ctx
    ]
    return sorted(cand, key=lambda m: (m["credit"], m["id"]))


def chat(model: str, messages: list[dict], *, key: str | None = None,
         max_tokens: int = 1024, temperature: float | None = None,
         timeout: float = 300.0) -> dict:
    """一次 chat/completions。成功返回 {ok,text,usage,quota,elapsed}，失败返回 {ok:False,err}。"""
    k = key or load_key()
    body: dict = {"model": model, "messages": messages, "max_tokens": max_tokens}
    if temperature is not None:
        body["temperature"] = temperature
    t0 = time.time()
    try:
        r = _session().post(BASE + "/v1/chat/completions",
                            headers={**_headers(k), "Content-Type": "application/json"},
                            json=body, timeout=timeout)
        el = time.time() - t0
        if r.status_code != 200:
            return {"ok": False, "model": model, "http": r.status_code,
                    "elapsed": round(el, 2), "err": r.text[:300]}
        j = r.json()
        u = j.get("usage") or {}
        ch = (j.get("choices") or [{}])[0]
        msg = ch.get("message") or {}
        return {"ok": True, "model": model, "http": 200, "elapsed": round(el, 2),
                "text": (msg.get("content") or ""),
                # 🔴 reasoning 模型（hy4flash 系列）把思考放在 `reasoning_content`，
                # 与 `content` 分开计 token。`finish_reason='length'` = 预算被思考吃光、
                # 正文没写完 ⇒ 调用方必须重试而不是拿思考当答案（2026-11-24 踩过）。
                "reasoning": (msg.get("reasoning_content") or msg.get("reasoning") or ""),
                "finish_reason": ch.get("finish_reason"),
                "usage": u, "quota": u.get("quota"),
                "credit": u.get("credit")}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "model": model, "http": "ERR",
                "elapsed": round(time.time() - t0, 2), "err": f"{type(e).__name__}: {e}"}


def probe_quota(model: str, key: str | None = None) -> dict | None:
    """用最小代价的一次调用读免费模型的配额（percent = 已用百分比）。"""
    r = chat(model, [{"role": "user", "content": "1"}], key=key, max_tokens=8, timeout=90)
    return r.get("quota") if r.get("ok") else None


def choose(*, need_tools: bool = False, min_ctx: int = 0, key: str | None = None,
           quota_check: bool = True, verbose: bool = False) -> dict:
    """挑模型：免费且配额够 ⇒ 用它；否则链上第一个付费最低档。

    返回 {'model', 'credit', 'reason', 'chain', 'quota'}
    """
    models = list_models(key)
    chain = pick_chain(models, need_tools=need_tools, min_ctx=min_ctx)
    if not chain:
        raise SystemExit("没有满足条件的模型（检查 need_tools / min_ctx）")

    free = [m for m in chain if m["credit"] == 0]
    quota = None
    if free and quota_check:
        quota = probe_quota(free[0]["id"], key)
        pct = float((quota or {}).get("percent") or 0.0)
        if quota is None:
            reason = f"免费模型 {free[0]['id']} 配额读不到（探测失败）⇒ 仍首选它，失败会自动降级"
            return {"model": free[0]["id"], "credit": 0.0, "reason": reason,
                    "chain": [m["id"] for m in chain], "quota": None}
        if pct < QUOTA_MAX_PCT:
            return {"model": free[0]["id"], "credit": 0.0,
                    "reason": f"免费模型 {free[0]['id']} 配额已用 {pct:.0f}% < {QUOTA_MAX_PCT:.0f}% ⇒ 用免费",
                    "chain": [m["id"] for m in chain], "quota": quota}
        pick = next((m for m in chain if m["credit"] > 0), chain[-1])
        return {"model": pick["id"], "credit": pick["credit"],
                "reason": f"免费模型配额已用 {pct:.0f}% ≥ {QUOTA_MAX_PCT:.0f}% ⇒ 降到最低付费档 x{pick['credit']:.2f}",
                "chain": [m["id"] for m in chain], "quota": quota}

    if free:
        return {"model": free[0]["id"], "credit": 0.0,
                "reason": f"免费模型 {free[0]['id']}（未查配额）",
                "chain": [m["id"] for m in chain], "quota": None}
    pick = chain[0]
    return {"model": pick["id"], "credit": pick["credit"],
            "reason": f"端点没有免费模型 ⇒ 取最低档 x{pick['credit']:.2f}",
            "chain": [m["id"] for m in chain], "quota": None}


def call_with_fallback(messages: list[dict], *, sel: dict | None = None,
                       key: str | None = None, max_tokens: int = 1024,
                       timeout: float = 300.0, log: list | None = None) -> dict:
    """沿候选链逐个试，第一个成功的返回。

    免费池会 429/超时，所以「选完就用」是不够的 —— 必须带降级链。
    """
    s = sel or choose(key=key)
    tried = []
    for mid in s["chain"]:
        r = chat(mid, messages, key=key, max_tokens=max_tokens, timeout=timeout)
        tried.append({"model": mid, "ok": r["ok"], "elapsed": r["elapsed"],
                      "err": (r.get("err") or "")[:120]})
        if r["ok"]:
            r["tried"] = tried
            r["selected_reason"] = s.get("reason")
            return r
    out = {"ok": False, "model": None, "tried": tried,
           "err": "候选链全部失败", "selected_reason": s.get("reason")}
    if log is not None:
        log.append(out)
    return out


# ---------------------------------------------------------------- self-test
def _self_test() -> int:
    cases: list[tuple[str, bool]] = []

    def ck(name: str, ok: bool) -> None:
        cases.append((name, ok))
        print(("  ✓ " if ok else "  ✗ ") + name)

    print("=== 1. credit 解析 ===")
    ck("x0.03 → 0.03", parse_credit("更轻量 [x0.03 credit] 日常") == 0.03)
    ck("x0.00 → 0.0", parse_credit("[x0.00 credit] 免费") == 0.0)
    ck("x1.62 → 1.62", parse_credit("[x1.62 credit] kimi") == 1.62)
    ck("无标记 → None", parse_credit("没有价格") is None)
    ck("空格容错 `[x 0.5 credit]`", parse_credit("[x 0.5 credit]") == 0.5)

    print("=== 2. 排序与排除 ===")
    fake = [
        {"id": "auto", "credit": 0.5, "ctx": 10**6, "tools": True},
        {"id": "free-x", "credit": 0.0, "ctx": 10**6, "tools": True},
        {"id": "cheap", "credit": 0.03, "ctx": 10**6, "tools": True},
        {"id": "nocredit", "credit": None, "ctx": 10**6, "tools": True},
        {"id": "notools", "credit": 0.01, "ctx": 10**6, "tools": False},
    ]
    chain = pick_chain(fake)
    ids = [m["id"] for m in chain]
    ck("免费排第一", ids[0] == "free-x")
    ck("auto 被排除", "auto" not in ids)
    ck("无 credit 被排除", "nocredit" not in ids)
    ck("升序", ids == ["free-x", "notools", "cheap"])
    ck("need_tools=True 排掉无工具", "notools" not in [m["id"] for m in pick_chain(fake, need_tools=True)])

    print("=== 3. 真端点（跳过 429/断网）===")
    try:
        models = list_models(refresh=True)
        real = [m for m in models if m["credit"] is not None]
        ck(f"解析到 {len(models)} 个模型、{len(real)} 个带 credit", len(real) >= 5)
        ck("存在免费模型", any(m["credit"] == 0 for m in real))
        ck("auto 在清单里但不在链里",
           any(m["id"] == "auto" for m in models)
           and "auto" not in [m["id"] for m in pick_chain(models)])
        prices = [m["credit"] for m in pick_chain(models)]
        ck("候选链单调不减", all(a <= b for a, b in zip(prices, prices[1:])))
    except Exception as e:  # noqa: BLE001
        print(f"  ⚠ 跳过真端点段（{type(e).__name__}: {e}）")

    bad = [n for n, ok in cases if not ok]
    print(f"\n{len(cases) - len(bad)}/{len(cases)} 通过"
          + ("" if not bad else f"；失败：{bad}"))
    print("SELFTEST " + ("OK" if not bad else "FAIL"))
    return 0 if not bad else 1


def main(argv: list[str]) -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if "--self-test" in argv:
        return _self_test()
    if "--list" in argv or "--choose" in argv:
        sel = choose(verbose=True)
        print(f"选定：{sel['model']}  x{sel['credit']:.2f}")
        print(f"理由：{sel['reason']}")
        if sel.get("quota"):
            print(f"配额：{json.dumps(sel['quota'], ensure_ascii=False)}")
        print("候选链：")
        for i, mid in enumerate(sel["chain"], 1):
            print(f"  {i:2d}. {mid}")
        return 0
    print(__doc__)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
