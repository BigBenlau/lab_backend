"""管理内容与关联文件。

save_content 在写锁内复核权限和业务规则，stage_files 在提交前记录文件操作。
reconcile 用审计记录判断数据库是否已提交，正常退出和崩溃重启共用同一恢复流程。
"""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import unicodedata
import uuid

from fastapi import APIRouter, Request, Query, Response
from fastapi.responses import FileResponse
from pydantic import Field, Tag
from .store import StoreError, MAX_FILE, json_size, exclusive_lock, json_loads, read_file, sync_dir, write_new
from .cli import atomic_json, file_hash
from scripts.maintenance import (checked_file, local_asset, load_site, site_links, content_links,
                                 HomeText, PageText, Site, check_site,
                                 media_url, linked_assets, check_media, check_local_media, MediaFileError, MEDIA_TYPES,
                                 portrait_files, portrait_owner, PortraitFile,
                                 static_files, MAX_STATIC_TOTAL, MAX_STATIC_FILES, STATIC_SUFFIXES, MANAGED_PATH)
from .models import (Asset, Audit, Home, PublicPerson, PublicPublication, Portrait, Short, person_sort_key, ChangeStamp, Id, Items, Model, MEMBER_ROLES, MODELS, is_image, asset_name, Ok, Person, Publication,
                     PersonView, blank_content_field, data_only, now, new_metadata, normalize_stored_photo,
                     person_name, person_view, publication_index)
from .auth import audit, deny
from . import public

router = APIRouter(prefix='/api/v1/admin', tags=['content'])


Resource = Literal['assets', 'people', 'publications']
# 为联合类型标记稳定的资源名，错误响应只保留当前表单的字段。
ContentData = Annotated[Asset, Tag('assets')] | Annotated[Person, Tag('people')] | Annotated[Publication, Tag('publications')]
PortraitId = Annotated[str, Field(pattern='^[0-9a-f]{32}$')]
Proof = Annotated[str, Field(pattern='^[0-9a-f]{64}$')]


class PaperLink(Model):
    """新增成员时选中的一篇论文及原署名位置。校验摘要只用于并发核对。"""
    id: Id
    version: int = Field(ge=1)
    index: int = Field(ge=0, lt=100)
    proof: Proof


class HomepageCopy(HomeText, PageText):
    name: Short
    fullName: Short
    institution: Short
    introduction: str
    aboutMarkdown: str
    contactName: Short
    recruitmentMarkdown: str


class HomepageEdit(Model):
    version: Annotated[str, Field(pattern='^[0-9a-f]{64}$')]
    data: HomepageCopy


class SitePreview(Model):
    site: Site
    photos: Home
    people: list[PublicPerson]
    publications: list[PublicPublication]


class HomepageView(HomepageEdit):
    preview: SitePreview
    logo: str | None
    wordmark: str | None
    photo: str | None


class CreateContent(Model):
    """data 按路径选择。people 用 Person，publications 用 Publication，assets 用 Asset。"""
    data: ContentData
    version: None = None
    paperLinks: list[PaperLink] = Field(default_factory=list, description='仅限新增成员，每篇只选一个未关联的署名')


class RemovePortrait(Model):
    """只删除一张历史照片。使用独立的编辑指令，绝不调用删除成员的操作。"""
    removePortraitId: PortraitId


class Edit(Model):
    """提供当前版本及完整业务字段。仅 people 可单独提交 removePortraitId。缺少版本返回 422，版本过期返回 409。"""
    version: int = Field(ge=1)
    data: ContentData | Annotated[RemovePortrait, Tag('removePortrait')]


class ContentRecord(Model):
    """内容写入结果。data 只含业务字段与成员反查结果，版本和操作记录位于外层。"""
    data: Asset | PersonView | Publication
    version: int = Field(ge=1, json_schema_extra={'readOnly': True}, description='服务端维护。编辑及删除时提交当前版本。')
    created: ChangeStamp = Field(json_schema_extra={'readOnly': True})
    updated: ChangeStamp = Field(json_schema_extra={'readOnly': True})


class ListedRecord(ContentRecord):
    fileSize: int | None = Field(json_schema_extra={'readOnly': True})


class PortraitPreview(Model):
    id: Id
    name: str
    portrait: Portrait | None
    historyCount: int


class PaperPreview(Model):
    id: Id
    title: str
    pdfPath: str


class FileListing(Model):
    """资产页仅需文件及归属。编辑时重新按主键取当前可写记录和版本。"""
    data: PortraitPreview | PaperPreview
    fileSize: int | None


class Byline(Model):
    index: int
    name: str
    ambiguous: bool
    proof: Proof


class Reference(Model):
    id: Id
    label: str
    familyName: str | None = None
    givenName: str | None = None
    englishName: str | None = None
    role: Literal[*MEMBER_ROLES] | None = None
    tags: list[str] | None = None
    aliases: list[str] | None = None
    year: int | None = None
    sourceUrl: str | None = None
    hasPdf: bool | None = None
    version: int | None = None
    slots: list[Byline] | None = None


class PortraitChoice(Model):
    """只返回本人成员表单需要的缩略图标识和换下时间。"""
    id: PortraitId
    at: str


class References(Model):
    people: list[Reference]
    publications: list[Reference]
    assets: list[Reference]
    portraitHistory: list[PortraitChoice] | None = None


def envelope(resource, row, index):
    """將業務內容和編輯版本分開，供後台偵測並行更新。"""
    return {'data': person_view(row, index) if resource == 'people' else data_only(resource, row),
            'version': row['version'], 'created': row['created'], 'updated': row['updated']}


def find(state, resource, record_id):
    """依穩定 ID 尋找記錄。"""
    return next((r for r in state[resource] if r['id'] == record_id), None)


# 这些条件只按用途选择业务子集。所有用户输入（例如 id）仍使用绑定参数。
IMAGE_SQL = """(json_extract(metadata, '$.mimeType') LIKE 'image/%' AND url NOT LIKE '%.pdf'
               AND (url NOT LIKE 'http://%' AND url NOT LIKE 'https://%' OR json_extract(metadata, '$.purpose')='group_photo'))"""
VIEWS = {('people', 'images'): '1', ('publications', 'papers'): 'pdfPath IS NOT NULL',
         ('assets', 'images'): IMAGE_SQL, ('assets', 'other'): 'NOT ' + IMAGE_SQL}


def authorized_users(request, conn):
    users = request.app.state.store.read_rows(conn, 'users')
    request.app.state.security.actor(request, {'users': users})
    return {u['id']: u['displayName'] for u in users}


def name_key(value):
    """与管理页 authorKey 同步，只折叠大小写、空格和标点，不推测拼音或译名。"""
    return ''.join(c for c in unicodedata.normalize('NFKC', value).lower() if c.isalnum())


def byline_keys(person, *, initials=False):
    family, given = person['familyName'], person['givenName']
    english = person.get('englishName')
    names = [given]
    if english:
        names.extend([english, english + ' ' + given])
    if initials:
        # 简写可手动核对，不能仅按一个姓氏匹配。
        names += [''.join(word[0] for word in part.split()) for part in names]
    return {name_key(name) for part in names if name_key(part) and name_key(family)
            for name in (part + family, family + part)}


def known_bylines(people, papers):
    names = {name for person in people for name in byline_keys(person)}
    aliases = {name_key(a['name']) for p in papers for a in p['authors'] if a['personId']}
    return names, aliases


def byline_slots(paper, known, version):
    """绑定创建标记、署名顺序、位置和同名风险。无关字段变化可沿用原预览。"""
    stamp = [paper['id'], paper['created']['at'], paper['created']['by'], signature(paper), version]
    names, aliases = known
    slots = []
    for index, author in enumerate(paper['authors']):
        if author['personId']:
            continue
        key = name_key(author['name'])
        ambiguous = key in names or key in aliases
        # 新出现的同名成员需要再核对。其他论文新增历史别名仅影响下次预选，
        # 不能因此取消本次已选、署名和归属均未变化的其他论文。
        proof = sha256(json.dumps([*stamp, index, key in names]).encode()).hexdigest()
        slots.append(dict(index=index, name=author['name'], ambiguous=ambiguous, proof=proof))
    return slots


def match_references(store, conn):
    """一个快照中读取姓名和论文。不下发成员私有字段、已关联人的 ID 或创建者信息。"""
    people = store.read_rows(conn, 'people', fields=('familyName', 'givenName', 'englishName'))
    papers = store.read_rows(conn, 'publications', fields=('id', 'title', 'year', 'authors', 'created', 'version'),
                             suffix='ORDER BY rowid DESC')
    known = known_bylines(people, papers)
    return [dict(id=p['id'], label=p['title'], year=p['year'], version=p['version'],
                 slots=byline_slots(p, known, p['version'])) for p in papers]


@router.get('/references', response_model=References, response_model_exclude_unset=True)
def reference_options(request: Request, purpose: Literal['publication', 'person', 'person-match', 'restore', 'audit'] = Query('audit', alias='for'),
                      personId: Id | None = None, file: Literal['image', 'pdf'] | None = None):
    """依用途选择字段。成员建议来自已关联署名，不能以同名直接改变论文关系。"""
    store = request.app.state.store
    result = {key: [] for key in MODELS}
    with store.connection() as conn:
        authorized_users(request, conn)
        if purpose == 'person-match':
            result['publications'] = match_references(store, conn)
            return result
        aliases = {}
        if purpose == 'person' and personId:
            members = store.read_rows(conn, 'people', fields=('id', 'created'), suffix='WHERE id=?', parameters=(personId,))
            result['portraitHistory'] = portrait_choices(store.admin_path.parent, members[0]) if members else []
        if purpose != 'restore' or file != 'image':
            columns = ('id', 'title')
            if purpose == 'publication':
                columns += ('year', 'sourceUrl', 'pdfPath', 'authors', 'tags')
            where, args = '', ()
            if purpose == 'person' and personId:
                where = "WHERE EXISTS (SELECT 1 FROM json_each(authors) WHERE json_extract(value, '$.personId')=?)"
                args = (personId,)
            for p in store.read_rows(conn, 'publications', fields=columns, suffix=where + ' ORDER BY rowid DESC', parameters=args):
                ref = {'id': p['id'], 'label': p['title']}
                if purpose == 'publication':
                    ref.update(tags=p['tags'], year=p['year'], sourceUrl=p['sourceUrl'], hasPdf=bool(p['pdfPath']))
                    for a in p['authors']:
                        if a['personId']:
                            aliases.setdefault(a['personId'], set()).add(a['name'])
                result['publications'].append(ref)
        if purpose not in ('person', 'restore'):
            columns = ('id', 'familyName', 'givenName')
            if purpose == 'publication':
                columns += ('englishName', 'role')
            for p in sorted(store.read_rows(conn, 'people', fields=columns), key=person_sort_key):
                ref = {'id': p['id'], 'label': person_name(p)}
                if purpose == 'publication':
                    ref.update({key: p[key] for key in ('familyName', 'givenName', 'englishName')})
                    ref.update(role=p['role'], aliases=sorted(aliases.get(p['id'], ())))
                result['people'].append(ref)
        if purpose in ('restore', 'audit'):
            for a in store.read_rows(conn, 'assets', fields=('id', 'url', 'metadata')):
                if purpose == 'restore' and (not local_asset(a['url']) or
                        (file and (file == 'pdf') != (a['metadata']['mimeType'] == 'application/pdf'))):
                    continue
                result['assets'].append({'id': a['id'], 'label': record_name('assets', a)})
    return result


@router.get('/content/{resource}', response_model=Items[ListedRecord | FileListing])
def list_content(resource: Resource, request: Request, id: Id | None = None,
                 view: Literal['images', 'papers', 'other'] | None = None):
    """按标签或单条 ID 缩小结果。编辑成员只需论文的 ID 和作者，不读取整篇论文。"""
    store = request.app.state.store
    if view and ((resource, view) not in VIEWS or id):
        deny('请选择对应的资源分类或单条记录', 422)
    where = 'WHERE id=?' if id else 'WHERE ' + VIEWS[resource, view] if view else ''
    order = ' ORDER BY rowid DESC' if resource == 'publications' else ' ORDER BY rowid'
    with store.connection() as conn:
        authorized_users(request, conn)
        if view and resource != 'assets':
            fields = ('id', 'familyName', 'givenName', 'portrait', 'created') if resource == 'people' else ('id', 'title', 'pdfPath')
            rows = store.read_rows(conn, resource, fields=fields, suffix=where + order)
            if resource == 'people':
                rows.sort(key=person_sort_key)
                # 仅有历史照片的成员仍需能从资产页管理。创建标记只用于确定目录，不返回。
                rows = [dict(id=r['id'], name=person_name(r), portrait=r['portrait'],
                             historyCount=len(history_ids(store.admin_path.parent, r))) for r in rows]
                rows = [r for r in rows if r['portrait'] or r['historyCount']]
            return {'items': [dict(data=row, fileSize=file_size(store.root / 'public', resource, row)) for row in rows]}
        rows = store.read_rows(conn, resource, suffix=where + order, parameters=(id,) if id else ())
        index = {}
        if resource == 'people' and rows:
            rows.sort(key=person_sort_key)
            index = publication_index(store.read_rows(conn, 'publications', fields=('id', 'authors'), suffix='ORDER BY rowid'))
    return {'items': [dict(envelope(resource, row, index), fileSize=file_size(store.root / 'public', resource, row)) for row in rows]}


class RecentAction(Audit):
    actorLabel: str
    targetLabel: str


class DashboardCounts(Model):
    members: int
    alumni: int
    publications: int
    images: int


class Dashboard(Model):
    counts: DashboardCounts
    recentActions: list[RecentAction]
    warnings: list[str]


@router.get('/dashboard', response_model=Dashboard)
def dashboard(request: Request):
    """聚合计数和最近五条日志。旧日志没有名称摘要时只按主键查找对应的少量对象。"""
    store = request.app.state.store
    with store.connection() as conn:
        names = authorized_users(request, conn)
        counts = dict(conn.execute(f"""
            SELECT count(*) FILTER (WHERE current) AS members,
                   count(*) FILTER (WHERE NOT current) AS alumni,
                   (SELECT count(*) FROM {store.table('publications')}) AS publications,
                   count(portrait) + (SELECT count(*) FROM {store.table('assets')} WHERE {IMAGE_SQL}) AS images
            FROM (SELECT portrait, alumniSince IS NULL AS current
                  FROM {store.table('people')})""").fetchone())
        logs = store.read_audit(limit=5, connection=conn)
        for entry in logs['items']:
            target, _, label = entry['target'].partition('|')
            resource, _, ident = target.partition('/')
            if not label and resource in MODELS and ident:
                rows = store.read_rows(conn, resource, suffix='WHERE id=?', parameters=(ident,))
                if rows:
                    label = record_name(resource, rows[0])
            entry.update(actorLabel=names.get(entry['actor'], '系统维护'), targetLabel=label or names.get(target, ''))
    return {'counts': counts, 'recentActions': logs['items'], 'warnings': logs['warnings']}


# 文件名永不用于选择服务器目录。下载名由管理员确认，其他名称由服务端生成。
MIB = 1024 * 1024
TRASH_TTL = timedelta(days=30)
IMAGES = STATIC_SUFFIXES - {'.pdf'}
CONVERTER = Path(__file__).resolve().parents[1] / 'scripts' / 'convert_media.py'


def file_size(web, resource, row):
    """旧数据缺文件时仍能进入编辑页修正。外链不由后台发起请求。"""
    try:
        url = media_url(resource, row)
        relative = local_asset(url) if url else None
        return checked_file(web, relative).stat().st_size if relative else None
    except (ValueError, OSError):
        return None


def auto_name(data):
    """与管理页预览使用同一规则。标点分词，名称在文件系统限制以内。"""
    short = re.sub('[^A-Za-z0-9_-]', '', data['venueShortName'] or '') or data['type']
    words = re.findall('[A-Za-z0-9]+', data['title'])[:4] or ['Paper']
    return '_'.join([str(data['year']), short[:40], *words])[:180]


def pdf_fingerprint(data):
    """仅用于重复提示。qpdf 每次压缩可能重写交叉引用表的文件标识，不能直接比较压缩结果。"""
    # 只在 startxref 明确指向的 qpdf 交叉引用流字典内略过固定宽度的 /ID。
    # 不改动原件、签名或存档，备份完整性仍校验整个文件的 SHA256。
    trailer = re.search(rb'startxref\s+(\d{1,10})\s+%%EOF\s*$', data[-128:])
    if trailer:
        offset = int(trailer[1])
        header = data[offset:offset + 2048].split(b'\nstream', 1)[0]
        if re.match(rb'\d+ 0 obj\s*<< /Type /XRef\b', header):
            marker = re.search(rb'/ID \[<[a-f0-9]{32}><[a-f0-9]{32}>\]', header)
            if marker:
                digest = sha256(memoryview(data)[:offset + marker.start()])
                digest.update(memoryview(data)[offset + marker.end():])
                return len(data), digest.digest()
    return len(data), sha256(data).digest()


def paper_source(url):
    """只识别明确的 DOI 和 arXiv 标识，忽略跟踪参数及预印本版本，不访问外部网址。"""
    if not url:
        return ''
    match = re.fullmatch(r'https?://(?:dx\.)?doi\.org/(10\.\d{4,9}/[^?#\s]+)(?:[?#].*)?', url, re.I)
    if match:
        return match[1].casefold()
    match = re.fullmatch(r'https?://(?:www\.)?arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5})(?:v\d+)?(?:\.pdf)?(?:[?#].*)?', url, re.I)
    return match[1] if match else ''


def check_duplicate_pdf(web, papers, data, media):
    """用写事务中的最新论文复核。只读同大小的本地文件，标题或来源相同也需人工核对。"""
    def title_key(title):
        return ''.join(unicodedata.normalize('NFKC', title).casefold().split())

    title, source = title_key(data['title']), paper_source(data['sourceUrl'])
    fingerprints = media['fingerprints']
    sizes = {size for size, _ in fingerprints}
    candidate = None
    for paper in reversed(papers):
        if paper['id'] != data['id'] and not candidate:
            if source and paper_source(paper['sourceUrl']) == source:
                candidate = (paper, '来源编号相同')
            elif title_key(paper['title']) == title:
                candidate = (paper, '标题相同')
        if not paper['pdfPath']:
            continue
        try:
            relative = local_asset(paper['pdfPath'])
            if not relative:
                continue
            path = checked_file(web, relative)
            if path.stat().st_size not in sizes:
                continue
            with path.open('rb') as stream:
                fingerprint = pdf_fingerprint(stream.read(10 * MIB + 1))
        except (ValueError, OSError):
            # 历史记录可能正在补档。缺失的文件不参与字节比较，标题与来源仍有效。
            continue
        if fingerprint in fingerprints:
            candidate = (paper, '当前论文已使用相同的 PDF' if paper['id'] == data['id'] else 'PDF 内容相同')
            break
    if candidate:
        paper, reason = candidate
        label = paper['title'][:120] + ('…' if len(paper['title']) > 120 else '')
        deny(f'{reason}。已有论文《{label}》（{paper["year"]}）。本次尚未保存，请核对后决定是否继续。',
             409, code='pdf_duplicate')


def directory(root, *parts):
    """按层创建目录，避免跟随已有的符号链接。"""
    path = root
    for name in parts:
        if name in ('', '.', '..') or '/' in name or '\\' in name:
            raise StoreError
        child = path / name
        if not child.exists():
            child.mkdir(mode=0o700)
            sync_dir(path)
        if not stat.S_ISDIR(child.lstat().st_mode):
            raise StoreError
        path = child
    return path


def paper_target(web, data, manual):
    """锁内检查冲突；自动顺延，手动名称必须由管理员再次确认。"""
    stem = re.sub(r'\.pdf$', '', manual, flags=re.I) if manual else auto_name(data)
    if not re.fullmatch(r'[A-Za-z0-9_-][A-Za-z0-9_.-]{0,189}', stem) or '..' in stem or stem.endswith('.'):
        deny('文件名限 1–190 个英文字母、数字、下划线、连字符或点，不能以点开头或结尾',
             422, code='invalid_pdf_name', fields=[['pdfName']])
    folder = directory(web.parent, 'public', 'assets', 'papers', str(data['year']))
    name = stem + '.pdf'
    n = 0
    while os.path.lexists(folder / name):
        n += 1
        suffix = '_' + str(n)
        name = f'{stem[:190 - len(suffix)]}{suffix}.pdf'
    if n and manual:
        deny('当前文件名已被使用，请确认建议名称或自行修改', 409, code='pdf_name_taken',
             suggestion=name, fields=[['pdfName']])
    return (folder / name).relative_to(web).as_posix()


def convert(resource, media):
    """耗时操作在 SQLite 锁外执行，子进程不接收表单数据、密钥或原文件名。"""
    suffix = media['suffix']
    allowed = IMAGES if resource == 'people' else {'.pdf'} if resource == 'publications' else IMAGES | {'.pdf'}
    if suffix not in allowed:
        deny('请检查文件格式，图片支持 JPG、PNG、WebP、SVG，论文仅支持 PDF', 415, code='file_type')
    try:
        process = subprocess.run([sys.executable, '-I', '-B', str(CONVERTER), suffix,
                                  '1200' if resource == 'people' else '3200'],
                                 input=media.pop('raw'), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 timeout=15, env={'PATH': os.environ.get('PATH', os.defpath), 'LANG': 'C.UTF-8',
                                                  'RAYON_NUM_THREADS': '1', 'MALLOC_ARENA_MAX': '2'})
    except subprocess.TimeoutExpired:
        deny('文件处理超时，请缩小文件或简化内容', 422, code='conversion_timeout')
    if process.returncode == 3:
        deny('图片转换工具不可用，请联系管理员', 503, code='converter_unavailable')
    if process.returncode or not process.stdout:
        message = ('请使用完整、未加密且不含脚本和附件的 PDF' if suffix == '.pdf' else
                   '请检查图片格式、像素和内容，SVG 不能包含脚本或外部资源')
        deny(message, 422, code='invalid_file', fields=[['file']])
    media.update(content=process.stdout, suffix='.pdf' if suffix == '.pdf' else '.webp')


def safe_path(web, relative):
    """私有日志只保存后台生成的相对路径，恢复时再次限制路径和目录。"""
    if not MANAGED_PATH.fullmatch(relative) or local_asset('/' + relative) != relative:
        raise StoreError
    parts = relative.split('/')
    return directory(web.parent, 'public', *parts[:-1]) / parts[-1]


def local_references(state):
    """共享文件只有在最后一个本地引用移除时才进入回收站。"""
    return {ref for url in content_links(state) if (ref := local_asset(url))}


def history_ids(private, person):
    """只枚举本次创建的成员目录。姓名、历史文件名和浏览器提供的路径都不能决定归属。"""
    folder = private / 'portraits' / portrait_owner(person)
    if folder.parent.is_symlink() or folder.is_symlink():
        raise StoreError
    try:
        files = {p.name for p in folder.iterdir()}
    except FileNotFoundError:
        return []
    return [name[:32] for name in files if re.fullmatch(r'[0-9a-f]{32}\.json', name)
            and any(name[:32] + suffix in files for suffix in MEDIA_TYPES if suffix != '.pdf')]


def history_photo(private, person, ident, *, optional=False):
    """预览、选用和删除共用相同的成员归属及文件检查。"""
    if not person or not re.fullmatch('[0-9a-f]{32}', ident):
        deny('请选择该成员的历史照片', 422)
    name = f'portraits/{portrait_owner(person)}/{ident}'
    try:
        info = PortraitFile.model_validate(json_loads(read_file(checked_file(private, name + '.json'))))
        if info.id != ident:
            raise ValueError
        path = checked_file(private, name + info.suffix)
        check_local_media(private, name + info.suffix, pdf=False, source=path)
        return info, path
    except (ValueError, FileNotFoundError):
        if optional:
            return None  # 单张旧照失效不应阻止编辑成员，直接操作该照片仍会报错。
        deny('该成员的历史照片不存在或不可用，请重新选择', 404, code='portrait_missing')


def portrait_choices(private, person):
    choices = []
    for ident in history_ids(private, person):
        if photo := history_photo(private, person, ident, optional=True):
            info, _ = photo
            choices.append({'id': ident, 'at': info.at})
    return sorted(choices, key=lambda item: item['at'], reverse=True)


def keep_portrait(store, state, row, data, media):
    """换下站内个人照时留存原件。旧共用资源、外链和缺失的文件不能冒充本人历史。"""
    url = media_url('people', row)
    if not url or url == media_url('people', data):
        return
    relative = local_asset(url)
    if not relative or relative.startswith(('assets/groups/', 'assets/images/')):
        return
    if relative.startswith('assets/portraits/') and relative.count('/') > 2 and relative.split('/')[2] != row['id']:
        return
    if (any(local_asset(a['url']) == relative for a in state['assets']) or
            any(p is not row and p['portrait'] and local_asset(p['portrait']) == relative for p in state['people'])):
        return
    web = store.root / 'public'
    try:
        check_local_media(web, relative, pdf=False)
    except (ValueError, OSError):
        return  # 旧记录缺图时仍然允许补图。
    suffix = Path(relative).suffix.lower()
    entry = PortraitFile(id=uuid.uuid4().hex, at=now(), suffix=suffix)
    media.setdefault('history', {}).update(owner=portrait_owner(row), add=entry.model_dump(), source=relative)


def history_change(private, web, op):
    """只在审计确认提交后执行。目标硬链接和说明先落盘，再移除旧入口，重启可重复完成。"""
    change = op['history']
    owner = change['owner']
    if not re.fullmatch('[0-9a-f]{64}', owner):
        raise StoreError
    root = directory(private, 'portraits')
    if op.get('stash') or op.get('restoreRecord'):
        # 删除整名成员时一起移动历史目录，恢复时再移回，避免同 ID 的新成员接管。
        group = record_dir(private, op['stash'] or op['restoreRecord'])
        src, dst = root / owner, group / 'portraits'
        if op.get('restoreRecord'):
            src, dst = dst, src
        if os.path.lexists(src):
            if not stat.S_ISDIR(src.lstat().st_mode) or os.path.lexists(dst):
                raise StoreError
            src.rename(dst)
            sync_dir(src.parent)
            sync_dir(dst.parent)
        return
    folder = directory(root, owner)
    if change.get('add'):
        info = PortraitFile.model_validate(change['add'])
        dest = folder / (info.id + info.suffix)
        if not os.path.lexists(dest):
            source = trash_path(private, op['consume']) if op['consume'] else checked_file(web, change['source'])
            os.link(source, dest)
            sync_dir(folder)
        checked_file(folder, dest.name)
        atomic_json(folder / (info.id + '.json'), info.model_dump())
    if change.get('remove'):
        info = PortraitFile.model_validate(change['remove'])
        path = folder / (info.id + info.suffix)
        if change.get('trash'):
            dest = trash_path(private, change['trash'])
            if not os.path.lexists(dest):
                os.link(checked_file(folder, path.name), dest)
                sync_dir(dest.parent)
            atomic_json(dest.with_suffix('.json'), {
                'id': dest.name, 'name': change['name'] + info.suffix, 'size': dest.stat().st_size,
                'kind': 'portraits', 'personId': change['personId'], 'owner': owner, 'photo': info.model_dump(),
                'deletedAt': op['deletedAt'], 'deletedBy': op['deletedBy'], 'expiresAt': op['expiresAt']})
        (folder / (info.id + '.json')).unlink(missing_ok=True)
        path.unlink(missing_ok=True)
        sync_dir(folder)


def trash_path(private, ident):
    """只接受服务端生成的随机标识，禁止从请求传入文件系统路径。"""
    if not re.fullmatch('[0-9a-f]{32}', ident):
        deny('无效的回收站项目', 422)
    return directory(private, 'trash') / ident


def trash_info(private, ident):
    """读取可恢复的条目。即使每日清理尚未执行，过期文件也不能预览或恢复。"""
    base = trash_path(private, ident)
    if not base.with_suffix('.json').is_file() or not base.is_file() or base.is_symlink():
        deny('回收站文件已删除或已被恢复', 404)
    entry = json_loads(read_file(base.with_suffix('.json')))
    if datetime.fromisoformat(entry['expiresAt']) <= datetime.now(timezone.utc):
        deny('回收站文件已过期', 404)
    return entry


def drop_trash(private, ident):
    """只清理指定私有条目，不递归删除目录。"""
    base = trash_path(private, ident)
    base.unlink(missing_ok=True)
    base.with_suffix('.json').unlink(missing_ok=True)
    sync_dir(base.parent)


def managed_files(private):
    """只认后台上传登记。旧数据缺少登记时保护原有文件，不根据目录或扩展名推断归属。"""
    path = private / 'managed.json'
    return set(json_loads(read_file(path))) if path.exists() else set()


def record_name(resource, row):
    """只取简短显示名称，审计不保存正文、联系方式、文件路径或网址。"""
    if resource == 'people':
        return person_name(row)
    if resource == 'publications':
        return row['title']
    return asset_name(row)


def audit_target(resource, row):
    # ID 字符集不含竖线。旧记录没有分隔符，仍可按原 ID 查找。
    label = ' '.join(record_name(resource, row).split())[:120]
    return f'{resource}/{row["id"]}|{label}'


def record_dir(private, ident, *, staging=False):
    """仅接受回收站随机标识，不接受业务 ID 或文件路径。暂存目录在提交后才对列表可见。"""
    base = trash_path(private, ident)
    path = directory(base.parent, 'records') / (('.' if staging else '') + ident)
    if os.path.lexists(path) and not stat.S_ISDIR(path.lstat().st_mode):
        raise StoreError
    return path


def drop_record(path):
    """仅移除该快照的目录项。已恢复、共享或被另一份快照引用的文件不受影响。"""
    if not path.exists():
        return
    for child in path.iterdir():
        if child.name == 'portraits' and stat.S_ISDIR(child.lstat().st_mode):
            for photo in child.iterdir():
                photo.unlink()
            child.rmdir()
        elif child.name != 'summary.json':
            child.unlink()
    (path / 'summary.json').unlink(missing_ok=True)
    path.rmdir()
    sync_dir(path.parent)


def read_record(private, ident):
    path = record_dir(private, ident)
    if not (path / 'summary.json').is_file():
        deny('记录已恢复或不存在，请刷新回收站', 404, code='trash_missing')
    item = json_loads(read_file(path / 'summary.json'))
    if datetime.fromisoformat(item['expiresAt']) <= datetime.now(timezone.utc):
        deny('记录已过期，无法恢复', 404, code='trash_expired')
    snapshot = json_loads(read_file(path / 'record.json'))
    # 旧版删除的合照在查看和恢复时使用相同年月，原始回收记录保持不变。
    if item['kind'] == 'assets':
        normalize_stored_photo(snapshot['row'])
    return item, snapshot


def touch(row, actor):
    """解除或恢复关联同样是一次修改，让先前打开的编辑表单收到版本冲突。"""
    row.update(version=row['version'] + 1, updated=ChangeStamp(at=now(), by=actor).model_dump())


def signature(paper):
    """按顺序校验整组署名，避免按同名或已变动的位置误连。其他成员解除关联不改变署名。"""
    return sha256(json.dumps([a['name'] for a in paper['authors']], ensure_ascii=False).encode()).hexdigest()


def recycle_record(state, resource, row, actor, media):
    """仅修改事务内的副本。关联与内容一起提交，快照及硬链接在提交前落盘。"""
    snapshot = {'row': row, 'papers': [], 'people': {}}
    if resource == 'people':
        media['history'] = {'owner': portrait_owner(row)}
        for paper in state['publications']:
            slots = [i for i, author in enumerate(paper['authors']) if author['personId'] == row['id']]
            if slots:
                snapshot['papers'].append({'id': paper['id'], 'created': paper['created'],
                                           'title': paper['title'], 'slots': slots, 'signature': signature(paper)})
                for i in slots:
                    paper['authors'][i]['personId'] = None
                touch(paper, actor['id'])
    elif resource == 'publications':
        ids = {a['personId'] for a in row['authors']}
        snapshot['people'] = {p['id']: p['created'] for p in state['people'] if p['id'] in ids}
    state[resource].remove(row)
    media.update(stash=uuid.uuid4().hex, snapshot=snapshot, resource=resource, deletedBy=actor['displayName'])
    audit(state, actor['id'], 'content.deleted', audit_target(resource, row))


def stage_record(private, web, media, op):
    """先保护记录中所有受管附件，包括暂时仍共享的文件。硬链接不会复制文件内容。"""
    snapshot, resource = media['snapshot'], media['resource']
    row = snapshot['row']
    group = record_dir(private, op['stash'], staging=True)
    group.mkdir(mode=0o700)
    sync_dir(group.parent)
    refs = local_references({key: [row] if key == resource else [] for key in MODELS})
    snapshot['files'] = sorted(refs & managed_files(private))
    size = 0
    for i, relative in enumerate(snapshot['files']):
        source = checked_file(web, relative)
        os.link(source, group / str(i))
        size += source.stat().st_size
    if json_size(snapshot) > MAX_FILE:
        deny('关联信息超出可恢复容量，操作已取消', 409, code='storage_full')
    atomic_json(group / 'record.json', snapshot)
    category = resource
    if resource == 'assets':
        category = 'images' if is_image(row) else 'pdf' if row['metadata']['mimeType'] == 'application/pdf' else 'other'
    atomic_json(group / 'summary.json', {
        'id': op['stash'], 'kind': resource, 'category': category,
        'name': record_name(resource, row), 'size': size, 'deletedAt': op['deletedAt'],
        'deletedBy': op['deletedBy'], 'expiresAt': op['expiresAt'],
        'groupPhoto': resource == 'assets' and row['metadata']['purpose'] == 'group_photo'})


def restore_relations(state, snapshot, resource, actor, confirm):
    """同一个 ID 可能已被重新创建，必须同时核对原始创建标记。绝不覆盖新的署名。"""
    row = snapshot['row']
    if resource == 'publications':
        people = {p['id']: p['created'] for p in state['people']}
        for author in row['authors']:
            ident = author['personId']
            if ident and (ident not in people or people[ident] != snapshot['people'].get(ident)):
                author['personId'] = None
    elif resource == 'people':
        papers = {p['id']: p for p in state['publications']}
        conflicts = []
        for old in snapshot['papers']:
            paper = papers.get(old['id'])
            if not paper:
                continue
            if (paper['created'] != old['created'] or signature(paper) != old['signature']
                    or any(paper['authors'][i]['personId'] for i in old['slots'])):
                conflicts.append(paper['title'])
                continue
            for i in old['slots']:
                paper['authors'][i]['personId'] = row['id']
            touch(paper, actor)
        if conflicts and not confirm:
            deny(f'《{conflicts[0][:80]}》等 {len(conflicts)} 篇论文的署名或关联已改变。是否跳过这些关联，恢复其余资料？',
                 409, code='restore_authors_changed')


def restore_files(store, ident, snapshot, resource, pdf_name):
    """复用同一文件。重名时保留现有下载内容，论文的新名称需要管理员明确确认。"""
    web, private = store.root / 'public', store.admin_path.parent
    row = snapshot['row']
    group = record_dir(private, ident)
    links, replacements = {}, {}
    # 共享文件可能在记录移除后被改名。按同卷 inode 复用真实文件，不按文件名或标题猜测。
    managed = managed_files(private) if snapshot['files'] else set()
    by_inode = {}
    for name in sorted(managed):
        if name not in snapshot['files'] and MANAGED_PATH.fullmatch(name):
            try:
                by_inode[checked_file(web, name).stat().st_ino] = name
            except ValueError:
                continue  # 不相关的历史缺档由离线检查报告。
    for i, relative in enumerate(snapshot['files']):
        source = checked_file(group, str(i))
        target = safe_path(web, relative)
        occupied = os.path.lexists(target)
        if occupied and checked_file(web, relative).samefile(source):
            continue
        if shared := by_inode.get(source.stat().st_ino):
            replacements[relative] = shared
            continue
        if occupied:
            if resource == 'publications' and row['pdfPath'] and relative == local_asset(row['pdfPath']):
                name = paper_target(web, row, pdf_name or target.name)
            else:
                # 附带链接不占用论文主文件的命名选项，避免多个链接争用同一建议名。
                name = str(Path(relative).with_name(uuid.uuid4().hex + target.suffix))
            replacements[relative] = name
            relative = name
        links[relative] = i
    if replacements:
        # 只替换已确认的文件字段，不做全文替换，不触碰个人介绍或署名。
        fields = list(linked_assets(resource, row))
        url = media_url(resource, row)
        if url:
            fields.append(({'people': ['portrait'], 'assets': ['url'], 'publications': ['pdfPath']}[resource], url))
        for path, url in fields:
            if name := replacements.get(local_asset(url)):
                target = row
                for key in path[:-1]:
                    target = target[key]
                # 保留简历、论文链接中的查询参数和页码锚点。
                target[path[-1]] = urlsplit(url)._replace(path='/' + name).geturl()
    return links


def reconcile(store):
    """以同一 SQLite 事务写入的审计 ID 判定提交结果，崩溃后可重复完成或回滚。"""
    private, web = store.admin_path.parent, store.root / 'public'
    pending = directory(private, 'upload-journal') / 'pending.json'
    try:
        pending.lstat()
    except FileNotFoundError:
        # 首次写入暂存文件时磁盘已满，可能来不及写操作日志。
        (directory(private, 'upload-temp') / 'incoming').unlink(missing_ok=True)
        return
    op = json_loads(read_file(pending))
    with store.connection(content=False) as conn:
        committed = conn.execute('SELECT 1 FROM main.audit WHERE id=?', (op['event'],)).fetchone()
    temp = directory(private, 'upload-temp') / 'incoming'
    if 'homepage' in op:
        # 审计已提交才发布。重启时可能已完成替换，需核对文件再清理日志。
        if committed:
            if temp.exists():
                os.replace(temp, web / 'site.json')
            if file_hash(checked_file(web, 'site.json')) != op['homepage']:
                raise StoreError('网站配置校验失败')
            sync_dir(web)
            sync_dir(temp.parent)
        pending.unlink()
        sync_dir(pending.parent)
        temp.unlink(missing_ok=True)
        return
    new = safe_path(web, op['new']) if op['new'] else None
    stash, restore = op.get('stash'), op.get('restoreRecord')
    links = op.get('links', {})
    if committed:
        managed = managed_files(private)
        if stash:
            staged, final = record_dir(private, stash, staging=True), record_dir(private, stash)
            if staged.exists():
                staged.rename(final)
                sync_dir(final.parent)
            # 有完整的私有记录才可移除最后一个公开引用。
            checked_file(final, 'record.json')
            checked_file(final, 'summary.json')
        for relative in links:
            checked_file(web, relative)
            managed.add(relative)
        if new:
            checked_file(web, op['new'])
            managed.add(op['new'])
        if op.get('history'):
            history_change(private, web, op)
        for relative, ident in op['retire'].items():
            old, dest = safe_path(web, relative), trash_path(private, ident)
            # 先保留私有硬链接和元数据，再移除公开路径。中途重启会复用日志中的同一个回收站 ID。
            if stash or relative == (op.get('history') or {}).get('source'):
                # 整条记录已有私有副本，不能再产生一个可被单独消耗的文件条目。
                old.unlink(missing_ok=True)
                sync_dir(old.parent)
                managed.discard(relative)
                continue
            if relative.startswith('assets/portraits/') and not os.path.lexists(old) and not os.path.lexists(dest):
                # 旧照已缺失时允许补图，不能留下永远无法完成的回收操作。
                managed.discard(relative)
                continue
            if not dest.exists():
                checked_file(web, relative)
                os.link(old, dest)
                sync_dir(dest.parent)
            atomic_json(dest.with_suffix('.json'), {
                'id': ident, 'name': old.name, 'size': dest.stat().st_size,
                'kind': relative.split('/')[1],
                'expiresAt': op['expiresAt'], 'deletedAt': op.get('deletedAt'), 'deletedBy': op.get('deletedBy')})
            old.unlink(missing_ok=True)
            sync_dir(old.parent)
            managed.discard(relative)
        if op['consume']:
            drop_trash(private, op['consume'])
        atomic_json(private / 'managed.json', sorted(managed))
        if restore:
            drop_record(record_dir(private, restore))
    elif stash:
        drop_record(record_dir(private, stash, staging=True))
    elif restore:
        # 回滚只撤销本次创建、仍指向私有快照的硬链接，绝不按文件名删除同名内容。
        group = record_dir(private, restore)
        for relative, index in links.items():
            target = safe_path(web, relative)
            if target.exists() and target.samefile(checked_file(group, str(index))):
                target.unlink()
                sync_dir(target.parent)
    elif new and new.exists() and temp.exists() and new.samefile(temp):
        # 旧版可能已把提交凭据归档。此时优先保留仍被引用的文件，不推断旧文件可回收。
        live = local_references(store.read(tuple(MODELS)))
        if (web / 'site.json').exists():
            live.update(local_asset(url) for url in site_links(load_site(web)))
        if op['new'] not in live:
            new.unlink()
            sync_dir(new.parent)
    # 回滚靠暂存文件判断硬链接的归属，必须等日志删除并落盘后才能清理暂存文件。
    pending.unlink()
    sync_dir(pending.parent)
    temp.unlink(missing_ok=True)


@contextmanager
def media_lock(store, *, wait=False):
    """与每月备份共用文件锁；未决日志处理完之前不能开始下一次文件修改。"""
    private = store.admin_path.parent
    try:
        with exclusive_lock(private / 'backup.lock', create=True, wait=wait):
            reconcile(store)
            yield
    except BlockingIOError:
        deny('备份或文件操作正在进行，请稍后重试', 409, code='media_busy')


def homepage_site(web):
    try:
        site = load_site(web)
        return site, file_hash(checked_file(web, 'site.json'))
    except (ValueError, OSError):
        deny('无法读取网站配置，请联系管理员检查 site.json', 503)


@router.get('/homepage', response_model=HomepageView, summary='读取网站文字和预览图片')
def read_homepage(request: Request):
    store = request.app.state.store
    with media_lock(store):
        with store.connection() as conn:
            authorized_users(request, conn)
            members = store.read_rows(conn, 'people')
            papers = store.read_rows(conn, 'publications', suffix='ORDER BY rowid DESC')
            photos = store.read_rows(conn, 'assets', suffix="WHERE json_extract(metadata, '$.purpose')='group_photo' ORDER BY rowid")
        site, version = homepage_site(store.root / 'public')
        settings = site['siteSettings']
        data = {key: settings[key] for key in HomepageCopy.model_fields if key in settings}
        data.update(settings['homeText'])
        data.update(settings['pageText'])
        brands = {item['id']: item['url'] for item in site['assets']}
        # 预览只使用官网公开投影，编辑请求仍只接收文字。
        preview = SitePreview(
            site=site, photos={'assets': [data_only('assets', row) for row in photos]},
            people=[public.person_fields(PublicPerson, row) for row in sorted(members, key=person_sort_key)],
            publications=[public.page_fields(PublicPublication, row) for row in papers])
        photo = photos[0]['url'] if photos else None
        return HomepageView(version=version, data=HomepageCopy(**data), preview=preview,
                            logo=brands.get(settings['logoAssetId']),
                            wordmark=brands.get(settings['wordmarkAssetId']), photo=photo)


@router.put('/homepage', response_model=Ok, summary='保存并公开网站文字')
def save_homepage(request: Request, body: HomepageEdit):
    store = request.app.state.store
    private, web = store.admin_path.parent, store.root / 'public'

    def operation(state):
        actor, _ = request.app.state.security.actor(request, state)
        site, version = homepage_site(web)
        if version != body.version:
            deny('网站文字已被其他管理员修改，请保留输入并重新读取后核对', 409, code='version_conflict')
        settings = site['siteSettings']
        data = body.data.model_dump()
        settings['homeText'] = {key: data.pop(key) for key in HomeText.model_fields}
        settings['pageText'] = {key: data.pop(key) for key in PageText.model_fields}
        settings.update(data)
        try:
            check_site(web, site, {key: [] for key in MODELS})
        except (ValueError, OSError):
            deny('网站配置超出容量限制或关联文件不可用', 422)
        raw = json.dumps(site, ensure_ascii=False).encode()
        temp = directory(private, 'upload-temp') / 'incoming'
        write_new(temp, raw, mode=0o644)
        sync_dir(temp.parent)
        audit(state, actor['id'], 'homepage.updated', '网站文字')
        atomic_json(directory(private, 'upload-journal') / 'pending.json',
                    {'event': state['audit'][-1]['id'], 'homepage': sha256(raw).hexdigest()})

    with media_lock(store):
        try:
            store.change(operation, resources=('users',))
        finally:
            reconcile(store)
    return {'ok': True}


def maintain_media(store):
    """启动及每日执行。仅清理本服务的临时文件及已过期的回收站项目。"""
    private = store.admin_path.parent
    with media_lock(store, wait=True):
        for item in directory(private, 'trash').glob('*.json'):
            entry = json_loads(read_file(item))
            if datetime.fromisoformat(entry['expiresAt']) <= datetime.now(timezone.utc):
                drop_trash(private, item.stem)
        for folder in directory(private, 'trash', 'records').iterdir():
            if not re.fullmatch('[0-9a-f]{32}', folder.name):
                continue
            path = record_dir(private, folder.name)
            meta = path / 'summary.json'
            if not meta.exists() or datetime.fromisoformat(json_loads(read_file(meta))['expiresAt']) <= datetime.now(timezone.utc):
                drop_record(path)


def assign_file(store, resource, data, old, media):
    """在最新版本上决定文件去向。恢复和改名使用已验证的本地文件，无须重复上传。"""
    web, private = store.root / 'public', store.admin_path.parent
    if 'pdfName' in media and resource != 'publications':
        deny('只有论文可以指定 PDF 文件名', 422)
    if 'restoreId' in media and resource == 'people':
        # 成员的 restoreId 只在本人历史目录查找，不接受通用回收站或资产 ID。
        info, path = history_photo(private, old, media.pop('restoreId'))
        media.update(source=path, suffix=info.suffix,
                     history={'owner': portrait_owner(old), 'remove': info.model_dump()})
    elif 'restoreId' in media:
        entry = trash_info(private, media['restoreId'])
        suffix = Path(entry['name']).suffix
        if entry['kind'] == 'portraits' or (resource == 'publications' and suffix != '.pdf'):
            deny('恢复项目与所选内容类型不匹配', 422)
        media.update(source=trash_path(private, entry['id']), suffix=suffix)
    elif 'pdfName' in media and 'content' not in media:
        if not old or not old['pdfPath']:
            deny('请先选择 PDF', 422)
        media.update(source=checked_file(web, local_asset(old['pdfPath'])), suffix='.pdf')
    if not media:
        return
    pdf = media['suffix'] == '.pdf'
    if resource == 'publications':
        relative = paper_target(web, data, media.get('pdfName'))
        data['pdfPath'] = '/' + relative
    else:
        group = resource == 'assets' and data['metadata']['purpose'] == 'group_photo'
        if pdf and group:
            deny('首页合照只能使用图片', 422)
        folder = ('portraits/' + data['id'] if resource == 'people' else 'groups' if group else 'documents' if pdf else 'images')
        relative = 'assets/' + folder + '/' + uuid.uuid4().hex + media['suffix']
        if resource == 'people':
            data['portrait'] = '/' + relative
        else:
            data['url'] = '/' + relative
            data['metadata']['mimeType'] = MEDIA_TYPES[media['suffix']]
    media['new'] = relative


def stage_files(store, before, state, media):
    """先验证所有新引用，再写私有意图日志及不可覆盖的新文件，最后由 Store 提交 SQLite。"""
    private, web = store.admin_path.parent, store.root / 'public'
    was, live = local_references(before), local_references(state)
    new = media.get('new')
    links = media.get('links', {})
    for name in live - was - {new} - links.keys():
        try:
            if Path(name).suffix.lower() not in STATIC_SUFFIXES:
                raise ValueError
            checked_file(web, name)
        except (ValueError, OSError):
            deny('引用的文件不存在，请重新选择文件', 422, code='file_missing')
    # 先排除其他记录仍引用的文件，再核对独立于 SQLite 的站点配置，防止误删共用图片。
    retire = (was - live) & managed_files(private)
    if retire and (web / 'site.json').exists():
        retire.difference_update(local_asset(url) for url in site_links(load_site(web)))
    history = media.get('history', {})
    if not new and not retire and not media.get('stash') and not media.get('restoreRecord') and not history:
        return
    temp = directory(private, 'upload-temp') / 'incoming'
    if new:
        target = safe_path(web, new)
    # 空卷也允许恢复纯文字成员。只有确实需要移回历史文件才扫描静态目录。
    returning_history = (history and media.get('restoreRecord') and
                         os.path.lexists(record_dir(private, media['restoreRecord']) / 'portraits'))
    if new or links or history.get('add') or returning_history:
        inventory = static_files(web, include_site=(web / 'site.json').exists())
        # 当前照片和历史照片共用备份限额。切换时扣除移出的历史图片及说明，再计入新文件。
        retained = [p for p, name in inventory if name not in retire]
        removed = history.get('remove', {}).get('id')
        retained.extend(p for p, _ in portrait_files(private)
                        if not (p.parent.name == history.get('owner') and p.stem == removed))
        size = sum(p.stat().st_size for p in retained)
        count = len(retained) + len(links) + bool(new)
        incoming = 0
        if links:
            group = record_dir(private, media['restoreRecord'])
            incoming = sum(checked_file(group, str(i)).stat().st_size for i in links.values())
        elif new:
            incoming = len(media['content']) if 'content' in media else media['source'].stat().st_size
        if history.get('add'):
            source = (trash_path(private, media['restoreId']) if 'restoreId' in media
                      else checked_file(web, history['source']))
            incoming += source.stat().st_size + len(json.dumps(history['add'], ensure_ascii=False).encode())
            count += 2
        if history and media.get('restoreRecord'):
            folder = record_dir(private, media['restoreRecord']) / 'portraits'
            if folder.is_symlink() or os.path.lexists(private / 'portraits' / history['owner']):
                deny('历史照片目录冲突，无法恢复', 409)
            if folder.exists():
                for photo in folder.iterdir():
                    incoming += checked_file(folder, photo.name).stat().st_size
                    count += 1
        if (size + incoming > MAX_STATIC_TOTAL or count > MAX_STATIC_FILES or
                shutil.disk_usage(private).free < size + 2 * incoming + 256 * MIB):
            deny('存储或备份空间不足，请联系管理员清理磁盘', 409, code='storage_full')
    if new:
        temp.unlink(missing_ok=True)
        if 'content' in media:
            write_new(temp, media['content'])
        else:
            os.link(media['source'], temp)
        sync_dir(temp.parent)
    # 文件系统与 SQLite 无法一起提交。先持久化操作意图，审计 ID 随业务写入成功才可查到。
    op = {'event': state['audit'][-1]['id'], 'new': new, 'consume': media.get('restoreId'), 'history': history,
          'stash': media.get('stash'), 'restoreRecord': media.get('restoreRecord'), 'links': links,
          'deletedAt': state['audit'][-1]['at'], 'deletedBy': media.get('deletedBy'),
          'retire': {name: uuid.uuid4().hex for name in retire},
          'expiresAt': (datetime.now(timezone.utc) + TRASH_TTL).isoformat()}
    atomic_json(directory(private, 'upload-journal') / 'pending.json', op)
    if op['stash']:
        stage_record(private, web, media, op)
    if op['restoreRecord']:
        for name, index in links.items():
            target = safe_path(web, name)
            os.link(checked_file(group, str(index)), target)
            sync_dir(target.parent)
        try:
            check_media(web, media['resource'], media['record'])
        except (ValueError, OSError):
            deny('原附件缺失或类型不匹配，已取消恢复', 409, code='file_missing')
    if new:
        os.link(temp, target)
        sync_dir(target.parent)


def validate_input(resource, data):
    """模型验证身份和年月后，继续检查仅由空白组成的必填项。"""
    field = blank_content_field(resource, data)
    if field:
        code, message = {'links': ('link_label', '请填写链接名称'),
                         'authors': ('author_required', '请填写作者署名')}.get(field, ('required', '请填写必填项'))
        deny(message, 422, code=code, fields=[[field]])


def link_papers(state, person, links, actor):
    """先在写锁内核对整批，再修改作者。任何冲突都不能留下新成员、照片或成功审计。"""
    if len({link.id for link in links}) != len(links):
        deny('每篇论文只能选择一个署名', 422, code='invalid_fields', fields=[['paperLinks']])
    papers = {p['id']: p for p in state['publications']}
    known = known_bylines(state['people'], papers.values())
    allowed = byline_keys(person, initials=True)
    conflicts = []
    for i, link in enumerate(links):
        paper = papers.get(link.id)
        if not paper:
            reason = 'missing'
        elif link.index >= len(paper['authors']) or link.version > paper['version']:
            reason = 'changed'
        elif paper['authors'][link.index]['personId']:
            reason = 'occupied'
        else:
            # 允许标签、会议信息、PDF 在预览后更新。从最新行改一个位置，不回写旧论文。
            slots = byline_slots(paper, known, link.version)
            if any(s['index'] == link.index and s['proof'] == link.proof
                   and name_key(s['name']) in allowed for s in slots):
                continue
            reason = 'changed'
        conflicts.append(['paperLinks', i, reason])
    if conflicts:
        deny('论文署名或关联已变更，本次未保存，请核对后再保存', 409,
             code='paper_link_conflict', fields=conflicts)
    for link in links:
        paper = papers[link.id]
        paper['authors'][link.index]['personId'] = person['id']
        touch(paper, actor)
        audit(state, actor, 'content.updated', audit_target('publications', paper))


def save_content(request, resource, body, record_id=None, delete_version=None):
    """新增、修改、删除走同一提交路径，防止绕过权限、版本检查和文件回收。"""
    store = request.app.state.store
    media = getattr(request.state, 'media', {})
    model = MODELS[resource]
    if isinstance(body, CreateContent) and 'paperLinks' in body.model_fields_set and resource != 'people':
        deny('只有新增成员可关联旧论文', 422, code='invalid_fields', fields=[['paperLinks']])
    # JSON 和上传表单共用路由。先核对资源，避免用其他表的合法数据触发转换或写交易。
    if body and isinstance(body.data, RemovePortrait):
        if resource != 'people' or not record_id or media:
            deny('只能单独删除该成员的历史照片', 422, code='invalid_fields', fields=[['body', 'data', 'removePortraitId']])
    elif body and not isinstance(body.data, model):
        deny('提交的字段与所选内容类型不符', 422, code='invalid_fields', fields=[['body', 'data']])
    if 'raw' in media:
        # 转换耗时且不依赖数据库，放在写锁外。期间账号可能被停用，记录也可能已被他人修改。
        check_pdf = resource == 'publications' and not media.get('confirmDuplicate')
        if check_pdf:
            original = pdf_fingerprint(media['raw'])
        convert(resource, media)
        if check_pdf:
            # 兼容未压缩的初始化文件和后台已压缩的论文，不额外保存上传原件或指纹。
            media['fingerprints'] = {original, pdf_fingerprint(media['content'])}

    def operation(state):
        actor, _ = request.app.state.security.actor(request, state)
        row = find(state, resource, record_id)
        if record_id:
            if row is None:
                deny('记录已被删除，请刷新后重试', 404)
            if (delete_version or body.version) != row['version']:
                deny('其他管理员已修改此内容。请保留输入，重新打开最新记录后核对', 409, code='version_conflict')
        if delete_version:
            recycle_record(state, resource, row, actor, media)
            return {'ok': True}
        if isinstance(body.data, RemovePortrait):
            info, _ = history_photo(store.admin_path.parent, row, body.data.removePortraitId)
            media.update(deletedBy=actor['displayName'], history={
                'owner': portrait_owner(row), 'personId': row['id'], 'name': person_name(row) + ' · 历史照片',
                'remove': info.model_dump(), 'trash': uuid.uuid4().hex})
            touch(row, actor['id'])
            audit(state, actor['id'], 'portrait.deleted', audit_target(resource, row))
            return envelope(resource, row, publication_index(state['publications']))
        data = body.data.model_dump()
        if row and data['id'] != record_id:
            deny('不能修改记录标识', 400)
        if not row and find(state, resource, data['id']):
            deny('该记录已存在，请刷新确认上次保存结果', 409, code='record_exists')
        validate_input(resource, data)
        if not record_id and resource == 'people' and body.paperLinks:
            # 文件日志使用最后一条成员审计。论文审计先加入同一事务，失败时一并回滚。
            link_papers(state, data, body.paperLinks, actor['id'])
        assign_file(store, resource, data, row, media)
        data = model.model_validate(data).model_dump()
        # 同一路径可能已经被其他记录使用，不能仅靠全库引用集合的差集判断用途。
        try:
            check_media(store.root / 'public', resource, data, source=media.get('source', media.get('content')))
        except MediaFileError as exc:
            if exc.field:
                deny(str(exc), 422, code=exc.code, fields=[exc.field])
            field = {'people': 'portrait', 'assets': 'url', 'publications': 'pdfPath'}[resource]
            deny('文件类型与用途不符，请为图片选择图片文件，为论文选择 PDF', 422, code='file_type', fields=[[field]])
        except (ValueError, OSError):
            deny('引用的文件不存在或不可读，请重新选择文件', 422, code='file_missing')
        if resource == 'people':
            url = media_url(resource, data)
            if url and not media.get('new') and url != media_url(resource, row):
                deny('请上传个人照片或选择该成员的历史照片', 422, code='portrait_owner', fields=[['portrait']])
            keep_portrait(store, state, row, data, media)
        elif resource == 'assets' and data['url'] != media_url(resource, row):
            relative = local_asset(data['url'])
            if relative and (relative.startswith(('assets/portraits/', 'assets/people/')) or
                             any(p['portrait'] and local_asset(p['portrait']) == relative for p in state['people'])):
                deny('成员照片不能作为共用资产', 422, code='portrait_owner')
        if 'fingerprints' in media:
            check_duplicate_pdf(store.root / 'public', state['publications'], data, media)
        if row:
            if not media and data == data_only(resource, row):
                return envelope(resource, row, publication_index(state['publications']))
            row.update(data)
            touch(row, actor['id'])
        else:
            row = {**data, **new_metadata(actor['id'])}
            state[resource].append(row)
        media['deletedBy'] = actor['displayName']
        action = ('portrait.selected' if media.get('history', {}).get('remove') else
                  'file.restored' if 'restoreId' in media else
                  'file.renamed' if 'pdfName' in media and 'content' not in media else
                  'content.updated' if record_id else 'content.created')
        audit(state, actor['id'], action, audit_target(resource, row))
        return envelope(resource, row, publication_index(state['publications']))

    return commit_content(store, operation, media)


def commit_content(store, operation, media):
    """保持与备份互斥，直到数据库提交或回滚后的文件整理也已完成。"""
    with media_lock(store):
        try:
            return store.change(operation, before_commit=lambda before, after: stage_files(store, before, after, media))
        finally:
            reconcile(store)


def content_response(request, response, resource, body, record_id=None):
    """文件大小放在响应头，不改变已有 JSON 包装。"""
    result = save_content(request, resource, body, record_id)
    size = file_size(request.app.state.store.root / 'public', resource, result['data'])
    if size is not None:
        response.headers['X-File-Size'] = str(size)
    return result


@router.post('/content/{resource}', status_code=201, response_model=ContentRecord)
def create(resource: Resource, body: CreateContent, request: Request, response: Response):
    """新增内容，可同时上传文件或使用回收站项目。"""
    return content_response(request, response, resource, body)


@router.put('/content/{resource}/{record_id}', response_model=ContentRecord)
def update(resource: Resource, record_id: Id, body: Edit, request: Request, response: Response):
    """按版本修改，编辑论文不会改变入库顺序。"""
    return content_response(request, response, resource, body, record_id)


@router.delete('/content/{resource}/{record_id}', response_model=Ok)
def delete(resource: Resource, record_id: Id, request: Request, version: int = Query(ge=1)):
    """记录和受管附件保留 30 天。移除成员只解除关联，论文署名和顺序不变。"""
    return save_content(request, resource, None, record_id, version)


TrashCategory = Literal['people', 'publications', 'images', 'pdf', 'other']


class TrashItem(Model):
    id: Id
    kind: Literal['portraits', 'images', 'groups', 'papers', 'documents', 'people', 'publications', 'assets']
    category: TrashCategory
    name: str
    size: int
    expiresAt: str
    deletedAt: str
    deletedBy: str | None
    groupPhoto: bool = False
    recoverable: bool = True
    data: ContentData | None = None
    relatedPapers: list[str] | None = None
    attachment: Literal['image', 'pdf'] | None = None


class TrashPage(Items[TrashItem]):
    total: int
    offset: int


def active_trash(private):
    """列表只读取小摘要。旧版文件按到期时间反推移除时间，操作者未知时不猜测。"""
    stamp = datetime.now(timezone.utc)
    root = directory(private, 'trash')
    for folder in directory(root, 'records').iterdir():
        if not re.fullmatch('[0-9a-f]{32}', folder.name):
            continue
        try:
            path = record_dir(private, folder.name)
            item = json_loads(read_file(path / 'summary.json'))
            if datetime.fromisoformat(item['expiresAt']) > stamp:
                yield item
        except FileNotFoundError:
            continue  # 并发恢复已消费条目
    for meta in root.glob('*.json'):
        try:
            item = json_loads(read_file(meta))
            expires = datetime.fromisoformat(item['expiresAt'])
            path = meta.with_suffix('')
            if expires > stamp and path.is_file() and not path.is_symlink():
                # 历史照片的归属和原始说明只用于恢复，不返回给列表。
                summary = {k: item[k] for k in ('id', 'kind', 'name', 'size', 'expiresAt')}
                if item['kind'] == 'portraits' and not item.get('photo'):
                    summary['recoverable'] = False  # 旧版回收站未记录成员归属，不允许任意指定恢复目标。
                yield dict(summary, category='pdf' if item['name'].lower().endswith('.pdf') else 'images',
                           deletedAt=item.get('deletedAt') or (expires - TRASH_TTL).isoformat(),
                           deletedBy=item.get('deletedBy'))
        except FileNotFoundError:
            continue


@router.get('/trash', response_model=TrashPage, response_model_exclude_unset=True)
def list_trash(request: Request, offset: int = Query(default=0, ge=0), limit: int = Query(default=25, ge=1, le=100),
               category: TrashCategory | None = None, q: str = Query(default='', max_length=200),
               order: Literal['desc', 'asc'] = 'desc', id: Id | None = None):
    """按删除时间分页。指定记录回收 ID 时才读取完整业务内容，不泄露文件系统路径或内部版本。"""
    store = request.app.state.store
    request.app.state.security.actor(request, store.read(('users',)))
    private = store.admin_path.parent
    if id:
        with media_lock(store):
            item, snapshot = read_record(private, id)
            item['data'] = data_only(item['kind'], snapshot['row'])
            url = media_url(item['kind'], snapshot['row'])
            if url and (relative := local_asset(url)) in snapshot['files']:
                item['attachment'] = 'pdf' if relative.endswith('.pdf') else 'image'
            item['relatedPapers'] = [p['title'] for p in snapshot['papers']]
            return {'items': [item], 'total': 1, 'offset': 0}
    term = q.strip().casefold()
    items = [item for item in active_trash(private) if (not category or item['category'] == category)
             and term in item['name'].casefold()]
    items.sort(key=lambda item: (item['deletedAt'], item['id']), reverse=order == 'desc')
    return {'items': items[offset:offset + limit], 'total': len(items), 'offset': offset}


class RestoreOptions(Model):
    confirm: bool = Field(default=False, description='仅跳过已变化的作者关联，不覆盖现有署名')
    pdfName: str | None = Field(default=None, min_length=1, max_length=194)


@router.post('/trash/{id}/restore', response_model=Ok)
def restore_record(id: Id, request: Request, body: RestoreOptions = RestoreOptions()):
    """恢复一条记录及其附件。重新检查权限、身份、有效期和文件冲突，不覆盖已存在的记录。"""
    store = request.app.state.store
    media = {}

    def operation(state):
        actor, _ = request.app.state.security.actor(request, state)
        private = store.admin_path.parent
        path = trash_path(private, id)
        if path.with_suffix('.json').exists():
            entry = trash_info(private, id)
            if entry['kind'] != 'portraits' or not entry.get('photo') or body.pdfName or body.confirm:
                deny('此文件没有可核实的原成员照片记录', 422)
            person = find(state, 'people', entry['personId'])
            if not person or portrait_owner(person) != entry['owner']:
                deny('请先恢复原成员，不能将照片交给其他成员', 409, code='portrait_owner')
            info = PortraitFile.model_validate(entry['photo'])
            if info.id in history_ids(private, person):
                deny('这张照片已在历史中', 409)
            check_local_media(private, info.id + info.suffix, pdf=False, source=path)
            # 仅恢复到本人的历史列表，当前官网照片保持不变。
            media.update(restoreId=id, history={'owner': entry['owner'], 'add': info.model_dump()})
            touch(person, actor['id'])
            audit(state, actor['id'], 'portrait.restored', audit_target('people', person))
            return {'ok': True}
        media['restoreRecord'] = id
        item, snapshot = read_record(private, id)
        resource, row = item['kind'], snapshot['row']
        # 恢复前按现行写入规则重新校验，日期失效时不移动任何附件。
        data = MODELS[resource].model_validate(data_only(resource, row)).model_dump()
        validate_input(resource, data)
        row.update(data)
        if find(state, resource, row['id']):
            deny('已存在相同标识的记录，不能覆盖。请先核对现有资料。', 409, code='record_exists')
        restore_relations(state, snapshot, resource, actor['id'], body.confirm)
        links = restore_files(store, id, snapshot, resource, body.pdfName)
        if resource == 'people':
            media['history'] = {'owner': portrait_owner(row)}
        media.update(links=links, record=row, resource=resource)
        touch(row, actor['id'])
        state[resource].append(row)
        audit(state, actor['id'], 'content.restored', audit_target(resource, row))
        return {'ok': True}

    return commit_content(store, operation, media)


@router.get('/media/{kind}/{id}', response_class=Response, responses={200: {
    'description': '管理员图片预览或 PDF 下载，不跟随外部链接',
    'content': {mime: {'schema': {'type': 'string', 'format': 'binary'}} for mime in
                ('image/jpeg', 'image/png', 'image/webp', 'image/svg+xml', 'application/pdf')}}})
def media_file(kind: Literal['people', 'publications', 'assets', 'trash'], id: Id, request: Request,
               portraitId: PortraitId | None = None):
    """按记录 ID 查文件，浏览器不能提交任意路径。PDF 及旧 SVG 不作为页面文档打开。"""
    store = request.app.state.store
    state = store.read(('users',) if kind == 'trash' else ('users', kind), record_id=id)
    request.app.state.security.actor(request, state)
    if portraitId is not None:
        if kind != 'people':
            deny('历史照片只能按成员预览', 422)
        _, path = history_photo(store.admin_path.parent, find(state, 'people', id), portraitId)
        name = path.name
    elif kind == 'trash':
        private = store.admin_path.parent
        folder = record_dir(private, id)
        if folder.is_dir():
            # 只允许读取快照中原有的主附件，不以可能已被重用的公开 URL 代替。
            item, snapshot = read_record(private, id)
            url = media_url(item['kind'], snapshot['row'])
            relative = local_asset(url) if url else None
            if relative not in snapshot['files']:
                deny('没有可预览的受管附件', 404)
            path = checked_file(folder, str(snapshot['files'].index(relative)))
            name = Path(relative).name
        else:
            path = trash_path(private, id)
            name = trash_info(private, id)['name']
    else:
        url = media_url(kind, find(state, kind, id))
        ref = local_asset(url) if url else None
        if not ref:
            deny('没有本地文件', 404)
        try:
            path = checked_file(store.root / 'public', ref)
        except ValueError:
            deny('未找到文件', 404)
        name = path.name
    mime = MEDIA_TYPES.get(Path(name).suffix.lower())
    if mime is None:
        deny('不支持此文件类型', 415)
    return FileResponse(path, media_type=mime, filename=name,
                        content_disposition_type='attachment' if mime in ('application/pdf', 'image/svg+xml') else 'inline')
