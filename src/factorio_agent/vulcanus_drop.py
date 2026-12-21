"""Deliver the already launched landing pad through the freighter's native cargo hatch."""

from .freighter_route import _RESERVE
from .platform_install import proposal

_CHECK = (
    _RESERVE
    + r"""
local pad={name="cargo-landing-pad",quality="normal"}
local function landed(s)
 local found=nil
 if s then
  for _,e in pairs(s.find_entities_filtered{name="cargo-pod-container",force=f})do
   local inv=e.get_inventory(defines.inventory.chest)
   if inv and inv.get_item_count(pad)>0 then
    if found or inv.get_item_count(pad)~=1 then return nil,true end
    found=e
   end
  end
 end
 return found,false
end
local function survey()
 local planet=game.planets.vulcanus
 local p=d.vulcanus_freighter and d.vulcanus_freighter.platform
 local trip=d.freighter_payload
 if not planet or not f.technologies["planet-discovery-vulcanus"].researched
  or not p or not p.valid or not p.hub or not p.hub.valid or p.hub.force~=f
  or not trip or not trip.ordered or not trip.loaded[pad.name] or trip.platform_index~=p.index
  or trip.hub~=p.hub.unit_number or f.rockets_launched<=trip.baseline then
  return failure("vulcanus_payload_changed")
 end
 local order=d.vulcanus_pad_drop
 local hub=p.hub.get_inventory(defines.inventory.hub_main)
 local s=planet.surface
 if order then
  if not s or s.index~=order.surface or order.platform~=p.index or order.hub~=p.hub.unit_number
   or order.tick>game.tick or p.completed_trips<order.index or hub.get_item_count(pad)~=0 then
   return failure("vulcanus_drop_identity_changed")
  end
  if not order.sent then return failure("vulcanus_drop_reconcile_required")end
  if order.pod.valid then return success{status="waiting",reason="vulcanus_pod_in_flight"}end
  local built=order.receiver
  if built and built.container and built.origin and built.tick>=order.tick and built.tick<=game.tick then
   return success{status="succeeded",reason="delivered pad consumed by Vulcanus construction",
    platform=p.index,hub=order.hub,surface=s.index,container=built.container,position=built.origin,
    sent_tick=order.tick,installed_tick=built.tick,item=pad.name,count=1,unloading_verified=true}
  end
  local box,conflict=landed(s)
  if conflict or not box then return failure("vulcanus_landing_unconfirmed")end
  return success{status="succeeded",reason="landing pad received in a Vulcanus cargo pod",
   platform=p.index,hub=order.hub,surface=s.index,container=box.unit_number,position=box.position,
   sent_tick=order.tick,received_tick=game.tick,item=pad.name,count=1,unloading_verified=true}
 end
 local q=reserve()
 if not q.ok then return q end
 if q.status~="succeeded" or hub.get_item_count(pad)~=1 then return failure("vulcanus_pad_required")end
 if not p.space_location or p.space_location.name~="vulcanus" or p.speed~=0 or p.schedule.current~=2 then
  return success{status="waiting",reason="vulcanus_drop_waiting_for_orbit"}
 end
 local box,conflict=landed(s)
 if conflict or box or (s and s.count_entities_filtered{name=pad.name,force=f}>0) then
  return failure("vulcanus_receiver_already_present")
 end
 return success{status="ready",stage=1,index=p.completed_trips,platform=p.index,hub=p.hub.unit_number}
end
"""
)
SURVEY = _CHECK + "return survey()"
SEND = (
    _CHECK
    + r"""
local q=survey()
if not q.ok or q.status~="ready" or x.world_id~=d.world_id or x.stage~=1 or q.index~=x.index
 or q.platform~=x.platform or q.hub~=x.hub then return failure("vulcanus_drop_order_changed")end
local hub=d.vulcanus_freighter.platform.hub
local inv=hub.get_inventory(defines.inventory.hub_main)
local stack=inv.find_item_stack(pad)
if not stack or not stack.valid_for_read or stack.count~=1 then return failure("vulcanus_pad_stack_changed")end
local planet=game.planets.vulcanus
local pod=hub.create_cargo_pod{}
if not pod then return success{status="waiting",reason="vulcanus_hatch_busy"}end
local order={pod=pod,hub=q.hub,platform=q.platform,index=q.index,tick=game.tick}
d.vulcanus_pad_drop=order
local cargo=pod.get_inventory(defines.inventory.cargo_unit)
if not cargo or not cargo.is_empty() or not cargo[1].transfer_stack(stack,1)
 or cargo.get_item_count(pad)~=1 or inv.get_item_count(pad)~=0 then
 return failure("vulcanus_pad_transfer_unconfirmed")
end
local target=planet.surface or planet.create_surface()
order.surface=target.index
pod.cargo_pod_destination={type=defines.cargo_destination.surface,surface=target}
order.sent=true
return success{status="running",reason="vulcanus_pad_dispatched"}
"""
)


def step(ex, obs, parameters):
    return proposal(ex, obs, SURVEY, "vulcanus_drop", "send the paid landing pad to Vulcanus by cargo pod")


def proof(ex, obs, result, parameters):
    q = ex.game.query(SURVEY)
    return q if q.get("ok") and q.get("status") == "succeeded" else None
