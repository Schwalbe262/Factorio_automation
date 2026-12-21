from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from factorio_agent.mining import StarterCapacity, funded_batch, plate_extensions


class StarterStageTests(unittest.TestCase):
    def test_stone_grid_reuses_only_the_same_clean_chest(self):
        import json

        try:
            from lupa import LuaRuntime
        except ImportError:
            self.skipTest("Lua runtime unavailable")
        lua = LuaRuntime()
        lua.globals().decode = lambda text: lua.table_from(json.loads(text), recursive=True)
        setup = """
local helpers={json_to_table=decode}
local f={}
local function target(p,name) return {unit_number=unit,force=f} end
local s={can_place_entity=function(q)
 return q.name=="burner-mining-drill" and q.position.x==-1 and q.position.y==1
end, find_entities_filtered=function(q)
 if q.radius then return {} end
 return {{name="stone",amount=250}}
end}
"""
        chest = dict(name="wooden-chest", position=dict(x=0.5, y=0.5), unit_number=31, inventory={"stone": 15})
        self.obs.update(entities=[chest])
        self.c.game = SimpleNamespace(query=lambda body: lua.execute(setup + body))
        self.c.path = SimpleNamespace(parent="unused")
        cells = [dict(receiver=chest, drill=dict(name="burner-mining-drill"))]
        with patch("factorio_agent.board.starter_keepouts", side_effect=lambda *_: {}):
            lua.globals().unit = 31
            result = self.c.choose_site("stone", self.obs, cells=cells)
            self.assertEqual((result.shared_unit, result.drill.direction), (31, 4))
            lua.globals().unit = 32
            self.assertFalse(self.c.choose_site("stone", self.obs, cells=cells).ok)
            lua.globals().unit = 31
            chest["inventory"]["coal"] = 1
            self.assertFalse(self.c.choose_site("stone", self.obs, cells=cells).ok)
            chest["inventory"] = {"stone": 50}
            self.assertFalse(self.c.choose_site("stone", self.obs, cells=cells).ok)

    def test_shared_stock_never_proves_an_unfuelled_drill(self):
        chest = dict(name="wooden-chest", position=dict(x=0.5, y=0.5), inventory={"stone": 60})
        drills = [
            dict(name="burner-mining-drill", position=dict(x=x, y=y), status_name="working")
            for x, y in [(1, 2), (-1, 1), (0, -1)]
        ]
        c = StarterCapacity.__new__(StarterCapacity)
        c.cells = Mock(return_value=[dict(drill=d, receiver=chest) for d in drills])
        obs = dict(tick=41, entities=[chest, *drills])
        params = dict(resource="stone", cells=3)
        proof = c.proof(obs, params)
        self.assertEqual(proof["productive_cells"], 3)
        self.assertEqual(sum(row["observed_output"] for row in proof["cells"]), 60)
        drills[-1]["status_name"] = "no_fuel"
        self.assertIsNone(c.proof(obs, params))

    def test_plate_grid_fills_three_by_two_in_all_orientations(self):
        for direction, dx, dy in ((0, 0, -2), (4, 2, 0), (8, 0, 2), (12, -2, 0)):
            cells = []
            x, y = -16, 14
            occupied = set()
            for n in range(6):
                if n:
                    x, y, rx, ry, facing, rank = max(plate_extensions(cells), key=lambda row: row[-1])
                    self.assertEqual((rx, ry, facing), (x + dx, y + dy, direction))
                    self.assertGreaterEqual(rank, 8 * n)
                self.assertTrue(occupied.isdisjoint({(x, y), (x + dx, y + dy)}))
                occupied.update({(x, y), (x + dx, y + dy)})
                cells.append(
                    dict(
                        drill=dict(name="burner-mining-drill", direction=direction, position=dict(x=x, y=y)),
                        receiver=dict(name="stone-furnace", position=dict(x=x + dx, y=y + dy)),
                    )
                )
            self.assertEqual(len({x for x, y in occupied}), 4 if dx else 3)
            self.assertEqual(len({y for x, y in occupied}), 3 if dx else 4)

    def test_native_grid_survey_rejects_mixed_ore_and_reserved_furnace(self):
        import json

        try:
            from lupa import LuaRuntime
        except ImportError:
            self.skipTest("Lua runtime unavailable")
        lua = LuaRuntime()
        lua.globals().decode = lambda data: lua.table_from(json.loads(data), recursive=True)
        setup = """
local helpers={json_to_table=decode}
local s={can_place_entity=function() return true end,find_entities_filtered=function(q)
 if q.radius then return {{position={x=1.5,y=1.5}}} end
 local x=q.area[1][1]+1
 local t={}
 for i=1,4 do t[i]={name=(mixed and x==10 and i==4) and "coal" or "iron-ore",amount=1000} end
 return t
end}
"""
        self.c.game = SimpleNamespace(query=lambda body: lua.execute(setup + body))
        self.c.path = SimpleNamespace(parent="unused")
        anchor = dict(
            drill=dict(name="burner-mining-drill", direction=4, position=dict(x=10, y=10)),
            receiver=dict(name="stone-furnace", position=dict(x=12, y=10)),
        )
        with patch(
            "factorio_agent.board.starter_keepouts", side_effect=lambda *_: dict(areas=[[13, 8, 17, 12], [5, 8, 9, 12]])
        ):
            pick = self.c.choose_site("iron-ore", self.obs, cells=[anchor])
            self.assertEqual((pick.drill.direction, pick.drill.position.x), (4, 10))
            lua.globals().mixed = True
            pick = self.c.choose_site("iron-ore", self.obs, cells=[anchor])
            self.assertEqual((pick.drill.position.x, pick.drill.position.y), (1, 1))

    def test_funded_kits_account_for_both_furnaces_and_limit_to_remaining_target(self):
        def kits(stone, iron, remaining=8, **stock):
            obs = {"inventory": {"stone": stone, "iron-plate": iron, **stock}}
            return funded_batch(obs, remaining, receiver_built=False, drill_built=False)

        self.assertEqual(kits(100, 100), 6)
        self.assertEqual(kits(60, 54), 6)
        self.assertEqual(kits(59, 54), 5)
        self.assertEqual(kits(60, 53), 5)
        self.assertEqual(kits(60, 54, remaining=2), 2)
        self.assertEqual(kits(30, 0, **{"burner-mining-drill": 6}), 6)
        self.assertEqual(kits(60, 18, **{"iron-gear-wheel": 18}), 6)

    def test_paid_drill_batch_after_receiver_and_single_fallback(self):
        receiver = {"name": "stone-furnace", "position": {"x": 1, "y": 1}}
        drill = {"name": "burner-mining-drill", "position": {"x": 1, "y": 3}}
        self.c.state["pending"]["iron-ore"] = dict(receiver=receiver, drill=drill)
        self.c.bootstrap.maintain_fuel.return_value = None
        craft = lambda obs, item, count: dict(type="craft", recipe=item, count=count)
        self.c.bootstrap.ensure_item = Mock(side_effect=craft)
        self.obs.update(entities=[receiver], inventory={"stone": 55, "iron-plate": 54})
        params = {"resource": "iron-ore", "cells": 6}
        self.assertEqual(self.c.step(self.obs, params), craft(None, drill["name"], 6))
        self.obs["crafting_queue"] = [{"recipe": "burner-mining-drill", "count": 3}]
        self.assertEqual(self.c.step(self.obs, params)["count"], 1)
        self.obs["crafting_queue"] = []
        self.c.bootstrap.ensure_item.side_effect = [{"type": "take"}, craft(None, drill["name"], 1)]
        self.assertEqual(self.c.step(self.obs, params)["count"], 1)

    def setUp(self):
        self.c = StarterCapacity.__new__(StarterCapacity)
        self.c.state = {"world_id": "w", "pending": {}}
        self.c.cells = Mock(return_value=[])
        self.c.proof = Mock(return_value=None)
        self.c.bootstrap = SimpleNamespace(
            maintain_fuel=Mock(return_value={"type": "insert", "item": "coal", "count": 2})
        )
        self.obs = {"world_id": "w", "tick": 1, "technologies": {}}

    def test_completed_target_yields_before_unrelated_fuel_upkeep(self):
        self.c.cells.return_value = [{}] * 8
        self.c.proof.return_value = {"productive_cells": 8}
        result = self.c.step(self.obs, {"resource": "copper-ore", "cells": 8})
        self.assertEqual(result["status"], "succeeded")
        self.c.bootstrap.maintain_fuel.assert_not_called()

    def test_fresh_early_tier_can_still_build_its_original_starter_target(self):
        result = self.c.step(self.obs, {"resource": "copper-ore", "cells": 8})
        self.assertEqual(result["type"], "insert")
        self.c.bootstrap.maintain_fuel.assert_called_once()

    @patch("factorio_agent.capacity_planning.PLATE_CELL_POLICY", "cap")
    def test_native_unlock_stops_new_bulk_burner_investment_without_deleting_paid_work(self):
        self.obs["technologies"]["electric-mining-drill"] = True
        self.c.state["pending"]["copper-ore"] = {"paid": "preserved"}
        result = self.c.step(self.obs, {"resource": "copper-ore", "cells": 8})
        # Closed, not blocked: no leftover blocked job holding the lane (pace1 fleet).
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(result["reason"], "starter_capacity_closed_by_electric_mining_unlock")
        self.c.bootstrap.maintain_fuel.assert_not_called()
        self.assertEqual(self.c.state["pending"]["copper-ore"], {"paid": "preserved"})

    @patch("factorio_agent.capacity_planning.PLATE_CELL_POLICY", "cap")
    def test_the_closed_target_has_a_proof_that_names_the_unlock(self):
        c = StarterCapacity.__new__(StarterCapacity)
        c.cells = Mock(return_value=[])
        obs = {"tick": 5, "entities": [], "technologies": {"electric-mining-drill": True}}
        proof = c.proof(obs, {"resource": "iron-ore", "cells": 6})
        self.assertEqual(proof["closed_by_technology"], "electric-mining-drill")
        self.assertEqual(proof["productive_cells"], 0)
        self.assertIsNone(c.proof(obs, {"resource": "iron-ore", "cells": 2}))
        self.assertIsNone(c.proof(dict(obs, technologies={}), {"resource": "iron-ore", "cells": 6}))

    def test_demand_policy_keeps_building_plate_cells_after_the_unlock(self):
        """Default demand policy: the outposts' ore waits for the district, the cells stay the plate source."""
        self.obs["technologies"]["electric-mining-drill"] = True
        result = self.c.step(self.obs, {"resource": "iron-ore", "cells": 10})
        self.assertEqual(result["type"], "insert")
        self.assertIsNone(self.c.proof(dict(self.obs, entities=[]), {"resource": "iron-ore", "cells": 10}))

    def test_a_coal_chest_emptied_by_collection_still_proves_by_its_working_drill(self):
        c = StarterCapacity.__new__(StarterCapacity)
        drill = {"name": "burner-mining-drill", "position": {"x": 0, "y": 0}}
        chest = {"name": "wooden-chest", "position": {"x": -0.5, "y": -1.5}}
        c.cells = Mock(return_value=[{"drill": drill, "receiver": chest, "fuel": 3}])
        live_chest = dict(chest, inventory={})
        for status, expected in (("working", 1), ("waiting_for_space_in_destination", 1), ("no_fuel", None)):
            obs = {"tick": 5, "entities": [dict(drill, status_name=status), live_chest]}
            proof = c.proof(obs, {"resource": "coal", "cells": 1})
            self.assertEqual(proof and proof["productive_cells"], expected, status)

    def test_two_cell_recovery_and_other_resources_remain_available(self):
        self.obs["technologies"]["electric-mining-drill"] = True
        for resource, count in (("copper-ore", 2), ("iron-ore", 1), ("coal", 8), ("stone", 8)):
            with self.subTest(resource=resource):
                self.assertEqual(self.c.step(self.obs, {"resource": resource, "cells": count})["type"], "insert")

    def test_existing_full_target_keeps_its_native_proof_after_unlock(self):
        self.obs["technologies"]["electric-mining-drill"] = True
        self.c.cells.return_value = [{}] * 8
        self.c.proof.return_value = {"productive_cells": 8}
        self.assertEqual(self.c.step(self.obs, {"resource": "copper-ore", "cells": 8})["status"], "succeeded")
