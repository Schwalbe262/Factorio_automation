"""Rebuild the aft solar strip as an ore-to-magazine line with a hub stock limit."""

from .freighter_solar import _SOLAR
from .platform_install import proposal

_PLAN = (
    _SOLAR
    + r"""
local ammo="firearm-magazine"
local function shop_layout(h)
 local function part(name,x,y,dir)
  return {name=name,position={x=h.position.x+x,y=h.position.y+y},direction=dir or 0}
 end
 return {
  {part("electric-furnace",-3.5,6.5),part("assembling-machine-2",.5,6.5)},
  {part("fast-inserter",-3.5,4.5),part("fast-inserter",-1.5,6.5,12),part("fast-inserter",.5,4.5,8)}
 }
end
local function workshop()
 local power=solar()
 if not power.ok or power.status~="succeeded" then return failure("workshop_solar_required")end
 local p=d.vulcanus_freighter.platform
 local h,s=p.hub,p.surface
 local inv=h.get_inventory(defines.inventory.hub_main)
 local function stock(n)return inv.get_item_count{name=n,quality="normal"}end
 local row=d.freighter_workshop
 if row and (row.platform~=p.index or row.hub~=h.unit_number)then return failure("workshop_hub_changed")end
 local function ready(stage,index)
  return success{status="ready",stage=stage,index=index,platform=p.index,hub=h.unit_number}
 end
 local groups=shop_layout(h)
 if not row or not row.orders[1] then
  if stock("electric-furnace")<1 or stock("assembling-machine-2")<1 or stock("fast-inserter")<3
   or not f.recipes[ammo] or not f.recipes[ammo].enabled then return failure("workshop_kit_missing")end
  for i,v in ipairs(groups[1])do
   local e=s.find_entity("solar-panel",v.position)
   local old=row and row.retired[i]
   if not old then
    if not e or e.force~=f or e.quality.name~="normal" or e.electric_network_id~=power.network
     or e.to_be_deconstructed()then return failure("workshop_panel_changed")end
    local replacement=arrays(h)[2][i]
    return ready(0,i),e,{position=replacement.position,unit=d.freighter_solar.orders[2][i].unit}
   end
   if e then
    if e.unit_number~=old or not e.to_be_deconstructed()then return failure("workshop_removal_changed")end
    return success{status="waiting",reason="workshop_panel_return_pending"}
   end
   if stock("solar-panel")<row.before+i then return failure("workshop_panel_return_unverified")end
  end
 end
 local q,built=inspect_rows(row,groups,h,s)
 if q then q.platform,q.hub=p.index,h.unit_number return q end
 local furnace,machine=built[1][1],built[1][2]
 local feed,transfer,out=built[2][1],built[2][2],built[2][3]
 if feed.pickup_target~=h or feed.drop_target~=furnace or transfer.pickup_target~=furnace
  or transfer.drop_target~=machine or out.pickup_target~=machine or out.drop_target~=h then
  return failure("workshop_alignment_changed")
 end
 if not row.complete then return ready(3,0),built end
 local cb=feed.get_control_behavior()
 local c=cb and cb.circuit_condition
 c=c and (c.condition or c)
 local id=defines.wire_connector_id.circuit_red
 local wire=feed.get_wire_connector(id,false)
 local filter=feed.get_filter(1)
 local recipe=machine.get_recipe()
 if not wire or not wire.is_connected_to(h.get_wire_connector(id,false)) or not cb or not cb.circuit_enable_disable
  or not c or not c.first_signal or c.first_signal.name~=ammo or c.comparator~="<" or c.constant~=650
  or not feed.use_filters or not filter or filter.name~="iron-ore" or not recipe or recipe.name~=ammo then
  return failure("workshop_control_changed")
 end
 if furnace.products_finished<=row.plates or machine.products_finished<=row.magazines or stock(ammo)<=row.stock then
  return success{status="waiting",reason="workshop_first_magazine_pending"}
 end
 return success{status="succeeded",reason="onboard ore smelted and magazines returned to hub",
  plates=furnace.products_finished-row.plates,magazines=machine.products_finished-row.magazines,stock=stock(ammo)}
end
"""
)
SURVEY = _PLAN + "return (workshop())"
BUILD = (
    _PLAN
    + r"""
local q,built,replacement=workshop()
if not q.ok or q.status~="ready" or x.world_id~=d.world_id or q.hub~=x.hub or q.platform~=x.platform
 or q.stage~=x.stage or q.index~=x.index then return failure("workshop_order_changed")end
local p=d.vulcanus_freighter.platform
local h=p.hub
local inv=h.get_inventory(defines.inventory.hub_main)
local row=d.freighter_workshop or {platform=p.index,hub=h.unit_number,orders={},retired={},replacements={},
 before=inv.get_item_count{name="solar-panel",quality="normal"}}
if q.stage==0 then
 local old=built.unit_number
 if not built.order_deconstruction(f)then return failure("workshop_panel_order_rejected")end
 row.retired[q.index]=old
 row.replacements[old]=replacement
elseif q.stage==3 then
 local furnace,machine,feed=built[1][1],built[1][2],built[2][1]
 local id=defines.wire_connector_id.circuit_red
 local a,b=feed.get_wire_connector(id,true),h.get_wire_connector(id,false)
 if machine.get_recipe() or not a or not b or #a.connections>0 or not a.can_wire_reach(b)
  or not a.connect_to(b,false,defines.wire_origin.player)then return failure("workshop_wire_rejected")end
 row.plates,row.magazines=furnace.products_finished,machine.products_finished
 row.stock=inv.get_item_count{name=ammo,quality="normal"}
 machine.set_recipe(ammo)
 feed.use_filters=true
 feed.set_filter(1,"iron-ore")
 local cb=feed.get_or_create_control_behavior()
 cb.circuit_condition={first_signal={type="item",name=ammo,quality="normal"},comparator="<",constant=650}
 cb.circuit_enable_disable=true
 bind_rows(row,built)
else
 local result=order_rows(row,shop_layout(h)[q.stage],q,h,p.surface)
 if not result.ok then return result end
end
d.freighter_workshop=row
return success{status="running",reason="workshop_conversion_recorded"}
"""
)


def proof(ex, obs, result, parameters):
    q = ex.game.query(SURVEY)
    return q if q.get("ok") and q.get("status") == "succeeded" else None


def step(ex, obs, parameters):
    return proposal(ex, obs, SURVEY, "freighter_workshop", "smelt asteroid iron and make ammunition aboard")
