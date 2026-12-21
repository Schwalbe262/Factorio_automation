"""The rocket tail: ``rocket_silo``, ``rocket_parts``, ``rocket_launch`` (rocket_stages, rocket_feed)."""

import importlib.util
import json
from pathlib import Path
import re
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from factorio_agent import plan_needs, postmortem, remedy, rocket_feed, rocket_stages
from factorio_agent.core.deterministic_game import DeterministicGame, _without_line_comments
from factorio_agent.core.deterministic_cargo import CARGO_LUA
from factorio_agent.core.deterministic_launch import LAUNCH_LUA, OBSERVE_LAUNCH_LUA
from factorio_agent.jobs import CAPABILITIES, Ledger, Request, control, run_slice, submit, summary
from factorio_agent.site.geometry import Rect
from factorio_agent.site.planzones import Allocation
from test_v2_rocket_plan import space_age_catalog

try:
    from lupa import LuaRuntime
except ImportError:
    LuaRuntime = None

WORLD = "world"
CHEST = "steel-chest"


def catalog():
    cat = space_age_catalog()
    for name in ("processing-unit", "steel-plate", "pipe", "iron-plate", "copper-plate", "copper-cable"):
        cat.items.setdefault(name, {"type": "item"})["stack_size"] = 100
    cat.items["low-density-structure"]["stack_size"] = 50
    cat.items["rocket-fuel"]["stack_size"] = 20
    return cat


class LaunchUpkeep(unittest.TestCase):
    def test_furnace_cargo_uses_only_missing_red_circuits_from_unreserved_bound_belt(self):
        from factorio_agent.freighter_guard import load_kit

        ex = Mock()
        ex._rocket_silo.return_value.silo.return_value = (dict(unit_number=7, rocket_silo_status="rocket_ready"), None)
        wait = dict(status="waiting", evidence=dict(item="plastic-bar"))
        ex._rocket_launch.return_value.supply.next.return_value = wait
        ex.catalog.fingerprint = "c"
        red = "advanced-circuit"
        ex.catalog.recipe_for_product.return_value = dict(ingredients=[dict(name=red, amount=5)])
        belt = dict(name="transport-belt", position=dict(x=1.5, y=2.5), unit_number=3, belt_inventory={red: 8})
        ex.blue.state = dict(
            phase="verified", world_id="w", catalog_fingerprint="c", bindings={"transport-belt:1.5:2.5": 3}
        )
        obs = dict(world_id="w", launch=dict(silo_unit_number=7), inventory={red: 2}, entities=[belt])

        def proposal():
            return load_kit(ex, obs, {}, {"electric-furnace": 1}, "solar_cargo", "ship")

        with patch("factorio_agent.production_science._reserve_blue_lane", return_value=False) as reserved:
            action = proposal()
            self.assertEqual((action["type"], action["item"], action["count"]), ("take_many", red, 3))
            reserved.return_value = True
            self.assertEqual(proposal(), wait)
            reserved.return_value = False
            belt["unit_number"] = 4
            self.assertEqual(proposal(), wait)

    @patch("factorio_agent.rocket_stages.silo_spec")
    @patch("factorio_agent.electric_engine_supply.processing_iron")
    def test_freight_wait_restocks_one_more_rocket_except_last_trip(self, iron, spec):
        from factorio_agent.freighter_guard import load_kit

        ex = Mock(next_freight_processor=0)
        item = "processing-unit"
        spec.return_value = dict(parts_required=50, part_ingredients={item: 1})
        silo = dict(unit_number=7, rocket_silo_status="building_rocket", rocket_parts=35, inventory={item: 5})
        ex._rocket_silo.return_value.silo.return_value = (silo, None)
        wait = dict(status="waiting")
        ex._rocket_parts.return_value.step.return_value = wait
        obs = dict(
            tick=100,
            launch=dict(
                status="succeeded",
                ordered=True,
                baseline=0,
                rockets_launched=37,
                platform_hub_valid=True,
                silo_unit_number=7,
            ),
        )
        iron.return_value = dict(type="science_round")

        def run(action):
            return load_kit(ex, obs, {}, {}, action, "ship")

        self.assertEqual(run("freighter_payload"), iron.return_value)
        iron.assert_called_once_with(ex, obs, stock_target=60)
        self.assertIs(run("freighter_spares"), wait)
        obs["tick"] += 180
        self.assertEqual(run("freighter_spares"), iron.return_value)
        iron.assert_called_with(ex, obs, stock_target=10)
        obs["tick"] += 180
        silo["inventory"][item] = 15
        self.assertIs(run("freighter_spares"), wait)
        self.assertEqual(iron.call_count, 2)

    def test_collect_completed_deck_during_crafting_and_avoid_duplicate_handcraft(self):
        from factorio_agent.freighter_guard import load_kit

        ex = Mock()
        ex._rocket_silo.return_value.silo.return_value = (dict(unit_number=7, rocket_silo_status="rocket_ready"), None)
        item = "space-platform-foundation"
        machine = dict(recipe=item, status_name="working")
        craft = dict(type="craft", recipe=item, count=6)
        ex._rocket_launch.return_value.supply.next.return_value = craft
        obs = dict(launch=dict(silo_unit_number=7), inventory={item: 44}, entities=[machine], crafting_queue=[craft])

        def proposal():
            return load_kit(ex, obs, {}, {item: 50}, "freighter_wings", "ship")

        ex.bootstrap._take_output.return_value = dict(type="take", count=6)
        self.assertEqual(proposal()["type"], "take")
        ex.bootstrap._take_output.assert_called_once_with(obs, item, 6)
        ex.bootstrap._take_output.return_value = None
        self.assertEqual(proposal()["reason"], "guard_equipment_crafting")
        obs["crafting_queue"] = []
        with patch("factorio_agent.handlers.rocket._foundation_steel", return_value=None):
            self.assertEqual(proposal()["reason"], "foundation_assemblers_producing_payload")
            machine["status_name"] = "item_ingredient_shortage"
            self.assertEqual(proposal(), craft)

    def test_foundation_refill_prefers_idle_then_stages_only_unfunded_crafts(self):
        from factorio_agent.handlers.rocket import _foundation_steel

        item = "space-platform-foundation"
        chest = dict(name="steel-chest", position=dict(x=1, y=1), unit_number=1, inventory={item: 24})
        main = dict(
            name="assembling-machine-2",
            position=dict(x=2, y=3),
            unit_number=2,
            recipe=item,
            inventory={"copper-cable": 40},
            status_name="working",
            electric_network_connected=True,
        )
        extra = dict(main, position=dict(x=6, y=7), unit_number=3, status_name="item_ingredient_shortage")
        obs = dict(
            world_id="w",
            inventory={"steel-plate": 50},
            launch={},
            technologies={"rocket-silo": True},
            entities=[chest, main, extra],
        )
        ex = Mock()
        ex.catalog.fingerprint = "c"
        ex.production_rows.state.return_value = dict(
            phase="verified",
            world_id="w",
            catalog_fingerprint="c",
            item=item,
            line=dict(entities=[main], tail=dict(chest=chest)),
        )
        with patch("factorio_agent.parallel_foundation.extend", return_value=(None, extra)):
            action = _foundation_steel(ex, obs, orbital=True)
            self.assertEqual((action["unit_number"], action["count"]), (3, 40))
            extra.update(status_name="working")
            action = _foundation_steel(ex, obs, orbital=True)
            self.assertEqual((action["unit_number"], action["count"], action["expected_recipe"]), (2, 20, item))
            main["inventory"]["steel-plate"] = 20
            self.assertIsNone(_foundation_steel(ex, obs, orbital=True))
            main["inventory"].clear()
            chest["inventory"][item] = 25
            self.assertIsNone(_foundation_steel(ex, obs, orbital=True))

    def test_partial_steel_finishes_funded_idle_cell_without_using_pad_reserve(self):
        from factorio_agent.handlers.rocket import _foundation_steel

        item, steel = "space-platform-foundation", "steel-plate"
        chest = dict(name="steel-chest", position=dict(x=0, y=0), unit_number=1, inventory={item: 8})
        main = dict(
            name="assembling-machine-1",
            position=dict(x=2, y=0),
            unit_number=2,
            inventory={steel: 1, "copper-cable": 40},
            recipe=item,
            status_name="item_ingredient_shortage",
            electric_network_connected=True,
        )
        extra = dict(main, position=dict(x=6, y=0), unit_number=3, inventory={steel: 13, "copper-cable": 40})
        ex = Mock()
        ex.catalog.fingerprint = "c"
        ex.production_rows.state.return_value = dict(
            phase="verified",
            world_id="w",
            catalog_fingerprint="c",
            item=item,
            line=dict(entities=[main], tail=dict(chest=chest)),
        )
        obs = dict(
            world_id="w", inventory={steel: 41}, technologies={"rocket-silo": True}, entities=[main, extra, chest]
        )
        with (
            patch("factorio_agent.parallel_foundation.extend", return_value=(None, extra)),
            patch("factorio_agent.parallel_foundation.steel_batch", return_value={"type": "take_many"}) as collect,
        ):

            def step():
                return _foundation_steel(ex, obs, orbital={item: 45, steel: 25})

            action = step()
            self.assertEqual((action["type"], action["unit_number"], action["count"]), ("insert", 3, 7))
            collect.assert_not_called()
            obs["inventory"][steel] = 31
            self.assertEqual(step()["type"], "take_many")
            obs["inventory"][steel] = 32
            self.assertEqual(step()["count"], 7)
            extra["inventory"]["copper-cable"] = 19
            self.assertEqual(step()["type"], "take_many")

    def test_foundation_steel_leaves_payload_reserve_and_stops_at_target(self):
        from factorio_agent.handlers.rocket import _foundation_steel

        item, steel = "space-platform-foundation", "steel-plate"
        chest = dict(name="steel-chest", unit_number=1, position=dict(x=0, y=0), inventory={item: 47})
        machine = dict(
            name="assembling-machine-1",
            unit_number=2,
            position=dict(x=2, y=0),
            recipe=item,
            electric_network_connected=True,
            inventory={"copper-cable": 40, steel: 1},
            status_name="item_ingredient_shortage",
        )
        row = dict(
            phase="verified",
            world_id="w",
            catalog_fingerprint="c",
            item=item,
            line=dict(tail=dict(chest=chest), entities=[machine]),
        )
        ex = Mock()
        ex.catalog.fingerprint = "c"
        ex.catalog.recipe_for_product.return_value = dict(
            ingredients=[dict(name=item, amount=60), dict(name=steel, amount=20)]
        )
        ex.production_rows.state.return_value = row
        obs = dict(world_id="w", inventory={steel: 56}, technologies={"rocket-silo": True}, entities=[chest, machine])
        row["plan"] = dict(entities=[machine])
        machine.update(status_name="no_power", electric_network_id=7, electric_network_connected=False)
        ex.site.reconnect_machine.return_value = dict(type="build", name="small-electric-pole")
        ex.production_rows._board.return_value = {"blocks": {}}
        self.assertIsNone(_foundation_steel(ex, obs))
        ex.site.reconnect_machine.assert_not_called()
        ex.production_rows._board.return_value["blocks"]["production_row_" + item] = row["plan"]
        self.assertEqual(_foundation_steel(ex, obs)["name"], "small-electric-pole")
        ex.site.reconnect_machine.assert_called_once_with(ex.builder, obs, machine)
        machine.update(status_name="item_ingredient_shortage", electric_network_connected=True)
        del row["plan"]
        action = _foundation_steel(ex, obs)
        self.assertEqual((action["type"], action["count"]), ("insert", 36))
        row["phase"] = "build"
        self.assertIsNone(_foundation_steel(ex, obs))
        row["plan"] = {"assisted_inputs": {steel: {"kind": "crafter_input"}}}
        self.assertEqual(_foundation_steel(ex, obs)["count"], 36)
        row["phase"] = "verified"
        obs["inventory"][steel] = 20
        ex.bootstrap._take_output.return_value = dict(type="take_many", count=50)
        self.assertEqual(_foundation_steel(ex, obs)["type"], "take_many")
        self.assertTrue(ex.bootstrap._take_output.call_args.args[0]["feeding_foundation"])
        ex.bootstrap._take_output.return_value["count"] = 16
        self.assertIsNone(_foundation_steel(ex, obs))
        obs["inventory"][steel] = 100
        obs["inventory"][item] = 13
        self.assertIsNone(_foundation_steel(ex, obs))
        obs["inventory"][item] = 12
        self.assertEqual(_foundation_steel(ex, obs)["count"], 20)
        machine["electric_network_connected"] = False
        self.assertIsNone(_foundation_steel(ex, obs))
        machine["electric_network_connected"] = True
        self.assertIsNone(_foundation_steel(ex, dict(obs, world_id="other")))
        obs["launch"] = dict(delivery={})
        chest["inventory"][item] = 14
        self.assertEqual(_foundation_steel(ex, obs, orbital=True)["count"], 20)
        chest["inventory"][item] += 1
        self.assertIsNone(_foundation_steel(ex, obs, orbital=True))
        chest["inventory"].clear()
        obs["launch"]["delivery"]["loaded"] = {item: True}
        self.assertIsNone(_foundation_steel(ex, obs, orbital=True))

    def test_second_rocket_recovers_processors_and_stops_after_order(self):
        from factorio_agent.handlers import rocket

        ex = Mock()
        obs = dict(launch=dict(delivery={}), technologies={"rocket-silo": True})
        wait = dict(status="waiting", evidence=dict(item="processing-unit"))
        with (
            patch.object(rocket, "growth_turn", return_value=True),
            patch.object(rocket, "defense_upkeep_while_waiting", side_effect=lambda ex, obs, result: result),
            patch("factorio_agent.orbital_delivery.step", return_value=wait),
            patch("factorio_agent.circuit_split.share", return_value=None),
            patch("factorio_agent.electric_engine_supply.processing_iron", return_value=dict(type="insert")) as feed,
        ):
            self.assertEqual(rocket.orbital_step(ex, obs, {})["type"], "insert")
            obs["launch"]["delivery"]["ordered"] = True
            self.assertEqual(rocket.orbital_step(ex, obs, {}), wait)
            feed.assert_called_once()

    def test_no_second_payload_during_craft_or_after_order(self):
        from factorio_agent.handlers import rocket

        ex = Mock()
        stage = ex._rocket_launch.return_value.step
        with (
            patch.object(rocket, "growth_turn", return_value=True),
            patch.object(rocket, "defense_upkeep_while_waiting", side_effect=lambda ex, obs, result: result),
            patch.object(rocket, "_foundation_steel") as steel,
        ):
            obs = dict(crafting_queue=[dict(recipe="space-platform-starter-pack")])
            self.assertEqual(rocket.rocket_launch_step(ex, obs, {})["reason"], "rocket_launch_starter_pack_crafting")
            stage.assert_not_called()
            obs = dict(launch=dict(ordered=True), crafting_queue=None)
            for status in ("waiting", "succeeded"):
                stage.return_value = dict(status=status)
                self.assertEqual(rocket.rocket_launch_step(ex, obs, {}), stage.return_value)
            steel.assert_not_called()

    def test_silo_craft_does_not_trigger_a_second_bill(self):
        from factorio_agent.handlers import rocket

        ex = Mock()
        with (
            patch.object(rocket, "growth_turn", return_value=True),
            patch.object(rocket, "defense_upkeep_while_waiting", side_effect=lambda ex, obs, result: result),
        ):
            obs = dict(crafting_queue=[dict(recipe="rocket-silo")])
            self.assertEqual(rocket.rocket_silo_step(ex, obs, {})["reason"], "rocket_silo_crafting")
            ex._rocket_silo.assert_not_called()

    def test_launch_releases_research_priority_before_collecting_more_iron(self):
        from factorio_agent.handlers import rocket

        ex = Mock()
        obs = dict(technologies={"rocket-silo": True})
        ex._rocket_parts.return_value.step.return_value = dict(status="waiting", evidence=dict(item="processing-unit"))
        with (
            patch.object(rocket, "growth_turn", return_value=True),
            patch.object(rocket, "defense_upkeep_while_waiting", side_effect=lambda ex, obs, result: result),
            patch("factorio_agent.circuit_split.share", return_value=dict(type="configure_splitter")) as split,
            patch("factorio_agent.electric_engine_supply.processing_iron") as iron,
        ):
            self.assertEqual(rocket.rocket_parts_step(ex, obs, {})["type"], "configure_splitter")
            split.assert_called_once_with(ex.production_rows, obs)
            iron.assert_not_called()

    def test_every_launch_stage_can_restore_starved_processing_inputs(self):
        from factorio_agent.handlers import rocket

        ex = Mock()
        wait = dict(status="waiting", evidence=dict(item="processing-unit"))
        with (
            patch.object(rocket, "growth_turn", return_value=True),
            patch.object(rocket, "shared_upkeep") as upkeep,
            patch.object(rocket, "defense_upkeep_while_waiting", side_effect=lambda ex, obs, result: result),
            patch("factorio_agent.electric_engine_supply.processing_iron", return_value=None),
            patch("factorio_agent.handlers.research._circuit_iron", return_value=dict(type="insert")) as feed,
        ):
            for name in ("rocket_silo", "rocket_parts", "rocket_launch"):
                stage = getattr(ex, "_" + name).return_value.step
                stage.return_value = wait
                step = getattr(rocket, name + "_step")
                self.assertEqual(step(ex, {}, {})["type"], "insert")
                stage.return_value = dict(type="craft")
                self.assertEqual(step(ex, {}, {})["type"], "craft")
            self.assertEqual(feed.call_count, 3)
            upkeep.assert_not_called()


class FakeSite:
    def __init__(self, count=1):
        self.count, self.kept, self.allocated = count, [], []

    def allocate_candidates(self, kind, along, depth, *, name, count, returns_to_bus, world_id):
        self.allocated.append((kind, along, depth, name, count))
        blocks = []
        for index in range(min(count, self.count)):
            x0 = 100 + 20 * index
            rect = Rect(x0, 50, x0 + along, 50 + depth)
            tap = Rect(x0, 47, x0 + along, 50)  # tap band north of the block
            blocks.append(
                Allocation(
                    f"{name}#{index}",
                    kind,
                    "S",
                    0,
                    along,
                    depth,
                    rect,
                    "E",
                    "N",
                    tap,
                    "N",
                    "S",
                    (x0, 50.0 + depth),
                    False,
                )
            )
        return blocks

    def keep_only(self, prefix, keep, world_id=None):
        self.kept.append((prefix, keep))


class FakeBootstrap:
    """``_unreserved_stock_observation`` keeps every entity; ``ensure_item`` takes from a chest or reports."""

    def __init__(self):
        self.calls = []

    def _unreserved_stock_observation(self, obs, item):
        return obs

    def ensure_item(self, obs, item, count):
        self.calls.append((item, count))
        have = int((obs.get("inventory") or {}).get(item, 0))
        if have >= count:
            return {"status": "succeeded", "reason": "required inventory available"}
        for e in obs.get("entities", []):
            if e.get("name") == CHEST and e.get("inventory", {}).get(item):
                return {
                    "type": "take",
                    "name": CHEST,
                    "position": e["position"],
                    "item": item,
                    "count": min(50, count - have, e["inventory"][item]),
                    "reason": f"collect produced {item}",
                }
        return {"status": "blocked", "reason": "required item needs a production machine", "item": item}


def chest(item, count, x=10.5, unit=900):
    return {"name": CHEST, "position": {"x": x, "y": 0.5}, "unit_number": unit, "inventory": {item: count}}


def observation(**changes):
    obs = {
        "ok": True,
        "world_id": WORLD,
        "tick": 1000,
        "inventory": {},
        "entities": [
            {
                "name": "steam-engine",
                "position": {"x": 0.5, "y": 0.5},
                "energy": 10,
                "electric_network_id": 1,
                "unit_number": 1,
            },
            {
                "name": "small-electric-pole",
                "position": {"x": 3.5, "y": 0.5},
                "electric_network_id": 1,
                "unit_number": 2,
            },
        ],
        "enabled_recipes": {
            "rocket-silo": True,
            "pipe": True,
            "rocket-part": True,
            "space-platform-starter-pack": True,
        },
        "production": {},
    }
    obs.update(changes)
    return obs


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.catalog = catalog()
        self.board({})
        self.game = SimpleNamespace(
            cfg=SimpleNamespace(runtime_dir=self.root),
            query=Mock(
                return_value={
                    "ok": True,
                    "offered_watts": 9e6,
                    "demand_watts": 2e6,
                    "headroom_watts": 7e6,
                    "launch_peak_watts": 3.99e6,
                }
            ),
            backend="assisted",
        )
        self.builder = Mock()
        self.builder.ensure_plan.return_value = {"status": "succeeded"}
        self.bootstrap = FakeBootstrap()
        self.site = FakeSite()
        patches = (
            patch.object(rocket_stages, "connect_power_groups", return_value={"ok": True, "entities": []}),
            patch.object(rocket_stages, "preflight", return_value={"ok": True, "clear_obstacles": []}),
            patch.object(rocket_stages, "foreign_keepouts", return_value=[]),
        )
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.silo = rocket_stages.RocketSilo(self.game, self.builder, self.bootstrap, self.catalog, site=self.site)

    def board(self, blocks):
        path = self.root / "pcb-board.json"
        path.write_text(
            json.dumps(
                {
                    "world_id": WORLD,
                    "catalog_fingerprint": self.catalog.fingerprint,
                    "blocks": blocks,
                    "connections": [],
                }
            ),
            encoding="utf-8",
        )

    def placed(self):
        """The prepared state saved and the live silo row of its plan."""
        self.silo.step(observation(), {})
        state = self.silo.state()
        spot = state["layout"]["silo"]["position"]
        row = {
            "name": "rocket-silo",
            "type": "rocket-silo",
            "position": dict(spot),
            "unit_number": 77,
            "energy": 100,
            "electric_network_connected": True,
            "electric_network_id": 1,
            "recipe": "rocket-part",
            "rocket_parts": 0,
            "rocket_silo_status": "building_rocket",
            "inventory": {},
        }
        return state, row


class RocketSiloTests(Base):
    def test_full_district_uses_surveyed_land_between_parts_without_occupying_bus(self):
        site = Mock()
        site.world.return_value.free_rect.return_value = SimpleNamespace(free=True, resources={})
        inputs = ["processing-unit", "rocket-fuel", "low-density-structure"]
        blocks = {
            "production_row_" + item: dict(reserved_area=[[i, i], [i + 4, i + 4]])
            for i, item in zip((-90, 0, 90), inputs)
        }
        band = [[-30, -4], [30, 8]]
        board = dict(blocks=blocks, shared_main_bus=dict(reservations=[dict(area=band)]))
        sites = rocket_stages._silo_sites(site, observation(), board, inputs, 13, 2)
        self.assertEqual(len(sites), 2)
        for candidate in sites:
            self.assertEqual(candidate.tap_rect, Rect(2, 2, 3, 3))
            rect = candidate.rect
            self.assertFalse(rocket_stages.overlap([[rect.x0, rect.y0], [rect.x1, rect.y1]], band))
        site.world.return_value.free_rect.return_value.resources = {"coal": 1}
        self.assertFalse(rocket_stages._silo_sites(site, observation(), board, inputs, 13, 2))

    @patch("factorio_agent.concrete_supply.supplement")
    def test_power_wait_keeps_only_missing_concrete_in_production(self, supplement):
        ex = Mock()
        ex._rocket_silo.return_value.spec.return_value = dict(item="rocket-silo", silo_ingredients={"concrete": 1000})
        obs = dict(technologies={"rocket-silo": True}, inventory={"concrete": 200})
        wait = dict(status="waiting", reason="rocket_silo_power_headroom_short")
        self.assertIs(rocket_stages.silo_material(ex, obs, wait), supplement.return_value)
        supplement.assert_called_once_with(ex, obs, silo_need=800)
        obs["inventory"]["rocket-silo"] = 1
        self.assertIsNone(rocket_stages.silo_material(ex, obs, wait))

    def test_prepare_reserves_a_13x13_block_with_the_feed_side_on_the_tap_band(self):
        result = self.silo.prepare(observation())
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.site.allocated[0][:3], ("production", 13, 13))
        (x0, y0), (x1, y1) = result["layout"]["reserved_area"]
        self.assertEqual((x1 - x0, y1 - y0), (13, 13))
        silo = result["layout"]["silo"]
        self.assertEqual(silo["position"], {"x": x0 + 6.5, "y": y0 + 6.5})
        self.assertNotIn("recipe", silo)  # fixed recipe: never a recipe action
        ports = result["layout"]["feed_ports"]
        self.assertEqual(sorted(p["item"] for p in ports), ["low-density-structure", "processing-unit", "rocket-fuel"])
        self.assertTrue(all(p["position"]["y"] == y0 + 0.5 for p in ports), ports)  # north: the tap band
        self.assertEqual([e["name"] for e in result["plan"]["entities"]][-1], "rocket-silo")
        self.assertEqual(self.site.kept[-1], ("rocket_silo#", "rocket_silo#0"))

    def test_no_site_returns_site_needs_and_the_ladder_has_rungs_and_a_dry_run(self):
        self.site.count = 0
        result = self.silo.step(observation(), {})
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(plan_needs.from_result("rocket_silo", result)["kind"], "site")
        rungs = {r.name for r in remedy.ladder("rocket_silo")}
        self.assertTrue({"site:more_silo_blocks", "relax:narrow_silo_ring"} <= rungs)
        self.assertIn("rocket_silo", postmortem.DRY_RUN)
        self.assertIn("rocket_parts", postmortem.DRY_RUN)
        with remedy.applied({"rocket_silo_candidates": 99, "rocket_silo_ring": 0}):
            self.site.count = 1
            narrow = self.silo.prepare(observation())
        self.assertEqual(self.site.allocated[-1][1:3], (11, 11))  # ring clamps to RING_MIN
        self.assertEqual(self.site.allocated[-1][4], rocket_stages.CANDIDATES_MAX)
        self.assertTrue(narrow["ok"])

    def test_the_block_is_saved_and_published_before_the_first_action(self):
        obs = observation(entities=observation()["entities"] + [chest("steel-plate", 400)])
        result = self.silo.step(obs, {})
        self.assertEqual(result["type"], "take")
        self.assertEqual(result["item"], "steel-plate")
        board = json.loads((self.root / "pcb-board.json").read_text(encoding="utf-8"))
        self.assertIn("rocket_silo", board["blocks"])
        self.assertTrue(self.silo.state()["power"]["ok"])

    def test_missing_ingredient_is_a_named_wait_with_item_producer_and_claims(self):
        obs = observation(inventory={"steel-plate": 1000, "pipe": 100})
        result = self.silo.step(obs, {})
        self.assertEqual(result["status"], "waiting")
        self.assertEqual(result["reason"], "rocket_silo_waits_for_processing_unit")
        evidence = result["evidence"]
        self.assertEqual((evidence["item"], evidence["need"]), ("processing-unit", 200))
        # Processing units are a `produce` row with a fluid input since the fluid rows landed.
        self.assertEqual(evidence["producer"], "produce")
        self.assertEqual(evidence["producer_status"], "wired")
        self.assertEqual(evidence["needs"]["steel-plate"], 1000)

    def test_pipes_are_hand_crafted_from_plates_and_the_silo_once_everything_is_carried(self):
        obs = observation(inventory={"steel-plate": 1000, "processing-unit": 200})
        obs["entities"].append(chest("iron-plate", 80))
        result = self.silo.step(obs, {})
        self.assertEqual((result["type"], result["item"]), ("take", "iron-plate"))
        held = {"steel-plate": 1000, "processing-unit": 200, "iron-plate": 100}
        self.silo.step(observation(inventory=held), {})
        self.assertEqual(self.bootstrap.calls[-1], ("rocket-silo", 1))  # the craft goes through ensure_item

    def test_published_row_stops_large_hand_crafts(self):
        self.board({"production_row_pipe": {"ports": [{"direction": "output", "item": "pipe", "name": CHEST}]}})
        obs = observation(inventory={"steel-plate": 1000, "processing-unit": 200, "iron-plate": 100})
        result = self.silo.step(obs, {})
        self.assertEqual(result["reason"], "rocket_silo_waits_for_pipe")
        self.assertEqual(result["evidence"]["producer_status"], "published_stock")

    def test_silo_collects_only_released_plate_stock_from_belts(self):
        obs = observation()
        belt = dict(name="transport-belt", unit_number=55, position=dict(x=1.5, y=2.5))
        belt["belt_inventory"] = {"steel-plate": 8}
        obs["entities"].extend([belt, dict(belt, unit_number=56, position=dict(x=2.5, y=2.5))])
        released = dict(belt, takeable_belt_inventory={"steel-plate": 6})
        self.bootstrap._unreserved_stock_observation = Mock(return_value={"entities": [released]})
        self.bootstrap.ensure_item = Mock(return_value={"type": "take_many", "item": "steel-plate"})
        supply = rocket_stages.StageSupply(self.bootstrap, self.catalog, self.root)
        result = supply.next(obs, "rocket-silo", 1, stage="rocket_silo")
        self.assertEqual(result["type"], "take_many")
        self.bootstrap.ensure_item.assert_called_once_with(obs, "steel-plate", 6)
        released.pop("takeable_belt_inventory")
        self.assertEqual(supply.stock(obs, "steel-plate"), 8)

    def test_belt_output_rows_feed_their_consumer_and_are_never_collected(self):
        # A belt row (produce tail.mode == "belt") publishes a port without a chest name.
        belt = {"direction": "output", "item": "pipe", "position": {"x": 10.5, "y": 0.5}, "facing": 4}
        pu = dict(belt, item="processing-unit")
        self.board({"production_row_pipe": {"ports": [belt]}, "production_row_pu": {"ports": [pu]}})
        on_belt = {"name": "transport-belt", "position": {"x": 10.5, "y": 0.5}, "unit_number": 5}
        on_belt["belt_inventory"] = {"pipe": 8, "processing-unit": 8}
        obs = observation(inventory={"steel-plate": 1000, "processing-unit": 200})
        obs["entities"] += [on_belt, chest("iron-plate", 100)]
        result = self.silo.step(obs, {})
        # pipes are not capped by the belt row: their plates are collected for a hand craft
        self.assertEqual((result["type"], result["item"]), ("take", "iron-plate"))
        result = self.silo.step(observation(inventory={"steel-plate": 1000, "iron-plate": 100}), {})
        self.assertEqual(result["reason"], "rocket_silo_waits_for_processing_unit")
        self.assertEqual(result["evidence"]["producer_status"], "belt_row_only")
        row = rocket_stages.receipt(self.root, observation(), self.catalog)["rocket_silo"]
        statuses = {m["item"]: m["status"] for m in row["missing"]}
        self.assertEqual(statuses["processing-unit"], "belt_row_only")
        taken = [c for c in self.bootstrap.calls if c[0] in ("pipe", "processing-unit")]
        self.assertEqual(taken, [])  # nothing is taken off a belt row's port

    def test_power_shortfall_waits_and_reaches_the_receipt(self):
        self.game.query.return_value = {"ok": True, "offered_watts": 1e6, "demand_watts": 9.5e5, "headroom_watts": 5e4}
        result = self.silo.step(observation(), {})
        self.assertEqual(result["reason"], "rocket_silo_power_headroom_short")
        self.assertGreater(result["evidence"]["short_watts"], 0)
        self.assertEqual(self.silo.step(observation(), {})["reason"], "rocket_silo_power_headroom_short")
        self.assertEqual(self.game.query.call_count, 1)  # rechecked after POWER_RECHECK_TICKS only
        row = rocket_stages.receipt(self.root, observation(), self.catalog)["rocket_silo"]
        self.assertGreater(row["power_short_watts"], 0)
        body = self.game.query.call_args[0][0]
        self.assertNotIn("PAYLOAD", body)
        self.assertNotIn("--", " ".join(_without_line_comments(line) for line in body.splitlines()))

    def test_carried_silo_is_built_and_proved_on_a_fresh_observation(self):
        state, row = self.placed()
        self.builder.ensure_plan.return_value = {"type": "build", "name": "rocket-silo"}
        self.assertEqual(self.silo.step(observation(inventory={"rocket-silo": 1}), {})["type"], "build")
        self.builder.ensure_plan.return_value = {"status": "succeeded"}
        obs = observation()
        obs["entities"].append(row)
        result = self.silo.step(obs, {})
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(self.silo.proof(obs)["recipe"], "rocket-part")
        for change in ({"energy": 0}, {"electric_network_connected": False}, {"recipe": None}):
            fresh = observation()
            fresh["entities"].append(dict(row, **change))
            self.assertIsNone(self.silo.proof(fresh), change)
        moved = observation()
        moved["entities"].append(dict(row, position={"x": 0.5, "y": 0.5}))
        self.assertIsNone(self.silo.proof(moved))

    def test_world_change_blocks(self):
        self.placed()
        result = self.silo.step(observation(world_id="other"), {})
        self.assertEqual(result["status"], "blocked")


class RocketPartsTests(Base):
    def setUp(self):
        super().setUp()
        self.state, self.row = self.placed()
        self.parts = rocket_feed.RocketParts(self.game, self.builder, self.bootstrap, self.catalog, self.silo)

    def obs(self, carried=None, **row):
        obs = observation(inventory=carried or {})
        obs["entities"].append(dict(self.row, **row))
        return obs

    def test_hand_feed_moves_carried_stacks_into_the_crafter_input(self):
        result = self.parts.step(self.obs({"processing-unit": 120, "rocket-fuel": 30}, rocket_parts=10), {})
        self.assertEqual(result["type"], "feed_rocket_silo")
        rocket_feed.validate_feed(result)
        items = {r["item"]: r["count"] for r in result["items"]}
        self.assertEqual(items, {"processing-unit": 40, "rocket-fuel": 20})  # 40 parts left; a fuel stack is 20
        self.assertEqual(result["unit_number"], 77)

    def test_a_half_full_input_is_not_topped_up_and_the_next_item_is_collected(self):
        obs = self.obs({"processing-unit": 50}, inventory={"processing-unit": 60})
        obs["entities"].append(chest("low-density-structure", 50))
        result = self.parts.step(obs, {})
        self.assertEqual((result["type"], result["item"]), ("take", "low-density-structure"))

    def test_wait_names_the_missing_ingredient_and_its_producer(self):
        result = self.parts.step(self.obs(), {})
        self.assertEqual(result["status"], "waiting")
        self.assertEqual(result["reason"], "rocket_parts_waits_for_low_density_structure")
        # The producer is the rocket bill's classification of the item (rocket_plan.classify).
        from factorio_agent import rocket_plan

        bill = rocket_plan.rocket_bill(self.catalog, researched=())
        row = next(r for r in bill["items"] if r["item"] == "low-density-structure")
        self.assertEqual(result["evidence"]["producer"], row["producer"]["capability"])
        self.assertNotEqual(result["evidence"]["producer"], "unknown")

    def test_everything_delivered_waits_for_the_silo(self):
        full = {"processing-unit": 50, "low-density-structure": 50, "rocket-fuel": 50}
        result = self.parts.step(self.obs(inventory=full), {})
        self.assertEqual(result["reason"], "rocket_parts_silo_crafting")

    def test_the_rocket_sequence_and_rocket_ready(self):
        self.assertEqual(
            self.parts.step(self.obs(rocket_silo_status="doors_opening"), {})["reason"],
            "rocket_parts_rocket_being_prepared",
        )
        ready = self.obs(rocket_silo_status="rocket_ready", rocket_parts=0)
        self.assertEqual(self.parts.step(ready, {})["status"], "succeeded")
        self.assertEqual(self.parts.proof(ready)["rocket_silo_status"], "rocket_ready")
        self.assertIsNone(self.parts.proof(self.obs(rocket_parts=50)))  # a counter is no proof, the status is

    def test_wait_versus_spend_prefers_the_hand_feed_for_one_rocket(self):
        per = {"processing-unit": 1, "low-density-structure": 1, "rocket-fuel": 1}
        stacks = {"processing-unit": 100, "low-density-structure": 50, "rocket-fuel": 20}
        self.assertEqual(rocket_feed.feed_choice(50, per, stacks, 120)["mode"], "hand")
        self.assertEqual(rocket_feed.feed_choice(500, per, stacks, 120)["mode"], "belt")
        self.assertEqual(rocket_feed.feed_choice(500, per, stacks, None)["mode"], "hand")

    def test_belt_feed_is_planned_from_free_belt_ports_published_then_built(self):
        ports = [
            {"direction": "output", "item": item, "position": {"x": 200.5 + i, "y": 0.5}, "facing": 8}
            for i, item in enumerate(("processing-unit", "low-density-structure", "rocket-fuel"))
        ]
        board = json.loads((self.root / "pcb-board.json").read_text(encoding="utf-8"))
        board["blocks"]["rows"] = {"ports": ports}
        (self.root / "pcb-board.json").write_text(json.dumps(board), encoding="utf-8")
        route = {
            "ok": True,
            "entities": [{"name": "transport-belt", "position": {"x": 300.5, "y": 0.5}, "direction": 8}],
        }
        with (
            patch.object(rocket_feed, "plan_connection", return_value=route),
            patch.object(rocket_feed, "preflight", return_value={"ok": True, "clear_obstacles": []}),
            patch.object(
                rocket_feed, "feed_choice", return_value={"mode": "belt", "hand_seconds": 1, "belt_seconds": 0}
            ),
        ):
            self.builder.ensure_plan.return_value = {"type": "build", "name": "inserter"}
            result = self.parts.step(self.obs(), {})
        self.assertEqual(result["type"], "build")
        board = json.loads((self.root / "pcb-board.json").read_text(encoding="utf-8"))
        self.assertEqual(len(board["blocks"]["rocket_silo"]["ports"]), 3)
        self.assertEqual({c["owner"] for c in board["connections"]}, {"rocket_silo"})

    def test_unknown_feed_outcome_is_reconciled_from_the_observation_never_replayed(self):
        jobs = {
            "silo": {
                "key": "silo",
                "world_id": WORLD,
                "capability": "rocket_silo",
                "parameters": {},
                "status": "succeeded",
                "reason": "",
                "created_tick": 0,
                "last_tick": 0,
            }
        }
        (self.root / "jobs.json").write_text(
            json.dumps({"schema_version": 2, "jobs": jobs, "world_id": WORLD, "last_tick": 0}), encoding="utf-8"
        )
        live = self.obs({"processing-unit": 50, "low-density-structure": 50, "rocket-fuel": 20})

        class Game:
            def __init__(self):
                self.observation, self.actions, self.lose = live, [], True

            def observe(self):
                return json.loads(json.dumps(self.observation))

            def act(self, action):
                self.actions.append(action)
                if self.lose:
                    raise TimeoutError("feed outcome unknown")
                return {"ok": True, "moved": 1, "status": "succeeded"}

            def save(self):
                pass

        parts = self.parts

        class Executor:
            def step(self, capability, obs, parameters=None):
                return parts.step(obs, parameters)

            def proof(self, capability, obs, result, parameters=None):
                return parts.proof(obs)

        game = Game()
        submit(self.root, game, Request("parts", WORLD, 1000, "rocket_parts"))
        with self.assertRaises(TimeoutError):
            run_slice(self.root, game, Executor(), "parts")
        job = Ledger(self.root).data["jobs"]["parts"]
        self.assertEqual(job["reason"], "action_outcome_unknown_reconcile_required")
        self.assertEqual(job["pending_action"]["type"], "feed_rocket_silo")
        with self.assertRaisesRegex(ValueError, "known blocked"):
            control(self.root, game, "parts", "retry")
        control(self.root, game, "parts", "reconcile")
        # The feed did happen: the silo input holds the items, the actor no longer carries them.
        moved = {"processing-unit": 50, "low-density-structure": 50, "rocket-fuel": 20}
        silo_row = dict(self.row, inventory=moved)
        game.observation = dict(live, inventory={}, entities=observation()["entities"] + [silo_row])
        game.lose = False
        run_slice(self.root, game, Executor(), "parts", seconds=0.001)
        self.assertEqual(len(game.actions), 1)  # replanned from the observation: nothing to feed again
        job = Ledger(self.root).data["jobs"]["parts"]
        self.assertTrue(job["reason"].startswith("rocket_parts_"), job["reason"])


class FeedEnvelopeTests(unittest.TestCase):
    def action(self, **changes):
        action = {
            "type": "feed_rocket_silo",
            "name": "rocket-silo",
            "position": {"x": 10.5, "y": 10.5},
            "unit_number": 7,
            "world_id": WORLD,
            "items": [{"item": "processing-unit", "count": 10}],
        }
        action.update(changes)
        return action

    def test_malformed_envelopes_fail_before_native_io(self):
        game = SimpleNamespace(query=Mock(), expected_world=WORLD, backend="assisted")
        for change in (
            {"items": []},
            {"items": [{"item": "x", "count": 0}]},
            {"items": [{"item": "x", "count": 1}, {"item": "x", "count": 1}]},
            {"unit_number": True},
            {"world_id": "other"},
            {"position": {"x": float("nan"), "y": 0}},
            {"extra": 1},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                rocket_feed.execute_feed_silo(game, self.action(**change))
        game.query.assert_not_called()

    def test_an_inconsistent_receipt_is_an_unknown_outcome(self):
        game = SimpleNamespace(
            query=Mock(
                return_value={
                    "ok": True,
                    "moved": 5,
                    "status": "succeeded",
                    "items": [{"item": "processing-unit", "moved": 4}],
                }
            ),
            expected_world=WORLD,
            backend="assisted",
        )
        with self.assertRaisesRegex(RuntimeError, "reconcile"):
            rocket_feed.execute_feed_silo(game, self.action())

    def test_world_bound_game_dispatches_the_feed(self):
        from factorio_agent.runtime import WorldBoundGame

        game = WorldBoundGame.__new__(WorldBoundGame)
        game.expected_world, game.backend = WORLD, "assisted"
        game.query = Mock(
            return_value={
                "ok": True,
                "moved": 0,
                "status": "waiting",
                "items": [{"item": "processing-unit", "moved": 0}],
            }
        )
        game._record_action = Mock(side_effect=lambda action, result: result)
        self.assertEqual(game.act(self.action())["moved"], 0)
        self.assertEqual(game._record_action.call_count, 1)


# Lua bodies that may run in the game: none writes a part counter, a silo status, research or items out of nothing.
FORBIDDEN = (
    r"\.rocket_parts\s*=[^=]",
    r"\.rocket_silo_status\s*=[^=]",
    r"apply_starter_pack",
    r"create_entity",
    r"\.researched\s*=[^=]",
    r"set_research",
    r"inv\.insert",
    r"products_finished\s*=[^=]",
    r"crafting_progress\s*=[^=]",
    r"\.insert_fluid",
)


class OrbitalTests(unittest.TestCase):
    def test_feed_again_and_resume_after_first_loading_payment(self):
        from factorio_agent.orbital_delivery import step

        ex = Mock()
        self.assertEqual(step(ex, {})["status"], "blocked")
        launch = dict(
            status="succeeded",
            ordered=True,
            platform_hub_valid=True,
            baseline=0,
            rockets_launched=1,
            platform_index=4,
            silo_unit_number=9,
        )
        obs = dict(launch=launch, inventory={})
        silo = dict(unit_number=9, position=dict(x=2, y=3))
        ex._rocket_silo.return_value.silo.return_value = (silo, {})
        ex._rocket_parts.return_value.step.return_value = dict(type="feed_silo")
        self.assertEqual(step(ex, obs)["type"], "feed_silo")
        silo["rocket_silo_status"] = "rocket_ready"
        launch["delivery"] = dict(loaded={"asteroid-collector": True})
        supply = ex._rocket_launch.return_value.supply
        supply.next.return_value = dict(type="craft")
        self.assertEqual(step(ex, obs)["type"], "craft")
        supply.next.assert_called_once_with(obs, "crusher", 1, stage="orbital_delivery", collect_top=True)
        obs["inventory"]["crusher"] = 1
        self.assertEqual(step(ex, obs)["type"], "craft")
        supply.next.assert_called_with(obs, "space-platform-foundation", 27, stage="orbital_delivery", collect_top=True)
        obs["enabled_recipes"] = {"solar-panel": True}
        self.assertEqual(step(ex, obs)["type"], "craft")
        supply.next.assert_called_with(obs, "solar-panel", 1, stage="orbital_delivery", collect_top=True)
        obs["inventory"]["solar-panel"] = 1
        obs["inventory"]["space-platform-foundation"] = 17
        self.assertEqual(step(ex, obs)["type"], "craft")
        supply.next.assert_called_with(obs, "space-platform-foundation", 27, stage="orbital_delivery", collect_top=True)
        obs["inventory"]["space-platform-foundation"] = 27
        self.assertEqual(step(ex, obs)["type"], "craft")
        supply.next.assert_called_with(obs, "inserter", 1, stage="orbital_delivery", collect_top=True)
        obs["inventory"]["inserter"] = 1
        obs["enabled_recipes"] = {}
        self.assertEqual(step(ex, obs)["reason"], "orbital_waiting_for_solar_energy")
        obs["enabled_recipes"]["solar-panel"] = True
        self.assertEqual(step(ex, obs)["platform_index"], 4)


class NoGrantTests(unittest.TestCase):
    def test_new_bodies_grant_nothing_and_survive_the_one_line_form(self):
        bodies = {
            "feed": rocket_feed.FEED_SILO_LUA,
            "power": rocket_stages.POWER_LUA,
            "cargo": CARGO_LUA,
            "launch": LAUNCH_LUA,
            "observe_launch": OBSERVE_LAUNCH_LUA,
        }
        for name, body in bodies.items():
            one_line = " ".join(_without_line_comments(line) for line in body.splitlines())
            with self.subTest(body=name):
                self.assertNotIn("--", one_line)
                for pattern in FORBIDDEN:
                    self.assertIsNone(re.search(pattern, body), pattern)
        self.assertNotIn("insert", rocket_stages.POWER_LUA)
        self.assertNotIn("remove", rocket_stages.POWER_LUA)


def _lua_tools(lua):
    def table(v):
        if isinstance(v, dict):
            return lua.table_from({k: table(a) for k, a in v.items()})
        if isinstance(v, list):
            return lua.table_from([table(a) for a in v])
        return v

    def decode(v):
        if not hasattr(v, "items"):
            return v
        keys = list(v.keys())
        if keys and all(type(k) is int for k in keys) and sorted(keys) == list(range(1, len(keys) + 1)):
            return [decode(v[i]) for i in range(1, len(keys) + 1)]
        return {k: decode(a) for k, a in v.items()}

    lua.globals().helpers = lua.table_from({"json_to_table": lambda raw: table(json.loads(raw))})
    return decode


def _one_line(body):
    return "return (function() " + " ".join(_without_line_comments(line) for line in body.splitlines()) + " end)()"


@unittest.skipUnless(LuaRuntime, "optional Lua runtime: pip install lupa")
class NativeFeedTests(unittest.TestCase):
    def setUp(self):
        self.lua = LuaRuntime(unpack_returned_tuples=True)
        self.decode = _lua_tools(self.lua)
        self.lua.execute(
            """
d={world_id="w"};f={};s={};defines={inventory={crafter_input=2}}
function success(t) t=t or {};t.ok=true;return t end
function failure(r) return {ok=false,reason=r} end
carried={["processing-unit"]=30,["rocket-fuel"]=5,["iron-plate"]=9}
inside={}
cap={["processing-unit"]=100,["rocket-fuel"]=20}
inv={valid=true}
function inv.get_item_count(spec) return carried[spec.name] or 0 end
function inv.remove(spec) local n=math.min(spec.count,carried[spec.name] or 0);carried[spec.name]=(carried[spec.name] or 0)-n;return n end
dest={valid=true}
function dest.insert(spec) local room=(cap[spec.name] or 0)-(inside[spec.name] or 0);local n=math.min(spec.count,room)
 if n>0 then inside[spec.name]=(inside[spec.name] or 0)+n end;return math.max(n,0) end
function dest.remove(spec) inside[spec.name]=(inside[spec.name] or 0)-spec.count;return spec.count end
recipe={ingredients={{type="item",name="processing-unit",amount=1},{type="item",name="low-density-structure",amount=1},{type="item",name="rocket-fuel",amount=1}}}
silo={valid=true,type="rocket-silo",force=f,unit_number=7,rocket_parts=12}
function silo.get_recipe() return recipe end
function silo.get_inventory(i) if i==defines.inventory.crafter_input then return dest end end
a={valid=true,force=f,get_main_inventory=function() return inv end,can_reach_entity=function() return true end}
function target(p,name) return silo end
"""
        )

        def query(body):
            return self.decode(self.lua.execute(_one_line(body)))

        self.game = SimpleNamespace(query=query, expected_world="w", backend="assisted")

    def action(self, items):
        return {
            "type": "feed_rocket_silo",
            "name": "rocket-silo",
            "position": {"x": 1.5, "y": 1.5},
            "unit_number": 7,
            "world_id": "w",
            "items": items,
        }

    def test_moves_exactly_what_the_input_accepts_and_charges_the_actor(self):
        receipt = rocket_feed.execute_feed_silo(
            self.game, self.action([{"item": "processing-unit", "count": 30}, {"item": "rocket-fuel", "count": 5}])
        )
        self.assertEqual(receipt["moved"], 35)
        self.assertEqual(receipt["rocket_parts"], 12)  # read, never written
        self.assertEqual(self.lua.eval('carried["processing-unit"]'), 0)
        self.assertEqual(self.lua.eval('inside["rocket-fuel"]'), 5)
        self.lua.execute('cap["rocket-fuel"]=7;carried["rocket-fuel"]=5')
        receipt = rocket_feed.execute_feed_silo(self.game, self.action([{"item": "rocket-fuel", "count": 5}]))
        self.assertEqual(receipt["moved"], 2)
        self.assertEqual(self.lua.eval('carried["rocket-fuel"]'), 3)
        self.assertEqual(self.lua.eval("silo.rocket_parts"), 12)

    def test_refuses_foreign_items_a_changed_silo_and_a_changed_world(self):
        self.assertEqual(
            rocket_feed.execute_feed_silo(self.game, self.action([{"item": "iron-plate", "count": 9}]))["reason"],
            "rocket_feed_item_not_an_ingredient:iron-plate",
        )
        self.assertEqual(self.lua.eval('carried["iron-plate"]'), 9)
        self.lua.execute("silo.unit_number=8")
        self.assertEqual(
            rocket_feed.execute_feed_silo(self.game, self.action([{"item": "processing-unit", "count": 1}]))["reason"],
            "rocket_silo_changed",
        )
        self.lua.execute('silo.unit_number=7;d.world_id="other"')
        self.assertEqual(
            rocket_feed.execute_feed_silo(self.game, self.action([{"item": "processing-unit", "count": 1}]))["reason"],
            "rocket_feed_world_changed",
        )


@unittest.skipUnless(LuaRuntime, "optional Lua runtime: pip install lupa")
class NativePowerTests(unittest.TestCase):
    def test_power_query_reads_offered_and_requested_power(self):
        lua = LuaRuntime(unpack_returned_tuples=True)
        decode = _lua_tools(lua)
        lua.execute(
            """
f={};game={tick=5}
flow={primary_output=100000,secondary_output=0,solar_output=0,primary_demand=40000,secondary_demand=0,consumption_satisfaction=1}
net={valid=true,flow_last_tick=flow}
pole={valid=true,force=f,electric_network={parent_network=net}}
prototypes={entity={["rocket-silo"]={active_energy_usage=66500}}}
function target(p,name) return pole end
"""
        )
        body = rocket_stages.power_payload(
            rocket_stages.POWER_LUA,
            {"position": {"x": 1.5, "y": 1.5}, "name": "small-electric-pole", "silo": "rocket-silo"},
        )
        result = decode(lua.execute(_one_line(body)))
        self.assertTrue(result["ok"])
        self.assertEqual(result["headroom_watts"], 60000 * 60)
        self.assertEqual(result["launch_peak_watts"], 66500 * 60)


@unittest.skipUnless(LuaRuntime, "optional Lua runtime: pip install lupa")
class NativeLaunchTests(unittest.TestCase):
    def setUp(self):
        self.lua = LuaRuntime(unpack_returned_tuples=True)
        self.decode = _lua_tools(self.lua)
        self.lua.execute(
            """
storage={}
d={world_id="w"};game={tick=100};s={name="nauvis"}
defines={rocket_silo_status={rocket_ready=13,building_rocket=1},inventory={rocket_silo_rocket=5},cargo_destination={space_platform=3}}
function success(t) t=t or {};t.ok=true;return t end
function failure(r) return {ok=false,reason=r} end
calls={create=0,launch=0,apply=0}
unlocked=true
platform={valid=true,index=4,hub=nil,state=1}
function platform.apply_starter_pack() calls.apply=calls.apply+1 end
f={rockets_launched=0,technologies={["rocket-silo"]={researched=true}}}
function f.is_space_platforms_unlocked() return unlocked end
function f.create_space_platform(spec) calls.create=calls.create+1;return platform end
carried={["space-platform-starter-pack"]=1}
inv={valid=true}
function inv.get_item_count(name) return carried[name] or 0 end
function inv.remove(spec) local n=math.min(spec.count,carried[spec.name] or 0);carried[spec.name]=(carried[spec.name] or 0)-n;return n end
cargo_items={}
cargo={valid=true}
function cargo.get_contents() local out={};for k,v in pairs(cargo_items) do out[#out+1]={name=k,count=v} end;return out end
function cargo.get_item_count(name) return cargo_items[name] or 0 end
function cargo.insert(spec) cargo_items[spec.name]=(cargo_items[spec.name] or 0)+spec.count;return spec.count end
function cargo.remove(spec) cargo_items[spec.name]=(cargo_items[spec.name] or 0)-spec.count;return spec.count end
silo={valid=true,type="rocket-silo",unit_number=9,rocket_silo_status=13,rocket_parts=0}
silo.force=f
function silo.get_inventory(i) if i==defines.inventory.rocket_silo_rocket then return cargo end end
function silo.launch_rocket(dest) calls.launch=calls.launch+1;calls.dest=dest;return true end
a={valid=true,force=f,get_main_inventory=function() return inv end}
function target(p,name) return silo end
"""
        )

    def run_launch(self, kind="launch", **fields):
        game = DeterministicGame.__new__(DeterministicGame)
        game.backend = "assisted"
        captured = {}
        game.query = lambda body: captured.setdefault("body", body) and {"ok": True}
        game._record_action = lambda action, result: result
        game.act({**fields, "type": kind, "position": {"x": 1.5, "y": 1.5}, "name": "rocket-silo"})
        return self.decode(self.lua.execute(_one_line(captured["body"])))

    def test_guard_kit_keeps_ground_reserve_and_needs_exact_freighter_delivery(self):
        from factorio_agent.freighter_guard import SURVEY, KIT

        self.assertEqual(sum(KIT.values()), 50)
        self.lua.execute("""
defines.inventory.hub_main=6
defines.cargo_destination.station=1
d.first_rocket_launch={platform=platform}
guard={valid=true,index=5,space_location={name="nauvis"},hub={valid=true,unit_number=12,force=f}}
d.vulcanus_freighter={ordered=true,baseline=1,platform=guard,silo_unit_number=9}
f.rockets_launched=2
stock={}
function guard.hub.get_inventory(i) return {valid=true,get_item_count=function(v) return stock[v.name] or 0 end} end
ammo="piercing-rounds-magazine"
prototypes={item={[ammo]={magazine_size=10}}}
inv[1]={valid_for_read=true,name=ammo,quality={name="normal"},count=26,ammo=9}
carried={["space-platform-foundation"]=25,["gun-turret"]=4,["fast-inserter"]=4,["solar-panel"]=1,[ammo]=26}
function inv.get_item_count(v) return carried[v.name] or 0 end
function cargo.get_item_count(v) return cargo_items[v.name] or 0 end
function cargo.get_contents()
 local out={}
 for k,n in pairs(cargo_items) do table.insert(out,{name=k,count=n,quality="normal"}) end
 return out
end
""")

        def send(hub=12):
            return self.run_launch("freighter_guard_kit", world_id="w", hub=hub, platform_index=5, launches=2)["reason"]

        self.assertEqual(send(13), "guard_order_changed")
        for _ in range(4):
            self.assertEqual(send(), "orbital_item_loaded")
        self.assertEqual(send(), "guard_partial_magazine")
        self.lua.execute("inv[1].ammo=10;inv[1].count=25")
        self.assertEqual(send(), "guard_reserve_changed")
        self.lua.execute("inv[1].count=26")
        self.assertEqual(send(), "orbital_item_loaded")
        self.assertEqual(self.lua.eval("carried[ammo]"), 10)
        self.assertEqual(send(), "orbital_launch_ordered")
        self.assertTrue(self.lua.eval("calls.dest.station==guard.hub"))
        self.assertEqual(send(), "guard_order_changed")
        self.lua.execute("f.rockets_launched=3;stock=cargo_items;stock[ammo]=15")
        self.assertEqual(self.lua.execute(SURVEY)["status"], "in_transit")
        self.lua.execute("stock[ammo]=16")
        self.assertEqual(self.lua.execute(SURVEY)["status"], "succeeded")
        self.lua.execute("guard.hub.unit_number=13")
        self.assertEqual(self.lua.execute(SURVEY)["reason"], "guard_hub_changed")

    def test_orbital_delivery_pays_once_and_needs_both_hub_deltas(self):
        from factorio_agent import orbital_delivery

        self.run_launch()
        self.lua.execute("""
defines.inventory.hub_main=6
defines.cargo_destination.station=1
platform.hub={valid=true}
function silo.launch_rocket(dest)
 calls.launch=calls.launch+1;calls.dest=dest
 return dest.type==defines.cargo_destination.station and dest.station==platform.hub
end
hub_stock={crusher=2}
function platform.hub.get_inventory(i) return {get_item_count=function(v) return hub_stock[v.name] or 0 end} end
f.rockets_launched=1
carried={inserter=1,["asteroid-collector"]=1,crusher=1,["solar-panel"]=1}
cargo_items={}
function inv.get_item_count(i) return carried[i.name] or 0 end
function cargo.get_item_count(i) return cargo_items[i.name] or 0 end
function cargo.get_contents()
 local result={}
 for k,n in pairs(cargo_items) do if n>0 then table.insert(result,{name=k,count=n,quality="normal"}) end end
 return result
end
""")

        def send(index=4):
            return self.run_launch("orbital_delivery", platform_index=index)["reason"]

        def observe():
            return dict(tick=110, launch=self.decode(self.lua.execute(_one_line(OBSERVE_LAUNCH_LUA))))

        self.assertEqual(send(3), "orbital_destination_changed")
        self.lua.execute("cargo_items.coal=1")
        self.assertEqual(send(), "orbital_cargo_conflict")
        self.lua.execute("cargo_items={}")
        self.assertEqual(send(), "orbital_item_loaded")
        self.assertEqual(send(), "orbital_item_loaded")
        self.assertEqual(send(), "orbital_item_loaded")
        self.assertEqual(send(), "orbital_item_missing")
        self.lua.execute('carried["space-platform-foundation"]=27')
        self.lua.execute("original=cargo.insert;cargo.insert=function(q) cargo_items[q.name]=3;return 3 end")
        self.assertEqual(send(), "orbital_insert_failed")
        self.assertEqual(self.lua.eval('carried["space-platform-foundation"]'), 27)
        self.assertEqual(self.lua.eval('cargo_items["space-platform-foundation"]'), 0)
        self.lua.execute("cargo.insert=original")
        self.assertEqual(send(), "orbital_item_loaded")
        self.assertEqual(send(), "orbital_item_loaded")
        self.assertEqual(self.decode(self.lua.eval("carried")), dict.fromkeys(orbital_delivery.PAYLOAD, 0))
        self.assertEqual(send(), "orbital_launch_ordered")
        self.assertEqual(send(), "orbital_in_transit")
        self.assertEqual(self.lua.eval("calls.launch"), 2)
        self.assertEqual(self.lua.eval("calls.create"), 1)
        self.lua.execute('f.rockets_launched=2;hub_stock["asteroid-collector"]=1')
        self.assertIsNone(orbital_delivery.proof(observe()))
        self.assertEqual(orbital_delivery.step(None, observe())["status"], "waiting")
        self.lua.execute("hub_stock.crusher=3")
        self.assertIsNone(orbital_delivery.proof(observe()))
        self.lua.execute('hub_stock["solar-panel"]=1;hub_stock["space-platform-foundation"]=17')
        self.assertIsNone(orbital_delivery.proof(observe()))
        self.lua.execute('hub_stock["space-platform-foundation"]=27;hub_stock.inserter=1')
        self.assertEqual(orbital_delivery.step(None, observe())["status"], "succeeded")
        self.assertIsNone(orbital_delivery.proof(observe(), workshop=True))

        def workshop():
            return self.run_launch("orbital_workshop", platform_index=4)["reason"]

        self.assertEqual(workshop(), "workshop_previous_delivery_missing")
        self.lua.execute(
            'd.orbital_collection={site={platform_index=4}};cargo_items={};carried={inserter=6,["assembling-machine-2"]=1,["solar-panel"]=5,["space-platform-foundation"]=27,["iron-plate"]=100}'
        )
        for _ in orbital_delivery.WORKSHOP:
            self.assertEqual(workshop(), "orbital_item_loaded")
        self.assertEqual(workshop(), "orbital_launch_ordered")
        self.assertEqual(workshop(), "orbital_in_transit")
        self.assertEqual(observe()["launch"]["delivery"]["baseline"], 1)
        self.lua.execute(
            'f.rockets_launched=3;hub_stock.inserter=7;hub_stock["assembling-machine-2"]=1;hub_stock["solar-panel"]=6;hub_stock["space-platform-foundation"]=54'
        )
        self.assertIsNone(orbital_delivery.proof(observe(), workshop=True))
        self.lua.execute("""
arm={force=f,inserter_filter_mode="whitelist",set_filter=function(_,v)filtered=v end}
drop={valid=true,stack={valid_for_read=true,name="iron-plate",count=100,quality={name="normal"}}}
function drop.destroy() drop.valid=false end
platform.surface={find_entity=function()return arm end,
 find_entities_filtered=function()return drop.valid and {drop} or {} end,
 spill_item_stack=function(v) displaced=v.stack.count;return {{stack=v.stack}} end}
hub_stock["metallic-asteroid-chunk"]=34
function platform.hub.get_inventory()
 return {get_item_count=function(v)return hub_stock[v.name] or 0 end,
 count_empty_stacks=function()return 0 end,
 remove=function(v)hub_stock[v.name]=hub_stock[v.name]-v.count;return v.count end,
 can_insert=function()return true end,
 insert=function(v)hub_stock[v.name]=(hub_stock[v.name]or 0)+v.count;return v.count end}
end
""")
        self.assertTrue(observe()["launch"]["workshop"]["spilled"])
        self.assertEqual(workshop(), "orbital_unloaded")
        self.assertFalse(self.lua.eval("drop.valid"))
        self.assertTrue(self.lua.eval('arm.use_filters and filtered=="oxide-asteroid-chunk"'))
        self.assertEqual(self.lua.eval('hub_stock["metallic-asteroid-chunk"]+displaced'), 34)
        self.assertEqual(workshop(), "orbital_in_transit")
        self.assertEqual(orbital_delivery.step(None, observe(), workshop=True)["status"], "succeeded")
        self.lua.execute("platform.index=5")
        self.assertIsNone(orbital_delivery.proof(observe()))

    def test_freighter_pays_second_pack_and_keeps_station_and_order_identity(self):
        from factorio_agent.freighter import SURVEY, _evidence

        self.run_launch()
        self.lua.execute("""
platform.hub={valid=true,unit_number=200}
f.rockets_launched=1
cargo_items={}
freighter={valid=true,index=5,space_location={name="nauvis"}}
function f.create_space_platform(spec) calls.create=calls.create+1;return freighter end
""")
        unit = self.lua.eval("silo.unit_number")

        def launch(world="w", station=4):
            return self.run_launch("freighter_launch", world_id=world, station=station, silo=unit)

        self.assertFalse(launch()["ok"])
        self.lua.execute('f.technologies["planet-discovery-vulcanus"]={researched=true}')
        self.assertFalse(launch("other")["ok"])
        self.assertFalse(launch(station=5)["ok"])
        self.assertEqual(launch()["reason"], "starter_pack_required")
        self.lua.execute('carried["space-platform-starter-pack"]=1')
        self.assertEqual(launch()["reason"], "launch_ordered")
        self.assertEqual(self.lua.eval('carried["space-platform-starter-pack"]'), 0)
        self.assertEqual(launch()["reason"], "starter_pack_in_transit")
        obs = dict(launch=dict(platform_index=4, silo_unit_number=unit))
        self.lua.execute("f.rockets_launched=2")
        self.assertIsNone(_evidence(obs, self.decode(self.lua.execute(_one_line(SURVEY)))))
        self.lua.execute("freighter.hub={valid=true,unit_number=201}")
        self.assertEqual(_evidence(obs, self.decode(self.lua.execute(_one_line(SURVEY))))["platform"], 5)
        self.assertEqual(launch()["status"], "succeeded")
        self.assertEqual(self.lua.eval("calls.launch"), 2)
        self.assertEqual(self.lua.eval("calls.create"), 2)
        self.assertTrue(self.lua.eval("d.first_rocket_launch.platform==platform"))

    def test_the_pack_is_loaded_paid_the_platform_requested_and_the_launch_ordered(self):
        result = self.run_launch()
        self.assertEqual(result["reason"], "launch_ordered", result)
        self.assertEqual(self.lua.eval('carried["space-platform-starter-pack"]'), 0)
        self.assertEqual(self.lua.eval('cargo_items["space-platform-starter-pack"]'), 1)
        self.assertEqual(self.lua.eval("calls.create"), 1)
        self.assertEqual(self.lua.eval("calls.launch"), 1)
        self.assertEqual(self.lua.eval("calls.dest.type"), 3)
        self.assertEqual(self.lua.eval("calls.apply"), 0)
        self.assertEqual(self.run_launch()["reason"], "starter_pack_in_transit")  # no second launch
        self.lua.execute("platform.hub={valid=true};f.rockets_launched=1")
        self.assertEqual(self.run_launch()["status"], "succeeded")
        observed = self.decode(self.lua.execute(_one_line(OBSERVE_LAUNCH_LUA)))
        self.assertEqual(observed["status"], "succeeded")
        self.assertTrue(rocket_feed.launch_verified({"launch": observed}))

    def test_locked_platforms_or_a_hub_before_delivery_refuse_the_launch(self):
        self.lua.execute("unlocked=false")
        self.assertEqual(self.run_launch()["reason"], "space_platforms_locked")
        self.assertEqual(self.lua.eval("calls.launch"), 0)
        self.lua.execute("unlocked=true;platform.hub={valid=true}")
        self.assertEqual(self.run_launch()["reason"], "platform_hub_exists_before_delivery")
        self.assertEqual(self.lua.eval("calls.launch"), 0)

    def test_a_missing_pack_is_never_created(self):
        self.lua.execute('carried["space-platform-starter-pack"]=0')
        self.assertEqual(self.run_launch()["reason"], "starter_pack_required")
        self.assertEqual(self.lua.eval("calls.create"), 0)


class FreighterTests(unittest.TestCase):
    def test_guard_only_replenishes_from_verified_bus_with_a_ground_reserve(self):
        from factorio_agent import freighter_guard as guard

        ex = Mock()
        loaded = {item: True for item in guard.KIT if item != guard.AMMO}
        state = dict(ok=True, status="cargo", loaded=loaded, platform_index=2, hub=21, launches=3)
        ex.game.query.return_value = state
        silo = dict(unit_number=7, position=dict(x=1.5, y=2.5), rocket_silo_status="rocket_ready")
        ex._rocket_silo.return_value.silo.return_value = silo, {}
        obs = dict(world_id="w", launch=dict(silo_unit_number=7), inventory={guard.AMMO: 10})
        with (
            patch("factorio_agent.factory_ammo_transfer.bus_stock", return_value=115) as stock,
            patch("factorio_agent.factory_ammo_transfer.factory_magazine_action") as take,
        ):
            self.assertEqual(guard.step(ex, obs, {})["reason"], "guard_preserving_ground_ammo")
            take.assert_not_called()
            stock.return_value = 116
            self.assertIs(guard.step(ex, obs, {}), take.return_value)
            take.assert_called_once_with(ex.game, obs, 16, [1, 2], bus=True)
        obs["inventory"][guard.AMMO] = 26
        self.assertEqual(guard.step(ex, obs, {})["type"], "freighter_guard_kit")
        state["status"] = "in_transit"
        self.assertEqual(guard.step(ex, obs, {})["reason"], "guard_in_transit")

    def test_freighter_supplies_foundations_during_parts_wait_then_stops_after_order(self):
        from factorio_agent import freighter

        ex = Mock()
        ex.game.query.return_value = dict(ok=True)
        ex._rocket_silo.return_value.silo.return_value = (dict(unit_number=7, rocket_silo_status="building_rocket"), {})
        ex._rocket_parts.return_value.step.return_value = dict(status="waiting")
        obs = dict(
            technologies={"planet-discovery-vulcanus": True},
            launch=dict(
                status="succeeded",
                ordered=True,
                platform_hub_valid=True,
                baseline=0,
                rockets_launched=1,
                platform_index=4,
                silo_unit_number=7,
            ),
        )
        with patch("factorio_agent.handlers.rocket._foundation_steel", return_value=dict(type="take_many")) as steel:
            self.assertEqual(freighter.step(ex, obs, {})["type"], "take_many")
            ex._rocket_silo.return_value.silo.return_value[0]["rocket_silo_status"] = "rocket_ready"
            obs["inventory"] = {}
            self.assertEqual(freighter.step(ex, obs, {})["type"], "take_many")
            ex._rocket_launch.assert_not_called()
            obs["crafting_queue"] = [dict(recipe="space-platform-starter-pack")]
            self.assertEqual(freighter.step(ex, obs, {})["reason"], "freighter_starter_pack_crafting")
            ex.game.query.return_value = dict(ok=True, ordered=True, platform=5)
            self.assertEqual(freighter.step(ex, obs, {})["reason"], "freighter_starter_in_transit")
            self.assertEqual(steel.call_count, 2)


class RocketLaunchTests(Base):
    def setUp(self):
        super().setUp()
        self.state, self.row = self.placed()
        self.launch = rocket_feed.RocketLaunch(self.game, self.bootstrap, self.catalog, self.silo)

    def obs(self, launch=None, inventory=None, **row):
        obs = observation(inventory=inventory or {}, launch=launch or {"status": "not_started", "rockets_launched": 0})
        obs["entities"].append(dict(self.row, **row))
        return obs

    def test_waits_for_parts_then_collects_or_crafts_the_pack_then_launches(self):
        self.assertEqual(self.launch.step(self.obs(), {})["reason"], "rocket_launch_waits_for_rocket_parts")
        ready = self.obs(rocket_silo_status="rocket_ready")
        waiting = self.launch.step(ready, {})
        self.assertEqual(waiting["reason"], "rocket_launch_waits_for_steel_plate")
        self.assertEqual(waiting["evidence"]["producer"], "steel_production")
        carried = self.obs(inventory={"space-platform-starter-pack": 1}, rocket_silo_status="rocket_ready")
        action = self.launch.step(carried, {})
        self.assertEqual((action["type"], action["position"]), ("launch", self.row["position"]))
        self.launch.record_action(carried, action, {"ok": True, "status": "waiting", "reason": "launch_not_ready"})
        self.assertEqual(self.launch.step(carried, {})["reason"], "rocket_launch_launch_not_ready")

    def test_proof_needs_the_live_launch_receipt(self):
        done = {
            "status": "succeeded",
            "ordered": True,
            "platform_hub_valid": True,
            "baseline": 0,
            "rockets_launched": 1,
        }
        obs = self.obs(launch=done)
        self.assertEqual(self.launch.step(obs, {})["status"], "succeeded")
        self.assertEqual(self.launch.proof(obs)["rockets_launched"], 1)
        for change in ({"platform_hub_valid": False}, {"rockets_launched": 0}, {"ordered": False}):
            self.assertIsNone(self.launch.proof(self.obs(launch=dict(done, **change))), change)

    def test_summary_reports_the_launch_from_the_observation(self):
        ledger = Ledger(self.root)
        obs = self.obs()
        self.assertFalse(summary(obs, ledger)["rocket_launch_verified"])
        done = {
            "status": "succeeded",
            "ordered": True,
            "platform_hub_valid": True,
            "baseline": 0,
            "rockets_launched": 1,
        }
        self.assertTrue(summary(self.obs(launch=done), ledger)["rocket_launch_verified"])
        claimed = {
            "status": "succeeded",
            "ordered": True,
            "platform_hub_valid": True,
            "baseline": 2,
            "rockets_launched": 2,
        }
        self.assertFalse(summary(self.obs(launch=claimed), ledger)["rocket_launch_verified"])


class RegistryAndReceiptTests(Base):
    def test_capabilities_are_registered_with_requires_and_native_recipes(self):
        self.assertEqual(CAPABILITIES["rocket_parts"]["requires"], ["rocket_silo"])
        self.assertEqual(CAPABILITIES["rocket_launch"]["requires"], ["rocket_parts"])
        for stage in rocket_stages.STAGES:
            Request("k", WORLD, 0, stage, {}).validate()
            with self.assertRaises(ValueError):
                Request("k", WORLD, 0, stage, {"x": 1}).validate()

    def test_storage_keeps_the_materials_an_active_stage_collected(self):
        from factorio_agent.executors import StarterExecutors

        ex = StarterExecutors.__new__(StarterExecutors)
        jobs = [
            {"capability": "rocket_silo", "status": "waiting", "evidence": {"needs": {"steel-plate": 1000}}},
            {"capability": "rocket_launch", "status": "succeeded", "evidence": {"needs": {"copper-plate": 600}}},
            {"capability": "produce", "status": "waiting", "evidence": {"needs": {"pipe": 50}}},
        ]
        ex._same_world_jobs = lambda obs: jobs
        self.assertEqual(ex._rocket_claims({}), {"steel-plate": 1000})

    def test_receipt_gates_on_published_producers(self):
        row = rocket_stages.receipt(self.root, observation(), self.catalog)
        self.assertFalse(row["rocket_silo"]["ready"])
        self.assertEqual({m["item"] for m in row["rocket_silo"]["missing"]} >= {"steel-plate", "processing-unit"}, True)
        out = lambda item: {"direction": "output", "item": item}  # noqa: E731
        self.board(
            {
                "smelting_district": {"ports": [out("iron-plate"), out("copper-plate")]},
                "steel": {"ports": [dict(out("steel-plate"), name=CHEST)]},
                "pu": {"ports": [dict(out("processing-unit"), name=CHEST)]},
            }
        )
        row = rocket_stages.receipt(self.root, observation(), self.catalog)
        self.assertTrue(row["rocket_silo"]["ready"], row["rocket_silo"])
        self.assertTrue(row["rocket_launch"]["ready"], row["rocket_launch"])
        self.assertFalse(row["rocket_parts"]["ready"])  # low density structure and rocket fuel

    def test_report_and_fleet_show_the_launch_as_the_final_milestone(self):
        tools = Path(__file__).resolve().parents[1] / "tools"
        spec = importlib.util.spec_from_file_location("report_run_tool", tools / "report_run.py")
        report = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(report)
        milestones = [{"minute": 300.0, "capability": "rocket_launch", "reason": "x"}]
        jobs = {
            "k": {
                "capability": "rocket_launch",
                "status": "succeeded",
                "evidence_status": "verified_postcondition",
                "evidence": {"rockets_launched": 1},
            }
        }
        self.assertEqual(report.rocket_launch(milestones, jobs)["verified"], True)
        self.assertIsNone(report.rocket_launch([], {}))
        spec = importlib.util.spec_from_file_location("fleet_tool_rocket", tools / "fleet.py")
        fleet = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fleet)
        reached, furthest = fleet.milestones(
            {"k": {"capability": "rocket_launch", "parameters": {}}},
            {"k": (3600 * 300, "succeeded", "")},
            (),
            lambda j, s: False,
        )
        self.assertEqual(reached["rocket_launch"], 300.0)
        self.assertEqual(furthest[1], "rocket_launch")
        self.assertIn(("launch", "rocket_launch"), fleet.COLUMNS)


if __name__ == "__main__":
    unittest.main()
