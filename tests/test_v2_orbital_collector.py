"""Exercise actual one-line ghost requests against a simulated hub inventory."""

import unittest

from factorio_agent.core.deterministic_collector import BUILD, BUILD_SOLAR, OBSERVE, OBSERVE_SOLAR
from test_v2_rocket_stages import LuaRuntime, _one_line

SETUP = """
local tiles={}
local stock={inserter=1,crusher=1,["asteroid-collector"]=1,["space-platform-foundation"]=27,["solar-panel"]=1}
local function key(pos) return pos.x..","..pos.y end
local s={}
function s.get_tile(pos)
 local placed=tiles[key(pos)] or (math.abs(pos.x)<5 and math.abs(pos.y)<5)
 return {name=placed and "space-platform-foundation" or "empty-space"}
end
function s.count_entities_filtered(q)
 if q.area and panel and q.area[1][1]>4 then return 1 end
 if q.area and collector and q.area[1][2]<-4 then return 1 end
 return ghost and 1 or 0
end
function s.can_place_entity(q) return true end
function s.find_entity(name,pos)
 if name=="inserter" then return arm end
 if name=="crusher" then return machine end
 if name=="solar-panel" then return panel end
 return collector
end
function s.create_entity(q)
 assert(q.name=="tile-ghost" or q.name=="entity-ghost")
 assert(not ghost)
 ghost=q
 return q
end
function finish()
 local q=ghost
 stock[q.inner_name]=stock[q.inner_name]-1
 if q.name=="tile-ghost" then tiles[key(q.position)]=true
 elseif q.inner_name=="inserter" then
  arm={valid=true,unit_number=22,direction=q.direction,force=f,energy=10,
    pickup_position={x=0.5,y=-5.5},drop_position={x=0.5,y=-3.5}}
 elseif q.inner_name=="crusher" then machine={valid=true,unit_number=21,direction=q.direction,force=f,energy=0}
 elseif q.inner_name=="solar-panel" then panel={valid=true,unit_number=20,direction=q.direction,force=f}
 else collector={valid=true,unit_number=19,direction=q.direction,force=f,energy=0} end
 ghost=nil
end
function success(t) t.ok=true;return t end
function failure(r) return {ok=false,reason=r} end
game={tick=120}
f={rockets_launched=2,technologies={["space-science-pack"]={researched=false}}}
local h={force=f,surface=s,valid=true,position={x=0,y=0},bounding_box={left_top={x=-3.9,y=-3.9},right_bottom={x=3.9,y=3.9}}}
function h.get_inventory(i) return {get_item_count=function(q) return stock[q.name] or 0 end} end
d={first_rocket_launch={platform={valid=true,index=4,hub=h}},
 orbital_delivery={ordered=true,baseline=1,platform_index=4}}
defines={inventory={hub_main=1}}
function receive()stock["oxide-asteroid-chunk"]=1 end
function change(n) stock["space-platform-foundation"]=n end
function cover(x,y) tiles[key({x=x,y=y})]=true end
"""


@unittest.skipUnless(LuaRuntime, "optional Lua runtime")
class PlatformTests(unittest.TestCase):
    def setUp(self):
        self.lua = LuaRuntime()
        self.lua.execute(SETUP)

    def view(self):
        return self.lua.execute(_one_line(OBSERVE))

    def order(self):
        self.lua.globals().x = self.view().site
        return self.lua.execute(_one_line(BUILD))

    def test_ghosts_are_paid_by_the_hub_and_require_a_native_trigger(self):
        self.assertEqual(self.view().site.position.y, -6.5)
        for _ in range(6):
            self.assertEqual(self.order().reason, "platform_foundation_ordered")
            self.assertEqual(self.view().reason, "platform_foundation_pending")
            self.lua.execute("finish()")
        self.assertEqual(self.order().reason, "platform_collector_ordered")
        self.assertEqual(self.view().status, "waiting")
        self.lua.execute("finish()")
        self.assertEqual(self.view().reason, "platform_collector_trigger_pending")
        self.lua.execute('f.technologies["space-science-pack"].researched=true')
        self.assertEqual(self.view().status, "succeeded")
        self.assertEqual(self.view().foundation_used, 6)
        self.lua.execute("change(27)")
        self.assertEqual(self.view().reason, "platform_payment_unproven")

    def test_solar_uses_six_remaining_edge_tiles_and_proves_collector_energy(self):
        def solar():
            return self.lua.execute(_one_line(OBSERVE_SOLAR))

        self.assertEqual(solar().reason, "platform_collector_missing")
        for _ in range(7):
            self.order()
            self.lua.execute("finish()")
        self.lua.execute('f.technologies["space-science-pack"].researched=true')
        self.assertEqual(solar().site.position.x, 5.5)
        for index in range(7):
            self.lua.globals().x = solar().site
            result = self.lua.execute(_one_line(BUILD_SOLAR))
            self.assertEqual(result.reason, "platform_foundation_ordered" if index < 6 else "platform_panel_ordered")
            self.lua.execute("finish()")
        self.assertEqual(solar().reason, "collector_power_pending")
        self.lua.execute("collector.energy=250")
        self.assertEqual(solar().collector_energy, 250)
        self.assertEqual(solar().foundation_used, 6)
        self.assertEqual(self.view().status, "succeeded")

    def test_crusher_requires_paid_foundation_hub_gap_and_native_power(self):
        from factorio_agent.core.deterministic_collector import OBSERVE_CRUSHER, BUILD_CRUSHER

        def survey():
            return self.lua.execute(_one_line(OBSERVE_CRUSHER))

        self.assertEqual(survey().reason, "platform_collector_missing")
        self.lua.execute("change(28)")
        for _ in range(7):
            self.order()
            self.lua.execute("finish()")
        self.lua.execute('f.technologies["space-science-pack"].researched=true;collector.energy=250')
        self.assertEqual(survey().reason, "platform_panel_missing")
        for _ in range(7):
            self.lua.globals().x = self.lua.execute(_one_line(OBSERVE_SOLAR)).site
            self.lua.execute(_one_line(BUILD_SOLAR))
            self.lua.execute("finish()")
        self.assertEqual(survey().site.position.x, -6)
        for i in range(7):
            self.lua.globals().x = survey().site
            result = self.lua.execute(_one_line(BUILD_CRUSHER))
            self.assertEqual(result.reason, "platform_foundation_ordered" if i < 6 else "platform_crusher_ordered")
            self.lua.execute("finish()")
        self.assertEqual(survey().reason, "crusher_power_pending")
        self.lua.execute("machine.energy=120")
        self.assertEqual(survey().crusher_energy, 120)
        self.assertEqual(survey().foundation_used, 6)
        self.lua.execute("change(28)")
        self.assertEqual(survey().reason, "platform_payment_unproven")

    def test_unload_requires_paid_inserter_bound_targets_and_new_hub_chunk(self):
        from factorio_agent.core.deterministic_collection import OBSERVE, BUILD

        for _ in range(7):
            self.order()
            self.lua.execute("finish()")
        self.lua.execute("""
        collector.energy=100
        collector.bounding_box={left_top={x=-0.9,y=-7.9},right_bottom={x=1.9,y=-5.1}}
        """)

        def survey():
            return self.lua.execute(_one_line(OBSERVE))

        self.lua.globals().x = survey().site
        self.assertEqual(self.lua.globals().x.position.y, -4.5)
        self.assertEqual(self.lua.execute(_one_line(BUILD)).reason, "orbital_transfer_ordered")
        self.assertEqual(self.lua.execute(_one_line(BUILD)).reason, "orbital_transfer_pending")
        self.lua.execute("finish()")
        self.assertEqual(survey().reason, "orbital_chunk_pending")
        self.lua.execute("receive()")
        self.assertEqual(survey().received, 1)
        self.lua.execute("arm.drop_position.y=-6")
        self.assertFalse(survey().ok)
        self.lua.execute("collector.unit_number=999")
        self.assertEqual(survey().reason, "orbital_transfer_binding_changed")

    def test_prefers_existing_tiles_and_refuses_unsupported_orders(self):
        self.lua.execute("change(0)")
        self.assertEqual(self.view().reason, "platform_materials_missing")
        self.lua.execute("cover(5.5,-0.5);cover(5.5,0.5);cover(5.5,1.5);cover(6.5,-0.5);cover(6.5,0.5);cover(6.5,1.5)")
        self.assertEqual(self.view().site.direction, 4)
        self.lua.globals().x = self.view().site
        self.lua.execute("x.platform_index=2")
        self.assertEqual(self.lua.execute(_one_line(BUILD)).reason, "platform_site_changed")
        self.assertIsNone(self.lua.globals().ghost)
        self.lua.execute("cover(7.5,0.5)")
        self.assertEqual(self.view().reason, "platform_materials_missing")
