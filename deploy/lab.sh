#!/bin/sh
# 單一部署入口：只呼叫 Docker，不安裝套件、不改主機 Python／systemd。
set -eu
PROJECT_ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
LAB_HTTP_MODE=false
if [ "${1:-}" = http ]; then
    # 顯式選擇官網及管理 HTTP 入口；不把測試模式寫進正式 .env。
    LAB_HTTP_MODE=true
    shift
fi

check_context() {
    # 所有映像共用根目錄白名單；缺少時停止，避免把機密或初始化內容送入builder。
    if [ ! -r "$PROJECT_ROOT/.dockerignore" ] || [ ! -s "$PROJECT_ROOT/.dockerignore" ]; then
        echo '根目錄 .dockerignore 缺失、空白或不可讀；請同步完整專案建置設定。' >&2
        return 1
    fi
}

check_web() {
    # 共用gateway建置前檢查頁面與設定；只讀檔案狀態，不讀初始化資料。
    check_context
    for web_file in deploy/Dockerfile.gateway public_frontend/deliverables/logo/casino-symbol.svg deploy/nginx.conf.template deploy/acme-stream.conf deploy/https-redirect.conf deploy/gateway-entrypoint.sh \
        admin_frontend/admin/index.html admin_frontend/admin/app.js admin_frontend/admin/style.css \
        public_frontend/dist/lab.html public_frontend/dist/lab.js public_frontend/dist/api.js \
        public_frontend/dist/lab.css public_frontend/dist/gold.css \
        personal_frontend/dist/index.html personal_frontend/dist/styles.css \
        personal_frontend/dist/robots.txt personal_frontend/dist/sitemap.xml \
        personal_frontend/dist/assets/kanye-ye-wang.jpg personal_frontend/dist/assets/fonts/fonts.css \
        personal_frontend/dist/assets/fonts/bitter-latin.woff2 personal_frontend/dist/assets/fonts/bitter-latin-ext.woff2 \
        personal_frontend/dist/assets/fonts/montserrat-latin.woff2 personal_frontend/dist/assets/fonts/montserrat-latin-ext.woff2 \
        personal_frontend/dist/assets/fonts/Bitter-OFL.txt personal_frontend/dist/assets/fonts/Montserrat-OFL.txt; do
        if [ -L "$PROJECT_ROOT/$web_file" ] || [ ! -f "$PROJECT_ROOT/$web_file" ] || [ ! -r "$PROJECT_ROOT/$web_file" ] || [ ! -s "$PROJECT_ROOT/$web_file" ]; then
            echo "入口建置檔案缺失、空白或不可讀：$web_file" >&2
            echo '请同步官网、个人站、管理页和网关配置，确认文件为可读的普通文件。详见 docs/OPERATIONS.md。' >&2
            return 1
        fi
    done
}

check_build() {
    # 未指定服務代表建置全部；只建後端時不要求官網檔案存在。
    check_context
    web_build=false
    named_service=false
    for build_arg in "$@"; do
        case "$build_arg" in
            gateway) web_build=true; named_service=true ;;
            public-api|admin-api|tools) named_service=true ;;
        esac
    done
    if [ "$web_build" = true ] || [ "$named_service" = false ]; then
        check_web
    fi
}

compose() {
    # 固定已使用的專案名稱／volume；不讀取.env，避免舊Host或端口繼續影響部署。
    LAB_DATA_VOLUME=lab-backend_lab_data
    LAB_IMAGE_TAG=demo
    # 權限不足或壞連結時須停止，否則可能誤掛回初始卷。
    if [ -d "$PROJECT_ROOT/secrets" ] && [ ! -x "$PROJECT_ROOT/secrets" ]; then
        echo '無法核對資料卷設定，請用部署管理帳戶執行' >&2
        return 1
    fi
    if [ -L "$PROJECT_ROOT/secrets/active-volume" ]; then
        echo '資料卷指標必須是普通檔案' >&2
        return 1
    fi
    if [ -e "$PROJECT_ROOT/secrets/active-volume" ]; then
        [ -f "$PROJECT_ROOT/secrets/active-volume" ] || return 1
        LAB_DATA_VOLUME=$(cat "$PROJECT_ROOT/secrets/active-volume")
        # 单个私有指针同时选择程序版本和数据卷，兼容过去仅写卷名的格式。
        case "$LAB_DATA_VOLUME" in
            *@sqlite10|*@sqlite11)
                LAB_IMAGE_TAG=${LAB_DATA_VOLUME##*@}
                LAB_DATA_VOLUME=${LAB_DATA_VOLUME%@*}
                ;;
        esac
        case "$LAB_DATA_VOLUME" in
            *[!a-z0-9_-]*|'') echo '資料卷名稱無效' >&2; return 1 ;;
            lab-restore-?*|lab-backend_lab_data) ;;
            *) echo '無法辨識恢復卷名稱' >&2; return 1 ;;
        esac
        set -- -f "$PROJECT_ROOT/deploy/compose.recovery.yml" "$@"
    fi
    if [ "$LAB_IMAGE_TAG" = sqlite10 ]; then
        case " $* " in *' build '*|*' --build '*) echo '请保留回退映像，禁止覆盖 sqlite10' >&2; return 1;; esac
    fi
    export LAB_DATA_VOLUME LAB_IMAGE_TAG
    if [ "$LAB_HTTP_MODE" = true ]; then
        set -- -f "$PROJECT_ROOT/deploy/compose.http.yml" "$@"
    fi
    docker compose --project-name lab-backend --env-file /dev/null -f "$PROJECT_ROOT/deploy/compose.yml" "$@"
}

case "${1:-help}" in
    check-web)
        check_web
        echo '官網建置檔案完整；未呼叫 Docker。'
        ;;
    build)
        check_build "$@"
        compose "$@"
        ;;
    init)
        # init 拒絕非空 volume；失敗即停止，不自動清空資料或更改既有帳戶。
        compose run --rm --no-deps tools python -m lab_backend.cli init
        compose run --rm --no-deps tools python -m lab_backend.cli create-admin
        ;;
    cli)
        shift
        compose run --rm --no-deps tools python -m lab_backend.cli "$@"
        ;;
    seed)
        shift
        # 只在明確執行時掛來源唯讀，不把 data/assets 加入任何映像或常駐服務。
        compose run --rm --no-deps \
            --volume "$PROJECT_ROOT/public_frontend/dist:/seed:ro" \
            tools python scripts/prepare_initial_data.py \
            --source /seed --output /data/private/initial "$@"
        ;;
    snapshot)
        shift
        # 備份掛載以腳本所在的專案為準，cron 的工作目錄不影響輸出位置。
        versions="$PROJECT_ROOT/versions"
        if [ -L "$versions" ]; then
            echo '專案 versions 須為實體目錄' >&2; exit 1
        fi
        mount="$versions:/versions"
        if [ "${1:-}" = --preview-prune ]; then
            # 預覽只讀既有版本，不建立目錄或改權限。
            [ -d "$versions" ] || exit 1
            mount="$mount:ro"
        elif [ "$(id -u)" = 0 ]; then
            install -d -o 10001 -g 10001 -m 0700 -- "$versions"
        elif [ ! -d "$versions" ]; then
            echo '請先以 root 執行 lab-backup run 建立專案 versions 目錄' >&2; exit 1
        fi
        compose run --rm --no-deps -T \
            --volume "$mount" \
            tools python scripts/maintenance.py snapshot /versions "$@" </dev/null
        ;;
    maintenance)
        shift
        compose run --rm --no-deps tools python scripts/maintenance.py "$@"
        ;;
    watch)
        # 可選監測容器；不掛 Docker socket，也不需要主機排程。
        compose --profile maintenance up -d --no-deps tools
        ;;
    admin-info)
        # 僅列實際映射、監聽與登入模式，不列整份環境或帳戶資料。
        compose ps gateway admin-api
        compose exec -T gateway sh -c '
            printf "gateway_http_test=%s\n" "$LAB_HTTP_TEST"
            cat /tmp/admin-transport.conf
        '
        compose exec -T admin-api python -c 'from lab_backend.config import Config; c = Config.load(); print("api_http_test=" + str(c.http_test)); print("origin_scheme=" + ("https" if c.secure_cookie else "http")); print("session_cookie=" + c.session_cookie)'
        ;;
    help)
        echo '用法：sh deploy/lab.sh build --pull | init | up -d | ps | logs'
        echo 'HTTP 測試：sh deploy/lab.sh http <命令>；官網預設80，管理預設27181，詳見 docs/OPERATIONS.md。'
        echo '管理入口核對：admin-info（只列執行中的端口、模式與Cookie名稱；不需要.env）'
        echo '建置前檢查：check-web（只檢查官網程式檔案，不呼叫 Docker）'
        echo '首次內容：seed（預覽）| seed --apply（建立 CSV 與檔案 bundle）'
        echo '線上備份：snapshot；維護：cli <命令> | maintenance <命令> | watch'
        echo '其餘參數原樣交給 docker compose；停止容器用 down，勿用 down -v 刪資料。'
        ;;
    *) compose "$@" ;;
esac
