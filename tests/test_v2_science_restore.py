import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from factorio_agent.science_restore import restore, _key, power_gap


class ScienceRestore(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "bank.json"
        self.ex = Mock()
        self.pole = dict(name="small-electric-pole", position=dict(x=2.5, y=5.5))
        self.frame = dict(name="assembling-machine-2", position=dict(x=2.5, y=2.5))
        self.state = dict(
            verified_tick=10,
            plan=dict(entities=[self.frame], interface_units={_key(self.pole): 11}),
            bindings={_key(self.frame): 12},
        )
        self.obs = dict(
            tick=20,
            world_id="w",
            entities=[dict(q, name="entity-ghost", unit_number=n) for n, q in enumerate([self.pole, self.frame], 30)],
        )
        self.ex.game.query.return_value = dict(ok=True, matched=True, tick=20)

    @patch("factorio_agent.science_restore.preflight", return_value=dict(ok=True))
    def test_bridge_requires_a_witness_in_reach_of_both_networks(self, check):
        machines = [dict(electric_network_id=n, electric_network_connected=n == 1) for n in (1, 2)]
        ghost = self.obs["entities"][0]
        left, right = [
            dict(self.pole, position=dict(x=x, y=5.5), unit_number=n, electric_network_id=n)
            for n, x in enumerate((-4.5, 9.5), 1)
        ]
        self.obs["entities"] = [left, right, ghost]
        self.ex.builder.ensure_plan.return_value = dict(self.pole, type="build")

        def step():
            return power_gap(self.ex.game, self.ex.builder, self.obs, machines)

        self.assertEqual(step()["grid_ghost"], 30)
        self.ex.game.query.return_value = dict(matched=False)
        self.assertIsNone(step())
        self.ex.game.query.reset_mock()
        right["position"]["x"] += 1
        self.assertIsNone(step())
        self.ex.game.query.assert_not_called()
        self.ex.builder.ensure_plan.assert_called_once()

    @patch("factorio_agent.power_grid.plan_connection")
    @patch("factorio_agent.science_restore.preflight", return_value=dict(ok=True))
    def test_in_reach_but_unwired_machine_grid_restores_native_pole(self, check, route):
        from factorio_agent.power_grid import reconnect_network

        self.ex.game.backend = "assisted"
        self.obs["entities"].extend(
            [
                dict(name="steam-engine", status_name="working", electric_network_id=1),
                dict(name="inserter", status_name="no_power", electric_network_id=2, unit_number=72),
                dict(self.pole, position=dict(x=1.5, y=6.5), unit_number=15, electric_network_id=1),
                dict(self.pole, position=dict(x=5.5, y=6.5), unit_number=16, electric_network_id=2),
            ]
        )
        self.ex.builder.ensure_plan.return_value = dict(self.pole, type="build")

        def reconnect(unit):
            return reconnect_network(self.ex.game, self.ex.builder, self.obs, "inserter", unit=unit)

        self.assertIsNone(reconnect(71))
        self.assertEqual(reconnect(72)["grid_ghost"], 30)
        route.assert_not_called()
        check.assert_called_once_with(
            self.ex.game, self.ex.builder, self.obs, [dict(self.pole, direction=0)], ignored_units=[30]
        )

    def step(self, live=None):
        changed = {**self.state["bindings"], **self.state["plan"]["interface_units"]}
        return restore(self.ex, self.obs, self.path, self.state, changed, live or {})

    @patch("factorio_agent.science_restore.preflight", return_value=dict(ok=True))
    def test_power_first_and_bind_only_after_paid_receipt(self, check):
        self.ex.builder.ensure_plan.return_value = dict(self.pole, type="build")
        result = self.step()
        self.assertEqual((result["previous_unit"], result["science_ghost"], result["world_id"]), (11, 30, "w"))
        self.assertFalse(self.path.exists())
        live = {_key(self.pole): dict(self.pole, unit_number=42)}
        self.assertEqual(self.step(live)["status"], "blocked")
        self.ex.game.query.return_value = dict(ok=True, tick=30, unit=42)
        self.assertEqual(self.step(live)["status"], "waiting")
        saved = json.loads(self.path.read_text())
        self.assertEqual(saved["replaced_poles"][_key(self.pole)], 42)
        self.assertEqual(saved["plan"]["interface_units"][_key(self.pole)], 11)

    def test_missing_ghost_wrong_kind_rollback_or_lost_acid_blocks(self):
        self.obs["tick"] = 9
        self.assertEqual(self.step()["status"], "blocked")
        self.obs["tick"] = 22
        self.ex.game.query.return_value = dict(matched=False)
        self.assertEqual(self.step()["status"], "blocked")
        self.obs["entities"].pop()
        self.assertEqual(self.step()["status"], "blocked")
        self.state["plan"]["interface_units"]["pipe:1.5:1.5"] = 20
        self.assertEqual(self.step()["status"], "blocked")
        self.ex.builder.ensure_plan.assert_not_called()

    @patch("factorio_agent.science_restore.preflight", return_value=dict(ok=False))
    def test_preflight_rejection_never_builds(self, check):
        self.assertEqual(self.step()["status"], "blocked")
        self.ex.builder.ensure_plan.assert_not_called()
