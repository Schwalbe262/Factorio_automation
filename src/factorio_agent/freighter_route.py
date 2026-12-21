"""Commission a native two-stop schedule and witness a loaded round trip."""

from . import freighter_rebuild
from . import freighter_buffers
from .freighter_resources import shipment
from .crusher_deck import deliver
from .platform_install import proposal

SPARES = {"space-platform-foundation": 45, "repair-pack": 10}
_SPARES, SEND = shipment(
    freighter_buffers._PLAN
    + """
local storage=buffers()
if not storage.ok then return storage end
if storage.status~="succeeded" then return success{status="buffers",reason=storage.reason or "install_tanks"}end
""",
    "freighter_spares",
    SPARES,
    "spares_delivery",
)
SPARES_SURVEY = _SPARES + "return spares_delivery()"

_ROUTE = (
    """
local function departure()
"""
    + _SPARES
    + r"""
 local delivery=spares_delivery()
 if not delivery.ok then return delivery end
 if delivery.status~="succeeded" then return success{status="supply",reason="freighter_spares_required"}end
 local fuel=propellant()
 if fuel.fuel<950 or fuel.oxidizer<950 then
  return success{status="waiting",reason="freighter_topping_up_thruster"}
 end
 return delivery
end
local existing=d.freighter_route
local refitted=existing and existing.reserve==1000
local minimum=refitted and 1000 or (existing and not existing.reserve and 120 or 600)
local reserves={{"firearm-magazine",minimum},{"iron-ore",60},{"carbon",20},{"ice",10}}
local inbound=refitted and 475 or 360
local function stop(name,return_stock)
 local waits={{type="time",ticks=7200,compare_type="and"}}
 for _,r in ipairs(reserves)do
  local required=(name=="vulcanus" and r[1]=="firearm-magazine") and return_stock or r[2]
  waits[#waits+1]={type="item_count",compare_type="and",
   condition={first_signal={type="item",name=r[1],quality="normal"},comparator=">",constant=required-1}}
 end
 return {station=name,allows_unloading=true,wait_conditions=waits}
end
local function itinerary(return_stock)
 local threshold=return_stock or (existing and (existing.return_stock or minimum)) or inbound
 return {current=1,records={stop("nauvis"),stop("vulcanus",threshold)}}
end
local function matches(schedule,return_stock)
 if not schedule or #schedule.records~=2 then return false end
 for i,expected in ipairs(itinerary(return_stock).records)do
  local actual=schedule.records[i]
  if actual.station~=expected.station or actual.temporary or actual.created_by_interrupt
   or not actual.allows_unloading or #actual.wait_conditions~=#expected.wait_conditions then return false end
  for j,w in ipairs(expected.wait_conditions)do
   local a=actual.wait_conditions[j]
   if a.type~=w.type or a.compare_type~="and" then return false end
   if j==1 then
    if a.ticks~=w.ticks then return false end
   else
    local c=a.condition
    if not c or not c.first_signal or c.first_signal.name~=w.condition.first_signal.name or c.second_signal
     or c.comparator~=">" or c.constant~=w.condition.constant then return false end
   end
  end
 end
 return true
end
local function ship_state(p)
 local guns,loaded,kills,damage=0,0,0,0
 local hardware={}
 local workshop=false
 for _,e in pairs(p.surface.find_entities_filtered{force=f})do
  local n=e.name
  if n=="gun-turret" then
   local inv=e.get_inventory(defines.inventory.turret_ammo)
   guns=guns+1
   if inv.get_item_count{name="firearm-magazine",quality="normal"}+
      inv.get_item_count{name="piercing-rounds-magazine",quality="normal"}>0 then loaded=loaded+1 end
   kills=kills+e.kills
   damage=damage+e.damage_dealt
  elseif n=="assembling-machine-2" then
   local recipe=e.get_recipe()
   if recipe and recipe.name=="firearm-magazine" then workshop=true end
  end
  if n~="entity-ghost" and n~="tile-ghost" then hardware[n]=(hardware[n] or 0)+1 end
 end
 return {guns=guns,loaded=loaded,kills=kills,damage=damage,hardware=hardware,workshop=workshop,
  damaged_tiles=#p.damaged_tiles,ammo=p.hub.get_inventory(defines.inventory.hub_main).get_item_count{name="firearm-magazine",quality="normal"}}
end
local function readiness(ship,baseline)
 if ship.guns<4 or ship.loaded<4 then return "freighter_battery_reloading" end
 if not ship.workshop or not ship.hardware["electric-furnace"] or not ship.hardware["crusher"]
  or not ship.hardware["asteroid-collector"] or not ship.hardware.thruster then return "freighter_production_incomplete" end
 if ship.damaged_tiles>0 then return "freighter_deck_repair_pending" end
 if baseline then
  for name,n in pairs(baseline.hardware)do
   if (ship.hardware[name] or 0)<n then return "freighter_repair_pending_"..name end
  end
 end
end
local function route()
 local p=d.vulcanus_freighter and d.vulcanus_freighter.platform
 local b=d.freight_rebuild
 if b and not b.complete then
  return success{status="rebuilding",reason="replacement_commissioning",stage=b.stage,prior=b.prior,
   platform=p and p.valid and p.index,hub=p and p.valid and p.hub and p.hub.valid and p.hub.unit_number}
 end
 local row=d.freighter_route
 if not p or not p.valid or not p.hub or not p.hub.valid or p.hub.force~=f
  or not f.technologies["planet-discovery-vulcanus"].researched
  or (row and (row.platform~=p.index or row.hub~=p.hub.unit_number or p.completed_trips<row.baseline))then
  return failure("route_ship_changed")
 end
 local inv=p.hub.get_inventory(defines.inventory.hub_main)
 local function count(n)return inv.get_item_count{name=n,quality="normal"}end
 local function ready(stage)
  return success{status="ready",stage=stage,index=p.completed_trips,platform=p.index,hub=p.hub.unit_number}
 end
 local location=p.space_location and p.space_location.name
 if not row then
  for _,name in ipairs({"physical-projectile-damage-5","weapon-shooting-speed-4"})do
   if not f.technologies[name] or not f.technologies[name].researched then
    return success{status="waiting",reason="route_research_"..name}
   end
  end
  local paid=departure()
  if not paid.ok or paid.status~="succeeded" then return paid end
  if #p.damaged_tiles>0 then return failure("freighter_deck_damaged")end
  for _,e in pairs(p.surface.find_entities_filtered{force=f})do
   if e.health and e.health<e.max_health then return failure("freighter_equipment_damaged")end
  end
  for _,r in ipairs(reserves)do
   if count(r[1])<r[2] then return success{status="waiting",reason="route_stock_"..r[1]}end
  end
  local reason=readiness(ship_state(p))
  if reason then return success{status="waiting",reason=reason}end
  return ready(1)
 end
 if p.paused or (row.return_stock and row.return_stock~=inbound) or not matches(p.schedule) then return failure("freighter_schedule_changed")end
 local trips=p.completed_trips-row.baseline
 if not b and not row.reserve and location=="vulcanus" and row.visit==p.completed_trips and trips==1
  and count("cargo-landing-pad")>0 and count("space-platform-foundation")==0 and count("firearm-magazine")<120
  and p.surface.count_entities_filtered{name="crusher",force=f}==0
  and p.surface.count_entities_filtered{type="tile-ghost",force=f}>=50
  and d.first_rocket_launch and d.first_rocket_launch.platform~=p then return ready(3)end
 if not row.visit and location=="vulcanus" and trips>=1 then
  if count("cargo-landing-pad")<1 then return failure("outbound_pad_missing")end
  return ready(2)
 end
 if row.reserve==600 and not row.return_stock and row.departure and row.arrival and trips==1
  and row.visit==p.completed_trips and location=="vulcanus" and p.speed==0 and p.schedule.current==2
  and count("firearm-magazine")>=inbound and not readiness(ship_state(p),row.departure) then
  return ready(4)
 end
 if row.visit and location=="nauvis" and p.completed_trips>row.visit then
  local ship=ship_state(p)
  local reason=readiness(ship,row.departure)
  if reason then return success{status="waiting",reason=reason,ship=ship,trips=trips}end
  return success{status="succeeded",reason="loaded Vulcanus orbit visit and armed return to Nauvis",
   platform=p.index,hub=row.hub,trips=trips,visit_tick=row.tick,return_tick=game.tick,
   departure=row.departure,arrival=row.arrival,ship=ship,unloading_verified=false}
 end
 return success{status="waiting",reason=row.visit and "freighter_return" or "freighter_outbound",
  location=location,trips=trips}
end
"""
)
SURVEY = _ROUTE + "return route()"
BUILD = (
    _ROUTE
    + r"""
local q=route()
if not q.ok or q.status~="ready" or x.world_id~=d.world_id or x.stage~=q.stage or x.index~=q.index
 or x.platform~=q.platform or x.hub~=q.hub then return failure("freighter_route_order_changed")end
local p=d.vulcanus_freighter.platform
if q.stage==1 then
 p.schedule=itinerary()
 if not matches(p.schedule)then
  p.paused=true
  return failure("freighter_schedule_rejected")
 end
 d.freighter_route={platform=p.index,hub=q.hub,baseline=q.index,started=game.tick,reserve=minimum,return_stock=inbound,departure=ship_state(p)}
 p.paused=false
elseif q.stage==4 then
 local schedule=p.schedule
 schedule.records[2].wait_conditions[2].condition.constant=inbound-1
 p.schedule=schedule
 if not matches(p.schedule,inbound) or p.schedule.current~=2 then
  p.paused=true
  return failure("freighter_return_schedule_rejected")
 end
 d.freighter_route.return_stock=inbound
elseif q.stage==3 then
"""
    + freighter_rebuild.ARCHIVE
    + r"""
else
 d.freighter_route.arrival=ship_state(p)
 d.freighter_route.visit=q.index
 d.freighter_route.tick=game.tick
end
return success{status="running",reason="freighter_route_recorded"}
"""
)


def proof(ex, obs, result, parameters):
    q = ex.game.query(SURVEY)
    return q if q.get("ok") and q.get("status") == "succeeded" else None


def step(ex, obs, parameters):
    result = proposal(ex, obs, SURVEY, "freighter_route", "commission and verify the native Vulcanus freight route")
    if result.get("status") == "rebuilding":
        return freighter_rebuild.step(ex, obs, result["evidence"])
    if result.get("status") == "buffers":
        return freighter_buffers.step(ex, obs)
    if result.get("status") == "supply":
        return deliver(
            ex, obs, SPARES_SURVEY, SPARES, "freighter_spares", "freighter replacement tiles and repair packs"
        )
    return result


# The first return used 359 yellow magazines after the launch supply of
# piercing rounds ran out. Subsequent legs rely on hub production alone.
_RESERVE = (
    _ROUTE
    + r"""
local function reserve()
 local row=d.freighter_route
 local w=d.freighter_workshop
 local p=d.vulcanus_freighter and d.vulcanus_freighter.platform
 if not row or not row.visit or not row.arrival or not row.departure or not p or not p.valid
  or not p.hub or not p.hub.valid or p.hub.force~=f or p.index~=row.platform or p.hub.unit_number~=row.hub
  or p.completed_trips<=row.visit or not w or not w.complete or w.hub~=row.hub or w.platform~=row.platform
  or not w.orders[2] or not w.orders[2][1] then return failure("reserve_return_changed")end
 if p.paused or not matches(p.schedule) or row.reserve~=minimum or row.return_stock~=inbound then
  return failure("reserve_itinerary_changed")end
 local t=w.orders[2][1]
 local arm=p.surface.find_entity("fast-inserter",{x=t.x,y=t.y})
 if not arm or arm.force~=f or arm.unit_number~=t.unit or arm.pickup_target~=p.hub then
  return failure("reserve_input_changed")end
 local cb=arm.get_control_behavior()
 local c=cb and cb.circuit_condition
 c=c and (c.condition or c)
 local id=defines.wire_connector_id.circuit_red
 local wire=arm.get_wire_connector(id,false)
 local filter=arm.get_filter(1)
 if not wire or not wire.is_connected_to(p.hub.get_wire_connector(id,false)) or not arm.use_filters
  or not filter or filter.name~="iron-ore" or not cb or not cb.circuit_enable_disable or not c
  or not c.first_signal or c.first_signal.name~="firearm-magazine" or c.second_signal
  or c.comparator~="<" or c.constant~=(refitted and 1050 or 650) then return failure("reserve_circuit_changed")end
 if refitted then return success{status="succeeded",reason="native yellow ammunition reserves installed",
  platform=p.index,hub=row.hub,production_limit=c.constant,outbound=minimum,inbound=inbound}end
 if not p.space_location or p.space_location.name~="nauvis" or p.speed~=0 or p.schedule.current~=1 then
  return success{status="waiting",reason="reserve_park_at_nauvis"}end
 local ship=ship_state(p)
 local reason=readiness(ship,row.departure)
 if reason then return success{status="waiting",reason=reason}end
 local inv=p.hub.get_inventory(defines.inventory.hub_main)
 if inv.get_insertable_count("firearm-magazine")+ship.ammo<1050 then
  return success{status="waiting",reason="reserve_hub_space_required"}end
 return success{status="ready",stage=1,index=p.completed_trips,platform=p.index,hub=row.hub},cb
end
"""
)
RESERVE_SURVEY = _RESERVE + "local q=reserve() return q"
REFIT = (
    _RESERVE
    + r"""
local q,cb=reserve()
if not q.ok or q.status~="ready" or x.world_id~=d.world_id or x.platform~=q.platform or x.hub~=q.hub
 or x.index~=q.index or x.stage~=1 then return failure("reserve_order_changed")end
local p=d.vulcanus_freighter.platform
local schedule=p.schedule
schedule.records[1].wait_conditions[2].condition.constant=999
schedule.records[2].wait_conditions[2].condition.constant=474
cb.circuit_condition={first_signal={type="item",name="firearm-magazine",quality="normal"},comparator="<",constant=1050}
p.schedule=schedule
local c=cb.circuit_condition
c=c and (c.condition or c)
if not c or c.constant~=1050 or p.schedule.current~=1
 or p.schedule.records[1].wait_conditions[2].condition.constant~=999
 or p.schedule.records[2].wait_conditions[2].condition.constant~=474 then
 p.paused=true
 return failure("reserve_setting_rejected")
end
d.freighter_route.reserve=1000
d.freighter_route.return_stock=475
return success{status="running",reason="reserve_circuit_and_schedule_updated"}
"""
)


def reserve_step(ex, obs, parameters):
    return proposal(
        ex, obs, RESERVE_SURVEY, "freighter_reserve", "set native ammunition limits for repeat freight trips"
    )


def reserve_proof(ex, obs, result, parameters):
    q = ex.game.query(RESERVE_SURVEY)
    return q if q.get("ok") and q.get("status") == "succeeded" else None


# Witness two consecutive stops without changing the native schedule or the ship.
REPEAT_SURVEY = (
    _RESERVE
    + r"""
local q=reserve()
if not q.ok then return q end
if q.status~="succeeded" then return failure("repeat_reserve_not_installed")end
local p=d.vulcanus_freighter.platform
local row=d.freighter_route
local stop=p.space_location and p.space_location.name
if p.speed~=0 or not stop then
 return success{status="waiting",reason="repeat_freighter_in_transit"}
end
if p.completed_trips<row.visit+2 then return success{status="waiting",reason="repeat_vulcanus_visit_required"}end
local away=stop=="vulcanus"
if (not away and stop~="nauvis") or p.schedule.current~=(away and 2 or 1)
 or (p.completed_trips-row.visit)%2~=(away and 0 or 1) then
 return failure("repeat_stop_changed")
end
local ship=ship_state(p)
local reason=readiness(ship,row.departure)
if reason then return success{status="waiting",reason=reason}end
local inv=p.hub.get_inventory(defines.inventory.hub_main)
return success{status="observed",platform=p.index,hub=q.hub,stop=stop,tick=game.tick,
 index=p.completed_trips,first_visit=row.visit,ammo=ship.ammo,loaded=ship.loaded,
 kills=ship.kills,pads=inv.get_item_count{name="cargo-landing-pad",quality="normal"}}
"""
)


def _repeat(ex, obs, *, record):
    from pathlib import Path
    from .core.deterministic_state import _atomic_json
    from .gas_link_build import _read

    q = ex.game.query(REPEAT_SURVEY)
    if not q.get("ok"):
        return dict(status="blocked", reason=q["reason"])
    if q["status"] != "observed":
        return dict(status="waiting", reason=q["reason"])
    path = Path(ex.game.cfg.runtime_dir) / "freighter-repeat.json"
    visit = _read(path)
    q = dict(q, world_id=obs["world_id"], catalog_fingerprint=ex.catalog.fingerprint)
    if visit and (
        any(visit.get(k) != q[k] for k in ("world_id", "catalog_fingerprint", "platform", "hub", "first_visit"))
        or visit.get("stop") != "vulcanus"
        or visit["index"] > q["index"]
        or visit["tick"] > q["tick"]
    ):
        return dict(status="blocked", reason="repeat_freighter_identity_changed")
    if q["stop"] == "vulcanus":
        if record and (not visit or visit["index"] != q["index"]):
            _atomic_json(path, q)
        return dict(status="waiting", reason="repeat_freighter_return", evidence=q)
    if not visit or q["index"] != visit["index"] + 1 or q["tick"] <= visit["tick"]:
        return dict(status="waiting", reason="repeat_vulcanus_visit_required")
    return dict(
        status="succeeded",
        reason="armed repeat stop at Vulcanus and consecutive return to Nauvis",
        evidence=dict(visit=visit, home=q, unloading_verified=False),
    )


def repeat_step(ex, obs, parameters):
    return _repeat(ex, obs, record=True)


def repeat_proof(ex, obs, result, parameters):
    current = _repeat(ex, obs, record=False)
    return current.get("evidence") if current["status"] == "succeeded" else None
