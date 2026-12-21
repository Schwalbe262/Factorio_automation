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
    def test_steel_can_arrive_before_shared_cable_but_ready_cell_wins(self):
        from factorio_agent.parallel_foundation import steel_targets

        line = cell(1, 0, 0, 1)
        main = line["entities"][0]
        extra = layout(line)["entities"][1]
        live = {
            (q["name"], xy(q)): dict(
                q,
                products_finished=2,
                electric_network_connected=True,
                inventory={"copper-cable": 10},
                status_name="item_ingredient_shortage",
            )
            for q in (main, extra)
        }
        row = dict(line=line)
        self.assertEqual(len(steel_targets(row, extra, live, 4)[1]), 2)
        self.assertFalse(steel_targets(row, None, live, 4)[1])
        self.assertFalse(steel_targets(row, extra, live, 1)[1])
        ready = live[extra["name"], xy(extra)]
        ready["inventory"]["copper-cable"] = 20
        self.assertEqual(steel_targets(row, extra, live, 4)[1], [(False, 0, ready)])
        ready["inventory"]["steel-plate"] = 20
        self.assertEqual(steel_targets(row, extra, live, 2), (1, []))

    @patch("factorio_agent.handlers.rocket._foundation_steel")
    def test_next_deck_only_uses_free_turns(self, feed):
        from factorio_agent.freighter_rebuild import _next_deck, STAGES

        stage = STAGES.index("crusher_deck") + 1
        waiting = dict(status="waiting", cargo_in_transit=True)
        ex = Mock()
        for result in (dict(waiting, type="build"), dict(status="blocked"), dict(status="waiting", reason="stocking")):
            self.assertIsNone(_next_deck(ex, {}, stage, result))
        self.assertIsNone(_next_deck(ex, dict(crafting_queue=[1]), stage, waiting))
        self.assertIsNone(_next_deck(ex, {}, len(STAGES), dict(status="waiting")))
        feed.assert_not_called()
        feed.return_value = dict(type="insert")
        self.assertEqual(_next_deck(ex, {}, stage, waiting), feed.return_value)
        self.assertEqual(feed.call_args.kwargs["orbital"][ITEM], 20)
        self.assertEqual(_next_deck(ex, {}, stage + 1, dict(status="waiting")), feed.return_value)
        self.assertEqual(feed.call_args.kwargs["orbital"][ITEM], 20)

    @patch("factorio_agent.oil_speed.fuel_upgrade", return_value=None)
    @patch("factorio_agent.handlers.rocket._foundation_steel")
    def test_prebuild_during_rocket_assembly_reserves_unsent_infill_and_pad(self, feed, upgrade):
        from factorio_agent.freighter_guard import load_kit
        from factorio_agent.freighter_solar import FILL
        from factorio_agent.freighter_payload import KIT

        ex = Mock()
        ex.catalog.recipe_for_product.return_value = {"ingredients": [{"name": "steel-plate", "amount": 25}]}
        ex._rocket_silo.return_value.silo.return_value = (
            dict(unit_number=7, rocket_silo_status="building_rocket"),
            None,
        )
        wait = dict(status="waiting")
        ex._rocket_parts.return_value.step.return_value = wait
        obs = dict(launch=dict(silo_unit_number=7), inventory={})
        transfer = dict(type="take_many")
        feed.side_effect = [None, transfer, transfer]
        self.assertIs(load_kit(ex, obs, {}, FILL, "solar_fill", ""), transfer)
        self.assertEqual(feed.call_args_list[0].kwargs["orbital"], FILL)
        self.assertEqual(feed.call_args.kwargs["orbital"][ITEM], 55)
        self.assertEqual(feed.call_args.kwargs["orbital"]["steel-plate"], 25)
        self.assertIs(load_kit(ex, obs, {}, KIT, "freighter_payload", ""), transfer)
        self.assertEqual(feed.call_args.kwargs["orbital"][ITEM], 45)
        self.assertIs(load_kit(ex, obs, dict(loaded={ITEM: True}), FILL, "solar_fill", ""), wait)
        obs["crafting_queue"] = [1]
        self.assertIs(load_kit(ex, obs, {}, KIT, "freighter_payload", ""), wait)
        self.assertEqual(feed.call_count, 3)

    @patch("factorio_agent.handlers.rocket._foundation_steel")
    def test_repair_deck_prebuild_keeps_landing_pad_steel(self, feed):
        from factorio_agent.freighter_rebuild import _next_deck, STAGES
        from factorio_agent.freighter_route import SPARES
        from factorio_agent.orbital_return import PAD

        ex = Mock()
        ex.catalog.recipe_for_product.return_value = {"ingredients": [{"name": "steel-plate", "amount": 25}]}
        solar = STAGES.index("freighter_solar") + 1
        obs = dict(inventory={})
        waiting = dict(status="waiting")
        transit = dict(waiting, cargo_in_transit=True)
        self.assertIsNone(_next_deck(ex, obs, solar, waiting))
        self.assertIsNone(_next_deck(ex, obs, len(STAGES), waiting))
        feed.assert_not_called()
        for stage, result, reserve in ((solar, transit, 25), (solar + 1, waiting, 25), (len(STAGES), transit, 0)):
            self.assertIs(_next_deck(ex, obs, stage, result), feed.return_value)
            self.assertEqual(feed.call_args.kwargs["orbital"], {**SPARES, "steel-plate": reserve})
        self.assertIs(_next_deck(ex, dict(inventory={PAD: 1}), solar + 1, waiting), feed.return_value)
        self.assertEqual(feed.call_args.kwargs["orbital"]["steel-plate"], 0)
        self.assertNotIn("steel-plate", SPARES)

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
