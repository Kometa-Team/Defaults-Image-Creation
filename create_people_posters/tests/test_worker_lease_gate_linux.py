"""Real Linux flock behavior; run with python -m unittest (no pytest needed)."""
import multiprocessing
import os
import tempfile
import unittest
from pathlib import Path

from create_people_posters.worker_lease_gate import lease_gate


def hold_lease(directory, entered, release):
    with lease_gate(directory) as allowed:
        if allowed:
            entered.set()
            release.wait(10)


@unittest.skipUnless(os.name == "posix", "Linux file locking required")
class LeaseGateIntegrationTest(unittest.TestCase):
    def test_drain_blocks_pollers_and_lock_waits_for_running_attempt(self):
        with tempfile.TemporaryDirectory() as directory:
            entered = multiprocessing.Event()
            release = multiprocessing.Event()
            child = multiprocessing.Process(target=hold_lease, args=(directory, entered, release))
            child.start()
            try:
                self.assertTrue(entered.wait(5))
                Path(directory, "drain").touch()
                with lease_gate(directory) as allowed:
                    self.assertFalse(allowed)
                release.set()
                child.join(5)
                self.assertEqual(child.exitcode, 0)
                with lease_gate(directory) as allowed:
                    self.assertFalse(allowed)
                Path(directory, "drain").unlink()
                with lease_gate(directory) as allowed:
                    self.assertTrue(allowed)
            finally:
                release.set()
                child.join(5)
                if child.is_alive():
                    child.terminate()
                    child.join()
