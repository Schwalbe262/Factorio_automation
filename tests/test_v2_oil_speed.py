from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from factorio_agent.oil_speed import upgrade
from factorio_agent.research_queue import plan_queue, refinery_queue_action
from factorio_agent.construction_supply import validate_take_many


class OilSpeedTests(unittest.TestCase):
    def setUp(self):
        self.pump = dict(
            name="pumpjack", position=dict(x=1.5, y=2.5), unit_number=7, status_name="working", free_speed_slots=2
        )
        self.belt = dict(
            name="transport-belt", position=dict(x=5.5, y=6.5), unit_number=8, belt_inventory={"advanced-circuit": 3}
        )
        self.obs = dict(
            world_id="w",
            inventory={},
            enabled_recipes={"speed-module": True},
            research="battery",
            research_queue=["battery", "lamp"],
            technologies={"advanced-oil-processing": True, "circuit-network": True},
            entities=[self.pump, self.belt, dict(recipe="plastic-bar", status_name="fluid_ingredient_shortage")],
        )
        state = dict(world_id="w", phase="verified", catalog_fingerprint="c")
        self.ex = NS(
            oil_gathering=NS(state=dict(state, core=dict(pumpjack=self.pump), bindings={"pumpjack:1.5:2.5": 7})),
            blue=NS(state=dict(state, bindings={"transport-belt:5.5:6.5": 8})),
            catalog=NS(
                fingerprint="c", recipes={"speed-module": {"ingredients": [dict(name="advanced-circuit", amount=5)]}}
            ),
        )

    def test_paid_increment_only(self):
        act = upgrade(self.ex, self.obs)
        validate_take_many(act)
        self.assertEqual(act["count"], 3)
        self.obs["inventory"]["advanced-circuit"] = 4
        self.assertEqual(upgrade(self.ex, self.obs)["count"], 1)
        self.belt["unit_number"] = 30
        self.assertIsNone(upgrade(self.ex, self.obs))
        self.obs["inventory"]["speed-module"] = 1
        act = upgrade(self.ex, self.obs)
        self.assertEqual(
            (act["type"], act["unit_number"], act["count"], act["inventory"]), ("insert", 7, 1, "mining_drill_modules")
        )
        self.pump["free_speed_slots"] = 0
        self.assertIsNone(upgrade(self.ex, self.obs))

    def test_no_repeat_or_wrong_target(self):
        self.assertIsNone(upgrade(self.ex, dict(self.obs, crafting_queue=[{"recipe": "speed-module"}])))
        self.assertIsNone(upgrade(self.ex, dict(self.obs, world_id="another")))
        self.pump["unit_number"] = 101
        self.assertIsNone(upgrade(self.ex, self.obs))

    def test_current_research_preserved(self):
        cat = NS(
            technologies={
                name: dict(ingredients=[dict(name="red")], prerequisites=pre)
                for name, pre in [("modules", []), ("speed-module", ["modules"])]
            }
        )
        plan = plan_queue(cat, self.obs, supplied_packs=["red"], size=3)
        self.assertEqual(plan, ["battery", "modules", "speed-module"])
        self.assertEqual(refinery_queue_action(self.obs, plan)["technologies"], plan[1:])
        self.assertIsNone(refinery_queue_action(dict(self.obs, research_queue=plan), plan))
        self.obs["entities"][-1]["status_name"] = "working"
        self.assertIsNone(refinery_queue_action(self.obs, plan))

    def test_later_blue_target_does_not_block_red_green_upgrades(self):
        from factorio_agent.handlers.research import research_step

        self.obs["enabled_recipes"] = {}
        self.ex.research_queue_plan = lambda obs, first: ["battery", "modules", "speed-module"]
        with patch("factorio_agent.handlers.research.shared_upkeep", return_value=(None, None)):
            act = research_step(self.ex, self.obs, {"technology": "lubricant"})
        self.assertEqual(act["technologies"], ["modules", "speed-module"])
