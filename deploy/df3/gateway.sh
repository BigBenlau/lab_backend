#!/bin/bash
# 启停临时入口时只重建 gateway。更新已挂载的站点使用 reload，不重建容器。
set -euo pipefail
umask 077
fail() { echo "DF3：$*" >&2; exit 1; }
addon=$(cd -P -- "$(dirname -- "$0")" && pwd)
# 上传目录可留在原项目之外。仓库内执行时仍默认使用原项目根目录。
cd -P -- "${2:-$addon/../..}"
[[ -f deploy/lab.sh && -f deploy/https-redirect.conf ]] || fail '请把现有网关项目根目录作为第二个参数'
lab() { sh deploy/lab.sh "$@"; }
shared() { lab -f "$addon/compose.yml" "$@"; }
mode=${1:-}
case "$mode" in check|enable|status|check-reload|reload|disable) ;; *) fail '用法：bash gateway.sh check|enable|status|check-reload|reload|disable [网关项目根目录]' ;; esac
[[ $EUID == 0 ]] || fail '请在服务器的 root 终端操作'
dir=maintenance/df3
host=secrets/host
for path in secrets "$host" "$host/ip" "$host/backup.lock" "$host/lock" maintenance "$dir" "$dir/active" "$dir/active.next" "$dir/df3.conf"; do
    [[ ! -L $path ]] || fail "不允许符号链接 $path"
done
if [[ $mode == enable || $mode == disable || $mode == reload || $mode == check-reload ]]; then
    # 顺序与 Lab 发布、备份和证书更新一致。
    exec 9>>"$host/backup.lock"; flock -w 60 9
    exec 8>>"$host/lock"; flock -w 360 8
fi
[[ ! -e maintenance/releases/pending && ! -e $host/pending ]] || fail '先完成原有发布或证书恢复'
ip=$(<"$host/ip")
[[ $ip =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || fail '公网 IPv4 格式有误'
config=$(lab config | sha256sum | cut -d' ' -f1)
volume=lab-backend_lab_data
if [[ -f secrets/active-volume ]]; then volume=$(<secrets/active-volume); fi
[[ $volume != *@sqlite10 ]] || fail '请先确认 Lab 已运行 SQLite11'
tag=$(lab config --images gateway)
image=$(docker image inspect --format '{{.Id}}' "$tag")
[[ $image =~ ^sha256:[a-f0-9]{64}$ ]] || fail '无法确定网关映像'
if [[ -f maintenance/releases/state ]]; then
    read -r revision api web tools watch saved_volume digest < maintenance/releases/state
    [[ $web == "$image" && $config == "$digest" && $saved_volume == "$volume" ]] || fail '现有网关或基础配置与发布记录不符'
fi

# 从回环地址测试，保留真实 Host 和 TLS 校验。无需提前开放云防火墙。
probe() {
    local code scheme=https
    if [[ $1 == 80 ]]; then scheme=http; fi
    code=$(curl --noproxy '*' --silent --show-error --connect-timeout 3 --max-time 8 \
        --retry 4 --retry-all-errors --retry-delay 1 --connect-to "$ip:$1:127.0.0.1:$1" \
        "${@:4}" -o /dev/null -w '%{http_code}' "$scheme://$ip:$1$2")
    [[ $code == "$3" ]] || fail "端口 $1 路径 $2 返回 $code，预期 $3"
}
verify_lab() {
    local id actual
    id=$(lab ps --status running -q gateway)
    [[ $id =~ ^[0-9a-f]+$ ]] || fail '未找到唯一运行中的网关'
    actual=$(docker inspect --format '{{.Image}} {{range .Mounts}}{{if eq .Destination "/srv/public"}}{{.Name}}{{end}}{{end}}' "$id")
    [[ $actual == "$image ${volume%@sqlite11}" ]] || fail '运行中的网关映像或数据卷与配置不符'
    if [[ $mode == check-reload || $mode == reload ]]; then probe 80 / 301; fi
    probe 443 / 200
    lab exec -T gateway nginx -t -c /tmp/nginx.conf
    lab exec -T gateway cat /etc/lab/https-redirect.conf | cmp -s - deploy/https-redirect.conf || fail '线上跳转配置与原文件不符'
    probe 443 /api/home 200
    probe 27182 / 200
    probe 27182 /api/v1/auth/session 401
}
recreate() {
    "$1" up -d --no-deps --no-build --pull never --wait --wait-timeout 100 --force-recreate gateway
}
restore() {
    [[ $(<"$dir/active") == "$config $image" ]] || fail '原配置或镜像已变更，请先核对，保留切换记录'
    lab run --rm --no-deps --pull never -T gateway check-config
    recreate lab
    verify_lab
    lab exec -T gateway sh -ec 'test ! -e /etc/nginx/df3.conf && ! grep -Fq "/etc/nginx/df3.conf" /tmp/nginx.conf'
    # 原入口通过验证后才清理本次生成的活动配置和标记。
    if [[ -f $dir/df3.conf ]]; then unlink "$dir/df3.conf"; fi
    unlink "$dir/active"
    echo '已恢复 Lab 原网关，未删除任何数据卷。'
}

if [[ $mode == disable ]]; then
    [[ -f $dir/active ]] || fail '没有可恢复的接入记录'
    restore
    exit
fi
verify_df3() {
    probe 21425 /health 404
    probe 21425 / 200
    probe 21425 /api/session 401
    # 未登录的握手应被 WebSocket 处理器拒绝。若升级头被吞掉，普通 HTTP 会返回 401。
    probe 21425 /ws 403 --http1.1 -H 'Connection: Upgrade' -H 'Upgrade: websocket' \
        -H "Origin: https://$ip:21425" -H 'Sec-WebSocket-Version: 13' -H 'Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ=='
}

if [[ $mode == status || $mode == check-reload || $mode == reload ]]; then
    verify_lab
    if [[ ! -f $dir/active ]]; then
        [[ $mode == status ]] || fail '未启用活动入口，不能重载'
        echo 'Lab 正常，DF3 入口未启用。'
        exit
    fi
    [[ $(<"$dir/active") == "$config $image" ]] || fail '活动期间原配置或镜像已变化'
    verify_df3
    if [[ $mode == status ]]; then echo "Lab 和 DF3 均正常，https://$ip:21425/"; exit; fi

    # Docker 只读挂载的是单个文件。换名覆盖会使容器继续读旧文件，必须保留原 inode。
    live=$dir/df3.conf
    [[ -f $live && -f $addon/nginx.conf ]] || fail '缺少已安装文件或活动模板'
    lab exec -T gateway cat /etc/nginx/df3.conf | cmp -s - "$live" || fail '容器挂载与磁盘配置不符，未修改'
    work=$(mktemp -d "$dir/reload.XXXXXXXX")
    trap 'rm -f "$work/next" "$work/old"; rmdir "$work"' EXIT
    sed "s/__DF3_IP__/$ip/g" "$addon/nginx.conf" > "$work/next"
    # 只允许原版与本次 Cookie 修正版互换。先还原 IP 占位符再核对整个模板。
    for site in "$live" "$work/next"; do
        digest=$(sed "s/${ip//./[.]}/__DF3_IP__/g" "$site" | sha256sum | cut -d' ' -f1)
        case "$digest" in
            4ca8e0d74d946f103e600b0824b781e214212fe81a6a4b8bf6195226ab737a27) ;;
            7a227e88e0be7fcbcea1f2cfdd8a18ced7f998e16616c3899f4a293b2b4753dd) ;;
            *) fail '非预期的活动配置版本，未修改' ;;
        esac
    done
    lab exec -T gateway sh -ec '
        master=$(cat /tmp/nginx.pid)
        test -r /proc/$master/task/$master/children
        d=$(mktemp -d /tmp/df3.XXXXXXXX)
        trap "rm -f $d/site $d/main; rmdir $d" EXIT
        cat > "$d/site"
        test -s "$d/site"
        test "$(grep -Fxc "    include /etc/nginx/df3.conf;" /tmp/nginx.conf)" = 1
        sed "s|/etc/nginx/df3[.]conf;|$d/site;|" /tmp/nginx.conf > "$d/main"
        nginx -t -c "$d/main"
    ' < "$work/next"
    if [[ $mode == check-reload ]]; then echo '候选配置通过，未写入或重载。'; exit; fi
    if cmp -s "$live" "$work/next"; then echo '活动文件已是目标版本，无需再次更新。'; exit; fi

    # 先留存旧内容。失败时仅还原活动配置，绝不走 disable 或重建网关。
    cp "$live" "$work/old"
    apply_site() {
        cat "$1" > "$live" &&
        lab exec -T gateway cat /etc/nginx/df3.conf | cmp -s - "$1" &&
        lab exec -T gateway sh -ec '
            nginx -t -c /tmp/nginx.conf
            master=$(cat /tmp/nginx.pid)
            children=/proc/$master/task/$master/children
            old=" $(cat "$children") "
            nginx -s reload -c /tmp/nginx.conf
            for i in 1 2 3 4 5; do
                sleep 1
                for pid in $(cat "$children"); do
                    case "$old" in *" $pid "*) continue ;; esac
                    if kill -0 "$pid" 2>/dev/null; then exit 0; fi
                done
            done
            exit 1
        '
    }
    revert_site() {
        trap - EXIT INT TERM HUP
        echo '更新未通过，正在原位恢复活动文件。' >&2
        apply_site "$work/old" || fail "恢复未完成，保留原件 $work/old"
        verify_lab
        verify_df3
        echo "已恢复原配置并核验入口。原件保留在 $work/old" >&2
        exit 1
    }
    trap revert_site EXIT
    trap 'exit 130' INT TERM HUP
    apply_site "$work/next" || exit 1
    verify_lab
    verify_df3
    trap - EXIT INT TERM HUP
    rm -f "$work/old" "$work/next"
    rmdir "$work"
    echo '活动配置已重载，原入口和 21425 复核通过。'
    exit
fi

[[ ! -e $dir/active ]] || fail '已有接入记录，请检查 status，若上次异常中断请执行 disable'
verify_lab
lab exec -T gateway sh -ec 'test "$LAB_HTTP_TEST" = false && grep -Fq "include /etc/lab/https-redirect.conf;" /tmp/nginx.conf'
cert=secrets/public-tls/cert.pem
openssl verify -purpose sslserver -verify_ip "$ip" -untrusted "$cert" "$cert"
openssl x509 -in "$cert" -noout -issuer -enddate
listeners=$(ss -H -ltn 'sport = :21425')
[[ -z $listeners ]] || fail '21425 端口已占用'
net=$(docker network ls --filter 'name=^df3-ingress$' --format '{{.Name}}')
if [[ -n $net ]]; then
    owner=$(docker network inspect df3-ingress --format '{{.Internal}} {{index .Labels "com.docker.compose.project"}} {{index .Labels "com.docker.compose.network"}} {{len .Containers}}')
    [[ $owner == 'true lab-backend df3_net 0' ]] || fail '专网已占用或不属于 Lab，请先核对'
fi
shared config --quiet
if [[ $mode == check ]]; then echo '预检通过，未切换网关。'; exit; fi

# 只生成活动站点，原跳转文件不被覆盖。父目录仅 root 可读，容器以 10001 读取单文件。
install -d -m 0700 "$dir"
tmp=$(mktemp "$dir/df3.XXXXXXXX")
sed "s/__DF3_IP__/$ip/g" "$addon/nginx.conf" > "$tmp"
chmod 0644 "$tmp"
mv -f "$tmp" "$dir/df3.conf"
# 先用无端口的临时容器运行正式入口的 nginx -t，失败时不触碰在线容器。
if ! shared run --rm --no-deps --pull never -T gateway check-config; then
    unlink "$dir/df3.conf"
    fail '活动配置验证失败，未切换网关'
fi
printf '%s %s\n' "$config" "$image" > "$dir/active.next"
mv -f "$dir/active.next" "$dir/active"
rollback() {
    local rc=$?
    trap - EXIT INT TERM HUP
    echo '切换失败，正在恢复原网关。若恢复中断，保留记录并执行 disable。' >&2
    restore
    exit "$rc"
}
trap rollback EXIT
trap 'exit 130' INT TERM HUP
recreate shared
verify_lab
lab exec -T gateway grep -Fxq '    include /etc/nginx/df3.conf;' /tmp/nginx.conf
# DF3 可以尚未启动。这个地址由 Nginx 直接响应，不依赖计分服务。
probe 21425 /health 404
trap - EXIT INT TERM HUP
echo 'Lab 原入口已复核，21425 已就绪。请启动 DF3 后执行 status。'
