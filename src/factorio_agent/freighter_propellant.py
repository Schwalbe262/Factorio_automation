"""Feed the two thruster ports from separate fixed chemical recipes on opposite wings."""

from .freighter_wings import _CHECK
from .platform_install import proposal

_PLAN = (
    _CHECK
    + r"""
-- Completed legacy shipments have no pumps. Keep their bound pipe orders readable.
local metered=d.freighter_wings and d.freighter_wings.loaded and d.freighter_wings.loaded.pump
local function propellant_layout(h)
 local groups={{},{},{}}
 local function part(stage,n,x,y,dir)
  table.insert(groups[stage],{name=n,position={x=h.position.x+x,y=h.position.y+y},direction=dir or 0})
 end
 local function pad(x,y,w,height)
  for j=0,height-1 do for i=0,w-1 do part(1,tile,x+i+.5,y+j+.5)end end
 end
 if d.water_inner_row then
  pad(-6,3,1,2)
  pad(-8,5,3,4)
 else
  if not d.water_bypass then pad(-8,1,1,2)end
  pad(-8,3,3,6)
 end
 pad(-5,8,3,1)
 pad(5,0,3,1)
 pad(7,1,1,2)
 pad(5,3,3,4)
 pad(8,3,2,3)
 pad(5,7,1,2)
 pad(2,8,3,1)
 part(2,"chemical-plant",-6.5,d.water_inner_row and 6.5 or 4.5)
 part(2,"chemical-plant",8.5,4.5)
 for i=5,7 do part(2,"pipe",i+.5,.5)end
 for _,side in ipairs({-1,1})do
  if side==1 or not (d.water_bypass or d.water_inner_row) then
   for y=1,2 do part(2,"pipe",side*7.5,y+.5)end
  end
  if side==-1 and d.water_inner_row then
   for i=6,7 do part(2,"pipe",-i-.5,8.5)end
  else
   for i=5,7 do part(2,"pipe",side*(i+.5),6.5)end
   part(2,"pipe",side*5.5,7.5)
  end
  for i=metered and 4 or 2,5 do part(2,"pipe",side*(i+.5),8.5)end
 end
 if metered then
  part(2,"pump",-3,8.5,4)
  part(2,"pump",3,8.5,12)
 end
 part(3,"fast-inserter",-4.5,3.5,4)
 part(3,"long-handed-inserter",5.5,3.5,12)
 if d.water_inner_row then
  part(2,"transport-belt",-5.5,3.5,8)
  part(3,"fast-inserter",-5.5,4.5,0)
 end
 return groups
end
local propellants={"thruster-fuel","thruster-oxidizer"}
local inputs={"carbon","iron-ore"}
local function governor(h,built,install)
 if not metered then return true end
 local id=defines.wire_connector_id.circuit_green
 local hub=h.get_wire_connector(id,install)
 local control=h.get_control_behavior()
 if not hub or not control then return false end
 local signal={type="virtual",name="signal-V"}
 local limit=60
 local pumps,links={},{}
 for _,device in ipairs(built[2])do if device.name=="pump" then pumps[#pumps+1]=device end end
 if #pumps~=2 then return false end
 if install and #hub.connections>0 then return false end
 for i=1,2 do
  local pump,arm=pumps[i],built[3][i]
  local relay=arm.get_wire_connector(id,install)
  local port=pump.get_wire_connector(id,install)
  if not relay or not port then return false end
  if install then
   if #relay.connections>0 or #port.connections>0 or not hub.can_wire_reach(relay)
    or not relay.can_wire_reach(port) then return false end
   links[#links+1]={hub,relay}
   links[#links+1]={relay,port}
  elseif not hub.is_connected_to(relay) or not relay.is_connected_to(port)
   or #hub.connections~=2 or #relay.connections~=2 or #port.connections~=1 then return false end
 end
 for j,link in ipairs(links)do
  if not link[1].connect_to(link[2],false,defines.wire_origin.player)then
   for k=1,j-1 do links[k][1].disconnect_from(links[k][2])end
   return false
  end
 end
 for i,pump in ipairs(pumps)do
  local arm=built[3][i]
  if install then
   arm.get_or_create_control_behavior().circuit_enable_disable=false
   local cb=pump.get_or_create_control_behavior()
   cb.circuit_condition={first_signal=signal,comparator="<",constant=limit}
   cb.circuit_enable_disable=true
  end
  local cb=pump.get_control_behavior()
  local c=cb and cb.circuit_condition
  c=c and (c.condition or c)
  if not c or not cb.circuit_enable_disable or not c.first_signal or c.first_signal.name~=signal.name
   or c.second_signal or c.comparator~="<" or c.constant~=limit then return false end
 end
 if install then control.speed_signal=signal;control.read_speed=true end
 return control.read_speed and control.speed_signal and control.speed_signal.name==signal.name
end
local function propellant()
 local ticket=wing_delivery()
 if not ticket.ok or ticket.status~="succeeded" then return failure("wing_shipment_required")end
 local p=d.vulcanus_freighter.platform
 local h,s=p.hub,p.surface
 local drive=mount()
 local engine=s.find_entity("thruster",drive.position)
 if not engine or engine.unit_number~=ticket.engine or engine.direction~=0 then return failure("propellant_drive_changed")end
 local row=d.freighter_propellant
 if row and (row.hub~=ticket.hub or row.platform~=p.index or row.engine~=ticket.engine)then
  return failure("propellant_destination_changed")
 end
 local q,built=inspect_rows(row,propellant_layout(h),h,s)
 if q then
  q.hub=h.unit_number
  q.platform=p.index
  q.engine=ticket.engine
  return q
 end
 local amounts={}
 local pending
 for i,n in ipairs(propellants)do
  local plant,arm=built[2][i],built[3][i]
  local indirect=i==1 and d.water_inner_row
  local dest=indirect and built[2][#built[2]] or plant
  if arm.pickup_target~=h or arm.drop_target~=dest then return failure("propellant_inserter_alignment")end
  if indirect and (built[3][3].pickup_target~=dest or built[3][3].drop_target~=plant)then
   return failure("carbon_relay_alignment")
  end
  local recipe=plant.get_recipe()
  if not row.complete then
   if recipe or not f.recipes[n] or not f.recipes[n].enabled then return failure("propellant_setup_changed")end
  else
   local filter=arm.get_filter(1)
   if not recipe or recipe.name~=n or not arm.use_filters or not filter or filter.name~=inputs[i] then
    return failure("propellant_feed_changed")
   end
  end
  local box=engine.get_fluid(i)
  if box and box.name~=n then return failure("thruster_fluid_mismatch")end
  amounts[i]=box and box.amount or 0
  if row.complete and (plant.products_finished<=row.baseline[i] or amounts[i]<=row.before[i]) then
   pending="waiting_for_"..n
  end
 end
 if not row.complete then
  return success{status="ready",stage=4,index=0,hub=h.unit_number,platform=p.index,engine=ticket.engine},built,amounts
 end
 if not governor(h,built,false) then return failure("propellant_governor_changed")end
 if pending then return success{status="waiting",reason=pending}end
 return success{status="succeeded",reason="both native propellant lines supplied the thruster",
  platform=p.index,hub=h.unit_number,engine=ticket.engine,fuel=amounts[1],oxidizer=amounts[2]}
end
"""
)
SURVEY = _PLAN + "return (propellant())"
BUILD = (
    _PLAN
    + r"""
local q,built,amounts=propellant()
if not q.ok or q.status~="ready" or x.world_id~=d.world_id or q.platform~=x.platform or q.hub~=x.hub
 or q.stage~=x.stage or q.index~=x.index or q.engine~=x.engine then return failure("propellant_order_changed")end
local p=d.vulcanus_freighter.platform
local row=d.freighter_propellant or {hub=q.hub,platform=q.platform,engine=q.engine,orders={}}
if q.stage==4 then
 if not governor(p.hub,built,true) then return failure("propellant_governor_rejected")end
 row.baseline={}
 row.before=amounts
 for i,n in ipairs(propellants)do
  local plant,arm=built[2][i],built[3][i]
  row.baseline[i]=plant.products_finished
  plant.set_recipe(n)
  arm.use_filters=true
  arm.set_filter(1,inputs[i])
 end
 bind_rows(row,built)
else
 local result=order_rows(row,propellant_layout(p.hub)[q.stage],q,p.hub,p.surface)
 if not result.ok then return result end
 d.freighter_wings.received=d.freighter_wings.received or f.rockets_launched
 d.freighter_propellant=row
end
return success{status="running",reason="propellant_installation_recorded"}
"""
)


def proof(ex, obs, result, parameters):
    q = ex.game.query(SURVEY)
    return q if q.get("ok") and q.get("status") == "succeeded" else None


def step(ex, obs, parameters):
    return proposal(ex, obs, SURVEY, "freighter_propellant", "supply thruster fuel and oxidizer from local resources")
