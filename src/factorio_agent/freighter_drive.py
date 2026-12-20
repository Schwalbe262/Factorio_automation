"""Ship one deck load and commission a native thruster aft of the solar panel."""

from .core.deterministic_cargo import _CARGO, _manifest
from .freighter_guard import load_kit
from .freighter_thruster import _CHECK

KIT = {"space-platform-foundation": 50}
_PLAN = (
    _CHECK
    + r"""
local function deck_position(center,i)
 return {x=center.x+({-.5,.5,-1.5,1.5})[(i-1)%4+1],y=center.y+math.floor((i-1)/4)-2}
end
local function mount()
 local delivery=inspect_drive()
 if not delivery.ok then return delivery end
 if delivery.status~="succeeded" then return failure("drive_delivery_unverified")end
 local p=d.vulcanus_freighter.platform
 local h,s=p.hub,p.surface
 local row=d.freighter_deck
 if row and (row.platform_index~=p.index or row.hub~=h.unit_number) then return failure("drive_destination_changed")end
 if not row or not row.ordered then
  return success{status="cargo",platform_index=p.index,hub=h.unit_number,launches=f.rockets_launched,loaded=row and row.loaded or {}}
 end
 local store=h.get_inventory(defines.inventory.hub_main)
 local tile="space-platform-foundation"
 local function count(n)return store.get_item_count{name=n,quality="normal"}end
 if not row.orders and (f.rockets_launched<=row.baseline or count(tile)<row.before[tile]+50) then
  return success{status="waiting",reason="drive_deck_in_transit"}
 end
 local center={x=h.position.x,y=h.position.y+10.5}
 local engine
 for i=1,21 do
  local name=i==21 and "thruster" or tile
  local pos=i==21 and center or deck_position(center,i)
  local order=row.orders and row.orders[i]
  local ground=s.get_tile(pos).name
  if i==21 then engine=s.find_entity(name,pos)end
  if not order then
   if (i<=20 and ground~="empty-space") or (i==21 and (engine or
    not s.can_place_entity{name=name,position=pos,direction=0,force=f}))then return failure("drive_footprint_changed")end
   if count(name)<1 then return failure("drive_stock_missing")end
   return success{status="ready",slot=i,part=name,position=pos,center=center,before=count(name),platform_index=p.index,hub=h.unit_number}
  end
  if order.position.x~=pos.x or order.position.y~=pos.y then return failure("drive_layout_changed")end
  if (i<=20 and ground~=tile) or (i==21 and not engine) or (not row.unit and i==#row.orders and count(name)>=order.before) then
   if i<=20 and row.batch and i>=row.batch and #row.orders<=20 and count(tile)>=row.orders[#row.orders].before then
    return success{status="waiting",reason="drive_ghost_pending"}
   end
   if row.unit or i<#row.orders then return failure("drive_equipment_lost")end
   return success{status="waiting",reason="drive_ghost_pending"}
  end
 end
 if engine.force~=f or engine.quality.name~="normal" or (row.unit and engine.unit_number~=row.unit) then
  return failure("drive_identity_changed")
 end
 return success{status=row.unit and "succeeded" or "ready",slot=0,position=center,unit=engine.unit_number,
  hub=h.unit_number,platform_index=p.index,reason="aft thruster installed"}
end
"""
)
SURVEY = _PLAN + "return mount()"
ACT = (
    _PLAN
    + r"""
local q=mount()
if not q.ok or x.world_id~=d.world_id or x.platform_index~=q.platform_index or x.hub~=q.hub then
 return failure("drive_order_changed")
end
if q.status=="ready" and q.slot==x.slot and x.position.x==q.position.x and x.position.y==q.position.y then
 local row=d.freighter_deck
 if q.slot==0 then
  if x.unit~=q.unit then return failure("drive_identity_changed")end
  row.unit=q.unit
 else
  local s=d.vulcanus_freighter.platform.surface
  local last=q.slot==21 and 21 or math.min(20,q.slot+q.before-1)
  for i=q.slot,last do
   local pos=i==21 and q.position or deck_position(q.center,i)
   if i<=20 and s.get_tile(pos).name~="empty-space" then break end
   local ghost=s.create_entity{name=i<=20 and "tile-ghost" or "entity-ghost",inner_name=q.part,
    position=pos,direction=0,force=f,expires=false}
   if not ghost then
    if i==q.slot then return failure("drive_ghost_rejected")end
    break
   end
   row.orders=row.orders or {}
   row.batch=q.slot
   row.orders[i]={position=pos,before=q.before-(i-q.slot)}
  end
 end
 return success{status="running",reason="drive_order_recorded"}
end
if q.status~="cargo" or x.slot or x.launches~=q.launches then return failure("drive_cargo_changed")end
"""
    + _CARGO.replace("d.first_rocket_launch", "d.vulcanus_freighter")
    .replace("PROJECT", "freighter_deck")
    .replace("MANIFEST", _manifest(KIT))
    .replace("trip or {loaded={}", "trip or {hub=x.hub,loaded={}")
)


def proof(ex, obs, result, parameters):
    q = ex.game.query(SURVEY)
    return q if q.get("ok") and q.get("status") == "succeeded" else None


def step(ex, obs, parameters):
    q = ex.game.query(SURVEY)
    if not q.get("ok"):
        return dict(status="blocked", reason=q.get("reason", "drive_survey_failed"))
    if q["status"] == "cargo":
        return load_kit(ex, obs, q, KIT, "freighter_drive", "ship freighter deck")
    if q["status"] == "ready":
        return dict(
            type="freighter_drive",
            world_id=obs["world_id"],
            platform_index=q["platform_index"],
            hub=q["hub"],
            slot=q["slot"],
            position=q["position"],
            unit=q.get("unit"),
            reason="install aft thruster",
        )
    return dict(status=q["status"], reason=q["reason"], evidence=q)
