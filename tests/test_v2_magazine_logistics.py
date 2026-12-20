import unittest
from factorio_agent.magazine_logistics import drops, CONFIG, DEPLOY
from factorio_agent.piercing_ammo import entity
from factorio_agent.transport import xy, VECTORS


class NetworkTests(unittest.TestCase):
    def test_only_bound_surplus_above_science_reserve(self):
        from types import SimpleNamespace as NS
        from factorio_agent.magazine_logistics import spare_circuits
        from factorio_agent.advanced_circuits import _key

        belts = [
            dict(entity("transport-belt", i + 0.5, 1.5), unit_number=i + 1, belt_inventory={"advanced-circuit": 8})
            for i in range(12)
        ]
        state = dict(
            phase="verified",
            world_id="w",
            catalog_fingerprint="c",
            bindings={_key(e): e["unit_number"] for e in belts[:10]},
        )
        ex = NS(blue=NS(state=state), catalog=NS(fingerprint="c"))
        obs = dict(world_id="w", inventory={}, entities=belts)
        self.assertEqual(spare_circuits(ex, obs, 45)["count"], 20)
        self.assertIsNone(spare_circuits(ex, dict(obs, world_id="other"), 45))
        self.assertIsNone(spare_circuits(ex, dict(obs, entities=belts[:7]), 45))

    def test_shared_requesters_feed_one_ingredient_per_arm(self):
        buffers = [dict(chest=entity("iron-chest", x + 0.5, 1.5), caps={"iron-plate": 128}) for x in (0, 4)]
        buffers.extend(
            dict(chest=entity("iron-chest", x + 0.5, 9.5), caps={"copper-plate": 16, "steel-plate": 8})
            for x in (0, 4, 8, 12)
        )
        arms, requests = drops(dict(input_buffers=buffers))
        self.assertEqual((len(arms), len(requests)), (10, 7))
        items = {xy(q["chest"]): q["item"] for q in requests}
        for a in arms:
            x, y = xy(a["arm"])
            dx, dy = VECTORS[a["arm"]["direction"]]
            self.assertEqual(items[(x + dx, y + dy)], a["item"])
            self.assertEqual((x - dx, y - dy), xy(a["chest"]))

    def test_lua_network_actions(self):
        try:
            from lupa import LuaRuntime
        except ImportError:
            self.skipTest("requires Lua")
        for action in (CONFIG, DEPLOY):
            LuaRuntime().compile(action)

    def test_roboport_clearance_checks_all_sixteen_tiles(self):
        from factorio_agent.core.deterministic_builder import FactoryBuilder

        cells = FactoryBuilder._occupied_by_plan(None, [entity("roboport", 0, 0)])
        self.assertEqual(len(cells), 16)
        self.assertIn((-1.5, 1.5), cells)

    def test_robot_growth_only_for_low_stock_and_bounded_batches(self):
        from factorio_agent.magazine_logistics import robot_demand

        chest = entity("requester-chest", 0.5, 0.5)
        plan = dict(requests=[dict(chest=chest, item="steel-plate", count=10)])
        live = {(chest["name"], xy(chest)): dict(inventory={"steel-plate": 5})}
        self.assertTrue(robot_demand(0, plan, live))
        self.assertFalse(robot_demand(4, plan, live))
        next(iter(live.values()))["inventory"].clear()
        self.assertTrue(robot_demand(12, plan, live))
        self.assertFalse(robot_demand(16, plan, live))
