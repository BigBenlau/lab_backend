# API v1 与后台对接

[公开契约 8.1.0](public-openapi.json)和[管理契约 9.2.0](admin-openapi.json)共用 `/api/v1` 前缀。业务字段见[数据字典](DATABASE.md)，官网对接见[公开 API](PUBLIC_API.md)。

| 入口 | 方法与路径组合 | 路径模板 | 展开内容资源后 |
|---|---:|---:|---:|
| public | 4 | 4 | 4 |
| admin/auth | 19 | 15 | 27 |
| 合计 | 21 | 18 | 29 |

第三列计数去除方法差异。最后一列只展开内容增删改查的 `{resource}`，不按 ID、媒体类别或请求编码重复计数。内网探测 `/healthz`、`/readyz` 及官网静态文件不计入业务接口。

两个 API 只接受 SQLite11。每次交易核对已挂载数据库的版本、应用标记、表和列定义。结构不符会阻止启动，运行期间发现不符时，相关请求和内部就绪检查返回 503。应用不会补列或自动升级，旧卷须先按[离线升级步骤](OPERATIONS.md#upgrade11)处理。

每次请求读取新快照，保存后立即公开。响应禁用缓存。业务 JSON 严格区分大小写、类型、null、空字符串和空数组，拒绝额外字段、重复键及非有限数字。普通请求体和上传中的业务 JSON 各限 256 KiB，单条业务数据限 252 KiB。ID 长度 1–200，以英文字母或数字开头，其余可用英文字母、数字、下划线和连字符。

## 官网的 4 个 GET

Docker 内网地址为 `http://lab-public-api:8000`，浏览器通过同源网关访问。无需登录，无请求体、查询参数或额外包装。

| 方法与路径 | 输入 | 成功输出 |
|---|---|---|
| GET /api/v1/public/home | 无 | {assets:GroupPhoto[]} |
| GET /api/v1/public/people | 无 | PersonSummary[] |
| GET /api/v1/public/people/{person_id} | 成员 ID | {person:PublicPerson,publications:PublicPublication[]} |
| GET /api/v1/public/publications | 无 | PublicPublication[] |

首页和 News 仅查询合照。成员名片和详情都返回只读的 `name`、`title` 和 `status`。`portrait` 是当前照片地址字符串或 `null`，简介仅在详情返回。成员按姓、名、ID 排序。个人论文仅按作者的 `personId` 反查，成员不存在返回 404。`pdfPath` 由官网 Nginx 从同源 `/assets/` 提供。管理员专用预览和回收站不可通过官网访问。

学生的公开 `title` 与管理预览的 `preview.people[].title` 一致，只返回 `BSC`、`MSC` 或 `PHD`。本科的旧值 `UNDERGRADUATE` 已改为 `BSC`，按枚举解析的客户端需同步更新。管理端仍按原 `role` 代码读写，详见[身份对照表](DATABASE.md#成员身份和账号规则)。

## 管理与登录的 19 个操作模板

正式网关使用 HTTPS 27182，显式 HTTP 测试使用 27181。两个 Python API 均不发布主机端口。管理页和接口同源，管理入口的来源 IP 由云防火墙限制。[部署与维护](OPERATIONS.md)

| 方法与路径 | 输入 | 成功输出 | 后台入口 |
|---|---|---|---|
| POST /api/v1/auth/login | {login,password} | 200 {user,csrf,expiresIn} 和 Cookie | 登录 |
| GET /api/v1/auth/session | 无 | 200 {user,csrf,expiresIn} | 恢复和核对登录状态 |
| POST /api/v1/auth/logout | 无请求体 | 200 {ok:true} | 退出 |
| POST /api/v1/auth/password | {currentPassword,newPassword} | 200 {ok:true,signInRequired:true} | 账号与密码 |
| GET /api/v1/admin/homepage | 无 | 200 {version,data,logo,wordmark,photo,preview} | 页面文字 |
| PUT /api/v1/admin/homepage | {version,data} | 200 {ok:true} | 保存并公开网站文字 |
| GET /api/v1/admin/dashboard | 无 | 200 {counts,recentActions,warnings} | 工作台 |
| GET /api/v1/admin/references | for、personId、file 可选 | 200 {assets,people,publications}，按用途补充字段 | 编辑、操作记录及恢复 |
| GET /api/v1/admin/content/{resource} | resource，另可选 id 或 view | 200 {items}，常规 ListedRecord 或文件摘要 FileListing | 成员、论文、资产 |
| POST /api/v1/admin/content/{resource} | resource 和新增表单 | 201 ContentRecord | 新增、上传、恢复到新记录 |
| PUT /api/v1/admin/content/{resource}/{record_id} | resource、ID 和编辑表单 | 200 ContentRecord | 编辑、替换、改名、恢复 |
| DELETE /api/v1/admin/content/{resource}/{record_id} | resource、ID、查询参数 version | 200 {ok:true} | 移至回收站 |
| GET /api/v1/admin/trash | offset、limit、category、q、order，或单独指定 id | 200 {items:TrashItem[],total,offset} | 回收站列表和查看 |
| POST /api/v1/admin/trash/{id}/restore | 回收 ID，可传 {confirm,pdfName} | 200 {ok:true} | 恢复记录和附件 |
| GET /api/v1/admin/media/{kind}/{id} | kind 和记录或回收站 ID，成员历史照片另带 portraitId | 200 图片或 PDF 二进制 | 预览、下载 |
| GET /api/v1/admin/users | 无 | 200 {items:UserInfo[]} | 管理员账号 |
| POST /api/v1/admin/users | {displayName,login,password} | 201 UserInfo | 新增管理员 |
| PATCH /api/v1/admin/users/{user_id} | 用户 ID 和 {active,version} | 200 UserInfo | 启用、停用 |
| GET /api/v1/admin/audit | offset、limit、actor、action、start、end 均可选 | 200 {items,total,offset,warnings} | 操作记录 |

### 会话与账号

除登录外均需要有效 Cookie。所有写操作，包括登录，要求 `Origin` 与部署协议及实际 Host 含端口完全一致。登录后的写操作还需 `X-CSRF-Token`，取自登录或会话响应的 `csrf`。忽略转发的 Host、协议和 IP。使用 `credentials: 'same-origin'`，由浏览器管理 Cookie。

正式 Cookie 为 `__Host-lab_session`，启用 Secure、HttpOnly、SameSite=Strict、Path=/。HTTP 测试用 `lab_session_http_test`，本地开发用 `lab_session_dev`，均无 Secure。每个账号最多一个有效会话。新登录成功后替换上一次登录，登录失败不撤销旧会话。登录满 8 小时或闲置满 30 分钟即失效。`expiresIn` 取两者剩余时间的较短值。后台 `GET /api/v1/auth/session` 只读倒计时。成功的 `/api/v1/admin/` 业务操作刷新闲置时间，并在 `X-Session-Expires-In` 返回剩余秒数。`X-Lab-Time` 为服务器 Unix 毫秒，用于校准 UTC+8 月份上限。退出、到期或管理进程重启后需重新登录。修改密码、实际改变账号状态会撤销该账号的全部会话。重复设置相同状态不改版本，不撤销会话。最后一名有效管理员不可停用。

登录、会话查询及成功的管理业务响应另提供 `X-Session-Absolute-In`，单位为秒。页面在剩余 5 分钟时显示倒计时。主动点击“继续登录”先核对原会话，再读取工作台延长闲置期限。距离绝对上限不足 5 分钟时只提示保存和重新登录。轮询、失败请求及倒计时都不会续期。

- `login` 为 3–80 个字符，小写英文字母或数字开头，其余可加点、下划线、连字符。`displayName` 为 1–500 个字符，不能全为空白。
- 登录密码与当前密码允许 1–128 个字符。新密码要求 8–128 个字符，大写字母、小写字母、十进制数字、符号四类至少三类。拒绝已列出的常见弱密码及与账号相同的值。账号连续失败 6 次后，在本次 10 分钟窗口结束前返回 429。网关还按来源限制登录频率。
- `UserInfo` 只含 `{id,displayName,login,active,version,createdAt}`。全部账号均为管理员。`version` 用于并发校验和撤销旧登录，不能用作登录凭据。首位管理员由离线命令创建。网页新增账号初始启用，版本为 1，不能指定 ID 或角色。密码只保存 Argon2id 加盐哈希。

### 工作台、列表和关联选项

- 工作台一次读取 `counts` 的 `members`、`alumni`、`publications` 与 `images`。成员按 alumniSince 为空或有值分别计入前两项。图片统计包含成员当前照片和图片资产。工作台不扫描回收站。回收站页面通过 `GET /api/v1/admin/trash` 的 `total` 读取符合条件的项目数。最近五条 `recentActions` 按新到旧排列，除审计字段外含 `actorLabel` 和 `targetLabel`。容量提醒保留在 `warnings`。
- 页面文字读取当前配置的 SHA-256 版本号和可编辑文字，覆盖首页、成员、论文、新闻和联系页。logo、wordmark、photo 仅用于预览，缺少时为 null。preview 提供 site、photos、people、publications，复用官网公开字段及排序，供页面渲染。保存时提交读取的 version 和完整 data，版本过期返回 409 version_conflict。保存沿用登录、Origin 与 CSRF 检查，写入 homepage.updated 审计。官网重新加载时读取更新后的配置。
- 内容列表不带筛选时保持原包装。`?id=记录ID` 只取一条完整记录，未命中返回空数组。`?view=images` 用于 people 和 assets，`?view=papers` 只列 publications 中带 PDF 的论文，`?view=other` 用于其他 assets。id 与 view 不可同时指定。文件视图下的成员和论文仅返回 `{data,fileSize}`，成员视图带姓名、照片、历史照片数 historyCount 和 ID，论文视图带标题、PDF 路径和 ID。点编辑时按 ID 重新读取完整记录。普通论文列表仍在浏览器每页显示 25 篇。
- `references` 始终返回三个资源数组，无需的分组为 `[]`。默认 `for=audit` 返回 ID 和显示名 `{id,label}`。`for=person&personId=成员ID` 限定关联论文并附上该成员的 `portraitHistory` 选项，省略 personId 时列全部论文选项。`for=publication` 的成员项另含 familyName、givenName、englishName、单一 role 和 aliases，论文项另含 year、sourceUrl、tags 和 hasPdf。仅提取已经过确认的成员署名，省去全体简介和外部作者清单。`for=restore&file=image` 或 `file=pdf` 选取可关联目标。
- 登录完成直接进入目标页，不请求运行时 JSON Schema。会话轮询发现账号 ID、账号版本或 CSRF 变化时清空工作区并要求重新登录。年月控件及格式规则和 OpenAPI 同步核对，后端保存时仍独立校验。

### 业务表单和并发修改

`resource` 只接受 `people`、`publications`、`assets`。`ContentRecord` 包含 `{data,version,created,updated}`，两个时间戳均为 `{at,by}`。`ListedRecord` 另含 `fileSize`，以字节为单位，无可读本地文件时为 null。新增和修改成功后有本地文件时返回 `X-File-Size` 响应头。

请求中的 `data` 必须符合所选资源的写入模型。成员用 `Person`，论文用 `Publication`，资产用 `Asset`。只有成员 PUT 支持单独提交 `{removePortraitId}`。JSON 和上传表单都在文件转换前核对资源。响应外层的 `version`、`created` 和 `updated` 由服务端维护，编辑时只需将当前版本放在请求外层。

普通表单使用 `application/json`。新增时 version 可省略或为 null，ID 由管理页生成。编辑传完整业务数据和当前正整数 version，省略选填项会重置为默认值。删除只带查询参数 version。版本过期返回 409。数据库仅保留当前内容，实质修改后版本加一。相同内容重复保存不会更新版本或审计。ID、创建时间和论文入库顺序不变。

```json
{"data":{"id":"example","familyName":"Chen","givenName":"Alex","englishName":null,"role":"masters_student","alumniSince":"2026-06"},"version":null}
```

成员响应里的 `name` 和 `publicationIds` 只读，不得写回。姓氏存储为大写，名字和选填英文名保留原大小写。管理请求不接受成员 `title`。必填 `role` 只接受单一[身份代码](DATABASE.md#成员身份和账号规则)，旧 faculty 规范为 professor。状态只由 `alumniSince` 决定。清空为 null 即恢复在组，已毕业或离组须提供年月。限 0001-01 至 UTC+8 当月，月份为 01–12。未来年月返回 422，`fields` 指向 `alumniSince`，提示“毕业／离组年月不能晚于当前月份”。上传和选照使用相同验证。作者署名独立保存，只有 `authors[].personId` 建立关联。指定不存在的成员会返回 422。删除成员时自动解除关联，保留论文及署名顺序。

### 新增成员时关联已有论文

1. 在原有 `GET /api/v1/admin/references?for=person-match` 读取 `publications`。每项返回 `{id,label,year,version,slots}`，每个未关联位置返回 `{index,name,ambiguous,proof}`。索引从 0 开始。已关联的位置不返回，`people`、`assets` 为空数组。姓名只在本机表单中匹配。
2. 完整姓名可包含英文名，允许姓氏在前。匹配忽略大小写、空格和标点。只有该篇唯一命中且未与现有成员或历史署名重合时才预选。缩写或同文多处命中时需手动选择，每篇至多一处。保留原署名。
3. 仅 `POST /api/v1/admin/content/people` 可以在 `data` 同级附加 `paperLinks`。使用照片上传时放在相同的 `payload` 字符串中。每项为 `{id,version,index,proof}`，全部取自对应论文及选中位置。没有选择时省略或传空数组。摘要是 64 位小写十六进制校验值，不能用作凭证。整个 JSON 共用 256 KiB 限额。
4. 保存时一并检查论文创建标记、版本、署名顺序、位置、归属及姓名。其他人仅修改会议信息、标签或 PDF 时，保留其最新内容。通过后每篇关联论文增加一个版本、一条审计，成员和照片同事务提交。
5. `409 paper_link_conflict` 表示整笔未保存。`fields` 一次列出所有冲突，例如 `[["paperLinks",1,"occupied"]]` 指本次提交的第二项已经关联。其他原因为 `missing` 和 `changed`。页面只更新冲突项并取消其勾选，保留照片、输入和其余选择。管理员核对后再次保存，服务器再次检查。编辑既有成员不触发自动配对。

### 成员简介与照片

管理页可用官网的完整显示姓名搜索成员。成员和论文的完整编辑记录须含当前版本及相应的 SQLite11 字段。文件预览列表仅含必要字段，编辑前会按 ID 重新取得完整记录。

管理页 `#/people` 通过 `GET /api/v1/admin/content/people` 读取成员，编辑时按成员 ID 读取关联选项。简介 `bioMarkdown` 和照片 `portrait` 与其他成员资料一起保存，新增用 POST，修改用 `PUT /api/v1/admin/content/people/{id}` 并带原版本。上传新照片或重新选用本人历史照片使用下方的单文件表单。历史照片由 `GET /api/v1/admin/media/people/{id}?portraitId=历史照片ID` 预览。单独删除历史照片使用同一成员 PUT，传 `{"version":3,"data":{"removePortraitId":"历史照片ID"}}`，当前头像不变。

单人 JSON 文件只在浏览器中读取简介，忽略照片路径，不直接传到服务端。已有站内图片可在管理入口的 `/assets/` 路径预览，先验证会话。该静态路径和内部鉴权请求不增加 API 操作模板。

- 图片均不接受 `alt`。成员 `portrait` 是路径、已有 URL 或 null。历史照片的私有说明仅含 `id`、`at`、`suffix`。合照和一般图片的 `metadata` 含 `mimeType`、`caption`、`purpose` 和可空的 `takenAt`。只有合照可填写拍摄年月。单张和批量上传均使用 `YYYY-MM`，如 `2025-11`，清空时传 `null`。提交完整日期或无效月份返回 422。资产名称按说明或类型加 ID 显示。PDF 和普通外链保留 `displayName`、`caption` 和 `credit`。
- `portraitHistory` 按换下时间从新到旧返回本人的 `{id,at}`。预览或选用缺失、属于他人的照片返回 404 `portrait_missing`。普通 JSON 可保留原照片地址，或传 null 移除照片。新地址由服务器生成，直接指定其他可用图片会返回 422 `portrait_owner`。
- 选用的照片转为当前照片，换下或移除的本人站内照片进入历史。仅有历史照片的成员仍列在 `people?view=images` 中。历史照片删除和恢复都会更新成员版本。原成员已删除或 ID 被重用时，恢复返回 409 `portrait_owner`。

### 论文预填和重复提醒

系统预填项显示“PDF 识别 · 请核对”。未识别年份时另标记默认年份。手动修改后移除对应标记，重新选文件只撤销未手动改动的预填。

管理页编辑论文时读取 `GET /api/v1/admin/references?for=publication`。浏览器按成员姓名、英文名配姓和过往已关联署名提示候选。批量新增时仅为姓名唯一匹配且无冲突的作者自动选择成员。仅匹配历史署名时仍需确认。保存时按顺序提交 `authors`，每项含原署名 `name` 和所选成员的 `personId`，未关联时为 null。自动选择和手动选择使用相同的接口，选择过程不发送写入请求。预填和初步查重不会上传 PDF。

会议或期刊名称和简称分别使用 `venueName`、`venueShortName`。管理页显示 Conference、Journal、Workshop，传输小写代码。标签用 `tags` 字符串数组，按 Enter 添加，× 移除。已有标签来自关联选项。去除首尾空白后忽略大小写去重，保留首次拼写。管理页支持文字部分匹配和标签下拉精确筛选，均不区分大小写，顺序不变。官网按接口顺序展示完整清单，单篇详情只读显示标签。

选填文字只有空白时存为 null，包含英文名、年月、照片、邮箱、简介、来源、PDF 地址、会议名称及简称和图片说明。没有兴趣、链接或标签时使用空数组。

仅当论文新增或编辑带新 PDF 时，服务器比较本地论文文件、规范化标题、DOI 和 arXiv 编号。编辑时排除本条记录的标题和来源，重新上传本条记录的相同 PDF 仍会提醒。首次发现重复返回 `409`，错误码为 `pdf_duplicate`，`detail` 说明原因和已有论文。此时未提交文件及记录。管理员可返回修改，或核对后用相同表单与文件附加 `confirmDuplicate=true` 重试一次。不得自动确认或保存为默认选项。重试仍需通过权限、安全、版本及文件名检查。

### 上传、改名及恢复

内容 POST、PUT 也接受 `multipart/form-data`，整体最多 11 MiB。用 FormData 让浏览器生成 boundary。每个字段最多出现一次，除 payload 外至少提供一个操作字段。

| 字段 | 规则 |
|---|---|
| payload | 必填，上述 JSON 的字符串。上传或恢复资产时可以省略 data.url |
| file | 单个非空文件，原件最多 10 MiB。和 restoreId 互斥 |
| restoreId | 32 位小写十六进制 ID。编辑成员时只能使用其本人的历史照片 ID，其他资源使用相应的回收站文件 ID |
| pdfName | 仅限论文，手动保存名。编辑时单独传入表示改名。支持省略 .pdf 后缀 |
| confirmDuplicate | 可选字符串 `true`，仅用于确认重复后再次上传论文 PDF，必须带 file |

```js
const form = new FormData()
form.set('payload', JSON.stringify({
  data: {id:'paper-1', title:'Example Paper', year:2026, venueName:null, venueShortName:'CCS', tags:['Privacy'],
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

### 回收站与冲突确认

1. 删除需要当前记录版本。删除成员会对每篇关联论文清除相应的 personId，原署名和作者次序不变，受影响论文版本加一。删除论文后成员页的反查结果自动移除该文。内容、关联和审计同一事务提交。
2. 列表按删除时间排序，`order=desc` 默认最新优先，`asc` 最早优先。可用 `q` 搜索名称（最多 200 个字符），`category` 取 people、publications、images、pdf 或 other。offset 默认 0，limit 默认 25，范围 1–100。条目含 id、kind、category、name、size、deletedAt、deletedBy 和 expiresAt。记录另含 groupPhoto。旧文件的删除人可能为 null。
3. `GET /api/v1/admin/trash?id=回收ID` 只用于整条记录，返回一项，另含业务 data、原关联论文标题 relatedPapers 及可选的 attachment（image 或 pdf）。`GET /api/v1/admin/media/trash/{id}` 可读取受管主附件或独立文件。媒体只按 ID 读本地文件，PDF 和旧 SVG 以附件返回。
4. 整条记录使用 `POST /api/v1/admin/trash/{id}/restore`，首次请求体用 `{}`。恢复保留原业务 ID 和创建标记，更新版本，成功后消费回收项目。只恢复仍对应同一成员的作者关联。成员已不存在时保留署名。恢复的论文按重新入库时间排序。原记录 ID 已占用则返回 `409 record_exists`，不覆盖。
5. 成员恢复遇到署名顺序或关联冲突时，返回 `409 restore_authors_changed`。管理员明确同意后传 `{"confirm":true}`，只跳过冲突论文，其他关联照常恢复。论文 PDF 同名时，返回 `409 pdf_name_taken` 和 suggestion。确认后以 `{"pdfName":"建议名称.pdf"}` 重试。任何失败都不可自动确认。
6. 单独删除的历史照片通过同一 POST 恢复到原成员的历史列表，必须能核实原成员身份。缺少归属记录的旧版照片返回 `recoverable: false`，只能预览。其他独立文件沿用表单的 restoreId 关联到目标记录。所有回收项保留 30 天，到期立即禁止访问，日常清理由管理进程执行，无永久删除接口。

### 操作记录和报错

`warnings` 中的容量提示按全部记录计算。操作记录解码达到 24 MiB 或累计达到 100,000 条时，工作台和操作记录页均会提示。筛选条件只影响 `total` 和 `items`。

`offset` 是非负整数。操作记录的 `limit` 默认 100，范围 1–200。actor 为操作者 ID，action 为操作代码，按值精确匹配。start 和 end 为带时区的 ISO 时间，包含起点、不含终点。按插入倒序返回 `{items:[{id,at,actor,action,target,result}],total,offset,warnings}`。total 为本次匹配数量，超出范围时 items 为空。内容操作的 target 使用 `资源/ID|名称摘要`，按第一个竖线拆分。旧记录仍可仅含资源和 ID。删除和恢复分别使用 `content.deleted`、`content.restored`。没有网页修改或删除审计接口。

校验错误用 `fields` 指向当前表单的字段。比如 `[["body","data","links",1,"url"]]` 指向第二个链接的网址，`[["body","data","tags",2]]` 指向第三个标签。未知字段只报告所属对象。错误路径不会包含其他资源的校验结果、内部校验器名称或输入值。

管理应用错误包括 `detail` 和稳定的 `code`，可附带字段路径数组 `fields` 或建议文件名 `suggestion`。例如 `{"detail":"当前文件名已被使用，请确认建议名称或自行修改","code":"pdf_name_taken","suggestion":"Example_1.pdf","fields":[["pdfName"]]}`。网关错误也可能返回纯文本或 HTML，须检查状态码及 Content-Type。技术详情只复制操作、时间、错误代码、HTTP 状态和 X-Request-ID。

| 状态 | 处理 |
|---|---|
| 400 / 405 | 检查 JSON、请求方法、当前密码和不可变 ID |
| 401 / 403 | 检查登录状态、账号、Origin 和 CSRF。会话失效后清空工作区 |
| 404 | 核对内容、文件或回收站项目是否存在 |
| 409 | 疑似重复论文、版本或名称冲突、备份占锁、可用空间不足等，按 code 区分 |
| 413 / 415 / 422 | 核对大小、格式、字段、关联、文件内容或最后管理员限制 |
| 429 | 登录失败达到上限会附带 `Retry-After` 秒数。其他繁忙情况稍后手动重试 |
| 502 / 503 / 504 | 保留表单，内容写入结果不明时按原 ID 查询后再决定是否重试 |

内容编辑遇到 `409 version_conflict` 时，页面用 `?id=` 取得最新记录，比较原记录、当前输入和最新字段。双方都改过的字段需逐项选择，核对后用最新版本提交一次。原记录被移除或创建时间已变化时不覆盖。断网时先保留本页输入，重试前用同一 ID 核对，已存在的新增记录不重复提交。离开页面或会话失效会清除内存表单。

线上关闭 `/docs`、`/redoc` 和 `/openapi.json`。[更新契约](../ARCHITECTURE.md#契約同步)无需启动服务。
