import json
import unittest
from types import SimpleNamespace
from factorio_agent.board import entity
from factorio_agent.routing import route_trunks, expand, metrics
from factorio_agent.transport import compile_crossings, underground_proof, plan_connection
from factorio_agent.power_layout import V2FactoryBuilder


class LayeredCorridorTests(unittest.TestCase):
    def test_unbuilt_track_requires_buried_span_and_clear_mouths(self):
        game = SimpleNamespace(query=lambda _: {"ok": True, "blocked": [], "max_span": 5})
        geometry = V2FactoryBuilder.__new__(V2FactoryBuilder)
        builder = SimpleNamespace(_occupied_by_plan=geometry._occupied_by_plan, can_place=lambda _: {"ok": True})
        a = {"item": "iron-ore", "position": {"x": 0.5, "y": 0.5}, "facing": 4}
        b = dict(a, position={"x": 16.5, "y": 0.5})
        obs = {"world_id": "w", "entities": []}
        rail = {(x + 0.5, y + 0.5) for x in (7, 8) for y in range(-12, 13)}
        route = plan_connection(game, builder, obs, a, b, tunnel_under=rail)
        self.assertTrue(route["ok"])
        self.assertEqual(len(route["underground_pairs"]), 1)
        pair = route["underground_pairs"][0]
        self.assertEqual(tuple(pair["input"]), (6.5, 0.5))
        self.assertEqual(tuple(pair["output"]), (9.5, 0.5))
        rail.update((x + 0.5, y + 0.5) for x in (9, 10, 11) for y in range(-12, 13))
        self.assertFalse(plan_connection(game, builder, obs, a, b, tunnel_under=rail)["ok"])

    def test_index_keeps_side_feed_even_when_an_aligned_belt_also_feeds_the_start(self):
        from factorio_agent.transport import _compile_crossings, _crossing_index

        aligned = entity("transport-belt", -0.5, 0.5, 4)
        side = entity("transport-belt", 0.5, -0.5, 8)
        self.assertTrue(compile_crossings(self.route(), [aligned])["ok"])
        for belts in ([aligned, side], [side, aligned]):
            index = _crossing_index(belts, [])
            self.assertEqual(
                _compile_crossings(self.route(), index, 5)["reason"], "foreign_surface_belt_would_feed_route"
            )
            clear = route_trunks((0.5, 3.5), (10.5, 3.5), start_direction=4, end_direction=4)
            self.assertTrue(_compile_crossings(clear, index, 5)["ok"])

    def route(self):
        return route_trunks((0.5, 0.5), (10.5, 0.5), start_direction=4, end_direction=4)

    def test_perpendicular_crossing_preserves_foreign_belt_and_pairs_mouths(self):
        foreign = entity("transport-belt", 5.5, 0.5, 0)
        plan = compile_crossings(self.route(), [foreign])
        self.assertTrue(plan["ok"])
        self.assertEqual(plan["required_items"], {"transport-belt": 8, "underground-belt": 2})
        self.assertNotIn(foreign["position"], [e["position"] for e in plan["entities"]])
        self.assertEqual(plan["underground_pairs"][0]["span"], 2)
        self.assertEqual(plan, json.loads(json.dumps(plan)))

    def test_parallel_surface_belt_is_not_silently_reused(self):
        self.assertFalse(compile_crossings(self.route(), [entity("transport-belt", 5.5, 0.5, 4)])["ok"])

    def test_generic_underground_crossing_does_not_side_load_a_mouth_or_change_the_exit(self):
        def route(vertices, last_direction):
            points = expand(vertices)
            segments = []
            vectors = {0: (0, -1), 4: (1, 0), 8: (0, 1), 12: (-1, 0)}
            for i, p in enumerate(points):
                direction = (
                    last_direction
                    if i == len(points) - 1
                    else next(d for d, v in vectors.items() if v == (points[i + 1][0] - p[0], points[i + 1][1] - p[1]))
                )
                segments.append({"position": {"x": p[0], "y": p[1]}, "direction": direction})
            return {"ok": True, "segments": segments, "metrics": metrics(points)}

        entering = route([(0.5, 0.5), (2.5, 0.5), (2.5, -4.5)], 0)
        exiting = route([(0.5, 0.5), (5.5, 0.5), (5.5, 2.5)], 8)
        self.assertFalse(compile_crossings(entering, [entity("transport-belt", 2.5, -0.5, 4)])["ok"])
        self.assertFalse(compile_crossings(exiting, [entity("transport-belt", 4.5, 0.5, 0)])["ok"])

    def test_close_crossings_share_one_tunnel_without_overlapping_mouths(self):
        plan = compile_crossings(
            self.route(), [entity("transport-belt", 3.5, 0.5, 0), entity("transport-belt", 5.5, 0.5, 0)]
        )
        self.assertTrue(plan["ok"])
        self.assertEqual(len(plan["underground_pairs"]), 1)
        self.assertEqual(plan["underground_pairs"][0]["span"], 4)

    def test_fixed_ports_allow_source_input_and_destination_continuation(self):
        plan = compile_crossings(
            self.route(), [entity("transport-belt", -0.5, 0.5, 4), entity("transport-belt", 11.5, 0.5, 4)]
        )
        self.assertTrue(plan["ok"])

    def test_nearby_pole_can_be_escaped_without_a_maze_route(self):
        blockers = {(-45.5, 18.5), (-42.5, 12.5), (-48.5, 2.5), (-51.5, 14.5), (-39.5, 3.5)}
        route = route_trunks(
            (-46.5, 21.5), (-47.5, -28.5), occupied=blockers, start_direction=4, end_direction=4, max_nodes=150000
        )
        self.assertTrue(route["ok"])
        self.assertTrue(all((p["x"], p["y"]) not in blockers for p in route["path"]))
        self.assertLessEqual(route["metrics"]["turns"], 6)
        self.assertLessEqual(route["metrics"]["length"], 1.35 * 51 + 4)

    def test_crossing_nearby_mouth_and_unintended_side_feed_are_rejected(self):
        cross = entity("transport-belt", 5.5, 0.5, 0)
        mouth = dict(entity("underground-belt", 2.5, 0.5, 4), belt_to_ground_type="input")
        self.assertFalse(compile_crossings(self.route(), [cross, mouth])["ok"])
        feed = entity("transport-belt", 3.5, 1.5, 0)
        self.assertFalse(compile_crossings(self.route(), [feed])["ok"])

    def test_observed_underground_pair_must_be_the_planned_partner(self):
        plan = compile_crossings(self.route(), [entity("transport-belt", 5.5, 0.5, 0)])
        obs = {
            "entities": [
                dict(e, unit_number=i + 1, underground_pair_verified=True, underground_neighbour={"unit_number": 999})
                for i, e in enumerate(plan["entities"])
                if e["name"] == "underground-belt"
            ]
        }
        self.assertFalse(underground_proof(obs, plan))

    def test_native_query_failure_is_not_treated_as_clearable_nature(self):
        game = SimpleNamespace(query=lambda _: {"ok": True, "blocked": [], "max_span": 5})
        builder = SimpleNamespace(
            _occupied_by_plan=lambda _: set(), can_place=lambda _: {"ok": False, "reason": "world_identity_changed"}
        )
        a = {"item": "iron-ore", "position": {"x": 0.5, "y": 0.5}, "facing": 4}
        b = {"item": "iron-ore", "position": {"x": 10.5, "y": 0.5}, "facing": 4}
        result = plan_connection(game, builder, {"world_id": "w", "entities": []}, a, b)
        self.assertFalse(result["ok"])
        self.assertEqual(result["native_reason"], "world_identity_changed")

    def test_complete_corridor_selection_checks_foreign_layers_before_choosing(self):
        game = SimpleNamespace(query=lambda _: {"ok": True, "blocked": [], "max_span": 5})
        geometry = __import__(
            "factorio_agent.core.deterministic_builder", fromlist=["FactoryBuilder"]
        ).FactoryBuilder.__new__(
            __import__("factorio_agent.core.deterministic_builder", fromlist=["FactoryBuilder"]).FactoryBuilder
        )
        builder = SimpleNamespace(_occupied_by_plan=geometry._occupied_by_plan, can_place=lambda _: {"ok": True})
        foreign = [entity("transport-belt", 20.5, 0.5 + i, 0) for i in range(6)]
        a = {"item": "iron-ore", "position": {"x": 0.5, "y": 0.5}, "facing": 4}
        b = {"item": "iron-ore", "position": {"x": 20.5, "y": 10.5}, "facing": 8}
        result = plan_connection(game, builder, {"world_id": "w", "entities": foreign}, a, b)
        self.assertTrue(result["ok"])
        self.assertGreater(result["layer_candidates_rejected"], 0)
        self.assertLessEqual(result["route_metrics"]["turns"], 6)

    def test_collector_turning_into_its_own_source_port_is_upstream_not_a_foreign_feed(self):
        # Live seed 1400895309: the iron bank's collector runs south and turns
        # east at its output port. Every corridor was rejected as a foreign feed.
        game = SimpleNamespace(query=lambda _: {"ok": True, "blocked": [], "max_span": 5})
        cls = __import__("factorio_agent.core.deterministic_builder", fromlist=["FactoryBuilder"]).FactoryBuilder
        geometry = cls.__new__(cls)
        builder = SimpleNamespace(_occupied_by_plan=geometry._occupied_by_plan, can_place=lambda _: {"ok": True})
        collector = [entity("transport-belt", -28.5, 10.5 + i, 8) for i in range(8)]
        port_belt = entity("transport-belt", -28.5, 18.5, 4)
        a = {"item": "iron-ore", "position": {"x": -28.5, "y": 18.5}, "facing": 4}
        b = {"item": "iron-ore", "position": {"x": 10.5, "y": -11.5}, "facing": 0}
        result = plan_connection(game, builder, {"world_id": "w", "entities": collector + [port_belt]}, a, b)
        self.assertTrue(result["ok"], result.get("reason"))
        route = {(e["position"]["x"], e["position"]["y"]) for e in result["entities"]}
        self.assertFalse(route & {(e["position"]["x"], e["position"]["y"]) for e in collector})

    def test_approved_nature_is_normally_mined_and_bound_to_current_world(self):
        builder = V2FactoryBuilder.__new__(V2FactoryBuilder)
        obstacle = {"name": "tree-01", "position": {"x": 0.5, "y": 0.5}}
        plan = {"clear_obstacles": [obstacle], "clearance_world_id": "w"}
        builder.game = SimpleNamespace(query=lambda _: {"ok": True, "obstacle": obstacle})
        self.assertEqual(builder.ensure_plan({"world_id": "other"}, plan)["status"], "blocked")
        action = builder.ensure_plan({"world_id": "w"}, plan)
        self.assertEqual((action["type"], action["name"], action["count"]), ("mine", "tree-01", 1))


if __name__ == "__main__":
    unittest.main()


class SealedEscapeTests(unittest.TestCase):
    def test_keepout_only_releases_tunnel_when_all_declared_mouths_stand(self):
        from factorio_agent.transport import unbuilt_external_keepouts

        ends = [entity("underground-belt", x, 0.5, 4) for x in (0.5, 5.5)]
        block = dict(entities=ends, reserved_areas=[], underground_pairs=[dict(input=[0.5, 0.5], output=[5.5, 0.5])])
        builder = V2FactoryBuilder.__new__(V2FactoryBuilder)
        live = [dict(e, unit_number=i + 1) for i, e in enumerate(ends)]

        def reserved():
            return unbuilt_external_keepouts(builder, {"entities": live}, {"line": block})

        self.assertNotIn((2.5, 0.5), reserved())
        live.pop()
        self.assertIn((2.5, 0.5), reserved())
        block["entities"] = []
        self.assertIn((2.5, 0.5), reserved())

    def test_sibling_outlet_sealed_by_an_unbuilt_route_is_named_not_searched(self):
        # eval-4177156614: the splitter tap has outlets (-97.5, 31.5) "coal" and (-98.5, 31.5)
        # "brick-coal", both facing south. The steel block's unbuilt coal route leaves the first
        # one south, then west along y=33.5; with its side-load margin the second outlet's only
        # escape tile (-98.5, 32.5) is reserved, so no corridor exists until steel is built.
        from factorio_agent.core.deterministic_builder import FactoryBuilder
        from factorio_agent.transport import _sealed_escape, unbuilt_external_keepouts

        def belt(x, y, direction, **extra):
            return {"name": "transport-belt", "position": {"x": x, "y": y}, "direction": direction, **extra}

        built = [belt(-97.5, 31.5, 8, unit_number=2765), belt(-98.5, 31.5, 8, unit_number=2766)]
        steel_route = [
            belt(-97.5, 31.5, 8),
            belt(-97.5, 32.5, 8),
            belt(-97.5, 33.5, 12),
            belt(-98.5, 33.5, 12),
            belt(-99.5, 33.5, 12),
            belt(-100.5, 33.5, 8),
            belt(-100.5, 34.5, 8),
        ]
        blocks = {"steel_production": {"reserved_area": [[43, 119], [55, 149]], "entities": steel_route}}
        obs = {"entities": built}
        builder = FactoryBuilder.__new__(FactoryBuilder)
        hard = unbuilt_external_keepouts(builder, obs, blocks)
        source = {"item": "coal", "facing": 8, "position": {"x": -98.5, "y": 31.5}}
        destination = {"item": "coal", "facing": 4, "position": {"x": 51.5, "y": 156.5}}
        self.assertEqual(
            _sealed_escape(source, destination, hard), {"port": "source", "escape": {"x": -98.5, "y": 32.5}}
        )
        # Once the steel route stands, its belts are crossable hardware: the escape is free.
        obs = {"entities": built + [dict(e, unit_number=3000 + i) for i, e in enumerate(steel_route)]}
        self.assertIsNone(_sealed_escape(source, destination, unbuilt_external_keepouts(builder, obs, blocks)))
