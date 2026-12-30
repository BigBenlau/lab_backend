"""合成的 SQLite10 双库与媒体卷，在临时目录内完成升级、验证、故障注入和恢复。"""
import asyncio
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import test_regressions as base
from lab_backend.auth import audit
from lab_backend.cli import read_backup
from lab_backend.models import (ALL_MODELS, MODELS, Asset, Person, Publication, User, empty_state, new_metadata)
from lab_backend.store import APP_ID, PendingMedia, Store, StoreError, exclusive_lock
from scripts.maintenance import portrait_owner, rebuild
from scripts.upgrade_sqlite import OLD_SCHEMA, UpgradeError, inventory, upgrade, verify_ready, verify_schema

LABELS = {'professor':'PROFESSOR', 'phd_student':'PHD', 'masters_student':'MSC', 'undergraduate':'BSC',
          'postdoc':'POSTDOC', 'research_assistant':'RESEARCH ASSISTANT', 'visiting_researcher':'VISITING RESEARCHER'}
ADMIN = '/api/v1/admin/'
PUBLIC = '/api/v1/public/'
META = {'mimeType':'image/png', 'credit':'Photographer', 'alt':'Remove this', 'caption':'Old portrait'}
STAMP = '2026-01-01T00:00:00+00:00'
EXPIRES = '2099-01-31T00:00:00+00:00'


def put(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj))


def member(i=0, role='phd_student', current=True):
    row = Person(id=f'm{i}', familyName='Lao', givenName='Chon Kit', englishName='Ben' if i % 2 == 0 else '',
                 role=role, alumniSince=None if current else '2026-10').model_dump()
    row.pop('role')
    return {**row, **new_metadata(), 'title':'PhD Alumnus', 'familyName':'Lao','bioMarkdown':'',
            'memberships':[{'role':role,'isCurrent':current}], 'englishName':'Ben' if i % 2 == 0 else ''}


def legacy(key, data):
    row = data.copy()
    if key in MODELS:
        row['_version'] = row.pop('version')
    if key == 'users':
        row.setdefault('authVersion',row['version'])
        row.setdefault('role','admin')
    if key == 'publications':
        row['venue'] = dict(name=row.pop('venueName') or '', shortName=row.pop('venueShortName') or '')
        row['sourceUrl'] = row['sourceUrl'] or ''
        row.pop('tags')
    return row


def seed_v10(root, state, *, site=True):
    """直接创建带职衔的 STRICT 旧表，逐列写入旧格式，特意在 rowid 中保留空隙。"""
    store = Store(root)
    for path in (store.admin_path, store.content_path):
        path.parent.mkdir(parents=True)
        conn = sqlite3.connect(path)
        try:
            conn.execute('PRAGMA user_version=10')
            conn.execute(f'PRAGMA application_id={APP_ID}')
            for key in ALL_MODELS:
                if (key in MODELS) != (path == store.content_path):
                    continue
                definition = OLD_SCHEMA[key]
                conn.execute(f'CREATE TABLE "{key}" ({definition}) STRICT')
                fields = [r[1] for r in conn.execute(f'PRAGMA table_info("{key}")')]
                for i, row in enumerate(state[key]):
                    row = legacy(key,row)
                    values = [json.dumps(row[f]) if isinstance(row[f], (list,dict)) else row[f] for f in fields]
                    conn.execute(f'INSERT INTO "{key}" (rowid, {",".join(fields)}) VALUES (?{",?" * len(fields)})',
                                 (i * 3 + 2, *values))
            conn.commit()
        finally:
            conn.close()
    (root / 'private/admin.lock').touch()
    if site:
        (root / 'public/assets').mkdir(parents=True)
        put(root / 'public/site.json', {'siteSettings':{'name':'Synthetic'}})


class UpgradeTests(unittest.TestCase):
    setUpClass = classmethod(base.RegressionTests.setUpClass.__func__)
    env = base.RegressionTests.env
    with_app = base.RegressionTests.with_app
    add_files = base.RegressionTests.add_files

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='lab-sqlite11-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source, self.target = self.root / 'old', self.root / 'new'
        self.versions, self.review = self.root / 'versions', self.root / 'review.json'
        self.target.mkdir()
        self.versions.mkdir()
        self.store = Store(self.source)
        self.state = empty_state()
        self.user = User(id='admin1', login='tester', displayName='Synthetic', passwordHash=self.password_hash).model_dump()

    def preview(self):
        return upgrade(self.source, self.review)

    def apply(self):
        return upgrade(self.source, self.review, self.target, self.versions, apply=True)

    def migrate(self, *, site=True):
        before = inventory(self.source)
        self.assertFalse(self.preview()['applied'])
        self.assertEqual(inventory(self.source), before)
        result = self.apply()
        self.assertEqual(inventory(self.source), before)
        self.store = Store(self.target)
        if site:
            self.assertTrue(verify_ready(self.source, self.target, self.versions)['ready'])
        return result

    def test_empty_matches_new_schema(self):
        seed_v10(self.source, self.state, site=False)
        self.assertIsNone(self.migrate(site=False)['version'])
        fresh = Store(self.root / 'fresh')
        fresh.initialize()
        with fresh.connection() as a, self.store.connection() as b:
            for conn in (a,b):
                verify_schema(conn, 11)
            expected = {
                'assets':'id url metadata created updated version',
                'people':'id familyName givenName englishName role alumniSince portrait bioMarkdown interests publicEmail links created updated version',
                'publications':'id title authors year type venueName venueShortName tags sourceUrl pdfPath created updated version',
                'users':'id displayName login passwordHash active version createdAt',
                'audit':'id at actor action target result',
            }
            count = 0
            for key in ALL_MODELS:
                schema = 'content' if key in MODELS else 'main'
                sql = f'PRAGMA {schema}.table_info("{key}")'
                left, right = list(a.execute(sql)), list(b.execute(sql))
                self.assertEqual(left,right)
                self.assertEqual({column['name'] for column in right},set(expected[key].split()))
                count += len(right)
            self.assertEqual(count,46)
        self.assertEqual(self.store.read(include_audit=True), empty_state())
        with self.assertRaises(UpgradeError):
            verify_ready(self.source, self.target, self.versions)

    def check_scale(self, people, papers):
        for i in range(people):
            row = member(i, list(LABELS)[i % 7], i % 2 == 0)
            if not i:
                row['memberships'][0]['role'] = 'faculty'
            self.state['people'].append(row)
        for i in range(papers):
            paper = Publication(id=f'p{i}', title=f'Paper {i}', year=2026, authors=[
                {'name':'Original Author', 'personId':f'm{i % people}'}, {'name':'Unlinked'}])
            self.state['publications'].append({**paper.model_dump(), **new_metadata()})
        self.state['users'].append(self.user)
        audit(self.state, 'admin1', 'synthetic.event')
        seed_v10(self.source, self.state)
        result = self.migrate()
        state = self.store.read(include_audit=True)
        self.assertEqual(state['users'], self.state['users'])
        self.assertEqual(state['audit'][:-1], self.state['audit'])
        self.assertEqual(state['publications'], self.state['publications'])
        self.assertEqual(len(state['people']), people)
        self.assertTrue(all(r['familyName']=='LAO' and 'title' not in r for r in state['people']))
        self.assertTrue(set(r['englishName'] for r in state['people']) == {'Ben',None})
        with self.store.connection() as conn:
            rows = list(conn.execute('SELECT rowid FROM content.publications ORDER BY rowid'))
            self.assertEqual([r[0] for r in rows], list(range(2, 3 * papers, 3)))
        with self.env():
            app = base.public_app()
            status, body = asyncio.run(base.request(app, PUBLIC+'people'))
            self.assertEqual(status, 200)
            self.assertEqual([r['id'] for r in body], sorted(r['id'] for r in self.state['people']))
            for r in body:
                self.assertEqual(r['title'], list(LABELS.values())[int(r['id'][1:]) % 7])
            detail = asyncio.run(base.request(app, PUBLIC+'people/m1'))[1]
            self.assertEqual(detail['person']['title'], 'PHD')
            self.assertEqual(detail['person']['alumniSince'], '2026-10')
            self.assertEqual([p['id'] for p in detail['publications']], [f'p{i}' for i in reversed(range(1,papers,people))])
        bundle = self.versions / result['version']
        with zipfile.ZipFile(bundle/'database.zip') as db:
            self.assertEqual(db.comment,b'LABSQL11\x00')
        self.assertEqual(read_backup(bundle/'database.zip'), state)

    def test_expected_scale(self):
        self.check_scale(30, 300)

    def test_beyond_estimate(self):
        self.check_scale(37, 333)

    def test_review_required_and_stale_selection_rejected(self):
        for i, roles in enumerate([[], ['professor','postdoc'], ['visitor']]):
            row = member(i)
            row['memberships'] = [{'role':r, 'isCurrent':False} for r in roles]
            self.state['people'].append(row)
        seed_v10(self.source,self.state)
        self.assertEqual(self.preview()['reviewCount'], 3)
        self.assertEqual(self.review.stat().st_mode & 0o777,0o600)
        report = json.loads(self.review.read_text())
        self.assertEqual([it['key'] for it in report['items']], ['people/m0','people/m1','people/m2'])
        with self.assertRaises(UpgradeError):
            self.apply()
        for item in report['items']:
            item['selection'] = {'role':'postdoc','alumniSince':'2025-10'}
        put(self.review, report)
        changed = self.source/'private/change'
        changed.touch()
        with self.assertRaisesRegex(UpgradeError,'重新预览'):
            self.apply()
        changed.unlink()
        put(self.review,dict(report,items=report['items'][:1]))
        with self.assertRaises(UpgradeError):
            self.apply()
        self.assertFalse(any(self.target.iterdir()))
        put(self.review, report)
        self.apply()
        for r in Store(self.target).read(('people',))['people']:
            self.assertEqual((r['role'],r['alumniSince']),('postdoc','2025-10'))

    def test_alumni_date_cannot_be_silently_changed(self):
        self.state['people'] = [dict(member(),alumniSince='2026-05'),dict(member(1,current=False),alumniSince=None)]
        seed_v10(self.source,self.state)
        self.assertEqual(self.preview()['reviewCount'],2)
        with self.assertRaises(UpgradeError):
            self.apply()
        review = json.loads(self.review.read_text())
        for item in review['items']:
            item['selection'] = dict(role='phd_student',alumniSince=None)
        put(self.review,review)
        with self.assertRaisesRegex(UpgradeError,'旧校友'):
            self.apply()
        review['items'][1]['selection']['alumniSince'] = '2025-09'
        put(self.review,review)
        self.apply()
        self.assertEqual([p['alumniSince'] for p in Store(self.target).read(('people',))['people']],[None,'2025-09'])

    def test_images_documents_history_site_and_rebuild(self):
        self.state['people'] = [dict(member(i),portrait={'url':f'/assets/{i}.png','metadata':META}) for i in range(2)]
        for key,url in [('group','/assets/group.png'), ('plain','/assets/plain.png'), ('paper','/assets/paper.pdf'),
                        ('link','https://example.invalid/page')]:
            row = Asset(id=key,url=url).model_dump()
            row['metadata'].update(alt='Old label', caption='Caption', credit='Author')
            if key == 'group':
                row['metadata']['purpose'] = 'group_photo'
            if key == 'paper':
                row['metadata']['mimeType'] = 'application/pdf'
            self.state['assets'].append({**row,**new_metadata()})
        seed_v10(self.source,self.state)
        self.add_files('0.png','1.png','group.png','plain.png','logo.svg','paper.pdf')
        put(self.source/'public/site.json', {'siteSettings':{'name':'Lab','logoAssetId':'logo'},
            'assets':[{'id':'logo','url':'/assets/logo.svg','alt':'Old logo'}]})
        for i,person in enumerate(self.state['people']):
            self.history(self.source/'private/portraits'/portrait_owner(person), str(i)*32)
        version = self.migrate()['version']
        state = self.store.read(include_audit=True)
        for before,after in zip(self.state['people'],state['people']):
            self.assertEqual(after['portrait'],before['portrait']['url'])
            self.assertEqual(portrait_owner(before), portrait_owner(after))
            item, = (self.target/'private/portraits'/portrait_owner(after)).glob('*.json')
            self.assertEqual(set(json.loads(item.read_text())),{'at','suffix','id'})
        for row in state['assets']:
            meta = row['metadata']
            self.assertNotIn('alt',meta)
            self.assertEqual(meta.get('displayName'),'Old label' if row['id'] in ('link','paper') else None)
            self.assertEqual(meta['caption'],'Caption')
            self.assertEqual(meta.get('credit'),'Author' if row['id'] in ('paper','link') else None)
        self.assertNotIn('"alt"',(self.target/'public/site.json').read_text())
        self.assertEqual(inventory(self.source/'public/assets'),inventory(self.target/'public/assets'))
        restored = Store(self.root/'restored')
        restored.root.mkdir()
        bundle = self.versions/version
        rebuild(restored, bundle/'public.zip', bundle/'database.zip', document=bundle/'site.json',
                expected_version=version, apply=True)
        self.assertEqual(restored.read(),self.store.read())
        for name in ('public','private/portraits'):
            self.assertEqual(inventory(restored.root/name), inventory(self.target/name))
        with zipfile.ZipFile(bundle/'database.zip','a') as db:
            db.comment = b'LABSQL10\x00'
        with self.assertRaisesRegex(ValueError,'版本'):
            read_backup(bundle/'database.zip')

    def history(self, folder, ident):
        put(folder/(ident+'.json'), {'id':ident,'at':STAMP,'metadata':META,'suffix':'.png'})
        os.link(self.source/'public/assets/0.png',folder/(ident+'.png'))

    def test_deleted_people_history_reused_id_and_expiration(self):
        self.state['people'] = [member()]
        self.state['users'] = [self.user]
        seed_v10(self.source,self.state)
        self.add_files('0.png')
        trash = self.source/'private/trash'
        for i in range(2):
            old = dict(member(i), created={'at':STAMP,'by':'old'}, memberships=[],
                       portrait={'url':'/assets/0.png','metadata':META})
            folder = trash/'records'/(str(i)*32)
            put(folder/'record.json',{'row':legacy('people',old), 'people':{},'papers':[], 'files':[]})
            common = {'expiresAt':EXPIRES,'deletedAt':STAMP,'deletedBy':'Synthetic'}
            put(folder/'summary.json',dict(common,id=folder.name,kind='people',category='people',name='Old',size=0))
            self.history(folder/'portraits', 'a'*32)
            photo = trash/(str(i+2)*32)
            os.link(self.source/'public/assets/0.png',photo)
            put(photo.with_suffix('.json'),dict(common,id=photo.name,name='Earlier.png',size=photo.stat().st_size,
                kind='portraits',personId=old['id'],owner=portrait_owner(old),
                photo={'id':'b'*32,'at':STAMP,'metadata':META,'suffix':'.png'}))
        self.assertEqual(self.preview()['reviewCount'],2)
        report = json.loads(self.review.read_text())
        for item in report['items']:
            self.assertTrue(item['key'].startswith('trash/'))
            item['selection'] = {'role':'masters_student','alumniSince':None}
        put(self.review,report)
        self.apply()
        self.store = Store(self.target)
        for path in (self.target/'private/trash').rglob('*.json'):
            text = path.read_text()
            self.assertNotIn('"alt"',text)
            self.assertNotIn('"caption"',text)
            if 'expiresAt' in text:
                self.assertEqual(json.loads(text)['expiresAt'], EXPIRES)
        async def run(app):
            token,session = app.state.security.issue(self.user)
            auth = dict(token=token,csrf=session.csrf)
            async def restore(n):
                return await base.request(app,ADMIN+'trash/'+str(n)*32+'/restore',method='POST',**auth)
            self.assertEqual((await restore(0))[1]['code'],'record_exists')
            self.assertEqual((await restore(2))[1]['code'],'portrait_owner')
            self.assertEqual((await restore(1))[0],200)
            self.assertEqual((await restore(3))[0],200)
            for name,expected in [('m0',set()), ('m1',{'a'*32,'b'*32})]:
                status,data = await base.request(app,ADMIN+'references?for=person&personId='+name,**auth)
                self.assertEqual(status,200)
                self.assertEqual({p['id'] for p in data['portraitHistory']},expected)
            person = (await base.request(base.public_app(),PUBLIC+'people/m1'))[1]['person']
            self.assertEqual(person['title'],'MSC')
        self.with_app(run)

    def test_after_upgrade_create_edit_conflict_delete_restore_and_audit(self):
        self.state['users'] = [self.user]
        seed_v10(self.source,self.state)
        self.migrate()
        async def run(app):
            status, _ = await base.request(app,'/api/v1/auth/login',method='POST',
                                           body={'login':self.user['login'],'password':self.password})
            self.assertEqual(status,200)
            token,session = app.state.security.issue(self.user)
            auth = dict(token=token,csrf=session.csrf)
            endpoint = ADMIN+'content/people'
            data = {'id':'new','familyName':'Lu','givenName':'Sinong','englishName':'Nora',
                    'role':'phd_student'}
            for invalid in [dict(data,title='Text'),dict(data,memberships=[]),
                            dict(data,role='unknown')]:
                self.assertEqual((await base.request(app,endpoint,method='POST',body={'data':invalid},**auth))[0],422)
            status,row = await base.request(app,endpoint,method='POST',body={'data':data},**auth)
            self.assertEqual(status,201)
            self.assertEqual(row['data']['familyName'],'LU')
            data.update(familyName='Lao',givenName='Chon Kit',englishName='Ben')
            for expected in (200,409):
                response = await base.request(app,endpoint+'/new',method='PUT',body={'version':1,'data':data},**auth)
                self.assertEqual(response[0],expected)
            self.assertEqual((await base.request(app,endpoint+'/new?version=2',method='DELETE',**auth))[0],200)
            removed, = (await base.request(app,ADMIN+'trash',**auth))[1]['items']
            self.assertEqual((await base.request(app,ADMIN+'trash/'+removed['id']+'/restore',method='POST',**auth))[0],200)
        self.with_app(run)
        state = self.store.read(include_audit=True)
        self.assertEqual(state['people'][0]['familyName'],'LAO')
        self.assertEqual([r['action'] for r in state['audit']][-4:],
                         ['content.created','content.updated','content.deleted','content.restored'])

    def test_pending_media_journal_and_active_writer(self):
        seed_v10(self.source,self.state)
        for item in ['content/content.db-journal','private/admin.db-mj100','private/admin.db-wal',
                     'private/upload-journal/pending.json']:
            path = self.source/item
            put(path, {'pending':True})
            with self.assertRaises((UpgradeError,PendingMedia)):
                self.preview()
            self.assertTrue(json.loads(path.read_text())['pending'])
            path.unlink()
        with exclusive_lock(self.source/'private/admin.lock'), self.assertRaises(BlockingIOError):
            self.preview()
        self.assertFalse(self.review.exists())

    def test_mixed_versions_wrong_schema_and_corrupt_database(self):
        seed_v10(self.source,self.state)
        with self.assertRaises(StoreError):
            self.store.read()
        conn = sqlite3.connect(self.store.content_path)
        try:
            conn.execute('PRAGMA user_version=11')
            with self.assertRaises(UpgradeError):
                self.preview()
            conn.execute('PRAGMA user_version=10')
            conn.execute('ALTER TABLE people ADD COLUMN unwanted TEXT')
            with self.assertRaises(UpgradeError):
                self.preview()
        finally:
            conn.close()
        self.store.content_path.write_bytes(b'broken')
        with self.assertRaises(StoreError):
            self.preview()

    def test_missing_and_corrupt_images(self):
        self.state['people'] = [dict(member(),portrait={'url':'/assets/0.png','metadata':META})]
        seed_v10(self.source,self.state)
        with self.assertRaises(ValueError):
            self.preview()
        (self.source/'public/assets/0.png').write_bytes(b'not a picture')
        with self.assertRaises(ValueError):
            self.preview()

    def test_interrupted_upgrade_disk_full_and_overlapping_directories(self):
        seed_v10(self.source,self.state)
        self.preview()
        before = inventory(self.source)
        with self.assertRaises(UpgradeError):
            upgrade(self.source,self.review,self.source,self.versions,apply=True)
        with patch('scripts.upgrade_sqlite.shutil.disk_usage') as usage:
            usage.return_value.free = 0
            with self.assertRaisesRegex(UpgradeError,'空间'):
                self.apply()
        for name, error in [('verify_backup',InterruptedError),('clone',OSError(28,'No space left'))]:
            with patch('scripts.upgrade_sqlite.'+name,side_effect=error), self.assertRaises(OSError):
                self.apply()
            self.assertEqual(before,inventory(self.source))
            self.assertFalse(any(self.target.iterdir()))
            with self.assertRaises(ValueError):
                verify_ready(self.source,self.target,self.versions)

    def test_repeat_upgrade_and_tamper_rejected(self):
        seed_v10(self.source,self.state)
        self.migrate()
        before = inventory(self.target)
        with self.assertRaises(ValueError):
            self.apply()
        with self.assertRaises(UpgradeError):
            upgrade(self.target,self.root/'second.json')
        self.assertEqual(before,inventory(self.target))
        (self.target/'private/managed.json').write_text('[]')
        with self.assertRaises(UpgradeError):
            verify_ready(self.source,self.target,self.versions)

    def test_business_capacity_and_orphan_author(self):
        self.state['people'] = [dict(member(),bioMarkdown='x'*45000,interests=['字'*500]*100)]
        seed_v10(self.source,self.state)
        with patch('lab_backend.store.MAX_REQUEST',8192), self.assertRaisesRegex(ValueError,'單筆'):
            self.preview()
        with patch('scripts.upgrade_sqlite.MAX_FILE',1024), self.assertRaisesRegex(UpgradeError,'容量'):
            self.preview()
        with sqlite3.connect(self.store.content_path) as conn:
            conn.execute("INSERT INTO publications VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                         (json.dumps(member()['created']),json.dumps(member()['updated']),'p','','Title',
                          '[{"name":"Person","personId":"missing"}]',2026,'journal','{"name":"","shortName":""}',None,1))
        conn.close()
        with self.assertRaisesRegex(ValueError,'關聯'):
            self.preview()

    def test_process_exits_after_database_conversion(self):
        """子程序在副本提交后直接退出，不运行清理逻辑，留下的目录不可切换或覆写。"""
        seed_v10(self.source,self.state)
        self.preview()
        before = inventory(self.source)
        program = """
import os, sys
from pathlib import Path
from scripts import upgrade_sqlite
upgrade_sqlite.verify_backup = lambda *args: os._exit(72)
upgrade_sqlite.upgrade(*map(Path,sys.argv[1:]), apply=True)
"""
        result = subprocess.run([sys.executable,'-c',program,self.source,self.review,self.target,self.versions],
                                cwd=base.ROOT,capture_output=True,timeout=20)
        self.assertEqual(result.returncode,72)
        self.assertEqual(before,inventory(self.source))
        self.assertTrue(any(self.target.iterdir()))
        self.assertFalse((self.target/'content/content.db').exists())
        with self.assertRaises(ValueError):
            verify_ready(self.source,self.target,self.versions)
        with self.assertRaises(ValueError):
            self.apply()

    def test_backup_replaced_before_activation(self):
        seed_v10(self.source,self.state)
        result = self.migrate()
        (self.versions/result['version']/'site.json').write_bytes(b'{}')
        with self.assertRaisesRegex(UpgradeError,'配对备份'):
            verify_ready(self.source,self.target,self.versions)

    def test_private_cli_review_and_no_overwrite(self):
        self.state['people'] = [dict(member(),memberships=[])]
        seed_v10(self.source,self.state)
        args = [sys.executable,'scripts/upgrade_sqlite.py',self.source,'--review',self.review]
        for extra in ([],[],['--apply','--target',self.target,'--versions',self.versions]):
            prior = self.review.exists()
            result = subprocess.run(args+extra,cwd=base.ROOT,capture_output=True,text=True,timeout=20)
            self.assertEqual(result.returncode == 0,not prior)
            self.assertNotIn('Chon Kit',result.stdout+result.stderr)
            if not prior:
                self.assertEqual(json.loads(result.stdout)['reviewCount'],1)
        self.assertFalse(any(self.target.iterdir()))

    def test_trashed_group_and_shared_file_preserve_links(self):
        seed_v10(self.source,self.state)
        self.add_files('group.webp')
        path = self.source/'private/trash/records'/('f'*32)
        path.mkdir(parents=True)
        picture = self.source/'public/assets/group.webp'
        os.link(picture,path/'0')
        relative = 'assets/groups/'+'a'*32+'.webp'
        row = dict(id='asset',url='/'+relative,metadata=dict(META,purpose='group_photo',mimeType='image/webp'),
                   **new_metadata())
        put(path/'summary.json',dict(id=path.name, name='Old',kind='assets',category='images',size=picture.stat().st_size,
                                    deletedAt=STAMP,deletedBy='Synthetic',expiresAt=EXPIRES,groupPhoto=True))
        put(path/'record.json',dict(row=legacy('assets',row),files=[relative],people={},papers=[]))
        self.migrate()
        moved = self.target/path.relative_to(self.source)
        meta = json.loads((moved/'record.json').read_text())['row']['metadata']
        self.assertEqual(meta,{'mimeType':'image/webp','caption':'Old portrait','purpose':'group_photo','takenAt':None})
        self.assertEqual(json.loads((moved/'summary.json').read_text())['name'],'Old portrait')
        self.assertTrue((moved/'0').samefile(self.target/'public/assets/group.webp'))
        self.assertFalse((moved/'0').samefile(picture))

    def test_missing_history_metadata_or_trash_binary_blocks_copy(self):
        self.state['people'] = [member()]
        seed_v10(self.source,self.state)
        self.add_files('0.png')
        folder = self.source/'private/portraits'/portrait_owner(self.state['people'][0])
        self.history(folder,'a'*32)
        metadata = folder/('a'*32+'.json')
        original = metadata.read_bytes()
        metadata.unlink()
        with self.assertRaisesRegex(UpgradeError,'配对'):
            self.preview()
        metadata.write_bytes(original)
        put(self.source/'private/trash'/('f'*32+'.json'),{'id':'f'*32,'kind':'portraits'})
        with self.assertRaises(ValueError):
            self.preview()

    def test_future_month_requires_review_in_both_live_and_deleted_people(self):
        with patch('lab_backend.models.lab_month',return_value='2026-12'):
            old=dict(member(current=False),alumniSince='2027-01')
            self.state['people']=[old]
            seed_v10(self.source,self.state)
            folder=self.source/'private/trash/records'/('a'*32)
            put(folder/'record.json',dict(row=legacy('people',dict(old,id='removed')),people={},papers=[],files=[]))
            put(folder/'summary.json',dict(id=folder.name,kind='people',category='people',name='Old',size=0,
                expiresAt=EXPIRES,deletedAt=STAMP,deletedBy='Synthetic'))
            before=inventory(self.source)
            self.assertEqual(self.preview()['reviewCount'],2)
            report=json.loads(self.review.read_text())
            for item in report['items']:
                self.assertIn('毕业／离组年月不能晚于当前月份',item['reasons'])
                item['selection']=dict(role='phd_student',alumniSince='2027-02')
            put(self.review,report)
            with self.assertRaises(ValueError):
                self.apply()
            self.assertFalse(any(self.target.iterdir()))
            for item in report['items']:
                item['selection']['alumniSince']='2026-12'
            put(self.review,report)
            self.apply()
            self.assertEqual(inventory(self.source),before)
            self.assertEqual(Store(self.target).read(('people',))['people'][0]['alumniSince'],'2026-12')
            saved=json.loads((self.target/folder.relative_to(self.source)/'record.json').read_text())
            self.assertEqual(saved['row']['alumniSince'],'2026-12')

    def test_merge_admin_versions_no_promotion_or_reset_and_check_constraints(self):
        self.state['users']=[dict(self.user,authVersion=9,version=4),
                             dict(self.user,id='other',login='second',authVersion=3,version=17,active=False)]
        self.state['people']=[dict(member(),version=12)]
        seed_v10(self.source,self.state)
        with self.store.connection(write=True,initializing=True) as conn:
            conn.execute('PRAGMA ignore_check_constraints=ON')
            conn.execute("UPDATE users SET role='unknown' WHERE id='admin1'")
        with self.assertRaises(UpgradeError):
            self.preview()
        with self.store.connection(write=True,initializing=True) as conn:
            conn.execute("UPDATE users SET role='admin'")
        self.migrate()
        state=self.store.read()
        self.assertEqual([(u['active'],u['version'],u['passwordHash']) for u in state['users']],
                         [(True,9,self.password_hash),(False,17,self.password_hash)])
        self.assertEqual(state['people'][0]['version'],12)
        for sql in ["UPDATE content.people SET role='faculty'","UPDATE content.people SET role=NULL",
                    "UPDATE content.people SET version=0","UPDATE main.users SET version=-1"]:
            with self.assertRaises(StoreError), self.store.connection(write=True) as conn:
                conn.execute(sql)
        original=self.store.read(include_audit=True)
        def edit(state):
            state['people'][0].update(givenName='Changed',version=13)
            state['users'][0]['version']+=1
            audit(state,'admin1','synthetic.rollback')
        def fail(before,after):
            raise RuntimeError('simulated precommit failure')
        with self.assertRaises(RuntimeError):
            self.store.change(edit,before_commit=fail)
        self.assertEqual(self.store.read(include_audit=True),original)

    def test_symlink_in_source_or_target_cannot_escape(self):
        seed_v10(self.source,self.state)
        link=self.source/'public/assets/unexpected'
        link.symlink_to(self.root/'versions')
        with self.assertRaisesRegex(UpgradeError,'符号链接'):
            self.preview()
        link.unlink()
        self.preview()
        redirected=self.root/'redirected'
        redirected.symlink_to(self.target)
        with self.assertRaises(UpgradeError):
            upgrade(self.source,self.review,redirected,self.versions,apply=True)
        self.assertFalse(any(self.target.iterdir()))

    def test_split_venue_nulls_tags_csv_and_rebuild_preserve_signatures(self):
        row=Publication(id='paper',year=2026,title='Synthetic',venueName='Annual Meeting',venueShortName='AM',
                        authors=[{'name':'Original, Signature','personId':'m0'}]).model_dump()
        self.state['people']=[dict(member(),englishName='   ',publicEmail=' ',bioMarkdown='\t')]
        self.state['publications']=[{**row,**new_metadata()}]
        self.state['users']=[self.user]
        seed_v10(self.source,self.state)
        self.migrate()
        state=self.store.read()
        self.assertEqual(state['publications'],self.state['publications'])
        for field in ('englishName','bioMarkdown','publicEmail','portrait','alumniSince'):
            self.assertIsNone(state['people'][0][field])
        async def run(app):
            token,session=app.state.security.issue(self.user)
            auth=dict(token=token,csrf=session.csrf)
            data=dict(row,tags=[' Privacy ','privacy','  ','ML','mL','A & B'],venueName=' ',
                      venueShortName='\t',pdfPath=' ',sourceUrl='')
            status,record=await base.request(app,ADMIN+'content/publications/paper',method='PUT',
                body={'data':data,'version':1},**auth)
            self.assertEqual((status,record['version']),(200,2))
            self.assertEqual(record['data']['tags'],['Privacy','ML','A & B'])
            for key in ('venueName','venueShortName','pdfPath','sourceUrl'):
                self.assertIsNone(record['data'][key])
            refs=(await base.request(app,ADMIN+'references?for=publication',**auth))[1]
            self.assertEqual(refs['publications'][0]['tags'],record['data']['tags'])
            self.assertEqual((await base.request(base.public_app(),PUBLIC+'publications'))[1],[record['data']])
        self.with_app(run)
        from lab_backend.cli import import_csv
        from lab_backend.store import encode_csv
        from scripts.maintenance import snapshot
        batch=self.root/'csv'
        batch.mkdir()
        (batch/'publications.csv').write_text(encode_csv('publications',
            [dict(row,id='later',tags=[' ML','ml ','Privacy'])],private=False))
        import_csv(self.store,batch,apply=True)
        expected=self.store.read()['publications']
        self.assertEqual(expected[1]['tags'],['ML','Privacy'])
        bundle=self.versions/snapshot(self.store,self.versions)['version']
        copy=Store(self.root/'rebuilt')
        copy.root.mkdir()
        rebuild(copy,bundle/'public.zip',bundle/'database.zip',document=bundle/'site.json',apply=True)
        self.assertEqual(copy.read()['publications'],expected)

    def test_interrupted_final_directory_move_cannot_expose_a_live_site(self):
        self.state['users']=[self.user]
        self.state['people']=[member()]
        seed_v10(self.source,self.state)
        self.preview()
        before=inventory(self.source)
        move=Path.rename
        def stop_at_content(path,destination):
            if destination == self.target/'content':
                self.assertTrue((self.target/'private/upgrade-11.json').is_file())
                raise InterruptedError('simulated interruption before final rename')
            return move(path,destination)
        with patch.object(Path,'rename',stop_at_content),self.assertRaises(InterruptedError):
            self.apply()
        self.assertEqual(before,inventory(self.source))
        for public in (False,True):
            with self.assertRaises(StoreError):
                Store(self.target,public=public).read(('people',))
        with self.assertRaises((UpgradeError,ValueError,OSError)):
            verify_ready(self.source,self.target,self.versions)
        with self.assertRaises(ValueError):
            self.apply()

    def test_recycled_paper_restores_split_venue_author_and_version(self):
        person=member()
        self.state['people']=[person]
        self.state['users']=[self.user]
        seed_v10(self.source,self.state)
        data=Publication(id='article',title='Paper',type='workshop',year=2026,
                         venueName='Workshop',venueShortName='WS',
                         authors=[{'name':'Original','personId':'m0'},{'name':'Guest'}]).model_dump()
        folder=self.source/'private/trash/records'/('c'*32)
        row={**data,**new_metadata(),'version':5}
        put(folder/'record.json',dict(row=legacy('publications',row),files=[],papers=[],people={'m0':person['created']}))
        put(folder/'summary.json',dict(id=folder.name,kind='publications',category='publications',name='Paper',
            size=0,expiresAt=EXPIRES,deletedAt=STAMP,deletedBy='Synthetic'))
        self.migrate()
        async def run(app):
            token,session=app.state.security.issue(self.user)
            auth=dict(token=token,csrf=session.csrf)
            status,page=await base.request(app,ADMIN+'trash?id='+folder.name,**auth)
            self.assertEqual(status,200)
            self.assertEqual(page['items'][0]['data'],data)
            status,_=await base.request(app,ADMIN+'trash/'+folder.name+'/restore',method='POST',**auth)
            self.assertEqual(status,200)
            saved=self.store.read(('publications',))['publications'][0]
            self.assertEqual(saved['version'],6)
            self.assertEqual({k:saved[k] for k in data},data)
        self.with_app(run)
