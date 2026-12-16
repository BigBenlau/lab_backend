"""用暫存憑證及命令替身執行續期腳本。Docker、Nginx 和握手均不連網。"""
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.serialization import Encoding, load_pem_private_key


class CertificateTests(unittest.TestCase):
    ip = '203.0.113.10'
    domains = ('casino.ye.wang', 'crab.ye.wang', 'ye.wang')

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bin = self.root / 'bin'
        self.state = self.root / 'state'
        self.cache = self.state / 'lego/certificates'
        self.mounts = [self.root / 'secrets' / name for name in ('public-tls', 'tls')]
        for path in [self.bin, self.cache, self.root / 'deploy', *self.mounts]:
            path.mkdir(parents=True)
        for name, value in {'ip': self.ip, 'email': 'ops@example.org', 'project': str(self.root)}.items():
            (self.state / name).write_text(value + '\n')
        self.trace = self.root / 'trace'
        self.journal = self.root / 'journal'
        self.env = {**os.environ, 'TEST_ROOT': str(self.root), 'PATH': str(self.bin) + ':' + os.environ['PATH']}
        self.openssl = shutil.which('openssl')
        if not self.openssl or 'OpenSSL 3.' not in subprocess.check_output([self.openssl, 'version'], text=True):
            self.skipTest('測試需要 OpenSSL 3，請將該版本加入 PATH')

        # 只改測試副本中的主機路徑、root 身份及 GNU 專用檔案選項。
        source = (Path(__file__).resolve().parents[1] / 'deploy/tls.sh').read_text()
        self.script = self.root / 'tls.sh'
        self.script.write_text(source.replace('state=/var/lib/lab-tls', 'state="$TEST_ROOT/state"')
                               .replace('trust=/etc/ssl/certs/ca-certificates.crt', 'trust="$TEST_ROOT/trust.pem"')
                               .replace('[[ $EUID == 0 ]]', 'true').replace(' -o 10001 -g 10001', '')
                               .replace('-m 0600 --', '-m 0600').replace('mv -fT --', 'mv -f'))
        (self.root / 'deploy/compose.yml').touch()
        (self.root / 'deploy/lab.sh').write_text('''
echo "lab $*" >> "$TEST_ROOT/trace"
case "$1" in
  ps) [ "${OFFLINE:-0}" = 1 ] || echo gateway ;;
  exec)
    case "$*" in *"server_name www.ye.wang;"*) [ "${OLD_GATEWAY:-0}" = 0 ] || exit 1 ;; esac
    exit 0 ;;
  *) exit 90 ;;
esac
''')
        self.command('flock', 'exit 0')
        self.command('sleep', 'exit 0')
        # 拦截所有日志参数，既不写主机日志，也能发现泄漏在消息以外的参数。
        self.command('logger', '''
echo "$*" >> "$TEST_ROOT/journal"
[ "${FAIL_LOGGER:-0}" = 0 ]
''')
        self.command('timeout', 'if [ "$1" = -k ]; then shift 3; else shift; fi\nexec "$@"')
        self.command('docker', '''
echo "docker $*" >> "$TEST_ROOT/trace"
case "$1" in
  image) exit 0 ;;
  inspect) exit 1 ;;
  run)
    echo 'ops@example.org /state/accounts/fixture.key'
    echo 'sensitive-output-from-lego' >&2
    [ "${FAIL_ISSUE:-0}" = 0 ] || exit 91
    while [ "$1" != --cert.name ]; do shift; done
    for ext in key crt; do cp "$TEST_ROOT/candidate.$ext" "$TEST_ROOT/state/lego/certificates/$2.$ext"; done ;;
  *) exit 91 ;;
esac
''')
        self.command('openssl', '''
if [ "${BAD_DATE:-0}" = 1 ] && [ "$1" = x509 ]; then
  case "$*" in
    *-enddate*) echo 'notAfter=2026-01-01 00:00:00Z ops@example.org'; exit 0 ;;
  esac
fi
if [ "$1" = s_client ]; then
  echo "$*" >> "$TEST_ROOT/trace"
  case "$*" in
    *127.0.0.1:27182*) [ "${FAIL_ADMIN:-0}" = 0 ] || exit 1; mount=tls ;;
    *) mount=public-tls ;;
  esac
  cat "$TEST_ROOT/secrets/$mount/cert.pem"
  exit
fi
exec ''' + shlex.quote(self.openssl) + ' "$@"')
        self.sans = [f'DNS:{name}' for name in self.domains] + [f'IP:{self.ip}']

    def command(self, name, body):
        path = self.bin / name
        path.write_text('#!/bin/sh\nset -eu\n' + body + '\n')
        path.chmod(0o700)

    def candidate(self, sans, days=6):
        """本地信任每張合成憑證，以便單獨檢查身份、到期時間與指紋。"""
        subprocess.run([self.openssl, 'req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:P-256',
                        '-nodes', '-subj', '/CN=test', '-days', str(days), '-addext', 'subjectAltName=' + ','.join(sans),
                        '-out', 'candidate.crt', '-keyout', 'candidate.key'], cwd=self.root, check=True, capture_output=True)
        leaf = (self.root / 'candidate.crt').read_bytes()
        with (self.root / 'trust.pem').open('ab') as trust:
            trust.write(leaf)
        return leaf

    def invoke(self, *args, success=True, **env):
        self.trace.write_text('')
        self.journal.write_text('')
        result = subprocess.run(['bash', str(self.script), *args], cwd=self.root, env={**self.env, **env},
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode == 0, success, result.stderr)
        journal = self.journal.read_text()
        for secret in ('ops@example.org', '/state/accounts/', 'sensitive-output-from-lego', 'PRIVATE KEY'):
            self.assertNotIn(secret, journal + result.stdout + result.stderr)
        for secret in (str(self.root), self.ip, *self.domains, 'www.ye.wang', 'Fingerprint', '.key', '.pem'):
            self.assertNotIn(secret, journal)
        calls = self.trace.read_text()
        self.assertNotRegex(calls, r'lab (stop|restart|up|start) ')
        return calls

    def assert_events(self, *events):
        """只允许固定事件与证书的 UTC 到期时间。检查顺序、优先级及是否重记。"""
        expected = []
        for event in events:
            priority = 'daemon.info'
            if event.startswith(('FAILED ', 'CERT_EXPIRED ', 'CERT_UNREADABLE ')):
                priority = 'daemon.err'
            elif event.startswith('CERT_EXPIRING '):
                priority = 'daemon.warning'
            if event in ('CHECK_OK', 'INSTALL_SUCCESS', 'REPAIR_SUCCESS', 'RENEW_SUCCESS'):
                expiry = subprocess.check_output(
                    [self.openssl, 'x509', '-in', self.mounts[0] / 'cert.pem', '-noout',
                     '-enddate', '-dateopt', 'iso_8601'], text=True)
                event += ' expires=' + expiry.strip().removeprefix('notAfter=').replace(' ', 'T')
            expected.append(f'-t lab-tls -p {priority} -- {event}')
        self.assertEqual(self.journal.read_text().splitlines(), expected)

    def test_migration_renewal_and_rollback(self):
        # 遺留模式檔與有效的舊掛載不應讓新排程繼續只簽兩個名稱。
        (self.state / 'active').write_text('sites\n')
        self.candidate(self.sans[:2])
        for directory in self.mounts:
            for ext, name in [('crt', 'cert.pem'), ('key', 'key.pem')]:
                shutil.copyfile(self.root / f'candidate.{ext}', directory / name)
        leaf = self.candidate(self.sans[::-1])
        key = (self.root / 'candidate.key').read_bytes()
        calls = self.invoke('renew')
        self.assert_events('RENEW_STARTED', 'CERTIFICATE_ISSUED', 'NGINX_RELOADED', 'RENEW_SUCCESS')
        order = shlex.split(next(line for line in calls.splitlines() if line.startswith('docker run ')))
        self.assertEqual(order[order.index('--log-driver') + 1], 'none')
        self.assertEqual([order[i + 1] for i, flag in enumerate(order) if flag == '--domains'], [*self.domains, self.ip])
        self.assertEqual(order[order.index('--profile') + 1], 'shortlived')
        self.assertEqual(order[order.index('--network') + 1], 'lab-backend_edge')
        self.assertNotIn('-p', order)
        self.assertEqual(calls.count('s_client '), 8)
        for port in (443, 27182):
            for name in self.domains:
                self.assertIn(f'127.0.0.1:{port} -servername {name} -verify_hostname {name}', calls)
            self.assertIn(f'127.0.0.1:{port} -noservername -verify_ip {self.ip}', calls)
        fresh = self.invoke('renew')
        self.assert_events('CHECK_OK')
        self.assertNotIn('docker run', fresh)
        self.assertNotIn('nginx -s reload', fresh)

        # 同一組身份剩兩天就應續簽。若安裝後的後台握手失敗，兩端一起還原。
        self.candidate(self.sans, days=2)
        shutil.copyfile(self.root / 'candidate.crt', next(self.cache.glob('*.crt')))
        self.candidate(self.sans)
        calls = self.invoke('renew', success=False, FAIL_ADMIN='1')
        self.assert_events('RENEW_STARTED', 'CERTIFICATE_ISSUED', 'FAILED stage=handshake')
        self.assertIn('docker run', calls)
        self.assertEqual(calls.count('nginx -s reload'), 2)
        for directory in self.mounts:
            self.assertEqual((directory / 'cert.pem').read_bytes(), leaf)
            self.assertEqual((directory / 'key.pem').read_bytes(), key)

        # 从缓存重新部署已签发的证书，只在本次真正提交后计一次成功。
        self.assertNotIn('docker run', self.invoke('renew'))
        self.assert_events('NGINX_RELOADED', 'RENEW_SUCCESS')
        self.invoke('renew')
        self.assert_events('CHECK_OK')

    def test_personal_dns_cutover_and_automatic_renewal(self):
        """部署不改变续期目标。扩展失败不阻断旧站，成功后原来的 cron 续签全部名称。"""
        old = self.candidate(self.sans)
        self.invoke('issue', OFFLINE='1')
        self.assertNotIn('www.ye.wang', self.invoke('renew'))
        self.assertNotIn('docker run', self.invoke('renew', '--add-www', OLD_GATEWAY='1', success=False))
        self.assert_events('FAILED stage=gateway')
        self.invoke('renew', '--add-www', FAIL_ISSUE='1', success=False)
        self.assert_events('RENEW_STARTED', 'FAILED stage=issuance')
        # 缺少 www 的证书不能通过五项检查，也不能覆盖旧站缓存。
        self.invoke('renew', '--add-www', success=False)
        self.assertNotIn('docker run', self.invoke('renew'))
        expanded = self.sans + ['DNS:www.ye.wang']
        new = self.candidate(expanded)
        self.invoke('renew', '--add-www', FAIL_ADMIN='1', success=False)
        self.assert_events('RENEW_STARTED', 'CERTIFICATE_ISSUED', 'FAILED stage=handshake')
        self.assertTrue(all((mount / 'cert.pem').read_bytes() == old for mount in self.mounts))
        self.assertNotIn('www.ye.wang', self.invoke('renew'))
        calls = self.invoke('renew', '--add-www')
        self.assertNotIn('docker run', calls)
        self.assert_events('NGINX_RELOADED', 'RENEW_SUCCESS')
        self.assertTrue(all((mount / 'cert.pem').read_bytes() == new for mount in self.mounts))
        calls = self.invoke('renew')
        self.assert_events('CHECK_OK')
        self.assertEqual(calls.count('s_client '), 10)
        self.assertEqual(calls.count('-servername www.ye.wang -verify_hostname www.ye.wang'), 2)
        (self.mounts[0] / 'cert.pem').write_text('synthetic damage')
        calls = self.invoke('renew')
        self.assertNotIn('docker run', calls)
        self.assertEqual(calls.count('s_client '), 10)
        self.assert_events('NGINX_RELOADED', 'REPAIR_SUCCESS')
        self.assertEqual((self.mounts[0] / 'cert.pem').read_bytes(), new)
        self.candidate(expanded, days=2)
        shutil.copyfile(self.root / 'candidate.crt', self.cache / f'lab-web-www-{self.ip}.crt')
        self.candidate(expanded)
        calls = self.invoke('renew')
        self.assertIn('--domains www.ye.wang', calls)
        self.assertEqual(calls.count('s_client '), 10)
        self.assert_events('RENEW_STARTED', 'CERTIFICATE_ISSUED', 'NGINX_RELOADED', 'RENEW_SUCCESS')

    def test_fresh_install_with_personal_dns_already_configured(self):
        self.candidate(self.sans + ['DNS:www.ye.wang'])
        self.assertIn('--domains www.ye.wang', self.invoke('issue', '--add-www', OFFLINE='1'))
        self.assert_events('ISSUE_STARTED', 'CERTIFICATE_ISSUED', 'INSTALL_SUCCESS')
        self.assertEqual(self.invoke('renew').count('s_client '), 10)
        self.assert_events('CHECK_OK')
        self.assertEqual(self.invoke('renew', '--other', success=False), '')
        self.assert_events('FAILED stage=configuration')

    def test_repair_and_logging_failures_do_not_count_as_renewals(self):
        self.candidate(self.sans)
        self.invoke('issue', OFFLINE='1')
        self.assert_events('ISSUE_STARTED', 'CERTIFICATE_ISSUED', 'INSTALL_SUCCESS')
        # 只改 PEM 的空白，重载的叶证书指纹仍与原来相同。
        for directory in self.mounts:
            with (directory / 'cert.pem').open('ab') as cert:
                cert.write(b'\\n')
        self.assertIn('nginx -s reload', self.invoke('renew', FAIL_LOGGER='1'))
        self.assert_events('NGINX_RELOADED', 'REPAIR_SUCCESS')
        self.invoke('renew', BAD_DATE='1')
        self.assertEqual(self.journal.read_text().splitlines(), ['-t lab-tls -p daemon.info -- CHECK_OK'])

    def test_success_requires_commit_even_after_all_handshakes(self):
        old = self.candidate(self.sans, days=2)
        for ext, name in [('crt', 'cert.pem'), ('key', 'key.pem')]:
            source = self.root / f'candidate.{ext}'
            shutil.copyfile(source, self.cache / f'lab-web-{self.ip}.{ext}')
            for directory in self.mounts:
                shutil.copyfile(source, directory / name)
        self.candidate(self.sans)
        # 只让最后一步 pending -> previous 失败，保留实际的恢复流程。
        self.command('mv', '''
if [ "$1" = "$TEST_ROOT/state/pending" ] && [ "$2" = "$TEST_ROOT/state/previous" ]; then exit 1; fi
exec ''' + shlex.quote(shutil.which('mv')) + ' "$@"')
        calls = self.invoke('renew', success=False)
        self.assertEqual(calls.count('s_client '), 8)
        self.assert_events('RENEW_STARTED', 'CERTIFICATE_ISSUED', 'NGINX_RELOADED', 'FAILED stage=commit')
        for directory in self.mounts:
            self.assertEqual((directory / 'cert.pem').read_bytes(), old)

    def test_issuance_and_early_errors_are_sanitized(self):
        # 保留一个可识别域名的挂载，模拟需要签发、另一份挂载缺失的主机。
        (self.mounts[0] / 'cert.pem').write_bytes(self.candidate(self.sans, days=2))
        self.invoke('renew', success=False, FAIL_ISSUE='1')
        self.assert_events('RENEW_STARTED', 'FAILED stage=issuance', 'CERT_UNREADABLE endpoint=admin')
        self.assertFalse((self.state / 'pending').exists())
        self.invoke('renew', success=False, OFFLINE='1', FAIL_LOGGER='1')
        self.assert_events('FAILED stage=gateway', 'CERT_UNREADABLE endpoint=admin')
        self.invoke('ops@example.org', success=False)
        self.assert_events('FAILED stage=configuration')

    def test_renewal_never_infers_sites_from_cache_when_mounts_are_missing(self):
        """旧缓存仍有效也不能据此移除已经启用的个人站。配置不明时保留运行中的网关。"""
        self.candidate(self.sans)
        self.invoke('issue', OFFLINE='1')
        self.candidate(self.sans + ['DNS:www.ye.wang'])
        self.invoke('renew', '--add-www')
        for mount in self.mounts:
            (mount / 'cert.pem').unlink()
        self.assertEqual(self.invoke('renew', success=False), '')
        self.assert_events('FAILED stage=configuration', 'CERT_UNREADABLE endpoint=public',
                           'CERT_UNREADABLE endpoint=admin')
        self.assertFalse(any((mount / 'cert.pem').exists() for mount in self.mounts))
        (self.mounts[0] / 'cert.pem').write_bytes(self.candidate(['DNS:unrelated.example.org']))
        self.assertEqual(self.invoke('renew', success=False), '')
        self.assert_events('FAILED stage=configuration', 'CERT_UNREADABLE endpoint=admin')

    def test_expiry_checks_mounted_files_independently_of_fresh_cache(self):
        """真实 OpenSSL 检查临期与过期叶证书。即使网关或续期失败，也须产生独立告警。"""
        current = self.candidate(self.sans)
        self.invoke('issue', OFFLINE='1')
        self.assertEqual(self.invoke('check-expiry'), '')
        self.assert_events()
        key = load_pem_private_key((self.root / 'candidate.key').read_bytes(), password=None)
        name = x509.load_pem_x509_certificate(current).subject
        now = datetime.now(timezone.utc)
        for mount, hours in zip(self.mounts, (12, -1)):
            cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                    .public_key(key.public_key()).serial_number(x509.random_serial_number())
                    .add_extension(x509.SubjectAlternativeName([x509.DNSName(self.domains[0])]), critical=False)
                    .not_valid_before(now - timedelta(days=2)).not_valid_after(now + timedelta(hours=hours))
                    .sign(key, hashes.SHA256()))
            (mount / 'cert.pem').write_bytes(cert.public_bytes(Encoding.PEM))
        events = ['CERT_EXPIRING endpoint=public', 'CERT_EXPIRED endpoint=admin']
        self.assertEqual(self.invoke('check-expiry', success=False), '')
        self.assert_events(*events)
        self.invoke('renew', success=False, OFFLINE='1')
        self.assert_events('FAILED stage=gateway', *events)
        # 缓存修复并重载后不应继续对已被替换的旧证书告警。
        self.invoke('renew')
        self.assert_events('NGINX_RELOADED', 'RENEW_SUCCESS')
        self.assertTrue(all((mount / 'cert.pem').read_bytes() == current for mount in self.mounts))

    def test_fresh_certificate_recovers_missing_key_from_live_mount(self):
        self.candidate(self.sans)
        self.invoke('issue', OFFLINE='1')
        cached = next(self.cache.glob('*.key'))
        cached.unlink()
        calls = self.invoke('renew')
        self.assertEqual(cached.read_bytes(), (self.mounts[0] / 'key.pem').read_bytes())
        self.assertNotIn('docker run', calls)
        self.assertNotIn('nginx -s reload', calls)

    def test_incomplete_certificate_and_offline_bootstrap(self):
        for sans in [self.sans[:3], self.sans[:2] + self.sans[3:], self.sans[:3] + [f'DNS:{self.ip}'],
                     self.sans[:3] + ['IP:203.0.113.11'], self.sans + ['DNS:extra.example.org']]:
            with self.subTest(sans=sans):
                self.candidate(sans)
                self.invoke('issue', success=False, OFFLINE='1')
                self.assertFalse(any((path / 'cert.pem').exists() for path in self.mounts))
        self.candidate(self.sans)
        self.assertIn('-p 0.0.0.0:443:8443', self.invoke('issue', OFFLINE='1'))
        self.assertNotIn('docker run', self.invoke('renew', success=False, OFFLINE='1'))
        for old in ('sites', 'dual', 'ip', 'domain'):
            self.assertEqual(self.invoke(old, success=False), '')
