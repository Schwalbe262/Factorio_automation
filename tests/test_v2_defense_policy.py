from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock, patch

from factorio_agent.defense_policy import DefensePolicy, assess_risk, SURVEY_LUA
from factorio_agent.defense_perimeter import DefensePerimeter
from factorio_agent.defense_coverage import coverage_cells


def asset(unit, x=0, y=0, health=100):
    return dict(
        unit_number=unit,
        name="burner-mining-drill",
        type="mining-drill",
        position={"x": x, "y": y},
        health=health,
        max_health=100,
    )


def threat(unit=90, x=84, y=0, health=15, kind="unit"):
    return dict(
        unit_number=unit,
        name="small-biter",
        type=kind,
        position={"x": x, "y": y},
        health=health,
        max_health=health,
        range=1,
    )


def facts():
    return dict(
        ok=True,
        world_id="w",
        tick=1000,
        surface_index=1,
        force_index=1,
        evolution_factor=0.0348617,
        gun_range=18,
        assets=[asset(1), asset(2, 6), asset(3, 60)],
        guns=[],
        targets=[],
        technologies={"automation": True},
    )


def policy(names=("paid",), level=0):
    risk = assess_risk(facts(), "w")
    risk.update(
        level=level,
        minimum_posts=len(names),
        maximum_posts=len(names),
        ammo_target=20 if level >= 2 else 10,
        refill_below=10 if level >= 2 else 5,
    )
    return dict(
        schema_version=1,
        world_id="w",
        catalog_fingerprint="cat",
        surveyed_tick=1000,
        risk=risk,
        active_posts=list(names),
        covered_producer_units=[1],
        uncovered_producer_units=[2, 3],
        status="deploy",
    )


class RiskTests(unittest.TestCase):
    def test_quiet_native_early_small_enemies_do_not_demand_eight_future_posts(self):
        f = facts()
        f["assets"] = [asset(1)]
        f["targets"] = [threat(), threat(91, 89, kind="unit-spawner", health=350)]
        risk = assess_risk(f, "w")
        self.assertEqual((risk["risk"], risk["minimum_posts"], risk["ammo_target"]), ("quiet", 0, 10))
        self.assertEqual(risk["nearest_unit"], 84)
        self.assertEqual(risk["native_tier"], "early")

    def test_approaching_units_and_current_damage_raise_real_target_and_ammo_requirements(self):
        f = facts()
        f["assets"] = [asset(1)]
        f["targets"] = [threat(x=60)]
        self.assertEqual(assess_risk(f, "w")["minimum_posts"], 2)
        f["assets"][0]["health"] = 80
        high = assess_risk(f, "w")
        self.assertEqual((high["risk"], high["minimum_posts"], high["ammo_target"]), ("high", 3, 20))
        f["assets"][0]["health"] = 40
        self.assertEqual(assess_risk(f, "w")["minimum_posts"], 4)

    def test_old_damage_without_nearby_pressure_does_not_force_new_remote_guns(self):
        f = facts()
        f["assets"] = [asset(1, health=40)]
        f["targets"] = [threat(x=90)]
        self.assertEqual(assess_risk(f, "w")["risk"], "quiet")
        f["recent_damage_units"] = [1]
        self.assertEqual(assess_risk(f, "w")["risk"], "critical")

    def test_native_unit_strength_evolution_and_current_tech_are_not_catalog_assumptions(self):
        f = facts()
        f["assets"] = [asset(1)]
        f["targets"] = [threat(x=23, health=75)]
        self.assertEqual(assess_risk(f, "w")["risk"], "critical")
        f["targets"] = [threat(x=60)]
        f["evolution_factor"] = 0.5
        self.assertEqual(assess_risk(f, "w")["risk"], "high")
        f = facts()
        self.assertEqual(assess_risk(f, "w")["native_tier"], "early")
        f["technologies"]["chemical-science-pack"] = True
        # Quiet low-evolution map: the tier reserve waits for evolution.
        self.assertEqual((assess_risk(f, "w")["native_tier"], assess_risk(f, "w")["minimum_posts"]), ("advanced", 0))
        f["evolution_factor"] = 0.15
        self.assertEqual((assess_risk(f, "w")["native_tier"], assess_risk(f, "w")["minimum_posts"]), ("advanced", 2))

    def test_missing_native_fields_and_wrong_world_fail_closed(self):
        for key, value in [("evolution_factor", None), ("gun_range", None), ("world_id", "other"), ("assets", [])]:
            f = facts()
            f[key] = value
            with self.assertRaises(ValueError):
                assess_risk(f, "w")
        f = facts()
        f["assets"][0].pop("max_health")
        with self.assertRaises(ValueError):
            assess_risk(f, "w")
        self.assertIn("e.max_health", SURVEY_LUA)
        self.assertNotIn("prototype.max_health", SURVEY_LUA)
        self.assertIn("is_chunk_charted", SURVEY_LUA)
        self.assertIn("get_evolution_factor(s)", SURVEY_LUA)


class AdditivePlanningTests(unittest.TestCase):
    def test_full_registry_reclaims_only_abandoned_unbuilt_adaptive_plans(self):
        posts = [
            dict(name=f"adaptive_{i}", position=dict(x=i + 100, y=0), deferred_by_policy=True, commissioned=False)
            for i in range(128)
        ]
        posts[0]["lost_unit_numbers"] = [42]
        posts[1]["unit_number"] = 99
        posts[2]["commissioned"] = True
        posts[3]["deferred_by_policy"] = False
        posts[4]["name"] = "coverage_4"
        self.f["guns"] = [dict(unit_number=88, position=posts[5]["position"])]
        state = dict(
            posts=posts,
            coverage_scopes={"scope": dict(covering_posts=["adaptive_6"])},
            adaptive_policy=dict(active_posts=["adaptive_7"]),
        )
        with patch("factorio_agent.defense_policy.native_candidate_survey", side_effect=self.native_site):
            result = self.engine.prepare(self.obs, state, [])
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["obsolete_plans"], [p["name"] for p in posts[8:]])
        self.assertEqual(len(result["new_posts"]), 1)
        self.assertEqual(len(state["posts"]), 128)

    def test_deferred_casualty_keeps_history_without_consuming_live_slot(self):
        posts = [
            dict(name=f"coverage_{i}", position=dict(x=i + 100, y=0), deferred_by_policy=True, commissioned=False)
            for i in range(128)
        ]
        with patch("factorio_agent.defense_policy.native_candidate_survey", side_effect=self.native_site):
            state = dict(posts=posts)
            self.assertEqual(
                self.engine.prepare(self.obs, state, [])["reason"], "adaptive_defense_registered_post_budget_reached"
            )
            posts[0]["lost_unit_numbers"] = [55]
            result = self.engine.prepare(self.obs, state, [])
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(result["new_posts"]), 1)
        self.assertEqual(posts[0]["lost_unit_numbers"], [55])

    def test_lost_adaptive_steam_guard_needs_live_focus_access_and_a_coverage_gap(self):
        p = DefensePerimeter.__new__(DefensePerimeter)
        p.game = Mock()
        p._coverage_reservations = Mock(return_value=[])
        p._plan_areas = Mock(return_value=[])
        p.state = {"range": 18}
        focus = dict(x=0, y=0)
        spec = dict(name="adaptive_7", position=dict(x=10, y=0), focus=focus, lost_unit_number=42)
        obs = dict(world_id="w", tick=100, entities=[])
        gun = dict(name="gun-turret", position=dict(x=4, y=0), inventory={"firearm-magazine": 10})
        with patch("factorio_agent.defense_perimeter.native_candidate_survey") as survey:
            self.assertFalse(p._replacement_site(obs, spec))
            obs["entities"] = [dict(name="boiler", position=focus), gun]
            self.assertFalse(p._replacement_site(obs, dict(spec, lost_unit_number=None)))
            survey.return_value = dict(ok=True, range=18, candidates=[])
            self.assertFalse(p._replacement_site(obs, spec))
            survey.return_value["candidates"] = [dict(position=spec["position"])]
            self.assertFalse(p._replacement_site(obs, spec))
            survey.assert_called_once()
            obs["tick"] += 600
            self.assertTrue(p._replacement_site(obs, spec))
            obs["entities"].append(dict(gun, position=dict(x=-6, y=0)))
            self.assertFalse(p._replacement_site(obs, spec))
            obs["entities"].pop()
            p._plan_areas.return_value = [dict(kind="zone", area=[[8, -2], [12, 2]])]
            self.assertFalse(p._replacement_site(obs, spec))

    def test_replacement_requires_lost_identity_commissioned_scope_and_new_access_survey(self):
        p = DefensePerimeter.__new__(DefensePerimeter)
        p.game = Mock()
        p._coverage_reservations = Mock(return_value=[])
        scope = dict(commissioned=True, covering_posts=["post"], areas=[], survey_bounds=[])
        p.state = dict(coverage_scopes={"industry": scope})
        spec = dict(name="post", position=dict(x=3, y=4))
        with patch("factorio_agent.defense_perimeter.native_candidate_survey") as survey:
            self.assertFalse(p._replacement_site({}, spec))
            spec["lost_unit_number"] = 42
            survey.return_value = dict(ok=True, candidates=[])
            self.assertFalse(p._replacement_site({}, spec))
            survey.return_value["candidates"] = [dict(position=spec["position"])]
            self.assertTrue(p._replacement_site({}, spec))
            scope["commissioned"] = False
            self.assertFalse(p._replacement_site({}, spec))

    def test_lost_interior_guard_uses_verified_plan_keepouts_and_preserves_foreign_area(self):
        from factorio_agent.advanced_circuits import OWNER, SCOPE_ID

        p = DefensePerimeter.__new__(DefensePerimeter)
        p.game = Mock()
        p.catalog = SimpleNamespace(fingerprint="f")
        obs = dict(world_id="w", tick=110)
        area, hardware = [[0, 0], [20, 20]], [[1, 1], [4, 4]]
        foreign = [[8, 8], [12, 12]]
        scope = dict(commissioned=True, covering_posts=["post"], new_posts=["post"], areas=[area], survey_bounds=[])
        p.state = dict(coverage_scopes={SCOPE_ID: scope})
        spec = dict(name="post", coverage_scope=SCOPE_ID, lost_unit_number=42, position=dict(x=6, y=6))
        p._coverage_reservations = Mock(side_effect=lambda *_: [area, area, area, foreign])
        plan = dict(reserved_area=area, entities=[])
        board = dict(world_id="w", catalog_fingerprint="f", blocks={OWNER: plan})
        state = dict(
            world_id="w",
            catalog_fingerprint="f",
            phase="verified",
            prepared_tick=100,
            plan=plan,
            guard_space=[hardware],
        )
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("factorio_agent.defense_perimeter.native_candidate_survey") as survey,
        ):
            p.path = Path(tmp) / "perimeter.json"
            (Path(tmp) / "pcb-board.json").write_text(json.dumps(board), encoding="utf-8")
            path = Path(tmp) / "advanced-circuits.json"
            path.write_text(json.dumps(state), encoding="utf-8")
            survey.return_value = dict(ok=True, candidates=[dict(position=spec["position"])])
            self.assertTrue(p._replacement_site(obs, spec))
            self.assertEqual(survey.call_args.args[3], [foreign, hardware])
            survey.return_value = dict(ok=True, candidates=[])
            self.assertFalse(p._replacement_site(obs, spec))
            survey.reset_mock()
            for change in (
                dict(world_id="other"),
                dict(prepared_tick=111),
                dict(phase="build"),
                dict(plan=dict(plan, revision=2)),
                dict(catalog_fingerprint="other"),
            ):
                path.write_text(json.dumps(dict(state, **change)), encoding="utf-8")
                self.assertFalse(p._replacement_site(obs, spec))
            survey.assert_not_called()

    def test_intercept_uses_reserved_post_outside_melee_and_skips_covered_attackers(self):
        perimeter = DefensePerimeter.__new__(DefensePerimeter)
        perimeter.adaptive_enabled = True
        perimeter.policy_engine = Mock()
        perimeter.policy_engine.survey.return_value = dict(gun_range=18, targets=[threat(x=0), threat(x=1)])
        perimeter.state = dict(
            adaptive_policy=dict(risk=dict(level=2)),
            posts=[dict(name=f"adaptive_{x}", position=dict(x=x, y=0)) for x in (3, 12, 18, 30)],
        )
        report = dict(posts=[dict(missing=True) for _ in range(4)])
        self.assertEqual(perimeter._intercept({}, report), ["adaptive_12", "adaptive_18"])
        report["posts"][1] = dict(full_magazines=5)
        self.assertEqual(perimeter._intercept({}, report), [])

    def test_failed_layout_during_raid_only_permits_verified_intercept(self):
        p = DefensePerimeter.__new__(DefensePerimeter)
        p.adaptive_enabled = True
        p.game = Mock()
        p.game.query.return_value = dict(ok=True, resources=0)
        p.policy_engine = Mock()
        p.policy_engine.survey.return_value = dict(gun_range=18, targets=[threat(x=0)])
        p.state = dict(
            adaptive_policy=dict(risk=dict(level=2, ammo_target=20), active_posts=["adaptive_12"]),
            posts=[dict(name=f"adaptive_{x}", position=dict(x=x, y=0)) for x in (40, 12)],
        )
        reason = "adaptive_defense_no_clear_current_producer_site"
        p.prepare = Mock(return_value=dict(ok=False, reason=reason, risk=dict(level=2)))
        p.inspect = Mock(
            return_value=dict(ok=True, changed=[], actor_full_magazines=10, posts=[dict(missing=True)] * 2)
        )
        obs = dict(world_id="w", actor_unit_number=123, inventory={"gun-turret": 1})
        action = p.step(obs, background=True)
        self.assertTrue(action["load_replacement"])
        self.assertEqual(action["expected_actor_unit"], 123)
        self.assertEqual(action["position"]["x"], 12)
        p.game.query.return_value["resources"] = 1
        self.assertEqual(p.step(obs)["reason"], reason)
        p.game.query.return_value["resources"] = 0
        self.assertEqual(p.step(obs, required_posts=["adaptive_40"])["reason"], reason)
        p.policy_engine.survey.return_value["targets"] = []
        self.assertEqual(p.step(obs)["reason"], reason)
        p.prepare.return_value["reason"] = "defense_perimeter_world_or_catalog_changed"
        self.assertEqual(p.step(obs)["reason"], p.prepare.return_value["reason"])

    def test_intercept_builds_and_loads_before_remote_top_up(self):
        p = DefensePerimeter.__new__(DefensePerimeter)
        p.adaptive_enabled = True
        p.game = Mock()
        p.game.query.return_value = dict(ok=True, resources=0)
        p.policy_engine = Mock()
        p.policy_engine.survey.return_value = dict(gun_range=18, targets=[threat(x=0)])
        p.state = dict(
            ok=True,
            adaptive_policy=dict(risk=dict(level=2), active_posts=[]),
            posts=[dict(name=f"adaptive_{x}", position=dict(x=x, y=0)) for x in (40, 12)],
        )
        p.prepare = Mock(return_value=p.state)
        p._save = Mock()
        report = dict(
            ok=True,
            changed=[],
            actor_full_magazines=10,
            posts=[dict(unit_number=1, full_magazines=2), dict(missing=True)],
        )
        p.inspect = Mock(return_value=report)
        obs = dict(world_id="w", inventory={"gun-turret": 1})
        first = p.step(obs)
        self.assertEqual((first["type"], first["position"]["x"]), ("build", 12))
        report["posts"][1] = dict(unit_number=2, full_magazines=0)
        p.policy_engine.survey.return_value["targets"] = [threat(x=10)]
        second = p.step(obs)
        self.assertEqual((second["type"], second["expected_entity_unit"]), ("insert", 2))

    def setUp(self):
        self.f = facts()
        self.game = SimpleNamespace(query=Mock(side_effect=lambda _: deepcopy(self.f)))
        self.f["technologies"]["logistic-science-pack"] = True
        self.f["evolution_factor"] = 0.15  # mid tier holds one reserve post above QUIET_EVOLUTION
        self.engine = DefensePolicy(self.game, SimpleNamespace(fingerprint="cat"))
        self.obs = {
            "world_id": "w",
            "tick": 1000,
            "entities": deepcopy(self.f["assets"]),
            "technologies": {"automation": True},
        }

    def native_site(self, game, candidates, areas, reserved, bounds):
        center = {"x": areas[0][0][0] + 2, "y": areas[0][0][1] + 2}
        legal = [p for p in candidates if abs(p["x"] - center["x"]) + abs(p["y"] - center["y"]) >= 6]
        return {
            "ok": True,
            "range": 18,
            "magazine_size": 10,
            "candidates": [{"position": legal[0], "local_walk_access": True}],
        }

    def test_active_raid_outranks_old_damage_and_post_keeps_its_distance(self):
        self.f["assets"][0]["health"] = 50
        self.f["targets"] = [threat(x=62)]
        with patch("factorio_agent.defense_policy.native_candidate_survey", side_effect=self.native_site):
            result = self.engine.prepare(self.obs, {}, [])
        post = result["new_posts"][0]
        self.assertEqual(post["focus"], self.f["assets"][2]["position"])
        pos = post["position"]
        self.assertTrue(8**2 <= (pos["x"] - 62) ** 2 + pos["y"] ** 2 <= 17**2)

    def test_attacked_remote_pole_is_a_focus_but_not_a_producer(self):
        self.f["targets"] = [threat(x=98)]
        pole = dict(name="small-electric-pole", unit_number=99, position=dict(x=100, y=0))
        self.obs["entities"].append(pole)
        with patch("factorio_agent.defense_policy.native_candidate_survey", side_effect=self.native_site):
            result = self.engine.prepare(self.obs, {}, [])
        self.assertEqual(result["new_posts"][0]["focus"], pole["position"])
        self.assertNotIn(99, result["policy"]["covered_producer_units"])

    def test_paid_legacy_posts_and_loss_history_are_retained_while_quiet_policy_yields(self):
        state = {
            "phase": "armed",
            "posts": [
                dict(
                    name="paid" + str(i),
                    unit_number=100 + i,
                    position={"x": 0, "y": 6 + i * 4},
                    commissioned=True,
                    lost_unit_numbers=[50 + i],
                )
                for i in range(8)
            ],
        }
        self.f["guns"] = [{"unit_number": p["unit_number"], "position": p["position"]} for p in state["posts"]]
        before = deepcopy(state)
        result = self.engine.prepare(self.obs, state, [])
        self.assertTrue(result["ok"])
        self.assertEqual(result["new_posts"], [])
        self.assertEqual(len(result["policy"]["active_posts"]), 1)
        self.assertEqual(state, before)
        self.assertIn(3, result["policy"]["uncovered_producer_units"])

    def test_no_free_site_reuses_live_guard_at_another_ranked_focus(self):
        self.f["assets"].extend(asset(i, i - 10) for i in range(10, 20))
        self.f["assets"].append(asset(30, 90))
        self.f["targets"] = [threat(x=-55)]
        post = dict(name="remote", unit_number=100, position={"x": 60, "y": 6}, commissioned=True)
        other = dict(name="far", unit_number=101, position={"x": 90, "y": 6}, commissioned=True)
        self.f["guns"] = [dict(unit_number=p["unit_number"], position=p["position"]) for p in (post, other)]
        with patch.object(self.engine, "_first_site", return_value={}) as survey:
            result = self.engine.prepare(self.obs, {"posts": [post, other]}, [])
        self.assertNotIn(3, [a["unit_number"] for a in survey.call_args_list[0].args[0]])
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["policy"]["active_posts"], ["remote", "far"])
        self.assertFalse(result["new_posts"])

    def test_fresh_early_site_uses_current_producers_native_resource_and_access_survey(self):
        reserved = [[[20, 20], [30, 30]]]
        with patch("factorio_agent.defense_policy.native_candidate_survey", side_effect=self.native_site) as survey:
            result = self.engine.prepare(self.obs, {}, reserved)
        self.assertTrue(result["ok"])
        self.assertEqual(len(result["new_posts"]), 1)
        self.assertEqual(result["new_posts"][0]["focus"], self.f["assets"][0]["position"])
        self.assertEqual(survey.call_args.args[3], reserved)
        self.assertTrue(result["new_posts"][0]["local_walk_access"])
        self.assertEqual(result["policy"]["ammo_item"], "firearm-magazine")

    def test_fresh_map_empty_lua_enemy_and_gun_tables_are_a_valid_quiet_survey(self):
        self.f["targets"] = {}
        self.f["guns"] = {}
        self.f["technologies"] = {"automation": True}
        with patch("factorio_agent.defense_policy.native_candidate_survey", side_effect=self.native_site):
            result = self.engine.prepare(self.obs, {}, [])
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["risk"]["risk"], "quiet")
        self.assertEqual(result["new_posts"], [])

    def test_nonempty_malformed_enemy_table_still_fails_closed(self):
        self.f["targets"] = {"bad": "shape"}
        result = self.engine.prepare(self.obs, {}, [])
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "adaptive_defense_policy_unavailable")

    def test_unbuilt_accepted_target_is_idempotent_instead_of_appending_guns_every_action(self):
        with patch("factorio_agent.defense_policy.native_candidate_survey", side_effect=self.native_site) as survey:
            first = self.engine.prepare(self.obs, {}, [])
            state = {"posts": first["new_posts"], "adaptive_policy": first["policy"]}
            again = self.engine.prepare(self.obs, state, [])
        self.assertEqual(again["new_posts"], [])
        self.assertEqual(first["policy"]["active_posts"], again["policy"]["active_posts"])
        self.assertEqual(survey.call_count, 1)
        self.assertEqual(self.game.query.call_count, 1)

    def test_risk_increase_grows_additively_without_moving_the_original_gun(self):
        old = dict(name="paid", unit_number=100, position={"x": 0, "y": 6}, commissioned=True, lost_unit_numbers=[88])
        self.f["guns"] = [{"unit_number": 100, "position": old["position"]}]
        state = {"posts": [old]}
        quiet = self.engine.prepare(self.obs, state, [])
        state["adaptive_policy"] = quiet["policy"]
        self.f["targets"] = [threat(x=30)]
        self.f["tick"] = 2000
        self.obs["tick"] = 2000
        with patch("factorio_agent.defense_policy.native_candidate_survey", side_effect=self.native_site):
            high = self.engine.prepare(self.obs, state, [])
        self.assertTrue(high["ok"])
        self.assertEqual(high["risk"]["minimum_posts"], 3)
        self.assertEqual(len(high["policy"]["active_posts"]), 3)
        self.assertEqual(len(high["new_posts"]), 2)
        self.assertEqual(state["posts"][0], old)
        self.assertEqual(old["unit_number"], 100)

    def test_changed_producer_health_refreshes_native_risk_before_cached_interval(self):
        self.f["guns"] = [{"unit_number": 100, "position": {"x": 0, "y": 6}}]
        self.engine.survey(self.obs)
        self.obs["tick"] += 1
        self.obs["entities"][0]["health"] = 40
        self.f["assets"][0]["health"] = 40
        result = self.engine.survey(self.obs)
        self.assertEqual(result["recent_damage_units"], [1])
        self.assertEqual(self.game.query.call_count, 2)


class AdaptivePerimeterTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.c = DefensePerimeter.__new__(DefensePerimeter)
        self.c.path = Path(temporary.name) / "defense-perimeter.json"
        self.c.catalog = SimpleNamespace(fingerprint="cat")
        self.c.game = SimpleNamespace(query=Mock(return_value={"ok": True, "resources": 0}))
        self.c.adaptive_enabled = True
        self.c.policy_engine = SimpleNamespace(
            prepare=Mock(
                return_value={"ok": True, "range": 18, "policy": policy(), "risk": policy()["risk"], "new_posts": []}
            )
        )
        self.c.state = dict(
            world_id="w",
            catalog_fingerprint="cat",
            phase="armed",
            range=18,
            posts=[
                dict(
                    name="paid", unit_number=100, position={"x": 0, "y": 6}, commissioned=True, lost_unit_numbers=[90]
                ),
                dict(name="future_lab", position={"x": 100, "y": -100}, commissioned=False),
            ],
        )
        self.c._save = Mock()
        self.c.bootstrap = SimpleNamespace(ensure_item=Mock())
        self.report = dict(
            ok=True,
            tick=1001,
            changed=[],
            missing=["future_lab"],
            unarmed=[],
            refill=[],
            actor_full_magazines=10,
            posts=[
                dict(name="paid", unit_number=100, position={"x": 0, "y": 6}, full_magazines=10, ammo_rounds=100),
                dict(name="future_lab", missing=True, full_magazines=0),
            ],
        )
        self.c.inspect = Mock(return_value=self.report)
        self.obs = dict(
            ok=True,
            world_id="w",
            tick=1000,
            inventory={"gun-turret": 0},
            enabled_recipes={"gun-turret": True, "firearm-magazine": True},
        )

    def test_current_target_proof_yields_without_building_unpaid_future_lab_post(self):
        paid = deepcopy(self.c.state["posts"][0])
        result = self.c.step(self.obs)
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(result["evidence"]["active_post_names"], ["paid"])
        self.assertIn("no whole-factory coverage", result["evidence"]["scope"])
        self.assertEqual(self.c.state["posts"][0], paid)
        self.assertEqual(self.c.state["phase"], "armed")
        self.assertTrue(self.c.state["posts"][1]["deferred_by_policy"])
        self.c.bootstrap.ensure_item.assert_not_called()
        self.c.game.query.assert_not_called()

    def test_higher_active_ammo_target_requires_actual_native_full_magazines(self):
        preview = self.c.policy_engine.prepare.return_value
        preview["policy"] = policy(level=2)
        preview["risk"] = preview["policy"]["risk"]
        result = self.c.step(self.obs)
        self.assertEqual((result["type"], result["item"], result["count"]), ("insert", "firearm-magazine", 10))
        self.assertIsNone(self.c.proof(self.obs))

    def test_quiet_commissioned_guard_does_not_top_up_every_shot_before_production_can_resume(self):
        self.report["posts"][0]["full_magazines"] = 7
        self.assertEqual(self.c.step(self.obs)["status"], "succeeded")
        self.c.bootstrap.ensure_item.assert_not_called()

    def test_early_quiet_zero_target_finishes_without_buying_future_posts(self):
        preview = self.c.policy_engine.prepare.return_value
        preview["policy"] = policy(names=())
        preview["risk"] = preview["policy"]["risk"]
        result = self.c.step(self.obs)
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(result["evidence"]["active_post_names"], [])
        self.c.bootstrap.ensure_item.assert_not_called()

    def test_quiet_early_industrial_scope_defers_guns_but_nearby_site_enemies_restore_gate(self):
        self.c.policy_engine.survey = Mock(return_value=facts())
        self.c.game.query.return_value = {"ok": True, "world_id": "w", "tick": 1001, "nearby_enemies": 0}
        areas = [[[20, 0], [24, 4]]]
        self.assertIsNone(self.c.ensure_coverage(self.obs, "early-mine", areas))
        proof = self.c.coverage_proof(self.obs, "early-mine")
        self.assertFalse(proof["defense_required"])
        self.assertNotIn("geometry", proof)
        self.c.bootstrap.ensure_item.assert_not_called()
        self.c.game.query.return_value["nearby_enemies"] = 1
        self.assertIsNone(self.c.coverage_proof(self.obs, "early-mine"))

    def test_quiet_deferral_does_not_change_scope_identity_or_cover_unknown_surveys(self):
        self.c.policy_engine.survey = Mock(return_value=facts())
        self.c.game.query.return_value = {"ok": True, "world_id": "w", "tick": 1001, "nearby_enemies": 0}
        areas = [[[20, 0], [24, 4]]]
        self.assertIsNone(self.c.ensure_coverage(self.obs, "early-mine", areas))
        changed = self.c.ensure_coverage(self.obs, "early-mine", [[[30, 0], [34, 4]]])
        self.assertEqual(changed["reason"], "defense_coverage_scope_geometry_changed")
        self.c.game.query.return_value = {"ok": False}
        self.assertIsNone(self.c._quiet_scope_deferral(self.obs, "early-mine"))

    def test_high_risk_paid_initial_load_receipt_uses_refill_floor_after_loading(self):
        self.c.policy_engine.survey = Mock(return_value=facts())
        preview = self.c.policy_engine.prepare.return_value
        preview["policy"] = policy(level=2)
        preview["risk"] = preview["policy"]["risk"]
        self.report["posts"][0]["full_magazines"] = 20
        self.assertEqual(self.c.step(self.obs)["status"], "succeeded")
        self.assertEqual(self.c.state["posts"][0]["policy_loaded_target"], 20)
        self.report["posts"][0]["full_magazines"] = 15
        self.assertEqual(self.c.step(self.obs)["status"], "succeeded")
        self.c.bootstrap.ensure_item.assert_not_called()

    def test_unknown_policy_never_spends_or_claims_low_risk_success(self):
        self.c.policy_engine.prepare.return_value = {"ok": False, "reason": "adaptive_defense_policy_unavailable"}
        before = deepcopy(self.c.state)
        result = self.c.step(self.obs)
        self.assertEqual((result["status"], result["reason"]), ("blocked", "adaptive_defense_policy_unavailable"))
        self.assertEqual(self.c.state, before)
        self.assertIsNone(self.c.proof(self.obs))
        self.c._save.assert_not_called()

    def test_repeated_background_losses_yield_to_pending_mine_guard(self):
        self.c.step(self.obs)
        post = next(p for p in self.c.state["posts"] if p["name"] == "future_lab")
        post["lost_unit_numbers"] = [21, 22, 23]
        self.c._replacement_site = Mock(return_value=True)
        self.obs["inventory"]["gun-turret"] = 1
        self.c.state["coverage_scopes"] = {"mine-repair-bank": dict(commissioned=False, areas=[[[2, 2], [3, 3]]])}
        self.assertNotEqual(self.c.step(self.obs, background=True).get("type"), "build")
        self.assertEqual(self.c.step(self.obs, required_posts={"future_lab"})["type"], "build")
        self.c.state["coverage_scopes"]["mine-repair-bank"]["commissioned"] = True
        self.assertEqual(self.c.step(self.obs, background=True)["type"], "build")

    def test_only_explicit_sweep_can_replace_lost_staging_post(self):
        self.c.step(self.obs)
        post = next(p for p in self.c.state["posts"] if p["name"] == "future_lab")
        post["coverage_scope"] = "pollution:15"
        self.c._intercept = Mock(return_value=["future_lab"])
        self.obs["inventory"]["gun-turret"] = 1
        self.assertNotEqual(self.c.step(self.obs).get("type"), "build")
        self.assertEqual(self.c.step(self.obs, required_posts={"future_lab"})["type"], "build")

    def test_explicit_factory_scope_can_build_its_guard_outside_the_small_adaptive_target(self):
        self.assertEqual(self.c.step(self.obs)["status"], "succeeded")
        self.obs["inventory"]["gun-turret"] = 1
        result = self.c.step(self.obs, required_posts={"future_lab"})
        self.assertEqual((result["type"], result["position"]), ("build", {"x": 100, "y": -100}))
        self.assertEqual(self.c.state["adaptive_policy"]["active_posts"], ["paid"])

    def test_deferred_unbuilt_post_cannot_count_as_existing_factory_coverage(self):
        self.c.step(self.obs)
        areas = [[[98, -102], [102, -98]]]
        native = {
            "ok": True,
            "range": 18,
            "magazine_size": 10,
            "candidates": [{"position": {"x": 100, "y": -100}}, {"position": {"x": 104, "y": -100}}],
        }
        with patch("factorio_agent.defense_perimeter.native_candidate_survey", return_value=native):
            prepared = self.c.prepare_coverage(self.obs, "new_factory", areas)
        self.assertTrue(prepared["ok"])
        self.assertEqual(len(prepared["new_posts"]), 1)
        self.assertEqual(prepared["new_posts"][0]["position"], {"x": 104, "y": -100})
        self.assertNotIn("future_lab", prepared["scope"]["covering_posts"])

    def test_deferred_positions_can_be_funded_once_for_finer_complete_industrial_cover(self):
        self.c.step(self.obs)
        left = self.c.state["posts"][1]
        left["deferred_by_policy"] = True
        right = dict(left, name="other", position={"x": 130, "y": -100})
        self.c.state["posts"].append(right)
        self.report["posts"].append(dict(name="other", missing=True, full_magazines=0))
        areas = [[[113, -101], [117, -99]]]
        native = dict(
            ok=True, range=18, magazine_size=10, candidates=[dict(position=p["position"]) for p in (left, right)]
        )
        with patch("factorio_agent.defense_perimeter.native_candidate_survey", return_value=native):
            prepared = self.c.prepare_coverage(self.obs, "mine", areas)
            self.assertTrue(prepared["ok"], prepared)
            self.assertEqual(prepared["new_posts"], [])
            self.assertEqual(set(prepared["scope"]["new_posts"]), {"future_lab", "other"})
            self.assertEqual(prepared["requirements"], {"gun-turret": 2, "firearm-magazine": 20})
            self.assertEqual(len(prepared["scope"]["cells"]), 2)
            self.assertIsNone(self.c._local_coverage(self.report, prepared["scope"]))
            right["lost_unit_number"] = 987
            self.assertFalse(self.c.prepare_coverage(self.obs, "mine", areas)["ok"])
            right.pop("lost_unit_number")
            native["candidates"].pop()
            self.assertFalse(self.c.prepare_coverage(self.obs, "mine", areas)["ok"])

    def test_adaptive_success_cannot_hide_a_missing_or_unarmed_factory_scope_guard(self):
        self.c.step(self.obs)
        self.c.state["posts"].append(
            dict(name="factory", unit_number=200, position={"x": 60, "y": 0}, commissioned=True)
        )
        row = dict(name="factory", unit_number=200, position={"x": 60, "y": 0}, missing=True, full_magazines=10)
        self.report["posts"].append(row)
        scope = dict(
            covering_posts=["factory"], new_posts=[], cells=coverage_cells([[[58, -2], [62, 2]]]), effective_range=16
        )
        self.assertIsNone(self.c._coverage_evidence(self.report, scope))
        row.update(missing=False, full_magazines=4)
        self.assertIsNone(self.c._coverage_evidence(self.report, scope))
        row["full_magazines"] = 10
        self.assertIsNotNone(self.c._coverage_evidence(self.report, scope))
        self.c.state.setdefault("coverage_scopes", {})["ammo"] = dict(scope, commissioned=True)
        with patch.object(self.c, "_proof", return_value=None):
            self.assertIsNone(self.c.coverage_proof(self.obs, "ammo"))
            self.assertTrue(self.c.ammunition_source_coverage(self.obs, "ammo")["geometry"]["complete"])
            row["full_magazines"] = 4
            self.assertIsNone(self.c.ammunition_source_coverage(self.obs, "ammo"))


if __name__ == "__main__":
    unittest.main()
