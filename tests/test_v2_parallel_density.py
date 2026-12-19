from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from factorio_agent import parallel_density as pd
from factorio_agent.board import entity
from factorio_agent.core.deterministic_builder import FactoryBuilder
from factorio_agent.transport import xy


class DensityTests(unittest.TestCase):
    def setUp(self):
        self.builder = FactoryBuilder.__new__(FactoryBuilder)
        self.source = [
            entity("assembling-machine-1", 0.5, 0.5, recipe=pd.ITEM),
            entity(pd.BELT, 2.5, -2.5, 4),
            entity(pd.BELT, 2.5, -3.5, 4),
            entity("fast-inserter", -0.5, -1.5, 0),
            entity("long-handed-inserter", 1.5, -1.5, 0),
        ]
        self.line = dict(main=dict(entities=self.source), entities=self.source)
        self.obs = dict(
            world_id="w",
            tick=11,
            enabled_recipes={pd.MACHINE: True},
            entities=[dict(q, unit_number=i + 1) for i, q in enumerate(self.source)],
        )
        self.block = dict(entities=self.source)
        self.row = dict(phase="verified", world_id="w", catalog_fingerprint="c", line=self.line, plan=self.block)
        self.board = dict(blocks={pd.OWNER: self.block})

    def test_steel_delivery_needs_current_split_row_and_both_belt_inputs(self):
        rows = Mock()
        rows.state.return_value = self.row
        rows._board.return_value = self.board
        ex = SimpleNamespace(
            production_rows=rows,
            bootstrap=Mock(),
            game=SimpleNamespace(backend="assisted"),
            catalog=SimpleNamespace(fingerprint="c"),
        )
        self.row.update(item=pd.ITEM, phase="build")
        chest = entity("steel-chest", 5.5, 0.5)
        self.line["tail"] = dict(chest=chest)
        self.obs["entities"].append(dict(chest, unit_number=12))
        self.obs.update(inventory={"steel-plate": 30}, technologies={"rocket-silo": True})
        machine = self.obs["entities"][0]
        machine.update(
            electric_network_connected=True, status_name="item_ingredient_shortage", inventory={"copper-plate": 20}
        )

        def step():
            self.obs["tick"] += 200
            return pd.supply_steel(ex, self.obs)

        self.assertIsNone(step())
        self.block["assisted_inputs"] = {"steel-plate": {"kind": "crafter_input"}}
        self.assertIsNone(step())
        machine["inventory"]["plastic-bar"] = 5
        self.assertEqual(step()["count"], 20)
        self.assertIsNone(pd.supply_steel(ex, self.obs))
        self.obs["inventory"].clear()
        ex.bootstrap._take_output.return_value = dict(type="take_many", count=49)
        self.assertIsNone(step())
        ex.bootstrap._take_output.return_value["count"] = 50
        self.assertEqual(step()["type"], "take_many")
        self.board["blocks"].clear()
        self.assertIsNone(step())

    def test_four_rotations_and_nonoverlap(self):
        for _ in range(4):
            for bridge in (False, True):
                plan = pd.layout(self.line, 3, bridge=bridge)
                self.assertEqual(plan["required_items"][pd.MACHINE], 3)
                self.assertEqual(len(plan["ports"]), 3)
                self.assertEqual(len(plan["underground_pairs"]), 2 if bridge else 0)
                self.assertEqual(len(self.builder._occupied_by_plan(plan["entities"])), len(plan["entities"]) + 24)
                for pair in plan["underground_pairs"]:
                    dx, dy = pd.VECTORS[pair["direction"]]
                    self.assertEqual([a - b for a, b in zip(pair["output"], pair["input"])], [3 * dx, 3 * dy])
            for q in self.source:
                x, y = xy(q)
                q["position"] = dict(x=-y, y=x)
                q["direction"] = (q["direction"] + 4) % 16

    @patch.object(pd, "preflight", return_value=dict(ok=True, clear_obstacles=[]))
    def test_obstacle_and_smaller_site_and_no_reversed_feed(self, check):
        self.obs["entities"].append(entity("small-electric-pole", 6.5, -3.5))

        def prepare():
            return pd.prepare(None, self.builder, self.obs, self.board, self.row)

        self.assertEqual(len(prepare()["underground_pairs"]), 2)
        self.board["blocks"]["other"] = dict(reserved_area=[[12, 0], [21, 3]])
        self.assertEqual(prepare()["count"], 1)
        self.obs["entities"][1]["direction"] = 12
        self.assertIsNone(prepare())

    def test_restore_original_before_adding_new_row(self):
        rows = Mock()
        rows.state.return_value = self.row
        rows._board.return_value = self.board
        rows._construction_plan.return_value = self.block
        ex = SimpleNamespace(
            production_rows=rows, catalog=SimpleNamespace(fingerprint="c"), builder=Mock(), site=Mock()
        )
        self.obs["entities"].pop(0)
        ex.builder.ensure_plan.return_value = dict(type="build")
        self.assertEqual(pd.grow(ex, self.obs), dict(type="build"))
        ex.site.parallel_density.assert_not_called()
        self.obs.update(world_id="other", tick=1000)
        self.assertIsNone(pd.grow(ex, self.obs))
