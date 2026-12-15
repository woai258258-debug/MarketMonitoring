# -*- coding: utf-8 -*-
"""
collect.py — 东财股吧增量采集（GitHub Actions 每 30 分钟跑一次）

背景：东财 2026-12 起对匿名会话限制深页（第 6 页起返回空壳 / 滑块验证），
原来“一次翻 20+ 页凑满昨天全天”的方式已不可行。
改为高频增量采集：每次只抓最新 MAX_ANON_PAGES 页（约覆盖最近 4~5 小时），
按帖子自身发帖日期归档到 raw_days/YYYYMMDD.json，去重合并。
每 30 分钟一次 → 全天数据自然拼齐，再由 run_yesterday.py 做昨日分析。

用法：
  python collect.py [--pages 5] [--keep-days 45]
"""
import argparse
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from crawl_chrome import MAX_ANON_PAGES, crawl_recent_pages  # noqa: E402
from beijing_time import now_beijing_naive  # noqa: E402

RAW_DIR = ROOT / "raw_days"


def _key(p):
    return p.get("post_id") or f"{p.get('title','')}|{p.get('author','')}|{p.get('time','')}"


def load_day(path):
    if not path.exists():
        return []
    try:
        data = json.load(open(path, encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception as e:
        print(f"[采集] 读取 {path.name} 失败（将重建）: {e}")
        return []


def save_day(path, posts):
    posts.sort(key=lambda p: p.get("_dt") or "")
    tmp = path.with_suffix(".tmp")
    json.dump(posts, open(tmp, "w", encoding="utf-8"), ensure_ascii=False)
    os.replace(tmp, path)


def prune(days):
    if not RAW_DIR.exists():
        return
    cutoff = now_beijing_naive() - timedelta(days=days)
    for f in RAW_DIR.glob("*.json"):
        try:
            d = datetime.strptime(f.stem, "%Y%m%d")
        except ValueError:
            continue
        if d < cutoff:
            f.unlink(missing_ok=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pages", type=int, default=MAX_ANON_PAGES)
    ap.add_argument("--keep-days", type=int, default=45)
    args = ap.parse_args()

    RAW_DIR.mkdir(exist_ok=True)
    started = now_beijing_naive()
    print(f"[采集] 开始 {started:%Y-%m-%d %H:%M}，最多 {min(args.pages, MAX_ANON_PAGES)} 页")

    posts, meta = crawl_recent_pages(args.pages)
    if not posts:
        print("[采集] 本次 0 条（源站可能临时风控），保留已有数据，退出 0 不阻塞流水线")
        return 0

    by_day = {}
    for p in posts:
        dt = p.get("_dt")
        if not dt:
            continue
        by_day.setdefault(dt[:10].replace("-", ""), []).append(p)

    total_new = 0
    for day, rows in sorted(by_day.items()):
        path = RAW_DIR / f"{day}.json"
        old = load_day(path)
        seen = {_key(x) for x in old}
        added = [r for r in rows if _key(r) not in seen]
        merged = old + added
        save_day(path, merged)
        total_new += len(added)
        print(f"[采集] {day}: 本次 {len(rows)} 条，新增 {len(added)} 条，累计 {len(merged)} 条")

    prune(args.keep_days)
    span = f"{min(p['_dt'] for p in posts)} ~ {max(p['_dt'] for p in posts)}"
    print(f"[采集] 完成：新增 {total_new} 条 / 抓取 {len(posts)} 条 / 覆盖 {span} / 页数 {meta.get('pages_ok')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())