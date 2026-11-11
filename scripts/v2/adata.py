# -*- coding: utf-8 -*-
r"""adata —— **统一命令入口**（2026-10-20 CLI 升级轮批 A）。

用法：`%PY% scripts\v2\adata.py <域> <动词> [参数…]`（参数**原样透传**给目标命令）
     `%PY% scripts\v2\adata.py help [--json] [--all] [<域>]`
     `%PY% scripts\v2\adata.py which <域> <动词>`
     `%PY% scripts\v2\adata.py --list-domains`

## 它是什么 / 不是什么

- **是**：命令面的**薄壳** —— `CLI注册表.py` 说"有哪些命令、在哪、能不能写数据"，
  本脚本只做三件事：查表 → 拼出真实命令 → 原样执行并把**退出码透传**。
- **不是**：不是第二套实现。不解析/不改写任何目标参数（`--dry-run`、`--json` 全由目标命令解释），
  不吞 stdout/stderr，不加缓冲（输出字节与直接调用一致）。
- **不是**：不替代 `日更机械.py`（日更编排仍是它的活儿）。`adata` 面向"人/Agent 找命令并调用"。

## 为什么要有它

Python 侧 165 个脚本入口 + Rust 侧 12 个子命令（2026-11-11 实测 `len(CLI注册表._PY)`；**数字会漂，引用前当日复算**），此前只能靠"记住路径"。`adata help` 按域列出全部命令、
`--json` 给机器枚举（与 `md_tools help --json` 同构），`which` 打印可直接复制的真实命令。

## 退出码

`0` 帮助/查询成功；`1` 帮助接口不自洽（注册表结构异常）；`2` 用法错误（未知域/动词、帮助子命令参数非法）；`130` Ctrl-C 中断；其余 = 目标命令的退出码原样透传
（`0/1/2/3`，语义见 `.agents/docs/CLI接口规范.md` §2）。
"""
from __future__ import annotations

import json
import subprocess
import sys
import unicodedata
from pathlib import Path

# 编码兜底（已知陷阱 14）：GBK 管道下打印 `═`/中文会 UnicodeEncodeError ⇒ 进程先炸、明细全丢
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                          # noqa: BLE001
        pass

sys.path.insert(0, str(Path(__file__).resolve().parent))
import CLI注册表 as REG                                      # noqa: E402

COMMAND = "adata"
SCHEMA = 1
ROOT = REG.ROOT


def _w(s: str) -> int:
    """显示宽度：东亚宽字符算 2（硬性约定三：中文按显示宽度对齐，不能用 len()）。"""
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in s)


def _pad(s: str, width: int) -> str:
    return s + " " * max(0, width - _w(s))


def _trunc(s: str, width: int) -> str:
    if _w(s) <= width:
        return s
    out, acc = "", 0
    for ch in s:
        cw = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        if acc + cw > width - 1:
            break
        out += ch
        acc += cw
    return out + "…"


def usage_text() -> str:
    return (
        "用法：%PY% scripts\\v2\\adata.py <域> <动词> [参数…]   参数原样透传给目标命令\n"
        "     %PY% scripts\\v2\\adata.py help [--json] [--all] [<域>]\n"
        "     %PY% scripts\\v2\\adata.py which <域> <动词>\n"
        "     %PY% scripts\\v2\\adata.py --list-domains\n"
        "\n"
        "例：adata qc 门禁 --sec         adata land 加密日更 --symbols all --json\n"
        "    adata md status --json      adata help qc --all\n"
        "\n"
        "域与命令的唯一真相 = scripts\\v2\\CLI注册表.py（门禁「CLI 注册表」域判双向一致）。\n"
        "一次性命令默认隐藏（--all 显示）；`which` 打印可直接复制的真实命令行。\n"
        "退出码：0 成功 / 1 帮助接口不自洽（注册表异常）/ 2 用法错误 / 130 Ctrl-C 中断；"
        "其余 = 目标命令退出码原样透传（0/1/2/3）。"
    )


def _row(c: dict, vw: int) -> str:
    flags = ("W" if c["writes"] else "-") + ("J" if c["machine"] else "-") + ("D" if c["dry"] else "-")
    return f"  {_pad(c['stability'], 6)} {_pad(c['verb'], vw)} {flags}  {_trunc(c['doc'], 62)}"


def cmd_help(argv: list[str]) -> int:
    """`help [--json] [--all] [<域>]`；未知旗标 rc=2（不静默）。"""
    for a in argv:
        if a.startswith("-") and a not in ("--json", "--all"):
            print(f"bad_args: adata help 未知参数 {a}（可用 --json / --all）", file=sys.stderr)
            return 2
    want_all = "--all" in argv
    as_json = "--json" in argv
    rest = [a for a in argv if not a.startswith("-")]
    if len(rest) > 1:
        print(f"bad_args: adata help 最多一个域（收到 {rest}）", file=sys.stderr)
        return 2
    domain = rest[0] if rest else ""
    if domain and domain not in REG.DOMAINS:
        print(f"bad_args: adata help 未知域 {domain}（可用 {'/'.join(REG.DOMAINS)}）", file=sys.stderr)
        return 2
    if domain:
        cmds = REG.by_domain(domain, include_oneoff=want_all)
    else:
        cmds = [c for c in REG.COMMANDS if want_all or c["stability"] != "一次性"]
        cmds.sort(key=lambda c: (REG.DOMAINS.index(c["domain"]),
                                 REG.STABILITIES.index(c["stability"]), c["verb"]))
    st = REG.stats()
    # 🔴 自洽校验（DEF-20261026-22）：`help` 是「可发现性契约」—— 条数不自洽就说明有命令
    # 没被列出（2026-10-26 实测：`STABILITIES` 漏一档「实验」⇒ 本命令 rc=1 崩 3 天，
    # 而过滤分支静默少 3 条、头行 99+54+6=159 ≠ 162）。**不自洽一律 rc=1**，不再"尽量打印"。
    probs = REG.consistency()
    if as_json:
        print(json.dumps(dict(
            schema=SCHEMA, ok=not probs, command="adata help",
            data=dict(
                n=len(cmds), total=st["n"], domains=list(REG.DOMAINS),
                by_domain=st["by_domain"], by_stability=st["by_stability"],
                consistency=probs,
                commands=[dict(domain=c["domain"], verb=c["verb"], kind=c["kind"],
                               stability=c["stability"], writes=c["writes"],
                               machine=c["machine"], dry=c["dry"],
                               target=(c["entry"] if c["kind"] != "rust" else "md_tools " + c["verb"]),
                               doc=c["doc"]) for c in cmds],
            )), ensure_ascii=False))
        for p in probs:
            print(f"✗ 注册表不自洽：{p}", file=sys.stderr)
        return 1 if probs else 0

    print("用法：%PY% scripts\\v2\\adata.py <域> <动词> [参数…]   （参数原样透传；`adata help --json` 机器枚举）")
    doms = " · ".join(f"{d} {st['by_domain'][d]}" for d in REG.DOMAINS)
    tail = "，含一次性" if want_all else "，默认隐藏一次性；--all 看全部"
    # 分档汇总**从 STABILITIES 派生**（不再硬编码三档）：写死的话补档那天就会静默少报
    # （2026-10-26 事故就是这样：元组少一档 + 头行硬编码三档，两个错互相掩盖成 159）。
    by_st = " / ".join(f"{s} {st['by_stability'].get(s, 0)}" for s in REG.STABILITIES)
    print(f"域：{doms}｜共 {st['n']} 条（{by_st}{tail}）")
    print("列：稳定性 动词 标志(W=写数据 J=机器接口 D=支持 --dry-run) 说明")
    vw = min(26, max([_w(c["verb"]) for c in cmds] + [8]))
    cur = ""
    for c in cmds:
        if c["domain"] != cur:
            cur = c["domain"]
            print(f"\n[{cur}] {st['by_domain'][cur]} 条")
            print("  稳定性 动词" + " " * max(1, vw - 4) + "标志  说明")
        print(_row(c, vw))
    print("\n提示：`adata which <域> <动词>` 打印真实命令；`adata <域> <动词> --help` 看该命令用法。")
    for p in probs:                                  # DEF-20261026-22：人读路径同样 fail-closed
        print(f"✗ 注册表不自洽：{p}", file=sys.stderr)
    return 1 if probs else 0


def cmd_which(domain: str, verb: str) -> int:
    cmd = REG.lookup(domain, verb)
    if cmd is None:
        print(f"bad_args: 注册表里没有 {domain} {verb}（`adata help {domain}`）", file=sys.stderr)
        return 2
    print(" ".join(REG.target_argv(cmd, [])))
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        print(usage_text())
        return 0
    if argv[0] == "--list-domains":
        print("\n".join(REG.DOMAINS))
        return 0
    if argv[0] == "help":
        return cmd_help(argv[1:])
    if argv[0] == "which":
        if len(argv) < 3:
            print("bad_args: adata which 需要 <域> <动词>", file=sys.stderr)
            return 2
        return cmd_which(argv[1], argv[2])

    cmd, domain, rest, err = REG.resolve(argv)
    if cmd is None:
        print(f"bad_args: adata {err}", file=sys.stderr)
        return 2
    real = REG.target_argv(cmd, rest)
    try:
        return subprocess.call(real, cwd=str(ROOT))
    except FileNotFoundError:
        print(f"adata: 目标不可执行 {real[0]}（md_tools 需要先 build --release）", file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
