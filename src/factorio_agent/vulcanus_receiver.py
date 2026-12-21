"""Commission the first Vulcanus landing pad from the local cargo pod in assisted mode."""

from .vulcanus_drop import _CHECK

_SITE = (
    _CHECK
    + r"""
local function receiver()
 local planet=game.planets.vulcanus
 local s=planet and planet.surface
 local order=d.vulcanus_pad_drop
 if not s or not order or not order.sent or order.surface~=s.index or order.tick>game.tick then
  return failure("receiver_delivery_changed")
 end
 local built=order.receiver
 if built then
  local e=built.entity
  if not e.valid or not built.unit or e.force~=f or e.surface~=s or e.name~=pad.name or e.unit_number~=built.unit
   or e.position.x~=built.position.x or e.position.y~=built.position.y or built.tick>game.tick
   or not e.get_inventory(defines.inventory.cargo_landing_pad_main) then
   return failure("receiver_changed")
  end
  return success{status="succeeded",reason="Vulcanus landing pad commissioned",surface=s.index,
   unit=built.unit,position=e.position,container=built.container,tick=built.tick,assisted=true}
 end
 local q=survey()
 if not q.ok or q.status~="succeeded" or not q.unloading_verified or not q.container then
  return failure("receiver_unconfirmed_cargo")
 end
 if s.count_entities_filtered{name=pad.name,force=f}>0 then return failure("receiver_already_present")end
 local proto=prototypes.entity[pad.name]
 local price=nil
 for _,v in pairs(proto.items_to_place_this or {})do if v.name==pad.name then price=v.count end end
 if price~=1 then return failure("receiver_price_changed")end
 local cx=2*math.floor(q.position.x/2+0.5)
 local cy=2*math.floor(q.position.y/2+0.5)
 local function candidate(dx,dy)
  local px,py=cx+dx,cy+dy
  local pos={x=px,y=py}
  if not s.can_place_entity{name=pad.name,position=pos,force=f,direction=0} then return end
  if s.count_entities_filtered{type="resource",area={{px-4,py-4},{px+4,py+4}},limit=1}>0 then return end
  return success{status="ready",surface=s.index,position=pos,container=q.container,sent_tick=order.tick}
 end
 for radius=6,32,2 do
  for offset=0,radius,2 do
   for _,side in ipairs({1,-1})do
    local u,v=radius,offset*side
    for turn=1,4 do
     local site=candidate(u,v)
     if site then return site end
     u,v=-v,u
    end
    if offset==0 or offset==radius then break end
   end
  end
 end
 return failure("receiver_no_clean_site")
end
"""
)

SURVEY = _SITE + "return receiver()"
BUILD = (
    _SITE
    + r"""
local q=receiver()
if not q.ok or q.status~="ready" or x.world_id~=d.world_id or x.surface~=q.surface
 or x.container~=q.container or x.sent_tick~=q.sent_tick or not x.position
 or x.position.x~=q.position.x or x.position.y~=q.position.y then return failure("receiver_order_changed")end
local s=game.planets.vulcanus.surface
local box,conflict=landed(s)
if conflict or not box or box.unit_number~=q.container then return failure("receiver_container_changed")end
local inv=box.get_inventory(defines.inventory.chest)
local cost={name=pad.name,quality="normal",count=1}
local origin=box.position
if inv.remove(cost)~=1 then return failure("receiver_payment_failed")end
local e=s.create_entity{name=pad.name,position=q.position,force=f,direction=0,raise_built=true}
if not e then
 -- An empty temporary pod can disappear immediately. Refund only the paid stack.
 if not inv.valid or inv.insert(cost)~=1 then
  s.spill_item_stack{position=origin,stack=cost,force=f,enable_looted=false,allow_belts=false}
 end
 return failure("receiver_build_failed")
end
d.vulcanus_pad_drop.receiver={entity=e,unit=e.unit_number,position=q.position,container=q.container,
 origin=origin,tick=game.tick}
return receiver()
"""
)


def step(ex, obs, parameters):
    if ex.game.backend != "assisted":
        return dict(status="blocked", reason="receiver_requires_local_builder")
    q = ex.site.vulcanus_receiver()
    if not q.get("ok"):
        return dict(status="blocked", reason=q["reason"])
    if q["status"] == "succeeded":
        return dict(status="succeeded", reason=q["reason"], evidence=q)
    return dict(
        type="vulcanus_receiver",
        world_id=obs["world_id"],
        surface=q["surface"],
        container=q["container"],
        position=q["position"],
        sent_tick=q["sent_tick"],
        reason="build the Vulcanus receiver from landed cargo",
    )


def proof(ex, obs, result, parameters):
    q = ex.game.query(SURVEY)
    return q if q.get("ok") and q.get("status") == "succeeded" else None
