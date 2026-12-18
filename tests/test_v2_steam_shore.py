import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from factorio_agent.steam_shore import BUILD, repair
from test_v2_rocket_stages import LuaRuntime, _one_line


class SteamShore(unittest.TestCase):
    def test_bound_reservation_and_paid_craft_first(self):
        first = dict(name="steam-engine", position=dict(x=0.5, y=0.5), direction=4)
        target = dict(first, position=dict(x=5.5, y=0.5))
        plan = dict(entities=[first, target])
        game = SimpleNamespace(backend="assisted", query=Mock(return_value=dict(ok=True, tile=dict(x=7, y=1))))
        stage = SimpleNamespace(game=game, state=dict(plan=plan), block="steam", builder=Mock())
        stage.builder.bootstrap.ensure_item.return_value = dict(type="craft")
        obs = dict(
            enabled_recipes={"landfill": True}, inventory={}, actor_unit_number=3, entities=[dict(first, unit_number=4)]
        )
        board = dict(blocks=dict(steam=dict(plan, reserved_area=[[-2, -2], [8, 2]])))

        def choose():
            return repair(
                stage, obs, board, dict(reason="reserved block placement is obstructed", evidence=dict(entity=target))
            )

        self.assertEqual(choose()["type"], "craft")
        stage.builder.bootstrap.ensure_item.assert_called_once_with(obs, "landfill", 1)
        obs["inventory"]["landfill"] = 1
        self.assertEqual(choose()["type"], "steam_landfill")
        board["blocks"]["steam"]["reserved_area"][1][0] = 7
        self.assertIsNone(choose())
        board["blocks"].clear()
        self.assertIsNone(choose())

    @unittest.skipUnless(LuaRuntime, "Lua runtime required")
    def test_recheck_water_pump_and_payment_before_one_tile_change(self):
        lua = LuaRuntime()
        lua.execute("""
function failure(reason)return {ok=false,reason=reason}end
function success(q)q.ok=true;return q end
a={unit_number=3}
f={recipes={landfill={enabled=true}}}
x={actor=3,unit=4,direction=4,first={x=.5,y=.5},position={x=5.5,y=.5},tile={x=7,y=1}}
water={name="water",position=x.tile}
engine={unit_number=4,direction=4,position=x.first,force=f}
s={find_entity=function()return engine end,
 count_entities_filtered=function(q)if q.type then return pump or 0 end;return occupied or 0 end,
 find_tiles_filtered=function()return wet or {water} end,
 set_tiles=function(t,correct,remove)assert(not remove and #t==1 and t[1].position==water.position);water.name=t[1].name end,
 get_tile=function()return water end}
paid=0
inv={remove=function(q)assert(q.name=="landfill" and q.quality=="normal" and q.count==1)
 if empty then return 0 end;paid=paid+1;return 1 end}
""")

        def run():
            return lua.execute(_one_line(BUILD))

        for k, v in (("pump", "1"), ("occupied", "1"), ("wet", "{water,water}"), ("empty", "true")):
            lua.execute(f"{k}={v}")
            self.assertFalse(run().ok)
            lua.execute(f"{k}=nil")
        self.assertEqual(lua.eval("paid"), 0)
        self.assertTrue(run().ok)
        self.assertFalse(run().ok)
        self.assertEqual(lua.eval("paid"), 1)
