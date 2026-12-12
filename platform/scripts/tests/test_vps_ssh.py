# Copyright (c) 2026 ROKCT INTELLIGENCE (PTY) LTD
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published
# by the Free Software Foundation, version 3.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.

# Tests for platform/scripts/vps_ssh.sh: which login a deploy uses, the fallback, and the one sudoers line.
# ssh, ssh-keygen, ssh-keyscan and sshpass are stubs on PATH; the real vps_ssh.sh and the real repo files run.
import base64
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
FAKE_KEY = "-----BEGIN OPENSSH PRIVATE KEY-----\nZmFrZQ==\n-----END OPENSSH PRIVATE KEY-----\n"
SUDOERS_LINE = "pulsar ALL=(root) NOPASSWD: /usr/local/sbin/pulsar-deploy-run *"

STUB_SSH = """#!/usr/bin/env bash
printf 'ssh %s\\n' "$*" >> "$FAKE_LOG"
cat >/dev/null
case "$*" in
  *pulsar@*" version"*)
    if [ "${FAKE_DEPLOY_OK:-0}" = 1 ]; then printf '%s\\n' "$FAKE_VERSION_HASH"; exit 0; fi
    exit 255 ;;
esac
exit 0
"""
STUB_SSHPASS = """#!/usr/bin/env bash
printf 'sshpass %s\\n' "$1" >> "$FAKE_LOG"
[ "$1" = -e ] && shift
exec "$@"
"""
STUB_OK = "#!/usr/bin/env bash\nexit 0\n"


class VpsSshTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.repo = root / "repo"
        (self.repo / "platform" / "scripts").mkdir(parents=True)
        for name in ["vps_ssh.sh", "pulsar_deploy_run.sh", "deploy_master_control_plane.sh",
                     "pulsar_deploy_bootstrap.sh", "pulsar_deploy.pub"]:
            shutil.copy(SCRIPTS / name, self.repo / "platform" / "scripts" / name)
        (self.repo / "overrides" / "occultation" / ".env").mkdir(parents=True)
        self.bin = root / "bin"
        self.bin.mkdir()
        for name, body in [("ssh", STUB_SSH), ("sshpass", STUB_SSHPASS), ("ssh-keygen", STUB_OK),
                           ("ssh-keyscan", STUB_OK), ("sudo", STUB_OK)]:
            stub = self.bin / name
            stub.write_text(body)
            stub.chmod(0o755)
        self.workspace = root / "workspace"
        self.workspace.mkdir()
        self.log = root / "calls.log"
        self.home = root / "home"
        self.home.mkdir()
        self.expected_hash = hashlib.sha256(
            (SCRIPTS / "pulsar_deploy_run.sh").read_bytes() + (SCRIPTS / "deploy_master_control_plane.sh").read_bytes()
        ).hexdigest()

    def tearDown(self):
        self.tmp.cleanup()

    def write_env(self, lines):
        (self.repo / "overrides" / "occultation" / ".env" / "production.env").write_text("\n".join(lines) + "\n")

    def deploy(self, deploy_ok, version_hash=None, script="RUN prepare-static", secret_key=""):
        self.log.write_text("")
        env = {
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "HOME": str(self.home),
            "GITHUB_WORKSPACE": str(self.workspace),
            "SECRET_SSH_HOST": "203.0.113.10",
            "SECRET_SSH_KEY": secret_key,
            "FAKE_LOG": str(self.log),
            "FAKE_DEPLOY_OK": "1" if deploy_ok else "0",
            "FAKE_VERSION_HASH": self.expected_hash if version_hash is None else version_hash,
        }
        result = subprocess.run(
            ["bash", "-e", "-c", f". platform/scripts/vps_ssh.sh; {script}; echo FINISHED"],
            cwd=self.repo, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60,
        )
        return result, self.log.read_text()

    def key_b64(self):
        return base64.b64encode(FAKE_KEY.encode()).decode()

    def test_deploy_key_set_and_login_works_uses_restricted_account_only(self):
        self.write_env(["MASTER_VPS_USER=ubuntu", "MASTER_VPS_PASSWORD=test-admin-password",
                        f"MASTER_VPS_DEPLOY_KEY_B64={self.key_b64()}"])
        result, calls = self.deploy(deploy_ok=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("FINISHED", result.stdout)
        self.assertIn("ssh -i ", calls)
        self.assertIn("pulsar@203.0.113.10 sudo -n /usr/local/sbin/pulsar-deploy-run prepare-static", calls)
        self.assertNotIn("ubuntu@", calls)
        self.assertNotIn("sshpass", calls)
        self.assertNotIn("bootstrap", calls)
        self.assertNotIn("::warning title=Master VPS deploy login", result.stdout)

    def test_deploy_key_set_but_login_refused_falls_back_to_admin_with_warning(self):
        self.write_env(["MASTER_VPS_USER=ubuntu", "MASTER_VPS_PASSWORD=test-admin-password",
                        f"MASTER_VPS_DEPLOY_KEY_B64={self.key_b64()}"])
        result, calls = self.deploy(deploy_ok=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("::warning title=Master VPS deploy login::", result.stdout)
        self.assertIn("sshpass -e", calls)
        self.assertIn("ubuntu@203.0.113.10 sudo -n bash -c", calls)
        self.assertIn("pulsar_deploy_bootstrap.sh", calls)
        self.assertIn("ubuntu@203.0.113.10 sudo -n /usr/local/sbin/pulsar-deploy-run prepare-static", calls)
        # The only call to the deploy account is the version probe.
        self.assertEqual([l for l in calls.splitlines() if "pulsar@" in l and " version" not in l], [])

    def test_stale_wrapper_on_server_also_falls_back_and_refreshes(self):
        self.write_env(["MASTER_VPS_USER=ubuntu", "MASTER_VPS_PASSWORD=test-admin-password",
                        f"MASTER_VPS_DEPLOY_KEY_B64={self.key_b64()}"])
        result, calls = self.deploy(deploy_ok=True, version_hash="0" * 64)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("::warning title=Master VPS deploy login::", result.stdout)
        self.assertIn("pulsar_deploy_bootstrap.sh", calls)
        self.assertNotIn("pulsar@203.0.113.10 sudo -n /usr/local/sbin/pulsar-deploy-run prepare-static", calls)

    def test_no_deploy_key_uses_admin_login_as_before_and_bootstraps_the_wrapper(self):
        self.write_env(["MASTER_VPS_USER=ubuntu", "MASTER_VPS_PASSWORD=test-admin-password"])
        result, calls = self.deploy(deploy_ok=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("pulsar@", calls)
        self.assertNotIn("::warning title=Master VPS deploy login", result.stdout)
        self.assertIn("sshpass -e", calls)
        self.assertIn("pulsar_deploy_bootstrap.sh", calls)
        self.assertIn("ubuntu@203.0.113.10 sudo -n /usr/local/sbin/pulsar-deploy-run prepare-static", calls)

    def test_root_admin_login_runs_the_wrapper_without_sudo(self):
        self.write_env(["MASTER_VPS_USER=root", "MASTER_VPS_PASSWORD=test-admin-password"])
        result, calls = self.deploy(deploy_ok=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("root@203.0.113.10 /usr/local/sbin/pulsar-deploy-run prepare-static", calls)

    def test_invalid_deploy_key_is_ignored_with_warning(self):
        bad = base64.b64encode(b"not a key").decode()
        self.write_env(["MASTER_VPS_USER=ubuntu", "MASTER_VPS_PASSWORD=test-admin-password",
                        f"MASTER_VPS_DEPLOY_KEY_B64={bad}"])
        result, calls = self.deploy(deploy_ok=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("::warning title=Master VPS deploy key::", result.stdout)
        self.assertNotIn("pulsar@", calls)

    def test_no_credentials_at_all_fails_loudly(self):
        self.write_env(["MASTER_VPS_USER=ubuntu"])
        result, _ = self.deploy(deploy_ok=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("::error title=Master VPS deploy cannot run::", result.stdout)

    def test_sudoers_line_is_exact_and_limited_to_the_wrapper(self):
        text = (SCRIPTS / "pulsar_deploy_bootstrap.sh").read_text()
        found = re.findall(r"^SUDOERS_LINE='(.*)'$", text, flags=re.MULTILINE)
        self.assertEqual(found, [SUDOERS_LINE])
        self.assertIn("visudo -cf", text)
        self.assertIn('install -m 0440 -o root -g root "$SRC/sudoers" /etc/sudoers.d/pulsar-deploy', text)

    def test_missing_pulsar_user_or_key_bootstraps_over_the_ubuntu_key_login(self):
        # The account does not exist yet: the deploy key login is refused, so the deploy uses the ubuntu login
        # (admin key, no password) and creates the account. It never stops for a missing user.
        self.write_env(["MASTER_VPS_USER=ubuntu", f"MASTER_VPS_DEPLOY_KEY_B64={self.key_b64()}"])
        result, calls = self.deploy(deploy_ok=False, secret_key=FAKE_KEY)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("::error", result.stdout)
        self.assertIn("::warning title=Master VPS deploy login::", result.stdout)
        self.assertIn("ubuntu@203.0.113.10 sudo -n bash -c", calls)
        self.assertIn("pulsar_deploy_bootstrap.sh", calls)
        self.assertIn("ubuntu@203.0.113.10 sudo -n /usr/local/sbin/pulsar-deploy-run prepare-static", calls)
        self.assertEqual([l for l in calls.splitlines() if "pulsar@" in l and " version" not in l], [])

    def _bootstrap(self, existing_shell=None, existing_keys=None, runs=1):
        """Run the real bootstrap with its paths redirected into a temp dir; id/getent/useradd/usermod/install are stubs."""
        root = Path(tempfile.mkdtemp(dir=self.tmp.name))
        for d in ["sbin", "lib", "sudoers.d", "src", "bin"]:
            (root / d).mkdir(parents=True)
        home = root / "home" / "pulsar"
        passwd = root / "passwd"
        passwd.write_text("")
        if existing_shell is not None:
            home.mkdir(parents=True)
            passwd.write_text(f"pulsar:x:999:999::{home}:{existing_shell}\n")
            if existing_keys is not None:
                (home / ".ssh").mkdir()
                (home / ".ssh" / "authorized_keys").write_text(existing_keys)
        log = root / "boot.log"
        log.write_text("")
        stubs = {
            "id": "[ \"$1\" = -u ] && [ \"$2\" = pulsar ] && grep -q '^pulsar:' \"$FAKE_PASSWD\" && { echo 999; exit 0; }\nexit 1\n",
            "getent": "[ \"$1\" = passwd ] && grep \"^$2:\" \"$FAKE_PASSWD\"\n",
            "useradd": "echo \"useradd $*\" >> \"$FAKE_LOG\"\necho \"pulsar:x:999:999::$FAKE_HOME:/bin/bash\" >> \"$FAKE_PASSWD\"\nmkdir -p \"$FAKE_HOME\"\n",
            "usermod": ("echo \"usermod $*\" >> \"$FAKE_LOG\"\n"
                        "if [ \"$1\" = -s ]; then\n"
                        "  python3 -c 'import sys,re; p=sys.argv[1]; t=open(p).read(); open(p,\"w\").write(re.sub(r\"(?m)^(pulsar:.*:)[^:\\n]*$\", lambda m: m.group(1)+sys.argv[2], t))' \"$FAKE_PASSWD\" \"$2\"\n"
                        "fi\n"),
            "install": ("echo \"install $*\" >> \"$FAKE_LOG\"\n"
                        "if [ \"$1\" = -d ]; then for a; do last=\"$a\"; done; mkdir -p \"$last\"; exit 0; fi\n"
                        "for a; do dst=\"$a\"; done\n"
                        "src=\"${@: -2:1}\"\n"
                        "cp \"$src\" \"$dst\"\n"),
            "visudo": "exit 0\n",
            "ssh-keygen": "exit 0\n",
        }
        for name, body in stubs.items():
            stub = root / "bin" / name
            stub.write_text("#!/usr/bin/env bash\n" + body)
            stub.chmod(0o755)
        text = (SCRIPTS / "pulsar_deploy_bootstrap.sh").read_text()
        text = text.replace("/usr/local/sbin/", f"{root}/sbin/").replace("/usr/local/lib/", f"{root}/lib/")
        text = text.replace("/etc/sudoers.d/", f"{root}/sudoers.d/")
        script = root / "bootstrap.sh"
        script.write_text(text)
        env = {"PATH": f"{root}/bin:/usr/bin:/bin", "FAKE_PASSWD": str(passwd), "FAKE_LOG": str(log),
               "FAKE_HOME": str(home)}
        results = []
        for _ in range(runs):
            src = root / "src"
            src.mkdir(exist_ok=True)
            for name in ["pulsar_deploy.pub", "pulsar_deploy_run.sh", "deploy_master_control_plane.sh"]:
                shutil.copy(SCRIPTS / name, src / name)
            results.append(subprocess.run(["bash", str(script), str(src)], capture_output=True, text=True,
                                          env=env, timeout=60))
        return results, root, home, passwd, log.read_text()

    def test_bootstrap_creates_missing_pulsar_user(self):
        (r,), root, home, passwd, log = self._bootstrap(existing_shell=None)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("useradd --create-home --shell /bin/bash pulsar", log)
        auth = (home / ".ssh" / "authorized_keys").read_text()
        self.assertTrue(auth.startswith("restrict ssh-ed25519 "), auth)
        self.assertTrue((root / "sbin" / "pulsar-deploy-run").exists())
        self.assertTrue((root / "sudoers.d" / "pulsar-deploy").exists())

    def test_bootstrap_adopts_existing_pulsar_user_keeps_home_and_other_keys(self):
        other = "ssh-ed25519 AAAAOTHERKEYBODY someone-else\n"
        (r,), root, home, passwd, log = self._bootstrap(existing_shell="/bin/bash", existing_keys=other)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("useradd", log)
        self.assertIn("usermod -p ! pulsar", log)
        self.assertIn(f":{home}:/bin/bash", passwd.read_text())
        auth = (home / ".ssh" / "authorized_keys").read_text()
        self.assertIn(other, auth)
        self.assertEqual(auth.count("restrict ssh-ed25519 "), 1)

    def test_bootstrap_adopting_a_nologin_account_gives_it_a_shell_for_the_wrapper(self):
        (r,), root, home, passwd, log = self._bootstrap(existing_shell="/usr/sbin/nologin", existing_keys="")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("usermod -s /bin/bash pulsar", log)
        self.assertTrue(passwd.read_text().rstrip().endswith(":/bin/bash"), passwd.read_text())

    def test_bootstrap_rerun_keeps_one_key_line(self):
        (r1, r2), root, home, passwd, log = self._bootstrap(existing_shell="/bin/bash", existing_keys="", runs=2)
        self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        auth = (home / ".ssh" / "authorized_keys").read_text()
        self.assertEqual(auth.count("restrict ssh-ed25519 "), 1)

    def test_deploy_user_key_is_restricted_and_password_is_locked(self):
        text = (SCRIPTS / "pulsar_deploy_bootstrap.sh").read_text()
        self.assertIn("usermod -p '!' \"$DEPLOY_USER\"", text)
        self.assertIn("printf 'restrict %s\\n'", text)

    def test_shell_scripts_parse(self):
        for name in ["vps_ssh.sh", "pulsar_deploy_run.sh", "deploy_master_control_plane.sh", "pulsar_deploy_bootstrap.sh"]:
            r = subprocess.run(["bash", "-n", str(SCRIPTS / name)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, f"{name}: {r.stderr}")

    def test_wrapper_refuses_unknown_action(self):
        r = subprocess.run(["bash", str(SCRIPTS / "pulsar_deploy_run.sh"), "bogus"], capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)


if __name__ == "__main__":
    unittest.main()
