#!/bin/bash
# SQLite11 同卷程序发布。默认只读预览，不拉取代码、不改数据卷、不碰旧版 sqlite10 标签。
set -euo pipefail
umask 077
cd -P -- "$(dirname -- "$0")/.."
fail() { printf '停止更新，%s\n' "$*" >&2; exit 1; }
lab() { sh deploy/lab.sh "$@"; }
repo() { git -c safe.directory="$PWD" "$@"; }
image() { docker image inspect --format '{{.Id}}' "$1"; }
valid_image() { [[ $1 =~ ^sha256:[a-f0-9]{64}$ ]]; }
mode=${1:-preview}
if (( $# )); then shift; fi
from=
case "$mode" in
    preview|apply)
        if [[ $# == 2 && $1 == --from ]]; then
            [[ $2 =~ ^[a-f0-9]{7,40}$ ]] || fail '请使用已部署的 Git 提交 ID'
            from=$(repo rev-parse --verify "$2^{commit}")
        elif (( $# )); then fail '首次请指定 --from 已部署提交'; fi ;;
    status|rollback) [[ $# == 0 ]] || fail '不接受附加参数' ;;
    *) fail '用法 bash deploy/update.sh [preview|apply|status|rollback] [--from 已部署提交]' ;;
esac
dir=maintenance/releases
host=secrets/host
for path in secrets secrets/active-volume "$host" "$host/backup.lock" "$host/lock" maintenance "$dir" "$dir/state" "$dir/pending"; do
    [[ ! -L $path ]] || fail "路径不能是符号链接 $path"
done
[[ -d $host ]] || fail '请先核对主机维护目录'
if [[ $mode == apply || $mode == rollback ]]; then
    [[ $EUID == 0 ]] || fail '切换请使用 root'
    # 与备份、切卷、证书续期使用相同锁顺序。
    exec 9>>"$host/backup.lock"; flock -w 60 9
    exec 8>>"$host/lock"; flock -w 360 8
    mkdir -p "$dir"
fi
# 活动网关复用当前映像和发布基线。常规重建会撤销临时端口，先显式恢复。
if [[ -e maintenance/df3/active && $mode != status ]]; then
    fail 'DF3 入口启用或切换未完成，请先按活动手册执行 gateway.sh disable'
fi
pointer() {
    if [[ -e secrets/active-volume ]]; then
        [[ -f secrets/active-volume ]] || fail '卷指针无效'
        cat secrets/active-volume
    else printf '%s' lab-backend_lab_data; fi
}
volume_info=$(pointer)
tag=demo
if [[ $volume_info == *@sqlite11 ]]; then tag=sqlite11; fi
volume=${volume_info%@sqlite11}
[[ $volume =~ ^(lab-backend_lab_data|lab-restore-[a-z0-9_-]+)$ ]] || fail '非 SQLite11，须另走离线升级或恢复'
# 設定只记录摘要，原文可按提交取回。常规发布不变更 Compose 拓扑、卷指针或主机脚本。
config_hash() { lab config | sha256sum | cut -d' ' -f1; }
config=$(config_hash)
[[ $config =~ ^[a-f0-9]{64}$ ]] || fail 'Compose 设置无效'
guard() {
    [[ $(pointer) == "$volume_info" && $(config_hash) == "$config" ]] || fail '卷或部署设置已变更'
    docker volume inspect "$volume" >/dev/null
}
guard

# 运行中的映像 ID 才代表当前程序。维护工具使用的标签可能已被重新构建，单独保存。
live() {
    local service=$1 mount=$2 id details digest name status
    id=$(lab --profile maintenance ps --status running -q "$service") || return 1
    if [[ -z $id && $service == tools ]]; then echo off; return; fi
    [[ $id =~ ^[a-f0-9]{12,64}$ ]] || fail "无法定位 $service"
    details=$(docker inspect --format "{{.Image}} {{range .Mounts}}{{if eq .Destination \"$mount\"}}{{.Name}}{{end}}{{end}} {{.State.Status}}" "$id") || return 1
    read -r digest name status <<<"$details"
    valid_image "$digest" && [[ $name == "$volume" && $status == running ]] || fail "$service 的映像、卷或状态不符"
    echo "$digest"
}
snapshot() {
    local api web watch tools
    api=$(live admin-api /data) || return 1
    [[ $(live public-api /data/content) == "$api" ]] || fail '两个 API 的映像不一致'
    web=$(live gateway /srv/public) || return 1
    watch=$(live tools /data) || return 1
    tools=$(image "lab-api:$tag") || return 1
    valid_image "$tools" || fail '备份工具映像无效'
    printf '%s %s %s %s %s %s\n' "$api" "$web" "$tools" "$watch" "$volume_info" "$config"
}
# 首行是当前版本，次行是上一次已验证版本。不执行记录文件内的任何 shell 代码。
read_release() {
    read -r rev api web tools watch saved_volume saved_config extra <<<"$1"
    [[ $rev =~ ^[a-f0-9]{40}$ && -z $extra && $saved_volume == "$volume_info" && $saved_config == "$config" ]] || fail '版本记录、卷或设置不匹配'
    valid_image "$api" && valid_image "$web" && valid_image "$tools" || fail '版本记录缺少映像'
    [[ $watch == off ]] || valid_image "$watch" || fail '监测映像无效'
}
atomic() {
    local tmp
    tmp=$(mktemp "$dir/record.XXXXXXXX")
    printf '%s\n' "${@:2}" >"$tmp"
    mv -f -- "$tmp" "$dir/$1"
}
# 保留旧映像引用，即使生产标签已改指，回退仍使用清单中的完整 ID。
pin() {
    local item repo_name digest
    read_release "$1"
    for item in "api $api" "gateway $web" "api $tools" "api $watch"; do
        read -r repo_name digest <<<"$item"
        if [[ $digest != off ]]; then
            docker image tag "$digest" "lab-$repo_name:keep-${digest#sha256:}"
        fi
    done
}
check_format() {
    # 候选和维护工具不挂卷，仅检查程序常量，不初始化数据库。
    docker run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
      --user 10001:10001 "$1" python -c 'from lab_backend.cli import DB_VERSION,BACKUP_MAGIC; import sys; sys.exit(0 if DB_VERSION==11 and BACKUP_MAGIC==b"LABSQL11\0" else 1)'
}
check_http() {
    local actual
    actual=$(curl --noproxy '*' -sS --connect-timeout 4 --max-time 12 --retry 3 --retry-delay 2 \
      --resolve "casino.ye.wang:$1:127.0.0.1" -o /dev/null -w '%{http_code}' "https://casino.ye.wang:$1$2")
    [[ $actual == "$3" ]] || fail "$1 $2 HTTP $actual"
}
verify() {
    local target=$1 service
    read_release "$target"
    guard
    [[ "$rev $(snapshot)" == "$target" && $(image "lab-gateway:$tag") == "$web" ]] || fail '实际运行版本或维护工具不符'
    lab exec -T gateway nginx -t -c /tmp/nginx.conf
    for service in public-api admin-api; do
        lab exec -T "$service" python -c 'from lab_backend.store import DB_VERSION; import urllib.request,sys; sys.exit(0 if DB_VERSION==11 and urllib.request.urlopen("http://127.0.0.1:8000/readyz",timeout=5).status==200 else 1)'
    done
    check_http 443 / 200
    check_http 443 /api/home 200
    check_http 27182 / 200
    check_http 27182 /api/v1/auth/session 401
    # 核对镜像内所有管理页及官网代码，兼容首次纳管时尚未生成指纹的旧网关。
    local file expected actual template
    for file in app.js style.css index.html lab.js api.js lab.css gold.css; do
        case $file in
            app.js|style.css|index.html) src=admin_frontend/admin; dest=/srv/admin ;;
            *) src=public_frontend/dist; dest=/srv/code ;;
        esac
        expected=$(repo show "$rev:$src/$file" | sha256sum | cut -d' ' -f1)
        actual=$(lab exec -T gateway sha256sum "$dest/$file" | cut -d' ' -f1)
        [[ $actual == "$expected" ]] || fail "$file 与提交不符"
    done
    expected=$(repo show "$rev:public_frontend/dist/lab.html" | sha256sum | cut -d' ' -f1)
    actual=$(lab exec -T gateway cat /srv/code/index.html | sed -E 's#\./release/[0-9a-f]{64}/#./#g' | sha256sum | cut -d' ' -f1)
    [[ $actual == "$expected" ]] || fail '官网 HTML 与提交不符'
    # 按目标提交核对预览模板。旧网关直接复用 index.html，回退时无需新文件。
    template=$(repo show "$rev:deploy/nginx.conf.template")
    if [[ $template == *'alias /srv/code/preview.html;'* ]]; then
        actual=$(lab exec -T gateway sha256sum /srv/code/preview.html | cut -d' ' -f1)
        [[ $actual == "$expected" ]] || fail '后台预览 HTML 与提交不符'
    fi
    echo "验证通过 $rev  卷 $volume"
}
recreate() { lab --profile maintenance up -d --no-deps --no-build --pull never --wait --wait-timeout 100 --force-recreate "$@"; }
switch_to() {
    local target=$1 services=$2
    read_release "$target"
    guard
    for id in "$api" "$web" "$tools" "$watch"; do
        if [[ $id != off ]]; then [[ $(image "$id") == "$id" ]] || fail '缺少目标映像'; fi
    done
    # 先让新管理页面接受两种工作台响应，再更新 API。切换前应保存并关闭旧管理页。
    if [[ $services != api ]]; then
        docker image tag "$web" "lab-gateway:$tag"
        lab run --rm --no-deps -T gateway check-config
        recreate gateway
    fi
    if [[ $services != web ]]; then
        docker image tag "$api" "lab-api:$tag"
        recreate public-api admin-api
        if [[ $watch != off ]]; then
            docker image tag "$watch" "lab-api:$tag"
            recreate tools
        fi
        docker image tag "$tools" "lab-api:$tag"
    fi
    verify "$target"
}
current= previous=
if [[ -f $dir/state ]]; then
    current=$(sed -n '1p' "$dir/state")
    previous=$(sed -n '2p' "$dir/state")
    read_release "$current"
fi
if [[ $mode == status ]]; then
    printf '当前记录 %s\n上次记录 %s\n' "$current" "$previous"
    if [[ -e $dir/pending ]]; then echo '上次切换未完成，请执行 rollback'; exit 1; fi
    actual=$(snapshot)
    echo "实际运行 $actual"
    if [[ -n $current ]]; then verify "$current"; fi
    exit
fi
if [[ -e $dir/pending ]]; then
    [[ $mode == rollback ]] || fail '上次切换未完成，请先执行 rollback'
    target=$(sed -n '1p' "$dir/pending")
    services=$(sed -n '2p' "$dir/pending")
    [[ $services =~ ^(api|web|both)$ ]] || fail '中断记录无效'
    switch_to "$target" "$services"
    # 强制中断时可能已写新清单，重新发布恢复记录。清除的只有本工具的中断标记。
    atomic state "$target" "$(sed -n '3p' "$dir/pending")"
    unlink "$dir/pending"
    exit
fi
if [[ $mode == rollback ]]; then
    [[ -n $previous ]] || fail '没有可回退的版本'
    # 已确认的回退按清单解析 ID。若容器已退出或标签被改指，重新建立完整服务。
    # 卷及 Compose 设置仍须与两份记录一致，绝不据当前标签猜测要回退的程序。
    services=both
    if actual=$(snapshot) && [[ $current == "$rev $actual" && $(image "lab-gateway:$tag") == "$web" ]]; then
        read -r _ old_api old_web old_tools old_watch _ <<<"$previous"
        if [[ $api == "$old_api" && $tools == "$old_tools" && $watch == "$old_watch" ]]; then services=web
        elif [[ $web == "$old_web" ]]; then services=api; fi
    fi
    target=$previous
    read_release "$target"
else
    actual=$(snapshot)
    if [[ -n $current ]]; then
        [[ -z $from || $from == "$rev" ]] || fail '已有记录与 --from 不符'
        from=$rev
        [[ $current == "$from $actual" ]] || fail '运行映像、工具或卷已偏离记录，请先核对'
    else
        [[ -n $from ]] || fail '首次请用 --from 指定服务器当前运行的提交'
        current="$from $actual"
        read_release "$current"
    fi
    [[ $(image "lab-gateway:$tag") == "$web" ]] || fail '网关标签与运行中的映像不符'
    next=$(repo rev-parse --verify HEAD)
    repo diff --quiet HEAD -- || fail '存在未提交的跟踪文件修改'
    repo merge-base --is-ancestor "$from" "$next" || fail '目标不是当前版本的后续提交'
    for rev_id in "$from" "$next"; do
        repo show "$rev_id:lab_backend/store.py" | grep -x 'DB_VERSION = 11' >/dev/null || fail '跨格式变更必须离线升级'
    done
    changed=$(repo diff --name-only --no-renames "$from" "$next" --)
    need_api=false; need_web=false
    while IFS= read -r file; do
        case "$file" in
            deploy/compose*.yml|deploy/lab.sh|deploy/backup.sh|deploy/host.sh|deploy/tls.sh)
                fail '部署拓扑或主机脚本已变动，请单独核对和迁移' ;;
            deploy/Dockerfile.gateway|deploy/*.conf*|deploy/gateway-entrypoint.sh|admin_frontend/*|public_frontend/dist/*|public_frontend/deliverables/*|personal_frontend/dist/*) need_web=true ;;
            lab_backend/*|scripts/maintenance.py|scripts/upgrade_sqlite.py|scripts/prepare_initial_data.py|scripts/convert_media.py|deploy/Dockerfile|requirements.lock) need_api=true ;;
            .dockerignore) need_api=true; need_web=true ;;
        esac
    done <<<"$changed"
    services=both
    if ! $need_api && ! $need_web; then echo '没有运行代码变更'; exit 0
    elif ! $need_api; then services=web
    elif ! $need_web; then services=api; fi
    echo "版本 $from → $next  变更 $services  卷 $volume  监测 $watch"
    echo "API $api  Gateway $web  备份工具 $tools"
    lab check-web
    if [[ $mode == preview ]]; then exit 0; fi
    verify "$current"
    check_format "$tools"
    if $need_web; then
        docker build -f deploy/Dockerfile.gateway --label "org.opencontainers.image.revision=$next" -t lab-gateway:candidate .
        web=$(image lab-gateway:candidate)
    fi
    if $need_api; then
        docker build -f deploy/Dockerfile --label "org.opencontainers.image.revision=$next" -t lab-api:candidate .
        api=$(image lab-api:candidate)
        check_format "$api"
        tools=$api
        if [[ $watch != off ]]; then watch=$api; fi
    fi
    target="$next $api $web $tools $watch $volume_info $config"
    [[ $(repo rev-parse HEAD) == "$next" ]] && repo diff --quiet HEAD -- || fail '建置期间代码发生变化'
    [[ "$from $(snapshot)" == "$current" ]] || fail '预检后运行版本已改变'
fi
pin "$current"
read_release "$target"
atomic pending "$current" "$services" "$previous"
# 切换后任何错误都恢复原映像，绝不切卷。强制中断则留给下一次 rollback 处理。
recover() {
    local rc=$?
    trap - EXIT INT TERM HUP
    echo '切换未完成，正在恢复上次运行版本' >&2
    switch_to "$current" "$services"
    atomic state "$current" "$previous"
    unlink "$dir/pending"
    exit "$rc"
}
trap recover EXIT
trap 'exit 130' INT TERM HUP
switch_to "$target" "$services"
atomic state "$target" "$current"
unlink "$dir/pending"
trap - EXIT INT TERM HUP
echo '程序切换完成，数据卷保持不变'
