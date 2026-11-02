# apps/dsh_modes_preset —— DSH 三模式预设（开发 / 生产 / 幕僚）

> 一个 bundle 声明**三个** Agent 预设：**`dev` 开发模式**、**`prod` 生产模式**、
> **`staff` 幕僚模式**（2026-11-02 老板令：老板的唯一对外接口，只做沟通/派单/汇报）。
> **设计正本**：`.agents\docs\投资系统总纲.md` §6（三模式设计 + 能力矩阵 + §6.8 幕僚）；
> **驱动技能**：`.agents\skills\dev-mode\SKILL.md` / `.agents\skills\prod-mode\SKILL.md` /
> `.agents\skills\staff-mode\SKILL.md` / `.agents\skills\mode-preset\SKILL.md`（装配与自检）；
> **机械判据**：`%PY% scripts\v2\质检\预设体检.py`（门禁「预设域」，含 **19 例**负例/反向控制自证
> + **真渲染 2 例**）。

## 分工（一句话）

| 预设 | 对什么负责 | 一句话边界 |
|:--|:--|:--|
| `staff` **幕僚模式** | **老板与系统的沟通** | 老板的唯一接口：复述/澄清 → 派单给 dev/prod 队友 → 验收证据 → 三段汇报；**自身不做具体开发/生产**（文件只读、无子代理/编排/装插件） |
| `dev` **开发模式** | **系统本体**：代码/脚本/数据链路/池/因子引擎/回测/文档/门禁/review | 能改系统、**也能改这三个预设本身** |
| `prod` **生产模式** | **老板的投资结果**：研发策略/跑回测/投顾/操作单/复盘/知识沉淀 | **只读系统，只写产出与台账**；要改系统 → 建议切 `dev` |

> 老板以后绝大多数工作都通过 `staff` 进行；`dev`/`prod` 仍可直接开（逃生口）。

## 能力差异（**唯一允许的差异**，改这里必须同步改 `预设体检.py` 的 `PAIR_DIFF` / `EXPECTED`）

| 能力 / 行 id | dev | prod | staff | 为什么 |
|:--|:--:|:--:|:--:|:--|
| `persona`（文本不同） | ✅ | ✅ | ✅ | 身份不同（开发工程师 / 投资全能员工·生产 / 幕僚长） |
| `tool-cordis` | ✅ | — | — | 插件与 composition 的作者-验证循环（开发独有） |
| `skill-filesystem.customSkillDirs` | ✅ | — | — | 挂"预设作者"技能 |
| `tool-plugin-manager` | ✅ 开 | ⛔ 禁 | — | **装/卸 bundle ＝改预设的能力闸门** —— prod/staff 不许有 |
| `delegation/workflow-ptc` + `tool-workflow` | ✅ 开 | ⛔ 禁 | — | 多路并行编排（deep-review 的并发 lane） |
| `delegation` 整组（subagent/workflow/ralph） | ✅ | ✅ | — | **staff 不能拉子代理** —— 只能派 dev/prod 队友 |
| `planning`（plan mode） | ✅ | ✅ | — | 幕僚不做实现计划（拆解是队友的活） |
| `command-goal` / `tool-goal` | ✅ | ✅ | — | 幕僚单点需求，不需要 goal |
| `tool-presentation`（`mode: ptc`） | — | ✅ | — | 长 CLI 输出压缩（生产读大量 JSON/表格） |
| `tool-fs` **只读**（`write/edit=false`） | — | — | ✅ | 幕僚"不做具体工作"靠**能力面**保证 |
| **Agent team 协作**（`spawn_teammate.mode` + 任务板） | ✅ | ✅ | ✅ | **不在本 bundle 的声明里** —— 由 profile 级 `@deepseek-ai/dsh-experimental-agent-team-profile` 提供（三个预设一视同仁）；staff 是默认 Lead |
| 其余 **18 行** | 相同 | 相同 | 相同 | pwsh / fs-search / jobs / skill / schedule / compaction / ask-user / todo / web / present |

**口径（`预设体检.py` 按「预设对」逐对比对）**：

- **dev ↔ prod**：行集完全相同（各 **34 行**），差异只允许 `tool-cordis` / `tool-presentation` 的存在性
  与三行 `disabled`；
- **staff 是 prod 的子集**：**18 行**（prod 34 − 16 行差），`tool-fs` 只读；
- 任何**共有行的值漂移**都是缺陷 —— 这正是体检脚本的判据。

> 🔴 **能力面的真实边界（2026-11-02 探针实测）**：预设只砍自己声明那一层（staff 会话里
> `write`/`edit`/`subagent`/`workflow`/`plugin_manager`/`cordis` 确实不存在）；但 **profile 级 bundle
> 会给所有会话注入工具**（`ralph`/`create_worktree`/`terminal_*`/`ssh_*`/`job_*`/`ops_bash`）。
> 这些已写进 staff persona **明令一律不用**；物理隔离需插件层 `tools.restrict`（**未做**，下一步硬化项）。

## 装配

```
# 首次安装（或依赖版本会变时）
plugin_manager install_bundle  target=link:E:\A-data\apps\dsh_modes_preset
# 改完 cordis.patch.yml 让它生效（本 profile 有 HMR）：
plugin_manager set_bundle      target=@local/dsh-modes-preset enabled=false
plugin_manager set_bundle      target=@local/dsh-modes-preset enabled=true
```

⚠️ 本 profile `include:hmr` active ⇒ **改 bundle 的 patch 不必重启 DSH**，`set_bundle` 会显式触发
一次 `reconcileProfile`（重读 bundle 层），返回 `application="applied"`；只有返回
`restart-required`（常见 `module-comparison`）才需按原命令行重启 `dsh web`。
真判据仍是**开新会话/新队友**，不是 `list_plugins` 全绿。

⚠️ **本目录不可挪、不可删**：profile 侧是 **junction** 指向这里（不是拷贝）。
要挪：`remove_bundle` → 挪目录 → 从新路径 `install_bundle` → 按技能 §3 复验四条。

## 自检四条（装完必跑）

1. `plugin_manager list_plugins` → `include:preset-dev` / `include:preset-prod` / `include:preset-staff`：
   `enabled: true` / `fiberPhase: active`
2. `cordis_inspect_query` host/Config/listConfigs `{name:'@deepseek-ai/dsh-agent-preset'}` →
   内置 4 + 本 bundle 3 = **7 条**
   （⚠️ 排障期**临时加诊断预设**会让它变多 —— 临时预设也要在 `预设体检.py` 登记）
3. `plugin_manager list_bundles` → `@local/dsh-modes-preset`：`installed: true`
4. **开新会话分别选三个预设**，确认人格真生效（唯一真判据 —— 已开会话保留启动时的组合）

> 🆕 **第 5 条（改完 persona 用）**：`spawn_teammate(mode:'<新id>')` 拉一个**临时队友**，
> 让它自报"自己的系统提示词里有没有本次改的那段" —— 队友拿到的就是**新 revision**，
> 比"开新会话看人格"更快，且能在同一轮里闭环。用完**别忘声明"已开会话不换口径"这条不变**。

## Agent team 协作（2026-10-16 老板拍板；2026-11-02 加幕僚入口）

- `dev`/`prod` persona 里各有一整段**同一份**「Agent team 协作」短纪律（`## ★ Agent team 协作`）：
  拉队友必须显式 `mode`、**只有 Lead 能建团**（`TEAM_LEAD_REQUIRED`，队友不能再拉人）、
  写权不重叠、缺陷单落 `工作区\缺陷单\<YYYYMMDD>-NN\`（六段格式）、任务板 `blocked_by` 不驱动流程。
- `staff` 是 **team 的默认 Lead**：用 `spawn_teammate(mode:'dev'|'prod')` 把任务派给两个执行岗位；
  它自己的能力面**没有 delegation**（不能拉子代理）。
- **协议正本 = 技能 `team-collab`**；dev/prod 两段必须**逐字相同**（`预设体检.py` 判，单边漂移即红）。

## 已知坑（2026-10-12 起踩过，全文见 `.agents\docs\已知陷阱.md`）

- **Loader 行 `fiberPhase: active` ≠ 预设健康**：`@deepseek-ai/dsh-agent-preset` 的 `activate()`
  把异常吞进 `record.broken` ⇒ 声明行照样 active、`list_plugins` 全绿是**假信号**。
  **唯一真判据 = 开新会话能不能以它起手**（坏预设 `retain` 会拒启动会话）。
- **插件必填 Config 缺项会整条拖垮**：`plan-mode.section` 必填非空 —— 当时**三个预设都省了它**，
  ⇒ **三条全部激活失败**（设置页显示"加载失败"）。判据 = `预设体检.py` 的「必填 Config」组。
- **`customSkillDirs` 不能按 bundle 相对解析**：必须锚定 `%APPDATA%` 全局安装 **且** 带 `catch` 兜底。
- 🔴 **persona 里不许写 `{{…}}` 插值**（2026-10-18 事故）：本机 DSH 只注册 `provider`/`model`，
  `cwd` 被移除后 `{{cwd}}` 让 dev/prod **两条预设都起不了会话**。工作目录写**字面量**。
  判据 = `预设体检.py` 的**真渲染**（把文本喂给本机 DSH 自己的渲染器）+ 白名单**从已装 DSH 探出**。
- 🔴 **`remove_bundle` 会连带删掉 lockfile 里的 `link:` 依赖** ⇒ 除非挪目录别用它；
  重装必须给 installation spec `link:<路径>`（不然去 npm registry 找 `@local/*` 会 404）。
- 临时二分探针 `preset-probe` 已完成使命并**删除**；要再用见
  `工作区\投资系统定义_20261012\探针预设_已删除_模板.yml` + `.agents\skills\mode-preset\SKILL.md` §5。

## 文件

| 文件 | 作用 |
|:--|:--|
| `package.json` | `dsh.bundle.patch → ./cordis.patch.yml`（bundle 契约） |
| `cordis.patch.yml` | 三行 `@deepseek-ai/dsh-agent-preset` 声明（`dev` / `prod` / `staff`）+ 各自子行 + persona 文本（**内联**） |
| `README.md` | 本文件 |
