from copy import deepcopy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from factorio_agent.core.deterministic_builder import FactoryBuilder, _plan
from factorio_agent.board import entity
from factorio_agent.chemical_science import (
    ChemicalScience,
    PRODUCT,
    BLUE_SCIENCE_PROOF_LUA,
    _key,
    chemical_science_core,
    chemical_science_rates,
    audit_chemical_science_core,
    blue_lab_extension,
    _bus_turn,
    _lab_return_turns,
    _corner_routes,
    _engine_crossing_side,
    _outer_turns,
    _western_return,
    _western_turns,
    _engine_bypass,
    _cross_inlet_pipe,
)
from factorio_agent.science import lab_row
from factorio_agent.smelting import port
from factorio_agent.transport import xy

try:
    from lupa import LuaRuntime
except ImportError:
    LuaRuntime = None


def catalog():
    return SimpleNamespace(
        fingerprint="c",
        entities={"assembling-machine-1": {"crafting_speed": 0.5, "crafting_categories": ["crafting"]}},
        recipes={
            PRODUCT: {
                "energy": 24,
                "category": "crafting",
                "products": [{"name": PRODUCT, "type": "item", "amount": 2}],
                "ingredients": [
                    {"name": n, "type": "item", "amount": a}
                    for n, a in (("engine-unit", 2), ("advanced-circuit", 3), ("sulfur", 1))
                ],
            }
        },
    )


class BlueCoreTests(unittest.TestCase):
    def test_actual_catalog_balance_and_all_future_fixed_port_cells(self):
        c = catalog()
        r = chemical_science_rates(c)
        self.assertEqual(
            (
                r["science_per_minute"],
                r["engine_per_minute"],
                r["advanced_circuits_per_minute"],
                r["sulfur_per_minute"],
            ),
            (5, 5, 7.5, 2.5),
        )
        small = chemical_science_core(c, 0.5, 0.5)
        for count in (2, 3, 4):
            p = chemical_science_core(c, 0.5, 0.5, count)
            a = audit_chemical_science_core(p, c)
            self.assertTrue(a["ok"], a["errors"])
            self.assertEqual(a["machine_count"], count)
            self.assertEqual(p["ports"], small["ports"])
            self.assertEqual(p["reserved_area"], [[-4, 0], [27, 13]])
            self.assertTrue(all(e in p["entities"] for e in small["entities"]))
            self.assertEqual(p["underground_pairs"], [])
            self.assertFalse(any("pickup_position" in e or "drop_position" in e for e in p["entities"]))
        self.assertEqual(chemical_science_rates(c, 4)["science_per_minute"], 10)

    def test_parallel_reservation_fits_a_real_return_and_four_more_assemblers(self):
        from factorio_agent import parallel_science as row

        builder = FactoryBuilder.__new__(FactoryBuilder)
        core = chemical_science_core(catalog(), 0.5, 0.5, 4, parallel=True)
        hardware = core["entities"] + core["output_access"]
        live = [dict(e, unit_number=i) for i, e in enumerate(hardware, 1)]
        blue = dict(core=core, bindings={row._key(e): e["unit_number"] for e in live})
        board = dict(blocks={row.OWNER: dict(entities=hardware)})
        with patch.object(row, "preflight", return_value=dict(ok=True, clear_obstacles=[])):
            plan = row.prepare(None, builder, dict(world_id="w", entities=live), blue, board)
        self.assertEqual(plan["required_items"][row.MACHINE], 4)
        cells = builder._occupied_by_plan(plan["entities"])
        (x0, y0), (x1, y1) = core["reserved_area"]
        self.assertTrue(all(x0 <= x < x1 and y0 <= y < y1 for x, y in cells))
        self.assertFalse(cells & builder._occupied_by_plan(hardware))

    def test_changed_category_or_overloaded_native_recipe_is_rejected(self):
        c = catalog()
        c.recipes[PRODUCT]["category"] = "chemistry"
        with self.assertRaises(ValueError):
            chemical_science_rates(c)
        c = catalog()
        c.recipes[PRODUCT]["ingredients"][0]["amount"] = 100
        with self.assertRaises(ValueError):
            chemical_science_rates(c)

    def test_missing_lane_wrong_long_arm_and_future_collision_fail_static_audit(self):
        c = catalog()
        p = chemical_science_core(c, 0.5, 0.5)
        p["entities"] = [e for e in p["entities"] if xy(e) != (0.5, 4.5)]
        self.assertFalse(audit_chemical_science_core(p, c)["ok"])
        p = chemical_science_core(c, 0.5, 0.5)
        next(e for e in p["entities"] if e["name"] == "long-handed-inserter")["name"] = "inserter"
        self.assertFalse(audit_chemical_science_core(p, c)["ok"])
        p = chemical_science_core(c, 0.5, 0.5)
        p["entities"].append(entity("small-electric-pole", 15.5, 6.5))
        self.assertIn("future_blue_slot_occupied", audit_chemical_science_core(p, c)["errors"])

    def test_missing_empty_tail_reveals_native_both_lane_engine_corner(self):
        c = catalog()
        p = chemical_science_core(c, 0.5, 0.5)
        p["entities"] = [e for e in p["entities"] if xy(e) != (-1.5, 3.5)]
        self.assertTrue(
            any(s.startswith("blue_mixed_lane_mismatch") for s in audit_chemical_science_core(p, c)["errors"])
        )

    def test_rotated_row_uses_north_arms_and_turns_inside_east_edge(self):
        labs = lab_row(17.5, -111.5)
        labs["site_transform"] = {"rotation": 8}
        for e in labs["entities"]:
            x, y = xy(e)
            e.update(position={"x": -x, "y": -y}, direction=(e.get("direction", 0) + 8) % 16)
        labs["reserved_area"] = [[-x, -y] for x, y in reversed(labs["reserved_area"])]
        before = deepcopy(labs)
        new = blue_lab_extension(labs)
        self.assertEqual(labs, before)
        self.assertEqual(new["outside_port"]["facing"], 12)
        self.assertEqual(xy(new["outside_port"]), (-15.5, 108.5))
        end = min((e for e in new["entities"] if e["name"] == "transport-belt"), key=xy)
        self.assertEqual(end["direction"], 8)
        self.assertNotIn((-15.5, 107.5), {xy(e) for e in new["entities"]})
        self.assertEqual([e["direction"] for e in new["entities"] if e["name"] == "long-handed-inserter"], [0] * 8)

    def test_quarter_turns_preserve_labs_and_feed_all_eight_from_the_side(self):
        from factorio_agent.site.transform import Transform, apply
        from factorio_agent.chemical_science import _arm_point, _hash

        for rotation in (4, 12):
            t = Transform(rotation=rotation)
            labs = apply(t, lab_row(17.5, -111.5))
            labs["site_transform"] = t.to_dict()
            ext = blue_lab_extension(labs)
            self.assertEqual(ext["original_geometry_hash"], _hash(labs["entities"]))
            self.assertEqual(ext["outside_port"]["facing"], t.direction(4))
            belts = {xy(e) for e in ext["entities"] if e["name"] == "transport-belt"}
            arms = [e for e in ext["entities"] if e["name"] == "long-handed-inserter"]
            self.assertEqual(len(arms), 8)
            self.assertEqual([_arm_point(e, -2) for e in arms], [lab["position"] for lab in ext["labs"]])
            self.assertTrue(all(tuple(_arm_point(e, 2).values()) in belts for e in arms))

    def test_western_return_is_relative_to_smelters_and_labs(self):
        board = {
            "blocks": {
                "smelting_district": {"reserved_area": [[-30, 10], [10, 42]]},
                "laboratories": {"reserved_area": [[32, 67], [48, 99]]},
            }
        }
        sources = {
            "engine-unit": port("engine-unit", 165.5, 23.5, 4),
            "advanced-circuit": port("advanced-circuit", 270.5, 22.5, 4),
            "sulfur": port("sulfur", -13.5, 85.5, 4),
        }
        band = (22, 28, 302, 56)
        lab = port(PRODUCT, 35.5, 66.5, 8)
        ctx = _western_return(band, board, sources, lab)
        self.assertEqual(ctx[0], (167.5, -32.5))
        turns = _western_turns(ctx, lab, lab)
        self.assertEqual(turns["via"], [(-41.5, -2.5, 8)])
        self.assertEqual(turns["then_via"], [(7.5, 101.5, 4)])
        self.assertIsNone(_western_return(band, {}, sources, dict(lab, facing=0)))
        sources["sulfur"] = port("sulfur", 80.5, 85.5, 4)
        self.assertIsNone(_western_return(band, board, sources, lab))

    def test_three_legs_keep_both_previous_routes_reserved(self):
        from factorio_agent import transport

        start = port(PRODUCT, 1.5, 1.5, 8)
        end = port(PRODUCT, 11.5, 11.5, 8)
        legs = [
            dict(ok=True, entities=[i], route_metrics=dict(length=6, turns=1), required_items={"transport-belt": 6})
            for i in range(3)
        ]
        with patch.object(transport, "_plan_connection", side_effect=legs) as plan:
            route = transport.waypoint_connection(
                None, None, {}, start, end, via=[(1.5, 5.5, 8)], then_via=[(7.5, 8.5, 4)]
            )
        self.assertEqual(plan.call_args.args[5], [0, 1])
        self.assertEqual(route["entities"], [0, 1, 2])
        self.assertEqual(route["required_items"]["transport-belt"], 18)
        self.assertEqual(route["ports"], [start, end])

    def test_horizontal_bus_routes_southern_inputs_around_opposite_ends(self):
        band = (-200, 10, 100, 38)
        board = {
            "blocks": {
                "smelting_district": {"reserved_area": [[104, 0], [153, 24]]},
                "logistic_science": {"reserved_area": [[80, 40], [96, 84]]},
            }
        }
        engine = port("engine-unit", -190.5, 42.5, 12)
        west = _outer_turns(band, board, engine, port("engine-unit", 5.5, -52.5, 4))
        self.assertTrue(all(x < band[0] and d == 0 for x, y, d in west["via"]))
        sulfur = port("sulfur", 53.5, 53.5, 4)
        target = port("sulfur", 31.5, -50.5, 12)
        east = _outer_turns(band, board, sulfur, target)
        self.assertTrue(all(x > 153 and y > 84 and d == 0 for x, y, d in east["via"]))
        self.assertEqual(_outer_turns(band, board, port("sulfur", 53.5, -2.5, 4), target), {})

    def test_corner_routes_reserve_return_and_cross_north_only_for_blocked_sulfur(self):
        band = (-20, -240, 10, 30)
        sources = {"engine-unit": port("engine-unit", 15.5, -110.5, 8), "sulfur": port("sulfur", -37.5, 33.5, 4)}
        args = (
            band,
            sources,
            port("chemical-science-pack", 15.5, -198.5, 12),
            port("chemical-science-pack", 20.5, 3.5, 4),
        )
        self.assertEqual(_corner_routes(*args, []), {})
        routes = _corner_routes(*args, [dict(name="small-electric-pole", position=dict(x=-34.5, y=33.5))])
        self.assertLess(routes["sulfur"]["then_via"][0][1], band[1])
        self.assertEqual(routes["chemical-science-pack"]["via"][0], (10.5, -118.5, 8))

    def test_northbound_engines_use_near_end_when_chemistry_and_labs_share_a_side(self):
        band = (-20, -240, 10, 30)
        west = port("engine-unit", -28.5, -190.5, 0)
        east = port("engine-unit", 45.5, -175.5, 4)
        sources = {"engine-unit": west, "advanced-circuit": east, "sulfur": east}
        self.assertEqual(_engine_crossing_side(band, sources, east), "east")
        self.assertIsNone(_engine_crossing_side(band, sources, west))
        self.assertEqual(
            _engine_crossing_side(band, {"engine-unit": east, "advanced-circuit": west, "sulfur": west}, west), "west"
        )
        x, y, direction = _bus_turn(band, west, east)
        self.assertTrue(band[0] < x < band[2] and y < band[1])
        self.assertEqual(direction, 4)
        self.assertGreater(_bus_turn(band, dict(west, facing=8), east)[1], band[3])

    def test_blue_return_uses_both_ends_only_when_horizontal_bus_divides_survey(self):
        band = (-20, 8, 284, 36)
        outlet = port(PRODUCT, 199.5, 1.5, 12)
        lab = port(PRODUCT, 8.5, 46.5, 8)
        turns = _lab_return_turns(band, outlet, lab)
        self.assertEqual(turns, [(286.5, 22.5, 8), (-23.5, 22.5, 8)])
        self.assertFalse(_lab_return_turns(band, outlet, outlet))
        self.assertFalse(_lab_return_turns(band, dict(outlet, item="sulfur"), lab))
        self.assertFalse(_lab_return_turns(band, port(PRODUCT, 280.5, 1.5, 12), lab))

    def test_opposite_flows_route_on_distinct_rows_beyond_the_bus_end(self):
        band = (-30, 0, -10, 150)
        left = port("engine-unit", -34.5, 110.5, 0)
        right = port("engine-unit", -8.5, 90.5, 4)
        east = _bus_turn(band, left, right)
        west = _bus_turn(band, right, left)
        self.assertEqual((east[2], west[2]), (4, 12))
        self.assertGreater(min(east[1], west[1]), band[3])
        self.assertNotEqual(east[1], west[1])
        self.assertIsNone(_bus_turn(band, right, right))

    def test_south_header_long_arms_skip_copper_row_and_preserve_all_original_labs(self):
        labs = lab_row(17.5, -111.5)
        before = deepcopy(labs)
        new = blue_lab_extension(labs)
        self.assertEqual(labs, before)
        self.assertEqual(xy(new["outside_port"]), (15.5, -107.5))
        self.assertEqual(xy(new["registered_port"]), (16.5, -107.5))
        self.assertEqual(sum(e["name"] == "long-handed-inserter" for e in new["entities"]), 8)
        self.assertTrue(all(e["direction"] == 8 for e in new["entities"] if e["name"] == "long-handed-inserter"))
        self.assertFalse(any(xy(e)[1] == -108.5 for e in new["entities"]))
        self.assertEqual(new["original_entities"], before["entities"])
        self.assertEqual(max(xy(e)[0] for e in new["entities"] if e["name"] == "transport-belt"), 45.5)


class BlueControllerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cat = catalog()
        self.game = SimpleNamespace(
            cfg=SimpleNamespace(runtime_dir=self.root), query=Mock(return_value={"ok": True, "pole_index": 1})
        )
        self.builder = SimpleNamespace(
            _occupied_by_plan=FactoryBuilder.__new__(FactoryBuilder)._occupied_by_plan,
            ensure_plan=Mock(return_value={"type": "craft", "recipe": "assembling-machine-1", "count": 1}),
        )
        self.perim = SimpleNamespace(
            prepare_coverage=Mock(return_value={"ok": True}),
            ensure_coverage=Mock(return_value=None),
            coverage_proof=Mock(return_value={"complete": True}),
        )
        self.labs = lab_row(17.5, -111.5)
        self.science = SimpleNamespace(
            state={"world_id": "w", "catalog_fingerprint": "c", "labs": self.labs, "plan": deepcopy(self.labs)}
        )
        self.copper = [entity("transport-belt", 16.5 + i, -108.5, 4) for i in range(30)]
        self.board = {
            "world_id": "w",
            "catalog_fingerprint": "c",
            "blocks": {
                "laboratories": self.labs,
                "green": {"reserved_area": [[39, -82], [71, -54]], "entities": self.copper},
            },
        }
        (self.root / "pcb-board.json").write_text(json.dumps(self.board))
        (self.root / "automation-science.json").write_text(json.dumps(self.science.state))
        self.sources = {}
        self.components = {}
        for index, item in enumerate(("engine-unit", "advanced-circuit", "sulfur")):
            source = dict(
                port(item, 190.5 + index * 5, -50.5, 4, direction="output"),
                name="transport-belt",
                unit_number=100 + index,
                world_id="w",
            )
            self.sources[item] = source
            plan = _plan([entity("transport-belt", *xy(source), 4)], [source])
            state = {
                "phase": "verified",
                "world_id": "w",
                "catalog_fingerprint": "c",
                "plan": plan,
                "core": {
                    "reserved_area": [[114, -115], [145, -96]] if item == "engine-unit" else [[48, -120], [79, -98]]
                },
            }
            if item == "sulfur":
                state = {
                    "world_id": "w",
                    "catalog_fingerprint": "c",
                    "products": {"sulfur": {"phase": "verified", "plan": plan}},
                }
            self.components[item] = SimpleNamespace(
                state=state, proof=Mock(return_value={"source" if item == "sulfur" else "output": source})
            )
        self.obs = {
            "ok": True,
            "world_id": "w",
            "tick": 10,
            "technologies": {PRODUCT: True},
            "enabled_recipes": {
                name: True for name in (PRODUCT, "assembling-machine-1", "inserter", "long-handed-inserter")
            },
            "entities": [dict(e, unit_number=1000 + i) for i, e in enumerate(self.labs["entities"] + self.copper)]
            + [dict(e, direction=4) for e in self.sources.values()],
        }
        self.c = ChemicalScience(
            self.game,
            self.builder,
            self.cat,
            self.perim,
            engine=self.components["engine-unit"],
            advanced=self.components["advanced-circuit"],
            chemical=self.components["sulfur"],
            science=self.science,
        )
        self.land = patch(
            "factorio_agent.chemical_science.survey_slots", return_value={"ok": True, "legal": [1]}
        ).start()
        self.preflight = patch(
            "factorio_agent.chemical_science.preflight", return_value={"ok": True, "clear_obstacles": []}
        ).start()
        self.route = patch(
            "factorio_agent.chemical_science.plan_connection",
            side_effect=lambda game, builder, obs, source, dest, reserved: _plan(
                [entity("transport-belt", *xy(dest), dest["facing"])],
                [],
                underground_pairs=[],
                route_metrics={"length": 10, "turns": 1},
            ),
        ).start()
        self.power = patch(
            "factorio_agent.chemical_science.connect_power_groups", return_value={"ok": True, "entities": []}
        ).start()
        self.addCleanup(patch.stopall)

    def install(self):
        self.c.state = self.c.prepare(self.obs)
        self.assertTrue(self.c.state["ok"], self.c.state)
        actual = {(e["name"], *xy(e)) for e in self.obs["entities"]}
        self.obs["entities"] += [
            dict(e, unit_number=5000 + i)
            for i, e in enumerate(self.c.state["plan"]["entities"])
            if (e["name"], *xy(e)) not in actual
        ]
        self.assertIsNone(self.c._bind(self.obs))

    def test_readonly_four_routes_whole_future_preflight_and_exact_lab_apron(self):
        before = {p.name: p.read_bytes() for p in self.root.iterdir()}
        with patch("factorio_agent.chemical_science._atomic_json") as write:
            result = self.c.prepare(self.obs)
            write.assert_not_called()
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.route.call_count, 4)
        self.assertEqual(self.preflight.call_count, 2)
        self.assertEqual(self.c.state, {})
        self.assertFalse(self.c.path.exists())
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.root.iterdir()})
        self.assertEqual(self.route.call_args.args[4]["position"], {"x": 15.5, "y": -107.5})
        self.assertEqual(result["lab_interface"]["apron"], [{"x": 15.5, "y": -107.5}, {"x": 16.5, "y": -107.5}])
        self.assertEqual(len([e for e in result["retained_lab_units"] if e["name"] == "lab"]), 8)
        self.assertEqual(result["sources"], self.sources)
        self.builder.ensure_plan.assert_not_called()

    def test_a_site_service_supplies_the_block_without_producer_core_offsets(self):
        from factorio_agent import block_sites
        from factorio_agent.chemical_science import chemical_science_core
        from factorio_agent.site.geometry import Rect

        _, _, dx, dy = block_sites.footprint(lambda x, y: chemical_science_core(self.cat, x, y, parallel=True))
        kept = []

        class Site:
            def allocate_candidates(self, kind, w, h, *, name, count, returns_to_bus, world_id):
                return [SimpleNamespace(name=name + "#0", rect=Rect(150, -40, 150 + w, -40 + h))]

            def keep_only(self, prefix, keep, world_id=None):
                kept.append((prefix, keep))

        self.c.site = Site()
        del self.components["engine-unit"].state["core"]  # a planned world's engine row has no fixed core
        ready = self.c.prepare(self.obs)
        self.assertTrue(ready["ok"], ready)
        self.assertEqual(ready["core"]["anchor"], {"x": 150 + dx, "y": -40 + dy})
        self.assertTrue(ready["core"]["parallel_reservation"])
        self.assertEqual(ready["plan"]["reserved_area"], [[150, -40], [181, -24]])
        self.assertEqual(ready["site_allocation"], "chemical_science_production#0")
        self.c.step(self.obs)
        self.assertIn(("chemical_science_production#", "chemical_science_production#0"), kept)

    def test_vertical_bus_surveys_the_producer_side_with_room_for_a_second_row(self):
        from factorio_agent import block_sites

        self.c.site = Mock()
        with (
            patch.object(block_sites, "anchors", return_value=[((-50.5, -40.5), "west")]),
            patch.object(block_sites, "fluid_sites", side_effect=[[(210.5, -40.5)], [(220.5, -40.5)]]) as survey,
            patch("factorio_agent.transport.bus_band", return_value=(0, -300, 28, 0)),
        ):
            ready = self.c.prepare(self.obs)
        self.assertTrue(ready["ok"], ready.get("reason"))
        self.assertEqual(ready["core"]["anchor"], {"x": 210.5, "y": -40.5})
        self.assertIsNone(ready["site_allocation"])
        self.assertTrue(ready["core"]["parallel_reservation"])
        self.assertIn(self.board["blocks"]["green"]["reserved_area"], survey.call_args.kwargs["reserved"])

    def test_narrow_site_can_still_start_the_original_blue_block(self):
        from factorio_agent.site.geometry import Rect

        site = self.c.site = Mock()
        site.allocate_candidates.side_effect = lambda kind, w, h, **kw: (
            [SimpleNamespace(name=kw["name"] + "#0", rect=Rect(150, -40, 150 + w, -40 + h))] if h == 13 else []
        )
        ready = self.c.prepare(self.obs)
        self.assertTrue(ready["ok"], ready)
        self.assertEqual([call.args[2] for call in site.allocate_candidates.call_args_list], [16, 13])
        self.assertNotIn("parallel_reservation", ready["core"])
        self.assertEqual(ready["plan"]["reserved_area"], [[150, -40], [181, -27]])

    def test_pipe_beside_circuit_bank_reserves_separate_blue_return_and_engine_bypass(self):
        from factorio_agent.site.geometry import Rect

        engine = self.sources["engine-unit"]
        engine["facing"] = 8
        next(e for e in self.obs["entities"] if e.get("unit_number") == 100)["direction"] = 8
        circuit = self.components["advanced-circuit"].state["plan"]
        circuit["reserved_area"] = [[189, -38], [220, -16]]
        pipes = [entity("pipe", 188.5, y) for y in (-37.5, -16.5)]
        self.assertIsNone(_engine_bypass(engine, circuit, pipes[:1]))
        self.assertIsNone(_engine_bypass(dict(engine, facing=4), circuit, pipes))
        self.obs["entities"].extend(pipes)
        site = self.c.site = Mock()
        site.allocate_candidates.side_effect = lambda kind, w, h, **kw: [
            SimpleNamespace(name=kw["name"] + "#0", rect=Rect(189, 12, 189 + w, 12 + h))
        ]
        with patch(
            "factorio_agent.transport.waypoint_connection",
            return_value=_plan([], [], underground_pairs=[], route_metrics={"length": 100, "turns": 8}),
        ) as waypoint:
            ready = self.c.prepare(self.obs)
        self.assertTrue(ready["ok"], ready)
        self.assertEqual(ready["core"]["reserved_area"][0][0], 193)
        self.assertEqual(waypoint.call_args.kwargs["via"], [(222.5, -43.5, 8)])
        self.assertTrue(waypoint.call_args.kwargs["short_legs"])
        self.assertEqual(self.route.call_count, 3)

    def test_a_verified_block_extends_in_place_into_its_reserved_slots(self):
        from factorio_agent import pack_growth, postmortem

        self.install()
        self.c.state["phase"] = "verified"
        self.c._save()
        board = json.loads((self.root / "pcb-board.json").read_text(encoding="utf-8"))
        board["blocks"]["chemical_science_production"] = self.c.state["plan"]
        (self.root / "pcb-board.json").write_text(json.dumps(board))
        old = {(e["name"], *xy(e)) for e in self.c.state["plan"]["entities"]}
        view = pack_growth.block_view(self.c.state, PRODUCT)
        self.assertEqual((view["machines"], len(view["slots"])), (2, 2))
        # Pure plan first (the science_growth dry run), then the step commits it.
        ex = SimpleNamespace(blue=self.c)
        dry = postmortem.DRY_RUN["science_growth"].prepare(ex, self.obs, {"pack": PRODUCT, "machines": 3})
        self.assertTrue(dry["ok"], dry)
        self.assertEqual(len(dry["core"]["machines"]), 3)
        self.assertIsNone(self.c.growth_proof(self.obs, {"pack": PRODUCT, "machines": 3}))
        result = self.c.grow(self.obs, {"pack": PRODUCT, "machines": 3})
        self.assertEqual(result["recipe"], "assembling-machine-1")  # the builder builds the grown plan
        s = self.c.state
        self.assertEqual((self.c.built_count(), s["phase"]), (3, "build"))
        new = {(e["name"], *xy(e)) for e in s["plan"]["entities"]}
        self.assertLess(old, new)
        published = json.loads((self.root / "pcb-board.json").read_text(encoding="utf-8"))
        self.assertEqual(published["blocks"]["chemical_science_production"], s["plan"])
        self.assertEqual(len(s["core"]["growth_slots"]), 1)

    def test_a_planned_world_engine_belt_row_is_the_engine_source(self):
        self.components["engine-unit"].state = {}  # no fixed engine block on a planned world
        self.assertEqual(self.c._sources(self.obs)["item"], "engine-unit")
        out = {k: v for k, v in self.sources["engine-unit"].items() if k not in ("unit_number", "world_id", "name")}
        row = {"world_id": "w", "phase": "verified", "line": {"output": out}, "plan": {"entities": []}}
        (self.root / "production-row-engine-unit__belt.json").write_text(json.dumps(row))
        ready = self.c._sources(self.obs)
        self.assertTrue(ready["ok"], ready)
        self.assertEqual(ready["sources"]["engine-unit"]["unit_number"], self.sources["engine-unit"]["unit_number"])

    def test_no_site_block_is_a_named_site_failure(self):
        from factorio_agent import plan_needs

        self.c.site = SimpleNamespace(allocate_candidates=lambda *a, **k: [], keep_only=lambda *a, **k: None)
        failed = self.c.prepare(self.obs)
        self.assertEqual(failed["reason"], "blue_science_no_site_allocation")
        self.assertEqual(plan_needs.from_result("chemical_science", failed)["kind"], "site")

    def test_missing_natural_technology_or_each_uncommissioned_source_gates_all_cost(self):
        self.assertEqual(
            self.c.prepare({**self.obs, "technologies": {}})["reason"],
            "native_chemical_science_technology_and_recipes_required",
        )
        for item in self.sources:
            state = self.components[item].state
            entry = state["products"]["sulfur"] if item == "sulfur" else state
            entry["phase"] = "build"
            result = self.c.prepare(self.obs)
            self.assertEqual(result["reason"], "commissioned_automatic_blue_ingredient_producer_required")
            self.assertEqual(result["item"], item)
            entry["phase"] = "verified"
        self.assertFalse(self.c.path.exists())
        self.assertEqual(self.route.call_count, 0)

    def test_blue_completes_only_reserved_missing_labs_before_preparing(self):
        lab = next(q for q in self.labs["entities"] if q["name"] == "lab")
        self.obs["entities"] = [q for q in self.obs["entities"] if xy(q) != xy(lab)]
        stage = dict(labs=6, lab_slots=8, machines=2, growth_entities=[lab])
        self.science.state["stage"] = stage
        self.science.grow = Mock(return_value=dict(type="craft", recipe="lab"))
        self.assertEqual(self.c.step(self.obs)["recipe"], "lab")
        self.science.grow.assert_called_once_with(self.obs, dict(labs=8, machines=2))
        stage["growth_entities"] = []
        self.assertEqual(self.c.step(self.obs)["reason"], "original_owned_laboratory_asset_changed")
        self.science.grow.assert_called_once()

    def test_northbound_pipe_crossing_turns_before_bus_boundary(self):
        ext = _plan(
            [entity("transport-belt", 2.5, 0.5, 0)],
            [],
            registered_port=port(PRODUCT, 2.5, 0.5, 0),
            outside_port=port(PRODUCT, 2.5, 1.5, 0),
        )
        _cross_inlet_pipe(ext, {"entities": [entity("pipe", 2.5, 1.5)]}, (-20, 4, 10, 12))
        self.assertEqual(xy(ext["outside_port"]), (1.5, 3.5))
        self.assertEqual(ext["outside_port"]["facing"], 4)
        self.assertIn(entity("transport-belt", 2.5, 3.5, 0), ext["entities"])
        self.assertEqual(ext["required_items"], {"transport-belt": 1, "underground-belt": 2})

    def test_pipe_at_lab_inlet_is_crossed_without_hiding_a_pickup(self):
        old = blue_lab_extension(self.labs)
        pipe = dict(entity("pipe", *xy(old["outside_port"])), unit_number=970)
        self.obs["entities"].append(pipe)
        result = self.c._lab_context(self.obs)
        self.assertTrue(result["ok"], result.get("reason"))
        ext = result["extension"]
        (pair,) = ext["underground_pairs"]
        self.assertEqual(tuple(pair["output"]), xy(old["registered_port"]))
        self.assertNotIn(xy(pipe), {xy(e) for e in ext["entities"]})
        self.assertEqual(ext["ports"], [ext["outside_port"]])
        self.obs["entities"].append(dict(entity("pipe", *pair["input"]), unit_number=971))
        self.assertEqual(
            self.c._lab_context(self.obs)["reason"], "new_blue_lab_interface_occupied_by_unowned_existing_asset"
        )

    def test_existing_pole_between_labs_is_bridged_only_with_all_pickups_exposed(self):
        pole = dict(entity("small-electric-pole", 19.5, -107.5), unit_number=999)
        self.obs["entities"].append(pole)
        plan = self.c.prepare(self.obs)
        self.assertTrue(plan["ok"], plan)
        interface = plan["lab_interface"]
        (pair,) = interface["underground_pairs"]
        self.assertIn(pair, plan["plan"]["underground_pairs"])
        self.assertNotIn(xy(pole), {xy(e) for e in plan["plan"]["entities"]})
        belts = {xy(e)[0] for e in interface["entities"] if e["name"] == "transport-belt"}
        self.assertTrue(all(xy(lab)[0] in belts for lab in interface["labs"]))
        pole["position"]["x"] -= 1
        self.assertEqual(
            self.c.prepare(self.obs)["reason"], "new_blue_lab_interface_occupied_by_unowned_existing_asset"
        )

    def test_identical_copper_belt_on_blue_header_is_rejected_despite_can_place_success(self):
        self.obs["entities"].append(
            dict(entity("transport-belt", 17.5, -107.5, 4), unit_number=999, belt_inventory={"copper-plate": 8})
        )
        result = self.c.prepare(self.obs)
        self.assertEqual(result["reason"], "new_blue_lab_interface_occupied_by_unowned_existing_asset")
        self.assertEqual(self.route.call_count, 0)

    def test_unbuilt_external_tunnel_or_approach_halo_blocks_lab_interface(self):
        self.board["blocks"]["future"] = {
            "reserved_area": [[200, 0], [210, 10]],
            "entities": [entity("transport-belt", 14.5, -107.5, 4)],
        }
        (self.root / "pcb-board.json").write_text(json.dumps(self.board))
        self.assertEqual(
            self.c.prepare(self.obs)["reason"], "blue_lab_interface_conflicts_with_unbuilt_external_hardware"
        )
        self.assertEqual(self.route.call_count, 0)

    def test_whole_future_core_area_avoids_unbuilt_external_hardware(self):
        self.board["blocks"]["future"] = {
            "reserved_area": [[300, 0], [310, 10]],
            "entities": [entity("transport-belt", 166.5, -97.5, 4)],
        }
        (self.root / "pcb-board.json").write_text(json.dumps(self.board))
        result = self.c.prepare(self.obs)
        self.assertTrue(result["ok"], result)
        self.assertNotEqual(result["core"]["reserved_area"], [[147, -104], [178, -91]])

    def test_single_twelve_route_budget_is_shared_across_all_candidate_cores(self):
        self.land.return_value = {"ok": True, "legal": list(range(1, 7))}

        def route(game, builder, obs, source, dest, reserved):
            if source["item"] == "sulfur":
                return {"ok": False, "reason": "no_clean_trunk_corridor", "visited": 400}
            return _plan([], [], underground_pairs=[], route_metrics={"length": 10, "turns": 1})

        self.route.side_effect = route
        result = self.c.prepare(self.obs)
        self.assertFalse(result["ok"])
        self.assertEqual(result["route_attempts"], 12)
        self.assertEqual(self.route.call_count, 12)

    def test_route_failure_keeps_precise_bounded_evidence_and_no_failed_checkpoint(self):
        self.route.side_effect = lambda *args: {
            "ok": False,
            "reason": "no_clean_trunk_corridor",
            "visited": 321,
            "path": ["huge"] * 100,
        }
        result = self.c.step(self.obs)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["evidence"]["failures"][0]["detail"]["visited"], 321)
        self.assertNotIn('"path"', json.dumps(result))
        self.assertFalse(self.c.path.exists())

    def test_original_units_and_protected_post_gate_before_new_factory_construction(self):
        self.install()
        self.perim.ensure_coverage.return_value = {"type": "craft", "recipe": "firearm-magazine", "count": 10}
        self.assertEqual(self.c.step(self.obs)["recipe"], "firearm-magazine")
        self.builder.ensure_plan.assert_not_called()
        self.perim.ensure_coverage.return_value = None
        self.preflight.return_value = {"ok": False, "reason": "turret_on_feed"}
        self.assertEqual(self.c.step(self.obs)["reason"], "blue_site_changed_after_defense")
        self.builder.ensure_plan.assert_not_called()
        lab = next(e for e in self.obs["entities"] if e["name"] == "lab")
        lab["unit_number"] += 1
        self.assertEqual(self.c.step(self.obs)["reason"], "blue_original_lab_asset_missing_or_replaced")

    def test_authorized_blue_build_continues_but_cannot_finish_during_bound_red_growth(self):
        from factorio_agent.advanced_circuits import OWNER, _hash

        self.install()
        self.c.state["construction_authorized"] = True
        item = "advanced-circuit"
        red = self.components[item].state
        original = self.c.state["source_plan_revisions"][item]
        red["phase"] = "build"
        red["plan"] = dict(red["plan"], extended=True)
        self.board["blocks"][OWNER] = red["plan"]

        def publish():
            red["growth_revision"] = dict(parent=original, current=_hash(red["plan"]))
            (self.root / "pcb-board.json").write_text(json.dumps(self.board))

        publish()
        self.perim.ensure_coverage.return_value = None
        self.builder.ensure_plan.return_value = dict(type="build_many")
        self.assertEqual(self.c.step(self.obs).get("type"), "build_many")
        self.builder.ensure_plan.return_value = dict(status="succeeded")
        with patch.object(self.c, "proof") as proof:
            self.assertEqual(self.c.step(self.obs)["reason"], "blue_extension_waits_for_fresh_supplies")
            proof.assert_not_called()
        self.assertEqual(self.c.state["source_plan_revisions"][item], original)
        red["growth_revision"]["parent"] = "other"
        self.assertEqual(self.c.step(self.obs)["reason"], "blue_bound_producer_plan_changed")
        publish()
        outlet = next(e for e in self.obs["entities"] if e.get("unit_number") == 101)
        outlet["unit_number"] += 1
        self.assertEqual(self.c.step(self.obs)["reason"], "blue_bound_ingredient_outlet_changed")
        outlet["unit_number"] -= 1
        red["plan"]["ports"] = [dict(red["plan"]["ports"][0], facing=8)]
        publish()
        self.assertEqual(self.c.step(self.obs)["reason"], "blue_bound_producer_plan_changed")

    def test_two_red_extensions_require_exact_parent_and_original_plan(self):
        from factorio_agent.advanced_circuits import OWNER, _hash
        from factorio_agent.block_sites import extended

        item = "advanced-circuit"
        red = self.components[item].state
        red["plan"]["underground_pairs"] = []
        self.install()
        self.c.state["construction_authorized"] = True
        original = self.c.state["source_plan_revisions"][item]
        base = red["plan"]["entities"]

        def core(catalog, x, y, count):
            added = [entity("transport-belt", x + i, y, 4) for i in range(2, count)]
            return dict(anchor=dict(x=x, y=y), red_machines=[{}] * count, entities=base + added, underground_pairs=[])

        red["core"] = core(self.cat, 20.5, 10.5, 2)
        for n in (3, 4):
            new = core(self.cat, 20.5, 10.5, n)
            parent = _hash(red["plan"])
            red.update(plan=extended(red, new)["plan"], core=new)

        def check():
            current = _hash(red["plan"])
            red["growth_revision"] = dict(parent=parent, current=current)
            self.board["blocks"][OWNER] = red["plan"]
            (self.root / "pcb-board.json").write_text(json.dumps(self.board))
            revisions = {**self.c.state["source_plan_revisions"], item: current}
            return self.c._red_extension(self.obs, revisions)

        with patch("factorio_agent.advanced_circuits.advanced_circuit_core", core):
            for phase in ("build", "verified"):
                red["phase"] = phase
                self.assertTrue(check())
            self.assertEqual(self.c.state["source_plan_revisions"][item], original)
            saved, parent = parent, "wrong"
            self.assertFalse(check())
            parent = saved
            red["plan"]["entities"][-1]["direction"] = 8
            self.assertFalse(check())

    def test_rebind_only_published_red_growth_with_same_proven_output(self):
        from factorio_agent.advanced_circuits import OWNER, _hash

        self.install()
        item = "advanced-circuit"
        red = self.components[item]
        st = red.state
        old = self.c.state["source_plan_revisions"][item]
        st["plan"] = dict(st["plan"], extended=True)
        st["growth_revision"] = dict(parent=old, current=_hash(st["plan"]))
        self.assertEqual(self.c.step(self.obs)["reason"], "blue_bound_producer_plan_changed")
        self.board["blocks"][OWNER] = st["plan"]
        (self.root / "pcb-board.json").write_text(json.dumps(self.board))
        st["phase"] = "build"
        self.assertEqual(self.c.step(self.obs)["status"], "blocked")
        st["phase"] = "verified"
        red.proof.return_value = None
        self.assertEqual(self.c.step(self.obs)["status"], "waiting")
        self.assertEqual(self.c.state["source_plan_revisions"][item], old)
        red.proof.return_value = dict(output=self.sources[item])
        self.perim.ensure_coverage.return_value = dict(type="craft", recipe="firearm-magazine", count=10)
        self.c.step(self.obs)
        self.assertEqual(self.c.state["source_plan_revisions"][item], _hash(st["plan"]))
        self.assertEqual(self.c.state["sources"][item], self.sources[item])

    def test_only_feed_bound_iron_starved_circuits_during_red_expansion(self):
        from factorio_agent.advanced_circuits import OWNER, _key
        from factorio_agent.science_engine_supply import commission_red_iron

        red = dict(
            entity("assembling-machine-1", 1.5, 0.5, recipe="advanced-circuit"),
            unit_number=10,
            status_name="item_ingredient_shortage",
            products_finished=1,
            inventory={},
            electric_network_connected=True,
        )
        green = dict(
            red, unit_number=20, recipe="electronic-circuit", position=dict(x=5.5, y=0.5), inventory={"copper-cable": 4}
        )
        state = self.components["advanced-circuit"].state
        state.update(phase="build", core=dict(red_machines=[{}, {}, {}]), bindings={_key(red): 10, _key(green): 20})
        ex = SimpleNamespace(
            advanced_circuits=self.components["advanced-circuit"],
            catalog=SimpleNamespace(fingerprint="c"),
            production_rows=SimpleNamespace(_board=lambda obs: dict(blocks={OWNER: state["plan"]})),
            game=SimpleNamespace(backend="assisted"),
        )
        obs = dict(world_id="w", entities=[red, green], inventory={"iron-plate": 70})
        act = commission_red_iron(ex, obs)
        self.assertEqual((act["item"], act["count"], act["unit_number"]), ("iron-plate", 50, 20))
        state["phase"] = "verified"
        self.assertIsNone(commission_red_iron(ex, obs))
        self.assertEqual(commission_red_iron(ex, obs, recheck=True), act)
        state["phase"] = "build"
        red["products_finished"] = 0
        self.assertIsNone(commission_red_iron(ex, obs))
        red["products_finished"] = 1
        green["unit_number"] = 30
        self.assertIsNone(commission_red_iron(ex, obs))

    def test_bound_producer_plan_and_source_unit_change_block_before_builder(self):
        self.install()
        plan = self.components["engine-unit"].state["plan"]
        plan["changed"] = True
        self.assertEqual(self.c.step(self.obs)["reason"], "blue_bound_producer_plan_changed")
        del plan["changed"]
        source = next(e for e in self.obs["entities"] if e.get("unit_number") == 100)
        source["unit_number"] += 500
        self.assertEqual(self.c.step(self.obs)["reason"], "blue_bound_ingredient_outlet_changed")
        self.builder.ensure_plan.assert_not_called()

    def test_only_port_metadata_is_published_idempotently_not_blue_entities_in_green_lab_view(self):
        self.install()
        before = deepcopy(self.science.state)
        self.assertIsNone(self.c._publish_lab_port(self.obs))
        self.assertIsNone(self.c._publish_lab_port(self.obs))
        self.assertEqual(self.science.state["labs"]["entities"], before["labs"]["entities"])
        self.assertEqual(self.science.state["plan"], before["plan"])
        self.assertEqual(
            self.science.state["labs"]["ports"],
            before["labs"]["ports"] + [self.c.state["lab_interface"]["registered_port"]],
        )
        board = json.loads((self.root / "pcb-board.json").read_text())
        self.assertEqual(board["blocks"]["laboratories"], self.science.state["labs"])
        self.assertEqual(board["blocks"]["green"]["entities"], self.copper)

    @unittest.skipUnless(LuaRuntime, "optional executable Lua runtime")
    def test_actual_lua_three_inputs_power_normal_quality_long_lab_arms_and_all_eight_stocks(self):
        self.install()
        lua = LuaRuntime(unpack_returned_tuples=True)

        def table(value):
            if isinstance(value, dict):
                return lua.table_from({k: table(v) for k, v in value.items()})
            if isinstance(value, list):
                return lua.table_from([table(v) for v in value])
            return value

        def decode(value):
            if not hasattr(value, "items"):
                return value
            pairs = dict(value.items())
            if pairs and all(type(k) is int for k in pairs) and set(pairs) == set(range(1, len(pairs) + 1)):
                return [decode(pairs[i]) for i in range(1, len(pairs) + 1)]
            return {k: decode(v) for k, v in pairs.items()}

        lua.globals().helpers = lua.table_from({"json_to_table": lambda raw: table(json.loads(raw))})
        lua.execute("""f={};s={};game={tick=20};defines={inventory={crafter_input=1,lab_input=2}};entities={}
powered=true;wrong_recipe=false;wrong_quality=false;foreign_item=false;wrong_lane=false;empty_output=false;last_lab_empty=false
function k(q)return q.name..":"..q.position.x..":"..q.position.y end
function target(p,name)return entities[name..":"..p.x..":"..p.y]end
function belt(q,items)
 q.force=f;q.surface=s;q.get_max_transport_line_index=function()return 2 end
 q.get_transport_line=function(index)return{get_contents=function()
  if gap and q.is_outlet then return{}end
  local result={};for _,name in ipairs(items[wrong_lane and 3-index or index]or{})do
   if empty_output and name=="chemical-science-pack"then return{}end
   if empty_engines and name=="engine-unit"then return{}end
   result[#result+1]={name=foreign_item and"copper-plate"or name,quality=wrong_quality and"uncommon"or"normal",count=1}end
  return result end}end;entities[k(q)]=q;return q
end
function machine(q)
 q.force=f;q.surface=s;q.energy=100;q.products_finished=1;q.is_connected_to_electric_network=function()return powered end
 q.get_recipe=function()return{name=wrong_recipe and"electronic-circuit"or"chemical-science-pack"}end
 q.get_inventory=function()return{{valid_for_read=not empty_input,count=2,name=foreign_item and"copper-plate"or"engine-unit",quality={name=wrong_quality and"uncommon"or"normal"}}}end
 q.get_output_inventory=function()return{{valid_for_read=true,name="chemical-science-pack",quality={name="normal"}}}end
 entities[k(q)]=q;return q
end
function arm(q)
 q.force=f;q.surface=s;q.energy=100;q.is_connected_to_electric_network=function()return powered end
 q.drop_position={x=q.drop_position.x,y=q.drop_position.y+.2};q.held_stack={valid_for_read=false};entities[k(q)]=q;return q
end
function lab(q,index)
 q.force=f;q.surface=s;q.energy=100;q.is_connected_to_electric_network=function()return powered end
 q.status=index==1 and 1 or 2
 q.get_inventory=function()return{
  {valid_for_read=not red_gap or index==1,name="automation-science-pack",count=2,quality={name="normal"}},
  {valid_for_read=not green_gap,name="logistic-science-pack",count=2,quality={name="normal"}},
  {valid_for_read=not all_blue_consumed,name="chemical-science-pack",count=last_lab_empty and index==8 and 0 or 2,quality={name=wrong_quality and"uncommon"or"normal"}}}end
 entities[k(q)]=q;return q
end""")
        state = self.c.state
        core = state["core"]
        audit = state["audit"]
        units = state["bindings"]

        def bound(e):
            return dict(e, unit_number=units[_key(e)])

        for e in core["machines"]:
            lua.globals().machine(table(bound(e)))
        for e in audit["arm_targets"]:
            lua.globals().arm(table(bound(e)))
        for e in audit["belt_contracts"]:
            items = e["allowed_items"]
            lua.globals().belt(table(bound(e)), table([items, items]))
        for m in core["machines"]:
            point = xy(m)[0], xy(m)[1] - 3
            e = next(e for e in audit["belt_contracts"] if xy(e) == point)
            lua.globals().belt(table(bound(e)), table([["engine-unit"], ["advanced-circuit"]]))
        for e in state["lab_interface"]["entities"]:
            if e["name"] == "transport-belt":
                lua.globals().belt(table(bound(e)), table([[PRODUCT], [PRODUCT]]))
            else:
                q = dict(
                    bound(e),
                    pickup_position={"x": xy(e)[0], "y": xy(e)[1] + 2},
                    drop_position={"x": xy(e)[0], "y": xy(e)[1] - 2},
                )
                lua.globals().arm(table(q))
        for source in state["sources"].values():
            lua.globals().belt(
                table(dict(source, name="transport-belt", direction=source["facing"])),
                table([[source["item"]], [source["item"]]]),
            )
        outlet = dict(core["ports"][-1], name="transport-belt")
        lua.globals().belt(table(dict(bound(outlet), direction=12, is_outlet=True)), table([[PRODUCT], [PRODUCT]]))
        for i, q in enumerate(e for e in state["retained_lab_units"] if e["name"] == "lab"):
            lua.globals().lab(table(q), i + 1)
        self.game.query.side_effect = lambda body: decode(
            lua.execute("return(function() " + " ".join(body.splitlines()) + " end)()")
        )
        proof = self.c.proof(self.obs)
        self.assertIsNotNone(proof, self.c.last_proof_failure)
        self.assertEqual(len(proof["science_units"]), 2)
        self.assertEqual(len(proof["lab_units"]), 8)
        self.assertEqual(proof["lab_science_stock"], 16)
        self.assertEqual(proof["source"], proof["output"])
        lua.execute("gap=true")
        flowing = self.c.proof(self.obs)["native"]
        self.assertEqual(flowing["outlet_count"], 0)
        self.assertGreater(flowing["blue_science"], 0)
        lua.execute("gap=false")
        lua.execute("empty_engines=true")
        self.assertEqual(self.c.proof(self.obs)["native"]["normal_core_items"]["engine-unit"], 4)
        lua.execute("empty_input=true")
        self.assertIsNone(self.c.proof(self.obs))
        self.assertEqual(self.c.last_proof_failure["reason"], "blue_ingredient_buffers_empty")
        lua.execute("empty_engines=false;empty_input=false")
        for change, restore in (
            ("powered=false", "powered=true"),
            ("wrong_recipe=true", "wrong_recipe=false"),
            ("wrong_quality=true", "wrong_quality=false"),
            ("foreign_item=true", "foreign_item=false"),
            ("wrong_lane=true", "wrong_lane=false"),
            ("empty_output=true", "empty_output=false"),
            ("last_lab_empty=true", "last_lab_empty=false"),
        ):
            lua.execute(change)
            self.assertIsNone(self.c.proof(self.obs), change)
            lua.execute(restore)
        lua.execute("defines.entity_status={working=1};f.current_research={};red_gap=true")
        self.assertIsNone(self.c.proof(self.obs))
        state["published"] = True
        self.assertIsNotNone(self.c.proof(self.obs))
        # A pack can leave the short outlet belt between publication and the scheduler proof.
        lua.execute("red_gap=false;empty_output=true")
        self.assertEqual(self.c.proof(self.obs)["lab_science_stock"], 16)
        lua.execute("last_lab_empty=true")
        self.assertIsNone(self.c.proof(self.obs))
        self.assertEqual(self.c.last_proof_failure["reason"], "blue_output_empty")
        lua.execute("red_gap=true;empty_output=false;last_lab_empty=false")
        lua.execute("green_gap=true")
        self.assertIsNone(self.c.proof(self.obs))
        lua.execute("green_gap=false;defines.entity_status.working=3")
        self.assertIsNone(self.c.proof(self.obs))
        lua.execute("red_gap=false;f.current_research=nil")
        lua.execute("last_lab_empty=true")
        self.assertEqual(self.c.proof(self.obs)["lab_science_stock"], 14)
        lua.execute("all_blue_consumed=true")
        self.assertIsNone(self.c.proof(self.obs))
        self.assertEqual(self.c.last_proof_failure["reason"], "blue_delivery_required_at_published_labs")
        lua.execute("all_blue_consumed=false")
        q = next(e for e in state["lab_interface"]["entities"] if e["name"] == "long-handed-inserter")
        arm = lua.globals().entities[_key(q)]
        arm.pickup_position.y -= 1
        self.assertIsNone(self.c.proof(self.obs))
        arm.pickup_position.y += 1
        arm.held_stack = table({"valid_for_read": True, "name": "copper-plate", "quality": {"name": "normal"}})
        self.assertIsNone(self.c.proof(self.obs))
        arm.held_stack = table({"valid_for_read": False})
        self.components["sulfur"].proof.return_value = None
        self.assertIsNone(self.c.proof(self.obs))
        self.assertEqual(self.c.last_proof_failure["reason"], "blue_fresh_bound_producer_proof_changed")
        for forbidden in ("create_entity", "set_recipe", "insert_fluid", "set_research", ".insert(", ".remove("):
            self.assertNotIn(forbidden, BLUE_SCIENCE_PROOF_LUA)


if __name__ == "__main__":
    unittest.main()
