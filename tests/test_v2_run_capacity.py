from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from factorio_agent.run_capacity import server_capacity, sweep_workers


class CapacityTests(unittest.TestCase):
    @patch("factorio_agent.run_capacity._identity", return_value=33)
    def test_live_world_stale_pid_and_shared_sweeps(self, identity):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            for pid in (32, 33):
                folder = base / "v2" / str(pid)
                folder.mkdir(parents=True)
                (folder / "server.json").write_text(f'{{"pid":{pid},"creation_time":{pid}}}')
            with self.assertRaisesRegex(RuntimeError, "4 available"), server_capacity(base, 5):
                self.fail()
            with sweep_workers(base, 2) as first, sweep_workers(base, 8) as second:
                self.assertEqual((first, second), (2, 2))
                with self.assertRaisesRegex(RuntimeError, "0 available"), server_capacity(base):
                    self.fail()
            with server_capacity(base, 4):
                pass

    def test_empty_and_cleanup(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            with self.assertRaises(ValueError), sweep_workers(base, 12) as count:
                self.assertEqual(count, 5)
                raise ValueError()
            with server_capacity(base, 5):
                pass
