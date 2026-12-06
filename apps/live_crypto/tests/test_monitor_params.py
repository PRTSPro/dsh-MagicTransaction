# -*- coding: utf-8 -*-
r"""test_monitor_params.py —— 监测实例的**参数注入**回归（2026-12-04 老板令）。

跑法：`%PY% apps\live_crypto\tests\test_monitor_params.py`

## 这些用例防的是什么

有些策略把 `params` 当**硬性必填**（`crypto_lsr_acd_4h_ex1_trim` 的 `signal_path` 缺省为空），
监测实例不注入就每轮 `bad_args`、页面显示"未计算"——老板截图里那 2 轮失败就是这么来的。

钉死四件事：
1. `--params` 是 JSON **对象**，非法输入必须当场拒绝（不静默）；
2. 没传参数时，允许从**该策略最近一次回测**的 `run.json.params` 兜底，并在轮记录里写清
   `params_source=last_run` + 哪次 run；
3. 兜底也拿不到 ⇒ **fail-closed `params_missing`**，绝不静默跑出空目标；
4. 与参数无关的 `bad_args`（如策略文件不存在）**不许**被改写成 `params_missing`。

另外钉住 `_data_root()`：worktree 双根姿势下要读**主仓**的 `报告\回测`（`ADATA_ROOT`）。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from apps.live_crypto import monitor as mon   # noqa: E402

PASS = FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  {detail}")


def _mk_run(base: Path, stem: str, run_name: str, params: dict | None, *, raw: str | None = None) -> Path:
    d = base / stem / run_name
    d.mkdir(parents=True, exist_ok=True)
    if raw is not None:
        (d / "run.json").write_text(raw, encoding="utf-8")
    else:
        (d / "run.json").write_text(json.dumps({"params": params, "strategy_sha256": "abc"},
                                               ensure_ascii=False), encoding="utf-8")
    return d


class _Proc:
    def __init__(self, payload: dict):
        self.returncode = 0
        self.stdout = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.stderr = b""


def _patch_engine(payloads: list[dict]) -> list[list[str]]:
    """把子进程换成按顺序回放 payloads 的假引擎；返回捕获到的命令行列表。"""
    seen: list[list[str]] = []

    def fake_run(cmd, **kw):
        seen.append(list(cmd))
        payload = payloads[min(len(seen) - 1, len(payloads) - 1)]
        return _Proc(payload)

    mon.subprocess.run = fake_run
    return seen


def case_last_run_params(tmp: Path) -> None:
    print("[1] last_run_params：三态 + 取最近一次")
    base = tmp / "报告回测"
    r = mon.last_run_params("no_such_strategy", base=base)
    check("没有目录 ⇒ ok=False 且说清", r["ok"] is False and "没有该策略的回测记录目录" in (r["why"] or ""),
          f"{r}")

    (base / "only_dir").mkdir(parents=True)
    r = mon.last_run_params("only_dir", base=base)
    check("有目录无 run.json ⇒ 说清", r["ok"] is False and "没有 run.json" in (r["why"] or ""), f"{r}")

    _mk_run(base, "s1", "20260101_000000_a_full", {"signal_path": "/old.parquet"})
    d2 = _mk_run(base, "s1", "20260202_000000_b_full", {"signal_path": "/new.parquet", "weight": 0.15})
    r = mon.last_run_params("s1", base=base)
    check("取最近一次 run 的 params", r["ok"] is True and r["params"]["signal_path"] == "/new.parquet", f"{r}")
    check("带 run_dir 可追溯", r["run_dir"] == str(d2), f"{r.get('run_dir')}")

    # 最近的 run 里没有 params ⇒ 往更早的找
    _mk_run(base, "s1", "20260303_000000_c_full", None)
    r = mon.last_run_params("s1", base=base)
    check("最近的 run 没 params ⇒ 回退到上一个有 params 的", r["ok"] is True
          and r["params"]["signal_path"] == "/new.parquet", f"{r}")

    _mk_run(base, "bad", "20260101_000000_a_full", None, raw="{not json")
    r = mon.last_run_params("bad", base=base)
    check("run.json 坏了 ⇒ 不炸，报没找到", r["ok"] is False, f"{r}")


def case_data_root() -> None:
    print("[2] _data_root：ADATA_ROOT 优先（worktree 双根）")
    old = os.environ.get("ADATA_ROOT")
    # 不写盘符字面量（门禁「跨盘一致性」D1）：用临时目录下必然不等于仓根的探针路径，
    # 仍能证明"ADATA_ROOT 优先"（相等只会发生在读了环境变量时）。
    probe = str(Path(tempfile.gettempdir()) / "adata-root-probe")
    try:
        os.environ["ADATA_ROOT"] = probe
        check("ADATA_ROOT 生效", str(mon._data_root()) == probe, str(mon._data_root()))
        os.environ.pop("ADATA_ROOT", None)
        check("没设时退回仓根", mon._data_root() == mon._repo_root(), str(mon._data_root()))
    finally:
        if old is not None:
            os.environ["ADATA_ROOT"] = old


def case_params_error_classifier() -> None:
    print("[3] bad_args 分类：缺参数 vs 别的错")
    check("缺 signal_path ⇒ 算参数错",
          mon._looks_like_params_error({"code": "bad_args",
                                        "reason": "signals(ctx) 执行失败：ValueError: bad_args: params.signal_path 未提供"}))
    check("策略文件不存在 ⇒ 不算参数错",
          not mon._looks_like_params_error({"code": "bad_args", "reason": "bad_args: 策略文件不存在"}))
    check("非 dict ⇒ False", not mon._looks_like_params_error(None))


def case_run_round_params(tmp: Path) -> None:
    print("[4] run_round：注入 / last_run 兜底 / fail-closed / 不误改别的 bad_args")
    strat = tmp / "fake_strategy.py"
    strat.write_text("# fake\n", encoding="utf-8")
    state = tmp / "state"
    state.mkdir()
    orig_build = mon.build_record

    def fake_build(**kw):
        res = kw.get("res") or {}
        return {"targets": res.get("targets") or {}, "code": res.get("code"),
                "reason": res.get("reason")}

    mon.build_record = fake_build
    try:
        # ① 显式注入
        seen = _patch_engine([{"ok": True, "code": None, "targets": {"AAAUSDT": 0.15}}])
        rec = mon.run_round(engine="magic", strategy_path=strat, state_dir=state, engine_env="testnet",
                            limit=100, timeout_s=5, allow_seed=False,
                            params={"signal_path": "X.parquet", "weight": 0.15})
        cmd = " ".join(seen[0])
        check("显式 --params 进了子进程命令行", "--params" in cmd and "X.parquet" in cmd, cmd[-200:])
        check("params_source=cli", rec["params_source"] == "cli", str(rec.get("params_source")))
        check("params_applied 原样记录", rec["params_applied"]["signal_path"] == "X.parquet", str(rec.get("params_applied")))

        # ② 无参 + 引擎缺参 + 有历史 run ⇒ 兜底重跑
        orig_last = mon.last_run_params
        mon.last_run_params = lambda p, base=None: {"ok": True, "params": {"signal_path": "LAST.parquet"},
                                                    "run_dir": "R1", "why": None}
        seen = _patch_engine([
            {"ok": False, "code": "bad_args", "reason": "bad_args: params.signal_path 未提供"},
            {"ok": True, "code": None, "targets": {"AAAUSDT": 0.15}},
        ])
        rec = mon.run_round(engine="magic", strategy_path=strat, state_dir=state, engine_env="testnet",
                            limit=100, timeout_s=5, allow_seed=False)
        check("兜底重跑了一次（共 2 次子进程）", len(seen) == 2, f"{len(seen)}")
        check("第二次带上了 last_run 的参数", "LAST.parquet" in " ".join(seen[1]), " ".join(seen[1])[-160:])
        check("params_source=last_run", rec["params_source"] == "last_run", str(rec.get("params_source")))
        check("params_run_dir 可追溯", rec["params_run_dir"] == "R1", str(rec.get("params_run_dir")))
        check("params_retry 留了第一次的错", (rec.get("params_retry") or {}).get("first_code") == "bad_args",
              str(rec.get("params_retry")))

        # ③ 无参 + 缺参 + 没历史 run ⇒ fail-closed
        mon.last_run_params = lambda p, base=None: {"ok": False, "params": None, "run_dir": None,
                                                    "why": "没有该策略的回测记录目录（X）"}
        _patch_engine([{"ok": False, "code": "bad_args",
                        "reason": "bad_args: params.signal_path 未提供"}])
        rec = mon.run_round(engine="magic", strategy_path=strat, state_dir=state, engine_env="testnet",
                            limit=100, timeout_s=5, allow_seed=False)
        check("没有兜底 ⇒ code=params_missing", rec["code"] == "params_missing", str(rec.get("code")))
        check("params_missing 写清了查过哪里", "报告\\回测" in ((rec.get("params_missing") or {}).get("searched") or ""),
              str(rec.get("params_missing")))

        # ④ 与参数无关的 bad_args 不许被改写
        _patch_engine([{"ok": False, "code": "bad_args", "reason": "bad_args: 策略文件不存在"}])
        rec = mon.run_round(engine="magic", strategy_path=strat, state_dir=state, engine_env="testnet",
                            limit=100, timeout_s=5, allow_seed=False)
        check("别的 bad_args 保持原样", rec["code"] == "bad_args", str(rec.get("code")))

        # ⑤ --no-params-fallback 时不许兜底
        mon.last_run_params = orig_last
        _patch_engine([{"ok": False, "code": "bad_args",
                        "reason": "bad_args: params.signal_path 未提供"}])
        rec = mon.run_round(engine="magic", strategy_path=strat, state_dir=state, engine_env="testnet",
                            limit=100, timeout_s=5, allow_seed=False, allow_last_run_params=False)
        check("关掉兜底 ⇒ params_missing（不重跑）", rec["code"] == "params_missing", str(rec.get("code")))
    finally:
        mon.build_record = orig_build


def case_cli_validation() -> None:
    print("[5] CLI：--params 必须是 JSON 对象")
    try:
        mon.main(["--strategy", "x", "--params", "{not json"])
        check("坏 JSON 必须拒绝", False, "没抛 SystemExit")
    except SystemExit as e:
        check("坏 JSON 必须拒绝", "不是合法 JSON" in str(e), str(e))
    try:
        mon.main(["--strategy", "x", "--params", "[1,2]"])
        check("数组必须拒绝", False, "没抛 SystemExit")
    except SystemExit as e:
        check("数组必须拒绝", "必须是 JSON 对象" in str(e), str(e))


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="monitor_params_"))
    try:
        case_last_run_params(tmp)
        case_data_root()
        case_params_error_classifier()
        case_run_round_params(tmp)
        case_cli_validation()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n==> {'PASS' if FAIL == 0 else 'FAIL'} {PASS} 例通过 / {FAIL} 例失败")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
