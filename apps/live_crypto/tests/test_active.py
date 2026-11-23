# -*- coding: utf-8 -*-
r"""test_active.py —— **活跃策略指针**（P3）的变红回归。

跑法：`%PY% apps\live_crypto\tests\test_active.py`

## 判据取向（每条都能变红）

| 用例 | 判什么 | 怎么让它红 |
|:--|:--|:--|
| A1 没有指针 | `resolve()` 走 env / 内置缺省，`peek.ok=True` | 把"没指针"当错误 ⇒ 红 |
| A2 指针生效 | 指针 + sha 对 ⇒ 解析到指针文件，`source="pointer"` | 优先级写反（env 赢）⇒ 红 |
| A3 **坏指针不回落** | 指针 JSON 坏 + env 指向另一支合法策略 ⇒ **仍抛**（不跑成 env 那支） | 回落 env ⇒ 红（这正是"悄悄跑成另一支"的同型故障） |
| A4 文件不在 | 指针指向不存在的文件 ⇒ 抛 | 静默跳过 ⇒ 红 |
| A5 sha 不符 | 文件被改过 ⇒ 抛（指针里的字节指纹失效） | 不校验 sha ⇒ 红 |
| A6 原子写 + peek 不抛 | `write_pointer` 落盘可读；坏指针下 `peek()` 不抛且 `ok=False` | peek 抛异常 ⇒ 红 |
| A7 端到端 | `intraday.load_spec(None)` 走**指针**（而不是 env 那支） | load_spec 不接指针 ⇒ 红 |
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

_REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_REPO))
sys.path.insert(0, str(_REPO / "apps"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from apps.live_crypto import active                                   # noqa: E402

PASS = FAIL = 0
MAGIC = _REPO / "apps/strategy/examples/crypto/magic/crypto_magic_r1_b.py"
PANIC = _REPO / "apps/strategy/examples/crypto/_retired/crypto_panic_rev_5m_2layer.py"


def _check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  {detail}")


def _expect_pointer_error(fn, *a, **kw) -> tuple[bool, str]:
    try:
        fn(*a, **kw)
        return False, "没有抛异常"
    except active.PointerError as e:
        return True, str(e)[:200]
    except Exception as e:                                   # noqa: BLE001
        return False, f"抛了别的：{type(e).__name__}: {e}"


def _pointer_doc(path: Path, *, sha: str | None = None, name: str = "x") -> dict:
    return {"name": name, "path": str(path), "sha256": sha or active.sha256_of(path),
            "deployed_at": "2026-10-28T00:00:00Z", "interval": "5m", "mode": "layer_event"}


def _arg_default(mod, name: str):
    """拦住 argparse：跑一次 `main([])` 只为取某个参数的缺省值，拿到就退出（不真跑引擎）。"""
    import argparse as _ap

    captured: dict = {}
    orig = _ap.ArgumentParser.parse_args

    def fake(self, *a, **kw):                                   # noqa: ANN001
        for act in self._actions:
            if act.dest == name:
                captured[name] = act.default
        raise SystemExit(0)

    _ap.ArgumentParser.parse_args = fake                        # type: ignore[assignment]
    try:
        mod.main([])
    except SystemExit:
        pass
    finally:
        _ap.ArgumentParser.parse_args = orig                    # type: ignore[assignment]
    return captured.get(name, "未捕获")


def main() -> int:
    print(f"=== active 指针回归 · python {sys.version.split()[0]} ===\n")
    old_env = os.environ.get("ADATA_CRYPTO_STRATEGY_FILE")
    try:
        with tempfile.TemporaryDirectory() as td:
            st = Path(td)

            # A1 没有指针 ⇒ env 生效
            os.environ["ADATA_CRYPTO_STRATEGY_FILE"] = str(PANIC)
            p, src = active.resolve(None, state_dir=st, default=MAGIC)
            _check("A1 无指针 ⇒ 走 env", src == "env" and Path(p) == PANIC, f"{src} {p}")
            _check("A1b 无指针时 peek.ok=True", active.peek(st)["ok"] is True,
                   str(active.peek(st)))

            # A2 指针生效（优先于 env）
            active.write_pointer(_pointer_doc(MAGIC, name="crypto_magic_r1_b"), state_dir=st)
            p2, src2 = active.resolve(None, state_dir=st, default=PANIC)
            _check("A2 指针优先于 env", src2 == "pointer" and Path(p2) == MAGIC, f"{src2} {p2}")
            pk = active.peek(st)
            _check("A2b peek 报出解析结果", pk["ok"] and pk["resolved"] == str(MAGIC), str(pk))

            # A3 坏指针**不回落** env（本次最重要的那条）
            active.pointer_path(st).write_text("{ 坏 JSON", encoding="utf-8")
            ok, msg = _expect_pointer_error(active.resolve, None, state_dir=st, default=MAGIC)
            _check("A3 坏指针必须抛（不回落 env 的另一支）", ok, msg)
            pk2 = active.peek(st)
            _check("A3b peek 不抛、ok=False、错误可见",
                   pk2["ok"] is False and "读不出" in str(pk2.get("error")),
                   str(pk2.get("error")))

            # A4 指向的文件不存在
            active.write_pointer(_pointer_doc(MAGIC), state_dir=st)
            ghost = st / "strategies" / "ghost.py"
            active.write_pointer({"name": "ghost", "path": str(ghost), "sha256": "0" * 64,
                                  "deployed_at": "2026-10-28T00:00:00Z"}, state_dir=st)
            ok, msg = _expect_pointer_error(active.resolve, None, state_dir=st, default=MAGIC)
            _check("A4 文件不在 ⇒ 抛", ok, msg)

            # A5 sha 不符
            active.write_pointer(_pointer_doc(MAGIC, sha="f" * 64), state_dir=st)
            ok, msg = _expect_pointer_error(active.resolve, None, state_dir=st, default=MAGIC)
            _check("A5 sha 不符 ⇒ 抛", ok, msg)
            _check("A5b 错误里点明 sha", "sha256" in msg, msg)

            # A6 原子写：.tmp 不残留
            active.write_pointer(_pointer_doc(MAGIC), state_dir=st)
            _check("A6 原子写无 .tmp 残留",
                   not list(st.glob("*.tmp")) and active.pointer_path(st).exists(),
                   str(list(st.glob('*'))))

            # A7 端到端：load_spec 走指针
            os.environ["ADATA_CRYPTO_STRATEGY_FILE"] = str(PANIC)   # env 指着另一支
            with tempfile.TemporaryDirectory() as td2:
                st2 = Path(td2)
                active.write_pointer(_pointer_doc(MAGIC, name="crypto_magic_r1_b"), state_dir=st2)
                os.environ["ADATA_STATE_DIR"] = str(st2)
                from apps.live_crypto.intraday import load_spec      # noqa: PLC0415
                os.environ["ADATA_ROOT"] = str(_REPO)
                spec = load_spec(None)
                _check("A7 load_spec 走指针（不是 env 那支）",
                       spec["name"] == "crypto_magic_r1_b" and spec.get("source") == "pointer",
                       f"{spec.get('name')} {spec.get('source')}")
    finally:
        os.environ.pop("ADATA_STATE_DIR", None)
        if old_env is None:
            os.environ.pop("ADATA_CRYPTO_STRATEGY_FILE", None)
        else:
            os.environ["ADATA_CRYPTO_STRATEGY_FILE"] = old_env

    # ── A8~A10：**引擎那条路**不能被 env 架空（2026-10-28 验收 D2 的回归）──
    with tempfile.TemporaryDirectory() as td3:
        st3 = Path(td3)
        os.environ["ADATA_STATE_DIR"] = str(st3)
        os.environ["ADATA_CRYPTO_STRATEGY_FILE"] = str(PANIC)      # env 指着另一支
        os.environ["ADATA_ROOT"] = str(_REPO)
        active.write_pointer(_pointer_doc(MAGIC, name="crypto_magic_r1_b"), state_dir=st3)
        ev = active.engine_view(st3)
        _check("A8 引擎视角 = 指针那支（env 抢不走）",
               ev.get("ok") and ev.get("name") == "crypto_magic_r1_b"
               and ev.get("source") == "pointer",
               f"{ev.get('name')} {ev.get('source')} {ev.get('error')}")
        _check("A8b 引擎视角报出 sha8（部署验收要比它）",
               str(ev.get("sha8")) == active.sha256_of(MAGIC)[:8], str(ev.get("sha8")))

        # A9：调度器**不许**把 env 提升成 --strategy（否则 env 变"显式"，指针被架空）
        if str(_REPO / "apps") not in sys.path:
            sys.path.insert(0, str(_REPO / "apps"))
        from live_core import scheduler as sch                     # noqa: PLC0415
        captured: list[list[str]] = []
        orig_run = sch._run

        def _fake_run(cmd, st, label, timeout):                # noqa: ANN001
            captured.append(list(cmd))
            return 0

        sch._run = _fake_run                                       # type: ignore[assignment]
        try:
            sch._crypto_magic_tick(st3, dry=False)
        finally:
            sch._run = orig_run                                    # type: ignore[assignment]
        cmd = captured[0] if captured else []
        _check("A9 调度器不再把 env 传成 --strategy", "--strategy" not in cmd, str(cmd))

        # A10：intraday CLI 的 --strategy 缺省必须是 None（读 env 会把指针架空）
        from live_crypto import intraday as _intra                # noqa: PLC0415
        _check("A10 intraday --strategy 缺省为 None（不读 env）",
               _arg_default(_intra, "strategy") is None, str(_arg_default(_intra, "strategy")))

        # A11：`--state` 必须真的生效（2026-10-28 复验 R1）：指针在 st4，env 指向别的 state
        st4 = Path(td3) / "other_state"
        st4.mkdir(parents=True, exist_ok=True)
        active.write_pointer(_pointer_doc(MAGIC, name="crypto_magic_r1_b"), state_dir=st4)
        os.environ["ADATA_STATE_DIR"] = str(Path(td3) / "empty_state")
        ev4 = active.engine_view(st4)
        _check("A11 engine_view(state) 生效（不被 env 的 state 带偏）",
               bool(ev4.get("ok")) and ev4.get("source") == "pointer", str(ev4))

    print(f"\n=== {PASS} PASS / {FAIL} FAIL ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
