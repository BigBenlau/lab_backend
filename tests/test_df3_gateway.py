"""用命令替身和临时目录验证切换。没有 Docker、网络、正式证书或业务数据。"""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
IMAGE = "sha256:" + "a" * 64
FAKE = r'''#!/bin/bash
set -eu
echo "$(basename "$0") $*" >> trace
case "$(basename "$0")" in
  flock) exit 0 ;;
  openssl) [[ $FAIL != cert ]] ;;
  ss) if [[ $FAIL == busy ]]; then echo used; fi ;;
  curl)
    [[ $* == *--connect-to* && $* != *--insecure* ]]
    case "${!#}" in
      http://*:80/) echo 301 ;;
      *:21425/*)
        if [[ $FAIL == post && -f reloads && $(wc -l <reloads) -eq 1 ]]; then exit 7; fi
        [[ $(cat mode) == shared && $FAIL != health ]] || exit 7
        case "${!#}" in */health) echo 404;; */api/session) echo 401;;
          */ws) [[ $* == *'Upgrade: websocket'* && $* == *'Origin: https://192.0.2.10:21425'* ]]; echo 403;;
          *) echo 200;; esac ;;
      */auth/session) echo 401 ;;
      *) echo 200 ;;
    esac ;;
  docker)
    case "$1" in
      image) [[ $2 == inspect ]]; echo "$IMAGE" ;;
      inspect) echo "$IMAGE $VOLUME" ;;
      network) if [[ $FAIL == collision ]]; then echo other; fi ;;
      compose)
        [[ $* == *'--project-name lab-backend --env-file /dev/null'* ]]
        variant=base
        if [[ $* == *deploy/df3/compose.yml* || $* == *standalone/compose.yml* ]]; then variant=shared; fi
        shift
        while [[ $1 == -* ]]; do shift 2; done
        case "$1" in
          config) if [[ $* == *--images* ]]; then echo lab-gateway:sqlite11; else echo settings; fi ;;
          ps) echo abcdef ;;
          exec)
            if [[ $4 == cat && $5 == /etc/nginx/df3.conf ]]; then
              if [[ $FAIL == stale ]]; then echo stale; else cat maintenance/df3/df3.conf; fi
            elif [[ $4 == sh && $6 == *'cat > "$d/site"'* ]]; then
              sh -n -c "$6"
              cat > candidate
              [[ -s candidate && $FAIL != invalid ]]
            elif [[ $4 == sh && $6 == *'nginx -s reload'* ]]; then
              sh -n -c "$6"
              echo reload >> reloads
              if [[ $FAIL == reload && $(wc -l <reloads) -eq 1 ]]; then exit 1; fi
            elif [[ $4 == cat ]]; then
              if [[ $FAIL == mismatch ]]; then echo invalid; else cat deploy/https-redirect.conf; fi
            fi ;;
          run)
            [[ $* == *'--no-deps --pull never -T gateway check-config' ]]
            [[ $FAIL != config || $variant != shared ]] ;;
          up)
            [[ $* == *'--no-deps --no-build --pull never'* && $* == *'--force-recreate gateway' ]]
            echo "$variant" > mode
            if [[ $variant == shared ]]; then
              if [[ $FAIL == interrupt ]]; then kill -KILL "$PUBLISHER"; fi
              if [[ $FAIL == switch ]]; then exit 8; fi
            fi ;;
          *) exit 77 ;;
        esac ;;
      *) exit 78 ;;
    esac ;;
  *) exit 79 ;;
esac
'''


class GatewayTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for folder in ("deploy/df3", "secrets/host", "maintenance/releases", "bin"):
            (self.root / folder).mkdir(parents=True)
        for name in ("lab.sh", "https-redirect.conf", "df3/compose.yml", "df3/nginx.conf"):
            shutil.copyfile(ROOT / "deploy" / name, self.root / "deploy" / name)
        script = (ROOT / "deploy/df3/gateway.sh").read_text()
        (self.root / "deploy/df3/gateway.sh").write_text(
            "export PUBLISHER=$$\n" + script.replace("[[ $EUID == 0 ]]", "true"))
        for name in ("docker", "openssl", "flock", "ss", "curl"):
            tool = self.root / "bin" / name
            tool.write_text(FAKE)
            tool.chmod(0o700)
        (self.root / "secrets/host/ip").write_text("192.0.2.10\n")
        (self.root / "secrets/active-volume").write_text("lab-restore-test@sqlite11")
        (self.root / "mode").write_text("base")
        self.active = self.root / "maintenance/df3/active"
        self.release = self.root / "maintenance/releases/state"
        digest = hashlib.sha256(b"settings\n").hexdigest()
        self.record = f"revision api {IMAGE} tools off lab-restore-test@sqlite11 {digest}\n"
        self.release.write_text(self.record)

    def invoke(self, command, *, ok=True, fail="", standalone=False):
        env = dict(os.environ, PATH=f"{self.root}/bin:" + os.environ["PATH"],
                   IMAGE=IMAGE, FAIL=fail, VOLUME="lab-restore-test")
        args = ["standalone/gateway.sh", command, str(self.root)] if standalone else ["deploy/df3/gateway.sh", command]
        result = subprocess.run(["bash", *args], cwd=self.root,
                                text=True, capture_output=True, env=env, timeout=25)
        self.assertEqual(result.returncode == 0, ok, result.stdout + result.stderr)

    def assert_mode(self, expected):
        self.assertEqual((self.root / "mode").read_text().strip(), expected)
        self.assertEqual(self.active.exists(), expected == "shared")
        self.assertEqual((self.active.parent / "df3.conf").exists(), expected == "shared")
        self.assertFalse((self.active.parent / "https-redirect.conf").exists())
        self.assertEqual((self.root / "deploy/https-redirect.conf").read_bytes(),
                         (ROOT / "deploy/https-redirect.conf").read_bytes())
        self.assertEqual(self.release.read_text(), self.record)

    def test_check_enable_status_duplicate_and_restore(self):
        self.invoke("check")
        self.assertFalse(self.active.parent.exists())
        self.invoke("enable")
        self.assert_mode("shared")
        assembled = (self.active.parent / "df3.conf").read_text()
        self.assertNotIn("listen 8080", assembled)
        self.assertEqual(assembled, (ROOT / "deploy/df3/nginx.conf").read_text().replace("__DF3_IP__", "192.0.2.10"))
        self.assertIn("wss://192.0.2.10:21425", assembled)
        self.assertNotIn("__DF3_IP__", assembled)
        self.invoke("status")
        self.invoke("enable", ok=False)
        self.invoke("disable")
        self.assert_mode("base")
        self.assertEqual((self.root / "trace").read_text().count("--force-recreate gateway"), 2)

    def test_standalone_directory_does_not_require_installation_in_deploy(self):
        (self.root / "deploy/df3").rename(self.root / "standalone")
        for command in ("check", "enable", "status", "disable"):
            self.invoke(command, standalone=True)
        self.assertFalse((self.root / "deploy/df3").exists())
        self.assert_mode("base")

    def test_event_entrypoint_adds_one_include_to_runtime_config_only(self):
        # 执行真实的容器入口逻辑。临时 shell 替身只记录命令，不启动 Nginx。
        spec = yaml.safe_load((ROOT / "deploy/df3/compose.yml").read_text())["services"]["gateway"]
        launch = spec["entrypoint"]
        launch[3] = (launch[3].replace("$$", "$").replace("/tmp/", "./")
                     .replace("/etc/lab/entrypoint.sh", "./generate.sh"))
        (self.root / "generate.sh").write_text('test "$1" = check-config && cp original nginx.conf\n')
        nginx = self.root / "bin/nginx"
        nginx.write_text('#!/bin/sh\necho "$*" >> calls\n')
        nginx.chmod(0o700)
        base = "http {\n    include /etc/lab/https-redirect.conf;\n}\n"
        calls = self.root / "calls"
        for n, arg in [(1, "check-config"), (1, "serve"), (0, "serve"), (2, "serve")]:
            (self.root / "original").write_text(base * n)
            calls.write_text("")
            result = subprocess.run([*launch, arg], cwd=self.root,
                                    env={**os.environ, "PATH": str(nginx.parent) + ":" + os.environ["PATH"]})
            self.assertEqual(result.returncode == 0, n == 1)
            self.assertEqual((self.root / "original").read_text(), base * n)
            if n != 1:
                self.assertEqual(calls.read_text(), "")
                continue
            updated = (self.root / "nginx.conf").read_text()
            self.assertEqual(updated, base.replace("}\n", "    include /etc/nginx/df3.conf;\n}\n"))
            self.assertEqual(calls.read_text().count("-t -c"), 1)
            self.assertEqual("daemon off;" in calls.read_text(), arg == "serve")

    def test_failures_before_switch_leave_gateway_alone(self):
        for error in ("cert", "busy", "collision", "mismatch", "config"):
            self.invoke("enable", ok=False, fail=error)
            self.assert_mode("base")
        self.release.write_text(self.record.replace("sha256:", "changed:"))
        self.invoke("enable", ok=False)
        self.assertNotIn("--force-recreate", (self.root / "trace").read_text())

    def test_failed_switch_or_probe_restores_base(self):
        for error in ("switch", "health"):
            self.invoke("enable", ok=False, fail=error)
            self.assert_mode("base")

    def test_interrupt_requires_explicit_restore(self):
        self.invoke("enable", ok=False, fail="interrupt")
        self.assert_mode("shared")
        self.invoke("enable", ok=False)
        self.invoke("disable")
        self.assert_mode("base")

    def test_existing_installation_without_release_file(self):
        self.release.unlink()
        self.invoke("enable")
        self.invoke("disable")
        self.assertFalse(self.release.exists())

    def original_site(self):
        # 用原版的会话过滤规则重建已启用的活动配置，保留同一个挂载文件。
        self.invoke("enable")
        site = self.active.parent / "df3.conf"
        first, _, rest = site.read_text().partition("# 同一 IP")
        original = first + """# 同一 IP 的 Cookie 可能跨端口发送。仅向计分服务传递本站会话。
map $cookie_df3_session $df3_cookie {
    default "";
    "~^[a-f0-9]{64}$" "df3_session=$cookie_df3_session";
}
""" + rest[rest.index('map "$uri:'):]
        site.write_text(original)
        (self.root / "trace").write_text("")
        return site

    def test_reload_only_updates_mounted_file_and_can_revert(self):
        self.invoke("check-reload", ok=False)
        site = self.original_site()
        old, inode = site.read_text(), site.stat().st_ino
        (self.root / "deploy/df3").rename(self.root / "standalone")
        self.invoke("check-reload", standalone=True)
        self.assertEqual(site.read_text(), old)
        self.assertFalse((self.root / "reloads").exists())
        self.invoke("reload", standalone=True)
        self.invoke("reload", standalone=True)
        self.assertEqual((self.root / "reloads").read_text().splitlines(), ["reload"])
        self.assertEqual(site.stat().st_ino, inode)
        self.assertEqual(site.read_bytes(), (self.root / "candidate").read_bytes())
        self.assertIn("df3_device=$cookie_df3_device", site.read_text())
        self.assertIn("proxy_set_header Cookie $df3_cookie;", site.read_text())
        self.assertNotIn("proxy_set_header Cookie $http_cookie", site.read_text())
        (self.root / "standalone/nginx.conf").write_text(old.replace("192.0.2.10", "__DF3_IP__"))
        self.invoke("reload", standalone=True)
        self.assertEqual(site.read_text(), old)
        self.assert_mode("shared")
        trace = (self.root / "trace").read_text()
        self.assertNotIn("--force-recreate", trace)
        for port in ("80", "443", "27182", "21425"):
            self.assertIn(f":{port}:127.0.0.1:{port}", trace)

    def test_failed_preflight_keeps_original_site(self):
        site = self.original_site()
        old = site.read_bytes()
        for error in ("invalid", "stale"):
            self.invoke("reload", ok=False, fail=error)
        with (self.root / "deploy/df3/nginx.conf").open("a") as f:
            f.write("# unexpected change\n")
        self.invoke("reload", ok=False)
        self.assertFalse((self.root / "reloads").exists())
        self.assertEqual(site.read_bytes(), old)
        self.assert_mode("shared")

    def test_failed_reload_or_probe_only_restores_the_site(self):
        site = self.original_site()
        old, inode = site.read_bytes(), site.stat().st_ino
        for error in ("reload", "post"):
            self.invoke("reload", ok=False, fail=error)
            self.assertEqual(site.read_bytes(), old)
            self.assertEqual(site.stat().st_ino, inode)
            self.assert_mode("shared")
            log = self.root / "reloads"
            self.assertEqual(log.read_text().splitlines(), ["reload", "reload"])
            log.unlink()
        self.assertNotIn("--force-recreate", (self.root / "trace").read_text())
