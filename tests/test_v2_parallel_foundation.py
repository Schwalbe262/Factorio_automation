from unittest import TestCase
from unittest.mock import Mock, patch

from factorio_agent.board import entity
from factorio_agent.core.deterministic_builder import FactoryBuilder
from factorio_agent.parallel_foundation import ITEM, layout, prepare
from factorio_agent.transport import VECTORS, xy


def cell(dx, dy, fx, fy):
    chest = entity("steel-chest", 3 * dx + 0.5, 3 * dy + 0.5)
    return dict(
        entities=[
            entity("assembling-machine-1", 0.5, 0.5, recipe=ITEM),
            entity("assembling-machine-1", 4 * fx + 0.5, 4 * fy + 0.5, recipe="copper-cable"),
            chest,
        ],
        tail=dict(chest=chest),
    )


class FoundationGrowth(TestCase):
    def test_original_wire_cell_restarts_without_a_parallel_extension(self):
        from factorio_agent.parallel_foundation import OWNER, cable_supply

        line = cell(-1, 0, 0, 1)
        plan = dict(entities=line["entities"], clearance_world_id="w")
        row = dict(
            phase="verified",
            key=ITEM,
            item=ITEM,
            plan=plan,
            line=line,
            world_id="w",
            catalog_fingerprint="fp",
            bar_set=True,
        )
        ex = Mock()
        ex.catalog.fingerprint = "fp"
        ex.game.backend = "assisted"
        ex.production_rows._board.return_value = dict(blocks={OWNER: plan})
        machines = [dict(q, products_finished=1, unit_number=i + 1) for i, q in enumerate(line["entities"])]
        machines[1].update(electric_network_connected=True, inventory={}, status_name="item_ingredient_shortage")
        obs = dict(world_id="w", entities=machines, inventory={"copper-plate": 23})
        action = cable_supply(ex, obs, row, 5)
        self.assertEqual((action["count"], action["unit_number"]), (23, 2))
        self.assertIsNone(cable_supply(ex, obs, dict(row, world_id="old"), 5))
        machines[0]["products_finished"] = 0
        self.assertIsNone(cable_supply(ex, obs, row, 5))
        machines[0]["products_finished"] = 1
        machines.pop()
        self.assertIsNone(cable_supply(ex, obs, row, 5))

    def test_belt_fed_expansion_requires_loaded_original_and_spare_steel(self):
        from factorio_agent.parallel_foundation import _extension_supply

        ex = Mock()
        line = cell(-1, 0, 0, 1)
        steel = "steel-plate"
        row = dict(line=line, sources=[dict(item=steel, block="steel_production", kind="route_tap")])
        machine = dict(
            line["entities"][0],
            unit_number=1,
            electric_network_connected=True,
            products_finished=2,
            inventory={steel: 20},
        )
        obs = dict(entities=[machine])
        haul = dict(type="take_many", item=steel, count=50)
        ex.bootstrap._take_output.return_value = haul
        self.assertTrue(_extension_supply(ex, obs, row))
        haul["count"] = 49
        self.assertFalse(_extension_supply(ex, obs, row))
        haul["count"] = 50
        machine["inventory"][steel] = 19
        self.assertFalse(_extension_supply(ex, obs, row))
        machine["inventory"][steel] = 20
        row["sources"] = []
        self.assertFalse(_extension_supply(ex, obs, row))
        row["plan"] = dict(assisted_inputs={steel: {}})
        self.assertTrue(_extension_supply(ex, obs, row))

    @patch("factorio_agent.parallel_foundation.preflight", return_value=dict(ok=True, clear_obstacles=[]))
    def test_bound_cable_supplier_uses_paid_copper_only_for_missing_foundations(self, check):
        from factorio_agent.parallel_foundation import NAME, OWNER, cable_supply

        line = cell(-1, 0, 0, 1)
        obs = dict(
            world_id="w",
            inventory={},
            entities=[dict(v, products_finished=2, unit_number=i + 1) for i, v in enumerate(line["entities"])],
        )
        board = dict(blocks={})
        row = dict(phase="verified", line=line, plan=dict(entities=line["entities"]))
        board["blocks"][NAME] = prepare(None, FactoryBuilder.__new__(FactoryBuilder), obs, board, row)
        board["blocks"][OWNER] = row["plan"]
        ex = Mock()
        ex.game.backend = "assisted"
        ex.production_rows._board.return_value = board
        ex.bootstrap._take_output.return_value = dict(type="take_many", item="copper-plate", count=50)
        cable = obs["entities"][1]
        cable.update(electric_network_connected=True, inventory={}, status_name="item_ingredient_shortage")
        self.assertEqual(cable_supply(ex, obs, row, 15)["type"], "take_many")
        ex.bootstrap._take_output.assert_called_once_with(obs, "copper-plate", 50)
        obs["inventory"]["copper-plate"] = 60
        action = cable_supply(ex, obs, row, 2)
        self.assertEqual((action["count"], action["unit_number"], action["expected_recipe"]), (20, 2, "copper-cable"))
        self.assertIsNone(cable_supply(ex, obs, row, 0))
        cable["status_name"] = "working"
        self.assertIsNone(cable_supply(ex, obs, row, 15))
        cable.update(status_name="item_ingredient_shortage", unit_number=55)
        self.assertIsNone(cable_supply(ex, obs, row, 15))

    def test_arm_reach_across_rotations_and_mirrors(self):
        for dx, dy in VECTORS.values():
            for fx, fy in ((dy, -dx), (-dy, dx)):
                line = cell(dx, dy, fx, fy)
                _, machine, feed, output = layout(line)["entities"]
                self.assertEqual(xy(machine), (0.5 + 4 * dx + 4 * fx, 0.5 + 4 * dy + 4 * fy))
                self.assertEqual(VECTORS[feed["direction"]], (-dx, -dy))
                self.assertEqual(xy(feed), (0.5 + 2 * dx + 4 * fx, 0.5 + 2 * dy + 4 * fy))
                x, y = xy(output)
                self.assertEqual(VECTORS[output["direction"]], (fx, fy))
                self.assertEqual((x - 2 * fx, y - 2 * fy), xy(line["tail"]["chest"]))
                self.assertLessEqual(abs(x + 2 * fx - xy(machine)[0]) + abs(y + 2 * fy - xy(machine)[1]), 1)

    @patch("factorio_agent.parallel_foundation.preflight", return_value=dict(ok=True, clear_obstacles=[]))
    def test_foreign_reservation_and_unproven_supplier(self, check):
        line = cell(-1, 0, 0, 1)
        obs = dict(
            world_id="w",
            entities=[dict(v, products_finished=2, unit_number=i + 1) for i, v in enumerate(line["entities"])],
        )
        board = dict(blocks={})

        def plan():
            return prepare(None, FactoryBuilder.__new__(FactoryBuilder), obs, board, dict(line=line))

        self.assertEqual(len(plan()["interface_units"]), 3)
        board["blocks"]["other"] = dict(reserved_area=[[-4, 4], [-3, 5]])
        self.assertIsNone(plan())
        board["blocks"].clear()
        obs["entities"][1]["products_finished"] = 0
        self.assertIsNone(plan())
        check.assert_called_once()
