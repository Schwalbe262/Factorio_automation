import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from factorio_agent.blocks.geometry import xy
from factorio_agent.jobs import CAPABILITIES, Request
from factorio_agent.production_rows import (
    BLOCK_PREFIX,
    ProductionRows,
    choose_chest,
    choose_inserter,
    validate_parameters,
)
from factorio_agent.site.geometry import Rect
from factorio_agent.site.planzones import Allocation
from test_v2_production_layout import catalog

SITE = "factorio_agent.production_site."
IRON_PORT = {
    "kind": "item",
    "item": "iron-plate",
    "position": {"x": 60.5, "y": 40.5},
    "facing": 4,
    "direction": "output",
}


def route(game, builder, obs, source, destination, entities):
    return {"ok": True, "entities": [], "clear_obstacles": [], "underground_pairs": [], "route_metrics": {"n": 1}}


class FoundationFeed(unittest.TestCase):
    def test_local_bank_sizing_rounds_up_without_underfeeding_larger_lines(self):
        from factorio_agent.production_site import _foundation_furnaces

        for rate, count in ((1, 3), (1.125, 3), (1.2, 4), (3, 8), (3.1, 0)):
            spec = dict(product="space-platform-foundation", rate_per_minute=rate)
            self.assertEqual(_foundation_furnaces(spec), count)

    def test_smelter_capacity_limits_rerating(self):
        state = {"plan": {"local_steel_per_minute": 22.5}}
        claims = ProductionRows._raise_input_claims
        self.assertIsNone(claims(None, {}, state, {"spec": {"rate_per_minute": 1.125}}))
        limit = claims(None, {}, state, {"spec": {"rate_per_minute": 1.2}})
        self.assertEqual(limit["reason"], "foundation_local_steel_capacity_exceeded")

    def test_full_strip_still_probes_specialized_sites_before_rejecting_layout(self):
        from factorio_agent.production_site import _choose

        site = FakeSite()
        nearby = site.allocate_candidates("production", 12, 10, name="row", count=1, returns_to_bus=False, world_id="w")
        site.allocate_candidates = Mock(return_value=[])
        for product, hook in (
            ("low-density-structure", "_structure_blocks"),
            ("space-platform-foundation", "_structure_blocks"),
            ("solid-fuel", "_fluid_blocks"),
        ):
            line = dict(spec=dict(product=product, rate_per_minute=1), reserved_area=[[0, 0], [12, 10]])
            candidate = dict(line=line, genome=Mock(), descriptor=dict(id="row"))
            design = dict(line, candidates=[candidate], arguments={})
            if product == "solid-fuel":
                design["fluid_source"] = "light-oil"
            with (
                patch(SITE + hook, return_value=nearby) as probe,
                patch(SITE + "orientations", return_value=[SimpleNamespace(score=1)]),
                patch("factorio_agent.layout_selection.option", return_value={"score": 1}),
                patch("factorio_agent.layout_selection.ranked", side_effect=lambda xs: xs),
            ):
                options, choice = _choose(
                    dict(world_id="w"),
                    Mock(),
                    site,
                    design,
                    "row",
                    False,
                    board={"blocks": {}},
                    game=SimpleNamespace(backend="assisted"),
                )
            self.assertEqual(len(options), 1)
            self.assertFalse(choice["infeasible"])
            probe.assert_called_once()
            if hook == "_structure_blocks":
                self.assertEqual(
                    probe.call_args.kwargs["steel_furnaces"], 3 if product == "space-platform-foundation" else 0
                )

    def test_only_assisted_steel_crossing_failure_keeps_copper_tap(self):
        from factorio_agent.production_site import _routes, ROUTE_TAP

        game = SimpleNamespace(backend="assisted")
        obs = {"technologies": {"rocket-silo": True}}
        line = {"inputs": [dict(IRON_PORT, item=item) for item in ("copper-plate", "steel-plate")]}
        copper = dict(ok=True, kind="planned_bus_tap")
        steel = dict(ok=True, kind=ROUTE_TAP, block="steel")
        taps = dict(
            ok=True, entities=[], routes=[], taps=["copper"], ignored_units=[], sources={"copper-plate": IRON_PORT}
        )
        failure = dict(ok=False, sites=3, all_corridors_blocked=True)

        def plan():
            with (
                patch(SITE + "resolve", side_effect=[copper, steel]),
                patch(SITE + "_taps", return_value=taps),
                patch(SITE + "_route_tap", return_value=failure),
            ):
                return _routes(game, None, obs, {}, line, "owner", "space-platform-foundation")

        result = plan()
        self.assertEqual(result["taps"], ["copper"])
        self.assertEqual(result["assisted_inputs"], {"steel-plate": {"kind": "crafter_input"}})
        game.backend = "player"
        self.assertEqual(plan(), failure)
        game.backend = "assisted"
        failure["all_corridors_blocked"] = False
        self.assertEqual(plan(), failure)


class FakeSite:
    """Hands out one west-fed block per candidate, far from everything else."""

    def __init__(self):
        self.allocated, self.kept, self.released = [], [], []

    def allocate_candidates(self, kind, along, depth, *, name, count, returns_to_bus, world_id):
        self.allocated.append((kind, along, depth, name, returns_to_bus))
        y = 50 + (60 if "__row" in name else 0)  # a sibling row's block lies elsewhere
        rect = Rect(100, y, 100 + along, y + depth)
        tap = Rect(97, y, 100, y + depth)
        block = Allocation(
            f"{name}#0", kind, "E", 0, along, depth, rect, "N", "W", tap, "W", "E", (100.0 + along, float(y)), False
        )
        return [block]

    def keep_only(self, prefix, keep, world_id=None):
        self.kept.append((prefix, keep))

    def release(self, name, world_id=None):
        self.released.append(name)


class FluidRowTests(unittest.TestCase):
    def test_destroyed_verified_launch_chest_requests_coverage_before_rebuilding(self):
        from factorio_agent.handlers.bus_and_industry import produce_step

        chest = dict(name="steel-chest", position=dict(x=20.5, y=-10.5))
        machine = dict(recipe="processing-unit", position=dict(x=12.5, y=-12.5))
        line = dict(entities=[machine, chest], tail=dict(chest=chest))
        state = dict(phase="verified", item="processing-unit", world_id="w", catalog_fingerprint="c", line=line)
        ex = SimpleNamespace(catalog=SimpleNamespace(fingerprint="c"), perimeter=Mock(), production_rows=Mock())
        ex.production_rows.state.return_value = state
        obs = dict(world_id="w", entities=[])
        params = dict(item="processing-unit")
        with patch("factorio_agent.handlers.bus_and_industry.growth_turn", return_value=True):
            self.assertIs(produce_step(ex, obs, params), ex.perimeter.ensure_coverage.return_value)
            self.assertEqual(ex.perimeter.ensure_coverage.call_args.args[2], [[[4.5, -20.5], [28.5, -2.5]]])
            ex.production_rows.step.assert_not_called()
            for other in (dict(obs, entities=[chest]), dict(obs, world_id="other")):
                produce_step(ex, other, params)
            ex.perimeter.ensure_coverage.assert_called_once()

    def test_blue_advanced_circuit_approach_needs_a_splitter(self):
        from factorio_agent.production_sources import resolve, ROUTE_TAP

        port = dict(IRON_PORT, item="advanced-circuit", position={"x": 0.5, "y": 0.5})
        belts = [dict(name="transport-belt", position=dict(x=x + 0.5, y=0.5), direction=4) for x in range(4)]
        blue = dict(entities=belts, ports=[dict(port, direction="input", position=belts[-1]["position"])])
        board = dict(blocks={"chemical_science_production": blue, "advanced_circuit_production": dict(ports=[port])})
        feed = resolve(board, "processing-unit", "advanced-circuit", owner="test")
        self.assertEqual(feed["kind"], ROUTE_TAP)
        self.assertEqual(feed["tapped_connection"]["owner"], "chemical_science_production")

    def test_circuit_both_legs_pass_outside_bus_tail(self):
        from factorio_agent.production_site import _feed_connection

        source = dict(IRON_PORT, item="electronic-circuit", position=dict(x=-2.5, y=18.5))
        port = dict(source, position=dict(x=9.5, y=15.5))
        with (
            patch("factorio_agent.transport.bus_band", return_value=(0, 0, 8, 20)),
            patch("factorio_agent.transport.waypoint_connection") as via,
        ):
            _feed_connection(None, None, {"world_id": "w"}, source, port, [])
            self.assertEqual(via.call_args.kwargs["via"], [(4.5, 22.5, 4)])
            self.assertEqual(via.call_args.kwargs["skeleton_turns"], 3)

    def test_southwest_acid_stays_within_reach_and_routes_red_around_north_end(self):
        from factorio_agent.production_site import _processor_approach

        for x, y in ((-600, 300), (330, -450)):
            band = (x, y, x + 28, y + 320)
            blue = [[x + 80, y + 22], [x + 111, y + 38]]
            header = (x - 55.5, y + 497.5)
            for limit in (256, 320):
                p = _processor_approach(blue, header, band, limit)
                self.assertLess(p.origin[0], band[0])
                self.assertLess(0, header[1] - p.origin[1])
                self.assertLess(header[1] - p.origin[1], limit)
                self.assertLess(p.escape["y"], band[1])
                self.assertLess(p.north[0], band[0])
                self.assertLess(p.north[1], band[1])
                self.assertEqual(p.north[2], 12)
                self.assertLess(p.south_x, band[0])
            self.assertIsNone(_processor_approach(blue, header, band, 500))
            self.assertIsNone(_processor_approach(blue, (x + 80.5, header[1]), band, 320))
            self.assertIsNone(_processor_approach(blue, header, None, 320))

    def test_west_acid_manifold_uses_nested_northbound_circuit_belts(self):
        from factorio_agent.production_site import _processor_approach

        for x, y in ((130, -220), (-430, 320)):
            band = (x, y, x + 28, y + 288)
            blue = [[x + 31, y + 48], [x + 62, y + 64]]
            header = (x - 281.5, y + 274.5)
            p = _processor_approach(blue, header, band, 320)
            self.assertLess(header[0], p.origin[0])
            self.assertLess(p.origin[0], x)
            self.assertLess(abs(p.origin[1] - header[1]), 320)
            self.assertLess(blue[1][0], p.green_exit[0])
            self.assertLess(p.green_exit[0], p.red_exit_x)
            self.assertLess(p.north[1], p.green_north[1])
            self.assertLess(p.green_north[1], y)
            self.assertIsNone(_processor_approach(blue, header, band, 500))
            self.assertIsNone(_processor_approach(blue, header, band, 240))

    def test_remote_east_acid_uses_separate_circuit_approaches(self):
        from factorio_agent.production_site import _processor_approach, _processor_leg

        for shift in (-500, 800):
            blue = [[shift - 300, shift - 90], [shift - 260, shift - 70]]
            band = (shift - 350, shift - 24, shift - 40, shift + 8)
            header = (shift + 110.5, shift + 60.5)
            p = _processor_approach(blue, header, band, 320)
            self.assertGreater(p.origin[0], band[2])
            self.assertGreater(p.origin[1], header[1])
            self.assertLess(p.north[1], blue[1][1])
            self.assertGreater(p.south_x, band[2])
            self.assertLess(p.escape["y"], band[1])
            self.assertIsNone(_processor_approach(blue, header, band, 500))
            self.assertIsNone(_processor_approach(blue, header, None, 320))
            self.assertIsNone(_processor_approach(blue, (header[0], shift - 30.5), band, 320))
            with patch("factorio_agent.transport.waypoint_connection") as route:
                _processor_leg(None, None, {}, {}, {}, [], [p.north], ignored_units=[91])
                self.assertEqual(route.call_args.kwargs["via"], [p.north])
                self.assertEqual(route.call_args.kwargs["ignored_units"], [91])
                self.assertNotIn("bus_route", route.call_args.kwargs)

    def test_east_processor_uses_outlet_and_scaled_frame_on_same_side(self):
        from factorio_agent.production_site import _east_processor

        for offset in (-100, 800):
            blue = [[38 + offset, -270], [69 + offset, -254]]
            band = (offset - 46, -384, offset - 18, -64)
            header = (offset + 186.5, -311.5)
            self.assertEqual(_east_processor(blue, header, band, 4, (14, 12)), (offset + 206.5, -285.5))
            self.assertIsNone(_east_processor(blue, header, band, 12, (14, 12)))
            self.assertIsNone(_east_processor(blue, (offset + 75.5, -311.5), band, 4, (14, 12)))

    def test_processor_search_yields_between_sites_and_resumes_after_reload(self):
        params = dict(item="processing-unit", rate_per_minute=4.5)
        with tempfile.TemporaryDirectory() as root:
            game = SimpleNamespace(cfg=SimpleNamespace(runtime_dir=root))
            for world, expected in [("w", (0, 0)), ("w", (0, 1)), ("new", (0, 0))]:
                rows = ProductionRows(game, Mock(), SimpleNamespace(fingerprint="c"), site=Mock())
                rows.prepare = Mock(return_value=dict(ok=False, next_processor_probe=(0, 1)))
                result = rows.step(dict(world_id=world), params)
                self.assertEqual(result["status"], "waiting")
                self.assertEqual(tuple(rows.prepare.call_args.kwargs["processor_probe"]), expected)

    def test_processor_checks_all_sites_before_advancing_design(self):
        from factorio_agent import production_site as ps

        options = [dict(id=str(i), candidate=dict(i=i)) for i in range(2)]
        with (
            patch.object(ps, "_choose", return_value=(options, dict(index=0))),
            patch.object(ps, "_candidate_design", side_effect=lambda d, c: c),
            patch.object(ps, "_place_one") as place,
        ):
            for cursor, more, next_probe in [((0, 4), True, (0, 5)), ((0, 5), False, (1, 0)), ((1, 0), False, None)]:
                place.return_value = dict(ok=False, reason="no_route", more_processor_sites=more)
                result = ps.place_line(
                    None, None, {}, None, Mock(), {}, dict(candidates=options, processor_probe=cursor), owner="pu"
                )
                self.assertEqual(result.get("next_processor_probe"), next_probe)
                self.assertEqual(place.call_args.args[-1], dict(i=cursor[0], processor_offset=cursor[1]))
            self.assertEqual(place.call_count, 3)

    def test_remote_acid_uses_header_and_bus_relative_origin(self):
        from factorio_agent.production_site import _processing_origin

        for offset in (0, 800):
            blue = [[offset + 20, offset + 240], [offset + 40, offset + 260]]
            band = (offset, offset, offset + 12, offset + 280)
            header = (offset + 50.5, offset - 120.5)
            north = _processing_origin(blue, header, band, 320)
            self.assertLess(north[1], band[1])
            self.assertLess(abs(north[1] - header[1]), 320)
            self.assertGreater(north[0], header[0])
            remote = (header[0], header[1] - 600)
            self.assertLess(abs(_processing_origin(blue, remote, band, 320)[1] - remote[1]), 320)
            self.assertEqual(_processing_origin(blue, header, band, 500), (offset + 18.5, offset + 262.5))

    def test_northern_circuit_has_western_escape_and_original_fallback(self):
        from factorio_agent.production_site import _feed_connection

        source = dict(IRON_PORT, item="electronic-circuit", position=dict(x=-2.5, y=18.5))
        port = dict(source, position=dict(x=9.5, y=-32.5))
        with (
            patch("factorio_agent.transport.bus_band", return_value=(0, 0, 8, 20)),
            patch("factorio_agent.transport.waypoint_connection") as via,
        ):
            _feed_connection(None, None, {"world_id": "w"}, source, port, [])
        first, second = via.call_args.kwargs["via"]
        self.assertLess(first[0], source["position"]["x"])
        self.assertLess(first[1], 0)
        self.assertEqual(second, (4.5, -2.5, 4))

    def test_header_pairs_follow_turn_and_reject_unmatched_mouths(self):
        from factorio_agent.production_fluids import _header_pairs

        def mouth(x, y, d):
            return {"name": "pipe-to-ground", "position": {"x": x, "y": y}, "direction": d}

        header = [mouth(0, 0, 0), mouth(0, 2, 8), mouth(-3, 4, 12), mouth(-1, 4, 4), mouth(8, 8, 4)]
        self.assertEqual(
            _header_pairs(header),
            [
                {"first": [0, 0], "last": [0, 2], "direction": 8, "span": 2},
                {"first": [-3, 4], "last": [-1, 4], "direction": 4, "span": 2},
            ],
        )

    def test_remote_motor_survey_stays_on_lubricant_side_of_bus(self):
        from factorio_agent.production_site import _fluid_blocks

        design = dict(
            inputs=[
                dict(kind="item", item="engine-unit"),
                dict(kind="item", item="electronic-circuit"),
                dict(kind="fluid", item="lubricant"),
            ],
            fluid_source="electric-engine-unit-lubricant",
            spec=dict(product="electric-engine-unit"),
            reserved_area=[[0, 0], [14, 12]],
        )
        board = {"blocks": {"production_row_engine-unit": {}, "production_row_electronic-circuit__belt": {}}}
        game = SimpleNamespace(backend="assisted", cfg=SimpleNamespace(runtime_dir="test"))
        site = Mock()
        source = dict(ok=True, source={"position": {"x": -100.5, "y": 220.5}})
        engine = dict(source={"position": {"x": 25.5, "y": 58.5}})
        with (
            patch("factorio_agent.production_fluids.source", return_value=source),
            patch(SITE + "resolve", return_value=engine),
            patch("factorio_agent.transport.bus_band", return_value=(-60, 0, -30, 320)) as band,
            patch("factorio_agent.block_sites.fluid_sites", return_value=[(-128.5, 244.5)]) as sites,
        ):
            args = game, {"world_id": "w"}, None, site, design
            (block,) = _fluid_blocks(*args, board=board)
            self.assertTrue(block.assisted_inputs)
            self.assertLess(site.refresh.call_args.args[0].x1, -60)
            band.return_value = None
            self.assertEqual(_fluid_blocks(*args, board=board), [])
            site.refresh.assert_called_once()
            band.return_value = (-60, 0, -30, 320)
            source["source"]["position"] = dict(x=40.5, y=100.5)
            engine["source"]["position"] = dict(x=-70.5, y=110.5)
            self.assertEqual(_fluid_blocks(*args, board=board), [])
            sites.return_value = [(68.5, 124.5)]
            self.assertTrue(_fluid_blocks(*args, board=board, strip_full=True))
            self.assertGreater(site.refresh.call_args.args[0].x0, -30)
            band.return_value = (0, 130, 320, 160)
            self.assertEqual(_fluid_blocks(*args, board=board, strip_full=True), [])
            engine["source"]["position"]["y"] = 180.5
            sites.return_value = [(68.5, 76.5)]
            self.assertTrue(_fluid_blocks(*args, board=board, strip_full=True))
            self.assertLess(site.refresh.call_args.args[0].y1, 130)

    def test_concrete_uses_brick_approach_only_with_a_published_secondary_intake(self):
        from factorio_agent.production_site import _fluid_blocks

        design = dict(
            inputs=[
                dict(kind="item", item="stone-brick"),
                dict(kind="item", item="iron-ore"),
                dict(kind="fluid", item="water"),
            ],
            fluid_source="concrete-water",
            spec=dict(product="concrete"),
            reserved_area=[[0, 0], [9, 11]],
        )
        game = SimpleNamespace(cfg=SimpleNamespace(runtime_dir="test"))
        source = dict(ok=True, kind="board_port", source={"position": {"x": 13.5, "y": 90.5}})
        with (
            patch("factorio_agent.production_fluids.source", side_effect=[source, dict(ok=False), source, source]),
            patch(SITE + "resolve", return_value=source),
            patch("factorio_agent.block_sites.fluid_sites", return_value=[(2.5, 22.5)]) as survey,
        ):
            args = game, {}, None, Mock(), design
            self.assertFalse(_fluid_blocks(*args, board={"blocks": {}}))
            survey.assert_not_called()
            self.assertTrue(_fluid_blocks(*args, board={"blocks": {}}))
            self.assertEqual(survey.call_args.args[-1], (2.5, 22.5))

    def test_motor_reserves_four_positions_without_sacrificing_rate_or_fallbacks(self):
        from factorio_agent.production_site import _growth_at_rate

        def option(spare, rate=4.5):
            main = dict(count=1, growth=dict(remaining_slots=spare))
            return dict(candidate=dict(line=dict(main=main, rated_per_minute=rate)))

        usual, slow, compact, wide, wider = option(1), option(3, 3), option(0), option(3), option(7)
        options = [usual, slow, compact, wide, wider]
        self.assertEqual(_growth_at_rate(options, "electric-engine-unit"), [wide, slow, wider, usual, compact])
        self.assertEqual(_growth_at_rate(options, "engine-unit"), [wider, slow, wide, usual, compact])
        self.assertIs(options[0], usual)

    def test_first_processor_reserves_a_second_slot_before_routing_another_acid_line(self):
        from factorio_agent.production_site import _growth_at_rate

        def option(spare, rate=4.5):
            main = dict(count=1, growth=dict(remaining_slots=spare))
            return dict(candidate=dict(line=dict(main=main, rated_per_minute=rate)))

        compact, slow, pair, wide = option(0), option(1, 3), option(1), option(5)
        options = [compact, slow, pair, wide]
        self.assertEqual(_growth_at_rate(options, "processing-unit"), [pair, slow, wide, compact])
        self.assertEqual(_growth_at_rate([compact], "processing-unit"), [compact])

    def test_compact_concrete_prioritizes_space_only_at_equal_rate(self):
        from factorio_agent.production_site import _compact_at_rate

        def option(width, rate):
            return dict(candidate=dict(line=dict(reserved_area=[[0, 0], [width, 12]], rated_per_minute=rate)))

        wide, slow, small = option(14, 45), option(8, 30), option(10, 45)
        self.assertEqual(_compact_at_rate([wide, slow, small]), [small, slow, wide])

    def test_failed_brick_intake_uses_buffered_concrete_only_with_both_sources_in_this_world(self):
        from factorio_agent.production_site import _fluid_blocks
        from factorio_agent.jobs import Ledger

        design = dict(
            inputs=[dict(kind="item", item=i) for i in ("stone-brick", "iron-ore")]
            + [dict(kind="fluid", item="water")],
            fluid_source="concrete-water",
            spec=dict(product="concrete"),
            reserved_area=[[0, 0], [10, 12]],
        )
        with tempfile.TemporaryDirectory() as directory:
            game = SimpleNamespace(cfg=SimpleNamespace(runtime_dir=directory), backend="assisted")
            ledger = Ledger(Path(directory))
            job = dict(
                world_id="w",
                capability="water_gathering",
                parameters={"source_key": "brick-water"},
                status="blocked",
                reason="no_independent_resource_free_defended_water_intake",
            )
            ledger.data.update(world_id="w", jobs={"intake": job})
            ledger.save()

            def water(root, obs, catalog, key, *args):
                return dict(ok=key == "concrete-water", source=dict(position=dict(x=10.5, y=10.5)))

            def blocks(world="w"):
                return _fluid_blocks(game, dict(world_id=world), None, Mock(), design, board={"blocks": {}})

            with (
                patch("factorio_agent.production_fluids.source", side_effect=water),
                patch(
                    SITE + "resolve", side_effect=lambda board, prod, item, **kw: dict(kind="board_port", block=item)
                ) as resolve,
                patch("factorio_agent.block_sites.fluid_sites", return_value=[(16.5, 4.5)]),
            ):
                self.assertFalse(blocks("other"))
                (block,) = blocks()
                self.assertEqual(set(block.assisted_inputs), {"iron-ore", "stone-brick"})
                self.assertTrue(block.south_concrete)
                resolve.side_effect = None
                resolve.return_value = dict(kind="missing")
                self.assertFalse(blocks())
                job["status"] = "running"
                ledger.save()
                resolve.reset_mock()
                self.assertFalse(blocks())
                resolve.assert_not_called()

    def test_eastbound_concrete_uses_inner_intake_and_south_side(self):
        from factorio_agent.production_site import _fluid_blocks, _fluid_route

        design = dict(
            inputs=[
                dict(kind="item", item="stone-brick"),
                dict(kind="item", item="iron-ore"),
                dict(kind="fluid", item="water"),
            ],
            fluid_source="concrete-water",
            spec=dict(product="concrete"),
            reserved_area=[[0, 0], [9, 11]],
        )
        game = SimpleNamespace(cfg=SimpleNamespace(runtime_dir="test"))

        def feed(x, y):
            return dict(ok=True, kind="board_port", source=dict(position=dict(x=x, y=y)))

        intake = feed(5.5, 20.5)
        with (
            patch("factorio_agent.production_fluids.source", side_effect=[intake, feed(300.5, 25.5), intake]),
            patch(SITE + "resolve", return_value=feed(50.5, -8.5)),
            patch("factorio_agent.block_sites.fluid_sites", return_value=[(58.5, 45.5)]) as survey,
            patch("factorio_agent.production_fluids.route", return_value={"ok": True}) as route,
        ):
            blocks = _fluid_blocks(game, {}, None, Mock(), design, board={"shared_main_bus": {"flow_direction": 4}})
            self.assertTrue(blocks[0].south_concrete)
            self.assertEqual(survey.call_args.args[-1], (58.5, 45.5))
            _fluid_route(game, None, {}, None, design, [], design, "concrete", dedicated=True)
            self.assertEqual(route.call_args.args[-1], intake["source"])

    def test_remote_concrete_handles_kilns_between_intakes_only_after_unlock(self):
        from factorio_agent.production_site import _fluid_blocks

        design = dict(
            inputs=[dict(kind="item", item=n) for n in ("stone-brick", "iron-ore")]
            + [dict(kind="fluid", item="water")],
            fluid_source="concrete-water",
            spec=dict(product="concrete"),
            reserved_area=[[0, 0], [9, 11]],
        )
        game = SimpleNamespace(backend="assisted", cfg=SimpleNamespace(runtime_dir="test"))

        def feed(x, name):
            return dict(ok=True, kind="board_port", block=name, source=dict(position=dict(x=x, y=0.5)))

        for unlocked, ore_x, expected in ((True, -225, True), (False, -225, False), (True, -192, False)):
            with (
                patch("factorio_agent.production_fluids.source", side_effect=[feed(-298, "west"), feed(262, "east")]),
                patch(SITE + "resolve", side_effect=[feed(0, "kilns"), feed(ore_x, "mine")]),
                patch("factorio_agent.block_sites.fluid_sites", return_value=[(-292, -5)]),
            ):
                obs = {"technologies": {"rocket-silo": unlocked}}
                blocks = _fluid_blocks(game, obs, None, Mock(), design, board={"blocks": {}})
                self.assertEqual(bool(blocks[0].assisted_inputs), expected)
                if expected:
                    self.assertEqual(blocks[0].assisted_inputs, {"iron-ore": "mine", "stone-brick": "kilns"})

    def test_south_tap_skips_protected_pole_before_routing(self):
        from factorio_agent.production_site import _concrete_tap
        from factorio_agent import mine_trunk as mt

        board = dict(
            blocks=dict(smelting_district=dict(reserved_area=[[2, 2], [8, 8]])), shared_main_bus=dict(flow_direction=4)
        )
        port = dict(item="iron-ore", position=dict(x=20.5, y=30.5))
        taps = [
            dict(port=dict(position=dict(x=i + 0.5, y=9.5), facing=8), entities=[], remove_units=[i]) for i in (1, 2)
        ]
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(mt, "patch_bank", return_value={"ready": True}),
            patch.object(mt, "patch_seed"),
            patch.object(mt, "trunk_key"),
            patch.object(mt, "stations"),
            patch.object(mt, "plan_tap", return_value=dict(ok=True, taps=taps)) as make,
            patch(SITE + "input_demand", return_value=4),
            patch(SITE + "preflight", side_effect=[dict(ok=False), dict(ok=True)]),
            patch(SITE + "plan_connection", return_value={"ok": True}) as route,
        ):
            game = SimpleNamespace(cfg=SimpleNamespace(runtime_dir=directory))
            (Path(directory) / "mining-outposts.json").write_text(
                '{"world_id":"w","catalog_fingerprint":"c","banks":[]}'
            )
            result = _concrete_tap(
                game, None, dict(world_id="w"), "test", port, [], SimpleNamespace(fingerprint="c"), {}, board
            )
            self.assertTrue(make.call_args.kwargs["accept"](taps[1]))
            self.assertEqual(result["tap"], taps[1])
            self.assertEqual(route.call_args.kwargs["ignored_units"], [2])

    def test_concrete_mine_tap_rejects_wrong_world_before_planning(self):
        from factorio_agent.production_site import _concrete_tap
        from tempfile import TemporaryDirectory
        from pathlib import Path

        with TemporaryDirectory() as directory:
            game = SimpleNamespace(cfg=SimpleNamespace(runtime_dir=directory))
            (Path(directory) / "mining-outposts.json").write_text('{"world_id":"old","catalog_fingerprint":"c"}')
            board = {"blocks": {"smelting_district": {"reserved_area": [[0, 0], [4, 5]]}}}
            result = _concrete_tap(
                game, None, {"world_id": "new"}, "owner", {}, [], SimpleNamespace(fingerprint="c"), {}, board
            )
            self.assertEqual(result["reason"], "concrete_mine_identity_changed")

    def test_trunk_record_precedes_belt_release_and_cutover(self):
        from factorio_agent.production_rows import ProductionRows

        events = []
        row = Mock()
        tap = {"trunk": "iron", "name": "ore"}
        with (
            patch("factorio_agent.bus_lane.record_route_tap"),
            patch("factorio_agent.mine_trunk.record_tap", side_effect=lambda *args: events.append("record")),
            patch("factorio_agent.mine_trunk.release_trunk_belts", side_effect=lambda *args: events.append("release")),
            patch("factorio_agent.mine_trunk.cutover", side_effect=lambda *args: events.append("cutover")),
        ):
            ProductionRows._route_taps(row, {"world_id": "w"}, "concrete", {"route_taps": [tap]})
            self.assertEqual(events, ["record", "release", "cutover"])
            self.assertTrue(tap["released"])

    def test_pipe_only_row_needs_no_bus_allocation(self):
        from factorio_agent.production_site import _fluid_blocks

        design = dict(
            inputs=[dict(kind="fluid", item="petroleum-gas")],
            fluid_source="gas",
            spec=dict(product="solid-fuel"),
            reserved_area=[[0, 0], [7, 9]],
        )
        game = SimpleNamespace(cfg=SimpleNamespace(runtime_dir="test"))
        args = game, {}, None, Mock(), design
        with (
            patch(
                "factorio_agent.production_fluids.source",
                return_value=dict(ok=True, source={"position": {"x": -16.5, "y": -16.5}}),
            ),
            patch("factorio_agent.block_sites.fluid_sites", return_value=[(-10.5, -20.5)]) as survey,
        ):
            (block,) = _fluid_blocks(*args)
            self.assertEqual(block.rect, Rect(-11, -21, -4, -12))
            self.assertIsNone(block.name)
            design["inputs"].append(IRON_PORT)
            self.assertEqual(_fluid_blocks(*args), [])
            survey.assert_called_once()

    def test_mixed_row_uses_nearby_free_belt_but_never_a_bus_tap_or_distant_feed(self):
        from factorio_agent.production_site import _fluid_blocks

        design = dict(
            inputs=[dict(kind="item", item="solid-fuel"), dict(kind="fluid", item="light-oil")],
            fluid_source="oil",
            spec=dict(product="rocket-fuel"),
            reserved_area=[[0, 0], [9, 11]],
        )
        game = SimpleNamespace(cfg=SimpleNamespace(runtime_dir="test"))
        args = game, {}, None, Mock(), design
        kwargs = dict(board={"blocks": {}}, owner="consumer")
        with (
            patch(
                "factorio_agent.production_fluids.source",
                return_value=dict(ok=True, source={"position": {"x": -43.5, "y": 2.5}}),
            ),
            patch(SITE + "resolve") as resolve,
            patch("factorio_agent.block_sites.fluid_sites", return_value=[(9.5, -1.5)]) as survey,
        ):
            resolve.return_value = dict(ok=True, kind="board_port", source={"position": {"x": 3.5, "y": 3.5}})
            self.assertEqual(len(_fluid_blocks(*args, **kwargs)), 1)
            self.assertEqual(survey.call_args.args[-1], (9.5, -1.5))
            resolve.return_value["source"]["position"] = {"x": 2.5, "y": 28.5}
            self.assertEqual(len(_fluid_blocks(*args, **kwargs)), 1)
            self.assertEqual(survey.call_args.args[-1], (-15.5, -4.5))
            resolve.return_value["source"]["position"] = {"x": -89.5, "y": -23.5}
            self.assertEqual(len(_fluid_blocks(*args, **kwargs)), 1)
            self.assertEqual(survey.call_args.args[-1], (-80.5, -1.5))
            self.assertEqual(survey.call_count, 3)
            resolve.return_value["source"]["position"] = {"x": 3.5, "y": 16.5}
            survey.return_value = [(9.5, 11.5), (9.5, 7.5), (9.5, 3.5)]
            blocks = _fluid_blocks(*args, **kwargs)
            self.assertEqual([b.rect.y0 for b in blocks], [3, 11, 7])
            survey.reset_mock()
            resolve.return_value["source"]["position"]["x"] = 100.5
            self.assertEqual(_fluid_blocks(*args, **kwargs), [])
            resolve.return_value = dict(ok=True, kind="planned_bus_tap")
            self.assertEqual(_fluid_blocks(*args, **kwargs), [])
            survey.assert_not_called()


class ForeignKeepoutTests(unittest.TestCase):
    def test_long_tap_guide_widens_only_the_short_axis_in_both_directions(self):
        from factorio_agent.production_site import _tap_guide

        def port(x, y):
            return {"position": {"x": x + 0.5, "y": y + 0.5}}

        a = port(0, 0)
        self.assertIsNone(_tap_guide(a, port(0, 60)))
        for b, expected in ((port(0, 200), (-35, 0, 36, 201)), (port(200, 0), (0, -35, 201, 36))):
            self.assertEqual(_tap_guide(a, b), expected)
            self.assertEqual(_tap_guide(b, a), expected)

    def test_the_pole_bridge_keeps_off_the_unbuilt_bus_and_other_blocks(self):
        # auto-1113-1758 seed 4101796979: the row's bridge pole was planned on a bus belt
        # still to be built; the bus built it first and the row blocked for good.
        from factorio_agent.core.deterministic_builder import FactoryBuilder
        from factorio_agent.production_site import foreign_keepouts

        def belt(x, y):
            return {"name": "transport-belt", "position": {"x": x, "y": y}, "direction": 0}

        board = {
            "blocks": {
                "production_row_inserter": {"entities": [belt(1.5, 1.5)]},
                "smelting_district": {"entities": [belt(5.5, 5.5)]},
            },
            "shared_main_bus": {"entities": [belt(19.5, -95.5), belt(19.5, -94.5)]},
        }
        obs = {"entities": [dict(belt(19.5, -94.5), unit_number=7)]}
        keepouts = foreign_keepouts(FactoryBuilder.__new__(FactoryBuilder), obs, board, "production_row_inserter")
        self.assertEqual({(e["position"]["x"], e["position"]["y"]) for e in keepouts}, {(19.5, -95.5), (5.5, 5.5)})
        self.assertEqual({e["name"] for e in keepouts}, {"reserved-tile"})


class ProductionRowsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.catalog = catalog()
        self.game = SimpleNamespace(cfg=SimpleNamespace(runtime_dir=self.tmp.name), query=Mock())
        self.game.query.return_value = {"ok": True, "slots": 2, "size": 32}
        self.builder = Mock()
        self.builder.ensure_plan.return_value = {"status": "succeeded"}
        self.site = FakeSite()
        self.rows = ProductionRows(self.game, self.builder, self.catalog, site=self.site)
        self.board(science=True)
        self.patches = [
            patch(SITE + "plan_connection", side_effect=route),
            patch(SITE + "connect_power_groups", return_value={"ok": True, "entities": []}),
            patch(SITE + "preflight", return_value={"ok": True, "clear_obstacles": []}),
        ]
        self.routes = self.patches[0].start()
        for p in self.patches[1:]:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def board(self, *, science=True, ports=(IRON_PORT,), bus=None):
        blocks = {"smelting_district": {"ports": list(ports), "reserved_area": [[50, 30], [62, 45]]}}
        if science:
            blocks["automation_science"] = {"ports": [], "reserved_area": [[-50, -50], [-40, -40]]}
        data = {"world_id": "w", "catalog_fingerprint": self.catalog.fingerprint, "blocks": blocks, "connections": []}
        if bus is not None:
            data["shared_main_bus"] = bus
        (self.root / "pcb-board.json").write_text(json.dumps(data), encoding="utf-8")

    def obs(self, entities=(), **extra):
        enabled = {name: True for name in self.catalog.recipes}
        enabled.update({"small-electric-pole": True, "iron-chest": True, "long-handed-inserter": True})
        return {"world_id": "w", "tick": 600, "enabled_recipes": enabled, "entities": list(entities), **extra}

    def test_silo_research_caps_red_reserve_even_with_a_full_green_belt(self):
        from factorio_agent.circuit_split import _target

        belts = [dict(name="transport-belt", position=dict(x=i + 0.5, y=1.5)) for i in range(112)]
        state = dict(plan=dict(entities=belts))
        obs = dict(entities=[dict(b, belt_inventory={"electronic-circuit": 8}) for b in belts])
        for e in obs["entities"][:8]:
            e["belt_inventory"] = {"advanced-circuit": 8}
        self.assertEqual(_target(state, obs, dict(serve="balanced")), "balanced")
        obs["research"] = "rocket-silo"
        self.assertEqual(_target(state, obs, dict(serve="balanced")), "after")
        for e in obs["entities"][:3]:
            e["belt_inventory"] = {}
        self.assertEqual(_target(state, obs, dict(serve="after")), "after")
        obs["entities"][3]["belt_inventory"] = {}
        self.assertEqual(_target(state, obs, dict(serve="after")), "balanced")

    def test_orbital_blue_research_uses_processor_stock_with_one_rocket_in_reserve(self):
        from types import SimpleNamespace
        from factorio_agent.circuit_split import _target

        output = dict(name="steel-chest", item="processing-unit", direction="output", position=dict(x=1.5, y=2.5))
        state = dict(plan=dict(entities=[], ports=[output]), line=dict(output=output))
        chest = dict(output, unit_number=4, inventory={"processing-unit": 200})
        launch = dict(status="succeeded", ordered=True, platform_hub_valid=True, baseline=0, rockets_launched=1)
        obs = dict(entities=[chest], research="blue", launch=launch)
        catalog = SimpleNamespace(
            technologies={"blue": dict(ingredients=[dict(name="chemical-science-pack")])},
            entities={"rocket-silo": dict(rocket_parts_required=50)},
            recipes={"rocket-part": dict(ingredients=[dict(name="processing-unit", amount=2)])},
        )

        def target(serve="balanced"):
            return _target(state, obs, dict(serve=serve), catalog)

        self.assertEqual(target(), "after")
        chest["inventory"]["processing-unit"] = 101
        self.assertEqual(target(), "balanced")
        self.assertEqual(target("after"), "after")
        chest["inventory"]["processing-unit"] = 100
        self.assertEqual(target("after"), "balanced")
        chest["inventory"]["processing-unit"] = 200
        launch["platform_hub_valid"] = False
        self.assertEqual(target(), "balanced")
        launch["platform_hub_valid"] = True
        obs["research"] = "other"
        self.assertEqual(target(), "balanced")
        obs["research"] = "blue"
        state["plan"]["ports"] = []
        self.assertEqual(target(), "balanced")

    def test_stocked_silo_prioritises_labs_only_while_researching(self):
        from types import SimpleNamespace
        from factorio_agent.circuit_split import _target

        output = dict(name="steel-chest", item="processing-unit", position=dict(x=1.5, y=2.5))
        state = dict(plan=dict(entities=[output]), line=dict(output=output))
        chest = dict(output, inventory={"processing-unit": 201})
        obs = dict(entities=[chest], research="rocket-silo")
        catalog = SimpleNamespace(recipes={"rocket-silo": dict(ingredients=[dict(name="processing-unit", amount=201)])})
        self.assertEqual(_target(state, obs, dict(serve="balanced"), catalog), "after")
        chest["inventory"]["processing-unit"] = 200
        self.assertEqual(_target(state, obs, dict(serve="after"), catalog), "balanced")
        chest["inventory"]["processing-unit"] = 201
        self.assertEqual(_target(state, dict(obs, research=None), dict(serve="after"), catalog), "balanced")
        chest["position"] = dict(x=2.5, y=2.5)
        self.assertEqual(_target(state, obs, dict(serve="after"), catalog), "balanced")

    def test_verified_processing_shares_red_after_registration_and_resumes_cutover(self):
        from factorio_agent.bus_lane import record_route_tap
        from factorio_agent.circuit_split import share
        from factorio_agent.mine_trunk import tap_priorities

        key = "processing-unit"
        splitter = dict(name="splitter", position=dict(x=6, y=2.5), direction=8)
        tap = dict(
            kind="route_tap",
            item="advanced-circuit",
            serve="after",
            name="feed",
            tapped_block="chemical_science_production",
            built=True,
            released=True,
            remove=[dict(x=5.5, y=2.5)],
            splitter=splitter,
            port=dict(position=dict(x=6.5, y=3.5)),
        )
        splitter.update(tap_priorities(tap))
        tap["entities"] = [dict(splitter)]
        state = dict(
            item=key,
            key=key,
            world_id="w",
            phase="building",
            catalog_fingerprint=self.catalog.fingerprint,
            plan=dict(entities=[dict(splitter)]),
            connections=[],
            route_taps=[tap],
        )
        live = dict(splitter, unit_number=78)
        obs = self.obs([live])
        self.builder._move.return_value = None
        self.rows.save(key, state)
        self.assertIsNone(share(self.rows, obs))
        state["phase"] = "verified"
        self.rows.save(key, state)
        self.assertIsNone(share(self.rows, obs))
        record_route_tap(self.root, "w", tap)
        self.assertIsNone(share(self.rows, obs))
        self.rows._publish(obs, state)
        self.assertIsNone(share(self.rows, dict(obs, world_id="changed")))
        self.assertIsNone(share(self.rows, dict(obs, entities=[dict(live, direction=4)])))
        state["phase"] = "build"
        self.rows.save(key, state)
        self.assertIsNone(share(self.rows, obs, first_craft=True))
        state["bar_set"] = True
        self.rows.save(key, state)
        self.assertIsNone(share(self.rows, obs))
        first = share(self.rows, obs, first_craft=True)
        self.assertEqual(first["output_priority"], "none")
        state["phase"] = "verified"
        state.pop("bar_set")
        self.rows.save(key, state)
        self.rows._publish(obs, state)
        action = share(self.rows, obs)
        self.assertEqual(
            (action["type"], action["output_priority"], action["expected_splitter_unit"]),
            ("configure_splitter", "none", 78),
        )
        saved = self.rows.state(key)
        self.assertEqual(saved["route_taps"][0]["serve"], "balanced")
        self.assertEqual(self.rows._board(obs)["blocks"]["production_row_" + key], saved["plan"])
        self.rows._publish(obs, state)
        self.assertEqual(share(self.rows, obs), action)
        self.assertEqual(self.rows._board(obs)["blocks"]["production_row_" + key], saved["plan"])
        live["splitter_output_priority"] = "none"
        self.assertIsNone(share(self.rows, obs))
        # The processor is green-starved. Release new reds back to blue
        # until processing consumes the excess already on its own branch.
        belts = [dict(name="transport-belt", position=dict(x=i + 0.5, y=10.5)) for i in range(10)]
        saved["plan"]["entities"].extend(belts)
        self.rows.save(key, saved)
        self.rows._publish(obs, saved)
        obs["entities"].extend(dict(b, belt_inventory={"advanced-circuit": 5}) for b in belts)
        saved.update(phase="build", extended=1)
        self.rows.save(key, saved)
        self.assertIsNone(share(self.rows, obs))
        saved.update(bar_set=True, refit={"phase": "pending"})
        self.rows.save(key, saved)
        self.assertIsNone(share(self.rows, obs))
        del saved["refit"]
        self.rows.save(key, saved)
        self.assertIsNone(share(self.rows, dict(obs, world_id="changed")))
        priority = share(self.rows, obs)
        self.assertEqual(priority["output_priority"], splitter["splitter_output_priority"])
        live["splitter_output_priority"] = priority["output_priority"]
        from factorio_agent.circuit_split import surplus_for_science
        from factorio_agent.construction_supply import validate_take_many

        blue = dict(
            phase="verified",
            world_id="w",
            catalog_fingerprint=self.catalog.fingerprint,
            commissioning_proof=dict(science_units=[501]),
        )
        ex = SimpleNamespace(blue=SimpleNamespace(state=blue), production_rows=self.rows, catalog=self.catalog)
        machine = dict(
            name="assembling-machine-1",
            position=dict(x=50.5, y=50.5),
            recipe="chemical-science-pack",
            unit_number=501,
            electric_network_connected=True,
            status_name="item_ingredient_shortage",
            inventory={"engine-unit": 2, "sulfur": 1},
        )
        sample = dict(
            obs,
            entities=[live, machine]
            + [dict(b, unit_number=i + 100, belt_inventory={"advanced-circuit": 5}) for i, b in enumerate(belts)],
        )
        self.assertIsNone(surplus_for_science(ex, sample))
        extra = [dict(b, position=dict(x=i + 0.5, y=11.5)) for i, b in enumerate(belts * 2)]
        updated = self.rows.state(key)
        updated["plan"]["entities"].extend(extra)
        self.rows.save(key, updated)
        sample["entities"].extend(
            dict(b, unit_number=i + 200, belt_inventory={"advanced-circuit": 5}) for i, b in enumerate(extra)
        )
        self.assertIsNone(surplus_for_science(ex, sample))
        self.rows._publish(obs, updated)
        action = surplus_for_science(ex, sample)
        validate_take_many(action)
        self.assertEqual(action["count"], 10)
        sample["inventory"] = {"advanced-circuit": 10}
        self.assertEqual(surplus_for_science(ex, sample)["unit_number"], 501)
        machine["unit_number"] = 502
        self.assertIsNone(surplus_for_science(ex, sample))
        for belt in obs["entities"][1:]:
            belt["belt_inventory"]["advanced-circuit"] = 2
        self.assertIsNone(share(self.rows, obs))
        for belt in obs["entities"][1:]:
            belt["belt_inventory"] = {"electronic-circuit": 4}
        self.assertEqual(share(self.rows, obs)["output_priority"], "none")

    def test_existing_structure_row_shares_plastic_without_rebuilding_or_changing_other_taps(self):
        item = "low-density-structure"
        splitter = dict(
            name="splitter",
            position=dict(x=1, y=2.5),
            direction=8,
            splitter_input_priority="none",
            splitter_output_priority="right",
        )
        tap = dict(
            kind="route_tap",
            item="plastic-bar",
            serve="after",
            tapped_block="advanced_circuit_production",
            built=True,
            released=True,
            splitter=dict(splitter),
            entities=[dict(splitter)],
        )
        second = dict(splitter, position=dict(x=6, y=2.5))
        other = dict(
            tap,
            item="advanced-circuit",
            tapped_block="chemical_science_production",
            splitter=dict(second),
            port=dict(position=dict(x=6.5, y=3.5)),
            entities=[dict(second)],
        )
        state = dict(
            item=item,
            key=item,
            world_id="w",
            plan=dict(entities=[dict(splitter), second]),
            connections=[],
            route_taps=[tap, other],
        )
        self.builder._move.return_value = None
        live = dict(splitter, unit_number=77)
        obs = self.obs([live])
        self.assertIsNone(self.rows._publish(obs, state))
        saved = self.rows.state(item)
        board = json.loads((self.root / "pcb-board.json").read_text())
        self.assertEqual(board["blocks"]["production_row_" + item], saved["plan"])
        self.assertEqual(saved["plan"]["entities"][0]["splitter_output_priority"], "none")
        self.assertEqual(saved["route_taps"][0]["entities"][0]["splitter_output_priority"], "none")
        self.assertEqual(saved["route_taps"][1]["serve"], "after")
        self.assertEqual(saved["plan"]["entities"][1]["splitter_output_priority"], "right")
        action = self.rows._route_taps(obs, item, saved)
        self.assertEqual(action["type"], "configure_splitter")
        self.assertEqual((action["expected_splitter_unit"], action["expected_splitter_world_id"]), (77, "w"))
        self.assertEqual(action["output_priority"], "none")
        live["splitter_output_priority"] = "none"
        self.assertIsNone(self.rows._route_taps(obs, item, saved))
        self.builder.ensure_plan.assert_not_called()

    def test_circuit_rate_is_limited_by_cable_subrow(self):
        self.board(ports=(IRON_PORT, dict(IRON_PORT, item="copper-plate")))
        board = json.loads((self.root / "pcb-board.json").read_text())
        obs = self.obs()
        obs["enabled_recipes"].update({"fast-inserter": True, "assembling-machine-2": True})
        request = dict(item="electronic-circuit", output="belt", rate_per_minute=114.7)
        result = self.rows.design(obs, board, request)
        self.assertTrue(result["ok"])
        self.assertEqual(request["rate_per_minute"], 114.7)
        self.assertEqual(result["rate"], 100)
        self.assertEqual(result["arguments"]["rate"], result["rate"])

    def live(self, plan, item, stock=5):
        rows = []
        for index, e in enumerate(plan["entities"], 1):
            row = dict(e, unit_number=index, electric_network_connected=True, energy=1, products_finished=2)
            if e["name"] == "iron-chest":
                row["inventory"] = {item: stock}
            rows.append(row)
        return rows

    def test_parameters_and_capability_contract(self):
        validate_parameters({"item": "pipe", "rate_per_minute": 30})
        for bad in ({"item": "pipe"}, {"item": "Pipe!", "rate_per_minute": 3}, {"item": "pipe", "rate_per_minute": 0}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_parameters(bad)
        self.assertEqual(CAPABILITIES["produce"]["requires"], ["smelting_district", "power"])
        Request("k", "w", 1, "produce", {"item": "pipe", "rate_per_minute": 20}).validate()
        with self.assertRaises(ValueError):
            Request("k", "w", 1, "produce", {"item": "pipe", "rate_per_minute": 9999}).validate()
        self.assertEqual(choose_inserter(["inserter", "fast-inserter", "long-handed-inserter"]), "fast-inserter")
        self.assertEqual(choose_chest(["wooden-chest", "iron-chest"]), "iron-chest")

    def test_prepare_allocates_orients_routes_from_the_free_plate_port_and_settles(self):
        state = self.rows.prepare(self.obs(), {"item": "pipe", "rate_per_minute": 30})
        self.assertTrue(state["ok"], state)
        kind, along, depth, name, to_bus = self.site.allocated[0]
        self.assertEqual((kind, name, to_bus), ("production", BLOCK_PREFIX + "pipe", False))
        # The layout probe releases its candidate blocks first; the placement keeps one.
        self.assertEqual(self.site.kept[-1], (BLOCK_PREFIX + "pipe#", BLOCK_PREFIX + "pipe#0"))
        self.assertTrue(all(keep is None for _prefix, keep in self.site.kept[:-1]))
        self.assertEqual(state["layout"]["genome"], state["line"]["genome"])
        source, destination = self.routes.call_args.args[3:5]
        self.assertEqual(source["position"], IRON_PORT["position"])
        self.assertEqual(destination["item"], "iron-plate")
        # Inputs face the west tap band: the input port is on the block's west side.
        self.assertLess(destination["position"]["x"], 100 + along / 2)
        chest = state["line"]["tail"]["chest"]
        self.assertIn(chest, state["plan"]["entities"])
        self.assertIn({**state["line"]["output"]}, state["plan"]["ports"])
        self.assertEqual(state["connections"][0]["source"], IRON_PORT["position"])

    def test_smelting_ports_wait_for_red_science_and_missing_sources_are_reported(self):
        self.board(science=False)
        result = self.rows.step(self.obs(), {"item": "pipe", "rate_per_minute": 30})
        self.assertEqual((result["status"], result["reason"]), ("blocked", "production_row_input_source_missing"))
        self.assertEqual(result["item"], "iron-plate")
        self.board(science=True, ports=())
        result = self.rows.step(self.obs(), {"item": "pipe", "rate_per_minute": 30})
        self.assertEqual(result["status"], "blocked")
        self.assertFalse(self.rows.path("pipe").exists())

    def test_locked_recipes_block_with_a_clear_reason(self):
        obs = self.obs()
        obs["enabled_recipes"]["pipe"] = False
        result = self.rows.step(obs, {"item": "pipe", "rate_per_minute": 30})
        self.assertEqual(result["reason"], "production_row_recipes_locked")
        self.assertIn("pipe", result["missing"])

    def test_step_publishes_builds_sets_the_bar_and_proves_chest_stock(self):
        parameters = {"item": "pipe", "rate_per_minute": 30}
        self.game.query.return_value = {"ok": True, "slots": 32, "size": 32}
        action = self.rows.step(self.obs(), parameters)
        self.assertEqual((action["type"], action["slots"]), ("bar", 2))
        state = json.loads(self.rows.path("pipe").read_text(encoding="utf-8"))
        board = json.loads((self.root / "pcb-board.json").read_text(encoding="utf-8"))
        self.assertEqual(board["blocks"][BLOCK_PREFIX + "pipe"], state["plan"])
        self.assertEqual(board["connections"], state["connections"])
        self.builder.ensure_plan.assert_called_with(self.obs(), state["plan"])
        self.game.query.return_value = {"ok": True, "slots": 2, "size": 32}
        waiting = self.rows.step(self.obs(), parameters)
        self.assertEqual(waiting, {"status": "waiting", "reason": "waiting for machine-made pipe in the stock chest"})
        done = self.rows.step(self.obs(self.live(state["plan"], "pipe")), parameters)
        self.assertEqual(done["status"], "succeeded", done)
        self.assertEqual(done["evidence"]["chest_stock"], 5)
        self.assertEqual(self.rows.state("pipe")["phase"], "verified")
        empty = self.live(state["plan"], "pipe", stock=0)
        self.assertIsNone(self.rows.proof(self.obs(empty), parameters))
        self.assertEqual(self.rows.last_proof_failure["reason"], "stock_chest_empty")

    def test_layout_choice_is_recorded_and_exploration_is_opt_in_and_deterministic(self):
        request = {"item": "pipe", "rate_per_minute": 30}
        best = self.rows.prepare(self.obs(), dict(request))["layout"]
        self.assertFalse(best["explored"])
        self.assertFalse(best["explore"]["explore"])
        self.assertTrue(all(best["score"] <= r["score"] for r in best["runner_ups"]))
        self.assertEqual(best["chosen_tick"], 600)
        (self.root / "layout-settings.json").write_text('{"explore": true, "margin": 1.0}', encoding="utf-8")
        first = self.rows.prepare(self.obs(), dict(request))["layout"]
        again = self.rows.prepare(self.obs(), dict(request))["layout"]
        self.assertTrue(first["explore"]["explore"])
        self.assertEqual(first["variant"], again["variant"])
        self.assertGreaterEqual(first["pool"], 1)
        scores = sorted([first["score"]] + [r["score"] for r in first["runner_ups"]])
        self.assertLessEqual(first["score"], scores[0] + max(10.0, abs(scores[0])) + 1e-6)

    def test_shared_bus_priority_replaces_stale_consumer_plan_before_extension(self):
        from factorio_agent import planned_tap

        spec = dict(
            name="splitter",
            position=dict(x=1, y=2.5),
            direction=8,
            splitter_input_priority="none",
            splitter_output_priority="left",
        )
        tap = dict(
            owner="production_row_engine-unit",
            name="tap",
            item="iron-plate",
            built=True,
            lane=0,
            along=2,
            splitter=dict(spec),
            entities=[dict(spec)],
        )
        row = dict(world_id="w", catalog_fingerprint="c", taps=[tap], plan=dict(entities=[dict(spec)]))
        shared = dict(tap, splitter=dict(spec, splitter_output_priority="none"))
        red = dict(owner="advanced_circuit_production", name="red", item="iron-plate", built=True, lane=0, along=5)
        bus = dict(row, taps=[shared, red], world_id="other")
        with patch.object(planned_tap, "_read", return_value=bus):
            self.assertFalse(planned_tap.sync_science_priorities(self.root, row))
            bus["world_id"] = "w"
            self.assertTrue(planned_tap.sync_science_priorities(self.root, row))
            for e in (tap["splitter"], tap["entities"][0], row["plan"]["entities"][0]):
                self.assertEqual(e["splitter_output_priority"], "none")
            self.assertFalse(planned_tap.sync_science_priorities(self.root, row))

    def test_shared_iron_priority_survives_restart_between_cutover_and_row_save(self):
        from factorio_agent import planned_tap

        spec = dict(
            name="splitter",
            position=dict(x=2, y=1.5),
            direction=0,
            splitter_input_priority="none",
            splitter_output_priority="right",
        )
        tap = dict(
            owner="production_row_electronic-circuit__belt",
            name="iron",
            item="iron-plate",
            lane=0,
            along=2,
            built=False,
            splitter=dict(spec),
            entities=[dict(spec)],
        )
        row = dict(world_id="w", catalog_fingerprint="c", taps=[tap], plan=dict(entities=[dict(spec)]))
        shared = dict(tap, built=True, splitter=dict(spec, splitter_output_priority="none"))
        red = dict(owner="advanced_circuit_production", name="red", item="iron-plate", built=True, lane=0, along=5)
        bus = dict(row, taps=[shared, red])
        with patch.object(planned_tap, "_read", return_value=bus):
            for mismatch in (dict(built=False), dict(along=3), dict(splitter=dict(spec, direction=8))):
                bus["taps"][0] = dict(shared, **mismatch)
                self.assertFalse(planned_tap.sync_science_priorities(self.root, row))
            bus["taps"][0] = shared
            self.assertTrue(planned_tap.sync_science_priorities(self.root, row))
            self.assertFalse(tap["built"])
            for e in (tap["splitter"], tap["entities"][0], row["plan"]["entities"][0]):
                self.assertEqual(e, shared["splitter"])
            self.assertFalse(planned_tap.sync_science_priorities(self.root, row))

    def test_pipe_bridge_preserves_tap_and_built_lane_and_requires_clear_powered_feed(self):
        from factorio_agent.board import entity
        from factorio_agent.routing import VECTORS
        from factorio_agent.core.deterministic_builder import FactoryBuilder

        self.builder._occupied_by_plan = FactoryBuilder.__new__(FactoryBuilder)._occupied_by_plan
        for facing in VECTORS:
            turn = (facing + 12) % 16
            dx, dy = VECTORS[facing]
            tx, ty = VECTORS[turn]

            def pos(i, j=0):
                return 10.5 + i * dx + j * tx, 12.5 + i * dy + j * ty

            ends = [entity("transport-belt", *pos(0), facing)] + [
                entity("transport-belt", *pos(i, 1), facing) for i in range(2, 6)
            ]
            bends = [entity("transport-belt", *pos(1), turn), entity("transport-belt", *pos(1, 1), facing)]
            pipes = [entity("pipe", *pos(1, j)) for j in (0, 1)]
            obs = dict(
                world_id="w",
                enabled_recipes={"long-handed-inserter": True},
                entities=[dict(e, unit_number=i + 1) for i, e in enumerate(ends + pipes)],
            )
            plan = dict(entities=ends + bends, ports=[], reserved_area=[[0, 0], [25, 25]])
            tap = dict(item="iron-plate", port=dict(position=ends[0]["position"], facing=facing))
            state = dict(
                phase="build",
                key="feed",
                world_id="w",
                catalog_fingerprint=self.catalog.fingerprint,
                plan=plan,
                line={},
                taps=[tap],
            )
            board = {"blocks": {BLOCK_PREFIX + "feed": plan}}
            with (
                patch.object(self.rows, "_board", return_value=board),
                patch("factorio_agent.production_rows.input_demand", return_value=14) as demand,
                patch(
                    "factorio_agent.power_grid.plan_connection",
                    return_value=dict(ok=True, entities=[entity("small-electric-pole", *pos(2, -1))]),
                ) as power,
                patch("factorio_agent.planning.preflight", return_value=dict(ok=True, clear_obstacles=[])) as check,
            ):
                result = self.rows._bridge_pipe(obs, state)
                self.assertEqual(result["arm_feed"], "iron-plate")
                built = result["plan"]["entities"]
                self.assertEqual(built[:5], ends)
                self.assertIn(entity("long-handed-inserter", *pos(2), (facing + 8) % 16), built)
                self.assertIn(entity("transport-belt", *pos(4), turn), built)
                self.assertEqual(result["plan"]["required_items"]["transport-belt"], 6)
                self.assertEqual(state["plan"]["entities"], ends + bends)
                self.assertIsNone(self.rows._bridge_pipe(dict(obs, entities=obs["entities"][:-1]), state))
                check.return_value = {"ok": False}
                self.assertIsNone(self.rows._bridge_pipe(obs, state))
                check.return_value = {"ok": True, "clear_obstacles": []}
                demand.return_value = 41
                self.assertIsNone(self.rows._bridge_pipe(obs, state))
                self.assertEqual(self.rows._raise_input_claims(obs, result, {})["status"], "blocked")
                demand.return_value = 14
                power.return_value = {"ok": False}
                self.assertIsNone(self.rows._bridge_pipe(obs, state))
                self.builder.ensure_plan.assert_not_called()

    def test_extension_rechecks_only_published_obstruction_before_paid_clearance(self):
        slot = dict(name="assembling-machine-1", position=dict(x=6.5, y=2.5))
        state = dict(extended=2, plan=dict(entities=[slot]))
        obs = dict(world_id="w")
        blocked = dict(status="blocked", reason="reserved block placement is obstructed", evidence=dict(entity=slot))
        tree = dict(name="tree-07", unit_number=71, position=slot["position"])
        with patch("factorio_agent.planning.preflight") as check:
            check.return_value = dict(ok=False, clear_obstacles=[tree])
            self.assertIs(self.rows._extension_clearance(obs, state, blocked), blocked)
            self.builder._next_clearance.assert_not_called()
            check.return_value = dict(ok=True, clear_obstacles=[tree])
            self.builder._next_clearance.return_value = dict(type="mine")
            self.assertEqual(self.rows._extension_clearance(obs, state, blocked)["type"], "mine")
            check.assert_called_with(self.game, self.builder, obs, [slot])
            self.builder._next_clearance.assert_called_once_with(obs, [tree])
            state["plan"]["entities"].clear()
            self.assertIs(self.rows._extension_clearance(obs, state, blocked), blocked)
            self.assertEqual(check.call_count, 2)

    def test_extension_respects_only_live_commissioned_belt_replacements(self):
        belt = dict(name="transport-belt", position=dict(x=1.5, y=2.5), direction=8)
        splitter = dict(name="splitter", position=dict(x=1, y=2.5), direction=8)
        extra = dict(name="assembling-machine-1", position=dict(x=6.5, y=2.5))
        plan = dict(entities=[belt, extra])
        obs = dict(world_id="w", entities=[splitter])
        with patch("factorio_agent.production_rows.planned_tap.released_tiles") as released:
            released.return_value = {(1.5, 2.5): splitter}
            self.assertEqual(self.rows._construction_plan(obs, plan)["entities"], [extra])
            released.assert_called_once_with(self.root, "w")
            for live in ([], [dict(splitter, direction=4)], [splitter, belt]):
                self.assertEqual(
                    self.rows._construction_plan(dict(obs, entities=live), plan)["entities"], [belt, extra]
                )
            released.return_value = {}
            self.assertEqual(self.rows._construction_plan(obs, plan)["entities"], [belt, extra])

    def test_pending_tap_defers_rebuilding_but_does_not_prove_a_missing_belt(self):
        from factorio_agent.planned_tap import STATE_FILE

        belt = dict(name="transport-belt", position=dict(x=1.5, y=2.5), direction=0)
        extra = dict(name="transport-belt", position=dict(x=1.5, y=3.5), direction=0)
        tap = dict(
            built=False,
            remove=[belt["position"]],
            splitter=dict(name="splitter", position=dict(x=1, y=2.5), direction=0),
        )
        (self.root / STATE_FILE).write_text(json.dumps(dict(world_id="w", taps=[tap])))
        obs = dict(world_id="w", entities=[])
        plan = dict(entities=[belt, extra])
        self.assertEqual(self.rows._construction_plan(obs, plan, defer_pending=True)["entities"], [extra])
        self.assertEqual(self.rows._construction_plan(obs, plan), plan)
        self.assertEqual(self.rows._construction_plan(dict(obs, world_id="other"), plan, defer_pending=True), plan)

    def test_extension_accepts_only_the_published_crossing_over_a_verified_tunnel(self):
        from factorio_agent.planned_tap import STATE_FILE

        old = dict(name="transport-belt", position=dict(x=1.5, y=2.5), direction=0)
        crossing = dict(old, direction=12)
        splitter = dict(name="splitter", position=dict(x=3, y=1.5), direction=0)
        first = dict(name="underground-belt", position=dict(x=1.5, y=3.5), direction=0)
        last = dict(first, position=dict(x=1.5, y=1.5))
        pair = dict(input=[1.5, 3.5], output=[1.5, 1.5], span=2, direction=0)
        tap = dict(
            built=True,
            splitter=splitter,
            remove=[old["position"]],
            entities=[splitter, crossing, first, last],
            underground_pairs=[pair],
        )
        path = self.root / STATE_FILE
        path.write_text(json.dumps(dict(world_id="w", taps=[tap])), encoding="utf-8")
        entry = dict(first, underground_pair_verified=True, underground_neighbour=dict(unit_number=42))
        exit_belt = dict(last, underground_pair_verified=True, unit_number=42)

        def retained(*entities):
            obs = dict(world_id="w", entities=list(entities))
            return self.rows._construction_plan(obs, dict(entities=[old]))["entities"]

        self.assertEqual(retained(splitter, crossing, entry, exit_belt), [])
        self.assertEqual(retained(splitter, dict(crossing, direction=4), entry, exit_belt), [old])
        self.assertEqual(retained(splitter, crossing, entry, dict(exit_belt, unit_number=43)), [old])
        self.assertEqual(retained(splitter, crossing, entry), [old])
        self.assertEqual(retained(crossing, entry, exit_belt), [old])
        pair.update(input=[2.5, 3.5], output=[2.5, 1.5])
        path.write_text(json.dumps(dict(world_id="w", taps=[tap])), encoding="utf-8")
        self.assertEqual(retained(splitter, crossing, entry, exit_belt), [old])

    def test_capped_arm_sends_the_whole_shortfall_to_another_row(self):
        initial = dict(item="pipe", rate_per_minute=30)
        self.rows.step(self.obs(), initial)
        state = self.rows.state("pipe")
        obs = self.obs(self.live(state["plan"], "pipe", stock=60))
        self.assertEqual(self.rows.step(obs, initial)["status"], "succeeded")
        result = self.rows.step(obs, dict(initial, rate_per_minute=42))
        self.assertNotEqual(result.get("status"), "succeeded")
        self.assertEqual(self.rows.state("pipe")["sibling"]["rate"], 12)

    def test_full_stock_row_rebuild_stocks_publishes_then_replaces_one_at_a_time(self):
        from factorio_agent.core.deterministic_game import validate_mine_guard

        initial = dict(item="pipe", rate_per_minute=30)
        higher = dict(initial, rate_per_minute=42)
        self.rows.step(self.obs(), initial)
        old = self.rows.state("pipe")
        live = self.live(old["plan"], "pipe", stock=60)
        obs = self.obs(live, inventory={})
        self.assertEqual(self.rows.step(obs, initial)["status"], "succeeded")
        obs["enabled_recipes"]["fast-inserter"] = True
        self.builder.bootstrap.ensure_item.return_value = dict(type="craft", recipe="fast-inserter", count=2)
        self.assertEqual(self.rows.step(obs, higher)["type"], "craft")
        self.assertEqual(self.rows.state("pipe")["plan"], old["plan"])
        self.builder.bootstrap.ensure_item.return_value = dict(status="succeeded")
        self.assertEqual(self.rows.step(obs, higher)["status"], "waiting")
        obs["inventory"]["fast-inserter"] = 2
        for index in range(2):
            action = self.rows.step(obs, higher)
            validate_mine_guard(action)
            self.assertEqual((action["type"], action["row_replacement"]), ("mine", "fast-inserter"))
            with self.assertRaises(ValueError):
                validate_mine_guard(dict(action, row_replacement="steel-chest"))
            board = json.loads((self.root / "pcb-board.json").read_text())
            planned = board["blocks"][BLOCK_PREFIX + "pipe"]["entities"]
            self.assertEqual(sum(e["name"] == "fast-inserter" for e in planned), 2)
            arm = next(e for e in obs["entities"] if e["unit_number"] == action["expected_entity_unit"])
            arm["unit_number"] += 400
            self.assertEqual(self.rows.step(obs, higher)["reason"], "production_row_refit_identity_changed")
            obs["entities"].remove(arm)
            self.builder.ensure_plan.return_value = dict(type="build", name="fast-inserter")
            self.assertEqual(self.rows.step(obs, higher)["type"], "build")
            self.assertEqual(len(self.builder.ensure_plan.call_args.args[1]["entities"]), 1)
            obs["entities"].append(dict(arm, name="fast-inserter", unit_number=900 + index))
            obs["inventory"]["fast-inserter"] -= 1
        self.builder.ensure_plan.return_value = dict(status="succeeded")
        result = self.rows.step(obs, higher)
        self.assertEqual(result["status"], "succeeded", result)
        self.assertEqual(result["evidence"]["stock_rate_per_minute"], 42)
        self.assertEqual(self.rows.state("pipe")["plan"]["ports"], old["plan"]["ports"])

    def test_higher_rate_extends_in_place_or_blocks_beyond_reserved_slots(self):
        copper = dict(IRON_PORT, item="copper-plate", position={"x": 60.5, "y": 42.5})
        self.board(science=True, ports=(IRON_PORT, copper))
        item = "automation-science-pack"
        self.rows.step(self.obs(), {"item": item, "rate_per_minute": 6})
        before = self.rows.state(item)
        self.assertEqual(before["line"]["spec"]["sub_item"], "iron-gear-wheel")
        self.assertEqual(self.routes.call_count, 2)
        self.rows.step(self.obs(), {"item": item, "rate_per_minute": 9})
        partial = self.rows.state(item)
        self.assertEqual(partial["line"]["stock_rate_per_minute"], 12)
        self.assertEqual(partial["line"]["spec"]["rate_per_minute"], 9)
        self.assertEqual(sorted(c["demand_per_minute"] for c in partial["connections"]), [9, 18])
        result = self.rows.step(self.obs(), {"item": item, "rate_per_minute": 12})
        after = self.rows.state(item)
        self.assertNotIn(result.get("reason"), ("production_row_extension_exceeds_reserved_slots",))
        self.assertEqual(after["line"]["main"]["count"], before["line"]["main"]["count"] + 1)
        self.assertEqual(after["line"]["inputs"], before["line"]["inputs"])
        old = set(map(json.dumps, before["plan"]["entities"]))
        self.assertTrue(old < set(map(json.dumps, after["plan"]["entities"])))
        self.assertEqual(self.routes.call_count, 2)  # no new routes for an in-place extension
        board = json.loads((self.root / "pcb-board.json").read_text(encoding="utf-8"))
        self.assertEqual(board["blocks"][BLOCK_PREFIX + item], after["plan"])
        self.assertEqual(after["line"]["stock_rate_per_minute"], 12)
        self.assertEqual(after["line"]["spec"]["rate_per_minute"], 12)
        claims = [c for c in board["connections"] if c["owner"] == BLOCK_PREFIX + item]
        self.assertEqual(len(claims), 2)
        self.assertEqual({c["item"]: c["demand_per_minute"] for c in claims}, {"iron-plate": 24, "copper-plate": 12})
        tight = json.loads(json.dumps(after))
        tight["line"]["main"]["growth"]["remaining_slots"] = 0
        self.rows.save(item, tight)
        # Beyond the frame: a sibling row (cheaper than a rebuild, row_growth) takes the shortfall.
        # (Before: blocked production_row_extension_exceeds_reserved_slots with a bare site need.)
        request = {"item": item, "rate_per_minute": 18}
        self.rows.step(self.obs(), request)
        sibling = self.rows.state(item)["sibling"]
        self.assertEqual(sibling["key"], item + "__row2")
        self.assertEqual([o["kind"] for o in sibling["options"]], ["sibling", "rebuild"])
        cheaper = sibling["options"][0]["seconds"] < sibling["options"][1]["seconds"]
        self.assertTrue(cheaper, sibling["options"])
        main = self.rows.state(item)
        path = self.root / "pcb-board.json"
        board = json.loads(path.read_text(encoding="utf-8"))
        for port in (dict(IRON_PORT, position={"x": 60.5, "y": 36.5}), dict(copper, position={"x": 60.5, "y": 34.5})):
            board["blocks"]["smelting_district"]["ports"].append(port)  # the sibling's own plate ports
        path.write_text(json.dumps(board), encoding="utf-8")
        from factorio_agent.core.deterministic_builder import FactoryBuilder

        self.builder._occupied_by_plan = FactoryBuilder.__new__(FactoryBuilder)._occupied_by_plan  # two rows' hardware
        self.rows.step(self.obs(self.live(main["plan"], item)), request)  # main proven: the sibling is planned
        twin = self.rows.state(item + "__row2")
        self.assertTrue(twin, "the sibling row is planned")
        self.assertEqual(self.site.allocated[-1][3], BLOCK_PREFIX + item + "__row2")
        both = self.live(main["plan"], item) + [
            dict(e, unit_number=1000 + i) for i, e in enumerate(self.live(twin["plan"], item))
        ]
        done = self.rows.step(self.obs(both), request)
        self.assertEqual(done["status"], "succeeded", done)
        self.assertIn("sibling", done["evidence"])
        self.assertGreaterEqual(done["evidence"]["combined_rated_per_minute"], 18)
        for e in both:
            if e.get("recipe"):
                e["unit_number"] = 42
        self.assertIsNone(self.rows.proof(self.obs(both), request))
        self.assertEqual(self.rows.last_proof_failure["reason"], "production_row_machine_identity_overlap")
        self.assertIsNone(self.rows.proof(self.obs(self.live(main["plan"], item)), request))  # sibling required
        # No sibling site: the need names both changes with their prices.
        from factorio_agent import plan_needs

        blocked = self.rows._frame_need(main, 3, 0, sibling["options"])
        needs = plan_needs.from_result("produce", blocked, {"item": item})
        self.assertEqual(needs["kind"], "site")
        self.assertIn("second automation-science-pack row", needs["change"])
        self.assertIn("rebuild", needs["change"])

    def test_paid_belt_refit_depends_on_remaining_builds_and_measured_plate_margin(self):
        from factorio_agent.row_refit import belt_upgrade

        item = "transport-belt"
        initial = self.obs()
        initial["enabled_recipes"].pop("fast-inserter", None)
        self.rows.step(initial, {"item": item, "rate_per_minute": 2.6})
        state = self.rows.state(item)
        self.rows.save(item, dict(state, phase="verified"))
        obs = self.obs(self.live(state["plan"], item, stock=10))
        obs["enabled_recipes"]["fast-inserter"] = True
        obs["production_rate_measurement"] = dict(
            status="measured", window_game_seconds=120, rates_per_game_minute={item: dict(produced=60)}
        )
        obs["known_project_construction_budget"] = dict(remaining_placement_items={item: 869})
        obs["resource_supply_options"] = {"iron-plate": dict(evidence=dict(net_per_minute=90))}
        offer = belt_upgrade(self.rows, obs)
        self.assertEqual(offer["remaining"], 859)
        self.assertGreater(offer["saved_seconds"], 60)
        self.assertLessEqual(offer["rate"], 120)
        self.assertNotIn("refit", self.rows.state(item))
        obs["resource_supply_options"]["iron-plate"]["evidence"]["net_per_minute"] = 1
        self.assertIsNone(belt_upgrade(self.rows, obs))
        obs["resource_supply_options"]["iron-plate"]["evidence"]["net_per_minute"] = 90
        obs["known_project_construction_budget"]["remaining_placement_items"][item] = 100
        self.assertIsNone(belt_upgrade(self.rows, obs))

    def test_a_higher_rate_the_built_hardware_carries_is_a_re_rate_not_a_frame_limit(self):
        # br-steel2-1114 seed 2121061131: the transport-belt row (two machines at 4% of nameplate,
        # rated 4.4/min at its first request) was refused 8.8 and 17.6/min as beyond its frame.
        item = "transport-belt"
        self.rows.step(self.obs(), {"item": item, "rate_per_minute": 4.4})
        before = self.rows.state(item)
        tight = json.loads(json.dumps(before))
        tight["line"]["main"]["growth"]["remaining_slots"] = 0
        tight["phase"] = "verified"
        self.rows.save(item, tight)
        result = self.rows.step(self.obs(), {"item": item, "rate_per_minute": 17.6})
        self.assertNotEqual(result.get("reason"), "production_row_extension_exceeds_reserved_slots", result)
        after = self.rows.state(item)
        self.assertEqual(after["plan"]["entities"], before["plan"]["entities"])  # nothing new to build
        self.assertEqual(after["requested_rate"], 17.6)
        self.assertEqual(after["line"]["rated_per_minute"], 17.6)
        self.assertEqual(after["rerated"][-1]["rate"], 17.6)

    def test_missing_plate_with_a_bus_drives_one_bus_tap(self):
        self.board(science=True, ports=(), bus={"ports": [], "stations": [], "entities": []})
        tap = SimpleNamespace(state={}, prepare=Mock(return_value={"ok": True, "phase": "stock"}), _save=Mock())
        tap.step = Mock(return_value={"type": "build"})
        self.rows.tap_factory = lambda: tap
        parameters = {"name": "produce-pipe-iron-plate", "item": "iron-plate", "splitter_y": 3.5}
        with patch("factorio_agent.production_rows.tap_parameters", return_value=parameters):
            result = self.rows.step(self.obs(), {"item": "pipe", "rate_per_minute": 30})
        self.assertEqual(result, {"type": "build"})
        tap.prepare.assert_called_once()
        self.assertEqual(tap.state, {"ok": True, "phase": "stock"})
        self.assertFalse(self.rows.path("pipe").exists())

    def test_installed_bus_tap_is_the_preferred_source(self):
        tap_port = {"name": "produce-pipe-iron-plate", "item": "iron-plate", "position": {"x": 90.5, "y": 60.5}}
        self.board(science=True, bus={"ports": [dict(tap_port, facing=4)], "stations": [], "entities": []})
        state = self.rows.prepare(self.obs(), {"item": "pipe", "rate_per_minute": 30})
        self.assertTrue(state["ok"], state)
        self.assertEqual(state["sources"][0]["kind"], "bus_tap")
        self.assertEqual(xy(self.routes.call_args.args[3]), (90.5, 60.5))


if __name__ == "__main__":
    unittest.main()
