# 指标库（K 线看板）

这里存放**指标定义**：一个指标族一个文件夹，族内放**变体/迭代体**。看板只从这里取指标，
不在 `ui/client.js` 里硬编码任何指标。

## 目录契约

```
indicators/
  crypto/                      ← 市场（当前只有 crypto；A 股/期货接入时各建一个）
    README.md                  ← 本市场指标清单（人工维护，build 会校验 id 与文件夹）
    cmo/
      README.md                ← 这一族指标的 help 文档（必填）
      cmo.json                 ← 变体清单（一个 json = 一个可选指标）
      cmo.calc.mjs             ← engine=cb 时的纯函数实现
    er/
      README.md
      er.json + er.calc.mjs
      er_signed.json + er_signed.calc.mjs
```

- **文件夹名 = 族（family）**，族内每个 `*.json` = 一个可添加的指标（变体）。
- `README.md` 是给下一次改指标的人看的 help：口径公式、参数含义、阈值经验值、坑。
  **新增变体必须同时更新它**（构建脚本会检查 README 是否提到该变体 id）。
- 计算实现必须**纯函数、零依赖、不读文件、不访问网络**（会同时被 Node 自检与浏览器执行）。

## json 字段

| 字段 | 必填 | 说明 |
|:--|:--|:--|
| `id` | ✓ | 全局唯一（小写+下划线），同时是数据文件名与 UI 标识 |
| `family` | ✓ | 必须等于所在文件夹名 |
| `familyLabel` | ✓ | 指标栏分组标题（中文） |
| `label` | ✓ | 变体显示名 |
| `market` | ✓ | 必须等于上一级目录名 |
| `kind` | ✓ | `pane`（独立副图）/ `overlay`（叠加在主图） |
| `engine` | ✓ | `cb`（本库 `calc` 实现）/ `kc`（KLineChart 内置指标） |
| `calc` | engine=cb | 同目录 `.calc.mjs` 文件名 |
| `kcName` | engine=kc | KLineChart 内置指标名（如 `MACD`） |
| `kcParams` | engine=kc | 把 `params` 的 key 按顺序映射成 KLineChart `calcParams` 数组 |
| `description` | ✓ | 一句话口径（指标栏/设置面板展示） |
| `params` | ✓ | 参数 schema 数组，见下 |
| `figures` | engine=cb | 输出线定义：`{key,title,type:'line'|'bar',color,dashed,baseValue}` |
| `lines` | | 默认边界线：`{value,label,color,dashed}`（加进副图后可删改） |
| `precision` | | 数值精度（默认 2；0~1 指标建议 4） |
| `order` | | 指标栏排序（小到大） |

参数 schema：`{key,label,type:'int'|'float',default,min,max,step,unit?}`。**所有指标都必须可调参**。

## 新增指标（4 步）

1. 在 `indicators/crypto/<family>/` 新建 `<id>.json`（可复制同族现成 json 改）。
2. `engine=cb` 时写 `<id>.calc.mjs`：`export default function calc(bars, params) { return { <figureKey>: number[] } }`。
   `bars` 是 KLineChart 的 dataList（`timestamp/open/high/low/close/volume`），返回数组与 bars **等长**，
   前导无效值用 `null`。
3. 更新本族 `README.md`（写清公式、参数、默认值、阈值经验、已知坑）。
4. 重建客户端 chunk 并自检：
   ```
   node apps\dsh_chart_board\tools\build-indicator-chunk.mjs
   node apps\dsh_chart_board\tools\selftest-indicators-lib.mjs
   node apps\dsh_chart_board\tools\verify-chunk.mjs
   ```
   然后刷新浏览器页面（看板会显示「指标库已更新」横幅，直到 chunk 重建完成）。

## 搬到币安网页端自定义指标

币安 K 线图也可以挂自建指标，但用的是**币安自有语法**，不是 Pine Script、也不是本库的 JS `calc`：

- 函数清单 / 签名 / 参数 / 示例 → `.agents\docs\币安自定义指标语法.md`（官方帮助页动态渲染抓不到，
  这份整理件是唯一可检索版本；原文 16 处笔误列在该文档 §14）。
- 三处最容易翻车的对应关系：取历史 = `prev(source, length)`（**没有 `ref()`**）；求幂 = `**`；条件 = `cond ? a : b`。
- 口径坑（换算前先读该文档 §15）：`stdev` 按原文示例是**总体**标准差（分母 `n`，与 pandas `.std()` 的 ddof=1 差
  `sqrt(n/(n-1))`，n=8 时 6.90%）；指标值**没有上下界**，别拿 1 当阈值；窗口不足时前导是 `na`，用 `nz()` / `fixnan()` 补。
- ⚠️ 该文档的函数均**未在币安图表逐条实跑**，第一次落地按它的 §16 验一遍（函数存在性 / `range` 是否含右端 / `stdev` 口径）。

## 为什么需要构建（不是运行时读文件）

浏览器拿不到仓库文件系统。看板把指标库编译成一个客户端 chunk（`ui/client.indicators.js`），
与 `client.vendor-klinecharts.js` 同一套 `__ModuleLoader__` 外壳。chunk 头部写入
`sourceHash`（所有库文件内容+路径的 sha256）；Host 端 `/chart-board/api/indicators`
实时算同一个 hash 返回给页面，两者不一致 ⇒ 顶部红条提示「指标库已更新，请重建 chunk」。
这样**加指标忘了重建**不会静默腐烂。
