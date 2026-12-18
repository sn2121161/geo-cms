# 出海合规观察 · 内容运营中心

[![CMS checks](https://github.com/sn2121161/geo-cms/actions/workflows/check.yml/badge.svg)](https://github.com/sn2121161/geo-cms/actions/workflows/check.yml)

[geo 静态站点](https://github.com/sn2121161/geo) 的独立 Wagtail 后台。第六期为隔离演练版，提供 Markdown 与可视化编辑、Wagtail 修订、事实卡、专题、审核、日历和模拟发布。主站继续使用原流程。后台不持有 GitHub 写入凭据。

## 本机演示

使用 Python 3.12 和 Docker Compose v2 以上版本。在独立环境执行以下命令。初始化只写入一次本地 .env，保管好文件，切勿提交。

```sh
python -m pip install -r requirements.txt
python init_local.py
docker compose build
docker compose run --rm web python manage.py migrate
docker compose run --rm web python manage.py createsuperuser
docker compose up -d
```

打开 [本机工作台](http://127.0.0.1:8186/)，输入密码，用身份验证器扫码并输入当前六位动态码。模拟审核只记录事件。Wagtail 原生后台和审计仅管理员可进入。开发默认关闭其他人员登录。隔离演练时设置 CMS_ALLOW_TEAM=1，使用审核员组和 Grant 指定栏目。编辑无审核权限。

```sh
docker compose run --rm web python manage.py test cms
docker compose stats --no-stream
docker compose stop
```

无 Docker 时可在上述独立环境完成初始化后运行以下命令。此路径使用独立 SQLite 数据库，限本机单人演示。

```sh
set -a
. ./.env
set +a
python manage.py migrate
python manage.py collectstatic --noinput
python manage.py createsuperuser
python manage.py runserver 127.0.0.1:8186 --noreload
```

## 维护与恢复

- 核实账号本人后，在受控终端执行 `python manage.py reset_device USERNAME`，再用 `python manage.py changepassword USERNAME` 设置新密码。旧密码、会话、待验证挑战及设备失效。下次登录重绑。容器内命令加前缀 `docker compose exec web`。
- 每日执行 `python manage.py prune_security` 清理过期登录计数、会话和满 30 天的事件。生产调度、容器日志到期策略尚未启用。
- 应用异常先停止 web，保留数据库和媒体卷，核对迁移兼容性再恢复已验证镜像。禁止删除卷或直接降级数据库。CI 只用临时空库演练恢复。真实数据仅按管理员单次指令备份或恢复。
- 生产前另行配置 CMS_LOCAL=0、CMS_HOST、独立 CMS_SECRET、CMS_OTP_KEY、POSTGRES_PASSWORD 和 PGHOST。必须由受控 HTTPS 代理覆盖 X-Forwarded-Proto，阻断直接访问，限制入口 IP、请求大小和频率。密钥与数据库分别保管。当前 Compose 仅供开发验证，部署前应拆分数据库维护与业务账号。

## 跨仓边界

后续按 [内容集合](https://github.com/sn2121161/geo/blob/main/src/content.config.ts) 和 [内容规范](https://github.com/sn2121161/geo/blob/main/CONTENT_STANDARDS.md) 另行验收输出契约。公开分支一经推送即可能被读取。严禁提交运行配置、用户资料、密钥、草稿、批注、数据库、备份、日志或认证二维码。

## 第二期验收

1. 完成上面的初始化与迁移，已有环境先更新依赖。仅在空白本机演示库执行 `python manage.py demo_content`，生成五篇合成稿。容器环境使用 `docker compose exec web` 前缀。
2. 在另一个终端加载同一环境，执行 `python manage.py process_releases --watch`，每 15 秒处理到期批次。停用时中断此命令。无需网络或 GitHub 权限。
3. 查看待审和退回记录，试用源码、可视化、预览和修订对比。修改后重新送审。在已批准列表选一篇即时模拟合并，另两篇组合预约。在月历拖动改期。批次可模拟部署中断、重试和成功回执。
4. 生产文章盘点使用新的私有 SQLite 路径 CMS_SQLITE、媒体路径 CMS_MEDIA、CMS_LOCAL=1，取消 PGHOST，先 migrate，再运行 `python manage.py geo_inventory SOURCE REPORT`。SOURCE 必须为可信的只读导出树。重复执行并比较清单。可用 --compare-to 指向另一份一次性副本，核对重新构建的 dist。禁止向演示库导入真实数据。
5. 发布接口和配套 PR 检查见 [跨仓契约](integration/README.md)。模拟回执不代表生产状态。此版本不执行生产切换。

## 第三期站点编排

管理员登录后进入「站点管理」。拖动或用箭头调整导航和首页顺序，按文章、专题、工具 ID 设置关联与置顶。历史版本可载入后另存。保存草稿与应用到演练站分开，法规项等第四期启用。

本机独立环境先更新依赖和执行迁移，使用含第三期前端的可信 geo 检出目录。下列初始化只需一次，已存在的演练目录不会被覆盖。

```sh
python manage.py prepare_site_demo ../geo
(cd .local/showcase && npm ci)
python manage.py site_demo
```

使用 Node 22.12 以上版本。首次应用配置后访问 [本机演练站](http://127.0.0.1:8193/)。使用 demo-1 至 demo-3 关联三个合成文章，工具路径 check/ 和 record/ 分别对应本机核对表和编号生成器。演练服务将指定工具域映射至 localhost:8194，其他深链需单独准备对应工具。构建失败时保留进程内上一版。停止该命令会同时关闭两个本机端口。

`python manage.py site_snapshot --sample` 查看示例，去掉 --sample 只输出已应用的配置。参阅[跨仓约定](integration/site-v1.md)。本阶段不会自动写入 geo 工作区或调用生产部署。

## 第四期法规知识库

在隔离演练库更新迁移后运行 `python manage.py demo_laws`。打开后台 /laws/，按 DEMO-01/2026 检索，查看第七条变更、历史原件和受影响文章。时间轴分别标明公布、生效及各条款适用日期。新版本须人工核实才替换演练站展示，转载许可默认关闭。法规管理与审批暂限管理员，已获栏目授权的编辑及审核员可以检索、核对来源和下载内部原件，关联文章按栏目过滤。

- 使用含第四期路由的 geo 目录建立演练副本。按第三期步骤启动 site_demo。已批准的版本、首页和导航变更会触发本机重建。导出使用 `python manage.py law_snapshot`，字段见 [法规配置契约](integration/laws-v1.md)。
- 原件按 SHA-256 去重，单件默认 16 MB。UTF-8 文本及网页可提取正文，PDF 需要人工附上可检索文本。10 GB 限额按数据库内在线原件的去重字节计算，索引和数据库自身占用另计。下线释放可复用存储，数据库文件未必立即缩小。
- HTTPS 检查默认禁用外部域名。核准后使用 CMS_LAW_HOSTS 设置逗号分隔的精确主机名，单独运行 `python manage.py check_laws --watch`。每日、每周、每月分别按 1、7、30 天轮询。检查不会更新人工核实日。过期回收和检查明细由 prune_security 清理。

## 第五期 · AI 中心与 Mac 领取客户端

更新迁移后，隔离库可按顺序执行 `python manage.py demo_content` 和 `python manage.py demo_jobs`。管理员打开 [AI 中心](http://127.0.0.1:8186/ai/) 查看六步合成成果。此命令使用固定演练输出，不调用供应商。只有在管理员采用编辑正文并送审后才生成新修订，仍需人工审核和单独授权公开。

- 在草稿或退回稿上指派工作流。默认先确认选题，选择稿件所属专题可让本次流程自动进行至待人工审核。可改用单角色、指定执行位置。法规和核查输出留在内部，配图阶段仅提供构图与替代文字建议。
- 角色版本、工具、提示词、模型、限时和单步费用上限随任务固定。智能体只读取本次指派稿件的元数据、正文和前序结果。请先核对可分享范围。离线时排队。一个设备一个任务，全服务器一个 AI 步骤。未知费用、达到上限或租约超时后，先核对供应商记录再决定是否重试。供应商侧须另设硬限额。
- 本仓库提供 Python 3.12 命令行客户端。Mac 在仓库目录使用独立环境执行以下命令。连接其他隔离后台时每条命令附加同一 `--url https://当天授权的主机名`，不用尾斜杠。后台创建设备并选择角色后输入五分钟内有效的配对码。轮换和停用会立即使旧密钥失效。

```sh
./geo-worker login
./geo-worker doctor
./geo-worker start
# 在另一终端查看和请求停止，也可在原终端按 Ctrl+C
./geo-worker status
./geo-worker stop
```

Mac 配对凭据存入系统钥匙串。默认仅用 demo，系统沙箱不可用时停止。Linux 受限执行服务使用专用账户，在独立执行主机运行 `docker build -t geo-step-demo:local worker`，用同一客户端 login 和 start，凭据存入账户私有文件。不要把 Docker 套接字交给 Web 或任务容器。空闲内存不足 1 GiB 时暂停领取。容器断网、非特权、只读，限 1 核、512 MiB、32 个进程及 32 MiB 临时目录。

Codex、Antigravity 和 ZCode 分别保留 codex、agy 和 zcode 工具名。doctor 检查 CLI 路径，安装 CLI 不会开放调用。仓库不附带供应商凭据或联网适配器。启用 `--tools` 中的非演练工具前需要另行提供经过审查的离线适配器、确认费用并设置预算。Mac 只加载 /Library/Application Support/geo-worker 下同名的 root 所有且组及其他人不可写的 .py 文件，沙箱只允许临时工作目录。服务器使用 geo-step-工具名:local 镜像。两端从标准输入读取 stage、context、rules，输出包含 ok、text、tokens、cents 的 JSON。外部智能体也可按[受限接口](integration/jobs-v1.md)交稿。

### 手动备份与隔离恢复

管理员另建独立备份接收端，执行 `./geo-worker login --backup`。该身份可读取整库，须单独保管。没有自动备份。

1. 本人运行 `./geo-worker backup`，或本人明确要求 Codex 代执行时使用 `./geo-worker backup --codex-request`。检查范围、容量、位置后一次确认。
2. 后台入口先在 Mac 运行 `./geo-worker receive`，再由管理员刷新 AI 中心，检查估算并点击确认备份。接收端只等待一份。领取窗口 90 秒。
3. 压缩归档采用 ZIP 存储格式，不另加密，保存在本人专属的 ~/Library/Application Support/geo-worker/backups 下。不要同步、提交或共享。中断时检查 .partial 和后台状态，人工发起新请求。外部密钥由本人另行保管。

使用 `./geo-worker verify --file 文件路径` 复查清单，并与后台保存的整包 SHA-256 比较。只在断网隔离目标使用同版代码和依赖，关闭调度、通知和发布。在空目录解包，恢复 media，SQLite 使用空库导入 database.sql，PostgreSQL 使用同版本或兼容的 pg_restore --exit-on-error 恢复 database.dump 到新库。单独提供密钥，清理登录会话、设备授权和进行中的任务。对照文章版本、专题、法规证据、媒体和发布记录，验证双因素登录与 Markdown 导出。生产恢复、对外连接和切换均需另行授权。

## 第六期 · 运营与通知

在隔离环境执行迁移。已有演示管理员的本机库可运行 `python manage.py demo_operations`，打开[合成仪表盘](http://127.0.0.1:8186/operations/?demo=1)。模拟重试只更新合成投递。重复初始化会重置模拟失败项。[运营概览](http://127.0.0.1:8186/operations/)只向管理员展示非演示采样、报告与渠道配置。[我的通知](http://127.0.0.1:8186/inbox/)按收件人和当前授权过滤。

```sh
python manage.py migrate
python manage.py operations
python manage.py operations --report
```

单次命令默认采样本机资源、检查到期专题和异常投递，不执行发布。使用 --watch 时每五分钟采样资源，其余指定来源每六小时采集。发布仍由独立的 process_releases 优先处理。运营进程不代替发布、法规检查或安全清理命令。非必要时不启动常驻采集。使用 prune_security 按 30 天保留周期清理通知与投递明细，原始访问日志由来源主机另行轮转。

- 通过 --sources 显式选择 host、access、tls、ga4、search。访问日志和 Google 来源可用 --day YYYY-MM-DD 单次补采。默认访问日志取前一天，Google 回查前三天，按来源与日期去重。同日失败保留上次有效值和时间，缺失不补零。GA4 按属性时间，搜索按来源报告日，日志按北京时间，跨来源不相加。
- 采集进程只注入授权范围内的参数。CMS_ACCESS_FILE 指向只读 Apache Combined 日志，按行统计请求、404、5xx 和基于 User-Agent 的爬虫估算。不得将原始日志放入代码目录。CMS_TLS_HOST 指定单个授权的 HTTPS 主机，按实际握手校验证书。CMS_GA4_PROPERTY、CMS_GA4_TOKEN 和 CMS_GSC_SITE、CMS_GSC_TOKEN 分别用于 [GA4 Data API](https://developers.google.com/analytics/devguides/reporting/data/v1/rest/v1beta/properties/runReport) 和 [Search Analytics](https://developers.google.com/webmaster-tools/v1/searchanalytics/query)。使用独立只读访问令牌，续期由外部凭据管理负责。热门稿件只记录匹配文章的编号和浏览量。
- 容量报告按最近 7 或 30 天提供覆盖天数、采样次数、资源极值、来源状态和队列峰值。进程只能看到所在环境的资源，宿主机、容器和数据库卷应分别核对。磁盘低于 5 GiB 预警，3 GiB 为素材、原件及本地演练构建和导入的保留线。内存低于 1 GiB、证书剩余不超过 14 天、法规原件达到 90% 或发布逾期五分钟会触发提醒。
- 后台通知随业务事务写入。待审发给管理员及有栏目权限的审核员，审核结果发修订作者，法规变化发上一版审核人，高影响变更另通知审核组，故障交管理员。未确定负责人时由管理员处理。只发对象编号、固定原因及后台入口，禁止把原文、批注、访问记录或异常正文传给外部渠道。
- 本机模式禁止外发。在另行获准的环境中，管理员按事件勾选渠道，独立发送进程需同时显式使用 --send 和对应的授权开关。邮件需要 CMS_ENABLE_EMAIL=1、CMS_SMTP_HOST、CMS_SMTP_PORT（默认 587）、CMS_SMTP_USER、CMS_SMTP_PASSWORD、CMS_MAIL_FROM，使用 STARTTLS 和收件人已核验地址。飞书需要 CMS_ENABLE_FEISHU=1、CMS_FEISHU_ROUTES，后者为按收件人编号索引、包含 hook 与 secret 的私有 JSON 映射，仅允许本人授权的机器人目标。未授权不配置，凭据不能提交。启用前逐条检查历史待投递项。
- 消息回执表示渠道接受请求。失败项由管理员独立重试，回执未知时先核实是否送达。重试不触发业务操作。停用时先停止发送进程并撤销通道授权。Compose 默认不会挂载外部密钥、日志或启动采集与投递。
