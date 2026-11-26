---
name: team-collab
description: 'A-data 三模式「Agent team 协作」协议正本(E:\A-data)：幕僚模式（staff）作为老板对外接口把任务派给开发/生产模式队友，以及 dev/prod 互相拉人干活的操作规程 —— 什么时候拉队友、`spawn_teammate` 的 `mode`（显式、未知 id fail-closed、不可嵌套建团）、team 提供方缺失时 fail-closed（不假装派单）、写权怎么切（不重叠、系统本体只归 dev、staff 只写台账）、缺陷单格式与清理流程、拉 prod 做只读验收的边界与项目-验收分离、任务板与留痕口径。本技能应在 Agent 要「拉一个队友/建个团/让生产模式现场验收/让开发模式清缺陷单/跨模式协作」，或判断"这活儿该 Lead 干还是队友干、谁有写权、怎么收尾"时使用。⚠️子代理被切断不发结算通知（inactive≠做完）⇒§2.5 静默三闸。⚠️ 预设装配走 mode-preset；岗位手册走 dev-mode / prod-mode / staff-mode。'
---

# Agent team 协作协议（team-collab）

> 权威口径：`.agents\docs\投资系统总纲.md` §6（三模式设计正本）；三个岗位手册 `dev-mode` / `prod-mode` / `staff-mode`；
> 预设装配与漂移判据 `mode-preset` + `%PY% scripts\v2\质检\预设体检.py`。
> 本文件 = **跨模式协作的契约**；命令口径一律走各域技能，不在这里重述。
> 立档：2026-10-16（老板拍板四项设计：缺陷单**单独开目录** `工作区\缺陷单\<YYYYMMDD>-NN\` · 协议写本技能 ·
> 纳入共享任务板 · 嵌套建团记录为约束不改 harness；同日晚追加 A/B/C 三项：验收例行化 · 缺陷单流水线 · 观察通道核查）。
> **2026-11-02 扩为三模式**：新增 `staff` 幕僚模式 = 老板对外接口/默认 Lead，只做沟通/派单/验收/汇报；
> 它**没有 delegation**（不能拉子代理），只能 `spawn_teammate(mode:'dev'|'prod')`。
>
> 🔴 **2026-11-26 能力现实（先读再拉人）**：本机 web profile 缺 `@deepseek-ai/dsh-experimental-agent-team-profile`，
> 只剩修饰插件 `@local/dsh-agent-team-mode` ⇒ **`spawn_teammate` 不可用**。协议不删，但**执行前必须先测**：
> 没有工具/报宿主态错误 ⇒ **fail-closed，不重试、不空转、不虚报"已派单"**；dev/prod 自己做并写缺陷单，
> staff 把**自足任务书全文**贴给老板、请他新开 dev/prod 会话；仍可只读核对与汇报，不得自称已验收。
> 三张夜间自动化卡（02:40 / 03:00 / 10:00）已改为 **dev 直跑**，不再依赖幕僚转派。

## 0. 铁律（违反任意一条都算事故）

1. **Lead 是唯一责任人与唯一对外接口**：队友是**手不是决策者**。拉人**不转移责任** ——
   最终由 Lead 验收并汇总报告。**设计口径：老板通常经幕僚模式（staff）**；但 2026-11-26 起 team 工具不可用，
   老板可直接开 dev/prod 会话 —— 那个会话的 Lead 就是它自己（逃生口），不要求它再找幕僚转派。
2. **每个队友 `mode` 必须显式**：`mode` 省略或写 `"inherit"` = 继承 Lead 模式，**别靠默认值**。
   未知 id 会被拒并列出可用 id（fail-closed，实测：`mode:"nosuchmode"` ⇒
   `unknown agent preset … available presets: standard, ptc, minimal, cordis, dev, prod, staff`）。
   ⚠️ **staff 不能被当队友拉起**：它没有 `spawn_teammate`、也不做具体工作 ——
   拉起它只会得到一个"我是幕僚，请派单给我"的空转体。幕僚只作**主会话模式**。
3. **`mode` 只能在建团那一刻定**，队友跑起来后不能换（`agent-preset/locked`）。
4. **🔴 只有 Lead 能建团 → 不可嵌套**：队友再调 `spawn_teammate` 必被上游守卫拒绝
   —— 实测原文 `only the Team Lead can create teammates`
   （`@deepseek-ai/dsh-experimental-agent-team\lib\index.js:546` 的 `TEAM_LEAD_REQUIRED`）。
   2026-10-16 老板拍板：**记录为约束、不改 harness** ⇒ 只设计"Lead 建团、队友执行"。
   需要多级 ⇒ 分多轮，每轮一个 Lead 建团。
5. **写权三分**：`dev` = 系统本体；`prod` = 只读系统 + 只写产出与台账；`staff` = **只写沟通台账、文件只读**。
   **跨模式队友只能干"Lead 那一侧许可的活"** —— dev 拉 prod 队友 = 只读验收/体验/反馈（不写系统本体、不改台账、
   不放宽判据）；**prod 也能拉 dev 队友**（老板 2026-10-16 明确要的能力；12:35 / 15:33 / 18:51 恢复后均实测成功）
   —— 交办出去的是**任务**，写权仍在 dev 队友身上，prod 自身仍只读。⚠️「prod 不可能拉起 dev 队友」**已作废**（成因见 §2）。
6. **结论必须落盘**：队友**交回证据 + 文件路径**，不是"我试过了"；临时产物进
   `工作区\<任务>_<YYYYMMDD>\`（`_` 前缀 = 过程文件），正式交付物进去掉下划线前缀的同行文件。

## 1. 什么时候拉队友（判据，不是口味）

| 局面 | 拉不拉 | 怎么配 |
|:--|:--|:--|
| **老板的需求（默认经幕僚）** | ✅ **幕僚的主路径** | staff 判定归属：系统本体 → `mode:'dev'`；投资服务 → `mode:'prod'`；两者都有 → 先 dev 后 prod（或并行，写权不重叠） |
| 多路**独立**审查 / 互不相干的探数 | ✅ 值得 | `mode:"dev"`，每路**写不同文件**，或纯只读 |
| 开发改了东西、要**现场体验**拿反馈 | ✅ **本次新建的能力** | `mode:"prod"`，任务里写死"只读、别修、交证据" |
| 缺陷单积压、要并行清理 | ✅ | `mode:"dev"`，**一张单一个队友**，写域不重叠 |
| 老板的口径取舍 / 三类红线（放宽判据 / 动生产台账 / 改生产约束） | ❌ 谁都不能替你拍 | 自己 grill 老板 |
| 一条命令就完事 | ❌ | 别为拉人而拉人（拉人有成本：上下文、时间、内存） |

## 2. 拉起一个队友（三步，实测可用）

```text
spawn_teammate({ name:'<kebab-case>', description:'<一行>', mode:'dev'|'prod', prompt:'<完整任务书>' })
→ 队友立刻跑起来；scoped 工具 = send_message / list_agents / wait_agent（+ 任务板，见 §5）
```

> ✅ **跨模式（`context:"fresh"`）2026-10-21 起插件 v24 = 「创建时组合」**：mode 写进随包 subagent 的
> `startActivation({request:{agentPreset}})`，子 Agent 创建即目标预设、**无事后换绑 ⇒ 无竞态**；两方向实测全通
> （`header.agentPreset` / 人格 / 工具面均符合）。仅 `context:"fork"` 走旧路径；旧失败形态与恢复配方
> ⇒ `references\协作细则.md` §C4（缺陷单 `工作区\缺陷单\20261021-03\`）。

- **`prompt` 是唯一上下文**（`context:"fresh"`）⇒ **必须自足**：身份、任务、判据、边界、
  回传格式、"做完停下"。别假设它知道你这轮会话里发生了什么。
- **回传格式写死在 prompt 里**：逐条编号 + 要求实测证据 + **要求它写"哪些没验证"**。
- 收报告：`wait_agent`（等状态/信箱变化）→ 报告到了直接读；落盘证据**自己再核一遍**
  （2026-10-16 实测：队友自述"命中"的证据文件，Lead 复读后确认，并对其中一条**更正了队友的判读**）。
- 队友跑完会 `inactive`；**inactive ≠ 任务完成**；⚠️ 更关键：**「被切断」与「做完了」在 `list_agents` 上长得一模一样**
  （都报 `inactive`，且被切断时**没有任何通知**）⇒ 收尾判据见 **§2.5 静默三闸**，别用 `inactive` 当结论。

## 2.5 静默三闸（2026-11-06 A1；老板 11-05 一天 5 次说「子代理停了」）

> 🔴 **实测机制（别再猜）**：DSH 子代理只有两条收尾路径，而 Lead 的工具把两者显示成同一个样子 ——
> · **正常收尾** = `turn/end reason.kind=completed` ⇒ 父会话 0~10 秒内收到
>   `Background subagent <id> finished …` 结算通知（11-05 实测 15:53:24→15:53:24、16:35:54→16:36:04）；
> · **被切断**（宿主进程 dispose/重启、agent loop 被 abort）= 会话里**没有 live 收尾**，只在下次唤醒时由
>   `dsh-session\lib\types\repair.js::openTurnClosers` 补写**合成** `turn/end reason.kind=interrupted`
>   ⇒ **一句通知都不发**；`list_agents` 照样只报 `status:"inactive"`（`team/member` 只有
>   `provisioning`/`active`/`failed` 三种相位，**没有 finished**）。
> ⇒ **「inactive + 没有结算通知」= 异常中断**，不是"做完了在等我"。

1. **闸一（子代理侧）收工必回执**：任务书里写死 —— 每次收工前 `send_message` **三行**：
   **①交了什么（文件路径）②没交什么（缺口/未验证）③下一步建议**。
   **不许**用"最后一条助手消息"代替回传（被切断时那句话根本到不了 Lead 手里）。长报告 = 先回传摘要再落文件。
2. **闸二（Lead 侧）双信号才算一轮结束**：只有收到**结算通知**或**队友回传**，才允许向老板报"做完/在跑"；
   `inactive` 不算。派单后 **≤10 分钟**自查一次（`list_agents` + 看产物 mtime），其后每 15~20 分钟一次；
   两次自查无新增产物 ⇒ 按异常中断处置：**续派（`send_message`，它上下文还在）或重派，并立刻回报老板**，
   不许静默干等。
3. **闸三（机械判据）静默体检**：`references\子代理静默体检.py`（只读会话日志；13 例自检）
   ```bat
   %PY% .agents\skills\team-collab\references\子代理静默体检.py --self-test   :: rc=0，纯内存
   %PY% ...\子代理静默体检.py --sid <Lead会话uuid>    :: 真读会话需 zstandard ⇒ 隔离解释器
   ```
   rc=1 = 本团存在「被切断后**老板先发现**」或「Lead 超阈值才发现」。**团收尾必跑**；
   老板问"子代理停了？"时先跑它再答。🔴 rc=1 不许只记台账：必须落一条 Lead 侧动作（续派/重派/回报）。
   📖 判据细节与 11-05 五次实证 → `references\协作细则.md` §D。

## 3. 写权切分（同一文件只给一个人）

- 建团**之前**先列清单：`队友名 → 允许写的路径集合`，**两两不重叠**；重叠就改任务分解。
- 只读队友写什么？—— 只写 `工作区\<任务>_<YYYYMMDD>\` 下的**证据文件**，文件名带队友名/后缀。
- **系统本体（`scripts\` / `apps\strategy\` 默认 / `crates\` / `.agents\` / 预设 / 门禁）只归 dev**；
  即使是 dev 队友，也要在任务书里点名写权，Lead 保留**唯一合并权**。
- 队友**不提交 git**；合并、制品重建、门禁由 Lead 收口（否则"谁改的、跑没跑过"对不上）。

## 3.5 拉 prod 做「现场验收」——例行化（2026-10-16 老板批 A）

- **判据**：凡是"**看得见的功能改动**"（新命令/新面板/新脚本/新产物），**默认就该拉一次 prod 队友验收**，
  不再靠"记得拉"；**我自己不算验过**（项目 ≠ 验收，铁律 1）。
- **四步**：① 改动落盘且判据变绿 → ② `spawn_teammate(mode:'prod')` 发任务 →
  ③ 收报告 + **自己复读它的证据**（不转述）→ ④ 结论登记 `工作区\AgentTeam验收_<YYYYMMDD>\`。
- **prod 队友任务书必须含**：改动是什么 / **原样可跑的命令** / 可观测的验收点 /
  硬边界（只读系统、只写产出、别顺手修、不放宽判据）/ 回传格式（逐条 + 实测证据 + 文件绝对路径 +
  **"哪些没验证、怎么验证"**）。
- ⚠️ **前置自测**：发任务前先试一次跨模式拉起（同模式成功**不能**证明跨模式可用）；仍失败则按
  `references\协作细则.md` §C4 取证/恢复后重试，仍不通才**退回自测并标"未经独立验收"** + 出缺陷单。
- 📖 **任务书与回传验收单模板**（照抄填空）：`references\协作细则.md` §A。

## 4. 缺陷单（三个模式的通用货币）

- **位置**：`工作区\缺陷单\<YYYYMMDD>-NN\缺陷单.md` —— **一张单一目录**（老板 2026-10-16 口径：
  **单独开一个文件夹**），同目录放**证据**（**只增不改**）；库说明 `工作区\缺陷单\README.md`。
- **frontmatter 必填**：`id`（`DEF-YYYYMMDD-NN`，与目录名一致）/`title`/`status`(open·fixing·closed·accepted)/
  `severity`(low·medium·high·critical)/`owner`(dev·prod·boss)/`opened`/`closed`/`area`/**`acceptance`**。
- **正文六段**（缺段 = 没写完）：现象 · 复现命令 · 期望 vs 实际 · 影响 · **建议动作＋反方考量** · 验收判据。
- **流水线（C）**：`%PY% scripts\v2\缺陷单.py new|list|show|close|reopen|note|sync`
  （⚠️ `close` 不删证据、不改正文；**2026-11-05 起 `close`/`reopen`/`note` 会同歩正文 `> 状态：` 行** ——
  此前 `close` 只改 frontmatter ⇒ 全库 238 张里 **223 张** `list` 与 `show` 打架。`note` = 追加读数不动状态；
  `reopen` = 判据侧关了但**数据面没解决**时才往回走；`sync` = 全库对账，缺省 dry-run、`--apply` 才写）。
- **判据 = 门禁「缺陷单域」**（`scripts\v2\质检\缺陷单体检.py`，自检 **18 例**）：D1 库结构 · D2 frontmatter ·
  D3 六段无占位 · D4 关单留痕 · **D5 证据不可改（sha256）** ·
  **D6 验收判据指纹（`acceptance:` 行被改 ⇒ 判红，需人 `--accept <id>` 签字）** ·
  D7 过期未清须有 `review_by` · **D8 在册单正文 `> 状态：` 行 == frontmatter**（`list` 与 `show` 不许打架）。
- **清理流程（dev 侧四级）**：① `缺陷单.py list` 列单排优先级 → ② 分叉先 `ask_user_question`
  **一次性**问老板（带推荐项），**拿到表态立即执行** → ③ **建团并行**：一单一个队友（写域不重叠），
  Lead 兜底合并与门禁 → ④ 修完写报告 + `close <id> --note '<判据怎么变绿>'`。
- 🔴 **不许把"清理"做成"放宽"**：修缺陷 = 让它符合**原判据**；放宽判据 / 登记豁免仍属三类红线
  （**D6 就是这条的机械化身** —— 改"什么算合格"必须经老板）。
- 📖 frontmatter/六段/生命周期/D1~D8 逐条：`references\协作细则.md` §B。

## 5. 共享任务板（老板 2026-10-16 定：纳入协议）

- 三件套：`team_task_create`（写清验收判据与 `write_scopes`）→ `team_task_get` 读最新 revision →
  `team_task_update action=claim`（带 `expected_revision`）→ 干完 `complete`（**附证据**）。
- `blocked_by` 只记依赖、不驱动流程（不会唤醒 owner）；小任务不必上板，多队友/多天/要追溯才用。

## 6. 与预设/harness 的关系（别搞混层次）

- 团队工具**不写在预设里**（profile 级 bundle 提供，dev/prod/staff 一视同仁）；`mode` 参数来自本机 Host 插件
  `@local/dsh-agent-team-mode`（fail-closed，且**已补记 `agent-preset/selected`** —— 见缺陷单 `DEF-20261016-02`）。
  `mode` 校验读**活 registry**（`presets().list()`）⇒ 新增预设 id **不用改插件**（2026-11-02 侦察实测）。
- dev/prod persona 里各有一段本协议短纪律，由 `预设体检.py` 保证**成对**（单边漂移判红）；
  staff 是更强的派单/验收/汇报纪律（`staff-mode` §2~§4），不参与成对判据。

## 7. 实测结论与留痕

- **逐条实测清单（①~⑧）与留痕在 `references\协作细则.md` §C3 / §C4**（含双向硬证据、复验、轨迹解压配方）。
- ⚠️ **脆弱点**：`context:"fork"` 仍走旧换绑路径（§2）；fresh 跨模式已由插件 v24 修好 —— 发任务前仍建议自测一次，同模式成功**不能**代替。
- **双向跨模式已验**：`prod Lead → dev 队友` 于 2026-10-21 复测通过（`DEF-20261016-08` 已 closed）；
  仍未验证：**队友自己**用任务板（2026-10-30 才把「claim/complete」写进任务书，尚无回传证据）；
  **幕僚（staff）拉 dev/prod 的端到端**：2026-11-02 新建，验证留痕 `工作区\幕僚模式_20261102\`
  （未验证项会在该目录的报告里明说，别当已验证用）。
  留痕：`工作区\AgentTeam验收_<YYYYMMDD>\`；跨模式证据 = `工作区\AgentTeam排障_20261021\` + `工作区\缺陷单\20261021-03\`。
