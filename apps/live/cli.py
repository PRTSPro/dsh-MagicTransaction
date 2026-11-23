# -*- coding: utf-8 -*-
r"""cli.py —— 实盘信号台命令面（唯一入口：`python -m live <命令>`，须在 E:\A-data\apps 下跑）。

契约（.agents/docs/CLI接口规范.md）：`--json` 输出 envelope schema=1 于 stdout 末行；
退出码 0 成功 / 1 业务失败（守门不过、台账缺、无候选等）/ 2 用法错误 / 3 内部错误。
人读视图与 --json 共用同一份 data（界面层零业务逻辑）。

命令（**本段不手抄命令表** —— `--help` 的命令表由 `_help_text()` 从 `_USAGE` 机械渲染，
下面的散文只讲契约）。历史教训（DEF-20261110-17，2026-11-11）：原先这里手抄了 10 条命令，
而 `COMMANDS` 有 21 条 ⇒ `--help` 只列一半，且每个子命令帮助末行又写「全部命令：
python -m live --help」指回这份残缺清单（"第二真相"）。现在物理上不可能再漂移。
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import sys
import time
from pathlib import Path

from . import advice, config, feeds, market, news, report as report_mod, review, signals as sig_mod, store

COMMANDS = ("init", "strategies", "buy", "sell", "cash", "positions", "run", "daily", "freeze", "sheet", "reconcile", "undo", "report", "snapshot", "watch",
            "market", "news", "eval", "signals", "logs", "doctor")
_VALUE_FLAGS = ("--strategy", "--file", "--capital", "--name", "--code", "--date", "--price",
                "--qty", "--fee", "--note", "--amount", "--kind", "--window", "--limit",
                "--pool", "--account", "--days", "--scope", "--snapshot", "--preview", "--side", "--reason")
_BOOL_FLAGS = ("--json", "--force", "--no-report", "--all", "--backfill", "--realtime", "--frozen",
               "--run", "--yes", "--list", "--unpin")

#: 子命令用法（`python -m live <命令> -h`）—— 与 `md_tools` 同口径：**退出 0**、纯文本。
#: 每条 = (一句话说明, 常用式)。⚠️ 这里出现的旗标必须 ∈ `_VALUE_FLAGS ∪ _BOOL_FLAGS`
#: （回归 `t_usage_flags` 钉住）—— 不许写本 CLI 不接受的旗标。
_USAGE = {
    "init": ("注册策略 + 建账户（账户 = 账本，策略 = 代码）",
             "--strategy <策略文件|注册名> [--account <账本>] [--capital N] [--name S]"),
    "strategies": ("列出注册表（注册名 → 策略文件）", ""),
    "buy": ("回填一笔买入成交（台账事实；重复录入当场拒，--force 才记两次）",
            "--strategy F --code C --date D --price P --qty N [--fee X] [--note T] [--account B] [--force]"),
    "sell": ("回填一笔卖出成交（超卖当场拒）",
             "--strategy F --code C --date D --price P --qty N [--fee X] [--note T] [--account B] [--force]"),
    "cash": ("出入金", "--strategy F --date D --amount X [--kind deposit|withdraw] [--note T] [--account B]"),
    "positions": ("当前持仓与现金（由成交聚合）", "--strategy F [--account B]"),
    "run": ("盘后闭环：守门 → 信号 → 退出建议 → 台账 → 报告",
            "--strategy F [--account B] [--date D] [--pool pool:名] [--force] [--realtime [--snapshot F] "
            "[--scope held|pool|all] [--limit N]] [--frozen] [--no-report]  ｜  --all"),
    "daily": ("日更后自动化入口：日更没完成就停手（--force 强跑）", "[--date D] [--force]"),
    "freeze": ("策略钉版（把当前策略文件冻结进账本，run --frozen 跑副本）；--unpin 解除副本污染",
               "--strategy F [--account B]  ｜  --unpin --account B"),
    "sheet": ("跨账本合并成一张动作清单（日更后 / 盘中预演）", "[--date D] [--run] [--realtime]"),
    "reconcile": ("预演 vs 正式对拍：动作集合不一致 ⇒ rc=1", "--strategy F [--date D] [--account B] [--preview F]"),
    "undo": ("撤销一笔成交（缺省 dry-run；--yes 才真删，留痕在 corrections）",
             "--strategy F --code C --date D [--account B] [--side buy|sell] [--price P] [--qty N] "
             "[--reason T] [--list] [--yes]"),
    "report": ("重看某日操作单", "--strategy F [--date D] [--account B]"),
    "snapshot": ("盘中快照（批量快照通道 → 落盘 + 台账）", "--strategy F [--scope held|pool|all] [--limit N] [--date D]"),
    "watch": ("盘中监测：持仓浮动盈亏 + 止损参考线预警", "--strategy F [--scope held|pool|all] [--limit N] [--date D]"),
    "market": ("市场状态一站式（水位/宽度/判读/指数/行业/量能/两融）", "[--date D]"),
    "news": ("消息面（快讯三源 → 按持仓两级关联）", "[--days N]"),
    "eval": ("T+1 复盘（灯色；样本不足判灰）", "--strategy F [--window N] [--backfill --days N]"),
    "logs": ("运行台账", "[--strategy F] [--days N] [--limit N]"),
    "signals": ("**信号清单 + 时效判定**（问『有没有信号』先跑它）",
                "[--strategy F] [--days N] [--all]"),
    "doctor": ("实盘自检（水位/除权/池覆盖/策略可加载/台账一致）", "--strategy F [--account B]"),
}


def _help_text() -> str:
    r"""`python -m live --help` 的**唯一渲染点**：散文段 + 从 `_USAGE` 机械生成的命令表。

    🔴 为什么不再手抄（DEF-20261110-17，2026-11-11）：`COMMANDS` 是命令面的唯一真相
    （21 条），而模块 docstring 里手抄过一份 10 条的清单 ⇒ `--help` 只列一半，且每个
    子命令帮助末行都写「全部命令：python -m live --help」指回那份残缺清单。
    命令表由 `_USAGE` 渲染后，"帮助里少一条"与"命令表少一条"**物理上不可能分叉**。

    自证（**缺一条就抛**，不静默少列）：`_USAGE` 的键集必须 ⊇ `COMMANDS`。
    """
    _miss = [c for c in COMMANDS if c not in _USAGE]
    if _miss:
        raise RuntimeError(f"live `_USAGE` 缺命令 {_miss}（`--help` 的单一真相是 `_USAGE`）")
    _extra = [c for c in _USAGE if c not in COMMANDS]
    if _extra:
        raise RuntimeError(f"live `_USAGE` 有未登记进 `COMMANDS` 的命令 {_extra}")
    head = (__doc__ or "").strip()
    rows = [f"  {c:<10s} {_USAGE[c][0]}" for c in COMMANDS]
    return "\n".join([head, "", f"命令（{len(COMMANDS)} 条）：", *rows, ""])


def _usage_text(cmd: str) -> str:
    head, flags = _USAGE.get(cmd, ("见命令表", ""))
    return "\n".join([
        f"用法：python -m live {cmd} {flags}".rstrip(),
        f"      {head}",
        "",
        f"通用旗标：--json（机器接口，末行 envelope schema={config.SCHEMA}）",
        "退出码：0 成功 / 1 业务失败（守门不过·台账不可解释·标的集空）/ 2 用法错误 / 3 内部错误",
        "全部命令：python -m live --help",
    ])


class BadArgs(Exception):
    pass


# ---------------------------------------------------------------- 参数解析

def parse(argv: list[str]) -> tuple[str, dict, set]:
    if not argv or argv[0] in ("-h", "--help"):
        print(_help_text())
        raise SystemExit(0)
    cmd = argv[0]
    if cmd not in COMMANDS:
        raise BadArgs(f"未知命令 {cmd!r}（可用：{' / '.join(COMMANDS)}）")
    opts: dict = {}
    given: set = set()
    i = 1
    while i < len(argv):
        a = argv[i]
        if a in ("-h", "--help"):
            # 🔴 2026-10-13 修（生产模式会话缺陷单 ③）：此前 `run --help`/`-h` 都报
            # "未知参数（-h 看用法）" —— **提示让人用 -h，而 -h 不被接受**（自相矛盾）。
            # 现与 md_tools 同口径：子命令级 -h/--help 打印用法并 **rc=0**。
            print(_usage_text(cmd))
            raise SystemExit(0)
        if a in _BOOL_FLAGS:
            opts[a] = True
            given.add(a)
            i += 1
        elif a in _VALUE_FLAGS:
            if i + 1 >= len(argv) or argv[i + 1].startswith("--"):
                raise BadArgs(f"{a} 缺少值")
            opts[a] = argv[i + 1]
            given.add(a)
            i += 2
        else:
            raise BadArgs(f"未知参数 {a}（-h 看用法）")
    return cmd, opts, given


def _emit(cmd: str, data: dict, as_json: bool, human: str = "") -> None:
    if as_json:
        print(json.dumps({"schema": config.SCHEMA, "ok": True, "command": f"live {cmd}",
                          "data": data}, ensure_ascii=False))
    else:
        print(human or json.dumps(data, ensure_ascii=False, indent=2))


def _fail(cmd: str, code: str, msg: str, as_json: bool, rc: int) -> int:
    if as_json:
        print(json.dumps({"schema": config.SCHEMA, "ok": False, "command": f"live {cmd}",
                          "error": {"code": code, "message": msg}}, ensure_ascii=False))
    else:
        print(f"[{code}] {msg}", file=sys.stderr)
    return rc


def _strategy_exe() -> str:
    r"""`strategy.exe` 的绝对路径（池命令唯一入口，DEF-20261110-16）。

    池子 CLI 只有 Rust 侧 `<strategy.exe> pool <子命令>`（12 条）；`python -m strategy pool …`
    **不存在**（实测 rc=2「未知命令 pool」）。产物默认位置与 `apps\strategy\pipeline.py` 的
    `STRATEGY_EXE` 同源（同名环境变量可覆盖）—— 但 `apps\live` 不 import 策略层包
    （跨应用依赖会拖入 pandas/duckdb 整链），所以这里只复刻**同一个缺省路径**。

    🔴 2026-11-11（合并收口，门禁「跨盘一致性」D1）：原先这里写死 `E:\A-data\...` 字面量 ⇒
    新文件带盘符字面量判红。改成从 `__file__` 上溯仓根（`apps/live/cli.py` → parents[2]），
    不再有任何盘符字面量；环境变量仍优先。
    """
    return os.environ.get(
        "STRATEGY_EXE",
        str(Path(__file__).resolve().parents[2]
            / "scripts" / "md_tools" / "target" / "release" / "strategy.exe"))


def _resolve_strategy_opt(opts: dict, cmd: str) -> tuple[str, str]:
    """返回 (策略名, 策略文件路径)。--strategy 接受文件路径或注册名；--file 为别名。

    🔴 2026-10-13 修（生产模式会话缺陷单 ②）：**按名字解析时，策略自身 `CONFIG.name` 必须等于该名字**。
    反例（修前实测）：注册表里 `b2_csi800` 是**账户别名**（指向 b2_lowvol 的冻结副本）⇒
    `--strategy b2_csi800` 不报错，实际跑成 **b2_lowvol** 账本（报告也写进 b2_lowvol 目录）
    ⇒ 决策依据错账本 = 静默降级。本应用「账户 = 账本、策略 = 代码」（live-cli 铁律 6），
    名字点的是 A 而跑的是 B 必须 **fail-closed**，并给出可复制的正确命令。
    给了 `--account` 时放行（账本由它显式决定），但在 stderr 留一行提示 —— 不静默。
    """
    spec = opts.get("--strategy") or opts.get("--file")
    if not spec:
        raise BadArgs(f"{cmd} 缺少 --strategy <策略文件|注册名>")
    path = config.resolve_strategy(spec)
    from strategy.loader import load
    strat = load(path)
    if not Path(spec).exists() and strat.name != spec:
        if not opts.get("--account"):
            raise BadArgs(
                f"--strategy {spec} 解析到的是**策略 {strat.name}**（{path}）—— 名字不一致，拒绝执行。"
                f"`{spec}` 是**账户（账本）名**，不是策略名（本应用：账户 = 账本、策略 = 代码）。"
                f"正确用法：--strategy {path} --account {spec}")
        print(f"[warn] --strategy {spec} 是账户名；策略代码实际取 {strat.name}（{path}）；"
              f"账本由 --account {opts['--account']} 决定", file=sys.stderr)
    return strat.name, path


def _book(opts: dict, strategy_name: str) -> str:
    """台账账户键：**账户 = 账本，策略 = 代码** —— 同一策略文件可用不同池跑不同账本。"""
    return str(opts.get("--account") or strategy_name)


def _same_path(a: str | None, b: str | None) -> bool:
    """两个路径是否指向同一文件（归一后比较；空值一律 False）。"""
    if not a or not b:
        return False
    try:
        return Path(a).resolve() == Path(b).resolve()
    except OSError:
        return False


def _file_sha(path: str | None) -> str | None:
    """文件指纹 —— **与 `strategy.loader.load` 同口径**（文本模式读取后对 UTF-8 字节求 sha256）。

    ⚠️ 不要用 `open(p,'rb')` 直接哈希：loader 走文本模式 ⇒ CRLF 会被归一成 LF，字节哈希与
    `strat.sha256` / manifest.sha256 会**系统性对不上**（假红）。
    """
    if not path:
        return None
    try:
        with open(path, encoding="utf-8") as f:
            return hashlib.sha256(f.read().encode("utf-8")).hexdigest()
    except OSError:
        return None


def manifest_of_path(path: str | None) -> dict | None:
    """若 `path` 是某账本的**钉版副本**（`data/frozen/<账本>/manifest.json` 的 copy），返回该 manifest。

    🔴 C2（2026-10-21 实盘审查）：**副本路径不是策略身份** —— 只要加载的是副本，就必须能追回
    manifest（源文件 + 钉版 sha），否则"这次跑的是哪份代码"不可解释。现网正是这个形态：
    `registry.json` 里 `b2_lowvol` / `b2_csi800` 都指向 `data\frozen\b2_lowvol\a63315c5_*.py`
    （10-01 版），而源文件 10-11 已修过成分过滤。
    """
    if not path:
        return None
    base = config.DATA_DIR / "frozen"
    if not base.exists():
        return None
    try:
        p = Path(path).resolve()
    except OSError:
        return None
    # ① **目录身份**：`data/frozen/<账本>/` 下的任何文件都属于该账本的钉版执行体。
    #    为什么不能只比 manifest.copy：重新钉版后旧副本仍在原目录，只按 copy 精确匹配会漏掉它，
    #    漏掉 = 把旧副本当普通策略文件 ⇒ 又写回台账/registry（C2 的污染链换个形态复发）。
    man_p = p.parent / "manifest.json"
    try:
        if man_p.parent.parent == base.resolve() and man_p.exists():
            return json.loads(man_p.read_text(encoding="utf-8"))
    except OSError:
        pass
    # ② 兜底：manifest.copy 精确匹配（副本被挪到别处的情形）
    for f in sorted(base.glob("*/manifest.json")):
        try:
            man = json.loads(f.read_text(encoding="utf-8"))
        except Exception:                                  # noqa: BLE001 —— 坏 manifest 不阻断
            continue
        if _same_path(man.get("copy"), path):
            return man
    return None


def _provenance(path: str, man: dict | None) -> str | None:
    """台账该写的「策略源」（C2）：**副本路径一律不写**（返回 None ⇒ store 不动该列）。

    为什么不回写成 `manifest.source`：`accounts.strategy_file` 是**老板的台账事实**，自动改它
    = 替老板改台账（红线）。副本身份由报告 + `pinned_sha`/`source_sha` 说清即可；
    要让台账记源，正常路径是 `live init` / 不带 `--frozen` 跑一次（那时执行体就是源）。
    """
    return None if man is not None else path


def _resolve_book_path(p: str | None) -> str | None:
    """台账/注册表里的 `strategy_file` → **绝对路径**（C3）。

    现网 `accounts.fut_trend_ma.strategy_file = 'strategy\\examples\\fut\\fut_trend_ma.py'`
    （相对路径）⇒ `run --all` 的成败**取决于 cwd**（从库根跑当场找不到文件、整轮中断）。
    解析顺序：绝对路径原样 → `config.ROOT`（库根，AGENTS 口径）→ `config.APPS`
    （历史跑法多在 `apps` 下 `python -m live`）→ 相对 cwd（旧行为兜底）。
    """
    if not p:
        return None
    # 🔴 2026-10-23 容器化：绝对路径也可能"来自另一台机器"（Windows 台账 / Linux 容器）
    # ⇒ 先试原样，再按仓根锚点重定位（台账**不改编写**，只在解析侧容错）。
    hit = config.relocate(p)
    if hit is not None:
        return str(hit)
    q = Path(str(p))
    if q.is_absolute():
        return str(q)
    for base in (config.ROOT, config.APPS):
        cand = base / q
        if cand.exists():
            return str(cand)
    if q.exists():                                  # 相对当前 cwd（最后才试，保旧行为）
        return str(q.resolve())
    return str(config.ROOT / q)                      # 都不在：给稳定的绝对路径，让报错可读


def _register(name: str, path: str) -> bool:
    """注册名 → 策略文件（**副本路径不写**）。返回是否真的写了。

    🔴 C2（2026-10-21 实盘审查）：修前无条件回写 —— `run --frozen` 会把**冻结副本**写成注册项，
    之后**不带** `--frozen` 的裸名 run 也解析到副本（现网已这样污染：跑的是 10-01 版，
    早于 10-11 的成分过滤修复，而报告印"未钉版"）。现口径：副本路径**永不进注册表**。
    """
    man = manifest_of_path(path)
    if man is not None:
        print(f"[warn] 加载的是**钉版副本**（{path}；源 {man.get('source')}）—— "
              f"按 C2 口径**不写注册表**（副本不是策略身份）", file=sys.stderr)
        return False
    reg = config.load_registry()
    if reg.get(name) != path:
        reg[name] = path
        config.save_registry(reg)
        return True
    return False


# ---------------------------------------------------------------- 单飞互斥（重活）

def _lock(name: str, stale_min: int = 30):
    config.ensure_dirs()
    p = config.DATA_DIR / f".lock_{name}"
    if p.exists():
        age = time.time() - p.stat().st_mtime
        if age < stale_min * 60:
            raise BadArgs(f"已有同命令在跑（{p}，{int(age)}s 前创建）；等它结束或删锁")
        print(f"[warn] 陈旧锁（{int(age/60)} 分钟）→ 覆盖 {p}", file=sys.stderr)
    fd = os.open(str(p), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    os.write(fd, f"{os.getpid()} {_dt.datetime.now().isoformat()}".encode())
    os.close(fd)
    return p


def _unlock(p: Path) -> None:
    try:
        p.unlink()
    except OSError:
        pass


# ---------------------------------------------------------------- 命令实现

def cmd_init(opts: dict, as_json: bool) -> int:
    name, path = _resolve_strategy_opt(opts, "init")
    from strategy.loader import load
    strat = load(path)
    cap = float(opts.get("--capital", config.DEFAULT_CAPITAL))
    book = _book(opts, name)
    acct = store.ensure_account(book, cap, name=opts.get("--name", book),
                                strategy_file=path, universe=strat.config.get("universe"),
                                params=strat.params)
    _register(name, path)
    data = {"strategy": name, "book": book, "strategy_file": path, "account": acct,
            "data_dir": str(config.DATA_DIR), "db": str(config.DB_PATH)}
    _emit("init", data, as_json,
          f"已初始化：策略 {name}（{path}）\n账户：{acct['name']} 初始资金 {acct['initial_capital']:,.2f}\n"
          f"台账：{config.DB_PATH}\n下一步：回填成交 → python -m live buy --strategy {name} ...；"
          f"盘后出单 → python -m live run --strategy {name}")
    return 0


def cmd_strategies(opts: dict, as_json: bool) -> int:
    """**在跑的账本**（台账 `accounts` 表 = "正在运行"的权威口径）+ 策略注册表（registry）。

    🔴 2026-10-13 修（老板实测混淆）：原实现只列 registry ⇒ 问"我目前正在运行的策略有几个"时
    会把**注册表的键**当成在跑清单（其中 `b2_csi800` 是**账户别名**、指向 b2_lowvol 的冻结副本；
    键数恰好=账本数时看不出问题）。现在两节分开，且注册表逐条标"策略名 / 账户别名"。
    """
    books = store.list_accounts()
    rows_b = []
    for a in books:
        b = str(a["strategy"])
        try:
            n_pos = len(store.positions(b))
        except Exception:                                  # noqa: BLE001 —— 台账异常不阻断清单
            n_pos = "?"
        try:
            cash = store.cash_series(b)
            cash_now = list(cash.values())[-1] if cash else float(a.get("initial_capital") or 0)
        except Exception:                                  # noqa: BLE001
            cash_now = float(a.get("initial_capital") or 0)
        rows_b.append([b, Path(str(a.get("strategy_file") or "—")).name,
                       "、".join(a.get("universe") or []) or "—",
                       f"{float(a.get('initial_capital') or 0):,.0f}", str(n_pos),
                       f"{float(cash_now):,.0f}"])
    reg = config.load_registry()
    rows_r = []
    for n, p in sorted(reg.items()):
        # 2026-10-23：跨机/跨容器时台账里的绝对路径可能不属本机 ⇒ 先尝试按仓根重定位
        loc = config.relocate(p)
        exists = loc is not None
        if exists:
            try:
                from strategy.loader import load
                nm = load(str(loc)).name
                kind = "策略名" if nm == n else f"**账户别名**（策略实为 {nm}）"
            except Exception as e:                          # noqa: BLE001
                kind = f"**加载失败**：{type(e).__name__}"
        rows_r.append([n, p, kind, "存在" if exists else "**缺失**"])
    human = "\n".join([
        f"=== 在跑的账本（台账 accounts =『正在运行』的权威口径）：{len(rows_b)} 个 ===",
        report_mod.table(["账本", "策略文件", "池", "初始资金", "持仓", "现金"], rows_b) if rows_b
        else "（无 —— 先 `live init --strategy <策略文件> --account <账本>`）",
        "",
        "=== 策略注册表（registry：名字 → 文件；**不等于在跑清单**）===",
        report_mod.table(["注册名", "文件", "性质", "状态"], rows_r) if rows_r else "（空）",
    ])
    _emit("strategies", {"accounts": books, "registry": reg,
                         "returns_not_orders": "账本数 = 在跑口径；registry 键数 ≠ 在跑策略数"},
          as_json, human)
    return 0


def cmd_fill(opts: dict, side: str, as_json: bool) -> int:
    name, _ = _resolve_strategy_opt(opts, side)
    book = _book(opts, name)
    for k in ("--code", "--date", "--price", "--qty"):
        if k not in opts:
            raise BadArgs(f"{side} 缺少 {k}")
    try:
        rec = store.add_fill(book, opts["--code"], side, opts["--date"], float(opts["--price"]),
                             int(opts["--qty"]), float(opts.get("--fee", 0.0)),
                             opts.get("--note", ""), force=bool(opts.get("--force")))
    except ValueError as e:
        return _fail(side, "rejected", str(e), as_json, 1)
    pos = store.positions(book)
    data = {"fill": rec, "book": book, "positions": pos}
    human = (f"已记{ '买入' if side == 'buy' else '卖出' }：{rec['ts_code']} {rec['date']} "
             f"{rec['price']} × {rec['qty']}\n当前持仓：" +
             (report_mod.table(["代码", "股数", "成本价(摊薄)", "最近买入日"],
                               [[p["ts_code"], p["qty"], p["avg_cost"], p["entry_date"]] for p in pos])
              if pos else "（空仓）"))
    _emit(side, data, as_json, human)
    return 0


def cmd_cash(opts: dict, as_json: bool) -> int:
    name, _ = _resolve_strategy_opt(opts, "cash")
    book = _book(opts, name)
    for k in ("--date", "--amount"):
        if k not in opts:
            raise BadArgs(f"cash 缺少 {k}")
    rec = store.add_cash_move(book, opts["--date"], float(opts["--amount"]),
                              opts.get("--kind", "deposit"), opts.get("--note", ""))
    _emit("cash", {"cash_move": rec}, as_json,
          f"已记出入金：{rec['date']} {rec['amount']:+,.2f}（{rec['kind']}）")
    return 0


def cmd_positions(opts: dict, as_json: bool) -> int:
    name, _ = _resolve_strategy_opt(opts, "positions")
    book = _book(opts, name)
    pos = store.positions(book)
    acct = store.get_account(book)
    cash = store.cash_series(book)
    last_cash = list(cash.values())[-1] if cash else (acct or {}).get("initial_capital")
    human = report_mod.table(["代码", "股数", "成本价(摊薄)", "最近买入日", "已实现(参考)"],
                             [[p["ts_code"], p["qty"], p["avg_cost"], p["entry_date"],
                               f"{p['realized']:+,.2f}"] for p in pos]) if pos else "（空仓）"
    _emit("positions", {"strategy": name, "book": book, "positions": pos, "cash": last_cash},
          as_json, f"账户 {book}：持仓 {len(pos)} 只，现金 {last_cash:,.2f}\n{human}")
    return 0


def allocate_shares(cands: list[dict], cash: float, pct: float, *,
                    max_positions: int = 0, held: int = 0, lot: int = 100) -> list[dict]:
    """按**剩余现金**顺序分配建议股数（C7）—— 修前每个候选各按 pct × 同一份现金算。

    修前三个后果（2026-10-21 审查实测）：
      ① `pct_per_position=0.30` × 4 个候选 ⇒ 建议合计 **120% 现金**（总额零约束）；
      ② 现金为负时给出**负股数**（`int(-3000/1000)*100 = -300`），报告照印；
      ③ `max_positions` 只透传，对分配完全不生效。
    现口径：共享一个"剩余现金池"按候选顺序滚动扣减；`max_positions` 含已在手的 `held` 只；
    现金 ≤0 / 余量不足一手 / 仓位数用尽 ⇒ **0 股 + `suggest_note` 写明原因**（不静默）。

    入参 `cands` 每项至少含 `ts_code` / `raw_close`；返回同序新列表（附
    `suggest_shares` / `suggest_weight` / `suggest_note`）。
    """
    out: list[dict] = []
    remaining = float(cash)
    cap = int(max_positions or 0)
    slots = (cap - int(held)) if cap > 0 else None
    for c in cands:
        px = float(c.get("raw_close") or 0.0)
        row = dict(c)
        shares, note = 0, None
        if px <= 0:
            note = "无有效收盘价（停牌/源缺）⇒ 0 股"
        elif remaining < 0:
            note = (f"现金为负（{remaining:,.2f}）⇒ 0 股：先回填卖出/出入金让现金非负"
                    f"（修前这里会给出负股数）")
        elif remaining == 0:
            note = "现金为 0 ⇒ 0 股"
        elif slots is not None and slots <= 0:
            note = f"仓位数已满（max_positions={cap}，已持有 {int(held)} 只）⇒ 0 股"
        else:
            budget = remaining * float(pct)
            shares = int(budget / (px * lot)) * lot if budget > 0 else 0
            if shares <= 0:
                note = f"剩余现金 {remaining:,.0f} × {pct:.0%} 不足一手（{px:.3f} × {lot}）⇒ 0 股"
            else:
                nominal = int((float(cash) * float(pct)) / (px * lot)) * lot if cash > 0 else 0
                remaining -= shares * px
                if slots is not None:
                    slots -= 1
                if shares < nominal:
                    note = (f"受总额约束：现金池已按候选顺序扣减，本条按剩余 {remaining:,.0f} 分到 "
                            f"{shares} 股（名义 {nominal} 股会让合计超过总现金）")
        row["suggest_shares"] = int(shares)
        row["suggest_weight"] = (shares * px / float(cash)) if cash else None
        row["suggest_note"] = note
        out.append(row)
    return out


def _stale_guard(lag: int, opts: dict) -> dict:
    """「日更完成没」守卫（**run 与 daily 共用**，C1 下沉；判据锚在**交易日历**）。

    修前只有 `daily` 有这道守卫，`live run` 没有：而 `run` 的缺省目标日取的是**库内水位**
    ⇒ `feeds.gate()` 里"目标日 > 业务层最新"那一维恒为假 ⇒ 工作日直接拿旧数据出单、rc=0。
    现口径：`lag` = **库内水位落后日历应到日的交易日数**（`feeds.waterline_lag`）：
      · `lag == 0` ⇒ 日更到位，放行；
      · `lag > 0` 且没给 `--date` ⇒ **stale**（除非 `--force`：显式接受旧数据出单）；
      · 给了 `--date` ⇒ 历史回看，不判。
    注：周末/节假日**天然** `lag == 0`（日历应到日就是最后一个已收盘交易日）⇒ 不再需要
    "周末豁免"这种近似判据，节假日也不会再误红。
    """
    stale = int(lag or 0) > 0 and (not opts.get("--date"))
    return {"waterline_lag_days": int(lag or 0), "stale": bool(stale),
            "forced": bool(opts.get("--force"))}


def _channel_note(res: dict | None, pool_codes, q_path) -> str:
    """快照通道说明（C6：`--snapshot` 复用分支里 `res` 不存在 —— 修前 `res` 未绑定 ⇒ NameError ⇒ rc=3）。"""
    if not res:
        return (f"快照通道：**复用 --snapshot 文件**（本次未取数，日期已校验）+ "
                f"当日成分 {len(pool_codes)} 只；口径沿用该快照的 as_of/partial（见上）")
    return (f"快照通道：{res.get('channel')}（批量 {q_path.BATCH}/请求 × {res.get('requests')} 次；"
            f"当日成分 {len(pool_codes)} 只 / 取数 {len(res['bars'])} 只）")


def _run_book(opts: dict, name: str, path: str, as_json: bool, emit: bool = True):
    """单账本盘后闭环（run 与 run --all 共用）。返回 (rc, payload)。"""
    t0 = time.perf_counter()
    book = _book(opts, name)
    frozen_sha = None
    man = None
    if opts.get("--frozen"):        # 策略钉版：跑副本而不是工作区文件（可复现"这单是哪份代码出的"）
        man = frozen_manifest(book)
        if not man:
            return _fail("run", "no_data",
                         f"账本 {book} 没有钉版（先 live freeze --strategy ...）", as_json, 1), None
        path, frozen_sha = man["copy"], man["sha256"]
        strategy_source = "frozen"
    else:
        # 🔴 C2：副本路径也可能来自**被污染的 registry**（现网形态）—— 认出来并按副本口径处理
        man = manifest_of_path(path)
        strategy_source = "pinned" if man else "file"
    if man is None:
        _register(name, path)       # 副本路径不写注册表（见 _register 的 C2 注释）
    acct = store.ensure_account(book)
    rt = bool(opts.get("--realtime"))
    today = _dt.date.today().strftime("%Y%m%d")
    # ① 交易日历（fail-closed）：应到日 / 水位落后 / 相隔交易日 —— 三联与守卫的唯一来源（C1/C4）
    try:
        due = feeds.calendar_due_day()
        water = feeds.latest_trade_day()
        wl_lag = feeds.calendar_days_between(water, due)
    except feeds.CalendarGuardError as e:
        if not rt:
            return _fail("run", "rejected",
                         f"交易日历不可用 ⇒ **拒绝猜目标日/时效**（按口径不退回数据水位）：{e}",
                         as_json, 1), None
        due, water, wl_lag = None, feeds.latest_trade_day(), None
    # ② 目标日：--date 优先；实时 = 今天；否则 = **日历应到日**（数据没到就退到实际水位，由守卫判红）
    if opts.get("--date"):
        target = str(opts["--date"]).replace("-", "")
    elif rt:
        target = feeds.today()
    else:
        target = due if (wl_lag or 0) == 0 else water
    to_today = None if due is None else feeds.calendar_days_between(target, due)
    guard = _stale_guard(wl_lag if wl_lag is not None else 0, opts)

    if rt:
        prev = water if water else feeds.latest_trade_day()
        if target <= prev:
            return _fail("run", "bad_args",
                         f"--realtime 的目标日 {target} 必须晚于库内最新交易日 {prev}", as_json, 2), None
        gate = {"target": target, "biz_latest": prev, "ind_latest": prev, "ok": True,
                "notes": [f"实时预演：库内最新 {prev}，当天数据来自实时快照（口径见报告）"]}
    else:
        # 🔴 C1（2026-10-21）：这道守卫原先只在 `daily` 里；`run` 没有 ⇒ 工作日拿旧数据出单 rc=0
        if guard["stale"] and not guard["forced"]:
            return _fail("run", "no_data",
                         f"库内水位 {water} < 应到日（日历）{due}：落后 {wl_lag} 个交易日 —— "
                         f"**日更尚未完成**（工作日 17:30 跑）⇒ 停手，不用旧数据出单。"
                         f"要抢先用实时预演：run --realtime；显式回看历史日：--date <YYYYMMDD>；"
                         f"确认接受旧数据：--force（会用 {water} 出单，报告会写明相隔交易日）",
                         as_json, 1), None
        # 水位判据按**策略的 bars 源**选（ETF 源判 ETF 事实层）；用轻量读 CONFIG（不执行策略），
        # 不打乱"先判水位、再读策略"的既有失败优先级（见 feeds.bars_spec_of 注释）。
        gate = feeds.gate(target, spec=feeds.bars_spec_of(path))
        if not gate["ok"]:
            return _fail("run", "no_data", "；".join(gate["notes"]), as_json, 1), None
        if guard["stale"] and guard["forced"]:
            gate = {**gate, "notes": list(gate.get("notes") or []) + [
                f"--force：**接受旧数据出单**（目标日 {target} = 库内水位；应到日 {due}，"
                f"落后 {wl_lag} 个交易日）"]}

    lock = None
    try:
        lock = _lock(f"run_{book}")
        from strategy.loader import load
        strat = load(path)
        if frozen_sha and strat.sha256 != frozen_sha:
            return _fail("run", "error", f"钉版副本 sha 与 manifest 不符（副本被改？）："
                         f"{strat.sha256[:12]}… != {frozen_sha[:12]}…", as_json, 3), None
        if man is not None and not frozen_sha and man.get("sha256") \
                and strat.sha256 != man.get("sha256"):
            # C2：经 registry 落到副本时也要校验 —— 副本被改过 / 已被重新钉版取代，
            # 都不是"可复现的那份代码"，必须 fail-closed 并给出修法。
            _why = ("该副本**已被重新钉版取代**（manifest 现指向 "
                    f"{man.get('copy')}）⇒ 裸名仍解析到旧副本"
                    if not _same_path(man.get("copy"), path)
                    else "副本内容与 manifest 记录的 sha 不符（副本被改？）")
            return _fail("run", "error",
                         f"{_why}：{path}（执行体 sha {strat.sha256[:12]}… / manifest "
                         f"{str(man.get('sha256'))[:12]}…）；修法："
                         f"`live freeze --unpin --account {book}` 回源，或 "
                         f"`live freeze --strategy {man.get('source')}` 重新钉版",
                         as_json, 3), None
        if opts.get("--pool"):
            strat.config["universe"] = [s.strip() for s in opts["--pool"].split(",") if s.strip()]

        # 记住"这个账本是怎么建的"（策略文件 + 生效池 + 参数）—— run --all 靠它复现
        # 🔴 C2：副本路径**不写** `accounts.strategy_file`（`_provenance` 返回 None ⇒ store 不动该列）
        prov = _provenance(path, man)
        store.ensure_account(book, strategy_file=prov, universe=strat.config.get("universe"),
                             params=strat.params)
        # 汇报口径：本次实际加载的文件 vs 台账记录的源（两个维护 sha）
        _acct_now = store.get_account(book) or {}
        recorded = _resolve_book_path(_acct_now.get("strategy_file")) \
            or (_acct_now.get("strategy_file") or None)
        pinned = man is not None
        source_file = (man.get("source") if man else recorded) or None
        source_sha = _file_sha(source_file) if source_file else None
        pinned_sha = (man or {}).get("sha256")
        pinned_stale = bool(pinned and source_sha and pinned_sha and source_sha != pinned_sha)
        path_mismatch = bool((not pinned) and recorded and not _same_path(recorded, path))

        # ---- ① 信号（只出信号，不出撮合）----
        if rt:
            from . import quotes as _q, realtime as _rt
            mat = feeds.materialize(strat, feeds.latest_trade_day())
            snap_path = opts.get("--snapshot") or None
            res = None      # 🔴 C6：`--snapshot` 分支不取数 ⇒ 修前这里 `res` 未绑定（下面必用）⇒ NameError ⇒ rc=3
            if not snap_path:
                codes = _resolve_codes(strat, book, str(opts.get("--scope") or "pool"),
                                       target, int(opts.get("--limit", 0)))
                # 台账持仓必须也有**当天价**：它们可能已掉出池（scope=pool 就取不到了），
                # 而 manage 的出场判定要用当天 bar ⇒ 取数集 = scope ∪ 持仓
                # （成分标记仍只用当日成分，见下面 pool_codes —— 两者刻意分开）
                codes = sorted(set(codes) | {h["ts_code"] for h in store.positions(book)})
                if not codes:
                    return _fail("run", "no_data", "实时预演标的集为空（池解析 0 行？）", as_json, 1), None
                res = _q.fetch_day_bars(codes, target)
                if not res["bars"]:
                    return _fail("run", "no_data", f"实时通道没取到 {target} 任何数据", as_json, 1), None
                snap_path = _q.save_snapshot(res)
                store.log_snapshot(book, target, "pool", len(res["bars"]),
                                   len(res["missing"]), snap_path, res["sources"],
                                   partial=res.get("partial"), as_of=res.get("as_of"))
            snap = _q.load_snapshot(target, snap_path)      # C6：复用路径也要校验快照日期
            xd = _rt.xdxr_today(list(snap["ts_code"]), target)
            if xd:
                snap = snap.loc[~snap["ts_code"].isin(xd)]
            pool_codes = set(_resolve_codes(strat, book, "pool", target))
            _part = bool(snap["partial"].iloc[0]) if "partial" in snap.columns and len(snap) else False
            _asof = str(snap["as_of"].iloc[0]) if "as_of" in snap.columns and len(snap) else None
            inj = _rt.inject_day(mat["bars"], mat["ind"], snap,
                                 config.WORK_DIR / book / target, target,
                                 pool_codes=pool_codes, partial=_part, as_of=_asof,
                                 strat=strat, ind_sql=mat["ind_sql"])
            inj["notes"].append(_channel_note(res, pool_codes, _q))
            mat = {**mat, "bars": inj["bars"], "ind": inj["ind"], "realtime": inj,
                   "snapshot": snap_path, "xdxr_excluded": xd}
        else:
            mat = feeds.materialize(strat, target)
        scan = sig_mod.run_signal_scan(strat, mat["bars"], mat["ind_sql"],
                                       config.WORK_DIR / book / target)
        dec = scan["decisions"]
        cand = sig_mod.entry_candidates(dec, target)
        summary = sig_mod.scan_summary(dec, target)

        # ---- ② 候选富化（参考价/涨幅/建议股数/止损参考）----
        import duckdb
        import pandas as pd
        bars_path = mat["bars"]
        codes = list(cand["ts_code"]) if len(cand) else []
        day = feeds.day_frame(bars_path, target, codes)
        ind_df = pd.DataFrame()
        if codes:
            con = duckdb.connect(":memory:")
            try:
                # 🔴 2026-10-13 修：`pct_chg`/`atr_14` 是 **B2 的 ind 列**，不是所有策略都有
                #   （ETF 的 ind 列是 ma20/ma60/ma120/mom250/amt20）—— 写死列名 ⇒ 换策略即
                #   BinderException。按 ind 快照 schema 取交集；缺列留空（报告显示 "—"）。
                have = [r[0] for r in con.execute(
                    f"DESCRIBE SELECT * FROM read_parquet('{mat['ind']}')").fetchall()]
                want = [c for c in ("pct_chg", "atr_14") if c in have]
                lit = ",".join("'" + c.replace("'", "''") + "'" for c in codes)
                ind_df = con.execute(
                    f"SELECT {', '.join(['ts_code'] + want)} FROM read_parquet('{mat['ind']}') "
                    f"WHERE strftime(time,'%Y%m%d')='{target}' AND ts_code IN ({lit})").df()
            finally:
                con.close()
        p = strat.params or {}
        cash = store.cash_series(book)
        last_cash = list(cash.values())[-1] if cash else acct["initial_capital"]
        base_rows = []
        for c in codes:
            row = day.loc[day["ts_code"] == c]
            if not len(row):
                continue
            px = float(row.iloc[0]["raw_close"])
            ir = ind_df.loc[ind_df["ts_code"] == c] if len(ind_df) else ind_df

            def _ival(col):
                """ind 富化列的安全取值：**列不存在 = 无该口径**（不是 0），显示为 "—"。"""
                if not len(ir) or col not in ir.columns:
                    return None
                v = ir.iloc[0][col]
                return float(v) if pd.notna(v) else None

            chg = _ival("pct_chg")
            atr = _ival("atr_14")
            base_rows.append({
                "ts_code": c, "raw_close": px, "chg_pct": chg,
                "amount_yi": float(row.iloc[0]["amount"]) / 1e8 if pd.notna(row.iloc[0]["amount"]) else None,
                "atr_14": atr,
                "stop_ref": px * (1.0 + float(p.get("stop_loss", -0.10))),
                "in_universe": bool(row.iloc[0]["in_universe"]),
            })
        # 🔴 C7（2026-10-21）：建议股数按**剩余现金池**顺序分配（受 max_positions 与现金下限 0 约束）
        cand_rows = allocate_shares(base_rows, float(last_cash),
                                    float(p.get("pct_per_position", 0.30)),
                                    max_positions=int(p.get("max_positions") or 0),
                                    held=len(store.positions(book)))

        # ---- ③ 退出/风控建议（策略原生 manage，跑实盘台账）----
        advice_error = None
        planned: list = []
        pos_planned = [h for h in store.positions(book) if h["entry_date"] <= feeds._iso(target)]
        sug = {"sells": [], "blocks": [], "scales": [], "events": 0}
        state_info = {"days": 0, "fills": 0}
        risk = {}
        try:
            state_info = advice.synth_state(book, strat, bars_path, target)
            mgr = advice.run_advice(strat, state_info["state_dir"], bars_path, mat["ind"])
            sug = advice.today_suggestions(mgr, target)
            eq = pd.read_parquet(Path(state_info["state_dir"]) / "equity.parquet")
            risk = advice.risk_snapshot(eq, int(p.get("dd_peak_window", 250) or 250))
            planned = advice.planned_exits(mgr, pos_planned, target)
        except Exception as e:                       # noqa: BLE001 —— 台账空/无持仓不阻断信号
            advice_error = f"{type(e).__name__}: {e}"
            risk = {"dd": None, "peak": None, "window": int(p.get("dd_peak_window", 250) or 250)}

        # ---- ④ 持仓富化（最新价/浮盈）----
        pos_all = store.positions(book)
        t_iso = feeds._iso(target)
        pos = [h for h in pos_all if h["entry_date"] <= t_iso]      # 目标日已持有的
        pos_after = len(pos_all) - len(pos)                          # T+1 才成交的（等数据入库）
        px_map = feeds.raw_close_map(bars_path, target)
        for h in pos:
            last = px_map.get(h["ts_code"])
            h["last"] = last
            h["pnl_pct"] = (last / h["entry_price"] - 1.0) if (last and h["entry_price"]) else None

        # ---- ④b 目标持有 vs 台账（2026-10-13 加，消灭信息盲区）----
        # 为什么：live 的候选**只从 0→1 边沿产生**；若边沿发生在账本上线之前（实测：ETF 账本
        # 2026-10-09 才建，而目标集自 09-01 恒 signal=1），报告只写"0 候选" ⇒ 读成"今天没事做"，
        # 实际是"策略目标持有 8 只、账本空仓、系统不补发建仓候选"。这里把**差额显式写出来**
        # —— 不建仓、不改任何约束，只让盲区可见（是否建仓是老板的仓位决策）。
        ds = sig_mod.day_slice(dec, target)
        target_hold = sorted(ds.loc[ds["signal"] == 1, "ts_code"].tolist()) if len(ds) else []
        held_now = {h["ts_code"] for h in pos_all}
        unheld_targets = [c for c in target_hold if c not in held_now]

        # ---- ⑤ 台账 + 报告 ----
        sig_rows = [{"ts_code": r["ts_code"], "kind": "buy_candidate", "payload": r}
                    for r in cand_rows]
        sig_rows += [{"ts_code": s["ts_code"], "kind": "exit_suggest", "payload": s}
                     for s in sug["sells"]]
        store.log_signals(book, target, sig_rows)
        payload = {
            "strategy": name, "book": book, "strategy_file": path, "strategy_sha": strat.sha256,
            "strategy_source": strategy_source, "frozen_sha": frozen_sha,
            # C2：两个维护 sha + 钉版判定（报告按"实际加载 ≠ 台账记录的源"显示"钉版中"）
            "pinned": pinned, "pinned_sha": pinned_sha, "pinned_stale": pinned_stale,
            "source_file": source_file, "source_sha": source_sha, "path_mismatch": path_mismatch,
            "date": target, "today": today, "date_is_today": target == today,
            "target_to_today_days": to_today, "waterline_lag_days": wl_lag,
            "stale_guard": guard,
            "account": acct, "generated_at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "seconds": round(time.perf_counter() - t0, 2),
            "mode": "realtime" if rt else "close",
            "gate": gate, "materialize": mat, "scan": summary,
            "realtime": mat.get("realtime"), "snapshot": mat.get("snapshot"),
            "xdxr_excluded": mat.get("xdxr_excluded") or [],
            "candidates": cand_rows, "candidates_error": None,
            "target_hold": target_hold, "unheld_targets": unheld_targets,
            "positions": pos, "positions_after_target": pos_after,
            "suggestions": sug, "planned_exits": planned, "advice_error": advice_error,
            "state": state_info, "risk": risk,
            "params": {k: p.get(k) for k in ("pct_per_position", "stop_loss", "dd_reduce",
                                             "dd_liquidate", "max_positions", "expire_bars")},
            "universe": strat.config.get("universe"), "bars_start": strat.config.get("bars_start"),
            "fin_sql": strat.config.get("fin_sql"),
        }
        paths = {"markdown": None, "json": None}
        if not opts.get("--no-report"):
            md = report_mod.build(payload)
            paths = report_mod.write(book, target, md, payload)
        payload["report"] = paths
        store.log_run(book, target, "ok", {k: v for k, v in opts.items()},
                      {"candidates": len(cand_rows), "exit_suggests": len(sug["sells"]),
                       "blocks": len(sug["blocks"]), "positions": len(pos)}, payload["seconds"])

        dd_txt = "—" if risk.get("dd") is None else f"{risk['dd']*100:.2f}%"
        _wl = (f"ETF 事实层={gate.get('etf_latest')}"
               if (gate.get("source") or "lake") == "etf"
               else (f"期货库={gate.get('fut_latest')}（trading_day，夜盘归下一交易日）"
                     if (gate.get("source") or "") == "fut"
                     else f"biz={gate.get('biz_latest')} ind={gate.get('ind_latest')}"))
        human = (f"=== {book} @ {target}（{payload['seconds']}s）===\n"
                 f"生成于 {payload['generated_at']} / 目标日 {target} / "
                 f"相隔交易日 {('—' if to_today is None else to_today)}（日历口径；"
                 f"水位落后应到日 {('—' if wl_lag is None else wl_lag)}）\n"
                 f"数据水位：{_wl}"
                 + ("" if payload["date_is_today"] else f"  ⚠ 目标日 ≠ 今天({today})") + "\n"
                 + (f"🔴 策略来源：本次执行体是**钉版副本**（sha {strat.sha256[:12]}…）；"
                    f"台账源 {str(source_file)[:60]}（sha {(source_sha or '—')[:12]}…）"
                    + ("—— **源已变，副本落后**（实盘跑的是旧口径）\n" if pinned_stale else "\n")
                    if pinned else "")
                 + f"候选 {len(cand_rows)} 只；退出建议 {len(sug['sells'])} 条；"
                 f"暂停开仓 {'是' if sug['blocks'] else '否'}；持仓 {len(pos)} 只；"
                 f"回撤 {dd_txt}\n"
                 + (f"📌 策略目标持有 {len(target_hold)} 只，其中 {len(unheld_targets)} 只台账未持有"
                    f"（{', '.join(unheld_targets[:8])}{'…' if len(unheld_targets) > 8 else ''}）"
                    f" —— live 只出 0→1 边沿，**不补发建仓候选**，是否建仓由你定\n"
                    if unheld_targets else "")
                 + f"报告：{paths['markdown']}")
        if emit:
            _emit("run", payload, as_json, human)
        return 0, payload
    finally:
        if lock is not None:
            _unlock(lock)


def _run_all(opts: dict, as_json: bool):
    """逐账本跑盘后闭环（run --all 与 daily 共用）。返回 (rc, rows)。

    🔴 C3（2026-10-21 实盘审查）：修前 try 只包住"解析路径"，真正干活的 `_run_book` 在外面
    ⇒ 任一账本抛错就**整轮中断**，后面的账本连一行 fail 都没有、直接从汇总里消失。
    现口径：**每个账本独立 try/except** —— 失败记一条 `runs` 事件（verdict=fail）+ 汇总里显式列
    "失败的账本 + 原因"，其余账本照跑；rc 仍置 1（有失败要能看出来）。
    """
    rows = store.list_accounts()
    if not rows:
        return 1, [{"book": "—", "ok": False,
                    "error": "台账里没有任何账户（先 live init --strategy ...）"}]
    reg = config.load_registry()
    out, rc_all = [], 0
    for a in rows:
        book = a["strategy"]
        sub = dict(opts); sub.pop("--all", None); sub.pop("--daily", None)
        try:
            # 相对路径按 (库根, apps) 解析成绝对路径（C3：修前成败取决于 cwd）
            path = _resolve_book_path(a.get("strategy_file")) \
                or reg.get(book) or config.resolve_strategy(book)
            sub["--strategy"] = path; sub["--account"] = book
            if a.get("universe"):    # 池/标的也复现（同一策略文件可用不同池跑不同账本）
                sub["--pool"] = ",".join(str(u) for u in a["universe"])
            code, payload = _run_book(sub, book, path, as_json, emit=False)
        except Exception as e:                             # noqa: BLE001 —— 单账本失败不得中断整轮
            import traceback
            traceback.print_exc()
            msg = f"{type(e).__name__}: {e}"
            out.append({"book": book, "ok": False, "error": msg})
            rc_all = 1
            try:                                            # 失败也要留痕（runs 台账，append 不覆盖）
                store.log_run(book, str(opts.get("--date") or _dt.date.today().strftime("%Y%m%d")),
                              "fail", {k: v for k, v in sub.items()}, {"error": msg[:500]},
                              0.0, replace=False)
            except Exception:                               # noqa: BLE001 —— 留痕失败不掩盖原始错误
                pass
            continue
        ok = code == 0
        rc_all = rc_all or (0 if ok else 1)
        d = payload or {}
        out.append({"book": book, "ok": ok, "date": d.get("date"),
                    "candidates": len(d.get("candidates") or []),
                    "exit_suggests": len(((d.get("suggestions") or {}).get("sells")) or []),
                    "positions": len(d.get("positions") or []),
                    "overdue": len([x for x in (d.get("planned_exits") or []) if x.get("overdue")]),
                    "strategy_source": d.get("strategy_source"),
                    "pinned": d.get("pinned"), "pinned_stale": d.get("pinned_stale"),
                    "error": None,
                    "report": ((d.get("report") or {}).get("markdown"))})
    return rc_all, out


def _all_human(out: list) -> str:
    t = report_mod.table(["账本", "结论", "日期", "候选", "退出建议", "持仓", "过期计划", "报告"],
                         [[r["book"], "✓" if r["ok"] else "✗", r.get("date") or "—",
                           r.get("candidates", "—"), r.get("exit_suggests", "—"),
                           r.get("positions", "—"), r.get("overdue", "—"),
                           r.get("report") or (r.get("error") or "—")] for r in out])
    bad = [r for r in out if not r.get("ok")]
    if bad:      # C3：失败的账本必须**显式列出 + 给原因**，不许只体现在 rc 上
        t += "\n\n🔴 **失败的账本（该账本没出单，其余账本已照跑）**："
        for r in bad:
            t += f"\n  · {r['book']}：{r.get('error') or 'rc≠0（见该账本报告/`live logs`）'}"
    return t


def cmd_run(opts: dict, as_json: bool) -> int:
    """盘后闭环：单账本（--strategy）或**全部已登记账本**（--all，给日更后自动化用）。"""
    if opts.get("--all"):
        rc_all, out = _run_all(opts, as_json)
        _emit("run", {"all": out, "verdict": "PASS" if rc_all == 0 else "FAIL"}, as_json,
              _all_human(out))
        return rc_all
    name, path = _resolve_strategy_opt(opts, "run")
    rc, _payload = _run_book(opts, name, path, as_json)
    return rc


def cmd_daily(opts: dict, as_json: bool) -> int:
    """**日更后自动化入口**：守门（日更完成没）→ 全部账本各跑一遍 → 汇总。

    为什么单开：自动化最怕"静默用旧数据出单" —— 库内最新交易日 < 今天（交易日）时**停手**，
    明确说"日更没完成"。要抢先用实时预演（run --realtime），确认接受旧数据才 --force。
    """
    today = _dt.date.today()
    t8 = today.strftime("%Y%m%d")
    # 🔴 C1（2026-10-21）：目标日与守卫都锚在**交易日历**（`_stale_guard` 与 run 共用）
    try:
        due = feeds.calendar_due_day()
        water = feeds.latest_trade_day()
        wl_lag = feeds.calendar_days_between(water, due)
    except feeds.CalendarGuardError as e:
        return _fail("daily", "rejected",
                     f"交易日历不可用 ⇒ 拒绝猜目标日/时效（按口径不退回数据水位）：{e}", as_json, 1)
    target = str(opts.get("--date") or (due if wl_lag == 0 else water)).replace("-", "")
    guard = _stale_guard(wl_lag, opts)
    stale = guard["stale"]
    to_today = feeds.calendar_days_between(target, due)
    if stale and not guard["forced"]:
        return _fail("daily", "no_data",
                     f"库内水位 {water} < 应到日（日历）{due}：落后 {wl_lag} 个交易日 —— "
                     f"**日更尚未完成**（工作日 17:30 跑）⇒ 停手，不用旧数据出单。"
                     f"要抢先用实时预演：run --realtime；确认接受旧数据：daily --force", as_json, 1)
    rc_all, out = _run_all(dict(opts, **{"--all": True}), as_json)
    data = {"date": target, "today": t8, "due": due, "waterline": water,
            "stale_guard": "pass" if not stale else "forced",
            "target_to_today_days": to_today, "waterline_lag_days": wl_lag,
            "books": out, "verdict": "PASS" if rc_all == 0 else "FAIL"}
    human = (f"=== live daily @ {target}（生成于 {t8}，应到日 {due}，相隔 {to_today} 个交易日；"
             f"{len(out)} 个账本）===\n" + _all_human(out)
             + ("\n⚠ 库内水位 < 应到日，本次为 --force 强跑（旧数据）" if stale else ""))
    _emit("daily", data, as_json, human)
    return rc_all


# ---------------------------------------------------------------- 策略钉版（freeze）

def cmd_reconcile(opts: dict, as_json: bool) -> int:
    """**预演 vs 正式 对拍**：同一账本同一天，两份操作单的**动作集合**必须一致。

    为什么单开：预演（实时通道，17:30 前先手）与正式（日更后，口径正本）是两套数据来源，
    若有差异必须**被人看到并留痕** —— 静默漂移会让"预演"沦为安慰剂。
    退出码：**0 一致 / 1 有差异**（差异不当通过）/ 2 用法错误 / 3 内部错误。
    """
    from pathlib import Path as _P
    name, _ = _resolve_strategy_opt(opts, "reconcile")
    book = _book(opts, name)
    date = str(opts.get("--date") or feeds.latest_trade_day()).replace("-", "")
    d = config.REPORT_DIR / book / date
    off_p = d / "操作单.json"
    pre_p = _P(opts["--preview"]) if opts.get("--preview") else (d / "操作单_预演.json")

    def _load(p):
        # ⚠️ 容错：真实用户常用 PowerShell '>' 重定向取输出，那会写成 **UTF-16**（带 BOM）——
        # 只认 utf-8 会当场炸（本轮实测踩到）。
        raw = _P(p).read_bytes()
        x = None
        for enc in ("utf-8-sig", "utf-16", "utf-8", "gbk"):
            try:
                x = json.loads(raw.decode(enc))
                break
            except Exception:                       # noqa: BLE001
                continue
        if x is None:
            raise ValueError(f"读不出 JSON（编码未知）：{p}")
        return x.get("data", x) if isinstance(x, dict) and "schema" in x else x

    if not off_p.exists():
        return _fail("reconcile", "no_data", f"缺正式单：{off_p}（先 live run --date {date}）", as_json, 1)
    if not pre_p.exists():
        return _fail("reconcile", "no_data",
                     f"缺预演单：{pre_p}（先 live run --realtime；或用 --preview 指定路径）", as_json, 1)
    A, B = _load(off_p), _load(pre_p)

    def buys(x):
        return {c["ts_code"]: c for c in (x.get("candidates") or [])}

    def sells(x):
        return {s["ts_code"]: s for s in ((x.get("suggestions") or {}).get("sells") or [])}

    def pos(x):
        return {p["ts_code"]: p for p in (x.get("positions") or [])}

    def overdue(x):
        return sorted(p["ts_code"] for p in (x.get("planned_exits") or []) if p.get("overdue"))

    ab, bb, asl, bsl, ap, bp = buys(A), buys(B), sells(A), sells(B), pos(A), pos(B)
    dims, diffs = [], []
    def cmp_dim(label, a, b):
        same = a == b
        dims.append({"dim": label, "official": a, "preview": b, "same": same})
        if not same:
            diffs.append(f"{label}: 正式={a} 预演={b}")
    cmp_dim("买入候选", sorted(ab), sorted(bb))
    cmp_dim("卖出建议", sorted(asl), sorted(bsl))
    cmp_dim("持仓", sorted(ap), sorted(bp))
    cmp_dim("过期计划", overdue(A), overdue(B))
    for code in sorted(set(ab) & set(bb)):        # 同候选还要比股数与止损参考
        for k, tol in (("suggest_shares", 0), ("stop_ref", 1e-6), ("raw_close", 1e-6)):
            va, vb = ab[code].get(k), bb[code].get(k)
            if va is None or vb is None:
                continue
            if (abs(float(va) - float(vb)) > tol) if tol else (va != vb):
                diffs.append(f"{code}.{k}: 正式={va} 预演={vb}")
    ra, rb = (A.get("risk") or {}), (B.get("risk") or {})
    for k in ("equity_last", "dd"):
        if ra.get(k) is not None and rb.get(k) is not None and abs(float(ra[k]) - float(rb[k])) > 1e-6:
            diffs.append(f"组合{k}: 正式={ra[k]} 预演={rb[k]}")
    data = {"strategy": name, "book": book, "date": date,"official_file": str(off_p),
            "preview_file": str(pre_p), "dims": dims, "diffs": diffs,
            "verdict": "一致" if not diffs else "有差异",
            "modes": {"official": A.get("mode"), "preview": B.get("mode")}}
    human = (f"=== 预演 vs 正式 @ {book} {date}：{data['verdict']} ===\n"
             + report_mod.table(["维度", "正式", "预演", "一致"],
                                 [[x["dim"], ",".join(x["official"]) or "—", ",".join(x["preview"]) or "—",
                                   "✓" if x["same"] else "✗"] for x in dims])
             + (("\n".join("🔴 " + x for x in diffs)) if diffs else "\n✓ 动作集合逐项一致"))
    _emit("reconcile", data, as_json, human)
    return 0 if not diffs else 1


def _frozen_dir(book: str):
    import pathlib as _pl
    return config.DATA_DIR / "frozen" / book


def frozen_manifest(book: str):
    """读钉版 manifest（没有则 None）。"""
    p = _frozen_dir(book) / "manifest.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def _unpin(opts: dict, as_json: bool) -> int:
    """解除「registry / 台账指向钉版副本」的污染（C2 的**修法入口**）。

    背景（2026-10-21 实盘审查）：`run --frozen` 曾把冻结副本写回 registry ⇒ 之后**不带**
    `--frozen` 的裸名 run 也解析到副本（现网 `b2_lowvol` / `b2_csi800` 都指向 10-01 的副本，
    早于 10-11 的成分过滤修复），而报告印"未钉版"。

    ⚠️ 本命令**只修 registry**（应用状态）；`accounts.strategy_file` 属**生产台账**，
    只打印可复制的 SQL，**不替你改**（台账是老板的事实）。
    """
    spec = opts.get("--account") or opts.get("--strategy")
    if not spec:
        raise BadArgs("freeze --unpin 需要 --account <账本>（或 --strategy <名字>）")
    book = str(opts.get("--account") or spec)
    man = frozen_manifest(book)
    copy = (man or {}).get("copy")
    reg = config.load_registry()
    removed = {}
    for n, p in list(reg.items()):
        m = manifest_of_path(p)
        if m is None:
            continue
        hit = _same_path(p, copy) if copy else (n == book or str(m.get("book")) == book)
        if hit:
            removed[n] = reg.pop(n)
    if removed:
        config.save_registry(reg)
    # 台账侧：只给 SQL（不执行）—— 覆盖**所有**指向该副本的账本（现网 b2_lowvol + b2_csi800 两条）
    fixes = []
    for a in store.list_accounts():
        b = str(a["strategy"])
        raw = a.get("strategy_file") or None
        if not raw:
            continue
        m = manifest_of_path(_resolve_book_path(raw))
        if m is None:
            continue
        if copy and not _same_path(m.get("copy"), copy) and b != book:
            continue
        src = m.get("source")
        if not src:
            continue
        sql = (f"UPDATE accounts SET strategy_file='{src}' WHERE strategy='{b}';")
        cmd = (f'{config.PY} -c "import duckdb;con=duckdb.connect(r\'{config.DB_PATH}\');'
               f'con.execute(\\"{sql}\\");con.close()"')
        fixes.append({"book": b, "current": raw, "sql": sql, "command": cmd})
    sql = fixes[0]["sql"] if fixes else None
    fix = fixes[0]["command"] if fixes else None
    data = {"book": book, "unpinned": sorted(removed), "removed_paths": removed,
            "registry_ok": not removed, "manifest_kept": copy, "accounts_sql": sql,
            "accounts_fix_command": fix, "accounts_fixes": fixes,
            "note": "registry 已改回源口径；**台账(accounts.strategy_file)未动** —— 若它也指向副本，"
                    "用 accounts_fixes 里的命令由人执行（台账是生产事实，程序不代改）。"
                    "副本文件/manifest 保留作审计，不删。"}
    human = "\n".join([
        f"=== live freeze --unpin @ {book} ===",
        ("已从注册表移除指向副本的条目：" + "、".join(f"{k}（{v}）" for k, v in removed.items()))
        if removed else "注册表里没有指向该副本的条目（无需修改）",
        f"钉版副本保留：{copy or '（无 manifest）'}（审计用，未删）",
        (f"🔴 台账 accounts.strategy_file 仍指向副本（{len(fixes)} 个账本）⇒ 需**由人执行**"
         f"（本命令不动台账）：\n" + "\n".join(f"  · {f['book']}：{f['command']}" for f in fixes))
        if fixes else "台账 accounts.strategy_file 未指向副本（无需修）",
        "之后裸名 run 会用源文件；要继续用副本就显式加 `--frozen`。",
    ])
    _emit("freeze", data, as_json, human)
    return 0


def cmd_freeze(opts: dict, as_json: bool) -> int:
    """钉版：把当前策略文件复制进 data/frozen/<账本>/ 并记 manifest ⇒ run --frozen 复现同一份代码。

    `--unpin` 是它的逆操作（只修 registry，台账只给 SQL —— C2）。
    """
    import shutil
    from pathlib import Path as _P
    if opts.get("--unpin"):
        return _unpin(opts, as_json)
    name, path = _resolve_strategy_opt(opts, "freeze")
    book = _book(opts, name)
    from strategy.loader import load
    strat = load(path)
    d = _frozen_dir(book); d.mkdir(parents=True, exist_ok=True)
    copy = d / f"{strat.sha256[:8]}_{_P(path).name}"
    old = frozen_manifest(book)
    if old and old.get("sha256") == strat.sha256 and _P(old.get("copy", "")).exists():
        data = {**old, "unchanged": True}
        _emit("freeze", data, as_json, f"已钉版且未变：{old['copy']}（sha256 {strat.sha256[:12]}…）")
        return 0
    shutil.copy2(path, copy)
    man = {"book": book, "name": name, "sha256": strat.sha256, "source": str(path),
           "copy": str(copy), "frozen_at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "universe": strat.config.get("universe"), "fin_sql": strat.config.get("fin_sql"),
           "bars_start": strat.config.get("bars_start"), "params": strat.params,
           "previous_sha256": (old or {}).get("sha256")}
    (d / "manifest.json").write_text(json.dumps(man, ensure_ascii=False, indent=2), encoding="utf-8")
    _emit("freeze", man, as_json,
          f"已钉版 {book}：{copy}\n  sha256 {strat.sha256[:16]}…（源 {path}）\n  manifest {d / 'manifest.json'}")
    return 0


# ---------------------------------------------------------------- 组合操作单（跨账本）

def cmd_undo(opts: dict, as_json: bool) -> int:
    """**撤销误录成交**（更正）：默认 **dry-run** 只显示会删哪一笔；加 --yes 才真删并写 corrections 台账。

    为什么必须有：台账是事实，事实会录错（本轮实测：开发期测试成交混进了生产台账）。
    判据从严：**命中唯一才允许删**（多了少了都拒绝并列出候选），删了必留痕。
    --list 看更正台账。退出码：0 成功 / 1 没命中 / 2 用法错误（含候选不唯一）/ 3 内部错误。
    """
    name, _ = _resolve_strategy_opt(opts, "undo")
    book = _book(opts, name)
    if opts.get("--list"):
        rows = store.corrections(book)
        human = (report_mod.table(["代码", "方向", "日期", "价格", "数量", "理由", "更正时间"],
                                  [[r["ts_code"], r["side"], r["date"][:10], report_mod._num(r["price"]),
                                    str(r["qty"]), r["reason"] or "—", r["deleted_at"][:19]] for r in rows])
                 if rows else "（无更正记录）")
        _emit("undo", {"book": book, "corrections": rows}, as_json, human)
        return 0
    code_ = opts.get("--code")
    if not code_:
        return _fail("undo", "bad_args", "缺 --code（要撤销哪只票的成交）", as_json, 2)
    date = str(opts.get("--date") or "").replace("-", "") or None
    res = store.delete_fill(book, str(code_), side=opts.get("--side"), date=date,
                            price=(float(opts["--price"]) if opts.get("--price") else None),
                            qty=(int(opts["--qty"]) if opts.get("--qty") else None),
                            reason=str(opts.get("--reason") or ""),
                            dry_run=not opts.get("--yes"))
    if not res["matched"]:
        return _fail("undo", "no_data",
                     f"没匹配到成交：{book} {code_} {date or ''}（先 live positions / live logs 核对）",
                     as_json, 1)
    if res["ambiguous"]:
        detail = "；".join(f"{m['date'][:10]} {m['side']} {m['price']}x{m['qty']}" for m in res["matched"])
        return _fail("undo", "bad_args",
                     f"命中 {len(res['matched'])} 笔，不足以唯一定位：{detail}（补 --side/--price/--qty 缩窄）",
                     as_json, 2)
    # 🔴 LV-01（2026-10-11）：删除前下游校验不过 ⇒ 拒绝（台账未动，rc=1）。
    if res.get("blocked"):
        return _fail("undo", "rejected",
                     f"删除将使台账变坏账，已拒绝：{res['blocked']}"
                     f"（先撤销依赖这笔成交的后续卖单，或用 corrections 审计）",
                     as_json, 1)
    m = res["matched"][0]
    after = store.positions(book)
    cash = store.cash_series(book)
    cash_now = list(cash.values())[-1] if cash else None
    data = {"book": book, "matched": m, "deleted": res["deleted"], "dry_run": res["dry_run"],
            "positions_after": after, "cash_after": cash_now,
            "corrections": store.corrections(book, limit=5)}
    tag = "将删除（dry-run，加 --yes 才真删）" if res["dry_run"] else "已撤销并留痕"
    human = (f"=== undo @ {book}：{tag} ===\n"
             f"  {m['ts_code']} {m['side']} {m['date'][:10]} {m['price']} × {m['qty']}\n"
             f"  删除后持仓：{after or '（空仓）'}；现金 {report_mod._num(cash_now)}")
    _emit("undo", data, as_json, human)
    return 0


def cmd_sheet(opts: dict, as_json: bool) -> int:
    """**组合操作单**：把各账本当日的操作单**合成一张人可执行的动作清单**（跨账本）。

    为什么需要："人工下单"要的是"今天到底做哪几笔"，而不是 N 份分账本报告。
    数据源 = 各账本**已生成的** 操作单.json（缺则标"未生成"；--run 先补跑）。
    """
    date = str(opts.get("--date") or (feeds.today() if opts.get("--realtime") else feeds.latest_trade_day()))
    date = date.replace("-", "")
    runs = []
    if opts.get("--run"):
        rc_all, runs = _run_all(dict(opts, **{"--all": True}), as_json)
    books = [a["strategy"] for a in store.list_accounts()]
    if not books:
        return _fail("sheet", "no_data", "台账里没有任何账户", as_json, 1)
    rows_buy, rows_sell, rows_expire, per_book, missing = [], [], [], [], []
    for book in books:
        p = config.REPORT_DIR / book / date / "操作单.json"
        if not p.exists():
            missing.append(book); continue
        d = json.loads(p.read_text(encoding="utf-8"))
        cash = store.cash_series(book)
        cash_now = list(cash.values())[-1] if cash else d["account"]["initial_capital"]
        for c in d.get("candidates") or []:
            amt = (c.get("suggest_shares") or 0) * (c.get("raw_close") or 0)
            rows_buy.append({"book": book, "ts_code": c["ts_code"], "price": c.get("raw_close"),
                             "shares": c.get("suggest_shares"), "amount": amt,
                             "stop_ref": c.get("stop_ref"), "weight": c.get("suggest_weight"),
                             "note": d.get("mode")})
        for s in (d.get("suggestions") or {}).get("sells") or []:
            pos = next((x for x in (d.get("positions") or []) if x["ts_code"] == s["ts_code"]), {})
            rows_sell.append({"book": book, "ts_code": s["ts_code"], "qty": s.get("qty"),
                              "frac": s.get("frac"), "reason": s.get("reason"),
                              "held": pos.get("qty"), "last": pos.get("last")})
        for x in d.get("planned_exits") or []:
            if x.get("overdue"):
                rows_expire.append({"book": book, "ts_code": x["ts_code"],
                                    "plan": (x.get("next") or {}).get("date"),
                                    "reason": (x.get("next") or {}).get("reason")})
        per_book.append({"book": book, "date": d.get("date"), "mode": d.get("mode"),
                         "cash": round(float(cash_now), 2),
                         "equity": (d.get("risk") or {}).get("equity_last"),
                         "dd": (d.get("risk") or {}).get("dd"),
                         "candidates": len(d.get("candidates") or []),
                         "positions": len(d.get("positions") or []),
                         "strategy_source": d.get("strategy_source")})
    # 冲突：同一标的既在买入清单又在卖出清单（跨账本）
    buyset = {r["ts_code"] for r in rows_buy}
    sells = {r["ts_code"] for r in rows_sell}
    conflicts = sorted(buyset & sells)
    need = sum(r["amount"] or 0 for r in rows_buy)
    L = [f"# 组合操作单（{date}）—— {len(per_book)} 个账本", "",
         "> **信号 = 建议，持仓 = 事实，系统不自动下单。** 本单只做**合并与提示**：执行仍由人下单，"
         "成交后用 `python -m live buy/sell` 回填到**对应账本**。", ""]
    if missing:
        L += [f"> ⚠ **未生成操作单的账本**：{', '.join(missing)}（先 `live run --all` 或加 `--run`）", ""]
    L += ["## 1. 今日买入（合并）", ""]
    L += [(report_mod.table(["账本", "代码", "参考价", "建议股数", "金额", "止损参考"],
                            [[r["book"], r["ts_code"], report_mod._num(r["price"]), str(r["shares"]),
                              report_mod._num(r["amount"]), report_mod._num(r["stop_ref"])] for r in rows_buy])
           if rows_buy else "**无可执行买入**（当日无候选）"), "",
          f"买入合计约 **{report_mod._num(need)}** 元；各账本可用现金见下。", ""]
    L += ["## 2. 今日卖出/减仓（合并）", ""]
    L += [(report_mod.table(["账本", "代码", "方向", "数量", "现价", "理由"],
                            [[r["book"], r["ts_code"],
                              ("全部" if not r.get("frac") else f"{r['frac']*100:.0f}%"),
                              str(r["held"] if r.get("held") else (r.get("qty") or "—")),
                              report_mod._num(r.get("last")), r.get("reason") or ""] for r in rows_sell])
           if rows_sell else "**无卖出/减仓建议**"), ""]
    if rows_expire:
        L += ["### ⚠ 计划出场已过期（策略早要求卖，台账仍持有）", ""]
        L += [report_mod.table(["账本", "代码", "计划出场日", "理由"],
                               [[r["book"], r["ts_code"], str(r["plan"])[:10], r.get("reason") or ""]
                                for r in rows_expire]), ""]
    if conflicts:
        L += [f"> 🔴 **同标的买卖冲突**：{', '.join(conflicts)} —— 一账本建议买、另一账本建议卖；"
              f"先确认为什么（策略/池不同？）再决定是否净额处理。", ""]
    L += ["## 3. 各账本状态", ""]
    L += [report_mod.table(["账本", "日期", "口径", "可用现金", "权益", "回撤", "候选", "持仓", "策略来源"],
                           [[r["book"], r["date"], r["mode"], report_mod._num(r["cash"]),
                             report_mod._num(r["equity"]), report_mod._upct(r["dd"]),
                             r["candidates"], r["positions"],
                             "钉版" if str(r.get("strategy_source")).startswith(("frozen", "pinned"))
                             else "文件"] for r in per_book]), ""]
    md = chr(10).join(L)
    out = config.REPORT_DIR / "_组合" / date
    out.mkdir(parents=True, exist_ok=True)
    f = out / "组合操作单.md"
    tmp = f.with_suffix(".md.tmp")
    tmp.write_text(md, encoding="utf-8")
    os.replace(tmp, f)
    data = {"date": date, "books": per_book, "missing": missing, "buys": rows_buy,
            "sells": rows_sell, "expired": rows_expire, "conflicts": conflicts,
            "cash_need": round(float(need), 2), "report": str(f)}
    human = (f"=== 组合操作单 @ {date}（{len(per_book)} 账本）===\n"
             + (report_mod.table(["账本", "买入", "卖出", "过期计划", "现金", "权益"],
                                 [[r["book"], len([x for x in rows_buy if x["book"] == r["book"]]),
                                   len([x for x in rows_sell if x["book"] == r["book"]]),
                                   len([x for x in rows_expire if x["book"] == r["book"]]),
                                   report_mod._num(r["cash"]), report_mod._num(r["equity"])] for r in per_book])
                if per_book else "（无账本）")
             + (f"\n🔴 买卖冲突：{', '.join(conflicts)}" if conflicts else "")
             + f"\n买入合计约 {report_mod._num(need)} 元；报告：{f}")
    _emit("sheet", data, as_json, human)
    return 0 if not missing else 1


def cmd_report(opts: dict, as_json: bool) -> int:
    name, _ = _resolve_strategy_opt(opts, "report")
    book = _book(opts, name)
    date = str(opts.get("--date") or feeds.latest_trade_day()).replace("-", "")
    d = config.REPORT_DIR / book / date
    p = d / "操作单.md"
    j = d / "操作单.json"
    if not p.exists() and (d / "操作单_预演.md").exists():   # 只有预演单时读预演（并显式说明）
        p = d / "操作单_预演.md"
        j = d / "操作单_预演.json"
    if not p.exists():
        return _fail("report", "no_data", f"报告不存在：{p}（先跑 run --date {date}）", as_json, 1)
    text = p.read_text(encoding="utf-8")
    data = {"strategy": name, "book": book, "date": date, "markdown": str(p), "json": str(j),
            "mode": "realtime" if "_预演" in p.name else "close"}
    if as_json:
        data["payload"] = json.loads(j.read_text(encoding="utf-8")) if j.exists() else None
        _emit("report", data, as_json)
    else:
        print(text)
    return 0


def _backfill_signals(book: str, strat, days: int) -> dict:
    """把最近 N 个交易日的**买入边沿**补登进信号台账（物化一次、扫一遍，逐日切片）。

    为什么需要：eval 只评"已 run 并落台账"的信号 —— 系统刚上线时台账是空的，
    复盘灯色恒为灰（2026-10-09 实测：首次 eval 无样本）。参考系统用 `eval backfill` 解这个。
    """
    end = feeds.latest_trade_day()
    mat = feeds.materialize(strat, end)
    scan = sig_mod.run_signal_scan(strat, mat["bars"], mat["ind_sql"],
                                   config.WORK_DIR / book / end)
    tdays = feeds.trading_days(mat["bars"], end=feeds._iso(end))[-int(days):]
    total, hit_days, skipped = 0, [], 0
    for iso in tdays:
        d8 = iso.replace("-", "")
        cand = sig_mod.entry_candidates(scan["decisions"], d8)
        if not len(cand):
            continue
        px = feeds.day_frame(mat["bars"], d8, list(cand["ts_code"]))
        rows = []
        for r in cand.itertuples(index=False):
            hit = px.loc[px["ts_code"] == r.ts_code]
            rows.append({"ts_code": r.ts_code, "kind": "buy_candidate",
                         "payload": {"ts_code": r.ts_code, "source": "backfill",
                                     "raw_close": (float(hit.iloc[0]["raw_close"])
                                                   if len(hit) else None)}})
        # 🔴 C8（2026-10-21 实盘审查）：回填**只补缺失的 (ts_code, kind)**，绝不 DELETE ——
        #   修前走 `log_signals` 的"先删当日全部信号"路径 ⇒ 同日的真实 `exit_suggest` 消失、
        #   `buy_candidate` 的完整 payload（chg_pct/suggest_shares/stop_ref…）被降级成
        #   `{source:"backfill", raw_close}`，且 signals 表无审计副本 ⇒ 无留痕。
        n = store.log_signals(book, d8, rows, only_missing=True)
        skipped += len(rows) - n
        total += n
        if n:
            hit_days.append(d8)
    return {"days": len(tdays), "logged": total, "skipped_existing": skipped,
            "signal_days": hit_days, "bars": mat["bars"], "end": end}


def cmd_eval(opts: dict, as_json: bool) -> int:
    name, path = _resolve_strategy_opt(opts, "eval")
    book = _book(opts, name)
    from strategy.loader import load
    strat = load(path)
    window = int(opts.get("--window", 20))
    backfill = None
    if opts.get("--backfill"):
        backfill = _backfill_signals(book, strat, int(opts.get("--days", 60)))
        print(f"[backfill] 最近 {backfill[chr(39)+chr(39)] if False else backfill['days']} 个交易日"
              f"补登买入边沿 {backfill['logged']} 条（截至 {backfill['end']}）",
              file=sys.stderr if as_json else sys.stdout)
    # 复用最近一次 run 的 bars（覆盖不足则重新物化）
    latest = None
    wdir = config.WORK_DIR / book
    if wdir.exists():
        cands = sorted([d for d in wdir.iterdir() if d.is_dir()], reverse=True)
        for d in cands:
            b = d / "inputs" / "bars.day.parquet"
            if b.exists():
                latest = str(b)
                break
    if latest is None:
        mat = feeds.materialize(strat, feeds.latest_trade_day())
        latest = mat["bars"]
    res = review.evaluate(book, latest, window)
    res["backfill"] = backfill
    human = (f"复盘 {book}（窗口 {window} 日；灯色 {res['light']['color']}）：\n" +
             report_mod.table(["信号日", "候选", "已评", "次日胜率", "次日均值", "窗口均值"],
                              [[s["date"], s.get("n"), s.get("evaluated", "—"),
                                ("—" if s.get("win_d1") is None else f"{s['win_d1']*100:.0f}%"),
                                ("—" if s.get("avg_d1") is None else f"{s['avg_d1']*100:+.2f}%"),
                                ("—" if s.get("avg_dn") is None else f"{s['avg_dn']*100:+.2f}%")]
                               for s in res["by_date"]]) +
             f"\n灯色依据：{res['light'].get('reason') or json.dumps(res['light'], ensure_ascii=False)}")
    _emit("eval", res, as_json, human)
    return 0


_SIGNAL_KIND = {"buy_candidate": "买入候选", "exit_suggest": "退出建议"}


def _sig_brief(kind: str, p: dict) -> str:
    """一条信号的"当时建议"摘要（**历史上的一行** —— 历史条目必须连同"已失效"一起读）。"""
    if kind == "buy_candidate":
        parts = []
        if p.get("suggest_shares"):
            parts.append(f"{p['suggest_shares']} 股")
        if p.get("suggest_weight") is not None:
            parts.append(f"仓位 {float(p['suggest_weight']) * 100:.1f}%")
        if p.get("stop_ref"):
            parts.append(f"止损参考 {float(p['stop_ref']):.3f}")
        return "；".join(parts) or "—"
    return str(p.get("reason") or "—")


def cmd_signals(opts: dict, as_json: bool) -> int:
    """**信号清单 + 时效判定** —— 回答"现在有哪些信号 / 今天有没有信号"的**唯一入口**。

    🔴 为什么单开（2026-10-13 老板实测事故）：此前系统**没有"信号时效"口径**、也没有"取全部
    信号"的入口 ⇒ Agent 只能自己翻报告拼表，把**历史信号**（09-08 的 000723「建议 7700 股」、
    10-08 的 600026「建议 1300 股」）与**今日清点并列**，老板差点照旧信号下单。
    事实：**候选只在信号日之后的下一个交易日开盘有效**，其后过期 —— 该判定必须由系统给出，
    不能靠 Agent 自觉。

    口径（写死；**2026-10-21 C4 起锚在交易日历，不锚在数据水位**）：
      · `应到日` = 交易日历上「已收盘」的最近交易日（`feeds.calendar_due_day`）
      · `有效`   = 信号日 == 应到日（对应"下一个交易日开盘执行"）
      · `已执行` = 台账里有该标的、该方向、信号日之后的**成交**（事实，不是建议）
      · `已过期` = 其余；显示 **已过期 N 个交易日**（N = 日历上信号日之后走过的交易日数），
                   并标 ⛔ **不可作为下单依据**
      · **水位落后应到日 > 0** ⇒ 单独一条 🔴 判红提示（日更没跑完），且日历不可用时 **fail-closed**
        （rc=1：不许静默退回水位口径 —— 那会让 31 个交易日前的老候选报"有效"）
    缺省**只列有效信号**（历史只给计数）；历史明细只在 `--all` 下出现，且**不给裸的"建议 N 股"**。
    """
    book = None
    if opts.get("--strategy"):
        nm, _ = _resolve_strategy_opt(opts, "signals")
        book = _book(opts, nm)
    latest = feeds.latest_trade_day()
    today = feeds.today()
    # 🔴 C4（2026-10-21 实盘审查）：时效必须锚在**交易日历（墙钟）**，不许锚在库内水位。
    #   修前 `stale` 的上界是 `latest`（= biz 水位）⇒ 水位停住时日更不跑，`stale` 恒 0 ⇒
    #   实测 20260828 的候选在 31 个交易日后的 20261021 仍报"有效"（还带当时建议股数）。
    #   日历不可用 ⇒ **fail-closed rc=1**（绝不静默退回水位口径）。
    try:
        due = feeds.calendar_due_day()
        wl_lag = feeds.calendar_days_between(latest, due)
    except feeds.CalendarGuardError as e:
        return _fail("signals", "rejected",
                     f"交易日历不可用 ⇒ **判不了信号时效**（按口径不退回数据水位）：{e}", as_json, 1)
    raw = store.all_signals(book, int(opts.get("--days", 90)))
    fills_cache: dict = {}
    items: list = []
    for s in raw:
        st = s["strategy"]
        if st not in fills_cache:
            fills_cache[st] = store.fills_since(st, "1990-01-01")
        want = "buy" if s["kind"] == "buy_candidate" else "sell"
        executed = any(f["ts_code"] == s["ts_code"] and f["side"] == want and f["date"] >= s["date"]
                       for f in fills_cache[st])
        stale = int(feeds.calendar_days_between(s["date"], due))
        status = ("已执行" if executed
                  else ("有效（待下一交易日开盘执行）" if stale == 0
                        else f"⛔ 已过期 {stale} 个交易日"))
        items.append({**s, "kind_cn": _SIGNAL_KIND.get(s["kind"], s["kind"]),
                      "brief": _sig_brief(s["kind"], s["payload"]),
                      "status": status, "stale_days": stale, "executed": executed,
                      "actionable": (not executed) and stale == 0})
    valid = [x for x in items if x["actionable"]]
    stale_items = [x for x in items if not x["actionable"]]
    show_all = bool(opts.get("--all"))
    show_stale = stale_items if show_all else []

    head = (f"=== 信号清单 · 应到日（日历）= {due} · 库内水位 = {latest}（今天 {today}）===")
    lines = [head]
    if wl_lag > 0:
        lines.append(f"🔴 **数据水位落后应到日 {due} 共 {wl_lag} 个交易日**（库内水位 {latest}）——"
                     f"日更没跑完：下面的『有效信号』是按**日历**判的（水位日期本身已过期），"
                     f"先补日更再 `python -m live run --all`。")
    if today > latest:
        lines.append(f"⚠ 今天（{today}）的正式信号要等 17:30 日更后 `python -m live run --all`；"
                     f"盘中要先用 `python -m live run --strategy X --realtime`（预演口径）。")
    lines.append(f"有效信号（待下一交易日开盘执行）：**{len(valid)} 条**")
    if valid:
        lines.append(report_mod.table(
            ["账本", "信号日", "标的", "类型", "当时建议"],
            [[x["strategy"], x["date"], x["ts_code"], x["kind_cn"], x["brief"]] for x in valid]))
    else:
        lines.append("（无 —— 没有待执行的买入候选/退出建议）")
    if stale_items:
        lines.append(f"另有历史信号 {len(stale_items)} 条（已过期/已执行）："
                     + ("明细见下；" if show_all else "缺省不列，加 `--all` 看明细；")
                     + "⛔ **历史信号不可作为下单依据**（候选只在信号日次一交易日开盘有效）")
    if show_stale:
        lines.append("")
        lines.append(report_mod.table(
            ["账本", "信号日", "标的", "类型", "当时建议（**已失效**）", "状态"],
            [[x["strategy"], x["date"], x["ts_code"], x["kind_cn"], x["brief"], x["status"]]
             for x in show_stale]))
    data = {"target_latest": latest, "today": today, "due": due,
            "waterline_lag_days": wl_lag, "waterline_ok": wl_lag == 0,
            "days": int(opts.get("--days", 90)),
            "n_total": len(items), "n_valid": len(valid), "n_stale": len(stale_items),
            "valid": valid, "stale": show_stale,
            "note": "时效按**交易日历**判（信号日 → 应到日之间走过的交易日数）：0 = 待下一交易日开盘执行，"
                    ">0 = 已过期、不可作为下单依据；与库内数据水位无关（水位落后会被单独判红）"}
    _emit("signals", data, as_json, "\n".join(lines))
    return 0


def cmd_logs(opts: dict, as_json: bool) -> int:
    book = None
    if opts.get("--strategy"):
        nm, _ = _resolve_strategy_opt(opts, "logs")
        book = _book(opts, nm)
    rows = store.recent_runs(book, int(opts.get("--limit", 30)))
    human = report_mod.table(["策略", "日期", "结论", "候选", "退出建议", "持仓", "耗时", "生成时间"],
                             [[r["strategy"], r["date"], r["verdict"],
                               r["summary"].get("candidates", "—"),
                               r["summary"].get("exit_suggests", "—"),
                               r["summary"].get("positions", "—"),
                               f"{r['seconds']:.1f}s", r["created_at"]] for r in rows]) if rows else "（无运行记录）"
    _emit("logs", {"runs": rows}, as_json, human)
    return 0


def _ledger_checks(add) -> None:
    """台账/注册表的**策略来源**自检（C2③ + C3 相对路径）—— **只报告，不自动改台账**。

    为什么必须有（2026-10-21 实盘审查 C2）：现网 `registry.json` 的 `b2_lowvol` / `b2_csi800`
    都指向**冻结副本**（10-01 版），`accounts` 里两行同理 ⇒ 裸名 run 长期跑旧口径，
    而报告印"未钉版"。这类污染**没有任何判据会红**；本函数把它变成 doctor 的红项。
    判据（写死）：
      · 注册表指向副本 ⇒ **红**（裸名 run 会跑副本），给 `freeze --unpin` 修法；
      · 台账文件不存在 ⇒ **红**；相对路径 ⇒ ⚠（已按库根解析，但记录本身不规范）；
      · 台账指向副本：源 sha ≠ 钉版 sha ⇒ **红**（实盘跑的是旧口径）；同源 ⇒ ⚠（提示可回源）。
    """
    for name, p in sorted(config.load_registry().items()):
        man = manifest_of_path(p)
        if man is None:
            continue
        add(f"注册表 {name}", False,
            f"指向**钉版副本** `{p}`（源 {(man or {}).get('source')}）⇒ 裸名 run 会跑副本，"
            f"报告却印『未钉版』。修法：`python -m live freeze --unpin --account "
            f"{(man or {}).get('book') or name}`", level="fail")
    for a in store.list_accounts():
        book = str(a["strategy"])
        raw = a.get("strategy_file")
        if not raw:
            add(f"台账来源 {book}", False,
                "accounts.strategy_file 为空（run --all 无法复现来源；`live init` 或不带 --frozen "
                "跑一次 `live run` 即会记录）", level="warn")
            continue
        rel = not Path(str(raw)).is_absolute()
        p = _resolve_book_path(str(raw))
        if not p or not Path(p).exists():
            add(f"台账来源 {book}", False,
                f"文件不存在：{raw}" + ("（**相对路径**）" if rel else "")
                + " ⇒ 该账本 run --all 必失败。修法：先确认策略文件实际位置，"
                  "再用 `live freeze --unpin`/手工 SQL 把 accounts.strategy_file 改对",
                level="fail")
            continue
        man = manifest_of_path(p)
        if man is not None:
            src = man.get("source")
            src_sha = _file_sha(src) if src else None
            stale = bool(src_sha and man.get("sha256") and src_sha != man.get("sha256"))
            add(f"台账来源 {book}", not stale,
                f"指向**钉版副本** `{p}`（钉版 sha {str(man.get('sha256'))[:12]}… / 源 `{src}` "
                f"sha {(src_sha or '—')[:12]}…）"
                + ("；🔴 **源文件已变 ⇒ 实盘跑的是旧口径**。修法：跟进源就 "
                   f"`live freeze --strategy {src}` 重钉；回源就 "
                   f"`live freeze --unpin --account {book}`（台账列仍指向副本时按它打印的 SQL 由人改）"
                   if stale else "；与源同源，但副本会被长期沿用（源后续改动不会自动进来）"),
                level="fail" if stale else "warn")
            continue
        add(f"台账来源 {book}", not rel,
            f"`{p}`" + (f"（记录是**相对路径** `{raw}`，已按库根解析；建议改成绝对路径）" if rel else ""),
            level="warn" if rel else "fail")


def cmd_doctor(opts: dict, as_json: bool) -> int:
    """自检：水位（含日历应到日）/ 除权事件表 / 策略可加载 / 台账来源（钉版污染·相对路径）。"""
    checks: list[dict] = []

    def add(name: str, ok: bool, detail: str, level: str = "fail"):
        checks.append({"check": name, "ok": bool(ok), "detail": detail, "level": level})

    try:
        biz = feeds.latest_trade_day()
        ind = feeds.ind_latest_day()
        # 🔴 C4：水位判据要跟**日更应到什么日**比，而不是"有个水位就算 ✓"（修前恒 ok=True）
        try:
            due = feeds.calendar_due_day()
            lag = feeds.calendar_days_between(biz, due)
        except feeds.CalendarGuardError as e:
            due, lag = None, None
            add("交易日历", False, f"{e}（日历过期 ⇒ 时效/应到日都判不了）")
        if lag is not None:
            add("水位 biz.day_adj", lag == 0,
                f"最新交易日 {biz} / 应到日（日历）{due}"
                + ("" if lag == 0 else f"；🔴 **落后 {lag} 个交易日**（日更没跑完：先跑日更十步）"))
        add("水位 ind_day", ind >= biz, f"ind={ind} / biz={biz}"
            + ("" if ind >= biz else "（指标未跟上：build-ind 未跑）"))
    except Exception as e:                            # noqa: BLE001
        add("水位", False, f"{type(e).__name__}: {e}")

    # 除权事件表（recon 结论：引擎侧 ca.rs **无守门、缺失静默降级** ⇒ 实盘必须自己判）
    try:
        import duckdb as _dd
        xdir = config.FACT_ROOT / "xdxr"
        files = sorted(xdir.glob("*.parquet"))
        add("除权事件表 fact/xdxr（旧名 parquet_v2/xdxr）", bool(files),
            f"{len(files)} 个年文件：{[f.name for f in files[-3:]]}")
        if files:
            mx = _dd.connect().execute(
                f"SELECT max(ex_date) FROM read_parquet('{files[-1].as_posix()}')").fetchone()[0]
            biz_d = feeds.latest_trade_day()
            add("除权事件表覆盖", str(mx) >= biz_d,
                f"{files[-1].name} 最新 ex_date={mx} / 最新交易日={biz_d}"
                + ("" if str(mx) >= biz_d else "（事件表落后：③ 复权因子xdxr.py 可能没跑）"))
            age = (time.time() - files[-1].stat().st_mtime) / 86400.0
            add("除权落地活跃度", age <= 30, f"最新年文件 mtime {age:.1f} 天前", level="warn")
    except Exception as e:                            # noqa: BLE001
        add("除权事件表", False, f"{type(e).__name__}: {e}")

    if opts.get("--strategy"):
        try:
            name, path = _resolve_strategy_opt(opts, "doctor")
            book = _book(opts, name)
            from strategy.loader import load
            strat = load(path)
            add("策略可加载", True, f"{name}（sha256 {strat.sha256[:12]}…，"
                                f"fin_sql={strat.config.get('fin_sql')}，universe={strat.config.get('universe')}）")
            add("策略 manage", strat.manage is not None,
                "有 manage(ctx)（退出建议走策略原生口径）" if strat.manage is not None
                else "无 manage（本策略不出退出建议）", level="warn")
            pos = store.positions(book)               # 卖出超过持仓会抛错
            add("台账一致", True, f"持仓 {len(pos)} 只，成交 {len(store.fills(book))} 笔")
            uni = strat.config.get("universe") or []
            pools = [str(u).split(":", 1)[1] for u in (uni if isinstance(uni, list) else [uni])
                     if str(u).startswith("pool:")]
            if pools:
                import duckdb as _dd2
                con = _dd2.connect(":memory:")
                try:
                    config.lake_attach(con, config.POOL_KEY, alias="pool")
                    lit = ",".join("'" + q.replace("'", "''") + "'" for q in pools)
                    rows = con.execute(
                        "SELECT pool, max(COALESCE(CAST(valid_to AS VARCHAR), '9999-12-31')) "
                        f"FROM pool.pool_members WHERE pool IN ({lit}) GROUP BY 1").fetchall()
                finally:
                    con.close()
                biz_d = feeds.latest_trade_day()
                for pool, mx in rows:
                    mx8 = str(mx).replace("-", "")   # 池库是 DATE（2026-10-31）、水位是 YYYYMMDD —— 必须先归一
                    add(f"池覆盖 {pool}", mx8 >= biz_d,
                        f"成分区间末端 {mx} / 最新交易日 {biz_d}"
                        # 池命令只在 Rust 侧 `strategy.exe pool`（DEF-20261110-16）；
                        # `python -m strategy pool …` 不存在，别再指向它。
                        + ("" if mx8 >= biz_d else
                           f"（池未刷新：{_strategy_exe()} pool refresh）"))
            acct = store.get_account(book)
            add("账户存在", acct is not None, json.dumps(acct, ensure_ascii=False) if acct else "未初始化（先 live init）")
        except Exception as e:                        # noqa: BLE001
            add("策略/台账", False, f"{type(e).__name__}: {e}")

    # 🔴 C2③ + C3：台账/注册表的**策略来源**（钉版污染 / 相对路径）—— 只报告，不自动改台账
    try:
        _ledger_checks(add)
    except Exception as e:                            # noqa: BLE001
        add("台账来源自检", False, f"{type(e).__name__}: {e}")

    bad = [c for c in checks if not c["ok"] and c["level"] == "fail"]
    human = report_mod.table(["检查", "结论", "明细"],
                             [[c["check"], "✓" if c["ok"] else ("✗" if c["level"] == "fail" else "⚠"),
                               c["detail"]] for c in checks])
    _emit("doctor", {"checks": checks, "verdict": "PASS" if not bad else "FAIL"}, as_json,
          f"{human}\n==> {'PASS' if not bad else 'FAIL'}（硬失败 %d 条）" % len(bad))
    return 0 if not bad else 1


# ---------------------------------------------------------------- 入口

def _harden_output() -> None:
    """输出编码兜底：中文 Windows 控制台（cp936）下，**消息含非 GBK 字符**（⇒ / ⚠ / emoji）
    会让 `print` 抛 `UnicodeEncodeError` ⇒ 消息丢失 **且退出码变 1**（2026-10-13 实测：
    `positions --strategy b2_csi800` 的 fail-closed 消息含 `⇒`，`_fail` 二次崩溃）。
    这里统一把不可编码字符降级为 `?` —— **保住退出码与消息主体**（不改 encoding，
    消费者的解码假设不变；Rust 侧 `md_tools` 一直是 UTF-8）。
    """
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(errors="replace")
        except (AttributeError, ValueError, OSError):        # 非 TextIOWrapper（嵌入式调用）
            pass


def main(argv: list[str] | None = None) -> int:
    _harden_output()
    argv = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in argv
    cmd = argv[0] if argv else ""
    try:
        cmd, opts, _given = parse(argv)
        as_json = bool(opts.get("--json"))
        fn = {"init": cmd_init, "strategies": cmd_strategies, "positions": cmd_positions,
              "daily": cmd_daily, "freeze": cmd_freeze, "sheet": cmd_sheet, "reconcile": cmd_reconcile, "undo": cmd_undo,
              "snapshot": cmd_snapshot, "watch": cmd_watch, "market": cmd_market, "news": cmd_news,
              "run": cmd_run, "report": cmd_report, "eval": cmd_eval, "logs": cmd_logs,
              "signals": cmd_signals, "doctor": cmd_doctor}
        if cmd in ("buy", "sell"):
            return cmd_fill(opts, cmd, as_json)
        if cmd == "cash":
            return cmd_cash(opts, as_json)
        return fn[cmd](opts, as_json)
    except SystemExit:
        raise
    except BadArgs as e:
        return _fail(cmd, "bad_args", str(e), as_json, 2)
    except FileNotFoundError as e:
        return _fail(cmd, "bad_args", str(e), as_json, 2)
    except ValueError as e:
        return _fail(cmd, "rejected", str(e), as_json, 1)
    except Exception as e:                            # noqa: BLE001
        import traceback
        traceback.print_exc()
        return _fail(cmd, "error", f"{type(e).__name__}: {e}", as_json, 3)


# ---------------------------------------------------------------- 实时快照 / 盘中监测（二期）

def _resolve_codes(strat, book: str, scope: str, date: str, limit: int = 0) -> list:
    """快照标的集：held（台账持仓）/ pool（**策略池当日成分**）/ all（并集）。

    🔴 2026-10-12 修（实测驱动）：pool 原先走 `bars_start~date` 的**区间并集**（实测 1004 码），
    而当日真成分只有 456 ⇒ 两个后果：① 快照取数多拉 2.2 倍（994 请求 / 200.7s）；
    ② 注入行的 `in_universe` 被整片标 TRUE（实测 994/994，报告还写"非当日池成分 0 行"）
    ⇒ **成分闸在盘中那天等于被摘掉**（同区间量化：无闸 345 条买入边沿 vs 有闸 149 条）。
    现改为按**目标日**解析（start=end=date ⇒ 区间重叠即当日成分）。
    """
    codes: list = []
    if scope in ("held", "all"):
        codes += [p["ts_code"] for p in store.positions(book)]
    if scope in ("pool", "all"):
        from strategy.errors import BadArgs as _BadArgs
        from strategy.universe import resolve as _resolve
        uni = strat.config.get("universe") or []
        d8 = str(date).replace("-", "")
        try:
            r = _resolve(uni, d8, d8, daily=False)          # 同日区间 = 逐日成分
        except _BadArgs as e:
            raise ValueError(
                f"池解析为空（{e}）—— 池未刷新或区间不覆盖 {d8}："
                f"先 {_strategy_exe()} pool refresh") from e
        codes += list(r.get("codes") or [])
    out = sorted(set(codes))
    return out[:int(limit)] if limit else out


def cmd_snapshot(opts: dict, as_json: bool) -> int:
    """拉当天 1min → 当天日线 partial bar → 落盘 + 台账（二期：17:30 前也能有"今天"）。"""
    from . import quotes
    name, path = _resolve_strategy_opt(opts, "snapshot")
    book = _book(opts, name)
    from strategy.loader import load
    strat = load(path)
    date = str(opts.get("--date") or feeds.today()).replace("-", "")
    scope = str(opts.get("--scope") or "held")
    if scope not in ("held", "pool", "all"):
        raise BadArgs(f"--scope 须为 held|pool|all，得到 {scope!r}")
    codes = _resolve_codes(strat, book, scope, date, int(opts.get("--limit", 0)))
    if not codes:
        return _fail("snapshot", "no_data", f"标的集为空（scope={scope}；持仓/池都空？）", as_json, 1)

    if not as_json:
        # 批量口径随通道变：期货走新浪 nf_（`quotes_fut.BATCH`），A 股走腾讯（`quotes.BATCH`）
        from . import quotes_fut
        _b = quotes_fut.BATCH if all(quotes_fut.is_fut_symbol(c) for c in codes) else quotes.BATCH
        _ch = "新浪 nf_（期货）" if _b == quotes_fut.BATCH else "腾讯（A 股）"
        sys.stderr.write(f"  快照取数（{_ch}，批量 {_b}/请求，{len(codes)} 只）…\n")
    res = quotes.fetch_day_bars(codes, date)
    if not res["bars"]:
        return _fail("snapshot", "no_data",
                     f"全部 {len(codes)} 只都没取到 {date} 数据（通道挂了？停牌？）", as_json, 1)
    p = quotes.save_snapshot(res)
    store.log_snapshot(book, date, scope, len(res["bars"]), len(res["missing"]), p, res["sources"],
                       partial=res.get("partial"), as_of=res.get("as_of"))
    cov = len(res["bars"]) / len(codes)
    data = {"strategy": name, "book": book, "date": date, "scope": scope,
            "partial": res.get("partial"), "as_of": res.get("as_of"),
            "n_codes": len(codes), "fetched": len(res["bars"]), "missing": res["missing"][:50],
            "n_missing": len(res["missing"]), "coverage": round(cov, 4),
            "sources": {k: sum(1 for v in res["sources"].values() if v == k)
                        for k in set(res["sources"].values())},
            "path": p, "fetched_at": res["fetched_at"],
            "sample": {k: res["bars"][k] for k in list(res["bars"])[:5]}}
    human = (f"快照 {book} @ {date}（scope={scope}）：取到 {len(res['bars'])}/{len(codes)}"
             f"（覆盖 {cov*100:.1f}%），通道={res.get('channel')}（{res.get('requests')} 次请求）\n"
             f"缺 {len(res['missing'])} 只（停牌/源空返回/码不匹配）；截至 {res.get('as_of') or '—'}；快照：{p}\n"
             + report_mod.table(["代码", "开", "高", "低", "收", "成交额(亿)", "快照时间", "源"],
                                [[c, _px(b["raw_open"]), _px(b["raw_high"]), _px(b["raw_low"]),
                                  _px(b["raw_close"]),
                                  "—" if b.get("amount") is None else f"{b['amount']/1e8:.2f}",
                                  b.get("quote_ts") or "—", b.get("source")]
                                 for c, b in list(res["bars"].items())[:10]]))
    _emit("snapshot", data, as_json, human)
    return 0


def cmd_watch(opts: dict, as_json: bool) -> int:
    """盘中/盘后监测：快照 + 持仓风控读数 + 未检测项（**不改台账、不出决策**）。"""
    from . import quotes
    name, path = _resolve_strategy_opt(opts, "watch")
    book = _book(opts, name)
    from strategy.loader import load
    strat = load(path)
    date = str(opts.get("--date") or feeds.today()).replace("-", "")
    scope = str(opts.get("--scope") or "all")
    codes = _resolve_codes(strat, book, scope, date, int(opts.get("--limit", 0)))
    if not codes:
        return _fail("watch", "no_data", f"标的集为空（scope={scope}）", as_json, 1)
    res = quotes.fetch_day_bars(codes, date)
    if not res["bars"]:
        return _fail("watch", "no_data", f"全部 {len(codes)} 只都没取到 {date} 数据", as_json, 1)
    p = quotes.save_snapshot(res)
    store.log_snapshot(book, date, scope, len(res["bars"]), len(res["missing"]), p, res["sources"])

    p_ = strat.params or {}
    stop_pct = float(p_.get("stop_loss", -0.10))
    base = feeds.last_raw_close(list(res["bars"]))
    rows, alerts = [], []
    for h in store.positions(book):
        c = h["ts_code"]
        b = res["bars"].get(c)
        if not b:
            rows.append([c, "—", "—", "—", "—", "**无快照**（停牌/源缺）"])
            continue
        px = b["raw_close"]
        pnl = px / h["entry_price"] - 1.0 if h["entry_price"] else None
        chg = (px / base[c] - 1.0) if base.get(c) else None
        stop_line = h["entry_price"] * (1.0 + stop_pct)
        flag = ""
        if px <= stop_line:
            flag = f"⚠ 已破止损参考线 {stop_line:.3f}（策略为**收盘确认**，盘中仅提示）"
            alerts.append(f"{c} 现价 {px:.3f} ≤ 止损参考 {stop_line:.3f}")
        rows.append([c, f"{px:.3f}", _pct_plain(chg), _pct_plain(pnl), f"{stop_line:.3f}", flag or "持有"])
    md = [f"# {book} — 盘中/盘后快照（{date} {res['fetched_at'][-5:]}）", "",
          f"> **快照非决策**：数据源 = 批量快照通道（{res.get('channel')}；腾讯 qt.gtimg.cn，"
          f"mootdx 主源可选），{len(res['bars'])}/{len(codes)} 只（缺 {len(res['missing'])}）；"
          f"**成交额 = 快照真实值**、截至 {res.get('as_of') or '—'}；除权除息/停牌可成交性未建模。", "",
          "## 持仓", "",
          report_mod.table(["代码", "现价(原始)", "较昨收", "浮动盈亏", "止损参考线", "提示"], rows) or "（空仓）",
          ""]
    if alerts:
        md += ["> 🔴 " + "；".join(alerts), ""]
    md += [f"## 标的池快照（前 15 只 / 共 {len(res['bars'])}）", "",
           report_mod.table(["代码", "现价", "较昨收"],
                            [[c, f"{b['raw_close']:.3f}",
                              _pct_plain((b["raw_close"] / base[c] - 1.0) if base.get(c) else None)]
                             for c, b in list(res["bars"].items())[:15]]), ""]
    out = config.REPORT_DIR / book / date
    out.mkdir(parents=True, exist_ok=True)
    f = out / f"盘中快照_{res['fetched_at'][-5:].replace(':', '')}.md"
    tmp = f.with_suffix(".md.tmp")
    tmp.write_text("\n".join(md), encoding="utf-8")
    import os as _os
    _os.replace(tmp, f)

    data = {"strategy": name, "book": book, "date": date, "scope": scope,
            "fetched": len(res["bars"]), "n_codes": len(codes), "n_missing": len(res["missing"]),
            "positions": rows, "alerts": alerts, "snapshot": p, "report": str(f),
            "not_checked": ["指标库当日值（17:30 后才有）",
                            "涨跌停/停牌可成交性"]}
    human = (f"=== {book} 盘中/盘后快照 @ {date}（取到 {len(res['bars'])}/{len(codes)}）===\n"
             + (report_mod.table(["代码", "现价", "较昨收", "浮动盈亏", "止损参考线", "提示"], rows)
                if rows else "（空仓）")
             + (f"\n🔴 {'；'.join(alerts)}" if alerts else "")
             + f"\n报告：{f}")
    _emit("watch", data, as_json, human)
    return 0


def cmd_news(opts: dict, as_json: bool) -> int:
    """**消息面**：读快讯事实层 → 按**持仓**两级关联（精确 symbols / 文本命中）→ 一次给全。

    为什么要有它（2026-10-13 老板点名）：`live market` 只给行情面，Agent 对"今天出了什么消息、
    有没有影响持仓的事件"**零感知**。事实层由 `scripts\\v2\\落地\\快讯日更.py` 产出（三源）。
    缺省关联**全部已登记账本的持仓并集**；`--strategy` 可只看单账本。
    """
    days = int(opts.get("--days") or 1)
    codes: list[str] = []
    books: list[str] = []
    try:
        for nm in (config.load_registry() or {}):
            try:
                b = _book(opts, nm)
                books.append(b)
                for p in store.positions(b):
                    codes.append(p["ts_code"])
            except Exception:                                  # noqa: BLE001
                continue
    except Exception:                                          # noqa: BLE001
        pass
    codes = sorted(set(codes))
    d = news.digest(days=days, codes=codes)
    if not d.get("ok"):
        return _fail("news", "no_data", d.get("note") or "无消息面数据", as_json, 1)
    d["books"] = books
    d["watch_codes"] = codes
    d["n_watch"] = len(codes)
    _emit("news", d, as_json, news.render(d))
    return 0


def cmd_market(opts: dict, as_json: bool) -> int:
    """**市场状态一站式**：一次调用给出全景（水位 / 宽度 / 判读 / 指数 / 行业 / 量能 / 两融）。

    为什么要有它（2026-10-13 实测驱动）：生产模式 Agent 被问"现在的A股状态"时，
    用 **26 次 `run_code`** 逐项探查（每次写 Python + duckdb 冷启动）⇒ 那一轮 **469.5 秒**。
    本命令一次给全，实测 **~1.1 秒**；`--date` 可回看历史某日（缺省 = 最新交易日）。
    """
    m = market.snapshot(opts.get("--date") or None)
    if not m.get("ok"):
        return _fail("market", "no_data", m.get("note") or "取数失败", as_json, 1)
    _emit("market", m, as_json, market.render(m))
    return 0


def _pct_plain(x) -> str:
    return "—" if x is None else f"{float(x)*100:+.2f}%"


def _px(x) -> str:
    """价格打印（快照的开/高/低在停牌等情况下可为 None —— 不打印 'nan'）。"""
    return "—" if x is None else f"{float(x):.3f}"
