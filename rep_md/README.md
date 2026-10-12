# rep_md\ —— 研报正文 markdown 存档（持久层）

> 2026-10-12 建立。**这是研报域的正文正本**（元数据在 ducklake_rep\，汇总在 rep_sum\；PDF 只是中间物，默认不留）。

## 目录布局

```
rep_md\
  2026\
    2026-10-12\
      _index.md                 # 当日索引（读一天研报的入口）
      AP202610121830353047.md   # 1 篇 = 1 文件，文件名 = 东财 infoCode
      ...
```

## 怎么用

- **读一天**：先看当日 _index.md（表格含类别/机构/代码/名称/评级/标题/链接），再点单篇。
- **检索**：md_tools rep find --keyword 机器人（标题/名称/机构/代码）；正文级检索用 grep。
- **汇总**：rep_sum\<日期>.md（概览/机构榜/行业热度/个股关注/评级变动/EPS 调整/主题热度）。

## 三个坑（踩过，写死）

1. **日期一律过 研报规则.iso_day()**：本目录同时接受 ISO 与紧凑日期，直接切片拼路径会得到
   2026--1-0-09（2026-10-12 首日实测，静默建错目录）。
2. **front-matter 里不许出现 nan**：pandas 可空列读回来是 float('nan')，渲染前必须过
   clean_row()（否则 aim_price: 'nan' 会写进每一篇）。
3. **empty 是合法状态**：PDF 无文本层（扫描件）时文件仍落盘（front-matter 有效），正文位写明需 OCR
   —— 不要把"没有正文"当成"抽取失败"。

## 单篇结构（节选）

```markdown
---
rep_id: 'AP202610121830353047'      # 唯一键（= infoCode，也是 PDF URL 里的那段）
pub_date: '2026-10-12'
category: '个股研报'                  # 个股研报/行业研报/策略报告/宏观研究/券商晨会
title: '...'
org: '群益证券'
ts_code: '600176.SH'
rating: '增持'
rating_dir: '首次'                    # 首次/上调/下调/维持/未知（评级档位推导，不用 ratingChange 数值）
aim_price: '50.00'
eps_this_year: '2.21'
pdf_url: 'https://pdf.dfcfw.com/pdf/H3_AP202610121830353047_1.pdf'
source: 'eastmoney reportapi'
engine: 'pdfium'                     # pdfium / pypdf(回落)
---

# 标题

> 群益证券｜个股研报｜评级：增持（首次）｜目标价：50 元｜EPS：2.21/...｜行业：化工
> 原文 PDF：https://...

## 正文
（PDF 文本层，按页顺序；表格退化为逐行文本，不做版式还原）
```
