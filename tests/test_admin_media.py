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
from scripts.maintenance import snapshot, rebuild

ADMIN = '/api/v1/admin/'
CONTENT = ADMIN + 'content/'
PAPER = {'id': 'test', 'year': 2026, 'title': 'Secure Communication in Mobile Networks',
         'venue': {'shortName': 'CCS'}, 'authors': [{'name': 'A. Researcher'}]}
PERSON = {'id': 'alex', 'givenName': 'Alex', 'familyName': 'Test'}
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
        async def run(app):
            auth = self.auth(app)
            status, row = await send(app, auth, 'people', PERSON, 'profile.png', image_data())
            self.assertEqual(status, 201, row)
            photo = row['data']['portrait']
            path = self.store.root / 'public' / photo['url'][1:]
            with Image.open(path) as im:
                self.assertEqual(im.size, (1200,600))
                self.assertEqual(im.format, 'WEBP')
            await request(app, CONTENT+'people', method='POST', body={'data': dict(PERSON, id='shared',portrait=photo)}, **auth)
            for ident in ('alex','shared'):
                self.assertEqual((await request(app, CONTENT+'people/'+ident+'?version=1',method='DELETE', **auth))[0],200)
                self.assertEqual(path.exists(), ident=='alex')
            _, trash = await request(app, ADMIN+'trash', **auth)
            self.assertEqual(trash['total'], 1)
            item = trash['items'][0]
            self.assertEqual((await request(app, ADMIN+'media/trash/'+item['id']))[0],401)
            self.assertEqual((await request(app, ADMIN+'media/trash/'+item['id'], **auth))[0],200)
            status, row = await send(app, auth, 'assets', GROUP, restoreId=item['id'])
            self.assertEqual(status, 201, row)
            self.assertEqual((await request(app, ADMIN+'trash', **auth))[1]['items'],[])
            self.assertEqual((await request(public_app(), '/api/v1/public/home'))[1]['assets'][0]['url'],row['data']['url'])
            await request(app, CONTENT+'assets/group?version=1',method='DELETE', **auth)
            meta = next((self.store.root/'private/trash').glob('*.json'))
            entry = json.loads(meta.read_text())
            entry['expiresAt'] = (datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat()
            meta.write_text(json.dumps(entry))
            maintain_media(self.store)
            self.assertFalse(meta.exists())
            self.assertFalse(meta.with_suffix('').exists())
        self.with_app(run)

    def test_profile_reuses_member_version_and_shared_asset(self):
        """个人主页和成员表单操作同一条记录。换照片不能删掉资产、覆写并发编辑或破坏论文反查。"""
        async def run(app):
            auth = self.auth(app)
            status, asset = await send(app, auth, 'assets', GROUP, 'group.png', image_data())
            self.assertEqual(status, 201, asset)
            url = asset['data']['url']
            person = dict(PERSON, title='Professor', interests=['Example'],
                          memberships=[{'role': 'professor', 'isCurrent': True}])
            status, row = await request(app, CONTENT + 'people', method='POST', body={'data': person}, **auth)
            self.assertEqual(status, 201, row)
            paper = dict(PAPER, authors=[{'personId': 'alex', 'name': 'A. Test'}])
            self.assertEqual((await request(app, CONTENT+'publications', method='POST', body={'data': paper}, **auth))[0], 201)
            # 资产中的 purpose 不能写进成员照片。在两个入口上都用相同的提交版本。
            photo = {'url': url, 'metadata': {'alt': 'Profile', 'mimeType': 'image/webp'}}
            updated = dict(person, bioMarkdown='**Example** [Link](https://example.org/)', portrait=photo)
            payload = {'version': row['version'], 'data': updated}
            path = CONTENT+'people/alex'
            status, saved = await request(app, path, method='PUT', body=payload, **auth)
            self.assertEqual(status, 200, saved)
            self.assertEqual(saved['data']['publicationIds'], ['test'])
            # 成员表单仍持有旧版本。即便文件本身有效，也不能覆盖刚保存的简介。
            status, conflict = await send(app, auth, 'people/alex', person, 'stale.png', image_data(), version=row['version'])
            self.assertEqual((status, conflict['code']), (409, 'version_conflict'))
            status, detail = await request(public_app(), '/api/v1/public/people/alex')
            self.assertEqual(status, 200)
            self.assertEqual(detail['person']['bioMarkdown'], updated['bioMarkdown'])
            self.assertEqual(detail['person']['portrait']['url'], url)
            self.assertEqual(detail['publications'][0]['authors'][0]['personId'], 'alex')
            updated['portrait'] = {'url': '/assets/pending', 'metadata': {'alt': 'New photo'}}
            status, saved = await send(app, auth, 'people/alex', updated, 'new.png', image_data(), version=saved['version'])
            self.assertEqual(status, 200, saved)
            portrait = saved['data']['portrait']
            self.assertTrue(portrait['url'].startswith('/assets/portraits/'))
            self.assertEqual(portrait['metadata']['alt'], 'New photo')
            self.assertTrue((self.store.root / 'public' / url[1:]).is_file())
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
                self.assertEqual([item['name'] for item in trash['items']], [] if kept else [path.name])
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
            self.assertFalse(any(other.parent.glob('portraits/*.webp')))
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
        old = Person(**PERSON,memberships=[{'role':'faculty'}]).model_dump()
        self.store.change(lambda s:s['people'].append({**old,**new_metadata()}))
        async def run(app):
            auth=self.auth(app)
            admin=(await request(app,CONTENT+'people',**auth))[1]['items'][0]
            self.assertEqual(admin['data']['memberships'][0]['role'],'professor')
            self.assertEqual(self.public.read(('people',))['people'][0]['memberships'][0]['role'],'professor')
            self.assertEqual(self.store.read(('people',))['people'][0]['memberships'][0]['role'],'faculty')
            status,_=await request(app, CONTENT+'people/alex',method='PUT',body={'data':old,'version':1},**auth)
            self.assertEqual(status,200)
            self.assertEqual(self.store.read(('people',))['people'][0]['memberships'][0]['role'],'professor')
            status,_=await request(app, CONTENT+'people/alex',method='PUT',
                body={'data':dict(PERSON,memberships=[{'role':'unknown'}]),'version':2},**auth)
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
            self.assertEqual(row['_version'], 2)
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
                    ('people', dict(PERSON, portrait={'url': doc.replace('.pdf', '%2Epdf') + '?v=1'})),
                    ('assets', dict(GROUP, url='https://example.org/image.PDF#page=1')),
                    ('people', dict(PERSON, portrait={'url': '/assets/fake.jpg'})),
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
