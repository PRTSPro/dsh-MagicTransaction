/**
 * dsh-adata-console — Cordis 插件入口（Host 半）。
 *
 * 入口故意保持极薄，只做一件事：**带 cache-buster 装载 ./engine.js**。
 * 原因：Cordis 的 Loader 用裸 `import(name)` 加载插件（无 ?v=），Node 会缓存 ESM
 * 模块，于是「停用→启用」只会重跑 `apply` 而不会重读代码。把实现放进 engine.js
 * 并按激活时间加 `?v=`，改完代码**只需停用再启用插件**即可热更新 —— 不用重启
 * DSH 进程（那个进程同时承载着正在用的会话窗口）。
 *
 * 依赖的服务（全部是活着的 Host 服务）：
 *   - `webServer`  ：在既有 HTTP 载体上注册 /adata-console（不另开端口）
 *   - `connection` ：同一个 Host/Origin + 浏览器 cookie 信任栅栏（requestRejection）
 */
export const name = 'adata-console'

/**
 * 只声明真正用到的服务；缺任何一个 Cordis 会直接报错而不是静默降级。
 * `clientModules` 只为 `/api/uigraph` 自证「Client 半进了浏览器模块图」——
 * 该服务只在 Web 载体里存在，所以这个包只应装进 Web profile（它就是给 GUI 用的）。
 */
export const inject = ['webServer', 'connection', 'clientModules']

/**
 * 激活插件。
 * @param ctx - 插件自己的 Cordis 上下文
 * @param config - Loader 行配置；reportRoot / canvasRoot / refreshMinutes
 */
export async function apply(ctx, config) {
  const url = new URL('./engine.js', import.meta.url)
  url.searchParams.set('v', Date.now().toString(36) + '.' + Math.random().toString(36).slice(2, 8))
  const engine = await import(url.href)
  const handle = await engine.start(ctx, config ?? {})
  ctx.effect(() => () => {
    handle?.stop?.()
  }, 'dsh-adata-console: engine stop')
}
