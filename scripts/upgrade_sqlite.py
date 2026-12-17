"""SQLite10 → 11 专用离线工具。源卷只读，预览只在卷外生成私有核对文件。"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
from contextlib import ExitStack, contextmanager
from datetime import datetime
from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lab_backend.auth import audit
from lab_backend.cli import atomic_json, file_hash, write_database_backup, read_backup
from lab_backend.models import (ALL_MODELS, MEMBER_ROLES, MODELS, asset_name,
                                empty_state, is_image, person_name, validate_state, lab_month, FUTURE_MONTH, blank_content_field)
from lab_backend.store import (APP_ID, DB_VERSION, MAX_FILE, PendingMedia, Store, StoreError, columns, exclusive_lock,
                               json_loads, json_size, read_file, sync_dir, table_schema, validate_capacity, write_new)
from scripts.maintenance import (MANAGED_PATH, MEDIA_TYPES, PortraitFile, Site, check_content_media, check_files,
                                 check_local_media, check_media, check_site, checked_file, empty_target, local_asset,
                                 portrait_owner, rebuild, snapshot)

OLD = 10

# 固定旧格式，不能从新模型反推已经删除或拆分的字段。
OLD_SCHEMA = {
    'assets': (
        '"created" TEXT NOT NULL, "updated" TEXT NOT NULL, "id" TEXT NOT NULL PRIMARY KEY, "url" TEXT NOT NULL, '
        '"metadata" TEXT NOT NULL, "_version" INTEGER NOT NULL'),
    'people': (
        '"created" TEXT NOT NULL, "updated" TEXT NOT NULL, "id" TEXT NOT NULL PRIMARY KEY, "familyName" TEXT NOT NULL, '
        '"givenName" TEXT NOT NULL, "englishName" TEXT, "title" TEXT NOT NULL, "portrait" TEXT, '
        '"bioMarkdown" TEXT NOT NULL, "interests" TEXT NOT NULL, "memberships" TEXT NOT NULL, '
        '"alumniSince" TEXT, "publicEmail" TEXT, "links" TEXT NOT NULL, "_version" INTEGER NOT NULL'),
    'publications': (
        '"created" TEXT NOT NULL, "updated" TEXT NOT NULL, "id" TEXT NOT NULL PRIMARY KEY, "sourceUrl" TEXT NOT NULL, '
        '"title" TEXT NOT NULL, "authors" TEXT NOT NULL, "year" INTEGER NOT NULL, "type" TEXT NOT NULL, '
        '"venue" TEXT NOT NULL, "pdfPath" TEXT, "_version" INTEGER NOT NULL'),
    'users': (
        '"id" TEXT NOT NULL PRIMARY KEY, "displayName" TEXT NOT NULL, "login" TEXT NOT NULL UNIQUE, '
        '"role" TEXT NOT NULL CHECK ("role" = \'admin\'), "active" INTEGER NOT NULL CHECK ("active" IN (0, 1)), '
        '"passwordHash" TEXT NOT NULL, "authVersion" INTEGER NOT NULL, "version" INTEGER NOT NULL, '
        '"createdAt" TEXT NOT NULL'),
    'audit': (
        '"id" TEXT NOT NULL PRIMARY KEY, "at" TEXT NOT NULL, "actor" TEXT NOT NULL, "action" TEXT NOT NULL, '
        '"target" TEXT NOT NULL, "result" TEXT NOT NULL'),
}
OLD_JSON = {'created','updated','metadata','portrait','links','interests','memberships','authors','venue'}
RECEIPT = 'private/upgrade-11.json'


def require(ok, reason):
    """命令行只报告固定错误原因，绝不打印姓名、数据库行、凭据或用户输入。"""
    if not ok:
        raise UpgradeError(reason)


class UpgradeError(ValueError):
    """可安全显示的升级错误。"""


def inventory(root):
    """只复制普通文件和目录，检查内容指纹。卷内硬链接在新卷中重新建立。"""
    require(root.is_dir() and not root.is_symlink(), '卷目录无效')
    files = {}

    def walk(folder):
        for path in sorted(folder.iterdir()):
            mode = path.lstat().st_mode
            if stat.S_ISDIR(mode):
                walk(path)
            else:
                require(stat.S_ISREG(mode), '拒绝符号链接或特殊文件')
                name = path.relative_to(root).as_posix()
                files[name] = (path.stat().st_size, file_hash(path))
    walk(root)
    return files


def digest(files):
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


@contextmanager
def offline(source):
    """保留任何未恢复日志。源卷的锁仅以只读方式打开，不能代替停止写入服务。"""
    require(not source.root.is_symlink(), '源卷不能是符号链接')
    private = source.admin_path.parent
    with ExitStack() as locks:
        locks.enter_context(exclusive_lock(checked_file(source.root, 'private/admin.lock')))
        if os.path.lexists(private / 'backup.lock'):
            locks.enter_context(exclusive_lock(checked_file(source.root, 'private/backup.lock')))
        source.require_media_settled()
        for db in (source.content_path, source.admin_path):
            checked_file(source.root, db.relative_to(source.root).as_posix())
            require(not any(db.parent.glob(db.name + '-*')), '数据库仍有日志，请在旧环境恢复')
        require(not os.path.lexists(source.root / '.init-pending'), '初始化未完成')
        yield


def verify_schema(conn, version):
    """逐库核对格式、表、约束及完整性。迁移只接受约定的旧结构，不运行来源自带的触发器。"""
    for schema in ('main', 'content'):
        require(conn.execute(f'PRAGMA {schema}.user_version').fetchone()[0] == version
                and conn.execute(f'PRAGMA {schema}.application_id').fetchone()[0] == APP_ID, '数据库版本或应用标记不符')
        require([r[0] for r in conn.execute(f'PRAGMA {schema}.integrity_check')] == ['ok'], '数据库完整性检查失败')
        tables = {key for key in ALL_MODELS if (key in MODELS) == (schema == 'content')}
        objects = conn.execute(f"SELECT type,name,sql FROM {schema}.sqlite_schema WHERE sql IS NOT NULL").fetchall()
        require({(r['type'], r['name']) for r in objects} == {('table', k) for k in tables}, '数据库对象不符合五表结构')
        for row in objects:
            key = row['name']
            definition = OLD_SCHEMA[key] if version == OLD else table_schema(key)
            sql = row['sql'].replace('"', '')
            expected = f'CREATE TABLE {key} ({definition}) STRICT'.replace('"', '')
            require(''.join(sql.split()) == ''.join(expected.split()), '数据表列或约束不符合预期')


def convert_history(data):
    """先验证旧类型记录，历史记录只保留标识、时间和后缀，图片本身另验文件头。"""
    meta = data.pop('metadata')
    info = PortraitFile.model_validate(data)
    require(MEDIA_TYPES[info.suffix] == meta['mimeType'], '历史照片类型不匹配')
    return info


def resolve_person(row, key, review, decisions):
    """原身份、状态和年月有矛盾时交给维护者。旧校友缺失日期必须补齐。"""
    title = row.pop('title')
    roles = row.pop('memberships')
    require(isinstance(roles, list), '旧身份字段损坏')
    if row['portrait'] is not None:
        row['portrait'] = row['portrait']['url']
    member = roles[0] if len(roles) == 1 and isinstance(roles[0], dict) else {}
    role, current, month = member.get('role'), member.get('isCurrent'), row['alumniSince']
    past = bool(roles) and all(isinstance(m, dict) and m.get('isCurrent') is False for m in roles)
    valid_month = isinstance(month, str) and re.fullmatch(r'(?!0000)[0-9]{4}-(?:0[1-9]|1[0-2])', month)
    reasons = []
    if len(roles) != 1:
        reasons.append('多重身份' if roles else '缺少身份')
    elif role not in (*MEMBER_ROLES, 'faculty'):
        reasons.append('未知身份')
    if valid_month and month > lab_month():
        reasons.append(FUTURE_MONTH)
    if past and not valid_month:
        reasons.append('校友须补齐有效年月')
    elif type(current) is not bool or (current and month is not None) or (month is not None and not valid_month):
        reasons.append('核对状态和年月')
    if reasons:
        review.append({'key': key, 'id': row['id'], 'name': person_name(row), 'title': title, 'reasons': reasons,
                       'memberships': roles, 'alumniSince': month, 'selection': None})
        if key not in decisions:
            return False
        choice = decisions.pop(key)
        require(isinstance(choice, dict) and set(choice) == {'role', 'alumniSince'}
                and choice['role'] in MEMBER_ROLES, '请确认身份和毕业或离组年月')
        month, role = choice['alumniSince'], choice['role']
        require(month is None or isinstance(month, str) and month.strip(), '在组成员请明确填写 null')
        require(not past or month is not None, '旧校友必须补填毕业或离组年月')
    row.update(role=role, alumniSince=month)
    return True


def convert_row(resource, row, key, review, decisions):
    """只更改确认过的旧字段。创建标记、署名及文件归属均不重新生成。"""
    if resource == 'users':
        require(row.pop('role') == 'admin', '旧账号权限异常，拒绝提升权限')
        old = row.pop('authVersion')
        require(min(old, row['version']) >= 1, '旧账号版本无效')
        row['version'] = max(old, row['version'])
    else:
        row['version'] = row.pop('_version')
    if resource == 'people':
        if not resolve_person(row, key, review, decisions):
            return False
    elif resource == 'publications':
        venue = row.pop('venue')
        require(set(venue) == {'name','shortName'}, '旧会议或期刊字段损坏')
        row.update(venueName=venue['name'], venueShortName=venue['shortName'], tags=[])
    elif resource == 'assets':
        meta = row['metadata']
        label = meta.pop('alt', None)
        if is_image(row):
            meta.pop('credit', None)
        else:
            meta['displayName'] = label
    require(set(row) == set(columns(resource)), '旧记录字段不完整')
    model = ALL_MODELS[resource]
    row.update(model.model_validate({k: row[k] for k in model.model_fields}).model_dump())
    if resource in MODELS:
        require(not blank_content_field(resource, row), '旧记录必填内容为空白')
    return True


def read_old(source, review, decisions):
    """旧表只在此处按原列解码。按 rowid 验证顺序，不调用当前版的常规读取入口。"""
    state, ids = empty_state(), {}
    with source.connection(initializing=True) as conn:
        verify_schema(conn, OLD)
        for key in state:
            ids[key] = []
            size = 0
            for raw in conn.execute(f'SELECT rowid,* FROM {source.table(key)} ORDER BY rowid'):
                row = dict(raw)
                ids[key].append(row.pop('rowid'))
                for field, value in row.items():
                    if value is not None and field in OLD_JSON:
                        row[field] = json_loads(value)
                    elif field == 'active':
                        require(value in (0, 1), '布尔字段损坏')
                        row[field] = bool(value)
                size += json_size(row)
                require(size <= MAX_FILE, '旧表解码容量超限')
                if key != 'audit':
                    convert_row(key, row, key + '/' + row['id'], review, decisions)
                state[key].append(row)
    return state, ids


def old_site(path):
    """只移除品牌图的旧属性，继续使用固定设置白名单。"""
    site = json_loads(read_file(path))
    for brand in site.get('assets', []):
        brand.pop('alt', None)
    Site.model_validate(site)
    return site


def check_trash_record(path, item, record):
    """核对回收附件、业务数据及有效期。身份待选时仅预览，套用时还会完整验证。"""
    kind, row = item['kind'], record['row']
    require(kind in MODELS and item['id'] == path.parent.name and datetime.fromisoformat(item['expiresAt']).tzinfo,
            '回收站摘要不匹配')
    check_media(None, kind, row)
    size = 0
    for index, relative in enumerate(record['files']):
        require(MANAGED_PATH.fullmatch(relative), '回收附件路径不符合登记规则')
        source = checked_file(path.parent, str(index))
        check_local_media(path.parent, relative, source=source)
        size += source.stat().st_size
    require(item['size'] == size, '回收附件大小不匹配')
    require(set(row) == set(columns(kind)) and type(row['version']) is int and row['version'] > 0,
            '回收记录缺少业务字段或版本')
    validate_capacity({kind: [row]})
    require(json_size(record) <= MAX_FILE, '回收记录超出可恢复容量')


def convert_files(root, files, review, decisions, state, *, write=False):
    """只改已知的 JSON 文件。保留物理照片、回收 ID、到期时间和原成员的创建标记。"""
    changed = set()
    owners = {portrait_owner(row) for row in state['people']}
    history = set()
    pairs = set()

    def save(path, data):
        changed.add(path.relative_to(root).as_posix())
        if write:
            atomic_json(path, data)

    for name in files:
        path = root / name
        if name == 'public/site.json':
            site = old_site(path)
            for brand in site.get('assets', []):
                if relative := local_asset(brand['url']):
                    check_local_media(root / 'public', relative, pdf=False)
            save(path, site)
        elif re.fullmatch(r'private/trash/records/[0-9a-f]{32}/record\.json', name):
            record = json_loads(read_file(path))
            summary = path.with_name('summary.json')
            item = json_loads(read_file(checked_file(path.parent, summary.name)))
            kind, row = item['kind'], record['row']
            require(kind in MODELS, '未知回收记录类型')
            if not convert_row(kind, row, 'trash/' + item['id'], review, decisions):
                continue
            if kind == 'people':
                require(portrait_owner(row) not in owners, '回收成员和现有成员的创建标记冲突')
            check_trash_record(path, item, record)
            save(path, record)
            if kind in ('people', 'assets'):
                item['name'] = person_name(row) if kind == 'people' else asset_name(row)
                save(summary, item)
            if kind != 'people':
                require(not (path.parent / 'portraits').exists(), '非成员记录不可带历史照片')
        elif re.fullmatch(r'private/trash/records/[0-9a-f]{32}/.+', name) and '/portraits/' not in name:
            checked_file(path.parent, 'record.json')
        elif re.fullmatch(r'private/(portraits/[0-9a-f]{64}|trash/records/[0-9a-f]{32}/portraits)/[0-9a-f]{32}\.json', name):
            data = json_loads(read_file(path))
            info = convert_history(data)
            require(path.stem == info.id, '历史照片说明不匹配')
            if path.parent.name == 'portraits':
                checked_file(path.parent.parent, 'record.json')
            else:
                require(path.parent.name in owners, '历史照片缺少原成员')
            picture = str(Path(name).with_suffix(info.suffix))
            check_local_media(root, picture, pdf=False)
            pairs.add(picture)
            save(path, data)
        elif re.fullmatch(r'private/(portraits/[0-9a-f]{64}|trash/records/[0-9a-f]{32}/portraits)/[0-9a-f]{32}\..+', name):
            history.add(name)
        elif re.fullmatch(r'private/trash/[0-9a-f]{32}\.json', name):
            data = json_loads(read_file(path))
            source = checked_file(path.parent, path.stem)
            require(data['id'] == path.stem and data['size'] == source.stat().st_size
                    and datetime.fromisoformat(data['expiresAt']).tzinfo, '回收文件摘要不匹配')
            check_local_media(root, data['name'], source=source)
            if data.get('photo'):
                info = convert_history(data['photo'])
                require(data['kind'] == 'portraits' and re.fullmatch('[0-9a-f]{64}', data['owner']), '回收照片归属不匹配')
                require(Path(data['name']).suffix == info.suffix, '回收照片后缀不一致')
                save(path, data)
        elif re.fullmatch(r'private/trash/[0-9a-f]{32}', name):
            checked_file(path.parent, path.name + '.json')
    require(history == pairs, '历史照片缺少配对说明')
    return changed


def clone(source, target, files):
    """先完整复制再升级。不能从旧卷硬链接，避免改写或回收新卷文件影响原卷。"""
    linked = {}
    for name in files:
        src, dst = source / name, target / name
        dst.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        st = src.stat()
        inode = (st.st_dev, st.st_ino)
        if inode in linked:
            os.link(linked[inode], dst)
        else:
            with src.open('rb') as before, dst.open('xb') as after:
                shutil.copyfileobj(before, after, 1024 * 1024)
                after.flush()
                os.fsync(after.fileno())
            linked[inode] = dst
    # 空目录也属于旧卷，例如尚未上传过图片的 assets。
    for folder, _, _ in os.walk(source):
        (target / Path(folder).relative_to(source)).mkdir(mode=0o700, parents=True, exist_ok=True)
    require(inventory(target) == files, '复制后的文件校验失败')


def upgrade_copy(store, state, ids):
    """只操作新卷的副本。在同一个跨库交易内修改两库版本并写入审计。"""
    with store.connection(write=True, initializing=True) as conn:
        verify_schema(conn, OLD)
        # 可空约束及列型发生变化，仅在完整副本内重建四张业务和账号表，逐行指定原 rowid。
        for key in (*MODELS, 'users'):
            table = store.table(key)
            conn.execute(f'DROP TABLE {table}')
            conn.execute(f'CREATE TABLE {table} ({table_schema(key)}) STRICT')
            store.insert_rows(conn, key, state[key], rowids=ids[key])
        events = {'audit': []}
        if any(state.values()):
            audit(events, 'cli:upgrade', 'storage.upgraded', 'SQLite10→11')
            store.insert_rows(conn, 'audit', events['audit'])
        for schema in ('content', 'main'):
            conn.execute(f'PRAGMA {schema}.user_version={DB_VERSION}')
        verify_schema(conn, DB_VERSION)
        for key, rows in state.items():
            actual = store.read_rows(conn, key, suffix='ORDER BY rowid')
            order = [r[0] for r in conn.execute(f'SELECT rowid FROM {store.table(key)} ORDER BY rowid')]
            expected = rows + events['audit'] if key == 'audit' else rows
            require(actual == expected and order[:len(rows)] == ids[key], '升级后行顺序或内容不一致')
        validate_capacity({**state, 'audit': state['audit'] + events['audit']})


def verify_backup(store, versions, has_site):
    """备份包含完整五表和静态清单。纯空库尚未安装站点，只演练数据库恢复。"""
    if not has_site:
        with tempfile.TemporaryDirectory(dir=versions) as tmp:
            db = Path(tmp) / 'database.zip'
            state = store.read(include_audit=True)
            write_database_backup(state, db)
            require(read_backup(db) == state, '空库备份验证失败')
        return None
    require(check_files(store, store.root / 'public', verify_types=True)['ok'], '静态文件或历史照片验证失败')
    # 只有还原验证通过的版本才出现在正式备份目录。
    with tempfile.TemporaryDirectory(dir=versions, prefix='.upgrade-') as temp:
        version = snapshot(store, Path(temp))['version']
        bundle = Path(temp) / version
        with tempfile.TemporaryDirectory(dir=store.root.parent) as test:
            rebuild(Store(Path(test)), bundle / 'public.zip', bundle / 'database.zip',
                    document=bundle / 'site.json', expected_version=version)
        bundle.rename(versions / version)
        sync_dir(versions)
    return version


def separate(path, other):
    """不能把预览、备份或暂存文件写进源卷。路径使用实际目录比较，防止别名重叠。"""
    left, right = path.resolve(), other.resolve()
    require(not left.is_relative_to(right) and not right.is_relative_to(left), '源卷、新卷及工作目录必须独立')


def upgrade(source, review_path, target=None, versions=None, *, apply=False):
    """核对文件以整卷 SHA256 绑定原始数据。只有 selection 允许人工修改。"""
    old = Store(source)
    separate(old.root, review_path)
    require(not review_path.is_symlink() and review_path.parent.is_dir(), '请指定卷外的私有核对文件')
    if apply:
        require(target and versions and target.is_dir() and versions.is_dir()
                and not target.is_symlink() and not versions.is_symlink(), '请指定独立新卷及备份目录')
        separate(old.root, target)
        separate(old.root, versions)
        separate(target, versions)
        separate(target, review_path)
    with offline(old):
        files = inventory(old.root)
        require(RECEIPT not in files, '不能重复升级')
        fingerprint = digest(files)
        decisions, review = {}, []
        if apply:
            checked_file(review_path.parent, review_path.name)
            require(not (review_path.stat().st_mode & 0o077), '核对文件权限须为 0600')
            report = json_loads(read_file(review_path))
            require(report['source'] == fingerprint, '源卷已变动，请重新预览')
            for item in report['items']:
                choice = item['selection']
                require(choice and item['key'] not in decisions, '尚有未确认或重复的身份')
                decisions[item['key']] = choice
                item['selection'] = None
        choices = decisions.copy()
        state, ids = read_old(old, review, choices)
        changed = convert_files(old.root, files, review, choices, state)
        expected = {'format': 'SQLite10-11', 'source': fingerprint, 'items': review}
        if apply:
            require(report == expected and not choices, '核对清单不完整或内容已改变')
        site = 'public/site.json' in files
        require(site or not any(state.values()), '缺少固定网站设置')
        if apply or not review:
            validate_state(state)
            validate_capacity(state)
            if site:
                check_site(old.root / 'public', old_site(old.root / 'public/site.json'), state)
                check_content_media(old.root / 'public', state)
        result = {'applied': apply, 'reviewCount': len(review), 'rows': {k: len(v) for k, v in state.items()}}
        require(inventory(old.root) == files, '读取期间源卷发生变化')
        if not apply:
            data = json.dumps(expected, ensure_ascii=False, indent=2).encode()
            require(len(data) <= MAX_FILE, '核对清单过大')
            write_new(review_path, data)
            sync_dir(review_path.parent)
            return result

        total = sum(size for size, _ in files.values())
        require(shutil.disk_usage(target).free >= total * 2 and shutil.disk_usage(versions).free >= total,
                '磁盘空间不足，无法复制及演练恢复')
        with empty_target(Store(target)) as stage:
            clone(old.root, stage, files)
            new = Store(stage)
            require(convert_files(stage, files, [], decisions, state, write=True) == changed, '副本核对文件不一致')
            upgrade_copy(new, state, ids)
            modified = changed | {'content/content.db', 'private/admin.db'}
            copied = inventory(stage)
            require(files.keys() == copied.keys() and all(files[n] == copied[n] for n in files.keys() - modified),
                    '未转换文件的 SHA256 不一致')
            version = verify_backup(new, versions, site)
            require(inventory(old.root) == files, '升级期间源卷发生变化')
            receipt = {'source': fingerprint, 'target': digest(inventory(stage)), 'version': version,
                       'backup': digest(inventory(versions / version)) if version else None}
            for folder, _, _ in os.walk(stage, topdown=False):
                sync_dir(Path(folder))
            # 先在已验证的副本内同步凭据。最后一次 rename 才让 content.db 可见，
            # 即使在任意两个目录的移动之间中断，也不会出现有完整双库却缺少凭据的目标。
            write_new(stage / RECEIPT, json.dumps(receipt).encode())
            sync_dir(stage / 'private')
            for path in sorted(stage.iterdir(), key=lambda path: path.name == 'content'):
                path.rename(target / path.name)
                sync_dir(target)
            return {**result, 'version': version}


def verify_ready(source, target, versions):
    """仅供首次切换前使用。启动后审计与用户编辑会正常改变新卷指纹。"""
    separate(source, target)
    old, new = Store(source), Store(target)
    with offline(old), offline(new):
        receipt = json_loads(read_file(checked_file(target, RECEIPT)))
        require(receipt['version'] and receipt['source'] == digest(inventory(source)), '原卷已变动或缺少完整演练')
        require(re.fullmatch(r'[0-9]{8}T[0-9]{6}Z-[a-f0-9]{12}', receipt['version'])
                and receipt['backup'] == digest(inventory(versions / receipt['version'])), '配对备份已更改或丢失')
        files = inventory(target)
        files.pop(RECEIPT)
        require(receipt['target'] == digest(files), '新卷未完成或内容已改变')
        with old.connection(initializing=True) as conn:
            verify_schema(conn, OLD)
        with new.connection() as conn:
            verify_schema(conn, DB_VERSION)
        require(check_files(new, target / 'public', verify_types=True)['ok'], '文件验证失败')
        return {'ready': True, 'version': receipt['version']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('--review', type=Path)
    parser.add_argument('--target', type=Path)
    parser.add_argument('--versions', type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--apply', action='store_true')
    mode.add_argument('--verify', action='store_true')
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if args.verify:
            require(args.target and args.versions, '请指定待切换的新卷和备份目录')
            result = verify_ready(args.source, args.target, args.versions)
        else:
            require(args.review, '请指定私有核对文件')
            result = upgrade(args.source, args.review, args.target, args.versions, apply=args.apply)
    except UpgradeError as exc:
        sys.exit(str(exc))
    except OSError as exc:
        sys.exit('升级停止，文件、锁或磁盘错误 errno=' + str(exc.errno))
    except PendingMedia:
        sys.exit('存在待恢复文件操作，请在原卷启动旧管理程序完成恢复')
    except StoreError:
        sys.exit('数据库忙碌、损坏或日志模式不符，请核对旧卷和磁盘空间')
    except ValidationError as exc:
        if any('alumniSince' in error['loc'] for error in exc.errors(include_input=False)):
            sys.exit('成员年月和身份冲突，请核对原资料或人工选择')
        sys.exit('数据字段校验失败，请检查成员、资产和固定设置')
    except ValueError:
        sys.exit('升级停止，文件缺失、媒体类型不符、业务关联无效或容量超限')
    except Exception as exc:
        sys.exit('升级停止，请检查数据格式、年月、关联、日志和文件完整性 (' + type(exc).__name__ + ')')
    print(json.dumps(result))


if __name__ == '__main__':
    main()
