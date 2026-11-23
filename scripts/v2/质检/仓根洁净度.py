# -*- coding: utf-8 -*-
r"""仓根洁净度：仓库根目录**不许长临时产物**（2026-10-22 新增）。

## 为什么需要

2026-10-20~22 实测：仓根凭空多出 **44 个**临时目录/文件 —— `tmp*/`、`j1_empty_*/`、
`j2_empty_*/`、`mg_scale_*/`、`verify_live*/`、`_ap01_*.csv`。它们全是**进程临时产物**：
不是数据、不是交付物，也没有人手工建过。

    根因（stdlib 源码原文）：CPython `tempfile._candidate_tempdir_list()` 的候选表**最后一项**
    是 `_os.getcwd()`（*"As a last resort, the current directory."*，本机
    `Python313\Lib\tempfile.py` 实测）。本机**受限会话**下 `%TEMP%` 不可写 ⇒
    `tempfile.mkdtemp()` **静默退到 cwd**，而质检/自检的 cwd 恰好是仓根。

逐家族的制造者（可在源码里核，报告里也会打）：

| 家族 | 制造者 | 用途 |
|:--|:--|:--|
| `tmpXXXXXXXX/`（内含 `已知异常.json`） | `质检\门禁可信度.py` 的 G5 自检 | 临时候选台账，验 G5 判据 |
| `j1_empty_*/` | `质检\挂载硬编码收敛.py` 自检⑨ | "扫描根缺失 ⇒ FAIL" 用的空目录 |
| `j2_empty_*/` | `质检\共享层边界.py` 自检⑪ | 同上（共享层版） |
| `mg_scale_*/`（内含 `bars.day.parquet`） | `apps\strategy\tests\test_manage.py` | manage 管线的权重/bars 夹具 |
| `verify_live*/`（内含 `live.duckdb`） | 2026-10-21 实盘只读查证 | 隔离的临时 `LIVE_DATA` 台账副本 |
| `_ap01_*.csv` | 某次对拍探针（一次性脚本） | 对拍输入/输出 |

**为什么必须判**：这些目录空也占目录项，又被 `.gitignore` 遮住 ⇒ 不进 git、不进判据、
没人认领；其中一部分还被**创建时的沙箱 ACL 锁死**（非管理员**读不了也删不掉**，
2026-10-22 实测 8 个）。没有判据就只能靠"下次有人想起再清一遍"。
口径依据：AGENTS.md「文件与工作区」——库根禁止新增临时文件，**一任务一目录**。

## 判据

    R1 仓根（含 `scripts\v2\质检\` 与 `apps\` 一层）**不得出现**登记的瞬时产物家族 ⇒ FAIL
    R2 仓根条目**必须可读**（能列目录）—— 不可读 = 权限实证，须人工清除 ⇒ FAIL，并打印命令
    R3 仓根出现**未知**新条目 ⇒ WARN（未必是垃圾，但要求显式登记进 `ALLOW_ROOTS` 并写来历）
    R4 `_state\tmp`（合法兜底临时根）条目 > 200 或体积 > 500MB ⇒ WARN（提醒清理，不判红）

⚠️ 本域**只判不删**：判据负责"看得见"，清理是人的动作（清理命令在报告末行）。
⚠️ 祖先判据：真正的修法在写入侧（`路径.py::harden_tempfile()` 导入即自愈 +
`门禁.py` 给全部域子进程钉 `TMP/TEMP/TMPDIR`），本域是**回归守卫**——谁把临时目录又写回仓根，
第二天门禁就红。

## 用法

    %PY% scripts\v2\质检\仓根洁净度.py [--json] [--self-test]

退出码：0 PASS/WARN · 1 FAIL · 2 bad_args
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                              # noqa: BLE001
        pass

ROOT = Path(r"E:\A-data")
COMMAND = "仓根洁净度"

#: 瞬时产物家族（**目录名** glob）。来源见模块 docstring 的表；新增一族时同时补 `--self-test` 用例。
JUNK_DIR_GLOBS = (
    "tmp*", "j1_empty_*", "j2_empty_*", "mg_scale_*", "verify_live*",
    "_adata_*", "strat_snap_*", "live_test_*", "rawqc_*", "crypto_qc_base_*",
    "lakeview_selftest_*", "cli_check_*", "preset-render-*", "preset_render_*",
    "defect_check_*", "poolsrc_*", "alpha_comb_*", "regjudge_selftest_*",
    "adata_logqc_*", "t2_qc02_*", "fin_gw_*", "freshness_selftest_*",
    "xdw_selftest_*", "_testeff_*", "mech_lock_st_*", "_venvtest*",
)
#: 瞬时产物家族（**文件名** glob）
JUNK_FILE_GLOBS = ("_ap01_*.csv",)

#: 仓根**合法**条目（放行集）。新增正式目录/文件请在这里登记并注明来历 —— R3 会提示。
#: ⚠️ **业务层 lake 目录名不要在这里写字面量**：门禁「注册表同构」域 D3 会把任何 lake 目录名
#:    清单当成"未登记的注册表副本"判红（2026-10-22 实测一次）。一律从 `路径.LAKE_KEYS` 派生。
ALLOW_ROOTS = {
    # —— 工具与版本控制 ——
    ".git", ".gitattributes", ".gitignore", ".cargo", ".dsh", ".venv", ".workbuddy",
    ".zcode", ".tmp_build", ".agents",
    # —— 仓库自身 ——
    "AGENTS.md", "README.md", "Cargo.toml", "Cargo.lock", "tushare_token.local",
    "apps", "crates", "docs", "scripts", "元数据", "工作区", "报告",
    # —— 正文存档 / 日志 / 会话 / 状态 ——
    "ann_md", "ann_pdf", "rep_md", "rep_sum", "logs", "dsh_sessions", "_state", "_tmp",
    # —— 实盘容器化（2026-10-23 立）——
    #   `docker/` = Dockerfile / compose / .env 模板；`.dockerignore` = build context 白名单
    #   （仓根有 100GB 级数据目录，不设白名单会把它们全送进 daemon）。
    #   判据 = `docker/Dockerfile.rust` 能构建出 linux 制品（门禁「实盘容器」域，待建）。
    "docker", ".dockerignore",
    # —— 加密业务层重建（2026-10-28 P4，lead 拍板）——
    #   `_old_ducklake_crypto_20261028` = **旧 crypto 库改名后的只读保留副本**（38 GB）。
    #   依据 = `工作区\加密业务层重建_20261028\方案_20261028.md` §5 P4.2：v2 上线后旧库只读留 1 个月。
    #   ⚠️ `_old_` 前缀是**判据要求的形态**：`ducklake_crypto_old_*` 这类形如 lake 的裸名会被
    #   「注册表同构判据」当成"未登记副本"判红（见 `backup.rs::EXCLUDE_PREFIXES` 同族注释）。
    #   预计 2026-11-28 删除，届时把本行一并摘掉。
    "_old_ducklake_crypto_20261028",
    # —— 回测索引磁盘缓存（2026-11-18 登记，dev 轮发现 R3 未登记）——
    #   来源 = `apps\strategy\runs_lifecycle.py:163` 的 `<仓根>/_cache/runs_index.json`（增量索引缓存），
    #   `_cache\mat\` 是它物化的中间件。**可删可重建**：删掉只会让下次 `strategy runs` 慢一点，
    #   回测产物/台账不受影响 ⇒ 属"合法但可弃"的缓存，不是临时垃圾。
    "_cache",
}


def _lake_root_names() -> set:
    """业务层 9 个 lake 的**目录名**（从 `路径.LAKE_KEYS` 派生，不写死字面量）。"""
    try:
        import sys as _sys

        _sys.path.insert(0, str(ROOT / "scripts" / "v2"))
        import 路径 as _p                     # noqa: PLC0415

        return {_p.lake_dir(k).name for k in _p.LAKE_KEYS}
    except Exception:                         # noqa: BLE001 —— 派生失败就不放行（会走 R3 WARN）
        return set()


ALLOW_ROOTS |= _lake_root_names()

#: 额外扫描点（这些目录里也曾漏过临时目录，见 2026-10-22 实测）
#: 只比对**目录名**，不做放行集判断（避免把正常脚本误报成"未知条目"）。
EXTRA_SCAN = ("scripts/v2/质检", "apps")

#: `_state\tmp` 的告警阈值
STATE_TMP_MAX_ITEMS = 200
STATE_TMP_MAX_MB = 500


def _is_junk_dir(name: str) -> bool:
    return any(fnmatch.fnmatch(name, g) for g in JUNK_DIR_GLOBS)


def _is_junk_file(name: str) -> bool:
    return any(fnmatch.fnmatch(name, g) for g in JUNK_FILE_GLOBS)


def scan(root: Path) -> dict:
    """扫仓根一层 + `EXTRA_SCAN` 里的一层目录名。返回原始事实（不做判读）。"""
    junk: list[dict] = []
    unreadable: list[str] = []
    unknown: list[str] = []
    try:
        entries = sorted(root.iterdir(), key=lambda p: p.name)
    except OSError as e:
        return {"root": str(root), "error": f"{type(e).__name__}: {e}",
                "junk": [], "unreadable": [], "unknown": [], "scanned": 0}

    for p in entries:
        name = p.name
        if p.is_dir() and _is_junk_dir(name):
            junk.append({"path": str(p), "kind": "dir", "family": "dir-glob"})
            continue
        if p.is_file() and _is_junk_file(name):
            junk.append({"path": str(p), "kind": "file", "family": "file-glob"})
            continue
        # R2：条目必须可读（能列目录/能取属性）
        try:
            if p.is_dir():
                next(iter(p.iterdir()), None)
        except PermissionError:
            unreadable.append(str(p))
            continue
        except OSError:
            pass
        # R3：未知条目
        if name not in ALLOW_ROOTS:
            unknown.append(name)

    for rel in EXTRA_SCAN:
        d = root / rel
        if not d.is_dir():
            continue
        try:
            subs = sorted(d.iterdir(), key=lambda p: p.name)
        except OSError:
            continue
        for p in subs:
            try:
                is_dir = p.is_dir()
            except OSError:
                continue
            if is_dir and _is_junk_dir(p.name):
                junk.append({"path": str(p), "kind": "dir", "family": f"{rel}/dir-glob"})

    return {"root": str(root), "error": None, "junk": junk,
            "unreadable": unreadable, "unknown": unknown, "scanned": len(entries)}


def state_tmp_stats(root: Path) -> dict:
    """`_state\tmp`（合法兜底临时根）的条目数与体积 —— 只看一层 + 递归求体积。"""
    d = root / "_state" / "tmp"
    if not d.is_dir():
        return {"path": str(d), "exists": False, "items": 0, "mb": 0.0}
    try:
        items = [p for p in d.iterdir()]
    except OSError:
        return {"path": str(d), "exists": True, "items": 0, "mb": 0.0}
    total = 0
    for p in items:
        try:
            if p.is_file():
                total += p.stat().st_size
            else:
                total += sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
        except OSError:
            continue
    return {"path": str(d), "exists": True, "items": len(items),
            "mb": round(total / 1e6, 1)}


def judge(facts: dict) -> dict:
    """判读（纯函数，便于自检喂合成事实）。返回 {verdict, fails, warns}。"""
    fails: list[str] = []
    warns: list[str] = []
    if facts.get("error"):
        fails.append(f"扫描失败：{facts['error']}")
    if facts.get("junk"):
        names = [Path(j["path"]).name for j in facts["junk"]]
        fails.append(f"R1 仓内有瞬时产物 {len(names)} 个：{', '.join(names[:8])}"
                     + (" …" if len(names) > 8 else ""))
    if facts.get("unreadable"):
        names = [Path(u).name for u in facts["unreadable"]]
        fails.append(f"R2 有 {len(names)} 个条目**不可读**（沙箱 ACL 锁死，须管理员删除）："
                     f"{', '.join(names[:8])}" + (" …" if len(names) > 8 else ""))
    if facts.get("unknown"):
        warns.append(f"R3 仓根出现未登记条目 {len(facts['unknown'])} 个："
                     f"{', '.join(facts['unknown'][:8])} —— 若非临时产物请登记进 ALLOW_ROOTS")
    st = facts.get("state_tmp") or {}
    if st.get("items", 0) > STATE_TMP_MAX_ITEMS or st.get("mb", 0) > STATE_TMP_MAX_MB:
        warns.append(f"R4 `_state\\tmp` 膨胀：{st.get('items')} 项 / {st.get('mb')} MB"
                     f"（阈值 {STATE_TMP_MAX_ITEMS} 项 / {STATE_TMP_MAX_MB} MB）⇒ 可人工清理")
    verdict = "FAIL" if fails else ("WARN" if warns else "PASS")
    return {"verdict": verdict, "fails": fails, "warns": warns}


def _self_test() -> int:
    """判据自证：**6 例**，含"该红的必须红"与"不该红的必须不红"两类。"""
    checks: list[tuple[str, bool, str]] = []

    def chk(name: str, ok: bool, detail: str = "") -> None:
        checks.append((name, bool(ok), detail))

    clean = {"error": None, "junk": [], "unreadable": [], "unknown": [],
             "state_tmp": {"items": 3, "mb": 1.0}}
    j = judge(clean)
    chk("① 干净仓根 ⇒ PASS", j["verdict"] == "PASS", f"判读={j['verdict']}")

    j = judge({**clean, "junk": [{"path": str(ROOT / "tmpabc12345"), "kind": "dir"}]})
    chk("② 仓根出现 tmp* ⇒ FAIL", j["verdict"] == "FAIL", f"判读={j['verdict']}")

    j = judge({**clean, "junk": [{"path": str(ROOT / "j1_empty_deadbeef"), "kind": "dir"}]})
    chk("③ 仓根出现 j1_empty_* ⇒ FAIL", j["verdict"] == "FAIL", f"判读={j['verdict']}")

    j = judge({**clean, "unknown": ["新目录X"]})
    chk("④ 未知新条目 ⇒ 只 WARN（不误判成垃圾）",
        j["verdict"] == "WARN" and not j["fails"], f"判读={j['verdict']}")

    j = judge({**clean, "unreadable": [str(ROOT / "j1_empty_hxj3ad8d")]})
    chk("⑤ 条目不可读（ACL 锁死）⇒ FAIL（命令已打印，不是静默降级）",
        j["verdict"] == "FAIL" and "管理员" in j["fails"][0], f"判读={j['verdict']}")

    j = judge({**clean, "state_tmp": {"items": 999, "mb": 1.0}})
    chk("⑥ `_state\\tmp` 膨胀 ⇒ WARN", j["verdict"] == "WARN", f"判读={j['verdict']}")

    ok = 0
    print(f"【{COMMAND} 自检】{len(checks)} 例")
    for name, passed, detail in checks:
        print(("  ✓ " if passed else "  ✗ ") + name + (f"   [实际] {detail}" if detail else ""))
        ok += bool(passed)
    print(f"自检：{ok}/{len(checks)} 通过")
    return 0 if ok == len(checks) else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=COMMAND)
    ap.add_argument("--json", action="store_true", help="envelope schema=1")
    ap.add_argument("--self-test", action="store_true", help="判据自证（6 例）")
    ap.add_argument("--root", default=str(ROOT), help="仓根（默认 E:\\A-data）")
    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        return 0 if e.code in (0, None) else 2

    if a.self_test:
        return _self_test()

    root = Path(a.root)
    facts = scan(root)
    facts["state_tmp"] = state_tmp_stats(root)
    res = judge(facts)

    if a.json:
        print(json.dumps({"schema": 1, "ok": res["verdict"] in ("PASS", "WARN"),
                          "command": COMMAND,
                          "data": {"verdict": res["verdict"], "fails": res["fails"],
                                   "warns": res["warns"], "junk": facts["junk"],
                                   "unreadable": facts["unreadable"],
                                   "unknown": facts["unknown"],
                                   "state_tmp": facts["state_tmp"]}},
                         ensure_ascii=False))
        return 0 if res["verdict"] in ("PASS", "WARN") else 1

    print(f"[{COMMAND}] 仓根 {root}（一层 {facts['scanned']} 项 + 额外扫描 {len(EXTRA_SCAN)} 处）")
    for f in res["fails"]:
        print(f"  ✗ {f}")
    for w in res["warns"]:
        print(f"  ⚠ {w}")
    st = facts["state_tmp"]
    print(f"  兜底临时根 {st['path']}：{st['items']} 项 / {st['mb']} MB")
    if res["fails"]:
        print("  处置：① 临时产物直接删（`rm -rf <dir>`）；"
              "② 不可读的须**管理员**执行：`takeown /F <dir> /R /D Y` + "
              "`icacls <dir> /grant %USERNAME%:F /T` + `rd /s /q <dir>`；"
              "③ 防复发：`路径.py::harden_tempfile()` 与 `门禁.py` 的 TMP 钉扎")
    print(f"==> 仓根洁净度 {res['verdict']}"
          + (f"（{len(res['fails'])} 项红 / {len(res['warns'])} 项告警）" if res["fails"] or res["warns"] else ""))
    return 0 if res["verdict"] in ("PASS", "WARN") else 1


if __name__ == "__main__":
    raise SystemExit(main())
