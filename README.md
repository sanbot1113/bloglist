# 按文索骥

**独立博客汇总，发现更多有趣的灵魂！**

用CSV维护博客清单，由GitHub Actions定时抓取RSS，生成静态JSON，通过GitHub Pages展示。

只显示**文章标题、站点名称、更新时间**，点击标题直达原文，不抓取正文。

## 添加博客

在 `blogs.csv` 末尾加一行：

```csv
名称,https://example.com,https://example.com/feed,1
```

- `feed` 留空时会自动从站点 `<link rel="alternate">` 和常见路径（`/feed`、`/rss.xml`、`/atom.xml`、`/index.xml`）里发现。
- `enabled` 填 `0` 可临时停用某个源，不删除记录。

:-)
