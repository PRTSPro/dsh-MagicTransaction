# DSH 本体升级与版本适配

> 用途：DSH（DeepSeek Harness）本体升级后的**固定动作、本项目适配状态、已知坑**。
> 判据/正本：`scripts\v2\质检\预设体检.py`（门禁「预设域」）、门禁「必驻层」、技能 `mode-preset`。
> 立档：2026-11-10（0.2.1-rc.3 → 0.2.2-rc.1 升级日）。

## 1. 版本记录

| 日期 | 从 → 到 | 方式 | 证据 | 结果 |
|:--|:--|:--|:--|:--|
| 2026-11-10 22:42–22:44 | **0.2.1-rc.3 → 0.2.2-rc.1** | `dsh-ops` 升级流程（停服务 → `npm install -g @deepseek-ai/dsh@latest` → 启动预检 → 拉起 lan-proxy）；22:52 手动重启一次 | `C:\Users/<user>\.dsh\logs\ops-history.log` 的 `[upgrade]` 段；当前 host `dsh --version` = `0.2.2-rc.1` | 服务就绪（`dshReady=true`，authority `192.168.1.100:8090`） |

- Node 要求：**≥ 24.9**（本机 v24.17.0，满足）。
- 本机安装树：`C:\Users/<user>\AppData\Roaming\npm\node_modules\@deepseek-ai\dsh\`。
- web profile：`C:\Users/<user>\.dsh\profiles\web\`；`dsh.profile.bundles` = **27 项**（`list_bundles` total 41、`installed:true` 17，其中 3 项 `enabled:false`：task-board / crawl4ai-mcp / dsh-ops）。

## 2. 升级后固定动作（缺一步就白升）

```
① 版本/进程核对     dsh --version；ops-history.log 的 [upgrade] 段；宿主进程启动时间晚于升级时间
② 组合可解析        dsh --dump-config --profile web   （rc=0、无 YAML/!!js 解析错）
③ 预设判据           %PY% scripts\v2\质检\预设体检.py   （结构/差异/语义/persona/引用/必填 Config/真渲染）
④ ★ 与上游逐行 diff  本仓 apps\dsh_modes_preset\cordis.patch.yml ↔ 安装树 dsh-web-app\presets\{cordis,ptc}.patch.yml
                     （行 id 集合 + 每行 config 键；判据：dev↔cordis、prod↔ptc 行集应一致）
⑤ 真重载            plugin_manager set_bundle @local/dsh-modes-preset enabled=false → true（两步都要 applied）
⑥ 新开会话/新队友核人格  dev「开发模式」/ prod「生产模式」/ staff「幕僚模式」；工具面与 §6.2 矩阵一致
⑦ 装配留痕           %PY% ...\预设体检.py --mark-reconciled；新会话核完再 --new-session-verified
⑧ 本地插件冒烟      自动化任务页（schedule-plus）/「数据日更」页 / 仪表台 tab / remote mux 重连
⑨ 门禁              %PY% scripts\v2\质检\门禁.py --affect <本次改动路径>
```

> ⚠️ ③ 全绿 **不等于** ④ 不漂移：体检只做「我们三个预设互相比对」，**从不看上游**。
> 2026-11-10 实测：升级后 ③ 仍按旧期望跑红、且 4 处能力面已落后一个版本（见 §3/§4）。
> ⚠️ ⑤ 的 `install_bundle` **不是重载手段**（已装且版本未变时是 no-op，见技能 `mode-preset` §2.0）。

## 3. 0.2.2-rc.1 与本项目相关的变更（只列有用的 / 有坑的）

> 本表只列 **0.2.2 系列相对 0.2.1-rc.3 的 delta**。`0.2.1-rc.1` 时代已发生的变更
> （Agent Team 直投 Inbox、子代理可配独立 Agent Preset、invariant 导出移除、`engines.dsh` 优先）
> **不在本表**（升级前版本 rc.3 已含）；本轮只对其中两件做了"现状核实"，见下两行标注。

| 变更 | 对本项目的影响 | 状态 |
|:--|:--|:--|
| **WebSocket 压缩默认开启**（远端 `/api/remote.mux` 协商 permessage-deflate） | lan-proxy 手工回写 101 未透传 `Sec-WebSocket-Extensions` ⇒ 浏览器按未压缩解析压缩帧 = 无限「重新连接中」 | ✅ 已在 web profile patch 关：`typert-gateway.websocketCompression: none`（局域网带宽足够）；**远端浏览器重连仍待老板复验** |
| **`fs-observation-policy` 默认关闭**（先读后改 / 外部修改检测） | 多 Agent 并发写 + 数据关键仓：机制性防护降级为纪律 | ✅ 已在 web profile patch 显式恢复（`disabled: false`）；实测宿主 `include:fs-observation-policy` = `enabled:true/fiberPhase:active`（**变严，非放宽**） |
| **工具执行拆分为 `tool-executor-native` / `tool-executor-ptc` 按 Agent 作用域挂载**；`agent-tool-presentation` **已废弃** | prod 预设原来挂 `tool-presentation(mode:ptc)` ⇒ **PTC 呈现可能失效** | ✅ prod 已换官方 `tool-executor-ptc` 行（与原生 ptc 预设一致） |
| **`dsh-tool-subagent` Config 改键**：`modelSelectionSettings` 删除；新增 `modelSelection` / `modelDiscovery` / `agentPreset` / `allowedAgentPresets` / `maxDepth`；`backgroundMode` 删除 | 预设 dev/prod 的 delegation 行是 0.2.1 快照 ⇒ 新键缺失、旧键静默失效（schemastery 非 strict，**不炸也不提示**） | ✅ 已补 `modelSelection: true` + `modelDiscovery: true`；删除 `backgroundMode` 与已删行 |
| **子路径导出删除**：`dsh-tool-subagent-control` 不再导出 `./list-agents` | 预设旧行 `delegation/tool-subagent-list-agents` 失效 | ✅ 已删除（连同 `-codex` / `-claude-code` / `tool-ralph` 等 0.2.1 遗留行） |
| **新版本给原生预设补了 `time-context` 行** | 本仓三条预设此前一直**漏挂** ⇒ 会话拿不到"当前日期"（日期敏感任务有风险） | ✅ dev/prod/staff 均已补挂（新队友实测运行时时间戳在） |
| **新增 `tool-plugin-market`**（自定义插件索引的模型侧工具） | dev 应有安装/发现能力；prod 明确禁止 | ✅ dev = 条件启用（`!ctx.get('profileContext')` 时禁）；prod = 禁用；staff 无 |
| **Agent Team 直投目标 Inbox**（0.2.1-rc.1 已含，非本次 delta；旧版已移除 outbox/自动重试/去重） | `@local/dsh-agent-team-mode` 与 `team-collab` 协议**不依赖** outbox；本轮新队友拉起正常 | ✅ 已核实无依赖；"被切断 vs 完成"的静默三闸语义仍属长期未验证（见 §7） |
| **子代理可配独立 Agent Preset**（0.2.1-rc.1 已含，非本次 delta） | 仅限 `subagent` / `subagent_fork`（Config `agentPreset`/`allowedAgentPresets`）；**`spawn_teammate` 原生没有 `mode`** ⇒ 自定义插件仍必要 | ✅ 已核实 `dsh-experimental-tool-agent-team` Config 只有 `{interrupt,freshProvider,forkProvider}`；`@local/dsh-agent-team-mode` 保留 |
| **「自动化任务」改宿主级统一管理**；`dsh-schedule` 行为变化 | 本项目仍由 `@local/dsh-schedule-plus` **整包替代**（host + ui + tools），且它把 `standard/ptc/cordis` 原生预设**克隆冻结在 0.2.1-rc.3** | ⚠️ P1：本地 schedule 插件需要按 0.2.2 重建克隆预设（见 §6）；本轮不动调度载体 |
| **官方组合包清单改由 `@deepseek-ai/dsh-official-bundles` 导出** | 自定义集成若 import 旧 `dsh-app-boot` 清单需改；本项目本地插件**零此类 import** | ✅ 无影响（compat-audit 静态核对） |
| **文件工具**：`apply_patch` 默认关；`~`/`~/` 展开；Markdown 相对链接按会话工作目录解析 | 与现有 write/edit 工作流兼容；`apply_patch` 仍不启用 | ✅ 无需动作 |
| **AGENTS.md 全局/项目双预算**（两条链各自 maxBytes） | 本仓必驻层预算（≤420 行/52KB）是自设纪律，不受影响 | ✅ 无需动作 |
| **插件管理增强**：可更新第三方插件 / 热更新失败回滚 / `engines.dsh` 优先 | 本项目 7 个第三方/本地插件可按需更新；升级后 `dsh-better-sidebar` 已解析到 0.30.1 | ✅ 仅记录 |
| 新增实验能力：liveshare / change-requests（forge）+ worktree / personalized recommendations / developer stats / session search / ralph / subagent_oar 等 | 见 §5 采纳建议（P1/P2） | 📋 待排期 |

## 4. 2026-11-10 本轮实际改动（已落盘）

1. **`apps/dsh_modes_preset/cordis.patch.yml`**：三预设按 0.2.2 原生 cordis/ptc 重同步 ——
   行数 dev/prod/staff = **32 / 32 / 19**；补 `time-context`、`tool-plugin-market`，prod 换 `tool-executor-ptc`；
   删 0.2.1 遗留行（`list-agents` / `-codex` / `-claude-code` / `tool-ralph`）与 `backgroundMode`；
   补 `modelSelection` / `modelDiscovery`。文件头矩阵与升级教训同步更新。
2. **`scripts/v2/质检/预设体检.py`**：期望表同步（`_DELEGATION_CHILDREN` / `PRESENCE_*` / `ENABLE_DIFF` /
   `PROD_STAFF_ONLY` / `STAFF_*` / `SHARED_EXPECTED_LEN` / `CONSTANT_KEYS` / prod 语义检查 / 负例），
   `--self-test` 19 例 + 真渲染 2 例 + 装配 9 例全过。
3. **web profile `cordis.patch.yml`**：恢复 `fs-observation-policy`（变严）；已有 `websocketCompression: none`。
4. **文档/技能同步**：`.agents/docs/投资系统总纲.md` §6、技能 `mode-preset`（含 references 血缘）、
   `log-cli` 回看模块、`apps/README.md`、`AGENTS.md` 索引、`.agents/prompts/` 两份任务书、`.agents/docs/日更编排.md`。
5. **顺手修正**：`apps/dsh_data_daily/tasks.json` 实际 **14 条**（文档原写 12，补 `crypto-online-c8` 周日 03:00；2026-11-11 再补 `crypto-meta-fresh` 周日 04:10，DEF-20261110-90）；
   `每日运维_1000.md` 里读 `cron` 字段的旧 bug 改为 `schedule`。

## 5. 新功能采纳建议（与 A-data 的结合）

- **P0（已做）**：预设/判据重同步；fs 观察策略恢复；ws 压缩关闭；文档口径同步。
- **P1（建议下一轮 dev 做）**：
  1. **给 `预设体检.py` 加「上游漂移」判据**（`judge_upstream_drift`）：读安装树
     `dsh-web-app\presets\{cordis,ptc}.patch.yml` 的行 id 集合，要求本仓 dev↔cordis、prod↔ptc **行集一致**；
     升级后新行缺失/旧行残留即判红。**要配负例**（伪造上游期望 → 必须红）。
     （本轮只做了人工 diff，脚本在 `工作区\DSH升级0.2.2_20261110\_raw_lead\diff_presets.py`，未固化。）
  2. **重建 `@local/dsh-schedule-plus`**：其 `cordis.patch.yml` 克隆的 `standard/ptc/cordis` 预设是 0.2.1-rc.3 快照
     （缺 `modelSelection/modelDiscovery`、仍挂废弃 `tool-presentation`）⇒ 用 0.2.2 原生预设重新生成；
     重建前**不要**用本机 profile 里的 standard/ptc/cordis 当模板（它们就是克隆产物）。
     同时评估：0.2.2 内置「自动化任务」已支持"复用或新建会话"，本地插件是否仍有整包替代的必要。
  3. **Agent Team 语义复测**：按 `team-collab` §2.5 静默三闸跑一轮真团（拉起→回执→收尾），确认 0.2.2
     直投 Inbox 后「被切断 vs 完成」仍可区分；`@local/dsh-agent-team-mode` 的 `compatibility.json` 兼容登记
     仍止于 0.2.1-rc.3（功能实测可用），需补登 0.2.2。
  4. **数据载体一致性**：`日更自动化体检.py:1817` 仍断言 `execution=="new_session"`，而磁盘 `schedule.json`
     的 `tasks` = 0 行；需要先查内存真源再判（feature-map 已举证；本轮未动）。
- **P2（工具/体验，按需）**：会话搜索（已启用，可写进 `daily-review` 的"查历史做法"套路）、
  「会话复制为 Markdown」（复盘/交接）、开发者工具-统计（成本治理）、worktree/forge（并行改系统的隔离）、
  `apply_patch`（多文件批量改，需另行评估行尾/编码行为）、liveshare（会话分享，涉及安全边界，暂不启用）。
- **不做**：`subagent_oar`（本机无 Codex/Claude CLI）、语音输入/思考翻译（与岗位无关）、
  `--from-default-profile`（会替换整个自定义 profile，运维禁忌）。

## 6. 已知坑（升级场景）

1. **旧 config 键/旧子路径会静默失效**：`backgroundMode`、`modelSelectionSettings`、`./list-agents` 在 0.2.2
   都不再存在，但**加载不报错**（schemastery 非 strict 合并未知键；包导出缺失只在用到时才炸）。
   ⇒ 升级后必须"行集 + Config 键"两轴 diff，不能只看 `list_plugins` 全绿。
2. **别照本机 profile 的 standard/ptc/cordis 抄预设**：它们被 `@local/dsh-schedule-plus` 克隆冻结在 0.2.1-rc.3。
   模板只认安装树 `...\dsh-web-app\presets\*.patch.yml`。
3. **`dsh --dump-config` 可安全验证 YAML/`!!js`/组合解析**（不启动服务）；改完 profile patch 用它先自查。
4. **远端重连问题**（浏览器无限「重新连接中」）优先查 `websocketCompression`，不是 ws 服务坏了。
5. **`fs-observation-policy` 恢复后**：写文件前必须读过该文件；外部并发改动会返回 `FS_STALE_VERSION`——
   按工具提示重读再 rebase，别硬写。
6. **`--from-default-profile <name>` 会替换自定义 profile 及其插件/设置**（0.2.2 语义）——除灾难恢复外别用。
7. **`install_bundle` 不是重载**、**`remove_bundle` 会删 lockfile 里的 `link:` 依赖**（旧坑，升级时同样适用，
   详见技能 `mode-preset` §2.0）。
8. **升级/重启走 `dsh-ops` 流程**（`ops-history.log` 留痕）；升级期间 watchdog 会跳过重启，属预期。

## 7. 未验证项（本轮没证到的，别当已验证用）

1. **老板侧新开会话**分别选 dev/prod/staff 的人格原文核验（本轮只用新队友探针验证了 dev/prod 人格与工具面；
   staff 未拉起探针——协议禁止把 staff 当队友，需老板新开一次 staff 会话核字面）。
2. **远端（手机/局域网）浏览器重连**：`websocketCompression: none` 是否彻底解决，需真浏览器复验。
3. **GUI 五页冒烟**：自动化任务页、数据日更页、仪表台 tab、远程 mux、插件管理页（compat-audit 只做了静态核对）。
4. **`x-opencode-session` 请求头是否真发出**（需抓包/端点日志）。
5. **`schedule-local-plugin\host\lib\client.js`（8086 行 / 349KB client 半）** 在 0.2.2 浏览器里能否正常挂起。
6. **Agent Team 静默三闸**（0.2.2 直投 Inbox 后）与 `team-collab` 的"被切断/完成"区分语义。
7. **`预设体检.py --new-session-verified`**：本轮以"新队友人格探针 + 真渲染"为证据做了 `--mark-reconciled`；
   用户会话级验证留待第 1 条。

## 8. 证据与引用

- 版本发布说明：<https://github.com/deepseek-ai/deepseek-harness/releases/tag/dsh-v0.2.2-rc.1>
  （以及 `dsh-v0.2.1-rc.4` / `dsh-v0.2.1-rc.5` / `0.2.2-alpha.*`；访问日期 2026-11-10）
- 升级日志：`C:\Users/<user>\.dsh\logs\ops-history.log`
- 本轮过程与证据：`工作区\DSH升级0.2.2_20261110\`（`01_升级差异清单.md` / `02_兼容性体检.md` / `03_结合方案.md` / `_raw_*`）
- 逐行 diff 脚本（过程文件，可重建）：`工作区\DSH升级0.2.2_20261110\_raw_lead\diff_presets.py`
- 预设判据：`scripts\v2\质检\预设体检.py`；技能：`.agents\skills\mode-preset\SKILL.md`
