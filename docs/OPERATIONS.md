# 香港 SAS 網站操作手冊

现有实验室网站使用三个常驻容器。`gateway` 负责实验室官网、独立个人站和管理后台的 HTTPS，`public-api` 只读，`admin-api` 负责登录与写入。实验室的图片、PDF 和固定设置保存在数据卷的 `public/`，独立个人站的文件来自 Git。公开入口使用 80 转 443，管理入口保持 27182。

| 現在要做的事 | 從哪裡開始 |
|---|---|
| 在同一主机短期接入 DF3 计分台及撤场 | [DF3 临时共用网关](#df3) |
| 將舊主機的工具、TLS 私有資料和維護備份移入專案 | [主機檔案集中管理](#host-files) |
| 已有 HTTPS 网站，先部署个人站再修改 DNS | [接入 www.ye.wang](#personal-site) |
| SQLite10 升級、預覽、確認身份或退回舊版 | [複製升級至 SQLite11](#upgrade11) |
| 现有 SQLite11 同卷更新、检查版本或撤回程序 | [程序更新与回退](#release) |
| 已部署的 SAS 套用完整更新（可停機） | [更新程式、檢查入口、啟用定期備份](#update) |
| 编辑成员简介，管理照片、论文 PDF 和回收站 | [后台内容与文件管理](#media) |
| 確認備份可用，繼續對外服務 | [恢復演練](#verify) |
| 回到指定日期，或從異地備份重建 | [正式恢復與退回](#recover) |
| 更新续期脚本、只看成功换证记录 | [HTTPS 与续期](#site-cutover) |
| 新購主機、建立測試站 | [新主機](#new-host) 或 [HTTP 測試](#http-test) |

主機範例使用 `/home/admin/lab_backend` 為專案根目錄。除了 Git 更新，以下主機指令假設已進入 root shell（`sudo -i`）並切至專案根目錄。專案及父目錄只允許受信任部署者寫入，排程會用 root 執行其中的程式。其他安裝位置須一併替換範例中的絕對路徑。

<a id="df3"></a>

## DF3 临时共用网关

适用于已运行正式 HTTPS、SQLite11 及现有证书续期任务的主机。活动入口为 `https://公网IPv4:21425/`。DF3 计分服务、登录编号和 SQLite 卷由另一 Compose 项目管理。活动前后各有一次网关重建，官网、个人站和管理连接可能短暂中断。先保存后台编辑。

### 1. 准备

活动的 `gateway.sh`、`compose.yml` 和 `nginx.conf` 可留在独立的 `/home/admin/gateway-addon/` 目录。核对文件校验值后，在网站根目录运行 `bash /home/admin/gateway-addon/gateway.sh check "$PWD"`。下面示例适用于代码仓库已有 `deploy/df3/` 的情况。使用独立目录时，把每条网关命令改成上述形式，保留根目录参数，只替换 `check` 为对应操作。保留原有网站、证书、卷、私有维护脚本和发布记录。无需拉取其他功能改动。继续使用已有的 root 终端，云防火墙先关闭 TCP 21425。

```sh
cd /home/admin/lab_backend
sh deploy/lab.sh ps
docker compose version
./secrets/bin/lab-tls check-expiry
bash deploy/df3/gateway.sh check
```

预检检查基础配置、原网关镜像、数据卷、正式监听、跳转规则、网站与管理 API、证书对 IP 的有效性、端口和专网。已有版本记录时还会核对网关映像、卷指针及 Compose 摘要。遇到未完成的切换、摘要不匹配或已占用端口时先停止，保留原记录。

### 2. 启用

先在独立 DF3 目录检查配置并完成 `sh scripts/df3.sh build`。选择维护时间，避免与发布、切卷或换证同时执行。

```sh
cd /home/admin/lab_backend
bash deploy/df3/gateway.sh enable
```

此命令获取原维护锁，只生成活动专用的 `maintenance/df3/df3.conf`，只读挂载至 `/etc/nginx/df3.conf`。活动入口在容器的临时 `/tmp/nginx.conf` 增加一行 `include`。原 `https-redirect.conf` 和网站模板保持原位，启用和恢复后都会比对原跳转文件。先以 [Compose run](https://docs.docker.com/reference/cli/docker/compose/run/) 在临时容器执行 `check-config`，通过后才重建网关。沿用原映像，无需重建 API、拉取镜像或运行 `init`。启用后 Docker 重启会保留该容器的端口及挂载。

### 3. 验收

在 DF3 项目启动应用后执行下列检查。此时 21425 仍可保持对外关闭。

```sh
cd /home/admin/lab_backend
bash deploy/df3/gateway.sh status
sh deploy/lab.sh ps
docker network inspect df3-ingress --format '{{range .Containers}}{{println .Name}}{{end}}'
```

**已启用 21425 时更新设备 Cookie 规则**。保留原模板，使用新版脚本与模板。先运行 `bash deploy/df3/gateway.sh check-reload`，通过后运行 `bash deploy/df3/gateway.sh reload`，最后执行 `status`。独立目录部署时每条命令都要用该目录的脚本并传入现有项目根目录。此操作仅允许原模板和本次修正版之间切换。脚本持锁预检完整配置，原位写入挂载文件，再平滑重载并复查 80、443、27182 和 21425。重载或复查失败会尝试原位恢复。手动回退时用新版脚本搭配原模板，重新执行相同的预检与重载。不要替换挂载文件的 inode，也不要重新执行启停流程。

专网应只有原网关和 DF3 应用。核对响应后仅向工作人员的来源开放 21425。保持管理端口限制，勿开放 3000。按 DF3 手册从外网检查 HTTPS、登录、实时同步和证书的活动覆盖期。现有 TLS 任务继续从 443 验证并重载同一网关，续期自动复核 443 和 27182。每次换证后另测 21425。

活动期间可用原来的 `ps`、`logs`、`exec` 及日常续期和定时备份。暂缓常规程序发布、切卷和网关重建。直接运行原 `lab.sh up` 不会附带活动配置。本版 `deploy/update.sh` 检测到活动标记会拒绝常规发布和回退。若只上传活动子目录，服务器旧版更新工具不会自动获得这项保护。

### 4. 回退与撤场

- 预检或临时容器验配置失败时，原网关继续运行。修正报错后从 `check` 开始。
- 切换后的网站或入口检查失败时，脚本自动尝试恢复原网关。若终端中断、恢复失败或活动正常结束，先关闭云防火墙的 21425，待参与者离场及派发核对完成后再停 DF3。故障发生在应用启动前时可直接恢复网关。
- 需要保留活动数据时，在 DF3 目录执行 `sh scripts/df3.sh detach`。该操作不删除计分卷。随后在维护窗口执行以下命令。

```sh
cd /home/admin/lab_backend
bash deploy/df3/gateway.sh disable
bash deploy/df3/gateway.sh status
sh deploy/lab.sh ps
```

恢复使用原基础配置和原映像，验证原入口、跳转文件和活动挂载已解除后，才清除 `maintenance/df3/df3.conf` 和 `maintenance/df3/active`。若提示映像或基础配置已变化，先核对当前版本、精确卷指针和映像，勿删除活动标记、手改发布记录或执行 `down -v`。保留空的内部网络供下次使用。

<a id="host-files"></a>

## 主機檔案集中管理

以下都在 `/home/admin/lab_backend/` 內，與放 Python 原始碼的子目錄 `lab_backend/` 分開。Docker 繼續管理原有命名卷與映像，Ubuntu 繼續管理 root crontab 和系統日誌。

| 相對目錄 | 用途 |
|---|---|
| `deploy/` | Git 管理的主機工具原始碼 |
| `secrets/bin/` | root 執行的 `lab-tls`、`lab-backup` 安裝副本 |
| `secrets/host/` | IP、信箱、ACME 帳戶與快取、換證回退資料、鎖、舊版備份密碼（如有） |
| `secrets/public-tls/`、`secrets/tls/` | 兩個原有 gateway 唯讀掛載，維持原位 |
| `versions/` | 整站三件組與升級核對清單，只有合資格的完整備份適用三個月清理規則 |
| `maintenance/upgrades/` | 離線升級工作目錄、整卷與映像回退副本 |
| `maintenance/scripts/`、`maintenance/cron/` | 舊主機腳本、排程修改前後的私人副本 |

`maintenance/`、`secrets/` 和 `versions/` 均排除於 Git 和 Docker 建置之外。維護目錄和兩個新私有子目錄由 root 持有，權限 0700。維護備份可能包含其他系統任務和憑證，請勿貼出內容、放入公開目錄或使用 `git clean -fdx` 清理專案。三個月自動清理不會處理 `maintenance/`。同機回退副本仍需另行做好災難復原安排。

### 現有主機一次性搬移

先依[第 1.1 節](#update)拉取包含 `deploy/host.sh` 的版本。以下適用已安裝 `/usr/local/sbin/lab-tls`、`/usr/local/sbin/lab-backup` 且有兩條標準 root cron 的主機。避開排程時段，不要同時編輯排程或更新程式。搬移不會停站、重建容器、簽發憑證或切換資料卷。全新主機直接看[第 5 節](#new-host)。

**先預覽。** 下面兩個命令都只檢查及列出位置，不寫入檔案。若有作業佔鎖、換證尚未完成、目的地衝突、原專案路徑不符或排程有自訂格式，先核對原工具與排程。自動搬移要求來源及目的地在同一檔案系統，專案絕對路徑只使用英數、連字號、底線、斜線和句點。

```sh
cd /home/admin/lab_backend
bash deploy/host.sh migrate
bash deploy/host.sh collect
```

**核對後切換。** 工具會備份 root 排程，在原備份鎖和續證鎖內，將 `/var/lib/lab-tls` 整個移至 `secrets/host/`。只改兩條任務的執行路徑，保留原有參數、時間及其他任務。確認寫回的排程與預期相符後才收起兩個舊工具。原 `project` 檔隨舊設定保留，新工具按安裝位置尋找專案。

```sh
(
  set -eu
  cd /home/admin/lab_backend
  bash deploy/host.sh migrate --apply
  # 只核對已安裝的證書和排程，沒有續期或備份寫入
  ./secrets/bin/lab-tls check-expiry
  crontab -l | grep -F '/home/admin/lab_backend/secrets/bin/lab-'
  systemctl is-active cron
)
```

已安裝支援排程清理的 SQLite11 工具映像時，可再執行 `./secrets/bin/lab-backup preview-prune`，只讀核對 `versions/`。舊版仍使用 `run` 的主機按[第 2 節](#backup)另行更新備份排程。

**整理以前的臨時檔。** 預覽清單中只應有原本的 `/root/lab-upgrade11.XXXXXXXX`、`lab-backup.XXXXXXXX`、`lab-cron.XXXXXXXX` 和對應的 `.new`。工具會核對名稱和專案標記，保留原名移入對應目錄，不會覆蓋或刪除其他檔案。沒有清單時可略過。舊的另存版本目錄見[第 2 節](#backup)。

```sh
bash deploy/host.sh collect --apply
du -sh maintenance/*/
```

**切換失敗或中斷。** 排程仍是舊版時，工具會嘗試將設定放回原位。若遇到斷電、無法讀回排程或檔案系統錯誤，先核對 `crontab -l`、本次輸出的 `before`、`after` 和設定目錄。兩條任務都已指向新腳本且 `secrets/host/` 完整時，保留新版。若仍是原排程、兩個舊工具都在且設定剛被移入專案，避開維護作業，僅在原設定路徑不存在時將同一目錄移回，核對後再預覽。兩邊都有資料或路徑混用時先停止，不要用空目錄、舊快取或新的簽發覆蓋現況。

### 後續手動維護

原始碼更新經核對後，執行 `bash deploy/host.sh install` 更新兩個私有副本。只有內容或權限改變的腳本才會留下舊版。這個命令不會改動排程。後續手動升級、備份腳本或修改既有排程時使用下列相應命令，無須在主機家目錄建立工作檔。

```sh
# 升級時建立獨立目錄，之後的 tar、校驗檔和操作紀錄都放在 "$WORK" 內
WORK=$(bash deploy/host.sh upgrade-dir) && printf '%s\n' "$WORK"
# 修改既有排程前，保存完整原稿；編輯用的副本也留在專案內
CRON_DIR=$(bash deploy/host.sh save-cron) && cp "$CRON_DIR/before" "$CRON_DIR/after"
```

手動編輯 `"$CRON_DIR/after"` 後先核對變更，確認原排程未被別人修改才用 `crontab "$CRON_DIR/after"` 套用。只改過執行時間且腳本路徑相同時可用同一目錄的 `before` 還原。搬移前的排程使用舊路徑，不能單獨套回。

<a id="release"></a>

## 现有 SQLite11 正式站的程序更新与回退

适用于已安装主机维护工具、HTTPS 入口正常、两套 API 均运行 SQLite11 的站点。沿用同一数据卷和既有每月 1、11、21 日备份。首次纳管需要已部署的提交号，可从上次成功更新的记录核对。若 Git 已拉取新版，勿把刚拉取的 HEAD 填为旧版。工具不会自动拉取、重置或提交代码。

**准备与预览**　由维护 Git 的账号先记录部署版本，再按 [1.1](#update) 拉取已发布版本。在项目根目录用 root 执行下列指令。首次示例中的 `51d3c7d` 只适用于已部署该版的主机。

```bash
cd /home/admin/lab_backend
# 首次按实际运行的提交核对。已纳管时直接执行 bash deploy/update.sh preview
bash deploy/update.sh preview --from 51d3c7d
```

预览读取当前容器、备份工具标签、卷指针、Compose 设置及 Git 差异，不建置、不切换。输出 `web` 仅重建网关，`api` 更新两个 API、维护工具及原本开启的监测容器，`both` 先切换兼容旧工作台的管理页，再切换 API。若仅文档或测试变化则跳过。存储版本变化、SQLite10 指针或部署拓扑及主机脚本变动会停止。请按相应迁移手册处理。

**明确执行**　先让管理员保存、关闭编辑页并暂停写入。可按[备份步骤](#backup)另外执行一次本地备份。切换容器可能短暂中断访问。核对预览目标和正在运行的提交后执行。

```bash
# 仅首次使用 --from，后续直接运行 bash deploy/update.sh apply
bash deploy/update.sh apply --from 51d3c7d
# 确认记录、运行映像、工具标签、卷、API 就绪、HTTPS 及页面程序一致
bash deploy/update.sh status
```

候选映像使用 Git 提交标签和完整映像 ID。工具先核对现站与旧提交，再建置和检查候选。检查包含网关 Nginx 配置、两个 API 的内部就绪、官网首页和 API 200、管理入口 200、匿名会话 401，以及管理三档和官网五档 SHA256。采用独立预览模板的版本还会核对模板与该提交的 `lab.html` 一致。验证后重新打开页面，API 重启时重新登录。在“页面文字”确认首页和成员页可以预览，再按 1.5 核对外网、个人站及实际业务操作后恢复写入。

**回退与中断**　切换失败会自动尝试恢复上次运行的映像。若强制中断、自动恢复未完成或需要主动撤回已验证版本，先核对状态再明确执行回退。不要手工删除中断标记。

```bash
# 中断时 status 会提示存在 pending 并返回非零
bash deploy/update.sh status
```

```bash
# 只换回程序，继续使用同一 SQLite11 卷。完成后再次核对
bash deploy/update.sh rollback
bash deploy/update.sh status
```

工具只有仓库中的一份 `deploy/update.sh`。私有 `maintenance/releases/state` 的首行为当前版本，次行为上次版本。每行保存 Git 提交、API／网关／备份工具／监测容器的映像 ID、卷指针和 Compose 设置摘要。监测未启用时为 `off`。配置原文由 Git 提交保留。切换中的 `pending` 另记录恢复目标及范围。保留这些提交及对应的 `keep-…` 映像，不清理仍需回退的版本。

普通回退保留更新后写入的数据，不修改工作目录和当前 Git 分支。回退后直接再次执行 `apply` 会重新尝试工作目录版本。卷指针或部署设置变化时会拒绝混用。恢复历史数据另按[恢复演练](#verify)操作，跨 SQLite 格式必须同时恢复兼容程序与对应卷。

**合照拍摄年月**　切换前先暂停编辑，用原版 `lab-backup run` 和 `verify` 留存一份可恢复的备份。新版可直接读取没有 `takenAt` 或填写了完整日期的 SQLite11 记录，也可以还原这两种旧备份。切换后先核对首页轮播和后台预览，再用新版备份并验证，最后开放编辑。

保存资产后，`fe143dd` 无法读取 `YYYY-MM`，更早的 `a393262` 和 `0a3239f` 也不接受新增的 `takenAt` 键。此时不能直接将旧映像切回现用卷。优先使用支持年月的版本。如必须退回原版，先保存现状，核对切换后的新增内容，再用原版工具将切换前备份还原到独立新卷，配合原版程序验证后切换。旧备份不含后续编辑和私有回收站，保留原卷。

同为 SQLite11 的版本也要核对固定设置。提交 `4692935` 和本版均支持“页面文字”保存的 `homeText`、`pageText`。更早的 `51d3c7d` 不接受这两个字段。配置已含这些字段时，选择支持它们的回退版本，不要直接切回旧版或手工删除字段。

<a id="update"></a>
<a id="http-redirect-cutover"></a>

## 1. 現有正式站用 git pull 更新

先確認執行中的資料庫格式。**SQLite10 主機完成 1.1 後，直接依下方的複製升級步驟操作**。1.2 至 1.4 只適用於已是 SQLite11 的同版更新。更新 API 和 gateway 前保留舊程式、資料卷及可恢復的備份。更新時不用 init、seed 或重匯 CSV。

### 1.1 拉取已發布的 main

**生产 SAS** 上用平常维护这份 Git 工作目录的账号执行。先确认所需提交已经发布到远端 `main`。若有本机修改或分支分歧，先处理再更新。记下拉取前的提交号，供需要时退回。仅接入个人站时，完成本节后转到[个人站切换](#personal-site)。

```sh
cd /home/admin/lab_backend
git status --short --branch
git rev-parse --short HEAD
```

```sh
(
  set -eu
  test "$(git branch --show-current)" = main
  test -z "$(git status --porcelain)"
  git pull --ff-only origin main
  test "$(git rev-parse HEAD)" = "$(git rev-parse FETCH_HEAD)"
  git ls-files --error-unmatch deploy/host.sh deploy/backup.sh deploy/check-site.sh deploy/compose.recovery.yml scripts/convert_media.py personal_frontend/dist/index.html
  git log -1 --oneline
)
```

若這台主機仍使用舊系統目錄，請先完成[主機檔案搬移](#host-files)，再繼續下列更新。只搬移主機檔案時，完成搬移和驗證即可。

<a id="upgrade11"></a>

### SQLite10 複製升級至 SQLite11

下列為正式維護指令，先排定停機時間。只在使用本機 Docker local volume 的原 Linux 主機執行。SQLite10 和 SQLite11 都是本專案的資料格式編號。避開備份及續期時段，暫停編輯，記錄原本是否啟用 watch。確認保留舊版原始碼、映像及足夠空間，預留完整新卷、一份備份及一份還原演練所需容量。以下使用同一個 root shell。每一步成功才繼續。

**1．保留運行中的兩份映像，單獨建立新版。** 不覆寫現有 demo。首次設定時從運行中的容器取 image ID。若 sqlite10 標籤已存在，先核對其 ID，工具範例會拒絕覆寫不同映像。另將舊映像存到受保護的異地備份。

```sh
cd /home/admin/lab_backend
(
  set -eu
  sh deploy/lab.sh check-web
  sh deploy/lab.sh config --quiet
  live=$(sh deploy/lab.sh ps -q admin-api)
  selected=lab-backend_lab_data
  if [ -f secrets/active-volume ]; then selected=$(cat secrets/active-volume); fi
  test "$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Name}}{{end}}{{end}}' "$live")" = "${selected%@*}"
  for pair in admin-api:lab-api gateway:lab-gateway; do
    image=$(docker inspect -f '{{.Image}}' "$(sh deploy/lab.sh ps -q "${pair%:*}")")
    tag="${pair#*:}:sqlite10"
    if docker image inspect "$tag" >/dev/null 2>&1; then
      test "$(docker image inspect -f '{{.Id}}' "$tag")" = "$image"
    else
      docker image tag "$image" "$tag"
    fi
  done
  docker build -f deploy/Dockerfile -t lab-api:sqlite11 .
  docker build -f deploy/Dockerfile.gateway -t lab-gateway:sqlite11 .
  bash deploy/host.sh install
)
```

**2．停止服務，保存舊版備份並預覽。** 舊版備份會更新卷內狀態檔，須在綁定整卷指紋的預覽之前完成。先核對舊版 demo 仍指向剛保留的映像。若曾重新建置 demo，使用原來的版本執行舊庫備份。整站備份不含回收站。另做一份離線整卷或 SAS 磁碟快照，保留 private、content 和 public 三個目錄。舊版三件組驗證和完整卷備份皆成功後才套用升級。

```sh
sh deploy/lab.sh stop tools gateway admin-api public-api
./secrets/bin/lab-backup run
# 输入刚才输出的旧版 version
read -r OLD_VERSION
./secrets/bin/lab-backup verify10 "$OLD_VERSION"
REVIEW=review01
./secrets/bin/lab-backup preview11 "$REVIEW"
```

預覽以唯讀方式掛載原卷，等同執行 `python scripts/upgrade_sqlite.py /source --review /versions/upgrade-review01.json`。只新增專案下的 `versions/upgrade-review01.json`。檔案限 UID 10001 與 root 存取，勿記錄姓名、清單內容或密碼雜湊。空清單也要保留到套用。覆核期間勿啟動服務、執行備份或改動原卷。來源或備份狀態變動時，換一個 REVIEW 編號重新預覽。

**3．逐項核對。** `reviewCount` 涵蓋缺少、多重或未知身份、日期與舊狀態衝突、缺年月的舊校友及未來年月。`people/成員ID` 是現有成員，`trash/回收ID` 是已刪除記錄，不能按同名或重用的 ID 推斷。只改各項的 `selection`，保留其餘內容、擁有者和權限。範例如下。

```json
{"role":"phd_student","alumniSince":"2025-06"}
```

依[七種身份](DATABASE.md#成员身份和账号规则)選一種代碼，舊 `faculty` 自動轉為 `professor`。在組填 `{"role":"phd_student","alumniSince":null}`。舊身份全部為 `isCurrent=false` 時必須補齊真實年月。日期為 YYYY-MM，年份從 0001 起，月份 01–12，限實驗室 UTC+8 當月或以前。若原值在未來，核實真實離組月份後在 selection 更正。無法確認時保留原卷，不套用。勿猜測年月或更改原卷。若跨月導致待核項目改變，以新編號重新預覽再確認。任一項未確認、年月衝突、存在 journal、待恢復檔案操作或檔案損壞皆停止。用舊程式在原路徑恢復，不能手刪日誌。

```sh
chown 10001:10001 "versions/upgrade-$REVIEW.json"
chmod 0600 "versions/upgrade-$REVIEW.json"
./secrets/bin/lab-backup upgrade11 "$REVIEW"
```

**4．檢查副本及演練結果。** 只有 `upgrade11` 會建立新卷並執行 `--target /data --versions /versions --apply`。先完整複製並比對每個檔案的 SHA256，保留卷內硬連結及原有回收期限。接著在副本重建三張內容表及 users，移除職銜、身份陣列和帳戶角色。帳戶須原本為 admin，合併版本取原 version 與 authVersion 的較大值。成員照片改存地址，歷史及回收資料同步精簡，論文拆分會議欄位並以空陣列初始化標籤。再核對兩庫版本、五表結構、兩次 integrity_check、rowid、原記錄、帳戶、關聯及容量。有資料時增加一筆升級審計。完整備份由 LABSQL11 的 database.zip、site.json、public.zip 組成，還原演練會在新卷內建立隔離的暫存庫。未安裝站點的全空庫只驗證資料庫備份，不能切換。

工具先在副本寫入切換驗證記錄，最後才將 content 目錄移到新卷根目錄。記錄 `volume=` 後的名稱。此行僅代表已建卷，必須等命令成功、`applied` 為 true、`version` 有值才繼續。若程式中斷、容量不足或驗證失敗，保留現場，切勿啟用該卷或在其上重跑。指標尚未改動時可依舊程式用 `sh deploy/lab.sh up -d --no-build --wait public-api admin-api gateway` 恢復原站。重試使用新的空卷。

**5．明確切換程式和資料。** 輸入上一步的新卷名。升級切換須使用 activate11。

```sh
read -r NEW_VOLUME
./secrets/bin/lab-backup activate11 "$NEW_VOLUME"
sh deploy/lab.sh ps
sh deploy/lab.sh admin-info
sh deploy/lab.sh maintenance check-files /data/public
```

切換前工具以 `--verify` 重新核對新舊卷指紋、三件組 SHA256 及私有驗證記錄。通過後才以一次 rename 寫入 `secrets/active-volume`，格式為 `卷名@sqlite11`，同時指定 API、維護工具與 gateway 的映像標籤。原卷名記在 `secrets/sqlite10-volume`。Nginx 或任一 API 就緒失敗會嘗試自動切回 `原卷名@sqlite10`。核對登入、姓名、七種身份、歷史照片、回收站、合照說明、論文及第 1.5 節入口。先前有監測則以 `sh deploy/lab.sh watch` 恢復。正式驗收前維持停寫。

**6．需要退回時**，若新版已接受編輯，先停止編輯並另存新版完整備份。原卷不含切換後的修改。執行以下命令並再次核對服務、入口及監測。若斷電中斷切換，先核對指標與實際掛載，使用相符映像，勿以舊碼開啟新卷。

```sh
./secrets/bin/lab-backup rollback10 "$(cat secrets/sqlite10-volume)"
sh deploy/lab.sh ps
sh deploy/lab.sh maintenance check-files /data/public
```

保留兩套映像和原卷。即使已切換到 SQLite11，仍可用 `./secrets/bin/lab-backup verify10 舊版本` 及 `./secrets/bin/lab-backup rebuild10 舊版本` 透過 sqlite10 映像演練或重建 LABSQL10 到另一個新卷。如需啟用重建的舊版卷，先回退至 SQLite10，再按第 3 節作同版切換。新版日常工具拒絕直接讀取舊庫或舊備份。

### 1.2 第 3 步（上） 在舊站運行時建置新版

完成 SAS 上的 `git pull --ff-only origin main` 後，執行 `sudo -i`，再貼下面的命令。第 3、4 步都用同一個 SAS root 終端。先用 `ps` 確認原站三個容器正在運行，再對照兩份端口輸出。80 可以空閒或由本專案 gateway 佔用；如果是其他容器或主機 Nginx，先釐清它服務哪個網站，再安排釋放端口。

```sh
cd /home/admin/lab_backend
sh deploy/lab.sh ps
ss -ltnp 'sport = :80'
docker ps --format 'table {{.Names}}\t{{.Ports}}'
```

下面这组命令先核对线上管理 API 的数据卷，再构建两个镜像。两个 API 共用 lab-api 映像。版本标签按私有指针选择，默认 demo。lab-gateway 包含三个前端和 Nginx 配置。`check-config` 用现有证书检查新配置。成功后再安装续期和备份命令，此时原站仍在服务。

构建 `gateway` 的 PDF 读取器层时需能访问 `registry.npmjs.org`。构建流程核对下载包的 SHA256，校验失败时保留原站并检查下载来源。主机无需安装 Node.js。论文预填和重复上传确认需要一起更新 `gateway` 和 `admin-api`，按本节更新两个镜像即可。切换时网页入口会短暂中断，数据库、数据卷和定时任务保持原样。

```sh
(
  set -eu
  selected=lab-backend_lab_data
  if [ -f secrets/active-volume ]; then selected=$(cat secrets/active-volume); fi
  live=$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Name}}{{end}}{{end}}' "$(sh deploy/lab.sh ps -q admin-api)")
  [ "$live" = "${selected%@*}" ] || { echo '請核對線上資料卷' >&2; exit 1; }
  sh deploy/lab.sh check-web
  sh deploy/lab.sh config --quiet
  sh deploy/lab.sh build public-api gateway
  sh deploy/lab.sh run --rm --no-deps -T admin-api python -c "import pikepdf, PIL, python_multipart, defusedxml, lab_backend.content"
  sh deploy/lab.sh run --rm --no-deps -T admin-api rsvg-convert --version
  sh deploy/lab.sh run --rm --no-deps -T gateway check-config
  docker image inspect goacme/lego:v5.6.0 >/dev/null 2>&1 || docker pull goacme/lego:v5.6.0
  bash deploy/host.sh install
)
```

<a id="backup-setup"></a>

### 1.3 第 3 步（下） 備份目前資料並驗證能還原

執行下面的命令即可。首次備份會在專案根目錄建立私人 `versions/`（UID/GID 10001，權限 0700）。手動執行與 root cron 都寫入同一位置，每次新增一個版本，免設備份密碼。

```sh
./secrets/bin/lab-backup run
```

預期輸出包含 `"ok": true` 和 `"version"`。複製本次的版本名稱，省略引號，執行下面兩行並在提示後貼上。工具在獨立暫存卷重建並核對同一版本的 `site.json`、`database.zip` 和 `public.zip`。

```sh
printf '備份 version：'
read -r VERSION && ./secrets/bin/lab-backup verify "$VERSION"
```

演練成功時會輸出相同的 `version` 和 `"applied": false`，代表線上卷仍在原位。若 `run` 或 `verify` 失敗，保留原站繼續服務，先處理錯誤。尤其當 `run` 成功而 `verify` 報路徑無效時，檢查靜態檔名（例如含 `#` 的 PDF），等新備份可驗證後再繼續。

### 1.4 第 4 步 在維護時段切換容器

在 SAS 原專案目錄執行以下命令。替換容器會短暫中斷服務，管理員需要重新登入。`flock` 會等待正在執行的續期，`--no-build` 使用第 3 步建好的映像。現有站沿用資料卷，跳過 `init`、`seed` 和 `down -v`。正式命令省略 `http` 參數；明文測試另見[第 6 節](#http-test)。

```sh
(
  set -eu
  flock -w 360 secrets/host/lock sh deploy/lab.sh up -d --no-build --force-recreate --wait --wait-timeout 100 public-api admin-api gateway
  sh deploy/lab.sh ps
  sh deploy/lab.sh admin-info
  sh deploy/lab.sh exec -T gateway nginx -t -c /tmp/nginx.conf
  for service in public-api admin-api; do
    sh deploy/lab.sh exec -T "$service" python -c "from urllib.request import urlopen; print(urlopen('http://127.0.0.1:8000/readyz', timeout=5).status)"
  done
  sh deploy/lab.sh maintenance check-files /data/public
  ./secrets/bin/lab-tls renew
  ./secrets/bin/lab-tls check-expiry
)
```

預期兩個 API 都是 healthy，兩個 `readyz` 各回 200，`admin-info` 顯示 `origin_scheme=https`。`ps` 應顯示 gateway 映射 `80->8080`、`443->8443`、`27182->27182`。Nginx 設定與缺檔檢查都要成功，`renew` 會核對目前線上憑證，達續期門檻才申請更新。若啟動失敗，留在這一步，用 `sh deploy/lab.sh logs --tail 80 gateway public-api admin-api` 查看原因。原先已啟用監測的主機，再執行 `sh deploy/lab.sh watch`。

### 1.5 第 5 步 逐一驗證四個 HTTP 入口，核對管理後台與排程

**5a．在 SAS 檢查 Nginx。** 這台 SAS 共用一個公網 IPv4 和 TCP 80。以下模擬訪客使用四個不同的 Host 造訪同一路徑，直接連本機，先排除公網 DNS 及防火牆的影響。

```sh
SAS_IPV4=$(cat secrets/host/ip)
for site_host in casino.ye.wang crab.ye.wang ye.wang "$SAS_IPV4"; do
  printf '%s -> ' "$site_host"
  curl -4 -sS --noproxy '*' --max-time 8 -o /dev/null \
    -H "Host: $site_host" -w '%{http_code} %{redirect_url}\n' \
    'http://127.0.0.1:80/api/home?check=1'
done
```

四行都應顯示 `301 https://原來的主機/api/home?check=1`。確認後，在阿里雲香港 SAS 的防火牆對公眾放行 TCP **80、443**，TCP **27182** 仍只允許管理員的出口 IP，測試用 **27181** 保持關閉。

**5b．在外部電腦檢查訪客的完整路徑。** 使用自己的終端，輸入剛才 SAS 上 `cat secrets/host/ip` 的值。這個檢查只使用公開端口，會使用正常 DNS 與系統憑證信任鏈。路徑特意帶查詢字串，以檢查轉址是否保留原頁面。

```sh
printf 'SAS 公網 IPv4：'
read -r SAS_IPV4
```

```sh
(
  : "${SAS_IPV4:?請先輸入 SAS 公網 IPv4}"
  probe_uri='/api/home?check=1'
  failed=0
  for site_host in casino.ye.wang crab.ye.wang ye.wang "$SAS_IPV4"; do
    start_url="http://$site_host:80$probe_uri"
    target_url="https://$site_host$probe_uri"
    last='未執行'
    if first=$(curl -4 -sS --noproxy '*' --max-time 12 -o /dev/null \
         -w '%{http_code} %{redirect_url}' "$start_url") &&
       [ "$first" = "301 $target_url" ] &&
       last=$(curl -4 -sSL --noproxy '*' --proto-redir '=https' --max-redirs 1 \
         --max-time 15 -o /dev/null -w '%{num_redirects} %{http_code} %{url_effective}' "$start_url") &&
       [ "$last" = "1 200 $target_url" ]; then
      printf '通過 %s -> %s -> HTTPS 200\n' "$site_host" "$first"
    else
      printf '失敗 %s，首跳 [%s]，跟隨結果 [%s]\n' "$site_host" "$first" "$last" >&2
      failed=1
    fi
  done
  exit "$failed"
)
```

預期四行「通過」。每行表示訪客使用該域名或 IP 從 80 進站，收到 301，跟隨一次跳轉後以有效憑證連上同一主機的 443，首頁 API 回 200。

| 觀察到的結果 | 下一個檢查 |
|---|---|
| SAS 本機回 200 或看到 Nginx 歡迎頁 | 查 `sh deploy/lab.sh admin-info` 和 `docker ps`，確認正式 gateway 取得主機 80。 |
| 本機四項成功，外網四項都連不上 80 | 查 SAS 防火牆的入站 TCP 80 規則、目標實例及來源範圍。 |
| 公網 IP 成功，只有某個域名失敗 | 查該名稱的 A／CNAME 是否解析到同一 IPv4。若首跳回 400，在 SAS 用 `openssl x509 -in secrets/public-tls/cert.pem -noout -ext subjectAltName` 核對憑證涵蓋該名稱。 |
| 首跳 301，跟隨後出現 TLS 錯誤或 API 回 503 | TLS 錯誤查 443 提供的憑證名稱、IP、期限及憑證鏈；503 查 public-api 的 `readyz` 和容器日誌。 |

**5c．在獲准的管理員網絡驗證後台。** 從已 `git pull` 的本機專案目錄執行以下命令，沿用 5b 的 IPv4。腳本另外檢查管理入口的明文導航跳回 HTTPS 27182、登入頁回 200，以及未登入的 session 查詢回 401。之後用瀏覽器核對成員、論文及一個 PDF，並用原帳密登入管理後台。

```sh
sh deploy/check-site.sh "$SAS_IPV4"
```

**5d．回到 SAS root 终端启用排程。** 如果已有排程，先执行 `bash deploy/host.sh save-cron` 保存原稿。使用 `crontab -e` 将以下两项各保留一行，保留其他无关工作。新版续期脚本自行记录结果，原来包含 `if … logger … OK` 的整行须替换。只更新续期日志可直接按[第 4 节](#site-cutover)操作。

```sh
systemctl enable --now cron
crontab -e
```

```cron
0 */6 * * * /home/admin/lab_backend/secrets/bin/lab-tls renew >/dev/null 2>&1
30 2 1,11,21 * * /home/admin/lab_backend/secrets/bin/lab-backup scheduled >/dev/null
```

```sh
crontab -l
systemctl is-active cron
date '+%F %T %Z'
journalctl -t lab-tls --since yesterday --no-hostname --no-pager _UID=0
journalctl -t lab-backup --since '35 days ago' --no-pager
```

預期 cron 為 `active`。憑證每天 00:00、06:00、12:00、18:00 檢查，每月 1、11、21 日 02:30 按主機時區產生新備份。`crontab -l` 顯示已儲存的排程；要確認自動執行，請在下一個排程時間後查看同時段的日誌，備份再核對 `./versions/` 出現的新版本。按[第 2 節](#backup)將同一版本的三個檔案複製到異地。

**若更新失敗**，先查 `sh deploy/lab.sh logs --tail 80 gateway public-api admin-api`。跨版回退請依[升級第 6 步](#upgrade11)操作，同版資料恢復請依[第 3 節](#recover)操作。

<a id="backup"></a>

## 2. 每月 1、11、21 日備份及三個月保留期

每月固定三次，沿用一條 root cron。手動執行 `./secrets/bin/lab-backup run` 只新增備份。`./secrets/bin/lab-backup scheduled` 會立即執行一次排程流程，包括在暫存目錄還原驗證新三件組。若備份或驗證失敗，舊版全部保留。成功發布後才清理過期版本，請預留一份備份和一次還原演練的磁碟空間。若退回 SQLite10，排程改用原有備份功能，不做清理。

保留期限按版本名的 UTC 時間換算為 UTC+8 日期，嚴格早於三個日曆月前的同日才過期。例如 12 月 21 日執行時，9 月 20 日及以前的版本可清理，9 月 21 日仍保留。只清理 `versions/` 內版本名、整站文件、靜態清單及資料庫指紋相符的三件組，亦包括符合條件的手動備份。重要版本可在目錄內放入 `.keep` 檔案。含額外檔案、舊版 `database.enc`、不完整或含連結的目錄會保留。升級工作目錄、Docker 資料卷和映像不在清理範圍。

每次備份讀取一次已提交的資料庫快照，產生獨立 UTC 版本，例如 `20261124T183000Z-0123456789ab/`。輸出目錄是 SAS 專案根目錄的 `versions/`。整組成功後才會出現該版本目錄。备份与后台内容写入共用文件锁，官网和管理查询可继续使用。保存时遇到 `media_busy` 请保留表单，备份结束后再保存。若备份恰好遇到正在提交的文件操作而退出，请在完成后重跑 `./secrets/bin/lab-backup run`。固定设置和离线维护也应避开备份时段。

| 一個版本內的檔案 | 可恢復的內容 |
|---|---|
| `site.json` | 可閱讀的 UTF-8 整站內容。包含固定設定及三類業務資料，保留 ID、作者關聯、論文入庫順序與檔案路徑。含成員資料，請私下保存。 |
| `public.zip` | 照片、品牌图、PDF、固定设置、后台文件清单及逐文件校验值。还包含成员的私有历史照片，必须保密并使用完整配对恢复。静态原件合计最多 10 GiB。不打包私有回收站和暂存文件，外部链接只保留网址。 |
| `database.zip` | 免密碼的 SQLite11 邏輯備份，保存五張表，包含管理帳戶、密碼雜湊、編輯版本及審計。可讀取壓縮檔的人也可讀取其中資料，請限制存取。 |

**快照遇到上传占锁时**，容器每隔最多 250 毫秒重试一次，累计等待最多 10 秒。超时会返回失败，保留上次成功时间和两份文件的配对状态。`sh deploy/lab.sh maintenance monitor` 会报告 `BACKUP_FAILED_OR_MISSING`，其中 `kind` 是 `snapshot`。确认上传结束且没有待恢复的文件操作后，手动运行 `./secrets/bin/lab-backup run`。成功后再查监测结果。无需添加排程或改动 `versions/`。

瀏覽器讀取的 `/data/site.json` 只有品牌及固定頁面設定。**備份的整站 `site.json` 要放在私人版本目錄**。把它上傳到官網或複製到 `/data/public/site.json` 會暴露整站資料，也會破壞前端的固定設定格式。

在 SAS 專案根目錄執行 `sudo ls -lt ./versions/` 可查看已有版本。每次的完整目錄是 `./versions/<版本>/`，維護容器執行備份時將它的父目錄掛載為 `/versions`。根 `.gitignore` 排除整個 `/versions/`，兩個映像的建置白名單也排除它。只有備份／恢復工具掛載這些檔案。重新取得專案或清理工作目錄時要保留這個資料夾；`git clean -fdx` 會刪除被忽略的備份。

**已上線，只更新維護工具。** 本段限 SQLite11 同版更新。在包含專案內備份路徑的版本發布到 GitHub 後，先以原部署帳戶在專案目錄執行 `git pull --ff-only origin main`；再於 SAS 的 root 終端執行下面的命令。維護容器會使用新建置的共用 Python 映像。本次可以保持三個網站服務容器運行。

```sh
cd /home/admin/lab_backend
sh deploy/lab.sh build public-api &&
  bash deploy/host.sh install &&
  ./secrets/bin/lab-backup preview-prune
```

預覽以唯讀方式掛載現有 `versions/`。輸出 `cutoff` 為保留界線，`expired` 為本日可清理的版本，空清單代表沒有過期版本。先核對清單和異地副本。若預覽失敗，保留原本的 `run` 排程，先檢查工具映像與主機腳本是否都已更新。

首次啟用或手動產生一份新備份，請執行[備份設定與演練](#backup-setup)的命令。已有每月 1 日的 root cron 時，請在預覽成功後按下文替換舊排程。舊版本目錄若含 `database.enc`，驗證及恢復時仍需要原來的 `secrets/host/backup-password`；請與舊備份一併妥善保存。

**曾使用舊備份目錄的 SAS**。只在 `/var/backups/lab/versions/` 仍有本專案專屬舊備份時執行。先確認原備份工作已停用、目錄內只有本專案內容，再將整個目錄保留在專案內的私人升級目錄。新工具只從 `versions/` 讀寫定期備份。若舊版只用來回退，可保留在升級目錄，不必匯入定期清理範圍。

```sh
(
  set -eu
  cd /home/admin/lab_backend
  src=/var/backups/lab/versions
  # 同卷移入專案，保留原有權限與檔案，不合併同名目錄
  test -d "$src" && test ! -L "$src" || exit 1
  test -z "$(find "$src" ! -type f ! -type d -print -quit)"
  work=$(bash deploy/host.sh upgrade-dir)
  test "$(stat -c %d "$src")" = "$(stat -c %d "$work")"
  mv -nT -- "$src" "$work/legacy-versions"
  echo "$work/legacy-versions"
)
```

**選擇性匯入同版備份。** 將 `LEGACY` 換成上一步輸出的絕對路徑。每個版本先複製到隱藏暫存目錄，改名後執行驗證。若已有同名版本，跳過複製，只驗證現有版本。舊版 LABSQL10 須使用相容的 `verify10` 驗證。

```sh
(
  set -eu
  cd /home/admin/lab_backend
  [ ! -L versions ] || { echo 'versions 須為實體目錄'; exit 1; }
  install -d -o 10001 -g 10001 -m 0700 -- versions
  LEGACY='請填入專案內的 legacy-versions 絕對路徑'
  test -d "$LEGACY"
  for src in "$LEGACY"/*; do
    [ -d "$src" ] || continue
    [ ! -L "$src" ] || exit 1
    version=${src##*/}
    if [ ! -e "versions/$version" ]; then
      stage=$(mktemp -d versions/.copy.XXXXXXXX)
      cp -a -- "$src" "$stage/"
      mv -nT -- "$stage/$version" "versions/$version"
      rmdir -- "$stage"
    fi
    ./secrets/bin/lab-backup verify "$version"
  done
)
```

**啟用排程**。執行 `systemctl enable --now cron`。已有 root 排程時先用 `bash deploy/host.sh save-cron` 保存副本，再用 `crontab -e` 將原有的 `lab-backup run` 改成下列設定。首次啟用時才新增。每月 **1、11、21 日凌晨 02:30**（SAS 主機時區）執行。手動備份不會改變排程。正常執行時，從 21 日到下月 1 日相隔 8 至 11 天。

```cron
30 2 1,11,21 * * /home/admin/lab_backend/secrets/bin/lab-backup scheduled >/dev/null
```

```sh
crontab -l
date '+%F %T %Z'
journalctl -t lab-backup --since '35 days ago' --no-pager
du -sh ./versions
df -h ./versions
```

已啟用常駐監測的主機，同步新版專案後執行 `sh deploy/lab.sh build public-api` 和 `sh deploy/lab.sh watch`，讓監測容器載入新的 12 天逾期門檻。

**同機備份無法應付整台 SAS 或磁碟遺失。** 本專案沒有自動傳出資料的排程。若另行核准異地備份，可將完整版本複製至受控備份主機的私人專案目錄。以下為選用範例，請先確認接收端、存取權和許可範圍，再定期取回一組實際演練。

```sh
rsync -a --exclude='.*' ./versions/ backup-user@backup-host:/private/lab_backend/versions/
```

<a id="verify"></a>
<a id="recover"></a>

## 3. 恢復演練、正式切換與退回

**恢復流程**是選定一份備份，重建出當時的 SQLite 和實體檔案，核對可讀後再決定是否讓網站使用它。只想知道「備份真的能用嗎」時，做到第 1 步即可。

1. **演練**。在 root shell 填入實際版本。工具讀取資料備份、重建五張表、檢查版本與內容、照片與 PDF 的 SHA256、作者及檔案關聯，完成後移除本次演練卷。現有三個容器可繼續服務。失敗時先核對是否取齊同一版本的三個檔，以及目錄權限和磁碟空間。

```sh
VERSION='請填寫版本目錄名稱'
./secrets/bin/lab-backup verify "$VERSION"
```

2. **重建可上線的卷**。需要還原時才執行。若曾從異地取回，先將三個檔放回 `./versions/$VERSION/`，版本目錄限 0700、文件限 0600，擁有者設為 10001:10001，讓維護容器讀取。工具再次完整核對，成功後輸出 `volume=lab-restore-…`，此時網站仍讀原卷。

```sh
./secrets/bin/lab-backup rebuild "$VERSION"
```

3. **切換**。確認接受回到該時間點。先停止人工編輯；目前資料若仍可讀，先再跑一次 `./secrets/bin/lab-backup run`。切換會短暫停止服務並結束現有登入。把下一行替換為剛才的完整卷名。

```sh
cd /home/admin/lab_backend
NEW_VOLUME='lab-restore-請填寫完整名稱'
./secrets/bin/lab-backup activate "$NEW_VOLUME"
sh deploy/lab.sh ps
sh deploy/lab.sh maintenance check-files /data/public
```

切換工具在舊站運行時先檢查新卷，取得續期鎖才替換三個容器。兩個 API 就緒及 Nginx 檢查失敗會嘗試切回原卷。以前啟用了 `watch` 的站點會恢復監測。用外部檢查腳本及瀏覽器核對登入、照片、成員和論文後才開放編輯。管理員帳密回到備份當時狀態。

4. **手動退回**。若新卷內容不符合預期，原卷保留在主機上。切換後新增的編輯分屬新卷，退回前先備份。啟用卷名稱存在專案私有的 `secrets/active-volume`，上次使用的卷記在 `secrets/previous-volume`。恢復卷透過 Compose 的 external 設定掛載，卷遺失時會報錯。[Docker 資料卷說明](https://docs.docker.com/reference/compose-file/volumes/#external) 如果主機在切換中途重啟，先核對兩者及實際掛載；確認指標已指向正確卷時，直接用 `lab.sh up -d --force-recreate public-api admin-api gateway` 重新掛載。

```sh
cd /home/admin/lab_backend
PREVIOUS=$(cat secrets/previous-volume)
# 同一格式才可执行，跨版本回退见第 1 节
./secrets/bin/lab-backup activate "${PREVIOUS%@*}"
```

**原主機已遺失**。新 SAS 先按下節安裝 Docker、取回相容程式版本、建映像和配置憑證；取回完整版本並安裝兩個主機工具。只有舊加密版本才需取回原備份密碼。在新主機做第 1、2 步。首次啟動前，將已驗證卷名寫進 `secrets/active-volume`（root、0600），再 `sh deploy/lab.sh up -d --wait public-api admin-api gateway`。此時沒有舊站可退回，跳過首次 `init` 和 `seed`。最後重設兩條 root cron、核對外部連線，並作一次新備份。TLS／ACME 材料（`secrets/host/`、兩個 TLS 目錄）與程式發布版本另行私密備份；若新機沿用同一 IP 且兩處已安裝有效 PEM，可在資料卷備妥後啟動 gateway，再執行 `./secrets/bin/lab-tls renew`。若公網 IP 已變，先更新 DNS 及私有 `ip` 設定；將舊 PEM 留在私人備份，讓新機的兩個 TLS 安裝目錄為空，於 gateway 啟動前執行 `./secrets/bin/lab-tls issue`。

### 只有內容 JSON，或只剩舊版配對備份

完整備份優先使用上述步驟。若缺少資料庫壓縮檔，或遺失舊加密版本的備份密碼，仍可用整站 `site.json` 加上對應的 `assets/`（從可信的同版靜態副本取得）重建業務資料。這條路徑需要重新建立具名管理員，審計亦會從頭開始。只有 JSON 時，可以取回文字、ID 與關聯，缺少已引用的照片或 PDF 會阻止啟用。工具不接受任意 JSON 上傳。

以下兩種情況都在全新的資料卷工作。先將輸入放入只准管理者存取的主機目錄，該目錄及檔案須允許 UID 10001 讀取。以下在同一個 root shell 執行，`INPUT` 換成實際絕對路徑。

```sh
cd /home/admin/lab_backend
INPUT="$PWD/versions/.recovery-input"
IMAGE=lab-api:demo
if [ -f secrets/active-volume ]; then
    case "$(cat secrets/active-volume)" in *@sqlite11) IMAGE=lab-api:sqlite11;; *@sqlite10) IMAGE=lab-api:sqlite10;; esac
fi
TARGET=lab-restore-$(cat /proc/sys/kernel/random/uuid)
docker volume create "$TARGET"
recover_tool() {
    docker run --rm -i --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
      --user 10001:10001 -e LAB_STORAGE=/data --mount "type=volume,src=$TARGET,dst=/data" \
      --mount "type=bind,src=$INPUT,dst=/input,readonly" "$IMAGE" python scripts/maintenance.py "$@"
}
```

- **整站 JSON**。準備 `$INPUT/site.json` 和 `$INPUT/assets/`。先預覽再套用，在新卷建立管理員後，才可按上述第 3 步切換。

```sh
recover_tool rebuild-site /input/site.json /input
recover_tool rebuild-site /input/site.json /input --apply
docker run --rm -it --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
  --user 10001:10001 -e LAB_STORAGE=/data -v "$TARGET:/data" "$IMAGE" python -m lab_backend.cli create-admin
```

- **舊版 LABSQL10 配對**。必須使用已保留的舊映像，只能在 SQLite10 程式下切換。把同次備份的加密資料庫和靜態 ZIP 分別命名為 `database.enc`、`public.zip`。用當時的密碼檔作 stdin；兩步都會重查配對。成功後按第 3 步切換。

```sh
IMAGE=lab-api:sqlite10
recover_tool rebuild /input/public.zip /input/database.enc < secrets/host/backup-password
recover_tool rebuild /input/public.zip /input/database.enc --apply < secrets/host/backup-password
```

<a id="site-cutover"></a>
<a id="tls-cron"></a>
<a id="tls-install"></a>
<a id="site-check"></a>

## 4. HTTPS 与自动续期

账号 A 维护 DNS，账号 B 在 SAS 部署。A 将根域名 `ye.wang` 的 A 记录设为 SAS 公网 IPv4。`casino`、`crab` 可各用 CNAME 指向 `ye.wang`，或各用 A 记录指向同一 IPv4。这套配置使用 IPv4 直连。B 的 lego 容器通过公网 443 完成 [Let’s Encrypt TLS-ALPN-01 验证](https://letsencrypt.org/docs/challenge-types/#tls-alpn-01)，无需使用 A 的 DNS 密钥。基础证书覆盖三个实验室域名及公网 IPv4，加入个人站后增加 `www.ye.wang`。443 和 27182 共用一张证书。

gateway 在 443 将验证握手分流给临时 lego 容器。脚本每 6 小时检查一次，在证书剩余约 72 小时时续签。新证书安装后平滑重载 Nginx，官网和后台继续使用原 gateway。

<a id="personal-site"></a>

### 已有 HTTPS 网站接入 www.ye.wang

适用于已经运行后台 v3 的 SAS。`ye.wang`、`casino.ye.wang`、`crab.ye.wang` 和公网 IP 继续提供实验室官网。`www.ye.wang` 单独提供个人站。两个公开站点使用同一套 80 和 443，后台仍用 27182 并保留原有云防火墙限制。已完成整站升级的主机可从下方的本机预检开始，先确认新续期脚本已安装。

**第一步，账号 B 先更新网关。** 保持原 DNS 和证书。按第 1.1 节拉取已发布的版本，然后进入 `sudo -i`。这次仅重建 gateway，切换时三个网页入口会短暂中断。不要执行 `init`、`seed` 或删除数据卷。

```sh
(
  set -eu
  cd /home/admin/lab_backend
  sh deploy/lab.sh check-web
  sh deploy/lab.sh config --quiet
  sh deploy/lab.sh build --pull gateway
  sh deploy/lab.sh run --rm --no-deps -T gateway check-config
  docker image inspect goacme/lego:v5.6.0 >/dev/null 2>&1 || docker pull goacme/lego:v5.6.0
  # 切换期间与续期及数据卷切换互斥，完成后释放锁。
  (
    flock -w 360 9
    sh deploy/lab.sh up -d --no-deps --force-recreate gateway
    sh deploy/lab.sh exec -T gateway sh -ec '
      for i in 1 2 3 4 5 6 7 8 9 10; do
        if [ -s /tmp/nginx.pid ]; then exit 0; fi
        sleep 1
      done
      exit 1'
    sh deploy/lab.sh exec -T gateway nginx -t -c /tmp/nginx.conf
    bash deploy/host.sh install
  ) 9>secrets/host/lock
  ./secrets/bin/lab-tls renew
)
```

**本机预检。** 仍在 SAS 的 root 终端执行。先以现有 `ye.wang` 证书建立可信连接，再用 `Host` 选择个人站，比较仓库文件和实际页面。此处只检查路由和文件，尚未验证 `www` 的 DNS 或证书。

```sh
(
  set -eu
  cd /home/admin/lab_backend
  probe() {
    curl -4 -sS --noproxy '*' --max-time 10 --resolve ye.wang:443:127.0.0.1 \
      -H 'Host: www.ye.wang' "$@"
  }
  probe -f https://ye.wang/ | cmp - personal_frontend/dist/index.html
  probe -f https://ye.wang/styles.css | cmp - personal_frontend/dist/styles.css
  for path in /api/home /api/v1/auth/session /data/site.json; do
    test "$(probe -o /dev/null -w '%{http_code}' "https://ye.wang$path")" = 404
  done
  echo '个人站页面、样式及路径隔离已核对'
)
```

**第二步，账号 A 修改 DNS。** 确认可以替换旧的 `www` 站点，记下原记录以便退回。在阿里云 DNS 的 `ye.wang` 解析中将主机记录 `www` 设为 A，记录值填 SAS 公网 IPv4。也可使用一条指向 `ye.wang` 的 CNAME。两种方式选一种，检查旧的冲突记录、AAAA 和代理配置。别改 `@`、`casino` 或 `crab`。从外部网络及 SAS 确认 `www.ye.wang` 已解析到这台 SAS。

**第三步，账号 B 扩展证书。** 从新 DNS 生效到签发完成之间，直接访问 `www` 可能遇到证书名称错误，80 也不会将访客转到未覆盖的域名。待解析一致后立即执行。不要用 `curl -k` 跳过证书检查。

```sh
(
  set -eu
  cd /home/admin/lab_backend
  test "$(getent ahostsv4 www.ye.wang | awk '{print $1}' | sort -u)" = "$(cat secrets/host/ip)" ||
    { echo 'www 解析与登记的公网 IP 不一致，暂缓签发' >&2; exit 1; }
  ./secrets/bin/lab-tls renew --add-www
  curl -4 -fsS --noproxy '*' --max-time 10 --resolve www.ye.wang:443:127.0.0.1 \
    https://www.ye.wang/ | cmp - personal_frontend/dist/index.html
  ./secrets/bin/lab-tls renew
  journalctl -t lab-tls --since '10 minutes ago' --no-hostname --no-pager _UID=0
)
```

`--add-www` 只在首次加入时使用。脚本单独缓存扩展后的证书，检查完整名称、证书链、私钥和两个端口的十组握手，使用 [Nginx 平滑重载](https://nginx.org/en/docs/control.html)生效。首次加入失败时保留或恢复原证书，修复 DNS 或网关问题后重试该命令。新证书安装成功后，原有 `./secrets/bin/lab-tls renew` 从已安装的证书识别 `www`，不修改 cron，也不需要再重建容器。以后所有域名都必须持续指向 SAS，否则共用证书可能续期失败。不要换回只支持旧域名的续期脚本。

**第四步，在云防火墙允许访问后台的外部电脑验证。** 用真实 DNS 和系统信任链核对四个官网入口及个人站。最后一行应为 `www.ye.wang 通過`。脚本会检查个人站图片、字体、80 转址及敏感路径返回 404。五个入口还会逐一验证管理端口的明文导航跳转至同名 HTTPS 27182、登录页可读、匿名会话查询返回 401。

```sh
printf 'SAS 公网 IPv4：'
read -r SAS_IPV4
sh deploy/check-site.sh "$SAS_IPV4" --www
```

### 4.1 更新已上线 SAS 的续期脚本和日志

只更新主机脚本和日志时，先按第 1.1 节将已发布的代码拉到 SAS。cron 调用的是独立安装的脚本，拉取代码后还要在 root 终端执行以下命令。已有个人站时也只保留一条 `renew` 任务，不能将 `--add-www` 写入 cron。

```sh
cd /home/admin/lab_backend &&
  bash deploy/host.sh install &&
  bash deploy/host.sh save-cron &&
  crontab -e
```

用下面一行替换原来整条 `./secrets/bin/lab-tls renew` 任务，保留定期备份和其他任务。删去旧的 `OK`／`FAILED` 包装，避免重复记录。标准输出和错误输出继续丢弃，脚本用 `logger` 单独写入状态。

```cron
0 */6 * * * /home/admin/lab_backend/secrets/bin/lab-tls renew >/dev/null 2>&1
```

手动运行一次会按相同规则检查，达到续期条件时会实际换证。确认只有一条续期任务，下一次整点排程后再核对自动执行时间。

```sh
crontab -l | grep -F '/home/admin/lab_backend/secrets/bin/lab-tls renew'
systemctl is-active cron
./secrets/bin/lab-tls renew
journalctl -t lab-tls --since '10 minutes ago' --no-hostname --no-pager _UID=0
```

### 4.2 只看历次成功换证

```sh
journalctl -t lab-tls --grep '^RENEW_SUCCESS( |$)' -o short-iso --no-hostname --no-pager _UID=0
```

每条记录的开头是换证完成时间，`expires` 是新证书的 UTC 到期时间。若无法安全解析到期时间，只记录事件名。查询包含手动和定时执行，范围限于系统日志保留期。旧版的 `OK` 无法区分检查和换证，升级后首次成功换证前，查询可能为空。

| 事件 | 含义 |
|---|---|
| `CHECK_OK` | 两个入口都在使用有效证书，本次无需重载 |
| `RENEW_SUCCESS` | 两处原证书均已更换，443 和 27182 的全部握手通过，安装已提交。基础证书八组，加入个人站后十组。从缓存重试成功也只记一次 |
| `INSTALL_SUCCESS` / `REPAIR_SUCCESS` | 首次离线安装，或未确认两个入口都换了新证书的在线修复 |
| `FAILED stage=…` | 操作失败。按阶段排查，例如 `issuance` 查签发，`reload` 查 Nginx 配置，`handshake` 查两端口的证书 |
| `CERT_EXPIRING` | 对应入口已安装的证书将在 24 小时内到期。立即检查最近的续期结果 |
| `CERT_EXPIRED` | 对应证书已过期。检查续期失败原因并尽快恢复有效证书 |
| `CERT_UNREADABLE` | 对应证书缺失、损坏或无法核验。检查挂载文件和读取权限 |

如果只有一份证书损坏，`renew` 会根据另一份识别站点。两处都读不到已知站点名时，自动续期会报告 `FAILED stage=configuration`，保留当前运行中的网关。旧版及含 `www` 的缓存可能同时存在，脚本无法从缓存判断哪个是线上版本。此时不要重启网关。先核对 `secrets/public-tls` 和 `secrets/tls` 的挂载、权限和证书域名，从可信副本恢复匹配的证书与私钥，再执行 `./secrets/bin/lab-tls renew` 并检查两个端口。

### 4.3 单独检查两处已安装证书的到期时间

`renew` 在核对安装或回滚结果后自动检查两个入口。日志中的 `endpoint=public` 对应 443，`endpoint=admin` 对应 27182。续期失败时也能提示旧证书是否临期。已有的每六小时任务即可，不另加 cron。

`check-expiry` 只检查本机安装的证书期限，不调用 Docker、签发或重载。两份证书均可读取且剩余超过 24 小时才返回 0。实际提供的证书、身份与握手仍由 `renew` 核对。

```sh
./secrets/bin/lab-tls check-expiry
journalctl -t lab-tls --grep '^CERT_(EXPIRING|EXPIRED|UNREADABLE) ' --since yesterday --no-hostname --no-pager _UID=0
```

`ISSUE_STARTED`、`RENEW_STARTED`、`CERTIFICATE_ISSUED` 和 `NGINX_RELOADED` 只表示进度。排错时可查看最近一天的完整状态及本机证书期限。

```sh
journalctl -t lab-tls --since yesterday --no-hostname --no-pager _UID=0
openssl x509 -in secrets/public-tls/cert.pem -noout -enddate -ext subjectAltName
```

状态消息仅包含固定事件、入口类别、失败阶段或到期时间。临时 lego 容器[关闭 Docker 日志](https://docs.docker.com/engine/logging/configure/#supported-logging-drivers)，脚本也丢弃其原始输出。请勿将调试跟踪、邮箱、私钥或证书内容写入日志。查询选项见 [journalctl 手册](https://manpages.debian.org/bookworm/systemd/journalctl.1.en.html)。

<a id="new-host"></a>

## 5. 全新 Ubuntu 主機

1. 帳號 B 購買中國（香港）SAS，選 Ubuntu 24.04 LTS x86-64 系統鏡像。確認維護控制台／救援登入可用。按 Docker 官方 Ubuntu 說明安裝 Engine 和 Compose 外掛，切換恢復卷和 HTTP 測試均需 Compose 2.24.4 或以上。Python、SQLite、Nginx 都隨映像安裝。[Docker Ubuntu 安裝](https://docs.docker.com/engine/install/ubuntu/)
2. 在這台實例的雲端防火牆放行公網 TCP 443。80 用於轉址，確認入口後放行。27182 只允許管理員的出口 IP；SSH 如有需要也限維護者來源，27181 只在隔離的 HTTP 測試使用。不要發布兩個 API 的端口。A 完成 DNS 後，從外部核對三個名稱指向正確 IP。
3. 在受信任的固定目錄取得已審閱版本，執行 `sh deploy/lab.sh check-web`、`sh deploy/lab.sh config --quiet` 和 `sh deploy/lab.sh build --pull public-api gateway`。Docker 權限等同主機管理權。
4. 首次簽發前確認 443 可由 lego 使用，讀取 Let’s Encrypt 訂戶協議（腳本傳入 `--accept-tos`）。以下在專案根目錄做一次，替換 IP 和信箱。[訂戶協議](https://letsencrypt.org/repository/)

```sh
(
  set -eu
  cd /home/admin/lab_backend
  SAS_IPV4='請填寫實際公網IPv4'
  ACME_EMAIL='請填寫維護者信箱'
  bash deploy/host.sh install
  # 限新主機首次設定，拒絕蓋掉已安裝的私有設定
  umask 077
  set -C
  printf '%s\n' "$SAS_IPV4" > secrets/host/ip
  printf '%s\n' "$ACME_EMAIL" > secrets/host/email
  docker pull goacme/lego:v5.6.0
  ./secrets/bin/lab-tls issue
)
```

首次签发或灾备重建时，如果 `www.ye.wang` 已经解析到此 SAS，且要同时启用个人站，将上面最后一条替换为 `./secrets/bin/lab-tls issue --add-www`。其余情况使用普通 `issue`，待 DNS 生效后按[个人站切换](#personal-site)扩展证书。

5. **只有全新且沒有要還原的資料時**才執行下面的初始化。首次來源以私人方式放到 `public_frontend/dist/data/lab.json` 與 `public_frontend/dist/assets/`，UID 10001 要能進入掛載的 `dist` 和子目錄、讀取檔案。預覽確認筆數與檔案數後才套用。預設只複製已引用的公開檔案；額外核准的檔案可在兩次 seed 指令都加 `--include-asset assets/檔名.pdf`。

```sh
sh deploy/lab.sh init
sh deploy/lab.sh seed
sh deploy/lab.sh seed --apply
sh deploy/lab.sh cli import-csv /data/private/initial/content
sh deploy/lab.sh cli import-csv /data/private/initial/content --apply
sh deploy/lab.sh maintenance install-public /data/private/initial/public
sh deploy/lab.sh maintenance install-public /data/private/initial/public --apply
sh deploy/lab.sh maintenance check-files /data/public
sh deploy/lab.sh up -d --wait public-api admin-api gateway
```

`init` 會要求建立第一個具名管理員。若資料庫已成功建立而建帳中斷，接著用 `sh deploy/lab.sh cli create-admin`。上線後執行外部核對、開啟兩條排程、備份及演練。

<a id="http-test"></a>

## 6. 受控 HTTP 測試

在另一台測試主機上執行。測試和正式在同一主機會使用同一 Compose 專案及預設資料卷。測試機只允許測試者 IP 存取 80 和 27181，使用虛構內容與獨立管理密碼。HTTP 會以明文傳輸 Cookie 和帳密。

```sh
sh deploy/lab.sh http check-web
sh deploy/lab.sh http config --quiet
sh deploy/lab.sh http build public-api gateway
sh deploy/lab.sh http init
sh deploy/lab.sh http seed
sh deploy/lab.sh http seed --apply
sh deploy/lab.sh http cli import-csv /data/private/initial/content
sh deploy/lab.sh http cli import-csv /data/private/initial/content --apply
sh deploy/lab.sh http maintenance install-public /data/private/initial/public
sh deploy/lab.sh http maintenance install-public /data/private/initial/public --apply
sh deploy/lab.sh http maintenance check-files /data/public
sh deploy/lab.sh http up -d --wait public-api admin-api gateway
sh deploy/lab.sh http admin-info
```

在 HTTP **测试主机**上可用 `curl -fsS --noproxy '*' -H 'Host: www.ye.wang' http://127.0.0.1/ | cmp - personal_frontend/dist/index.html` 核对个人站。直接使用 IP 则应显示实验室官网。生产主机按第 4 节预检，不要切回 HTTP 测试模式。

用 `http://測試IP/` 和 `http://測試IP:27181/` 訪問。HTTP 測試直接顯示內容，毋須憑證。結束時 `sh deploy/lab.sh http down` 保留資料卷。從同一測試實例轉正式時先關測試入口，按第 4、5 節取得正式憑證、調整防火牆，再以正式命令啟動。勿將測試帳密或虛構資料用於正式站。

<a id="media"></a>

## 7. 后台内容与文件管理

本次公开响应和管理请求均有调整。SQLite10 须先按[复制升级步骤](#upgrade11)准备新卷，切换 gateway、public-api 和 admin-api。SQLite11 同版更新沿用既有卷。无需重新初始化或增加 cron。更新后刷新旧标签页，再登录管理后台。此前已经彻底删除的业务记录无法由本版补建快照。

**登录和密码**　每个账号同时只能保持一次登录，新登录成功会撤销旧会话。闲置 30 分钟或登录满 8 小时须重新登录。后台轮询不会延长闲置期限。按住输入框右侧的眼睛查看密码，松开恢复遮挡。键盘用户可将焦点移到眼睛按钮，按住空格或回车查看。账号或密码错误时，表单只显示红字，保留账号并清空密码。

**技术故障**　右上角提示在倒计时 20 秒后自动关闭，也可随时点击 × 关闭。底部横条随时间缩短，剩余 10 秒时变为金黄色，最后 3 秒为红色。颜色只表示剩余时间。

手机上展开“技术详情”即可暂停，收起后继续。鼠标悬停、用 Tab 键进入提示框或切到其他浏览器标签页也会暂停。暂停时横条保持原色和长度，所有暂停条件解除后从剩余时间继续。需要排查时，点击“复制详情”，将诊断信息交给维护人员。无需提供账号密码或 Cookie。

**工作台**　点击管理导航中的标志或 CASINO Lab 可返回工作台。工作台显示在组成员、校友、论文和图片数量。需要恢复已删除的内容时，从导航进入“回收站”。

**成员与校友**　找到成员后点击“编辑”，可同时修改基本信息、身份、简介和照片。“个人介绍”支持加粗、列表、链接和即时预览。“编辑原文”可直接修改 Markdown。“个人照片”可上传新照片或从本人的历史照片中选择。单独管理旧照片时进入“资产管理 → 图片 → 成员照片 → 历史照片”。

点击缩略图后保存，即可换回旧照。“移除照片”会清空官网当前照片。换下或移除的本人站内照片长期保留，只有在资产页点击“删除照片”才进入 30 天回收期。删除整名成员时，历史照片会随成员进入回收站。旧共用图片、外链、缺失文件和无法确定归属的旧照片不会自动加入个人历史，初始化原件仍受保护。

每人必须选择一个中英文对照身份。“成员身份”旁显示当前状态。毕业或离组时填入真实年月，上限为服务器 UTC+8 当月。填写年月后会出现“清空”，点击并保存后恢复为在读或在组。官网以身份英文显示，校友不附加 ALUMNUS。姓氏输入后自动大写，英文名可留空，官网示例为 Ben Chon Kit LAO。所有图片均取消替代文字。个人照片只保存路径或已有网址，合照与一般图片可填写说明。所有图片不保留来源。图片列表优先显示说明，缺少说明时显示类别与 ID。PDF 和外链仍有显示名称、说明与来源。

“导入单人资料”可读取不超过 252 KiB 的单人 JSON 文件。浏览器只载入 `bioMarkdown`，照片保持原样，请勿选择整站备份。核对预览后点击“保存”，再到官网成员页确认。若出现版本冲突，请先复制未保存的文字，再重新读取成员资料并核对差异。

**论文标签**　输入标签后按 Enter，点击 × 移除。输入时可选用已有标签。首尾空白会移除，不区分大小写，重复时保留第一次的拼写。后台搜索可输入标签的一部分，也可选定一个完整标签筛选。官网直接列出全部论文，点击标题可在详情中查看标签。Conference、Journal、Workshop 使用英文显示。

**新增成员**　填写姓氏和名字后，“关联已有论文”会列出匹配的论文、原署名和作者位置。唯一匹配会预选，可取消。缩写、同名或一篇论文中多个候选需手动核对。已关联其他人的位置不会被覆盖。在原页遇到冲突时，成员和关联均尚未写入。页面保留照片及其余选择并标出冲突项。核对后点击“保存成员并关联 N 篇”或“仅保存成员”。

**长时间编辑**　登录到期前五分钟会提示，闲置将到期时可点“继续登录”。接近八小时上限时请先保存再登录。其他管理员同时修改同一记录时，逐项核对我的输入和最新内容后再提交。断线后保留原页，等恢复连接再按保存，系统会先按原 ID 核对不确定的写入结果。表单不会永久储存在浏览器内。

**独立个人网站**　`personal_frontend/dist/` 随 gateway 镜像发布，由 Git 保存。成员编辑和数据卷备份均不包含该站。更新个人站文件后需重新构建并切换 gateway。首次接入见[个人站切换](#personal-site)。

**升级后检查**　重新构建 gateway 时会检查 Nginx 的 `auth_request` 模块。用管理入口预览一张已有站内图片，退出登录后在同一管理端口重新打开该图片地址，应返回 401。官网端口仍可访问已公开图片。管理端不预览外部图片，不要为此放宽来源限制或关闭鉴权。

**现有站点按第 1 节更新。** 重新构建时由 API 镜像安装 Pillow、pikepdf、python-multipart、defusedxml 和 librsvg，主机无需安装 Python 或图像工具。管理进程重启后需重新登录。旧 `faculty` 身份在升级时转换为“教授”。新密码要求 8–128 位，包含大写字母、小写字母、数字、符号中至少三类。已有密码仍可登录。

1. 在“成员与校友”中编辑照片，或在“资产管理 → 图片”下选择首页合照或一般图片。支持 JPG、JPEG、PNG、WebP、静态 SVG。每张最多 10 MiB、2500 万像素。头像单选，其他图片每批最多 10 张。选择后先在浏览器预览，点保存才上传。队列逐张提交，失败时仅重试失败项目。
2. 打开“论文管理 → 新增”，在表单顶部拖入或选择一个 PDF，最大 10 MiB。也可不选文件，直接填写。浏览器会读取文档属性与首页文字，点击“保存”才上传。请逐项核对标题、作者顺序、发表年份、类型、会议或期刊全称和简称，以及从 DOI 或 arXiv 编号生成的来源网址。带“PDF 识别”的内容请核对，未识别的默认年份另有提示。所有预填项均可改，手动修改后对应标记消失。PDF 识别和单行输入的候选成员需手动选择。
   - 识别不完整、扫描件或读取超时时可手动填写，也可点击“跳过识别”。不要把当前年份和默认类型当作已核实的出版信息。
   - 批量录入时，按论文顺序粘贴署名，如 `Jane Doe, Li Yu, Alex Chen`。支持英文逗号、中文逗号和换行。单个署名含逗号时用英文双引号包住，如 `"Doe, Jane", Li Yu`。点击“批量添加”后，系统保留已填写的行并追加新作者，跳过空项，保留重复署名。
   - 批量添加时，姓名唯一匹配且无冲突的成员会自动填入。例如署名 `Chon Kit Lao` 可以关联到 `Ben Chon Kit LAO`，原署名不变。绿色边框、浅绿底和对勾表示已关联，白底“外部作者”表示未关联。改写署名使匹配失效时会撤销本次自动关联，手动选择和已保存的关联会保留。
   - 同名、多个作者指向同一成员或其他行已关联该成员时，请逐一核对。仅匹配过往署名的候选仍需确认，可逐行选择，也可点击“确认关联 N 位成员”选中本批剩余的无冲突候选。最后点击“保存”才写入论文。
   - 每行只需填写“论文署名”。如需关联，点击“关联成员”下的“外部作者”或已选姓名，可直接选人，也可在展开的列表内按姓名、英文名或历史署名搜索。当前选项带有对勾。选定成员时仅补全空白署名，选“外部作者”可解除关联并保留署名。
   - 搜索时可用方向键浏览。按回车移到第一项，再按回车确认选中。按 Esc 或点击面板外部收起，原有关联不变。
   - 有两位或以上作者时，按住左侧六点手柄拖动整行，松开后序号自动更新。靠近屏幕上下边缘可滚动长名单，按 Esc 可取消拖动。也可用 Tab 聚焦手柄后按 ↑ 或 ↓ 调整顺序，按 Home 或 End 移到首位或末位。署名和成员关联随整行移动，点击“保存”后官网按新顺序显示。
   - 标题、DOI 或 arXiv 编号与已有记录相同时，表单会显示候选论文。已有 PDF 可下载核对。保存时服务器再检查文件内容，发现重复会先暂停保存。选“返回修改”可继续编辑。确实需要保留两条时才选“确认继续保存”。如果是更新同一篇论文，请返回列表编辑原记录。
   - 重新选择或取消文件会撤销未修改的预填内容。替换已有 PDF 时保留原有资料、作者关联及手动输入。
   - 系统根据表单预览保存名称，可手动改名或恢复自动命名。手动重名时确认建议名称再保存。仅编辑论文资料不改原路径。重命名后检查对外分享的旧链接。
3. 保存后检查文件大小提示，确认官网能显示图片或下载 PDF。有效签名结构的 PDF 保留原字节，无损压缩未变小时也保留原件。加密、损坏、含危险动作或附件的 PDF 需先从可信来源重新导出。SVG 不可引用外部资源或脚本。转换超时或工具缺失时，按本节“技术故障”处理。
4. 删除前核对名称和关联数量。成员移除后论文仍在，署名与顺序保持原样，成员链接自动解除。移除论文会同时更新成员个人页。初始资源、品牌资源及仍有引用的文件不会被自动删除。
5. 在“回收站”中选择类别，可按名称查询、切换时间排序和查看原始资料。30 天内点击“恢复”即可恢复记录及其受管附件，剩余 3 天内会醒目标出。恢复论文后检查下载链接。遇到同名 PDF 时可确认建议名，遇到作者变化时需明确选择是否跳过冲突。被重新占用的 ID 不允许覆盖。恢复后核对成员页面，按需手动补齐缺失的作者关联。
6. 单独删除的历史照片只能恢复到原成员的历史列表，不会更改当前照片。如果原成员也已删除，请先恢复该成员。其他单独替换或移除的受管文件按原类别恢复。普通文件先选择目标并核对后保存。回收站只在当前卷内保留，不加入定期配套快照，整卷丢失时不能用回收站代替备份。
7. 管理服务启动及每 24 小时清理过期记录和文件，不新增 cron。上传与回收依赖同一个 Linux 本地数据卷的文件锁及硬链接。不要手工移动或删除 `private/managed.json`、`private/portraits/`、`upload-temp/`、`upload-journal/`、`trash/` 及数据库日志。若提示文件操作待恢复，保留原卷，在原路径启动管理服务，检查日志和 `sh deploy/lab.sh maintenance check-files /data/public`，再重新备份。

300 篇论文各 10 MiB 约占 2.93 GiB。还要留出图片、私有回收站、临时文件、近三個月的 `versions/` 和恢复演练的磁盘空间。静态快照限制按原件大小计算。上传会检查能否再容纳一份静态副本及安全余量，不能替代主机磁盘监控。回收站并非长期备份。旧快照或只有整站 JSON 的重建缺少后台文件清单，原有文件默认受保护。

## 注意事項與排錯

<a id="日常內容與檔案維護"></a>

### 文件中断与审计归档

当上传或替换中断时，管理服务需要通过审计事件判断文件是否已经提交。检测到待处理日志后，离线写入、归档和快照会拒绝继续。保留原卷、数据库和日志，不手动删除 `pending.json`。在原路径启动 `admin-api`，已经运行时可在维护时段重启该服务。确认服务健康后执行 `sh deploy/lab.sh maintenance check-files /data/public`，成功后再重试原操作。

工作台和操作记录页在整表达到 24 MiB 或 100,000 条记录时会提醒归档。内部监测的 `AUDIT_CAPACITY` 表示达到 24 MiB，`AUDIT_STATUS_UNAVAILABLE` 表示未能核对容量。筛选记录不会消除提示。完整读取的上限是 32 MiB，超过后仍可分页和流式导出。

**仅在确认保留期后手动归档。** 以下示例保留最近 90 天。只需导出时，可单独执行 `sh deploy/lab.sh cli export-audit /data/private/audit-export.csv`，不删除记录。归档命令会先将全部审计写入新的私有 CSV 并同步落盘，成功后才删除早于保留期的在线记录。不要把归档放入公开目录。归档会短暂停止管理服务，恢复后管理员需要重新登录。

```sh
(
  set -eu
  cd /home/admin/lab_backend
  archive="/data/private/audit-$(date -u +%Y%m%dT%H%M%SZ).csv"
  sh deploy/lab.sh stop admin-api
  trap 'sh deploy/lab.sh start admin-api' EXIT
  sh deploy/lab.sh cli prune-audit "$archive" --keep-days 90
)
sh deploy/lab.sh ps admin-api
```

确认管理服务恢复健康后再检查容量提示。归档文件保存在当前 Docker 数据卷的私有目录，数据卷重新创建时不会自动带入。

### 日常编辑与排错

- **导入与文件检查**　姓、名、链接名称、论文标题和作者署名不能只填空白。导入时同样检查个人链接引用的站内文件，包括简历 PDF。逐条校验失败时，命令会提示 CSV 表名、数据序号和原因，不显示姓名、网址或文件路径。表头不计入序号，多行简介仍算一条数据。
- **排查缺档**　`check-files` 先报告缺档，文件齐全后再按记录核对用途、后缀和本地文件头。`invalidTypes` 按资源列出不匹配数量。在后台重新选择正确的图片或 PDF 后再检查。外部网址不发起下载。
- **检查历史照片**　`check-files` 同时核对私有目录的成员归属、图片和说明文件。出现 `invalidPortraitHistory` 时先保留原卷并核对完整备份。损坏的照片不提供选用，完整备份也会拒绝不匹配的历史文件。不要直接将历史目录复制到官网。
- **日常编辑**在管理后台进行。展开作者行内的“关联成员”即可搜索和选择成员，论文署名可以独立修改。批次 CSV 在停止 `admin-api` 後以唯讀目錄掛入 tools，先執行 `python -m lab_backend.cli import-csv /imports` 預覽，再加 `--apply`。只新增、既有 ID 跳過。完成後 `sh deploy/lab.sh maintenance check-files /data/public` 並啟動管理服務。
- **页面文字**　在管理后台双击预览中的文案，可跨页修改后点“保存并公开”。刷新官网即可看到更新。其他固定设置仍由维护工具管理，修改前备份，修改后执行缺档检查。
- **照片和 PDF** 由[管理后台](#media)上传，管理员无需填写服务器路径。若替換整個 `public/` 目錄，需要重新建立 gateway 以掛載新目錄。
- **忘記管理密碼**。停止管理服務後，執行 `sh deploy/lab.sh cli recover-admin` 為既有具名帳戶設新密碼，再執行 `sh deploy/lab.sh up -d admin-api`。日常新增帳戶可從已登入的管理頁操作。
- **健康與告警**用 `sh deploy/lab.sh maintenance monitor` 作一次檢查，或用 `sh deploy/lab.sh watch` 啟用第四個監測容器。healthz 看程序、readyz 看資料。監測會報服務不可用、持續無法讀取、資料磁碟不足、備份失敗、距上次成功備份超過 12 天或配對不符。異地副本、新備份磁碟空間及對外通知由維護者另行監測。
- **端口衝突**先執行 `ss -ltnp`、`docker ps` 確認目前擁有者。HTTP 和 HTTPS 模式的管理端口不同。明文 GET／HEAD 到正式 27182 會跳回同端口 HTTPS；管理寫入須直接用 HTTPS。啟用 80 的這次入口更新需要重建 gateway。
- **503 或 SQLite journal**先檢查磁碟空間、`sh deploy/lab.sh logs --tail=50 admin-api public-api`、資料卷選擇及權限，讓管理服務在原路徑恢復交易。保留 journal 和卷，不以刪檔或 `down -v` 排錯。
- **備份還原權限**：從異地取回後，主機上層私有目錄可由 root 獨佔，實際掛進容器的版本目錄須讓 UID 10001 可讀及進入。機密、業務 JSON、圖片、匯出與備份只保存在私人位置。
