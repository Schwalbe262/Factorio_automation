from copy import deepcopy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from factorio_agent.nest_sweep import (
    NestSweep,
    pollution_node,
    wave_candidates,
    choose_wave,
    wave_graph,
    deployment_wave,
    execute_start_sweep,
    SWEEP_START_STOCK_LUA,
    SWEEP_DEPLOYMENT_GUARD_LUA,
    _hash,
)

try:
    from lupa import LuaRuntime
except ImportError:
    LuaRuntime = None


class SweepTests(unittest.TestCase):
    @unittest.skipIf(LuaRuntime is None, "Lua unavailable")
    def test_reconcile_only_expired_empty_native_sweep_without_replay(self):
        from factorio_agent.jobs import Ledger, control
        from factorio_agent.nest_sweep import EXPIRED_UNUSED, retired_start

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            targets = [dict(unit_number=24)]
            doc = dict(
                phase="stopped",
                world_id="w",
                catalog_fingerprint="c",
                actor_unit=1,
                id="op",
                started_tick=1,
                deadline_tick=10801,
                polluted_spawner=24,
                wave=dict(group_id="g"),
                targets=targets,
                target_set_hash=_hash(targets),
            )
            (root / "nest-sweep.json").write_text(json.dumps(doc))
            pending = dict(
                type="start_nest_sweep",
                operation_id="op",
                expected_actor_unit=1,
                expected_world_id="w",
                target_set_hash=_hash(targets),
            )
            job = dict(
                key="j",
                status="blocked",
                reason="action_outcome_unknown_reconcile_required",
                world_id="w",
                capability="nest_sweep",
                parameters=dict(polluted_spawner=24),
                pending_action=pending,
            )
            ledger = Ledger(root)
            ledger.data["jobs"]["j"] = job
            ledger.save()
            game = Mock()
            game.observe.return_value = dict(ok=True, tick=10802, world_id="w", actor_unit_number=1)
            lua = LuaRuntime()
            lua.globals().h = _hash(targets)
            lua.execute("""
game={tick=10802}
op={world_id="w",actor_unit=1,catalog_fingerprint="c",target_set_hash=h,started_tick=1,deadline_tick=10801,
 targets={24},deaths={},lost_posts={},posts={}}
d={world_id="w",nest_assaults={op=op},defense_deployment_groups={}}
defines={events={}}
script={get_event_handler=function()return nil end}
helpers={json_to_table=function()return {operation_id="op",world_id="w",actor=1,catalog="c",target_set_hash=h,
 tick=10801,uncommitted_group="g"}end}
""")
            game.query.side_effect = lambda body: dict(lua.execute(body))
            for fragment in ("op.posts={1}", "op.target_set_hash='other'", "d.defense_deployment_groups.g={}"):
                lua.execute(fragment)
                with self.assertRaises(ValueError):
                    control(root, game, "j", "reconcile")
                self.assertEqual(Ledger(root).data["jobs"]["j"]["pending_action"], pending)
                lua.execute("op.posts={} op.target_set_hash=h d.defense_deployment_groups.g=nil")
            reconciled = control(root, game, "j", "reconcile")
            self.assertEqual(reconciled["reason"], EXPIRED_UNUSED)
            self.assertNotIn("pending_action", reconciled)
            self.assertTrue(retired_start(root, doc))
            self.assertFalse(retired_start(root, dict(doc, id="different")))
            game.act.assert_not_called()

    def test_autopilot_commissions_piercing_before_first_sweep(self):
        from factorio_agent.progression import autopilot_nodes

        jobs = [dict(capability=k, status="succeeded", parameters={}) for k in ("ammo_production", "defense_perimeter")]
        caps = {"piercing_ammo", "nest_sweep"}
        obs = dict(technologies=["circuit-network"], enabled_recipes=["fast-inserter", "piercing-rounds-magazine"])
        self.assertFalse(autopilot_nodes(jobs, [], dict(obs, technologies=[]), caps))
        self.assertFalse(autopilot_nodes(jobs, [], dict(obs, enabled_recipes=[]), caps))
        self.assertFalse(autopilot_nodes(jobs[:1], [], obs, caps))
        rows = autopilot_nodes(jobs, [], obs, caps)
        self.assertEqual([q["capability"] for q in rows], ["piercing_ammo"])
        self.assertFalse(autopilot_nodes(jobs, [dict(rows[0], status="pending")], obs, caps))
        target = dict(role="spawner", unit_number=42, pollution=1, factory_distance=75)
        obs["pollution_sweep"] = pollution_node(dict(ok=True, targets=[target]))
        jobs.append(dict(rows[0], status="succeeded"))
        self.assertEqual(autopilot_nodes(jobs, [], obs, caps), [obs["pollution_sweep"]])

    def test_pollution_front_prefers_exposed_spawners_and_skips_truncated_reports(self):
        edge = dict(role="spawner", unit_number=41, factory_distance=65, edge_pollution=3)
        wet = dict(edge, pollution=0.1, unit_number=42, factory_distance=91)
        report = dict(ok=True, targets=[edge, wet, dict(wet, role="worm", unit_number=43)])
        self.assertEqual(pollution_node(report)["parameters"], {"polluted_spawner": 42})
        self.assertIsNone(pollution_node(dict(report, truncated=True)))
        self.assertEqual(pollution_node(dict(report, targets=[edge]))["parameters"], {"polluted_spawner": 41})
        self.assertIsNone(pollution_node(dict(report, targets=[dict(edge, edge_pollution=0)])))

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cat = SimpleNamespace(
            fingerprint="c",
            recipes={
                "piercing-rounds-magazine": {
                    "energy": 6,
                    "ingredients": [
                        {"name": "copper-plate", "amount": 2, "type": "item"},
                        {"name": "steel-plate", "amount": 1, "type": "item"},
                        {"name": "firearm-magazine", "amount": 2, "type": "item"},
                    ],
                    "products": [{"name": "piercing-rounds-magazine", "amount": 2}],
                },
                "firearm-magazine": {
                    "ingredients": [{"name": "iron-plate", "amount": 4, "type": "item"}],
                    "products": [{"name": "firearm-magazine", "amount": 1}],
                },
            },
        )
        self.game = SimpleNamespace(
            cfg=SimpleNamespace(runtime_dir=self.root), expected_world="w", backend="assisted", query=Mock()
        )
        self.bootstrap = Mock()
        self.builder = Mock()
        self.perimeter = Mock()
        self.perimeter.ammo_source = None
        self.op = NestSweep(self.game, self.bootstrap, self.builder, self.cat, self.perimeter)
        self.target = dict(
            name="small-worm-turret",
            unit_number=1,
            position={"x": 40, "y": 0},
            world_id="w",
            surface_index=1,
            force_index=2,
            reviewed_range=25,
        )
        self.posts = [dict(name="wave:" + str(i), position={"x": 20 + 2 * i, "y": 0}) for i in range(10)]
        self.op.state = dict(
            id="operation",
            world_id="w",
            catalog_fingerprint="c",
            actor_unit=11,
            phase="stock",
            targets=[self.target],
            target_set_hash=_hash([self.target]),
            ammo_item="piercing-rounds-magazine",
            handcrafted_magazines_issued=0,
            wave=dict(phase="deploy", posts=self.posts, bindings={}, deployment_ids={}, backstop_specs=[]),
        )
        self.obs = dict(
            ok=True,
            world_id="w",
            actor_unit_number=11,
            inventory={
                "gun-turret": 11,
                "iron-plate": 1000,
                "steel-plate": 100,
                "copper-plate": 100,
                "piercing-rounds-magazine": 50,
            },
            entities=[],
        )

    def test_verified_wave_archived_before_replacing_lost_pollution_rear(self):
        self.op.state.update(
            phase="verified", verification=dict(targets_cleared=1, target_set_hash=self.op.state["target_set_hash"])
        )
        scope = dict(commissioned=False, new_posts=["rear"], areas=[[[2, 3], [6, 8]]])
        self.perimeter.state = dict(
            coverage_scopes={"pollution:14": scope}, posts=[dict(name="rear", position=dict(x=3, y=4))]
        )
        self.op.ammo_source = Mock()
        self.op.ammo_source.ensure_full_magazines.return_value = None
        self.perimeter.ensure_coverage.return_value = dict(
            status="blocked",
            reason="existing_defense_post_missing_requires_explicit_repair",
            evidence=dict(post="rear"),
        )
        self.perimeter.step.return_value = dict(type="build")
        self.assertEqual(self.op.pollution_step(self.obs, 14), dict(type="build"))
        self.perimeter.step.assert_called_once_with(self.obs, required_posts={"rear"})
        self.assertEqual(len(list(self.root.glob("verified-sweep-*.json"))), 1)
        self.perimeter.state["posts"][0]["lost_unit_numbers"] = [1, 2, 3]
        self.op.prepare = Mock(return_value=dict(ok=False, staging_areas=scope["areas"]))
        self.assertEqual(self.op.pollution_step(self.obs, 14)["status"], "blocked")
        self.assertTrue(self.op.alternate_rear)

    def test_existing_oil_anchor_counts_toward_prepaid_rear_and_repair(self):
        self.op.state = {}
        scope = dict(new_posts=["rear"], covering_posts=["rear", "oil"], areas=[])
        self.perimeter.state = dict(
            coverage_scopes={"pollution:14": scope},
            posts=[
                dict(name="oil", position=dict(x=1, y=2), lost_unit_numbers=[1, 2, 3, 4]),
                dict(name="rear", position=dict(x=25, y=2)),
            ],
        )
        self.bootstrap.ensure_item.return_value = dict(type="craft")
        self.assertEqual(self.op.pollution_step(self.obs, 14), dict(type="craft"))
        self.bootstrap.ensure_item.assert_called_once_with(self.obs, "gun-turret", 12)
        self.obs["inventory"]["gun-turret"] = 12
        self.op.ammo_source = Mock()
        self.op.ammo_source.ensure_full_magazines.return_value = None
        source = self.perimeter.ammo_source = Mock(commissioned=True)
        source.ensure_full_magazines.return_value = dict(type="take_full_magazines")
        self.assertEqual(self.op.pollution_step(self.obs, 14)["type"], "take_full_magazines")
        self.op.ammo_source.ensure_full_magazines.assert_called_once_with(self.obs, 200)
        source.ensure_full_magazines.assert_called_once_with(self.obs, 40)
        self.perimeter.ensure_coverage.assert_not_called()
        source.ensure_full_magazines.return_value = None
        self.perimeter.ensure_coverage.return_value = dict(
            status="blocked", reason="existing_defense_post_missing_requires_explicit_repair", evidence=dict(post="oil")
        )
        self.perimeter.step.return_value = dict(type="build")
        self.assertEqual(self.op.pollution_step(self.obs, 14), dict(type="build"))
        self.perimeter.step.assert_called_once_with(self.obs, required_posts={"rear", "oil"})
        self.perimeter.ensure_coverage.return_value["evidence"]["post"] = "unrelated"
        self.assertEqual(self.op.pollution_step(self.obs, 14)["status"], "blocked")

    def test_fallen_shared_and_new_anchors_require_previewed_flank(self):
        self.op.state = {}
        self.op.polluted_spawner = 14
        scope = dict(new_posts=["rear"], covering_posts=["rear", "oil"], areas=[])
        self.perimeter.state = dict(
            coverage_scopes={"pollution:14": scope},
            posts=[
                dict(name="oil", position=dict(x=0, y=0), lost_unit_numbers=[1, 2, 3]),
                dict(name="rear", position=dict(x=30, y=1), lost_unit_numbers=[4, 5]),
            ],
        )
        self.op.prepare = Mock(return_value=dict(ok=False, reason="no_wave"))
        self.assertEqual(self.op.pollution_step(self.obs, 14)["reason"], "no_wave")
        self.assertTrue(self.op.alternate_rear)

        def anchors(x, y):
            return dict(ok=True, new_posts=[dict(position=dict(x=x, y=y + i)) for i in (0, 8)])

        self.perimeter.prepare_coverage.side_effect = [anchors(35, 2), anchors(12, 25), anchors(12, -34)]
        with patch.object(self.op, "_wave_from_rears", side_effect=[dict(ok=False), dict(ok=True)]) as preview:
            areas = self.op._flank(self.obs, [self.target], "pollution:14:reserve")
            self.assertTrue(areas)
            self.assertEqual(preview.call_count, 2)
            self.assertIsNone(preview.call_args.args[-1])
        self.perimeter.ensure_coverage.assert_not_called()

    def test_reviewed_rear_needs_distinct_sites_and_complete_native_preview(self):
        self.op.polluted_spawner = 14
        rear = dict(x=0, y=0)
        center = dict(x=100, y=0)
        self.perimeter.state = dict(posts=[dict(coverage_scope="pollution:14", position=rear)])

        def pair(x):
            return dict(ok=True, new_posts=[dict(position=dict(x=x, y=y)) for y in (0, 10)])

        self.perimeter.prepare_coverage.side_effect = [pair(0), pair(55), pair(47)]
        with patch.object(self.op, "_wave_from_rears", side_effect=[dict(ok=False), dict(ok=True)]) as preview:
            result = self.op._preview_rear(self.obs, [self.target], rear, center, "pollution:14:reviewed")
            self.assertEqual(result, [[[36, -6], [58, 6]]])
            self.assertEqual(preview.call_count, 2)
            self.assertIsNone(preview.call_args.args[-1])
        self.perimeter.ensure_coverage.assert_not_called()

    def test_two_exhausted_sites_only_allow_one_reviewed_replacement(self):
        self.op.state = {}
        ids = ["pollution:14", "pollution:14:reserve", "pollution:14:reviewed"]
        self.perimeter.state = dict(
            coverage_scopes={k: dict(new_posts=[k]) for k in ids},
            posts=[dict(name=k, lost_unit_numbers=[1, 2, 3]) for k in ids],
        )
        self.assertEqual(self.op.pollution_step(self.obs, 14)["reason"], "pollution_rear_repeated_losses_need_new_site")
        self.perimeter.ensure_coverage.assert_not_called()

    def test_close_nest_needs_no_artificial_front_beyond_legal_land(self):
        rears = [dict(position=dict(x=0, y=y)) for y in (-3, 3)]
        targets = [dict(position=dict(x=23, y=y)) for y in (-5, 5)]
        candidates, _ = wave_candidates(targets, rears)
        self.assertLessEqual(len(candidates), 256)
        legal = [q for q in candidates if 8 <= q["depth"] <= 20]
        selected = choose_wave(legal, rears, targets)
        self.assertEqual(len(selected), 10)
        positions = [q["position"] for q in selected]
        self.assertTrue(wave_graph(positions, rears, targets))
        for i, p in enumerate(positions):
            self.assertIn(selected[i], legal)
            for q in positions[:i]:
                self.assertGreaterEqual(max(abs(p[k] - q[k]) for k in ("x", "y")), 2)
        self.assertIsNone(choose_wave(legal[:9], rears, targets))
        self.assertIsNone(choose_wave(legal, rears, targets + [dict(position=dict(x=80, y=0))]))
        self.assertIsNone(choose_wave(legal, [rears[0], dict(position=dict(x=0, y=32))], targets))

    def test_coincident_anchor_and_target_centers_do_not_divide_by_zero(self):
        rears = [dict(position=dict(x=0, y=y)) for y in (-10, 10)]
        targets = [dict(position=dict(x=0, y=0))]
        candidates, _ = wave_candidates(targets, rears)
        self.assertTrue(candidates)
        self.assertLessEqual(len(candidates), 256)

    def test_collinear_rears_keep_a_bridge_to_the_trailing_gun(self):
        from factorio_agent.supervisor import _replannable

        self.assertTrue(_replannable("no_concentrated_ten_gun_wave_with_native_land_and_whole_support"))
        self.assertTrue(_replannable("sweep_two_current_armed_rear_anchors_required"))
        for dx, dy in ((1, 0), (0, 1), (-1, 0), (0, -1)):

            def point(u, v):
                return dict(position=dict(x=u * dx - v * dy, y=u * dy + v * dx))

            rears = [point(0, 0), point(27, 1)]
            targets = [point(30, 2), point(29, 9), point(36, 2), point(38, -4), point(42, 5)]
            candidates, _ = wave_candidates(targets, rears)
            self.assertLessEqual(len(candidates), 256)
            legal = [
                q
                for q in candidates
                if all(max(abs(q["position"][k] - p["position"][k]) for k in ("x", "y")) >= 3 for p in targets + rears)
            ]
            chosen = choose_wave(legal, rears, targets)
            self.assertIsNotNone(chosen)
            self.assertTrue(wave_graph([q["position"] for q in chosen], rears, targets))

    def test_distant_rears_get_independent_support_paths_in_one_wave(self):
        rears = [dict(position=dict(x=0, y=y)) for y in (-21, 21)]
        targets = [dict(position=dict(x=46, y=y)) for y in (-4, 4)]
        candidates, _ = wave_candidates(targets, rears)
        self.assertLessEqual(len(candidates), 256)
        chosen = choose_wave(candidates, rears, targets)
        self.assertIsNotNone(chosen)
        self.assertEqual(len(chosen), 10)
        self.assertTrue(wave_graph([q["position"] for q in chosen], rears, targets))

    def test_generic_rotation_translation_free_geometry_has_ten_mutually_rooted_guns_and_target_coverage(self):
        targets = [{"position": {"x": 40 + dx, "y": dy}} for dx, dy in ((-8, -4), (-4, 4), (4, -5), (6, 5), (0, 0))]
        rears = [{"position": {"x": 0, "y": -3}}, {"position": {"x": 0, "y": 3}}]
        candidates, _ = wave_candidates(targets, rears)
        self.assertLessEqual(len(candidates), 256)
        selected = choose_wave(candidates, rears, targets)
        self.assertIsNotNone(selected)
        self.assertEqual(len(selected), 10)
        self.assertTrue(wave_graph([q["position"] for q in selected], rears, targets))
        moved_targets = [{"position": {k: t["position"][k] + v for k, v in (("x", 100), ("y", -200))}} for t in targets]
        moved_rears = [{"position": {k: t["position"][k] + v for k, v in (("x", 100), ("y", -200))}} for t in rears]
        moved, _ = wave_candidates(moved_targets, moved_rears)
        self.assertIsNotNone(choose_wave(moved, moved_rears, moved_targets))

    def test_graph_rejects_uncovered_target_or_a_single_bridge_choke_point(self):
        positions = [q["position"] for q in self.posts]
        self.assertFalse(
            wave_graph(positions, [{"position": {"x": 0, "y": 0}}, {"position": {"x": 0, "y": 4}}], [self.target])
        )
        self.assertNotIn("op.loss_count>=2", SWEEP_DEPLOYMENT_GUARD_LUA)
        self.assertIn("sweep_target_not_covered_by_two_planned_guns", SWEEP_DEPLOYMENT_GUARD_LUA)

    def test_existing_red_stock_is_kept_and_missing_factory_is_actionable_without_handcraft(self):
        self.op._save()
        before = self.op.path.read_bytes()
        self.perimeter.ammo_source = SimpleNamespace(commissioned=True, ensure_full_magazines=Mock())
        with patch.object(self.op, "_craft") as craft:
            result = self.op._stock_wave(
                self.obs, {"main_gun_turrets": 11, "main_ammo": {"full_normal_magazines": 100}}
            )
            craft.assert_not_called()
        self.assertEqual((result["status"], result["required_capability"]), ("waiting", "piercing_ammo"))
        self.assertEqual((result["held_full_stock"], result["missing_full_stock"]), (100, 100))
        self.assertEqual(self.op.path.read_bytes(), before)
        self.bootstrap.ensure_item.assert_not_called()
        self.perimeter.ammo_source.ensure_full_magazines.assert_not_called()

    def test_factory_provider_collects_bounded_red_batches_even_after_old_craft_budget(self):
        action = {"type": "take_factory_magazines", "item": "piercing-rounds-magazine", "count": 50}
        provider = SimpleNamespace(commissioned=True, ensure_full_magazines=Mock(return_value=action))
        self.op.ammo_source = provider
        self.op.state["crafted_by_item"] = {"piercing-rounds-magazine": 200, "firearm-magazine": 200}
        self.op._save()
        before = self.op.path.read_bytes()
        with patch.object(self.op, "_craft") as craft:
            self.assertEqual(
                self.op._stock_wave(self.obs, {"main_gun_turrets": 11, "main_ammo": {"full_normal_magazines": 100}}),
                action,
            )
            craft.assert_not_called()
        provider.ensure_full_magazines.assert_called_once_with(self.obs, 200)
        self.assertEqual(self.op.path.read_bytes(), before)
        self.bootstrap.ensure_item.assert_not_called()

    def test_provider_cannot_request_red_or_yellow_crafting_or_unbounded_transfers(self):
        provider = SimpleNamespace(commissioned=True, ensure_full_magazines=Mock())
        self.op.ammo_source = provider
        for action in (
            {"type": "craft", "recipe": "piercing-rounds-magazine", "count": 25},
            {"type": "craft", "recipe": "firearm-magazine", "count": 50},
            {"type": "take_factory_magazines", "item": "firearm-magazine", "count": 50},
            {"type": "take_factory_magazines", "item": "piercing-rounds-magazine", "count": 51},
        ):
            provider.ensure_full_magazines.return_value = action
            result = self.op._stock_wave(
                self.obs, {"main_gun_turrets": 11, "main_ammo": {"full_normal_magazines": 100}}
            )
            self.assertEqual(result["status"], "blocked")
            self.bootstrap.ensure_item.assert_not_called()

    def test_factory_wait_and_complete_paid_stock_issue_no_supplement(self):
        provider = SimpleNamespace(
            commissioned=True, ensure_full_magazines=Mock(return_value={"status": "waiting", "reason": "factory_empty"})
        )
        self.op.ammo_source = provider
        result = self.op._stock_wave(self.obs, {"main_gun_turrets": 11, "main_ammo": {"full_normal_magazines": 100}})
        self.assertEqual(result["reason"], "factory_empty")
        provider.ensure_full_magazines.reset_mock()
        self.assertIsNone(
            self.op._stock_wave(self.obs, {"main_gun_turrets": 11, "main_ammo": {"full_normal_magazines": 200}})
        )
        provider.ensure_full_magazines.assert_not_called()
        self.bootstrap.ensure_item.assert_not_called()

    def test_active_queue_wait_is_cooperative_and_keeps_checkpoint_byte_identical(self):
        self.op._save()
        before = self.op.path.read_bytes()
        obs = dict(self.obs, crafting_queue=[{"recipe": "piercing-rounds-magazine", "count": 25}])
        result = self.op._stock_wave(obs, {"main_gun_turrets": 11, "main_ammo": {"full_normal_magazines": 50}})
        self.assertEqual(result["status"], "waiting")
        self.assertEqual(self.op.path.read_bytes(), before)
        self.assertNotIn("pending_craft", self.op.state)
        self.perimeter.inspect.assert_not_called()

    def test_legacy_started_batch_reconciles_once_then_waits_without_rewriting_paid_history(self):
        action = self.op._craft("piercing-rounds-magazine", 25, "old policy already-paid native batch fixture")
        rows = [
            dict(event="action_intent", key="same-sweep", tick=100, action=action),
            dict(event="action_result", key="same-sweep", tick=100, result={"ok": True, "started": 25}),
        ]
        (self.root / "job-events.jsonl").write_text("".join(json.dumps(q) + "\n" for q in rows))
        native = dict(
            ok=True,
            native_started=False,
            main_gun_turrets=11,
            main_ammo={"full_normal_magazines": 100},
            posts=[],
            targets=[],
        )
        obs = dict(self.obs, crafting_queue=[{"recipe": "piercing-rounds-magazine", "count": 25}])
        with patch.object(self.op, "inspect", return_value=native), patch.object(self.op, "_craft") as new_craft:
            self.assertEqual(self.op.step(obs)["reason"], "sweep_waiting_normally_paid_crafting_queue")
            saved = deepcopy(self.op.state)
            self.assertEqual(saved["crafted_by_item"]["piercing-rounds-magazine"], 50)
            self.assertNotIn("pending_craft", saved)
            self.assertEqual(self.op.step(obs)["reason"], "sweep_waiting_normally_paid_crafting_queue")
            self.assertEqual(self.op.state, saved)
            new_craft.assert_not_called()
        self.bootstrap.ensure_item.assert_not_called()

    def native_committed(self, losses=3):
        posts = []
        lost = {}
        for i, p in enumerate(self.posts):
            present = i >= losses
            posts.append(
                dict(
                    p,
                    paid=True,
                    present=present,
                    unit_number=100 + i if present else None,
                    marker_unit=100 + i,
                    ammo={"normal_rounds": 100},
                    health=400,
                )
            )
            if not present:
                lost[str(100 + i)] = 150
        return dict(
            ok=True,
            native_started=True,
            listener_owned=True,
            tick=200,
            started_tick=100,
            deadline_tick=10900,
            wave_group_id="paid",
            wave_launch_count=1,
            group_phase="complete",
            group_paid_turrets=10,
            group_loaded_magazines=200,
            group_loaded_rounds=2000,
            group_same_tick=True,
            loss_count=losses,
            posts=posts,
            lost_posts=lost,
            targets=[dict(self.target, present=True, health=200)],
            deaths={},
        )

    def test_committed_wave_keeps_firing_after_three_losses_and_never_launches_or_rebuilds_another(self):
        self.op._save()
        with patch.object(self.op, "inspect", return_value=self.native_committed(3)):
            result = self.op.step(self.obs)
        self.assertEqual(result["status"], "waiting")
        self.assertEqual(result["reason"], "one_concentrated_paid_wave_firing_native_projectiles")
        self.bootstrap.ensure_item.assert_not_called()
        self.builder.ensure_plan.assert_not_called()
        self.perimeter._save.assert_not_called()

    def test_all_guns_lost_blocks_without_repayment_or_forward_rebuild(self):
        self.op._save()
        with patch.object(self.op, "inspect", return_value=self.native_committed(10)):
            result = self.op.step(self.obs)
        self.assertEqual(result["reason"], "sweep_single_wave_lost_no_forward_rebuild")
        self.bootstrap.ensure_item.assert_not_called()
        self.builder.ensure_plan.assert_not_called()

    def test_exact_native_deaths_required_absence_or_wrong_ids_never_prove_victory(self):
        native = self.native_committed(0)
        native["targets"][0]["present"] = False
        self.assertIsNone(self.op._sweep_proof(native))
        native["deaths"] = {"1": {"own_gun_projectile": True}}
        self.assertEqual(self.op._sweep_proof(native)["targets_cleared"], 1)
        native["targets"][0]["unit_number"] = 2
        native["deaths"]["2"] = {"own_gun_projectile": True}
        self.assertIsNone(self.op._sweep_proof(native))

    def test_prelaunch_support_only_deaths_never_claim_a_committed_single_wave(self):
        native = self.native_committed(0)
        native["targets"][0]["present"] = False
        native["deaths"] = {"1": {"own_gun_projectile": True}}
        self.assertIsNotNone(self.op._sweep_proof(native))
        for key, value in (
            ("wave_group_id", None),
            ("group_phase", "intent"),
            ("group_paid_turrets", 0),
            ("group_loaded_magazines", 0),
            ("group_loaded_rounds", 1999),
            ("group_same_tick", False),
        ):
            changed = dict(native, **{key: value})
            self.assertIsNone(self.op._sweep_proof(changed), key)

    def test_old_paused_checkpoint_is_not_rewritten_and_no_prior_checkpoint_is_required(self):
        old = self.root / "nest-assault.json"
        old.write_text("old paused history")
        self.op._save()
        self.assertEqual(old.read_text(), "old paused history")
        exported = deployment_wave(self.op.state)
        self.assertEqual(exported["world_id"], "w")
        self.op.state["phase"] = "stopped"
        with self.assertRaises(ValueError):
            deployment_wave(self.op.state)

    def test_remote_pollution_requires_two_new_posts_and_full_preview_before_stocking(self):
        self.op.state = {}
        self.op.polluted_spawner = 1
        self.perimeter.state = dict(world_id="w", catalog_fingerprint="c", posts=[])
        self.op.threats.survey = Mock(
            return_value=dict(
                ok=True,
                tick=100,
                gun={"range": 18},
                recipes_enabled={"piercing-rounds-magazine": True},
                targets=[dict(self.target, name="biter-spawner", role="spawner", pollution=1, factory_distance=175)],
                friendly_guns=[],
            )
        )
        obs = dict(self.obs, entities=[dict(name="gun-turret", position=dict(x=-135, y=0))])
        pair = [dict(position=dict(x=-2, y=y)) for y in (-4, 4)]
        self.perimeter.prepare_coverage.return_value = dict(ok=True, new_posts=pair)
        with patch.object(self.op, "_wave_from_rears", return_value=dict(ok=True)) as wave:
            result = self.op.prepare(obs)
            self.assertFalse(result["ok"])
            self.assertEqual(result["rear_witnesses"], [])
            self.assertEqual(result["staging_areas"], [[[-13, -6], [9, 6]]])
            self.assertEqual(wave.call_args.args[-2:], (pair, None))
            wave.return_value = dict(ok=False)
            self.assertIsNone(self.op.prepare(obs)["staging_areas"])
            wave.reset_mock()
            self.perimeter.prepare_coverage.return_value = dict(ok=True, new_posts=pair[:1])
            self.assertIsNone(self.op.prepare(obs)["staging_areas"])
            wave.assert_not_called()
        self.perimeter.ensure_coverage.assert_not_called()
        self.assertFalse(self.op.state)

    def test_lone_armed_rear_allows_staging_but_never_launches_a_wave(self):
        gun = dict(
            unit_number=10, position=dict(x=0, y=0), health=400, max_health=400, ammo=dict(full_normal_magazines=10)
        )
        report = dict(
            ok=True,
            tick=100,
            gun={"range": 18},
            recipes_enabled={"piercing-rounds-magazine": True},
            targets=[dict(self.target, name="biter-spawner", role="spawner", pollution=1, factory_distance=40)],
            friendly_guns=[gun],
        )
        self.op.state = {}
        self.op.polluted_spawner = 1
        self.op.threats.survey = Mock(return_value=report)
        with patch.object(self.op, "_wave_from_rears") as wave:
            result = self.op.prepare(self.obs)
            self.assertFalse(result["ok"])
            self.assertEqual(result["staging_areas"], [[[7, -6], [29, 6]]])
            gun["ammo"]["full_normal_magazines"] = 0
            self.assertNotIn("staging_areas", self.op.prepare(self.obs))
            post = dict(position=dict(x=8, y=0), lost_unit_numbers=[8, 9, 10])
            self.perimeter.state = dict(world_id="w", catalog_fingerprint="c", posts=[post])
            self.perimeter.prepare_coverage.return_value = dict(ok=True, new_posts=[{}, {}])
            wave.assert_not_called()
            wave.return_value = dict(ok=True)
            result = self.op.prepare(self.obs)
            self.assertFalse(result["ok"])
            self.assertEqual(result["rear_witnesses"], [])
            self.assertEqual(result["staging_areas"], [[[3, 18], [25, 30]]])
            self.assertIsNone(wave.call_args.args[-1])
            self.perimeter.state["world_id"] = "another"
            self.assertNotIn("staging_areas", self.op.prepare(self.obs))
        self.assertFalse(self.op.path.exists())

    def test_optional_compatible_unlaunched_intent_is_pinned_other_world_is_ignored_without_rewriting_history(self):
        report = dict(
            ok=True,
            tick=100,
            gun={"range": 18},
            force_modifiers={"ammo_damage": 0.2, "turret_damage": 0.2, "gun_speed": 0.3},
            recipes_enabled={"piercing-rounds-magazine": True},
            targets=[dict(self.target, role="worm", dangerously_close=True, factory_distance=20, combat={"range": 25})],
        )
        self.op.state = {}
        self.op.threats.survey = Mock(return_value=report)
        selected = {"ok": True, "wave": {"posts": []}, "surveyed_candidates": 10, "native_legal_candidates": 10}
        prior = dict(
            id="old",
            world_id="w",
            catalog_fingerprint="c",
            actor_unit=11,
            phase="stock",
            targets=[self.target],
            target_set_hash=_hash([self.target]),
        )
        path = self.root / "nest-assault.json"
        path.write_text(json.dumps(prior))
        before = path.read_bytes()
        with patch.object(self.op, "_choose_wave", return_value=selected):
            r = self.op.prepare(self.obs)
        self.assertEqual(r["target_source"]["kind"], "compatible_unlaunched_prior_intent")
        self.assertEqual(path.read_bytes(), before)
        prior["world_id"] = "another-world"
        path.write_text(json.dumps(prior))
        before = path.read_bytes()
        with patch.object(self.op, "_choose_wave", return_value=selected):
            r = self.op.prepare(self.obs)
        self.assertEqual(r["target_source"]["kind"], "fresh_charted_stationary_cluster")
        self.assertEqual(path.read_bytes(), before)
        path.unlink()
        with patch.object(self.op, "_choose_wave", return_value=selected):
            r = self.op.prepare(self.obs)
        self.assertEqual(r["target_source"]["kind"], "fresh_charted_stationary_cluster")
        self.assertFalse(self.op.path.exists())

    def test_unknown_start_outcome_never_succeeds_or_silently_retries(self):
        self.op._save()
        a = dict(
            type="start_nest_sweep",
            operation_id="operation",
            target_set_hash=self.op.state["target_set_hash"],
            expected_world_id="w",
            expected_actor_unit=11,
        )
        self.game.query.side_effect = TimeoutError()
        self.assertEqual(execute_start_sweep(self.game, a)["reason"], "nest_sweep_initialization_outcome_unknown")

    @unittest.skipUnless(LuaRuntime, "optional executable Lua runtime")
    def test_native_start_clock_requires_two_hundred_full_red_and_ten_plain_guns_without_normalizing_partial(self):
        lua = LuaRuntime()
        lua.execute("""d={};x={operation_id="operation",expected_actor_unit=11};a={valid=true,unit_number=11,crafting_queue_size=0}
main={{valid_for_read=true,name="gun-turret",quality={name="normal"},count=10,health=1,spoil_tick=0},
 {valid_for_read=true,name="piercing-rounds-magazine",quality={name="normal"},count=200,health=1,spoil_tick=0,ammo=7,prototype={magazine_size=10}}}
a.get_main_inventory=function()return main end""")
        run = lambda: lua.execute("return(function() " + " ".join(SWEEP_START_STOCK_LUA.splitlines()) + " end)()")
        self.assertEqual(run()["reason"], "sweep_launch_requires_idle_full_stock")
        self.assertEqual(lua.globals().main[2].ammo, 7)
        self.assertIsNone(lua.globals().d.nest_assaults)
        lua.execute("main[2].ammo=10")
        self.assertIsNone(run())
        lua.execute("a.crafting_queue_size=1")
        self.assertEqual(run()["reason"], "sweep_launch_requires_idle_full_stock")


if __name__ == "__main__":
    unittest.main()
