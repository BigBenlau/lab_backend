# SQLite資料字典（格式10）

**2個檔案、5張表、47個欄位**；根目錄由LAB_STORAGE指定。public-api只掛內容目錄唯讀，admin-api可寫兩庫；無獨立DB容器。

| 檔案 | 表 | 欄位數 |
|---|---|---:|
| content/content.db | assets／people／publications | 6／15／11 |
| private/admin.db | users／audit | 9／6 |

全表STRICT；id為TEXT主鍵，users.login唯一，無SQL外鍵、中介表或Session表。布林為INTEGER 0/1，物件／陣列為JSON TEXT，可空值為SQL NULL；預設值由Python提供，無SQL DEFAULT。其餘型別／關聯由Pydantic與交易內驗證。

Id為1–200字元，英數開頭，其餘英數或_-；Name為1–500字元，Short最多500，一般字串最多50000。URL最多2048，允許無帳密的http/https，名為url的欄位另允許./assets/、/assets/；禁止控制字元、反斜線及相對路徑穿越。時間需含時區；API布林只接受true/false。

本版新增people.alumniSince，保存畢業年月，名稱與公開前端一致；SQLite欄位及CSV標頭均使用alumniSince，不保留graduationDate別名。people不含slug／sourceUrl／affiliation，publications不含slug。ID已足夠識別與連結；論文sourceUrl仍用於前端來源連結。管理API／CSV不再接受被移除欄位。

## 完整欄位

created／updated／_version由系統維護，不屬於可寫data；公開不輸出歷史時間。people.name與publicationIds也不存SQL／CSV。PUT完整替換，漏填可選欄位會重設預設。

### assets

| column | SQL 型別／約束 | 可空 | API／Python型別與限制 | 預設／來源 | 用途 |
|---|---|---|---|---|---|
| `created` | TEXT（JSON） | 否 | ChangeStamp {at:string,by:string} | `系統產生` | 建立時間及操作者；由伺服器維護，管理回應外層同名欄位 |
| `updated` | TEXT（JSON） | 否 | ChangeStamp {at:string,by:string} | `系統產生` | 最後更新時間及操作者；由伺服器維護，管理回應外層同名欄位 |
| `id` | TEXT PK | 否 | string（字元≥1,字元≤200） | `必填` | 穩定識別鍵；同表唯一，建立後不可改 |
| `url` | TEXT | 否 | string（字元≥1,字元≤2048） | `必填` | 資產網址／資產相對路徑；實體檔另存volume的public/assets |
| `metadata` | TEXT（JSON） | 否 | AssetMetadata {mimeType,alt,caption,credit,purpose} | `圖片預設描述物件` | 集中保存資產描述，不含width／height |
| `_version` | INTEGER | 否 | integer ≥1 | `1` | 內容編輯版本；初始1，每次成功 PUT 加一；回應為外層 version |

### people

| column | SQL 型別／約束 | 可空 | API／Python型別與限制 | 預設／來源 | 用途 |
|---|---|---|---|---|---|
| `created` | TEXT（JSON） | 否 | ChangeStamp {at:string,by:string} | `系統產生` | 建立時間及操作者；由伺服器維護，管理回應外層同名欄位 |
| `updated` | TEXT（JSON） | 否 | ChangeStamp {at:string,by:string} | `系統產生` | 最後更新時間及操作者；由伺服器維護，管理回應外層同名欄位 |
| `id` | TEXT PK | 否 | string（字元≥1,字元≤200） | `必填` | 穩定識別鍵；同表唯一，建立後不可改 |
| `familyName` | TEXT | 否 | string（字元≥1,字元≤500） | `必填` | 姓氏，必填；排序的主要鍵 |
| `givenName` | TEXT | 否 | string（字元≥1,字元≤500） | `必填` | 名字，必填；同姓時用於排序 |
| `englishName` | TEXT | 是 | string（字元≤500） 或 null | `null` | 英文名；null或空字串表示不顯示 |
| `title` | TEXT | 否 | string（字元≤500） | `""` | 成員職銜（可空字串） |
| `portrait` | TEXT（JSON） | 是 | Photo 或 null | `null` | 成员照片及其描述，未设置时为 null，不存储资产 ID |
| `bioMarkdown` | TEXT | 否 | string（字元≤50000） | `""` | 成員介紹 Markdown |
| `interests` | TEXT（JSON） | 否 | string（字元≤500）[]（0–100項） | `[]` | 研究興趣文字陣列 |
| `memberships` | TEXT（JSON） | 否 | Membership[]（0–30項） | `[]` | 成员身份和在读或在组状态，与登录权限独立 |
| `alumniSince` | TEXT | 是 | string（固定7字元，YYYY-MM）或null | `null` | 校友畢業年月，年份0001–9999、月份01–12；非校友只能null，成員列表及詳情均回傳 |
| `publicEmail` | TEXT | 是 | string（字元≤500） 或 null | `null` | 公開 Email；空值不生成聯絡連結 |
| `links` | TEXT（JSON） | 否 | Link[]（0–30項） | `[]` | 連結物件陣列，保留原順序 |
| `_version` | INTEGER | 否 | integer ≥1 | `1` | 內容編輯版本；初始1，每次成功 PUT 加一；回應為外層 version |

### publications

| column | SQL 型別／約束 | 可空 | API／Python型別與限制 | 預設／來源 | 用途 |
|---|---|---|---|---|---|
| `created` | TEXT（JSON） | 否 | ChangeStamp {at:string,by:string} | `系統產生` | 建立時間及操作者；由伺服器維護，管理回應外層同名欄位 |
| `updated` | TEXT（JSON） | 否 | ChangeStamp {at:string,by:string} | `系統產生` | 最後更新時間及操作者；由伺服器維護，管理回應外層同名欄位 |
| `id` | TEXT PK | 否 | string（字元≥1,字元≤200） | `必填` | 穩定識別鍵；同表唯一，建立後不可改 |
| `sourceUrl` | TEXT | 否 | string（字元≤50000） | `""` | 內容來源網址；空字串表示未填 |
| `title` | TEXT | 否 | string（字元≥1,字元≤500） | `必填` | 標題（必填） |
| `authors` | TEXT（JSON） | 否 | Author[]（1–100項） | `必填` | 作者物件陣列，保留署名順序；personId 可關聯 people.id |
| `year` | INTEGER | 否 | integer（≥1800,≤2200） | `必填` | 發表年份 |
| `type` | TEXT | 否 | conference/journal/workshop | `"conference"` | 論文類別 |
| `venue` | TEXT（JSON） | 否 | Venue | `{"name": "", "shortName": ""}` | 會議／期刊物件 |
| `pdfPath` | TEXT | 是 | string（1–2048）或null | `null` | 官網同源/assets/下的PDF路徑，供前端下載，不是主機檔案路徑 |
| `_version` | INTEGER | 否 | integer ≥1 | `1` | 內容編輯版本；初始1，每次成功 PUT 加一；回應為外層 version |

### users

| column | SQL 型別／約束 | 可空 | API／Python型別與限制 | 預設／來源 | 用途 |
|---|---|---|---|---|---|
| `id` | TEXT PK | 否 | string（字元≥1,字元≤200） | `系統UUID` | 穩定識別鍵；同表唯一，建立後不可改 |
| `displayName` | TEXT | 否 | string（字元≥1,字元≤500） | `必填` | 管理員顯示名稱；不同於研究成員姓名 |
| `login` | TEXT UNIQUE | 否 | string（字元≥3,字元≤80） | `必填` | 唯一登入名稱；小寫英數開頭，3–80字元，其餘可 ._- |
| `role` | TEXT CHECK admin | 否 | "admin" | `"admin"` | 固定 admin；public 不是 users 的一筆帳戶 |
| `active` | INTEGER CHECK 0/1 | 否 | boolean | `true` | 是否允許登入及操作 |
| `passwordHash` | TEXT | 否 | string（字元≤50000） | `必填` | Argon2id 加盐哈希，含算法参数和盐，不保存明文，不返回前端 |
| `authVersion` | INTEGER | 否 | integer（≥1） | `1` | 授權版本；憑證／狀態改動加一，使舊 Session 失效；不回傳前端 |
| `version` | INTEGER | 否 | integer（≥1） | `1` | 帳戶編輯版本；供 PATCH 防止覆寫 |
| `createdAt` | TEXT | 否 | string（字元≤50000） | `系統UTC時間` | 建立時間；API 新增時由伺服器產生，後續保留 |

### audit

文件操作在同一事务中写入审计事件，事件 ID 用于判断文件事务是否已提交。未完成恢复前禁止清理审计和覆盖原库。整表 JSON 达到 24 MiB 时提前提醒手动归档，不改变 32 MiB 的完整读取限制。

| column | SQL 型別／約束 | 可空 | API／Python型別與限制 | 預設／來源 | 用途 |
|---|---|---|---|---|---|
| `id` | TEXT PK | 否 | string（字元≥1,字元≤200） | `系統UUID` | 穩定識別鍵；同表唯一，建立後不可改 |
| `at` | TEXT | 否 | string（字元≤50000） | `必填` | 審計時間，含時區 |
| `actor` | TEXT | 否 | string（字元≤50000） | `必填` | 操作者識別；帳戶 ID 或 CLI 標記，不是 SQL 外鍵 |
| `action` | TEXT | 否 | string（字元≤500） | `必填` | 事件名稱，如 content.updated |
| `target` | TEXT | 否 | string（字元≤500） | `""` | 資源／ID 或維護摘要，可空字串，不是 SQL 外鍵 |
| `result` | TEXT | 否 | success/denied | `必填` | 操作結果；目前線上流程主要記錄 success |

## 歷史與JSON物件

created、updated各為單一JSON物件，例如`{"at":"2026-11-06T10:00:00Z","by":"admin-001"}`。at需含時區，by為1–500字元，不接受缺欄或未知欄位。新增時兩者相同，修改只換updated；管理回應在外層展示，公開不輸出歷史。普通CSV不接受歷史，系統按當次時間／CLI操作者產生；備份保留完整值。users.createdAt與audit事件欄位獨立保留。

| 物件 | 欄位與規則 |
|---|---|
| Photo（people.portrait） | url必填1–2048；metadata為ImageMetadata，省略則使用預設描述物件；沒有width／height |
| ImageMetadata | mimeType預設image/png，允許image/svg+xml、image/png、image/jpeg、image/webp；alt/credit預設空字串、最多500；caption字串或null，預設null |
| AssetMetadata（assets.metadata） | 同ImageMetadata，mimeType另允許application/pdf；purpose為group_photo／other（預設other），group_photo限圖片，首頁只回合照；未知欄位（包括width／height）拒絕 |
| Author | personId為已存在people.id或null（預設null）；name必填1–500；不保留貢獻占位欄位 |
| Venue | name字串預設空字串；shortName最多500，預設空字串 |
| Membership | role必填1–500；isCurrent預設true。這是成員身份，不是系統權限 |
| Link | label必填1–500；url必填1–2048，遵守上述URL規則 |

“成员与校友”将简介和照片分别保存到 `people.bioMarkdown` 和 `people.portrait`。选用资源库图片时把网址和图片描述写入 `portrait`，不存储资产 ID 或合照用途。两条记录可以共用同一文件，各自的描述独立维护。API 已将照片解析为对象，未设置时返回 null。职衔取自 `people.title`，同名校友各自独立。

管理页保存和 CSV 新增都检查姓、名、链接名称、论文标题及作者署名是否仅含空白。本地文件按每条引用核对用途、后缀和文件头。已存在的 CSV 记录按 ID 跳过，不批量清洗历史数据库或旧快照。

## 成员身份和账号规则

新成员及身份变更只接受下列值。`isCurrent` 为布尔值，先列 true 再列 false。允许多重身份。旧 `faculty` 在 API 读取时映射为 `professor`，下次保存写入新值，启动不会重写数据库。其他历史自定义身份允许原样读取和保留，修改身份列表时须改用正式选项。职衔 `title` 独立保存。

| role | 身份 | isCurrent |
|---|---|---|
| professor | 教授 | 在组 / 已离组 |
| phd_student | 博士研究生 | 在读学生 / 已毕业 |
| masters_student | 硕士研究生 | 在读学生 / 已毕业 |
| undergraduate | 本科生 | 在读学生 / 已毕业 |
| postdoc | 博士后 | 在组 / 已离组 |
| research_assistant | 研究助理 | 在组 / 已离组 |
| visiting_researcher | 访问学者 | 在组 / 已离组 |

新建账号和改密时，要求 8–128 位，大小写字母、数字和符号至少三类，拒绝常见弱密码和账号名。已有密码按原哈希验证。重复设置相同启用状态不改 version 或 authVersion。变更状态和密码才撤销该账号的会话。

## 姓名、關聯與順序

name固定為givenName＋空格＋familyName；englishName獨立保存英文名，可為null或空字串；不參與排序、組合name或論文署名。公開頁面可顯示為name (englishName)。people列表及管理選項按NFKC正規化、casefold、去首尾空白後的姓、名，再按原始ID排序；中文不猜拼音。

alumniSince例如"2026-06"，只保存年月，沒有日或時區；未畢業或未知為null，不使用空字串、完整日期或純年份。省略輸入預設null，PUT省略會清空。填寫資格依memberships判斷：至少一項身份且全部isCurrent=false。空身份視為未確認，任何現任身份或混合身份均只能null，role文字為alumni也不例外。校友可保持null。轉回現任須同次清空日期，否則拒絕整筆；不自動改身份或清除日期。管理API、CSV預覽／套用、初始化、備份恢復及讀庫驗證共用此規則。

唯一可寫關聯是`publications.authors[].personId → people.id`。內部作者指定ID，外部作者為null；署名name獨立保存，成員改名不改論文署名，不按同名自動匹配。缺失ID或刪除被引用成員整筆拒絕，無級聯刪除。

候选成员、PDF 查重指纹及 `confirmDuplicate` 仅在编辑或上传时使用，不写入 SQLite、CSV 或备份。标题与来源编号没有唯一约束，确认后可保留同名的不同论文。沿用现有 SQLite10，无须迁移。

publicationIds只在管理回應展示，公開詳情直接回publications而不重複回ID陣列。兩者在同一快照反查，約O(成員＋作者總數)，同篇去重，不快取或另存清單。users與people不自動綁定；created.by／updated.by／audit.actor為操作者文字，非SQL外鍵。

論文內部rowid升序，公開／管理列表、個人論文及publicationIds按入庫倒序；首頁取前三篇。UPSERT保留位置，改標題／年份不移位。CSV依列序新增，最後新增列排最前；既有ID跳過。備份同序保存／恢復，不自行VACUUM、重建或重排表。

## PDF與容量

pdfPath為null或同源`/assets/papers/paper-1.pdf`。長度1–2048，目錄僅英數／底線／連字號，檔名以這些字元開頭、其餘可加點，PDF副檔名不分大小寫。拒絕外站、./assets/、空字串、空格、百分號、query、fragment、反斜線及..目錄。實體檔案存volume的public/assets，由官網Nginx唯讀提供；管理接口可上传及按记录 ID 读取。新论文文件按 `/assets/papers/年份/文件名.pdf` 保存，纯资料编辑不移动文件。

成员照片仍存 `people.portrait`，论文文件仍存 `publications.pdfPath`。`assets` 只保存其他资源和首页合照，不重复建立人员或论文文件行。列表的 `fileSize` 为实时文件大小。回收站和上传日志在卷内私有目录维护，未增加业务表或字段。`audit.action` 新增 `file.restored` 和 `file.renamed`。

30人／300篇是估算，不限兩者總筆數；assets/users各1000筆保護。每表解碼JSON與備份CSV各≤32MiB；單筆業務JSON≤252KiB，預留4KiB給HTTP包裝。API、CSV預覽／套用、初始化、恢復共用容量驗證，超限不提交。audit可分頁及串流封存，完整備份超限時先封存歷史。

SQLite10／LABSQL10不隱式遷移舊資料。init只建空庫，根目錄lab.json僅為私人參考；明確seed可把指定前端首次來源轉成三類CSV，再由同一匯入器新增。public/site.json僅保存固定頁面設定，不增加SQLite表或複製成員／論文；一般CSV只新增三類內容，帳戶／審計只在完整備份內。編碼、缺檔檢查及備份步驟見[OPERATIONS](OPERATIONS.md)。
