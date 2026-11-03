# @local/dsh-data-daily-ui — DSH 界面入口（Client 半）

这个包只做一件事：**在 DSH Web GUI 里给「数据日更」一个能点的入口**，不再需要手输 URL。

- **位置**：左侧栏的「面板列表」区（与「自动化任务」「插件」同一排），名称 **数据日更**，排在 order=14；
- **点开**：主区整页显示调度台（任务列表 / 计划 / 状态 / 上次运行 / 计数器 / 最近输出 / 立即运行·暂停·恢复·重载任务定义）；
- **零构建**：手写 `client.js`，用平台的 `window.__ModuleLoader__.load` 注册懒工厂；React 来自平台共享模块表，不引任何第三方依赖、不跑打包、不需要 `pnpm run dev:web`。

## 数据从哪来

全部来自 `@local/dsh-data-daily`（Host 半）已经跑通的 HTTP 路由，本包不含任何后端逻辑：

| 路由 | 用途 |
|:--|:--|
| `GET /data-daily/api/state` | 任务列表 + 状态 + 上次运行 + 下次触发 + 计数器 |
| `GET /data-daily/api/log?task=<id>&bytes=6000` | 该任务最近一次运行的输出尾部 |
| `POST /data-daily/api/action` | `action=run\|pause\|resume\|reload`（表单编码） |

鉴权沿用页面自身：同源 `fetch` 自动带 DSH 浏览器 cookie，Host 侧走与官方插件同一道
`ctx.connection.requestRejection` 栅栏 —— 浏览器里不放任何令牌。

## 为什么是"左侧栏 + 整页"，而不是右侧栏 tab

右侧栏 tab 要先注册一个 **tab 类型**（`ctx.sidebarRightTabs.register`）再注册 body 槽
（`sidebar.right.pane.tab` + `key`），是"按会话停靠的侧面板"语义（DSH 自己的任务详情就用这个）；
而"日更调度台"是**全局页面、与哪个会话无关**，DSH 自己的「自动化任务」页用的正是
`sidebar.panellist`（左侧栏入口）+ `main`（整页）这一对 —— 所以照它的形态做。

## 为什么单独一个包（而不是给 Host 包加 `dsh.client`）

`dsh-client-modules` 把"某个包是不是客户端包"的判定**按 Loader specifier 缓存到进程重启**
（`dsh-client-modules/lib/index.js:720-723`，命中缓存直接返回，不重读 `package.json`）。
Host 包 `@local/dsh-data-daily` 在装 UI 之前已经被扫过一次（当时没有 `dsh.client`），
**给同一个包补声明，停用→启用不会生效**，只能重启 DSH。
做成独立包（新 specifier ⇒ 新缓存键）就能**立即进模块图、不用重启** —— 这就是它单独成包的原因。


## 卸载

```powershell
plugin_manager action=set_bundle target=@local/dsh-data-daily-ui enabled=false   # 入口立刻消失
plugin_manager action=remove_bundle target=@local/dsh-data-daily-ui              # 连包一起删
```
