"""固定月界测试。只使用合成来源和临时数据库。"""
from datetime import datetime, timezone
import json
import unittest
from unittest.mock import patch

import test_regressions as base
import test_admin_media as media
import test_initial_data as initial
from lab_backend import models
from lab_backend.cli import import_csv, read_backup, write_database_backup

PERSON = dict(id='p',familyName='Test',givenName='Ada',role='masters_student')
PATH = '/api/v1/admin/content/people'


class MonthTests(unittest.TestCase):
    setUpClass = classmethod(base.RegressionTests.setUpClass.__func__)
    setUp = base.RegressionTests.setUp
    env = base.RegressionTests.env
    with_app = base.RegressionTests.with_app
    csv_batch = base.RegressionTests.csv_batch

    def test_utc_plus_eight_december_january_boundary(self):
        class Clock(datetime):
            instant=datetime(2026,12,31,15,59,59,tzinfo=timezone.utc)

            @classmethod
            def now(cls,tz=None):
                return cls.instant.astimezone(tz)
        with patch.object(models,'datetime',Clock):
            self.assertEqual(models.lab_month(),'2026-12')
            for value in ('0001-01','2026-11','2026-12',None,'','  '):
                row=models.Person(**PERSON,alumniSince=value)
                self.assertEqual(row.alumniSince,value if value and value.strip() else None)
            for value in ('0000-01','2026-00','2026-13','2027-01','9999-12','2026-1','2026-12 '):
                with self.subTest(value=value),self.assertRaises(ValueError):
                    models.Person(**PERSON,alumniSince=value)
            Clock.instant=datetime(2026,12,31,16,0,tzinfo=timezone.utc)
            self.assertEqual(models.lab_month(),'2027-01')
            self.assertEqual(models.Person(**PERSON,alumniSince='2027-01').alumniSince,'2027-01')

    @patch('lab_backend.models.lab_month',lambda:'2026-12')
    def test_create_edit_upload_selection_clear_and_restore_are_atomic(self):
        async def run(app):
            token,session=app.state.security.issue(self.user)
            auth=dict(token=token,csrf=session.csrf)
            future=dict(PERSON,alumniSince='2027-01')
            def rejected(response):
                status,error=response
                self.assertEqual(status,422)
                self.assertEqual(error['detail'],models.FUTURE_MONTH)
                self.assertEqual(error['fields'][0][-1],'alumniSince')
            before=self.store.read(include_audit=True)
            rejected(await base.request(app,PATH,method='POST',body={'data':future},**auth))
            rejected(await media.send(app,auth,'people',future,'test.png',media.image_data()))
            self.assertEqual(self.store.read(include_audit=True),before)
            self.assertFalse(list((self.store.root/'public').rglob('*.webp')))
            valid=dict(PERSON,alumniSince='2026-12')
            status,_=await base.request(app,PATH,method='POST',body={'data':valid},**auth)
            self.assertEqual(status,201)
            before=self.store.read(include_audit=True)
            rejected(await base.request(app,PATH+'/p',method='PUT',body={'data':future,'version':1},**auth))
            rejected(await media.send(app,auth,'people/p',future,version=1,restoreId='a'*32))
            self.assertEqual(self.store.read(include_audit=True),before)
            status,row=await base.request(app,PATH+'/p',method='PUT',body={
                'data':dict(valid,alumniSince=None),'version':1},**auth)
            self.assertEqual((status,row['version'],row['data']['alumniSince']),(200,2,None))
            with self.store.connection() as conn:
                self.assertIsNone(conn.execute('SELECT alumniSince FROM content.people').fetchone()[0])
            self.assertEqual((await base.request(app,PATH+'/p?version=2',method='DELETE',**auth))[0],200)
            trace=next((self.store.root/'private/trash/records').glob('*/record.json'))
            path='/api/v1/admin/trash/'+trace.parent.name+'/restore'
            saved=json.loads(trace.read_text())
            saved['row']['alumniSince']='2027-01'
            trace.write_text(json.dumps(saved))
            before=self.store.read(include_audit=True)
            rejected(await base.request(app,path,method='POST',**auth))
            self.assertEqual(self.store.read(include_audit=True),before)
            saved['row']['alumniSince']='2026-12'
            trace.write_text(json.dumps(saved))
            self.assertEqual((await base.request(app,path,method='POST',**auth))[0],200)
        self.with_app(run)

    def test_seed_csv_backup_reject_future_and_retry(self):
        person=models.Person(**PERSON).model_dump()
        batch=self.csv_batch([person,dict(person,id='new',alumniSince='2027-01')])
        before=self.store.read(include_audit=True)
        snapshot=initial.seed()
        snapshot['people'][0]['alumniSince']='2027-01'
        with patch.object(models,'lab_month',return_value='2026-12'):
            with self.assertRaisesRegex(ValueError,models.FUTURE_MONTH):
                initial.convert(snapshot)
            for apply in (False,True):
                with self.assertRaises(ValueError):
                    import_csv(self.store,batch,apply=apply)
                self.assertEqual(self.store.read(include_audit=True),before)
            batch=self.csv_batch([person,dict(person,id='new',alumniSince='2026-12')])
            import_csv(self.store,batch,apply=True)
            self.assertEqual(len(self.store.read()['people']),2)
            archive=self.root/'db.zip'
            write_database_backup(self.store.read(include_audit=True),archive)
        with patch.object(models,'lab_month',return_value='2026-11'), self.assertRaisesRegex(ValueError,models.FUTURE_MONTH):
            read_backup(archive)
        with patch.object(models,'lab_month',return_value='2027-01'):
            initial.convert(snapshot)
            self.assertEqual(read_backup(archive)['people'],self.store.read()['people'])
