import unittest
from types import SimpleNamespace

from factorio_agent.lab_lane_recovery import BODY, ITEM, proposal, supply

try:
    from lupa import LuaRuntime
except ImportError:
    LuaRuntime = None


class LabRecovery(unittest.TestCase):
    def test_verified_tip_accepts_only_a_registered_live_splitter_and_preserves_its_release(self):
        import json
        import tempfile
        from pathlib import Path
        from unittest.mock import Mock, patch
        from factorio_agent.lab_lane_recovery import retrofit, turn
        from factorio_agent.advanced_circuits import _key

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            meta = dict(world_id="w", catalog_fingerprint="c")
            tip = dict(name="transport-belt", position=dict(x=0.5, y=1.5), direction=12)
            released = dict(tip, position=dict(x=7.5, y=4.5), direction=8)
            splitter = dict(name="splitter", position=dict(x=8, y=4.5), direction=8)
            path = root / "chemical-science.json"
            state = dict(
                meta,
                phase="verified",
                construction_authorized=True,
                core=dict(reserved_area=[[10, 10], [20, 20]]),
                bindings={_key(tip): 5, _key(released): 6},
                plan=dict(entities=[dict(tip), released]),
                lab_interface=dict(
                    layout_policy="owned-eight-lab-north-blue-v1",
                    labs=[dict(position=dict(x=0.5, y=5.5))],
                    entities=[dict(tip)],
                ),
            )
            board = dict(meta, blocks={"chemical_science_production": dict(entities=[tip])})
            (root / "pcb-board.json").write_text(json.dumps(board))
            game = SimpleNamespace(
                backend="assisted", expected_world="w", cfg=SimpleNamespace(runtime_dir=root), query=Mock()
            )
            ctrl = SimpleNamespace(
                state=state,
                path=path,
                game=game,
                catalog=SimpleNamespace(fingerprint="c"),
                _identity=lambda *a: True,
                _save=lambda: path.write_text(json.dumps(state)),
            )
            obs = dict(
                world_id="w",
                actor_unit_number=1,
                tick=10,
                entities=[dict(tip, unit_number=5), dict(tip, position=dict(x=-0.5, y=1.5), direction=8)],
            )
            ex = SimpleNamespace(blue=ctrl, catalog=ctrl.catalog)
            with patch("factorio_agent.bus_lane.route_tap_tiles", return_value={(7.5, 4.5): splitter}):
                self.assertIsNone(retrofit(ex, obs))
                self.assertFalse(path.exists())
                obs["entities"].append(dict(splitter, unit_number=7))
                obs["tick"] += 3600
                action = retrofit(ex, obs)
            self.assertEqual(action["tip"]["after"], 8)
            self.assertEqual(len(state["plan"]["entities"]), 1)
            turn(game, action)
            game.query.assert_called_once()
            self.assertIsNone(retrofit(ex, obs))

    @unittest.skipUnless(LuaRuntime, "optional executable Lua fixture")
    def test_tip_rotation_requires_bound_belt_and_free_exit(self):
        from factorio_agent.lab_lane_recovery import TURN_BODY

        lua = LuaRuntime()
        lua.execute("""
        d={world_id="w"};game={tick=11};x={world="w",tick=10,actor=3,tip={unit=4,before=12,after=8,position={x=1.5,y=2.5}}}
        f={};blocked=1;s={count_entities_filtered=function()return blocked end}
        a={valid=true,unit_number=3,force=f,surface=s}
        function failure(r)return {ok=false,reason=r}end
        e={unit_number=4,position=x.tip.position,direction=12,force=f,surface=s}
        function e.rotate(args)if args.reverse then e.direction=8;return true end end
        function target()return e end
        """)
        self.assertFalse(lua.execute(TURN_BODY)["ok"])
        lua.execute("blocked=0;e.unit_number=9")
        self.assertFalse(lua.execute(TURN_BODY)["ok"])
        lua.execute("e.unit_number=4")
        self.assertTrue(lua.execute(TURN_BODY)["ok"])
        self.assertFalse(lua.execute(TURN_BODY)["ok"])

    def test_current_research_can_clear_mixed_lane_after_queue_admission(self):
        from unittest.mock import patch
        from factorio_agent.handlers.research import research_step

        wait = dict(status="waiting", reason="waiting for commissioned green supply to recover: lab_lane_mixed")
        ex = SimpleNamespace(
            normal_research=SimpleNamespace(step=lambda *a, **kw: wait),
            green=SimpleNamespace(last_proof_failure=dict(reason="lab_lane_mixed", items=[ITEM])),
            game=SimpleNamespace(backend="assisted"),
            catalog=SimpleNamespace(fingerprint="c"),
        )
        obs = dict(world_id="w", actor_unit_number=1, tick=2, research="rocket-silo")
        with patch("factorio_agent.handlers.research.shared_upkeep", return_value=(None, None)):
            self.assertEqual(research_step(ex, obs, {})["type"], "recover_mixed_lab_packs")
            obs["tick"] += 300
            self.assertIs(research_step(ex, obs, {}), wait)
            obs["tick"] += 300
            self.assertEqual(research_step(ex, obs, {})["type"], "recover_mixed_lab_packs")
            wait["reason"] = "other"
            self.assertIs(research_step(ex, obs, {}), wait)

    def test_supply_only_empty_commissioned_labs_in_batches(self):
        blue = SimpleNamespace(
            state=dict(phase="verified", world_id="w", catalog_fingerprint="c", commissioning_proof=dict(lab_units=[2]))
        )
        ex = SimpleNamespace(
            normal_research=SimpleNamespace(blue=blue),
            catalog=SimpleNamespace(fingerprint="c", technologies={"tech": dict(ingredients=[dict(name=ITEM)])}),
        )
        obs = dict(
            world_id="w",
            inventory={ITEM: 46},
            research="tech",
            entities=[dict(name="lab", unit_number=i, position=dict(x=i, y=1), inventory={}) for i in (1, 2)],
        )
        action = supply(ex, obs)
        self.assertEqual((action["position"]["x"], action["count"]), (2, 5))
        obs["entities"][1]["inventory"][ITEM] = 1
        self.assertIsNone(supply(ex, obs))

    def test_only_blue_contamination_on_assisted_world(self):
        failure = dict(reason="lab_lane_mixed", items=["chemical-science-pack"])
        ex = SimpleNamespace(
            green=SimpleNamespace(last_proof_failure=failure),
            game=SimpleNamespace(backend="assisted"),
            catalog=SimpleNamespace(fingerprint="c"),
        )
        obs = dict(world_id="w", actor_unit_number=1, tick=2)
        self.assertEqual(proposal(ex, obs)["world"], "w")
        ex.game.backend = "character"
        self.assertIsNone(proposal(ex, obs))
        ex.game.backend = "assisted"
        failure["items"].append("coal")
        self.assertIsNone(proposal(ex, obs))

    @unittest.skipUnless(LuaRuntime, "optional executable Lua fixture")
    def test_preflight_conservation_and_replay(self):
        lua = LuaRuntime()
        lua.execute("""
        d={world_id="w"};game={tick=10};x={world="w",actor=1,tick=9,join={unit_number=2,direction=4},belts={{direction=4}}}
        capacity=0;held=0;stock=4;f={};s={}
        function failure(r)return {ok=false,reason=r}end
        inv={get_insertable_count=function()return capacity end,insert=function(q)held=held+q.count;return q.count end}
        a={valid=true,unit_number=1,force=f,surface=s,get_main_inventory=function()return inv end}
        line={get_contents=function()return {{name="chemical-science-pack",quality="normal",count=stock}} end,
        remove_item=function(q)stock=stock-q.count;return q.count end}
        function target()return {unit_number=2,direction=4,force=f,get_transport_line=function(i)
        if i==1 and stock>0 then return line else return {get_contents=function()return {}end}end end} end
        """)
        self.assertFalse(lua.execute(BODY)["ok"])
        self.assertEqual(lua.eval("stock"), 4)
        lua.execute("capacity=10")
        self.assertEqual(lua.execute(BODY)["moved"], 4)
        self.assertEqual(lua.eval("held+stock"), 4)
        self.assertFalse(lua.execute(BODY)["ok"])
        lua.execute("""
        x.tick=10;stock=6
        x.belts={{direction=4,name="underground-belt",unit_number=99}}
        function target()return {unit_number=2,direction=4,force=f,get_max_transport_line_index=function()return 4 end,
        get_transport_line=function(i)
        if i==3 and stock>0 then return line else return {get_contents=function()return {}end}end end} end
        """)
        self.assertFalse(lua.execute(BODY)["ok"])
        self.assertEqual(lua.eval("stock"), 6)
        lua.execute("x.belts[1].unit_number=2")
        self.assertEqual(lua.execute(BODY)["moved"], 6)
        self.assertEqual(lua.eval("held+stock"), 10)
