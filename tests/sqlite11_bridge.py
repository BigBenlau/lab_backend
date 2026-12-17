"""为 Node 页面回归提供真实升级后的 ASGI 响应。仅接受合成测试表单，不创建网络监听。"""
import json
import sys
from test_regressions import request, public_app
from test_upgrade_sqlite import ADMIN, PUBLIC, META, UpgradeTests, member, seed_v10, inventory
from lab_backend.models import Asset, Publication, new_metadata
from scripts.maintenance import load_site


def capture(edits):
    UpgradeTests.setUpClass()
    test = UpgradeTests()
    test.setUp()
    try:
        test.state['users'] = [test.user]
        test.state['people'] = [
            dict(member(), portrait={'url': '/assets/person.png', 'metadata': META},
                 links=[{'label': 'Local PDF', 'url': '/assets/paper.pdf'}]),
            dict(member(1, current=False), alumniSince='2024-03', familyName='Lu', givenName='Sinong', englishName='Nora'),
        ]
        photo = Asset(id='group', url='/assets/group.png', metadata={'purpose': 'group_photo'}).model_dump()
        photo['metadata'].update(alt='Legacy', credit='Legacy', caption='Lab photo')
        test.state['assets'] = [{**photo, **new_metadata()}]
        paper = Publication(id='paper', title='Synthetic research', year=2025, type='workshop',
                            venueName='Example Workshop', venueShortName='EW', pdfPath='/assets/paper.pdf',
                            authors=[dict(personId='m0', name='C. Lao'), dict(name='External')]).model_dump()
        test.state['publications'] = [{**paper, **new_metadata()}]
        seed_v10(test.source, test.state)
        test.add_files('person.png', 'group.png', 'paper.pdf')
        before = inventory(test.source)
        test.migrate()

        async def run(app):
            # 凭据只在 Python 进程使用，标准输出只传页面所需的合成数据。
            token, session = app.state.security.issue(test.user)
            auth = dict(token=token, csrf=session.csrf)
            result = {}
            async def update(path, body):
                status, row = await request(app, ADMIN + 'content/' + path, method='PUT', body=body, **auth)
                test.assertEqual(status, 200)
                return row

            await update('publications/paper', {'version': 1, 'data': dict(paper, tags=[' AI ', 'ai', 'Systems'])})
            for path, body in edits.items():
                test.assertIn(path, ('people/m0', 'publications/paper'))
                result[ADMIN + 'content/' + path] = await update(path, body)
            for path in ('dashboard', 'content/people', 'content/publications', 'content/assets?view=images',
                         'content/people?view=images', 'content/publications?view=papers', 'content/assets?view=other',
                         'references?for=publication', 'references?for=person&personId=m0', 'users'):
                status, response = await request(app, ADMIN + path, **auth)
                test.assertEqual(status, 200)
                result[ADMIN + path] = response
            public = public_app()
            async with public.router.lifespan_context(public):
                for path in ('home', 'people', 'people/m0', 'people/m1', 'publications'):
                    status, response = await request(public, PUBLIC + path)
                    test.assertEqual(status, 200)
                    result['/api/' + path] = response
            result['/data/site.json'] = load_site(test.target / 'public')
            return result
        result = test.with_app(run)
        test.assertEqual(inventory(test.source), before)
        return result
    finally:
        test.doCleanups()


if __name__ == '__main__':
    print(json.dumps(capture(json.load(sys.stdin))))
