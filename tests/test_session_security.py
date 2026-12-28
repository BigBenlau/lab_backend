"""仅用进程内 ASGI、临时双库和可控单调时钟验证会话边界。"""
import asyncio
import hashlib
from http.cookies import SimpleCookie
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

import test_regressions as base
from lab_backend import auth
from lab_backend.cli import write_database_backup

SESSION = '/api/v1/auth/session'
LOGIN = '/api/v1/auth/login'
LOGOUT = '/api/v1/auth/logout'
USERS = '/api/v1/admin/users'
PEOPLE = '/api/v1/admin/content/people'
request = base.request


class SessionTests(unittest.TestCase):
    setUpClass = classmethod(base.RegressionTests.setUpClass.__func__)
    setUp = base.RegressionTests.setUp
    env = base.RegressionTests.env
    with_app = base.RegressionTests.with_app

    async def login(self, app, login='tester'):
        status, identity, headers = await request(app, LOGIN, method='POST',
            body={'login':login, 'password':self.password}, include_headers=True)
        self.assertEqual(status,200)
        self.assertEqual(set(identity),{'user','csrf','expiresIn'})
        self.assertEqual(set(identity['user']),{'id','displayName','login','active','version','createdAt'})
        self.assertEqual(identity['expiresIn'],1800)
        self.assertEqual(int(headers[b'x-session-absolute-in']),28800)
        cookie = SimpleCookie(headers[b'set-cookie'].decode())['lab_session_dev']
        self.assertTrue(cookie['httponly'])
        self.assertEqual(cookie['samesite'],'strict')
        self.assertEqual(int(cookie['max-age']),28800)
        return dict(token=cookie.value, csrf=identity['csrf'])

    def test_rate_limit_returns_real_remaining_delay(self):
        async def run(app):
            with patch.object(auth, 'time', SimpleNamespace(monotonic=lambda: 10)):
                for _ in range(6):
                    app.state.security.login_limit('tester', failed=True)
            with patch.object(auth, 'time', SimpleNamespace(monotonic=lambda: 30.6)):
                status, body, headers = await request(app, LOGIN, method='POST', include_headers=True,
                    body={'login':'tester','password':self.password})
            self.assertEqual((status,body['code'],headers[b'retry-after']),(429,'login_limited',b'580'))
        self.with_app(run)

    def test_concurrent_success_only_last_issue_survives_and_late_logout_fails(self):
        other = dict(self.user, id='admin2', login='second')
        self.store.change(lambda s:s['users'].append(other),resources=('users',))
        async def run(app):
            sec = app.state.security
            first = await self.login(app)
            second = await self.login(app,'second')
            self.assertEqual((await request(app,LOGIN,method='POST',
                body={'login':'tester','password':'wrong'}))[0],401)
            self.assertEqual((await request(app,SESSION,**first))[0],200)
            fresh = await self.login(app)
            self.assertNotEqual(first['csrf'],fresh['csrf'])
            self.assertEqual((await request(app,SESSION,**first))[0],401)
            issued, issue = [], sec.issue
            def record(user):
                token, session = issue(user)
                issued.append(token)
                return token, session
            with patch.object(sec,'issue',record):
                results = await asyncio.gather(self.login(app),self.login(app))
            self.assertEqual(len(set(issued)),2)
            self.assertEqual(len({r['csrf'] for r in results}),2)
            self.assertEqual(len(sec.sessions),2)
            for r in [fresh,*results]:
                if r['token'] != issued[-1]:
                    status,_,headers=await request(app,LOGOUT,method='POST',include_headers=True,**r)
                    self.assertEqual(status,401)
                    self.assertNotIn(b'set-cookie',headers)
            for token in (issued[-1],second['token']):
                self.assertEqual((await request(app,SESSION,token=token))[0],200)
            # 旧登出在预检通过后才被后一次登录取代。
            original=sec.logout
            def delayed(req):
                sec.issue(self.user)
                original(req)
            with patch.object(sec,'logout',delayed):
                survivor=next(r for r in results if r['token']==issued[-1])
                self.assertEqual((await request(app,LOGOUT,method='POST',**survivor))[0],401)
            self.assertEqual({s.user_id for s in sec.sessions.values()},{'admin1','admin2'})
        self.with_app(run)

    def test_monotonic_idle_and_absolute_boundaries_poll_is_read_only(self):
        async def run(app):
            clock = [0]
            sec = app.state.security
            with patch.object(auth,'time',SimpleNamespace(monotonic=lambda:clock[0])):
                creds=await self.login(app)
                digest=hashlib.sha256(creds['token'].encode()).hexdigest()
                session=sec.sessions[digest]
                self.assertEqual((session.user_id,session.version,session.csrf),('admin1',1,creds['csrf']))
                self.assertEqual((session.issued_at,session.last_active_at,session.expires_at),(0,0,28800))
                for t in (60,120,1799):
                    clock[0]=t
                    status,data,headers=await request(app,SESSION,**creds,include_headers=True)
                    self.assertEqual(int(headers[b'x-session-absolute-in']),28800-t)
                    self.assertEqual((status,data['expiresIn'],session.last_active_at),(200,1800-t,0))
                clock[0]=1800
                self.assertEqual((await request(app,SESSION,**creds))[0],401)
                self.assertFalse(sec.sessions)
                creds=await self.login(app)
                for offset in [*range(1700,28800,1700),28799]:
                    clock[0]=1800+offset
                    status,_,headers=await request(app,USERS,**creds,include_headers=True)
                    self.assertEqual((status,int(headers[b'x-session-expires-in'])),(200,min(1800,28800-offset)))
                    self.assertEqual(int(headers[b'x-session-absolute-in']),28800-offset)
                clock[0]+=1
                self.assertEqual((await request(app,USERS,**creds))[0],401)
        self.with_app(run)

    def test_no_token_version_or_secret_leaks_and_restart(self):
        async def run(app):
            creds=await self.login(app)
            with self.assertLogs('lab',level='WARNING') as logs:
                for token in ('','1','admin1',creds['csrf'],auth.Security.digest(creds['token'])):
                    self.assertEqual((await request(app,SESSION,token=token))[0],401)
                for change in (dict(origin='https://bad.invalid'),dict(csrf=''),dict(csrf='wrong')):
                    self.assertEqual((await request(app,LOGOUT,method='POST',**(creds|change)))[0],403)
            status,data,headers=await request(app,USERS,include_headers=True,**creds)
            self.assertEqual(status,200)
            path=self.root/'snapshot.zip'
            write_database_backup(self.store.read(include_audit=True),path)
            with zipfile.ZipFile(path) as archive:
                self.assertEqual(len(archive.namelist()),5)
                exposed=str((logs.output,data,headers))+''.join(archive.read(n).decode() for n in archive.namelist())
            for secret in (*creds.values(),auth.Security.digest(creds['token']),self.password,'lastActiveAt','tokenHash'):
                self.assertNotIn(secret,exposed)
            return creds
        creds=self.with_app(run)
        async def restart(app):
            self.assertEqual((await request(app,SESSION,**creds))[0],401)
        self.with_app(restart)

    def test_disable_reenable_does_not_resurrect_and_password_bumps_version(self):
        self.store.change(lambda s:s['users'].append(dict(self.user,id='admin2',login='second')),resources=('users',))
        async def run(app):
            admin=await self.login(app)
            other=await self.login(app,'second')
            for active,version in [(False,1),(True,2),(True,3)]:
                status,user=await request(app,USERS+'/admin2',method='PATCH',
                    body=dict(active=active,version=version),**admin)
                self.assertEqual((status,user['version']),(200,3 if active else 2))
                self.assertEqual((await request(app,SESSION,**other))[0],401)
            new=await self.login(app,'second')
            status,_=await request(app,'/api/v1/auth/password',method='POST',
                body=dict(currentPassword=self.password,newPassword='Changed-Test8!'),**new)
            self.assertEqual(status,200)
            self.assertEqual((await request(app,SESSION,**new))[0],401)
            self.assertEqual((await request(app,SESSION,**admin))[0],200)
            self.assertEqual(self.store.read(('users',))['users'][1]['version'],4)
        self.with_app(run)

    def test_write_transaction_rechecks_account_after_preflight(self):
        async def run(app):
            sec=app.state.security
            creds=await self.login(app)
            old=sec.preflight
            def race(req,store):
                checked=old(req,store)
                store.change(lambda s:s['users'][0].update(version=2),resources=('users',))
                return checked
            with patch.object(sec,'preflight',race):
                status,_=await request(app,PEOPLE,method='POST',body={'data':dict(
                    id='p',familyName='Example',givenName='Test',role='postdoc')},**creds)
            self.assertEqual(status,401)
            current=self.store.read(include_audit=True)
            self.assertEqual(current['people'],[])
            self.assertEqual([a['action'] for a in current['audit']],['auth.login'])
            self.assertEqual((await request(app,SESSION,**creds))[0],401)
        self.with_app(run)

    def test_offline_reset_rejects_prior_version_and_old_password(self):
        from lab_backend.cli import local_admin
        prior=self.with_app(self.login)
        replacement='Replacement-Synthetic8'
        with patch('builtins.input',side_effect=['tester','Renamed']), \
                patch('lab_backend.cli.password_prompt',return_value=replacement):
            local_admin(self.store,recover=True)
        async def run(app):
            self.assertEqual(self.store.read(('users',))['users'][0]['version'],2)
            self.assertEqual((await request(app,SESSION,**prior))[0],401)
            status,_=await request(app,LOGIN,method='POST',body={'login':'tester','password':self.password})
            self.assertEqual(status,401)
            status,data=await request(app,LOGIN,method='POST',body={'login':'tester','password':replacement})
            self.assertEqual((status,data['user']['version']),(200,2))
        self.with_app(run)
