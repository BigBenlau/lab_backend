#!/bin/sh
# 從管理員獲准的外網執行。curl 使用正常 DNS、憑證名稱與系統信任鏈。
set -eu
if [ "$#" != 1 ] && { [ "$#" != 2 ] || [ "$2" != --www ]; }; then
    echo '用法：sh deploy/check-site.sh SAS公网IPv4 [--www]' >&2
    exit 2
fi
case "$1" in ''|*[!0-9.]*) echo '請提供 IPv4' >&2; exit 2;; esac
check() {
    actual=$(curl --noproxy '*' -sS --connect-timeout 5 --max-time 12 -o /dev/null -w '%{http_code} %{redirect_url}' "$1")
    if [ "$actual" != "$2" ]; then
        # 固定格式避免部分 sh 把紧随变量的中文标点当成变量名的一部分。
        printf '失败 %s（收到 %s，预期 %s）\n' "$1" "$actual" "$2" >&2
        exit 1
    fi
}
# 所有证书名称都应在管理端口保留端口号，匿名请求仍然只能看到登录页。
check_admin() {
    check "http://$1:27182/" "302 https://$1:27182/"
    check "https://$1:27182/" '200 '
    check "https://$1:27182/api/v1/auth/session" '401 '
}
for host in casino.ye.wang crab.ye.wang ye.wang "$1"; do
    path='/api/home?check=1'
    check "http://$host$path" "301 https://$host$path"
    check "http://$host:443$path" "302 https://$host$path"
    check "https://$host/" '200 '
    check "https://$host$path" '200 '
    check_admin "$host"
    echo "$host 通過"
done

# DNS 切换前只检查旧站。切换后同时验证个人站资源及与官网、后台的隔离。
if [ "${2:-}" = --www ]; then
    host=www.ye.wang
    path='/styles.css?check=1'
    check "http://$host$path" "301 https://$host$path"
    check "http://$host:443$path" "302 https://$host$path"
    for path in / /styles.css /robots.txt /sitemap.xml /assets/fonts/fonts.css /assets/fonts/bitter-latin.woff2 /assets/kanye-ye-wang.jpg; do
        check "https://$host$path" '200 '
    done
    for path in /api/home /api/v1/auth/session /data/site.json /lab.js; do
        check "https://$host$path" '404 '
    done
    check_admin "$host"
    echo "$host 通過"
fi
