from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

from factorio_agent import late_water
from factorio_agent.board import entity
from test_v2_rocket_stages import LuaRuntime, _one_line


class LateWater(TestCase):
    def setUp(self):
        self.pipes = [entity("pipe", i + 0.5, 0.5) for i in range(5)]
        self.ex = SimpleNamespace(
            game=Mock(backend="assisted"),
            catalog=SimpleNamespace(fingerprint="c"),
            production_rows=Mock(),
            builder=Mock(),
            bootstrap=Mock(),
            _advanced_petroleum=Mock(),
            _fluid_products=Mock(),
        )
        self.owner = self.ex._advanced_petroleum.return_value
        self.ex._fluid_products.return_value.state = {}
        self.ex.game.query.return_value = {"ok": True}
        self.obs = dict(
            world_id="w",
            launch={"ordered": True},
            inventory={"pipe": 2},
            entities=[dict(self.pipes[i], unit_number=i + 10) for i in (0, 1, 4)],
        )
        self.plan = dict(entities=self.pipes)
        self.state = dict(
            world_id="w",
            catalog_fingerprint="c",
            phase="verified",
            plan=self.plan,
            bindings={late_water._key(p): i + 10 for i, p in enumerate(self.pipes)},
            routes=dict(water=dict(entities=self.pipes, first_neighbor=self.pipes[0])),
        )
        self.owner.state = self.state
        self.board = dict(world_id="w", catalog_fingerprint="c", blocks=dict(advanced_petroleum=self.plan))
        self.ex.production_rows._board.return_value = self.board

    @patch("factorio_agent.electric_engine_supply.restore_processor_feed", return_value=None)
    @patch.object(late_water, "preflight", return_value=dict(ok=True))
    def test_processor_planning_reopens_commissioned_water_before_siting(self, check, circuits):
        from factorio_agent.electric_engine_supply import processor_prerequisite

        self.ex.production_rows.state.return_value = {}
        action = processor_prerequisite(self.ex, self.obs)
        self.assertEqual(action["previous_unit"], 12)
        self.assertEqual(action["water_peers"], {"11": True})
        self.ex.production_rows.state.return_value = {"phase": "build"}
        self.assertIsNone(processor_prerequisite(self.ex, self.obs))
        check.assert_called_once()

    @patch.object(late_water, "preflight", return_value=dict(ok=True))
    def test_reconcile_only_native_replacement_then_continue_from_it(self, check):
        action = late_water.restore(self.ex, self.obs)
        self.assertEqual((action["type"], action["previous_unit"], action["water_peers"]), ("build", 12, {"11": True}))
        self.owner._save.assert_not_called()
        self.obs["entities"].append(dict(self.pipes[2], unit_number=52))
        self.ex.game.query.return_value = {"ok": False}
        self.assertIsNone(late_water.restore(self.ex, self.obs))
        self.owner._save.assert_not_called()
        self.ex.game.query.return_value = {"ok": True}
        action = late_water.restore(self.ex, self.obs)
        self.assertEqual(action["water_peers"], {"52": True, "14": True})
        self.owner._save.assert_called_once()
        self.assertEqual(self.state["bindings"][late_water._key(self.pipes[2])], 52)

    @patch.object(late_water, "preflight", return_value=dict(ok=True))
    def test_acid_water_uses_real_stock_and_rejects_foreign_neighbor(self, check):
        self.owner.state = {}
        self.ex._fluid_products.return_value.state = dict(
            products={
                "sulfuric-acid": dict(self.state, fluid_plans=dict(water=dict(route=self.state["routes"]["water"])))
            }
        )
        self.board["blocks"] = {"fluid_product_sulfuric-acid": self.plan}
        self.obs["inventory"].clear()
        self.ex.bootstrap.ensure_item.return_value = dict(type="take_many", item="pipe")
        self.assertEqual(late_water.restore(self.ex, self.obs)["type"], "take_many")
        self.ex.bootstrap.ensure_item.assert_called_once_with(self.obs, "pipe", 2)
        self.ex.game.query.return_value = {"ok": False}
        self.assertIsNone(late_water.restore(self.ex, self.obs))

    def test_never_retarget_changed_world_plan_or_interface(self):
        self.assertIsNone(late_water.restore(self.ex, dict(self.obs, world_id="other")))
        self.assertIsNone(late_water.restore(self.ex, dict(self.obs, entities=self.obs["entities"][1:])))
        self.board["blocks"].clear()
        self.assertIsNone(late_water.restore(self.ex, self.obs))
        self.ex.game.query.assert_not_called()

    @skipUnless(LuaRuntime, "Lua runtime required")
    def test_live_guard_before_payment(self):
        lua = LuaRuntime()
        lua.execute("""
f={};d={world_id="w"}
fluid="water"
e={name="pipe",force=f,prototype={fluidbox_prototypes={1}},unit_number=9,position={x=1,y=2},
get_fluid_contents=function()return {[fluid]=1} end}
s={find_entities_filtered=function()return {e}end,count_entities_filtered=function()return 0 end}
spec={name="pipe",position={x=2,y=2},world_id="w",previous_unit=8,water_peers={["9"]=true}}
function table_size(t)local n=0;for k in pairs(t)do n=n+1 end return n end
""")
        check = _one_line(late_water.CHECK + "return water_site(spec)")
        self.assertTrue(lua.execute(check))
        for change in [
            'fluid="light-oil"',
            'fluid="water";e.unit_number=10',
            'e.unit_number=9;d.water_replacements={["8"]=11}',
        ]:
            lua.execute(change)
            self.assertFalse(lua.execute(check))
