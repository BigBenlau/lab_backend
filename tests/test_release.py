"""合成部署目录和命令替身。实际 Git、Docker、网络、数据卷和主机锁均不会使用。"""
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
OLD, NEW = 'a'*40, 'b'*40
API, WEB, BACKUP, API2, WEB2 = ['sha256:'+c*64 for c in '12345']
VOL = 'lab-restore-synthetic'

FAKE = r'''#!/bin/bash
set -eu
echo "$(basename "$0") $*" >> trace
case "$(basename "$0")" in
flock) exit 0 ;;
git)
    shift 2
    case "$1" in
      rev-parse) if [[ $* == *HEAD* ]]; then echo "$NEW"; else echo "$OLD"; fi ;;
      merge-base) exit 0 ;;
      diff) if [[ $2 == --name-only ]]; then printf '%s\n' "$CHANGES"; fi ;;
      show)
        if [[ $2 == *store.py ]]; then echo "DB_VERSION = $DB"
        elif [[ $2 == "$NEW:deploy/nginx.conf.template" ]]; then echo 'alias /srv/code/preview.html;'
        else echo synthetic; fi ;;
      *) exit 91 ;;
    esac ;;
curl)
    if [[ $* == */auth/session ]]; then echo 401
    elif [[ $FAIL == health && $(cat gateway) == "$WEB2" ]]; then echo 503
    else echo 200; fi ;;
docker)
    case "$1" in
    volume) [[ $3 == "$VOL" ]] ;;
    run) [[ $* == *'--network none'* && $* != *mount* ]] ;;
    build)
        if [[ $FAIL == build ]]; then exit 17; fi
        if [[ $* == *gateway* ]]; then echo "$WEB2" > lab-gateway:candidate
        else echo "$API2" > lab-api:candidate; fi ;;
    image)
        if [[ $2 == tag ]]; then
            echo "$3" > "$4"
        elif [[ $5 == sha256:* ]]; then echo "$5"
        else cat "$5"; fi ;;
    inspect)
        case "$4" in
           aaaaaaaaaaaa) name=admin-api ;;
           bbbbbbbbbbbb) name=public-api ;;
           cccccccccccc) name=gateway ;;
           dddddddddddd) name=tools ;;
           *) exit 93 ;;
        esac
        echo "$(cat "$name") $VOL running" ;;
    compose)
        [[ $* == *'--project-name lab-backend --env-file /dev/null'* ]]
        [[ $LAB_DATA_VOLUME == "$VOL" && $LAB_IMAGE_TAG == sqlite11 ]]
        while [[ $1 == compose || $1 == -* ]]; do
            if [[ $1 == compose ]]; then shift; else shift 2; fi
        done
        case "$1" in
           config) echo settings ;;
           ps)
              case "${!#}" in
                admin-api) echo aaaaaaaaaaaa ;;
                public-api) echo bbbbbbbbbbbb ;;
                gateway) echo cccccccccccc ;;
                tools) if [[ -s tools ]]; then echo dddddddddddd; fi ;;
              esac ;;
           exec)
              if [[ $4 == sha256sum && $5 == /srv/code/preview.html && $FAIL == preview ]]; then echo stale | sha256sum
              elif [[ $4 == sha256sum ]]; then echo synthetic | sha256sum
              elif [[ $4 == cat ]]; then echo synthetic; fi ;;
           run) [[ $* == *check-config* ]] ;;
           up)
              [[ $* == *'--no-build --pull never --wait'* ]]
              for v in "$@"; do
                case "$v" in
                  gateway) cp lab-gateway:sqlite11 gateway ;;
                  admin-api|public-api|tools) cp lab-api:sqlite11 "$v" ;;
                esac
              done
              if [[ $(cat gateway) == "$WEB2" ]]; then
                if [[ $FAIL == interrupt ]]; then kill -KILL "$PUBLISHER"; fi
                if [[ $FAIL == switch ]]; then exit 18; fi
              fi ;;
           *) exit 94 ;;
        esac ;;
    *) exit 95 ;;
    esac ;;
*) exit 96 ;;
esac
'''


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.env = dict(os.environ, PATH=str(self.root/'bin')+':'+os.environ['PATH'], OLD=OLD, NEW=NEW,
                        VOL=VOL, API2=API2, WEB2=WEB2, DB='11', FAIL='', CHANGES='lab_backend/auth.py\nadmin_frontend/admin/app.js')
        self.state = self.root/'maintenance/releases'
        for folder in ('bin','secrets/host','deploy'):
            (self.root/folder).mkdir(parents=True)
        for name in ('git','docker','curl','flock'):
            tool = self.root/'bin'/name
            tool.write_text(FAKE)
            tool.chmod(0o700)
        source = (ROOT/'deploy/update.sh').read_text()
        (self.root/'deploy/update.sh').write_text('export PUBLISHER=$$\n'+source.replace('[[ $EUID == 0 ]]','true'))
        lab = (ROOT/'deploy/lab.sh').read_text()
        for file in re.findall(r'(?:deploy|admin_frontend|personal_frontend|public_frontend)/[a-zA-Z0-9_./-]+',
                               lab.split('for web_file in',1)[1].split('; do',1)[0]):
            path = self.root/file
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('synthetic')
        (self.root/'deploy/lab.sh').write_text(lab)
        for name,value in {'.dockerignore':'**','secrets/active-volume':VOL+'@sqlite11','gateway':WEB,
                           'public-api':API,'admin-api':API,'lab-api:sqlite11':BACKUP,
                           'lab-gateway:sqlite11':WEB,'lab-api:sqlite10':'old','tools':''}.items():
            (self.root/name).write_text(value)

    def invoke(self, *args, ok=True, **env):
        result = subprocess.run(['bash','deploy/update.sh',*args],cwd=self.root,env={**self.env, **env},
                                text=True,capture_output=True,timeout=45)
        self.assertEqual(result.returncode == 0, ok, result.stdout+result.stderr)
        self.assertEqual(self.value('secrets/active-volume'), VOL+'@sqlite11')
        self.assertEqual(self.value('lab-api:sqlite10'),'old')
        return result.stdout

    def value(self, name):
        return (self.root/name).read_text().strip()

    def assert_images(self, web, api, tools):
        self.assertEqual([self.value(name) for name in ['gateway','lab-gateway:sqlite11','public-api','admin-api','lab-api:sqlite11']],
                         [web, web, api, api, tools])

    def test_df3_switch_blocks_ordinary_redeploy(self):
        active = self.root / 'maintenance/df3/active'
        active.parent.mkdir(parents=True)
        active.write_text('synthetic')
        self.invoke('apply', '--from', OLD, ok=False)
        self.invoke('rollback', ok=False)
        self.assertNotIn('docker build', self.value('trace'))
        self.assertNotIn('force-recreate', self.value('trace'))

    def test_preview_build_fail_and_format_guard(self):
        self.invoke('preview','--from',OLD)
        self.assertFalse(self.state.exists())
        self.assertNotIn('docker build',self.value('trace'))
        self.invoke('apply','--from',OLD,ok=False,DB='12')
        self.invoke('apply','--from',OLD,ok=False,CHANGES='deploy/compose.yml')
        self.invoke('apply','--from',OLD,ok=False,FAIL='build')
        self.assert_images(WEB,API,BACKUP)
        self.assertFalse((self.state/'pending').exists())
        self.assertNotIn('image tag',self.value('trace'))

    def test_web_only_and_manual_rollback(self):
        self.invoke('apply','--from',OLD,CHANGES='public_frontend/dist/lab.js')
        self.assert_images(WEB2,API,BACKUP)
        self.invoke('status')
        self.invoke('rollback')
        self.assert_images(WEB,API,BACKUP)
        self.assertEqual(self.value('tools'),'')
        self.assertNotIn('force-recreate public-api',self.value('trace'))
        self.assertEqual(self.value('trace').count('docker build'),1)

    def test_both_watch_and_maintenance_tag_independent(self):
        (self.root/'tools').write_text(API)
        self.invoke('apply','--from',OLD)
        self.assert_images(WEB2,API2,API2)
        self.assertEqual(self.value('tools'),API2)
        trace=self.value('trace')
        self.assertLess(trace.index('force-recreate gateway'),trace.index('force-recreate public-api'))
        self.invoke('rollback')
        self.assert_images(WEB,API,BACKUP)
        self.assertEqual(self.value('tools'),API)
        self.assertTrue(self.value('maintenance/releases/state').startswith(OLD))

    def test_switch_and_check_failure_restore(self):
        for phase in ('switch','health','preview'):
            self.invoke('apply','--from',OLD,ok=False,FAIL=phase)
            self.assert_images(WEB,API,BACKUP)
            self.assertFalse((self.state/'pending').exists())
            self.assertTrue((self.state/'state').read_text().startswith(OLD))

    def test_interrupt_requires_explicit_recovery_and_pinned_ids(self):
        self.invoke('apply','--from',OLD,ok=False,FAIL='interrupt')
        self.assertTrue((self.state/'pending').exists())
        self.invoke('apply',ok=False)
        (self.root/'lab-gateway:sqlite11').write_text(API2)
        self.invoke('rollback')
        self.assert_images(WEB,API,BACKUP)
        self.assertFalse((self.state/'pending').exists())

    def test_api_only_and_drift_refused(self):
        self.invoke('apply','--from',OLD,CHANGES='lab_backend/content.py')
        self.assert_images(WEB,API2,API2)
        self.assertNotIn('force-recreate gateway',self.value('trace'))
        (self.root/'lab-api:sqlite11').write_text(API)
        self.invoke('apply',ok=False)
        self.assertEqual(self.value('trace').count('docker build'),1)
        # 当前 API 已退出且标签已偏离，也可以按已验证的完整映像 ID 回退。
        (self.root/'admin-api').write_text('')
        self.invoke('rollback')
        self.assert_images(WEB,API,BACKUP)


class PublicCacheTest(unittest.TestCase):
    def test_fingerprint_is_reproducible_and_relative_import_stays_together(self):
        # 在临时目录执行实际的指纹命令，完全不需要 Docker。
        source=(ROOT/'deploy/Dockerfile.gateway').read_text()
        block='cd '+source.split('RUN cd ',1)[1].split('\n#',1)[0]
        block=block.replace('/srv/code','.').replace('/tmp/web-hashes','hashes.tmp')
        def pack(change):
            with tempfile.TemporaryDirectory() as folder:
                root=Path(folder)
                for name in ('lab.js','api.js','lab.css','gold.css','lab.html'):
                    shutil.copyfile(ROOT/'public_frontend/dist'/name,root/('index.html' if name=='lab.html' else name))
                with (root/'api.js').open('a') as f:
                    f.write(change)
                subprocess.run(['sh','-ec',block],cwd=root,check=True)
                release,=(root/'release').iterdir()
                self.assertEqual((root/'index.html').read_text().count('./release/'+release.name+'/'),4)
                # 后台通过 srcdoc 重写相对地址，原始模板必须能命中受会话保护的预览白名单。
                preview=(root/'preview.html').read_text()
                self.assertEqual(preview,(ROOT/'public_frontend/dist/lab.html').read_text())
                paths=re.findall(r'(?:href|src)="\./([^"]+)"',preview)
                self.assertCountEqual(paths,['lab.js','api.js','gold.css','lab.css'])
                for name in ('lab.js','api.js','gold.css','lab.css'):
                    self.assertEqual((release/name).read_bytes(),(root/name).read_bytes())
                return release.name
        original=pack('')
        self.assertNotEqual(original,pack('\n// other'))
        self.assertEqual(original,pack(''))

    def test_cache_and_gzip_limited_to_public_static_success(self):
        text=(ROOT/'deploy/nginx.conf.template').read_text()
        rules=text.split('map "$server_port:$server_name:$status:$uri" $resource_policy {')[1].split('\n    }')[0]
        self.assertIn('default "no-store"',rules)
        expressions=[(re.compile(rule.replace('${PUBLIC_LISTEN_PORT}','8444'),re.I if flag else 0),policy)
                     for flag,rule,policy in re.findall(r'~(\*?)(\^[^"]+?\$)"? "([^"]+)"',rules)]
        self.assertEqual(len(expressions),3)
        def policy(key):
            return next((p for rx,p in expressions if rx.match(key)),'no-store')
        self.assertIn('immutable',policy('8444:_:200:/release/'+OLD+'a'*24+'/lab.js'))
        for path in ['/assets/test.jpg','/assets/picture.svg','/api.js']:
            self.assertIn('must-revalidate',policy('8444:_:200:'+path))
            self.assertEqual(policy('8444:_:404:'+path),'no-store')
            self.assertEqual(policy('27182:_:200:'+path),'no-store')
        for path in ['/','/api/home','/data/site.json','/pdfjs/pdf.js','/assets/test.pdf']:
            self.assertEqual(policy('8444:_:200:'+path),'no-store')
        self.assertNotIn('gzip on;',text.split('include /tmp/admin-transport.conf;')[1])
