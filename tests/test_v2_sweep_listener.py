import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from factorio_agent.sweep_listener import CHECK, before_connect

try:
    from lupa import LuaRuntime
except ImportError:
    LuaRuntime = None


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

    def test_uncommitted_cleanup_intent_stays_distinct_from_verification(self):
        self.doc.update(phase="deploy", wave=dict(group_id="g"), started_tick=20, deadline_tick=10820)
        self.doc.pop("verification")
        self.game.act.return_value = dict(ok=True, absent=True)
        self.connect()
        action = self.game.act.call_args.args[0]
        self.assertEqual((action["uncommitted_group"], action["tick"]), ("g", 10820))
        self.assertEqual(json.loads((self.root / "nest-sweep.json").read_text()), self.doc)

    def test_stopped_wave_requires_native_uncommitted_proof_before_reconnect(self):
        self.doc.pop("verification")
        self.doc.update(phase="stopped", wave=dict(group_id="g"), started_tick=20, deadline_tick=10820)
        self.game.query.return_value = dict(ok=False, reason="sweep_cleanup_uncommitted_expiry_unproven")
        with self.assertRaisesRegex(ValueError, "expiry_unproven"):
            self.connect()
        self.game.act.assert_not_called()
        self.game.query.return_value = dict(ok=True, absent=False)
        self.game.act.return_value = dict(ok=True, absent=True)
        self.connect()
        action = self.game.act.call_args.args[0]
        self.assertEqual((action["uncommitted_group"], action["tick"]), ("g", 10820))
        self.assertEqual(json.loads((self.root / "nest-sweep.json").read_text()), self.doc)

    @unittest.skipUnless(LuaRuntime, "Lua runtime required")
    def test_native_cleanup_requires_expiry_and_empty_payment_and_combat_records(self):
        for change in (
            "",
            "game.tick=10820",
            "game.tick=10819",
            "op.wave_group_id='g'",
            "op.wave_launch_count=1",
            "op.posts.a={}",
            "op.deaths.a={}",
            "op.lost_posts.a={}",
            "d.defense_deployment_groups={g={}}",
            "op.target_set_hash='other'",
            "d.nest_assaults.other={deadline_tick=11000}",
        ):
            with self.subTest(change=change):
                lua = LuaRuntime()
                lua.execute("""
game={tick=10821};defines={events={on_entity_died=1}}
__factorio_nest_death_handler=function() end
script={get_event_handler=function()return __factorio_nest_death_handler end}
x={world_id='w',operation_id='op',target_set_hash='h',tick=10820,uncommitted_group='g'}
op={world_id='w',target_set_hash='h',started_tick=20,deadline_tick=10820,targets={a={}},posts={},deaths={},lost_posts={}}
d={world_id='w',nest_assaults={op=op}}
""")
                lua.execute(change)
                result = lua.execute(CHECK + "return {ok=true}")
                self.assertEqual(result["ok"], not change)
