from copy import deepcopy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from factorio_agent.defense_perimeter import DefensePerimeter, POSTS, FUTURE_AREAS


class DefensePerimeterTests(unittest.TestCase):
    def test_restore_exact_hardening_target_keeps_hardware_and_other_reservations(self):
        c, obs, _ = self.perimeter(missing=True)
        spec = c.state["posts"][0]
        spec["lost_unit_number"] = 42
        name = "hardening:" + spec["name"] + ":1"
        footprint = [[-51, -27], [-49, -25]]
        margin = [[-55, -26], [-44, -20]]
        c.state["coverage_scopes"] = {
            "industry": dict(commissioned=True, covering_posts=[spec["name"]], survey_bounds=[], areas=[]),
            name: dict(areas=[footprint]),
        }
        plan = dict(
            layout_policy="mutual-open-rear-bastions-v1",
            reserved_area=margin,
            entities=[
                dict(name="gun-turret", position=dict(x=-53, y=-24)),
                dict(name="stone-wall", position=dict(x=-51.5, y=-23.5)),
            ],
        )
        board = dict(world_id="w", catalog_fingerprint="catalog", blocks={"defense_" + name: plan})
        with (
            tempfile.TemporaryDirectory() as folder,
            patch("factorio_agent.defense_perimeter.native_candidate_survey") as survey,
        ):
            c.path = Path(folder) / "defense-perimeter.json"
            (c.path.parent / "pcb-board.json").write_text(json.dumps(board), encoding="utf-8")
            c._coverage_reservations = Mock(return_value=[margin, footprint, footprint])
            survey.return_value = dict(ok=True, candidates=[])
            self.assertFalse(c._replacement_site(obs, spec))
            reserved = survey.call_args.args[3]
            self.assertEqual(reserved.count(footprint), 1)
            self.assertNotIn(margin, reserved)
            self.assertIn([[-54, -25], [-52, -23]], reserved)
            self.assertIn([[-52, -24], [-51, -23]], reserved)

    def test_lost_bastion_is_not_an_industrial_replacement_site(self):
        c, _, _ = self.perimeter(missing=True)
        spec = c.state["posts"][0]
        spec.update(lost_unit_number=101, coverage_scope="hardening:west:1")
        c.state["coverage_scopes"] = {"hardening:west:1": {"commissioned": True, "covering_posts": [spec["name"]]}}
        self.assertFalse(c._replacement_site({"world_id": "w"}, spec))
        spec.pop("coverage_scope")
        self.assertFalse(c._replacement_site({"world_id": "w"}, spec))
        c.game.query.assert_not_called()

    def perimeter(self, *, ammo=10, held=10, missing=False, commissioned=True):
        c = DefensePerimeter.__new__(DefensePerimeter)
        c.path = Path("unused-defense-test") / "defense-perimeter.json"
        c.catalog = SimpleNamespace(fingerprint="catalog")
        c.game = SimpleNamespace(query=Mock(return_value={"ok": True, "resources": 0}))
        c.bootstrap = SimpleNamespace(
            ensure_item=Mock(side_effect=lambda obs, item, count: {"type": "craft", "recipe": item, "count": count})
        )
        c._save = Mock()
        spec = {"name": "west_smelter", "position": {"x": -50, "y": -26}, "commissioned": commissioned}
        if not missing:
            spec["unit_number"] = 100
        c.state = {
            "schema_version": 1,
            "world_id": "w",
            "catalog_fingerprint": "catalog",
            "range": 18,
            "posts": [spec],
            "phase": "deploy",
        }
        post = {
            "name": "west_smelter",
            "position": spec["position"],
            "unit_number": 100,
            "ammo": ammo,
            "full_magazines": ammo,
            "ammo_rounds": ammo * 10,
            "health": 400,
            "max_health": 400,
            "nearby_enemies": 0,
        }
        if missing:
            post.update(missing=True, ammo=0, full_magazines=0, ammo_rounds=0)
        report = {
            "ok": True,
            "tick": 55,
            "posts": [post],
            "missing": ["west_smelter"] if missing else [],
            "unarmed": ["west_smelter"] if not missing and ammo == 0 else [],
            "refill": ["west_smelter"] if not missing and ammo < 5 else [],
            "changed": [],
            "damaged": [],
            "actor_full_magazines": held,
            "actor_partial_magazines": 0,
        }
        c.inspect = Mock(return_value=report)
        obs = {"ok": True, "world_id": "w", "tick": 50, "inventory": {"firearm-magazine": held, "gun-turret": 1}}
        return c, obs, report

    def test_other_jobs_do_not_start_or_construct_an_uninitialized_perimeter(self):
        c, obs, _ = self.perimeter()
        c.state = {}
        self.assertIsNone(c.upkeep(obs))
        c.inspect.assert_not_called()
        c.bootstrap.ensure_item.assert_not_called()
        c.game.query.assert_not_called()

    def test_repeated_normal_losses_retain_prior_provenance_with_bounded_history(self):
        c, _, report = self.perimeter()
        spec = c.state["posts"][0]
        spec.update(lost_unit_number=90, lost_unit_numbers=[80])
        report["posts"][0]["missing"] = True
        c._bind(report)
        self.assertEqual(spec["lost_unit_numbers"], [80, 90, 100])
        spec.update(unit_number=101, commissioned=True)
        c._bind(report)
        self.assertEqual(spec["lost_unit_numbers"], [80, 90, 100, 101])
        for unit in range(102, 122):
            spec["unit_number"] = unit
            c._bind(report)
        self.assertEqual(len(spec["lost_unit_numbers"]), 16)
        self.assertEqual(spec["lost_unit_numbers"][-2:], [120, 121])
        self.assertEqual(spec["lost_unit_origin"], 80)

    def test_proactive_deployment_starts_with_western_producers_before_labs(self):
        names = [name for name, _, _ in POSTS]
        self.assertEqual(names[:3], ["west_smelter", "north_smelter", "coal_south"])
        self.assertLess(names.index("main_bus_middle"), names.index("labs_north"))
        self.assertEqual(len(names), 8)

    def test_prepare_is_read_only_and_does_not_require_current_enemies(self):
        with tempfile.TemporaryDirectory() as directory:
            game = SimpleNamespace(
                cfg=SimpleNamespace(runtime_dir=directory),
                query=Mock(
                    return_value={
                        "ok": True,
                        "range": 18,
                        "posts": [
                            {
                                "name": name,
                                "anchor": {"x": anchor[0], "y": anchor[1]},
                                "focus": {"x": focus[0], "y": focus[1]},
                                "position": {"x": i * 4, "y": -20},
                            }
                            for i, (name, anchor, focus) in enumerate(POSTS)
                        ],
                    }
                ),
            )
            c = DefensePerimeter(game, None, SimpleNamespace(fingerprint="catalog"))
            c.adaptive_enabled = False  # Preserve the historical layout's read-only API.
            obs = {"world_id": "w", "tick": 1, "enabled_recipes": {"gun-turret": True, "firearm-magazine": True}}
            with patch("factorio_agent.defense_perimeter._atomic_json") as write:
                result = c.prepare(obs)
                write.assert_not_called()
            self.assertTrue(result["ok"])
            self.assertEqual(result["requirements"], {"gun-turret": 8, "firearm-magazine": 80})
            self.assertEqual(result["reserved_areas"], list(FUTURE_AREAS))
            self.assertFalse(c.path.exists())
            self.assertEqual(c.state, {})

    def test_prepare_requires_native_recipes_before_query_or_cost(self):
        c, _, _ = self.perimeter()
        c.state = {}
        self.assertEqual(
            c.prepare({"world_id": "w", "enabled_recipes": {}})["reason"],
            "native_gun_turret_and_normal_magazine_recipes_required",
        )
        c.game.query.assert_not_called()

    def test_changed_world_blocks_status_without_native_effects(self):
        c, obs, _ = self.perimeter()
        del c.inspect
        self.assertEqual(
            c.inspect({**obs, "world_id": "other"})["reason"], "defense_perimeter_world_or_catalog_changed"
        )
        c.game.query.assert_not_called()

    def test_site_failure_is_reported_and_never_spends_materials(self):
        c, obs, _ = self.perimeter(missing=True)
        c.game.query.return_value = {"ok": False, "resources": 0}
        result = c.step(obs)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["reason"], "prepared_defense_site_changed")
        c.bootstrap.ensure_item.assert_not_called()

    def test_new_post_requires_ten_full_normal_magazines_before_build(self):
        c, obs, _ = self.perimeter(missing=True, held=9)
        action = c.step(obs)
        self.assertEqual(action, {"type": "craft", "recipe": "firearm-magazine", "count": 10})
        c.game.query.assert_not_called()

    def test_new_post_requires_normally_crafted_turret_item(self):
        c, obs, _ = self.perimeter(missing=True)
        obs["inventory"]["gun-turret"] = 0
        self.assertEqual(c.step(obs)["recipe"], "gun-turret")

    def test_oil_reinforcement_is_bounded_and_resumes_after_original_rebuild(self):
        c, obs, _ = self.perimeter(missing=True)
        c.state["adaptive_policy"] = {"active_posts": []}
        spec = c.state["posts"][0]
        spec.update(coverage_scope="oil-field", lost_unit_numbers=[9, 10, 10])
        c.ensure_coverage = Mock(return_value={"type": "craft"})
        self.assertIsNone(c._support_lost_post(obs))
        spec["lost_unit_numbers"].append(11)
        self.assertEqual(c._support_lost_post(obs), {"type": "craft"})
        key = "support--50--26"
        c.ensure_coverage.assert_called_once_with(obs, key, [[[-53.5, -29.5], [-46.5, -22.5]]])
        self.assertIsNone(c._support_lost_post(obs))
        c.state["coverage_scopes"] = {key: {"commissioned": False}}
        spec["unit_number"] = 12
        obs["tick"] += 180
        self.assertEqual(c._support_lost_post(obs), {"type": "craft"})
        c.state["coverage_scopes"][key]["commissioned"] = True
        obs["tick"] += 180
        spec.pop("unit_number")
        self.assertIsNone(c._support_lost_post(obs))
        self.assertEqual(c.ensure_coverage.call_count, 2)

    def test_paid_stock_emits_normal_build_at_native_checked_fixed_post(self):
        c, obs, _ = self.perimeter(missing=True)
        action = c.step(obs)
        self.assertEqual(
            (action["type"], action["name"], action["position"]), ("build", "gun-turret", {"x": -50, "y": -26})
        )
        c.game.query.assert_called_once()
        c.bootstrap.ensure_item.assert_not_called()

    def test_replacement_loads_only_paid_full_normal_magazines_on_build(self):
        from factorio_agent.core.deterministic_game import DeterministicGame

        try:
            from lupa import LuaRuntime
        except ImportError:
            self.skipTest("Lua runtime unavailable")
        c, obs, _ = self.perimeter(missing=True)
        obs["actor_unit_number"] = 5
        c.state["posts"][0]["lost_unit_number"] = 73
        action = c.step(obs)
        self.assertTrue(action["load_replacement"])
        game = DeterministicGame(None)
        game.query = lambda body: body
        game._record_action = lambda action, result: result
        body = game.act(action)
        lua = LuaRuntime()
        setup = """
local function mag(n,ammo,quality)
 return {valid_for_read=true,name="firearm-magazine",count=n,ammo=ammo,prototype={magazine_size=10},quality={name=quality}}
end
local inv={mag(8,3,"normal"),mag(10,10,"rare"),mag(stock,10,"normal")}
local paid=0
inv.get_item_count=function() return 1 end
inv.remove=function() paid=paid+1 return 1 end
local dest={valid=true,get_item_count=function()return 0 end,insert=function(q)return q.count end}
local a={unit_number=5,valid=true,get_main_inventory=function()return inv end}
local d={world_id="w"}
local defines={inventory={turret_ammo=1}}
local prototypes={entity={["gun-turret"]={items_to_place_this={{name="gun-turret"}}}}}
local helpers={json_to_table=function()return action end}
local function target()return nil end
local s={can_place_entity=function()return true end,create_entity=function()
 return {unit_number=74,get_inventory=function()return dest end}end}
local function success(q)return q.loaded_magazines end
local function failure(q)return q end
local function run()
"""
        run = lua.eval(
            "function(action,stock) "
            + setup
            + body
            + " end return run(),paid,inv[1].count,inv[2].count,inv[3].count end"
        )
        self.assertEqual(run(lua.table_from(action, recursive=True), 5), (10, 1, 1, 10, 2))
        self.assertEqual(run(lua.table_from(action, recursive=True), 2), ("replacement_magazines_changed", 0, 8, 10, 2))
        self.assertEqual(
            run(lua.table_from(dict(action, world_id="other"), recursive=True), 5),
            ("replacement_post_changed", 0, 8, 10, 5),
        )

    def test_support_walls_charge_available_stock_and_skip_ore_and_collisions(self):
        from factorio_agent.post_walls import paid_walls

        try:
            from lupa import LuaRuntime
        except ImportError:
            self.skipTest("Lua runtime unavailable")
        action = dict(name="gun-turret", position=dict(x=0, y=0), wall_facing=4, load_replacement=True)
        lua = LuaRuntime()
        lua.globals().parse = lambda value: lua.table_from(json.loads(value), recursive=True)
        setup = """
local helpers={json_to_table=parse}
local e={unit_number=5}
local loaded=10
local stock=8
local inv={remove=function(q)
 assert(q.name=="stone-wall" and q.count==1 and q.quality=="normal")
 stock=stock-1 return 1 end,insert=function(q)stock=stock+1 end}
local s={count_entities_filtered=function(q)return q.area[1][2]==1 and 1 or 0 end,
 can_place_entity=function(q)return q.position.y~=-1.5 end,
 create_entity=function(q)if q.position.y<0 then return nil end return {unit_number=22} end}
local a={}
local function success(q)return #q.paid_walls,stock end
"""
        self.assertEqual(lua.execute(setup + paid_walls(action)), (1, 7))
        with self.assertRaises(ValueError):
            paid_walls(dict(action, load_replacement=False))

    def test_initial_loading_reaches_ten_even_if_refill_threshold_is_already_met(self):
        c, obs, _ = self.perimeter(ammo=7, commissioned=False)
        action = c.step(obs)
        self.assertEqual((action["type"], action["count"]), ("insert", 3))
        self.assertEqual(action["expected_entity_unit"], 100)
        self.assertEqual(action["expected_entity_world_id"], "w")
        self.assertEqual((action["item"], action["inventory"]), ("firearm-magazine", "turret_ammo"))

    def test_factory_batches_only_for_armed_quiet_posts(self):
        from factorio_agent.defense_perimeter import AMMO_BATCH_WAIT

        c, obs, report = self.perimeter(ammo=4, held=0)
        obs["technologies"] = {"rocket-silo": True}
        c._ensure_magazines = Mock(return_value=dict(type="take_full_magazines", count=1))
        self.assertEqual(c._refill(obs, report)["reason"], AMMO_BATCH_WAIT)
        obs["tick"] += 600
        self.assertEqual(c._refill(obs, report)["count"], 1)
        c._ensure_magazines.return_value["count"] = 5
        self.assertEqual(c._refill(obs, report)["count"], 5)
        c._ensure_magazines.return_value["count"] = 1
        self.assertEqual(c._refill(obs, report, priority=["west_smelter"])["count"], 1)
        report["posts"][0]["nearby_enemies"] = 1
        self.assertEqual(c._refill(obs, report)["count"], 1)
        report["posts"][0]["nearby_enemies"] = 0
        c.state["posts"].append(dict(c.state["posts"][0], name="empty"))
        report["posts"].append(dict(report["posts"][0], full_magazines=0))
        self.assertEqual(c._refill(obs, report)["count"], 1)
        c._ensure_magazines.assert_called_with(obs, report, 10)

    def test_low_red_stack_never_receives_yellow_but_empty_post_can_fall_back(self):
        c, obs, report = self.perimeter(ammo=4)
        for post in report["posts"]:
            post["ammo_item"] = "piercing-rounds-magazine"
        self.assertIsNone(c._refill(obs, report))
        report["posts"][0].pop("ammo_item")
        report["posts"][0]["full_magazines"] = 0
        self.assertEqual(c._refill(obs, report)["item"], "firearm-magazine")

    def test_upkeep_refills_below_five_to_ten(self):
        c, obs, _ = self.perimeter(ammo=4)
        action = c.upkeep(obs)
        self.assertEqual((action["type"], action["count"]), ("insert", 6))
        self.assertEqual(action["expected_entity_unit"], 100)

    def test_upkeep_leaves_five_or_more_magazines_for_other_job_progress(self):
        for ammo in (5, 9, 10):
            c, obs, _ = self.perimeter(ammo=ammo)
            self.assertIsNone(c.upkeep(obs))
            c.bootstrap.ensure_item.assert_not_called()

    def test_four_full_plus_one_partial_does_not_deadlock_radar_arming(self):
        c, obs, report = self.perimeter(ammo=5)
        report["posts"][0].update(full_magazines=4, ammo_rounds=48)
        action = c.upkeep(obs)
        self.assertEqual((action["type"], action["count"]), ("insert", 6))
        self.assertEqual(action["expected_entity_unit"], 100)

    def test_missing_native_full_count_never_infers_five_full_from_item_count(self):
        c, obs, report = self.perimeter(ammo=5)
        report["posts"][0].pop("full_magazines")
        self.assertEqual(c.upkeep(obs)["reason"], "native_full_magazine_count_required")
        c.bootstrap.ensure_item.assert_not_called()

    def test_partial_or_other_quality_actor_ammo_cannot_make_crafting_report_success(self):
        c, obs, report = self.perimeter(ammo=4, held=0)
        obs["inventory"]["firearm-magazine"] = 200
        report["actor_partial_magazines"] = 1
        action = c.upkeep(obs)
        self.assertEqual(action["recipe"], "firearm-magazine")
        called_obs, item, needed = c.bootstrap.ensure_item.call_args.args
        self.assertEqual(called_obs["inventory"]["firearm-magazine"], 0)
        self.assertEqual((item, needed), ("firearm-magazine", 6))
        self.assertEqual(obs["inventory"]["firearm-magazine"], 200)

    def test_insert_is_bounded_by_native_full_actor_stock(self):
        c, obs, _ = self.perimeter(ammo=0, held=2)
        self.assertEqual(c.upkeep(obs)["count"], 2)

    def test_replaced_post_identity_is_never_refilled_or_built_over(self):
        c, obs, report = self.perimeter(ammo=0)
        report["changed"] = ["west_smelter"]
        report["posts"][0]["identity_changed"] = True
        self.assertEqual(c.upkeep(obs)["reason"], "defense_post_identity_changed")
        self.assertEqual(c.step(obs)["reason"], "defense_post_identity_changed")
        c.bootstrap.ensure_item.assert_not_called()
        c.game.query.assert_not_called()

    def test_destroyed_known_post_can_be_rebuilt_normally_by_explicit_step(self):
        c, obs, report = self.perimeter(missing=True)
        c.state["posts"][0]["unit_number"] = 99
        self.assertEqual(c.step(obs)["type"], "build")
        self.assertEqual(c.state["posts"][0]["lost_unit_number"], 99)
        self.assertNotIn("unit_number", c.state["posts"][0])
        self.assertFalse(c.state["posts"][0]["commissioned"])

    def test_other_jobs_do_not_build_the_pending_missing_posts(self):
        c, obs, _ = self.perimeter(missing=True)
        self.assertIsNone(c.upkeep(obs))
        c.game.query.assert_not_called()

    def test_commissioning_proof_needs_every_declared_post_and_initial_load(self):
        c, obs, report = self.perimeter()
        evidence = c.proof(obs)
        self.assertEqual(evidence["native_range"], 18)
        self.assertIn("no automatic-ammo or combat-stress certification", evidence["scope"])
        for key in ("missing", "changed", "unarmed", "refill"):
            changed = deepcopy(report)
            changed[key] = ["west_smelter"]
            self.assertIsNone(c._proof(changed))
        c.state["posts"][0]["commissioned"] = False
        self.assertIsNone(c.proof(obs))

    def test_inspect_exposes_native_missing_unarmed_damage_and_identity_status(self):
        c, obs, _ = self.perimeter()
        del c.inspect
        c.game.query.return_value = {
            "ok": True,
            "tick": 99,
            "actor_full_magazines": 9,
            "actor_partial_magazines": 1,
            "posts": [
                {
                    "name": "west_smelter",
                    "ammo": 0,
                    "ammo_rounds": 0,
                    "health": 150,
                    "max_health": 400,
                    "identity_changed": True,
                    "nearby_enemies": 2,
                },
                {"name": "lost", "missing": True, "ammo": 0, "ammo_rounds": 0},
            ],
        }
        report = c.inspect(obs)
        self.assertEqual(report["missing"], ["lost"])
        self.assertEqual(report["unarmed"], ["west_smelter"])
        self.assertEqual(report["refill"], ["west_smelter"])
        self.assertEqual(report["damaged"], ["west_smelter"])
        self.assertEqual(report["changed"], ["west_smelter"])
        self.assertEqual(report["posts"][0]["nearby_enemies"], 2)
        c._save.assert_not_called()


if __name__ == "__main__":
    unittest.main()
