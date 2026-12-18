import unittest

from factorio_agent.core.deterministic_crushing import OBSERVE, BUILD
from test_v2_rocket_stages import LuaRuntime, _one_line


SETUP = """
game={tick=500}
function success(q)q.ok=true;return q end
function failure(reason)return {ok=false,reason=reason}end
defines={inventory={hub_main=1,crafter_input=2,crafter_output=3}}
f={rockets_launched=3,recipes={["oxide-asteroid-crushing"]={enabled=true},["carbonic-asteroid-crushing"]={enabled=true}}}
stock={inserter=6,["oxide-asteroid-chunk"]=1,["carbonic-asteroid-chunk"]=2}
local s={}
local h={valid=true,position={x=0,y=0},surface=s,force=f,bounding_box={left_top={x=-3.9,y=-3.9},right_bottom={x=3.9,y=3.9}}}
function h.get_inventory(i)return {get_item_count=function(q)return stock[q.name] or 0 end,
 count_empty_stacks=function()return free or 1 end,
 remove=function(q)stock[q.name]=stock[q.name]-q.count;return q.count end} end
m={valid=true,unit_number=17,direction=0,position={x=side*6,y=0.5},products_finished=0,force=f,crafting_progress=0,
 bounding_box={left_top={x=side*6-0.7,y=-0.7},right_bottom={x=side*6+0.7,y=1.7}}}
function m.get_recipe()return recipe end
function m.set_recipe(name)recipe={name=name} end
function m.get_inventory(i)return {is_empty=function()return not busy end} end
d={first_rocket_launch={platform={valid=true,index=4,hub=h}},orbital_workshop={ordered=true,baseline=2,platform_index=4},
 orbital_crusher={ordered=true,site={platform_index=4,direction=0,position=m.position}}}
arms={}
function s.find_entity(name,pos)if name=="crusher" then return m end;return arms[pos.y] end
function s.count_entities_filtered(q)return 0 end
function s.can_place_entity(q)return true end
function s.create_entity(q)assert(q.name=="entity-ghost" and not ghost);ghost=q;return q end
function finish()
 local pos=ghost.position
 local dx=ghost.direction==4 and 1 or -1
 arms[pos.y]={valid=true,force=f,energy=10,direction=ghost.direction,held_stack={valid_for_read=false},
 pickup_position={x=pos.x+dx,y=pos.y},drop_position={x=pos.x-dx,y=pos.y}}
 stock.inserter=stock.inserter-1
 ghost=nil
end
"""


@unittest.skipUnless(LuaRuntime, "Lua runtime required")
class Crushing(unittest.TestCase):
    def test_both_sides_wait_for_paid_arms_drain_and_actual_output(self):
        for side in (-1, 1):
            lua = LuaRuntime()
            lua.globals().side = side
            lua.execute(SETUP)

            def view(lua=lua):
                return lua.execute(_one_line(OBSERVE))

            def act(lua=lua):
                return lua.execute(_one_line(BUILD))

            for slot in (1, 2):
                lua.globals().x = view().site
                self.assertEqual(lua.globals().x.slot, slot)
                self.assertEqual(act().reason, "crushing_arm_ordered")
                self.assertEqual(act().reason, "crushing_arm_pending")
                lua.execute("finish()")
            lua.globals().x = view().site
            lua.execute("x.unit=33")
            self.assertEqual(act().reason, "crushing_site_changed")
            lua.globals().x = view().site
            self.assertEqual(act().reason, "crushing_recipe_set")
            self.assertEqual(lua.globals().recipe.name, "oxide-asteroid-crushing")
            lua.execute('free=0;stock["metallic-asteroid-chunk"]=17')
            lua.globals().x = view().site
            lua.execute("free=1")
            self.assertEqual(act().reason, "crushing_products_pending")
            lua.execute("free=0")
            self.assertEqual(act().reason, "crushing_surplus_jettisoned")
            self.assertEqual(lua.eval('stock["metallic-asteroid-chunk"]'), 12)
            lua.execute('stock["metallic-asteroid-chunk"]=30')
            self.assertEqual(view().reason, "crushing_products_pending")
            lua.execute("stock.ice=2;busy=true")
            self.assertEqual(view().reason, "crushing_drain_previous_recipe")
            lua.execute("busy=false")
            lua.globals().x = view().site
            self.assertEqual(act().reason, "crushing_recipe_set")
            self.assertEqual(lua.globals().recipe.name, "carbonic-asteroid-crushing")
            lua.execute("stock.carbon=3")
            self.assertEqual(view().status, "waiting")
            lua.execute("m.products_finished=1")
            self.assertEqual(view().status, "succeeded")
            lua.execute("m.unit_number=34")
            self.assertFalse(view().ok)
