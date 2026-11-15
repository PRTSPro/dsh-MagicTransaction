/**
 * library-hash.mjs —— 指标库源码指纹（Host 与构建工具共用同一实现，避免两套口径）。
 *
 * 口径：
 *   - 递归扫 `indicators/`（含各市场、各族、README）；
 *   - 按 **相对 posix 路径** 升序；
 *   - 每项 update(relPath + '\0' + sha256(fileBytes) + '\n')；
 *   - 汇总 sha256 的 hex。
 *
 * 为什么不用 mtime：git checkout / 解压会重置 mtime，但内容没变；用内容指纹才不会假红。
 */
import { createHash } from 'node:crypto'
import { readdirSync, readFileSync, statSync } from 'node:fs'
import { join, relative, sep } from 'node:path'
import { fileURLToPath } from 'node:url'
import { dirname, resolve } from 'node:path'

export const PACKAGE_DIR = resolve(dirname(fileURLToPath(import.meta.url)), '..', '..')
export const LIBRARY_DIR = join(PACKAGE_DIR, 'indicators')

const SKIP_DIRS = new Set(['.git', 'node_modules', '__pycache__'])

function walk(dir, out) {
  let entries
  try {
    entries = readdirSync(dir, { withFileTypes: true })
  } catch (err) {
    throw new Error(`指标库目录不可读：${dir}（${err.code || err.message}）`)
  }
  for (const e of entries) {
    const p = join(dir, e.name)
    if (e.isDirectory()) {
      if (SKIP_DIRS.has(e.name)) continue
      walk(p, out)
    } else if (e.isFile()) {
      out.push(p)
    }
  }
}

export function listLibraryFiles(libraryDir = LIBRARY_DIR) {
  const files = []
  walk(libraryDir, files)
  return files
    .map((abs) => ({ abs, rel: relative(libraryDir, abs).split(sep).join('/') }))
    .sort((a, b) => (a.rel < b.rel ? -1 : a.rel > b.rel ? 1 : 0))
}

export function hashLibrary(libraryDir = LIBRARY_DIR) {
  const files = listLibraryFiles(libraryDir)
  if (files.length === 0) {
    throw new Error(`指标库为空：${libraryDir}`)
  }
  const outer = createHash('sha256')
  let bytes = 0
  for (const f of files) {
    const buf = readFileSync(f.abs)
    bytes += buf.length
    const inner = createHash('sha256').update(buf).digest('hex')
    outer.update(f.rel)
    outer.update('\0')
    outer.update(inner)
    outer.update('\n')
  }
  return { hash: outer.digest('hex'), files: files.length, bytes }
}

export function assertLibraryDir(libraryDir = LIBRARY_DIR) {
  const st = statSync(libraryDir, { throwIfNoEntry: false })
  if (!st || !st.isDirectory()) throw new Error(`指标库目录不存在：${libraryDir}`)
  return libraryDir
}
