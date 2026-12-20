"""Hub-fed point defense. The platform builds paid ghosts and loads every turret itself."""

from .freighter_guard import _CHECK

_LAYOUT = r"""
local function layout(h)
 local ox,oy=h.position.x,h.position.y
 local floor,orders={},{}
 local function device(name,x,y,n,dir)
  local pos={x=ox+x,y=oy+y}
  if n>1 then
   for ix=0,n-1 do for iy=0,n-1 do
    floor[#floor+1]={name="space-platform-foundation",position={x=pos.x+ix-(n-1)/2,y=pos.y+iy-(n-1)/2},direction=0}
   end end
  end
  orders[#orders+1]={name=name,position=pos,direction=dir}
 end
 for _,sign in ipairs({-1,1})do
  device("gun-turret",sign*2,-6,2,0)
  device("fast-inserter",sign*1.5,-4.5,1,8)
  device("gun-turret",sign*6,2,2,0)
  device("fast-inserter",sign*4.5,1.5,1,sign<0 and 4 or 12)
 end
 device("solar-panel",0.5,6.5,3,0)
 table.sort(floor,function(a,b)
  local x,y=a.position,b.position
  local da=math.max(math.abs(x.x-ox),math.abs(x.y-oy))
  local db=math.max(math.abs(y.x-ox),math.abs(y.y-oy))
  if da~=db then return da<db end
  if x.x~=y.x then return x.x<y.x end
  return x.y<y.y
 end)
 for _,q in ipairs(orders)do floor[#floor+1]=q end
 return floor
end
"""

_FRAME = (
    _CHECK
    + _LAYOUT
    + r"""
-- A paid workshop conversion can transfer an aft panel's power duty to
-- a commissioned forward panel. Keep both original and replacement IDs.
local function panel_duty(h,s,e,unit)
 local row=d.freighter_workshop
 local replacement=row and row.hub==h.unit_number and row.replacements[unit]
 if not replacement then return e,unit end
 local panel=s.find_entity("solar-panel",replacement.position)
 return panel,replacement.unit
end
local function battery()
 local receipt=inspect()
 if not receipt.ok then return receipt end
 local row=d.freighter_battery
 if not row and receipt.status~="succeeded" then return failure("battery_needs_delivery")end
 local p=d.vulcanus_freighter.platform
 local h,s=p.hub,p.surface
 if row and (row.hub~=h.unit_number or row.platform~=p.index)then return failure("battery_hub_changed")end
 local store=h.get_inventory(defines.inventory.hub_main)
 local function stock(n)return store.get_item_count{name=n,quality="normal"}end
 local plan=layout(h)
 local units,ammo={},{}
 local waiting=false
 for i,q in ipairs(plan)do
  local tile=q.name=="space-platform-foundation"
  local order=row and row.orders[i]
  local e
  if not tile then e=s.find_entity(q.name,q.position)end
  local expected=row and row.units[tostring(i)]
  if q.name=="solar-panel" and expected then e,expected=panel_duty(h,s,e,expected)end
  local t=s.get_tile(q.position).name
  if not order then
   if (tile and t~="empty-space")or (not tile and (e or not s.can_place_entity{name=q.name,position=q.position,direction=q.direction,force=f})) then
    return failure("battery_site_changed")
   end
   if stock(q.name)<1 then return failure("battery_item_missing")end
   return success{status="ready",slot=i,position=q.position,part=q.name,direction=q.direction,
    hub=h.unit_number,platform=p.index,before=stock(q.name),units=units}
  end
  if order.name~=q.name then return failure("battery_plan_changed")end
  if (tile and t~=q.name) or (not tile and not e) or (not row.complete and i==#row.orders and stock(q.name)>=order.before) then
   if row.complete or i<#row.orders then return failure("battery_equipment_lost")end
   return success{status="waiting",reason="battery_ghost_pending"}
  end
  if not tile then
   local key=tostring(i)
   if e.force~=f or (expected and expected~=e.unit_number)then return failure("battery_device_changed")end
   units[key]=e.unit_number
   if q.name=="fast-inserter" then
    if e.direction~=q.direction or e.pickup_target~=h or e.drop_target~=s.find_entity("gun-turret",plan[i-1].position)then
     return failure("battery_arm_misaligned")
    end
    if e.energy<=0 then waiting=true end
   elseif q.name=="gun-turret"then
    local n=e.get_inventory(defines.inventory.turret_ammo).get_item_count{name="piercing-rounds-magazine",quality="normal"}
    ammo[#ammo+1]=n
    if n<1 then waiting=true end
   end
  end
 end
 if waiting then return success{status="waiting",reason="battery_loading",ammo=ammo}end
 if not row.complete then return success{status="ready",slot=0,position=h.position,platform=p.index,hub=h.unit_number,units=units}end
 return success{status="succeeded",reason="four freighter turrets armed",hub=h.unit_number,platform=p.index,ammo=ammo}
end
"""
)
SURVEY = _FRAME + "return battery()"
BUILD = (
    _FRAME
    + r"""
local offer=battery()
if not offer.ok or offer.status~="ready" or x.world_id~=d.world_id or x.slot~=offer.slot or x.platform~=offer.platform or
 x.hub~=offer.hub or x.position.x~=offer.position.x or x.position.y~=offer.position.y then return failure("battery_order_changed")end
local row=d.freighter_battery or {orders={},platform=offer.platform,hub=offer.hub}
if offer.slot==0 then
 row.complete=true
else
 local s=d.vulcanus_freighter.platform.surface
 local ghost=s.create_entity{name=offer.part=="space-platform-foundation" and "tile-ghost" or "entity-ghost",
  inner_name=offer.part,position=offer.position,direction=offer.direction,force=f,expires=false}
 if not ghost then return failure("battery_ghost_rejected")end
 row.orders[offer.slot]={name=offer.part,before=offer.before}
end
row.units=offer.units
d.freighter_battery=row
return success{status="running",reason="freighter battery order recorded"}
"""
)


def proof(ex, obs, result, parameters):
    q = ex.game.query(SURVEY)
    return q if q.get("ok") and q.get("status") == "succeeded" else None


def step(ex, obs, parameters):
    q = ex.game.query(SURVEY)
    if not q.get("ok"):
        return dict(status="blocked", reason=q.get("reason", "battery_inspection_failed"))
    if q["status"] == "ready":
        return dict(
            type="freighter_battery",
            world_id=obs["world_id"],
            platform=q["platform"],
            hub=q["hub"],
            slot=q["slot"],
            position=q["position"],
            reason="commission hub-fed gun turrets",
        )
    return dict(status=q["status"], reason=q["reason"], evidence=q)
