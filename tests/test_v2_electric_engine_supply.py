import unittest
from types import SimpleNamespace
from unittest.mock import patch

from factorio_agent.electric_engine_supply import buffers, supply, CIRCUIT, ENGINE, PRODUCT
from factorio_agent.board import entity
from factorio_agent.construction_supply import validate_take_many


class ElectricSupply(unittest.TestCase):
    def setUp(self):
        ports = [
            dict(kind="item", item=item, facing=4, position=dict(x=3.5, y=i + 0.5))
            for i, item in enumerate((CIRCUIT, ENGINE))
        ]
        self.routed = buffers(dict(inputs=ports, entities=[]))
        self.feeds = self.routed["assisted_inputs"]
        self.assertEqual(self.feeds[ENGINE]["arm"]["direction"], 12)
        meta = dict(world_id="w", catalog_fingerprint="c", phase="verified")
        stock = entity("steel-chest", 12.5, 4.5)
        output = entity("steel-chest", 16.5, 4.5)
        belts = [entity("transport-belt", i + 0.5, 10.5) for i in range(10)]
        self.states = {
            ENGINE: dict(meta, item=ENGINE, line=dict(tail=dict(chest=stock))),
            CIRCUIT + "__belt": dict(meta, item=CIRCUIT, line=dict(entities=belts)),
            PRODUCT: dict(
                meta, item=PRODUCT, line=dict(tail=dict(chest=output)), plan=dict(assisted_inputs=self.feeds)
            ),
        }
        self.rows = SimpleNamespace(
            state=self.states.get, catalog=SimpleNamespace(fingerprint="c"), game=SimpleNamespace(backend="assisted")
        )
        self.obs = dict(
            world_id="w",
            inventory={},
            entities=[dict(e, electric_network_connected=True) for e in self.routed["entities"]]
            + [output, dict(stock, inventory={ENGINE: 60})]
            + [dict(e, unit_number=i + 1, belt_inventory={CIRCUIT: 4}) for i, e in enumerate(belts)],
        )

    def test_silo_pipe_wait_feeds_only_the_verified_empty_stock_row(self):
        from factorio_agent.handlers.rocket import _supply_wait

        ex = SimpleNamespace(production_rows=self.rows)
        wait = dict(status="waiting", reason="rocket_silo_waits_for_pipe")
        plan = dict(entity("assembling-machine-1", 8.5, 8.5), recipe="pipe")
        machine = dict(plan, electric_network_connected=True, status_name="item_ingredient_shortage")
        chest = entity("steel-chest", 9.5, 14.5)
        self.states["pipe"] = dict(
            self.states[PRODUCT], item="pipe", line=dict(tail=dict(chest=chest)), plan=dict(entities=[plan])
        )
        self.obs["entities"].extend([dict(machine, position=dict(x=0.5, y=0.5)), machine, chest])
        self.obs["inventory"]["iron-plate"] = 56

        def step():
            return _supply_wait(ex, self.obs, wait, "rocket_silo")

        action = step()
        self.assertEqual((action["type"], action["position"], action["count"]), ("insert", plan["position"], 50))
        for change in (dict(recipe="gear"), dict(electric_network_connected=False), dict(output_inventory={"pipe": 1})):
            self.obs["entities"][-2] = dict(machine, **change)
            self.assertIs(step(), wait)
        self.obs["entities"][-2] = machine
        chest["inventory"] = {"pipe": 20}
        self.assertIs(step(), wait)
        chest["inventory"] = {}
        self.states["pipe"]["world_id"] = "old"
        self.assertIs(step(), wait)

    @patch("factorio_agent.planned_tap.released_tiles", return_value=set())
    @patch("factorio_agent.planning.preflight")
    def test_restore_green_outlet_before_processor_layout(self, check, released):
        from factorio_agent.electric_engine_supply import restore_processor_feed

        key = CIRCUIT + "__belt"
        src = self.states[key]
        belt = entity("transport-belt", 5.5, 15.5, 4)
        src.update(key=key, line=dict(entities=[belt], reserved_area=[[5, 15], [6, 16]]), plan=dict(entities=[belt]))
        self.rows.root = "."
        self.rows._board = lambda obs: dict(blocks={"production_row_" + key: src["plan"]})
        self.rows.builder = SimpleNamespace(_occupied_by_plan=lambda specs: {(5.5, 15.5)})
        self.obs["inventory"]["transport-belt"] = 1
        check.return_value = dict(ok=False, reason="block_protected_entity_obstruction", entity="item-on-ground")
        self.assertTrue(restore_processor_feed(self.rows, self.obs)["circuit_spill"])
        released.return_value = {(5.5, 15.5)}
        self.assertIsNone(restore_processor_feed(self.rows, self.obs))
        released.return_value = set()
        src["world_id"] = "stale"
        self.assertIsNone(restore_processor_feed(self.rows, self.obs))
        check.assert_called_once()

    def test_paid_circuit_repair_only_on_published_free_internal_cells(self):
        from unittest.mock import Mock, patch
        from factorio_agent.electric_engine_supply import restore_circuit_line

        key = CIRCUIT + "__belt"
        state = self.states[key]
        arm = entity("fast-inserter", 2.5, 12.5, 4)
        belt = entity("transport-belt", 3.5, 12.5, 8)
        trunk = entity("transport-belt", 44.5, 44.5, 8)
        state.update(
            key=key,
            line=dict(entities=[arm, belt], reserved_area=[[2, 12], [4, 13]]),
            plan=dict(entities=[arm, belt, trunk]),
        )
        self.rows.root = "."
        board = {"blocks": {"production_row_" + key: state["plan"]}}
        self.rows._board = lambda obs: board
        self.rows.builder = Mock()
        self.rows.builder.ensure_plan.return_value = {"type": "build"}
        self.rows.game.query = Mock(return_value=dict(ok=True, count=1))

        def repair():
            return restore_circuit_line(self.rows, self.obs, state)

        with (
            patch("factorio_agent.planned_tap.released_tiles", return_value={}) as released,
            patch("factorio_agent.planning.preflight") as check,
        ):
            check.return_value = dict(ok=True, clear_obstacles=[])
            self.assertEqual(repair(), {"type": "build"})
            self.assertEqual(self.rows.builder.ensure_plan.call_args.args[1]["entities"], [arm, belt])
            check.return_value = dict(
                ok=False,
                reason="block_protected_entity_obstruction",
                entity="item-on-ground",
                position=belt["position"],
            )
            self.obs["inventory"]["transport-belt"] = 1
            build = repair()
            self.assertEqual((build["type"], build["item"], build["cable_spill"]), ("build", "transport-belt", True))
            self.rows.game.query.return_value = dict(ok=False)
            self.assertIsNone(repair())
            check.return_value = dict(ok=True, clear_obstacles=[])
            released.return_value = {(3.5, 12.5): {}}
            self.assertIsNone(repair())
            released.return_value = {}
            self.obs["entities"].append(dict(belt, unit_number=68, direction=4))
            self.assertIsNone(repair())
            self.obs["entities"].pop()
            board["blocks"].clear()
            self.assertIsNone(repair())

    def test_orphan_copper_inlet_restores_downstream_first(self):
        from unittest.mock import Mock, patch
        from factorio_agent.electric_engine_supply import restore_circuit_line

        key = CIRCUIT + "__belt"
        owner = "production_row_" + key
        a, b = [
            dict(entity("underground-belt", x, 4.5, 4), belt_to_ground_type=role)
            for x, role in [(0.5, "input"), (2.5, "output")]
        ]
        first, last, end = [entity("transport-belt", x, 4.5, 4) for x in (3.5, 4.5, 5.5)]
        pair = dict(input=[0.5, 4.5], output=[2.5, 4.5], span=2, direction=4)
        plan = dict(entities=[a, b, first, last, end], underground_pairs=[pair])
        link = dict(item="copper-plate", owner=owner, source=first["position"], destination=end["position"])
        state = self.states[key]
        state.update(key=key, plan=plan, connections=[link], line=dict(entities=[end], reserved_area=[[3, 3], [6, 6]]))
        self.rows._board = lambda o: dict(blocks={owner: plan})
        self.rows.builder = Mock()
        self.rows.root = "unused"
        peer = dict(
            a,
            unit_number=75,
            underground_pair_verified=False,
            max_underground_distance=5,
            belt_inventory={"copper-plate": 4},
        )
        self.obs.update(
            entities=[peer, dict(end, unit_number=76)], inventory={"transport-belt": 2, "underground-belt": 1}
        )

        def repair():
            return restore_circuit_line(self.rows, self.obs, state)

        with (
            patch("factorio_agent.planned_tap.released_tiles", return_value={}) as released,
            patch("factorio_agent.planning.preflight", return_value=dict(ok=True, clear_obstacles=[])),
        ):
            self.assertEqual(repair()["position"], last["position"])
            released.return_value = {(3.5, 4.5): {}}
            self.assertIsNone(repair())
            released.return_value = {}
            self.obs["entities"].extend([dict(last, unit_number=77), dict(first, unit_number=78)])
            action = repair()
            self.assertEqual((action["belt_to_ground_type"], action["copper_peer"]["unit_number"]), ("output", 75))
            peer["underground_neighbour"] = {"unit_number": 81}
            self.assertIsNone(repair())
            peer.pop("underground_neighbour")
            peer["belt_inventory"] = {"iron-plate": 1}
            self.assertIsNone(repair())

    def test_paid_batches_and_reserve(self):
        take = supply(self.rows, self.obs)
        self.assertEqual((take["type"], take["item"], take["count"]), ("take", ENGINE, 30))
        self.obs["inventory"][ENGINE] = 30
        action = supply(self.rows, self.obs)
        self.assertEqual(action["type"], "insert")
        self.assertEqual(action["position"], self.feeds[ENGINE]["chest"]["position"])
        next(e for e in self.obs["entities"] if e["position"] == action["position"])["inventory"] = {ENGINE: 30}
        take = supply(self.rows, self.obs)
        self.assertEqual((take["type"], take["item"], take["count"]), ("take_many", CIRCUIT, 30))
        validate_take_many(take)

    def test_starved_electric_engine_circuits_request_iron_only_after_surplus_runs_out(self):
        self.obs["research"] = "rocket-silo"
        for e in self.obs["entities"]:
            if e["position"] == self.feeds[ENGINE]["chest"]["position"]:
                e["inventory"] = {ENGINE: 30}
        src = self.states[CIRCUIT + "__belt"]
        src["key"] = CIRCUIT + "__belt"
        spec = dict(entity("assembling-machine-1", 20.5, 21.5), recipe=CIRCUIT)
        src["line"]["entities"].append(spec)
        machine = dict(
            spec,
            unit_number=17,
            electric_network_connected=True,
            status_name="item_ingredient_shortage",
            inventory={"copper-cable": 9},
            products_finished=1,
        )
        self.obs["entities"].append(machine)

        def decide():
            return supply(self.rows, self.obs, feed_iron=lambda e: e)

        self.assertEqual(decide()["type"], "take_many")
        for e in self.obs["entities"]:
            e.pop("belt_inventory", None)
        self.assertIs(decide(), machine)
        machine["inventory"]["iron-plate"] = 1
        self.assertIsNone(decide())
        del machine["inventory"]["iron-plate"]
        src["world_id"] = "different"
        self.assertIsNone(decide())

    def test_silo_wait_shares_verified_circuits_only_while_motors_lag(self):
        from factorio_agent.handlers.rocket import _supply_wait
        from unittest.mock import patch

        producer = self.states[CIRCUIT + "__belt"]["line"]
        belts, producer["entities"] = producer["entities"], []
        for e in self.obs["entities"]:
            if ENGINE in e.get("inventory", {}):
                e["inventory"].clear()
        chest = dict(entity("steel-chest", 20.5, 3.5), inventory={})
        self.states["processing-unit"] = dict(
            world_id="w",
            catalog_fingerprint="c",
            phase="verified",
            item="processing-unit",
            sources=[dict(item=CIRCUIT, block="production_row_electronic-circuit__belt", kind="board_port")],
            line=dict(tail=dict(chest=chest)),
            plan=dict(entities=belts),
        )
        self.obs["entities"].append(chest)
        self.obs["technologies"] = {"rocket-silo": True}
        self.obs["inventory"] = {"processing-unit": 72, PRODUCT: 3}
        self.rows.catalog.recipes = {"processing-unit": dict(ingredients=[dict(name=CIRCUIT, amount=20)])}
        ex = SimpleNamespace(production_rows=self.rows)
        wait = dict(status="waiting", evidence=dict(item="processing-unit"))
        with patch("factorio_agent.circuit_split.share", return_value=None):
            take = _supply_wait(ex, self.obs, wait, "rocket_silo")
        validate_take_many(take)
        self.assertEqual(take["count"], 20)
        self.assertEqual(ex.next_motor_pickup, 480)
        with patch("factorio_agent.circuit_split.share", return_value=None):
            self.obs["inventory"][CIRCUIT] = 14
            delivery = _supply_wait(ex, self.obs, wait, "rocket_silo")
            self.assertEqual((delivery["type"], delivery["inventory"], delivery["count"]), ("insert", "chest", 14))
            del self.obs["inventory"][CIRCUIT]
        self.assertIsNone(supply(self.rows, self.obs))
        commissioning = dict(self.states[PRODUCT], phase="build", bar_set=True)
        self.assertIsNone(supply(self.rows, self.obs, dict(commissioning, bar_set=False)))
        self.assertIsNone(supply(self.rows, dict(self.obs, technologies={}), commissioning))
        self.assertIsNone(supply(self.rows, dict(self.obs, launch=dict(rockets_launched=1)), commissioning))
        first = supply(self.rows, self.obs, commissioning)
        validate_take_many(first)
        self.assertEqual(first["count"], 20)
        self.obs["inventory"][PRODUCT] = 58
        self.assertIsNone(supply(self.rows, self.obs, commissioning))
        self.assertIsNone(supply(self.rows, self.obs, silo=True))
        self.obs["inventory"]["processing-unit"] = 200
        wait["evidence"]["item"] = PRODUCT
        self.assertIs(_supply_wait(ex, self.obs, wait, "rocket_silo"), wait)
        self.obs["tick"] = 480
        self.assertEqual(_supply_wait(ex, self.obs, wait, "rocket_silo")["count"], 20)
        self.obs["inventory"][PRODUCT] = 200
        self.assertIsNone(supply(self.rows, self.obs, silo=True))

    def test_sparse_pickup_covers_next_tiles_until_mixed_or_unbound(self):
        from factorio_agent.electric_engine_supply import _moving_circuits
        from factorio_agent.transport import xy

        line = [dict(entity("transport-belt", i + 0.5, 10.5), direction=4, unit_number=i + 1) for i in range(5)]
        line[2]["belt_inventory"] = {"iron-plate": 1}
        action = dict(type="take_many", world_id="w", item=CIRCUIT, count=10, sources=[line[0]])
        result = _moving_circuits(action, line, lambda e: e, set())
        validate_take_many(result)
        self.assertEqual([q["unit_number"] for q in result["sources"]], [1, 2])
        result = _moving_circuits(action, line, lambda e: e, {xy(line[1])})
        self.assertEqual(len(result["sources"]), 1)

        action["item"] = "advanced-circuit"
        line[0]["belt_inventory"] = {action["item"]: 1}
        line[2]["belt_inventory"] = {CIRCUIT: 1}
        result = _moving_circuits(action, line, lambda e: e, set())
        self.assertEqual([q["unit_number"] for q in result["sources"]], [1, 2])

    def test_downstream_circuits_only_when_launch_processing_units_are_stocked(self):
        producer = self.states[CIRCUIT + "__belt"]["line"]
        belts, producer["entities"] = producer["entities"], []
        for e in self.obs["entities"]:
            if ENGINE in e.get("inventory", {}):
                e["inventory"].clear()
        chest = dict(entity("steel-chest", 20.5, 3.5), inventory={"processing-unit": 269})
        self.states["processing-unit"] = dict(
            world_id="w",
            catalog_fingerprint="c",
            phase="verified",
            item="processing-unit",
            sources=[dict(item=CIRCUIT, block="production_row_electronic-circuit__belt", kind="board_port")],
            line=dict(tail=dict(chest=chest)),
            plan=dict(entities=belts),
        )
        self.obs["entities"].append(chest)
        self.assertIsNone(supply(self.rows, self.obs))
        self.obs["research"] = "rocket-silo"
        self.rows.catalog.recipes = {"processing-unit": dict(ingredients=[dict(name=CIRCUIT, amount=20)])}
        self.assertIsNone(supply(self.rows, self.obs))
        for e in self.obs["entities"]:
            if e.get("belt_inventory"):
                e["belt_inventory"][CIRCUIT] = 8
        self.assertEqual(supply(self.rows, self.obs)["count"], 50)
        chest["inventory"]["processing-unit"] = 268
        self.assertIsNone(supply(self.rows, self.obs))
        for e in self.obs["entities"]:
            if e.get("belt_inventory"):
                e["belt_inventory"][CIRCUIT] = 4
        chest["inventory"]["processing-unit"] = 300
        take = supply(self.rows, self.obs)
        validate_take_many(take)
        self.assertEqual((take["item"], take["count"]), (CIRCUIT, 30))
        self.rows.catalog.recipes["asteroid-collector"] = dict(ingredients=[dict(name="processing-unit", amount=5)])
        chest["inventory"]["processing-unit"] = 0
        self.assertIsNone(supply(self.rows, self.obs, orbital=True))
        pu = self.states["processing-unit"]
        pu.update(phase="build", extended=1, key="processing-unit")
        machine = entity("assembling-machine-2", 12.5, 22.5, recipe="processing-unit")
        pu["line"]["entities"] = [machine]
        self.obs["inventory"]["processing-unit"] = 5
        board = {}
        self.rows._board = lambda obs: dict(blocks=board)
        self.assertIsNone(supply(self.rows, self.obs, orbital=True))
        board["production_row_processing-unit"] = pu["plan"]
        self.assertIsNone(supply(self.rows, self.obs, orbital=True))
        self.obs["inventory"]["processing-unit"] = 100
        self.assertIsNone(supply(self.rows, self.obs, silo=True))
        self.obs["entities"].append(
            dict(machine, unit_number=88, products_finished=12, electric_network_connected=True)
        )
        self.assertEqual(supply(self.rows, self.obs, silo=True)["count"], 20)
        self.obs["inventory"]["processing-unit"] = 5
        self.assertIsNone(supply(self.rows, self.obs, silo=True))
        self.assertEqual(supply(self.rows, self.obs, orbital=True)["count"], 30)
        self.assertIsNone(supply(self.rows, self.obs))
        self.obs["inventory"]["processing-unit"] = 4
        self.assertIsNone(supply(self.rows, self.obs, orbital=True))
        pu.update(phase="verified")
        self.obs["inventory"].clear()
        chest["inventory"]["processing-unit"] = 5
        self.assertEqual(supply(self.rows, self.obs, orbital=True)["count"], 30)
        self.assertIsNone(supply(self.rows, self.obs))
        chest["inventory"]["processing-unit"] = 300
        self.states["processing-unit"]["sources"].clear()
        self.assertIsNone(supply(self.rows, self.obs))

    def test_science_shares_only_verified_spare_after_both_launch_bills(self):
        from factorio_agent.advanced_circuits import _key
        from factorio_agent.electric_engine_supply import science_circuits

        meta = dict(world_id="w", catalog_fingerprint="c", phase="verified")
        red = dict(meta, bindings={})
        ex = SimpleNamespace(production_rows=self.rows, advanced_circuits=SimpleNamespace(state=red))
        self.obs["research"] = "rocket-silo"
        for i in range(2):
            m = dict(
                entity("assembling-machine-1", 25.5 + i * 4, 8.5),
                recipe="advanced-circuit",
                unit_number=101 + i,
                electric_network_connected=True,
                status_name="item_ingredient_shortage",
                inventory={"plastic-bar": 2, "copper-cable": 4},
            )
            self.obs["entities"].append(m)
            red["bindings"][_key(m)] = m["unit_number"]
        pu = "processing-unit"
        chest = dict(entity("steel-chest", 36.5, 4.5), unit_number=80, inventory={pu: 269})
        self.obs["entities"].append(chest)
        motor = self.states[PRODUCT]["line"]["tail"]["chest"]
        motor.update(unit_number=81, inventory={PRODUCT: 199})
        self.rows.catalog.recipes = {
            n: dict(ingredients=[dict(name=CIRCUIT, amount=c)]) for n, c in ((pu, 20), (PRODUCT, 2))
        }
        belts = self.states[CIRCUIT + "__belt"]["line"]["entities"]
        self.states[pu] = dict(
            meta,
            item=pu,
            line=dict(tail=dict(chest=chest)),
            plan=dict(entities=belts * 2),
            sources=[dict(item=CIRCUIT, block="production_row_electronic-circuit__belt", kind="board_port")],
        )
        self.assertIsNone(science_circuits(ex, self.obs))
        motor["inventory"][PRODUCT] = 200
        action = science_circuits(ex, self.obs)
        validate_take_many(action)
        self.assertEqual(action["count"], 10)
        self.obs["inventory"][CIRCUIT] = 10
        self.assertEqual(science_circuits(ex, self.obs)["type"], "insert")
        chest["inventory"][pu] -= 1
        self.assertIsNone(science_circuits(ex, self.obs))
        chest["inventory"][pu] += 1
        red["bindings"].clear()
        self.assertIsNone(science_circuits(ex, self.obs))

    def test_small_wire_haul_yields_between_launch_turns(self):
        from factorio_agent.science_engine_supply import wire_copper

        ex = SimpleNamespace(bootstrap=SimpleNamespace(ensure_item=lambda *args: dict(type="take_many", count=3)))
        obs = dict(tick=10, inventory={}, technologies={"rocket-silo": True})
        machines = [dict(recipe="copper-cable", status_name="item_ingredient_shortage", inventory={})]
        self.assertEqual(wire_copper(ex, obs, machines, red_waiting=2)["count"], 3)
        self.assertIsNone(wire_copper(ex, obs, machines, red_waiting=2))
        obs["tick"] += 300
        self.assertEqual(wire_copper(ex, obs, machines, red_waiting=2)["count"], 3)

    def test_start_second_wire_machine_only_with_parallel_demand(self):
        from factorio_agent.science_engine_supply import wire_copper

        wire = dict(recipe="copper-cable", status_name="working", inventory={"copper-plate": 12}, products_finished=8)
        spare = dict(
            wire,
            name="assembling-machine-2",
            unit_number=55,
            position=dict(x=2.5, y=3.5),
            status_name="item_ingredient_shortage",
            inventory={},
            products_finished=20,
        )
        green = dict(recipe=CIRCUIT, status_name="item_ingredient_shortage", inventory={"iron-plate": 4})
        self.obs["inventory"]["copper-plate"] = 72
        machines = [wire, spare, green]
        self.assertIsNone(wire_copper(None, self.obs, machines))
        self.assertEqual(wire_copper(None, self.obs, machines, red_waiting=1)["unit_number"], 55)
        self.assertIsNone(wire_copper(None, self.obs, [wire, spare], red_waiting=1))
        red = dict(
            recipe="advanced-circuit",
            status_name="item_ingredient_shortage",
            inventory={"plastic-bar": 4, "copper-cable": 8, "electronic-circuit": 1},
        )
        active = dict(green, status_name="working")
        row = [wire, spare, active, red, dict(red)]
        self.assertEqual(wire_copper(None, self.obs, row)["unit_number"], 55)
        self.assertIsNone(wire_copper(None, self.obs, row[:-1]))
        self.assertIsNone(wire_copper(None, self.obs, [wire, spare, dict(active, inventory={}), red, dict(red)]))
        self.assertEqual(wire_copper(None, self.obs, [wire, spare], red_waiting=2)["unit_number"], 55)
        machines.append(dict(green, inventory={"iron-plate": 2, "copper-cable": 1}))
        action = wire_copper(None, self.obs, machines)
        self.assertEqual((action["type"], action["unit_number"], action["count"]), ("insert", 55, 50))
        wire["status_name"] = "full_output"
        self.assertIsNone(wire_copper(None, self.obs, machines, red_waiting=2))
        self.assertIsNone(wire_copper(None, self.obs, machines))
        wire["status_name"] = "working"
        green["inventory"].clear()
        self.assertIsNone(wire_copper(None, self.obs, machines))

    def test_processing_restock_uses_its_own_proven_circuit_source_and_yields_to_mine(self):
        from factorio_agent.electric_engine_supply import processing_iron

        ex = SimpleNamespace(production_rows=self.rows, catalog=self.rows.catalog)
        self.obs["inventory"] = {"iron-plate": 50}
        chest = dict(entity("steel-chest", 30.5, 4.5), unit_number=71, inventory={"processing-unit": 39})
        machine = dict(
            entity("assembling-machine-2", 33.5, 4.5),
            unit_number=72,
            recipe="processing-unit",
            inventory={CIRCUIT: 8},
            status_name="item_ingredient_shortage",
        )
        green = dict(
            machine,
            unit_number=73,
            recipe=CIRCUIT,
            inventory={"copper-cable": 5},
            products_finished=2,
            electric_network_connected=True,
            position=dict(x=21.5, y=9.5),
        )
        self.obs["entities"].extend([chest, machine, green])
        self.states[CIRCUIT + "__belt"]["line"]["entities"].append(green)
        self.states["processing-unit"] = dict(
            world_id="w",
            catalog_fingerprint="c",
            phase="verified",
            item="processing-unit",
            sources=[dict(item=CIRCUIT, block="production_row_electronic-circuit__belt", kind="board_port")],
            line=dict(tail=dict(chest=chest), entities=[machine]),
        )
        self.assertEqual(processing_iron(ex, self.obs)["position"], green["position"])
        self.assertIsNone(processing_iron(ex, self.obs, stock_target=39))
        self.assertEqual(processing_iron(ex, self.obs, stock_target=40)["position"], green["position"])
        src = self.states[CIRCUIT + "__belt"]
        second = dict(green, unit_number=74, position=dict(x=25.5, y=9.5))
        self.obs["entities"].append(second)
        src["line"]["entities"].append(second)
        src.update(key=CIRCUIT + "__belt", plan=dict(entities=src["line"]["entities"]))
        self.rows._board = lambda obs: dict(blocks={"production_row_" + src["key"]: src["plan"]})
        action = processing_iron(ex, self.obs)
        self.assertEqual(action["type"], "science_round")
        self.assertEqual([(m["unit_number"], m["count"]) for m in action["moves"]], [(73, 25), (74, 25)])
        self.rows._board = lambda obs: dict(blocks={})
        self.assertIsNone(processing_iron(ex, self.obs))
        del src["plan"]
        src["line"]["entities"].pop()
        self.obs["entities"].pop()
        from unittest.mock import patch

        machine["inventory"][CIRCUIT] = 20
        self.obs["technologies"] = {"rocket-silo": True}
        with patch("factorio_agent.handlers.research._circuit_iron", return_value={"type": "take"}) as red:
            self.assertEqual(processing_iron(ex, self.obs), {"type": "take"})
            red.assert_called_once_with(ex, self.obs, launch=True)
        machine["inventory"][CIRCUIT] = 8
        machine["status_name"] = "working"
        self.assertEqual(processing_iron(ex, self.obs)["position"], green["position"])
        pu = self.states["processing-unit"]
        pu["plan"] = dict(entities=[entity("transport-belt", i + 0.5, 42.5) for i in range(24)])
        self.obs["entities"].extend(
            dict(e, unit_number=200 + i, belt_inventory={CIRCUIT: 8}) for i, e in enumerate(pu["plan"]["entities"])
        )
        self.assertIsNone(processing_iron(ex, self.obs))
        pu["line"]["main"] = dict(count=1, rated_per_minute=4.5, growth=dict(remaining_slots=1))
        self.obs["research"] = "rocket-silo"
        self.assertEqual(processing_iron(ex, self.obs)["position"], green["position"])
        pu["line"]["main"]["growth"]["remaining_slots"] = 0
        self.assertIsNone(processing_iron(ex, self.obs))
        self.obs.pop("research")
        machine.update(status_name="item_ingredient_shortage", products_finished=3, electric_network_connected=True)
        machine["inventory"]["advanced-circuit"] = 2
        trip = processing_iron(ex, self.obs)
        validate_take_many(trip)
        self.assertEqual(trip["count"], 30)
        # A stocked belt can still spare a delivery. At half stock the
        # same two idle circuit assemblers should receive iron first.
        src["line"]["entities"].append(second)
        self.obs["entities"].append(second)
        src["plan"] = dict(entities=src["line"]["entities"])
        self.rows._board = lambda obs: dict(blocks={"production_row_" + src["key"]: src["plan"]})
        self.assertEqual(processing_iron(ex, self.obs)["item"], CIRCUIT)
        pu["plan"]["entities"] = pu["plan"]["entities"][:12]
        refill = processing_iron(ex, self.obs)
        self.assertEqual(refill["type"], "science_round")
        self.assertEqual([(m["unit_number"], m["count"]) for m in refill["moves"]], [(73, 25), (74, 25)])
        self.obs["inventory"][CIRCUIT] = 30
        self.assertEqual(processing_iron(ex, self.obs)["position"], machine["position"])
        del self.obs["inventory"][CIRCUIT]
        del src["plan"]
        src["line"]["entities"].pop()
        self.obs["entities"].pop()
        pu["plan"]["entities"] = pu["plan"]["entities"][:5]
        self.assertNotEqual((processing_iron(ex, self.obs) or {}).get("type"), "take_many")
        pu["plan"]["entities"] = []
        pu.update(key="processing-unit", phase="build", extended=1)
        self.rows._board = lambda obs: dict(blocks={"production_row_processing-unit": pu["plan"]})
        machine.update(products_finished=0, electric_network_connected=True)
        self.assertIsNone(processing_iron(ex, self.obs))
        machine["products_finished"] = 2
        self.assertEqual(processing_iron(ex, self.obs)["position"], green["position"])
        pu["phase"] = "verified"
        ex.reserve_mine_iron = True
        self.assertIsNone(processing_iron(ex, self.obs))
        ex.reserve_mine_iron = False
        chest["inventory"]["processing-unit"] = 270
        self.assertIsNone(processing_iron(ex, self.obs))
        chest["inventory"].clear()
        self.states["processing-unit"]["sources"].clear()
        self.assertIsNone(processing_iron(ex, self.obs))

    def test_commission_only_unstarted_processor_with_both_other_inputs(self):
        from factorio_agent.electric_engine_supply import commission_processor

        item = "processing-unit"
        target = dict(
            entity("assembling-machine-2", 15.5, 15.5, recipe=item),
            unit_number=110,
            electric_network_connected=True,
            products_finished=0,
            status_name="item_ingredient_shortage",
            inventory={"electronic-circuit": 20},
            fluids={"sulfuric-acid": 5},
        )
        pu = dict(
            world_id="w",
            catalog_fingerprint="c",
            phase="build",
            key=item,
            item=item,
            sources=[dict(item="advanced-circuit", block="advanced_circuit_production", kind="route_tap")],
            line=dict(entities=[target]),
            plan={"ok": True},
        )
        board = {"blocks": {"production_row_processing-unit": pu["plan"]}}
        rows = SimpleNamespace(state=lambda k: pu, _board=lambda obs: board)
        blue = dict(world_id="w", catalog_fingerprint="c", phase="verified", sources={"advanced-circuit": {}})
        ex = SimpleNamespace(production_rows=rows, catalog=self.rows.catalog, blue=SimpleNamespace(state=blue))
        self.obs["inventory"]["advanced-circuit"] = 30
        self.obs["entities"] = [target]
        self.assertEqual(commission_processor(ex, self.obs)["position"], target["position"])
        pu["bar_set"] = True
        self.obs["inventory"].clear()
        with patch("factorio_agent.circuit_split.share", return_value=dict(type="configure_splitter")) as share:
            self.assertEqual(commission_processor(ex, self.obs)["type"], "configure_splitter")
            share.assert_called_once_with(rows, self.obs, first_craft=True)
            self.obs["entities"] = [dict(target, electric_network_connected=False)]
            self.assertIsNone(commission_processor(ex, self.obs))
            self.assertEqual(share.call_count, 1)
        old = dict(target, position=dict(x=11.5, y=15.5), unit_number=111, products_finished=5)
        belts = [entity("transport-belt", i + 0.5, 32.5) for i in range(20)]
        pu.update(extended=1)
        pu["plan"]["entities"] = [target, old, *belts]
        pu["line"]["entities"].append(old)
        self.obs["technologies"] = {"rocket-silo": True}
        blue["bindings"] = {"other": 1}
        self.obs["entities"] = [target, old] + [
            dict(q, unit_number=300 + i, belt_inventory={"advanced-circuit": 1}) for i, q in enumerate(belts)
        ]
        with patch("factorio_agent.circuit_split.share", return_value=None):
            action = commission_processor(ex, self.obs)
            validate_take_many(action)
            self.assertEqual((action["item"], action["count"]), ("advanced-circuit", 10))
            old["products_finished"] = 0
            self.assertIsNone(commission_processor(ex, self.obs))
            old["products_finished"] = 5
            self.obs["entities"][-1]["direction"] = 8
            self.assertIsNone(commission_processor(ex, self.obs))
        pu["line"]["entities"].pop()
        for change in (dict(products_finished=1), dict(fluids={}), dict(inventory={}), dict(recipe="other")):
            self.obs["entities"] = [dict(target, **change)]
            self.assertIsNone(commission_processor(ex, self.obs))
        self.obs["entities"] = [target]
        board["blocks"].clear()
        self.assertIsNone(commission_processor(ex, self.obs))

    def test_only_bound_chemical_science_surplus_above_reserve_can_feed_processing(self):
        from factorio_agent.advanced_circuits import _key
        from factorio_agent.electric_engine_supply import _red_surplus

        item = "advanced-circuit"
        belts = [
            dict(entity("transport-belt", i + 0.5, 42.5), unit_number=i + 201, belt_inventory={item: 8})
            for i in range(21)
        ]
        blue = dict(
            phase="verified",
            world_id="w",
            catalog_fingerprint="c",
            sources={item: {}},
            bindings={_key(e): e["unit_number"] for e in belts},
        )
        ex = SimpleNamespace(catalog=self.rows.catalog, blue=SimpleNamespace(state=blue))
        self.obs["entities"].extend(belts)
        target = dict(entity("assembling-machine-2", 55.5, 4.5), electric_network_connected=True)
        pu = dict(sources=[dict(item=item, block="advanced_circuit_production", kind="route_tap")])
        action = _red_surplus(ex, self.obs, pu, target)
        validate_take_many(action)
        self.assertEqual(action["count"], 18)
        self.obs["technologies"] = {"rocket-silo": True}
        self.assertEqual(_red_surplus(ex, self.obs, pu, target)["count"], 30)
        blue["bindings"] = {_key(e): e["unit_number"] for e in belts[:9]}
        self.assertEqual(_red_surplus(ex, self.obs, pu, target)["count"], 12)
        blue["bindings"].clear()
        self.assertIsNone(_red_surplus(ex, self.obs, pu, target))
        self.obs["inventory"][item] = 18
        self.assertEqual(_red_surplus(ex, self.obs, pu, target)["type"], "insert")
        pu["sources"].clear()
        self.assertIsNone(_red_surplus(ex, self.obs, pu, target))

    def test_world_and_power(self):
        self.obs["world_id"] = "other"
        self.assertIsNone(supply(self.rows, self.obs))
        self.obs["world_id"] = "w"
        for e in self.obs["entities"]:
            e["electric_network_connected"] = False
        self.assertIsNone(supply(self.rows, self.obs))
