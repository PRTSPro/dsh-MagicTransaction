"""回测 run 目录的生命周期（DEF-20261026-15 / DEF-20261022-15）：标记、盘点、回收计划。

为什么要有它
------------
`工作区\\回测\\runs\\<策略>_<时刻>\\` 是**临时中间产物目录**（与正式交付目录
`报告\\回测\\<策略>\\<run>\\` 是两回事）。它有三个老问题：

1. **没有状态标记** ⇒ "成功"与"跑崩/被 kill"在目录里长得一样，谁也不敢删；
2. **没有回收判据** ⇒ 目录数每跑一次 +1，只能靠人记得清（DEF-20261022-15 判据③）；
3. **溯源只有一个方向** ⇒ 从 run 目录看不出正式产物在哪（反向索引要扫 4000+ 个 `run.json`）。

本模块一次解决三件，**判据都能变红**：

| 机制 | 字段/接口 | 判据（`tests/test_runs_lifecycle.py`） |
|:--|:--|:--|
| 状态标记 | `<run_dir>/run.marker.json`（`status`/`run_id`/`artifact_dir`） | 成功 run 有 marker；失败 run 没有 ⇒ 不是回收候选 |
| 反向索引 | `artifact_index()` 读 `报告\\回测\\*\\*\\run.json` 的 `out_dir` | 从 run 目录一步拿到正式产物目录 |
| 回收计划 | `plan()` / `apply()` / CLI `runs prune --plan|--apply` | 失败 run **永不**进候选；`--plan` 不动任何东西 |

三条纪律（缺一条就是事故）
--------------------------
1. **失败 run 保留 `inputs/`**：`_prune_run_inputs`（pipeline）只在成功路径删中间件；
   本模块的回收**只认"正式产物已存在"的证据** —— 没有证据的目录一律不动（`protected_no_artifact`）。
2. **`--apply` 是"先移到归档区再删源"**（`G:\\A-data_archive\\回测runs_gc_<日期>\\` + `_台账.jsonl`），
   可回滚、有留痕；**缺省 `--plan`**，一个字节都不动。
3. **不猜内容**：排序键优先 marker 的 `finished_at` → `metrics.json.created_at` → 目录 mtime。

⚠️ 生产缺省**不自动删**：`auto_gc()` 默认只出计划（`ADATA_RUNS_GC=plan`），
`ADATA_RUNS_GC=apply` 才真的搬。是否让日更/回测自动真删是**运维决策**（删数据 = 老板拍板项），
本模块只负责"机制 + 可判红的判据"。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

#: 标记文件（run 目录自证：状态 + 正式产物指针）
MARKER_NAME = "run.marker.json"
MARKER_SCHEMA = 1

#: 自动回收开关（生产缺省 `plan` = 只出计划不删；`apply` 才搬；`off` 完全不做）
ENV_AUTOG = "ADATA_RUNS_GC"
#: runs 根的覆盖口（**测试用**：夹具目录；生产不设 ⇒ `工作区/回测/runs`）
ENV_RUNS_ROOT = "ADATA_RUNS_ROOT"
#: 归档根（缺省 G 盘；测试用临时目录）
ENV_ARCHIVE_ROOT = "ADATA_ARCHIVE_ROOT"

_REPO_ROOT = Path(__file__).resolve().parents[2]

#: 受保护的最短年龄（小时）：刚跑完的 run 目录可能被在跑的进程/人工复盘继续用
DEFAULT_PROTECT_HOURS = 24.0
#: 自动回收的年龄窗口（天）
DEFAULT_OLDER_THAN_DAYS = 7.0
#: 自动回收保留的最近条数
DEFAULT_KEEP_LAST = 20


# ---------------------------------------------------------------- 路径


def runs_root(repo_root: str | Path | None = None) -> str:
    """临时 run 目录根（`工作区/回测/runs`）；`ADATA_RUNS_ROOT` 可覆盖（测试夹具）。"""
    p = os.environ.get(ENV_RUNS_ROOT, "").strip()
    if p:
        return os.path.abspath(p)
    root = Path(repo_root) if repo_root else _REPO_ROOT
    return str(root / "工作区" / "回测" / "runs")


def reports_root(repo_root: str | Path | None = None) -> str:
    """正式产物根（`报告/回测`）。"""
    root = Path(repo_root) if repo_root else _REPO_ROOT
    return str(root / "报告" / "回测")


def archive_root() -> str:
    """归档根（`--apply` 的去处；可回滚）。

    单一来源 = `scripts\\v2\\路径.py::ARCHIVE_ROOT`（环境变量 `ADATA_ARCHIVE_ROOT` 逃生）；
    本模块的 `ENV_ARCHIVE_ROOT` 仍优先（测试夹具用）。**不再自带盘符字面量**
    （门禁「跨盘一致性」D1 会判新文件带 `X:\\A-data…` 字面量）。
    """
    p = os.environ.get(ENV_ARCHIVE_ROOT, "").strip()
    if p:
        return os.path.abspath(p)
    import sys as _sys_rl
    import pathlib as _pl_rl
    _v2 = str(_pl_rl.Path(__file__).resolve().parents[2] / "scripts" / "v2")
    if _v2 not in _sys_rl.path:
        _sys_rl.path.insert(0, _v2)
    from 路径 import ARCHIVE_ROOT as _AR   # noqa: PLC0415

    return str(_AR)


# ---------------------------------------------------------------- 标记


def write_marker(run_dir: str, *, status: str, artifact_dir: str | None,
                 run_id: str | None, strategy_stem: str | None,
                 extra: dict | None = None) -> dict:
    """写 `run.marker.json`（原子）—— 让"这个目录是什么状态、正式产物在哪"可机读。

    `status`：
      - `success`          ：成功且已落正式产物（`artifact_dir` 非空且存在）；
      - `success-no-report`：成功但用 `--no-report` 跑（没有正式产物 ⇒ 中间件就是唯一证据，
        回收默认**不碰**它 —— 那已经不是"临时中间产物"了）；
      - `failed`           ：失败（**由调用方在异常路径写**；缺省不存在 marker 也按失败对待）。
    """
    ad = os.path.abspath(str(artifact_dir)) if artifact_dir else None
    body: dict[str, Any] = {
        "schema": MARKER_SCHEMA,
        "status": str(status),
        "run_dir": os.path.abspath(str(run_dir)),
        "run_id": run_id or (os.path.basename(ad) if ad else None),
        "artifact_dir": ad,
        "artifact_exists": bool(ad and os.path.isdir(ad)),
        "strategy_stem": strategy_stem,
        "finished_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
    }
    if extra:
        for k, v in extra.items():
            body.setdefault(k, v)
    p = os.path.join(str(run_dir), MARKER_NAME)
    tmp = p + f".tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(body, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)
    return body


def read_marker(run_dir: str) -> dict | None:
    p = os.path.join(str(run_dir), MARKER_NAME)
    if not os.path.isfile(p):
        return None
    try:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except Exception:                                  # noqa: BLE001 —— 坏 marker 按"无证据"处理
        return None


# ---------------------------------------------------------------- 反向索引


def artifact_index(report_root: str | Path | None = None, *,
                   cache_path: str | None = None, refresh_secs: float = 3600.0) -> dict:
    """`out_dir`（临时 run 目录）→ 正式产物目录 的反向索引。

    权威来源 = 每个正式 run 的 `run.json` / `metrics.json` 里的 `out_dir` + `artifact_dir`
    （**生产者自己写的**，不猜命名）。缺省带磁盘缓存（`<仓根>/_cache/runs_index.json`），
    过期或 `refresh_secs=0` 就重建 —— 扫 4000+ 个 `run.json` 实测 14 秒，不该每次回测都付。
    """
    root = os.path.abspath(str(report_root or reports_root()))
    cp = cache_path
    if cp is None:
        cp = str(_REPO_ROOT / "_cache" / "runs_index.json")
    if cp and refresh_secs > 0 and os.path.isfile(cp):
        try:
            age = datetime.now().timestamp() - os.path.getmtime(cp)
            if age < refresh_secs:
                with open(cp, encoding="utf-8") as f:
                    d = json.load(f)
                if isinstance(d.get("entries"), dict) and d.get("report_root") == root:
                    d["cached"] = True
                    return d
        except Exception:                              # noqa: BLE001 —— 坏缓存就重建
            pass
    entries: dict[str, dict] = {}
    n_rj = 0
    if os.path.isdir(root):
        for st in sorted(os.listdir(root)):
            sp = os.path.join(root, st)
            if not os.path.isdir(sp):
                continue
            try:
                runs = sorted(os.listdir(sp))
            except OSError:
                continue
            for r in runs:
                rp = os.path.join(sp, r)
                rj = os.path.join(rp, "run.json")
                if not os.path.isfile(rj):
                    continue
                n_rj += 1
                od, ad = None, None
                try:
                    with open(rj, encoding="utf-8") as f:
                        d = json.load(f)
                    ad = d.get("artifact_dir") or rp
                except Exception:                      # noqa: BLE001
                    continue
                mp = os.path.join(rp, "metrics.json")
                if os.path.isfile(mp):
                    try:
                        with open(mp, encoding="utf-8") as f:
                            od = (json.load(f) or {}).get("out_dir")
                    except Exception:                  # noqa: BLE001
                        od = None
                if od:
                    entries[os.path.normcase(os.path.abspath(str(od)))] = {
                        "artifact_dir": os.path.abspath(str(ad)),
                        "run_id": os.path.basename(rp),
                        "strategy": st,
                    }
    out = {"schema": MARKER_SCHEMA, "report_root": root, "built_at": datetime.now().isoformat(
        timespec="seconds"), "n_run_json": n_rj, "entries": entries, "cached": False}
    if cp:
        try:
            os.makedirs(os.path.dirname(cp), exist_ok=True)
            tmp = cp + f".tmp.{os.getpid()}"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(out, f, ensure_ascii=False)
            os.replace(tmp, cp)
        except Exception:                              # noqa: BLE001 —— 缓存写不了不影响功能
            pass
    return out


# ---------------------------------------------------------------- 盘点


def _dir_bytes(p: str) -> tuple[int, int]:
    total = 0
    n = 0
    for dp, _dn, fs in os.walk(p):
        for f in fs:
            try:
                total += os.path.getsize(os.path.join(dp, f))
                n += 1
            except OSError:
                pass
    return total, n


def _cached_bytes(p: str) -> int:
    """`inputs/*.ref.json` 指的缓存实体字节数（**不计入 run 目录实占**，但要看得住它）。"""
    d = os.path.join(p, "inputs")
    tot = 0
    if not os.path.isdir(d):
        return 0
    for f in os.listdir(d):
        if not f.endswith(".ref.json"):
            continue
        try:
            with open(os.path.join(d, f), encoding="utf-8") as fh:
                r = json.load(fh)
            tot += int(r.get("bytes") or 0)
        except Exception:                              # noqa: BLE001
            continue
    return tot


def _inputs_bytes(p: str) -> tuple[int, int]:
    d = os.path.join(p, "inputs")
    if not os.path.isdir(d):
        return 0, 0
    total, n = 0, 0
    for dp, _dn, fs in os.walk(d):
        for f in fs:
            try:
                total += os.path.getsize(os.path.join(dp, f))
                n += 1
            except OSError:
                pass
    return total, n


def scan(root: str | None = None, *, report_root: str | None = None,
         index: dict | None = None, sizes: bool = True) -> dict:
    """盘点 runs 根：每个目录的状态、体积、正式产物证据（**只读**）。

    证据链：marker 的 `artifact_dir` > 反向索引（`run.json.out_dir` 命中）> 无。
    没有证据 ⇒ `status="unknown"`（可能是跑崩、可能是 `--no-report` 的正式研究 run
    —— 两者都不该被自动回收）。

    `sizes=False` ⇒ **跳过体积统计**（不 `os.walk`）：`auto_gc` 每次回测后都要盘一次，
    而 528 个目录逐个 `os.walk` 是几百毫秒到秒级；回收计划只需要"哪些是候选"，
    候选的体积在 `fill_sizes()` 里单独补（候选通常是个位数）。
    """
    root = os.path.abspath(str(root or runs_root()))
    idx = index if index is not None else artifact_index(report_root)
    entries = idx.get("entries") or {}
    rows: list[dict] = []
    if not os.path.isdir(root):
        return {"schema": MARKER_SCHEMA, "root": root, "rows": [], "dirs": 0, "bytes": 0,
                "note": "runs 根不存在"}
    for name in sorted(os.listdir(root)):
        p = os.path.join(root, name)
        if not os.path.isdir(p):
            continue
        marker = read_marker(p)
        art = None
        run_id = None
        if marker:
            art = marker.get("artifact_dir")
            run_id = marker.get("run_id")
            status = str(marker.get("status") or "unknown")
        else:
            hit = entries.get(os.path.normcase(os.path.abspath(p)))
            if hit:
                art = hit.get("artifact_dir")
                run_id = hit.get("run_id")
                status = "success"                     # 有正式产物证据（老 run）
            else:
                status = "unknown"
        if sizes:
            size, files = _dir_bytes(p)
            in_b, in_n = _inputs_bytes(p)
            cached = _cached_bytes(p)
        else:
            size = files = in_b = 0
            in_n = 1 if os.path.isdir(os.path.join(p, "inputs")) else 0
            cached = 0
        ts = _created_ts(p, marker)
        rows.append({
            "name": name, "path": p, "bytes": size, "files": files,
            "status": status, "marker": bool(marker),
            "artifact_dir": art, "artifact_exists": bool(art and os.path.isdir(str(art))),
            "run_id": run_id, "inputs_bytes": in_b, "inputs_files": in_n,
            "cached_bytes": cached, "ts": ts,
            "age_days": round((datetime.now().timestamp() - ts) / 86400, 2),
        })
    total = sum(r["bytes"] for r in rows)
    with_inputs = [r for r in rows if r["inputs_files"]]
    payload = {
        "schema": MARKER_SCHEMA, "root": root, "report_root": idx.get("report_root"),
        "index_cached": idx.get("cached"), "dirs": len(rows), "bytes": total,
        "bytes_mb": round(total / 1024 ** 2, 1),
        "sizes_measured": bool(sizes),
        "n_marker": sum(1 for r in rows if r["marker"]),
        "n_success": sum(1 for r in rows if r["status"] == "success"),
        "n_success_no_report": sum(1 for r in rows if r["status"] == "success-no-report"),
        "n_unknown": sum(1 for r in rows if r["status"] == "unknown"),
        "n_artifact_exists": sum(1 for r in rows if r["artifact_exists"]),
        "n_inputs_retained": len(with_inputs),
        "inputs_bytes_mb": round(sum(r["inputs_bytes"] for r in with_inputs) / 1024 ** 2, 1),
        "cached_bytes_mb": round(sum(r["cached_bytes"] for r in rows) / 1024 ** 2, 1),
        "rows": rows,
    }
    return payload


def fill_sizes(rows: list[dict]) -> None:
    """给（少量）候选行补体积 —— `scan(sizes=False)` 之后的补救，避免全量 `os.walk`。"""
    for r in rows:
        if r.get("bytes"):
            continue
        size, files = _dir_bytes(r["path"])
        in_b, in_n = _inputs_bytes(r["path"])
        r.update(bytes=size, files=files, inputs_bytes=in_b, inputs_files=in_n,
                 cached_bytes=_cached_bytes(r["path"]))


def _created_ts(p: str, marker: dict | None) -> float:
    for v in ((marker or {}).get("finished_at"),):
        if v:
            try:
                return datetime.fromisoformat(str(v)).timestamp()
            except ValueError:
                pass
    mp = os.path.join(p, "metrics.json")
    if os.path.isfile(mp):
        try:
            with open(mp, encoding="utf-8") as f:
                c = json.load(f).get("created_at")
            if c:
                return datetime.fromisoformat(str(c).replace("Z", "+00:00")).timestamp()
        except Exception:                              # noqa: BLE001
            pass
    return os.path.getmtime(p)


# ---------------------------------------------------------------- 计划 / 回收


def _stem(name: str) -> str:
    """`<策略>_<YYYYMMDD>_<HHMMSS>` → `<策略>`（per-strategy 分组用）。"""
    parts = name.rsplit("_", 2)
    return parts[0] if len(parts) == 3 and parts[1].isdigit() else name


def plan(rows: list[dict], *, keep_last: int = DEFAULT_KEEP_LAST,
         older_than_days: float = DEFAULT_OLDER_THAN_DAYS, per_strategy: bool = False,
         protect_hours: float = DEFAULT_PROTECT_HOURS,
         require_artifact: bool = True) -> dict:
    """出回收计划：**候选**（可搬走）+ **跳过**（逐条给理由）。一个字节都不动。

    保护规则（**每一条都能变红**，见测试用例）：
      - `protected_no_artifact`：没有"正式产物已存在"的证据 ⇒ 不动
        （失败 run / 跑崩 run / `--no-report` 研究 run 全落这一类 ⇒ **失败 run 仍保留 inputs**）；
      - `protected_recent`：比 `protect_hours` 新 ⇒ 不动（可能在跑 / 人工正在复盘）；
      - `keep_last`：最近 N 个（或每策略 N 个）⇒ 不动。
    """
    now = datetime.now().timestamp()
    rows_sorted = sorted(rows, key=lambda r: r["ts"], reverse=True)
    keep: set[str] = set()
    if per_strategy:
        seen: dict[str, int] = {}
        for r in rows_sorted:
            s = _stem(r["name"])
            if seen.get(s, 0) < keep_last:
                keep.add(r["name"])
                seen[s] = seen.get(s, 0) + 1
    else:
        keep = {r["name"] for r in rows_sorted[:max(0, keep_last)]}
    cutoff = now - float(older_than_days) * 86400
    protect_ts = now - float(protect_hours) * 3600.0
    cand: list[dict] = []
    skipped: list[dict] = []
    for r in rows_sorted:
        if r["name"] in keep:
            skipped.append({"name": r["name"], "why": "keep_last"})
            continue
        # 顺序有意如此：`protected_recent` 比 `younger_than_older_than` **更响** ——
        # 一个 1 小时前动过的目录，"太新了可能还在跑"比"没到年龄窗"更接近真相。
        if r["ts"] >= protect_ts:
            skipped.append({"name": r["name"], "why": "protected_recent"})
            continue
        if r["ts"] >= cutoff:
            skipped.append({"name": r["name"], "why": "younger_than_older_than"})
            continue
        if r["status"] == "success-no-report":
            skipped.append({"name": r["name"], "why": "protected_no_report"})
            continue
        if require_artifact and not r["artifact_exists"]:
            skipped.append({"name": r["name"], "why": "protected_no_artifact"})
            continue
        cand.append(r)
    return {"keep_last": keep_last, "older_than_days": older_than_days,
            "per_strategy": per_strategy, "protect_hours": protect_hours,
            "require_artifact": require_artifact,
            "candidates": cand, "skipped": skipped,
            "candidates_n": len(cand),
            "reclaim_mb": round(sum(r["bytes"] for r in cand) / 1024 ** 2, 1),
            "candidates_inputs_mb": round(sum(r["inputs_bytes"] for r in cand) / 1024 ** 2, 1),
            "skipped_n": len(skipped)}


def apply(cand: list[dict], *, archive: str | None = None, dry: bool = False,
          reason: str = "runs_gc") -> dict:
    """把候选目录**搬**到归档区（可回滚），逐条写台账；`dry=True` 只演练。

    搬之前**逐条复核**（TOCTOU）：正式产物仍在、且目录仍存在 —— 任何一条不成立就跳过，
    不赌"刚才扫描时是对的"。
    """
    arch = os.path.abspath(archive) if archive else os.path.join(
        archive_root(), f"回测runs_gc_{datetime.now():%Y%m%d}")
    out: dict[str, Any] = {"archive": arch, "dry": bool(dry), "moved": 0, "moved_mb": 0.0,
                           "failed": [], "skipped": [], "ledger": None}
    if dry:
        out["would_move"] = [{"name": c["name"], "bytes": c["bytes"]} for c in cand]
        out["would_move_mb"] = round(sum(c["bytes"] for c in cand) / 1024 ** 2, 1)
        return out
    if not cand:
        return out
    os.makedirs(arch, exist_ok=True)
    ledger = os.path.join(arch, "_台账.jsonl")
    out["ledger"] = ledger
    for c in cand:
        p = c["path"]
        if not os.path.isdir(p):
            out["skipped"].append({"name": c["name"], "why": "目录已不存在"})
            continue
        if not c.get("artifact_exists") or not os.path.isdir(str(c.get("artifact_dir") or "")):
            out["skipped"].append({"name": c["name"], "why": "正式产物已不在（复核不过）"})
            continue
        try:
            shutil.move(p, os.path.join(arch, c["name"]))
        except Exception as e:                         # noqa: BLE001
            out["failed"].append({"name": c["name"], "error": f"{type(e).__name__}: {e}"})
            continue
        out["moved"] += 1
        out["moved_mb"] += c["bytes"] / 1024 ** 2
        try:
            with open(ledger, "a", encoding="utf-8") as f:
                f.write(json.dumps({"when": datetime.now().isoformat(timespec="seconds"),
                                    "name": c["name"], "bytes": c["bytes"],
                                    "status": c["status"], "artifact_dir": c.get("artifact_dir"),
                                    "reason": reason,
                                    "rollback": f"move {os.path.join(arch, c['name'])} → {p}"},
                                   ensure_ascii=False) + "\n")
        except OSError:
            pass
    out["moved_mb"] = round(out["moved_mb"], 1)
    return out


def auto_gc(*, root: str | None = None, report_root: str | None = None,
            keep_last: int = DEFAULT_KEEP_LAST,
            older_than_days: float = DEFAULT_OLDER_THAN_DAYS,
            protect_hours: float = DEFAULT_PROTECT_HOURS) -> dict:
    """**回测结束后**的自动口（`cli.py` 唯一调用方）。

    模式由 `ADATA_RUNS_GC` 决定：
      - 未设 / `plan`（缺省）：只出计划 + **一行提示**，不删任何东西；
      - `apply`：按 `plan()` 的候选**搬**到归档区（可回滚），逐条台账；
      - `off`：完全不做（旧行为）。
    """
    mode = os.environ.get(ENV_AUTOG, "plan").strip().lower() or "plan"
    out: dict[str, Any] = {"schema": MARKER_SCHEMA, "mode": mode, "root": None,
                           "candidates_n": 0, "reclaim_mb": 0.0, "applied": None}
    if mode in ("off", "0", "false", "no"):
        out["mode"] = "off"
        return out
    rr = root or runs_root()
    if not os.path.isdir(rr):
        out["mode"] = "no_runs_root"
        return out
    # ① 先只用 marker 做一次**零成本**盘点（不扫 `报告\回测`）：
    #    绝大多数回测结束时"按年龄过滤后"根本没有候选 ⇒ 一次 `run.json` 全扫（实测 14 s）
    #    都不该付。只有当候选里出现**没有 marker 的老目录**时，才去建反向索引要证据。
    sc = scan(rr, index={"entries": {}})
    pl_ = plan(sc["rows"], keep_last=keep_last, older_than_days=older_than_days,
               protect_hours=protect_hours)
    idx: dict = {"cached": None}
    if any(not r["marker"] for r in pl_["candidates"]):
        idx = artifact_index(report_root)
        sc = scan(rr, report_root=report_root, index=idx)
        pl_ = plan(sc["rows"], keep_last=keep_last, older_than_days=older_than_days,
                   protect_hours=protect_hours)
    out.update(root=sc["root"], candidates_n=pl_["candidates_n"],
               reclaim_mb=pl_["reclaim_mb"], index_cached=idx.get("cached"))
    if mode != "apply":
        out["note"] = (f"ADATA_RUNS_GC={mode}：只出计划不删（{pl_['candidates_n']} 个候选 / "
                       f"{pl_['reclaim_mb']} MB）；真回收请 `strategy runs prune --apply` "
                       f"或置 ADATA_RUNS_GC=apply")
        return out
    out["applied"] = apply(pl_["candidates"], reason="auto_gc")
    return out
