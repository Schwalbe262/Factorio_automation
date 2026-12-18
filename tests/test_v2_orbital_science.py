import unittest

from factorio_agent.core.deterministic_space_science import BUILD, OBSERVE
from test_v2_rocket_stages import LuaRuntime, _one_line

SETUP = """
function success(q)q.ok=true;return q end
function failure(reason)return {ok=false,reason=reason}end
game={tick=200}
defines={inventory={hub_main=1}}
local pack="space-science-pack"
local tile="space-platform-foundation"
stock={[tile]=46,inserter=4,["solar-panel"]=5,["assembling-machine-2"]=1,[pack]=4}
local entities,tiles={},{}
local function key(p)return p.x..":"..p.y end
local s={}
f={rockets_launched=3,recipes={[pack]={enabled=true}}}
local h={valid=true,surface=s,force=f,unit_number=11,position={x=0,y=0},bounding_box={left_top={x=-3.9,y=-3.9},right_bottom={x=3.9,y=3.9}}}
function h.get_inventory()return {get_item_count=function(q)return stock[q.name] or 0 end}end
function s.get_tile(p)return {name=(tiles[key(p)] or math.abs(p.x)<5 and math.abs(p.y)<5) and tile or "empty-space"}end
function s.count_entities_filtered(q)return math.abs(q.position.x)<4 and math.abs(q.position.y)<4 and 1 or 0 end
function s.can_place_entity(q)return true end
function s.find_entity(n,p)return entities[key(p)]end
function s.create_entity(q)assert(not ghost);ghost=q;return q end
d={first_rocket_launch={platform={valid=true,index=2,hub=h}},orbital_workshop={ordered=true,platform_index=2,baseline=2},orbital_crushing={platform=2}}
function finish()
 local q=ghost
 ghost=nil
 local n=q.inner_name
 stock[n]=stock[n]-1
 assert(stock[n]>=0)
 local p=q.position
 if n==tile then tiles[key(p)]=true;return end
 local e={name=n,valid=true,force=f,position=p,direction=q.direction,unit_number=27,energy=90,products_finished=0}
 entities[key(p)]=e
 if n=="assembling-machine-2" then
  machine=e
  e.bounding_box={left_top={x=p.x-1.4,y=p.y-1.4},right_bottom={x=p.x+1.4,y=p.y+1.4}}
  function e.get_recipe()return recipe end
  function e.set_recipe(name)recipe={name=name}end
 elseif n=="inserter" then
  local dy=e.direction==0 and -1 or 1
  e.pickup_position={x=p.x,y=p.y+dy}
  e.drop_position={x=p.x,y=p.y-dy}
 end
end
"""


@unittest.skipUnless(LuaRuntime, "Lua runtime required")
class OrbitalScience(unittest.TestCase):
    def test_paid_ghost_sequence_and_two_independent_production_checks(self):
        lua = LuaRuntime()
        lua.execute(SETUP)

        def survey():
            return lua.execute(_one_line(OBSERVE))

        def act():
            return lua.execute(_one_line(BUILD))

        lua.globals().x = survey().site
        lua.execute("x.hub=42")
        self.assertEqual(act().reason, "space_science_site_changed")
        for _ in range(60):
            q = survey()
            self.assertEqual(q.status, "ready", q.reason)
            lua.globals().x = q.site
            if q.site.slot == 0:
                self.assertEqual(act().reason, "space_science_started")
                break
            self.assertEqual(act().reason, "science_construction_ordered")
            self.assertEqual(act().status, "waiting")
            lua.execute("finish()")
        else:
            self.fail("assembler never configured")
        self.assertEqual(lua.eval("stock.inserter"), 2)
        self.assertEqual(survey().status, "waiting")
        lua.execute("machine.products_finished=1")
        self.assertEqual(survey().status, "waiting")
        lua.execute('stock["space-science-pack"]=9')
        self.assertEqual(survey().received, 5)
        lua.execute("machine.unit_number=999")
        self.assertFalse(survey().ok)
