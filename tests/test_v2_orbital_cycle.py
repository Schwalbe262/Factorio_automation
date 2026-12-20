import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from factorio_agent import orbital_cycle as cycle

try:
    from lupa import LuaRuntime
except ImportError:
    LuaRuntime = None


@unittest.skipUnless(LuaRuntime, "requires Lua")
class OrbitalCycleTests(unittest.TestCase):
    def setUp(self):
        self.lua = LuaRuntime()
        self.lua.execute("""
function success(t)t.ok=true return t end
function failure(r)return {ok=false,reason=r} end
defines={inventory={hub_main=1,asteroid_collector_output=2,crafter_input=3,crafter_output=4,rocket_silo_rocket=5},
 rocket_silo_status={rocket_ready=1},cargo_destination={station=1}}
f={rockets_launched=4,technologies={["productivity-module-2"]={researched=true}},
 recipes={["oxide-asteroid-crushing"]={enabled=true},["carbonic-asteroid-crushing"]={enabled=true}}}
items={ice=23,carbon=178}
store={count_empty_stacks=function()return 30 end,get_item_count=function(v)return items[v.name] or 0 end}
raw={count_empty_stacks=function()return 0 end,get_item_count=function(n)return n=="carbonic-asteroid-chunk" and 19 or 0 end}
collector={unit_number=4,force=f,get_inventory=function()return raw end,
 get_filter=function()return gather end,set_filter=function(i,v)gather={name=v} end}
arm={direction=0,force=f,use_filters=true,inserter_filter_mode="whitelist",
 get_filter=function()if pick then return {name=pick} end end,set_filter=function(i,v)pick=v end}
feed={direction=4,force=f,held_stack={valid_for_read=false}}
machine={force=f,unit_number=2,products_finished=100,get_recipe=function()return {name="space-science-pack"}end}
recipe="carbonic-asteroid-crushing"
mill={force=f,unit_number=3,position={x=-6,y=0.5},crafting_progress=0,get_recipe=function()return {name=recipe}end,
 set_recipe=function(v)recipe=v end,get_inventory=function()return {is_empty=function()return true end}end}
surface={find_entity=function(n,q)
 if n=="inserter" then return q.x==0 and arm or feed end
 return ({crusher=mill,["asteroid-collector"]=collector,assembler=machine})[n] end}
hub={force=f,unit_number=1,valid=true,position={x=0},surface=surface,get_inventory=function()return store end}
d={first_rocket_launch={ordered=true,platform={valid=true,index=1,hub=hub},baseline=0,silo_unit_number=9},
 orbital_science={unit=2,hub=1,platform=1,orders={{name="assembler"}}},
 orbital_crushing={unit=3,platform=1,recipe=recipe},orbital_collection={site={position={x=0},
 direction=0,platform_index=1,collector_unit=4}},orbital_collector={site={}},orbital_crusher={site={}},
 orbital_resupply={ordered=true,baseline=3,platform_index=1}}
inv={get_item_count=function()return 100 end,remove=function(v)return v.count end}
cargo={valid=true,get_contents=function()return {} end,insert=function(v)return v.count end,get_item_count=function()return 100 end}
function target()return {unit_number=9,force=f,rocket_silo_status=1,get_inventory=function()return cargo end,
 launch_rocket=function()return true end}end
""")
        self.lua.execute("""
hub.position.y=0
collector.position={x=0.5,y=-6.5}
surface.count_entities_filtered=function()return 0 end
surface.get_tile=function()return {name="space-platform-foundation"}end
surface.can_place_entity=function()return true end
items["space-platform-foundation"]=7
""")

    def survey(self):
        self.lua.globals().x = self.lua.execute(cycle.SURVEY)
        return self.lua.globals().x

    def test_orbital_smelter_uses_equipment_only_and_requires_original_devices(self):
        from factorio_agent import orbital_smelting as iron

        self.assertNotIn("iron-plate", iron.KIT)
        self.assertIn("electric-furnace", iron.KIT)
        for body in (iron.SURVEY, iron.SEND, iron.BUILD):
            self.lua.compile(body)
        self.assertFalse(self.lua.execute(iron.SURVEY).ok)
        self.lua.execute("""
items["space-platform-foundation"]=2
d.orbital_controls={wired=20,orders={{x=2.5,y=-5},{x=3.5,y=-5},{x=-4.5,y=-5},{x=-5.5,y=-5}},units={10,11,12,13}}
local old=surface.find_entity
surface.find_entity=function(n,p)
 if n=="decider-combinator" then
  for i,q in ipairs(d.orbital_controls.orders)do if q.x==p.x then return {force=f,unit_number=i+9}end end
 end
 return old(n,p)
end
""")
        offer = self.lua.execute(iron.SURVEY)
        self.assertEqual(offer.status, "cargo")
        self.assertTrue(offer.smelting)
        self.lua.globals().x = offer
        self.assertEqual(self.lua.execute(iron.SEND).item, "electric-furnace")
        self.lua.execute("d.orbital_controls.units[3]=42")
        self.assertFalse(self.lua.execute(iron.SURVEY).ok)

    def test_no_external_filter_changes_and_no_second_kit(self):
        self.assertEqual(self.survey().status, "cargo")
        self.lua.execute("d.orbital_controls={wired=1}")
        for ice in (0, 20, 180):
            self.lua.globals()["items"].ice = ice
            self.assertEqual(self.survey().status, "succeeded")
            self.assertIsNone(self.lua.globals().gather)
            self.assertIsNone(self.lua.globals().pick)
        self.assertFalse(self.lua.execute(cycle.SEND).ok)

    def test_paid_kit_before_first_order(self):
        self.survey()
        self.assertEqual(self.lua.execute(cycle.SEND).item, "decider-combinator")
        self.assertTrue(self.survey().loaded["decider-combinator"])
        self.lua.execute("cargo.get_item_count=function(v)return v.name=='decider-combinator' and 4 or 100 end")
        self.assertEqual(self.lua.execute(cycle.SEND).item, "iron-plate")
        self.assertEqual(self.lua.execute(cycle.SEND).reason, "orbital_launch_ordered")
        self.assertFalse(self.survey().ok)
        self.lua.execute("f.rockets_launched=5")
        self.assertFalse(self.survey().ok)
        self.lua.execute('items["decider-combinator"]=4')
        self.assertEqual(self.survey().slot, 1)
        self.lua.execute("x.slot=2")
        self.assertFalse(self.lua.execute(cycle.BUILD).ok)
        self.lua.execute("collector.unit_number=99")
        self.assertFalse(self.survey().ok)

    def test_kit_supplies_and_stop_after_installation(self):
        ex = SimpleNamespace(game=Mock(), _rocket_silo=Mock(), _rocket_launch=Mock())
        ex._rocket_silo.return_value.silo.return_value = (
            dict(unit_number=9, rocket_silo_status="rocket_ready", position={}),
            None,
        )
        launch = dict(
            status="succeeded",
            ordered=True,
            platform_hub_valid=True,
            baseline=0,
            rockets_launched=4,
            platform_index=1,
            silo_unit_number=9,
        )
        obs = dict(tick=1, launch=launch, inventory={})
        ex.game.query.return_value = dict(dict(self.survey()), loaded={})
        _, offer = cycle.control(ex, obs)
        ex._rocket_launch.return_value.supply.next.return_value = dict(type="craft", item="decider-combinator")
        self.assertEqual(cycle.freight(ex, obs, offer)["type"], "craft")
        obs["inventory"]["decider-combinator"] = 4
        self.assertEqual(cycle.freight(ex, obs, offer)["type"], "orbital_controls_kit")
        ex.game.query.return_value = dict(ok=True, status="succeeded", platform_index=1)
        self.assertEqual(cycle.control(ex, obs), (None, None))
        self.assertGreater(ex.next_orbital_turn, obs["tick"] + 300)

    def test_installed_wires_set_recipe_and_chunk_limits_once(self):
        self.lua.execute("""
defines.wire_connector_id={circuit_red=1,circuit_green=2,combinator_input_red=1,combinator_output_green=4}
defines.wire_origin={player=1}
local function wire(e)
 e.cb={}
 e.get_or_create_control_behavior=function()return e.cb end
 e.get_wire_connector=function()return {connections={},can_wire_reach=function()return true end,connect_to=function()return true end}end
 return e
end
wire(hub) wire(mill) wire(collector)
d.orbital_controls_kit={platform_index=1,ordered=true,baseline=3}
d.orbital_controls={hub=1,platform=1,paid={4,3,2,1},floor=7,tiles={},orders={},units={}}
devices={}
for i=1,4 do
 devices[i]=wire({unit_number=i+10,force=f,direction=0})
 d.orbital_controls.orders[i]={x=i,y=0}
end
local old=surface.find_entity
surface.find_entity=function(n,p)
 if n=="decider-combinator"then return devices[p.x]end
 return old(n,p)
end
game={tick=20}
""")
        self.assertEqual(self.survey().slot, 0)
        self.assertTrue(self.lua.execute(cycle.BUILD).ok)
        self.assertEqual(self.survey().status, "succeeded")
        self.assertTrue(self.lua.globals().mill.cb.circuit_set_recipe)
        self.assertTrue(self.lua.globals().collector.cb.set_filter)
        self.assertTrue(self.lua.globals().hub.cb.read_contents)
        for i, stem in enumerate(["oxide", "carbonic"]):
            filters = self.lua.globals().devices[i + 1].cb.parameters
            mill = self.lua.globals().devices[i + 3].cb.parameters
            self.assertEqual(filters.outputs[1].signal.name, stem + "-asteroid-chunk")
            self.assertEqual(filters.conditions[2].constant, 4)
            self.assertEqual(mill.outputs[1].signal.name, stem + "-asteroid-crushing")
            self.assertEqual(mill.conditions[2].comparator, ["≤", "<"][i])
