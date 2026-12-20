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

    def test_fuel_wait_buys_only_for_the_bound_crude_starved_advanced_line(self):
        from factorio_agent.oil_speed import fuel_upgrade

        state = dict(self.ex.oil_gathering.state, source_key="advanced-crude")
        self.ex._oil_source = lambda key: NS(state=state if key == "advanced-crude" else {})
        wait = dict(status="waiting", evidence=dict(item="rocket-fuel"))
        fuel = dict(recipe="solid-fuel-from-petroleum-gas", status_name="fluid_ingredient_shortage")
        plant = dict(recipe="advanced-oil-processing", status_name="fluid_ingredient_shortage", fluids={"water": 50})
        self.obs["entities"] = [self.pump, self.belt, fuel, plant]
        validate_take_many(fuel_upgrade(self.ex, self.obs, wait))
        self.obs["inventory"]["speed-module"] = 1
        action = fuel_upgrade(self.ex, self.obs, wait)
        self.assertEqual((action["type"], action["unit_number"], action["count"]), ("insert", 7, 1))
        self.assertIsNone(fuel_upgrade(self.ex, self.obs, dict(wait, status="blocked")))
        self.assertIsNone(fuel_upgrade(self.ex, self.obs, dict(wait, evidence=dict(item="processing-unit"))))
        for row, changes in (
            (fuel, dict(status_name="working")),
            (plant, dict(fluids={"water": 49})),
            (plant, dict(fluids={"water": 50, "crude-oil": 100})),
            (state, dict(world_id="other")),
            (state, dict(source_key="crude-oil")),
            (self.pump, dict(unit_number=8)),
            (self.pump, dict(free_speed_slots=0)),
        ):
            before = row.copy()
            row.update(changes)
            self.assertIsNone(fuel_upgrade(self.ex, self.obs, wait))
            row.update(before)

    def test_refine_faster_only_with_gas_shortage_and_two_input_batches(self):
        from factorio_agent.oil_speed import fuel_upgrade

        wait = dict(status="waiting", evidence=dict(item="rocket-fuel"))
        spec = dict(name="oil-refinery", recipe="advanced-oil-processing", position=self.pump["position"], direction=0)
        machine = dict(
            spec,
            unit_number=9,
            electric_network_connected=True,
            free_speed_slots=3,
            fluids={"water": 100, "crude-oil": 200},
            status_name="working",
        )
        solid = dict(recipe="solid-fuel-from-petroleum-gas", status_name="fluid_ingredient_shortage")
        self.obs["entities"] = [machine, self.belt, solid]
        plan = dict(entities=[spec])
        state = dict(self.ex.blue.state, plan=plan, bindings={"oil-refinery:1.5:2.5": 9})
        self.ex._advanced_petroleum = lambda: NS(state=state)
        blocks = dict(advanced_petroleum=plan)
        self.ex.production_rows = NS(_board=lambda obs: dict(blocks=blocks))
        validate_take_many(fuel_upgrade(self.ex, self.obs, wait))
        self.obs["inventory"]["speed-module"] = 1
        action = fuel_upgrade(self.ex, self.obs, wait)
        self.assertEqual((action["unit_number"], action["expected_recipe"]), (9, spec["recipe"]))
        for row, changes in (
            (solid, dict(status_name="working")),
            (machine, dict(unit_number=10)),
            (machine["fluids"], {"crude-oil": 199}),
            (machine["fluids"], {"water": 99}),
            (state, dict(world_id="other")),
            (blocks, dict(advanced_petroleum={})),
        ):
            with patch.dict(row, changes), patch("factorio_agent.parallel_oil.grow_fuel", return_value=None):
                self.assertIsNone(fuel_upgrade(self.ex, self.obs, wait))

    def test_fuel_machines_require_verified_plan_next_batch_and_power(self):
        from factorio_agent.oil_speed import fuel_upgrade

        wait = dict(status="waiting", evidence=dict(item="rocket-fuel"))
        self.obs["inventory"]["speed-module"] = 1
        for key, name, recipe, fluid, amount in (
            ("solid-fuel__belt", "chemical-plant", "solid-fuel-from-petroleum-gas", "petroleum-gas", 20),
            ("rocket-fuel", "assembling-machine-2", "rocket-fuel", "light-oil", 10),
        ):
            spec = dict(name=name, recipe=recipe, direction=0, position=dict(x=4.5, y=2.5))
            machine = dict(
                spec,
                status_name="working",
                unit_number=44,
                free_speed_slots=2,
                electric_network_connected=True,
                fluids={fluid: amount},
                inventory={"solid-fuel": 10},
            )
            self.obs["entities"] = [machine]
            plan = {"entities": [spec]}
            state = dict(phase="verified", world_id="w", catalog_fingerprint="c", plan=plan)
            blocks = {"production_row_" + key: plan}
            self.ex.production_rows = NS(
                state=lambda k: state if k == key else {}, _board=lambda _: dict(blocks=blocks)
            )
            action = fuel_upgrade(self.ex, self.obs, wait)
            self.assertEqual((action["unit_number"], action["expected_recipe"], action["count"]), (44, recipe, 1))
            machine["fluids"][fluid] -= 1
            self.assertIsNone(fuel_upgrade(self.ex, self.obs, wait))
            machine["fluids"][fluid] += 1
            if recipe == "rocket-fuel":
                machine["inventory"]["solid-fuel"] = 9
                self.assertIsNone(fuel_upgrade(self.ex, self.obs, wait))
                machine["inventory"]["solid-fuel"] = 10
            for field, value in (("direction", 4), ("free_speed_slots", 0), ("electric_network_connected", False)):
                old = machine[field]
                machine[field] = value
                self.assertIsNone(fuel_upgrade(self.ex, self.obs, wait))
                machine[field] = old
            self.obs["entities"].append(dict(status_name="low_power"))
            self.assertIsNone(fuel_upgrade(self.ex, self.obs, wait))
            self.obs["entities"].pop()
            blocks.clear()
            self.assertIsNone(fuel_upgrade(self.ex, self.obs, wait))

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

    def test_late_circuit_upgrade_uses_bound_tail_without_spending_on_engines(self):
        from pathlib import Path
        from factorio_agent.science_speed import accelerate

        m = dict(self.pump, name="assembling-machine-2", recipe="engine-unit", electric_network_connected=True)
        self.ex.production_rows = NS(root=Path("."))
        self.obs.update(tick=1000, research="research-speed-5", entities=[m], inventory={"speed-module": 1})
        state = dict(self.ex.blue.state, verified_tick=300, bindings={"assembling-machine-2:1.5:2.5": 7})
        with patch(
            "factorio_agent.science_speed._read", side_effect=lambda p: {} if p.stem == "parallel-circuits" else state
        ):
            self.assertIsNone(accelerate(self.ex, self.obs, circuits_only=True))
            self.obs["tick"] += 180
            m["recipe"] = "advanced-circuit"
            action = accelerate(self.ex, self.obs, circuits_only=True)
            self.assertEqual((action["inventory"], action["unit_number"]), ("crafter_modules", 7))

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

    def test_speed_module_targets_only_live_verified_extension(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import Mock
        from factorio_agent.core.deterministic_state import _atomic_json
        from factorio_agent.parallel_oil import NAME

        self.pump["free_speed_slots"] = 0
        extension = dict(self.pump, position=dict(x=6.5, y=3.5), unit_number=21, free_speed_slots=2)
        pipe = dict(name="pipe", position=dict(x=3.5, y=3.5), unit_number=22)
        anchor = dict(name="pipe", position=dict(x=2.5, y=3.5), unit_number=23)
        self.obs["entities"].extend([extension, pipe, anchor])
        plan = dict(entities=[pipe, dict(extension)])
        state = dict(
            world_id="w",
            catalog_fingerprint="c",
            complete=True,
            plan=plan,
            taps=[dict(pipe=anchor["position"], unit=23)],
            bindings={"pumpjack:6.5:3.5": 21, "pipe:3.5:3.5": 22},
        )
        with TemporaryDirectory() as td:
            path = Path(td) / "parallel-oil.json"
            _atomic_json(path, state)
            self.ex.production_rows = NS(root=Path(td), _board=lambda obs: dict(blocks={NAME: plan}))
            self.ex.game = Mock()
            self.ex.game.query.return_value = dict(ok=True)
            validate_take_many(upgrade(self.ex, self.obs))
            self.obs["inventory"]["speed-module"] = 1
            action = upgrade(self.ex, self.obs)
            self.assertEqual(
                (action["unit_number"], action["count"], action["inventory"]), (21, 1, "mining_drill_modules")
            )
            from factorio_agent.parallel_oil import FUEL
            from factorio_agent.oil_speed import fuel_upgrade

            fuel_path = Path(td) / "fuel-oil.json"
            self.ex.production_rows._board = lambda obs: dict(blocks={NAME: plan, FUEL: plan})
            solid = dict(recipe="solid-fuel-from-petroleum-gas", status_name="working", fluids={"petroleum-gas": 8})
            crude = dict(
                recipe="advanced-oil-processing", status_name="working", fluids={"water": 200, "crude-oil": 80}
            )
            self.obs["entities"].extend([solid, crude])
            wait = dict(status="waiting", evidence=dict(item="rocket-fuel"))
            _atomic_json(fuel_path, state)
            self.assertIsNone(fuel_upgrade(self.ex, self.obs, wait))
            fuel = dict(state, taps=[dict(state["taps"][0], owner="oil_gathering_advanced_crude")])
            _atomic_json(fuel_path, fuel)
            self.assertEqual(fuel_upgrade(self.ex, self.obs, wait)["unit_number"], 21)
            solid["fluids"]["petroleum-gas"] = 20
            self.assertIsNone(fuel_upgrade(self.ex, self.obs, wait))
            solid["fluids"]["petroleum-gas"] = 9
            crude["fluids"]["crude-oil"] = 100
            self.assertIsNone(fuel_upgrade(self.ex, self.obs, wait))
            crude["fluids"]["crude-oil"] = 90
            self.ex.game.query.return_value = dict(ok=False)
            self.assertIsNone(fuel_upgrade(self.ex, self.obs, wait))
            self.assertIsNone(upgrade(self.ex, self.obs))
            self.ex.game.query.return_value = dict(ok=True)
            anchor["unit_number"] = 24
            self.assertIsNone(upgrade(self.ex, self.obs))
            anchor["unit_number"] = 23
            extension["unit_number"] = 28
            self.assertIsNone(upgrade(self.ex, self.obs))
            extension["unit_number"] = 21
            for changed in (dict(world_id="another"), dict(complete=False)):
                _atomic_json(path, dict(state, **changed))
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

    def test_track_batch_leaves_room_for_empty_downstream_tiles(self):
        from factorio_agent.oil_speed import collect_red

        belts = [
            dict(
                self.belt,
                direction=4,
                unit_number=i + 1,
                position=dict(x=i + 0.5, y=0.5),
                belt_inventory={"advanced-circuit": 1} if i < 16 else {},
            )
            for i in range(30)
        ]
        blue = dict(bindings={f"transport-belt:{i + 0.5}:0.5": i + 1 for i in range(30)})
        self.obs["entities"] = belts
        belts[25]["belt_inventory"] = {"engine-unit": 1}
        act = collect_red(self.obs, blue, 30, track_batch=True)
        validate_take_many(act)
        self.assertEqual((act["count"], len(act["sources"])), (16, 25))
        self.assertEqual(len(collect_red(self.obs, blue, 30)["sources"]), 16)
        belts[18]["unit_number"] = 300
        self.assertEqual(len(collect_red(self.obs, blue, 30, track_batch=True)["sources"]), 18)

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
