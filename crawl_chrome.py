# -*- coding: utf-8 -*-
"""
crawl_chrome.py — 东财股吧抓取规则 v6（Playwright + 系统 Chrome，GitHub Actions 用）

v6（2026-12-15 修复）：
  1. 修复崩溃 bug：Playwright 的 page.url 是字符串属性，v5 写成 page.url()，
     一旦页面无表格行就抛 TypeError: 'str' object is not callable，
     使 _load_page 内部的重试与退避全部失效，直接打穿整个 job。
  2. _load_page 不再抛异常：页内无数据统一返回 []，由调用方决定是否继续。
  3. 东财 2026-12 起对匿名会话做深页限制：第 6 页及以后返回空壳
     （HTTP 直连是“结果共 0 条”，真实浏览器是滑块验证码）。
     因此把翻页上限硬约束为 MAX_ANON_PAGES=5，并新增 crawl_recent_pages()
     给“高频增量采集”使用：每次只抓最新几页，由 collect.py 累积成全天。
"""
import json
import os
import random
import re
import time
from datetime import datetime, timedelta

GUBA_LIST_URL = "https://guba.eastmoney.com/list,zssh000001,f_{page}.html"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
CHROME_CANDIDATES = [
    "/usr/bin/google-chrome", "/usr/bin/google-chrome-stable",
    "/usr/bin/chromium", "/usr/bin/chromium-browser", "/usr/bin/chromium.chrome",
    "/usr/bin/google-chrome-beta",
]
LAUNCH_ARGS = [
    "--no-sandbox", "--disable-gpu",
    "--disable-blink-features=AutomationControlled",
    "--disable-dev-shm-usage",
]
# 匿名会话可用页数上限（第 6 页起被风控，返回空列表 / 滑块验证）
MAX_ANON_PAGES = 5

EXTRACT_JS = """
() => {
  const out = [];
  const trs = document.querySelectorAll('table tbody tr');
  trs.forEach(tr => {
    const tds = tr.querySelectorAll(':scope > td');
    if (tds.length < 5) return;
    const cell = i => (tds[i] ? (tds[i].innerText || '').trim() : '');
    const a = tds[2] ? tds[2].querySelector('a') : null;
    let href = '', post_id = '';
    if (a) {
      href = a.href || '';
      const m = href.match(/(\\d+)\\.html/);
      if (m) post_id = m[1];
    }
    out.push({
      read: cell(0), reply: cell(1),
      title: a ? (a.innerText || '').trim() : cell(2),
      href: href, post_id: post_id,
      author: cell(3), time: cell(4),
    });
  });
  return out;
}
"""


def parse_list_time(time_str, now=None):
    """解析东财列表时间：'MM-DD HH:MM'（跨年回退）或 'HH:MM'（当日）"""
    if not time_str:
        return None
    time_str = time_str.strip()
    now = now or datetime.now()
    m = re.search(r"(\d{1,2})-(\d{1,2})\s+(\d{1,2}):(\d{2})", time_str)
    if m:
        month, day, hr, mn = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
        year = now.year
        dt = datetime(year, month, day, hr, mn)
        if dt > now + timedelta(days=1):  # 未来时间 → 上一年
            dt = dt.replace(year=year - 1)
        return dt
    m = re.search(r"(\d{1,2}):(\d{2})", time_str)
    if m:
        hr, mn = int(m.group(1)), int(m.group(2))
        dt = now.replace(hour=hr, minute=mn, second=0, microsecond=0)
        if dt > now + timedelta(minutes=5):  # 未来 → 前一天
            dt -= timedelta(days=1)
        return dt
    return None


def parse_number(s):
    """解析 '1.2万' / '3456' / '--' 为 int"""
    if s is None:
        return 0
    s = str(s).strip().replace(",", "")
    if s in ("--", "", "-", "None"):
        return 0
    m = re.match(r"([\d.]+)\s*(万|亿|k|K)?", s)
    if not m:
        return 0
    num = float(m.group(1))
    unit = m.group(2)
    if unit in ("万",):
        num *= 10000
    elif unit in ("亿",):
        num *= 100000000
    elif unit in ("k", "K"):
        num *= 1000
    return int(num)


def _find_chrome():
    for c in CHROME_CANDIDATES:
        if os.path.exists(c):
            return c
    return None


def _safe_url(page):
    try:
        return str(page.url)[:90]
    except Exception:
        return "?"


def _safe_title(page):
    try:
        return str(page.title())[:40]
    except Exception:
        return "?"


def _load_page(page, url, rounds=2, attempts=2):
    """加载单页并提取行；失败返回 []（绝不抛异常）。
    注意：不使用 page.wait_for_selector —— Playwright 1.63 超时转写错误时
    存在 'str' object is not callable 的内部 TypeError bug，改为 evaluate 轮询。"""
    for round_i in range(rounds):
        for attempt in range(attempts):
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=45000)
            except Exception as e:
                print(f"    [诊断] goto失败 {type(e).__name__}: {str(e)[:80]} url={_safe_url(page)!r}")
                time.sleep(5 + random.random() * 5)
                continue
            rows = None
            for _ in range(20):  # 轮询最多 ~20s 等表格渲染
                try:
                    rows = page.evaluate(EXTRACT_JS)
                except Exception:
                    rows = None
                if rows:
                    return rows
                time.sleep(1)
            print(f"    [诊断] 页面无表格行，url={_safe_url(page)!r} title={_safe_title(page)!r}")
        if round_i + 1 < rounds:
            print(f"    第 {round_i + 1} 轮失败，退避 20s 后重试")
            time.sleep(20)
    return []


def _launch():
    from playwright.sync_api import sync_playwright
    chrome = _find_chrome()
    if not chrome:
        return None
    p = sync_playwright().start()
    browser = p.chromium.launch(executable_path=chrome, headless=True, args=LAUNCH_ARGS)
    ctx = browser.new_context(user_agent=UA, locale="zh-CN")
    page = ctx.new_page()
    return p, browser, page


def crawl_recent_pages(pages=MAX_ANON_PAGES):
    """抓取最新 pages 页（东财匿名会话最多 5 页）。
    返回 (posts, meta)；posts 附带 _dt 字段（'YYYY-MM-DD HH:MM'）便于归档。"""
    pages = max(1, min(int(pages), MAX_ANON_PAGES))
    now = datetime.now()
    posts, seen = [], set()
    meta = {"pages_requested": pages, "pages_ok": 0, "intercepted": False}
    try:
        env = _launch()
    except Exception as e:
        print(f"[抓取] Playwright 启动失败: {type(e).__name__}: {str(e)[:120]}")
        meta["intercepted"] = True
        return [], meta
    if not env:
        print("[抓取] 未找到系统 Chrome，无法使用 Playwright 通道")
        meta["intercepted"] = True
        return [], meta
    p, browser, page = env
    try:
        for page_no in range(1, pages + 1):
            url = GUBA_LIST_URL.format(page=page_no)
            rows = _load_page(page, url)
            if not rows:
                print(f"[抓取] page {page_no}: 无数据（可能已触发风控/深页限制），停止翻页")
                break
            meta["pages_ok"] = page_no
            page_dts = []
            for r in rows:
                dt = parse_list_time(r.get("time", ""), now)
                if dt is None:
                    continue
                page_dts.append(dt)
                key = r.get("post_id") or (r.get("title", "") + r.get("author", ""))
                if key in seen:
                    continue
                seen.add(key)
                posts.append({
                    "post_id": r.get("post_id", ""), "title": r.get("title", ""),
                    "read_count": r.get("read", ""), "reply_count": r.get("reply", ""),
                    "author": r.get("author", ""), "time": dt.strftime("%m-%d %H:%M"),
                    "href": r.get("href", ""), "source": "eastmoney",
                    "_dt": dt.strftime("%Y-%m-%d %H:%M"),
                })
            print(f"[抓取] page {page_no}: 本页 {len(rows)} 行，累计 {len(posts)} 条，"
                  f"最早 {min(page_dts).strftime('%m-%d %H:%M') if page_dts else '-'}")
            time.sleep(1.2 + random.random() * 1.2)
    except Exception as e:
        print(f"[抓取] 异常中断: {type(e).__name__}: {str(e)[:160]}")
        meta["intercepted"] = True
    finally:
        try:
            browser.close()
        except Exception:
            pass
        try:
            p.stop()
        except Exception:
            pass
    print(f"[抓取] 完成: {len(posts)} 条（page1-{meta['pages_ok']}）")
    return posts, meta


def crawl_window_requests(cutoff, end_dt=None, max_pages=MAX_ANON_PAGES):
    """兼容旧接口：抓最新若干页后按 [cutoff, end_dt] 过滤。
    受东财匿名深页限制，实际最多翻 MAX_ANON_PAGES 页。"""
    pages = max(1, min(int(max_pages or MAX_ANON_PAGES), MAX_ANON_PAGES))
    raw, meta = crawl_recent_pages(pages)
    out = []
    for r in raw:
        dt = datetime.strptime(r["_dt"], "%Y-%m-%d %H:%M")
        if dt < cutoff:
            continue
        if end_dt and dt >= end_dt:  # 次日 00:00 归属次日，不入当日窗口
            continue
        out.append(r)
    meta.update({"window": f"{cutoff:%Y-%m-%d %H:%M}~{(end_dt or datetime.now()):%Y-%m-%d %H:%M}",
                 "pages_limited": True})
    print(f"[抓取] 窗口内 {len(out)} 条 / 抓到 {len(raw)} 条")
    return out, meta


if __name__ == "__main__":
    rows, meta = crawl_recent_pages(MAX_ANON_PAGES)
    print(json.dumps({"rows": len(rows), "meta": meta}, ensure_ascii=False))