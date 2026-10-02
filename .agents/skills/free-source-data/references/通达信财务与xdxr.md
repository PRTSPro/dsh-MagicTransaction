# 通达信财务期文件与 xdxr 复权因子(接入配方与源级陷阱)

> 2026-09-18~20 实测蒸馏;落地实现 `scripts\v2\落地\财务免费源日更.py` 与 `复权因子xdxr.py`。
> 铁律(按值锚定、pytdx bars 失效)见 SKILL.md;连接走 TCP 7709 行情服务器通道。

## 1. 通达信财务期文件(财务主力源)

```python
from mootdx.affair import Affair
files = Affair.files()                       # 1 次 TCP 拿全清单(filename+hash),0.1s
Affair.fetch(downdir=OUT, filename="gpcw20260630.zip")     # 单期 5.75MB/8s
df = Affair.parse(downdir=OUT, filename="gpcw20260630.zip")  # 5568 行 × 585 列(中文科目)
# ⚠️ 代码在 index;columns.py[0]='report_date' → 数据列从 CN[1] 开始对应 c001
# ⚠️ 列名映射不可信:建映射字典必须按值锚定(对 tushare 基线逐列数据匹配),
#    锚点:营收 90703257600(元)、归母净利 44516880384;错位列标 verified=false 禁用
# 源文件含完全相同的冗余行(每期 3~10 行)——分析层去重,原始层保留原样
```

- ⚠️ HTTP down.tdx.com.cn 已 502——只能走 TCP 行情服务器通道。
- ⚠️ mootdx BESTIP 空串 → ValueError 拆包失败:显式 `server=(ip, port)`,勿裸 factory。

**日更模式:** 清单 hash 与上次导入比对,**变了才导**——老期文件被更正重打包也会自动捕获
(实测更正同步率 70.8%,138/195 个更正对已回写)。

**单位/口径坑(对 tushare 基线对账时):**

| 坑 | 症状 | 解 |
|:--|:--|:--|
| columns.py 偏移 | 全表错行 | c001=CN[1],跳过表头元素 |
| 营业利润列错位 | 值=单季净利 | 按值锚定,别信列名 |
| 比率类单位 | 对账差 100 倍 | tushare 比率存百分数,周转/每股存原值 |
| yoy 类口径 | 差 1 期 | 必须去年同期对齐(不能 lag 错位);assets_yoy 等实为**比年初** |

## 2. xdxr 复权因子(免费因子源)

```python
from tdxpy.hq import TdxHq_API              # 注意是 tdxpy 不是 pytdx
api = TdxHq_API(); api.connect(ip, 7709)
evs = api.get_xdxr_info(1, "600519")         # market 1=沪 0=深;茅台 45 条
# 事件字段: year/month/day(除权日,三个 int)、category(1 送股 2 配股 3 送配 才影响因子)、
#           fenhong(每10股分红)、songzhuangu/peigu/peigujia(每10股送转/配股/配股价)
```

因子公式(校准 96.6%@1e-3,444 个历史跳变 vs tushare 因子基线):

```python
ex_ref = round((prev_close - div + pprice * prate) / (1 + send + prate), 2)  # 交易所参考价 round2
factor_t = factor_prev * prev_close / ex_ref                                  # 仅除权日跳变
```

⚠️ **96.6% 的残差 = xdxr 与 tushare 的分红数值源差**(例:xdxr 记 4.0/10 股,tushare 用 3.9)
—— 公式正确但源有出入。**延续模式**从基线末值起累乘(接缝连续由构造保证,不会断裂),
跳变幅度可能有 0.1~0.3% 偏差。**校准门(2026-10-02 实测 `复权因子xdxr.py`):`rate < 0.95` 拒绝自动延续;
`0.95 ≤ rate < 0.99` 带源差标注通过** —— 刻意设计,不是"一律拒绝"。
tushare 链**已退役**(代理 2026-09-29 停用 / 09-30 到期):数据冻结为 `ducklake_fin` 的 `tsh_*` 基线,
不再作降级源使用;免费链(通达信 gpcw + xdxr)为现行主力。

**落地参数坑:** `复权因子落地.py` 的参数是 `--日期` 不是 `--date`(英译会**误触全量逐只拉取**)。

## 3. 本源坑速查

| 坑 | 症状 | 解 |
|:--|:--|:--|
| pytdx/tdxpy bars/quotes | 39 台服务器全空返回 | 协议已失效,勿再用来拉 K 线;财务分发与 xdxr 完好 |
| mootdx BESTIP 空串 | ValueError 拆包失败 | 显式 server=(ip,port),勿裸 factory |
| HTTP 通道 | down.tdx.com.cn 502 | 只走 TCP 7709 |
| 复权因子落地参数 | 误触全量拉取 | 参数是 `--日期` 不是 `--date` |
| 校准门拒绝 | `rate < 0.95` 拒绝自动延续 | 刻意设计:残差是源差;`0.95 ≤ rate < 0.99` 带源差标注通过 |
