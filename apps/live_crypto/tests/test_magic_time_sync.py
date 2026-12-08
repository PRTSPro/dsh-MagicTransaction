# -*- coding: utf-8 -*-
r"""test_magic_time_sync.py —— magic 每轮**对时**的回归（2026-12-02，档 2 实测抓到）。

跑法：`%PY% apps\live_crypto\tests\test_magic_time_sync.py`

## 病灶（不是理论，是实测）

`UmClient` 的签名时间 = **本地墙钟 + `time_sync.offset_ms`**，新进程 `offset_ms=0`。
本机实测时钟比 testnet **慢 37.4 秒**（`sync_time()` 报 `offset_ms=37428`）⇒
**每轮首个签名请求必吃 `-1021 INVALID_TIMESTAMP`**（2026-12-02 21:31 实跑探针时首抓）。

`tick.py:684` 每轮会 `sync_time()`、`intraday.py:849` 会记，**只有 `magic.run_round` 漏了**。
容器是 UTC 对时的所以从没暴露；本机/边缘机器上会把 magic 轮判红。

## 判据

| 用例 | 造的状态 | 要求 |
|:--|:--|:--|
| T1 | 时钟偏 37.4s、**未**对时 | 签名时间与交易所差 > 10s（这就是 bug 现场，不是"差不多"） |
| T2 | 同上，调 `magic._ensure_time_sync` | `offset_ms` 被写上、调用 1 次、签名时间与交易所差 < 2s |
| T3 | `sync_time` 抛错 | **不抛**，返回 `{"error": …}`（对时失败不阻断本轮，但必须留痕） |
| T4（静态锚） | `magic.run_round` 源码 | 必须包含 `_ensure_time_sync(` 调用 —— 删掉这一行就红 |
| T5（负例） | 把 `_ensure_time_sync` 换成 no-op（= 修之前的形态） | T2 的判据必须**变红** ⇒ 证明用例能抓到回退 |

⚠️ T4 是**静态锚**（读源码文本），不是行为测试 —— 但它钉的正是"调用点存在"这件事实，
而 T1/T2/T5 钉的是"对时确实把偏移纠正了"。两者合起来才既防"忘了调"又防"调了个假的"。
"""
from __future__ import annotations

import inspect
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "apps"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from apps.live_crypto import magic as MG                        # noqa: E402

PASS = FAIL = 0
#: 本机实测的偏移（2026-12-02 21:31 探针读数 `offset_ms=37428`）
SERVER_OFFSET_MS = 37_428


def chk(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  {detail}")


class _FakeClient:
    """最小客户端：只有 `sync_time` / `now_ms` 两个方法（本用例只关心对时）。"""

    def __init__(self, *, server_offset_ms: int = SERVER_OFFSET_MS, fail: bool = False):
        self.server_offset_ms = server_offset_ms
        self.offset_ms = 0                 # 新进程：offset 从 0 开始（这就是病灶）
        self.calls = 0
        self.fail = fail

    def sync_time(self):
        self.calls += 1
        if self.fail:
            raise RuntimeError("模拟：/fapi/v1/time 不可达")
        self.offset_ms = self.server_offset_ms
        return SimpleNamespace(offset_ms=self.server_offset_ms)

    def now_ms(self) -> int:
        return int(time.time() * 1000) + self.offset_ms


def _skew_ms(fake: _FakeClient) -> int:
    """客户端认为的"现在" 与 交易所真实"现在" 的差（毫秒）。"""
    return abs(fake.now_ms() - (int(time.time() * 1000) + fake.server_offset_ms))


def _sync_ok(fake: _FakeClient) -> bool:
    """对时之后，签名时间必须贴住交易所（< 2s）。"""
    MG._ensure_time_sync(fake)
    return _skew_ms(fake) < 2_000


def main() -> int:
    # 2026-12-07: _ensure_time_sync 加了跨进程 TTL 缓存（<state>/time_sync.json）。
    #   本用例钉的是「对时确实把偏移纠正」，不测 TTL（TTL 覆盖在下条的 _test_timesync.py）。
    #   所以这里用临时 state + TTL=0，并避免把缓存写进仓库。
    os.environ["ADATA_TIME_SYNC_TTL_S"] = "0"
    # 🔴 2026-12-09（03:00 复盘轮实测，仓根洁净度 R3 反复 WARN 的根因）：
    #   上面这句注释写了「用临时 state 避免写进仓库」，但**代码从没设过 ADATA_STATE_DIR**
    #   ⇒ `magic._state()` 的缺省是 `.`（CWD），而门禁「加密实盘测试（快档）」在**仓根**跑
    #   ⇒ 每跑一次就生成 `E:\A-data\time_sync.json`（内容 = 37.428s 的**假**偏移缓存）。
    #   危害不止脏：同 CWD 下任何没设 state 的 magic 进程都会**读到这份假缓存**（TTL 300s）。
    #   这里真的隔离；T6 用来钉住"隔离确实生效"（去掉 env ⇒ T6 必红）。
    _old_state_env = os.environ.get("ADATA_STATE_DIR")
    _state_dir = Path(tempfile.mkdtemp(prefix="ts_state_"))
    os.environ["ADATA_STATE_DIR"] = str(_state_dir)
    _root_before = (REPO / "time_sync.json").exists()
    print("=== T1 时钟偏 37.4s、未对时 ⇒ 签名时间偏 37s（bug 现场）===")
    fake = _FakeClient()
    chk("T1 未对时偏差 > 10s", _skew_ms(fake) > 10_000, f"{_skew_ms(fake)}ms")

    print("=== T2 _ensure_time_sync ⇒ 偏移被纠正、签名时间贴住交易所 ===")
    fake2 = _FakeClient()
    ret = MG._ensure_time_sync(fake2)
    chk("T2 返回值带 offset_ms", int(ret.get("offset_ms") or 0) == SERVER_OFFSET_MS, str(ret))
    chk("T2 只调 1 次 sync_time", fake2.calls == 1, f"calls={fake2.calls}")
    chk("T2 对时后偏差 < 2s", _skew_ms(fake2) < 2_000, f"{_skew_ms(fake2)}ms")

    print("=== T3 对时失败不阻断本轮（只留痕）===")
    fake3 = _FakeClient(fail=True)
    try:
        ret3 = MG._ensure_time_sync(fake3)
        chk("T3 不抛异常且带 error", isinstance(ret3, dict) and "error" in ret3, str(ret3))
    except Exception as e:                                        # noqa: BLE001
        chk("T3 不抛异常且带 error", False, f"抛了 {type(e).__name__}: {e}")

    print("=== T4 静态锚：run_round 里必须有对时调用 ===")
    src = inspect.getsource(MG.run_round)
    chk("T4 run_round 调用了 _ensure_time_sync", "_ensure_time_sync(" in src,
        "源码里没有该调用 —— 删掉就等于回到 -1021 的老形态")
    chk("T4 锚不是空壳（run_round 源码够长）", len(src) > 1000, f"len={len(src)}")

    print("=== T5 负例：换回 no-op（= 修之前的形态）⇒ T2 的判据必须变红 ===")
    orig = MG._ensure_time_sync
    try:
        MG._ensure_time_sync = lambda c: {}                       # 不纠正偏移
        fake5 = _FakeClient()
        chk("T5 no-op 下对时判据变红（用例能抓回退）", _sync_ok(fake5) is False,
            f"偏差仍 {_skew_ms(fake5)}ms")
    finally:
        MG._ensure_time_sync = orig

    print("=== T6 缓存隔离：落在临时 state，不污染仓根 ===")
    chk("T6 magic._state() 认 ADATA_STATE_DIR", MG._state() == _state_dir, str(MG._state()))
    chk("T6 对时缓存写进临时 state（隔离生效）",
        (_state_dir / "time_sync.json").exists(), f"{_state_dir} 下无 time_sync.json")
    _root_after = (REPO / "time_sync.json").exists()
    chk("T6 仓根没多出 time_sync.json（本轮跑前=%s）" % _root_before,
        (not _root_after) or _root_before,
        f"跑完仓根出现了 {REPO / 'time_sync.json'} ⇒ _state() 缺省 '.' 又落到 CWD 了")

    if _old_state_env is None:
        os.environ.pop("ADATA_STATE_DIR", None)
    else:
        os.environ["ADATA_STATE_DIR"] = _old_state_env

    print(f"\n合计：PASS={PASS} FAIL={FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
