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

    def test_science_upgrade_requires_live_commissioned_machine_and_paid_stock(self):
        from pathlib import Path
        from factorio_agent.science_speed import accelerate

        machine = dict(
            self.pump, name="assembling-machine-2", recipe="advanced-circuit", electric_network_connected=True
        )
        self.obs.update(tick=1000, entities=[self.belt, machine])
        self.ex.production_rows = NS(root=Path("."))
        state = dict(self.ex.blue.state, verified_tick=100, bindings={"assembling-machine-2:1.5:2.5": 7})
        with patch("factorio_agent.science_speed._read", return_value=state):
            validate_take_many(accelerate(self.ex, self.obs))
            self.obs["inventory"]["speed-module"] = 1
            self.assertIsNone(accelerate(self.ex, self.obs))
            self.obs["tick"] += 180
            act = accelerate(self.ex, self.obs)
            self.assertEqual(
                (act["inventory"], act["expected_recipe"], act["unit_number"], act["count"]),
                ("crafter_modules", "advanced-circuit", 7, 1),
            )
            for change in (
                dict(unit_number=8),
                dict(free_speed_slots=0),
                dict(status_name="full_output"),
                dict(recipe="iron-gear-wheel"),
                dict(electric_network_connected=False),
            ):
                self.obs["tick"] += 180
                self.obs["entities"] = [dict(machine, **change)]
                self.assertIsNone(accelerate(self.ex, self.obs))
            self.obs["entities"] = [machine]
            state["world_id"] = "old"
            self.obs["tick"] += 180
            self.assertIsNone(accelerate(self.ex, self.obs))

    def test_no_repeat_or_wrong_target(self):
        self.assertIsNone(upgrade(self.ex, dict(self.obs, crafting_queue=[{"recipe": "speed-module"}])))
        self.assertIsNone(upgrade(self.ex, dict(self.obs, world_id="another")))
        self.pump["unit_number"] = 101
        self.assertIsNone(upgrade(self.ex, self.obs))

    def test_refine_buffered_crude_when_plastic_waits_for_gas(self):
        self.pump["free_speed_slots"] = 0
        machine = dict(
            name="oil-refinery",
            recipe="basic-oil-processing",
            position=dict(x=1.5, y=2.5),
            unit_number=20,
            free_speed_slots=3,
            status_name="working",
            fluids={"crude-oil": 400},
        )
        self.obs["entities"].append(machine)
        self.ex.petroleum = NS(state=dict(self.ex.blue.state, bindings={"oil-refinery:1.5:2.5": 20}))
        self.obs["inventory"]["speed-module"] = 1
        act = upgrade(self.ex, self.obs)
        self.assertEqual((act["inventory"], act["unit_number"]), ("crafter_modules", 20))
        machine["fluids"]["crude-oil"] = 30
        self.assertIsNone(upgrade(self.ex, self.obs))

    def test_follow_moving_red_circuits_only_on_bound_belts(self):
        self.belt["direction"] = 4
        for i in (1, 2):
            self.obs["entities"].append(
                dict(self.belt, position=dict(x=5.5 + i, y=6.5), unit_number=8 + i, belt_inventory={})
            )
        self.ex.blue.state["bindings"]["transport-belt:6.5:6.5"] = 9
        act = upgrade(self.ex, self.obs)
        validate_take_many(act)
        self.assertEqual([s["unit_number"] for s in act["sources"]], [8, 9])
        self.assertEqual(act["count"], 3)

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
