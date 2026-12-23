# blog-feeds

用一份 CSV 维护博客清单，由 GitHub Actions 定时抓取 RSS，生成静态 JSON，通过 GitHub Pages 展示。

页面只显示**文章标题、站点名称、更新时间**，点击标题直达原文，不抓取正文。

## 结构

```
blogs.csv                  博客清单（name, site, feed, tags, enabled）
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
名称,https://example.com,https://example.com/feed,标签1; 标签2,1
```

- `feed` 留空时会自动从站点 `<link rel="alternate">` 和常见路径（`/feed`、`/rss.xml`、`/atom.xml`、`/index.xml`）里发现。
- `tags` 用分号分隔，页面上可点击筛选。
- `enabled` 填 `0` 可临时停用某个源，不删除记录。

## 抓取与发布

- 每 6 小时自动抓取一次（UTC `0 */6`，北京时间 02/08/14/20 点），也可以在 Actions 页面手动 `Run workflow`。
- 抓取结果落在 `data/`，由 workflow 自动提交回仓库；`[skip ci]` 避免循环触发。
- 某个源抓取失败不会影响其它源，也不删除它已有的文章，状态会标红显示在页面侧栏。
- 每源保留最近 5 篇、近 540 天，全局上限 4000 条。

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
