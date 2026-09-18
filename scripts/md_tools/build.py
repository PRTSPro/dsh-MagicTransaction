# -*- coding: utf-8 -*-
"""cargo 构建包装:把 Rust 工具链注入 PATH 后再调用(绕开本机 bash 环境传递问题)"""
import os
import subprocess
import sys

CARGO = r"C:\Users/<user>\.rustup\toolchains\stable-x86_64-pc-windows-msvc\bin\cargo.exe"
TOOLBIN = r"C:\Users/<user>\.rustup\toolchains\stable-x86_64-pc-windows-msvc\bin"
MANIFEST = r"F:\A-data\scripts\md_tools\Cargo.toml"

env = os.environ.copy()
env["PATH"] = TOOLBIN + ";" + env.get("PATH", "")
env.setdefault("RUSTC", os.path.join(TOOLBIN, "rustc.exe"))

args = [CARGO] + (sys.argv[1:] or ["build", "--release"]) + ["--manifest-path", MANIFEST]
print("RUN:", " ".join(args), flush=True)
r = subprocess.run(args, env=env)
sys.exit(r.returncode)
