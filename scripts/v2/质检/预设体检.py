#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""预设体检 —— DSH 双模式预设（dev 开发模式 / prod 生产模式）的机械判据。

> 2026-10-12 新增（预设分成「开发模式 / 生产模式」同日）。
> 为什么需要它：**预设是"声明即真相"的资产** —— 改错了不会报错，只会静默地少一个工具/多一个
> 能力（例如生产模式被顺手打开 `tool-plugin-manager`，或开发模式忘了挂 `tool-cordis`），
> 而 Loader 照样 active、用户照样能选中它。这里把"两个预设的工具矩阵只允许差在声明过的
> 差异上"变成一条**能红的判据**。
>
> 覆盖：
>   A 结构 —— bundle 三文件齐备 / 两个声明行可解析 / 子行 id 唯一 / 常量列 / name==id / 无嵌套 group 子行
>   B 差异 —— dev 与 prod 的行集合差异**恰好**等于 EXPECTED_DEV_ONLY / EXPECTED_PROD_ONLY
>              （逐行值级比对；`disabled: !!js` 归一化为 JS 表达式）
>   C 语义 —— 生产模式必须**没有**装插件能力（disabled）；开发模式必须**有**；
>              dev 必须挂 tool-cordis + 预设作者技能目录；prod 必须有 tool-presentation
>   D persona —— 两个前缀互不相同且各含本模式关键词；含硬边界关键词；无未注册 {{…}} 插值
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
import re
import sys
from pathlib import Path

ROOT = Path(r"E:\A-data")
PRESET_DIR = ROOT / "apps" / "dsh_modes_preset"
PATCH = PRESET_DIR / "cordis.patch.yml"

# 行**存在性**差异（只有这两条）：
PRESENCE_DEV_ONLY = {"tool-cordis"}
PRESENCE_PROD_ONLY = {"tool-presentation"}
# 共有行的**启用**差异（dev 开 / prod 禁）：
ENABLE_DIFF = {"delegation/workflow-ptc", "delegation/tool-workflow", "tool-plugin-manager"}
# 值比对豁免（差异由专门判据承担）：
#   persona          → 文本本就不同，由 check_personas 单独判
#   skill-filesystem → dev 多一段 `config.customSkillDirs`（预设作者技能），由 check_semantics 判
VALUE_DIFF_EXEMPT = {"persona", "skill-filesystem"}
# ⚠️ 注意 `tool-plugin-manager` / 编排两行**两边都存在**，差异在 `disabled` ——
# 第一版把差异表写成"dev 独有"是错的，是 --self-test 的 `good` 用例把它揪出来的
# （所以负例自证不是形式主义）。
SHARED_EXPECTED_LEN = {"dev": 33, "prod": 33}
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
}
# 2026-10-16（Agent team 协作能力）加：两个 persona 里各有一段同一份「协作协议短纪律」，
# 除本判据外没有别的机械判据会盯它 —— 一段被删/被改而另一段照旧 = **单边漂移**（看不见）。
TEAM_SECTION_RE = re.compile(r"^## ★ Agent team 协作.*?(?=^## |\Z)", re.M | re.S)
# 该段落必须点名的关键事实（缺任一 ⇒ 队友侧会照着错的前提干活）：
#   `blocked_by` 必须说明"只记录依赖、不驱动流程"（它不会唤醒 owner）；
#   🔴 「不可嵌套」必须写明（实测 `TEAM_LEAD_REQUIRED` 守卫）——否则会设计出跑不起来的多级团队。
TEAM_SECTION_NEEDS = ("blocked_by", "不可嵌套")
# persona 模板里允许的插值变量白名单（在内置预设里实测出现过；其它变量**未验证**，
# 一旦渲染失败是静默的 ⇒ 白名单之外一律判红）
ALLOWED_VARS = {"cwd", "model"}

# 已退役的预设包/行 id：残留在文档里会让后来者照着不存在的资产干活（实测踩过："技能不存在"）
RETIRED = ["dsh-invest-preset", "preset-invest", "invest-preset"]

CONSTANT_KEYS = ("agent-instructions", "tool-bash", "tool-pwsh", "tool-fs", "tool-fs-search",
                 "tool-jobs", "tool-skill", "command-goal", "tool-goal", "planning/plan-mode",
                 "compaction/compaction-basic", "compaction/command-compact",
                 "compaction/tool-result-pruner",
                 "delegation/tool-subagent-control", "delegation/tool-subagent-list-agents",
                 "delegation/tool-subagent", "delegation/tool-subagent-fork",
                 "delegation/tool-subagent-codex", "delegation/tool-subagent-claude-code",
                 "delegation/tool-ralph", "tool-ask-user", "tool-todo", "tool-web", "present")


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
        self.suffix = suffix      # persona 后缀模板（含 {{cwd}}）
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
        # suffix 也是模板（`{{cwd}}`），单独收一行留待插值检查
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
        # 共用行清单只对正式的两个模式判；临时诊断预设刻意精简
        if pid in ("dev", "prod"):
            for key in CONSTANT_KEYS:
                if key not in b.rows:
                    problems.append(f"`{pid}` 缺共用行 `{key}`")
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
    """行集 + 值级比对。

    口径（2026-10-12 定）：两个预设**行集完全相同**（33 行），差异只允许体现在
      (a) 行不存在（`PRESENCE_DIFF`：dev 的 tool-cordis / prod 的 tool-presentation），或
      (b) 共有行的 `disabled` 不同（`ENABLE_DIFF`：dev 开 / prod 禁的编排与装插件能力）。
    除这两类之外，任何共有行的值不一致都是**漂移**（含配置值、provider 结构）。
    """
    if not require_pair(blocks, []):
        return set(), set()
    dev, prod = blocks["dev"], blocks["prod"]
    dev_only = set(dev.rows) - set(prod.rows)
    prod_only = set(prod.rows) - set(dev.rows)
    if dev_only != PRESENCE_DEV_ONLY:
        problems.append(f"dev 独有的行 = {sorted(dev_only)}（期望 {sorted(PRESENCE_DEV_ONLY)}）")
    if prod_only != PRESENCE_PROD_ONLY:
        problems.append(f"prod 独有的行 = {sorted(prod_only)}（期望 {sorted(PRESENCE_PROD_ONLY)}）")
    for rid in sorted(set(dev.rows) & set(prod.rows)):
        if rid in VALUE_DIFF_EXEMPT:
            continue          # persona：文本本就不同，由 check_personas 单独判
        a, b = dev.rows[rid], prod.rows[rid]
        if a == b:
            continue
        da = "disabled: true" in a
        db = "disabled: true" in b
        if da != db and rid in ENABLE_DIFF:
            continue          # 声明过的启用差异：dev 开 / prod 禁
        if da != db:
            problems.append(f"共有行 `{rid}` 的启用状态单边不同但未声明：dev={'禁用' if da else '启用'} "
                            f"/ prod={'禁用' if db else '启用'}")
            continue
        problems.append(f"共有行 `{rid}` 值不一致：\n      dev ={a[:100]}\n      prod={b[:100]}")
    return dev_only, prod_only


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
    if "mode: ptc" not in prod.rows.get("tool-presentation", ""):
        problems.append("生产模式缺 `tool-presentation`（mode: ptc，长输出压缩）")
    if "tool-presentation" in dev.rows:
        problems.append("开发模式不该有 `tool-presentation`（差异表里没声明）")
    if "disabled: true" not in prod.rows.get("delegation/tool-workflow", "disabled: true"):
        problems.append("生产模式的 `delegation/tool-workflow` 应为禁用（重编排只归开发模式）")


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
    for pid in ("dev", "prod"):
        if len(blocks[pid].persona) < 800:
            problems.append(f"{pid} persona 过短（{len(blocks[pid].persona)} 字符）"
                            f"—— 疑似前缀块解析失败")
    if dev.persona == prod.persona:
        problems.append("两个 persona 完全相同（身份没分开）")
    for pid, b in blocks.items():
        if pid in PERSONA_MIN_EXEMPT:
            continue
        for kw in PERSONA_KEYWORDS.get(pid, []):
            if kw not in b.persona:
                problems.append(f"`{pid}` persona 缺关键词「{kw}」")
        # ⚠️ 插值检查必须覆盖 **prefix 与 suffix 两处** —— suffix 里的 `{{cwd}}` 就是模板；
        #    只查 prefix 会漏掉"suffix 里写了个未注册变量"这种静默失败（本轮自检揪出过）
        for field, txt in (("prefix", b.persona), ("suffix", b.suffix)):
            bad = set(re.findall(r"\{\{\s*([A-Za-z0-9_]+)\s*\}\}", txt))
            unknown = bad - ALLOWED_VARS
            if unknown:
                problems.append(f"`{pid}` persona.{field} 含未注册插值变量 {sorted(unknown)}"
                                f"（白名单 {sorted(ALLOWED_VARS)}；渲染失败是**静默**的）")
    return lens


def check_refs(problems: list[str]) -> dict:
    facts = {}
    for rel in (".agents/docs/投资系统总纲.md", ".agents/skills/dev-mode/SKILL.md",
                ".agents/skills/prod-mode/SKILL.md", ".agents/skills/mode-preset/SKILL.md",
                # 2026-10-16：协作协议正本（两个 persona 都点名它；缺了就是"照着不存在的技能干活"）
                ".agents/skills/team-collab/SKILL.md",
                ".dsh/skills/dev-mode/SKILL.md", ".dsh/skills/prod-mode/SKILL.md"):
        p = ROOT / rel
        if not p.exists():
            problems.append(f"缺引用资产：{rel}")
        else:
            facts[rel] = p.stat().st_size
    zong = ROOT / ".agents/docs/投资系统总纲.md"
    if zong.exists():
        t = zong.read_text(encoding="utf-8", errors="replace")
        if "双模式" not in t:
            problems.append("总纲缺「双模式」设计节")
        for pid in ("dev", "prod"):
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


# 预设 id → 显示名。**未登记的 id 一律判红**（临时诊断预设也要登记）—— 2026-10-13 口径。
PID_NAMES = {"dev": "开发模式", "prod": "生产模式"}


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
    cases.append(("prod-loses-presentation", re.sub(
        r"          # ★ 生产模式独有：长 CLI 输出压缩.*?\n            config:\n              mode: ptc\n",
        "", real, flags=re.S)))
    cases.append(("shared-row-drift", real.replace(
        "          - id: tool-todo\n            name: '@deepseek-ai/dsh-tool-todo'\n"
        "            config:\n              allowParallelInProgress: true",
        "          - id: tool-todo\n            name: '@deepseek-ai/dsh-tool-todo'\n"
        "            config:\n              allowParallelInProgress: false", 1)))
    cases.append(("persona-shrunk", re.sub(r"(^\s+)prefix: \|\n(?:.*\n)*?\1suffix:",
                                           r"\1prefix: short\n\1suffix:", real, count=1, flags=re.M)))
    cases.append(("persona-interp", real.replace("{{cwd}}", "{{unknown_var}}")))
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
    prod_body = "mode` **一律显式**（省略＝继承我的模式）"
    assert real.count(prod_body) >= 2, "prod 侧协作段锚点缺失 —— 单边漂移用例锚点失效"
    cases.append(("team-section-prod-altered", real.replace(
        prod_body, "mode` 可显式（省略即继承我的模式）", 1)))

    for label, text in cases:
        problems: list[str] = []
        check_source(text, problems, label)
        red = len(problems) > 0
        results.append((label, red, problems[:2]))
    ok = all((not red) if label == "good" else red for label, red, _ in results)
    print("== 预设体检 --self-test（负例必须判红）==")
    for label, red, sample in results:
        expect = "不红" if label == "good" else "红"
        mark = "PASS" if (red == (label != "good")) else "FAIL"
        print(f"  {mark}  {label:26s} 期望{expect} 实际{'红' if red else '不红'}"
              + (f"  例：{sample[0][:80]}" if sample else ""))
    print(f"==> {'自检通过' if ok else '自检失败'}（{len(cases)} 例）")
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


def main() -> int:
    _force_utf8()
    as_json = "--json" in sys.argv
    if "--self-test" in sys.argv:
        return self_test()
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

    print("== 预设体检（dev 开发模式 / prod 生产模式）==")
    for pid, b in sorted(blocks.items()):
        print(f"  {pid:5s} name={b.name} order={b.order} 子行={len(b.rows)} persona={len(b.persona)} 字符")
    print(f"  差异：dev 独有 = {sorted(set(blocks['dev'].rows) - set(blocks['prod'].rows))}；"
          f"prod 独有 = {sorted(set(blocks['prod'].rows) - set(blocks['dev'].rows))}")
    print(f"  协作段：dev = {facts['team_section_chars'][0]} 字符 / "
          f"prod = {facts['team_section_chars'][1]} 字符（要求逐字相同）")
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
    print(f"\n==> PASS：结构/差异/语义/persona/引用/必填Config {len(CONSTANT_KEYS) + 13} 条判据全过")
    if as_json:
        print(json.dumps({"schema": 1, "ok": True, "problems": [], "facts": facts},
                         ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
