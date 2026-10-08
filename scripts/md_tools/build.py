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

CARGO = "C:/Users/<user>/.rustup/toolchains/stable-x86_64-pc-windows-msvc/bin/cargo.exe"
TOOLBIN = "C:/Users/<user>/.rustup/toolchains/stable-x86_64-pc-windows-msvc/bin"
MANIFEST = "E:/A-data/Cargo.toml"  # workspace 根 = 全成员；单成员用 -p <name>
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