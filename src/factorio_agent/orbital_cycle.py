"""Commission a one-time hub circuit. No external filter or recipe cycling."""

from .core.deterministic_cargo import _CARGO, _manifest
from .rocket_feed import launch_verified

KIT = {"decider-combinator": 4, "iron-plate": 100}

_BOUND = r"""
local platform=d.first_rocket_launch and d.first_rocket_launch.platform
local z=d.orbital_science
local c=d.orbital_collection and d.orbital_collection.site
local b=d.orbital_crushing
if not platform or not platform.valid or not platform.hub or not platform.hub.valid or not z or not z.unit
 or not b or not c or z.platform~=platform.index or b.platform~=platform.index or c.platform_index~=platform.index
 or z.hub~=platform.hub.unit_number then return failure("cycle_platform_changed")end
local h=platform.hub
local s=h.surface
local science=s.find_entity(z.orders[1].name,z.orders[1].position)
local crusher=s.find_entity("crusher",d.orbital_crusher.site.position)
local collector=s.find_entity("asteroid-collector",d.orbital_collector.site.position)
local arm=s.find_entity("inserter",c.position)
if not science or science.unit_number~=z.unit or science.force~=f or h.force~=f
 or (science.get_recipe() or {}).name~="space-science-pack"
 or not crusher or crusher.unit_number~=b.unit or crusher.force~=f
 or not collector or collector.force~=f or collector.unit_number~=c.collector_unit
 or not arm or arm.direction~=c.direction or arm.force~=f or arm.inserter_filter_mode~="whitelist"
 then return failure("cycle_equipment_changed")end
local store=h.get_inventory(defines.inventory.hub_main)
local function stock(n)return store.get_item_count{name=n,quality="normal"}end
local name="decider-combinator"
local tile="space-platform-foundation"
local trip=d.orbital_controls_kit
local project=d.orbital_controls
local old=d.orbital_freight
local previous=d.orbital_resupply
if not previous or not previous.ordered or previous.platform_index~=platform.index
 or f.rockets_launched<=previous.baseline or (old and (not old.ordered or f.rockets_launched<=old.baseline))
 then return failure("prior_freight_pending")end
local function plan()
 local used,tiles,orders={},{},{}
 for i=1,4 do
  local device=i<=2 and collector or crusher
  local best,score,missing,keys
  for dx=-8,8 do for dy=-8,8 do
   local p={x=h.position.x+dx+0.5,y=h.position.y+dy}
   local hub=dx^2+dy^2
   local reach=(device.position.x-p.x)^2+(device.position.y-p.y)^2
   if (i<=2 or (p.y-h.position.y)*(collector.position.y-h.position.y)>0) and hub<=64 and reach<=49 then
    local gaps,freeCells={},{}
    local valid=true
    for j=-1,0 do
     local cell={x=p.x,y=p.y+j+0.5}
     local key=cell.x..","..cell.y
     local name=s.get_tile(cell).name
     if used[key] or s.count_entities_filtered{position=cell}>0 then valid=false end
     if name=="empty-space" then gaps[#gaps+1]=cell elseif name~="space-platform-foundation" then valid=false end
     freeCells[#freeCells+1]=key
    end
    local value=100*#gaps+hub+reach
    if valid and (not score or value<score)then best,score,missing,keys=p,value,gaps,freeCells end
   end
  end end
  if not best then return nil end
  for _,key in ipairs(keys)do used[key]=true end
  for _,cell in ipairs(missing)do tiles[#tiles+1]=cell end
  orders[i]=best
 end
 return {tiles=tiles,orders=orders,paid={},units={},platform=platform.index,hub=h.unit_number}
end
local function view()
 if project and project.wired then return success{status="succeeded",platform_index=platform.index} end
 if not project then project=plan() end
 if not project or project.platform~=platform.index or project.hub~=h.unit_number then return failure("circuit_no_site") end
 if not trip or not trip.ordered then
  if stock(tile)<#project.tiles or store.count_empty_stacks()<4 then return failure("circuit_floor_or_space")end
  return success{status="cargo",platform_index=platform.index,loaded=trip and trip.loaded or {},launches=f.rockets_launched}
 end
 if trip.platform_index~=platform.index or f.rockets_launched<=trip.baseline then return failure("kit_pending")end
 if not project.floor and stock(name)<trip.before[name]+4 then return failure("kit_in_transit")end
 local function ready(slot,pos)
  return success{status="ready",platform_index=platform.index,hub=h.unit_number,slot=slot,position=pos}
 end
 for i,pos in ipairs(project.tiles)do
  if s.get_tile(pos).name~=tile then
   if project.pending==i or stock(tile)<1 then return failure("circuit_floor_pending")end
   return ready(-i,pos)
  end
 end
 if project.floor and stock(tile)>project.floor-#project.tiles then return failure("circuit_unpaid_floor")end
 for i,pos in ipairs(project.orders)do
  local e=s.find_entity(name,pos)
  if not project.paid[i]then
   if e or stock(name)<1 or not s.can_place_entity{name=name,position=pos,direction=0,force=f}then return failure("circuit_site_changed")end
   return ready(i,pos)
  end
  if not e or e.force~=f or stock(name)>=project.paid[i]or e.direction~=0 then return failure("circuit_parts_pending")end
  if project.units[i]and e.unit_number~=project.units[i]then return failure("circuit_unit_changed")end
 end
 return ready(0,h.position)
end
"""

SURVEY = _BOUND + "return view()"
SEND = (
    _BOUND
    + """
local offer=view()
if not offer.ok or offer.status~="cargo" or x.launches~=f.rockets_launched then return failure("kit_changed")end
"""
    + _CARGO.replace("PROJECT", "orbital_controls_kit").replace("MANIFEST", _manifest(KIT))
)

BUILD = (
    _BOUND
    + r"""
local q=view()
if not q.ok or q.status~="ready"or q.slot~=x.slot or q.hub~=x.hub or q.platform_index~=x.platform_index
 or q.position.x~=x.position.x or q.position.y~=x.position.y then return failure("circuit_plan_changed")end
local nodes={}
for i,pos in ipairs(project.orders)do
 if project.paid[i]then
  nodes[i]=s.find_entity(name,pos)
  project.units[i]=nodes[i].unit_number
 end
end
if q.slot~=0 then
 local part=q.slot<0 and tile or name
 local before=stock(part)
 local ghost=s.create_entity{name=q.slot<0 and "tile-ghost" or "entity-ghost",inner_name=part,position=q.position,direction=0,force=f,expires=false}
 if not ghost then return failure("circuit_ghost_rejected")end
 project.floor=project.floor or stock(tile)+(q.slot<0 and before-stock(tile) or 0)
 if q.slot<0 then project.pending=-q.slot else project.paid[q.slot]=before end
 d.orbital_controls=project
 return success{status="running",reason="circuit_part_ordered"}
end
local ids=defines.wire_connector_id
local links={}
local function link(a,ai,b,bi)
 local u=a.get_wire_connector(ai,true)
 local v=b.get_wire_connector(bi,true)
 if not u or not v or not u.can_wire_reach(v) or #u.connections>0 or #v.connections>0 then return false end
 links[#links+1]={u,v}
 return true
end
for i,e in ipairs(nodes)do
 if not link(h,ids.circuit_red,e,ids.combinator_input_red)
 or not link(e,ids.combinator_output_green,i<=2 and collector or crusher,ids.circuit_green)
 then return failure("circuit_unavailable_wire")end
end
local function item(n)return {type="item",name=n,quality="normal"}end
for i,e in ipairs(nodes)do
 local oxide=i%2==1
 local product=oxide and "ice" or "carbon"
 local other=oxide and "carbon" or "ice"
 local stem=oxide and "oxide-asteroid-" or "carbonic-asteroid-"
 local chunk=stem.."chunk"
 local conditions={{first_signal=item(product),comparator="<",constant=100}}
 local signal
 if i<=2 then
  conditions[2]={first_signal=item(chunk),comparator="<",constant=4,compare_type="and"}
  signal=item(chunk)
 else
  conditions[2]={first_signal=item(product),comparator=oxide and "≤" or "<",second_signal=item(other),compare_type="and"}
  signal={type="recipe",name=stem.."crushing",quality="normal"}
 end
 e.get_or_create_control_behavior().parameters={conditions=conditions,outputs={{signal=signal,copy_count_from_input=false,constant=1}}}
end
for _,edge in ipairs(links)do
 if not edge[1].connect_to(edge[2],false,defines.wire_origin.player)then
  for _,pair in ipairs(links)do if pair[1].is_connected_to(pair[2])then pair[1].disconnect_from(pair[2])end end
  return failure("circuit_wire_rejected")
 end
end
local source=h.get_or_create_control_behavior()
source.read_contents=true
local gather=collector.get_or_create_control_behavior()
gather.read_content=false
gather.set_filter=true
arm.use_filters=true
arm.set_filter(1,"oxide-asteroid-chunk")
arm.set_filter(2,"carbonic-asteroid-chunk")
local mill=crusher.get_or_create_control_behavior()
mill.circuit_read_contents=false
mill.circuit_set_recipe=true
project.wired=game.tick
d.orbital_controls=project
return success{status="succeeded",reason="native_asteroid_controls_connected"}
"""
)


def control(ex, obs):
    tick = obs.get("tick")
    if not launch_verified(obs) or not isinstance(tick, int) or tick < getattr(ex, "next_orbital_turn", 0):
        return None, None
    ex.next_orbital_turn = tick + 300
    state = ex.game.query(SURVEY)
    if not state.get("ok") or state.get("platform_index") != obs["launch"].get("platform_index"):
        return None, None
    if state.get("status") == "succeeded":
        if not obs.get("enabled_recipes", {}).get("electric-furnace"):
            ex.next_orbital_turn = tick + 36000
            return None, None
        from .orbital_smelting import SURVEY as iron_survey

        state = ex.game.query(iron_survey)
        if not state.get("ok") or state.get("platform_index") != obs["launch"]["platform_index"]:
            return None, None
        if state.get("status") in ("succeeded", "commissioning"):
            ex.next_orbital_turn = tick + 36000
            return None, None
    if state.get("status") == "ready":
        ex.next_orbital_turn = tick + 30
        return dict(
            type="orbital_smelter" if state.get("smelting") else "orbital_controls",
            **{k: state[k] for k in ("platform_index", "hub", "position", "slot")},
            reason="install paid native asteroid circuit",
        ), None
    return None, state if state.get("status") == "cargo" else None


def freight(ex, obs, state):
    silo, _ = ex._rocket_silo().silo(obs)
    if not silo or silo.get("unit_number") != obs["launch"].get("silo_unit_number"):
        return None
    if silo.get("rocket_silo_status") != "rocket_ready":
        result = ex._rocket_parts().step(obs, {})
        return result if result and result.get("type") else None
    from .orbital_smelting import KIT as iron_kit

    smelting = state.get("smelting")
    for item, n in (iron_kit if smelting else KIT).items():
        if (state.get("loaded") or {}).get(item):
            continue
        if obs["inventory"].get(item, 0) < n:
            if any(row.get("recipe") == item for row in obs.get("crafting_queue") or ()):
                return None
            if smelting and item == "space-platform-foundation":
                from .handlers.rocket import _foundation_steel

                action = _foundation_steel(ex, obs, orbital="orbital_smelter")
                if action:
                    return action
            result = ex._rocket_launch().supply.next(
                obs, item, n, stage="orbital_smelter" if smelting else "orbital_controls", collect_top=True
            )
            if result.get("type"):
                ex.next_orbital_turn = obs["tick"]
                return result
            return None
        break
    ex.next_orbital_turn = obs["tick"]
    return dict(
        type="orbital_smelter_kit" if smelting else "orbital_controls_kit",
        name="rocket-silo",
        position=silo["position"],
        platform_index=state["platform_index"],
        launches=state["launches"],
        reason="deliver the orbital smelter and its circuits"
        if smelting
        else "deliver the one-time circuit kit and commissioning iron",
    )
