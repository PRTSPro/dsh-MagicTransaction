# -*- coding: utf-8 -*-
r"""active.py —— **活跃策略指针**（P3 交付层）：让"换策略"变成换一个文件，而不是重建镜像。

## 0. 它解决什么

策略文件原先**烤在镜像里** ⇒ 改一行参数也要 `docker build`（数分钟）+ 传 1.2GB + `compose up`。
而实测：加载器能读**任意路径**、引擎**每轮起子进程重读策略** ⇒ 根本不用重建。
于是把策略放到挂载卷 `<state>/strategies/<name>.py`，再放一个指针 `<state>/active_strategy.json`：

```json
{"schema": 1, "name": "crypto_magic_r1_b", "path": "/state/strategies/crypto_magic_r1_b.py",
 "sha256": "…", "sha8": "4fb3630c", "interval": "5m", "mode": "layer_event",
 "deployed_at": "2026-10-28T14:10:00Z", "by": "远端实盘.py deploy-strategy",
 "gates": {"admission": {...}, "parity": {...}, "window": {...}},
 "waiver": null}
```

## 1. 解析优先级（`resolve()`，**全链路唯一**）

```
显式参数（CLI --strategy） > 活跃指针 > 环境变量 ADATA_CRYPTO_STRATEGY_FILE > 内置缺省
```

## 2. 🔴 fail-closed 三条（这是本模块最重要的部分）

1. **指针存在但读不出/字段不全** ⇒ 抛 `PointerError`，**不回落** 到 env ——
   "悄悄跑成另一支"是最难查的故障（2026-10-28 已在 env 那条路上踩过）；
2. **指针指向的文件不存在** ⇒ 抛（部署没传完就别切）；
3. **`sha256` 对不上** ⇒ 抛（文件被改过却没重新部署 ⇒ 指针里的"部署时字节"是假的）。

`status` / `preflight` 走 `peek()`：**不抛**，把错误写进返回里（观测接口不该让整个自检崩掉）。

## 3. 用法

```bash
%PY% -m live_crypto.active show        # 现在跑的是哪支（含指针/来源/sha 校验结果）
%PY% -m live_crypto.active validate    # 只校验，rc=0/1
%PY% -m live_crypto.active path        # 只打印解析到的路径
```
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

try:                                       # GBK 控制台不炸（项目铁律 14）
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:                          # pragma: no cover
    pass

POINTER_NAME = "active_strategy.json"
STRATEGY_SUBDIR = "strategies"
SCHEMA = 1
REQUIRED = ("schema", "name", "path", "sha256", "deployed_at")


class PointerError(RuntimeError):
    """指针坏了 / 指向的文件不在 / sha 对不上 —— **一律 fail-closed**（不回落 env）。"""


def _state_dir(state_dir: Any = None) -> Path:
    """与 `magic._state()` / `bars_cache._state_dir()` **同源**。"""
    if state_dir:
        return Path(state_dir)
    return Path(os.environ.get("ADATA_STATE_DIR") or os.environ.get("LIVE_DATA") or ".")


def pointer_path(state_dir: Any = None) -> Path:
    return _state_dir(state_dir) / POINTER_NAME


def strategies_dir(state_dir: Any = None) -> Path:
    return _state_dir(state_dir) / STRATEGY_SUBDIR


def sha256_of(path: Any) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# ────────────────────────────── 读 / 校验 / 写 ──────────────────────────────

def load_pointer(state_dir: Any = None) -> dict | None:
    """读指针：**不存在 ⇒ None**；存在但坏 ⇒ `PointerError`（不回落）。"""
    p = pointer_path(state_dir)
    if not p.exists():
        return None
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:                                 # noqa: BLE001
        raise PointerError(f"活跃指针读不出（{p}）：{type(e).__name__}: {str(e)[:160]}") from None
    if not isinstance(doc, dict):
        raise PointerError(f"活跃指针不是对象（{p}）：{type(doc).__name__}")
    miss = [k for k in REQUIRED if not str(doc.get(k) or "").strip()]
    if miss:
        raise PointerError(f"活跃指针缺字段 {miss}（{p}）⇒ 拒绝启动（不回落 env）")
    try:
        _schema = int(doc.get("schema") or 0)
    except (TypeError, ValueError):
        raise PointerError(f"活跃指针 schema 不是整数：{doc.get('schema')!r}（{p}）") from None
    if _schema != SCHEMA:
        raise PointerError(f"活跃指针 schema={doc.get('schema')} ≠ {SCHEMA}（{p}）")
    return doc


def validate(doc: dict, *, state_dir: Any = None) -> Path:
    """指针 → 策略文件路径；文件不在 / sha 不符 ⇒ `PointerError`。"""
    raw = str(doc.get("path") or "")
    p = Path(raw)
    if not p.is_absolute():
        # 相对路径按 state 目录解析（容器里指针写的是 /state/... 绝对路径，这里只是兜底）
        cand = strategies_dir(state_dir) / p.name
        p = cand if cand.exists() else p
    if not p.exists():
        raise PointerError(f"指针指向的策略文件不存在：{p}（部署没传完？）")
    want = str(doc.get("sha256") or "")
    got = sha256_of(p)
    if want and got != want:
        raise PointerError(
            f"策略文件与指针记录的 sha256 不符：{p}\n  指针 {want[:16]}… ≠ 实际 {got[:16]}…"
            f"（文件被改过却没重新部署 ⇒ 指针里的字节指纹失效）")
    return p


def peek(state_dir: Any = None) -> dict:
    """**观测**接口（`status`/`preflight`）：永不抛，把问题写进 `error`。"""
    out: dict[str, Any] = {"pointer": str(pointer_path(state_dir)), "present": False,
                           "ok": False, "error": None, "doc": None, "resolved": None}
    try:
        doc = load_pointer(state_dir)
        if doc is None:
            out["ok"] = True
            out["error"] = None
            out["state"] = "无指针（走 env / 内置缺省）"
            return out
        out["present"] = True
        out["doc"] = doc
        out["resolved"] = str(validate(doc, state_dir=state_dir))
        # DEF-20261028-09：指针有没有绑"被准入的那一版 sha"（**只报不拦**，见 admission_binding）
        out["binding"] = admission_binding(doc)
        out["ok"] = True
        out["state"] = "指针生效"
    except PointerError as e:
        out["error"] = str(e)
        out["state"] = "指针坏了 ⇒ 引擎会拒绝启动（fail-closed）"
    except Exception as e:                                 # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {str(e)[:160]}"
        out["state"] = "指针检查异常"
    return out


def admission_binding(doc: dict | None) -> dict:
    """从指针的 `gates` 里取**被准入的那一版 sha**（DEF-20261028-09）。

    返回 `{"bound", "admitted_sha256", "run_sha256", "matches_pointer_sha", "waived"}`：

    * `bound`：指针里**有没有** sha 绑定（老指针没有 ⇒ False，**不据此拒启动** ——
      对存量部署 fail-closed 会造成"重启即停机"，那比缺陷更坏；升级路径 = 下次部署自动写入）；
    * `matches_pointer_sha`：被准入的 sha 与指针记的 `sha256`（= 真正要跑的那份字节）是否一致。
    """
    doc = doc or {}
    gates = doc.get("gates") or {}
    adm = gates.get("G2 准入") or gates.get("admission") or {}
    b = adm.get("binding") or {}
    admitted = (str(b.get("file_sha256") or "").strip()
                or str(doc.get("admitted_sha256") or "").strip())
    run_sha = str(b.get("run_sha256") or "").strip()
    ptr_sha = str(doc.get("sha256") or "").strip()
    return {"bound": bool(admitted),
            "admitted_sha256": admitted or None,
            "admitted_sha8": (admitted[:8] if admitted else None),
            "run_sha256": run_sha or None,
            "matches_pointer_sha": (None if not admitted or not ptr_sha else admitted == ptr_sha),
            "waived": bool(doc.get("waiver")) or bool(adm.get("waiver"))}


def write_pointer(doc: dict, *, state_dir: Any = None) -> Path:
    """原子写指针（`.tmp` + `os.replace`；绝不文本模式截断式写，见已知陷阱 8）。

    🔴 DEF-20261028-09（2026-11-01）：**准入证据必须与要部署的字节同版**。
    两条规则（只作用于**部署链路**，不影响读路径 —— 存量指针照旧可读可跑）：

    1. 指针自动记下 `admitted_sha256`（提准入那道闸门的 `binding.file_sha256`），
       让"这一版是被哪个 sha 的证据准入的"成为**指针自带的事实**，而不是日志里的一句话；
    2. 若准入闸门报了 `binding.match is False`（证据不是这一版）**且没有 waiver** ⇒
       **拒绝写指针**（= 拒绝这次部署）。
    """
    out = dict(doc)
    out["schema"] = SCHEMA                      # schema 由本模块补，调用方不用记（先补再校验）
    out.setdefault("deployed_at", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    b = admission_binding(out)
    if b["bound"] and not out.get("admitted_sha256"):
        out["admitted_sha256"] = b["admitted_sha256"]
    if b["matches_pointer_sha"] is False and not b["waived"]:
        raise PointerError(
            f"拒绝写指针：准入证据的 sha256 {str(b['admitted_sha256'])[:16]}… "
            f"≠ 待部署文件 sha256 {str(out.get('sha256'))[:16]}…"
            f"（回测产物不是这一版 ⇒ 先重跑本版回测；确要越过请走 --force 记 waiver）")
    miss = [k for k in REQUIRED if not str(out.get(k) or "").strip()]
    if miss:
        raise PointerError(f"写指针缺字段 {miss}")
    p = pointer_path(state_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    with open(tmp, "wb") as f:
        f.write(json.dumps(out, ensure_ascii=False, indent=1).encode("utf-8"))
    os.replace(tmp, p)
    return p


def clear_pointer(*, state_dir: Any = None) -> bool:
    p = pointer_path(state_dir)
    if p.exists():
        p.unlink()
        return True
    return False


# ────────────────────────────── 解析（引擎入口用这一个） ──────────────────────────────

def resolve(explicit: str | None = None, *, state_dir: Any = None,
            default: Path | None = None) -> tuple[Path, str]:
    """解析"这一轮到底跑哪支策略" → `(path, source)`；`source ∈ explicit/pointer/env/default`。

    🔴 指针存在但坏 ⇒ 抛 `PointerError`（**不回落**）—— 见模块头 §2。
    """
    if explicit:
        return Path(explicit), "explicit"
    doc = load_pointer(state_dir)              # 坏指针在这里抛
    if doc is not None:
        return validate(doc, state_dir=state_dir), "pointer"
    env = (os.environ.get("ADATA_CRYPTO_STRATEGY_FILE") or "").strip()
    if env:
        return Path(env), "env"
    if default is None:
        raise PointerError("既无显式路径 / 指针 / 环境变量，也没给内置缺省 ⇒ 无法解析策略")
    return Path(default), "default"


# ────────────────────────────── CLI ──────────────────────────────

def _human(d: dict) -> str:
    if d.get("error"):
        return f"指针状态：{d['state']}\n  位置 {d['pointer']}\n  ✗ {d['error']}"
    if not d["present"]:
        return f"指针状态：{d['state']}\n  位置 {d['pointer']}"
    doc = d["doc"] or {}
    g = doc.get("gates") or {}
    bits = [f"指针状态：{d['state']}", f"  策略 {doc.get('name')}｜周期 {doc.get('interval')}｜"
            f"模式 {doc.get('mode')}｜sha8 {str(doc.get('sha256'))[:8]}",
            f"  文件 {d['resolved']}", f"  部署于 {doc.get('deployed_at')} by {doc.get('by')}"]
    if g:
        adm = g.get("admission") or g.get("G2 准入") or {}
        par = g.get("parity") or g.get("G4 窗口 parity") or {}
        bits.append(f"  闸门：准入={adm.get('verdict')}｜窗口={g.get('window')}｜"
                    f"parity={par.get('ok')}")
    b = d.get("binding") or {}
    if b.get("bound"):
        bits.append(f"  准入绑定 sha8 {b.get('admitted_sha8')}"
                    f"｜与被部署字节{'一致' if b.get('matches_pointer_sha') else '**不一致**'}")
    else:
        bits.append("  准入绑定 —（老指针没记被准入的 sha；下次 deploy-strategy 自动补上）")
    if doc.get("waiver"):
        bits.append(f"  ⚠️ 带豁免：{doc['waiver']}")
    return "\n".join(bits)


def engine_view(state_dir: Any = None) -> dict:
    """**引擎视角**：走 `intraday.load_spec(None)`，报告它实际会跑哪一支（含来源与文件 sha8）。

    与 `peek()` 的分工：`peek()` 只说"指针状态"；本函数说"**引擎真会加载的那支**"。
    部署验收必须用这个而不是 `peek()` —— 2026-10-28 验收 D2 就是这样漏的：
    `active show` 报"指针生效"，而 `scheduler` 把 env 当显式参数传下去，引擎实际跑 env 那支。
    """
    from .intraday import load_spec                            # noqa: PLC0415

    out: dict[str, Any] = {"ok": False, "error": None}
    try:
        spec = load_spec(None, state_dir=state_dir)
        p = Path(str(spec.get("path") or ""))
        sha = sha256_of(p) if p.exists() else None
        out.update({"ok": True, "name": spec.get("name"), "source": spec.get("source"),
                    "path": str(p), "interval": spec.get("interval"),
                    "mode": spec.get("mode"), "sha8": (sha[:8] if sha else None), "sha256": sha})
    except Exception as e:                                     # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {str(e)[:200]}"
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="live_crypto.active",
                                 description="活跃策略指针：show / validate / path / engine")
    ap.add_argument("cmd", choices=["show", "validate", "path", "engine"])
    ap.add_argument("--state", default=None, help="state 目录（缺省 = ADATA_STATE_DIR）")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "engine":
        ev = engine_view(a.state)
        if a.json:
            print(json.dumps(ev, ensure_ascii=False))
        elif ev["ok"]:
            print(f"引擎将加载：{ev.get('name')}｜来源 {ev.get('source')}｜周期 {ev.get('interval')}"
                  f"｜sha8 {ev.get('sha8')}")
        else:
            print(f"引擎解析失败：{ev['error']}")
        return 0 if ev["ok"] else 1
    d = peek(a.state)
    if a.cmd == "path":
        print(d["resolved"] or d["pointer"])
        return 0 if d["ok"] else 1
    if a.json:
        print(json.dumps(d, ensure_ascii=False, indent=1))
    else:
        print(_human(d))
    return 0 if d["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
