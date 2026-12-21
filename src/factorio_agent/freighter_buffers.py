"""Paid aft storage on the two isolated propellant headers before first departure."""

from .crusher_deck import deliver
from .freighter_payload import _CHECK
from .freighter_resources import shipment
from .platform_install import proposal

KIT = {"storage-tank": 2, "space-platform-foundation": 18}
_CARGO, SEND = shipment(
    _CHECK
    + """
local pad=payload_delivery()
if not pad.ok or pad.status~="succeeded" then return failure("outbound_pad_required")end
""",
    "freighter_tank_cargo",
    KIT,
    "tank_delivery",
)
CARGO_SURVEY = _CARGO + "return tank_delivery()"
_PLAN = (
    _CARGO
    + r"""
local function tank_layout(h)
 local groups={{},{}}
 local function part(stage,name,x,y)
  table.insert(groups[stage],{name=name,direction=0,position={x=h.position.x+x,y=h.position.y+y}})
 end
 for _,side in ipairs({-1,1})do
  local x=side==1 and metered and 5.5 or side*4.5
  for j=0,2 do for i=-1,1 do part(1,tile,x+i,9.5+j)end end
  -- North-facing tanks have their north port at the west corner.
  part(2,"storage-tank",x,10.5)
 end
 return groups
end
local function buffers()
 local ticket=tank_delivery()
 if not ticket.ok then return ticket end
 if ticket.status~="succeeded" then return success{status="tank_cargo",reason="tank_delivery_required"}end
 local p=d.vulcanus_freighter.platform
 local h,s=p.hub,p.surface
 local row=d.freighter_buffers
 if row and (row.hub~=ticket.hub or row.platform~=p.index or row.engine~=ticket.engine)then
  return failure("tank_destination_changed")
 end
 local q,built=inspect_rows(row,tank_layout(h),h,s)
 if q then
  q.hub,q.platform,q.engine=h.unit_number,p.index,ticket.engine
  return q
 end
 local segments={}
 local amounts={}
 for i,t in ipairs(built[2])do
  local pipe=s.find_entity("pipe",{x=t.position.x-1,y=t.position.y-2})
  if not pipe or pipe.force~=f or not pipe.has_fluid_segment(1) or not t.has_fluid_segment(1)
   or t.get_fluid_segment_id(1)~=pipe.get_fluid_segment_id(1) then return failure("tank_header_disconnected")end
  segments[i]=t.get_fluid_segment_id(1)
  local fluid=t.get_fluid(1)
  if fluid and fluid.name~=propellants[i] then return failure("tank_propellant_mismatch")end
  amounts[i]=fluid and fluid.amount or 0
 end
 if segments[1]==segments[2] then return failure("tank_headers_joined")end
 if not row.complete then
  return success{status="ready",stage=3,index=0,hub=h.unit_number,platform=p.index,engine=ticket.engine},built
 end
 for i,n in ipairs(propellants)do
  if amounts[i]<1000 then return success{status="waiting",reason="tank_filling_"..n,amount=amounts[i]}end
 end
 return success{status="succeeded",fuel=amounts[1],oxidizer=amounts[2]}
end
"""
)
SURVEY = _PLAN + "return (buffers())"
BUILD = (
    _PLAN
    + r"""
local q,built=buffers()
if not q.ok or q.status~="ready" or x.world_id~=d.world_id or q.platform~=x.platform or q.hub~=x.hub
 or q.stage~=x.stage or q.index~=x.index or q.engine~=x.engine then return failure("tank_order_changed")end
local p=d.vulcanus_freighter.platform
local row=d.freighter_buffers or {hub=q.hub,platform=q.platform,engine=q.engine,orders={}}
if q.stage==3 then
 bind_rows(row,built)
else
 local result=order_rows(row,tank_layout(p.hub)[q.stage],q,p.hub,p.surface)
 if not result.ok then return result end
 d.freighter_tank_cargo.received=d.freighter_tank_cargo.received or f.rockets_launched
 d.freighter_buffers=row
end
return success{status="running",reason="propellant_tank_order_recorded"}
"""
)


def step(ex, obs):
    result = proposal(ex, obs, SURVEY, "freighter_buffers", "install separate fuel and oxidizer tanks")
    if result.get("status") == "tank_cargo":
        return deliver(ex, obs, CARGO_SURVEY, KIT, "freighter_tank_cargo", "aft tanks and foundations")
    return result
