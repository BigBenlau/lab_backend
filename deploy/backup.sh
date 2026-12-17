#!/bin/sh
# 主機只負責排程、私密檔及 volume。所有資料處理仍在非 root 容器內完成。
set -eu
umask 077
[ "$(id -u)" = 0 ] || { echo '請用 root 執行' >&2; exit 1; }
if [ "${1:-}" = run ] || [ "${1:-}" = scheduled ]; then
    # 即使缺專案路徑或另一項操作佔鎖，cron 也能留下失敗紀錄。
    trap 'rc=$?; if [ "$rc" = 0 ]; then logger -t lab-backup OK; else logger -p daemon.err -t lab-backup FAILED; fi' EXIT
fi
# 只使用專案內安裝的副本。cron 的工作目錄和舊 project 檔都不能改變資料來源。
[ ! -L "$0" ] || exit 1
bin=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
case "$bin" in */secrets/bin) cd -P -- "${bin%/secrets/bin}" ;; *) echo '請先執行 bash deploy/host.sh install' >&2; exit 1 ;; esac
state="$PWD/secrets/host"
[ -f deploy/lab.sh ] && [ ! -L secrets ] && [ ! -L secrets/bin ] && [ -d "$state" ] && [ ! -L "$state" ] || exit 1
# 不讓另一次 cron 或切換動作同時處理資料卷。
[ ! -L "$state/backup.lock" ] && [ ! -L "$state/lock" ] || exit 1
exec 9>"$state/backup.lock"
flock -w 60 9
pointer=secrets/active-volume
previous=lab-backend_lab_data
valid_volume() {
    case "$1" in *[!a-z0-9_-]*|'') return 1;; lab-restore-?*|lab-backend_lab_data) ;; *) return 1;; esac
}
[ ! -L "$pointer" ] || exit 1
if [ -e "$pointer" ]; then previous=$(cat "$pointer"); fi
source_volume=${previous%@*}
tag=demo
case "$previous" in
    *@sqlite10|*@sqlite11) tag=${previous##*@} ;;
    *@*) exit 2 ;;
esac
valid_volume "$source_volume" || exit 2
# 旧卷只读，执行环境独立于两套常驻服务。升级期间不调用 init。
upgrade_tool() {
    docker volume inspect "$source_volume" >/dev/null
    docker run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
        --user 10001:10001 --mount "type=volume,src=$source_volume,dst=/source,readonly,volume-nocopy" "$@"
}
case "${1:-}" in
    run|scheduled|preview-prune)
        [ "$#" = 1 ] || exit 2
        # 手動備份只新增版本。回退到 SQLite10 時沿用舊映像的備份命令，不清理任何版本。
        case "$1" in
            preview-prune)
                [ "$tag" != sqlite10 ] || exit 2
                sh deploy/lab.sh snapshot --preview-prune ;;
            scheduled)
                if [ "$tag" = sqlite10 ]; then
                    sh deploy/lab.sh snapshot
                else
                    sh deploy/lab.sh snapshot --scheduled
                fi ;;
            run) sh deploy/lab.sh snapshot ;;
        esac
        ;;
    preview11|upgrade11)
        [ "$#" = 2 ] && [ "$tag" != sqlite11 ] || exit 2
        case "$2" in ''|*[!a-zA-Z0-9_-]*) exit 2;; esac
        [ -d versions ] && [ ! -L versions ] || exit 1
        review="/versions/upgrade-$2.json"
        if [ "$1" = preview11 ]; then
            upgrade_tool --mount "type=bind,src=$PWD/versions,dst=/versions" lab-api:sqlite11 \
                python scripts/upgrade_sqlite.py /source --review "$review"
        else
            target=lab-restore-$(cat /proc/sys/kernel/random/uuid)
            docker volume create --driver local "$target" >/dev/null
            echo "volume=$target"
            upgrade_tool --mount "type=bind,src=$PWD/versions,dst=/versions" \
                --mount "type=volume,src=$target,dst=/data" lab-api:sqlite11 \
                python scripts/upgrade_sqlite.py /source --review "$review" --target /data --versions /versions --apply
        fi
        ;;
    verify|rebuild|verify10|rebuild10)
        [ "$#" = 2 ] || { echo '請指定一個備份版本' >&2; exit 2; }
        case "$2" in ''|.*|*[!a-zA-Z0-9_-]*) echo '版本名稱無效' >&2; exit 2;; esac
        # 腳本已切換至專案根目錄，Docker 的 bind mount 需要絕對路徑。
        [ ! -L versions ] || { echo '專案 versions 須為實體目錄' >&2; exit 1; }
        bundle="$PWD/versions/$2"
        [ -d "$bundle" ] && [ ! -L "$bundle" ] || exit 1
        database=database.zip
        input=/dev/null
        # 只有舊版三件組需要原密碼；不猜測同目錄內兩份資料庫的優先順序。
        if [ -e "$bundle/database.enc" ] || [ -L "$bundle/database.enc" ]; then
            if [ -e "$bundle/database.zip" ] || [ -L "$bundle/database.zip" ]; then
                echo '同一版本有兩份資料庫備份，請核對來源' >&2; exit 1
            fi
            database=database.enc
            input=$state/backup-password
            [ -s "$input" ] && [ ! -L "$input" ] || { echo '舊加密版本需要原備份密碼檔' >&2; exit 1; }
        fi
        for file in site.json "$database" public.zip; do
            [ -f "$bundle/$file" ] && [ ! -L "$bundle/$file" ] || { echo '版本檔案不齊' >&2; exit 1; }
        done
        # 使用全新的本機卷演練。只清理本次建立的暫存卷，永遠不碰線上卷。
        target=lab-restore-$(cat /proc/sys/kernel/random/uuid)
        docker volume create --driver local "$target" >/dev/null
        keep=false
        trap 'if [ "$keep" = false ]; then docker volume rm "$target" >/dev/null; fi' EXIT
        mode=${1%10}
        if [ "$mode" != "$1" ]; then tag=sqlite10; fi
        set -- python scripts/maintenance.py rebuild /input/public.zip "/input/$database" --site /input/site.json --expected-version "$2"
        if [ "$mode" = rebuild ]; then set -- "$@" --apply; fi
        docker run --rm -i --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
            --user 10001:10001 --env LAB_STORAGE=/data --mount "type=volume,src=$target,dst=/data" \
            --mount "type=bind,src=$bundle,dst=/input,readonly" "lab-api:$tag" "$@" < "$input"
        if [ "$mode" = rebuild ]; then
            keep=true
            echo "volume=$target"
        fi
        ;;
    activate|activate11|rollback10)
        [ "$#" = 2 ] && valid_volume "$2" || exit 2
        lab() { sh deploy/lab.sh "$@"; }
        # 與自動續期互斥；備份和切卷亦不能交錯。
        exec 8>"$state/lock"
        flock -w 360 8
        [ "$source_volume" != "$2" ] || { echo '已選用此資料卷'; exit 0; }
        docker volume inspect "$2" >/dev/null
        case "$1" in
            activate11)
                [ "$tag" != sqlite11 ] || exit 2
                docker image inspect lab-api:sqlite10 lab-gateway:sqlite10 lab-api:sqlite11 lab-gateway:sqlite11 >/dev/null
                [ -d versions ] && [ ! -L versions ] || exit 1
                upgrade_tool --mount "type=volume,src=$2,dst=/data,readonly,volume-nocopy" \
                    --mount "type=bind,src=$PWD/versions,dst=/versions,readonly" lab-api:sqlite11 \
                    python scripts/upgrade_sqlite.py /source --target /data --versions /versions --verify
                previous="$source_volume@sqlite10"
                printf '%s\n' "$source_volume" > secrets/sqlite10-volume
                tag=sqlite11
                ;;
            rollback10)
                [ "$tag" = sqlite11 ] && [ "$2" = "$(cat secrets/sqlite10-volume)" ] || exit 2
                tag=sqlite10
                ;;
        esac
        next="$2"
        if [ "$tag" != demo ]; then next="$2@$tag"; fi
        docker run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
            --user 10001:10001 --env LAB_STORAGE=/data --mount "type=volume,src=$2,dst=/data,readonly,volume-nocopy" \
            "lab-api:$tag" python scripts/maintenance.py check-files /data/public
        select_volume() {
            printf '%s\n' "$1" > "$pointer.next" && mv -f -- "$pointer.next" "$pointer"
        }
        start_site() {
            lab up -d --no-build --wait --wait-timeout 100 --force-recreate public-api admin-api gateway &&
            lab exec -T gateway nginx -t -c /tmp/nginx.conf &&
            lab exec -T public-api python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/readyz', timeout=5)" &&
            lab exec -T admin-api python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/readyz', timeout=5)"
        }
        watch=$(lab ps --status running -q tools)
        printf '%s\n' "$previous" > secrets/previous-volume
        if lab stop tools gateway admin-api public-api && select_volume "$next" && start_site; then
            if [ -n "$watch" ]; then lab watch; fi
            echo "已啟用 $2；原資料卷 $previous 已保留"
        else
            echo '新卷啟動失敗，正在切回先前資料卷' >&2
            lab stop tools gateway admin-api public-api || true
            select_volume "$previous"
            start_site
            if [ -n "$watch" ]; then lab watch; fi
            exit 1
        fi
        ;;
    *) echo '用法：lab-backup run | scheduled | preview-prune | verify[10] 版本 | rebuild[10] 版本 | activate 卷名 | preview11 编号 | upgrade11 编号 | activate11 新卷 | rollback10 原卷' >&2; exit 2;;
esac
