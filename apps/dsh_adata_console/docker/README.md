# A-data 仪表台 · 独立前端服务容器（P0）

把 `apps/dsh_adata_console` 跑成独立 HTTP 服务（默认 `http://127.0.0.1:8787`），
DSH 侧另有「仪表台·独立」tab 用 iframe 打开同一个端口（原生「仪表台」tab 保留作回退）。

## 快速开始

```powershell
cd apps\dsh_adata_console\docker
docker compose -f compose.yml up -d --build
# 浏览器打开 http://127.0.0.1:8787
docker compose -f compose.yml ps          # 等 healthy
```

宿主端口被占时用 `ADATA_CONSOLE_HOST_PORT=8788 docker compose -f compose.yml up -d`。

## 设计取舍：代码烘镜像 + 数据只读挂载

| 项 | 做法 | 理由 |
|:--|:--|:--|
| 代码（engine.js / client.js / standalone.mjs / vendor React） | **烘进镜像** | 版本化资产；镜像是发布单元，搬服务器不靠宿主 Node/npm |
| 数据（`报告` / `工作区` / `apps\strategy`） | **只读挂载**（`RW=false`） | 15.9 GB / 6.8 万文件且每天变；复制进镜像会立刻过期，也不该随镜像发版 |
| 索引缓存 | 命名卷 `/data/state` | 容器重启先载缓存；缓存 schema/根变了自动重建 |
| 服务器搬迁 | 把同一批目录挂到 `/data/repo` 下即可 | 容器本身不用改；服务器上没有 `E:\A-data` 也能起 |

运行时**不依赖 npm**：React 19 已由 `ui/vendor/react-dom-bundle.min.js` 自带（esbuild 打包，MIT，许可证见 `ui/vendor/LICENSE-*.txt`）。

## 环境变量

| 变量 | 默认（镜像内） | 说明 |
|:--|:--|:--|
| `ADATA_CONSOLE_HOST` | `0.0.0.0` | 监听地址（宿主 Node 缺省 `127.0.0.1`） |
| `ADATA_CONSOLE_PORT` | `8787` | 容器内端口 |
| `ADATA_CONSOLE_TOKEN` | 空 | 设了就要令牌：`x-adata-console-token` 头 / `adata_console_token` cookie / 首次 `?token=`；`/healthz` 永久免鉴权 |
| `ADATA_CONSOLE_STATE_DIR` | `/data/state` | 索引/令牌/状态落盘目录 |
| `ADATA_CONSOLE_REPORT_ROOT` | `/data/repo/报告/回测` | 回测产物根（只读） |
| `ADATA_CONSOLE_CANVAS_ROOT` | `/data/repo/报告/仪表台/自定义` | 画布目录（只读） |
| `ADATA_CONSOLE_REPO_ROOT` | `/data/repo` | 仓根（策略文件定位用） |
| `ADATA_CONSOLE_MONITOR_ROOT` | `/data/state/console_monitor` | 监测实例根（可写；容器里无 python，见下） |
| `ADATA_CONSOLE_PYTHON` / `_MDTOOLS` / `_GATE_SCRIPT` | 空 | 宿主 Node 跑时指向 Windows 路径 |

## 容器能力边界（如实）

- **可用**：策略清单 / 版本链 / 单 run 详情（权益曲线、回撤）/ 两 run 对比 / 画布 / raw 文件 /
  `/api/status` / `POST /api/reindex`。
- **不可用（明确报错，不假绿）**：数据健康（需要 `md_tools.exe`）、门禁域清单（需要 python）、
  实盘台账（需要 python）、监测 start/stop/once（需要 python）。
  实测返回：`spawn E:\A-data\...\python.exe ENOENT`；`monitor/*` 直接 `error=python_missing`。
  P0 的监测控制用**宿主 Node** 跑同一份 `standalone.mjs` 验证（见上一级 README）。
- 数据挂载为只读：容器内 `touch` 实测 `Read-only file system`。

## 实测读数（2026-12-03）

- 首次起容器：索引 **19.7s / 520 策略 / 4,870 run**（空命名卷，全量扫描 68,070 文件）。
- `docker inspect`：`health=healthy`，三个 bind mount 全 `RW=false`。
- 重启容器：6s 内从命名卷载入索引（`hasIndex=true`），`status` 520/4870。
- 只读对拍：`报告\回测` 15,865,254,482 B / 68,070 文件，操作前后 sha256 清单**零差异**。
