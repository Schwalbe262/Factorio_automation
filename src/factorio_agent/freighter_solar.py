"""Extend the forward solar rows using panels already aboard the freighter."""

from .crusher_deck import deliver
from .freighter_guard import AMMO, RESERVE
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
FILL = {"space-platform-foundation": 10, AMMO: 40}
_FILL_CHECK, _FILL_SEND = shipment(_CHECK, "solar_fill", FILL, "fill_delivery")
FILL_SEND = (
    """
local deck=d.freighter_solar
if not deck or deck.complete or deck.orders[2] or deck.hub~=x.hub or deck.platform~=x.platform_index
 or deck.engine~=x.engine then return failure("solar_fill_destination_changed")end
local fill=d.solar_fill
if fill and fill.loaded["space-platform-foundation"] and not fill.loaded["piercing-rounds-magazine"]then
 local count=0
 for i=1,#inv do
  local st=inv[i]
  if st.valid_for_read and st.name=="piercing-rounds-magazine" and st.quality.name=="normal"then
   if st.ammo~=prototypes.item[st.name].magazine_size then return failure("solar_partial_magazine")end
   count=count+st.count
  end
 end
 if count<REQUIRED then return failure("solar_ammo_reserve_changed")end
end
""".replace("REQUIRED", str(FILL[AMMO] + RESERVE))
    + _FILL_SEND
)
_SOLAR = (
    _FILL_CHECK
    + """
local function infill(h)
 local parts={}
 -- Work outward from the solid crusher deck to avoid sealing empty space.
 for _,y in ipairs({-7.5,-8.5})do
  for _,x in ipairs({-2.5,-1.5,.5,1.5,2.5})do
   parts[#parts+1]={name=tile,position={x=h.position.x+x,y=h.position.y+y},direction=0}
  end
 end
 return parts
end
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
 if row and not row.orders[2] and (row.fill or d.solar_fill or
  (q and q.reason=="platform_ghost_pending" and #row.orders[1]==#arrays(h)[1]
   and game.tick-(row.started or 0)>900))then
  local delivery=fill_delivery()
  if not delivery.ok then return delivery end
  if delivery.status~="succeeded" then return success{status="fill",reason="solar_infill_required"}end
  local pending=inspect_rows(row.fill,{infill(h)},h,s)
  if pending then
   pending.stage,pending.hub,pending.platform,pending.engine=4,ticket.hub,p.index,ticket.engine
   return pending
  end
 end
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
if q.stage==4 then
 local fill=row.fill or {orders={}}
 local result=order_rows(fill,infill(p.hub),{stage=1,index=q.index},p.hub,p.surface)
 if not result.ok then return result end
 row.fill=fill
 d.solar_fill.received=d.solar_fill.received or f.rockets_launched
elseif q.stage==3 then
 bind_rows(row,built)
else
 local result=order_rows(row,arrays(p.hub,row)[q.stage],q,p.hub,p.surface)
 if not result.ok then return result end
 row.started=row.started or game.tick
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
    if action.get("status") == "fill":
        return deliver(
            ex, obs, _FILL_CHECK + "return fill_delivery()", FILL, "solar_fill", "deck infill and piercing rounds"
        )
    return action
