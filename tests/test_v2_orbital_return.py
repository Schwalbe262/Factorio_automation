import unittest
from factorio_agent import orbital_return as pad
from factorio_agent.core.deterministic_builder import FactoryBuilder
from test_v2_rocket_stages import LuaRuntime, _one_line


class Landing(unittest.TestCase):
    def test_grid_centers_keep_entire_pad_in_allocation(self):
        self.assertEqual(list(pad._centers(4, -6)), [(4, -6)])
        self.assertEqual(set(pad._centers(-3, 5)), {(-4, 4), (-4, 6), (-2, 4), (-2, 6)})

    def test_snapped_pad_requires_matching_paid_receipt_before_republishing(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import Mock

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            ex = Mock()
            ex.game.cfg.runtime_dir = root
            ex.catalog.fingerprint = "c"
            meta = dict(world_id="w", catalog_fingerprint="c")
            spec = dict(name=pad.PAD, position=dict(x=2, y=-3), direction=0)
            plan = dict(entities=[spec], reserved_area=[[-2, -7], [6, 1]])
            state = dict(meta, plan=plan, platform_index=1)
            board = dict(meta, blocks={pad.BLOCK: plan})
            ledger = dict(world_id="w", jobs={"job": dict(world_id="w", capability=pad.BLOCK)})
            for name, value in [(pad.FILE, state), ("pcb-board.json", board), ("jobs.json", ledger)]:
                (root / name).write_text(json.dumps(value))
            live = dict(spec, position=dict(x=2, y=-2), unit_number=17)
            obs = dict(world_id="w", tick=500, launch=dict(platform_index=1), entities=[live], inventory={})
            intent = dict(event="action_intent", key="job", tick=400, action=dict(spec, type="build"))
            result = dict(
                event="action_result", key="job", tick=400, result=dict(ok=True, status="succeeded", unit_number=17)
            )
            journal = root / "job-events.jsonl"

            def receipts(*events):
                journal.write_text("\n".join(map(json.dumps, events)))

            for events in [
                (intent,),
                (intent, dict(result, tick=401)),
                (intent, dict(result, result=dict(result["result"], unit_number=18))),
            ]:
                receipts(*events)
                self.assertEqual(pad.step(ex, obs)["reason"], "return_pad_changed")
            receipts(intent, result)
            for invalid in (dict(ledger, world_id="other"), dict(ledger, rollback_tick=450)):
                (root / "jobs.json").write_text(json.dumps(invalid))
                self.assertEqual(pad.step(ex, obs)["reason"], "return_pad_changed")
            (root / "jobs.json").write_text(json.dumps(ledger))
            ex.game.query.assert_not_called()
            ex.game.query.side_effect = [dict(ok=False), dict(ok=True), dict(ok=True, status="ready", available=15)]
            self.assertEqual(pad.step(ex, obs)["reason"], "return_pad_changed")
            self.assertEqual(pad._read(root / pad.FILE), state)
            action = pad.step(ex, obs)
            self.assertEqual((action["type"], action["unit"], action["position"]), (pad.BLOCK, 17, live["position"]))
            fixed = pad._read(root / pad.FILE)
            self.assertEqual(fixed["plan"]["reserved_area"], [[-2, -6], [6, 2]])
            self.assertEqual(pad._read(root / "pcb-board.json")["blocks"][pad.BLOCK], fixed["plan"])
            self.assertEqual(
                pad.step(ex, dict(obs, entities=[dict(live, unit_number=18)]))["reason"], "return_pad_changed"
            )
            ex.bootstrap.ensure_item.assert_not_called()
            ex.builder.ensure_plan.assert_not_called()

    def test_landing_pad_wait_services_verified_processor_only_after_stock_check(self):
        from unittest.mock import Mock, patch

        ex = Mock()
        ex.game.cfg.runtime_dir = "."
        obs = dict(inventory={"concrete": 200})
        wait = dict(status="waiting")
        ex.bootstrap.ensure_item.return_value = wait
        with (
            patch.object(pad, "_read", return_value={"verified": True}),
            patch.object(pad.pet, "_identity", return_value=True),
            patch.object(pad, "_publish_pad", return_value=True),
            patch.object(pad, "inspect", return_value=dict(status="build")),
            patch("factorio_agent.electric_engine_supply.processing_iron") as supply,
        ):
            self.assertIs(pad.step(ex, obs), supply.return_value)
            ex.bootstrap.ensure_item.assert_called_once_with(obs, "processing-unit", 10)
            supply.assert_called_once_with(ex, obs)
            supply.return_value = None
            self.assertIs(pad.step(ex, obs), wait)
            for action in (dict(type="take"), dict(status="blocked")):
                ex.bootstrap.ensure_item.return_value = action
                self.assertIs(pad.step(ex, obs), action)
            obs["inventory"]["processing-unit"] = 10
            ex.bootstrap.ensure_item.return_value = wait
            self.assertIs(pad.step(ex, obs), wait)
            self.assertEqual(supply.call_count, 2)

    def test_whole_footprint(self):
        spec = dict(name=pad.PAD, position=dict(x=2, y=3), direction=0)
        self.assertEqual(len(FactoryBuilder.__new__(FactoryBuilder)._occupied_by_plan([spec])), 64)

    @unittest.skipUnless(LuaRuntime, "Lua runtime required")
    def test_request_once_and_verify_on_both_surfaces(self):
        lua = LuaRuntime()
        lua.execute("""
function success(q) q.ok=true;return q end
function failure(reason)return {ok=false,reason=reason}end
f={}
game={tick=500}
x={unit=4,platform_index=2,position={x=0,y=0}}
defines={inventory={hub_main=1,cargo_landing_pad_main=1}}
upperStock=250
lowerStock=0
calls=0
local h={valid=true,get_inventory=function()return {get_item_count=function()return upperStock end}end}
d={first_rocket_launch={platform={valid=true,index=2,hub=h}},orbital_science={platform=2,unit=33}}
local section={index=2,is_manual=true,active=true,set_slot=function(i,v)assert(i==1 and (v.min==250 or v.min==300) and v.value.name=="space-science-pack")
 calls=calls+1;request=v end,get_slot=function(i)assert(i==1);return request end}
local sections={add_section=function()return section end,sections_count=2,
 get_section=function(i)if i==2 then return section else return {} end end}
landing={unit_number=4,force=f,get_logistic_sections=function()return sections end,
 get_inventory=function()return {get_item_count=function()return lowerStock end}end}
s={find_entity=function()return landing end}
""")

        def apply(body):
            return lua.execute(_one_line(body))

        self.assertEqual(apply(pad.OBSERVE).status, "ready")
        self.assertEqual(apply(pad.REQUEST).reason, "return_requested")
        self.assertEqual(apply(pad.REQUEST).reason, "return_request_pending")
        self.assertEqual(lua.eval("calls"), 1)
        lua.execute("lowerStock=7")
        self.assertEqual(apply(pad.OBSERVE).status, "waiting")
        lua.execute("upperStock=0;lowerStock=0")
        self.assertEqual(apply(pad.OBSERVE).status, "waiting")
        lua.execute("lowerStock=250")
        self.assertEqual(apply(pad.OBSERVE).received, 250)
        lua.execute("""
d.orbital_return.section=nil
x.technology="next";x.target=500
f.technologies={next={enabled=true,prerequisites={},research_unit_count=300,
 research_unit_ingredients={{name="space-science-pack",amount=1}}}}
""")
        self.assertEqual(apply(pad.REQUEST).reason, "return_cost_changed")
        lua.execute("x.target=300;request.min=123")
        self.assertEqual(apply(pad.REQUEST).reason, "return_section_changed")
        lua.execute("request.min=250")
        self.assertEqual(apply(pad.REQUEST).reason, "return_request_raised")
        self.assertEqual(apply(pad.REQUEST).reason, "return_request_pending")
        self.assertEqual(lua.eval("calls"), 2)
        self.assertEqual(lua.eval("d.orbital_return.upper"), 250)
        self.assertEqual(lua.eval("d.orbital_return.requested"), 300)
        lua.execute("landing.unit_number=9")
        self.assertFalse(apply(pad.OBSERVE).ok)

    def test_refit_stays_inside_site_republishes_before_build_and_leaves_installed_pad(self):
        import json
        import tempfile
        from pathlib import Path
        from unittest.mock import Mock, patch

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            old = dict(entities=[dict(name=pad.PAD, position=dict(x=5, y=5))])
            identity = dict(world_id="w", catalog_fingerprint="c")
            state = dict(identity, plan=old)
            board = root / "pcb-board.json"
            board.write_text(json.dumps(dict(identity, blocks={pad.BLOCK: old})))
            ex = Mock()
            ex.catalog.fingerprint = "c"
            ex.builder.can_place.side_effect = [dict(ok=False), dict(ok=True)]

            def build(obs, plan):
                self.assertEqual(json.loads(board.read_text())["blocks"][pad.BLOCK], plan)
                self.assertEqual(plan["entities"][0]["position"], dict(x=6, y=4))
                self.assertEqual(plan["reserved_area"], [[2, 0], [10, 8]])
                return dict(type="build")

            ex.builder.ensure_plan.side_effect = build
            with patch.object(pad, "preflight", return_value=dict(ok=True)):
                obs = dict(world_id="w", entities=old["entities"])
                self.assertIsNone(pad._refit(ex, obs, state, root))
                obs["entities"] = []
                self.assertEqual(pad._refit(ex, obs, state, root)["type"], "build")
