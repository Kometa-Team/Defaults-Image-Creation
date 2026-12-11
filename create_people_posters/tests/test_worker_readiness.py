"""Readiness authenticates without polling for work or exposing credentials."""

import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch


SCRIPT = Path(__file__).resolve().parents[1] / "worker" / "readiness.py"
spec = importlib.util.spec_from_file_location("worker_readiness", SCRIPT)
readiness = importlib.util.module_from_spec(spec)
spec.loader.exec_module(readiness)


class ReadinessTest(unittest.TestCase):
    def test_probe_is_read_only_and_rejects_revoked_credentials(self):
        response = Mock(status=403)
        response.read.return_value = json.dumps({"error": "The worker does not own this processing attempt."}).encode()
        connection = Mock()
        connection.getresponse.return_value = response
        argv = ["python", "/opt/kometa/create_people_posters/remote_worker.py", "--origin", "https://example.com", "--credential-file", "/secret", "--cache", "/models", "--scratch", "/scratch"]
        with patch.object(readiness, "worker_arguments", return_value=argv), patch.object(readiness, "verify_cache"), \
             patch.object(readiness, "memory_preflight"), patch.object(readiness, "reject_links"), \
             patch.object(readiness.Path, "is_dir", return_value=True), patch.object(readiness.Path, "iterdir", return_value=[]), \
             patch.object(readiness.os, "access", return_value=True), patch.object(readiness.shutil, "disk_usage", return_value=Mock(free=readiness.MAX_SCRATCH)), \
             patch.object(readiness, "credential_file", return_value="private-token"), \
             patch.object(readiness, "PublicTLS", return_value=connection):
            readiness.main()
            self.assertEqual(connection.request.call_args.args[0], "GET")
            self.assertIn("/candidates", connection.request.call_args.args[1])
            response.status = 401
            with self.assertRaises(ValueError):
                readiness.main()
        self.assertTrue(connection.close.called)
