#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""预设体检 —— DSH 三模式预设（dev 开发模式 / prod 生产模式 / staff 助理模式）的机械判据。

> 2026-10-12 新增（预设分成「开发模式 / 生产模式」同日）；2026-11-02 加第三个 `staff` 幕僚模式
> （老板的唯一接口，靠**物理砍工具**保证「不做具体工作」：tool-fs 只读、无 delegation/planning/goal）；
> 🔴 **2026-12-10 老板令重做为 `staff` 助理模式**（老板原话：「对幕僚模式的预设进行修改，强化它，
> 基于开发模式重做为助理模式，赋予它更多的能力，简单事情自己就做掉」）—— 能力面对齐 prod 的 32 行、
> `tool-fs` **可写**、仍不给 `tool-cordis`、装插件两行**在册但禁用**；「不做具体工作」由
> **能力面保证**改为 **persona 分界线 + 台账 + 汇报留痕**（护栏变化，已在交付报告里单列）。
> 为什么需要它：**预设是"声明即真相"的资产** —— 改错了不会报错，只会静默地少一个工具/多一个
> 能力（例如生产模式被顺手打开 `tool-plugin-manager`，或开发模式忘了挂 `tool-cordis`），
> 而 Loader 照样 active、用户照样能选中它。这里把"预设的工具矩阵只允许差在声明过的
> 差异上"变成一条**能红的判据**。
>
> 覆盖：
>   A 结构 —— bundle 三文件齐备 / 三个声明行可解析 / 子行 id 唯一 / 常量列 / name==id / 无嵌套 group 子行
>   B 差异 —— **逐预设对**（dev↔prod、dev↔staff、prod↔staff）的行集合差异恰好等于 PAIR_DIFF 声明
>              （逐行值级比对；`disabled: !!js` 归一化为 JS 表达式）
>   C 语义 —— 生产模式必须**没有**装插件能力（disabled）；开发模式必须**有**；
>              dev 必须挂 tool-cordis + 预设作者技能目录；prod 必须有 tool-presentation；
>              **staff 的 tool-fs 必须可写、无 tool-cordis、装插件两行必须在册且 disabled**
>   D persona —— 三个前缀互不相同且各含本模式关键词；含硬边界关键词；无未注册 {{…}} 插值
>              （白名单**从已装 DSH 探出**，不硬编码 —— 2026-10-18 事故）+ **真渲染**
>              （把 prefix/suffix/各 section 文本喂给**本机 DSH 自己的渲染器**跑一遍）
>   E 引用 —— 技能/文档/总纲章节存在；全仓 docs/skills 不残留已退役的预设 bundle 名
>   F 必填 Config —— 插件自己 schema 的必填项非空（`plan-mode.section`）——
>              2026-10-12 截图实锤：三个预设都省了 `section` ⇒ **三条预设全部激活失败**、
>              设置页显示"加载失败"，而 Loader 声明行**照样 active**（activate() 把异常吞进
>              record.broken）⇒ 这类失败只有"照已知必填项逐条判"抓得住
>
> 用法：
>   %PY% scripts\\v2\\质检\\预设体检.py [--json] [--self-test]
> 退出码：0 PASS / 1 FAIL（--self-test 时 0 = 全部负例都被正确判红）
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import sys as _sys_w

_sys_w.path.insert(0, str(Path(__file__).resolve().parents[1]))
from 宽度 import ljust as _wljust, rjust as _wrjust  # noqa: E402  中文列按显示宽度补位（DEF-20261110-78）

ROOT = Path(r"E:\A-data")
PRESET_DIR = ROOT / "apps" / "dsh_modes_preset"
PATCH = PRESET_DIR / "cordis.patch.yml"
# 装配登记状态（2026-11-07 新增判据的载体；见 check_install_copy / check_reconcile_state）
STATE = ROOT / ".agents" / "state" / "预设装配.json"
REPORT_PATH = PRESET_DIR / "cordis.patch.yml"
# 🔴 TMP 钉扎（2026-10-22 老板批准的第二批；**只改临时根，不动判据/业务逻辑**）：
#    受限会话下 %TEMP% 不可写时 CPython `tempfile` 会静默回落到 **cwd**（stdlib 原话
#    "As a last resort, the current directory."）⇒ `mkdtemp()` 把临时目录建进**仓根**
#    （判据 = 门禁「仓根洁净度」R1；根因/修法/判据 → `.agents\docs\已知陷阱.md` 同名条）。
#    `also_env=True` ⇒ TMP/TEMP/TMPDIR 一起钉（子进程继承），健康时**什么都不做**。
import sys as _sys_pin                                                # noqa: E402
_sys_pin.path.insert(0, str(Path(__file__).resolve().parent.parent))  # scripts\v2
from 路径 import harden_tempfile as _harden_tmp                       # noqa: E402
_TMP_ROOT = _harden_tmp(also_env=True)                                # noqa: E402


# 行**存在性**差异（dev vs prod 只有这两条）：
PRESENCE_DEV_ONLY = {"tool-cordis"}
PRESENCE_PROD_ONLY = {"tool-executor-ptc"}
# 共有行的**启用**差异（dev 开 / prod 禁）：
ENABLE_DIFF = {"delegation/workflow-ptc", "delegation/tool-workflow",
               "tool-plugin-manager", "tool-plugin-market"}
# 值比对豁免（差异由专门判据承担）：
#   persona          → 文本本就不同，由 check_personas 单独判
#   skill-filesystem → dev 多一段 `config.customSkillDirs`（预设作者技能），由 check_semantics 判
VALUE_DIFF_EXEMPT = {"persona", "skill-filesystem"}
# ⚠️ 注意 `tool-plugin-manager` / 编排两行**两边都存在**，差异在 `disabled` ——
# 第一版把差异表写成"dev 独有"是错的，是 --self-test 的 `good` 用例把它揪出来的
# （所以负例自证不是形式主义）。
#
# ── 2026-11-02 加第三个预设 `staff`；2026-12-10 老板令**重做为「助理模式」**──
# 旧版：物理砍工具（tool-fs 只读、无 delegation/planning/goal/workflow/plugin-manager）。
# 新版：**能力面 = prod 的 32 行逐行同构**（助理要能自己把小事做掉）——
#   · `tool-fs` 可写（默认值，不写 config ⇒ 与 dev/prod 逐字相同，值比对仍然有效）
#   · 装插件两行 `tool-plugin-manager` / `tool-plugin-market` **在册但 `disabled: true`**
#     （「装/卸 bundle = 改预设的闸门」**不交给助理**，与 prod 同款）
#   · `tool-cordis` 仍**不给**（插件作者-验证循环 = dev 独有）
# ⇒ dev↔staff 只差 `tool-cordis` 的存在性 + 4 行的启用差异；prod↔staff 只差 persona。
_DELEGATION_CHILDREN = {
    "delegation/tool-subagent-control",
    "delegation/tool-subagent", "delegation/tool-subagent-fork",
    "delegation/workflow-ptc", "delegation/tool-workflow",
}
# 2026-11-10 DSH 0.2.2 重同步：删掉已从原生预设移除的 tool-subagent-list-agents /
# -codex / -claude-code / tool-ralph（旧版遗留；现行能力由官方 bundle 提供）。
# prod 与 staff **行集合完全相同**（2026-12-10 起助理对齐 prod 的 32 行）
PROD_STAFF_ONLY: set = set()
# dev 比 staff 多出来的行 = 只剩 dev 独有的 cordis
DEV_STAFF_ONLY = {"tool-cordis"}
# 每个预设对：(a, b) → a 独有 / b 独有 / 值比对豁免 / 允许的启用差异
PAIR_DIFF = {
    ("dev", "prod"): dict(a_only=PRESENCE_DEV_ONLY, b_only=PRESENCE_PROD_ONLY,
                          value_exempt=VALUE_DIFF_EXEMPT, enable_diff=ENABLE_DIFF),
    # dev 比 staff 多 cordis；4 行（编排 ×2 + 装插件 ×2）dev 开 / staff 禁 ⇒ 启用差异
    ("dev", "staff"): dict(a_only=DEV_STAFF_ONLY, b_only={"tool-executor-ptc"},
                           value_exempt={"persona", "skill-filesystem"},
                           enable_diff=ENABLE_DIFF),
    # prod 与 staff 行集合相同、4 行同禁 ⇒ 只差 persona 文本
    ("prod", "staff"): dict(a_only=PROD_STAFF_ONLY, b_only=set(),
                            value_exempt={"persona"}, enable_diff=set()),
}
# 助理模式**必须**有的行 = 32 行全集（沟通/派单/验收底座 + 自己动手的能力面）
STAFF_REQUIRED = {"persona", "agent-instructions", "time-context",
                  "tool-bash", "tool-pwsh", "tool-fs", "tool-fs-search", "tool-jobs",
                  "skill-filesystem", "tool-skill",
                  "command-goal", "tool-goal", "tool-schedule",
                  "planning", "planning/plan-mode",
                  "compaction", "compaction/compaction-basic", "compaction/command-compact",
                  "compaction/tool-result-pruner",
                  "delegation", "delegation/tool-subagent-control", "delegation/tool-subagent",
                  "delegation/tool-subagent-fork", "delegation/workflow-ptc",
                  "delegation/tool-workflow",
                  "tool-ask-user", "tool-todo", "tool-web", "present",
                  "tool-executor-ptc", "tool-plugin-manager", "tool-plugin-market"}
# 助理模式**必须没有**的行 —— 只剩 dev 独有的插件作者-验证循环
STAFF_FORBIDDEN = {"tool-cordis"}
# 装插件两行**必须在册但禁用**（"改预设的闸门不交给助理"）
STAFF_PLUGIN_ROWS_OFF = ("tool-plugin-manager", "tool-plugin-market")
SHARED_EXPECTED_LEN = {"dev": 32, "prod": 32, "staff": 32}
# ⚠️ 2026-11-10 DSH 升级 0.2.2-rc.1 重同步：行集对齐**新版原生 cordis/ptc**（各 32 行）。
#    dev/prod 32 的算法：源 33 − 旧版遗留 3 行（tool-subagent-codex / -claude-code /
#    tool-ralph，0.2.2 已从原生预设移除）+ time-context + tool-plugin-market = 32；
#    prod 另把 tool-presentation(mode:ptc) 换成官方 tool-executor-ptc（一进一出）。
#    staff 18 → 19：补 time-context（三条预设以前都漏挂 ⇒ 会话拿不到"当前日期"）；
#    🔴 2026-12-10 staff 19 → 32：重做为「助理模式」，能力面对齐 prod（老板令"简单事情自己就做掉"）。
# ⚠️ 2026-10-30（历史）33 → 34：两个预设各加一行 tool-schedule
#    （`@local/dsh-schedule-tools-plus`，「自动化任务」页的模型侧四个工具）；
#    老板明确表态「dev + prod 都加」⇒ 属已授权的 prod 能力面扩展（红线③）。
# persona 长度下限豁免：只给**临时诊断预设**（二分探针那类）用 —— 当前**空集**。
# ⚠️ 登记口径（2026-10-13 删探针时立）：临时预设必须与正式预设一样登记进
#    PID_NAMES / SHARED_EXPECTED_LEN；不登记就**判红**（check_structure 的「未登记」分支），
#    而不是让判据 KeyError 崩掉。探针模板留痕：
#    工作区\投资系统定义_20261012\探针预设_已删除_模板.yml
PERSONA_MIN_EXEMPT: set[str] = set()

PERSONA_KEYWORDS = {
    "dev": ["开发模式", "硬边界", "改预设", "自我放宽", "工作区", "预设体检",
            "team-collab", "Agent team 协作"],
    "prod": ["生产模式", "信号=建议", "数据不新鲜", "只读系统", "开发模式",
             "team-collab", "Agent team 协作"],
    # 2026-12-10 重做为助理模式：身份 + **小事自办分界线** + 派单/汇报 + 红线 + 台账
    "staff": ["助理模式", "小事自办", "派单", "汇报", "开发模式", "生产模式",
              "台账", "三类红线", "验收", "team-collab"],
}
# 2026-10-16（Agent team 协作能力）加：两个 persona 里各有一段同一份「协作协议短纪律」，
# 除本判据外没有别的机械判据会盯它 —— 一段被删/被改而另一段照旧 = **单边漂移**（看不见）。
TEAM_SECTION_RE = re.compile(r"^## ★ Agent team 协作.*?(?=^## |\Z)", re.M | re.S)
# 该段落必须点名的关键事实（缺任一 ⇒ 队友侧会照着错的前提干活）：
#   `blocked_by` 必须说明"只记录依赖、不驱动流程"（它不会唤醒 owner）；
#   🔴 「不可嵌套」必须写明（实测 `TEAM_LEAD_REQUIRED` 守卫）——否则会设计出跑不起来的多级团队。
TEAM_SECTION_NEEDS = ("blocked_by", "不可嵌套")
# ── persona 模板里的插值变量：**从已装 DSH 探出注册集**（2026-10-18 改；别改回硬编码）──
# 🔴 2026-10-18 事故（本判据当时**假绿**）：DSH 当天 07:54 升级后 `cwd` 不再被注册，而本文件
#    当时硬编码 `ALLOWED_VARS = {"cwd","model"}` ⇒ persona.suffix 里的 `{{cwd}}` 让 dev/prod
#    **两条预设全部起不了会话**（老板实测报错原文）：
#      unknown prompt variable "{{cwd}}" in section "deployment:persona-suffix";
#      registered variables: provider, model
#    而 `预设体检.py` 照旧 PASS rc=0、门禁「预设域」全绿 —— **判据与产线脱节的典型**。
#    ⇒ 白名单是"当前装的 harness 注册了哪些变量"的**函数**，不许硬编码：注册点来自
#    `dsh-agent-loop` 的 `ctx.systemPrompt.variable("名", …)`。探不到（未装/结构变了）
#    ⇒ 退回最小真集 = **fail-closed**（宁可误红，不可漏红）。
DSH_GLOBAL = (Path(os.environ.get("APPDATA", "")) / "npm" / "node_modules"
              / "@deepseek-ai" / "dsh")
VARIABLE_REG_RE = re.compile(r"""systemPrompt\s*\.\s*variable\(\s*["']([A-Za-z0-9_]+)["']""")
MIN_KNOWN_VARS = {"provider", "model"}       # 框架自身注册的（dsh-agent-loop/lib/index.js）
_SCAN_MAX_BYTES = 256 * 1024 * 1024          # 扫描预算（本机实测 1033 文件 / 59 MB / 0.4s）
_SCAN_MAX_FILE = 4 * 1024 * 1024
_registered_cache: tuple[set[str], str] | None = None


def registered_vars() -> tuple[set[str], str]:
    """(本机已装 DSH 注册的提示词变量集, 来源说明)。缓存；探不到 ⇒ 最小真集（fail-closed）。

    ⚠️ 探到时**原样采用、不与最小真集求并** —— 求并会把"未来某个版本把 `model` 删掉"
    这种**移除**方向的变化盖住（那正是硬编码白名单的失效方向）。
    """
    global _registered_cache
    if _registered_cache is not None:
        return _registered_cache
    base = DSH_GLOBAL / "node_modules" / "@deepseek-ai"
    found: set[str] = set()
    files = 0
    budget = _SCAN_MAX_BYTES
    try:
        for js in sorted(base.glob("*/lib/**/*.js")):
            try:
                if budget <= 0 or js.stat().st_size > _SCAN_MAX_FILE:
                    continue
                raw = js.read_bytes()
            except OSError:
                continue
            budget -= len(raw)
            files += 1
            found |= set(VARIABLE_REG_RE.findall(raw.decode("utf-8", "replace")))
    except Exception as exc:                     # 目录不存在 / 权限 / 结构变化
        _registered_cache = (set(MIN_KNOWN_VARS),
                             f"扫描异常（{exc.__class__.__name__}）⇒ 退回最小真集")
        return _registered_cache
    if not found:
        _registered_cache = (set(MIN_KNOWN_VARS), "未探到注册点 ⇒ 退回最小真集")
    else:
        _registered_cache = (set(found), f"扫 {files} 文件探得 {sorted(found)}")
    return _registered_cache

# 已退役的预设包/行 id：残留在文档里会让后来者照着不存在的资产干活（实测踩过："技能不存在"）
RETIRED = ["dsh-invest-preset", "preset-invest", "invest-preset"]

CONSTANT_KEYS = ("agent-instructions", "time-context", "tool-bash", "tool-pwsh",
                 "tool-fs", "tool-fs-search",
                 "tool-jobs", "tool-skill", "command-goal", "tool-goal", "tool-schedule",
                 "planning/plan-mode",
                 "compaction/compaction-basic", "compaction/command-compact",
                 "compaction/tool-result-pruner",
                 "delegation/tool-subagent-control",
                 "delegation/tool-subagent", "delegation/tool-subagent-fork",
                 "tool-ask-user", "tool-todo", "tool-web", "present")


class Block:
    """一个 preset 声明块（从 YAML 文本里按缩进取出的行集合）。"""

    def __init__(self, pid: str, name: str, description: str, order: int, rows: dict,
                 persona: str, suffix: str = "", blocks: dict | None = None):
        self.id = pid
        self.name = name
        self.description = description
        self.order = order
        self.rows = rows          # id -> 值文本（不含 `- id:` 前的缩进）
        self.persona = persona
        self.suffix = suffix      # persona 后缀模板（**默认应为无插值的字面量**，见 §0.9 铁律）
        # 块标量正文（`section: |` 这类）—— **必须单独存**：行值收集会在块标量处停下
        # （否则 persona 正文会被吃进上一行的值），于是"行里有 section 正文"这件事
        # 在 rows 里是**看不见的**。2026-10-12 踩过两次：plan-mode 必填 section 的判据
        # 与它的负例都因此变成假绿。
        self.blocks = blocks or {}


def extract_block(text: str, preset_id: str) -> Block | None:
    """按 loader 声明行 `- id: preset-<id>` 锚定，取到下一个同级 `- id:` 行（或文件尾）。

    ⚠️ 锚点必须带 `preset-` 前缀：文件里还有 `config.id: dev`（8 空格缩进）—— 锚错了会
    把「块缺失」当结论（本轮实测踩过）。
    """
    lines = text.splitlines()
    start = None
    for i, ln in enumerate(lines):
        if re.match(rf"^ {{4}}- id: preset-{re.escape(preset_id)}\s*$", ln):
            start = i
            break
    if start is None:
        return None
    indent = len(lines[start]) - len(lines[start].lstrip())
    end = len(lines)
    for j in range(start + 1, len(lines)):
        ln = lines[j]
        if not ln.strip():
            continue
        cur = len(ln) - len(ln.lstrip())
        if cur == indent and re.match(r"^\s*- id: ", ln):
            end = j
            break
        if cur < indent:
            end = j
            break
    body = lines[start:end]

    def top(field: str, after: int = 0) -> str:
        for ln in body[after:after + 12]:
            m = re.match(rf"^\s*{re.escape(field)}: (.+?)\s*$", ln)
            if m:
                return m.group(1).strip()
        return ""

    # ⚠️ 必须从 `config:` 之后取：声明行自己也有 `name:`（值是包名），先到先得会取错
    cfg_at = next((k for k, ln in enumerate(body) if re.match(r"^\s*config:\s*$", ln)), 0)
    name = top("name", cfg_at)
    description = top("description", cfg_at)
    try:
        order = int(top("order", cfg_at) or "0")
    except ValueError:
        order = -1

    rows: dict[str, str] = {}
    blocks: dict[str, dict[str, str]] = {}     # 行 id -> {键名: 块标量正文}
    persona_lines: list[str] = []
    suffix_tpl = ""
    # 子行（含嵌套 group 的子行）= 缩进比声明行更深的 `- id:`；
    # 嵌套项归到父 group 名下（`planning/plan-mode`）—— 与 §6 工具矩阵的行数口径一致，
    # 也便于报错时点名。实测：dev 33 行 / prod 32 行。
    sub_re = re.compile(r"^(\s+)- id: (\S+)\s*$")
    in_persona = False
    persona_indent = 0
    group_stack: list[tuple[int, str]] = []   # (缩进, 父 group id)
    i = 0
    while i < len(body):
        ln = body[i]
        # ⚠️ 这里**不要**跳过注释行：persona 正文里有许多 `#` 标题，主循环跳注释会把
        #    persona 采成 0 字符（good 用例因此判红过）。跳注释只发生在"行值收集"里。
        if re.match(r"^\s+prefix: \|\s*$", ln):
            in_persona = True
            persona_indent = len(ln) - len(ln.lstrip())
            i += 1
            continue
        if in_persona:
            cur = len(ln) - len(ln.lstrip())
            if ln.strip() and cur <= persona_indent:
                in_persona = False
            else:
                persona_lines.append(ln.strip())
                i += 1
                continue
        # suffix 也是**模板**（会被 `deployment:persona-suffix` 渲染）⇒ 单独收一行留待插值检查
        ms = re.match(r"^\s+suffix: (.+?)\s*$", ln)
        if ms:
            suffix_tpl = ms.group(1).strip()
        m = sub_re.match(ln)
        if m:
            raw_indent = len(m.group(1))
            rid = m.group(2)
            if rid.startswith("preset-"):
                # 声明行自身（块起点，缩进与子行判定重叠）—— 不是子行
                i += 1
                continue
            while group_stack and group_stack[-1][0] >= raw_indent:
                group_stack.pop()
            full = "/".join([g[1] for g in group_stack] + [rid])
            j = i + 1
            vals: list[str] = []
            while j < len(body):
                nxt = body[j]
                if sub_re.match(nxt):
                    break
                m_bs = re.match(r"^(\s*)([A-Za-z_][A-Za-z0-9_]*): \|\s*$", nxt)
                if m_bs:
                    # 块标量开头：主循环继续处理（persona 要特殊处理），但这里**记下它属于谁**
                    # 好让判据能看正文（见 Block.blocks 的注释）
                    pad = len(m_bs.group(1)) + 2
                    bs_body: list[str] = []
                    for k, l2 in enumerate(body[j + 1:]):
                        if sub_re.match(l2):
                            break
                        if l2.strip() and (len(l2) - len(l2.lstrip())) < pad:
                            break
                        nxt2 = body[j + 2 + k] if j + 2 + k < len(body) else None
                        if (not l2.strip() and nxt2 is not None and nxt2.strip()
                                and not sub_re.match(nxt2)
                                and (len(nxt2) - len(nxt2.lstrip())) < pad):
                            break
                        bs_body.append(l2[pad:] if len(l2) >= pad else "")
                    blocks.setdefault(full, {})[m_bs.group(2)] = "\n".join(bs_body).strip()
                    break
                s = nxt.strip()
                # 跳过注释与空行：否则**尾随注释**会被吃进行值 ⇒ 多出"值不一致"的误报
                if s and not s.startswith("#"):
                    vals.append(s)
                j += 1
            rows[full] = " | ".join(vals)
            if "group: true" in rows[full]:
                group_stack.append((raw_indent, rid))
            i = j
            continue
        i += 1
    return Block(preset_id, name, description, order, rows, "\n".join(persona_lines), suffix_tpl,
                 blocks)


def declared_preset_ids(text: str) -> list[str]:
    """声明块 id（`- id: preset-<x>`）按出现顺序。

    ⚠️ 不要写死 ["dev","prod"]：排障期会临时加**二分探针**预设，写死会让"新增/删除预设"
    这类改动把判据弄红（假红）。⇒ **发现**走通用发现，**期望值**另由 PID_NAMES /
    SHARED_EXPECTED_LEN 登记；未登记一律判红（见 check_structure 的「未登记」分支）。
    """
    return [m.group(1) for m in re.finditer(r"^ {4}- id: preset-(\S+)\s*$", text, re.M)]


def load(text: str) -> tuple[dict, list[str]]:
    problems: list[str] = []
    blocks = {}
    for pid in declared_preset_ids(text):
        b = extract_block(text, pid)
        if b is None:
            problems.append(f"声明块缺失：preset `{pid}`")
        else:
            blocks[pid] = b
    return blocks, problems


def require_pair(blocks: dict, problems: list[str]) -> bool:
    if not {"dev", "prod"} <= set(blocks):
        problems.append(f"缺 `dev` / `prod` 声明（实际 {sorted(blocks)}）")
        return False
    return True


def check_structure(text: str, problems: list[str]) -> None:
    # ⚠️ 真实 patch 以一大段注释开头（设计说明），判顶层必须**先剥注释与空行**
    body = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    if not body or not body[0].lstrip().startswith("- insert:"):
        problems.append(f"patch 顶层不是 `- insert:`（首行 = {body[0][:60] if body else '<空>'}）")
    # 顶层条目 = 恰好 4 空格缩进的 `- id: preset-*`（子行 ≥10 空格）
    # ⚠️ 不要在这里再加捕获组 —— `findall` 有组时只返回组内容（第一版因此把
    #    「顶层行数 = 66」（实际是匹配到的字面量个数）当成判据，被 good 用例揪出）
    n_rows = len(re.findall(r"^ {4}- id: preset-\S+", text, re.M))
    blocks, _ = load(text)
    for pid, b in blocks.items():
        if not b.rows:
            problems.append(f"`{pid}` 没有解析到任何子行")
        # 未登记的预设 id ⇒ **判红**（fail-closed）。旧版这里是 `SHARED_EXPECTED_LEN[pid]` 直取：
        # 新增一个预设会让判据 **KeyError 崩掉**而不是判红 —— "崩掉"比"红"更难查（没有原因可读）。
        if pid not in PID_NAMES or pid not in SHARED_EXPECTED_LEN:
            problems.append(
                f"🔴 未登记的预设 id `{pid}` —— 要么在 PID_NAMES / SHARED_EXPECTED_LEN 里登记期望值"
                f"（**临时诊断预设也一样登记**），要么从 patch 里删掉（登记口径见该表处注释）")
        if pid in PID_NAMES and b.name != pid and PID_NAMES[pid] != b.name:
            problems.append(f"`{pid}` 的 name=`{b.name}`（期望 {PID_NAMES[pid]}）")
        if not b.description.strip():
            problems.append(f"`{pid}` 缺 description")
        want_rows = SHARED_EXPECTED_LEN.get(pid)
        if want_rows is not None and len(b.rows) != want_rows:
            problems.append(f"`{pid}` 子行数 = {len(b.rows)}（期望 {want_rows}）")
        # 共用行清单对三个正式模式都判（2026-12-10 起 staff 也必须是 32 行全集）
        if pid in ("dev", "prod", "staff"):
            for key in CONSTANT_KEYS:
                if key not in b.rows:
                    problems.append(f"`{pid}` 缺共用行 `{key}`")
        # 助理模式：底座行必须齐 + 必须可写 + 闸门行必须在册但禁用 + 危险行必须没有
        if pid == "staff":
            for key in sorted(STAFF_REQUIRED - set(b.rows)):
                problems.append(f"🔴 `staff` 缺必备行 `{key}`（助理模式的接口/自办/派单/验收底座）")
            for key in sorted(set(b.rows) & STAFF_FORBIDDEN):
                problems.append(f"🔴 `staff` 不该有行 `{key}`（只归开发模式的插件作者-验证循环）")
            fs = b.rows.get("tool-fs", "")
            if "write: false" in fs or "edit: false" in fs:
                problems.append("🔴 `staff` 的 `tool-fs` 不能只读 —— 助理模式要能自己把小事做掉"
                                "（写 `工作区\\` / `报告\\` / 台账）")
            for key in STAFF_PLUGIN_ROWS_OFF:
                v = b.rows.get(key, "")
                if not v:
                    problems.append(f"🔴 `staff` 缺行 `{key}`（与 prod 同构：在册但禁用）")
                elif "disabled: true" not in v:
                    problems.append(f"🔴 `staff` 的 `{key}` 必须 `disabled: true` —— "
                                    "装/卸 bundle 是改预设的闸门，不交给助理")
        for rid, val in b.rows.items():
            if rid.startswith("group:") or re.match(r"^(true|false)$", val):
                problems.append(f"`{pid}` 行 `{rid}` 值可疑（疑似 YAML 被压平）：{val[:60]}")
        # 🔴 **必填 Config** 判据（2026-10-12 截图实锤的教训）：
        #   `@deepseek-ai/dsh-plan-mode` 要求 `section` **必填非空**；三个预设都省了它
        #   ⇒ **三条预设全部激活失败**（设置页"加载失败"），而 Loader 声明行照样 active
        #   —— 因为 registry 的 activate() 把异常吞进 record.broken，不抛给 Loader。
        #   这类失败只有"插件自己 schema 校验"会报，所以必须按**已知必填项**逐条判。
        if "planning/plan-mode" in b.rows:
            sec = b.blocks.get("planning/plan-mode", {}).get("section", "")
            # 判"真的有非空正文"：`section: |` 的**正文**在 b.blocks 里（行值里看不见 —— 见 Block 注释）
            if len(sec) < 500:
                problems.append(f"🔴 `{pid}` 的 `plan-mode.section` 必填非空，"
                                f"当前正文 {len(sec)} 字符 ⇒ 整条预设会激活失败")
    if n_rows != len(blocks):
        problems.append(f"声明行数 = {n_rows}（解析成功 {len(blocks)}）—— 有声明块没解析出来")


def check_diff(blocks: dict, problems: list[str]) -> tuple[set, set]:
    """行集 + 值级比对（**逐预设对**；2026-11-02 起三个预设）。

    口径（2026-10-12 定 dev↔prod；2026-11-02 扩到三个）：
      · dev↔prod：行集相同，差异只允许 `tool-cordis` / `tool-presentation` 的存在性
        与三行 `disabled`（编排 ×2 + 装插件）；
      · dev↔staff：staff = dev 去掉 `tool-cordis` + 4 行禁用（编排 ×2 / 装插件 ×2）；
      · prod↔staff：**行集合完全相同**，只差 persona 文本（2026-12-10 起）；
        —— 差异必须**恰好**等于 PAIR_DIFF 声明；
      · 除声明外，任何共有行的值不一致都是**漂移**（含配置值、provider 结构）。
    """
    if not {"dev", "prod", "staff"} <= set(blocks):
        problems.append(f"缺预设声明（实际 {sorted(blocks)}）—— 期望 dev / prod / staff 三条")
        return set(), set()
    for (a, b), spec in PAIR_DIFF.items():
        ba, bb = blocks[a], blocks[b]
        a_only = set(ba.rows) - set(bb.rows)
        b_only = set(bb.rows) - set(ba.rows)
        if a_only != spec["a_only"]:
            problems.append(f"{a} 独有的行 = {sorted(a_only)}（期望 {sorted(spec['a_only'])}）")
        if b_only != spec["b_only"]:
            problems.append(f"{b} 独有的行 = {sorted(b_only)}（期望 {sorted(spec['b_only'])}）")
        for rid in sorted(set(ba.rows) & set(bb.rows)):
            if rid in spec["value_exempt"]:
                continue          # persona：文本本就不同，由 check_personas 单独判
            va, vb = ba.rows[rid], bb.rows[rid]
            if va == vb:
                continue
            da = "disabled: true" in va
            db = "disabled: true" in vb
            if da != db and rid in spec["enable_diff"]:
                continue          # 声明过的启用差异：dev 开 / prod 禁
            if da != db:
                problems.append(f"共有行 `{rid}` 的启用状态单边不同但未声明：{a}="
                                f"{'禁用' if da else '启用'} / {b}={'禁用' if db else '启用'}")
                continue
            problems.append(f"共有行 `{rid}` 值不一致：\n      {a}={va[:100]}\n      {b}={vb[:100]}")
    return (set(blocks["dev"].rows) - set(blocks["prod"].rows),
            set(blocks["prod"].rows) - set(blocks["dev"].rows))


def check_semantics(blocks: dict, problems: list[str]) -> None:
    if not require_pair(blocks, problems):
        return
    dev, prod = blocks["dev"], blocks["prod"]
    # 生产模式：必须**没有**装插件能力
    if "disabled: true" not in prod.rows.get("tool-plugin-manager", "x"):
        problems.append("🔴 生产模式的 `tool-plugin-manager` 未禁用（＝生产能改自己的预设，越权）")
    # 开发模式：必须**有**
    if "disabled: true" in dev.rows.get("tool-plugin-manager", ""):
        problems.append("🔴 开发模式的 `tool-plugin-manager` 被禁用（＝改不了预设，能力缺失）")
    if "tool-cordis" not in dev.rows:
        problems.append("开发模式缺 `tool-cordis`（插件/composition 作者循环）")
    if "customSkillDirs" not in dev.rows.get("skill-filesystem", ""):
        problems.append("开发模式缺 `skill-filesystem.customSkillDirs`（预设作者技能）")
    else:
        # 🔴 2026-10-12 实测教训：这条路径表达式**不能依赖 bundle 相对解析** ——
        #   `@deepseek-ai/dsh-agent-preset` 在 ~\.dsh\profiles\node_modules 下不存在
        #   （只有 junction 到全局安装）⇒ 照抄内置 cordis 的 `createRequire(baseUrl)` 会
        #   MODULE_NOT_FOUND 抛错，审计把**整条预设**判失败。
        #   ⚠️ 这是**潜伏**风险（本机解析实测），**不是** 10-12「加载失败」的成因：那次
        #   **三条预设全失败**（含没有本行的探针），真因是 plan-mode.section 必填非空。
        #   两件事各留一组判据：本组 + check_structure 的必填 Config。
        #   口径：必须锚定 APPDATA 全局安装 + 必须带 catch 兜底。
        cfg = dev.rows.get("skill-filesystem", "")
        if "APPDATA" not in cfg:
            problems.append("🔴 dev 的 `customSkillDirs` 未锚定全局安装（缺 APPDATA）——"
                            "本机实测 bundle 相对解析会 MODULE_NOT_FOUND 并拖垮整条预设")
        if "catch" not in cfg:
            problems.append("🔴 dev 的 `customSkillDirs` 没有求值失败兜底（catch）——"
                            "表达式一抛错，整条预设挂载即失败")
        if "createRequire(baseUrl)" in cfg:
            problems.append("🔴 dev 的 `customSkillDirs` 仍在用 `createRequire(baseUrl)`"
                            "（bundle 相对解析，本机实测 MODULE_NOT_FOUND）")
    if "tool-cordis" in prod.rows:
        problems.append("生产模式不该有 `tool-cordis`")
    # 2026-11-10 0.2.2 重同步：tool-presentation 已废弃 ⇒ 生产改挂官方 tool-executor-ptc
    if "tool-executor-ptc" not in prod.rows:
        problems.append("生产模式缺 `tool-executor-ptc`（0.2.2 起 PTC 呈现/长输出压缩的官方做法）")
    if "tool-presentation" in prod.rows:
        problems.append("生产模式仍挂已废弃的 `tool-presentation`"
                        "（0.2.2 起改用 `tool-executor-ptc`）")
    if "tool-executor-ptc" in dev.rows:
        problems.append("开发模式不该有 `tool-executor-ptc`（差异表里没声明）")
    if "disabled: true" not in prod.rows.get("delegation/tool-workflow", "disabled: true"):
        problems.append("生产模式的 `delegation/tool-workflow` 应为禁用（重编排只归开发模式）")
    # ── 助理模式（2026-12-10 老板令重做）：可写 + 闸门关闭 + 无 cordis ──
    staff = blocks.get("staff")
    if staff is not None:
        fs = staff.rows.get("tool-fs", "")
        if "read: false" in fs:
            problems.append("🔴 助理模式的 `tool-fs` 不该关读（查证/验收都要读）")
        for key in STAFF_PLUGIN_ROWS_OFF:
            if "disabled: true" not in staff.rows.get(key, ""):
                problems.append(f"🔴 助理模式的 `{key}` 必须禁用（改预设的闸门只归开发模式）")
        for key in sorted(set(staff.rows) & STAFF_FORBIDDEN):
            problems.append(f"🔴 助理模式带有 `{key}` —— 只归开发模式的插件作者-验证循环")


def check_team_protocol(blocks: dict, problems: list[str]) -> tuple[int, int]:
    """两个 persona 里的「Agent team 协作」段必须**逐字成对** + 点名两条硬事实。

    > 2026-10-16 新增（老板拍板加"跨模式拉队友"能力同日）。
    > 为什么必须机械判：这段是**散文** —— 只改一侧不会让工具矩阵漂移（行集/值全都不变），
    > `check_diff` / `check_semantics` 一条都不会红，于是「开发模式能拉人、生产模式那段没了」
    > 这种不对称会静默存在。口径写在 `PERSONA_KEYWORDS` 里只能判"关键词还在"，
    > 判不了"两边不一样" ⇒ 这里补一条**成对比对**。
    """
    lens = (0, 0)
    if not require_pair(blocks, []):
        return lens
    secs: dict[str, str] = {}
    for pid in ("dev", "prod"):
        m = TEAM_SECTION_RE.search(blocks[pid].persona)
        if m is None:
            problems.append(f"🔴 `{pid}` persona 缺「Agent team 协作」段"
                            f"（2026-10-16 能力；照另一侧补齐，别单边删）")
            continue
        secs[pid] = m.group(0).strip()
    if len(secs) == 2:
        lens = (len(secs["dev"]), len(secs["prod"]))
        if secs["dev"] != secs["prod"]:
            problems.append(
                f"🔴 两个 persona 的「Agent team 协作」段**不是逐字相同**"
                f"（dev {lens[0]} 字符 / prod {lens[1]} 字符）—— 单边改动＝漂移；"
                f"要么两侧同改，要么把差异登记成声明过的差异")
        for pid, sec in secs.items():
            for need in TEAM_SECTION_NEEDS:
                if need not in sec:
                    problems.append(f"🔴 `{pid}` 的协作段缺关键事实「{need}」"
                                    f"（不可嵌套建团 / blocked_by 不驱动流程 是实测约束）")
    return lens


def check_personas(blocks: dict, problems: list[str]) -> tuple[int, int]:
    lens = (0, 0)
    if not require_pair(blocks, []):
        return lens
    dev, prod = blocks["dev"], blocks["prod"]
    lens = (len(dev.persona), len(prod.persona))
    # 2026-11-02：长度/关键词/插值判据覆盖**全部**已登记预设（含 staff），不再只判 dev/prod
    for pid in sorted(blocks):
        if len(blocks[pid].persona) < 800:
            problems.append(f"{pid} persona 过短（{len(blocks[pid].persona)} 字符）"
                            f"—— 疑似前缀块解析失败")
    if dev.persona == prod.persona:
        problems.append("两个 persona 完全相同（身份没分开）")
    if "staff" in blocks and (blocks["staff"].persona == dev.persona
                              or blocks["staff"].persona == prod.persona):
        problems.append("助理 persona 与 dev/prod 完全相同（身份没分开）")
    for pid, b in blocks.items():
        if pid in PERSONA_MIN_EXEMPT:
            continue
        for kw in PERSONA_KEYWORDS.get(pid, []):
            if kw not in b.persona:
                problems.append(f"`{pid}` persona 缺关键词「{kw}」")
        # ⚠️ 插值检查必须覆盖 **prefix 与 suffix 两处** —— 2026-10-18 事故正出在 suffix：
        #    只查 prefix 会漏掉"suffix 里写了个未注册变量"，而它的后果是**整条预设起不了会话**。
        allowed, _src = registered_vars()
        for field, txt in (("prefix", b.persona), ("suffix", b.suffix)):
            bad = set(re.findall(r"\{\{\s*([A-Za-z0-9_]+)\s*\}\}", txt))
            unknown = bad - allowed
            if unknown:
                problems.append(f"`{pid}` persona.{field} 含未注册插值变量 {sorted(unknown)}"
                                f"（本机已装 DSH 注册的只有 {sorted(allowed)}；"
                                f"渲染失败 ⇒ **会话起不来**，不是静默降级）")
    return lens


def check_refs(problems: list[str]) -> dict:
    facts = {}
    for rel in (".agents/docs/投资系统总纲.md", ".agents/skills/dev-mode/SKILL.md",
                ".agents/skills/prod-mode/SKILL.md", ".agents/skills/staff-mode/SKILL.md",
                ".agents/skills/mode-preset/SKILL.md",
                # 2026-10-16：协作协议正本（两个 persona 都点名它；缺了就是"照着不存在的技能干活"）
                ".agents/skills/team-collab/SKILL.md",
                ".dsh/skills/dev-mode/SKILL.md", ".dsh/skills/prod-mode/SKILL.md",
                ".dsh/skills/staff-mode/SKILL.md"):
        p = ROOT / rel
        if not p.exists():
            problems.append(f"缺引用资产：{rel}")
        else:
            facts[rel] = p.stat().st_size
    zong = ROOT / ".agents/docs/投资系统总纲.md"
    if zong.exists():
        t = zong.read_text(encoding="utf-8", errors="replace")
        if "三模式" not in t:
            problems.append("总纲缺「三模式」设计节（2026-11-02 起 dev/prod/staff 三条）")
        for pid in ("dev", "prod", "staff"):
            if f"`{pid}`" not in t:
                problems.append(f"总纲未登记预设 id `{pid}`")
    # 退役 bundle 名不应残留在**交付正本**里（技能/文档/声明）——
    # 只扫当前在役资产，不扫历史留痕目录（工作区/报告/快照说明），否则会把"当时确实这么叫"
    # 的历史记录也判红（那些是证据，不该改）。
    hits = []
    scan = [ROOT / "AGENTS.md", ROOT / ".dsh" / "README.md", PATCH]
    scan += sorted((ROOT / ".agents" / "docs").glob("*.md"))
    scan += sorted((ROOT / ".agents" / "skills").glob("*/SKILL.md"))
    for f in scan:
        if not f.is_file():
            continue
        try:
            txt = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for r in RETIRED:
            if r in txt:
                hits.append(f"{f.relative_to(ROOT)} → `{r}`")
    facts["retired_hits"] = hits
    return facts


def check_source(text: str, problems: list[str], label: str) -> None:
    """对一段 patch 文本跑全部结构/差异/语义/persona 判据（供 --self-test 复用）。"""
    sub: list[str] = []
    check_structure(text, sub)
    blocks, loadp = load(text)
    sub.extend(loadp)
    check_diff(blocks, sub)
    check_semantics(blocks, sub)
    check_personas(blocks, sub)
    check_team_protocol(blocks, sub)
    if label != "real":
        problems.extend(f"[{label}] {s}" for s in sub)
    else:
        problems.extend(sub)


# ── 真渲染判据：把本 bundle 贡献的提示词文本喂给**已装 DSH 自己的渲染器**跑一遍 ──
# 为什么必须有它（2026-10-18 事故的机制性教训）：白名单/正则只能证明"名字在我以为的集合里"，
# 只有真渲染能证明"**这套 harness 会接受这段文本**"。白名单看不见的还有两类：
#   ① 畸形引用（`{{a b}}` / `{{x}`）—— 渲染器同样抛错；
#   ② **已注册但本次装配取值为 undefined** 的变量（provider/model 取自 `context.agent?.options`，
#      非 agent 装配下可能是 undefined ⇒ 抛 "has no value for this assembly"）。
# 而渲染抛错 = 会话起不来，**Loader 行照样 active**（activate() 把异常吞进 record.broken）
# ⇒ 只能靠真跑抓；这类"声明全绿、真跑就死"正是本仓反复踩的坑。
RENDER_PROBE_JS = r"""
const { pathToFileURL } = await import("node:url");
const fs = await import("node:fs");
const [modPath, payloadPath] = process.argv.slice(2);
const { renderPrompt } = await import(pathToFileURL(modPath).href);
const payload = JSON.parse(fs.readFileSync(payloadPath, "utf8"));
const variables = {};
for (const name of payload.variables) variables[name] = "probe";
const out = [];
for (const item of payload.items) {
  try {
    const text = renderPrompt({ sections: [{ name: item.name, text: item.text }], variables });
    out.push({ name: item.name, ok: true, chars: text.length });
  } catch (error) {
    out.push({ name: item.name, ok: false, error: String((error && error.message) || error) });
  }
}
process.stdout.write(JSON.stringify(out));
"""


def render_probe(items: list[tuple[str, str]]) -> tuple[list[str], str]:
    """真渲染 items=[(名字, 文本)] → (problems, 说明)。

    node 或渲染器不在 ⇒ 返回 SKIP（**不判红**：别的机器/裁剪部署不该因此假红），
    但说明会进 facts —— 静默跳过不许伪装成"验过了"。
    """
    node = shutil.which("node")
    mod = (DSH_GLOBAL / "node_modules" / "@deepseek-ai" / "dsh-system-prompt"
           / "lib" / "index.js")
    if not node:
        return [], "SKIP：PATH 里没有 node"
    if not mod.is_file():
        return [], f"SKIP：渲染器不在（{mod}）"
    variables, _src = registered_vars()
    tmp = Path(tempfile.mkdtemp(prefix="preset-render-"))
    try:
        (tmp / "probe.mjs").write_text(RENDER_PROBE_JS, encoding="utf-8")
        (tmp / "payload.json").write_text(json.dumps(
            {"variables": sorted(variables),
             "items": [{"name": n, "text": t} for n, t in items]},
            ensure_ascii=False), encoding="utf-8")
        proc = subprocess.run([node, str(tmp / "probe.mjs"), str(mod), str(tmp / "payload.json")],
                              capture_output=True, timeout=120)
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", "replace").strip()[:300]
            return [f"真渲染探针自身失败（rc={proc.returncode}）：{err}"], "探针失败"
        results = json.loads(proc.stdout.decode("utf-8", "replace"))
    except Exception as exc:
        return [f"真渲染探针无法执行（{exc.__class__.__name__}: {exc}）"], "探针异常"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    problems = [f"🔴 `{r['name']}` 的提示词文本**过不了本机 DSH 的渲染器**（会话起不来）："
                f"{r['error']}" for r in results if not r.get("ok")]
    return problems, f"真渲染 {len(results)} 段（变量 {sorted(variables)}）"


def probe_items(blocks: dict) -> list[tuple[str, str]]:
    """本 bundle 贡献的**全部**提示词文本（prefix / suffix / 各 `section: |` 块标量）。"""
    items: list[tuple[str, str]] = []
    for pid, b in sorted(blocks.items()):
        if b.persona:
            items.append((f"preset-{pid}:persona-prefix", b.persona))
        if b.suffix:
            items.append((f"preset-{pid}:persona-suffix", b.suffix))
        for rid, scalars in sorted(b.blocks.items()):
            for key, txt in sorted(scalars.items()):
                if txt:
                    items.append((f"preset-{pid}:{rid}.{key}", txt))
    return items


# 预设 id → 显示名。**未登记的 id 一律判红**（临时诊断预设也要登记）—— 2026-10-13 口径。
PID_NAMES = {"dev": "开发模式", "prod": "生产模式", "staff": "助理模式"}


def self_test() -> int:
    """负例自证：每条负例都必须被**判红**，否则判据本身失效。"""
    real = PATCH.read_text(encoding="utf-8")
    cases: list[tuple[str, str]] = []
    cases.append(("good", real))
    cases.append(("prod-gains-plugin-manager", real.replace(
        "          # ★ 生产模式**不给**装插件的能力（改预设只归开发模式）\n"
        "          - id: tool-plugin-manager\n"
        "            name: '@deepseek-ai/dsh-plugin-manager/tools'\n"
        "            disabled: true",
        "          - id: tool-plugin-manager\n"
        "            name: '@deepseek-ai/dsh-plugin-manager/tools'")))
    cases.append(("dev-loses-cordis", real.replace(
        "          # ★ 开发模式独有：Cordis 开发工具（插件 / composition 的作者-验证循环）\n"
        "          - id: tool-cordis\n"
        "            name: '@deepseek-ai/dsh-tool-cordis'\n", "")))
    # 2026-11-10 0.2.2 重同步：prod 行从 tool-presentation(mode:ptc) 换成 tool-executor-ptc。
    # 负例 = 把这一行摘掉 ⇒ 生产模式的 PTC 呈现能力缺失必须判红。
    _ptc_exec = (
        "          # ★ 生产模式独有：PTC 工具执行（长 CLI 输出压缩；0.2.2 起 tool-presentation 废弃，直接用 executor）\n"
        "          - id: tool-executor-ptc\n"
        "            name: '@deepseek-ai/dsh-tool-executor-ptc'\n"
    )
    assert _ptc_exec in real, "自检用例 prod-loses-ptc-executor 的 mutation 锚点不存在"
    cases.append(("prod-loses-ptc-executor", real.replace(_ptc_exec, "", 1)))
    cases.append(("shared-row-drift", real.replace(
        "          - id: tool-todo\n            name: '@deepseek-ai/dsh-tool-todo'\n"
        "            config:\n              allowParallelInProgress: true",
        "          - id: tool-todo\n            name: '@deepseek-ai/dsh-tool-todo'\n"
        "            config:\n              allowParallelInProgress: false", 1)))
    cases.append(("persona-shrunk", re.sub(r"(^\s+)prefix: \|\n(?:.*\n)*?\1suffix:",
                                           r"\1prefix: short\n\1suffix:", real, count=1, flags=re.M)))
    # 2026-10-18 事故回归：suffix 里塞回 `{{cwd}}`（老板实测报错原文）必须判红。
    # ⚠️ 修复后文件里**已无** `{{cwd}}` ⇒ 必须靠**插入**造负例，并断言 mutation 真生效
    #    （"负例造假本身就是一类 bug" —— 2026-10-12 教训；旧写法 `replace("{{cwd}}", …)`
    #     在修复后会退化成**空操作**，自检就假绿了）。
    old_suffix = ("suffix: 你的工作目录以运行时上下文的 Current working directory 为准"
                  "（本仓 = E:\\A-data）。")
    assert real.count(old_suffix) == 3, f"persona-interp 锚点失效（找到 {real.count(old_suffix)} 处）"
    cases.append(("persona-interp",
                  real.replace(old_suffix, "suffix: 你的工作目录是 {{cwd}}。", 1)))
    # 反向控制（expect-green）：`{{model}}` 是**本机真注册**的变量 ⇒ 白名单不该误红。
    # 没有这条，把白名单写空（什么变量都判红）也能"自检全过"。
    cases.append(("ok:persona-uses-model",
                  real.replace(old_suffix, "suffix: 你的工作目录是 {{model}}。", 1)))
    # 2026-10-12 实测教训的负例：把 customSkillDirs 的兜底/锚点拿掉，必须被判红
    cases.append(("skilldirs-no-fallback", real.replace("} catch { return []; } })()", "} })()")))
    cases.append(("skilldirs-bundle-relative", real.replace(
        "const base = p.join(process.env.APPDATA, 'npm', 'node_modules', '@deepseek-ai', 'dsh',"
        " 'node_modules', '@deepseek-ai', 'dsh-agent-preset', 'package.json');",
        "const base = baseUrl;")))
    # 2026-10-12 截图实锤的负例：plan-mode 的 `section: |` 只有空正文 ⇒ 整条预设激活失败。
    # ⚠️ 两个坑都踩过：① 只删一句正文、块仍有 2 千字符，判据当然不红；
    #    ② 用 `(?:.*\n)*?` 凑正则匹配不到（mutation 其实是空操作）。
    #    这里改成**先断言 mutation 真的生效**，再判红 —— 负例造假本身就是一类 bug。
    def _empty_plan_section(text: str) -> str:
        src = text.splitlines()
        for idx, line in enumerate(src):
            if line.strip() == "- id: plan-mode":
                for j in range(idx + 1, min(idx + 8, len(src))):
                    if src[j].strip() == "section: |":
                        k = j + 1
                        while k < len(src) and (not src[k].strip()
                                                or len(src[k]) - len(src[k].lstrip()) > len(src[j]) - len(src[j].lstrip())):
                            src[k] = ""
                            k += 1
                        return "\n".join(src) + "\n"
        return text

    emptied = _empty_plan_section(real)
    assert emptied != real, "自检用例 plan-mode-empty-section 的 mutation 未生效"
    cases.append(("plan-mode-empty-section", emptied))
    # 2026-10-13 立（删探针时）：**未登记的预设 id 必须判红**。
    # 旧版对未知 pid 是 `SHARED_EXPECTED_LEN[pid]` 直取 ⇒ 新增预设会让判据 KeyError **崩掉**
    # （rc=1 却没有原因可读），而不是判红 —— 这是"判据自己失效"的典型。
    assert real.endswith("\n"), "patch 结尾无换行 —— unregistered-preset 用例追加会粘行"
    cases.append(("unregistered-preset", real + (
        "    - id: preset-xyz\n"
        "      name: '@deepseek-ai/dsh-agent-preset'\n"
        "      config:\n"
        "        id: xyz\n"
        "        name: 临时预设\n"
        "        description: 未在 PID_NAMES / SHARED_EXPECTED_LEN 里登记\n"
        "        order: 9\n"
        "        plugins:\n"
        "          - id: persona\n"
        "            name: '@deepseek-ai/dsh-persona'\n"
        "            config:\n"
        "              prefix: |\n"
        "                临时预设，用来证明「未登记会被判红」。\n")))

    # ── staff（助理模式，2026-12-10 重做）的负例 ──
    # 判据口径：助理**可写**但**不能**拿到插件闸门 / cordis；缺底座行、人格坏、值漂移也必须判红。
    # ⚠️ 只改 staff 那一段（前两段是 dev/prod，改错段就不是"staff 漂移"了）。
    idx = real.index("    - id: preset-staff")
    staff_head, staff_tail = real[:idx], real[idx:]

    def _staff_mut(old: str, new: str, label: str) -> str:
        assert old in staff_tail, f"staff 负例 {label} 锚点失效（mutation 会是空操作）"
        return staff_head + staff_tail.replace(old, new, 1)

    # ① 闸门被打开（把 disabled 去掉）⇒ 必红
    cases.append(("staff-plugin-manager-enabled", _staff_mut(
        "          - id: tool-plugin-manager\n"
        "            name: '@deepseek-ai/dsh-plugin-manager/tools'\n"
        "            disabled: true\n",
        "          - id: tool-plugin-manager\n"
        "            name: '@deepseek-ai/dsh-plugin-manager/tools'\n", "plugin-gate")))
    # ② 助理被改回只读（违背"简单事情自己就做掉"）⇒ 必红
    cases.append(("staff-fs-readonly", _staff_mut(
        "          - id: tool-fs\n            name: '@deepseek-ai/dsh-tool-fs'\n",
        "          - id: tool-fs\n            name: '@deepseek-ai/dsh-tool-fs'\n"
        "            config:\n              read: true\n              write: false\n"
        "              edit: false\n", "fs-readonly")))
    # ③ 拿到 dev 独有的 cordis ⇒ 必红
    cases.append(("staff-gains-cordis", _staff_mut(
        "          - id: present\n",
        "          - id: tool-cordis\n"
        "            name: '@deepseek-ai/dsh-tool-cordis'\n"
        "          - id: present\n", "cordis")))
    # ④ 丢掉自办能力面（子代理）⇒ 必红
    cases.append(("staff-loses-subagent", _staff_mut(
        "              - id: tool-subagent\n", "              - id: tool-subagent-x\n",
        "subagent")))
    cases.append(("staff-loses-ask-user", _staff_mut(
        "          - id: tool-ask-user\n            name: '@deepseek-ai/dsh-tool-ask-user'\n",
        "", "ask-user")))
    cases.append(("staff-persona-broken", _staff_mut("小事自办", "随便做", "persona-keyword")))
    cases.append(("staff-shared-row-drift", _staff_mut(
        "              allowParallelInProgress: true\n",
        "              allowParallelInProgress: false\n", "shared-row-drift")))

    results = []
    codes = {"good": 0}

    # 2026-10-16 立（Agent team 协作段）：**单边漂移必须判红**。
    # ⚠️ 两侧的段标题**文本完全相同**（只有 YAML 缩进不同）⇒ `str.replace(mark, new)` 会
    #    **两侧一起改**（那样就不是"单边"了，负例失去意义）；且首版写死锚点字符串时缩进抄错，
    #    被下面这条断言当场拦住（负例造假本身就是一类 bug —— 2026-10-12 踩过）。
    #    ⇒ 这里只改**第一处**（文件顺序 = dev 在前）。
    dev_mark = next((ln for ln in real.splitlines() if ln.strip().startswith("## ★ Agent team 协作")), "")
    assert real.count(dev_mark) == 2, f"协作段标题应为两份（dev/prod 各一）：{real.count(dev_mark)}"
    mixed = real.replace(dev_mark, dev_mark.replace("Agent team 协作", "团队协作"), 1)
    dev_only_renamed = real[:real.index(dev_mark)] + mixed[real.index(dev_mark):]
    assert dev_only_renamed.count("团队协作") == 1 and real.count(dev_mark) == 2, \
        "单边改名用例的 mutation 未生效（两侧被一起改了 = 空操作）"
    cases.append(("team-section-dev-renamed", dev_only_renamed))
    # 🔴 2026-10-22 修：锚点原为 `mode` **一律显式**（省略＝继承我的模式）`，而协作段在
    #    2026-10-21（插件 v24 轮）改成了 `（省略＝继承；未知 id fail-closed 并列出可用 id）`
    #    ⇒ 本自检**恒红而无人知** —— 因为门禁跑本域不带 `--self-test`
    #    （现由「判据自检（汇总）」域执行，见 `质检\已知陷阱` 与 `自检覆盖.py`）。
    #    教训：锚点抄的是别人的文案，文案一改就失效 ⇒ 取**语义上必要**的最短子串，
    #    并保留"锚点缺失"断言（它会直接给出原因，而不是静默）。
    prod_body = "（省略＝继承；未知 id fail-closed 并列出可用 id）"
    assert real.count(prod_body) >= 2, "prod 侧协作段锚点缺失 —— 单边漂移用例锚点失效"
    cases.append(("team-section-prod-altered", real.replace(
        prod_body, "（省略即继承；未知 id 由宿主兜底）", 1)))

    def expect_red(label: str) -> bool:
        """`good` 与 `ok:` 前缀是**反向控制**（期望不红），其余负例一律期望红。"""
        return label != "good" and not label.startswith("ok:")

    for label, text in cases:
        problems: list[str] = []
        check_source(text, problems, label)
        red = len(problems) > 0
        results.append((label, red, problems[:2]))
    ok = all(red == expect_red(label) for label, red, _ in results)
    # 真渲染判据也自证两向：事故原文必须抛错 / 修复后文本必须渲染得出来。
    # （它不挂在 check_source 里 —— 每次自检只该跑一次 node；故在此单独自证。）
    blocks, _ = load(real)
    rp_bad, note_bad = render_probe([("事故原文 suffix", "你的工作目录是 {{cwd}}。")])
    rp_good, note_good = render_probe(probe_items(blocks))
    print("== 预设体检 --self-test（负例必须判红）==")
    for label, red, sample in results:
        expect = "红" if expect_red(label) else "不红"
        mark = "PASS" if (red == expect_red(label)) else "FAIL"
        print(f"  {mark}  {label:26s} 期望{expect} 实际{'红' if red else '不红'}"
              + (f"  例：{sample[0][:80]}" if sample else ""))
    print(f"  {'PASS' if rp_bad else 'FAIL'}  {_wljust('真渲染:事故原文', 26)} 期望红 实际"
          f"{'红' if rp_bad else '不红'}  {note_bad}"
          + (f"  例：{rp_bad[0][:90]}" if rp_bad else ""))
    print(f"  {'PASS' if not rp_good else 'FAIL'}  {_wljust('真渲染:修复后文本', 26)} 期望不红 实际"
          f"{'红' if rp_good else '不红'}  {note_good}"
          + (f"  例：{rp_good[0][:90]}" if rp_good else ""))
    ok = ok and bool(rp_bad) and not rp_good

    # ── 2026-11-07 新增：装配落地一致 / 重载登记 两条判据也要能红（治"改了 yml 以为生效"）──
    def _lvl(res: list[tuple[str, str]]) -> bool:
        return any(lv == "FAIL" for lv, _ in res)

    sc: list[tuple[str, bool, bool]] = []      # (名, 实测有 FAIL, 期望有 FAIL)
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        a = tdp / "a.yml"
        a.write_text("同一份源", encoding="utf-8")
        b = tdp / "b.yml"
        b.write_text("另一份落地（旧拷贝）", encoding="utf-8")
        sha_a = _sha256(a)
        sc.append(("装配:落地同 sha 不红", judge_install_copy(sha_a, [("web", a)]) and _lvl(
            judge_install_copy(sha_a, [("web", a)])), False))
        sc.append(("装配:落地不同 sha 判红", _lvl(judge_install_copy(sha_a, [("web", b)])), True))
        sc.append(("装配:落地文件缺失判红", _lvl(judge_install_copy(sha_a, [("web", tdp / "无.yml")])), True))
    sc.append(("装配:未装任何 profile 不红（只 WARN）", _lvl(judge_install_copy("S", [])), False))
    good_st = {"source_sha256": "S1", "persona_expect": ["47 域"], "new_session_verified_at": "t"}
    sc.append(("登记:同 sha 且期望在场 不红",
               _lvl(judge_reconcile_state(good_st, "S1", "门禁 --dev 47 域")), False))
    sc.append(("登记:缺登记文件判红", _lvl(judge_reconcile_state(None, "S1", "47 域")), True))
    sc.append(("登记:源 sha 变了判红",
               _lvl(judge_reconcile_state({**good_st, "source_sha256": "S0"}, "S1", "47 域")), True))
    sc.append(("登记:persona_expect 空判红",
               _lvl(judge_reconcile_state({**good_st, "persona_expect": []}, "S1", "47 域")), True))
    sc.append(("登记:期望串不在源文本判红",
               _lvl(judge_reconcile_state(good_st, "S1", "文案里没有那个数")), True))
    for label, got, want in sc:
        mark = "PASS" if got == want else "FAIL"
        print(f"  {mark}  {label:26s} 期望{'红' if want else '不红'} 实际{'红' if got else '不红'}")
    ok = ok and all(got == want for _, got, want in sc)
    print(f"==> {'自检通过' if ok else '自检失败'}（{len(cases)} 例 + 真渲染 2 例 + 装配 {len(sc)} 例）")
    return 0 if ok else 1

def _force_utf8() -> None:
    """stdout/stderr 一律 UTF-8（**带 errors=replace 兜底**）。

    > 2026-10-16 实测事故：本脚本的 FAIL 明细里有 🔴（`check_semantics` / 必填 Config 那几条）。
    > 在 **GBK 控制台**（计划任务/PS 5.1 不带 `PYTHONIOENCODING`、stdout=cp936）下，
    > `print(f"  - {p}")` 会抛 `UnicodeEncodeError: 'gbk' codec can't encode character '\\U0001f534'`
    > —— 判据**在该红的时候崩溃**：rc 仍是 1，但明细只打了前 3 条就没了，读的人拿不到原因。
    > 同一类坑在 `日更机械.py` 已踩过一次（`⏳` 撞 GBK）⇒ 入口统一 reconfigure。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


# ---------------------------------------------------------------- 装配落地 / 重载登记（2026-11-07 新增）
# 🔴 为什么加这两条（事故复盘 2026-11-07）：
#   源 `cordis.patch.yml` 在 12:0x/12:22 改好（域数 45/27/75 → 47/27/76、一处两模式 → 一处三模式），
#   `预设体检.py` 全绿、`list_plugins` 三条 preset 全 `enabled/active`、`install_bundle` 报 `already-installed`
#   —— 但**新开的 dev 会话读到的仍是旧 persona**。根因：`install_bundle` 对"已装且版本未变"的 bundle 是
#   **no-op**（`already-installed`），真正的重载入口只有 `plugin_manager set_bundle enabled=false → true`
#   （返回 `application: "applied"` 才算重载；技能 `mode-preset` §2/§5 有记，2026-11-02 实测）。
#   ⇒ 旧的四步协议里"install_bundle 重装"这一步**在 link/junction 形态下根本不触发重载**，
#     而"新会话验人格"是人做的、会漏 ⇒ 必须把"改完 → 重载 → 登记"做成机械判据。
#
# 这两条判据能机械抓到的：
#   ① **落地一致**：profile 侧 junction 指向的 `cordis.patch.yml` 内容 sha256 必须 == 源仓那份
#      （抓：junction 断链/指向旧目录/装了拷贝版）；
#   ② **重载登记**：源 yml 的 sha256 变了却没人 `--mark-reconciled` ⇒ 判红
#      （抓："改了文件以为生效"这一次事故）；并把"新会话该看到的原文"写成 `persona_expect`
#      清单，清单里任一串**不在源文本**里 ⇒ 判红（防"改了数忘了改期望值"的假绿）。
# 抓不到的：内存里那份 composition 是否真的重载 —— **只有开新会话能证**，故 `new_session_verified_at`
#   只做 WARN，不冒充 FAIL（判据不许假装能证明它证不了的事）。
def _sha256(p: Path) -> str:
    import hashlib
    return hashlib.sha256(p.read_bytes()).hexdigest()


def profile_copies() -> list[tuple[str, Path]]:
    """扫 ~/.dsh/profiles/*/package.json，找出所有装了本 bundle 的 profile 及其落地路径。"""
    out: list[tuple[str, Path]] = []
    base = Path(os.path.expanduser("~")) / ".dsh" / "profiles"
    if not base.is_dir():
        return out
    for pkg in sorted(base.glob("*/package.json")):
        try:
            d = json.loads(pkg.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        name = (d.get("dependencies") or {}).get("@local/dsh-modes-preset")
        if not name:
            continue
        landing = pkg.parent / "node_modules" / "@local" / "dsh-modes-preset" / "cordis.patch.yml"
        out.append((pkg.parent.name, landing))
    return out


def judge_install_copy(src_sha: str, copies: list[tuple[str, Path]]) -> list[tuple[str, str]]:
    """落地一致判据（纯函数，便于自检）。未装 ≠ 失败（允许在没有该 bundle 的 profile 上体检）。"""
    if not copies:
        return [("WARN", "未发现任何 profile 装了 @local/dsh-modes-preset（未装即跳过落地判据）")]
    res: list[tuple[str, str]] = []
    for profile, landing in copies:
        if not landing.is_file():
            res.append(("FAIL", f"profile `{profile}` 声明了该 bundle 但落地文件不存在：{landing}"
                                "（junction 断了/被删 ⇒ 新会话拿不到预设）"))
            continue
        got = _sha256(landing)
        if got != src_sha:
            res.append(("FAIL", f"profile `{profile}` 的落地 cordis.patch.yml 与源不一致"
                                f"（落地 {got[:12]} ≠ 源 {src_sha[:12]}）⇒ 装的是旧拷贝或指向别处，"
                                "按 mode-preset §2 用 `install_bundle target=link:<源路径>` 重装"))
        else:
            res.append(("PASS", f"profile `{profile}` 落地与源同 sha（{src_sha[:12]}）"))
    return res


def judge_reconcile_state(state: dict | None, src_sha: str, src_text: str) -> list[tuple[str, str]]:
    """重载登记判据（纯函数，便于自检）。"""
    if state is None:
        return [("FAIL", f"缺装配登记 {STATE}：改过 cordis.patch.yml 后必须 "
                         "`plugin_manager set_bundle enabled=false → true`（application=applied）"
                         "再跑 `预设体检.py --mark-reconciled` 登记")]
    res: list[tuple[str, str]] = []
    if state.get("source_sha256") != src_sha:
        res.append(("FAIL", f"源 cordis.patch.yml 已变（{(state.get('source_sha256') or '')[:12]} → "
                            f"{src_sha[:12]}）但没重新装配：跑 `set_bundle enabled=false → true`，"
                            "新会话核完 persona 再 `--mark-reconciled`"))
    expect = state.get("persona_expect") or []
    if not expect:
        res.append(("FAIL", "装配登记的 `persona_expect` 为空 ⇒ 无从判「新会话该看到什么」；"
                            "按三处门禁域数 + 模式措辞填（例：47 域 / 27 域 / 76 域 / 一处三模式）"))
    miss = [s for s in expect if s not in src_text]
    if miss:
        res.append(("FAIL", "装配登记的期望串在源 yml 里找不到：" + "、".join(miss)
                            + "（改了文案/数字却没同步登记 ⇒ 期望值本身过期）"))
    if not state.get("new_session_verified_at"):
        res.append(("WARN", "`new_session_verified_at` 仍空：内存 composition 是否真重载**只有开新会话能证**"
                            "（验完跑 `--new-session-verified`）"))
    if not res:
        res.append(("PASS", f"装配登记与源同 sha（{src_sha[:12]}），期望串 {len(expect)} 个全在源文本里"))
    return res


def _read_state() -> dict | None:
    if not STATE.is_file():
        return None
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def mark_reconciled() -> int:
    """登记"已按 §2 重载"：写源 sha + 期望串 + 时间。**只该在 set_bundle applied 之后跑。**"""
    src_text = PATCH.read_text(encoding="utf-8")
    old = _read_state() or {}
    state = {
        "_doc": "预设装配登记：源 cordis.patch.yml 的 sha256 + 新会话该看到的原文串。"
                "改完 yml 必须 set_bundle false→true 再跑 --mark-reconciled；"
                "判据 = 预设体检.py::check 组（门禁「预设域」）。",
        "source": str(PATCH),
        "source_sha256": _sha256(PATCH),
        "reconciled_at": __import__("datetime").datetime.now().isoformat(timespec="seconds"),
        "reconcile_command": "plugin_manager set_bundle target=@local/dsh-modes-preset enabled=false → true"
                             "（两步都须 application=applied）",
        "persona_expect": old.get("persona_expect") or DEFAULT_PERSONA_EXPECT,
        "persona_stale_markers": old.get("persona_stale_markers") or DEFAULT_STALE_MARKERS,
        "new_session_verified_at": old.get("new_session_verified_at"),
    }
    miss = [s for s in state["persona_expect"] if s not in src_text]
    if miss:
        print(f"✗ 期望串在源文本里找不到，拒绝登记：{'、'.join(miss)}")
        print("  先确认源 yml 的实际措辞，再改 DEFAULT_PERSONA_EXPECT（或本文件里的 persona_expect）")
        return 1
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"✓ 已登记装配：sha {state['source_sha256'][:12]} → {STATE}")
    print(f"  期望串：{'、'.join(state['persona_expect'])}")
    print("  ⚠️ 还差最后一步：**开新会话**核这些串真的出现（然后跑 --new-session-verified）")
    return 0


def mark_new_session_verified() -> int:
    """登记"已在新会话里核过 persona"（人判；本判据只留痕）。"""
    st = _read_state()
    if st is None:
        print("✗ 先跑 --mark-reconciled")
        return 1
    st["new_session_verified_at"] = __import__("datetime").datetime.now().isoformat(timespec="seconds")
    st["new_session_verified_note"] = "已开新会话逐字核 persona 出现 persona_expect 全部串、无 stale 标记"
    STATE.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"✓ 已登记新会话验证时间：{st['new_session_verified_at']}")
    return 0


#: 新会话**必须**看到的原文串（与门禁域数、模式措辞同源；改数就改这里，
#: 判据 `judge_reconcile_state` 会核对"这些串在源文本里存在"，`--mark-reconciled` 会拒绝过期值）
#: 🔴 **2026-11-10 回滚说明（lead 决定）**：本轮曾随"域数 77→79 全仓同步"把它改成
#: `["50 域","29 域","79 域",…]`，但 persona 里的域数只是**提示文案**（不参与判据/执行），
#: 为它触发 profile 级重装 + 开新会话核验，成本远大于收益 ⇒ **成对回滚**：
#: `cordis.patch.yml` 的域数文案回到 48/28/77（本行同步回滚），真实域数仍是 **79**
#: （判据载体 = `.agents\docs\门禁域清单与演进.md` 末尾的 `TODO(预设重装)`）。
#: 🔴 **2026-11-19 更新（dev lead）**：2026-11-10 的"回滚"理由是"域数只是提示文案、不值得为它重装"；
#: 但现在 yml 里的域数文案早已被改到 53/29/84（**改了却没登记**），门禁「预设域」因此常红两条。
#: 既然本轮已经为别的改动做过 `set_bundle false→true`，就按**实测域数**一次对齐并重新登记：
#: 全量 **86** / `--dev` **55** / `--sec` **31**（`门禁.py --dry-run --full|--dev|--sec` 实查，2026-11-22 10:30，
#: 新增第 86 域「策略库布局」后；2026-11-19 的 85/54/30 已过期）。
DEFAULT_PERSONA_EXPECT = ["55 域", "31 域", "86 域", "一处三模式"]
#: 旧值 —— 新会话里出现任一 = 没重载（人工核 persona 时用；不参与门禁判红）
DEFAULT_STALE_MARKERS = ["54 域", "30 域", "85 域", "53 域", "29 域", "84 域", "50 域", "83 域",
                         "48 域", "28 域", "77 域", "47 域", "27 域", "76 域", "一处两模式"]


def main() -> int:
    _force_utf8()
    as_json = "--json" in sys.argv
    if "--self-test" in sys.argv:
        return self_test()
    if "--mark-reconciled" in sys.argv:
        return mark_reconciled()
    if "--new-session-verified" in sys.argv:
        return mark_new_session_verified()
    if "--dump-rows" in sys.argv:
        text = PATCH.read_text(encoding="utf-8")
        blocks, _ = load(text)
        for pid, b in blocks.items():
            print(f"[{pid}] {len(b.rows)} 行")
            for k in b.rows:
                print(f"   {k}")
        return 0

    problems: list[str] = []
    facts: dict = {}
    if not PRESET_DIR.is_dir():
        problems.append(f"预设包目录不存在：{PRESET_DIR}")
    for f in ("package.json", "cordis.patch.yml", "README.md"):
        p = PRESET_DIR / f
        if not p.is_file():
            problems.append(f"预设包缺文件：{f}")
        else:
            facts[f"bytes:{f}"] = p.stat().st_size
    if problems:
        for p in problems:
            print(f"FAIL  {p}")
        return 1

    text = PATCH.read_text(encoding="utf-8")
    check_source(text, problems, "real")
    blocks, _ = load(text)
    for pid, b in blocks.items():
        facts[f"preset:{pid}"] = {"name": b.name, "order": b.order, "rows": len(b.rows),
                                  "persona_chars": len(b.persona)}
    _tp: list[str] = []
    facts["team_section_chars"] = check_team_protocol(blocks, _tp)
    problems.extend(_tp)
    facts.update(check_refs(problems))
    # 装配落地一致 + 重载登记（2026-11-07；见 judge_* 的注释：治"改了文件以为生效"）
    _src_sha = _sha256(PATCH)
    _copies = profile_copies()
    _ic = judge_install_copy(_src_sha, _copies)
    facts["install_copy"] = [{"level": lv, "detail": d} for lv, d in _ic]
    _rs = judge_reconcile_state(_read_state(), _src_sha, text)
    facts["reconcile_state"] = [{"level": lv, "detail": d} for lv, d in _rs]
    _warn_only: list[str] = []
    for lv, d in _ic + _rs:
        if lv == "FAIL":
            problems.append(d)
        elif lv == "WARN":
            _warn_only.append(d)
    # 真渲染 —— 本判据的**唯一真 oracle**：白名单只证明"名字在集合里"，它证明"这套 harness
    # 收得下这段文本"（2026-10-18 事故：白名单假绿，真渲染当场抛错）
    rp, rp_note = render_probe(probe_items(blocks))
    problems.extend(rp)
    facts["render_probe"] = rp_note
    _rv, _rv_src = registered_vars()
    facts["registered_vars"] = {"set": sorted(_rv), "source": _rv_src}

    print("== 预设体检（dev 开发模式 / prod 生产模式 / staff 助理模式）==")
    for pid, b in sorted(blocks.items()):
        print(f"  {pid:5s} name={b.name} order={b.order} 子行={len(b.rows)} persona={len(b.persona)} 字符")
    if {"dev", "prod"} <= set(blocks):
        print(f"  差异：dev 独有 = {sorted(set(blocks['dev'].rows) - set(blocks['prod'].rows))}；"
              f"prod 独有 = {sorted(set(blocks['prod'].rows) - set(blocks['dev'].rows))}")
        print(f"  协作段：dev = {facts['team_section_chars'][0]} 字符 / "
              f"prod = {facts['team_section_chars'][1]} 字符（要求逐字相同）")
    if "staff" in blocks:
        st = blocks["staff"]
        fs_ro = "write: false" in st.rows.get("tool-fs", "")
        gates_off = all("disabled: true" in st.rows.get(k, "") for k in STAFF_PLUGIN_ROWS_OFF)
        print(f"  助理：行={len(st.rows)}；tool-fs 只读={fs_ro}；装插件闸门关={gates_off}；"
              f"无 cordis={not (set(st.rows) & STAFF_FORBIDDEN)}")
        if {"dev", "prod"} <= set(blocks):
            print(f"  差异：dev−staff = {len(set(blocks['dev'].rows) - set(st.rows))} 行 / "
                  f"prod−staff = {len(set(blocks['prod'].rows) - set(st.rows))} 行（须等于 PAIR_DIFF 声明）")
    print(f"  插值变量：{sorted(_rv)}（{_rv_src}）")
    print(f"  真渲染：{rp_note}")
    for lv, d in _ic + _rs:
        if lv != "WARN":
            print(f"  装配：{'✓' if lv == 'PASS' else '✗'} {d}")
    for d in _warn_only:
        print(f"  ⚠️ 装配：{d}")
    if facts.get("retired_hits"):
        print("  已退役预设名残留：" + "; ".join(facts["retired_hits"]))
    if problems:
        print(f"\n==> FAIL（{len(problems)} 条）")
        for p in problems:
            print(f"  - {p}")
        if as_json:
            print(json.dumps({"schema": 1, "ok": False, "problems": problems,
                              "facts": facts}, ensure_ascii=False))
        return 1
    print(f"\n==> PASS：结构/差异/语义/persona/引用/必填Config {len(CONSTANT_KEYS) + 13} 条判据"
          f" + 真渲染（{facts['render_probe']}）全过")
    if as_json:
        print(json.dumps({"schema": 1, "ok": True, "problems": [], "facts": facts},
                         ensure_ascii=False))
    return 0


if __name__ == "__main__":
    # ── CLI 守卫（.agents\docs\CLI接口规范.md §6；门禁「CLI 契约」域 F2/F6）──────────
    # -h/--help 打用法退 0；未知旗标 bad_args 退 2；取值旗标缺值 bad_args。
    # `_cli` 导入即做 stdout/stderr 编码兜底（GBK 管道下打 ⇒/✓ 不再崩，已知陷阱 14）。
    _KNOWN_FLAGS = ('--dump-rows', '--json', '--self-test', '--mark-reconciled', '--new-session-verified')
    _VALUE_FLAGS = ()
    import os as _os_q, sys as _sys_q
    _here_q = _os_q.path.dirname(_os_q.path.abspath(__file__))
    for _d_q in (_here_q, _os_q.path.dirname(_here_q)):
        if _d_q not in _sys_q.path:
            _sys_q.path.insert(0, _d_q)
    from _cli import guard_argv as _guard_q
    _guard_q(_KNOWN_FLAGS, __doc__, value_flags=_VALUE_FLAGS,
              command="预设体检", allow_positional=False)
    sys.exit(main())
