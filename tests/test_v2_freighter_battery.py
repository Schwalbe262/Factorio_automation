import unittest

try:
    from lupa import LuaRuntime
except ImportError:
    LuaRuntime = None

from factorio_agent.freighter_battery import SURVEY, BUILD


class DriveTurnTests(unittest.TestCase):
    def test_weapon_research_leaves_paid_shipyard_turns(self):
        from factorio_agent.executors import StarterExecutors

        ex = StarterExecutors.__new__(StarterExecutors)
        jobs = dict(
            lab=dict(capability="freighter_weapons", actions=2), ship=dict(capability="freighter_route", actions=1)
        )
        self.assertEqual(ex.research_turn({}, jobs, list(jobs)), "ship")
        jobs["ship"]["actions"] += 1
        self.assertEqual(ex.research_turn({}, jobs, ["ship", "lab"]), "lab")
        jobs["ship"]["pending_action"] = {}
        self.assertIsNone(ex.research_turn({}, jobs, list(jobs)))
        del jobs["ship"]["pending_action"]
        jobs["sweep"] = dict(capability="nest_sweep")
        self.assertIsNone(ex.research_turn({}, jobs, list(jobs)))

    def test_only_landed_deck_steps_precede_a_site_search(self):
        from unittest.mock import Mock
        from factorio_agent.executors import StarterExecutors

        ex = StarterExecutors.__new__(StarterExecutors)
        ex.game = Mock()
        jobs = dict(steam=dict(capability="steam_expansion"), drive=dict(capability="freighter_drive"))
        for status, expected in (("ready", "drive"), ("waiting", None), ("cargo", None), ("succeeded", "drive")):
            ex.game.query.return_value = dict(ok=True, status=status)
            self.assertEqual(ex.research_turn({}, jobs, list(jobs)), expected)
        jobs["drive"]["capability"] = "freighter_intake"
        self.assertEqual(ex.research_turn({}, jobs, list(jobs)), "drive")
        jobs["guard"] = dict(capability="nest_sweep")
        self.assertIsNone(ex.research_turn({}, jobs, list(jobs)))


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
function h.get_inventory()return {valid=true,get_item_count=function(q)return stock[q.name] or 0 end}end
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

    def test_thruster_shipment_pays_for_cargo_and_checks_both_arrivals(self):
        from factorio_agent.freighter_thruster import SEND, SURVEY as inspect

        for _ in range(34):
            self.assertTrue(self.issue(self.lua.execute(SURVEY)).ok)
            self.lua.execute("finish()")
        self.lua.execute("armed=true")
        self.assertTrue(self.issue(self.lua.execute(SURVEY)).ok)
        self.lua.execute("""
ammo="piercing-rounds-magazine"
stock.thruster=0
stock[ammo]=0
d.vulcanus_freighter.silo_unit_number=4
defines.inventory.rocket_silo_rocket=3
defines.rocket_silo_status={rocket_ready=5}
defines.cargo_destination={station=1}
prototypes={item={[ammo]={magazine_size=10}}}
silo={unit_number=4,force=f,rocket_silo_status=5}
function target()return silo end
items={};held={thruster=1,[ammo]=50}
cargo={valid=true}
function cargo.get_contents()
 local a={}
 for n,v in pairs(items)do a[#a+1]={name=n,count=v,quality="normal"} end
 return a
end
function cargo.get_item_count(q)return items[q.name] or 0 end
function cargo.insert(q)items[q.name]=q.count;return q.count end
function silo.get_inventory()return cargo end
function silo.launch_rocket(q)assert(q.station==h);return true end
inv={{valid_for_read=true,name=ammo,count=50,quality={name="normal"},ammo=9}}
function inv.get_item_count(q)return held[q.name]end
function inv.remove(q)held[q.name]=held[q.name]-q.count;return q.count end
x={world_id="w",hub=101,launches=3,platform_index=2}
""")
        self.assertEqual(self.lua.execute(SEND).item, "thruster")
        self.assertEqual(self.lua.execute(SEND).reason, "thruster_partial_magazine")
        self.lua.execute("inv[1].ammo=10;inv[1].count=49")
        self.assertEqual(self.lua.execute(SEND).reason, "thruster_reserve_changed")
        self.lua.execute("inv[1].count=50")
        self.assertEqual(self.lua.execute(SEND).item, "piercing-rounds-magazine")
        self.assertEqual(self.lua.eval("held[ammo]"), 10)
        self.assertEqual(self.lua.execute(SEND).reason, "orbital_launch_ordered")
        self.assertFalse(self.lua.execute(SEND).ok)
        self.lua.execute("f.rockets_launched=4; stock.thruster=1; stock[ammo]=39")
        self.assertEqual(self.lua.execute(inspect).status, "in_transit")
        self.lua.execute("stock[ammo]=40")
        self.assertEqual(self.lua.execute(inspect).status, "succeeded")
        from factorio_agent.freighter_drive import ACT, SURVEY as deck

        self.lua.execute('items={};held["space-platform-foundation"]=50;x.launches=4')
        self.assertEqual(self.lua.execute(ACT).item, "space-platform-foundation")
        self.assertEqual(self.lua.execute(ACT).reason, "orbital_launch_ordered")
        self.lua.execute('f.rockets_launched=5;stock["space-platform-foundation"]=49')
        self.assertEqual(self.lua.execute(deck).reason, "drive_deck_in_transit")
        self.lua.execute('stock["space-platform-foundation"]=50')
        self.lua.execute("""
queued={}
function s.create_entity(q)
 if #queued==3 then return nil end
 queued[#queued+1]=q
 return true
end
function complete_batch()
 while #queued>0 do pending=table.remove(queued);finish()end
end
""")
        for i in (1, 4, 21):
            if i == 21:
                self.lua.execute("function s.can_place_entity()return false end")
                self.assertEqual(self.lua.execute(deck).reason, "drive_footprint_changed")
                self.lua.execute("function s.can_place_entity()return true end")
            q = self.lua.execute(deck)
            self.assertEqual(q.slot, i, q.reason)
            q.world_id = "w"
            self.lua.globals().x = q
            self.assertTrue(self.lua.execute(ACT).ok)
            self.assertFalse(self.lua.execute(ACT).ok)
            self.assertEqual(self.lua.execute(deck).reason, "drive_ghost_pending")
            if i == 1:
                self.assertEqual(self.lua.eval("#queued"), 3)
                self.lua.execute("pending=table.remove(queued);finish()")
                self.assertEqual(self.lua.execute(deck).reason, "drive_ghost_pending")
                self.lua.execute("function s.create_entity(q)queued[#queued+1]=q;return true end")
            elif i == 4:
                self.assertEqual(self.lua.eval("#queued"), 17)
            self.lua.execute("complete_batch()")
        self.lua.execute('engine=entities[key(x.position)];engine.quality={name="normal"}')
        q = self.lua.execute(deck)
        self.assertEqual(q.slot, 0)
        q.world_id = "w"
        self.lua.globals().x = q
        self.assertTrue(self.lua.execute(ACT).ok)
        self.assertEqual(self.lua.execute(deck).status, "succeeded")
        self.assertEqual(self.lua.execute(inspect).status, "succeeded")
        self.assertEqual(self.lua.eval('stock["space-platform-foundation"]'), 30)
        from factorio_agent.freighter_resources import KIT, SEND as ship, SURVEY as receipt

        self.lua.execute('items={};x={world_id="w",platform_index=2,hub=101,launches=5,engine=999}')
        self.assertFalse(self.lua.execute(ship).ok)
        self.lua.execute("x.engine=engine.unit_number")
        for item, count in KIT.items():
            self.lua.globals().stock[item] = 0
            self.lua.globals().held[item] = count
            self.assertEqual(self.lua.execute(ship).item, item)
            self.assertEqual(self.lua.globals().held[item], 0)
        self.assertEqual(self.lua.execute(ship).reason, "orbital_launch_ordered")
        self.assertFalse(self.lua.execute(ship).ok)
        self.lua.execute("f.rockets_launched=6")
        for item, count in KIT.items():
            self.assertEqual(self.lua.execute(receipt).status, "in_transit")
            self.lua.globals().stock[item] = count
        self.assertEqual(self.lua.execute(receipt).status, "succeeded")
        self.check_intake()
        self.lua.execute("engine.unit_number=999")
        self.assertFalse(self.lua.execute(receipt).ok)
        self.assertFalse(self.lua.execute(deck).ok)
        self.lua.execute("p.index=1")
        self.assertFalse(self.lua.execute(inspect).ok)

    def check_intake(self):
        from factorio_agent.freighter_intake import BUILD as install, SURVEY as intake

        self.lua.execute("""
stock["space-platform-foundation"]=40
for _,stem in ipairs({"metallic","carbonic","oxide"})do stock[stem.."-asteroid-chunk"]=0 end
defines.wire_connector_id={circuit_red=1,circuit_green=2,combinator_input_red=3,combinator_output_green=4}
defines.wire_origin={player=1}
function wireable(e)
 local behavior={}
 local ports={}
 function e.get_control_behavior()return behavior end
 e.get_or_create_control_behavior=e.get_control_behavior
 function e.get_wire_connector(n,create)
  if not ports[n] and create then
   local port={connections={}}
   function port.can_wire_reach(other)return true end
   function port.connect_to(other)
    table.insert(port.connections,other);table.insert(other.connections,port);return true
   end
   function port.is_connected_to(other)
    for _,v in ipairs(port.connections)do if v==other then return true end end
    return false
   end
   ports[n]=port
  end
  return ports[n]
 end
end
wireable(h)
function finish_intake()
 while #queued>0 do
  pending=table.remove(queued)
  local pos,name=pending.position,pending.inner_name
  finish()
  if name~="space-platform-foundation" then
   local e=entities[key(pos)]
   e.name=name
   e.position=pos
   e.quality={name="normal"}
   wireable(e)
   if name=="fast-inserter" then
    e.pickup_target=entities[key{x=pos.x+(e.direction==12 and -2 or 2),y=pos.y}]
    e.drop_target=h
    if pos.y==h.position.y-1.5 then intake_arm=e end
   end
  end
 end
end
""")
        for stage, count in ((1, 39), (2, 7), (0, 0), (3, 2), (4, 0)):
            q = self.lua.execute(intake)
            self.assertEqual(q.stage, stage, q.reason)
            q.world_id = "w"
            self.lua.globals().x = q
            result = self.lua.execute(install)
            self.assertTrue(result.ok, result.reason)
            self.assertEqual(self.lua.eval("#queued"), count)
            self.assertFalse(self.lua.execute(install).ok)
            if stage == 1:
                self.lua.execute("""
for i=39,37,-1 do
 table.remove(queued)
 d.freighter_intake.orders[1][i]=nil
end
""")
                resume = self.lua.execute(intake)
                self.assertEqual(resume.index, 37)
                resume.world_id = "w"
                self.lua.globals().x = resume
                self.assertTrue(self.lua.execute(install).ok)
                self.assertEqual(self.lua.eval("#queued"), 39)
            self.lua.execute("finish_intake()")
            if stage == 0:
                self.lua.execute("""
for _,e in pairs(entities)do
 if e.name=="decider-combinator" then
  output=e.get_control_behavior().parameters.outputs[1]
  output.constant=nil
 end
end
""")
                self.lua.execute("output.constant=2")
                self.assertEqual(self.lua.execute(intake).reason, "intake_wires_changed")
                self.lua.execute("output.constant=nil")
        self.assertEqual(self.lua.eval('stock["space-platform-foundation"]'), 1)
        for name in ("metallic", "carbonic", "oxide"):
            self.assertEqual(self.lua.execute(intake).status, "waiting")
            self.lua.globals().stock[name + "-asteroid-chunk"] = 1
        self.assertEqual(self.lua.execute(intake).status, "succeeded")
        from factorio_agent.crusher_deck import KIT, SEND, SURVEY

        self.lua.execute('items={};x={world_id="w",platform_index=2,hub=101,launches=6,engine=engine.unit_number}')
        for item, qty in KIT.items():
            self.lua.globals().held[item] = qty
            self.lua.globals().stock[item] = 1
            result = self.lua.execute(SEND)
            self.assertEqual(result.item, item, result.reason)
            self.assertEqual(self.lua.globals().held[item], 0)
        self.assertEqual(self.lua.execute(SEND).reason, "orbital_launch_ordered")
        self.assertFalse(self.lua.execute(SEND).ok)
        self.lua.execute("f.rockets_launched=7")
        for item, qty in KIT.items():
            self.lua.globals().stock[item] = qty
            self.assertEqual(self.lua.execute(SURVEY).status, "in_transit")
            self.lua.globals().stock[item] = qty + 1
        self.assertEqual(self.lua.execute(SURVEY).status, "succeeded")
        self.check_mills()
        self.lua.execute("intake_arm.get_control_behavior().circuit_set_filters=false")
        self.assertFalse(self.lua.execute(SURVEY).ok)
        self.assertEqual(self.lua.execute(intake).reason, "intake_filter_changed")

    def check_mills(self):
        from factorio_agent.freighter_mills import BUILD, SURVEY as mills

        self.lua.execute("""
stock["iron-ore"]=0;stock.carbon=0;stock.ice=0
f.recipes={}
for _,prefix in ipairs({"metallic","carbonic","oxide"})do
 f.recipes[prefix.."-asteroid-crushing"]={enabled=true}
end
function target_at(x,y)
 if math.abs(x-h.position.x)<4 and math.abs(y-h.position.y)<4 then return h end
 for _,e in pairs(entities)do
  if e.name=="crusher" and math.abs(x-e.position.x)<1 and math.abs(y-e.position.y)<1.5 then return e end
 end
end
function mill_devices()
 for _,e in pairs(entities)do
  if e.name=="crusher" then
   e.products_finished=0
   function e.set_recipe(n)e.recipe={name=n}end
   function e.get_recipe()return e.recipe end
  elseif e.name=="long-handed-inserter" then
   local d=e.direction
   local dx,dy=d==4 and 2 or d==12 and -2 or 0,d==8 and 2 or d==0 and -2 or 0
   local x,y=e.position.x,e.position.y
   e.pickup_target=target_at(x+dx,y+dy)
   e.drop_target=target_at(x-dx,y-dy)
   function e.set_filter(_,n)e.filter={name=n}end
   function e.get_filter()return e.filter end
   if e.pickup_target==h then input=e end
  end
 end
end
""")
        for stage, count in ((1, 43), (2, 5), (3, 6), (4, 0)):
            q = self.lua.execute(mills)
            self.assertEqual(q.stage, stage, q.reason)
            q.world_id = "w"
            self.lua.globals().x = q
            result = self.lua.execute(BUILD)
            self.assertTrue(result.ok, result.reason)
            self.assertEqual(self.lua.eval("#queued"), count)
            self.assertFalse(self.lua.execute(BUILD).ok)
            self.lua.execute("finish_intake()")
            if stage == 3:
                self.lua.execute("mill_devices()")
        self.assertEqual(self.lua.eval('stock["space-platform-foundation"]'), 2)
        self.lua.execute("""
for _,e in pairs(entities)do if e.name=="crusher" then e.products_finished=1 end end
stock["metallic-asteroid-chunk"]=0
stock["iron-ore"]=20;stock.carbon=10
""")
        self.assertEqual(self.lua.execute(mills).reason, "crusher_needs_ice")
        from factorio_agent.freighter_chemistry import KIT, SEND, SURVEY as chemistry

        self.assertEqual(self.lua.execute(chemistry).reason, "operating_crushers_required")
        self.lua.execute("stock.ice=5")
        self.assertEqual(self.lua.execute(mills).status, "succeeded")
        self.lua.execute('stock["space-platform-foundation"]=50')
        self.assertEqual(self.lua.execute(mills).status, "succeeded")
        self.lua.execute('items={};x={world_id="w",platform_index=2,hub=101,launches=7,engine=engine.unit_number}')
        for item, qty in KIT.items():
            self.lua.globals().held[item] = qty
            self.lua.globals().stock[item] = 0
            self.assertEqual(self.lua.execute(SEND).item, item)
            self.assertEqual(self.lua.globals().held[item], 0)
        self.assertEqual(self.lua.execute(SEND).reason, "orbital_launch_ordered")
        self.assertFalse(self.lua.execute(SEND).ok)
        self.lua.execute("f.rockets_launched=8")
        for item, qty in KIT.items():
            self.assertEqual(self.lua.execute(chemistry).status, "in_transit")
            self.lua.globals().stock[item] = qty
        self.assertEqual(self.lua.execute(chemistry).status, "succeeded")
        self.check_water()
        self.lua.execute("input.use_filters=false")
        self.assertEqual(self.lua.execute(mills).reason, "crusher_control_changed")

    def check_water(self):
        from factorio_agent.freighter_water import BUILD, SURVEY as water

        self.lua.execute("""
f.recipes["ice-melting"]={enabled=true}
function equip_water()
 for _,e in pairs(entities)do
  if e.name=="chemical-plant" then
   melter=e
   e.products_finished=0
   function e.set_recipe(n)e.recipe={name=n}end
   function e.get_recipe()return e.recipe end
  elseif e.name=="pipe-to-ground" and e.direction==4 then
   east=e
   east.fluidbox={}
   function east.get_fluid(i)return east.fluidbox[i]end
   function east.has_fluid_segment()return true end
   function east.get_fluid_segment_id()return 2 end
  elseif e.name=="pipe" and e.position.y==h.position.y-5.5 then
   outlet=e
   function e.has_fluid_segment()return true end
   function e.get_fluid_segment_id()return segment end
   function e.get_fluid()return {name="water",amount=100}end
   segment=2
  elseif e.name=="long-handed-inserter" and e.position.x<h.position.x and e.direction==4 then
   feed=e
   function e.set_filter(_,n)e.filter={name=n}end
   function e.get_filter()return e.filter end
  end
 end
 feed.pickup_target=h
 feed.drop_target=melter
end
""")
        self.lua.execute('stock["space-platform-foundation"]=22')
        for stage, count in ((1, 21), (2, 12), (3, 1), (4, 0)):
            q = self.lua.execute(water)
            self.assertEqual(q.stage, stage, q.reason)
            q.world_id = "w"
            self.lua.globals().x = q
            result = self.lua.execute(BUILD)
            self.assertTrue(result.ok, result.reason)
            self.assertEqual(self.lua.eval("#queued"), count)
            self.assertFalse(self.lua.execute(BUILD).ok)
            if stage == 1:
                self.lua.execute("""
oldghost={unit_number=87,ghost_name="space-platform-foundation",quality={name="normal"}}
function s.find_entities_filtered()return {oldghost}end
function oldghost.destroy() cancelled=true end
d.freighter_water.orders[1][15].y=h.position.y-.5
table.remove(queued,15)
""")
                move = self.lua.execute(water)
                self.assertEqual(move.stage, 0)
                move.world_id = "w"
                move.ghost = 999
                self.lua.globals().x = move
                self.assertFalse(self.lua.execute(BUILD).ok)
                move.ghost = 87
                self.assertTrue(self.lua.execute(BUILD).ok)
                self.assertTrue(self.lua.eval("cancelled"))
                self.lua.execute("table.remove(queued,20);d.freighter_water.orders[1][21]=nil")
                retry = self.lua.execute(water)
                self.assertEqual(retry.index, 21)
                retry.world_id = "w"
                self.lua.globals().x = retry
                self.assertTrue(self.lua.execute(BUILD).ok)
                self.assertEqual(self.lua.eval("#queued"), 21)
            self.lua.execute("finish_intake()")
            if stage == 3:
                self.lua.execute("equip_water()")
        self.lua.execute("stock.ice=0;melter.products_finished=1")
        self.assertEqual(self.lua.execute(water).status, "waiting")
        from factorio_agent.freighter_wings import SEND, SURVEY as wings

        self.assertEqual(self.lua.execute(wings).reason, "freighter_water_required")
        self.check_bypass()
        self.lua.execute('east.fluidbox[1]={name="water",amount=10}')
        self.assertEqual(self.lua.execute(water).status, "succeeded")
        self.lua.execute("""
items={}
x={world_id="w",platform_index=2,hub=101,launches=9,engine=engine.unit_number}
held["space-platform-foundation"]=48
held.pump=2
stock.pump=0
stock["space-platform-foundation"]=2
""")
        self.assertEqual(self.lua.execute(SEND).item, "pump")
        self.assertEqual(self.lua.execute(SEND).item, "space-platform-foundation")
        self.assertEqual(self.lua.execute(SEND).reason, "orbital_launch_ordered")
        self.assertFalse(self.lua.execute(SEND).ok)
        self.lua.execute('f.rockets_launched=10;stock["space-platform-foundation"]=50')
        self.assertEqual(self.lua.execute(wings).status, "in_transit")
        self.lua.execute("stock.pump=2")
        self.assertEqual(self.lua.execute(wings).status, "succeeded")
        self.lua.execute('d.freighter_wings.loaded.pump=nil;stock["space-platform-foundation"]=52')
        self.assertEqual(self.lua.execute(wings).status, "succeeded")
        self.lua.execute('d.freighter_wings.loaded.pump=true;stock["space-platform-foundation"]=50')
        self.check_propellant()
        self.lua.execute('east.fluidbox[1].name="steam"')
        self.assertEqual(self.lua.execute(water).reason, "water_header_contamination")
        self.lua.execute("feed.unit_number=9999")
        self.assertEqual(self.lua.execute(water).reason, "platform_device_changed")
        self.lua.execute("stock.ice=5")

    def check_bypass(self):
        from factorio_agent.freighter_water import BUILD, BRIDGE_KIT, SEND, SURVEY as water

        self.lua.execute('items={};x={world_id="w",platform_index=2,hub=101,launches=8,engine=engine.unit_number}')
        self.assertFalse(self.lua.execute(SEND).ok)
        self.lua.execute('segment=1;stock["transport-belt"]=0')
        self.lua.execute("""
d.water_rim_row={hub=h.unit_number,platform=2,orders={{[6]={
 name="space-platform-foundation",x=h.position.x-11.5,y=h.position.y-1.5}}}}
function oldghost.destroy()return true end
""")
        repair = self.lua.execute(water)
        self.assertEqual(repair.stage, 8)
        repair.world_id = "w"
        self.lua.globals().x = repair
        repair.ghost = 999
        self.assertFalse(self.lua.execute(BUILD).ok)
        repair.ghost = 87
        self.assertTrue(self.lua.execute(BUILD).ok)
        self.assertFalse(self.lua.execute(BUILD).ok)
        self.assertEqual(self.lua.execute(water).status, "shipment")
        self.lua.execute('x={world_id="w",platform_index=2,hub=101,launches=8,engine=engine.unit_number}')
        for item, qty in BRIDGE_KIT.items():
            self.lua.globals().held[item] = qty
            self.assertEqual(self.lua.execute(SEND).item, item)
        self.assertEqual(self.lua.execute(SEND).reason, "orbital_launch_ordered")
        self.lua.execute("f.rockets_launched=9")
        for item, qty in BRIDGE_KIT.items():
            self.lua.globals().stock[item] = (self.lua.globals().stock[item] or 0) + qty
        for stage, count in ((5, 12), (6, 12), (7, 0)):
            q = self.lua.execute(water)
            self.assertEqual(q.stage, stage, q.reason)
            q.world_id = "w"
            self.lua.globals().x = q
            self.assertTrue(self.lua.execute(BUILD).ok)
            self.assertEqual(self.lua.eval("#queued"), count)
            if stage == 5:
                self.lua.execute("""
held_gap=table.remove(queued,4)
finish_intake()
stock["space-platform-foundation"]=1
""")
                self.assertEqual(self.lua.execute(water).reason, "platform_ghost_pending")
                self.lua.execute('stock["space-platform-foundation"]=2')
                fill = self.lua.execute(water)
                self.assertEqual(fill.stage, 9)
                fill.world_id = "w"
                self.lua.globals().x = fill
                fill.ghost = 999
                self.assertFalse(self.lua.execute(BUILD).ok)
                fill.ghost = 87
                self.assertTrue(self.lua.execute(BUILD).ok)
                self.assertFalse(self.lua.execute(BUILD).ok)
                self.assertEqual(self.lua.execute(water).reason, "platform_ghost_pending")
                self.lua.execute("""
assert(#queued==1 and queued[1].position.x==h.position.x-7.5 and queued[1].position.y==h.position.y-6.5)
table.insert(queued,1,held_gap)
""")
            self.lua.execute("finish_intake()")
        self.lua.execute("""
local a=d.water_inner_row.orders[2]
assert(d.water_inner_row.fill.complete)
stock["space-platform-foundation"]=20
assert(a[8].name=="pipe-to-ground" and a[8].dir==0 and a[9].dir==8)
assert(a[8].x==h.position.x-6.5 and a[9].x==a[8].x and a[9].y-a[8].y==10)
""")
        self.assertEqual(self.lua.execute(water).reason, "water_bypass_disconnected")
        self.lua.execute("segment=2")

    def check_propellant(self):
        from factorio_agent.freighter_propellant import BUILD, SURVEY as propellant

        self.lua.execute("""
engine.direction=0
engine.fluidbox={}
function engine.get_fluid(i)return engine.fluidbox[i]end
old_intake=intake_arm
stock["fast-inserter"]=4
f.recipes["thruster-fuel"]={enabled=true}
f.recipes["thruster-oxidizer"]={enabled=true}
function equip_wings()
 local plants={}
 for _,e in pairs(entities)do
  if e.name=="chemical-plant" and e~=melter then
   e.products_finished=0
   function e.set_recipe(n)e.recipe={name=n}end
   function e.get_recipe()return e.recipe end
   table.insert(plants,e)
  end
 end
 for _,e in pairs(entities)do
  if (e.name=="long-handed-inserter" or e.name=="fast-inserter") and e.position.y==h.position.y+3.5 then
   local reach=e.name=="fast-inserter" and 1 or -2
   if math.abs(e.position.x+reach-h.position.x)<4 then e.pickup_target=h end
   for _,plant in pairs(plants)do
    if math.abs(e.position.x-reach-plant.position.x)<=1 and math.abs(e.position.y-plant.position.y)<=1 then
     e.drop_target=plant
    end
   end
   function e.set_filter(_,n)e.filter={name=n}end
   function e.get_filter()return e.filter end
  end
 end
 local belt
 for _,e in pairs(entities)do if e.name=="transport-belt" then belt=e end end
 for _,e in pairs(entities)do
  if e.name=="fast-inserter" and e.position.y==h.position.y+3.5 then e.drop_target=belt end
  if e.name=="fast-inserter" and e.position.y==h.position.y+4.5 then
   e.pickup_target=belt
   for _,plant in pairs(plants)do if plant.position.x<h.position.x then e.drop_target=plant end end
  end
 end
 intake_arm=old_intake
end
""")
        for stage, count in ((1, 45), (2, 20), (3, 3), (4, 0)):
            q = self.lua.execute(propellant)
            self.assertEqual(q.stage, stage, q.reason)
            q.world_id = "w"
            self.lua.globals().x = q
            result = self.lua.execute(BUILD)
            self.assertTrue(result.ok, result.reason)
            self.assertEqual(self.lua.eval("#queued"), count)
            self.assertFalse(self.lua.execute(BUILD).ok)
            self.lua.execute("finish_intake()")
            if stage == 3:
                self.lua.execute("equip_wings()")
        self.lua.execute("""
for _,e in pairs(entities)do if e.name=="chemical-plant" then e.products_finished=3 end end
engine.fluidbox[1]={name="thruster-fuel",amount=10}
""")
        self.assertEqual(self.lua.execute(propellant).reason, "waiting_for_thruster-oxidizer")
        self.lua.execute('engine.fluidbox[2]={name="thruster-oxidizer",amount=10}')
        self.assertEqual(self.lua.execute(propellant).status, "succeeded")
        self.lua.execute("""
for _,side in ipairs({-1,1})do
 local pump=s.find_entity("pump",{x=h.position.x+side*3,y=h.position.y+8.5})
 assert(pump and pump.direction==(side==-1 and 4 or 12))
 local cb=pump.get_control_behavior()
 assert(cb.circuit_enable_disable and cb.circuit_condition.constant==60)
 assert(h.get_control_behavior().read_speed and h.get_control_behavior().speed_signal.name=="signal-V")
 governor_cb=cb
end
governor_cb.circuit_condition.constant=999
""")
        self.assertEqual(self.lua.execute(propellant).reason, "propellant_governor_changed")
        self.lua.execute("governor_cb.circuit_condition.constant=60")
        self.check_solar()
        self.lua.execute('engine.fluidbox[1].name="water"')
        self.assertEqual(self.lua.execute(propellant).reason, "thruster_fluid_mismatch")

    def check_solar(self):
        from factorio_agent.freighter_solar import BUILD, FILL_SEND, SEND, SURVEY, _SOLAR

        self.lua.execute("""
items={}
x={world_id="w",platform_index=2,hub=101,launches=10,engine=engine.unit_number}
held["electric-furnace"]=1
game={tick=100}
held["assembling-machine-2"]=1
held["fast-inserter"]=3
held["space-platform-foundation"]=45
stock["space-platform-foundation"]=0
stock["solar-panel"]=12
defines.entity_status={working=1}
for _,e in pairs(entities)do if e.name=="chemical-plant" then e.electric_network_id=72 end end
""")
        self.assertEqual(self.lua.execute(SURVEY).status, "shipment")
        for part in ("electric-furnace", "assembling-machine-2", "fast-inserter", "space-platform-foundation"):
            self.assertEqual(self.lua.execute(SEND).item, part)
        self.assertEqual(self.lua.execute(SEND).reason, "orbital_launch_ordered")
        self.lua.execute('f.rockets_launched=11; stock["space-platform-foundation"]=45')
        self.assertEqual(self.lua.execute(SURVEY).status, "shipment")
        self.lua.execute("""
stock["electric-furnace"]=(stock["electric-furnace"] or 0)+1
stock["assembling-machine-2"]=(stock["assembling-machine-2"] or 0)+1
stock["fast-inserter"]=(stock["fast-inserter"] or 0)+3
""")
        extend = _SOLAR + "return can_extend(h,s)"
        self.assertFalse(self.lua.execute(extend))
        self.lua.execute('stock["space-platform-foundation"]=54')
        self.assertTrue(self.lua.execute(extend))
        self.lua.execute('tiles[key{x=h.position.x+.5,y=h.position.y-10.5}]="space-platform-foundation"')
        self.assertFalse(self.lua.execute(extend))
        self.lua.execute("tiles[key{x=h.position.x+.5,y=h.position.y-10.5}]=nil")
        for stage, count in ((1, 54), (4, 10), (2, 6), (3, 0)):
            q = self.lua.execute(SURVEY)
            self.assertEqual(q.stage, stage, q.reason)
            q.world_id = "w"
            self.lua.globals().x = q
            result = self.lua.execute(BUILD)
            self.assertTrue(result.ok, result.reason)
            self.assertEqual(self.lua.eval("#queued"), count)
            self.assertFalse(self.lua.execute(BUILD).ok)
            if stage == 1:
                self.lua.execute("stuck=table.remove(queued);finish_intake()")
                self.assertEqual(self.lua.execute(SURVEY).reason, "platform_ghost_pending")
                self.lua.execute("""
game.tick=1100
items={}
held["space-platform-foundation"]=10
held["piercing-rounds-magazine"]=50
inv[1].count=50
x={world_id="w",platform_index=2,hub=101,launches=11,engine=engine.unit_number}
""")
                self.assertEqual(self.lua.execute(SURVEY).status, "fill")
                self.assertEqual(self.lua.execute(FILL_SEND).item, "space-platform-foundation")
                self.lua.execute("inv[1].ammo=9")
                self.assertEqual(self.lua.execute(FILL_SEND).reason, "solar_partial_magazine")
                self.lua.execute("inv[1].ammo=10")
                self.assertEqual(self.lua.execute(FILL_SEND).item, "piercing-rounds-magazine")
                self.assertEqual(self.lua.execute(FILL_SEND).reason, "orbital_launch_ordered")
                self.lua.execute("""
f.rockets_launched=12
stock["space-platform-foundation"]=11
stock["piercing-rounds-magazine"]=stock["piercing-rounds-magazine"]+40
""")
            if stage == 4:
                self.lua.execute("table.insert(queued,stuck)")
            self.lua.execute("finish_intake()")
            if stage == 2:
                self.lua.execute("""
for _,e in pairs(entities)do if e.name=="solar-panel" then
 e.electric_network_id=72
 e.status=1
 function e.is_connected_to_electric_network()return true end
end end
""")
        self.assertEqual(self.lua.execute(SURVEY).panels, 6)
        self.check_workshop()
        self.lua.execute(
            's.find_entity("solar-panel",{x=h.position.x+10.5,y=h.position.y-10.5}).electric_network_id=99'
        )
        self.assertEqual(self.lua.execute(SURVEY).reason, "solar_panel_disconnected")

    def check_workshop(self):
        from factorio_agent.freighter_workshop import BUILD, SURVEY

        self.lua.execute("""
f.recipes["firearm-magazine"]={enabled=true}
function aft(x,y)return entities[key{x=h.position.x+x,y=h.position.y+y}]end
for _,x in ipairs({-3.5,.5})do
 local e=aft(x,6.5)
 e.quality={name="normal"}
 e.electric_network_id=72
 function e.to_be_deconstructed()return e.marked end
 function e.order_deconstruction(force)e.marked=force==f return e.marked end
end
""")
        for stage, index in ((0, 1), (0, 2), (1, 1), (2, 1), (3, 0)):
            q = self.lua.execute(SURVEY)
            self.assertEqual((q.stage, q.index), (stage, index), q.reason)
            q.world_id = "w"
            self.lua.globals().x = q
            result = self.lua.execute(BUILD)
            self.assertTrue(result.ok, result.reason)
            self.assertFalse(self.lua.execute(BUILD).ok)
            if stage == 0:
                self.assertEqual(self.lua.execute(SURVEY).reason, "workshop_panel_return_pending")
                self.lua.execute("for k,e in pairs(entities)do if e.marked then entities[k]=nil end end")
                self.assertEqual(self.lua.execute(SURVEY).reason, "workshop_panel_return_unverified")
                self.lua.execute('stock["solar-panel"]=stock["solar-panel"]+1')
            self.lua.execute("finish_intake()")
            if stage == 2:
                self.lua.execute("""
smelter,bench=aft(-3.5,6.5),aft(.5,6.5)
smelter.products_finished,bench.products_finished=0,0
function bench.get_recipe()return bench.recipe end
function bench.set_recipe(n)bench.recipe={name=n}end
ore_arm,pass,out=aft(-3.5,4.5),aft(-1.5,6.5),aft(.5,4.5)
ore_arm.pickup_target,ore_arm.drop_target=h,smelter
pass.pickup_target,pass.drop_target=smelter,bench
out.pickup_target,out.drop_target=bench,h
function ore_arm.set_filter(_,n)ore_arm.filter={name=n}end
function ore_arm.get_filter()return ore_arm.filter end
""")
        self.assertEqual(self.lua.execute(SURVEY).reason, "workshop_first_magazine_pending")
        self.lua.execute('smelter.products_finished=4;bench.products_finished=1;stock["firearm-magazine"]=1')
        self.assertEqual(self.lua.execute(SURVEY).status, "succeeded")
        self.check_payload()
        self.lua.execute("ore_arm.get_control_behavior().circuit_condition.constant=500")
        self.assertEqual(self.lua.execute(SURVEY).reason, "workshop_control_changed")

    def check_payload(self):
        from factorio_agent.freighter_payload import SEND, SURVEY

        self.lua.execute("""
items={}
x={world_id="w",platform_index=2,hub=101,launches=12,engine=engine.unit_number}
held["cargo-landing-pad"]=1
p.paused=false
""")
        self.assertEqual(self.lua.execute(SEND).reason, "freighter_not_parked")
        self.lua.execute("p.paused=true")
        self.assertEqual(self.lua.execute(SEND).item, "cargo-landing-pad")
        self.assertEqual(self.lua.eval('held["cargo-landing-pad"]'), 0)
        self.assertEqual(self.lua.execute(SEND).reason, "orbital_launch_ordered")
        self.assertFalse(self.lua.execute(SEND).ok)
        self.lua.execute("f.rockets_launched=13")
        self.assertEqual(self.lua.execute(SURVEY).status, "in_transit")
        self.lua.execute('stock["cargo-landing-pad"]=1')
        self.assertEqual(self.lua.execute(SURVEY).status, "succeeded")
        self.check_route()

    def check_tanks(self, route):
        from factorio_agent.freighter_buffers import BUILD, KIT, SEND, SURVEY

        self.lua.execute("cargo_action=x")
        self.assertEqual(self.lua.execute(route).reason, "tank_delivery_required")
        for name, count in KIT.items():
            self.lua.globals().held[name] = count
            self.assertEqual(self.lua.execute(SEND).item, name)
        self.assertEqual(self.lua.execute(SEND).reason, "orbital_launch_ordered")
        self.lua.execute("f.rockets_launched=14")
        self.assertEqual(self.lua.execute(route).reason, "tank_delivery_required")
        for name, count in KIT.items():
            stock = self.lua.globals().stock
            stock[name] = (stock[name] or 0) + count
        for stage, count in ((1, 18), (2, 2), (3, 0)):
            q = self.lua.execute(SURVEY)
            self.assertEqual(q.stage, stage, q.reason)
            q.world_id = "w"
            self.lua.globals().x = q
            result = self.lua.execute(BUILD)
            self.assertTrue(result.ok, result.reason)
            self.assertEqual(self.lua.eval("#queued"), count)
            self.assertFalse(self.lua.execute(BUILD).ok)
            self.lua.execute("finish_intake()")
            if stage == 2:
                self.lua.execute("""
levels={0,0}
segments={41,42}
for i,x in ipairs({-4.5,5.5})do
 local t=aft(x,10.5)
 local pipe=aft(x-1,8.5)
 assert(t.name=="storage-tank" and pipe.name=="pipe")
 function pipe.has_fluid_segment()return true end
 function pipe.get_fluid_segment_id()return 40+i end
 function t.has_fluid_segment()return true end
 function t.get_fluid_segment_id()return segments[i]end
 function t.get_fluid()return {name=wrong or engine.fluidbox[i].name,amount=levels[i]}end
end
""")
        self.assertEqual(self.lua.execute(route).reason, "tank_filling_thruster-fuel")
        self.lua.execute("levels[1]=1000")
        self.assertEqual(self.lua.execute(route).reason, "tank_filling_thruster-oxidizer")
        self.lua.execute('levels[2]=1000;wrong="water"')
        self.assertEqual(self.lua.execute(route).reason, "tank_propellant_mismatch")
        self.lua.execute("wrong=nil;segments[2]=41")
        self.assertEqual(self.lua.execute(route).reason, "tank_header_disconnected")
        self.lua.execute("segments[2]=42;items={};x=cargo_action;x.launches=14")

    def check_route(self):
        from factorio_agent.freighter_route import BUILD, SEND, SPARES, SURVEY

        self.lua.execute("""
game={tick=200}
f.technologies={["planet-discovery-vulcanus"]={researched=true}}
p.damaged_tiles={}
p.completed_trips=4
ship={{name="electric-furnace"},{name="crusher"},{name="asteroid-collector"},{name="thruster"},
 {name="assembling-machine-2",get_recipe=function()return {name="firearm-magazine"}end},{name="solar-panel"}}
for i=1,4 do ship[#ship+1]={name="gun-turret",kills=0,damage_dealt=0,
 get_inventory=function()return {get_item_count=function()return empty_guns and 0 or 1 end}end}end
function s.find_entities_filtered()return ship end
items={}
x.launches=13
""")
        self.assertEqual(self.lua.execute(SURVEY).reason, "route_research_physical-projectile-damage-5")
        self.lua.execute('f.technologies["physical-projectile-damage-5"]={researched=true}')
        self.assertEqual(self.lua.execute(SURVEY).reason, "route_research_weapon-shooting-speed-4")
        self.lua.execute('f.technologies["weapon-shooting-speed-4"]={researched=true}')
        self.check_tanks(SURVEY)
        self.assertEqual(self.lua.execute(SURVEY).reason, "freighter_spares_required")
        for name, count in SPARES.items():
            self.lua.globals().held[name] = count
            self.assertEqual(self.lua.execute(SEND).item, name)
        self.assertEqual(self.lua.execute(SEND).reason, "orbital_launch_ordered")
        self.assertFalse(self.lua.execute(SEND).ok)
        self.lua.execute("f.rockets_launched=15")
        self.assertEqual(self.lua.execute(SURVEY).reason, "freighter_spares_required")
        for name, count in SPARES.items():
            stock = self.lua.globals().stock
            stock[name] = (stock[name] or 0) + count
        self.assertEqual(self.lua.execute(SURVEY).reason, "freighter_topping_up_thruster")
        self.lua.execute("engine.fluidbox[1].amount=1000;engine.fluidbox[2].amount=1000")
        self.lua.execute('stock["firearm-magazine"]=599')
        self.assertEqual(self.lua.execute(SURVEY).reason, "route_stock_firearm-magazine")
        self.lua.execute("""
stock["firearm-magazine"]=600
stock["iron-ore"]=60
stock.carbon=20
stock.ice=10
p.damaged_tiles={{}}
""")
        self.assertEqual(self.lua.execute(SURVEY).reason, "freighter_deck_damaged")
        self.lua.execute("p.damaged_tiles={}")

        def issue(stage):
            q = self.lua.execute(SURVEY)
            self.assertEqual(q.stage, stage, q.reason)
            q.world_id = "w"
            self.lua.globals().x = q
            self.assertTrue(self.lua.execute(BUILD).ok)
            self.assertFalse(self.lua.execute(BUILD).ok)

        self.lua.execute("empty_guns=true")
        self.assertEqual(self.lua.execute(SURVEY).reason, "freighter_battery_reloading")
        self.lua.execute("empty_guns=false")
        issue(1)
        self.assertFalse(self.lua.eval("p.paused"))
        self.lua.execute("p.schedule.records[2].wait_conditions[2].condition.constant=1")
        self.assertEqual(self.lua.execute(SURVEY).reason, "freighter_schedule_changed")
        self.lua.execute("""
p.schedule.records[2].wait_conditions[2].condition.constant=359
p.space_location=nil
""")
        self.assertEqual(self.lua.execute(SURVEY).status, "waiting")
        self.lua.execute('p.space_location={name="vulcanus"};p.completed_trips=5;stock["cargo-landing-pad"]=0')
        self.assertEqual(self.lua.execute(SURVEY).reason, "outbound_pad_missing")
        self.lua.execute('stock["cargo-landing-pad"]=1')
        issue(2)
        self.assertEqual(self.lua.eval("p.schedule.records[1].wait_conditions[2].condition.constant"), 599)
        self.assertEqual(self.lua.eval("d.freighter_route.return_stock"), 360)
        self.lua.execute("""
d.freighter_route.return_stock=nil
p.schedule.current=2
p.schedule.records[2].wait_conditions[2].condition.constant=599
stock["firearm-magazine"]=359
p.speed=0
""")
        self.assertEqual(self.lua.execute(SURVEY).status, "waiting")
        self.lua.execute('stock["firearm-magazine"]=450;p.speed=1')
        self.assertEqual(self.lua.execute(SURVEY).status, "waiting")
        self.lua.execute("p.speed=0")
        issue(4)
        self.assertEqual(self.lua.eval("p.schedule.current"), 2)
        self.assertEqual(self.lua.eval("p.schedule.records[2].wait_conditions[2].condition.constant"), 359)
        self.assertEqual(self.lua.eval("p.schedule.records[1].wait_conditions[2].condition.constant"), 599)
        self.lua.execute('p.space_location={name="nauvis"}')
        self.assertEqual(self.lua.execute(SURVEY).status, "waiting")
        self.lua.execute("p.completed_trips=6;game.tick=300")
        self.lua.execute('ship[6].name="entity-ghost"')
        self.assertEqual(self.lua.execute(SURVEY).reason, "freighter_repair_pending_solar-panel")
        self.lua.execute('ship[6].name="solar-panel";ship[7].kills=12;ship[5].get_recipe=function()return nil end')
        self.assertEqual(self.lua.execute(SURVEY).reason, "freighter_production_incomplete")
        self.lua.execute('ship[5].get_recipe=function()return {name="firearm-magazine"}end')
        result = self.lua.execute(SURVEY)
        self.assertEqual(result.trips, 2)
        self.assertEqual((result.arrival.kills, result.ship.kills), (0, 12))
        self.assertIsNone(result.delivery_tick)
        self.assertFalse(result.unloading_verified)
        from factorio_agent.freighter_route import RESERVE_SURVEY, REFIT

        self.lua.execute("""
p.schedule.current=1
local original=h.get_inventory
room=0
function h.get_inventory(k)
 local i=original(k)
 i.get_insertable_count=function()return room end
 return i
end
""")
        self.assertEqual(self.lua.execute(RESERVE_SURVEY).reason, "reserve_hub_space_required")
        self.lua.execute("room=1200")
        q = self.lua.execute(RESERVE_SURVEY)
        self.assertEqual(q.status, "ready", q.reason)
        q.world_id = "w"
        self.lua.globals().x = q
        self.lua.execute("p.speed=1")
        self.assertFalse(self.lua.execute(REFIT).ok)
        self.lua.execute("p.speed=0")
        self.assertTrue(self.lua.execute(REFIT).ok)
        self.assertFalse(self.lua.execute(REFIT).ok)
        proof = self.lua.execute(RESERVE_SURVEY)
        self.assertEqual(
            (proof.status, proof.outbound, proof.inbound, proof.production_limit), ("succeeded", 1000, 475, 1050)
        )
        self.assertEqual(self.lua.execute(SURVEY).status, "succeeded")
        self._repeat_trip()
        self._vulcanus_drop()
        self.lua.execute("ore_arm.get_control_behavior().circuit_condition.constant=650")
        self.assertEqual(self.lua.execute(RESERVE_SURVEY).reason, "reserve_circuit_changed")

    def _repeat_trip(self):
        import tempfile
        from types import SimpleNamespace
        from factorio_agent.freighter_route import repeat_step, repeat_proof

        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        game = SimpleNamespace(
            cfg=SimpleNamespace(runtime_dir=root.name), query=lambda code: dict(self.lua.execute(code))
        )
        ex = SimpleNamespace(game=game, catalog=SimpleNamespace(fingerprint="c"))
        obs = dict(world_id="w")

        def step():
            return repeat_step(ex, obs, {})

        self.assertEqual(step()["status"], "waiting")
        self.lua.execute("p.completed_trips=8;game.tick=400")
        self.assertEqual(step()["reason"], "repeat_vulcanus_visit_required")
        self.lua.execute('p.space_location={name="vulcanus"};p.completed_trips=9;p.schedule.current=2;game.tick=500')
        self.assertIsNone(repeat_proof(ex, obs, {}, {}))
        self.assertEqual(step()["reason"], "repeat_freighter_return")
        self.lua.execute('p.space_location={name="nauvis"};p.completed_trips=10;p.schedule.current=1;game.tick=600')
        self.assertEqual(step()["status"], "succeeded")
        proof = repeat_proof(ex, obs, {}, {})
        self.assertEqual((proof["visit"]["index"], proof["home"]["index"]), (9, 10))
        self.assertFalse(proof["unloading_verified"])
        self.assertIsNone(repeat_proof(ex, dict(world_id="other"), {}, {}))
        self.lua.execute("game.tick=490")
        self.assertEqual(step()["status"], "blocked")
        self.lua.execute("game.tick=700;p.completed_trips=12")
        self.assertIsNone(repeat_proof(ex, obs, {}, {}))
        self.lua.execute("p.paused=true")
        self.assertEqual(step()["reason"], "reserve_itinerary_changed")
        self.lua.execute("p.paused=false")

    def _vulcanus_drop(self):
        from factorio_agent.vulcanus_drop import SURVEY, SEND

        self.lua.execute("""
defines.inventory.cargo_unit=71
defines.inventory.chest=72
defines.cargo_destination={surface=3}
local name="cargo-landing-pad"
local old=h.get_inventory
local stack={valid_for_read=true,count=1}
function h.get_inventory(k)
 local i=old(k)
 i.find_item_stack=function(item)assert(item.name==name and item.quality=="normal");return stack end
 return i
end
busy=true
sent=0
landed=0
local cargo={is_empty=function()return sent==0 end,get_item_count=function()return sent end}
cargo[1]={transfer_stack=function(src,n)
 assert(src==stack and stock[name]==1 and n==1)
 stock[name]=0;sent=sent+1;return true
end}
function h.create_cargo_pod()
 if busy then return nil end
 pod={valid=true,get_inventory=function(k)assert(k==71);return cargo end}
 return pod
end
local box={unit_number=234,position={x=3,y=7},get_inventory=function(k)
 assert(k==72);return {get_item_count=function(item)assert(item.name==name);return landed end}
end}
local s={index=44,count_entities_filtered=function()return 0 end,find_entities_filtered=function(q)
 assert(q.name=="cargo-pod-container" and q.force==f);return {box}
end}
game.planets={vulcanus={create_surface=function()game.planets.vulcanus.surface=s;return s end}}
""")
        self.assertEqual(self.lua.execute(SURVEY).reason, "vulcanus_drop_waiting_for_orbit")
        self.lua.execute('p.space_location={name="vulcanus"};p.completed_trips=13;p.schedule.current=2')
        q = self.lua.execute(SURVEY)
        self.assertEqual(q.status, "ready", q.reason)
        self.lua.globals().x = q
        for key, value in (("world_id", "other"), ("index", 11), ("hub", -1), ("platform", -1)):
            q.world_id = "w"
            original = q[key]
            q[key] = value
            self.assertFalse(self.lua.execute(SEND).ok)
            q[key] = original
        self.assertEqual(self.lua.execute(SEND).reason, "vulcanus_hatch_busy")
        self.lua.execute("busy=false")
        self.assertEqual(self.lua.execute(SEND).reason, "vulcanus_pad_dispatched")
        self.assertFalse(self.lua.execute(SEND).ok)
        self.assertEqual(self.lua.eval('stock["cargo-landing-pad"]'), 0)
        self.assertEqual(self.lua.eval("sent"), 1)
        self.assertEqual(self.lua.eval("pod.cargo_pod_destination.surface.index"), 44)
        self.assertEqual(self.lua.execute(SURVEY).reason, "vulcanus_pod_in_flight")
        self.lua.execute("pod.valid=false;game.tick=900")
        self.assertEqual(self.lua.execute(SURVEY).reason, "vulcanus_landing_unconfirmed")
        self.lua.execute("landed=1")
        result = self.lua.execute(SURVEY)
        self.assertTrue(result.unloading_verified)
        self.assertEqual((result.status, result.count, result.container), ("succeeded", 1, 234))
        self.lua.execute("landed=2")
        self.assertFalse(self.lua.execute(SURVEY).ok)
        self.lua.execute('p.space_location={name="nauvis"};p.completed_trips=14;p.schedule.current=1')
        self._receiver()
        delivery = self.lua.execute(SURVEY)
        self.assertEqual((delivery.status, delivery.container, delivery.installed_tick), ("succeeded", 234, 900))

    def _receiver(self):
        import json
        from types import SimpleNamespace
        from factorio_agent import vulcanus_receiver as receiver
        from factorio_agent.core.deterministic_game import DeterministicGame
        from factorio_agent.site.service import SiteService

        self.lua.execute("""
landed=1
local s=game.planets.vulcanus.surface
local name="cargo-landing-pad"
local box=s.find_entities_filtered{name="cargo-pod-container",force=f}[1]
defines.inventory.cargo_landing_pad_main=73
prototypes={entity={[name]={items_to_place_this={{name=name,count=1}}}}}
local inv=box.get_inventory(72)
inv.valid=true
function box.get_inventory()return inv end
function inv.remove(cost)
 assert(cost.name==name and cost.count==1 and cost.quality=="normal" and landed==1)
 landed=0;return 1
end
function inv.insert(cost)assert(landed==0 and cost.name==name);landed=1;return 1 end
function s.count_entities_filtered(q)
 if q.name==name then return installed and 1 or 0 end
 assert(q.type=="resource" and q.area[2][1]-q.area[1][1]==8)
 return (all_ore or q.area[1][1]==6) and 1 or 0
end
function s.can_place_entity(q)
 assert(q.force==f and q.name==name and q.position.x%2==0 and q.position.y%2==0)
 return not blocked and q.position.y<=8
end
function s.create_entity(q)
 assert(q.force==f and q.name==name and not installed and landed==0)
 if refuse then return nil end
 installed={force=f,valid=true,name=name,surface=s,unit_number=505,position=q.position,
  get_inventory=function(k)assert(k==73);return {} end}
 return installed
end
a={valid=true,get_main_inventory=function()return {} end}
""")
        self.lua.globals().helpers = self.lua.table_from(
            dict(json_to_table=lambda raw: self.lua.table_from(json.loads(raw), recursive=True))
        )
        game = DeterministicGame.__new__(DeterministicGame)
        game.backend = "assisted"
        game.query = lambda code: dict(self.lua.execute(code))
        game._record_action = lambda action, result: result
        site = SiteService.__new__(SiteService)
        site.game = game
        ex = SimpleNamespace(game=game, site=site)
        obs = dict(world_id="w")
        action = receiver.step(ex, obs, {})
        self.assertEqual(action["type"], "vulcanus_receiver")
        action["position"] = dict(action["position"])
        self.assertEqual(action["position"], dict(x=-2, y=8))
        game.backend = "character"
        self.assertEqual(receiver.step(ex, obs, {})["status"], "blocked")
        with self.assertRaises(ValueError):
            game.act(action)
        game.backend = "assisted"
        for change in (dict(world_id="other"), dict(surface=3), dict(container=0), dict(position=dict(x=10, y=8))):
            self.assertFalse(game.act(dict(action, **change))["ok"])
        for flag in ("blocked", "all_ore", "refuse"):
            self.lua.execute(flag + "=true")
            self.assertFalse(game.act(action)["ok"])
            self.assertEqual(self.lua.eval("landed"), 1)
            self.lua.execute(flag + "=false")
        self.assertEqual(game.act(action)["status"], "succeeded")
        self.assertEqual(self.lua.eval("landed"), 0)
        self.assertFalse(game.act(action)["ok"])
        self.assertEqual(receiver.proof(ex, obs, {}, {})["unit"], 505)
        self._supply(ex, obs)
        self.lua.execute("installed.valid=false")
        self.assertIsNone(receiver.proof(ex, obs, {}, {}))

    def _supply(self, ex, obs):
        from types import SimpleNamespace
        from factorio_agent import vulcanus_supply as supply

        def query(code):
            q = dict(self.lua.execute(code))
            if "loaded" in q:
                q["loaded"] = dict(q["loaded"])
            return q

        ex.game.query = query
        self.lua.execute("""
items={}
defines.cargo_destination.station=1
function a.get_main_inventory()return inv end
ground={}
function installed.get_inventory(k)
 assert(k==73)
 return {get_item_count=function(q)return ground[q.name] or 0 end}
end
sections={sections_count=0}
function installed.get_logistic_sections()return sections end
function sections.add_section()
 sections.sections_count=sections.sections_count+1
 local z={index=sections.sections_count,filters_count=0,active=true,is_manual=true}
 function z.set_slot(i,q) z[i]=q;z.filters_count=i end
 function z.get_slot(i)return z[i] end
 sections[z.index]=z
 return z
end
function sections.get_section(i)return sections[i] end
""")
        silo = dict(unit_number=4, position=dict(x=1, y=2), rocket_silo_status="rocket_ready")
        ex._rocket_silo = lambda: SimpleNamespace(silo=lambda o: (silo, None))
        obs.update(inventory=dict(supply.LOAD), launch=dict(silo_unit_number=4))
        g = self.lua.globals()
        for name, count in supply.LOAD.items():
            g.held[name] = count
            g.stock[name] = 0

        def step():
            return supply.step(ex, obs, {})

        self.assertEqual(sum(supply.LOAD.values()), 44)
        action = step()
        self.lua.execute("p.space_location=nil")
        self.assertEqual(step()["reason"], "supply_waiting_for_nauvis")
        obs["inventory"]["steel-chest"] = 0
        obs["crafting_queue"] = [{"recipe": "steel-chest"}]
        self.assertEqual(step()["reason"], "guard_equipment_crafting")
        obs["inventory"]["steel-chest"] = supply.LOAD["steel-chest"]
        obs["crafting_queue"] = []
        self.assertFalse(ex.game.act(action)["ok"])
        self.lua.execute('p.space_location={name="nauvis"}')
        for name in supply.LOAD:
            self.assertEqual(ex.game.act(step())["item"], name)
            self.assertEqual(g.held[name], 0)
        launch = step()
        self.assertEqual(ex.game.act(launch)["reason"], "orbital_launch_ordered")
        self.assertFalse(ex.game.act(launch)["ok"])
        self.lua.execute("f.rockets_launched=f.rockets_launched+1")
        self.assertEqual(step()["reason"], "supply_rocket_in_transit")
        for name, count in supply.LOAD.items():
            g.stock[name] = count
        request = step()
        self.assertFalse(ex.game.act(dict(request, unit=999))["ok"])
        self.assertEqual(ex.game.act(request)["reason"], "supply_request_installed")
        self.assertFalse(ex.game.act(request)["ok"])
        self.assertEqual(g.sections.sections_count, 1)
        self.assertEqual(step()["reason"], "supply_pad_in_transit")
        for name, count in supply.KIT.items():
            g.ground[name] = count
        self.assertIsNone(supply.proof(ex, obs, {}, {}))
        for name, count in supply.KIT.items():
            g.stock[name] -= count
        self.assertEqual(step()["reason"], "supply_vulcanus_trip_pending")
        self.lua.execute('p.completed_trips=15;p.space_location={name="vulcanus"};p.schedule.current=2')
        self.assertEqual(supply.proof(ex, obs, {}, {})["section"], 1)
        self._mining(ex, obs)
        self.lua.execute("sections[1][1].min=1")
        self.assertEqual(step()["reason"], "supply_request_changed")
        self.lua.execute('p.completed_trips=16;p.space_location={name="nauvis"};p.schedule.current=1')

    def _mining(self, ex, obs):
        from factorio_agent import vulcanus_mining as mining

        self.lua.execute("""
local s=installed.surface
local inv=installed.get_inventory(73)
function installed.get_inventory(k)assert(k==73);return inv end
function inv.remove(q)
 assert(q.quality=="normal" and q.count==1 and ground[q.name]>0)
 ground[q.name]=ground[q.name]-1;return 1
end
function inv.insert(q)ground[q.name]=ground[q.name]+1;return 1 end
for name in pairs(ground)do prototypes.entity[name]={items_to_place_this={{name=name,count=1}}}end
defines.inventory.chest=74
miners={}
local ores={}
for i=0,7 do ores[i+1]={name="calcite",position={x=40.5+i*20,y=40.5}} end
function s.find_entities_filtered(q)
 if q.name=="calcite" then return {ores[4],ores[3],ores[2],ores[1],ores[8],ores[7],ores[6],ores[5]} end
 assert(q.type=="resource")
 for _,ore in ipairs(ores)do
  local p=ore.position
  if p.x>=q.area[1][1] and p.x<=q.area[2][1] and p.y>=q.area[1][2] and p.y<=q.area[2][2] then
   return mixed and {ore,{name="coal"}} or {ore}
  end
 end
 return {}
end
function s.count_entities_filtered(q)assert(q.type=="resource");return covered and 1 or 0 end
local function radius(q)return (q.name=="solar-panel" or q.name=="electric-mining-drill") and 1.5 or 0.5 end
function s.can_place_entity(q)
 if q.name=="electric-mining-drill" then
  local patch=math.floor((q.position.x-30.5)/20)
  if cramped or q.direction~=4*(patch%4) then return false end
 end
 for _,e in ipairs(miners)do
  local gap=radius(e)+radius(q)
  if math.abs(e.position.x-q.position.x)<gap and math.abs(e.position.y-q.position.y)<gap then return false end
 end
 return true
end
function s.create_entity(q)
 assert(q.raise_built and q.force==f and s.can_place_entity(q))
 if q.name==refused then return nil end
 q.surface=s;q.valid=true;q.unit_number=600+#miners
 miners[#miners+1]=q
 if q.name=="steel-chest" then
  q.count=0
  function q.get_inventory(k)
   assert(k==74)
   return {get_item_count=function(v)assert(v.name=="calcite");return q.count end}
  end
 elseif q.name=="electric-mining-drill" then
  local p=q.position
  local v=({{0,-1},{1,0},{0,1},{-1,0}})[1+q.direction/4]
  q.drop_position={x=p.x+v[1]*1.85,y=p.y+v[2]*1.85}
  function q.is_connected_to_electric_network()return not disconnected end
 end
 return q
end
""")

        def step():
            return mining.step(ex, obs, {})

        for flag in ("mixed", "covered"):
            self.lua.execute(flag + "=true")
            self.assertEqual(step()["reason"], "mining_no_clean_calcite_edge")
            self.lua.execute(flag + "=false")
        action = step()
        self.assertEqual(action["type"], "vulcanus_mining")
        self.lua.execute('stock["steel-chest"]=3')
        self.assertEqual(step()["reason"], "mining_initial_stock_changed")
        self.lua.execute('stock["steel-chest"]=4')
        for changed in (dict(world_id="other"), dict(unit=42), dict(px=2), dict(surface=99)):
            self.assertFalse(ex.game.act(dict(action, **changed))["ok"])
        self.lua.execute('refused="solar-panel"')
        self.assertEqual(ex.game.act(action)["reason"], "mining_build_failed")
        self.assertEqual(step()["offset"], 2)
        self.assertFalse(ex.game.act(action)["ok"])
        self.assertEqual(self.lua.eval('ground["solar-panel"]'), 8)
        self.lua.execute("refused=nil")
        for i in range(4):
            action = step()
            self.assertEqual(action["direction"], 4 * i)
            self.assertEqual(ex.game.act(action)["cells"], i + 1)
            self.assertFalse(ex.game.act(action)["ok"])
            if i == 1:
                self.lua.execute("cramped=true")
                self.assertEqual(step()["evidence"]["cells"], 2)
                self.assertEqual(step()["status"], "waiting")
                self.lua.execute("cramped=false")
        self.assertEqual(
            dict(self.lua.globals().ground),
            {"solar-panel": 4, "steel-chest": 0, "small-electric-pole": 2, "electric-mining-drill": 0},
        )
        self.assertEqual(step()["reason"], "mining_first_output")
        self.lua.execute("for i=1,9,4 do miners[i].count=2 end")
        self.assertIsNone(mining.proof(ex, obs, {}, {}))
        self.lua.execute("miners[13].count=1;disconnected=true")
        self.assertIsNone(mining.proof(ex, obs, {}, {}))
        self.lua.execute("disconnected=false")
        self.assertEqual(mining.proof(ex, obs, {}, {})["calcite"], 7)
        self._expand_mining(ex, obs)
        self.lua.execute("miners[4].direction=8")
        self.assertEqual(step()["reason"], "mining_drop_changed")
        self.lua.execute("miners[4].direction=0;miners[5].valid=false")
        self.assertEqual(step()["reason"], "mining_binding_changed")

    def _expand_mining(self, ex, obs):
        from factorio_agent import vulcanus_mining as mining
        from factorio_agent.vulcanus_supply import KIT

        def expand():
            return mining.step(ex, obs, {}, expand=True)

        g = self.lua.globals()
        self.assertEqual(expand()["reason"], "mining_refill_in_transit")
        for name in KIT:
            g.ground[name] += 4
        self.assertEqual(expand()["reason"], "mining_refill_in_transit")
        for name in KIT:
            g.stock[name] -= 4
        g.ground["steel-chest"] -= 1
        self.assertEqual(expand()["reason"], "mining_refill_in_transit")
        g.ground["steel-chest"] += 2
        self.assertEqual(expand()["reason"], "mining_refill_stock_changed")
        g.ground["steel-chest"] -= 1
        self.lua.execute("cramped=true")
        self.assertEqual(expand()["evidence"]["refilled"], 4)
        self.assertTrue(expand()["evidence"]["site_limited"])
        self.lua.execute("cramped=false")
        first = expand()
        self.assertEqual(first["type"], "vulcanus_expansion")
        g.stock["steel-chest"] += 1
        self.assertFalse(ex.game.act(first)["ok"])
        g.stock["steel-chest"] -= 1
        for n in range(5, 9):
            action = expand()
            self.assertEqual(ex.game.act(action)["cells"], n)
            self.assertFalse(ex.game.act(action)["ok"])
        self.assertEqual(expand()["reason"], "mining_first_output")
        self.assertIsNone(mining.proof(ex, obs, {}, {}, expand=True))
        self.lua.execute("for i=17,29,4 do miners[i].count=1 end")
        q = mining.proof(ex, obs, {}, {}, expand=True)
        self.assertFalse(q["site_limited"])
        self.assertEqual((q["cells"], q["producing"], q["calcite"], q["refilled"]), (8, 8, 11, 4))
        self.assertEqual(dict(g.ground), {name: count - 4 for name, count in KIT.items()})

    def test_replacement(self):
        from factorio_agent.freighter_route import BUILD, SURVEY, _ROUTE
        from factorio_agent.freighter_rebuild import advance, STAGES

        self.lua.execute(
            _ROUTE
            + """
game={tick=1000}
f.technologies={["planet-discovery-vulcanus"]={researched=true}}
d.freighter_route={platform=2,hub=101,baseline=4,visit=5,reserve=600}
p.schedule=itinerary(600)
stock["cargo-landing-pad"]=1
p.space_location={name="vulcanus"}
p.completed_trips=5
stock["space-platform-foundation"]=0
stock["firearm-magazine"]=0
crushers=0
function s.count_entities_filtered(q)if q.name=="crusher"then return crushers end return 100 end
d.first_rocket_launch={platform={index=1,valid=true},silo_unit_number=30}
"""
        )
        self.assertEqual(self.lua.execute(SURVEY).reason, "freighter_return")
        self.lua.execute("""
d.freighter_route.reserve=nil
for _,v in ipairs(p.schedule.records)do v.wait_conditions[2].condition.constant=119 end
crushers=1
""")
        self.assertEqual(self.lua.execute(SURVEY).reason, "freighter_return")
        self.lua.execute("crushers=0")
        order = self.lua.execute(SURVEY)
        self.assertEqual(order.stage, 3)
        order.world_id = "w"
        self.lua.globals().x = order
        self.lua.execute("crushers=1")
        self.assertFalse(self.lua.execute(BUILD).ok)
        self.lua.execute("crushers=0")
        self.assertTrue(self.lua.execute(BUILD).ok)
        self.assertFalse(self.lua.execute(BUILD).ok)
        self.assertEqual(self.lua.execute(SURVEY).stage, 1)
        self.assertTrue(
            self.lua.eval("d.freight_rebuild.old.vulcanus_freighter.platform==p and d.freighter_payload==nil")
        )
        self.assertEqual(self.lua.eval('stock["cargo-landing-pad"]'), 1)
        self.lua.execute("""
x={world_id="w",prior=2,stage=1,platform=3,hub=102}
d.vulcanus_freighter={platform={valid=true,index=3,hub={valid=true,unit_number=102,force=f},
 space_location={name="nauvis"}},ordered=true,silo_unit_number=30,baseline=f.rockets_launched}
""")
        self.assertFalse(self.lua.execute(advance(1)).ok)
        self.lua.execute("f.rockets_launched=f.rockets_launched+1")
        self.assertTrue(self.lua.execute(advance(1)).ok)
        self.assertFalse(self.lua.execute(advance(1)).ok)
        self.assertEqual(self.lua.execute(SURVEY).stage, 2)
        for i in range(1, len(STAGES) + 1):
            self.lua.compile(advance(i))

    def test_reject_short_shipment_and_foreign_order(self):
        q = self.lua.execute(SURVEY)
        q.platform = 99
        self.assertFalse(self.issue(q).ok)
        self.lua.execute('stock["gun-turret"]=3')
        self.assertEqual(self.lua.execute(SURVEY).reason, "battery_needs_delivery")
