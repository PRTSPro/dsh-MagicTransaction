# -*- coding: utf-8 -*-
"""DSH 会话增量提取：对话正文 + 轨迹调用 -> 工作区/DSH会话盘点/

只读 C:/Users/<user>/.dsh/sessions/--E-A-data--/*/session.v4.jsonl.zstd
增量：状态.json 记录已处理 session，重跑只补新增，不重复全量解码。

用法：
  PY=C:/Users/<user>/.workbuddy/binaries/python/envs/default/Scripts/python.exe
  $PY .agents/skills/dsh-session-miner/references/提取.py
  $PY .agents/skills/dsh-session-miner/references/提取.py --src "C:/Users/<user>/.dsh/sessions/--F-A-data--"  # 并入旧盘（F 盘历史）
"""
import zstandard, json, os, glob, collections, datetime, argparse

DEFAULT_BASE = r"C:/Users/<user>/.dsh/sessions/--E-A-data--"
OUT = r"E:/A-data/工作区/DSH会话盘点"
STATE = os.path.join(OUT, '状态.json')


def decode(path):
    with open(path, 'rb') as fh:
        return zstandard.ZstdDecompressor().stream_reader(fh).read().decode('utf-8', errors='replace')


def text_of(content):
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ''
    parts = []
    for c in content:
        if isinstance(c, dict):
            if c.get('type') == 'text' and 'text' in c:
                parts.append(c['text'])
            elif 'text' in c and isinstance(c['text'], str):
                parts.append(c['text'])
    return '\n'.join(parts)


def arg_summary(args, n=220):
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except Exception:
            return args[:n]
    s = json.dumps(args, ensure_ascii=False) if not isinstance(args, str) else args
    return s[:n]


def fmt_ts(ms):
    if not ms:
        return ''
    return datetime.datetime.fromtimestamp(ms / 1000, tz=datetime.timezone(datetime.timedelta(hours=8))).strftime('%Y-%m-%d %H:%M')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--src', default=DEFAULT_BASE, help='会话源目录（含 *\\session.v4.jsonl.zstd）')
    ap.add_argument('--reset', action='store_true', help='清空状态、全量重提')
    args = ap.parse_args()

    BASE = args.src
    os.makedirs(os.path.join(OUT, '对话'), exist_ok=True)
    os.makedirs(os.path.join(OUT, '轨迹'), exist_ok=True)

    done = {}
    if not args.reset and os.path.exists(STATE):
        try:
            done = json.load(open(STATE, encoding='utf-8')).get('sessions', {})
        except Exception:
            done = {}

    all_sids = [os.path.basename(os.path.dirname(p)) for p in glob.glob(os.path.join(BASE, '*', 'session.v4.jsonl.zstd'))]
    new_sids = [s for s in all_sids if s not in done]
    print(f"[提取] 源={BASE}\n  总会话 {len(all_sids)}，已处理 {len(done)}，本次新增 {len(new_sids)}")

    for sid in new_sids:
        fp = os.path.join(BASE, sid, 'session.v4.jsonl.zstd')
        try:
            raw = decode(fp)
        except Exception as e:
            print(f"  ✗ 解码失败 {sid}: {e}")
            continue
        lines = [l for l in raw.split('\n') if l.strip()]
        meta = {'id': sid}
        n_user = n_asst = n_call = n_ptc = 0
        ptc_tools = collections.Counter()
        topcall_tools = collections.Counter()
        title = None
        first_user = None
        times = []
        conv = []
        traces = []
        for l in lines:
            try:
                o = json.loads(l)
            except Exception:
                continue
            t = o.get('type'); d = o.get('data') or {}
            tm = o.get('time')
            if isinstance(tm, (int, float)):
                times.append(tm)
            if t == 'session':
                meta['cwd'] = o.get('cwd'); meta['createdAt'] = o.get('createdAt')
                meta['origin'] = o.get('origin'); meta['parentSession'] = o.get('parentSession')
            elif t == 'session/title' and not title:
                title = d.get('title')
            elif t == 'user/message':
                n_user += 1
                txt = text_of(d.get('content', ''))
                if first_user is None:
                    first_user = txt[:140].replace('\n', ' ')
                conv.append(f"### 用户\n{txt}")
            elif t == 'assistant/message':
                n_asst += 1
                msg = d.get('message', {})
                txt = text_of(msg.get('content', ''))
                conv.append(f"### 助手\n{txt}")
            elif t == 'tool/call':
                n_call += 1
                nm = d.get('name')
                if nm: topcall_tools[nm] += 1
                traces.append({'session': sid, 'time': tm, 'kind': 'call', 'name': nm, 'args': arg_summary(d.get('arguments'))})
            elif t == 'tool/ptc-dispatch':
                n_ptc += 1
                nm = d.get('name')
                if nm: ptc_tools[nm] += 1
                traces.append({'session': sid, 'time': tm, 'kind': 'ptc', 'name': nm,
                               'args': arg_summary(d.get('arguments')), 'isError': d.get('isError')})
        meta.update(n_user=n_user, n_asst=n_asst, n_call=n_call, n_ptc=n_ptc,
                    title=title, first_user=first_user,
                    ptc_tools=dict(ptc_tools), topcall_tools=dict(topcall_tools),
                    tmin=min(times) if times else None, tmax=max(times) if times else None,
                    processed_at=datetime.datetime.now().isoformat(timespec='seconds'))
        # 对话 md
        md = [f"# {title or '(无标题)'} — `{sid}`",
              f"- 时间：{fmt_ts(meta.get('createdAt') or meta.get('tmin'))} ｜ 来源：{meta.get('origin') or ''}",
              f"- 用户轮：{n_user} ｜ 助手轮：{n_asst} ｜ 顶层调用：{n_call} ｜ 底层调用：{n_ptc}",
              f"- 父会话：{meta.get('parentSession') or '无'}", "", "## 对话记录"]
        md.extend(conv)
        open(os.path.join(OUT, '对话', f"{sid}.md"), 'w', encoding='utf-8').write('\n'.join(md))
        # 轨迹 jsonl
        with open(os.path.join(OUT, '轨迹', f"{sid}.jsonl"), 'w', encoding='utf-8') as tf:
            for tr in traces:
                tf.write(json.dumps(tr, ensure_ascii=False) + '\n')
        done[sid] = meta
        print(f"  ✓ {sid} 对话{len(conv)}块 轨迹{len(traces)}条")

    # 重建索引（从 done 聚合，增量且始终最新）
    sessions = list(done.values())
    sessions.sort(key=lambda m: m.get('createdAt') or m.get('tmin') or 0, reverse=True)
    global_ptc = collections.Counter(); global_top = collections.Counter()
    for m in sessions:
        global_ptc.update(m.get('ptc_tools', {}))
        global_top.update(m.get('topcall_tools', {}))

    md = [f"# DSH 在 E:\\A-data 的会话盘点（增量）",
          f"\n生成：{datetime.datetime.now().strftime('%Y-%m-%d %H:%M')} ｜ 会话总数：**{len(sessions)}** ｜ 本次新增：{len(new_sids)}",
          "\n## 一、全局轨迹调用汇总（底层 tool/ptc-dispatch）", "\n| 工具 | 次数 |", "\n|:--|--:|"]
    for nm, c in global_ptc.most_common():
        md.append(f"| {nm} | {c} |")
    md += ["\n## 二、全局顶层调用（tool/call）", "\n| 工具 | 次数 |", "\n|:--|--:|"]
    for nm, c in global_top.most_common():
        md.append(f"| {nm} | {c} |")
    md += ["\n## 三、会话清单（倒序）", "\n| # | 时间 | 标题 | 来源 | 用户 | 助手 | 顶层 | 底层 | 主要底层 |",
            "\n|:--:|:--|:--|:--|--:|--:|--:|--:|:--|"]
    for i, m in enumerate(sessions, 1):
        top = ', '.join(f"{k}×{v}" for k, v in sorted(m.get('ptc_tools', {}).items(), key=lambda x: -x[1])[:6])
        md.append(f"| {i} | {fmt_ts(m.get('createdAt') or m.get('tmin'))} | {m.get('title') or '(无标题)'} | {m.get('origin') or ''} | {m['n_user']} | {m['n_asst']} | {m['n_call']} | {m['n_ptc']} | {top} |")
    md += ["\n## 四、首问预览"]
    for i, m in enumerate(sessions, 1):
        if m.get('first_user'):
            md.append(f"\n**{i}. {fmt_ts(m.get('createdAt') or m.get('tmin'))} · {m.get('title') or '(无标题)'}**\n> {m['first_user']}")
    open(os.path.join(OUT, '索引.md'), 'w', encoding='utf-8').write('\n'.join(md))
    json.dump({'count': len(sessions), 'sessions': sessions, 'global_ptc': dict(global_ptc), 'global_topcall': dict(global_top)},
              open(os.path.join(OUT, '索引.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    json.dump({'last_run': datetime.datetime.now().isoformat(timespec='seconds'), 'sessions': done},
              open(STATE, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print(f"[提取] 完成：索引已更新（{len(sessions)} 段）；状态已存")


if __name__ == '__main__':
    main()
