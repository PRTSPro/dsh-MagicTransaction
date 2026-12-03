# A-data 仪表台 · 独立前端服务容器（P0）

把 `apps/dsh_adata_console` 跑成独立 HTTP 服务（默认 `http://127.0.0.1:8787`），
DSH 侧另有「仪表台·独立」tab 用 iframe 打开同一个端口（原生「仪表台」tab 保留作回退）。

## 快速开始

```powershell
cd apps\dsh_adata_console\docker
docker compose -f compose.yml up -d --build
# 本机打开 http://127.0.0.1:8787 ；tailnet 设备打开 http://192.0.2.11:8787
docker compose -f compose.yml ps          # 等 healthy
```

宿主端口被占时用 `ADATA_CONSOLE_HOST_PORT=8788 docker compose -f compose.yml up -d`。

## Tailscale 访问（2026-12-03）

### 绑了哪些地址

`ports` 是**双发布**（不是替换）：

```yaml
ports:
  - "127.0.0.1:${ADATA_CONSOLE_HOST_PORT:-8787}:8787"                              # 本机 / DSH iframe
  - "${ADATA_CONSOLE_TAILSCALE_IP:-192.0.2.11}:${ADATA_CONSOLE_HOST_PORT:-8787}:8787"  # tailnet
```

- **为什么不能只绑 Tailscale**：DSH 里的「仪表台·独立」tab 是**浏览器从本机 `127.0.0.1` 发起**的 iframe；
  只绑 `192.0.2.11` 会让浏览器连 `127.0.0.1:8787` 被拒 ⇒ DSH 那个 tab 直接挂。
- **为什么局域网没暴露**：端口显式绑到两个**具体 IP**，没有 `0.0.0.0`。
  实测监听只有 `127.0.0.1:8787` 与 `192.0.2.11:8787`；`http://192.168.1.100:8787/` **连接被拒**。

### 查/换 IP

```powershell
tailscale ip -4          # 例：192.0.2.11
```

IP 变了（换机、重装、tailnet 重新分配）就改 `compose.yml` 的默认值，或用 env 覆盖后重建：

```powershell
$env:ADATA_CONSOLE_TAILSCALE_IP='100.x.y.z'
docker compose -f compose.yml up -d
docker port adata-console     # 必须能看到 100.x.y.z:8787 与 127.0.0.1:8787 两条
```

`docker compose config` 会显式打印两行 `host_ip`，改完先校验再 `up`。

### 安全边界（必须知道）

- 绑到 Tailscale 后，**tailnet 内任何设备**（workstation / prst / ubuntu-vm / 手机 …）都能访问本服务，
  **包括 `POST /api/reindex`、`POST /api/monitor/once`、`POST /api/monitor/start` 这类写/操控接口**。
- **当前默认无鉴权**（`ADATA_CONSOLE_TOKEN` 为空）：安全完全依赖「tailnet 边界」。
  要开鉴权只需设环境变量后重建（默认关，避免把本机 DSH iframe 挡在外面）：

  ```powershell
  $env:ADATA_CONSOLE_TOKEN='<足够长的随机串>'
  docker compose -f compose.yml up -d
  ```

  开启后访问方式：首次 `http://<ip>:8787/?token=<串>`（服务端种 `adata_console_token` cookie），
  或请求头 `x-adata-console-token: <串>`。`/healthz` 永久免鉴权（容器 healthcheck 用，只回存活）。
- 不要把 `ports` 改成 `0.0.0.0:8787`：那会把服务暴露到局域网，且没有任何额外收益。

### 实测（2026-12-03）

| 访问 | 结果 |
|:--|:--|
| `http://127.0.0.1:8787/` | 200 / 3,922 B（DSH iframe 不破） |
| `http://192.0.2.11:8787/` | 200 / 3,922 B；`/api/status` 200，520 策略 / 4,870 run |
| `http://192.168.1.100:8787/` | **连接被拒**（预期，未暴露局域网） |
| `docker port adata-console` | `8787/tcp -> 192.0.2.11:8787` + `8787/tcp -> 127.0.0.1:8787` |

### 实际可用的 tailnet 路径（2026-12-03 追加：Windows 防火墙拦住了 Docker 发布口）

**现象**：本机三条都对，但**另一台登录同一 Tailscale 账号的电脑打不开** `http://192.0.2.11:8787`。

**根因（不是端口没绑）**：Windows 防火墙 profile 不匹配 ——
Docker Desktop 的入站放行规则只覆盖 **Public** profile，而 **Tailscale 网卡是 Private**，
Private 下没有放行 `com.docker.backend.exe` ⇒ 外部入站被默认阻止。
（监听正常：`com.docker.backend` 在 `192.0.2.11:8787` 听着；`tailscale status` 的 `ShieldsUp` 为空。）

**解决（不需要管理员）：`tailscale serve` 反向代理到本机 8787**

```powershell
tailscale serve --bg --http=8788 http://127.0.0.1:8787
tailscale serve status
```

- ⚠️ **不能用 8787**：Docker 已经发布了 `192.0.2.11:8787`（IPv4），tailscaled 只能拿到 IPv6；
  而 MagicDNS 只发 **A 记录**（`console.tailnet.example → 192.0.2.11`）⇒ 远端仍会连到 Docker 的口、继续被防火墙挡。
  换到空闲的 **8788** 后，tailscaled 才真正拿到 `192.0.2.11:8788`（netstat 可证）。
- ⚠️ **serve 按 MagicDNS 主机名匹配**：用 `http://192.0.2.11:8788/` 访问会 **404**（tailscaled 默认 404），
  必须用主机名 URL。
- 为什么不受防火墙影响：入站是 **WireGuard（UDP）由 tailscaled 接收**，HTTP 在 tailscaled 内终止后
  **本地转发到 `127.0.0.1:8787`** ⇒ 没有新增外部 TCP 监听，不经过 Docker 那条被拦的入站规则。

**老板在另一台设备上访问的确切 URL**：

```
http://console.tailnet.example:8788/
```

（该设备需开着 Tailscale 且 MagicDNS 开启 —— Tailscale 客户端默认开启。`tailscale status --json` 里
`Self.DNSName` 就是这个名字；换机后重新取。）

**要不要撤掉 Docker 的 Tailscale 发布？** 两条路，二选一：

| 方案 | 改动 | 访问 URL | 备注 |
|:--|:--|:--|:--|
| A（现状，零改动） | 无 | `http://console.tailnet.example:8788/` | 已验证页面 200、`/api/status` 520 策略/4,870 run、`/api/strategies` 200 |
| B（更干净，需一次 compose 改动） | 删掉 compose 里 `192.0.2.11:8787` 那条 → `up -d`；`tailscale serve --http=8788 off` 后改 `--http=8787` | `http://console.tailnet.example:8787/` | 消除「Docker 一条 + serve 一条」两套并存；**没有 Leader 批准不要自己删** |

**如果一定要 IP 直连**（`http://192.0.2.11:8787`，不依赖 MagicDNS）：需要**管理员**加一条精确防火墙规则
（保留 Docker 的 Tailscale 发布）：

```powershell
# 需以管理员身份执行
New-NetFirewallRule -DisplayName "A-data Console (Tailscale)" -Direction Inbound -Action Allow `
  -Protocol TCP -LocalPort 8787 -Profile Private -InterfaceAlias "Tailscale"

# 回滚
Remove-NetFirewallRule -DisplayName "A-data Console (Tailscale)"
```

⚠️ 不要把 Tailscale 网卡改成 Public profile（会把一堆 Public 规则一次性套上，面更大）；
`-InterfaceAlias "Tailscale"` 保证只对 Tailscale 网卡生效，不会放行局域网。

**换机 / IP 变了**

```powershell
tailscale ip -4                       # Tailscale IPv4
tailscale status --json | Select-String DNSName   # MagicDNS 名
```

- 只换 IP：改 `compose.yml` 默认值或 env `ADATA_CONSOLE_TAILSCALE_IP`，`up -d`；
- 换主机名（重装/重新登录）：`tailscale serve` 配置按主机名走，重新执行一次 `--bg --http=8788` 即可覆盖。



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
