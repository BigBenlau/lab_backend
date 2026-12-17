#!/bin/bash
# Ubuntu 主機的安裝與舊檔搬移。只操作專案管理的檔案，不啟動 Docker 或更動資料卷。
set -euo pipefail
umask 077
die() { echo "$*" >&2; exit 1; }
[[ $EUID == 0 ]] || die '請以 root 執行'
unset CDPATH
cd -P -- "$(dirname -- "$0")/.."
[[ -f deploy/lab.sh && ! -L deploy && ! -L deploy/lab.sh ]] || die '專案目錄無效'
state=secrets/host
bin=secrets/bin
old_state=/var/lib/lab-tls
old_bin=/usr/local/sbin
old_home=/root

# 目錄已存在時只檢查，不跟隨連結、不遞迴改權限。部署者須信任專案及其父目錄。
private_dir() {
  [[ ! -L $1 ]] || die "拒絕符號連結 $1"
  if [[ ! -e $1 ]]; then mkdir -m 0700 -- "$1"; fi
  [[ -d $1 && -O $1 && $(stat -c %a -- "$1") == 700 ]] || die "$1 須由 root 擁有，權限 0700"
}
new_folder() {
  private_dir maintenance
  private_dir "maintenance/$1"
  mktemp -d "$PWD/maintenance/$1/$(date -u +%Y%m%dT%H%M%SZ).XXXXXXXX"
}
save_cron() {
  local dir
  dir=$(new_folder cron)
  crontab -l > "$dir/before" || die '無法備份現有 root 排程'
  echo "$dir"
}

# 排程執行 root 私有副本。更新前留存改動的舊腳本，同版重裝不堆積副本。
install_tools() {
  local name target source saved='' tmp
  [[ ! -L secrets ]] || die 'secrets 不可為符號連結'
  if [[ ! -e secrets ]]; then mkdir -m 0700 secrets; fi
  # 搬移時必須讓原設定目錄整體就位，不能先建立同名空目錄。
  if [[ $1 == install ]]; then private_dir "$state"; fi
  private_dir "$bin"
  for name in backup tls; do
    [[ -f deploy/$name.sh && ! -L deploy/$name.sh && ! -L $bin/lab-$name ]] || die "腳本路徑無效 $name"
  done
  sh -n deploy/backup.sh
  bash -n deploy/tls.sh
  for name in backup tls; do
    source=deploy/$name.sh
    target=$bin/lab-$name
    if [[ -e $target ]]; then
      [[ -f $target && -O $target ]] || die "請核對 $target"
      if cmp -s "$source" "$target" && [[ $(stat -c %a -- "$target") == 700 ]]; then continue; fi
      if [[ ! $saved ]]; then saved=$(new_folder scripts); fi
      cp -p -- "$target" "$saved/"
    fi
    tmp=$(mktemp "$bin/.install.XXXXXXXX")
    cat "$source" > "$tmp"
    chmod 0700 "$tmp"
    mv -fT -- "$tmp" "$target"
  done
  if [[ $saved ]]; then echo "舊腳本保存在 $saved"; fi
}

# 只接受本機同檔案系統的普通檔案與實體目錄。rename 保持鎖、屬主和檔案內容。
check_move() {
  local unexpected parent
  [[ -O $1 && ! -L $1 && ! -e $2 && ! -L $2 ]] || die "來源不安全或目的地已存在 $2"
  parent=$(dirname -- "$2")
  while [[ ! -d $parent ]]; do parent=$(dirname -- "$parent"); done
  [[ $(stat -c %d -- "$1") == "$(stat -c %d -- "$parent")" ]] || die '跨檔案系統搬移須另行核對'
  unexpected=$(find "$1" ! -type f ! -type d -print -quit)
  [[ ! $unexpected ]] || die "來源含連結或特殊檔案 $1"
}
move_once() {
  mv -nT -- "$1" "$2"
  [[ ! -e $1 && -e $2 ]] || die "未能搬移 $1"
}

# 保留原時間、參數、註釋及其他排程。重複、混用新舊路徑或自訂命令一律先停下。
rewrite_cron() {
  awk -v old="$old_bin/" -v dest="$PWD/$bin/" '
    /^[[:space:]]*#/ { print; next }
    index($0, dest "lab-tls") || index($0, dest "lab-backup") { exit 1 }
    index($0, old "lab-tls") || index($0, old "lab-backup") {
      if ($6 == old "lab-tls" && $7 == "renew" && NF == 9 && $8 == ">/dev/null" && $9 == "2>&1") tls++
      else if ($6 == old "lab-backup" && ($7 == "scheduled" || $7 == "run") && NF == 8 && $8 == ">/dev/null") backup++
      else exit 1
      sub(old "lab-", dest "lab-")
    }
    { print }
    END { if (tls != 1 || backup != 1) exit 1 }
  '
}

# 兩個系統操作不能一起提交。若寫入失敗或期間收到中止訊號，以實際排程判斷是否退回。
switch_cron() (
  # 子函式也可能中止程序，先固定副本路徑，避免 EXIT 誤用子函式的參數。
  local before="$1/before"
  trap 'if [[ -d $state && ! -e $old_state ]] && crontab -l | cmp -s - "$before"; then
          move_once "$state" "$old_state"
          echo "排程未切換，已還原舊設定" >&2
        fi' EXIT
  trap 'exit 1' HUP INT TERM
  move_once "$old_state" "$state"
  crontab "$1/after"
  crontab -l | cmp -s - "$1/after" || die '排程讀回不符，請保留兩套工具並核對'
  trap - EXIT
)

migrate() {
  local name cron archive
  [[ $PWD =~ ^/[a-zA-Z0-9_./-]+$ ]] || die '自動改寫 cron 需要無空格和特殊字元的專案路徑'
  [[ ! -L secrets && ! -L $bin && -d $old_state && ! -L $old_state ]] || die '請核對原主機設定及專案路徑'
  for name in project ip email lock backup.lock; do
    [[ -f $old_state/$name && ! -L $old_state/$name ]] || die "缺少原設定或鎖 $name"
  done
  [[ $(stat -c %a -- "$old_state") == 700 && $(cat "$old_state/project") == "$PWD" ]] ||
    die '原主機登記的專案或權限不符'
  # 與切卷相同的取鎖順序。只讀開啟原鎖，預覽不在舊目錄建立任何檔案。
  exec 8<"$old_state/backup.lock" 9<"$old_state/lock"
  flock -n 8 && flock -n 9 || die '備份、切卷或續期仍在執行'
  [[ ! -e $old_state/pending ]] || die '請先用原 TLS 工具恢復未完成的換證'
  check_move "$old_state" "$state"
  for name in lab-backup lab-tls; do
    [[ -f $old_bin/$name && ! -L $old_bin/$name && -O $old_bin/$name ]] || die "缺少原工具 $name"
  done
  crontab -l | rewrite_cron >/dev/null || die '請核對 root 的兩條原排程'
  echo "主機設定 $old_state → $PWD/$state"
  echo "兩條 root 排程 $old_bin → $PWD/${bin}，原工具和排程保存在 maintenance/"
  if [[ $mode != --apply ]]; then return; fi

  install_tools migrate
  archive=$(new_folder scripts)
  for name in lab-backup lab-tls; do check_move "$old_bin/$name" "$archive/$name"; done
  cron=$(save_cron)
  rewrite_cron < "$cron/before" > "$cron/after"
  echo "原排程 $cron/before，原腳本 $archive"
  crontab -l | cmp -s - "$cron/before" || die '排程已變更，請重新預覽'
  switch_cron "$cron"
  for name in lab-backup lab-tls; do move_once "$old_bin/$name" "$archive/$name"; done
}

# 只整理舊手冊已知的三種臨時備份，保留原名。一般 /root 檔案不在範圍內。
collect() {
  local src name kind dest
  local -a files=() targets=()
  [[ ! -L maintenance && ! -L $old_home ]] || die '拒絕符號連結'
  shopt -s nullglob
  for src in "$old_home"/lab-{upgrade11,backup,cron}.*; do
    name=${src##*/}
    [[ $name =~ ^lab-(upgrade11|backup|cron)\.[a-zA-Z0-9]{8}(\.new)?$ ]] || continue
    [[ ! -L $src ]] || die "拒絕符號連結 $name"
    case "$name" in
      lab-upgrade11.????????) kind=upgrades; [[ -f $src/old-volume && -f $src/images-sqlite10.tar ]] || continue ;;
      lab-backup.????????) kind=scripts; [[ -f $src/lab-backup ]] || continue ;;
      lab-cron.*) kind=cron; [[ -f $src ]] && grep -Fq "$old_bin/lab-backup " "$src" || continue ;;
      *) continue ;;
    esac
    dest=maintenance/$kind/$name
    [[ ! -L maintenance/$kind ]] || die '拒絕備份目錄連結'
    check_move "$src" "$dest"
    echo "$src → $dest"
    files+=("$src")
    targets+=("$dest")
  done
  if [[ $mode == --apply && ${#files[@]} -gt 0 ]]; then
    private_dir maintenance
    for kind in upgrades scripts cron; do private_dir "maintenance/$kind"; done
    for i in "${!files[@]}"; do move_once "${files[i]}" "${targets[i]}"; done
  fi
}

# 在專案目錄本身取鎖，避免兩次安裝同時搬動同一批檔案。
exec 7<.
flock -n 7 || die '另一個主機維護程序正在執行'
mode=${2:-}
case "$*" in
  install)
    [[ ! -e $old_state && ! -L $old_state ]] || die '偵測到舊主機設定，請先預覽 migrate'
    install_tools install ;;
  save-cron) save_cron ;;
  upgrade-dir) new_folder upgrades ;;
  migrate|'migrate --apply') migrate ;;
  collect|'collect --apply') collect ;;
  *) die '用法：bash deploy/host.sh install | save-cron | upgrade-dir | migrate [--apply] | collect [--apply]' ;;
esac
