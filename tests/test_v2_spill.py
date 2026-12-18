from types import SimpleNamespace
import unittest

from factorio_agent.core.deterministic_spill import PICKUP
from factorio_agent.power_layout import V2FactoryBuilder
from test_v2_rocket_stages import LuaRuntime, _one_line


class Spill(unittest.TestCase):
    def test_single_stack_and_paid_machine_required(self):
        builder = V2FactoryBuilder.__new__(V2FactoryBuilder)
        row = dict(name="item-on-ground", item="transport-belt", position=dict(x=3, y=4), count=1, quality="normal")
        builder.game = SimpleNamespace(backend="assisted", query=lambda body: dict(ok=True, world_id="w", ground=[row]))
        m = dict(name="assembling-machine-1", position=dict(x=3, y=5))
        obs = dict(world_id="w", inventory={})

        def choose():
            return builder._recover_resource_cell_obstruction(obs, {}, m)

        self.assertEqual(choose()["type"], "take")
        obs["inventory"][m["name"]] = 1
        self.assertEqual(choose()["pickup_spill"], row)
        row["quality"] = "rare"
        self.assertEqual(choose()["type"], "take")

    @unittest.skipUnless(LuaRuntime, "Lua runtime required")
    def test_preserve_stack_until_pickup_and_stop_on_changed_site(self):
        lua = LuaRuntime()
        lua.execute("""
function failure(reason)return {ok=false,reason=reason}end
function success(q)q.ok=true;return q end
proto={type="assembling-machine",collision_box={left_top={x=-1,y=-1},right_bottom={x=1,y=1}}}
item="assembling-machine-1"
x={name=item,position={x=0,y=0},pickup_spill={name="item-on-ground",position={x=0,y=0},item="transport-belt",count=2,quality="normal"}}
row={type="item-entity",position=x.position,stack={quality={name="normal"},prototype={type="item"},name="transport-belt",valid_for_read=true,count=2}}
function row.destroy()removed=true end
rows={row}
s={find_entities_filtered=function(q)return rows end}
inv={get_insertable_count=function()return 10 end,insert=function(stack)return capacity end}
""")

        def act():
            return lua.execute(_one_line(PICKUP + "return success{status='build'}"))

        lua.execute("rows[2]={type='resource'}")
        self.assertFalse(act().ok)
        lua.execute("rows[2]=nil;capacity=1")
        self.assertEqual(act().status, "waiting")
        self.assertEqual(lua.eval("row.stack.count"), 1)
        self.assertFalse(act().ok)
        lua.execute("x.pickup_spill.count=1")
        self.assertEqual(act().status, "build")
        self.assertTrue(lua.eval("removed"))
