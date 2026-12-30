# 架構與核心要求

Python 3.14／FastAPI／Pydantic／sqlite3，原生HTML／CSS／JavaScript管理頁。維持八個功能模組與三個管理靜態檔，不增加重複多層架構。公开契约 8.1.0、管理契约 9.2.0、URL前綴/api/v1、SQLite格式11、LABSQL11備份。

本文只記設計與不可破壞的規則。完整[API](docs/API.md)、[欄位字典](docs/DATABASE.md)、[操作步驟](docs/OPERATIONS.md)及[實際檢查狀態](docs/IMPLEMENTATION_STATUS.md)各自維護，不在多份文件重複欄位定義。

以前端現有版面與展示需求決定內容欄位，後端提供所需資料，前端對接API；不為沿用舊資料模型而修改頁面樣式或保留沒有用途的內容欄位。帳戶、審計、編輯版本及備份屬於運作需求，仍需保留。

## 模組與閱讀順序

| 模組 | 職責／主要入口 |
|---|---|
| lab_backend/models.py | Pydantic模型、姓名排序、作者關聯及公開欄位；先讀此檔 |
| lab_backend/store.py | SQLite交易、CSV與容量驗證；Store.read/change/replace |
| lab_backend/public.py | 首頁、成員列表、單人詳情、論文列表四個GET |
| lab_backend/content.py | 三类 CRUD、编辑版本、媒体文件提交和回收站 |
| lab_backend/auth.py | Argon2、Cookie Session、帳戶及審計；build_user供網頁／CLI共用 |
| lab_backend/application.py | 兩個API入口、請求邊界、錯誤與健康檢查 |
| lab_backend/config.py | 環境設定，不在匯入時初始化資料 |
| lab_backend/cli.py | 空庫初始化、帳戶恢復、CSV、資料庫備份／恢復 |
| scripts/convert_media.py | 独立的媒体转换命令，通过标准输入输出传递字节，不读账号、业务数据或上传路径 |
| scripts/maintenance.py | 公開檔案安裝、固定設定白名單、缺檔、靜態備份／恢復及監測 |
| scripts/prepare_initial_data.py | 明確將前端首次來源轉成CSV＋公開檔案bundle，不開資料庫 |
| scripts/sync_contracts.py | 真實路由→OpenAPI→公開前端型別 |
| admin_frontend/admin/ | index.html、app.js、style.css。工作台、页面文字、成员与校友、论文、资产、管理员账号、操作记录、回收站、账号与密码共九个功能页 |

閱讀一次請求：`public.py → Store.read → 公開白名單 → JSON`；寫入則是`content.py → Store.change(operation) → 交易內授權／版本／關聯／容量檢查 → 內容與審計一起提交`。回呼operation執行時已持寫鎖。

Pydantic的`str | None`表示可空值，`Literal`限制選項，`Annotated/Field`限制長度與格式。業務模型、儲存歷史及公開投影分開，避免輸入操作者或洩漏私有欄位。管理页按成员、论文和资产分别组织表单，field 统一处理必填标识；accountForm共用帳戶表單，api統一Cookie／CSRF／錯誤。epoch/view阻止舊請求覆蓋新頁面；儲存期間鎖定欄位，失敗保留輸入。

### 契約同步

開發環境使用Python3.14及requirements-dev.lock；以下在專案根目錄執行，不是VPS部署步驟：

```sh
python scripts/sync_contracts.py --check  # 僅比對兩份OpenAPI及前端型別
python scripts/sync_contracts.py          # 模型／路由變更後，明確重新生成
python scripts/check_basics.py            # 僅檢查匯入、契約及設定，不改檔
node public_frontend/contracts/check.mjs  # 比對合成回應及官網頁面資料
node tests/legacy_source/check.mjs         # 檢查舊初始化來源的合成樣例
python -m unittest discover -s tests       # 暫存雙庫、程序內 ASGI 與部署命令替身
python3 -B tests/offline_browser.py        # 選用，需本機已有 Playwright 與 Chromium，不啟動 HTTP 服務
```

這些工具不啟動服務或讀取業務資料。生成會更新public_frontend/contracts/public-api.d.ts；該檔與前後端程式由同一Git倉庫管理，可一起提交，不能手改生成型別。

前端回歸可用 `node --test tests/*.test.cjs` 執行。跨前後端用例透過 [測試程式](tests/sqlite11_bridge.py) 將合成 SQLite10 雙庫複製升級，把程序內 ASGI 回應交給兩端的頁面函式，再以實際表單 JSON 驗證儲存結果。Node 會使用 `PYTHON` 指定的直譯器，或專案的 `.venv/bin/python`，兩者均無時使用 `python3`。測試資料和授權憑據只在本機測試程序及暫存目錄內使用，登入憑據不傳給 Node。

## 資料與交易

SQLite是業務內容唯一執行來源，每次API請求開新快照，只讀呼叫端明確要求的表，無靜態JSON回退或回應快取。content/content.db保存assets、people、publications；private/admin.db保存users、audit，共5表46欄。users為登入身份，people為網站成員，兩者不自動綁定。

- 每次交易先固定快照，核對已掛載資料庫的 `application_id`、`user_version` 與 `sqlite_schema` 中的建表定義。只快取程式預期的結構。欄位順序有差異時按實際順序重新比對，缺少約束或混入舊欄位就拒絕使用該庫。公開服務只檢查內容庫，單獨查帳戶無須掛載內容庫。內部 `/readyz` 檢查本入口需要的庫，`/healthz` 只檢查程序。
- init只建空庫；內容經管理頁或明確CSV匯入。根目錄lab.json是真實私人參考，不讀取、複製、提交Git或放進Docker。使用者指定public_frontend/dist/data/lab.json及dist/assets為首次來源，seed僅在明確執行時掛唯讀來源，轉成CSV與公開檔案bundle；原始JSON不入Git，兩者不入映像、不在啟動時讀取。檢查只用合成資料。
- seed診斷只輸出例外類型、固定錯誤代碼及白名單提示；JSON語法錯誤可附行／欄數，不輸出原始例外、姓名、ID、來源中的實際檔名／路徑或Pydantic輸入。未知錯誤維持泛化；診斷改善不放寬來源驗證、檔案型別或既有輸出不得覆寫的規則。
- 靜態引用檔以lstat檢查型別及符號連結，讓權限錯誤保留為permission_denied；避免Python3.14的is_file回傳False而將目錄不可進入誤認為缺檔。seed掛載的dist本身及其子目錄須讓UID10001可進入，檔案可讀；不自動更改主機權限。
- 全部內容儲存即公開，無草稿／發布／封存。管理页的页面文字使用同源预览框加载官网 HTML、脚本和样式。管理接口只返回公开数据供展示，保存时只接受文字字段并更新 public/site.json。保存时复核文件指纹和账号，复用备份锁、私有暂存和审计日志，提交后原子替换。官网只读展示。其余固定设置由维护工具管理。没有研究方向、招募、新闻或通用网站设置 API 及相关数据表，也没有 UMPASS 或常驻媒体进程。
- 每人必填一個 `role`，SQL NOT NULL 和 CHECK 限七種代碼。只有 `alumniSince` 決定在組或校友。清空即寫入 NULL，填寫限 0001-01 至實驗室 UTC+8 當月。管理頁從伺服器毫秒校準月份，輸入、跨月和提交時重驗。後端模型覆蓋 API、CSV、初始化、恢復及升級。SQLite10 升級只在新卷的完整副本進行，初始化只用於新庫。
- 姓名分姓／名，照片存people.portrait。唯一可寫關聯是authors[].personId；publicationIds在同一快照反查，不雙向重複保存或依同名配對。公開不輸出created/updated或其時間，不暴露操作者。
- 姓氏寫入時轉為大寫，官網將選填的 englishName 排在名字和姓氏之前，已存在的同一前綴只顯示一次；公開個人頁直接回相關publications，publicationIds只留在管理回應。首頁只回metadata.purpose=group_photo的全部合照；已移除people.slug/sourceUrl/affiliation及publications.slug；管理歷史與版本仍保留。
- 論文內部按rowid升序讀取，API／管理列表／反查倒序，已恢复的论文按重新入库排序。UPSERT保留位置，CSV依列序新增，備份／恢復保持內部順序；不得自行VACUUM、重排或重建表。
- 30人／300篇是估算而非筆數上限。每表解碼及CSV各32MiB、內容單筆JSON252KiB；提交與離線預覽共用限制。審計分頁、串流封存，累積量不阻擋登入。

三张内容表使用 `version`，管理接口保持外层版本。实际修改才递增。会议名称和简称为两个可空文本列，标签存 JSON 字符串数组。官网按接口顺序展示完整论文清单。只有后台提供不区分大小写的部分文字搜索和精确标签筛选。成员照片列为可空地址，历史说明仅含 id、at、suffix。图片不保存替代文字或来源，只有合照和一般图片保留说明。PDF 和普通外链保留显示名称、来源及说明。

管理写入以 admin.db 为主库。涉及内容时通过 ATTACH 加入 content.db，使用同一连接、BEGIN IMMEDIATE、DELETE journal 和 FULL synchronous，内容与成功审计一起提交。只修改账号和审计时使用同样的事务设置，仅打开私有库。SQL 值通过参数绑定，表名取模型白名单。密码哈希在写事务外计算，授权与版本在事务内复核。

公开入口使用 mode=ro 和 query_only，固定快照后发现内容库 journal 即返回 503。由管理程序在原环境、原挂载路径恢复，禁止手动删除日志。仅支持单台 Linux、本地 POSIX 文件系统和单一 admin worker。admin.lock 让管理服务与离线维护互斥。

## 管理后台、媒体和事务

“成员与校友”统一编辑身份、照片和简介。原 `#/profile` 书签转到成员列表。管理员账号与成员没有绑定关系。编辑器支持可视化和原文两种方式，预览只渲染官网支持的 Markdown 子集，原始 HTML 当作文本。仅换照片时保留原始简介。单人资料导入只在浏览器解析简介，不能指定成员 ID、版本或账号。

新增成员时，`match_references` 从同一个数据库快照读取名册和原署名。管理页与论文编辑页共用姓名规则。只预选唯一匹配项，缩写及歧义留给人工判断。保存时 `link_papers` 在写锁内验证整批创建标记、署名顺序、归属及同名变化，仅向当前作者位置补上成员 ID。其他篇的历史署名变化不能撤销未受影响的勾选。每篇论文先追加一条审计，成员审计放在最后，供文件日志核对。任一冲突整笔回滚，重试前仅刷新受影响论文的候选。

内容编辑的版本冲突按原记录、当前输入和最新记录进行比较。需要选择的字段在对话框内逐一确认，最终仍以服务器版本保护提交。断线或写入超时后使用表单原 ID 查询，避免重复新增。表单、候选和文件只保留在当前页内存。

成员表单按原版本一次提交全部可写字段。保存成功后重新读取列表，其他窗口的旧版本会触发 409。新上传与选用本人历史照片互斥。历史照片存放在私有目录，以成员 ID 和创建标记确认归属。删除成员时历史照片随记录移入回收站，单独恢复历史照片不更换当前头像。独立的 `personal_frontend/dist/` 使用静态内容，由网关按域名提供，与成员 API 分开。

论文编辑器在浏览器中读取新选 PDF 的文档属性和首页文字。网关构建时下载固定版本的 [PDF.js](https://mozilla.github.io/pdf.js/getting_started/) 并核对 SHA256，登录后的管理端按需从同源 `/pdfjs/` 加载模块、Worker 和字符映射。识别时只传入本地字节，不渲染页面、不访问论文中的链接、不调用外部识别服务。首屏文字提取限制为 4000 个文本块或 64000 个字符，15 秒超时后可手工填写。图片扫描件没有 OCR。

标题、作者、年份、类型、会议或期刊名称及简称、来源网址都是可修改的候选值。换文件时撤销未改动的预填值，保留人工编辑和已有记录。离开页面、取消选择或退出登录即中止读取。

手动输入、批量添加和 PDF 预填共用成员候选。只有点击“批量添加”时，浏览器才为新行自动选择成员。匹配时忽略大小写、空格和标点，接受姓名顺序互换、英文名配姓、带或不带英文名的全名。先核对整批，只有姓名唯一匹配、该成员未被其他行占用且没有跨行候选冲突时才自动关联。历史署名参与排查同名，单凭历史署名只能提示候选。改写署名使匹配失效时，清除这次自动选择，保留手动选择和已有记录。搜索仅筛选当前行的下拉选项。保存论文时才提交原署名、顺序和关联的 `personId`。

选中 PDF 后，浏览器先按标题、DOI 或 arXiv 编号提示可能重复的论文。点击保存后，管理 API 在锁外计算上传原件与压缩结果的 SHA256 指纹。写事务内核对最新记录，仅对大小相符的本地论文文件计算指纹。比较时忽略 qpdf 交叉引用流字典中可能随压缩变化的文件编号，备份校验仍使用文件原始字节。疑似重复时返回 `409 pdf_duplicate`，不提交记录或新文件。明确确认只跳过本次重复提示，仍校验登录权限、版本、文件内容和文件名。重新导出或不同排版的 PDF 可能无法识别。

工作台只请求一次 dashboard，在同一数据库快照聚合计数和最近五条日志，不扫描私有回收目录。回收站仍按其自身筛选条件统计。资产页按标签请求文件摘要，编辑时只读目标记录。操作记录页独立读取关联选项。账号操作使用账号标识，登录等无目标的记录显示“—”。缩略图延迟加载，按主键只读目标记录，同一快照校验账号。登录、创建管理员和修改密码时，按住眼睛才显示当前密码框的内容。松开、失焦、切换标签或提交时恢复遮挡。

单个管理进程在内存保存每个账号的唯一有效会话。以高强度随机 Cookie 的 SHA-256 摘要为键，值包含 userId、csrfToken、issuedAt、lastActiveAt、expiresAt、version。使用单调时钟，满 8 小时或闲置满 30 分钟即失效。每次成功登录同时轮换 Cookie 和 CSRF，账号提交及会话替换串行执行，失败登录保留原会话。登出只撤销请求携带的令牌。会话不落盘、不进入备份或日志。服务器只通过登录 Cookie、身份响应和期限头提供客户端必需的数据。

每次请求和写事务再查 active 与 version。账号版本同时用于并发检查，无法独立登录。密码修改、停用、账号恢复均递增版本。重新启用、重启管理进程不会恢复旧会话。成功的管理业务请求更新闲置时间，轮询 `/auth/session` 只读取剩余秒数。

管理界面先加载登录页和必要静态文件，确认会话有效后才生成工作区。登录后根据服务端返回的剩余秒数定时退出，活动页面每分钟核对一次会话。最后五分钟显示倒计时。主动继续登录会先比对身份和 CSRF，再通过业务请求延长闲置时间。即将到达绝对上限时提示先保存，后台轮询不延长会话。退出、收到会话失效或账号停用响应时清空内容并释放暂存预览。所有系统提示使用简体中文，保留用户录入的原文。

账号或密码错误只在表单内显示红字。技术故障在右上角显示非阻塞提示，标题始终为暗红色。底部横条随 20 秒倒计时逐渐缩短，由绿色经过金黄色变为红色。触屏展开技术详情、鼠标悬停、键盘焦点在提示内或标签页隐藏时暂停，横条保留当前长度和颜色。所有暂停条件解除后按剩余时间继续。新提示替换旧提示并重新计时，手动关闭、切换管理页面或退出时清空。可展开和复制的技术详情仅含操作、错误代码、时间、HTTP 状态和请求编号。重复上传、文件重名和恢复冲突等需要管理员决定的操作仍须明确确认。

管理接口共 19 个操作模板。普通写入使用 JSON。上传的业务信息放在 multipart 的 payload，单个文件和回收站标识互斥。网关只为三类内容通道放宽到 11 MiB，管理程序接收正文前核对账号、Origin 和 CSRF。业务 JSON 限 256 KiB，原文件限 10 MiB。进程内同时只接收一个上传，转换时不占用 SQLite 写锁。登录按账号限定十分钟窗口内最多六次失败，另保留网关来源限流和 Argon2id。新密码最低 8 位，四类至少选三类，仍建议使用密码管理器生成至少 15 位的独立长密码。

- 图片使用 Pillow 解码、按方向校正并重新编码成静态 WebP，头像最长边 1200，其余 3200，输入限制 2500 万像素。SVG 先限制 XML 结构和资源引用，再由 librsvg 从标准输入渲染，原始 SVG 不入库。已有品牌 SVG 不变。
- PDF 用 pikepdf 检查结构、动作、脚本与附件。拒绝加密或损坏文件。检测到签名结构时保留原字节，不验证签名真伪。其他文件启用对象流和 Flate 重压缩，只采用通过二次检查且更小的结果。无损优化不保证缩小。短时子进程限制 CPU、运行时间及 Linux 地址空间，仍需及时更新解析库。
- 当前个人照片写入 `public/assets/portraits/<成员ID>/`。历史照片和说明写入 `private/portraits/<归属标识>/`，标识取成员 ID、创建时间和创建人的 SHA256。仅管理媒体 API 可按成员 ID 和历史照片 ID 预览私有副本。换照由操作日志协调，审计确认提交后先建立私有副本，再清理已无引用的受管旧文件。历史照片长期保留，主动删除才开始计算回收期。
- 其他后台文件放在 `public/assets/{groups,images,documents}` 及 `public/assets/papers/年份`。原始文件名不决定路径。管理媒体 API 只读取本地普通文件，不抓取外部 URL。成员表单对当前站内图片的预览由下文的 Nginx 规则处理。
- 写入与备份共用 `private/backup.lock`。锁内按最新数据库重查权限、版本、引用和容量。转换结果先写 `private/upload-temp`，将本次审计 ID、增删路径及恢复项目写入 `private/upload-journal/pending.json`，再通过同卷硬链接创建不可覆盖的新文件。提交 SQLite 后更新 `private/managed.json` 并回收旧文件。文件系统和 SQLite 之间没有跨系统原子提交，故障期间可能暂时存在多余文件。
- 每次写入单独核对照片、图片资产、文档或论文的用途、后缀和本地文件头，复用已有路径也要检查。成员的站内链接可以指向图片或 PDF，逐条读取其实际文件，不能用本次暂存的头像代替。回收时也保留这些链接引用的文件。外部地址只检查 URL，不请求外站。首次导入先验 CSV，安装静态目录时复核文件。保存与 CSV 新增使用同一套非空白规则，不批量重写历史记录。
- 管理服务启动和下一次内容变更前对照审计 ID 恢复文件事务。只有管理服务可在有待处理日志时取得恢复权限。离线维护取得锁后先检查日志，归档及整库替换还会在写事务内复查。未恢复前暂停快照。旧版已丢失审计事件时，不删除仍被业务内容或固定设置引用的文件。
- 记录删除先在 `private/trash/records/` 暂存原记录、关联和受管附件的硬链接，提交后才显示摘要。成员删除只清除论文对应的 personId，保留署名及次序，增加关联论文版本。没有其他内容或固定设置引用时才移除受管公开路径。初始化和品牌资源保持原样。
- 恢复通过相同文件锁、日志和数据库事务处理。按原创建标记和署名位置核对关联，遇到重用的 ID 或文件名不覆盖。回滚只撤销该次新建的硬链接。单独文件继续沿用原回收位置。保留期为 30 天，过期立即不可读，服务启动及每 24 小时清理。私有回收站不进入官网或定期快照。
- 公开成员名片由存储列投影而成，年月决定 status，身份决定只读 title，成员照片只返回地址字符串或 null，简介只在详情返回。首页与 News 仅查询合照。管理表单本地校验年月，静态检查与后端契约核对，不依赖运行时 schema 请求。
- 整站快照最长等待文件锁 10 秒。失败尝试通过独立的状态锁写入 `private/backup-status.json`，保留上次成功时间和完整版本的配对信息。操作记录的 JSON 字节数达到 24 MiB 时，工作台、操作记录和内部监测提示手动归档。筛选不影响整表预警，不自动清除记录。
- 静态备份上限 10 GiB，含受管文件清单、成员历史照片及文件校验值，排除私有回收站和上传暂存目录。完整恢复读取清单，缺少清单的旧备份或只使用内容 JSON 重建时默认保护全部原有文件。

## 部署與安全

```mermaid
flowchart LR
  B[公開瀏覽器] -->|正式 80 轉 443／測試 80| G[gateway 共用Nginx]
  A[管理瀏覽器] -->|HTTPS 27182／測試HTTP 27181| W[Cloud來源IP限制]
  W --> G
  F[DF3 工作人员] -->|活动 HTTPS 21425| G
  G -->|仅活动模式 df3_net| J[独立 DF3 项目]
  G -->|www.ye.wang| H[个人站静态文件 /srv/personal]
  G -->|实验室官网四个 GET／frontend_net| P[public-api]
  G -->|登入及管理／admin_net| M[admin-api]
  G -->|唯讀public子目錄| S[assets及site.json]
  M -->|上传及回收媒体| S
  T[tools按需維護] -->|寫入與配對備份| S
  P -->|唯讀content子目錄| C[(content.db)]
  M -->|讀寫| C
  M -->|讀寫| D[(admin.db)]
  subgraph V[Docker named volume：lab-backend_lab_data]
    C
    D
    S
  end
```

三個常駐容器、兩個映像：gateway提供实验室官网、个人站、后台和反向代理，public-api與admin-api共用Python映像但分開運行。兩API無主機端口，只監聽容器8000；public-api只連frontend_net、唯讀掛content子目錄，admin-api只連admin_net、掛完整volume到/data且可寫兩庫。gateway連兩內網，但只唯讀掛public子目錄，不能讀SQLite或private；tools按需維護或watch成為第四個常駐容器，不開listener、不掛Docker socket。

公開及管理入口使用不同listener與靜態根目錄：公開只代理固定四個GET到public-api，清除Cookie／Authorization、隱藏Set-Cookie，其他API及未知檔案路徑404；管理只代理auth/admin到admin-api，保留Cookie與CSRF。不能以公開端口、更換Host或改URL繞到管理路由。兩套請求限流、body限制及CSP各自保留，標頭不因Nginx的server繼承而互相污染。共用入口是明確的部署取捨：共用 Nginx 程序及站點私鑰，兩個入口有共同的故障與金鑰暴露風險，入口重啟同時影響官網與管理頁；兩個API的程序、網路及資料權限隔離仍保留，不能宣稱與兩個獨立Nginx完全等同。

管理页可预览已公开的站内图片。管理入口保留只读的 `/assets/` 图片路径，仅支持 SVG、PNG、JPEG、WebP。Nginx 通过内部 [auth_request 子请求](https://nginx.org/en/docs/http/ngx_http_auth_request_module.html)核对现有 Session，通过后才读取图片，禁止跟随符号链接。该路径不能读取 PDF、站点配置或回收站。管理页不加载外站图片，官网入口仍独立提供公开文件。

lab.sh 固定 Compose 專案名 lab-backend，使用 --env-file /dev/null，沿用既有 volume 與 lab-content 網路。正式 gateway 的 80→8080 只回應轉址，443→8443 按域名提供两个公开站点，27182→27182 提供管理頁。顯式使用 `lab.sh http` 時，80→8080 按域名直接提供两个测试站点，27181→27181 提供測試管理頁。管理端口內外相同，官網容器使用非特權端口。兩種模式均無需設定 .env、ADMIN_HOST 或 LAB_ADMIN_ORIGIN。

管理入口取消固定Host白名單，可用實際IPv4或域名訪問，不再因ADMIN_HOST不符直接關閉連線。帳密與來源限制仍有效：每個非GET請求的Origin須等於部署模式的協定加實際Host（包含端口），拒絕缺少Origin、跨域、錯協定或錯端口；不信任X-Forwarded-Host／Proto或任意客戶端轉發IP。除登入外，寫入另需Session內的CSRF token。這是同源驗證，不是預先核准域名；任何解析至VPS的域名可打開登入頁，來源存取由Cloud控制，HTTPS瀏覽器仍須驗證憑證域名。

HTTP模式由Compose設定LAB_HTTP_TEST=true，使用lab_session_http_test、不設Secure，保留HttpOnly、SameSite=Strict、8小時絕對期限及30分鐘閒置期限、Argon2、每次帳戶狀態檢查及登入限流。正式模式明確false，使用__Host-lab_session與Secure，Origin必須https；模式錯拼拒絕啟動。LAB_DEV僅作loopback開發，不與HTTP測試同開。HTTP不加密帳密或Cookie，只供受控測試；HTTP不發HSTS、不跳轉HTTPS。切換模式／重啟後需重新登入。

public匿名唯讀、admin登入可寫，無MD5、預設帳密、匿名註冊或恢復後門。停用／改密碼撤銷Session，兩個密碼運算併發額度及公開欄位白名單保留。身分檢查先於body解析，JSON拒絕未知欄位、重複鍵及非有限數字；管理 JSON 上限 256 KiB，只有内容 POST/PUT 支持上传。UI隱藏不能代替後端授權，完整防爆破及正式安全驗收仍待完成。

所有容器非root、唯讀rootfs、cap_drop=ALL、no-new-privileges並限制資源。gateway只在/tmp存設定與暫存，映像內自有程式／設定root擁有、目錄0755與檔案0644，切換USER10001後檢查可讀性；不改主機來源、TLS或volume權限。不以root執行或chmod777排錯。gateway 只打包管理三档和品牌标志、官网五档、个人站白名单文件及部署配置，排除实验室初始化 JSON、初始化资产及私有数据；固定site.json及實體圖檔／PDF來自volume。

全專案只維護根.gitignore與.dockerignore。兩個映像共用根context、預設排除全部再逐檔放行程式，新增建置依賴須同步白名單。原始來源只在seed時唯讀掛載，不經builder；舊.env仍忽略且不自動刪除。沒有獨立DB容器，不在啟動時自動初始化或重建；不刪volume或journal排錯。單台Linux本機檔案系統，VPS 使用 Docker／Compose、Ubuntu cron 與維護控制台，不安裝主機Python或systemd排程；SSH關閉前須確認救援入口。

來源IP僅由Cloud防火牆／安全組管理，程式無IP清單。部署前限制管理端口、確認規則套用實際VPS／網卡；非標準端口不能取代登入或防火牆。僅IPv4直接連VPS，不經CDN或額外代理、不配置AAAA；驗證允許與不允許的來源，不能只看UFW。

公开入口按 Nginx 的 `server_name` 选择站点。实验室官网是默认站点，个人站只匹配 `www.ye.wang`，共用公开监听地址和 TLS 配置。个人站只以 GET／HEAD 读取 `/srv/personal/` 的页面、样式、照片、字体、许可和搜索引擎文件。禁用脚本和 API，未匹配路径返回 404。实验室数据卷及定期备份不包含个人站，恢复时从对应 Git 版本重建 gateway。

可以先部署新网关，待个人站 DNS 生效后执行一次 `lab-tls renew --add-www`。安装成功前继续维护原证书。扩展证书使用单独缓存，正常续期根据已安装证书识别域名，保持一条 cron。一个挂载损坏时使用另一份证书判断。两份均无法识别站点名时自动续期停止并记录失败，避免旧缓存使个人站意外失去证书覆盖。首次扩展失败回滚后，重新执行添加命令。启用后每个域名的解析都会影响整张证书续期。

正式 HTTPS 的基础证书覆盖 `casino.ye.wang`、`crab.ye.wang`、`ye.wang` 及 SAS 公网 IPv4。个人站启用后同一张短效证书额外覆盖 `www.ye.wang`。官網在 443、管理頁在 27182，各自呈現相同憑證。完整鏈及私鑰安裝到 secrets/public-tls 與 secrets/tls，兩處均唯讀掛載至 gateway。Cookie 可跨同主機端口，公開代理清除 Cookie，管理寫入仍檢查含端口的 Origin 及 CSRF。憑證私鑰、Cookie、執行庫／journal、匯出及備份須留在私人儲存。

正式模式在啟動、換證及還原憑證時，從各入口的公開憑證取得允許轉址的網站域名及 IPv4。已知主機上的明文 GET／HEAD 在 80 回應 301 到同一主機的 443，在 443 或 27182 誤用明文則回應 302 到原 HTTPS 入口。兩者均保留路徑與查詢字串。未知主機和明文寫入回應 400。測試模式直接提供明文內容，無需憑證或轉址設定。

[DF3 临时入口](docs/OPERATIONS.md#df3)单独叠加一份 Compose 设置。只有网关加入内部网络 `df3-ingress`。活动命令只读挂载单独的 `/etc/nginx/df3.conf`。活动容器在临时主配置增加一行 `include`，原跳转文件和网站模板保持原位。HTTP 测试和一般部署均不加载活动配置。入口仅接受证书对应的公网 IPv4 和 21425，保留带端口的 Host 及浏览器 Origin，对 `df3_session` 和 `df3_device` 分别校验，只转发恰好 64 位小写十六进制的值。退出后即使只剩设备 Cookie，重新登录时仍可识别原设备。使用 Docker DNS 按请求解析 `df3-app:3000`，该应用离线不影响网站重载。网关共用证书，Cookie 仍可能跨相同 IP 的端口传送。活动数据独立于 Lab 卷和备份。

SQLite11 同卷更新由 [update.sh](deploy/update.sh) 核对程序提交、运行映像、监测容器、备份工具标签、卷指针及 Compose 设置摘要。先保留旧映像，切换时用私有中断标记和单次重命名保存版本记录。回退保留同一数据卷上的新业务数据。变更存储格式或部署拓扑需独立处理。详见[程序更新与回退](docs/OPERATIONS.md#release)。

网关建置时为官网四个程序文件生成共同的内容指纹，HTML 和相对模块导入取同一版。仅指纹路径长期缓存。管理预览使用同一份 HTML 在替换指纹前的副本，原始相对路径由后台映射到受会话保护的 `/preview/`。预览切页只使用管理接口提供的数据，不读写官网论文列表的浏览历史。按监听端口、站点、状态码及路径限定公开图片和普通程序的重新验证，其他响应默认禁止缓存。压缩仅开启在实验室官网静态区。

主機檔案以部署專案根目錄為界。`deploy/host.sh` 明確安裝兩個 root 私有副本至 `secrets/bin/`，由系統 cron 用絕對路徑執行。腳本依自身位置定位專案，從 `secrets/host/` 讀取設定、使用主機鎖及維護 ACME 快取。只把兩個既有 PEM 子目錄掛給 gateway。主機維護備份分別存入 `maintenance/upgrades/`、`maintenance/scripts/`、`maintenance/cron/`，與定期清理的 `versions/` 分開。上述私人目錄均不加入 Git 或映像。Docker 命名卷、系統 crontab 與日誌仍由各自服務管理。舊主機搬移需明確套用，保留原鎖與快取，詳見[主機檔案集中管理](docs/OPERATIONS.md#host-files)。

`deploy/tls.sh` 使用 Docker lego 的 `shortlived` profile 申请同一张证书，IPv4 取自 `secrets/host/ip`。`issue` 處理首次簽發，`renew` 處理線上換證及續期，兩個動作共用同一套設定。SAS 上的 root cron 每 6 小時執行一次 `renew`，剩餘約 72 小時時續簽。上線後，443 只將專用的 `acme-tls/1` 握手分流到 edge 網路的臨時 lego，正常流量由 gateway 官網 TLS listener 處理。管理入口直接處理 TLS。首次上線前才由 lego 綁定 443。工具持锁核对完整 SAN、信任链及配对私钥，再更新两处 PEM、平滑重载并检查每个名称和 IP 在两个端口的握手指纹。安裝失敗時用上一套 PEM 復原。[部署及切換步驟](docs/OPERATIONS.md#site-cutover)

续期脚本核对完安装或回滚结果后，再分别检查两处已安装证书的到期状态。`check-expiry` 可独立执行本地期限检查，不签发、不重载。临期、过期或无法读取时仅记录事件和入口类别。它不代表浏览器握手结果。

整站快照先記錄靜態檔清單，再在一個 SQLite 交易讀取內容、帳戶和審計。整組備份保存到資料卷外的私人版本目錄，包括可攜出的整站 site.json、含五表的 database.zip 與 public.zip。只有公開固定設定會由 gateway 提供。恢復先在新卷重建並檢查，部署者明確切換後才重建三個容器；原卷保留供退回。

備份排程固定在主機每月 1、11、21 日 02:30。主機鎖讓排程、手動備份與切卷依序執行。排程產生的 SQLite11 三件組先在暫存目錄還原驗證，成功發布後才清理超過三個日曆月的完整版本。依版本名的 UTC 時間換算實驗室日期，保留界線當日。手動備份與回退至 SQLite10 後的排程只新增版本。最長排程間隔為 11 天，監測在超過 12 天未成功備份時告警。

### SQLite10 離線升級邊界

`scripts/upgrade_sqlite.py` 專門讀取格式 10。日常 API 和維護工具只接受 11。離線工具持有原卷鎖，檢查兩庫的應用標記、DDL、完整性、待恢復日誌及容量。預覽只在卷外產生私有核對清單。成員及回收站的身份缺項、多項、未知、舊校友缺年月、未來年月或狀態不符時須逐筆核實，舊 faculty 正規化為 professor。整卷指紋將確認結果綁定到本次來源。

工具在空新卷內先複製全部普通檔和目錄，保留卷內硬連結，逐檔核對 SHA256。只在副本以跨庫交易重建三張內容表和 users，保留 audit 並追加升級事件。拒絕非 admin 舊角色，合併帳戶版本取原兩欄最大值。更新兩庫版本，核對原 rowid、內容、關聯及帳戶。所有圖片移除 alt 和 credit，成員現照和歷史照片移除 caption，其他圖片保留 caption，PDF 和外部連結的舊顯示名移至 displayName。固定設定與回收站同步轉換。備份和重建演練成功才寫入私有驗證記錄，切換前重新檢查兩卷。主機以單一私有指標選擇卷和映像標籤，啟動失敗一同退回。詳見[維護手冊](docs/OPERATIONS.md#upgrade11)。

定期備份使用含 LABSQL11 格式標記的免密碼 ZIP，資料庫備份含管理帳戶的密碼雜湊。備份放在專案根目錄的 versions/，該目錄限維護 UID 10001 和 root 存取（0700），各次版本為 0700、檔案為 0600。Git 忽略整個目錄，Docker 建置只納入白名單程式。舊 database.enc 仍用原密碼還原。靜態備份含assets與白名單site.json，以版本、DB SHA256與逐檔SHA256配對，拒絕穿越及符號連結並限制大小。這是完整性核對而非數位簽章；外部URL不連外下載。公開檔案僅SVG／PNG／JPEG／WebP／PDF，固定設定上限1MiB；首次安裝拒絕覆寫。CSV與靜態安裝是分開步驟，不宣稱跨DB／檔案原子提交；更換整個public目錄後force-recreate gateway以重新掛載subpath。

/healthz只看程序，/readyz讀內容，皆不經外部代理。tools從固定內網端點監測磁碟、備份失敗／過期／錯配及持續不可用，不依賴公開Host或外部HTTP代理。watch每60秒採樣，無主機排程；同volume備份仍須匯出異地。線上備份和 TLS 續期各用一條 root cron，外部通知與異地傳輸另行配置。操作步驟集中OPERATIONS，狀態只記已執行的檢查。

## 交付邊界

public_frontend作為本專案普通資料夾，與後端一起提交；三个前端由同一 gateway 提供。2026-11-19修正殘留gitlink，必要程式與目前契約以普通檔案納入主倉庫，部署設定集中deploy；索引暫存不代表已提交或推送。public_frontend/dist/data 及 public_frontend/dist/assets 不加入 Git，初始化來源另行受控提供。lab.sh在建置官網前檢查必要檔案，check_basics亦檢查Git索引，避免只有本機有檔案而部署副本缺失。已刪除的內附backend副本不恢復，正式後端只在根目錄lab_backend。設計預覽及舊來源契約只供本機參考，部署白名單不包含它們。公开路由及五表字段保持不变。管理端使用工作台汇总及回收站恢复接口，已取消运行时表单结构查询。契約若變更，仍須同步文件、OpenAPI、管理頁與生成型別。舊庫／備份不隱式遷移、覆寫或刪除。

本階段只允許語法／匯入、暫存目錄及程序內ASGI局部回歸；不啟動Docker、HTTP listener或部署。正式瀏覽器、安全、負載與故障恢復驗收延後，狀態只記實際執行結果。
