# 按文索骥

**独立博客汇总，按文索骥，发现更多有趣的灵魂！**

用CSV维护博客清单，由GitHub Actions定时抓取RSS，生成静态JSON，通过GitHub Pages展示。

只显示**文章标题、站点名称、更新时间**，点击标题直达原文，不抓取正文。

## 结构

```
blogs.csv                  博客清单（name, site, feed, enabled）
scripts/fetch.py           抓取脚本（纯标准库，无第三方依赖）
data/posts.json            最新文章，按发布时间倒序
data/feeds.json            每个源的健康状态
data/meta.json             本次运行汇总（源数、成功/失败、耗时）
data/state.json            源状态缓存，用于失败降级
index.html                 展示页（单文件，原生 JS）
.github/workflows/update.yml  定时抓取并提交数据
```

## 添加博客

在 `blogs.csv` 末尾加一行：

```csv
名称,https://example.com,https://example.com/feed,1
```

- `feed` 留空时会自动从站点 `<link rel="alternate">` 和常见路径（`/feed`、`/rss.xml`、`/atom.xml`、`/index.xml`）里发现。
- `enabled` 填 `0` 可临时停用某个源，不删除记录。

## 抓取与发布

- 每 4 小时自动抓取一次（UTC `0 */4`，北京时间 00/04/08/12/16/20 点）。
- 某个源抓取失败不会影响其它源，也不删除它已有的文章，状态记录在 `data/feeds.json` 与 `data/meta.json`。
- 每源保留最近 20 篇，全局最多 5000 条。

## 页面

GitHub Pages 从 `main` 分支根目录发布，访问 `https://xtod.github.io/blog-feeds/`。

本地预览（`file://` 打开读不到 JSON，需要起一个静态服务）：

```bash
cd blog-feeds
python -m http.server 8000
# 打开 http://localhost:8000
```

## 本地手动抓取

```bash
python scripts/fetch.py              # 全量
python scripts/fetch.py --max 10     # 只抓前 10 个源
python scripts/fetch.py --workers 16 # 并发数
```
