# apps — 应用层

与 `scripts\`（数据管道/运维）不同，本目录放**交互式应用与训练工具**。

| 应用 | 说明 |
|:--|:--|
| `sim_train\` | 交易模拟训练（CLI + Python 库）：逐根/逐日回放、下单、结算、同行情重练、指标形态训练、尝试对比报表、**本地 Web 控制台（serve）+ 操作台账**；交易约束（停牌/涨跌停封板不可成交，可 `--ignore-*` 关闭） |

## 约定

1. **只读生产库**：应用一律 `duckdb.connect(..., read_only=True)` 读 `minute_v2.duckdb` / `indicators.duckdb`，不写、不锁
2. **用户数据与本目录分离**：应用运行产生的会话/训练记录放各自 `data\` 子目录（已 gitignore），不入库
3. **技术栈例外说明**（2026-09-21 用户决策）：AGENTS 约定"Python 只做拉取/测试/临时"，
   交互式训练应用属新类别，采用 Python（CLI + 库）；**重计算仍走 DuckDB SQL**，
   不固化批量计算逻辑
4. 运行环境：`F:\A-data\.venv\Scripts\python.exe`（含 duckdb）
