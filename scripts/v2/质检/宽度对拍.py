# -*- coding: utf-8 -*-
r"""显示宽度对拍（**DEF-20261110-67 的判据**）—— Python ⟷ Rust ⟷ 金标，一条命令跑完。

判什么
------
1. **24 条固定探针**（原文照抄 2026-11-10 盘点脚本 `06_width_byte_parity.py:34-59`，不重定义）：
   `scripts\v2\宽度.py::disp_width` 与 `crates\sim_core\src\width.rs::disp_width` **逐字节相等**，
   且都等于**金标**（= 盘点脚本的 `ref()`：剥 ANSI CSI + combining=0 + EAW W|F=2 + 其余 1）。
2. **反例必须红**（`--self-test`）：4 份旧实现各自至少错 1 条，且错在出单记录的那条探针上 ——
   判据"能变红"才有意义（不剥 ANSI ⇒ ANSI 那条 +9；不判 combining ⇒ 组合字符 +1；
   旧 Rust EAW 摘要 ⇒ ✅ −1；`len()` ⇒ 中文/全角一片）。
3. **定义点 ≤2**（主仓）：Python 1（`scripts\v2\宽度.py`）+ Rust 1（`crates\sim_core\src\width.rs`）。
   `apps/sim_train/` 是**独立本地仓**（主仓 ignore，批次3 写权外）⇒ 单列「已登记待办」，不计入主仓分母。
4. `--full`：**全码位** 0..0x10FFFF 逐码位对拍（表过期/漏区间会立刻红）；日常跑 24 探针即可。

怎么跑
------
    %PY% scripts\v2\质检\宽度对拍.py                 # 24 探针 + 定义点（日常，<3s）
    %PY% scripts\v2\质检\宽度对拍.py --self-test     # 追加 4 条旧实现反例（必须红）
    %PY% scripts\v2\质检\宽度对拍.py --full          # 全码位（~15s）
    %PY% scripts\v2\质检\宽度对拍.py --json          # envelope schema=1（机器接口）
    %PY% scripts\v2\质检\宽度对拍.py --emit-tables   # 重新生成 Rust 区间表（换 Unicode 版本时）
    %PY% scripts\v2\质检\宽度对拍.py --no-rust       # 只跑 Python 侧（本机无 rustc 时的降级）

退出码：0 全过 / 1 有不符（探针不等或反例没红或定义点超限）/ 2 用法错 / 3 环境错（找不到 rustc）

为什么 Rust 侧用 `rustc` 直编、不走 cargo
----------------------------------------
`crates/sim_core` 只依赖 `serde_json`，`width.rs` 本身零依赖 ⇒ 用 `#[path]` 把**同一份源文件**
编进一个临时探针即可，**不碰 `CARGO_TARGET_DIR`**（2026-11-11 实测事故：worktree 与主仓共用 target，
在 worktree 编译会把未合并代码落到主仓制品里，见 `.agents\docs\已知陷阱.md`）。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[3]      # scripts/v2/质检/x.py → 仓根
PY_MOD = ROOT / "scripts" / "v2" / "宽度.py"
RS_MOD = ROOT / "crates" / "sim_core" / "src" / "width.rs"
RS_TABLES = ROOT / "crates" / "sim_core" / "src" / "width_tables.rs"
SIMTRAIN_PY = ROOT / "apps" / "sim_train" / "render.py"   # 独立本地仓（只登记，不改）

#: 口径版本（与 `宽度.py::WIDTH_SPEC`、`width.rs::SPEC` 三处同值；不一致即表过期）
SPEC = f"eaw-wf2-combining0-ansi-strip/unidata-{unicodedata.unidata_version}"

#: 24 条固定探针 —— **原文照抄** `工作区\功能与实现盘点_20261110\_工具\06_width_byte_parity.py:34-59`。
PROBES: list[tuple[str, str]] = [
    ("纯中文4字", "中文对齐"),
    ("中英混", "涨幅 12.34%"),
    ("全角字母", "ＡＢＣ"),
    ("全角括号", "（测试）"),
    ("ANSI颜色", "\x1b[31m红色\x1b[0m"),
    ("emoji-对勾", "✅通过"),
    ("emoji-ZWJ家庭", "👨‍👩‍👧家庭"),
    ("组合字符e+U0301", "e\u0301"),
    ("零宽空格", "a\u200bb"),
    ("半角片假名", "ｱｲｳ"),
    ("制表符", "a\tb"),
    ("增补平面CJK", "𠀀𠀁"),
    ("破折号—", "——"),
    ("罗马数字Ⅷ", "Ⅷ"),
    ("带圈数字①", "①"),
    ("韩文", "한국"),
    ("日文假名", "ひらがな"),
    ("纯ASCII", "abc"),
    ("负数带符号", "-1,234.56"),
    ("emoji-手指", "👉"),
    ("emoji-国旗", "🇨🇳"),
    ("变体选择符", "❤\ufe0f"),
    ("左尖括号", "〈"),
    ("竖线表头", "│名称│"),
]

#: 金标口径里**已知与真终端不同**的探针（逐字符 EAW vs 字素簇，属"改判据"范畴，不在本批修）
GRAPHEME_GAP = ("emoji-ZWJ家庭", "零宽空格", "emoji-国旗", "变体选择符")


def gold(s: str) -> int:
    """金标 = 盘点脚本的 `ref()`（**逐字照抄**，改它 = 改判据 = 需老板签字）。"""
    s = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", s)
    w = 0
    for ch in s:
        if unicodedata.combining(ch):
            continue
        w += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return w


# ---------------------------------------------------------------- Python 侧

def load_py_module(root: Path):
    """按路径加载 `scripts/v2/宽度.py`（不 import 整个 scripts.v2 包）。"""
    import importlib.util

    p = root / "scripts" / "v2" / "宽度.py"
    spec = importlib.util.spec_from_file_location("_adata_width", p)
    if spec is None or spec.loader is None:
        raise SystemExit(f"bad_args: 加载不了 {p}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------- Rust 侧

PROBE_RS = r"""// 自动生成（宽度对拍.py）：把同一份 width.rs 编进探针，stdin 每行 = 一个 UTF-8 串的 hex，stdout 每行 = 列宽。
#[path = r"{width_rs}"]
mod width;

use std::io::{{Read, Write}};

fn hex_decode(h: &str) -> Vec<u8> {{
    let b = h.trim().as_bytes();
    let val = |c: u8| -> u8 {{
        match c {{
            b'0'..=b'9' => c - b'0',
            b'a'..=b'f' => c - b'a' + 10,
            b'A'..=b'F' => c - b'A' + 10,
            _ => 0,
        }}
    }};
    let mut v = Vec::with_capacity(b.len() / 2);
    let mut i = 0;
    while i + 1 < b.len() {{
        v.push(val(b[i]) * 16 + val(b[i + 1]));
        i += 2;
    }}
    v
}}

fn main() {{
    let mut input = String::new();
    std::io::stdin().read_to_string(&mut input).expect("read stdin");
    let mut out = String::new();
    for line in input.lines() {{
        if line.trim().is_empty() {{
            continue;
        }}
        let bytes = hex_decode(line);
        let s = String::from_utf8_lossy(&bytes);
        out.push_str(&width::disp_width(&s).to_string());
        out.push('\n');
    }}
    std::io::stdout().write_all(out.as_bytes()).expect("write stdout");
}}
"""


def _valid_exe(p: str | None) -> bool:
    """真·可执行：存在且**非 0 字节**（本机 `~/.cargo/bin/rustc.exe` 是 0 字节坏 shim ⇒ WinError 193）。"""
    try:
        return bool(p) and Path(str(p)).is_file() and Path(str(p)).stat().st_size > 0
    except OSError:
        return False


def find_rustc() -> str | None:
    """按顺序找 rustc：PATH → `~/.cargo/bin/rustc.exe`（需非 0 字节）→ `rustup which rustc` → toolchain 目录。"""
    for cand in (shutil.which("rustc"), str(Path.home() / ".cargo" / "bin" / "rustc.exe")):
        if _valid_exe(cand):
            return str(cand)
    rustup = Path.home() / ".cargo" / "bin" / "rustup.exe"
    if _valid_exe(str(rustup)):
        try:
            cp = subprocess.run([str(rustup), "which", "rustc"], capture_output=True, text=True,
                                encoding="utf-8", errors="replace")
            first = (cp.stdout or "").strip().splitlines()
            if first and _valid_exe(first[0]):
                return first[0]
        except OSError:
            pass
    base = Path.home() / ".rustup" / "toolchains"
    if base.is_dir():
        for p in sorted(base.glob("*/bin/rustc.exe")):
            if _valid_exe(str(p)):
                return str(p)
    return None


def rust_widths(root: Path, strings: list[str], keep: bool = False) -> list[int]:
    """编译探针（rustc 直编，不碰 cargo/target）并跑出每条串的列宽。"""
    rustc = find_rustc()
    if not rustc:
        raise SystemExit("env_error: 找不到 rustc（可用 --no-rust 只跑 Python 侧）")
    wrs = root / "crates" / "sim_core" / "src" / "width.rs"
    tmp = Path(tempfile.mkdtemp(prefix="adata_width_"))
    src = tmp / "probe.rs"
    exe = tmp / ("probe.exe" if os.name == "nt" else "probe")
    src.write_text(PROBE_RS.format(width_rs=str(wrs)), encoding="utf-8")
    cp = subprocess.run([rustc, "-O", "--edition", "2021", "-o", str(exe), str(src)],
                        capture_output=True, text=True, encoding="utf-8", errors="replace")
    if cp.returncode != 0:
        raise SystemExit(f"env_error: rustc 编译探针失败 rc={cp.returncode}\n{cp.stderr[-3000:]}")
    payload = "\n".join(s.encode("utf-8").hex() for s in strings) + "\n"
    rp = subprocess.run([str(exe)], input=payload, capture_output=True, text=True,
                        encoding="utf-8", errors="replace")
    if rp.returncode != 0:
        raise SystemExit(f"env_error: 探针运行失败 rc={rp.returncode}\n{rp.stderr[-2000:]}")
    if not keep:
        shutil.rmtree(tmp, ignore_errors=True)
    else:
        print(f"（--keep：探针留在 {tmp}）")
    out = [ln for ln in rp.stdout.splitlines() if ln.strip()]
    return [int(x) for x in out]


# ---------------------------------------------------------------- 区间表生成

def eaw_ranges(pred) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    start = None
    for cp in range(0x110000):
        if 0xD800 <= cp <= 0xDFFF:          # 代理区：两个 impl 都不会收到（UTF-8 不可编码）
            ok = False
        else:
            ok = pred(chr(cp))
        if ok:
            if start is None:
                start = cp
        else:
            if start is not None:
                out.append((start, cp - 1))
                start = None
    if start is not None:
        out.append((start, 0x10FFFF))
    return out


def emit_tables(root: Path) -> tuple[int, int]:
    """从本机 `unicodedata` 生成 Rust 区间表（**唯一真源**：Python 侧同一份数据）。"""
    wide = eaw_ranges(lambda c: unicodedata.east_asian_width(c) in ("W", "F"))
    zero = eaw_ranges(lambda c: unicodedata.combining(c) != 0)

    def block(name: str, doc: str, rs: list[tuple[int, int]]) -> str:
        lines = [f"/// {doc}", f"pub const {name}: &[(u32, u32)] = &["]
        for lo, hi in rs:
            lines.append(f"    (0x{lo:04X}, 0x{hi:04X}),")
        lines.append("];")
        return "\n".join(lines)

    head = (
        "//! **自动生成，勿手改** —— 生成器 = `scripts\\v2\\质检\\宽度对拍.py --emit-tables`。\n"
        "//!\n"
        f"//! 数据源：Python `unicodedata`（Unicode **{unicodedata.unidata_version}**）的\n"
        "//! `east_asian_width` ∈ {W, F}（= 2 列）与 `combining` ≠ 0（= 0 列）。\n"
        "//! 两侧同源 ⇒ `scripts\\v2\\宽度.py` 与本表对**任意码位**给出同一列宽（`宽度对拍.py --full` 全码位验）。\n"
        "//! 换 Python / Unicode 版本后必须重跑生成器，否则 `宽度对拍.py` 会报「表过期」。\n"
        "//!\n"
        "//! 区间按码位升序、互不重叠；**zero 与 wide 有 3 段重叠**（既是 W/F 又是组合字符的码位），\n"
        "//! 判定顺序必须是 **先 zero 后 wide**（与 Python 侧一致：真值取 0）。\n\n"
        f'pub const TABLES_SPEC: &str = "'
        f"eaw-wf2-combining0-ansi-strip/unidata-{unicodedata.unidata_version}\";\n"
        f"pub const WIDE_RANGES: usize = {len(wide)};\n"
        f"pub const ZERO_RANGES: usize = {len(zero)};\n"
    )
    body = "\n\n".join([
        head,
        block("WIDE", "东亚宽/全角码位（`east_asian_width` ∈ {W, F}）⇒ 2 列。", wide),
        block("ZERO", "组合字符（`unicodedata.combining` ≠ 0）⇒ 0 列。", zero),
    ]) + "\n"
    tgt = root / "crates" / "sim_core" / "src" / "width_tables.rs"
    tgt.write_text(body, encoding="utf-8", newline="\n")
    return len(wide), len(zero)


# ---------------------------------------------------------------- 定义点巡检

PY_DEF_HINT = re.compile(r"^\s*def\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(")
RS_DEF_HINT = re.compile(r"^\s*(?:pub(?:\(crate\))?\s+)?fn\s+(disp_width|is_wide|disp_width_str)\b")

# 本判据自己：`gold()` 是**独立手写**的金标 oracle（照抄门禁盘点脚本的 ref()，逐字未改），
# `no_ansi`/`no_combining` 是**故意写错**的反例 —— 三者都是"尺子"，不是被测实现，
# 故不计入定义点；若计入，判据就会因为"自带一把尺子"而永远判红。
SELF_REL = "scripts/v2/质检/宽度对拍.py"


def scan_defs(root: Path) -> tuple[list[str], list[str], list[str]]:
    """返回 (主仓 Python 定义点, 主仓 Rust 定义点, 独立仓登记项)。"""
    import ast

    py_hits: list[str] = []
    for base in ("scripts", "apps"):
        for p in (root / base).rglob("*.py"):
            posix = p.relative_to(root).as_posix()
            if posix == SELF_REL:
                continue
            if "/tests/" in posix or "/node_modules/" in posix or posix.startswith("apps/sim_train/"):
                continue
            try:
                src = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if "east_asian_width" not in src:
                continue
            try:
                tree = ast.parse(src)
            except SyntaxError:
                continue
            lines = src.split("\n")
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    seg = "\n".join(lines[node.lineno - 1: node.end_lineno])
                    if "east_asian_width" in seg:
                        py_hits.append(f"{posix}:{node.lineno}::{node.name}")
    rs_hits: list[str] = []
    for base in ("scripts", "apps", "crates"):
        for p in (root / base).rglob("*.rs"):
            posix = p.relative_to(root).as_posix()
            if "/target/" in posix or "/tests/" in posix:
                continue
            try:
                src = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for i, ln in enumerate(src.split("\n"), 1):
                if RS_DEF_HINT.match(ln):
                    rs_hits.append(f"{posix}:{i}")
    pending: list[str] = []
    p = root / "apps" / "sim_train" / "render.py"
    if p.is_file():
        src = p.read_text(encoding="utf-8", errors="replace")
        for i, ln in enumerate(src.split("\n"), 1):
            if PY_DEF_HINT.match(ln) and ("disp_width" in ln or "truncate" in ln):
                pending.append(f"apps/sim_train/render.py:{i}（独立本地仓，写权外）")
    return py_hits, rs_hits, pending


# ---------------------------------------------------------------- 旧实现反例（必须红）

def legacy_variants(pymod) -> list[tuple[str, object, str]]:
    """4 份旧实现：各自必须在**出单记录的那条探针**上算错（否则判据没有区分力）。"""
    u = unicodedata

    def no_ansi(s: str) -> int:                      # 旧 Python 10 份：不剥 ANSI
        return sum(2 if u.east_asian_width(c) in ("W", "F") else 1 for c in s)

    def no_combining(s: str) -> int:                 # 旧 render.py:37 truncate 循环：不判 combining
        return sum(2 if u.east_asian_width(c) in ("W", "F") else 1 for c in pymod.strip_ansi(s))

    def len_only(s: str) -> int:                     # `len()` 补位（AGENTS 明令禁止的写法）
        return len(s)

    # 旧 Rust 手写 EAW 区间摘要（render.rs 2026-11-10 版，漏 U+2705 ✅ 等）
    old_wide = [(0x1100, 0x115F), (0x2329, 0x232A), (0x2E80, 0x303E), (0x3041, 0x33FF),
                (0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xA000, 0xA4CF), (0xA960, 0xA97F),
                (0xAC00, 0xD7A3), (0xF900, 0xFAFF), (0xFE10, 0xFE19), (0xFE30, 0xFE6F),
                (0xFF00, 0xFF60), (0xFFE0, 0xFFE6), (0x1F300, 0x1F64F), (0x1F900, 0x1F9FF)]

    def old_rust(s: str) -> int:
        w = 0
        for c in pymod.strip_ansi(s):
            cp = ord(c)
            w += 2 if any(lo <= cp <= hi for lo, hi in old_wide) else 1
        return w

    return [
        ("旧 Python（不剥 ANSI）", no_ansi, "ANSI颜色"),
        ("旧 truncate（不判 combining）", no_combining, "组合字符e+U0301"),
        ("旧 Rust 手写 EAW 摘要（漏 ✅）", old_rust, "emoji-对勾"),
        ("len() 补位", len_only, "纯中文4字"),
    ]


# ---------------------------------------------------------------- 主流程

def self_test(root: Path | None = None, no_rust: bool = False, keep: bool = False) -> int:
    """判据自证入口（`--self-test`）：**超集**，不是"少跑一遍"。

    跑的是：24 探针金标⟷Python⟷Rust 三方对拍 + 定义点 ≤2 棘轮 + **4 条旧实现反例必须红**。
    反例是判据的**区分力证据**：若哪天 `宽度.py` 退化成 `len()`，反例不再算错 ⇒ 本判据当场红。

    为什么要单列一个叫 `self_test` 的函数（而不是把逻辑全塞在 `main()` 里）：
    `自检覆盖.py::_selftest_flags()` 只把「有 `--self-test` 旗标 **且** 有名为
    `self_test`/`selftest`/`cmd_self_test` 的入口函数」的脚本算作候选（见其 `has_fn` 正则）。
    只写 argparse 旗标、没有这个函数 ⇒ 本判据不进那道「写了自检却没人跑」的巡检，
    等于自己绕开了 C2 的收编路径。

    实现上不复制 `main()` 的分支：`main()` 里 `--self-test` 走的是同一段代码，
    这里只负责把参数拼成一次完整调用（**不**反向调用 `self_test()`，避免无限递归）。
    """
    argv = ["--self-test", "--root", str(root or ROOT)]
    if no_rust:
        argv.append("--no-rust")
    if keep:
        argv.append("--keep")
    return main(argv)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="显示宽度对拍（DEF-20261110-67）：24 探针 Python⟷Rust⟷金标 + 定义点巡检",
        epilog="退出码：0 全过 / 1 有不符 / 2 用法错 / 3 环境错",
    )
    ap.add_argument("--json", action="store_true", help="机器接口：stdout 输出 envelope schema=1")
    ap.add_argument("--full", action="store_true", help="全码位 0..0x10FFFF 逐码位对拍（慢）")
    ap.add_argument("--self-test", action="store_true", help="追加 4 条旧实现反例（必须红）")
    ap.add_argument("--emit-tables", action="store_true", help="重新生成 crates/sim_core/src/width_tables.rs")
    ap.add_argument("--no-rust", action="store_true", help="只跑 Python 侧（无 rustc 时降级）")
    ap.add_argument("--root", default=str(ROOT), help=f"仓库根（默认 {ROOT}）")
    ap.add_argument("--keep", action="store_true", help="保留临时探针目录（调试）")
    a = ap.parse_args(argv)

    root = Path(a.root).resolve()
    if a.emit_tables:
        nw, nz = emit_tables(root)
        print(f"已生成 {root / 'crates/sim_core/src/width_tables.rs'}：WIDE {nw} 段 / ZERO {nz} 段（{SPEC}）")
        return 0

    pymod = load_py_module(root)
    fails: list[str] = []
    warns: list[str] = []

    # 口径版本三处一致（不一致 ⇒ 表过期，必须重生成）
    if getattr(pymod, "WIDTH_SPEC", "") != SPEC:
        fails.append(f"Python 侧 WIDTH_SPEC={getattr(pymod, 'WIDTH_SPEC', '?')!r} ≠ {SPEC!r}")
    try:
        rs_src = (root / "crates" / "sim_core" / "src" / "width.rs").read_text(encoding="utf-8")
        if f'"{SPEC}"' not in rs_src:
            fails.append(f"Rust 侧 SPEC 与 {SPEC!r} 不一致（表/算法过期，跑 --emit-tables）")
    except OSError:
        fails.append("读不到 crates/sim_core/src/width.rs")

    # 1) 24 探针
    labels = [lb for lb, _ in PROBES]
    g = [gold(s) for _, s in PROBES]
    py = [pymod.disp_width(s) for _, s in PROBES]
    rs: list[int] | None = None
    if not a.no_rust:
        rs = rust_widths(root, [s for _, s in PROBES], keep=a.keep)
    rows = []
    for i, lb in enumerate(labels):
        bad = py[i] != g[i] or (rs is not None and rs[i] != g[i])
        rows.append(dict(label=lb, gold=g[i], py=py[i], rust=None if rs is None else rs[i], ok=not bad))
        if bad:
            fails.append(f"探针「{lb}」：gold={g[i]} py={py[i]} rust={'—' if rs is None else rs[i]}")

    # 2) 全码位
    full_bad = 0
    if a.full and not a.no_rust:
        cps = [chr(cp) for cp in range(0x110000) if not (0xD800 <= cp <= 0xDFFF)]
        py_all = [pymod.disp_width(c) for c in cps]
        rs_all = rust_widths(root, cps, keep=a.keep)
        diff = [hex(ord(c)) for c, p, q in zip(cps, py_all, rs_all) if p != q]
        full_bad = len(diff)
        if full_bad:
            fails.append(f"全码位对拍：{full_bad} 个码位两侧不等（前 5：{diff[:5]}）")

    # 3) 旧实现反例（必须红）
    legacy_rows = []
    if a.self_test:
        for name, fn, must_fail_label in legacy_variants(pymod):
            diffs = [(lb, fn(s) - gold(s)) for lb, s in PROBES if fn(s) != gold(s)]
            hit = any(lb == must_fail_label for lb, _ in diffs)
            legacy_rows.append(dict(name=name, must_fail=must_fail_label,
                                    diffs={lb: d for lb, d in diffs}, ok=hit))
            if not hit:
                fails.append(f"反例「{name}」没在「{must_fail_label}」上算错 ⇒ 判据没区分力")

    # 4) 定义点
    py_defs, rs_defs, pending = scan_defs(root)
    n_defs = len(py_defs) + len(rs_defs)
    if n_defs > 2:
        fails.append(f"主仓宽度定义点 {n_defs} > 2：py={py_defs} rs={rs_defs}")
    if pending:
        warns.append(f"独立仓待办（写权外）：{pending}")

    verdict = "PASS" if not fails else "FAIL"
    if not fails and warns:
        verdict = "WARN"

    # ---- 人读视图（本表自身走 宽度.py 的 ljust/rjust —— 狗粮）
    w = pymod
    if not a.json:
        print("== 显示宽度对拍 ==")
        print(f"口径 {SPEC}；基准 = 盘点脚本 ref()（逐字未改）；表 = width_tables.rs（WIDE/ZERO 由本机 unicodedata 生成）")
        print(f"{w.ljust('探针', 18)}{w.rjust('金标', 6)}{w.rjust('Python', 8)}{w.rjust('Rust', 6)}  判定")
        for r in rows:
            mark = "✓" if r["ok"] else "✗"
            print(f"{w.ljust(r['label'], 18)}{w.rjust(str(r['gold']), 6)}"
                  f"{w.rjust(str(r['py']), 8)}{w.rjust('—' if r['rust'] is None else str(r['rust']), 6)}  {mark}")
        if a.self_test:
            print("\n-- 旧实现反例（必须红）--")
            for r in legacy_rows:
                d = "、".join(f"{lb} {v:+d}" for lb, v in r["diffs"].items())
                print(f"{'✓' if r['ok'] else '✗'} {w.ljust(r['name'], 30)} 必错项 {r['must_fail']}；实测：{d or '（全对 ⇒ 反例失效！）'}")
        print(f"\n定义点（主仓）：Python {len(py_defs)} · Rust {len(rs_defs)} —— "
              f"共 {n_defs}（判据 ≤2）")
        for d in py_defs + rs_defs:
            print(f"   · {d}")
        print(f"   （本判据自身的金标 oracle 不计入：{SELF_REL} 的 gold()/反例是尺子，"
              f"照抄被门禁盘点脚本的 ref()，若计入就等于尺子自称被测物）")
        if pending:
            print("独立仓（写权外，已登记）：")
            for d in pending:
                print(f"   · {d}")
        if a.full:
            print(f"全码位对拍：{'通过' if full_bad == 0 else f'{full_bad} 个不等'}")
        if warns:
            print("\n提示：")
            for x in warns:
                print(f"   ! {x}")
        print(f"\n==> {verdict}" + ("" if not fails else "（%d 条）" % len(fails)))
        for f in fails:
            print(f"  - {f}")

    if a.json:
        env = dict(schema=1, ok=not fails, verdict=verdict, root=str(root), spec=SPEC,
                   probes=rows, legacy=legacy_rows, defs=dict(py=py_defs, rust=rs_defs,
                                                             main_total=n_defs, pending=pending),
                   full=dict(enabled=a.full, unequal=full_bad),
                   fails=fails, warns=warns, rust=dict(used=not a.no_rust))
        print(json.dumps(env, ensure_ascii=False, indent=1))
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())
