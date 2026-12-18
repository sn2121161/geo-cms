# 站点配置 v1

后台把首页、导航、专题和工具共同冻结为一个 src/data/geo/site.json，防止分批更新产生悬空关联。顶层 schemaVersion 为 1。数组顺序即显示顺序。隐藏项、关联到隐藏项的 ID、内部记录及法规预留位不导出。

- nav 含 label、href。站内限既有栏目与目录，外链仅限指定 HTTPS 工具域。
- home 含 kind（articles、topics、tools）、limit（1–100）、pins（按优先顺序列出的 ID）。文章用原文件 ID，不含扩展名。
- topics 含 id、title、description、articles、tools。仅在 Astro 集合中匹配已审、非草稿文章，空专题不展示。
- tools 含 id、title、description、icon、category、url、articles。URL 为 https://tools.oversea-observe.online/ 下具体路径，无查询、凭据和片段。
- 工具站使用出海合规观察品牌，按固定来源返回主站 /tools/，不接受任意跳转参数。主站点击发送 geo_tool_open，工具站返回发送 geo_tool_return，参数仅 tool_id、placement。仅使用已配置的统计通道。
- 示例由 python manage.py site_snapshot --sample 输出。验证时给隔离 Astro 副本配置 demo-1、demo-2、demo-3 三篇合成文章。更改排序、隐藏工具、重新构建，对比首页、专题、详情、工具目录、导航及发现文件。不得把演练配置直接推送至主站。
