import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from factorio_agent.steam_restore import restore


class SteamRestore(TestCase):
    def test_solid_fuel_restart_preserves_rocket_feed_and_shares_batch(self):
        from factorio_agent.steam_restore import _solid_restart

        source = dict(
            name="chemical-plant",
            position=dict(x=1, y=1),
            unit_number=1,
            recipe="solid-fuel-from-petroleum-gas",
            output_inventory={"solid-fuel": 49},
        )
        obs = dict(world_id="w", entities=[source], inventory={})
        boiler = dict(position=dict(x=2, y=3), unit_number=2)
        self.assertIsNone(_solid_restart(obs, boiler))
        source["output_inventory"]["solid-fuel"] = 50
        take = _solid_restart(obs, boiler)
        self.assertEqual((take["type"], take["count"], take["unit_number"]), ("take", 40, 1))
        obs["inventory"]["solid-fuel"] = 40
        insert = _solid_restart(obs, boiler)
        self.assertEqual((insert["type"], insert["count"], insert["unit_number"]), ("insert", 10, 2))

    @patch("factorio_agent.power_grid.plan_connection")
    def test_join_loaded_and_buffered_steam_even_when_both_generate(self, plan):
        from types import SimpleNamespace
        from factorio_agent.power_grid import share_steam

        ex = SimpleNamespace(game=Mock(), builder=Mock())

        def pole(x, network):
            return dict(
                name="small-electric-pole", position=dict(x=x, y=0.5), unit_number=network, electric_network_id=network
            )

        hot = dict(name="steam-engine", energy=0, status_name="working", electric_network_id=1)
        idle = dict(hot, electric_network_id=2, fluids={"steam": 200})
        load = dict(name="assembling-machine-2", status_name="low_power", electric_network_id=1)
        obs = dict(tick=1, entities=[hot, idle, load, pole(0.5, 1), pole(12.5, 2)])
        self.assertIsNone(share_steam(ex, obs))
        idle["energy"] = 15000
        plan.return_value = dict(ok=True, entities=[pole(6.5, 3)])
        ex.builder.ensure_plan.return_value = dict(type="build")
        self.assertEqual(share_steam(ex, obs), dict(type="build"))
        plan.assert_called_once_with(ex.game, ex.builder, obs, dict(x=0.5, y=0.5), sources={(12.5, 0.5)})
        obs["tick"] = 100
        idle["electric_network_id"] = 1
        self.assertIsNone(share_steam(ex, obs))

    @patch("factorio_agent.steam_restore.preflight", return_value={"ok": True})
    def test_dry_expansion_restores_contiguous_original_water_feed_after_starter_engines_lost(self, check):
        from factorio_agent.steam_restore import _shared_intake

        def part(name, x, y=0.5):
            return dict(name=name, position=dict(x=x, y=y), direction=0)

        pump = part("offshore-pump", 0.5)
        pipe = part("pipe", 1.5)
        old = part("boiler", 3.5, 0)
        gap = part("pipe", 5.5)
        bank = part("boiler", 7.5, 0)
        self.ex.builder.state = dict(
            world_id="w",
            catalog_fingerprint="c",
            power_verified_once=True,
            power_mode="belt_fed",
            last_tick=9,
            power_plan=dict(entities=[pump, pipe, old]),
        )
        self.ex.builder.ensure_plan.return_value = dict(type="build_many")
        obs = dict(world_id="w", tick=10, entities=[dict(pump, unit_number=1), dict(bank, unit_number=2)])

        def repair():
            return _shared_intake(self.ex, obs, [([gap, bank], {3, 4})], {3, 4}, {(7.5, 0)})

        self.assertEqual(repair(), dict(type="build_many"))
        self.assertEqual(check.call_args.args[-1], [pipe, old, gap])
        check.return_value = dict(ok=False, reason="block_protected_entity_obstruction", entity="assembling-machine-1")
        self.assertIsNone(repair())
        check.return_value = dict(ok=True)
        obs["tick"] = 8
        self.assertIsNone(repair())
        obs["tick"] = 11
        gap["position"]["x"] = 8.5
        self.assertIsNone(repair())
        gap["position"]["x"] = 5.5
        obs["entities"][0]["fluids"] = {"crude-oil": 2}
        self.assertIsNone(repair())

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ex = ex = Mock()
        ex.game.backend = "assisted"
        ex.catalog.fingerprint = "c"
        ex.steam_loss_check = 0
        ex.steam_expansion.path = Path(tmp.name) / "steam-expansion.json"
        self.spec = dict(name="transport-belt", position=dict(x=1.5, y=0.5), direction=4)
        meta = dict(world_id="w", catalog_fingerprint="c")
        block = dict(entities=[self.spec])
        self.state = dict(
            **meta,
            ok=True,
            plan=block,
            samples=[dict(tick=1), dict(tick=1801, ok=True, engines=[dict(unit_number=1), dict(unit_number=2)])],
        )
        ex.steam_expansion._stage_states.return_value = [self.state]
        board = dict(**meta, blocks=dict(steam_expansion_4=block))
        (Path(tmp.name) / "pcb-board.json").write_text(json.dumps(board))
        self.obs = dict(
            world_id="w",
            tick=2000,
            entities=[dict(name="steam-engine", unit_number=n) for n in (1, 2)]
            + [dict(self.spec, name="entity-ghost", unit_number=3)],
        )
        ex.game.query.return_value = dict(ok=True, matched=True)
        ex.builder.ensure_plan.return_value = dict(self.spec, type="build", item="transport-belt")

    @patch("factorio_agent.steam_restore._commissioned", return_value=[([], {1, 2})])
    @patch("factorio_agent.power_grid.reconnect_network", return_value=dict(type="build"))
    def test_dry_expansion_rejoins_live_starter_network_once(self, join, stages):
        from factorio_agent.steam_restore import restart

        ex, obs = self.ex, self.obs
        ex.next_steam_join = 0
        ex.production_rows._board.return_value = dict(world_id="w", catalog_fingerprint="c", blocks={})
        for engine in obs["entities"][:2]:
            engine.update(status_name="no_input_fluid")
        obs["entities"].extend(
            [
                dict(name="steam-engine", unit_number=4, electric_network_id=1, status_name="working"),
                dict(
                    name="boiler", unit_number=5, position=dict(x=2, y=3), status_name="no_fuel", fluids=dict(water=1)
                ),
                dict(
                    name="assembling-machine-1",
                    type="assembling-machine",
                    unit_number=6,
                    electric_network_id=2,
                    status_name="no_power",
                ),
            ]
        )
        self.assertEqual(restart(ex, obs), dict(type="build"))
        self.assertIsNone(restart(ex, obs))
        join.assert_called_once_with(ex.game, ex.builder, obs, "assembling-machine-1", unit=6)

    def test_extended_coal_trunk_stays_on_original_lane(self):
        from factorio_agent.steam_restore import _coal_trunk

        trunk = dict(item="coal", lane=2, head=dict(x=1.5, y=0.5), tail=dict(x=3.5, y=0.5), length=3)
        bus = dict(
            trunks=[trunk],
            entities=[
                self.spec,
                dict(self.spec, position=dict(x=2.5, y=1.5)),
                dict(self.spec, position=dict(x=4.5, y=0.5)),
            ],
        )
        lane = dict(trunk=dict(trunk, length=2, tail=dict(x=2.5, y=0.5)))
        self.assertEqual(_coal_trunk(bus, lane), {(1.5, 0.5): 4})
        trunk["lane"] = 3
        self.assertFalse(_coal_trunk(bus, lane))

    def test_half_lane_requires_four_loads_left_in_one_registered_mine(self):
        from factorio_agent.steam_restore import _half_lane_coal
        from factorio_agent.construction_supply import validate_take_many

        meta = dict(world_id="w", catalog_fingerprint="c")
        belts = [dict(name="transport-belt", position=dict(x=i + 0.5, y=2.5), direction=4) for i in range(63)]
        bank = dict(**meta, ok=True, ready=True, plan=dict(resource="coal", entities=belts))
        self.ex.outposts.state = dict(**meta, banks=[bank])
        self.obs["entities"].extend(
            dict(q, unit_number=10 + i, belt_inventory={"coal": 4}) for i, q in enumerate(belts)
        )
        board = dict(**meta, blocks={"coal_mining_2": dict(entities=belts)})

        def fetch():
            return _half_lane_coal(self.ex, self.obs, board)

        take = fetch()
        validate_take_many(take)
        self.assertEqual((take["count"], len(take["sources"])), (50, 16))
        for change in (
            dict(world_id="other"),
            dict(catalog_fingerprint="bad"),
            dict(ready=False),
            dict(material_supply_id="factory"),
        ):
            self.ex.outposts.state["banks"] = [dict(bank, **change)]
            self.assertIsNone(fetch())
        self.ex.outposts.state["banks"] = [bank]
        last = self.obs["entities"][-1]
        for change in (
            dict(direction=0),
            dict(belt_inventory={"stone": 4, "coal": 4}),
            dict(belt_inventory={"coal": 3}),
        ):
            self.obs["entities"][-1] = dict(last, **change)
            self.assertIsNone(fetch())
        self.obs["entities"][-1] = last
        board["blocks"].clear()
        self.assertIsNone(fetch())

    def test_dry_mine_uses_only_verified_pure_backed_up_bus_coal(self):
        from factorio_agent.steam_restore import restart
        from factorio_agent.construction_supply import validate_take_many

        self.spec.update(name="boiler")
        self.obs.update(inventory={})
        self.obs["entities"].append(
            dict(self.spec, unit_number=7, status_name="no_fuel", inventory={}, fluids={"water": 200})
        )
        belts = [dict(name="transport-belt", position=dict(x=i + 0.5, y=3.5), direction=4) for i in range(13)]
        self.obs["entities"].extend(
            dict(q, unit_number=i + 10, belt_inventory={"coal": 8}) for i, q in enumerate(belts)
        )
        plan = dict(entities=belts)
        self.ex.production_rows._board.return_value = dict(
            world_id="w", catalog_fingerprint="c", blocks={"steam_expansion": self.state["plan"], "bus_lane:coal": plan}
        )
        path = self.ex.steam_expansion.path.parent / "bus-lane-coal.json"
        lane = dict(world_id="w", catalog_fingerprint="c", phase="verified", item="coal", ok=True, plan=plan)
        self.ex.bootstrap.ensure_item.return_value = dict(type="mine")
        path.write_text(json.dumps(dict(lane, world_id="other")))
        self.assertIsNone(restart(self.ex, self.obs))
        path.write_text(json.dumps(lane))
        action = restart(self.ex, self.obs)
        validate_take_many(action)
        self.assertEqual(action["count"], 50)
        for change in (
            dict(direction=8),
            dict(belt_inventory={"coal": 7}),
            dict(belt_inventory={"coal": 4, "stone": 4}),
        ):
            last = self.obs["entities"][-1]
            self.obs["entities"][-1] = dict(last, **change)
            self.assertIsNone(restart(self.ex, self.obs))
            self.obs["entities"][-1] = last

    @patch("factorio_agent.steam_restore.preflight", return_value=dict(ok=True))
    def test_reconnect_only_witnessed_water_between_proven_idle_engines(self, check):
        from factorio_agent.steam_restore import restart

        self.spec.update(name="boiler")
        self.obs["entities"][:2] = [dict(e, status_name="no_input_fluid") for e in self.obs["entities"][:2]]
        self.obs["entities"].append(dict(self.spec, unit_number=7, fluids={"water": 0}))
        pipes = [dict(name="pipe", position=dict(x=x + 0.5, y=y + 0.5)) for x, y in [(0, 1), (0, 2), (0, 3), (1, 3)]]
        self.state["plan"]["entities"].extend(pipes)
        self.ex.production_rows._board.return_value = dict(
            world_id="w", catalog_fingerprint="c", blocks={"steam_expansion": self.state["plan"]}
        )
        self.ex.builder.ensure_plan.return_value = dict(pipes[1], type="build")
        wet = dict(pipes[0], unit_number=8, fluids={"water": 100})
        other = dict(pipes[-1], unit_number=9, fluids={"water": 0})
        self.obs["entities"].append(wet)
        self.assertIsNone(restart(self.ex, self.obs))
        self.obs["entities"].append(other)
        self.assertEqual(restart(self.ex, self.obs)["position"], pipes[1]["position"])
        self.assertEqual(check.call_args.args[-1], [pipes[1]])
        self.ex.game.query.return_value = dict(ok=True, matched=False)
        self.assertIsNone(restart(self.ex, self.obs))
        self.ex.game.query.return_value = dict(ok=True, matched=True)
        check.return_value = dict(ok=True, clear_obstacles=[1])
        self.assertIsNone(restart(self.ex, self.obs))
        check.return_value = dict(ok=True)
        other["fluids"] = {"steam": 0}
        self.assertIsNone(restart(self.ex, self.obs))
        other["fluids"] = {"water": 0}
        wet["fluids"] = {"water": 0}
        self.assertIsNone(restart(self.ex, self.obs))
        wet["fluids"] = {"water": 100}
        self.obs["entities"][0]["status_name"] = "working"
        self.assertIsNone(restart(self.ex, self.obs))

    def test_rebuilt_steam_pair_shares_only_paid_running_branch_overflow(self):
        from factorio_agent.construction_supply import validate_take_many
        from factorio_agent.steam_restore import restart

        def plant(x, unit):
            return [
                dict(
                    name="boiler",
                    position=dict(x=x, y=0),
                    unit_number=unit,
                    inventory={},
                    fluids={"water": 200},
                    status_name="no_fuel",
                ),
                *[
                    dict(name="steam-engine", position=dict(x=x, y=i * 5), unit_number=unit + i, status_name="working")
                    for i in (1, 2)
                ],
            ]

        dry = plant(1, 5)
        source = plant(10, 10)
        source[0].update(inventory={"coal": 5}, status_name="full_output")
        belts = [
            dict(self.spec, position=dict(x=i + 0.5, y=20.5), belt_inventory={"coal": 4}, unit_number=100 + i)
            for i in range(63)
        ]
        plans = [dict(entities=dry), dict(entities=source + belts)]
        self.ex.steam_expansion._stage_states.return_value = [dict(self.state, plan=p) for p in plans]
        self.ex.production_rows._board.return_value = dict(
            world_id="w", catalog_fingerprint="c", blocks=dict(steam_expansion=plans[0], steam_expansion_2=plans[1])
        )
        self.ex.bootstrap.ensure_item.return_value = dict(type="mine")
        self.obs.update(inventory={}, entities=dry + source + belts)

        def step():
            return restart(self.ex, self.obs)

        batch = step()
        validate_take_many(batch)
        self.assertEqual(batch["count"], 50)
        belts[-1]["belt_inventory"] = {"coal": 4, "iron-ore": 4}
        self.assertIsNone(step())
        self.ex.bootstrap.ensure_item.return_value = dict(type="take_many", item="coal", count=12)
        self.assertEqual(step()["count"], 12)
        belts[-2]["belt_inventory"] = {"coal": 8}
        batch = step()
        validate_take_many(batch)
        self.assertEqual(batch["count"], 50)
        self.ex.bootstrap.ensure_item.return_value = dict(type="mine")
        belts[-1]["belt_inventory"] = {"coal": 4}
        source[1]["status_name"] = "no_input_fluid"
        self.assertIsNone(step())
        self.obs["inventory"]["coal"] = 50
        self.assertEqual(step()["unit_number"], 5)
        self.obs["entities"].remove(dry[-1])
        self.assertIsNone(step())

    def test_restart_precedes_powered_ammo_wait_only_for_proven_wet_stage(self):
        from factorio_agent.steam_restore import restart

        self.spec.update(name="boiler")
        boiler = dict(self.spec, unit_number=7, status_name="no_fuel", inventory={}, fluids={"water": 200})
        self.obs.update(inventory={"coal": 4})
        self.obs["entities"].append(boiler)
        self.ex.production_rows._board.return_value = dict(
            world_id="w", catalog_fingerprint="c", blocks={"steam_expansion_4": self.state["plan"]}
        )
        self.ex.bootstrap.ensure_item.return_value = dict(type="take", item="coal", count=46)
        self.assertEqual(restart(self.ex, self.obs)["count"], 46)
        self.obs["inventory"]["coal"] = 50
        action = restart(self.ex, self.obs)
        self.assertEqual((action["unit_number"], action["count"], action["inventory"]), (7, 50, "fuel"))
        boiler["fluids"].clear()
        self.assertIsNone(restart(self.ex, self.obs))
        boiler["fluids"]["water"] = 100
        self.obs["entities"].pop(0)
        self.assertIsNone(restart(self.ex, self.obs))

    @patch("factorio_agent.steam_restore.preflight", return_value=dict(ok=True))
    def test_paid_replacement_of_matching_ghost(self, check):
        action = restore(self.ex, self.obs)
        self.assertEqual((action["steam_ghost"], action["world_id"], action["item"]), (3, "w", "transport-belt"))
        self.assertEqual(check.call_args.kwargs["ignored_units"], [3])
        self.assertIsNone(restore(self.ex, self.obs))

    @patch("factorio_agent.steam_restore.preflight", return_value=dict(ok=False))
    def test_mismatch_and_ore_never_build(self, check):
        self.ex.game.query.return_value = dict(matched=False)
        self.assertIsNone(restore(self.ex, self.obs))
        check.assert_not_called()
        self.obs["tick"] += 300
        self.ex.game.query.return_value = dict(matched=True)
        self.assertIsNone(restore(self.ex, self.obs))
        check.assert_called_once()
        self.ex.builder.ensure_plan.assert_not_called()

    def publish(self):
        path = self.ex.steam_expansion.path.parent / "pcb-board.json"
        board = json.loads(path.read_text())
        board["blocks"]["steam_expansion_4"] = self.state["plan"]
        path.write_text(json.dumps(board))

    @patch("factorio_agent.steam_restore.preflight", return_value=dict(ok=True))
    def test_lost_pair_requires_both_engine_sites_and_native_witness(self, check):
        engines = [dict(name="steam-engine", position=dict(x=x, y=8.5), direction=8) for x in (3.5, 9.5)]
        self.state["plan"]["entities"].extend(engines)
        self.publish()
        self.obs["entities"] = self.obs["entities"][2:] + [
            dict(e, name="entity-ghost", unit_number=10 + i, direction=0) for i, e in enumerate(engines)
        ]
        self.assertEqual(restore(self.ex, self.obs)["steam_ghost"], 3)
        self.ex.game.query.return_value = dict(matched=False)
        self.obs["tick"] += 400
        self.assertIsNone(restore(self.ex, self.obs))
        self.obs["entities"].pop()
        self.obs["tick"] += 400
        self.ex.game.query.reset_mock()
        self.assertIsNone(restore(self.ex, self.obs))
        self.ex.game.query.assert_not_called()

    @patch("factorio_agent.steam_restore.preflight", return_value=dict(ok=True))
    def test_underground_requires_matching_role(self, check):
        self.spec.update(name="underground-belt", belt_to_ground_type="output")
        self.publish()
        self.ex.builder.ensure_plan.return_value = dict(self.spec, type="build", belt_to_ground_type="input")
        self.assertIsNone(restore(self.ex, self.obs))
        self.obs["tick"] += 400
        self.ex.builder.ensure_plan.return_value = dict(self.spec, type="build")
        self.assertEqual(restore(self.ex, self.obs)["belt_to_ground_type"], "output")

    @patch("factorio_agent.steam_restore.preflight", return_value=dict(ok=True))
    def test_rotated_plan_can_rebuild_directionless_pole(self, check):
        self.spec.update(name="small-electric-pole", direction=8)
        self.publish()
        self.obs["entities"][-1]["direction"] = 0
        self.ex.builder.ensure_plan.return_value = dict(self.spec, type="build", direction=0)
        self.assertEqual(restore(self.ex, self.obs)["steam_ghost"], 3)
        self.assertEqual(self.spec["direction"], 8)

    def test_refuse_rollback_changed_plan_or_lost_pair(self):
        self.obs["tick"] = 1800
        self.assertIsNone(restore(self.ex, self.obs))
        self.obs["tick"] = 2200
        self.spec["direction"] = 12
        self.assertIsNone(restore(self.ex, self.obs))
        self.spec["direction"] = 4
        self.obs["tick"] = 2600
        self.obs["entities"].pop(0)
        self.assertIsNone(restore(self.ex, self.obs))
        self.ex.game.query.assert_not_called()
