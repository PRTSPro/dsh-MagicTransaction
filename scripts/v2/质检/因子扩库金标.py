# -*- coding: utf-8 -*-
"""因子扩库：**参考金标生成器**（跨实现 + 跨进程）。

流程：
  ① 生成**确定性合成面板**（本仓与参考实现看同一份数据）→ `alpha/fixtures/goldens/panel_<group>.csv`（long, date-major）
  ② 用**参考仓自己的 venv**（D:\\Vibe trading\\Vibe-Trading\\.venv）跑参考 zoo 的 `compute()` → `<id>.csv`（long: date,code,value）
  ③ 维护 `manifest.json`（追加条目；**只追加不覆盖**，重复 id 先删旧条目再写）
  ④ 产出跳过清单（参考实现算不出/缺列/异常）——记原因，不当"通过"

为什么必须跨进程：参考包 import 会拉起它的 config 层，与本仓 venv 不同；用它的解释器跑既避免污染，
又天然构成"两份实现 + 两套环境"的独立对拍。

用法：
    python scripts\\v2\\质检\\因子扩库金标.py --zoo qlib158 --ids qlib158_cord10,qlib158_cord20
    python scripts\\v2\\质检\\因子扩库金标.py --zoo qlib158 --from-candidates 工作区\\...\\扩库候选_qlib158.jsonl --limit 20
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(r"E:\A-data")
GOLDENS = ROOT / "scripts" / "md_tools" / "alpha" / "fixtures" / "goldens"
REF_ROOT = Path(r"D:\Vibe trading\Vibe-Trading")
REF_PY = REF_ROOT / ".venv" / "Scripts" / "python.exe"
REF_ZOO = REF_ROOT / "agent" / "src" / "factors" / "zoo"
WORK = ROOT / "工作区" / "因子系统_20261008" / "_过程"

PANEL_COLS = ["close", "open", "high", "low", "volume", "amount", "vwap"]

# 🔴 2026-10-08 审查 ALPHA-OPS-02：金标真值固定在**参考 venv**（pandas 2.3.3 + bottleneck），
# 而本仓 oracle/对拍跑本仓 venv（pandas 3.x）—— 同一算子的 NaN 判定可以不同
# （实测 122/1440 格翻转、max diff 0.667）。manifest 此前**不记生成环境** ⇒
# 事后换机/升级无法判断"金标是用哪套 pandas 生成的"，两层验收各自建立在不同语义上却看不出来。
# 现把参考环境指纹写进 manifest（`ref_env`），并在金标测试里断言它存在。
REF_ENV_PROBE = (
    "import json,sys\n"
    "d={'python':sys.version.split()[0]}\n"
    "import pandas,numpy\n"
    "d['pandas']=pandas.__version__; d['numpy']=numpy.__version__\n"
    "try:\n"
    "    import bottleneck; d['bottleneck']=bottleneck.__version__\n"
    "except Exception:\n"
    "    d['bottleneck']=None\n"
    "print(json.dumps(d))\n"
)


def ref_env() -> dict:
    """参考解释器的版本指纹（拿不到就返回 {} —— 不阻断，但 manifest 里会显式为空）。"""
    try:
        p = subprocess.run([str(REF_PY), "-c", REF_ENV_PROBE], capture_output=True,
                           text=True, encoding="utf-8", errors="replace")
        if p.returncode == 0 and (p.stdout or "").strip():
            return json.loads(p.stdout.strip().splitlines()[-1])
    except Exception:  # noqa: BLE001
        pass
    return {}

# 参考 venv 里跑的驱动（写成文件后再用参考解释器执行）
DRIVER = '''
import json, sys
from pathlib import Path
import numpy as np, pandas as pd

root = Path(r"D:\\Vibe trading\\Vibe-Trading")
sys.path.insert(0, str(root / "agent"))

panel_csv, out_dir, ids_json, cols_json = sys.argv[1], Path(sys.argv[2]), sys.argv[3], sys.argv[4]
ids = json.loads(ids_json)
cols = json.loads(cols_json)

df = pd.read_csv(panel_csv, float_precision="round_trip")
codes = list(dict.fromkeys(df["code"]))
dates = list(dict.fromkeys(df["date"]))
panel = {}
for c in cols:
    wide = df.pivot(index="date", columns="code", values=c).reindex(index=dates, columns=codes)
    panel[c] = wide

# id -> module path
id2mod = {}
for py in (root / "agent" / "src" / "factors" / "zoo").rglob("*.py"):
    txt = py.read_text(encoding="utf-8", errors="replace")
    for line in txt.splitlines():
        ls = line.strip()
        if ls.startswith("'id':") or ls.startswith('"id":'):
            v = ls.split(":", 1)[1].strip().strip(",").strip("'\\"")
            if v:
                id2mod[v] = py
            break

results = {}
for aid in ids:
    rec = {"ok": False}
    try:
        py = id2mod.get(aid)
        if py is None:
            raise RuntimeError("参考 zoo 里找不到该 id")
        rel = py.relative_to(root / "agent")
        mod_name = str(rel.with_suffix("")).replace("/", ".").replace("\\\\", ".")
        mod = __import__(mod_name, fromlist=["compute"])
        need = list((getattr(mod, "__alpha_meta__", {}) or {}).get("columns_required") or [])
        missing = [c for c in need if c not in panel]
        if missing:
            raise RuntimeError(f"面板缺列 {missing}")
        res = mod.compute({k: v for k, v in panel.items()})
        res = res.reindex(index=dates, columns=codes)
        arr = res.to_numpy(dtype=float)
        lines = ["date,code,value"]
        for i, d in enumerate(dates):
            for j, c in enumerate(codes):
                v = arr[i, j]
                lines.append(f"{d},{c},{'' if not np.isfinite(v) else repr(float(v))}")
        out = out_dir / f"{aid}.csv"
        out.write_text("\\n".join(lines) + "\\n", encoding="utf-8")
        rec = {"ok": True, "finite": int(np.isfinite(arr).sum()), "total": int(arr.size), "module": mod_name}
    except Exception as e:
        rec = {"ok": False, "error": f"{type(e).__name__}: {e}"[:300]}
    results[aid] = rec
print(json.dumps(results, ensure_ascii=False))
'''


def make_panel(n_dates: int = 240, n_codes: int = 6, seed: int = 20261008,
               unit: str = "native"):
    """确定性合成面板。

    ⚠️ `n_dates` 必须**大于候选里最大窗口**（实测候选最大 200）—— 否则该因子在面板上全 NaN，
    金标就成了"空对拍"（NaN==NaN 恒过，等于没验证）。240 ⇒ window-200 仍有 40 行真值。

    `unit`（2026-10-08 review CRITICAL-02 新增）：
      · `native`（缺省）—— 本仓单位约定：`amount = vol × vwap` ⇒ `amount/vol == vwap`（R1 实测）；
      · `reference` —— **参考仓单位约定**：`amount = vwap × (vol×100 + 1)` ⇒ 参考仓内联式
        `amount/(vol×100+1) == vwap`。给「参考实现把 VWAP 写成 tushare 单位式」的那一族因子用：
        本仓已把它们的公式改写成 `vwap` 列，只有让夹具满足这个恒等式，两侧才在**同一口径**上对拍
        （否则金标会 encode 那个 100× 的单位差 —— 实测真面板上该式恒为真 VWAP 的 1/100）。
    """
    import datetime

    import numpy as np

    rng = np.random.default_rng(seed)
    codes = [f"E{j:02d}" for j in range(n_codes)]
    start = datetime.date(2024, 1, 1)
    dates = [(start + datetime.timedelta(days=i)).isoformat() for i in range(n_dates)]
    close = 50.0 + np.cumsum(rng.normal(0, 1.0, (n_dates, n_codes)), axis=0)
    high = close + np.abs(rng.normal(0, 0.4, close.shape))
    low = close - np.abs(rng.normal(0, 0.4, close.shape))
    open_ = close + rng.normal(0, 0.2, close.shape)
    vol = np.abs(rng.normal(1.0e6, 1.5e5, close.shape))
    # ⚠️ vwap **不能**等于 close（`amount=vol*close ⇒ vwap≡close ⇒ vwap-close` 退化成 0±ulp
    # ⇒ 依赖该差值的 rank 被浮点噪声主导、两侧 1 ulp 解析差就会让秩整体翻转（实测 17 条金标因此不过）。
    # 用典型定义 `(high+low+close)/3`，并保持与本仓口径一致 `vwap = amount/vol`。
    vwap = (high + low + close) / 3.0
    if unit == "reference":
        amount = vwap * (vol * 100.0 + 1.0)
    else:
        amount = vol * vwap
    return dates, codes, {
        "close": close, "open": open_, "high": high, "low": low,
        "volume": vol, "amount": amount, "vwap": vwap,
    }


# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("因子扩库金标")
_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）


def main() -> int:
    ap = argparse.ArgumentParser(description="用参考 venv 产出扩库金标")
    ap.add_argument("--zoo", required=True)
    ap.add_argument("--ids", default="")
    ap.add_argument("--from-candidates", default="")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--panel-group", default="expand1")
    ap.add_argument("--unit-convention", default="native", choices=["native", "reference"],
                    help="native=本仓（amount=vol*vwap）；reference=参考仓（amount=vwap*(vol*100+1)，"
                         "供参考实现在内联式里用了 tushare 单位的因子族；见 make_panel docstring）")
    ap.add_argument("--force", action="store_true", help="强制重生成基线锚点条目（默认跳过）")
    a = ap.parse_args()

    ids: list[str] = []
    if a.ids:
        ids = [x for x in a.ids.split(",") if x]
    elif a.from_candidates:
        for line in Path(a.from_candidates).read_text(encoding="utf-8").splitlines():
            if line.strip():
                ids.append(json.loads(line)["id"])
    if a.limit:
        ids = ids[: a.limit]
    if not ids:
        print("bad_args: 没有待生成 id")
        return 2

    # **基线条目保护**（实测教训）：条目面板不是 `panel_expand*` 的 —— 即参考仓自带夹具面板上的
    # S7 锚点（panel_academic/panel_alpha101/panel_gtja191_p*/panel_qlib158）—— **不许重生成**：
    # 在合成面板上重算，窗口超过面板长度的因子会得到全 NaN（实测把 academic_carhart_mom 算成
    # finite=0 并把原条目从 manifest 里冲掉 ⇒ 基线丢失）。可用 `--force` 显式覆盖。
    man_p0 = GOLDENS / "manifest.json"
    if man_p0.exists():
        prev0 = {
            e["alpha_id"]: e
            for e in json.loads(man_p0.read_text(encoding="utf-8"))["entries"]
        }
        protected = {
            k
            for k, v in prev0.items()
            if not str(v.get("panel", "")).startswith("panel_expand")
        }
        if protected and not a.force:
            before = len(ids)
            ids = [i for i in ids if i not in protected]
            hit = before - len(ids)
            if hit:
                print(f"基线保护：跳过 {hit} 条（面板非 expand* 的锚点，用 --force 可覆盖）")
    if not ids:
        print("提示：待生成的全部是基线锚点，无需重生成")
        return 0

    dates, codes, cols = make_panel(unit=a.unit_convention)
    GOLDENS.mkdir(parents=True, exist_ok=True)
    panel_path = GOLDENS / f"panel_{a.panel_group}.csv"
    lines = ["date,code," + ",".join(PANEL_COLS)]
    for i, d in enumerate(dates):
        for j, c in enumerate(codes):
            vals = [repr(float(cols[k][i, j])) for k in PANEL_COLS]
            lines.append(f"{d},{c}," + ",".join(vals))
    panel_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    driver = WORK / "_ref_golden_driver.py"
    driver.write_text(DRIVER, encoding="utf-8")
    proc = subprocess.run(
        [str(REF_PY), str(driver), str(panel_path), str(GOLDENS), json.dumps(ids),
         json.dumps(PANEL_COLS)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(REF_ROOT),
    )
    if proc.returncode != 0:
        print("FAIL: 参考侧执行失败")
        print((proc.stdout or "")[-800:], (proc.stderr or "")[-800:])
        return 1
    results = json.loads(proc.stdout.strip().splitlines()[-1])
    # **空对拍守卫**：参考侧算出来全/近乎全 NaN 的金标不入库（NaN==NaN 恒过 = 没验证）
    for aid, rec in list(results.items()):
        if rec.get("ok") and (rec.get("finite") or 0) < 10:
            rec["ok"] = False
            rec["error"] = f"金标近全 NaN（finite={rec.get('finite')}/`{rec.get('total')}`）⇒ 空对拍，拒绝入库"

    man_p = GOLDENS / "manifest.json"
    man = json.loads(man_p.read_text(encoding="utf-8"))
    # ⚠️ 重建条目时**必须保留**已有例外字段（`tolerance_abs`/`exception`）——
    # 否则每次重生成都会静默丢掉登记例外，金标立刻假红（实测踩到：12 条例外被这次重建冲掉 6 条）。
    prev = {e["alpha_id"]: e for e in man["entries"]}
    keep = [e for e in man["entries"] if e["alpha_id"] not in results]
    added, skipped, kept_old = [], [], []
    for aid, rec in results.items():
        if not rec.get("ok"):
            skipped.append((aid, rec.get("error", "?")))
            # 🔴 2026-10-08 review L5-A2：**失败不许删旧金标**。
            # 原实现先把 results 里的 id 从 keep 剔掉，失败的不再补回 ⇒ 重生成失败一次，
            # manifest 里那条金标就**静默消失**（只在 stdout 打一行"跳过 N"；实测当天真发生过：
            # 基线条目被冲掉而 `cargo test` 仍全绿 —— 本轮批7 的集合恒等式断言正是为堵它）。
            if aid in prev:
                keep.append(prev[aid])
                kept_old.append(aid)
            continue
        entry = {
            "alpha_id": aid, "group": a.zoo, "panel": panel_path.name,
            "golden": f"{aid}.csv", "n_dates": len(dates), "n_codes": len(codes),
            "vwap_source": "synthetic",
        }
        old = prev.get(aid)
        if old:
            for k in ("tolerance_abs", "exception", "vwap_source"):
                if k in old and old[k] != entry.get(k):
                    entry[k] = old[k]
        keep.append(entry)
        added.append(aid)
    # **按 zoo 清理**：manifest 里的 id 必须都能在 zoo 里找到定义，否则 cargo test 会 panic
    zoo_dir = ROOT / "scripts" / "md_tools" / "alpha" / "zoo"
    known = set()
    for f in zoo_dir.glob("*.jsonl"):
        for line in f.read_text(encoding="utf-8").splitlines():
            if line.startswith("{"):
                known.add(json.loads(line)["id"])
    before = len(keep)
    keep = [e for e in keep if e["alpha_id"] in known]
    dropped = before - len(keep)
    man["entries"] = keep
    # ALPHA-OPS-02：金标生成环境指纹（参考 venv 的 python/pandas/numpy/bottleneck 版本）
    env = ref_env()
    if env:
        man["ref_env"] = env
    man_p.write_text(json.dumps(man, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"  参考环境指纹 ref_env = {env or '（取不到，manifest 未更新该键）'}")
    print(
        f"面板 {panel_path.name}（{len(dates)}×{len(codes)}）｜金标新增 {len(added)}｜"
        f"跳过 {len(skipped)}（其中保留旧金标 {len(kept_old)}）｜清理无定义条目 {dropped}｜"
        f"manifest 现 {len(keep)} 条"
    )
    for aid, err in skipped[:6]:
        print(f"  跳过 {aid}: {err}")
    print("  新增:", " ".join(added[:12]) + (" …" if len(added) > 12 else ""))
    # 🔴 2026-10-08 review L5-A2：有跳过就**非零退出** —— 否则"重生成失败"和"跑成功"在流水线
    # 里长得一样（调用方只看 rc），金标缺口继续静默扩大。
    if skipped:
        print(f"\nFAIL：{len(skipped)} 条未生成金标（旧条目已保留，未删）—— 请查上面原因后重跑")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
