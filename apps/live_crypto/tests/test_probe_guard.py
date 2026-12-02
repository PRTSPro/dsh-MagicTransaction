# -*- coding: utf-8 -*-
r"""test_probe_guard.py —— 探针账户护栏的**变红回归**（`DEF-20261111-21`）。

跑法：`%PY% apps\live_crypto\tests\test_probe_guard.py`（**离线，不联网**）

## 钉的是什么（2026-11-11 事故）

另一个会话用引擎账户的凭据在容器里跑止损探针 ⇒ 14 笔 `client_order_id=NULL` 的成交进了
`fills`（引擎没写 `orders`）⇒ 对账 14 条 `EXTRA_ORDER` ⇒ `preflight` BLOCKED / 容器 unhealthy
23 轮 / 判据红了 1h55m 无人知。本套件钉「探针不许打实盘账户、不许复用引擎凭据」。

| 段 | 判什么 | 怎么让它红 |
|:--|:--|:--|
| A | 目标判定：`live`/主网 host ⇒ live；`testnet` ⇒ 沙箱 | 把 `is_live_target` 改成恒 False ⇒ A 红 |
| B | `require_sandbox_account`：实盘目标 ⇒ **抛**（不是告警） | 改成 return 不抛 ⇒ B1 红 |
| C | 复用引擎 key（同指纹）⇒ 抛；缺专用凭据 ⇒ 抛 | 去掉指纹比对 ⇒ C1 红 |
| D | `probe_client()`：`env=live` ⇒ 抛；沙箱 ⇒ 返回带 `probe_mode` 的客户端 | 去掉守卫 ⇒ D1 红 |
| E | **纵深防御**：`place_order` / `place_algo_stop` 在发请求前就抛（网络层被 monkeypatch 成炸弹） | 删掉两处 `_refuse_if_probe_on_live()` ⇒ E 红 |
| F | 生产客户端（`probe_mode=False`）**零影响**：不发拒绝、不写台账 | 把守卫改成无条件校验 ⇒ F 红 |
| G | 留痕：拒/放行各写一行，含 who/target/原因，**不含凭据本体** | 不写台账 ⇒ G 红 |
"""
from __future__ import annotations

import json
import sys
import tempfile
from decimal import Decimal
from pathlib import Path

_REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_REPO / "apps"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from live_crypto import binance_um as BUM                        # noqa: E402
from live_crypto import probe_guard as G                        # noqa: E402

PASS = FAIL = 0


def _ok(name: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name}  {detail}")


PROBE_KEY = "probe-key-ABCDEFGH"
PROBE_SECRET = "probe-secret-12345678"
ENGINE_KEY = "engine-key-ZYXWVUTS"


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="_probe_guard_"))

    # ── A 目标判定 ──
    print("\n== A is_live_target：env 与 host 两条路都要判 ==")
    _ok("A1 env=live ⇒ 实盘", G.is_live_target(env="live", base_url="") is True)
    _ok("A2 env=testnet ⇒ 沙箱",
        G.is_live_target(env="testnet", base_url="https://testnet.binancefuture.com") is False)
    _ok("A3 env 写 testnet 但 host 是主网 ⇒ **仍判实盘**（事故形态之一）",
        G.is_live_target(env="testnet", base_url="https://fapi.binance.com") is True)

    # ── B 实盘目标必须硬拒 ──
    print("\n== B require_sandbox_account：实盘目标 ⇒ 抛 ProbeRefused ==")
    env_live = {"ADATA_PROBE_API_KEY": PROBE_KEY}
    try:
        G.require_sandbox_account(env="live", api_key=PROBE_KEY,
                                  base_url="https://fapi.binance.com", purpose="t",
                                  state_dir=tmp, environ=env_live)
        _ok("B1 实盘目标必须抛", False, "no-raise")
    except G.ProbeRefused as e:
        _ok("B1 实盘目标必须抛", "不是沙箱" in str(e), str(e)[:120])
    # 反向控制：沙箱 + 专用 key ⇒ 放行（证明 B1 不是"永远红"）
    rec_ok = G.require_sandbox_account(env="testnet", api_key=PROBE_KEY,
                                       base_url="https://testnet.binancefuture.com",
                                       purpose="t", state_dir=tmp, environ=env_live)
    _ok("B2 沙箱 + 专用 key ⇒ 放行", rec_ok["decision"] == "allowed", rec_ok)

    # ── C 凭据隔离 ──
    print("\n== C 复用引擎凭据 / 缺专用凭据 ⇒ 抛 ==")
    try:
        G.require_sandbox_account(env="testnet", api_key=ENGINE_KEY,
                                  base_url="https://testnet.binancefuture.com",
                                  state_dir=tmp,
                                  environ={"BINANCE_API_KEY": ENGINE_KEY})
        _ok("C1 同引擎指纹 ⇒ 必须抛", False, "no-raise")
    except G.ProbeRefused as e:
        _ok("C1 同引擎指纹 ⇒ 必须抛", "引擎凭据" in str(e), str(e)[:120])
    try:
        G.require_sandbox_account(env="testnet", api_key="", state_dir=tmp,
                                  base_url="https://testnet.binancefuture.com")
        _ok("C2 缺专用凭据 ⇒ 必须抛", False, "no-raise")
    except G.ProbeRefused as e:
        _ok("C2 缺专用凭据 ⇒ 必须抛", "专用" in str(e), str(e)[:120])

    # ── D probe_client ──
    print("\n== D probe_client：唯一入口，live 直接抛 ==")
    try:
        G.probe_client(env="live", purpose="t", state_dir=tmp,
                       environ={"ADATA_PROBE_API_KEY": PROBE_KEY,
                                "ADATA_PROBE_API_SECRET": PROBE_SECRET})
        _ok("D1 probe_client(env=live) ⇒ 必须抛", False, "no-raise")
    except G.ProbeRefused:
        _ok("D1 probe_client(env=live) ⇒ 必须抛", True)
    c = G.probe_client(purpose="止损探针", state_dir=tmp,
                       environ={"ADATA_PROBE_API_KEY": PROBE_KEY,
                                "ADATA_PROBE_API_SECRET": PROBE_SECRET})
    _ok("D2 沙箱 ⇒ 返回客户端且标了 probe_mode",
        getattr(c, "probe_mode", False) is True and c.env == "testnet", repr(c))
    _ok("D3 客户端凭据 = 专用 key（不是引擎 key）", c._api_key == PROBE_KEY, "key mismatch")

    # ── E 纵深防御：发请求之前就拒 ──
    print("\n== E 纵深防御：place_order / place_algo_stop 在发请求前硬拒 ==")

    def _bomb(*a, **k):                                     # 走到网络层就算失败
        raise AssertionError("已经发出请求了（守卫失效）")

    c2 = BUM.UmClient(env="testnet", api_key=ENGINE_KEY, api_secret="x")
    c2.probe_mode = True
    c2.probe_state_dir = tmp
    c2._s = type("S", (), {"get": staticmethod(_bomb), "request": staticmethod(_bomb)})()
    # 事故现场就是"容器里有引擎凭据的 env 变量" ⇒ 把引擎 key 放进进程环境再判
    # （不这么做的话，守卫只能看到"沙箱 + 非空 key"，判不出"这就是引擎那把"）
    import os                                                       # noqa: PLC0415
    _bak = os.environ.get("BINANCE_API_KEY")
    os.environ["BINANCE_API_KEY"] = ENGINE_KEY
    try:
        try:
            c2.place_order(symbol="BTCUSDT", side="BUY", order_type="MARKET",
                           new_client_order_id="mxsl-probe-1", quantity=Decimal("0.002"))
            _ok("E1 探针客户端用引擎 key 下单 ⇒ 必须抛", False, "no-raise")
        except G.ProbeRefused:
            _ok("E1 探针客户端用引擎 key 下单 ⇒ 必须抛", True)
        except Exception as e:                                  # noqa: BLE001
            # 守卫被摘掉时**会走到网络层**（下面这句会说清"已经发出请求了"）⇒ 本用例判红
            _ok("E1 探针客户端用引擎 key 下单 ⇒ 必须抛", False,
                f"{type(e).__name__}: {str(e)[:120]}")
        try:
            c2.place_algo_stop(symbol="BTCUSDT", side="SELL", quantity=None,
                               trigger_price=Decimal("60000"), client_algo_id="mxsl-probe-2",
                               close_position=True)
            _ok("E2 条件单同样在发请求前被拒", False, "no-raise")
        except G.ProbeRefused:
            _ok("E2 条件单同样在发请求前被拒", True)
        except Exception as e:                                  # noqa: BLE001
            _ok("E2 条件单同样在发请求前被拒", False,
                f"{type(e).__name__}: {str(e)[:120]}")
    finally:
        if _bak is None:
            os.environ.pop("BINANCE_API_KEY", None)
        else:
            os.environ["BINANCE_API_KEY"] = _bak

    # ── F 生产零影响 ──
    print("\n== F 生产客户端（probe_mode=False）零影响 ==")
    c3 = BUM.UmClient(env="testnet", api_key=PROBE_KEY, api_secret=PROBE_SECRET)
    _ok("F1 生产客户端 probe_mode 缺省 False", c3.probe_mode is False)
    try:
        c3._refuse_if_probe_on_live()
        _ok("F2 非探针客户端校验是空操作（不抛、不写台账）", True)
    except Exception as e:                                  # noqa: BLE001
        _ok("F2 非探针客户端校验是空操作（不抛、不写台账）", False, f"{type(e).__name__}: {e}")

    # ── G 留痕 ──
    print("\n== G 留痕：拒/放行各一行，且不含凭据本体 ==")
    led = tmp / G.LEDGER_NAME
    rows = [json.loads(x) for x in led.read_text(encoding="utf-8").splitlines() if x.strip()]
    _ok("G1 台账存在且有拒有放", any(r["decision"] == "refused" for r in rows)
        and any(r["decision"] == "allowed" for r in rows), f"n={len(rows)}")
    _ok("G2 拒绝行含 who / target / reason",
        all(k in rows[0] for k in ("who", "target", "at"))
        and any(r.get("reason") for r in rows if r["decision"] == "refused"), rows[0])
    txt = led.read_text(encoding="utf-8")
    _ok("G3 台账里**没有**凭据本体（只有指纹）",
        PROBE_KEY not in txt and ENGINE_KEY not in txt and PROBE_SECRET not in txt,
        "leaked")

    # ── H exec 通道：默认剥离引擎凭据 / --with-engine-creds 每次留痕 ──
    print("\n== H exec 通道（老板 2026-12-01 拍「B + 收紧」）==")
    _need = {"BINANCE_API_KEY", "BINANCE_API_SECRET", "ADATA_CRYPTO_EXEC"}
    _ok("H1 剥离清单必须含关键凭据（删掉任一 ⇒ 这条红）",
        _need <= set(G.ENGINE_ENV_VARS), sorted(set(G.ENGINE_ENV_VARS)))
    d1 = G.build_exec_env(with_engine_creds=False, state_dir=tmp,
                          aux={"host": "h", "role": "crypto", "cmd": "python x.py"})
    _ok("H2 默认 ⇒ 决策 stripped 且每个变量都有 -u",
        d1["decision"] == "stripped"
        and all(f"-u {v}" in d1["flags"] for v in G.ENGINE_ENV_VARS), d1["flags"])
    try:
        G.build_exec_env(with_engine_creds=True, purpose="", state_dir=tmp)
        _ok("H3 带凭据但不给用途 ⇒ 必须抛", False, "no-raise")
    except G.ProbeRefused as e:
        _ok("H3 带凭据但不给用途 ⇒ 必须抛", "purpose" in str(e), str(e)[:120])
    d3 = G.build_exec_env(with_engine_creds=True, purpose="验 STOP_MARKET 行为",
                          state_dir=tmp, who="tester@host",
                          aux={"host": "h", "role": "crypto", "cmd": "python probe.py"})
    _ok("H4 带凭据 + 用途 ⇒ 决策 engine_creds 且不给 -u",
        d3["decision"] == "engine_creds" and d3["flags"] == "", d3)
    led_x = tmp / G.EXEC_LEDGER_NAME
    rows_x = [json.loads(x) for x in led_x.read_text(encoding="utf-8").splitlines() if x.strip()]
    _ok("H5 每次带凭据都留痕（who/用途/目标 at）",
        any(r.get("decision") == "engine_creds" and r.get("purpose") == "验 STOP_MARKET 行为"
            and r.get("who") == "tester@host" and r.get("target") for r in rows_x),
        f"n={len(rows_x)}")
    _ok("H6 被拒的那次也留痕（refused 行）",
        any(r.get("decision") == "refused" for r in rows_x), f"n={len(rows_x)}")
    _ok("H7 默认档**不写**这张台账（只有带凭据才留痕）",
        sum(1 for r in rows_x if r.get("decision") == "stripped") == 0, f"n={len(rows_x)}")

    # ── H8/H9: **接线**（不是只测纯函数）──
    import importlib.util                                          # noqa: PLC0415
    import subprocess                                              # noqa: PLC0415
    import types                                                   # noqa: PLC0415

    spec_ = importlib.util.spec_from_file_location(
        "_yuanduan_shipan", str(_REPO / "scripts" / "v2" / "远端实盘.py"))
    YS = importlib.util.module_from_spec(spec_)
    spec_.loader.exec_module(YS)                                   # type: ignore[union-attr]
    seen: list[str] = []

    def _fake_ssh(cfg, cmd, *, timeout=120.0):
        seen.append(cmd)
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="ok", stderr="")

    YS._need_cfg = lambda cmd, as_json: {"host": "fake-host"}
    YS._ssh = _fake_ssh
    YS._audit = lambda *a, **k: None
    YS.ROOT = tmp / "fake_repo"                    # 台账落在临时目录，别污染真 `_state`

    def _args(**kw):
        # ⚠️ 2026-12-02（A1）：缺省 `rest` 从 `["python", "-c", ...]` 改成**只读** CLI ——
        #  `exec` 现在有只读命令白名单，`python -c` 属"内联执行"、缺省会被拦（那正是 A1 要的）。
        #  这三条 H8/H9/H10 验的是**凭据剥离**，与命令形态无关，用只读命令做载体即可。
        base = dict(role="crypto", json=True, timeout=5.0,
                    rest=["live", "strategies", "--json"],
                    with_engine_creds=False, allow_any=False, purpose="")
        base.update(kw)
        return types.SimpleNamespace(**base)

    rc1 = YS.cmd_exec(_args())
    _ok("H8 接线：默认 exec 的远端命令里**逐个 -u 剥离**引擎凭据",
        rc1 == 0 and all(f"-u {v}" in seen[-1] for v in G.ENGINE_ENV_VARS), seen[-1][:160])
    rc2 = YS.cmd_exec(_args(with_engine_creds=True, purpose="接线自证"))
    _ok("H9 接线：--with-engine-creds ⇒ 命令里**没有** -u（凭据照给）",
        rc2 == 0 and "-u BINANCE_API_KEY" not in seen[-1], seen[-1][:160])
    rc3 = YS.cmd_exec(_args(with_engine_creds=True, purpose=""))
    _ok("H10 接线：带凭据但无用途 ⇒ rc=2 且**根本没发命令**",
        rc3 == 2 and len(seen) == 2, f"rc={rc3} n_calls={len(seen)}")

    # ─────────── A1：只读命令白名单（2026-12-02，DEF-20261111-21）───────────
    # 判据三态：① 缺省跑写/内联命令 ⇒ rc=2 **且一条命令都不发**；② `--allow-any` 无用途 ⇒ 同样不发；
    #           ③ `--allow-any --purpose` ⇒ 放行（并把凭据剥离照旧叠加）。
    _n0 = len(seen)
    rc4 = YS.cmd_exec(_args(rest=["python", "-c", "print(1)"]))
    _ok("H11（A1）缺省 exec 跑 `python -c`（内联执行）⇒ rc=2 且**一条命令都不发**",
        rc4 == 2 and len(seen) == _n0, f"rc={rc4} 新增调用={len(seen) - _n0}")
    _n1 = len(seen)
    rc5 = YS.cmd_exec(_args(rest=["sh", "-c", "rm -rf /state/crypto/probe"]))
    _ok("H11' 缺省 exec 跑 `sh -c rm -rf /state/...`（11-11 事故形态）⇒ rc=2 且不发命令",
        rc5 == 2 and len(seen) == _n1, f"rc={rc5} 新增调用={len(seen) - _n1}")
    _n2 = len(seen)
    rc6 = YS.cmd_exec(_args(rest=["python", "-c", "print(1)"], allow_any=True, purpose=""))
    _ok("H12 `--allow-any` 但不给 --purpose ⇒ rc=2 且不发命令（放开必须可追溯）",
        rc6 == 2 and len(seen) == _n2, f"rc={rc6} 新增调用={len(seen) - _n2}")
    _n3 = len(seen)
    rc7 = YS.cmd_exec(_args(rest=["python", "-c", "print(1)"], allow_any=True,
                            purpose="A1 自检：放行路径"))
    _ok("H12' `--allow-any --purpose` ⇒ 放行（rc=0 且真的发了命令）",
        rc7 == 0 and len(seen) == _n3 + 1, f"rc={rc7} 新增调用={len(seen) - _n3}")
    # 负例说明（能变红）：把 `cmd_exec` 里 `judge_exec_command` 那三行删掉（或把 judge 改成恒
    #   `{"allowed": True}`）⇒ H11/H11'/H12 立刻红（rc 变 0 且 seen 增长）。

    print()
    print(f"结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
