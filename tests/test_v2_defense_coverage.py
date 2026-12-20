from copy import deepcopy
import json
from tempfile import TemporaryDirectory
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from factorio_agent.defense_coverage import coverage_cells, coverage_report, select_cover, native_candidate_survey
from factorio_agent.defense_perimeter import DefensePerimeter


class DefenseCoverageTests(unittest.TestCase):
    AREAS = [[[20, 0], [24, 4]]]

    def test_interior_recheck_keeps_hardware_and_other_scopes_after_publication(self):
        with TemporaryDirectory() as folder:
            c = DefensePerimeter.__new__(DefensePerimeter)
            c.path = Path(folder) / "defense-perimeter.json"
            c.state = {"coverage_scopes": {"scope": {"areas": self.AREAS}}}
            board = {"blocks": {"owner": {"reserved_area": self.AREAS[0]}}}
            (c.path.parent / "pcb-board.json").write_text(json.dumps(board))
            c._coverage_reservations = Mock(return_value=self.AREAS * 4)
            hardware = [[[21, 1], [22, 2]]]
            kept = c._deployment_reservations({}, "scope", self.AREAS, ("owner", hardware))
            self.assertEqual(kept, self.AREAS + hardware)

    def controller(self):
        c = DefensePerimeter.__new__(DefensePerimeter)
        c.path = Path("unused-defense-test") / "defense-perimeter.json"
        c.catalog = SimpleNamespace(fingerprint="catalog")
        c._save = Mock()
        c.bootstrap = SimpleNamespace(
            ensure_item=Mock(side_effect=lambda obs, item, count: {"type": "craft", "recipe": item, "count": count})
        )
        native = {
            "ok": True,
            "range": 18,
            "magazine_size": 10,
            "candidates": [{"position": {"x": 10, "y": 0}, "local_walk_access": True}],
            "access_scope": "native local walk component",
        }
        c.game = SimpleNamespace(
            query=Mock(
                side_effect=lambda script: (
                    deepcopy(native) if "attack_parameters" in script else {"ok": True, "resources": 0}
                )
            )
        )
        c.state = {
            "world_id": "w",
            "catalog_fingerprint": "catalog",
            "range": 18,
            "phase": "armed",
            "posts": [{"name": "old", "position": {"x": 0, "y": 0}, "unit_number": 100, "commissioned": True}],
        }
        c.live = {"old": {"unit_number": 100, "ammo": 10, "full_magazines": 10, "ammo_rounds": 100}}
        c.held = 10

        def inspect(obs):
            posts = []
            for spec in c.state["posts"]:
                row = {
                    "name": spec["name"],
                    "position": spec["position"],
                    "health": 400,
                    "max_health": 400,
                    "nearby_enemies": 0,
                    **deepcopy(
                        c.live.get(spec["name"], {"missing": True, "ammo": 0, "full_magazines": 0, "ammo_rounds": 0})
                    ),
                }
                if spec.get("unit_number") and row.get("unit_number") != spec["unit_number"] and not row.get("missing"):
                    row["identity_changed"] = True
                posts.append(row)
            return {
                "ok": True,
                "tick": 50,
                "posts": posts,
                "actor_full_magazines": c.held,
                "missing": [p["name"] for p in posts if p.get("missing")],
                "changed": [p["name"] for p in posts if p.get("identity_changed")],
                "unarmed": [p["name"] for p in posts if not p.get("missing") and p["ammo_rounds"] <= 0],
                "refill": [p["name"] for p in posts if not p.get("missing") and p["full_magazines"] < 5],
            }

        c.inspect = Mock(side_effect=inspect)
        obs = {
            "ok": True,
            "world_id": "w",
            "tick": 49,
            "enabled_recipes": {"gun-turret": True, "firearm-magazine": True},
            "inventory": {"gun-turret": 1, "firearm-magazine": 10},
        }
        return c, obs

    def test_mine_repair_resurveys_only_confirmed_lost_deferred_cover(self):
        c, obs = self.controller()
        c.state["adaptive_policy"] = {"active_posts": ["old"]}
        c._policy_proof = Mock(return_value={"tick": 50})
        guard = dict(
            name="adaptive_borrowed",
            position=dict(x=14, y=2),
            deferred_by_policy=True,
            lost_unit_number=220,
            commissioned=False,
        )
        c.state["posts"].append(guard)
        name = "mine-repair-strip"
        prior = dict(areas=self.AREAS, commissioned=True, covering_posts=[guard["name"]], new_posts=[guard["name"]])
        c.state["coverage_scopes"] = {name: prior}
        before = deepcopy(c.state)
        result = c.prepare_coverage(obs, name, self.AREAS)
        self.assertTrue(result["ok"], result)
        self.assertFalse(result["scope"]["commissioned"])
        self.assertNotIn(guard["name"], result["scope"]["covering_posts"])
        self.assertEqual(c.state, before)
        c.live[guard["name"]] = dict(unit_number=221, full_magazines=10, ammo_rounds=100)
        self.assertFalse(c.prepare_coverage(obs, name, self.AREAS)["ok"])
        c.state["adaptive_policy"]["active_posts"].append(guard["name"])
        self.assertTrue(c.prepare_coverage(obs, name, self.AREAS)["existing"])

    def test_adaptive_coverage_accepts_positive_native_identity_without_missing_field(self):
        c, obs = self.controller()
        c.state["adaptive_policy"] = {"active_posts": ["old"]}
        c._policy_proof = Mock(return_value={"tick": 50})
        result = c.prepare_coverage(obs, "mine-repair", [[[4, 4], [8, 8]]])
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["new_posts"], [])
        self.assertEqual(result["scope"]["covering_posts"], ["old"])

    def test_mining_guard_shares_boundary_cell_without_leaving_a_gap(self):
        c, obs = self.controller()
        area = [[[13, 0], [17, 4]]]
        candidate = {"position": {"x": 30, "y": 0}, "local_walk_access": True}
        c.game.query.side_effect = None
        c.game.query.return_value = dict(ok=True, range=18, magazine_size=10, candidates=[candidate])
        result = c.prepare_coverage(obs, "mining-strip", area)
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(result["new_posts"]), 1)
        self.assertEqual(result["scope"]["cells"], coverage_cells(area, cell_size=2))
        self.assertEqual(result["scope"]["geometry"]["uncovered_cells"], [])
        candidate["position"]["x"] = 32
        self.assertFalse(c.prepare_coverage(obs, "mining-strip", area)["ok"])

    def install(self, c, obs):
        prepared = c.prepare_coverage(obs, "stone-1", self.AREAS)
        self.assertTrue(prepared["ok"], prepared)
        c.state["posts"].extend(prepared["new_posts"])
        c.state["coverage_scopes"] = {"stone-1": prepared["scope"]}
        return prepared["new_posts"][0]["name"]

    def test_cell_metric_rejects_hole_even_when_outer_corners_covered(self):
        cells = coverage_cells([[[0, 0], [20, 20]]])
        posts = [{"position": {"x": x, "y": y}} for x, y in ((0, 0), (0, 20), (20, 0), (20, 20))]
        report = coverage_report(cells, posts, 10)
        self.assertFalse(report["complete"])
        self.assertLess(report["covered_fraction"], 1)
        self.assertIn(12, report["uncovered_cells"])

    def test_complete_cells_are_area_weighted_and_fit_one_disk(self):
        cells = coverage_cells([[[0, 0], [5, 4]]])
        self.assertEqual([c["weight"] for c in cells], [16, 4])
        report = coverage_report(cells, [{"position": {"x": 0, "y": 2}}], 5)
        self.assertEqual(report["covered_fraction"], 0.8)
        self.assertFalse(report["complete"])

    def test_invalid_or_unbounded_geometry_is_rejected_before_native_io(self):
        c, obs = self.controller()
        for areas in ([], [[[0, 0], [float("nan"), 2]]], [[[0, 0], [0, 2]]], [[[0, 0], [1000, 1000]]]):
            self.assertFalse(c.prepare_coverage(obs, "stone-1", areas)["ok"])
        self.assertFalse(c.prepare_coverage(obs, "../unsafe", self.AREAS)["ok"])
        self.assertFalse(c.prepare_coverage({**obs, "world_id": "other"}, "stone-1", self.AREAS)["ok"])
        c.game.query.assert_not_called()
        with self.assertRaises(ValueError):
            coverage_cells(self.AREAS, cell_size=0)

    def test_prepare_is_readonly_and_preserves_existing_units(self):
        c, obs = self.controller()
        before = deepcopy(c.state)
        result = c.prepare_coverage(obs, "stone-1", self.AREAS)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["requirements"], {"gun-turret": 1, "firearm-magazine": 10})
        self.assertEqual(c.state, before)
        c._save.assert_not_called()
        c.bootstrap.ensure_item.assert_not_called()
        self.assertTrue(result["scope"]["geometry"]["complete"])

    def test_no_native_clear_accessible_candidate_blocks_without_spending(self):
        c, obs = self.controller()
        c.game.query.return_value = None
        c.game.query.side_effect = lambda script: {"ok": True, "range": 18, "magazine_size": 10, "candidates": []}
        self.assertEqual(
            c.prepare_coverage(obs, "stone-1", self.AREAS)["reason"], "no_clear_accessible_complete_defense_coverage"
        )
        c._save.assert_not_called()
        c.bootstrap.ensure_item.assert_not_called()

    def test_new_post_requires_ten_full_magazines_and_paid_turret_before_build(self):
        c, obs = self.controller()
        c.held = 9
        self.assertEqual(c.ensure_coverage(obs, "stone-1", self.AREAS)["recipe"], "firearm-magazine")
        self.assertEqual(c.state["posts"][0]["unit_number"], 100)
        c.held = 10
        obs["inventory"]["gun-turret"] = 0
        self.assertEqual(c.ensure_coverage(obs, "stone-1", self.AREAS)["recipe"], "gun-turret")
        obs["inventory"]["gun-turret"] = 1
        action = c.ensure_coverage(obs, "stone-1", self.AREAS)
        self.assertEqual(
            (action["type"], action["name"], action["position"]), ("build", "gun-turret", {"x": 10, "y": 0})
        )

    def test_pollution_rear_loads_a_second_batch_while_still_requiring_ten_full(self):
        c, obs = self.controller()
        scope = "pollution:14"
        prepared = c.prepare_coverage(obs, scope, self.AREAS)
        c.state["posts"].extend(prepared["new_posts"])
        c.state["coverage_scopes"] = {scope: prepared["scope"]}
        name = prepared["new_posts"][0]["name"]
        c.live[name] = dict(unit_number=201, ammo=0, full_magazines=0, ammo_rounds=0)
        c.held = 40
        self.assertEqual(c.ensure_coverage(obs, scope, self.AREAS)["count"], 20)
        c.live[name].update(ammo=19, full_magazines=18, ammo_rounds=189)
        self.assertIsNone(c.ensure_coverage(obs, scope, self.AREAS))

    def test_partial_magazine_does_not_satisfy_ten_full_initial_load(self):
        c, obs = self.controller()
        name = self.install(c, obs)
        c.live[name] = {"unit_number": 201, "ammo": 10, "full_magazines": 9, "ammo_rounds": 99}
        action = c.ensure_coverage(obs, "stone-1", self.AREAS)
        self.assertEqual((action["type"], action["count"], action["expected_entity_unit"]), ("insert", 1, 201))
        self.assertFalse(c.state["coverage_scopes"]["stone-1"]["commissioned"])
        c.live[name].update(ammo=11, full_magazines=10, ammo_rounds=109)
        self.assertIsNone(c.ensure_coverage(obs, "stone-1", self.AREAS))
        self.assertTrue(c.coverage_proof(obs, "stone-1")["geometry"]["complete"])

    def test_commissioned_scope_uses_five_magazine_upkeep_threshold(self):
        c, obs = self.controller()
        name = self.install(c, obs)
        c.live[name] = {"unit_number": 201, "ammo": 10, "full_magazines": 10, "ammo_rounds": 100}
        self.assertIsNone(c.ensure_coverage(obs, "stone-1", self.AREAS))
        c.live[name].update(ammo=5, full_magazines=4, ammo_rounds=41)
        action = c.ensure_coverage(obs, "stone-1", self.AREAS)
        self.assertEqual((action["type"], action["count"]), ("insert", 6))
        c.live[name].update(ammo=4, full_magazines=3, ammo_rounds=31)
        action = c.ensure_coverage(obs, "stone-1", self.AREAS)
        self.assertEqual((action["type"], action["count"]), ("insert", 7))

    def test_missing_existing_post_blocks_additive_gate_without_rebuild(self):
        c, obs = self.controller()
        name = self.install(c, obs)
        c.live[name] = {"unit_number": 201, "ammo": 10, "full_magazines": 10, "ammo_rounds": 100}
        self.assertIsNone(c.ensure_coverage(obs, "stone-1", self.AREAS))
        del c.live["old"]
        action = c.ensure_coverage(obs, "stone-1", self.AREAS)
        self.assertEqual(action["reason"], "existing_defense_post_missing_requires_explicit_repair")
        self.assertEqual(c.state["posts"][0]["unit_number"], 100)

    def test_changed_identity_or_scope_geometry_never_adopts_replacement(self):
        c, obs = self.controller()
        name = self.install(c, obs)
        c.state["posts"][1]["unit_number"] = 201
        c.live[name] = {"unit_number": 202, "ammo": 10, "full_magazines": 10, "ammo_rounds": 100}
        self.assertEqual(c.ensure_coverage(obs, "stone-1", self.AREAS)["reason"], "defense_post_identity_changed")
        self.assertEqual(c.state["posts"][1]["unit_number"], 201)
        self.assertEqual(
            c.ensure_coverage(obs, "stone-1", [[[20, 0], [25, 4]]])["reason"], "defense_coverage_scope_geometry_changed"
        )

    def test_native_survey_checks_ores_reservations_and_walk_access_without_effects(self):
        game = SimpleNamespace(query=Mock(return_value={"ok": True}))
        native_candidate_survey(game, [{"x": 10, "y": 0}], self.AREAS, self.AREAS, [[0, -10], [30, 20]])
        script = game.query.call_args.args[0]
        flattened = " ".join(script.splitlines())
        self.assertNotIn("--", flattened)
        self.assertIn('s.count_entities_filtered{area=area,type="resource"}==0', flattened)
        self.assertIn("not reserved(area)", flattened)
        self.assertIn('name="character"', flattened)
        self.assertIn("reachable[key(x,y)]", flattened)
        for effect in (".create_entity", ".insert(", ".destroy(", ".mine_entity", "request_path"):
            self.assertNotIn(effect, flattened)

    def test_single_post_recheck_matches_forward_survey_and_stops_early(self):
        try:
            from lupa import LuaRuntime
        except ImportError:
            self.skipTest("lupa not installed")
        lua = LuaRuntime()
        game = Mock()
        point = dict(x=10, y=10)
        lua.execute("""
            prototypes={entity={["gun-turret"]={tile_width=2,tile_height=2,attack_parameters={range=18}}},
                        item={["firearm-magazine"]={magazine_size=10}}}
            s={count_entities_filtered=function() return ore end,can_place_entity=function(q)
                if q.name=="character" then probes=probes+1 end
                return true
            end}
            helpers={json_to_table=function()return args end}
        """)

        def survey(count, reserved, ore=0):
            args = dict(
                candidates=[dict(point) for _ in range(count)],
                areas=[[[13, 9], [14, 11]]],
                reserved=reserved,
                bounds=[[0, 0], [30, 30]],
            )
            lua.globals().args = lua.table_from(args, recursive=True)
            lua.globals().ore = ore
            lua.globals().probes = 0
            native_candidate_survey(game, args["candidates"], args["areas"], reserved, args["bounds"])
            result = lua.execute(game.query.call_args.args[0])
            return len(result.candidates), lua.globals().probes

        direct, probes = survey(1, [])
        batch, full = survey(2, [])
        self.assertEqual((direct, batch), (1, 2))
        self.assertLess(probes, full // 10)
        self.assertEqual(survey(1, [], 1), (0, 0))
        self.assertEqual(survey(1, [[[9, 9], [10, 10]]]), (0, 0))
        for count in (1, 2):
            self.assertEqual(survey(count, [[[11, 0], [13, 31]]])[0], 0)
            self.assertEqual(survey(count, [[[11, 0], [13, 20]]])[0], count)
            # The last legal walk tile extends one tile past the inclusive grid.
            wall = [[[11, 0], [13, 30]], [[11, 30], [13, 31]]]
            self.assertEqual(survey(count, wall)[0], 0)

        # A post on the boundary can overlap a reservation outside the walk grid.
        point["x"] = 0
        distant = [[[100 + x, 0], [101 + x, 31]] for x in range(100)]
        for count in (1, 2):
            self.assertEqual(survey(count, distant)[0], count)
            self.assertEqual(survey(count, distant + [[[-1, 9], [-0.5, 10]]])[0], 0)

    def test_planned_site_access_is_rechecked_before_emitting_build(self):
        c, obs = self.controller()
        self.install(c, obs)
        c.game.query.side_effect = lambda script: (
            {"ok": True, "candidates": []} if "attack_parameters" in script else {"ok": True, "resources": 0}
        )
        action = c.ensure_coverage(obs, "stone-1", self.AREAS)
        self.assertEqual(action["reason"], "prepared_defense_coverage_site_or_access_changed")
        self.assertNotIn("type", action)

    def test_invalid_uninitialized_request_cannot_start_initial_perimeter(self):
        c, obs = self.controller()
        c.state = {}
        c.step = Mock()
        self.assertEqual(c.ensure_coverage(obs, "../unsafe", self.AREAS)["status"], "blocked")
        c.step.assert_not_called()
        c.game.query.assert_not_called()

    def test_repeated_scope_prepare_does_not_append_or_resurvey(self):
        c, obs = self.controller()
        self.install(c, obs)
        before = deepcopy(c.state)
        c.game.query.reset_mock()
        c._save.reset_mock()
        result = c.prepare_coverage(obs, "stone-1", self.AREAS)
        self.assertTrue(result["existing"])
        self.assertEqual(result["new_posts"], [])
        self.assertEqual(before, c.state)
        c.game.query.assert_not_called()
        c._save.assert_not_called()

    def test_proposed_posts_have_nonoverlapping_footprints(self):
        cells = coverage_cells([[[0, 0], [30, 4]]])
        candidates = [{"position": {"x": x, "y": -2}} for x in range(31)]
        chosen = select_cover(cells, [], candidates, 10)
        self.assertIsNotNone(chosen)
        for i, post in enumerate(chosen):
            for other in chosen[i + 1 :]:
                self.assertGreaterEqual(abs(post["position"]["x"] - other["position"]["x"]), 3)


if __name__ == "__main__":
    unittest.main()
