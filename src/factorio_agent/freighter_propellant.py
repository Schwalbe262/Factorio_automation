"""Feed the two thruster ports from separate fixed chemical recipes on opposite wings."""

from .freighter_wings import _CHECK
from .platform_install import proposal

_PLAN = (
    _CHECK
    + r"""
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
  for i=2,5 do part(2,"pipe",side*(i+.5),8.5)end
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
