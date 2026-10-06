# ann_md —— 公告正文 markdown 存档

> 2026-10-05 起由 `scripts\v2\落地\公告日更.py` 生成；配套元数据在 `ducklake_ann`（第 7 个在役 lake）。
> **这份是持久层**：`ann_pdf\` 里的 PDF 按季清理，只有这里的 markdown 长期保留。

## 目录布局

```
ann_md\<YYYY>\<YYYY-MM-DD>\<ann_id>.md     单条公告（front-matter + 正文）
ann_md\<YYYY>\<YYYY-MM-DD>\_index.md       当日索引（**读一天公告从这里进**）
```

- `<ann_id>` = 巨潮 `announcementId`，同时也是 PDF 文件名里的数字 ⇒ 与元数据表、原文一一对应；
- 同日索引 `_index.md` 是一张表：`时间 | 代码 | 名称 | 标题 | markdown 链接`，
  没抽正文的条目也**在索引里**（链接显示 `—`）⇒ 想知道"某天有哪些公告"不用查库；
- **`[扫描件]` 标记 = 该 PDF 无文本层**（2026-10-05 实测：巨潮存在整本扫描件，如某 66 MB / 129 页半年报，
  逐页抽不出一个字符且**不报错**）。这类条目**文件仍在**（front-matter 元数据有效），只是正文位写着
  "需要 OCR 才能补全"——`ann_md_index.status = 'empty'` 可批量捞出待 OCR 的清单。

## 单条公告的 front-matter

```yaml
---
ann_id: '1225591790'
ts_code: '920675.BJ'          # 已带市场后缀（920 → BJ 先于 9 → SH 判断）
sec_name: '秉扬科技'
ann_date: '20260930'          # **源分组日**（公告日期）—— 按日聚合一律用它
ann_time: '08:00:00'          # 上传时刻，**可跨零点**（见 pub_date 说明）
title: '关于本次交易相关主体不存在…的说明'
pdf_url: 'http://static.cninfo.com.cn/finalpage/2026-09-30/1225591790.PDF'
engine: 'pdftext'             # 抽取引擎（当前用 venv 的 pypdf）
fetched_at: '2026-10-05 17:12:28'
---
```

标量一律**单引号包裹**且内部单引号翻倍 —— 公告标题里常出现半角冒号与引号，
裸写会破坏 YAML（而 front-matter 正是机器/AI 的入口，坏了还不报错）。

## 怎么用

- **读一天**：打开 `ann_md\<年>\<YYYY-MM-DD>\_index.md`；
- **读某条**：直接读 `<ann_id>.md`（正文按 PDF 页打了 `<!-- page N -->` 注释，便于定位）；
- **按标的/关键词找**：查库更快 —— `ducklake_ann.ann_master`（`title LIKE '%…%'` / `ts_code=…`），
  正文路径在 `ann_md_index.md_path`；
- **想补某天的正文**：`python scripts\v2\落地\公告日更.py --起 YYYYMMDD --止 YYYYMMDD --md-scope key --md-limit N`
  （范围默认只做"关键范围"：定期报告 + 预告快报 + 诉讼/重组/收购等真事件；
  例行披露如「回购进展/前十名股东/法律意见书」**有意不抽**，规则见 `scripts\v2\公告规则.py::MD_NOISE`）。

## 两个口径坑（写代码前必读）

1. **`ann_date` ≠ `ann_time` 的日历日**：同一 `seDate` 查询会返回上传时刻落在次日 00:0x 的公告
   （实测 2026-09-30 有 245 条）⇒ 入库按**请求日**，时间戳日另存 `pub_date`。**按日聚合用 `ann_date`**。
2. **`ann_master` 保持裸标题**（事实层不掺展示格式）；`ducklake_fin.ann_forecast/express/disclosure`
   是它的投影，**投影会补回「公司名：」前缀**以兼容旧口径（实测 1,186/1,188 成立）。
   两处标题不一致是**故意的**，不是 bug。
