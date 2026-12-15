"""Host drain must coordinate with the real worker lease gate."""

import multiprocessing
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest

from create_people_posters.worker_lease_gate import lease_gate


DRAIN = Path(__file__).resolve().parents[1] / "worker" / "with-drain"


def hold_attempt(control, started, release):
    with lease_gate(control) as allowed:
        if allowed:
            started.set()
            release.wait(10)


@unittest.skipUnless(os.name == "posix", "requires Linux flock and bash")
class HostDrainTest(unittest.TestCase):
    def test_waits_for_attempt_and_blocks_new_polling(self):
        with tempfile.TemporaryDirectory() as control:
            started, release = multiprocessing.Event(), multiprocessing.Event()
            worker = multiprocessing.Process(target=hold_attempt, args=(control, started, release))
            worker.start()
            try:
                self.assertTrue(started.wait(5))
                marker = Path(control, "ran")
                update = subprocess.Popen(["bash", str(DRAIN), control, "5", "--", "touch", str(marker)])
                for _ in range(100):
                    if Path(control, "drain").exists():
                        break
                    time.sleep(0.02)
                self.assertTrue(Path(control, "drain").exists())
                self.assertFalse(marker.exists())
                release.set()
                self.assertEqual(update.wait(timeout=6), 0)
                self.assertTrue(marker.exists())
                self.assertFalse(Path(control, "drain").exists())
            finally:
                release.set()
                worker.join(5)
                if worker.is_alive():
                    worker.terminate()
                    worker.join()

    def test_timeout_and_failure_keep_marker(self):
        with tempfile.TemporaryDirectory() as control:
            with lease_gate(control):
                result = subprocess.run(["bash", str(DRAIN), control, "0", "--", "true"], capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue(Path(control, "drain").exists())
            Path(control, "drain").unlink()
            result = subprocess.run(["bash", str(DRAIN), control, "1", "--", "false"], capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue(Path(control, "drain").exists())

    def test_existing_marker_is_not_removed(self):
        with tempfile.TemporaryDirectory() as control:
            marker = Path(control, "drain")
            marker.write_text("operator-owned")
            result = subprocess.run(["bash", str(DRAIN), control, "1", "--", "true"], capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(marker.read_text(), "operator-owned")
