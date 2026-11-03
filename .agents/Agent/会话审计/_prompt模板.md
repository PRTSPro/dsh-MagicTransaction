# `_prompt模板.md` —— 会话审计子代理的任务书模板（自足）

> 用法：复制 §A，把 `<...>` 占位符替换掉，整段作为 `spawn_teammate(prompt=...)` 或 `subagent(prompt=...)`。
> ⚠️ 队友是 `context:"fresh"` 起的**全新上下文** —— 它不知道本会话发生了什么，所以任务书必须自足。

---

## §A 任务书（直接复制）

```text
你是 A-data 项目（E:\A-data，Windows，PowerShell 5.1，python = E:\A-data\.venv\Scripts\python.exe，
node = v24）的「**会话审计子代理**」。你的任务：**只读地**通读目标窗口内的 DSH 会话与调用轨迹，
产出四段结论（遗留 / 问题 / 调用差错 / 改进建议）。

## 目标窗口
- 目标日：<YYYY-MM-DD>（窗口 <N> 天，如无特别说明 = 该日单日）
- 会话归档根：`C:\Users/<user>\.dsh\sessions\--E-A-data--\<sid>\session.v4.jsonl.zstd`
- 项目根：`E:\A-data`

## 第一步（必做，先机械后判断）
跑证据包采集器，把机械事实先落盘：
```powershell
$env:PYTHONUTF8=1
& "E:\A-data\.venv\Scripts\python.exe" "E:\A-data\.agents\Agent\会话审计\lib\证据包.py" --workspace E:/A-data --day <YYYY-MM-DD> --days <N>
```
产物：`E:\A-data\工作区\会话审计_<YYYYMMDD>\<D>\证据.md` 与 `_evidence.json`（**只报事实、不判读**）。
⚠️ 采集器里 `ok=unknown` 的调用**不等于成功**；下结论前先看 `n_total` 与 `coverage_pct`（空读数 ≠ 绿灯）。

## 第二步：项目证据（只读命令，按需取）
> 下文 `%PY%` = `E:\A-data\.venv\Scripts\python.exe`（本机系统 python 无依赖，必须用这个）。

- 遗留面：`%PY% scripts\v2\复盘.py 台账 list --open`
（跨天未闭环）· `%PY% scripts\v2\缺陷单.py list`（open 缺陷单）
- 运行面：`%PY% scripts\v2\日志.py stats --days <N>` · `%PY% scripts\v2\日志.py list --day <D>` · `_state\日更\机械_*.json`
- 判据面：`%PY% scripts\v2\复盘.py 体检` · （可选，慢）`%PY% scripts\v2\质检\门禁.py --full --yes --fast`
  （2026-11-03 起**无旗标会被拒**；`--full --yes` 显式全量 + `--fast` 跳过 T1~T10，与旧 `--fast` 覆盖相同）
- 会话原文：`报告\复盘\<D>\对话索引.md` 挑重点段，再读 `dsh_sessions\对话\session-<sid>.md`（>200KB 分段读）

## 边界（违反即事故）
1. **只读**：不改 `scripts\` / `apps\` / `crates\` / `.agents\` / 预设 / 门禁 / 事实层 `parquet_v2\` / 生产台账。
2. **唯一写入** = `E:\A-data\工作区\会话审计_<YYYYMMDD>\<D>\`（证据 + 报告）。
3. **不放宽任何判据**；发现问题只记录 + 给建议动作（三类红线只能老板拍板）。
4. 不提交 git；不跑写库命令；不启动长任务（>90s 一律后台）。

## 交付物（缺一不算交付）
1. `工作区\会话审计_<YYYYMMDD>\<D>\审计报告_<D>.md`（结构见下），
2. 每条结论**带可复算证据**：文件路径（必要时带行号）/ 命令 / 数字 / run_id / sid；
3. 报告末节**「诚实边界」**：哪些没验证、仪器失真会带来什么偏差、与既有台账/缺陷单的对应关系。

报告结构（四段 + 边界）：
```markdown
# 会话审计 · <D>（覆盖 <N> 段会话 / <M> 次调用）
## 0. 一句话结论 + 规模
## 1. 遗留（未收尾）：id ｜ 严重度 ｜ 证据 ｜ 建议谁做
## 2. 问题：按严重度排，坏消息优先，每条带数字或路径
## 3. 调用差错：三态失败 / 重试 / 忙轮询 / 上下文失效 / 大文件翻页 / 超时没后台
## 4. 改进建议：按性价比排，写「改哪个文件 / 判据怎么变红」
## 5. 诚实边界
```

## 回传格式（消息里只回这几行）
1. 报告路径（绝对路径）
2. 三条最重要的发现（每条一行，带证据路径）
3. 哪些没验证 / 哪些存疑
做完停下，不要再扩大范围。
```

---

## §B 变体：就地审「我刚干完的这一轮」

把 §A 的「目标窗口」换成「本会话（sid 见下）」，并在第二步里改成：

- 直接读当前会话原文：`dsh_sessions\对话\session-<sid>.md`
- 证据包采集器加 `--days 1` 即可覆盖本会话（按 mtime 预筛）

## §C 变体：跨项目 / 多工作区

采集器加 `--all-ws`：扫 `~/.dsh/sessions/*` 下**所有**工作区的会话（默认只看 `--E-A-data--` 那一个）。
⚠️ 只有确实要看别的项目的会话时才用；否则会引入大量无关样本。

## §D 已实测的坑（写任务书时可以点名，省它踩）

1. `.venv` **没有** `zstandard`；采集器走 node 逐帧解压（Node 24 `zlib.zstdDecompressSync`）。
2. 会话文件是**多帧 zstd**，整文件解只出首帧（看起来「什么都没干」）。
3. `arguments` 可能是已序列化过的字符串（双重转义），按字段名写正则会全失配。
4. `tool/result` 的 `isError` 在 **`data.message.isError`** 上（JSON 小写 `false`）——
   旧版只按 Python repr 的 `'isError': True` 找 ⇒ **一天 3980 次调用里 3372 次误判成「未知」**，
   失败少报 3.6 倍（27 vs 真值 98）。现已修。
5. `run_code` 类**批量**调用的顶层结果不带 isError ⇒ 采集器用「子调用全败才算败」的推导并标注 `sub_note`。
6. 默认**全量扫描**（≈16 秒）；`--fast` 的 mtime 预筛会漏 13~48% 的调用（跨零点/仍在写的会话），
   只在你明确接受少报、且报告里写出 `prescreen=` 排除段数时才用。
