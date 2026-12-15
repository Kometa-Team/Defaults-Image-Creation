"""Exercise management commands with real files and a simulated Docker daemon."""

import multiprocessing
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest

from create_people_posters.worker_lease_gate import lease_gate

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "worker" / "people-worker"


def hold_lease(control, entered, release):
    with lease_gate(control) as allowed:
        if allowed:
            entered.set()
            release.wait(10)


@unittest.skipUnless(os.name == "posix", "requires bash and flock")
class WorkerManagementIntegration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / "deployment"
        self.model = self.root / "models"
        self.bin = self.root / "bin"
        self.lib = self.root / "lib"
        for path in (self.home / "control", self.home / "secrets", self.home / "scratch", self.model, self.bin):
            path.mkdir(parents=True)
        (self.home / "compose.yml").write_text(
            'services:\n  people-worker:\n    image: kometa-people-worker:pr85-fc8b440-fixed\n'
            '    container_name: logscan-people-worker\n    restart: "no"\n    mem_limit: 16g\n'
            '    user: "10001:10001"\n    command:\n      - --origin\n      - https://example.invalid\n'
            '      - --credential-file\n      - /run/worker-secrets/worker-token\n'
            '      - --tmdb-key-file\n      - /run/worker-secrets/tmdb-key\n'
            '      - --cache\n      - /models\n      - --scratch\n      - /scratch\n'
            '      - --control-dir\n      - /control\n    volumes:\n'
            f'      - {self.model}:/models:ro\n      - {self.home}/secrets:/run/worker-secrets:ro\n'
            f'      - {self.home}/scratch:/scratch\n      - {self.home}/control:/control\n'
        )
        (self.home / "secrets" / "worker-token").write_text("secret-placeholder")
        (self.home / "secrets" / "tmdb-key").write_text("tmdb-placeholder")
        (self.home / "control" / "lease.lock").touch()
        (self.home / "scratch" / "evidence").write_text("retain")
        (self.model / "model-data").write_text("retain-model")
        self.image = self.root / "image"
        self.image.write_text("sha256:" + "b" * 64)
        self.docker_log = self.root / "docker-log"
        self.env = dict(os.environ, PATH=str(self.bin) + os.pathsep + os.environ["PATH"],
                        PEOPLE_WORKER_HOME=str(self.home), PEOPLE_WORKER_MODELS=str(self.model),
                        PEOPLE_WORKER_CONTROL=str(self.home / "control"), PEOPLE_WORKER_BIN_DIR=str(self.bin),
                        PEOPLE_WORKER_LIB_DIR=str(self.lib), PEOPLE_WORKER_DRAIN_TIMEOUT="3",
                        TEST_IMAGE=str(self.image), TEST_SOURCE=str(ROOT), TEST_DOCKER_LOG=str(self.docker_log),
                        TEST_FAIL_ONCE=str(self.root / "fail-once"))
        self.script("git", r'''#!/usr/bin/env bash
set -e
if [[ $1 == clone ]]; then
  mkdir -p "$4/.git" "$4/create_people_posters"
  cp -R "$TEST_SOURCE/worker" "$4/create_people_posters/"
  cp "$TEST_SOURCE/worker_lease_gate.py" "$4/create_people_posters/"
elif [[ $1 == -C && $3 == rev-parse ]]; then printf '%040d\n' 0 | tr 0 a
fi
''')
        self.script("sleep", "#!/usr/bin/env bash\nexit 0\n")
        self.script("docker", r'''#!/usr/bin/env bash
set -e
echo "$1" >> "$TEST_DOCKER_LOG"
case "$1" in
  compose)
    if [[ ${2:-} == version ]]; then exit 0; fi
    if [[ " $* " == *" up "* ]]; then
      if [[ -e $TEST_FAIL_ONCE ]]; then rm "$TEST_FAIL_ONCE"; exit 1; fi
      while [[ $# -gt 0 ]]; do if [[ $1 == -f ]]; then f=$2; shift; fi; shift; done
      sed -n 's/^[[:space:]]*image: "\([^"]*\)"$/\1/p' "$f" > "$TEST_IMAGE"
    fi ;;
  inspect)
    case "$3" in
      *'/run/worker-secrets'*) printf '%s\n' "$PEOPLE_WORKER_HOME/secrets" ;;
      *'.Mounts'*) printf '%s\n' "$PEOPLE_WORKER_CONTROL" ;;
      *'.Config.Cmd'*) printf '%s\n' --control-dir /control ;;
      *'.State.Running'*) echo true ;;
      *'.Image'*) cat "$TEST_IMAGE" ;;
    esac ;;
  image) printf '%s\n' "$5" ;;
  exec)
    if [[ ${2:-} == -i ]]; then cat >/dev/null; [[ ! -e ${TEST_READINESS_FAILURE:-/nonexistent} ]]; exit; fi
    sha256sum "$TEST_SOURCE/worker_lease_gate.py" ;;
  build) [[ ! -e ${TEST_BUILD_FAILURE:-/nonexistent} ]]; exit ;;
  run|tag) exit 0 ;;
esac
''')

    def tearDown(self):
        self.tmp.cleanup()

    def script(self, name, contents):
        path = self.bin / name
        path.write_text(contents)
        path.chmod(0o755)

    def invoke(self, *args, check=True):
        installed = self.bin / "people-worker"
        script = installed if installed.exists() and args[0] != "install" else TOOL
        result = subprocess.run(["bash", str(script), *args], env=self.env, text=True, capture_output=True, timeout=20)
        if check and result.returncode:
            self.fail(result.stderr + result.stdout)
        return result

    def test_install_update_backup_verify_and_rollback(self):
        original_compose = (self.home / "compose.yml").read_bytes()
        original_token = (self.home / "secrets" / "worker-token").read_bytes()
        original_tmdb = (self.home / "secrets" / "tmdb-key").read_bytes()
        self.invoke("install")
        self.assertTrue((self.bin / "people-worker").is_file())
        installed = subprocess.run(["bash", str(self.bin / "people-worker"), "update"], env=self.env, text=True, capture_output=True, timeout=20)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        self.assertEqual(self.image.read_text().strip(), "kometa-people-worker:git-" + "a" * 40)
        backups = list((self.home / ".people-worker-management" / "backups").iterdir())
        self.assertEqual(len(backups), 1)
        self.invoke("verify", str(backups[0]))
        self.invoke("rollback", "--confirm-compatible")
        self.assertEqual(self.image.read_text().strip(), "sha256:" + "b" * 64)
        self.assertEqual((self.home / "scratch" / "evidence").read_text(), "retain")
        self.assertEqual((self.home / "compose.yml").read_bytes(), original_compose)
        self.assertEqual((self.home / "secrets" / "worker-token").read_bytes(), original_token)
        self.assertEqual((self.home / "secrets" / "tmdb-key").read_bytes(), original_tmdb)
        self.assertEqual((self.model / "model-data").read_text(), "retain-model")
        self.assertFalse((self.home / "control" / "drain").exists())

    def test_failed_update_restores_old_image_and_preserves_drain(self):
        self.invoke("install")
        (self.root / "fail-once").touch()
        result = self.invoke("update", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.image.read_text().strip(), "sha256:" + "b" * 64)
        self.assertTrue((self.home / "control" / "drain").exists())
        self.assertEqual((self.home / "scratch" / "evidence").read_text(), "retain")

    def test_failed_build_does_not_drain_or_change_the_worker(self):
        self.invoke("install")
        failure = self.root / "build-failure"
        failure.touch()
        self.env["TEST_BUILD_FAILURE"] = str(failure)
        result = self.invoke("update", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.image.read_text().strip(), "sha256:" + "b" * 64)
        self.assertFalse((self.home / "control" / "drain").exists())

    def test_corrupted_backup_is_rejected(self):
        self.invoke("backup")
        backup = next((self.home / ".people-worker-management" / "backups").iterdir())
        (backup / "backup.tar").write_bytes(b"corrupted")
        self.assertNotEqual(self.invoke("verify", str(backup), check=False).returncode, 0)

    def test_failed_readiness_restores_old_image_and_keeps_drain(self):
        self.invoke("install")
        failure = self.root / "readiness-failure"
        failure.touch()
        self.env["TEST_READINESS_FAILURE"] = str(failure)
        result = self.invoke("update", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.image.read_text().strip(), "sha256:" + "b" * 64)
        self.assertTrue((self.home / "control" / "drain").exists())

    def test_update_waits_for_an_active_lease(self):
        self.invoke("install")
        started, release = multiprocessing.Event(), multiprocessing.Event()
        worker = multiprocessing.Process(target=hold_lease, args=(self.home / "control", started, release))
        update = None
        worker.start()
        try:
            self.assertTrue(started.wait(5))
            update = subprocess.Popen(["bash", str(self.bin / "people-worker"), "update"], env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            marker = self.home / "control" / "drain"
            for _ in range(150):
                if marker.exists():
                    break
                time.sleep(0.02)
            self.assertTrue(marker.exists())
            self.assertEqual(self.image.read_text().strip(), "sha256:" + "b" * 64)
            release.set()
            stdout, stderr = update.communicate(timeout=10)
            self.assertEqual(update.returncode, 0, (stdout, stderr))
        finally:
            release.set()
            if update is not None and update.poll() is None:
                update.kill()
                update.communicate(timeout=5)
            worker.join(5)
