# -*- coding: utf-8 -*-
r"""日更自动化体检 —— 定时任务"还在不在 + 还跑不跑得动"的机械判据。

用法：%PY% scripts\v2\质检\日更自动化体检.py [--json] [--self-test]

为什么需要它（2026-10-09 立）：本仓日更挂在 **DSH 会话定时任务**上（工作日 17:30 主任务 +
22:00 夜间复核），而这类自动化**会静默消失**——2026-10-04 实测 `~/.dsh/storages/schedule.json`
的 `tasks` 为空、task-board 也为空，"已挂自动化"的说法当时是**假的**，且没有任何告警。
另有一类更隐蔽的失效：定时任务里引用的**脚本被改名/移动**（本仓 `scripts\v2\` 变动频繁）⇒
任务照常触发、命令全部 rc≠0。

判据（全过 rc=0，任一不过 rc=1）：
  ① 十步配方引用的**每个脚本/文档**都在盘上；
  ② `md_tools` 的六个被引用子命令可用（`--help` rc=0）；
  ③ `run_all.py` 支持提示里用到的 `--only` / `--no-archive`；
  ④ DSH 任务存储里**确实挂着**两个夜间任务（存在性按标题判 + 时区非空）；④g 另判其
     **实际排期 ↔ 登记值**一致、且落在夜间窗口 01:00~05:00（2026-11-14 修：排期从 cron 改成
     rrule 后记录里 `expression`/`time` 皆无 ⇒ 旧实现按 cron 精确匹配恒不命中 ⇒ 报「未挂载」
     假红，把 derive/ingest 的步 0 连带判成每轮 FAIL）；
  ⑤ 两个任务的 prompt 里引用的脚本路径**逐个存在**（防"任务在、命令已失效"）；
  ⑤b-2 独立任务的**内容点名**（`TASK_REQUIRED`）；⑤b **关键参数覆盖**（`STEP_REQUIRED`）；
  ⑥ 配方步骤被**载体**（任务提示 + 机械脚本源码 + 正本任务书）覆盖；
  ⑦ **Windows 机械任务在挂 + phase 参数对 + 启用态**（`Scheduled Task State` / `Status` 任一为
     `Disabled` ⇒ **判红**；读不到该字段 ⇒ 也判红，fail-closed）—— 启用态这一半 2026-10-18 加（包 B/D-01）；
  ⑦b **常驻任务是「重启也不怕」形态**：`<LogonType>` 非 `InteractiveToken`（= 不管用户是否登录都运行）
     且 `<StartWhenAvailable>true</StartWhenAvailable>`（错过时点会补跑）—— 2026-10-17 加（老板令）；
     2026-10-18 追加 **XML `<Enabled>` 交叉核对**（独立于 ⑦ 的第二条读数：`false` ⇒ 判红）；
  ⑧ **写锁优先级接口在**且**载体一致**（`日更机械.py --help` 可跑且列出 `--priority`/`--yield-max`/
    `--with-lock`；机械任务的 `/TR` **不许**给自己写 `--priority >0`）—— 2026-10-15 加。
  ⑫ **槽位新鲜度**（2026-11-08 加，DEF-20261108-06；2026-11-11 分「未触发 / 触发后中断」，
     DEF-20261111-07）：按 cron 的**星期语义**算近 7 天的到期槽位，与调度器的**终态**流水
     `~/.dsh/storages/data-daily/runs.jsonl` 对账 —— 到期却没有终态 ⇒ 判红，并**分开归因**：
       · **未触发**：调度器根本没认领这个槽位（引擎没起 / cron 没命中 / 任务缺失）；
       · **触发后中断**：槽位起跑过但没有终态（`runs_started.jsonl` 有 start 无 finish /
         `state.json` 的 `lastScheduledAt` 已认领 / 终态 `status=interrupted`）——
         典型事故 = 2026-11-10 22:40 `research` 被 DSH 自动升级杀掉进程树。
     **两者都判红**（不许放宽）；只有带 `catchUpFor` 关联的**补跑成功**才转绿（留 note）；
       · 🆕 **已自愈（留痕）** —— 中断槽位**之后**存在一次 `exit_code==0` 的轮次，且它**自己声明**
         覆盖同一业务日（台账 `day` 字段 / `--start … --end …` 补漏窗口声明）。只对 `HEAL_DECL`
         **显式登记**的任务启用；**中断本身照旧记在** `interrupted` 与 `healed` 条目里
         （槽位时刻 / 被杀原因 / 覆盖轮 rc·day·窗口 / 证据路径），只是不再计入 fails。
         🔴 负例钉住：「后面随便成功过一次」不算覆盖（⑫x/⑫y）、rc≠0 不算（⑫z）、
         未登记任务不适用（⑫aa）—— 见 `--self-test` ⑫w~⑫ab。
         · 🔵 **归因证据优先取落盘台账**（2026-11-11 23:32 回退事故，`DEF-20261111-24`）：槽位无终态时，
           若存在**隔天起跑**（起跑日 > 业务日）、rc=0、且台账自己声明覆盖该业务日的轮次 ⇒ 判
           「触发后中断」并走上面的自愈出口；`state.lastScheduledAt` 只作补充（**易变**：下一轮成功会把它
           推到新槽位，历史槽位曾因此被误判「未触发」）。同日跑成功 / 窗口不覆盖 ⇒ 仍判红（⑫ak/⑫al）。
     `enabled` 但零流水 ⇒ 判红（从未运行；若有中断证据则归因为"触发后中断"）。
     周末/未来槽位/上线前一律不算缺（有负例，见 `--self-test` ⑫）。
     🆕 2026-11-11（DEF-20261111-09）：判「从未运行」前**必须先有 ≥1 个到期槽位**，
     且槽位要落在**任务创建下界**之后 —— 创建时间取 `tasks.json` 的 `createdAt`，缺则取
     **git 首次引入该任务 id 的提交时间**（`git log -S <id> -- apps/dsh_data_daily/tasks.json`）。
     病灶（实测）：`crypto-meta-fresh`（cron 周日 04:10）是 2026-11-11 15:08 才注册的，
     旧判据按 cron 把 **11-08 的周日槽位**算成欠账 ⇒ 报「enabled 但从未运行」（假红，每晚一次）。
     🔴 **⑫k 不放宽**：`enabled` + 零流水 + **确实有过到期槽位** ⇒ 仍判「从未运行」；
     取不到创建时间 ⇒ 也仍判红（fail-closed，只是判词里说明"创建时间不可判定"）。自检 ⑫ac~⑫ah。
     🔴 **DSH 升级/重启窗口 = 在飞任务会被杀**（进程树被杀，`runs_started.jsonl` 留 start 无 finish）：
       2026-11-10 22:42 那次就是这么杀掉 `research` 22:40 槽位的（引擎 22:44:40 重启）。
       **升级前**避开长任务窗口 —— `research 22:40` / `crypto-batch 08:30`（单轮实测 117~145 分钟）/
       `rawbackfill 03:30`；**升级后第一件事**：看 `runs_started.jsonl` 有没有 start 无 finish，
       再看本 ⑫ 的 `interrupted`（未解决）与 `healed`（已自愈·留痕）。本体检每轮都会把这条打出来。
    为什么要有它：`原始层质检` RW-1 的 `want_days` 来自湖内已有日子、`--补漏` 只挑账本 partial/fail
    ⇒ **"某天整天没跑"这类事故此前三处判据同时看不见**（2026-11-07 实测）。

  ⑬ **引擎单测（node --test）**（2026-11-19 加，DEF-20261118-07，Lead 批）：`apps\dsh_data_daily`
     是日更的**载体**（`tasks.json` 驱动 crypto-batch / rawbackfill / derive-* 等 14 条任务），
     但它自己的 `test\*.test.mjs` 此前**不在任何判据里**（全库 grep 无 `node --test` 调用）⇒
     引擎改坏（漏槽 / catchUp=once 被吃 / 状态机回退）只能靠人肉撞见。判据 = 用例**全绿**
     且**总数 ≥ `NODE_TESTS_MIN`**（防"文件被改名 ⇒ 零用例也算过"的后门）；`node` 不在 PATH /
     目录缺失 / rc≠0 ⇒ 判红（fail-closed）。⚠️ 本项 ≈ 20 s（2026-11-19 实测 19.7 s / 20 例），
     是「日更载体」域里最贵的一条 —— 耗时实测值与"域加前/加后"对比见工作区证据。

  ㉛ **任务定义 ↔ 引擎内存一致（reload 检查）**（2026-11-19 加，Lead 批；判据**变严**）：
     引擎**不 watch** `tasks.json`（只在启动时 `engine.js:559 loadTasks()`，装载成功打 `:615`
     「任务定义装载完成：N 条」）⇒ 改了文件（新增任务 / 改 cron / 改 argv）而没 reload，内存里
     还是旧定义，**到点静默不跑**（2026-11-19 `crypto-archive-1400` 实测：文件 15 条 / 内存 14 条）。
     判据 = 取 `scheduler.log` **最后一条**装载记录：取不到 ⇒ 红（fail-closed）；条数不符 ⇒ 红；
     `tasks.json` mtime 晚于装载时刻 ⇒ 红（点名"改过任务定义但没 reload"）。正解见
     `.agents\docs\已知陷阱.md` 同名条目（`POST /data-daily/api/action` + `x-data-daily-token`
     + `action=reload`，只重读定义、不打断在飞运行）。自检 ㉛a~㉛f。

跑法：%PY% E:\A-data\scripts\v2\质检\日更自动化体检.py [--json] [--self-test]
退出码：0 全过 / 1 有不过（每项 FAIL 都给出修法）。
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time          # 2026-10-15：`_win_tasks()` 的重试用 `time.sleep` —— fb487ce 加了重试却没 import，
                    # 潜伏 NameError（被门禁「未定义名检查」域抓到）。判据：该域 ✓0；且带重试的路径真能跑。

ROOT = pathlib.Path(r"E:\A-data")
PY = ROOT / ".venv" / "Scripts" / "python.exe"
EXE = ROOT / "scripts" / "md_tools" / "target" / "release" / "md_tools.exe"
SCHED = pathlib.Path(os.environ.get("USERPROFILE", "")) / ".dsh" / "storages" / "schedule.json"
# 🔴 任务看板存储（2026-10-19 老板令：自动化任务注册成**看板定时卡**，不再用 DSH 自身 schedule）
#    载体 = `~/.dsh/task-board/ledger-v2.json`；定时卡在 `tasks[].schedule{cron,enabled,nextRunAt}`。
#    与 `SCHED` **两个来源都核**（原因见 ④ 段注释：只核一边会假红/假绿）。
BOARD = pathlib.Path(os.environ.get("USERPROFILE", "")) / ".dsh" / "task-board" / "ledger-v2.json"

#: ⑬ `node --test` 的**用例下限**（2026-11-19）：低于它判红，防"文件被改名/删掉 ⇒ 零用例也算绿"。
#: 当前实有 24 例（catchup 3 + inflight 10 + memory-skip 11）——
#: 加用例时把它一起上调（**只许上调**，下调要写明为什么少了用例）。
NODE_TESTS_MIN = 24
#: ⑬ 跑 node 用例的目录（`*.test.mjs`）
NODE_TEST_DIR = ROOT / "apps" / "dsh_data_daily" / "test"
#: ⑭ 的**生效时点**（2026-11-19 00:00 本地，块内构造以免拖慢模块导入）：此后的 runs.jsonl 记录由
#: 「catchup-window/3 + skip-memory」引擎产生，非 success 终态**必须**带 `reason{code,msg}`；
#: 之前的存量记录是旧引擎写的（ticket 现场 2026-11-18 08:45 那轮 catchup 3,565 ms failed 无 reason），
#: 一律豁免 —— 否则判据修完了还永远红。
REASON_SINCE_STR = "2026-11-19 00:00:00"
#: 引擎版本串里出现它才算「新代码已生效」；没生效时 ⑭ 记 SKIP 而不是红（否则是假红：跑的还是旧代码）。
REASON_ENGINE_TAG = "catchup-window/3"

#: **夜间/无人值守卡**（按 title 前缀认）—— ④c「夜间不阻塞」判据的作用域（老板 2026-10-26 令）。
#: 这两张卡都在半夜跑（02:10 / 03:00），**不许**用 `ask_user_question` 等人回话。
#:
#: 🔴 2026-11-26（老板令：自动化改开发模式直跑，卡由 Lead 重建并**改名**）：
#: DSH 升级后 Agent team 提供方 `@deepseek-ai/dsh-experimental-agent-team-profile` 未装，
#: `spawn_teammate` 不可用 ⇒ 旧「staff 只读 + 派 dev」路径整条断掉。两张夜间卡改成 **dev 直跑**：
#: 正本自己看、自己修、自己落盘，**不再依赖任何子智能体**。
#: 旧标题 `…（幕僚轮）` 随旧卡一起退役 ⇒ 新标题 `…（开发轮）`。
#: **不改会怎样（实测过的盲区）**：④c/④d/④d-2/④e 全按 title 前缀圈作用域，
#: 名字对不上 ⇒ **新卡与它的任务书一条判据都不覆盖**（新卡就算丢了「禁止 ask_user_question」也没人发现）。
#: 锚点按老板要求**精确到整词**（不做模糊匹配，防以后又被新名字绕过）。
#: ⚠️ 10:00 早晨卡（`A-data 早晨批次检查（10:00 开发轮）`）**暂不纳入 NIGHT_CARDS**：它的 prompt 写的是「待拍板」
#: 而非「待拍板清单」，纳入会误红；它的正本由 ④f 单独核（`MORNING_DOC_WORDS`）。
NIGHT_CARDS = ("A-data 夜间运维（02:40 开发轮）", "A-data 系统复盘（03:00 开发轮）")

#: 三张自动化卡都必须**显式绑定** `target.create.agentPreset="dev"`（2026-11-26 实测加）。
#: 为什么：profile 的 `agent-preset-registry.selectedDefault` 仍是 `staff`；卡若只写
#: `target.kind=new` + `cwd`，就会**继承默认预设** = 只读 staff ⇒ 开工自检直接停，
#: 整条自动化静默失效（2026-11-26 本轮现场发现）。`schedule_edit target=new` 会捕获
#: 当前 dev 会话的预设，写出 `agentPreset=dev`；本判据防止以后重建卡时又丢掉它。
DEV_BOUND_CARDS = NIGHT_CARDS + ("A-data 早晨批次检查（10:00 开发轮）",)

#: 夜间任务的**任务书正本**（2026-10-30 起：DSH schedule 的 prompt 只放骨架 + 指向这里）。
#: 判据 ④d 核它们存在且含关键段 —— 改口径只改这些文件（看板卡的 prompt 已冻结，
#: schedule 的 prompt 也不必因口径变化而改），这是"搬回 schedule"的主要收益。
NIGHT_DOCS = {
    "A-data 夜间运维（02:40 开发轮）": ROOT / ".agents" / "prompts" / "每日质检_0210.md",
    "A-data 系统复盘（03:00 开发轮）": ROOT / ".agents" / "prompts" / "每日复盘_0300.md",
}

#: 🔴 ④d **每份正本的必含词**（2026-11-26 随岗位改回 dev：判据口径随载体变，**不是放宽**）。
#:
#: 变更理由（老板 2026-11-26 令）：Agent team 提供方缺失 ⇒ 夜间卡不再经过幕僚派单，改 **dev 直跑**。
#: 必须同时钉住三件事，少一个就退回旧病：
#:   · `开发模式` —— 载体自检：错的预设（staff/prod）不许硬跑；
#:   · `待拍板清单` —— 半夜禁问，分叉必须写下来（光禁问会就地静默）；
#:   · `夜间自主授权` —— 非红线按推荐项自走，不许"等批复"空转；**红线仍只记录不动手**（正本更严口径）。
#: 删掉任一词 ⇒ 判红（见自检 ㉘/㉘-4）。语义比 staff 版**更严**：多了"载体必须是 dev"这一条。
NIGHT_DOCS_WORDS = {
    "A-data 夜间运维（02:40 开发轮）": ("夜间自主授权", "待拍板清单", "开发模式"),
    "A-data 系统复盘（03:00 开发轮）": ("夜间自主授权", "待拍板清单", "开发模式"),
}

#: ④d-2 **任务书正本逐份必含词**（2026-11-03 加，判据变严）。
#:
#: 起因（实测两夜）：两轮夜间自动化**互不读对方的产物** —— 11-02 02:10 轮报了 6 条待拍板 /
#: 7 条未验证，而 03:00 轮判断篇里「ETF 第二源 / 磁盘水位 / 月度池 SQL / metrics_5m」正文 grep
#: **命中 0**；03:00 轮把它登记成 `IMP-20261102-16`「交接断链」，但**载体没落地**
#: （两份正本 + 两天报告里 grep 不到「待 03:00 接」）⇒ 光登记不修 = 下一夜照旧。
#:
#: 同一夜还实测到第二件事：**03:00 开工时 02:10 轮可能还在跑**（2026-11-03 本轮 03:00 起跑时
#: `session-09d1b02a` 仍在改数据链，直到 03:0x 才收工）⇒ 复盘轮若照常提交 / 跑门禁，会与它
#: 抢同一批文件与同一条数据链。⇒ 正本必须写「并发写者」这条开工动作。
#:
#: 2026-11-03 晚（幕僚化）：质检正本新增 ⓪「插件调度健康」段（日更载体已从 Windows 任务迁到
#: DSH 插件 12 条）⇒ 补两个锚词：`runs.jsonl`（插件运行账本）与 `报告_每日质检`（报告落盘口径）。
#: 删掉 ⓪ 段 ⇒ 判据红（迁移后最该看的东西又没人看了）。
NIGHT_DOCS_REQUIRED = {
    "A-data 系统复盘（03:00 开发轮）": ("报告_每日质检", "并发写者"),
    "A-data 夜间运维（02:40 开发轮）": ("runs.jsonl", "报告_每日质检"),
}

#: ④f **早晨运维正本**（2026-11-03 晚新增；2026-11-26 随自动化改 dev 直跑而更新）。
#: 与 ④d 的区别：它**不依赖** schedule 里有没有对应卡片 —— 正本先立，卡由 Lead 建；
#: 卡建好之前，正本存在且合格即可（否则"卡还没建"会连带把判据判红，逼人删正本）。
#: 必含词：`开发模式`（载体自检）+ 两条账本/三条长任务锚点；少任一词 ⇒ 判红（自检 ㉘-8）。
MORNING_DOC = ROOT / ".agents" / "prompts" / "每日运维_1000.md"
MORNING_DOC_WORDS = ("开发模式", "runs.jsonl", "rawbackfill", "crypto-batch", "pools")


def night_doc_missing(text: str, name: str) -> list:
    """④d-2：某份夜间正本缺哪些**必含词**（纯函数，判据与自检共用同一份口径）。"""
    return [kw for kw in NIGHT_DOCS_REQUIRED.get(name, ()) if kw not in (text or "")]


def night_doc_words_missing(text: str, name: str) -> list:
    """④d：某份正本缺哪些**岗位必含词**（2026-11-03 起按岗位分：staff / dev）。"""
    return [kw for kw in NIGHT_DOCS_WORDS.get(name, ()) if kw not in (text or "")]


def morning_doc_missing(text: str) -> list:
    """④f：早晨运维正本缺哪些必含词（纯函数，判据与自检共用同一份口径）。"""
    return [kw for kw in MORNING_DOC_WORDS if kw not in (text or "")]

#: 每日质检报告的落盘目录 —— 判据 ⑩ 读它（02:10 那轮**唯一的可验收产物**）
#: 🔴 2026-11-04（老板令「最终验收报告要放在固定地方，工作区新开两个栏目」）：
#: **新报告一律进 `工作区\数据运维\<YYYYMMDD>\验收报告.md`**（10:00 早晨轮 = `验收报告_早晨.md`）；
#: 旧目录 `工作区\日更自动化_20261009\`（`报告_每日质检_<D>.md`）**保留作历史、不搬不改名**。
#: ⑩ 两处都认（新栏目优先），否则搬家当晚会假红。
REPORT_DIR_NEW = ROOT / "工作区" / "数据运维"
REPORT_DIR = ROOT / "工作区" / "日更自动化_20261009"

#: 新栏目验收报告的**必含五段**（口径正本 = `工作区\数据运维\README.md`）
REPORT_SECTIONS_NEW = ("结论", "判据数字", "派了什么", "未验证", "下一步")

#: 五段的**同义写法**（2026-11-16 修：⑩c 把 `## 二、判据与数字（全部本轮实测）` 判成缺段）。
#: 正本段名不变（仍是「判据数字」），但节标题里的连接词（与/和）不改变语义 ⇒ 认作同一段。
#: 🔴 只放宽"**同一段名的连接词变体**"，**不认**别的段名、不动字数/节数下限、不动其余四段：
#:   真删该段 ⇒ 所有写法都不在 ⇒ 仍判红（负例 = `--self-test` ⑩c-12/⑩c-13/⑩c-14）。
REPORT_SECTION_ALIASES = {
    "判据数字": ("判据数字", "判据与数字", "判据和数字"),
}

#: 🔴 2026-11-08（判据缺口：幕僚化改造 2026-11-04 的遗留）：**两栏固定归档 = 幕僚轮唯一的可验收产物**，
#: 而 ⑩ 只判「日期最大的那一份」⇒ **中间缺日不可见**；且同一天两轮共用 `<D>` 目录（02:10 写
#: `验收报告.md` / 10:00 写 `验收报告_早晨.md`）⇒ 早晨轮会把 02:10 轮的缺位**洗白**。
#: 实测现场（2026-11-08 03:2x，`--json` 读数 `ok=true failures=0`）：
#:   · `工作区\系统复盘\20261107\验收报告.md` —— **目录都不存在**（整轮没交付）
#:   · `工作区\数据运维\20261107\验收报告.md` —— 缺（该目录只有 10:15 的 `验收报告_早晨.md`）
#: ⇒ 加 ⑩c「**逐日**存在性」：三件产物按日逐个判，缺 ⇒ FAIL 并点名绝对路径。
#: ⚠️ 日期口径（用 mtime 反证过，别写错）：`系统复盘\<D>\` 的 D = **跑批日**；
#:    同一轮写的判断篇是 `报告\复盘\<D-1>\复盘.md`（例：11-07 03:00 轮写 `2026-11-06\复盘.md`）。
STAFF_ROUNDS = (
    ("02:10 数据运维轮", ("工作区", "数据运维", "{D}", "验收报告.md")),
    ("03:00 系统复盘轮", ("工作区", "系统复盘", "{D}", "验收报告.md")),
    ("判断篇（复盘本体，D-1）", ("报告", "复盘", "{DPREV}", "复盘.md")),
)

#: 起判日 = 两栏投产首日（2026-11-06）。早于它的日子**不判**（历史缺日不可追溯补写 ——
#: 补写等于事后编造；11-06/11-07 两处历史缺口登记在 `.agents\docs\复盘日报.md` 的备案节）。
#: 🔴 2026-11-08 Lead 拍板改成 **2026-11-09**：按 11-06 起判会让 11-07 连红 3 天，
#: 正中「门禁可信度」G4「连续 3 次红 ⇒ 长期红训练人忽略告警」的坑 ⇒ 起判日推后一天。
STAFF_START_DAY = "20261109"

#: D 当天到这个点之后才判 D 的产物（02:10 + 03:00 两轮都该收工 + 宽限）。
#: 早于它就进 `pending`（**可见但不红**）—— 否则 02:10/03:00 那轮跑门禁时会把自己判红。
STAFF_DUE_HOUR = 5

#: 验收报告的 `## ` 节下限（五段各占一节 ⇒ 5 是"真的分节写了"，不是把五段挤在一段里）
STAFF_MIN_SECTIONS = 5

#: 🔴 2026-11-22（DEF 派单：⑩c「时序未到」与「真漏交付」混成一种红）——**判红界线**（不是 `late` 口
#: 径，`late` 仍按 `D` 当天 `STAFF_DUE_HOUR`）：
#: `工作区\系统复盘\<D>\验收报告.md` 的**写方可能晚一天** —— 实测 2026-11-22 03:16:32 的 03:00 轮把
#: `系统复盘\20261121\验收报告.md` 写了出来（该轮内部 `D` = 被复盘日 11-21，而不是跑批日 11-22）。
#: 若仍按 `D` 当天 05:00 判红：01:30 的 derive 前置体检会先判红、2 小时后文件自己出现 ⇒ **假红**，
#: 而"假红训练人忽略告警"正是本项目 G4 的老坑（见 `STAFF_START_DAY` 那段）。故该槽位给 1 天宽限：
#: **宽限期内的缺件 = `pending`（可见、不红）；过了宽限仍缺 = `missing`（照旧红）** —— 只推迟一天的判决
#: 时点，**不放宽"缺了要红"本身**（实测 `工作区\数据运维\20261121\` 真缺，过了宽限仍然红）。
#: 02:10 运维轮 / 判断篇两个槽位**无宽限**（写方 = 当天 02:10 / 当天 03:00 那一轮，没有次日补位）。
STAFF_ROUND_GRACE_DAYS = {"02:10 数据运维轮": 0, "03:00 系统复盘轮": 1, "判断篇（复盘本体，D-1）": 0}

#: ⑭b 引擎修复生效时刻（2026-11-19 P0 二次重载确认，见 `工作区\P0_内存假绿_20261119\证据_P0.md` §⑩）。
#: 这之前写入的 `memory_guard` 记录是**旧引擎**的存量（实测 17 条全部 ≤ 2026-11-19 19:21:30，修复后至今
#: 0 新增）⇒ 存量走 WARN + 窗口自愈，**修复之后再出现同样的形状才是红**（回归探测器）。
MEM_GUARD_ENGINE_FIX_AT = "2026-11-20 01:15:00"


def judge_staff_rounds(root, now=None, days: int = 3, start_day: str = STAFF_START_DAY) -> tuple:
    r"""⑩c 幕僚轮产物**逐日**存在性 → `(fails, pending, info)`。

    纯函数（判据与 `--self-test` 共用同一份口径；只读文件系统，输入只有 root/now/days）。
    三件产物（口径正本 = `工作区\数据运维\README.md` / `工作区\系统复盘\README.md`）：
      ① `工作区\数据运维\<D>\验收报告.md`      （02:10 夜间运维轮）
      ② `工作区\系统复盘\<D>\验收报告.md`      （03:00 系统复盘轮）
      ③ `报告\复盘\<D-1>\复盘.md`              （判断篇；**只在证据包存在时判** —— 见下）
         ⚠️ ③ 的目录名是 **`YYYY-MM-DD`（带横线）**，与 ①② 的 `\工作区\...\<D>\`（`YYYYMMDD`）**不同格式**。
    合格 = 存在 + 五段齐（结论/判据数字/派了什么/未验证/下一步）+ ≥600 字 + ≥5 个 `## ` 节。
    🆕 2026-11-19（Lead 批）：每行还挂 `mtime` 与 `late`（交付时刻 > `D` 的 `STAFF_DUE_HOUR`）——
    **只报不判**：人读层标「（补交 …）」，`fails` 不受影响。理由 = 只靠形状判据分不出
    「当晚交付」与「事后补交」（实测 `工作区\数据运维\20261118\验收报告.md` 11-19 11:31 补交、形状全过），
    而把诚实补交判红等于逼人不敢交。负例 = `--self-test` ⑩c-16/⑩c-17/⑩c-18。
    🆕 2026-11-22（DEF ⑩c 时序误判）：**判红时点 = `red_after`，不等于 `late` 用的 `due`** ——
    `系统复盘\<D>\验收报告.md` 的写方可能晚一天（实测 11-22 03:16 写出 `20261121`），故该槽位
    `red_after = D+1 05:00`（宽限 1 天，表 = `STAFF_ROUND_GRACE_DAYS`）；其余两槽位无宽限。
    宽限期内缺件 ⇒ `pending`（可见、不红）；**过了宽限仍缺 ⇒ `missing` 判红**（真漏交付照旧红，
    负例 = `--self-test` ⑩c-20/⑩c-21）。
    ③ 只判**存在性**（形状/会话阅读节归门禁「复盘域」`复盘.py 体检`，不重复造尺子）；
      且只在 `报告\复盘\<D-1>\` 里**已有证据包**（`证据.json`/`会话收尾.json`）时才判 ——
       有证据包 = 03:00 那轮跑过了 ⇒ 判断篇必须产出；连证据包都没有 = 那轮没跑，
       由「复盘域」的新鲜度判（无活动不误报），这里不重复判、也不假红。
    """
    from datetime import date as _date, datetime as _dt, timedelta as _td, time as _dtime
    now = now or _dt.now()
    root = pathlib.Path(root)
    fails: list[str] = []
    pending: list[str] = []
    rows: list[dict] = []
    start = _dt.strptime(start_day, "%Y%m%d").date()
    for i in range(max(1, int(days))):
        day = now.date() - _td(days=i)
        ds = day.strftime("%Y%m%d")            # `工作区\<栏目>\<D>\` = 紧凑日期（8 位，无横线）
        # 🔴 判断篇/证据包的日子是 `报告\复盘\<YYYY-MM-DD>\`（**带横线**）—— 写方 = `scripts\v2\复盘.py`
        #    （`days.append((base + timedelta(days=k)).strftime("%Y-%m-%d"))`；docstring
        #    `判断篇由夜间复盘会话写：报告\复盘\%s\复盘.md`；实测 `报告\复盘\` 下全部是 `2026-11-12` 形态）。
        #    这里曾误用 `%Y%m%d` ⇒ 拼出 `报告\复盘\20261112\复盘.md` ⇒ **生产恒不匹配** ⇒ 该行**永久 skip**
        #    （且自检夹具当时手写了同一个错格式 ⇒ 自检全绿、生产空转 = 死判据）。
        #    2026-11-13 修：只改格式；防复发见 `--self-test` ⑩c-0（独立 oracle）/ ⑩c-11（旧 8 位不认）。
        dprev = (day - _td(days=1)).strftime("%Y-%m-%d")
        if day < start:
            rows.append({"date": ds, "skipped": "早于起判日 %s（两栏投产首日）" % start_day})
            continue
        due = _dt.combine(day, _dtime(hour=STAFF_DUE_HOUR))
        for label, parts in STAFF_ROUNDS:
            # 🆕 2026-11-22：**判红界线**（`red_after`）与 `due` 分开 —— `due` 只喂 `late` 标记（口径不变），
            #   `red_after` 决定 pending / missing。宽限 = `STAFF_ROUND_GRACE_DAYS`（只有「系统复盘」槽位 = 1 天，
            #   理由见常量上方那段注释）；宽限期内缺件 ⇒ pending（可见、不红），过了才判红 ⇒ 真漏交付照旧红。
            _grace = int(STAFF_ROUND_GRACE_DAYS.get(label, 0))
            red_after = _dt.combine(day + _td(days=_grace), _dtime(hour=STAFF_DUE_HOUR))
            p = root.joinpath(*[x.format(D=ds, DPREV=dprev) for x in parts])
            rel = str(p.relative_to(root)) if str(p).startswith(str(root)) else str(p)
            row = {"date": ds, "round": label, "path": rel, "exist": p.is_file(),
                   "missing": [], "state": "",
                   "red_after": red_after.strftime("%Y-%m-%d %H:%M"), "grace_days": _grace}
            # 🔴 2026-11-19（Lead 批，DEF-20261118-07 附带）：**补交旁证（只报不判）** ——
            #   交付时刻晚于当轮出片时点（`D` 的 `STAFF_DUE_HOUR`)⇒ 行上挂 `late=True` + mtime，
            #   人读层加「（补交 …）」。**不进 verdict**：诚实补交不该判红（判红会逼人不交），
            #   但"当晚交付"与"事后补交"必须在读数上分得开 —— 实测现场 = `工作区\数据运维\20261118\
            #   验收报告.md` 11-19 11:31 才补上，形状全过 ⇒ 只靠形状判据看不出来。
            _mt = None
            if row["exist"]:
                try:
                    _mt = _dt.fromtimestamp(p.stat().st_mtime)
                except OSError:                                  # noqa: BLE001
                    _mt = None
            if _mt is not None:
                row["mtime"] = _mt.strftime("%Y-%m-%d %H:%M")
                row["late"] = _mt > due
                # 再细分**只影响措辞**（判决不变）：跨日才叫"补交"，当日只是"晚于 05:00 落盘"。
                # 依据 = 实测：02:10 运维轮的正常落盘 ≈ 05:34~05:52（11-17 / 11-19 两天都是），
                # 把它一律标成"补交"是假信号；真补交（11-18 的 11:31 / 11:37 那两件）是跨日的。
                if row["late"]:
                    row["late_kind"] = ("backfill" if _mt.date() > day else "same_day_late")
            if label.startswith("判断篇"):
                _ev = root / "报告" / "复盘" / dprev
                if not p.is_file() and not any((_ev / n).is_file()
                                               for n in ("证据.json", "会话收尾.json")):
                    row["state"] = "skip"          # 那轮没跑（无证据包）⇒ 交给「复盘域」新鲜度判
                    row["why"] = "无证据包（该轮未跑），不重复判"
                    rows.append(row)
                    continue
            if not p.is_file():
                if now < red_after:
                    row["state"] = "pending"
                    row["due_state"] = "未到判红时点"
                    pending.append("%s：`%s` 未到判红时点（%s 后判%s）⇒ 本轮不判红"
                                   % (label, rel, red_after.strftime("%m-%d %H:%M"),
                                      "" if not _grace else "，含 %d 天写方宽限" % _grace))
                else:
                    row["state"] = "missing"
                    near = ""
                    if p.parent.is_dir():
                        _sib = sorted(x.name for x in p.parent.iterdir() if x.is_file())[:6]
                        near = "（该目录实际有：%s）" % ("、".join(_sib) if _sib else "空")
                    fails.append("⑩c 缺夜间轮产物：`%s` —— %s 那轮没交付%s（已过判红时点 %s）"
                                 % (rel, label, near, red_after.strftime("%m-%d %H:%M")))
                rows.append(row)
                continue
            if label.startswith("判断篇"):
                row["state"] = "ok"
                rows.append(row)
                continue
            txt = p.read_text(encoding="utf-8", errors="replace")
            miss = judge_report_shape(txt, "new")
            n_h2 = len(re.findall(r"(?m)^## ", txt))
            if n_h2 < STAFF_MIN_SECTIONS and not any("## " in m for m in miss):
                miss.append("`## ` 节 %d 个 < %d" % (n_h2, STAFF_MIN_SECTIONS))
            row.update({"missing": miss, "chars": len(txt), "n_h2": n_h2})
            if miss:
                row["state"] = "bad_shape"
                fails.append("⑩c 夜间轮产物不合格：`%s`（%s）⇒ %s"
                             % (rel, label, "；".join(miss)))
            else:
                row["state"] = "ok"
            rows.append(row)
    info = {"days": int(days), "start_day": start_day, "rows": rows,
            "n_checked": sum(1 for r in rows if r.get("state") not in ("skip",)),
            "n_missing": sum(1 for r in rows if r.get("state") == "missing"),
            "n_late": sum(1 for r in rows if r.get("late")),
            "grace_days": dict(STAFF_ROUND_GRACE_DAYS),
            "n_pending": len(pending)}
    return fails, pending, info


def latest_report() -> tuple:
    r"""最新一份 02:10/10:00 轮报告 → (日期串, 全文, 载体)；没有 ⇒ ("", "", "")。

    🔴 2026-11-04（幕僚化 + 固定归档栏目）：判定顺序 = **新栏目优先，旧目录兜底**。
    新栏目：`工作区\数据运维\<YYYYMMDD>\验收报告.md`（02:10）/ `验收报告_早晨.md`（10:00）；
    旧目录：`报告_每日质检_<YYYYMMDD>[_夜].md`（2026-11-03 起的幕僚版命名）+ `报告_每日质检_<YYYYMMDD>.md`（历史 15 份）。
    只认一边都会假红：只认新 ⇒ 搬家当晚会红；只认旧 ⇒ 新口径永远"没交付"。

    🔴 2026-11-29（本轮实测 DEF：**同日早晨轮把 02:10 轮遮蔽**）：原来同一天按 `mtime` 取胜者
    ⇒ 10:03 写的 `验收报告_早晨.md` 盖掉 04:13 写的 `验收报告.md` ⇒ ⑩ 判的是**早晨轮**的产物，
    而它按 §1 的契约该判 **02:10 轮**（`REPORT_DIR_NEW` 注释：「02:10 那轮唯一的可验收产物」）。
    实测现场：`工作区\数据运维\20261128\验收报告.md` 五段齐，`验收报告_早晨.md` 把「未验证」
    写成「哪些没验证 / 怎么验证」⇒ ⑩ 报「缺『未验证』段」= **假红**，且真红（02:10 件坏了）会被
    另一轮的晚 mtime 洗白。现改：**同日按轮次定序**（`验收报告.md` = 02:10，prio 0；
    `验收报告_早晨.md` = 10:00，prio 1），mtime 只在**同一槽位**内做兜底（旧目录 `_夜`/非 `_夜` 两形态）。
    这不是放宽：02:10 槽位**从"可能不被判"变成"一定被判"**；早晨槽位的形状见 `report_round_sibling()`（只报不判）。
    """
    best, txt, kind, best_mtime = "", "", "", -1.0
    best_prio = 99

    def _take(day: str, path, kind_name: str, prio: int = 0) -> None:
        nonlocal best, txt, kind, best_mtime, best_prio
        try:
            mt = path.stat().st_mtime
        except OSError:
            mt = 0.0
        better = (day > best) or (day == best and (prio < best_prio
                                                   or (prio == best_prio and mt > best_mtime)))
        if better:
            best, kind, best_mtime, best_prio = day, kind_name, mt, prio
            txt = path.read_text(encoding="utf-8", errors="replace")

    if REPORT_DIR_NEW.exists():
        for d in REPORT_DIR_NEW.iterdir():
            if not d.is_dir() or not re.fullmatch(r"\d{8}", d.name):
                continue
            for name, prio in (("验收报告.md", 0), ("验收报告_早晨.md", 1)):
                p = d / name
                if p.is_file():
                    _take(d.name, p, "new", prio)
    if REPORT_DIR.exists():
        for p in REPORT_DIR.glob("报告_每日质检_*.md"):
            m = re.fullmatch(r"报告_每日质检_(\d{8})(?:_夜)?\.md", p.name)
            if m:
                _take(m.group(1), p, "old")
    return best, txt, kind


#: 同一天两个槽位的文件名 → (槽位名, prio)；prio 小者 = ⑩ 的判定对象（`latest_report` 同一口径）。
REPORT_ROUND_SLOTS = (("验收报告.md", "02:10 数据运维轮", 0),
                      ("验收报告_早晨.md", "10:00 早晨运维轮", 1))


def report_round_sibling(day: str) -> tuple:
    r"""同一 `<D>` 目录里**另一轮**的报告 → `(文件名, 槽位, 缺段列表)`；没有 ⇒ `("", "", [])`。

    🔴 2026-11-29：⑩ 只判一个槽位（prio 最小者）⇒ 若另一轮的报告形状坏了，**没有任何判据看得见**
    （⑩c 的 `STAFF_ROUNDS` 也只有 02:10/03:00/判断篇三个槽位，没有 10:00）。实测现场 =
    `20261128\验收报告_早晨.md` 把「未验证」写成「哪些没验证 / 怎么验证」⇒ 形状不合五段口径却全程无声。
    本条把**事实**报出来（`info["latest_report"]["sibling"]` + 一行 `·` 提示），**不判红** ——
    要不要把早晨槽位升成硬判据（= 变严，需与 10:00 正本一起改）留给 03:00/老板，别在夜里单方面加尺子。
    """
    import pathlib as _pl
    d = _pl.Path(REPORT_DIR_NEW) / str(day)
    if not day or not d.is_dir():
        return "", "", []
    have = [(name, label, prio, d / name) for name, label, prio in REPORT_ROUND_SLOTS
            if (d / name).is_file()]
    if len(have) < 2:
        return "", "", []
    have.sort(key=lambda x: x[2])
    name, label, _prio, p = have[1]          # 非判定对象那一份
    try:
        txt = p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return name, label, []
    return name, label, judge_report_shape(txt, "new")


def report_section_missing(txt: str) -> list:
    r"""五段（`REPORT_SECTIONS_NEW`）缺哪些 → 列表（空 = 齐）。纯函数，判据与自检共用同一口径。

    段名匹配 = **任一登记写法**（`REPORT_SECTION_ALIASES`）出现在正文即可 —— 例：
    `## 二、判据与数字（全部本轮实测）` 认作「判据数字」段（2026-11-15 报告的真实写法）。
    """
    t = txt or ""
    miss: list = []
    for sec in REPORT_SECTIONS_NEW:
        if not any(alias in t for alias in REPORT_SECTION_ALIASES.get(sec, (sec,))):
            miss.append("缺「%s」段" % sec)
    return miss


def judge_report_shape(txt: str, kind: str = "old") -> list:
    r"""质检报告的**交付下限**：→ 缺什么（空列表 = 合格）。纯函数，`--self-test` 覆盖。

    为什么需要（2026-10-30 复盘实测）：门禁「日更载体」只核"任务是否挂着"，
    **没有一个判据读报告内容** ⇒ ③ 主动筛查 / ⑤ 加密两节写成"无异常"也算交付。
    15 份实测：③ 段字数 **203 ~ 8,996 字**（10-17 最薄）、⑤ 段有 4 份干脆没有
    （10-14/15/17/18，那时模板里 ⑤ 还是"未验证项"）—— 质量全靠当晚自觉，没有兜底。

    这里只卡**结构下限**（有这几节、③ 不是一句话、未验证项非空），**不判内容对错**：
    语义对不对仍由人/Agent 判；判据只保证"**没写就不算交付**"，防它静默退化成打卡。

    🔴 2026-11-04：**按载体分两套下限** ——
      · `kind="new"`（`工作区\数据运维\<D>\验收报告.md`，老板要的固定归档）⇒ 卡**五段**
        （结论 / 判据数字 / 派了什么 / 未验证 / 下一步，正本 = `工作区\数据运维\README.md`）+ ≥600 字；
        段名匹配认同义写法（`REPORT_SECTION_ALIASES`：`判据数字` ⊇ `判据与数字`/`判据和数字`），
        其余口径（字数、节数）不变 —— 见 `report_section_missing()` 的注释。
      · `kind="old"`（历史 `报告_每日质检_*.md`）⇒ 保持原口径（主动筛查段 ≥800 字 + 加密段）。
    两套都不许"写几个字交差"；换载体不改强度（新的五段是**更贴近老板**的等价约束，不是放宽）。
    """
    t = txt or ""
    miss: list = []
    if kind == "new":
        if len(t) < 600:
            miss.append("验收报告过短（%d 字 < 600）" % len(t))
        miss.extend(report_section_missing(t))
        return miss
    if len(t) < 1500:
        miss.append("报告过短（%d 字 < 1500）" % len(t))
    if "主动筛查" not in t:
        miss.append("③ 主动筛查段")
    m = re.search(r"(?ms)^##+[^\n]*主动筛查[^\n]*\n(.*?)(?=^## |\Z)", t)
    seg = (m.group(1) if m else "").strip()
    if len(seg) < 800:
        miss.append("③ 主动筛查段落过短（%d 字 < 800 下限）" % len(seg))
    if "未验证" not in t:
        miss.append("未验证项段")
    if "加密" not in t:
        miss.append("⑤ 加密（cryptonight / 回补）")
    return miss

# 十步配方（.agents\skills\data-cli\references\日更十步.md）里出现的路径
STEP_SCRIPTS = [
    r"scripts\v2\落地\分钟腾讯日更.py",
    r"scripts\v2\质检\通道巡检.py",
    r"scripts\v2\落地\复权因子xdxr.py",
    r"scripts\v2\落地\派生频率落地.py",
    r"scripts\v2\落地\指数日线腾讯.py",
    r"scripts\v2\落地\ETF日更.py",
    r"scripts\v2\落地\加密日更.py",
    r"scripts\v2\落地\财务免费源日更.py",
    r"scripts\v2\落地\财务指标工厂.py",
    r"scripts\v2\落地\公告日更.py",
    r"scripts\v2\落地\公告事件派生.py",
    r"scripts\v2\落地\公告PDF归档.py",
    r"scripts\v2\落地\财务时点事件落地.py",
    r"scripts\v2\质检\run_all.py",
    r"scripts\v2\质检\健康检查.py",
    r"scripts\v2\质检\财务质检.py",
    r"scripts\v2\质检\内容指纹.py",
    r"scripts\v2\质检\池库体检.py",
    r"scripts\v2\质检\元数据一致性.py",
    r"scripts\v2\质检\未定义名检查.py",
    r"scripts\v2\质检\门禁.py",
    r"scripts\v2\交易日历.py",
    r"scripts\v2\落地\交易日历刷新.py",
    r"scripts\v2\落地\分钟备用通道.py",
    # ── 原始层（2026-10-13 老板指示：进 DuckLake 的数据必须先落原始层）─────────
    r"scripts\v2\原始层.py",
    r"scripts\v2\原始层规则.py",
    r"scripts\v2\补拉原始层.py",
    r"scripts\v2\质检\原始层质检.py",
    # ── 期货域（2026-10-13 接续轮）：独立域、独立任务（17:50），脚本面一并纳入体检 ──
    r"scripts\v2\落地\期货日更.py",
    r"scripts\v2\质检\期货质检.py",
]
STEP_DOCS = [
    r".agents\skills\data-cli\references\日更十步.md",
    r".agents\skills\data-cli\SKILL.md",
    r".agents\docs\高频任务配方.md",
]
EXE_SUBCMDS = [
    ["status", "--help"],
    ["build-biz", "--help"],
    ["build-ind", "--help"],
    ["backup", "--help"],
    ["lake-maintain", "--help"],
    ["archive-month", "--help"],
]
# 期望常驻的 DSH 定时任务（重建/改时点后要同步这里）
# 🔄 **2026-10-30 老板令：这两条从「任务看板定时卡」搬回「DSH schedule」** ——
#    载体 = `~/.dsh/storages/schedule.json`，投递模式 = 外层 `target.kind == "new"`
#    （每次到点**新开会话**，继承创建会话的 dev 预设与 `E:\A-data` 工作区；
#    ⚠️ 2026-11-11 修：旧注释写的 `execution=new_session` 字段**在现行 schema 里不存在**，
#    判据已改读 `target.kind`，见 `delivery_mode()`）。任务书正本落
#    `.agents\prompts\每日质检_0210.md` / `每日复盘_0300.md`（判据 ④d）；
#    原看板卡已停排期、移入 backlog，仅作历史（prompt 冻结，不能当可改层）。
#    ⚠️ title 因此带「（DSH 定时）」后缀 —— 判据只锚**稳定前缀**，别为改后缀去改判据。
# ⚠️ 第三个（2026-10-13 加）＝ 原始层补拉：老板指示"进 DuckLake 的数据必须先落原始层"
#    ⇒ 凌晨（03:30）在无人使用系统时把"lake 有、原始层缺"的日子逐域回填。
#    它同样会**静默消失**（本脚本存在的理由），故一并纳入期望。
EXPECT_TASKS = [
    # ⚠️ 2026-10-14（老板："DSH 的自动化任务有点太多了"）：**机械式全下沉 Windows**（8 个任务，
    #    见 EXPECT_WIN_TASKS）；DSH 只留两道 —— 23:00 质检 + **03:00 复盘**（下面那条）。
    #    23:00 这个时点是为了覆盖当天全部机械层（main 17:00 / futures 17:40 / crypto 每小时 /
    #    research 22:40）。判据只锚**稳定前缀**，不锚易变的副标题。
    # ⚠️ 2026-10-24（老板复盘 grill 选项 A）：**质检档从 23:00 挪到 02:10**。
    #    原因：事实层 17:00 就有当日数据、业务层派生要到**次日 01:30**，而质检里的
    #    T5（事实层领先业务层）/T8（全量对账）/契约兼容性 三类判据都要求"两侧同日" ⇒
    #    23:00 跑必然结构性红（判据腐烂：天天红 = 训练人忽略告警）。
    #    **判据一个字没放宽**，只把质检排到派生之后；02:10 同时避开 03:00 复盘。
    #    ⚠️ 卡片标题里仍写着「(23:00)」（看板标题执行后冻结），真实时点以本处 cron 为准。
    #
    # 🔴 2026-11-04（老板令：02:10 轮改**幕僚版**，旧卡删、Lead 重建新卡并改名）：
    #    旧标题 `A-data 每日数据库质检与运维` 已随旧卡退役 ⇒ 锚点改新标题。
    #    老板要求**精确到整词**（不做模糊匹配：模糊匹配会让下一个改名又静默绕过判据）。
    #    ⚠️ 改名后**必须同步** `NIGHT_CARDS` / `NIGHT_DOCS` / `NIGHT_DOCS_WORDS` / `NIGHT_DOCS_REQUIRED`
    #    四处 key —— 实测：只改本处会让 ④c/④d/④d-2/④e 对新卡**完全不覆盖**（判据盲区）。
    # 🔴 2026-11-14（REQ-20261113-06 复盘；本行的时点**改由 ④g 判**，这里是 `None`）：
    #    起因（实测）：2026-11-13 11:48 把夜间轮 02:10→02:40 错峰时，排期被落成
    #    `kind=rrule` + `rrule: "DTSTART;TZID=Asia/Shanghai:20261114T024000\nRRULE:FREQ=DAILY"`
    #    —— 记录里**既无 `expression` 也无 `time`** ⇒ 旧判据 `_spec_of(t) == "10 2 * * *"`
    #    恒不命中 ⇒ 每晚报「未挂载」（假红），连带 derive-1830 / derive-0130 / daily-ingest
    #    的**步 0**（前置检查）每轮 rc=1、整轮 FAIL。**任务从没丢**，是"改了排期没改判据"。
    #    ⇒ 存在性仍按**标题前缀**判（缺任务照样红，不退化成"有就算过"）；时点改由 ④g
    #    `judge_night_schedule()` 判：实际排期必须等于 `EXPECT_TASK_SCHEDULE` 的登记值、
    #    且落在 `NIGHT_SCHEDULE_WINDOW`（01:00~05:00）。
    #    🔴 **以后改夜间排期必须同步改 `EXPECT_TASK_SCHEDULE`**（唯一登记值，见该表注释）。
    ("A-data 夜间运维（02:40 开发轮）", None),
    # ⚠️ 2026-10-19 改名（老板令：**挪到任务看板 + 提示词要写进 Agent 的判断**）：
    #    旧名 `A-data 每日质检 23:00（机械层覆盖 → T1~T10/健康/门禁全量 → 主动筛查）`
    #    → 新名 `A-data 每日数据库质检与运维（23:00）`（看板卡，`mode=dev` + `goalRun`）。
    #    判据仍只锚**稳定前缀** `A-data 每日数据库质检与运维`，不锚易变的副标题/时点后缀。
    # ✅ 2026-10-14 当晚新增（老板直接要求）：**每日复盘** —— 复盘"刚结束的那一天"的
    #    全部工作，**分开发 / 生产两种模式**找不足并登记改进项（自我迭代闭环）。
    #    时点：**老板 2026-10-14 23:2x 指定改到 03:00**（原 01:00）。取舍：仍要等 23:00 质检
    #    （含门禁全量）跑完才读得到结论；与 03:30「原始层补拉」**首尾相接**（复盘只读 + 写
    #    `报告\复盘\`，补拉写原始层/lake ⇒ 不冲突；但**大型日**的会话若要在里面跑
    #    `门禁 --fast`，先看 `内存守卫.py --check`，别与补拉抢内存）。
    #    它与 23:00 质检**不是重复**：质检判"数据/系统对不对"，复盘判"这一天干了什么、缺什么"。
    ("A-data 系统复盘（03:00 开发轮）", "0 3 * * *"),
]

#: 🔴 **夜间任务排期登记表** —— 判据 ④g 的**唯一登记值**（2026-11-14 加；REQ-20261113-06 复盘）。
#:
#: 为什么要有这张表：`EXPECT_TASKS` 的 cron 是"**期望表达式**"，而 DSH 改排期有两条写法 ——
#: `schedule_create` 落 `kind=cron` + `expression`，`schedule_edit --rrule` 落 `kind=rrule` +
#: `rrule`（记录里**没有** `expression`/`time`）。两法并存 ⇒ 同一个"02:40"在存储里有两种形态。
#: 2026-11-13 的假红就是这样来的：排期从 `10 2 * * *` 改成 rrule 02:40，而判据只认 cron 字面量。
#: ⇒ 现在**以本表为登记值**（分钟数，0~1439），判据把实际排期（cron / rrule DTSTART / daily time）
#: 统一归一成"本地每日时刻"再比 —— **排期变了但没人改这张表 = 判红**，这正是我们要的守卫。
#:
#: 🔴 **改排期时同步哪里**（下次别再脱钩）：
#:   ① 本表对应行的 `minute`（唯一登记值）＋ 该行 `text`/`source` 的出处说明；
#:   ② 若排期变更来自老板/幕僚的决定 ⇒ 同步 `.agents\prompts\每日质检_0210.md`（夜间轮任务书
#:      正文里写着的时点）与台账（`REQ-*` 备注，留回滚值）；
#:   ③ 改完跑 `%PY% scripts\v2\质检\日更自动化体检.py`（rc=0）与 `--self-test`（④g-1~④g-7、④-归一）。
#:   只改 ① 不改 ②③ ⇒ 判据绿了但任务书/台账又说另一个时点 —— 那是另一种脱钩。
EXPECT_TASK_SCHEDULE: dict[str, dict[str, object]] = {
    "A-data 夜间运维（02:40 开发轮）": {
        "minute": 2 * 60 + 40,          # = 02:40
        "text": "02:40（`DTSTART;TZID=Asia/Shanghai:20261114T024000` + `RRULE:FREQ=DAILY`）",
        "source": ("REQ-20261113-06：2026-11-13 11:48 夜间轮 02:10→02:40 **错峰**"
                   "（schedule-f0de9b97-2063-4c11-8098-b77e1047db77；prompt/title/target 未动）。"
                   "**旧值/回滚值 = 02:10 = cron `10 2 * * *`**（回滚要老板拍板，见 REQ 备注）。"),
    },
    "A-data 系统复盘（03:00 开发轮）": {
        "minute": 3 * 60,               # = 03:00
        "text": "03:00（cron `0 3 * * *`）",
        "source": ("老板 2026-10-14 23:2x 令：复盘从 01:00 改到 **03:00** —— 要等 23:00 质检"
                   "（含门禁全量）跑完才读得到结论；与 03:30 原始层补拉首尾相接。"),
    },
}

#: ④g 的**夜间窗口**（闭区间，分钟数）：实际排期与登记值**都**必须落在里面。
#: 为什么 01:00~05:00：夜间链 = 01:30 派生 / 02:40 运维 / 03:00 复盘 / 03:30 补拉；被改到白天
#: 会与写锁抢，而且"晚上那段没人看"这种失效从读数上根本看不出来 ⇒ 必须显式判红。
NIGHT_SCHEDULE_WINDOW = (1 * 60, 5 * 60)

#: **Windows 计划任务**（机械式更新的载体）—— 2026-10-14 老板定"机械式下沉 Windows"。
#: 值 = `/TR` 里必须出现的字面量（None = 只要任务在挂）。
#: 为什么必须核：这类自动化的失效形态是"**任务在、参数被改掉**"或"**脚本改了名、任务照跑但全败**"
#: （与 ⑤b 同族）；而机械层一旦不跑，**数据就不更新**，质检却可能全绿（它只读已有数据）。
EXPECT_WIN_TASKS = {
    # 🔴 **2026-10-17 异步两族（老板令）**：原来一条 `--phase main`（19 步全链）现在拆成两族、
    #    各自成一个任务 —— ① ingest（拉取族，盘后 17:00）保**原始层/事实层新鲜度**；
    #    ② derive（派生族，夜间 01:30）做**业务层**重计算。
    #    ⚠️ 这两条判据**在装配完成前会判红**，那是如实反映（编排确实还没落地）而不是判据坏了：
    #    装配 = 新注册 S4U 任务 ⇒ 需要提权 ⇒ 载体 `scripts\v2\安装编排任务.ps1`（幂等；
    #    未提权时 fail-closed 退出 2、不做任何修改）。修法就一句话：以管理员跑一次它。
    "A-data 日更机械": "--phase ingest",
    "A-data 业务层派生": "--phase derive",
    # 🔴 **2026-11-02 老板令：「不再接受每小时更新，加密统一时间更新一整天」**
    #    ⇒ 加密从"每小时滚动"改成"每天一次集中批处理"，且**必须有它自己的定时载体**：
    #    ① `A-data 加密日批` = 每日 08:15 `--phase cryptobatch`（强制入口、不过闸）—— **主载体**
    #    ② `A-data 加密机械` = 每日 11:15 / 15:15 `--phase crypto`（带闸）—— **只作重试兜底**
    #    为什么必须单列一条（2026-11-02 实测事故）：改造后"每天一次"曾**只寄生在小时任务上**
    #    （靠小时任务撞闸），而那天 08:25 一次 `--self-test` 把当天 6 次额度烧光 ⇒ 09/10/11 点
    #    三轮全 0 步 ⇒ UTC 11-01 的原始层/事实层/业务层整天没落，最后人工现拉 7,310 个请求。
    #    ⚠️ 本行在**载体装好之前会判红**（装配 = 管理员跑
    #       `powershell -ExecutionPolicy Bypass -File scripts\v2\安装编排任务.ps1 -CryptoDaily`）
    #       —— 那是如实反映"没有定时载体"，不是判据坏了。见 DEF-20261102-05。
    "A-data 加密日批": "--phase cryptobatch",
    "A-data 加密机械": "--phase crypto",        # 每日 11:15 / 15:15 两次带闸重试（旧：每小时）
    "A-data 期货机械": "--phase futures",
    "A-data 研报机械": "--phase research",
    "A-data 原始层补拉": "--phase rawbackfill",
    "A-data 月度池刷新": "--phase pools",        # 2026-10-18 起触发器 = **每日 09:00 探测**
    #   （旧 = 每月**日历日 1 日** ⇒ 1 日非交易日就整月跳过：2026-11-01 是周日、
    #    2026-10-01 亦非交易日且 10 月首个交易日是 **10-08**）。守卫 `日更机械.pools_guard`
    #    收敛到「本月首个交易日当天或之后 + 本月尚未成功刷新」；触发器改动在
    #    `scripts\v2\安装编排任务.ps1 -PoolsProbe`（需提权执行）。
    "A-data backup auto": None,
    # 🆕 2026-10-15（老板批 a）：原始层大域单列 `raw` 档 ⇒ **每周**跑一次。
    #    为什么必须核：主档（light/full）**跳过** `D:/A-data/raw/{ashare_minute,crypto}`
    #    ⇒ 若这个任务丢了，**原始层就完全没有备份**，而源侧窗口极短（腾讯 m1 ~3.3 日）
    #    ⇒ 不可再生 ⇒ 这是"静默失去备份"的典型形态（质检只读在役数据，看不出来）。
    "A-data backup raw": "--tier raw",
    # 🔄 2026-10-16（老板令）：**删除从"常驻任务"改成"周末夜间的一次性窗口"** ⇒
    #    这里**不再**核「A-data backup prune」（它已撤掉：常驻任务会天天在白天抢 G: 的机械盘
    #    IOPS —— 实测删除 55 项/秒、一份 110,487 个条目 ⇒ 18~33 分钟/份）。
    #    新机制的载体 = `scripts\v2\备份删除窗口.py`（一次性任务，排到周末 00:30，跑完自删）。
    #    ⚠️ 它的"在不在"**不是恒定事实**（存量清零后就没有任务）⇒ 不能放进这张表，
    #    只能按"存量 vs 排期"判 —— 判据在 `质检\备份体检.py` **B11**（代理该脚本的 --status）。
    "A-data review ingest": None,
}

#: **插件载体**（DSH `apps\dsh_data_daily\tasks.json`）的等价期望表（2026-11-03，DEF-20261103-05）。
#: 值 = 该 Windows 任务在插件侧对应的 **task id 列表**；`None` = **已取消/不判**。
#: 🔴 与 `EXPECT_WIN_TASKS` **一一对应**（`--self-test` ㉕ 钉死：两张表的键集必须相等，
#:    少一条或多一条都判红 —— 防"迁移后只改了一张表、另一张悄悄过期"）。
EXPECT_PLUGIN_TASKS: dict[str, list[str] | None] = {
    "A-data 日更机械": ["daily-ingest"],
    # 派生族在插件侧拆成两个时点（01:30 夜间 + 18:30 盘后）
    "A-data 业务层派生": ["derive-0130", "derive-1830"],
    "A-data 加密日批": ["crypto-batch"],
    # ⚠️ 待补：老板 2026-11-03 拍板「要补回」（DEF-20261103-10 已记施工清单），
    #    本轮不执行 ⇒ 这两条 id 在 tasks.json 里**还不存在**，⑦ 会如实判红并点名该单。
    # 🔴 2026-12-23（WAIT-20261222-01）：`crypto-retry-1115` 已删（cryptofact 10:40 最坏 150min
    #    与 11:15 同域重试必撞 ⇒ rc=3 饿死）；重试只剩 15:15 一条 —— 载体仍在，只是少一个槽。
    "A-data 加密机械": ["crypto-retry-1515"],
    "A-data 期货机械": ["futures"],
    "A-data 研报机械": ["research"],
    "A-data 原始层补拉": ["rawbackfill"],
    "A-data 月度池刷新": ["pools"],
    "A-data backup auto": ["backup-auto"],
    "A-data backup raw": ["backup-raw"],
    # 老板 2026-11-03 已明确**取消**（"每 30 分钟回看采集"不再补回）⇒ 插件档下**不判**。
    "A-data review ingest": None,
}

#: 插件任务文件（唯一来源 = 插件包自己的 `tasks.json`；`ADATA_DAILY_TASKS_JSON` 可覆盖，供自检用）
PLUGIN_TASKS_JSON = pathlib.Path(os.environ.get("ADATA_DAILY_TASKS_JSON")
                                 or (ROOT / "apps" / "dsh_data_daily" / "tasks.json"))

#: 🔴 **文档登记表 ↔ tasks.json 双向判据**（2026-11-04 加，DEF-20261103-10 验收 ③）。
#: 病灶：迁载体时"文档里那张任务登记表"是最容易漏改的一处 —— 2026-11-03 迁移后插件侧 10 条、
#: 文档仍写 11 条 Windows 任务，「加密机械 11:15/15:15」一度**只存在于文档**（现象 1）。
#: 判据 = 两标记之间的 `| \`<task-id>\` |` 行集合 **必须等于** `tasks.json` 的 id 集合（双向）。
#: 维护：加/删任务 ⇒ **同一次改动里**同时改 `tasks.json` 与 `.agents\docs\日更编排.md` §2.1。
DOC_TASKS_MD = ROOT / ".agents" / "docs" / "日更编排.md"
DOC_TASKS_BEGIN = "<!-- PLUGIN_TASKS_BEGIN -->"
DOC_TASKS_END = "<!-- PLUGIN_TASKS_END -->"
_DOC_TASK_ROW = re.compile(r"^\|\s*`([a-z0-9][a-z0-9\-]*)`\s*\|")


def doc_plugin_ids(text: str | None = None) -> tuple[set[str], str]:
    """→ (文档 §2.1 登记表里的插件 task id 集合, 说明)。**纯函数**（`text` 可注入，供自检用）。

    只认**两个标记之间**、且**首列就是反引号 id** 的行 ⇒ 表格里其它说明列不会被误当 id。
    标记缺失/表为空 ⇒ 返回 `(set(), 原因)`，由 ⑪ **判红**（fail-closed：认不出就等于没登记）。
    """
    if text is None:
        try:
            text = DOC_TASKS_MD.read_text(encoding="utf-8", errors="replace")
        except OSError as e:                                        # noqa: BLE001
            return set(), f"读不到 {DOC_TASKS_MD.name}：{type(e).__name__}"
    a, b = text.find(DOC_TASKS_BEGIN), text.find(DOC_TASKS_END)
    if a < 0 or b < 0 or b < a:
        return set(), "缺标记 `<!-- PLUGIN_TASKS_BEGIN/END -->`"
    body = text[a + len(DOC_TASKS_BEGIN):b]
    ids = {m.group(1) for ln in body.splitlines()
           for m in [_DOC_TASK_ROW.match(ln.strip())] if m}
    return ids, f"登记表 {len(ids)} 条"

#: 每个**独立任务**的提示词里必须点名的脚本（防治"任务在、内容被改空"）——
#: 与 ⑤b（配方步骤的关键参数）同性质，只是作用在"独立任务"而不是"配方步骤"上。
#: 2026-10-14：原「A-data 期货域日更」已下沉 Windows ⇒ 该条随之删除（改由 EXPECT_WIN_TASKS 的
#: `--phase futures` 参数保证"那一步真被跑到"）。
#: 🔴 **夜间任务书里「已废口径」的命令片段**（判据 ④e，2026-11-02 加）。
#: 起因（现场实测）：11-01 02:10 轮的任务书仍在教「必须先补跑 `--phase cryptonight`」，
#: 而 2026-10-31 老板令已把每小时加密取数整个废掉 ⇒ 执行会话只能临场判断"不跑"。
#: ④d 只核关键词在不在，**核不出"在教一条已废的命令"** ⇒ 补这条。
#: 维护口径：某个 phase/旗标被废时，**同一次改动里**在这里登记一行（否则判据会静默过期）。
DEPRECATED_CMDS: list[tuple[str, str]] = [
    ("日更机械.py --phase cryptonight",
     "2026-10-31 老板令已废每小时加密取数；现口径 = --phase cryptobatch"
     "（--phase crypto 是带闸入口），cryptonight 只作手动补跑/兜底"),
    ("门禁.py --fast",
     "`--fast` 是历史旗标（只跳 1 个域 ≈ 全量）；分档用 --sec / --dev / --affect / 无旗标"),
]

#: 同一行带这些词 ⇒ 视为「在提醒后人别用」，不算教人跑（防误报）。
DEPRECATED_CMD_EXEMPT: tuple[str, ...] = (
    "不加", "不要", "别用", "已废", "废弃", "历史旗标", "不是必做", "只作", "只保留作", "不再",
)


TASK_REQUIRED: dict[str, list[str]] = {
    # 复盘任务必须点名驱动脚本与产物路径：否则"任务在、内容被改空"会静默变成
    # "每天晚上有人复盘"的假象（⑤ 只核路径存在性，核不出"提示里根本没提"）。
    # 2026-10-17 追加：提示词必须点名 **会话收尾** 与 **会话阅读** ——
    #   · `会话收尾` = 机械层「读当天所有会话 → 抽待办/错误面/技能面/收尾清单」的载体
    #     （老板 2026-10-17 的核心要求：读会话原文、结合子代理回复与缺陷单做当日收尾）；
    #   · `会话阅读` = 判断篇的必填节（老板原话「你不读有个屁用啊」⇒ 判据 `check_reading`）。
    #   删掉任一即 ④ 判红 —— 防"提示词被改瘦 ⇒ 链路退化成只跑数据"。
    "A-data 系统复盘（03:00 开发轮）": ["scripts\\v2\\复盘.py", "报告\\复盘", "会话收尾", "会话阅读"],
}


#: `schtasks` 明确"任务不存在"的输出特征（中文 / 英文两套都收）。
#: ⚠️ 必须与"查询本身失败"区分开 —— 见 `_win_tasks()` 的根因注释与 `looks_missing()`。
#:
#: 🔴 **2026-10-20 修（误报机理，实测）**：原口径含裸的 `"找不到"`，而 `schtasks` 在**环境受限**时的
#:    报错是 `ERROR: The system cannot find the path specified.` / 中文 `错误: 系统找不到指定的路径。`
#:    —— 里面**就含"找不到"** ⇒ 被当成"任务不存在" ⇒ ⑦ 报 10 条任务"未挂载"、⑦b 全红；
#:    而现场真值是 **11 条任务全在挂且 Ready**（宿主 `Get-ScheduledTask` 交叉核对）。
#:    真·"任务不存在"的特征是 **指定的文件 / the file specified**（schtasks 找不到任务的 XML），
#:    与"指定的**路径**"只差一个词 —— 这里必须逐字锚定，不许用泛化的"找不到"。
_MISSING_HINTS = ("指定的文件", "the file specified", "does not exist", "不存在该任务")


def looks_missing(txt: str) -> bool:
    """`schtasks` 输出是否**明确**表示"任务不存在"（纯函数，`--self-test` 钉死负例）。

    只认"指定的**文件** / the file specified"这一族 —— **不认**泛化的"找不到"：
    环境受限时 schtasks 报的是"找不到指定的**路径**"，那是**查询失败**，不是任务不存在。
    """
    t = (txt or "").lower()
    return any(h.lower() in t for h in _MISSING_HINTS)


#: 计划任务定义的**权威来源**（Task Scheduler 落盘的 XML，`schtasks` 自己也是读它）。
_TASKS_DIR = pathlib.Path(r"C:\Windows\System32\Tasks")


def _task_xml_text(name: str) -> str | None:
    """直读任务定义 XML → (`原文` | `""` = 任务不存在 | `None` = 读不到)。

    🔴 **为什么不用 `schtasks /query /tn <名> /xml`（2026-10-20 实测）**：
       本机由 **python 子进程** 调 `schtasks` **恒失败**（rc=1，
       `ERROR: The system cannot find the path specified.`；宿主 pwsh 直跑正常、
       计划任务自身环境正常），`/query /xml` 同样失败 ⇒ ⑦b 的 `<LogonType>` 一路读不到、
       **天天 fail-closed 判红**（判据在报警，但报的是"读不到"而不是真实形态）。
       改读 XML 文件**不依赖那个环境**，且取到的字段更全（`<Command>`/`<Arguments>`/`<LogonType>`
       /`<StartWhenAvailable>`/`<Enabled>` 一次到位）。

    ⚠️ **只许按名直读，不能 `os.listdir`**：实测 `os.listdir(r"C:\\Windows\\System32\\Tasks")`
       抛 `PermissionError [WinError 5] 拒绝访问`，而**同目录下 `open('<任务名>')` 可读**。
       ⇒ ⑦/⑦b 只能核 `EXPECT_WIN_TASKS` 名单内的任务（名单外的本来也不需要判）。
    """
    try:
        raw = _TASKS_DIR.joinpath(name).read_bytes()
    except FileNotFoundError:
        return ""                      # 文件不存在 = 任务确实没挂载（权威结论）
    except Exception:                  # noqa: BLE001  权限/占用等 ⇒ "读不到"，交上层判查询失败
        return None
    for enc in ("utf-16", "utf-8-sig", "utf-8"):
        try:
            txt = raw.decode(enc)
        except Exception:              # noqa: BLE001
            continue
        if "<Task " in txt:
            return txt
    return None


def _tr_from_xml(txt: str) -> str:
    """从任务 XML 拼出等价 `/TR`（`<Exec><Command>` + `<Arguments>`）。"""
    def _g(tag: str) -> str:
        m = re.search(rf"<{tag}>([^<]*)</{tag}>", txt or "")
        return (m.group(1) if m else "").strip()

    cmd, args = _g("Command"), _g("Arguments")
    if not cmd:
        return ""
    return (cmd + " " + args).strip() if args else cmd


def _xml_enabled_state(txt: str) -> str:
    """XML → 启用态（`<Enabled>false</Enabled>` ⇒ `Disabled`；缺席/true ⇒ `Enabled`）。"""
    m = re.search(r"<Enabled>\s*([^<]*?)\s*</Enabled>", txt or "", re.I)
    v = (m.group(1) if m else "").strip().lower()
    return "Disabled" if v in ("false", "0") else "Enabled"


def _plugin_tasks() -> tuple[dict[str, dict], str]:
    """→ ({插件任务 id: 任务对象}, 错误原因)。

    🔴 **2026-11-03（DEF-20261103-05）**：日更载体已从 Windows 计划任务迁到 DSH 插件
    （`apps\\dsh_data_daily\\tasks.json`）⇒ 判据必须认**当前载体**，否则 ⑦/⑦b/⑦b-2
    对着 11 条 `Disabled` 的旧任务每轮判红 ⇒ 编排器 step 0 恒 FAIL ⇒ **真红被假红淹没**。

    读不到 / 解析失败 / 一条任务都没有 ⇒ 返回 `({}, 原因)`，由调用方**回落 Windows 档**
    （fail-closed：认不出载体时不许当"插件在跑"）。
    """
    if not PLUGIN_TASKS_JSON.is_file():
        return {}, f"插件任务文件不存在：{PLUGIN_TASKS_JSON}"
    try:
        doc = json.loads(PLUGIN_TASKS_JSON.read_text(encoding="utf-8"))
    except Exception as e:                                          # noqa: BLE001
        return {}, f"插件任务文件解析失败：{type(e).__name__}: {e}"
    tasks = doc.get("tasks") if isinstance(doc, dict) else None
    if not isinstance(tasks, list) or not tasks:
        return {}, "插件任务文件里没有 tasks 数组（或为空）"
    out = {}
    for t in tasks:
        if isinstance(t, dict) and t.get("id"):
            out[str(t["id"])] = t
    return out, ""


def daily_carrier() -> tuple[str, str]:
    """→ (`"plugin"` | `"win"`, 说明)。`ADATA_DAILY_CARRIER=win|plugin|auto`（缺省 auto）。

    auto 口径：**插件里有 ≥1 条 enabled 任务 ⇒ 认插件**（迁移后就是这种形态）；
    否则回落 Windows 档（迁移前的形态 / 插件没装）。两条都不认 ⇒ 仍走 Windows 档
    （那时 ⑦ 会如实报"未挂载"，不会静默变绿）。
    """
    want = (os.environ.get("ADATA_DAILY_CARRIER") or "auto").strip().lower()
    if want in ("win", "windows", "task"):
        return "win", "环境变量强制 Windows 档"
    if want in ("plugin", "dsh"):
        return "plugin", "环境变量强制插件档"
    tasks, why = _plugin_tasks()
    n_on = sum(1 for t in tasks.values() if t.get("enabled") is True)
    if n_on:
        return "plugin", f"插件 tasks.json 有 {n_on} 条 enabled（共 {len(tasks)} 条）"
    return "win", (f"插件档不可用（{why}）" if why else "插件任务全未启用") + " ⇒ 回落 Windows 档"


def _win_tasks() -> tuple[dict[str, str], list[str], dict[str, str]]:
    """→ ({任务名: Task To Run 命令行}, [**查询失败**的任务名], {任务名: 启用态原文})。

    ⚠️ 默认 `/fo CSV` 只有 3 列（TaskName/Next Run Time/Status），**拿不到 `/TR`**
    ⇒ 必须用 LIST/verbose 解析 `Task To Run:`（判据要核的是"参数有没有被改掉"）。

    🔴 **2026-10-18（包 B / D-01）：同一次查询里一并取启用态**
    —— `schtasks /query /tn <名> /fo LIST /v` 的人读表里就有
    `Scheduled Task State:`（实测值 `Enabled` / `Disabled`）与 `Status:`
    （实测：**被禁用的任务照样打印 `Task To Run:`**，所以只看 `/TR` 判不出"被禁"）。
    本函数**不额外多跑一次 schtasks**（10 个任务 × 重试 3 次已经够贵）。

    🔴 **2026-10-14 实测事故（本函数是起因）**：原实现把"`schtasks` 返回非 0 / 输出里没有
    `TaskName`"**一律当成"任务未挂载"**。而 `schtasks` 在**并发/瞬时**情况下会偶发失败
    ⇒ 报出"`A-data backup auto：未挂载（或查不到）`"这种**假红**（几分钟后同一判据 PASS）。
    后果不只是噪声：编排器把第 0 步设为关键步 ⇒ 假红 ⇒ **依赖链 fail-closed ⇒
    整条 A 股主链当天全被跳过**（数据没拉/没入库/没派生/没算指标）。
    ⇒ 现口径：**重试 3 次**；只有拿到"明确不存在"的特征串才判红；其余情况归入"查询失败"，
    由判据**显式报出但不判红**（既不掩盖，也不误伤）。
    """
    out: dict[str, str] = {}
    states: dict[str, str] = {}
    qfail: list[str] = []
    for name in EXPECT_WIN_TASKS:
        tr, missing = "", False
        for attempt in range(3):
            try:
                r = subprocess.run(["schtasks", "/query", "/tn", name, "/fo", "LIST", "/v"],
                                   capture_output=True, text=True, encoding="utf-8",
                                   errors="replace", timeout=60)
            except Exception:                                       # noqa: BLE001
                time.sleep(1)
                continue
            txt = (r.stdout or "") + (r.stderr or "")
            if "Task To Run:" in txt:
                for ln in txt.splitlines():
                    s = ln.strip()
                    if s.startswith("Task To Run:"):
                        tr = ln.split(":", 1)[1].strip()
                    elif s.startswith("Scheduled Task State:"):
                        states[name] = ln.split(":", 1)[1].strip()
                    elif s.startswith("Status:") and name not in states:
                        # `Status:` 是人读表里的另一处同义读数（Disabled 时两处都是 Disabled）
                        states[name] = ln.split(":", 1)[1].strip()
                break
            if looks_missing(txt):
                missing = True
                break
            time.sleep(1)                       # 既非成功也非"不存在" ⇒ 查询失败，重试
        if not tr and not missing:
            # 🔴 2026-10-20：schtasks 在**本机会话的 python 子进程**里恒失败（见 `_task_xml_text`），
            #    先直读任务 XML 兜住 —— 它是 Task Scheduler 的权威定义，不比人读表差。
            #    三种结果必须分开，否则又会退化成"把查询失败当没挂载"：
            #      有 XML      ⇒ 取到 `/TR` 等价物 + 启用态；
            #      文件不存在  ⇒ **真·未挂载**（判红，这是本条判据存在的理由）；
            #      读不到      ⇒ 「查询失败」（显式报出、不判红）。
            xml = _task_xml_text(name)
            if xml:
                tr = _tr_from_xml(xml)
                states[name] = _xml_enabled_state(xml)
            elif xml == "":
                missing = True
            else:
                qfail.append(name)              # 重试后仍查不到 ⇒ 报"查询失败"（不判红）
        if missing:
            states.setdefault(name, "")
        out[name] = tr
    return out, qfail, states


def _run(cmd: list[str], timeout: float | None = None) -> tuple[int, str]:
    """跑一个子进程取 (rc, 文本)。

    `timeout` 只给 ⑬（node 用例，≈20 s）用：超时**不许挂死体检**，按 rc=124 返回
    （与 PowerShell/门禁的"超时"口径一致，调用方按红处理）。
    """
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired as e:
        _txt = ""
        for _k in ("stdout", "stderr"):
            _v = getattr(e, _k, None)
            if isinstance(_v, bytes):
                _txt += _v.decode("utf-8", "replace")
            elif isinstance(_v, str):
                _txt += _v
        return 124, _txt + ("\n[超时] 命令 %s 超过 %s 秒" % (cmd[0], timeout))
    return p.returncode, (p.stdout or "") + (p.stderr or "")


# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("日更自动化体检")
_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）


def _spec_of(t: dict) -> str:
    """任务的周期规格：`cron` 直接用；`daily HH:MM:SS` 归一成 5 段 cron。

    为什么需要（2026-10-13 实测）：`schedule_create --daily` 落库时 `expression` 是 **None**、
    只有 `time`（如 `03:30:00`）＋ `timeZone` ⇒ 判据若只认 `expression`，
    会把"已经挂上了"误报成"未挂载"（假红）。
    """
    expr = (t.get("expression") or "").strip()
    if expr:
        return expr
    hhmmss = (t.get("time") or "").strip()
    parts = hhmmss.split(":")
    if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
        return f"{int(parts[1])} {int(parts[0])} * * *"
    return ""


# ── ④g 夜间排期 ↔ 登记值（2026-11-14 加；REQ-20261113-06 复盘）─────────────────────
# 真实病因（别再重犯）：判据把"期望"写成 cron 字面量，而 DSH 的排期有**三种存储形态**
# （cron `expression` / rrule `DTSTART` / daily `time`）。同一时刻换个 API 写法就换个形态 ⇒
# 判据要么假红（本次：02:40 用 rrule 落库，cron 匹配恒空），要么被迫写三份期望（维护不了）。
# ⇒ 统一归一成"**本地每日时刻（分钟数）**"再比；登记值只在 `EXPECT_TASK_SCHEDULE` 一处。
_RRULE_DTSTART_RE = re.compile(
    r"DTSTART(?:;(?P<params>[^:\n]*))?:(?P<dt>\d{8}T\d{4,6})(?P<z>Z?)")


def _fmt_minutes(minutes: int) -> str:
    """分钟数 → `HH:MM`（判词与人读视图共用，避免各写一份格式化）。"""
    hh, mm = divmod(int(minutes), 60)
    return "%02d:%02d" % (hh, mm)


def _expr_minutes(expr: str) -> int | None:
    """`M H * * *` 形式的 cron → 分钟数；**非"每日固定时刻"**（含星期/日期限制）返 None。

    单独抽出来是为了让 `task_time_of()`（读实际排期）与 ④ 的期望比对（读 `EXPECT_TASKS`）
    **共用同一份解析** —— 两处各写一份就会像 2026-11-13 那样，一处认 cron、一处只认字面量。
    """
    parts = (expr or "").split()
    if len(parts) != 5:
        return None
    mn, hr, dom, mon, dow = parts
    if mn.isdigit() and hr.isdigit() and all(p == "*" for p in (dom, mon, dow)):
        return int(hr) * 60 + int(mn)
    return None


def task_time_of(t: dict) -> tuple[int | None, str, str]:
    """任务的**每日本地时刻**（0~1439 分钟）→ `(minutes | None, form, why)`。

    `form` ∈ `rrule` / `cron` / `daily` / `unknown`；`why` = 人读证据（判词里要能看出读到了什么）。

    ⚠️ **认不出就返回 None**（调用方 fail-closed 判红）：排期形态是本脚本能判的前提，
    形态变了必须有人改判据，不许"读不出 ⇒ 跳过"。
    """
    rr = str(t.get("rrule") or "").strip()
    if rr:
        m = _RRULE_DTSTART_RE.search(rr)
        if not m:
            return None, "rrule", "rrule 里读不出 DTSTART（实得 %r）" % rr[:100]
        params = m.group("params") or ""
        tz_m = re.search(r"TZID=([^;]+)", params)
        tz = (tz_m.group(1) if tz_m else "").strip()
        up = rr.upper()
        if "FREQ=DAILY" not in up:
            tail = rr.split("RRULE:")[-1][:80] if "RRULE:" in up else "缺 RRULE 行"
            return None, "rrule", "不是 FREQ=DAILY（实得 %s）" % tail
        if re.search(r"BY(?:DAY|MONTHDAY|MONTH|YEARDAY|WEEKNO|SETPOS|HOUR|MINUTE)=", up):
            return None, "rrule", "RRULE 带 BY* 限制，归不一到每日固定时刻"
        if tz and tz.upper().replace("-", "/") not in ("ASIA/SHANGHAI", "UTC"):
            return None, "rrule", "DTSTART 时区 = %s（不是本机 Asia/Shanghai）" % tz
        dt = m.group("dt")
        minutes = int(dt[9:11]) * 60 + int(dt[11:13])
        utc = m.group("z") == "Z"
        if utc:
            minutes = (minutes + 8 * 60) % 1440      # UTC → Asia/Shanghai（UTC+8，无夏令时）
        why = "DTSTART %sT%s%s%s" % (dt[:8], dt[9:],
                                     "Z" if utc else ("（TZID=%s）" % tz if tz else ""),
                                     "；UTC+8 已转本地" if utc else "")
        return minutes, "rrule", why
    expr = str(t.get("expression") or "").strip()
    if expr:
        minutes = _expr_minutes(expr)
        if minutes is None:
            return None, "cron", "cron %r 不是「每日固定时刻」（需 `M H * * *`，dom/mon/dow 必须全 *）" % expr
        return minutes, "cron", "expression `%s`" % expr
    hhmmss = str(t.get("time") or "").strip()
    parts = hhmmss.split(":")
    if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
        return int(parts[0]) * 60 + int(parts[1]), "daily", "time `%s`" % hhmmss
    return None, "unknown", "记录里 rrule/expression/time 皆无（kind=%r）" % t.get("kind")


def display_schedule(t: dict) -> str:
    """人读视图用的一行排期 `HH:MM（form）` —— **只显示，不参与判据**。

    为什么需要（2026-11-14）：rrule 形态的任务 `expression` 是 None，人读视图原样印
    `cron None` —— 看起来像缺陷，实际是排期存在另一种形态里（与本次假红同一个根因）。
    """
    minutes, form, _why = task_time_of(t)
    if minutes is not None:
        return "%s（%s）" % (_fmt_minutes(minutes), form)
    return str(t.get("expression") or "")


def judge_night_schedule(tasks: list[dict], name: str, registered: int, *,
                         window: tuple[int, int] = NIGHT_SCHEDULE_WINDOW,
                         source: str = "") -> tuple[list[str], dict]:
    """④g：夜间任务**存在性 + 实际排期 ↔ 登记值 + 夜间窗口** 三合一守卫（纯函数）。

    返回 `(fails, evidence)`；判据主流程与 `--self-test` **共用这一个函数**（防两套口径）。

    三条判据（**缺一不算过**；不做"有就算过"的退化）：
      ① 按**标题前缀**找到任务 —— 没有 ⇒ 红（夜间任务丢了 = 夜里无人值守）；
      ② 实际排期**等于登记值** `registered` —— 不等 ⇒ 红，判词写清「改了什么 / 登记值 / 怎么同步」；
      ③ 实际排期（及登记值本身）**落在** `window`（默认 01:00~05:00）—— 越窗 ⇒ 红（防止改到白天还判绿）。
    排期**读不出** ⇒ 红（fail-closed：认不出不等于通过）。
    """
    ev: dict = {
        "title": name,
        "registered": int(registered),
        "registered_text": _fmt_minutes(registered),
        "window": [_fmt_minutes(window[0]), _fmt_minutes(window[1])],
        "source": source,
        "hits": [],
    }
    fails: list[str] = []
    if not (window[0] <= int(registered) <= window[1]):
        fails.append(
            "④g 登记值 %s **越出夜间窗口 %s~%s** —— 先把 `EXPECT_TASK_SCHEDULE` 的登记值改回窗口内"
            "（不许把白天登记成夜间）" % (_fmt_minutes(registered), _fmt_minutes(window[0]),
                                    _fmt_minutes(window[1])))
    hits = [t for t in tasks if str(t.get("title") or "").startswith(name)]
    if not hits:
        fails.append(
            "④g 未挂载「%s」—— 夜间任务丢了 = 夜里无人值守（登记值 %s）；用 "
            "`task_board_create --schedule` 或 `schedule_create` 重建，并确认排期 = 登记值"
            % (name, _fmt_minutes(registered)))
        return fails, ev
    for t in hits:
        minutes, form, why = task_time_of(t)
        ev["hits"].append({
            "title": t.get("title"), "source": t.get("_source"),
            "minutes": minutes,
            "actual": None if minutes is None else _fmt_minutes(minutes),
            "form": form, "why": why,
        })
    readable = [h for h in ev["hits"] if h["minutes"] is not None]
    # 顶层再放一份「实际」便于 `--json` 消费方（人读视图自己也印，两者同源）；多命中取第一个可读。
    ev["actual"] = readable[0]["actual"] if readable else None
    ev["form"] = readable[0]["form"] if readable else None
    if not readable:
        fails.append(
            "④g 「%s」排期**读不出**（%s）—— fail-closed：认不出不等于通过；任务形态变了就先修"
            " `task_time_of()`/`EXPECT_TASK_SCHEDULE`" %
            (name, "；".join("%s: %s" % (h.get("form"), h.get("why")) for h in ev["hits"])))
        return fails, ev
    if not any(h["minutes"] == int(registered) for h in readable):
        got = "；".join("%s（%s，%s）" % (h["actual"], h["form"], h["title"]) for h in ev["hits"])
        fails.append(
            "④g 「%s」排期与**登记值不一致**：实际 %s，登记值 %s。"
            "→ 本次是**有意改排期**就同步三处：① 本脚本 `EXPECT_TASK_SCHEDULE` 的「%s」行"
            "（唯一登记值）② `.agents\\prompts\\每日质检_0210.md`（任务书里写着的时点）"
            "③ 台账 `REQ-*` 备注（留旧值/回滚值）；→ 若是**误改**就 `schedule_edit` 改回 %s。"
            "改排期不改本表 = 下次继续脱钩。"
            % (name, got, _fmt_minutes(registered), name, _fmt_minutes(registered)))
    for h in readable:
        if not (window[0] <= h["minutes"] <= window[1]):
            fails.append(
                "④g 「%s」**实际排期 %s 越出夜间窗口 %s~%s** —— 改回窗口内并同步登记值"
                % (name, h["actual"], _fmt_minutes(window[0]), _fmt_minutes(window[1])))
    return fails, ev


# ── ⑥ 的第三类载体：正本任务书（2026-11-14 加，幕僚 Lead 授权）────────────────────
# 真实病因：幕僚 Lead 把 3 张固定轮的 DSH 卡片改成**薄入口**（只留「读正本 + 台账写权 +
# 清单优先」），步骤号/脚本名随之下沉到 `.agents\prompts\` 正本 —— 而旧 ⑥ 只读
# 「卡片 prompt + 日更机械.py 源码」⇒ 同一份覆盖判据突然报 ⑩e/⑩f 未覆盖（实测：新卡片
# prompt 对 `⑩/⑩e/⑩f/内容指纹/元数据一致性` 全 0 命中；器 `日更机械.py` 本就 0 命中）。
# 🔴 口径：**卡片 = 入口，正本 = 步骤真相** ⇒ ⑥ 的输入面必须含正本。
#   ❌ 禁止为了凑绿把步骤锚点塞回卡片（那会把"薄入口"改回去，且判据再次依赖易漂的卡片文本）。
PROMPT_DOCS: tuple[str, ...] = (
    r".agents\prompts\每日质检_0210.md",
    r".agents\prompts\每日复盘_0300.md",
    r".agents\prompts\每日运维_1000.md",
)


def prompt_docs_load(root: pathlib.Path, docs: tuple[str, ...] = PROMPT_DOCS) -> tuple[str, list[str]]:
    """读正本任务书 → `(合并文本, 缺失清单)`。

    **缺失由调用方判红（fail-closed）**：正本是步骤真相，缺了它 ⑥ 只看得到薄入口卡片，
    覆盖判据会静默失明（退化成"卡片写了就算过"）。`docs` 参数只为 `--self-test` 注入夹具。
    """
    chunks: list[str] = []
    missing: list[str] = []
    for rel in docs:
        p = pathlib.Path(root) / rel
        if not p.is_file():
            missing.append(rel)
            continue
        chunks.append(p.read_text(encoding="utf-8"))
    return "\n".join(chunks), missing


def uncovered_steps(steps: list[str], step_scripts: dict[str, set],
                    covered_text: str) -> list[str]:
    """⑥ 覆盖判定的**唯一实现**（主流程与 `--self-test` 共用，防两套口径）。

    口径（2026-11-04 老板批准）：「**步骤号 或 该步骤点名的脚本名** 任一命中」；两者都不命中
    ⇒ 未覆盖。强度不变：`covered_text` 里多一个来源（正本任务书）不会让"谁都没写"的步骤变绿。
    """
    return [s for s in steps
            if s not in covered_text
            and not any(n in covered_text for n in step_scripts.get(s, ()))]


def judge_restartproof(logon_type: str, start_when_available: str) -> tuple[bool, str]:
    """常驻任务的**形态判据**：重启（或没人登录）时还跑不跑？→ (是否合格, 原因)。

    🔴 为什么需要它（2026-10-17，老板当日令"加一道重启也不怕的兜底"）：9 条常驻任务原先
    **一律** `InteractiveToken`（XML 实核），即"只在交互式登录会话里运行"；本机实测
    `AutoAdminLogon` **未配置** ⇒ 一旦重启且没人登录，**整条机械层静默停摆**，
    而所有数据层判据都只读已有数据（可能全绿）⇒ 必须由载体判据单独兜。

    判据（**fail-closed**：读不到就不许当通过）：
      · `<LogonType>` 缺失/为空  ⇒ 不合格（XML 没解析出来，不许静默算过）；
      · `InteractiveToken`       ⇒ 不合格（只在登录会话里跑）；
      · `S4U` / `Password`       ⇒ 合格（"不管用户是否登录都运行"）；
      · 同时要求 `<StartWhenAvailable>true</StartWhenAvailable>`（关机/睡眠错过时点会补跑）。

    ⚠️ 只管**形态**，不管业务：补跑之后每一步做对没做对，由各步自己的判据管。
    """
    lt = (logon_type or "").strip()
    sw = (start_when_available or "").strip().lower()
    if not lt:
        return False, "读不到 `<LogonType>`（XML 解析失败）—— 不许当通过（fail-closed）"
    if lt.lower() == "interactivetoken":
        return False, "`LogonType=InteractiveToken`＝**只在用户登录时运行** ⇒ 重启后没人登录就全线静默停摆"
    if sw != "true":
        return False, f"`StartWhenAvailable={sw or '(缺)'}` ⇒ 关机/睡眠错过时点**不会补跑**"
    return True, f"LogonType={lt} · StartWhenAvailable=true"


def judge_task_enabled(state: str) -> tuple[bool, str]:
    """任务**启用态**判据 → (是否合格, 原因)。纯函数（`--self-test` 钉死负例）。

    🔴 为什么需要（**包 B / D-01，2026-10-18；本会话开局事故的检测盲区**）：
    2026-10-18 开局实测 —— **9 条常驻机械任务全被 `Disable`**（迁移期按令暂停数据更新），
    链路静默停摆，而本体检 ⑦ **全程全绿**：它只解析 `Task To Run:`，而
    **被禁用的任务照样打印 `Task To Run:`**（实测 `WpsWakeWnsLogonTask`：
    `Status: Disabled` + `Scheduled Task State: Disabled` + `Task To Run: "…ksolaunch.exe"…`）
    ⇒ "任务被禁"这类失效对判据**完全不可见**，直到人工发现。

    判据（**fail-closed**：读不到就不许当通过）：
      · `Scheduled Task State=Enabled` ⇒ 合格（缺省读数，实测值）；
      · 兜底读数 `Status=Ready|Running` ⇒ 也合格（**只在权威字段缺席时才会取到** —— 它同样
        排除了"被禁用"；而真被禁用时这两处读数都是 `Disabled`，照样能抓到）；
      · `Disabled` ⇒ **不合格（判红）**：这条链静默停摆，而质检只读旧数据、可能全绿；
      · 空 / 其它认不出的值 ⇒ **不合格**（解析退化不许静默算过）。

    ⚠️ 只管**启用态**，不管"跑起来结果对不对"（那是各步自己的判据 + 备份域 B1 的职责）。
    """
    st = (state or "").strip()
    low = st.lower()
    if low == "enabled":
        return True, "Scheduled Task State=Enabled"
    if low in ("ready", "running"):
        return True, f"Status={st}（权威字段缺席时的兜底读数；未禁用）"
    if low == "disabled":
        return False, ("**任务被禁用**（`Disabled`）—— 该链静默停摆：数据不更新，而质检只读旧数据、"
                       "可能全绿。修法：`Enable-ScheduledTask -TaskName '<名>'`"
                       "（或提权跑 `安装编排任务.ps1 -EnableAll`）")
    if not st:
        return False, "读不到启用态（`Scheduled Task State` / `Status` 都没有）—— 不许当通过（fail-closed）"
    return False, f"认不出启用态 `{st}`（既非 Enabled/Disabled 也非 Ready/Running）—— fail-closed"


def judge_xml_enabled(raw: str) -> tuple[bool, str]:
    """`schtasks /query /tn <名> /xml` 的 `<Enabled>` **交叉核对** → (是否合格, 原因)。

    为什么要有第二条读数（2026-10-18）：⑦ 的启用态来自人读表 `Scheduled Task State`；
    本条来自 **XML**（`_task_xml_flags` 已经为 ⑦b 取了 XML，故**不额外多跑进程**）。
    两处独立取值 ⇒ 任一路径解析退化时另一条仍能兜住。

    口径（**只加严、不误伤**）：实测 —— **被禁用的任务** XML 里有 `<Enabled>false</Enabled>`；
    **启用中的任务**该元素**整条缺席**（本机 10 条任务全缺席）。
    ⇒ 只有**明确读到 false/0** 才判红；缺席 = 启用（不是"读不到就算过"，而是该元素的语义如此：
    缺省即 true；这条也由 `--self-test` 的负例钉死）。
    """
    v = (raw or "").strip().lower()
    if v in ("false", "0"):
        return False, "XML `<Enabled>false</Enabled>` —— **任务被禁用**（第二条独立读数也判红）"
    if v in ("", "true", "1"):
        return True, ("XML `<Enabled>` 缺席 = 启用（实测口径）" if not v else f"XML `<Enabled>{v}`")
    return True, f"XML `<Enabled>{v}`（认不出的值，交由 ⑦ 的权威读数判定）"


def _task_xml_flags(name: str) -> tuple[str, str, str]:
    """从 `schtasks /query /tn <名> /xml` 里取 (LogonType, StartWhenAvailable, Enabled)。

    ⚠️ 读 **XML** 而不是 `/fo LIST /v` 的人读列 —— 后者中英混排（"Logon Mode: Interactive/Background"），
    解析脆弱；XML 是权威且字段名固定。
    ⚠️ `Enabled` 是 2026-10-18（D-01）追加的第三条读数：见 `judge_xml_enabled` 的口径说明。
    🔴 **2026-10-20**：首选**直读 XML 文件**（`_task_xml_text`），读不到才退回 `schtasks /query /xml`
    —— 后者在本机会话的 python 子进程里恒失败（实测），退回只为留住老路径、不改变判据语义。
    """
    txt = _task_xml_text(name)
    if txt is None:                     # 直读失败（权限/占用）⇒ 退回 schtasks（老路径）
        rc, txt = _run(["schtasks", "/query", "/tn", name, "/xml"])
        if rc != 0:
            return "", "", ""
    if not txt:                         # 文件不存在 = 任务没挂载 ⇒ 三字段全空（fail-closed 由 judge_* 判）
        return "", "", ""

    def _g(tag: str) -> str:
        m = re.search(rf"<{tag}>([^<]*)</{tag}>", txt)
        return (m.group(1) if m else "").strip()

    return _g("LogonType"), _g("StartWhenAvailable"), _g("Enabled")


def _night_norm(s: object) -> str:
    r"""夜间判据的**归一化**：去掉 markdown 装饰（反引号 / 星号）与所有空白。

    2026-10-30 实测踩到：schedule 的 prompt 写的是「**禁止 \`ask_user_question\` 阻塞等待**」，
    字面量中间夹了反引号 ⇒ 裸子串匹配「禁止 ask_user_question」判红（**假红**：口径明明写了）。
    归一化只抹掉排版，不抹语义 —— 两个概念仍必须同时出现。
    """
    return re.sub(r"[`*\s]+", "", str(s or ""))


def night_tag_ok(tags: list) -> bool:
    r"""夜间卡是否带「**半夜禁问 + 写待拍板清单**」标签（纯函数，`--self-test` 覆盖）。

    为什么要这条判据（老板 2026-10-26 原话）：「**你这个任务跑在半夜，你使用这种 grill 提问，
    我半夜怎么可能给你做出回复呢？**」「半夜工作的时候，你 grill 之后直接按照你推荐的方向走，
    我给予你授权。」⇒ 半夜的自走是**授权**，不是免责：分叉必须**写下来**（待拍板清单），
    所以标签里两个词都要有 —— 只有"禁问"会让人就地静默不作声。

    ⚠️ 为什么判据锚在 **tags** 而不是 prompt：`task_board_update` 改 prompt 会返回
    `task has already been executed`（卡片首次执行后 prompt 即冻结）⇒ prompt 改不动，
    而 tags 的 `promptPrefix` **每次运行都注入**且在 prompt 之前 —— 这就是现行正本。
    """
    blob = _night_norm(" ".join(str(p) for _n, p in (tags or [])))
    return ("禁止ask_user_question" in blob) and ("待拍板清单" in blob)


def night_prompt_ok(prompt: str) -> bool:
    r"""夜间任务**经 prompt 承载**时，是否带「半夜禁问 + 写待拍板清单」（纯函数，`--self-test` 覆盖）。

    为什么新增（2026-10-30 老板令：两张夜间任务从**任务板卡**搬回 **DSH schedule**，
    `execution=new_session`）：DSH schedule 的记录**没有 tags 字段**
    （`~/.dsh/storages/schedule.json` 只有 `prompt`）⇒ 原 ④c 只查 tags 在新载体上恒为 False，
    要么**假红**（任务明明挂着），要么因为标题前缀对不上而**完全跳过**（假绿）。
    ⇒ 两种载体各查各的正本：看板卡查 tags 的 `promptPrefix`，schedule 查 `prompt` 正文。
    ⚠️ 强度不变：两个词缺任一词仍判红。
    """
    blob = _night_norm(prompt)
    return ("禁止ask_user_question" in blob) and ("待拍板清单" in blob)


#: 群定时任务卡的载体 = **群会话**（DSH 群卡只支持 `target.kind=session` 投回群会话，没有 new 形态）。
#: 2026-12-15（Leader 签，留痕 + 回滚点：「判据锚的是卡该干什么，不是卡长什么样」）：
#: 「群载体 + 有群名 ⇒ 绿」。**负例仍红**：非群会话写死投回（id 不在本表）⇒ 照旧判红。
#: 群会话 id 来源：MagicOS 群（`回看.py` 的群会话 id 与 `报告\复盘\` 里的「群」段一致）。
GROUP_SESSION_CARRIERS = {
    "session-78bdfb25-54d9-4c88-b342-e05f06a8699d": "MagicOS",
}


def delivery_mode(task: dict) -> tuple[str, str]:
    r"""夜间任务的**投递模式**判读（纯函数，`--self-test` 覆盖）→ `(mode, why)`。

    `mode` ∈ `{"new_session", "session", "unknown"}` —— **只有 `new_session` 合格**：老板 2026-10-30 令
    「夜间任务必须每次到点**新开会话**」；投回**固定会话** = 静默退化（那个会话可能早已关了/
    正跑别的事，任务照样"成功"，但结果没人收）。

    🔴 为什么要读 `target` 而不是 `execution`（2026-11-11 实测；这是每晚假红的根因）：
      `~/.dsh/storages/schedule.json` 实测结构（22 条任务，2026-11-11）：
        · 顶层 = `['unit', 'global', 'tables']`；`tables.tasks` 是 **dict**（id → 任务对象）；
        · 任务对象键 = `{record, target, status, lastDelivery, deliveryHistory, [sessionId]}`
          （`involvedSessionIds` / `updatedAt` 少数条目才有）；
        · `record` 的键 = `{id, kind, title, prompt, expression, timeZone, scheduledAt}`
          （`at` 类只有 `{id, kind, title, prompt, scheduledAt}`）；
        · **`execution` 字段在整个文件里都不存在**（顶层 / `record` 都没有）
          ⇒ 旧判据 `t.get("execution")` 恒为 `None` ⇒ ④c 每晚判红（两条夜间卡实测 `execution=None`）。
        · 投递模式在**外层** `target.kind`：两张夜间卡 = `{"kind":"new","create":{"cwd":"E:\\A-data"}}`
          （每次新开会话）；本提醒这类卡 = `{"kind":"session","sessionId":"session-…"}`。

    ⚠️ **兼容旧 schema**：任务里仍有 `execution` 时照认（`execution == "new_session"` 算绿）——
    旧版 DSH / 回滚形态下判据不会凭空失明，也不会凭空变红。
    ⚠️ **不判 `create.cwd`**：`kind=new` 且未给 cwd 时 DSH 取哪个工作目录**未查证**（不猜）；
    cwd 只作为证据随 `④` 的 `info.dsh_tasks` 打出，**不当判据** —— 加护栏必须先有实测依据。
    """
    tg = task.get("_target")
    if isinstance(tg, dict) and str(tg.get("kind") or ""):
        kind = str(tg.get("kind"))
        if kind == "new":
            cr = tg.get("create") if isinstance(tg.get("create"), dict) else {}
            cwd = cr.get("cwd")
            return ("new_session",
                    ("target.kind=new（cwd=%s）" % cwd) if cwd else "target.kind=new（cwd 未指定）")
        if kind == "session":
            sid = str(tg.get("sessionId") or "")
            gname = GROUP_SESSION_CARRIERS.get(sid)
            if gname:
                return ("group_session",
                        "target.kind=session（群载体：%s 群会话；群卡无 new 形态）" % gname)
            return "session", "target.kind=session（写死投回会话 %s）" % (sid or "?")
        return "unknown", "target.kind=%r 未识别（DSH schema 变更？）" % kind
    if task.get("execution") is not None:
        ex = str(task.get("execution"))
        if ex == "new_session":
            return "new_session", "旧 schema execution=new_session"
        return "session", "旧 schema execution=%s" % ex
    return "unknown", "`record.target` 与 `execution` **都不存在**（DSH schema 变更？）"


def card_dev_preset(task: dict) -> tuple[bool, str]:
    r"""卡是否**显式**绑定了 `agentPreset="dev"`（纯函数，`--self-test` 覆盖）。

    2026-11-26 现场：profile 的 `agent-preset-registry.selectedDefault` 仍是 `staff`，
    三张卡原来只写 `target.kind=new` + `cwd` ⇒ 到点继承 staff（只读）⇒ 开工自检停轮。
    只在 `schedule_edit target=new`（从当前 dev 会话发出）后，`target.create.agentPreset`
    才会写成 `dev`。判据要求这个字段存在且值精确为 `dev`；缺失/别的值一律判红，
    **不许**拿"默认大概是 dev"当通过。
    """
    tg = task.get("_target")
    if not isinstance(tg, dict) or str(tg.get("kind") or "") != "new":
        return False, "target.kind 不是 new"
    cr = tg.get("create") if isinstance(tg.get("create"), dict) else {}
    preset = str(cr.get("agentPreset") or "")
    if preset == "dev":
        return True, "target.create.agentPreset=dev"
    return False, "target.create.agentPreset=%r（空 = 继承默认预设，当前默认是 staff）" % (preset or None)


def deprecated_cmds_in_prompt(text: str) -> list[str]:
    r"""夜间任务书里是否**还在教**已废命令（纯函数，`--self-test` 覆盖）。

    为什么要这条判据（2026-11-02 加，现场实测）：11-01 02:10 轮的任务书 §⑤ 仍写
    「加密机械已改为**每小时只落原始层** ⇒ 本卡在 02:10 跑，**必须先补跑这一链**：
    `日更机械.py --phase cryptonight`」—— 而 **2026-10-31 老板令已把每小时取数整个废掉**
    （改成每天一次集中批处理 `--phase cryptobatch`，`--phase crypto` 变带闸入口）。
    结果：执行会话只能**临场判断"不跑"**，还要在报告里专门写一节解释为什么违背任务书。

    这就是"自动化自己腐烂"的典型形态 —— **任务书与系统现状脱钩，而没有任何判据看得见**
    （④d 只查两个关键词在不在，查不出"在教一条已废的命令"）。

    ⚠️ 误报边界：同一行带否定/豁免词（"不加/不要/已废/只作…"）不算 —— 任务书**需要**
    能写"别再用 X"来提醒后人。
    """
    hits: list[str] = []
    for ln in (text or "").splitlines():
        if any(_neg in ln for _neg in DEPRECATED_CMD_EXEMPT):
            continue
        for _cmd, _why in DEPRECATED_CMDS:
            if _cmd in ln:
                hits.append("%s（%s）" % (_cmd, _why))
    return hits


def judge_pauses(rows: list) -> tuple[list, list]:
    r"""phase 暂停开关的**判读**（纯函数，`--self-test` 覆盖）：→ (在暂停的, 判红的原因)。

    病根（2026-10-28，加密业务层重建 P-1）：冻结加密写链当时只有**提示词**这条软闸，
    而 Windows 计划任务不读提示词 ⇒ "以为停了、其实还在写旧库"。硬闸加在
    `日更机械.py`（唯一入口），本函数是**它的可见性判据**：
      · `active`（正常暂停）⇒ **不算失败**（这是老板批准的预期状态），但要**列出来**；
      · `invalid`（until 缺失/不可解析/文件坏）⇒ **判红**：fail-closed 仍在停，但"靠坏文件挡链路"
        等于把停写变成无人能管的状态（技术债 1 的变种）；
      · `expired`（已到期但文件还在）⇒ **判红**：到期即**自动解冻**，重建没做完就必须延长 until，
        做完了就必须删文件 —— 两者都不做，等于把"写链已恢复"这件事留在沉默里。
    """
    paused, bad = [], []
    for r in rows or []:
        kind = str(r.get("kind") or "")
        ph = str(r.get("phase") or "?")
        if r.get("paused"):
            paused.append(r)
            if kind != "active":
                bad.append(f"{ph}：暂停配置非法（{kind}）—— "
                           + "；".join(r.get("problems") or ["（未给原因）"]))
        elif kind == "expired":
            bad.append(f"{ph}：暂停已于 {r.get('until')} 到期（**已自动解冻**）—— "
                       "重建未完成就延长 `until`，已完成就删掉 "
                       f"`{r.get('path')}`")
    return paused, bad


# ─────────────────────────────────────────────────────────────────────────────
# ⑫ 槽位新鲜度（2026-11-08 加，DEF-20261108-06；2026-11-11 分两类，DEF-20261111-07）
#
# 判据：**按 cron 的星期语义**算区间内「本该有几次运行」（到期槽位），与调度器的**终态流水**
#       `runs.jsonl` 对账 —— 到期却没有终态 ⇒ FAIL，并按证据分成两类（**都判红**）：
#         · 未触发 = 调度器没认领过这个槽位；
#         · 触发后中断 = 起跑过但没有终态（启动态账本 / state.lastScheduledAt / interrupted 终态）。
#       `enabled` 但零流水的任务：有中断证据 ⇒ 报"触发后中断"，否则报"从未运行"（都红）。
#
# 🔴 **两个账本别混读**（2026-11-11 实测事故：`runs.jsonl` 只在收尾时写，于是"起跑后被杀"
#    在旧判据里只剩"未触发"一种说法，归因完全错误）：
#    · `runs_started.jsonl` = **启动态**：一次 attempt 一行 `kind=start`，**不代表跑完**；
#    · `runs.jsonl`         = **终态**：成功/失败/超时/spawn_error/**interrupted** 各一行。
#    中断证据 = ① 启动态有 start 且 `runId` 在终态里配不上；② `state.inFlight` 未收尾；
#               ③ `state.lastScheduledAt` 已认领该槽位但 `lastRun` 更早（老引擎/无启动账本时）。
#
# 🔴 为什么载体必须是 `runs.jsonl` 而不是 `_state\日更\机械_*.json`（**实测踩过两个坑**）
#    1. **任务 id ≠ phase**：`daily-ingest` 跑 `--phase ingest`、`crypto-batch` 跑
#       `--phase cryptobatch`、`derive-0130`/`derive-1830` **共用** `--phase derive`；
#       拿 id 当 phase ⇒ 除 4 个恰好同名的以外**全判红**（原型实测 10/12 任务误报）。
#    2. **闸/幂等跳过不写机械台账**：`pools` 的月度闸跳过时调度器**有 run 记录**但没有
#       `机械_pools_*.json` ⇒ 用机械台账会把"闸正常跳过"判成缺槽。
#    ⇒ 判据回答的是"**这个槽位有没有被触发到收尾**"（调度器的账）；机械台账回答的是"跑出了什么"，
#      只作**旁证列**，不判红。
# 🔴 另外两条口径（同样有负例，见自检 ⑫）：
#    · **未来槽位不算缺**（否则每天先红一次再自愈）；
#    · **引擎/任务上线前不算缺**（`since` = `runs.jsonl` 最早一条；逐任务再取"首条流水 − 容差"）。
# ─────────────────────────────────────────────────────────────────────────────

#: 到期槽位与触发记录的**匹配容差（分钟）**。覆盖"排队/让路推迟启动"
#: （实测 2026-11-03 的 17:00 槽，机械台账是 17:40 的让路留痕）。
SLOT_TOLERANCE_MIN = 180

#: 🔴 **in-flight 宽限（分钟）** —— 槽位到期后这么久之内、即使还没有触发记录，也**不判缺**。
#:
#: 为什么必须有（2026-11-08 首日实跑踩到，**自指误报**）：`derive-1830` 18:30:00 起跑，
#: **第一步就是跑本体检**（derive 的 step 0），而调度器的 `runs.jsonl` **只在进程结束时才写**
#: ⇒ 体检检查"18:30 这个槽位有没有触发"时**必然**看到"到期而(还)没记录" ⇒ 每轮自己把自己判红
#: （实测 `机械_derive_20261108-183002.json` step 0 rc=1，原文见 DEF-20261108-06 §0b）。
#: 同理 `derive-0130` 01:30 也会自红。
#: ⚠️ 不能用 `state.json` 的 `lastRun` 判"在跑"：引擎的 `rt.running` **只在内存**
#: （`engine.js:337` 明写"运行镜像（只在内存：nextFire / running / 补跑标记）"），
#: state.json 里 `lastRun` 仍是**上一次**的记录。
#: ⚠️ 也不用进程存在性：要枚举 Windows 进程 cmdline，代价与本判据"秒级离线"的定位不符。
#: ⇒ 取"**槽位太新 ⇒ 可能仍在跑**"这条可靠且便宜的判据。宽限 **180 分钟**的依据是实测最长任务
#:   时长（`crypto-batch` 08:30 那轮实测 **117~145 分钟**、`ingest` 46 分钟、`rawbackfill` 30 分钟、
#:   `derive` 3 分钟）⇒ 3 小时覆盖任何一次运行。
#:   代价：真漏跑要等 3 小时才判红（回看窗是 7 天 ⇒ 不影响"当天发现"）。
SLOT_INFLIGHT_GRACE_MIN = 180

#: ⑫ 的回看天数（与 b1 的 ann 窗口 7 天对齐：周末延迟最长 2 天，7 天够看）。
SLOT_WINDOW_DAYS = 7

#: 插件调度器的**四个**只读真相源：任务定义 / 终态账本 / 启动态账本 / 状态。
SCHED_TASKS_JSON = ROOT / "apps" / "dsh_data_daily" / "tasks.json"
SCHED_RUNS_JSONL = (pathlib.Path(os.path.expanduser("~")) / ".dsh" / "storages"
                    / "data-daily" / "runs.jsonl")
SCHED_STATE_JSON = (pathlib.Path(os.path.expanduser("~")) / ".dsh" / "storages"
                    / "data-daily" / "state.json")
SCHED_STARTS_JSONL = (pathlib.Path(os.path.expanduser("~")) / ".dsh" / "storages"
                      / "data-daily" / "runs_started.jsonl")

#: 编排器台账目录（⑫ 的**旁证列**用；判红不看它）。
MECH_LEDGER_DIR = ROOT / "_state" / "日更"

_DOW_CN = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


def cron_field(spec: str, lo: int, hi: int, *, dow: bool = False) -> set[int]:
    """解析单个 cron 字段（`*` / `a` / `a-b` / `a-b/s` / 逗号列表）。dow 的 7 归一到 0（周日）。"""
    out: set[int] = set()
    for part in str(spec).split(","):
        part = part.strip()
        step = 1
        if "/" in part:
            part, st = part.split("/", 1)
            step = int(st)
        if part in ("*", ""):
            a, b = lo, hi
        elif "-" in part:
            a_s, b_s = part.split("-", 1)
            a, b = int(a_s), int(b_s)
        else:
            a = b = int(part)
        for v in range(a, b + 1, step):
            out.add(0 if (dow and v == 7) else v)
    return out


def cron_due_slots(expr: str, start, end, now=None) -> list:
    """`expr` 在 [start, end]（含两端日）内的**到期时刻**；`now` 给定时**只保留已过去的**。

    Vixie cron 的 dom/dow **OR 语义**：两者都受限时，**任一**匹配即到期。
    """
    from datetime import datetime as _dt, timedelta as _td      # noqa: PLC0415
    f = str(expr).split()
    if len(f) != 5:
        raise ValueError(f"不是 5 段 cron：{expr!r}")
    mins = cron_field(f[0], 0, 59)
    hours = cron_field(f[1], 0, 23)
    doms = cron_field(f[2], 1, 31)
    months = cron_field(f[3], 1, 12)
    dows = cron_field(f[4], 0, 6, dow=True)
    dom_any = f[2].strip() == "*"
    dow_any = f[4].strip() == "*"
    out: list = []
    d = start
    while d <= end:
        if d.month in months:
            dom_ok = d.day in doms
            dow_ok = ((d.weekday() + 1) % 7) in dows        # cron: 0 = 周日
            if dom_any and dow_any:
                day_ok = True
            elif dom_any:
                day_ok = dow_ok
            elif dow_any:
                day_ok = dom_ok
            else:
                day_ok = dom_ok or dow_ok                    # ← Vixie 的 OR
            if day_ok:
                for h in sorted(hours):
                    for m in sorted(mins):
                        out.append(_dt(d.year, d.month, d.day, h, m))
        d += _td(days=1)
    if now is not None:
        out = [dt for dt in out if dt <= now]
    return out


def task_phase(task: dict) -> str | None:
    """从 argv 取 `--phase X`（只用于机械台账旁证列，**不参与判红**）；取不到 ⇒ None。"""
    args = (task.get("command") or {}).get("args") or []
    for i, a in enumerate(args):
        if a == "--phase" and i + 1 < len(args):
            return str(args[i + 1])
    return None


def sched_tasks(path=None) -> dict:
    """读插件任务定义 → {id: task}（只读）。文件缺失/坏 ⇒ 抛异常由调用方 fail-closed。"""
    p = pathlib.Path(path or SCHED_TASKS_JSON)
    doc = json.loads(p.read_text(encoding="utf-8"))
    ts = doc.get("tasks") or doc
    if isinstance(ts, dict):
        ts = list(ts.values())
    return {t["id"]: t for t in ts if isinstance(t, dict) and t.get("id")}


def sched_fires(path=None) -> dict:
    """读调度器**终态**流水 → {task id: [触发时刻]}（只读）。文件缺失 ⇒ 空 dict（上层据此判红）。

    口径：`runs.jsonl` 是**终态**账本（成功/失败/超时/spawn_error/`interrupted` 各一行）；
    启动态在 `runs_started.jsonl`（`kind=start`），**不代表跑完** —— 两者别混读。
    """
    out: dict = {}
    for tid, recs in sched_run_records(path).items():
        times = [r["startedAt"] for r in recs if r.get("startedAt") is not None]
        if times:
            out[tid] = sorted(times)
    return out


def _ms_to_dt(ms):
    """epoch 毫秒 → 本地 datetime；取不到返回 None（不抛）。"""
    from datetime import datetime as _dt                         # noqa: PLC0415
    if ms is None or ms == "":
        return None
    try:
        return _dt.fromtimestamp(int(ms) / 1000)
    except (TypeError, ValueError, OSError):
        return None


def sched_run_records(path=None) -> dict:
    """读 `runs.jsonl`（**终态**）→ {task: [record...]}（只读；缺失 ⇒ {}）。

    每条记录把 `startedAt` / `endedAt` / `catchUpFor` 转成 datetime（取不到 ⇒ None），
    其余字段原样保留（`status` / `exitCode` / `runId` / `interrupted` …）。
    """
    p = pathlib.Path(path or SCHED_RUNS_JSONL)
    out: dict = {}
    if not p.exists():
        return out
    for ln in p.read_text(encoding="utf-8", errors="replace").splitlines():
        ln = ln.strip()
        if not ln:
            continue
        try:
            r = json.loads(ln)
        except Exception:                                        # noqa: BLE001
            continue
        if not isinstance(r, dict) or not r.get("task"):
            continue
        rec = dict(r)
        rec["startedAt"] = _ms_to_dt(r.get("startedAt"))
        rec["endedAt"] = _ms_to_dt(r.get("endedAt"))
        rec["catchUpFor"] = _ms_to_dt(r.get("catchUpFor"))
        out.setdefault(str(r["task"]), []).append(rec)
    return out


def sched_state(path=None) -> dict:
    """读 `state.json`（调度器**状态**）→ {"engine": {...}|None, "tasks": {id: {...}}}（只读）。

    - 文件缺失 ⇒ 空结构（⑫ 退化为旧口径，不误红）；
    - 文件坏了 ⇒ **抛**（判据输入坏了就必须红，不许静默当"没有认领证据"）。
    - 关键字段：`lastScheduledAt`（调度器**认领过的最后槽位**）、`lastRun`（最后一次终态/决策）、
      `inFlight`（启动态已落盘、终态未写）、`interrupted`（最近一次对账出的中断）。
    """
    p = pathlib.Path(path or SCHED_STATE_JSON)
    out: dict = {"engine": None, "tasks": {}}
    if not p.exists():
        return out
    doc = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise ValueError("state.json 顶层不是对象")
    engine = doc.get("engine")
    out["engine"] = dict(engine) if isinstance(engine, dict) else None
    for tid, row in (doc.get("tasks") or {}).items():
        if not isinstance(row, dict):
            continue
        last_run = row.get("lastRun")
        last_run = dict(last_run) if isinstance(last_run, dict) else None
        if last_run is not None:
            last_run["at"] = _ms_to_dt(last_run.get("at") or last_run.get("startedAt"))
        inf = row.get("inFlight")
        if isinstance(inf, dict):
            inf = dict(inf)
            inf["startedAt"] = _ms_to_dt(inf.get("startedAt"))
            inf["catchUpFor"] = _ms_to_dt(inf.get("catchUpFor"))
        else:
            inf = None
        out["tasks"][str(tid)] = {
            "paused": row.get("paused"),
            "lastScheduledAt": _ms_to_dt(row.get("lastScheduledAt")),
            "lastRun": last_run,
            "inFlight": inf,
            "interrupted": row.get("interrupted"),
        }
    return out


def sched_starts(path=None) -> dict:
    """读 `runs_started.jsonl`（**启动态**）→ {task: [{runId, startedAt, catchUpFor, ...}]}。

    一行 = 一次 attempt 起跑。⚠️ **有 start ≠ 跑完**：只有 `runs.jsonl` 里的终态才算数；
    这里给 ⑫ 提供"槽位确实起跑过、但被杀在收尾前"的证据。
    """
    p = pathlib.Path(path or SCHED_STARTS_JSONL)
    out: dict = {}
    if not p.exists():
        return out
    for ln in p.read_text(encoding="utf-8", errors="replace").splitlines():
        ln = ln.strip()
        if not ln:
            continue
        try:
            r = json.loads(ln)
        except Exception:                                        # noqa: BLE001
            continue
        if not isinstance(r, dict) or r.get("kind") != "start" or not r.get("task"):
            continue
        rec = dict(r)
        rec["startedAt"] = _ms_to_dt(r.get("startedAt"))
        rec["catchUpFor"] = _ms_to_dt(r.get("catchUpFor"))
        out.setdefault(str(r["task"]), []).append(rec)
    return {k: sorted(v, key=lambda r: r.get("startedAt") or 0) for k, v in out.items()}


def sched_fire_rcs(path=None) -> dict:
    """调度器流水里的**退出码**：`{task: {触发时刻: rc}}`（只读，供 ⑫ 的 `rc` 旁证列）。

    🔴 为什么要它（2026-11-08，老板/幕僚点出）：**"触发" ≠ "跑成"**。
    实测 `crypto-retry-1515` 15:15 那轮**触发过**、但 `rc=3` 且**0 步一步没跑**（被外部写方饿死：
    `加密日更.py` 长跑占着 crypto 域，`waited_s=258.7 > wait_budget_s=240` ⇒ 放弃）。
    只报"到期/触发"会把这类事故显示成 `✓`。加 `rc` 列让它**看得见**（只展示、不判红 ——
    判红会让"某轮失败"与"链断了"混成一种形态，而失败本身有 `failed` 台账）。
    """
    out: dict = {}
    for tid, recs in sched_run_records(path).items():
        row = {}
        for r in recs:
            if r.get("startedAt") is not None:
                row[r["startedAt"]] = r.get("exitCode")
        if row:
            out[tid] = row
    return out


def start_is_closed(run_id, records) -> bool:
    """该 start 是否已有终态（`runs.jsonl` 按 runId 配对；重试的后缀 `base.1` 也算收尾）。"""
    base = str(run_id or "").split(".")[0]
    if not base:
        return False
    for r in records or []:
        rid = str(r.get("runId") or "")
        if rid == base or rid.startswith(base + "."):
            return True
    return False


def open_starts(starts: dict, runs: dict) -> dict:
    """**有 start 无终态**的启动记录 → {task: [start...]}（⑫ 的中断证据之一）。"""
    out: dict = {}
    for tid, rows in (starts or {}).items():
        recs = (runs or {}).get(tid) or []
        opened = [r for r in rows if not start_is_closed(r.get("runId"), recs)]
        if opened:
            out[tid] = opened
    return out


def _near(a, b, minutes: int) -> bool:
    """两个时刻相距 ≤ minutes 分钟（None 一律 False）。"""
    return a is not None and b is not None and abs((a - b).total_seconds()) <= minutes * 60


def classify_due_slot(slot, records, state_row=None, opened=None, now=None) -> tuple[str, str]:
    """⑫ 的**单槽位归因**（纯函数；自检直接喂夹具）。

    返回 `(kind, detail)`，kind ∈
      · `fired`            ：该槽位有终态（失败也算"触发过"——原有口径，失败另由 rc 旁证列提示）
      · `recovered`        ：触发后中断、但**补跑成功**且 `catchUpFor` 指回本槽位（转绿，带证据）
      · `catchup_inflight` ：补跑正在跑（显式 `catchUpFor` 关联）
      · `interrupted`      ：**触发后中断**（有终态 interrupted / 有 start 无 finish /
                             state.inFlight 未收尾 / lastScheduledAt 已认领但无终态）——**判红**
      · `inflight`         ：槽位太新（in-flight 宽限内）且没有终态 ⇒ 可能正在跑，不判红
      · `untriggered`      ：**真的没触发**（调度器没认领过这个槽位）——**判红**
    🔴 `interrupted` 与 `untriggered` **都判红**，只是归因不同（2026-11-11 DEF-20261111-07）。
    """
    rows = records or []
    st = state_row or {}
    tol = SLOT_TOLERANCE_MIN
    grace = SLOT_INFLIGHT_GRACE_MIN
    # ① 有终态（非 interrupted）⇒ 触发过。
    #    ⚠️ 带 `catchUpFor` 的记录是**补跑**，一律按它声明的原槽位归位（②），
    #    不许拿它的 startedAt 冒充原槽位的触发 —— 实测补跑常在原槽位 2~4 小时后起跑，
    #    而槽位匹配容差是 ±180 分，混在一起会把"补跑失败"误算成"已触发"（假绿）。
    for r in rows:
        if r.get("catchUpFor") is not None:
            continue
        # 2026-11-19（DEF-20261118-07）：`skipped_memory` = 被内存守卫拒掉、**根本没跑**
        # ⇒ 不算"触发过"（否则该槽位永远假绿）。它走 ④b 单独归因。
        if r.get("status") in ("interrupted", "skipped_memory"):
            continue
        if _near(r.get("startedAt"), slot, tol):
            return "fired", ""
    # ② 补跑成功（显式 catchUpFor 关联）⇒ 数据已被补上，转绿但留证据
    for r in rows:
        if r.get("status") == "success" and _near(r.get("catchUpFor"), slot, tol):
            return "recovered", "补跑成功（%s，trigger=%s）" % (
                (r.get("startedAt").strftime("%Y-%m-%d %H:%M") if r.get("startedAt") else "—"),
                r.get("trigger") or "catchup")
    inf = st.get("inFlight") or {}
    # ③ 补跑在飞（显式关联）
    if inf.get("trigger") == "catchup" and _near(inf.get("catchUpFor"), slot, tol):
        return "catchup_inflight", "补跑在飞（%s 起）" % (
            inf["startedAt"].strftime("%Y-%m-%d %H:%M") if inf.get("startedAt") else "—")
    # ④ 显式中断终态（有账可查 ⇒ 立即红，不受 in-flight 宽限影响）
    for r in rows:
        if r.get("status") == "interrupted" and (
                _near(r.get("startedAt"), slot, tol) or _near(r.get("catchUpFor"), slot, tol)):
            reason = (r.get("interrupted") or {}).get("reason") or "无原因"
            return "interrupted", "终态 interrupted（%s，runId=%s）" % (reason, r.get("runId"))
    # ④b 被内存守卫拒绝（`skipped_memory`）：不是业务失败，**但数据同样没出来**。三种走向：
    #    · 延后重试已挂（`state.deferred.forSlot` 指回本槽位）⇒ 还在等，算在飞（不判红）；
    #    · 补跑已成功 ⇒ ② 已 `recovered`，到不了这里；
    #    · 既没在等也没有成功轮次 ⇒ 按"未收尾"判红 —— 语义等同 interrupted（同一条自愈出口），
    #      但 detail 必须写清"是内存守卫拒的"，别让复盘误判成进程被杀。
    _skip_rows = [r for r in rows if r.get("status") == "skipped_memory"
                  and _near(r.get("startedAt"), slot, tol)]
    if _skip_rows:
        _d = st.get("deferred") or {}
        if _d and _near(_ms_to_dt(_d.get("forSlot")), slot, tol):
            return "catchup_inflight", "被内存守卫拒绝，延后重试中（第 %s 次 / %s 分钟后）" % (
                _d.get("tries"), _d.get("retryMinutes"))
        _rs = (_skip_rows[0].get("reason") or {})
        return "interrupted", "被内存守卫拒绝（%s）且没有后续成功轮次 —— 数据缺口要人工补" % (
            _rs.get("msg") or _rs.get("code") or "memory_guard")

    # ⑤ 在飞证据：启动态 / state.inFlight / lastScheduledAt —— 宽限内算"可能还在跑"
    evidence = []
    for s in (opened or []):
        if _near(s.get("startedAt"), slot, tol):
            evidence.append("启动态有 start 无终态（runId=%s）" % s.get("runId"))
    if inf and (_near(inf.get("startedAt"), slot, tol) or _near(inf.get("catchUpFor"), slot, tol)):
        evidence.append("state.inFlight 未收尾（runId=%s）" % inf.get("runId"))
    lsa = st.get("lastScheduledAt")
    lr = st.get("lastRun") or {}
    lr_at = lr.get("at")
    # 只认"认领后没有任何后续决策"：`blocked`/`skipped` 会把 lastRun.at 推到认领时刻，
    # 那种情况归"未触发/调度器主动跳过"，不冒充中断（更准确，不是放宽）。
    if _near(lsa, slot, tol) and (lr_at is None or lr_at < slot):
        evidence.append("state.lastScheduledAt 已认领槽位但无终态")
    if evidence:
        if now is not None and (now - slot).total_seconds() <= grace * 60:
            return "inflight", "；".join(evidence)
        return "interrupted", "；".join(evidence)
    # ⑥ 到点太新 ⇒ 可能刚开始跑（自指误报的宽限）
    if now is not None and (now - slot).total_seconds() <= grace * 60:
        return "inflight", ""
    # ⑦ 真的没触发
    return "untriggered", ""


def mech_ledger_count(phase: str | None, mech_dir=None) -> int:
    """该 phase 在 `_state\\日更\\` 里的编排器台账份数（**旁证列**，不判红）。"""
    if not phase:
        return 0
    d = pathlib.Path(mech_dir or MECH_LEDGER_DIR)
    if not d.exists():
        return 0
    return len(list(d.glob(f"机械_{phase}_*.json")))


# ────────────── ⑫ 的「已自愈（留痕）」语义（2026-11-11 加，DEF-20261111-08） ──────────────
# 🔴 起因（幕僚 09:30 实测）：2026-11-10 22:40 的 `research` 槽位被 **DSH 自动升级**杀掉进程树
#    （引擎 22:44:40 重启，见 `scheduler.log`），11-11 02:31/02:51 的轮次已经把当天的活干了
#    （`机械_research_20261111-025109.json`：day=20261110、exit_code=0）；
#    但 ⑫ **没有任何 ack/留痕语义** ⇒ 这条已自愈的槽位**永久判红** ——
#    形态与"告警疲劳"同构：真失效会被这条噪声淹掉（老板口径：告警要能指出具体事实）。
#
# 现口径（**只加一条可证的出口，不放宽红**）：
#   · 中断**照旧被记录**：`interrupted` 列表 + `healed` 台账条目（槽位时刻 / 被杀原因 / 证据路径）
#     一个不少 —— "已自愈"不等于"没发生过"；
#   · 只有**同一个 task** 在中断槽位**之后**存在一次**成功终态（exit_code == 0）**、**且覆盖同一业务窗口**
#     时，才把该槽位从「未解决中断」降级为「已自愈（留痕）」；
#   · "覆盖"必须由**台账自己声明**：`day` 字段（处理日）或正文里的 `--start … --end …`（补漏窗口声明）。
#     **不接受"后面随便跑成功过一次"** —— 那是自检 ⑫x（窗口不含）/⑫y（无声明窗口）钉的；
#   · 只有 `HEAL_DECL` **显式登记**的任务才有这条出口（未登记 ⇒ 保持"中断即红"，自检 ⑫aa 钉住）。
#   ⚠️ 判据变松的唯一形式 = "多了一条**可证**的出口"；`interrupted` 依旧在 JSON 里，
#     门禁/幕僚仍能按"未解决中断"（`unresolved`）筛。改这里必须同时跑 ⑫w~⑫ab。
#: 任务 → 业务窗口口径（**只登记验证过的**；新增前先按"成功槽位台账 day == 槽位当天"实测两轮）
HEAL_DECL: dict = {
    "research": {
        "phase": "research",
        # 22:40 槽位的业务日 = 槽位**当天**。实测依据（本机台账逐份核）：
        #   11-04/11-05/11-06/11-07/11-08/11-09 六轮 `机械_research_<日期>-2240*.json`
        #   的 `day` 字段全等于槽位当天（如 11-09 22:40 → day=20261109）。
        "business_day": "same_day",
        "why": ("r1 研报日更 `--补漏` + r2 研报汇总（今日 + 补漏窗口 7 天）⇒ "
                "每轮台账**自带声明窗口** `--start … --end …`（11-11 02:51 那轮 = 11-05~11-11）"),
    },
    # 🔴 2026-12-20（P2，DEF-20261204-01 / DEF-20261208-01，老板「按推荐方式」批准）：
    #   原先 HEAL_DECL 只登记 research ⇒ daily-ingest / crypto-batch 两类 `catchUp=once` 的
    #   中断槽位**即使有覆盖轮也不肯愈合**（自检 ⑫aa 钉死「白名单之外没有出口」）。
    #   登记口径**按实测台账**（`_state\日更\机械_ingest_*.json` / `机械_cryptobatch_*.json`）：
    #   · daily-ingest：17:00 槽位的业务日 = 槽位**当天**（12-03 17:00 槽：12-03 19:10 轮 day=20261203、
    #     12-04 17:00 轮 day=20261203；12-01 17:04 轮 day=20261130 等同形）—— 覆盖轮由 `day` 字段声明；
    #   · crypto-batch：08:30 槽位的业务日 = 槽位日 **−1**（12-05 08:30 轮 day=20261204、
    #     12-03 08:30 轮 day=20261202）⇒ `business_day="prev_day"`。
    #   ⚠️ 只加登记 ≠ 自动愈合：仍要 `_round_success` + `round_covers` 全部成立（覆盖轮的数据步全 ok）。
    #      crypto-batch 的覆盖轮（12-04 10:21，day=20261203）仍挂 `b8`（加密质检离线）⇒ 暂不愈合，
    #      属 DEF-20261208-01 的 P3（b8 是另一条线的红，不绕）。
    "daily-ingest": {
        "phase": "ingest",
        "business_day": "same_day",
        "why": ("17:00 `--phase ingest` 轮台账 `day` = 槽位当天（实测 12-03 17:00 槽："
                "12-03 19:10 轮 day=20261203、12-04 17:00 轮 day=20261203）"),
    },
    "crypto-batch": {
        "phase": "cryptobatch",
        "business_day": "prev_day",
        "why": ("08:30 `--phase cryptobatch` 轮台账 `day` = 槽位日 −1（实测 12-05 08:30 轮 "
                "day=20261204、12-03 08:30 轮 day=20261202）"),
    },
}

#: 每任务最多回看多少份台账（7 天窗口 × 每日 1~2 份，留足余量；防目录长毛时读爆）。
HEAL_LEDGER_MAX = 60

# ── DEF-20261130-03（2026-11-30，老板批「A全按推荐」= 判据可多一条**可证**出口）──────────
# 背景：`crypto-retry-1115` / `crypto-retry-1515` 是 `catchUp=skip`（"重试只对当天有意义"），
# 引擎重启把在飞任务判 interrupted 后**不补跑** ⇒ ⑫ 从 11-24 / 11-29 一直红到今天，而数据侧
# 已核实无缺口（`md_tools crypto status` 13 段全 ok）。这是**状态机/判据**缺陷，不是数据缺陷。
#
# 出口顺序**固定**（自愈证据优先，人工声明只能是最后一条）：
#   ① **同业务日后续成功轮**（同一任务、同一天、槽位之后 started 且 status=success）
#      —— 当天那次"重试"的目的已经被后续一轮达成，不需要人说话；
#   ② **显式人工声明** `SKIP_HEAL_DECL`：必须写清 **谁 / 哪一轮 / 为什么**（三项缺一即无效）；
#   ③ 两者都没有 ⇒ **仍判红**（负例 ⑫aw 钉住；不许用"反正没数据缺口"糊过去）。
#: `catchUp=skip` 的任务清单（与 `apps\dsh_data_daily\tasks.json` 的 `catchUp` 字段对齐）
SKIP_CATCHUP_TASKS: tuple = ("crypto-retry-1115", "crypto-retry-1515")

#: 人工声明（**最后出口**）：{task: [{"slot": "YYYY-MM-DD HH:MM", "who": ..., "round": ..., "why": ...}]}
#: `slot` 精确到分钟——声明只对**该槽位**生效，不会连带别的槽位（防止一条声明洗掉一串红）。
#: ⚠️ 为什么 skip 任务没有别的出口（2026-12-02 核对，DEF-20261130-03）：引擎自动补跑只给
#:    `catchUp=once`（`engine.js:672` 早退）、人工槽位补跑也拒绝非 once（`engine.js:405`
#:    「该任务 catchUp 不是 once，不做槽位补跑记账」）⇒ **skip 任务永远拿不到 `catchUpFor`**，
#:    历史槽位只能走 HEAL_DECL（不是"漏了一个出口"，是结构性限制）。
SKIP_HEAL_DECL: dict = {
    # 2026-11-24 15:15（runId `mwud0r1z-e6fbe4`）：引擎重启杀在飞 retry。**当天数据已完整**：
    # 实测 import_log 2026-11-24 = 6,801 单元 / 242.3 万行 / 7 个数据集，与健康日 11-28 的
    # 6,801 / 242.3 万**同级** ⇒ 当天 08:30 批已达成，这次 retry 是冗余重试 ⇒ 无遗留缺口。
    # 2026-12-02：11-29 / 11-30 两条也在此声明（此前压着是因为数据真缺）——数据已由 30-05 的
    # 12-01 补链补齐三层，证据见各条 `round`；`interrupted` 仍留痕，只清 `unresolved`。
    "crypto-retry-1115": [
        {"slot": "2026-11-29 11:15", "who": "Cleaner A(dev)",
         "round": "2026-12-02 复核：DEF-20261130-05 的 12-01 18:00 补链读数（11-29/11-30 = 522 只 × "
                  "全 8 档；事实层 13 单元 raw_short=0；--load-day 两日各 13 单元 rc=0；crypto status "
                  "12 节 ok、水位 11-30 23:59）；本机事实层复核 11-29 = 13 单元 / 1,962,293 行"
                  "（11-28 对照 1,962,312）",
         "why": "调度引擎重启（2026-11-29 11:43:53 重启对账）杀在飞 retry（runId mx19ndhd-a9f2da）；"
                "该业务日数据已由 12-01 补链补齐三层 ⇒ 槽位无遗留缺口"},
        {"slot": "2026-11-30 11:15", "who": "Cleaner A(dev)",
         "round": "2026-12-02 复核：DEF-20261130-05 的 12-01 18:00 补链读数（11-30 = 522 只 × 全 8 档；"
                  "--load-day 2026-11-30 13 单元 rc=0）；本机事实层复核 11-30 = 13 单元 / 1,962,394 行"
                  "（11-28 对照 1,962,312）",
         "why": "调度引擎重启（2026-11-30 11:48:32 重启对账）杀在飞 retry（runId mx2p37yz-01983b）；"
                "该业务日数据已由 12-01 补链补齐三层 ⇒ 槽位无遗留缺口"},
    ],
    "crypto-retry-1515": [
        {"slot": "2026-11-24 15:15", "who": "Magic(dev)",
         "round": "2026-11-30 复核：crypto.import_log 2026-11-24 = 6801 单元 / 242.3 万行 / 7 数据集",
         "why": "引擎重启杀在飞 retry；当天数据已由 08:30 批完整落库（与健康日同级）⇒ 该槽位无遗留缺口"},
    ],
}


def skip_catchup_heal(slot_dt, recs, decls) -> "tuple[bool, dict]":
    """`catchUp=skip` 任务的中断槽位 → 可证已自愈？（纯函数；自检直接喂夹具）

    返回 `(ok, info)`：`ok=True` ⇒ info 是留痕条目；`False` ⇒ `{"why": ...}`（负例要看得见）。
    判据顺序**固定**（先自愈、后声明）：
      ① 同业务日**后续成功轮**：`status=="success"` 且 `startedAt` 日期 == 槽位当天、且晚于槽位；
      ② 显式声明：`slot` 精确匹配，且 `who`/`round`/`why` 三项**都**非空；
      ③ 都没有 ⇒ False（保持判红）。
    """
    for _r in (recs or []):
        _st = _r.get("startedAt")
        if _st is None or _r.get("status") != "success":
            continue
        if _st.date() == slot_dt.date() and _st > slot_dt:
            return True, {
                "slot": slot_dt.strftime("%Y-%m-%d %H:%M"),
                "healed_by": "same_day_success",
                "covered_by": {"runId": _r.get("runId"),
                               "started": _st.strftime("%Y-%m-%d %H:%M:%S"),
                               "status": _r.get("status"),
                               "exitCode": _r.get("exitCode")},
                "why": "同业务日后续成功轮（槽位之后起跑）",
            }
    _want = slot_dt.strftime("%Y-%m-%d %H:%M")
    for _d in (decls or []):
        if str(_d.get("slot") or "").strip() != _want:
            continue
        _who, _rnd, _why = (str(_d.get(k) or "").strip() for k in ("who", "round", "why"))
        if not (_who and _rnd and _why):
            return False, {"why": "HEAL_DECL 无效：who / round / why 三项必须都写（缺一即无效）"}
        return True, {"slot": _want, "healed_by": "decl",
                      "decl": {"who": _who, "round": _rnd, "why": _why}}
    return False, {"why": "catchUp=skip：同业务日无后续成功轮，且该槽位无有效 HEAL_DECL"}


#: 声明里的 `round` 必须带**可核的补齐读数**（2026-12-02，DEF-20261202-03 走①保持现状后的**变严**）：
#: 只写"已补齐/处理了"不算 —— 那种声明只把 ⑫ 洗绿、并不补数（本单红线）。可核形态任选其一：
#: 行数（`1,962,293 行`）/ 单元或数据集条数（`13 单元`）/ 命令读数（`rc=0`、`PASS=`、`水位 …`）/
#: `--load-day` 真跑记录。现状两条声明都带行数与 rc=0，通过。
HEAL_EVIDENCE_RE = re.compile(
    r"(\d[\d,]{2,}\s*行|\d+\s*单元|rc\s*[=:：]\s*0|PASS=|水位\s*\d|--load-day)")


def heal_decl_issues(decls, tasks=SKIP_CATCHUP_TASKS) -> "list[str]":
    """现网 `SKIP_HEAL_DECL` 的登记质量 → 问题列表（空 = 全部有效；纯函数，自检 ⑫bb 钉死）。

    检查四件：① 任务在 `SKIP_CATCHUP_TASKS` 里；② `slot` 形如 `YYYY-MM-DD HH:MM` 且可解析；
    ③ `who`/`round`/`why` 三项都非空；④ **`round` 里有可核的补齐读数**（行数/单元/rc=0/水位/
    `--load-day`）—— 2026-12-02 加（DEF-20261202-03）：只写"已补齐"的声明**只洗绿不补数**，
    是本单明令禁止的形态。任何一条不合格 ⇒ 该声明在 `skip_catchup_heal` 里**静默不生效**
    （或根本查不到）⇒ ⑫ 又红一轮却看不出为什么。所以要有一条自检提前抓。
    """
    out: "list[str]" = []
    from datetime import datetime as _dtx          # 模块级没有 _dt（本文件惯例是函数内局部导入）
    for _task, _items in (decls or {}).items():
        if _task not in tasks:
            out.append(f"{_task}: 不在 SKIP_CATCHUP_TASKS")
        for _d in (_items or []):
            _slot = str(_d.get("slot") or "").strip()
            try:
                _dtx.strptime(_slot, "%Y-%m-%d %H:%M")
            except ValueError:
                out.append(f"{_task}: slot 格式非法（{_slot!r}）")
            for _k in ("who", "round", "why"):
                if not str(_d.get(_k) or "").strip():
                    out.append(f"{_task} {_slot}: 缺 {_k}")
            _rnd = str(_d.get("round") or "")
            if _rnd.strip() and not HEAL_EVIDENCE_RE.search(_rnd):
                out.append(f"{_task} {_slot}: round 缺**可核的补齐读数**（写行数/单元数/rc=0/水位/"
                           f"`--load-day` 之一；只写『已补齐』不算 —— 声明只洗绿不补数是 DEF-20261202-03 红线）")
    return out


#: `机械_<phase>_<YYYYMMDD-HHMMSS>.json`（编排器台账命名，2026-10-14 起）
_MECH_NAME_RE = re.compile(r"^机械_(?P<phase>[A-Za-z0-9_]+)_(?P<stamp>\d{8}-\d{6})\.json$")

#: 台账正文里的**声明窗口**：`--start YYYY-MM-DD --end YYYY-MM-DD`
#: （research 的 r2 = 研报汇总「今日 + 补漏窗口 7 天」⇒ 这就是"补漏窗口声明"的可执行形态）
_WINDOW_RE = re.compile(r"--start\s+(\d{4}-\d{2}-\d{2})\s+--end\s+(\d{4}-\d{2}-\d{2})")

#: 调度器日志（只用于给「触发后中断」补一条"被谁杀"的旁证：引擎重启会杀掉在飞进程树）
SCHED_LOG = (pathlib.Path(os.path.expanduser("~")) / ".dsh" / "storages"
             / "data-daily" / "scheduler.log")


def sched_engine_restarts(path=None) -> list:
    """`scheduler.log` 里的**引擎启动时刻**（近 30 天，按时间升序）。

    用途：⑫ 的「触发后中断」条目要能说"**被谁杀**"。引擎重启（含 DSH 自动升级）
    会杀掉在飞进程树 —— 2026-11-10 22:42 那次实测：22:40 槽位无终态、22:44:40 引擎重启。
    ⚠️ 只读、只作旁证；文件缺失 ⇒ 空列表（不误红、不编原因）。
    """
    from datetime import datetime as _dt, timedelta as _td      # noqa: PLC0415
    p = pathlib.Path(path or SCHED_LOG)
    if not p.exists():
        return []
    lo = _dt.now() - _td(days=30)
    out: list = []
    try:
        with p.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if "调度引擎启动" not in line:
                    continue
                try:
                    ts = _dt.strptime(line[:19], "%Y-%m-%d %H:%M:%S")
                except ValueError:
                    continue
                if ts >= lo:
                    out.append(ts)
    except OSError:
        return []
    return sorted(out)


def mech_rounds(phase: str | None, mech_dir=None, since=None,
                limit: int = HEAL_LEDGER_MAX) -> list:
    """读编排器台账 → 该 phase 的**轮次清单**（⑫「已自愈」的**唯一证据源**，只读）。

    每条 = `{path, started, day, exit_code, verdict, windows, catchup}`：
      · `day`     = 台账自己声明的**处理日**（`day` 字段，`YYYYMMDD`）；
      · `windows` = 正文里 `--start … --end …` 的**声明窗口**（补漏窗口声明）；
      · `catchup` = 正文是否出现「补漏」字样（声明窗口的可读别名，仅展示用）。

    ⚠️ 坏台账/半截文件**跳过**（不因一份坏台账把整条判据打成"执行异常"）；
       文件不存在/目录不存在 ⇒ 空列表（退化为"没证据"⇒ 中断仍判红）。
    """
    from datetime import datetime as _dt, date as _d           # noqa: PLC0415
    if not phase:
        return []
    d = pathlib.Path(mech_dir or MECH_LEDGER_DIR)
    if not d.exists():
        return []
    picked: list = []
    for p in d.iterdir():
        m = _MECH_NAME_RE.match(p.name)
        if not m or m.group("phase") != phase or not p.is_file():
            continue
        try:
            stamp = _dt.strptime(m.group("stamp"), "%Y%m%d-%H%M%S")
        except ValueError:
            continue
        if since is not None and stamp.date() < since:
            continue
        picked.append((stamp, p))
    picked.sort()
    out: list = []
    for stamp, p in picked[-limit:]:
        try:
            txt = p.read_text(encoding="utf-8", errors="replace")
            j = json.loads(txt)
        except (OSError, ValueError):
            continue
        if not isinstance(j, dict):
            continue
        started = None
        try:
            started = _dt.fromisoformat(str(j.get("started")))
        except (TypeError, ValueError):
            started = stamp
        wins: list = []
        for a, b in _WINDOW_RE.findall(txt):
            try:
                wins.append((_d.fromisoformat(a), _d.fromisoformat(b)))
            except ValueError:
                pass
        out.append({"path": str(p), "started": started,
                    "day": str(j.get("day")) if j.get("day") else None,
                    "exit_code": j.get("exit_code"), "verdict": j.get("verdict"),
                    # 🆕 2026-12-20（P1，DEF-20261204-01 / DEF-20261208-01 老板批「按推荐」）：
                    #   `failed` = 台账里失败步 id 列表 —— `_round_success` 用它认「只挂 step 0」的覆盖轮。
                    #   缺字段 ⇒ None ⇒ `_round_success` False（fail-closed）。
                    "failed": j.get("failed"),
                    "windows": wins, "catchup": "补漏" in txt})
    return out


def ledger_verdict_brief(doc: dict) -> str:
    """把一份编排器台账渲染成**人读口径**的结论串（纯函数，只拼展示文案；判据不看它）。

    判定不在这里：`verdict` 原样取台账（`日更机械.py::summarize()` 的产物），本函数只按
    `failed` / `failed_critical` 把失败步拆成「关键 N / 可选 M」—— 与
    `日更机械.py::verdict_display()` 同口径（两边都改才叫一致）。

    背景（2026-11-20 夜链任务 B，Lead 批「方案 2」）：可选步（`critical=False`）rc≠0 也计入
    `failed` ⇒ `verdict=FAIL`，这是 2026-10-14 事故之后**刻意**的（不许放宽）；缺的只是人读层
    能不能一眼看出"红的是可选步"（11-20 derive：`FAIL` + `failed=['0']` + `failed_critical=[]`）。

    判据 = `--self-test` ⑫av（把关键/可选合并回一个数、或让非 FAIL 也带括号 ⇒ 红）。
    """
    if not isinstance(doc, dict):
        return "—"
    v = str(doc.get("verdict") or "?")
    if v != "FAIL":
        return v
    failed = [str(x) for x in (doc.get("failed") or [])]
    crit = {str(x) for x in (doc.get("failed_critical") or [])}
    n_crit = len([i for i in failed if i in crit])
    return "FAIL（关键 %d / 可选 %d）" % (n_crit, len(failed) - n_crit)


def mech_latest_brief(mech_dir=None) -> list:
    """每个 phase 的**最近一轮**编排器台账 → `[(phase, started, brief)]`（只读、只展示）。

    ⚠️ 只给 ⑫ 的**人读脚注**用：不参与任何判据（不判红、不判绿），读坏了就返回空列表。
    """
    from datetime import datetime as _dt                       # noqa: PLC0415
    d = pathlib.Path(mech_dir or MECH_LEDGER_DIR)
    if not d.exists():
        return []
    best: dict = {}
    for p in d.iterdir():
        m = _MECH_NAME_RE.match(p.name)
        if not m or not p.is_file():
            continue
        try:
            stamp = _dt.strptime(m.group("stamp"), "%Y%m%d-%H%M%S")
        except ValueError:
            continue
        ph = m.group("phase")
        if ph not in best or stamp > best[ph][0]:
            best[ph] = (stamp, p)
    out: list = []
    for ph in sorted(best):
        stamp, p = best[ph]
        try:
            doc = json.loads(p.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            continue
        out.append((ph, stamp, ledger_verdict_brief(doc)))
    return out


def slot_business_day(slot, decl: dict | None):
    """槽位的**业务日**；`decl` 没声明口径 ⇒ None（= 该任务不启用"已自愈"降级）。

    `prev_day`（2026-12-20，P2）：槽位日**前一天**（= 该槽位那轮会处理的业务日标签）。
    实测（`_state\日更\机械_cryptobatch_*.json`）：12-05 08:30 轮 `day=20261204`、
    12-03 08:30 轮 `day=20261202`（crypto-batch 的 `day` 恒 = 槽位日 −1）。
    """
    rule = (decl or {}).get("business_day")
    if rule == "same_day":
        return slot.date()
    if rule == "prev_day":
        from datetime import timedelta as _td2                        # noqa: PLC0415
        return slot.date() - _td2(days=1)
    return None


def round_covers(day, rnd: dict) -> tuple[bool, str]:
    """该轮次**是否覆盖** `day` 这个业务日；返回 `(covered, 人读原因)`。

    ✅ 覆盖（两条都是**台账自己声明**的，不是我们推的）：
      · `day` 字段 == 业务日（这一轮就是处理那一天）；
      · 任一 `--start … --end …` 声明窗口**包含**业务日（补漏窗口把它带上了）。
    ❌ 其余一律不覆盖 —— `windows` 为空且 `day` 不等 ⇒ 不覆盖（**不许**拿"跑成功过"顶替）。
    """
    ds = day.strftime("%Y%m%d")
    if rnd.get("day") and str(rnd["day"]) == ds:
        return True, "台账处理日 = %s" % ds
    for ws, we in (rnd.get("windows") or []):
        if ws <= day <= we:
            return True, "声明窗口 %s~%s 覆盖 %s" % (ws.isoformat(), we.isoformat(), day.isoformat())
    have = rnd.get("day") or "—"
    win = ("、".join("%s~%s" % (a.isoformat(), b.isoformat())
                    for a, b in (rnd.get("windows") or [])) or "无声明窗口")
    return False, "处理日 %s、%s 都不含 %s" % (have, win, day.isoformat())


def _round_success(rnd: dict) -> bool:
    """覆盖轮是否为「成功轮」：`exit_code == 0`，**或** `failed == ["0"]`（只挂 step 0 前置检查自身）。

    🔴 P1（2026-12-20，DEF-20261204-01 / DEF-20261208-01，老板「按推荐方式」批准）：
      `日更机械.py` 的 step 0 = 日更自动化体检（`critical=False`，但 rc≠0 仍进 `failed_any`
      ⇒ 整轮 `exit_code=1`）；而 ⑫ 红 ⇒ step0 rc=1 ⇒ 整轮 FAIL/exit 1 ⇒ `find_healing_round`
      原先只认 `exit_code==0` ⇒ **永远没有「成功轮」去愈合 ⑫**（闭环自锁：12-03 起每夜
      derive/ingest FAIL 半月，直到槽位滚出 7 天窗）。
      ⇒ 「覆盖轮成功」的判据**加一条可证等价**：整轮失败的步**只有 step 0**（数据步全 ok）。
      ⚠️ 不放宽的部分：`failed` 里含**任何其它步**（任何数据步/检查步）⇒ False；
         `failed` 缺字段 / 非列表 / 空列表（而 exit_code≠0）⇒ False（fail-closed）。
         `round_covers` 三条覆盖判据一字不动（仍须台账自己声明覆盖该业务日）。
    """
    if rnd.get("exit_code") == 0:
        return True
    failed = rnd.get("failed")
    return (isinstance(failed, list) and len(failed) == 1 and str(failed[0]) == "0")


def find_healing_round(slot, rounds, decl: dict | None):
    """在**中断槽位之后**找一次**成功且覆盖该业务日**的轮次（纯函数，自检直接喂夹具）。

    返回 `(healing_round|None, tried)`：`tried` = 每个"之后成功了但不覆盖"的说明（负例要看得见）。
    口径：**严格晚于槽位** + `_round_success(...)`（`exit_code == 0` 或 `failed == ["0"]`，P1）
    + `round_covers(...)`；按时间取最早满足的那一轮。
    """
    day = slot_business_day(slot, decl)
    if day is None:
        return None, []
    tried: list = []
    for rnd in sorted((rounds or []), key=lambda r: r.get("started") or slot):
        st = rnd.get("started")
        if st is None or st <= slot:
            continue
        if not _round_success(rnd):
            tried.append("%s 跑过但 rc=%s failed=%s（要成功终态：rc=0 或只挂 step0）"
                         % (st.strftime("%m-%d %H:%M"), rnd.get("exit_code"),
                            rnd.get("failed")))
            continue
        covered, why = round_covers(day, rnd)
        if covered:
            return rnd, tried
        tried.append("%s 成功但%s" % (st.strftime("%m-%d %H:%M"), why))
    return None, tried


def ledger_interrupt_evidence(slot, rounds, decl: dict | None):
    """槽位**没有终态**时，用**落盘台账**证明它是"触发后中断"而不是"从未触发"（纯函数）。

    ⚠️ 背景（2026-11-11 23:32 回退事故，`DEF-20261111-24`）：`classify_due_slot` 第 ⑤ 条拿
    `state.lastScheduledAt` 当「认领证据」，可这个字段**易变** —— 下一轮成功（今天 22:40）立刻把它
    推到新槽位，事故槽位（11-10 22:40）就丢掉唯一证据 ⇒ 被误判成「未触发」⇒ 只对
    `kind == "interrupted"` 生效的「已自愈（留痕）」出口**永不执行**（17:00 绿、23:32 红）。

    这里改用**台账**（`mech_rounds`，落盘、只增不改）当持久证据，条件与自愈出口同源：
      ① 该轮次**严格晚于槽位**；② `exit_code == 0`；③ `round_covers(...)` 命中；
      ④ **起跑日严格晚于业务日**（= 隔天回补）—— 当日常规轮不可能这样起跑。
    三个覆盖判据一个字没改（复用 `find_healing_round`），只是把**归因证据**从易变字段换成落盘台账。

    返回 `(True, 人读证据)` / `(False, "")`。未登记任务（`decl is None`）一律 False；
    同日跑成功、窗口不覆盖 ⇒ 也 False（仍按「未触发」判红，自检 ⑫ak/⑫al 钉住）。
    """
    day = slot_business_day(slot, decl)
    if day is None:
        return False, ""
    rnd, _tried = find_healing_round(slot, rounds, decl)
    if rnd is None:
        return False, ""
    st = rnd.get("started")
    if st is None or st.date() <= day:
        return False, ""
    return True, ("留痕：%s 起跑的 rc=0 轮次覆盖业务日 %s（%s）"
                  "⇒ 该业务日的常规槽位没有正常收尾（隔天回补是中断的持久证据）"
                  % (st.strftime("%Y-%m-%d %H:%M"), day.isoformat(),
                     round_covers(day, rnd)[1]))


def killed_by_hint(slot, state_row: dict | None, restarts=None) -> str:
    """「触发后中断」的**被杀原因**（只报有据的；无据就明说"无显式原因"）。

    证据优先级：① `state.json` 的 `interrupted` 记录；② `scheduler.log` 里槽位之后 1 小时内的
    引擎重启（**重启/升级会杀掉在飞进程树** —— 2026-11-10 22:42 DSH 自动升级那次就是这形态）。
    """
    it = (state_row or {}).get("interrupted")
    if isinstance(it, dict):
        at = _ms_to_dt(it.get("at") or it.get("when") or it.get("ts"))
        why = it.get("reason") or it.get("why") or it.get("msg")
        if at or why:
            return "state.json 记的中断：%s%s" % (
                (at.strftime("%Y-%m-%d %H:%M:%S") + " " if at else ""), why or "（无原因字段）")
    for r in (restarts or []):
        dt_s = (r - slot).total_seconds()
        if 0 <= dt_s <= 3600:
            return ("无显式中断原因；`scheduler.log` 显示引擎在 %s **重启**"
                    "（升级/重启会杀掉在飞进程树）" % r.strftime("%Y-%m-%d %H:%M:%S"))
    return "无显式中断原因（进程树被杀/引擎重启；看 `scheduler.log` 与 runs_started.jsonl）"


#: ⑫ 的创建下界缓存（一个进程只查一次 git；自检不查）。
_TASK_CREATED_CACHE: dict = {}


def task_created_at(tid: str, tasks: dict | None = None,
                    tasks_file=None, timeout: int = 20):
    """任务**首次存在**的时刻 → ⑫ 的「创建下界」；取不到 ⇒ `None`（= 不可判定，**不是**"很早就有了"）。

    🔴 为什么要它（2026-11-11 实测，假红根治）：`crypto-meta-fresh`（cron `10 4 * * 0` = 周日 04:10）
    是 **2026-11-11 15:08** 才登记进 `apps\\dsh_data_daily\\tasks.json` 的（`git log -S` 只有
    `fdcbdf0 2026-11-11 15:08:31` 一条），首次到期 = 11-15。而 ⑫ 只按 cron 算"窗口内本该有几次运行"
    ⇒ 把 **11-08 的周日槽位**算成欠账 ⇒ 报「`enabled` 但从未运行」（任务在槽位之后才诞生，
    从来没欠过那一槽）。判「从未运行」前必须能证明"窗口内**确有** ≥1 个到期槽位"。

    证据优先级（**只用作下界**）：
      ① 任务定义里的 `createdAt` / `addedAt`（ISO 8601 字符串，或 epoch 毫秒）—— 插件将来可加；
      ② `git log --reverse -S "<id>" -- apps\\dsh_data_daily\\tasks.json` 的**首条**提交时间
        （= 该 id 被引入这个文件的那次提交；提交时间晚于写入时刻，偏保守=偏不误红）；
      ③ 都没有 ⇒ `None`。

    ⚠️ **不用** `state.json` 的 `lastScheduledAt`：它 = "引擎首次见到 / 上次认领槽位"，引擎重启或
    状态重建会把它刷到"现在"（实测 `crypto-meta-fresh` 那条 = 11-11 16:49，而真实注册是 15:08）
    ⇒ 拿它当创建下界会让**真·从未运行**被判绿（那是放宽，禁止）。
    ⚠️ 取不到时的行为 = **保持判红**（fail-closed），只是判词写"创建时间不可判定"。
    """
    if tid in _TASK_CREATED_CACHE:
        return _TASK_CREATED_CACHE[tid]
    val = None
    # ① 定义里的显式字段（最可信，且与 git 无关）
    t = (tasks or {}).get(tid) or {}
    for key in ("createdAt", "addedAt"):
        raw = t.get(key)
        if raw in (None, ""):
            continue
        try:
            if isinstance(raw, (int, float)) or str(raw).isdigit():
                val = _ms_to_dt(int(raw))
            else:
                val = _parse_iso_local(str(raw))
        except Exception:                                            # noqa: BLE001
            val = None
        if val is not None:
            break
    # ② git 首次引入该 id 的提交时间
    if val is None:
        p = pathlib.Path(tasks_file or SCHED_TASKS_JSON)
        try:
            rel = p.resolve().relative_to(ROOT.resolve()).as_posix()
        except Exception:                                            # noqa: BLE001
            rel = None
        if rel:
            try:
                r = subprocess.run(
                    ["git", "-C", str(ROOT), "log", "--reverse", "--format=%cI",
                     "-S", tid, "--", rel],
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                    timeout=timeout)
                lines = [ln.strip() for ln in (r.stdout or "").splitlines() if ln.strip()]
                if r.returncode == 0 and lines:
                    val = _parse_iso_local(lines[0])
            except Exception:                                        # noqa: BLE001
                val = None          # git 不可用/超时 ⇒ 不可判定（保持判红）
    _TASK_CREATED_CACHE[tid] = val
    return val


def _parse_iso_local(s: str):
    """ISO 8601 字符串 → 本地 aware datetime（解析不了 ⇒ None，不抛）。"""
    from datetime import datetime as _dt                              # noqa: PLC0415
    txt = str(s or "").strip()
    if not txt:
        return None
    if txt.endswith("Z"):
        txt = txt[:-1] + "+00:00"
    try:
        d = _dt.fromisoformat(txt)
    except Exception:                                                # noqa: BLE001
        return None
    if d.tzinfo is not None:
        d = d.astimezone()                                           # 转本机时区（与会话/调度器同口径）
        d = d.replace(tzinfo=None)
    return d


# ────────────── ㉛ 任务定义 ↔ 引擎内存一致（reload 检查，2026-11-19 加）──────────────
# 现象（2026-11-19 实测）：给 `apps\dsh_data_daily\tasks.json` 新增任务 `crypto-archive-1400`
#   （`cron 0 14 * * *`），`日更机械 --phase-carriers` 绿、⑪d/⑫ 也绿，**到点不跑**；
#   `/data-daily/api/state` 里 `scheduler.tasks` 仍是 14 条、新任务没有 `nextFireAt`。
# 根因：引擎**不 watch** 任务定义，只在启动时 `loadTasks()`（`apps\dsh_data_daily\engine.js:559`），
#   装载成功打 `:615`「任务定义装载完成：N 条（<tasksFile>）」⇒ 文件改了、内存没改。
# 判据（**变严**，只判"能看得见"，不放宽任何既有口径）：取 `scheduler.log` 里**最后一条**
#   装载记录 `(t_load, n_load)`：
#     · 取不到装载记录 ⇒ 红（fail-closed：没有输入不许算过）；
#     · `n_load != tasks.json` 当前任务数 ⇒ 红（条数不符）；
#     · `tasks.json` 的 mtime > `t_load` ⇒ 红（**改过任务定义但没 reload**）；
#     · 否则绿。
# 反向控制（自检）：reload 之后（装载时间晚于 mtime 且条数相等）必须绿 —— 自检 ㉛a/㉛d。
# 负例化身（自检）：把 `mt > t_load` 写成 `mt < t_load` ⇒ ㉛a 立刻红、㉛b 转绿；
#   拿**第一条**装载记录而不是最后一条 ⇒ ㉛e 立刻红。
# 正解（本机，需 64 字节令牌）：`POST /data-daily/api/action`、header `x-data-daily-token`、
#   body `action=reload`；`reload` 只重读定义，**不打断在飞运行**。溯源 → `.agents\docs\已知陷阱.md`
#   同名条目（"改 tasks.json 不 reload ⇒ 新任务/新 cron 永不生效"）。
_TASK_LOAD_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) [+-]\d{2}:\d{2} \[info\] "
    r"任务定义装载完成：(\d+) 条")


def last_task_load(sched_log_text: str):
    """`scheduler.log` 文本 → **最后一条**「任务定义装载完成：N 条」的 (本地 naive dt, N)；没有 ⇒ None。"""
    from datetime import datetime as _dt                              # noqa: PLC0415
    last = None
    for ln in (sched_log_text or "").splitlines():
        m = _TASK_LOAD_RE.match(ln.strip())
        if not m:
            continue
        try:
            last = (_dt.strptime(m.group(1), "%Y-%m-%d %H:%M:%S"), int(m.group(2)))
        except Exception:                                            # noqa: BLE001
            continue
    return last


def judge_tasks_reload(tasks_mtime, n_tasks_file: int, sched_log_text: str) -> tuple[bool, str, dict]:
    """㉛ 的判据本体（**纯函数**：只吃 mtime / 条数 / 日志文本，不读盘）。返回 (ok, why, detail)。"""
    from datetime import datetime as _dt                              # noqa: PLC0415
    if tasks_mtime is None:
        return False, ("取不到 `tasks.json` 的 mtime —— 判据输入坏了（fail-closed）"), {}
    mt = tasks_mtime if isinstance(tasks_mtime, _dt) else _dt.fromtimestamp(float(tasks_mtime))
    detail = {"tasks_mtime": mt.strftime("%Y-%m-%d %H:%M:%S"),
              "n_tasks_file": int(n_tasks_file), "last_load_at": None, "last_load_n": None}
    got = last_task_load(sched_log_text)
    if got is None:
        detail["why"] = "no_load_record"
        return (False,
                "`scheduler.log` 里**没有**「任务定义装载完成：N 条」记录 —— 判据没有输入就不能算过"
                "（fail-closed；日志被轮转/删了也要先修它）", detail)
    t_load, n_load = got
    detail["last_load_at"] = t_load.strftime("%Y-%m-%d %H:%M:%S")
    detail["last_load_n"] = n_load
    if n_load != int(n_tasks_file):
        detail["why"] = "count_mismatch"
        return (False,
                "引擎内存里是 **%d** 条任务，`tasks.json` 现在是 **%d** 条 —— **改过任务定义但没 reload**"
                "（正解：`POST /data-daily/api/action` + `x-data-daily-token` + `action=reload`；"
                "最后一次装载 %s）" % (n_load, int(n_tasks_file), detail["last_load_at"]), detail)
    if mt > t_load:
        detail["why"] = "mtime_after_load"
        return (False,
                "`tasks.json` 的 mtime **%s** 晚于引擎最后一次装载 **%s** —— **改过任务定义但没 reload**"
                "（新增任务 / 改 cron / 改 argv 后引擎不会自动重读；正解见已知陷阱同名条目）"
                % (detail["tasks_mtime"], detail["last_load_at"]), detail)
    detail["why"] = "ok"
    return True, ("定义与内存一致（装载 %s / %d 条，晚于 mtime %s）"
                  % (detail["last_load_at"], n_load, detail["tasks_mtime"])), detail


#: ⑫「历史空洞」补拉窗口建议的**唯一读数**（DEF-20261128-01 ②）。
#: 为什么写死 111：crypto-batch 单轮实测 111 分钟（2026-11-24 08:57:02 起跑 → 10:48:11 完成，
#: `scheduler.log`）。读数变化只改这一个常量；自检 ⑫-refill 钉住"文案里必须出现它"，
#: 改文案忘记同步会被判红。
CRYPTO_BATCH_RUN_MIN = 111
#: 三个已知占用峰（建议里必须点出来，避免"给个时间却没避开就白等"）。
BUSY_PEAKS = ("03:30 rawbackfill", "08:30 cryptobatch", "14:00 cryptoarchive")


def refill_window_advice(task: str, n_slots: int = 1,
                         oldest_age_h: float | None = None) -> str:
    """⑫ 的**历史空洞**条目 → 一句**可执行**的补拉窗口建议（纯函数，自检 ⑫-refill 钉死）。

    为什么要它（DEF-20261128-01 ②）：⑫ 原来只说「触发后中断 + 没有后续成功轮次覆盖该业务日」
    —— 人读到的是"去看日志"，而真正该做的是"排一个独占窗口补那一天"。两类任务的补法不同：

    · `crypto*`（crypto-batch / crypto-retry-*）：crypto-batch **每轮只处理当天业务日**
      ⇒ 历史业务日的空洞**不会**被后续轮次自然覆盖（这就是 11-29/11-30 那两条一直红的机理），
      必须一次独占写锁的补拉；单轮实测 111 分钟。
    · 其它任务：给通用建议（≥2 小时独占窗口 + 用任务自己的补跑/补漏入口重跑该业务日）。

    ⚠️ 只产出**建议文本**，不改任何判定：⑫ 照旧判红，转绿仍只认 `catchUpFor`/HEAL_DECL 两条出口。
    """
    age = ""
    if oldest_age_h is not None and oldest_age_h > 0:
        age = "；最早一个已欠 %.0f 小时" % oldest_age_h
    if str(task).startswith("crypto"):
        return ("补拉窗口建议：该业务日需一次**独占写锁**的补拉 —— crypto 链单轮实测 "
                "%d 分钟（2026-11-24 实测），请留 ≥2 小时；可行时段 = 03:30 rawbackfill 之后 ~ "
                "08:30 cryptobatch 之前，或 14:00 cryptoarchive 之后（避开 %s）；"
                "夜间链**不会自愈**（crypto-batch 每轮只处理当天业务日），补完后本槽位才会"
                "按 `catchUpFor`/HEAL_DECL 转绿%s"
                % (CRYPTO_BATCH_RUN_MIN, " / ".join(BUSY_PEAKS), age))
    return ("补拉窗口建议：留 ≥2 小时独占窗口（避开 %s），用该任务自己的补跑/补漏入口重跑该业务日；"
            "补完后本槽位才会按 `catchUpFor`/HEAL_DECL 转绿%s"
            % (" / ".join(BUSY_PEAKS), age))


def judge_slot_freshness(tasks: dict, fires: dict, start, end, now,
                         mech_dir=None, fire_rcs: dict | None = None,
                         sched_state: dict | None = None, starts: dict | None = None,
                         runs: dict | None = None, mech_rounds: dict | None = None,
                         restarts: list | None = None,
                         created_at: dict | None = None) -> tuple[list[str], dict]:
    """⑫ 的判据本体（**纯函数**：只吃内存里的数据，不读盘；自检直接喂夹具）。

    返回 (fails, info)。判红条件（两类分开报，**都判红**）：
      · 某个**到期槽位**（≥ since、≤ now、按星期语义）在容差内**没有**终态记录
        ⇒ 再归因：**触发后中断**（有 start 无 finish / state 已认领槽位 / 终态 interrupted）
        或 **未触发**（调度器根本没认领过这个槽位）；
      · 任务 `enabled` 且 cron 合法，但**零**终态记录（从未运行）——若同时有中断证据，
        报「触发后中断」，归因不同、仍然红。
    不判红：无到期槽位（如周末对 `1-5`）、未来槽位、上线前的槽位、in-flight 宽限内的槽位、
    以及**已用 `catchUpFor` 明确关联并补跑成功**的槽位（数据已补上，留 note）；
    还有 **2026-11-11 新增**的「**已自愈（留痕）**」—— 中断槽位**之后**存在一次 rc=0 且
    **台账自己声明覆盖同一业务日**的轮次（见 `HEAL_DECL` / `find_healing_round`）。
    已自愈的槽位**仍然出现在** `interrupted` 列表里（"已自愈"≠"没发生过"），只是不再计入 fails。
    🆕 **创建下界**（2026-11-11）：`created_at[tid]` 之前到期的槽位**不算欠账** —— 任务诞生前
    不该有流水。它只**减少**欠账；`created_at` 里没有该任务（含"取不到创建时间"）⇒ 不过滤，
    「从未运行」照旧判红（fail-closed）。

    参数（后几个为 2026-11-11 新增，全部可选 ⇒ 老夹具行为不变）：
      `sched_state` = `state.json` 的 `tasks` 段（`sched_state()` 的返回值里的 "tasks"）；
      `starts` = 启动态账本 `{task: [start...]}`；`runs` = 终态记录 `{task: [record...]}`；
      `mech_rounds` = `{task: mech_rounds(...)}`（编排器台账轮次，⑫ 的「已自愈」**唯一证据源**）；
      `restarts` = `sched_engine_restarts()`（只用于给中断条目补"被谁杀"的旁证）。
      只给 `fires` 不给 `runs` 时，按"每条 fire 都是一次成功终态"补齐（保持老自检口径）。
    """
    from datetime import datetime as _dt, timedelta as _td       # noqa: PLC0415
    all_ts = [t for v in (fires or {}).values() for t in v]
    g_since = min(all_ts) if all_ts else _dt(1970, 1, 1)
    if runs is None:
        runs = {tid: [{"startedAt": t, "status": "success"} for t in (ts or [])]
                for tid, ts in (fires or {}).items()}
    state_map = sched_state or {}
    opened = open_starts(starts or {}, runs)
    rows: list = []
    fails: list[str] = []
    notes: list[str] = []
    #: ⑫ 的「历史空洞」建议（DEF-20261128-01 ②）：机器可读一份，人读同时拼进红条目。
    refill_advice: list[dict] = []
    for tid in sorted(tasks or {}):
        t = tasks[tid] or {}
        sch = t.get("schedule") or {}
        if sch.get("kind") != "cron" or not t.get("enabled"):
            continue
        expr = sch.get("expr") or ""
        recs = list((runs or {}).get(tid) or [])
        got = [r.get("startedAt") for r in recs if r.get("startedAt") is not None]
        st_row = state_map.get(tid) or {}
        open_rows = opened.get(tid) or []
        # 逐任务下界 = `max(引擎上线, 该任务首条流水)` **再减容差**。
        # ⚠️ 减容差是必须的（实测两处踩到）：流水的 `startedAt` 常**略晚于**槽位时刻
        #    （`backup-raw` 11-08 的 05:30 槽，run 记的是 05:30:00.974）⇒ 不减容差会把
        #    "任务自己的第一个槽位"漏在窗口外，整个任务从表里消失（比误报更糟：静默）。
        t_since = (max(g_since, min(got)) - _td(minutes=SLOT_TOLERANCE_MIN)
                   if got else g_since)
        try:
            due_all = cron_due_slots(expr, start, end, now=now)
        except Exception as e:                                   # noqa: BLE001
            fails.append("⑫ %s：cron `%s` 解析失败（%s）—— 解析不了就算不过（fail-closed）"
                         % (tid, expr, str(e)[:120]))
            continue
        due_after_since = [dt for dt in due_all if dt >= t_since]
        # 🔴 创建下界（2026-11-11，见 `task_created_at` 的 docstring）：任务**诞生之前**的槽位
        #    不算欠账 —— 但只许用它**减少**欠账；取不到创建时间 ⇒ 不过滤（fail-closed 保持原判）。
        created = (created_at or {}).get(tid)
        _by_created = ([dt for dt in due_after_since if dt < created]
                       if created is not None else [])
        due = ([dt for dt in due_after_since if dt >= created]
               if created is not None else list(due_after_since))
        if due:
            due_why = ""
        elif not due_all:
            due_why = "窗口内本来没有该 cron 槽位（周语义/月语义）"
        elif _by_created:
            due_why = ("任务创建于 %s，晚于窗口内全部 %d 个槽位（最近一个 %s）"
                       % (created.strftime("%Y-%m-%d %H:%M"), len(_by_created),
                          _by_created[-1].strftime("%Y-%m-%d %H:%M")))
        else:
            due_why = ("窗口内槽位全部早于逐任务下界 %s"
                       % t_since.strftime("%Y-%m-%d %H:%M"))
        created_s = created.strftime("%Y-%m-%d %H:%M") if created is not None else None
        ph = task_phase(t)
        led = mech_ledger_count(ph, mech_dir)
        if not got:
            if not due:
                # 🆕 2026-11-11：零流水 **且窗口内没有到期槽位** ⇒ 「从未运行」不成立（不红也不是绿）
                rows.append({"task": tid, "cron": expr, "due": 0, "fired": 0,
                             "ledgers": led, "missing": [], "never": False,
                             "interrupted": [], "untriggered": [], "in_flight": [],
                             "recovered": [], "created": created_s, "due_why": due_why})
                notes.append("⋯ %s：`enabled` 但窗口内 **0 个到期槽位**（%s）—— "
                             "不适用「从未运行」判据（到期后仍零流水才会在 ⑫k 判红）"
                             % (tid, due_why))
                continue
            # 从没落过终态：先看有没有"起跑过但被中断"的证据（否则报"从未运行"会掩盖真因）
            _created_tail = ("" if created is not None else
                             "；⚠️ 创建时间不可判定（`createdAt`/git 均取不到）⇒ 按 fail-closed 仍判红")
            interrupted_never = []
            for dt in due:
                kind, detail = classify_due_slot(dt, [], st_row, open_rows, now)
                if kind == "interrupted":
                    interrupted_never.append((dt, detail))
            if interrupted_never:
                rows.append({"task": tid, "cron": expr, "due": len(due), "fired": 0,
                             "ledgers": led, "missing": [], "never": False,
                             "interrupted": [dt.strftime("%Y-%m-%d %H:%M")
                                             for dt, _ in interrupted_never],
                             "untriggered": [], "in_flight": [], "recovered": [],
                             "created": created_s, "due_why": due_why,
                             "interrupted_detail": [d for _, d in interrupted_never]})
                fails.append("⑫ %s：**触发后中断**（`runs.jsonl` 零终态；%s）—— "
                             "任务起跑过但被中断，从未成功完成过一次；先看 `scheduler.log`、"
                             "`runs_started.jsonl` 与进程树被杀记录%s"
                             % (tid, "、".join(dt.strftime("%Y-%m-%d %H:%M")
                                              for dt, _ in interrupted_never[:5]),
                                _created_tail))
            else:
                rows.append({"task": tid, "cron": expr, "due": len(due), "fired": 0,
                             "ledgers": led, "missing": [], "never": True,
                             "interrupted": [], "untriggered": [], "in_flight": [],
                             "recovered": [], "created": created_s, "due_why": due_why})
                fails.append("⑫ %s：`enabled` 但**从未运行**（`runs.jsonl` 里零记录；窗口内 "
                             "%d 个到期槽位 %s~%s）—— 任务挂了却一次都没跑，等于没挂%s"
                             % (tid, len(due),
                                due[0].strftime("%Y-%m-%d %H:%M"),
                                due[-1].strftime("%Y-%m-%d %H:%M"), _created_tail))
            continue
        missing, in_flight, interrupted, recovered = [], [], [], []
        healed: list = []                 # 已自愈（留痕）的槽位时刻
        healed_entries: list = []         # 留痕条目（槽位 / 被杀原因 / 覆盖轮 / 证据路径）
        unhealed_why: dict = {}           # 未自愈的槽位 → 为什么（负例要看得见）
        in_flight_detail: list[str] = []
        interrupted_detail: dict = {}

        def _try_heal(dt, detail):
            """中断槽位 → 已自愈？返回 True = 已自愈（不判红，但留下条目）。

            `catchUp=skip` 任务（DEF-20261130-03）走 `skip_catchup_heal` 的两条可证出口；
            其余任务只对 `HEAL_DECL` **登记过**的生效；未登记 / 无证据 ⇒ False（保持判红）。
            """
            if tid in SKIP_CATCHUP_TASKS:
                _ok, _info = skip_catchup_heal(dt, recs, SKIP_HEAL_DECL.get(tid) or [])
                if not _ok:
                    unhealed_why.setdefault(dt, str(_info.get("why") or ""))
                    return False
                healed.append(dt)
                healed_entries.append({
                    "slot": _info["slot"],
                    "killed_by": killed_by_hint(dt, st_row, restarts),
                    "interrupt_evidence": detail,
                    "covered_by": _info.get("covered_by") or {"decl": _info.get("decl")},
                    "healed_by": _info.get("healed_by"),
                    "evidence": [str(p) for p in (SCHED_RUNS_JSONL, SCHED_STARTS_JSONL,
                                                  SCHED_STATE_JSON, SCHED_LOG)
                                 if str(p) and pathlib.Path(p).exists()],
                })
                return True
            decl = HEAL_DECL.get(tid)
            if not decl or mech_rounds is None:
                return False
            rnd, tried = find_healing_round(dt, (mech_rounds or {}).get(tid) or [], decl)
            if rnd is None:
                if tried:
                    unhealed_why[dt] = "；".join(tried[:3])
                return False
            day = slot_business_day(dt, decl)
            healed.append(dt)
            healed_entries.append({
                "slot": dt.strftime("%Y-%m-%d %H:%M"),
                "killed_by": killed_by_hint(dt, st_row, restarts),
                "interrupt_evidence": detail,
                "covered_by": {
                    "ledger": rnd.get("path"),
                    "started": (rnd.get("started").strftime("%Y-%m-%d %H:%M:%S")
                                if rnd.get("started") else None),
                    "exit_code": rnd.get("exit_code"), "verdict": rnd.get("verdict"),
                    "day": rnd.get("day"),
                    "window": [[a.isoformat(), b.isoformat()]
                               for a, b in (rnd.get("windows") or [])],
                    "why": round_covers(day, rnd)[1],
                },
                "evidence": [str(p) for p in (SCHED_RUNS_JSONL, SCHED_STARTS_JSONL,
                                              SCHED_STATE_JSON, SCHED_LOG,
                                              pathlib.Path(str(rnd.get("path") or "")))
                             if str(p) and pathlib.Path(p).exists()],
            })
            return True
        for dt in due:
            kind, detail = classify_due_slot(dt, recs, st_row, open_rows, now)
            if kind == "fired":
                continue
            if kind == "recovered":
                recovered.append(dt)
                continue
            if kind == "interrupted":
                interrupted.append(dt)          # ⚠️ 无论是否自愈都进 interrupted（留痕）
                interrupted_detail[dt] = detail
                _try_heal(dt, detail)
                continue
            if kind in ("inflight", "catchup_inflight"):
                in_flight.append(dt)
                if detail:
                    in_flight_detail.append("%s（%s）" % (dt.strftime("%Y-%m-%d %H:%M"), detail))
                continue
            # 2026-11-11（`DEF-20261111-24`）：「未触发 vs 触发后中断」的归因证据必须**持久**。
            # 上面 `classify_due_slot` 的认领证据是 `state.lastScheduledAt` —— 它会被**下一轮成功**
            # 顶到新槽位（今天 22:40 就发生过）⇒ 历史中断槽位退化成"未触发"、自愈出口失效。
            # 这里对 `HEAL_DECL` 登记任务改看**落盘台账**：隔天 rc=0 补跑轮覆盖该业务日
            # ⇒ 该业务日的常规槽位没有正常收尾 ⇒ 判「触发后中断」并走同一条自愈出口。
            # ⚠️ 不扩白名单、不改三条覆盖判据；同日成功/窗口不覆盖 ⇒ 仍判「未触发」（⑫ak/⑫al 钉住）。
            _ev, _why_ev = ledger_interrupt_evidence(
                dt, (mech_rounds or {}).get(tid) or [], HEAL_DECL.get(tid))
            if _ev:
                interrupted.append(dt)
                interrupted_detail[dt] = _why_ev
                _try_heal(dt, _why_ev)
                continue
            missing.append(dt)
        unresolved = [dt for dt in interrupted if dt not in healed]
        # `rc` 旁证：该任务在窗口内的触发**退出码**（"触发 ≠ 跑成"，见 `sched_fire_rcs`）
        rcs = sorted({rc for dt, rc in ((fire_rcs or {}).get(tid) or {}).items()
                      if start <= dt.date() <= end and rc is not None})
        if rcs and any(rc not in (0,) for rc in rcs):
            notes.append("⚠ %s：窗口内触发过但**有非 0 退出码** %s —— 「触发 ≠ 跑成」，"
                         "先看该轮台账（不是本判据判红；失败本身归 `failed`）"
                         % (tid, rcs))
        rows.append({"task": tid, "cron": expr, "due": len(due),
                     "fired": len(due) - len(missing) - len(in_flight) - len(unresolved)
                              - len(recovered) - len(healed),
                     "ledgers": led,
                     "missing": [dt.strftime("%Y-%m-%d %H:%M") for dt in missing],
                     "interrupted": [dt.strftime("%Y-%m-%d %H:%M") for dt in interrupted],
                     "healed": healed_entries,
                     "unresolved_interrupted": [dt.strftime("%Y-%m-%d %H:%M")
                                                for dt in unresolved],
                     "recovered": [dt.strftime("%Y-%m-%d %H:%M") for dt in recovered],
                     "in_flight": [dt.strftime("%Y-%m-%d %H:%M") for dt in in_flight],
                     "rcs": rcs, "never": False,
                     "created": created_s, "due_why": due_why})
        if not due:
            notes.append("⋯ %s：窗口内 **0 个到期槽位**（%s）—— 本轮无欠账可判（不是绿也不是红）"
                         % (tid, due_why))
        if recovered:
            notes.append("✓ %s：%d 个槽位**触发后中断但补跑成功**（%s）—— 数据已补上；"
                         "中断本身仍见 `runs.jsonl` 的 interrupted 行"
                         % (tid, len(recovered),
                            "、".join(dt.strftime("%Y-%m-%d %H:%M") for dt in recovered[:3])))
        if healed:
            notes.append("✓ %s：%d 个槽位**触发后中断但已由后续成功轮次覆盖**（已自愈·留痕 %s）"
                         "—— 中断本身仍记在 `interrupted` 与 `healed` 条目里"
                         "（含被杀原因 / 覆盖轮 rc 与台账 / 证据路径），只是不再判红；"
                         "复核看 `--json` 的 `data.slot_freshness.rows[].healed`"
                         % (tid, len(healed),
                            "、".join(dt.strftime("%Y-%m-%d %H:%M") for dt in healed[:3])))
        if in_flight:
            notes.append("⋯ %s：%d 个槽位**到期未落账但在 in-flight 宽限（%d 分）内**，"
                         "本轮不判红（%s）"
                         % (tid, len(in_flight), SLOT_INFLIGHT_GRACE_MIN,
                            "、".join(dt.strftime("%Y-%m-%d %H:%M") for dt in in_flight[:3])))
        if unresolved:
            _why_all = "；".join(
                "%s（%s%s）" % (dt.strftime("%Y-%m-%d %H:%M"), interrupted_detail.get(dt, ""),
                                ("；**后续成功轮次都不覆盖该业务日**：" + unhealed_why[dt])
                                if dt in unhealed_why else "；**没有后续成功轮次**")
                for dt in unresolved[:5])
            # ⑫ 的「历史空洞」必须**可派工**：不只是"去看日志"，要给出补拉窗口建议
            # （DEF-20261128-01 ②）。advisory 只拼人读文案 + 落进 info，**不改判红**。
            _oldest = min(unresolved)
            _age_h = max(0.0, (now - _oldest).total_seconds() / 3600.0)
            _advice = refill_window_advice(tid, len(unresolved), _age_h)
            refill_advice.append({"task": tid, "slots": len(unresolved),
                                  "oldest": _oldest.strftime("%Y-%m-%d %H:%M"),
                                  "age_h": round(_age_h, 1), "advice": _advice})
            fails.append("⑫ %s：cron `%s` 有 %d 个槽位**触发后中断**（%s）—— 触发后没有终态"
                         "（进程树被杀/引擎重启，如 2026-11-10 22:42 DSH 自动升级杀掉 research），"
                         "**且没有后续成功轮次覆盖该业务日**（带 `--补漏` 的任务若已被下一轮补上，"
                         "会判成「已自愈（留痕）」而不再判红；这里判红 = 真没补上）；"
                         "先看 `scheduler.log` 与 `runs.jsonl`/`runs_started.jsonl`；%s"
                         % (tid, expr, len(unresolved), _why_all, _advice))
        if missing:
            fails.append("⑫ %s：cron `%s` 有 %d 个**到期槽位未触发**（%s）—— 调度器没有认领"
                         "这些槽位（引擎没起/cron 没命中/任务缺失），数据不会自己补"
                         "（先看 `scheduler.log` 与 `runs.jsonl`）"
                         % (tid, expr, len(missing),
                            "、".join(dt.strftime("%Y-%m-%d %H:%M") for dt in missing[:5])))
    notes.append("起判 since=%s（引擎首条流水）；容差 ±%d 分；in-flight 宽限 %d 分；"
                 "周末/未来/上线前不算缺；中断与未触发**都判红**；转绿只有两条可证的出口："
                 "① `catchUpFor` 明确关联的补跑成功；② 「已自愈（留痕）」= 中断槽位**之后**的 "
                 "rc=0 轮次、其台账 `day`/`--start…--end` **自己声明**覆盖同一业务日"
                 "（只对 `HEAL_DECL` 登记的任务启用，未解决的中断照旧红）"
                 % (g_since.strftime("%Y-%m-%d %H:%M"), SLOT_TOLERANCE_MIN,
                    SLOT_INFLIGHT_GRACE_MIN))
    # 🔴 DSH 自动升级的机制提示（2026-11-11 加）：升级窗口 = **在飞任务会被杀**。
    #    这里写成固定 note 是为了"每次跑都能看见"，不是一次性的文档说明。
    notes.append("⚠ DSH 升级/重启窗口 = **在飞任务会被杀**（进程树被杀、`runs_started` 有 start 无 finish）："
                 "升级前请避开长任务窗口 —— research 22:40 / crypto-batch 08:30 / rawbackfill 03:30 "
                 "（实测 crypto-batch 单轮 117~145 分钟）；升级后**第一件事**：看 `runs_started.jsonl` "
                 "是否有 start 无终态、再看本 ⑫ 的 `interrupted`/`healed`")
    info = {"days": (end - start).days + 1,
            "since": g_since.strftime("%Y-%m-%d %H:%M"),
            "now": now.strftime("%Y-%m-%d %H:%M:%S"),
            "tolerance_min": SLOT_TOLERANCE_MIN,
            "inflight_grace_min": SLOT_INFLIGHT_GRACE_MIN,
            "rows": rows, "notes": notes,
            "missing": [f for f in fails],
            "interrupted": [f for f in fails if "触发后中断" in f],
            "untriggered": [f for f in fails if "未触发" in f],
            # 已自愈（留痕）全景：门禁/幕僚按 `--json` 直接取，不必自己拼
            "healed": [dict(e, task=r.get("task"))
                       for r in rows for e in (r.get("healed") or [])],
            "unresolved_interrupted": [{"task": r.get("task"), "slots": r.get("unresolved_interrupted")}
                                       for r in rows if r.get("unresolved_interrupted")],
            # ⑫ 的「历史空洞」补拉窗口建议（DEF-20261128-01 ②）：派工方直接取这条，
            # 不必再去日志里自己推"该排多长窗口、避开哪个峰"。
            "refill_advice": refill_advice}
    return fails, info


def sched_engine_ids(path=None) -> tuple[dict, str | None]:
    """读 `runs_started.jsonl`（**启动态**）→ ({runId: engineId}, 错误信息)。

    ⑭「这台引擎有没有漏写 reason」只能靠它定归属：**`runs.jsonl` 的终态记录里没有 engineId**，
    归属只落在启动态那份账本上（一次 attempt 一行 `kind=start`）。

    返回 `({}, None)` = 读到但没有可用条目；`({}, "…: …")` = 读不了（缺失/权限/坏文件）。
    调用方对**任何拿不到映射的情形都必须 fail-closed**（照旧纳入 ⑭，不许因缺映射静默放过）。
    """
    p = pathlib.Path(path or SCHED_STARTS_JSONL)
    out: dict = {}
    try:
        with p.open(encoding="utf-8", errors="replace") as fh:
            for ln in fh:
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    row = json.loads(ln)
                except Exception:                                    # noqa: BLE001
                    continue
                if not isinstance(row, dict):
                    continue
                rid, eid = row.get("runId"), row.get("engineId")
                if rid and eid:
                    out[str(rid)] = str(eid)
        return out, None
    except OSError as e:
        return {}, "%s: %s" % (type(e).__name__, e)


def judge_reason_coverage(records: dict, engine: dict, *, started_map=None,
                          started_error=None, since=None, limit: int = 5) -> dict:
    """⑭ 的判据本体：**这台引擎**装载后，凡 `status != 'success'` 就必须有 `reason`。

    归属判据（2026-11-19 Lead 拍板 (c)，取代"按时间切窗"）：
      · 记录 runId 在 `runs_started.jsonl` 里能查到 engineId ⇒ **只认 `engineId == state.engine.id`**；
        对不上的记进 `out_of_scope`（上一台引擎的账，不拿今天的判据去追）；
      · 🔴 **fail-closed**：`started_error`（映射读不了）或 runId **查不到** ⇒ **照旧纳入**，
        绝不因"缺映射"静默跳过（否则删一行启动态账本就能把红刷绿）；
      · `state.engine.id` 缺失 ⇒ 退化为"全部纳入"（`scope = "fallback:no_engine_id"`）。
    `since` 只作**下限**（挡住更早的存量），主判据是 engineId。

    返回 dict（进 `info["reason_coverage"]`）：含 `engine_id` / `since` / `since_role` / `scope` /
    `records`（= `in_scope`）/ `missing` / `offenders` / `out_of_scope{_n}` / `join_missing_n`。
    """
    ver = str((engine or {}).get("codeVersion") or "")
    eid = str((engine or {}).get("id") or "")
    smap = dict(started_map or {})
    rq: dict = {
        "engine_code_version": ver or None,
        "engine_id": eid or None,
        "since": REASON_SINCE_STR,
        "since_role": "仅作下限；主判据 = runs_started.jsonl 的 engineId == state.engine.id",
        "scope": "engine_id" if eid else "fallback:no_engine_id",
        "records": 0, "in_scope": 0, "missing": 0, "offenders": [],
        "out_of_scope_n": 0, "out_of_scope": [], "join_missing_n": 0,
    }
    if started_error:
        rq["scope"] = "fallback:started_unavailable"
        rq["started_error"] = started_error
    for task, rows in (records or {}).items():
        for r in (rows or []):
            st = r.get("startedAt")
            if st is None or (since is not None and st < since):
                continue
            if r.get("status") == "success":
                continue
            rid = r.get("runId")
            rid = str(rid) if rid is not None else ""
            owner = smap.get(rid) if (rid and not started_error) else None
            if started_error:
                in_scope = True                       # fail-closed：映射读不了 ⇒ 全部纳入
            elif owner is None:
                in_scope = True                       # fail-closed：查不到归属 ⇒ 纳入
                rq["join_missing_n"] += 1
            else:
                in_scope = (owner == eid) if eid else True
            if not in_scope:
                rq["out_of_scope_n"] += 1
                if len(rq["out_of_scope"]) < limit:
                    rq["out_of_scope"].append({
                        "task": task, "runId": rid or None, "engineId": owner,
                        "status": r.get("status"),
                        "startedAt": st.strftime("%Y-%m-%d %H:%M:%S")})
                continue
            rq["records"] += 1
            if r.get("reason"):
                continue
            rq["missing"] += 1
            if len(rq["offenders"]) < limit:
                rq["offenders"].append("%s %s status=%s %.0f ms runId=%s" % (
                    st.strftime("%Y-%m-%d %H:%M:%S"), task, r.get("status"),
                    float(r.get("durationMs") or 0), rid or "—"))
    rq["in_scope"] = rq["records"]
    return rq


def fmt_commit_shortfall(n: int) -> str:
    """⑭b「提交内存超线」告警文案（**单独成函数**：2026-12-06 这行 `%` 转义写错、命中分支必崩）。

    🔴 为什么单独可调用：原先把文案内联在 `main()` 的 `warns.append(... % n)`，而
    `judge_memory_consistency` 有自证、**文案没有** ⇒ 一个 `%` 转义错误直到当天真有 3 条 commit
    超线、命中该分支时才以 `TypeError: not enough arguments for format string` 崩掉整个体检脚本
    （2026-12-06 02:50 / 02:51 一晚崩两次，两轮都拿不到 verdict）。自证 ⑭b-8 直接调本函数 ⇒ 文案坏了当场红。
    """
    return (
        "⑭b %d 条 `memory_guard` 是**提交内存超线**拒绝（物理占用可 ≤85%%，形状自洽）："
        "证据 = stdout 的 `提交内存 … > 红线 …` 或结构化 commitPct/commitLimitPct"
        "（2026-11-24 起守卫同时判 commit 95%%；2026-12-06 02:40 轮实测假红已修）"
        % n
    )


def judge_memory_consistency(records: dict, *, since=None, limit: int = 5,
                             fix_at=None) -> dict:
    """⑭b 的判据本体：`reason.code == 'memory_guard'` 却 `memPct <= limitPct` ⇒ **自相矛盾**。

    为什么这是"自洽性"而不是阈值：内存守卫按占用拒绝时，占用必然**高于**红线。
    "占用 52.5% ≤ 红线 85%" 同时被判成"被守卫拒绝"，只可能是判据把**通过行**当成了拒绝行
    （2026-11-19 P0：兜底正则没钉 `✗`，盘上 17 条 `memory_guard` 全是这么来的）。

    2026-11-22 两处修正（DEF 派单：⑭b「数字自相矛盾」）：
      ① **修复时刻分档**（`MEM_GUARD_ENGINE_FIX_AT`）：引擎修复（二次重载确认）**之前**写入的记录是
         **存量**、不是"今天还在犯" ⇒ 进 `legacy`（人读层 WARN + 7 天窗口自愈，不进 verdict）；
         **之后**再出现同样的形状才是 `contradictions`（回归探测器，判红）。理由 = 记录是历史事实、
         订正不了也别手改（P0 证据 §⑩），而"永久红"会把长期红训练成噪声（G4 老坑）。
         边界的保守性已实测：`runs.jsonl` 里 17 条 `memory_guard` **全部** ≤ 2026-11-19 19:21:30，
         修复时刻之后到今 **0 条** ⇒ 无论取 19:37:46 还是 01:15，分档结果相同，不会遮住任何回归。
      ② **守卫有第二种拒绝形状**（`内存守卫.judge()` 的 `require_gb`：可用 GB < 本次要求）：
         带 `requireGb` 且 `availGb < requireGb` 的记录**形状自洽**，不是矛盾（旧 docstring 断言"只有一种
         形状" ⇒ 真·require 拒绝会被误判成矛盾 = 潜在假红）。历史 17 条都不带 `requireGb`，不受影响。
      ③ 两个数字缺失（老文案只给 `内存已超红线` 提示、没有自检行）⇒ **不算矛盾**（没数字谈不上自洽）。
      ④ **第三种拒绝形状 = 提交内存（commit）超线**（2026-12-06 02:40 轮实测假红）：
         `内存守卫.judge()` 自 2026-11-24 起同时判「提交内存 > 95%」。该形状下**物理占用可以低于 85%**
         而整条自检仍打 `✗`（判断题合格与否，不是占用量本身），生产端打的 `ADATA_SKIP … mem=84.4
         limit=85` 里也只有物理占用 ⇒ 按 ①②③ 的口径会被判成"自相矛盾"。实例：2026-12-05 22:43:49
         research 记录（占用 84.4% ≤ 85%，但 stdout 明写 `提交内存 97.8% > 红线 95%`）。
         判定：先看结构化 `commitPct/commitLimitPct`，再看 `stdoutTail` 里的
         `提交内存 X% > 红线 Y%`（X>Y 才算）；命中 ⇒ 记 `commit_shortfall`、**不算矛盾**。
         🔴 这不是放宽：**没有提交内存证据时照旧判红**（⑭b-6 负例钉死），真回归（通过行 ✓ 被当拒绝）
         仍然抓得住；改的只是"哪种拒绝形状算自洽"。

    - `since` 由调用方给（main 里 = `max(REASON_SINCE_STR, now - SLOT_WINDOW_DAYS)`）：
      存量靠窗口滚出去自愈，不做永久红。
    返回 dict（进 `info["memory_consistency"]`）：`checked_since` / `fix_at` / `records`（窗口内带数字的
    条数）/ `contradictions`（**修复后**回归条数，判红）/ `legacy`（修复前存量条数，WARN）/
    `require_shortfall` / `commit_shortfall` / `offenders` / `legacy_offenders` / `skipped_no_number`。
    """
    mc: dict = {"checked_since": REASON_SINCE_STR, "fix_at": "", "records": 0,
                "contradictions": 0, "legacy": 0, "require_shortfall": 0,
                "commit_shortfall": 0,
                "offenders": [], "legacy_offenders": [], "skipped_no_number": 0}
    try:
        from datetime import datetime as _dt_mc2                       # noqa: PLC0415
        _cut = fix_at if isinstance(fix_at, _dt_mc2) else _dt_mc2.strptime(
            str(fix_at or MEM_GUARD_ENGINE_FIX_AT), "%Y-%m-%d %H:%M:%S")
        mc["fix_at"] = _cut.strftime("%Y-%m-%d %H:%M:%S")
    except Exception:                                                  # noqa: BLE001
        _cut = None
    for task, rows in (records or {}).items():
        for r in (rows or []):
            rsn = r.get("reason")
            if not isinstance(rsn, dict) or rsn.get("code") != "memory_guard":
                continue
            st = r.get("startedAt")
            if since is not None and st is not None and st < since:
                continue
            mp, lp = rsn.get("memPct"), rsn.get("limitPct")
            if not isinstance(mp, (int, float)) or not isinstance(lp, (int, float)):
                mc["skipped_no_number"] += 1
                continue
            mc["records"] += 1
            _req, _avg = rsn.get("requireGb"), rsn.get("availGb")
            if (isinstance(_req, (int, float)) and isinstance(_avg, (int, float))
                    and float(_avg) < float(_req)):
                mc["require_shortfall"] += 1        # 形状自洽：可用不足本次要求（不是"超红线被拒"）
                continue
            # ④ 提交内存（commit）拒绝形状：物理占用可低于 85%，整条自检仍 ✗（见 docstring ④）。
            #   证据优先级：结构化字段 > stdoutTail 原文（生产端 ADATA_SKIP 只带物理占用）。
            _cp, _cl = rsn.get("commitPct"), rsn.get("commitLimitPct")
            _commit_hit = (isinstance(_cp, (int, float)) and isinstance(_cl, (int, float))
                           and float(_cp) > float(_cl))
            if not _commit_hit:
                _tail = r.get("stdoutTail") or r.get("stdout_tail") or ""
                if isinstance(_tail, str) and _tail:
                    _m = re.search(r"提交内存\s*([\d.]+)%\s*>\s*红线\s*([\d.]+)%", _tail)
                    if _m:
                        _commit_hit = float(_m.group(1)) > float(_m.group(2))
            if _commit_hit:
                mc["commit_shortfall"] += 1         # 形状自洽：commit 超线触发拒绝，不是通过行被当拒绝
                continue
            if float(mp) <= float(lp):
                _line = ("%s %s（占用 %s%% ≤ 红线 %s%%，rc=%s）" % (
                    st.strftime("%Y-%m-%d %H:%M:%S") if st is not None else "?",
                    task, mp, lp, r.get("exitCode")))
                if _cut is not None and st is not None and st < _cut:
                    mc["legacy"] += 1
                    if len(mc["legacy_offenders"]) < limit:
                        mc["legacy_offenders"].append(_line)
                else:
                    mc["contradictions"] += 1
                    if len(mc["offenders"]) < limit:
                        mc["offenders"].append(_line)
    return mc


def self_test() -> int:
    """`judge_restartproof` / `judge_task_enabled` / `judge_xml_enabled` 的负例自检（纯函数，不碰 schtasks、不联网）。

    每条都对应一类真实失效形态；**负例是"改回旧行为必判红"的化身**。
    2026-10-18（D-01）：追加 ⑥~⑫ —— 启用态那一组的负例（旧判据不读启用态 ⇒ 这些断言必红）。
    """
    ok, n = True, 0

    def ck(name: str, cond: bool) -> None:
        nonlocal ok, n
        n += 1
        ok = ok and bool(cond)
        print(f"  {'✓' if cond else '✗'} {name}")

    ck("① S4U + StartWhenAvailable=true ⇒ 合格（当前形态）",
       judge_restartproof("S4U", "true")[0] is True)
    ck("② Password + true ⇒ 也合格（另一种'不管是否登录'写法）",
       judge_restartproof("Password", "true")[0] is True)
    ck("③ **InteractiveToken** ⇒ 判红（旧的失效形态：重启后没人登录全停）",
       judge_restartproof("InteractiveToken", "true")[0] is False)
    ck("④ S4U 但 StartWhenAvailable=false ⇒ 判红（错过不补跑）",
       judge_restartproof("S4U", "false")[0] is False)
    ck("⑤ XML 读不到（空串）⇒ 判红（fail-closed，不许静默算过）",
       judge_restartproof("", "")[0] is False)

    # ── ㉕ **载体感知**（DEF-20261103-05，2026-11-03）：⑦/⑦b/⑦b-2 必须认**当前载体** ──────────
    #   病灶：日更迁到 DSH 插件后 11 条 Windows 任务全 `Disabled`，而判据仍盯它们
    #   ⇒ 每轮 ⑦/⑦b/⑦b-2 全红 ⇒ 编排器 step 0 恒 FAIL ⇒ **真红被假红淹没**。
    #   负例：① 两张期望表键集不等 ⇒ 红（防"只改一张表"）；② 插件全禁用/文件坏 ⇒ 回落 Windows 档（fail-closed）。
    ck("㉖ 插件期望表与 Windows 期望表**键集完全相等**（迁移时漏改一张表即红；"
       f"差集 插件-窗口={set(EXPECT_PLUGIN_TASKS)-set(EXPECT_WIN_TASKS)} "
       f"窗口-插件={set(EXPECT_WIN_TASKS)-set(EXPECT_PLUGIN_TASKS)}）",
       set(EXPECT_PLUGIN_TASKS) == set(EXPECT_WIN_TASKS))
    _saved = PLUGIN_TASKS_JSON
    try:
        import tempfile as _tf
        _td = pathlib.Path(_tf.mkdtemp(prefix="adata_carrier_"))
        _ok_json = _td / "ok.json"
        _ok_json.write_text(json.dumps({"schema": 1, "tasks": [
            {"id": "daily-ingest", "enabled": True,
             "schedule": {"kind": "cron", "expr": "0 17 * * 1-5"},
             "command": {"exe": "py.exe", "args": ["日更机械.py", "--phase", "ingest"]}}]}),
            encoding="utf-8")
        globals()["PLUGIN_TASKS_JSON"] = _ok_json
        _k, _why = daily_carrier()
        ck(f"㉖b 插件里有 enabled 任务 ⇒ 载体判为 **plugin**（不再拿 Disabled 的旧任务判红）｜{_k} / {_why}",
           _k == "plugin")
        _off_json = _td / "off.json"
        _off_json.write_text(json.dumps({"schema": 1, "tasks": [
            {"id": "daily-ingest", "enabled": False, "schedule": {"expr": "0 17 * * 1-5"},
             "command": {"exe": "py.exe", "args": []}}]}), encoding="utf-8")
        globals()["PLUGIN_TASKS_JSON"] = _off_json
        _k2, _why2 = daily_carrier()
        ck(f"㉖c 插件任务**全禁用** ⇒ 回落 Windows 档（fail-closed：不许当成'插件在跑'）｜{_k2} / {_why2}",
           _k2 == "win")
        _bad_json = _td / "bad.json"
        _bad_json.write_text("{ 不是 json", encoding="utf-8")
        globals()["PLUGIN_TASKS_JSON"] = _bad_json
        _k3, _why3 = daily_carrier()
        ck(f"㉖d 插件文件坏 ⇒ 回落 Windows 档 + 说明原因（不静默变绿）｜{_k3} / {_why3}",
           _k3 == "win" and "解析失败" in _why3)
        globals()["PLUGIN_TASKS_JSON"] = _td / "nope.json"
        _k4, _why4 = daily_carrier()
        ck(f"㉖e 插件文件不存在 ⇒ 回落 Windows 档（迁移前形态）｜{_k4} / {_why4}",
           _k4 == "win" and "不存在" in _why4)
        os.environ["ADATA_DAILY_CARRIER"] = "win"
        ck("㉖f 环境变量强制 `ADATA_DAILY_CARRIER=win` ⇒ 认 Windows 档（可回滚/可对照）",
           daily_carrier()[0] == "win")
        os.environ.pop("ADATA_DAILY_CARRIER", None)
    finally:
        globals()["PLUGIN_TASKS_JSON"] = _saved

    # ── ⑪ 文档登记表 ↔ tasks.json（2026-11-04 加，DEF-20261103-10 验收 ③）──────────────────
    #   负例 = "文档少登一条 / 多写一条 / 缺标记 / 标记外的行冒充" 都必须能被认出来
    #   （否则下次迁载体还是一样漂移，而这次漂移已经让「加密重试」凭空消失了一整天）。
    _doc_ok = ("前文\n" + DOC_TASKS_BEGIN
               + "\n| `daily-ingest` | x |\n| `crypto-retry-1115` | y |\n" + DOC_TASKS_END + "\n后文\n")
    _ids_ok, _ = doc_plugin_ids(_doc_ok)
    ck("⑪a 两标记之间的 `| `<id>` |` 行 ⇒ 解析成 id 集合（表格其它列不会被误当 id）",
       _ids_ok == {"daily-ingest", "crypto-retry-1115"})
    _ids_dir, _why_dir = doc_plugin_ids("没有任何标记的正文\n| `daily-ingest` | x |")
    ck("⑪b 缺标记 ⇒ 空集 + 说明（fail-closed：认不出就算没登记，不许静默变绿）",
       not _ids_dir and "缺标记" in _why_dir)
    _ids_span, _ = doc_plugin_ids(
        DOC_TASKS_BEGIN + "\n| `a-task` | x |\n" + DOC_TASKS_END + "\n| `outside-task` | x |\n")
    ck("⑪c 标记**之外**的行不算（否则正文随便提一句 id 就能骗过双向判据）",
       _ids_span == {"a-task"})
    _real_doc, _real_why = doc_plugin_ids()
    _real_tasks = set((_plugin_tasks()[0] or {}).keys())
    ck("⑪d 真仓：日更编排.md §2.1 的 id 集合 == tasks.json 的 id 集合"
       + ("（文档多=%s / 文档少=%s）" % (sorted(_real_doc - _real_tasks),
                                      sorted(_real_tasks - _real_doc))),
       bool(_real_tasks) and _real_doc == _real_tasks)


    # ── ② 启用态（D-01，2026-10-18 加）：**"被禁用的任务照样打印 Task To Run:"** 是本次事故的盲区 ──
    #   负例是"改回旧行为（不读启用态）必判红"的化身：旧判据对 Disabled 只会给出"✓ 在挂"。
    ck("⑥ `Scheduled Task State=Enabled` ⇒ 合格（本机 10 条任务实测值）",
       judge_task_enabled("Enabled")[0] is True)
    ck("⑦ **`Disabled` ⇒ 判红**（本次开局事故形态：9 条任务被禁而⑦全绿）",
       judge_task_enabled("Disabled")[0] is False)
    ck("⑧ 读不到启用态（空串）⇒ 判红（fail-closed，不许静默算过）",
       judge_task_enabled("")[0] is False)
    ck("⑨ 认不出的值（如 `Unknown`）⇒ 判红（解析退化不许静默算过）",
       judge_task_enabled("Unknown")[0] is False)
    ck("⑩ 权威字段缺席时的兜底读数 `Status=Ready/Running` ⇒ 合格（但真禁用时读数是 Disabled，照样红）",
       judge_task_enabled("Ready")[0] is True and judge_task_enabled("Running")[0] is True)
    ck("⑪ XML `<Enabled>false</Enabled>`（第二条独立读数）⇒ 判红",
       judge_xml_enabled("false")[0] is False)
    ck("⑫ XML `<Enabled>` **缺席** = 启用（本机启用中的任务实测缺席）⇒ 合格",
       judge_xml_enabled("")[0] is True and judge_xml_enabled("true")[0] is True)

    # ── ⑬~⑯（2026-10-20 加）：**"查询失败" vs "任务不存在"** 的区分 + 直读 XML 的两个纯函数 ──
    #   负例是本次误报的化身：旧 `_MISSING_HINTS` 含裸的"找不到"，把环境受限的
    #   `找不到指定的**路径**` 判成"任务不存在" ⇒ 10 条在挂任务被报"未挂载"、⑦b 全红。
    ck("⑬ `找不到指定的*路径*`（查询环境受限）⇒ **不算**任务不存在",
       looks_missing("ERROR: The system cannot find the path specified.") is False
       and looks_missing("错误: 系统找不到指定的路径。") is False)
    ck("⑭ `找不到指定的*文件*`（真·任务不存在）⇒ 算",
       looks_missing("ERROR: The system cannot find the file specified.") is True
       and looks_missing("错误: 系统找不到指定的文件。") is True)
    ck("⑮ XML→`/TR`：`<Command>`+`<Arguments>` 能拼出判据要核的 phase 参数",
       "--phase ingest" in _tr_from_xml(
           "<Exec><Command>C:\\py.exe</Command><Arguments>a.py --phase ingest</Arguments></Exec>"))
    ck("⑯ XML→启用态：`<Enabled>false</Enabled>` ⇒ Disabled；缺席 ⇒ Enabled",
       _xml_enabled_state("<Enabled>false</Enabled>") == "Disabled"
       and _xml_enabled_state("<Triggers/>") == "Enabled")

    # ── ⑰~⑲（2026-10-26 加）：**夜间不阻塞**标签判据（老板当天原话：「我半夜怎么可能给你做出回复」）──
    #   现场：03:00 复盘卡在半夜用 ask_user_question 问老板，销路是"问了等于没问"。
    #   正本只能落 tags（`task_board_update` 改 prompt 返回 `task has already been executed`
    #   —— 卡片 prompt 在首次执行后即冻结）⇒ 必须有判据保证这些标签在。
    ck("⑰ 夜间卡带「半夜禁问 + 待拍板清单」标签 ⇒ 合格",
       night_tag_ok([("夜间不阻塞", "【半夜禁问】禁止 ask_user_question … 待拍板清单 …")]) is True)
    ck("⑱ **只有『禁问』没有『待拍板清单』** ⇒ 判红（光禁问会让人就地静默）",
       night_tag_ok([("x", "禁止 ask_user_question")]) is False)
    ck("⑲ 只剩旧的『红线必须真问』标签 ⇒ 判红（那正是半夜阻塞的旧口径）",
       night_tag_ok([("红线必须真问", "凡写需老板拍板必须真调 ask_user_question")]) is False)

    # ── ⑲b~⑲d（2026-10-30 加）：夜间任务搬到 **DSH schedule** 后的载体判据 ──
    #   新载体没有 tags（`schedule.json` 只有 prompt）⇒ 口径改由 prompt 正文承载；
    #   负例 = "搬过去却丢了夜间授权"（半夜又变成等人回话）。
    ck("⑲b DSH schedule 的 prompt 带「禁问 + 待拍板清单」⇒ 合格",
       night_prompt_ok("夜间授权：禁止 ask_user_question … 待拍板清单 …") is True)
    ck("⑲c prompt 只有「禁问」没有「待拍板清单」⇒ 判红（光禁问会就地静默）",
       night_prompt_ok("禁止 ask_user_question") is False)
    ck("⑲d prompt 为空/缺字段 ⇒ 判红（fail-closed，不许当通过）",
       night_prompt_ok("") is False and night_prompt_ok(None) is False)

    # ── ㉘~㉚（2026-11-02 加）：**任务书里不许还在教已废命令**（判据 ④e）──
    #   现场：11-01 02:10 的任务书 §⑤ 仍写「本卡必须**先补跑** --phase cryptonight」，
    #   而 10-31 老板令已废每小时加密取数 ⇒ 执行会话临场判断"不跑"、还写一节解释。
    ck("㉘ 任务书里还在教 `--phase cryptonight` ⇒ 必须报出（④e 的现场负例）",
       len(deprecated_cmds_in_prompt(
           "```\n%PYD% scripts\\v2\\日更机械.py --phase cryptonight\n```")) == 1)
    ck("㉙ `门禁.py --fast --only 复盘域` ⇒ 必须报出（历史旗标）",
       len(deprecated_cmds_in_prompt(
           "跑 `%PY% scripts\\v2\\质检\\门禁.py --fast --only 复盘域` 自查")) == 1)
    ck("㉚ 带否定/豁免词 ⇒ 不报（'不要加 --fast' / '只作手动补跑' 是**正当提醒**，别误伤）",
       deprecated_cmds_in_prompt("⚠️ **不要加 `--fast`** —— 那是历史旗标") == []
       and deprecated_cmds_in_prompt("`cryptonight` 只作手动补跑/兜底，不是必做") == [])
    ck("㉚b 现行口径不报（`--phase cryptobatch` / `--only 复盘域`）",
       deprecated_cmds_in_prompt(
           "%PYD% scripts\\v2\\日更机械.py --phase cryptobatch\n"
           "跑 `%PY% scripts\\v2\\质检\\门禁.py --only 复盘域`") == [])

    # ── ㉕~㉗（2026-10-30 加）：质检报告的**交付下限**（③/⑤ 不许静默退化成打卡）──
    #   负例来自 15 份实测：③ 段最薄 203 字、⑤ 段有 4 份根本没有。
    ck("㉕ 缺『主动筛查』段 ⇒ 判红（写\"无异常\"不算交付）",
       any("主动筛查" in x for x in judge_report_shape("# 报告\n" + "x" * 2000 + "\n⑤ 加密\n未验证\n")))
    ck("㉖ ③ 段只有一句话 ⇒ 判红（800 字下限）",
       any("过短" in x for x in judge_report_shape(
           "# 报告\n## 4. ③ 主动筛查\n无异常。\n## 5. ⑤ 加密\n剩余 7\n## 6. 未验证项\n- 一条\n"
           + "x" * 1600)))
    ck("㉗ 结构齐 ⇒ 合格（不因\"写得短\"误伤，只卡下限）",
       judge_report_shape(
           "# 报告\n## 4. ③ 主动筛查\n" + "发现" * 500
           + "\n## 5. ⑤ 加密\n剩余 7\n## 6. 未验证项\n- 一条\n" + "x" * 1600) == [])

    # ── ㉘（2026-11-03 加）：夜间正本的**逐份必含词**（④d-2 的负例）──
    #   现场：两轮夜间自动化互不读对方产物（IMP-20261102-16），且本轮 03:00 开工时 02:10 轮
    #   还在跑。两词被删 ⇒ 口径回到"各干各的"，判据必须能红。
    ck("㉘ 复盘正本缺「报告_每日质检」⇒ 判红（交接上轮没有载体）",
       night_doc_missing("并发写者", "A-data 系统复盘（03:00 开发轮）") == ["报告_每日质检"])
    ck("㉘-2 缺「并发写者」⇒ 判红",
       night_doc_missing("报告_每日质检", "A-data 系统复盘（03:00 开发轮）") == ["并发写者"])
    ck("㉘-3 两词齐 ⇒ 合格",
       night_doc_missing("报告_每日质检 并发写者", "A-data 系统复盘（03:00 开发轮）") == [])

    # ── ㉞（2026-11-29 加）：⑩ 的**同日槽位定序**（02:10 件不许被 10:00 件按 mtime 洗白/遮蔽）──
    #   现场=D-20261129：`20261128\验收报告.md`（04:13，五段齐）被 `验收报告_早晨.md`（10:03，
    #   把「未验证」写成「哪些没验证 / 怎么验证」）按 mtime 盖掉 ⇒ ⑩ 判错对象、报假红；
    #   反过来，若 02:10 件真坏了而早晨件写得漂亮，旧逻辑会**静默变绿**（更危险）。
    #   负例：把 prio 改回只认 mtime ⇒ ㉞-1/㉞-2 必红。
    _FIVE = ("# 验收报告 2026-11-28\n\n## 一、结论\n绿（0 红）\n\n## 二、判据数字\nopen 3→2\n\n"
             "## 三、派了什么\n无\n\n## 四、未验证\n无\n\n## 五、下一步\n无\n\n")
    _FIVE_OK = _FIVE + "填充" * 300
    _FIVE_DRIFT = _FIVE.replace("## 四、未验证", "## 四、哪些没验证 / 怎么验证") + "填充" * 300
    ck("㉞-0 夹具自检：合规件判齐、漂移件恰好缺「未验证」段",
       judge_report_shape(_FIVE_OK, "new") == []
       and judge_report_shape(_FIVE_DRIFT, "new") == ["缺「未验证」段"])
    import tempfile as _tf, pathlib as _pl, os as _os
    _keep = (globals().get("REPORT_DIR_NEW"), globals().get("REPORT_DIR"))
    with _tf.TemporaryDirectory() as _td:
        _tdp = _pl.Path(_td)
        _nd = _tdp / "工作区" / "数据运维" / "20261128"
        _nd.mkdir(parents=True)
        _p02, _p10 = _nd / "验收报告.md", _nd / "验收报告_早晨.md"
        globals()["REPORT_DIR_NEW"] = _tdp / "工作区" / "数据运维"
        globals()["REPORT_DIR"] = _tdp / "工作区" / "无此目录"

        def _put(p, txt, mt):
            p.write_text(txt, encoding="utf-8")
            _os.utime(p, (mt, mt))

        # 情形①：02:10 件合规、10:00 件漂移且 mtime 更晚 ⇒ 判的必须是 02:10 件（⇒ 齐）
        _put(_p02, _FIVE_OK, 1_000)
        _put(_p10, _FIVE_DRIFT, 9_000)
        _d1, _t1, _k1 = latest_report()
        ck("㉞-1 同日 10:00 件 mtime 更晚且形状坏 ⇒ ⑩ 仍判 02:10 件（旧逻辑必红：假红 D-20261129）",
           (_d1, _k1) == ("20261128", "new") and judge_report_shape(_t1, _k1) == [])
        ck("㉞-3 非判定槽位（早晨轮）的形状事实要被报出来（`report_round_sibling`，只报不判）",
           report_round_sibling("20261128")[0] == "验收报告_早晨.md"
           and report_round_sibling("20261128")[2] == ["缺「未验证」段"])
        # 情形②（反向控制）：02:10 件真坏、早晨件漂亮 ⇒ 不许被洗白
        _put(_p02, _FIVE_DRIFT, 1_000)
        _put(_p10, _FIVE_OK, 9_000)
        _d2, _t2, _k2 = latest_report()
        ck("㉞-2 02:10 件真缺段、早晨件合规且更晚 ⇒ ⑩ 照样判红（旧逻辑会静默变绿）",
           (_d2, _k2) == ("20261128", "new") and judge_report_shape(_t2, _k2) == ["缺「未验证」段"])
        _p10.unlink()
        ck("㉞-4 只有一轮的产物 ⇒ `report_round_sibling` 返回空（不虚构另一轮）",
           report_round_sibling("20261128") == ("", "", []))
    globals()["REPORT_DIR_NEW"], globals()["REPORT_DIR"] = _keep

    # 🔴 2026-11-26（自动化改 dev 直跑）：④d 的必含词换成 dev 口径（`开发模式` + 夜间自主授权 + 待拍板清单），
    #   ④d-2 的两个锚词（`runs.jsonl` = 插件运行账本；`报告_每日质检` = 报告落盘口径）不变。
    #   负例必须能红：删掉「开发模式」/「夜间自主授权」/`runs.jsonl` 任一 ⇒ 判据要报出来（换口径 + 变严）。
    ck("㉘-4 质检正本缺「夜间自主授权」「开发模式」⇒ 判红（被退回 staff 只读口径 / 预设错了还硬跑）",
       night_doc_words_missing("待拍板清单", "A-data 夜间运维（02:40 开发轮）") == ["夜间自主授权", "开发模式"])
    ck("㉘-5 质检正本缺 ⓪ 插件调度段（`runs.jsonl`）⇒ 判红（迁移后最该看的没人看）",
       night_doc_missing("报告_每日质检", "A-data 夜间运维（02:40 开发轮）") == ["runs.jsonl"])
    ck("㉘-6 质检正本三词齐 ⇒ 合格；复盘（**2026-11-26 起同改开发版**）同样要三词",
       night_doc_words_missing("待拍板清单 夜间自主授权 开发模式", "A-data 夜间运维（02:40 开发轮）") == []
       and night_doc_words_missing("待拍板清单", "A-data 系统复盘（03:00 开发轮）") == ["夜间自主授权", "开发模式"])
    # ㉘-7（2026-11-03 晚；2026-11-26 改 dev 词）：④f 早晨运维正本 —— 缺任一条任务名/载体词 ⇒ 判红。
    ck("㉘-7 早晨正本缺 `开发模式` / `crypto-batch` / `pools` ⇒ 判红（漏看任务 = 早晨这轮白开）",
       morning_doc_missing("runs.jsonl rawbackfill") == ["开发模式", "crypto-batch", "pools"])
    ck("㉘-8 早晨正本五词齐 ⇒ 合格（不因多写内容误伤）",
       morning_doc_missing(
           "开发模式 runs.jsonl rawbackfill crypto-batch pools 其余正文") == [])

    # ── ⑳~㉔（2026-10-28 加）：**phase 暂停开关**的判读（加密业务层重建 P-1 硬闸的可见性判据）──
    #   负例是"闸失效而无人看见"的两种形态：该停说成没停（③）、停着没人管（④）。
    _ok_row = {"phase": "cryptonight", "paused": True, "kind": "active",
               "until": "2026-11-30", "days_left": 30, "expiring_soon": False,
               "reason": "加密业务层重建：写链冻结", "approved_by": "老板 2026-10-28",
               # ⚠️ 夹具路径刻意**不写盘符**（跨盘一致性 D1 的路径字面量棘轮会数它）——
               #    这个字段只用于报错文本，不需要真路径。
               "path": r"_state\日更\暂停_cryptonight.json", "problems": []}
    _p, _b = judge_pauses([_ok_row])
    ck("⑳ 正常暂停（active）⇒ **不算失败**、但要被列出来（预期状态不是绿也不是红）",
       len(_p) == 1 and _b == [])
    _p, _b = judge_pauses([{**_ok_row, "paused": False, "kind": "absent"}])
    ck("㉑ 没有暂停文件 ⇒ 无暂停、不判红",
       _p == [] and _b == [])
    _p, _b = judge_pauses([{**_ok_row, "kind": "invalid",
                            "problems": ["`until` = '' 不可解析 ⇒ **无法自动到期**"]}])
    ck("㉒ `invalid`（until 缺失/坏 JSON，fail-closed 仍在停）⇒ **判红**"
       "（靠坏文件挡链路 = 停写状态无人能管）",
       len(_p) == 1 and len(_b) == 1 and "非法" in _b[0])
    _p, _b = judge_pauses([{**_ok_row, "paused": False, "kind": "expired"}])
    ck("㉓ `expired`（已自动解冻但文件还在）⇒ **判红**（重建没做完就该延长 until、做完了就该删）",
       _p == [] and len(_b) == 1 and "到期" in _b[0])
    _p, _b = judge_pauses([{**_ok_row, "paused": True, "kind": "active", "expiring_soon": True}])
    ck("㉔ 3 天内到期（expiring_soon）⇒ 仍算正常暂停（告警靠人读视图与编排器每轮打印）",
       len(_p) == 1 and _b == [] and _p[0]["expiring_soon"] is True)
    # ── ⑩c（2026-11-08 加）：幕僚轮产物**逐日**存在性 ────────────────────────────────
    #   负例的化身就是本轮实测的那个假绿现场：⑩ 只看"日期最大的那一份" ⇒
    #     ① `工作区\系统复盘\20261107\` **整目录不存在**（03:00 那轮没交付）
    #     ② `工作区\数据运维\20261107\` 只有 10:15 的 `验收报告_早晨.md`（02:10 那轮没交付）
    #   两处真缺在 `--json` 里是 `ok=true failures=0`。下列 16 例逐形态钉死（路径口径/缺/被早晨轮
    #   洗白/缺段/过短/不成节/未到出片时点/判断篇缺/判断篇那轮没跑/起判日/旧 8 位命名/段名同义写法）。
    import tempfile as _tf_sc
    from datetime import datetime as _dt_sc
    _SC_OK = ("# 验收报告\n\n## 结论\n绿（0 个红）\n## 判据数字\nopen: 3 → 2（−1）\n"
              "## 派了什么\n派 dev 1 单（回传判据：`--self-test` 全绿）\n"
              "## 未验证\n没核 X；怎么验：跑 Y\n## 下一步\n等老板拍板 Z\n" + "正文填充。" * 120)

    # 🔴 2026-11-13 修「死判据 / 空壳判据」：`judge_staff_rounds` 拼判断篇路径曾误用 `%Y%m%d`
    #   （生产写方 `scripts\v2\复盘.py` 写的是 `报告\复盘\<YYYY-MM-DD>\复盘.md`，**带横线**）
    #   ⇒ 生产恒不匹配 ⇒ 该行**永久 skip**；而**夹具当时手写了同一个错格式**（`报告/复盘/20261109`）
    #   ⇒ 自检全绿、生产空转。防复发必须两条一起上（缺一条都会复发）：
    #     ① 夹具**不再手写任何日期字面量** —— 三件产物的落盘路径一律由**被测函数自己**在空目录上
    #        探针算出来（`_sc_paths`）；判据换路径 ⇒ 夹具跟着换，不可能再"各写一份"；
    #     ② 另留一条**不依赖被测函数**的独立 oracle（⑩c-0 / ⑩c-11）：函数算出的判断篇路径必须
    #        等于生产命名，真仓 `报告\复盘\` 最新目录名（= `复盘.py` 实际产物）必须带横线，
    #        且旧 8 位命名必须**不再被认**（⑩c-11 = 本单病灶形态）。

    def _sc_paths(d) -> dict:
        """探针：让 `judge_staff_rounds` 在（空）目录上吐出三件产物的相对路径（键 = 槽位）。"""
        _f0, _p0, _i0 = judge_staff_rounds(d, _NOW, days=1)
        out: dict = {}
        for _r in (_i0.get("rows") or []):
            _lb = _r.get("round") or ""
            _k = ("运维" if _lb.startswith("02:10") else
                  "复盘" if _lb.startswith("03:00") else
                  "判断篇" if _lb.startswith("判断篇") else _lb)
            out[_k] = _r.get("path")
        return out

    def _sc_write(d, rel: str, text: str):
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def _sc_fixture(sub: str, judge: bool = True, evidence: bool = True):
        """空目录 + 按**被测函数算出的路径**铺证据包/判断篇（不写任何日期字面量）。"""
        d = pathlib.Path(_tf_sc.mkdtemp(prefix="adata_staff_%s_" % sub))
        _P = _sc_paths(d)
        if judge:
            _sc_write(d, _P["判断篇"], "# 判断篇\n## 会话阅读\n- `deadbeef`\n")
        if evidence:
            _sc_write(d, str(pathlib.Path(_P["判断篇"]).parent / "证据.json"), "{}")
        return d

    def _sc_put(d, slot: str, text: str, name: str = ""):
        """按被测函数算出的路径写 02:10 / 03:00 报告（slot ∈ {运维, 复盘}；`name` 可换同目录文件名）。"""
        p = pathlib.Path(_sc_paths(d)[slot])
        return _sc_write(d, str(p.parent / name if name else p), text)

    _NOW = _dt_sc(2026, 11, 10, 6, 0)          # 判 D=20261110（判断篇 = 2026-11-09）

    # ⓪ 独立 oracle（不依赖被测函数）：判断篇路径必须是**生产命名（带横线）**。
    _d0 = pathlib.Path(_tf_sc.mkdtemp(prefix="adata_staff_path_"))
    _P0 = _sc_paths(_d0)
    _P_JUDGE = pathlib.Path("报告", "复盘", "2026-11-09", "复盘.md")
    _real_rp = ROOT / "报告" / "复盘"
    _real_names = ([p.name for p in _real_rp.iterdir() if p.is_dir() and re.match(r"\d", p.name)]
                   if _real_rp.is_dir() else [])
    _real_names.sort()
    _real_latest = _real_names[-1] if _real_names else ""
    _real_ok = (not _real_names) or bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", _real_latest))
    ck("⑩c-0 判断篇路径 = 生产命名 `报告\\复盘\\2026-11-09\\复盘.md`（带横线，与 `复盘.py` 一致）；"
       "实测 = `%s`；真仓最新复盘目录 = `%s` %s"
       % (_P0.get("判断篇"), _real_latest or "（无 ⇒ 该半条不判）",
          "带横线 ✓" if _real_ok else "**不是带横线 ⇒ 与写方漂移**"),
       pathlib.Path(_P0.get("判断篇") or "") == _P_JUDGE and _real_ok)

    # ① 三件齐全 ⇒ 不红；且判断篇必须**判过**（`state=ok`；`skip` 不算过 —— 这正是本单的死判据形态）
    d1 = _sc_fixture("ok")
    _sc_put(d1, "运维", _SC_OK)
    _sc_put(d1, "复盘", _SC_OK)
    _f, _pd, _i = judge_staff_rounds(d1, _NOW, days=1)
    _j1 = [r for r in (_i.get("rows") or []) if (r.get("round") or "").startswith("判断篇")]
    ck("⑩c-1 三件产物齐全 + 五段 + ≥600 字 + ≥5 节 ⇒ **不红**；判断篇判 `ok`（**不得 skip**），"
       "且夹具落盘的路径 = 判据读的路径（`%s`）"
       % (_j1[0].get("path") if _j1 else "**无该行**"),
       not _f and len(_j1) == 1 and _j1[0].get("state") == "ok"
       and _j1[0].get("exist") is True and (d1 / (_j1[0].get("path") or "")).is_file())

    # ② 缺 `工作区\系统复盘\<D>\验收报告.md` ⇒ 红且点名路径
    #   🆕 2026-11-22（DEF ⑩c 时序误判）：该槽位**宽限 1 天**（写方可能晚一天，见 `STAFF_ROUND_GRACE_DAYS`）
    #   ⇒ ①同一轮内缺件 = `pending` 不红（⑩c-20）②过了宽限仍缺 = 照旧红（⑩c-2，真漏交付不许被宽限洗绿）。
    d2 = _sc_fixture("nosys")
    _sc_put(d2, "运维", _SC_OK)
    _f_g, _p_g, _i_g = judge_staff_rounds(d2, _NOW, days=1)                  # D 当天 06:00 = 宽限期内
    _f, _p2, _i2 = judge_staff_rounds(d2, _dt_sc(2026, 11, 11, 6, 0), days=2)  # 次日 06:00 = 已过宽限
    _r_g = [r for r in (_i_g.get("rows") or []) if (r.get("round") or "").startswith("03:00")]
    ck("⑩c-20 缺「系统复盘轮」产物但**在 1 天宽限期内**（D 当天 06:00）⇒ `state=pending`、"
       "**不进 fails**（时序未到 ≠ 真漏交付；复刻 2026-11-22 01:30 现场：11-21 那份 03:16 才落盘）"
       "｜state=%s grace=%s pending=%d fails=%d"
       % (_r_g[0].get("state") if _r_g else "—",
          _r_g[0].get("grace_days") if _r_g else "—", len(_p_g), len(_f_g)),
       not _f_g and len(_r_g) == 1 and _r_g[0].get("state") == "pending"
       and _r_g[0].get("grace_days") == 1 and "系统复盘" in " ".join(_p_g))
    ck("⑩c-2 缺「系统复盘轮」产物、**已过 1 天宽限**（次日 05:00 后）⇒ **仍判红**且路径可见"
       "（复刻 2026-11-07 现场①；宽限只推迟判决时点，不放宽「缺了要红」）",
       any("工作区\\系统复盘\\20261110\\验收报告.md" in x for x in _f))

    # ③ **早晨轮洗白**（本轮修掉的核心假绿）：同日只有 `验收报告_早晨.md` ⇒ 02:10 轮仍判红
    d3 = _sc_fixture("morning")
    _sc_put(d3, "运维", _SC_OK, name="验收报告_早晨.md")
    _sc_put(d3, "复盘", _SC_OK)
    _f, _, _ = judge_staff_rounds(d3, _NOW, days=1)
    ck("⑩c-3 只有 `验收报告_早晨.md`（10:00 轮）⇒ 02:10 轮仍判红，且列出该目录实际文件"
       "（复刻 2026-11-07 现场② —— ⑩ 会被早晨轮洗白）",
       len(_f) == 1 and "02:10" in _f[0] and "验收报告_早晨.md" in _f[0])

    # ④ 缺「未验证」段 ⇒ 红并点名缺哪段
    d4 = _sc_fixture("sec")
    _sc_put(d4, "运维", _SC_OK.replace("## 未验证", "## 其他"))
    _sc_put(d4, "复盘", _SC_OK)
    _f, _, _ = judge_staff_rounds(d4, _NOW, days=1)
    ck("⑩c-4 缺「未验证」段 ⇒ 判红并点名缺哪段", len(_f) == 1 and "未验证" in _f[0])

    # ⑤ 字数边界：599 字红 / 600 字绿（不是"差不多"）
    d5 = _sc_fixture("len")
    _short = _SC_OK[:599]
    _sc_put(d5, "运维", _short)
    _sc_put(d5, "复盘", _SC_OK)
    _f5a, _, _ = judge_staff_rounds(d5, _NOW, days=1)
    _sc_put(d5, "运维", _SC_OK[:600])
    _f5b, _, _ = judge_staff_rounds(d5, _NOW, days=1)
    ck("⑩c-5 599 字 ⇒ 红 / 600 字 ⇒ 绿（边界对拍，同上限 600）",
       bool(_f5a) and not _f5b)

    # ⑥ `## ` 节不足 5 ⇒ 红（五段挤在一段里不算写清）
    d6 = _sc_fixture("h2")
    _sc_put(d6, "运维", _SC_OK.replace("## 未验证", "未验证（未分节）"))
    _sc_put(d6, "复盘", _SC_OK)
    _f, _, _ = judge_staff_rounds(d6, _NOW, days=1)
    ck("⑩c-6 `## ` 节只有 4 个 ⇒ 判红（五段挤在一段里 = 没分节写）",
       len(_f) == 1 and "## " in _f[0])

    # ⑦ 未到出片时点（D 04:59）⇒ pending，**不判红**（防把正在跑的那一轮判红）
    d7 = _sc_fixture("due")
    _f7, _p7, _ = judge_staff_rounds(d7, _dt_sc(2026, 11, 10, 4, 59), days=1)
    ck("⑩c-7 D=今天但未到 05:00 ⇒ **pending 不判红**（可见）：%s" % (len(_p7),),
       not _f7 and len(_p7) == 2)

    # ⑧ 判断篇缺 但 03:00 那轮的**证据包在** ⇒ 判红（那轮跑过了，判断篇必须产出）
    d8 = _sc_fixture("judge_missing")
    _sc_put(d8, "运维", _SC_OK)
    _sc_put(d8, "复盘", _SC_OK)
    _p8 = _sc_paths(d8)["判断篇"]
    (d8 / _p8).unlink()
    _f, _, _ = judge_staff_rounds(d8, _NOW, days=1)
    ck("⑩c-8 判断篇缺、但证据包在 ⇒ 判红并**点名路径**（`%s`；03:00 那轮跑过，判断篇必须产出）"
       % _p8,
       len(_f) == 1 and _p8 in _f[0] and "2026-11-09" in _f[0])

    # ⑨ 判断篇缺 **且** 证据包也没有 ⇒ 不判红（那轮没跑，交给「复盘域」新鲜度判，不重复）
    #    同时钉住：**正确 skip 的路径也必须是带横线的生产命名** —— 本单要区分的正是
    #    「路径错导致的 skip」与「那轮真没跑导致的 skip」，后者路径必须是对的。
    d9 = _sc_fixture("judge_noev", judge=False, evidence=False)
    _sc_put(d9, "运维", _SC_OK)
    _sc_put(d9, "复盘", _SC_OK)
    _f, _, _i9 = judge_staff_rounds(d9, _NOW, days=1)
    _sk9 = [r for r in (_i9.get("rows") or []) if r.get("state") == "skip"]
    ck("⑩c-9 判断篇缺且无证据包 ⇒ **不判红**（那轮没跑，归「复盘域」新鲜度；不重复造尺子）；"
       "且 skip 行路径已是生产命名（`%s`）"
       % (_sk9[0].get("path") if _sk9 else "**无 skip 行**"),
       not _f and len(_sk9) == 1 and "2026-11-09" in (_sk9[0].get("path") or ""))

    # ⑩ 起判日之前的日子不判（历史缺口不可追溯补写）
    #    证伪成对：**同一次调用把起判日提前 ⇒ skipped 必须消失**（证明 skip 真来自 start_day，
    #    而不是"碰巧没扫到那些天"—— 单边断言做不到这一点）。
    d10 = _sc_fixture("startday")
    _f10, _p10, _i10 = judge_staff_rounds(d10, _dt_sc(2026, 11, 10, 6, 0), days=6)
    _skipped = {r.get("date") for r in (_i10.get("rows") or []) if r.get("skipped")}
    _fails_txt = " ".join(_f10)
    _f10b, _p10b, _i10b = judge_staff_rounds(d10, _dt_sc(2026, 11, 10, 6, 0), days=6,
                                             start_day="20261101")
    _skipped_b = [r for r in (_i10b.get("rows") or []) if r.get("skipped")]
    ck("⑩c-10 早于起判日（%s）的日子标 skipped 且**不出现在 fails 里**（实 skipped：%s；"
       "把起判日提前 ⇒ skipped 归零且这些日子开始判红）"
       % (STAFF_START_DAY, ",".join(sorted(_skipped))),
       bool(_skipped) and not any(d in _fails_txt for d in _skipped)
       and not _skipped_b and bool(_f10b))

    # ⑪ **本单病灶形态防回退**：旧 8 位命名（`报告\复盘\20261109\`）不再被认。
    #    铺法 = 2026-11-13 之前的错误口径全套（`复盘.md` + `证据.json` 都放 8 位目录里）⇒
    #    判据**不得**把它读成"那轮跑过"：判断篇必须落 `skip`（不是 `ok`），且不因此判红。
    #    若哪天有人把格式改回 8 位，⑩c-0 先红、⑩c-1 也会红（夹具按函数路径铺，函数一错就找不到文件）。
    d11 = _sc_fixture("legacy8", judge=False, evidence=False)
    _sc_put(d11, "运维", _SC_OK)
    _sc_put(d11, "复盘", _SC_OK)
    _legacy = d11 / "报告" / "复盘" / "20261109"
    _legacy.mkdir(parents=True, exist_ok=True)
    (_legacy / "复盘.md").write_text("# 判断篇\n## 会话阅读\n", encoding="utf-8")
    (_legacy / "证据.json").write_text("{}", encoding="utf-8")
    _f11, _, _i11 = judge_staff_rounds(d11, _NOW, days=1)
    _j11 = [r for r in (_i11.get("rows") or []) if (r.get("round") or "").startswith("判断篇")]
    ck("⑩c-11 **旧 8 位命名 `报告\\复盘\\20261109\\` 不再被认**（本单病灶形态防回退）："
       "判断篇落 `skip` 而非 `ok`，且不因此判红",
       not _f11 and len(_j11) == 1 and _j11[0].get("state") == "skip")

    # ⑩c 续：段名**同义写法**（2026-11-16 加；现场 = `工作区\数据运维\20261115\验收报告.md` 写
    #    `## 二、判据与数字（全部本轮实测）`，被原字节级匹配判成「缺「判据数字」段」）。
    #    证伪必须成对：① 同义写法 ⇒ 绿（且文本里**没有**字面「判据数字」，证明命中的是别名）；
    #                  ② 把那一节整段删掉 ⇒ 红（别名不是免检牌）。只做①=放水。
    _alias_sec = "## 二、判据与数字（全部本轮实测）\nopen: 3 → 2（−1）\n"
    _SC_ALIAS = _SC_OK.replace("## 判据数字\nopen: 3 → 2（−1）\n", _alias_sec)
    ck("⑩c-12 节标题写「判据与数字」（同义写法）⇒ **不判红**；该文本**不含**字面「判据数字」"
       "（证明命中别名，不是别处巧合）",
       "判据数字" not in _SC_ALIAS and len(_SC_ALIAS) >= 600
       and report_section_missing(_SC_ALIAS) == [])
    ck("⑩c-13 同义写法那一节**整段删掉** ⇒ 判红并点名「判据数字」（负例：别名不是免检牌）",
       "判据数字" in " ".join(report_section_missing(_SC_ALIAS.replace(_alias_sec, ""))))
    ck("⑩c-14 正本写法 `## 判据数字` 整段删掉 ⇒ 仍判红（原有强度没被别名改动）",
       "判据数字" in " ".join(
           report_section_missing(_SC_OK.replace("## 判据数字\nopen: 3 → 2（−1）\n", ""))))
    d15 = _sc_fixture("alias")
    _sc_put(d15, "运维", _SC_ALIAS)
    _sc_put(d15, "复盘", _SC_OK)
    _f15, _, _ = judge_staff_rounds(d15, _NOW, days=1)
    ck("⑩c-15 端到端：`验收报告.md` 用「判据与数字」⇒ ⑩c 不红（11-15 夜现场复刻，全链）",
       not _f15)

    # ⑩c 续：**补交旁证**（2026-11-19 Lead 批，只报不判）────────────────────────────
    #   靶子 = 实测现场 `工作区\数据运维\20261118\验收报告.md`：11-19 11:31 才补交，
    #   形状全过 ⇒ 只靠形状判据**看不出是不是当晚交的**。证伪必须成对 + 一条反向控制：
    #     ① 当晚交（mtime ≤ D 05:00）⇒ 不带 late（否则人人被误标"补交"）；
    #     ② 事后补交（mtime > D 05:00）⇒ late=True 且 **state 仍 ok、不判红**（诚实补交不该判红）；
    #     ③ 反向控制：补交件形状不达标 ⇒ 照旧判红（late 标记**没有**替代形状判据）。
    #   ⚠️ 判据只拿 mtime 与 `due`（D 05:00）比，不跟"当前时刻"比 ⇒ 夹具可以把 mtime 设成
    #      跨日（11-11 11:31）复刻真实现场，不必真的等到第二天。
    _d16 = _sc_fixture("ontime")
    _p16 = _sc_put(_d16, "运维", _SC_OK)
    _sc_put(_d16, "复盘", _SC_OK)
    _t16 = _dt_sc(2026, 11, 10, 3, 20).timestamp()
    os.utime(_p16, (_t16, _t16))
    _f16, _, _i16 = judge_staff_rounds(_d16, _NOW, days=1)
    _r16 = [r for r in (_i16.get("rows") or []) if (r.get("round") or "").startswith("02:10")]
    ck("⑩c-16 当晚交付（mtime = D 03:20 ≤ 05:00）⇒ **不带 late**（不得把正常轮次误标「补交」）",
       not _f16 and bool(_r16) and _r16[0].get("late") is False
       and (_r16[0].get("mtime") or "").startswith("2026-11-10"))

    _d17 = _sc_fixture("backfill")
    _p17 = _sc_put(_d17, "运维", _SC_OK)
    _sc_put(_d17, "复盘", _SC_OK)
    _t17 = _dt_sc(2026, 11, 11, 11, 31).timestamp()
    os.utime(_p17, (_t17, _t17))
    _f17, _, _i17 = judge_staff_rounds(_d17, _NOW, days=1)
    _r17 = [r for r in (_i17.get("rows") or []) if (r.get("round") or "").startswith("02:10")]
    ck("⑩c-17 事后补交（mtime = 次日 11:31 > 05:00）⇒ `late=True` + mtime 可见，但 **state 仍 ok、"
       "fails 为空**（只报不判：把诚实补交判红 = 逼人不交）",
       not _f17 and bool(_r17) and _r17[0].get("late") is True
       and _r17[0].get("state") == "ok" and (_r17[0].get("mtime") or "").startswith("2026-11-11")
       and int(_i17.get("n_late") or 0) >= 1)

    _sc_put(_d17, "运维", _SC_OK.replace("## 未验证", "## 其他"))     # ③ 反向控制：补交件形状坏
    _p17b = _sc_paths(_d17)["运维"]
    os.utime(_p17b, (_t17, _t17))
    _f17b, _, _ = judge_staff_rounds(_d17, _NOW, days=1)
    ck("⑩c-18 补交件**形状仍要过**（缺「未验证」段 ⇒ 照旧判红）：late 标记没有替代形状判据",
       len(_f17b) == 1 and "未验证" in _f17b[0])

    # ⑩c-19：**当日晚到 ≠ 补交**（措辞区分，判决不变）。靶子 = 实测 02:10 轮日常落盘 05:34~05:52，
    #   一律标「补交」是假信号 ⇒ 跨日才叫补交，当日只标"晚于 05:00 落盘"。
    _d19 = _sc_fixture("sameday_late")
    _p19 = _sc_put(_d19, "运维", _SC_OK)
    _sc_put(_d19, "复盘", _SC_OK)
    _t19 = _dt_sc(2026, 11, 10, 5, 52).timestamp()          # D 当天 05:52（晚于 05:00，但仍当天）
    os.utime(_p19, (_t19, _t19))
    _f19, _, _i19 = judge_staff_rounds(_d19, _NOW, days=1)
    _r19 = [r for r in (_i19.get("rows") or []) if (r.get("round") or "").startswith("02:10")]
    ck("⑩c-19 当日 05:52 落盘 ⇒ `late=True` 但 `late_kind='same_day_late'`（不标「补交」）；"
       "跨日那件（⑩c-17）才是 `backfill` —— 措辞区分，判决都不变",
       not _f19 and bool(_r19) and _r19[0].get("late") is True
       and _r19[0].get("late_kind") == "same_day_late"
       and bool(_r17) and _r17[0].get("late_kind") == "backfill")

    # ── ⑫ **槽位新鲜度**（2026-11-08 加，DEF-20261108-06 建议动作 5b）────────────────────
    #    这组负例的存在理由：判据本身**极易误报**（原型第一版 10/12 任务误报），
    #    而"长期误报训练人忽略告警"是本仓明令禁止的。每条都对应一次实测踩坑。
    from datetime import date as _d11, datetime as _dt11                   # noqa: PLC0415
    _MON, _SAT, _SUN = _d11(2026, 11, 2), _d11(2026, 11, 7), _d11(2026, 11, 8)
    _ing = {"daily-ingest": {"id": "daily-ingest", "enabled": True,
                             "schedule": {"kind": "cron", "expr": "0 17 * * 1-5"},
                             "command": {"args": ["日更机械.py", "--phase", "ingest"]}}}
    ck("⑫a `0 17 * * 1-5` 在 2026-11-07（周六）**到期槽位 = 0** —— 周末不得误报",
       cron_due_slots("0 17 * * 1-5", _SAT, _SAT) == [])
    ck("⑫b 同一 cron 在 2026-11-02（周一）~11-06（周五）= 5 个槽位，都在 17:00",
       [d.strftime("%Y-%m-%d %H:%M") for d in cron_due_slots("0 17 * * 1-5", _MON, _d11(2026, 11, 6))]
       == [f"2026-11-{d:02d} 17:00" for d in (2, 3, 4, 5, 6)])
    ck("⑫c 口径区分：`0 17 * * *`（每天）在周六 = 1 ⇒ ⑫a 的 0 是**星期语义**换来的，不是实现漏了",
       len(cron_due_slots("0 17 * * *", _SAT, _SAT)) == 1)
    ck("⑫d 负例化身：把 `1-5` 当\"每天\" ⇒ 周六变 1（⑫a 立刻红）",
       len(cron_field("1-5", 0, 6, dow=True)) == 5
       and len(cron_field("*", 0, 6, dow=True)) == 7)
    ck("⑫e Vixie dom/dow **OR** 语义：`0 0 1 * 1` 在 2026-11-01（周日且 1 号）= 1 次",
       len(cron_due_slots("0 0 1 * 1", _d11(2026, 11, 1), _d11(2026, 11, 1))) == 1)
    ck("⑫f dow 的 7 归一到 0（周日）：`0 0 * * 7` 与 `0 0 * * 0` 等价",
       cron_due_slots("0 0 * * 7", _SUN, _SUN) == cron_due_slots("0 0 * * 0", _SUN, _SUN) != [])
    # ⑫g **未来槽位不算缺**：13:00 判今天 22:40 的槽 ⇒ 到期 0（否则每天先红一次再自愈）
    ck("⑫g **未来槽位不算缺**：13:00 判当天 22:40 的槽 ⇒ 到期 0 次；23:00 判 ⇒ 1 次",
       cron_due_slots("40 22 * * *", _SUN, _SUN, now=_dt11(2026, 11, 8, 13, 0)) == []
       and len(cron_due_slots("40 22 * * *", _SUN, _SUN, now=_dt11(2026, 11, 8, 23, 0))) == 1)
    # ⑫h **任务 id ≠ phase**：拿 id 当 phase 会 100% 误报
    ck("⑫h 任务 id ≠ phase：`daily-ingest` 的机械台账 phase 是 `ingest`；`backup-*` 无 phase",
       task_phase(_ing["daily-ingest"]) == "ingest"
       and task_phase({"command": {"args": ["md_tools.exe", "backup", "auto"]}}) is None)
    # ⑫i **载体必须是 runs.jsonl**：闸跳过只有 run 记录、没有机械台账 ⇒ 不许判红
    _fi = {"daily-ingest": [_dt11(2026, 11, 3, 17, 0, 5), _dt11(2026, 11, 4, 17, 0, 3),
                            _dt11(2026, 11, 5, 17, 0, 2), _dt11(2026, 11, 6, 17, 0, 1)]}
    _nodir = pathlib.Path("__no_such_mech_dir__")          # 旁证列必须能取 0（不读真实台账）
    _f11, _i11 = judge_slot_freshness(_ing, _fi, _MON, _SAT, _dt11(2026, 11, 7, 12, 0),
                                      mech_dir=_nodir)
    ck("⑫i **载体必须是调度器流水**：4 条 run 记录 + 0 份机械台账 ⇒ **不判红**"
       "（`pools` 闸跳过就是这形态）；且 11-07 周六不计、11-02 在 since 前不计 ⇒ 到期 4",
       _f11 == [] and _i11["rows"][0]["due"] == 4 and _i11["rows"][0]["ledgers"] == 0)
    # ⑫j **真缺槽位必红**（⑫i 的证伪成对：把 11-05 的 run 去掉 ⇒ 必须红）
    _fi2 = {"daily-ingest": [t for t in _fi["daily-ingest"] if t.day != 5]}
    _f12, _i12 = judge_slot_freshness(_ing, _fi2, _MON, _SAT, _dt11(2026, 11, 7, 12, 0),
                                      mech_dir=_nodir)
    ck("⑫j **真缺槽位必红**（证伪成对：去掉 11-05 的 run ⇒ 报「到期槽位未触发」，且只报那一个）",
       bool(_f12) and "2026-11-05 17:00" in " ".join(_f12)
       and sum(len(r["missing"]) for r in _i12["rows"]) == 1)
    # ⑫k **enabled 但零流水 ⇒ 从未运行**（防止"逐任务下界"把"从来没跑过"掩盖掉）
    _f13, _i13 = judge_slot_freshness(_ing, {}, _MON, _SAT, _dt11(2026, 11, 7, 12, 0))
    ck("⑫k `enabled` 但 `runs.jsonl` 零记录 ⇒ 判红「从未运行」（不被下界规则掩盖）",
       bool(_f13) and any("从未运行" in f for f in _f13) and _i13["rows"][0]["never"])
    # ⑫l 禁用的任务不判（`enabled=false` ⇒ 不进判据，避免"故意关掉的"被算成缺槽）
    _off = {"x": {"id": "x", "enabled": False,
                  "schedule": {"kind": "cron", "expr": "0 17 * * 1-5"}, "command": {"args": []}}}
    _f14, _i14 = judge_slot_freshness(_off, {}, _MON, _SAT, _dt11(2026, 11, 7, 12, 0))
    ck("⑫l `enabled=false` 的任务**不进判据**（故意关掉的不算缺槽）",
       _f14 == [] and _i14["rows"] == [])
    # ⑫m cron 写坏 ⇒ fail-closed 判红（解析不了不许算过）
    _badc = {"y": {"id": "y", "enabled": True,
                   "schedule": {"kind": "cron", "expr": "not-a-cron"}, "command": {"args": []}}}
    _f15, _ = judge_slot_freshness(_badc, {"y": [_dt11(2026, 11, 3, 17, 0)]},
                                   _MON, _SAT, _dt11(2026, 11, 7, 12, 0))
    ck("⑫m cron 写坏 ⇒ **fail-closed 判红**（解析不了就等于没判据）", bool(_f15))
    # ⑫n/⑫o **in-flight 宽限**（2026-11-08 首日实跑踩到自指误报：`derive-1830` 18:30 起跑、
    #    第一步就是跑本体检，而 `runs.jsonl` 只在结束时写 ⇒ 它必然看到"自己这一槽到期未落账"）。
    #    负例化身 = 去掉宽限（⑫n 立刻红 = 每轮 derive 自红）。
    _ing2 = {"daily-ingest": {"id": "daily-ingest", "enabled": True,
                              "schedule": {"kind": "cron", "expr": "30 18 * * *"},
                              "command": {"args": ["日更机械.py", "--phase", "derive"]}}}
    _fir = {"daily-ingest": [_dt11(2026, 11, 7, 18, 30, 1)]}   # 前一天跑过，今天这一槽还没落账
    _f16, _i16 = judge_slot_freshness(_ing2, _fir, _MON, _SUN,
                                      _dt11(2026, 11, 8, 18, 40), mech_dir=_nodir)
    ck("⑫n **槽位到期 10 分钟、无触发记录 ⇒ 不判红**（in-flight 宽限内：任务很可能正在跑 —— "
       "`derive-1830` 自查自己那一槽就是这个形态）",
       _f16 == [] and _i16["rows"][0]["in_flight"] == ["2026-11-08 18:30"]
       and _i16["rows"][0]["missing"] == [])
    _f17, _i17 = judge_slot_freshness(_ing2, _fir, _MON, _SUN,
                                      _dt11(2026, 11, 8, 22, 0), mech_dir=_nodir)
    ck("⑫o **同一槽位到期 3.5 小时后仍无触发记录 ⇒ 必须判红**（真缺不许被宽限吞掉）",
       bool(_f17) and "2026-11-08 18:30" in " ".join(_f17)
       and _i17["rows"][0]["in_flight"] == [])

    # ── ⑫p~⑫v **触发后中断 vs 未触发**（2026-11-11 加，DEF-20261111-07）──────────────
    #    真实事故：2026-11-10 22:40 `research` 被 DSH 自动升级（0.2.1-rc.3→0.2.2-rc.1）
    #    杀掉进程树（22:42:25）。旧判据只认识 `runs.jsonl` 终态 ⇒ 只会说"未触发"，
    #    把"起跑后被外部杀死"误归因成"调度链断了"。本组锁住：
    #      ① 两类**都判红**；② 归因可区分；③ 补跑成功（catchUpFor 关联）才转绿；
    #      ④ in-flight 宽限仍覆盖"刚起跑/正在跑"（防 2026-11-08 的自指误报复发）。
    _rsch = {"research": {"id": "research", "enabled": True,
                          "schedule": {"kind": "cron", "expr": "40 22 * * *"},
                          "command": {"args": ["日更机械.py", "--phase", "research"]}}}
    _slot = _dt11(2026, 11, 10, 22, 40)
    _old = _dt11(2026, 11, 9, 22, 40)
    _after = _dt11(2026, 11, 11, 2, 30)                 # 槽位后 3h50m > in-flight 宽限 180 分
    _fir_old = {"research": [_old]}
    _runs_old = {"research": [{"startedAt": _old, "endedAt": _old, "status": "success",
                               "runId": "old-ok"}]}
    _st_claimed = {"research": {"lastScheduledAt": _slot,
                                "lastRun": {"status": "success", "at": _old}}}
    _f20, _i20 = judge_slot_freshness(_rsch, _fir_old, _d11(2026, 11, 4), _d11(2026, 11, 10),
                                      _after, mech_dir=_nodir, sched_state=_st_claimed,
                                      runs=_runs_old)
    ck("⑫p 槽位已被调度器认领但无终态（老引擎/启动账本缺失）⇒ 判红「**触发后中断**」，"
       "不再误报「未触发」",
       bool(_f20) and any("触发后中断" in f for f in _f20)
       and not any("未触发" in f for f in _f20)
       and _i20["rows"][0]["interrupted"] == ["2026-11-10 22:40"]
       and any("lastScheduledAt" in f for f in _f20))
    _st_notclaimed = {"research": {"lastScheduledAt": _old,
                                   "lastRun": {"status": "success", "at": _old}}}
    _f21, _i21 = judge_slot_freshness(_rsch, _fir_old, _d11(2026, 11, 4), _d11(2026, 11, 10),
                                      _after, mech_dir=_nodir, sched_state=_st_notclaimed,
                                      runs=_runs_old)
    ck("⑫q 同一槽位**没有认领证据** ⇒ 仍判「到期槽位未触发」（证伪成对：⑫p 的红不是笼统红）",
       bool(_f21) and any("未触发" in f for f in _f21)
       and not any("触发后中断" in f for f in _f21)
       and _i21["rows"][0]["interrupted"] == [])
    _starts_open = {"research": [{"kind": "start", "runId": "killed-1", "task": "research",
                                 "startedAt": _slot, "engineId": "old-engine",
                                 "catchUpFor": None}]}
    _f22, _i22 = judge_slot_freshness(_rsch, _fir_old, _d11(2026, 11, 4), _d11(2026, 11, 10),
                                      _after, mech_dir=_nodir, starts=_starts_open,
                                      runs=_runs_old)
    ck("⑫r **有 start 无 finish**（启动态账本有记录、终态缺失）⇒ 判红「触发后中断」，"
       "且证据点名 runId",
       bool(_f22) and any("触发后中断" in f for f in _f22)
       and any("killed-1" in f for f in _f22)
       and _i22["rows"][0]["interrupted"] == ["2026-11-10 22:40"])
    _runs_recovered = {"research": _runs_old["research"] + [
        {"startedAt": _slot, "endedAt": _after, "status": "interrupted", "runId": "killed-1",
         "interrupted": {"reason": "start_without_finish"}},
        {"startedAt": _dt11(2026, 11, 11, 0, 30), "endedAt": _dt11(2026, 11, 11, 1, 0),
         "status": "success", "runId": "catchup-1", "trigger": "catchup", "catchUpFor": _slot},
    ]}
    _f23, _i23 = judge_slot_freshness(_rsch, _fir_old, _d11(2026, 11, 4), _d11(2026, 11, 10),
                                      _after, mech_dir=_nodir, runs=_runs_recovered)
    ck("⑫s 中断后**补跑成功**且 `catchUpFor` 指回原槽位 ⇒ 不判红（数据已补上），"
       "但必须留下 recovered 证据",
       _f23 == [] and _i23["rows"][0]["recovered"] == ["2026-11-10 22:40"]
       and any("补跑成功" in n for n in _i23.get("notes") or []))
    _runs_catchfail = {"research": _runs_old["research"] + [
        {"startedAt": _slot, "endedAt": _after, "status": "interrupted", "runId": "killed-1",
         "interrupted": {"reason": "start_without_finish"}},
        {"startedAt": _dt11(2026, 11, 11, 0, 30), "endedAt": _dt11(2026, 11, 11, 1, 0),
         "status": "failed", "runId": "catchup-2", "trigger": "catchup", "catchUpFor": _slot},
    ]}
    _f24, _i24 = judge_slot_freshness(_rsch, _fir_old, _d11(2026, 11, 4), _d11(2026, 11, 10),
                                      _after, mech_dir=_nodir, runs=_runs_catchfail)
    ck("⑫t 中断后**补跑失败** ⇒ 仍判红「触发后中断」（不许因为跑过一次就转绿）",
       bool(_f24) and any("触发后中断" in f for f in _f24)
       and _i24["rows"][0]["recovered"] == [])
    _f25, _i25 = judge_slot_freshness(_rsch, _fir_old, _d11(2026, 11, 10), _d11(2026, 11, 10),
                                      _dt11(2026, 11, 10, 22, 50), mech_dir=_nodir,
                                      starts=_starts_open, runs=_runs_old)
    ck("⑫u 启动态有 start、但槽位只过了 10 分钟 ⇒ **in-flight 宽限内不判红**"
       "（防止 2026-11-08 的 derive 自指误报复发）",
       _f25 == [] and _i25["rows"][0]["in_flight"] == ["2026-11-10 22:40"])
    # ── ⑫mem1~⑫mem4 被内存守卫拒绝（`skipped_memory`，2026-11-19 加，DEF-20261118-07）──────────
    #    事故原貌：2026-11-18 08:30 那轮 crypto-batch 被内存守卫拒跑（94.8% > 85%），引擎记
    #    `failed` 无 reason / 3,565 ms，该槽位再没人补。判据必须能区分「跑过」「没跑成但会重试」
    #    「根本没跑也没人补」—— 否则"被守卫拒掉"会一直伪装成"已触发"（假绿）。
    _skip_rec = {"startedAt": _slot, "endedAt": _after, "status": "skipped_memory",
                 "runId": "mem-skip-1", "durationMs": 3565,
                 "reason": {"code": "memory_guard",
                            "msg": "memory_guard: 94.8% > 85%（可用 1.6 GB）"}}
    _kind_ac, _det_ac = classify_due_slot(_slot, [_skip_rec], {"lastScheduledAt": _slot}, [], _after)
    ck("⑫mem1 `skipped_memory` 不算「已触发」（否则被守卫拒掉的槽位永远假绿），"
       "且 detail 必须点名**内存守卫**（别让复盘误判成进程被杀）",
       _kind_ac == "interrupted" and "内存守卫" in _det_ac and "94.8" in _det_ac)
    _kind_ad, _det_ad = classify_due_slot(
        _slot, [_skip_rec],
        {"lastScheduledAt": _slot,
         "deferred": {"code": "memory_guard", "forSlot": int(_slot.timestamp() * 1000),
                      "tries": 1, "retryMinutes": 15}}, [], _after)
    ck("⑫mem2 `state.deferred.forSlot` 指回本槽位 ⇒ 算在飞（内存回落后会自己再跑，不判红）",
       _kind_ad == "catchup_inflight" and "延后重试" in _det_ad)
    _fail_rec = {"startedAt": _slot, "endedAt": _after, "status": "failed",
                 "runId": "real-fail-1", "durationMs": 90000,
                 "reason": {"code": "exit_nonzero", "msg": "rc=1"}}
    ck("⑫mem3 反向控制：普通 `failed` 带 reason ⇒ 仍算「已触发」（这次真跑了，只是没跑成）",
       classify_due_slot(_slot, [_fail_rec], {"lastScheduledAt": _slot}, [], _after)[0] == "fired")
    ck("⑫mem4 反向控制：守卫拒掉后补跑成功且 `catchUpFor` 指回原槽位 ⇒ recovered（真补上了才转绿）",
       classify_due_slot(
           _slot,
           [_skip_rec, {"startedAt": _dt11(2026, 11, 11, 0, 30), "endedAt": _after,
                        "status": "success", "runId": "catchup-9", "trigger": "catchup",
                        "catchUpFor": _slot}],
           {"lastScheduledAt": _slot}, [], _after)[0] == "recovered")
    # ── ⑫mem5/⑫mem6 延后重试的**归位**（调度轮 catchUpFor=null，2026-11-19 Lead 批改）──────
    #    事故原貌：`derive-1830` / `futures` 的延后重试记账 `trigger=catchup` 但 `catchUpFor=null`
    #    （原轮是 schedule，catchUpFor 本来就是 null；引擎旧代码回退到 null）⇒ `recovered` 恒假
    #    ⇒ **补跑成功也判红**（假红）。引擎侧已修为回退 `record.startedAt`（回归 `memory-skip.test.mjs` ⑬）；
    #    判据侧这两例钉住"归位之后 ⑫ 认得出"与"归位之后仍不许把失败洗绿"。
    _sched_skip = dict(_skip_rec, trigger="schedule", catchUpFor=None,
                       runId="sched-skip-1")
    _retry_start = _dt11(2026, 11, 10, 22, 50)
    ck("⑫mem5 调度轮被拒（catchUpFor=null）后延后重试成功、且其 `catchUpFor` = 被拒那轮的 startedAt"
       "（引擎归位的产物）⇒ recovered（修 forSlot 之前这里永远是假红）",
       classify_due_slot(
           _slot,
           [_sched_skip, {"startedAt": _retry_start, "endedAt": _after, "status": "success",
                          "runId": "retry-ok-1", "trigger": "catchup",
                          "catchUpFor": _sched_skip["startedAt"]}],
           {"lastScheduledAt": _slot}, [], _after)[0] == "recovered")
    _kind_m6, _det_m6 = classify_due_slot(
        _slot,
        [_sched_skip, {"startedAt": _retry_start, "endedAt": _after, "status": "failed",
                       "runId": "retry-fail-1", "trigger": "catchup",
                       "catchUpFor": _sched_skip["startedAt"],
                       "reason": {"code": "exit_nonzero", "msg": "rc=1"}}],
        {"lastScheduledAt": _slot}, [], _after)
    ck("⑫mem6 反向控制：同一条链里延后重试**再次失败** ⇒ 仍判红（`catchUpFor` 归位只让『成功』可被认出，"
       "不许把失败洗成 recovered）",
       _kind_m6 == "interrupted" and "内存守卫" in _det_m6)


    # ── ⑭rev1~⑭rev4 失败必带原因的**引擎归属**（2026-11-19 Lead 拍板 (c)）──────────────
    #    背景：⑭ 原先按 `since`（当天 00:00）切窗 ⇒ 引擎 12:30 重启后，当天早些时候由**上一台引擎**
    #    写的 4 条 `failed` 无 reason 记录会把判据压红一整天；而"按时间切"本身是隐性豁免
    #    （明天任何上一台引擎的漏 reason 也会被同样切掉）。改成按 **engineId 归属**判，
    #    并保留 fail-closed：查不到归属就照旧纳入。
    _E3 = "73e4a851c828ba31"
    _E2 = "3ab6d69ae8b4fc14"
    _eng3 = {"id": _E3, "codeVersion": "catchup-window/3 + skip-memory (2026-11-19)"}
    _since14 = _dt11(2026, 11, 19, 0, 0)
    _rec_new = {"startedAt": _dt11(2026, 11, 19, 13, 0), "status": "failed",
                "runId": "r-new", "durationMs": 1000}
    _rq1 = judge_reason_coverage({"t": [_rec_new]}, _eng3,
                                 started_map={"r-new": _E3}, since=_since14)
    ck("⑭rev1 🔴 本引擎（engineId 匹配）写的 `failed` 缺 reason ⇒ **判红**（missing=1 / in_scope=1）",
       _rq1["missing"] == 1 and _rq1["in_scope"] == 1 and _rq1["out_of_scope_n"] == 0)
    _rec_old = dict(_rec_new, runId="r-old")
    _rq2 = judge_reason_coverage({"t": [_rec_old]}, _eng3,
                                 started_map={"r-old": _E2}, since=_since14)
    ck("⑭rev2 上一台引擎（engineId 不匹配）的漏 reason ⇒ **不因此判红**，但要进 out_of_scope 留痕",
       _rq2["missing"] == 0 and _rq2["in_scope"] == 0
       and _rq2["out_of_scope_n"] == 1
       and _rq2["out_of_scope"][0]["engineId"] == _E2)
    _rq3 = judge_reason_coverage({"t": [_rec_new]}, _eng3, started_map={}, since=_since14)
    ck("⑭rev3 🔴 fail-closed：runId 在启动态账本里**查不到** ⇒ 照旧纳入并判红"
       "（否则删一行 runs_started.jsonl 就能把红刷绿）",
       _rq3["missing"] == 1 and _rq3["join_missing_n"] == 1)
    _rq4 = judge_reason_coverage({"t": [_rec_new]}, _eng3, started_map={},
                                 started_error="FileNotFoundError: runs_started.jsonl", since=_since14)
    ck("⑭rev4 🔴 fail-closed：映射文件读不了 ⇒ 退化为「全部纳入」，照旧判红",
       _rq4["missing"] == 1 and _rq4["scope"] == "fallback:started_unavailable")

    # ── ⑭b 内存判据自洽（2026-11-19 P0；2026-11-22 加分档）──────────────────────────
    #    病灶化身：`内存自检：占用 52.5% / 红线 85%（可用 14.9 GB） ✓` 是**通过行**，
    #    旧正则照样命中 ⇒ 真失败被记成 `skipped_memory`、reason 里写着"52.5% > 85%"。
    #    五条：修复后复发 ⇒ 抓到 / 修复前存量 ⇒ 只记 legacy 不判红 / 真拒绝（94.8 > 85）⇒ 不报 /
    #    只有提示没数字 ⇒ 不算矛盾 / `require_gb` 形状（可用 GB < 本次要求）⇒ 自洽、不算矛盾。
    _mc_fix_at = _dt11(2026, 11, 20, 1, 15)          # 与 `MEM_GUARD_ENGINE_FIX_AT` 同值
    _rec_contra = {"startedAt": _dt11(2026, 11, 20, 12, 0), "status": "skipped_memory",
                   "reason": {"code": "memory_guard", "memPct": 52.5, "limitPct": 85,
                              "availGb": 14.9}, "exitCode": 1}
    _mc1 = judge_memory_consistency({"daily-ingest": [_rec_contra]}, since=_since14)
    ck("⑭b-1 🔴 占用 52.5% ≤ 红线 85% 却记 memory_guard **且发生在引擎修复后** ⇒ **判自相矛盾**"
       "（真失败被洗成良性跳过 = 回归）",
       _mc1["contradictions"] == 1 and _mc1["records"] == 1 and _mc1["legacy"] == 0
       and "52.5" in (_mc1["offenders"][0] if _mc1["offenders"] else ""))
    _rec_legacy = dict(_rec_contra, startedAt=_dt11(2026, 11, 19, 13, 0))
    _mc1b = judge_memory_consistency({"daily-ingest": [_rec_legacy]}, since=_since14)
    ck("⑭b-1b 同一形状但在**引擎修复前**（存量历史账，改不了也别改）⇒ 记 `legacy` 走 WARN、"
       "**不判红**（否则 ⑭b 永久红 ⇒ 人训练成忽略它）：legacy=%d contradictions=%d"
       % (_mc1b["legacy"], _mc1b["contradictions"]),
       _mc1b["contradictions"] == 0 and _mc1b["legacy"] == 1 and _mc1b["records"] == 1
       and "52.5" in (_mc1b["legacy_offenders"][0] if _mc1b["legacy_offenders"] else ""))
    _rec_realdeny = dict(_rec_contra, reason={"code": "memory_guard", "memPct": 94.8,
                                              "limitPct": 85, "availGb": 1.6})
    _mc2 = judge_memory_consistency({"crypto-batch": [_rec_realdeny]}, since=_since14)
    ck("⑭b-2 真拒绝（94.8% > 85%）⇒ **不报矛盾**（别把正常形态也判红）",
       _mc2["contradictions"] == 0 and _mc2["records"] == 1)
    _rec_hint = dict(_rec_contra, reason={"code": "memory_guard", "memPct": None, "limitPct": None})
    _mc3 = judge_memory_consistency({"legacy": [_rec_hint]}, since=_since14)
    ck("⑭b-3 只有 `内存已超红线` 提示、没有数字 ⇒ 不算矛盾（记 skipped_no_number）",
       _mc3["contradictions"] == 0 and _mc3["records"] == 0 and _mc3["skipped_no_number"] == 1)
    # ⑭b-4：守卫的**第二种拒绝形状**（`内存守卫.judge()` 的 `require_gb`：可用 GB < 本次要求）。
    #   旧 docstring 断言"拒绝只有一种形状" ⇒ 真·require 拒绝（占用远低于红线）会被误判成矛盾 = 假红。
    _rec_req = dict(_rec_contra, reason={"code": "memory_guard", "memPct": 41.0, "limitPct": 85,
                                         "availGb": 0.1, "requireGb": 0.2})
    _mc4 = judge_memory_consistency({"加密重建": [_rec_req]}, since=_since14)
    ck("⑭b-4 `require_gb` 形状（占用 41% ≤ 85% 但可用 0.1 GB < 本次要求 0.2 GB）⇒ **形状自洽**、"
       "不算矛盾（记 require_shortfall；不把守卫的第二种拒绝形状误判成 bug）",
       _mc4["contradictions"] == 0 and _mc4["require_shortfall"] == 1
       and _mc4["legacy"] == 0)
    # ⑭b-5/6：**提交内存（commit）拒绝形状**（2026-12-06 实测假红：research 2026-12-05 22:43:49）。
    #   占用 84.4% ≤ 85% 但整条自检 ✗ —— 因为 commit 97.8% > 95%。生产端 ADATA_SKIP 只带物理占用，
    #   证据在 stdoutTail 原文里。有证据 ⇒ 形状自洽；**无证据 ⇒ 照旧判红**（真回归不许被洗白）。
    _rec_commit = dict(_rec_contra, reason={"code": "memory_guard", "memPct": 84.4,
                                            "limitPct": 85, "availGb": 4.9},
                       stdoutTail=("内存自检：占用 84.4% / 红线 85%（可用 4.9 GB） ✗\n"
                                   "     - 提交内存 97.8% > 红线 95%（剩余可提交仅 2.0 GB / 上限 87.9 GB）\n"
                                   "ADATA_SKIP code=memory_guard mem=84.4 limit=85 avail_gb=4.9"))
    _mc5 = judge_memory_consistency({"research": [_rec_commit]}, since=_since14)
    ck("⑭b-5 提交内存形状（占用 84.4% ≤ 85%，但 stdout 明写 `提交内存 97.8% > 红线 95%`）"
       "⇒ **形状自洽**、不算矛盾（记 commit_shortfall；消除实测假红）",
       _mc5["contradictions"] == 0 and _mc5["commit_shortfall"] == 1
       and _mc5["legacy"] == 0)
    _rec_noev = dict(_rec_commit, stdoutTail="内存自检：占用 84.4% / 红线 85%（可用 4.9 GB） ✓\n"
                                            "ADATA_SKIP code=memory_guard mem=84.4 limit=85 avail_gb=4.9")
    _mc6 = judge_memory_consistency({"research": [_rec_noev]}, since=_since14)
    ck("⑭b-6 🔴 **无 commit 证据**（通过行 ✓、无 `提交内存 … > 红线`）⇒ 照旧判**矛盾**"
       "（真回归=通过行被当拒绝，不许被本修正洗白）",
       _mc6["contradictions"] == 1 and _mc6["commit_shortfall"] == 0)
    _rec_cf = dict(_rec_contra, reason={"code": "memory_guard", "memPct": 70.0, "limitPct": 85,
                                        "commitPct": 96.2, "commitLimitPct": 95})
    _mc7 = judge_memory_consistency({"加密重建": [_rec_cf]}, since=_since14)
    ck("⑭b-7 结构化 commit 字段（commitPct 96.2 > commitLimitPct 95）⇒ 形状自洽、不算矛盾",
       _mc7["contradictions"] == 0 and _mc7["commit_shortfall"] == 1)
    # ⑭b-8 🔴 2026-12-07 补：**文案本身也要自证**。12-06 02:50/02:51 两次崩在
    #   `warns.append("… 95%% …" % n)` 的 `%` 转义上，而 ⑭b-5/7 只测了判据 dict、没测渲染 ⇒
    #   判据绿、脚本死。这里直接调渲染函数：坏了（TypeError / 数字没落进正文）当场红。
    _w8 = fmt_commit_shortfall(3)
    ck("⑭b-8 告警文案可格式化：数字落进正文、`%` 原样保留（12-06 两次崩在这行）",
       ("⑭b 3 条" in _w8) and ("≤85%" in _w8) and ("95%" in _w8) and ("%d" not in _w8))


    ck("⑫v **变异闸**：`classify_due_slot` 对该夹具必须返回 interrupted"
       "（把中断改判成 fired/绿 ⇒ 本断言与 ⑫p 同时红）",
       classify_due_slot(_slot, [], _st_claimed["research"], [], _after)[0] == "interrupted")

    # ── ⑫w~⑫ab 「已自愈（留痕）」语义（2026-11-11 加，DEF-20261111-08）──────────────────
    #    每条都对着**真实形态**：2026-11-10 22:40 的 research 槽位被 DSH 自动升级杀掉进程树
    #    （引擎 22:44:40 重启），11-11 02:51 那轮台账 `day=20261110`、`exit_code=0`、
    #    声明窗口 `--start 2026-11-05 --end 2026-11-11` ⇒ 当天的活已经干了。
    #    判据不许因此"看不见中断"，也不许让**没覆盖**的后续成功混成绿。
    # 🔴 2026-11-11（门禁「跨盘一致性」D1）：证据路径**由 ROOT 派生**，不许再写死盘符。
    #    原先这 4 处写 r"E:\A-data\_state\..." ⇒ 本文件字面量 5 处 > 基线 1 处 ⇒ D1 判红。
    #    判据要的是"停手写盘符"，不是"收编进基线"（`跨盘一致性.py:257`：只认代码，注释/docstring 不算）。
    #    ⚠️ `covered_by.ledger` 的消费方是**字符串**（判据里做 `"025109" in ledger`）⇒ 用 str() 包一层，
    #    否则 `in` 对 Path 会 TypeError。生成结果与原字面量**逐字节相同**，行为不变。
    _HEAL_LEDGER_025109 = str(ROOT / "_state" / "日更" / "机械_research_20261111-025109.json")
    _HEAL_LEDGER_023134 = str(ROOT / "_state" / "日更" / "机械_research_20261111-023134.json")
    _heal_ok = {"research": [{
        "path": _HEAL_LEDGER_025109,
        "started": _dt11(2026, 11, 11, 2, 51, 9), "day": "20261110", "exit_code": 0,
        "verdict": "PASS", "windows": [(_d11(2026, 11, 5), _d11(2026, 11, 11))],
        "catchup": True}]}
    _f30, _i30 = judge_slot_freshness(_rsch, _fir_old, _d11(2026, 11, 4), _d11(2026, 11, 10),
                                      _after, mech_dir=_nodir, sched_state=_st_claimed,
                                      runs=_runs_old, mech_rounds=_heal_ok)
    _h30 = (_i30["rows"][0].get("healed") or [])
    ck("⑫w 中断槽位**之后**有 rc=0 轮次、且台账**自己声明**覆盖该业务日 ⇒ 不判红；"
       "但中断**仍留在** `interrupted`，并留下 healed 条目（槽位/被杀原因/覆盖轮 rc·day/证据路径）",
       _f30 == [] and _i30["rows"][0]["interrupted"] == ["2026-11-10 22:40"]
       and _i30["rows"][0]["unresolved_interrupted"] == []
       and len(_h30) == 1 and _h30[0]["slot"] == "2026-11-10 22:40"
       and _h30[0]["covered_by"]["exit_code"] == 0
       and _h30[0]["covered_by"]["day"] == "20261110"
       and "025109" in (_h30[0]["covered_by"]["ledger"] or "")
       and bool(_h30[0]["killed_by"]) and bool(_h30[0]["evidence"])
       and _i30["rows"][0]["due"] == 2 and _i30["rows"][0]["fired"] == 1)
    _heal_bad = {"research": [{
        "path": _HEAL_LEDGER_025109,
        "started": _dt11(2026, 11, 11, 2, 51, 9), "day": "20261108", "exit_code": 0,
        "verdict": "PASS", "windows": [(_d11(2026, 11, 1), _d11(2026, 11, 8))],
        "catchup": True}]}
    _f31, _i31 = judge_slot_freshness(_rsch, _fir_old, _d11(2026, 11, 4), _d11(2026, 11, 10),
                                      _after, mech_dir=_nodir, sched_state=_st_claimed,
                                      runs=_runs_old, mech_rounds=_heal_bad)
    ck("⑫x **中断后跑成功过、但窗口不含该业务日 ⇒ 仍判红**（不许拿「后面成功过」顶替覆盖），"
       "且红文案点名「后续成功轮次都不覆盖」",
       bool(_f31) and any("触发后中断" in f for f in _f31)
       and any("都不覆盖" in f for f in _f31)
       and (_i31["rows"][0].get("healed") or []) == []
       and _i31["rows"][0]["unresolved_interrupted"] == ["2026-11-10 22:40"])
    _heal_nowin = {"research": [{
        "path": _HEAL_LEDGER_025109,
        "started": _dt11(2026, 11, 11, 2, 51, 9), "day": "20261109", "exit_code": 0,
        "verdict": "PASS", "windows": [], "catchup": False}]}
    _f32, _i32 = judge_slot_freshness(_rsch, _fir_old, _d11(2026, 11, 4), _d11(2026, 11, 10),
                                      _after, mech_dir=_nodir, sched_state=_st_claimed,
                                      runs=_runs_old, mech_rounds=_heal_nowin)
    ck("⑫y **无声明窗口且处理日不是该业务日 ⇒ 仍判红**（「没有窗口声明」不许当「覆盖」）",
       bool(_f32) and any("无声明窗口" in f for f in _f32)
       and (_i32["rows"][0].get("healed") or []) == [])
    _heal_fail = {"research": [{
        "path": _HEAL_LEDGER_023134,
        "started": _dt11(2026, 11, 11, 2, 31, 34), "day": "20261110", "exit_code": 1,
        "verdict": "FAIL", "windows": [(_d11(2026, 11, 5), _d11(2026, 11, 11))],
        "catchup": True}]}
    _f33, _i33 = judge_slot_freshness(_rsch, _fir_old, _d11(2026, 11, 4), _d11(2026, 11, 10),
                                      _after, mech_dir=_nodir, sched_state=_st_claimed,
                                      runs=_runs_old, mech_rounds=_heal_fail)
    ck("⑫z 覆盖窗口对、但那一轮 **rc≠0（FAIL）⇒ 仍判红**（要「成功终态」，不是「跑过」）",
       bool(_f33) and any("触发后中断" in f for f in _f33)
       and any("rc=1" in f for f in _f33)
       and (_i33["rows"][0].get("healed") or []) == [])
    # ⑫aa **未登记的任务不许自愈**（`HEAL_DECL` 是白名单，不是"所有任务都行"）
    #    ⚠️ 2026-12-20（P2）：crypto-batch 已登记进 HEAL_DECL ⇒ 本夹具改用**未登记任务** `unregistered-x`
    #    （id 不在 HEAL_DECL）—— 白名单语义照旧（未登记 ⇒ 给覆盖轮也不愈合）。
    _cb_slot, _cb_old = _dt11(2026, 11, 10, 8, 15), _dt11(2026, 11, 9, 8, 15)
    _cb = {"unregistered-x": {"id": "unregistered-x", "enabled": True,
                              "schedule": {"kind": "cron", "expr": "15 8 * * *"},
                              "command": {"args": ["日更机械.py", "--phase", "cryptobatch"]}}}
    _f34, _i34 = judge_slot_freshness(
        _cb, {"unregistered-x": [_cb_old]}, _d11(2026, 11, 4), _d11(2026, 11, 10),
        _dt11(2026, 11, 10, 12, 0), mech_dir=_nodir,
        sched_state={"unregistered-x": {"lastScheduledAt": _cb_slot,
                                        "lastRun": {"status": "success", "at": _cb_old}}},
        runs={"unregistered-x": [{"startedAt": _cb_old, "status": "success", "runId": "old"}]},
        mech_rounds={"unregistered-x": [{"started": _dt11(2026, 11, 10, 9, 0), "day": "20261110",
                                         "exit_code": 0, "verdict": "PASS",
                                         "windows": [(_d11(2026, 11, 8), _d11(2026, 11, 10))],
                                         "catchup": True, "path": "x"}]})
    ck("⑫aa **未登记任务（unregistered-x）不许自愈**：给它一条覆盖窗口的 rc=0 轮次，仍判红"
       "（白名单之外没有「已自愈」这条出口）",
       bool(_f34) and any("触发后中断" in f for f in _f34)
       and (_i34["rows"][0].get("healed") or []) == []
       and find_healing_round(_cb_slot, [{"started": _dt11(2026, 11, 10, 9, 0),
                                         "day": "20261110", "exit_code": 0,
                                         "windows": []}], None)[0] is None)
    # ⑫ab **纯函数变异闸**：覆盖判据一旦被放宽成「后面跑成功就算」，本断言与 ⑫x 同时红
    ck("⑫ab **变异闸**：`find_healing_round` 对「窗口不含业务日」必须返回 None，"
       "对真覆盖的轮次必须返回该轮次",
       find_healing_round(_slot, _heal_bad["research"], HEAL_DECL["research"])[0] is None
       and find_healing_round(_slot, _heal_ok["research"], HEAL_DECL["research"])[0] is not None)

    # ── ⑫ac~⑫ae P1/P2（2026-12-20，DEF-20261204-01 / DEF-20261208-01，老板批「按推荐」）────────
    #    P1：覆盖轮成功口径 = `exit_code==0` **或** `failed==["0"]`（只挂 step0、数据步全 ok）；
    #        其它 failed / 缺字段 ⇒ 不算（fail-closed）。
    #    P2：HEAL_DECL 增 `daily-ingest`（same_day）/ `crypto-batch`（prev_day，实测 day=槽位日−1）。
    _slot_ing = _dt11(2026, 12, 3, 17, 0)
    _p1_ok = {"started": _dt11(2026, 12, 3, 19, 10), "day": "20261203", "exit_code": 1,
              "verdict": "FAIL", "failed": ["0"], "windows": [], "catchup": False, "path": "x"}
    _p1_bad = dict(_p1_ok, failed=["0", "7"])
    _p1_nof = dict(_p1_ok, failed=None)
    ck("⑫ac P1：只挂 step0（failed==['0']）的覆盖轮算成功轮 ⇒ find_healing_round 返回该轮；"
       "failed 含其它步 / 缺字段 / 空列表而 rc≠0 ⇒ 不算（fail-closed）",
       find_healing_round(_slot_ing, [_p1_ok], HEAL_DECL["daily-ingest"])[0] is _p1_ok
       and find_healing_round(_slot_ing, [_p1_bad], HEAL_DECL["daily-ingest"])[0] is None
       and find_healing_round(_slot_ing, [_p1_nof], HEAL_DECL["daily-ingest"])[0] is None
       and _round_success(_p1_ok) and not _round_success(_p1_bad)
       and not _round_success(_p1_nof)
       and not _round_success({"exit_code": 1, "failed": []}))
    ck("⑫ad P2：HEAL_DECL 已登记 daily-ingest（same_day）与 crypto-batch（prev_day）；"
       "crypto-batch 12-04 08:30 槽位业务日 = 2026-12-03",
       HEAL_DECL["daily-ingest"]["business_day"] == "same_day"
       and HEAL_DECL["crypto-batch"]["business_day"] == "prev_day"
       and slot_business_day(_slot_ing, HEAL_DECL["daily-ingest"]) == _d11(2026, 12, 3)
       and slot_business_day(_dt11(2026, 12, 4, 8, 30), HEAL_DECL["crypto-batch"])
       == _d11(2026, 12, 3))
    _ing2 = {"daily-ingest": {"id": "daily-ingest", "enabled": True,
                              "schedule": {"kind": "cron", "expr": "0 17 * * 1-5"},
                              "command": {"args": ["日更机械.py", "--phase", "ingest"]}}}
    _ing_runs = {"daily-ingest": [{"startedAt": _slot_ing, "status": "interrupted",
                                   "runId": "x2"}]}
    _f_p1, _i_p1 = judge_slot_freshness(
        _ing2, {"daily-ingest": [_slot_ing]}, _d11(2026, 12, 3), _d11(2026, 12, 3),
        _dt11(2026, 12, 3, 23, 0), mech_dir=_nodir,
        sched_state={"daily-ingest": {"lastScheduledAt": _slot_ing}},
        runs=_ing_runs, mech_rounds={"daily-ingest": [_p1_ok]})
    _f_p1b, _i_p1b = judge_slot_freshness(
        _ing2, {"daily-ingest": [_slot_ing]}, _d11(2026, 12, 3), _d11(2026, 12, 3),
        _dt11(2026, 12, 3, 23, 0), mech_dir=_nodir,
        sched_state={"daily-ingest": {"lastScheduledAt": _slot_ing}},
        runs=_ing_runs, mech_rounds={"daily-ingest": [_p1_bad]})
    ck("⑫ae daily-ingest 12-03 17:00 中断槽位：覆盖轮 day=20261203 且 failed==['0'] ⇒ healed（留痕）；"
       "同轮 failed 含数据步 ⇒ 仍红（负例必须能红）",
       _f_p1 == [] and len(_i_p1["rows"][0].get("healed") or []) == 1
       and _i_p1["rows"][0]["interrupted"] == ["2026-12-03 17:00"]
       and _i_p1["rows"][0]["unresolved_interrupted"] == []
       and bool(_f_p1b) and (_i_p1b["rows"][0].get("healed") or []) == []
       and _i_p1b["rows"][0]["unresolved_interrupted"] == ["2026-12-03 17:00"])
    _cb2_round = {"started": _dt11(2026, 12, 4, 10, 21), "day": "20261203", "exit_code": 1,
                  "verdict": "FAIL", "failed": ["b8"], "windows": [], "catchup": False,
                  "path": "x"}
    ck("⑫af crypto-batch 的覆盖轮挂 b8（failed 不止 step0）⇒ 不愈合（不绕数据判据）；"
       "同形状 failed=['0'] 才认",
       find_healing_round(_dt11(2026, 12, 4, 8, 30), [_cb2_round],
                          HEAL_DECL["crypto-batch"])[0] is None
       and find_healing_round(_dt11(2026, 12, 4, 8, 30), [dict(_cb2_round, failed=["0"])],
                              HEAL_DECL["crypto-batch"])[0] is not None)

    # ── ⑫ai~⑫al **中断归因证据必须持久**（2026-11-11 23:32 回退事故，DEF-20261111-24）──────
    #    真实形态：17:00 仍判 `interrupted + healed`；同日 22:40 那轮成功收尾把
    #    `state.lastScheduledAt` 推到新槽位 ⇒ 11-10 22:40 丢掉唯一"认领"证据 ⇒ 回退成「未触发」、
    #    `healed=[]`，而台账 `机械_research_20261111-025109.json` 一直躺在盘上（day=20261110、rc=0）。
    _st_advanced = {"research": {"lastScheduledAt": _dt11(2026, 11, 11, 22, 40),
                                 "lastRun": {"status": "success",
                                             "at": _dt11(2026, 11, 11, 22, 55)}}}
    _runs_today = {"research": _runs_old["research"] + [
        {"startedAt": _dt11(2026, 11, 11, 22, 40), "endedAt": _dt11(2026, 11, 11, 22, 55),
         "status": "success", "runId": "today-ok"}]}
    _after_late = _dt11(2026, 11, 11, 23, 32)
    _f35, _i35 = judge_slot_freshness(_rsch, _fir_old, _d11(2026, 11, 4), _d11(2026, 11, 10),
                                      _after_late, mech_dir=_nodir, sched_state=_st_advanced,
                                      runs=_runs_today, mech_rounds=_heal_ok)
    ck("⑫ai **认领证据被后续成功轮顶掉**（lastScheduledAt 已到新槽位）⇒ 仍按落盘台账判"
       "「触发后中断」：healed 非空、unresolved 与 missing 为空 —— 回归 2026-11-11 23:32 回退",
       _f35 == [] and _i35["rows"][0]["interrupted"] == ["2026-11-10 22:40"]
       and len(_i35["rows"][0]["healed"]) == 1
       and _i35["rows"][0]["unresolved_interrupted"] == []
       and _i35["rows"][0]["missing"] == [])
    _f36, _i36 = judge_slot_freshness(_rsch, _fir_old, _d11(2026, 11, 4), _d11(2026, 11, 10),
                                      _after_late, mech_dir=_nodir, sched_state=_st_advanced,
                                      runs=_runs_today, mech_rounds=_heal_bad)
    ck("⑫aj 落盘台账**不覆盖**该业务日 ⇒ 不许凭它改判「触发后中断」：仍是「未触发」判红、"
       "healed 与 interrupted 都为空（持久证据只补归因，不补覆盖）",
       bool(_f36) and any("未触发" in f for f in _f36)
       and not any("触发后中断" in f for f in _f36)
       and _i36["rows"][0]["healed"] == [] and _i36["rows"][0]["interrupted"] == []
       and _i36["rows"][0]["missing"] == ["2026-11-10 22:40"])
    _heal_sameday = {"research": [{
        "path": _HEAL_LEDGER_023134, "started": _dt11(2026, 11, 10, 23, 30),
        "day": "20261110", "exit_code": 0, "verdict": "PASS",
        "windows": [(_d11(2026, 11, 5), _d11(2026, 11, 11))], "catchup": True}]}
    _f37, _i37 = judge_slot_freshness(_rsch, _fir_old, _d11(2026, 11, 4), _d11(2026, 11, 10),
                                      _after_late, mech_dir=_nodir, sched_state=_st_advanced,
                                      runs=_runs_today, mech_rounds=_heal_sameday)
    ck("⑫ak **同日起跑的成功轮**不算中断证据（必须是隔天回补）⇒ 仍判「未触发」、healed 为空"
       "（防把同日常规轮跑成功当认领证据 = 放宽）",
       bool(_f37) and any("未触发" in f for f in _f37)
       and _i37["rows"][0]["healed"] == [])
    ck("⑫al **白名单闸**：`ledger_interrupt_evidence` 对未登记任务（`decl=None`）必须 False，"
       "对隔天覆盖轮必须 True（⑫ai 的绿不许来自所有任务都能自愈）",
       ledger_interrupt_evidence(_slot, _heal_ok["research"], None)[0] is False
       and ledger_interrupt_evidence(_slot, _heal_ok["research"],
                                     HEAL_DECL["research"])[0] is True
       and ledger_interrupt_evidence(_slot, _heal_sameday["research"],
                                     HEAL_DECL["research"])[0] is False)
    # ⑫-refill（2026-12-01，DEF-20261128-01 ②）：⑫ 的「历史空洞」必须**可派工** ——
    #   红条目里要带"该排多长窗口、避开哪个峰"，机器侧 `refill_advice` 要能直接取。
    #   负例化身：把 `refill_window_advice()` 改回空串（或删掉文案里的实测分钟数/
    #   避让峰/不会自愈）⇒ ⑫-refill-1 红；把非 crypto 分支也抄 crypto 文案 ⇒ ⑫-refill-2 红。
    _adv_c = refill_window_advice("crypto-batch", 2, 60.0)
    _adv_g = refill_window_advice("derive-1830", 1, 3.0)
    ck("⑫-refill-1 crypto 历史空洞的建议含『独占写锁 / 实测 %d 分钟 / 避让三个峰 / 不会自愈 / 已欠 N 小时』"
       % CRYPTO_BATCH_RUN_MIN,
       ("补拉窗口建议" in _adv_c and ("%d 分钟" % CRYPTO_BATCH_RUN_MIN) in _adv_c
        and "独占写锁" in _adv_c and "03:30 rawbackfill" in _adv_c
        and "14:00 cryptoarchive" in _adv_c and "不会自愈" in _adv_c
        and "已欠 60 小时" in _adv_c))
    ck("⑫-refill-2 非 crypto 任务走通用建议（不许抄 crypto 的『每轮只处理当天业务日』机理）",
       ("补拉窗口建议" in _adv_g and "crypto 链" not in _adv_g
        and "每轮只处理当天业务日" not in _adv_g and "08:30 cryptobatch" in _adv_g))
    ck("⑫-refill-3 判定本体把建议挂进 info.refill_advice，且中断红条目里同源可见",
       ("refill_advice" in _i20 and bool(_i20["refill_advice"])
        and any("补拉窗口建议" in f for f in _f20)
        and _i20["refill_advice"][0]["advice"] in [f for f in _f20][0]))

    # ── ⑫aw~⑫ba `catchUp=skip` 任务的可证出口（DEF-20261130-03，2026-11-30 老板批）─────────
    #    两条出口顺序固定：① 同业务日**后续成功轮**（优先）② 显式 HEAL_DECL（谁/哪一轮/为什么）；
    #    都没有 ⇒ 仍判红。负例必须能变红，否则这条就是"永久绿"。
    _skip_slot = _dt11(2026, 11, 29, 11, 15)
    _skip_late_ok = [{"runId": "ok1", "status": "success",
                      "startedAt": _dt11(2026, 11, 29, 12, 40), "exitCode": 0}]
    _skip_nextday = [{"runId": "ok2", "status": "success",
                      "startedAt": _dt11(2026, 11, 30, 11, 15), "exitCode": 0}]
    _skip_before = [{"runId": "ok3", "status": "success",
                     "startedAt": _dt11(2026, 11, 29, 10, 0), "exitCode": 0}]
    _skip_decl_ok = [{"slot": "2026-11-29 11:15", "who": "Magic(dev)",
                      "round": "2026-11-29 12:40 手动补跑（runId ok1）",
                      "why": "引擎重启杀在飞进程；当日数据已由 12:40 轮达成"}]
    _skip_decl_bad = [{"slot": "2026-11-29 11:15", "who": "", "round": "x", "why": "y"}]
    ck("⑫aw catchUp=skip 中断且**无后续成功轮、无声明** ⇒ 仍判红（不许借这条出口放宽）",
       skip_catchup_heal(_skip_slot, [], [])[0] is False
       and skip_catchup_heal(_skip_slot, [], [])[1].get("why"))
    ck("⑫ax 同业务日**后续成功轮** ⇒ 可证已自愈（优先于人工声明，留 runId 痕）",
       skip_catchup_heal(_skip_slot, _skip_late_ok, [])[0] is True
       and skip_catchup_heal(_skip_slot, _skip_late_ok, [])[1].get("healed_by") == "same_day_success"
       and (skip_catchup_heal(_skip_slot, _skip_late_ok, [])[1].get("covered_by") or {}).get("runId") == "ok1")
    ck("⑫ay 次日成功轮 / 同日上午（槽位**之前**）成功轮 ⇒ 都不算（业务日 + 先后语义）",
       skip_catchup_heal(_skip_slot, _skip_nextday, [])[0] is False
       and skip_catchup_heal(_skip_slot, _skip_before, [])[0] is False)
    ck("⑫az 声明缺 `who`（三项缺一）⇒ 无效、仍判红（不许自由文本糊过去）",
       skip_catchup_heal(_skip_slot, [], _skip_decl_bad)[0] is False)
    ck("⑫ba 完整声明（谁/哪一轮/为什么）⇒ 已自愈且留痕；**slot 不匹配**的声明不生效",
       skip_catchup_heal(_skip_slot, [], _skip_decl_ok)[0] is True
       and skip_catchup_heal(_skip_slot, [], _skip_decl_ok)[1].get("healed_by") == "decl"
       and skip_catchup_heal(_dt11(2026, 11, 29, 15, 15), [], _skip_decl_ok)[0] is False)

    # ── ⑫bb 现网 SKIP_HEAL_DECL 登记质量（2026-12-02，DEF-20261130-03 收尾）──────────────
    #    背景：11-29/11-30 两条声明是**本次终于补上的最后出口**；一条 `who` 写残就会静默失效、
    #    ⑫ 又红一轮却看不出为什么。判据 = 登记项本身可执行，不靠人眼（负例三向都能红）。
    _decl_issues = heal_decl_issues(SKIP_HEAL_DECL)
    ck("⑫bb 现网 SKIP_HEAL_DECL 每条都有效（任务在册 + slot 格式 + who/round/why 三项齐全）"
       + (f"｜{_decl_issues}" if _decl_issues else ""), not _decl_issues)
    _decl_bad1 = {"crypto-retry-1115": [{"slot": "2026-11-29 11:15", "round": "r", "why": "w"}]}
    _decl_bad2 = {"crypto-retry-1115": [{"slot": "2026/11/29 11:15", "who": "w",
                                        "round": "r", "why": "y"}]}
    _decl_bad3 = {"not-a-skip-task": [{"slot": "2026-11-29 11:15", "who": "w",
                                       "round": "r", "why": "y"}]}
    _bad_all = (heal_decl_issues(_decl_bad1), heal_decl_issues(_decl_bad2),
                heal_decl_issues(_decl_bad3))
    ck("⑫bb-1 负例：抽掉 who / slot 格式非法 / 任务不在册 ⇒ 三种都点名（防静默失效）"
       + (f"｜{_bad_all}" if not all(_bad_all) else ""),
       any("缺 who" in x for x in _bad_all[0])
       and any("slot 格式非法" in x for x in _bad_all[1])
       and any("不在 SKIP_CATCHUP_TASKS" in x for x in _bad_all[2]))
    # ⑫bb-2（2026-12-02，DEF-20261202-03 走①后的**变严**）：`round` 必须有可核的补齐读数。
    #   理由：只写"已补齐"的声明**只洗绿、不补数**；这条把"声明质量"从三项格式提到"带读数"。
    _decl_noev = {"crypto-retry-1115": [{"slot": "2026-11-29 11:15", "who": "w",
                                         "round": "已补齐（没问题）", "why": "y"}]}
    _decl_ok_ev = {"crypto-retry-1115": [{"slot": "2026-11-29 11:15", "who": "w",
                                          "round": "补链 rc=0；事实层 1,962,293 行", "why": "y"}]}
    _ev_pair = (heal_decl_issues(_decl_noev), heal_decl_issues(_decl_ok_ev))
    ck("⑫bb-2 负例：`round` 只写『已补齐』⇒ 点名（声明必须带行数/单元/rc=0/水位读数；"
       "只洗绿不补数是 DEF-20261202-03 红线）；带读数的那条必须绿"
       + (f"｜{_ev_pair}" if not (any("可核的补齐读数" in x for x in _ev_pair[0]) and not _ev_pair[1]) else ""),
       any("可核的补齐读数" in x for x in _ev_pair[0]) and not _ev_pair[1])

    # ── ⑫av 人读口径「关键 / 可选」拆分（2026-11-20 夜链任务 B，Lead 批方案 2）────────────
    #    背景：可选步 rc≠0 也计入 failed ⇒ verdict=FAIL 是**刻意**的（2026-10-14 起不许放宽），
    #    但人读只看到 FAIL 会读成"关键步挂了"（11-20 derive：failed=['0']、failed_critical=[]）。
    #    负例化身：①把关键/可选合并成一个数 ⇒ ⑫av 红；②让 PASS/PARTIAL 也带括号 ⇒ ⑫av-2 红。
    ck("⑫av 台账结论按「关键 / 可选」拆分（可选步红 ≠ 关键步红，但仍是 FAIL）",
       ledger_verdict_brief({"verdict": "FAIL", "failed": ["0"],
                             "failed_critical": []}) == "FAIL（关键 0 / 可选 1）"
       and ledger_verdict_brief({"verdict": "FAIL", "failed": ["6c", "8c"],
                                 "failed_critical": ["6c", "8c"]}) == "FAIL（关键 2 / 可选 0）"
       and ledger_verdict_brief({"verdict": "FAIL", "failed": ["0", "6c", "9"],
                                 "failed_critical": ["6c"]}) == "FAIL（关键 1 / 可选 2）")
    ck("⑫av-2 非 FAIL 原样透传（PASS/PARTIAL/SKIP(busy)/缺字段），不凭人读口径改判定",
       (ledger_verdict_brief({"verdict": "PASS"}) == "PASS"
        and ledger_verdict_brief({"verdict": "PARTIAL", "pending": ["b1"]}) == "PARTIAL"
        and ledger_verdict_brief({"verdict": "SKIP(busy)"}) == "SKIP(busy)"
        and ledger_verdict_brief({}) == "?"
        and ledger_verdict_brief(None) == "—"))
    _lb_dir_exists = pathlib.Path(MECH_LEDGER_DIR).exists()
    _lb_phases = sorted({m.group("phase")
                         for m in (_MECH_NAME_RE.match(p.name)
                                   for p in pathlib.Path(MECH_LEDGER_DIR).glob("机械_*.json"))
                         if m})
    ck("⑫av-3 `mech_latest_brief()` 只读最新一轮、按 phase 分组（读不到就空表，不抛）",
       mech_latest_brief("<不存在的目录>") == []
       and (not _lb_dir_exists or [x[0] for x in mech_latest_brief()] == _lb_phases))

    # ── ④c **投递模式**读哪层（2026-11-11，DEF-20261111-08；旧判据读 `execution` 恒 None）────
    _t_new = {"title": "x", "_target": {"kind": "new", "create": {"cwd": "E:\\A-data"}}}
    ck("④c-1 新 schema `target.kind=new` ⇒ 判 `new_session`（绿），why 带 cwd 证据",
       delivery_mode(_t_new)[0] == "new_session" and "E:\\A-data" in delivery_mode(_t_new)[1])
    _t_sess = {"title": "x", "_target": {"kind": "session", "sessionId": "s-1"}}
    ck("④c-2 新 schema `target.kind=session` ⇒ 判 `session`（写死投回旧会话 = 静默退化）",
       delivery_mode(_t_sess)[0] == "session" and "s-1" in delivery_mode(_t_sess)[1])
    ck("④c-3 旧 schema `execution=new_session` ⇒ 仍判绿（兼容回滚/旧版 DSH 形态）",
       delivery_mode({"title": "x", "execution": "new_session"})[0] == "new_session")
    ck("④c-4 旧 schema `execution=current` ⇒ 判 `session`（旧判据的告警不许消失）",
       delivery_mode({"title": "x", "execution": "current"})[0] == "session")
    ck("④c-5 `target` 与 `execution` **都没有** ⇒ `unknown`，判词点「schema 变更」"
       "（不再拿 `execution=None` 当唯一理由）",
       delivery_mode({"title": "x"})[0] == "unknown"
       and "schema" in delivery_mode({"title": "x"})[1])
    ck("④c-6 `target.kind` 未识别（将来新增枚举）⇒ `unknown`（fail-closed，不猜）",
       delivery_mode({"title": "x", "_target": {"kind": "frobnicate"}})[0] == "unknown")
    _t_nocwd = {"title": "x", "_target": {"kind": "new"}}
    ck("④c-7 `target.kind=new` 但**不给 cwd** ⇒ 仍判绿、why 明说「cwd 未指定」"
       "（cwd 只作证据：DSH 默认值未查证，不拿它当判据）",
       delivery_mode(_t_nocwd)[0] == "new_session"
       and "cwd 未指定" in delivery_mode(_t_nocwd)[1])
    _t_dev = {"title": "x", "_target": {"kind": "new",
             "create": {"cwd": "E:\\A-data", "agentPreset": "dev"}}}
    ck("④c-8 `target.create.agentPreset=dev` ⇒ 显式绑 dev（绿）",
       card_dev_preset(_t_dev)[0] and "dev" in card_dev_preset(_t_dev)[1])
    ck("④c-9 `target.create` 无 agentPreset ⇒ 判红（默认预设是 staff 时会静默停轮）",
       not card_dev_preset(_t_nocwd)[0])
    # ④c-10/11（2026-12-15 Leader 签）：群卡载体 = 群会话；**负例**=非群会话仍判 session（不许一刀切放行）
    _gid = next(iter(GROUP_SESSION_CARRIERS))
    _t_grp = {"title": "x", "_target": {"kind": "session", "sessionId": _gid}}
    ck("④c-10 群会话（GROUP_SESSION_CARRIERS 登记）⇒ 判 group_session（群载体合法）",
       delivery_mode(_t_grp)[0] == "group_session" and "MagicOS" in delivery_mode(_t_grp)[1])
    ck("④c-11 非群会话写死投回 ⇒ 仍判 session（红）—— 不许因为加了群豁免就把负例也放绿",
       delivery_mode({"title": "x", "_target": {"kind": "session", "sessionId": "session-other"}})[0] == "session")

    # ── ④g **夜间排期 ↔ 登记值**（2026-11-14 加；REQ-20261113-06 复盘）──────────────────
    # 现场（2026-11-13 11:48 起）：02:40 用 `schedule_edit --rrule` 落成 `kind=rrule` +
    # `rrule="DTSTART;TZID=Asia/Shanghai:20261114T024000\nRRULE:FREQ=DAILY"`，记录里
    # **无 `expression`/`time`** ⇒ 旧 ④ 按 cron 精确匹配恒空 ⇒ 每晚假红「未挂载」，连带把
    # derive/ingest 的步 0 判成每轮 FAIL。
    # 三个方向都钉死：缺任务要红 / 不一致要红 / 一致要绿；另加「白天」「读不出」两个负例。
    _g_name = "A-data 夜间运维（02:40 开发轮）"
    _g_rrule = {"title": _g_name, "kind": "rrule", "source": "dsh-schedule",
                "rrule": "DTSTART;TZID=Asia/Shanghai:20261114T024000\nRRULE:FREQ=DAILY"}
    _g_missing = judge_night_schedule([], _g_name, 2 * 60 + 40)
    ck("④g-1 夜间任务**缺失**（按标题）⇒ 判红「未挂载」（存在性不许退化成「有就算过」）",
       bool(_g_missing[0]) and any("未挂载" in f for f in _g_missing[0]))
    _g_drift = judge_night_schedule([_g_rrule], _g_name, 2 * 60 + 10)
    ck("④g-2 实际 02:40（rrule）≠ 登记值 02:10 ⇒ 判红，判词给出「登记值 / 怎么同步」"
       "（= 2026-11-13 那晚的真实形态）",
       bool(_g_drift[0])
       and any("不一致" in f and "02:10" in f and "EXPECT_TASK_SCHEDULE" in f for f in _g_drift[0]))
    _g_ok = judge_night_schedule([_g_rrule], _g_name, 2 * 60 + 40)
    ck("④g-3 实际 02:40 == 登记值 02:40 且落在 01:00~05:00 ⇒ 绿（当前现场）",
       _g_ok[0] == [] and _g_ok[1]["hits"][0]["actual"] == "02:40"
       and _g_ok[1]["hits"][0]["form"] == "rrule")
    _g_day = {"title": _g_name, "kind": "cron", "expression": "40 14 * * *"}
    ck("④g-4 实际被改到白天（14:40，cron）⇒ 判红「越出夜间窗口」（不许白天也判绿）",
       any("越出夜间窗口" in f
           for f in judge_night_schedule([_g_day], _g_name, 2 * 60 + 40)[0]))
    _g_unread = {"title": _g_name, "kind": "at"}
    ck("④g-5 排期**读不出**（kind=at，无 rrule/expression/time）⇒ fail-closed 判红",
       any("读不出" in f
           for f in judge_night_schedule([_g_unread], _g_name, 2 * 60 + 40)[0]))
    ck("④g-6 rrule 不带 FREQ=DAILY（按周）⇒ 读不出，fail-closed 判红（不猜成每日）",
       any("读不出" in f for f in judge_night_schedule(
           [{"title": _g_name, "kind": "rrule",
             "rrule": "DTSTART;TZID=Asia/Shanghai:20261114T024000\nRRULE:FREQ=WEEKLY"}],
           _g_name, 2 * 60 + 40)[0]))
    ck("④g-7 登记值自己越窗（登记成 14:40）⇒ 判红（不许把白天登记成夜间）",
       any("登记值" in f and "越出夜间窗口" in f for f in judge_night_schedule(
           [{"title": _g_name, "kind": "cron", "expression": "40 14 * * *"}],
           _g_name, 14 * 60 + 40)[0]))
    # ④ 时点比对与 ④g 共用 `_expr_minutes`（2026-11-14）：同一时刻的 cron / rrule 必须归一到
    # 同一分钟，否则 ④ 仍会重犯"换个写法就假红"的错。这条一旦红 = 两处解析漂了。
    _n_rrule = task_time_of({"kind": "rrule",
                             "rrule": "DTSTART;TZID=Asia/Shanghai:20261114T030000\nRRULE:FREQ=DAILY"})[0]
    _n_cron = _expr_minutes("0 3 * * *")
    ck("④-归一 同一时刻的 rrule 与 cron 归一成同一分钟（03:00 = 180）—— ④ 与 ④g 解析不许分叉",
       _n_rrule == 180 and _n_cron == 180)
    ck("④-归一2 非「每日固定时刻」的 cron（带星期限制）不归一（返 None ⇒ 走字面量比对）",
       _expr_minutes("10 4 * * 0") is None and _expr_minutes("0 3 * * *") == 180)

    # ── ⑥ 输入面含正本任务书（2026-11-14 加；卡片改薄入口后的口径对齐）──────────────────
    #   病灶（实测）：Lead 把 3 张固定轮卡片改成薄入口 ⇒ prompt 对 ⑩e/⑩f/内容指纹/元数据一致性
    #   全 0 命中 ⇒ ⑥ 报 ⑩e/⑩f 未覆盖。以下四条钉死新口径：
    #   缺文件要红 / 读到就入面 / 靠正本命中（= 现场）/ 三类载体都没写仍红（强度不放宽）。
    import tempfile as _tf6
    _td6 = pathlib.Path(_tf6.mkdtemp(prefix="adata_cover6_"))
    _txt6, _miss6 = prompt_docs_load(_td6, docs=("a.md", "b.md"))
    ck("⑥-1 正本任务书缺失 ⇒ missing 逐个列出、文本为空（fail-closed 有据，不静默当已覆盖）",
       _miss6 == ["a.md", "b.md"] and _txt6 == "")
    (_td6 / "a.md").write_text("⑩e 内容指纹.py\n", encoding="utf-8")
    _txt6, _miss6 = prompt_docs_load(_td6, docs=("a.md",))
    ck("⑥-2 正本文本真的进合并面（读到 ⇒ 含特征串，missing 为空）",
       "内容指纹.py" in _txt6 and _miss6 == [])
    _steps6 = ["①", "⑩e", "⑩f"]
    _scr6 = {"⑩e": {"内容指纹.py"}, "⑩f": {"元数据一致性.py"}}
    ck("⑥-3 卡片薄入口（无 ⑩e/⑩f）但正本点名脚本 ⇒ 判覆盖（= 2026-11-14 现场，旧判据在此假红）",
       uncovered_steps(_steps6, _scr6, "①\n" + _txt6) == ["⑩f"])
    ck("⑥-4 三类载体都没写 ⇒ 仍判未覆盖（加输入面不放宽强度）",
       uncovered_steps(["⑩e"], _scr6, "卡片只说要读正本") == ["⑩e"])

    # ── ⑫ **创建下界**（2026-11-11，DEF-20261111-09）────────────────────────────────
    # 夹具与 `crypto-meta-fresh` 同构：周日 04:10 的周任务；窗口 11-04~11-11 内**唯一**槽位
    # 是 11-08 04:10，而该任务 11-11 15:08 才登记 ⇒ 旧判据把 11-08 当欠账（每晚假红）。
    _wk = {"crypto-meta-fresh": {"id": "crypto-meta-fresh", "enabled": True,
                                 "schedule": {"kind": "cron", "expr": "10 4 * * 0"}}}
    _wk_now = _dt11(2026, 11, 11, 12, 0)
    _f35, _i35 = judge_slot_freshness(
        _wk, {}, _d11(2026, 11, 4), _d11(2026, 11, 11), _wk_now, mech_dir=_nodir,
        created_at={"crypto-meta-fresh": _dt11(2026, 11, 11, 15, 8)})
    ck("⑫ac **创建晚于全部槽位 + 零流水 ⇒ 不判红**（任务诞生前不该有流水）；"
       "且 due=0 / `due_why` 点明创建时间与槽位（不是静默通过）",
       _f35 == [] and _i35["rows"][0]["due"] == 0 and not _i35["rows"][0]["never"]
       and "任务创建于" in (_i35["rows"][0].get("due_why") or "")
       and _i35["rows"][0].get("created") == "2026-11-11 15:08")
    _f36, _i36 = judge_slot_freshness(
        _wk, {}, _d11(2026, 11, 4), _d11(2026, 11, 11), _wk_now, mech_dir=_nodir,
        created_at={"crypto-meta-fresh": _dt11(2026, 11, 1, 0, 0)})
    ck("⑫ad **创建早于槽位 + 零流水 ⇒ 仍判红「从未运行」**（⑫k 语义不放宽；窗口内 1 个槽位）",
       bool(_f36) and any("从未运行" in f for f in _f36)
       and _i36["rows"][0]["never"] is True and _i36["rows"][0]["due"] == 1)
    _f37, _i37 = judge_slot_freshness(
        _wk, {}, _d11(2026, 11, 4), _d11(2026, 11, 11), _wk_now, mech_dir=_nodir)
    ck("⑫ae **取不到创建时间 ⇒ 不过滤、仍判红**（fail-closed；判词注明「创建时间不可判定」）",
       bool(_f37) and any("从未运行" in f for f in _f37)
       and any("创建时间不可判定" in f for f in _f37))
    _f38, _i38 = judge_slot_freshness(
        _wk, {}, _d11(2026, 11, 5), _d11(2026, 11, 7), _wk_now, mech_dir=_nodir)
    ck("⑫af 窗口内**本来就没有**该类槽位（周四~周六无周日）⇒ 不判「从未运行」，due_why 点周语义",
       _f38 == [] and _i38["rows"][0]["due"] == 0
       and "本来没有" in (_i38["rows"][0].get("due_why") or ""))
    _f39, _i39 = judge_slot_freshness(
        _wk, {"crypto-meta-fresh": [_dt11(2026, 10, 4, 4, 10)]},
        _d11(2026, 11, 5), _d11(2026, 11, 7), _wk_now, mech_dir=_nodir)
    ck("⑫ag 有流水 + 窗口内 0 个到期槽位 ⇒ 无欠账（不红）；行里带 due_why（人读能解释）",
       _f39 == [] and _i39["rows"][0]["due"] == 0
       and (_i39["rows"][0].get("due_why") or "") != "")
    ck("⑫ah `task_created_at` 认 `createdAt`（ISO / epoch-ms）与 `addedAt`；"
       "取不到 ⇒ None（None ≠ 很久以前 ⇒ judge 侧不过滤、保持判红）",
       task_created_at("t1", tasks={"t1": {"createdAt": "2026-11-11T15:08:31+08:00"}})
       == _dt11(2026, 11, 11, 15, 8, 31)
       and task_created_at("t2", tasks={"t2": {"createdAt": 1794386989395}})
       == _dt11(2026, 11, 11, 16, 49, 49, 395000)
       and task_created_at("t3", tasks={"t3": {"addedAt": "2026-11-10T08:00:00Z"}})
       == _dt11(2026, 11, 10, 16, 0, 0)
       and task_created_at("t4", tasks={"t4": {}}) is None)

    # ── ㉛ 任务定义 ↔ 引擎内存一致（reload 检查，2026-11-19 加）────────────────────────
    #    病灶：`tasks.json` 改了但引擎没 reload ⇒ 内存里还是旧定义 ⇒ 到点静默不跑
    #    （2026-11-19 `crypto-archive-1400`：文件 15 条 / 内存 14 条）。
    _rlog = ("2026-11-19 11:53:17 +08:00 [info] 任务定义装载完成：15 条（E:\\A-data\\apps\\dsh_data_daily\\tasks.json）\n"
             "2026-11-19 12:00:00 +08:00 [info] crypto-archive-1400: 完成（status=success rc=0）\n")
    _mt_ok = _dt11(2026, 11, 19, 11, 38, 7)          # mtime 早于装载 ⇒ 已 reload
    _mt_bad = _dt11(2026, 11, 19, 11, 58, 0)         # mtime 晚于装载 ⇒ 改过没 reload
    _ok31a, _why31a, _det31a = judge_tasks_reload(_mt_ok, 15, _rlog)
    ck("㉛a reload 之后（装载 11:53:17 / 15 条，mtime 11:38:07）⇒ **绿**（反向控制：判据不是恒红）",
       _ok31a is True and _det31a.get("last_load_n") == 15
       and _det31a.get("last_load_at") == "2026-11-19 11:53:17")
    _ok31b, _why31b, _det31b = judge_tasks_reload(_mt_bad, 15, _rlog)
    ck("㉛b 文件 mtime(11:58) **晚于**装载(11:53) ⇒ 判红且点明「没 reload」"
       "（负例化身：把 `mt > t_load` 写成 `mt < t_load` ⇒ 本项与 ㉛a 同时红）",
       _ok31b is False and "没 reload" in _why31b and _det31b.get("why") == "mtime_after_load")
    _ok31c, _why31c, _det31c = judge_tasks_reload(_mt_ok, 16, _rlog)
    ck("㉛c 条数不符（内存 15 / 文件 16）⇒ 判红并同时点出两个条数",
       _ok31c is False and "15" in _why31c and "16" in _why31c
       and _det31c.get("why") == "count_mismatch")
    _ok31d, _why31d, _det31d = judge_tasks_reload(_mt_ok, 15, "2026-11-19 09:00:00 +08:00 [info] pools: 完成（rc=0）\n")
    ck("㉛d 日志里**没有**装载记录 ⇒ 判红（fail-closed；不许「没记录就算过」）",
       _ok31d is False and _det31d.get("why") == "no_load_record")
    _rlog2 = ("2026-11-19 09:00:00 +08:00 [info] 任务定义装载完成：14 条（x）\n"
              "2026-11-19 11:53:17 +08:00 [info] 任务定义装载完成：15 条（x）\n")
    _ok31e, _why31e, _det31e = judge_tasks_reload(_mt_ok, 15, _rlog2)
    ck("㉛e 取**最后一条**装载记录（旧 14 条 09:00 / 新 15 条 11:53）⇒ 绿"
       "（负例化身：改成取第一条 ⇒ 本项与 ㉛c 同时红）",
       _ok31e is True and _det31e.get("last_load_n") == 15
       and _det31e.get("last_load_at") == "2026-11-19 11:53:17")
    ck("㉛f mtime 取不到（`tasks.json` 不存在）⇒ 判红（fail-closed）",
       judge_tasks_reload(None, 15, _rlog)[0] is False)
    # ㉜ 探测失败留痕（只报 WARN、绝不 FAIL）—— 负例化身：①把 `alerts` 里的 kind 改回别的名字
    #    ⇒ ㉜a 红（探不出来）；②把 `judge_probe_failed` 的 `ok` 改成 `not hits` ⇒ ㉜c 红
    #    （那就变成 FAIL 语义，会把一次侦测抖动卡成整条链红 —— 正是 Lead 明确不许的）。
    import tempfile as _tf32                                          # noqa: PLC0415
    import datetime as _dt32                                          # noqa: PLC0415
    with _tf32.TemporaryDirectory() as _td32:
        _d32 = pathlib.Path(_td32)
        (_d32 / "机械_crypto_20261119-130400.json").write_text(json.dumps(
            {"schema": 1, "verdict": "FAIL", "alerts": [{
                "kind": "probe_failed", "phase": "crypto", "code": "UnboundLocalError", "rc": 1,
                "cmd": "加密归档源.py --datasets metrics,funding,mark_price --dry-run --json",
                "stderr_last": "UnboundLocalError: cannot access local variable '_t0'",
                "detail": "探测失败（rc=1，stdout 无 envelope；stderr 末行=UnboundLocalError…）",
                "ts": "2026-11-19T13:04:00"}]}, ensure_ascii=False), encoding="utf-8")
        _pf32 = judge_probe_failed(_d32, hours=24 * 365 * 5)
        _pf32b = judge_probe_failed(_d32, hours=0, now=_dt32.datetime(2099, 1, 1))
        (_d32 / "机械_crypto_20261119-140400.json").write_text(json.dumps(
            {"schema": 1, "verdict": "PASS", "alerts": []}, ensure_ascii=False), encoding="utf-8")
        _pf32c = judge_probe_failed(_d32, hours=24 * 365 * 5)
    ck("㉜a 台账 `alerts[kind=probe_failed]` ⇒ 探得出来（带 code/rc/cmd/stderr 末行）",
        len(_pf32["hits"]) == 1 and _pf32["hits"][0].get("code") == "UnboundLocalError"
        and _pf32["hits"][0].get("rc") == 1 and "_t0" in _pf32["hits"][0].get("stderr_last", ""))
    ck("㉜b 窗口外 ⇒ 不算；新台账 alerts 为空 ⇒ 不额外多报（只认有 probe_failed 的那份）",
        _pf32b["hits"] == [] and len(_pf32c["hits"]) == 1
        and _pf32c["hits"][0].get("ledger") == "机械_crypto_20261119-130400.json")
    ck("㉜c 只报警不判红（`ok` 恒真 —— 探测失败是 fail-open 后的 WARN，不是 FAIL）",
        _pf32["ok"] is True and _pf32["checked"] >= 1)

    # ㉝ 同域相位饿死（2026-11-19 Lead 派）：㉝a 静态槽位契约 + ㉝b 运行期 starvation。
    #    负例化身：①槽位挪 15:00 ⇒ ㉝a③红；②catchUp 回 once ⇒ ㉝a①红；③删 --wait-writers ⇒ ㉝a②红；
    #              ④同域 busy 台账 ⇒ ㉝b 命中；⑤blocker 改 futures（跨域）⇒ 不命中；⑥started 早于 SINCE ⇒ 不计。
    #    ⚠️ 落盘一律**在调用点**用 `(沙箱目录 / 名).write_text(...)`：`自检覆盖` 判据只沿"直接赋值"
    #       传播 mkdtemp 沙箱变量，**跟不到参数传入**（参数传 path 会被判成"会写生产状态文件"）。
    def _mk_tasks(cron: str, catchup: str, ww) -> dict:              # 只造 dict，不写盘
        return {"schema": 1, "tasks": [
            {"id": "crypto-batch", "schedule": {"kind": "cron", "expr": "30 8 * * *"},
             "command": {"exe": "x", "args": ["m.py", "--phase", "cryptobatch"]}},
            {"id": "crypto-retry-1515", "schedule": {"kind": "cron", "expr": "15 15 * * *"},
             "command": {"exe": "x", "args": ["m.py", "--phase", "crypto"]}},
            {"id": "crypto-archive-1400", "schedule": {"kind": "cron", "expr": cron},
             "catchUp": catchup,
             "command": {"exe": "x", "args": ["m.py", "--phase", "cryptoarchive"]
                         + (["--wait-writers", str(ww)] if ww is not None else [])}}]}

    import tempfile as _tf33                                             # noqa: PLC0415
    _d33 = pathlib.Path(_tf33.mkdtemp(prefix="dt33_"))
    (_d33 / "good.json").write_text(json.dumps(_mk_tasks("0 13 * * *", "skip", 300),
                                               ensure_ascii=False), encoding="utf-8")
    _ok33, _why33, _det33 = judge_archive_slot(_d33 / "good.json")
    ck("㉝a 真形态（13:00 / catchUp=skip / --wait-writers 300）⇒ 绿（最坏 62 分钟 < 135 分钟）",
       _ok33 and (_det33.get("worst_min") or 0) < (_det33.get("gap_min") or 0))
    (_d33 / "c14.json").write_text(json.dumps(_mk_tasks("0 14 * * *", "skip", 300),
                                              ensure_ascii=False), encoding="utf-8")
    _c14 = judge_archive_slot(_d33 / "c14.json")
    ck("㉝a 14:00 + skip + 300 ⇒ **仍绿**（最坏 62min < 75min；判据按最坏墙钟算，不拍死 60 分钟）",
       _c14[0] and (_c14[2].get("gap_min") or 0) == 75)
    (_d33 / "c15.json").write_text(json.dumps(_mk_tasks("0 15 * * *", "skip", 300),
                                              ensure_ascii=False), encoding="utf-8")
    _c15 = judge_archive_slot(_d33 / "c15.json")
    ck("㉝a 槽位挪到 15:00（距 15:15 只 15 分钟）⇒ 红（最坏 62min ≥ 15min，会撞）",
       (not _c15[0]) and "最坏墙钟" in _c15[1])
    (_d33 / "once.json").write_text(json.dumps(_mk_tasks("0 13 * * *", "once", 300),
                                               ensure_ascii=False), encoding="utf-8")
    _bad33b = judge_archive_slot(_d33 / "once.json")
    ck("㉝a `catchUp=once` ⇒ 红（非 0 退出会被重跑整天，实测当天重跑 5 次）",
       (not _bad33b[0]) and "catchUp" in _bad33b[1])
    (_d33 / "noww.json").write_text(json.dumps(_mk_tasks("0 13 * * *", "skip", None),
                                               ensure_ascii=False), encoding="utf-8")
    _bad33c = judge_archive_slot(_d33 / "noww.json")
    ck("㉝a 缺 `--wait-writers` ⇒ 红（拿不到锁会一直等进别人的槽）",
       (not _bad33c[0]) and "wait-writers" in _bad33c[1])
    (_d33 / "ww900.json").write_text(json.dumps(_mk_tasks("0 13 * * *", "skip", 900),
                                                ensure_ascii=False), encoding="utf-8")
    _bad33d = judge_archive_slot(_d33 / "ww900.json")
    ck("㉝a `--wait-writers 900` > 600 ⇒ 红", (not _bad33d[0]) and "600" in _bad33d[1])

    # ㉝c cryptofact 槽位契约（2026-12-23，WAIT-20261222-01）：现排期 10:40 → 下一同域 14:00 = 200 分钟
    #     > 最坏 152 分钟 ⇒ 绿；**把 crypto-retry-1115（11:15）加回 ⇒ 35 分钟 ⇒ 红**（负例）。
    def _mk_tasks_fact(retry1115: bool) -> dict:                     # 只造 dict，不写盘
        ts = [
            {"id": "crypto-batch", "schedule": {"kind": "cron", "expr": "30 8 * * *"},
             "command": {"exe": "x", "args": ["m.py", "--phase", "cryptobatch"]}},
            {"id": "crypto-fact", "schedule": {"kind": "cron", "expr": "40 10 * * *"},
             "command": {"exe": "x", "args": ["m.py", "--phase", "cryptofact"]}},
            {"id": "crypto-archive-1400", "schedule": {"kind": "cron", "expr": "0 14 * * *"},
             "command": {"exe": "x", "args": ["m.py", "--phase", "cryptoarchive"]}},
            {"id": "crypto-retry-1515", "schedule": {"kind": "cron", "expr": "15 15 * * *"},
             "command": {"exe": "x", "args": ["m.py", "--phase", "crypto"]}},
        ]
        if retry1115:
            ts.append({"id": "crypto-retry-1115", "schedule": {"kind": "cron", "expr": "15 11 * * *"},
                       "command": {"exe": "x", "args": ["m.py", "--phase", "crypto"]}})
        return {"schema": 1, "tasks": ts}
    (_d33 / "fact_ok.json").write_text(json.dumps(_mk_tasks_fact(False), ensure_ascii=False), encoding="utf-8")
    _fok = judge_fact_slot(_d33 / "fact_ok.json")
    ck("㉝c 现排期（10:40 fact，下一同域 14:00 = 200 分钟 > 最坏 152 分钟）⇒ 绿",
       _fok[0] and (_fok[2].get("gap_min") or 0) == 200)
    (_d33 / "fact_bad.json").write_text(json.dumps(_mk_tasks_fact(True), ensure_ascii=False), encoding="utf-8")
    _fbad = judge_fact_slot(_d33 / "fact_bad.json")
    ck("㉝c **保留 crypto-retry-1115（11:15）⇒ 红**（间隔 35 分钟 < 最坏 152 分钟）⇒ 负例",
       (not _fbad[0]) and "最坏墙钟" in _fbad[1])

    for _nm, _st, _ph, _bl in (
            ("机械_crypto_20261119-200000_busy.json", "2026-11-19T20:00:00",
             "crypto", "写锁[global]：cryptoarchive(pid=1)"),
            ("机械_crypto_20261119-200100_busy.json", "2026-11-19T20:01:00",
             "crypto", "写锁[global]：futures(pid=2)"),
            ("机械_crypto_20261119-120000_busy.json", "2026-11-19T12:00:00",
             "crypto", "写锁[global]：cryptoarchive(pid=3)")):
        (_d33 / _nm).write_text(json.dumps(
            {"schema": 2, "verdict": "SKIP(busy)", "started": _st, "phase": _ph,
             "elapsed_s": 261.3, "why": f"外部写方：{_bl}",
             "starved": {"phase": _ph, "kind": "busy_timeout", "waited_s": 261.3,
                         "yielded_s": 0.0, "wait_budget_s": 240, "blocker_pid": 28528,
                         "blocker_phase": _bl, "pending": ["b5", "b5b"]}},
            ensure_ascii=False), encoding="utf-8")
    _ss33 = judge_same_domain_starvation(_d33, since="2026-11-19 19:30")
    ck("㉝b 同域饥饿（crypto 被 cryptoarchive 挡、且晚于 SINCE）⇒ 命中 1 条",
       len(_ss33["hits"]) == 1 and _ss33["hits"][0]["phase"] == "crypto"
       and "cryptoarchive" in _ss33["hits"][0]["blocker"])
    ck("㉝b 跨域（被 futures 挡）不算、SINCE 之前的老账不算 ⇒ 不额外多报",
       all("futures" not in h["blocker"] for h in _ss33["hits"])
       and all(h["ts"] >= "2026-11-19T19:30" for h in _ss33["hits"]))
    _ss33_all = judge_same_domain_starvation(_d33, since="2000-01-01 00:00")
    ck("㉝b `since` 放到 2000 年 ⇒ 老账也照报（证明 SINCE 是唯一的分界，不是硬编码过滤）",
       len(_ss33_all["hits"]) == 2)
    ck("㉝b 默认 SINCE 已随 2026-12-23 整改前移（11-19 夹具旧账不再计入）⇒ 0 条",
       judge_same_domain_starvation(_d33)["hits"] == [])
    (_d33 / "机械_crypto_20261223-040000_busy.json").write_text(json.dumps(
        {"schema": 2, "verdict": "SKIP(busy)", "started": "2026-12-23T04:00:00", "phase": "crypto",
         "elapsed_s": 261.3, "why": "外部写方：写锁[global]：cryptoarchive(pid=4)",
         "starved": {"phase": "crypto", "kind": "busy_timeout", "waited_s": 261.3,
                     "yielded_s": 0.0, "wait_budget_s": 240, "blocker_pid": 4,
                     "blocker_phase": "写锁[global]：cryptoarchive(pid=4)", "pending": ["b5", "b5b"]}},
        ensure_ascii=False), encoding="utf-8")
    ck("㉝b 整改后新发生的同域饥饿（2026-12-23T04:00）仍判红 ⇒ 负例",
       len(judge_same_domain_starvation(_d33)["hits"]) == 1)
    import shutil as _sh33                                               # noqa: PLC0415
    _sh33.rmtree(_d33, ignore_errors=True)

    print(f"\n判据自检 {'全部通过' if ok else '有失败'}（{n} 例）")
    return 0 if ok else 1


#: 2026-11-19 时间表整改（archive 14:00 → 13:00、catchUp=skip、`--wait-writers 300`）之前的历史饥饿不计。
#: 🔴 2026-12-23（WAIT-20261222-01）：cryptofact 10:40 → crypto-retry-1115 11:15 是**结构性冲突**
#: （cryptofact 最坏 150 分钟 → 13:10；重试 11:15 距它只 35 分钟）⇒ 12-21/12-22 两次同域饥饿
#: （cryptofact 被 crypto 挡 615s ⇒ rc=3）。整改 = 删 11:15 重试槽（tasks.json 18→17 条），只留 15:15。
#: 两条旧 yield 台账仍在盘上（未删未改）；锚点自整改起重新起算：此后再有同域饥饿才判红。
STARVATION_SINCE = "2026-12-23 03:00"

#: 相位 → 写锁域（同一域的两个相位争**同一把** crypto/ashare 写锁 ⇒ 才有"互相饿死"这回事）。
_PHASE_DOMAIN = {
    "crypto": "crypto", "cryptobatch": "crypto", "cryptoarchive": "crypto", "cryptonight": "crypto",
    "ingest": "ashare", "derive": "ashare", "main": "ashare", "pools": "ashare",
    "futures": "fut", "research": "rep", "rawbackfill": "raw",
}


def _phase_of_args(args) -> str:
    """从 argv 里取 `--phase <p>`（取不到 ⇒ 空串）。"""
    a = [str(x) for x in (args or [])]
    for i, x in enumerate(a):
        if x == "--phase" and i + 1 < len(a):
            return a[i + 1]
    return ""


def _domain(phase_or_label: str) -> str:
    """`crypto` / `写锁[global]：cryptoarchive` 两种写法都要归到同一域。"""
    s = str(phase_or_label or "")
    for p in sorted(_PHASE_DOMAIN, key=len, reverse=True):
        if p in s:
            return _PHASE_DOMAIN[p]
    return ""


def _cron_hm(expr: str):
    """`0 13 * * *` → `(13, 0)`；非「分 时 * * *」形状 ⇒ None（静态判据只认整点分钟槽）。"""
    parts = str(expr or "").split()
    if len(parts) < 2:
        return None
    try:
        return int(parts[1]), int(parts[0])
    except ValueError:
        return None


def judge_archive_slot(tasks_file=None, *, step_sum_s: int = 3300,
                       margin_s: int = 120):
    """㉝a **静态**：`cryptoarchive` 的最坏墙钟必须**完全落在**下一个同域槽位之前，且不许自动重跑。

    病灶（2026-11-19）：archive 14:00 起、`catchUp=once` 又因非 0 退出被重跑 5 次
    （14:00/14:27/15:07/15:50/16:18），15:07 那轮跑到 15:19:33 ⇒ `crypto-retry-1515` 15:15
    等锁 261.3s > 预算 240s ⇒ **rc=3、一步没跑**（`机械_crypto_20261119-151929_busy.json`）。

    判据（三条都要）：
      ① `catchUp == "skip"` —— 非 0 退出别自动重跑整天（今天就是这样重跑 5 次）；
      ② argv 带 `--wait-writers` 且 ≤ 600 —— 拿不到锁要及时退，别挂着等进别人的槽；
      ③ **最坏墙钟** = `--wait-writers` + 该相位步超时之和（缺省 3,300s = b5 1,900 + b5b 700
         + b6 700，与 `_crypto_archive_steps()` 同源）+ 余量 `margin_s`，必须 **< 到下一个同域
         cron 槽位的间隔**。算得出来才算"错开"，不算就 fail-closed 判红。
    负例化身：`catchUp` 改回 `once` ⇒ ① 红；删 `--wait-writers` ⇒ ② 红；槽位挪到 15:00
    （距 15:15 只有 15 分钟）⇒ ③ 红。**14:00 + skip + 300 其实是安全的**（60min < 75min），
    所以"槽位回 14:00"不该判红 —— 判据按最坏墙钟算，不拍脑袋定死 60 分钟。
    """
    p = pathlib.Path(tasks_file or SCHED_TASKS_JSON)
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:                                            # noqa: BLE001
        return False, f"读不到 tasks.json（{type(e).__name__}: {e}）⇒ fail-closed", {}
    tasks = doc.get("tasks") if isinstance(doc, dict) else doc
    tasks = list(tasks or [])
    arc = None
    for t in tasks:
        if _phase_of_args((t.get("command") or {}).get("args")) == "cryptoarchive":
            arc = t
            break
    if arc is None:
        return False, "tasks.json 里没有 `--phase cryptoarchive` 的任务（拆相位被撤？）", {}
    args = [str(x) for x in ((arc.get("command") or {}).get("args") or [])]
    cu = str(arc.get("catchUp") or "")
    ww = None
    for i, x in enumerate(args):
        if x == "--wait-writers" and i + 1 < len(args):
            try:
                ww = int(args[i + 1])
            except ValueError:
                ww = None
    hm = _cron_hm((arc.get("schedule") or {}).get("expr") or "")
    detail = {"task": arc.get("id"), "catchUp": cu, "wait_writers": ww,
              "cron": (arc.get("schedule") or {}).get("expr"), "gap_min": None,
              "next_slot": None, "worst_min": None}
    if hm is None:
        return False, f"archive 的 cron 不是「分 时 * * *」形状（{detail['cron']}）⇒ 判不了槽位", detail
    if cu != "skip":
        return False, f"archive `catchUp={cu!r}` —— 必须是 `skip`（非 0 退出不许自动重跑整天）", detail
    if ww is None or ww > 600:
        return False, (f"archive `--wait-writers` = {ww} —— 必须 ≤ 600s"
                       "（拿不到锁要及时退，别挂着等进别人的槽）"), detail
    start = hm[0] * 60 + hm[1]
    best = None
    for t in tasks:
        ph = _phase_of_args((t.get("command") or {}).get("args"))
        if _domain(ph) != "crypto" or t is arc:
            continue
        h2 = _cron_hm((t.get("schedule") or {}).get("expr") or "")
        if h2 is None:
            continue
        gap = (h2[0] * 60 + h2[1] - start) % 1440
        if gap == 0:
            continue
        if best is None or gap < best[0]:
            best = (gap, t.get("id"), (t.get("schedule") or {}).get("expr"))
    if best is None:
        return False, "找不到同域（crypto）其它 cron 任务 ⇒ 判不了撞槽风险（fail-closed）", detail
    need_s = int(ww) + int(step_sum_s) + int(margin_s)
    detail.update(gap_min=best[0], next_slot=best[1], worst_min=round(need_s / 60.0, 1))
    if need_s >= best[0] * 60:
        return False, (f"archive 槽位 {hm[0]:02d}:{hm[1]:02d} 的**最坏墙钟** {need_s / 60.0:.0f} 分钟"
                       f"（等锁 {ww}s + 步超时和 {step_sum_s}s + 余量 {margin_s}s）≥ 到下一个同域槽位 "
                       f"`{best[1]}`（{best[2]}）的间隔 {best[0]} 分钟 —— 最坏情况会撞上，"
                       "届时低优先级相位会被饿死（实测 2026-11-19 rc=3）"), detail
    return True, (f"archive {hm[0]:02d}:{hm[1]:02d}｜catchUp=skip｜--wait-writers {ww}s｜"
                  f"最坏 {need_s / 60.0:.0f} 分钟 < 到 `{best[1]}` 的 {best[0]} 分钟"), detail


def judge_fact_slot(tasks_file=None, *, wait_s: int = 2400, step_sum_s: int = 6600,
                    margin_s: int = 120):
    """㉝c **静态**（2026-12-23，WAIT-20261222-01）：`cryptofact` 的最坏墙钟必须**完全落在**下一同域槽位之前。

    病灶（2026-12-21/22）：`cryptofact` 10:40 起（最坏 = 等待 2400s + 步超时 6600s = 9000s = 150 分钟
    → 13:10）撞 11:15 的 `crypto-retry-1115`（间隔 35 分钟）⇒ 让路预算 600s 用尽 ⇒ rc=3、同域饥饿 2 次。
    修法 = 删 11:15 重试槽（只留 15:15）；本判据钉死：最坏墙钟 < 到下一同域 cron 槽位的间隔。
    负例化身：把 `crypto-retry-1115`（11:15）加回 tasks.json ⇒ 间隔 35 分钟 < 152 分钟 ⇒ 红。
    """
    p = pathlib.Path(tasks_file or SCHED_TASKS_JSON)
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:                                            # noqa: BLE001
        return False, f"读不到 tasks.json（{type(e).__name__}: {e}）⇒ fail-closed", {}
    tasks = doc.get("tasks") if isinstance(doc, dict) else doc
    tasks = list(tasks or [])
    me = None
    for t in tasks:
        if _phase_of_args((t.get("command") or {}).get("args")) == "cryptofact":
            me = t
            break
    if me is None:
        return False, "tasks.json 里没有 `--phase cryptofact` 的任务（拆相位被撤？）", {}
    hm = _cron_hm((me.get("schedule") or {}).get("expr") or "")
    if hm is None:
        return False, (f"cryptofact 的 cron 不是「分 时 * * *」形状"
                       f"（{(me.get('schedule') or {}).get('expr')}）⇒ 判不了槽位"), {}
    start = hm[0] * 60 + hm[1]
    best = None
    for t in tasks:
        if t is me:
            continue
        ph = _phase_of_args((t.get("command") or {}).get("args"))
        if _domain(ph) != "crypto":
            continue
        h2 = _cron_hm((t.get("schedule") or {}).get("expr") or "")
        if h2 is None:
            continue
        gap = (h2[0] * 60 + h2[1] - start) % 1440
        if gap == 0:
            continue
        if best is None or gap < best[0]:
            best = (gap, t.get("id"), (t.get("schedule") or {}).get("expr"))
    detail = {"task": me.get("id"), "cron": (me.get("schedule") or {}).get("expr"),
              "gap_min": None, "next_slot": None, "worst_min": None}
    if best is None:
        return False, "找不到同域（crypto）其它 cron 任务 ⇒ 判不了撞槽风险（fail-closed）", detail
    need_s = int(wait_s) + int(step_sum_s) + int(margin_s)
    detail.update(gap_min=best[0], next_slot=best[1], worst_min=round(need_s / 60.0, 1))
    if need_s >= best[0] * 60:
        return False, (f"cryptofact 槽位 {hm[0]:02d}:{hm[1]:02d} 的**最坏墙钟** {need_s / 60.0:.0f} 分钟"
                       f"（等锁 {wait_s}s + 步超时和 {step_sum_s}s + 余量 {margin_s}s）≥ 到下一个同域槽位 "
                       f"`{best[1]}`（{best[2]}）的间隔 {best[0]} 分钟 —— 最坏情况会撞上（2026-12-21/22 实测 rc=3）"), detail
    return True, (f"cryptofact {hm[0]:02d}:{hm[1]:02d}｜最坏 {need_s / 60.0:.0f} 分钟 < 到 "
                  f"`{best[1]}` 的 {best[0]} 分钟"), detail


def judge_same_domain_starvation(ledger_dir=None, *, since: str = STARVATION_SINCE,
                                 scan: int = 400) -> dict:
    """㉝b **运行期**：近 `scan` 份台账里被**同域**相位饿死（rc=3/busy）的轮次 ⇒ 调用方判红。

    读 `机械_*_busy.json` / `机械_*_yield.json` 的 `starved`（`phase` + `blocker_phase` +
    `wait_budget_s` + `waited_s`）；域分类见 `_PHASE_DOMAIN`。`since` 之前的历史饥饿不计
    （那是 2026-11-19 时间表整改前的已修病灶）。返回 `{"hits": [...], "checked": n, "since": ...}`。
    """
    import datetime as _dtm                                          # noqa: PLC0415
    d = pathlib.Path(ledger_dir or MECH_LEDGER_DIR)
    try:
        cut = _dtm.datetime.fromisoformat(str(since))
    except ValueError:
        cut = _dtm.datetime(2000, 1, 1)
    hits: list[dict] = []
    checked = 0
    if d.exists():
        files = sorted(list(d.glob("机械_*_busy.json")) + list(d.glob("机械_*_yield.json")),
                       reverse=True)[:max(1, int(scan))]
        for p in files:
            try:
                doc = json.loads(p.read_text(encoding="utf-8", errors="replace"))
            except Exception:                                        # noqa: BLE001
                continue
            checked += 1
            st = doc.get("starved") or {}
            if not st:
                continue
            try:
                ts = _dtm.datetime.fromisoformat(str(doc.get("started") or ""))
            except ValueError:
                ts = _dtm.datetime.fromtimestamp(p.stat().st_mtime)
            if ts < cut:
                continue
            ph = str(st.get("phase") or doc.get("phase") or "")
            bl = str(st.get("blocker_phase") or "")
            if ph and bl and _domain(ph) and _domain(ph) == _domain(bl):
                hits.append({"ledger": p.name, "ts": ts.isoformat(timespec="seconds"),
                             "phase": ph, "blocker": bl,
                             "waited_s": st.get("waited_s"), "budget_s": st.get("wait_budget_s"),
                             "pending": (st.get("pending") or [])[:6]})
    hits.sort(key=lambda h: h["ts"])
    return {"hits": hits, "checked": checked, "since": since}


def judge_probe_failed(ledger_dir=None, *, hours: int = 24, scan: int = 40,
                       now=None) -> dict:
    """㉜ 的取数本体：读最近 `scan` 份编排器台账的 `alerts`，找回 `hours` 内的 `probe_failed`。

    **只报 WARN、绝不 FAIL**（2026-11-19，Lead 拍）：探测失败已被 fail-open 兜住、链条照跑；
    判 FAIL 会让"一次侦测抖动"卡死整条日更。但必须看得见 —— 2026-11-19 `加密归档源.py` 被打坏
    一整天，闸门只打一行「探测失败 ⇒ 按 fail-open 照跑」，当天 b5/b5b 全崩、无人报警。
    返回 `{"ok": True, "checked": <读到的台账份数>, "hours": N, "hits": [...]}`（`ok` 恒真：只报警不判红）。
    """
    import datetime as _dtm                                          # noqa: PLC0415
    d = pathlib.Path(ledger_dir or MECH_LEDGER_DIR)
    cut = (now or _dtm.datetime.now()) - _dtm.timedelta(hours=int(hours))
    hits: list[dict] = []
    files = 0
    if d.exists():
        for p in sorted(d.glob("机械_*.json"), reverse=True)[:max(1, int(scan))]:
            try:
                doc = json.loads(p.read_text(encoding="utf-8", errors="replace"))
            except Exception:                                        # noqa: BLE001
                continue
            files += 1
            for a in (doc.get("alerts") or []):
                if str((a or {}).get("kind") or "") != "probe_failed":
                    continue
                try:
                    ts = _dtm.datetime.fromisoformat(str(a.get("ts") or ""))
                except Exception:                                    # noqa: BLE001
                    ts = _dtm.datetime.fromtimestamp(p.stat().st_mtime)
                if ts >= cut:
                    hits.append({"ledger": p.name, "ts": ts.isoformat(timespec="seconds"),
                                 "code": a.get("code") or "", "rc": a.get("rc"),
                                 "cmd": a.get("cmd") or "",
                                 "stderr_last": a.get("stderr_last") or "",
                                 "detail": a.get("detail") or ""})
    return {"ok": True, "checked": files, "hours": int(hours), "hits": hits}


def main() -> int:
    if "--self-test" in sys.argv:
        return self_test()
    as_json = "--json" in sys.argv
    fails: list[str] = []
    warns: list[str] = []
    info: dict = {}

    # ① 脚本/文档
    miss = [f for f in STEP_SCRIPTS + STEP_DOCS if not (ROOT / f).exists()]
    if miss:
        fails.append("① 缺失脚本/文档 %d 个：%s" % (len(miss), "; ".join(miss)))
    info["n_scripts_checked"] = len(STEP_SCRIPTS) + len(STEP_DOCS)
    info["missing"] = miss

    # ② md_tools 子命令
    bad = []
    for a in EXE_SUBCMDS:
        if not EXE.exists():
            bad.append("md_tools.exe 不存在（先 build.py build --release）")
            break
        rc, _ = _run([str(EXE)] + a)
        if rc != 0:
            bad.append("md_tools " + " ".join(a) + " rc=%d" % rc)
    if bad:
        fails.append("② 子命令不可用：" + "; ".join(bad))

    # ③ run_all 旗标
    rc, txt = _run([str(PY), str(ROOT / r"scripts\v2\质检\run_all.py"), "--help"])
    for flag in ("--only", "--no-archive"):
        if flag not in txt:
            fails.append("③ run_all.py 不支持 %s" % flag)

    # ④ 自动化任务在挂 —— **两个来源合并核**（2026-10-19 老板令）
    #
    # 🔴 为什么改成两个来源：老板 2026-10-19 定「**不要把这个自动化任务注册成 DSH 本身的
    #    自动化任务，把它注册成任务看板里的定时任务**」⇒ 每日质检(23:00)与每日复盘(03:00)
    #    已迁到 `~/.dsh/task-board/ledger-v2.json`（`tasks[].schedule`），DSH 自带的
    #    `schedule.json` 已清空（连同一条过期的 S4U 验证残留）。
    #    ⚠️ **只核旧来源 = 判据与实际脱节**：任务明明在看板里跑着，体检却报"未挂载"（假红）；
    #    反过来更危险 —— 只核旧来源而旧来源**恰好还有残留**时，看板卡被删了也不报（假绿）。
    #    ⇒ 两个来源**都读、合并成一个列表**，再按 EXPECT_TASKS 逐个匹配；**两处都空 ⇒ 判红**。
    tasks: list[dict] = []
    _src_notes: list[str] = []
    # (a) 旧机制：DSH schedule store
    if SCHED.exists():
        try:
            doc = json.loads(SCHED.read_text(encoding="utf-8"))
            # 🔴 2026-11-11：**不能只摊平 `record`** —— 投递模式（`target`）在**外层**任务对象上，
            #    只取 record 会把它丢掉 ⇒ ④c 读不到任何模式信息（旧版就是这么每晚假红的，见
            #    `delivery_mode` 的 docstring）。这里把 `target` / 调度器 id 一起带下去。
            _old = []
            for _tid, v in (doc.get("tables", {}).get("tasks", {}) or {}).items():
                _rec = dict(v.get("record") or {})
                _rec["_source"] = "dsh-schedule"
                _rec["_sched_id"] = _tid
                if isinstance(v.get("target"), dict):
                    _rec["_target"] = dict(v.get("target") or {})
                if v.get("execution") is not None:      # 旧 schema 兼容（`delivery_mode` 第二顺位）
                    _rec.setdefault("execution", v.get("execution"))
                _old.append(_rec)
            tasks += _old
            _src_notes.append("DSH schedule %d 个" % len(_old))
        except Exception as e:  # noqa: BLE001
            fails.append("④ DSH 任务存储解析失败：%s" % e)
    else:
        _src_notes.append("DSH schedule 不存在")
    # (b) 新机制：**任务看板**（`~/.dsh/task-board/ledger-v2.json`）—— 只取 `schedule.enabled` 的卡
    if BOARD.exists():
        try:
            bdoc = json.loads(BOARD.read_text(encoding="utf-8"))
            _cards = []
            for t in (bdoc.get("tasks") or []):
                sch = t.get("schedule") or {}
                if not sch.get("enabled"):
                    continue
                _cards.append({
                    "title": t.get("title"),
                    "expression": sch.get("cron"),
                    "timeZone": sch.get("timeZone") or "Asia/Shanghai",
                    "scheduledAt": sch.get("nextRunAt"),
                    "prompt": t.get("prompt", ""),
                    "tags": [(tg.get("name"), tg.get("promptPrefix"))
                             for tg in (t.get("tags") or [])],
                    "_source": "task-board",
                })
            tasks += _cards
            _src_notes.append("任务看板 %d 张定时卡" % len(_cards))
        except Exception as e:  # noqa: BLE001
            fails.append("④ 任务看板解析失败：%s" % e)
    else:
        _src_notes.append("任务看板不存在")
    if not tasks:
        # fail-closed：两处都没有 ⇒ 自动化其实没挂（2026-10-04 实测过 `tasks` 为空而无人知）
        fails.append("④ 自动化任务**两处都为空**（%s）—— 在该工作区重新挂载"
                     "（看板：`task_board_create` + `schedule`；旧法：`schedule_create`）"
                     % "；".join(_src_notes))
    else:
        for name, expr in EXPECT_TASKS:
            # ⚠️ 存在性**一律按标题前缀判**（2026-11-14 修）：旧实现让 `_spec_of(t) == expr`
            #    同时承担"找任务"与"核时点"两职 —— 排期从 cron 改成 rrule 后记录里既无
            #    `expression` 也无 `time` ⇒ 命中恒空 ⇒ 报「未挂载」（假红，见 EXPECT_TASKS 注释）。
            #    现在：存在性只看标题；`expr` 非 None 时才在命中集里比时点（不再兼任查找）。
            hit = [t for t in tasks if str(t.get("title", "")).startswith(name)]
            if not hit:
                fails.append("④ 未挂载「%s」%s —— 看板用 `task_board_create --schedule`，"
                             "旧法用 `schedule_create` 重建" % (name, "" if expr is None else "（期望 `%s`）" % expr))
            elif expr is not None:
                # 时点比对同样**归一成"每日本地分钟"**（2026-11-14 补）：同一时刻在存储里有
                # cron / rrule / daily `time` 三种形态，按字面量比会把同一时刻判成不符。
                # 期望表达式不是"每日固定时刻"（dom/mon/dow 有限制）时退回字面量比对。
                _want = _expr_minutes(expr)
                if _want is not None:
                    _hit = any(task_time_of(t)[0] == _want for t in hit)
                    _got = "、".join(sorted({display_schedule(t) or "(读不出排期)" for t in hit}))
                else:
                    _specs = sorted({_spec_of(t) or "(读不出排期)" for t in hit})
                    _hit = expr in _specs
                    _got = "、".join(_specs)
                if not _hit:
                    fails.append("④ 「%s」排期不符：期望 `%s`，实得 %s —— 改排期要同步 "
                                 "`EXPECT_TASKS`（夜间任务见 `EXPECT_TASK_SCHEDULE` / ④g）"
                                 % (name, expr, _got))
        for t in tasks:
            # ⚠️ 只对**周期任务**要求 timeZone —— 2026-10-12 实测踩过：
            # 当晚另一会话挂了 2 个**一次性 `at` 任务**（「两融 10-12 复查/补跑」，cron=None、
            # timeZone=None），绝对时刻本身已带时区偏移 ⇒ 无 tz 是正常的；旧判据一律要求 tz
            # 会把它判红（**假红**，正是本仓"长期误报会训练人忽略告警"那一类）。
            # 2026-10-13 补：`schedule_create --daily` 落库时 `expression` **是 None**、
            # 只有 `time` + `timeZone`（实测「原始层补拉 03:30」就是这个形态）
            # ⇒ 判据必须认 daily，否则会把"挂上了"误报成"没挂"。
            if _spec_of(t) and not t.get("timeZone"):
                fails.append("④ 周期任务「%s」缺 timeZone（cron 按本地时区解释，缺了会错点）"
                             % t.get("title"))
        # ④g **夜间排期 ↔ 登记值**（2026-11-14 加；REQ-20261113-06 复盘）
        #    为什么单列：`EXPECT_TASKS` 的 cron 只是"期望表达式"，而 DSH 排期有 cron / rrule /
        #    daily 三种存储形态 —— 同一时刻换个写法就换个形态，判据按字面量匹配必然脱钩
        #    （本次假红的根因）。⇒ 归一成"每日本地时刻"与 `EXPECT_TASK_SCHEDULE`（唯一登记值）
        #    比对，并压夜间窗口；缺失/读不出/不一致/越窗 四种都判红（判据本体在纯函数里，可自检）。
        for _gname, _greg in EXPECT_TASK_SCHEDULE.items():
            _g_fails, _g_ev = judge_night_schedule(
                tasks, _gname, int(_greg["minute"]),
                window=NIGHT_SCHEDULE_WINDOW, source=str(_greg.get("source") or ""))
            _g_ev["registered_text"] = str(_greg.get("text") or _g_ev["registered_text"])
            _g_ev["n_fails"] = len(_g_fails)
            fails.extend(_g_fails)
            info.setdefault("night_schedule", []).append(_g_ev)
        # ④c **夜间不阻塞判据**（老板 2026-10-26 令；2026-10-30 扩到两种载体）
        #    要求：夜间任务必须带「半夜禁问 + 待拍板清单」两个词。
        #    为什么：03:00/02:10 的任务**不可能**等到人回话；旧口径"红线必须真问"在这里等于静默死锁。
        #    🔄 2026-10-30 老板令：**两张夜间任务从任务板卡搬回 DSH schedule**（每次到点**新开会话**）
        #      ⇒ `schedule.json` 的记录**没有 tags**，口径改由 `prompt` 正本承载 ⇒ 判据按载体分流：
        #        看板卡查 tags 的 `promptPrefix` · DSH schedule 查 `prompt` 正文。
        #      只查一边的后果不对称但都坏：查 tags 对新载体恒红（假红），只查出错的载体则假绿。
        #      同时按老板同日要求核「每次新开会话」（搬过去却写死投回旧会话 = 静默退化）。
        #    🔴 2026-11-11 修：旧实现读 `record.execution`，而该字段在现行 schema 里**根本不存在**
        #      （实测 22 条任务、顶层与 record 都没有）⇒ ④c 每晚假红。正确字段是**外层**
        #      `target.kind`（`new` / `session`）；判读逻辑收进纯函数 `delivery_mode()`（可自检）。
        for t in tasks:
            if not str(t.get("title") or "").startswith(NIGHT_CARDS):
                continue
            _mode, _why = delivery_mode(t)
            info.setdefault("night_cards", []).append({
                "title": t.get("title"), "source": t.get("_source"),
                "sched_id": t.get("_sched_id"), "mode": _mode, "why": _why})
            if t.get("_source") == "dsh-schedule":
                if _mode == "session":
                    fails.append("④c 「%s」投递模式 = **写死会话**（%s；老板 2026-10-30 令："
                                 "夜间任务必须每次到点**新开会话**，投回旧会话 = 静默退化）"
                                 % (t.get("title"), _why))
                elif _mode == "group_session":
                    pass          # 2026-12-15 Leader 签：群载体（群会话）合法，见 GROUP_SESSION_CARRIERS
                elif _mode != "new_session":
                    fails.append("④c 「%s」**无法判定投递模式**（%s；老板 2026-10-30 令："
                                 "夜间任务必须每次到点**新开会话**）—— schema 变了就先修判据，"
                                 "不许当通过" % (t.get("title"), _why))
                if not night_prompt_ok(t.get("prompt") or ""):
                    fails.append("④c 「%s」prompt 缺「禁止 ask_user_question」或「待拍板清单」"
                                 "（半夜会等人回话 = 死锁）" % t.get("title"))
            elif not night_tag_ok(t.get("tags") or []):
                fails.append("④c 「%s」缺「夜间不阻塞」标签（半夜会等人回话 = 死锁）—— 补两个 tag："
                             "【半夜禁问】禁止 ask_user_question + 写「待拍板清单」；"
                             "【红线也自走】[night-auth] 留痕；【硬边界不自走】"
                             % t.get("title"))

        # ④c-2 **三张卡必须显式绑 dev**（2026-11-26 实测加）
        #    现场：profile `selectedDefault` 仍是 staff；卡只写 target.kind=new + cwd ⇒
        #    到点继承 staff（只读）⇒ 开工自检停轮。`schedule_edit target=new` 从 dev 会话
        #    发出后会写出 `target.create.agentPreset=dev`；判据防止重建卡时丢掉它。
        for t in tasks:
            if str(t.get("title") or "") not in DEV_BOUND_CARDS:
                continue
            if t.get("_source") != "dsh-schedule":
                continue
            _pok, _pwhy = card_dev_preset(t)
            if not _pok:
                if delivery_mode(t)[0] == "group_session":
                    # 2026-12-15（Leader 签）：群卡没有 `create.agentPreset`（不是 new 形态），
                    # 群内由 Leader 收到后**转交 dev 会话**执行（02:40/03:00 两轮实测均如此）⇒ 不适用本判据。
                    continue
                fails.append("④c-2 「%s」未显式绑定 agentPreset=dev（%s）—— 默认预设仍是 staff，"
                              "到点会跑成只读并自停，整条自动化静默失效；"
                              "用 `schedule_edit <id> --target new` 从 dev 会话重建绑定"
                              % (t.get("title"), _pwhy))

        # ④d **任务书正本必须真存在且带夜间授权段**（2026-10-30 加）
        #    起因：卡片 prompt 首次执行即冻结（`task has already been executed`）⇒ 夜间细则只能
        #    落到 `.agents\prompts\*.md` 由 schedule 的 prompt 引用。若这些文件被删/被改空，
        #    夜间任务会**只剩骨架**而判据全绿 —— 与 TASK_REQUIRED 同性质，必须有判据兜。
        for _name, _doc in NIGHT_DOCS.items():
            if not any(str(t.get("title") or "").startswith(_name) for t in tasks):
                continue                      # 任务缺失已由 ④ 报，不重复
            try:
                _txt = _doc.read_text(encoding="utf-8")
            except Exception:  # noqa: BLE001
                fails.append("④d 任务书正本读不到：%s" % _doc.relative_to(ROOT))
                continue
            for _kw in night_doc_words_missing(_txt, _name):
                fails.append("④d 任务书正本缺「%s」：%s"
                             % (_kw, _doc.relative_to(ROOT)))
            # ④d-2 逐份必含词（2026-11-03 加）：交接上轮 + 并发写者检测 + 插件调度健康段。
            for _kw in night_doc_missing(_txt, _name):
                fails.append("④d-2 任务书正本缺「%s」（交接/并发写者/插件调度口径被删 ⇒ "
                             "两轮夜间自动化会各干各的、迁移后的载体也没人看）：%s"
                             % (_kw, _doc.relative_to(ROOT)))

        # ④f **早晨运维正本**（2026-11-03 晚加；与 ④d 不同：不依赖 schedule 里有无卡片）
        #    背景：老板把整个数据层委托给幕僚 ⇒ 02:10 一轮不够，早晨三条长任务跑完后要有人看。
        #    判据：正本必须存在 + 含岗位词与三条任务名（删了 ⓪/① 段就没法照做）。
        dep_hits: list[str] = []              # ④e/④f 共用：已废命令命中
        try:
            _mtxt = MORNING_DOC.read_text(encoding="utf-8")
            _mmiss = morning_doc_missing(_mtxt)
            if _mmiss:
                fails.append("④f 早晨运维正本缺「%s」：%s"
                             % ("」「".join(_mmiss), MORNING_DOC.relative_to(ROOT)))
            info["morning_doc"] = {"path": str(MORNING_DOC.relative_to(ROOT)),
                                   "chars": len(_mtxt), "missing": _mmiss}
            for _h in deprecated_cmds_in_prompt(_mtxt):
                dep_hits.append("%s：%s" % (MORNING_DOC.relative_to(ROOT), _h))
        except OSError:
            fails.append("④f 早晨运维正本读不到：%s（老板 2026-11-03 令：数据层早晨要有人看）"
                         % MORNING_DOC.relative_to(ROOT))
            info["morning_doc"] = {"path": str(MORNING_DOC.relative_to(ROOT)), "missing": ["<文件不存在>"]}

        # ④e **任务书里不许还在教已废命令**（2026-11-02 加）
        #    现场：11-01 02:10 的任务书 §⑤ 仍写「必须先补跑 --phase cryptonight」，
        #    而 10-31 老板令已废每小时加密取数 ⇒ 执行会话只能临场判断"不跑"并写一节解释。
        #    "任务书与系统现状脱钩"没有任何判据看得见 —— 这条补上。
        for _name, _doc in NIGHT_DOCS.items():
            if not any(str(t.get("title") or "").startswith(_name) for t in tasks):
                continue                      # 任务缺失已由 ④ 报，不重复
            try:
                _txt = _doc.read_text(encoding="utf-8")
            except Exception:  # noqa: BLE001
                continue                      # 读不到已由 ④d 报
            for _h in deprecated_cmds_in_prompt(_txt):
                dep_hits.append("%s：%s" % (_doc.relative_to(ROOT), _h))
        if dep_hits:
            fails.append("④e 夜间任务书还在教**已废命令**（改成现行口径，或在该行写"
                         "「已废/不要/只作…」明确豁免）：\n     " + "\n     ".join(dep_hits))
        info["prompt_deprecated_cmds"] = dep_hits
    info["task_sources"] = _src_notes
    info["n_dsh_tasks"] = len(tasks)
    info["dsh_tasks"] = [{"title": t.get("title"), "expr": t.get("expression"),
                          "tz": t.get("timeZone"), "next": t.get("scheduledAt"),
                          # `sched` 只给人读视图用（cron/rrule/daily 已归一）；判据仍走 ④/④g
                          "sched": display_schedule(t)} for t in tasks]

    # ⑤ prompt 里引用的路径逐个存在（防"任务在、命令已失效"）
    import re
    pat = re.compile(r"scripts\\v2\\[^\s`（）,、)]+\.py|\.agents\\[^\s`（）,、)]+\.md")
    ref_missing: list[str] = []
    for t in tasks:
        for m in pat.findall(t.get("prompt", "")):
            if not (ROOT / m).exists():
                ref_missing.append("%s → %s" % (t.get("title"), m))
    if ref_missing:
        fails.append("⑤ 任务提示引用了不存在的路径：\n     " + "\n     ".join(sorted(set(ref_missing))))
    info["prompt_ref_missing"] = sorted(set(ref_missing))

    # ⑤b-2 独立任务的**内容点名**（2026-10-13 加）：任务挂着、提示词里却没点名关键脚本
    #      ⇒ "任务在、内容空转"（与 ⑤b 同性质）。
    # 🔴 2026-11-04（幕僚化改造）：夜间卡的 schedule `prompt` 只放**骨架 + 指向正本**（2026-10-30 起的设计），
    #    细则在 `.agents\prompts\*.md` ⇒ 内容点名必须对 **prompt + 对应正本** 的合并文本做，
    #    否则"骨架不含细节"会被误判成"内容空转"（假红）。**强度不变**：两处都没有 ⇒ 照样红。
    task_missing: list[str] = []
    for name, kws in TASK_REQUIRED.items():
        hit = [t for t in tasks if t.get("title", "").startswith(name)]
        if not hit:
            continue                      # 任务缺失已由 ④ 报，这里不重复
        pr = hit[0].get("prompt", "")
        _doc = NIGHT_DOCS.get(name)
        if _doc is not None:
            try:
                pr = pr + "\n" + _doc.read_text(encoding="utf-8")
            except OSError:
                pass                      # 正本读不到已由 ④d 报，这里不重复
        for kw in kws:
            if kw not in pr and (kw.endswith(".py") and kw[:-3] in pr):
                continue
            if kw not in pr:
                task_missing.append(f"{name} 提示/正本未点名 `{kw}`")
    if task_missing:
        fails.append("⑤b-2 独立任务提示缺关键脚本：" + "；".join(task_missing))
    info["task_required_missing"] = task_missing

    # ⑥ 步骤覆盖：配方（日更十步.md）步骤表里的每个步骤标记，必须出现在**载体**里
    #    2026-10-10 加：起因是当天配方新增 **⑥c ETF 日线**（`ETF日更.py`），而两条 DSH 任务提示
    #    仍写"①→⑩f（含 ⑥b…）" ⇒ **自动日更会整步跳过 ETF**，而本体检当时只核"提示里引用的路径
    #    是否存在"（引用少一步它当然不会报）⇒ 判据缺口。现口径：解析配方步骤表的标记（①…⑩f），
    #    逐个要求在载体里出现；缺失即 FAIL（新增步骤时先红，逼载体同步）。
    #
    # 🔴 **载体变了（2026-10-14 老板定分工）**：机械式步骤（⓪~⑨b）的命令**下沉到 Windows 计划任务**
    #    的编排器 `scripts\v2\日更机械.py`（其 `build_steps()` 的 STEPS 表就是配方落点），
    #    而 DSH 任务提示只承载**质检类步骤**（⑩/⑩e/⑩f 与主动筛查）。
    #    ⇒ 覆盖检查必须对 **「任务提示 + 机械脚本源码」合并文本** 做 —— 只看 prompt 会在改分工后假红
    #    （2026-10-14 实测：改完分工首跑，⑥ 报 ⑩e 未覆盖、⑤b 报 ⑥b/⑧ 缺参数，全是假红）。
    #    同族教训见 `.agents\docs\已知陷阱.md`「产线改口径、判据没跟着改」。
    step_pat = re.compile(r"^\|\s*([①-⑩][a-z]?)\s*\|", re.M)
    steps = []
    #: 步骤 → 该行点名的脚本 basename 集合（2026-11-04 加：覆盖判据允许"脚本名"替代"步骤号"）。
    #: **从配方行里逐条抽**（`([\w\u4e00-\u9fff\-]+\.py)`），不手写清单 —— 手写清单会和配方脱钩。
    step_scripts: dict[str, set] = {}
    recipe = ROOT / r".agents\skills\data-cli\references\日更十步.md"
    if recipe.exists():
        _rows = recipe.read_text(encoding="utf-8").splitlines()
        for _ln in _rows:
            _m = step_pat.match(_ln)
            if not _m:
                continue
            _sid = _m.group(1)
            if _sid not in steps:
                steps.append(_sid)
            step_scripts.setdefault(_sid, set()).update(
                re.findall(r"([A-Za-z0-9_\u4e00-\u9fff\-]+\.py)", _ln))
    prompt_all = "\n".join(t.get("prompt", "") for t in tasks)
    mech = ROOT / "scripts" / "v2" / "日更机械.py"
    if not mech.exists():
        fails.append("⑥ 机械层编排器不存在：%s —— 机械式更新已下沉 Windows 计划任务，"
                     "这个脚本是它的载体（缺了则日更只剩质检、数据不再更新）" % mech)
        mech_src = ""
    else:
        mech_src = mech.read_text(encoding="utf-8")
    # 2026-11-14：卡片改薄入口后，**正本任务书才是步骤真相** ⇒ 输入面必须含正本（见 PROMPT_DOCS 注释）。
    prompt_docs_text, docs_missing = prompt_docs_load(ROOT)
    if docs_missing:
        fails.append("⑥ 正本任务书缺失：%s —— 卡片改薄入口后步骤真相只在正本里，"
                     "缺了 ⑥ 会静默失明（fail-closed）" % "、".join(docs_missing))
    covered_text = prompt_all + "\n" + mech_src + "\n" + prompt_docs_text
    # 覆盖判定（2026-11-04 加第二口径，老板批准）：「**步骤号 或 该步骤点名的脚本名** 任一命中」。
    # 起因（实测）：02:10 幕僚卡改由 Lead 重建后，prompt 里写的是脚本名（`内容指纹.py` / `元数据一致性.py`）
    # 而不是步骤号（⑩e/⑩f）⇒ 旧判据只认步骤号 ⇒ ⑥ 假红（口径明明覆盖了，判据看不见）。
    # 为什么脚本名更稳：步骤号会随配方重排而变，脚本名是"谁真干活"的唯一锚；且脚本名**从配方行里抽**，
    # 不是手写清单（手写清单会和配方脱钩）。⚠️ 强度不变：两者都不命中照样红。
    uncovered = uncovered_steps(steps, step_scripts, covered_text)
    if uncovered:
        fails.append("⑥ 配方步骤未被覆盖：%s（配方已加步骤，载体必须同步，否则自动日更会整步跳过）"
                     % "、".join(uncovered))
    info["recipe_steps"] = steps
    info["steps_uncovered"] = uncovered
    info["covered_by"] = {"task_prompt": True, "mechanical_script": mech.exists(),
                          "prompt_docs": not docs_missing}

    # ⑤b **关键参数覆盖**（2026-10-13 加）：步骤标记在了、参数没写 = 静默降级。
    #
    # 起因（实测）：⑥b 加密日更的**脚本缺省只补 10 只主流币**（`DEFAULT_SYMBOLS`），
    # 而配方与两条任务提示词都没写 `--symbols all` ⇒ 528 只标的里 **518 只从 2026-10-05
    # 起 9 天没更新**，而 `status`/门禁只给一条 WARN（"逐标的覆盖 1d 10/528"）。
    # 步骤标记检查（⑥）抓不到它 —— 标记在、参数缺，流程照跑、数据静默变少。
    # 口径：**每个关键步骤必须出现的字面量**（缺一个即 FAIL），跟配方同步维护。
    # ⚠️ 本块必须在 ⑥ 之后（依赖 steps / covered_text）。
    # ⚠️ 2026-10-14：检查对象从 `prompt_all` 改为 `covered_text`（提示 + 机械脚本）——
    #    机械步骤的参数现在写在 `日更机械.py` 里，只看提示会假红。
    # ⚠️ 带扩展名的关键词（`X.py`）**允许用简称匹配**（去掉扩展名）：任务提示词里惯用
    #    "公告日更"这种简称，那不算缺参数（实测：首版这么写把 ⑧ 误报成 FAIL）。
    #    真正要抓的是**参数级**缺失（如 `--symbols all`）—— 那类没有简称可言。
    STEP_REQUIRED = {
        "⑥b": ["--symbols", "all"],     # 加密：不写 all 就只有 10 只（实测踩过）
        "⑥c": ["ETF日更.py"],            # ETF：确保那一步真被点名
        "⑧": ["公告日更.py", "公告事件派生.py"],   # 公告两步缺一 ⇒ 下游投影空
    }
    param_missing: list[str] = []
    for step, kws in STEP_REQUIRED.items():
        if step not in steps:            # 配方里已删该步 ⇒ 别拿旧口径误报
            continue
        for kw in kws:
            if kw in covered_text:
                continue
            if kw.endswith(".py") and kw[:-3] in covered_text:
                continue                 # 简称命中 ⇒ 视为已点名
            param_missing.append(f"{step} 缺关键参数/路径 `{kw}`")
    if param_missing:
        fails.append("⑤b 关键参数缺失（步骤在、参数不在 = 静默降级）："
                     + "；".join(param_missing))
    info["step_param_missing"] = param_missing

    # ⑦ **Windows 计划任务**（机械式更新的载体，2026-10-14 老板定"机械式下沉 Windows"）
    #    判据：任务必须**在挂**、`/TR` 里带着期望的 phase 参数、且**处于启用态** —— 防三类失效：
    #    ① 任务被删（机械层静默停摆 ⇒ 数据不更新，而质检只读旧数据、可能全绿）；
    #    ② 任务在、参数被改掉（跑错 phase ⇒ 有的域永远不更新）；
    #    ③ 🆕 **任务在挂、参数也对，但被 `Disable` 了**（2026-10-18 D-01 加）—— 实测
    #       **被禁用的任务照样打印 `Task To Run:`**（同一次查询的 `Scheduled Task State: Disabled`），
    #       所以旧口径（只看 `/TR`）对这种形态**完全失明**：2026-10-18 开局 9 条任务全被禁、
    #       链路静默停摆，而 ⑦ 当时的读数是"全过"。
    #    ⚠️ "查询失败"与"任务不存在"**必须分开**（2026-10-14 事故）：前者只报不判红，
    #       后者才判红 —— 否则 schtasks 偶发失败会造成假红，进而（编排器把第 0 步当关键步时）
    #       让整条主链当天停摆。
    win, win_qfail, win_states = _win_tasks()
    win_bad = []
    # 🔴 2026-11-03（DEF-20261103-05）：**先定载体**，再按载体选期望表 —— 迁移后旧 Windows
    #    任务全 `Disabled`，若继续按它判 ⇒ 每轮假红 ⇒ 编排器 step 0 恒 FAIL ⇒ 真红被淹没。
    carrier, carrier_why = daily_carrier()
    info["carrier"] = {"kind": carrier, "why": carrier_why}
    if carrier == "plugin":
        _pt, _pwhy = _plugin_tasks()
        for name, ids in EXPECT_PLUGIN_TASKS.items():
            if ids is None:
                continue                     # 已取消 / 不判（`review ingest`，老板 2026-11-03）
            for tid in ids:
                t = _pt.get(tid)
                if t is None:
                    _hint = ("（待补：DEF-20261103-10 已记施工清单，本轮不执行）"
                             if name == "A-data 加密机械" else "")
                    win_bad.append(f"{name}（插件 `{tid}`）：未挂载{_hint}")
                    continue
                if t.get("enabled") is not True:
                    win_bad.append(f"{name}（插件 `{tid}`）：enabled={t.get('enabled')!r}（被禁用 ⇒ 链路静默停摆）")
                must = EXPECT_WIN_TASKS.get(name)
                if must:
                    argv = t.get("command") or {}
                    joined = " ".join([str(argv.get("exe") or "")] + [str(a) for a in (argv.get("args") or [])])
                    if must not in joined:
                        win_bad.append(f"{name}（插件 `{tid}`）：命令缺 `{must}`（实得 `{joined[:70]}`）")
                cron = (t.get("schedule") or {}).get("expr")
                if not cron:
                    win_bad.append(f"{name}（插件 `{tid}`）：schedule.expr 缺失（不知道什么时候跑）")
    else:
        for name, must in EXPECT_WIN_TASKS.items():
            tr = win.get(name, "")
            if not tr:
                if name in win_qfail:
                    continue                     # 查询失败 ⇒ 已在 info 里显式报出，不判红
                win_bad.append(f"{name}：未挂载")
                continue
            if must and must not in tr:
                win_bad.append(f"{name}：Task To Run 缺 `{must}`（实得 `{tr[:70]}`）")
            # 🆕 启用态（fail-closed：`judge_task_enabled` 读不到/认不出也判红）
            _en_ok, _en_why = judge_task_enabled(win_states.get(name, ""))
            if not _en_ok:
                win_bad.append(f"{name}：{_en_why}")
    if win_bad:
        fails.append("⑦ %s机械任务不齐（机械式更新会静默停摆，而质检看不出来）：\n     "
                     % ("插件" if carrier == "plugin" else "Windows ")
                     + "\n     ".join(win_bad))
    if win_qfail:
        # 显式报出（不判红）：既不掩盖"查不到"，也不把它误当成"没挂载"
        print("  ⚠️ ⑦ 有 %d 个任务**查询失败**（schtasks 未给出确定答复，本次不计入判红）：%s"
              % (len(win_qfail), "、".join(win_qfail)))
    info["win_tasks"] = {k: (v[:80] if v else None) for k, v in win.items()}
    info["win_task_states"] = win_states
    info["win_task_bad"] = win_bad
    info["win_task_query_failed"] = win_qfail

    # ⑦b **重启后仍能跑**（2026-10-17 加，老板当日令"加一道重启也不怕的兜底"）+ **XML 启用态交叉核对**
    #
    # 为什么单列一条：⑦ 只核"任务在挂 + phase 参数对"，而**这 9 条任务原先全是 InteractiveToken**
    # （"只在用户登录时运行"）—— 本机实测 `AutoAdminLogon` **未配置** ⇒ **重启后没人登录，
    # 机械层（日更/备份/回填）全线静默停摆**，而数据层判据只读已有数据、可能全绿。
    # 判据 = `judge_restartproof()`（纯函数，`--self-test` 5 例钉死，**fail-closed**）。
    # 🆕 2026-10-18（D-01）：同一次 XML 读取**顺带取 `<Enabled>`** 做启用态的**第二条独立读数**
    #   （判据 `judge_xml_enabled`）—— 与 ⑦ 的人读表读数互不依赖，任一路径退化另一条仍能兜住。
    rp_bad: list[str] = []
    en_bad: list[str] = []
    rp_read: dict[str, str] = {}
    if carrier == "plugin":
        # 插件载体下 `LogonType` / XML `<Enabled>` **不存在**（那是 Windows 任务调度器的概念）。
        # ⇒ 显式 SKIP 并**报数**（不静默跳过）：等价判据已由 ⑦ 的
        #    「enabled is True + schedule.expr 非空 + 命令含期望 phase」承担。
        info["restartproof"] = {
            "skipped": True,
            "why": f"载体=plugin（{carrier_why}）⇒ LogonType/XML 不适用；"
                   f"等价判据见 ⑦ 的 enabled/cron/argv 三项",
            "read": {}, "bad": [], "xml_enabled_bad": [],
        }
    for name in (() if carrier == "plugin" else EXPECT_WIN_TASKS):
        lt, sw, en = _task_xml_flags(name)
        ok_rp, why = judge_restartproof(lt, sw)
        rp_read[name] = f"{lt or '(读不到)'}/{sw or '(读不到)'}"
        if not ok_rp:
            rp_bad.append(f"{name}：{why}")
        ok_en, why_en = judge_xml_enabled(en)
        if not ok_en:
            en_bad.append(f"{name}：{why_en}")
    if rp_bad:
        fails.append("⑦b 常驻任务不是「重启也不怕」形态（重启后没人登录 ⇒ 机械层静默停摆）：\n     "
                     + "\n     ".join(rp_bad))
    if en_bad:
        fails.append("⑦b-2 任务启用态交叉核对不通过（XML `<Enabled>false</Enabled>` ⇒ 链路静默停摆）：\n     "
                     + "\n     ".join(en_bad))
    info["restartproof"] = (info.get("restartproof") if carrier == "plugin"
                            else {"read": rp_read, "bad": rp_bad, "xml_enabled_bad": en_bad})

    # ⑧ **写锁优先级接口 + 载体一致**（2026-10-15 加 —— 只加判据，不动上面任何口径）
    #
    # 为什么需要：写锁改成"优先级 + FIFO 排队 + 让路"之后，**能不能声明优先级**本身就是一条
    # 载体判据 ——
    #   ① 接口必须在且**可发现**：`--help` 得能跑出来并列出 `--priority`/`--yield-max`/`--with-lock`，
    #      否则任务与别的脚本没法知道该怎么声明优先级（写了也不生效 ⇒ 静默降级）。
    #      ⚠️ 实测价值：首次加这条判据时 `--help` **就是坏的** —— `--ignore-memory` 的 help 里
    #      `85% 红线` 的 `%` 没转义成 `%%`，argparse 做 `%` 格式化时抛
    #      `ValueError: unsupported format character`（rc=1）。潜伏至今没人发现，**因为没有判据跑它**
    #      （同「原始层自检从不执行」「因子域 --full 从不执行」那一族）。
    #   ② 载体不许反向漂移：机械层必须**一律最低**（不写 = 缺省 0）。若哪个 Windows 任务的 /TR
    #      被写成 `--priority >0`，机械层就会去抢高优先级写方（如 03:00 复盘会话）的道 —— 判红。
    mech_py = ROOT / "scripts" / "v2" / "日更机械.py"
    hp_rc, hp_txt = _run([str(PY), str(mech_py), "--help"])
    lock_bad: list[str] = []
    if hp_rc != 0:
        lock_bad.append("`日更机械.py --help` rc=%d（接口不可发现 ⇒ 任务/脚本无从声明优先级）" % hp_rc)
    for flag in ("--priority", "--yield-max", "--with-lock"):
        if flag not in hp_txt:
            lock_bad.append("`--help` 未列出 %s（写锁优先级参数被删/改名 ⇒ 传了也不生效）" % flag)
    prio_decl: dict[str, int] = {}
    for name, tr in win.items():
        mm = re.search(r"--priority\s+(-?\d+)", tr or "")
        if not mm:
            continue                      # 不写 = 缺省 0 = 最低，正确（不动判定口径）
        prio_decl[name] = int(mm.group(1))
        if int(mm.group(1)) > 0:
            lock_bad.append("%s：/TR 把机械层优先级写成 %s（>0）—— 机械层必须最低，"
                            "否则它会抢高优先级写方（复盘会话等）的道" % (name, mm.group(1)))
    if lock_bad:
        fails.append("⑧ 写锁优先级接口/载体不一致：\n     " + "\n     ".join(lock_bad))
    info["lock_priority"] = {"help_rc": hp_rc, "declared_in_tasks": prio_decl, "bad": lock_bad}

    # ⑨ **phase 暂停开关**（2026-10-28，加密业务层重建 P-1 硬闸的可见性判据）
    #
    # 为什么必须有这条（技术债 1 的正解）：`日更机械.py` 的暂停闸本身只是"文件在就 SKIP"，
    # **没有任何东西会告诉你"现在有几个 phase 被暂停、什么时候到期"** —— 于是两种失效都静默：
    #   ① 该停的没停（闸没生效/文件放错目录）⇒ 写进正在重建的旧库；
    #   ② 停着停着没人管（忘了关/到期自动解冻后没人知道）⇒ 写链静默恢复或永久停摆。
    # 判据口径 = 问**编排器自己**（`--pause-status --json`，一处实现），不另读文件 ——
    # 否则体检与编排器必然漂移（一边说停、一边照跑）。`invalid`/`expired` 判红，见 `judge_pauses`。
    pause_rows: list[dict] = []
    pause_bad: list[str] = []
    _prc, _ptxt = _run([str(PY), str(mech_py), "--pause-status", "--json"])
    if _prc != 0:
        pause_bad.append(f"`日更机械.py --pause-status --json` rc={_prc}（暂停闸的机器接口不可用 "
                         "⇒ 暂停状态无法被看见）")
    else:
        _pj = None
        for _ln in reversed((_ptxt or "").strip().splitlines()):
            try:
                _cand = json.loads(_ln)
            except Exception:                                        # noqa: BLE001
                continue
            if isinstance(_cand, dict) and "phases" in _cand:
                _pj = _cand
                break
        if _pj is None:
            pause_bad.append("`--pause-status --json` 输出解析不出 `phases`（接口被改掉/被日志污染）")
        else:
            pause_rows = list(_pj.get("phases") or [])
            _paused_rows, pause_bad = judge_pauses(pause_rows)
    if pause_bad:
        fails.append("⑨ phase 暂停开关异常（冻结/解冻会静默走样）：\n     " + "\n     ".join(pause_bad))
    _paused_now = [r for r in pause_rows if r.get("paused")]
    info["phase_pause"] = {"n_phases": len(pause_rows), "n_paused": len(_paused_now),
                           "paused": [{k: r.get(k) for k in
                                       ("phase", "kind", "reason", "approved_by", "until",
                                        "days_left", "expiring_soon", "ticket", "path")}
                                      for r in _paused_now],
                           "bad": pause_bad, "rows": pause_rows}

    # ⑩ 每日质检报告的**交付下限**（2026-10-30 加）
    #    为什么：那份报告是 02:10 轮次唯一可验收的产物，而此前**没有任何判据读它** ⇒
    #    ③ 主动筛查 / ⑤ 加密写"无异常"也能交差（15 份实测 ③ 段 203~8,996 字、⑤ 有 4 份缺失）。
    #    这里只卡"有没有写够"，不判"写得对不对"—— 后者仍由人/Agent 判，判据不越位。
    _rd, _rt, _rkind = latest_report()
    _rpt_info: dict = {"date": _rd, "age_days": None, "shape_missing": [], "carrier": _rkind}
    if not _rd:
        fails.append("⑩ 找不到验收报告：`工作区\\%s\\<YYYYMMDD>\\验收报告.md`（2026-11-04 起的新栏目）"
                     "或历史 `工作区\\%s\\报告_每日质检_*.md` —— 02:10/10:00 那轮的交付物不在，"
                     "无法证明 ③ 主动筛查 / ⑤ 加密 / 五段 做过"
                     % (REPORT_DIR_NEW.name, REPORT_DIR.name))
    else:
        from datetime import date as _date, datetime as _dt
        try:
            _age = (_date.today() - _dt.strptime(_rd, "%Y%m%d").date()).days
        except ValueError:
            _age = 999
        _rmiss = judge_report_shape(_rt, _rkind)
        _rpt_info = {"date": _rd, "age_days": _age, "shape_missing": _rmiss, "carrier": _rkind}
        # 同一 `<D>` 目录里**另一轮**的报告形状（只报不判）—— ⑩ 只判一个槽位，另一轮坏了没人看得见。
        if _rkind == "new":
            _sib_name, _sib_label, _sib_miss = report_round_sibling(_rd)
            if _sib_name:
                _rpt_info["sibling"] = {"name": _sib_name, "round": _sib_label,
                                        "shape_missing": _sib_miss}
        if _age > 3:
            fails.append("⑩ 最新验收报告 %s 已 %d 天未更新（02:10/10:00 那轮没交付）" % (_rd, _age))
        if _rmiss:
            fails.append("⑩ 最新验收报告 %s（载体=%s）缺交付下限：%s" % (_rd, _rkind, "；".join(_rmiss)))
    info["latest_report"] = _rpt_info

    # ⑩c **夜间轮产物逐日存在性**（2026-11-08 加）—— ⑩ 的镜像缺口：⑩ 只看"最新一份"，
    # 缺的是"某一天整轮没交付"。实测现场见 `STAFF_ROUNDS` 上方那段注释（11-07 两处真缺，
    # 而 ⑩ 报 ok=true）。判据放在这里是因为**02:10 轮跑的就是 `门禁 --full --yes`**
    # （`.agents\prompts\每日质检_0210.md:108`）⇒ 加进来后每天早上必被跑一次，不用改任何任务书。
    _sc_fail, _sc_pending, _sc_info = judge_staff_rounds(ROOT)
    fails.extend(_sc_fail)
    info["staff_rounds"] = _sc_info
    info["staff_rounds_pending"] = _sc_pending

    # ⑪ **文档任务登记表 ↔ tasks.json 双向一致**（2026-11-04 加，DEF-20261103-10 验收 ③）
    #    起因：载体迁移最容易漏改的就是「文档里那张"谁在什么时候跑什么"的表」——
    #    2026-11-03 迁移当天：插件 10 条、文档仍写 11 条 Windows 任务，
    #    「加密机械 11:15/15:15」只活在文档里 ⇒ 读者以为有重试，其实没有。
    #    判据双向：文档多（删任务忘改文档=滞后）/ 文档少（加任务忘登记=漏登）都判红。
    _doc_ids, _doc_why = doc_plugin_ids()
    _pt_ids = set((_plugin_tasks()[0] or {}).keys())
    _only_doc = sorted(_doc_ids - _pt_ids)
    _only_tasks = sorted(_pt_ids - _doc_ids)
    _doc_bad: list[str] = []
    if not _doc_ids:
        _doc_bad.append(f"{DOC_TASKS_MD.name} §2.1 解析不到任何 id（{_doc_why}）⇒ 登记表失效")
    else:
        if _only_doc:
            _doc_bad.append("文档登记了但 tasks.json 没有：%s ⇒ **文档滞后**（删任务/改名时忘了同步）"
                            % "、".join(_only_doc))
        if _only_tasks:
            _doc_bad.append("tasks.json 有但文档没登记：%s ⇒ **漏登**（加任务时没写进 §2.1）"
                            % "、".join(_only_tasks))
    if _doc_bad:
        fails.append("⑪ 文档 ↔ tasks.json 任务登记表不一致（迁载体时最容易漏的一处）：\n     "
                     + "\n     ".join(_doc_bad))
    info["doc_tasks"] = {"ids": sorted(_doc_ids), "why": _doc_why,
                         "only_doc": _only_doc, "only_tasks": _only_tasks, "bad": _doc_bad}

    # ⑫ **槽位新鲜度**（2026-11-08 加，DEF-20261108-06 建议动作 5b；判据**变严**）
    #    起因（实测）：2026-11-07 是周六，`daily-ingest` 的 cron 是 `0 17 * * 1-5` ⇒ 那天
    #    **没有到期槽位**（设计），公告源却照发 1095 条；而三处判据同时看不见"整日无记录"：
    #      · `原始层质检` RW-1 的 `want_days` 来自**湖内已有日子** ⇒ 整天不在湖里 = 判据输入里没有；
    #      · `公告日更.py --补漏` 只挑账本 `partial/fail` ⇒ 一行都没有的日子看不见；
    #      · 本体检此前**不按 cron 推"本该有几次运行"** ⇒ 槽位漏触发零告警。
    #    判据 = 按 cron 的**星期语义**算区间内到期槽位，与**调度器自己的流水** `runs.jsonl` 对账；
    #    到期却无触发记录 ⇒ FAIL；`enabled` 但零流水 ⇒ FAIL（从未运行）。
    #    ⚠️ 判据变严，但**四条口径必须按下面实现**，否则会天天误报（每条都有自检负例）：
    #      ① 星期语义（周末不算到期）· ② 未来槽位不算缺 · ③ 载体必须是 runs.jsonl（闸跳过
    #      只有 run 记录、没有机械台账）· ④ 引擎/任务上线前不算缺。
    from datetime import date as _sf_d, datetime as _sf_dt, timedelta as _sf_td  # noqa: PLC0415
    _sf_start = _sf_d.today() - _sf_td(days=SLOT_WINDOW_DAYS - 1)
    _sf_now = _sf_dt.now()
    try:
        _sf_tasks = sched_tasks()
        _sf_fires = sched_fires()
        _sf_runs = sched_run_records()
        _sf_state = sched_state()
        _sf_starts = sched_starts()
        # 「已自愈」证据源（2026-11-11）：**只对 HEAL_DECL 登记过的任务**读台账轮次。
        # 台账坏/目录缺 ⇒ 空列表（退化成"没证据"⇒ 中断仍判红），**不许**把判据打成异常。
        _sf_rounds = {}
        for _tid_d, _decl_d in HEAL_DECL.items():
            try:
                _sf_rounds[_tid_d] = mech_rounds(_decl_d.get("phase"), MECH_LEDGER_DIR,
                                                 since=_sf_start - _sf_td(days=1))
            except Exception:                                    # noqa: BLE001
                _sf_rounds[_tid_d] = []
        _sf_restarts = sched_engine_restarts()
        # 🆕 2026-11-11（DEF-20261111-09）：**创建下界** —— 只给「enabled + cron + 窗口内零流水」
        #    的任务查（有流水的用不到；查 git 也不便宜）。取不到 ⇒ 字典里没有该任务 ⇒
        #    judge 侧**不过滤**（「从未运行」照旧判红，fail-closed）。
        _sf_created = {}
        for _tid_c, _t_c in (_sf_tasks or {}).items():
            _sch_c = (_t_c or {}).get("schedule") or {}
            if _sch_c.get("kind") != "cron" or not (_t_c or {}).get("enabled"):
                continue
            if (_sf_runs or {}).get(_tid_c):
                continue
            try:
                _c_at = task_created_at(_tid_c, tasks=_sf_tasks)
            except Exception:                                    # noqa: BLE001
                _c_at = None
            if _c_at is not None:
                _sf_created[_tid_c] = _c_at
        _sf_fails, _sf_info = judge_slot_freshness(
            _sf_tasks, _sf_fires, _sf_start, _sf_d.today(), _sf_now,
            mech_dir=MECH_LEDGER_DIR, fire_rcs=sched_fire_rcs(),
            sched_state=_sf_state.get("tasks") or {}, starts=_sf_starts, runs=_sf_runs,
            mech_rounds=_sf_rounds, restarts=_sf_restarts, created_at=_sf_created)
    except Exception as _e:                                    # noqa: BLE001
        # fail-closed：算不出来**不许算过**（判据自己坏了也要看得见）
        _sf_fails = ["⑫ 槽位新鲜度**无法计算**（%s: %s）—— 判据没跑就不能算通过"
                     % (type(_e).__name__, str(_e)[:160])]
        _sf_info = {"error": f"{type(_e).__name__}: {_e}"}
    if _sf_fails:
        fails.extend(_sf_fails)
    # 引擎实例信息（只展示）：热重载后 `codeVersion` 能证明新代码生效；排障时先看它。
    _sf_info["engine"] = _sf_state.get("engine") if isinstance(_sf_state, dict) else None
    info["slot_freshness"] = _sf_info

    # ㉛ 任务定义 ↔ 引擎内存一致（reload 检查，2026-11-19 加；判据**变严**）
    #    病灶：`tasks.json` 改了（新增任务/改 cron/改 argv），引擎不 watch ⇒ 内存里还是旧定义
    #    ⇒ **到点静默不跑**（2026-11-19 `crypto-archive-1400` 就是这么一次：14 条 vs 15 条）。
    #    判据本体见 `judge_tasks_reload`（纯函数，自检 ㉛a~㉛e）。
    try:
        _tr_txt = ""
        if SCHED_LOG.is_file():
            _tr_txt = SCHED_LOG.read_text(encoding="utf-8", errors="replace")[-262144:]
        _tr_mt = SCHED_TASKS_JSON.stat().st_mtime if SCHED_TASKS_JSON.is_file() else None
        _tr_n = len(sched_tasks() or {})
        _tr_ok, _tr_why, _tr_det = judge_tasks_reload(_tr_mt, _tr_n, _tr_txt)
    except Exception as _e:                                    # noqa: BLE001
        _tr_ok, _tr_why, _tr_det = False, ("㉛ 任务定义↔引擎内存**无法计算**（%s: %s）—— 判据没跑就不能算通过"
                                           % (type(_e).__name__, str(_e)[:160])), {}
    if not _tr_ok:
        fails.append("㉛ %s" % _tr_why)
    _tr_det["summary"] = _tr_why
    _tr_det["ok"] = bool(_tr_ok)
    info["tasks_reload"] = _tr_det

    # ⑬ 引擎单测（node --test）—— 2026-11-19 加（DEF-20261118-07，Lead 批）
    #    `apps\dsh_data_daily` 是日更**载体**（tasks.json 驱动 crypto-batch / rawbackfill / derive-* / ...），
    #    但它的 node 用例此前**不在任何判据里**（全库 grep 无 `node --test` 调用）⇒
    #    引擎改坏（漏槽 / catchUp=once 被吃 / 状态机回退）只能靠人肉发现。
    #    判据：rc=0 **且** 用例总数 ≥ NODE_TESTS_MIN（防"文件改名 ⇒ 零用例也算绿"的后门）。
    #    ⚠️ 代价 ≈ 20 s；这是「日更载体」域里最贵的一条（域耗时实测量见工作区证据）。
    node_info: dict = {}
    node_bin = shutil.which("node")
    if node_bin is None:
        node_info["error"] = "node not in PATH"
        fails.append("⑬ 找不到 `node`（PATH 里没有）—— apps\\dsh_data_daily 的单测跑不了（fail-closed）")
    elif not NODE_TEST_DIR.is_dir():
        node_info["error"] = "test dir missing"
        fails.append("⑬ 单测目录缺失：%s" % NODE_TEST_DIR)
    else:
        _t0_n = time.time()
        node_rc, node_out = _run(
            [node_bin, "--test", (NODE_TEST_DIR / "*.test.mjs").as_posix()], timeout=300)
        node_info["rc"] = node_rc
        node_info["seconds"] = round(time.time() - _t0_n, 1)
        for _key, _pas in (("tests", r"tests (\d+)"), ("pass", r"pass (\d+)"), ("fail", r"fail (\d+)")):
            _m = re.search(r"^\u2139 " + _pas + r"$", node_out, re.M)
            node_info[_key] = int(_m.group(1)) if _m else None
        if node_rc != 0:
            _bad = [ln.strip() for ln in node_out.splitlines() if ln.strip().startswith("\u2716")][:5]
            fails.append("⑬ `node --test` 有红（rc=%s，fail=%s 例）：%s —— 引擎改了就得修到全绿"
                         "（现场：`node --test apps/dsh_data_daily/test/*.test.mjs`）"
                         % (node_rc, node_info.get("fail"), "; ".join(_bad) or "见输出"))
        elif node_info.get("tests") is None or node_info["tests"] < NODE_TESTS_MIN:
            fails.append("⑬ `node --test` 只跑出 %s 例（期望 ≥ %d）—— 用例文件被改名/删掉？"
                         % (node_info.get("tests"), NODE_TESTS_MIN))
    info["node_tests"] = node_info

    # ⑭ 失败必须带原因（DEF-20261118-07 的**判据本体**）—— 2026-11-19 加
    #    事故原貌：2026-11-18 08:30 那轮 crypto-batch 被内存守卫拒跑（94.8% > 85%），引擎把它记成
    #    `status=failed` / **无 reason** / 3,565 ms，判据侧只看到"失败了"，没人知道为什么、也没人补。
    #    判据：**新引擎生效后**（`state.engine.codeVersion` 含 `catchup-window/3`）产生的记录，
    #    凡 `status != 'success'` 就必须有 `reason{code,msg}`；缺失即红 —— 这比业务"跑没跑成"更基本：
    #    连失败原因都不落账，任何复盘/补跑都无从谈起。
    #    ⚠️ 归属口径（2026-11-19 Lead 拍板 (c)）：只看**这台引擎**写的记录 —— 用
    #    `runs_started.jsonl` 的 `runId → engineId` 定归属（终态账本里没有 engineId），
    #    `engineId != state.engine.id` 的记 `out_of_scope`（上一台引擎的账，不拿今天的判据去追）。
    #    🔴 **fail-closed**：映射读不了、或某条 runId 查不到 ⇒ **照旧纳入**（照旧判红），
    #    否则"删一行启动态账本"就能把红刷成绿。
    #    ⚠️ 另一处刻意的宽松：引擎还没重启（版本串仍是 /2）时记 **SKIP** 而不是红 —— 判据必须等新代码真的跑起来。
    try:
        _recs = sched_run_records()
        _engine = (sched_state().get("engine") or {})
        _smap, _serr = sched_engine_ids()
    except Exception as _e_rq:                                          # noqa: BLE001
        # state.json 坏了 ⇒ 判据输入坏了就必须红（与 ⑫ 同口径），**不许静默当"没有记录"**。
        _recs, _engine, _smap, _serr = None, None, {}, None
        info["reason_coverage"] = {"error": "%s: %s" % (type(_e_rq).__name__, _e_rq)}
        fails.append("⑭ 读不到调度器账本（%s）—— 判据输入坏了就是红，先修 state.json/runs.jsonl"
                     % info["reason_coverage"]["error"])
    _ver = str(((_engine or {}).get("codeVersion") or ""))
    _since = None
    try:
        from datetime import datetime as _dt_r                          # noqa: PLC0415
        _since = _dt_r.strptime(REASON_SINCE_STR, "%Y-%m-%d %H:%M:%S")
    except Exception:                                                   # noqa: BLE001
        _since = None
    if not (info.get("reason_coverage") or {}).get("error"):
        _rq = judge_reason_coverage(_recs, _engine or {}, started_map=_smap,
                                    started_error=_serr, since=_since)
        if REASON_ENGINE_TAG not in _ver:
            _rq["skipped"] = "引擎仍是 %s（新代码未生效）—— 判据等 DSH 重启装载 %s 后自动生效" % (
                _ver or "未知版本", REASON_ENGINE_TAG)
        elif _rq["missing"]:
            fails.append(
                "⑭ %d 条非 success 终态**没有 reason**（本引擎 %s 写的；`since` %s 只是下限）：%s "
                "—— 先把 `classifyOutcome()` 的原因写回补齐，再谈补跑/复盘"
                % (_rq["missing"], _rq.get("engine_id") or "?", REASON_SINCE_STR,
                   "; ".join(_rq["offenders"])))
        info["reason_coverage"] = _rq

    # ⑭b 内存判据**自洽性**（2026-11-19 P0，Lead 点名要的第三条）──────────────
    #    病灶：引擎的兜底正则没钉尾标 ⇒ 把 `内存守卫` 的**通过行**
    #    （`内存自检：占用 52.5% / 红线 85%（可用 14.9 GB） ✓`）认成"被拒绝"，
    #    于是真失败被洗成 `skipped_memory`，⑫ 还会跟着报 `52.5% > 85%` 这种反逻辑文案。
    #    判据：`reason.code == 'memory_guard'` 而 `memPct <= limitPct` ⇒ **红**。
    #    这是**自洽性**检查（占用不可能小于等于红线还叫"超红线被拒"），不是阈值判断，也不放宽任何东西；
    #    两个数缺失（老文案只给 `内存已超红线` 提示、没数字）**不算矛盾**，放过。
    #    ⚠️ 走 `since` 窗口（与 ⑭ 同一号，2026-11-19 00:00）：这是"新出现的形状"，
    #    不为历史账无限期背红；窗口滚过去、新记录不再犯，它自己就绿。
    # ⑭b 内存判据**自洽性**（2026-11-19 P0，Lead 点名要的第三条）──────────────
    #    病灶：引擎的兜底正则没钉尾标 ⇒ 把 `内存守卫` 的**通过行**
    #    （`内存自检：占用 52.5% / 红线 85%（可用 14.9 GB） ✓`）认成"被拒绝"，
    #    于是真失败被洗成 `skipped_memory`，⑫ 还会跟着报 `52.5% > 85%` 这种反逻辑文案。
    #    判据本体见 `judge_memory_consistency()`。
    #    窗口 = `max(REASON_SINCE_STR, now - SLOT_WINDOW_DAYS)`：
    #      · 今天这类形状**当场红**（Lead：必须能被抓出来）；
    #      · 但**不许变成永久红** —— 记录是历史事实、订正不了，靠窗口滚出去自愈（与 ⑫ 同一个 7 天，
    #        11-19 的账到 2026-11-26 自动退出窗口）。永久红只会把人训练成"看见 ⑭b 红就当没事"。
    try:
        from datetime import datetime as _dt_mc, timedelta as _td_mc            # noqa: PLC0415
        _win_mc = _dt_mc.now() - _td_mc(days=SLOT_WINDOW_DAYS)
        _since_mc = _win_mc if (_since is None or _win_mc > _since) else _since
    except Exception:                                                          # noqa: BLE001
        _since_mc = _since
    _mc = judge_memory_consistency(_recs if isinstance(_recs, dict) else {}, since=_since_mc)
    _mc["checked_since"] = (_since_mc.strftime("%Y-%m-%d %H:%M:%S")
                            if _since_mc is not None else REASON_SINCE_STR)
    _mc["window_days"] = SLOT_WINDOW_DAYS
    info["memory_consistency"] = _mc
    # 🔴 2026-11-22（DEF 派单）：分档 —— **修复前的存量**走 WARN（附数字、订正口径、自愈日期），
    #   **修复后复发**才判红。存量 = 旧引擎（2026-11-19 19:37:46 前）把守卫通过行当拒绝写下的历史事实，
    #   改它等于造假，且 P0 证据已登记"预期红 + 窗口自愈"；把它当永久红只会训练人忽略 ⑭b（G4）。
    if _mc.get("legacy"):
        warns.append(
            "⑭b %d 条 `reason.code=memory_guard` 是**存量**（早于引擎修复 %s：旧引擎把守卫"
            "`内存自检 … ✓` 的通过行当成拒绝行）⇒ 不判红、按 %d 天窗口自愈（数字本身自洽：占用低于"
            "红线是真读数，「被拒绝」才是错的）：%s —— 复现与订正口径见 `工作区\\P0_内存假绿_20261119\\`"
            % (_mc["legacy"], _mc.get("fix_at") or MEM_GUARD_ENGINE_FIX_AT, SLOT_WINDOW_DAYS,
               "; ".join(_mc["legacy_offenders"][:3])))
    if _mc.get("commit_shortfall"):
        warns.append(fmt_commit_shortfall(_mc["commit_shortfall"]))
    if _mc["contradictions"]:
        fails.append(
            "⑭b %d 条 `reason.code=memory_guard` 的**数字自相矛盾**（占用 ≤ 红线却判"
            "\"被内存守卫拒绝\"）且发生在引擎修复（%s）**之后** ⇒ 回归：把自检**通过行**当成拒绝了，"
            "真失败被洗成良性跳过：%s —— 修 `engine.js` 的 `MEM_GUARD_RE`（必须钉 `✗`）后重跑；"
            "历史账别手改，复现与订正口径见 `工作区\\P0_内存假绿_20261119\\`"
            % (_mc["contradictions"], _mc.get("fix_at") or MEM_GUARD_ENGINE_FIX_AT,
               "; ".join(_mc["offenders"][:5])))

    # ㉜ 探测/闸门失败留痕（`kind=probe_failed`）—— **只报 WARN、绝不 FAIL**（2026-11-19，Lead 批）。
    #    病灶：2026-11-19 `加密归档源.py` 被打坏一整天，闸门只打一行「探测失败 ⇒ fail-open 照跑」，
    #    当天 b5/b5b 全崩无人报警 ⇒ 兜底照旧 + 显式告警 + 判据可见（见 `日更机械.probe_fail_alert`）。
    _pf = judge_probe_failed()
    info["probe_failed"] = _pf
    if _pf["hits"]:
        warns.append(
            "㉜ %d 轮出现**闸门/探测失败**（fail-open 照跑，链条未断）：%s —— 探测失败不是没事："
            "先看 `stderr_last` 是不是脚本真崩了（`日更机械 --alarms` 可查；台账 `alerts` 同源）"
            % (len(_pf["hits"]),
               "；".join("%s %s(%s)" % (h.get("ledger"), h.get("code") or "?",
                                        (h.get("stderr_last") or "")[:60]) for h in _pf["hits"][:3])))

    # ㉝ 同域相位饿死（2026-11-19 Lead 派：15:15 retry 被 15:07 起的 archive 饿死 rc=3）——
    #    ㉝a 静态：archive 槽位/`catchUp`/`--wait-writers` 三条不满足 ⇒ **FAIL**（能变红）；
    #    ㉝b 运行期：`STARVATION_SINCE` 之后仍有"被同域相位饿死"的轮次 ⇒ **FAIL**（能变红）。
    #    负例化身：①cron 改回 14:00 ⇒ ㉝a 红；②`catchUp` 改回 `once` ⇒ ㉝a 红；③删 `--wait-writers` ⇒ ㉝a 红；
    #              ④造一份 `机械_*_busy.json`（`starved.phase=crypto` + `blocker_phase=写锁[global]：cryptoarchive`
    #                且 `started` ≥ `STARVATION_SINCE`）⇒ ㉝b 红；⑤同一份改 blocker 为 `futures` ⇒ ㉝b 不红（跨域不算）。
    _as_ok, _as_why, _as_detail = judge_archive_slot()
    info["archive_slot"] = {"ok": _as_ok, "why": _as_why, "detail": _as_detail}
    if not _as_ok:
        fails.append("㉝a 归档相位槽位契约：" + _as_why)
    _fs_ok, _fs_why, _fs_detail = judge_fact_slot()
    info["fact_slot"] = {"ok": _fs_ok, "why": _fs_why, "detail": _fs_detail}
    if not _fs_ok:
        fails.append("㉝c cryptofact 槽位契约：" + _fs_why)
    _ss = judge_same_domain_starvation()
    info["starved_same_domain"] = _ss
    if _ss["hits"]:
        fails.append(
            "㉝b 同域相位互相饿死 %d 次（自 %s 起）：%s —— 低优先级相位等锁超预算 ⇒ rc=3、一步没跑；"
            "先把时间表错开（见 ㉝a），别抬 `--wait-writers` 预算"
            % (len(_ss["hits"]), _ss["since"],
               "；".join("%s %s 被 %s 挡（等 %.0fs > %.0fs）"
                        % (h["ts"], h["phase"], h["blocker"].split("：")[-1],
                           float(h["waited_s"] or 0), float(h["budget_s"] or 0))
                        for h in _ss["hits"][:3])))

    if as_json:
        print(json.dumps({"ok": not fails, "schema": 1, "data": info, "failures": fails,
                          "warnings": warns}, ensure_ascii=False, indent=1))
    else:
        print("日更自动化体检（DSH 定时任务 + 十步脚本面）")
        print("  ① 脚本/文档 %d 项：%s" % (info["n_scripts_checked"], "全在" if not miss else "缺 %d" % len(miss)))
        print("  ② md_tools 六子命令：%s" % ("可用" if not bad else "异常"))
        print("  ③ run_all --only/--no-archive：%s" % ("支持" if not any("run_all" in f for f in fails) else "缺失"))
        _rq = info.get("reason_coverage") or {}
        _scope_tail = ("（引擎归属：本引擎 %d 条 / 上引擎 %d 条不计%s）"
                       % (_rq.get("in_scope") or 0, _rq.get("out_of_scope_n") or 0,
                          "，%d 条查不到归属按 fail-closed 纳入" % _rq["join_missing_n"]
                          if _rq.get("join_missing_n") else "")) if _rq.get("engine_id") else ""
        print("  ⑭ 失败必带原因：%s%s" % (
            "SKIP（%s）" % _rq.get("skipped") if _rq.get("skipped") else
            ("绿（%d 条非 success 全带 reason）" % _rq.get("in_scope", _rq.get("records", 0))
             if not _rq.get("missing") else
             "红（%d / %d 条缺 reason）" % (_rq.get("missing"),
                                          _rq.get("in_scope", _rq.get("records")))),
            _scope_tail))
        _mci = info.get("memory_consistency") or {}
        print("  ⑭b 内存判据自洽：%s" % (
            "红（%d 条占用 ≤ 红线却记 memory_guard）" % _mci.get("contradictions")
            if _mci.get("contradictions") else
            "绿（%d 条带数字的 memory_guard 全 > 红线；%d 条只有提示没数字；%d 条为提交内存超线）"
            % (_mci.get("records") or 0, _mci.get("skipped_no_number") or 0,
               _mci.get("commit_shortfall") or 0)))
        _nt = info.get("node_tests") or {}
        print("  ⑬ 引擎单测 node --test：%s" % (
            ("绿（%s 例 / %.1f s）" % (_nt.get("tests"), _nt.get("seconds") or 0.0))
            if _nt.get("rc") == 0 else
            ("红（rc=%s / fail=%s）" % (_nt.get("rc"), _nt.get("fail")) if _nt.get("rc") is not None
             else "未跑（%s）" % _nt.get("error", "?"))))
        print("  ④ DSH 任务 %d 个：" % len(tasks))
        for t in info["dsh_tasks"]:
            print("     - %s｜%s｜%s｜下次 %s"
                  % (t["title"], t.get("sched") or "—", t["tz"], t["next"]))
        # ④c 的**通过证据**也要可见（2026-11-11）：判据从 `execution` 改读 `target.kind` 后，
        # 人读视图必须能看出"绿是因为判对了字段"，而不是又静默失明（免得下次 schema 变了没人发现）。
        for _nc in (info.get("night_cards") or []):
            print("  ④c 夜间投递模式：%s = **%s**（%s）"
                  % (_nc.get("title"), _nc.get("mode"), _nc.get("why")))
        # ④g 的通过/失败证据（2026-11-14 加，理由同 ④c）：判据改了口径，人读视图必须能看出
        # "绿是因为实际排期真的等于登记值"；不一致时**两边数字都印出来**（只印 ✓/✗ 等于没证据）。
        for _gs in (info.get("night_schedule") or []):
            _gact = "、".join("%s（%s）" % (h.get("actual") or "读不出", h.get("form"))
                             for h in (_gs.get("hits") or [])) or "无命中"
            print("  ④g 夜间排期：%s｜实际 %s｜登记 %s｜%s"
                  % (_gs.get("title"), _gact, _gs.get("registered_text"),
                     "✗ %d 条" % _gs.get("n_fails") if _gs.get("n_fails") else "✓"))
        print("  ⑤ 任务提示引用路径：%s" % ("全部存在" if not ref_missing else "缺 %d" % len(ref_missing)))
        print("  ⑥ 配方步骤覆盖：配方 %d 步 %s；提示未覆盖 %s"
              % (len(steps), "/".join(steps), "无" if not uncovered else "、".join(uncovered)))
        # ⑦ 必须**打出来**（2026-10-14 实测缺口）：判据一直在跑，人读视图却只印 ①~⑥ ——
        #    于是"机械层任务在不在挂"这条判据的读数**只能靠读源码或 --json** 才知道，
        #    而它的失效形态恰恰是"任务没了/phase 被改错"⇒ 数据不更新而质检全绿。
        #    ⚠️ 不许改成"没红就不打印"：跳过码/参数都必须可见。
        _wt = info.get("win_tasks") or {}
        _wst = info.get("win_task_states") or {}
        _wbad = set(info.get("win_task_bad") or [])
        _car = info.get("carrier") or {}
        print("  ⑦ 机械任务（在挂 + phase 参数对 + **启用态**）：载体=**%s**（%s）"
              % (_car.get("kind"), _car.get("why")))
        if (_car.get("kind") == "plugin"):
            _pt2, _ = _plugin_tasks()
            for _n, _ids in EXPECT_PLUGIN_TASKS.items():
                if _ids is None:
                    print("     — %s｜**已取消，不判**（老板 2026-11-03）" % _n)
                    continue
                for _tid in _ids:
                    _t = _pt2.get(_tid)
                    _hit = any(b.startswith(_n + "（插件 `" + _tid + "`）") for b in _wbad)
                    _st = ("未挂载" if _t is None else
                           "enabled=%r｜cron=%s" % (_t.get("enabled"),
                                                    (_t.get("schedule") or {}).get("expr")))
                    print("     %s %s → `%s`｜%s"
                          % ("✗" if _hit else ("✓" if _t is not None else "✗"), _n, _tid, _st))
            print("     结论：%s" % ("全过" if not _wbad else "有 %d 处不合格" % len(_wbad)))
        else:
            print("  ⑦ Windows 机械任务 %d 个（在挂 + phase 参数对 + **启用态**）：%s"
                  % (len(_wt), "全过" if not _wbad else "有 %d 个不合格" % len(_wbad)))
            for _n in sorted(_wt):
                _tr = _wt.get(_n)
                _hit = any(b.startswith(_n + "：") for b in _wbad)
                _mark = "✗" if _hit else ("✓" if _tr else "✗")
                print("     %s %s｜启用态=%s｜%s"
                      % (_mark, _n, _wst.get(_n) or "(查不到)", (_tr or "未挂载（或查不到）")[:64]))
        # ⑦b 重启也不怕（2026-10-17）—— 同 ⑦ 的理由：判据必须**可见**，别只活在源码里
        _rp = info.get("restartproof") or {}
        if _rp.get("skipped"):
            print("  ⑦b/⑦b-2 **SKIP**（不判）：%s" % _rp.get("why"))
        else:
            _rpbad = set(_rp.get("bad") or [])
            print("  ⑦b 常驻任务「重启也不怕」形态（非 InteractiveToken + StartWhenAvailable）：%s"
                  % ("全过" if not _rpbad else "有 %d 个不合格" % len(_rpbad)))
            for _n in sorted(_rp.get("read") or {}):
                _hit = any(b.startswith(_n + "：") for b in _rpbad)
                print("     %s %s｜LogonType/StartWhenAvailable = %s"
                      % ("✗" if _hit else "✓", _n, (_rp["read"] or {}).get(_n)))
            # ⑦b-2 启用态交叉核对（2026-10-18，D-01）—— 必须同样可见（否则"判据只在源码里"再犯一次）
            _enbad = set(_rp.get("xml_enabled_bad") or [])
            print("  ⑦b-2 启用态交叉核对（XML <Enabled>）：%s"
                  % ("全过（元素缺席 = 启用）" if not _enbad else "有 %d 个不合格" % len(_enbad)))
            for _b in sorted(_enbad):
                print("     ✗ " + _b)
        # ⑧ 写锁优先级接口（2026-10-15）——同 ⑦ 的理由：判据必须**可见**，别只活在源码里
        _lp = info.get("lock_priority") or {}
        print("  ⑧ 写锁优先级接口（--priority/--yield-max/--with-lock）：%s"
              % ("在" if not (_lp.get("bad") or []) else "有 %d 处不合格" % len(_lp.get("bad") or [])))
        print("     机械任务 /TR 显式声明的优先级：%s（不写 = 缺省 0 = 最低，正确）"
              % (", ".join("%s=%d" % (k, v) for k, v in (_lp.get("declared_in_tasks") or {}).items())
                 or "无"))
        # ⑨ phase 暂停开关（2026-10-28，加密业务层重建 P-1）—— 同 ⑦/⑧ 的理由：判据必须**可见**。
        #    尤其"暂停中"这件事必须每轮打出来：它是**预期状态**，不是绿也不是红，最容易被忘掉。
        _pp = info.get("phase_pause") or {}
        _prows = _pp.get("paused") or []
        print("  ⑨ phase 暂停开关（`_state\\日更\\暂停_<phase>.json`）：%s"
              % (f"**{len(_prows)} 个 phase 暂停中**" if _prows else "无暂停"))
        for _r in _prows:
            _exp = "  ⚠️ 3 天内到期" if _r.get("expiring_soon") else ""
            print("     ⏸ %s｜%s｜剩 %s 天（until %s）｜批准：%s｜原因：%s%s"
                  % (_r.get("phase"), _r.get("kind"), _r.get("days_left"), _r.get("until"),
                     _r.get("approved_by"), (_r.get("reason") or "")[:60], _exp))
        if not _prows:
            print("     （暂停只对**单个 phase**生效；恢复 = 删文件）")
        # ⑩ 质检报告的交付下限（2026-10-30 加）：③/⑤ 不许退化成"无异常"
        _rpt = info.get("latest_report") or {}
        if _rpt.get("date"):
            _rs = _rpt.get("shape_missing") or []
            print("  ⑩ 质检报告交付下限（%s，%s 天前）：%s"
                  % (_rpt.get("date"), _rpt.get("age_days"),
                     ("缺 " + "；".join(_rs)) if _rs else "齐"))
            _sib = _rpt.get("sibling") or {}
            if _sib.get("name"):
                _sm = _sib.get("shape_missing") or []
                print("     · 同日另一轮 %s（%s）：%s（只报不判 —— 它的形状没有硬判据，"
                      "要不要升成红留给 03:00/老板）"
                      % (_sib.get("name"), _sib.get("round"),
                         ("缺 " + "；".join(_sm)) if _sm else "齐"))
        for _r in (_pp.get("rows") or []):
            if not _r.get("paused") and _r.get("kind") == "expired":
                print("     ⏰ %s：暂停已于 %s 到期（**已自动解冻 = 不算暂停**，但仍建议删文件）"
                      % (_r.get("phase"), _r.get("until")))
        # ⑩c 夜间轮产物逐日存在性（2026-11-08 加）：**必须可见** —— 同 ⑦/⑩ 的理由，
        # 否则又变成"判据只活在源码里"，而它的失效形态正是"某一整轮没交付却全绿"。
        _sc = info.get("staff_rounds") or {}
        _scb = [r for r in (_sc.get("rows") or []) if r.get("state") in ("missing", "bad_shape")]
        print("  ⑩c 夜间轮产物逐日存在性（近 %s 天，起判 %s）：%s"
              % (_sc.get("days"), _sc.get("start_day"),
                 "齐" if not _scb else "有 %d 件不合格" % len(_scb)))
        for _r in (_sc.get("rows") or []):
            if not _r.get("round"):
                continue                      # 起判日前的整日跳过行：由下面一行汇总，不逐日刷屏
            _st = _r.get("state")
            _mark = {"ok": "✓", "missing": "✗", "bad_shape": "✗", "pending": "⋯", "skip": "—"}.get(_st, "?")
            _tail = ("缺：" + "；".join(_r.get("missing") or [])) if _st == "bad_shape" else (
                (_r.get("why") or "") if _st == "skip" else "")
            # 补交旁证（只报不判，2026-11-19 Lead 批）：晚于当轮出片时点 ⇒ 显式标出来；
            # 跨日 = 「补交」，当日 = 「晚于 05:00 落盘」（措辞不同、判决相同）。
            if _r.get("late"):
                _mk = (("补交 %s" % _r.get("mtime")) if _r.get("late_kind") == "backfill"
                       else ("晚于 %02d:00 落盘 %s" % (STAFF_DUE_HOUR, _r.get("mtime"))))
                _tail = (_tail + "；" if _tail else "") + "（%s）" % _mk
            print("     %s %s %s｜`%s`%s"
                  % (_mark, _r.get("date"), _r.get("round"), _r.get("path"),
                     ("｜" + _tail) if _tail else ""))
        _sk = [r.get("date") for r in (_sc.get("rows") or []) if r.get("skipped")]
        if _sk:
            print("     — 起判日（%s）之前不判：%s" % (_sc.get("start_day"), "、".join(sorted(_sk))))
        for _p in (info.get("staff_rounds_pending") or []):
            print("     ⋯ " + _p)
        # ⑪ 文档登记表 ↔ tasks.json（2026-11-04 加）：判据必须**可见**，否则又是"只活在源码里"。
        _dt = info.get("doc_tasks") or {}
        print("  ⑪ 文档任务登记表 ↔ tasks.json（%s §2.1）：%s"
              % (DOC_TASKS_MD.name, "一致（各 %d 条）" % len(_dt.get("ids") or [])
                 if not (_dt.get("bad") or []) else "不一致 %d 处" % len(_dt.get("bad") or [])))
        for _b in (_dt.get("bad") or []):
            print("     ✗ " + _b)
        # ⑫ 槽位新鲜度（2026-11-08 加；2026-11-11 分「未触发 / 触发后中断」）：判据必须**可见**。
        _sf = info.get("slot_freshness") or {}
        if _sf.get("error"):
            print("  ⑫ 槽位新鲜度：**无法计算**（%s）" % _sf["error"])
        else:
            # ⚠️ `missing` 是历史字段（= 全部 fails），分类计数必须用 `untriggered`/`interrupted`，
            #    否则"触发后中断"会被算进"未触发"（实测踩到：摘要显示 1+1 而只有 1 条中断）。
            _n_miss = len(_sf.get("untriggered") or [])
            _n_int = len(_sf.get("interrupted") or [])
            _n_heal = len(_sf.get("healed") or [])
            # 🆕 2026-11-11：窗口内**零到期槽位**的任务（新注册/周月语义）—— 不适用，不算绿也不算红
            _na_rows = [_r for _r in (_sf.get("rows") or [])
                        if not _r.get("due") and _r.get("due_why")]
            if not _n_miss and not _n_int:
                _sum = ("全部按时触发" if not _n_heal
                        else "全部按时触发（另有 **%d 个中断已自愈·留痕**）" % _n_heal)
            else:
                _sum = "**%d 个未触发 + %d 个触发后中断**" % (_n_miss, _n_int)
                if _n_heal:
                    _sum += "（另有 %d 个中断**已自愈·留痕**）" % _n_heal
            if _na_rows:
                _sum += "；另有 %d 个任务窗口内**无到期槽位**（不适用「从未运行」）" % len(_na_rows)
            print("  ⑫ 槽位新鲜度（近 %s 天，起判 %s，容差 ±%d 分）：%s"
                  % (_sf.get("days"), _sf.get("since"), SLOT_TOLERANCE_MIN, _sum))
            # 🆕 2026-11-20（夜链任务 B，Lead 批方案 2）：**人读脚注** —— 每个 phase 最近一轮台账的
            #    「关键 / 可选」拆分。动机：可选步红也判 FAIL（刻意，不许放宽），但只看 `FAIL` 会
            #    读成"关键步挂了"（11-20 derive = FAIL + failed=['0'] + failed_critical=[]）。
            #    ⚠️ 纯展示：不参与任何判据、不改任何 thresholds（判据本体见 `ledger_verdict_brief`）。
            _lb = mech_latest_brief()
            if _lb:
                print("     机械台账最近一轮（人读口径，判据不看此行）："
                      + "；".join("%s **%s** @%s" % (ph, br, st.strftime("%m-%d %H:%M"))
                                 for ph, st, br in _lb))
            _eng = _sf.get("engine") or {}
            if _eng:
                _eng_at = _ms_to_dt(_eng.get("startedAt"))
                print("     引擎实例：pid=%s · 起于 %s · 代码版本=%s"
                      % (_eng.get("pid"),
                         _eng_at.strftime("%Y-%m-%d %H:%M:%S") if _eng_at else "—",
                         _eng.get("codeVersion") or "—"))
            for _r in (_sf.get("rows") or []):
                _healed_slots = {h.get("slot") for h in (_r.get("healed") or [])}
                if not _r.get("due") and _r.get("due_why"):
                    _mk = "·"                    # 不适用（窗口内没有到期槽位）
                else:
                    _mk = "✓" if (not _r.get("missing") and not _r.get("never")
                                  and not _r.get("unresolved_interrupted")) else "✗"
                _bits = []
                if _r.get("never"):
                    _bits.append("**enabled 但从未运行**"
                                 + ("（窗口内 %d 个槽位）" % _r["due"] if _r.get("due") else ""))
                if _r.get("due_why"):
                    _bits.append("窗口内无到期槽位：%s" % _r["due_why"])
                if _r.get("interrupted"):
                    _bits.append("**触发后中断**：" + "、".join(
                        (_s + ("（已自愈·留痕）" if _s in _healed_slots else ""))
                        for _s in _r["interrupted"]))
                if _r.get("missing"):
                    _bits.append("**未触发**：" + "、".join(_r["missing"]))
                if _r.get("recovered"):
                    _bits.append("已补跑成功：" + "、".join(_r["recovered"]))
                _why = "｜".join(_bits)
                print("     %s %s｜cron `%s`｜到期 %d / 触发 %d｜phase 旁证 %s 份台账%s"
                      % (_mk, _r.get("task"), _r.get("cron"), _r.get("due"), _r.get("fired"),
                         _r.get("ledgers"),
                         ("｜rc=" + ",".join(str(x) for x in (_r.get("rcs") or [])))
                         if _r.get("rcs") else ""
                         ) + (("｜建于 " + _r["created"]) if _r.get("created") else "")
                + (("｜" + _why) if _why else ""))
                # 已自愈条目的**证据行**（槽位/被杀原因/覆盖轮 rc·day·窗口/台账路径）——
                # 必须打出来：降级为绿的前提是"可复核"，只报"已自愈"三个字等于把证据藏起来。
                for _h in (_r.get("healed") or []):
                    _cb = _h.get("covered_by") or {}
                    _win = _cb.get("window") or []
                    _ws = ("%s~%s" % (_win[-1][0], _win[-1][1])) if _win else "无声明窗口"
                    print("       ✓ %s **已自愈（留痕）**：%s ｜覆盖轮 %s（rc=%s · day=%s · %s）"
                          "｜台账 %s"
                          % (_h.get("slot"), _h.get("killed_by"),
                             _cb.get("started") or "—", _cb.get("exit_code"),
                             _cb.get("day") or "—", _ws,
                             _cb.get("ledger") or "—"))
                for _fl in (_r.get("in_flight") or []):
                    print("       ⋯ %s **到期未落账但在 in-flight 宽限（%d 分）内 ⇒ 不判红**"
                          % (_fl, SLOT_INFLIGHT_GRACE_MIN))
            for _n in (_sf.get("notes") or []):
                print("     · " + _n)
        _tr = info.get("tasks_reload") or {}
        if _tr:
            print("  ㉛ 任务定义 ↔ 引擎内存：%s %s"
                  % ("✓" if _tr.get("ok") else "✗", _tr.get("summary") or "—"))
        print("判读：%s%s" % ("PASS" if not fails else "FAIL",
                            "" if not fails else "（%d 项，见下）" % len(fails)))
        for _w in warns:
            print("  ⚠ " + _w)
        for f in fails:
            print("  ✗ " + f)
        if fails:
            print("\n修法：脚本/文档改名 ⇒ 同步 日更十步.md 与任务提示；任务消失 ⇒ 在本工作区重挂 "
                  "schedule_create（工作日 `30 17 * * 1-5` + 每日 `0 22 * * *`，时区 Asia/Shanghai）。")
    return 0 if not fails else 1


if __name__ == "__main__":
    # ── CLI 守卫（.agents\docs\CLI接口规范.md §6；门禁「CLI 契约」域 F2/F6）──────────
    # -h/--help 打用法退 0；未知旗标 bad_args 退 2；取值旗标缺值 bad_args。
    # `_cli` 导入即做 stdout/stderr 编码兜底（GBK 管道下打 ⇒/✓ 不再崩，已知陷阱 14）。
    _KNOWN_FLAGS = ('--json', '--self-test')
    _VALUE_FLAGS = ()
    import os as _os_q, sys as _sys_q
    _here_q = _os_q.path.dirname(_os_q.path.abspath(__file__))
    for _d_q in (_here_q, _os_q.path.dirname(_here_q)):
        if _d_q not in _sys_q.path:
            _sys_q.path.insert(0, _d_q)
    from _cli import guard_argv as _guard_q
    _guard_q(_KNOWN_FLAGS, __doc__, value_flags=_VALUE_FLAGS,
              command="日更自动化体检", allow_positional=False)
    sys.exit(main())
