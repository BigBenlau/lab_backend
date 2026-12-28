# CASINO Lab 网站管理系统

CASINO Lab 使用 Python 3.14、FastAPI、Pydantic 和 SQLite 管理实验室成员、校友、论文及网站资源。管理后台使用原生 HTML、CSS 和 JavaScript。管理员保存内容后，官网下次请求即可读取更新。

## 主要功能

- **页面文字**　在网站预览中双击文字，修改实验室简介、院系、导航及各页标题、说明和按钮文案。保存后官网重新加载即可读取。
- **成员与校友**　在同一表单管理照片、唯一身份、毕业或离组年月和简介。支持加粗、列表、链接、即时预览、上传照片和选用本人历史照片。新增成员时可核对并关联已有论文的署名。成员按姓氏排序，官网成员页自动列出关联论文。
- **论文**　维护作者顺序和实际署名，上传、无损压缩或重命名 PDF。官网按入库时间倒序列出全部论文，后台支持文字搜索和标签筛选。
- **资产**　分类查看成员照片、首页合照、一般图片、论文 PDF 和其他文件。图片可批量上传。
- **回收站**　误删的成员、论文、资产及其受管附件可在 30 天内恢复。删除成员时自动解除论文关联并保留作者署名。
- **账号与运维**　支持管理员登录、账号启停、编辑冲突检测、操作记录查询、离线 CSV 导入、缺档检查、可用性告警和每月 1、11、21 日的配套备份。

## 项目结构

| 目录 | 用途 |
|---|---|
| `lab_backend/` | 八个 Python 功能模块，提供只读的公开 API 和需登录的管理 API |
| `admin_frontend/admin/` | 后台登录、工作台和各项管理表单 |
| `public_frontend/` | 本仓库内的英文官网 |
| `personal_frontend/` | `www.ye.wang` 静态个人网站，内容由页面文件维护 |
| `deploy/` | Docker Compose、Nginx、证书和定期备份命令 |
| `scripts/` | 媒体转换、内容初始化、契约同步和维护工具 |
| `secrets/` | 主机私有配置、已安装的排程脚本和证书 |
| `maintenance/` | 升级回退资料、旧脚本和定时任务的手动备份 |
| `versions/` | 定期及手动生成的整站备份 |

后三个目录由部署主机管理，保存在项目根目录内，排除于 Git 和 Docker 构建之外。已有主机按[操作手册](docs/OPERATIONS.md#host-files)预览和迁移。

三个常驻容器分别为 `gateway`、`public-api` 和 `admin-api`。共用 Nginx 按域名分开实验室官网和个人站，HTTP 80 转到 HTTPS 443，管理入口使用 27182。管理来源由云防火墙限制。两个 API 使用独立内网和数据权限，均不发布主机端口。Python 和媒体工具运行于容器内。

活动期间可[临时接入 DF3 计分台](docs/OPERATIONS.md#df3)。原网关在 21425 提供网页、API 和 WebSocket，沿用网站证书和续期任务。DF3 的应用和数据库独立维护，只有网关加入其内部网络。

同一 Docker 数据卷保存两份 SQLite 数据库和网站文件。`content.db` 管理三张内容表，`admin.db` 管理账号与操作记录。公开 API 提供 4 个 GET，管理和登录共有 19 个操作模板。30 位成员和 300 篇论文是性能规划基准，实际记录数可以超过该规模。

初始化只建立空库，首位管理员由离线命令创建。首次内容可用 `seed` 预览后导入，原始数据和图片不打包进镜像。运行时固定设置位于 `public/site.json`，图片和 PDF 位于 `public/assets/`。网关只读挂载公开目录，重建网站不会覆盖已录入内容。

## 文档

- [架构与安全](ARCHITECTURE.md) · [部署与维护](docs/OPERATIONS.md)
- [管理接口](docs/API.md) · [官网对接](docs/PUBLIC_API.md) · [SQLite 字段与关联](docs/DATABASE.md)
- [Public OpenAPI](docs/public-openapi.json) · [Admin OpenAPI](docs/admin-openapi.json)
