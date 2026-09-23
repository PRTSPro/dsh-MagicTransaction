---
name: free-source-data
description: A 股数据免费源工程实战手册 — 通达信财务期文件/腾讯分钟K线/巨潮公告流/xdxr 复权因子的接入配方、校准方法论与全部实测陷阱。当任务涉及免费数据源接入、数据增量管线、复权因子、公告解析、字典锚定、验证门设计，或在本项目（F:\A-data）维护日更链路时使用。
---

# A 股免费数据源工程（实战蒸馏版）

> 蒸馏自 2026-09-17~20 的 F:\A-data 财务与分钟数据工程（tushare 代理切换免费源的完整迁移）。
> 所有结论均为**实拉验证**而非文档转述；每条配方都经过对账校准。配合项目资产索引（§6）使用。

## 0. 铁律（先读，违反必翻车）

1. **所有 https 请求必须 `Session().trust_env = False`**——本机系统代理（注册表级）会劫持
   TLS 连接，清环境变量不够，requests 还会读注册表代理。
2. **列名映射不可信，必须按值锚定**——通达信 columns.py 与实际文件列数不齐（585 vs 581）、
   有重复名、个别列错位（"营业利润"列实测装的是单季值）。
3. **pytdx/tdxpy 的 bars/quotes 协议已失效**（2026-09-20 实测 39 台服务器全空返回，
   security_count 正常）——不要再用它们拉 K 线/行情；但**财务文件分发与 xdxr 协议完好**。
4. 优先级：**冻结基线管历史，免费源管未来增量**——两者拼起来才是完整数据面。

## 1. 数据源地图（2026-09-20 实测状态）

| 源 | 通道 | 能力 | 关键限制 | 状态 |
|:--|:--|:--|:--|:--|
| 通达信 gpcw 期文件 | TCP 7709 `Affair` | 三大报表+指标 585 列，120 期全历史(1990~，实测可用期数)，全市场单期 5.75MB/8s | 按报告期打包；无公告日/无版本链；退市股不含 | ✅ 主力 |
| 通达信 xdxr | TCP `get_xdxr_info` | 除权除息事件全历史（复权因子源头） | float32 精度；分红数值与 tushare 有 3.4% 源差 | ✅ 可用 |
| 通达信 bars/quotes | TCP | K线/行情 | 协议失效（见铁律 3） | ❌ 攻坚中 |
| 通达信快照 finance | TCP `client.finance` | 37 字段最新一期 | 数值疑似 ×10 系数；仅最新期 | ⚠️ 仅作披露探测 |
| 腾讯 mkline | HTTP 网关 | 1/5/15/30/60min K线 | 深度 800 根硬顶（m1≈3.3 交易日）；无 amount；北交所不覆盖 | ✅ 分钟增量主力 |
| 巨潮 fulltextSearch | HTTP | 全市场公告事件+PDF 原文 | 标题级（数值需 PDF 解析）；混港股 5 位码 | ✅ 公告流主力 |
| 新浪财报三表 | HTTP | 39/61/37 科目×100 期 | 科目窄、逐股请求慢 | 备用 |
| 东财 datacenter | HTTP | 分红送转/审计意见等 | **会封 IP**（>5/s、200/分），必须串行限速 1s+ | 备用 |
| tushare 代理 | HTTP | 九表+因子+stk_mins | **月租 2026-09 底到期** | 🧊 冻结基线+末班车 |

## 2. 腾讯分钟 K 线（分钟增量主力）

```python
import requests
s = requests.Session()
s.trust_env = False                    # ⚠️ 铁律：绕开 Windows 系统代理
s.headers.update({"User-Agent": "Mozilla/5.0"})
GW = "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/kline/mkline"
r = s.get(GW, params={"param": "sh600519,m1,,800"}, timeout=20)   # 上限 800 根
bars = r.json()["data"]["sh600519"]["m1"]
# 条目: ["202609181500", open, close, high, low, vol(手), {}, 涨跌幅]
# ⚠️ 网关偶发空返回(负载均衡节点差异)——空结果必须重试并换新连接
# ⚠️ 重定向到 web3.ifzq.gtimg.cn 会 DNS 失败,禁止跟随;必须走 proxy.finance.qq.com
# 时间戳与 tushare stk_mins 同制(首根 09:30);深度 800 根≈3.3 交易日,不支持翻页
# ⚠️ 源语义差异(2026-09-22 实测):低流动性股会省略部分"零成交占位分钟"(tushare 补 241 根纯占位,
#    腾讯只给有波动的分钟 → 222~240 根属正常,非缺口);北交所全部不覆盖(343 只,已知缺口)
# vol 单位=手 ×100=股(tushare stk_mins 为股——已对账 241/241 close 100% 确认)
```

落地参考实现：`F:\A-data\scripts\v2\落地\分钟腾讯日更.py`（缺失日自动回补+幂等合并+验证模式）。

## 3. 通达信财务期文件（财务主力源）

```python
from mootdx.affair import Affair
files = Affair.files()                       # 1 次 TCP 拿全清单(filename+hash),0.1s
Affair.fetch(downdir=OUT, filename="gpcw20260630.zip")     # 单期 5.75MB/8s
df = Affair.parse(downdir=OUT, filename="gpcw20260630.zip")  # 5568 行 × 585 列(中文科目)
# ⚠️ 代码在 index；columns.py[0]='report_date' → 数据列从 CN[1] 开始对应 c001
# ⚠️ HTTP down.tdx.com.cn 已 502——只能走 TCP 行情服务器通道
# ⚠️ 列名映射不可信:建映射字典必须按值锚定(对 tushare 基线逐列数据匹配),
#    锚点:营收 90703257600(元)、归母净利 44516880384;错位列标 verified=false 禁用
# 源文件含完全相同的冗余行(每期 3~10 行)——分析层去重,原始层保留原样
```

日更模式：清单 hash 与上次导入比对，**变了才导**——老期文件被更正重打包也会自动捕获
（实测更正同步率 70.8%，138/195 个更正对已回写）。参考：`scripts\v2\落地\财务免费源日更.py`。

## 4. xdxr 复权因子（免费因子源）

```python
from tdxpy.hq import TdxHq_API              # 注意是 tdxpy 不是 pytdx
api = TdxHq_API(); api.connect(ip, 7709)
evs = api.get_xdxr_info(1, "600519")         # market 1=沪 0=深;茅台 45 条
# 事件字段: year/month/day(除权日,三个 int)、category(1 送股 2 配股 3 送配 才影响因子)、
#           fenhong(每10股分红)、songzhuangu/peigu/peigujia(每10股送转/配股/配股价)
```

因子公式（校准 96.6%@1e-3，444 个历史跳变 vs tushare 因子基线）：

```python
ex_ref = round((prev_close - div + pprice * prate) / (1 + send + prate), 2)  # 交易所参考价 round2
factor_t = factor_prev * prev_close / ex_ref                                  # 仅除权日跳变
```

⚠️ 96.6% 的残差 = xdxr 与 tushare 的**分红数值源差**（例：xdxr 记 4.0/10 股，tushare 用
3.9）——公式正确但源有出入。延续模式从基线末值起累乘（接缝连续由构造保证，不会断裂），
跳变幅度可能有 0.1~0.3% 偏差。**校准门 <99% 拒绝自动延续**是刻意设计，降级使用需标注。

## 5. 巨潮公告流（五表重建/事件监控）

```python
import requests
s = requests.Session(); s.trust_env = False
s.headers.update({"User-Agent": "Mozilla/5.0", "Referer": "http://www.cninfo.com.cn/"})
r = s.get("http://www.cninfo.com.cn/new/fulltextSearch/full",
          params={"searchkey": "业绩预告", "sdate": "2026-09-01", "edate": "2026-09-20",
                  "isfulltext": "false", "sortName": "pubdate", "sortType": "desc",
                  "pageNum": "1", "pageSize": "30"})
# announcements: secCode(⚠️ 混港股 5 位码须过滤 len==6), announcementTitle(带<em>需清洗),
# announcementTime(Unix 毫秒), adjunctUrl → PDF 原文 = http://static.cninfo.com.cn/ + adjunctUrl
```

- 北交所 920xxx 后缀判断必须**先于** 9 开头（沪 B 冲突）。
- 按关键词建事件表（业绩预告/快报/定期报告），验证门做法：历史窗口解析结果 vs tushare
  基线公告日对账（预告 94% 命中为达标线）。
- 数值解析教训（pypdf）：区间破折号"—"会被金额正则当负号 → 用 lookbehind
  `(?<![元万亿%])` 排除；**tushare net_profit_min/max 单位是万元**；扭亏为盈的上年同期
  "亏损"字样会污染本期符号——逐块解析（本期归母/扣非/上年同期）尚未达标（75.5%@2%）。

## 6. 工程方法论（跨项目可复用的六条模式）

1. **冻结基线作 oracle**：付费源到期前拉一份全量冻结（含版本链+公告日），此后它有三个
   身份——历史真相、免费源的**校准对账基准**、point-in-time 研究的版本来源。
2. **按值锚定**：任何"字段名→字段"的映射都要用数据值交叉验证（样本粗匹配→全量精验证
   ≥95%→先验决胜→一列一字段）；源端同日双版本（uf=0/1）必须全保留，"留最新"是查询层职责。
3. **验证门三件套**：历史窗口对账（vs 基线，数值命中率阈值化）+ 抽样人工复核 + 失败率
   上限（<5%，失败行保留原文不静默丢弃）。不达标就不转正。
4. **幂等日更**：远端清单 hash 比对（通达信）/日切片文件存在性（分钟）/状态窗口零失败才
   前移（公告流）——任何一步可重跑，重跑无副作用。
5. **滚动存储**：过程性大文件（公告 PDF）按季保留、索引（元数据）永久；扩容后可按索引
   url 重拉升级为长期存储。
6. **降级树写进自动化**：主路径失败自动落备用路径并标注来源（tushare 因子 → xdxr 延续），
   巡检脚本每日探活各通道，让"哪天挂了"变成被监控的事件而不是惊吓。

## 7. 本项目（F:\A-data）资产索引

| 资产 | 位置 |
|:--|:--|
| 财务主力库 | `financial.duckdb`（tsh_* 基线 / src_gpcw 列位层 / dic_gpcw_item 字典 / v_gpcw_core 155 列 / ind_calc 39 指标 / ann_* 公告事件 / ann_pdf_files PDF 索引 / fin_import_log） |
| 事实层 | `parquet_v2\1min\`（历史月 `data.parquet` + 当月日切片）+ `adj_factor\<年>.parquet` |
| 业务层/指标 | `minute_v2.duckdb`（build-biz 产出；派生表 5/15/30min+日K、视图 60min/周K）+ `indicators.duckdb`（build-ind 产出） |
| 日更脚本 | `scripts\v2\落地\{分钟腾讯日更, 复权因子xdxr, 财务免费源日更, 财务指标工厂, 财务公告流, 公告PDF归档, 分钟备用通道}.py` |
| 巡检/质检 | `scripts\v2\质检\{通道巡检, 财务质检}.py` |
| v1 冻结层(已退役) | `parquet\1min\` + `minute.duckdb`（止 2026-09-16）已于 2026-09-22 删除；全量备份 `E:\A-data_backup\v1_退役_20260922\` |
| 自动化 | 每交易日 16:35 八步链路（分钟→巡检→因子→build-biz→派生→ind→财务域→质检）；⚠ 2026-09-21 核验本机计划任务未实装，当前人工执行 |
| 任务档案 | `工作区\{财务数据拉取_20260918, 免费源财务数据调研_20260919, 分钟免费源探测_20260920}\` |

## 8. 已知坑速查

| 坑 | 症状 | 解 |
|:--|:--|:--|
| 系统代理劫持 https | ConnectionAborted 10053 | `trust_env=False`（清环境变量不够） |
| 腾讯网关空返回 | m1 键缺失(status 200) | 空结果重试+换连接 |
| columns.py 偏移 | 全表错行 | c001=CN[1]，跳过表头元素 |
| 营业利润列错位 | 值=单季净利 | 按值锚定，别信列名 |
| 复权因子落地参数 | 误触全量拉取 | 参数是 `--日期` 不是 `--date` |
| 比率类单位 | 对账差 100 倍 | tushare 比率存百分数，周转/每股存原值 |
| yoy 类口径 | 差 1 期 | 必须去年同期对齐（不能 lag 错位）；assets_yoy 等实为**比年初** |
| 巨潮港股混入 | ts_code 5 位 | len==6 过滤；920 段先于 9 判断 |
| mootdx BESTIP 空串 | ValueError 拆包失败 | 显式 server=(ip,port)，勿裸 factory |
