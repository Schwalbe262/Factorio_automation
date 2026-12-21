from copy import deepcopy
from types import SimpleNamespace
import unittest
import unittest.mock
from unittest.mock import Mock, patch

from factorio_agent.construction_supply import (
    V2Bootstrap,
    execute_take_many,
    validate_take_many,
    TAKE_MANY_LUA,
)
from factorio_agent.core.deterministic_bootstrap import DeterministicBootstrap


def source(unit=1, name="transport-belt", kind="belt", x=1.5):
    return {"name": name, "kind": kind, "unit_number": unit, "position": {"x": x, "y": 0.5}}


def action():
    return {"type": "take_many", "item": "iron-plate", "count": 50, "world_id": "world", "sources": [source()]}


def entity(unit, stock, name="transport-belt", field="belt_inventory"):
    return {"unit_number": unit, "name": name, "position": {"x": unit + 0.5, "y": 0.5}, field: {"iron-plate": stock}}


class ConstructionSupplyTests(unittest.TestCase):
    def setUp(self):
        self.game = Mock(backend="assisted", expected_world="world")
        self.game.query.return_value = {
            "ok": True,
            "status": "succeeded",
            "moved": 8,
            "sources": [{"unit_number": 1, "moved": 8}],
        }
        self.bootstrap = V2Bootstrap(self.game)

    def test_silo_steel_feeds_only_starved_paid_bank_and_limits_active_furnaces(self):
        from factorio_agent.silo_steel_supply import supply

        furnace = dict(
            entity(1, 0, "stone-furnace"),
            type="furnace",
            inventory={"coal": 5},
            products_finished=10,
            status_name="no_ingredients",
        )
        working = [dict(furnace, position={"x": x, "y": 4}, unit_number=x, status_name="working") for x in range(2, 7)]
        state = dict(
            world_id="w",
            catalog_fingerprint="c",
            phase="verified",
            kind="steel",
            supply_verified=True,
            raw_per_craft=5,
            bank=dict(entities=[furnace, *working]),
        )
        ex = SimpleNamespace(
            catalog=SimpleNamespace(fingerprint="c"),
            bootstrap=Mock(),
            industrial_operations=SimpleNamespace(planned=lambda *a: SimpleNamespace(state=state)),
        )
        obs = dict(world_id="w", research="rocket-silo", inventory={"iron-plate": 50}, entities=[furnace])
        self.assertEqual(supply(ex, obs)["count"], 50)
        for changes in (
            dict(world_id="other"),
            dict(research="other"),
            dict(entities=[furnace, *working]),
            dict(entities=[dict(furnace, inventory={"iron-plate": 1})]),
            dict(entities=[dict(furnace, inventory={"coal": 1, "steel-plate": 3})]),
            dict(entities=[dict(furnace, position={"x": 99, "y": 10})]),
        ):
            self.assertIsNone(supply(ex, dict(obs, **changes)))
        obs["inventory"].clear()
        ex.bootstrap._take_output.return_value = dict(type="take_many", count=10)
        self.assertIsNone(supply(ex, obs))
        ex.bootstrap._take_output.return_value = dict(type="take_many", count=50)
        self.assertEqual(supply(ex, obs)["type"], "take_many")

    def test_foundation_recovers_steel_output_then_reconnects_arms(self):
        from factorio_agent.silo_steel_supply import supply

        steel = "steel-plate"
        furnace = dict(
            entity(1, 0, "stone-furnace"),
            type="furnace",
            inventory={"coal": 5, steel: 20},
            output_inventory={steel: 20},
            products_finished=20,
            status_name="no_ingredients",
        )
        arm = dict(entity(2, 0, "inserter"), direction=8, status_name="no_power", electric_network_id=2)
        belts = [dict(entity(i, 0), belt_inventory={steel: 8}, direction=4) for i in range(3, 8)]
        plan = dict(entities=[furnace, arm, *belts])
        ex = Mock()
        ex.catalog.fingerprint = "fp"
        ex.industrial_operations.planned.return_value.state = dict(
            phase="verified",
            kind="steel",
            world_id="w",
            catalog_fingerprint="fp",
            supply_verified=True,
            raw_per_craft=5,
            plan=plan,
            bank=plan,
        )
        ex.production_rows._board.return_value = dict(blocks={"steel_production": plan})
        obs = dict(
            world_id="w", technologies={"rocket-silo": True}, entities=plan["entities"], inventory={"iron-plate": 50}
        )

        def recover():
            return supply(ex, obs, foundation=True)

        batch = recover()
        validate_take_many(batch)
        self.assertEqual(batch["count"], 20)
        self.assertIsNone(supply(ex, obs, feed_only=True))
        furnace["inventory"].pop(steel)
        self.assertEqual(supply(ex, obs, feed_only=True)["item"], "iron-plate")
        furnace["inventory"][steel] = 20
        furnace["output_inventory"].clear()
        self.assertIs(recover(), ex.site.reconnect_machine.return_value)
        ex.site.reconnect_machine.assert_called_once_with(ex.builder, obs, arm)
        arm["status_name"] = "working"
        batch = recover()
        validate_take_many(batch)
        self.assertEqual(batch["count"], 20)
        belts[0]["belt_inventory"]["coal"] = 1
        self.assertEqual(recover()["item"], "iron-plate")
        working = [
            dict(furnace, unit_number=i, position=dict(x=i + 0.5, y=2.5), status_name="working") for i in range(10, 18)
        ]
        plan["entities"].extend(working[:7])
        self.assertEqual(recover()["item"], "iron-plate")
        plan["entities"].append(working[-1])
        self.assertIsNone(recover())
        del plan["entities"][-8:]
        ex.production_rows._board.return_value["blocks"].clear()
        self.assertIsNone(recover())

    def test_foundation_borrows_only_above_engine_reserve_on_published_belts(self):
        from factorio_agent.silo_steel_supply import _engine_surplus

        engine, steel = "engine-unit", "steel-plate"
        chest = dict(entity(1, 0, "steel-chest"), inventory={engine: 100})
        belts = [dict(entity(i, 0), belt_inventory={steel: 4}, direction=4) for i in range(2, 18)]
        plan = dict(entities=[chest, *belts], clearance_world_id="w")
        row = dict(
            phase="verified",
            key=engine,
            item=engine,
            world_id="w",
            catalog_fingerprint="c",
            bar_set=True,
            plan=plan,
            line=dict(tail=dict(chest=chest)),
        )
        ex = Mock()
        ex.catalog.fingerprint = "c"
        ex.production_rows.state.return_value = row
        published = deepcopy(plan)
        ex.production_rows._board.return_value = dict(blocks={"production_row_" + engine: published})
        obs = dict(world_id="w", entities=deepcopy(plan["entities"]))
        batch = _engine_surplus(ex, obs)
        validate_take_many(batch)
        self.assertEqual(batch["count"], 14)
        obs["entities"][0]["inventory"][engine] = 99
        self.assertIsNone(_engine_surplus(ex, obs))
        obs["entities"][0]["inventory"][engine] = 100
        obs["entities"][1]["direction"] = 8
        obs["entities"][2]["belt_inventory"]["coal"] = 1
        self.assertIsNone(_engine_surplus(ex, obs))
        obs["entities"] = deepcopy(plan["entities"])
        other_key = engine + "__belt"
        other_belts = [dict(entity(i, 0), belt_inventory={steel: 4}, direction=4) for i in range(30, 40)]
        extra = dict(
            row,
            key=other_key,
            line=dict(tail=dict(mode="belt")),
            plan=dict(entities=other_belts, clearance_world_id="w"),
            sources=[dict(block="steel_production", kind="route_tap", item=steel)],
        )
        ex.production_rows.state.side_effect = lambda k: row if k == engine else extra
        ex.production_rows._board.return_value["blocks"]["production_row_" + other_key] = extra["plan"]
        obs["entities"] = obs["entities"][:13] + deepcopy(other_belts)
        self.assertIsNone(_engine_surplus(ex, obs))
        obs["entities"].extend(dict(entity(i, 0), belt_inventory={engine: 8}) for i in range(50, 75))
        batch = _engine_surplus(ex, obs)
        validate_take_many(batch)
        self.assertEqual(batch["count"], 23)
        extra["world_id"] = "old"
        self.assertIsNone(_engine_surplus(ex, obs))
        extra["world_id"] = "w"
        obs["entities"] = obs["entities"][:19] + obs["entities"][23:]
        self.assertIsNone(_engine_surplus(ex, obs))
        published["entities"].pop()
        self.assertIsNone(_engine_surplus(ex, obs))

    def test_silo_precollection_needs_backlog_space_and_cooldown(self):
        import json
        import tempfile
        from pathlib import Path
        from factorio_agent.handlers.research import _stage_silo_steel

        with tempfile.TemporaryDirectory() as tmp:
            self.game.cfg.runtime_dir = Path(tmp)
            recipe = dict(ingredients=[dict(name="steel-plate", amount=1000)])
            catalog = SimpleNamespace(items={}, fingerprint="c", recipe_for_product=lambda name: recipe)
            self.bootstrap.catalog = catalog
            ex = SimpleNamespace(bootstrap=self.bootstrap, catalog=catalog)
            belts = [dict(entity(i, 0), belt_inventory={"steel-plate": 8}) for i in range(1, 32)]
            block = dict(entities=belts, ports=[dict(direction="input", item="steel-plate")])
            board = dict(world_id="world", catalog_fingerprint="c", blocks={"production_row_engine-unit": block})
            (Path(tmp) / "pcb-board.json").write_text(json.dumps(board))
            obs = dict(
                tick=1, world_id="world", research="rocket-silo", inventory={}, inventory_empty_slots=40, entities=belts
            )
            self.assertIsNone(_stage_silo_steel(ex, dict(obs, research="other")))
            self.assertIsNone(_stage_silo_steel(ex, dict(obs, inventory_empty_slots=10)))
            self.assertIsNone(_stage_silo_steel(ex, dict(obs, inventory={"steel-plate": 951})))
            action = _stage_silo_steel(ex, obs)
            validate_take_many(action)
            self.assertEqual((action["count"], len(action["sources"])), (50, 7))
            self.assertIsNone(_stage_silo_steel(ex, obs))
            self.assertIsNone(_stage_silo_steel(ex, dict(obs, tick=901, entities=belts[:-1])))

    def test_brownout_pools_small_surpluses_only_from_stocked_rows(self):
        from factorio_agent.construction_supply import _backed_up_iron

        rows, inputs, outputs = [], {}, {}
        for offset, product in ((0, "inserter"), (100, "transport-belt")):
            owner = "production_row_" + product
            for i in range(offset, offset + 26):
                rows.append(entity(i + 1, 4))
                inputs[("transport-belt", i + 1.5, 0.5)] = owner
            rows.append(dict(entity(offset + 30, 0, "iron-chest"), inventory={product: 50}))
            outputs[("iron-chest", offset + 30.5, 0.5)] = (owner, product)
        self.assertFalse(_backed_up_iron(rows, inputs, outputs))
        rows.append(dict(status_name="low_power"))
        selected = _backed_up_iron(rows, inputs, outputs)
        for owner in set(inputs.values()):
            self.assertEqual(sum(inputs[k] == owner for k in selected), 2)
        rows[-2]["inventory"]["transport-belt"] = 49
        self.assertFalse(_backed_up_iron(rows, inputs, outputs))

    def test_stocked_row_spares_one_iron_batch_only_above_its_reserve(self):
        import json
        from pathlib import Path
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            self.game.cfg.runtime_dir = Path(tmp)
            self.bootstrap.catalog = SimpleNamespace(items={}, fingerprint="c")
            belts = [entity(i, 4) for i in range(1, 39)]
            chest = dict(entity(42, 0, "iron-chest"), inventory={"inserter": 51})
            ports = [
                dict(direction="input", item="iron-plate"),
                dict(direction="output", item="inserter", name="iron-chest", position=chest["position"]),
            ]
            block = dict(entities=belts + [chest], ports=ports)
            board = dict(
                world_id="world",
                catalog_fingerprint="c",
                blocks={"production_row_inserter": block},
                shared_main_bus=dict(entities=belts[:1]),
            )
            (Path(tmp) / "pcb-board.json").write_text(json.dumps(board))
            obs = dict(world_id="world", entities=belts + [chest])
            take = self.bootstrap._take_output(obs, "iron-plate", 50)
            self.assertEqual(take["count"], 50)
            units = {s["unit_number"] for s in take["sources"]}
            self.assertNotIn(1, units)
            self.assertEqual(len(units), 13)
            self.assertEqual((37 - len(units)) * 4, 96)
            for belt in belts[1:19]:
                belt["belt_inventory"]["copper-plate"] = 4
            mixed = self.bootstrap._take_output(obs, "iron-plate", 50)
            self.assertTrue(all(s["unit_number"] >= 20 for s in mixed["sources"]))
            chest["inventory"]["inserter"] = 1
            self.assertIsNone(self.bootstrap._take_output(obs, "iron-plate", 50))
            chest["inventory"]["inserter"] = 51
            belts[-1]["belt_inventory"] = {}
            self.assertIsNone(self.bootstrap._take_output(obs, "iron-plate", 50))

    def test_acid_iron_reserve_excludes_shared_tiles(self):
        from pathlib import Path
        import json
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            self.game.cfg.runtime_dir = Path(tmp)
            self.bootstrap.catalog = SimpleNamespace(items={}, fingerprint="c")
            belts = [entity(i, 8) for i in range(1, 21)]
            block = {"entities": belts, "ports": [{"direction": "input", "item": "iron-plate"}]}
            blocks = {"fluid_product_sulfuric-acid": block}
            board = {"world_id": "world", "catalog_fingerprint": "c", "blocks": blocks}
            path = Path(tmp) / "pcb-board.json"
            path.write_text(json.dumps(board))
            obs = {"world_id": "world", "entities": belts}
            self.assertEqual(len(self.bootstrap._unreserved_stock_observation(obs, "iron-plate")["entities"]), 8)
            blocks["other"] = {"entities": belts[:1]}
            path.write_text(json.dumps(board))
            self.assertFalse(self.bootstrap._unreserved_stock_observation(obs, "iron-plate")["entities"])

    def test_remote_mine_borrows_from_green_only_above_pack_and_plate_reserves(self):
        from factorio_agent.construction_supply import _backed_up_iron

        plates = [entity(i, 8) for i in range(1, 20)]
        packs = [dict(entity(i, 8), belt_inventory={"logistic-science-pack": 8}) for i in range(20, 33)]
        rows = plates + packs
        inputs = {(e["name"], e["position"]["x"], e["position"]["y"]): "logistic_science" for e in rows}
        self.assertFalse(_backed_up_iron(rows, inputs, {}))
        self.assertFalse(_backed_up_iron(rows[1:], inputs, {}, remote_iron=True))
        self.assertFalse(_backed_up_iron(rows[:-1], inputs, {}, remote_iron=True))
        self.assertEqual(len(_backed_up_iron(rows, inputs, {}, remote_iron=True)), 7)

    def test_remote_iron_can_use_single_lane_acid_surplus_only_above_reserve(self):
        from pathlib import Path
        import json
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            self.game.cfg.runtime_dir = Path(tmp)
            self.bootstrap.catalog = SimpleNamespace(items={}, fingerprint="c")
            belts = [entity(i, 4) for i in range(1, 39)]
            block = {"entities": belts, "ports": [{"direction": "input", "item": "iron-plate"}]}
            blocks = {"fluid_product_sulfuric-acid": block, "other": {"entities": belts[:1]}}
            board = {"world_id": "world", "catalog_fingerprint": "c", "blocks": blocks}
            (Path(tmp) / "pcb-board.json").write_text(json.dumps(board))
            obs = dict(world_id="world", entities=belts)

            def released(view):
                return self.bootstrap._unreserved_stock_observation(view, "iron-plate")["entities"]

            self.assertFalse(released(obs))
            science = dict(obs, production_science_iron=True)
            self.assertFalse(released(science))
            science["research"] = "research-speed-5"
            self.assertEqual(len(released(science)), 13)
            science["research"] = "research-speed-6"
            self.assertEqual(len(released(science)), 13)
            self.assertFalse(released(dict(science, production_science_iron=False)))
            self.assertNotIn(belts[0], released(science))
            self.assertFalse(released(dict(science, entities=belts[:-1])))
            obs["connecting_remote_iron"] = True
            self.assertEqual(len(released(obs)), 13)
            self.assertNotIn(belts[0], released(obs))
            self.assertFalse(released(dict(obs, entities=belts[:-1])))
            for belt in belts:
                belt["belt_inventory"]["iron-plate"] = 8
            self.assertEqual(len(released(science)), 16)
            self.assertEqual(len(released(dict(science, entities=belts[:22]))), 9)
            self.assertEqual(len(released(obs)), 8)

    def test_iron_to_bound_electronic_circuit_machine_only_when_red_supplier_is_starved(self):
        from factorio_agent.handlers.research import _circuit_iron

        green = dict(
            entity(1, 0, "assembling-machine-1"),
            recipe="electronic-circuit",
            electric_network_connected=True,
            inventory={"copper-cable": 4},
        )
        red = dict(green, recipe="advanced-circuit", position={"x": 4.5, "y": 0.5}, unit_number=2, inventory={})
        state = dict(
            world_id="w",
            catalog_fingerprint="c",
            phase="verified",
            bindings={"assembling-machine-1:1.5:0.5": 1, "assembling-machine-1:4.5:0.5": 2},
        )
        ex = SimpleNamespace(advanced_circuits=SimpleNamespace(state=state), catalog=SimpleNamespace(fingerprint="c"))
        obs = dict(research="rocket-silo", world_id="w", entities=[green, red], inventory={"iron-plate": 70})
        ex.catalog.technologies = {"fuel": dict(ingredients=[dict(name="chemical-science-pack")])}
        self.assertIsNone(_circuit_iron(ex, dict(obs, research="other")))
        self.assertEqual(_circuit_iron(ex, dict(obs, research="fuel"))["count"], 50)
        queued = dict(obs, research="other")
        self.assertEqual(_circuit_iron(ex, queued, requested="fuel")["count"], 50)
        self.assertIsNone(_circuit_iron(ex, dict(queued, technologies={"fuel": True}), requested="fuel"))
        delivery = _circuit_iron(ex, obs)
        self.assertEqual(delivery["count"], 50)
        wire = dict(
            green,
            recipe="copper-cable",
            unit_number=7,
            position={"x": 6.5, "y": 0.5},
            inventory={},
            status_name="item_ingredient_shortage",
        )
        starving = dict(queued, entities=[dict(green, inventory={}), red, wire], inventory={"copper-plate": 50})
        self.assertIsNone(_circuit_iron(ex, starving, requested="fuel"))
        state["bindings"]["assembling-machine-1:6.5:0.5"] = 7
        action = _circuit_iron(ex, starving, requested="fuel")
        self.assertEqual((action["item"], action["count"], action["unit_number"]), ("copper-plate", 50, 7))
        wire["inventory"] = {"copper-plate": 1}
        self.assertIsNone(_circuit_iron(ex, starving, requested="fuel"))
        self.assertTrue({"expected_entity_unit", "expected_entity_world_id"}.isdisjoint(delivery))
        red["inventory"]["electronic-circuit"] = 4
        self.assertIsNone(_circuit_iron(ex, obs))
        other = dict(red, unit_number=5, position={"x": 8.5, "y": 0.5}, inventory={"electronic-circuit": 1})
        state["bindings"]["assembling-machine-1:8.5:0.5"] = 5
        busy = dict(obs, entities=[green, red, other])
        green["inventory"]["iron-plate"] = 20
        self.assertIsNone(_circuit_iron(ex, busy))
        red["inventory"]["electronic-circuit"] = 1
        self.assertEqual(_circuit_iron(ex, busy)["count"], 50)
        self.assertIsNone(_circuit_iron(ex, dict(busy, research="fuel")))
        ex.catalog.technologies["purple"] = dict(
            ingredients=[dict(name="chemical-science-pack"), dict(name="production-science-pack")]
        )
        purple = dict(busy, research="purple")
        self.assertEqual(_circuit_iron(ex, purple)["count"], 50)
        green["inventory"]["iron-plate"] = 21
        self.assertIsNone(_circuit_iron(ex, purple))
        self.assertIsNone(_circuit_iron(ex, busy))
        del green["inventory"]["iron-plate"]
        red["inventory"]["electronic-circuit"] = 2
        self.assertEqual(_circuit_iron(ex, purple)["count"], 50)
        other["inventory"]["electronic-circuit"] = 2
        self.assertIsNone(_circuit_iron(ex, purple))
        red["inventory"].clear()
        green["unit_number"] = 3
        self.assertIsNone(_circuit_iron(ex, obs))

    def test_stalled_red_rows_collect_and_deliver_the_missing_input(self):
        from factorio_agent.advanced_circuits import _key
        from factorio_agent.science_engine_supply import restart_circuits

        def machine(unit, recipe, **stock):
            return dict(
                entity(unit, 0, "assembling-machine-1"),
                recipe=recipe,
                inventory=stock,
                electric_network_connected=True,
                status_name="item_ingredient_shortage",
            )

        wire = machine(1, "copper-cable")
        green = machine(2, "electronic-circuit", **{"copper-cable": 5})
        red = [machine(i, "advanced-circuit", **{"plastic-bar": 2, "electronic-circuit": 2}) for i in (3, 4)]
        machines = [wire, green, *red]
        state = dict(
            phase="verified",
            world_id="w",
            catalog_fingerprint="c",
            bindings={_key(m): m["unit_number"] for m in machines},
        )
        ex = SimpleNamespace(
            advanced_circuits=SimpleNamespace(state=state),
            catalog=SimpleNamespace(fingerprint="c"),
            bootstrap=Mock(),
        )
        ex.bootstrap.ensure_item.return_value = dict(type="take_many", item="copper-plate")
        obs = dict(tick=10, world_id="w", research="rocket-silo", entities=machines, inventory={})
        self.assertEqual(restart_circuits(ex, obs)["item"], "copper-plate")
        obs["inventory"]["copper-plate"] = 50
        result = restart_circuits(ex, obs)
        self.assertEqual((result["type"], result["unit_number"], result["count"]), ("insert", 1, 50))
        self.assertIsNone(restart_circuits(ex, obs))
        obs["tick"] += 900
        red[0]["inventory"].clear()
        self.assertIsNone(restart_circuits(ex, obs))
        for m in red:
            m["inventory"] = {"plastic-bar": 2, "copper-cable": 4}
        obs["tick"] += 180
        obs["inventory"]["iron-plate"] = 40
        self.assertIsNone(restart_circuits(ex, dict(obs, launch={"rockets_launched": 1})))
        self.assertEqual(restart_circuits(ex, obs)["unit_number"], 2)

    def test_stock_pipe_delivery_stops_at_silo_stock_and_ignores_other_assemblers(self):
        from factorio_agent.handlers.research import _stock_pipe_iron

        pipe = dict(entity(1, 0, "assembling-machine-1"), recipe="pipe", inventory={}, electric_network_connected=True)
        chest = dict(entity(2, 0, "steel-chest"), inventory={"pipe": 60})
        state = dict(
            phase="verified",
            world_id="w",
            catalog_fingerprint="c",
            key="pipe",
            item="pipe",
            line=dict(entities=[pipe], tail=dict(chest=chest)),
        )
        ex = SimpleNamespace(
            production_rows=SimpleNamespace(state=lambda key: state), catalog=SimpleNamespace(fingerprint="c")
        )
        obs = dict(world_id="w", research="rocket-silo", entities=[pipe, chest], inventory={"iron-plate": 50})
        self.assertEqual(_stock_pipe_iron(ex, obs)["position"], pipe["position"])
        self.assertIsNone(_stock_pipe_iron(ex, dict(obs, entities=[chest, dict(pipe, position={"x": 4.5, "y": 0.5})])))
        from factorio_agent.handlers.late_fluids import fluid_product_step

        demand = dict(status="waiting", reason="waiting for machine-made pipe", evidence={"machine": {"chest": chest}})
        ex._fluid_products = lambda: SimpleNamespace(step=lambda *_: demand)
        with patch("factorio_agent.handlers.late_fluids.shared_upkeep", return_value=(None, None)):
            current = dict(obs, research="rocket-fuel")
            self.assertEqual(fluid_product_step(ex, current, {})["position"], pipe["position"])
            from factorio_agent.handlers.bus_and_industry import produce_step

            ex.production_rows.step = lambda *_: demand
            params = dict(item="electric-engine-unit", fluid_source="electric-engine-unit-lubricant")
            with patch("factorio_agent.handlers.bus_and_industry.growth_turn", return_value=True):
                self.assertEqual(produce_step(ex, current, params)["position"], pipe["position"])
                ex.reserve_mine_iron = True
                self.assertIs(produce_step(ex, current, params), demand)
                ex.reserve_mine_iron = False
                demand["evidence"]["machine"]["chest"] = pipe
                self.assertIs(produce_step(ex, current, params), demand)
            self.assertIs(fluid_product_step(ex, current, {}), demand)
        obs["inventory"]["pipe"] = 40
        self.assertIsNone(_stock_pipe_iron(ex, obs))

    def test_engine_pipe_supply_requires_live_recipe_verified_row_and_steel(self):
        from factorio_agent.handlers.research import _engine_iron

        pipe = dict(entity(1, 0, "assembling-machine-1"), recipe="pipe", inventory={}, electric_network_connected=True)
        engine = dict(
            pipe, unit_number=2, position={"x": 5.5, "y": 1.5}, recipe="engine-unit", inventory={"steel-plate": 2}
        )
        state = dict(
            phase="verified",
            world_id="w",
            catalog_fingerprint="c",
            key="engine-unit__belt",
            item="engine-unit",
            line=dict(entities=deepcopy([pipe, engine])),
        )
        ex = SimpleNamespace(
            production_rows=SimpleNamespace(state=lambda key: state), catalog=SimpleNamespace(fingerprint="c")
        )
        obs = dict(world_id="w", research="rocket-silo", entities=[pipe, engine], inventory={"iron-plate": 50})
        self.assertEqual(_engine_iron(ex, obs)["position"], pipe["position"])
        ex.catalog.technologies = {"rocket-fuel": {"ingredients": [{"name": "chemical-science-pack"}]}}
        self.assertEqual(_engine_iron(ex, dict(obs, research="rocket-fuel"))["position"], pipe["position"])
        self.assertIsNone(_engine_iron(ex, dict(obs, research="automation")))
        self.assertIsNone(_engine_iron(ex, dict(obs, world_id="other")))
        pipe["recipe"] = "iron-gear-wheel"
        self.assertIsNone(_engine_iron(ex, obs))
        pipe["recipe"] = "pipe"
        state.update(phase="build", extended=1)
        self.assertIsNone(_engine_iron(ex, obs))
        engine["products_finished"] = 10
        extra = dict(engine, unit_number=3, products_finished=0, position={"x": 9.5, "y": 1.5})
        state["line"]["entities"].append(deepcopy(extra))
        self.assertIsNone(_engine_iron(ex, obs))
        obs["entities"].append(extra)
        self.assertEqual(_engine_iron(ex, obs)["position"], pipe["position"])
        state.pop("extended")
        self.assertIsNone(_engine_iron(ex, obs))
        state["phase"] = "verified"
        engine["inventory"].clear()
        self.assertIsNone(_engine_iron(ex, obs))

    def test_steel_for_pumpjack_only_from_backed_up_single_owner_feed(self):
        from pathlib import Path
        import json
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            self.game.cfg.runtime_dir = Path(tmp)
            self.bootstrap.catalog = SimpleNamespace(items={}, fingerprint="c")
            belts = [dict(entity(i, 0), belt_inventory={"steel-plate": 8}) for i in range(1, 6)]
            block = {"entities": belts, "ports": [{"direction": "input", "item": "steel-plate"}]}
            board = {"world_id": "world", "catalog_fingerprint": "c", "blocks": {"production_row_engine-unit": block}}
            path = Path(tmp) / "pcb-board.json"
            path.write_text(json.dumps(board))
            obs = {"world_id": "world", "entities": belts}
            take = self.bootstrap._take_output(obs, "steel-plate", 5)
            self.assertEqual((take["count"], len(take["sources"])), (5, 2))
            belts[0]["belt_inventory"] = {"steel-plate": 7}
            self.assertIsNone(self.bootstrap._take_output(obs, "steel-plate", 5))
            belts[0]["belt_inventory"] = {"steel-plate": 8}
            board["blocks"]["other"] = {"entities": belts[:1]}
            path.write_text(json.dumps(board))
            self.assertIsNone(self.bootstrap._take_output(obs, "steel-plate", 5))

    def test_copper_trip_leaves_three_full_tiles_and_never_borrows_from_the_bus(self):
        from pathlib import Path
        import json
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            self.game.cfg.runtime_dir = Path(tmp)
            self.bootstrap.catalog = SimpleNamespace(items={}, fingerprint="c")
            belts = [dict(entity(i, 0), belt_inventory={"copper-plate": 8}) for i in range(1, 7)]
            block = {"entities": belts, "ports": [{"direction": "input", "item": "copper-plate"}]}
            board = {
                "world_id": "world",
                "catalog_fingerprint": "c",
                "blocks": {"production_row_low-density-structure": block},
                "shared_main_bus": {"entities": belts[:1]},
            }
            (Path(tmp) / "pcb-board.json").write_text(json.dumps(board))
            obs = {"world_id": "world", "entities": belts}
            take = self.bootstrap._take_output(obs, "copper-plate", 5)
            self.assertEqual(len(take["sources"]), 2)
            self.assertNotIn(belts[0]["unit_number"], [p["unit_number"] for p in take["sources"]])
            belts[-1]["belt_inventory"]["copper-plate"] = 7
            self.assertIsNone(self.bootstrap._take_output(obs, "copper-plate", 5))

            # Keep the shared bus tile out of the total even when full.
            belts[-1]["belt_inventory"]["copper-plate"] = 4
            belts.append(dict(entity(7, 0), belt_inventory={"copper-plate": 4}))
            (Path(tmp) / "pcb-board.json").write_text(json.dumps(board))
            take = self.bootstrap._take_output(obs, "copper-plate", 5)
            self.assertEqual(sum(1 for s in take["sources"] if s["unit_number"] != belts[0]["unit_number"]), 2)
            belts[-1]["belt_inventory"]["iron-plate"] = 4
            self.assertIsNone(self.bootstrap._take_output(obs, "copper-plate", 5))
            for belt in belts[1:]:
                belt["belt_inventory"] = {"copper-plate": 4}
            belts.extend(dict(entity(i, 0), belt_inventory={"copper-plate": 4}) for i in range(8, 12))
            (Path(tmp) / "pcb-board.json").write_text(json.dumps(board))
            take = self.bootstrap._take_output(obs, "copper-plate", 5)
            self.assertEqual(len(take["sources"]), 4)
            belts[-1]["takeable_belt_inventory"] = {}
            self.assertIsNone(self.bootstrap._take_output(obs, "copper-plate", 5))

    def test_commissioned_mall_stock_and_wait_precede_generic_collection_or_handcraft(self):
        obs = {"inventory": {"transport-belt": 150}, "entities": []}
        pickup = {"type": "take_mall_stock", "item": "transport-belt", "count": 50}
        provider = Mock(return_value=pickup)
        self.bootstrap.construction_stock_source = provider
        with patch.object(DeterministicBootstrap, "ensure_item") as fallback:
            self.assertEqual(self.bootstrap.ensure_item(obs, "transport-belt", 200), pickup)
            provider.assert_called_once_with(obs, "transport-belt", 200)
            provider.return_value = {"status": "waiting", "reason": "normally_producing_mall_stock"}
            self.assertEqual(self.bootstrap.ensure_item(obs, "transport-belt", 200)["status"], "waiting")
            fallback.assert_not_called()

    def test_missing_mall_allows_bootstrap_and_held_inventory_needs_no_provider(self):
        provider = Mock(return_value=None)
        self.bootstrap.construction_stock_source = provider
        with patch.object(DeterministicBootstrap, "ensure_item", return_value={"status": "succeeded"}) as fallback:
            self.bootstrap.ensure_item({"inventory": {"transport-belt": 200}}, "transport-belt", 200)
            provider.assert_not_called()
            self.bootstrap.ensure_item({"inventory": {}}, "transport-belt", 1)
            provider.assert_called_once()
            self.assertEqual(fallback.call_count, 2)

    def test_stock_provider_cannot_substitute_handcraft_raw_inputs_or_oversized_pickups(self):
        for invalid in (
            {"type": "craft", "recipe": "transport-belt", "count": 200},
            {"type": "supply_piercing_input"},
            {"type": "take_mall_stock", "item": "gun-turret", "count": 1},
            {"type": "take_mall_stock", "item": "transport-belt", "count": True},
            {"type": "take_mall_stock", "item": "transport-belt", "count": 51},
        ):
            with self.subTest(action=invalid), self.assertRaises(ValueError):
                self.bootstrap.construction_stock_source = Mock(return_value=invalid)
                self.bootstrap.ensure_item({"inventory": {}}, "transport-belt", 200)

    def test_global_request_does_not_shrink_to_single_stale_tile_stock(self):
        obs = {
            "world_id": "world",
            "entities": [entity(1, 1), entity(2, 8), entity(3, 12, "stone-furnace", "output_inventory")],
        }
        result = self.bootstrap._take_output(obs, "iron-plate", 120)
        self.assertEqual(result["count"], 50)
        self.assertEqual([s["unit_number"] for s in result["sources"]], [3, 2, 1])
        self.assertEqual([s["kind"] for s in result["sources"]], ["output", "belt", "belt"])
        validate_take_many(result)
        self.game.query.assert_not_called()

    def test_pipe_construction_pools_finished_machine_and_belt_stock_in_one_bounded_pickup(self):
        obs = {
            "world_id": "world",
            "entities": [
                dict(entity(1, 0, "assembling-machine-1", "output_inventory"), output_inventory={"pipe": 4}),
                dict(entity(2, 0), belt_inventory={"pipe": 8}),
                dict(entity(3, 0), belt_inventory={"pipe": 8}),
            ],
        }
        result = self.bootstrap._take_output(obs, "pipe", 50)
        self.assertEqual((result["type"], result["item"], result["count"]), ("take_many", "pipe", 50))
        self.assertEqual({q["unit_number"] for q in result["sources"]}, {1, 2, 3})
        validate_take_many(result)
        self.game.query.assert_not_called()

    def test_verified_buffer_precedes_fuller_candidates_but_does_not_exclude_them(self):
        chest = entity(1, 0, "wooden-chest", "inventory")
        self.bootstrap.construction_buffers["iron-plate"] = dict(source(1, "wooden-chest", "chest"), world_id="world")
        obs = {"world_id": "world", "entities": [entity(2, 12), chest]}
        result = self.bootstrap._take_output(obs, "iron-plate", 30)
        self.assertEqual([s["unit_number"] for s in result["sources"]], [1, 2])
        self.assertEqual(result["count"], 30)
        self.bootstrap.construction_buffers["iron-plate"]["world_id"] = "stale"
        self.assertEqual([s["unit_number"] for s in self.bootstrap._take_output(obs, "iron-plate", 30)["sources"]], [2])

    def test_machine_ingredient_inventory_and_labs_are_never_candidates(self):
        obs = {
            "world_id": "world",
            "entities": [
                entity(1, 200, "assembling-machine-1", "inventory"),
                entity(2, 200, "lab", "inventory"),
                entity(3, 10),
            ],
        }
        result = self.bootstrap._take_output(obs, "iron-plate", 50)
        self.assertEqual([s["unit_number"] for s in result["sources"]], [3])

    def test_single_items_are_left_to_pile_up_into_a_batch(self):
        obs = {"world_id": "world", "entities": [entity(3, 4), entity(4, 5)]}
        self.assertIsNone(self.bootstrap._take_output(obs, "iron-plate", 50))
        obs["entities"].append(entity(5, 1))
        self.assertEqual(len(self.bootstrap._take_output(obs, "iron-plate", 50)["sources"]), 3)
        small = {"world_id": "world", "entities": [entity(3, 4)]}
        # The trip goes anyway: it takes what piled up there (4), up to one batch, not just the 3.
        self.assertEqual(self.bootstrap._take_output(small, "iron-plate", 3)["count"], 4)

    def test_a_plate_trip_is_never_tiny(self):
        # aud-1114-0930: runs of 1-plate takes, each followed by a 1-plate supply-cell feed.
        two = {"world_id": "world", "entities": [entity(3, 1), entity(4, 1)]}
        self.assertIsNone(self.bootstrap._take_output(two, "iron-plate", 1))  # waits for SMALL_TRANSFER + 1
        three = {"world_id": "world", "entities": [entity(3, 2), entity(4, 1)]}
        self.assertEqual(self.bootstrap._take_output(three, "iron-plate", 1)["count"], 3)
        piled = {"world_id": "world", "entities": [entity(3, 30), entity(4, 30)]}
        self.assertEqual(self.bootstrap._take_output(piled, "iron-plate", 1)["count"], 10)  # one batch (COLLECT_BATCH)
        other = {"world_id": "world", "entities": [dict(entity(3, 0), belt_inventory={"pipe": 2})]}
        self.assertEqual(self.bootstrap._take_output(other, "pipe", 2)["count"], 2)  # not a plate: unchanged

    def test_coal_fetch_sweeps_every_coal_chest_in_one_take(self):
        # aud-1114-0930: 1373 takes of ~11 coal from one starter coal chest, the neighbours as full.
        def chest(unit, coal):
            return {
                "unit_number": unit,
                "name": "wooden-chest",
                "position": {"x": unit + 0.5, "y": 0.5},
                "inventory": {"coal": coal},
            }

        obs = {"world_id": "world", "entities": [chest(1, 9), chest(2, 12), chest(3, 8)]}
        result = self.bootstrap._take_output(obs, "coal", 40)
        self.assertEqual((result["type"], result["count"]), ("take_many", 29))
        self.assertEqual([s["unit_number"] for s in result["sources"]], [2, 1, 3])
        self.assertEqual({s["kind"] for s in result["sources"]}, {"chest"})
        validate_take_many(result)
        self.assertEqual(self.bootstrap._take_output(obs, "coal", 5)["count"], 5)
        one = {"world_id": "world", "entities": [chest(1, 9)]}
        self.assertEqual(self.bootstrap._take_output(one, "coal", 40)["type"], "take")  # one chest: ordinary take

    def test_fast_plate_line_can_collect_from_six_exposed_belts(self):
        obs = {"world_id": "world", "tick": 3600, "production": {"iron-plate": {"produced": 180}}}
        obs["entities"] = [entity(i, 8) for i in range(1, 5)] + [entity(5, 7)]
        self.assertIsNone(self.bootstrap._take_output(obs, "iron-plate", 52))
        obs["entities"].append(entity(6, 5))
        take = self.bootstrap._take_output(obs, "iron-plate", 52)
        self.assertEqual((take["count"], len(take["sources"])), (44, 6))
        obs["entities"] = [entity(7, 44, "iron-chest", "inventory")]
        self.assertIsNone(self.bootstrap._take_output(obs, "iron-plate", 52))

    def test_plate_trips_grow_with_measured_production(self):
        # Seed 2099054105: 110 trips of 10 iron plates in 28 minutes. A trip
        # carries half a minute of production, between 10 and 50.
        from factorio_agent.construction_supply import haul_batch, production_rate

        self.assertEqual([haul_batch(r, 10, 50) for r in (None, 15, 60, 300)], [10, 10, 30, 50])
        samples = {}
        early = {"tick": 3600, "production": {"iron-plate": {"produced": 15}}}
        self.assertEqual(production_rate(samples, early, "iron-plate"), 15)
        later = {"tick": 7200, "production": {"iron-plate": {"produced": 135}}}
        self.assertEqual(production_rate(samples, later, "iron-plate"), 120)
        self.assertIsNone(production_rate({}, {"tick": 10}, "iron-plate"))
        busy = {"world_id": "world", "tick": 3600, "production": {"iron-plate": {"produced": 120}}}
        busy["entities"] = [entity(3, 12), entity(4, 12)]
        self.assertIsNone(self.bootstrap._take_output(busy, "iron-plate", 50))
        busy["entities"].append(entity(5, 40))
        self.assertEqual(len(self.bootstrap._take_output(busy, "iron-plate", 50)["sources"]), 3)

    def test_at_most_sixteen_distinct_sources_ranked_by_stock(self):
        rows = [entity(i, i) for i in range(1, 22)]
        result = self.bootstrap._take_output({"world_id": "world", "entities": rows + rows}, "iron-plate", 50)
        self.assertEqual([s["unit_number"] for s in result["sources"]], list(range(21, 5, -1)))
        validate_take_many(result)

    def test_fuel_raw_items_and_science_keep_parent_behavior(self):
        for item in ("coal", "wood", "iron-ore", "automation-science-pack", "logistic-science-pack"):
            with (
                self.subTest(item=item),
                patch.object(DeterministicBootstrap, "_take_output", return_value={"parent": True}) as parent,
            ):
                self.assertEqual(self.bootstrap._take_output({"world_id": "world"}, item, 5), {"parent": True})
                parent.assert_called_once()

    def test_partial_ammo_is_never_recreated_from_chests_belts_or_machine_outputs(self):
        rows = [
            entity(1, 20),
            entity(2, 20, "wooden-chest", "inventory"),
            entity(3, 20, "assembling-machine-1", "output_inventory"),
        ]
        for row in rows:
            for field in ("inventory", "output_inventory", "belt_inventory"):
                if field in row:
                    row[field] = {"firearm-magazine": 20}
            row["ammo_remaining"] = 1
        obs = {"world_id": "world", "entities": rows}
        with patch.object(DeterministicBootstrap, "_take_output") as parent:
            self.assertIsNone(self.bootstrap._take_output(obs, "firearm-magazine", 50))
            parent.assert_not_called()
        request = action()
        request["item"] = "firearm-magazine"
        with self.assertRaises(ValueError):
            execute_take_many(self.game, request)
        self.game.query.assert_not_called()

    def test_catalog_ammo_types_are_protected_and_guns_cannot_use_batch_transfer(self):
        self.bootstrap.catalog = SimpleNamespace(items={"future-ammo": {"type": "ammo"}})
        self.assertIsNone(self.bootstrap._take_output({"world_id": "world"}, "future-ammo", 1))
        request = action()
        request["item"] = "submachine-gun"
        with self.assertRaises(ValueError):
            execute_take_many(self.game, request)
        self.game.query.assert_not_called()

    def test_malformed_envelopes_are_rejected_before_any_io(self):
        variants = []
        for field, values in {
            "count": [0, 51, True, 1.5],
            "world_id": [None, ""],
            # coal is allowed off belts and chests only (BELT_FUELS, test_v2_trunk_fuel); wood never
            "item": ["wood", "iron-ore", "logistic-science-pack", "sulfuric-acid"],
            "sources": [[], "bad", [source(i, x=i + 0.5) for i in range(1, 18)]],
        }.items():
            for value in values:
                request = action()
                request[field] = value
                variants.append(request)
        request = action()
        request["inventory"] = "input"
        variants.append(request)
        request = action()
        request["reason"] = 2
        variants.append(request)
        for request in variants:
            with self.subTest(request=request), self.assertRaises(ValueError):
                execute_take_many(self.game, request)
        self.game.query.assert_not_called()

    def test_finite_positions_exact_identity_and_source_kinds_are_mandatory(self):
        variants = []
        for field, values in {
            "unit_number": [True, 0, "1"],
            "kind": ["input", "fuel", "science"],
            "name": ["lab", "electric-mining-drill", "underground-belt"],
        }.items():
            for value in values:
                request = action()
                request["sources"][0][field] = value
                variants.append(request)
        for value in (float("inf"), float("nan"), True, "1"):
            request = action()
            request["sources"][0]["position"]["x"] = value
            variants.append(request)
        request = action()
        request["sources"][0]["position"]["z"] = 1
        variants.append(request)
        request = action()
        request["sources"][0]["count"] = 50
        variants.append(request)
        request = action()
        request["sources"].append(deepcopy(request["sources"][0]))
        variants.append(request)
        for request in variants:
            with self.subTest(request=request), self.assertRaises(ValueError):
                execute_take_many(self.game, request)
        self.game.query.assert_not_called()

    def test_python_world_mismatch_stops_before_native_io(self):
        request = action()
        request["world_id"] = "other"
        with self.assertRaises(ValueError):
            execute_take_many(self.game, request)
        self.game.query.assert_not_called()

    def test_one_native_sweep_receipt_uses_aggregate_not_per_source_limit(self):
        request = action()
        request["sources"] = [source(1), source(2, x=2.5), source(3, x=3.5)]
        receipt = {
            "ok": True,
            "status": "succeeded",
            "moved": 50,
            "requested": 50,
            "sources": [
                {"unit_number": 1, "moved": 0, "reason": "source_identity_changed"},
                {"unit_number": 2, "moved": 32},
                {"unit_number": 3, "moved": 18},
            ],
        }
        self.game.query.return_value = receipt
        self.assertEqual(execute_take_many(self.game, request), receipt)
        self.game.query.assert_called_once()

    def test_inconsistent_or_overdrawn_mocked_receipts_are_not_silently_accepted(self):
        for moved, rows in (
            (51, [{"unit_number": 1, "moved": 51}]),
            (8, [{"unit_number": 1, "moved": 7}]),
            (8, [{"unit_number": 2, "moved": 8}]),
            (8, [{"unit_number": 1, "moved": 4}, {"unit_number": 1, "moved": 4}]),
        ):
            with self.subTest(moved=moved, rows=rows):
                self.game.query.return_value = {"ok": True, "status": "succeeded", "moved": moved, "sources": rows}
                with self.assertRaisesRegex(RuntimeError, "reconcile"):
                    execute_take_many(self.game, action())

    def test_full_inventory_or_empty_stocks_returns_waiting_without_fake_movement(self):
        self.game.query.return_value = {"ok": True, "status": "waiting", "moved": 0, "sources": {}}
        self.assertEqual(execute_take_many(self.game, action())["sources"], [])

    def test_moving_circuit_probes_keep_sixteen_paid_withdrawals(self):
        belts = [source(i, x=i + 0.5) for i in range(1, 50)]
        act = dict(action(), item="advanced-circuit", sources=belts[:48])
        validate_take_many(act)
        for bad in (
            dict(act, sources=belts),
            dict(act, item="iron-plate"),
            dict(act, sources=[*belts[:16], source(90, "iron-chest", "chest", 91)]),
        ):
            with self.assertRaises(ValueError):
                validate_take_many(bad)
        self.game.query.return_value.update(moved=17, sources=[dict(unit_number=i, moved=1) for i in range(1, 18)])
        with self.assertRaises(RuntimeError):
            execute_take_many(self.game, act)
        try:
            from lupa import LuaRuntime
        except ImportError:
            self.skipTest("lupa not installed")
        lua = LuaRuntime()
        lua.globals().x = lua.table_from(act, recursive=True)
        lua.execute("""
            d={world_id=x.world_id}; f={}; s={}; prototypes={item={[x.item]={}}}
            success=function(v)return v end
            paid=0; held=0
            a={valid=true,force=f,get_main_inventory=function()return {
                valid=true,get_insertable_count=function()return 100 end,
                insert=function(v)held=held+v.count;return v.count end}end}
            target=function(p)
                local u=p.x-0.5
                return {valid=true,position=p,unit_number=u,force=f,surface=s,type="transport-belt",
                  get_transport_line=function(i)return {
                    get_item_count=function()return (u>20 and i==1) and 1 or 0 end,
                    remove_item=function(v)paid=paid+v.count;return v.count end}end}
            end
        """)
        result = lua.execute(TAKE_MANY_LUA)
        self.assertEqual((result.moved, len(result.sources), lua.globals().paid, lua.globals().held), (16, 36, 16, 16))

    def test_uncertain_mutation_is_never_retried(self):
        self.game.query.side_effect = TimeoutError("unknown native outcome")
        with self.assertRaises(TimeoutError):
            execute_take_many(self.game, action())
        self.game.query.assert_called_once()

    def test_native_query_line_flattening_cannot_turn_comments_into_missing_code(self):
        execute_take_many(self.game, action())
        body = self.game.query.call_args.args[0]
        flattened = " ".join(body.splitlines())
        self.assertNotIn("--", TAKE_MANY_LUA)
        self.assertNotIn("--", flattened)
        self.assertIn("return success{status=total>0", flattened)


if __name__ == "__main__":
    unittest.main()
