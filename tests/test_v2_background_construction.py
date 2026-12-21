import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest

from factorio_agent.jobs import Request, StarterExecutors


class BackgroundConstructionTests(unittest.TestCase):
    def test_launch_material_row_has_a_bounded_turn(self):
        from factorio_agent.handlers.bus_and_industry import produce_step

        ex = self.executor()
        ex.production_rows = Mock()
        ex.production_rows.step.return_value = {"type": "build"}
        with patch("factorio_agent.handlers.bus_and_industry.shared_upkeep", return_value=({"type": "repair"}, None)):
            self.assertEqual(produce_step(ex, {"tick": 500}, {"item": "pipe"})["type"], "repair")
            self.assertEqual(produce_step(ex, {"tick": 500}, {"item": "electric-engine-unit"})["type"], "build")
            self.assertEqual(produce_step(ex, {"tick": 501}, {"item": "processing-unit"})["type"], "repair")

    def test_steel_and_steam_share_the_same_turn(self):
        from factorio_agent.handlers.bus_and_industry import steel_capacity_step
        from factorio_agent.handlers.mining import steam_expansion_step

        ex = self.executor()
        ex._steel_capacity = Mock()
        ex._steel_capacity.return_value.step.return_value = {"type": "build"}
        obs = {"tick": 500}
        self.assertEqual(steel_capacity_step(ex, obs, {"rate_per_minute": 45})["type"], "build")
        with patch("factorio_agent.handlers.mining.shared_upkeep", return_value=({"type": "repair"}, None)):
            self.assertEqual(steam_expansion_step(ex, obs, {"stage": 2})["type"], "repair")

    def test_steam_growth_gets_one_turn_between_quiet_repairs(self):
        from factorio_agent.handlers.mining import steam_expansion_step

        ex = self.executor()
        ex._steam_stage = Mock()
        ex._steam_stage.return_value.step.return_value = {"type": "build"}
        with patch("factorio_agent.handlers.mining.shared_upkeep", return_value=({"type": "repair"}, None)):
            for tick, expected in ((500, "build"), (501, "repair"), (680, "build")):
                result = steam_expansion_step(ex, {"tick": tick}, {"stage": 2})
                self.assertEqual(result["type"], expected)
        self.assertEqual(ex.builder._sync.call_count, 2)

    def test_only_an_existing_pole_can_end_a_bridge_in_a_reserved_block(self):
        from factorio_agent import power_grid as grid

        def survey(script):
            payload = json.JSONDecoder().raw_decode(script.split("helpers.json_to_table(", 1)[1])[0]
            return dict(ok=True, clear=list(range(1, len(json.loads(payload)["points"]) + 1)))

        game, builder = Mock(), Mock()
        game.query.side_effect = survey
        builder._occupied_by_plan.return_value = set()
        first = dict(name="small-electric-pole", position=dict(x=0.5, y=0.5), unit_number=1)
        last = dict(first, position=dict(x=4.5, y=0.5), unit_number=2)
        obs = dict(world_id="w", entities=[first])

        def route():
            return grid._connect_on_grid(game, builder, obs, last["position"], [], [first], [first], 4)

        with (
            patch.object(grid, "mining_reservations", return_value=[]),
            patch.object(grid, "_plan_zone_costs", return_value=[]),
            patch.object(grid, "_foreign_block_points", return_value={(4.5, 0.5)}),
        ):
            self.assertEqual(route()["reason"], "power_target_footprint_obstructed")
            obs["entities"].append(last)
            self.assertTrue(route()["ok"])
            game.query.side_effect = lambda script: dict(ok=True, clear=[])
            self.assertEqual(route()["reason"], "power_target_footprint_obstructed")

    def test_power_bridge_reconnects_only_unpowered_radar_networks(self):
        from factorio_agent.power_grid import reconnect_radars

        def pole(x, network):
            return dict(name="small-electric-pole", position=dict(x=x, y=1), electric_network_id=network)

        radar = dict(name="radar", status_name="no_power", electric_network_id=2)
        engine = dict(name="steam-engine", status_name="working", electric_network_id=1)
        obs = dict(entities=[engine, pole(1, 1), pole(11, 2), radar])
        builder = Mock()
        builder.ensure_plan.return_value = {"type": "build"}
        with patch("factorio_agent.power_grid.plan_connection") as route:
            route.return_value = dict(ok=True, entities=[pole(6, 1), pole(11, 2)])
            self.assertEqual(reconnect_radars(None, builder, obs), {"type": "build"})
            radar["electric_network_id"] = 1
            self.assertIsNone(reconnect_radars(None, builder, obs))
            route.assert_called_once_with(None, builder, obs, {"x": 11, "y": 1})

    def test_disconnected_labs_can_reconnect_while_radars_are_powered(self):
        from factorio_agent.power_grid import reconnect_network

        poles = [
            dict(name="small-electric-pole", position=dict(x=x, y=1), electric_network_id=n)
            for x, n in ((1, 1), (11, 2), (15, 2), (19, 2))
        ]
        lab = dict(name="lab", status_name="no_power", electric_network_id=2)
        engine = dict(name="steam-engine", status_name="working", electric_network_id=1)
        radar = dict(name="radar", status_name="working", electric_network_id=1)
        obs = dict(entities=[engine, radar, lab, *poles])
        builder = Mock()
        builder.ensure_plan.return_value = dict(type="build")
        with patch("factorio_agent.power_grid.plan_connection") as route:
            route.side_effect = [
                dict(ok=False),
                dict(ok=False),
                dict(ok=True, entities=[dict(poles[0], position=dict(x=7, y=1))]),
            ]
            lab["unit_number"] = 7
            self.assertIsNone(reconnect_network(None, builder, obs, "lab", unit=8))
            route.assert_not_called()
            self.assertEqual(reconnect_network(None, builder, obs, "lab"), dict(type="build"))
            self.assertEqual(route.call_count, 3)
            lab["electric_network_id"] = 1
            self.assertIsNone(reconnect_network(None, builder, obs, "lab"))
            builder.ensure_plan.assert_called_once()

    def executor(self):
        ex = StarterExecutors.__new__(StarterExecutors)
        ex.builder = SimpleNamespace(_sync=Mock())
        ex.normal_research = SimpleNamespace(catalog=SimpleNamespace(technologies={}))
        ex.bastion_maintenance = SimpleNamespace(step=Mock(return_value=None))
        ex.perimeter = SimpleNamespace(step=Mock(return_value={"status": "succeeded"}))
        ex.hardening = SimpleNamespace(upkeep=Mock(return_value=None))
        ex.defense_repairs = SimpleNamespace(next_action=Mock(return_value=None))
        ex.construction_mall = SimpleNamespace(
            pending_items=(),
            has_stock_cell=lambda p: p == "transport-belt",
            step=Mock(return_value={"type": "build_many", "reason": "new capped cell"}),
        )
        ex.radar_coverage = SimpleNamespace(
            state={"phase": "build"},
            upkeep=Mock(return_value={"type": "build_many", "reason": "native radar coverage"}),
        )
        ex.mall_auto_enabled = True
        ex.radar_auto_enabled = True
        return ex

    def test_original_intake_rebuilt_only_after_verified_power_in_this_world(self):
        ex = self.executor()
        ex.catalog = SimpleNamespace(fingerprint="cat")
        pump = dict(name="offshore-pump", position=dict(x=1.5, y=2.5), direction=8)
        ex.builder.state = dict(
            world_id="w",
            catalog_fingerprint="cat",
            power_verified_once=True,
            power_plan=dict(entities=[pump, dict(name="boiler", position=dict(x=1, y=4))]),
        )
        ex.builder.ensure_plan = Mock(return_value={"type": "build"})
        jobs = [dict(capability="power", status="succeeded")]
        obs = dict(world_id="w", entities=[])
        self.assertIsNone(ex._restore_steam(obs, []))
        self.assertIsNone(ex._restore_steam(dict(obs, world_id="other"), jobs))
        self.assertIsNone(ex._restore_steam(dict(obs, entities=[pump]), jobs))
        ex.builder.state["power_verified_once"] = False
        self.assertIsNone(ex._restore_steam(obs, jobs))
        ex.builder.state["power_verified_once"] = True
        self.assertEqual(ex._restore_steam(obs, jobs), {"type": "build"})
        ex.builder.ensure_plan.assert_called_once_with(obs, dict(ok=True, entities=[pump]))

    def test_only_missing_commissioned_steam_on_an_unchanged_board_is_rebuilt(self):
        ex = self.executor()
        ex.catalog = SimpleNamespace(fingerprint="cat")
        ex.builder.ensure_plan = Mock(return_value={"type": "build_many"})
        boiler = dict(name="boiler", position=dict(x=1, y=1))
        pole = dict(name="small-electric-pole", position=dict(x=2, y=2))
        pipe = dict(name="pipe", position=dict(x=3, y=3))
        obs = dict(world_id="w", entities=[pipe])
        job = dict(capability="steam_expansion", parameters={}, status="running")
        plan = dict(entities=[boiler, pipe, pole])
        identity = dict(world_id="w", catalog_fingerprint="cat")
        with TemporaryDirectory() as folder:
            plant = SimpleNamespace(
                path=Path(folder) / "steam.json",
                block="steam",
                state=dict(**identity, coal_source="trunk_tap", plan=plan),
            )
            ex._steam_stage = Mock(return_value=plant)
            board = Path(folder) / "pcb-board.json"
            board.write_text(json.dumps(dict(**identity, blocks=dict(steam=plan))))
            self.assertIsNone(ex._restore_steam(obs, [job]))
            job["status"] = "succeeded"
            self.assertEqual(ex._restore_steam(obs, [job]), {"type": "build_many"})
            ex.builder.ensure_plan.assert_called_once_with(obs, dict(ok=True, entities=[pole, boiler]))
            board.write_text(json.dumps(dict(**identity, blocks={})))
            self.assertIsNone(ex._restore_steam(obs, [job]))

    def test_district_repairs_only_built_slots_of_current_world(self):
        ex = self.executor()
        ex.catalog = SimpleNamespace(fingerprint="cat")
        ex.builder.ensure_plan = Mock(return_value={"type": "build"})
        belt = dict(name="transport-belt", position=dict(x=2, y=3))
        plan = dict(ok=True, clearance_world_id="w", entities=[belt], growth_entities=[{}])
        board = dict(world_id="w", catalog_fingerprint="cat", blocks=dict(smelting_district=plan))
        jobs = [dict(capability="smelting_district", status="succeeded")]
        with TemporaryDirectory() as folder:
            ex.game = SimpleNamespace(cfg=SimpleNamespace(runtime_dir=folder))
            (Path(folder) / "pcb-board.json").write_text(json.dumps(board))
            self.assertIsNone(ex._restore_district(dict(world_id="other"), jobs))
            obs = dict(world_id="w", entities=[])
            self.assertEqual(ex._restore_district(obs, jobs), {"type": "build"})
            ex.builder.ensure_plan.assert_called_once_with(obs, dict(ok=True, entities=[belt]))

    def test_steel_lane_repair_skips_pending_tap_and_unfinished_lane(self):
        from factorio_agent.planned_tap import STATE_FILE

        ex = self.executor()
        ex.catalog = SimpleNamespace(fingerprint="cat")
        ex.builder.ensure_plan = Mock(return_value={"type": "build"})
        belts = [dict(name="transport-belt", position=dict(x=2, y=i)) for i in (1, 2)]
        plan = dict(ok=True, clearance_world_id="w", entities=belts)
        board = dict(world_id="w", catalog_fingerprint="cat", blocks={"bus_lane:steel-plate": plan})
        jobs = [
            dict(capability="smelting_district", status="succeeded"),
            dict(capability="bus_lane", status="running", parameters=dict(item="steel-plate")),
        ]
        with TemporaryDirectory() as folder:
            ex.game = SimpleNamespace(cfg=SimpleNamespace(runtime_dir=folder))
            (Path(folder) / "pcb-board.json").write_text(json.dumps(board))
            tap = dict(
                remove=[belts[0]["position"]],
                splitter=dict(name="splitter", position=dict(x=2.5, y=1), direction=8),
                built=False,
            )
            (Path(folder) / STATE_FILE).write_text(json.dumps(dict(world_id="w", taps=[tap])))
            obs = dict(world_id="w", entities=[])
            self.assertIsNone(ex._restore_district(obs, jobs))
            jobs[1]["status"] = "succeeded"
            self.assertEqual(ex._restore_district(obs, jobs), {"type": "build"})
            ex.builder.ensure_plan.assert_called_once_with(obs, dict(ok=True, entities=belts[1:]))

    def test_green_repair_respects_released_tiles_and_restores_machine_recipe(self):
        ex = self.executor()
        ex.catalog = SimpleNamespace(fingerprint="cat")
        ex.builder.ensure_plan = Mock(return_value={"type": "build"})
        belt = dict(name="transport-belt", position=dict(x=2, y=3))
        machine = dict(name="assembling-machine-1", position=dict(x=4, y=5), recipe="logistic-science-pack")
        plan = dict(ok=True, clearance_world_id="w", entities=[belt, machine])
        identity = dict(world_id="w", catalog_fingerprint="cat")
        board = dict(**identity, blocks=dict(logistic_science=plan))
        ex.green = SimpleNamespace(state=dict(**identity, phase="verified", published=True, plan=plan))
        jobs = [dict(capability=c, status="succeeded") for c in ("smelting_district", "logistic_science")]
        with (
            TemporaryDirectory() as folder,
            patch("factorio_agent.planned_tap.released_tiles", return_value={(2, 3): {}}) as released,
        ):
            ex.game = SimpleNamespace(cfg=SimpleNamespace(runtime_dir=folder))
            (Path(folder) / "pcb-board.json").write_text(json.dumps(board))
            obs = dict(world_id="w", entities=[])
            self.assertEqual(ex._restore_district(obs, jobs), {"type": "build"})
            released.assert_called_once_with(Path(folder), "w", include_pending=True)
            ex.builder.ensure_plan.assert_called_once_with(obs, dict(ok=True, entities=[machine]))
            obs["entities"] = [dict(machine, recipe=None)]
            self.assertTrue(ex._restore_district(obs, jobs))
            obs["entities"] = [dict(machine, recipe="other")]
            self.assertIsNone(ex._restore_district(obs, jobs))
            obs["entities"] = []
            ex.green.state["plan"] = {}
            self.assertIsNone(ex._restore_district(obs, jobs))

    def test_requested_restock_family_starts_with_underground_belts(self):
        ex = self.executor()
        self.assertEqual(ex._mall_queue_upkeep({"tick": 100})["type"], "build_many")
        ex.construction_mall.step.assert_called_once_with({"tick": 100}, {"product": "underground-belt"})

    def test_incomplete_cell_precedes_a_new_radar_board_snapshot(self):
        ex = self.executor()
        ex.construction_mall.pending_items = ("inserter",)
        self.assertEqual(ex._continue_background_construction({"tick": 100}, "chemical_science")["type"], "build_many")
        ex.construction_mall.step.assert_called_once_with({"tick": 100}, {"product": "inserter"})
        ex.radar_coverage.upkeep.assert_not_called()

    def test_active_radar_wait_still_holds_construction_during_poll_cooldown(self):
        ex = self.executor()
        ex.radar_retry_tick = 200
        ex.radar_diagnostic = {"status": "waiting", "reason": "waiting for native scan"}
        self.assertEqual(ex._continue_background_construction({"tick": 100}, "chemical_science"), ex.radar_diagnostic)
        ex.construction_mall.step.assert_not_called()
        ex.radar_coverage.upkeep.assert_not_called()

    def test_finished_radar_extension_does_not_block_smelting_on_next_site(self):
        ex = self.executor()
        radar = ex.radar_coverage
        radar.state["phase"] = "build"
        reason = "radar_coverage_remaining_factory_chunks_need_more_safe_service_sites"

        def finish(obs):
            radar.state["phase"] = "verified"
            return {"status": "blocked", "reason": reason}

        radar.upkeep.side_effect = finish
        self.assertIsNone(ex._continue_background_construction({"tick": 100}, "smelting_capacity"))
        self.assertEqual(ex.radar_diagnostic["reason"], reason)

    def test_power_recovery_is_not_deadlocked_behind_a_radar_wait(self):
        ex = self.executor()
        self.assertIsNone(ex._continue_background_construction({"tick": 100}, "power"))
        ex.radar_coverage.upkeep.assert_not_called()

    def test_completed_batch_releases_mall_even_when_radar_proof_is_pending(self):
        for status, reason in (
            ("blocked", "radar_coverage_awaiting_native_visibility"),
            ("waiting", "radar_coverage_next_batch_required"),
        ):
            ex = self.executor()
            radar = ex.radar_coverage
            radar.state["phase"] = "build"

            def finish(obs):
                radar.state["phase"] = "verified"
                return dict(status=status, reason=reason)

            radar.upkeep.side_effect = finish
            self.assertIsNone(ex._radar_upkeep({"tick": 100}, active_only=True))
            self.assertEqual(ex.radar_diagnostic["reason"], reason)

    def test_verified_radar_rechecks_growth_without_holding_work_for_power(self):
        ex = self.executor()
        radar = ex.radar_coverage
        radar.state["phase"] = "verified"
        radar.upkeep.return_value = {"status": "blocked", "reason": "insufficient power"}
        for tick in (100, 101):
            self.assertIsNone(ex._continue_background_construction({"tick": tick}, "chemical_science"))
        radar.upkeep.assert_called_once()

        def expand(obs):
            radar.state["phase"] = "build"
            return {"type": "build_many"}

        radar.upkeep.side_effect = expand
        self.assertEqual(ex._continue_background_construction({"tick": 2000}, "chemical_science")["type"], "build_many")

    def test_watch_builds_radar_before_starting_an_unrelated_mall_cell(self):
        ex = self.executor()
        with patch("factorio_agent.upgrades.next_upgrade", return_value=None):
            result = ex.step("defense_watch", {"tick": 100})
        self.assertEqual(result["reason"], "native radar coverage")
        ex.construction_mall.step.assert_not_called()

    def test_watch_keeps_defenses_while_waiting_without_changing_radar_foreign_board(self):
        ex = self.executor()
        ex.radar_coverage.upkeep.return_value = {"status": "waiting", "reason": "normal radar material wait"}
        with patch("factorio_agent.upgrades.next_upgrade", return_value=None):
            result = ex.step("defense_watch", {"tick": 100})
        self.assertEqual(result["status"], "waiting")
        self.assertEqual(result["evidence"]["radar_coverage"]["reason"], "normal radar material wait")
        ex.perimeter.step.assert_called_once()
        ex.construction_mall.step.assert_not_called()

    def test_radar_contract_does_not_accept_coordinates_or_visibility_overrides(self):
        Request("radars", "world", 100, "radar_coverage").validate()
        with self.assertRaises(ValueError):
            Request("radars", "world", 100, "radar_coverage", {"force_visible": True}).validate()

    def test_radar_replan_arms_low_full_magazine_posts_before_second_guard_planning(self):
        ex = self.executor()
        ex.radar_coverage.state = {"phase": "verified"}
        ex.radar_coverage.step = Mock()
        ex.perimeter.upkeep = Mock(return_value={"type": "insert", "item": "firearm-magazine", "count": 6})
        self.assertEqual(ex.step("radar_coverage", {"tick": 100})["count"], 6)
        ex.radar_coverage.step.assert_not_called()
