# -*- coding: utf-8 -*-
r"""probe_guard.py —— 演练/探针的**账户护栏**（`DEF-20261111-21`）。

## 为什么有它（2026-11-11 事故原文）

另一个会话把 `/state/probe/_testnet_stop_probe.py` 用 `远端实盘.py exec` 送进容器跑，脚本用
`UmClient.place_order(...)` **直连交易所**、**用的是引擎账户的凭据** ⇒ `fills` 里多出 14 笔
`client_order_id = NULL` 的成交（引擎没写 `orders`）⇒ 对账 14 条 `EXTRA_ORDER`
⇒ `preflight` BLOCKED / 容器 `unhealthy` 23 轮 / 判据红了 **1h55m 无人知**。
当时**没有任何机器判据**拦"探针不许用引擎账户"——只有一句"人记得就别做"。

## 三条硬规则（本模块把它们变成**机制**，不是纪律）

1. **探针只许沙箱**：`env` 只接受 `testnet`；`live`（主网、真钱）**硬拒**，不是告警、不看配置开关。
   同时校验 `base_url`：即便 `env` 写成 `testnet`，只要 host 是主网（`fapi.binance.com`）也拒
   —— 事故形态之一就是"以为在 testnet"。
2. **探针只许专用凭据**：必须由 `ADATA_PROBE_API_KEY` / `ADATA_PROBE_API_SECRET` **显式**提供，
   且指纹**不得等于引擎凭据**（`BINANCE_API_KEY` / `ADATA_CRYPTO_API_KEY` / `ADATA_API_KEY`）
   ⇒ 复用引擎 key 一律拒（那正是台账被污染的直接原因）。
3. **拒了就留痕**：每次判定（`allowed` / `refused`）追加一行 `<state>/probe_guard.jsonl`：
   谁（用户@主机 + 是否容器）、目标（env + base_url + **key 指纹前 8 位**）、原因、时刻。
   **凭据本体永不落盘**（本模块只算 sha256 前 12 位）。

## 纵深防御

`probe_client()` 返回的客户端带 `probe_mode=True`；`UmClient.place_order` / `place_algo_stop`
在**发请求之前**会再调一次 `require_sandbox_account()`（见 `binance_um.py` 的两处调用）。
即便有人绕过本模块自己 new 一个 client，只要标了 `probe_mode` 也照样被拒。

## 用法

```python
from live_crypto.probe_guard import probe_client

c = probe_client(purpose="STOP_MARKET(closePosition=true) 行为验证")  # 非沙箱/复用引擎 key ⇒ 直接抛
try:
    c.place_order(...)
finally:
    c.close()
```

⚠️ 本模块**不判断**探针该不该跑、跑多大、跑完谁来复原台账 —— 那是任务书的事。
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

#: 探针允许的沙箱环境（`UmClient.ENVS` 里只有 testnet/live；主网永不在此列）
SANDBOX_ENVS: tuple[str, ...] = ("testnet",)
#: 专用探针凭据的环境变量名（**与引擎凭据刻意分开**）
PROBE_ENV_KEY = "ADATA_PROBE_ENV"
PROBE_API_KEY = "ADATA_PROBE_API_KEY"
PROBE_API_SECRET = "ADATA_PROBE_API_SECRET"
#: 引擎凭据的候选变量名（任何一个的指纹都不许出现在探针客户端上）
ENGINE_KEY_VARS: tuple[str, ...] = ("BINANCE_API_KEY", "ADATA_CRYPTO_API_KEY", "ADATA_API_KEY")
#: 主网 host 特征（用来兜住"env 写 testnet 但 base_url 指主网"这种事故形态）
LIVE_HOST_MARKERS: tuple[str, ...] = ("fapi.binance.com", "api.binance.com",
                                      "fapi.binance.info", "api.binance.info")
#: 判定台账文件名（落在 `<state>/` 下；是本单声明的**约定产物**，不是野文件）
LEDGER_NAME = "probe_guard.jsonl"
#: `远端实盘.py exec` **缺省剥离**的引擎凭据/执行开关（B + 收紧，2026-12-01 老板批）。
#: 剥掉之后脚本**根本没有**"用引擎账户下单"这条路；要凭据必须显式 `--with-engine-creds` 并留痕。
ENGINE_ENV_VARS: tuple[str, ...] = (
    "ADATA_CRYPTO_EXEC",            # 引擎执行开关（live/testnet/off）
    "BINANCE_API_KEY", "BINANCE_API_SECRET",
    "ADATA_CRYPTO_API_KEY", "ADATA_CRYPTO_API_SECRET",
    "ADATA_API_KEY", "ADATA_API_SECRET",
)
#: `--with-engine-creds` 的台账（与 `probe_guard.jsonl` **同族同格式**，单独一份便于 grep）
EXEC_LEDGER_NAME = "exec_engine_creds.jsonl"


class ProbeRefused(RuntimeError):
    """探针被判红：**在发出任何请求之前**抛出（fail-closed）。"""


def key_fingerprint(secret: str | None) -> str:
    """凭据指纹（sha256 前 12 位）。空串 ⇒ `""`。**永不返回凭据本体。**"""
    s = str(secret or "")
    if not s:
        return ""
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:12]


def _environ(environ: dict | None = None) -> dict:
    return dict(os.environ if environ is None else environ)


def engine_key_fingerprints(environ: dict | None = None) -> dict[str, str]:
    """引擎凭据的指纹表 `{变量名: 指纹}`（空值不登记）。"""
    env = _environ(environ)
    out: dict[str, str] = {}
    for name in ENGINE_KEY_VARS:
        fp = key_fingerprint(env.get(name))
        if fp:
            out[name] = fp
    return out


def is_live_target(*, env: str | None, base_url: str | None = None) -> bool:
    """目标是不是**主网/真钱**。两条路任一命中即判是：`env != 沙箱`、或 host 落在主网域名里。"""
    e = str(env or "").strip().lower()
    if e and e not in SANDBOX_ENVS:
        return True
    b = str(base_url or "").strip().lower()
    if not b:
        return False
    host = b.split("://", 1)[-1].split("/", 1)[0]
    if "testnet" in host:                      # testnet.binancefuture.com 之类
        return False
    return any(m in host for m in LIVE_HOST_MARKERS)


def whoami() -> str:
    """留痕用身份串：`用户@主机`（容器里再加 `[container]`）。不含任何凭据。"""
    user = (os.environ.get("USERNAME") or os.environ.get("USER") or "?")
    host = (os.environ.get("COMPUTERNAME") or os.environ.get("HOSTNAME") or "?")
    tag = " [container]" if Path("/.dockerenv").exists() else ""
    return f"{user}@{host}{tag}"


def _ledger_path(state_dir: str | Path | None) -> Path | None:
    if not state_dir:
        return None
    return Path(state_dir) / LEDGER_NAME


def append_ledger(state_dir: str | Path | None, record: dict,
                  name: str = LEDGER_NAME) -> Path | None:
    """追加一行判定台账（**best-effort**：写失败绝不掩盖拒绝本身）。"""
    if not state_dir:
        return None
    p = Path(state_dir) / name
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
        return p
    except OSError:
        return None


# ─────────────── `exec` 只读命令白名单（A1 / DEF-20261111-21，2026-12-02）───────────────
#: 允许走 `远端实盘.py exec` 的**只读命令前缀**（白名单，不是黑名单）。
#:
#: 为什么要有：2026-11-11 事故的**入口就是 `exec`** —— 有人用它把探针送进容器，还手建了
#: `/state/crypto/probe/`。P12（`preflight.py` 白名单）只能**事后点名**，挡不住写入；
#: 2026-12-01 的凭据剥离堵的是"用引擎 key 下单"，**没堵住"往 /state 写非白名单产物"**这一路。
#: 本白名单补的就是它：只放只读 CLI；写动作必须显式 `--allow-any --purpose`（审计 + 台账留痕）。
EXEC_READONLY_PREFIXES: tuple[str, ...] = (
    "live ", "live_crypto ", "strategies", "status", "doctor", "version",
)

#: 出现任意一个就**直接拒**（写 / 串联 / 重定向 / 内联执行）。
#: 光有前缀白名单不够 —— `live daily; rm -rf /state` 也"以 live 开头"，必须再有一道 token 闸。
EXEC_DENY_TOKENS: tuple[str, ...] = (
    ";", "&&", "||", "|", ">", "<", "`", "$(", "${", "\n", "\r",
    " sh -c", " bash -c", " python -c", " python3 -c",
    " rm ", " mv ", " cp ", " mkdir ", " touch ", " chmod ", " chown ",
    " tee ", " dd ", " truncate", " ln ", " sed -i",
)


def judge_exec_command(cmd: str, *, allow_any: bool = False) -> dict:
    """`exec` 的**命令闸**：只读白名单 + 危险 token 双闸（fail-closed，纯函数、不落盘）。

    返回 `{"allowed", "decision", "reason"}`，`decision ∈ {"readonly", "allow_any", "denied"}`。

    · 缺省（`allow_any=False`）：必须以 `EXEC_READONLY_PREFIXES` 之一开头**且**不含
      `EXEC_DENY_TOKENS` 任意一个 ⇒ 才放行（正常只读运维的形态）；
    · `allow_any=True`：跳过两道检查，但**调用方必须要求 `--purpose` 并留痕**
      （与 `--with-engine-creds` 同一模式：缺省严、显式放、每次都记账）。
    """
    s = str(cmd or "").strip()
    if not s:
        return {"allowed": False, "decision": "denied", "reason": "空命令"}
    if allow_any:
        return {"allowed": True, "decision": "allow_any", "reason": "--allow-any 显式放开"}
    low = s.lower()
    hits = [t for t in EXEC_DENY_TOKENS if t in low]
    if hits:
        return {"allowed": False, "decision": "denied",
                "reason": (f"命令含写/串联/重定向 token {hits[:4]} ⇒ 拒。"
                           f"确需写操作：`--allow-any --purpose \"<一句话用途>\"`（审计留痕）；"
                           f"只读运维请走白名单：{list(EXEC_READONLY_PREFIXES)}")}
    if not any(low.startswith(p) for p in EXEC_READONLY_PREFIXES):
        return {"allowed": False, "decision": "denied",
                "reason": (f"命令不在只读白名单（{list(EXEC_READONLY_PREFIXES)}）⇒ 拒。"
                           f"确需其它命令：`--allow-any --purpose \"<一句话用途>\"`（审计留痕）")}
    return {"allowed": True, "decision": "readonly", "reason": "只读白名单命中"}


def env_strip_flags(vars: tuple[str, ...] | None = None) -> str:
    """`env -u A -u B …` 的开关串（给 `docker exec … env <flags> …` 用）。"""
    return " ".join(f"-u {v}" for v in (vars or ENGINE_ENV_VARS))


def build_exec_env(*, with_engine_creds: bool = False, purpose: str = "",
                   state_dir: str | Path | None = None, who: str | None = None,
                   aux: dict | None = None, environ: dict | None = None) -> dict:
    """`远端实盘.py exec` 的**环境决定**（纯函数 + 留痕）。2026-12-01 老板批「B + 收紧」。

    默认（`with_engine_creds=False`）⇒ 返回**剥离串**：`docker exec … env -u BINANCE_API_KEY …`
    ⇒ 脚本进程里**没有**引擎凭据，也就不存在"拿引擎账户下单"这条路径（事故 2026-11-11）。

    `with_engine_creds=True` ⇒ ① `purpose` **必填**（空 ⇒ `ProbeRefused`，fail-closed）；
    ② **每次都写**一行 `<state>/exec_engine_creds.jsonl`（who / 用途 / 目标 / at）——不是"首次"；
    ③ 返回的 `flags` 不含 `-u`，即显式把凭据还给脚本。

    ⚠️ 给了凭据**不等于**能下单：`UmClient.place_order` 的探针拦截照旧生效（纵深防御不撤）。

    返回 `{"flags", "decision", "vars", "record"}`。
    """
    envd = _environ(environ)
    rec: dict[str, Any] = {
        "kind": "exec_engine_creds",
        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "who": who or whoami(),
        "purpose": str(purpose or "")[:200],
        "target": dict(aux or {}),
        "engine_vars": list(ENGINE_ENV_VARS),
    }
    if not with_engine_creds:
        return {"flags": env_strip_flags(), "decision": "stripped",
                "vars": list(ENGINE_ENV_VARS), "record": rec}
    if not str(purpose or "").strip():
        rec.update({"decision": "refused", "reason": "带 --with-engine-creds 但没给用途"})
        append_ledger(state_dir, rec, name=EXEC_LEDGER_NAME)
        raise ProbeRefused(
            "`--with-engine-creds` **必须**同时给 `--purpose <一句话用途>`："
            "引擎凭据一旦进容器就等于「可以把测试单打到引擎账户上」（2026-11-11 事故），"
            "每一次都必须可追溯")
    rec.update({"decision": "engine_creds",
                "env_has_engine_key": bool(envd.get("BINANCE_API_KEY"))})
    append_ledger(state_dir, rec, name=EXEC_LEDGER_NAME)
    return {"flags": "", "decision": "engine_creds", "vars": [], "record": rec}


def require_sandbox_account(*, env: str, api_key: str | None = "", base_url: str | None = "",
                            purpose: str = "", state_dir: str | Path | None = None,
                            environ: dict | None = None, who: str | None = None) -> dict:
    """判「这个账户能不能给探针用」。**放行返回 dict；否则先留痕再抛 `ProbeRefused`。**

    拒绝理由按顺序：① 目标不是沙箱；② 缺专用探针凭据；③ 凭据与引擎凭据同指纹。
    """
    envd = _environ(environ)
    fp = key_fingerprint(api_key)
    rec: dict[str, Any] = {
        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "who": who or whoami(), "purpose": str(purpose or "")[:200],
        "target": {"env": str(env or ""), "base_url": str(base_url or ""),
                   "key_fp": fp, "key_fp_src": PROBE_API_KEY},
    }
    reason = ""
    if is_live_target(env=env, base_url=base_url):
        reason = (f"目标账户不是沙箱（env={env!r}、base_url={base_url or '—'}）⇒ 探针只许 "
                  f"{'/'.join(SANDBOX_ENVS)}：任何指向实盘账户的下单一律硬拒")
    elif not fp:
        reason = (f"缺少**专用**探针凭据（{PROBE_API_KEY}）⇒ 拒绝运行：不许复用引擎凭据"
                  f"（2026-11-11 的 14 笔孤儿成交就是这么来的）")
    else:
        eng = engine_key_fingerprints(envd)
        hit = [name for name, efp in eng.items() if efp == fp]
        if hit:
            reason = (f"探针凭据与引擎凭据同指纹（{hit[0]}）⇒ 拒绝运行：会在引擎账户上留下"
                      f"无 client_order_id 的成交，污染对账（DEF-20261111-21）")
    if reason:
        rec.update({"decision": "refused", "reason": reason})
        append_ledger(state_dir, rec)
        raise ProbeRefused(reason)
    rec.update({"decision": "allowed"})
    append_ledger(state_dir, rec)
    return rec


def probe_client(*, purpose: str = "", env: str | None = None,
                 state_dir: str | Path | None = None, environ: dict | None = None,
                 **http_kw: Any):
    """构造**唯一允许**的探针客户端：沙箱 env + 专用凭据 + `probe_mode=True`。

    凭据只从 `ADATA_PROBE_API_KEY` / `ADATA_PROBE_API_SECRET` 取 —— **不回退**到引擎变量
    （回退就等于允许"复用引擎 key"，那是事故根因）。判不过 ⇒ `ProbeRefused`（发请求前）。
    """
    from .binance_um import ENVS as _UM_ENVS, UmClient          # noqa: PLC0415

    envd = _environ(environ)
    target_env = str(env or envd.get(PROBE_ENV_KEY) or SANDBOX_ENVS[0]).strip().lower()
    key = envd.get(PROBE_API_KEY) or ""
    secret = envd.get(PROBE_API_SECRET) or ""
    base_url = ""
    try:
        base_url = _UM_ENVS.get(target_env, "")
    except Exception:                                          # noqa: BLE001
        base_url = ""
    require_sandbox_account(env=target_env, api_key=key, base_url=base_url,
                            purpose=purpose, state_dir=state_dir, environ=envd)
    c = UmClient(env=target_env, api_key=key, api_secret=secret, **http_kw)
    c.probe_mode = True
    c.probe_state_dir = state_dir
    c.probe_purpose = purpose
    return c
