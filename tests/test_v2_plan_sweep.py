"""Offline planner sweep (factorio_agent.plan_sweep): a few seeds, failure counts pinned as upper bounds.

The bounds are the CURRENT failures of these seeds. A planner change that fails more seeds
fails this test; an improvement must lower the bound here (python -B tools/plan_sweep.py
--seeds <SEEDS> prints the counts).
"""

import json
import unittest

from factorio_agent import plan_sweep as ps

FULL = (3,)  # the whole pipeline (about 5 s per seed)
EARLY = (0, 1, 2)  # master plan and mining banks only (about 1 s per seed)
# Upper bounds of failed seeds per stage (stages not listed: 0).
BOUNDS = {}

_ROWS = None


def rows():
    global _ROWS
    if _ROWS is None:
        _ROWS = ps.sweep(FULL) + ps.sweep(EARLY, upto="mine")
    return _ROWS


class RouteSurveyTests(unittest.TestCase):
    def test_only_surface_belts_cross_without_a_pipe_witness(self):
        from factorio_agent.board import entity
        from factorio_agent.site.worldmap import WorldMap, Rect

        world = WorldMap()
        world.mark_surveyed(Rect(0, 0, 32, 32))
        game = ps.OfflineGame(".", world, ps._builder())
        names = ["transport-belt", "underground-belt", "pipe", "splitter"]
        game.set_entities([dict(entity(name, x + 0.5, 0.5, 4), unit_number=x) for x, name in enumerate(names, 1)])
        args = dict(
            bounds=dict(min_x=0.5, max_x=5.5, min_y=0.5, max_y=0.5),
            source=dict(position=dict(x=0.5, y=0.5)),
            destination=dict(position=dict(x=5.5, y=0.5)),
        )
        self.assertEqual([p["x"] for p in game._route_survey(args)["blocked"]], [2.5, 3.5, 4.5])
        self.assertEqual([p["x"] for p in game._route_survey(dict(args, ignored=[2]))["blocked"]], [3.5, 4.5])


class PoleSurveyTests(unittest.TestCase):
    def test_power_hops_avoid_water_ore_reservations_and_unseen_land(self):
        from factorio_agent.board import entity
        from factorio_agent.power_grid import plan_connection
        from factorio_agent.site.worldmap import WorldMap, Rect, WATER

        world = WorldMap()
        world.mark_surveyed(Rect(0, 0, 32, 32))
        world.set_terrain(4, 0, WATER)
        world.set_ore(8, 0, "iron-ore", 1000)
        builder = ps._builder()
        game = ps.OfflineGame(".", world, builder)
        source = dict(entity("small-electric-pole", 0.5, 0.5), electric_network_id=1, unit_number=1)
        belt = entity("transport-belt", 12.5, 0.5, 4)
        game.set_entities([source, belt])
        points = [dict(x=x + 0.5, y=0.5) for x in (0, 4, 8, 12, 16, 20, 32)]
        zone = dict(area=[[16, 0], [17, 1]], resource="iron-ore")
        args = dict(points=points, zones=[zone], goal=points[2], mining_goal=None)
        self.assertEqual(game._pole_survey(args)["clear"], [1, 6])
        args.update(mining_goal=dict(mining_resource="iron-ore"))
        self.assertEqual(game._pole_survey(args)["clear"], [1, 3, 6])
        engine = dict(name="steam-engine", electric_network_id=1, energy=1)
        obs = dict(world_id="w", entities=[source, engine, belt])
        plan = plan_connection(game, builder, obs, points[5])
        self.assertTrue(plan["ok"], plan.get("reason"))
        self.assertEqual(game.unsupported, {})
        self.assertFalse(any(e["position"] in points[1:4] for e in plan["entities"]))
        self.assertFalse(plan_connection(game, builder, obs, points[-1])["ok"])


class PlanSweepGateTests(unittest.TestCase):
    def test_failure_counts_do_not_grow(self):
        counts = ps.failure_counts(rows())
        for stage, failed in counts.items():
            with self.subTest(stage=stage):
                self.assertLessEqual(failed, BOUNDS.get(stage, 0), [r["stages"].get(stage) for r in rows()])

    def test_every_stage_ran_or_was_skipped_for_a_named_reason(self):
        for row in rows()[: len(FULL)]:
            for stage in ps._order():
                self.assertIn(stage, row["stages"], (row["seed"], stage))
        for row in rows():
            for entry in row["stages"].values():
                if entry["ok"] is None:
                    self.assertTrue(entry["reason"].startswith("skipped: "))
                elif not entry["ok"]:
                    self.assertTrue(entry["reason"])

    def test_same_seed_same_row(self):
        def plain(row):
            row = json.loads(json.dumps({k: v for k, v in row.items() if k not in ("seconds", "_sweep")}))
            for entry in row["stages"].values():
                entry.pop("seconds", None)
            return row

        first = next(r for r in rows() if r["seed"] == EARLY[1] and "smelting_district" not in r["stages"])
        self.assertEqual(plain(first), plain(ps.run_seed(EARLY[1], upto="mine")))

    def test_report_names_the_coverage_gaps(self):
        text = ps.report(ps.aggregate(rows()))
        self.assertIn("not offline-capable", text)
        self.assertIn("tidiness per seed", text)

    def test_block_list_matches_the_core_builders(self):
        names = tuple(name for name, _spec in ps._core_builders(ps.load_catalog()))
        self.assertEqual(names, ps._CORE_NAMES)

    def test_offline_game_answers_unknown_queries_as_unsupported(self):
        game = ps.OfflineGame(".", None, ps._builder())
        self.assertEqual(game.query("return {ok=true,foo=s.bar}")["reason"], "offline_query_unsupported")
        self.assertEqual(sum(game.unsupported.values()), 1)
        self.assertEqual(game.query(ps_max_span())["max_span"], ps.MAX_SPAN)


def ps_max_span():
    from factorio_agent.planned_tap import MAX_SPAN_LUA

    return MAX_SPAN_LUA


if __name__ == "__main__":
    unittest.main()
