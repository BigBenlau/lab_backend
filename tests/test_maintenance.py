"""使用合成資料與暫存目錄驗證容量、檔案維護及監測；不執行Docker。"""
import asyncio
import copy
from datetime import date, datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import urllib.error
from unittest.mock import patch
import zipfile

from fixtures import sample_data, state_from_sample
import test_regressions as helpers
from lab_backend.application import public_app
from lab_backend.auth import audit
from lab_backend.cli import BACKUP_MAGIC, backup, backup_state, content_hash, file_hash, import_csv, read_backup, restore
from lab_backend.models import FILES, MODELS, new_metadata
from lab_backend.store import Store, StoreError, encode_csv, exclusive_lock, json_size, validate_capacity
from scripts.maintenance import (snapshot, snapshot_json, load_site, write_static, rebuild, rebuild_site, backup_static, check_files, container_probe,
                                 main, monitor, restore_static, retention_cutoff, retention_plan, verify_static)


class GatewaySettingsTests(unittest.TestCase):
    """在暫存目錄用命令替身驗證啟動邊界；不執行真正Nginx／Docker。"""
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='lab-gateway-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        deploy = Path(__file__).resolve().parents[1] / 'deploy'
        (self.root / 'nginx.conf.template').write_text((deploy / 'nginx.conf.template').read_text())
        self.entry = self.root / 'entry.sh'
        self.entry.write_text((deploy / 'gateway-entrypoint.sh').read_text()
                              .replace('/etc/lab/nginx.conf.template', str(self.root / 'nginx.conf.template'))
                              .replace('/tmp/', str(self.root) + '/'))
        # 替身只記錄呼叫及模擬設定檢查失敗，不開socket、不解析真實憑證。
        for name, body in {
            'envsubst': r"""sed -e 's|${PUBLIC_LISTEN_PORT}|'"$PUBLIC_LISTEN_PORT"'|g' -e 's|${ACME_STREAM_INCLUDE}|'"$ACME_STREAM_INCLUDE"'|g' -e 's|${HTTPS_REDIRECT_INCLUDE}|'"$HTTPS_REDIRECT_INCLUDE"'|g'""",
            'openssl': 'case "$3" in\n'
                       '/run/public-tls/cert.pem) echo "$GATEWAY_PUBLIC_SAN" ;;\n'
                       '/run/tls/cert.pem) echo "DNS:ye.wang, IP Address:203.0.113.20" ;;\n'
                       '*) exit 1 ;;\nesac\nexit "${CERT_EXIT:-0}"',
            'nginx': 'printf "%s\\n" "$*" >> "$GATEWAY_CALLS"\n'
                     'if [ "$1" = "-t" ]; then exit "${GATEWAY_CHECK_EXIT:-0}"; fi',
        }.items():
            path = self.root / name
            path.write_text('#!/bin/sh\n' + body + '\n')
            path.chmod(0o700)
        self.env = {**os.environ, 'PATH': str(self.root) + os.pathsep + os.environ['PATH'],
                    'LAB_HTTP_TEST': 'false',
                    'GATEWAY_PUBLIC_SAN': 'DNS:casino.ye.wang, DNS:crab.ye.wang, DNS:ye.wang, IP Address:203.0.113.10, '
                                          'DNS:unlisted.example, DNS:*.ye.wang, IP Address:2001:db8::1',
                    'GATEWAY_CALLS': str(self.root / 'calls')}

    def run_entry(self, *args, **changes):
        """每次獨立啟動並捕捉退出碼，不讓被拒的設定污染真實檔案。"""
        (self.root / 'calls').unlink(missing_ok=True)
        return subprocess.run(['sh', str(self.entry), *args], env={**self.env, **changes},
                              text=True, capture_output=True, timeout=30)

    def test_fixed_https_ports_and_separate_certificate_paths(self):
        """共用Nginx的兩個TLS listener仍使用各自憑證，先檢查再啟動。"""
        result = self.run_entry()
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = (self.root / 'calls').read_text().splitlines()
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[0].startswith('-t -c '))
        self.assertTrue(calls[1].endswith('-g daemon off;'))
        config = (self.root / 'nginx.conf').read_text()
        self.assertIn('include /etc/lab/acme-stream.conf;', config)
        self.assertIn('include /etc/lab/https-redirect.conf;', config)
        self.assertIn('8444 "default-src', config)
        for name, port, tls_path in (('admin', '27182', '/run/tls'), ('public', '127.0.0.1:8444 proxy_protocol', '/run/public-tls')):
            transport = (self.root / f'{name}-transport.conf').read_text()
            self.assertIn(f'listen {port} ssl default_server;', transport)
            self.assertIn(f'ssl_certificate {tls_path}/cert.pem;', transport)
            self.assertIn(f'ssl_certificate_key {tls_path}/key.pem;', transport)
            self.assertIn('ssl_protocols TLSv1.2 TLSv1.3;', transport)
            # 測試生成的外部網址，防止把官網容器端口 8443 或錯誤的管理端口交給瀏覽器。
            suffix = ':27182' if name == 'admin' else ''
            self.assertIn('error_page 497 = @https_navigation;', transport)
            self.assertIn('if ($request_method !~ ^(GET|HEAD)$) { return 400; }', transport)
            self.assertIn(f'if (${name}_redirect_host = "") {{ return 400; }}', transport)
            self.assertIn(f'return 302 https://${name}_redirect_host{suffix}$request_uri;', transport)

    def test_production_redirects_use_only_installed_certificate_names(self):
        result = self.run_entry('check-config')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len((self.root / 'calls').read_text().splitlines()), 1)
        public = self.root / 'public-names.map'
        names = ['casino.ye.wang', 'crab.ye.wang', 'ye.wang', '203.0.113.10']
        self.assertEqual(public.read_text().splitlines(), [f'{name} {name};' for name in names])
        self.assertEqual((self.root / 'admin-names.map').read_text(), 'ye.wang ye.wang;\n203.0.113.20 203.0.113.20;\n')
        # 憑證的 IP 改變或回復時，更新映射即可，不啟動另一個 Nginx。
        self.assertEqual(self.run_entry('refresh-redirects', GATEWAY_PUBLIC_SAN='IP Address:203.0.113.21').returncode, 0)
        self.assertEqual(public.read_text(), '203.0.113.21 203.0.113.21;\n')
        self.assertFalse((self.root / 'calls').exists())
        self.assertNotEqual(self.run_entry('refresh-redirects', CERT_EXIT='1').returncode, 0)

    def test_personal_site_shares_listener_but_only_redirects_with_its_san(self):
        """先部署带个人站的网关，再扩展证书。允许跳转的域名随证书回滚。"""
        self.assertEqual(self.run_entry('check-config').returncode, 0)
        public = self.root / 'public-names.map'
        self.assertNotIn('www.ye.wang', public.read_text())
        transport = self.root / 'personal-transport.conf'
        self.assertEqual(transport.read_text(), (self.root / 'public-transport.conf').read_text().replace(' default_server;', ';'))
        self.assertIn('server_name www.ye.wang;', (self.root / 'nginx.conf').read_text())
        self.assertEqual(self.run_entry('refresh-redirects', GATEWAY_PUBLIC_SAN='DNS:www.ye.wang, DNS:www.ye.wang.example').returncode, 0)
        self.assertEqual(public.read_text(), 'www.ye.wang www.ye.wang;\n')
        self.assertNotIn('www.ye.wang', (self.root / 'admin-names.map').read_text())
        self.assertEqual(self.run_entry('refresh-redirects').returncode, 0)
        self.assertNotIn('www.ye.wang', public.read_text())
        self.assertEqual(self.run_entry(LAB_HTTP_TEST='true', CERT_EXIT='1').returncode, 0)
        self.assertEqual(transport.read_text(), 'listen 8080;\n')

    def test_http_needs_no_certificate_and_switching_back_restores_tls(self):
        """HTTP移除兩組憑證，管理端內外27181一致；切回後恢復TLS。"""
        result = self.run_entry(LAB_HTTP_TEST='true', CERT_EXIT='1')
        self.assertEqual(result.returncode, 0, result.stderr)
        config = (self.root / 'nginx.conf').read_text()
        self.assertNotIn('acme-stream.conf', config)
        self.assertNotIn('https-redirect.conf', config)
        self.assertIn('8080 "default-src', config)
        for name, port in (('admin', 27181), ('public', 8080)):
            self.assertEqual((self.root / f'{name}-transport.conf').read_text(), f'listen {port} default_server;\n')
        self.assertEqual(self.run_entry().returncode, 0)
        self.assertIn('ssl_certificate ', (self.root / 'admin-transport.conf').read_text())
        self.assertIn('ssl_certificate ', (self.root / 'public-transport.conf').read_text())

    def test_legacy_host_and_ports_are_ignored_but_invalid_mode_stops_nginx(self):
        """已移除的設定不能改變固定listener或注入Nginx；模式錯拼仍拒絕。"""
        result = self.run_entry(LAB_HTTP_TEST='true', ADMIN_HOST='bad; include /other;',
                                ADMIN_HTTP_PORT='80', PUBLIC_HTTP_PORT='27181')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / 'admin-transport.conf').read_text(), 'listen 27181 default_server;\n')
        for mode in ('TRUE', '1', 'http;'):
            self.assertNotEqual(self.run_entry(LAB_HTTP_TEST=mode).returncode, 0)
            self.assertFalse((self.root / 'calls').exists())

    def test_nginx_check_failure_stops_startup(self):
        """TLS／Nginx設定檢查失敗時不能繼續開管理入口。"""
        self.assertNotEqual(self.run_entry(GATEWAY_CHECK_EXIT='1').returncode, 0)
        self.assertEqual(len((self.root / 'calls').read_text().splitlines()), 1)


class DeploymentFilesTests(unittest.TestCase):
    """用暫存來源及命令替身核對建置邊界；不呼叫真正Docker。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='lab deploy ')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        (self.root / 'deploy').mkdir()
        self.entry = self.root / 'deploy/lab.sh'
        self.entry.write_text((Path(__file__).resolve().parents[1] / 'deploy/lab.sh').read_text())
        (self.root / '.dockerignore').write_text('**\n')
        # 舊.env不可被執行或傳給Compose。
        (self.root / '.env').write_text('ADMIN_HOST=unused\nCOMPOSE_PROJECT_NAME=wrong-volume\n')
        binary = self.root / 'bin'
        binary.mkdir()
        docker = binary / 'docker'
        docker.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$LAB_DOCKER_CALLS"\n')
        docker.chmod(0o700)
        self.calls = self.root / 'calls'
        self.env = {**os.environ, 'PATH': str(binary) + os.pathsep + os.environ['PATH'],
                    'LAB_DOCKER_CALLS': str(self.calls)}

    def run_command(self, *args):
        """保留含空格的專案路徑，驗證檢查與Compose參數都正確引用。"""
        return subprocess.run(['sh', str(self.entry), *args], env=self.env,
                              capture_output=True, text=True, timeout=30)

    def backup_tool(self):
        """使用實際的專案相對位置，僅替換測試身份及 Linux UUID 來源。"""
        state = self.root / 'secrets/host'
        state.mkdir(parents=True)
        wrapper = self.root / 'secrets/bin/lab-backup'
        wrapper.parent.mkdir()
        source = (Path(__file__).resolve().parents[1] / 'deploy/backup.sh').read_text()
        wrapper.write_text(source.replace('[ "$(id -u)" = 0 ]', 'true')
                           .replace('$(cat /proc/sys/kernel/random/uuid)', 'synthetic'))
        return wrapper, state

    def test_missing_dockerfile_stops_before_docker(self):
        for args in [('http', 'build', '--pull', 'public-api', 'gateway'), ('build', '--pull')]:
            result = self.run_command(*args)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('deploy/Dockerfile.gateway', result.stderr)
            self.assertFalse(self.calls.exists())

    def test_backend_build_does_not_require_frontend(self):
        result = self.run_command('http', 'build', '--pull', 'public-api')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls.read_text().splitlines()[-3:], ['build', '--pull', 'public-api'])

    def test_snapshot_binds_project_versions_and_rejects_symlink(self):
        versions = self.root / 'versions'
        versions.mkdir(mode=0o700)
        result = self.run_command('snapshot')
        self.assertEqual(result.returncode, 0, result.stderr)
        args = self.calls.read_text().splitlines()
        self.assertEqual(args[args.index('--volume') + 1], f'{versions}:/versions')
        self.calls.unlink()
        versions.rename(self.root / 'elsewhere')
        versions.symlink_to(self.root / 'elsewhere')
        self.assertNotEqual(self.run_command('snapshot').returncode, 0)
        self.assertFalse(self.calls.exists())

    def test_scheduled_backup_and_read_only_preview_under_host_lock(self):
        """用命令替身核對排程、手動備份、唯讀預覽及回退後的舊映像。"""
        wrapper, state = self.backup_tool()
        (state / 'project').write_text('/wrong/old/project')
        (self.root / 'versions').mkdir()
        pointer = self.root / 'secrets/active-volume'
        pointer.write_text('lab-restore-good@sqlite11')
        for command in ('logger', 'flock'):
            path = self.root / 'bin' / command
            path.write_text('#!/bin/sh\necho "$*" >> "$TEST_ROOT/trace"\n')
            path.chmod(0o700)
        def invoke(command):
            subprocess.run(['sh', str(wrapper), command], check=True, capture_output=True, timeout=10,
                           env={**self.env, 'TEST_ROOT': str(state)})
            return self.calls.read_text().splitlines()

        self.assertEqual(invoke('run')[-2:], ['snapshot', '/versions'])
        self.assertEqual(invoke('scheduled')[-3:], ['snapshot', '/versions', '--scheduled'])
        preview = invoke('preview-prune')
        self.assertIn(f'{self.root}/versions:/versions:ro', preview)
        self.assertEqual(preview[-3:], ['snapshot', '/versions', '--preview-prune'])
        pointer.write_text('lab-backend_lab_data@sqlite10')
        self.assertEqual(invoke('scheduled')[-2:], ['snapshot', '/versions'])
        trace = (state / 'trace').read_text()
        self.assertEqual(trace.count('-w 60 9'), 4)
        self.assertEqual(trace.count('lab-backup OK'), 3)

    def test_complete_code_without_initial_data_builds_and_empty_ignore_is_rejected(self):
        for name in ('public_frontend/deliverables/logo/casino-symbol.svg', 'deploy/Dockerfile.gateway', 'deploy/nginx.conf.template', 'deploy/acme-stream.conf', 'deploy/https-redirect.conf', 'deploy/gateway-entrypoint.sh',
                     'admin_frontend/admin/index.html', 'admin_frontend/admin/app.js', 'admin_frontend/admin/style.css',
                     'public_frontend/dist/lab.html', 'public_frontend/dist/lab.js', 'public_frontend/dist/api.js',
                     'public_frontend/dist/lab.css', 'public_frontend/dist/gold.css'):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('# synthetic source\n')
        # 只创建合成占位文件，不从实际站点复制内容。缺少个人站文件时也应在构建前停止。
        self.assertIn('personal_frontend/dist/index.html', self.run_command('check-web').stderr)
        for entry in (Path(__file__).resolve().parents[1] / '.dockerignore').read_text().splitlines():
            if entry.startswith('!personal_frontend/dist/') and not entry.endswith('/'):
                path = self.root / entry[1:]
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('synthetic\n')
        result = self.run_command('check-web')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.calls.exists())
        result = self.run_command('http', 'build', '--pull', 'public-api', 'gateway')
        self.assertEqual(result.returncode, 0, result.stderr)
        args = self.calls.read_text().splitlines()
        self.assertIn(str(self.root / 'deploy/compose.http.yml'), args)
        self.assertEqual(args[args.index('--env-file') + 1], '/dev/null')
        self.assertEqual(args[args.index('--project-name') + 1], 'lab-backend')
        self.assertEqual(args[-4:], ['build', '--pull', 'public-api', 'gateway'])
        self.calls.unlink()
        (self.root / '.dockerignore').write_text('')
        for args in [('build', '--pull'), ('http', 'build', 'public-api')]:
            result = self.run_command(*args)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('.dockerignore', result.stderr)
            self.assertFalse(self.calls.exists())

    def test_external_check_reports_a_wrong_redirect(self):
        """以 curl 替身驗證端口／名稱矩陣及失敗退出碼，不連外。"""
        curl = self.root / 'bin/curl'
        curl.write_text('''#!/bin/sh
for arg do url=$arg; done
case "$url" in
  http://www.ye.wang:27182/*) echo "${PERSONAL_ADMIN:-302} https://${url#http://}" ;;
  http://*:27182/*) echo "302 https://${url#http://}" ;;
  http://*:443/*) dest=${url#http://}; echo "302 https://${dest%:443/*}/${dest#*:443/}" ;;
  http://*) echo "${REDIRECT:-301} https://${url#http://}" ;;
  https://*:27182/api/v1/auth/session) printf '401 ' ;;
  https://www.ye.wang/api/*|https://www.ye.wang/data/*|https://www.ye.wang/lab.js) printf '%s ' "${PERSONAL_MISS:-404}" ;;
  https://*) printf '200 ' ;;
esac
''')
        curl.chmod(0o700)
        args = ['sh', str(Path(__file__).resolve().parents[1] / 'deploy/check-site.sh'), '203.0.113.10']
        result = subprocess.run(args, env=self.env, text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count('通過'), 4)
        full = subprocess.run([*args, '--www'], env=self.env, text=True, capture_output=True, timeout=10)
        self.assertEqual(full.returncode, 0, full.stderr)
        self.assertIn('www.ye.wang 通過', full.stdout)
        broken = subprocess.run([*args, '--www'], env={**self.env, 'PERSONAL_ADMIN': '400'},
                                text=True, capture_output=True, timeout=10)
        self.assertNotEqual(broken.returncode, 0)
        self.assertIn('http://www.ye.wang:27182/（收到 400 https://www.ye.wang:27182/，'
                      '预期 302 https://www.ye.wang:27182/）', broken.stderr)
        mixed = subprocess.run([*args, '--www'], env={**self.env, 'PERSONAL_MISS': '200'}, capture_output=True, timeout=10)
        self.assertNotEqual(mixed.returncode, 0)
        result = subprocess.run(args, env={**self.env, 'REDIRECT': '200'}, capture_output=True, timeout=10)
        self.assertNotEqual(result.returncode, 0)

    def test_restore_volume_is_external_and_cannot_be_chosen_by_environment(self):
        self.env['LAB_DATA_VOLUME'] = 'foreign'
        self.assertEqual(self.run_command('config', '--quiet').returncode, 0)
        override = str(self.root / 'deploy/compose.recovery.yml')
        self.assertNotIn(override, self.calls.read_text().splitlines())
        (self.root / 'secrets').mkdir()
        pointer = self.root / 'secrets/active-volume'
        pointer.write_text('lab-restore-demo\n')
        self.assertEqual(self.run_command('config', '--quiet').returncode, 0)
        self.assertIn(override, self.calls.read_text().splitlines())
        docker = self.root / 'bin/docker'
        docker.write_text('#!/bin/sh\necho "$LAB_DATA_VOLUME $LAB_IMAGE_TAG" > "$LAB_DOCKER_CALLS"\n')
        self.env['LAB_IMAGE_TAG'] = 'foreign'
        for tag in ('sqlite10','sqlite11'):
            pointer.write_text(f'lab-restore-demo@{tag}\n')
            self.assertEqual(self.run_command('config','--quiet').returncode,0)
            self.assertEqual(self.calls.read_text().strip(),f'lab-restore-demo {tag}')
        pointer.write_text('foreign\n')
        self.assertNotEqual(self.run_command('config', '--quiet').returncode, 0)

    def test_host_cutover_rolls_back_if_readiness_fails(self):
        """使用 Docker 和 Compose 命令替身，核對失敗確實恢復原卷並保留監測。"""
        wrapper, private = self.backup_tool()
        secrets = self.root / 'secrets'
        (self.root / 'bin/flock').write_text('#!/bin/sh\nexit 0\n')
        (self.root / 'bin/flock').chmod(0o700)
        self.entry.write_text('''set -eu
v=lab-backend_lab_data
if [ -e secrets/active-volume ]; then v=$(cat secrets/active-volume); fi
echo "$v $*" >> "$TEST_STATE/trace"
case "$1" in
  ps) echo watch ;;
  exec) if [ "${v%@*}" = lab-restore-broken ] && [ "$3" = public-api ]; then exit 1; fi ;;
esac
''')
        def activate(name, command='activate'):
            return subprocess.run(['sh', str(wrapper), command, name], env={**self.env, 'TEST_STATE': str(private)},
                                  capture_output=True, timeout=10).returncode
        self.assertNotEqual(activate('lab-restore-broken'), 0)
        self.assertEqual((secrets / 'active-volume').read_text().strip(), 'lab-backend_lab_data')
        self.assertIn('lab-backend_lab_data watch', (private / 'trace').read_text())
        self.assertEqual(activate('lab-restore-good'), 0)
        self.assertEqual((secrets / 'active-volume').read_text().strip(), 'lab-restore-good')
        self.assertEqual((secrets / 'previous-volume').read_text().strip(), 'lab-backend_lab_data')

        (self.root / 'versions').mkdir()
        # 新版健康检查失败时，原卷须连同旧 API 和 gateway 标签一起恢复。
        self.assertNotEqual(activate('lab-restore-broken','activate11'), 0)
        self.assertEqual((secrets / 'active-volume').read_text().strip(), 'lab-restore-good@sqlite10')
        trace = (private / 'trace').read_text()
        self.assertIn('lab-restore-broken@sqlite11 up -d --no-build', trace)
        self.assertIn('lab-restore-good@sqlite10 watch', trace)
        self.assertEqual(activate('lab-restore-next','activate11'), 0)
        self.assertEqual((secrets / 'active-volume').read_text().strip(), 'lab-restore-next@sqlite11')
        self.assertNotEqual(activate('lab-restore-wrong','rollback10'), 0)
        self.assertEqual(activate('lab-restore-good','rollback10'), 0)
        self.assertEqual((secrets / 'active-volume').read_text().strip(), 'lab-restore-good@sqlite10')

    def test_verify_uses_password_file_only_for_legacy_versions(self):
        """主機上沒有備份密碼時也能驗證新版本。兩種封裝同時存在則拒絕。"""
        script, state = self.backup_tool()
        flock = self.root / 'bin/flock'
        flock.write_text('#!/bin/sh\nexit 0\n')
        flock.chmod(0o700)
        bundle = self.root / 'versions/demo'
        bundle.mkdir(parents=True)
        for name in ('site.json', 'public.zip', 'database.zip'):
            (bundle / name).touch()
        docker = self.root / 'bin/docker'
        docker.write_text('#!/bin/sh\nif [ "$1" = run ]; then echo "$*" > "$LAB_DOCKER_CALLS"; cat >> "$LAB_DOCKER_CALLS"; fi\n')
        def verify():
            return subprocess.run(['sh', str(script), 'verify', 'demo'], capture_output=True, timeout=10,
                                  env={**self.env, 'TEST_ROOT': str(state)}).returncode
        self.assertEqual(verify(), 0)
        self.assertIn(f'type=bind,src={bundle},dst=/input,readonly', self.calls.read_text())
        self.assertIn('/input/database.zip', self.calls.read_text())
        def offline(*args):
            return subprocess.run(['sh',str(script),*args], capture_output=True,timeout=10,
                                  env={**self.env,'TEST_ROOT':str(state)}).returncode
        self.assertEqual(offline('verify10','demo'),0)
        self.assertIn('lab-api:sqlite10',self.calls.read_text())
        self.assertEqual(offline('rebuild10','demo'),0)
        self.assertIn('lab-api:sqlite10',self.calls.read_text())
        self.assertIn('--apply',self.calls.read_text())
        self.assertEqual(offline('preview11','demo'),0)
        self.assertIn('dst=/source,readonly,volume-nocopy',self.calls.read_text())
        self.assertNotIn('--apply',self.calls.read_text())
        self.assertEqual(offline('upgrade11','demo'),0)
        self.assertIn('src=lab-restore-synthetic,dst=/data',self.calls.read_text())
        self.assertIn('--target /data --versions /versions --apply',self.calls.read_text())
        self.assertNotEqual(offline('upgrade11','../bad'),0)
        (bundle / 'database.enc').touch()
        self.assertNotEqual(verify(), 0)
        (bundle / 'database.zip').unlink()
        self.assertNotEqual(verify(), 0)
        (state / 'backup-password').write_text('synthetic-only\n')
        self.assertEqual(verify(), 0)
        self.assertIn('/input/database.enc', self.calls.read_text())
        self.assertTrue(self.calls.read_text().endswith('synthetic-only\n'))

    def test_root_gitignore_protects_data_and_keeps_deployable_code(self):
        """用真正Git比對合成路徑；不讀私人檔案、不更改本專案索引。"""
        (self.root / '.gitignore').write_text((Path(__file__).resolve().parents[1] / '.gitignore').read_text())
        subprocess.run(['git', 'init', '-q', str(self.root)], check=True, capture_output=True)
        private = ['lab.json', 'public_frontend/dist/data/lab.json', 'public_frontend/dist/data/extra.json',
                   'public_frontend/dist/assets/photo.png', 'public_frontend/dist/assets/papers/example.pdf',
                   '.env', '.env.example', '.env.local', 'public_frontend/.env', 'public_frontend/.env.example',
                   'secrets/tls/key.pem', 'secrets/host/ip', 'secrets/host/lego/accounts/contact.json',
                   'secrets/bin/lab-tls', 'secrets/bin/lab-backup', 'elsewhere/key.pem', 'elsewhere/test.key', 'elsewhere/test.p12',
                   'elsewhere/test.pfx', 'storage/content/content.db', 'copy.db-journal', 'copy.db-mj123',
                   'copy.sqlite-wal', 'copy.sqlite3-shm', 'copy.csv', 'copy.enc', 'backup.tar.gz',
                   'backup.zip', 'imports/people.csv', 'exports/data.json', 'backups/manifest.json',
                   'versions/example/manifest.json', 'versions/.copy.partial/unlisted-file',
                   'maintenance/cron/before', 'maintenance/scripts/lab-backup', 'maintenance/upgrades/run/SHA256SUMS',
                   '.venv/bin/python', 'public_frontend/node_modules/example/index.js', '__pycache__/app.pyc']
        code = ['.gitignore', '.dockerignore', 'deploy/Dockerfile', 'deploy/compose.yml',
                'deploy/Dockerfile.gateway', 'deploy/nginx.conf.template', 'public_frontend/dist/lab.html',
                'public_frontend/dist/api.js', 'public_frontend/contracts/public-api.d.ts',
                'docs/public-openapi.json', 'lab_backend/store.py', 'scripts/prepare_initial_data.py']
        result = subprocess.run(['git', '-c', 'core.excludesFile=/dev/null', 'check-ignore', '--no-index', '--stdin'],
                                cwd=self.root, input='\n'.join(private + code) + '\n', text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(set(result.stdout.splitlines()), set(private))


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='lab-maintenance-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = Store(self.root / 'storage')
        self.state = state_from_sample(sample_data())
        self.store.initialize(self.state)
        self.web = self.root / 'web'
        (self.web / 'assets').mkdir(parents=True)
        (self.web / 'assets/logo.svg').write_text('<svg/>')
        (self.web / 'site.json').write_text(json.dumps({'siteSettings': {'name': 'Synthetic Lab'}}))

    def dated_snapshot(self, versions, timestamp):
        """以固定 UTC 時間產生真實三件組，版本名、靜態清單及整站文件一致。"""
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.fromisoformat(timestamp).astimezone(tz)
        with patch('scripts.maintenance.datetime', Clock):
            return versions / snapshot(self.store, versions)['version']

    def test_retention_calendar_and_monitor_grace(self):
        """三個日曆月要跨年、閏年及短月。最長兩次排程間隔 11 天，另有一天寬限。"""
        self.assertEqual(retention_cutoff(date(2027, 1, 11)), date(2026, 10, 11))
        self.assertEqual(retention_cutoff(date(2028, 5, 31)), date(2028, 2, 29))
        self.assertEqual(retention_cutoff(date(2027, 5, 30)), date(2027, 2, 28))
        self.paired_backup()
        jobs = backup_state(self.store)
        for days, overdue in [(11, False), (13, True)]:
            for kind in ('database', 'static'):
                jobs[kind]['lastSuccessAt'] = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
            with patch('scripts.maintenance.backup_state', return_value=jobs), patch('sys.stderr', io.StringIO()):
                report = monitor(self.store, lambda *_: 200, min_free=1)
            self.assertEqual(any(a['code'] == 'BACKUP_OVERDUE' for a in report['alerts']), overdue)

    def test_scheduled_retention_after_restore_and_preview(self):
        """UTC+8 界線當日不刪，mtime 不參與日期判斷，手動備份與預覽都不清理。"""
        self.web.rename(self.store.root / 'public')
        versions = self.root / 'versions'
        versions.mkdir()
        old = self.dated_snapshot(versions, '2026-09-20T15:59:59Z')
        boundary = self.dated_snapshot(versions, '2026-09-20T16:00:00Z')
        os.utime(boundary, (1, 1))
        with patch('scripts.maintenance.lab_now', return_value=datetime.fromisoformat('2026-12-21T02:30:00+08:00')):
            recent = self.dated_snapshot(versions, '2026-12-17T13:21:07Z')
            before = backup_state(self.store)
            with patch.dict(os.environ, {'LAB_STORAGE': str(self.store.root)}), \
                    patch('sys.argv', ['maintenance', 'snapshot', str(versions), '--preview-prune']), \
                    patch('sys.stdout', new_callable=io.StringIO) as output:
                self.assertEqual(main(), 0)
            self.assertEqual(json.loads(output.getvalue()), {'cutoff': '2026-09-21', 'expired': [old.name]})
            self.assertEqual(backup_state(self.store), before)
            self.assertTrue(old.exists())
            result = snapshot(self.store, versions, scheduled=True)
        self.assertTrue(result['verified'])
        self.assertEqual(result['removed'], 1)
        self.assertEqual(set(versions.iterdir()), {boundary, recent, versions / result['version']})
        self.assertEqual(backup_state(self.store)['snapshot']['version'], result['version'])

    def test_failed_snapshot_or_rehearsal_never_prunes(self):
        self.web.rename(self.store.root / 'public')
        versions = self.root / 'versions'
        versions.mkdir()
        old = self.dated_snapshot(versions, '2024-01-01T02:30:00Z')
        for stage in ('write_static', 'rebuild'):
            with patch('scripts.maintenance.' + stage, side_effect=ValueError('failed')), \
                    self.assertRaises(ValueError), patch('sys.stderr', io.StringIO()):
                snapshot(self.store, versions, scheduled=True)
            self.assertEqual(list(versions.iterdir()), [old])
            self.assertFalse(backup_state(self.store)['snapshot']['ok'])

    def test_retention_skips_unknown_or_damaged_directories(self):
        """不碰手工標記、舊加密檔、錯配版本、外部連結、硬連結或暫存資料。"""
        self.web.rename(self.store.root / 'public')
        versions = self.root / 'versions'
        versions.mkdir()
        def make_old():
            return self.dated_snapshot(versions, '2024-01-01T00:00:00Z')
        (make_old() / '.keep').touch()
        encrypted = make_old()
        (encrypted / 'database.zip').rename(encrypted / 'database.enc')
        (make_old() / 'site.json').unlink()
        (make_old() / 'database.zip').write_bytes(b'corrupt')
        (make_old() / 'public.zip').write_bytes(b'corrupt')
        make_old().rename(versions / '20240101T000000Z-123456abcdef')
        make_old().rename(versions / '.writing-test')
        (versions / 'upgrade-review.json').touch()
        outside = self.root / 'external'
        make_old().rename(outside)
        (versions / '20240101T000000Z-abcdef123456').symlink_to(outside)
        path = make_old() / 'site.json'
        path.rename(self.root / 'external-site')
        path.symlink_to(self.root / 'external-site')
        os.link(make_old() / 'database.zip', self.root / 'copy')
        previous = set(versions.iterdir())
        self.assertEqual(retention_plan(versions)['expired'], [])
        self.assertEqual(snapshot(self.store, versions, scheduled=True)['removed'], 0)
        self.assertTrue(previous <= set(versions.iterdir()))
        self.assertTrue((outside / 'site.json').exists())
        self.assertTrue((self.root / 'external-site').exists())
        link = self.root / 'alias'
        link.symlink_to(versions)
        with self.assertRaises(ValueError):
            retention_plan(link)

    def test_capacity_rejection_leaves_content_and_audit_editable(self):
        """縮小門檻重現跨界寫入，不配置真實32MiB；失敗後仍能讀取與刪除。"""
        before = self.store.read(include_audit=True)
        baseline = max(sum(json_size(row) for row in rows) for rows in before.values())
        with patch('lab_backend.store.MAX_FILE', baseline + 512):
            def over(state):
                state['people'][0]['bioMarkdown'] = 'X' * 10000
            with self.assertRaises(ValueError): self.store.change(over)
            self.assertEqual(before, self.store.read(include_audit=True))
            # 刪除無關聯的第二位成員仍可提交。
            self.store.change(lambda s: s['people'].pop(1))
            self.assertEqual(len(self.store.read()['people']), 2)
            other = Store(self.root / 'new-storage')
            oversized = copy.deepcopy(before); oversized['people'][0]['bioMarkdown'] = 'X' * 10000
            with self.assertRaises(ValueError): other.initialize(oversized)
            self.assertFalse(other.root.exists())
            with self.assertRaises(ValueError): self.store.replace(oversized)
            self.assertEqual(len(self.store.read()['people']), 2)

    def test_import_preview_apply_and_single_record_share_limits(self):
        batch = self.root / 'batch'; batch.mkdir()
        person = MODELS['people'](role='phd_student', id='large', familyName='Test', givenName='Large', bioMarkdown='X' * 12000).model_dump()
        (batch / 'people.csv').write_text(encode_csv('people', [person], private=False))
        before = self.store.read(include_audit=True)
        # CSV大小本身合法，但單筆不能大到管理HTTP表單無法編輯。
        with patch('lab_backend.store.MAX_REQUEST', 8192):
            for apply in (False, True):
                with self.assertRaises(ValueError): import_csv(self.store, batch, apply)
                self.assertEqual(before, self.store.read(include_audit=True))
        # CSV標頭／轉義比JSON更大時，也必須守住恢復讀取邊界。
        asset = {**MODELS['assets'](id='quoted', url='/assets/logo.svg', metadata={'caption': '"' * 5000}).model_dump(), **new_metadata('test')}
        json_bytes = json_size(asset)
        csv_bytes = len(encode_csv('assets', [asset]).encode())
        self.assertGreater(csv_bytes, json_bytes)
        with patch('lab_backend.store.MAX_FILE', (json_bytes + csv_bytes) // 2):
            with self.assertRaises(ValueError): validate_capacity({'assets': [asset]})

    def test_health_and_readiness_are_separate(self):
        async def run():
            app = public_app()
            async with app.router.lifespan_context(app):
                self.assertEqual((await helpers.request(app, '/readyz'))[0], 200)
                with patch.object(app.state.store, 'read', side_effect=StoreError('unavailable')):
                    self.assertEqual((await helpers.request(app, '/healthz'))[0], 200)
                    self.assertEqual((await helpers.request(app, '/readyz'))[0], 503)
            self.assertNotIn('/readyz', app.openapi()['paths'])
            self.assertNotIn('/healthz', app.openapi()['paths'])
        with patch.dict(os.environ, {'LAB_STORAGE': str(self.store.root), 'LAB_DEV': 'true'}):
            asyncio.run(run())

    def test_offline_file_check_missing_external_and_symlink(self):
        self.assertTrue(check_files(self.store, self.web)['ok'])
        def update(state):
            state['publications'][0]['pdfPath'] = '/assets/papers/missing.pdf'
            state['people'][0]['portrait'] = 'https://example.invalid/photo.jpg'
        self.store.change(update)
        report = check_files(self.store, self.web)
        self.assertEqual(report['missing'], ['assets/papers/missing.pdf'])
        self.assertEqual(report['externalUnchecked'], 1)
        (self.web / 'assets/papers').mkdir()
        (self.web / 'assets/papers/missing.pdf').symlink_to(self.web / 'assets/logo.svg')
        self.assertFalse(check_files(self.store, self.web)['ok'])

    def test_offline_check_reports_mislabeled_files_without_rewriting_history(self):
        before = self.store.read(include_audit=True)
        (self.web / 'assets/logo.svg').write_bytes(b'%PDF-1.7')
        result = check_files(self.store, self.web, verify_types=True)
        self.assertFalse(result['ok'])
        self.assertEqual(result['invalidTypes'], {'assets': 1})
        self.assertEqual(self.store.read(include_audit=True), before)

    def test_container_probe_uses_internal_targets_without_public_host(self):
        """不開socket：不依賴公開Host，禁止外部proxy並區分503／連線失敗。"""
        with patch('scripts.maintenance.urllib.request.build_opener') as build, \
                patch('scripts.maintenance.urllib.request.ProxyHandler') as proxy:
            opener = build.return_value
            opener.open.return_value.__enter__.return_value.status = 200
            self.assertEqual(container_probe('admin-api', 'readyz'), 200)
            request = opener.open.call_args.args[0]
            self.assertEqual(request.full_url, 'http://admin-api:8000/readyz')
            self.assertIsNone(request.get_header('Host'))
            self.assertIsNone(request.get_header('Cookie'))
            proxy.assert_called_with({})
            error = urllib.error.HTTPError('http://public-api:8000/readyz', 503, 'unavailable', {}, None)
            opener.open.side_effect = error
            self.assertEqual(container_probe('public-api', 'readyz'), 503)
            self.assertIsNone(opener.open.call_args.args[0].get_header('Host'))
            opener.open.side_effect = urllib.error.URLError('unavailable')
            self.assertEqual(container_probe('public-api', 'healthz'), 0)
            with self.assertRaises(ValueError):
                container_probe('external.example', 'readyz')

    def test_monitor_interval_continues_after_alert(self):
        """常駐監測告警後仍採樣；單次命令保留退出碼供操作者判讀。"""
        with patch.dict(os.environ, {'LAB_STORAGE': str(self.store.root)}), \
                patch('scripts.maintenance.monitor', return_value={'ok': False}) as sample, \
                patch('scripts.maintenance.time.sleep', side_effect=[None, KeyboardInterrupt]), \
                patch('sys.stdout', new_callable=io.StringIO):
            with patch('sys.argv', ['maintenance', 'monitor', '--interval', '60']):
                with self.assertRaises(KeyboardInterrupt): main()
            self.assertEqual(sample.call_count, 2)
            with patch('sys.argv', ['maintenance', 'monitor']):
                self.assertEqual(main(), 1)

    def test_photo_month_import_and_backup(self):
        self.web.rename(self.store.root/'public')
        csv = self.root/'csv'
        csv.mkdir()
        photo = dict(id='photo',url='https://example.invalid/one.jpg',
                     metadata=dict(mimeType='image/jpeg',purpose='group_photo',takenAt='2025-12'))
        daily = dict(photo,id='extra',metadata=dict(photo['metadata'],takenAt='2025-12-25'))
        path = csv/'assets.csv'
        path.write_text(encode_csv('assets',[photo,daily],private=False))
        before = self.store.read(include_audit=True)
        for apply in (False,True):
            with self.assertRaises(ValueError):
                import_csv(self.store,csv,apply=apply)
            self.assertEqual(before,self.store.read(include_audit=True))
        path.write_text(encode_csv('assets',[photo],private=False))
        import_csv(self.store,csv)
        import_csv(self.store,csv,apply=True)
        versions = self.root/'versions'
        versions.mkdir()
        bundle = versions/snapshot(self.store,versions,scheduled=True)['version']
        self.assertEqual(read_backup(bundle/'database.zip')['assets'][-1]['metadata']['takenAt'],'2025-12')
        self.assertEqual(json.loads((bundle/'site.json').read_text())['content']['assets'][-1]['metadata']['takenAt'],'2025-12')

    def test_photo_backup_matches_original_before_converting_month(self):
        # 合成有完整日期的旧合照和没有 takenAt 的更早资产，使用真实 ZIP 与配对校验。
        old = self.store.read(include_audit=True)
        del old['assets'][0]['metadata']['takenAt']
        old['assets'].append(dict(id='group', url='https://example.invalid/group.jpg',
                                  metadata=dict(mimeType='image/jpeg',purpose='group_photo',caption=None,
                                                takenAt='2024-02-29'), **new_metadata()))
        version = '20261228T120000Z-0123456789ab'
        db, archive, doc = (self.root/file for file in ('database.zip','public.zip','site.json'))
        with zipfile.ZipFile(db,'w') as out:
            out.comment = BACKUP_MAGIC
            for key, name in FILES.items():
                out.writestr(name,encode_csv(key,old[key]))
        write_static(self.web,archive,version,dict(sha256=file_hash(db),contentHash=content_hash(old)),old)
        data = snapshot_json(version,load_site(self.web),old)
        target = Store(self.root/'restored')
        target.root.mkdir()
        # 即使只差同月中的一天也必须拒绝，不允许先截短日期再核对。
        data['content']['assets'][1]['metadata']['takenAt'] = '2024-02-28'
        doc.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError,'site.json'):
            rebuild(target,archive,db,document=doc,apply=True)
        self.assertEqual(list(target.root.iterdir()),[])
        data['content']['assets'][1]['metadata']['takenAt'] = '2024-02-29'
        doc.write_text(json.dumps(data))
        for apply in (False,True):
            rebuild(target,archive,db,document=doc,apply=apply)
        site_target = Store(self.root/'site-only')
        site_target.root.mkdir()
        rebuild_site(site_target,doc,self.web,apply=True)
        for store in (target,site_target):
            self.assertEqual([r['metadata']['takenAt'] for r in store.read(('assets',))['assets']],[None,'2024-02'])
        data['content']['assets'][1]['metadata']['takenAt'] = '2025-02-29'
        doc.write_text(json.dumps(data))
        with self.assertRaises(ValueError):
            rebuild_site(Store(self.root/'invalid'),doc,self.web)

    def test_online_snapshot_full_and_content_only_recovery(self):
        """同一快照產生三件組，管理持鎖時仍能備份；還原先演練到新卷。"""
        public = self.store.root / 'public'
        self.web.rename(public)
        versions = self.root / 'versions'
        versions.mkdir()
        with self.store.maintenance():
            first = snapshot(self.store, versions)
            second = snapshot(self.store, versions)
        self.assertNotEqual(first, second)
        bundle = versions / first['version']
        self.assertEqual({p.name for p in bundle.iterdir()}, {'site.json', 'public.zip', 'database.zip'})
        self.assertEqual(bundle.stat().st_mode & 0o777, 0o700)
        for path in bundle.iterdir():
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        doc = bundle / 'site.json'
        data = json.loads(doc.read_text())
        self.assertEqual(data['content']['publications'][0]['id'], 'paper0')
        self.assertEqual(set(data['content']), {'people', 'publications', 'assets'})
        self.assertNotIn('created', data['content']['people'][0])
        self.assertNotIn('content', json.loads((public / 'site.json').read_text()))
        self.assertTrue(backup_state(self.store)['snapshot']['ok'])
        target = Store(self.root / 'target'); target.root.mkdir()
        pair = (target, bundle / 'public.zip', bundle / 'database.zip')
        with patch('sys.stdin', None), patch('getpass.getpass', side_effect=AssertionError('不應詢問密碼')):
            rebuild(*pair, document=doc, expected_version=first['version'])
        with self.assertRaises(ValueError): rebuild(*pair, expected_version=second['version'])
        self.assertEqual(list(target.root.iterdir()), [])
        # 有效的 DB 和 ZIP 配上一份改過的 JSON 也不能切換。
        original = doc.read_bytes()
        data['content']['publications'][0]['title'] += ' changed'
        doc.write_text(json.dumps(data))
        with self.assertRaises(ValueError): rebuild(*pair, document=doc, apply=True)
        self.assertEqual(list(target.root.iterdir()), [])
        doc.write_bytes(original)
        rebuild(*pair, document=doc, apply=True)
        recovered = target.read(include_audit=True)
        self.assertEqual(recovered['publications'], self.store.read()['publications'])
        self.assertEqual(recovered['audit'][-1]['action'], 'storage.restored')
        self.assertEqual((target.root / 'public/assets/logo.svg').read_bytes(), (public / 'assets/logo.svg').read_bytes())
        with self.assertRaises(ValueError): rebuild(*pair, document=doc, apply=True)
        portable = Store(self.root / 'portable'); portable.root.mkdir()
        rebuild_site(portable, doc, public, True)
        self.assertEqual(portable.read()['users'], [])
        self.assertEqual([p['id'] for p in portable.read()['publications']], ['paper0', 'paper1', 'paper2'])
        (public / 'assets/logo.svg').unlink()
        with self.assertRaises(ValueError): snapshot(self.store, versions)
        self.assertFalse(backup_state(self.store)['snapshot']['ok'])
        self.assertEqual(len(list(versions.iterdir())), 2)

    def test_plain_database_archive_requires_format_marker(self):
        db = self.root / 'database.zip'
        with patch('lab_backend.cli.password_prompt', side_effect=AssertionError('不應詢問密碼')):
            backup(self.store, db)
        self.assertEqual(read_backup(db), self.store.read(include_audit=True))
        with zipfile.ZipFile(db, 'a') as archive:
            archive.comment = b'LABSQL9'
        with self.assertRaisesRegex(ValueError, '版本'):
            read_backup(db)

    def test_empty_assets_survive_legacy_recovery(self):
        self.store.change(lambda s: s['assets'].clear())
        (self.web / 'assets/logo.svg').unlink()
        db, archive, _ = self.paired_backup()
        target = Store(self.root / 'recovery'); target.root.mkdir()
        rebuild(target, archive, db, 'synthetic-backup-password', apply=True)
        self.assertTrue((target.root / 'public/assets').is_dir())
        (target.root / 'public/assets').rmdir()
        self.assertFalse(check_files(target, target.root / 'public')['ok'])

    def test_init_resumes_interrupted_directory_publish(self):
        target = Store(self.root / 'interrupted')
        rename = Path.rename
        def interrupt(source, dest):
            if dest == target.root / 'private':
                raise OSError('interrupted')
            return rename(source, dest)
        with patch.object(Path, 'rename', interrupt), self.assertRaises(OSError):
            target.initialize()
        target.initialize()
        self.assertEqual(target.read()['people'], [])
        with self.assertRaises(StoreError): target.initialize()

    def paired_backup(self):
        db, static = self.root / 'database.enc', self.root / 'static.zip'
        with patch('lab_backend.cli.password_prompt', return_value='synthetic-backup-password'):
            backup(self.store, db, version='release-1')
        manifest = backup_static(self.store, self.web, static, 'release-1', db)
        return db, static, manifest

    def test_paired_backup_restore_preserves_order_and_manifest(self):
        db, static, manifest = self.paired_backup()
        self.assertEqual(manifest['databaseSha256'], file_hash(db))
        self.assertEqual(manifest['files'][0]['path'], 'assets/logo.svg')
        self.assertEqual(verify_static(static, db), manifest)
        self.assertTrue(monitor(self.store, lambda *_: 200, min_free=1)['ok'])
        status_path = self.store.admin_path.parent / 'backup-status.json'
        status = backup_state(self.store); status['database']['version'] = 'newer'
        status_path.write_text(json.dumps(status))
        with patch('sys.stderr', new_callable=io.StringIO):
            report = monitor(self.store, lambda *_: 200, min_free=1)
        self.assertIn('BACKUP_VERSION_MISMATCH', {a['code'] for a in report['alerts']})
        target = self.root / 'restored-web'
        self.assertFalse(restore_static(static, db, target)['applied'])
        self.assertFalse(target.exists())
        restore_static(static, db, target, apply=True)
        self.assertEqual((target / 'assets/logo.svg').read_text(), '<svg/>')
        with self.assertRaises(FileExistsError): restore_static(static, db, target, apply=True)
        before = [p['id'] for p in Store(self.store.root, public=True).read()['publications']]
        self.store.change(lambda s: s['publications'].clear())
        with patch('sys.stdin', io.StringIO('synthetic-backup-password\n')):
            restore(self.store, db, apply=True)
        self.assertEqual([p['id'] for p in Store(self.store.root, public=True).read()['publications']], before)

    def test_static_backup_rejects_wrong_version_changed_content_and_self_output(self):
        db, static, _ = self.paired_backup()
        with self.assertRaises(ValueError): backup_static(self.store, self.web, self.root / 'wrong.zip', 'wrong', db)
        self.assertFalse(backup_state(self.store)['static']['ok'])
        with self.assertRaises(ValueError): backup_static(self.store, self.web, self.web / 'assets/self.zip', 'release-1', db)
        self.store.change(lambda s: s['people'][0].update(bioMarkdown='Changed'))
        with self.assertRaises(ValueError): backup_static(self.store, self.web, self.root / 'changed.zip', 'release-1', db)
        corrupted = self.root / 'bad.zip'
        with zipfile.ZipFile(static) as src, zipfile.ZipFile(corrupted, 'w') as dst:
            for name in src.namelist(): dst.writestr(name, b'changed' if name == 'assets/logo.svg' else src.read(name))
        with self.assertRaises(ValueError): verify_static(corrupted, db)
        mismatch = self.root / 'other.enc'; mismatch.write_bytes(b'not the matching database')
        with self.assertRaises(ValueError): verify_static(static, mismatch)

    def test_backup_failure_and_persistent_503_raise_alerts(self):
        with patch('lab_backend.cli.password_prompt', side_effect=ValueError('cancelled')):
            with self.assertRaises(ValueError): backup(self.store, self.root / 'failed.enc', version='failure')
        self.assertFalse(backup_state(self.store)['database']['ok'])
        probe = lambda service, endpoint: 200 if endpoint == 'healthz' else 503
        with patch('scripts.maintenance.shutil.disk_usage', return_value=type('Disk', (), {'free': 10})()), patch('sys.stderr', new_callable=io.StringIO) as err:
            for index in range(3):
                report = monitor(self.store, probe, min_free=20)
                alerts = {a['code'] for a in report['alerts']}
                self.assertEqual('CONTENT_UNAVAILABLE' in alerts, index == 2)
            self.assertTrue({'LOW_DISK', 'BACKUP_FAILED_OR_MISSING', 'BACKUP_OVERDUE'} <= alerts)
            self.assertIn('ALERT', err.getvalue())
            self.assertNotIn('PROCESS_UNAVAILABLE', alerts)
            recovered = monitor(self.store, lambda *_: 200, min_free=1)
            self.assertEqual(recovered['counters'], {'public-api': 0, 'admin-api': 0})
            (self.store.admin_path.parent / 'monitor-state.json').write_text('{broken')
            invalid = monitor(self.store, lambda *_: 200, min_free=1)
            self.assertIn('MONITOR_STATE_INVALID', {a['code'] for a in invalid['alerts']})

    def test_snapshot_waits_for_media_or_reports_failed_attempt(self):
        """用真正的文件锁和可控的时钟模拟短暂争用与超时，不实际等待十秒。"""
        self.web.rename(self.store.root / 'public')
        versions = self.root / 'versions'
        versions.mkdir()
        lock = self.store.admin_path.parent / 'backup.lock'
        first = snapshot(self.store, versions)
        prior = backup_state(self.store)
        with exclusive_lock(lock), patch('lab_backend.cli.SNAPSHOT_LOCK_SECONDS', 0):
            with self.assertRaises(BlockingIOError):
                snapshot(self.store, versions)
            failed = backup_state(self.store)
            self.assertFalse(failed['snapshot']['ok'])
            self.assertNotEqual(failed['snapshot']['version'], first['version'])
            self.assertEqual(failed['snapshot']['lastSuccessAt'], prior['snapshot']['lastSuccessAt'])
            for part in ('database', 'static'):
                self.assertEqual(failed[part], prior[part])
            report = monitor(self.store, lambda *_: 200, min_free=1)
            self.assertIn({'code': 'BACKUP_FAILED_OR_MISSING', 'kind': 'snapshot'}, report['alerts'])
        self.assertEqual([p.name for p in versions.iterdir()], [first['version']])

        # 第一次重试时结束模拟上传，必须只生成一个新版本。
        from contextlib import ExitStack
        with ExitStack() as occupied:
            occupied.enter_context(exclusive_lock(lock))
            with patch('lab_backend.store.time.sleep', side_effect=lambda _: occupied.close()) as sleep:
                second = snapshot(self.store, versions)
            sleep.assert_called_once()
        self.assertEqual(len(list(versions.iterdir())), 2)
        self.assertEqual(backup_state(self.store)['snapshot']['version'], second['version'])
        self.assertTrue(monitor(self.store, lambda *_: 200, min_free=1)['ok'])

    def test_audit_bytes_warn_before_limit_even_for_an_empty_filter(self):
        """计入中文、引号和换行的实际字节数，无须读取整张历史表到内存。"""
        self.store.change(lambda state: [audit(state, 'admin1', 'event', '数据"\n' * 12)
                                         for _ in range(16)], resources=())
        size = sum(json_size(row) for row in self.store.read(include_audit=True)['audit'])
        with patch('lab_backend.store.MAX_FILE', size * 2):
            self.assertEqual(self.store.read_audit(limit=1)['warnings'], [])
        with patch('lab_backend.store.MAX_FILE', size * 4 // 3):
            page = self.store.read_audit(actor='absent')
            self.assertEqual(page['total'], 0)
            self.assertIn('75%', page['warnings'][0])
            report = monitor(self.store, lambda *_: 200, min_free=1)
            self.assertIn({'code': 'AUDIT_CAPACITY', 'bytes': size}, report['alerts'])
            self.store.change(lambda state: audit(state, 'admin1', 'another'), resources=())
            self.assertEqual(self.store.read_audit(limit=1)['total'], 17)

    def test_shared_locks_reject_competing_jobs_and_release_after_error(self):
        """維運工作不可並行；錯誤後鎖須釋放，仍拒絕符號連結。"""
        with self.assertRaises(ValueError):
            with self.store.maintenance():
                raise ValueError('simulated maintenance failure')
        with self.store.maintenance():
            pass
        private = self.store.admin_path.parent
        with exclusive_lock(private / 'backup.lock', create=True):
            with self.assertRaises(BlockingIOError):
                backup(self.store, self.root / 'blocked.enc', version='blocked')
        with exclusive_lock(private / 'monitor.lock', create=True):
            with self.assertRaises(BlockingIOError):
                monitor(self.store, lambda *_: self.fail('locked monitor must not probe'))
        (private / 'monitor.lock').unlink()
        target = self.root / 'keep'; target.write_text('unchanged')
        (private / 'monitor.lock').symlink_to(target)
        with self.assertRaises(OSError): monitor(self.store, lambda *_: 200)
        self.assertEqual(target.read_text(), 'unchanged')

    def test_static_limits_and_replaced_archive_do_not_leave_partial_restore(self):
        """串流超限或預覽後檔案變動，不能留下看似成功的恢復目錄。"""
        db, archive, manifest = self.paired_backup()
        with patch('scripts.maintenance.MAX_STATIC_TOTAL', 5):
            with self.assertRaises(ValueError): verify_static(archive, db)
        # 先核對原檔，套用開始前換成同大小但指紋不同的內容。
        def changed(*_):
            with zipfile.ZipFile(archive, 'w') as handle:
                handle.writestr('assets/logo.svg', '<bad/>')
                handle.writestr('manifest.json', json.dumps(manifest))
            return manifest
        target = self.root / 'incomplete-restore'
        with patch('scripts.maintenance.verify_static', side_effect=changed):
            with self.assertRaises(ValueError): restore_static(archive, db, target, apply=True)
        self.assertFalse(target.exists())
