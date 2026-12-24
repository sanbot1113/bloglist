#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""抓取 blogs.csv 里的 RSS/Atom，生成静态数据。

只提取：标题、原文链接、发布时间、所属站点。不抓正文。
纯标准库实现，无第三方依赖。

输出：
  data/posts.json  最新文章（按时间倒序）
  data/feeds.json  每个源的健康状态
  data/meta.json   本次运行汇总
  data/state.json  源状态缓存（跨次保留）

用法：
  python scripts/fetch.py                 # 全量
  python scripts/fetch.py --max 10        # 只抓前 10 个源（本地调试）
  python scripts/fetch.py --workers 16
"""

import argparse
import csv
import gzip
import hashlib
import html
import json
import os
import re
import socket
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CSV_PATH = os.path.join(ROOT, "blogs.csv")
DATA_DIR = os.path.join(ROOT, "data")

MAX_PER_SOURCE = 20         # 每个源保留最近几篇
MAX_POSTS = 5000            # 全局条数上限
KEEP_DAYS = 540             # 只保留近 N 天的文章
STATIC_POSTS = 15           # 首页静态预渲染条数（与页面每页条数一致）
SITE_URL = "https://bloglist.cn"
TIMEOUT = 12                # 单次请求超时（秒）
MAX_ATTEMPTS = 4            # 每个源最多尝试几个 URL，避免死站拖慢整体
DEFAULT_WORKERS = 12
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0 Safari/537.36")

FEED_HINT_TYPES = ("application/rss+xml", "application/atom+xml",
                   "application/rdf+xml", "application/xml", "text/xml")
COMMON_PATHS = ("/feed", "/rss.xml", "/atom.xml", "/index.xml")


def log(msg):
    print(msg, flush=True)


def now_utc():
    return datetime.now(timezone.utc)


def iso(dt):
    if not dt:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def decode_body(raw, headers):
    """按响应头 / XML 声明 / meta 猜测编码，中文站点常见 GBK。"""
    charset = None
    ctype = headers.get("Content-Type", "") if headers else ""
    m = re.search(r"charset=([\w\-]+)", ctype, re.I)
    if m:
        charset = m.group(1).lower()
    if not charset:
        head = raw[:2048]
        m = re.search(rb'encoding=["\']([\w\-]+)', head)
        if m:
            charset = m.group(1).decode("ascii", "ignore").lower()
    if not charset:
        m = re.search(rb'charset=["\']?([\w\-]+)', raw[:4096], re.I)
        if m:
            charset = m.group(1).decode("ascii", "ignore").lower()
    if charset in ("gb2312", "gbk", "gb18030"):
        charset = "gb18030"
    if not charset:
        charset = "utf-8"
    try:
        return raw.decode(charset, "replace")
    except LookupError:
        return raw.decode("utf-8", "replace")


def http_get(url, timeout=TIMEOUT):
    if not url.lower().startswith(("http://", "https://")):
        raise ValueError("非法 URL: " + url)
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, text/html;q=0.9, */*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Accept-Encoding": "gzip",
    })
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        raw = resp.read()
        if resp.headers.get("Content-Encoding", "").lower() == "gzip":
            raw = gzip.decompress(raw)
        return resp.geturl(), decode_body(raw, resp.headers)


def localname(tag):
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def text_of(el):
    if el is None:
        return ""
    return "".join(el.itertext())


def clean_text(s, limit=300):
    s = html.unescape(s or "")
    s = re.sub(r"<[^>]+>", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > limit:
        s = s[:limit].rstrip() + "…"
    return s


def parse_date(s):
    s = (s or "").strip()
    if not s:
        return None
    try:
        dt = parsedate_to_datetime(s)
        if dt is not None:
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        pass
    s2 = s.replace("Z", "+00:00")
    for fmt in (None, "%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S", "%Y-%m-%d", "%Y/%m/%d"):
        try:
            dt = datetime.fromisoformat(s2) if fmt is None else datetime.strptime(s2, fmt)
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except Exception:
            continue
    m = re.search(r"(20\d{2})[-/年](\d{1,2})[-/月](\d{1,2})", s)
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=timezone.utc)
        except Exception:
            return None
    return None


def find_link(el, base):
    """取 entry/item 里的原文链接：优先 rel=alternate 的 <link>，其次 <link> 文本。"""
    candidates = []
    for child in el:
        if localname(child.tag) != "link":
            continue
        rel = (child.get("rel") or "alternate").lower()
        href = child.get("href")
        if href:
            candidates.append((0 if rel == "alternate" else 1, href))
        elif child.text and child.text.strip():
            candidates.append((2, child.text.strip()))
    if not candidates:
        for name in ("guid", "id"):
            for child in el:
                if localname(child.tag) == name and child.text and child.text.strip():
                    t = child.text.strip()
                    if t.startswith(("http://", "https://")):
                        candidates.append((3, t))
    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0])
    return urllib.parse.urljoin(base, candidates[0][1])


def parse_feed(xml_text, base_url):
    """解析 RSS2.0 / RDF / Atom，返回 (feed_title, [entries])。"""
    xml_text = xml_text.lstrip("\ufeff \t\r\n")
    root = ET.fromstring(xml_text)
    rname = localname(root.tag)
    entries = []
    feed_title = ""

    if rname == "feed":  # Atom
        for child in root:
            if localname(child.tag) == "title":
                feed_title = clean_text(text_of(child), 120)
                break
        for entry in root:
            if localname(entry.tag) != "entry":
                continue
            title = ""
            published = None
            for child in entry:
                n = localname(child.tag)
                if n == "title":
                    title = clean_text(text_of(child))
                elif n in ("published", "updated", "created") and published is None:
                    published = parse_date(text_of(child))
            link = find_link(entry, base_url)
            if title and link:
                entries.append({"title": title, "url": link, "published": published})
        return feed_title, entries

    # RSS / RDF
    channel = None
    for child in root:
        if localname(child.tag) == "channel":
            channel = child
            break
    if channel is not None:
        for child in channel:
            if localname(child.tag) == "title":
                feed_title = clean_text(text_of(child), 120)
                break
        items = [c for c in channel if localname(c.tag) == "item"]
    else:
        items = [c for c in root if localname(c.tag) == "item"]

    for item in items:
        title = ""
        published = None
        for child in item:
            n = localname(child.tag)
            if n == "title":
                title = clean_text(text_of(child))
            elif n == "pubdate" or n == "date":
                if published is None:
                    published = parse_date(text_of(child))
            elif n in ("published", "updated") and published is None:
                published = parse_date(text_of(child))
        link = find_link(item, base_url)
        if title and link:
            entries.append({"title": title, "url": link, "published": published})
    return feed_title, entries


def discover_feed(site_url):
    """从站点 HTML 里找 <link rel=alternate> 的订阅地址。"""
    try:
        final_url, body = http_get(site_url, timeout=TIMEOUT)
    except Exception:
        return None
    head = body[:200000]
    for m in re.finditer(r"<link\b[^>]*>", head, re.I):
        tag = m.group(0)
        if not re.search(r'rel\s*=\s*["\']?alternate', tag, re.I):
            continue
        tm = re.search(r'type\s*=\s*["\']([^"\']+)', tag, re.I)
        if not tm or tm.group(1).strip().lower() not in FEED_HINT_TYPES:
            continue
        hm = re.search(r'href\s*=\s*["\']([^"\']+)', tag, re.I)
        if hm:
            return urllib.parse.urljoin(final_url, html.unescape(hm.group(1)))
    return None


def slugify(site):
    host = urllib.parse.urlparse(site if "://" in site else "https://" + site).netloc.lower()
    host = re.sub(r"^www\.", "", host)
    host = re.sub(r"[^a-z0-9]+", "-", host).strip("-")
    return host or hashlib.sha1(site.encode()).hexdigest()[:8]


def load_sources():
    sources = []
    seen = set()
    with open(CSV_PATH, encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            name = (row.get("name") or "").strip()
            site = (row.get("site") or "").strip()
            feed = (row.get("feed") or "").strip()
            if not name or not (site or feed):
                continue
            # enabled 列已废弃：不再标记源是否可用，需要停用直接删行即可
            key = (site or feed).rstrip("/").lower()
            if key in seen:
                continue
            seen.add(key)
            sources.append({"name": name, "site": site or feed, "feed": feed,
                            "slug": slugify(site or feed)})
    # slug 冲突时加后缀
    used = {}
    for s in sources:
        n = used.get(s["slug"], 0)
        used[s["slug"]] = n + 1
        if n:
            s["slug"] = "%s-%d" % (s["slug"], n + 1)
    return sources


def fetch_source(src, state):
    """抓一个源。返回 (status, entries, discovered_feed, error)。"""
    st = state.get(src["slug"], {})
    tried = []
    candidates = []
    if src["feed"]:
        candidates.append(src["feed"])
    if st.get("found_feed"):
        candidates.append(st["found_feed"])
    errors = []
    attempts = [0]

    def attempt(u):
        if attempts[0] >= MAX_ATTEMPTS:
            raise ValueError("已达到尝试上限")
        attempts[0] += 1
        tried.append(u)
        final_url, body = http_get(u)
        head = body[:2000].lstrip().lower()
        if head.startswith("<!doctype") or head.startswith("<html"):
            raise ValueError("返回 HTML 而不是 feed")
        title, entries = parse_feed(body, final_url)
        return entries

    for u in dict.fromkeys(candidates):
        try:
            entries = attempt(u)
            if entries:
                return "ok", entries, u, None
            errors.append("%s: 解析成功但无条目" % u)
        except Exception as e:
            errors.append("%s: %s" % (u, short_err(e)))

    # 自动发现
    found = None
    if attempts[0] < MAX_ATTEMPTS and src["site"]:
        try:
            found = discover_feed(src["site"])
        except Exception:
            found = None
    if found and found not in tried:
        try:
            entries = attempt(found)
            if entries:
                return "ok", entries, found, None
            errors.append("%s: 发现但无条目" % found)
        except Exception as e:
            errors.append("%s: %s" % (found, short_err(e)))

    # 常见路径兜底
    base = src["site"] or ""
    if base:
        parsed = urllib.parse.urlparse(base)
        origin = "https://%s" % parsed.netloc
        for p in COMMON_PATHS:
            if attempts[0] >= MAX_ATTEMPTS:
                break
            u = origin + p
            if u in tried:
                continue
            try:
                entries = attempt(u)
                if entries:
                    return "ok", entries, u, None
            except Exception:
                continue

    return "fail", [], None, ("；".join(errors[-2:]) or "无可用 feed")[:300]


def short_err(e):
    s = str(e).strip().replace("\n", " ")
    if isinstance(e, urllib.error.HTTPError):
        s = "HTTP %s" % e.code
    elif isinstance(e, (socket.timeout, TimeoutError)):
        s = "超时"
    elif isinstance(e, urllib.error.URLError):
        s = "URLError: %s" % getattr(e, "reason", s)
    elif isinstance(e, ET.ParseError):
        s = "XML 解析失败: %s" % s
    return s[:160]


def post_id(slug, url):
    return hashlib.sha1((slug + "|" + url).encode("utf-8")).hexdigest()[:12]


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


STATIC_START = "<!-- STATIC_POSTS_START -->"
STATIC_END = "<!-- STATIC_POSTS_END -->"


def esc_html(s):
    return html.escape(str(s or ""), quote=True)


def fmt_date_no(d):
    """目录条目日期：近两年内用两位年份（26/12/24）；越界年份保留四位（如置顶文章的 2048）。"""
    y = d.year
    if 2000 <= y <= datetime.now().year + 1:
        return "%02d/%02d/%02d" % (y % 100, d.month, d.day)
    return "%d/%02d/%02d" % (y, d.month, d.day)


def render_static_posts(posts):
    """输出目录式列表（条目前置日期），与 index.html 里的 JS 渲染保持同一结构。"""
    rows = ['    <ul class="toc">']
    for p in posts[:STATIC_POSTS]:
        pub = p.get("published") or ""
        no = "—"
        if len(pub) >= 10:
            try:
                d = datetime.strptime(pub[:10], "%Y-%m-%d")
                no = fmt_date_no(d)
            except ValueError:
                pass
        rows.append(
            '      <li class="toc-item"><span class="no">%s</span>'
            '<a class="t" href="%s" target="_blank" rel="noopener noreferrer">%s</a>'
            '<span class="dots" aria-hidden="true"></span>'
            '<span class="src">%s</span></li>'
            % (esc_html(no), esc_html(p.get("url")), esc_html(p.get("title")), esc_html(p.get("source")))
        )
    rows.append("    </ul>")
    return "\n".join(rows)


def update_static_posts(posts):
    """把首屏文章静态写进 index.html 标记区，便于不执行 JS 的爬虫抓取。"""
    path = os.path.join(ROOT, "index.html")
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return
    a = text.find(STATIC_START)
    b = text.find(STATIC_END)
    if a < 0 or b <= a:
        return
    block = STATIC_START + "\n" + render_static_posts(posts) + "\n    " + STATIC_END
    new = text[:a] + block + text[b + len(STATIC_END):]
    if new != text:
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(new)
        log("已更新首页静态文章列表")


def write_sitemap(generated_at):
    lastmod = esc_html((generated_at or iso(now_utc()))[:10])
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        '  <url>\n'
        '    <loc>' + SITE_URL + '/</loc>\n'
        '    <lastmod>' + lastmod + '</lastmod>\n'
        '    <changefreq>daily</changefreq>\n'
        '    <priority>1.0</priority>\n'
        '  </url>\n'
        '</urlset>\n'
    )
    with open(os.path.join(ROOT, "sitemap.xml"), "w", encoding="utf-8", newline="\n") as f:
        f.write(xml)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max", type=int, default=0, help="只抓前 N 个源")
    ap.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    args = ap.parse_args()

    started = time.time()
    os.makedirs(DATA_DIR, exist_ok=True)

    sources = load_sources()
    if args.max:
        sources = sources[: args.max]
    log("源数量: %d" % len(sources))

    state = load_json(os.path.join(DATA_DIR, "state.json"), {})
    old_posts = load_json(os.path.join(DATA_DIR, "posts.json"), {}).get("posts", [])
    old_index = {(p.get("source_slug"), p.get("url")): p for p in old_posts}

    results = {}
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futures = {pool.submit(fetch_source, s, state): s for s in sources}
        done = 0
        for fut in as_completed(futures):
            src = futures[fut]
            try:
                status, entries, found_feed, err = fut.result()
            except Exception as e:  # 兜底，任何未预期异常都不影响整体
                status, entries, found_feed, err = "fail", [], None, short_err(e)
            results[src["slug"]] = (status, entries, found_feed, err)
            done += 1
            if done % 10 == 0 or done == len(sources):
                log("进度 %d/%d" % (done, len(sources)))

    now = now_utc()
    cutoff = now - timedelta(days=KEEP_DAYS)
    collected = []
    feed_report = []
    ok_count = 0
    new_count = 0

    for src in sources:
        status, entries, found_feed, err = results.get(src["slug"], ("fail", [], None, "未执行"))
        st = state.setdefault(src["slug"], {})
        st["name"] = src["name"]
        st["site"] = src["site"]
        if found_feed:
            st["found_feed"] = found_feed

        kept = []
        if status == "ok":
            ok_count += 1
            st["last_ok"] = iso(now)
            st["fail_streak"] = 0
            st["last_error"] = None
            entries.sort(key=lambda e: e["published"] or now, reverse=True)
            for e in entries[:MAX_PER_SOURCE]:
                pub = e["published"]
                if pub and pub < cutoff:
                    continue
                pid = post_id(src["slug"], e["url"])
                is_new = (src["slug"], e["url"]) not in old_index
                if is_new:
                    new_count += 1
                kept.append({
                    "id": pid,
                    "title": e["title"],
                    "url": e["url"],
                    "source": src["name"],
                    "source_slug": src["slug"],
                    "site": src["site"],
                    "published": iso(pub),
                    "no_date": pub is None,
                })
        else:
            st["fail_streak"] = int(st.get("fail_streak") or 0) + 1
            st["last_error"] = err
            # 抓取失败：保留上次该源的文章，避免列表整片消失
            for p in old_posts:
                if p.get("source_slug") == src["slug"]:
                    kept.append(p)
            kept = kept[:MAX_PER_SOURCE]

        collected.extend(kept)
        feed_report.append({
            "name": src["name"],
            "site": src["site"],
            "feed": found_feed or src["feed"],
            "slug": src["slug"],
            "ok": status == "ok",
            "last_ok": st.get("last_ok"),
            "fail_streak": st.get("fail_streak", 0),
            "error": st.get("last_error"),
            "count": len(kept),
            "latest": max([p.get("published") or "" for p in kept], default="") or None,
        })

    # 去重 + 排序 + 截断
    uniq = {}
    for p in collected:
        uniq[(p["source_slug"], p["url"])] = p
    posts = list(uniq.values())
    posts.sort(key=lambda p: (p.get("published") or "", p.get("title") or ""), reverse=True)
    posts = posts[:MAX_POSTS]

    save_json(os.path.join(DATA_DIR, "posts.json"), {
        "generated_at": iso(now),
        "count": len(posts),
        "posts": posts,
    })
    feed_report.sort(key=lambda f: (not f["ok"], f["name"].lower()))
    save_json(os.path.join(DATA_DIR, "feeds.json"), {
        "generated_at": iso(now),
        "count": len(feed_report),
        "sources": feed_report,
    })
    save_json(os.path.join(DATA_DIR, "meta.json"), {
        "generated_at": iso(now),
        "sources": len(sources),
        "ok": ok_count,
        "fail": len(sources) - ok_count,
        "posts": len(posts),
        "new_posts": new_count,
        "duration_sec": round(time.time() - started, 1),
        "per_source": MAX_PER_SOURCE,
        "keep_days": KEEP_DAYS,
        "errors": [{"name": f["name"], "site": f["site"], "error": f["error"]}
                   for f in feed_report if not f["ok"]][:60],
    })
    state[".meta"] = {"last_run": iso(now)}
    save_json(os.path.join(DATA_DIR, "state.json"), state)

    if not args.max:
        update_static_posts(posts)
        write_sitemap(iso(now))

    log("完成：源 %d，成功 %d，失败 %d，文章 %d（新增 %d），耗时 %.1fs" % (
        len(sources), ok_count, len(sources) - ok_count, len(posts), new_count,
        time.time() - started))


if __name__ == "__main__":
    main()
