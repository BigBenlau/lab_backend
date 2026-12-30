"""管理端文件与权限回归。只使用临时卷、合成文件和进程内请求。"""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import io
import json
import shutil
import unittest
from unittest.mock import patch
import zipfile

import pikepdf
from PIL import Image
from pydantic import ValidationError

import test_regressions as base
from lab_backend.application import public_app
from lab_backend.auth import strong_password
from lab_backend.cli import prune_audit
from lab_backend.content import maintain_media, pdf_fingerprint
from lab_backend.models import Person, new_metadata
from lab_backend.store import PendingMedia, Store, exclusive_lock
from scripts.convert_media import optimize_pdf
from scripts.maintenance import check_files, restore_static, snapshot, rebuild

ADMIN = '/api/v1/admin/'
CONTENT = ADMIN + 'content/'
PAPER = {'id': 'test', 'year': 2026, 'title': 'Secure Communication in Mobile Networks',
         'venueShortName': 'CCS', 'authors': [{'name': 'A. Researcher'}]}
PERSON = {'id': 'alex', 'givenName': 'Alex', 'familyName': 'Test', 'role':'phd_student'}
GROUP = {'id': 'group', 'metadata': {'purpose': 'group_photo'}}
request = base.request


def image_data():
    output = io.BytesIO()
    with Image.new('RGB', (1800, 900), 'green') as picture:
        picture.save(output, 'PNG')
    return output.getvalue()


def pdf_data(action=None, signed=False):
    stream = io.BytesIO()
    with pikepdf.Pdf.new() as pdf:
        page = pdf.add_blank_page()
        page.Contents = pdf.make_stream(b'q Q\n' * 2000)
        if action:
            pdf.Root.OpenAction = pikepdf.Dictionary(S=pikepdf.Name.JavaScript, JS='test')
        if signed:
            pdf.Root.Test = pikepdf.Dictionary(FT=pikepdf.Name.Sig)
        pdf.save(stream, compress_streams=False)
    return stream.getvalue()


def multipart(data, name=None, raw=None, version=None, **fields):
    """生成真实 multipart 字节，包含与浏览器相同的 JSON 文本字段。"""
    payload = json.dumps({'data': data, 'version': version})
    result = bytearray()
    for k, v in {'payload': payload, **fields}.items():
        result.extend(f'--labtest\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    if name:
        result.extend(f'--labtest\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'.encode())
        result.extend(b'Content-Type: application/octet-stream\r\n\r\n' + raw + b'\r\n')
    result.extend(b'--labtest--\r\n')
    return bytes(result)


async def send(app, auth, resource, data, name=None, raw=None, version=None, **fields):
    return await request(app, CONTENT + resource, method='POST' if version is None else 'PUT',
                         body=multipart(data, name, raw, version, **fields),
                         extra_headers=[(b'content-type', b'multipart/form-data; boundary=labtest')], **auth)


class MediaTests(unittest.TestCase):
    # 共用临时库和 ASGI 上下文，不复制原回归用例。
    setUpClass = classmethod(base.RegressionTests.setUpClass.__func__)
    setUp = base.RegressionTests.setUp
    env = base.RegressionTests.env
    with_app = base.RegressionTests.with_app

    def auth(self, app):
        token, session = app.state.security.issue(self.user)
        return {'token': token, 'csrf': session.csrf}

    def test_group_photo_month(self):
        async def run(app):
            auth = self.auth(app)
            raw = image_data()
            def photo(month):
                return dict(GROUP, metadata={'purpose':'group_photo', 'takenAt':month})
            # 文件上传也必须先验证年月，不能留下部分记录。
            self.assertEqual((await send(app, auth, 'assets', photo('2024-02-29'), 'group.png', raw))[0], 422)
            self.assertFalse(self.store.read(('assets',))['assets'])
            status, row = await send(app, auth, 'assets', photo('2024-02'), 'group.png', raw)
            self.assertEqual(status, 201)
            self.assertEqual(row['data']['metadata']['takenAt'], '2024-02')
            for value in ('2025-02-29', '2024-02-29', '2025-2', '2025-00', '2025-13', '0000-12',
                          '2025', '2025.02', 202502, '0001-01', '9999-12', '2025-11', None):
                valid = value in ('0001-01', '9999-12', '2025-11', None)
                data = dict(row['data'], metadata={**row['data']['metadata'], 'takenAt':value})
                status, result = await request(app, CONTENT + 'assets/group', method='PUT',
                    body={'version':row['version'], 'data':data}, **auth)
                self.assertEqual(status, 200 if valid else 422, value)
                if valid:
                    row = result
                    self.assertEqual(row['data']['metadata']['takenAt'], value)
                else:
                    self.assertTrue(any(path[-1]=='takenAt' for path in result['fields']))
                public = (await request(public_app(), '/api/v1/public/home'))[1]
                self.assertEqual(public['assets'][0]['metadata']['takenAt'], row['data']['metadata']['takenAt'])
            data = dict(row['data'], metadata={'purpose':'other','takenAt':'2025-01'})
            status, _ = await request(app, CONTENT+'assets/group', method='PUT',
                                      body={'version':row['version'],'data':data}, **auth)
            self.assertEqual(status, 422)
        self.with_app(run)

    def test_legacy_photo_month_in_sqlite_and_trash(self):
        async def run(app):
            auth = self.auth(app)
            status, row = await send(app, auth, 'assets', GROUP, 'group.png', image_data())
            self.assertEqual(status, 201)
            meta = json.dumps(dict(row['data']['metadata'], takenAt='2024-02-29'))
            with self.store.connection(write=True) as conn:
                conn.execute('UPDATE content.assets SET metadata=? WHERE id=?', (meta,'group'))
            public = (await request(public_app(), '/api/v1/public/home'))[1]
            self.assertEqual(public['assets'][0]['metadata']['takenAt'], '2024-02')
            with self.store.connection() as conn:
                self.assertEqual(conn.execute('SELECT metadata FROM content.assets').fetchone()[0], meta)
            self.assertEqual((await request(app, CONTENT+'assets/group?version=1', method='DELETE', **auth))[0],200)
            # 模拟上一个版本放入回收站的完整日期，检查预览和实际恢复。
            path = next((self.store.root/'private/trash/records').glob('*/record.json'))
            item = json.loads(path.read_text())
            item['row']['metadata']['takenAt'] = '2024-02-29'
            path.write_text(json.dumps(item))
            ident = path.parent.name
            preview = (await request(app, ADMIN+'trash?id='+ident, **auth))[1]
            self.assertEqual(preview['items'][0]['data']['metadata']['takenAt'], '2024-02')
            self.assertEqual((await request(app, ADMIN+'trash/'+ident+'/restore', method='POST', body={}, **auth))[0],200)
            with self.store.connection() as conn:
                saved = json.loads(conn.execute('SELECT metadata FROM content.assets').fetchone()[0])
                self.assertEqual(saved['takenAt'], '2024-02')
        self.with_app(run)

    def test_pdf_compression_naming_conflict_rename_and_download(self):
        async def run(app):
            auth, raw = self.auth(app), pdf_data()
            expected = '/assets/papers/2026/2026_CCS_Secure_Communication_in_Mobile'
            for n in range(3):
                status, row = await send(app, auth, 'publications', dict(PAPER, id=f'p{n}'), 'old.PDF', raw)
                if n:
                    self.assertEqual((status, row['code']), (409, 'pdf_duplicate'))
                    status, row = await send(app, auth, 'publications', dict(PAPER, id=f'p{n}'), 'old.PDF', raw,
                                             confirmDuplicate='true')
                self.assertEqual(status, 201, row)
                self.assertEqual(row['data']['pdfPath'], expected + (f'_{n}' if n else '') + '.pdf')
            original = row['data']['pdfPath']
            path = CONTENT + 'publications/p2'
            status, row = await request(app, path, method='PUT', body={'version': 1, 'data': dict(row['data'], title='New')}, **auth)
            self.assertEqual(row['data']['pdfPath'], original)
            status, conflict = await send(app, auth, 'publications/p2', row['data'], version=2,
                                          pdfName=Path(expected).name)
            self.assertEqual(status, 409)
            self.assertEqual(conflict['suggestion'], Path(expected).name + '_3.pdf')
            for bad in ('../escape', 'bad file', 'bad..file', 'file/name', '.secret'):
                self.assertEqual((await send(app, auth, 'publications/p2', row['data'], version=2, pdfName=bad))[0], 422)
            status, row = await send(app, auth, 'publications/p2', row['data'], version=2, pdfName='Final.Copy.pdf')
            self.assertEqual(status, 200, row)
            self.assertFalse((self.store.root / 'public' / original[1:]).exists())
            self.assertEqual(row['data']['pdfPath'], '/assets/papers/2026/Final.Copy.pdf')
            public = (await request(public_app(), '/api/v1/public/publications'))[1]
            self.assertEqual(public[0]['pdfPath'], row['data']['pdfPath'])
            status, download, headers = await request(app, ADMIN+'media/publications/p2', **auth, include_headers=True)
            self.assertEqual(status, 200)
            self.assertIn(b'attachment', headers[b'content-disposition'])
            self.assertLess(len(download), len(raw))
            self.assertEqual(len(pikepdf.open(io.BytesIO(download)).pages), 1)
        self.with_app(run)

    def test_duplicate_pdf_ignores_filename_and_compression_id_without_saving(self):
        """同一文件即使换标题、换文件名、重新压缩也要先警示，未确认不写任何记录。"""
        async def run(app):
            auth, raw = self.auth(app), pdf_data()
            status, row = await send(app, auth, 'publications', PAPER, 'source.pdf', raw)
            self.assertEqual(status, 201, row)
            path = self.store.root / 'public' / row['data']['pdfPath'][1:]
            compressed = path.read_bytes()
            self.assertLess(len(compressed), len(raw))
            # 模拟上一次压缩的内部编号。正文有任何改动都不得视作同一文件。
            pos = compressed.rindex(b'/ID [<') + len(b'/ID [<')
            previous = compressed[:pos] + b'0' * 32 + compressed[pos + 32:]
            self.assertNotEqual(previous, compressed)
            self.assertEqual(pdf_fingerprint(previous), pdf_fingerprint(compressed))
            self.assertNotEqual(pdf_fingerprint(compressed.replace(b'%PDF', b'%pdf')), pdf_fingerprint(compressed))
            path.write_bytes(previous)
            initial = self.store.read(('publications',), include_audit=True)
            new = dict(PAPER, id='another', title='Different Title')
            for incoming in [raw, previous]:
                status, error = await send(app, auth, 'publications', new, 'renamed.pdf', incoming, pdfName='Custom')
                self.assertEqual((status, error['code']), (409, 'pdf_duplicate'))
                self.assertIn('PDF 内容相同', error['detail'])
                self.assertIn(PAPER['title'], error['detail'])
                self.assertEqual(self.store.read(('publications',), include_audit=True), initial)
                self.assertEqual(list(path.parent.iterdir()), [path])
                self.assertFalse((self.store.admin_path.parent / 'upload-journal/pending.json').exists())
            status, result = await send(app, auth, 'publications', new, 'renamed.pdf', raw,
                                        pdfName='Custom', confirmDuplicate='true')
            self.assertEqual(status, 201, result)
            self.assertTrue(result['data']['pdfPath'].endswith('/Custom.pdf'))
            self.assertEqual(path.read_bytes(), previous)
        self.with_app(run)

    def test_duplicate_paper_title_and_identifiers_require_confirmation_only_for_uploads(self):
        async def run(app):
            auth, raw = self.auth(app), pdf_data()
            paper = dict(PAPER, sourceUrl='https://doi.org/10.1234/ABC')
            self.assertEqual((await request(app, CONTENT+'publications', method='POST', body={'data':paper}, **auth))[0],201)
            preprint = dict(PAPER, id='archive', title='Preprint', sourceUrl='https://arxiv.org/abs/2305.12345v1')
            self.assertEqual((await request(app, CONTENT+'publications', method='POST', body={'data':preprint}, **auth))[0],201)
            new = dict(PAPER, id='second', title='Another Paper')
            for data, reason in [
                    (dict(new, title='  '+PAPER['title'].upper().replace(' ', '  ')), '标题相同'),
                    (dict(new, sourceUrl='https://dx.doi.org/10.1234/abc?via=ref'), '来源编号相同'),
                    (dict(new, sourceUrl='https://arxiv.org/pdf/2305.12345v2.pdf'), '来源编号相同')]:
                status, response = await send(app, auth, 'publications', data, 'file.pdf', raw)
                self.assertEqual((status,response['code']), (409,'pdf_duplicate'))
                self.assertIn(reason, response['detail'])
            # 自身的标题和来源不构成重复。换成完全相同的文件才提醒。
            status, saved = await send(app, auth, 'publications/test', paper, 'first.pdf', raw, version=1)
            self.assertEqual(status, 200, saved)
            status, error = await send(app, auth, 'publications/test', saved['data'], 'same.pdf', raw, version=2)
            self.assertEqual((status, error['code']), (409, 'pdf_duplicate'))
            self.assertIn('当前论文', error['detail'])
            status, error = await send(app, auth, 'publications/test', saved['data'], 'same.pdf', raw,
                                       version=1, confirmDuplicate='true')
            self.assertEqual((status, error['code']), (409, 'version_conflict'))
            # 明确确认也不能跳过文件安全检查，或应用到无文件及非论文请求。
            self.assertEqual((await send(app, auth, 'publications', new, 'bad.pdf', b'bad', confirmDuplicate='true'))[0], 422)
            self.assertEqual((await send(app, auth, 'publications', new, 'a.pdf', raw, confirmDuplicate='false'))[0], 422)
            self.assertEqual((await send(app, auth, 'publications', new, pdfName='New', confirmDuplicate='true'))[0], 422)
            self.assertEqual((await send(app, auth, 'assets', GROUP, 'x.png', image_data(), confirmDuplicate='true'))[0], 422)
        self.with_app(run)

    def test_invalid_files_limits_and_signed_pdf(self):
        signed = pdf_data(signed=True)
        self.assertEqual(optimize_pdf(signed), signed)
        with patch.object(pikepdf.Pdf, 'save', side_effect=RuntimeError):
            self.assertEqual(optimize_pdf(signed), signed)
        raw = pdf_data()
        with patch.object(pikepdf.Pdf, 'save', side_effect=RuntimeError):
            self.assertEqual(optimize_pdf(raw), raw)
        with patch.object(pikepdf.Pdf, 'save', side_effect=lambda dest, **kw:dest.write(raw + b'\n')):
            self.assertEqual(optimize_pdf(raw), raw)
        encrypted, attachment = io.BytesIO(), io.BytesIO()
        with pikepdf.open(io.BytesIO(raw)) as document:
            document.save(encrypted, encryption=pikepdf.Encryption(owner='owner', user=''))
            document.attachments['notes.txt'] = b'Sample file'
            document.save(attachment)
        async def run(app):
            auth = self.auth(app)
            before = self.store.read(include_audit=True)
            for name, data, status in [('x.pdf', b'bad', 422), ('x.pdf', pdf_data(True), 422),
                                       ('x.pdf', encrypted.getvalue(), 422), ('x.pdf', attachment.getvalue(), 422),
                                       ('x.zip', raw, 415), ('x.pdf', bytes(10*1024*1024+1), 413),
                                       ('x.pdf', bytes(11*1024*1024), 413)]:
                self.assertEqual((await send(app, auth, 'publications', PAPER, name, data))[0], status)
            for content in (b'<script/>', b'<image href="https://example.invalid"/>',
                            b'<g onload="script()"/>', b'<use href="file:///tmp/test"/>'):
                svg = b'<svg xmlns="http://www.w3.org/2000/svg">' + content + b'</svg>'
                self.assertEqual((await send(app, auth, 'assets', GROUP, 'x.svg', svg))[0], 422)
            self.assertEqual((await send(app, auth, 'assets', GROUP, 'x.pdf', raw))[0], 422)
            self.assertEqual((await send(app, auth, 'assets', GROUP, 'fake.jpg', image_data()))[0], 422)
            oversized = dict(PERSON, bioMarkdown='a'*(256*1024))
            self.assertEqual((await send(app, auth, 'people', oversized, 'x.png', image_data()))[0], 413)
            self.assertEqual((await send(app, auth, 'assets', GROUP, 'x.png', image_data(), restoreId='x'))[0], 422)
            self.assertEqual(self.store.read(include_audit=True), before)
        self.with_app(run)

    @unittest.skipUnless(shutil.which('rsvg-convert'), '本机没有 librsvg 命令行工具')
    def test_svg_to_static_webp(self):
        async def run(app):
            raw = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 20"><rect width="20" height="20"/></svg>'
            status, row = await send(app, self.auth(app), 'assets', GROUP, 'x.svg', raw)
            self.assertEqual(status, 201, row)
            self.assertEqual(row['data']['metadata']['mimeType'], 'image/webp')
            self.assertTrue(row['data']['url'].endswith('.webp'))
        self.with_app(run)

    def test_shared_files_trash_restore_and_expiry(self):
        """通用图片仍允许多条资产引用，个人照另走专用历史。"""
        async def run(app):
            auth = self.auth(app)
            status, row = await send(app, auth, 'assets', {'id':'first'}, 'profile.png', image_data())
            self.assertEqual(status, 201, row)
            photo = row['data']
            path = self.store.root / 'public' / photo['url'][1:]
            with Image.open(path) as im:
                self.assertEqual(im.size, (1800,900))
                self.assertEqual(im.format, 'WEBP')
            await request(app, CONTENT+'assets', method='POST', body={'data': dict(photo,id='shared')}, **auth)
            for ident in ('first','shared'):
                self.assertEqual((await request(app, CONTENT+'assets/'+ident, method='PUT',
                    body={'data': dict(photo,id=ident,url='https://example.org/image.jpg'), 'version': 1}, **auth))[0], 200)
                self.assertEqual(path.exists(), ident=='first')
            _, trash = await request(app, ADMIN+'trash', **auth)
            self.assertEqual(trash['total'], 1)
            item = trash['items'][0]
            self.assertEqual((await request(app, ADMIN+'media/trash/'+item['id']))[0],401)
            self.assertEqual((await request(app, ADMIN+'media/trash/'+item['id'], **auth))[0],200)
            status, row = await send(app, auth, 'assets', GROUP, restoreId=item['id'])
            self.assertEqual(status, 201, row)
            self.assertEqual((await request(app, ADMIN+'trash', **auth))[1]['items'],[])
            self.assertEqual((await request(public_app(), '/api/v1/public/home'))[1]['assets'][0]['url'],row['data']['url'])
            await request(app, CONTENT+'assets/group', method='PUT',
                          body={'data': dict(GROUP, url='https://example.org/group.jpg'), 'version': 1}, **auth)
            meta = next((self.store.root/'private/trash').glob('*.json'))
            entry = json.loads(meta.read_text())
            entry['expiresAt'] = (datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat()
            meta.write_text(json.dumps(entry))
            maintain_media(self.store)
            self.assertFalse(meta.exists())
            self.assertFalse(meta.with_suffix('').exists())
        self.with_app(run)

    def test_portrait_history_is_private_scoped_and_reversible(self):
        """同名成员相互隔离，旧版本、通用资产及回收站均不能跨人写入。"""
        async def run(app):
            auth = self.auth(app)
            refs = ADMIN+'references?for=person&personId='
            path = CONTENT+'people/alex'
            other = dict(PERSON, id='other')
            first = dict(PERSON, portrait=None)
            status, row = await send(app, auth, 'people', first, 'portrait.png', image_data())
            self.assertEqual(status, 201, row)
            current = row['data']['portrait']
            self.assertRegex(current, r'^/assets/portraits/alex/[0-9a-f]{32}\.webp$')
            file = self.store.root/'public'/current[1:]
            original = file.read_bytes()
            with Image.open(file) as im:
                self.assertEqual(im.size, (1200,600))
                self.assertEqual(im.format, 'WEBP')
            for key, data in [('people',dict(other,portrait=current)), ('assets',dict(id='copy',url='.'+current))]:
                status, err = await request(app, CONTENT+key, method='POST', body={'data':data}, **auth)
                self.assertEqual((status,err['code']), (422,'portrait_owner'))
            self.assertEqual((await request(app, CONTENT+'people', method='POST', body={'data':other}, **auth))[0],201)
            status, row = await send(app, auth, 'people/alex', PERSON, 'second.png', image_data(), version=1)
            self.assertEqual(status, 200, row)
            self.assertFalse(file.exists())
            self.assertEqual((await request(app, ADMIN+'trash', **auth))[1]['total'],0)
            self.assertEqual((await request(app, refs+'other', **auth))[1]['portraitHistory'],[])
            item, = (await request(app, refs+'alex', **auth))[1]['portraitHistory']
            self.assertEqual(set(item), {'id','at'})
            ident = item['id']
            preview = ADMIN+'media/people/alex?portraitId='+ident
            self.assertEqual((await request(app,preview))[0],401)
            self.assertEqual((await request(app,preview.replace('/alex?', '/other?'), **auth))[0],404)
            self.assertEqual((await request(app,preview, **auth)), (200,original))
            self.assertNotIn(ident,json.dumps((await request(public_app(),'/api/v1/public/people'))[1]))
            before = self.store.read(include_audit=True)
            self.assertEqual((await send(app,auth,'people/other',other,version=1,restoreId=ident))[0],404)
            self.assertEqual((await send(app,auth,'people/alex',PERSON,version=1,restoreId=ident))[0],409)
            remove = {'data':{'removePortraitId':ident},'version':1}
            self.assertEqual((await request(app,CONTENT+'people/other',method='PUT',body=remove,**auth))[0],404)
            self.assertEqual((await request(app,path,method='PUT',body=remove,**auth))[0],409)
            self.assertEqual(self.store.read(include_audit=True), before)
            status, row = await send(app,auth,'people/alex',PERSON,version=2,restoreId=ident)
            self.assertEqual(status,200,row)
            self.assertEqual((self.store.root/'public'/row['data']['portrait'][1:]).read_bytes(),original)
            self.assertEqual((await request(app,preview,**auth))[0],404)
            replaced, = (await request(app, refs+'alex', **auth))[1]['portraitHistory']
            self.assertNotEqual(replaced['id'],ident)
            remove = {'data':{'removePortraitId':replaced['id']},'version':3}
            status, removed = await request(app,path,method='PUT',body=remove,**auth)
            self.assertEqual(status,200,removed)
            self.assertEqual(removed['data']['portrait'],row['data']['portrait'])
            self.assertEqual((await request(app,refs+'alex',**auth))[1]['portraitHistory'],[])
            deleted, = (await request(app,ADMIN+'trash',**auth))[1]['items']
            self.assertEqual(deleted['kind'],'portraits')
            self.assertNotIn('owner',deleted)
            self.assertNotIn('photo',deleted)
            self.assertEqual((await send(app,auth,'assets',GROUP,restoreId=deleted['id']))[0],422)
            self.assertEqual((await send(app,auth,'people/other',other,version=1,restoreId=deleted['id']))[0],404)
            dest = ADMIN+'trash/'+deleted['id']+'/restore'
            self.assertEqual((await request(app,dest,method='POST',**auth))[0],200)
            self.assertEqual((await request(app,refs+'alex',**auth))[1]['portraitHistory'],[replaced])
            self.assertEqual((await request(app,CONTENT+'people?id=alex',**auth))[1]['items'][0]['data']['portrait'],row['data']['portrait'])
            self.assertEqual((await request(app,path,method='PUT',body=dict(remove,version=5),**auth))[0],200)
            meta, = (self.store.root/'private/trash').glob('*.json')
            entry = json.loads(meta.read_text())
            self.assertEqual((datetime.fromisoformat(entry['expiresAt'])-datetime.fromisoformat(entry['deletedAt'])).days,30)
            entry['expiresAt'] = (datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat()
            meta.write_text(json.dumps(entry))
            self.assertEqual((await request(app,ADMIN+'trash/'+meta.stem+'/restore',method='POST',**auth))[0],404)
            maintain_media(self.store)
            self.assertFalse(meta.exists() or meta.with_suffix('').exists())
        self.with_app(run)

    def test_missing_current_or_damaged_history_does_not_block_member_edit(self):
        """缺档时允许补图，损坏的历史不作为选项，维护检查仍须报错。"""
        async def run(app):
            auth = self.auth(app)
            web = self.store.root / 'public'
            private = self.store.admin_path.parent
            refs = ADMIN+'references?for=person&personId=alex'
            status, row = await send(app, auth, 'people', PERSON, 'old.png', image_data())
            self.assertEqual(status, 201, row)
            (web / 'site.json').write_text('{"siteSettings":{"name":"Synthetic Lab"}}')
            (web / row['data']['portrait'][1:]).unlink()
            status, row = await send(app, auth, 'people/alex', PERSON, 'new.png', image_data(), version=1)
            self.assertEqual(status, 200, row)
            self.assertEqual((await request(app, refs, **auth))[1]['portraitHistory'], [])
            self.assertFalse((private / 'upload-journal/pending.json').exists())
            self.assertEqual((await request(app, CONTENT+'people/alex', method='PUT',
                                            body={'version':2,'data':PERSON}, **auth))[0], 200)
            saved, = (private / 'portraits').rglob('*.webp')
            self.assertTrue(check_files(self.store, web, verify_types=True)['ok'])
            saved.write_bytes(b'corrupted')
            self.assertEqual((await request(app, refs, **auth))[1]['portraitHistory'], [])
            self.assertEqual((await send(app, auth, 'people/alex', PERSON, version=3, restoreId=saved.stem))[0], 404)
            self.assertTrue(check_files(self.store, web, verify_types=True)['invalidPortraitHistory'])
            self.assertEqual((await request(app, CONTENT+'people/alex', method='PUT',
                                            body={'version':3,'data':dict(PERSON,bioMarkdown='Changed')}, **auth))[0], 200)
        self.with_app(run)

    def test_old_recycled_portrait_without_owner_cannot_be_reassigned(self):
        """旧回收记录没有创建标记，不能按照片名猜测成员。"""
        async def run(app):
            auth = self.auth(app)
            self.assertEqual((await request(app, CONTENT+'people', method='POST', body={'data':PERSON}, **auth))[0], 201)
            item = self.store.admin_path.parent / 'trash' / ('e'*32)
            item.parent.mkdir(exist_ok=True)
            item.write_bytes(image_data())
            item.with_suffix('.json').write_text(json.dumps({
                'id':item.name,'name':'old.png','size':item.stat().st_size,'kind':'portraits',
                'expiresAt':(datetime.now(timezone.utc)+timedelta(days=1)).isoformat()}))
            entry, = (await request(app, ADMIN+'trash', **auth))[1]['items']
            self.assertFalse(entry['recoverable'])
            self.assertEqual((await request(app, ADMIN+'trash/'+item.name+'/restore', method='POST', **auth))[0], 422)
            self.assertEqual((await send(app, auth, 'people/alex', PERSON, version=1, restoreId=item.name))[0], 404)
            self.assertEqual((await send(app, auth, 'assets', GROUP, restoreId=item.name))[0], 422)
            self.assertTrue(item.exists())
        self.with_app(run)

    def test_portrait_history_seed_recovery_backup_and_reused_member_id(self):
        """初始照片的原文件受保护。完整备份带回私人历史，重用成员 ID 无法看到旧照片。"""
        base.RegressionTests.add_files(self,'people/initial.jpg')
        web = self.store.root / 'public'
        (web/'site.json').write_text('{"siteSettings":{"name":"Synthetic Lab"}}')
        initial = Person(**PERSON,portrait='./assets/people/initial.jpg').model_dump()
        self.store.change(lambda s:s['people'].append({**initial,**new_metadata()}))
        async def run(app):
            auth = self.auth(app)
            refs = ADMIN+'references?for=person&personId=alex'
            path = CONTENT+'people/alex'
            with patch('lab_backend.content.history_change', side_effect=OSError('synthetic interruption')):
                self.assertEqual((await request(app,path,method='PUT',body={'version':1,'data':PERSON},**auth))[0],503)
            maintain_media(self.store)
            maintain_media(self.store)
            self.assertTrue((web/'assets/people/initial.jpg').is_file())
            item, = (await request(app,refs,**auth))[1]['portraitHistory']
            self.assertEqual(set(item), {'id','at'})
            listing, = (await request(app,CONTENT+'people?view=images',**auth))[1]['items']
            self.assertIsNone(listing['data']['portrait'])
            self.assertEqual(listing['data']['historyCount'],1)
            versions = self.root/'versions'
            versions.mkdir()
            bundle = versions/snapshot(self.store,versions)['version']
            with self.assertRaisesRegex(ValueError, '私有历史照片'):
                restore_static(bundle/'public.zip', bundle/'database.zip', self.root/'unsafe-public', apply=True)
            self.assertFalse((self.root/'unsafe-public').exists())
            target = Store(self.root/'restored')
            target.root.mkdir()
            rebuild(target,bundle/'public.zip',bundle/'database.zip',document=bundle/'site.json',apply=True)
            self.assertFalse((target.root/'public/portraits').exists())
            self.assertEqual(len(list((target.root/'private/portraits').rglob('*.jpg'))),1)
            self.assertEqual((await request(app,path+'?version=2',method='DELETE',**auth))[0],200)
            record, = (await request(app,ADMIN+'trash',**auth))[1]['items']
            self.assertEqual((await request(app,CONTENT+'people',method='POST',body={'data':PERSON},**auth))[0],201)
            self.assertEqual((await request(app,refs,**auth))[1]['portraitHistory'],[])
            self.assertEqual((await request(app,path+'?version=1',method='DELETE',**auth))[0],200)
            self.assertEqual((await request(app,ADMIN+'trash/'+record['id']+'/restore',method='POST',**auth))[0],200)
            self.assertEqual((await request(app,refs,**auth))[1]['portraitHistory'],[item])
            status,row = await send(app,auth,'people/alex',PERSON,version=3,restoreId=item['id'])
            self.assertEqual(status,200,row)
            self.assertTrue(row['data']['portrait'].endswith('.jpg'))
            self.assertTrue(row['data']['portrait'].startswith('/assets/portraits/alex/'))
            self.assertEqual((await request(app,ADMIN+'media/people/alex',**auth))[1],(web/'assets/people/initial.jpg').read_bytes())
        self.with_app(run)

    def test_text_only_member_recovers_after_restart_without_uploads(self):
        """空库可先维护纯文字资料。重启后不依赖内存、静态初始化或回收站列表顺序。"""
        async def remove(app):
            auth = self.auth(app)
            authors = [{'name': 'Original name', 'personId': 'alex'}, {'name': 'External'}]
            for resource, row in [('people', PERSON), ('publications', dict(PAPER, authors=authors))]:
                status, _ = await request(app, CONTENT+resource, method='POST', body={'data': row}, **auth)
                self.assertEqual(status, 201)
            status, _ = await request(app, CONTENT+'people/alex?version=1', method='DELETE', **auth)
            self.assertEqual(status, 200)
            item, = (await request(app, ADMIN+'trash', **auth))[1]['items']
            return ADMIN+'trash/'+item['id']+'/restore'

        dest = self.with_app(remove)

        async def restore(app):
            auth = self.auth(app)
            self.assertEqual((await request(app, dest, method='POST', body={}, **auth))[0], 200)
            self.assertEqual((await request(app, dest, method='POST', body={}, **auth))[0], 404)
            person = (await request(public_app(), '/api/v1/public/people/alex'))[1]
            self.assertEqual(person['publications'][0]['authors'],
                             [{'name': 'Original name', 'personId': 'alex'}, {'name': 'External', 'personId': None}])
            self.assertEqual((await request(app, ADMIN+'trash', **auth))[1]['total'], 0)
        self.with_app(restore)

    def test_record_conflicts_auth_and_expiration(self):
        """冲突和未授权尝试不能消费快照或部分恢复成员关系。"""
        async def run(app):
            auth = self.auth(app)
            member = dict(PERSON, bioMarkdown='Only available on detail', publicEmail='test@example.org')
            self.assertEqual((await send(app, auth, 'people', member, 'photo.png', image_data()))[0], 201)
            preview = (await request(app, CONTENT+'people?view=images', **auth))[1]['items'][0]
            self.assertEqual(set(preview['data']), {'id','name','portrait','historyCount'})
            self.assertEqual(set(preview), {'data','fileSize'})
            authors = [{'name': 'First'}, {'name': 'Alias', 'personId': 'alex'}]
            for ident in ['p1', 'p2']:
                status, _ = await request(app, CONTENT+'publications', method='POST',
                                          body={'data': dict(PAPER, id=ident, authors=authors)}, **auth)
                self.assertEqual(status, 201)
            status, _ = await request(app, CONTENT+'people/alex?version=1', method='DELETE', **auth)
            self.assertEqual(status, 200)
            self.assertEqual((await request(public_app(), '/api/v1/public/people'))[1], [])
            _, trash = await request(app, ADMIN+'trash?category=people&q=ALex&order=asc', **auth)
            self.assertEqual(trash['total'], 1)
            item = trash['items'][0]
            self.assertEqual(item['deletedBy'], self.user['displayName'])
            self.assertNotIn('data', item)
            ident = item['id']
            _, preview = await request(app, ADMIN+'trash?id='+ident, **auth)
            self.assertEqual(preview['items'][0]['data']['bioMarkdown'], member['bioMarkdown'])
            self.assertEqual(preview['items'][0]['attachment'], 'image')
            self.assertEqual((await request(app, ADMIN+'media/trash/'+ident))[0], 401)
            self.assertEqual((await request(app, ADMIN+'media/trash/'+ident, **auth))[0], 200)
            self.assertEqual(len(preview['items'][0]['relatedPapers']), 2)
            dest = ADMIN+'trash/'+ident+'/restore'
            old = self.store.read(include_audit=True)
            self.assertEqual((await request(app, dest, method='POST'))[0], 401)
            self.assertEqual((await request(app, dest, method='POST', token=auth['token']))[0], 403)
            self.assertEqual((await request(app, dest, method='POST', origin='https://example.org', **auth))[0], 403)
            self.assertEqual(self.store.read(include_audit=True), old)
            self.assertEqual((await request(app, CONTENT+'people', method='POST', body={'data': PERSON}, **auth))[0], 201)
            self.assertEqual((await request(app, dest, method='POST', **auth))[1]['code'], 'record_exists')
            await request(app, CONTENT+'people/alex?version=1', method='DELETE', **auth)
            # 另一管理员改了其中一篇，首次恢复必须整体回滚。
            edited = dict(PAPER, id='p2', authors=[{'name':'Different'}])
            for version, expected in [(1,409),(2,200)]:
                status, _ = await request(app, CONTENT+'publications/p2', method='PUT',
                                          body={'data': edited, 'version': version}, **auth)
                self.assertEqual(status, expected)
            before = self.store.read(include_audit=True)
            status, error = await request(app, dest, method='POST', body={}, **auth)
            self.assertEqual((status, error['code']), (409,'restore_authors_changed'))
            self.assertEqual(self.store.read(include_audit=True), before)
            self.assertEqual((await request(app, dest, method='POST', body={'confirm':True}, **auth))[0], 200)
            self.assertEqual((await request(app, dest, method='POST', body={}, **auth))[0], 404)
            after = self.store.read(include_audit=True)
            self.assertEqual(after['publications'][0]['authors'][1], authors[1])
            self.assertEqual(after['publications'][1]['authors'], [{'name':'Different','personId':None}])
            self.assertEqual(after['audit'][-1]['target'], 'people/alex|Alex TEST')
            self.assertEqual(after['audit'][-1]['action'], 'content.restored')
            self.assertNotIn(member['publicEmail'], json.dumps(after['audit']))
            self.assertEqual(len(list((self.store.root / 'public').rglob('*.webp'))), 1)
            # 即使还未运行每日清理，也不允许查看和恢复过期内容。
            meta = next((self.store.root/'private/trash/records').glob('*/summary.json'))
            info = json.loads(meta.read_text())
            info['expiresAt'] = (datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat()
            meta.write_text(json.dumps(info))
            self.assertEqual((await request(app, ADMIN+'trash', **auth))[1]['total'], 0)
            self.assertEqual((await request(app, ADMIN+'trash/'+info['id']+'/restore', method='POST', **auth))[0], 404)
            maintain_media(self.store)
            self.assertFalse(meta.parent.exists())
        self.with_app(run)

    def test_record_paper_recovery_name_collision_and_missing_member(self):
        async def run(app):
            auth = self.auth(app)
            await request(app, CONTENT+'people', method='POST', body={'data': PERSON}, **auth)
            data = dict(PAPER, authors=[{'name':'Alex T.', 'personId':'alex'}, {'name':'Other'}])
            _, paper = await send(app, auth, 'publications', data, 'original.pdf', pdf_data(), pdfName='one')
            self.assertEqual((await request(app, CONTENT+'publications/test?version=1', method='DELETE', **auth))[0], 200)
            self.assertEqual((await request(public_app(), '/api/v1/public/people/alex'))[1]['publications'], [])
            await request(app, CONTENT+'people/alex?version=1', method='DELETE', **auth)
            self.assertEqual((await request(app, CONTENT+'people', method='POST', body={'data': PERSON}, **auth))[0], 201)
            status, _ = await send(app, auth, 'publications', dict(PAPER, id='other'), 'other.pdf',
                                   pdf_data(signed=True), pdfName='one')
            self.assertEqual(status, 201)
            files = (await request(app, CONTENT+'publications?view=papers', **auth))[1]['items']
            self.assertEqual(len(files), 1)
            self.assertEqual(set(files[0]['data']), {'id','title','pdfPath'})
            original = self.store.root / 'public' / paper['data']['pdfPath'][1:]
            keep = original.read_bytes()
            _, trash = await request(app, ADMIN+'trash?category=publications', **auth)
            dest = ADMIN+'trash/'+trash['items'][0]['id']+'/restore'
            status, error = await request(app, dest, method='POST', body={}, **auth)
            self.assertEqual((status, error['code'], error['suggestion']), (409,'pdf_name_taken','one_1.pdf'))
            status, result = await request(app, dest, method='POST', body={'pdfName':error['suggestion']}, **auth)
            self.assertEqual(status, 200, result)
            self.assertEqual(keep, original.read_bytes())
            self.assertNotEqual(keep, original.with_name('one_1.pdf').read_bytes())
            restored = (await request(public_app(), '/api/v1/public/publications'))[1][0]
            self.assertEqual(restored['id'], 'test')
            self.assertTrue(restored['pdfPath'].endswith('one_1.pdf'))
            self.assertEqual(restored['authors'], [{'name':'Alex T.','personId':None}, {'name':'Other','personId':None}])
        self.with_app(run)

    def test_record_file_and_sql_commit_interruption(self):
        """提交前失败要撤销文件和审计；提交后中断由同一条日志完成收尾。"""
        from lab_backend.content import stage_files, reconcile
        def interrupt_stage(*args):
            stage_files(*args)
            raise OSError('synthetic rollback')

        async def run(app):
            auth = self.auth(app)
            _, row = await send(app, auth, 'assets', GROUP, 'pic.png', image_data())
            photo = self.store.root/'public'/row['data']['url'][1:]
            backup = photo.read_bytes()
            delete = CONTENT+'assets/group?version=1'
            before = self.store.read(include_audit=True)
            with patch('lab_backend.content.stage_files', side_effect=interrupt_stage):
                self.assertEqual((await request(app, delete, method='DELETE', **auth))[0], 503)
            self.assertEqual(self.store.read(include_audit=True), before)
            self.assertEqual(photo.read_bytes(), backup)
            self.assertEqual((await request(app, ADMIN+'trash', **auth))[1]['total'], 0)
            private = self.store.admin_path.parent
            def fail_after_commit(store):
                if (private/'upload-journal/pending.json').exists():
                    raise OSError('synthetic interruption')
                reconcile(store)
            with patch('lab_backend.content.reconcile', side_effect=fail_after_commit):
                self.assertEqual((await request(app, delete, method='DELETE', **auth))[0], 503)
            maintain_media(self.store)
            self.assertFalse(photo.exists())
            item = (await request(app, ADMIN+'trash?category=images', **auth))[1]['items'][0]
            self.assertTrue(item['groupPhoto'])
            dest = ADMIN+'trash/'+item['id']+'/restore'
            with patch('lab_backend.content.stage_files', side_effect=interrupt_stage):
                self.assertEqual((await request(app, dest, method='POST', **auth))[0], 503)
            self.assertFalse(photo.exists())
            self.assertFalse(self.store.read(('assets',))['assets'])
            with patch('lab_backend.content.reconcile', side_effect=fail_after_commit):
                self.assertEqual((await request(app, dest, method='POST', **auth))[0], 503)
            maintain_media(self.store)
            maintain_media(self.store)
            self.assertEqual(photo.read_bytes(), backup)
            self.assertEqual((await request(app, ADMIN+'trash', **auth))[1]['total'], 0)
            self.assertEqual((await request(public_app(), '/api/v1/public/home'))[1]['assets'], [row['data']])
            self.assertFalse((private/'upload-journal/pending.json').exists())
        self.with_app(run)

    def test_dashboard_and_scoped_queries(self):
        async def run(app):
            auth = self.auth(app)
            people = [dict(PERSON, role='professor'), dict(PERSON, id='another',
                role='phd_student', alumniSince='2025-09'), dict(PERSON, id='no-role', role=None)]
            for p in people:
                status, _ = await request(app, CONTENT+'people', method='POST', body={'data':dict(p,bioMarkdown='Private long text')}, **auth)
                self.assertEqual(status, 201 if p['role'] else 422)
            await send(app, auth, 'assets', GROUP, 'a.png', image_data())
            await request(app, CONTENT+'assets', method='POST', body={'data':{'id':'link','url':'https://example.org/'}}, **auth)
            paper = dict(PAPER, authors=[{'personId':'alex','name':'A. T.'},{'name':'External'}])
            await request(app, CONTENT+'publications', method='POST', body={'data':paper}, **auth)
            await request(app, CONTENT+'assets/link?version=1', method='DELETE', **auth)
            status, dash = await request(app, ADMIN+'dashboard', **auth)
            self.assertEqual(status, 200, dash)
            self.assertEqual(dash['counts'], dict(members=1,alumni=1,publications=1,images=1))
            self.assertEqual((await request(app, ADMIN+'trash', **auth))[1]['total'], 1)
            self.assertEqual(len(dash['recentActions']), 5)
            self.assertEqual(dash['recentActions'][0]['targetLabel'], '外部链接 · link')
            _, refs = await request(app, ADMIN+'references?for=publication', **auth)
            self.assertEqual(refs['assets'], [])
            self.assertNotIn('Private long text', json.dumps(refs))
            self.assertNotIn('External', json.dumps(refs))
            self.assertEqual(next(p for p in refs['people'] if p['id']=='alex')['aliases'], ['A. T.'])
            self.assertEqual((await request(app, ADMIN+'references?for=person&personId=another', **auth))[1]['publications'], [])
            _, refs = await request(app, ADMIN+'references?for=person&personId=alex', **auth)
            self.assertEqual(refs, {'publications':[{'id':'test','label':PAPER['title']}],
                                    'people':[], 'assets':[], 'portraitHistory':[]})
            self.assertEqual((await request(app, ADMIN+'references?for=restore&file=image', **auth))[1]['publications'], [])
            self.assertEqual((await request(app, CONTENT+'publications?view=papers', **auth))[1]['items'], [])
            self.assertEqual((await request(app, CONTENT+'people?view=images', **auth))[1]['items'], [])
            self.assertEqual(len((await request(app, CONTENT+'people?id=alex', **auth))[1]['items']), 1)
            self.assertEqual((await request(app, CONTENT+'assets?view=other', **auth))[1]['items'], [])
            item = (await request(app, ADMIN+'trash?category=other', **auth))[1]['items'][0]
            dest = ADMIN+'trash/'+item['id']+'/restore'
            self.assertEqual((await request(app, dest, method='POST', body={}, **auth))[0], 200)
            self.assertEqual((await request(app, CONTENT+'assets?view=other', **auth))[1]['items'][0]['data']['id'], 'link')
        self.with_app(run)

    def test_profile_reuses_member_version_and_shared_asset(self):
        """个人主页和成员表单操作同一条记录。换照片不能删掉资产、覆写并发编辑或破坏论文反查。"""
        async def run(app):
            auth = self.auth(app)
            status, asset = await send(app, auth, 'assets', GROUP, 'group.png', image_data())
            self.assertEqual(status, 201, asset)
            url = asset['data']['url']
            person = dict(PERSON, interests=['Example'],
                          role='professor')
            status, row = await request(app, CONTENT + 'people', method='POST', body={'data': person}, **auth)
            self.assertEqual(status, 201, row)
            paper = dict(PAPER, authors=[{'personId': 'alex', 'name': 'A. Test'}])
            self.assertEqual((await request(app, CONTENT+'publications', method='POST', body={'data': paper}, **auth))[0], 201)
            # 禁止新增共用关系。用旧卷中已经存在的共用照片检查兼容性。
            photo = url
            updated = dict(person, bioMarkdown='**Example** [Link](https://example.org/)', portrait=photo)
            payload = {'version': row['version'], 'data': updated}
            path = CONTENT+'people/alex'
            status, error = await request(app, path, method='PUT', body=payload, **auth)
            self.assertEqual((status, error['code']), (422, 'portrait_owner'))
            self.store.change(lambda s:s['people'][0].update(portrait=Person(**updated).model_dump()['portrait']))
            status, saved = await request(app, path, method='PUT', body=payload, **auth)
            self.assertEqual(status, 200, saved)
            self.assertEqual(saved['data']['publicationIds'], ['test'])
            # 成员表单仍持有旧版本。即便文件本身有效，也不能覆盖刚保存的简介。
            status, conflict = await send(app, auth, 'people/alex', person, 'stale.png', image_data(), version=row['version'])
            self.assertEqual((status, conflict['code']), (409, 'version_conflict'))
            status, detail = await request(public_app(), '/api/v1/public/people/alex')
            self.assertEqual(status, 200)
            self.assertEqual(detail['person']['bioMarkdown'], updated['bioMarkdown'])
            self.assertEqual(detail['person']['portrait'], url)
            self.assertEqual(detail['publications'][0]['authors'][0]['personId'], 'alex')
            updated['portrait'] = None
            status, saved = await send(app, auth, 'people/alex', updated, 'new.png', image_data(), version=saved['version'])
            self.assertEqual(status, 200, saved)
            portrait = saved['data']['portrait']
            self.assertTrue(portrait.startswith('/assets/portraits/'))
            self.assertIsInstance(portrait,str)
            self.assertTrue((self.store.root / 'public' / url[1:]).is_file())
            self.assertEqual((await request(app, ADMIN+'references?for=person&personId=alex', **auth))[1]['portraitHistory'], [])
            self.assertEqual((await request(app, ADMIN+'trash', **auth))[1]['total'], 0)
        self.with_app(run)

    def test_paper_file_survives_while_referenced_by_personal_link(self):
        """相同文件用不同站内路径写法时，只有删除最后一个引用才能移入回收站。"""
        async def run(app):
            auth = self.auth(app)
            status, paper = await send(app, auth, 'publications', PAPER, 'paper.pdf', pdf_data())
            self.assertEqual(status, 201, paper)
            url = paper['data']['pdfPath']
            path = self.store.root / 'public' / url.lstrip('/')
            person = dict(PERSON, links=[{'label': 'Selected work', 'url': '.' + url + '#page=2'}])
            status, member = await request(app, CONTENT + 'people', method='POST', body={'data': person}, **auth)
            self.assertEqual(status, 201, member)
            for resource, kept in [('publications/test', True), ('people/alex', False)]:
                status, _ = await request(app, CONTENT + resource + '?version=1', method='DELETE', **auth)
                self.assertEqual(status, 200)
                self.assertEqual(path.is_file(), kept)
                _, trash = await request(app, ADMIN + 'trash', **auth)
                self.assertEqual([item['kind'] for item in trash['items']],
                                 ['publications'] if kept else ['people', 'publications'])
            for item in trash['items']:
                status, body = await request(app, ADMIN+'trash/'+item['id']+'/restore', method='POST', body={}, **auth)
                self.assertEqual(status, 200, body)
                self.assertTrue(path.is_file())
            self.assertEqual(list(path.parent.glob('*.pdf')), [path])
            self.assertEqual(self.store.read(('people',))['people'][0]['links'], person['links'])
        self.with_app(run)

    def test_portrait_upload_checks_existing_profile_links_separately(self):
        """上传有效照片不能掩盖用户资料中失效或类型错误的文件链接。"""
        async def run(app):
            auth = self.auth(app)
            before = self.store.read(include_audit=True)
            other = self.store.root / 'public/assets/linked.webp'
            other.parent.mkdir(parents=True, exist_ok=True)
            other.write_bytes(b'%PDF-1.7')
            data = dict(PERSON, links=[{'label': 'Site', 'url': 'https://example.org'},
                                       {'label': 'Example', 'url': '/assets/linked.webp'}])
            status, result = await send(app, auth, 'people', data, 'portrait.png', image_data())
            self.assertEqual((status, result['code']), (422, 'file_type'))
            self.assertEqual(result['fields'], [['links', 1, 'url']])
            other.unlink()
            status, result = await request(app, CONTENT + 'people', method='POST', body={'data': data}, **auth)
            self.assertEqual((status, result['code']), (422, 'file_missing'))
            self.assertEqual(result['fields'], [['links', 1, 'url']])
            self.assertEqual(self.store.read(include_audit=True), before)
            self.assertFalse(any(other.parent.glob('portraits/**/*.webp')))
        self.with_app(run)

    def test_unauthorized_uploads_and_session_revocation(self):
        async def run(app):
            auth = self.auth(app)
            before = self.store.read(include_audit=True)
            for options,expected in [({},401),({'token':auth['token']},403),({**auth,'origin':'https://example.org'},403)]:
                with patch('lab_backend.application.upload_form', side_effect=AssertionError('权限检查应早于正文解析')):
                    self.assertEqual((await send(app, options, 'assets', GROUP, 'x.png', image_data()))[0], expected)
            self.assertEqual((await request(app, ADMIN+'trash'))[0],401)
            self.assertEqual((await request(app, ADMIN+'media/assets/group'))[0],401)
            self.assertEqual((await request(app, ADMIN+'users/admin1', method='PATCH',body={'active':True,'version':1}, **auth))[1]['version'],1)
            self.assertEqual((await request(app, '/api/v1/auth/session',**auth))[0],200)
            def revoke(resource, media):
                app.state.security.revoke('admin1')
            with patch('lab_backend.content.convert', side_effect=revoke):
                self.assertEqual((await send(app, auth, 'assets', GROUP, 'x.png', image_data()))[0],401)
            self.assertEqual(before, self.store.read(include_audit=True))
            self.assertFalse((self.store.root/'public').exists())
        self.with_app(run)

    def test_snapshot_and_interrupted_file_commit(self):
        async def run(app):
            auth = self.auth(app)
            web=self.store.root/'public'
            web.mkdir()
            (web/'site.json').write_text('{"siteSettings":{"name":"Synthetic Lab"}}')
            with exclusive_lock(self.store.admin_path.parent/'backup.lock', create=True):
                self.assertEqual((await send(app,auth,'assets',GROUP,'x.png',image_data()))[0],409)
            from lab_backend.content import stage_files
            def interrupted(*args):
                stage_files(*args)
                raise OSError
            with patch('lab_backend.content.stage_files',side_effect=interrupted):
                self.assertEqual((await send(app,auth,'assets',GROUP,'x.png',image_data()))[0],503)
            self.assertEqual(list(web.rglob('*.webp')),[])
            self.assertEqual(self.store.read(('assets',))['assets'],[])
            status, row=await send(app,auth,'assets',GROUP,'x.png',image_data())
            self.assertEqual(status,201,row)
            versions=self.root/'versions'
            versions.mkdir()
            bundle=versions/snapshot(self.store,versions)['version']
            with zipfile.ZipFile(bundle/'public.zip') as archive:
                self.assertEqual(json.loads(archive.read('manifest.json'))['managed'],[row['data']['url'][1:]])
                self.assertFalse(any('private/' in path for path in archive.namelist()))
            target=Store(self.root/'restored')
            target.root.mkdir()
            rebuild(target,bundle/'public.zip',bundle/'database.zip',document=bundle/'site.json',apply=True)
            self.assertTrue((target.root/'private/managed.json').is_file())
        self.with_app(run)

    def test_legacy_roles_password_and_filters(self):
        for bad in ('abc12345','aB1!','aaaaaaaa','1234abcde','Password1!'):
            with self.assertRaises(ValidationError):
                strong_password(bad)
        self.assertEqual(strong_password('Test1234'),'Test1234')
        old = Person(**dict(PERSON,role='faculty')).model_dump()
        self.store.change(lambda s:s['people'].append({**old,**new_metadata()}))
        async def run(app):
            auth=self.auth(app)
            admin=(await request(app,CONTENT+'people',**auth))[1]['items'][0]
            self.assertEqual(admin['data']['role'],'professor')
            self.assertEqual(self.public.read(('people',))['people'][0]['role'],'professor')
            self.assertEqual(self.store.read(('people',))['people'][0]['role'],'professor')
            status,_=await request(app, CONTENT+'people/alex',method='PUT',body={'data':dict(old,givenName='Revised'),'version':1},**auth)
            self.assertEqual(status,200)
            self.assertEqual(self.store.read(('people',))['people'][0]['role'],'professor')
            status,_=await request(app, CONTENT+'people/alex',method='PUT',
                body={'data':dict(PERSON,role='unknown'),'version':2},**auth)
            self.assertEqual(status,422)
            self.assertEqual((await request(app,ADMIN+'audit?actor=admin1&action=content.updated',**auth))[1]['total'],1)
            self.assertEqual((await request(app,ADMIN+'audit?start=2099-01-01T00:00:00Z',**auth))[1]['total'],0)
            for n in range(7):
                status,_=await request(app,'/api/v1/auth/login',method='POST',body={'login':'tester','password':'bad'})
                self.assertEqual(status,401 if n<6 else 429)
        self.with_app(run)

    def test_committed_upload_recovers_after_cleanup_is_interrupted(self):
        """模拟 SQL 已提交、写回收清单中断，重试只能收尾，不能回滚成功记录。"""
        async def run(app):
            auth = self.auth(app)
            status, original = await send(app, auth, 'assets', GROUP, 'before.png', image_data())
            self.assertEqual(status, 201)
            web = self.store.root / 'public'
            private = self.store.root / 'private'
            old = web / original['data']['url'][1:]
            from lab_backend.cli import atomic_json
            def fail_once(path, data):
                if path.parent.name == 'trash':
                    raise OSError('synthetic interruption')
                atomic_json(path, data)
            with patch('lab_backend.content.atomic_json', side_effect=fail_once):
                status, error = await send(app, auth, 'assets/group', GROUP, 'next.png', image_data(), version=1)
            self.assertEqual(status, 503, error)
            self.assertNotIn(str(self.store.root), json.dumps(error))
            journal = private / 'upload-journal/pending.json'
            self.assertTrue(journal.exists())
            versions = self.root / 'snapshots'
            versions.mkdir()
            with self.assertRaises(ValueError):
                snapshot(self.store, versions)
            self.assertEqual(list(versions.iterdir()), [])
            return old, journal

        old, journal = self.with_app(run)
        before = self.store.read(include_audit=True)
        archive = self.root / 'audit.csv'
        # 进程已退出，单靠 admin.lock 无法阻止误删恢复需要的事件。
        with self.assertRaises(PendingMedia):
            prune_audit(self.store, archive, keep_days=0)
        with self.assertRaises(PendingMedia):
            self.store.export_audit(archive, cutoff=datetime.now(timezone.utc))
        with self.assertRaises(PendingMedia):
            self.store.replace(before)
        self.assertFalse(archive.exists())
        self.assertEqual(self.store.read(include_audit=True), before)
        self.assertTrue(journal.exists())

        async def restart(app):
            auth = self.auth(app)
            web, private = self.store.root / 'public', self.store.root / 'private'
            self.assertFalse(journal.exists())
            maintain_media(self.store)
            maintain_media(self.store)
            row = self.store.read(('assets',))['assets'][0]
            self.assertEqual(row['version'], 2)
            self.assertTrue((web / row['url'][1:]).is_file())
            self.assertFalse(old.exists())
            self.assertFalse(journal.exists())
            self.assertFalse((private / 'upload-temp/incoming').exists())
            self.assertEqual((await request(app, ADMIN+'trash', **auth))[1]['total'], 1)
            before = self.store.read(include_audit=True)
            code, error = await send(app, auth, 'assets/group', GROUP, 'late.png', image_data(), version=1)
            self.assertEqual((code, error['code']), (409, 'version_conflict'))
            self.assertEqual(self.store.read(include_audit=True), before)
            self.assertEqual(len(list(web.rglob('*.webp'))), 1)
        self.with_app(restart)
        prune_audit(self.store, archive, keep_days=0)
        self.assertTrue(archive.is_file())

    def test_legacy_missing_event_does_not_remove_a_live_file(self):
        """旧卷已先归档时，不能因找不到审计行而删除仍由 SQLite 引用的文件。"""
        async def run(app):
            code, row = await send(app, self.auth(app), 'assets', GROUP, 'photo.png', image_data())
            self.assertEqual(code, 201)
            return row['data']['url'][1:]

        relative = self.with_app(run)
        private = self.store.admin_path.parent
        path = self.store.root / 'public' / relative
        temp = private / 'upload-temp/incoming'
        temp.hardlink_to(path)
        pending = private / 'upload-journal/pending.json'
        pending.write_text(json.dumps({'event': 'archived', 'new': relative, 'retire': {}, 'consume': None}))
        maintain_media(self.store)
        self.assertTrue(path.is_file())
        self.assertFalse(temp.exists())
        self.assertFalse(pending.exists())

    def test_each_reference_must_match_file_type_even_when_shared(self):
        async def run(app):
            auth = self.auth(app)
            status, row = await send(app, auth, 'publications', PAPER, 'paper.pdf', pdf_data())
            self.assertEqual(status, 201, row)
            doc = row['data']['pdfPath']
            root = self.store.root / 'public'
            (root / 'assets/fake.jpg').write_bytes(pdf_data())
            (root / 'assets/fake.pdf').write_bytes(image_data())
            before = self.store.read(include_audit=True)
            for resource, data in (
                    ('assets', dict(GROUP, url=doc)),
                    ('people', dict(PERSON, portrait=doc.replace('.pdf', '%2Epdf') + '?v=1')),
                    ('assets', dict(GROUP, url='https://example.org/image.PDF#page=1')),
                    ('people', dict(PERSON, portrait='/assets/fake.jpg')),
                    ('publications', dict(PAPER, id='other', pdfPath='/assets/fake.pdf'))):
                status, error = await request(app, CONTENT+resource, method='POST', body={'data': data}, **auth)
                self.assertEqual((status, error['code']), (422, 'file_type'))
                self.assertEqual(self.store.read(include_audit=True), before)
            asset = {'id': 'doc', 'url': doc, 'metadata': {'mimeType': 'application/pdf'}}
            self.assertEqual((await request(app, CONTENT+'assets', method='POST', body={'data': asset}, **auth))[0], 201)
            status, error = await request(app, CONTENT+'assets/doc', method='PUT',
                body={'version': 1, 'data': dict(GROUP, id='doc', url=doc)}, **auth)
            self.assertEqual((status, error['code']), (422, 'file_type'))
            self.assertTrue((root / doc[1:]).is_file())
        self.with_app(run)

    def test_initialized_file_is_protected_and_document_restore_is_typed(self):
        """初始文件无管理标识，不可被替换操作从官网目录删除。"""
        async def run(app):
            auth = self.auth(app)
            seed = self.store.root / 'public/assets/papers/2026/Initial.pdf'
            seed.parent.mkdir(parents=True)
            raw = pdf_data()
            seed.write_bytes(raw)
            original = dict(PAPER, id='protected', pdfPath='/assets/papers/2026/Initial.pdf')
            self.assertEqual((await request(app, CONTENT+'publications', method='POST', body={'data':original}, **auth))[0],201)
            status, warning = await send(app, auth, 'publications/protected', original, 'x.pdf', raw,
                                         version=1, pdfName='Updated')
            self.assertEqual((status, warning['code']), (409, 'pdf_duplicate'))
            status, result = await send(app, auth, 'publications/protected', original, 'x.pdf', raw,
                                        version=1, pdfName='Updated', confirmDuplicate='true')
            self.assertEqual(status, 200, result)
            self.assertTrue(seed.is_file())
            self.assertEqual((await request(app, ADMIN+'trash', **auth))[1]['total'],0)
            data = dict(result['data'], pdfPath=None)
            self.assertEqual((await request(app, CONTENT+'publications/protected', method='PUT',
                                            body={'data':data,'version':2}, **auth))[0],200)
            item = (await request(app, ADMIN+'trash', **auth))[1]['items'][0]
            self.assertEqual(item['kind'], 'papers')
            restore = {'restoreId':item['id']}
            self.assertEqual((await send(app, auth, 'people', PERSON, **restore))[0], 422)
            status, doc = await send(app, auth, 'assets', {'id':'doc'}, **restore)
            self.assertEqual(status,201,doc)
            self.assertTrue(doc['data']['url'].startswith('/assets/documents/'))
            self.assertEqual(doc['data']['metadata']['mimeType'],'application/pdf')
            self.assertEqual((await send(app,auth,'assets',{'id':'another'}, **restore))[0],404)
        self.with_app(run)

    def test_session_state_and_password_rules_keep_private_data_out_of_errors(self):
        async def run(app):
            auth = self.auth(app)
            attempt = {'login':'test_007', 'displayName':'Test', 'password':'test_007'}
            before = self.store.read(include_audit=True)
            for value in ('test_007', 'Password123!', 'Test12!', 'A1'+'x'*127):
                status, body, headers = await request(app, ADMIN+'users', method='POST',
                    body=dict(attempt,password=value), include_headers=True, **auth)
                self.assertEqual(status,422)
                self.assertNotIn(value,json.dumps(body))
                self.assertTrue(body['code'])
                self.assertEqual(len(headers[b'x-request-id']),32)
            self.assertEqual(self.store.read(include_audit=True),before)
            status, account = await request(app, ADMIN+'users', method='POST',
                body=dict(attempt,password='Safe_123'), **auth)
            self.assertEqual(status,201)
            state = self.store.read(include_audit=True)
            self.assertTrue(state['users'][-1]['passwordHash'].startswith('$argon2id$'))
            self.assertNotIn('Safe_123',json.dumps(state))
            self.assertNotIn('passwordHash',account)
            self.assertEqual((await request(app,ADMIN+'users/admin1',method='PATCH',
                body={'active':False,'version':1}, **auth))[0],200)
            after = self.store.read(include_audit=True)
            self.assertEqual((await send(app,auth,'assets',GROUP,'x.png',image_data()))[0],401)
            self.assertEqual(self.store.read(include_audit=True),after)
            self.assertFalse((self.store.root/'public').exists())
        self.with_app(run)
