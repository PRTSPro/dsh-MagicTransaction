# A-data 仪表台 · 独立前端服务容器（P0）

把 `apps/dsh_adata_console` 跑成独立 HTTP 服务（默认 `http://127.0.0.1:8787`），
DSH 侧另有「仪表台·独立」tab 用 iframe 打开同一个端口（原生「仪表台」tab 保留作回退）。

## 快速开始

```powershell
cd apps\dsh_adata_console\docker
docker compose -f compose.yml up -d --build
# 本机打开 http://127.0.0.1:8787 ；tailnet 设备打开 http://<TAILNET_IP>:8787
docker compose -f compose.yml ps          # 等 healthy
```

宿主端口被占时用 `ADATA_CONSOLE_HOST_PORT=8788 docker compose -f compose.yml up -d`。

## 定位（2026-12-03 老板定）

- **DSH 日常迭代** = `apps/dsh_adata_console` 的原生插件（左侧栏「仪表台」入口 + 全页面，原生渲染）；
- **本目录的容器** = **最终产品形态**（交付/上线用），不被 DSH 引用，但必须保持可起、healthy。

## 局域网 / tailnet 访问（2026-12-03 定稿）

### 最终形态：单一发布 0.0.0.0:8787

```yaml
ports:
  - "${ADATA_CONSOLE_HOST_PORT:-8787}:8787"
```

- `docker port` = `8787/tcp -> 0.0.0.0:8787` + `[::]:8787`；监听在 `::`（双栈，IPv4 一样进得来）。
- 本机 `127.0.0.1:8787`、局域网 `192.168.1.100:8787`、tailnet `<TAILNET_IP>:8787` 三条实测都 **200**。
- **为什么不用具体 IP 发布**：Docker Desktop 发布到具体 IP 时会在内部回环端口 bind 失败
  （`failed to bind host port 127.0.0.1:32xxx/tcp: address already in use`，32778/32788/32798/32819 连续复现，
  容器卡在 `Created`）；改成默认发布后一次成功。⇒ **访问控制交给 Windows 防火墙，不靠 IP 绑定**。

### 访问地址

| 场景 | URL | 前提 |
|:--|:--|:--|
| 本机 / DSH iframe | `http://127.0.0.1:8787/` | 无 |
| 局域网另一台电脑 | `http://192.168.1.100:8787/` | 同一 WiFi 网段（192.168.1.x）+ 防火墙 Private 放行 |
| tailnet 设备（IP） | `http://<TAILNET_IP>:8787/` | 防火墙 Private 放行（该规则不限网卡，覆盖 Tailscale） |
| tailnet 设备（MagicDNS） | `http://console.tailnet.example:8788/` | `tailscale serve --http=8788` 代理（无需防火墙） |

### 防火墙（关键：IP 绑了不等于能进）

Windows 防火墙按网络 profile 判定；`WLAN` 与 `Tailscale` 都是 **Private**，而 Docker Desktop 自带规则
只覆盖 **Public** ⇒ 不放行就默认挡。需要一条（**管理员** PowerShell，已建好）：

```powershell
New-NetFirewallRule -DisplayName "A-data Console (LAN)" -Direction Inbound -Action Allow -Protocol TCP -LocalPort 8787 -Profile Private
# 回滚
Remove-NetFirewallRule -DisplayName "A-data Console (LAN)"
```

- 不带 `-InterfaceAlias` ⇒ 覆盖**所有 Private 网卡**（WLAN + Tailscale），这正是要的。
- 不碰 Public、不开其他端口。
- ⚠️ 不要把网卡 profile 改成 Public 来迁就 Docker 的旧规则（暴露面更大）。

### 排障：外部机器打不开时按这个顺序查

1. 本机自测：`curl.exe -s --noproxy '*' -o NUL -w "%{http_code}" http://192.168.1.100:8787/healthz`
   ⇒ 必须 **200**（不是 200 说明容器/发布有问题，不是防火墙）。
2. 防火墙规则在不在、是不是 Private、有没有网卡限制：
   `Get-NetFirewallRule -DisplayName 'A-data Console (LAN)' | Get-NetFirewallPortFilter`
3. 网络类别：`Get-NetConnectionProfile` —— 如果这台机器的 WiFi 被判成 **Public**，Private 规则不生效 ⇒ 访问不到。
   处理：把该 WiFi 改成 Private（管理员 `Set-NetConnectionProfile -InterfaceAlias 'WLAN' -NetworkCategory Private`），
   或另开一条 Public 规则（不推荐，暴露面更大）。
4. 两台机器是否同一网段（都在 `192.168.1.x`）；跨网段 / 开着 AP 隔离则不通。

### DHCP：IP 变了怎么办

`192.168.1.100` 是路由器 DHCP 分的，重连 WiFi 可能变。**因为发布是 `0.0.0.0`，容器不需要改**；
只有「访问哪个 IP」变：

```powershell
Get-NetIPAddress -AddressFamily IPv4 -InterfaceAlias 'WLAN' | Select-Object IPAddress
```

防火墙规则按端口（8787）不按 IP ⇒ 也不用改。建议在路由器上给这台机做 DHCP 保留。

### tailnet 的另一条路（serve，已配置）

```powershell
tailscale serve --bg --http=8788 http://127.0.0.1:8787
tailscale serve status
tailscale serve --http=8788 off     # 关闭
```

- 端口用 **8788**：serve 只按 MagicDNS 主机名匹配，`http://<TAILNET_IP>:8788/` 会 404。
- 好处：流量在 tailscaled 内终止后本地转发，**不依赖防火墙**；跨网络也能用。

### 备用方案（如果 0.0.0.0 发布也起不来）

容器只绑 `127.0.0.1:8787` + Windows 端口转发（**管理员**，本机已有同类规则）：

```
netsh interface portproxy add v4tov4 listenaddress=192.168.1.100 listenport=8787 connectaddress=127.0.0.1 connectport=8787
netsh interface portproxy show v4tov4
:: 回滚
netsh interface portproxy delete v4tov4 listenaddress=192.168.1.100 listenport=8787
```

### 安全边界（必须知道）

- `0.0.0.0` = 所有网卡监听；**访问控制完全靠防火墙那条 Private 规则**。
- 因此 **同一 WiFi 下任何设备**都能访问，包括 `POST /api/reindex`、`POST /api/monitor/once` 这类写接口。
- 当前 `ADATA_CONSOLE_TOKEN` 为空 ⇒ **无鉴权**，依赖网络边界。要开：
  `$env:ADATA_CONSOLE_TOKEN='<随机串>'; docker compose -f compose.yml up -d`；
  首次 `/?token=` 种 cookie，或带 `x-adata-console-token` 头；`/healthz` 免鉴权。
- 若 Windows 把当前网络判成 Public，Public 侧没有规则 ⇒ 默认挡（这是好事）。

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
