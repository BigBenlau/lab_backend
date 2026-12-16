"""管理内容与关联文件。

save_content 在写锁内复核权限和业务规则，stage_files 在提交前记录文件操作。
reconcile 用审计记录判断数据库是否已提交，正常退出和崩溃重启共用同一恢复流程。
"""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from functools import cache
from hashlib import sha256
from pathlib import Path
from typing import Literal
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
from pydantic import Field
from .store import StoreError, exclusive_lock, json_loads, read_file, sync_dir, write_new
from .cli import atomic_json
from scripts.maintenance import (checked_file, local_asset, load_site, site_links, content_links,
                                 media_url, check_media, MediaFileError, MEDIA_TYPES,
                                 static_files, MAX_STATIC_TOTAL, MAX_STATIC_FILES, STATIC_SUFFIXES, MANAGED_PATH)
from .models import (Asset, ChangeStamp, Id, Items, Model, MODELS, MEMBER_ROLES, Ok, Person, Publication,
                     PersonView, blank_content_field, data_only, now, new_metadata, person_name, person_view, publication_index)
from .auth import audit, deny

router = APIRouter(prefix='/api/v1/admin', tags=['content'])


Resource = Literal['assets', 'people', 'publications']
ContentData = Asset | Person | Publication


class CreateContent(Model):
    """聯集列出三類資料形狀；路由仍須驗證 data 與 resource 相符。"""
    data: ContentData
    version: None = None


class Edit(CreateContent):
    """PUT 必須提供正整數版本；缺少版本是 422，過期版本才是 409。"""
    version: int = Field(ge=1)


class ContentRecord(Model):
    data: Asset | PersonView | Publication
    version: int = Field(ge=1)
    created: ChangeStamp
    updated: ChangeStamp


class ListedRecord(ContentRecord):
    fileSize: int | None = None


class Reference(Model):
    id: Id
    label: str


class References(Model):
    people: list[Reference]
    publications: list[Reference]
    assets: list[Reference]


def envelope(resource, row, index):
    """將業務內容和編輯版本分開，供後台偵測並行更新。"""
    return {'data': person_view(row, index) if resource == 'people' else data_only(resource, row),
            'version': row['_version'], 'created': row['created'], 'updated': row['updated']}


def find(state, resource, record_id):
    """依穩定 ID 尋找記錄。"""
    return next((r for r in state[resource] if r['id'] == record_id), None)


@router.get('/schema', response_model=dict[Resource, dict])
def schema(request: Request):
    """管理員取得表單規格；不回傳內容或帳戶資料。"""
    state = request.app.state.store.read(('users',))
    request.app.state.security.actor(request, state)
    return content_schema()


@cache
def content_schema():
    """僅重用固定模型規格，這不是業務內容快取。"""
    models = {key: model.model_json_schema() for key, model in MODELS.items()}
    models['people']['$defs']['Membership']['properties']['role']['enum'] = list(MEMBER_ROLES)
    return models


@router.get('/references', response_model=References)
def reference_options(request: Request):
    """提供管理員關聯選項，儲存時仍由後端驗證對象存在。"""
    state = request.app.state.store.read()
    request.app.state.security.actor(request, state)
    # actor() 統一要求有效 admin；選項只是輔助，不能取代提交時的關聯驗證。
    return {key: [{'id': r['id'], 'label': person_name(r) if key == 'people' else r.get('title') or r.get('metadata', {}).get('alt') or r['id']}
                  for r in state[key]]
            for key in ('people', 'publications', 'assets')}


@router.get('/content/{resource}', response_model=Items[ListedRecord])
def list_content(resource: Resource, request: Request):
    """取得指定類型的內容及管理版本，只供管理員使用。"""
    # 管理成員表單會顯示反查論文，與成員放在同一快照讀取；其他資源不附帶載入。
    resources = ('users', 'people', 'publications') if resource == 'people' else ('users', resource)
    state = request.app.state.store.read(resources)
    request.app.state.security.actor(request, state)
    index = publication_index(state.get('publications', []))
    rows = reversed(state[resource]) if resource == 'publications' else state[resource]
    web = request.app.state.store.root / 'public'
    return {'items': [dict(envelope(resource, row, index), fileSize=file_size(web, resource, row)) for row in rows]}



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
    short = re.sub('[^A-Za-z0-9_-]', '', data['venue']['shortName']) or data['type']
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
    new = safe_path(web, op['new']) if op['new'] else None
    temp = directory(private, 'upload-temp') / 'incoming'
    if committed:
        managed = managed_files(private)
        if new:
            checked_file(web, op['new'])
            managed.add(op['new'])
        for relative, ident in op['retire'].items():
            old, dest = safe_path(web, relative), trash_path(private, ident)
            # 先保留私有硬链接和元数据，再移除公开路径。中途重启会复用日志中的同一个回收站 ID。
            if not dest.exists():
                checked_file(web, relative)
                os.link(old, dest)
                sync_dir(dest.parent)
            atomic_json(dest.with_suffix('.json'), {
                'id': ident, 'name': old.name, 'size': dest.stat().st_size,
                'kind': old.parts[-3] if old.suffix == '.pdf' and old.parent.name.isdigit() else old.parent.name,
                'expiresAt': op['expiresAt']})
            old.unlink(missing_ok=True)
            sync_dir(old.parent)
            managed.discard(relative)
        if op['consume']:
            drop_trash(private, op['consume'])
        atomic_json(private / 'managed.json', sorted(managed))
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


def maintain_media(store):
    """启动及每日执行。仅清理本服务的临时文件及已过期的回收站项目。"""
    private = store.admin_path.parent
    with media_lock(store, wait=True):
        for item in directory(private, 'trash').glob('*.json'):
            entry = json_loads(read_file(item))
            if datetime.fromisoformat(entry['expiresAt']) <= datetime.now(timezone.utc):
                drop_trash(private, item.stem)


def assign_file(store, resource, data, old, media):
    """在最新版本上决定文件去向。恢复和改名使用已验证的本地文件，无须重复上传。"""
    web, private = store.root / 'public', store.admin_path.parent
    if 'pdfName' in media and resource != 'publications':
        deny('只有论文可以指定 PDF 文件名', 422)
    if 'restoreId' in media:
        entry = trash_info(private, media['restoreId'])
        suffix = Path(entry['name']).suffix
        if (resource == 'people' and suffix != '.webp') or (resource == 'publications' and suffix != '.pdf'):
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
        folder = ('portraits' if resource == 'people' else 'groups' if group else 'documents' if pdf else 'images')
        relative = 'assets/' + folder + '/' + uuid.uuid4().hex + media['suffix']
        if resource == 'people' and not data['portrait']:
            data['portrait'] = {'metadata': {}}
        target = data['portrait'] if resource == 'people' else data
        target['url'] = '/' + relative
        target['metadata']['mimeType'] = 'application/pdf' if pdf else 'image/webp'
    media['new'] = relative


def stage_files(store, before, state, media):
    """先验证所有新引用，再写私有意图日志及不可覆盖的新文件，最后由 Store 提交 SQLite。"""
    private, web = store.admin_path.parent, store.root / 'public'
    was, live = local_references(before), local_references(state)
    new = media.get('new')
    for name in live - was - {new}:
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
    if not new and not retire:
        return
    temp = directory(private, 'upload-temp') / 'incoming'
    if new:
        target = safe_path(web, new)
        inventory = static_files(web, include_site=(web / 'site.json').exists())
        # 替换和改名时，旧文件不再占下一版公开备份的份额。仍预留暂存和备份空间。
        retained = [p for p, name in inventory if name not in retire]
        size = sum(p.stat().st_size for p in retained)
        incoming = len(media['content']) if 'content' in media else media['source'].stat().st_size
        if (size + incoming > MAX_STATIC_TOTAL or len(retained) >= MAX_STATIC_FILES or
                shutil.disk_usage(private).free < size + 2 * incoming + 256 * MIB):
            deny('存储或备份空间不足，请联系管理员清理磁盘', 409, code='storage_full')
        temp.unlink(missing_ok=True)
        if 'content' in media:
            write_new(temp, media['content'])
        else:
            os.link(media['source'], temp)
        sync_dir(temp.parent)
    # 文件系统与 SQLite 无法一起提交。先持久化操作意图，审计 ID 随业务写入成功才可查到。
    op = {'event': state['audit'][-1]['id'], 'new': new, 'consume': media.get('restoreId'),
          'retire': {name: uuid.uuid4().hex for name in retire},
          'expiresAt': (datetime.now(timezone.utc) + TRASH_TTL).isoformat()}
    atomic_json(directory(private, 'upload-journal') / 'pending.json', op)
    if new:
        os.link(temp, target)
        sync_dir(target.parent)


def validate_input(resource, data, old):
    """新身份固定七种。保留未经编辑的历史自定义身份，禁止新增自定义值。"""
    if resource == 'people':
        for member in data['memberships']:
            if member['role'] == 'faculty':
                member['role'] = 'professor'
        previous = person_view(old, {})['memberships'] if old else []
        if data['memberships'] != previous and any(m['role'] not in MEMBER_ROLES for m in data['memberships']):
            deny('请从列表中选择身份', 422, code='invalid_role', fields=[['memberships']])
    field = blank_content_field(resource, data)
    if field:
        code, message = {'links': ('link_label', '请填写链接名称'),
                         'authors': ('author_required', '请填写作者署名')}.get(field, ('required', '请填写必填项'))
        deny(message, 422, code=code, fields=[[field]])


def save_content(request, resource, body, record_id=None, delete_version=None):
    """新增、修改、删除走同一提交路径，防止绕过权限、版本检查和文件回收。"""
    store = request.app.state.store
    media = getattr(request.state, 'media', {})
    if 'raw' in media:
        # 转换耗时且不依赖数据库，放在写锁外。期间账号可能被停用，记录也可能已被他人修改。
        check_pdf = resource == 'publications' and not media.get('confirmDuplicate')
        if check_pdf:
            original = pdf_fingerprint(media['raw'])
        convert(resource, media)
        if check_pdf:
            # 兼容未压缩的初始化文件和后台已压缩的论文，不额外保存上传原件或指纹。
            media['fingerprints'] = {original, pdf_fingerprint(media['content'])}
    model = MODELS[resource]

    def operation(state):
        actor, _ = request.app.state.security.actor(request, state)
        row = find(state, resource, record_id)
        if record_id:
            if row is None:
                deny('记录已被删除，请刷新后重试', 404)
            if (delete_version or body.version) != row['_version']:
                deny('其他管理员已修改此内容。请保留输入，重新打开最新记录后核对', 409, code='version_conflict')
        if delete_version:
            if resource == 'people' and record_id in publication_index(state['publications']):
                deny('此成员仍关联论文，请先解除作者关联', 422, code='person_referenced')
            state[resource].remove(row)
            audit(state, actor['id'], 'content.deleted', f'{resource}/{record_id}')
            return {'ok': True}
        data = model.model_validate(body.data.model_dump(exclude_unset=True)).model_dump()
        if row and data['id'] != record_id:
            deny('不能修改记录标识', 400)
        if not row and find(state, resource, data['id']):
            deny('该记录已存在，请刷新确认上次保存结果', 409, code='record_exists')
        validate_input(resource, data, row)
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
        if 'fingerprints' in media:
            check_duplicate_pdf(store.root / 'public', state['publications'], data, media)
        if row:
            row.update(data, _version=row['_version'] + 1,
                       updated=ChangeStamp(at=now(), by=actor['id']).model_dump())
        else:
            row = {**data, **new_metadata(actor['id'])}
            state[resource].append(row)
        action = ('file.restored' if 'restoreId' in media else
                  'file.renamed' if 'pdfName' in media and 'content' not in media else
                  'content.updated' if record_id else 'content.created')
        audit(state, actor['id'], action, f'{resource}/{row["id"]}')
        return envelope(resource, row, publication_index(state['publications']))

    # 保持与备份互斥，直到数据库提交或回滚后的文件整理也已完成。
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
    """只回收不再被引用且属于本系统管理的上传文件。"""
    return save_content(request, resource, None, record_id, version)


class TrashItem(Model):
    id: Id
    kind: Literal['portraits', 'images', 'groups', 'papers', 'documents']
    name: str
    size: int
    expiresAt: str


class TrashPage(Items[TrashItem]):
    total: int
    offset: int


@router.get('/trash', response_model=TrashPage)
def list_trash(request: Request, offset: int = Query(default=0, ge=0), limit: int = Query(default=25, ge=1, le=100)):
    """只返回可恢复的文件，不提供服务器路径。"""
    store = request.app.state.store
    request.app.state.security.actor(request, store.read(('users',)))
    folder = directory(store.admin_path.parent, 'trash')
    items = []
    stamp = datetime.now(timezone.utc)
    for meta in folder.glob('*.json'):
        try:
            item = json_loads(read_file(meta))
            if datetime.fromisoformat(item['expiresAt']) > stamp and meta.with_suffix('').is_file():
                items.append(item)
        except FileNotFoundError:
            continue
    items.sort(key=lambda item: item['expiresAt'], reverse=True)
    return {'items': items[offset:offset + limit], 'total': len(items), 'offset': offset}


@router.get('/media/{kind}/{id}', response_class=Response, responses={200: {
    'description': '管理员图片预览或 PDF 下载，不跟随外部链接',
    'content': {mime: {'schema': {'type': 'string', 'format': 'binary'}} for mime in
                ('image/jpeg', 'image/png', 'image/webp', 'image/svg+xml', 'application/pdf')}}})
def media_file(kind: Literal['people', 'publications', 'assets', 'trash'], id: Id, request: Request):
    """按记录 ID 查文件，浏览器不能提交任意路径。PDF 及旧 SVG 不作为页面文档打开。"""
    store = request.app.state.store
    state = store.read(('users',) if kind == 'trash' else ('users', kind), record_id=id)
    request.app.state.security.actor(request, state)
    if kind == 'trash':
        path = trash_path(store.admin_path.parent, id)
        name = trash_info(store.admin_path.parent, id)['name']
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
