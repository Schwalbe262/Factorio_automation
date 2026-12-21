from copy import deepcopy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from factorio_agent.core.deterministic_builder import FactoryBuilder
from factorio_agent.water_gathering import WaterGathering, water_core, _key, WATER_PROOF_LUA

try:
    from lupa import LuaRuntime
except ImportError:
    LuaRuntime = None


def catalog():
    return SimpleNamespace(
        fingerprint="c",
        entities={
            "offshore-pump": {
                "type": "offshore-pump",
                "electric": False,
                "burner": False,
                "energy_usage": 1000,
                "selection_box": {"left_top": {"x": -0.6, "y": -1.49}, "right_bottom": {"x": 0.6, "y": 0.49}},
                "fluidbox_prototypes": [
                    {
                        "index": 1,
                        "production_type": "output",
                        "pipe_connections": [
                            {
                                "connection_type": "normal",
                                "direction": 8,
                                "positions": [{"x": 0, "y": 0} for _ in range(4)],
                            }
                        ],
                    }
                ],
            }
        },
    )


class WaterGatheringTests(unittest.TestCase):
    @unittest.skipUnless(LuaRuntime, "optional Lua runtime")
    def test_blocked_pipe_corridors_do_not_use_up_the_shoreline_shortlist(self):
        from factorio_agent.water_gathering import outlet_offsets, WATER_SITES_LUA

        lua = LuaRuntime(unpack_returned_tuples=True)
        args = dict(goal=dict(x=0, y=0), offsets=outlet_offsets(catalog()))
        self.assertEqual(args["offsets"]["4"][-1], [-5, 0])
        lua.globals().survey = lua.table_from(args, recursive=True)
        lua.execute("""
            prototypes={entity={["offshore-pump"]={}}}
            s={find_entities_filtered=function(args)
                 if args.area and args.area[1][2]<23 and args.area[1][2]>22 then
                   return {{prototype={fluidbox_prototypes={true}}}}
                 end
                 return {}
               end,
               find_tiles_filtered=function()
                 local tiles={}
                 for i=0,30 do tiles[#tiles+1]={position={x=10,y=i}} end
                 return tiles
               end,
               can_place_entity=function(q)
                 if q.name=="offshore-pump" then return q.direction==4 end
                 return q.position.x~=4.5 or q.position.y>=24
               end}
        """)
        result = lua.execute(WATER_SITES_LUA.replace("helpers.json_to_table(PAYLOAD)", "survey"))
        self.assertEqual(len(result.sites), 6)
        self.assertEqual(result.sites[1].position.y, 25.5)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cat = catalog()
        self.game = SimpleNamespace(cfg=SimpleNamespace(runtime_dir=self.root), query=Mock())
        self.old = {
            "name": "offshore-pump",
            "position": {"x": 54.5, "y": 0.5},
            "direction": 4,
            "unit_number": 166,
            "peers": [{"unit_number": 397, "index": 1}],
        }
        self.sites = {
            "ok": True,
            "sites": [{"position": {"x": 87.5, "y": -25.5}, "direction": 12}],
            "preserved_pumps": [self.old],
        }
        self.game.query.side_effect = lambda script: (
            deepcopy(self.sites) if "local pumps=s.find_entities_filtered" in script else {"ok": True}
        )
        self.builder = SimpleNamespace(
            _occupied_by_plan=FactoryBuilder.__new__(FactoryBuilder)._occupied_by_plan,
            ensure_plan=Mock(return_value={"type": "craft", "recipe": "offshore-pump", "count": 1}),
        )
        self.perimeter = SimpleNamespace(
            prepare_coverage=Mock(return_value={"ok": True, "new_posts": []}),
            ensure_coverage=Mock(return_value=None),
            coverage_proof=Mock(return_value={"complete": True}),
        )
        (self.root / "pcb-board.json").write_text(
            json.dumps({"world_id": "w", "catalog_fingerprint": "c", "blocks": {}})
        )
        self.registry = {
            "world_id": "w",
            "catalog_fingerprint": "c",
            "sources": {"crude-oil": {"unit_number": 6506}, "petroleum-gas": {"unit_number": 7000}},
        }
        (self.root / "fluid-sources.json").write_text(json.dumps(self.registry))
        self.c = WaterGathering(self.game, self.builder, self.cat, self.perimeter)
        self.obs = {
            "ok": True,
            "world_id": "w",
            "tick": 10,
            "entities": [],
            "enabled_recipes": {"offshore-pump": True, "pipe": True},
        }
        self.preflight = patch(
            "factorio_agent.water_gathering.preflight", return_value={"ok": True, "clear_obstacles": []}
        ).start()
        self.addCleanup(patch.stopall)

    def test_brick_intake_once_after_concrete_siting_failure(self):
        from factorio_agent.progression import brick_intake_nodes

        jobs = [dict(capability=c, status="succeeded") for c in ("power", "brick_production", "water_gathering")]
        caps = {"water_gathering"}
        self.assertFalse(brick_intake_nodes(jobs, [], caps))
        jobs.append(
            dict(
                capability="produce",
                status="blocked",
                reason="no_production_row_site_with_complete_connections",
                parameters=dict(item="concrete", fluid_source="concrete-water"),
            )
        )
        nodes = brick_intake_nodes(jobs, [], caps)
        self.assertEqual(nodes[0]["parameters"], {"source_key": "brick-water"})
        self.assertFalse(brick_intake_nodes(jobs, nodes, caps))
        jobs[-1]["parameters"]["item"] = "processing-unit"
        self.assertFalse(brick_intake_nodes(jobs, [], caps))

    def test_acid_intake_for_blocked_acid_only(self):
        from factorio_agent.progression import acid_intake_nodes

        jobs = [
            dict(capability="water_gathering", status="succeeded", parameters={"source_key": "refinery-water"}),
            dict(
                capability="fluid_product",
                status="blocked",
                parameters={"product": "lubricant"},
                reason="no_complete_resource_clear_fluid_product_site",
            ),
        ]
        caps = {"water_gathering"}
        self.assertFalse(acid_intake_nodes(jobs, [], caps))
        jobs[1]["parameters"]["product"] = "sulfuric-acid"
        nodes = acid_intake_nodes(jobs, [], caps)
        self.assertEqual(nodes[0]["parameters"], {"source_key": "acid-intake"})
        self.assertFalse(acid_intake_nodes(jobs, nodes, caps))
        self.assertFalse(acid_intake_nodes(jobs[1:], [], caps))

    def test_direct_refinery_supply_allows_only_a_closer_acid_intake(self):
        from factorio_agent.progression import acid_intake_nodes
        from factorio_agent.water_gathering import _remote_acid_water

        jobs = [
            dict(capability="water_gathering", status="succeeded", parameters={"source_key": "acid-water"}),
            dict(
                capability="fluid_product",
                status="blocked",
                parameters={"product": "sulfuric-acid"},
                reason="fluid_product_no_site_allocation",
            ),
        ]
        self.assertEqual(
            acid_intake_nodes(jobs, [], {"water_gathering"})[0]["parameters"], {"source_key": "acid-intake"}
        )
        water = dict(world_id="w", item="water", position=dict(x=260, y=0))
        ports = {"acid-water": water, "acid-gas": dict(world_id="w", item="petroleum-gas", position=dict(x=0, y=0))}
        self.assertTrue(_remote_acid_water(ports, "w", 320))
        ports["acid-intake"] = water
        self.assertFalse(_remote_acid_water(ports, "w", 320))
        ports["acid-intake"] = dict(water, position=dict(x=2, y=9))
        self.assertTrue(_remote_acid_water(ports, "w", 320))
        ports["acid-intake"]["world_id"] = "wrong"
        self.assertFalse(_remote_acid_water(ports, "w", 320))

    def test_distant_acid_water_needs_a_closer_bound_refinery_shore(self):
        from factorio_agent.water_gathering import _remote_acid_water

        def port(item, x, y):
            return dict(item=item, world_id="w", position=dict(x=x, y=y))

        ports = {
            "acid-gas": port("petroleum-gas", 10, 20),
            "acid-water": port("water", 230, -297),
            "refinery-water": port("water", 20, 203),
        }
        self.assertTrue(_remote_acid_water(ports, "w", 320))
        self.assertFalse(_remote_acid_water(ports, "other", 320))
        self.assertFalse(_remote_acid_water(ports, "w", 200))
        ports["acid-water"] = port("water", 10, 292)
        self.assertFalse(_remote_acid_water(ports, "w", 320))
        # Both deltas fit a native segment, but the diagonal survey exceeds 40k cells.
        ports["acid-water"] = port("water", 250, -229)
        self.assertTrue(_remote_acid_water(ports, "w", 320))
        ports["refinery-water"] = port("water", 220, 220)
        self.assertFalse(_remote_acid_water(ports, "w", 320))
        del ports["acid-water"]
        self.assertFalse(_remote_acid_water(ports, "w", 320))

    def test_acid_intake_requires_bound_shore_and_gas(self):
        c = WaterGathering(self.game, self.builder, self.cat, self.perimeter, source_key="acid-intake")
        self.assertEqual(c.prepare(self.obs)["reason"], "acid_intake_requires_refinery_water_and_gas")
        self.assertFalse(self.game.query.called)

    def test_refinery_intake_uses_only_the_current_world_crude_anchor(self):
        c = WaterGathering(self.game, self.builder, self.cat, self.perimeter, source_key="refinery-water")
        self.assertEqual(c.prepare(self.obs)["reason"], "refinery_water_requires_advanced_crude")
        self.registry["sources"]["advanced-crude"] = dict(
            world_id="w", item="crude-oil", position=dict(x=132.5, y=93.5)
        )
        (self.root / "fluid-sources.json").write_text(json.dumps(self.registry))
        self.assertTrue(c.prepare(self.obs)["ok"])
        self.assertIn("132.5", self.game.query.call_args_list[0].args[0])
        self.sites["sites"] = {}
        self.assertEqual(c.prepare(self.obs)["reason"], "no_independent_resource_free_defended_water_intake")

    def test_refinery_site_failure_requests_independent_water_once(self):
        from factorio_agent.progression import refinery_intake_nodes
        from factorio_agent.jobs import CAPABILITIES

        jobs = [
            dict(capability=c, status="succeeded", parameters=dict(source_key=k))
            for c, k in (("power", None), ("oil_gathering", "advanced-crude"), ("water_gathering", "advanced-water"))
        ]
        self.assertFalse(refinery_intake_nodes(jobs, [], CAPABILITIES))
        jobs.append(
            dict(capability="advanced_petroleum", status="blocked", reason="advanced_no_clear_production_reservation")
        )
        nodes = refinery_intake_nodes(jobs, [], CAPABILITIES)
        self.assertEqual(nodes[0]["parameters"], {"source_key": "refinery-water"})
        self.assertFalse(refinery_intake_nodes(jobs, nodes, CAPABILITIES))
        jobs[-1]["reason"] = "advanced_world_or_catalog_changed"
        self.assertFalse(refinery_intake_nodes(jobs, [], CAPABILITIES))

    @patch("factorio_agent.transport.bus_band", return_value=(0, 0, 20, 320))
    def test_brick_water_searches_outward_from_the_brick_side(self, band):
        c = WaterGathering(self.game, self.builder, self.cat, self.perimeter, source_key="brick-water")
        self.assertEqual(c.prepare(self.obs)["reason"], "brick_water_requires_brick_and_bus")
        path = self.root / "pcb-board.json"
        board = json.loads(path.read_text())
        for x, expected in ((-20, -180), (30, 190)):
            board["blocks"]["brick_production"] = {"reserved_area": [[x - 4, 10], [x + 4, 20]]}
            path.write_text(json.dumps(board))
            self.game.query.reset_mock()
            self.assertTrue(c.prepare(self.obs)["ok"])
            self.assertIn(str(expected), self.game.query.call_args_list[0].args[0])
            self.game.query.reset_mock()
            self.sites["sites"] = []
            self.assertFalse(c.prepare(self.obs)["ok"])
            self.assertEqual(self.game.query.call_count, 3)
            self.assertIn(str(expected + (-96 if x < 0 else 96)), self.game.query.call_args_list[1].args[0])
            self.assertIn(str(expected), self.game.query.call_args_list[2].args[0])
            self.sites["sites"] = [{"position": {"x": 10.5, "y": 10.5}, "direction": 0}]

    @patch("factorio_agent.transport.bus_band", return_value=(0, 0, 20, 320))
    def test_only_empty_brick_intake_can_relocate_after_own_guard_loss(self, band):
        path = self.root / "pcb-board.json"
        board = json.loads(path.read_text())
        board["blocks"]["brick_production"] = {"reserved_area": [[26, 10], [34, 20]]}
        path.write_text(json.dumps(board))
        c = WaterGathering(self.game, self.builder, self.cat, self.perimeter, source_key="brick-water")
        c.state = c.prepare(self.obs)
        self.assertIsNone(c._reserve(self.obs))
        old = deepcopy(c.state)
        scope = dict(commissioned=False, new_posts=["g"])
        self.perimeter.state = {"coverage_scopes": {old["defense_scope_id"]: scope}}
        self.perimeter.inspect = Mock(return_value=dict(ok=True, changed=[], missing=["g"]))
        blocked = dict(status="blocked", reason="existing_defense_post_missing_requires_explicit_repair")
        blocked["evidence"] = dict(post="other")
        self.perimeter.ensure_coverage.return_value = blocked
        self.sites["sites"][0]["position"] = dict(x=120.5, y=70.5)
        self.assertEqual(c.step(self.obs), blocked)
        blocked["evidence"]["post"] = "g"
        scope["commissioned"] = True
        self.assertEqual(c.step(self.obs), blocked)
        scope["commissioned"] = False
        self.assertEqual(c.step(self.obs)["reason"], "water_replacing_exposed_empty_intake")
        c = WaterGathering(self.game, self.builder, self.cat, self.perimeter, source_key="brick-water")
        occupied = dict(self.obs, entities=old["plan"]["entities"])
        self.assertEqual(c._reserve(occupied)["reason"], "water_previous_claim_no_longer_empty")
        self.assertEqual(json.loads(path.read_text())["blocks"][c.block_id], old["plan"])
        self.assertIsNone(c._reserve(self.obs))
        self.assertEqual(json.loads(path.read_text())["blocks"][c.block_id], c.state["plan"])
        self.builder.ensure_plan.assert_not_called()

    def install(self):
        self.c.state = self.c.prepare(self.obs)
        self.assertTrue(self.c.state["ok"], self.c.state)
        self.obs["entities"] = [dict(e, unit_number=i + 100) for i, e in enumerate(self.c.state["plan"]["entities"])]
        self.assertIsNone(self.c._bind(self.obs))

    def test_catalog_rotation_native_pipe_chain_and_full_asymmetric_body_area(self):
        expected = {0: (0.5, 3.5), 4: (-2.5, 0.5), 8: (0.5, -2.5), 12: (3.5, 0.5)}
        geometry = FactoryBuilder.__new__(FactoryBuilder)
        for d, end in expected.items():
            p = water_core(self.cat, {"x": 0.5, "y": 0.5}, d)
            self.assertEqual(tuple(p["ports"][0]["position"].values()), end)
            self.assertEqual(p["ports"][0]["facing"], (8 + d) % 16)
            self.assertEqual(p["required_items"], {"pipe": 3, "offshore-pump": 1})
            boxes = [geometry._occupied_by_plan([e]) for e in p["entities"]]
            self.assertEqual(sum(map(len, boxes)), len(set().union(*boxes)))
            area = p["pump_survey_area"]
            self.assertGreater(area[1][0] - area[0][0], 1)
            self.assertTrue(all("mining_resource" not in e for e in p["entities"]))
        east = water_core(self.cat, {"x": 0.5, "y": 0.5}, 12)["pump_survey_area"]
        self.assertAlmostEqual(east[0][0], -0.99)
        self.assertAlmostEqual(east[1][0], 0.99)

    def test_prepare_readonly_requires_native_unlock_and_preserves_old_pump_snapshot(self):
        before = {p.name: p.read_bytes() for p in self.root.glob("*.json")}
        with patch("factorio_agent.water_gathering._atomic_json") as write:
            result = self.c.prepare(self.obs)
            write.assert_not_called()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["preserved_pumps"], [self.old])
        self.assertEqual(result["plan"]["defense_scope_id"], result["defense_scope_id"])
        self.assertEqual({p.name: p.read_bytes() for p in self.root.glob("*.json")}, before)
        self.assertEqual(self.c.state, {})
        self.builder.ensure_plan.assert_not_called()
        self.assertEqual(
            self.c.prepare({**self.obs, "enabled_recipes": {}})["reason"], "native_water_pump_and_pipe_recipes_required"
        )

    def test_external_energy_or_missing_port_metadata_fails_closed(self):
        self.cat.entities["offshore-pump"]["electric"] = True
        self.assertEqual(self.c.prepare(self.obs)["reason"], "unsupported_native_water_intake")
        self.cat.entities["offshore-pump"]["electric"] = False
        self.cat.entities["offshore-pump"]["fluidbox_prototypes"][0]["pipe_connections"][0]["positions"] = []
        self.assertEqual(self.c.prepare(self.obs)["reason"], "unsupported_native_water_intake")
        self.builder.ensure_plan.assert_not_called()

    def test_foreign_fluid_resource_or_continuation_failure_never_latches_plan(self):
        for reason in (
            "water_intake_near_existing_fluid_network",
            "water_pump_body_over_resource_or_mining_growth",
            "water_output_has_no_clear_resource_free_continuation",
        ):
            self.game.query.side_effect = lambda script, r=reason: (
                deepcopy(self.sites) if "local pumps=s.find_entities_filtered" in script else {"ok": False, "reason": r}
            )
            result = self.c.prepare(self.obs)
            self.assertFalse(result["ok"])
            self.assertEqual(result["evidence"]["candidate_failures"][0]["reason"], reason)
            self.assertFalse(self.c.path.exists())
            self.builder.ensure_plan.assert_not_called()

    def test_defense_and_fresh_coast_whole_checks_precede_first_build(self):
        self.perimeter.ensure_coverage.return_value = {"type": "craft", "recipe": "firearm-magazine", "count": 10}
        self.assertEqual(self.c.step(self.obs)["recipe"], "firearm-magazine")
        self.builder.ensure_plan.assert_not_called()
        self.perimeter.ensure_coverage.return_value = None
        self.game.query.side_effect = None
        self.game.query.return_value = {"ok": False, "reason": "coast_changed"}
        self.assertEqual(self.c.step(self.obs)["reason"], "water_coast_changed_after_defense")
        self.builder.ensure_plan.assert_not_called()

    def test_missing_or_replaced_owned_asset_blocks_reconstruction(self):
        self.install()
        self.obs["entities"][0]["unit_number"] = 999
        self.assertEqual(self.c.step(self.obs)["reason"], "water_asset_missing_or_replaced")
        self.builder.ensure_plan.assert_not_called()

    def test_publication_requires_flow_and_preserves_all_other_fluid_sources(self):
        self.install()
        self.builder.ensure_plan.return_value = {"status": "succeeded"}
        self.c.state["construction_authorized"] = True
        self.game.query.side_effect = None
        self.game.query.return_value = {"ok": False, "reason": "native_independent_water_required"}
        self.assertEqual(self.c.step(self.obs)["status"], "waiting")
        self.assertEqual(json.loads(self.c.sources_path.read_text()), self.registry)
        end = self.c.state["core"]["pipes"][-1]
        unit = self.c.state["bindings"][_key(end)]
        self.game.query.return_value = {"ok": True, "tick": 20, "outlet_unit": unit}
        self.assertEqual(self.c.step(self.obs)["status"], "succeeded")
        saved = json.loads(self.c.sources_path.read_text())["sources"]
        self.assertEqual(saved["crude-oil"], self.registry["sources"]["crude-oil"])
        self.assertEqual(saved["petroleum-gas"], self.registry["sources"]["petroleum-gas"])
        self.assertEqual(saved["water"]["unit_number"], unit)

    def test_existing_registered_water_is_not_silently_rebound(self):
        self.registry["sources"]["water"] = {"unit_number": 999}
        self.c.sources_path.write_text(json.dumps(self.registry))
        self.assertEqual(self.c.prepare(self.obs)["reason"], "water_source_exists_without_intake_checkpoint")
        self.game.query.assert_not_called()

    def test_verified_legacy_scope_publication_recovers_both_metadata_write_orders(self):
        self.install()
        self.c.state["phase"] = "verified"
        self.c.state["plan"].pop("defense_scope_id")
        legacy = deepcopy(self.c.state["plan"])
        desired = dict(legacy, defense_scope_id=self.c.state["defense_scope_id"])
        board = {"world_id": "w", "catalog_fingerprint": "c", "blocks": {"water_gathering": legacy}}
        path = self.root / "pcb-board.json"
        path.write_text(json.dumps(board))
        with patch.object(self.c, "proof", return_value=None):
            self.assertEqual(self.c._reserve(self.obs)["reason"], "water_scope_upgrade_native_proof_required")
        self.assertEqual(json.loads(path.read_text())["blocks"]["water_gathering"], legacy)
        with patch.object(self.c, "proof", return_value={"native": True}):
            self.assertIsNone(self.c._reserve(self.obs))
        self.assertEqual(self.c.state["plan"], desired)
        self.assertEqual(json.loads(path.read_text())["blocks"]["water_gathering"], desired)
        self.c.state["plan"] = legacy
        with patch.object(self.c, "proof", return_value={"native": True}):
            self.assertIsNone(self.c._reserve(self.obs))
        self.assertEqual(self.c.state["plan"], desired)
        self.builder.ensure_plan.assert_not_called()

    def test_scope_upgrade_never_adopts_changed_board_geometry(self):
        self.install()
        self.c.state["phase"] = "verified"
        self.c.state["plan"].pop("defense_scope_id")
        changed = dict(self.c.state["plan"], reserved_area=[[100, 100], [110, 110]])
        path = self.root / "pcb-board.json"
        path.write_text(
            json.dumps({"world_id": "w", "catalog_fingerprint": "c", "blocks": {"water_gathering": changed}})
        )
        with patch.object(self.c, "proof", return_value={"native": True}) as proof:
            self.assertEqual(self.c._reserve(self.obs)["reason"], "water_scope_upgrade_reservation_changed")
            proof.assert_not_called()
        self.assertEqual(json.loads(path.read_text())["blocks"]["water_gathering"], changed)

    @unittest.skipUnless(LuaRuntime, "optional Lua runtime: pip install lupa")
    def test_actual_lua_reciprocal_flow_identity_steam_preservation_and_independent_segments(self):
        self.install()
        lua = LuaRuntime(unpack_returned_tuples=True)

        def table(v):
            if isinstance(v, dict):
                return lua.table_from({k: table(a) for k, a in v.items()})
            if isinstance(v, list):
                return lua.table_from([table(a) for a in v])
            return v

        def decode(v):
            return {k: decode(a) for k, a in v.items()} if hasattr(v, "items") else v

        chain = [self.c.state["core"]["pump"]] + self.c.state["core"]["pipes"]
        lua.globals().chain = table([dict(e, unit_number=self.c.state["bindings"][_key(e)]) for e in chain])
        lua.globals().old = table(self.old)
        lua.globals().helpers = lua.table_from({"json_to_table": lambda raw: table(json.loads(raw))})
        lua.execute("""f={};s={};game={tick=20};prototypes={utility_constants={default_pipeline_extent=320}};one_way=false;contaminated=false;empty=false;merged=false;oversize=false;old_peer_changed=false
function pos(p)return{x=p.x,y=p.y}end
old.force=f;old.surface=s
old.get_fluid_box_neighbours=function()return{{entity={unit_number=old_peer_changed and 999 or 397,has_fluid_segment=function()return true end,get_fluid_segment_id=function()return 3 end},index=1}}end
function setup(i,e)
 e.force=f;e.surface=s;e.get_fluid_contents=function()if empty then return{}end;if contaminated then return{steam=1}end;return{water=10}end
 e.has_fluid_segment=function()return true end;e.get_fluid_segment_id=function()return merged and 3 or 7 end
 e.get_fluid_segment_extent_bounding_box=function()return{left_top={x=0,y=0},right_bottom={x=oversize and 321 or 4,y=1}}end
 e.get_fluid_box_neighbours=function()local peers={};if i>1 and not one_way then peers[#peers+1]={entity=chain[i-1],index=1}end;if i<#chain then peers[#peers+1]={entity=chain[i+1],index=1}end;return peers end
end
for i,e in ipairs(chain)do setup(i,e)end
function target(p,name)if name==old.name and p.x==old.position.x and p.y==old.position.y then return old end;for _,e in ipairs(chain)do if e.name==name and e.position.x==p.x and e.position.y==p.y then return e end end end""")
        self.game.query.side_effect = lambda body: decode(
            lua.execute("return(function() " + " ".join(body.splitlines()) + " end)()")
        )
        self.assertIsNotNone(self.c.proof(self.obs), self.c.last_proof_failure)
        for change, restore in (
            ("one_way=true", "one_way=false"),
            ("contaminated=true", "contaminated=false"),
            ("empty=true", "empty=false"),
            ("merged=true", "merged=false"),
            ("oversize=true", "oversize=false"),
            ("old_peer_changed=true", "old_peer_changed=false"),
            ("old.direction=0", "old.direction=4"),
            ("chain[2].unit_number=999", "chain[2].unit_number=" + str(self.c.state["bindings"][_key(chain[1])])),
        ):
            lua.execute(change)
            self.assertIsNone(self.c.proof(self.obs), change)
            lua.execute(restore)
        for forbidden in ("insert_fluid", "set_fluid", "create_entity", ".researched=", "set_recipe"):
            self.assertNotIn(forbidden, WATER_PROOF_LUA)


if __name__ == "__main__":
    unittest.main()
