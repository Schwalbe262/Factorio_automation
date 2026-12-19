import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from factorio_agent.steam_restore import restore


class SteamRestore(TestCase):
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
