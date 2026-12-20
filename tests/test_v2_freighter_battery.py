import unittest

try:
    from lupa import LuaRuntime
except ImportError:
    LuaRuntime = None

from factorio_agent.freighter_battery import SURVEY, BUILD


@unittest.skipUnless(LuaRuntime, "optional Lua runtime")
class BatteryTests(unittest.TestCase):
    def setUp(self):
        self.lua = LuaRuntime(unpack_returned_tuples=True)
        self.lua.execute("""
function success(q)q.ok=true;return q end
function failure(r)return {ok=false,reason=r}end
defines={inventory={hub_main=1,turret_ammo=2}}
f={rockets_launched=3}
stock={["space-platform-foundation"]=25,["gun-turret"]=4,["fast-inserter"]=4,["solar-panel"]=1,["piercing-rounds-magazine"]=16}
trip={ordered=true,baseline=2,hub=101,platform_index=2,before={},loaded={}}
for n in pairs(stock) do trip.before[n]=0;trip.loaded[n]=true end
h={valid=true,unit_number=101,position={x=10,y=12},force=f}
s={}
p={index=2,valid=true,space_location={name="nauvis"},hub=h,surface=s}
d={world_id="w",first_rocket_launch={platform={index=1,valid=true}},vulcanus_freighter={ordered=true,baseline=1,platform=p},freighter_guard_kit=trip}
function h.get_inventory()return {valid=true,get_item_count=function(q)return stock[q.name]end}end
tiles={};entities={};count=0;armed=false
function key(pos)return pos.x..":"..pos.y end
function s.get_tile(pos)return {name=tiles[key(pos)] or "empty-space"}end
function s.find_entity(name,pos)return entities[key(pos)]end
function s.can_place_entity(q)return true end
function s.create_entity(q)
 if pending then error("duplicate ghost")end
 pending=q
 return true
end
function finish()
 local q=pending
 count=count+1
 stock[q.inner_name]=stock[q.inner_name]-1
 if q.name=="tile-ghost" then
  tiles[key(q.position)]=q.inner_name
 else
  local e={force=f,direction=q.direction,energy=100,unit_number=count}
  function e.get_inventory()return {get_item_count=function()return armed and 4 or 0 end}end
  entities[key(q.position)]=e
  if q.inner_name=="gun-turret"then gun=e end
  if q.inner_name=="fast-inserter" then arm=e;e.pickup_target=h;e.drop_target=gun end
 end
 pending=nil
end
""")

    def issue(self, q):
        self.lua.globals().x = q
        q.world_id = "w"
        return self.lua.execute(BUILD)

    def test_paid_ghost_sequence_requires_all_four_armed(self):
        for i in range(1, 35):
            q = self.lua.execute(SURVEY)
            self.assertEqual(q.slot, i, q.reason)
            self.assertTrue(self.issue(q).ok)
            self.assertEqual(self.lua.execute(SURVEY).reason, "battery_ghost_pending")
            self.assertFalse(self.issue(q).ok)
            self.lua.execute("finish()")
        self.assertEqual(self.lua.execute(SURVEY).reason, "battery_loading")
        self.lua.execute("armed=true")
        self.assertTrue(self.issue(self.lua.execute(SURVEY)).ok)
        result = self.lua.execute(SURVEY)
        self.assertEqual(result.status, "succeeded")
        self.assertEqual(len(result.ammo), 4)
        self.lua.execute('stock["space-platform-foundation"]=200;arm.drop_target=h')
        self.assertEqual(self.lua.execute(SURVEY).reason, "battery_arm_misaligned")
        self.lua.execute("arm.drop_target=gun")
        self.assertEqual(self.lua.execute(SURVEY).status, "succeeded")
        self.lua.execute("gun.unit_number=800")
        self.assertEqual(self.lua.execute(SURVEY).reason, "battery_device_changed")

    def test_reject_short_shipment_and_foreign_order(self):
        q = self.lua.execute(SURVEY)
        q.platform = 99
        self.assertFalse(self.issue(q).ok)
        self.lua.execute('stock["gun-turret"]=3')
        self.assertEqual(self.lua.execute(SURVEY).reason, "battery_needs_delivery")
