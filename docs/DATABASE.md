# SQLite資料字典（格式11）

**2個檔案、5張表、46個欄位**；根目錄由LAB_STORAGE指定。public-api只掛內容目錄唯讀，admin-api可寫兩庫；無獨立DB容器。

| 檔案 | 表 | 欄位數 |
|---|---|---:|
| content/content.db | assets／people／publications | 6／14／13 |
| private/admin.db | users／audit | 7／6 |

全表STRICT；id為TEXT主鍵，users.login唯一，無SQL外鍵、中介表或Session表。布林為INTEGER 0/1，物件／陣列為JSON TEXT，可空值為SQL NULL；預設值由Python提供，無SQL DEFAULT。其餘型別／關聯由Pydantic與交易內驗證。

Id為1–200字元，英數開頭，其餘英數或_-；Name為1–500字元，Short最多500，一般字串最多50000。URL最多2048，允許無帳密的http/https，名為url的欄位另允許./assets/、/assets/；禁止控制字元、反斜線及相對路徑穿越。時間需含時區；API布林只接受true/false。

people.alumniSince，保存畢業年月，名稱與公開前端一致；SQLite欄位及CSV標頭均使用alumniSince，不保留graduationDate別名。people不含slug／sourceUrl／affiliation，publications不含slug。ID已足夠識別與連結；論文sourceUrl仍用於前端來源連結。管理API／CSV不再接受被移除欄位。

執行時依目前模型核對每個已掛載資料庫的應用標記、版本及建表定義。相同定義可以有不同實體欄位順序。僅把版本號改成 11、沿用舊欄位或缺少約束的資料庫會被拒絕。可省略的巢狀 JSON 鍵按模型補齊，例如未關聯作者的 `personId` 和無說明合照的 `caption` 讀出為 `null`。查詢不回寫資料。

## 完整欄位

created／updated／version由系統維護，不屬於可寫data；公開不輸出歷史時間。people.name與publicationIds也不存SQL／CSV。PUT完整替換，漏填可選欄位會重設預設。

### assets

| column | SQL 型別／約束 | 可空 | API／Python型別與限制 | 預設／來源 | 用途 |
|---|---|---|---|---|---|
| `created` | TEXT（JSON） | 否 | ChangeStamp {at:string,by:string} | `系統產生` | 建立時間及操作者；由伺服器維護，管理回應外層同名欄位 |
| `updated` | TEXT（JSON） | 否 | ChangeStamp {at:string,by:string} | `系統產生` | 最後更新時間及操作者；由伺服器維護，管理回應外層同名欄位 |
| `id` | TEXT PK | 否 | string（字元≥1,字元≤200） | `必填` | 穩定識別鍵；同表唯一，建立後不可改 |
| `url` | TEXT | 否 | string（字元≥1,字元≤2048） | `必填` | 資產網址／資產相對路徑；實體檔另存volume的public/assets |
| `metadata` | TEXT（JSON） | 否 | 圖片為 AssetMetadata {mimeType,caption,purpose,takenAt}，PDF 及普通外部連結可另帶 displayName、credit | `圖片預設描述物件` | 集中保存資產描述，不含width／height |
| `version` | INTEGER | 否 | integer ≥1 | `1` | 內容編輯版本；初始1，實質修改後加一；回應為外層 version |

### people

新增成员时的 `paperLinks`、候选 `slots` 和校验摘要只在管理请求中使用。提交后只更新所选论文 `authors[index].personId`、版本及修改标记，并追加审计。没有匹配表或可写的反向清单。SQLite11 仍是两个库、五张表、46 个字段。

| column | SQL 型別／約束 | 可空 | API／Python型別與限制 | 預設／來源 | 用途 |
|---|---|---|---|---|---|
| `created` | TEXT（JSON） | 否 | ChangeStamp {at:string,by:string} | `系統產生` | 建立時間及操作者；由伺服器維護，管理回應外層同名欄位 |
| `updated` | TEXT（JSON） | 否 | ChangeStamp {at:string,by:string} | `系統產生` | 最後更新時間及操作者；由伺服器維護，管理回應外層同名欄位 |
| `id` | TEXT PK | 否 | string（字元≥1,字元≤200） | `必填` | 穩定識別鍵；同表唯一，建立後不可改 |
| `familyName` | TEXT | 否 | string（字元≥1,字元≤500） | `必填` | 姓氏，去除首尾空白後轉大寫，排序的主要鍵 |
| `givenName` | TEXT | 否 | string（字元≥1,字元≤500） | `必填` | 名字，必填；同姓時用於排序 |
| `englishName` | TEXT | 是 | string（字元≤500） 或 null | `null` | 英文名；null表示不顯示 |
| `portrait` | TEXT | 是 | 路徑或 URL（最多2048字元） | `null` | 本人現照，無巢狀描述 |
| `bioMarkdown` | TEXT | 是 | string（字元≤50000） | `null` | 成員介紹 Markdown |
| `interests` | TEXT（JSON） | 否 | string（字元≤500）[]（0–100項） | `[]` | 研究興趣文字陣列 |
| `role` | TEXT CHECK | 否 | 七種身份之一 | `必填` | 唯一身份，詳見下表 |
| `alumniSince` | TEXT | 是 | string（固定7字元，YYYY-MM）或null | `null` | 校友畢業年月，年份0001–9999、月份01–12，限UTC+8當月或以前，null為在組，成員列表及詳情均回傳 |
| `publicEmail` | TEXT | 是 | string（字元≤500） 或 null | `null` | 公開 Email；空值不生成聯絡連結 |
| `links` | TEXT（JSON） | 否 | Link[]（0–30項） | `[]` | 連結物件陣列，保留原順序 |
| `version` | INTEGER | 否 | integer ≥1 | `1` | 內容編輯版本；初始1，實質修改後加一；回應為外層 version |

### publications

| column | SQL 型別／約束 | 可空 | API／Python型別與限制 | 預設／來源 | 用途 |
|---|---|---|---|---|---|
| `created` | TEXT（JSON） | 否 | ChangeStamp {at:string,by:string} | `系統產生` | 建立時間及操作者；由伺服器維護，管理回應外層同名欄位 |
| `updated` | TEXT（JSON） | 否 | ChangeStamp {at:string,by:string} | `系統產生` | 最後更新時間及操作者；由伺服器維護，管理回應外層同名欄位 |
| `id` | TEXT PK | 否 | string（字元≥1,字元≤200） | `必填` | 穩定識別鍵；同表唯一，建立後不可改 |
| `sourceUrl` | TEXT | 是 | HTTP(S) URL | `null` | 論文來源網址 |
| `title` | TEXT | 否 | string（字元≥1,字元≤500） | `必填` | 標題（必填） |
| `authors` | TEXT（JSON） | 否 | Author[]（1–100項） | `必填` | 作者物件陣列，保留署名順序；personId 可關聯 people.id |
| `year` | INTEGER | 否 | integer（≥1800,≤2200） | `必填` | 發表年份 |
| `type` | TEXT | 否 | conference/journal/workshop | `"conference"` | 論文類別 |
| `venueName` | TEXT | 是 | string（字元≤50000） | `null` | 會議或期刊全稱 |
| `venueShortName` | TEXT | 是 | Short | `null` | 會議或期刊簡稱 |
| `tags` | TEXT（JSON） | 否 | Name[] | `[]` | 去首尾空白，不分大小寫去重，保留首個拼寫及順序 |
| `pdfPath` | TEXT | 是 | string（1–2048）或null | `null` | 官網同源/assets/下的PDF路徑，供前端下載，不是主機檔案路徑 |
| `version` | INTEGER | 否 | integer ≥1 | `1` | 內容編輯版本；初始1，實質修改後加一；回應為外層 version |

### users

| column | SQL 型別／約束 | 可空 | API／Python型別與限制 | 預設／來源 | 用途 |
|---|---|---|---|---|---|
| `id` | TEXT PK | 否 | string（字元≥1,字元≤200） | `系統UUID` | 穩定識別鍵；同表唯一，建立後不可改 |
| `displayName` | TEXT | 否 | string（字元≥1,字元≤500） | `必填` | 管理員顯示名稱；不同於研究成員姓名 |
| `login` | TEXT UNIQUE | 否 | string（字元≥3,字元≤80） | `必填` | 唯一登入名稱；小寫英數開頭，3–80字元，其餘可 ._- |
| `active` | INTEGER CHECK 0/1 | 否 | boolean | `true` | 是否允許登入及操作 |
| `passwordHash` | TEXT | 否 | string（字元≤50000） | `必填` | Argon2id 加盐哈希，含算法参数和盐，不保存明文，不返回前端 |
| `version` | INTEGER | 否 | integer（≥1） | `1` | 帳戶編輯及登入版本，PATCH 與每次請求均複核，升級取原兩版本最大值 |
| `createdAt` | TEXT | 否 | string（字元≤50000） | `系統UTC時間` | 建立時間；API 新增時由伺服器產生，後續保留 |

### audit

文件操作在同一事务中写入审计事件，事件 ID 用于判断文件事务是否已提交。未完成恢复前禁止清理审计和覆盖原库。整表 JSON 达到 24 MiB 时提前提醒手动归档，不改变 32 MiB 的完整读取限制。

| column | SQL 型別／約束 | 可空 | API／Python型別與限制 | 預設／來源 | 用途 |
|---|---|---|---|---|---|
| `id` | TEXT PK | 否 | string（字元≥1,字元≤200） | `系統UUID` | 穩定識別鍵；同表唯一，建立後不可改 |
| `at` | TEXT | 否 | string（字元≤50000） | `必填` | 審計時間，含時區 |
| `actor` | TEXT | 否 | string（字元≤50000） | `必填` | 操作者識別；帳戶 ID 或 CLI 標記，不是 SQL 外鍵 |
| `action` | TEXT | 否 | string（字元≤500） | `必填` | 事件名稱，如 content.updated |
| `target` | TEXT | 否 | string（字元≤500） | `""` | 资源与 ID，可加竖线及最多 120 字的对象名称摘要。也可为维护摘要或空字符串，无 SQL 外键 |
| `result` | TEXT | 否 | success/denied | `必填` | 操作結果；目前線上流程主要記錄 success |

## 歷史與JSON物件

created、updated各為單一JSON物件，例如`{"at":"2026-11-06T10:00:00Z","by":"admin-001"}`。at需含時區，by為1–500字元，不接受缺欄或未知欄位。新增時兩者相同，修改只換updated；管理回應在外層展示，公開不輸出歷史。普通CSV不接受歷史，系統按當次時間／CLI操作者產生；備份保留完整值。users.createdAt與audit事件欄位獨立保留。

| 物件 | 欄位與規則 |
|---|---|
| 歷史照片 | 私有說明只有 id、at、suffix，按成員 ID 及建立標記區分。照片只存檔案和路徑，不存圖說、來源或替代文字 |
| AssetMetadata（assets.metadata） | 圖片保存 mimeType（image/svg+xml、image/png、image/jpeg 或 image/webp）、caption（可空）及 purpose（group_photo 或 other）。預設 image/png 和 other。只有 group_photo 可填拍攝年月 takenAt，格式為 YYYY-MM（0001-01 至 9999-12），未填或舊紀錄缺少此欄位時讀為 null。PDF 可用 application/pdf。PDF 和普通外部連結保留 displayName、caption、credit，合照必須為圖片 |
| Author | name 必填 1–500 字符，personId 为 Id 或 null，保留原署名及次序 |
| Link | label必填1–500；url必填1–2048，遵守上述URL規則 |

合照沿用 SQLite11 的 `assets.metadata`。新寫入及 CSV 匯入使用年月。讀取舊庫、回收站或備份時，先驗證舊版完整日期，再取年月。讀取不會改寫原庫。LABSQL11 還原仍以封存時的完整內容核對配對檔案，還原至新卷時只寫入年月。

“成员与校友”将简介和照片分别保存到 `people.bioMarkdown` 和 `people.portrait`。`portrait` 只保存当前照片。可重新选用的历史照片存放在 `private/portraits/` 下，按成员 ID 和创建标记区分归属。历史照片、回收站和暂存文件都不增加数据表。API 直接返回照片路径或 URL，未设置时返回 null。`people.title` 已删除。合照及一般图片优先用非空的 `caption` 显示，否则按类型和 ID 显示。固定品牌图仅含 `id` 和 `url`。

管理页保存和 CSV 新增都检查姓、名、链接名称、论文标题及作者署名是否仅含空白。本地文件按每条引用核对用途、后缀和文件头。已存在的 CSV 记录按 ID 跳过，不批量清洗历史数据库或旧快照。

## 成员身份和账号规则

每人必须且只能有一项身份。旧 `faculty` 输入转换为 `professor`。升级时其他未知身份、空数组及多项身份必须先人工核对。SQLite11、管理 API、CSV 和 LABSQL11 备份共用下表的 `role` 代码。公开 `title` 只在读取时计算，毕业前后学位缩写相同。

官网和后台官网预览按 `status` 判断在读状态，在读学生的学位缩写后加一个空格和 `STUDENT`，例如 `BSC STUDENT`。后台管理界面将身份与中文状态分开显示，例如「本科生（BSC）」和「在读学生」。清空毕业年月只改变状态，保留身份代码和个人介绍。

| role | 管理页身份 | 公开 title | 年月为空 / 有值 |
|---|---|---|---|
| professor | 教授 | PROFESSOR | 在组 / 已离组 |
| phd_student | 博士研究生 | PHD | 在读学生 / 已毕业 |
| masters_student | 硕士研究生 | MSC | 在读学生 / 已毕业 |
| undergraduate | 本科生 | BSC | 在读学生 / 已毕业 |
| postdoc | 博士后 | POSTDOC | 在组 / 已离组 |
| research_assistant | 研究助理 | RESEARCH ASSISTANT | 在组 / 已离组 |
| visiting_researcher | 访问学者 | VISITING RESEARCHER | 在组 / 已离组 |

新建账号和改密时，要求 8–128 位，大小写字母、数字和符号至少三类，拒绝常见弱密码和账号名。已有密码按原哈希验证。重复设置相同启用状态不改 version。变更状态和密码才撤销该账号的会话。

## 姓名、關聯與順序

name固定為givenName＋空格＋familyName；englishName獨立保存英文名，可為null；不參與排序、組合name或論文署名。官網列表及個人頁將非空英文名放在最前面，例如 Ben Chon Kit LAO。名字已有相同的完整英文名前綴時不重複顯示。people列表及管理選項按NFKC正規化、casefold、去首尾空白後的姓、名，再按原始ID排序；中文不猜拼音。

`alumniSince` 是唯一狀態來源。SQL NULL 表示在組，有值表示校友。只接受 0001-01 起至實驗室 UTC+8 當月的 YYYY-MM，月份限 01–12。清空或 PUT 省略即存 NULL。新增、修改、CSV、初始化、還原、回收站及升級共用驗證。舊校友缺年月、未來年月或身份與日期衝突須人工核對。選填文字全空白時存 NULL，空 interests、links、tags 使用 []。

唯一可寫關聯是`publications.authors[].personId → people.id`。內部作者指定ID，外部作者為null；署名name獨立保存，成員改名不改論文署名，不按同名自動匹配。写入不存在的成员 ID 会整笔拒绝。删除成员会在同一事务内清空对应 personId，保持署名、顺序并逐篇增加版本。

候选成员、PDF 查重指纹及 `confirmDuplicate` 仅在编辑或上传时使用，不写入 SQLite、CSV 或备份。标题与来源编号没有唯一约束，确认后可保留同名的不同论文。

publicationIds只在管理回應展示，公開詳情直接回publications而不重複回ID陣列。兩者在同一快照反查，約O(成員＋作者總數)，同篇去重，不快取或另存清單。users與people不自動綁定；created.by／updated.by／audit.actor為操作者文字，非SQL外鍵。

論文內部rowid升序，公開／管理列表、個人論文及publicationIds按入庫倒序。首页只查合照。UPSERT保留位置，改標題／年份不移位。CSV依列序新增，最後新增列排最前；既有ID跳過。備份同序保存／恢復，不自行VACUUM、重建或重排表。

## 回收与恢复

线上表只保存当前业务记录。成员、论文和资产移除时，以随机回收 ID 在 `private/trash/records/` 存放私有摘要和原记录快照。快照保留原 ID、创建标记、移除前的业务数据、版本和必要的作者关联。它不参与公开查询。新内容审计的 `target` 按首个竖线分割出对象摘要，历史记录仍可仅包含资源和 ID。

恢复使用 `content.restored` 审计事件。原 ID 被占用时拒绝覆盖。作者对应成员仍存在且创建标记相同时才恢复 personId。恢复成员时核对论文创建标记、原署名顺序和位置，确认跳过冲突后保留已变动的署名。恢复记录沿用创建标记、版本递增，重新插入表尾。整库恢复则保持原始顺序。

成员的公开 `title`、`status`、`name` 与仅供管理页使用的 `publicationIds` 和工作台计数均在读取时计算。公开名片的 `portrait` 仅返回网址，详情独有简介、兴趣、公开邮箱及个人链接。

## PDF與容量

pdfPath為null或同源`/assets/papers/paper-1.pdf`。長度1–2048，目錄僅英數／底線／連字號，檔名以這些字元開頭、其餘可加點，PDF副檔名不分大小寫。空白轉 null。拒絕外站、./assets/、路徑內空格、百分號、query、fragment、反斜線及..目錄。實體檔案存volume的public/assets，由官網Nginx唯讀提供；管理接口可上传及按记录 ID 读取。新论文文件按 `/assets/papers/年份/文件名.pdf` 保存，纯资料编辑不移动文件。

成员照片仍存 `people.portrait`，论文文件仍存 `publications.pdfPath`。`assets` 只保存其他资源和首页合照，不重复建立人员或论文文件行。列表的 `fileSize` 为实时文件大小。回收站和上传日志在卷内私有目录维护，未增加业务表或字段。文件恢复与改名使用 `file.restored` 和 `file.renamed`。历史照片选择、删除、恢复分别记录 `portrait.selected`、`portrait.deleted` 和 `portrait.restored`，同时更新成员版本。

30人／300篇是估算，不限兩者總筆數；assets/users各1000筆保護。每表解碼JSON與備份CSV各≤32MiB；單筆業務JSON≤252KiB，預留4KiB給HTTP包裝。API、CSV預覽／套用、初始化、恢復共用容量驗證，超限不提交。audit可分頁及串流封存，完整備份超限時先封存歷史。

SQLite11 使用 LABSQL11 配對備份。SQLite10 僅可按[離線步驟](OPERATIONS.md#upgrade11)複製升級，LABSQL10 由舊映像驗證及恢復。init只建空庫，根目錄lab.json僅為私人參考；明確seed可把指定前端首次來源轉成三類CSV，再由同一匯入器新增。public/site.json僅保存固定頁面設定，不增加SQLite表或複製成員／論文；一般CSV只新增三類內容，帳戶／審計只在完整備份內。編碼、缺檔檢查及備份步驟見[OPERATIONS](OPERATIONS.md)。

## 网站文字

管理接口的 data 包含 siteSettings 的 name、fullName、institution、introduction、aboutMarkdown、contactName、recruitmentMarkdown，以及 homeText 和 pageText 的文字字段。保存时按原分组写回。旧文件缺少分组或字段时使用默认值。

### 首页与导航文案（homeText）

- home、members、publications、news、menu 为共享导航及移动菜单。
- groupLabel、papersLink、membersLink 为团队类别和首页按钮。
- aboutLabel、contact、recruitment、recruitmentLink 为介绍区及招募文案。
- photoLink、photoTitle 为查看照片按钮和未填写说明时的默认标题。合照说明仍由资产管理维护。

### 子页面文案（pageText）

- pageKicker 为子页面共用眉题，留空时取实验室简称并去掉末尾的 Lab。
- membersTitle、alumniTitle、membersBack、memberLabel、alumniLabel、interestsTitle、memberPapers、papersCount 为成员和校友栏目及详情页文字。
- publicationsTitle、publicationUnit、publicationsUnit、emptyPapers、archivePrefix、archiveLink、allPapers、downloadPdf、sourceLink 为论文页标题、计数单位、空列表提示、归档及详情链接。
- newsTitle、newsDescription 为新闻页标题和说明。
- contactTitle、contactDescription、applicationTitle、materialsTitle、applyLink、guidanceLink、timelineTitle、contactLabel、copyEmailLabel 为联系及申请页面文案。

introduction、aboutMarkdown、recruitmentMarkdown 各限 50000 字符，其余文字各限 500 字符。配置文件总容量仍为 1 MiB。版本指纹按原文件计算，审计只记录操作人和动作，不保存正文。
