// 逐帧解 DSH 会话流并抽两类事实（供 复盘.py::_wrap_stream_scan 调用）
// 用法：node _wrap_stream.js <sessionsRoot> <loMs> <hiMs>
//
// 为什么是 node：会话文件是**多帧** zstd，而 .venv 没有 zstandard；node 自带 zlib zstd 解压。
// 结构口径**照抄已实测成功的解码器**（`工作区\会话收尾自动化_20261017\P_口径复核.md` §4 的
// relay_probe.py + `.agents\Agent\会话审计\lib\证据包.py`），**不另造**：
//   · 事件流 = NDJSON 一行一事件；`type = 'agent/inbox/spliced'` 的 `data.inserted[]` 里
//     `source.kind ∈ {team-message, agent-message, subagent-settled}` = 队友/子代理回传；
//     正文 = `content[]` 各段 `text`，**第一段是发件人行**（"from X:" / "Agent … sent a message"），正文从第二段起。
//   · `todo_write` 的完整参数在 tool/call 事件的 `arguments`（**不经 arg_summary 截断** —— 那正是待办恒 0 的根因）。
const fs = require('fs');
const path = require('path');
const zlib = require('zlib');

const root = process.argv[2];
const loMs = Number(process.argv[3]);
const hiMs = Number(process.argv[4]);
const KINDS = new Set(['team-message', 'agent-message', 'subagent-settled']);
const MAGIC = Buffer.from([0x28, 0xb5, 0x2f, 0xfd]);

function textsOf(content) {
  const acc = [];
  (function walk(v) {
    if (v == null) return;
    if (typeof v === 'string') { acc.push(v); return; }
    if (Array.isArray(v)) { v.forEach(walk); return; }
    if (typeof v === 'object') {
      if (typeof v.text === 'string') acc.push(v.text);
      if (typeof v.content !== 'undefined') walk(v.content);
    }
  })(content);
  return acc;
}

function decompress(f) {
  const buf = fs.readFileSync(f);
  // 按 magic 切帧逐帧解（整文件一次解只出首帧 = "这个会话什么也没干"的假结果）
  const at = [];
  let i = 0;
  while (i >= 0 && i < buf.length) {
    const found = buf.indexOf(MAGIC, i);
    if (found < 0) break;
    at.push(found);
    i = found + 4;
  }
  const out = [];
  for (let k = 0; k < at.length; k++) {
    const s = at[k];
    const e = (k + 1 < at.length) ? at[k + 1] : buf.length;
    try { out.push(zlib.zstdDecompressSync(buf.subarray(s, e)).toString('utf8')); }
    catch (err) { /* 尾帧可能没写完（会话仍在写）—— 跳过，不静默当成功 */ }
  }
  return out.join('\n');
}

const dirs = fs.readdirSync(root, { withFileTypes: true }).filter(d => d.isDirectory());
let n_skip = 0;
for (const d of dirs) {
  const f = path.join(root, d.name, 'session.v4.jsonl.zstd');
  if (!fs.existsSync(f)) continue;
  // mtime 预筛（比窗口早一天以上 ⇒ 不可能有窗口内事件）；跳过的段数**要打印**，不许静默
  try {
    if (fs.statSync(f).mtimeMs < loMs - 86400000) {
      n_skip++;
      continue;
    }
  } catch (err) { /* 读不到就照扫 */ }
  let body;
  try { body = decompress(f); } catch (err) { continue; }
  let lastTodo = null;
  let nTodoWrites = 0;
  for (const line of body.split('\n')) {
    const s = line.trim();
    if (!s) continue;
    let rec;
    try { rec = JSON.parse(s); } catch (err) { continue; }
    const t = rec.time || rec.ts || 0;
    if (!(t >= loMs && t < hiMs)) continue;
    // ① todo_write：完整 arguments（**不经 arg_summary 截断**）
    let name = rec.name || (rec.data && rec.data.name) || '';
    let args = rec.arguments || (rec.data && rec.data.arguments) || rec.input;
    if (!name && rec.data && rec.data.name) { name = rec.data.name; args = rec.data.arguments || args; }
    if (name === 'todo_write') {
      nTodoWrites++;
      let a = args;
      if (typeof a === 'string') { try { a = JSON.parse(a); } catch (err) { a = null; } }
      if (a && Array.isArray(a.todos)) lastTodo = a.todos;
    }
    // ② 队友/子代理回传（agent/inbox/spliced）
    if (rec.type === 'agent/inbox/spliced') {
      const inserted = (rec.data && rec.data.inserted) || [];
      for (const ins of inserted) {
        const src = ins.source || {};
        const k = String(src.kind || '');
        if (!KINDS.has(k)) continue;
        const parts = textsOf(ins.content || []);
        const head = parts.length ? parts[0] : '';
        const bodyTxt = parts.length > 1 ? parts.slice(1).join(' ') : '';
        let sender = '';
        let m = head.match(/from ([^:]+):/);
        if (m) sender = m[1].trim();
        if (!sender && k === 'agent-message') {
          m = head.match(/Agent ([0-9a-f-]+) sent a message/);
          if (m) sender = m[1].slice(0, 8);
        }
        if (!sender && k === 'subagent-settled') {
          m = head.match(/subagent ([0-9a-f-]+) finished/);
          if (m) sender = m[1].slice(0, 8);
        }
        process.stdout.write(JSON.stringify({
          sid: d.name, kind: 'msg', from: sender || k, transport: k,
          when: rec.time || '', head: head.slice(0, 120),
          text: (bodyTxt || head).replace(/\s+/g, ' ').slice(0, 400),
        }) + '\n');
      }
    }
  }
  if (nTodoWrites) {
    process.stdout.write(JSON.stringify({ sid: d.name, kind: 'todo', n_writes: nTodoWrites,
                                          todos: lastTodo || [] }) + '\n');
  }
}
process.stderr.write('scan skipped_by_mtime=' + n_skip + ' dirs=' + dirs.length + '\n');
