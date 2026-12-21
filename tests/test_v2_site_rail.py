"""Rail reservations of the master plan (unload station, trunk, loading stations)."""

import unittest

from factorio_agent.site.fakeworld import make_world
from factorio_agent.site.geometry import Rect
from factorio_agent.site.masterplan import MasterPlan, plan_site
from factorio_agent.site.planmodel import SiteConfig, SiteError
from factorio_agent.site.worldmap import WorldMap

SEEDS = (2, 3, 7, 11)


def blank(half=256):
    world = WorldMap()
    world.mark_surveyed(Rect(-half, -half, half, half))
    return world


def paint(world, rect: Rect, name: str):
    for x, y in rect.tiles():
        world.set_ore(x, y, name, 1500)


def west_outpost_world():
    """Primary patches round the start; the only other patches lie far west."""
    world = blank()
    paint(world, Rect(30, -60, 50, -40), "iron-ore")
    paint(world, Rect(-50, -60, -30, -40), "copper-ore")
    paint(world, Rect(30, 40, 50, 60), "coal")
    paint(world, Rect(-50, 40, -30, 60), "stone")
    paint(world, Rect(-224, -12, -200, 12), "iron-ore")
    paint(world, Rect(-224, 70, -200, 94), "copper-ore")
    return world


class RailPlanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = {}
        for seed in SEEDS:
            world = make_world(seed, size=512)
            cls.cases[seed] = (world, plan_site(world))

    def test_every_seed_has_an_unload_station_or_says_why(self):
        for seed, (world, plan) in self.cases.items():
            with self.subTest(seed=seed):
                station = plan.zone("rail:unload")
                if station is None:
                    self.assertTrue(any(w.startswith("rail:unload") for w in plan.warnings), plan.warnings)
                    continue
                self.assertEqual(plan.validate(world), [])
                smelting = plan.zone("smelting")
                ore = smelting.port("ore", "in")
                self.assertEqual(ore.side, station.growth)
                self.assertNotEqual(ore.side, smelting.output_side)
                feeder_sides = {p.side for p in smelting.ports if p.role == "in" and p.material != "ore"}
                if ore.side in feeder_sides:
                    # Sharing an edge is allowed when no free edge can host the
                    # station (all taken, or the free one has no room); the plan
                    # must then say so.
                    self.assertTrue(any("shares the" in w for w in plan.warnings), plan.warnings)
                config = plan.config
                self.assertEqual(
                    sorted((station.rect.width, station.rect.height)),
                    [config.rail_unload_width, config.rail_unload_length],
                )
                for zone in plan.zones:
                    if zone.name != "rail:unload":
                        self.assertFalse(zone.rect.intersects(station.rect), zone.name)

    def test_trunk_reaches_the_boundary_or_says_why(self):
        for seed, (_world, plan) in self.cases.items():
            with self.subTest(seed=seed):
                if plan.zone("rail:unload") is None:
                    continue
                trunk = plan.corridor("rail:trunk")
                if trunk is None:
                    self.assertTrue(any(w.startswith("rail:trunk") for w in plan.warnings), plan.warnings)
                    continue
                self.assertLessEqual(len(trunk.segments), 2)
                self.assertTrue(all(min(s.rect.width, s.rect.height) == 8 for s in trunk.segments))

    def test_district_allocation_never_takes_rail_land(self):
        for seed, (world, plan) in self.cases.items():
            with self.subTest(seed=seed):
                rail = [z.rect for z in plan.zones if z.kind in ("rail", "outpost")]
                rail += list(plan.corridor("rail:trunk").rects) if plan.corridor("rail:trunk") else []
                shuttle = plan.corridor("corridor:rail:shuttle")
                if shuttle:
                    rail.extend(shuttle.rects)
                for index in range(40):
                    try:
                        block = plan.allocate(world, "x", 24, plan.district_depth, name=f"b{index}")
                    except SiteError:
                        break
                    self.assertFalse(any(block.rect.intersects(r) for r in rail), block)
                self.assertEqual(plan.validate(world), [])

    def test_rail_data_round_trips(self):
        _world, plan = self.cases[7]
        again = MasterPlan.from_json(plan.to_json())
        self.assertEqual(again.to_dict(), plan.to_dict())
        self.assertIn("rail:unload", plan.summary())


class RailDirectionTests(unittest.TestCase):
    def test_station_transfers_and_grid_in_every_orientation(self):
        from factorio_agent.site.freight import _station, FORWARD
        from factorio_agent.site.geometry import plan_rect
        from factorio_agent.site.planzones import Zone

        for side in "NESW":
            for loading in (False, True):
                with self.subTest(side=side, loading=loading):
                    rect = Rect(-21, -5, 19, 7) if side in "EW" else Rect(-5, -21, 7, 19)
                    zone = Zone("rail", "terminal", rect)
                    plan = _station(zone, side, rect, "iron-ore", loading=loading)
                    self.assertIsNotNone(plan)
                    rows = plan["entities"]
                    points = {}
                    for row in rows:
                        for tile in plan_rect(row).tiles():
                            self.assertNotIn(tile, points)
                            self.assertTrue(rect.contains(*tile))
                            points[tile] = row["name"]
                        if row["name"] == "straight-rail":
                            self.assertTrue(all(v % 2 == 1 for v in row["position"].values()))
                            self.assertEqual(row["direction"], 4 if side in "EW" else 0)
                    self.assertEqual(plan["required_items"]["rail"], 19)
                    self.assertEqual(plan["required_items"]["iron-chest"], 4)
                    self.assertEqual(plan["required_items"].get("inserter", 0), 0 if loading else 2)
                    self.assertEqual(plan["ports"][0]["direction"], "input" if loading else "output")
                    for arm in rows:
                        if arm["name"] not in ("inserter", "fast-inserter"):
                            continue
                        dx, dy = FORWARD[arm["direction"]]
                        x, y = int(arm["position"]["x"] // 1), int(arm["position"]["y"] // 1)
                        pickup, drop = points[x + dx, y + dy], points[x - dx, y - dy]
                        if arm["name"] == "inserter":
                            self.assertEqual((pickup, drop), ("transport-belt", "straight-rail"))
                        else:
                            order = ["transport-belt", "iron-chest", "straight-rail"]
                            if not loading:
                                order.reverse()
                            self.assertEqual(order.index(drop) - order.index(pickup), 1)

    def test_shuttle_station_preserves_feeders_when_long_tracks_are_blocked(self):
        from factorio_agent.site.planbuild import Draft
        from factorio_agent.site.planrail import plan_unload
        from factorio_agent.site.planzones import Zone
        from factorio_agent.site.tilegrid import Occupancy, TileGrid

        world = blank(96)
        smelter = Zone("smelting", "smelting", Rect(-24, -24, 24, 24), "W", "W", "E")
        occupancy = Occupancy(TileGrid(world))
        occupancy.taken.extend(
            [
                smelter.rect,
                Rect(-96, -96, 96, -24),
                Rect(-96, 24, 96, 96),
                Rect(-96, -24, -64, 24),
                Rect(-64, -24, -24, -6),
                Rect(-64, 6, -24, 24),
            ]
        )
        draft = Draft(world=world, config=SiteConfig(), start=(0, 0), occupancy=occupancy, zones={"smelting": smelter})
        plan_unload(draft)
        self.assertEqual(draft.zones["rail:unload"].rect, Rect(-64, -6, -24, 6))
        self.assertEqual(draft.zones["smelting"].port("ore", "in").side, "W")
        self.assertTrue(any("one-wagon" in w for w in draft.warnings))

    def test_quarter_turns_match_both_hands_and_rotations(self):
        from factorio_agent.site.freight import _turn

        for side, x, directions in [(4, 1, [6, 6, 0, 0]), (12, -1, [12, 12, 2, 2])]:
            offsets = [(-11 * x, 0), (-6 * x, 2), (-2 * x, 6), (0, 11)]
            for rotation in range(0, 16, 4):
                rows = list(_turn(-7, 11, (side + rotation) % 16, (8 + rotation) % 16))
                self.assertEqual([r["direction"] for r in rows], [(d + rotation) % 16 for d in directions])
                self.assertEqual([r["position"] for r in rows], [dict(x=-7 + a, y=11 + b) for a, b in offsets])
                self.assertEqual([r["name"] for r in rows], ["curved-rail-" + k for k in "abba"])
                offsets = [(-b, a) for a, b in offsets]

    def test_direct_line_and_short_station_guard(self):
        from factorio_agent.site.freight import _connect
        from factorio_agent.site.planzones import Segment

        start = dict(approach=dict(x=1, y=3), required_items={"rail": 12})
        end = dict(approach=dict(x=11, y=3))
        legs = [Segment(Rect(2, 0, 10, 8), "E")]
        self.assertEqual([r["position"]["x"] for r in _connect(start, end, legs)], [3, 5, 7, 9])
        end["approach"]["y"] = 5
        self.assertIsNone(_connect(start, end, legs))
        legs.append(Segment(Rect(10, 0, 18, 32), "S"))
        self.assertIsNone(_connect(start, end, legs))

    def test_island_reserves_direct_outpost_shuttle_without_boundary_exit(self):
        world = west_outpost_world()
        paint(world, Rect(-137, -175, -115, -151), "coal")
        for v in range(-256, 256):
            for x, y in ((v, -256), (v, 255), (-256, v), (255, v)):
                world.set_terrain(x, y, "water")
        plan = plan_site(world)
        self.assertIsNone(plan.corridor("rail:trunk"))
        shuttle = plan.corridor("corridor:rail:shuttle")
        self.assertEqual(shuttle.target, "rail:load:coal:1")
        self.assertEqual(len(shuttle.segments), 3)
        self.assertEqual(plan.validate(world), [])
        self.assertEqual(MasterPlan.from_json(plan.to_json()).corridor(shuttle.name), shuttle)
        pair = plan.freight_stations()
        self.assertEqual(pair["required_items"]["train-stop"], 2)
        self.assertEqual(pair["required_items"]["fast-inserter"], 16)
        self.assertEqual(pair["resource"], "coal")
        rows = pair["track"] + pair["load"]["entities"] + pair["unload"]["entities"]
        rails = [row for row in rows if row.get("item") == "rail"]
        self.assertEqual(len({tuple(r["position"].values()) for r in rails}), len(rails))
        self.assertEqual(sum(r["name"].startswith("curved") for r in rails), 8)
        self.assertEqual(pair["required_items"]["rail"], len(rails) + 16)
        from factorio_agent.site.freight import feeder_obstacles

        stations, track = feeder_obstacles(plan)
        self.assertTrue(stations.isdisjoint(track))
        self.assertTrue(track)
        for end in ("load", "unload"):
            for port in pair[end]["ports"]:
                self.assertIn((port["position"]["x"], port["position"]["y"]), stations)
        for row in pair["track"]:
            x, y = row["position"]["x"], row["position"]["y"]
            self.assertIn((x + 0.5, y + 0.5), track)
        self.assertEqual(MasterPlan.from_json(plan.to_json()).freight_stations(), pair)
        self.assertIn("station materials", plan.summary())
        for leg in shuttle.rects:
            self.assertTrue(all(world.reserved_by(x, y) and not world.resource_at(x, y) for x, y in leg.tiles()))

    def test_shuttle_and_boundary_trunk_keep_independent_land_and_crossings(self):
        world = west_outpost_world()
        plan = plan_site(world)
        trunk = plan.corridor("rail:trunk")
        shuttle = plan.corridor("corridor:rail:shuttle")
        self.assertIsNotNone(trunk)
        self.assertIsNotNone(shuttle)
        self.assertTrue(plan.freight_stations()["track"])
        self.assertFalse(any(a.intersects(b) for a in trunk.rects for b in shuttle.rects))
        self.assertEqual(plan.validate(world), [])
        from dataclasses import replace

        crossings = (
            {"corridor": "iron", "rect": [0, 0, 1, 1]},
            {"corridor": "coal", "rect": [1, 2, 3, 4], "rail": shuttle.name},
        )
        restored = MasterPlan.from_json(replace(plan, rail_crossings=crossings).to_json())
        self.assertIn("rail:trunk crosses iron", restored.summary())
        self.assertIn("corridor:rail:shuttle crosses coal", restored.summary())
        self.assertEqual(restored.freight_stations(), plan.freight_stations())

    def test_trunk_leaves_towards_the_western_outposts(self):
        world = west_outpost_world()
        plan = plan_site(world)
        self.assertEqual(plan.validate(world), [])
        trunk = plan.corridor("rail:trunk")
        self.assertIsNotNone(trunk, plan.warnings)
        self.assertEqual(trunk.segments[-1].direction, "W")
        self.assertEqual(trunk.segments[-1].rect.x0, world.bounds().x0)
        names = {z.name for z in plan.zones}
        self.assertIn("mining:iron-ore:1", names)
        self.assertIn("rail:load:iron-ore:1", names)
        station = plan.zone("rail:load:iron-ore:1").rect
        self.assertEqual(sorted((station.width, station.height)), [16, 56])
        self.assertFalse(any(world.resource_at(x, y) for x, y in station.tiles()))

    def test_small_patches_get_no_outpost(self):
        world = west_outpost_world()
        plan = plan_site(world, config=SiteConfig(rail_outpost_min_tiles=10_000))
        self.assertFalse(any(z.kind == "outpost" for z in plan.zones))


if __name__ == "__main__":
    unittest.main()
