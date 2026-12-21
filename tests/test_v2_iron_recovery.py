import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from factorio_agent import iron_recovery as recovery
from factorio_agent.board import entity
from factorio_agent.core.deterministic_builder import FactoryBuilder


class IronFuel(unittest.TestCase):
    def test_repair_commissioned_guards_before_coal_and_check_full_area(self):
        perimeter = Mock()
        bank = dict(defense_scope_id="mine")
        prior = dict(commissioned=True, areas=[[[0, 0], [9, 9]]], covering_posts=["a"], new_posts=["b"])
        perimeter.state = dict(coverage_scopes={"mine": prior})
        area = [[1, 1], [9, 6]]
        perimeter.ammunition_source_coverage.return_value = None
        self.assertIs(recovery._coal_guard(perimeter, {}, bank, area, "strip"), perimeter.step.return_value)
        perimeter.step.assert_called_once_with({}, required_posts={"a", "b"})
        perimeter.ammunition_source_coverage.return_value = {"posts": ["a", "b"]}
        self.assertIsNone(recovery._coal_guard(perimeter, {}, bank, area, "strip"))
        area[1][0] = 10
        self.assertIs(recovery._coal_guard(perimeter, {}, bank, area, "strip"), perimeter.ensure_coverage.return_value)

    @patch.object(recovery, "restore")
    def test_two_dry_boilers_trigger_recovery_during_research_before_launch(self, restore):
        ex = SimpleNamespace(next_iron_repair=900)
        obs = dict(tick=30, entities=[dict(name="boiler", status_name="no_fuel")])
        self.assertIsNone(recovery.emergency_coal(ex, obs, "research"))
        obs["entities"] *= 2
        self.assertIs(recovery.emergency_coal(ex, obs, "research"), restore.return_value)
        ex.next_coal_repair = 90
        self.assertIsNone(recovery.emergency_coal(ex, obs, "research"))
        restore.assert_called_once_with(ex, obs, coal_only=True)

    def setUp(self):
        from factorio_agent.construction_supply import V2Bootstrap

        ident = dict(world_id="w", catalog_fingerprint="c")
        row = [entity("stone-furnace", i * 3, 0) for i in (1, 2)]
        bank = dict(resource="iron-ore", producer_rows=dict(left=row))
        self.ex = SimpleNamespace(
            catalog=SimpleNamespace(fingerprint="c"),
            planned_bus=SimpleNamespace(state=dict(ident, phase="verified")),
            smelting=SimpleNamespace(state=dict(ident, automatic_feed_baseline={"tick": 1}, banks=[bank])),
            bootstrap=Mock(chest_fuel=V2Bootstrap.chest_fuel.__get__(Mock())),
        )
        self.obs = dict(
            world_id="w",
            tick=100,
            inventory={"coal": 130},
            entities=[
                dict(q, unit_number=i, recipe="iron-plate", inventory={"iron-ore": 2}, status_name="no_fuel")
                for i, q in enumerate(row, 1)
            ],
        )
        reserve = patch("factorio_agent.carried_surplus.allowance", return_value=98)
        reserve.start()
        self.addCleanup(reserve.stop)

    @patch.object(recovery, "preflight")
    def test_district_repair_obeys_current_board_and_spill_scope(self, check):
        a, b = [entity("transport-belt", i, 0) for i in (1, 2)]
        self.obs["entities"].append(dict(a, unit_number=3))
        plan = dict(ok=True, entities=[a, b])
        self.ex.smelting.state["plan"] = plan
        board = dict(world_id="w", catalog_fingerprint="c", blocks=dict(smelting_district=dict(plan)))
        self.ex.planned_bus._board = Mock(return_value=board)
        self.ex.game, self.ex.builder = Mock(), Mock()

        def step():
            self.obs["tick"] += 200
            return recovery.repair_feed(self.ex, self.obs)

        board["blocks"]["smelting_district"]["entities"] = [a]
        self.assertIsNone(step())
        board["blocks"]["smelting_district"]["entities"] = [a, b]
        self.obs["entities"][-1]["direction"] = 8
        self.assertIsNone(step())
        self.obs["entities"][-1]["direction"] = a.get("direction", 0)
        check.assert_not_called()
        check.return_value = dict(
            reason="block_protected_entity_obstruction", entity="item-on-ground", position=a["position"]
        )
        self.assertIsNone(step())
        self.ex.builder._recover_ground_items.assert_not_called()
        check.return_value["position"] = b["position"]
        self.ex.builder._recover_ground_items.return_value = dict(type="take")
        self.assertEqual(step()["type"], "take")
        self.ex.builder._recover_ground_items.assert_called_once_with(self.obs, b)
        check.return_value = dict(ok=True)
        self.ex.builder.ensure_plan.return_value = dict(type="build")
        self.assertEqual(step()["type"], "build")
        self.assertEqual(self.ex.builder.ensure_plan.call_args.args[1]["entities"], [b])
        self.assertIsNone(recovery.repair_feed(self.ex, self.obs))
        remote = entity("transport-belt", 50, 0)
        plan["entities"].append(remote)
        board["blocks"]["smelting_district"]["entities"] = plan["entities"]
        check.side_effect = [dict(ok=False, entity="medium-biter"), dict(ok=True)]
        self.assertEqual(step()["type"], "build")
        self.assertEqual(self.ex.builder.ensure_plan.call_args.args[1]["entities"], [remote])

    @patch.object(recovery, "preflight", return_value={"ok": True})
    def test_district_recovers_only_isolated_registered_pair_and_plain_splitter(self, check):
        splitter = entity("splitter", -4, 1, 4)
        a, b = [
            dict(entity("underground-belt", x, 1, 4), belt_to_ground_type=role)
            for x, role in ((1, "input"), (4, "output"))
        ]
        pair = dict(input=[1, 1], output=[4, 1], direction=4, span=3)
        plan = dict(ok=True, entities=[splitter, a, b], underground_pairs=[pair])
        self.ex.smelting.state["plan"] = plan
        published = dict(plan)
        self.ex.planned_bus._board = Mock(
            return_value=dict(world_id="w", catalog_fingerprint="c", blocks=dict(smelting_district=published))
        )
        self.ex.game, self.ex.builder = Mock(), Mock()
        self.ex.game.query.return_value = dict(ok=True, max_span=4)
        self.ex.builder.ensure_plan.return_value = dict(type="build")

        def step():
            self.obs["tick"] += 200
            if recovery.repair_feed(self.ex, self.obs):
                return self.ex.builder.ensure_plan.call_args.args[1]["entities"]

        self.assertEqual(step(), [splitter])
        splitter["splitter_output_priority"] = "left"
        self.assertEqual(step(), [a, b])
        published["underground_pairs"] = []
        self.assertIsNone(step())
        published["underground_pairs"] = [pair]
        self.obs["entities"].append(dict(a, unit_number=10))
        self.assertEqual(step(), [b])
        self.obs["entities"][-1]["underground_neighbour"] = {"unit_number": 12}
        self.assertIsNone(step())
        self.obs["entities"][-1] = dict(entity("underground-belt", 3, 1, 4), unit_number=12)
        self.assertIsNone(step())
        self.obs["entities"].pop()
        self.ex.game.query.return_value = dict(ok=True, max_span=2)
        self.assertIsNone(step())

    def test_last_full_batch_prefers_intact_arms_without_spending_boiler_reserve(self):
        arms = [entity("inserter", 6.5, y, 0) for y in (-1.5, 1.5)]
        self.ex.smelting.state["plan"] = dict(entities=arms)
        self.obs["entities"].extend(
            dict(q, unit_number=i, electric_network_connected=True) for i, q in enumerate(arms, 10)
        )
        self.obs["inventory"]["coal"] = 106
        action = recovery.refuel(self.ex, self.obs)
        self.assertEqual((action["count"], action["position"]), (8, self.obs["entities"][1]["position"]))

    @patch.object(recovery, "preflight", return_value=dict(ok=True))
    def test_broken_feed_can_reserve_only_idle_input_surplus(self, check):
        self.ex.game, self.ex.builder = Mock(), Mock()
        self.ex.builder.ensure_plan.return_value = dict(
            status="waiting", reason="waiting for drill-fed iron-plate production", evidence=dict(need=10)
        )
        donor = dict(
            entity("stone-furnace", 14, 0),
            type="furnace",
            unit_number=19,
            recipe="steel-plate",
            status_name="full_output",
            inventory={"iron-plate": 6},
        )
        self.obs["entities"].append(donor)
        gap = [entity("splitter", 1, 2, 4)]
        self.assertEqual(recovery._repair_gap(self.ex, self.obs, gap)["count"], 3)
        donor["inventory"]["iron-plate"] = 3
        self.assertEqual(recovery._repair_gap(self.ex, self.obs, gap)["status"], "waiting")

    def test_restart_only_a_verified_starved_bank(self):
        self.assertIsNone(recovery.refuel(self.ex, dict(self.obs, world_id="other")))
        self.ex.planned_bus.state["phase"] = "commission"
        self.assertIsNone(recovery.refuel(self.ex, self.obs))
        self.ex.planned_bus.state["phase"] = "verified"
        action = recovery.refuel(self.ex, self.obs)
        self.assertEqual((action["type"], action["inventory"], action["count"]), ("insert", "fuel", 16))
        self.assertIsNone(recovery.refuel(self.ex, self.obs))
        self.obs["entities"][0]["status_name"] = "working"
        self.assertIsNone(recovery.refuel(self.ex, dict(self.obs, tick=500)))

    def test_parallel_copper_restart_preserves_power_and_requires_connected_pairs(self):
        from factorio_agent.district_restart import restart

        self.ex.game = SimpleNamespace(backend="assisted")
        self.obs["inventory"]["coal"] = 50
        copper = [entity("stone-furnace", i * 3, 10) for i in (1, 2)]
        self.ex.smelting.state["banks"].append(dict(resource="copper-ore", producer_rows=dict(left=copper)))
        self.obs["entities"].extend(
            dict(q, unit_number=i, recipe="copper-plate", inventory={"copper-ore": 2}, status_name="no_fuel")
            for i, q in enumerate(copper, 3)
        )
        arms = [entity("inserter", x + 0.5, y + dy, 0) for x in (3, 6) for y in (0, 10) for dy in (-1.5, 1.5)]
        self.obs["entities"].extend(
            dict(q, unit_number=i, electric_network_connected=True) for i, q in enumerate(arms, 10)
        )
        boiler = dict(name="boiler", status_name="working", inventory={"coal": 4})
        self.obs["entities"].append(boiler)
        plan = dict(entities=arms + [q for b in self.ex.smelting.state["banks"] for q in b["producer_rows"]["left"]])
        self.ex.smelting.state["plan"] = plan
        board = dict(world_id="w", catalog_fingerprint="c", blocks={"smelting_district": plan})
        self.ex.planned_bus._board = lambda: board

        def step():
            self.obs["tick"] += 300
            return restart(self.ex, self.obs)

        result = step()
        self.assertTrue(result["district_fuel"])
        self.assertEqual([m["expected_recipe"] for m in result["moves"]], ["copper-plate"] * 2 + ["iron-plate"] * 2)
        self.assertEqual(sum(m["count"] for m in result["moves"]), 32)
        self.assertIsNone(restart(self.ex, self.obs))
        for row, field, value in (
            (board, "world_id", "other"),
            (boiler, "status_name", "no_fuel"),
            (self.obs["entities"][-2], "electric_network_connected", False),
            (self.obs["entities"][2], "status_name", "working"),
        ):
            with patch.dict(row, {field: value}):
                self.assertIsNone(step())

    def test_district_restart_stops_at_paired_feed_capacity(self):
        from factorio_agent.district_restart import _cold

        row = [entity("stone-furnace", x, 0) for x in range(0, 24, 3)]
        bank = dict(resource="copper-ore", producer_rows={"left": row})
        arms = {(x + 0.5, y): 0 for x in range(0, 24, 3) for y in (-1.5, 1.5)}
        live = {
            (i * 3, 0): dict(
                q, unit_number=i + 1, inventory={"copper-ore": 2}, recipe="copper-plate", status_name="no_fuel"
            )
            for i, q in enumerate(row)
        }
        self.assertEqual(len(_cold(bank, live, arms)), 4)
        for x in (0, 3):
            live[x, 0]["status_name"] = "working"
        self.assertEqual(len(_cold(bank, live, arms)), 2)
        for x in (6, 9):
            live[x, 0]["status_name"] = "full_output"
        self.assertEqual(_cold(bank, live, arms), [])

    def test_dry_chests_use_proven_belt_stock_without_drawing_down_power_reserve(self):
        self.obs["inventory"].clear()
        boiler = dict(name="boiler", status_name="no_fuel")
        self.obs["entities"].append(boiler)
        supply = self.ex.bootstrap
        supply._unreserved_stock_observation.return_value = dict(self.obs, entities=[])
        supply.trunk_coal.return_value = 96
        supply.trunk_fuel.return_value = dict(type="take_many", item="coal", count=48)
        self.assertIsNone(recovery.refuel(self.ex, self.obs))
        boiler["status_name"] = "working"
        supply.trunk_coal.return_value = 95
        self.obs["tick"] += 180
        self.assertIsNone(recovery.refuel(self.ex, self.obs))
        supply.trunk_fuel.assert_not_called()
        supply.trunk_coal.return_value = 96
        self.obs["tick"] += 180
        self.assertEqual(recovery.refuel(self.ex, self.obs), supply.trunk_fuel.return_value)
        supply.trunk_fuel.assert_called_once_with(self.obs, "coal", 48)

    @patch.object(recovery, "preflight")
    def test_spill_near_edge_requires_native_overlap(self, check):
        self.ex.game, self.ex.builder = Mock(), Mock()
        pickup = self.ex.builder._recover_ground_items
        pickup.return_value = None
        check.return_value = dict(
            reason="block_protected_entity_obstruction", entity="item-on-ground", position=dict(x=0.5078125, y=0)
        )
        belt = entity("transport-belt", 0, 0)
        self.assertIsNone(recovery._repair_gap(self.ex, self.obs, [belt]))
        pickup.assert_called_once_with(self.obs, belt)
        pickup.return_value = dict(type="take")
        splitter = dict(entity("splitter", 0, 0), direction=4)
        check.return_value["position"] = dict(x=0, y=0.9)
        self.assertIsNone(recovery._repair_gap(self.ex, self.obs, [belt]))
        self.assertEqual(recovery._repair_gap(self.ex, self.obs, [splitter]), pickup.return_value)
        splitter["direction"] = 0
        self.assertIsNone(recovery._repair_gap(self.ex, self.obs, [splitter]))

    @patch("factorio_agent.steam_restore._bus_coal")
    def test_iron_can_use_verified_bus_with_retired_boiler_and_running_bank(self, take):
        self.obs["inventory"].clear()
        self.ex.game = SimpleNamespace(backend="assisted")
        self.ex.bootstrap._unreserved_stock_observation.return_value = dict(self.obs, entities=[])
        self.obs["entities"].extend(
            [
                dict(name="boiler", status_name="no_fuel"),
                dict(name="boiler", status_name="working", inventory={"coal": 5}),
            ]
        )
        board = dict(world_id="other", catalog_fingerprint="c")
        self.ex.planned_bus._board = lambda: board
        take.return_value = dict(type="take_many", count=50, item="coal")
        self.assertIsNone(recovery.refuel(self.ex, self.obs))
        board["world_id"] = "w"
        self.assertEqual(recovery.refuel(self.ex, dict(self.obs, tick=500))["count"], 50)
        self.obs["entities"][-1]["inventory"].clear()
        self.assertIsNone(recovery.refuel(self.ex, dict(self.obs, tick=800)))
        take.assert_called_once()

    @patch.object(recovery, "restore")
    def test_keep_coal_repairs_active_through_both_late_sciences(self, restore):
        for capability in ("production_science", "utility_science"):
            self.assertIsNone(recovery.post_launch_coal(self.ex, self.obs, capability))
            obs = dict(self.obs, launch={"rockets_launched": 5})
            self.assertIs(recovery.post_launch_coal(self.ex, obs, capability), restore.return_value)
            restore.assert_called_with(self.ex, obs, coal_only=True)

    def test_fetch_only_unreserved_chests_with_spare_coal(self):
        self.obs["inventory"]["coal"] = 105
        stocks = [dict(entity("wooden-chest", i + 0.5, 2.5), unit_number=i, inventory={"coal": 100}) for i in (5, 6)]
        self.ex.bootstrap._unreserved_stock_observation.return_value = dict(self.obs, entities=stocks)
        action = recovery.refuel(self.ex, self.obs)
        self.assertEqual((action["type"], action["count"]), ("take_many", 48))
        stocks[0]["inventory"]["coal"] = 95
        self.assertIsNone(recovery.refuel(self.ex, dict(self.obs, tick=500)))


class MineRecovery(unittest.TestCase):
    def setUp(self):
        ident = dict(world_id="w", catalog_fingerprint="c")
        self.belt = dict(entity(recovery.BELT, 1.5, 0.5, 4), mining_resource="iron-ore")
        self.drill = dict(entity(recovery.DRILL, 1.5, 2.5, 0), mining_resource="iron-ore")
        self.plan = dict(
            layout_policy="pcb-paired-mining-v1",
            resource="iron-ore",
            entities=[self.belt, self.drill],
            producer_rows=dict(right=[self.drill]),
            ports=[dict(position=self.belt["position"], direction="output", item="iron-ore", facing=4)],
        )
        self.bank = dict(
            ident,
            ready=True,
            plan=self.plan,
            defense_scope_id="mine",
            native_drill_bindings=[dict(self.drill, unit_number=20)],
        )
        self.obs = dict(world_id="w", tick=5, entities=[dict(self.belt, unit_number=10)])
        self.board = dict(blocks={"iron-ore_mining": self.plan})
        builder = FactoryBuilder.__new__(FactoryBuilder)
        builder.ensure_plan = Mock(return_value=dict(type="build"))
        builder._recover_ground_items = Mock(return_value=dict(type="take"))
        self.coverage = Mock(return_value=None)
        self.ex = SimpleNamespace(
            catalog=SimpleNamespace(fingerprint="c"),
            game=Mock(),
            builder=builder,
            outposts=SimpleNamespace(
                state=dict(ident, banks=[self.bank]), perimeter=SimpleNamespace(ensure_coverage=self.coverage)
            ),
            production_rows=SimpleNamespace(_board=lambda obs: self.board),
        )

    def step(self):
        self.obs["tick"] += 180
        return recovery.restore(self.ex, self.obs)

    @patch.object(recovery, "effective_mining_plan")
    @patch.object(recovery, "preflight", return_value={"ok": True})
    def test_prelaunch_repair_finishes_after_belt_and_respects_defense(self, check, active):
        active.return_value = self.plan
        repair = recovery.restore_collector
        self.assertIsNone(repair(self.ex, self.obs, "nest_sweep"))
        self.assertIsNone(repair(self.ex, dict(self.obs, launch={"rockets_launched": 1}), "research"))
        self.assertEqual(repair(self.ex, self.obs, "research")["type"], "build")
        self.assertIsNone(repair(self.ex, self.obs, "research"))
        self.obs["tick"] += 300
        self.obs["entities"].append(dict(self.drill, unit_number=20))
        self.assertIsNone(repair(self.ex, self.obs, "research"))
        check.assert_called_once()

    @patch.object(recovery, "restore")
    def test_prelaunch_targets_only_damaged_commissioned_mine(self, restore):
        self.bank["plan"]["resource"] = "coal"
        for field in ("pending_extension", "material_supply_id"):
            with patch.dict(self.bank, {field: "busy"}):
                self.assertIsNone(recovery.restore_collector(self.ex, self.obs, "research"))
                self.obs["tick"] += 300
        recovery.restore_collector(self.ex, self.obs, "research")
        restore.assert_called_once_with(self.ex, self.obs, coal_only=True, target=self.bank)

    def test_exhausted_missing_drill_does_not_veto_an_intact_feed(self):
        dry = dict(entity(recovery.DRILL, 5.5, 2.5, 0), mining_resource="iron-ore")
        pole = dict(entity(recovery.POLE, 7.5, 2.5, 0), mining_resource="iron-ore")
        shared = dict(entity(recovery.POLE, 3.5, 2.5, 0), mining_resource="iron-ore")
        strip = [self.belt, self.drill, shared, dry, pole]
        check = dict(reason="block_terrain_or_immovable_obstruction", entity=recovery.DRILL, position=dry["position"])
        query = self.ex.game.query
        for survey in (
            dict(ok=False),
            dict(ok=True, empty=[False]),
            dict(ok=True, empty=[False, False]),
            dict(ok=True, empty=[True, True]),
        ):
            query.return_value = survey
            self.assertIs(recovery._productive_strip(self.ex, self.obs, strip, check), strip)
        query.return_value = dict(ok=True, empty=[False, True])
        self.assertEqual(recovery._productive_strip(self.ex, self.obs, strip, check), strip[:3])

    @patch.object(recovery, "preflight", return_value=dict(ok=True))
    def test_partial_repair_requires_live_collector_and_its_own_defense(self, check):
        self.drill["mining_footprint"] = [[0, 0], [4, 4]]
        pole = dict(entity(recovery.POLE, 3.5, 2.5, 0), mining_resource="iron-ore")
        strip = [self.belt, pole, self.drill]
        self.coverage.return_value = {"status": "blocked"}
        self.assertIsNone(recovery._covered_pair(self.ex, self.obs, self.bank, strip))
        self.ex.builder.ensure_plan.assert_not_called()
        self.coverage.return_value = None
        self.assertEqual(recovery._covered_pair(self.ex, self.obs, self.bank, strip)["type"], "build")
        self.obs["entities"].clear()
        self.assertIsNone(recovery._covered_pair(self.ex, self.obs, self.bank, strip))

    def test_reserve_only_idle_surplus_and_only_for_shortfall(self):
        e = dict(
            name="assembling-machine-2",
            type="assembling-machine",
            unit_number=10,
            position=dict(x=2, y=6),
            recipe="inserter",
            inventory={"iron-plate": 10},
            status_name="working",
        )
        obs = dict(world_id="w", inventory={}, entities=[e])
        wait = dict(reason="waiting for drill-fed iron-plate production", evidence=dict(need=23))
        self.assertIsNone(recovery._reserve_iron(obs, wait))
        e["status_name"] = "full_output"
        self.assertEqual(recovery._reserve_iron(obs, wait)["count"], 7)
        obs["inventory"]["iron-plate"] = 21
        self.assertEqual(recovery._reserve_iron(obs, wait)["count"], 2)
        e["recipe"] = "firearm-magazine"
        self.assertIsNone(recovery._reserve_iron(obs, wait))
        e.update(type="furnace", name="stone-furnace", recipe="steel-plate", inventory={"iron-plate": 5})
        self.assertEqual(recovery._reserve_iron(obs, wait)["count"], 2)
        e["status_name"] = "item_ingredient_shortage"
        self.assertIsNone(recovery._reserve_iron(obs, wait))

    def test_lost_outlet_requires_unbroken_plan_to_live_ore_trunk(self):
        entry = entity(recovery.BELT, 2.5, 0.5, 4)
        trunk = entity(recovery.BELT, 3.5, 0.5, 0)
        self.plan["entities"].append(entry)
        self.bank["consumer_connection"] = dict(
            kind="same-item perpendicular side-load",
            item="iron-ore",
            entry_port=dict(item="iron-ore", direction="input", facing=4, position=entry["position"]),
            target=dict(trunk, unit_number=41),
        )
        district = dict(entities=[trunk])
        self.board["blocks"]["smelting_district"] = district
        receiver = dict(trunk, unit_number=55, belt_inventory={"iron-ore": 1})
        self.obs["entities"] = [receiver]

        def rows():
            return list(recovery.candidates(self.bank, self.board, self.obs, self.ex.catalog))

        self.assertEqual(rows(), [("right", [self.belt, entry, self.drill])])
        for inventory in ({}, {"coal": 1}, {"iron-ore": 1, "copper-ore": 1}):
            receiver["belt_inventory"] = inventory
            self.assertFalse(rows())
        receiver["belt_inventory"] = {"iron-ore": 2}
        receiver["direction"] = 8
        self.assertFalse(rows())
        receiver["direction"] = 0
        self.obs["entities"].append(dict(self.belt, unit_number=14, direction=8))
        self.assertFalse(rows())
        self.obs["entities"].pop()
        district["entities"].clear()
        self.assertFalse(rows())
        district["entities"].append(trunk)
        self.plan["entities"].remove(entry)
        self.assertFalse(rows())

    @patch.object(recovery, "effective_mining_plan")
    @patch.object(recovery, "preflight", return_value=dict(ok=True))
    def test_repair_request_fits_one_drill_reserve_after_collector_recovery(self, check, active):
        other = dict(entity(recovery.DRILL, 5.5, 2.5, 0), mining_resource="iron-ore")
        self.plan["entities"].append(other)
        self.plan["producer_rows"]["right"].append(other)
        self.bank["native_drill_bindings"].append(dict(other, unit_number=21))
        active.return_value = self.plan
        for drill in (self.drill, other):
            self.assertEqual(self.step()["type"], "build")
            self.assertEqual(self.ex.builder.ensure_plan.call_args.args[1]["entities"], [drill])
            self.obs["entities"].append(dict(drill, unit_number=30 + len(self.obs["entities"])))
        self.assertIsNone(self.step())

    @patch.object(recovery, "effective_mining_plan")
    @patch.object(recovery, "preflight", return_value=dict(ok=True))
    def test_copper_requires_its_own_live_published_outlet_and_drills(self, check, active):
        active.return_value = self.plan
        self.plan["resource"] = self.plan["ports"][0]["item"] = "copper-ore"
        self.assertIsNone(self.step())
        self.board["blocks"] = {"copper-ore_mining": self.plan}
        self.assertIsNone(self.step())
        self.belt["mining_resource"] = self.drill["mining_resource"] = "copper-ore"
        self.obs["entities"][0]["belt_inventory"] = {"iron-ore": 1}
        self.assertIsNone(self.step())
        self.obs["entities"][0]["belt_inventory"] = {}
        self.assertEqual(self.step()["type"], "build")
        self.obs["entities"].clear()
        self.assertIsNone(self.step())
        self.coverage.assert_called_once()

    def test_coal_route_requires_exact_receiver_and_continuous_typed_tunnel(self):
        coal = "coal"
        port = dict(self.plan["ports"][0], item=coal)
        first = dict(entity("underground-belt", 2.5, 0.5, 4), belt_to_ground_type="input")
        last = dict(entity("underground-belt", 4.5, 0.5, 4), belt_to_ground_type="output")
        entry = entity(recovery.BELT, 5.5, 0.5, 0)
        target = dict(entity(recovery.BELT, 5.5, -0.5, 4), unit_number=41)
        self.plan["entities"].extend([first, last, entry])
        self.plan["underground_pairs"] = [dict(input=[2.5, 0.5], output=[4.5, 0.5], direction=4, span=2)]
        self.bank["consumer_connection"] = dict(
            kind="same-item perpendicular side-load",
            item=coal,
            target=target,
            entry_port=dict(item=coal, direction="input", position=entry["position"], facing=0),
        )
        self.board["blocks"]["smelting_district"] = dict(entities=[target])

        def joined(**changes):
            live = {(recovery.BELT, recovery.xy(target)): dict(target, **changes)}
            return recovery._district_join(self.bank, self.board, port, live)

        self.assertTrue(joined())
        self.assertFalse(joined(unit_number=77))
        self.assertFalse(joined(belt_inventory={"stone": 2}))
        port["item"] = "copper-ore"
        self.assertFalse(joined())
        join = self.bank["consumer_connection"]
        join["item"] = join["entry_port"]["item"] = "copper-ore"
        self.assertTrue(joined(belt_inventory={"copper-ore": 1}))
        self.assertFalse(joined(belt_inventory={"coal": 1}))
        self.assertFalse(joined(unit_number=77))
        last["belt_to_ground_type"] = "input"
        self.assertFalse(joined())
        last["belt_to_ground_type"] = "output"
        entry["direction"] = 4
        self.assertFalse(joined())

    def test_require_live_output_and_original_published_bank(self):
        self.obs["entities"][0]["direction"] = 8
        self.assertIsNone(self.step())
        self.obs["entities"][0]["direction"] = 4
        self.bank["pending_extension"] = dict(plan=self.plan)
        self.assertIsNone(self.step())
        del self.bank["pending_extension"]
        self.bank["world_id"] = "other"
        self.assertIsNone(self.step())
        self.bank["world_id"] = "w"
        self.board["blocks"].clear()
        self.assertIsNone(self.step())
        self.coverage.assert_not_called()

    @patch.object(recovery, "effective_mining_plan")
    @patch.object(recovery, "preflight", return_value=dict(ok=True))
    def test_retirement_obstruction_defense_and_spill_before_rebuild(self, check, active):
        active.return_value = dict(entities=[self.belt])
        self.assertIsNone(self.step())
        check.assert_not_called()
        active.return_value = self.plan
        check.return_value = dict(ok=False, reason="block_terrain_or_immovable_obstruction")
        self.assertIsNone(self.step())
        self.coverage.assert_not_called()
        check.return_value = dict(ok=True)
        self.coverage.return_value = dict(type="take_full_magazines")
        self.assertEqual(self.step()["type"], "take_full_magazines")
        self.coverage.return_value = None
        check.side_effect = [
            dict(
                ok=False,
                entity="item-on-ground",
                reason="block_protected_entity_obstruction",
                position=dict(self.belt["position"], x=self.belt["position"]["x"] + 0.5078125),
            ),
            dict(ok=True),
        ]
        self.assertEqual(self.step()["type"], "take")
        self.ex.builder.ensure_plan.assert_not_called()
        check.side_effect = None
        self.assertEqual(self.step()["type"], "build")
        self.obs["entities"].append(dict(self.drill, unit_number=31))
        self.assertIsNone(self.step())
