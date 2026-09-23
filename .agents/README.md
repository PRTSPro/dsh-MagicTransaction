# .agent — 本工作区的 AI 技能库

存放可复用的 SKILL 文件（结构化 Markdown + 内嵌实测代码），供 AI 编程助手在工作区
内自动识别并激活。每条配方均来自 2026-09 实战蒸馏，附带验证门与陷阱清单。

## 技能清单

| 技能 | 入口 | 用途 |
|:--|:--|:--|
| free-source-data | [skills/free-source-data/SKILL.md](skills/free-source-data/SKILL.md) | A 股免费数据源工程：通达信/腾讯/巨潮接入配方、按值锚定、验证门、幂等日更、单位陷阱表 |

## 约定

- 技能文件格式：YAML frontmatter（name/description 触发条件）+ 结构化正文 + 内嵌 Python
- 新增技能放 `skills/<名称>/SKILL.md`；内容必须经过实测，结论标注验证日期
- 相关沉淀入口：`AGENTS.md`（协作指令）、`docs\开发计划_文本解析与财务系统.md`（任务总账）、
  `docs\决策留档_20260917-18.md`（架构决策与教训）、
  `工作区\开发收敛盘点_20260921\`（2026-09-21 收敛盘点/执行/备份记录）
