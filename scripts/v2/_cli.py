# -*- coding: utf-8 -*-
r"""CLI 公共守卫（2026-09-30 CLI 审计 P0-2）。

背景：全项目 25 个 Python 脚本原先既不认 `--help`、也不拦未知参数 —— 传 `--help` 会**直接执行主流程**
（审计实测触发过全量财务重导与元数据写回）。本模块把三件事统一，契约照
`.agents\docs\CLI接口规范.md` §2/§5：

  1. `-h/--help`        → 打印用法（脚本 docstring），退出 0
  2. 未知旗标            → `bad_args: <命令> 未知参数 X（--help 看用法）`，退出 2（不静默忽略）
  3. 取值旗标缺值        → `bad_args: <命令> X 缺少值`，退出 2（此前会 IndexError 变内部错误）

用法（脚本入口一行）：

    from _cli import guard_argv
    guard_argv(_KNOWN_FLAGS, __doc__, value_flags=("--limit",), command="财务质检",
               allow_positional=False)

新增脚本请照此接入；参数白名单写在该脚本的 `_KNOWN_FLAGS` 常量里（未知旗标一律拒绝）。
"""
from __future__ import annotations

import sys

# 模块导入即做 stdout/stderr 编码兜底（2026-09-30 CLI 审计 P0-1）：
# Windows 下 stdout 为管道/文件时 Python 按 locale(cp936) 编码，本模块要把脚本 docstring
# 当用法打印，而 docstring 常含 ⚠️/✓ 等非 GBK 字符 → 不兜底就 UnicodeEncodeError。
# 接入守卫的脚本因此一并解决编码问题（不必各自复制兜底片段）。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                          # noqa: BLE001
        pass


def guard(argv, known=(), usage="", value_flags=(), command="", allow_positional=True):
    """校验命令行参数。命中即 SystemExit(0/2)，否则原样返回 argv。"""
    argv = list(argv)
    # 2026-10-12：本函数的两条早退路径（--help / bad_args）是**正常运行**，不是崩溃 ——
    # 但 `raise SystemExit(...)` 绕过日志的 sys.exit 补丁 ⇒ 会被 atexit 记成"未收尾"，
    # 而每次 --help 都留下一条假告警（实测 22 条）。这里显式收尾把 rc 落账（rc=0 或 2）。
    def _done(rc: int) -> None:
        try:
            m = sys.modules.get("日志")            # 软依赖：没接日志的脚本零影响
            if m is not None:
                m.get().done(rc)
        except Exception:                                          # noqa: BLE001 -- fail-open
            pass
    for a in argv:
        if a in ("-h", "--help"):
            text = (usage or "").strip()
            print(text if text else f"用法：{command or '本脚本'} [--help]")
            _done(0)
            raise SystemExit(0)

    known = set(known)
    value_flags = set(value_flags)
    # 取值旗标的**值**必须跳过，不能当成位置参数（2026-09-30 回归修复：此前
    # `--table stock_universe` 的 "stock_universe" 会被 allow_positional=False 拒掉，
    # 连带 复权因子落地 --日期 / 财务数据落地 --表 / 财务公告流 --起 等全部误报 rc=2）。
    i = 0
    while i < len(argv):
        a = argv[i]
        if a.startswith("-"):
            if a not in known:
                print(f"bad_args: {command} 未知参数 {a}（--help 看用法）", file=sys.stderr)
                _done(2)
                raise SystemExit(2)
            if a in value_flags:
                if i + 1 >= len(argv) or argv[i + 1].startswith("--"):
                    print(f"bad_args: {command} {a} 缺少值（--help 看用法）", file=sys.stderr)
                    _done(2)
                    raise SystemExit(2)
                i += 2
                continue
            i += 1
            continue
        if not allow_positional:
            print(f"bad_args: {command} 多余的位置参数 {a!r}（--help 看用法）", file=sys.stderr)
            _done(2)
            raise SystemExit(2)
        i += 1
    return argv


def guard_argv(known=(), usage="", value_flags=(), command="", allow_positional=True):
    """同 guard，但直接取 `sys.argv[1:]`（脚本入口用）。"""
    return guard(sys.argv[1:], known, usage, value_flags, command, allow_positional)
