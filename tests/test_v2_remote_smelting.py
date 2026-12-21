"""Remote smelting (remote_smelting.py) and the pipe bridge (pipe_bridge.py), offline.

Regression data from the GUI map eval-1575138435 (fixture written from its board, site plan,
jobs and a read-only observe at about 370 game minutes): iron could not grow at home (the
patch had no bank site, a new module's ore had no corridor to the district), the next iron
patch lay east of the bus, and the crude pipeline ran along the east edge of the bus on the
column of every east port tile.
"""

import gzip
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

try:
    from lupa import LuaRuntime
except ImportError:
    LuaRuntime = None

from factorio_agent import pipe_bridge, plan_needs, planned_tap
from factorio_agent import remote_smelting as rs
from factorio_agent.core.deterministic_builder import FactoryBuilder

FIXTURE = Path(__file__).parent / "fixtures" / "remote_smelting_eval_1575138435.json.gz"
GEOMETRY = FactoryBuilder.__new__(FactoryBuilder)


def fixture():
    with gzip.open(FIXTURE, "rt", encoding="utf-8") as fh:
        return json.load(fh)


def controller(root, data):
    board = {"world_id": data["world_id"], "blocks": {}, "connections": [], "shared_main_bus": data["shared_main_bus"]}
    (Path(root) / "pcb-board.json").write_text(json.dumps(board), encoding="utf-8")
    ctl = rs.RemoteSmelting.__new__(rs.RemoteSmelting)
    ctl.game = SimpleNamespace(cfg=SimpleNamespace(runtime_dir=str(root)), query=Mock())
    ctl.builder = GEOMETRY
    ctl.kind = rs.Kind("remote-iron-plate", rs.owner("iron-ore"), "iron-ore", "iron-plate", None, "coal", "x.json")
    ctl.root = Path(root)
    return ctl


class JointRouteTests(unittest.TestCase):
    def test_long_plate_return_can_pass_behind_a_deep_district(self):
        from factorio_agent.plan_sweep import _payload

        builder = SimpleNamespace(_occupied_by_plan=GEOMETRY._occupied_by_plan, can_place=lambda _: dict(ok=True))
        for item, facing in (("iron-plate", 0), ("copper-plate", 4)):

            def position(x, y):
                return dict(x=x + 0.5, y=y + 0.5) if facing == 0 else dict(x=-y + 0.5, y=x + 0.5)

            surveys = []

            def query(body):
                args = _payload(body)
                self.assertEqual(args["ignored"], [55])
                bounds = args["bounds"]
                surveys.append(bounds)
                blocked = [position(60, y) for y in range(-20, 24)]
                return dict(
                    ok=True,
                    blocked=[p for p in blocked if all(bounds["min_" + k] <= p[k] <= bounds["max_" + k] for k in p)],
                    max_span=5,
                )

            source = dict(item=item, position=position(120, 0), facing=facing, direction="output")
            destination = dict(item=item, position=position(0, 0), facing=facing, direction="input")
            result = rs.remote_connection(
                SimpleNamespace(query=query),
                builder,
                dict(world_id="w", entities=[]),
                source,
                destination,
                [],
                ignored_units=(55,),
            )
            self.assertTrue(result["ok"], result.get("reason"))
            self.assertEqual(len(surveys), 2)
            self.assertLessEqual(result["route_metrics"]["detour_ratio"], 1.5)
            self.assertTrue(any(e["position"] == position(60, 24) for e in result["entities"]))

    def test_remote_coal_uses_two_bounded_surveys_and_preserves_both_legs(self):
        from factorio_agent.plan_sweep import _payload
        from factorio_agent.transport import CORRIDOR_SURVEY_TILES

        surveys = []

        def query(body):
            args = _payload(body)
            b = args["bounds"]
            size = (b["max_x"] - b["min_x"] + 1) * (b["max_y"] - b["min_y"] + 1)
            self.assertLessEqual(size, CORRIDOR_SURVEY_TILES)
            self.assertEqual(args["ignored"], [55])
            surveys.append(size)
            return dict(ok=True, blocked=[], max_span=5)

        builder = SimpleNamespace(_occupied_by_plan=GEOMETRY._occupied_by_plan, can_place=lambda _: dict(ok=True))
        source = dict(item="coal", position=dict(x=1.5, y=61.5), facing=8, direction="output")
        destination = dict(item="coal", position=dict(x=-228.5, y=-194.5), facing=0, direction="input")

        def connect(a, b):
            return rs.remote_connection(
                SimpleNamespace(query=query), builder, dict(world_id="w", entities=[]), a, b, [], ignored_units=(55,)
            )

        result = connect(source, destination)
        self.assertTrue(result["ok"], result.get("reason"))
        self.assertEqual(len(surveys), 2)
        points = [rs.xy(e) for e in result["entities"]]
        self.assertEqual((points[0], points[-1]), (rs.xy(source), rs.xy(destination)))
        self.assertEqual(len(set(points)), len(points))
        self.assertEqual(result["route_metrics"]["length"], len(points) - 1)
        for e, p, q in zip(result["entities"], points, points[1:]):
            self.assertEqual((q[0] - p[0], q[1] - p[1]), rs.VECTORS[e["direction"]])
        self.assertFalse(connect(dict(source, item="iron-ore"), dict(destination, item="iron-ore"))["ok"])
        self.assertEqual(len(surveys), 2)

    def test_plate_inlet_must_leave_a_coal_approach_and_its_source_free(self):
        from factorio_agent.transport import plan_connection

        def port(item, x, y, facing):
            return dict(item=item, position=dict(x=x + 0.5, y=y + 0.5), facing=facing)

        with tempfile.TemporaryDirectory() as root:
            ctl = controller(root, fixture())
            ctl.resource = "iron-ore"
            ctl.game = SimpleNamespace(query=lambda _: dict(ok=True, blocked=[], max_span=5))
            ctl.builder = SimpleNamespace(
                _occupied_by_plan=GEOMETRY._occupied_by_plan, can_place=lambda _: dict(ok=True)
            )
            ctl.route = plan_connection
            ctl.power = Mock(return_value=dict(ok=True, entities=[]))
            ctl.check = Mock(return_value=dict(ok=True))
            block = dict(rs.furnace_block(ctl.kind, 0, 0), site_transform="identity")
            bank = dict(
                plan=dict(entities=[], ports=[port("iron-ore", -12, 0, 4)]), reserved_area=[[-16, -2], [-11, 2]]
            )
            feeds = [
                dict(name=str(y), port=port("iron-plate", 45, y, 4), entities=[], remove_units=[i])
                for i, y in enumerate([6, -8], 10)
            ]
            obs = dict(world_id="w", entities=[])

            def attempt(options, source):
                return ctl._connect_remote(obs, bank, block, options, [("board_port", source, None)], {}, {}, 120)

            for y, d, reason in [(7, 0, "no_clean_trunk_corridor"), (6, 8, "remote_coal_source_overlaps_route")]:
                source = port("coal", 35, y, d)
                failed = attempt(feeds[:1], source)
                self.assertEqual((failed["item"], failed["reason"]), ("coal", reason))
                result = attempt(feeds, source)
                self.assertTrue(result["ok"])
                self.assertEqual(result["taps"][0]["name"], "-8")
                self.assertEqual(ctl.check.call_args.kwargs["ignored_units"], (11,))
                self.assertEqual(result["connections"][1]["destination"], feeds[1]["port"]["position"])
                self.assertEqual(result["connections"][2]["source"], source["position"])
                self.assertEqual(len(result["route_metrics"]), 3)
            self.assertEqual(attempt(feeds, port("coal", 40, 8, 8))["taps"][0]["name"], "6")
            self.assertEqual(ctl.power.call_count, 3)


class BranchPowerTests(unittest.TestCase):
    def test_short_paid_branch_only_from_continuous_mine_bridge(self):
        from factorio_agent.power_grid import plan_connection

        def query(lua):
            payload = lua.split("helpers.json_to_table(", 1)[1].split(");local clear", 1)[0]
            points = json.loads(json.loads(payload))["points"]
            return dict(ok=True, clear=list(range(1, len(points) + 1)))

        def pole(x):
            return dict(name="small-electric-pole", position=dict(x=x + 0.5, y=0.5))

        obs = dict(
            world_id="w",
            entities=[
                dict(pole(0), unit_number=1, electric_network_id=3),
                dict(name="steam-engine", electric_network_id=3, energy=1),
            ],
        )
        goal = dict(x=120.5, y=12.5)
        bridge = [pole(x) for x in range(6, 121, 6)]
        belt = dict(name="transport-belt", position=dict(x=120.5, y=4.5))
        with tempfile.TemporaryDirectory() as root:
            game = SimpleNamespace(cfg=SimpleNamespace(runtime_dir=root), query=query)
            direct = plan_connection(game, GEOMETRY, obs, goal, bridge + [belt])
            branch = rs.branch_connection(game, GEOMETRY, obs, goal, [belt], bridge, plan_connection)
            self.assertTrue(direct["ok"])
            self.assertTrue(branch["ok"])
            self.assertLess(branch["wire_hops"], direct["wire_hops"] / 4)
            self.assertIn(branch["source_position"], [e["position"] for e in bridge])
            self.assertFalse({rs.xy(e) for e in bridge + [belt]} & {rs.xy(e) for e in branch["entities"]})
            fallback = Mock(return_value=dict(ok=False))
            occupied = bridge[-1]["position"]
            self.assertFalse(rs.branch_connection(game, GEOMETRY, obs, occupied, [], bridge, fallback)["ok"])
            fallback.assert_called_with(game, GEOMETRY, obs, occupied, bridge)
            blocked = dict(belt, position=goal)
            self.assertFalse(rs.branch_connection(game, GEOMETRY, obs, goal, [blocked], bridge, fallback)["ok"])
            fallback.assert_called_with(game, GEOMETRY, obs, goal, [blocked] + bridge)
            for broken in (bridge[1:], [dict(bridge[0], mining_resource="iron-ore")] + bridge[1:]):
                self.assertFalse(rs.branch_connection(game, GEOMETRY, obs, goal, [belt], broken, fallback)["ok"])
                fallback.assert_called_with(game, GEOMETRY, obs, goal, [belt] + broken)
            obs["entities"][1]["energy"] = 0
            self.assertFalse(rs.branch_connection(game, GEOMETRY, obs, goal, [], bridge, plan_connection)["ok"])


class PatchRuleTests(unittest.TestCase):
    def test_bank_faces_rank_installed_drills_before_expansion_and_keep_a_route_fallback(self):
        ctl = rs.RemoteSmelting.__new__(rs.RemoteSmelting)
        ctl.resource = "iron-ore"
        calls = []

        def prepare(obs, resource, count, patch, *, accept):
            calls.append(count)
            for built, slots in patch[count]:
                plan = dict(entities=[dict(name="electric-mining-drill")] * built, pair_slots=slots)
                bank = dict(ok=True, plan=plan, reserved_pair_slots=slots)
                if accept(bank):
                    return bank
            return dict(ok=False, reason="no_site")

        ctl.outposts = SimpleNamespace(prepare_on_patch=prepare)

        def sizes(patch):
            calls.clear()
            return [(len(b["plan"]["entities"]), b["reserved_pair_slots"]) for b in ctl._banks_on({}, patch, 8)]

        self.assertEqual(sizes({8: [(2, 6), (8, 4), (8, 5)]}), [(8, 5), (8, 4)])
        self.assertEqual(calls, [8])
        self.assertEqual(sizes({8: [(2, 3), (8, 5)], 6: [(6, 4)]}), [(8, 5), (6, 4)])
        self.assertEqual(calls, [8, 6])
        self.assertEqual(sizes({8: [(2, 3)], 6: [(6, 3)], 4: [(4, 4)]}), [(6, 3), (4, 4)])
        self.assertEqual(calls, [8, 6, 4])
        self.assertEqual(list(ctl._banks_on({}, {8: [], 6: [], 4: []}, 8)), [dict(ok=False, reason="no_site")])

    def test_prepare_rejects_stranded_feed_before_planning_drills(self):
        data = fixture()
        bus = data["shared_main_bus"]
        bus["stations"] = [dict(item="iron-plate", lane=0, along=10, demand_per_minute=120, built=True)]
        with tempfile.TemporaryDirectory() as root:
            ctl = controller(root, data)
            ctl.resource = "iron-ore"
            ctl.catalog = SimpleNamespace(fingerprint="f")
            ctl.site = Mock()
            ctl._board = Mock(return_value={"shared_main_bus": bus})
            ctl.game.query.return_value = {"ok": True, "max_span": 5, "rate": 30}
            ctl._feeds = Mock(return_value=[dict(item="iron-plate", side="right", lane=0, along=70)])
            ctl._banks_on = Mock()
            with unittest.mock.patch(
                "factorio_agent.mining_site.other_patches", return_value=data["iron_patches"]["others"]
            ):
                result = ctl.prepare(dict(world_id=data["world_id"]), dict(rate_per_minute=79))
            self.assertEqual(result["reason"], "remote_feed_beyond_plate_consumers")
            self.assertEqual(result["plan_needs"]["kind"], "route")
            ctl._banks_on.assert_not_called()

    def test_farther_patch_with_an_upstream_inlet_beats_an_unusable_close_feed(self):
        bus = fixture()["shared_main_bus"]
        frame = planned_tap.BusView(bus).bus
        near = dict(centroid=frame.local_point(10, 10))
        far = dict(centroid=frame.local_point(10, -40))
        station = dict(item="iron-plate", lane=0, built=True, along=100, demand_per_minute=165)
        right = dict(item="iron-plate", lane=0, side="right", along=235)
        left = dict(right, side="left", along=87)
        order, feeds = rs.rank_patch_feeds(bus, [near, far], [right, left], [station], "iron-plate", 140)
        self.assertEqual(order, [far, near])
        self.assertEqual(feeds, [dict(left, downstream_per_minute=140)])
        self.assertEqual(rs.rank_patch_feeds(bus, [near], [right], [station], "iron-plate", 140)[1], [])
        station["along"] = 300
        order, feeds = rs.rank_patch_feeds(bus, [near, far], [right, left], [station], "iron-plate", 140)
        self.assertEqual(order, [near, far])
        self.assertEqual(len(feeds), 2)

    def test_feed_credit_limited_by_ore_and_downstream_built_consumers_once(self):
        from factorio_agent.throughput_growth import routed_feed_supply

        rates = dict(product_per_minute=187.5, raw_per_minute=187.5)
        self.assertEqual(rs.feed_capacity(rates, 180), 180)
        self.assertEqual(rs.feed_capacity(rates, 240), 187.5)
        feed = dict(item="iron-plate", kind="planned_feed", lane=0, along=20, built=True, supply_per_minute=100)
        tap = dict(item="iron-plate", kind="planned_tap", lane=0, along=40, built=True, demand_per_minute=150)
        rows = [
            feed,
            tap,
            dict(tap, lane=1),
            dict(tap, along=20),
            dict(tap, along=10),
            dict(tap, built=False),
            dict(tap, owner="production_row_x"),
        ]
        self.assertEqual(routed_feed_supply(rows, "iron-plate"), 100)
        rows.append(dict(feed, along=30))
        self.assertEqual(routed_feed_supply(rows, "iron-plate"), 150)
        rows.append(dict(feed, along=5))
        self.assertEqual(routed_feed_supply(rows, "iron-plate"), 250)

    def test_the_nearest_patch_with_lasting_ore_is_chosen_and_every_patch_has_a_verdict(self):
        row = fixture()["iron_patches"]
        patches = [{k: p[k] for k in ("centroid", "bbox", "distance", "amount", "tile_count")} for p in row["others"]]
        accepted, rows = rs.choose_patches(patches, 180.0)
        self.assertEqual([round(c) for c in accepted[0]["centroid"]], [135, -109])  # 173 tiles, ~19 h of ore
        self.assertEqual([r["verdict"] for r in rows], ["accepted"] * 3)
        self.assertEqual(rows[0]["life_minutes"], round(172731 / 180.0))
        short, rows = rs.choose_patches(patches, 180.0, min_life=2000)
        self.assertEqual(rows[0]["verdict"], "ore_too_short_lived")
        self.assertEqual([round(c) for c in short[0]["centroid"]], [-282, -5])
        _, rows = rs.choose_patches(patches, 180.0, max_distance=200)
        self.assertEqual([r["verdict"] for r in rows], ["accepted", "beyond_reach", "beyond_reach"])

    def test_wait_vs_spend_receipt_names_the_unbounded_wait(self):
        receipt = rs.wait_vs_spend(488, 331, distance=173.6)
        self.assertIsNone(receipt["wait_seconds"])
        self.assertGreater(receipt["spend_seconds"], 488)


class TriggerTests(unittest.TestCase):
    def test_a_blocked_home_mining_job_proposes_one_remote_block(self):
        jobs = fixture()["blocked_mining_jobs"]
        self.assertTrue(any(j["reason"] == "no_clean_extra_bank_connection_to_owned_ore_trunk" for j in jobs))
        caps = {"remote_smelting": {}}
        nodes = rs.remote_smelting_nodes(jobs, [], {}, caps)
        self.assertEqual(len(nodes), 1)
        node = nodes[0]
        self.assertEqual(node["capability"], "remote_smelting")
        self.assertEqual(node["parameters"], {"resource": "iron-ore", "rate_per_minute": 210})
        rs.validate_parameters(node["parameters"])
        # Never twice: a queued node, or an unfinished job of the ore, stops it.
        self.assertEqual(rs.remote_smelting_nodes(jobs, [dict(node, status="pending")], {}, caps), [])
        open_job = {"capability": "remote_smelting", "parameters": node["parameters"], "status": "blocked"}
        self.assertEqual(rs.remote_smelting_nodes(jobs + [open_job], [], {}, caps), [])
        self.assertEqual(rs.remote_smelting_nodes(jobs, [], {}, {}), [])
        gated = {"remote_smelting": {"requires": ["planned_main_bus"]}}
        self.assertEqual(rs.remote_smelting_nodes(jobs, [], {}, gated), [])  # no bus yet: nowhere to feed
        bus = {"capability": "planned_main_bus", "status": "succeeded"}
        self.assertEqual(len(rs.remote_smelting_nodes(jobs + [bus], [], {}, gated)), 1)
        coal = [dict(j, parameters={"resource": "coal", "rate_per_minute": 200}) for j in jobs]
        self.assertEqual(rs.remote_smelting_nodes(coal, [], {}, caps), [])

    def test_parameters(self):
        for bad in ({"resource": "coal", "rate_per_minute": 100}, {"resource": "iron-ore"}, {"x": 1}):
            with self.assertRaises(ValueError):
                rs.validate_parameters(bad)


class FeedTests(unittest.TestCase):
    def test_perpendicular_edge_belt_is_preserved_by_the_feed_tunnel(self):
        data = fixture()
        edge = dict(name="transport-belt", position=dict(x=79.5, y=-79.5), direction=0, unit_number=987654)
        obs = dict(world_id=data["world_id"], entities=[*data["entities"], edge])
        with tempfile.TemporaryDirectory() as root:
            ctl = controller(root, data)

            def feeds():
                return ctl._feeds(obs, data["shared_main_bus"], 5, sides=("left",))

            feed = feeds()[0]
            self.assertEqual(feed["along"], 30)
            self.assertEqual(rs.xy(feed["port"]), (76.5, -79.5))
            self.assertNotIn(edge["unit_number"], rs._feed_units(feed))
            self.assertNotIn(rs.xy(edge), GEOMETRY._occupied_by_plan(feed["entities"]))
            self.assertTrue(
                any(p["input"] == [78.5, -79.5] and p["output"] == [80.5, -79.5] for p in feed["underground_pairs"])
            )
            edge["direction"] = 4
            self.assertNotIn(30, [row["along"] for row in feeds()])
            edge["direction"] = 0
            obs["entities"].append(
                dict(edge, name="underground-belt", position=dict(x=74.5, y=-79.5), direction=4, unit_number=987655)
            )
            self.assertNotIn(30, [row["along"] for row in feeds()])

    def test_east_feeds_meet_the_crude_pipe_and_a_bridged_port_beyond_it_fits(self):
        data = fixture()
        obs = {"world_id": data["world_id"], "entities": data["entities"]}
        with tempfile.TemporaryDirectory() as root:
            ctl = controller(root, data)
            blocked = {}
            rows = ctl._feeds(obs, data["shared_main_bus"], 5, blocked, sides=("right",))
        self.assertTrue(rows)
        self.assertEqual(blocked["feed_meets_standing_hardware"]["blockers"][0]["entity"], "pipe")
        feed = rows[0]
        self.assertEqual(feed["along"], 44)  # nearest the head: upstream of green science, steel, engines
        self.assertEqual(feed["port"]["position"], {"x": 112.5, "y": -93.5})  # one tile beyond the pipe
        bridge = feed["pipe_bridge"]
        self.assertEqual(
            [e["position"] for e in bridge["remove"]], [{"x": 111.5, "y": y} for y in (-92.5, -93.5, -94.5)]
        )
        ptg = {e["position"]["y"]: e["direction"] for e in bridge["add"]}
        self.assertEqual(ptg, {-92.5: 8, -94.5: 0})  # surface sides face away from the crossing
        # The feed's own belt stands on the bridged tile and nowhere else on the pipe column.
        on_pipe = [e for e in feed["entities"] if e["position"]["x"] == 111.5]
        self.assertEqual([e["position"]["y"] for e in on_pipe], [-93.5])
        self.assertEqual(set(rs._feed_units(feed)) >= {e["unit_number"] for e in bridge["remove"]}, True)

    def test_failure_needs_name_the_feed_blocker(self):
        failures = [
            {
                "reason": "no_bus_feed_row_for_remote_plates",
                "item": "iron-plate",
                "side": "right",
                "feeds": {
                    "feed_meets_standing_hardware": {
                        "count": 10,
                        "blockers": [{"entity": "pipe", "position": {"x": 111.5, "y": -93.5}}],
                    }
                },
            }
        ]
        needs = rs.failure_needs(failures, "iron-ore", "iron-plate")
        self.assertEqual((needs["kind"], needs["reason"]), ("preflight", "feed_meets_standing_hardware"))
        self.assertEqual(needs["blockers"][0]["entity"], "pipe")
        self.assertEqual(
            plan_needs.from_result("remote_smelting", {"ok": False, "plan_needs": needs})["kind"], "preflight"
        )
        route = rs.failure_needs([{"reason": "no_clean_trunk_corridor", "item": "coal"}], "iron-ore", "iron-plate")
        self.assertEqual((route["kind"], route["item"]), ("route", "coal"))
        self.assertEqual(rs.failure_needs([{"reason": "x"}], "iron-ore", "iron-plate")["kind"], "site")


def pipe_run(x=10.5, ys=range(-5, 6), unit=100, side=None):
    entities = [{"name": "pipe", "position": {"x": x, "y": y + 0.5}, "unit_number": unit + i} for i, y in enumerate(ys)]
    if side:
        entities.append({"name": "pipe", "position": {"x": x + 1, "y": side}, "unit_number": 999})
    return entities


class PipeBridgeTests(unittest.TestCase):
    def test_plan_replaces_three_pipes_by_a_pair_facing_away(self):
        obs = {"entities": pipe_run()}
        bridge = pipe_bridge.plan(obs, (10.5, 0.5), (0, 1))
        self.assertTrue(bridge["ok"], bridge)
        self.assertEqual([e["position"]["y"] for e in bridge["remove"]], [-0.5, 0.5, 1.5])
        self.assertEqual([(e["position"]["y"], e["direction"]) for e in bridge["add"]], [(-0.5, 0), (1.5, 8)])
        side = pipe_bridge.plan({"entities": pipe_run(side=1.5)}, (10.5, 0.5), (0, 1))
        self.assertEqual(side["reason"], "pipe_bridge_meets_a_side_connection")
        end = pipe_bridge.plan({"entities": pipe_run(ys=range(-1, 3))}, (10.5, 0.5), (0, 1))
        self.assertEqual(end["reason"], "pipe_bridge_run_does_not_continue")

    def test_release_rewrites_the_owner_plan_graph_and_board_then_binds_the_pair(self):
        pipes = pipe_run()
        bridge = pipe_bridge.plan({"entities": pipes}, (10.5, 0.5), (0, 1))
        specs = [{k: e[k] for k in ("name", "position")} | {"direction": 0} for e in pipes]
        edges = [
            {"a": dict(specs[i], fluidbox_index=1), "b": dict(specs[i + 1], fluidbox_index=1)}
            for i in range(len(specs) - 1)
        ]
        state = {
            "world_id": "w",
            "plan": {"entities": list(specs), "layout_policy": "guarded-basic-petroleum-v1"},
            "route": {"entities": list(specs)},
            "fluid_nodes": list(specs),
            "fluid_edges": edges,
            "bindings": {pipe_bridge._key(e): e["unit_number"] for e in pipes},
        }
        board = {
            "world_id": "w",
            "blocks": {"basic_petroleum": {"entities": list(specs), "layout_policy": "guarded-basic-petroleum-v1"}},
        }
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            (root / "basic-petroleum.json").write_text(json.dumps(state), encoding="utf-8")
            (root / "pcb-board.json").write_text(json.dumps(board), encoding="utf-8")
            self.assertIsNone(pipe_bridge.release(root, "w", bridge))
            self.assertIsNone(pipe_bridge.release(root, "w", bridge))  # idempotent
            saved = json.loads((root / "basic-petroleum.json").read_text(encoding="utf-8"))
            names = sorted(e["name"] for e in saved["plan"]["entities"])
            self.assertEqual(names.count("pipe-to-ground"), 2)
            self.assertEqual(names.count("pipe"), len(pipes) - 3)
            touching = [row for row in saved["fluid_edges"] if "pipe-to-ground" in (row["a"]["name"], row["b"]["name"])]
            self.assertEqual(len(touching), 3)  # before-pair, the underground pair, pair-after
            self.assertEqual(len(saved["fluid_edges"]), len(edges) - 4 + 3)
            self.assertNotIn(pipe_bridge._key(bridge["remove"][1]), saved["bindings"])
            board_now = json.loads((root / "pcb-board.json").read_text(encoding="utf-8"))
            self.assertEqual(board_now["blocks"]["basic_petroleum"]["entities"], saved["plan"]["entities"])
            # An owner whose state shape is unknown is a blocker, never a silent change.
            other = dict(board_now, blocks={"someone": {"entities": list(specs)}})
            (root / "pcb-board.json").write_text(json.dumps(other), encoding="utf-8")
            self.assertEqual(pipe_bridge.release(root, "w", bridge)["reason"], "pipe_bridge_owner_state_unknown")
            (root / "pcb-board.json").write_text(json.dumps(board_now), encoding="utf-8")
            live = [e for e in pipes if e["position"]["y"] not in (-0.5, 0.5, 1.5)]
            live += [dict(e, unit_number=500 + i) for i, e in enumerate(bridge["add"])]
            pipe_bridge.bind(root, "w", bridge, {"entities": live})
            saved = json.loads((root / "basic-petroleum.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["bindings"][pipe_bridge._key(bridge["add"][0])], 500)

    def test_step_stocks_mines_by_unit_then_builds_the_pair(self):
        pipes = pipe_run()
        bridge = pipe_bridge.plan({"entities": pipes}, (10.5, 0.5), (0, 1))
        builder = Mock()
        builder.bootstrap.ensure_item.return_value = {"type": "craft", "item": "pipe-to-ground", "count": 2}
        obs = {"world_id": "w", "entities": pipes, "inventory": {}}
        self.assertEqual(pipe_bridge.step(builder, obs, bridge)["type"], "craft")
        obs["inventory"] = {"pipe-to-ground": 2}
        action = pipe_bridge.step(builder, obs, bridge)
        self.assertEqual((action["type"], action["expected_entity_unit"]), ("mine", bridge["remove"][0]["unit_number"]))
        # The first pipe is mined; the crossing pipe was replaced by someone else: never mined blind.
        changed = [
            dict(e, unit_number=7) if e["position"]["y"] == 0.5 else e for e in pipes if e["position"]["y"] != -0.5
        ]
        self.assertEqual(
            pipe_bridge.step(builder, dict(obs, entities=changed), bridge)["reason"],
            "pipe_bridge_pipe_identity_changed",
        )
        gone = [e for e in pipes if e["position"]["y"] not in (-0.5, 0.5, 1.5)]
        builder.ensure_plan.return_value = {"type": "build", "name": "pipe-to-ground"}
        self.assertEqual(pipe_bridge.step(builder, dict(obs, entities=gone), bridge)["type"], "build")
        built = gone + [dict(e, unit_number=1) for e in bridge["add"]]
        self.assertIsNone(pipe_bridge.step(builder, dict(obs, entities=built), bridge))


class StepTests(unittest.TestCase):
    def test_paid_retrofit_survives_reload_and_waits_for_delivery(self):
        from factorio_agent.plan_sweep import load_catalog
        from factorio_agent.remote_upgrade import RemoteReplacement

        with tempfile.TemporaryDirectory() as root:
            ctl = controller(root, fixture())
            ctl.path = Path(root) / rs.state_file("iron-ore")
            ctl.catalog = load_catalog()
            ctl.resource = "iron-ore"
            bank = rs.furnace_block(ctl.kind, 0, 0, 6, "split")
            feed = dict(built=True, supply_per_minute=225)
            ctl.state = dict(
                world_id="w",
                resource=ctl.resource,
                phase="verified",
                plan=bank,
                bank=bank,
                taps=[feed],
                ore_per_minute=240,
            )
            units = [
                dict(
                    e,
                    direction=0,
                    unit_number=i,
                    products_finished=3,
                    status_name="working",
                    remaining_burning_fuel=9,
                    inventory={"iron-ore": 2},
                )
                for i, e in enumerate(bank["entities"], 1)
                if e["name"] == "stone-furnace"
            ]
            obs = dict(world_id="w", enabled_recipes={"steel-furnace": True}, entities=units)
            ctl.builder = Mock()
            ctl.check = Mock(return_value=dict(ok=True))
            ctl.proof = Mock(return_value=dict(product="iron-plate"))
            ctl._publish = Mock(return_value=None)
            ctl._board = Mock(return_value={"blocks": {ctl.kind.owner: dict(bank, owner=rs.CAPABILITY)}})
            ctl.game.query.return_value = {"count": 0}
            ctl.builder.bootstrap.ensure_item.return_value = dict(type="craft", item="steel-furnace")
            run = RemoteReplacement(ctl).step
            self.assertEqual(run(obs)["type"], "craft")
            ctl._publish.assert_not_called()
            ctl.game.query.return_value = {"count": 1}
            mine = run(obs)
            self.assertEqual(mine["type"], "mine")
            ctl._publish.assert_called_once()
            ctl.state = json.loads(ctl.path.read_text())
            run = RemoteReplacement(ctl).step
            self.assertEqual(ctl.state["plan"]["required_items"]["steel-furnace"], 1)
            old = next(e for e in units if e["unit_number"] == mine["expected_entity_unit"])
            old["unit_number"] += 1000
            self.assertEqual(run(obs)["status"], "blocked")
            units.remove(old)
            ctl.builder.can_place.return_value = dict(ok=True)
            self.assertEqual(run(obs)["type"], "build")
            units.append(dict(old, name="steel-furnace", products_finished=0))
            self.assertEqual(run(obs)["status"], "waiting")
            units[-1]["products_finished"] = 1
            self.assertEqual(run(obs)["status"], "waiting")
            ctl.proof.return_value = None
            self.assertEqual(run(obs)["reason"], "remote_replacement_awaits_delivery")
            self.assertEqual(ctl.state["taps"][0]["supply_per_minute"], 225)
            ctl.proof.return_value = dict(product="iron-plate")
            with unittest.mock.patch.object(planned_tap, "publish", return_value=None) as publish:
                self.assertIsNone(run(obs))
                self.assertIsNone(run(obs))
                publish.assert_called_once()
            self.assertEqual(ctl.state["taps"][0]["supply_per_minute"], 240)
            self.assertEqual(ctl.state["rated"]["product_per_minute"], 243.75)

    def test_commissioned_feed_can_request_one_retrofit(self):
        job = dict(
            capability=rs.CAPABILITY,
            status="succeeded",
            parameters=dict(resource="iron-ore", rate_per_minute=240),
            evidence=dict(
                bus_feed=dict(supply_per_minute=225), ore_per_minute=240, rated=dict(furnace_name="stone-furnace")
            ),
        )
        caps = {rs.CAPABILITY: {}}
        self.assertFalse(rs.remote_smelting_nodes([job], [], {}, caps))
        obs = dict(enabled_recipes={"steel-furnace": True})
        (node,) = rs.remote_smelting_nodes([job], [], obs, caps)
        rs.validate_parameters(node["parameters"])
        self.assertTrue(node["parameters"]["retrofit"])
        self.assertFalse(rs.remote_smelting_nodes([job], [node], obs, caps))
        self.assertFalse(rs.remote_smelting_nodes([job, dict(node, status="blocked")], [], obs, caps))

    def test_publish_first_then_bank_block_and_the_feed_last(self):
        from test_v2_planned_tap import bus_state

        from factorio_agent import planned_bus as pb
        from factorio_agent.core.deterministic_builder import _plan

        state = bus_state("N")
        units = iter(range(500, 100000))
        live = [dict(e, unit_number=next(units)) for e in state["plan"]["entities"]]
        view = planned_tap.BusView(pb.publication(state))
        feed = planned_tap.feed_layout(view, "iron-plate", "right", 20, span=5)
        tiles = {(e["position"]["x"], e["position"]["y"]): e for e in live}
        feed.update(
            name="remote_smelting:iron-ore:iron-plate",
            owner=rs.owner("iron-ore"),
            demand_per_minute=0,
            supply_per_minute=150.0,
            awaiting_delivery=True,
            built=False,
            remove_units=[tiles[(p["x"], p["y"])]["unit_number"] for p in feed["remove"]],
        )
        bank_plan = _plan([{"name": "electric-mining-drill", "position": {"x": 300.5, "y": 0.5}, "direction": 0}], [])
        block_plan = _plan([{"name": "stone-furnace", "position": {"x": 320.0, "y": 0.0}, "direction": 0}], [])
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            (root / pb.STATE_FILE).write_text(json.dumps(state), encoding="utf-8")
            board = {"world_id": "w", "catalog_fingerprint": "f", "blocks": {}, "connections": []}
            board["shared_main_bus"] = pb.publication(state)
            (root / "pcb-board.json").write_text(json.dumps(board), encoding="utf-8")
            ctl = rs.RemoteSmelting.__new__(rs.RemoteSmelting)
            ctl.game = SimpleNamespace(cfg=SimpleNamespace(runtime_dir=str(root)), query=Mock())
            ctl.builder = Mock()
            ctl.catalog = SimpleNamespace(fingerprint="f")
            ctl.kind = rs.Kind(
                "remote-iron-plate", rs.owner("iron-ore"), "iron-ore", "iron-plate", None, "coal", "s.json"
            )
            ctl.root, ctl.resource, ctl.path = root, "iron-ore", root / "s.json"
            ctl.state = {
                "world_id": "w",
                "catalog_fingerprint": "f",
                "plan": block_plan,
                "mining_bank": {"plan": bank_plan, "reserved_area": [[299, -1], [302, 2]]},
                "taps": [feed],
                "coal": {"kind": "board_port", "source": {"position": {"x": 0.5, "y": 0.5}}, "tap": None},
                "connections": [{"item": "iron-plate", "source": {"x": 1, "y": 1}, "destination": {"x": 2, "y": 2}}],
            }
            obs = {
                "world_id": "w",
                "tick": 1,
                "entities": live,
                "inventory": {},
                "enabled_recipes": {"iron-plate": True},
            }
            ctl.builder.ensure_plan.return_value = {"type": "build", "name": "electric-mining-drill"}
            self.assertEqual(ctl.step(obs, {"resource": "iron-ore", "rate_per_minute": 150})["type"], "build")
            self.assertEqual(ctl.builder.ensure_plan.call_args[0][1], bank_plan)  # the bank before the block
            saved = json.loads((root / "pcb-board.json").read_text(encoding="utf-8"))
            self.assertIn(rs.owner("iron-ore"), saved["blocks"])
            self.assertIn(rs.bank_block("iron-ore"), saved["blocks"])
            stations = saved["shared_main_bus"]["stations"]
            self.assertEqual([s["kind"] for s in stations if s["name"] == feed["name"]], ["planned_feed"])
            ctl.builder.ensure_plan.return_value = {"status": "succeeded"}
            ctl.builder.bootstrap.ensure_item.return_value = {"type": "craft", "item": "splitter", "count": 1}
            action = ctl.step(obs, {"resource": "iron-ore", "rate_per_minute": 150})
            self.assertEqual(action["type"], "craft")  # the feed cut-over stocks before a trunk belt is mined
            planned_tap._mark_built(root, "w", [feed])

            def supply():
                board = json.loads((root / "pcb-board.json").read_text(encoding="utf-8"))
                return next(s for s in board["shared_main_bus"]["stations"] if s["name"] == feed["name"])[
                    "supply_per_minute"
                ]

            self.assertEqual(supply(), 0)
            feed["built"] = True
            blocked = planned_tap.publish(root, "w", [dict(feed, along=99)], confirm_feed=True)
            self.assertEqual(blocked["reason"], "remote_feed_publication_changed")
            self.assertEqual(supply(), 0)
            ctl.proof = Mock(return_value={"product": "iron-plate"})
            with unittest.mock.patch.object(planned_tap, "cutover", return_value=None):
                self.assertEqual(ctl.step(obs, {})["status"], "succeeded")
            self.assertEqual(supply(), 150)
            self.assertIsNone(planned_tap.publish(root, "w", [feed], confirm_feed=True))
            raised = dict(feed, supply_per_minute=165)
            self.assertTrue(planned_tap.publish(root, "w", [raised], confirm_feed=True, previous_supply=125))
            self.assertEqual(supply(), 150)
            self.assertIsNone(planned_tap.publish(root, "w", [raised], confirm_feed=True, previous_supply=150))
            self.assertEqual(supply(), 165)
            obs["enabled_recipes"] = {}
            self.assertEqual(ctl.step(obs, {})["reason"], "native_furnace_recipe_locked")


@unittest.skipUnless(LuaRuntime, "optional Lua runtime")
class FeedWitnessTests(unittest.TestCase):
    def test_only_remote_splitter_input_can_establish_receipt(self):
        data = fixture()
        feed = planned_tap.feed_layout(
            planned_tap.BusView(data["shared_main_bus"]), "iron-plate", "right", 44, span=5, reach=1
        )
        feed.update(name="feed", built=True)
        obs = dict(entities=[dict(e, unit_number=i) for i, e in enumerate(feed["entities"], 1)], tick=100)
        belts = {rs.xy(e): e for e in obs["entities"]}
        for pair in feed["underground_pairs"]:
            a, b = belts[tuple(pair["input"])], belts[tuple(pair["output"])]
            a.update(underground_pair_verified=True, underground_neighbour=dict(unit_number=b["unit_number"]))
            b.update(underground_pair_verified=True)
        lua = LuaRuntime(unpack_returned_tuples=True)
        lua.globals().helpers = lua.table_from(
            dict(json_to_table=lambda raw: lua.table_from(json.loads(raw), recursive=True))
        )
        lua.execute("""
game={tick=100};f={};s={}
function success(t)t.ok=true;return t end
function failure(reason)return {ok=false,reason=reason}end
local function line(n,item)
 return {get_contents=function()return n==0 and {} or {{name=item or "iron-plate",count=n}}end}
end
received=0;on_trunk=2
trunk={unit_number=3,force=f,position={x=82.5,y=-96.5},get_transport_line=function()return line(on_trunk)end}
split={force=f,unit_number=1,direction=0,splitter_input_priority="none",splitter_output_priority="left",
 belt_neighbours={outputs={trunk}}}
branch={force=f,unit_number=2,direction=0}
function branch.get_transport_line(i)
 local belt=line(2)
 local joint=line(i==1 and received or 0,contamination)
 joint.owner=wrong and trunk or split
 belt.output_lines={joint}
 return belt
end
function s.find_entity(name,p)
 if name=="splitter" and p.x==83 and p.y==-95.5 then return split end
 if name=="transport-belt" and p.x==83.5 and p.y==-94.5 then return branch end
end
""")
        with tempfile.TemporaryDirectory() as root:
            ctl = controller(root, data)
            ctl.resource = "iron-ore"
            ctl.state = dict(mining_bank=dict(plan={}), taps=[feed])
            ctl.outposts = SimpleNamespace(bank_powered=lambda *_: True)
            ctl.game.query = lambda code: dict(lua.execute(code))
            proof = dict(product_on_port_belt=1, product_port=dict(x=0, y=0))
            with unittest.mock.patch.object(rs.PlannedFurnaces, "proof", return_value=proof):

                def reject(reason):
                    self.assertIsNone(ctl.proof(obs))
                    self.assertEqual(ctl.last_proof_failure["reason"], reason)

                reject("remote_splitter_awaits_branch_plates")
                lua.execute("received=1;on_trunk=0")
                reject("remote_trunk_awaits_plates")
                lua.execute("game.tick=110;received=0;on_trunk=1")
                sample = ctl.proof(obs)
                self.assertEqual(sample["splitter_receipt"]["tick"], 100)
                self.assertEqual(sample["trunk_receipt"]["tick"], 110)
                lua.execute("game.tick=221")
                reject("remote_splitter_awaits_branch_plates")
                lua.execute("received=1;wrong=true")
                reject("remote_branch_disconnected")
                lua.execute('wrong=false;contamination="copper-plate"')
                reject("remote_branch_contaminated")
                lua.execute("contamination=nil;split.splitter_output_priority='right'")
                reject("remote_splitter_changed")
                lua.execute("split.splitter_output_priority='left';trunk.position.x=83.5")
                reject("remote_trunk_disconnected")
                lua.execute("trunk.position.x=82.5")
                self.assertIsNotNone(ctl.proof(obs))
                lua.execute("received=0;trunk.unit_number=4")
                reject("remote_splitter_awaits_branch_plates")
                first = feed["underground_pairs"][0]
                belts[tuple(first["input"])]["underground_pair_verified"] = False
                reject("remote_feed_identity_or_crossing_missing")


class SupplyTests(unittest.TestCase):
    def test_steel_rows_require_technology_and_affordable_parts_and_only_credit_mined_ore(self):
        from factorio_agent.plan_sweep import load_catalog

        catalog = load_catalog()
        for resource, product in rs.PLATES.items():
            kind = rs.Kind("remote-" + product, rs.owner(resource), resource, product, None, "coal", "x")
            stock = {"steel-plate": 48, "stone-brick": 80}
            obs = dict(inventory=stock, enabled_recipes={})

            def size(rate=240):
                return rs.remote_furnace_rates(catalog, kind, rate, obs)

            stone = size()
            self.assertEqual((stone["furnace_count"], rs.feed_capacity(stone, 240)), (12, 225))
            obs["enabled_recipes"]["steel-furnace"] = True
            stock["stone-brick"] -= 1
            self.assertEqual(size(), stone)
            stock["steel-furnace"] = 1
            steel = size()
            self.assertEqual(steel["furnace_name"], "steel-furnace")
            self.assertEqual((steel["furnace_count"], steel["product_per_minute"]), (8, 300))
            self.assertEqual(rs.feed_capacity(steel, 240), 240)
            self.assertLess(
                steel["coal_per_minute_at_max_catalog_usage"], stone["coal_per_minute_at_max_catalog_usage"]
            )
            head = rs.head_choice(kind, steel)["head"]
            self.assertEqual(rs.head_bandwidth(kind, steel, head)["findings"], [])
            block = rs.furnace_block(kind, 0, 0, 4, head, furnace_name=steel["furnace_name"])
            self.assertEqual(block["required_items"]["steel-furnace"], 8)
            self.assertNotIn("stone-furnace", block["required_items"])
            self.assertEqual(sum(e["name"] == "steel-furnace" for e in block["growth_entities"]), 4)
            self.assertEqual(size(120)["furnace_name"], "stone-furnace")
            stock["steel-furnace"] = 4
            self.assertEqual(size(120)["furnace_name"], "steel-furnace")

    def test_a_built_feed_counts_as_plate_supply_and_the_auditor_offers_the_remote_block(self):
        from factorio_agent import growth_providers
        from factorio_agent.throughput_growth import feed_supply

        stations = [
            {"kind": "planned_tap", "item": "iron-plate", "demand_per_minute": 40, "built": True},
            {"kind": "planned_feed", "item": "iron-plate", "supply_per_minute": 187.5, "built": True},
            {"kind": "planned_feed", "item": "iron-plate", "supply_per_minute": 99, "built": False},
            {"kind": "planned_feed", "item": "copper-plate", "supply_per_minute": 50, "built": True},
        ]
        self.assertEqual(feed_supply(stations, "iron-plate"), 187.5)
        jobs = fixture()["blocked_mining_jobs"]
        state = {"jobs": jobs, "queue_nodes": [], "capabilities": {"remote_smelting": {}}}
        bottleneck = {"item": "iron-plate", "kind": "at_capacity", "block": "smelting_district"}
        options = growth_providers.plates_options(bottleneck, {}, state)
        remote = [o for o in options if o.get("capability") == "remote_smelting"]
        self.assertEqual(len(remote), 1)
        self.assertEqual(remote[0]["nodes"][0]["parameters"]["resource"], "iron-ore")


class FeedStationTests(unittest.TestCase):
    def test_a_feed_publishes_as_supply_not_demand(self):
        data = fixture()
        view = planned_tap.BusView(data["shared_main_bus"])
        feed = planned_tap.feed_layout(view, "iron-plate", "right", 44, span=5, reach=1)
        self.assertTrue(feed["ok"], feed)
        row = planned_tap.station(dict(feed, name="f", owner="o", supply_per_minute=187.5))
        self.assertEqual((row["kind"], row["demand_per_minute"], row["supply_per_minute"]), ("planned_feed", 0, 187.5))


if __name__ == "__main__":
    unittest.main()
