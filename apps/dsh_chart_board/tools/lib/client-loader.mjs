/**
 * lib/client-loader.mjs —— DSH 客户端模块系统（dsh-client-modules）的**迷你复刻** + 插件形态判据。
 *
 * 为什么要有这个文件：`verify-chunk.mjs` / `check-client-plugin-shape.mjs` /
 * `verify-plugin-load.mjs` 三个判据工具都要"在 Node 里把 client bundle 真跑一遍"，
 * 语义必须**只有一份**——否则三个工具各自漂移，等于三套假判据。
 *
 * 语义出处（本机 DSH 0.2.2-rc.1，逐条对照，改 DSH 版本后要重新核对）：
 *   C:\Users/<user>\AppData\Roaming\npm\node_modules\@deepseek-ai\dsh\node_modules\
 *     @deepseek-ai\dsh-client-modules\lib\client.js          ← 浏览器侧模块系统
 *     @deepseek-ai\dsh-cordis-client-runner\lib\client.js    ← 插件形态判据（isDynamicCordisPlugin）
 *     @deepseek-ai\cordis\lib\index.js                       ← Cordis plugin()/resolve()：事故报错源头
 * 行号写在每个方法上方，供 DSH 升级后复核。
 */
import { existsSync, readFileSync, readdirSync } from 'node:fs'
import { dirname, join, relative } from 'node:path'
import vm from 'node:vm'

/* ------------------------------------------------------------------------------------------------
 * 一、源码级常量（与 DSH 逐字同源）
 * ---------------------------------------------------------------------------------------------- */

/** dsh-client-modules\lib\client.js:600 —— 包内动态 chunk 的文件名白名单 */
export const CLIENT_CHUNK = /^client\.[A-Za-z0-9][A-Za-z0-9._-]*\.js$/

/**
 * dsh-client-modules\lib\client.js:98-100 —— `<pkg>/client` 与 `<pkg>` 归一到同一个模块 id。
 * 原注释：a plugin bundle IS its package's client half, so `<id>/client`（exports 子路径）
 * 和裸包名解析到同一份 exports。
 */
export const stripClientSuffix = (spec) => (spec.endsWith('/client') ? spec.slice(0, -7) : spec)

/** 平台 seed 词（宿主注入，不需要进 boot graph）。DSH 自己把 react 打包在 shell 里，不在 node_modules。 */
export const KNOWN_SEEDS = Object.freeze(['react', 'react-dom', 'react/jsx-runtime'])

/**
 * 事故原文（用户看到的报错），判据失败时要把它贴出来，方便对照：
 *   Failed to load plugins
 *   invalid plugin, expect function or object with an "apply" method, received object
 */
export const CORDIS_INVALID_PLUGIN = 'invalid plugin, expect function or object with an "apply" method, received '

/* ------------------------------------------------------------------------------------------------
 * 二、插件形态判据（真实源码的**逐字**翻译）
 * ---------------------------------------------------------------------------------------------- */

/**
 * dsh-cordis-client-runner\lib\client.js::isDynamicCordisPlugin —— 浏览器侧对 client half 的验收：
 *   typeof value === "function" → true
 *   typeof value === "object" && value !== null && typeof value.apply === "function" → true
 * 注意：`undefined` **不在**白名单里（runner 对它有专门报错："did you forget `return`?"），
 * 所以本文件也不接受 undefined —— 这一条比"undefined 也算过"更严，是有意为之。
 */
export function isCordisPlugin(value) {
  if (typeof value === 'function') return true
  return typeof value === 'object' && value !== null && typeof value.apply === 'function'
}

/**
 * cordis\lib\index.js::resolve（:1691-1693 的 plugin() 内部）：
 *   typeof plugin === 'function' ? plugin : (isApplicable(plugin) ? plugin.apply : undefined)
 * 返回 undefined 就是原报错的触发条件。这里返回 `{ ok, callback, message }`。
 */
export function cordisResolve(value) {
  if (typeof value === 'function') return { ok: true, callback: value }
  if (typeof value === 'object' && value !== null && typeof value.apply === 'function') {
    return { ok: true, callback: value.apply }
  }
  return { ok: false, callback: undefined, message: CORDIS_INVALID_PLUGIN + typeof value }
}

/**
 * 把"factory 返回值"说成人话，用于判红时点名（包名 + 文件 + 实际形态）。
 * 判据失败的报告必须能让读者一眼看出是「忘了 return」还是「对象缺 apply」。
 */
export function describeForm(value) {
  if (value === undefined) return 'undefined（factory 没 return：client half returned `undefined` — did you forget `return`?）'
  if (value === null) return 'null'
  if (typeof value === 'function') return 'function'
  if (typeof value !== 'object') return `${typeof value}（${String(value)}）`
  const keys = Object.keys(value)
  const shown = keys.slice(0, 8).join(',') + (keys.length > 8 ? ',…' : '')
  const applyType = typeof value.apply
  const tail = applyType === 'function' ? 'apply:function' : `apply=${applyType}`
  return `object{${shown}} · ${tail}`
}

/* ------------------------------------------------------------------------------------------------
 * 三、模块体执行环境（DOM 桩）
 * ---------------------------------------------------------------------------------------------- */

/**
 * client bundle 的模块体在浏览器里能碰到的全局。这里给最小桩：
 * KLineChart 只在**函数内部**碰 canvas，仪表台组件同理；模块作用域只需要活下来。
 * ⚠️ 边界：这不是浏览器 —— 真实渲染、真实 React 行为都证明不了（README「自检」段有说明）。
 */
export function makeSandbox() {
  const sandbox = {}
  sandbox.globalThis = sandbox
  sandbox.self = sandbox
  sandbox.navigator = { userAgent: 'node', language: 'zh-CN' }
  sandbox.requestAnimationFrame = (cb) => setTimeout(() => cb(Date.now()), 0)
  sandbox.cancelAnimationFrame = (id) => clearTimeout(id)
  sandbox.document = {
    head: { appendChild() {} },
    documentElement: { style: {}, getAttribute: () => null, setAttribute() {} },
    getElementById: () => null,
    createElement: () => ({
      style: {},
      dataset: {},
      appendChild() {},
      setAttribute() {},
      getContext: () => null,
      addEventListener() {},
      removeEventListener() {},
    }),
    createTextNode: (text) => ({ textContent: text }),
    addEventListener() {},
    removeEventListener() {},
    body: { appendChild() {}, style: {} },
  }
  sandbox.window = sandbox
  sandbox.console = console
  sandbox.setTimeout = setTimeout
  sandbox.clearTimeout = clearTimeout
  return sandbox
}

/**
 * React 桩：三个 client entry 都在模块顶部 `require('react')` 并检查 createElement 是函数。
 *
 * ⚠️ `Component`/`PureComponent` 必须有：client 包里用 class 组件做**错误边界**
 * （`class X extends React.Component`）时，类定义在**模块求值阶段**就会读 `React.Component`；
 * 桩里缺它 ⇒ 整个插件判「执行/物化抛错」（2026-11-12 实测：`Class extends value undefined`）。
 * 桩只求「形态可判」，不模拟渲染。
 */
class StubComponent {
  constructor(props) {
    this.props = props || {}
    this.state = {}
  }

  setState(update) {
    const next = typeof update === 'function' ? update(this.state, this.props) : update
    this.state = { ...this.state, ...(next || {}) }
  }
}

export const ReactStub = {
  createElement: (type, props, ...children) => ({ $$type: type, props, children }),
  Fragment: 'Fragment',
  Component: StubComponent,
  PureComponent: StubComponent,
  useState: () => [undefined, () => {}],
  useEffect: () => {},
  useMemo: (fn) => fn(),
  useRef: () => ({ current: null }),
  useCallback: (fn) => fn,
}

/* ------------------------------------------------------------------------------------------------
 * 四、迷你加载器（dsh-client-modules\lib\client.js 的判定顺序与报错文案同源）
 * ---------------------------------------------------------------------------------------------- */

export class MiniLoader {
  /**
   * @param {object} opts
   * @param {Array<{id:string, inject?:string[], external?:string[], rev?:string, url?:string}>} opts.graphRows boot graph 里存在的包
   * @param {Array<[string, unknown]>} opts.seeds 平台 seed 词 → 实例
   * @param {string|null} opts.chunkBaseDir 包内 chunk 文件所在目录（`require.async('./client.x.js')` 用）
   * @param {object|null} opts.context vm 上下文（chunk 脚本要跑在同一个 window 里）
   */
  constructor({ graphRows = [], seeds = [], chunkBaseDir = null, context = null } = {}) {
    this.factories = new Map() // id → {factory, rev}
    this.loadCache = new Map() // id → exports
    this.materializing = new Set()
    this.graphRows = new Map(graphRows.map((row) => [row.id, row]))
    this.seeds = new Map(seeds)
    this.chunkBaseDir = chunkBaseDir
    this.context = context
  }

  /** :704-716 —— 注册一个 bundle 工厂；同一 id 注册两次是"脚本跑了两次"，直接炸。 */
  register(registration) {
    const ownerId = stripClientSuffix(registration.id)
    if (registration.chunk !== undefined && !CLIENT_CHUNK.test(registration.chunk)) {
      throw new Error(`client-modules: invalid package-local chunk ${JSON.stringify(registration.chunk)}`)
    }
    const id = registration.chunk === undefined ? ownerId : `${ownerId}/${registration.chunk}`
    if (this.factories.has(id)) {
      const registrationName = registration.chunk === undefined ? registration.id : id
      throw new Error(
        `client-modules: duplicate factory registration for "${registrationName}" (bundle executed twice without invalidate?)`,
      )
    }
    this.factories.set(id, {
      factory: registration.factory,
      rev: this.graphRows.get(ownerId)?.rev,
    })
  }

  /** :806-832 —— 执行 factory（同步、记忆化）。factory 的返回值**就是**模块 exports。 */
  materialize(id, ownerId = id, stack = new Set()) {
    if (this.loadCache.has(id)) return this.loadCache.get(id)
    const registered = this.factories.get(id)
    if (registered === undefined) throw new Error(`client-modules: no registered factory for "${id}"`)
    if (this.materializing.has(id) || stack.has(id)) {
      throw new Error(`client-modules: require cycle through "${id}" (factory-form CJS cannot deliver partial exports)`)
    }
    this.materializing.add(id)
    stack.add(id)
    try {
      const exports = registered.factory(this.makeRequire(ownerId, stack))
      this.loadCache.set(id, exports)
      return exports
    } finally {
      this.materializing.delete(id)
      stack.delete(id)
    }
  }

  /** :834-853 —— require 的模块表查找顺序：seed → 已物化 → 已注册工厂 → 炸。 */
  makeRequire(ownerId, stack = new Set()) {
    const req = (spec) => {
      if (this.seeds.has(spec)) return this.seeds.get(spec)
      const id = stripClientSuffix(spec)
      if (this.loadCache.has(id)) return this.loadCache.get(id)
      if (this.factories.has(id)) return this.materialize(id, ownerId, stack)
      throw new Error(
        `client-modules: require("${spec}") missed the module table — not a platform seed word, ` +
          'not a materialized module, and no registered package factory ' +
          '(a build-time externals drift, or a dynamic dependency that did not arrive)',
      )
    }
    req.async = async (spec) => {
      if (!spec.startsWith('./')) return await this.import(spec)
      const fileName = spec.slice(2)
      if (!CLIENT_CHUNK.test(fileName)) {
        throw new Error(`client-modules: invalid relative chunk request ${JSON.stringify(spec)}`)
      }
      return await this.importChunk(ownerId, fileName)
    }
    return req
  }

  /** :855-880 —— 加载并物化一个包内动态 chunk（浏览器里是 <script>，这里等价地在同一 vm 上下文跑）。 */
  async importChunk(ownerId, fileName) {
    if (!this.graphRows.has(ownerId)) {
      throw new Error(`client-modules: chunk owner "${ownerId}" is not a boot graph entry`)
    }
    const id = `${ownerId}/${fileName}`
    if (this.loadCache.has(id)) return this.loadCache.get(id)
    if (!this.factories.has(id)) {
      // 包内 chunk 的文件目录：优先用该 graph 行自己的 dir（一个加载器服务多个包时必需）
      const baseDir = this.graphRows.get(ownerId)?.dir ?? this.chunkBaseDir
      if (baseDir === null || baseDir === undefined) {
        throw new Error('client-loader: 既没有 graph 行 dir 也没有 chunkBaseDir，无法加载 chunk')
      }
      const file = join(baseDir, fileName)
      vm.runInContext(readFileSync(file, 'utf8'), this.context, { filename: fileName })
      if (!this.factories.has(id)) {
        throw new Error(`client-modules: bundle ${file} loaded without registering "${id}" via __ModuleLoader__.load`)
      }
    }
    return this.materialize(id, ownerId)
  }

  /** :881-895 —— 按模块 id 解析（跨包 require.async、宿主 import 都走这里）。 */
  async import(specifier) {
    if (this.seeds.has(specifier)) return this.seeds.get(specifier)
    const id = stripClientSuffix(specifier)
    if (this.loadCache.has(id)) return this.loadCache.get(id)
    if (this.graphRows.has(id)) return this.materialize(id, id)
    if (this.factories.has(id)) return this.materialize(id, id)
    throw new Error(
      `client-modules: cannot resolve "${specifier}" — not a seed word, not a materialized module, ` +
        'and not a row in the boot graph (the runtime mirror of the bundle purity gate)',
    )
  }
}

/**
 * 组装一套可直接用的执行环境：vm 上下文 + 迷你加载器 + `window.__ModuleLoader__` 接线。
 * 返回的 `runFile` / `runScript` 用来"像浏览器加载 bundle 一样"执行 client 源码。
 */
export function createHarness({ graphRows = [], seeds = [['react', ReactStub]], chunkBaseDir = null } = {}) {
  const sandbox = makeSandbox()
  const context = vm.createContext(sandbox)
  const loader = new MiniLoader({ graphRows, seeds, chunkBaseDir, context })
  sandbox.__ModuleLoader__ = {
    load: (registration) => loader.register(registration),
    create() {
      throw new Error('client-loader: create() 未实现（真实 boot 期才用；判据工具不需要）')
    },
  }
  const runScript = (code, filename) => vm.runInContext(code, context, { filename })
  return {
    loader,
    context,
    sandbox,
    runScript,
    runFile(file, filename = file) {
      return runScript(readFileSync(file, 'utf8'), filename)
    },
  }
}

/* ------------------------------------------------------------------------------------------------
 * 五、发现仓库里所有声明 dsh.client 的包（判据工具的输入）
 * ---------------------------------------------------------------------------------------------- */

const SKIP_DIRS = new Set(['node_modules', '.git', '.tmp', 'target', 'dist', 'build', '__pycache__', '.venv', '_vendor'])
const MAX_DEPTH = 3

/**
 * 扫 `<root>/apps/**\/package.json`，取出全部 `dsh.client` 声明。
 * 返回 record：
 *   { name, pkgPath, dir, platform, immediately, inject, external, clientRel, clientPath, error? }
 * 不抛异常：坏 package.json / 缺 exports 都记成 `error`，由调用方判红并点名。
 */
export function discoverClientPackages(root) {
  const appsDir = join(root, 'apps')
  const records = []
  if (!existsSync(appsDir)) return records

  const walk = (dir, depth) => {
    let entries
    try {
      entries = readdirSync(dir, { withFileTypes: true })
    } catch {
      return
    }
    if (entries.some((e) => e.isFile() && e.name === 'package.json')) records.push(join(dir, 'package.json'))
    if (depth >= MAX_DEPTH) return
    for (const entry of entries) {
      if (!entry.isDirectory() || SKIP_DIRS.has(entry.name)) continue
      walk(join(dir, entry.name), depth + 1)
    }
  }
  walk(appsDir, 0)

  const out = []
  for (const pkgPath of records.sort()) {
    let pkg
    try {
      pkg = JSON.parse(readFileSync(pkgPath, 'utf8'))
    } catch (error) {
      out.push({ name: relative(root, dirname(pkgPath)).replaceAll('\\', '/'), pkgPath, error: `package.json 不是合法 JSON：${error.message}` })
      continue
    }
    const decl = pkg?.dsh?.client
    if (decl === undefined || decl === null || typeof decl !== 'object') continue

    // exports["./client"]：string 或 { default: string }（dsh-client-modules\lib\index.js:200-210）
    const exportsField = pkg.exports
    let clientRel
    if (typeof exportsField === 'object' && exportsField !== null) {
      const entry = exportsField['./client']
      if (typeof entry === 'string') clientRel = entry
      else if (entry !== null && typeof entry === 'object' && typeof entry.default === 'string') clientRel = entry.default
    }
    const record = {
      name: pkg.name ?? relative(root, dirname(pkgPath)).replaceAll('\\', '/'),
      pkgPath,
      dir: dirname(pkgPath),
      platform: decl.platform,
      immediately: decl.immediately === true,
      inject: Array.isArray(decl.inject) ? decl.inject : [],
      external: Array.isArray(decl.external) ? decl.external : [],
      clientRel,
      clientPath: clientRel === undefined ? undefined : join(dirname(pkgPath), clientRel),
    }
    if (clientRel === undefined) {
      record.error = `client-modules: ${record.name} declares dsh.client but exports no "./client" bundle`
    } else if (!existsSync(record.clientPath)) {
      record.error = `exports["./client"] 指向的文件不存在：${record.clientPath}`
    }
    out.push(record)
  }
  return out
}
