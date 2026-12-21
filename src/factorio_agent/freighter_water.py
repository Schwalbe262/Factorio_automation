"""Melt locally crushed ice and bridge water to both sides of the freighter hub."""

from .crusher_deck import deliver
from .freighter_chemistry import _CHECK
from .freighter_resources import shipment
from .platform_install import INSTALL, proposal

_PLAN = (
    _CHECK
    + INSTALL
    + r"""
local function water_layout(h,legacy)
 local groups={{},{},{}}
 local function part(stage,n,x,y,dir)
  table.insert(groups[stage],{name=n,position={x=h.position.x+x,y=h.position.y+y},direction=dir or 0})
 end
 for x=-6,-9,-1 do for y=-4,-6,-1 do part(1,tile,x+.5,y+.5)end end
 for _,y in ipairs({-5.5,-4.5,legacy and -.5 or 1.5})do part(1,tile,-9.5,y)end
 for x=-6,-10,-1 do part(1,tile,x+.5,.5)end
 if not legacy then part(1,tile,-8.5,1.5)end
 part(2,"chemical-plant",-7.5,-4.5,4)
 part(2,"pipe",-9.5,-5.5)
 part(2,"pipe-to-ground",-9.5,-4.5,0)
 part(2,"pipe-to-ground",-9.5,legacy and -.5 or .5,8)
 if not legacy then
  part(2,"pipe",-9.5,1.5)
  part(2,"pipe",-8.5,1.5)
 end
 for x=legacy and -10 or -9,-6 do part(2,"pipe",x+.5,.5)end
 part(2,"pipe-to-ground",-4.5,.5,12)
 part(2,"pipe-to-ground",4.5,.5,4)
 part(3,"long-handed-inserter",-5.5,-3.5,4)
 return groups
end
local function water()
 local ticket=chem_delivery()
 if not ticket.ok or ticket.status~="succeeded" then return failure("chemistry_delivery_required")end
 local p=d.vulcanus_freighter.platform
 local h,s=p.hub,p.surface
 local row=d.freighter_water
 if row and (row.hub~=ticket.hub or row.platform~=p.index)then return failure("water_destination_changed")end
 local legacy=row and row.orders[2] and #row.orders[1]==20
 local groups=water_layout(h,legacy)
 if row and not row.orders[2] then
  for _,i in ipairs({15,21})do
   local old=row.orders[1][i]
   local dest=groups[1][i].position
   if old and old.name==tile and old.x==dest.x and old.y==h.position.y-.5 then
    local pos={x=old.x,y=old.y}
    local ghosts=s.find_entities_filtered{position=pos,type="tile-ghost",force=f}
    local ghost=ghosts[1]
    if #ghosts~=1 or ghost.ghost_name~=tile or ghost.quality.name~="normal" or not ghost.unit_number
     or s.get_tile(pos).name~="empty-space" or s.get_tile(dest).name~="empty-space" then
     return failure("water_ghost_changed")
    end
    return success{status="ready",stage=0,index=i,ghost=ghost.unit_number,hub=h.unit_number,platform=p.index},ghost
   end
  end
 end
 local q,built=inspect_rows(row,groups,h,s)
 if q then
  if q.reason=="platform_ghost_pending" and not legacy and #row.orders[1]==20 then
   q=success{status="ready",stage=1,index=21}
  end
  q.hub=h.unit_number
  q.platform=p.index
  return q
 end
 local plant,arm=built[2][1],built[3][1]
 if arm.pickup_target~=h or arm.drop_target~=plant then return failure("ice_arm_alignment")end
 local recipe=plant.get_recipe()
 if not row.complete then
  if recipe or not f.recipes["ice-melting"] or not f.recipes["ice-melting"].enabled then
   return failure("ice_setup_changed")
  end
  return success{status="ready",stage=4,index=0,hub=h.unit_number,platform=p.index},built
 end
 local filter=arm.get_filter(1)
 if not recipe or recipe.name~="ice-melting" or not arm.use_filters or not filter or filter.name~="ice" then
  return failure("ice_feed_changed")
 end
 local outlet,far=built[2][2],built[2][#built[2]]
 local east=far.get_fluid(1)
 if east and east.name~="water" then return failure("water_header_contamination")end
 if plant.products_finished>row.baseline and outlet.has_fluid_segment(1) and far.has_fluid_segment(1)
  and outlet.get_fluid_segment_id(1)~=far.get_fluid_segment_id(1) then
  local west=outlet.get_fluid(1)
  if west and west.name=="water" and west.amount>0 then return success{status="bridge",hub=h.unit_number,platform=p.index}end
 end
 if plant.products_finished<=row.baseline or not east or east.amount<=0 then
  return success{status="waiting",reason="waiting_for_native_ice_melt_at_east_header"}
 end
 return success{status="succeeded",reason="freighter melted ice and supplied both wings",
  platform=p.index,hub=h.unit_number,crafts=plant.products_finished-row.baseline,water=east.amount}
end
"""
)
BRIDGE_KIT = {"pipe": 10, "pipe-to-ground": 2, "space-platform-foundation": 12, "transport-belt": 1}
_BRIDGE, SEND = shipment(_PLAN, "water_inner", BRIDGE_KIT, "bridge_delivery")
_BRIDGE += r"""
local function bypass(h)
 local groups={{},{}}
 local function add(x,y,dir)
  local pos={x=h.position.x+x,y=h.position.y+y}
  table.insert(groups[1],{name=tile,position=pos,direction=0})
  table.insert(groups[2],{name=dir and "pipe-to-ground" or "pipe",position=pos,direction=dir or 0})
 end
 -- Only the inner two columns under the collector have actual foundation.
 if not d.water_bypass then
  add(-9.5,-6.5)
  add(-8.5,-6.5)
  add(-8.5,-7.5)
  add(-7.5,-7.5)
  add(-7.5,1.5)
  add(-7.5,2.5)
 end
 add(-6.5,-7.5)
 add(-6.5,-6.5,0)
 add(-6.5,3.5,8)
 add(-6.5,4.5)
 add(-7.5,4.5)
 add(-7.5,3.5)
 return groups
end
local function header()
 local q,built=water()
 local row=d.water_inner_row
 if q.status~="bridge" and not (row and q.status=="succeeded") then return q,built end
 local rim=d.water_rim_row
 if rim and not rim.cancelled and not rim.orders[2] then
  local p=d.vulcanus_freighter.platform
  local order=rim.orders[1][6]
  if rim.hub~=q.hub or rim.platform~=q.platform or not order or order.name~=tile
   or order.x~=p.hub.position.x-11.5 or order.y~=p.hub.position.y-1.5 then return failure("rim_order_changed")end
  local pos={x=order.x,y=order.y}
  local ghosts=p.surface.find_entities_filtered{position=pos,type="tile-ghost",force=f}
  local ghost=ghosts[1]
  if #ghosts~=1 or ghost.ghost_name~=tile or ghost.quality.name~="normal" or not ghost.unit_number
   or p.surface.get_tile(pos).name~="empty-space" then return failure("rim_ghost_changed")end
  return success{status="ready",stage=8,index=6,hub=q.hub,platform=q.platform,ghost=ghost.unit_number},ghost
 end
 local ticket=bridge_delivery()
 if not ticket.ok then return ticket end
 if ticket.status~="succeeded" then return success{status="shipment",reason="cross_collector_deck"}end
 local p=d.vulcanus_freighter.platform
 if row and (row.hub~=q.hub or row.platform~=q.platform)then return failure("bridge_hub_changed")end
 local groups=bypass(p.hub)
 local result,units=inspect_rows(row,groups,p.hub,p.surface)
 if row and not d.water_bypass and row.orders[1] and #row.orders[1]==12 then
  local fill={name=tile,position={x=p.hub.position.x-7.5,y=p.hub.position.y-6.5},direction=0}
  if row.fill then
   local pending=inspect_rows(row.fill,{{fill}},p.hub,p.surface)
   if pending then return pending end
  elseif result and result.reason=="platform_ghost_pending" and not row.orders[2] then
   for i,v in ipairs(groups[1])do
    if i~=4 and p.surface.get_tile(v.position).name~=tile then return result end
   end
   local gap=groups[1][4].position
   local ghosts=p.surface.find_entities_filtered{position=gap,type="tile-ghost",force=f}
   if #ghosts==1 and ghosts[1].ghost_name==tile and ghosts[1].quality.name=="normal" and ghosts[1].unit_number
    and p.surface.get_tile(gap).name=="empty-space" and p.surface.get_tile(fill.position).name=="empty-space"
    and p.hub.get_inventory(defines.inventory.hub_main).get_item_count{name=tile,quality="normal"}>=2 then
    return success{status="ready",stage=9,index=4,hub=q.hub,platform=q.platform,ghost=ghosts[1].unit_number},fill
   end
  end
 end
 if result then
  if result.status=="ready" then
   result.stage=result.stage+4
   result.hub=q.hub
   result.platform=q.platform
  end
  return result
 end
 if not row.complete then return success{status="ready",stage=7,index=0,hub=q.hub,platform=q.platform},units end
 if q.status=="bridge" then return success{status="waiting",reason="water_bypass_disconnected"}end
 return q
end
"""
SEND = SEND.replace(
    "local q=bridge_delivery()",
    'if water().status~="bridge" then return failure("bridge_not_required")end local q=bridge_delivery()',
)
SURVEY = _BRIDGE + "return (header())"
BUILD = (
    _BRIDGE
    + r"""
local q,built=header()
if not q.ok or q.status~="ready" or x.world_id~=d.world_id or q.platform~=x.platform or q.hub~=x.hub
 or q.stage~=x.stage or q.index~=x.index then return failure("water_order_changed")end
local p=d.vulcanus_freighter.platform
if q.stage==9 then
 if x.ghost~=q.ghost then return failure("bridge_ghost_changed")end
 local fill={orders={}}
 local ordered=order_rows(fill,{built},{stage=1,index=1},p.hub,p.surface)
 if not ordered.ok then return ordered end
 d.water_inner_row.fill=fill
 return success{status="running",reason="fill_water_bridge_hole"}
end
if q.stage==8 then
 if x.ghost~=q.ghost or not built.destroy() then return failure("rim_ghost_changed")end
 d.water_rim_row.cancelled=q.ghost
 return success{status="running",reason="keep_collector_open"}
end
if q.stage>=5 then
 local bridge=d.water_inner_row or {hub=q.hub,platform=q.platform,orders={}}
 if q.stage==7 then
  bind_rows(bridge,built)
  if bridge.fill then bridge.fill.complete=true end
 else
  q.stage=q.stage-4
  local result=order_rows(bridge,bypass(p.hub)[q.stage],q,p.hub,p.surface)
  if not result.ok then return result end
  d.water_inner.received=d.water_inner.received or f.rockets_launched
  d.water_inner_row=bridge
 end
 return success{status="running",reason="building_water_bypass"}
end
local row=d.freighter_water or {hub=q.hub,platform=q.platform,orders={}}
if q.stage==0 then
 if x.ghost~=q.ghost then return failure("water_ghost_changed")end
 local part=water_layout(p.hub)[1][q.index]
 local temp={orders={}}
 local result=order_rows(temp,{part},{index=1,stage=1},p.hub,p.surface)
 if not result.ok then return result end
 row.orders[1][q.index]=temp.orders[1][1]
 built.destroy()
elseif q.stage==4 then
 local plant,arm=built[2][1],built[3][1]
 row.baseline=plant.products_finished
 plant.set_recipe("ice-melting")
 arm.use_filters=true
 arm.set_filter(1,"ice")
 bind_rows(row,built)
else
 local result=order_rows(row,water_layout(p.hub)[q.stage],q,p.hub,p.surface)
 if not result.ok then return result end
 d.freighter_chemistry.received=d.freighter_chemistry.received or f.rockets_launched
 d.freighter_water=row
end
return success{status="running",reason="water_installation_recorded"}
"""
)


def proof(ex, obs, result, parameters):
    q = ex.game.query(SURVEY)
    return q if q.get("ok") and q.get("status") == "succeeded" else None


def step(ex, obs, parameters):
    action = proposal(ex, obs, SURVEY, "freighter_water", "melt ice and supply the propellant water header")
    if action.get("status") == "shipment":
        return deliver(ex, obs, _BRIDGE + "return bridge_delivery()", BRIDGE_KIT, "water_inner", "water bypass")
    return action
