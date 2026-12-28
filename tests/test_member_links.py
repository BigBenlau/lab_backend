"""真实临时 SQLite 和进程内 ASGI。新成员、旧论文和照片只能整批提交。"""
import json
import unittest
from unittest.mock import patch

import test_regressions as base
from test_admin_media import ADMIN, CONTENT, PAPER, PERSON, image_data, multipart, request
from lab_backend.application import public_app
from lab_backend import content


class MemberLinks(unittest.TestCase):
    setUpClass = classmethod(base.RegressionTests.setUpClass.__func__)
    setUp = base.RegressionTests.setUp
    env = base.RegressionTests.env
    with_app = base.RegressionTests.with_app

    async def setup_papers(self, app, names):
        token, session = app.state.security.issue(self.user)
        self.auth = dict(token=token, csrf=session.csrf)
        for i, group in enumerate(names):
            row = dict(PAPER, id='p'+str(i), authors=[{'name': n} for n in group])
            status, _ = await self.write(app, 'publications', row)
            self.assertEqual(status, 201)
        return await self.refs(app)

    async def refs(self, app):
        status, result = await request(app, ADMIN+'references?for=person-match', **self.auth)
        self.assertEqual(status, 200, result)
        self.assertFalse(result['people'] or result['assets'])
        self.assertNotIn('created', str(result))
        return result['publications']

    @staticmethod
    def link(paper, index=0):
        slot = paper['slots'][index]
        return dict(id=paper['id'], version=paper['version'], index=slot['index'], proof=slot['proof'])

    async def write(self, app, key, data, version=None, **kwargs):
        return await request(app, CONTENT+key, method='POST' if version is None else 'PUT',
                             body=dict(data=data, version=version, **kwargs), **self.auth)

    async def upload(self, app, links):
        payload = json.dumps(dict(data=PERSON, paperLinks=links))
        return await request(app, CONTENT+'people', method='POST',
                             body=multipart(PERSON, 'test.png', image_data(), payload=payload),
                             extra_headers=[(b'content-type', b'multipart/form-data; boundary=labtest')], **self.auth)

    def test_order_latest_fields_raw_byline_audit_and_no_double_write(self):
        async def run(app):
            papers = await self.setup_papers(app, [['A. Test'], ['Unrelated','Alex Test'], ['Alex TEST']])
            links = [self.link(papers[1], 1), self.link(papers[0])]
            changed = dict(PAPER, id='p1', authors=[dict(name='Unrelated'), dict(name='Alex Test')],
                           tags=['Keep'], venueName='Revised')
            self.assertEqual((await self.write(app, 'publications/p1', changed, 1))[0], 200)
            before = self.store.read(include_audit=True)
            status, saved = await self.write(app, 'people', PERSON, paperLinks=links)
            self.assertEqual(status, 201, saved)
            self.assertCountEqual(saved['data']['publicationIds'], ['p1','p2'])
            after = self.store.read(include_audit=True)
            self.assertEqual([p['id'] for p in after['publications']], ['p0','p1','p2'])
            self.assertEqual([p['version'] for p in after['publications']], [1,3,2])
            self.assertEqual(len(after['audit'])-len(before['audit']), 3)
            self.assertEqual([a['action'] for a in after['audit'][-3:]], ['content.updated']*2+['content.created'])
            self.assertEqual(after['publications'][1]['tags'], ['Keep'])
            self.assertEqual(after['publications'][1]['venueName'], 'Revised')
            _, detail = await request(public_app(), '/api/v1/public/people/alex')
            self.assertEqual([p['id'] for p in detail['publications']], ['p2','p1'])
            self.assertEqual(detail['publications'][1]['authors'],
                             [dict(name='Unrelated', personId=None),dict(name='Alex Test', personId='alex')])
            self.assertEqual((await self.write(app, 'people', PERSON, paperLinks=links))[0],409)
            self.assertEqual(self.store.read(include_audit=True), after)
            self.assertTrue((await self.refs(app))[-1]['slots'])
        self.with_app(run)

    def test_many_conflicts_retry_and_atomic_photo(self):
        async def run(app):
            papers = await self.setup_papers(app, [['Alex Test']]*5)
            links = [self.link(p) for p in papers]
            await self.write(app,'people',dict(PERSON,id='other',givenName='Other'))
            async def modify(key, authors):
                status,_ = await self.write(app,'publications/'+key,dict(PAPER,id=key,authors=authors),1)
                self.assertEqual(status,200)
            await modify('p4',[dict(name='Alex Test',personId='other')])
            await modify('p3',[dict(name='Other'),dict(name='Alex Test')])
            self.assertEqual((await request(app,CONTENT+'publications/p2?version=1',method='DELETE',**self.auth))[0],200)
            before = self.store.read(include_audit=True)
            status, error = await self.upload(app,links)
            self.assertEqual((status,error['code']),(409,'paper_link_conflict'))
            self.assertEqual(error['fields'],[['paperLinks',0,'occupied'],['paperLinks',1,'changed'],
                                              ['paperLinks',2,'missing']])
            self.assertEqual(self.store.read(include_audit=True),before)
            self.assertFalse(list((self.store.root/'public').rglob('*.webp')))
            fresh = await self.refs(app)
            self.assertEqual(fresh[0]['slots'],[])
            self.assertTrue(fresh[-1]['slots'][0]['ambiguous'])
            await modify('p1',[dict(name='Unrelated')])
            status, error = await self.upload(app,[self.link(fresh[-2]), self.link(fresh[-1])])
            self.assertEqual((status,error['fields']),(409,[['paperLinks',0,'changed']]))
            self.assertEqual(len(self.store.read(('people',))['people']),1)
            status, saved = await self.upload(app,[self.link(fresh[-1])])
            self.assertEqual(status,201,saved)
            self.assertTrue(saved['data']['portrait'])
            self.assertEqual(saved['data']['publicationIds'],['p0'])
        self.with_app(run)

    def test_text_preview_and_member_linking_keep_independent_versions(self):
        """打开文字草稿后新增成员并关联旧论文，保存文字不能覆盖新关联或泄漏管理字段。"""
        path = self.store.root / 'public/site.json'
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps({'siteSettings': {'name': 'Example Lab'}}))

        async def run(app):
            paper, = await self.setup_papers(app, [['Alex Test']])
            endpoint = ADMIN + 'homepage'
            status, view = await request(app, endpoint, **self.auth)
            self.assertEqual(status, 200)
            self.assertIsNone(view['preview']['publications'][0]['authors'][0]['personId'])
            status, _ = await self.write(app, 'people', PERSON, paperLinks=[self.link(paper)])
            self.assertEqual(status, 201)
            draft = dict(version=view['version'], data=dict(view['data'], memberPapers='Selected papers'))
            self.assertEqual((await request(app, endpoint, method='PUT', body=draft, **self.auth))[0], 200)
            status, saved = await request(app, endpoint, **self.auth)
            self.assertEqual(status, 200)
            preview = saved['preview']
            self.assertEqual(preview['site']['siteSettings']['pageText']['memberPapers'], 'Selected papers')
            status, detail = await request(public_app(), '/api/v1/public/people/alex')
            self.assertEqual(status, 200)
            self.assertEqual(preview['people'], [detail['person']])
            self.assertEqual(preview['publications'], detail['publications'])
            self.assertEqual(preview['publications'][0]['authors'], [dict(name='Alex Test', personId='alex')])
            self.assertEqual((await request(app, endpoint, method='PUT', body=draft, **self.auth))[0], 409)
        self.with_app(run)

    def test_id_reuse_invalid_commands_and_limits(self):
        async def run(app):
            papers = await self.setup_papers(app, [['Alex Test'],['Other Name']])
            old, unrelated = self.link(papers[1]), self.link(papers[0])
            await request(app,CONTENT+'publications/p0?version=1',method='DELETE',**self.auth)
            await self.write(app,'publications',dict(PAPER,id='p0',authors=[dict(name='Alex Test')]))
            before = self.store.read(include_audit=True)
            for commands, expected in [([old],409),([unrelated],409),([old,old],422),
                                       ([dict(old,index=-1)],422),([dict(old,proof='bad')],422),
                                       ([old]*2500,413)]:
                status,_ = await self.write(app,'people',PERSON,paperLinks=commands)
                self.assertEqual(status,expected)
            self.assertEqual((await self.write(app,'publications', PAPER,paperLinks=[]))[0],422)
            self.assertEqual((await self.write(app,'people/alex', PERSON,1,paperLinks=[old]))[0],422)
            self.assertEqual((await self.write(app,'people', dict(PERSON,publicationIds=['p0'])))[0],422)
            self.assertEqual(self.store.read(include_audit=True),before)
            self.assertEqual((await self.write(app,'people',PERSON,paperLinks=[]))[0],201)
            self.assertEqual(self.store.read(('publications',))['publications'],before['publications'])
        self.with_app(run)

    def test_staging_failure_and_dashboard_without_trash_scan(self):
        async def run(app):
            paper, = await self.setup_papers(app, [['Alex Test']])
            before = self.store.read(include_audit=True)
            stage = content.stage_files
            def fail(*args):
                stage(*args)
                raise OSError('synthetic')
            with patch.object(content,'stage_files',fail):
                self.assertEqual((await self.upload(app,[self.link(paper)]))[0],503)
            self.assertEqual(self.store.read(include_audit=True),before)
            self.assertFalse([p for p in (self.store.root/'public').rglob('*') if p.is_file()])
            with patch.object(content,'active_trash',side_effect=AssertionError('unexpected scan')):
                status, dashboard = await request(app,ADMIN+'dashboard',**self.auth)
                self.assertEqual(status,200)
                self.assertNotIn('trash',dashboard['counts'])
        self.with_app(run)
