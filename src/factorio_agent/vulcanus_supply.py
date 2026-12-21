"""Send two starter mining kits and leave one kit requested by the Vulcanus pad."""

from .core.deterministic_cargo import _CARGO, _manifest
from .freighter_guard import load_kit
from .vulcanus_receiver import _SITE

KIT = {"solar-panel": 8, "small-electric-pole": 6, "electric-mining-drill": 4, "steel-chest": 4}
LOAD = {name: 2 * count for name, count in KIT.items()}

_SUPPLY = (
    _SITE
    + r"""
local kit={KIT_ITEMS}
local function matches_kit(z)
 if not z or not z.is_manual or not z.active or z.filters_count~=#kit then return false end
 for i,item in ipairs(kit)do
  local slot=z.get_slot(i)
  if not slot or not slot.value or slot.value.name~=item.name or slot.value.quality~="normal"
   or slot.min~=item.count then return false end
 end
 return true
end
local function supply()
 local dest=receiver()
 if not dest.ok or dest.status~="succeeded" then return failure("supply_receiver_changed")end
 local route=reserve()
 if not route.ok or route.status~="succeeded" then return failure("supply_route_changed")end
 local p=d.vulcanus_freighter.platform
 local station=d.vulcanus_pad_drop.receiver.entity
 local trip=d.vulcanus_supply
 if trip and (trip.platform_index~=p.index or trip.hub~=route.hub or trip.unit~=dest.unit) then
  return failure("supply_binding_changed")
 end
 local q={status="cargo",platform_index=p.index,hub=route.hub,unit=dest.unit,launches=f.rockets_launched,index=p.completed_trips,
  loaded=trip and trip.loaded or {},home=p.space_location and p.space_location.name=="nauvis"
   and p.speed==0 and p.schedule.current==1 or false}
 if not trip or not trip.ordered then return success(q)end
 local upper=p.hub.get_inventory(defines.inventory.hub_main)
 local lower=station.get_inventory(defines.inventory.cargo_landing_pad_main)
 local sections=station.get_logistic_sections()
 if not sections then return failure("supply_sections_missing")end
 for i=1,sections.sections_count do
  local z=sections.get_section(i)
  if i~=trip.section and z.filters_count>0 then return failure("supply_foreign_request")end
 end
 if trip.section and (trip.section>sections.sections_count or not matches_kit(sections.get_section(trip.section))) then
  return failure("supply_request_changed")
 end
 q.status="waiting"
 q.reason="supply_rocket_in_transit"
 if f.rockets_launched<=trip.baseline then return success(q)end
 for _,item in ipairs(kit)do
  local id={name=item.name,quality="normal"}
  local have=lower.get_item_count(id)
  local shipped=trip.before[item.name]+2*item.count
  local aboard=upper.get_item_count(id)
  if not trip.section then
   if have~=0 then return failure("supply_pad_stock_changed")end
   if aboard<shipped then return success(q)end
  elseif have<item.count or aboard>shipped-item.count then
   q.reason="supply_pad_in_transit"
   return success(q)
  end
 end
 if not trip.section then q.status="request";q.reason="supply_aboard";return success(q),sections end
 if p.completed_trips<=trip.departure then
  q.reason="supply_vulcanus_trip_pending"
  return success(q)
 end
 q.status="succeeded";q.reason="starter mining kit received at Vulcanus";q.section=trip.section
 return success(q)
end
""".replace("KIT_ITEMS", _manifest(KIT))
)
SURVEY = _SUPPLY + "local q=supply() return q"
ACT = (
    _SUPPLY
    + r"""
local q,sections=supply()
if not q.ok or x.world_id~=d.world_id or x.platform_index~=q.platform_index or x.unit~=q.unit or x.index~=q.index
 or x.hub~=q.hub or x.launches~=q.launches or x.stage~=q.status then return failure("supply_order_changed")end
if q.status=="request" then
 local z=sections.add_section()
 if not z then return failure("supply_section_unavailable")end
 for i,item in ipairs(kit)do
  z.set_slot(i,{value={type="item",name=item.name,quality="normal",comparator="="},min=item.count})
 end
 if not matches_kit(z) then sections.remove_section(z.index);return failure("supply_slots_rejected")end
 d.vulcanus_supply.section=z.index
 return success{status="running",reason="supply_request_installed"}
end
if q.status~="cargo" or not q.home then return failure("supply_freighter_departed")end
"""
    + _CARGO.replace("d.first_rocket_launch", "d.vulcanus_freighter")
    .replace("PROJECT", "vulcanus_supply")
    .replace("MANIFEST", _manifest(LOAD))
    .replace("trip or {loaded={}", "trip or {hub=x.hub,unit=x.unit,loaded={}")
    .replace("trip.ordered=true", "trip.ordered=true;trip.departure=p.completed_trips")
)


def step(ex, obs, parameters):
    q = ex.game.query(SURVEY)
    if not q.get("ok"):
        return dict(status="blocked", reason=q["reason"])
    if q["status"] == "request":
        return dict(
            type="vulcanus_supply",
            stage="request",
            world_id=obs["world_id"],
            unit=q["unit"],
            hub=q["hub"],
            platform_index=q["platform_index"],
            launches=q["launches"],
            index=q["index"],
            reason="keep one mining kit requested at Vulcanus",
        )
    if q["status"] == "cargo":
        # A staged item at the head of the manifest must not hide later
        # shortages during the flight. Loading itself stays in manifest order.
        kit = LOAD if q["home"] else {k: n for k, n in LOAD.items() if obs["inventory"].get(k, 0) < n}
        action = load_kit(ex, obs, q, kit, "vulcanus_supply", "launch two Vulcanus mining kits")
        if action.get("type") == "vulcanus_supply":
            if not q["home"]:
                return dict(status="waiting", reason="supply_waiting_for_nauvis")
            action.update(unit=q["unit"], stage="cargo", index=q["index"])
        return action
    return dict(status=q["status"], reason=q["reason"], evidence=q)


def proof(ex, obs, result, parameters):
    q = ex.game.query(SURVEY)
    return q if q.get("ok") and q.get("status") == "succeeded" else None
