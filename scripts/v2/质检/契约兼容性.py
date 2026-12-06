# -*- coding: utf-8 -*-
r"""契约兼容性门禁（2026-10-04 新增，AGENTS.md 契约冻结约定的机器判据）

**冻结三样**（正本 .agents\docs\契约冻结清单.md）：
  A 机器接口：CLI envelope schema=1 + 退出码 0/1/2/3 语义
  B 挂载层  ：lakedb.CONTRACT_VERSION + LAKES 键集
  C 语义契约：业务层双视图列 / 池区间制时点列 / 加密目标方向标记

**判据「只许加不许改」**：冻结项必须**存在且语义不变**；允许新增（列/表/库/子命令）。
任一冻结项消失、或版本号与期望不符 ⇒ FAIL(rc=1)。

为什么需要它（2026-10-04 迁 E 盘复盘）：16 天 242 次提交里 **49.6% 动了数据库层**，
而"接口稳定"靠的一直是**人的记性**。本域把不可变量显式化，让"悄悄改语义"变成一次红灯。

**2026-10-23 修订（缺陷单 20261020-02 / 20261016-01）** —— A 项换探针：
  旧判据把 `md_tools status --json` 的**退出码**当"二进制存活"的证据，而 status 的规范语义是
  「有 stale/missing ⇒ rc=1」（CLI接口规范 §4；`status.rs` 里 stale 时**先打合法 envelope 再 exit(1)**）
  ⇒ 任一数据域落后一天，本域就假红，而 CLI 一点没坏。**数据新鲜度与 CLI 契约是正交的两件事**，
  同域借证据 = 假红（假红会训练人忽略门禁，与漏报同罪）。
  现在：A1 `help --json`（Rust 侧只读 `SUBCOMMANDS` 常量表，**不打开任何 lake**）守"存活 + envelope 契约"；
  A2 `status --json` 只核 **envelope 形状**、**明确不看 rc**；A5 新增**流路由判据**（缺陷单 20261016-01：
  人读视图 → stderr / `--json` envelope → stdout 末行，正本 CLI接口规范 §1.1）。
  ⚠️ **不是**"任何 rc 都放行"（那是放宽判据）：A1 仍要求 **rc=0**，envelope 的三条形状断言一条没减。

用法：python scripts\v2\质检\契约兼容性.py [--json] [--self-test]
  --self-test  自检 12 例（纯函数 + 假二进制夹具；**不联网、不看数据新鲜度**）
               为什么自带自检：本域的 A 项判据曾经"改回旧样子而没人发现"（缺陷单 20261020-02），
               自检里第 ⑥⑨ 例就是那条回退的警报器；登记在 `门禁.py`「判据自检（汇总）」域
               （`判据自检.py::TARGETS`）⇒ **每次跑门禁都会真跑**（`自检覆盖.py` 互锁）。
退出码：0 通过 / 1 失败 / 2 bad_args
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = Path(r"E:\A-data")
PY = r"E:\A-data\.venv\Scripts\python.exe"
MD = ROOT / "scripts" / "md_tools" / "target" / "release" / "md_tools.exe"

# ---------------------------------------------------------------- 冻结项
# 改这些常量的**唯一正当理由**是：「契约确实要变」——此时必须同步
# ① 本文件 EXPECT_VERSION ② lakedb.CONTRACT_VERSION ③ .agents\docs\契约冻结清单.md
# 三处一起改，git diff 会替审阅者把这次"故意的破坏"标出来。
EXPECT_VERSION = "1.0"
# 允许加，不许减（2026-10-05 加 `ann`：公告域成为第 7 个在役库，消费方按这些列编程）
#                （2026-10-12 加 `rep`；2026-10-13 加 `fut`：期货域第 9 个在役库）
#                （2026-12-05 加 `tradfi`：TradFi 永续第 10 个在役库，独立域；只加不减）
FROZEN_LAKE_KEYS = {"biz", "fin", "idx", "pools", "ind", "crypto", "bt", "ann", "rep", "fut",
                    "tradfi"}
FROZEN_COLS = {
    ("biz", "minute_1_adj"): ["ts_code", "trade_time", "open", "high", "low", "close", "vol", "amount"],
    ("biz", "day_adj"): ["ts_code", "trade_date", "open", "high", "low", "close", "vol", "amount"],
    ("pools", "pool_members"): ["pool", "ts_code", "valid_from", "valid_to"],
    ("crypto", "kline"): ["symbol", "freq", "ts", "open", "high", "low", "close", "volume"],
    # 公告域：只冻**消费方编程所依赖的列**（ann_date 取源分组日、pub_date 是上传时刻日 ——
    # 两者可跨零点，2026-10-05 实测 245 条；下游按日聚合一律用 ann_date）。
    ("ann", "ann_master"): ["ann_id", "ts_code", "sec_code", "sec_name", "ann_date", "ann_time",
                            "pub_date", "ann_ts_ms", "title", "pdf_url", "src", "fetched_at"],
    # 期货域（2026-10-13）：`trading_day` 是**必须**冻结的列 —— 夜盘 bar 归下一交易日，
    # 消费方一律按 trading_day 聚合，**不许**按 ts 的自然日切（那是本域最贵的一个坑）。
    ("fut", "fut_kline"): ["symbol", "freq", "ts", "trading_day", "open", "high", "low",
                           "close", "volume", "open_interest"],
}
FROZEN_MARKERS = [
    ("apps/strategy_rs/src/input.rs", "reduce_only",
     "加密可选项 v4：平仓单只允许平反向持仓（C-2 事故的契约化）"),
    ("apps/strategy/runner.py", "allow_short",
     "加密目标方向协议 {-1,0,1}；A 股不支持（值域校验收在 runner）"),
]


def rc_json(cmd, timeout=180):
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout)
    return p.returncode, (p.stdout or ""), (p.stderr or "")


def last_json(s):
    for ln in reversed((s or "").splitlines()):
        if ln.strip().startswith("{"):
            try:
                return json.loads(ln)
            except Exception:
                pass
    return None


def rc_json_safe(cmd, timeout=180):
    """`rc_json` 的 fail-closed 版：二进制缺失 / 不可执行 / 超时 ⇒ 返回 err，**不抛异常**。

    为什么要它（2026-10-23 缺陷单 20261020-02）：探针必须能区分「二进制坏了」（= 假绿风险）
    与「数据落后」（= 假红风险）。二进制根本跑不起来时，裸 `subprocess.run` 会抛
    FileNotFoundError/TimeoutExpired ⇒ 脚本以 traceback 退出，读的人分不清是判据红了还是脚本崩了。
    这里统一收成 `(None, "", "", 原因)`，由调用方判红。
    """
    try:
        rc, so, se = rc_json(cmd, timeout=timeout)
        return rc, so, se, ""
    except Exception as ex:  # FileNotFoundError / PermissionError / TimeoutExpired / OSError
        return None, "", "", "%s: %s" % (type(ex).__name__, str(ex)[:120])


def envelope_verdict(rc, so, se, require_ok=False):
    """判一次 CLI 调用的 **envelope 契约**（CLI接口规范 §1）—— 纯函数：不碰进程、不看数据。

    返回 `(ok, 说明)`。口径（§1 逐字段一致）：
      · envelope 必须在 **stdout 末行**（逐行解析取最后一个 `{` 开头的行）—— 人读视图在 stderr，不许混流；
      · `schema == 1`；
      · `ok` 必须是**布尔**；`ok=false` 必须带 `error.code`；
      · `require_ok=True` 时还要求 `ok == true` —— 只给「失败即契约违约」的探针用
        （`help` 不读数据，它给 `ok=false` 只能是 CLI 坏了）；`status` **不用**它：
        status 可能因内部错误/库锁给 `ok=false`，那是**环境故障**，不该记成 envelope 违约。

    ⚠️ **本函数故意不看 rc**：rc 是**业务语义**（§2/§4：stale / 库锁 / 部分失败都会让它非 0），
    拿它当「CLI 活着」的证据就是把两个正交的域绑死 —— 那正是缺陷单 20261020-02 的根因。
    纯函数还有第二个用处：负例可以**脱离真二进制**复跑（喂 (rc, stdout, stderr) 三元组即可）。
    """
    j = last_json(so)
    if j is None:
        return False, ("stdout 末行不是 envelope（rc=%s / stdout %d 字符 / stderr %d 字符 / "
                       "stdout 首 60 字符 %r）—— 人读视图走 stderr，`--json` 的 envelope 必须在 stdout"
                       % (rc, len(so or ""), len(se or ""), (so or "")[:60]))
    if j.get("schema") != 1:
        return False, "envelope schema 不是 1（实得 %r）" % (j.get("schema"),)
    okv = j.get("ok")
    if not isinstance(okv, bool):
        return False, "envelope 的 ok 不是布尔（实得 %r）" % (okv,)
    if require_ok and not okv:
        return False, "envelope ok 不是 true（实得 %r）" % (okv,)
    if not okv:
        e = j.get("error")
        if not (isinstance(e, dict) and e.get("code")):
            return False, "envelope ok=false 但缺 error.code（§1 失败信封不合契约）"
        return True, "envelope schema=1 / ok=false(%s)" % e.get("code")
    return True, "envelope schema=1 / ok=true"


# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("契约兼容性")
_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）


def _self_test() -> int:
    r"""自检（**12 例**）：6 例纯函数 + 4 例假二进制 + 2 例伴生断言。**不联网、不读业务数据**。

    为什么是这两类而不是"跑一遍真 md_tools"（2026-10-23 定，缺陷单 20261020-02 / 20261016-01）：
      · 真跑依赖磁盘上的制品与数据新鲜度 ⇒ 自检会随环境飘，飘久了就被当成噪音；
      · "判据会不会红"本质只需要两件事：**纯函数口径** 与 **同一段判据逻辑喂坏输入**。
        ⇒ 夹具做成假 `md_tools`（`.cmd`，Windows 上 `CreateProcess` 可直接执行，2026-10-23 实测）。

    每条断言都写清"**改哪行会让它红**"（自证能红，不做"我宣称它有用"）：

      ①②③④ 纯函数四种坏 envelope         —— 删掉 `envelope_verdict` 的任一分支即红
      ⑤     纯函数正例                     —— 判据写成"永远红"即红
      ⑥     **stale 形态：rc=1 + 合法 envelope ⇒ 必须绿** —— 把 `require_ok`/rc 塞回判据即红（本单根因）
      ⑦     假二进制 `rc=0` 但 stdout 非 envelope ⇒ `check_A` 必须报红（点名 envelope）
      ⑧     假二进制 `schema=2` ⇒ 必须报红（点名 schema）
      ⑨     假二进制「数据 stale 日」形态（help rc0 分两路 / status rc1 合法 envelope）⇒ `check_A` **零红项**
            —— **A2 改回"看 rc"这条立刻红**：它就是本单复发的警报器
      ⑩     假二进制「人读视图灌进 stdout」⇒ 必须报红（点名 A5，流路由判据的牙齿）

    夹具落在 `_state\tmp\`（仓内兜底临时根）并在 finally 删干净：CPython `tempfile` 最后兜底是 **cwd**
    ⇒ 会往仓根扔 `tmp*`，门禁「仓根洁净度」域判红（2026-10-22/23 各踩一次）。
    """
    import shutil

    HEAD = [
        "if \"%~1\"==\"help\" goto H",
        "if \"%~1\"==\"status\" goto S",
        "echo {\"schema\":1,\"ok\":false,\"command\":\"x\",\"error\":{\"code\":\"bad_args\","
        "\"message\":\"stub\"}}",
        "exit /b 2",
    ]
    OK_HELP = ("echo {\"schema\":1,\"ok\":true,\"command\":\"help\","
               "\"data\":{\"commands\":[{\"name\":\"status\"}],\"n\":1}}")
    OK_STATUS = ("echo {\"schema\":1,\"ok\":true,\"command\":\"status\",\"data\":{\"basis\":"
                 "\"2026-10-22\",\"sections\":[],\"summary\":{\"stale\":0,\"missing\":0,\"busy\":0}}}")

    def bat(*lines: str) -> str:
        return "@echo off\r\n" + "\r\n".join(lines) + "\r\n"

    fixtures = {
        # ⑦ rc=0，但 stdout 不是 envelope（= 真坏；旧/新判据都必须红）
        "junk.cmd": bat("echo not-an-envelope", "exit /b 0"),
        # ⑧ envelope 在，但 schema 不是 1
        "schema2.cmd": bat("echo {\"schema\":2,\"ok\":true,\"command\":\"help\"}", "exit /b 0"),
        # ⑨ 数据 stale 日的**真形状**：status 打合法 ok envelope 但 rc=1；help 人读走 stderr
        "stale.cmd": bat(*HEAD, ":H", "if \"%~2\"==\"--json\" goto HJ",
                         "echo usage: md_tools [subcommand] 1>&2", "exit /b 0",
                         ":HJ", OK_HELP, "exit /b 0", ":S", OK_STATUS, "exit /b 1"),
        # ⑩ 人读视图被灌进 stdout（流路由违约），其余全合规
        "routing.cmd": bat(*HEAD, ":H", OK_HELP, "exit /b 0", ":S", OK_STATUS, "exit /b 0"),
    }

    checks: list[tuple[str, bool, str]] = []

    def chk(name: str, ok: bool, detail: str = "") -> None:
        checks.append((name, bool(ok), detail))

    # ---- ①~⑥ 纯函数层（不跑进程）----
    OK_ENV = '{"schema":1,"ok":true,"command":"help","data":{"commands":[{"name":"status"}]}}'
    STALE_ENV = ('{"schema":1,"ok":true,"command":"status","data":{"basis":"2026-10-22",'
                 '"sections":[],"summary":{"stale":2,"missing":0,"busy":0}}}')
    pure_red = [
        ("① rc=0 但 stdout 不是 envelope", 0, "not-an-envelope\n", "", True, "envelope"),
        ("② rc=0 但 schema=2", 0, '{"schema":2,"ok":true,"command":"help"}', "", True, "schema"),
        ("③ rc=0 但 ok 不是布尔", 0, '{"schema":1,"ok":"true"}', "", True, "布尔"),
        # ④ 必须 `require_ok=False` 才测得到 error.code 那条分支（`require_ok=True` 会先在 ok 上拦下，
        #    断言就变成"测了个假的" —— 2026-10-23 首跑就是这么混过去的，已改）
        ("④ rc=0 但 ok=false 缺 error.code", 0, '{"schema":1,"ok":false}', "", False, "error.code"),
    ]
    for nm, rc, so, se, req, token in pure_red:
        got, msg = envelope_verdict(rc, so, se, require_ok=req)
        chk(nm + " ⇒ 判红且点名「%s」" % token, (not got) and token in msg, msg[:60])
    got, msg = envelope_verdict(0, OK_ENV, "", require_ok=True)
    chk("⑤ 合法 ok envelope ⇒ 判绿", got, msg[:60])
    got, msg = envelope_verdict(1, STALE_ENV, "", require_ok=False)
    chk("⑥ stale 形态（rc=1+合法 envelope）⇒ 判绿", got,
        "把 rc 塞回判据即红；" + msg[:50])

    # ---- ⑦~⑩ 假二进制层（跑 check_A 本体）----
    base = ROOT / "_state" / "tmp" / ("契约自检_%d" % _os_log.getpid())
    try:
        base.mkdir(parents=True, exist_ok=True)
        paths = {}
        for name, body in fixtures.items():
            p = base / name
            p.write_bytes(body.encode("utf-8"))
            paths[name] = p
        f_junk, _ = check_A(paths["junk.cmd"], timeout=30)
        chk("⑦ 假二进制 rc=0 无 envelope ⇒ 本域报红", bool(f_junk),
            "；".join(f_junk[:1])[:70])
        chk("⑦ 红项点名 envelope", any("envelope" in x for x in f_junk),
            "；".join([x for x in f_junk if "envelope" in x][:1])[:70])
        f_s2, _ = check_A(paths["schema2.cmd"], timeout=30)
        chk("⑧ 假二进制 schema=2 ⇒ 本域报红并点名 schema",
            any("schema" in x for x in f_s2),
            "；".join([x for x in f_s2 if "schema" in x][:1])[:70])
        f_stale, n_stale = check_A(paths["stale.cmd"], timeout=30)
        chk("⑨ 假二进制「数据 stale 日」⇒ 本域**零红项**（A2 改回看 rc 这条立刻红）",
            not f_stale, "红项=%d 绿项=%d %s" % (len(f_stale), len(n_stale),
                                                "；".join(f_stale[:1])[:50]))
        chk("⑨ stale 形态下 A 段 5 条全绿", len(n_stale) == 5, "绿项 %d/5" % len(n_stale))
        f_rt, _ = check_A(paths["routing.cmd"], timeout=30)
        chk("⑩ 人读视图灌进 stdout ⇒ 报红并点名 A5",
            any(x.startswith("A5:") for x in f_rt),
            "；".join([x for x in f_rt if x.startswith("A5:")][:1])[:70])
    finally:
        shutil.rmtree(base, ignore_errors=True)

    ok = sum(1 for _n, p, _d in checks if p)
    print("【契约兼容性 自检】%d 例（纯函数 6 + 假二进制 4；不联网、不看数据新鲜度）" % len(checks))
    for name, passed, detail in checks:
        print(("  ✓ " if passed else "  ✗ ") + name + ("   [实际] " + detail if detail else ""))
    print("自检：%d/%d 通过" % (ok, len(checks)))
    return 0 if ok == len(checks) else 1


def check_A(md, timeout=180):
    """A 机器接口：5 条探针 → `(fails, notes)`。**抽成函数的唯一理由 = 自检要能换生成物**。

    为什么不能内联在 `main()` 里（2026-10-23 追加，缺陷单 20261020-02 的"别再复发"条款）：
    `--self-test` 必须拿**假二进制**跑**同一段判据逻辑**。否则自检只能测纯函数，而
    "把 A2 的『不看 rc』改回『看 rc』"这种回退它根本看不见 —— 那正是本单要防的形态
    （判据改回旧样子，自检还全绿 = 假安全）。探针一律经 `md` 注入：主路径传真制品，
    自检传夹具，**判据代码只有一份**。
    """
    fails, notes = [], []

    # ---- A 机器接口 ----
    # 🔴 2026-10-23（缺陷单 20261020-02）：存活探针**必须与数据无关**。
    # 旧判据用 `md_tools status --json` 的**退出码**当"二进制活着"的证据 —— 而 status 的规范语义是
    # 「有 stale/missing ⇒ rc=1」（CLI接口规范 §4；`status.rs` 里 stale 时**先打合法 envelope 再 exit(1)**）
    # ⇒ 任一数据域落后一天本域就假红，而 CLI 一点没坏。两者正交：数据新鲜度归 status 自身与 T1~T10。
    #   A1 `help --json`：Rust 侧只读 `SUBCOMMANDS` 常量表、**不打开任何 lake** ⇒ 真正的存活探针；
    #   A2 `status --json`：只核 **envelope 形状**，**明确不看 rc**（stale 日 rc=1 照样绿）；
    #   A3/A4 退出码语义：与数据无关，照旧；
    #   A5 流路由（缺陷单 20261016-01 / CLI接口规范 §1.1）：人读视图 → stderr、`--json` envelope → stdout。
    rc, so, se, err = rc_json_safe([str(md), "help", "--json"], timeout=120)
    if err:
        fails.append("A1: md_tools help --json 跑不起来（%s）—— 二进制缺失/不可执行/超时" % err)
    elif rc != 0:
        fails.append("A1: md_tools help --json 退出码 %s（应为 0 —— help 不读数据，与新鲜度无关）" % rc)
    else:
        okA, msgA = envelope_verdict(rc, so, se, require_ok=True)
        n_cmd = len(((last_json(so) or {}).get("data") or {}).get("commands") or [])
        if not okA:
            fails.append("A1: help --json 的 %s" % msgA)
        elif n_cmd == 0:
            fails.append("A1: help --json 的 data.commands 为空（机器侧枚举不到子命令，见 §6 F9）")
        else:
            notes.append("A1: help --json rc=0 · %s · data.commands %d 条（与数据无关的存活探针）"
                         % (msgA, n_cmd))

    rc, so, se, err = rc_json_safe([str(md), "status", "--json"])
    if err:
        fails.append("A2: md_tools status --json 跑不起来（%s）" % err)
    else:
        okA2, msgA2 = envelope_verdict(rc, so, se, require_ok=False)
        if not okA2:
            fails.append("A2: status --json 的 %s" % msgA2)
        else:
            notes.append("A2: status --json %s（rc=%s 属数据新鲜度，**不计入本域**）" % (msgA2, rc))

    rc2, _, _, err2 = rc_json_safe([str(md), "--契约门禁故意传的坏参数"], timeout=60)
    if err2:
        fails.append("A3: 未知参数探针跑不起来（%s）" % err2)
    elif rc2 != 2:
        fails.append("A3: 未知参数退出码 %s（应为 2=bad_args）" % rc2)
    else:
        notes.append("A3: 未知参数 rc=2")

    rc3, _, _, err3 = rc_json_safe([str(md), "nosuchsubcommand_contract_check"], timeout=60)
    if err3:
        fails.append("A4: 未知子命令探针跑不起来（%s）" % err3)
    elif rc3 == 0:
        fails.append("A4: 未知子命令退出码 0（应非 0）")
    else:
        notes.append("A4: 未知子命令 rc=%s" % rc3)

    # A5 流路由（CLI接口规范 §1.1）：`help` 是人读视图（走 `out()` = stderr），stdout 必须为空。
    # 这条把「只读 stdout 的消费方读不到人读输出」变成可判事实 —— 谁把流 flip 了、或把人读灌进 stdout，当场红。
    rcA5, soA5, seA5, errA5 = rc_json_safe([str(md), "help"], timeout=60)
    if errA5:
        fails.append("A5: md_tools help 跑不起来（%s）" % errA5)
    elif soA5:
        fails.append("A5: md_tools help（人读视图）往 stdout 写了 %d 字符（§1.1：人读视图 → stderr；"
                     "只读 stdout 的消费方会把它误当机器输出）" % len(soA5))
    elif not seA5:
        fails.append("A5: md_tools help 的 stderr 为空（人读视图不见了；rc=%s）" % rcA5)
    else:
        notes.append("A5: 人读视图恒走 stderr（stdout 空 / stderr %d 字符 · rc=%s 不判）"
                     % (len(seA5), rcA5))

    return fails, notes


def main() -> int:
    ap = argparse.ArgumentParser(description="契约兼容性门禁（只许加不许改）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true",
                    help="自检 12 例（纯函数 + 假二进制夹具；不联网、不看数据新鲜度）")
    try:
        a = ap.parse_args()
    except SystemExit as e:
        return 0 if e.code in (0, None) else 2

    if a.self_test:
        return _self_test()

    fails, notes = check_A(MD)

    # ---- B 挂载层 ----
    sys.path.insert(0, str(ROOT / "scripts" / "v2"))
    import lakedb  # noqa: E402
    ver = getattr(lakedb, "CONTRACT_VERSION", None)
    if ver is None:
        fails.append("B: lakedb 没有 CONTRACT_VERSION")
    elif ver != EXPECT_VERSION:
        fails.append("B: lakedb.CONTRACT_VERSION=%r 与门禁期望 %r 不符" % (ver, EXPECT_VERSION))
    else:
        notes.append("B: CONTRACT_VERSION=%s" % ver)
    missing = FROZEN_LAKE_KEYS - set(lakedb.LAKES.keys())
    if missing:
        fails.append("B: LAKES 键集缺少冻结项 %s" % sorted(missing))
    else:
        notes.append("B: LAKES 键集含全部 %d 个冻结项（可加不可减）" % len(FROZEN_LAKE_KEYS))

    # ---- C 语义契约 ----
    import duckdb  # noqa: E402
    con = duckdb.connect()
    con.execute("SET autoinstall_known_extensions=false; SET autoload_known_extensions=false")
    for i, ((key, tbl), need) in enumerate(sorted(FROZEN_COLS.items())):
        try:
            al = lakedb.lake_attach(con, key, ro=True, use=False)
            have = [r[0] for r in con.execute(
                "SELECT column_name FROM duckdb_columns() WHERE database_name=? AND table_name=?",
                [al, tbl]).fetchall()]
            miss = [c for c in need if c not in have]
            if miss:
                fails.append("C: %s.%s 缺少冻结列 %s（实有 %s）" % (key, tbl, miss, have))
            else:
                notes.append("C: %s.%s 冻结列齐备（%d）" % (key, tbl, len(need)))
        except Exception as ex:
            fails.append("C: %s.%s 校验异常 %s" % (key, tbl, str(ex)[:80]))
    con.close()

    for rel, tok, why in FROZEN_MARKERS:
        p = ROOT / rel
        if not p.exists():
            fails.append("C: 契约标记文件缺失 %s（%s）" % (rel, why))
            continue
        txt = p.read_text(encoding="utf-8", errors="replace")
        if tok not in txt:
            fails.append("C: %s 里找不到契约标记 %r（%s）" % (rel, tok, why))
        else:
            notes.append("C: %s 含 %s" % (rel, tok))

    ok = not fails
    if a.json:
        print(json.dumps({"schema": 1, "ok": ok, "command": "契约兼容性",
                          "data": {"contract_version": EXPECT_VERSION, "checks": len(notes) + len(fails),
                                   "passed": len(notes), "failed": len(fails),
                                   "failures": fails, "notes": notes}},
                         ensure_ascii=False))
    else:
        print("契约兼容性门禁（CONTRACT_VERSION=%s，只许加不许改）" % EXPECT_VERSION)
        for n in notes:
            print("  OK  %s" % n)
        for m in fails:
            print("  NG  %s" % m)
        print("结论 %s" % ("通过" if ok else "失败 %d 项" % len(fails)))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
