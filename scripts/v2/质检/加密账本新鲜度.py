# -*- coding: utf-8 -*-
r"""加密账本新鲜度 —— **`day_source` 是不是比 `source_conflicts` 旧了**（门禁域「加密账本新鲜度」载体）。

## 判什么（一句话）
`D:\A-data\fact\crypto\_state\day_source.parquet` 的 `emitted_at`（这本账的**产出时刻**）
必须 **≥** `…\_state\source_conflicts.json` 的 `generated_at`（那份冲突账本的最后生成时刻）。
不满足 ⇒ 归类表的"证据"是旧的，单元会被记成默认归类（现场实测：27 个单元停在
`source_never_had`，其中 19 个其实是 `raw_half_shard`）而**看不出来**。

## 口径来源（本脚本**不复制判据**）
唯一实现 = `scripts\v2\落地\加密事实层.py --check-daysource`（commit `1bbff1a`，`code=daysource_stale`）。
本脚本只做两件事：
1. **门禁模式**（`--json`）：起子进程跑那一条命令，把它的 envelope 转成本域的信封
   —— 所以**门禁红就是它红**，两边永远不会分叉（这正是"第二份实现"要避免的）；
2. **自检模式**（`--self-test`）：`importlib` 载入那个模块，**把它的两个模块级路径临时指到夹具**，
   真跑它的 `main(["--check-daysource", "--json"])`，断言**红 / 绿 / fail-closed 三面都能变红**。

## 为什么必须能变红（红法）
把 `day_source` 换成**没有 `emitted_at` 列**的老快照（如
`工作区\加密域重构_W6\_snapshot_day_source_20261110_1729.parquet`）⇒ 域必须红；
`--emit-day-source` 重发后 ⇒ 绿。自检里的 A/C/D 三例就是这个红法的离线夹具版。

## 用法 / 退出码
    %PY% scripts\v2\质检\加密账本新鲜度.py --json         # 门禁用：rc=0 绿 / rc=1 红
    %PY% scripts\v2\质检\加密账本新鲜度.py --self-test    # 判据自证（5 例，不读产线数据）
退出码：0 新鲜 / 1 陈旧或判不了（fail-closed） / 2 bad_args
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:                                            # noqa: BLE001
    pass

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts" / "v2"))
from _cli import emit_envelope                               # noqa: E402

CMD = "加密账本新鲜度"
#: 唯一实现所在（**不复制判据**：怎么判由它说了算）
LAYER = ROOT / "scripts" / "v2" / "落地" / "加密事实层.py"
STALE_CODE = "daysource_stale"


def _last_json(text: str) -> dict | None:
    """取输出里**最后一个** JSON 对象行（子进程会先打人读日志，再打 envelope）。"""
    for ln in reversed((text or "").splitlines()):
        s = ln.strip()
        if not s.startswith("{"):
            continue
        try:
            obj = json.loads(s)
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def run_check(timeout: int = 120) -> dict:
    """跑唯一实现那一条命令 → `{rc, ok, data, code, stderr_tail}`（**不改任何东西**）。"""
    if not LAYER.is_file():
        return {"rc": 1, "ok": False, "data": None, "code": "check_unavailable",
                "stderr_tail": f"缺 {LAYER}"}
    try:
        p = subprocess.run([sys.executable, str(LAYER), "--check-daysource", "--json"],
                           cwd=str(ROOT), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"rc": 1, "ok": False, "data": None, "code": "check_timeout",
                "stderr_tail": f"超时 >{timeout}s（fail-closed：判不了就判红）"}
    env = _last_json(p.stdout) or {}
    rc = int(p.returncode)
    data = env.get("data") if isinstance(env.get("data"), dict) else None
    return {"rc": rc, "ok": (rc == 0 and env.get("ok") is True), "data": data,
            "code": env.get("code") or ("ok" if rc == 0 else STALE_CODE),
            "stderr_tail": (p.stderr or "")[-300:]}


def _gate_mode(as_json: bool) -> int:
    got = run_check()
    if as_json:
        d = dict(got["data"] or {})
        d.update({"rc": got["rc"], "stale": got["rc"] != 0,
                  "source": "落地/加密事实层.py --check-daysource"})
        if got.get("stderr_tail"):
            d["stderr_tail"] = got["stderr_tail"]
        emit_envelope(CMD, got["ok"], data=d, code="" if got["ok"] else got["code"])
        return 0 if got["ok"] else 1
    print(f"{'✓' if got['ok'] else '✗'} {CMD}")
    for k, v in (got["data"] or {}).items():
        print(f"   {k}: {v}")
    if not got["ok"]:
        print(f"   处置：`%PY% scripts\\v2\\落地\\加密事实层.py --emit-day-source` 重发本账"
              f"（它会把 `emitted_at` 写成当前时刻）"
              + (f"｜stderr: {got['stderr_tail']}" if got.get("stderr_tail") else ""))
    return 0 if got["ok"] else 1


# ---------------------------------------------------------------- 自检（判据自己也要有牙）

def _load_layer():
    """`importlib` 载入唯一实现（**不执行 main**）；返回模块对象。"""
    import importlib.util
    for p in (ROOT / "scripts" / "v2", ROOT / "scripts" / "v2" / "落地"):
        if str(p) not in sys.path:
            sys.path.insert(0, str(p))
    spec = importlib.util.spec_from_file_location("_adata_fact_layer_probe", LAYER)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"载入失败：{LAYER}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)                              # noqa: SLF001
    return mod


def _write_daysource(path: Path, emitted_at: str | None) -> None:
    """造一份最小 `day_source`（`emitted_at=None` ⇒ **不建该列** = 老快照形状）。"""
    import duckdb
    c = duckdb.connect()
    try:
        if emitted_at is None:
            c.execute("COPY (SELECT 'kline' AS dataset) TO '%s' (FORMAT PARQUET)"
                      % str(path).replace("'", "''"))
        else:
            c.execute("COPY (SELECT 'kline' AS dataset, CAST(? AS TIMESTAMP) AS emitted_at) "
                      "TO '%s' (FORMAT PARQUET)" % str(path).replace("'", "''"), [emitted_at])
    finally:
        c.close()


def _run_layer_main(mod, tmp: Path, ds_emitted_at: str | None,
                    cf_generated_at: str | None, *, make_conflict: bool = True) -> dict:
    """把模块级路径指到夹具 → 真跑 `main(["--check-daysource","--json"])` → 捕 envelope。"""
    import contextlib
    import io
    ds = tmp / "day_source.parquet"
    cf = tmp / "source_conflicts.json"
    if ds.exists():
        ds.unlink()
    _write_daysource(ds, ds_emitted_at)
    if make_conflict:
        payload = {"note": "夹具"}
        if cf_generated_at is not None:
            payload["generated_at"] = cf_generated_at
        cf.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    elif cf.exists():
        cf.unlink()
    old_ds, old_cf = mod.DAY_SOURCE_PATH, mod.CONFLICT_PATH
    mod.DAY_SOURCE_PATH, mod.CONFLICT_PATH = ds, cf
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            rc = mod.main(["--check-daysource", "--json"])
    finally:
        mod.DAY_SOURCE_PATH, mod.CONFLICT_PATH = old_ds, old_cf
    env = _last_json(buf.getvalue()) or {}
    return {"rc": rc, "code": env.get("code"), "data": env.get("data") or {},
            "out": buf.getvalue()}


def _self_test() -> int:
    import tempfile
    cases: list[tuple[str, bool, str]] = []
    try:
        mod = _load_layer()
    except Exception as e:                                    # noqa: BLE001
        print(f"✗ 载入唯一实现失败（{type(e).__name__}: {e}）—— 判据自证不成立")
        return 1
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        # A 🔴 **红法本体**：冲突账本比 day_source 新 ⇒ 必须 rc=1 且 code=daysource_stale
        a = _run_layer_main(mod, tmp, "2026-11-10 17:29:47", "2026-11-10 21:17:01")
        cases.append((
            "A 🔴 冲突账本（21:17）比 day_source（17:29）新 ⇒ **必须红** rc=1 / "
            f"code={STALE_CODE}",
            a["rc"] == 1 and a["code"] == STALE_CODE, f"rc={a['rc']} code={a['code']}"))
        # B 绿：同一时刻或更新的产出 ⇒ rc=0（把阈值改成「严格大于」会在这里红）
        b1 = _run_layer_main(mod, tmp, "2026-11-10 21:27:58", "2026-11-10 21:17:01")
        b2 = _run_layer_main(mod, tmp, "2026-11-10 21:17:01", "2026-11-10 21:17:01")
        cases.append(("B 产出 ≥ 冲突生成时刻 ⇒ **绿**（等于也算绿；改成严格 `>` 则本例红）",
                      b1["rc"] == 0 and b2["rc"] == 0,
                      f"newer rc={b1['rc']} equal rc={b2['rc']}"))
        # C fail-closed：老快照没有 emitted_at 列 ⇒ 必须红（**不许**当"没变化"放过）
        c1 = _run_layer_main(mod, tmp, None, "2026-11-10 21:17:01")
        cases.append(("C 🔴 `day_source` 缺 `emitted_at`（老快照形状）⇒ **必须红**"
                      "（fail-closed：无法证明不陈旧）",
                      c1["rc"] == 1, f"rc={c1['rc']} code={c1['code']} "
                      f"problem={str(c1['data'].get('problem'))[:60]}"))
        # D fail-closed：冲突账本缺 generated_at ⇒ 必须红
        d1 = _run_layer_main(mod, tmp, "2026-11-10 21:27:58", None)
        cases.append(("D 🔴 `source_conflicts` 缺 `generated_at` ⇒ **必须红**（同上，缺值不豁免）",
                      d1["rc"] == 1, f"rc={d1['rc']} code={d1['code']}"))
        # E fail-closed：冲突账本**根本不存在** ⇒ 必须红
        e1 = _run_layer_main(mod, tmp, "2026-11-10 21:27:58", "2026-11-10 21:17:01",
                            make_conflict=False)
        cases.append(("E 🔴 冲突账本**不存在** ⇒ **必须红**（读不到 = 判不了，不是通过）",
                      e1["rc"] == 1, f"rc={e1['rc']} code={e1['code']}"))
    bad = [n for n, ok, _ in cases if not ok]
    for n, ok, detail in cases:
        print(f"  {'✓' if ok else '✗'} {n} —— {detail}")
    print(f"判据自检 {len(cases) - len(bad)}/{len(cases)} 通过")
    return 0 if not bad else 1


def main(argv: list[str]) -> int:
    a = set(argv)
    if "--self-test" in a or "--selftest" in a:
        return _self_test()
    unknown = a - {"--json", "--help", "-h"}
    if unknown:
        print(f"bad_args: 未知参数 {sorted(unknown)}（可用：--json / --self-test）", file=sys.stderr)
        return 2
    if "--help" in a or "-h" in a:
        print(__doc__)
        return 0
    return _gate_mode(as_json="--json" in a)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
