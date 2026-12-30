# 公開前端對接

公开契约 **8.1.0**，见 [OpenAPI](public-openapi.json) 和 [TypeScript 类型](../public_frontend/contracts/public-api.d.ts)。四条路由保持原地址。首页只提供合照，成员名片改用已计算的身份状态和扁平照片。升级时请一起更新 gateway 和两个 API，并刷新旧页面。

Docker 内网地址为 `http://lab-public-api:8000`。浏览器使用下表的同源地址，无须 Cookie 或 token。

## 四個頁面API

| GET後端路徑 | 官網同源代理 | 輸入 | 200輸出 |
|---|---|---|---|
| /api/v1/public/home | /api/home | 無 | Home |
| /api/v1/public/people | /api/people | 無 | PersonSummary[] |
| /api/v1/public/people/{person_id} | /api/people/{person_id} | path person_id | PersonDetail |
| /api/v1/public/publications | /api/publications | 無 | PublicPublication[] |

無body、query、伺服器分頁或搜尋；未知query目前忽略。person_id是1–200字元的穩定ID，英數開頭，其餘英數／底線／連字號，不按slug或姓名查找。直接回物件／陣列，沒有data/items包裝。

每次请求读取 SQLite，响应为 `no-store`。成员列表只读 people，首页只读 assets，个人资料与关联论文在同一个快照读取。30 人和 300 篇论文是性能估计，没有按这些数量截断响应。

## 返回字段

SQLite11 的公开响应始终返回下表所列的字段。选填文字空白时返回 `null`，空列表使用 `[]`。`name`、`title`、`status` 在成员响应中均为只读的计算结果。字段限制见[数据字典](DATABASE.md)。

| 类型 | 返回字段 |
|---|---|
| Home | `{assets: GroupPhoto[]}`，没有合照时为 `{"assets":[]}` |
| GroupPhoto | `{id,url,metadata}`。`metadata` 必含 `mimeType`、`caption`、`purpose` 和 `takenAt`。无说明时 `caption` 为 `null`。`takenAt` 为拍摄年月 `YYYY-MM`，例如 `2025-11` 显示为 `2025.11`。未填写时返回 `null`，首页显示占位文字 `YYYY.MM` |
| PersonSummary | `{id,name,englishName,title,status,alumniSince,portrait}` |
| PublicPerson | PersonSummary 的全部字段，加上 `bioMarkdown`、`interests: string[]`、`publicEmail`、`links: {label,url}[]` |
| PersonDetail | `{person: PublicPerson, publications: PublicPublication[]}` |
| PublicPublication | `{id,title,authors,year,type,venueName,venueShortName,tags,pdfPath,sourceUrl}`。authors 每项为 `{name,personId}`，名称与简称可为 null，tags 是字符串数组 |

### 展示规则

- 从清单打开论文时，浏览器在该历史项记录论文 ID、标题在视口中的位置和滚动距离。浏览器返回及详情页的 “All publications” 都等到新列表渲染后定位。原论文已移除时沿用滚动距离。历史项不保存 API 快照。
- 姓名链接覆盖整个成员卡片，可键盘聚焦并按 Enter 打开。长姓名在卡内换行，无照片的成员详情使用整行正文。
- Gateway 建置时对 lab.js、api.js、lab.css 和 gold.css 一起计算 SHA256。HTML 引用同一 `/release/<摘要>/` 下的文件，模块的相对导入沿用该目录。只有带指纹的公开程序可长期缓存。普通程序地址及公开图片每次重新验证。HTML、站点设置、API 和 PDF 仍为 `no-store`。

- Home 和 News 共用同一接口，合照按入库顺序返回，`purpose` 固定为 `group_photo`。`mimeType` 仅限 SVG、PNG、JPEG 或 WebP 的图片类型。首页不查询论文。
- 成员按姓、名和 ID 排序。`name` 为名字加大写姓氏。官网列表及详情将非空 `englishName` 放在最前，已有同一完整前缀时只显示一次，例如 Ben Chon Kit LAO。未填英文名为 null。
- `title` 是成员[身份的英文对照](DATABASE.md#成员身份和账号规则)。学生在读和毕业后均返回同一个学位缩写。本科的值已从 `UNDERGRADUATE` 改为 `BSC`，请同步更新使用旧枚举的客户端。
- `alumniSince` 为 null 时 `status=member`，官网卡片、个人详情及后台官网预览将三种学生身份显示为 `BSC STUDENT`、`MSC STUDENT`、`PHD STUDENT`。有年月时 `status=alumni`，只显示学位缩写。其他四种身份始终直接显示 `title`。毕业或离组年月为 `YYYY-MM`，最早 0001-01，最晚 UTC+8 当月。
- 图片均无 `alt`。合照保留 `caption`，图片不含 `credit`。`portrait` 为 null 或当前照片的地址字符串，不返回历史照片或私有路径。成员列表不含简介、邮箱、原始身份或拆分后的姓名。详情中 `publicEmail` 可为 null，介绍以安全的 Markdown 子集呈现，原始 HTML 按纯文本显示。个人链接支持 HTTP、HTTPS 和站内 `/assets/`、`./assets/` 路径。固定联系页没有邮箱时隐藏复制按钮。
- 论文列表与个人论文按入库倒序返回，修改标题或年份不移动记录。作者按实际署名顺序排列，每条署名都返回 `personId`，未关联时为 `null`，有值时才链接到成员。移除成员后保留署名。没有关联论文时详情的 `publications` 为 `[]`。论文类型为 `conference`、`journal` 或 `workshop`。官网按返回顺序展示完整清单。单篇页面按 ID 定位论文并显示只读标签。文字搜索和标签筛选仅在后台提供。
- 账号、审计、回收站、编辑版本均不对外提供。没有全站输出、新闻或独立设置 API。联系页面只使用固定配置，个人站保持独立静态页面。

## PDF、圖片與錯誤

pdfPath為null或`/assets/papers/paper-1.pdf`等同源PDF路徑；前端用`<a href="..." download>`下載。目錄只用英數／底線／連字號，檔名可加點，不接受外站、空白、百分號、穿越、query或fragment。實體檔存volume的public/assets，由官網Nginx提供application/pdf；null隱藏按鈕，缺檔由靜態服務回404。后台新上传的论文通常使用 `/assets/papers/2026/2026_CCS_Example_Paper.pdf` 一类路径，改名后须使用 API 最新返回值，不按标题拼接链接。新上传的图片为 WebP。官网无需访问管理员媒体接口。

圖片url契約允許http/https及./assets/；正式HTTPS官網僅載入同源或HTTPS圖片，請將外部HTTP圖片改成HTTPS或放入volume。本機前端已支援中文相對檔名；仍拒絕穿越、控制字元及帶帳密URL。metadata無width／height。文字跳脫後顯示，Markdown不執行原始HTML，SVG以圖片載入。[離線缺檔檢查](OPERATIONS.md#日常內容與檔案維護)不會抓取外站資產。

```js
const response = await fetch(`/api/people/${encodeURIComponent(personId)}`, {
  cache: 'no-store', credentials: 'omit', headers: {Accept: 'application/json'},
  signal: AbortSignal.timeout(15000)
});
if (!response.ok) throw new Error(`HTTP ${response.status}`);
if (!response.headers.get('content-type')?.includes('application/json')) throw new Error('Invalid response');
const {person, publications} = await response.json();
```

找不到成員404、非法ID422、內容不可用或資料表與 SQLite11 不符時回傳503；代理可能回HTML、502／504或逾時。應顯示錯誤及重試，不能以空陣列冒充成功。完整[錯誤契約](API.md#操作记录和报错)共用。[代理設定](../deploy/nginx.conf.template)只放行四個GET，不轉送管理路由或Cookie／Authorization。[型別同步](../ARCHITECTURE.md#契約同步)從OpenAPI生成前端型別，不手改生成檔。

## 完整合成範例與版本範圍

[前端範例](../public_frontend/contracts/README.md)與 SQLite11 暫存庫的四個回應逐項比對。[public-api.samples.json](public-api.samples.json)以四個GET後端路徑為鍵，值是各接口完整200 body；實際回應不包這層路徑物件。這是文件範例，不是執行時種子或JSON回退。

- 首页返回两张合照，成员列表含在读本科生、在读博士生及一位硕士校友。
- `people/member-example` 带有完整个人资料，论文顺序为 paper-4、paper-3、paper-1。
- `publications` 返回四篇论文，入库顺序与年份并不相同，paper-2 没有 PDF。

範例使用完全虛構資料，從暫存SQLite的實際ASGI回應產生；未讀取私人lab.json，也不附實體照片／PDF。程式內核對不代表瀏覽器、實體檔案或部署驗收通過，實際檢查見[IMPLEMENTATION_STATUS](IMPLEMENTATION_STATUS.md)。

公開頁已固定使用上述四個API；原始data/lab.json只供明確首次seed，不再由瀏覽器讀取。public_frontend是主倉庫的普通資料夾，由共用gateway的公開listener提供頁面與代理。官網部分僅打包五個頁面程式檔，沒有data/assets原始內容。

頁面啟動先GET /data/site.json，之後各頁各取一個內容API；相簿頁讀home，聯絡頁只用固定設定。site.json由Nginx唯讀提供，頂層只有siteSettings、assets（品牌圖）、opportunities（固定聯絡文字），沒有people/publications或合照ID清單。首頁合照仍由SQLite home API決定。初始化、公開檔案與配對備份見[OPERATIONS](OPERATIONS.md)。此靜態設定不計入四個業務API，也不作API故障時的回退。

官网读取 siteSettings 的 name、fullName、institution、introduction 和 aboutMarkdown。aboutMarkdown 为空时使用 introduction。可选的 homeText 提供导航、按钮及栏目文字，缺少字段时使用原有默认值。可选的 pageText 提供成员、论文、新闻和联系页的标题、栏目、说明和操作文字。导航名称与页面标题独立。静态配置在重新加载页面时读取。
