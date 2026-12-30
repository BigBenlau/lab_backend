"""SQLite11 双入口回归。只操作临时库，所有请求直接交给 ASGI。"""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

import test_admin_media as media
import test_regressions as base
from fixtures import state_from_sample
from lab_backend.application import public_app
from lab_backend.cli import import_csv
from lab_backend.models import Asset, Person, Publication, new_metadata
from lab_backend.store import Store, StoreError, columns, json_size, table_schema
from scripts.maintenance import rebuild, snapshot
from scripts.prepare_initial_data import convert
from test_regressions import request

ADMIN = '/api/v1/admin'
CONTENT = ADMIN + '/content/'
PUBLIC = '/api/v1/public/'
DEGREES = {'undergraduate': 'BSC', 'masters_student': 'MSC', 'phd_student': 'PHD'}
MEMBER = dict(id='p', familyName='Lao', givenName='Chon Kit', englishName='Ben', role='phd_student')
PAPER = dict(id='a', title='Example', year=2025, authors=[dict(name='C. Lao', personId='p'), dict(name='External')])


class SQLite11APITests(unittest.TestCase):
    setUpClass = classmethod(base.RegressionTests.setUpClass.__func__)
    setUp = base.RegressionTests.setUp
    env = base.RegressionTests.env
    with_app = base.RegressionTests.with_app
    auth = media.MediaTests.auth

    def test_initial_source_and_frontend_examples_match_real_responses(self):
        # 旧格式只交给首次转换器，官网示例必须与转换后实际查询结果完全一致。
        source = json.loads(Path(__file__).with_name('legacy_source').joinpath('example.json').read_text())
        demo, _ = convert(source)
        self.assertEqual((demo['people'], demo['publications']), ([], []))
        for resource in ('people', 'publications', 'opportunities'):
            for row in source[resource]:
                row.update(publishState='published', isDemo=False, publishedAt='2021-01-01T00:00:00Z')
        rows, _ = convert(source)
        state = state_from_sample(rows)
        self.store.change(lambda s: s.update({key: state[key] for key in rows}))
        expected = json.loads((base.ROOT / 'public_frontend/contracts/example.json').read_text())

        async def run(app):
            public = public_app()
            for key, path in [('home', 'home'), ('people', 'people'), ('detail', 'people/person-alex'),
                              ('publications', 'publications')]:
                self.assertEqual(await request(public, PUBLIC + path), (200, expected[key]))
        self.with_app(run)

    def test_admin_rejects_old_account_columns_even_with_version_11(self):
        async def run(app):
            auth = self.auth(app)
            with self.store.connection(write=True, content=False) as conn:
                conn.execute("ALTER TABLE users ADD COLUMN role TEXT DEFAULT 'guest'")
            for path in ('/readyz', ADMIN + '/users', '/api/v1/auth/session'):
                status, error = await request(app, path, **auth)
                self.assertEqual(status, 503)
                self.assertNotIn('guest', str(error))
            status, _, headers = await request(app, '/api/v1/auth/login', method='POST', include_headers=True,
                                               body=dict(login=self.user['login'], password=self.password))
            self.assertEqual(status, 503)
            self.assertNotIn(b'set-cookie', headers)
            self.assertEqual(await request(public_app(), PUBLIC + 'people'), (200, []))
        self.with_app(run)

    def test_content_mismatch_blocks_readiness_and_writes_without_repair(self):
        async def run(app):
            public, auth = public_app(), self.auth(app)
            with self.store.connection(write=True) as conn:
                conn.execute('ALTER TABLE content.publications RENAME COLUMN version TO _version')
            for api in (app, public):
                self.assertEqual((await request(api, '/healthz'))[0], 200)
                self.assertEqual((await request(api, '/readyz'))[0], 503)
            self.assertEqual((await request(public, PUBLIC + 'publications'))[0], 503)
            status, error = await request(app, CONTENT + 'people', method='POST', body={'data': MEMBER}, **auth)
            self.assertEqual(status, 503)
            self.assertNotIn('_version', str(error))
            with closing(sqlite3.connect(self.store.content_path)) as conn:
                self.assertEqual(conn.execute('SELECT count(*) FROM people').fetchone()[0], 0)
                self.assertIn('_version', {r[1] for r in conn.execute('PRAGMA table_info(publications)')})
            self.assertEqual(self.store.read_audit()['total'], 0)
            with self.assertRaises(StoreError):
                async with public.router.lifespan_context(public):
                    self.fail('结构不符时不能启动')
        self.with_app(run)

    def test_column_order_is_immaterial_but_constraints_must_match(self):
        order = list(reversed(columns('people')))
        with self.store.connection(write=True) as conn:
            conn.execute('DROP TABLE content.people')
            conn.execute(f'CREATE TABLE content.people ({table_schema("people", order)}) STRICT')
        self.assertEqual(self.public.read(('people',)), {'people': []})
        with self.store.connection(write=True) as conn:
            conn.execute('DROP TABLE content.people')
            definition = table_schema('people').replace(' CHECK ("version" >= 1)', '')
            conn.execute(f'CREATE TABLE content.people ({definition}) STRICT')
        with self.assertRaises(StoreError):
            self.public.read(('people',))

    def test_validation_returns_only_the_current_form_field(self):
        async def run(app):
            auth = self.auth(app)
            cases = [
                ('people', dict(MEMBER, portrait={'url': '/assets/a.jpg'}), ['portrait']),
                ('people', dict(MEMBER, portrait='file:///invalid'), ['portrait']),
                ('people', dict(MEMBER, links=[dict(label='Docs', url='file:///invalid')]), ['links', 0, 'url']),
                ('people', dict(MEMBER, memberships=[]), []),
                ('people', dict(MEMBER, role='BSC'), ['role']),
                ('publications', dict(PAPER, tags=['One', 42]), ['tags', 1]),
                ('publications', dict(PAPER, venue={}), []),
                ('assets', dict(id='a', url='/assets/a.jpg', metadata={'private-extra': 'private-value'}), ['metadata']),
                ('assets', dict(id='a', url='/assets/a.jpg', metadata={'caption': 42}), ['metadata', 'caption']),
            ]
            for resource, data, path in cases:
                with self.subTest(resource=resource, field=path):
                    status, error = await request(app, CONTENT + resource, method='POST', body={'data': data}, **auth)
                    self.assertEqual(status, 422)
                    self.assertEqual(error['fields'], [['body', 'data', *path]])
                    self.assertNotIn('private-', str(error))
            status, error = await request(app, CONTENT + 'people/p', method='PUT', **auth,
                                          body={'data': {'removePortraitId': 'invalid'}, 'version': 1})
            self.assertEqual((status, error['fields']), (422, [['body', 'data', 'removePortraitId']]))
            # 其他资源的合法请求体也不能触发 PDF 或图片转换。
            with patch('lab_backend.content.convert') as convert, patch.object(app.state.store, 'change') as change:
                status, error = await media.send(app, auth, 'people', PAPER, 'sample.png', b'example')
                self.assertEqual((status, error['fields']), (422, [['body', 'data']]))
                convert.assert_not_called()
                change.assert_not_called()
            self.assertEqual(self.store.read_audit()['total'], 0)
        self.with_app(run)

    def test_student_titles_follow_role_while_status_follows_graduation(self):
        # 让同一人经历在读、毕业和清空年月，逐次比较管理写入、公开响应与官网预览。
        web = self.store.root / 'public'
        web.mkdir(exist_ok=True)
        (web / 'site.json').write_text('{"siteSettings":{"name":"Synthetic Lab"}}')
        bio = 'PhD alumnus · October 2026.\n\n**Original** [link](https://example.invalid)'

        async def run(app):
            auth, public = self.auth(app), public_app()
            for index, (role, title) in enumerate(DEGREES.items()):
                person_id = f'student{index}'
                for version, month in enumerate((None, '2024-06', None)):
                    with self.subTest(role=role, month=month, version=version):
                        data = dict(MEMBER, id=person_id, role=role, alumniSince=month, bioMarkdown=bio)
                        path = CONTENT + 'people'
                        if version:
                            status, row = await request(app, path+'/'+person_id, method='PUT',
                                                        body=dict(data=data, version=version), **auth)
                            self.assertEqual(status, 200)
                        else:
                            status, row = await request(app, path, method='POST', body=dict(data=data), **auth)
                            self.assertEqual(status, 201)
                        self.assertEqual((row['data']['role'], row['version']), (role, version+1))
                        with self.store.connection() as conn:
                            stored = conn.execute('SELECT role, alumniSince, bioMarkdown FROM content.people WHERE id=?',
                                                  (person_id,)).fetchone()
                            self.assertEqual(tuple(stored), (role, month, bio))
                        people = (await request(public, PUBLIC+'people'))[1]
                        summary = next(p for p in people if p['id'] == person_id)
                        detail = (await request(public, PUBLIC+'people/'+person_id))[1]['person']
                        preview = (await request(app, ADMIN+'/homepage', **auth))[1]['preview']['people']
                        self.assertEqual(next(p for p in preview if p['id'] == person_id), detail)
                        self.assertEqual(detail['bioMarkdown'], bio)
                        for person in (summary, detail):
                            self.assertEqual((person['title'], person['status'], person['alumniSince']),
                                             (title, 'alumni' if month else 'member', month))
                            self.assertNotIn('role', person)
        self.with_app(run)

    def test_student_role_codes_survive_csv_and_full_backup(self):
        expected = {f'student{i}': role for i, role in enumerate(DEGREES)}
        rows = [Person(**dict(MEMBER, id=key, role=role)).model_dump() for key, role in expected.items()]
        batch = base.RegressionTests.csv_batch(self, rows)
        import_csv(self.store, batch)
        self.assertEqual(self.store.read(('people',))['people'], [])
        import_csv(self.store, batch, apply=True)
        web = self.store.root / 'public'
        (web / 'assets').mkdir(parents=True, exist_ok=True)
        (web / 'site.json').write_text('{"siteSettings":{"name":"Synthetic Lab"}}')
        versions = self.root / 'versions'
        versions.mkdir()
        bundle = versions / snapshot(self.store, versions)['version']
        restored = Store(self.root / 'restored')
        restored.root.mkdir()
        rebuild(restored, bundle/'public.zip', bundle/'database.zip', document=bundle/'site.json', apply=True)
        for store in (self.store, restored):
            members = store.read(('people',))['people']
            self.assertEqual({p['id']: p['role'] for p in members}, expected)
            self.assertTrue(all('title' not in p for p in members))

    def test_current_write_models_and_public_projections(self):
        async def run(app):
            auth, public = self.auth(app), public_app()
            person = dict(MEMBER, alumniSince='2024-06', publicEmail='  ')
            paper = dict(PAPER, tags=[' Science ', 'SCIENCE', 'AI'], venueName='Journal', venueShortName='  ')
            for resource, data in [('people', person), ('publications', paper)]:
                status, row = await request(app, CONTENT + resource, method='POST', body={'data': data}, **auth)
                self.assertEqual(status, 201)
                self.assertEqual(set(row), {'version', 'created', 'updated', 'data'})
                self.assertEqual(row['version'], 1)
                self.assertNotIn('version', row['data'])
            refs = (await request(app, ADMIN + '/references?for=publication', **auth))[1]
            self.assertEqual(refs['publications'][0]['tags'], ['Science', 'AI'])
            self.assertEqual(refs['people'][0]['role'], MEMBER['role'])
            detail = (await request(public, PUBLIC + 'people/p'))[1]
            member = detail['person']
            self.assertEqual((member['englishName'], member['name'], member['title'], member['status']),
                             ('Ben', 'Chon Kit LAO', 'PHD', 'alumni'))
            self.assertIsNone(member['publicEmail'])
            self.assertFalse({'role', 'version', 'created', 'updated', 'publicationIds'} & member.keys())
            article = detail['publications'][0]
            self.assertEqual(article, (await request(public, PUBLIC + 'publications'))[1][0])
            self.assertEqual(article['authors'], [PAPER['authors'][0], dict(name='External', personId=None)])
            self.assertEqual((article['venueName'], article['venueShortName'], article['tags']), ('Journal', None, ['Science', 'AI']))
            status, row = await request(app, CONTENT + 'people/p', method='PUT', **auth,
                                        body={'data': dict(person, alumniSince=None), 'version': 1})
            self.assertEqual((status, row['version'], row['data']['publicationIds']), (200, 2, ['a']))
            self.assertEqual((await request(public, PUBLIC + 'people'))[1][0]['status'], 'member')
        self.with_app(run)

    def test_optional_nested_fields_are_returned_as_null_without_writing_back(self):
        # 模拟合法 JSON 省略选填键，接口必须给出完整的嵌套形状。
        authors = json.dumps([{'name': 'External'}])
        metadata = json.dumps({'purpose': 'group_photo', 'mimeType': 'image/jpeg'})
        with self.store.connection(write=True) as conn:
            row = Publication(**dict(PAPER, authors=[{'name': 'External'}])).model_dump()
            self.store.insert_rows(conn, 'publications', [{**row, **new_metadata()}])
            photo = Asset(id='photo', url='/assets/group.jpg').model_dump()
            self.store.insert_rows(conn, 'assets', [{**photo, **new_metadata()}])
            conn.execute('UPDATE content.publications SET authors=?', (authors,))
            conn.execute('UPDATE content.assets SET metadata=?', (metadata,))

        async def run(app):
            public = public_app()
            self.assertEqual((await request(app, ADMIN + '/references?for=publication', **self.auth(app)))[0], 200)
            meta = (await request(public, PUBLIC + 'home'))[1]['assets'][0]['metadata']
            self.assertIsNone(meta['caption'])
            self.assertIsNone(meta['takenAt'])
            self.assertIsNone((await request(public, PUBLIC + 'publications'))[1][0]['authors'][0]['personId'])
        self.with_app(run)
        with self.store.connection() as conn:
            self.assertEqual(conn.execute('SELECT authors FROM content.publications').fetchone()[0], authors)
            self.assertEqual(conn.execute('SELECT metadata FROM content.assets').fetchone()[0], metadata)
            # 原始 JSON 恰好达到上限时，补齐 personId 后也不能越过读取上限。
            with patch('lab_backend.store.MAX_FILE', json_size({'authors': json.loads(authors)})):
                with self.assertRaises(StoreError):
                    self.store.read_rows(conn, 'publications', fields=('authors',))
