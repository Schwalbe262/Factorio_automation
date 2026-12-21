import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch
from factorio_agent.magazine_logistics import RETIRE, YELLOW, RED, bus_step


class NetworkTests(unittest.TestCase):
    def test_long_steel_run_favours_clear_branch_toward_magazine_row(self):
        from factorio_agent import production_site as ps
        from factorio_agent.production_sources import ROUTE_TAP_SITES

        def site(y, facing):
            return dict(port=dict(position=dict(x=0.5, y=y), facing=facing))

        board = dict(blocks={"plant": dict(reserved_area=[[1, 10], [4, 14]])})
        port = dict(position=dict(x=20.5, y=12.5))
        crowded = [site(12.5, 4)] * ROUTE_TAP_SITES
        clear = site(14.5, 4)
        with patch.object(ps, "route_tap_sites", return_value=crowded + [site(12.5, 12), site(23.5, 4), clear]):
            ranked = ps._steel_sites({}, board, {}, port, "branch")
        self.assertEqual(len(ranked), ROUTE_TAP_SITES)
        self.assertIs(ranked[0], clear)

    def test_interrupted_search_advances_without_repeating_first_site(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from factorio_agent import remedy

        with TemporaryDirectory() as tmp, patch("factorio_agent.production_sources.resolve", return_value={}):
            rows = Mock(root=Path(tmp))
            rows._board.return_value = {"shared_main_bus": {"frame": True}}
            rows.state.side_effect = lambda key: {} if key == RED["item"] else {"phase": "verified"}
            obs = dict(world_id="w", tick=100, enabled_recipes={RED["item"]: True})
            rows.step.side_effect = TimeoutError
            with self.assertRaises(TimeoutError):
                bus_step(NS(production_rows=rows, builder=Mock()), obs, commissioning=True)
            obs["tick"] += 100
            rows.step.side_effect = lambda *_: dict(type="build", index=remedy.option("ammo_layout_index"))
            action = bus_step(NS(production_rows=rows, builder=Mock()), obs, commissioning=True)
            self.assertEqual(action["index"], 1)

    def test_magazine_sites_follow_rotated_feeder_and_keep_district_slots(self):
        from factorio_agent import production_site as ps

        view = Mock()
        view.bus.half = 10
        view.bus.local_tile.side_effect = [(41, -11), (23, 10), (35, -10)]
        feed = dict(kind="board_port", source=dict(position=dict(x=-0.5, y=3.5)))
        with (
            patch.object(ps.planned_tap, "published", return_value={"world_id": "w"}),
            patch.object(ps.planned_tap, "BusView", return_value=view),
            patch.object(ps, "resolve", return_value=feed),
            patch.object(ps, "_nearby_blocks", return_value=["a", "b"]) as nearby,
        ):
            for side, sign, anchor in [("left", -1, 41), ("right", 1, 23)]:
                sites = ps._magazine_blocks(Mock(), {"world_id": "w"}, {}, "red", (12, 12))
                self.assertEqual(nearby.call_args.args[5:], (side, sign, anchor, False))
                self.assertEqual(ps._ammo_stride(RED["item"]), len(sites) + ps.CANDIDATES)
                view.bus.local_tile.assert_called_with(-1, 3)
            self.assertEqual(ps._magazine_blocks(Mock(), {"world_id": "w"}, {}, "red", (12, 12)), [])
            self.assertEqual(ps._ammo_stride(YELLOW["item"]), ps.CANDIDATES)

    def test_new_executor_continues_failed_ammo_site_after_cooldown(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from factorio_agent import remedy

        with TemporaryDirectory() as tmp, patch("factorio_agent.production_sources.resolve", return_value={}):
            rows = Mock(root=Path(tmp))
            rows._board.return_value = {"shared_main_bus": {"frame": True}}
            rows.state.side_effect = lambda key: {} if key == RED["item"] else {"phase": "verified"}
            obs = dict(world_id="w", tick=100, enabled_recipes={RED["item"]: True})
            attempts = []

            def fail(obs, params):
                attempts.append(remedy.option("ammo_layout_index"))
                return dict(status="blocked", next_ammo_layout=3)

            rows.step.side_effect = fail
            for tick, world in [(100, "w"), (300, "w"), (1900, "w"), (2000, "other")]:
                obs.update(tick=tick, world_id=world)
                bus_step(NS(production_rows=rows, builder=Mock()), obs, commissioning=True)
            self.assertEqual(attempts, [0, 3, 0])

    def test_probe_advances_through_sites_then_layouts_then_wraps(self):
        from factorio_agent import production_site as ps, remedy

        options = [dict(id=str(i), candidate=dict(i=i)) for i in range(2)]
        choice = dict(index=0)
        cursor = 0
        seen = []
        with (
            patch.object(ps, "_choose", return_value=(options, choice)),
            patch.object(ps, "_candidate_design", side_effect=lambda d, c: c),
            patch.object(ps, "_place_one") as place,
        ):
            for more in (True, False, False):
                place.return_value = dict(ok=False, reason="no_route", more_ammo_sites=more)
                with remedy.applied({"ammo_layout_index": cursor}):
                    result = ps.place_line(None, None, {}, None, Mock(), {}, {"candidates": options}, owner="ammo")
                seen.append((place.call_args.args[-1]["i"], cursor % ps.CANDIDATES))
                cursor = result["next_ammo_layout"]
            self.assertEqual(seen, [(0, 0), (0, 1), (1, 0)])
            self.assertEqual(cursor, 0)
            self.assertEqual(place.call_count, 3)

    def test_failed_background_search_yields_and_rechecks_changed_feeds(self):
        from factorio_agent import remedy

        obs = dict(world_id="w", tick=100, enabled_recipes={RED["item"]: True})
        rows = Mock()
        rows._board.return_value = {"shared_main_bus": {"frame": True}}
        rows.state.side_effect = lambda key: {} if key == RED["item"] else {"phase": "verified"}
        ex = NS(production_rows=rows, builder=Mock(), _piercing_factory=lambda: NS(commissioned=True))
        attempts = []

        def fail(obs, params):
            attempts.append(remedy.option("ammo_layout_index"))
            clock.return_value += 36
            obs["tick"] += 2160
            return dict(status="blocked", next_ammo_layout=int(len(attempts) == 1))

        rows.step.side_effect = fail
        with (
            patch("time.monotonic", return_value=10) as clock,
            patch("factorio_agent.production_sources.resolve", return_value=dict(kind="route_tap")) as resolve,
        ):
            bus_step(ex, obs)
            bus_step(ex, obs)
            self.assertEqual(attempts, [0])
            obs["tick"] += 1800
            clock.return_value += 31
            bus_step(ex, obs)
            clock.return_value += 31
            bus_step(ex, obs)
            self.assertEqual(attempts, [0, 1])
            obs["enabled_recipes"]["electric-furnace"] = True
            obs["tick"] += 90
            bus_step(ex, obs)
            resolve.return_value = dict(kind="planned_bus_tap")
            bus_step(ex, obs)
            self.assertEqual(attempts, [0, 1, 0, 0])
            self.assertIsNone(remedy.option("ammo_layout_index"))

    def test_local_smelter_across_rotations(self):
        from factorio_agent.magazine_logistics import local_steel
        from factorio_agent.routing import VECTORS
        from factorio_agent.transport import xy

        for facing, (dx, dy) in VECTORS.items():
            steel = dict(item="steel-plate", position=dict(x=2.5, y=3.5), facing=facing)
            line = dict(inputs=[steel], entities=[])
            outer, feeder = local_steel(line, steel)
            iron = outer["inputs"][0]
            self.assertEqual(iron["item"], "iron-plate")
            self.assertEqual(iron["demand_per_minute"], 37.5)
            self.assertEqual(line["inputs"][0]["item"], "steel-plate")
            tiles = {xy(e): e for e in feeder}
            self.assertEqual(len(tiles), len(feeder))
            self.assertEqual(tiles[xy(iron)]["direction"], iron["facing"])
            self.assertEqual(tiles[2.5 - dx, 3.5 - dy]["direction"], facing)
            furnace = next(e for e in feeder if e["name"] == "electric-furnace")
            x, y = xy(furnace)
            for sign in (-1, 1):
                arm = tiles[x + sign * dx * 2, y + sign * dy * 2]
                self.assertEqual(arm["name"], "fast-inserter")
                self.assertEqual(arm["direction"], (facing + 8) % 16)
                self.assertEqual(tiles[x + sign * dx * 3, y + sign * dy * 3]["name"], "transport-belt")

    def test_parallel_steel_has_one_shared_iron_inlet_and_one_output(self):
        from factorio_agent.magazine_logistics import local_steel
        from factorio_agent.routing import VECTORS
        from factorio_agent.transport import xy

        for facing, (dx, dy) in VECTORS.items():
            steel = dict(item="steel-plate", position=dict(x=2.5, y=3.5), facing=facing)
            outer, feeder = local_steel(dict(inputs=[steel], entities=[]), steel, furnaces=3)
            self.assertEqual(outer["inputs"][0]["demand_per_minute"], 112.5)
            tiles = {xy(e): e for e in feeder}
            furnaces = [xy(e) for e in feeder if e["name"] == "electric-furnace"]
            self.assertEqual(len(furnaces), 3)
            for x, y in furnaces:
                for sign in (-1, 1):
                    arm = tiles[x + sign * dx * 2, y + sign * dy * 2]
                    self.assertEqual(arm["direction"], (facing + 8) % 16)
                    belt = tiles[x + sign * dx * 3, y + sign * dy * 3]
                    self.assertEqual(belt["direction"], (facing - sign * 4) % 16)

    def test_no_robots_and_yellow_belt_before_piercing(self):
        obs = dict(tick=100, enabled_recipes={RED["item"]: True})
        rows = Mock()
        rows._board.return_value = {"shared_main_bus": {"frame": True}}
        rows.state.return_value = {}
        rows.step.return_value = {"type": "build"}
        ex = NS(production_rows=rows, builder=Mock(), _piercing_factory=lambda: NS(commissioned=True))
        self.assertEqual(bus_step(ex, obs)["type"], "build")
        rows.step.assert_called_once_with(obs, YELLOW)
        self.assertEqual(YELLOW["output"], "belt")
        rows.state.side_effect = [{"phase": "verified"}, {}]
        obs["tick"] += 100
        bus_step(ex, obs)
        rows.step.assert_called_with(obs, RED)

    def test_request_retirement(self):
        try:
            from lupa import LuaRuntime
        except ImportError:
            self.skipTest("requires Lua")
        LuaRuntime().compile(RETIRE)

    def test_only_verified_bus_chest_bound_to_this_world_can_supply_defense(self):
        import tempfile, json
        from pathlib import Path
        from factorio_agent.factory_ammo_transfer import bus_stock, ITEM

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            chest = dict(name="steel-chest", position=dict(x=1.5, y=0.5))
            plan = dict(entities=[chest])
            bound = dict(world_id="w", catalog_fingerprint="c")
            row = dict(
                **bound, item=ITEM, phase="verified", ammo_output_unit=45, line=dict(tail=dict(chest=chest)), plan=plan
            )
            (root / ("production-row-" + ITEM + ".json")).write_text(json.dumps(row))
            (root / "pcb-board.json").write_text(json.dumps(dict(**bound, blocks={"production_row_" + ITEM: plan})))
            factory = NS(path=root / "piercing-ammo.json", catalog=NS(fingerprint="c"))
            obs = dict(world_id="w", entities=[dict(chest, unit_number=45, inventory={ITEM: 150})])
            self.assertEqual(bus_stock(factory, obs), 150)
            self.assertEqual(bus_stock(factory, dict(obs, world_id="other")), 0)
            obs["entities"][0]["unit_number"] = 46
            self.assertEqual(bus_stock(factory, obs), 0)
