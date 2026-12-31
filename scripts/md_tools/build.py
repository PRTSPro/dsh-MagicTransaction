# -*- coding: utf-8 -*-
"""cargo 构建包装 —— Rust 开发工作流（2026-09-23 定稿）的执行入口。

三重防呆（实测基线见 工作区/Rust工作流_20260923/Rust开发工作流_20260923.md）：
  1. 单 profile 制：编译类子命令（check/build/test/clippy/run/bench/install/rustc）
     自动注入 --release；显式 --profile 非 release 一律拒绝 ——
     dev profile 触发 DuckDB C++ 冷编 10~30 分钟 + 7.4 GB（2026-09-23 实测踩过）。
  2. 拒绝 cargo clean：target 常驻是「冷编只付一次」的前提；磁盘紧张时
     只允许单独删 target/debug（dev 残渣），release 侧一个字节不动。
  3. CARGO_TARGET_DIR 恒定注入（cwd 无关）：库根 workspace 化后默认 target
     会漂到 E:/A-data/target（违反库根整洁 + 触发全量冷编），必须显式锁回原位。

工具链注入 PATH，绕开本机 bash/pwsh 的 PATH 传递问题（cargo 不在 PATH）。
路径一律正斜杠（Windows 原生支持，规避 shell 转义坑）。
用法：build.py [check|build|test|clippy|run|fmt|...] [cargo参数...]
     无参数 = build --release（历史习惯保留）。
"""
import os
import subprocess
import sys
from pathlib import Path

_RUSTUP_BIN = ((Path(os.environ.get("RUSTUP_HOME") or (Path.home() / ".rustup"))
                / "toolchains" / "stable-x86_64-pc-windows-msvc" / "bin").as_posix())
CARGO = _RUSTUP_BIN + "/cargo.exe"
TOOLBIN = _RUSTUP_BIN
MANIFEST = str(Path(__file__).resolve().parents[2] / "Cargo.toml")  # workspace 根 = 全成员（从本文件推导：worktree 里跑就编 worktree）；单成员用 -p <name>
TARGET_DIR = "E:/A-data/scripts/md_tools/target"

# 会触发编译的子命令 → 必须 --release（单 profile 制）
COMPILE_CMDS = {"check", "build", "test", "clippy", "run", "bench", "install", "rustc"}


def die(msg):
    sys.exit("[build.py] 拒绝执行：" + msg)


args = sys.argv[1:] or ["build", "--release"]
cmd = args[0]

if cmd == "clean":
    die("cargo clean。会删掉 DuckDB C++ 缓存，重付 10~30 分钟冷编 + 3.6 GB；" +
        "磁盘紧张时只允许单独删 target/debug（dev 残渣），release 侧永不清理。")

if cmd == "fmt":
    # cargo fmt 对虚拟 workspace 根（无 [package]）需要 --all 才找到成员目标
    _rest = args[1:]
    if "--all" not in _rest and "-p" not in _rest and "--package" not in _rest:
        args = ["fmt", "--all"] + _rest

if cmd == "clippy":
    # 2026-10-01（全项目 review 修复）：lint 门原先只看 cargo 退出码，而 clippy 的告警
    # **不影响退出码** → 门形同虚设（域内 4 条告警长期未清：backup.rs 三条 + input.rs 一条）。
    # 改为对**本仓成员**把告警升级为错误：`-- -D warnings`。第三方依赖的告警不受影响
    # （clippy 默认只报本包）。
    _rest = args[1:]
    if "-D" not in _rest and "--deny" not in _rest:
        args = ["clippy"] + _rest + ["--", "-D", "warnings"]

if cmd in COMPILE_CMDS:
    rest = args[1:]
    for i, a in enumerate(rest):
        if a == "--profile":
            val = rest[i + 1] if i + 1 < len(rest) else ""
            if val != "release":
                die("--profile " + val + " 被拒绝。本项目单 profile 制，只有 release；" +
                    "dev profile 触发 DuckDB C++ 冷编 10~30 分钟（2026-09-23 实测）。")
        elif a.startswith("--profile="):
            val = a.split("=", 1)[1]
            if val != "release":
                die("--profile=" + val + " 被拒绝。本项目单 profile 制，只有 release。")
    has_profile = any(a == "--profile" or a.startswith("--profile=") for a in rest)
    if "--release" not in rest and not has_profile:
        args = [cmd, "--release"] + rest

env = os.environ.copy()
env["PATH"] = TOOLBIN + ";" + env.get("PATH", "")
env.setdefault("RUSTC", TOOLBIN + "/rustc.exe")
env["CARGO_TARGET_DIR"] = TARGET_DIR
# 🔴 2026-10-22：**把 TMP/TEMP 默认指到仓内**（已知陷阱 #15 的自动化）。
#   本机 `C:\Users\<用户>\AppData\Local\Temp` 对 PowerShell 可写，但 **link.exe 在该目录建临时文件失败**
#   ⇒ `LINK : fatal error LNK1104: 无法打开文件 ...\Temp\lnk{GUID}.tmp`，整条 `test`/`build` 挂掉。
#   实测代价：2026-10-20 连挂 3 次、2026-10-21/22 门禁「Rust 四环 test」每天红（rc=101），
#   而人工加 `$env:TMP=...` 就能过 ⇒ 把人工 workaround 变成默认值。
#   ⚠️ 只在**未显式设置**时兜底（`setdefault` 语义），显式传入仍然优先；目录被 .gitignore 忽略。
_TMPDIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))), ".tmp_build")
try:
    os.makedirs(_TMPDIR, exist_ok=True)
    # ⚠️ **必须覆盖、不能 setdefault**（2026-10-22 实测）：本机 `TMP/TEMP` 常年是
    #    `C:\Users\<用户>\AppData\Local\Temp`，**它存在但不可用于 Rust 构建与测试** ——
    #    实测两种失败：① link.exe 建 `lnk{GUID}.tmp` 失败（LNK1104）；
    #    ② `adata_log` 的 21 个单测里 16 个**瞬间失败**（0.04s，全是 tempfile 相关）。
    #    而把 TMP/TEMP 指到仓内 `.tmp_build` 后两者都过（实测 21/21 PASS）。
    #    ⇒ 只在**显式设了 `ADATA_BUILD_KEEP_TMP=1`** 时才保留调用方的值（逃生阀）。
    if os.environ.get("ADATA_BUILD_KEEP_TMP") != "1":
        env["TMP"] = _TMPDIR
        env["TEMP"] = _TMPDIR
except OSError:      # 建不出来就维持原样（不因为兜底失败把构建搞挂）
    pass
# 2026-10-08（批5）：test/clippy 一律「warning 即错」。
# 起因：一个测试函数漏写 #[test] ⇒ 编译器只给 "function is never used" 警告，
# 测试**静默不跑**而套件全绿（假绿）；加这条后同类问题直接红。
if cmd in ("test", "clippy"):
    env.setdefault("RUSTFLAGS", "-D warnings")

full = list(args)
if "--" in full:
    i = full.index("--")
    full = full[:i] + ["--manifest-path", MANIFEST] + full[i:]
else:
    full = full + ["--manifest-path", MANIFEST]
args = [CARGO] + full
print("RUN:", " ".join(args), flush=True)
r = subprocess.run(args, env=env)
sys.exit(r.returncode)