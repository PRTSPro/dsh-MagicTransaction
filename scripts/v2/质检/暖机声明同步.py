# -*- coding: utf-8 -*-
"""把 zoo 里的 `min_warmup_bars` 同步为引擎**推导值**（消除静态门告警噪音）。

背景：静态门对每个因子推导实际需要的暖机（窗口累加），与声明值差 1 就 WARN。
告警本身不影响 rc，但 55 条 WARN 会污染 `门禁.py` 的「判读」列 ——
"长期误报会训练人忽略告警"，所以把声明同步成推导值。

做法：读 `alpha check --json` 的 warn[]，按 (file, line, id) 定位，
**只替换该行的 `"min_warmup_bars":N` 数字**（不动其他字段/格式/行序）。

用法：python scripts\\v2\\质检\\暖机声明同步.py
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

ROOT = Path(r"E:\A-data")
ZOO = ROOT / "scripts" / "md_tools" / "alpha" / "zoo"
EXE = ROOT / "scripts" / "md_tools" / "target" / "release" / "md_tools.exe"


def run_check_json() -> dict:
    p = subprocess.run([str(EXE), "alpha", "check", "--json"], capture_output=True,
                       text=True, encoding="utf-8", errors="replace")
    txt = p.stdout or ""
    start = txt.find("{")
    if start < 0:
        raise SystemExit("alpha check 没有输出 JSON")
    return json.loads(txt[start:])


# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("暖机声明同步")
_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）


def main() -> int:
    data = run_check_json()["data"]
    warns = data.get("warn") or []
    if not warns:
        print(f"无告警（已一致）。n_ok={data.get('n_ok')} n_warn=0")
        return 0

    # 按文件分组
    by_file: dict[str, list[dict]] = {}
    for w in warns:
        if "derived_warmup" not in w or "declared_warmup" not in w:
            continue
        by_file.setdefault(w["file"], []).append(w)

    patched = 0
    for fname, ws in by_file.items():
        p = ZOO / fname
        raw = p.read_bytes()
        crlf = b"\r\n" in raw
        lines = raw.decode("utf-8").replace("\r\n", "\n").split("\n")
        for w in ws:
            ln = w["line"]
            # 行号语义不确定，按 id 校验
            for idx in (ln - 1, ln):
                if not (0 <= idx < len(lines)):
                    continue
                s = lines[idx]
                if not s.startswith("{"):
                    continue
                try:
                    rec = json.loads(s)
                except Exception:
                    continue
                if rec.get("id") != w["id"]:
                    continue
                if rec.get("min_warmup_bars") == w["derived_warmup"]:
                    break
                new_s, n = re.subn(
                    r'"min_warmup_bars"\s*:\s*\d+',
                    f'"min_warmup_bars": {w["derived_warmup"]}',
                    s,
                    count=1,
                )
                if n:
                    lines[idx] = new_s
                    patched += 1
                break
        body = "\n".join(lines)
        p.write_bytes((body.replace("\n", "\r\n") if crlf else body).encode("utf-8"))

    # 复核
    data2 = run_check_json()["data"]
    print(f"修补 {patched} 行｜复核 n_ok={data2['n_ok']} n_warn={data2['n_warn']}")
    return 0 if data2["n_warn"] == 0 else 1


if __name__ == "__main__":
    # ── CLI 守卫（.agents\docs\CLI接口规范.md §6；门禁「CLI 契约」域 F2/F6）──────────
    # -h/--help 打用法退 0；未知旗标 bad_args 退 2；取值旗标缺值 bad_args。
    # `_cli` 导入即做 stdout/stderr 编码兜底（GBK 管道下打 ⇒/✓ 不再崩，已知陷阱 14）。
    _KNOWN_FLAGS = ()
    _VALUE_FLAGS = ()
    import os as _os_q, sys as _sys_q
    _here_q = _os_q.path.dirname(_os_q.path.abspath(__file__))
    for _d_q in (_here_q, _os_q.path.dirname(_here_q)):
        if _d_q not in _sys_q.path:
            _sys_q.path.insert(0, _d_q)
    from _cli import guard_argv as _guard_q
    _guard_q(_KNOWN_FLAGS, __doc__, value_flags=_VALUE_FLAGS,
              command="暖机声明同步", allow_positional=False)
    raise SystemExit(_LOG.run(main))
