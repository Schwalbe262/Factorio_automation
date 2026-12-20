from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from factorio_agent import utility_science as us
from factorio_agent.core.deterministic_state import _atomic_json
from factorio_agent.jobs import RESEARCH_CAPABILITIES


class UtilityScienceTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ex = SimpleNamespace(
            game=Mock(backend="assisted"),
            builder=Mock(),
            site=Mock(),
            catalog=SimpleNamespace(fingerprint="fp", recipes={}),
            production_rows=SimpleNamespace(root=self.root),
        )
        self.pipe = dict(us.entity("pipe", 0.5, 0.5), fluids={us.ACID: 100}, unit_number=3)
        self.pole = dict(us.entity("small-electric-pole", 3.5, 2.5), unit_number=4, electric_network_id=12)
        self.board = dict(blocks={"production_row_processing-unit": dict(entities=[self.pipe])})
        self.ex.production_rows._board = lambda obs: self.board
        self.obs = dict(
            world_id="w",
            tick=100,
            inventory={},
            entities=[self.pipe, self.pole],
            technologies={us.purple.TECH: True, us.PACK: True},
            enabled_recipes={k: True for k in (*us.BANK, us.purple.MACHINE)},
        )
        self.ex.builder._occupied_by_plan.side_effect = lambda rows: {us.xy(q) for q in rows}
        self.ex.builder.catalog.recipes = {us.CELL: dict(ingredients=[dict(type="fluid", name=us.ACID, amount=20)])}

    @patch.object(us.purple, "prepare", return_value=dict(entities=[], interface_units={}))
    @patch.object(us, "preflight", return_value=dict(ok=True, clear_obstacles=[]))
    def test_acid_must_be_live_and_published(self, check, rest):
        self.pipe["fluids"][us.ACID] = 19.9
        self.assertIsNone(us.prepare(self.ex.game, self.ex.builder, self.obs, self.board))
        self.pipe["fluids"][us.ACID] = 20
        plan = us.prepare(self.ex.game, self.ex.builder, self.obs, self.board)
        self.assertEqual(plan["acid_unit"], 3)
        self.assertEqual(plan["entities"][0]["recipe"], us.CELL)
        self.assertEqual(plan["interface_units"][us._key(self.pole)], 4)
        self.assertIsNone(us.prepare(self.ex.game, self.ex.builder, self.obs, dict(blocks={})))
        self.pipe["fluids"] = {"petroleum-gas": 100}
        self.assertIsNone(us.prepare(self.ex.game, self.ex.builder, self.obs, self.board))

    def test_publish_before_paid_action_and_block_changed_acid(self):
        self.assertIn(us.OWNER, RESEARCH_CAPABILITIES)
        self.ex.game.query.return_value = dict(ok=True, done=False, tick=100, consumed=3)
        self.ex.site.utility_science.return_value = dict(entities=[], interface_units={us._key(self.pipe): 3})
        self.ex.builder.ensure_plan.return_value = dict(type="craft")
        self.assertEqual(us.step(self.ex, self.obs)["type"], "craft")
        self.assertTrue((self.root / "utility-science.json").exists())
        self.assertIn(us.OWNER, self.board["blocks"])
        self.pipe["unit_number"] = 12
        self.assertEqual(us.step(self.ex, self.obs)["status"], "blocked")
        self.ex.builder.ensure_plan.assert_called_once()

    @patch.object(us.purple, "_green_supply", return_value={"type": "take_many"})
    @patch.object(us.purple, "_processor_surplus", return_value=None)
    @patch("factorio_agent.electric_engine_supply.supply", return_value=None)
    def test_frame_wait_restarts_verified_motor_circuit_supply(self, supply, surplus, green):
        item = "electric-engine-unit"
        self.ex.catalog.recipes[item] = dict(ingredients=[dict(name="electronic-circuit", amount=2)])
        self.ex.catalog.recipes[us.FRAME] = dict(ingredients=[dict(name=item, amount=1)])
        self.ex.bootstrap = Mock()
        self.ex.bootstrap.ensure_item.return_value = dict(status="waiting")
        motor = dict(
            us.entity("assembling-machine-2", 6.5, 1.5, recipe=item),
            inventory={},
            electric_network_connected=True,
            status_name="item_ingredient_shortage",
        )
        self.obs["entities"].append(motor)
        row = dict(
            phase="verified",
            world_id="w",
            catalog_fingerprint="fp",
            item=item,
            plan=dict(entities=[motor], assisted_inputs=True),
        )
        self.ex.production_rows.state = Mock(return_value=row)
        machines = [dict(recipe=us.FRAME, inventory={})]
        self.assertEqual(us.feed(self.ex, self.obs, machines, []), green.return_value)
        motor["inventory"]["electronic-circuit"] = 1
        self.assertEqual(us.feed(self.ex, self.obs, machines, []), green.return_value)
        motor["inventory"]["electronic-circuit"] = 2
        self.assertEqual(us.feed(self.ex, self.obs, machines, [])["status"], "waiting")
        motor["inventory"].clear()
        row["world_id"] = "old"
        self.assertEqual(us.feed(self.ex, self.obs, machines, [])["status"], "waiting")
        self.assertEqual(green.call_count, 2)
        self.ex.bootstrap.ensure_item.return_value = dict(type="take", item=item)
        self.assertEqual(us.feed(self.ex, self.obs, machines, [])["item"], item)
        self.assertEqual(supply.call_count, 4)

    @patch.object(us, "_motor_supply")
    def test_motor_preload_preserves_module_batch_and_yields_between_supply_turns(self, supply):
        from factorio_agent.construction_supply import COLLECT_BATCH

        motors = "electric-engine-unit"
        circuits = "electronic-circuit"
        machines = [dict(recipe=p, inventory={}) for p in us.BANK]
        labs = [dict(inventory={us.PACK: 1})]
        self.ex.bootstrap = Mock()
        self.ex.bootstrap.ensure_item.return_value = dict(status="waiting")
        supply.return_value = dict(type="take_many", item=circuits)

        def run():
            return us._parallel_supply(self.ex, self.obs, machines, labs)

        self.assertIs(run(), supply.return_value)
        self.assertIsNone(run())
        self.obs["inventory"][circuits] = 3 * COLLECT_BATCH
        supply.return_value = dict(type="insert", item=circuits, count=3 * COLLECT_BATCH)
        self.assertEqual(run()["count"], 2 * COLLECT_BATCH)
        self.assertEqual(self.obs["inventory"][circuits], 3 * COLLECT_BATCH)
        self.obs["inventory"].clear()
        self.obs["tick"] += 360
        self.ex.bootstrap.ensure_item.return_value = dict(type="take", item=motors)
        self.assertEqual(run()["item"], motors)
        self.obs["tick"] += 360
        labs[0]["inventory"][us.PACK] = 2 * us.purple.SCIENCE_COURIER_BATCH
        self.assertIsNone(run())
        self.assertEqual(supply.call_count, 2)

    def test_partial_supply_shares_paid_inputs_and_reserves_module_circuits(self):
        motor, green = "electric-engine-unit", "electronic-circuit"
        self.ex.catalog.recipes = {
            us.CELL: dict(
                ingredients=[
                    dict(name=us.ACID, type="fluid", amount=20),
                    dict(name="iron-plate", amount=1),
                    dict(name="copper-plate", amount=1),
                ]
            ),
            us.FRAME: dict(
                ingredients=[dict(name=motor, amount=1), dict(name=green, amount=3), dict(name=us.CELL, amount=2)]
            ),
            us.PACK: dict(ingredients=[dict(name=us.FRAME, amount=1)]),
        }
        machines = [
            dict(
                us.entity("chemical-plant" if item == us.CELL else us.purple.MACHINE, i + 0.5, 2.5, recipe=item),
                unit_number=i,
                inventory={},
            )
            for i, item in enumerate(us.BANK, 1)
        ]
        stock = {motor: 7, green: 16, "iron-plate": 40, "copper-plate": 8, us.ACID: 50}
        self.obs.update(research=us.TECH, inventory=dict(stock))
        action = us._parallel_supply(self.ex, self.obs, machines, [])
        self.assertEqual(action["type"], "science_round")
        self.assertEqual(
            [(m["unit_number"], m["item"], m["count"]) for m in action["moves"]],
            [(1, "iron-plate", 20), (1, "copper-plate", 8), (2, motor, 5), (2, green, 6), (3, motor, 2)],
        )
        self.assertEqual(self.obs["inventory"], stock)
        self.ex.game.backend = "character"
        self.assertEqual(us.feed(self.ex, self.obs, machines, [])["type"], "insert")

    def test_meter_plates_not_fluids_and_use_bound_lab(self):
        self.ex.catalog.recipes[us.CELL] = dict(
            ingredients=[dict(name=us.ACID, type="fluid", amount=20), dict(name="iron-plate", amount=1)]
        )
        self.obs["inventory"] = {"iron-plate": 40, us.ACID: 20}
        plant = dict(us.entity("chemical-plant", 1.5, 2.5, recipe=us.CELL), unit_number=12, inventory={})
        action = us.feed(self.ex, self.obs, [plant], [])
        self.assertEqual((action["item"], action["count"], action["unit_number"]), ("iron-plate", 20, 12))
        lab = dict(us.entity("lab", 6.5, 2.5), unit_number=18, inventory={})
        self.obs["inventory"][us.PACK] = 5
        action = us.feed(self.ex, self.obs, [plant], [lab])
        self.assertTrue(action["utility_science"])
        self.assertEqual((action["item"], action["inventory"], action["count"]), (us.PACK, "lab_input", 5))

    @patch.object(us, "utility_round", return_value=None)
    @patch.object(us, "_labs")
    @patch.object(us, "purple_feed", return_value=dict(type="science_round"))
    @patch.object(us.purple, "plastic_fuel", return_value=dict(type="take_many", item="coal"))
    def test_backlog_yields_to_upstream_and_preserves_coal_delivery(self, fuel, delivery, labs, round_):
        labs.return_value = [dict(name="lab", electric_network_connected=True, inventory={us.PACK: 10})]
        self.obs.update(research=us.TECH, entities=labs.return_value)
        bank = [dict(recipe=name) for name in us.BANK]

        def step():
            return us.operate(self.ex, self.obs, {}, self.board, bank)

        for _ in range(3):
            self.assertIs(step(), delivery.return_value)
        self.assertIs(step(), fuel.return_value)
        self.obs["inventory"]["coal"] = 50
        self.assertIs(step(), fuel.return_value)
        self.assertEqual(delivery.call_count, 3)
        self.assertTrue(delivery.call_args.kwargs["delivery_only"])

    @patch.object(us, "utility_round", return_value=None)
    @patch.object(us, "_labs")
    @patch.object(us, "purple_feed")
    @patch.object(us.purple, "plastic_fuel", return_value=dict(type="take_many", item="coal"))
    def test_last_five_yellow_packs_in_four_labs_use_ready_purple_output(self, fuel, delivery, labs, round_):
        stock = {k + "-science-pack": 2 for k in ("automation", "logistic", "chemical")}
        labs.return_value = [
            dict(
                us.entity("lab", i * 4.0, 0),
                unit_number=i,
                electric_network_connected=True,
                status_name="missing_science_packs",
                inventory={**stock, us.PACK: count},
            )
            for i, count in enumerate((2, 1, 1, 1), 1)
        ]
        machine = dict(
            us.entity("assembling-machine-2", 0.5, 4.5, recipe=us.purple.PACK),
            unit_number=10,
            inventory={},
            output_inventory={us.purple.PACK: 6},
        )
        self.obs.update(research=us.TECH, entities=[machine, *labs.return_value], inventory={})
        self.ex.catalog.recipes = {us.purple.PACK: dict(ingredients=[])}
        delivery.return_value = us.purple._bank_round(self.ex, self.obs, [machine], labs.return_value)
        bank = [dict(recipe=name) for name in us.BANK]
        action = us.operate(self.ex, self.obs, {}, self.board, bank)
        self.assertTrue(delivery.call_args.kwargs["delivery_only"])
        take, *loads = action["moves"]
        self.assertEqual((take["type"], take["count"]), ("take", 6))
        self.assertEqual([(m["unit_number"], m["count"]) for m in loads], [(1, 2), (2, 1), (3, 1), (4, 1)])
        labs.return_value[0]["inventory"]["chemical-science-pack"] = 1
        self.assertIs(us.operate(self.ex, self.obs, {}, self.board, bank), fuel.return_value)
        self.assertEqual(delivery.call_count, 1)

    @patch.object(us, "utility_round", return_value=None)
    @patch.object(us, "_labs", return_value=[dict(inventory={})])
    @patch.object(us, "_parallel_supply", return_value=dict(type="take_many", item="processing-unit"))
    @patch.object(us.purple, "plastic_fuel")
    def test_empty_yellow_bank_gets_one_turn_between_plastic_trips(self, fuel, supply, labs, round_):
        self.obs.update(research=us.TECH, inventory={"coal": 50})
        bank = [dict(recipe=name) for name in us.BANK]
        fuel.side_effect = [dict(type="insert", item="coal"), dict(type="take_many", item="coal")]

        def step():
            return us.operate(self.ex, self.obs, {}, self.board, bank)

        self.assertEqual(step()["type"], "insert")
        self.obs["inventory"]["coal"] = 0
        self.assertIs(step(), supply.return_value)
        self.assertEqual(step()["item"], "coal")
        supply.assert_called_once()

    @patch("factorio_agent.science_steel.support", return_value=dict(type="insert", item="coal", count=8))
    @patch.object(us.purple, "_plastic_surplus")
    @patch.object(us, "utility_round", return_value=None)
    @patch.object(us, "_labs", return_value=[])
    def test_full_plastic_batch_precedes_steel_then_yields(self, labs, round_, surplus, steel):
        self.obs["research"] = us.TECH
        bank = [dict(recipe=name) for name in us.BANK]
        pickup = dict(type="take_many", item="coal", count=50)
        delivery = dict(type="insert", item="coal", count=50, expected_recipe="plastic-bar")
        surplus.side_effect = [pickup, delivery]

        def step():
            return us.operate(self.ex, self.obs, {}, self.board, bank)

        self.assertEqual(step(), pickup)
        self.obs["inventory"]["coal"] = 50
        self.assertEqual(step(), delivery)
        steel.assert_not_called()
        self.obs["inventory"]["coal"] = 8
        self.assertEqual(step(), steel.return_value)
        self.assertEqual(surplus.call_count, 2)

    @patch("factorio_agent.science_steel.support", return_value=None)
    @patch.object(us, "purple_feed", return_value={"type": "take_many"})
    @patch.object(us, "_labs")
    def test_match_labs_even_when_totals_are_equal(self, labs, refill, steel):
        lab = dict(us.entity("lab", 6.5, 2.5), unit_number=10, inventory={})
        yellow = dict(lab, unit_number=20, inventory={us.PACK: 5})
        violet = dict(lab, unit_number=30, inventory={us.purple.PACK: 5})
        labs.return_value = [lab, yellow, violet]
        self.obs["research"] = us.TECH
        us.operate(self.ex, self.obs, {}, self.board, [])
        refill.assert_called_once_with(self.ex, self.obs, self.board, [yellow])
        self.obs["inventory"][us.PACK] = 5
        action = us.operate(self.ex, self.obs, {}, self.board, [])
        self.assertEqual(action["unit_number"], 30)

    @patch("factorio_agent.science_steel.support", return_value=None)
    @patch.object(us, "purple_feed", return_value=dict(type="take_many", item="iron-plate"))
    @patch.object(us, "_labs")
    def test_parallel_frame_pipeline_retains_module_circuits_and_yields_to_lab(self, labs, purple, steel):
        self.obs.update(research=us.TECH, inventory={"electronic-circuit": 28})
        labs.return_value = [dict(unit_number=1, inventory={us.PACK: 2})]
        self.ex.catalog.recipes[us.FRAME] = dict(
            ingredients=[dict(name="electronic-circuit", amount=3), dict(name=us.CELL, amount=2)]
        )
        m = dict(
            us.entity("assembling-machine-2", 1.5, 2.5, recipe=us.FRAME),
            unit_number=2,
            inventory={us.CELL: 10},
            status_name="item_ingredient_shortage",
        )
        m2 = dict(m, unit_number=3, position=dict(x=7.5, y=2.5), inventory={us.CELL: 4})
        pack = dict(m, recipe=us.PACK, unit_number=4, inventory={})

        def step():
            return us.operate(self.ex, self.obs, {}, self.board, [m, m2, pack])

        self.assertEqual(step()["count"], 9)
        m["inventory"]["electronic-circuit"] = 9
        self.obs["inventory"]["electronic-circuit"] = 19
        self.assertEqual(step()["count"], 6)
        self.obs["inventory"]["electronic-circuit"] = 12
        self.assertEqual(step(), purple.return_value)
        m["output_inventory"] = {us.FRAME: 2}
        self.assertEqual(step()["type"], "take")
        self.obs["inventory"][us.FRAME] = 2
        self.assertEqual(step()["unit_number"], 4)
        purple.return_value = dict(type="insert", inventory="lab_input")
        self.assertEqual(step(), purple.return_value)

    @patch("factorio_agent.science_restore.preflight", return_value={"ok": True})
    def test_utility_rebuilds_lost_purple_machine_only_with_ghost_and_receipt(self, check):
        specs = [
            us.entity(us.purple.MACHINE, 10.5 + i * 4, 5.5, recipe=recipe) for i, recipe in enumerate(us.purple.BANK)
        ]
        plan = dict(entities=specs, interface_units={})
        self.board["blocks"][us.purple.OWNER] = plan
        path = self.root / "production-science.json"
        bindings = {us._key(q): i + 10 for i, q in enumerate(specs)}
        _atomic_json(path, dict(plan=plan, world_id="w", catalog_fingerprint="fp", verified_tick=10, bindings=bindings))
        self.obs["research"] = us.TECH
        self.obs["enabled_recipes"].update(dict.fromkeys(us.purple.BANK, True))
        live = [dict(q, unit_number=i + 10, electric_network_connected=True) for i, q in enumerate(specs)]
        self.obs["entities"] = live
        i = us.purple.BANK.index(us.purple.FURNACE)
        lost = live[i]
        live[i] = dict(name="entity-ghost", position=lost["position"], unit_number=99)
        self.ex.game.query.return_value = {"ok": True, "matched": True}
        self.ex.builder.ensure_plan.return_value = dict(type="build", name=lost["name"], position=lost["position"])

        def feed(**kw):
            return us.purple_feed(self.ex, self.obs, self.board, [], **kw)

        self.assertIsNone(feed(delivery_only=True))
        self.ex.builder.ensure_plan.assert_not_called()
        build = feed()
        self.assertEqual((build["science_ghost"], build["previous_unit"]), (99, i + 10))
        live[i] = dict(lost, unit_number=105, recipe=None)
        self.ex.game.query.return_value = dict(ok=True, unit=104, tick=90)
        self.assertIsNone(feed())
        self.assertEqual(us._read(path)["bindings"], bindings)
        self.ex.game.query.return_value = dict(ok=True, unit=105, tick=90)
        self.assertIsNone(feed())
        self.assertEqual(us._read(path)["bindings"][us._key(lost)], 105)
        self.ex.builder.ensure_plan.return_value = dict(type="set_recipe", recipe=us.purple.FURNACE)
        self.assertEqual(feed()["recipe"], us.purple.FURNACE)

    @patch.object(us, "_labs")
    def test_passive_ammo_wait_leaves_iron_and_services_bound_purple_output(self, labs):
        labs.return_value = [dict(us.entity("lab", 1.5, 2.5), unit_number=10, inventory={us.PACK: 5})]
        self.board.update(world_id="w", catalog_fingerprint="fp")
        machines = [
            dict(
                us.entity("assembling-machine-2", 10.5 + 4 * i, 5.5, recipe=p),
                unit_number=20 + i,
                electric_network_connected=True,
                inventory={},
            )
            for i, p in enumerate(us.purple.BANK)
        ]
        plan = dict(entities=[dict(q) for q in machines])
        self.board["blocks"][us.purple.OWNER] = plan
        _atomic_json(
            self.root / "production-science.json",
            dict(
                world_id="w",
                catalog_fingerprint="fp",
                verified_tick=20,
                plan=plan,
                bindings={us._key(q): q["unit_number"] for q in machines},
            ),
        )
        for p in us.purple.BANK:
            self.ex.catalog.recipes[p] = dict(ingredients=[])
        self.ex.catalog.recipes[us.purple.STICK]["ingredients"] = [dict(name="iron-plate", amount=1)]
        self.obs.update(entities=machines, inventory={"iron-plate": 40, us.purple.PACK: 2})
        machines[-1]["output_inventory"] = {us.purple.PACK: 3}
        action = us.ammo_wait_delivery(self.ex, self.obs)
        self.assertEqual([(q["type"], q["count"]) for q in action["moves"]], [("take", 3), ("insert", 5)])
        self.assertEqual(self.obs["inventory"]["iron-plate"], 40)
        machines[-1]["output_inventory"] = {}
        self.ex.catalog.recipes[us.purple.RAIL]["ingredients"] = [dict(name="stone", amount=1)]
        with patch.object(us.purple, "_rail_stone", return_value=dict(type="take_many", item="stone")) as stone:
            self.assertIs(us.ammo_wait_delivery(self.ex, self.obs), stone.return_value)
            self.assertEqual(stone.call_args.args[2], 50)
        self.ex.catalog.recipes[us.purple.RAIL]["ingredients"] = []
        self.ex.catalog.recipes[us.purple.MODULE]["ingredients"] = [dict(name="electronic-circuit", amount=5)]
        self.ex.catalog.recipes[us.purple.STICK]["ingredients"] = []
        with patch.object(us.purple, "_green_supply") as green:
            for held, reserved, available in [(40, False, 0), (100, False, 50), (100, True, 0)]:
                self.obs["inventory"]["iron-plate"] = held
                self.ex.reserve_mine_iron = reserved
                self.assertIs(us.ammo_wait_delivery(self.ex, self.obs), green.return_value)
                self.assertEqual(green.call_args.args[1]["inventory"]["iron-plate"], available)
                self.assertEqual(self.obs["inventory"]["iron-plate"], held)
        machines[-1]["unit_number"] = 900
        self.assertIsNone(us.ammo_wait_delivery(self.ex, self.obs))

    @patch.object(us, "_labs", return_value=[dict(inventory={})])
    @patch.object(us, "step", return_value=dict(type="build", science_ghost=123))
    def test_empty_labs_resume_verified_utility_bank_during_passive_ammo_wait(self, step, labs):
        self.board.update(world_id="w", catalog_fingerprint="fp")
        self.obs.update(research=us.TECH, inventory={"iron-plate": 65})
        plan = dict(entities=[])
        self.board["blocks"][us.OWNER] = plan
        _atomic_json(self.root / "utility-science.json", dict(verified_tick=20, plan=plan))
        self.assertEqual(us.ammo_wait_delivery(self.ex, self.obs)["science_ghost"], 123)
        self.assertEqual(step.call_args.args[1]["inventory"]["iron-plate"], 15)
        self.assertEqual(self.obs["inventory"]["iron-plate"], 65)
        self.ex.reserve_mine_iron = True
        step.return_value = dict(type="take_many", item="iron-plate")
        self.assertIsNone(us.ammo_wait_delivery(self.ex, self.obs))
        self.obs["tick"] = 19
        self.assertIsNone(us.ammo_wait_delivery(self.ex, self.obs))
        self.assertEqual(step.call_count, 2)

    def test_one_courier_batch_starts_five_matching_idle_labs(self):
        stock = {name + "-science-pack": 2 for name in ("automation", "logistic", "chemical")}
        labs = [
            dict(
                us.entity("lab", 3.5 * n, 2.5),
                unit_number=n,
                status_name="missing_science_packs",
                inventory=dict(stock),
                electric_network_connected=True,
            )
            for n in range(1, 10)
        ]
        labs[0]["inventory"].pop("chemical-science-pack")
        labs[1]["electric_network_connected"] = False
        labs[2]["status_name"] = "working"
        self.obs.update(research=us.TECH, inventory={us.PACK: 5, us.purple.PACK: 5})
        self.ex.catalog.recipes = {p: dict(ingredients=[]) for p in (us.PACK, us.FRAME)}
        direct = us.yellow_delivery(self.obs, labs)
        yellow = us.utility_round(self.ex, self.obs, [], list(reversed(labs)))
        self.assertEqual(direct["moves"], yellow["moves"])
        for q in yellow["moves"]:
            labs[q["unit_number"] - 1]["inventory"][us.PACK] = q["count"]
        purple = us.purple._bank_round(self.ex, self.obs, [], labs)
        for action in (yellow, purple):
            self.assertEqual(action["type"], "science_round")
            self.assertEqual([m["unit_number"] for m in action["moves"]], [4, 5, 6, 7, 8])
            self.assertEqual(sum(m["count"] for m in action["moves"]), 5)
        self.assertEqual(self.obs["inventory"][us.PACK], 5)
        self.assertFalse(us.purple.parallel_lab_batch(self.obs, labs, us.purple.PACK, 4))
        labs[3]["inventory"].pop(us.PACK)
        self.assertFalse(us.purple.parallel_lab_batch(self.obs, labs, us.purple.PACK, 5))
        labs[-1]["inventory"][us.purple.PACK] = 1
        self.assertEqual(us.yellow_delivery(self.obs, labs)["unit_number"], 9)

    @patch.object(us, "_labs", return_value=[dict(unit_number=10, inventory={})])
    @patch.object(us.purple, "plastic_fuel", return_value=dict(type="take_many", item="coal"))
    def test_staged_frames_pull_both_pack_inputs_then_start_both_assemblers(self, fuel, labs):
        cpu, structure = "processing-unit", "low-density-structure"
        self.obs["research"] = us.TECH
        self.ex.catalog.recipes[us.FRAME] = dict(ingredients=[dict(name=us.CELL, amount=2)])
        self.ex.catalog.recipes[us.PACK] = dict(
            ingredients=[dict(name=cpu, amount=2), dict(name=us.FRAME, amount=1), dict(name=structure, amount=3)]
        )
        machines = [
            dict(
                us.entity("assembling-machine-2", i * 5 + 0.5, 1.5, recipe=item),
                unit_number=i + 1,
                inventory={us.FRAME: 5} if item == us.PACK else {},
            )
            for i, item in enumerate(us.BANK)
        ]
        self.ex.bootstrap = Mock()
        take = self.ex.bootstrap._take_output
        take.side_effect = lambda obs, item, n: dict(type="take_many" if item == cpu else "take", item=item, count=n)

        def step():
            return us.operate(self.ex, self.obs, {}, self.board, machines)

        self.obs["inventory"]["coal"] = 50
        self.assertIs(step(), fuel.return_value)
        self.obs["inventory"].clear()
        for item, count in ((cpu, 12), (structure, 18)):
            action = step()
            self.assertEqual((action["item"], action["count"]), (item, count))
            self.obs["inventory"][item] = count
        self.assertEqual(
            [(q["unit_number"], q["item"], q["count"]) for q in step()["moves"]],
            [(4, cpu, 6), (4, structure, 9), (5, cpu, 6), (5, structure, 9)],
        )
        self.obs["inventory"] = {cpu: 1}
        machines[3]["inventory"] = {us.FRAME: 1, cpu: 1}
        self.assertEqual(step()["count"], 6)
        labs.return_value[0]["inventory"][us.PACK] = 10
        self.assertIs(step(), fuel.return_value)
        self.assertEqual(take.call_count, 3)

    def test_carried_frames_size_one_pickup_per_ingredient_for_both_packers(self):
        cpu, structure = "processing-unit", "low-density-structure"
        self.ex.catalog.recipes[us.PACK] = dict(
            ingredients=[dict(name=cpu, amount=2), dict(name=us.FRAME, amount=1), dict(name=structure, amount=3)]
        )
        self.ex.catalog.recipes[us.FRAME] = dict(ingredients=[dict(name=us.CELL, amount=2)])
        self.ex.bootstrap = Mock()
        self.ex.bootstrap._take_output.side_effect = lambda obs, item, n: dict(type="take", item=item, count=n)
        bank = [
            dict(us.entity("assembling-machine-2", i * 5 + 0.5, 1.5, recipe=us.PACK), inventory=stock, unit_number=i)
            for i, stock in enumerate(({us.FRAME: 1}, {}), 1)
        ]
        held = self.obs["inventory"] = {us.FRAME: 7}
        labs = [dict(unit_number=10, inventory={})]
        for item, count in ((cpu, 12), (structure, 18)):
            action = us._finish_staged_packs(self.ex, self.obs, bank, labs)
            self.assertEqual((action["item"], action["count"]), (item, count))
            held[item] = count
        moves = us.utility_round(self.ex, self.obs, bank, labs)["moves"]
        self.assertEqual([m["count"] for m in moves if m["item"] == us.FRAME], [2, 3])
        self.assertEqual([m["count"] for m in moves if m["item"] == structure], [9, 9])
        self.assertEqual(held[us.FRAME], 7)
        # A single loose frame goes to the machine with matching staged stock.
        bank[0]["inventory"] = {}
        bank[1]["inventory"] = {cpu: 2, structure: 1}
        self.obs["inventory"] = {us.FRAME: 1}
        action = us._finish_staged_packs(self.ex, self.obs, bank, labs)
        self.assertEqual((action["item"], action["count"]), (structure, 2))
        self.obs["inventory"] = {}
        self.assertIsNone(us._finish_staged_packs(self.ex, self.obs, bank, labs))

    def test_parallel_bank_shares_new_outputs_and_stages_both_frames_once(self):
        green = "electronic-circuit"
        self.ex.catalog.recipes[us.FRAME] = dict(ingredients=[dict(name=green, amount=3), dict(name=us.CELL, amount=2)])
        self.ex.catalog.recipes[us.PACK] = dict(
            ingredients=[dict(name=us.FRAME, amount=1), dict(name="processing-unit", amount=2)]
        )
        machines = [
            dict(
                us.entity("chemical-plant" if i == 0 else "assembling-machine-2", i * 5 + 0.5, 1.5, recipe=item),
                unit_number=i + 1,
                inventory={},
            )
            for i, item in enumerate(us.BANK)
        ]
        machines[0]["output_inventory"] = {us.CELL: 4}
        machines[1]["output_inventory"] = {us.FRAME: 1}
        machines[3]["output_inventory"] = {us.PACK: 3}
        machines[4]["inventory"] = {"processing-unit": 2}
        self.obs["inventory"] = {green: 16, us.PACK: 2}
        waiting = dict(us.entity("lab", 5.5, 8.5), unit_number=7, inventory={us.PACK: 3})
        paired = dict(waiting, unit_number=8, inventory={us.purple.PACK: 5})
        action = us.utility_round(self.ex, self.obs, machines, [waiting, paired])
        moves = action["moves"]
        self.assertEqual([(q["item"], q["count"]) for q in moves[:3]], [(us.CELL, 4), (us.FRAME, 1), (us.PACK, 3)])
        self.assertEqual(
            [(q["unit_number"], q["item"], q["count"]) for q in moves[3:]],
            [(8, us.PACK, 5), (5, us.FRAME, 1), (2, green, 3), (2, us.CELL, 2), (3, green, 3), (3, us.CELL, 2)],
        )
        self.assertEqual(self.obs["inventory"], {green: 16, us.PACK: 2})
        self.obs["inventory"][green] = 15
        moves = us.utility_round(self.ex, self.obs, machines, [waiting, paired])["moves"]
        self.assertEqual(sum(q["count"] for q in moves if q["item"] == green), 3)

    def test_native_completion_and_consumption_required(self):
        _atomic_json(
            self.root / "utility-science.json",
            dict(world_id="w", catalog_fingerprint="fp", verified_tick=90, consumed=3),
        )
        self.ex.game.query.return_value = dict(ok=True, done=False, tick=101, consumed=503)
        self.assertIsNone(us.proof(self.ex, self.obs))
        self.ex.game.query.return_value.update(done=True, consumed=3)
        self.assertIsNone(us.proof(self.ex, self.obs))
        self.ex.game.query.return_value.update(consumed=503)
        self.assertEqual(us.proof(self.ex, self.obs)["technology"], us.TECH)
        self.assertIn(us.PACK, self.ex.game.query.call_args.args[0])
