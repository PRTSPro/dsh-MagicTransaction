---
name: mode-preset
description: 'DSH 三模式预设（dev 开发模式 / prod 生产模式 / staff 助理模式，2026-12-10 由幕僚模式重做）的装配·自检·改动·卸载手册(E:\A-data)。本技能应在用户要求"装预设/换模式/切开发模式/切生产模式/切幕僚模式/预设不生效/预设选不到/预设坏了/改预设/改一下你的人设或工具/给预设加工具/卸载预设"，或 Agent 需要核对预设装配状态（Loader 行是否 active、listConfigs 是否 7 条、源码目录还在不在、三个预设有没有漂移）、按协议改 persona/工具矩阵并重新装配、排查"预设声明了但会话里没人格"时使用。⚠️ 管的是**预设这条 Harness 侧落地链**(bundle→install_bundle/set_bundle→reconcile→新会话验证)与**三个预设有无漂移**；系统定义走 .agents\docs\投资系统总纲.md §6，开发岗位走 dev-mode，投资服务岗位走 prod-mode，沟通/派单岗位走 staff-mode。'
---

# 三模式预设装配手册（mode-preset）

> 权威口径：`AGENTS.md`（技能资产化/新鲜度约定）、`.agents\docs\投资系统总纲.md` §6（三模式设计正本）、
> `.agents\docs\技能体系.md`（frontmatter 铁律/体检与镜像）。
> 本文件 = 铁律 + 装配流程 + 判据；排障见 §5。
>
> **2026-11-26 变更**：三张夜间自动化卡（02:40 / 03:00 / 10:00）由「幕僚轮」改为「开发轮」，
> 正本 `每日质检_0210.md` / `每日复盘_0300.md` / `每日运维_1000.md` 已改 dev 直跑；persona 的
> 「Agent team 协作」段改为「先测能力，缺提供方则 fail-closed」；staff 明确「无 `spawn_teammate`
> 不假装派单」。⚠️ **卡必须显式绑 `target.create.agentPreset="dev"`**（本机 profile 的
> `selectedDefault` 仍是 `staff`；只写 `target.kind=new` 会继承 staff 只读而停轮）。判据 =
> `日更自动化体检.py` 的 `④c-2`；改完仍按 §2 重载 + **新会话**验证。

## 0. 铁律（违反本轮作废）

1. **预设不是安全边界**：管的是 Agent 级**身份/工具/提示词**；沙箱权限、模型选择、审批策略属
   会话/部署级 —— 别承诺"装了预设就自动只读/自动放行"。
2. **源码目录不可挪、不可删**：profile 侧是 **junction**（`link:E:/A-data/apps/dsh_modes_preset`）。
   要挪：`remove_bundle` → 挪目录 → 从新路径 `install_bundle`。
3. **改完必须在\*新会话\*验证**：已开会话保留它启动时的插件 revision —— 拿老会话"验证"是假阴性。
4. **注册表不扫目录、不接受预设路径**：唯一入口 = bundle patch 插一行 `@deepseek-ai/dsh-agent-preset`
   ＋ `plugin_manager install_bundle`。
5. **一处三模式**：`dev` / `prod` / `staff` 的声明写在**同一个** `cordis.patch.yml` 里，别分裂成多份
   （分裂就会漂移；漂移是这条链最典型的失效）。
6. **persona 文本内联**：不写外链 —— `cordis:include` 只挂载入口列表、不检视文本文件，
   外链一失败就是**静默无人格**。改 persona 就改 YAML 里那段文本。
7. **改完必跑判据**：`%PY% scripts\v2\质检\预设体检.py`（门禁「预设域」，含 **19 例**负例/反向控制自证
   + **真渲染 2 例**：把 persona 文本喂给**本机 DSH 自己的渲染器**跑一遍）——
   它判「**逐预设对**（dev↔prod / dev↔staff / prod↔staff）的行集与值只允许差在声明过的差异上」
   ＋ **dev/prod persona 的「Agent team 协作」段必须逐字成对**
   （2026-10-16 加：散文段的漂移不会让工具矩阵变化，`check_diff`/`check_semantics` 一条都不红）
   ＋ **staff 的能力面**（32 行 / `tool-fs` 可写 / 装插件两行在册但禁用 / 无 `tool-cordis`）；
   `--self-test` 证明判据**能红**。
8. **不动内置预设与用户选择**：`standard`/`ptc`/`minimal`/`cordis` 一行不改；
   `agent-preset-registry` 的 `default`/`selectedDefault` 也不动。
9. 🔴 **persona 里不写 `{{…}}` 插值**（2026-10-18 事故立的铁律）：本机 DSH 只注册
   `provider`/`model` 两个提示词变量，**升级会改这个集合**（`cwd` 就是这么没的），
   而渲染抛错 = **整条预设起不了会话**（不是静默降级）。要写工作目录就写**字面量**
   （运行时上下文本来就带 `Current working directory`）。判据 = 第 7 条的真渲染。

## 1. 资产位置（改一处要核三处）

| 角色 | 路径 |
|:--|:--|
| **源码正本**（改动只改这里） | `E:\A-data\apps\dsh_modes_preset\`（`package.json` + `cordis.patch.yml` + `README.md`） |
| 设计正本（为什么这么设计） | `.agents\docs\投资系统总纲.md` §6 |
| 岗位手册 | `.agents\skills\dev-mode\SKILL.md` · `.agents\skills\prod-mode\SKILL.md` · **`.agents\skills\staff-mode\SKILL.md`** · **协作协议 `.agents\skills\team-collab\SKILL.md`**（dev/prod persona 都点名它；staff 是默认 Lead） |
| 机械判据 | `scripts\v2\质检\预设体检.py`（门禁「预设域」） |
| profile 侧装配 | `~\.dsh\profiles\web\node_modules\@local\dsh-modes-preset`（**junction**） |

## 1.1 🔴 血缘：**dev/prod 各对应一个原生模式；staff 是自研**（2026-10-13 核对 / 2026-11-02 加 staff）

| 本仓预设 | 来源（DSH 原生） | 差异 |
|:--|:--|:--|
| `dev` 开发模式 | **`cordis` 创造模式** | 行集按 DSH 0.2.2 原生 cordis 重同步（**32 行**，含 group 子行）；配置另有项目覆盖 |
| `prod` 生产模式 | **`ptc` PTC 模式** | 行集按 DSH 0.2.2 原生 ptc 重同步（**32 行**）；项目覆盖：`tool-schedule`→`@local/...`、prod 独有 `tool-executor-ptc` |
| `staff` 助理模式 | **自研**（2026-12-10 由「只读路由」改为**prod 同构 + 可写**） | **32 行** = prod 行集合逐行同构 + `tool-fs` 可写；装插件两行在册但禁用、无 `tool-cordis`；**不是**任何原生模式的复制 |

⚠️ 原生侧 `cordis` 与 `ptc` 是**并列变体**（都 = `standard`(33) + 1 个插件），**不是谁基于谁**
—— 别记成"创造模式改造自 PTC 模式"（已实测证伪）。
⚠️ 判会话模式**不能靠工具清单反推**（`dev`/`cordis` 矩阵相同、`prod`/`ptc` 也相同）
⇒ 只能看 `agent-preset/selected` 的值。
📖 原生 4 模式全表 / 中文名来源 / 为什么必须记这条：`references\血缘与原生模式.md`。

## 2. 装配 / 重装 / 卸载 / 迁移

```
# 首次安装（或依赖版本会变时）
plugin_manager install_bundle  target=link:E:\A-data\apps\dsh_modes_preset
# 改完 cordis.patch.yml 让它生效（本 profile 有 HMR，2026-11-02 实测）：
plugin_manager set_bundle      target=@local/dsh-modes-preset  enabled=false
plugin_manager set_bundle      target=@local/dsh-modes-preset  enabled=true
plugin_manager remove_bundle   target=@local/dsh-modes-preset
# 迁移（不可直接 Move）：remove_bundle → 挪目录 → install_bundle(link:新路径) → §3 四条
```

### 2.0 🔴 **改完 yml 必须"真重载"：`install_bundle` 不是重载手段**（2026-11-07 实锤，本轮最贵的一条）

事故形态（`REQ-20261107-09` 文档同步轮）：`cordis.patch.yml` 已改（域数 45/27/75 → 47/27/76、
「一处两模式」→「一处三模式」），`预设体检.py` 全绿、`list_plugins` 三条 preset 全 `enabled/active`、
`install_bundle` 也跑了 —— **但新开的 dev 会话读到的仍是旧 persona**。

实测定位（四条互相印证，别再重新查）：

| 观测 | 值 | 含义 |
|:--|:--|:--|
| 源 `cordis.patch.yml` mtime / sha256 | 12:22:45 / `5f0aeaf2…` | 改动确已落盘 |
| **profile 侧 junction 落地 sha256** | **同 sha** | ⇒ **不是**"装了旧拷贝/指错目录"，内容一直是对的 |
| **DSH host 进程启动时间** | **03:15:51**（远早于 12:22） | ⇒ 内存里的 composition 停在启动那一刻 |
| `install_bundle` 返回 | `{"changed":false,"application":"failed","error":{"code":"already-installed"}}` | ⇒ **完全 no-op，什么都没重载** |
| `set_bundle enabled=false` → `true` | 两次都 `{"changed":true,"application":"applied"}` | ⇒ **这才是重载**；重载后新会话读到 47/27/76 + 一处三模式（外探针 `persona-probe2` 复验） |

**定论**：
1. `install_bundle` 只用于**首次安装 / 换路径**；对**已装且版本未变**的 bundle 是 no-op（`already-installed`）——
   **它不是"改完 yml 让它生效"的手段**，写进流程会让人以为做过了。
2. 真重载 = **`set_bundle enabled=false` → `set_bundle enabled=true`**，判据 = 两步都返回
   `application: "applied"`（`restart-required` ⇒ 才按原命令行重启 `dsh web`）。
3. **唯一真判据 = 新会话里读到的 persona 原文**（已开会话保留启动时的组合，拿老会话验是假阴性）。
   核这几条**字面**：`50 域` / `29 域` / `79 域` / `一处三模式`；出现 `47 域` / `27 域` / `76 域` / `一处两模式` /
   「两个同事」= **没重载**。
4. **机械留痕**（`预设体检.py`，门禁「预设域」）：
   - `judge_install_copy`：每个装了本 bundle 的 profile，落地 `cordis.patch.yml` 的 sha256 必须 == 源仓那份；
   - `judge_reconcile_state`：读 `.agents\state\预设装配.json` —— **源 sha 变了却没登记 ⇒ 判红**
     （就是上面这次的形态）；`persona_expect` 里的串在源文本找不到 ⇒ 判红；
   - 流程：改 yml → `预设体检.py` → `set_bundle false→true`（看 `applied`）→ **新开会话核 persona**
     → `预设体检.py --mark-reconciled` → `预设体检.py --new-session-verified`（`new_session_verified_at` 缺失只 WARN，
     因为"内存是否真重载"只有开新会话能证，判据不冒充）。

⚠️ **`install_bundle target=<路径>` 不幂等**（2026-10-13 实测）：对**已装且版本未变**的 bundle 会抛
`ambiguous-install`（源码 `dsh-plugin-manager/lib/index.js:1778-1782` —— `installed` 只收**版本有变化**
的依赖，为空时回退按 `spec === name` 匹配，而**路径 spec 匹配不上包名** `@local/dsh-modes-preset`
⇒ `target === undefined`）。`install_bundle` 只用于**首次安装 / 换路径**（spec 用 `link:<路径>`）。

🔴 **2026-11-02 实测（本机现状，更新 2026-10-30 那条）**：
- 本 profile `include:hmr` = **active**；`set_bundle target=@local/dsh-modes-preset enabled=false` → `true`
  两步都返回 **`application: "applied"`**，随后 `cordis_inspect_query` 的 `listConfigs` **立即**从 6 条变
  **7 条**（含 `include:preset-staff`）⇒ **改 patch 不必重启 DSH**。
  ⚠️ 2026-10-30 曾实测 `application` 恒 `restart-required`（`restartReason: unmanaged-plugin`）——
  两次差异未查明（未验证项），所以**判据仍是 `application` 字段**：`applied` ⇒ 开新会话直接验；
  `restart-required` ⇒ 才按原命令行重启 `dsh web`。
- **`remove_bundle` 会连带删掉 lockfile 里的 `link:` 依赖** ⇒ 之后用**包名** `install_bundle` 会去
  npm registry 找 `@local/dsh-modes-preset` 并 **`ERR_PNPM_FETCH_404`**（2026-10-30 踩过：差点把两个预设弄丢）。
  **重装必须给 installation spec**：`install_bundle target=link:E:\A-data\apps\dsh_modes_preset`。
  结论：**除非要挪目录，否则永远别 `remove_bundle`** —— 改 patch 只需 `set_bundle false→true`（或重启）。

## 3. 自检四条（装完必跑，全过才算成）

| # | 判据 | 怎么看 |
|:--|:--|:--|
| ① | Loader 行在且 active | `list_plugins` → `include:preset-dev` / `include:preset-prod` / `include:preset-staff`：`enabled: true` + `fiberPhase: active` —— ⚠️ **这只证明"声明行在"，不证明"预设健康"**（`activate()` 把异常吞进 `record.broken`，行照样 active）⇒ 真正的判据是 ④ |
| ② | 注册表登记 | `cordis_inspect_query` host/Config/listConfigs `{name:'@deepseek-ai/dsh-agent-preset'}` → 内置 4 + 本包 3 = **7** 条（排障期临时加的诊断预设会让它变多；临时预设也必须登记进 `预设体检.py`，否则判红） |
| ③ | bundle 在册 | `list_bundles` → `@local/dsh-modes-preset`：`installed: true`，rows 含 `preset-dev`/`preset-prod`/`preset-staff` |
| ④ | **真在会话里生效** | **开新会话分别选三个模式**，看人格是否生效（唯一真判据）；预设"坏"了会在 `retain` 拒启动会话，起不来就是它。🔴 要**核字面**：`50 域` / `29 域` / `79 域` / `一处三模式`；出现 `47 域` / `27 域` / `76 域` / `一处两模式` / 「两个同事」= **没重载**（见 §2.0）。验完跑 `预设体检.py --new-session-verified` 留痕 |

补充：`%PY% scripts\v2\质检\预设体检.py`（改过 YAML 后必跑）+ `--dump-rows` 看解析出的行集合
（本文件第一次写就靠它发现"差异表写错了"）。

**改完 yml 的完整顺序（2026-11-07 起，缺一步就白改）**：
`改 cordis.patch.yml` → `预设体检.py`（结构/差异/真渲染）→ **`set_bundle false→true`（两步 `applied`）**
→ **新开会话核 persona 四条字面** → `预设体检.py --mark-reconciled` → `预设体检.py --new-session-verified`。
⚠️ 夹在中间的 `install_bundle` **不是重载**（见 §2.0）；`--mark-reconciled` 之后若又改了 yml，
判据会**判红**直到重新走一遍重载 + 登记（门禁「预设域」）。

## 4. 改动后的收尾

1. 技能有改动 → `%PY% scripts\v2\质检\技能体检.py` 再 `--sync` 同步 `.dsh\skills\` 镜像。
2. 结构/参数变了 → 先改总纲 §6 与 `AGENTS.md` 索引，再交付（新鲜度约定）。
3. 门禁「预设域」是这条链的判据；**它不是投资域**，别塞进 `run_all` 的 T1~T10。
4. 🔴 **改预设/技能/文档不需要全量门禁**（2026-11-02 老板当场叫停，原话：「我搞不懂，你创建一个预设
   为什么要搞全量质检门禁」）：正确档位 = `%PY% scripts\v2\质检\门禁.py --affect <本次改动路径>`
   （自动命中 预设域/必驻层/CLI 契约/CLI 注册表/技能体检/自检覆盖/判据自检，**约 1 分钟**），
   或 `--sec`（31 域/~2min）。**不要**跑无旗标全量 88 域（~49min，还会扫数据域）——
   `AGENTS.md` **5b**：默认 `--affect`；只有跨 `scripts\v2` 公共层 / 日更链 / 门禁本体 / 发布前才 `--full --yes`。
   （2026-11-02 本轮实际跑过 `--affect` 8 域 rc=0；全量跑到一半被老板叫停。）

## 5. 故障处置（实测过的坑）

> 🔴 **2026-11-02 实测：本机 HMR 路径可用** —— `set_bundle false→true` 两步都返回 `application="applied"`，
> `listConfigs` 立即 6→7 条 ⇒ **改 patch 不必重启 DSH**（开新会话/新队友即生效）。
> ⚠️ 2026-10-30 曾实测恒 `restart-required`（成因未查明，未验证项）⇒ **以 `application` 字段为准**：
> `applied` 免重启；`restart-required` 才按原命令行重启 `dsh web`（两个 `--trusted-host` 不能丢）。
> `remove_bundle` 会删 lockfile 的 `link:` 依赖，除非挪目录别用它，重装必须 `install_bundle target=link:<路径>`。

| 现象 | 成因 | 处置 |
|:--|:--|:--|
| 新会话选不到模式 | bundle 未装 / 行非 active | `SKILL.md` §3 ①③ 先核；看 `list_plugins` 有无 `broken` 诊断 |
| 行是 schema 但会话没人格 | persona 渲染失败（插值变量未注册 / `prefix` 非字符串） | 预设体检的**真渲染**判据会点名（把文本喂给本机 DSH 自己的渲染器）；白名单**从已装 DSH 探出**（2026-10-18 前是硬编码 ⇒ 假绿） |
| 🔴 **升级 DSH 后** dev/prod **会话起不来**：`unknown prompt variable "{{cwd}}" in section "deployment:persona-suffix"; registered variables: provider, model` | persona 用了**升级后不再注册**的插值变量（2026-10-18 实锤：DSH 升级后只剩 `provider`/`model`，`cwd` 没了） | persona 里**不写插值**（`SKILL.md` §0.9）→ 改成字面量 → **重启 DSH** → 开新会话；判据 = 预设体检「真渲染」（真跑会**逐字复现**这句报错） |
| 三个模式行为漂移（越差越远） | 声明被分裂 / 单边改动 | `预设体检` 会红（`PAIR_DIFF` 逐对比对 + 值级比对 + staff 能力面）；恢复「一处三模式」 |
| 🔴 **升级 DSH 后全绿、但能力面落后一个版本** | 判据只做「我们三个互相比对」，从不看上游；原生预设行集/Config 键会变（子路径删除、键改名、插件标废弃**都不报错**） | 升级后必须：`dsh --dump-config` 无解析错 → 与原生 `dsh-web-app\presets\{cordis,ptc}.patch.yml` 逐行 diff → 同步 `预设体检.py` 期望 → `set_bundle false→true` → 新会话/新队友核人格；详见 `.agents\docs\DSH升级与适配.md` |
| staff 被改回只读 / 装插件闸门被打开 / 拿到 cordis | 手滑或回滚不彻底 | `预设体检` 的 `STAFF_REQUIRED` / `STAFF_FORBIDDEN` / `tool-fs` 可写判据 / `STAFF_PLUGIN_ROWS_OFF` 会红（含 7 条负例自证） |
| 只有一侧 persona 多了/少了「Agent team 协作」段，或两侧措辞不一致 | 散文段的单边改动 —— **工具矩阵完全不变**，差异/值级比对都不会红 | 跑 `预设体检.py`：**team 段成对判据**会点名（2026-10-16 加，含 2 条单边漂移负例）；两侧同改即可 |
| `Packages: -2` / pnpm 骂 peer deps | 与本包无关：`dsh-find-plugin@0.4.0` 与 runtime 不兼容、本就 disabled，装 bundle 时被顺带清掉 | 无需处置 |
| 目录一挪预设就挂 | junction 不是拷贝 | `SKILL.md` §2 顺序：`remove_bundle` → 挪 → `install_bundle(link:新路径)` → 自检四条 |
| 装了但「没变化」 | 在**老会话**里验证，或没重启 DSH | 重启 DSH → 开新会话 |
| `install_bundle` 报 `ambiguous-install`（`application: failed`、`changed: false`） | 该 bundle **已装且版本未变**，路径 spec 匹配不上包名 | 改完 patch **只改文件 + 重启**；`install_bundle` 只用于**首次安装 / 换路径**（spec 用 `link:<路径>`） |
| 🔴 设置页「加载失败」／会话起不来，而 `list_plugins` 全绿 | **声明行 active ≠ 预设健康**（`activate()` 把异常吞进 `record.broken`）+ 插件**必填 Config 缺项** —— 实锤：`@deepseek-ai/dsh-plan-mode` 的 `section` 必填非空，当时**三个预设都省了它** ⇒ 三条**全部**激活失败 | 跑 `预设体检.py`（「必填 Config」组会点名）→ 补必填项 → **重启 DSH** → **开新会话**验证；**别拿 `list_plugins` 当判据** |
| 开发模式少了「预设作者」技能（`cordis-plugin-development` 等） | `skill-filesystem.customSkillDirs` 的 `!!js` 求值失败**被兜底吃掉**（返回 `[]`）—— 兜底是为了「绝不拖垮挂载」，代价是**静默少技能** | 核表达式是否锚定 `%APPDATA%` 全局安装（`~\.dsh\profiles\...\node_modules` 下**没有** `@deepseek-ai/dsh-agent-preset`，只有 junction 到全局）；可用 node 复算该表达式；体检有 2 条负例盯它 |
| 要二分定位「哪一行弄坏了预设」 | 探针已删（它只在排障期存在） | 模板 `工作区\投资系统定义_20261012\探针预设_已删除_模板.yml` → 粘回 patch 的 `- insert:` 下 → **在 `预设体检.py` 的 `PID_NAMES`/`SHARED_EXPECTED_LEN` 登记**（不登记判红）→ 重启 → 开新会话看能否起手；**用完删掉** |

## 6. 这个预设层**不做**什么

- 不改模型/推理档、沙箱与审批（会话级）；不装第三方插件（`dev` 有装插件能力但那是给"改这三个预设"用的）；
- 不代替各域技能：预设有**身份与路由**，命令正本永远在各域 `SKILL.md`。
