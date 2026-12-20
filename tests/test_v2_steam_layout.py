"""Next steam bank geometry derived from the first plant's saved plan."""

from types import SimpleNamespace
import unittest
from unittest.mock import patch

from factorio_agent.board import entity
from factorio_agent.core.deterministic_builder import FactoryBuilder, _plan
from factorio_agent.core.factory_templates import DIRECTIONS, build_template, coal_entry_detour, route_orthogonal
from factorio_agent.site.geometry import Rect
from factorio_agent.steam_layout import (
    adjacent_layouts,
    canonical_point,
    fluid_conflicts,
    next_bank_tiles,
    overlaps,
    plant_frame,
    rank_variants,
    tiles,
    water_connected,
    world_point,
)
from factorio_agent.steam_siting import candidate_layouts

ANCHOR = {"x": 10.5, "y": 20.5}


def plant(rotation, entry="south", inlet="south"):
    """A first plant as ``_choose_power_plan`` saves it, with its water inlet line.

    ``inlet`` is the canonical side the pump line arrives from: "south" leaves
    both row ends free, "west" runs along the row and blocks the western end.
    """
    bank = build_template("steam_bank", anchor=ANCHOR, rotation=rotation, coal_entry=entry)
    frame = {"rotation": rotation, "anchor": ANCHOR}
    if inlet == "south":
        line = [(-4, y) for y in range(2, 7)]
    else:
        line = [(x, 1) for x in range(-13, -4)]
    pipes = [entity("pipe", *world_point(frame, x, y)) for x, y in line]
    return frame, _plan(bank["entities"] + pipes, bank["ports"], template="starter_power")


def feed_from_east(frame):
    """The first coal feed running along the stub row from the canonical east."""
    direction = (12 + frame["rotation"]) % 16
    belts = [entity("transport-belt", *world_point(frame, x, 3), direction) for x in range(5, 21)]
    return _plan(belts, [], template="dedicated_coal_feed")


def boiler(rows):
    return next(e for e in rows if e["name"] == "boiler")


class FrameTests(unittest.TestCase):
    def test_frame_recovers_rotation_and_anchor_for_every_rotation(self):
        for rotation in DIRECTIONS:
            frame, power = plant(rotation)
            found = plant_frame(power)
            self.assertEqual(found["rotation"], rotation)
            self.assertEqual(found["anchor"], ANCHOR)
            self.assertEqual(found["indices"], [0])

    def test_saved_live_map_plant_matches_the_template_frame(self):
        # factory-builder.json of eval-1000868986: boiler west-facing at (57.0, 23.5).
        power = {"entities": [entity("boiler", 57.0, 23.5, 12)]}
        found = plant_frame(power)
        self.assertEqual(found["anchor"], {"x": 56.5, "y": 23.5})
        self.assertEqual(world_point(found, -4, 1), (57.5, 27.5))

    def test_off_grid_boiler_is_not_a_template_plant(self):
        power = {"entities": [entity("boiler", 1.5, 1, 0), entity("boiler", 6.5, 1, 0)]}
        self.assertIsNone(plant_frame(power))

    def test_canonical_point_inverts_world_point(self):
        frame = {"rotation": 4, "anchor": ANCHOR}
        self.assertEqual(canonical_point(frame, *world_point(frame, 8, 0.5)), (8, 0.5))


class AdjacentBankTests(unittest.TestCase):
    def test_next_bank_on_both_sides_for_every_rotation(self):
        for rotation in DIRECTIONS:
            frame, power = plant(rotation)
            layouts = {
                layout["side"]: layout for layout in adjacent_layouts(plant_frame(power), power, power["entities"])
            }
            self.assertEqual(set(layouts), {1, -1}, rotation)
            old = boiler(power["entities"])
            for side, layout in layouts.items():
                self.assertEqual(layout["index"], side)
                for found in layout["variants"]:
                    new = found["boiler"]
                    self.assertEqual(new["direction"], rotation)
                    self.assertEqual((new["position"]["x"], new["position"]["y"]), world_point(frame, 8 * side, 0.5))
                    self.assertFalse(overlaps(found["entities"], power["entities"]))
                    self.assertFalse(tiles(found["entities"]) & tiles(power["entities"]))
                    self.assertTrue(water_connected(power["entities"] + found["entities"], old, new))
                    self.assertEqual(fluid_conflicts(found["entities"], power["entities"]), [])
            # The western end's east stub would cross the inlet line.
            self.assertNotIn("east", [v["entry"] for v in layouts[-1]["variants"]])
            self.assertEqual([v["entry"] for v in layouts[1]["variants"]], ["west", "east", "south"])

    def test_bridge_is_the_two_pipes_between_the_boilers(self):
        frame, power = plant(8)
        layout = next(x for x in adjacent_layouts(plant_frame(power), power, power["entities"]) if x["side"] == 1)
        pipes = {
            (e["position"]["x"], e["position"]["y"]) for e in layout["variants"][0]["entities"] if e["name"] == "pipe"
        }
        self.assertLessEqual({world_point(frame, 2, 1), world_point(frame, 3, 1)}, pipes)

    def test_without_the_bridge_the_audit_finds_no_shared_water(self):
        _, power = plant(0)
        layout = adjacent_layouts(plant_frame(power), power, power["entities"])[0]
        found = layout["variants"][0]
        cut = [e for e in found["entities"] if e["name"] != "pipe"]
        self.assertFalse(water_connected(power["entities"] + cut, boiler(power["entities"]), found["boiler"]))

    def test_coal_stub_faces_the_source(self):
        for rotation in DIRECTIONS:
            frame, power = plant(rotation)
            layouts = {x["side"]: x for x in adjacent_layouts(plant_frame(power), power, power["entities"])}
            cases = [(1, (40, 3), "east"), (1, (8, 40), "south"), (-1, (-40, 3), "west"), (-1, (-8, 40), "south")]
            for side, (cx, cy), wanted in cases:
                x, y = world_point(frame, cx, cy)
                origin = {"x": x, "y": y}
                best = rank_variants(layouts[side]["variants"], origin)[0]
                self.assertEqual(best["entry"], wanted, (rotation, side, wanted))
                port = best["coal_port"]
                manhattan = abs(port["position"]["x"] - x) + abs(port["position"]["y"] - y)
                self.assertEqual(coal_entry_detour(port, origin), manhattan)

    def test_coal_feed_on_one_end_leaves_the_other_end(self):
        frame, power = plant(4, entry="east")
        feed = feed_from_east(frame)
        layouts = adjacent_layouts(plant_frame(power), power, power["entities"] + feed["entities"])
        self.assertEqual([x["side"] for x in layouts], [-1])

    def test_next_bank_tiles_hold_the_free_end_only(self):
        # Inlet along the row (the live maps: the pump line takes the western end).
        frame, power = plant(4, entry="east", inlet="west")
        slot = next_bank_tiles(power)
        east = next(x for x in adjacent_layouts(plant_frame(power), power, power["entities"]) if x["side"] == 1)
        self.assertEqual(
            slot, set().union(*(tiles(v["entities"]) for v in east["variants"])) - tiles(power["entities"])
        )
        self.assertFalse(slot & tiles(power["entities"]))
        # The coal feed of the live maps runs through it; that is what other planners now avoid.
        self.assertTrue(slot & tiles(feed_from_east(frame)["entities"]))
        self.assertEqual(
            next_bank_tiles({"entities": [entity("boiler", 1.5, 1, 0), entity("boiler", 6.5, 1, 0)]}), set()
        )

    def test_pipe_touching_an_engine_is_a_fluid_conflict(self):
        frame, power = plant(0)
        engine = next(e for e in power["entities"] if e["name"] == "steam-engine")
        x, y = engine["position"]["x"] + 2, engine["position"]["y"]
        self.assertTrue(fluid_conflicts([entity("pipe", x, y)], power["entities"]))


def fake_route(source, destination, name, reserved, margin=12):
    occupied = FactoryBuilder.__new__(FactoryBuilder)._occupied_by_plan(reserved)
    occupied -= {(source["x"], source["y"]), (destination["x"], destination["y"])}
    bounds = {
        "min_x": min(source["x"], destination["x"]) - margin,
        "max_x": max(source["x"], destination["x"]) + margin,
        "min_y": min(source["y"], destination["y"]) - margin,
        "max_y": max(source["y"], destination["y"]) + margin,
    }
    return route_orthogonal(source, destination, occupied=occupied, bounds=bounds)


class FallbackTests(unittest.TestCase):
    def test_water_route_exclusions_match_fluid_audit_for_all_plant_rotations(self):
        from factorio_agent.steam_siting import _unsafe_water_tiles
        from factorio_agent.steam_layout import water_tiles

        for direction in DIRECTIONS:
            _, power = plant(direction)
            machines = [e for e in power["entities"] if e["name"] in ("boiler", "steam-engine", "offshore-pump")]
            occupied = tiles(machines)
            blocked = _unsafe_water_tiles(machines)
            candidates = {(x + dx, y + dy) for x, y in occupied for dx, dy in DIRECTIONS.values()} - occupied
            for x, y in candidates:
                pipe = entity("pipe", x + 0.5, y + 0.5)
                self.assertEqual((x, y) in blocked, bool(fluid_conflicts([pipe], machines)), (direction, x, y))
            self.assertFalse(water_tiles(boiler(machines)) & blocked)

    def setUp(self):
        self.frame, self.power = plant(0, entry="east", inlet="west")
        self.feed = feed_from_east(self.frame)
        self.builder = SimpleNamespace(state={"power_plan": self.power, "coal_plan": self.feed}, route=fake_route)
        self.obs = {"world_id": "w", "entities": []}

    def layouts(self, site, rects):
        board = {"world_id": "w", "blocks": {}}
        with (
            patch("factorio_agent.steam_siting.preflight", return_value={"ok": True, "clear_obstacles": []}),
            patch("factorio_agent.steam_siting.free_sites", return_value=rects) as sites,
        ):
            found = list(candidate_layouts(None, self.builder, self.obs, site, board))
        return found, sites

    def test_remote_water_run_excludes_empty_corner_but_protects_bank_and_every_pipe(self):
        from factorio_agent.steam_siting import _bank_area, reserved_area

        bank = [entity("boiler", 10.5, 10, 0), entity("small-electric-pole", 14.5, 10.5)]
        pipes = [entity("pipe", 8.5, y + 0.5) for y in range(4, 11)]
        rows = bank + pipes
        corner = [[[12, 4], [15, 7]]]
        self.assertEqual(_bank_area(rows, corner, True), reserved_area(bank))
        self.assertIsNone(_bank_area(rows, corner, False))
        self.assertIsNone(_bank_area(rows, [[[8, 6], [9, 7]]], True))
        self.assertIsNone(_bank_area(rows, [[[12, 10], [13, 11]]], True))

    def test_both_ends_blocked_uses_a_free_site_with_its_own_water_run(self):
        site = SimpleNamespace(world=lambda world_id: object())
        found, sites = self.layouts(site, [Rect(40, 10, 49, 28)])
        self.assertEqual(len(found), 1)
        layout = found[0]
        self.assertEqual(layout["kind"], "degraded_free_site")
        self.assertEqual(sites.call_args.args[2:], (9, 18))
        old = boiler(self.power["entities"])
        known = self.power["entities"] + self.feed["entities"]
        for found in layout["variants"]:
            self.assertEqual(found["boiler"]["direction"], 0)
            self.assertFalse(overlaps(found["entities"], known))
            self.assertTrue(water_connected(known + found["entities"], old, found["boiler"]))
        self.assertLessEqual(layout["water_run_tiles"], 32)

    def test_without_a_site_service_nothing_is_offered(self):
        found, _ = self.layouts(None, [])
        self.assertEqual(found, [])

    def test_water_joins_beside_an_inlet_pipe_when_the_boilers_free_connection_is_taken(self):
        # Seed 1277653921: the plant's one free water connection faced its own coal feed.
        from factorio_agent.steam_layout import water_tiles
        from factorio_agent.steam_siting import water_sources

        old = boiler(self.power["entities"])
        free = sorted(water_tiles(old) - tiles(self.power["entities"]))
        self.assertEqual(len(free), 1)
        plug = entity("wooden-chest", free[0][0] + 0.5, free[0][1] + 0.5)
        self.builder.state["coal_plan"] = _plan(self.feed["entities"] + [plug], [], template="dedicated_coal_feed")
        known = self.power["entities"] + self.feed["entities"] + [plug]
        sources = water_sources([old], known)
        self.assertNotIn(free[0], {t for _, t in sources})
        self.assertTrue(sources)  # beside the pump-to-boiler pipes
        site = SimpleNamespace(world=lambda world_id: object())
        found, _ = self.layouts(site, [Rect(-4, 24, 5, 42)])  # south of the inlet line
        self.assertEqual([x["kind"] for x in found], ["degraded_free_site"])
        self.assertLessEqual(found[0]["water_run_tiles"], 32)
        for variant in found[0]["variants"]:
            self.assertFalse(overlaps(variant["entities"], known))
            self.assertFalse(fluid_conflicts(variant["entities"], known))
            self.assertTrue(water_connected(known + variant["entities"], old, variant["boiler"]))

    def test_wide_retry_yields_original_orientation_before_surveying_other_turns(self):
        from factorio_agent import remedy

        site = SimpleNamespace(world=lambda world_id: object())
        with (
            remedy.applied({"steam_fallback_sites": 12}),
            patch("factorio_agent.steam_siting.preflight", return_value={"ok": True, "clear_obstacles": []}),
            patch("factorio_agent.steam_siting.free_sites", side_effect=[[Rect(40, 10, 49, 28)], [], [], []]) as sites,
        ):
            layouts = candidate_layouts(None, self.builder, self.obs, site, {"world_id": "w", "blocks": {}})
            self.assertEqual(next(layouts)["kind"], "degraded_free_site")
            self.assertEqual(sites.call_count, 1)
            self.assertEqual(list(layouts), [])
            self.assertEqual(sites.call_count, 4)

    def test_rejections_are_counted_and_the_remedy_widens_the_search(self):
        from factorio_agent import remedy
        from factorio_agent import steam_siting

        site = SimpleNamespace(world=lambda world_id: object())
        rejected = {}
        board = {"world_id": "w", "blocks": {}}
        with (
            patch("factorio_agent.steam_siting.preflight", return_value={"ok": True, "clear_obstacles": []}),
            patch("factorio_agent.steam_siting.free_sites", return_value=[]) as sites,
        ):
            self.assertEqual(list(candidate_layouts(None, self.builder, self.obs, site, board, rejected)), [])
            self.assertEqual(sites.call_args.kwargs["limit"], steam_siting.FALLBACK_SITES)
            rung = next(r for r in remedy.RELAXATIONS["steam_expansion"] if r.name == "site:wider_steam_search")
            with remedy.applied(dict(rung.options, steam_fallback_sites=99)):
                list(candidate_layouts(None, self.builder, self.obs, site, board))
                self.assertEqual(steam_siting._limits(), (64, steam_siting.FALLBACK_SITES_LIMIT))
            self.assertEqual(sites.call_args.kwargs["limit"], steam_siting.FALLBACK_SITES_LIMIT)
            self.assertEqual(sites.call_count, 5)  # normal orientation, then all four for the wider search
        self.assertEqual(rejected.get("degraded_free_site:no_free_site"), 1)
        self.assertIn("adjacent_bank:slot_meets_known_hardware_or_water", rejected)


if __name__ == "__main__":
    unittest.main()
