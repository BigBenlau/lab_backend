"""主機搬移只使用合成目錄及命令替身，不接觸真正的 cron、Docker 或系統設定。"""
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest


class HostFilesTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='lab-host-')
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.project = self.base / 'lab_backend'
        self.old = self.base / 'old'
        self.home = self.base / 'root'
        self.sbin = self.base / 'sbin'
        self.cron = self.base / 'crontab.fixture'
        self.bin = self.project / 'secrets/bin'
        self.state = self.project / 'secrets/host'
        self.backups = self.project / 'maintenance'
        fake = self.base / 'bin'
        for directory in (fake, self.home, self.sbin, self.project / 'deploy'):
            directory.mkdir(parents=True)
        self.env = dict(os.environ, PATH=f'{fake}:{os.environ["PATH"]}', CRON_TABLE=str(self.cron))
        repo = Path(__file__).resolve().parents[1] / 'deploy'
        for name in ('backup.sh', 'tls.sh', 'lab.sh'):
            shutil.copyfile(repo / name, self.project / 'deploy' / name)
        self.script = self.project / 'deploy/host.sh'
        source = (repo / 'host.sh').read_text().replace('[[ $EUID == 0 ]]', 'true')
        for key, path in [('old_state=/var/lib/lab-tls', self.old), ('old_bin=/usr/local/sbin', self.sbin),
                          ('old_home=/root', self.home)]:
            self.assertIn(key, source)
            source = source.replace(key, key.split('=')[0] + '=' + shlex.quote(str(path)))

        def command(name, body):
            tool = fake / name
            tool.write_text('#!/bin/sh\nset -eu\n' + body + '\n')
            tool.chmod(0o700)

        # 只使用測試檔模擬 Ubuntu 的系統命令。阻止任何實際的主機或網路操作。
        command('flock', '[ "$2" != "${BUSY:-none}" ]')
        command('crontab', '''
if [ "$1" = -l ]; then cat "$CRON_TABLE"; exit; fi
if [ "${FAIL_CRON:-0}" = 1 ]; then exit 2; fi
if [ "${FAIL_CRON:-0}" = 2 ]; then exit 0; fi
cp "$1" "$CRON_TABLE"
''')
        command('docker', 'echo unexpected >> "$CRON_TABLE.docker"; exit 90')
        if sys.platform == 'darwin':
            # macOS 的 stat 與 mv 選項不同，搬移仍用真實的同卷 rename。
            command('stat', '''
case "$2" in %a) fmt=%Lp ;; %d) fmt=%d ;; *) exit 91 ;; esac
shift 2
if [ "$1" = -- ]; then shift; fi
exec /usr/bin/stat -f "$fmt" "$@"
''')
            source = source.replace('mv -nT', 'mv -n').replace('mv -fT', 'mv -f')
        self.script.write_text(source)

    def invoke(self, *args, ok=True, **env):
        # 模擬由專案外執行，避免誤用呼叫端的 cwd。
        result = subprocess.run(['bash', str(self.script), *args], cwd=self.home, env={**self.env, **env},
                                text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode == 0, ok, result.stderr + result.stdout)
        self.assertNotIn('not-a-real-password', result.stderr + result.stdout)
        self.assertFalse(self.cron.with_suffix('.fixture.docker').exists())
        return result.stdout.strip()

    def legacy(self):
        self.old.mkdir(mode=0o700)
        for name, value in {'ip': '203.0.113.11', 'email': 'ops@example.invalid', 'project': str(self.project),
                            'lock': '', 'backup.lock': '', 'backup-password': 'not-a-real-password'}.items():
            (self.old / name).write_text(value + '\n')
        (self.old / 'lego/accounts').mkdir(parents=True)
        (self.old / 'lego/accounts/key').write_bytes(b'synthetic')
        for name in ('lab-tls', 'lab-backup'):
            (self.sbin / name).write_text('old ' + name)
        self.cron.write_text(f'# tasks\n0 */6 * * * {self.sbin}/lab-tls renew >/dev/null 2>&1\n'
                             f'30 2 1,11,21 * * {self.sbin}/lab-backup scheduled >/dev/null\n'
                             '0 1 * * * /unrelated\n')

    def test_install_keeps_private_copies_and_saves_only_changed_files(self):
        self.invoke('install')
        self.assertFalse(self.old.exists())
        self.assertFalse(self.backups.exists())
        for item in (self.bin, self.state, self.bin / 'lab-backup', self.bin / 'lab-tls'):
            self.assertEqual(item.stat().st_mode & 0o777, 0o700)
        self.invoke('install')
        self.assertFalse(self.backups.exists())
        script = self.project / 'deploy/backup.sh'
        original = script.read_text()
        script.write_text(original + '\n# update\n')
        self.invoke('install')
        saved, = (self.backups / 'scripts').iterdir()
        self.assertEqual([p.name for p in saved.iterdir()], ['lab-backup'])
        self.assertEqual((saved / 'lab-backup').read_text(), original)
        self.assertEqual((self.bin / 'lab-backup').read_text(), script.read_text())
        self.cron.write_text('# local\n')
        cron = Path(self.invoke('save-cron'))
        self.assertEqual(cron.parent, self.backups / 'cron')
        self.assertEqual((cron / 'before').read_text(), '# local\n')
        self.assertEqual((cron / 'before').stat().st_mode & 0o777, 0o600)
        self.assertEqual(Path(self.invoke('upgrade-dir')).parent, self.backups / 'upgrades')
        self.assertEqual(list(self.home.iterdir()), [])

    def test_migrate_preserves_state_locks_schedule_and_old_tools(self):
        self.legacy()
        before = self.cron.read_bytes()
        inodes = {p.relative_to(self.old): p.stat().st_ino for p in self.old.rglob('*')}
        self.invoke('install', ok=False)
        self.invoke('migrate')
        self.assertFalse(self.bin.parent.exists())
        self.assertFalse(self.backups.exists())
        self.assertEqual(before, self.cron.read_bytes())
        self.invoke('migrate', '--apply')
        self.assertFalse(self.old.exists())
        self.assertEqual(list(self.sbin.iterdir()), [])
        self.assertEqual(self.cron.read_bytes(), before.replace(bytes(self.sbin), bytes(self.bin)))
        self.assertEqual(inodes, {p.relative_to(self.state): p.stat().st_ino for p in self.state.rglob('*')})
        scripts, = (self.backups / 'scripts').iterdir()
        cron, = (self.backups / 'cron').iterdir()
        self.assertEqual((scripts / 'lab-tls').read_text(), 'old lab-tls')
        self.assertEqual((scripts / 'lab-backup').read_text(), 'old lab-backup')
        self.assertEqual((cron / 'before').read_bytes(), before)
        self.assertEqual((cron / 'after').read_bytes(), self.cron.read_bytes())
        self.invoke('migrate', '--apply', ok=False)
        self.invoke('install')
        self.assertEqual(len(list((self.backups / 'scripts').iterdir())), 1)

    def test_refuse_wrong_project_busy_tasks_pending_and_ambiguous_cron(self):
        self.legacy()
        before = self.cron.read_text()
        for value in (before * 2, before.splitlines()[1], before.replace(' renew', ' other'),
                      before + f'0 1 * * * {self.bin}/lab-tls renew\n'):
            self.cron.write_text(value)
            self.invoke('migrate', '--apply', ok=False)
            self.assertEqual(self.cron.read_text(), value)
        self.cron.write_text(before)
        for descriptor in ('7', '8', '9'):
            self.invoke('migrate', '--apply', BUSY=descriptor, ok=False)
        (self.old / 'pending').mkdir()
        self.invoke('migrate', '--apply', ok=False)
        (self.old / 'pending').rmdir()
        (self.old / 'project').write_text('/other')
        self.invoke('migrate', '--apply', ok=False)
        self.assertFalse(self.state.exists())
        self.assertTrue((self.old / 'backup-password').exists())
        self.assertEqual(before, self.cron.read_text())

    def test_cron_write_failure_restores_old_paths_and_allows_retry(self):
        self.legacy()
        before = self.cron.read_text()
        # 同時模擬明確寫入失敗及命令回報成功、讀回仍是舊版。
        for failure in ('1', '2'):
            self.invoke('migrate', '--apply', FAIL_CRON=failure, ok=False)
            self.assertEqual(self.cron.read_text(), before)
            self.assertFalse(self.state.exists())
            self.assertTrue((self.old / 'lego/accounts/key').exists())
            self.assertTrue((self.sbin / 'lab-backup').exists())
        self.invoke('migrate', '--apply')
        self.assertTrue((self.state / 'lego/accounts/key').exists())

    def test_collect_moves_only_known_project_files(self):
        self.legacy()
        upgrade = self.home / 'lab-upgrade11.1234ABCD'
        upgrade.mkdir()
        (upgrade / 'old-volume').write_text('synthetic')
        (upgrade / 'images-sqlite10.tar').write_bytes(b'fixture')
        scripts = self.home / 'lab-backup.1234ABCD'
        scripts.mkdir()
        (scripts / 'lab-backup').touch()
        for name in ('lab-cron.1234ABCD', 'lab-cron.1234ABCD.new'):
            (self.home / name).write_bytes(self.cron.read_bytes())
        unrelated = ['unrelated', 'lab-cron.1234ABCE', 'lab-backup.1234ABCE']
        for name in unrelated:
            (self.home / name).touch()
        self.assertEqual(len(self.invoke('collect').splitlines()), 4)
        self.assertFalse(self.backups.exists())
        self.invoke('collect', '--apply')
        self.assertEqual(sorted(p.name for p in self.home.iterdir()), sorted(unrelated))
        self.assertEqual((self.backups / 'upgrades' / upgrade.name / 'images-sqlite10.tar').read_bytes(), b'fixture')
        self.assertTrue((self.backups / 'scripts' / scripts.name / 'lab-backup').exists())
        self.assertEqual(len(list((self.backups / 'cron').iterdir())), 2)
        self.assertEqual(self.invoke('collect', '--apply'), '')
        (self.home / 'lab-cron.1234ABCD').write_bytes(self.cron.read_bytes())
        self.invoke('collect', '--apply', ok=False)
        self.assertTrue((self.home / 'lab-cron.1234ABCD').exists())

    def test_symlinks_and_public_directories_block_writes(self):
        self.legacy()
        (self.old / 'lego/escape').symlink_to(self.home)
        self.invoke('migrate', '--apply', ok=False)
        self.backups.symlink_to(self.home)
        self.invoke('upgrade-dir', ok=False)
        self.invoke('save-cron', ok=False)
        self.invoke('collect', '--apply', ok=False)
        self.backups.unlink()
        self.backups.mkdir()
        self.backups.chmod(0o755)
        self.invoke('save-cron', ok=False)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_existing_private_state_cannot_redirect_install_or_locks(self):
        self.state.parent.mkdir()
        self.state.symlink_to(self.home)
        self.invoke('install', ok=False)
        self.assertFalse(self.bin.exists())
        self.state.unlink()
        self.invoke('install')
        self.state.rmdir()
        self.state.symlink_to(self.home)
        for shell, name, action in [('bash', 'lab-tls', 'check-expiry'), ('sh', 'lab-backup', 'preview-prune')]:
            # 僅在副本略過 root 檢查，logger 也由替身接手。
            script = self.bin / name
            script.write_text(script.read_text().replace('[[ $EUID == 0 ]]', 'true')
                              .replace('[ "$(id -u)" = 0 ]', 'true'))
            logger = self.base / 'bin/logger'
            logger.write_text('#!/bin/sh\nexit 0\n')
            logger.chmod(0o700)
            result = subprocess.run([shell, str(script), action], cwd=self.home, env=self.env,
                                    text=True, capture_output=True, timeout=10)
            self.assertNotEqual(result.returncode, 0)
        self.assertEqual(list(self.home.iterdir()), [])
