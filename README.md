# 出海合规观察 · 内容运营中心

[![CMS checks](https://github.com/sn2121161/geo-cms/actions/workflows/check.yml/badge.svg)](https://github.com/sn2121161/geo-cms/actions/workflows/check.yml)

[geo 静态站点](https://github.com/sn2121161/geo) 的独立 Wagtail 后台。第一期提供中文工作台、两步登录、栏目审核演练、安全审计和设备恢复。尚未接入真实稿件、GitHub 写入或生产发布。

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
