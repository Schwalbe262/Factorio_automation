import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from factorio_agent import parallel_labs as pl
from factorio_agent.board import entity
from factorio_agent.core.deterministic_builder import FactoryBuilder


class ParallelLabs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.labs = [
            dict(
                entity("lab", 4 * i + 0.5, 0.5),
                unit_number=i + 1,
                electric_network_connected=True,
                inventory={pl.PACK: 2},
                status_name="working",
            )
            for i in range(8)
        ]
        arms = [dict(entity("inserter", 4 * i + 0.5, 2.5, 8), unit_number=50 + i) for i in range(8)]
        self.board = dict(blocks=dict(laboratories=dict(entities=self.labs + arms)))
        self.obs = dict(entities=self.labs + arms, tick=10, world_id="w", research="rocket-silo", research_progress=0.4)
        self.builder = FactoryBuilder.__new__(FactoryBuilder)
        self.builder.ensure_plan = Mock(return_value=dict(type="build"))
        state = dict(
            phase="verified",
            world_id="w",
            catalog_fingerprint="f",
            commissioning_proof=dict(lab_units=list(range(1, 9))),
        )
        self.ex = SimpleNamespace(
            blue=SimpleNamespace(state=state),
            catalog=SimpleNamespace(fingerprint="f"),
            builder=self.builder,
            production_rows=SimpleNamespace(root=Path(self.tmp.name), _board=lambda obs: self.board),
            site=SimpleNamespace(parallel_lab=lambda *args: pl.prepare(None, *args)),
        )

    def red_line(self):
        red = "automation-science-pack"
        rows = [entity("assembling-machine-1", i * 4 + 0.5, 10.5, recipe=red) for i in range(3)]
        plan = dict(entities=rows)
        self.board["blocks"]["automation_science"] = plan
        state = dict(
            world_id="w",
            catalog_fingerprint="f",
            science=plan,
            labs=self.board["blocks"]["laboratories"],
            stage=dict(machines=1, labs=8, machine_slots=3, tap_machines=2),
        )
        self.ex.science = SimpleNamespace(state=state, grow=Mock(return_value=dict(type="build")))
        self.ex.catalog.technologies = {"rocket-silo": dict(ingredients=[dict(name=i) for i in (red, pl.PACK)])}
        for lab in self.labs[:2]:
            lab["status_name"] = "missing_science_packs"
        self.obs["entities"].append(
            dict(
                rows[0],
                unit_number=101,
                electric_network_connected=True,
                status_name="working",
                inventory={"copper-plate": 1, "iron-gear-wheel": 1},
            )
        )
        return rows

    def test_red_growth_obeys_taps_and_leaves_supply_turns(self):
        self.red_line()
        self.assertEqual(pl.grow_red(self.ex, self.obs), {"type": "build"})
        self.ex.science.grow.assert_called_once_with(self.obs, dict(labs=8, machines=2))
        self.assertIsNone(pl.grow_red(self.ex, self.obs))

    def test_red_growth_needs_isolated_shortage_and_fed_machines(self):
        self.red_line()
        self.labs[0]["inventory"].clear()
        self.assertIsNone(pl.grow_red(self.ex, self.obs))
        self.labs[0]["inventory"][pl.PACK] = 1
        self.obs["entities"][-1]["inventory"].clear()
        self.assertIsNone(pl.grow_red(self.ex, self.obs))
        self.ex.science.grow.assert_not_called()

    def test_red_finish_after_shortage_only_on_published_plan(self):
        rows = self.red_line()
        self.obs["entities"].append(dict(rows[1], unit_number=102))
        self.labs[0]["status_name"] = "working"
        plan = self.board["blocks"].pop("automation_science")
        self.assertIsNone(pl.grow_red(self.ex, self.obs))
        self.ex.science.grow.assert_not_called()
        self.board["blocks"]["automation_science"] = plan
        self.ex.science.grow.return_value = dict(status="succeeded")
        self.assertIsNone(pl.grow_red(self.ex, self.obs))
        self.ex.science.grow.assert_called_once()

    def test_rotations_reach_both_labs_without_touching_belt(self):
        for d, (dx, dy) in pl.VECTORS.items():
            for side in (1, -1):
                pole, lab, arm = pl.layout(self.labs[0], d, side)["entities"]
                x, y = pl.xy(arm)
                self.assertEqual(pl.VECTORS[arm["direction"]], (-dx, -dy))
                for sign, m in ((-1, self.labs[0]), (1, lab)):
                    self.assertIn((x + sign * 2 * dx, y + sign * 2 * dy), self.builder._occupied_by_plan([m]))
                self.assertNotIn((x + dx, y + dy), self.builder._occupied_by_plan([pole, lab, arm]))

    @patch.object(pl, "preflight", return_value=dict(ok=True, clear_obstacles=[]))
    def test_commission_before_next_and_reject_unit_replacement(self, check):
        self.assertEqual(pl.grow(self.ex, self.obs)["type"], "build")
        plan = self.board["blocks"]["parallel_lab_1"]
        self.assertTrue((self.ex.production_rows.root / "pcb-board.json").exists())
        live = [dict(q, unit_number=100 + i, electric_network_connected=True) for i, q in enumerate(plan["entities"])]
        self.obs["entities"].extend(live)
        self.obs["tick"] += 500
        self.assertIsNone(pl.grow(self.ex, self.obs))
        self.assertNotIn("verified_tick", plan)
        live[1]["status_name"] = "working"
        self.obs["tick"] += 500
        self.assertEqual(pl.grow(self.ex, self.obs)["type"], "build")
        self.assertEqual(plan["verified_tick"], self.obs["tick"])
        live[1]["unit_number"] += 500
        self.obs["tick"] += 500
        self.assertIsNone(pl.grow(self.ex, self.obs))

    @patch.object(pl, "preflight", return_value=dict(ok=True, clear_obstacles=[]))
    def test_finish_lab_before_iron_deliveries_but_bound_repeated_takes(self, check):
        from factorio_agent.handlers.research import silo_supply_turn

        take = dict(type="take_many", item="iron-plate")
        copper = dict(take, item="copper-plate")
        craft = dict(type="craft", recipe="lab")
        self.builder.ensure_plan.side_effect = [take, copper, craft] + [take] * 4
        self.assertEqual(pl.grow(self.ex, self.obs), take)
        self.assertEqual(silo_supply_turn(self.ex, self.obs), copper)
        self.assertEqual(silo_supply_turn(self.ex, self.obs), craft)
        self.assertIsNone(pl.finish_batch(self.ex, self.obs))
        self.obs["tick"] += 500
        self.assertEqual(pl.grow(self.ex, self.obs), take)
        for _ in range(3):
            self.assertEqual(pl.finish_batch(self.ex, self.obs), take)
        self.assertIsNone(pl.finish_batch(self.ex, self.obs))

    def test_underfed_stale_or_reserved(self):
        self.assertIsNone(pl.grow(self.ex, dict(self.obs, world_id="stale")))
        for lab in self.labs[:3]:
            lab["status_name"] = "missing_science_packs"
        self.assertIsNone(pl.grow(self.ex, self.obs))
        self.board["blocks"]["other"] = dict(reserved_area=[[-5, 4], [35, 9]])
        self.assertIsNone(pl.prepare(None, self.builder, self.obs, self.board, self.labs))
