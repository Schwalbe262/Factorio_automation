import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from factorio_agent import gas_link as link, gas_link_build as build
from factorio_agent.board import entity
from factorio_agent.petroleum import _key


def tap(x, side, segment, unit):
    return dict(position=dict(x=x, y=0.5), pipe=dict(x=x + side, y=0.5), id=segment, unit=unit)


class GasLinkTests(unittest.TestCase):
    def test_distant_networks_crop_to_facing_edges_within_survey_budget(self):
        def box(x, y, w, h):
            return dict(left_top=dict(x=x, y=y), right_bottom=dict(x=x + w, y=y + h))

        boxes = [box(-281, 141, 37, 10), box(-40, -304, 67, 26)]
        bounds = link._bounds(boxes)
        self.assertLessEqual(bounds["min_x"], -249.5)
        self.assertGreaterEqual(bounds["max_x"], -39.5)
        self.assertEqual(bounds["min_y"], -371.5)
        self.assertEqual(bounds["max_y"], 218.5)
        self.assertLessEqual((bounds["max_x"] - bounds["min_x"] + 1) * 590, 160000)
        self.assertIsNone(link._bounds([boxes[0], box(900, 900, 10, 10)]))

    def test_only_verified_published_header_interiors_can_feed_a_link(self):
        pipes = [entity("pipe", i + 0.5, 0.5) for i in range(3)]
        path = self.root / "fluid-distribution-test.json"
        plan = dict(entities=pipes)
        header = dict(
            world_id="w",
            catalog_fingerprint="c",
            phase="verified",
            plan=plan,
            original_source=dict(pipes[0], item=build.GAS),
            core=dict(ports=pipes[2:]),
            nodes=pipes,
            bindings={_key(p): i + 1 for i, p in enumerate(pipes)},
        )
        board = dict(blocks={"fluid_distribution_test": plan})

        def units(**changes):
            path.write_text(json.dumps(dict(header, **changes)))
            return link._header_units(self.root, self.obs, self.ex.catalog, board)

        self.assertEqual(units(), {2})
        self.assertFalse(units(phase="build"))
        self.assertFalse(units(world_id="other"))
        self.assertFalse(units(plan=dict(entities=[])))

    def test_header_requires_bound_link_neighbour_on_same_pipe(self):
        self.step()
        path = self.root / build.FILE
        state = json.loads(path.read_text())

        def peers():
            return list(build.bound_peers(self.root, self.obs, self.ex.catalog, self.obs["entities"][:2]))

        self.assertFalse(peers())
        state["bindings"][_key(self.ends[-1])] = 83
        path.write_text(json.dumps(state))
        self.assertEqual([(a["unit_number"], b["unit_number"]) for a, b in peers()], [(1, 83)])
        self.obs["entities"][0]["unit_number"] = 97
        self.assertFalse(peers())

    def test_crossing_needs_clear_straight_mouths_and_room_from_live_peers(self):
        p = (0.5, 0.5)
        obstacle = {(2.5, 0.5), (3.5, 0.5)}
        self.assertEqual(link._advance(p, 4, set(), obstacle, set(), 3), 5)
        for hard, banned, span in [
            ({(4.5, 0.5)}, set(), 3),
            (set(), {(1.5, 0.5)}, 3),
            (set(), {(4.5, 0.5)}, 3),
            (set(), set(), 2),
        ]:
            self.assertEqual(link._advance(p, 4, hard, obstacle, banned, span), 0)

    def test_tunnel_only_across_bound_pipe_margin_and_recheck_before_build(self):
        pipe = dict(entity("pipe", 6.5, 0.5), unit_number=40)
        witness = dict(position=pipe["position"], unit=40)
        hard = [dict(x=x, y=0.5) for x in (5.5, 6.5, 7.5)]
        rows = dict(
            bounds=dict(min_x=0.5, max_x=12.5, min_y=0.5, max_y=0.5),
            hard=hard,
            soft=[],
            taps=[tap(0.5, -1, 4, 123), tap(12.5, 1, 8, 345)],
            tunnels=[dict(position=p, pipes=[witness]) for p in hard],
        )
        network = dict(networks=[4, 8], span=10)
        route = link._connect(rows, network, [pipe])
        self.assertTrue(route["ok"])
        self.assertEqual(route["crossed_pipes"], [witness])
        self.assertEqual(route["underground_pairs"][0]["span"], 4)
        self.assertFalse(link._connect(rows, network, [dict(pipe, unit_number=41)])["ok"])
        rows["tunnels"].pop()
        self.assertFalse(link._connect(rows, network, [pipe])["ok"])
        state = dict(plan=dict(entities=[], crossed_pipes=[witness]), bindings={}, taps=[])
        self.assertEqual(build._bind(dict(entities=[pipe]), state), {})
        self.assertIsNone(build._bind(dict(entities=[dict(pipe, unit_number=43)]), state))

    def test_translated_corridors_bury_only_soft_obstacles(self):
        for offset in (-60, 40):
            rows = dict(
                bounds=dict(min_x=offset + 0.5, max_x=offset + 12.5, min_y=0.5, max_y=0.5),
                hard=[],
                soft=[dict(x=offset + 6.5, y=0.5)],
                taps=[tap(offset + 0.5, -1, 4, 123), tap(offset + 12.5, 1, 8, 345)],
            )
            network = dict(networks=[4, 8], span=10)
            result = link._route(rows, network, [])
            self.assertTrue(result["ok"])
            self.assertEqual(len(result["underground_pairs"]), 1)
            self.assertFalse(link._route(rows, network, [entity("pipe-to-ground", offset + 5.5, 3.5)])["ok"])
            rows["hard"], rows["soft"] = rows["soft"], []
            self.assertFalse(link._route(rows, network, [])["ok"])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.obs = dict(
            world_id="w",
            tick=1,
            research="a",
            enabled_recipes={"pump": True},
            entities=[
                dict(entity("pipe", -0.5, 0.5), unit_number=1),
                dict(entity("pipe", 6.5, 0.5), unit_number=2),
                dict(name="chemical-plant", recipe="plastic-bar", status_name="fluid_ingredient_shortage"),
                dict(name="storage-tank", fluids={build.GAS: 16000}),
            ],
        )
        self.board = self.root / "pcb-board.json"
        self.board.write_text(json.dumps(dict(world_id="w", catalog_fingerprint="c", blocks={})))
        game = Mock(cfg=SimpleNamespace(runtime_dir=self.root))
        game.query.return_value = dict(ok=True, networks=[10, 20, 10, 20])
        self.ex = SimpleNamespace(game=game, builder=Mock(), site=Mock(), catalog=SimpleNamespace(fingerprint="c"))
        self.trunk = [entity("pump", 2, 0.5, 4), entity("pipe", 3.5, 0.5), entity("pipe", 4.5, 0.5)]
        self.ends = [entity("pipe", 5.5, 0.5), entity("pipe", 0.5, 0.5)]
        self.ex.site.gas_link.return_value = dict(
            ok=True,
            entities=self.trunk + self.ends,
            refs=[],
            clear=[],
            pairs=[],
            span=10,
            taps=[tap(0.5, -1, 10, 1), tap(5.5, 1, 20, 2)],
        )
        self.ex.builder.ensure_plan.return_value = dict(type="craft")

    def step(self):
        self.obs["tick"] += 400
        return build.build(self.ex, self.obs)

    def test_publish_first_and_keep_ends_out_of_batches_until_powered(self):
        self.assertEqual(self.step(), dict(type="craft"))
        self.assertEqual(self.ex.builder.ensure_plan.call_args.args[1]["entities"], self.trunk)
        self.assertEqual(json.loads(self.board.read_text())["blocks"][build.NAME]["entities"], self.trunk + self.ends)
        self.obs["entities"].extend(dict(e, unit_number=i) for i, e in enumerate(self.trunk, 11))
        self.assertIsNone(self.step())
        self.obs["entities"][4].update(electric_network_connected=True, energy=100)
        self.assertEqual(self.step(), dict(type="craft"))
        self.assertEqual(self.ex.builder.ensure_plan.call_args.args[1]["entities"], self.trunk + self.ends)
        self.ex.site.gas_link.assert_called_once()
        self.obs["entities"][4]["unit_number"] = 99
        self.assertIsNone(self.step())

    def test_legacy_pump_after_outlet_must_be_powered_before_either_tap(self):
        old = self.trunk[1:] + [self.ends[0], self.trunk[0], self.ends[1]]
        self.ex.site.gas_link.return_value["entities"] = old
        self.assertEqual(self.step(), dict(type="craft"))
        self.assertEqual(self.ex.builder.ensure_plan.call_args.args[1]["entities"], self.trunk[1:] + self.trunk[:1])
        self.obs["entities"].extend(dict(e, unit_number=i) for i, e in enumerate(self.trunk, 11))
        self.assertIsNone(self.step())
        self.assertEqual(self.ex.gas_link_failure, "gas_link_pump_unpowered")
        self.obs["entities"][4].update(electric_network_connected=True, energy=100)
        self.assertEqual(self.step(), dict(type="craft"))
        self.assertEqual(json.loads(self.board.read_text())["blocks"][build.NAME]["entities"], old)

    def test_missing_or_duplicate_tap_blocks_publication(self):
        result = self.ex.site.gas_link.return_value
        self.assertIsNone(link.connection_order(self.ends + self.ends[:1], result["taps"]))
        for taps in (result["taps"][:1], result["taps"][:1] * 2):
            result["taps"] = taps
            self.assertIsNone(self.step())
            self.assertEqual(self.ex.gas_link_failure, "gas_link_invalid_taps")
        self.ex.builder.ensure_plan.assert_not_called()
        self.assertFalse(json.loads(self.board.read_text())["blocks"])

    def test_pipe_wait_supplies_the_stock_row_during_earlier_research(self):
        self.ex.builder.ensure_plan.return_value = dict(status="waiting", reason="waiting for machine-made pipe")
        chest = entity("steel-chest", 6.5, 8.5)
        self.ex.production_rows = Mock()
        self.ex.production_rows.state.return_value = dict(line=dict(tail=dict(chest=chest)))
        feed = Mock(return_value=dict(type="take_many"))
        self.assertEqual(build.build(self.ex, self.obs, feed_pipe=feed), dict(type="take_many"))
        feed.assert_called_once_with(self.ex, self.obs, requested_chest=chest)

    def test_wrong_segment_and_changed_board_cannot_build(self):
        self.ex.game.query.return_value = dict(ok=True, networks=[10, 20, 10, 99])
        self.assertIsNone(self.step())
        self.ex.game.query.return_value = dict(ok=True, networks=[10, 20, 10, 20])
        self.board.write_text(
            json.dumps(dict(world_id="w", catalog_fingerprint="c", blocks={build.NAME: {"other": 1}}))
        )
        self.assertIsNone(self.step())
        self.ex.builder.ensure_plan.assert_not_called()

    def test_proof_registers_only_a_bound_neighbour_for_the_original_gas_pipe(self):
        self.step()
        self.obs["entities"].append(dict(self.ends[0], unit_number=22))
        self.step()
        args = dict(groups={build.GAS: [self.obs["entities"][1]]}, edges=[], source_units=[])
        build.include_peer(self.root, dict(self.obs, world_id="other"), self.ex.catalog, args)
        self.assertFalse(args["edges"])
        build.include_peer(self.root, self.obs, self.ex.catalog, args)
        self.assertEqual(args["source_units"], [22])
        self.assertEqual(_key(args["edges"][0]["b"]), _key(self.ends[0]))

    def test_no_research_or_insufficient_gas_does_not_reserve(self):
        self.obs["research"] = None
        self.assertIsNone(self.step())
        self.obs["research"] = "b"
        self.obs["entities"][3]["fluids"][build.GAS] = 100
        self.assertIsNone(self.step())
        self.ex.site.gas_link.assert_not_called()
