"""離線維運指令。沒有預設密碼；不啟動容器或 HTTP 服務。"""
import argparse
import base64
import getpass
import hashlib
import json
import uuid
from contextlib import ExitStack, contextmanager
import io
import os
from pathlib import Path
import sys
import zipfile
from datetime import datetime, timedelta, timezone

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from .config import Config
from .models import FILES, MODELS, blank_content_field, new_metadata, normalize_stored_photo, now, validate_state
from .auth import NewLocalUser, audit, build_user, strong_password
from .store import (DB_VERSION, PendingMedia, Store, decode_csv, encode_csv, exclusive_lock, json_loads,
                    read_file, write_new, validate_capacity, sync_dir)

BACKUP_MAGIC = f'LABSQL{DB_VERSION}\0'.encode()
SNAPSHOT_LOCK_SECONDS = 10


class ImportRowError(ValueError):
    """仅向操作者显示固定表名、数据序号和受控原因，不回显单元格、路径或个人资料。"""


def operator():
    """以 OS 操作者名稱標記離線維運，與網站帳戶 ID 區分。"""
    return 'cli:' + getpass.getuser()


def password_prompt(label='新密碼'):
    """隱藏輸入並重複確認密碼，不提供預設值。"""
    password = strong_password(getpass.getpass(f'{label}（8–128 位，大小写字母、数字、符号至少三类）: '))
    if password != getpass.getpass('再次輸入: '):
        raise ValueError('兩次輸入不同')
    return password


def init(store):
    """只建立空資料庫；實際內容由管理表單或離線CSV匯入。"""
    store.initialize()
    print('已建立空SQLite五張表。下一步執行create-admin及import-csv。')


def local_admin(store, recover=False):
    """停服鎖下建立/恢復具名本地管理員，共用網頁的帳戶型別與密碼組裝。"""
    with store.maintenance():
        login = input('具名管理員登入名稱（小寫）: ').strip()
        name = input('顯示名稱: ').strip()
        user = build_user(NewLocalUser(displayName=name, login=login, password=password_prompt()))
        def operation(state):
            """建立唯一登入身份，或更新既有憑證並提升授權版本。"""
            existing = next((u for u in state['users'] if u['login'] == login), None)
            if recover:
                if not existing:
                    raise ValueError('找不到本地帳戶；建立請用 create-admin')
                existing.update(displayName=name, passwordHash=user['passwordHash'],
                                active=True, version=existing['version'] + 1)
                target = existing['id']
            else:
                if existing:
                    raise ValueError('登入名稱已存在')
                state['users'].append(user)
                target = user['id']
            audit(state, operator(), 'user.recovered' if recover else 'user.created', target)
        store.change(operation, resources=('users',))
    print('管理員已保存，可使用帳號密碼登入。')


def import_csv(store, directory: Path, apply=False):
    """離線整批新增內容；預設只預覽，套用時重新驗證。"""
    from scripts.maintenance import MediaTypeError, check_media
    with store.maintenance():
        # 首次初始化先导 CSV、后安装静态文件。安装时会对完整目录再次核对文件头。
        web = store.root / 'public'
        try:
            web.lstat()
        except FileNotFoundError:
            web = None
        if not directory.is_dir() or directory.is_symlink():
            raise ValueError('請指定含內容 CSV 的普通目錄')
        allowed = {FILES[k]: k for k in MODELS}
        incoming = {}
        for path in sorted(directory.iterdir()):
            if path.name not in allowed or path.is_symlink() or not path.is_file():
                raise ValueError('目錄只能含 3 類內容 CSV，不接受帳戶、審計或其他檔案')
            incoming[allowed[path.name]] = decode_csv(allowed[path.name], read_file(path), private=False)
        if not incoming:
            raise ValueError('沒有可匯入 CSV')
        counts = {'added': 0, 'skipped': 0}
        def operation(state):
            """略過既有 ID、拒絕同批重複 ID，新增內容儲存後立即可公開讀取。"""
            counts.update(added=0, skipped=0)
            for resource, rows in incoming.items():
                ids = {r['id'] for r in state[resource]}
                batch_ids = set()
                # 介绍等字段可能跨多行，按 CSV 数据记录计数，表头不计入序号。
                for position, raw in enumerate(rows, 1):
                    location = f'{FILES[resource]} 第 {position} 条数据'
                    try:
                        data = MODELS[resource].model_validate(raw).model_dump()
                    except ValueError:
                        raise ImportRowError(f'{location}未通过字段校验') from None
                    if data['id'] in batch_ids:
                        raise ImportRowError(f'{location}与本批较早的记录 ID 重复')
                    batch_ids.add(data['id'])
                    if data['id'] in ids:
                        counts['skipped'] += 1
                        continue
                    if field := blank_content_field(resource, data):
                        raise ImportRowError(f'{location}的 {field} 不能只有空白')
                    try:
                        check_media(web, resource, data)
                    except MediaTypeError:
                        raise ImportRowError(f'{location}的文件类型、后缀或用途不匹配') from None
                    except (ValueError, OSError):
                        raise ImportRowError(f'{location}的本地文件引用无效、缺失或不可读') from None
                    state[resource].append({**data, **new_metadata(operator())})
                    counts['added'] += 1
            audit(state, operator(), 'content.import', f"added={counts['added']};skipped={counts['skipped']}")
        if apply:
            # change會在寫交易內驗證；預覽才需在此驗證，避免套用時重複掃描。
            store.change(operation)
        else:
            state = store.read()
            operation(state)
            validate_state(state)
            validate_capacity(state)
        print(('已套用' if apply else '僅預覽，未寫入'), counts)
        if not apply:
            print('新增內容套用後立即可公開讀取；確認後加 --apply，套用時重新驗證。')


def backup_key(password: str, salt: bytes):
    """從獨立備份密碼與隨機 salt 衍生金鑰，不重用登入密碼雜湊。"""
    derived = Scrypt(salt=salt, length=32, n=2**17, r=8, p=1).derive(password.encode())
    return Fernet(base64.urlsafe_b64encode(derived))


def file_hash(path):
    """串流計算檔案指紋；版本清單只記指紋，不記密碼或私有檔案內容。"""
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, 'rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def content_hash(state):
    """保存內容庫的對應版本；保持入庫順序，靜態備份據此核對資料快照。"""
    data = {key: state[key] for key in MODELS}
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def atomic_json(path, data):
    """私有監測狀態以新檔＋原子替換寫入，避免斷途中留下半份JSON。"""
    pending = path.with_name('.' + path.name + '.' + uuid.uuid4().hex)
    try:
        write_new(pending, json.dumps(data, ensure_ascii=False).encode())
        os.replace(pending, path)
        sync_dir(path.parent)
    finally:
        pending.unlink(missing_ok=True)


def backup_state(store):
    """不存在表示尚未備份；損壞狀態明確報錯，監測不得把它視為成功。"""
    path = store.admin_path.parent / 'backup-status.json'
    data = json_loads(read_file(path)) if path.exists() else {}
    if not isinstance(data, dict):
        raise ValueError('備份狀態無效')
    return data


def record_backup(store, kind, entry):
    """未能取得文件锁也要报告。独立的短锁保护状态读改写，不覆盖其他任务的新结果。"""
    private = store.admin_path.parent
    with exclusive_lock(private / 'backup-status.lock', create=True, timeout=2):
        state = backup_state(store)
        entry['finishedAt'] = now()
        entry['lastSuccessAt'] = entry['finishedAt'] if entry['ok'] else state.get(kind, {}).get('lastSuccessAt')
        if kind == 'snapshot' and entry['ok']:
            # 完整版本交付后，才原子更新数据库和静态文件的配对状态。
            for part in ('database', 'static'):
                state[part] = {**entry.pop(part), 'version': entry['version'], 'at': entry['at'],
                               'ok': True, 'lastSuccessAt': entry['lastSuccessAt']}
        state[kind] = entry
        atomic_json(private / 'backup-status.json', state)


@contextmanager
def backup_job(store, kind, version):
    """只重试月快照取得锁的步骤。开始生成版本后绝不重放写入。"""
    if not version or len(version) > 100 or not version.isascii() or not all(c.isalnum() or c in '._-' for c in version):
        raise ValueError('備份版本須為1–100字元的英數字、點、底線或連字號')
    entry = {'version': version, 'at': now()}
    with ExitStack() as locks:
        try:
            timeout = SNAPSHOT_LOCK_SECONDS if kind == 'snapshot' else 0
            locks.enter_context(exclusive_lock(store.admin_path.parent / 'backup.lock', create=True, timeout=timeout))
            backup_state(store)  # 状态损坏时不得继续发布新版本。
            store.require_media_settled()
            yield entry
        except Exception as exc:
            print('ALERT backup_failed kind=' + kind, file=sys.stderr)
            record_backup(store, kind, {'version': version, 'at': entry['at'], 'ok': False,
                                        'errorType': type(exc).__name__})
            raise
        else:
            record_backup(store, kind, {**entry, 'ok': True})


def backup(store, output: Path, version=None):
    """ZIP 為免密碼格式。舊指令使用其他檔名時仍依原約定加密。"""
    with backup_job(store, 'database', version or uuid.uuid4().hex) as record:
        password = None if output.suffix == '.zip' else password_prompt('備份加密密碼')
        record.update(write_database_backup(store.read(include_audit=True), output, password))
    print('已產生資料庫備份，請存於私人異地位置。')


def write_database_backup(state, output, password=None):
    """兩種封裝共用五表格式。免密碼 ZIP 以註解標記 SQLite 備份版本。"""
    validate_state(state)
    validate_capacity(state)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        if password is None:
            archive.comment = BACKUP_MAGIC
        for resource, name in FILES.items():
            archive.writestr(name, encode_csv(resource, state[resource]))
        if any(info.file_size > 32 * 1024 * 1024 for info in archive.infolist()) or sum(info.file_size for info in archive.infolist()) > 256 * 1024 * 1024:
            raise ValueError('備份明文超限，請先封存歷史審計')
    payload = buffer.getvalue()
    if password is not None:
        salt = os.urandom(16)
        payload = BACKUP_MAGIC + salt + backup_key(password, salt).encrypt(payload)
    if len(payload) > 256 * 1024 * 1024:
        raise ValueError('備份超限')
    write_new(output, payload)
    sync_dir(output.parent)
    return {'sha256': file_hash(output), 'contentHash': content_hash(state)}


def read_backup(path: Path, password: str | None = None):
    """单独恢复数据库时，只返回符合当前模型的记录。"""
    state, _ = read_backup_pair(path, password)
    return state


def read_backup_pair(path: Path, password: str | None = None):
    """只有舊加密封裝才讀取密碼；兩種格式都先驗版本、大小、五張表及關聯。"""
    if path.is_symlink() or path.stat().st_size > 256 * 1024 * 1024:
        raise ValueError('備份檔案不合法/過大')
    raw = path.read_bytes()
    encrypted = raw.startswith(BACKUP_MAGIC)
    if encrypted:
        if password is None:
            password = (getpass.getpass('舊備份密碼: ') if sys.stdin.isatty()
                        else sys.stdin.readline(512).rstrip('\r\n'))
        offset = len(BACKUP_MAGIC)
        raw = backup_key(password, raw[offset:offset + 16]).decrypt(raw[offset + 16:])
    elif path.suffix != '.zip' or not raw.startswith(b'PK\x03\x04'):
        raise ValueError('備份格式不符')
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        if not encrypted and archive.comment != BACKUP_MAGIC:
            raise ValueError('資料庫備份版本不符')
        infos = archive.infolist()
        expected = set(FILES.values())
        if len(infos) != len(expected) or set(archive.namelist()) != expected:
            raise ValueError('備份內容不完整/重複/多餘檔案')
        if any(i.file_size > 32 * 1024 * 1024 for i in infos) or sum(i.file_size for i in infos) > 256 * 1024 * 1024:
            raise ValueError('備份內容超限')
        original = {key: decode_csv(key, archive.read(name).decode('utf-8')) for key, name in FILES.items()}
    # 配对校验需要原始内容，不能把缺少日期、空值或同月不同日视为相同。
    # 只复制需要更新的业务行，嵌套字段整体替换，不改原始快照。
    validate_capacity(original)
    state = {key: [row.copy() for row in rows] if key in MODELS else rows for key, rows in original.items()}
    for row in state['assets']:
        normalize_stored_photo(row)
    validate_state(state)
    for key, model in MODELS.items():
        for row in state[key]:
            data = model.model_validate({field:row[field] for field in model.model_fields}).model_dump()
            if blank_content_field(key, data):
                raise ValueError('备份中有空白必填内容')
            row.update(data)
    validate_capacity(state)
    return state, original


def restore(store, path: Path, apply=False):
    """先預覽驗證，明確套用才替換資料並撤銷舊登入版本。"""
    state = read_backup(path)
    for user in state['users']:
        user['version'] += 1
    audit(state, operator(), 'storage.restored')
    with store.maintenance():
        if apply:
            # 內容、帳戶與審計在同一交易替換，不接受舊版備份。
            store.replace(state)
        else:
            validate_state(state)
            validate_capacity(state)
        print('已恢復' if apply else '備份可解析且結構驗證完成；未恢復，確認後加 --apply')


def prune_audit(store, output: Path, keep_days=90):
    """先完整匯出，再移除超過保留天數的線上審計。"""
    if keep_days < 0:
        raise ValueError('keep-days 不可為負數')
    cutoff = datetime.now(timezone.utc) - timedelta(days=keep_days)
    with store.maintenance():
        store.export_audit(output, cutoff=cutoff)
    print('已先完整匯出再封存線上審計；請將匯出檔移至受控異機儲存。')


def main():
    """解析离线子命令。仅展示已脱敏的维护提示，其余错误只显示类型。"""
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('init')
    for name in ('create-admin', 'recover-admin'):
        sub.add_parser(name)
    template = sub.add_parser('csv-templates')
    template.add_argument('directory', type=Path)
    imp = sub.add_parser('import-csv')
    imp.add_argument('directory', type=Path)
    imp.add_argument('--apply', action='store_true')
    bak = sub.add_parser('backup')
    bak.add_argument('file', type=Path, help='免密碼備份請使用 .zip；.enc 沿用加密模式')
    bak.add_argument('--version', help='本次資料庫與靜態檔共用的備份版本')
    res = sub.add_parser('restore')
    res.add_argument('file', type=Path)
    res.add_argument('--apply', action='store_true')
    exp = sub.add_parser('export-audit')
    exp.add_argument('file', type=Path)
    prune = sub.add_parser('prune-audit')
    prune.add_argument('export_file', type=Path)
    prune.add_argument('--keep-days', type=int, default=90)
    args = parser.parse_args()
    store = Store(Config.load().storage)
    try:
        match args.command:
            case 'init': init(store)
            case 'create-admin': local_admin(store)
            case 'recover-admin': local_admin(store, recover=True)
            case 'import-csv': import_csv(store, args.directory, args.apply)
            case 'backup': backup(store, args.file, args.version)
            case 'restore': restore(store, args.file, args.apply)
            case 'prune-audit': prune_audit(store, args.export_file, args.keep_days)
            case 'export-audit':
                store.export_audit(args.file)
                print('已匯出審計，請存於受控異機位置；CSV 不可信文字勿以試算表執行公式。')
            case 'csv-templates':
                args.directory.mkdir(parents=True, exist_ok=True)
                for resource in MODELS:
                    write_new(args.directory / FILES[resource], encode_csv(resource, [], private=False).encode('utf-8'))
                print('已產生空標頭模板，未匯入內容。')
    except (PendingMedia, ImportRowError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception as exc:
        # 不列出 traceback/原始驗證輸入，以免 CLI 將 passwordHash 或密鑰寫到日誌。
        print(f'操作失敗（{type(exc).__name__}）。檢查輸入、格式、權限、密碼及服務是否已停止。', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
