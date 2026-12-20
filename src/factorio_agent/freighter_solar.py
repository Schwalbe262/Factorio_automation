"""Extend the forward solar rows using panels already aboard the freighter."""

from .crusher_deck import deliver
from .freighter_propellant import _PLAN
from .freighter_resources import shipment
from .platform_install import proposal

# The solar deck uses 900 kg. Reserve the remaining 100 kg for the hub-fed
# ammunition workshop so its machines travel without another rocket.
KIT = {
    "electric-furnace": 1,
    "assembling-machine-2": 1,
    "fast-inserter": 3,
    "space-platform-foundation": 45,
}
_READY = (
    _PLAN
    + """
local fuel=propellant()
if not fuel.ok or fuel.status~="succeeded" then return failure("freighter_propellant_required")end
"""
)
_CHECK, SEND = shipment(_READY, "solar_cargo", KIT, "solar_delivery")
_SOLAR = (
    _CHECK
    + """
local function arrays(h,row)
 local groups={{},{}}
 local offsets={-1.5,-7.5,7.5,-10.5,10.5}
 row=row or d.freighter_solar
 if row and row.extra then offsets[6]=1.5 end
 for _,x in ipairs(offsets)do
  local cx,cy=h.position.x+x,h.position.y-10.5
  for dx=-1,1 do for dy=-1,1 do
   table.insert(groups[1],{name=tile,position={x=cx+dx,y=cy+dy},direction=0})
  end end
  table.insert(groups[2],{name="solar-panel",position={x=cx,y=cy},direction=0})
 end
 return groups
end
local function can_extend(h,s)
 local inv=h.get_inventory(defines.inventory.hub_main)
 if inv.get_item_count{name=tile,quality="normal"}<54 or
  inv.get_item_count{name="solar-panel",quality="normal"}<6 then return false end
 for dx=0,2 do for dy=10,12 do
  if s.get_tile({x=h.position.x+dx+.5,y=h.position.y-dy+.5}).name~="empty-space" then return false end
 end end
 return true
end
local function solar()
 local ticket=solar_delivery()
 if not ticket.ok then return ticket end
 if ticket.status~="succeeded" then return success{status="shipment",reason="solar_deck_required"}end
 local p=d.vulcanus_freighter.platform
 local h,s=p.hub,p.surface
 local row=d.freighter_solar
 if row and (row.hub~=ticket.hub or row.platform~=p.index or row.engine~=ticket.engine)then
  return failure("solar_destination_changed")
 end
 local q,built=inspect_rows(row,arrays(h),h,s)
 if q then
  q.hub,q.platform,q.engine=ticket.hub,p.index,ticket.engine
  return q
 end
 local plant=s.find_entity("chemical-plant",propellant_layout(h)[2][1].position)
 local grid=plant and plant.electric_network_id
 if not grid then return failure("solar_consumer_missing")end
 for _,panel in ipairs(built[2])do
  if panel.electric_network_id~=grid or not panel.is_connected_to_electric_network()then
   return failure("solar_panel_disconnected")
  end
  if panel.status~=defines.entity_status.working then return success{status="waiting",reason="solar_startup"}end
 end
 if not row.complete then
  return success{status="ready",stage=3,index=0,hub=ticket.hub,platform=p.index,engine=ticket.engine},built
 end
 return success{status="succeeded",reason="forward solar panels power the propellant grid",
  panels=#built[2],network=grid,platform=p.index,hub=ticket.hub}
end
"""
)
SURVEY = _SOLAR + "return (solar())"
BUILD = (
    _SOLAR
    + """
local q,built=solar()
if not q.ok or q.status~="ready" or x.world_id~=d.world_id or x.platform~=q.platform or x.hub~=q.hub
 or x.engine~=q.engine or x.stage~=q.stage or x.index~=q.index then return failure("solar_order_changed")end
local p=d.vulcanus_freighter.platform
local row=d.freighter_solar or {hub=q.hub,platform=q.platform,engine=q.engine,orders={},extra=can_extend(p.hub,p.surface)}
if q.stage==3 then
 bind_rows(row,built)
else
 local result=order_rows(row,arrays(p.hub,row)[q.stage],q,p.hub,p.surface)
 if not result.ok then return result end
 d.solar_cargo.received=d.solar_cargo.received or f.rockets_launched
 d.freighter_solar=row
end
return success{status="running",reason="solar_installation_recorded"}
"""
)


def proof(ex, obs, result, parameters):
    q = ex.game.query(SURVEY)
    return q if q.get("ok") and q.get("status") == "succeeded" else None


def step(ex, obs, parameters):
    action = proposal(ex, obs, SURVEY, "freighter_solar", "power the propellant grid")
    if action.get("status") == "shipment":
        return deliver(ex, obs, _CHECK + "return solar_delivery()", KIT, "solar_cargo", "solar deck and ammo workshop")
    return action
