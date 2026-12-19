import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from factorio_agent import science_steel as ss
from factorio_agent.construction_supply import validate_take_many


class ScienceSteel(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.ex = NS(production_rows=NS(root=self.root), catalog=NS(fingerprint="fp"), site=Mock(), builder=Mock())
        self.ex.builder._occupied_by_plan.side_effect = lambda specs: {ss.xy(e) for e in specs}
        self.belts = [
            dict(ss.entity(ss.BELT, i + 0.5, 0.5, 4), unit_number=i + 1, belt_inventory={ss.IRON: 8}) for i in range(60)
        ]
        self.anchor = dict(ss.entity(ss.POLE, 1.5, -4.5), unit_number=66, electric_network_id=8)
        self.board = dict(blocks={ss.SOURCE: dict(entities=self.belts, clearance_world_id="w")})
        self.obs = dict(
            tick=100,
            world_id="w",
            enabled_recipes={ss.FURNACE: True},
            inventory={"coal": 80},
            entities=[self.anchor, *self.belts],
        )
        self.ex.builder.ensure_plan.return_value = dict(type="build")
        with patch.object(ss, "preflight", return_value=dict(ok=True, clear_obstacles=[])):
            self.plan = ss.prepare(None, self.ex.builder, self.obs, self.board)
        self.ex.site.science_steel.return_value = self.plan

    def test_orientation_and_reservation(self):
        self.assertEqual(self.plan["required_items"][ss.FURNACE], 8)
        for i in range(0, 24, 3):
            pole, oven, arm = self.plan["entities"][i : i + 3]
            x, y = ss.xy(arm)
            dx, dy = ss.VECTORS[arm["direction"]]
            self.assertIn((x + dx, y + dy), ss._lane(self.obs, self.board))
            self.assertEqual(abs(ss.xy(oven)[1] - (y - dy)), 0.5)
            self.assertEqual(abs(ss.xy(pole)[0] - x), 1)
        with patch.object(ss, "preflight", return_value=dict(ok=True, clear_obstacles=[])):
            self.board["blocks"]["busy"] = dict(reserved_area=[[-10, -10], [70, 10]])
            self.assertIsNone(ss.prepare(None, self.ex.builder, self.obs, self.board))
            del self.board["blocks"]["busy"]
            self.belts[12]["belt_inventory"] = {"copper-plate": 8}
            self.assertIsNone(ss.prepare(None, self.ex.builder, self.obs, self.board))

    def step(self):
        self.obs["tick"] += 130
        return ss.support(self.ex, self.obs, self.board)

    def test_publish_build_charge_and_collect_real_output(self):
        self.assertEqual(self.step()["type"], "build")
        self.assertEqual(json.loads((self.root / "pcb-board.json").read_text())["blocks"][ss.OWNER], self.plan)
        for i, q in enumerate(self.plan["entities"]):
            self.obs["entities"].append(dict(q, unit_number=100 + i, electric_network_connected=True, inventory={}))
        self.assertEqual(self.step()["count"], 8)
        furnaces = [e for e in self.obs["entities"] if e["name"] == ss.FURNACE]
        furnaces[0]["inventory"] = {"wood": 99, ss.IRON: 6}
        furnaces[1]["status_name"] = "full_output"
        self.assertEqual(self.step()["unit_number"], furnaces[2]["unit_number"])
        for e in self.obs["entities"]:
            if e["name"] == ss.FURNACE:
                e.update(inventory={"wood": 6}, products_finished=4, output_inventory={ss.STEEL: 4})
        take = self.step()
        validate_take_many(take)
        self.assertEqual(take["count"], 32)
        self.obs["inventory"][ss.STEEL] = 30
        self.assertIsNone(self.step())
        furnaces[-1]["output_inventory"][ss.STEEL] = 100
        take = self.step()
        validate_take_many(take)
        self.assertEqual(take["count"], 50)
        self.assertEqual(take["sources"][0]["unit_number"], furnaces[-1]["unit_number"])
        self.obs["inventory"][ss.STEEL] = 50
        self.assertIsNone(self.step())
        self.obs["inventory"][ss.STEEL] = 0
        self.assertIn("verified_tick", json.loads((self.root / "science-steel.json").read_text()))
        self.obs["entities"][-1]["unit_number"] += 1
        self.assertIsNone(self.step())

    def test_reject_changed_power_world_or_depleted_feed(self):
        self.step()
        self.anchor["unit_number"] += 1
        self.assertIsNone(self.step())
        self.anchor["unit_number"] -= 1
        self.obs["world_id"] = "new"
        self.assertIsNone(self.step())
        self.obs["world_id"] = "w"
        for b in self.belts:
            b["belt_inventory"] = {ss.IRON: 1}
        self.assertIsNone(self.step())
        self.ex.builder.ensure_plan.assert_called_once()
