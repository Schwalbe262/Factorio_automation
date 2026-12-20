from unittest import TestCase
from unittest.mock import Mock, patch

from factorio_agent.iron_restart import recover, recover_for_job, BURNER, ORE


class ReliefTests(TestCase):
    @patch("factorio_agent.iron_restart.recover")
    def test_only_iron_outpost_requests_relief(self, relief):
        for job, params in (
            ("research", {"resource": ORE}),
            ("mining_outpost", None),
            ("mining_outpost", {"resource": "coal"}),
        ):
            self.assertIsNone(recover_for_job(self.ex, {}, job, params))
        relief.assert_not_called()
        self.assertIs(recover_for_job(self.ex, {}, "mining_outpost", {"resource": ORE}), relief.return_value)
        relief.assert_called_once_with(self.ex, {})

    def setUp(self):
        self.ex = ex = Mock()
        ex.next_iron_relay = 0
        ex.catalog.fingerprint = "c"
        self.drill = dict(
            name="electric-mining-drill",
            unit_number=1,
            position={"x": 1.5, "y": 1.5},
            status_name="no_minable_resources",
        )
        belt = dict(name="transport-belt", unit_number=2, direction=4, position={"x": 4.5, "y": 3.5})
        plan = dict(entities=[dict(self.drill), dict(belt)], resource=ORE)
        area = [[0, 0], [8, 7]]
        ex.outposts.state = dict(
            world_id="w",
            catalog_fingerprint="c",
            banks=[dict(ready=True, plan=plan, reserved_area=area), dict(ready=False, plan=plan)],
        )
        ex.production_rows._board.return_value = dict(
            world_id="w",
            catalog_fingerprint="c",
            blocks={"iron-ore_mining": dict(entities=plan["entities"], reserved_area=area)},
        )
        ex.production_rows.site.world.return_value.resource_at.return_value = (ORE, 100)
        self.obs = dict(world_id="w", tick=45, inventory={BURNER: 1, "coal": 100}, entities=[self.drill, belt])
        ex.game.query.return_value = dict(ok=True, sites=[dict(index=1, amount=10)])

    @patch("factorio_agent.iron_restart.preflight", return_value=dict(ok=True))
    def test_build_then_fuel_existing_collector_drill(self, preflight):
        action = recover(self.ex, self.obs)
        self.assertEqual(action["type"], "build")
        self.assertEqual(action["mining_resource"], ORE)
        self.assertEqual(action["mining_footprint"], [[3, 1], [5, 3]])
        self.assertIsNone(recover(self.ex, self.obs))
        self.obs["tick"] += 121
        self.obs["entities"].append(dict(action, unit_number=3, status_name="no_fuel"))
        self.ex.game.query.return_value = dict(ok=True, sites=[dict(index=1, amount=10, live=True)])
        fuel = recover(self.ex, self.obs)
        self.assertEqual((fuel["type"], fuel["count"], fuel["unit_number"]), ("insert", 50, 3))
        self.obs["tick"] += 121
        self.obs["inventory"]["coal"] = 0
        self.ex.bootstrap.ensure_item.return_value = dict(type="take_many", item="coal")
        self.assertEqual(recover(self.ex, self.obs), dict(type="take_many", item="coal"))

    def test_keep_twelve_packed_tiles_and_skip_mixed_stock(self):
        from factorio_agent.iron_restart import _surplus

        tiles = [
            dict(
                name="transport-belt",
                direction=4,
                position=dict(x=x + 0.5, y=0.5),
                unit_number=x + 10,
                belt_inventory={"iron-plate": 8},
            )
            for x in range(20)
        ]
        live = {(e["name"], (e["position"]["x"], 0.5)): e for e in tiles}
        row = dict(entities=tiles, ports=[dict(direction="input", item="iron-plate")])
        blocks = dict(production_row_circuit__belt=row)
        self.assertIsNone(_surplus(self.obs, dict(logistic_science=row), live))
        take = _surplus(self.obs, blocks, live)
        self.assertEqual((take["count"], len(take["sources"])), (50, 8))
        tiles[-1]["belt_inventory"] = {"iron-plate": 4, "copper-plate": 4}
        self.assertIsNone(_surplus(self.obs, blocks, live))
        for x in range(20, 24):
            tile = dict(tiles[0], position=dict(x=x + 0.5, y=0.5), unit_number=x + 10, belt_inventory={"iron-plate": 2})
            live["transport-belt", (x + 0.5, 0.5)] = tile
            tiles.append(tile)
        sources = _surplus(self.obs, blocks, live)["sources"]
        self.assertEqual(len(sources), 11)
        self.assertTrue(all(q["unit_number"] >= 22 and q["unit_number"] != 29 for q in sources))

    def test_single_lane_reserves_twenty_four_half_full_tiles(self):
        from factorio_agent.iron_restart import _surplus

        tiles = [
            dict(
                name="transport-belt",
                direction=4,
                position=dict(x=x + 0.5, y=0.5),
                unit_number=x + 1,
                belt_inventory={"iron-plate": 4},
            )
            for x in range(40)
        ]
        live = {(e["name"], (e["position"]["x"], 0.5)): e for e in tiles}
        row = dict(entities=tiles, ports=[dict(direction="input", item="iron-plate")])
        blocks = dict(production_row_engine__belt=row)
        action = _surplus(self.obs, blocks, live)
        self.assertEqual([e["unit_number"] for e in action["sources"]], list(range(25, 41)))
        tiles.pop()
        self.assertIsNone(_surplus(self.obs, blocks, live))

    def test_active_bank_or_changed_world_does_not_trigger(self):
        self.drill["status_name"] = "working"
        self.assertIsNone(recover(self.ex, self.obs))
        self.obs.update(world_id="bad", tick=200)
        self.assertIsNone(recover(self.ex, self.obs))
        self.ex.game.query.assert_not_called()

    @patch("factorio_agent.iron_restart.preflight", return_value=dict(ok=False))
    def test_respect_live_obstructions(self, preflight):
        self.assertIsNone(recover(self.ex, self.obs))
        preflight.assert_called_once()
