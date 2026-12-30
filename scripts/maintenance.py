"""容器內的檔案檢查、靜態備份及監測；資料匯入統一使用lab_backend.cli。"""
from pathlib import Path, PurePosixPath
from calendar import monthrange
from datetime import datetime, timezone
from contextlib import contextmanager
import argparse
import hashlib
import io
import json
import os
import re
import shutil
import stat
import sys
import time
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lab_backend.cli import atomic_json, backup_job, backup_state, content_hash, file_hash, read_backup_pair, write_database_backup
from lab_backend.config import Config
from pydantic import Field
from lab_backend.models import (Id, Link, Model, MODELS, Short, data_only, empty_state, lab_now,
                                new_metadata, normalize_stored_photo, now, validate_state)
from lab_backend.store import Store, StoreError, exclusive_lock, json_loads, read_file, sync_dir, validate_capacity, write_new

MAX_STATIC_FILE = 256 * 1024 * 1024
MAX_STATIC_TOTAL = 10 * 1024 * 1024 * 1024
MAX_STATIC_FILES = 10000
# 只允许管理服务生成的名称进入可回收清单，旧版备份默认全部受保护。
MANAGED_PATH = re.compile(
    r'assets/(?:(?:portraits|groups|images)/[0-9a-f]{32}\.webp|'
    r'portraits/[A-Za-z0-9][A-Za-z0-9_-]{0,199}/[0-9a-f]{32}\.(?:webp|png|jpe?g|svg)|'
    r'documents/[0-9a-f]{32}\.pdf|papers/\d{4}/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,189}\.pdf)')
HISTORY_PATH = re.compile(r'portraits/[0-9a-f]{64}/[0-9a-f]{32}\.(?:webp|png|jpe?g|svg|json)')
# 每月 1、11、21 日執行。從 21 日到下月 1 日最長 11 天，另留 1 天供排程完成。
DEFAULT_MAX_BACKUP_HOURS = 12 * 24
SNAPSHOT_FILES = ('database.zip', 'site.json', 'public.zip')
SNAPSHOT_NAME = re.compile(r'[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}')
MAX_SITE_FILE = 1024 * 1024
MEDIA_TYPES = {'.pdf': 'application/pdf', '.webp': 'image/webp', '.png': 'image/png',
               '.jpeg': 'image/jpeg', '.jpg': 'image/jpeg', '.svg': 'image/svg+xml'}
STATIC_SUFFIXES = set(MEDIA_TYPES)


class PortraitFile(Model):
    """私有历史文件的说明。文件名只由随机标识和已核对的图片类型组成。"""
    id: str = Field(pattern='^[0-9a-f]{32}$')
    at: str
    suffix: str = Field(pattern=r'^\.(?:webp|png|jpe?g|svg)$')


def portrait_owner(person):
    """重建同名或同 ID 的成员也不能继承已删除记录的历史。完整备份保留创建标记。"""
    stamp = person['created']
    return hashlib.sha256(json.dumps([person['id'], stamp['at'], stamp['by']]).encode()).hexdigest()


class HomeText(Model):
    """首页和共享导航的默认文案，旧站点配置可直接读取。"""
    home: Short = 'Home'
    members: Short = 'Members'
    publications: Short = 'Publications'
    news: Short = 'News'
    menu: Short = 'Menu'
    groupLabel: Short = 'Research group'
    papersLink: Short = 'Our publications'
    membersLink: Short = 'Meet the group'
    aboutLabel: Short = 'ABOUT THE LAB'
    contact: Short = 'Contact'
    recruitment: Short = 'Are you looking for a PhD/RA position?'
    recruitmentLink: Short = 'Our latest recruitment information'
    photoLink: Short = 'View full photo'
    photoTitle: Short = 'Our group'


class PageText(Model):
    """子页面的固定文案，独立于成员、论文和相册记录。"""
    pageKicker: Short = ''
    membersTitle: Short = 'Members'
    alumniTitle: Short = 'Alumni'
    membersBack: Short = 'Members'
    memberLabel: Short = 'MEMBER'
    alumniLabel: Short = 'ALUMNI'
    interestsTitle: Short = 'Research interests'
    memberPapers: Short = 'Publications'
    papersCount: Short = 'papers'
    publicationsTitle: Short = 'Publications'
    publicationUnit: Short = 'publication'
    publicationsUnit: Short = 'publications'
    emptyPapers: Short = 'No publications listed yet.'
    archivePrefix: Short = 'Before 2023'
    archiveLink: Short = 'Earlier publication archive'
    allPapers: Short = 'All publications'
    downloadPdf: Short = 'Download PDF'
    sourceLink: Short = 'Source'
    newsTitle: Short = 'News & lab life'
    newsDescription: Short = 'Moments from the group.'
    contactTitle: Short = 'Contact'
    contactDescription: Short = 'Research enquiries, collaboration, and PhD opportunities.'
    applicationTitle: Short = 'Application information'
    materialsTitle: Short = 'Application materials'
    applyLink: Short = 'Apply'
    guidanceLink: Short = 'Original guidance'
    timelineTitle: Short = 'Timeline, program & funding'
    contactLabel: Short = 'GET IN TOUCH'
    copyEmailLabel: Short = 'Copy email'


class SiteSettings(Model):
    """固定頁面文字的白名單；不保存成員、論文及管理設定。"""
    name: Short
    fullName: Short = ''
    institution: Short = ''
    introduction: str = ''
    aboutMarkdown: str = ''
    homeText: HomeText = Field(default_factory=HomeText)
    pageText: PageText = Field(default_factory=PageText)
    recruitmentMarkdown: str = ''
    recruitmentUrl: str | None = None
    publicationArchiveUrl: str | None = None
    publicEmail: Short | None = None
    contactName: Short = ''
    links: list[Link] = Field(default_factory=list, max_length=30)
    logoAssetId: Id | None = None
    wordmarkAssetId: Id | None = None


class BrandAsset(Model):
    """固定品牌圖只需識別碼與網址；相簿和個人照片由 SQLite 提供。"""
    id: Id
    url: str


class Opportunity(Model):
    """保留既有聯絡頁用到的固定招募文字，不新增招募 API 或資料表。"""
    title: Short
    bodyMarkdown: str = ''
    requirements: list[Short] = Field(default_factory=list, max_length=100)
    applicationChecklist: list[Short] = Field(default_factory=list, max_length=100)
    applicationUrl: str | None = None
    guidanceUrl: str | None = None
    availability: Short = 'open'
    deadlineAt: Short | None = None


class Site(Model):
    """公開 site.json 的完整形狀；未知欄位一律拒絕，防止整庫快照誤發布。"""
    siteSettings: SiteSettings
    assets: list[BrandAsset] = Field(default_factory=list, max_length=2)
    opportunities: list[Opportunity] = Field(default_factory=list, max_length=100)


def load_site(root):
    """有界讀取固定設定，不能追隨符號連結或夾帶不明欄位。"""
    path = checked_file(root, 'site.json')
    with path.open('rb') as handle:
        raw = handle.read(MAX_SITE_FILE + 1)
    if len(raw) > MAX_SITE_FILE:
        raise ValueError('site.json 容量超限')
    return Site.model_validate(json_loads(raw.decode())).model_dump()


def check_site(root, site, rows):
    """同時驗證固定設定與 SQLite／CSV 的本地檔案關聯，外站不下載。"""
    site = Site.model_validate(site).model_dump()
    if len(json.dumps(site, ensure_ascii=False).encode()) > MAX_SITE_FILE:
        raise ValueError('site.json 容量超限')
    ids = {asset['id'] for asset in site['assets']}
    if len(ids) != len(site['assets']) or any(site['siteSettings'][key] not in ids | {None}
                                           for key in ('logoAssetId', 'wordmarkAssetId')):
        raise ValueError('固定品牌圖關聯無效')
    links = site_links(site) + content_links(rows)
    for value in links:
        relative = local_asset(value)
        if relative is not None:
            if Path(relative).suffix.lower() not in STATIC_SUFFIXES:
                raise ValueError('不支援的公開檔案型別')
            checked_file(root, relative)


def site_links(site):
    """固定品牌和頁面連結中的本地圖片／文件也須隨版本保留。"""
    settings = site['siteSettings']
    urls = [settings.get(key) for key in ('publicationArchiveUrl', 'recruitmentUrl')]
    urls.extend(link['url'] for link in settings.get('links', []))
    for item in site['opportunities']:
        urls.extend((item['applicationUrl'], item['guidanceUrl']))
    return [a['url'] for a in site['assets']] + [u for u in urls if is_asset_link(u)]


def is_asset_link(url):
    """一般網頁連結可指向網站路由；只有同站 assets 路徑需要備份實體檔。"""
    if not url:
        return False
    parsed = urllib.parse.urlsplit(urllib.parse.unquote(url))
    return not (parsed.scheme or parsed.netloc) and parsed.path.removeprefix('./').lstrip('/').startswith('assets/')


def media_url(resource, row):
    """照片、论文和普通资产分别由所属记录维护，个人链接不当作头像。"""
    if not row:
        return None
    if resource == 'people':
        return row.get('portrait')
    return row['pdfPath'] if resource == 'publications' else row['url']


def linked_assets(resource, row):
    """个人链接中的简历等同站文件同样需要保留，但不能要求它们必须是图片。"""
    if resource == 'people':
        for index, link in enumerate(row['links']):
            if is_asset_link(link['url']):
                yield ['links', index, 'url'], link['url']
    elif resource == 'publications' and row['sourceUrl'] and is_asset_link(row['sourceUrl']):
        yield ['sourceUrl'], row['sourceUrl']


def content_links(state):
    """导入、缺档检查和回收共用同一组引用，避免漏掉只在个人链接中使用的文件。"""
    links = []
    for resource in ('assets', 'people', 'publications'):
        for row in state[resource]:
            if url := media_url(resource, row):
                links.append(url)
            links.extend(url for _, url in linked_assets(resource, row))
    return links


def copy_public(root, target, files):
    """複製已驗證清單，串流限額、拒絕 symlink，並檢查來源沒有在複製中改動。"""
    target.mkdir(mode=0o700)
    (target / 'assets').mkdir(mode=0o700)
    total = 0
    for path, relative in files:
        checked_file(root, relative)
        output = target / relative
        output.parent.mkdir(parents=True, exist_ok=True)
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as source, output.open('xb') as dest:
            before = os.fstat(source.fileno())
            info = copy_and_hash(source, dest, limit=min(MAX_STATIC_FILE, MAX_STATIC_TOTAL - total))
            after = os.fstat(source.fileno())
            if (before.st_size, before.st_mtime_ns, before.st_ino) != (after.st_size, after.st_mtime_ns, after.st_ino):
                raise ValueError('複製期間來源被修改')
            total += info['size']
            dest.flush(); os.fsync(dest.fileno())


def install_public(store, source, apply=False):
    """首次檔案安裝：先匯入 CSV 再驗引用；拒絕覆寫執行目錄，所有服務須停止。"""
    with store.maintenance():
        target = store.root / 'public'
        if target.exists() or target.is_symlink() or source.is_symlink():
            raise ValueError('只允許首次安裝到不存在的 public 目錄')
        root = source.resolve(strict=True)
        rows = store.read(tuple(MODELS))
        check_site(root, load_site(root), rows)
        check_content_media(root, rows)
        files = static_files(root)
        if apply:
            pending = store.root / ('.public-' + uuid.uuid4().hex)
            try:
                copy_public(root, pending, files)
                check_site(pending, load_site(pending), rows)
                check_content_media(pending, rows)
                for folder, _, _ in os.walk(pending, topdown=False):
                    sync_dir(Path(folder))
                pending.rename(target)
                sync_dir(store.root)
            finally:
                if pending.exists():
                    shutil.rmtree(pending)
        return {'files': len(files), 'applied': apply}


def copy_and_hash(source, target=None, *, limit):
    """備份、驗證與恢復共用串流大小限制及SHA256；驗證時不提供寫入目標。"""
    digest, size = hashlib.sha256(), 0
    while chunk := source.read(1024 * 1024):
        size += len(chunk)
        if size > limit:
            raise ValueError('靜態檔案超限')
        digest.update(chunk)
        if target is not None:
            target.write(chunk)
    return {'size': size, 'sha256': digest.hexdigest()}


def local_asset(value):
    """URL只轉成本地相對路徑，不連外、不容許路徑穿越或非assets目錄。"""
    parsed = urllib.parse.urlsplit(urllib.parse.unquote(value))
    if parsed.scheme or parsed.netloc:
        return None
    path = parsed.path.removeprefix('./').removeprefix('/')
    parts = path.split('/')
    if not path.startswith('assets/') or any(p in ('', '.', '..') for p in parts) or '\\' in path:
        raise ValueError('資產路徑無效')
    return path


def checked_file(root, relative):
    """每一層均不得為符號連結；只接受指定根目錄內的普通檔案。"""
    if root.is_symlink() or PurePosixPath(relative).is_absolute() or '..' in PurePosixPath(relative).parts:
        raise ValueError('資產路徑無效')
    path = root
    # Python3.14的is_file／is_symlink會吞掉權限錯誤；lstat保留EACCES供CLI正確分類。
    try:
        for part in PurePosixPath(relative).parts:
            path = path / part
            if stat.S_ISLNK(path.lstat().st_mode):
                raise ValueError('不接受符號連結')
        if not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError('檔案不存在或不是普通檔案')
    except (FileNotFoundError, NotADirectoryError):
        raise ValueError('檔案不存在或不是普通檔案') from None
    return path


class MediaFileError(ValueError):
    """只带表单字段位置，便于后台指出具体链接。错误中不包含用户填写的网址。"""
    code = 'file_missing'

    def __init__(self, message, *, field=None):
        super().__init__(message)
        self.field = field


class MediaTypeError(MediaFileError):
    """文件用途或文件头不匹配，与缺档分开报告。"""
    code = 'file_type'


class PortraitOwnerError(MediaTypeError):
    """专属目录的照片不能作为另一个成员或共用资产的主图。"""
    code = 'portrait_owner'


def media_header_matches(suffix, head):
    """仅识别已处理文件的类型，不在写锁内解码整张图片或重做上传安全检查。"""
    if suffix == '.pdf':
        return head.startswith(b'%PDF-')
    if suffix == '.webp':
        return head.startswith(b'RIFF') and head[8:12] == b'WEBP'
    if suffix == '.png':
        return head.startswith(b'\x89PNG\r\n\x1a\n')
    if suffix in ('.jpg', '.jpeg'):
        return head.startswith(b'\xff\xd8\xff')
    if suffix == '.svg':
        # 旧静态 SVG 可以含 XML 声明和注释。只读根元素，不解析实体或下载外部资源。
        from defusedxml import ElementTree
        try:
            _, root = next(ElementTree.iterparse(io.BytesIO(head), events=('start',)))
            return root.tag in ('svg', '{http://www.w3.org/2000/svg}svg')
        except (ElementTree.ParseError, ValueError, LookupError, StopIteration):
            return False
    return False


def check_media(web, resource, row, *, source=None):
    """主文件和附带链接分别核对。暂存上传只对应主文件，不能用它替其他链接通过验证。"""
    for field, link in linked_assets(resource, row):
        try:
            check_local_media(web, local_asset(link))
        except MediaTypeError:
            raise MediaTypeError('链接中的文件类型不匹配', field=field) from None
        except (ValueError, OSError):
            raise MediaFileError('链接中的文件不存在或不可读', field=field) from None
    url = media_url(resource, row)
    if not url:
        return
    relative = local_asset(url)
    metadata = row.get('metadata', {})
    pdf = resource == 'publications' or metadata.get('mimeType') == 'application/pdf'
    if relative is None:
        # 外部链接不发请求。头像和合照拒绝明确的 PDF 地址，普通链接允许任意网页。
        path = urllib.parse.urlsplit(urllib.parse.unquote(url)).path
        if (resource == 'people' or metadata.get('purpose') == 'group_photo') and path.lower().endswith('.pdf'):
            raise MediaTypeError('照片不能引用 PDF')
        return
    # 新目录的归属规则同样适用于离线 CSV 导入。保留旧版平铺文件的读取兼容性。
    if (relative.startswith('assets/portraits/') and relative.count('/') > 2
            and (resource != 'people' or relative.split('/')[2] != row['id'])):
        raise PortraitOwnerError('成员照片只能用于原成员', field=['portrait' if resource == 'people' else 'url'])
    check_local_media(web, relative, pdf=pdf, source=source)


def check_local_media(web, relative, *, pdf=None, source=None):
    """pdf 为 None 时允许图片和文档。新文件取转换结果，改名或恢复读取原文件。"""
    suffix = Path(relative).suffix.lower()
    if suffix not in MEDIA_TYPES or (pdf is not None and pdf != (suffix == '.pdf')):
        raise MediaTypeError('文件后缀与用途不符')
    if web is None:  # 首次 CSV 导入尚未安装文件，随后由 install_public 核实。
        return
    if isinstance(source, bytes):
        head = source[:8192]
    else:
        path = source if source is not None else checked_file(web, relative)
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as handle:
            head = handle.read(8192)
    if not media_header_matches(suffix, head):
        raise MediaTypeError('文件头与后缀不符')


def check_content_media(web, rows):
    """首次来源和安装后的实际副本都需符合相同的媒体用途要求。"""
    for resource in MODELS:
        for row in rows[resource]:
            check_media(web, resource, row)


def check_files(store, web_root, *, verify_types=False):
    """手动检查可找出历史类型错误。恢复旧备份沿用原有完整性要求，不改写旧数据。"""
    root = web_root.resolve(strict=True)
    state = store.read(tuple(MODELS))
    report = file_report(root, state)
    if verify_types and not report['missing']:
        invalid = {}
        for resource in MODELS:
            for row in state[resource]:
                try:
                    check_media(root, resource, row)
                except MediaTypeError:
                    invalid[resource] = invalid.get(resource, 0) + 1
        if invalid:
            report.update(ok=False, invalidTypes=invalid)
    if verify_types:
        # 私有历史与公开目录独立，缺少当前文件时也要能发现损坏的旧照片。
        try:
            check_portrait_files(store.admin_path.parent, state)
        except ValueError:
            report.update(ok=False, invalidPortraitHistory=True)
    return report


def file_report(root, state):
    """與備份共用同一份已讀取的資料，避免第二次讀庫混入新內容。"""
    links = content_links(state)
    missing, external, checked = [], 0, 0
    if not (root / 'assets').is_dir() or (root / 'assets').is_symlink():
        missing.append('assets/')
    if (root / 'site.json').exists() or (root / 'site.json').is_symlink():
        site = load_site(root)
        links += site_links(site)
        ids = {a['id'] for a in site['assets']}
        if any(site['siteSettings'][key] not in ids | {None} for key in ('logoAssetId', 'wordmarkAssetId')):
            raise ValueError('固定品牌圖關聯無效')
    else:
        missing.append('site.json')
    for value in dict.fromkeys(links):
        relative = local_asset(value)
        if relative is None:
            external += 1
            continue
        try:
            checked_file(root, relative)
        except ValueError:
            missing.append(relative)
        checked += 1
    return {'ok': not missing, 'checked': checked, 'externalUnchecked': external, 'missing': missing}


def static_files(web_root, *, include_site=True):
    """只列 assets 與白名單 site.json；原始 data、程式及私人參考不入備份。"""
    root = web_root.resolve(strict=True)
    folder = root / 'assets'
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError('缺少普通assets目錄')
    files, total = [], 0
    def walk_error(error):
        raise error
    for current, directories, names in os.walk(folder, followlinks=False, onerror=walk_error):
        for name in directories + names:
            if (Path(current) / name).is_symlink():
                raise ValueError('assets內不接受符號連結')
        for name in sorted(names):
            path = Path(current) / name
            if not path.is_file():
                raise ValueError('只允許普通靜態檔案')
            if path.suffix.lower() not in STATIC_SUFFIXES:
                raise ValueError('assets 只接受圖片及 PDF')
            size = path.stat().st_size
            total += size
            if size > MAX_STATIC_FILE or total > MAX_STATIC_TOTAL or len(files) >= MAX_STATIC_FILES:
                raise ValueError('靜態備份容量超限')
            files.append((path, path.relative_to(root).as_posix()))
    if include_site:
        site = load_site(root)
        check_site(root, site, {'assets': [], 'people': [], 'publications': []})
        if len(files) >= MAX_STATIC_FILES or total + (root / 'site.json').stat().st_size > MAX_STATIC_TOTAL:
            raise ValueError('靜態備份容量超限')
        files.append((root / 'site.json', 'site.json'))
    return sorted(files, key=lambda item: item[1])


def backup_static(store, web_root, output, version, database_backup):
    """另存公開靜態檔，manifest記錄DB備份指紋及逐檔版本；要求停止管理及檔案更新。"""
    with store.maintenance(), backup_job(store, 'static', version) as result:
        if output.resolve().is_relative_to((web_root / 'assets').resolve()):
            raise ValueError('備份不得寫入被備份的assets目錄')
        db = backup_state(store).get('database', {})
        if not db.get('ok') or db.get('version') != version or db.get('sha256') != file_hash(database_backup):
            raise ValueError('需提供同版本的成功資料庫備份')
        snapshot = store.read()
        if content_hash(snapshot) != db.get('contentHash'):
            raise ValueError('內容已改變，請重新備份資料庫再備份靜態檔')
        manifest = write_static(web_root, output, version, db, snapshot)
        result.update(sha256=file_hash(output), databaseSha256=db['sha256'], contentHash=db['contentHash'])
    return manifest


def portrait_files(private):
    """只遍历独立的成员历史目录，回收站、账号和暂存文件不进入静态备份。"""
    root = private / 'portraits'
    if not os.path.lexists(root):
        return []
    if root.is_symlink() or not root.is_dir():
        raise ValueError('历史照片目录无效')
    files = []
    for folder in root.iterdir():
        if not re.fullmatch('[0-9a-f]{64}', folder.name) or folder.is_symlink() or not folder.is_dir():
            raise ValueError('历史照片目录无效')
        for path in folder.iterdir():
            # 原子写入意外中断时可能留有未完成的说明，不能把暂存内容打入备份。
            if re.fullmatch(r'\.[0-9a-f]{32}\.json\.[0-9a-f]{32}', path.name):
                continue
            name = path.relative_to(private).as_posix()
            if not HISTORY_PATH.fullmatch(name) or len(files) >= MAX_STATIC_FILES:
                raise ValueError('历史照片清单无效或超限')
            files.append((checked_file(private, name), name))
    return sorted(files, key=lambda item: item[1])


def check_portrait_files(root, state):
    """核对归属、图片和说明的一一配对。只检查本地文件，不解析外部地址。"""
    owners = {portrait_owner(row) for row in state['people']}
    files = portrait_files(root)
    names = {name for _, name in files}
    pairs = set()
    for path, name in files:
        if path.suffix != '.json':
            continue
        info = PortraitFile.model_validate(json_loads(read_file(path)))
        picture = str(Path(name).with_suffix(info.suffix))
        if (path.parent.name not in owners or path.stem != info.id or picture not in names):
            raise ValueError('历史照片和成员或说明不匹配')
        check_local_media(root, picture, pdf=False)
        pairs.update((name, picture))
    if pairs != names:
        raise ValueError('历史照片缺少说明')


def static_inventory(root):
    """在資料庫快照前後比對整份清單；捕捉新增、刪除、換檔及原地修改。"""
    files = static_files(root) + portrait_files(root.parent / 'private')
    if len(files) > MAX_STATIC_FILES:
        raise ValueError('静态备份文件数超限')
    versions = []
    for path, name in files:
        info = path.stat()
        versions.append((name, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))
    return files, versions


def write_static(web_root, output, version, db, snapshot, inventory=None):
    """檔案來源與資料庫屬同一版本。複製期間逐檔檢查，結束時再核對整個清單。"""
    report = file_report(web_root, snapshot)
    if not report['ok']:
        raise ValueError('存在缺失的本地資產，請先執行check-files')
    manifest = {'format': 1, 'version': version, 'createdAt': now(), 'databaseSha256': db['sha256'],
                'contentHash': db['contentHash'], 'externalUnchecked': report['externalUnchecked'], 'files': []}
    files, before_copy = inventory or static_inventory(web_root)
    check_portrait_files(web_root.parent / 'private', snapshot)
    # 仅记录由后台创建的文件名，旧版及初始化文件默认受保护。回收站不进入快照。
    registry = web_root.parent / 'private' / 'managed.json'
    if registry.exists():
        managed = set(json_loads(read_file(registry)))
        manifest['managed'] = [name for _, name in files if name in managed and name.startswith('assets/')]
    pending = output.with_name('.' + output.name + '.' + uuid.uuid4().hex)
    try:
        fd = os.open(pending, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w+b') as handle:
            total = 0
            with zipfile.ZipFile(handle, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
                for path, relative in files:
                    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
                    with os.fdopen(descriptor, 'rb') as source, archive.open(relative, 'w', force_zip64=True) as target:
                        before = os.fstat(source.fileno())
                        info = copy_and_hash(source, target, limit=min(MAX_STATIC_FILE, MAX_STATIC_TOTAL - total))
                        total += info['size']
                        after = os.fstat(source.fileno())
                        if (before.st_size, before.st_mtime_ns, before.st_ino) != (after.st_size, after.st_mtime_ns, after.st_ino):
                            raise ValueError('靜態檔正在更新，請暫停修改後重試')
                    manifest['files'].append({'path': relative, **info})
                encoded = json.dumps(manifest, ensure_ascii=False).encode()
                if len(encoded) > 4 * 1024 * 1024:
                    raise ValueError('manifest過大')
                archive.writestr('manifest.json', encoded)
            handle.flush(); os.fsync(handle.fileno())
        # link的目的地必須不存在；不覆寫既有備份。
        if static_inventory(web_root)[1] != before_copy:
            raise ValueError('靜態目錄在備份期間改變')
        os.link(pending, output); sync_dir(output.parent)
    finally:
        pending.unlink(missing_ok=True)
    return manifest


def verify_static(archive_path, database_backup):
    """先驗所有路徑、大小、CRC及SHA256，再允許恢復到全新目錄。"""
    with zipfile.ZipFile(archive_path) as archive:
        entries = archive.infolist()
        names = [entry.filename for entry in entries]
        if len(names) != len(set(names)) or len(names) > MAX_STATIC_FILES + 1:
            raise ValueError('靜態備份檔案清單無效')
        if 'site.json' not in names:
            raise ValueError('靜態備份缺少固定設定')
        if archive.getinfo('manifest.json').file_size > 4 * 1024 * 1024:
            raise ValueError('manifest過大')
        manifest = json_loads(archive.read('manifest.json').decode())
        if manifest['format'] != 1 or manifest['databaseSha256'] != file_hash(database_backup):
            raise ValueError('資料庫備份與靜態版本不相符')
        files = manifest['files']
        managed = manifest.get('managed', [])
        if (not isinstance(managed, list) or any(not isinstance(name, str) or not MANAGED_PATH.fullmatch(name)
                or name not in names for name in managed) or len(set(managed)) != len(managed)):
            raise ValueError('上传文件清单无效')
        if len(files) != len({item['path'] for item in files}) or set(names) != {'manifest.json', *(item['path'] for item in files)}:
            raise ValueError('manifest檔案不完整或重複')
        total = 0
        for item in files:
            relative = item['path']
            if relative != 'site.json' and not HISTORY_PATH.fullmatch(relative) and (
                    local_asset('/' + relative) != relative or Path(relative).suffix.lower() not in STATIC_SUFFIXES):
                raise ValueError('備份路徑無效')
            info = archive.getinfo(relative)
            if info.file_size > MAX_STATIC_FILE or stat.S_ISLNK(info.external_attr >> 16):
                raise ValueError('備份檔案型別／容量無效')
            with archive.open(relative) as source:
                actual = copy_and_hash(source, limit=min(MAX_STATIC_FILE, MAX_STATIC_TOTAL - total))
            total += actual['size']
            if actual != {key: item[key] for key in actual}:
                raise ValueError('靜態備份指紋不符')
            if relative == 'site.json':
                if actual['size'] > MAX_SITE_FILE:
                    raise ValueError('site.json 容量超限')
                Site.model_validate(json_loads(archive.read(relative).decode()))
    return manifest


def restore_static(archive_path, database_backup, target, apply=False, *, history_root=None):
    """預覽為預設；套用只建立新目錄，不覆寫網站或資料庫。"""
    manifest = verify_static(archive_path, database_backup)
    if apply:
        if history_root is None and any(HISTORY_PATH.fullmatch(item['path']) for item in manifest['files']):
            raise ValueError('含私有历史照片的快照请使用完整恢复')
        target.mkdir(mode=0o700, parents=False, exist_ok=False)
        try:
            (target / 'assets').mkdir(mode=0o700)
            with zipfile.ZipFile(archive_path) as archive:
                for item in manifest['files']:
                    root = history_root if HISTORY_PATH.fullmatch(item['path']) else target
                    path = root / item['path']
                    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                    # 不採用extractall，目的地一律來自已驗證的相對路徑。
                    with archive.open(item['path']) as source, open(path, 'xb') as destination:
                        # 第二次讀取仍核對指紋，避免預覽後封存檔被替換。
                        actual = copy_and_hash(source, destination, limit=item['size'])
                        if actual != {key: item[key] for key in actual}:
                            raise ValueError('恢復時檔案指紋改變')
                        destination.flush(); os.fsync(destination.fileno())
            for folder, _, _ in os.walk(target, topdown=False):
                sync_dir(Path(folder))
            write_new(target / 'manifest.json', json.dumps(manifest, ensure_ascii=False).encode())
            sync_dir(target)
        except Exception:
            shutil.rmtree(target)
            raise
    return {'version': manifest['version'], 'files': len(manifest['files']), 'applied': apply}


def snapshot_json(version, site, state):
    """固定設定與三類內容可攜出；私有帳戶、審計和編輯版本只進資料庫備份。"""
    return {'format': 'lab-site-1', 'version': version, 'site': site,
            'content': {key: [data_only(key, row) for row in state[key]] for key in MODELS}}


def retention_cutoff(today):
    """往前推三個日曆月。遇到短月取該月最後一天，界線當日仍保留。"""
    year, month = divmod(today.year * 12 + today.month - 1 - 3, 12)
    month += 1
    return today.replace(year=year, month=month, day=min(today.day, monthrange(year, month)[1]))


def is_snapshot_bundle(folder):
    """只辨識完整的三件組。保留舊加密版、額外檔案、連結及無法確認歸屬的目錄。"""
    if not stat.S_ISDIR(folder.lstat().st_mode) or {p.name for p in folder.iterdir()} != set(SNAPSHOT_FILES):
        return False
    for name in SNAPSHOT_FILES:
        info = (folder / name).lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            return False
    try:
        site = read_site_snapshot(folder / 'site.json')
        if not isinstance(site, dict) or site.get('format') != 'lab-site-1' or site.get('version') != folder.name:
            return False
        with zipfile.ZipFile(folder / 'public.zip') as archive:
            if archive.getinfo('manifest.json').file_size > 4 * 1024 * 1024:
                return False
            manifest = json_loads(archive.read('manifest.json').decode())
        return (isinstance(manifest, dict) and manifest.get('format') == 1
                and manifest.get('version') == folder.name
                and manifest.get('databaseSha256') == file_hash(folder / 'database.zip'))
    except (KeyError, ValueError, zipfile.BadZipFile):
        return False


def retention_plan(versions):
    """版本名使用 UTC。轉成實驗室日期比較，複製或還原造成的 mtime 變動不影響保留期。"""
    if versions.is_symlink() or not versions.is_dir():
        raise ValueError('請使用實體備份目錄')
    current = lab_now()
    cutoff = retention_cutoff(current.date())
    expired = []
    for folder in sorted(versions.iterdir()):
        if not SNAPSHOT_NAME.fullmatch(folder.name):
            continue
        try:
            stamp = datetime.strptime(folder.name[:16], '%Y%m%dT%H%M%SZ').replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if stamp.astimezone(current.tzinfo).date() < cutoff and is_snapshot_bundle(folder):
            expired.append(folder.name)
    return {'cutoff': cutoff.isoformat(), 'expired': expired}


def snapshot(store, versions, *, scheduled=False):
    """線上快照只在讀 SQLite 時持讀交易。完整版本以同一檔案系統的 rename 發布。"""
    version = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ-') + uuid.uuid4().hex[:12]
    with backup_job(store, 'snapshot', version) as job:
        if versions.is_symlink() or versions.resolve().is_relative_to(store.root.resolve()):
            raise ValueError('請使用資料卷外的私人備份目錄')
        with tempfile.TemporaryDirectory(dir=versions, prefix='.writing-') as temp:
            pending = Path(temp) / version
            pending.mkdir(mode=0o700)
            inventory = static_inventory(store.root / 'public')
            state = store.read(include_audit=True)
            db = write_database_backup(state, pending / 'database.zip')
            archive = pending / 'public.zip'
            write_static(store.root / 'public', archive, version, db, state, inventory)
            # 以封存檔內實際複製的固定設定生成快照，避免再次讀線上目錄。
            with zipfile.ZipFile(archive) as files:
                site = Site.model_validate(json_loads(files.read('site.json').decode())).model_dump()
            write_new(pending / 'site.json', json.dumps(snapshot_json(version, site, state), ensure_ascii=False).encode())
            if scheduled:
                # 新版在暫存目錄通過完整還原演練後才發布。失敗時原有版本全部保留。
                with tempfile.TemporaryDirectory(dir=temp) as check:
                    rebuild(Store(Path(check)), archive, pending / 'database.zip',
                            document=pending / 'site.json', expected_version=version)
            job.update(database=db, static={'sha256': file_hash(archive), 'databaseSha256': db['sha256'],
                                            'contentHash': db['contentHash']})
            sync_dir(pending)
            pending.rename(versions / version)
            sync_dir(versions)
    result = {'version': version, 'ok': True}
    if scheduled:
        # 由主機備份鎖串行排程。刪除前再核對，只移除已知檔名，不遞迴刪除目錄。
        plan = retention_plan(versions)
        removed = 0
        for name in plan['expired']:
            folder = versions / name
            if name == version or not is_snapshot_bundle(folder):
                continue
            fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                for filename in SNAPSHOT_FILES:
                    os.unlink(filename, dir_fd=fd)
            finally:
                os.close(fd)
            folder.rmdir()
            removed += 1
        if removed:
            sync_dir(versions)
        result.update(verified=True, cutoff=plan['cutoff'], removed=removed)
    return result


def rebuild(store, archive, database, password=None, *, document=None, expected_version=None, apply=False):
    """新卷內排演整套恢復；驗證舊配對或新版三件組後才准許部署者切卷。"""
    database_hash = file_hash(database)
    state, original = read_backup_pair(database, password)
    with empty_target(store) as staging:
        web = staging / 'public'
        result = restore_static(archive, database, web, apply=True, history_root=staging)
        if expected_version is not None and result['version'] != expected_version:
            raise ValueError('版本目錄名稱與備份內容不一致')
        manifest = json_loads(read_file(web / 'manifest.json'))
        # 按封存时的原始精度核对三件组，写入新卷时才使用已经验证的年月。
        if manifest['databaseSha256'] != database_hash or manifest['contentHash'] != content_hash(original):
            raise ValueError('靜態檔與資料快照不符')
        (web / 'manifest.json').unlink()
        site = load_site(web)
        if document is not None:
            expected = snapshot_json(result['version'], site, original)
            if read_site_snapshot(document) != expected:
                raise ValueError('site.json 與配對備份不符')
        check_site(web, site, state)
        check_portrait_files(staging, state)
        for user in state['users']:
            user['version'] += 1
        from lab_backend.auth import audit
        audit(state, 'cli:rebuild', 'storage.restored')
        finish_rebuild(store, staging, state, apply, manifest.get('managed', []))
    return {'version': result['version'], 'applied': apply}


def read_site_snapshot(path):
    """各內容表有獨立容量限制；整站 JSON 比單表交換檔大。"""
    checked_file(path.parent, path.name)
    with path.open('rb') as handle:
        limit = 100 * 1024 * 1024
        raw = handle.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('整站備份超限')
    return json_loads(raw.decode())


def rebuild_site(store, document, assets_root, apply=False):
    """只剩內容 JSON 與原圖／PDF 時重建業務資料，管理員須由維運者重新建立。"""
    data = read_site_snapshot(document)
    if (set(data) != {'format', 'version', 'site', 'content'} or data['format'] != 'lab-site-1'
            or not isinstance(data['version'], str) or set(data['content']) != set(MODELS)):
        raise ValueError('整站備份格式不符')
    state = empty_state()
    for row in data['content']['assets']:
        normalize_stored_photo(row)
    for key, model in MODELS.items():
        state[key] = [{**model.model_validate(row).model_dump(), **new_metadata('cli:rebuild')}
                      for row in data['content'][key]]
    validate_state(state)
    validate_capacity(state)
    site = Site.model_validate(data['site']).model_dump()
    check_site(assets_root, site, state)
    with empty_target(store) as staging:
        web = staging / 'public'
        copy_public(assets_root, web, static_files(assets_root, include_site=False))
        write_new(web / 'site.json', json.dumps(site, ensure_ascii=False).encode())
        check_site(web, site, state)
        finish_rebuild(store, staging, state, apply)
    return {'applied': apply, 'needsAdmin': True}


@contextmanager
def empty_target(store):
    """即使只做演練也在新空卷內工作，以便容納大型靜態檔並保護線上卷。"""
    with exclusive_lock(store.root):
        if any(store.root.iterdir()):
            raise ValueError('恢復目標必須是新空卷')
        with tempfile.TemporaryDirectory(dir=store.root, prefix='.restoring-') as tmp:
            yield Path(tmp)


def finish_rebuild(store, staging, state, apply, managed=None):
    """驗證還原後的實際 SQLite 和檔案。中斷時只影響尚未啟用的新卷。"""
    rebuilt = Store(staging / 'db')
    rebuilt.initialize(state)
    if (staging / 'portraits').exists():
        for folder, _, _ in os.walk(staging / 'portraits', topdown=False):
            sync_dir(Path(folder))
        (staging / 'portraits').rename(rebuilt.admin_path.parent / 'portraits')
        sync_dir(rebuilt.admin_path.parent)
    # 仅恢复经清单验证的后台上传登记。旧备份缺少清单字段时保留文件，避免把初始化资源误收进回收站。
    if managed:
        atomic_json(rebuilt.admin_path.parent / 'managed.json', managed)
    if not check_files(rebuilt, staging / 'public', verify_types=True)['ok']:
        raise ValueError('重建後檔案缺失、類型或歸屬錯誤')
    if apply:
        for path in (rebuilt.content_path.parent, rebuilt.admin_path.parent, staging / 'public'):
            path.rename(store.root / path.name)
        sync_dir(store.root)


def container_probe(service, endpoint):
    """維護容器直連固定內網端點；不用主機 Python、Docker CLI 或 socket。"""
    if service not in ('public-api', 'admin-api') or endpoint not in ('healthz', 'readyz'):
        raise ValueError('不支援的監測端點')
    # 固定內網GET探測不需要公開域名、登入Cookie或Origin。
    request = urllib.request.Request(f'http://{service}:8000/{endpoint}')
    try:
        # 禁止沿用 HTTP_PROXY，避免把內部探測送到外部代理。
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=5) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        status = exc.code
        exc.close()
        return status
    except (ValueError, OSError):
        return 0


def monitor(store, probe, min_free=256*1024*1024, max_backup_hours=DEFAULT_MAX_BACKUP_HOURS, threshold=3):
    """一次採樣；連續不可用計數跨程序保存，告警寫JSON/stderr並由CLI退出碼通知排程。"""
    private = store.admin_path.parent
    with exclusive_lock(private / 'monitor.lock', create=True):
        state_path = private / 'monitor-state.json'
        alerts, services, counters = [], {}, {}
        try:
            previous = json_loads(read_file(state_path)) if state_path.exists() else {}
            old_counts = previous.get('counters', {})
            if not isinstance(old_counts, dict) or any(type(n) is not int or n < 0 for n in old_counts.values()):
                raise ValueError('invalid counters')
        except (ValueError, AttributeError, OSError):
            previous = {}
            alerts.append({'code': 'MONITOR_STATE_INVALID'})
        for service in ('public-api', 'admin-api'):
            live, ready = probe(service, 'healthz'), probe(service, 'readyz')
            count = 0 if ready == 200 else int(previous.get('counters', {}).get(service, 0)) + 1
            counters[service] = count
            services[service] = {'live': live, 'ready': ready, 'consecutiveUnavailable': count}
            if live != 200: alerts.append({'code': 'PROCESS_UNAVAILABLE', 'service': service})
            if count >= threshold:
                alerts.append({'code': 'CONTENT_UNAVAILABLE', 'service': service, 'status': ready, 'consecutive': count})
        free = min(shutil.disk_usage(path.parent).free for path in (store.content_path, store.admin_path))
        if free < min_free: alerts.append({'code': 'LOW_DISK', 'freeBytes': free})
        try:
            with store.connection(content=False) as conn:
                _, audit_bytes = store.audit_capacity(conn)
            if audit_bytes is not None:
                alerts.append({'code': 'AUDIT_CAPACITY', 'bytes': audit_bytes})
        except StoreError:
            alerts.append({'code': 'AUDIT_STATUS_UNAVAILABLE'})
        try:
            jobs = backup_state(store)
            if jobs.get('snapshot', {}).get('ok') is False:
                alerts.append({'code': 'BACKUP_FAILED_OR_MISSING', 'kind': 'snapshot'})
            for kind in ('database', 'static'):
                item = jobs.get(kind, {})
                if not item.get('ok'): alerts.append({'code': 'BACKUP_FAILED_OR_MISSING', 'kind': kind})
                last = item.get('lastSuccessAt')
                if not last or (datetime.now(timezone.utc) - datetime.fromisoformat(last)).total_seconds() > max_backup_hours * 3600:
                    alerts.append({'code': 'BACKUP_OVERDUE', 'kind': kind})
            # 新DB備份若尚未有同版本靜態副本，兩個工作各自成功也不能算完整配對。
            database, static = jobs.get('database', {}), jobs.get('static', {})
            if database.get('ok') and static.get('ok') and (
                database.get('version') != static.get('version') or
                database.get('sha256') != static.get('databaseSha256')
            ):
                alerts.append({'code': 'BACKUP_VERSION_MISMATCH'})
        except (ValueError, TypeError, AttributeError, OSError):
            alerts.append({'code': 'BACKUP_STATUS_INVALID'})
        report = {'at': now(), 'ok': not alerts, 'services': services, 'freeBytes': free, 'alerts': alerts, 'counters': counters}
        atomic_json(state_path, report)
        for alert in alerts:
            print('ALERT ' + json.dumps(alert, ensure_ascii=False), file=sys.stderr)
        return report


def main():
    """明確指定離線操作；不讀取lab.json，錯誤只回類型避免輸出秘密。"""
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    install = sub.add_parser('install-public')
    install.add_argument('source', type=Path); install.add_argument('--apply', action='store_true')
    check = sub.add_parser('check-files'); check.add_argument('web_root', type=Path)
    bak = sub.add_parser('backup-static')
    bak.add_argument('web_root', type=Path); bak.add_argument('output', type=Path)
    bak.add_argument('--version', required=True); bak.add_argument('--database-backup', required=True, type=Path)
    restore = sub.add_parser('restore-static')
    restore.add_argument('archive', type=Path); restore.add_argument('--database-backup', required=True, type=Path)
    restore.add_argument('--target', required=True, type=Path); restore.add_argument('--apply', action='store_true')
    snap = sub.add_parser('snapshot')
    snap.add_argument('versions', type=Path)
    mode = snap.add_mutually_exclusive_group()
    mode.add_argument('--scheduled', action='store_true', help='備份並驗證，成功後清理超過三個月的版本')
    mode.add_argument('--preview-prune', action='store_true', help='僅列出過期版本，不寫入或刪除')
    rebuild_cmd = sub.add_parser('rebuild')
    rebuild_cmd.add_argument('archive', type=Path); rebuild_cmd.add_argument('database', type=Path)
    rebuild_cmd.add_argument('--expected-version', help='驗證選取的版本目錄名稱')
    rebuild_cmd.add_argument('--site', type=Path); rebuild_cmd.add_argument('--apply', action='store_true')
    portable = sub.add_parser('rebuild-site')
    portable.add_argument('document', type=Path); portable.add_argument('assets_root', type=Path)
    portable.add_argument('--apply', action='store_true')
    mon = sub.add_parser('monitor')
    mon.add_argument('--min-free-mib', type=int, default=256)
    mon.add_argument('--max-backup-hours', type=int, default=DEFAULT_MAX_BACKUP_HOURS,
                     help='距上次成功備份的逾期門檻（小時），預設 %(default)s')
    mon.add_argument('--threshold', type=int, default=3)
    mon.add_argument('--interval', type=int, default=0, help='0只檢查一次；正數為容器內重複檢查的間隔秒數')
    args = parser.parse_args()
    config = Config.load()
    store = Store(config.storage)
    try:
        if args.command == 'snapshot':
            if args.preview_prune:
                result = retention_plan(args.versions)
            else:
                result = snapshot(store, args.versions, scheduled=args.scheduled)
        elif args.command == 'rebuild':
            result = rebuild(store, args.archive, args.database, document=args.site,
                             expected_version=args.expected_version, apply=args.apply)
        elif args.command == 'rebuild-site': result = rebuild_site(store, args.document, args.assets_root, args.apply)
        elif args.command == 'install-public': result = install_public(store, args.source, args.apply)
        elif args.command == 'check-files': result = check_files(store, args.web_root, verify_types=True)
        elif args.command == 'backup-static':
            manifest = backup_static(store, args.web_root, args.output, args.version, args.database_backup)
            result = {'ok': True, 'version': manifest['version'], 'files': len(manifest['files'])}
        elif args.command == 'restore-static': result = restore_static(args.archive, args.database_backup, args.target, args.apply)
        else:
            if min(args.min_free_mib, args.max_backup_hours, args.threshold) <= 0 or args.interval < 0:
                raise ValueError('監測門檻須為正數，間隔不可為負數')
            while True:
                # 告警不能終止後續採樣；一次性呼叫則仍以退出碼回報失敗。
                result = monitor(store, container_probe,
                                 args.min_free_mib * 1024 * 1024, args.max_backup_hours, args.threshold)
                print(json.dumps(result, ensure_ascii=False), flush=True)
                if not args.interval:
                    return 0 if result['ok'] else 1
                time.sleep(args.interval)
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result.get('ok', True) else 1
    except Exception as exc:
        print('ALERT maintenance_failed type=' + type(exc).__name__, file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
