import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from factorio_agent import parallel_circuits as pc
from factorio_agent.advanced_circuits import _key
from factorio_agent.core.deterministic_builder import FactoryBuilder
from factorio_agent.transport import xy


class ParallelCircuits(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.builder = FactoryBuilder.__new__(FactoryBuilder)
        self.plan = pc.layout(1.5, -10.5)
        headers = [dict(e, unit_number=i) for i, e in enumerate(self.plan["interfaces"], 1)]
        self.red = dict(
            world_id="w",
            catalog_fingerprint="f",
            phase="verified",
            core=dict(
                layout_policy="dedicated-advanced-circuit-subcells-v2",
                red_machines=[{}] * 4,
                anchor=dict(x=1.5, y=-10.5),
            ),
            bindings={_key(e): e["unit_number"] for e in headers},
        )
        self.board = dict(blocks={pc.OWNER: dict(entities=headers)})
        self.obs = dict(
            world_id="w", entities=headers.copy(), tick=30, research="t", enabled_recipes={pc.MACHINE: True}
        )
        self.ex = SimpleNamespace(
            advanced_circuits=SimpleNamespace(state=self.red),
            blue=SimpleNamespace(state=dict(self.red)),
            site=Mock(),
            builder=Mock(),
            catalog=SimpleNamespace(fingerprint="f"),
            production_rows=Mock(root=self.root),
        )
        self.ex.production_rows._board.return_value = self.board
        self.ex.site.parallel_circuits.return_value = self.plan

    @patch.object(pc, "preflight", return_value=dict(ok=True, clear_obstacles=[]))
    def test_headers_and_outlet_are_shared_without_removal(self, check):
        plan = pc.prepare(None, self.builder, self.obs, self.red, self.board)
        self.assertEqual(plan["required_items"][pc.MACHINE], 2)
        cells = self.builder._occupied_by_plan(plan["entities"])
        self.assertEqual(len(cells), len(plan["entities"]) + 16)
        self.assertFalse(cells & {xy(e) for e in self.obs["entities"]})
        pair = plan["underground_pairs"][0]
        x, y = pair["output"]
        self.assertEqual((x, y + 1), xy(plan["interfaces"][0]))
        self.assertEqual(y - pair["input"][1], 5)
        self.board["blocks"]["other"] = dict(reserved_area=[[x - 1, y - 1], [x + 1, y + 1]])
        self.assertIsNone(pc.prepare(None, self.builder, self.obs, self.red, self.board))
        del self.board["blocks"]["other"]
        self.obs["entities"][0]["unit_number"] += 1
        self.assertIsNone(pc.prepare(None, self.builder, self.obs, self.red, self.board))
        check.assert_called_once()

    @patch("factorio_agent.gas_link_build.build", return_value=None)
    @patch.object(pc, "grow")
    def test_finish_collection_before_delivery_but_bound_failed_collection(self, grow, gas):
        from factorio_agent.parallel_science import expand

        self.ex.science_build_turn = 1
        take = dict(type="take_many", item="iron-plate")
        craft = dict(type="craft", recipe=pc.MACHINE)
        grow.side_effect = [take, take, dict(take, item="copper-plate"), craft]
        self.assertEqual(
            [(expand(self.ex, self.obs, feed_pipe=None) or {}).get("type") for _ in range(5)],
            ["take_many", "take_many", "take_many", "craft", None],
        )
        grow.side_effect = None
        grow.return_value = take
        self.ex.science_build_turn = 1
        for _ in range(5):
            self.assertEqual(expand(self.ex, self.obs, feed_pipe=None), take)
        self.assertIsNone(expand(self.ex, self.obs, feed_pipe=None))

    @patch.object(pc, "preflight", return_value=dict(ok=True, clear_obstacles=[]))
    def test_extra_wire_shares_copper_and_cable_tails_without_displacing_red(self, check):
        self.board["blocks"][pc.NAME] = self.plan
        wire = pc.wire_layout(**self.red["core"]["anchor"])
        for i, spec in enumerate(wire["interfaces"], 100):
            e = dict(spec, unit_number=i)
            self.board["blocks"][pc.OWNER]["entities"].append(e)
            self.obs["entities"].append(e)
            self.red["bindings"][_key(e)] = i
        plan = pc.prepare(None, self.builder, self.obs, self.red, self.board, wire=True)
        self.assertEqual(plan["required_items"][pc.MACHINE], 1)
        self.assertEqual(len(self.builder._occupied_by_plan(plan["entities"])), len(plan["entities"]) + 8)
        self.assertEqual([e["recipe"] for e in plan["entities"] if e.get("recipe")], ["copper-cable"])
        self.red["bindings"][_key(e)] += 1
        self.assertIsNone(pc.prepare(None, self.builder, self.obs, self.red, self.board, wire=True))

    @patch.object(pc, "preflight", return_value=dict(ok=True, clear_obstacles=[]))
    def test_tail_returns_over_north_row_only_with_verified_underground(self, check):
        anchor = self.red["core"]["anchor"]
        x, y = anchor.values()
        original = self.board["blocks"][pc.OWNER]["entities"]
        for i, spec in enumerate(pc.tail_layout(**anchor)["interfaces"], 100):
            belt = dict(spec, unit_number=i)
            original.append(belt)
            self.obs["entities"].append(belt)
            self.red["bindings"][_key(belt)] = i
        original.append(pc.entity("transport-belt", x + 27, y + 12, 0))
        self.board["blocks"][pc.NAME] = dict(self.plan, clearance_world_id="w")
        installed = [dict(q, unit_number=i) for i, q in enumerate(self.plan["entities"], 200)]
        self.obs["entities"].extend(installed)
        state = dict(
            world_id="w",
            catalog_fingerprint="f",
            verified_tick=20,
            bindings={_key(q): q["unit_number"] for q in installed},
        )
        (self.root / "parallel-circuits.json").write_text(json.dumps(state))
        plan = pc.prepare(None, self.builder, self.obs, self.red, self.board, tail=True)
        self.assertTrue(plan["shared_return"])
        self.assertEqual(len(self.builder._occupied_by_plan(plan["entities"])), len(plan["entities"]) + 8)
        self.assertEqual(xy(plan["entities"][-1]), (x + 18, y + 4))
        self.ex.site.parallel_circuits.return_value = plan
        self.ex.builder.ensure_plan.return_value = dict(type="build")
        self.assertIsNone(pc.grow(self.ex, self.obs, tail=True))
        self.assertNotIn(pc.TAIL, self.board["blocks"])
        a, b = [e for e in installed if e["name"] == "underground-belt"]
        a.update(underground_pair_verified=True, underground_neighbour=b)
        b["underground_pair_verified"] = True
        self.obs["tick"] += 200
        self.assertEqual(pc.grow(self.ex, self.obs, tail=True)["type"], "build")
        self.assertIn(pc.TAIL, self.board["blocks"])
        installed[0]["unit_number"] += 1000
        self.obs["tick"] += 200
        self.assertIsNone(pc.grow(self.ex, self.obs, tail=True))
        self.ex.builder.ensure_plan.assert_called_once()

    @patch.object(pc, "preflight", return_value=dict(ok=True, clear_obstacles=[]))
    def test_tail_extends_live_mixed_lane_and_stops_on_replaced_output(self, check):
        tail = pc.tail_layout(**self.red["core"]["anchor"])
        for i, spec in enumerate(tail["interfaces"], 100):
            e = dict(spec, unit_number=i)
            self.board["blocks"][pc.OWNER]["entities"].append(e)
            self.obs["entities"].append(e)
            self.red["bindings"][_key(e)] = i
        self.board["blocks"][pc.NAME] = self.plan
        plan = pc.prepare(None, self.builder, self.obs, self.red, self.board, tail=True)
        self.assertEqual(plan["required_items"][pc.MACHINE], 1)
        self.assertEqual(len(self.builder._occupied_by_plan(plan["entities"])), len(plan["entities"]) + 8)
        self.assertEqual(plan["layout_policy"], pc.TAIL)
        self.assertEqual(xy(plan["entities"][-1]), (xy(e)[0], xy(e)[1] - 1))
        e["unit_number"] += 1
        self.assertIsNone(pc.prepare(None, self.builder, self.obs, self.red, self.board, tail=True))

    @patch("factorio_agent.rocket_feed.launch_verified", return_value=True)
    @patch("factorio_agent.circuit_split._commissioned_feed")
    def test_only_stock_at_published_processor_output_releases_science_circuits(self, feed, launch):
        from factorio_agent.production_science import _processor_surplus
        from factorio_agent.production_rows import BLOCK_PREFIX
        from factorio_agent.circuit_split import processor_crafts_to_reserve
        from factorio_agent.construction_supply import validate_take_many

        green = "electronic-circuit"
        output = dict(name="steel-chest", position=dict(x=3.5, y=4.5), item="processing-unit", direction="output")
        chest = dict(output, unit_number=17, inventory={"processing-unit": 300})
        belts = [
            dict(pc.entity("transport-belt", i + 40.5, 1.5, 4), unit_number=100 + i, belt_inventory={green: 8})
            for i in range(6)
        ]
        plan = dict(entities=belts, ports=[output])
        state = dict(plan=plan, line=dict(output=output))
        feed.return_value = (state, {})
        self.board["blocks"][BLOCK_PREFIX + "processing-unit"] = plan
        self.obs.update(research="research-speed-6", entities=[chest, *belts])
        action = _processor_surplus(self.ex, self.obs, green=True)
        validate_take_many(action)
        self.assertEqual(action["count"], 28)
        chest["inventory"]["processing-unit"] = 5
        self.assertEqual(processor_crafts_to_reserve(state, self.obs), 5)
        self.assertIsNone(_processor_surplus(self.ex, self.obs, green=True))
        chest["inventory"]["processing-unit"] = 300
        self.obs["research"] = "rocket-silo"
        self.assertEqual(processor_crafts_to_reserve(state, self.obs), 10)
        self.obs["research"] = "research-speed-5"
        chest["position"] = dict(x=5.5, y=4.5)
        self.assertEqual(processor_crafts_to_reserve(state, self.obs), 10)
        chest["position"] = output["position"]
        plan["ports"] = []
        self.assertEqual(processor_crafts_to_reserve(state, self.obs), 10)

    @patch("factorio_agent.rocket_feed.launch_verified", return_value=True)
    @patch("factorio_agent.circuit_split._commissioned_feed")
    def test_green_buffer_and_bound_target(self, feed, launch):
        from factorio_agent.production_rows import BLOCK_PREFIX
        from factorio_agent.construction_supply import validate_take_many

        green = "electronic-circuit"
        belts = [
            dict(pc.entity("transport-belt", i + 40.5, 1.5, 4), unit_number=i + 100, belt_inventory={green: 8})
            for i in range(29)
        ]
        plan = dict(entities=belts)
        feed.return_value = (dict(plan=plan), {})
        blocks = self.board["blocks"]
        blocks[BLOCK_PREFIX + "processing-unit"] = plan
        blocks[pc.NAME] = dict(self.plan, clearance_world_id="w")
        machine = next(e for e in self.plan["entities"] if e.get("recipe") == pc.RED)
        live = dict(
            machine, unit_number=90, electric_network_connected=True, inventory={"copper-cable": 4, "plastic-bar": 2}
        )
        self.obs.update(inventory={}, entities=[live] + belts)
        (self.root / "parallel-circuits.json").write_text(json.dumps(dict(self.red, bindings={_key(live): 90})))
        take = pc.feed_green(self.ex, self.obs)
        validate_take_many(take)
        self.assertEqual(take["count"], 30)
        self.obs["entities"].pop()
        self.assertIsNone(pc.feed_green(self.ex, self.obs))

        def refill():
            return dict(type="insert", item="iron-plate")

        self.assertEqual(pc.feed_green(self.ex, self.obs, replenish=refill)["item"], "iron-plate")
        self.obs["inventory"][green] = 30
        self.ex.game = SimpleNamespace(backend="assisted")
        self.assertEqual(pc.feed_green(self.ex, self.obs, replenish=refill)["count"], 20)
        second = next(e for e in self.plan["entities"] if e.get("recipe") == pc.RED and e != machine)
        other = dict(live, position=second["position"], unit_number=89)
        self.obs["entities"].append(other)
        self.assertEqual(pc.feed_green(self.ex, self.obs, replenish=refill)["count"], 20)
        bindings = {_key(live): 90, _key(other): 89}
        (self.root / "parallel-circuits.json").write_text(json.dumps(dict(self.red, bindings=bindings)))
        from factorio_agent.production_science import _restart_red_inputs

        stalled = dict(self.obs, research="research-speed-6", inventory={green: 14})
        self.ex.reserve_mine_iron = True
        live["status_name"] = other["status_name"] = "item_ingredient_shortage"
        self.assertIsNone(_restart_red_inputs(self.ex, stalled))
        stalled["entities"].append(belts[-1])
        other["inventory"] = {}
        self.assertIsNone(_restart_red_inputs(self.ex, stalled))
        other["inventory"] = live["inventory"]
        pickup = _restart_red_inputs(self.ex, stalled)
        validate_take_many(pickup)
        self.assertEqual(pickup["count"], 26)
        stalled["inventory"][green] += pickup["count"]
        self.assertEqual(len(_restart_red_inputs(self.ex, stalled)["moves"]), 2)
        stalled["entities"].pop()
        action = pc.feed_green(self.ex, self.obs, replenish=refill)
        self.assertEqual(action["type"], "science_round")
        self.assertEqual(
            [(m["unit_number"], m["item"], m["count"]) for m in action["moves"]], [(89, green, 10), (90, green, 10)]
        )
        self.obs["inventory"][green] = 19
        self.assertEqual(pc.feed_green(self.ex, self.obs, replenish=refill)["count"], 19)
        self.obs["inventory"][green] = 30
        self.obs["entities"].pop()
        live["inventory"][green] = 4
        self.assertIsNone(pc.feed_green(self.ex, self.obs))
        self.assertEqual(pc.feed_green(self.ex, self.obs, replenish=refill)["count"], 20)
        live["inventory"][green] = 6
        self.assertIsNone(pc.feed_green(self.ex, self.obs, replenish=refill))
        live["inventory"][green] = 1
        self.obs["inventory"][green] = 10
        self.assertEqual(pc.feed_green(self.ex, self.obs)["unit_number"], 90)
        live["unit_number"] = 91
        self.assertIsNone(pc.feed_green(self.ex, self.obs))
        self.assertIsNone(pc.feed_green(self.ex, self.obs, replenish=refill))

    def test_processor_reserves_follow_only_installed_modules_on_this_row(self):
        from factorio_agent.circuit_split import UNIT, _target, processor_crafts_to_reserve, processor_rate

        specs = [pc.entity("assembling-machine-2", x, 1.5, recipe=UNIT) for x in (1.5, 5.5)]
        main = dict(count=2, entities=specs, rated_per_minute=9)
        belt = pc.entity("transport-belt", 0.5, 4.5)
        state = dict(world_id="w", line=dict(main=main), plan=dict(entities=[belt]))
        first, second = [dict(e, unit_number=i, inventory={"speed-module": 2}) for i, e in enumerate(specs, 1)]
        stock = dict(belt, belt_inventory={"electronic-circuit": 520, "advanced-circuit": 52})
        obs = dict(world_id="w", entities=[first, second, stock], research="rocket-silo")
        self.assertEqual(processor_rate(state, obs), 12.6)
        self.assertEqual(processor_crafts_to_reserve(state, obs), 13)
        self.assertEqual(_target(state, obs, dict(serve="after")), "balanced")
        self.assertEqual(processor_rate(state, dict(obs, world_id="other")), 9)
        for change in (dict(recipe="engine-unit"), dict(unit_number=None), dict(position=dict(x=15.5, y=1.5))):
            with patch.dict(second, change):
                self.assertEqual(processor_rate(state, obs), 10.8)
        first["inventory"].clear()
        second["inventory"].clear()
        self.assertEqual(processor_rate(state, obs), 9)
        self.assertEqual(_target(state, obs, dict(serve="after")), "after")

    @patch("factorio_agent.circuit_split._commissioned_feed")
    def test_first_launch_surplus_protects_two_minutes_and_missing_motors(self, feed):
        from factorio_agent.construction_supply import validate_take_many
        from factorio_agent.production_rows import BLOCK_PREFIX

        green, pu, motor = "electronic-circuit", "processing-unit", "electric-engine-unit"
        rows = self.ex.production_rows
        rows.catalog = SimpleNamespace(
            fingerprint="f",
            recipes={
                recipe: dict(ingredients=[dict(name=name, amount=amount)])
                for recipe, name, amount in (("rocket-silo", motor, 200), (motor, green, 2), (pu, green, 20))
            },
        )
        output = dict(name="steel-chest", item=motor, direction="output", position=dict(x=15.5, y=5.5))
        chest = dict(output, unit_number=77, inventory={motor: 188})
        stock = dict(self.red, plan=dict(ports=[output]), line=dict(output=output))
        rows.state.return_value = stock
        belts = [
            dict(pc.entity("transport-belt", i + 40.5, 1.5, 4), unit_number=i + 100, belt_inventory={green: 8})
            for i in range(50)
        ]
        plan = dict(entities=belts)
        processor = dict(phase="verified", bar_set=True, plan=plan, line=dict(main=dict(rated_per_minute=9)))
        feed.return_value = (processor, {})
        self.board["blocks"].update(
            {
                BLOCK_PREFIX + pu: plan,
                BLOCK_PREFIX + motor: stock["plan"],
                pc.NAME: dict(self.plan, clearance_world_id="w"),
            }
        )
        machine = next(e for e in self.plan["entities"] if e.get("recipe") == pc.RED)
        target = dict(
            machine, unit_number=90, electric_network_connected=True, inventory={"plastic-bar": 2, "copper-cable": 4}
        )
        (self.root / "parallel-circuits.json").write_text(json.dumps(dict(self.red, bindings={_key(target): 90})))
        self.obs.update(
            research="rocket-silo", launch=dict(rockets_launched=0), inventory={}, entities=[chest, target, *belts]
        )

        def step():
            return pc.feed_green(self.ex, self.obs, silo=True)

        action = step()
        validate_take_many(action)
        self.assertEqual(action["count"], 16)
        specs = [pc.entity("assembling-machine-2", x, 1.5, recipe=pu) for x in (3.5, 7.5)]
        processor.update(world_id=self.obs["world_id"])
        processor["line"]["main"].update(count=2, entities=specs)
        self.obs["entities"].extend(
            dict(e, unit_number=i, inventory={"speed-module": 2}) for i, e in enumerate(specs, 301)
        )
        self.assertIsNone(step())
        del self.obs["entities"][-2:]
        chest["inventory"][motor] = 184
        self.assertIsNone(step())
        self.obs["inventory"][green] = 16
        self.assertEqual(step()["count"], 16)
        chest["inventory"][motor] = 179
        self.assertIsNone(step())
        chest["inventory"][motor] = 200
        stock["world_id"] = "foreign"
        self.assertIsNone(step())
        stock["world_id"] = "w"
        self.obs["launch"]["rockets_launched"] = 1
        self.assertIsNone(step())

    def test_processor_construction_shares_only_backed_up_green_above_first_craft(self):
        from factorio_agent.electric_engine_supply import science_circuits
        from factorio_agent.construction_supply import validate_take_many

        green, pu = "electronic-circuit", "processing-unit"
        key = green + "__belt"
        source = "production_row_" + key
        machine = next(e for e in self.plan["entities"] if e.get("recipe") == pc.RED)
        target = dict(
            machine, unit_number=90, electric_network_connected=True, inventory={"copper-cable": 4, "plastic-bar": 2}
        )
        (self.root / "parallel-circuits.json").write_text(json.dumps(dict(self.red, bindings={_key(target): 90})))
        belts = [
            dict(pc.entity("transport-belt", 40.5 + i, 1.5, 4), unit_number=100 + i, belt_inventory={green: 8})
            for i in range(6)
        ]
        supplier = dict(
            pc.entity("assembling-machine-1", 40.5, 5.5),
            recipe=green,
            unit_number=99,
            electric_network_connected=True,
            status_name="full_output",
        )
        output = dict(position=belts[-1]["position"], item=green)
        line = dict(entities=[supplier, *belts], output=output)
        row = dict(self.red, key=key, plan=dict(entities=line["entities"], ports=[output]), line=line)
        processor = dict(
            self.red,
            key=pu,
            phase="build",
            plan=dict(entities=[]),
            sources=[dict(item=green, block=source, kind="board_port")],
        )
        rows = self.ex.production_rows
        rows.state.side_effect = {key: row, pu: processor}.get
        rows.catalog = SimpleNamespace(fingerprint="f", recipes={pu: dict(ingredients=[dict(name=green, amount=20)])})
        rows.game.backend = "assisted"
        self.board["blocks"].update(
            {
                source: row["plan"],
                "production_row_" + pu: processor["plan"],
                pc.NAME: dict(self.plan, clearance_world_id="w"),
            }
        )
        self.obs.update(research="rocket-silo", inventory={}, entities=[supplier, target, *belts])

        def step():
            return science_circuits(self.ex, self.obs)

        action = step()
        validate_take_many(action)
        self.assertEqual(action["count"], 28)
        supplier["status_name"] = "working"
        self.assertIsNone(step())
        supplier["status_name"] = "full_output"
        self.obs["inventory"][green] = 28
        self.assertEqual(step()["unit_number"], 90)
        self.obs["entities"] = [supplier, target, *belts[:2]]
        self.assertIsNone(step())
        self.obs["entities"].extend(belts[2:])
        processor["world_id"] = "other"
        self.assertIsNone(step())
        processor["world_id"] = "w"
        self.board["blocks"].pop(source)
        self.assertIsNone(step())

    def test_restart_and_proof_require_both_outputs_and_live_pair(self):
        self.ex.builder.ensure_plan.return_value = dict(type="build")
        self.assertEqual(pc.grow(self.ex, self.obs)["type"], "build")
        self.assertEqual(json.loads((self.root / "pcb-board.json").read_text())["blocks"][pc.NAME], self.plan)
        self.ex.builder.ensure_plan.return_value = dict(status="succeeded")
        live = [
            dict(e, unit_number=i, products_finished=1, electric_network_connected=True)
            for i, e in enumerate(self.plan["entities"], 10)
        ]
        self.obs["entities"].extend(live)
        path = self.root / "parallel-circuits.json"

        def step():
            self.obs["tick"] += 370
            pc.grow(self.ex, self.obs)
            return json.loads(path.read_text()).get("verified_tick")

        self.assertIsNone(step())
        a, b = [e for e in live if e["name"] == "underground-belt"]
        a.update(underground_pair_verified=True, underground_neighbour=b)
        b["underground_pair_verified"] = True
        machine = next(e for e in live if e["name"] == pc.MACHINE)
        machine["products_finished"] = 0
        self.assertIsNone(step())
        machine["products_finished"] = 1
        self.assertEqual(step(), self.obs["tick"])
        self.assertEqual(self.ex.site.parallel_circuits.call_count, 2)
        self.assertTrue(self.ex.site.parallel_circuits.call_args.kwargs["wire"])
        self.ex.builder.ensure_plan.reset_mock()
        machine["unit_number"] += 200
        self.obs["tick"] += 4000
        pc.grow(self.ex, self.obs)
        self.ex.builder.ensure_plan.assert_not_called()
