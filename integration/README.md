# Geo 公开内容契约 v1

本期只在隔离库验证。接收仓库为 sn2121161/geo。工作流模板放入该仓库的 .github/workflows/geo-content-check.yml 后才生效。它不使用生产环境、发布凭据或部署任务。验证前先核对 main 与本地内容树，禁止覆盖其他开发者的改动。

- 文章写入 src/content/articles/{slug}.md。slug 保留大小写和目录，栏目映射 cases、guides、checklists。修订只导出 date 和 summary，问答只导出 q、a，来源只导出 name、url。顶层字段见 cms/contract.py 的 FIELDS。
- 素材仅写 public/images 下的 WebP。内部原图、审阅意见、人员、证据卡和数据库标识不进入文件。先核对源文件和素材摘要，再建立批次。
- 合成样例运行 python manage.py demo_content。通过界面选择已批准修订，对照批次展开的 Markdown。测试覆盖两篇组合、单篇、跨栏目拒绝、未发链接拦截、旧版本冲突和回执去重。
- 生产前必须先清理或经人工批准修订所有失效链接。完整检查依次执行 npm ci、npm run build、npm run check:publish 和 python scripts/verify-build.py。比较导出前后 dist 全树以及迁移清单。报告只留在私有目录。
- cms/github.py 使用注入式仓库请求接口，GET 缺失文件或分支返回 None，其余错误必须中止。当前没有向运行进程提供生产传输器。真正启用前必须分离合成批次、接入受限身份、持久化真实 PR 编号与 SHA、核验生产回执，并单独确认切换。
