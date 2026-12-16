# API v1 与后台对接

[公开契约 7.1.0](public-openapi.json)和[管理契约 8.0.0](admin-openapi.json)共用 `/api/v1` 前缀。业务字段见[数据字典](DATABASE.md)，官网对接见[公开 API](PUBLIC_API.md)。

| 入口 | 方法与路径组合 | 路径模板 | 展开内容资源后 |
|---|---:|---:|---:|
| public | 4 | 4 | 4 |
| admin/auth | 16 | 13 | 24 |
| 合计 | 20 | 17 | 28 |

第三列计数去除方法差异。最后一列只展开内容增删改查的 `{resource}`，不按 ID、媒体类别或请求编码重复计数。内网探测 `/healthz`、`/readyz` 及官网静态文件不计入业务接口。

每次请求读取 SQLite，保存后立即公开。响应禁用缓存。业务 JSON 严格区分大小写、类型、null、空字符串和空数组，拒绝额外字段、重复键及非有限数字。普通请求体和上传中的业务 JSON 各限 256 KiB，单条业务数据限 252 KiB。ID 长度 1–200，以英文字母或数字开头，其余可用英文字母、数字、下划线和连字符。

## 官网的 4 个 GET

Docker 内网地址为 `http://lab-public-api:8000`，浏览器通过同源网关访问。无需登录，无请求体、查询参数或额外包装。

| 方法与路径 | 输入 | 成功输出 |
|---|---|---|
| GET /api/v1/public/home | 无 | {assets:Asset[],recentPublications:PublicationSummary[],counts:{publications:number}} |
| GET /api/v1/public/people | 无 | PersonSummary[] |
| GET /api/v1/public/people/{person_id} | 成员 ID | {person:PublicPerson,publications:PublicPublication[]} |
| GET /api/v1/public/publications | 无 | PublicPublication[] |

首页接口返回合照和入库倒序前三篇摘要。当前官网首页展示合照。成员按姓、名、ID 排序。个人论文仅按作者的 `personId` 反查，成员不存在返回 404。`pdfPath` 由官网 Nginx 从同源 `/assets/` 提供。管理员专用预览和回收站不可通过官网访问。

## 管理与登录的 16 个操作模板

正式网关使用 HTTPS 27182，显式 HTTP 测试使用 27181。两个 Python API 均不发布主机端口。管理页和接口同源，管理入口的来源 IP 由云防火墙限制。[部署与维护](OPERATIONS.md)

| 方法与路径 | 输入 | 成功输出 | 后台入口 |
|---|---|---|---|
| POST /api/v1/auth/login | {login,password} | 200 {user,csrf,expiresIn} 和 Cookie | 登录 |
| GET /api/v1/auth/session | 无 | 200 {user,csrf,expiresIn} | 恢复和核对登录状态 |
| POST /api/v1/auth/logout | 无请求体 | 200 {ok:true} | 退出 |
| POST /api/v1/auth/password | {currentPassword,newPassword} | 200 {ok:true,signInRequired:true} | 账号与密码 |
| GET /api/v1/admin/schema | 无 | 200 {assets,people,publications}，各为 JSON Schema | 表单规则 |
| GET /api/v1/admin/references | 无 | 200 {assets,people,publications}，各为 [{id,label}] | 关联论文及操作对象 |
| GET /api/v1/admin/content/{resource} | resource | 200 {items:ListedRecord[]} | 成员、论文、资产 |
| POST /api/v1/admin/content/{resource} | resource 和新增表单 | 201 ContentRecord | 新增、上传、恢复到新记录 |
| PUT /api/v1/admin/content/{resource}/{record_id} | resource、ID 和编辑表单 | 200 ContentRecord | 编辑、替换、改名、恢复 |
| DELETE /api/v1/admin/content/{resource}/{record_id} | resource、ID、查询参数 version | 200 {ok:true} | 删除 |
| GET /api/v1/admin/trash | offset 默认 0，limit 默认 25，范围 1–100 | 200 {items:TrashItem[],total,offset} | 回收站 |
| GET /api/v1/admin/media/{kind}/{id} | kind 和记录或回收站 ID | 200 图片或 PDF 二进制 | 预览、下载 |
| GET /api/v1/admin/users | 无 | 200 {items:UserInfo[]} | 管理员账号 |
| POST /api/v1/admin/users | {displayName,login,password} | 201 UserInfo | 新增管理员 |
| PATCH /api/v1/admin/users/{user_id} | 用户 ID 和 {active,version} | 200 UserInfo | 启用、停用 |
| GET /api/v1/admin/audit | offset、limit、actor、action、start、end 均可选 | 200 {items,total,offset,warnings} | 工作台、操作记录 |

### 会话与账号

除登录外均需要有效 Cookie。所有写操作，包括登录，要求 `Origin` 与部署协议及实际 Host 含端口完全一致。登录后的写操作还需 `X-CSRF-Token`，取自登录或会话响应的 `csrf`。忽略转发的 Host、协议和 IP。使用 `credentials: 'same-origin'`，由浏览器管理 Cookie。

正式 Cookie 为 `__Host-lab_session`，启用 Secure、HttpOnly、SameSite=Strict、Path=/。HTTP 测试用 `lab_session_http_test`，本地开发用 `lab_session_dev`，均无 Secure。会话固定八小时，`expiresIn` 是剩余秒数，读取不会延期。退出、到期或管理进程重启后需重新登录。修改密码、实际改变账号状态会撤销该账号的全部会话。重复设置相同状态不改版本，不撤销会话。最后一名有效管理员不可停用。

- `login` 为 3–80 个字符，小写英文字母或数字开头，其余可加点、下划线、连字符。`displayName` 为 1–500 个字符，不能全为空白。
- 登录密码与当前密码允许 1–128 个字符。新密码要求 8–128 个字符，大写字母、小写字母、十进制数字、符号四类至少三类。拒绝已列出的常见弱密码及与账号相同的值。账号连续失败 6 次后，在本次 10 分钟窗口结束前返回 429。网关还按来源限制登录频率。
- `UserInfo` 只含 `{id,displayName,login,role,active,version,createdAt}`，role 固定 admin。首位管理员由离线命令创建。网页新增账号初始启用，版本为 1，不能指定 ID 或角色。密码只保存 Argon2id 加盐哈希。

### 业务表单和并发修改

`resource` 只接受 `people`、`publications`、`assets`。`ContentRecord` 包含 `{data,version,created,updated}`，两个时间戳均为 `{at,by}`。`ListedRecord` 另含 `fileSize`，以字节为单位，无可读本地文件时为 null。新增和修改成功后有本地文件时返回 `X-File-Size` 响应头。

普通表单使用 `application/json`。新增时 version 可省略或为 null，ID 由管理页生成。编辑传完整业务数据和当前正整数 version，省略选填项会重置为默认值。删除只带查询参数 version。版本过期返回 409。数据库仅保留当前内容，成功修改后版本加一。ID、创建时间和论文入库顺序不变。

```json
{"data":{"id":"example","familyName":"Chen","givenName":"Alex","englishName":null,"memberships":[{"role":"masters_student","isCurrent":false}],"alumniSince":"2026-06"},"version":null}
```

成员响应里的 `name` 和 `publicationIds` 只读，不得写回。身份为七个固定值，旧 faculty 读取为 professor，保存后更新。旧自定义身份仅可原样保留。只有身份非空且全部为过去身份才可填写 `alumniSince`，格式 YYYY-MM。调整身份涉及清空日期时，管理页要求确认。作者署名独立保存，只有 `authors[].personId` 建立关联。删除被引用的成员或指定不存在的成员会返回 422。

### 成员简介与照片

管理页 `#/people` 通过 `GET /api/v1/admin/content/people` 读取成员，编辑时读取 `references` 和 `assets` 列表。简介 `bioMarkdown` 和照片 `portrait` 与其他成员资料一起保存，新增用 POST，修改用 `PUT /api/v1/admin/content/people/{id}` 并带原版本。选用已有图片时去掉仅属于资产的 `metadata.purpose`。上传新照片或恢复旧照片使用下方的单文件表单。

单人 JSON 文件只在浏览器中读取，不直接传到服务端。已有站内图片可在管理入口的 `/assets/` 路径预览，先验证会话。该静态路径和内部鉴权请求不增加 API 操作模板。

### 论文预填和重复提醒

管理页编辑论文时读取 `GET /api/v1/admin/content/people` 与 `GET /api/v1/admin/content/publications`。浏览器按成员姓名、英文名配姓和过往已关联署名提示候选，管理员选定后才提交 `personId`。预填和初步查重不会上传 PDF。

仅当论文新增或编辑带新 PDF 时，服务器比较本地论文文件、规范化标题、DOI 和 arXiv 编号。编辑时排除本条记录的标题和来源，重新上传本条记录的相同 PDF 仍会提醒。首次发现重复返回 `409`，错误码为 `pdf_duplicate`，`detail` 说明原因和已有论文。此时未提交文件及记录。管理员可返回修改，或核对后用相同表单与文件附加 `confirmDuplicate=true` 重试一次。不得自动确认或保存为默认选项。重试仍需通过权限、安全、版本及文件名检查。

### 上传、改名及恢复

内容 POST、PUT 也接受 `multipart/form-data`，整体最多 11 MiB。用 FormData 让浏览器生成 boundary。每个字段最多出现一次，除 payload 外至少提供一个操作字段。

| 字段 | 规则 |
|---|---|
| payload | 必填，上述 JSON 的字符串。上传或恢复资产时可以省略 data.url |
| file | 单个非空文件，原件最多 10 MiB。和 restoreId 互斥 |
| restoreId | 回收站项目的 32 位小写十六进制 ID |
| pdfName | 仅限论文，手动保存名。编辑时单独传入表示改名。支持省略 .pdf 后缀 |
| confirmDuplicate | 可选字符串 `true`，仅用于确认重复后再次上传论文 PDF，必须带 file |

```js
const form = new FormData()
form.set('payload', JSON.stringify({
  data: {id:'paper-1', title:'Example Paper', year:2026, venue:{shortName:'CCS'},
         authors:[{name:'A. Chen', personId:'example'}, {name:'External', personId:null}]},
  version:null
}))
form.set('file', selectedPdf)
const response = await fetch('/api/v1/admin/content/publications', {
  method:'POST', body:form, credentials:'same-origin', headers:{'X-CSRF-Token':csrf}
})
```

- 成员只接受图片，论文只接受 PDF，资产可接受图片或非论文 PDF。首页合照必须是图片。批量图片由管理页逐项提交，最多 10 张，各自独立成功或重试。
- 新增及编辑会逐条检查引用。JSON 复用本地文件、改名和回收站恢复都核对用途、文件后缀及文件头。类型不符返回 422 `file_type`，本地引用缺失或不可读返回 422 `file_missing`。外链不下载，照片和合照拒绝明确以 `.pdf` 结尾的外部地址。
- 成员的个人链接可以引用站内图片或 PDF。保存时逐项核对已有文件，与本次上传的头像分开检查。错误响应中的 `fields` 保留原链接序号，从 0 开始。例如 `[["links",1,"url"]]` 指向第二条个人链接的网址。
- 姓、名、链接名称、论文标题和每位作者的署名均不可只含空白。管理 API、CSV 新增和首次内容转换共用此规则。
- JPG、JPEG、PNG、WebP 和受限静态 SVG 转为 WebP。单图最多 2500 万像素，头像最长边 1200，其他图片最长边 3200。管理媒体 API 只按 ID 读本地文件，不请求外链。
- 论文上传省略 pdfName 时按 `年份_会议简称_标题前四个英文或数字词.pdf` 生成，缺简称用论文类型，无有效标题词用 Paper。重名顺延 `_1`、`_2`。手动名称主体限 1–190 个英文字母、数字、下划线、连字符或点，禁止首尾点及连续点。手动重名返回 409 和 suggestion，确认后重新提交。普通编辑请带回原有 pdfPath，设为 null 移除。成员照片同理使用 portrait。
- `TrashItem` 包含 `{id,kind,name,size,expiresAt}`。其中 kind 是 portraits、groups、images、papers 或 documents。预览接口的路径参数 kind 则是 people、publications、assets 或 trash，ID 对应各自来源。PDF 与旧 SVG 以附件提供。回收站按到期时间倒序，只显示未过期的文件。恢复时提交至目标内容接口，成功后消耗该项目。回收站不恢复数据库记录。

### 操作记录和报错

`warnings` 中的容量提示按全部记录计算。操作记录解码达到 24 MiB 或累计达到 100,000 条时，工作台和操作记录页均会提示。筛选条件只影响 `total` 和 `items`。

`offset` 是非负整数。操作记录的 `limit` 默认 100，范围 1–200。actor 为操作者 ID，action 为操作代码，按值精确匹配。start 和 end 为带时区的 ISO 时间，包含起点、不含终点。按插入倒序返回 `{items:[{id,at,actor,action,target,result}],total,offset,warnings}`。total 为本次匹配数量，超出范围时 items 为空。没有网页修改或删除审计接口。

管理应用错误包括 `detail` 和稳定的 `code`，可附带字段路径数组 `fields` 或建议文件名 `suggestion`。例如 `{"detail":"当前文件名已被使用，请确认建议名称或自行修改","code":"pdf_name_taken","suggestion":"Example_1.pdf","fields":[["pdfName"]]}`。网关错误也可能返回纯文本或 HTML，须检查状态码及 Content-Type。技术详情只复制操作、时间、错误代码、HTTP 状态和 X-Request-ID。

| 状态 | 处理 |
|---|---|
| 400 / 405 | 检查 JSON、请求方法、当前密码和不可变 ID |
| 401 / 403 | 检查登录状态、账号、Origin 和 CSRF。会话失效后清空工作区 |
| 404 | 核对内容、文件或回收站项目是否存在 |
| 409 | 疑似重复论文、版本或名称冲突、备份占锁、可用空间不足等，按 code 区分 |
| 413 / 415 / 422 | 核对大小、格式、字段、关联、文件内容或最后管理员限制 |
| 429 | 登录受限或处理繁忙，请稍后重试 |
| 502 / 503 / 504 | 检查网关和存储。超时或结果不确定时先刷新核对，避免重复提交 |

线上关闭 `/docs`、`/redoc` 和 `/openapi.json`。[更新契约](../ARCHITECTURE.md#契約同步)无需启动服务。
