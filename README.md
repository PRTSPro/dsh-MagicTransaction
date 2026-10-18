# apps/dsh_modes_preset —— DSH 双模式预设（开发 / 生产）

> 一个 bundle 声明**两个** Agent 预设：**`dev` 开发模式** 与 **`prod` 生产模式**。
> **设计正本**：`.agents\docs\投资系统总纲.md` §6（双模式设计 + 能力矩阵）。
> **驱动技能**：`.agents\skills\dev-mode\SKILL.md` / `.agents\skills\prod-mode\SKILL.md` /
> `.agents\skills\mode-preset\SKILL.md`（装配与自检）。
> **机械判据**：`%PY% scripts\v2\质检\预设体检.py`（门禁「预设域」，含 **14 例**负例/反向控制自证
> + **真渲染 2 例**）。

## 分工（一句话）

| 预设 | 对什么负责 | 一句话边界 |
|:--|:--|:--|
| `dev` **开发模式** | **系统本体**：代码/脚本/数据链路/池/因子引擎/回测/文档/门禁/review | 能改系统、**也能改这两个预设本身** |
| `prod` **生产模式** | **老板的投资结果**：研发策略/跑回测/投顾/操作单/复盘/知识沉淀 | **只读系统，只写产出与台账**；要改系统 → 建议切 `dev` |

## 能力差异（**唯一允许的差异**，改这里必须同步改 `预设体检.py` 的 EXPECTED）

| 能力 / 行 id | dev | prod | 为什么 |
|:--|:--:|:--:|:--|
| `persona`（文本不同） | ✅ | ✅ | 身份不同（开发工程师 / 投资全能员工·生产） |
| `tool-cordis` | ✅ | ✗ | 插件与 composition 的作者-验证循环 |
| `skill-filesystem.customSkillDirs` | ✅ | ✗ | 挂"预设作者"技能（编辑器/参考/插件开发） |
| `tool-plugin-manager` | ✅ 开 | ⛔ 禁 | **装/卸 bundle ＝改预设的能力闸门**（生产不许有） |
| `delegation/workflow-ptc` + `delegation/tool-workflow` | ✅ 开 | ⛔ 禁 | 多路并行编排（deep-review 的并发 lane） |
| `tool-presentation`（`mode: ptc`） | ✗ | ✅ | 长 CLI 输出压缩（生产读大量 JSON/表格） |
| **Agent team 协作**（`spawn_teammate.mode` + 任务板） | ✅ | ✅ | **不在本 bundle 的声明里** —— 由 profile 级 experimental bundle `@deepseek-ai/dsh-experimental-agent-team-profile` 提供（行 id `delegation/tool-subagent-control` 与预设内同名 ⇒ 对两个预设一视同仁）；本 bundle 只在两个 persona 里各放一段**同一份**协作纪律 |
| 其余 27 行 | 完全相同 | 完全相同 | pwsh / fs / jobs / skill / goal / plan-mode / compaction / delegation / ask-user / todo / web / present |

两个预设**行集完全相同（各 33 行）**，差异只体现在「行是否存在」与「共有行的 `disabled`」上 ——
这正是 `预设体检.py` 判据的口径（它同时会抓"共有行值漂移"）。

## 装配

```
# 首次安装（或依赖版本会变时）
plugin_manager install_bundle  target=E:\A-data\apps\dsh_modes_preset
# ★ 改完 cordis.patch.yml 让它**立刻生效**：热重载（install_bundle 对"已装且版本未变"会报 ambiguous-install）
plugin_manager set_bundle      target=@local/dsh-modes-preset  enabled=true
```

⚠️ **本目录不可挪、不可删**：profile 侧是 **junction** 指向这里（不是拷贝）。
要挪：`remove_bundle` → 挪目录 → 从新路径 `install_bundle` → 按技能 §3 复验四条。

## 自检四条（装完必跑）

1. `plugin_manager list_plugins` → `include:preset-dev` / `include:preset-prod`：`enabled: true` / `fiberPhase: active`
2. `cordis_inspect_query` host/Config/listConfigs `{name:'@deepseek-ai/dsh-agent-preset'}` → 内置 4 + 本 bundle 2 = **6** 条
   （⚠️ 排障期**临时加诊断预设**会让它变多 —— 见「已知坑」；临时预设也要在 `预设体检.py` 登记）
3. `plugin_manager list_bundles` → `@local/dsh-modes-preset`：`installed: true`
4. **开新会话分别选两个预设**，确认人格真生效（唯一真判据 —— 已开会话保留启动时的组合）

> 🆕 **第 5 条（2026-10-16 起，改完 persona 用）**：`spawn_teammate(mode:'dev')` 拉一个**临时队友**，
   让它自报"自己的系统提示词里有没有本次改的那段" —— 队友拿到的就是**新 revision**，
   比"开新会话看人格"更快，且能在同一轮里闭环（实测：新协作段逐字命中）。
   用完**别忘声明"已开会话不换口径"这条不变**。

## Agent team 协作（2026-10-16 老板拍板）

两个 persona 里各有一整段**同一份**「Agent team 协作」短纪律（`## ★ Agent team 协作`）：
拉队友必须显式 `mode`、**只有 Lead 能建团**（`TEAM_LEAD_REQUIRED`，队友不能再拉人）、
写权不重叠、缺陷单落 `工作区\缺陷单_<YYYYMMDD>\<id>.md`（六段格式）、任务板 `blocked_by` 不驱动流程。
**协议正本 = 技能 `team-collab`**；两段必须**逐字相同**（`预设体检.py` 判，单边漂移即红）。

## 已知坑（2026-10-12 踩过，全文见 `.agents\docs\已知陷阱.md`）

- **Loader 行 `fiberPhase: active` ≠ 预设健康**：`@deepseek-ai/dsh-agent-preset` 的 `activate()`
  把异常吞进 `record.broken` ⇒ 声明行照样 active、`list_plugins` 全绿是**假信号**。
  **唯一真判据 = 开新会话能不能以它起手**（坏预设 `retain` 会拒启动会话）。
- **插件必填 Config 缺项会整条拖垮**：`plan-mode.section` 必填非空 —— 当时**三个预设都省了它**，
  ⇒ **三条全部激活失败**（设置页显示"加载失败"）。判据 = `预设体检.py` 的「必填 Config」组。
- **`customSkillDirs` 不能按 bundle 相对解析**：`@deepseek-ai/dsh-agent-preset` 在
  `~\.dsh\profiles\node_modules` 下**不存在**（只有 junction 到全局安装）⇒ 必须锚定 `%APPDATA%`
  全局安装 **且** 带 `catch` 兜底（求值失败退化成"没有额外技能目录"，绝不拖垮挂载；代价是**静默少技能**）。
- 🔴 **persona 里不许写 `{{…}}` 插值**（2026-10-18 事故）：DSH 07:54 升级后**只注册
  `provider`/`model`**（`cwd` 不再注册），而 `persona.suffix` 里当时写着 `{{cwd}}` ⇒
  渲染器**严格抛错** ⇒ **dev/prod 两条预设都起不了会话**：
  `unknown prompt variable "{{cwd}}" in section "deployment:persona-suffix"; registered variables: provider, model`。
  工作目录写**字面量**（运行时上下文本来就带 `Current working directory`）。判据 = `预设体检.py` 的
  **真渲染**（把文本喂给本机 DSH 自己的渲染器）+ 白名单**从已装 DSH 探出**（不许硬编码）。
- 临时二分探针 `preset-probe` 已完成使命并**删除**；要再用见
  `工作区\投资系统定义_20261012\探针预设_已删除_模板.yml` + `.agents\skills\mode-preset\SKILL.md` §5。

## 文件

| 文件 | 作用 |
|:--|:--|
| `package.json` | `dsh.bundle.patch → ./cordis.patch.yml`（bundle 契约） |
| `cordis.patch.yml` | 两行 `@deepseek-ai/dsh-agent-preset` 声明（`dev` / `prod`）+ 各自 33 个子行 + persona 文本（**内联**） |
| `README.md` | 本文件 |
