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
    raise SystemExit(main())
