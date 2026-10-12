# -*- coding: utf-8 -*-
"""
中证指数调样公告落地(csindex 官网 → 元数据/中证调样公告/)
=============================================================
免费源(第五源配方,2026-09-26 接入实测):
  ① 列表:POST /csindex-home/announcement/queryAnnouncementByVo
         {relatedTopics:["index_rebalance"]} → 全部调样公告(2005-06 起,~2200 条)
  ② 详情:GET /csindex-home/announcement/queryAnnouncementById?id=
         → content 内嵌 HTML(含生效日期、部分指数调入/调出表)+ enclosureList 附件
  ③ 附件:2020-06 起「定期调整结果」公告带 指数样本调整名单.xlsx
         (sheets: 调入/调出/备选名单,列=[指数代码,指数简称,证券代码,证券简称],
          一次覆盖当次调整的全部指数 —— 含 000906/000300/000905)
注意:2010~2019 公告的附件在官网改版中丢失(enclosureList 空),名单只在正文表格里
     (部分指数),此段缺口见 任务档案 工作区/csi800时点修复_20260926/。

用法:
    python 中证调样公告落地.py            # 增量:清单全刷,详情/附件缺的补
    python 中证调样公告落地.py --limit 50 # 试跑
落地结构:
    元数据/中证调样公告/公告清单.json          # 列表元数据(重刷覆盖)
    元数据/中证调样公告/详情/<id>.json         # 详情正文+附件清单
    元数据/中证调样公告/附件/<id>__<文件名>    # 附件原文件
幂等:详情/附件按文件存在跳过;清单每次重刷。所有请求 Session().trust_env=False(铁律 1)。
"""
# ── stdout/stderr 编码兜底（2026-09-30 CLI 审计 P0-1）─────────────────────────
# Windows 下 stdout 为管道/文件时 Python 按 locale(cp936) 编码，打印 ✓/✗/⚠ 会
# UnicodeEncodeError → rc=1 且 --json envelope 丢失（实测 5 例）。统一转 UTF-8。
import sys as _sys_enc
for _stream in (_sys_enc.stdout, _sys_enc.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import os, sys, time, json, argparse, re
from pathlib import Path

import requests

for k in ["HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"]:
    os.environ.pop(k, None)

sys.path.insert(0, r"E:\A-data\scripts\v2")
from lakedb import notify_backup                         # noqa: E402

ROOT = Path(r"E:\A-data")
OUT = ROOT / "元数据" / "中证调样公告"
LIST_URL = "https://www.csindex.com.cn/csindex-home/announcement/queryAnnouncementByVo"
DETAIL_URL = "https://www.csindex.com.cn/csindex-home/announcement/queryAnnouncementById"
SLEEP, RETRY = 0.8, 3


def session():
    s = requests.Session()
    s.trust_env = False                     # 铁律 1:注册表级代理也会劫持
    s.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
                      "Referer": "https://www.csindex.com.cn/",
                      "Content-Type": "application/json;charset=UTF-8"})
    return s


def post_json(s, url, body):
    for i in range(RETRY):
        try:
            r = s.post(url, data=json.dumps(body), timeout=30)
            return r.json()
        except Exception as e:
            if i == RETRY - 1:
                raise
            print(f"  重试 {i+1}/{RETRY}: {type(e).__name__}: {e}", flush=True)
            time.sleep(3 * (i + 1))


def get_json(s, url, params):
    """失败返回 None(调用方记入 failed,轮次冷却后重试),不抛出;限流 HTML/5xx 走重试。"""
    last = ""
    for i in range(RETRY):
        try:
            r = s.get(url, params=params, timeout=30)
            return r.json()
        except Exception as e:
            last = f"{type(e).__name__}: {str(e)[:120]}"
            time.sleep(10 * (i + 1))
    print(f"  ⚠ GET {params} 连续 {RETRY} 次失败: {last}", flush=True)
    return None


def fetch_list(s):
    recs, page = [], 1
    while True:
        j = post_json(s, LIST_URL, {"lang": "cn", "page": {"key": "", "page": page, "rows": 100},
                                    "classList": [], "indexList": [],
                                    "relatedTopics": ["index_rebalance"], "typeList": ["announcement"]})
        batch = j.get("data") or []
        if page == 1 and not batch:
            raise SystemExit(f"列表接口返回空(j={json.dumps(j, ensure_ascii=False)[:200]}),"
                             f"疑似接口变更或被限流")
        recs.extend(batch)
        total = j.get("total") or 0
        if not batch or len(recs) >= total:
            break
        page += 1
        time.sleep(0.4)
    return recs


# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("中证调样公告落地")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 条(试跑)")
    ap.add_argument("--relevant-only", action="store_true",
                    help="只拉标题命中调样/名单/退市的公告(建中证800 时点池所需子集,~数百条;"
                         "不带则全量 2214 条)")
    args = ap.parse_args()

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "详情").mkdir(exist_ok=True)
    (OUT / "附件").mkdir(exist_ok=True)
    s = session()

    recs = fetch_list(s)
    (OUT / "公告清单.json").write_text(
        json.dumps(recs, ensure_ascii=False, indent=1), encoding="utf-8")
    if args.relevant_only:
        # 紧匹配:影响中证800 的公告 = 大家族定期/临时调整 + 退市类 + 专门名单公告
        # (松匹配『调整』会命中几乎全部 2028 条,无节省)
        pat = re.compile(r"定期调整|临时调整|退市|终止上市|吸收合并|部分指数"
                         r"|沪深300|中证500|中证800|中证100|中证全指|样本股调整名单")
        n0 = len(recs)
        recs = [r for r in recs if pat.search(r.get("title") or "")]
        print(f"relevant-only: {n0} → {len(recs)} 条")
    if args.limit:
        recs = recs[: args.limit]
    print(f"清单: {len(recs)} 条(最早 {min((r['publishDate'] for r in recs), default='-')})",
          flush=True)

    pending = list(recs)
    for rnd in range(1, 5):                     # 限流窗口轮询:失败者冷却 10 分钟后再试
        n_new = n_att = n_skip = 0
        failed = []
        for i, r in enumerate(pending):
            rid = str(r["id"])
            f = OUT / "详情" / f"{rid}.json"
            if f.exists():
                n_skip += 1
                continue
            d = get_json(s, DETAIL_URL, {"id": rid})
            if d is None or not (d.get("data") or {}):
                failed.append(r)
                time.sleep(SLEEP)
                continue
            data = d.get("data") or {}
            (OUT / "详情" / f"{rid}.json").write_text(
                json.dumps(data, ensure_ascii=False), encoding="utf-8")
            n_new += 1
            for enc in (data.get("enclosureList") or []):
                url, name = enc.get("fileUrl"), enc.get("fileName") or f"{rid}.bin"
                if not url:
                    continue
                safe = re.sub(r'[\\/:*?"<>|]', "_", name)
                dest = OUT / "附件" / f"{rid}__{safe}"
                if dest.exists():
                    continue
                try:
                    resp = s.get(url, timeout=120)
                    if resp.status_code == 200 and len(resp.content) > 100:
                        dest.write_bytes(resp.content)
                        n_att += 1
                    else:
                        print(f"  ⚠ 附件 {rid} {name}: HTTP {resp.status_code}", flush=True)
                except Exception as e:
                    print(f"  ⚠ 附件 {rid} {name}: {type(e).__name__}: {e}", flush=True)
                time.sleep(0.5)
            time.sleep(SLEEP)
        n_total = len(list((OUT / "详情").glob("*.json")))
        n_att_total = len(list((OUT / "附件").glob("*")))
        print(f"第 {rnd} 轮:新详情 {n_new}(跳过 {n_skip},失败 {len(failed)}),"
              f"新附件 {n_att};累计 详情 {n_total} / 附件 {n_att_total}", flush=True)
        if not failed or rnd == 4:
            break
        print(f"  失败 {len(failed)} 条,冷却 10 分钟后进入第 {rnd+1} 轮", flush=True)
        time.sleep(600)
        pending = failed

    print(f"完成:库内累计 详情 {n_total} / 附件 {n_att_total}")
    # 数据写方钩子：让 backup auto 判断要不要打快照（锚点变了才打）
    notify_backup()


if __name__ == "__main__":
    _LOG.run(main)