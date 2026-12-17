#!/bin/bash
# 在 SAS 主機協調 Docker 與兩個唯讀 TLS 掛載。ACME 帳戶和站點私鑰只存私人目錄。
set +x  # 即使从调试终端启动，也不回显带邮箱的命令参数。
set -euo pipefail
umask 077
stage=configuration
tmp=''
inspect_expiry=false

# 手动执行和 cron 共用同一日志入口。只传固定事件、阶段和校验过的到期时间。
# 日志服务故障不能触发证书回滚，也不能把原有的失败退出码改为成功。
log_event() {
  logger -t lab-tls -p "${2:-daemon.info}" -- "$1" || echo '无法写入 TLS 状态日志' >&2
}
log_result() {
  local expiry pattern='^notAfter=([0-9]{4}-[0-9]{2}-[0-9]{2}) ([0-9]{2}:[0-9]{2}:[0-9]{2})Z$'
  # 只提取 UTC 时间。OpenSSL 不支持该格式时仍记录事件，绝不转发原始输出。
  if expiry=$(openssl x509 -in "$cert" -noout -enddate -dateopt iso_8601 2>/dev/null) &&
     [[ $expiry =~ $pattern ]]; then
    log_event "$1 expires=${BASH_REMATCH[1]}T${BASH_REMATCH[2]}Z"
  else
    log_event "$1"
  fi
}

# 部分 OpenSSL 版本在报告将过期时仍返回 0。只识别两种固定输出，其他情况视为无法核对。
expiry_state() {
  local output
  output=$(LC_ALL=C openssl x509 -in "$1" -noout -checkend "$2" 2>/dev/null) || :
  case "$output" in
    'Certificate will not expire') echo valid ;;
    'Certificate will expire') echo due ;;
    *) echo unknown ;;
  esac
}

# 检查两处实际安装的叶证书，不使用 lego 缓存。输出只含固定事件和入口名。
check_expiry() {
  local dir file endpoint event priority status rc=0
  for dir in "${dirs[@]}"; do
    file=$dir/cert.pem
    endpoint=public
    if [[ $dir == secrets/tls ]]; then endpoint=admin; fi
    priority=daemon.err
    event=CERT_UNREADABLE
    if [[ -f $file && ! -L $file ]]; then
      status=$(expiry_state "$file" 86400)
      if [[ $status == valid ]]; then continue; fi
      if [[ $status == due ]]; then
        case "$(expiry_state "$file" 0)" in
          due) event=CERT_EXPIRED ;;
          valid) event=CERT_EXPIRING; priority=daemon.warning ;;
        esac
      fi
    fi
    log_event "$event endpoint=$endpoint" "$priority"
    rc=1
  done
  return "$rc"
}

finish() {
  local rc=$?
  trap - EXIT HUP INT TERM
  # 回滚也可能失败。先记录最初的失败阶段，再按原有规则恢复挂载。
  if (( rc != 0 )); then log_event "FAILED stage=$stage" daemon.err; fi
  # 取得锁并完成上一次恢复后才会创建 tmp，提前退出时不能碰其他任务的 pending。
  if [[ -n $tmp ]]; then
    rm -rf -- "$tmp"
    if [[ -d $pending ]]; then recover; fi
  fi
  # 续期失败时也要检查回滚后的版本。告警独立于续期结果，不能把失败改成成功。
  if "$inspect_expiry"; then check_expiry || true; fi
  exit "$rc"
}
trap finish EXIT
image=goacme/lego:v5.6.0
validator=lab-tls-validation
trust=/etc/ssl/certs/ca-certificates.crt
die() { echo "$*" >&2; exit 1; }
[[ ( $# == 1 && $1 == check-expiry ) ||
   ( ( $# == 1 || ( $# == 2 && $2 == --add-www ) ) && ( $1 == issue || $1 == renew ) ) ]] ||
  die '用法：lab-tls issue、renew 或 check-expiry。仅在个人站 DNS 就绪后首次签发或续期时附加 --add-www'
[[ $EUID == 0 ]] || die '請以部署管理權限執行'
# 從私人安裝目錄定位專案，不依賴 cron 的工作目錄或主機外部路徑檔。
[[ ! -L $0 ]] || die '請使用已安裝的實體腳本'
bin=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
[[ $bin == */secrets/bin ]] || die '請先執行 bash deploy/host.sh install'
cd -P -- "${bin%/secrets/bin}"
state="$PWD/secrets/host"
[[ ! -L secrets && ! -L secrets/bin && -d $state && ! -L $state ]] || die '找不到專案內的私有設定'
for path in lock ip email lego lego/certificates pending previous restored; do
  [[ ! -L $state/$path ]] || die '私有設定及憑證目錄不可使用符號連結'
done
exec 9>"$state/lock"
flock -w 10 9 || die '另一個 TLS 維護任務正在執行'
[[ -f deploy/compose.yml ]] || die '找不到專案 Compose 設定'
lab() { sh deploy/lab.sh "$@"; }

# 先檢查完整設定和兩組 PEM，再讓舊 worker 完成手上的連線。
reload_gateway() {
  local attempt
  for attempt in {1..10}; do
    if lab exec -T gateway sh -ec '
      test -s /tmp/nginx.pid
      if [ -f /etc/lab/https-redirect.conf ]; then
        sh /etc/lab/entrypoint.sh refresh-redirects
      fi
      nginx -t -c /tmp/nginx.conf && nginx -s reload -c /tmp/nginx.conf
    '; then return 0; fi
    sleep 1
  done
  return 1
}

# 私鑰暫存於同一個私有目錄。rename 同時讓 Nginx 在 reload 時看見新 inode。
replace_pem() {
  local source=$1 target=$2 staging=${2%/*}/.lab-tls-next
  install -o 10001 -g 10001 -m 0600 -- "$source" "$staging"
  mv -fT -- "$staging" "$target"
}

# pending 記錄跨兩個目錄的安裝進度，讓中斷後的排程能一起還原。
pending=$state/pending
dirs=(secrets/public-tls secrets/tls)
for dir in "${dirs[@]}"; do
  for path in secrets "$dir" "$dir/cert.pem" "$dir/key.pem"; do
    [[ ! -L $path ]] || die 'TLS 安裝目錄及 PEM 必須是實體路徑'
  done
done
if [[ $1 == check-expiry ]]; then
  # 独立检查不会签发、恢复挂载、调用 Docker 或触发重载。
  trap - EXIT
  if check_expiry; then
    echo '两个入口的已安装证书距到期均超过 24 小时'
    exit 0
  fi
  die '证书即将到期、已过期或无法读取，请查看 lab-tls 日志'
fi
if [[ $1 == renew ]]; then inspect_expiry=true; fi
recover() (
  set -e
  if [[ $(docker inspect -f '{{index .Config.Labels "lab.tls"}}' "$validator" 2>/dev/null) == validation ]]; then
    docker rm -f "$validator" >/dev/null
  fi
  if [[ -f $pending/preparing ]]; then
    # 驗證尚未動過線上 PEM，不必觸碰已在服務的 Nginx。
    rm -rf -- "$pending"
    exit 0
  fi
  for dir in "${dirs[@]}"; do
    for file in cert.pem key.pem; do
      old="$pending/${dir##*/}-$file"
      if [[ -f $old ]]; then
        replace_pem "$old" "$dir/$file"
      else
        rm -f -- "$dir/$file"
      fi
    done
    rm -f -- "$dir/.lab-tls-next"
  done
  if [[ -f $pending/was-running ]]; then
    # 相容舊腳本因停站後中斷而留下的 pending。
    if [[ -z $(lab ps --status running -q gateway) ]]; then lab start gateway; fi
    reload_gateway
  elif [[ -f $pending/reload ]]; then
    reload_gateway
  fi
  rm -rf -- "$state/restored"
  mv "$pending" "$state/restored"
)
if [[ -d $pending ]]; then
  stage=recovery
  echo '恢復上一次中斷的 TLS 操作' >&2
  recover
  stage=configuration
fi
# 首次與續期共用同一份識別清單。IP 由 SAS 的私人設定提供，地址變更時使用新的快取。
domains=(casino.ye.wang crab.ye.wang ye.wang)
[[ -r $state/ip ]] || die '請在 secrets/host/ip 填寫 SAS 的公網 IPv4'
ip=$(<"$state/ip")
[[ $ip =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || die '請填寫 SAS 的公網 IPv4'
IFS=. read -ra octets <<< "$ip"
for part in "${octets[@]}"; do
  [[ $part == 0 || $part != 0* ]] && (( 10#$part <= 255 )) || die 'IPv4 各段須為 0 至 255，且不含前置零'
done
# 服务器可以先换镜像，再改 DNS。只在明确要求，或正在使用的证书已包含 www 时
# 才签发五项身份。以上一次成功安装的 PEM 为准，失败或回滚不会改变 cron 的目标。
cert_name="lab-web-$ip"
include_www=false
known_names=false
for dir in "${dirs[@]}"; do
  # 只要一个入口还保留可识别的站点名，就能修复另一份挂载。x509 能解码不代表有 SAN。
  [[ -f $dir/cert.pem ]] || continue
  names=$(openssl x509 -in "$dir/cert.pem" -noout -ext subjectAltName 2>/dev/null) || continue
  names=${names//,/$'\n'}
  if grep -Eiq '^[[:space:]]*DNS:www\.ye\.wang[[:space:]]*$' <<< "$names"; then
    include_www=true
    break
  elif grep -Eiq '^[[:space:]]*DNS:((casino|crab)\.)?ye\.wang[[:space:]]*$' <<< "$names"; then
    known_names=true
  fi
done
if [[ ${2:-} == --add-www ]]; then
  include_www=true
elif ! "$include_www" && ! "$known_names" &&
     [[ $1 == renew || -e secrets/public-tls/cert.pem || -e secrets/tls/cert.pem ]]; then
  # 两套缓存可以同时存在。缺失所有挂载时不能猜测上次启用了哪些域名，
  # 否则 cron 可能把正在服务的五项证书替换为旧证书，导致个人站证书不匹配。
  die '无法确认已安装的站点域名，请先核对并恢复证书挂载'
fi
if "$include_www"; then
  domains+=(www.ye.wang)
  # 分开缓存。扩展证书失败时不能覆盖旧站尚未到期的缓存或迫使它重新签发。
  cert_name="lab-web-www-$ip"
fi
request=()
for name in "${domains[@]}" "$ip"; do request+=(--domains "$name"); done
email=$(<"$state/email")
cert="$state/lego/certificates/$cert_name.crt"
key="$state/lego/certificates/$cert_name.key"
renew_days=3
install -d -m 0700 -o 10001 -g 10001 "$state/lego"

# 核對實際送出的葉憑證、身份、信任鏈。連到本機映射，公網防火牆另從外部核對。
fingerprint() { openssl x509 "$@" -noout -fingerprint -sha256; }
# 对比安装前的叶证书，指纹仅用于判断，不写入日志。重装同一张证书或修复
# 单个挂载不重复统计。上次签发后回滚，本次从缓存真正换证仍算一次成功。
replaces_both_certs() {
  local current previous dir
  current=$(fingerprint -in "$cert") || return 1
  for dir in "${dirs[@]}"; do
    previous=$(fingerprint -in "$state/previous/${dir##*/}-cert.pem") || return 1
    [[ $previous != "$current" ]] || return 1
  done
} 2>/dev/null
served_identity() {
  local port=$1 expected=$2 seen
  shift 2
  # 讀完整握手回應，僅把公開憑證交給 x509。
  seen=$(timeout 8 openssl s_client -connect "127.0.0.1:$port" "$@" \
    -verify_return_error -CAfile "$trust" </dev/null 2>/dev/null |
    sed -n '/^-----BEGIN CERTIFICATE-----$/,/^-----END CERTIFICATE-----$/p' |
    fingerprint) || return 1
  [[ $seen == "$expected" ]]
}
serving() {
  local expected port name
  expected=$(fingerprint -in "$cert") || return 1
  for port in 443 27182; do
    # 域名握手带 SNI，裸 IP 使用默认证书。两个端口的所有身份都应收到同一指纹。
    for name in "${domains[@]}"; do
      served_identity "$port" "$expected" -servername "$name" -verify_hostname "$name" || return 1
    done
    served_identity "$port" "$expected" -noservername -verify_ip "$ip" || return 1
  done
}
verify_identities() {
  # 分別檢查 DNS 與 IP，快取、簽發後及到期窗口一律套用同一組身份規則。
  local name actual expected
  local verify=(openssl verify "$@" -purpose sslserver -CAfile "$trust" -untrusted "$cert")
  # 比對完整 SAN 集合與型別，排除萬用字元、額外名稱及被當成 DNS 名稱的 IP。
  actual=$(openssl x509 -in "$cert" -noout -ext subjectAltName | sed '1d' | tr ',' '\n' |
    sed 's/^[[:space:]]*//; s/[[:space:]]*$//' | LC_ALL=C sort) || return 1
  expected=$({ printf 'DNS:%s\n' "${domains[@]}"; printf 'IP Address:%s\n' "$ip"; } | LC_ALL=C sort) || return 1
  [[ $actual == "$expected" ]] || return 1
  for name in "${domains[@]}"; do
    "${verify[@]}" -verify_hostname "$name" "$cert" || return 1
  done
  "${verify[@]}" -verify_ip "$ip" "$cert"
}
fresh() {
  [[ -s $cert && ! -L $cert ]] || return 1
  # 在續期門檻的未來時間驗證整條鏈，直接用 verify 的退出碼判斷。
  local deadline
  deadline=$(( $(date +%s) + renew_days * 86400 ))
  verify_identities -attime "$deadline" >/dev/null 2>&1
}
verify_pair() {
  local candidate=${1:-$key}
  [[ -f $cert && ! -L $cert && -f $candidate && ! -L $candidate ]] || return 1
  verify_identities >/dev/null 2>&1 || return 1
  openssl x509 -in "$cert" -noout -pubkey > "$tmp/cert.pub" || return 1
  openssl pkey -in "$candidate" -passin pass: -pubout > "$tmp/key.pub" || return 1
  cmp -s "$tmp/cert.pub" "$tmp/key.pub"
}

stage=gateway
running=$(lab ps --status running -q gateway)
if [[ -n $running ]]; then
  lab exec -T gateway sh -c 'test "$LAB_HTTP_TEST" = false' || die '先完成 HTTP 測試入口切換'
  lab exec -T gateway grep -Fxq 'include /etc/lab/acme-stream.conf;' /tmp/nginx.conf ||
    die '請先依部署手冊更新支援線上續期的 gateway'
  if [[ ${2:-} == --add-www ]]; then
    lab exec -T gateway grep -Fq 'server_name www.ye.wang;' /tmp/nginx.conf ||
      die '请先更新 gateway 并核对个人站配置'
  fi
else
  [[ $1 == issue ]] || die 'gateway 未運行，請先恢復服務再續期'
  for dir in "${dirs[@]}"; do
    [[ ! -e $dir/cert.pem && ! -e $dir/key.pem ]] || die '已安裝憑證，請先啟動 HTTPS gateway 再執行 renew'
  done
fi

stage=cache
tmp=$(mktemp -d "$state/work.XXXXXXXX")
trap 'exit 1' HUP INT TERM

issue=true
if fresh && ! verify_pair >/dev/null 2>&1; then
  # 有效葉憑證可能遺失快取私鑰。先嘗試已安裝且公鑰吻合的副本。
  for dir in "${dirs[@]}"; do
    if verify_pair "$dir/key.pem" >/dev/null 2>&1; then
      replace_pem "$dir/key.pem" "$key"
      break
    fi
  done
  if ! verify_pair >/dev/null 2>&1; then
    # 隔離無法使用的快取，讓 lego 重新簽發；現用 PEM 仍服務至新憑證通過核對。
    quarantine=$(mktemp -d "$state/invalid-cache.XXXXXXXX")
    for ext in crt key json issuer.crt; do
      old="$state/lego/certificates/$cert_name.$ext"
      if [[ -e $old || -L $old ]]; then mv -- "$old" "$quarantine/"; fi
    done
  fi
fi
if fresh && verify_pair; then
  issue=false
  if [[ -n $running ]] &&
     cmp -s "$cert" secrets/public-tls/cert.pem && cmp -s "$key" secrets/public-tls/key.pem &&
     cmp -s "$cert" secrets/tls/cert.pem && cmp -s "$key" secrets/tls/key.pem && serving; then
    echo '兩個端口已使用有效版本'
    log_result CHECK_OK
    exit 0
  fi
else
  docker image inspect "$image" >/dev/null || die '請先下載手冊指定的 lego 映像'
fi

stage=backup
mkdir "$tmp/backup"
for dir in "${dirs[@]}"; do
  install -d -o 10001 -g 10001 -m 0700 "$dir"
  for file in cert.pem key.pem; do
    if [[ -f $dir/$file ]]; then cp -p -- "$dir/$file" "$tmp/backup/${dir##*/}-$file"; fi
  done
done
touch "$tmp/backup/preparing"
if [[ -n $running ]]; then touch "$tmp/backup/reload"; fi
mv "$tmp/backup" "$pending"

if "$issue"; then
  stage=issuance
  # 網站上線後由 gateway 分流。首次上線前才由 lego 直接綁定公網 443。
  if [[ -n $running ]]; then
    log_event RENEW_STARTED
    network=(--network lab-backend_edge)
  else
    log_event ISSUE_STARTED
    network=(-p 0.0.0.0:443:8443)
  fi
  # lego 可能输出邮箱、站点标识和密钥路径，同时关闭临时容器日志和终端回显。
  timeout -k 15s 5m docker run --rm --log-driver none --name "$validator" --label lab.tls=validation \
    --pull=never --read-only --cap-drop ALL --security-opt no-new-privileges \
    --user 10001:10001 --tmpfs /tmp:rw,nosuid,nodev,size=16m \
    "${network[@]}" --mount "type=bind,src=$state/lego,dst=/state" \
    "$image" run --accept-tos --email "$email" --path /state "${request[@]}" \
    --cert.name "$cert_name" --force-cert-domains --profile shortlived \
    --tls --tls.address :8443 --ari-disable --renew-days "$((renew_days + 1))" --no-random-sleep \
    >/dev/null 2>&1 || die '证书签发失败，请检查 DNS、443 验证入口及 lego 运行环境'
  fresh || die '未取得新的有效期，保留上次部署'
  verify_pair >/dev/null 2>&1 || die '新证书的身份、信任链或密钥校验失败'
  log_event CERTIFICATE_ISSUED
fi

stage=installation
rm -- "$pending/preparing"
for dir in "${dirs[@]}"; do
  replace_pem "$cert" "$dir/cert.pem"
  replace_pem "$key" "$dir/key.pem"
done
if [[ -n $running ]]; then
  stage=reload
  reload_gateway
  stage=handshake
  for attempt in {1..10}; do
    if serving; then break; fi
    (( attempt < 10 )) || die '兩個端口的握手或憑證指紋檢查失敗'
    sleep 1
  done
  log_event NGINX_RELOADED
fi
# 在线换证必须通过所有握手且提交成功。仅签发、发出重载信号或回滚都不算成功。
stage=commit
rm -rf -- "$state/previous"
mv "$pending" "$state/previous"
if [[ -z $running ]]; then
  log_result INSTALL_SUCCESS
elif replaces_both_certs; then
  log_result RENEW_SUCCESS
else
  log_result REPAIR_SUCCESS
fi
echo "已安装 ${#domains[@]} 个域名及 SAS 公网 IPv4 的共用证书"
