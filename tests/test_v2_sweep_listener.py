import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from factorio_agent.sweep_listener import before_connect


class SweepListenerTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.record = self.root / "sweep-listener-cleanup.json"
        self.game = Mock()
        self.game.query.return_value = dict(ok=True, absent=False)
        self.doc = dict(
            world_id="w",
            phase="verified",
            id="id",
            targets=[{}],
            target_set_hash="hash",
            verification=dict(target_set_hash="hash", targets_cleared=1, tick=40),
        )

    def connect(self):
        (self.root / "nest-sweep.json").write_text(json.dumps(self.doc), encoding="utf-8")
        before_connect(self.root, self.game)

    def test_only_verified_listener_retires_with_durable_intent(self):
        def act(action):
            self.assertEqual(json.loads(self.record.read_text())["pending_action"], action)
            return dict(ok=True, absent=True)

        self.game.act.side_effect = act
        self.doc["phase"] = "fight"
        self.connect()
        self.game.act.assert_not_called()
        self.doc["phase"] = "verified"
        self.connect()
        self.game.query.return_value = dict(ok=True, absent=True)
        self.connect()
        self.game.act.assert_called_once()

    def test_unknown_outcome_reconciles_by_observation_only(self):
        self.game.act.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            self.connect()
        with self.assertRaises(ValueError):
            self.connect()
        self.game.query.return_value = dict(ok=True, absent=True)
        self.connect()
        self.assertNotIn("pending_action", json.loads(self.record.read_text()))
        self.game.act.assert_called_once()

    def test_foreign_handler_not_removed(self):
        self.game.query.return_value = dict(ok=False, reason="sweep_cleanup_foreign_handler")
        with self.assertRaisesRegex(ValueError, "foreign_handler"):
            self.connect()
        self.game.act.assert_not_called()
