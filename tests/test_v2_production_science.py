import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from factorio_agent import production_science as ps
from factorio_agent.core.deterministic_state import _atomic_json
from factorio_agent.jobs import RESEARCH_CAPABILITIES


class ProductionScienceTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.ex = NS(
            builder=Mock(),
            game=Mock(backend="assisted"),
            production_rows=NS(root=Path(root.name), _board=lambda o: {"blocks": {}}),
            catalog=NS(fingerprint="fp"),
            site=Mock(),
        )
        self.obs = dict(
            world_id="w", tick=85, entities=[], inventory={}, enabled_recipes={n: True for n in (*ps.BANK, ps.MACHINE)}
        )
        self.m = dict(
            name=ps.MACHINE,
            position=dict(x=1.5, y=0.5),
            unit_number=7,
            recipe=ps.PACK,
            inventory={},
            output_inventory={ps.PACK: 6},
        )
        self.path = self.ex.production_rows.root / "production-science.json"

    @patch.object(ps, "service_bank")
    def test_commissioned_bank_services_new_coverage_then_resumes_science(self, service):
        plan = dict(entities=[])
        self.ex.production_rows._board = lambda o: {"blocks": {ps.OWNER: plan}}
        state = dict(world_id="w", catalog_fingerprint="fp", tick=80, plan=plan, bindings={})
        self.ex.radar_auto_enabled = True
        build = dict(type="build_many")
        background = self.ex._continue_background_construction = Mock(side_effect=[build, dict(status="waiting")])
        _atomic_json(self.path, state)
        self.assertIs(ps.step(self.ex, self.obs), service.return_value)
        background.assert_not_called()
        _atomic_json(self.path, dict(state, verified_tick=81))
        self.assertEqual(ps.step(self.ex, self.obs), build)
        for _ in range(ps.SCIENCE_COURIER_BATCH):
            self.assertIs(ps.step(self.ex, self.obs), service.return_value)
        background.assert_called_once_with(self.obs, ps.OWNER)
        self.assertIs(ps.step(self.ex, self.obs), service.return_value)
        self.assertEqual(background.call_count, 2)
        self.assertEqual(service.call_count, 2 + ps.SCIENCE_COURIER_BATCH)

    def test_survey_accepts_only_enabled_speed_chain(self):
        try:
            from lupa import LuaRuntime
        except ImportError:
            self.skipTest("requires Lua")
        lua = LuaRuntime()
        lua.execute("""
function success(t)t.ok=true return t end
function failure(r)return {ok=false,reason=r} end
local function tech(n,prerequisites)
 return {name=n,prerequisites=prerequisites,enabled=true,researched=false}
end
three=tech("research-speed-3",{})
four=tech("research-speed-4",{three})
purple=tech("production-science-pack",{})
five=tech("research-speed-5",{four,purple})
game={tick=1}
f={technologies={["research-speed-5"]=five},get_item_production_statistics=function()
 return {get_output_count=function(n)return 17 end} end}
""")
        self.assertFalse(lua.execute(ps.SURVEY).ok)
        lua.execute("purple.researched=true")
        survey = lua.execute(ps.SURVEY)
        self.assertEqual(list(survey.pending.values()), ["research-speed-3", "research-speed-4"])
        self.assertEqual(survey.consumed, 17)
        lua.execute("three.enabled=false")
        self.assertFalse(lua.execute(ps.SURVEY).ok)

    def test_queue_missing_speed_before_construction_and_build_while_it_runs(self):
        earlier = "research-speed-4"
        self.ex.game.query.return_value = dict(ok=True, done=False, pending=[earlier], consumed=0)
        self.assertEqual(ps.step(self.ex, self.obs)["technologies"], [earlier])
        self.assertFalse(self.path.exists())
        self.ex.site.production_science.assert_not_called()
        self.obs["research"] = earlier
        self.ex.site.production_science.return_value = dict(ok=True, entities=[], interface_units={})
        self.ex.builder.ensure_plan.return_value = dict(type="build")
        self.assertEqual(ps.step(self.ex, self.obs)["type"], "build")
        self.assertTrue(self.path.exists())

    @patch.object(ps, "feed", return_value={"status": "waiting"})
    @patch.object(ps, "proof", return_value=None)
    @patch.object(ps, "_labs", return_value=[{}])
    @patch("factorio_agent.science_steel.support", return_value={"type": "build"})
    def test_verified_row_keeps_feeding_until_speed_prerequisite_finishes(self, steel, labs, proof, feed):
        earlier = "research-speed-4"
        self.ex.game.query.return_value = dict(ok=True, done=False, pending=[earlier])

        def step():
            return ps.operate(self.ex, self.obs, dict(verified_tick=80), {}, [])

        self.assertEqual(step()["technologies"], [earlier])
        steel.assert_not_called()
        self.obs["research"] = "research-speed-3"
        self.obs["research_queue"] = ["research-speed-3", earlier]
        self.assertEqual(step(), feed.return_value)
        steel.assert_not_called()
        self.obs.pop("research_queue")
        self.obs["research"] = earlier
        self.assertEqual(step(), steel.return_value)
        steel.assert_called_once_with(self.ex, self.obs, {})
        steel.return_value = None
        self.assertEqual(step(), feed.return_value)
        self.obs["technologies"] = {earlier: True}
        self.assertEqual(step()["technologies"], [ps.TECH])

    def test_native_evidence_and_rollback(self):
        self.assertIn(ps.OWNER, RESEARCH_CAPABILITIES)
        _atomic_json(self.path, dict(world_id="w", catalog_fingerprint="fp", consumed=10, verified_tick=80))
        for tick, done, count in [(79, True, 15), (81, False, 15), (81, True, 10)]:
            self.ex.game.query.return_value = dict(ok=True, tick=tick, done=done, consumed=count)
            self.assertIsNone(ps.proof(self.ex, self.obs))
        self.ex.game.query.return_value = dict(ok=True, tick=85, done=True, consumed=510)
        self.assertEqual(ps.proof(self.ex, self.obs)["consumed"], 500)
        self.assertIsNone(ps.proof(self.ex, dict(self.obs, world_id="other")))

    @patch("factorio_agent.science_engine_supply.circuit_iron")
    def test_preload_green_iron_while_pack_output_is_available(self, iron):
        self.obs["research"] = ps.TECH
        iron.return_value = dict(type="insert", item="iron-plate")
        self.assertEqual(ps.feed(self.ex, self.obs, [self.m], []), iron.return_value)
        iron.assert_called_once_with(self.ex, dict(self.obs, production_science_iron=True), requested=ps.TECH)
        self.assertNotIn("production_science_iron", self.obs)
        self.obs["research"] = "research-speed-6"
        self.ex.catalog.recipes = {ps.PACK: dict(ingredients=[])}
        self.assertEqual(ps.feed(self.ex, self.obs, [self.m], [])["inventory"], "crafter_output")
        self.assertEqual(ps.feed(self.ex, self.obs, [dict(self.m, output_inventory={})], []), iron.return_value)
        iron.assert_called_with(self.ex, dict(self.obs, production_science_iron=True), requested="research-speed-6")

    @patch("factorio_agent.science_engine_supply.circuit_iron", return_value=None)
    @patch("factorio_agent.parallel_circuits.feed_green")
    def test_preload_parallel_green_yields_next_turn_to_packs(self, green, iron):
        self.obs["research"] = ps.TECH
        self.ex.catalog.recipes = {ps.PACK: dict(ingredients=[])}
        green.return_value = dict(type="insert", item="electronic-circuit")
        self.assertEqual(ps.feed(self.ex, self.obs, [self.m], []), green.return_value)
        self.obs["tick"] += 60
        self.assertEqual(ps.feed(self.ex, self.obs, [self.m], [])["inventory"], "crafter_output")
        green.assert_called_once()

    @patch("factorio_agent.oil_speed.collect_red")
    @patch("factorio_agent.production_science._processor_surplus")
    def test_backed_up_red_batch_before_moving_science_belt(self, spare, red):
        self.ex.blue = NS(state=dict(phase="verified", world_id="w", catalog_fingerprint="fp"))
        self.ex.catalog.recipes = {ps.MODULE: dict(ingredients=[dict(name="advanced-circuit", amount=5)])}
        machine = dict(self.m, recipe=ps.MODULE, output_inventory={})
        spare.return_value = dict(type="take_many", count=30)
        self.assertEqual(ps.feed(self.ex, self.obs, [machine], []), spare.return_value)
        red.assert_not_called()

    @patch.object(ps, "_reserve_blue_lane", return_value=False)
    @patch.object(ps, "_processor_surplus", return_value=None)
    @patch("factorio_agent.science_engine_supply.circuit_iron")
    def test_paired_red_batch_before_upstream_iron(self, iron, spare, reserve):
        red = "advanced-circuit"
        belt = dict(ps.entity("transport-belt", 2.5, 3.5, 4), unit_number=72, belt_inventory={red: 4})
        self.ex.blue = NS(
            state=dict(phase="verified", world_id="w", catalog_fingerprint="fp", bindings={ps._key(belt): 72})
        )
        self.obs.update(research="research-speed-6", entities=[belt], inventory={red: 2})
        self.ex.catalog.recipes = {ps.MODULE: dict(ingredients=[dict(name=red, amount=5)])}
        machine = dict(self.m, recipe=ps.MODULE, output_inventory={}, inventory={})
        action = ps.feed(self.ex, self.obs, [machine], [])
        self.assertEqual((action["type"], action["item"], action["count"]), ("take_many", red, 4))
        iron.assert_not_called()
        self.assertEqual(ps.paired_red_supply(self.ex, self.obs, 5)["count"], 3)
        reserve.return_value = True
        self.assertIsNone(ps.paired_red_supply(self.ex, self.obs, 5))
        reserve.return_value = False
        belt["unit_number"] = 73
        self.assertIsNone(ps.paired_red_supply(self.ex, self.obs, 5))

    @patch.object(ps, "_reserve_blue_lane", return_value=False)
    @patch.object(ps, "_processor_surplus", return_value=None)
    @patch("factorio_agent.parallel_circuits.feed_green")
    @patch("factorio_agent.science_engine_supply.circuit_iron")
    def test_stalled_red_supplier_before_small_pickup(self, iron, supply, *_):
        red, green = "advanced-circuit", "electronic-circuit"
        belt = dict(ps.entity("transport-belt", 2.5, 3.5, 4), unit_number=72, belt_inventory={red: 5})
        self.ex.blue = NS(
            state=dict(phase="verified", world_id="w", catalog_fingerprint="fp", bindings={ps._key(belt): 72})
        )
        machine = dict(self.m, recipe=red, status_name="item_ingredient_shortage")
        held = {"iron-plate": 50, green: 30}
        self.obs.update(research="research-speed-6", entities=[belt, machine], inventory=held)
        iron.return_value = dict(type="insert", item="iron-plate")
        supply.return_value = dict(type="insert", item=green, unit_number=7, count=20)

        def choose():
            return ps.paired_red_supply(self.ex, self.obs, 30)

        self.assertEqual(choose(), iron.return_value)
        self.assertTrue(iron.call_args.kwargs["stalled"])
        self.ex.reserve_mine_iron = True
        self.assertEqual(choose(), supply.return_value)
        self.assertEqual(supply.call_args.args[1]["inventory"][green], 20)
        self.assertEqual(held[green], 30)
        self.assertEqual(iron.call_count, 1)
        supply.return_value["unit_number"] = 8
        self.assertEqual(choose()["item"], red)
        held[green] = 19
        supply.return_value["unit_number"] = 7
        self.assertEqual(choose()["item"], red)
        self.ex.reserve_mine_iron = False
        held["iron-plate"] = 0
        iron.return_value = dict(type="take_many", item="iron-plate", count=49)
        self.assertEqual(choose()["item"], red)
        iron.return_value["count"] = 50
        self.assertEqual(choose(), iron.return_value)
        held[green] = 30
        self.assertEqual(choose(), supply.return_value)
        iron.reset_mock()
        self.obs["entities"].append(dict(belt, position=dict(x=7.5, y=3.5), unit_number=73))
        self.ex.blue.state["bindings"][ps._key(self.obs["entities"][-1])] = 73
        self.assertEqual(choose()["count"], 10)
        iron.assert_not_called()

    @patch.object(ps, "_reserve_blue_lane", return_value=False)
    @patch.object(ps, "_processor_surplus", return_value=None)
    def test_paired_pickup_spans_verified_producer_and_blue_belts(self, spare, reserve):
        red = "advanced-circuit"
        belts = [
            dict(ps.entity("transport-belt", x + 0.5, 3.5, 4), unit_number=x, belt_inventory={red: 3})
            for x in (1, 2, 3)
        ]
        self.obs.update(research="research-speed-6", entities=belts)
        blue = dict(phase="verified", world_id="w", catalog_fingerprint="fp", bindings={ps._key(belts[1]): 2})
        self.ex.blue = NS(state=blue)
        producer = dict(blue, bindings={ps._key(belts[0]): 1})
        self.ex.advanced_circuits = NS(state=producer)
        action = ps.paired_red_supply(self.ex, self.obs, 10)
        self.assertEqual(action["count"], 6)
        self.assertEqual({s["unit_number"] for s in action["sources"]}, {1, 2})
        self.assertEqual(len(blue["bindings"]), 1)
        for change in (
            dict(world_id="old"),
            dict(catalog_fingerprint="old"),
            dict(phase="build"),
            dict(bindings={ps._key(belts[0]): 4}),
        ):
            self.ex.advanced_circuits.state = dict(producer, **change)
            self.assertIsNone(ps.paired_red_supply(self.ex, self.obs, 10))
        self.ex.advanced_circuits.state = producer
        reserve.return_value = True
        self.assertIsNone(ps.paired_red_supply(self.ex, self.obs, 10))

    @patch("factorio_agent.science_engine_supply.circuit_iron")
    def test_speed_five_collects_and_starts_five_ready_labs_before_iron(self, iron):
        stock = {i + "-science-pack": 1 for i in ("automation", "logistic", "chemical")}
        labs = [
            dict(
                name="lab",
                unit_number=i,
                position=dict(x=i * 4.0, y=0),
                inventory=dict(stock),
                electric_network_connected=True,
                status_name="missing_science_packs",
            )
            for i in range(10, 18)
        ]
        labs[0]["inventory"].pop("chemical-science-pack")
        labs[1]["electric_network_connected"] = False
        labs[2]["status_name"] = "working"
        self.obs.update(research=ps.TECH, inventory={ps.PACK: 2})
        self.ex.catalog.recipes = {ps.PACK: dict(ingredients=[])}
        self.m["output_inventory"][ps.PACK] = 3
        action = ps.feed(self.ex, self.obs, [self.m], list(reversed(labs)))
        iron.assert_not_called()
        self.assertEqual(action["type"], "science_round")
        take, *deliver = action["moves"]
        self.assertEqual((take["type"], take["count"]), ("take", 3))
        self.assertEqual([(v["unit_number"], v["count"]) for v in deliver], [(i, 1) for i in range(13, 18)])
        self.assertFalse(ps.parallel_lab_batch(self.obs, labs, ps.PACK, 4))
        self.assertFalse(ps.parallel_lab_batch(self.obs, labs[:-1], ps.PACK, 5))
        self.assertFalse(ps.parallel_lab_batch(self.obs, labs, "utility-science-pack", 5))

    def test_output_and_five_pack_lab_transfer(self):
        self.ex.catalog.recipes = {ps.PACK: dict(ingredients=[])}
        action = ps.feed(self.ex, self.obs, [self.m], [])
        self.assertEqual((action["type"], action["inventory"], action["count"]), ("take", "crafter_output", 6))
        self.m["output_inventory"] = {}
        self.obs["inventory"][ps.PACK] = 6
        lab = dict(self.m, name="lab", unit_number=8, recipe=None)
        action = ps.feed(self.ex, self.obs, [self.m], [lab, dict(lab, inventory={ps.PACK: 6}, unit_number=9)])
        self.assertEqual((action["unit_number"], action["inventory"], action["count"]), (8, "lab_input", 5))

    def test_circuit_iron_during_first_mine_only_above_both_reserves(self):
        from factorio_agent.science_engine_supply import batch_iron
        from factorio_agent.science_steel import SOURCE

        lane = [
            dict(
                name="transport-belt",
                direction=4,
                position=dict(x=i + 0.5, y=0.5),
                unit_number=i + 1,
                belt_inventory={"iron-plate": 8},
            )
            for i in range(69)
        ]
        board = dict(
            world_id="w", catalog_fingerprint="fp", blocks={SOURCE: dict(clearance_world_id="w", entities=lane)}
        )
        self.ex.production_rows._board = lambda obs: board
        self.ex.reserve_mine_iron = True
        self.ex.bootstrap = Mock()
        take = dict(type="take_many", item="iron-plate", count=50, sources=[dict(unit_number=999)])
        self.ex.bootstrap.ensure_item.return_value = take
        self.obs.update(research=ps.TECH, production_science_iron=True, entities=lane)

        def step(held, recipe="electronic-circuit"):
            self.obs["inventory"]["iron-plate"] = held
            return batch_iron(self.ex, self.obs, dict(self.m, recipe=recipe), "test")

        self.assertIsNone(step(150, "iron-stick"))
        lane[0]["takeable_belt_inventory"] = {}
        self.assertIsNone(step(150))
        del lane[0]["takeable_belt_inventory"]
        board["world_id"] = "old"
        self.assertIsNone(step(150))
        board["world_id"] = "w"
        self.assertIsNone(step(100))
        eligible = [dict(unit_number=i + 1) for i in range(7)]
        take["sources"].extend(eligible[:6] + [eligible[0]])
        self.assertIsNone(step(100))
        take["sources"].append(eligible[-1])
        self.assertEqual(step(100), dict(take, sources=eligible))
        self.assertIsNone(step(149))
        self.assertEqual(step(150)["count"], 50)
        self.assertIsNone(step(200))
        self.obs["tick"] += 1200
        self.assertEqual(step(150)["type"], "insert")

    def test_refill_commissioned_circuits_and_take_only_surplus(self):
        green = "electronic-circuit"
        key = green + "__belt"
        m = dict(
            self.m,
            recipe=green,
            products_finished=3,
            electric_network_connected=True,
            status_name="item_ingredient_shortage",
            inventory={"copper-cable": 8},
        )
        belts = [
            dict(
                name="transport-belt",
                unit_number=i + 12,
                position=dict(x=i + 0.5, y=7.5),
                direction=4,
                belt_inventory={green: 8},
            )
            for i in range(4)
        ]
        line = dict(entities=[m, *belts])
        row = dict(key=key, phase="verified", world_id="w", catalog_fingerprint="fp", plan=line, line=line)
        self.ex.production_rows.state = lambda name: row
        self.ex.production_rows._board = lambda o: {"blocks": {"production_row_" + key: line}}
        self.obs.update(inventory={"iron-plate": 50}, entities=[m])
        action = ps._green_supply(self.ex, self.obs)
        self.assertEqual((action["type"], action["item"], action["count"]), ("insert", "iron-plate", 50))
        others = [dict(m, unit_number=30 + i, position=dict(x=10.5 + 4 * i, y=2.5)) for i in range(4)]
        others[-1]["electric_network_connected"] = False
        line["entities"].extend([*others, m])
        self.obs["entities"].extend(others)
        action = ps._green_supply(self.ex, self.obs)
        self.assertEqual(action["type"], "science_round")
        self.assertEqual([v["count"] for v in action["moves"]], [13, 13, 12, 12])
        self.assertEqual({v["unit_number"] for v in action["moves"]}, {7, 30, 31, 32})
        self.assertTrue(all(v["expected_recipe"] == green and v["item"] == "iron-plate" for v in action["moves"]))
        self.ex.reserve_mine_iron = True
        self.assertIsNone(ps._green_supply(self.ex, self.obs))
        self.ex.reserve_mine_iron = False
        line["entities"] = [m, *belts]
        self.obs["entities"].extend(belts)
        action = ps._green_supply(self.ex, self.obs)
        self.assertEqual((action["type"], action["item"], action["count"]), ("take_many", green, 27))
        self.assertEqual(ps._green_supply(self.ex, self.obs, refill_only=True)["item"], "iron-plate")
        row["world_id"] = "other"
        self.assertIsNone(ps._green_supply(self.ex, self.obs))

    @patch("factorio_agent.parallel_circuits.feed_green")
    @patch("factorio_agent.oil_speed.collect_red")
    def test_parallel_feed_during_red_shortage_yields_to_a_complete_craft(self, collect, feed):
        red = "advanced-circuit"
        self.ex.blue = NS(state=dict(phase="verified", world_id="w", catalog_fingerprint="fp"))
        self.ex.catalog.recipes = {ps.MODULE: dict(ingredients=[dict(name=red, amount=5)])}
        machine = dict(self.m, recipe=ps.MODULE, output_inventory={})
        collect.return_value = dict(count=2)
        feed.return_value = dict(item="electronic-circuit")
        self.assertEqual(ps.feed(self.ex, self.obs, [machine], []), feed.return_value)
        self.obs["inventory"][red] = 3
        self.assertEqual(ps.feed(self.ex, self.obs, [machine], []), collect.return_value)
        feed.assert_called_once()

    @patch("factorio_agent.science_engine_supply.circuit_iron", return_value=None)
    @patch("factorio_agent.parallel_circuits.feed_green", return_value=None)
    @patch("factorio_agent.oil_speed.collect_red", return_value=dict(count=5))
    def test_reserve_circuits_only_for_ready_blue_shortage(self, collect, *_):
        red = "advanced-circuit"
        blue = "chemical-science-pack"
        self.ex.blue = NS(
            state=dict(
                phase="verified", world_id="w", catalog_fingerprint="fp", commissioning_proof=dict(science_units=[12])
            )
        )
        self.ex.catalog.recipes = {ps.MODULE: dict(ingredients=[dict(name=red, amount=5)])}
        needs = [dict(name=blue)]
        self.ex.catalog.technologies = {"research-speed-4": dict(ingredients=needs)}
        machine = dict(self.m, recipe=ps.MODULE, output_inventory={})
        line = dict(
            self.m,
            recipe=blue,
            unit_number=12,
            electric_network_connected=True,
            inventory={"engine-unit": 2, "sulfur": 1, red: 2},
        )
        self.obs.update(research="research-speed-4", entities=[line])

        def feed():
            return ps.feed(self.ex, self.obs, [machine], [])

        self.assertEqual(feed()["status"], "waiting")
        collect.assert_not_called()
        line["unit_number"] = 99
        self.assertEqual(feed(), collect.return_value)
        line["unit_number"] = 12
        line["inventory"]["sulfur"] = 0
        self.assertEqual(feed(), collect.return_value)
        line["inventory"]["sulfur"] = 1
        self.obs["inventory"][blue] = ps.SCIENCE_COURIER_BATCH
        self.assertEqual(feed(), collect.return_value)
        self.obs["inventory"][blue] = 0
        needs.append(dict(name=ps.PACK))
        self.assertEqual(feed(), collect.return_value)
        self.obs["inventory"][ps.PACK] = 3
        self.assertEqual(feed()["status"], "waiting")

    @patch.object(ps, "_labs")
    def test_blue_belt_in_transit_does_not_hide_dry_receivers(self, labs):
        blue = "chemical-science-pack"
        state = dict(commissioning_proof=dict(science_units=[12], lab_units=[1, 2, 3]))
        line = dict(
            self.m,
            recipe=blue,
            unit_number=12,
            electric_network_connected=True,
            inventory={"engine-unit": 2, "sulfur": 1},
            output_inventory={},
        )
        belt = dict(name="transport-belt", belt_inventory={blue: 2 * ps.SCIENCE_COURIER_BATCH})
        labs.return_value = [dict(status_name="missing_science_packs", inventory={}) for _ in range(3)]
        needs = [dict(name=blue)]
        self.ex.catalog.technologies = {ps.TECH: dict(ingredients=needs)}
        self.obs.update(research=ps.TECH, entities=[line, belt])

        def reserved():
            return ps._reserve_blue_lane(self.ex, self.obs, state)

        self.assertTrue(reserved())
        belt["belt_inventory"][blue] = 3 * ps.SCIENCE_COURIER_BATCH
        self.assertFalse(reserved())
        belt["belt_inventory"][blue] = 2 * ps.SCIENCE_COURIER_BATCH
        labs.return_value[0]["inventory"][blue] = 1
        labs.return_value[1]["status_name"] = "working"
        self.assertFalse(reserved())
        labs.return_value[1]["status_name"] = "missing_science_packs"
        needs.append(dict(name=ps.PACK))
        self.assertFalse(reserved())
        self.obs["inventory"][ps.PACK] = 20
        self.assertTrue(reserved())

    def test_rail_trip_uses_fifty_stone_only_when_brick_reserve_remains(self):
        from factorio_agent.construction_supply import validate_take_many

        self.ex.bootstrap = Mock()
        sources = [
            (8, dict(name="transport-belt", position=dict(x=i + 0.5, y=3.5), unit_number=i + 7, kind="belt"))
            for i in range(16)
        ]
        self.ex.bootstrap._trunk_fuel_sources.return_value = sources
        action = ps._rail_stone(self.ex, self.obs, 50)
        validate_take_many(action)
        self.assertEqual(action["count"], 50)
        with self.assertRaises(ValueError):
            validate_take_many(dict(action, count=49))
        with self.assertRaises(ValueError):
            validate_take_many(dict(action, item="iron-ore"))
        self.assertEqual(ps._rail_stone(self.ex, self.obs, 39)["count"], 30)
        self.ex.bootstrap._trunk_fuel_sources.return_value = sources[:5]
        self.assertEqual(ps._rail_stone(self.ex, self.obs, 50)["count"], 20)
        self.ex.bootstrap._trunk_fuel_sources.return_value = sources[:3]
        self.assertIsNone(ps._rail_stone(self.ex, self.obs, 50))

    def test_rail_stone_uses_only_surplus_outside_verified_brick_bank(self):
        from factorio_agent.construction_supply import validate_take_many

        self.ex.bootstrap = Mock()
        self.ex.bootstrap._trunk_fuel_sources.return_value = []
        belts = [dict(name="transport-belt", position=dict(x=i + 0.5, y=0.5), direction=4) for i in range(16)]
        plan = dict(entities=belts, clearance_world_id="w", raw="stone", product="stone-brick")
        state = dict(
            world_id="w",
            catalog_fingerprint="fp",
            phase="verified",
            owner="brick_production",
            plan=plan,
            bank=dict(reserved_area=[[0, 0], [1, 1]]),
        )
        path = self.ex.production_rows.root / "planned-brick.json"
        _atomic_json(path, state)
        self.ex.production_rows._board = lambda obs: dict(blocks=dict(brick_production=plan))
        live = [dict(e, unit_number=i + 1, belt_inventory={"stone": 8}) for i, e in enumerate(belts)]
        live[1]["direction"] = 0
        live[2]["belt_inventory"]["coal"] = 1
        live[3]["belt_inventory"]["stone"] = 1
        self.obs["entities"] = live + [dict(live[-1], position=dict(x=17.5, y=0.5), unit_number=100)]
        action = ps._rail_stone(self.ex, self.obs, 50)
        validate_take_many(action)
        self.assertEqual(action["count"], 50)
        self.assertEqual([s["unit_number"] for s in action["sources"]], list(range(5, 17)))
        self.obs["entities"] = live[:11]
        self.assertEqual(ps._rail_stone(self.ex, self.obs, 50)["count"], 10)
        self.obs["entities"] = live[:10]
        self.assertIsNone(ps._rail_stone(self.ex, self.obs, 50))
        self.obs["entities"] = live
        for overrides in (
            dict(phase="build"),
            dict(world_id="other"),
            dict(catalog_fingerprint="stale"),
            dict(plan=dict(plan, entities=belts[:-1])),
        ):
            _atomic_json(path, dict(state, **overrides))
            self.assertIsNone(ps._rail_stone(self.ex, self.obs, 50))

    def test_rail_shortage_stops_funding_already_buffered_intermediates(self):
        machines = [dict(self.m, recipe=k) for k in (ps.MODULE, ps.FURNACE, ps.RAIL)]
        stock = {ps.FURNACE: 4, ps.MODULE: 4}
        self.assertEqual([m["recipe"] for m in ps._work_order(machines, stock)], [ps.RAIL])

    @patch.object(ps, "_rail_stone")
    @patch.object(ps, "paired_red_supply")
    def test_staged_pack_prioritizes_rail_inputs_over_replacement_furnace(self, red, stone):
        steel = "steel-plate"
        self.ex.catalog.recipes = {
            ps.PACK: dict(
                ingredients=[dict(name=k, amount=n) for k, n in ((ps.RAIL, 30), (ps.MODULE, 1), (ps.FURNACE, 1))]
            ),
            ps.RAIL: dict(ingredients=[dict(name=k, amount=1) for k in ("stone", steel)]),
            ps.FURNACE: dict(ingredients=[dict(name=steel, amount=10), dict(name="advanced-circuit", amount=5)]),
        }
        self.obs.update(research="research-speed-6")
        pack = dict(self.m, output_inventory={}, inventory={ps.RAIL: 18, ps.MODULE: 1, ps.FURNACE: 1})
        rail = dict(self.m, recipe=ps.RAIL, unit_number=8, output_inventory={})
        furnace = dict(self.m, recipe=ps.FURNACE, unit_number=9, output_inventory={})
        machines = [pack, furnace, rail]
        stone.return_value = dict(type="take_many", item="stone", count=40)
        self.assertEqual(ps.feed(self.ex, self.obs, machines, []), stone.return_value)
        stone.assert_called_once_with(self.ex, self.obs, 50)
        red.assert_not_called()
        rail["inventory"] = {"stone": 40}
        self.ex.bootstrap = Mock()
        self.ex.bootstrap.ensure_item.return_value = dict(type="take_many", item=steel, count=50)
        self.assertEqual(ps.feed(self.ex, self.obs, machines, [])["item"], steel)
        self.ex.bootstrap.ensure_item.assert_called_once_with(self.obs, steel, 50)
        self.ex.bootstrap.ensure_item.return_value = dict(type="craft", item=steel)
        self.assertEqual(ps.feed(self.ex, self.obs, machines, []), red.return_value)
        self.obs["inventory"] = {steel: 20}
        self.assertEqual(ps.feed(self.ex, self.obs, machines, [])["expected_recipe"], ps.RAIL)
        pack["inventory"].pop(ps.MODULE)
        self.assertEqual(ps.feed(self.ex, self.obs, machines, [])["expected_recipe"], ps.FURNACE)

    def test_two_crafts_of_rail_per_batch(self):
        self.ex.catalog.recipes = {ps.PACK: dict(ingredients=[dict(name=ps.RAIL, amount=30)])}
        self.obs["inventory"][ps.RAIL] = 95
        action = ps.feed(self.ex, self.obs, [dict(self.m, output_inventory={})], [])
        self.assertEqual(
            (action["inventory"], action["count"], action["expected_recipe"]), ("crafter_input", 60, ps.PACK)
        )

    @patch("factorio_agent.science_engine_supply.circuit_iron")
    def test_paired_lab_splits_last_red_batch_before_preload(self, iron):
        red = "advanced-circuit"
        self.ex.catalog.recipes = {p: dict(ingredients=[dict(name=red, amount=5)]) for p in (ps.MODULE, ps.FURNACE)}
        self.obs.update(research="research-speed-6", inventory={red: 10})
        module = dict(self.m, recipe=ps.MODULE, output_inventory={})
        furnace = dict(self.m, recipe=ps.FURNACE, unit_number=9, output_inventory={})
        action = ps.feed(self.ex, self.obs, [module, furnace], [])
        self.assertEqual([(q["unit_number"], q["count"]) for q in action["moves"]], [(7, 5), (9, 5)])
        second = dict(module, unit_number=8)
        for n, expected in ((10, [(7, 5), (9, 5)]), (18, [(7, 8), (9, 5), (8, 5)])):
            self.obs["inventory"][red] = n
            action = ps.feed(self.ex, self.obs, [module, second, furnace], [])
            self.assertEqual([(q["unit_number"], q["count"]) for q in action["moves"]], expected)
        iron.assert_not_called()

    def test_yellow_backlog_balances_four_furnaces_with_four_modules(self):
        red = "advanced-circuit"
        lab = dict(name="lab", inventory={"utility-science-pack": 10}, electric_network_connected=True)
        self.obs.update(research="research-speed-6", entities=[lab], inventory={red: 40, "stone-brick": 45})
        self.ex.catalog.recipes = {
            ps.FURNACE: dict(ingredients=[dict(name=red, amount=5), dict(name="stone-brick", amount=10)]),
            ps.MODULE: dict(ingredients=[dict(name=red, amount=5)]),
        }
        bank = [
            dict(self.m, unit_number=i, recipe=name, output_inventory={})
            for i, name in enumerate((ps.MODULE, ps.FURNACE, ps.MODULE))
        ]
        result = ps._bank_round(self.ex, self.obs, bank, [])
        self.assertEqual(
            {(q["unit_number"], q["item"]): q["count"] for q in result["moves"]},
            {(0, red): 10, (1, red): 20, (2, red): 10, (1, "stone-brick"): 40},
        )
        lab["inventory"][ps.PACK] = 1
        self.assertFalse(ps.paired_backlog(self.obs))
        lab["inventory"][ps.PACK] = 0
        lab["electric_network_connected"] = False
        self.assertFalse(ps.paired_backlog(self.obs))

    def test_red_pickup_covers_active_bank_and_uses_staged_inputs(self):
        red = "advanced-circuit"
        self.ex.catalog.recipes = {p: dict(ingredients=[dict(name=red, amount=5)]) for p in (ps.MODULE, ps.FURNACE)}
        module = dict(self.m, recipe=ps.MODULE, inventory={}, output_inventory={})
        second = dict(module, unit_number=8, inventory={red: 4}, products_finished=8)
        furnace = dict(module, unit_number=9, recipe=ps.FURNACE, inventory={red: 2})
        bank = [module, second, furnace]
        missing = {}
        self.assertIsNone(ps._bank_round(self.ex, self.obs, bank, [], missing))
        self.assertEqual(missing, {red: 34})
        self.obs["inventory"][red] = 4
        action = ps._bank_round(self.ex, self.obs, bank, [])
        self.assertEqual([(q["unit_number"], q["count"]) for q in action["moves"]], [(8, 1), (9, 3)])
        self.obs["inventory"] = {ps.MODULE: 4}
        missing = {}
        self.assertIsNone(ps._bank_round(self.ex, self.obs, bank, [], missing))
        self.assertEqual(missing, {red: 8})

    def test_two_ready_assemblers_start_together_without_stranding_a_scarce_furnace(self):
        self.ex.catalog.recipes = {
            ps.PACK: dict(ingredients=[dict(name=ps.FURNACE, amount=1), dict(name=ps.RAIL, amount=30)])
        }
        bank = [dict(self.m, unit_number=n, inventory={ps.RAIL: 60}, output_inventory={}) for n in (7, 8)]
        self.obs["inventory"][ps.FURNACE] = 2
        action = ps._bank_round(self.ex, self.obs, bank, [])
        self.assertEqual({m["unit_number"]: m["count"] for m in action["moves"]}, {7: 1, 8: 1})
        bank[1]["inventory"].clear()
        action = ps._bank_round(self.ex, self.obs, bank, [])
        self.assertEqual((action["unit_number"], action["count"]), (7, 2))
        self.obs["inventory"][ps.FURNACE] = 1
        action = ps._bank_round(self.ex, self.obs, list(reversed(bank)), [])
        self.assertEqual((action["unit_number"], action["count"]), (7, 1))

    def test_bricks_unlock_both_packs_before_surplus_rail_pickup(self):
        brick = "stone-brick"
        self.obs.update(research="research-speed-6")
        self.ex.catalog.recipes = {
            ps.PACK: dict(ingredients=[dict(name=ps.RAIL, amount=30), dict(name=ps.FURNACE, amount=1)]),
            ps.FURNACE: dict(ingredients=[dict(name=brick, amount=10), dict(name="steel-plate", amount=10)]),
            ps.RAIL: dict(ingredients=[]),
        }
        self.ex.bootstrap = Mock()
        take = self.ex.bootstrap.ensure_item
        take.return_value = dict(type="take_many", item=brick, count=20)
        pack = dict(self.m, inventory={ps.RAIL: 60}, output_inventory={})
        furnace = dict(self.m, recipe=ps.FURNACE, unit_number=9, inventory={"steel-plate": 20}, output_inventory={})
        rail = dict(self.m, recipe=ps.RAIL, unit_number=10, output_inventory={ps.RAIL: 20})
        bank = [pack, dict(pack, unit_number=8), furnace, rail]
        self.assertIs(ps._bank_round(self.ex, self.obs, bank, []), take.return_value)
        take.assert_called_once_with(self.obs, brick, 20)
        self.obs["inventory"][brick] = 20
        action = ps._bank_round(self.ex, self.obs, bank, [])
        self.assertIn((9, 20), [(m["unit_number"], m["count"]) for m in action["moves"]])
        self.obs["inventory"].clear()
        pack["output_inventory"][ps.PACK] = 6
        self.assertIsNone(ps._finish_furnaces(self.ex, self.obs, bank))
        pack["output_inventory"].clear()
        furnace["inventory"].clear()
        self.assertIsNone(ps._finish_furnaces(self.ex, self.obs, bank))
        take.assert_called_once()

    def test_plastic_outlet_needs_live_dual_binding_and_backed_up_plant(self):
        from factorio_agent.construction_supply import validate_take_many

        item = "plastic-bar"
        plant = dict(
            ps.entity("chemical-plant", 1.5, 0.5, recipe=item),
            unit_number=88,
            products_finished=10,
            status_name="full_output",
        )
        belts = [
            dict(ps.entity("transport-belt", i + 0.5, 4.5, 4), unit_number=i + 10, belt_inventory={item: 4})
            for i in range(8)
        ]
        self.obs["entities"] = [plant, *belts]
        port = dict(position=belts[-1]["position"], direction="output", item=item, facing=4)
        source = dict(port, unit_number=17, name="transport-belt", world_id="w")
        key = ps._key(source)
        red = dict(plastic_source=source, bindings={key: 17})
        plan = dict(entities=[plant, *belts], ports=[port])
        state = dict(
            plan=plan,
            phase="verified",
            world_id="w",
            catalog_fingerprint="fp",
            product=item,
            bindings={ps._key(e): e["unit_number"] for e in self.obs["entities"]},
        )
        self.ex.chemicals = NS(state=dict(products={item: state}))

        def fetch():
            return ps._plastic_outlet(self.ex, self.obs, {"chemical_" + item: plan}, red)

        action = fetch()
        validate_take_many(action)
        self.assertEqual(action["count"], 22)
        for target, field, value in (
            (plant, "status_name", "working"),
            (state, "world_id", "other"),
            (red["bindings"], key, 99),
            (state["bindings"], key, 99),
            (belts[-1], "belt_inventory", {item: 4, "stone": 1}),
        ):
            with patch.dict(target, {field: value}):
                self.assertIsNone(fetch())

        plant.update(
            status_name="item_ingredient_shortage", electric_network_connected=True, fluids={"petroleum-gas": 20}
        )
        kept = [ps.entity("transport-belt", i + 0.5, 9.5, 4) for i in range(44)]
        meta = dict(world_id="w", catalog_fingerprint="fp")
        tap = dict(**meta, ok=True, phase="done", kept=kept, trunk="coal")
        self.ex.power_coal_tap = NS(state=tap)
        feed = dict(clearance_world_id="w", trunk="coal", replaced_feed=True, entities=kept)
        self.ex.builder.state = dict(**meta, coal_plan=feed)
        self.obs["entities"].extend(
            dict(q, unit_number=i + 100, belt_inventory={"coal": 8}) for i, q in enumerate(kept)
        )
        action = fetch()
        validate_take_many(action)
        self.assertEqual((action["item"], action["count"]), ("coal", 50))
        self.ex.production_rows._board = lambda obs: dict(blocks={"chemical_" + item: plan})
        self.ex.advanced_circuits = NS(state=dict(**meta, phase="verified", **red))
        self.assertIsNone(ps._plastic_surplus(self.ex, self.obs))
        self.assertEqual(ps.plastic_fuel(self.ex, self.obs), action)
        half = dict(kept[0], position=dict(x=101.5, y=9.5))
        with patch.dict(self.obs["entities"][-1], belt_inventory={"coal": 4}):
            self.assertIsNone(fetch())
            kept.append(half)
            self.obs["entities"].append(dict(half, unit_number=200, belt_inventory={"coal": 4}))
            validate_take_many(fetch())
            kept.pop()
            self.obs["entities"].pop()
        for target, field, value in (
            (tap, "world_id", "other"),
            (feed, "trunk", "stale"),
            (plant, "fluids", {}),
            (self.obs["entities"][-1], "direction", 8),
            (self.obs["entities"][-1], "belt_inventory", {"coal": 7}),
        ):
            with patch.dict(target, {field: value}):
                self.assertIsNone(fetch())
        self.obs["inventory"]["coal"] = 50
        move = fetch()
        self.assertEqual((move["type"], move["expected_recipe"], move["unit_number"]), ("insert", item, 88))
        self.assertEqual(ps.plastic_fuel(self.ex, self.obs), move)
        self.obs["entities"].append(dict(name="boiler", status_name="no_fuel"))
        self.assertIsNone(fetch())
        self.assertIsNone(ps.plastic_fuel(self.ex, self.obs))

    @patch(
        "factorio_agent.science_belt_repair.preflight",
        return_value=dict(ok=False, reason="block_protected_entity_obstruction", entity="item-on-ground"),
    )
    def test_plastic_coal_gap_requires_paid_belts_and_bound_inlet(self, check):
        from factorio_agent.science_belt_repair import plastic_coal

        belt = "transport-belt"
        specs = [ps.entity(belt, i + 0.5, 0.5, 4) for i in range(4)]
        plant = dict(ps.entity("chemical-plant", 5.5, 0.5), electric_network_connected=True)
        port = dict(item="coal", direction="input", position=specs[-1]["position"])
        state = dict(plan=dict(entities=specs, ports=[port]), bindings={ps._key(q): i + 1 for i, q in enumerate(specs)})
        inlet = dict(specs[0], unit_number=1, belt_inventory={"coal": 4})
        self.obs["entities"] = [inlet, dict(specs[-1], unit_number=4)]
        self.ex.bootstrap = Mock()
        self.ex.bootstrap.ensure_item.return_value = dict(type="craft")

        def repair():
            return plastic_coal(self.ex, self.obs, {}, state, plant)

        self.assertEqual(repair()["type"], "craft")
        self.ex.bootstrap.ensure_item.assert_called_once_with(self.obs, belt, 2)
        self.obs["inventory"][belt] = 2
        self.assertEqual(repair()["position"], specs[2]["position"])
        self.obs["entities"].append(dict(specs[2], unit_number=50))
        self.assertEqual(repair()["position"], specs[1]["position"])
        inlet["unit_number"] = 17
        self.assertIsNone(repair())
        inlet["unit_number"] = 1
        check.return_value = dict(ok=False, entity="iron-ore")
        self.assertIsNone(repair())

    def test_coal_route_follows_bends_and_prioritizes_nearest_gap(self):
        from factorio_agent.science_belt_repair import _coal_gap

        specs = [ps.entity("transport-belt", x + 0.5, 0.5, 4) for x in range(30)]
        specs += [ps.entity("transport-belt", 30.5, y + 0.5, 8) for y in range(10)]
        port = dict(item="coal", direction="input", position=specs[-1]["position"])
        state = dict(plan=dict(entities=specs, ports=[port]), bindings={ps._key(q): i + 1 for i, q in enumerate(specs)})
        live = {
            ps.xy(specs[i]): dict(specs[i], unit_number=i + 1, belt_inventory={"coal": 4} if i != 39 else {})
            for i in (0, 5, 39)
        }
        missing, ends = _coal_gap(state, live)
        self.assertEqual(missing, specs[6:-1])
        self.assertEqual([e["direction"] for e in ends], [4, 8])
        live[ps.xy(specs[5])]["belt_inventory"] = {}
        self.assertEqual(_coal_gap(state, live)[0], specs[1:5])
        port["item"] = "plastic-bar"
        self.assertIsNone(_coal_gap(state, live))

    def test_spare_plastic_requires_stocked_row_and_live_red_bindings(self):
        from factorio_agent.construction_supply import validate_take_many

        plastic = "plastic-bar"
        product = "low-density-structure"
        reds = [
            dict(
                ps.entity("assembling-machine-1", i * 4 + 0.5, 0.5, recipe="advanced-circuit"),
                unit_number=i + 1,
                status_name="item_ingredient_shortage",
                electric_network_connected=True,
                inventory={"electronic-circuit": 4, "copper-cable": 8},
            )
            for i in range(4)
        ]
        belts = [
            dict(ps.entity("transport-belt", 20.5, i + 0.5, 8), unit_number=100 + i, belt_inventory={plastic: 8})
            for i in range(10)
        ]
        output = dict(name="steel-chest", position=dict(x=26.5, y=1.5), direction="output", item=product)
        chest = dict(output, unit_number=66, inventory={product: 100})
        plan = dict(entities=belts, ports=[output])
        blocks = {"production_row_" + product: plan, "advanced_circuit_production": dict(entities=reds)}
        meta = dict(phase="verified", world_id="w", catalog_fingerprint="fp")
        row = dict(meta, plan=plan, line=dict(output=output))
        self.ex.production_rows.state = lambda name: row
        self.ex.production_rows._board = lambda obs: dict(blocks=blocks)
        self.ex.advanced_circuits = NS(state=dict(meta, bindings={ps._key(e): e["unit_number"] for e in reds}))
        self.obs.update(entities=[chest, *belts, *reds], inventory={})

        def step():
            return ps._plastic_surplus(self.ex, self.obs)

        action = step()
        validate_take_many(action)
        self.assertEqual(action["count"], 30)
        belts[0]["belt_inventory"]["steel-plate"] = 1
        self.assertEqual(step()["count"], 22)
        chest["inventory"][product] = 49
        self.assertIsNone(step())
        self.obs["inventory"][plastic] = 30
        self.assertEqual([m["count"] for m in step()["moves"]], [6] * 4)
        reds[0]["unit_number"] = 70
        self.assertEqual([m["unit_number"] for m in step()["moves"]], [2, 3, 4])
        self.ex.advanced_circuits.state["world_id"] = "old"
        self.assertIsNone(step())

    @patch.object(ps, "_plastic_surplus", return_value=dict(type="take_many", item="plastic-bar"))
    @patch.object(ps, "_reserve_blue_lane", return_value=True)
    @patch.object(ps, "_bank_round", return_value=dict(type="take_many", item="stone"))
    def test_blue_plastic_shortage_has_its_own_turn_before_rail_stock(self, bank, reserve, plastic):
        self.ex.blue = NS(state=dict(phase="verified", world_id="w", catalog_fingerprint="fp"))
        self.obs["research"] = "research-speed-4"
        self.assertEqual(ps.feed(self.ex, self.obs, [], []), plastic.return_value)
        bank.assert_not_called()
        reserve.return_value = False
        self.assertEqual(ps.feed(self.ex, self.obs, [], []), bank.return_value)
        reserve.return_value = True
        self.ex.blue.state["world_id"] = "other"
        self.assertEqual(ps.feed(self.ex, self.obs, [], []), bank.return_value)
        plastic.assert_called_once()

    def test_parallel_structure_surplus_uses_only_plastic_and_retains_a_craft_per_chest(self):
        from factorio_agent import parallel_density as pd
        from factorio_agent.construction_supply import validate_take_many

        port = dict(ps.entity(pd.BELT, 0.5, 0.5, 4), unit_number=77)
        chest = dict(ps.entity(pd.CHEST, 1.5, 1.5), inventory={pd.ITEM: 50}, unit_number=78)
        belts = [
            dict(
                ps.entity(pd.BELT, i + 1.5, 0.5, 4),
                unit_number=i + 10,
                belt_inventory={"plastic-bar": 4, "steel-plate": 4},
            )
            for i in range(4)
        ]
        self.obs["entities"] = [port, chest, *belts]
        plan = dict(
            layout_policy=pd.BLOCK,
            clearance_world_id="w",
            count=1,
            interfaces=[port],
            interface_units={ps._key(port): 77},
            entities=[chest, *belts],
        )
        _atomic_json(
            self.ex.production_rows.root / "parallel-density.json",
            dict(
                world_id="w",
                catalog_fingerprint="fp",
                verified_tick=10,
                bindings={ps._key(e): e["unit_number"] for e in plan["entities"]},
            ),
        )

        def fetch():
            return pd.spare_plastic(self.ex, self.obs, {pd.BLOCK: plan})

        action = fetch()
        validate_take_many(action)
        self.assertEqual((action["item"], action["count"]), ("plastic-bar", 11))
        chest["inventory"][pd.ITEM] = 49
        self.assertIsNone(fetch())
        chest["inventory"][pd.ITEM] = 50
        belts[0]["belt_inventory"]["coal"] = 1
        self.assertIsNone(fetch())
        del belts[0]["belt_inventory"]["coal"]
        belts[0]["unit_number"] = 99
        self.assertIsNone(fetch())

    def test_finish_partial_furnace_before_funding_surplus_modules(self):
        red = "advanced-circuit"
        self.ex.catalog.recipes = {n: dict(ingredients=[dict(name=red, amount=5)]) for n in (ps.FURNACE, ps.MODULE)}
        furnace = dict(self.m, recipe=ps.FURNACE, inventory={red: 2}, products_finished=10, output_inventory={})
        module = dict(self.m, recipe=ps.MODULE, unit_number=8, products_finished=1, output_inventory={})
        self.obs["inventory"] = {ps.MODULE: 9, red: 3}
        action = ps.feed(self.ex, self.obs, [module, furnace], [])
        self.assertEqual((action["unit_number"], action["count"]), (7, 3))
        self.obs["inventory"][red] = 20
        self.assertEqual(ps.feed(self.ex, self.obs, [module, furnace], [])["count"], 8)

    def test_staged_stock_and_running_crafts_also_count_toward_balance(self):
        module = dict(self.m, recipe=ps.MODULE, status_name="working")
        furnace = dict(self.m, recipe=ps.FURNACE)
        pack = dict(self.m, inventory={ps.MODULE: 1})
        machines = [module, furnace, pack]
        self.assertEqual(list(ps._work_order(machines, {})), [pack, furnace])
        self.assertEqual(list(ps._work_order(machines, {ps.FURNACE: 5})), [pack, module])
        self.assertEqual(list(ps._work_order(machines, {ps.FURNACE: 1})), [pack, furnace, module])

    def test_published_plan_is_bound_to_original_grid(self):
        _atomic_json(self.path, dict(world_id="w", catalog_fingerprint="fp", tick=1, bindings={}, plan={}))
        self.assertEqual(ps.step(self.ex, self.obs)["status"], "blocked")

    def test_parallel_site_avoids_reservations_and_rejects_failed_preflight(self):
        poles = [
            dict(
                name="small-electric-pole",
                unit_number=i + 1,
                position=dict(x=i * 12 + 0.5, y=3.5),
                electric_network_id=1,
            )
            for i in range(9)
        ]
        builder = Mock()
        builder._occupied_by_plan.side_effect = lambda rows: {ps.xy(e) for e in rows}
        board = dict(blocks={"busy": {"reserved_area": [[-5, -5], [6, 9]]}})
        with patch.object(ps, "preflight", return_value=dict(ok=True, clear_obstacles=[])) as check:
            plan = ps.prepare(self.ex.game, builder, dict(self.obs, entities=poles), board)
            self.assertEqual(tuple(q["recipe"] for q in plan["entities"]), ps.BANK)
            self.assertTrue(all(ps.xy(q)[0] > 6 for q in plan["entities"]))
            check.return_value = dict(ok=False)
            self.assertIsNone(ps.prepare(self.ex.game, builder, dict(self.obs, entities=poles), board))

    def test_industry_reuses_purple_bank_and_keeps_one_research_owner(self):
        self.assertIn("industrial_research", RESEARCH_CAPABILITIES)
        self.ex.game.query.return_value = dict(ok=True, done=False, pending=list(ps.INDUSTRIAL))
        action = ps.industrial_turn(self.ex, {}, {}, {}, [])
        self.assertEqual(action["technologies"], list(ps.INDUSTRIAL))
        obs = dict(research=ps.INDUSTRIAL[0], research_queue=list(ps.INDUSTRIAL))
        with (
            patch.object(ps, "plastic_fuel", return_value=None),
            patch("factorio_agent.science_steel.support", return_value=None),
            patch.object(ps, "_labs", return_value=[]),
            patch.object(ps, "feed", return_value={"type": "science_round"}) as feed,
        ):
            self.assertEqual(ps.industrial_turn(self.ex, obs, {}, {}, [])["type"], "science_round")
            feed.assert_called_once()

    def test_industry_requires_evidence(self):
        self.ex.game.query.return_value = dict(ok=True, done=True)
        with patch.object(ps, "industrial_evidence", return_value=None):
            self.assertEqual(ps.industrial_turn(self.ex, {}, {}, {}, [])["status"], "blocked")

    def test_industrial_queue_respects_levels_and_locks(self):
        for survey in (dict(ok=False), dict(ok=True, done=True)):
            self.ex.game.query.return_value = survey
            self.assertEqual(ps.industrial_turn(self.ex, {}, {}, {}, [])["status"], "blocked")
        pending = list(ps.INDUSTRIAL[1:])
        self.ex.game.query.return_value = dict(ok=True, done=False, pending=pending)
        self.assertEqual(ps.industrial_turn(self.ex, {}, {}, {}, [])["technologies"], pending)
