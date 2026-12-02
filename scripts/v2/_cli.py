# -*- coding: utf-8 -*-
r"""CLI 公共守卫（2026-09-30 CLI 审计 P0-2；2026-10-20 升级轮批 B：结构化帮助）。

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

**2026-10-20 起**还可以传结构化帮助（不传则输出与旧版**逐字节一致**，保护 golden 快照）：

    guard_argv(_KNOWN_FLAGS, __doc__, value_flags=_VALUE_FLAGS, command="日志",
               subcommands=(("list", "列出日志"), ("tail", "追最新")),
               examples=("日志.py list --json", "日志.py tail --limit 20"),
               flag_help={"--limit": "最多几条（默认 50）"})

新增脚本请照此接入；参数白名单写在该脚本的 `_KNOWN_FLAGS` 常量里（未知旗标一律拒绝）。

**2026-10-21 批 C：英文别名归一（一处实现，全脚本受益）**

`CLI词表.ALIASES` 登记了 23 条「中文旗标 → 英文别名」（如 `--日期` ⇒ `--date`）。
本模块在 `guard()` 里做**纯加法**归一：只有当**目标中文旗标属于该脚本自己的白名单**时才改写
（`--date` ⇒ `--日期`），因此

  · 只认 `--日期` 的老脚本：`--date` 现在也能用（Agent 不必记中文）；
  · 自带英文 `--verify` 的脚本：若它没有 `--验证`，归一不会触发 ⇒ 原语义零影响；
  · 帮助文本不变（推荐写法仍是中文旗标，别名可发现性由 `CLI清单.md` 与 CLI接口规范 §5 承担）。

`guard_argv()` 会把归一后的 argv **回写 `sys.argv`**，这样随后用 argparse / 手写解析读 `sys.argv`
的脚本也看到归一结果（`guard_argv` 是脚本入口，回写是它的职责）。
判据 = `质检\CLI体检.py` 的 **F15**（别名实跑必须被接受）与 `python _cli.py --self-test`。
"""
from __future__ import annotations

import sys

# 显示宽度：唯一实现 = `scripts/v2/宽度.py`（DEF-20261110-67）；同目录，直接 import
from 宽度 import disp_width as _disp_width                                      # noqa: E402

# 模块导入即做 stdout/stderr 编码兜底（2026-09-30 CLI 审计 P0-1）：
# Windows 下 stdout 为管道/文件时 Python 按 locale(cp936) 编码，本模块要把脚本 docstring
# 当用法打印，而 docstring 常含 ⚠️/✓ 等非 GBK 字符 → 不兜底就 UnicodeEncodeError。
# 接入守卫的脚本因此一并解决编码问题（不必各自复制兜底片段）。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                          # noqa: BLE001
        pass

#: 退出码语义（CLI接口规范 §2）—— render_help 打印的人读摘要
EXIT_CODES = "退出码：0 成功 / 1 业务失败（rejected·partial_fail·no_data·db_locked）/ 2 用法错误 / 3 内部错误"


def _w(s: str) -> int:
    """显示宽度（薄壳 → `宽度.disp_width`）：东亚宽字符算 2，不能用 len()。"""
    return _disp_width(str(s))


def _pad(s: str, width: int) -> str:
    return s + " " * max(0, width - _w(s))


def render_help(usage: str = "", command: str = "", flags=(), value_flags=(),
                subcommands=(), examples=(), flag_help: dict | None = None,
                exits: bool = False) -> str:
    """把「用法 + 旗标表 + 子命令 + 例子 + 退出码」渲染成人读帮助。

    · `usage` 原样保留在最前面（通常是脚本 docstring）——**不改一个字**；
    · `flags` / `value_flags` 与守卫的白名单**同源**（不要另写一份，否则就会漂）；
    · 中文按显示宽度对齐（`_w`），不用 `len()`。
    """
    out: list[str] = []
    head = (usage or "").strip()
    out.append(head if head else f"用法：{command or '本脚本'} [--help]")

    flags = list(flags)
    vf = set(value_flags)
    if flags:
        fh = flag_help or {}
        rows = [(f + (" VALUE" if f in vf else ""), "取值" if f in vf else "开关", fh.get(f, "")) for f in flags]
        fw = max(_w(r[0]) for r in rows)
        out += ["", "旗标："]
        for name, kind, desc in rows:
            out.append(f"  {_pad(name, fw)}  {kind}    {desc}".rstrip())

    if subcommands:
        rows = [(n, s) for n, s in subcommands]
        nw = max(_w(r[0]) for r in rows)
        out += ["", "子命令："]
        for name, summary in rows:
            out.append(f"  {_pad(name, nw)}  {summary}".rstrip())

    if examples:
        out += ["", "例子："]
        out += [f"  {e}" for e in examples]

    if exits:
        out += ["", EXIT_CODES]
    return "\n".join(out).rstrip()


#: 英文别名表缓存：{英文别名: 中文旗标}（由 `CLI词表.ALIASES` 翻转而来；读不到 = 空表）
_ALIAS_MAP: dict[str, str] | None = None


def alias_map() -> dict[str, str]:
    """读 `scripts/v2/CLI词表.py` 的 `ALIASES` 并翻转成 `{英文别名: 中文旗标}`。

    · **fail-open 到旧行为**：词表缺失/损坏 ⇒ 空表 ⇒ 不归一（老脚本照样能跑）；
    · 按文件路径加载（不 import）：`_cli` 被 65 个脚本以各种 `sys.path` 形态 import，
      靠 import 名解析会在某些入口下失败。
    """
    global _ALIAS_MAP
    if _ALIAS_MAP is None:
        _ALIAS_MAP = {}
        try:
            import importlib.util
            from pathlib import Path as _Path
            p = _Path(__file__).resolve().parent / "CLI词表.py"
            if p.is_file():
                spec = importlib.util.spec_from_file_location("_cli_vocab_alias", p)
                mod = importlib.util.module_from_spec(spec)          # type: ignore[arg-type]
                spec.loader.exec_module(mod)                         # type: ignore[union-attr]
                _ALIAS_MAP = {str(en): str(cjk)
                              for cjk, en in (getattr(mod, "ALIASES", {}) or {}).items()}
        except Exception:                                            # noqa: BLE001 -- 词表坏了不连坐
            _ALIAS_MAP = {}
    return _ALIAS_MAP


def normalize_flags(argv, known=()) -> list[str]:
    """把英文别名改写成中文旗标（**只映射目标中文在 `known` 里的那些**）。

    纯函数、不改入参；映射不到就原样返回 ⇒ 调用方的白名单校验仍然是唯一守门人。
    """
    out = list(argv)
    amap = alias_map()
    if not amap:
        return out
    ks = set(known)
    for i, a in enumerate(out):
        tgt = amap.get(a)
        if tgt and tgt in ks:
            out[i] = tgt
    return out


def guard(argv, known=(), usage="", value_flags=(), command="", allow_positional=True,
          subcommands=(), examples=(), flag_help=None, show_exits=False, multi_flags=()):
    """校验命令行参数。命中即 SystemExit(0/2)，否则原样返回 argv。

    `subcommands` / `examples` / `flag_help` 是**可选**的结构化帮助（2026-10-20 批 B）：
    不传 ⇒ 输出与旧版逐字节一致（历史 golden 快照/文档不受影响）。
    """
    argv = list(normalize_flags(list(argv), known))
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
            structured = bool(subcommands or examples or flag_help)
            if structured:
                print(render_help(usage, command, known, value_flags, subcommands,
                                  examples, flag_help, show_exits))
            else:
                text = (usage or "").strip()
                print(text if text else f"用法：{command or '本脚本'} [--help]")
                # 🔴 2026-10-20 批 B：**自动补旗标表**（只补 docstring 没提到的那些）。
                #    为什么自动：白名单 `known` 与校验用的是同一份数据（单一真相），
                #    手写旗标表必然漂（本仓实测 35/129 帮助与参数面对不上）。docstring 已提到的
                #    不重复打印 ⇒ 老脚本输出基本不变，只是**漏写的**被补齐。
                _auto = [f for f in sorted(known) if f not in text]
                if _auto:
                    print("")
                    print("旗标（自动补齐：docstring 未提及）")
                    _vf = set(value_flags)
                    for f in _auto:
                        print(f"  {f}{' VALUE' if f in _vf else ''}    {'取值' if f in _vf else '开关'}")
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
                # 🔴 2026-12-01（DEF-20261201-06）：**多值旗标**（multi_flags）——
                #    历史行为是"每个取值旗标只吃一个值"，于是 --accept A B 里的 B 掉进位置参数
                #    被 allow_positional=False 拒（实测：缺陷单签字通道因此"多张同时待签"时死锁）。
                #    multi_flags 里的旗标会**连续吃**值，直到遇到下一个 - 开头的 token 或用完。
                #    缺省空 ⇒ 与本参数引入前逐字相同（不影响任何既有 CLI）。
                i += 2
                if a in multi_flags:
                    while i < len(argv) and not argv[i].startswith("-"):
                        i += 1
                continue
            i += 1
            continue
        if not allow_positional:
            print(f"bad_args: {command} 多余的位置参数 {a!r}（--help 看用法）", file=sys.stderr)
            _done(2)
            raise SystemExit(2)
        i += 1
    return argv


def guard_argv(known=(), usage="", value_flags=(), command="", allow_positional=True,
               subcommands=(), examples=(), flag_help=None, show_exits=False,
               multi_flags=()):
    """同 guard，但直接取 `sys.argv[1:]`；**归一后的 argv 回写 `sys.argv`**。

    回写的原因：一批脚本（`研报日更` / `门禁` 等）在 `guard_argv` 之后用 `argparse.parse_args()`
    读进程 argv，不回写的话英文别名只在守卫里被认、到不了解析器。
    """
    raw = list(sys.argv[1:])
    argv = guard(raw, known, usage, value_flags, command, allow_positional,
                 subcommands, examples, flag_help, show_exits, multi_flags=multi_flags)
    if argv != raw:
        sys.argv[1:] = argv
    return argv

def emit_subcommands_json(command: str, subcommands) -> None:
    """子命令式 CLI 的 `help --json`：envelope 里给 `data.commands=[{name,summary}]`。

    与 `md_tools help --json` **同构**（契约冻结清单 §1.A）—— 机器侧用同一段代码就能枚举
    Python 与 Rust 两侧的子命令。
    """
    import json as _json
    rows = [dict(name=str(n), summary=str(s)) for n, s in subcommands]
    print(_json.dumps({"schema": 1, "ok": True, "command": command + " help",
                       "data": {"commands": rows, "n": len(rows)}}, ensure_ascii=False))


def emit_envelope(command: str, ok: bool, data=None, code: str = "", msg: str = "",
                  indent: int | None = None, extra: "dict | None" = None,
                  ensure_ascii: bool = False) -> None:
    r"""**Python 侧 JSON envelope 的唯一共享实现**（`契约冻结清单` §1 的 `schema=1` 形态）。

    格式（**逐字节冻结**，与 `落地\加密事实层.py` / `加密日更.py` 历史上的私有副本一致）::

        {"schema": 1, "ok": <bool>, "command": "<CMD>"[, "data": …][, "error": {"code","message"}][, "code": …][, "msg": …]}

    失败形态（`ok=false` 且给了 code/msg）= **嵌套 `error{code,message}`**（`契约冻结清单` §1.A，
    2026-11-30 DEF-20261110-80 补齐）+ 扁平 `code`/`msg` 兼容至 2027-02-28。

    （`extra=` 把键原样并进顶层、排在 data/code/msg 之后；不传 ⇒ 输出逐字节不变 —— 2026-11-13）

    `ensure_ascii`（2026-11-20 加，**缺省 False = 原有行为**）：给"历史形态是 `\\uXXXX` 转义"的
    调用方用（`落地\加密归档源.py` 的 stdout 一直是 `ensure_ascii=True`、有下游按行 grep）；
    它只是把同一份 doc 的序列化开关透出来，**不新增实现** —— D3「JSON envelope」仍只有这一份。

    为什么放到这里（2026-10-29，会话接手轮）：门禁「跨域写登记」D3 把「JSON envelope」
    列为**只许一份实现**的职责；`加密事实层.py` 是基线外的新副本 ⇒ 判红。而不是两条都不好的修法：
    · 直接 import `加密日更.emit_json` —— 那份的 `command` 写死成它自己的 `CMD`，
      借过来会把 envelope 的 `command` 字段**改成错的**（契约破坏），且把 3.4k 行取数模块拉进 n0；
    · 在 `加密事实层` 里换个名字重写一遍 —— 那是**绕开判据**，不是去重。
    ⇒ 正解 = 把实现放到**共享层** `_cli.py`（它已在门禁 D1 的 SHARED 名单里），
      调用方传自己的 `command`。棘轮基线随之把持有者从「落地/加密事实层.py」换成「_cli.py」，
      **总份数不变（只换持有者，不新增副本）**。
    """
    import json as _json
    doc = {"schema": 1, "ok": bool(ok), "command": command}
    if data is not None:
        doc["data"] = data
    if code or msg:
        # 失败形态按 `契约冻结清单` §1.A：`error{code,message}`（2026-11-30，DEF-20261110-80）——
        # 共享实现此前只给扁平 code/msg，与清单相反；现补嵌套形态。
        # 扁平 `code`/`msg` **保留作兼容至 2027-02-28**（下游有按 code 等值匹配的消费方），
        # 到期后只留嵌套（改期须走契约冻结清单「只许加不许改」流程）。
        doc["error"] = {"code": code, "message": msg}
    if code:
        doc["code"] = code
    if msg:
        doc["msg"] = msg
    if extra:
        # 顶层附加字段（2026-11-13 加，为收敛 `内存守卫.py` 的 3 处私有副本）：
        # 那几处把读数平铺在 envelope 顶层（`root`/`n_files`/`h12_oversize`…），
        # 直接搬进 `data` 会**改契约形态** ⇒ 用这个口子原样保留键名与顺序（不传 = 逐字节不变）。
        doc.update(extra)
    print(_json.dumps(doc, ensure_ascii=ensure_ascii, default=str, indent=indent), flush=True)


# ────────────────────────────────────────────────── 自检（`python _cli.py --self-test`）
def _self_test() -> int:
    """别名归一的判据自证：7 例，覆盖"该映射 / 不该映射 / 归一再校验"三面。"""
    saved = sys.modules.pop("日志", None)          # 别让 guard 的收尾钩子在自检里写日志
    cases: list[tuple[str, bool]] = []

    def chk(name: str, cond: bool) -> None:
        cases.append((name, bool(cond)))

    known = ("--json", "--日期", "--验证", "--limit")
    chk("归一：目标在 known ⇒ 改写",
        normalize_flags(["--date", "2026-10-20", "--verify"], known)
        == ["--日期", "2026-10-20", "--验证"])
    chk("fail-open：目标不在 known ⇒ 原样",
        normalize_flags(["--date"], ("--json",)) == ["--date"])
    chk("不误伤：自带英文旗标（非别名目标）⇒ 原样",
        normalize_flags(["--verify"], ("--verify",)) == ["--verify"])
    chk("纯函数：不改入参",
        (lambda a: (normalize_flags(a, known), a)[1])(["--date"]) == ["--date"])
    chk("空表/空 argv 不炸", normalize_flags([], known) == [])

    # 归一再校验：`--date`（取值）缺值 ⇒ 仍由 guard 判 rc=2
    try:
        guard(["--date", "--json"], known, value_flags=("--日期",), command="t")
        chk("归一后缺值仍被拒（SystemExit 2）", False)
    except SystemExit as e:
        chk("归一后缺值仍被拒（SystemExit 2）", e.code == 2)
    # 归一后未知旗标仍被拒
    try:
        guard(["--date", "x", "--zzz"], known, value_flags=("--日期",), command="t")
        chk("归一后未知旗标仍被拒（SystemExit 2）", False)
    except SystemExit as e:
        chk("归一后未知旗标仍被拒（SystemExit 2）", e.code == 2)
    # guard_argv 回写 sys.argv（argparse 才看得到）
    argv_saved = sys.argv[1:]
    sys.argv[1:] = ["--date", "x"]
    try:
        got = guard_argv(known, command="t", value_flags=("--日期",))
        chk("guard_argv 回写 sys.argv", got == ["--日期", "x"] and sys.argv[1:] == ["--日期", "x"])
    finally:
        sys.argv[1:] = argv_saved

    # ⑧ 失败 envelope 形态（2026-11-30，DEF-20261110-80）：必须带 `error{code,message}`
    #    （`契约冻结清单` §1.A），同时保留扁平 `code`/`msg` 作兼容；成功 envelope 不带 error。
    import contextlib as _ctx
    import io as _io
    import json as _json
    _buf = _io.StringIO()
    with _ctx.redirect_stdout(_buf):
        emit_envelope("selftest", False, code="bad", msg="boom")
    _doc = _json.loads(_buf.getvalue())
    chk("失败 envelope 带 error{code,message}（并保留 code/msg 兼容）",
        (_doc.get("error") or {}).get("code") == "bad"
        and (_doc.get("error") or {}).get("message") == "boom"
        and _doc.get("code") == "bad" and _doc.get("msg") == "boom")
    _buf2 = _io.StringIO()
    with _ctx.redirect_stdout(_buf2):
        emit_envelope("selftest", True, data={"x": 1})
    chk("成功 envelope 不带 error", "error" not in _json.loads(_buf2.getvalue()))

    bad = [n for n, ok in cases if not ok]
    for n, ok in cases:
        print(f"  {'PASS' if ok else 'FAIL'} {n}")
    print(f"_cli self-test：{len(cases) - len(bad)}/{len(cases)} 例通过")
    if saved is not None:
        sys.modules["日志"] = saved
    return 0 if not bad else 1


if __name__ == "__main__":
    if "--self-test" in sys.argv[1:]:
        raise SystemExit(_self_test())
    print(render_help(__doc__, "_cli", flags=("--self-test",)))
    raise SystemExit(0)

