---
name: mode-preset
description: 'DSH 双模式预设（dev 开发模式 / prod 生产模式）的装配·自检·改动·卸载手册(E:\A-data)。本技能应在用户要求"装预设/换模式/切开发模式/切生产模式/预设不生效/预设选不到/预设坏了/改预设/改一下你的人设或工具/给预设加工具/卸载预设"，或 Agent 需要核对预设装配状态（Loader 行是否 active、listConfigs 是否 6 条、源码目录还在不在、两个预设有没有漂移）、按协议改 persona/工具矩阵并重新装配、排查"预设声明了但会话里没人格"时使用。⚠️ 管的是**预设这条 Harness 侧落地链**(bundle→install_bundle/set_bundle→重启→新会话验证)与**两个预设有无漂移**；系统定义走 .agents\docs\投资系统总纲.md §6，开发岗位走 dev-mode，投资服务岗位走 prod-mode。'
---

# 双模式预设装配手册（mode-preset）

> 权威口径：`AGENTS.md`（技能资产化/新鲜度约定）、`.agents\docs\投资系统总纲.md` §6（双模式设计正本）、
> `.agents\docs\技能体系.md`（frontmatter 铁律/体检与镜像）。
> 本文件 = 铁律 + 装配流程 + 判据；排障见 §5。

## 0. 铁律（违反本轮作废）

1. **预设不是安全边界**：管的是 Agent 级**身份/工具/提示词**；沙箱权限、模型选择、审批策略属
   会话/部署级 —— 别承诺"装了预设就自动只读/自动放行"。
2. **源码目录不可挪、不可删**：profile 侧是 **junction**（`link:E:/A-data/apps/dsh_modes_preset`）。
   要挪：`remove_bundle` → 挪目录 → 从新路径 `install_bundle`。
3. **改完必须在\*新会话\*验证**：已开会话保留它启动时的插件 revision —— 拿老会话"验证"是假阴性。
4. **注册表不扫目录、不接受预设路径**：唯一入口 = bundle patch 插一行 `@deepseek-ai/dsh-agent-preset`
   ＋ `plugin_manager install_bundle`。
5. **一处两模式**：`dev` 与 `prod` 的声明写在**同一个** `cordis.patch.yml` 里，别分裂成两份
   （分裂就会漂移；漂移是这条链最典型的失效）。
6. **persona 文本内联**：不写外链 —— `cordis:include` 只挂载入口列表、不检视文本文件，
   外链一失败就是**静默无人格**。改 persona 就改 YAML 里那段文本。
7. **改完必跑判据**：`%PY% scripts\v2\质检\预设体检.py`（门禁「预设域」，含 **14 例**负例/反向控制自证
   + **真渲染 2 例**：把 persona 文本喂给**本机 DSH 自己的渲染器**跑一遍）——
   它判「两个预设的行集与值只允许差在声明过的差异上」＋ **persona 的「Agent team 协作」段必须逐字成对**
   （2026-10-16 加：散文段的漂移不会让工具矩阵变化，`check_diff`/`check_semantics` 一条都不红）；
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
| 岗位手册 | `.agents\skills\dev-mode\SKILL.md` · `.agents\skills\prod-mode\SKILL.md` · **协作协议 `.agents\skills\team-collab\SKILL.md`**（两个 persona 都点名它） |
| 机械判据 | `scripts\v2\质检\预设体检.py`（门禁「预设域」） |
| profile 侧装配 | `~\.dsh\profiles\web\node_modules\@local\dsh-modes-preset`（**junction**） |

## 1.1 🔴 血缘：**两个本仓模式各对应一个原生模式**（2026-10-13 逐行核对）

| 本仓预设 | 来源（DSH 原生） | 差异 |
|:--|:--|:--|
| `dev` 开发模式 | **`cordis` 创造模式** | 插件 **34/34 相同**，只换 persona |
| `prod` 生产模式 | **`ptc` PTC 模式** | 插件 **34/34 相同**，只换 persona |

⚠️ 原生侧 `cordis` 与 `ptc` 是**并列变体**（都 = `standard`(33) + 1 个插件），**不是谁基于谁**
—— 别记成"创造模式改造自 PTC 模式"（已实测证伪）。
⚠️ 判会话模式**不能靠工具清单反推**（`dev`/`cordis` 矩阵相同、`prod`/`ptc` 也相同）
⇒ 只能看 `agent-preset/selected` 的值。
📖 原生 4 模式全表 / 中文名来源 / 为什么必须记这条：`references\血缘与原生模式.md`。

## 2. 装配 / 重装 / 卸载 / 迁移

```
# 首次安装（或依赖版本会变时）
plugin_manager install_bundle  target=E:\A-data\apps\dsh_modes_preset
# ⚠️ 改完 YAML **不会热重载**（2026-10-30 实测：application 恒 restart-required）⇒ 必须重启 DSH
plugin_manager set_bundle      target=@local/dsh-modes-preset  enabled=true
plugin_manager remove_bundle   target=@local/dsh-modes-preset
# 迁移（不可直接 Move）：remove_bundle → 挪目录 → install_bundle(link:新路径) → §3 四条
```

⚠️ **`install_bundle target=<路径>` 不幂等**（2026-10-13 实测）：对**已装且版本未变**的 bundle 会抛
`ambiguous-install`（源码 `dsh-plugin-manager/lib/index.js:1778-1782` —— `installed` 只收**版本有变化**
的依赖，为空时回退按 `spec === name` 匹配，而**路径 spec 匹配不上包名** `@local/dsh-modes-preset`
⇒ `target === undefined`）。`install_bundle` 只用于**首次安装 / 换路径**（spec 用 `link:<路径>`）。

🔴 **2026-10-30 实测修正（本机现状，推翻上一条里"set_bundle 热重载"的旧结论）**：
- **`application` 恒为 `restart-required`**（`restartReason: unmanaged-plugin`）—— 该 bundle 是 profile 的
  **pnpm 依赖（`link:`）**、不在 plugin list 里，所以 `set_bundle` **也不会热重载**。
  ⇒ 改完 `cordis.patch.yml` 必须**重启 DSH** 才对新会话生效；**运行时旧行不受影响**（`include:preset-dev/prod`
  仍 status=schema、老会话与新建会话都能选到，只是 persona 是旧的）。
- 🔴 **`remove_bundle` 会连带删掉 lockfile 里的 `link:` 依赖** ⇒ 之后用**包名** `install_bundle` 会去
  npm registry 找 `@local/dsh-modes-preset` 并 **`ERR_PNPM_FETCH_404`**（2026-10-30 踩过：差点把两个预设弄丢）。
  **重装必须给 installation spec**：`install_bundle target=link:E:\A-data\apps\dsh_modes_preset`。
  结论：**除非要挪目录，否则永远别 `remove_bundle`** —— 改 patch 只需要"改文件 + 重启"。

## 3. 自检四条（装完必跑，全过才算成）

| # | 判据 | 怎么看 |
|:--|:--|:--|
| ① | Loader 行在且 active | `list_plugins` → `include:preset-dev` / `include:preset-prod`：`enabled: true` + `fiberPhase: active` —— ⚠️ **这只证明"声明行在"，不证明"预设健康"**（`activate()` 把异常吞进 `record.broken`，行照样 active）⇒ 真正的判据是 ④ |
| ② | 注册表登记 | `cordis_inspect_query` host/Config/listConfigs `{name:'@deepseek-ai/dsh-agent-preset'}` → 内置 4 + 本包 2 = **6** 条（排障期临时加的诊断预设会让它变多；临时预设也必须登记进 `预设体检.py`，否则判红） |
| ③ | bundle 在册 | `list_bundles` → `@local/dsh-modes-preset`：`installed: true`，rows 含 `preset-dev`/`preset-prod` |
| ④ | **真在会话里生效** | **开新会话分别选两个模式**，看人格是否生效（唯一真判据）；预设"坏"了会在 `retain` 拒启动会话，起不来就是它 |

补充：`%PY% scripts\v2\质检\预设体检.py`（改过 YAML 后必跑）+ `--dump-rows` 看解析出的行集合
（本文件第一次写就靠它发现"差异表写错了"）。

## 4. 改动后的收尾

1. 技能有改动 → `%PY% scripts\v2\质检\技能体检.py` 再 `--sync` 同步 `.dsh\skills\` 镜像。
2. 结构/参数变了 → 先改总纲 §6 与 `AGENTS.md` 索引，再交付（新鲜度约定）。
3. 门禁「预设域」是这条链的判据；**它不是投资域**，别塞进 `run_all` 的 T1~T10。

## 5. 故障处置（完整表 + 证据 → `references\故障处置.md`）

四条速判（**2026-10-30 实测口径**）：

1. **改完 patch = 改文件 + 重启 DSH**（`application` 恒 `restart-required`；`set_bundle` **不热重载**），
   再**开新会话**验证 —— 老会话保留启动时的组合，拿它验证是假阴性。
2. **`list_plugins` 全绿 ≠ 预设健康**（`activate()` 把异常吞进 `record.broken`，行照样 active）
   ⇒ 真判据是「开新会话有没有人格」+ 预设体检的**必填 Config / 真渲染**两组。
3. **新会话选不到模式** → 先核 bundle 在册、Loader 行 active、`listConfigs` 6 条（§3 ①②③）。
4. **两个预设越差越远 / 单边改了 team 段** → `预设体检.py` 会红（差异集 + 值级 + team 段逐字成对）。
   🔴 `remove_bundle` 会删 lockfile 的 `link:` 依赖 ⇒ 除非挪目录别用它；重装必须 `target=link:<路径>`。

## 6. 这个预设层**不做**什么

- 不改模型/推理档、沙箱与审批（会话级）；不装第三方插件（`dev` 有装插件能力但那是给"改这两个预设"用的）；
- 不代替各域技能：预设有**身份与路由**，命令正本永远在各域 `SKILL.md`。
