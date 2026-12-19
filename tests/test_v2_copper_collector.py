import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace as NS

from factorio_agent.board import entity
from factorio_agent import copper_collector as cc
from factorio_agent.outposts import MiningOutposts


class CopperCollector(unittest.TestCase):
    def setUp(self):
        cells = [
            dict(entity(cc.BELT, i + 0.5, 0.5, 4), mining_resource=cc.ORE, mining_footprint=[[-1, -1], [4, 2]])
            for i in range(3)
        ]
        self.cells = cells
        self.live = [
            dict(cells[0], unit_number=1, belt_inventory={cc.ORE: 6}),
            dict(cells[2], unit_number=3, belt_inventory={}),
        ]
        self.obs = dict(
            world_id="w",
            tick=100,
            entities=self.live + [dict(recipe="copper-cable", status_name="item_ingredient_shortage")],
        )
        self.board = dict(blocks={cc.OWNER: dict(entities=cells)})
        self.m = object.__new__(MiningOutposts)
        meta = dict(world_id="w", catalog_fingerprint="c")
        self.bank = dict(meta, ready=True, plan=dict(entities=cells, paired=True, resource=cc.ORE))
        self.m.state = dict(meta, banks=[self.bank])
        self.m.game = Mock(backend="assisted")
        self.m.builder = Mock()
        self.ex = NS(
            outposts=self.m, catalog=NS(fingerprint="c"), production_rows=NS(root="unused", _board=lambda o: self.board)
        )

    def step(self):
        self.obs["tick"] += 601
        return cc.repair(self.ex, self.obs, "rocket-silo")

    @patch.object(cc, "released_tiles", return_value={})
    @patch.object(cc, "preflight")
    def test_pickup_exact_spill_then_rebuild_from_annotated_plan(self, check, released):
        check.return_value = dict(
            ok=False, reason="block_protected_entity_obstruction", entity="item-on-ground", position=dict(x=1.25, y=0.4)
        )
        self.m.game.query.return_value = dict(ok=False)
        self.assertIsNone(self.step())
        self.m.game.query.return_value = dict(ok=True, count=5)
        self.assertEqual(self.step()["count"], 5)
        self.m.builder.ensure_plan.assert_not_called()
        check.return_value = dict(ok=True, clear_obstacles=[])
        self.m.builder.ensure_plan.return_value = dict(type="build")
        self.assertEqual(self.step()["type"], "build")
        self.assertEqual(self.m.builder.ensure_plan.call_args.args[1]["entities"], [self.cells[1]])
        released.return_value = {(1.5, 0.5): {}}
        self.assertIsNone(self.step())

    def test_skip_mixed_moved_released_or_nonempty_neighbors(self):
        self.live[0]["belt_inventory"]["coal"] = 1
        self.assertIsNone(self.step())
        del self.live[0]["belt_inventory"]["coal"]
        self.live[1]["direction"] = 0
        self.assertIsNone(self.step())
        self.live[1]["direction"] = 4
        self.live[1]["belt_inventory"] = {cc.ORE: 1}
        self.assertIsNone(self.step())
        self.live[1]["belt_inventory"] = {}
        self.board["blocks"].clear()
        self.assertIsNone(self.step())
        self.m.builder.ensure_plan.assert_not_called()
